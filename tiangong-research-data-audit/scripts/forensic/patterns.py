"""Candidate retrieval on cell runs. Scores describe correspondences, never intent."""

import re
from collections import Counter, defaultdict, deque
from itertools import repeat

import numpy as np

from .workbook import letters

EPS = 1e-8
MAX_VERIFY = 30000
MAX_INDEX = 650000


def address(v, start, n):
    def cell(p):
        x, y = v["line"], v["first"] + p
        r, c = (x, y) if v["orientation"] == "row" else (y, x)
        return letters(c) + str(r)

    return cell(start) + ":" + cell(start + n - 1)


def pattern(i, j, a, b, x, y, n, kind, **details):
    return dict(
        kind="numeric",
        a=i,
        b=j,
        cells_a=address(a, x, n),
        cells_b=address(b, y, n),
        labels_a=a["labels"],
        labels_b=b["labels"],
        pattern=kind,
        points=n,
        example_a=a["data"][x : x + min(n, 6)].tolist(),
        example_b=b["data"][y : y + min(n, 6)].tolist(),
        **details,
    )


def anchors(v):
    """Inverted postings of nonconstant consecutive values, differences and decimal tails."""
    x = v["data"]
    n = len(x)
    if n < 12 and np.max(abs(x - x.round())) <= EPS:
        return
    if (
        n >= 5
        and (np.all(np.diff(x) >= 0) or np.all(np.diff(x) <= 0))
        and np.ptp(np.diff(x)) < 0.001 * max(abs(x[1] - x[0]), EPS)
    ):
        return
    if n == 3:
        if len(set(x)) == 3 and np.max(np.abs(x - np.round(x, 3))) > EPS:
            yield ("triple", x.round(8).tobytes()), 0
        return
    # A single substituted point may break every full-window key.
    if 5 <= n <= 12 and len(set(x)) >= 4:
        vals = x.round(8).tolist()
        for k in range(n):
            yield ("omit", k, *vals[:k], *vals[k + 1 :]), 0
    if n < 5:
        return
    if n > 512:
        # Winnow overlapping anchors. A shared interior minimum survives an arbitrary row offset.
        code = np.ascontiguousarray(x.round(8)).view(np.uint64) * np.uint64(11400714819323198485)
        ends = np.minimum.reduceat(code, np.arange(0, n, 64))
        offsets = set(np.flatnonzero(np.isin(code, ends))[:4096].tolist())
        offsets.add(0)
        offsets = sorted(k for k in offsets if k <= n - 5)
    else:
        offsets = range(n - 4)
    values = x.round(8)
    diff = np.diff(x)
    tails = np.remainder(values, 1).round(7)
    for k in offsets:
        block = values[k : k + 5]
        if len(set(block)) < 4:
            continue
        yield ("exact", block.tobytes()), k
        if n > 512:
            continue
        if np.max(abs(block - block.round())) <= EPS:
            continue
        d = diff[k : k + 4]
        if abs(d[0]) > EPS and len(set(d.round(7))) >= 3:
            yield ("linear", (d[1:] / d[0]).round(6).tobytes()), k
        end = tails[k : k + 5]
        if len(set(end)) >= 4:
            yield ("tail", end.tobytes()), k
        # Preserve a long fractional suffix even when leading decimals were changed.
        suffix = np.remainder(block * 10, 1).round(6)
        if len(set(suffix)) >= 4 and np.max(np.abs(suffix - suffix.round(3))) > EPS:
            yield ("suffix", suffix.tobytes()), k


def spans(mask, minimum):
    if len(mask) < minimum:
        return
    for start, stop in np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2):
        if stop - start >= minimum:
            yield int(start), int(stop)


def verify(i, j, a, b, x, y, method, same):
    left, right = a["data"], b["data"]
    offset = y - x
    lo = max(0, -offset)
    hi = min(len(left), len(right) - offset)
    if same:
        if offset < 5:
            return
        # Never use the same cells on both sides.
        lo = max(lo, x + 5 - offset)
        hi = min(hi, lo + offset)
    p = left[lo:hi]
    q = right[lo + offset : hi + offset]
    d = q - p
    min_run = 5
    gain, bias = 1.0, 0.0
    if method in ("exact", "omit", "triple"):
        if method == "triple":
            min_run = 3
        mask = np.isclose(p, q, rtol=1e-12, atol=1e-14)
        if method == "omit" and len(p) >= 5 and mask.sum() == len(p) - 1 and not same:
            if len(set(p)) < 4 or len(set(q)) < 4:
                return
            return pattern(
                i,
                j,
                a,
                b,
                lo,
                lo + offset,
                len(p),
                "near-copy",
                different_at=int(np.flatnonzero(~mask)[0]) + 1,
                caution="short near-match; check sample order and rounding" if len(p) < 7 else "",
            )
        kind = "exact"
    elif method == "linear":
        gain = float((right[y + 1] - right[y]) / (left[x + 1] - left[x]))
        if abs(gain) < EPS or abs(gain) > 1e6:
            return
        bias = float(right[y] - gain * left[x])
        if abs(gain - 1) < EPS and abs(bias) < EPS:
            return
        mask = abs(q - (p * gain + bias)) <= EPS
        kind = "shift" if abs(gain - 1) < EPS else "scale" if abs(bias) < EPS else "affine"
    else:
        factor = 1 if method == "tail" else 10
        mask = abs(d * factor - np.rint(d * factor)) <= EPS
        kind = "decimal-tail" if factor == 1 else "decimal-suffix"
    for l, r in sorted(spans(mask, min_run), key=lambda s: s[0] - s[1]):
        u, w = p[l:r], q[l:r]
        n = len(u)
        if len(set(u[:128])) < min(4, n) or np.ptp(np.diff(u)) < EPS:
            continue
        if kind.startswith("decimal"):
            changes = d[l:r]
            if np.ptp(changes) < EPS or (abs(changes) > EPS).sum() < 2:
                continue
            if factor == 10 and np.all(abs(changes - changes.round()) < EPS):
                continue
            suffix = np.remainder(u * factor, 1).round(6)
            distinct = len(set(suffix))
            if distinct < 4:
                continue
            if n < 8 and np.all(abs(suffix - suffix.round(1)) < EPS):
                continue
            return pattern(
                i,
                j,
                a,
                b,
                lo + l,
                lo + l + offset,
                n,
                kind,
                distinct_suffixes=distinct,
                tens_aligned=int((abs(changes / 10 - (changes / 10).round()) <= EPS).sum()),
                changed=int((abs(changes) > EPS).sum()),
                unit=1 / factor,
            )
        if kind == "exact" and np.max(abs(u - w)) > 0:
            kind = "near-exact"
        if n < 10 and min(np.max(abs(z - z.round())) for z in (u, w)) < EPS:
            continue
        if n < 7 and np.max(abs(u - u.round(2))) < EPS and np.all(np.diff(u) >= 0):
            continue
        if n < 8 and kind == "affine":
            continue
        if n < 7 and np.max(abs(u - u.round(1))) < EPS:
            continue
        return pattern(
            i,
            j,
            a,
            b,
            lo + l,
            lo + l + offset,
            n,
            kind,
            gain=gain,
            offset=bias,
            max_error=float(np.max(abs(w - u * gain - bias))),
            caution="three values only; verify rounding" if n < 5 else "",
        )


def singles(i, v):
    x = v["data"]
    if not 3 <= len(x) <= 512:
        return
    n = len(x)
    # A local tie in reported precision deserves context, never an automatic verdict.
    if n <= 64 and len(set(x)) >= 4:
        seen = {}
        for pos, value in enumerate(x):
            if abs(value - round(value, 3)) < EPS:
                continue
            if value in seen:
                yield pattern(
                    i,
                    i,
                    v,
                    v,
                    seen[value],
                    pos,
                    1,
                    "local-tie",
                    caution="isolated equality; check rounding, sample size and instrument resolution",
                )
                break
            seen[value] = pos
    # Isolated repeated rounded values are routine. Require precision and a run.
    for l, r in spans(abs(np.diff(x)) < EPS, 2):
        if abs(x[l] - round(x[l], 4)) > EPS:
            yield pattern(
                i,
                i,
                v,
                v,
                l,
                l,
                r - l + 1,
                "constant-replicates",
                caution="constant technical replicates or a filled formula are possible",
            )
            break
    if n >= 5 and np.ptp(x) > EPS and abs(x[-1] - x[0]) > EPS:
        step = (x[-1] - x[0]) / (n - 1)
        error = float(np.max(abs(x - np.linspace(x[0], x[-1], n))))
        if error <= min(0.00051, 0.001 * abs(step)) and np.max(abs(x - x.round(2))) > EPS:
            yield pattern(
                i,
                i,
                v,
                v,
                0,
                0,
                n,
                "progression",
                step=float(step),
                max_error=error,
                caution="regular grid, standards or derived data possible",
            )
    if n >= 24 and len(set(x)) >= 12 and np.max(abs(x - x.round())) > EPS:
        for places in range(1, 7):
            vals = x * 10**places
            if np.max(abs(vals - vals.round())) > 1e-5:
                continue
            counts = np.bincount((vals.round() % 10).astype(int), minlength=10)
            if counts.max() >= 0.68 * n or counts[0] + counts[5] >= 0.85 * n:
                extra = {}
                caution = "check acquisition resolution and reporting precision"
                for step in (0.5, 0.25, 0.125, 0.0625, 0.03125, 0.015625):
                    frac = float(np.mean(np.abs(x / step - np.round(x / step)) < 1e-5))
                    if frac >= 0.90:
                        extra["quantization_step"] = step
                        extra["quantization_fraction"] = round(frac, 4)
                        caution = (
                            f"possible binary/ADC quantization step ({step:g}); "
                            "verify instrument resolution"
                        )
                        break
                yield pattern(
                    i,
                    i,
                    v,
                    v,
                    0,
                    0,
                    n,
                    "digit-concentration",
                    places=places,
                    counts=counts.tolist(),
                    caution=caution,
                    **extra,
                )
            break


ANCHOR_QUANTUM = 64


def _build_paper_schedule(items, papers=None):
    """Build 3-level active-queue schedule: paper -> file -> worksheet -> vector."""
    by_paper = defaultdict(lambda: defaultdict(list))
    for i, item in enumerate(items):
        if item["kind"] != "worksheet":
            continue
        fidx = item.get("file", i)
        paper_key = papers[fidx] if (papers is not None and 0 <= fidx < len(papers)) else fidx
        by_paper[paper_key][fidx].append(i)
    paper_deques = deque()
    for file_map in by_paper.values():
        file_deques = deque()
        for fidx, sheet_ids in file_map.items():
            sheet_deques = deque()
            for i in sheet_ids:
                vecs = items[i]["_vectors"]
                if vecs:
                    # Each slot: [item_idx, vec_idx, vec, anchor_iter_or_None]
                    v_deque = deque([i, vi, v, None] for vi, v in enumerate(vecs))
                    sheet_deques.append(v_deque)
            if sheet_deques:
                file_deques.append((fidx, sheet_deques))
        if file_deques:
            paper_deques.append(file_deques)
    return paper_deques


def find(items, stats, allowed, papers=None):
    postings = defaultdict(list)
    count = Counter()
    truncated_by_file = Counter()
    seen = set()
    found = {}
    for item in items:
        if item["kind"] != "worksheet":
            continue
        count["worksheets"] += 1
        count["formula_cells"] += item["formulas"]
        count["numeric_literals"] += item["literals"]
        count["numeric_vectors"] += item["vectors"]

    # Paper -> file -> worksheet -> vector active-queue scheduler with bounded anchor quanta
    # so long vectors in early files can never starve later papers/files before MAX_INDEX hits.
    paper_deques = _build_paper_schedule(items, papers)
    budget_exhausted = False
    while paper_deques and not budget_exhausted:
        file_deques = paper_deques.popleft()
        fidx, sheet_deques = file_deques.popleft()
        v_deque = sheet_deques.popleft()
        slot = v_deque.popleft()
        i, vi, v, a_iter = slot
        if a_iter is None:
            for m in singles(i, v):
                found[i, vi, i, vi, m["pattern"]] = m
            a_iter = iter(anchors(v))
            slot[3] = a_iter

        exhausted_vec = False
        for _ in range(ANCHOR_QUANTUM):
            if count["numeric_anchors"] >= MAX_INDEX or count["numeric_checks"] >= MAX_VERIFY:
                budget_exhausted = True
                break
            nxt = next(a_iter, None)
            if nxt is None:
                exhausted_vec = True
                break
            key, y = nxt
            count["numeric_anchors"] += 1
            bucket = postings[key]
            if len(bucket) >= 10:
                count["numeric_common_anchors"] += 1
                continue
            for j, vj, x in bucket:
                if not allowed(j, i):
                    continue
                a = items[j]["_vectors"][vj]
                if i == j and a["orientation"] != v["orientation"]:
                    continue
                # Canonicalize endpoint order so interleaved visiting never splits one pair into two groups.
                if (i, vi) < (j, vj):
                    li, lvi, la, lx, ri, rvi, rv, ry = i, vi, v, y, j, vj, a, x
                else:
                    li, lvi, la, lx, ri, rvi, rv, ry = j, vj, a, x, i, vi, v, y
                if li == ri and lvi == rvi:
                    if ry - lx < 5:
                        continue
                pair = (li, lvi, ri, rvi, ry - lx)
                method = key[0]
                # Distinct affine transforms can occupy the same diagonal.
                token = (*pair, method)
                if method == "linear":
                    den = la["data"][lx + 1] - la["data"][lx]
                    if abs(den) <= EPS:
                        continue
                    slope = (rv["data"][ry + 1] - rv["data"][ry]) / den
                    token += (
                        round(float(slope), 6),
                        round(float(rv["data"][ry] - slope * la["data"][lx]), 6),
                    )
                if token in seen:
                    continue
                seen.add(token)
                count["numeric_checks"] += 1
                # Bound work even on repetitive long vectors with many offsets.
                size = min(lx, ry) + min(len(la["data"]) - lx, len(rv["data"]) - ry)
                if la is rv:
                    size = min(size, ry - lx)
                # Reserve a separate budget for short experimental replicates.
                budget = "short_values" if size <= 512 else "long_values"
                limit = 12000000 if size <= 512 else 40000000
                if count[budget] + size > limit:
                    count["numeric_comparison_skips"] += 1
                    continue
                count[budget] += size
                count["numeric_values_compared"] += size
                m = verify(li, ri, la, rv, lx, ry, method, la is rv)
                if m:
                    prev = found.get(pair)
                    if prev is None or m["points"] > prev["points"]:
                        found[pair] = m
                if count["numeric_checks"] >= MAX_VERIFY:
                    budget_exhausted = True
                    break
            bucket.append((i, vi, y))
            if budget_exhausted:
                break

        if not exhausted_vec:
            v_deque.append(slot)
        if v_deque:
            sheet_deques.append(v_deque)
        if sheet_deques:
            file_deques.append((fidx, sheet_deques))
        if file_deques:
            paper_deques.append(file_deques)

    # Account for every vector still queued (partially or completely unindexed) once budget hits.
    for file_deques in paper_deques:
        for fidx, sheet_deques in file_deques:
            rem = sum(len(vd) for vd in sheet_deques)
            if rem:
                count["numeric_truncated_vectors"] += rem
                truncated_by_file[fidx] += rem
    # Keep univariate patterns out of cross-only output. Promote only replicated progressions.
    groups = Counter(
        (
            m["a"],
            m["points"],
            m["cells_a"].split(":")[0].lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
        )
        for m in found.values()
        if m["pattern"] == "progression"
    )
    priority = {}
    for m in found.values():
        i, j = m["a"], m["b"]
        u = np.asarray(m["example_a"])
        n = m["points"]
        kind = m["pattern"]
        labels = m["labels_a"] + m["labels_b"]
        if (
            i != j
            and n < 8
            and kind in ("affine", "scale", "shift", "exact")
            and max(abs(u - u.round(3))) < EPS
        ):
            m["caution"] = "short low-precision coincidence across sheets"
        if kind == "constant-replicates" and labels and n >= 3 and max(abs(u - u.round(5))) > EPS:
            m.pop("caution", None)
        if (
            kind == "near-copy"
            and i != j
            and n >= 5
            and m["labels_a"]
            and m["labels_b"]
            and m["labels_a"] != m["labels_b"]
            and max(abs(u - u.round(1))) > EPS
        ):
            m.pop("caution", None)
        if kind in ("shift", "affine", "exact", "scale", "near-copy", "near-exact"):
            if (n < 10 and (len(set(u)) < 4 or max(abs(u - u.round())) < EPS)) or (
                n < 10 and len(u) >= 5 and np.all(np.diff(u) >= 0)
            ):
                m["caution"] = "short, coarse or ordered values"
            if n >= 10 and np.all(np.diff(u) > 0) and max(abs(u - u.round())) < EPS:
                m["caution"] = "ordered index or coordinate"
        if any(
            re.search(
                r"(?i)normalized|normalised|/max|adjusted|calibrat|simulation|theoretical|predicted|residual|标准曲线|归一化|拟合",
                v,
            )
            for v in labels
        ):
            m["caution"] = "check normalization, fit or calibration"
        if labels and any(
            re.fullmatch(
                r"(?i)id|time(?: ?\([^)]+\))?|sample|index|rank|year|dose|position|wavelength|frequency|start|end|chromosome|[xt]|day|days|reference|对照|时间|编号",
                v.strip(),
            )
            for v in labels
        ):
            m["caution"] = "check common index, design or reference"
        if any(
            re.search(
                r"(?i)^(?:p[-_ ]?val|qval|adj[. _]?p|rank|bestlog|survival|tcga|fdr|enrichment|logfc|go:)|^NA$|^\(\d+ ?[vV]\)$",
                text,
            )
            for text in labels
        ):
            m["caution"] = "derived statistics, repeated measurement grid or metadata"
        controls = r"(?i)^(control|sham|vehicle|pbs|对照|reference|untreated)$"
        if all(
            any(re.match(controls, t.strip()) for t in sub)
            for sub in [m["labels_a"], m["labels_b"]]
        ):
            m["caution"] = "shared control possible"
        if (
            kind in ("exact", "near-copy", "shift", "affine", "scale")
            and n >= 6
            and (np.all(np.diff(u) > 0) or np.all(np.diff(u) < 0))
            and sum(abs(np.diff(np.diff(u)))) < 0.01 * abs(u[-1] - u[0])
        ):
            m["caution"] = "regular measurement grid"
        if kind == "exact" and i != j and n > 100:
            m["caution"] = "check repeated data release or shared cohort"
        if m["labels_a"] and m["labels_a"] == m["labels_b"] and i != j:
            m["caution"] = "same labels across sheets; shared cohort or reference possible"
        if kind == "progression":
            peers = groups[
                i,
                m["points"],
                m["cells_a"].split(":")[0].lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
            ]
            m["parallel_runs"] = peers
            if (
                peers >= 3
                and m["labels_a"]
                and len(set(m["example_a"])) >= 5
                and m.get("caution", "").startswith("regular grid")
            ):
                m.pop("caution", None)

    matches = []
    for m in sorted(found.values(), key=lambda m: -m["points"]):
        i, j = m["a"], m["b"]
        if not allowed(i, j):
            continue
        group = i, j, m["pattern"], bool(m.get("caution"))
        # Multiple segments on the same pair of worksheets are a single review task.
        if group not in priority:
            priority[group] = m
            matches.append(m)
        else:
            count["numeric_collapsed"] += 1
            extra = priority[group].setdefault("related", [])
            if len(extra) < 15:
                extra.append({k: v for k, v in m.items() if k not in ("a", "b", "kind", "pattern")})
            else:
                count["numeric_examples_omitted"] += 1
    stats.update(count)
    if truncated_by_file:
        stats["_truncated_files"] = dict(truncated_by_file)
    return matches
