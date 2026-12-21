"""Bounded tests on indicated areas, never classifications of authenticity."""

import re
from collections import defaultdict
from itertools import combinations

import cv2 as cv
import numpy as np

from .vision import panels
from .workbook import col, letters


def corr(a, b):
    a = a.astype(float).ravel()
    b = b.astype(float).ravel()
    a -= a.mean()
    b -= b.mean()
    den = float(np.linalg.norm(a) * np.linalg.norm(b))
    return round(float(a @ b) / den, 5) if den > 1e-12 else 0.0


def numeric(x, y):
    """Same order verified on withheld points, or a high precision multiset."""
    if len(x) != len(y) or len(x) < 5 or not np.isfinite(x + y).all():
        return
    x = x.astype(float)
    y = y.astype(float)
    if (
        min(np.ptp(x), np.ptp(y)) < 1e-6
        or min(len(set(x)), len(set(y))) < 4
        or min(np.ptp(np.diff(x)), np.ptp(np.diff(y))) < 1e-7
    ):
        return
    diff = y - x
    # Defer grid, unit and formula explanations to the full queue.
    if np.max(abs(abs(diff) - 273.15)) < 1e-7 or np.max(abs(x + y - 100)) < 1e-7:
        return
    close = abs(diff) <= 1e-10
    n = len(x)
    if close.all():
        return {"pattern": "same", "n": n}
    if np.max(abs(np.sort(y) - np.sort(x))) < 1e-10 and np.max(abs(x - x.round(3))) > 1e-8:
        return dict(pattern="permutation", n=n, aligned=int(close.sum()))
    if close.sum() >= 0.8 * n and len(set(x[close])) >= 4:
        return dict(pattern="partial", n=n, changed=(np.flatnonzero(~close) + 1).tolist()[:12])
    if np.ptp(diff) > 1e-6:
        for unit in (1.0, 0.1):
            d = diff / unit
            ties = abs(d - np.round(d)) < 1e-7
            fractions = (x / unit % 1).round(6)
            if (
                ties.sum() >= max(5, 0.85 * n)
                and len(set(fractions[ties])) >= 4
                and (n >= 9 or np.max(abs(fractions - fractions.round(2))) > 1e-7)
            ):
                return dict(
                    pattern="fractional",
                    n=n,
                    unit=unit,
                    support=int(ties.sum()),
                    changed=int((ties & ~close).sum()),
                    lag_control=int(
                        (
                            abs((np.roll(y, 1) - x) / unit - np.rint((np.roll(y, 1) - x) / unit))
                            < 1e-7
                        ).sum()
                    ),
                )
    mid = (n + 1) // 2
    if np.ptp(x[:mid]) < 1e-8:
        return
    u = x[:mid] - np.mean(x[:mid])
    v = y[:mid] - np.mean(y[:mid])
    a = float((u @ v) / (u @ u))
    b = float((y[:mid] - a * x[:mid]).mean())
    if abs(a) < 1e-6 or abs(a) > 1e6:
        return
    if (
        abs(b) < 1e-7
        and a > 0
        and any(abs(t - round(t)) < 1e-7 and 2 <= round(t) <= 100 for t in (a * a, 1 / (a * a)))
    ):
        return
    err = abs(y - (x * a + b))
    if max(err) < 1e-7 and len(set(np.diff(x).round(5))) >= 3:
        return dict(
            pattern="affine",
            gain=a,
            offset=b,
            n=n,
            held_out=n - mid,
            max_error=float(max(err[mid:])),
            lag_error=float(np.median(abs(np.roll(y, 1) - x * a - b))),
        )


def number_hints(blocks, limit=12000):
    """Index small runs by sorted values, anchor shapes and quantized suffixes."""
    postings = defaultdict(list)
    seen = set()
    for i, (where, x) in enumerate(blocks):
        if not 5 <= len(x) <= 180 or len(set(x)) < 4:
            continue
        if np.max(abs(x - x.round())) < 1e-8 and len(x) < 10:
            continue
        rank = np.sort(x).round(8)
        keys = [("rank", rank.tobytes())]
        if np.ptp(np.diff(x)) > 1e-7:
            if np.max(abs(x - x.round())) > 1e-6:
                for mul in (1, 10):
                    t = ((x * mul) % 1).round(6)
                    for h in [0, len(x) - 5]:
                        if len(set(t[h : h + 5])) >= 4:
                            keys.append(("fraction", mul, h, t[h : h + 5].tobytes()))
            if abs(x[1] - x[0]) > 1e-7:
                keys.append(("slope", ((x[2:5] - x[0]) / (x[1] - x[0])).round(5).tobytes()))
            if len(x) <= 10 and np.max(abs(x - x.round(1))) > 1e-6:
                for j in range(len(x)):
                    keys.append(("omit", j, np.delete(x, j).round(7).tobytes()))
        for k in keys:
            group = postings[len(x), k]
            for j in group:
                if i == j or (i, j) in seen:
                    continue
                if len(seen) >= limit:
                    yield dict(kind="gap", reason="numerical pair limit")
                    return
                seen.add((i, j))
                other, y = blocks[j]
                hit = numeric(y, x)
                if hit:
                    yield dict(kind="numbers", left=other, right=where, **hit)
            if len(group) < 5:
                group.append(i)


def blocks(records, ident, limit=1800):
    """Read sparse cell captures without bridging omissions or using formulas."""
    import json

    lines = defaultdict(list)
    for r in records:
        sheet, addr, kind, val = json.loads(r)
        if kind != "number":
            continue
        m = re.fullmatch(r"([A-Z]+)([0-9]+)", addr)
        c = col(m[1])
        row = int(m[2])
        if row <= 1000:
            lines[sheet, "row", row].append((c, float(val)))
        lines[sheet, "col", c].append((row, float(val)))
    count = 0
    for (s, axis, k), values in lines.items():
        if len(values) < 5:
            continue
        start = 0
        for stop in range(1, len(values) + 1):
            if stop < len(values) and values[stop][0] == values[stop - 1][0] + 1:
                continue
            if 5 <= stop - start <= 180:
                first = values[start][0]
                last = values[stop - 1][0]
                loc = (
                    f"{letters(first)}{k}:{letters(last)}{k}"
                    if axis == "row"
                    else f"{letters(k)}{first}:{letters(k)}{last}"
                )
                yield [ident, s, loc], np.array([p[1] for p in values[start:stop]])
                count += 1
                if count >= limit:
                    return
            start = stop


def background(g):
    """Test coherent local steps on the background, in both directions."""
    out = []
    for axis, a in [("x", g.T), ("y", g)]:
        if min(a.shape) < 24:
            continue
        # Suppress edges around dark bands, white borders and saturation.
        middle = float(np.median(a))
        ok = (abs(a.astype(np.float32) - middle) < 28) & (a > 10) & (a < 253)
        n, w = a.shape
        width = max(18, min(110, w // 3))
        for lo in range(0, w - width + 1, max(1, width // 2)):
            z = a[:, lo : lo + width].astype(np.float32)
            mask = ok[:, lo : lo + width]
            # Ignore dark ridges and their immediate halo; a band itself is not a seam.
            shadow = cv.dilate((z < middle - 11).astype(np.uint8), np.ones((7, 5), np.uint8))
            mask = mask & (shadow == 0)
            # A local blank must flank both sides of the edge.
            m = mask[4:-2] & mask[2:-4] & mask[6:] & mask[:-6]
            count = m.sum(axis=1)
            delta = (z[4:-2] + z[6:] - z[2:-4] - z[:-6]) * 0.5
            jump = (delta * m).sum(axis=1) / np.maximum(count, 1)
            supported = ((delta * np.sign(jump)[:, None] >= 1.5) & m).sum(1)
            cut = max(1.5, 6 * float(np.median(abs(jump))))
            valid = (count > 0.60 * width) & (supported > 0.57 * count) & (abs(jump) > cut)
            valid[: max(5, n // 24)] = False
            valid[-max(5, n // 24) :] = False
            for _ in range(2):
                if not valid.any():
                    break
                idx = int(np.argmax(abs(jump) * valid))
                valid[max(0, idx - 5) : idx + 6] = False
                out.append(
                    dict(
                        axis=axis,
                        position=idx + 3,
                        span=[lo, lo + width],
                        step=round(float(jump[idx]), 2),
                        flank_pixels=int(count[idx]),
                    )
                )
    keep = []
    for entry in sorted(out, key=lambda v: -abs(v["step"])):
        if not any(
            q["axis"] == entry["axis"] and abs(q["position"] - entry["position"]) < 5 for q in keep
        ):
            keep.append(entry)
    return keep[:3]


def strips(g):
    boxes = panels(g)
    for x, y, w, h in boxes:
        if w < 125 or h < 30 or w / h < 2.3:
            continue
        a = g[y : y + h, x : x + w]
        for lo, hi in bands((a < 50).mean(axis=1) < 0.82):
            if hi - lo < 24 or w / (hi - lo) < 2.3:
                continue
            core = a[lo:hi]
            if np.mean(core > 245) > 0.82 or np.std(core) < 4:
                continue
            yield [x, y + int(lo), w, int(hi - lo)], core


def bands(active):
    points = np.flatnonzero(np.diff(np.r_[False, active, False]))
    return zip(points[::2], points[1::2])


def strip(a, b):
    """Two separated correspondences on a narrow common edge, with an off-shift control."""
    best = None
    for axis, u, v in [("x", a, b), ("y", a.T, b.T)]:
        if min(*u.shape, *v.shape) < 56:
            continue
        w = min(20, max(9, int(min(u.shape[1], v.shape[1]) * 0.08)))
        h = min(24, u.shape[0] // 5)
        for direction in [1, -1]:
            l, r = (u, v) if direction == 1 else (v, u)
            samples = []
            for y in (int(0.19 * l.shape[0]), int(0.58 * l.shape[0])):
                tile = l[y : y + h, -w - 3 : -3].astype(np.float32)
                if tile.std() < 9:
                    break
                window = r[:, 2 : 2 + 4 * w].astype(np.float32)
                if window.shape[1] < w:
                    break
                scores = cv.matchTemplate(window, tile, cv.TM_CCOEFF_NORMED)
                _, peak, _, (cx, cy) = cv.minMaxLoc(scores)
                if peak < 0.82:
                    break
                paired = window[cy : cy + h, cx : cx + w]
                hp = lambda t: t - cv.GaussianBlur(t, (0, 0), 1.7)
                detail = corr(hp(tile), hp(paired))
                wrong = corr(hp(tile), hp(np.roll(paired, 5, axis=0)))
                if detail < 0.68 or detail - wrong < 0.35:
                    break
                samples.append((cx + 2 - (l.shape[1] - w - 3), cy - y, detail, wrong))
            if len(samples) == 2 and max(abs(samples[0][k] - samples[1][k]) for k in (0, 1)) <= 2:
                best = dict(
                    axis=axis, direction=direction, tile_wh=[w, h], offset_detail_control=samples
                )
    return best


def narrow(g):
    # Split stacked fields at whitespace. Coordinates always refer to the rendered view.
    boxes = []
    for x, y, w, h in panels(g):
        if min(w, h) < 64 or max(w, h) > 650:
            continue
        region = g[y : y + h, x : x + w]
        for lo, hi in bands((region > 244).mean(axis=1) < 0.84):
            if hi - lo < 64:
                continue
            patch = region[lo:hi]
            if np.mean(patch > 242) > 0.35 or np.std(patch) < 14:
                continue
            boxes.append(([x, y + int(lo), w, int(hi - lo)], patch))
    for (p, a), (q, b) in combinations(boxes[:24], 2):
        if abs(p[2] - q[2]) > 0.10 * p[2] or abs(p[3] - q[3]) > 0.10 * p[3]:
            continue
        hit = strip(a, b)
        if hit:
            yield dict(kind="narrow", left=p, right=q, **hit)


def noise(x, y):
    """Reject smooth common peaks. Compare residuals on contiguous valid steps only."""
    if len(x) < 70 or len(x) != len(y):
        return
    dx, dy = np.diff(x), np.diff(y)
    use = np.isfinite(dx + dy)
    for a in (x, y):
        valid = np.isfinite(a)
        if valid.sum() < 64:
            return
        low, high = np.percentile(a[valid], [12, 88])
        ok = (a >= low) & (a <= high)
        use &= ok[:-1] & ok[1:]
    if use.sum() < 34:
        return
    a, b = dx[use], dy[use]
    if min(np.std(a), np.std(b)) < 0.25:
        return
    score = corr(a, b)
    null = max(corr(a, np.roll(b, k)) for k in (-5, -3, 3, 5))
    parts = [corr(a[t], b[t]) for t in np.array_split(np.arange(len(a)), 3)]
    if score > 0.72 and score - null > 0.32 and min(parts) > 0.40:
        return dict(detail=score, control=null, valid=int(use.sum()), parts=parts)


def plots(img):
    """Keep data coordinates in the source view. No gap filling or trace reordering by name."""
    if img.ndim != 3 or min(img.shape[:2]) < 130:
        return
    gray = cv.cvtColor(img, cv.COLOR_BGR2GRAY)
    if np.mean(gray > 226) < 0.45:
        return
    edges = (gray < 190).astype(np.uint8)
    boxes = cv.connectedComponentsWithStats(edges)[2][1:]
    for x, y, w, h, area in sorted(boxes.tolist(), key=lambda z: -z[2] * z[3])[:24]:
        if w < 145 or h < 80 or area > 0.4 * w * h:
            continue
        cut = edges[y : y + h, x : x + w]
        row = np.where(cut.mean(1) > 0.72)[0]
        cols = np.where(cut.mean(0) > 0.65)[0]
        if len(row) < 2 or len(cols) < 2 or np.ptp(row) < h * 0.72 or np.ptp(cols) < w * 0.8:
            continue
        x += int(cols[0]) + 4
        y += int(row[0]) + 4
        w = int(np.ptp(cols)) - 7
        h = int(np.ptp(row)) - 7
        part = img[y : y + h, x : x + w]
        hue, sat, val = cv.split(cv.cvtColor(part, cv.COLOR_BGR2HSV))
        active = (sat > 34) & (val > 32)
        if active.mean() > 0.42:
            continue
        # Re-estimate dominant inks per frame. Find dark traces independently of saturation.
        counts = np.bincount(hue[active], minlength=180)
        representative = []
        for k in np.argsort(-counts):
            if counts[k] < w * 0.14 or len(representative) >= 12:
                break
            if all(min(abs(int(k) - q), 180 - abs(int(k) - q)) > 8 for q in representative):
                representative.append(int(k))
        curves = []
        seen = 0
        for k in representative + [None]:
            mask = (
                (val < 155) & (sat < 38)
                if k is None
                else active & (abs((hue.astype(int) - k + 90) % 180 - 90) <= 7)
            )
            if mask.any(0).mean() < 0.52:
                continue
            cc = cv.connectedComponentsWithStats(
                cv.morphologyEx(mask.astype("uint8"), cv.MORPH_CLOSE, np.ones((3, 3), np.uint8))
            )
            for j, (l, t, bw, bh, _) in enumerate(cc[2][1:].tolist(), 1):
                if bw < w * 0.52 or bh < 4:
                    continue
                seen += 1
                yy, xx = np.nonzero((cc[1] == j) & mask)
                n = np.bincount(xx, minlength=w)
                if np.mean(n > 0) < 0.64 or np.median(n) > h * 0.14:
                    continue
                top = np.full(w, h)
                bot = np.zeros(w)
                np.minimum.at(top, xx, yy)
                np.maximum.at(bot, xx, yy)
                if np.mean(bot - top + 1 > n + 4) > 0.09:
                    continue
                line = np.bincount(xx, weights=yy, minlength=w) / np.maximum(n, 1)
                line[n == 0] = np.nan
                curves.append((k, [x + l, y + t, bw, bh], line))
        if curves or seen:
            yield [x, y, w, h], curves, seen


def residual_windows(a, b):
    """Search corresponding windows and verify away from shared strong peaks."""
    if len(a) != len(b):
        return
    for k in range(0, len(a) - 71, 36):
        hit = noise(a[k : k + 96], b[k : k + 96])
        if hit:
            yield dict(start=k, end=min(k + 96, len(a)), **hit)


def family_pairs(frames):
    """Compare ranked curve shapes on a display grid. Explicitly flag different time bases."""
    signatures = []
    for key, box, curves in frames:
        rows = []
        for hue, area, y in curves:
            xs = np.linspace(0.04, 0.96, 48)
            ix = np.rint(xs * (len(y) - 1)).astype(int)
            z = y[ix]
            if np.isfinite(z).sum() < 40:
                continue
            valid = z[np.isfinite(z)]
            span = np.ptp(valid)
            if span < max(5, 0.06 * box[3]):
                continue
            rows.append((area, hue, (z - valid.min()) / span))
        if len(rows) >= 2:
            signatures.append((key, box, rows))
    for j, (right, b, y) in enumerate(signatures):
        for left, a, x in signatures[max(0, j - 100) : j]:
            if left == right:
                continue
            possible = []
            for (c, h, u), (d, k, v) in [(p, q) for p in x[:12] for q in y[:12]]:
                good = np.isfinite(u + v)
                if good.sum() < 35:
                    continue
                r = corr(u[good], v[good])
                err = float(np.mean(abs(u[good] - v[good])))
                if r > 0.975 and err < 0.078:
                    possible.append((round(err, 4), c, d, r, h, k))
            group = []
            used = set()
            for err, c, d, r, h, k in sorted(possible, key=lambda p: p[0]):
                if ("L", tuple(c)) in used or ("R", tuple(d)) in used:
                    continue
                group.append(dict(box_a=c, box_b=d, hues=[h, k], shape=r, mae=err))
                used.update([("L", tuple(c)), ("R", tuple(d))])
            if len(group) >= 2:
                yield dict(
                    kind="family",
                    left=left,
                    right=right,
                    box_a=a,
                    box_b=b,
                    pairs=group,
                    caution="shape only; check physical axes, common dye, kinetics and preprocessing",
                )


def inspect_view(key, img, frames):
    g = cv.cvtColor(img, cv.COLOR_BGR2GRAY)
    for hit in grid_matches(g):
        yield dict(hit, view=key)
    for hit in narrow(g):
        yield dict(hit, view=key)
    for box, region in strips(g):
        x, y, w, h = box
        # Report low contrast as a coverage request, not as a seam.
        if np.std(region) < 4:
            continue
        result = background(region)
        if result:
            yield dict(
                kind="flank",
                view=key,
                box=box,
                steps=result,
                caution="verify on original; band boundaries, exposure and JPEG grids are controls",
            )
    for box, curves, seen in plots(img):
        if len(curves) < 2 or len(curves) < seen:
            yield dict(
                kind="gap",
                view=key,
                box=box,
                reason="check trace count",
                resolved=len(curves),
                components=seen,
            )
        frames.append((key, box, curves))
        for (u, b1, a), (v, b2, b) in combinations(curves[:12], 2):
            if abs(np.nanmedian(a - b)) < 6:
                continue
            windows = list(residual_windows(a, b))
            if not windows:
                # Low-resolution ink: require three non-overlapping, non-peak
                # windows and compare against a shifted control on the same grid.
                weak = []
                for l in range(0, len(a) - 59, 80):
                    dx, dy = (np.diff(z[l : l + 80]) for z in (a, b))
                    keep = np.isfinite(dx + dy) & (abs(dx) < 3) & (abs(dy) < 3)
                    if keep.sum() < 36:
                        continue
                    p, q = dx[keep], dy[keep]
                    if min(p.std(), q.std()) < 0.25:
                        continue
                    value = corr(p, q)
                    null = max(corr(p, np.roll(q, k)) for k in (-7, -4, 4, 7))
                    if value > 0.52 and value - null > 0.33:
                        weak.append(
                            dict(
                                start=l,
                                end=l + len(dx) + 1,
                                valid=int(keep.sum()),
                                detail=value,
                                control=null,
                            )
                        )
                if len(weak) >= 3:
                    windows = weak
            if windows:
                yield dict(
                    kind="off-peak",
                    view=key,
                    box=box,
                    hues=[u, v],
                    box_a=b1,
                    box_b=b2,
                    windows=windows[:5],
                    caution="display pixels only; verify sampling and a shared baseline",
                )


def grid_matches(g):
    """Recover dense microscopy grids whose one-pixel gutters fused during morphology."""

    def lines(axis):
        cuts = [(int(l), int(r)) for l, r in bands((g < 243).mean(axis) > 0.51) if r - l > 50]
        if not 2 <= len(cuts) <= 12:
            return []
        unit = min(r - l for l, r in cuts)
        out = []
        for a, b in cuts:
            count = round((b - a) / unit)
            if count > 4 or abs((b - a) / unit - count) > 0.09:
                return []
            q = np.linspace(a, b, count + 1).round().astype(int)
            out.extend(zip(q[:-1].tolist(), q[1:].tolist()))
        return out

    xs, ys = lines(0), lines(1)
    if not xs or not ys or not 6 <= len(xs) * len(ys) <= 48:
        return
    entries = []
    for x, u in xs:
        for y, v in ys:
            a = g[y:v, x:u]
            if np.std(a) < 10 or np.mean(a > 242) > 0.5:
                continue
            thumb = cv.resize(a, (80, 64), interpolation=cv.INTER_AREA)
            entries.append(([x, y, u - x, v - y], thumb))
    candidates = []
    for (left, a), (right, b) in combinations(entries, 2):
        for turn in [0, 1, 2, 3]:
            rotated = cv.resize(np.rot90(a, turn), (80, 64))
            peak = cv.matchTemplate(b, rotated[8:-8, 10:-10], cv.TM_CCOEFF_NORMED)
            _, score, _, (dx, dy) = cv.minMaxLoc(peak)
            if score > 0.48:
                candidates.append((score, left, right, turn, dx - 10, dy - 8))
    for _, left, right, turn, dx, dy in sorted(candidates, reverse=True)[:10]:

        def crop(box):
            x, y, w, h = box
            return cv.resize(g[y : y + h, x : x + w], (160, 128), interpolation=cv.INTER_AREA)

        a = cv.resize(np.rot90(crop(left), turn), (160, 128))
        b = crop(right)
        mask = np.zeros_like(a)
        mask[12:-12, 15:-15] = 1
        m = np.float32([[1, 0, 2 * dx], [0, 1, 2 * dy]])
        try:
            _, m = cv.findTransformECC(a, b, m, cv.MOTION_AFFINE, (3, 50, 0.0001), mask, 3)
        except cv.error:
            continue
        if not 0.67 < np.linalg.det(m[:, :2]) < 1.5:
            continue

        def warp(x):
            return cv.warpAffine(x, m, (160, 128), flags=cv.INTER_LINEAR | cv.WARP_INVERSE_MAP)

        support = mask * warp(mask) > 0
        if support.sum() < 9800:
            continue

        def detail(x):
            return x.astype("float32") - cv.GaussianBlur(x, (0, 0), 2)

        aligned = warp(b)
        h1, h2 = detail(a), detail(aligned)
        r = corr(h1[support], h2[support])
        tiles = [
            corr(t[m], s[m])
            for t, s, m in zip(
                np.array_split(h1, 4), np.array_split(h2, 4), np.array_split(support, 4)
            )
            if m.sum() > 600
        ]
        if (
            r > 0.48
            and sum(t > 0.36 for t in tiles) >= 3
            and r - corr(h1[support], np.roll(h2, 6, axis=1)[support]) > 0.25
        ):
            yield dict(
                kind="grid",
                left=left,
                right=right,
                turn_ccw=90 * turn,
                detail=r,
                tiles=tiles,
                shift=corr(h1[support], np.roll(h2, 6, axis=1)[support]),
            )
