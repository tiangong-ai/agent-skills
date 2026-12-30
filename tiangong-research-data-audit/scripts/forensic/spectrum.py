"""Sequence search with explicit verification on the original observations."""

from collections import Counter, defaultdict
from hashlib import sha256
from itertools import combinations_with_replacement

import cv2 as cv
import numpy as np

MIN_POINTS = 64
GRAPH_POINTS = 512
MAX_POSTINGS = 24
LEVELS = ("spectrum", "vector", "raster")


def runs(indices):
    if len(indices):
        yield from np.split(indices, np.flatnonzero(np.diff(indices) != 1) + 1)


def series(x, y, label, warnings, *, kind="spectrum", start=2, minimum=MIN_POINTS, **extra):
    """Keep gaps and original row direction. Never bridge missing/skipped observations."""
    valid = np.isfinite(x) & np.isfinite(y)
    if not valid.all():
        warnings.append(f"{label}: {len(x) - int(valid.sum())} missing/non-numeric points, split")

    def split_spans():
        for span in runs(np.flatnonzero(valid)):
            step = np.diff(x[span])
            if kind == "raster" or not len(step):
                yield span
                continue
            # Preserve original indices. Never silently sort or collapse reversals.
            typical = np.median(step)
            if typical == 0:
                warnings.append(f"{label}: repeated or ambiguous axis")
                continue
            cut = (step * typical <= 0) | (np.abs(step) > 8 * abs(typical))
            if cut.any():
                warnings.append(f"{label}: split {int(cut.sum())} axis gaps or reversals")
            yield from np.split(span, np.flatnonzero(cut) + 1)

    for ix in split_spans():
        if len(ix) < minimum:
            warnings.append(f"{label}: {len(ix)} points below minimum {minimum}")
            continue
        d = np.diff(x[ix])
        if (d < 0).all():
            ix = ix[::-1]
        elif not (d > 0).all():
            warnings.append(f"{label}: ambiguous/non-monotone axis")
            continue
        if np.any(np.abs(y[ix]) > 1e100) or np.any(np.abs(x[ix]) > 1e100):
            warnings.append(f"{label}: unsupported numeric range")
            continue
        if np.ptp(y[ix]) == 0:
            warnings.append(f"{label}: constant trace")
            continue
        yield dict(
            kind=kind,
            label=label,
            count=len(ix),
            first=int(ix[0]) + start,
            direction=int(ix[1] - ix[0]),
            _x=x[ix],
            _y=y[ix],
            **extra,
        )


def signal(y):
    """Scale-invariant differences, clipped to prevent one large peak dominating."""
    d = np.diff(y)
    scale = np.median(np.abs(d))
    if scale <= 0:
        scale = np.std(d)
    return np.clip(d / max(float(scale), 1e-150), -4, 4)


def codes(d):
    # Rolling signs for 32 samples, with an exclusion for sparse / flat windows.
    bits = (d > 0).astype(np.uint64)
    for n in (1, 2, 4, 8, 16):
        bits = (bits[:-n] << n) | bits[n:]
    turns = np.cumsum(np.r_[0, d[1:] * d[:-1] < 0])
    return bits, (turns[31:] - turns[:-31]) >= 6


def indexed(signals, stats):
    """Inverted, sorted postings. Only compare alignments with repeated support."""
    keys, owners, positions = [], [], []
    for i, d in signals.items():
        signs, keep = codes(d)
        pos = np.flatnonzero(keep)
        keys.append(signs[pos].astype(np.uint32))
        owners.append(np.full(len(pos), i, dtype=np.int32))
        positions.append(pos.astype(np.int32))
    if not keys:
        return
    keys = np.concatenate(keys)
    owners, positions = np.concatenate(owners), np.concatenate(positions)
    order = np.argsort(keys, kind="stable")
    keys = keys[order]
    starts = np.r_[0, np.flatnonzero(keys[1:] != keys[:-1]) + 1, len(keys)]
    sizes = np.diff(starts)
    stats["signature_windows"] = int(len(keys))
    stats["common_windows_skipped"] = int(sizes[sizes > MAX_POSTINGS].sum())
    # Processing postings by size keeps repeated matches out of Python loops.
    votes = Counter()
    for size in np.unique(sizes[(sizes >= 2) & (sizes <= MAX_POSTINGS)]):
        offsets = starts[:-1][sizes == size]
        for a in range(size - 1):
            left = order[offsets + a]
            for b in range(a + 1, size):
                right = order[offsets + b]
                i, j = owners[left], owners[right]
                lag = positions[right] - positions[left]
                ok = (i != j) | (lag >= MIN_POINTS)
                for p, q, shift in zip(i[ok].tolist(), j[ok].tolist(), lag[ok].tolist()):
                    votes[p, q, shift] += 1
        if len(votes) > 2_000_000:
            raise ValueError("too many spectrum candidates; partition the corpus")
    for (i, j, lag), count in sorted(votes.items()):
        if count >= 4:
            yield i, j, lag


def exhaustive(signals, stats):
    """All pairs, no index. Half-window anchors nominate lags for full verification."""
    for i, j in combinations_with_replacement(signals, 2):
        d, e = signals[i], signals[j]
        found = set()
        for start in range(0, len(d) - 31, 16):
            piece = d[start : start + 32].astype(np.float32)
            if np.std(piece) < 0.05:
                continue
            cor = cv.matchTemplate(e.astype(np.float32)[None], piece[None], cv.TM_CCOEFF_NORMED)[0]
            for k in np.flatnonzero(cor > 0.97):
                lag = int(k) - start
                if i != j or lag >= MIN_POINTS:
                    found.add(lag)
        for lag in sorted(found):
            yield i, j, lag


def corr(a, b):
    a, b = a - a.mean(), b - b.mean()
    den = float(np.sqrt((a @ a) * (b @ b)))
    return float(np.clip((a @ b) / den, -1, 1)) if den > 0 else 0.0


def periodic(d, limit=0.985, cycles=2):
    """Test all lags leaving at least half a cycle-pair, with local centering."""
    n = len(d)
    lags = np.arange(1, (n + 1) // cycles + 1)
    width = n - lags
    sums = np.cumsum(np.r_[0.0, d])
    sq = np.cumsum(np.r_[0.0, d * d])
    left, right = sums[width], sums[n] - sums[lags]
    vl = sq[width] - left * left / width
    vr = sq[n] - sq[lags] - right * right / width
    if n <= 512:
        dots = np.correlate(d, d, "full")[n - 1 + lags]
    else:
        f = np.fft.rfft(d, 1 << (2 * n - 1).bit_length())
        dots = np.fft.irfft(f * f.conj())[lags]
    covariance = dots - left * right / width
    return np.any(
        (vl > 1e-9) & (vr > 1e-9) & (covariance > limit * np.sqrt(np.maximum(0, vl * vr)))
    )


def segments(u, v, lag):
    """Find contiguous matching increments. Verify complexity and affine residual."""
    x0, y0 = max(0, -lag), max(0, lag)
    size = min(len(u) - x0, len(v) - y0)
    if size < MIN_POINTS:
        return
    a, b = u[x0 : x0 + size], v[y0 : y0 + size]
    du, dv = np.diff(a), np.diff(b)
    mask = (du * dv > 0) & (np.abs(du) > 1e-150)
    if mask.sum() < 24:
        return
    ratios = dv[mask] / du[mask]
    # A mode, not a global fit: reused fragments can be short relative to the run.
    keys, counts = np.unique(np.round(np.log(ratios), 3), return_counts=True)
    ranges = []
    for k in np.argsort(-counts)[:4]:
        if counts[k] < 14:
            break
        slope = np.exp(keys[k])
        error = np.abs(dv - slope * du)
        tolerance = 0.004 * (np.abs(dv) + slope * np.abs(du)) + 1e-8 * np.std(dv)
        for indices in runs(np.flatnonzero(error <= tolerance)):
            if len(indices) >= MIN_POINTS - 1:
                ranges.append((int(indices[0]), int(indices[-1]) + 2))
    # Tolerate isolated rounding differences without extending across a gap.
    # The interval still has to pass the original-value fit and increment checks.
    if len(du) >= MIN_POINTS - 1 and (0, size) not in ranges:
        width = 32
        # These windows only nominate intervals. Do not clip each source with
        # a different global scale: a local copy can be much louder in one file.
        u0 = np.lib.stride_tricks.sliding_window_view(du, width)
        v0 = np.lib.stride_tricks.sliding_window_view(dv, width)
        dot = np.einsum("ij,ij->i", u0, v0)
        mag = np.sqrt(np.einsum("ij,ij->i", u0, u0)) * np.sqrt(np.einsum("ij,ij->i", v0, v0))
        for span in runs(np.flatnonzero((mag > 0) & (dot > 0.999 * mag))):
            ranges.append((int(span[0]), int(span[-1]) + width + 1))
    # Mild measurement/rounding variation in long matches.
    if (0, size) not in ranges and corr(du, dv) > 0.997:
        ranges.append((0, size))
    accepted = []
    for s, t in sorted(set(ranges), key=lambda st: (st[0] - st[1], st[0])):
        if u is v:
            t = min(t, s + abs(lag))
        if any(min(t, hi) - max(s, lo) >= 0.8 * (t - s) for lo, hi in accepted):
            continue
        if t - s < MIN_POINTS:
            continue
        p, q = a[s:t], b[s:t]
        # Remove accidental edge points admitted by overlapping 32-increment
        # probes. Do not fill, extrapolate, or silently remove interior outliers.
        changes = np.diff(p)
        useful = np.abs(changes) > 1e-150
        if useful.sum() < MIN_POINTS - 1:
            continue
        slope = np.median(np.diff(q)[useful] / changes[useful])
        other = np.diff(q)
        error = np.abs(other - slope * changes)
        scale = np.median(np.abs(other[useful]))
        tolerance = max(min(8 * np.median(error[useful]), 0.03 * scale), 1e-7 * scale, 1e-100)
        close = useful & (error <= tolerance)
        # Single coincident steps at the margins do not establish a boundary.
        anchors = np.flatnonzero(close[:-2] & close[1:-1] & close[2:])
        if not len(anchors):
            continue
        s, t = s + int(anchors[0]), s + int(anchors[-1]) + 4
        if t - s < MIN_POINTS:
            continue
        p, q = a[s:t], b[s:t]
        dp, dq = signal(p), signal(q)
        if min((dp[1:] * dp[:-1] < 0).sum(), (dq[1:] * dq[:-1] < 0).sum()) < 10:
            continue
        if min(len(np.unique(p)), len(np.unique(q))) < 12:
            continue
        # Guard against periodic sweeps and nearly deterministic calibration steps.
        if (
            min(np.count_nonzero(dp), np.count_nonzero(dq)) < MIN_POINTS - 1
            or periodic(dp)
            or periodic(dq)
        ):
            continue
        delta = corr(dp, dq)
        if delta < 0.992:
            continue
        center = p - p.mean()
        if not center @ center:
            continue
        gain = float(center @ (q - q.mean()) / (center @ center))
        bias = float(q.mean() - gain * p.mean())
        err = float(np.sqrt(np.mean((q - gain * p - bias) ** 2)))
        if gain <= 0 or err > 0.015 * np.std(q):
            continue
        accepted.append((s, t))
        yield (
            s + x0,
            s + y0,
            t - s,
            dict(gain=gain, offset=bias, rmse=err, difference_correlation=delta),
        )


def bounds(item, start, n, graph, width=GRAPH_POINTS):
    x = item["_x"]
    if graph:
        grid = np.linspace(x[0], x[-1], width)
        lo, hi = grid[start], grid[start + n - 1]
        return {
            "x": [float(lo), float(hi)],
            "grid_start": start,
            "observations": int(((x >= lo) & (x <= hi)).sum()),
        }
    a = item["first"] + item["direction"] * start
    return {
        "x": [float(x[start]), float(x[start + n - 1])],
        "records": [a, a + item["direction"] * (n - 1)],
    }


def find(items, stats, all_pairs, allowed):
    raw = {i: obj["_y"] for i, obj in enumerate(items) if obj["kind"] in LEVELS}
    stats["series"] = len(raw)
    stats["trace_pairs_possible"] = len(raw) * (len(raw) - 1) // 2
    signals = {
        i: signal(y)
        for i, y in raw.items()
        if items[i]["kind"] != "raster" and len(y) >= MIN_POINTS
    }

    def candidates(signals, stats):
        if not all_pairs:
            yield from indexed(signals, stats)
            return
        # The slow control adds an independent lag search without dropping indexed alignments.
        expanded = {
            i: np.diff(raw[i]) / max(float(np.std(np.diff(raw[i]))), 1e-150) for i in signals
        }
        yield from sorted(set(indexed(signals, stats)).union(exhaustive(expanded, stats)))

    result = []
    # Keep repeated reference traces visible even when every posting is common.
    families = defaultdict(list)
    for i in signals:
        families[sha256(raw[i].tobytes()).digest()].append(i)
    exact = set()
    for members in families.values():
        for j in members[1:]:
            i = next((p for p in members if p < j and allowed(p, j)), None)
            if i is not None:
                exact.add((i, j, 0))

    def offsets():
        yield from sorted(exact)
        for hit in candidates(signals, stats):
            if hit not in exact and allowed(*hit[:2]):
                yield hit

    self_periods = {}
    covered_intervals = defaultdict(list)
    for i, j, lag in offsets():
        if i == j:
            if i not in self_periods:
                self_periods[i] = periodic(signals[i], cycles=3)
            if self_periods[i]:
                continue
        stats["lags_verified"] += 1
        a, b = items[i], items[j]
        for u, v, n, metrics in segments(raw[i], raw[j], lag):
            left, right = a["_x"][u : u + n], b["_x"][v : v + n]
            # Require a consistent affine axis; never stretch individual peaks independently.
            ax = (right[-1] - right[0]) / (left[-1] - left[0])
            shift = right[0] - ax * left[0]
            if np.max(np.abs(left * ax + shift - right)) > 0.1 * np.median(np.diff(right)):
                continue
            if all_pairs and i != j:
                xa = a["_x"]
                span_x = float(xa[-1] - xa[0])
                if span_x > 0:
                    lo = int(round((min(float(left[0]), float(left[-1])) - float(xa[0])) / span_x * (GRAPH_POINTS - 1)))
                    hi = int(round((max(float(left[0]), float(left[-1])) - float(xa[0])) / span_x * (GRAPH_POINTS - 1)))
                    covered_intervals[i, j].append((lo, hi))
            result.append(
                dict(
                    kind="sequence",
                    a=i,
                    b=j,
                    points=n,
                    axis_gain=float(ax),
                    axis_offset=float(shift),
                    a_range=bounds(a, u, n, False),
                    b_range=bounds(b, v, n, False),
                    **metrics,
                )
            )
    done = {(m["a"], m["b"]) for m in result if m["a"] != m["b"]}
    # Independently search plotted traces at a fixed display resolution.
    # Correlation of two pictures can only establish graphical similarity.
    curves = {}
    for i in raw:
        item = items[i]
        if item["kind"] == "spectrum":
            continue
        x = item["_x"]
        curves[i] = np.interp(np.linspace(x[0], x[-1], GRAPH_POINTS), x, raw[i])
    result.extend(
        graphic_matches(
            items,
            curves,
            set() if all_pairs else done,
            stats,
            all_pairs,
            allowed,
            covered_intervals=covered_intervals if all_pairs else None,
        )
    )
    existing = {(m["a"], m["b"]): m for m in result}
    for m in stacked_residuals(items, allowed):
        earlier = existing.get((m["a"], m["b"]))
        if earlier is None:
            result.append(m)
        else:
            earlier["quarter_correlations"] = m["quarter_correlations"]
            earlier["pixel_interval"] = m["pixel_interval"]
    return result


def graphic_candidates(curves, stats, all_pairs):
    """Screen irregular windows only. Spatially overlapping self windows are trivial."""
    ids = list(curves)
    values = np.stack(list(curves.values()))
    high = values - cv.blur(values, (11, 1))
    windows = np.lib.stride_tricks.sliding_window_view(high, 96, axis=1)[:, ::8]
    diff = np.diff(windows, axis=2)
    valid = (diff[:, :, 1:] * diff[:, :, :-1] < 0).sum(axis=2) >= 13
    valid &= windows.std(axis=2) > 1e-9
    indices, offsets = np.nonzero(valid)
    stats["graph_windows"] = len(indices)
    if all_pairs or len(ids) <= 32:
        yield from combinations_with_replacement(ids, 2)
        return
    if len(indices) < 2:
        return
    vectors = windows[valid].reshape(-1, 32, 3).mean(axis=2)
    vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-20)
    vectors = vectors.astype(np.float32)
    cv.setRNGSeed(1701)
    tree = cv.flann_Index(vectors, dict(algorithm=1, trees=4))
    near, dist = tree.knnSearch(vectors, min(len(vectors), 12), params=dict(checks=24))
    a, b = np.nonzero(dist < 0.32)
    choices = set()
    for k, q in zip(a.tolist(), near[a, b].tolist()):
        i, j = indices[k], indices[q]
        if i == j and abs(offsets[k] - offsets[q]) < 12:
            continue
        choices.add((ids[min(i, j)], ids[max(i, j)]))
    yield from sorted(choices)


def graphic_matches(items, curves, done, stats, all_pairs, allowed, covered_intervals=None):
    stats["single_peak_windows_rejected"] = 0
    if not curves:
        return

    def highpass(x):
        return (x - cv.blur(x[None], (11, 1))[0]).astype(np.float32)

    def norm_windows(arr):
        win = np.lib.stride_tricks.sliding_window_view(arr, 96)
        centered = win - win.mean(axis=1, keepdims=True)
        norms = np.linalg.norm(centered, axis=1, keepdims=True)
        return np.divide(centered, np.maximum(norms, 1e-12)).astype(np.float32), norms[:, 0] > 1e-7

    hp = {k: highpass(v) for k, v in curves.items()}
    # Precompute normalized 96-pt query patches once per curve for vectorized BLAS screening.
    starts_grid = list(range(0, 417, 16))
    query_patches = {}
    for k, h in hp.items():
        valid_starts = []
        rows = []
        for s in starts_grid:
            p = h[s : s + 96]
            sd = float(np.std(p))
            if sd < 1e-8:
                continue
            c = p - p.mean()
            rows.append(c / max(float(np.linalg.norm(c)), 1e-12))
            valid_starts.append(s)
        query_patches[k] = (
            valid_starts,
            np.asarray(rows, dtype=np.float32) if rows else np.empty((0, 96), dtype=np.float32),
        )

    spans = (
        [512]
        if len(curves) > 32 and not all_pairs
        else (
            512,
            508,
            516,
            504,
            520,
            498,
            526,
            492,
            532,
            486,
            538,
            480,
            544,
            474,
            550,
            471,
            553,
        )
        if all_pairs
        else (512, 508, 516, 504, 520)
    )
    # Group candidate pairs by target curve j so stretched target matrices are built once per j.
    by_target = defaultdict(list)
    for i, j in graphic_candidates(curves, stats, all_pairs):
        if (i, j) in done or not allowed(i, j):
            continue
        by_target[j].append(i)

    for j, left_ids in by_target.items():
        b = curves[j]
        target_cache = {}
        for width in spans:
            shifted = (
                b if width == 512 else np.interp(np.linspace(0, 511, width), np.arange(512), b)
            )
            right = hp[j] if width == 512 else highpass(shifted)
            wmat, wvalid = norm_windows(right)
            target_cache[width] = (shifted, wmat.T, wvalid)
        for i in left_ids:
            vstarts, qmat = query_patches[i]
            if not len(vstarts):
                continue
            a = curves[i]
            best = None
            for width in spans:
                if not all_pairs and width != 512 and best and best["difference_correlation"] >= 0.94:
                    break
                shifted, wmat_t, wvalid = target_cache[width]
                # Single BLAS matrix multiply computes all starts x all lags simultaneously.
                scores_mat = qmat @ wmat_t
                if not wvalid.all():
                    scores_mat[:, ~wvalid] = -1.0
                if i == j:
                    for row_idx, start in enumerate(vstarts):
                        lo = max(0, int((start - 96) * width / 512))
                        hi = int((start + 96) * width / 512) + 1
                        scores_mat[row_idx, lo:hi] = -1.0
                row_best_k = scores_mat.argmax(axis=1)
                row_best_v = scores_mat[np.arange(len(vstarts)), row_best_k]
                hits_idx = np.flatnonzero(row_best_v >= 0.93)
                for row_idx in hits_idx.tolist():
                    start = vstarts[row_idx]
                    if covered_intervals and (i, j) in covered_intervals:
                        # Suppress only windows that substantially overlap an already-reported sequence match.
                        if any(
                            max(0, min(start + 96, hi) - max(start, lo)) >= 48
                            for lo, hi in covered_intervals[i, j]
                        ):
                            continue
                    k = int(row_best_k[row_idx])
                    score_val = float(row_best_v[row_idx])
                    stats["graph_lags"] += 1
                    p, q = a[start : start + 96], shifted[k : k + 96]
                    dp, dq = signal(p), signal(q)
                    if min((dp[1:] * dp[:-1] < 0).sum(), (dq[1:] * dq[:-1] < 0).sum()) < 12:
                        continue
                    delta = corr(dp, dq)
                    if delta < 0.78 or corr(p, q) < 0.96:
                        continue
                    if periodic(dp, 0.90) or periodic(dq, 0.90):
                        continue
                    if best and best["difference_correlation"] >= delta:
                        continue
                    # A shared main peak can dominate both the shape and its derivative.
                    # Mask the neighbourhood in *both* traces, keeping original steps
                    # (never difference across the resulting hole).
                    steps = np.arange(len(dp))
                    off_peak = np.ones(len(dp), dtype=bool)
                    for trace in (p, q):
                        peak = np.argmax(np.abs(trace - np.median(trace)))
                        off_peak &= (steps < peak - 16) | (steps > peak + 16)
                    support = int(off_peak.sum())
                    outside = corr(dp[off_peak], dq[off_peak])
                    # A second common peak can dominate the remaining steps. Downweight all large edges.
                    clipped = []
                    for values in (dp, dq):
                        residual = values[off_peak]
                        limit = np.percentile(abs(residual), 75) * 1.5
                        clipped.append(np.clip(residual, -limit, limit))
                    if corr(*clipped) < 0.55:
                        stats["single_peak_windows_rejected"] += 1
                        continue
                    if support < 40 or outside < 0.65:
                        stats["single_peak_windows_rejected"] += 1
                        continue
                    # Wider linear stretch searches must also beat a shifted negative control.
                    if abs(width - 512) > 8:
                        op_a, op_b = dp[off_peak], dq[off_peak]
                        null = max(corr(op_a, np.roll(op_b, shift)) for shift in (-7, -4, 4, 7))
                        if outside - null < 0.30:
                            stats["single_peak_windows_rejected"] += 1
                            continue
                    gain = float(np.polyfit(p, q, 1)[0]) if np.std(p) > 0 else 0
                    if gain <= 0:
                        continue
                    bias = float(q.mean() - gain * p.mean())
                    error = float(np.sqrt(np.mean((q - gain * p - bias) ** 2)))
                    br = bounds(items[j], k, 96, True, width)
                    best = dict(
                        kind="plotted",
                        a=i,
                        b=j,
                        grid_points=96,
                        grid_width_b=width,
                        a_range=bounds(items[i], start, 96, True),
                        b_range=br,
                        difference_correlation=delta,
                        off_peak_correlation=outside,
                        off_peak_steps=support,
                        residual_correlation=score_val,
                        gain=gain,
                        offset=bias,
                        rmse=error,
                    )
                    if width != 512:
                        best["stretch_ratio"] = round(width / 512, 4)
            if best:
                yield best


def compare_sources(files, items):
    """Check a declared source/derived pairing, even for shorter ROI exports."""
    checks = []
    by_name = defaultdict(list)
    for i, obj in enumerate(items):
        if obj["kind"] in LEVELS:
            by_name[files[obj["file"]]["path"]].append(i)
    for f in files:
        if "compare_to" not in f:
            continue
        entry = dict(source=f["compare_to"], derived=f["path"], result="unresolved")
        checks.append(entry)
        left = by_name[f["compare_to"]]
        right = by_name[f["path"]]
        if len(left) != 1 or len(right) != 1 or items[left[0]]["kind"] != "spectrum":
            entry["reason"] = "select one uninterrupted source and one derived series"
            continue
        i, j = left[0], right[0]
        a, b = items[i], items[j]
        x, y, t, q = a["_x"], a["_y"], b["_x"], b["_y"]
        entry.update(a=i, b=j, points=len(q), x=[float(t[0]), float(t[-1])])
        if t[0] < x[0] or t[-1] > x[-1]:
            entry["reason"] = "outside source domain"
            continue
        if b["kind"] == "spectrum":
            idx = np.searchsorted(x, t)
            if not np.array_equal(x[idx], t):
                entry["reason"] = "source sample locations differ"
                continue
            error = y[idx] - q
            entry.update(
                result="same_values" if not error.any() else "different_values",
                differing_points=int(np.count_nonzero(error)),
                first_source_record=int(a["first"] + a["direction"] * idx[0]),
                last_source_record=int(a["first"] + a["direction"] * idx[-1]),
            )
        elif b.get("xlim") and b.get("ylim"):
            error = np.interp(t, x, y) - q
            pixel = abs(b["ylim"][1] - b["ylim"][0]) / (b["plot_height"] - 1)
            entry.update(
                result="measured_plot_error",
                rmse_px=float(np.sqrt(np.mean(error**2)) / pixel),
            )
        else:
            entry["reason"] = "plot needs a linear axis calibration"
            continue
        entry.update(max_abs=float(np.max(np.abs(error))), rmse=float(np.sqrt(np.mean(error**2))))
    return checks


def stacked_residuals(items, allowed):
    """Aligned color traces: distributed high-frequency agreement, not matching peaks."""
    groups = defaultdict(list)
    for i, o in enumerate(items):
        if "frame" in o:
            groups[o["file"], o.get("parent"), tuple(o["frame"])].append(i)
    for indices in groups.values():
        for i, j in combinations_with_replacement(indices, 2):
            a, b = items[i], items[j]
            if i == j or not allowed(i, j) or a["ink"] == b["ink"]:
                continue
            start = max(a["_x"][0], b["_x"][0])
            stop = min(a["_x"][-1], b["_x"][-1])
            if stop - start < 191:
                continue
            traces = []
            for obj in [a, b]:
                y = obj["_y"][(obj["_x"] >= start) & (obj["_x"] <= stop)]
                traces.append(y)
            p, q = traces
            if len(p) != len(q) or abs(np.median(p - q)) < 12:
                continue
            scores = []
            for u, v in zip(np.array_split(p, 4), np.array_split(q, 4)):
                signals = []
                for z in (u, v):
                    noise = z - cv.blur(z[None], (11, 1))[0]
                    mid = np.median(noise)
                    scale = np.median(abs(noise - mid))
                    if scale < 0.55 or (np.diff(np.sign(np.diff(z))) != 0).sum() < len(z) * 0.30:
                        break
                    signals.append(np.clip((noise - mid) / scale, -2.5, 2.5))
                if len(signals) == 2:
                    scores.append(float(corr(*signals)))
            if (
                len(scores) == 4
                and min(scores) > 0.70
                and np.median(scores) > 0.84
                and corr(np.diff(p), np.diff(q)) > 0.72
            ):
                yield dict(
                    kind="stacked-residual",
                    a=i,
                    b=j,
                    points=len(p),
                    pixel_interval=[float(start), float(stop)],
                    quarter_correlations=scores,
                    caution="displayed fine structure only; inspect baseline, common processing and color separation",
                )
