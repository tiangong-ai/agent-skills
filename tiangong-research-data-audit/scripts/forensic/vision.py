"""Image and plot candidate extraction. All boxes are x, y, width, height."""

from collections import defaultdict
from hashlib import sha256
from itertools import combinations

import cv2 as cv
import numpy as np

from .spectrum import series

SIDE = 640
MAX_FEATURES = 320


def gray(image):
    if image.dtype == np.uint16:
        image = (image >> 8).astype(np.uint8)
    if image.dtype != np.uint8:
        raise ValueError("expected an 8 or 16 bit image")
    if image.ndim == 2:
        return image
    if image.shape[2] == 4:
        alpha = image[:, :, 3].astype(np.uint16)
        g = cv.cvtColor(image, cv.COLOR_BGRA2GRAY)
        return (255 - (255 - g) * alpha // 255).astype(np.uint8)
    return cv.cvtColor(image, cv.COLOR_BGR2GRAY)


def fit(image, size=SIDE):
    k = min(1.0, size / max(image.shape[:2]))
    if k == 1.0:
        return image
    return cv.resize(image, None, fx=k, fy=k, interpolation=cv.INTER_AREA)


def _bands(active):
    cut = np.flatnonzero(np.diff(np.r_[False, active, False]))
    return zip(cut[::2], cut[1::2])


def panels(g):
    """Split sufficiently large disjoint photographic panels separated by gutters."""
    small = fit(g, 1200)
    h, w = small.shape
    mask = (small < 237).astype(np.uint8)
    clean = cv.morphologyEx(mask, cv.MORPH_OPEN, np.ones((4, 4), np.uint8))
    clean = cv.morphologyEx(clean, cv.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    # Keep narrow white gutters between adjacent subfigures, even inside rows
    # of different widths. Closing alone would join all panels in a row.
    for y0, y1 in _bands(np.mean(clean, axis=1) > 0.14):
        if y1 - y0 > 48:
            clean[y0:y1, np.mean(small[y0:y1] > 244, axis=0) > 0.86] = 0
    _, _, boxes, _ = cv.connectedComponentsWithStats(clean)
    selected = []
    for x, y, bw, bh, area in boxes[1:].tolist():
        if min(bw, bh) < 52 or area < h * w * 0.012 or area < 0.52 * bw * bh:
            continue
        sx, sy = g.shape[1] / w, g.shape[0] / h
        selected.append(
            [
                round(x * sx),
                round(y * sy),
                round((x + bw) * sx) - round(x * sx),
                round((y + bh) * sy) - round(y * sy),
            ]
        )
    return sorted(selected, key=lambda box: (box[1], box[0])) if 2 <= len(selected) <= 48 else []


def _corner_mask(thumb):
    h, w = thumb.shape
    mask = np.ones_like(thumb)
    margin = round(h * 0.14)
    edge = round(w * 0.29)
    mask[:margin, :edge] = mask[:margin, -edge:] = 0
    mask[-margin:, :edge] = mask[-margin:, -edge:] = 0
    return mask


def _annotation_mask(thumb):
    """Mask corner annotations, solid dark/white instrument bars, and uniform bimodal label boxes."""
    h, w = thumb.shape
    base_mask = _corner_mask(thumb)
    # Avoid masking genuine dark-field/bright-field interiors where most rows are extreme.
    mid = thumb[h // 4 : max(h // 4 + 1, 3 * h // 4)]
    if float(np.mean((mid < 38) | (mid > 240))) >= 0.65:
        return base_mask
    extra = base_mask.copy()
    strip_max = max(8, round(h * 0.16))
    strip_min = max(6, round(h * 0.035))

    def _bar_rows(band):
        dark_row = (band < 32).mean(axis=1)
        white_row = (band > 248).mean(axis=1)
        mid_row = ((band > 45) & (band < 225)).mean(axis=1)
        return ((dark_row > 0.78) | (white_row > 0.85)) & (mid_row < 0.14)

    # Evaluate only the top/bottom border bands (not the entire image) to keep overhead near zero.
    bot_flags = _bar_rows(thumb[h - strip_max :])
    bot = 0
    while bot < strip_max and bot_flags[strip_max - 1 - bot]:
        bot += 1
    if bot >= strip_min:
        extra[max(0, h - bot - 2) :, :] = 0
    top_flags = _bar_rows(thumb[:strip_max])
    top = 0
    while top < strip_max and top_flags[top]:
        top += 1
    if top >= strip_min:
        extra[: min(h, top + 2), :] = 0
    # Strict uniform bimodal label boxes touching top or bottom borders (never bright textured specimens).
    band_h = max(12, round(h * 0.18))
    for y0, y1, touch_top in ((0, band_h, True), (h - band_h, h, False)):
        band = thumb[y0:y1]
        for is_white, binary in ((True, (band > 248).astype(np.uint8)), (False, (band < 15).astype(np.uint8))):
            if not binary.any():
                continue
            _, _, boxes, _ = cv.connectedComponentsWithStats(binary)
            for bx, by, bw, bh, area in boxes[1:].tolist():
                touches = (by <= 2) if touch_top else (by + bh >= (y1 - y0) - 2)
                if not (
                    touches
                    and bw >= 32
                    and 12 <= bh <= round(h * 0.15)
                    and bw >= 1.5 * bh
                    and area >= 0.70 * bw * bh
                    and area <= 0.12 * h * w
                ):
                    continue
                patch = band[by : by + bh, bx : bx + bw]
                midtone_frac = float(np.mean((patch > 45) & (patch < 225)))
                dominant_frac = float(np.mean(patch > 248 if is_white else patch < 15))
                if midtone_frac < 0.12 and dominant_frac >= 0.72:
                    extra[
                        max(0, y0 + by - 3) : min(h, y0 + by + bh + 3),
                        max(0, bx - 3) : min(w, bx + bw + 3),
                    ] = 0
    return extra if extra.mean() >= 0.45 else base_mask


def _extract_sift_raw(thumb, mask, nfeatures=MAX_FEATURES):
    return cv.SIFT_create(
        nfeatures=nfeatures, contrastThreshold=0.025
    ).detectAndCompute(thumb, mask)


def _extract_sift_masked(thumb, mask, nfeatures=MAX_FEATURES):
    sift_in = thumb.copy()
    unmasked = thumb[mask > 0]
    if unmasked.size:
        sift_in[mask == 0] = int(np.median(unmasked))
    sift_mask = cv.erode(
        mask, np.ones((7, 7), np.uint8), borderType=cv.BORDER_CONSTANT, borderValue=1
    )
    return cv.SIFT_create(
        nfeatures=nfeatures, contrastThreshold=0.025
    ).detectAndCompute(sift_in, sift_mask)


def make_image(image, label, **meta):
    g = gray(image)
    h, w = g.shape
    if min(h, w) < 32:
        raise ValueError("image below 32 pixels")
    thumb = fit(g).copy()
    # Preserve original bit depth, channels and orientation for the exact branch.
    digest = sha256(str((image.dtype, image.shape)).encode() + image.tobytes()).hexdigest()
    texture = float(np.mean(thumb < 235))
    photo = texture > 0.25 and np.mean((thumb > 15) & (thumb < 237)) > 0.16
    obj = dict(
        kind="image",
        label=label,
        width=w,
        height=h,
        pixels=digest,
        photo=bool(photo),
        _thumb=thumb,
        **meta,
    )
    if photo and "crop" in meta:
        if image.ndim == 3 and thumb.mean() < 110:
            means = fit(image[:, :, :3], 100).reshape(-1, 3).mean(axis=0)
            if means.max() > 2 * means.min():
                obj["channel"] = int(means.argmax()) if means.max() > 2 * np.sort(means)[1] else -1
        if fill_texture(thumb):
            obj["periodic_fill"] = True
    pt_coords = None
    desc = None
    if photo and thumb.std() >= 6:
        base_mask = _corner_mask(thumb)
        mask = _annotation_mask(thumb)
        if np.array_equal(mask, base_mask):
            # Bit-for-bit parity with standard corner-masked SIFT when no banner/bar is present.
            points, desc = _extract_sift_raw(thumb, base_mask, MAX_FEATURES)
            if desc is not None and len(desc):
                pt_coords = np.float32([p.pt for p in points[:MAX_FEATURES]])
        else:
            # Banner/bar detected: extract clean interior features without text starvation,
            # then run SIFT ONLY on the tight bounding box(es) of newly masked border regions
            # (<=16% of pixels, ~2 ms instead of a second full-image SIFT pass) so runtime stays
            # near HEAD while genuine border specimens retain full recall.
            points, desc = _extract_sift_masked(thumb, mask, MAX_FEATURES)
            removed = (base_mask > 0) & (mask == 0)
            extra_pts = []
            extra_desc = []
            if removed.any():
                th, tw = thumb.shape
                # Separate top and bottom border strips so a crop never spans the full interior!
                mid_y = th // 2
                for sy0, sy1 in ((0, mid_y), (mid_y, th)):
                    sub_rem = removed[sy0:sy1]
                    if not sub_rem.any():
                        continue
                    ys, xs = np.nonzero(sub_rem)
                    y0 = max(0, sy0 + int(ys.min()) - 12)
                    y1 = min(th, sy0 + int(ys.max()) + 13)
                    x0 = max(0, int(xs.min()) - 12)
                    x1 = min(tw, int(xs.max()) + 13)
                    sub_img = thumb[y0:y1, x0:x1].copy()
                    sub_mask = removed[y0:y1, x0:x1].astype(np.uint8)
                    # Neutralize masked pixels outside the removed band so OpenCV's pre-mask retainBest
                    # does not spend the 128-feature budget on masked interior/corner texture.
                    active_px = sub_img[sub_mask > 0]
                    if active_px.size:
                        sub_img[sub_mask == 0] = int(np.median(active_px))
                    bp, bd = _extract_sift_raw(sub_img, sub_mask, 128)
                    if bd is not None and len(bd):
                        for kp, drow in zip(bp, bd):
                            extra_pts.append((kp.pt[0] + x0, kp.pt[1] + y0))
                            extra_desc.append(drow)
            if desc is None or len(desc) < 32:
                bp, bd = _extract_sift_raw(thumb, base_mask, MAX_FEATURES)
                if bd is not None and len(bd):
                    pt_coords = np.float32([p.pt for p in bp[:MAX_FEATURES]])
                    desc = bd[:MAX_FEATURES]
            elif extra_desc:
                keep_extra = min(128, len(extra_desc))
                keep_main = min(len(desc), MAX_FEATURES - keep_extra)
                pt_coords = np.vstack(
                    [
                        np.float32([p.pt for p in points[:keep_main]]),
                        np.float32(extra_pts[:keep_extra]),
                    ]
                )
                desc = np.vstack([desc[:keep_main], np.asarray(extra_desc[:keep_extra])])
            else:
                pt_coords = np.float32([p.pt for p in points[:MAX_FEATURES]])
    if desc is not None and pt_coords is not None and len(desc) >= 9:
        obj["_desc"] = desc[:MAX_FEATURES].astype(np.uint8)
        obj["_points"] = pt_coords[:MAX_FEATURES]
    return obj


def raster(image, label, warnings, xlim=None, ylim=None, **meta):
    """Recover well-separated, high-contrast traces; reject unresolved overlaps."""
    g = fit(gray(image), 1800)
    h, w = g.shape
    if min(w, h) < 50 or w < 160:
        return
    if np.mean(g > 225) < 0.45:
        return
    mask = (g < 225).astype(np.uint8)
    # Separate saturated lines before tracing. Never infer a continuation through an occlusion.
    if image.ndim == 3 and image.dtype == np.uint8:
        hue, sat, val = cv.split(cv.cvtColor(fit(image[:, :, :3], 1800), cv.COLOR_BGR2HSV))
        buckets = ((hue.astype(int) + 10) % 180) // 20
        strong = (sat > 85) & (val > 160)
        planes = []
        for group in np.unique(buckets[strong]):
            plane = (buckets == group) & strong
            if plane.any(axis=0).sum() > 0.6 * w:
                planes.append(plane)
        if planes:
            mask = (val < 171).astype(np.uint8)
            for group, plane in enumerate(planes, 1):
                yield from raster(
                    np.where(plane, 0, 255).astype(np.uint8),
                    f"{label} color {group}",
                    warnings,
                    xlim,
                    ylim,
                    **meta,
                )

    for shape in [(max(25, h // 3), 1), (1, max(45, w // 2))]:
        lines = cv.morphologyEx(mask, cv.MORPH_OPEN, np.ones(shape, np.uint8))
        mask[lines > 0] = 0
    # Exclude a long, slightly tilted ordinate if it joins stacked curves.
    left = mask[:, : max(1, round(w * 0.12))].sum(axis=0)
    if left.max() > 0.29 * h:
        mask[:, : min(w, int(np.flatnonzero(left > 0.29 * h)[-1]) + 3)] = 0
    joined = cv.morphologyEx(mask, cv.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    _, labels, boxes, _ = cv.connectedComponentsWithStats(joined)
    count = 0
    for c, (x, y, bw, bh, area) in enumerate(boxes[1:].tolist(), 1):
        if bw < max(96, 0.46 * w) or bh < 4 or area > 0.32 * h * w:
            continue
        if count >= 12:
            warnings.append(f"{label}: raster trace limit")
            break
        iy, ix = np.nonzero(
            (labels[y : y + bh, x : x + bw] == c) & (mask[y : y + bh, x : x + bw] > 0)
        )
        if not len(ix):
            continue
        n = np.bincount(ix, minlength=bw)
        if np.mean(n > 0) < 0.92 or np.median(n) > max(14, 0.18 * h):
            continue
        upper = np.full(bw, bh)
        lower = np.zeros(bw)
        np.minimum.at(upper, ix, iy)
        np.maximum.at(lower, ix, iy)
        # Multiple lines in the same component or extensive vertical features.
        if np.mean(lower - upper + 1 > n + 3) > 0.05:
            warnings.append(f"{label}: overlapping raster trace, manual digitization needed")
            continue
        u = np.arange(x, x + bw)
        v = np.bincount(ix, weights=iy, minlength=bw) / np.maximum(n, 1) + y
        v[n == 0] = np.nan
        if np.nanstd(v) < 0.8:
            continue
        sx, sy = image.shape[1] / w, image.shape[0] / h
        xx = u * sx if xlim is None else xlim[0] + (xlim[1] - xlim[0]) * u / (w - 1)
        yy = -v * sy if ylim is None else ylim[1] + (ylim[0] - ylim[1]) * v / (h - 1)
        count += 1
        yield from series(
            xx,
            yy,
            f"{label} line {count}",
            warnings,
            kind="raster",
            start=x,
            axis="pixel" if xlim is None else "user-linear",
            xlim=xlim,
            ylim=ylim,
            plot_height=int(image.shape[0]),
            pixel_box=[round(x * sx), round(y * sy), round(bw * sx), round(bh * sy)],
            median_width_px=round(float(np.median(n) * sy), 2),
            **meta,
        )


def objects(image, label, warnings, *, region=None, **meta):
    g = gray(image)
    if not region:
        yield from framed_traces(image, label, warnings, meta)
    boxes = [] if region else panels(g)
    if boxes:
        for n, box in enumerate(boxes, 1):
            x, y, w, h = box
            yield make_image(image[y : y + h, x : x + w], f"{label} panel {n}", crop=box, **meta)
    if not boxes or sum(w * h for _, _, w, h in boxes) < 0.58 * g.size:
        yield make_image(image, label, **meta)
    if (not region and not boxes) or (region and region.get("type") == "plot"):
        yield from raster(
            image,
            label,
            warnings,
            (region or {}).get("xlim"),
            (region or {}).get("ylim"),
            **meta,
        )


def mirror(d):
    # SIFT histograms: reflect the four cell rows and reverse orientation bins.
    return np.ascontiguousarray(
        d.reshape(-1, 4, 4, 8)[:, ::-1, :][:, :, :, [0, 7, 6, 5, 4, 3, 2, 1]].reshape(-1, 128)
    )


def local_pairs(images, stats):
    """Retrieve panel pairs with RootSIFT votes, never an N-by-N score matrix."""
    desc = np.vstack([o["_desc"] for o in images.values()]).astype(np.float32)
    ids = np.concatenate([np.full(len(obj["_desc"]), i, np.int32) for i, obj in images.items()])
    desc = np.sqrt(desc / np.maximum(1.0, desc.sum(axis=1, keepdims=True)))
    cv.setRNGSeed(1701)
    tree = cv.flann_Index(desc, dict(algorithm=1, trees=4))
    votes = []
    for start in range(0, len(ids), 8192):
        query = desc[start : start + 8192]
        own = ids[start : start + len(query)]
        for q in (query, mirror(query)):
            near, dist = tree.knnSearch(q, 4, params=dict(checks=24))
            other = ids[near]
            valid = other != own[:, None]
            k = valid.argmax(axis=1)
            idx = np.arange(len(own))
            keep = (
                valid.any(axis=1)
                & (k < 3)
                & (dist[idx, k] < 0.68 * dist[idx, np.minimum(k + 1, 3)])
            )
            a, b = own[keep], other[idx, k][keep]
            votes.append((np.minimum(a, b).astype(np.int64) << 32) | np.maximum(a, b))
    keys, counts = np.unique(np.concatenate(votes), return_counts=True)
    stats["visual_voted_pairs"] = int(len(keys))
    for k in keys[counts >= 3].tolist():
        yield (k >> 32, k & 0xFFFFFFFF)


def coordinates(item, points):
    h, w = item["_thumb"].shape
    x, y, bw, bh = cv.boundingRect(points.astype(np.float32))
    sx, sy = item["width"] / w, item["height"] / h
    return [round(x * sx), round(y * sy), round(bw * sx), round(bh * sy)]


def verify(a, b, flip, within):
    if "_desc" not in a or "_desc" not in b:
        return
    da, db = a["_desc"], b["_desc"]
    da = mirror(da) if flip else da
    pa, pb = a["_points"], b["_points"]
    src, dst = a["_thumb"], b["_thumb"]
    if flip:
        src = cv.flip(src, 1)
        pa = pa.copy()
        pa[:, 0] = src.shape[1] - 1 - pa[:, 0]
    matches = cv.BFMatcher(cv.NORM_L2).knnMatch(
        da.astype(np.float32), db.astype(np.float32), k=4 if within else 2
    )
    reverse = None
    if not within:
        reverse = cv.BFMatcher(cv.NORM_L2).match(db.astype(np.float32), da.astype(np.float32))
    good = []
    for k, group in enumerate(matches):
        if within:
            group = [m for m in group if np.linalg.norm(a["_points"][k] - pb[m.trainIdx]) > 24]
        if (
            len(group) >= 2
            and group[0].distance < 0.82 * group[1].distance
            and (within or reverse[group[0].trainIdx].trainIdx == k)
        ):
            good.append((k, group[0].trainIdx))
    if len(good) < 7:
        return
    i, j = np.array(good).T
    p, q = pa[i], pb[j]
    transform, mask = cv.estimateAffine2D(
        p,
        q,
        method=cv.RANSAC,
        ransacReprojThreshold=2.5,
        maxIters=900,
        confidence=0.995,
    )
    if (
        transform is None
        or np.linalg.det(transform[:, :2]) <= 0
        or np.linalg.cond(transform[:, :2]) > 2.2
    ):
        return
    keep = mask.ravel().astype(bool)
    limited = keep.sum() < 8
    if keep.sum() < 7 or keep.sum() < 0.25 * len(good):
        return
    p, q = p[keep], q[keep]
    if len(np.unique(np.round(q / 4), axis=0)) < 6:
        return
    if min(cv.contourArea(cv.convexHull(z)) for z in (p, q)) < 320:
        return
    for pts, frame in ((p, src), (q, dst)):
        x, y, w, h = cv.boundingRect(pts)
        area = w * h / frame.size
        limited |= max(w / h, h / w) > 6
        if min(w, h) < 30 or max(w / h, h / w) > 14:
            return
        if area < 0.018 or (
            area < 0.09
            and (
                (y + h < 0.22 * frame.shape[0] or y > 0.78 * frame.shape[0])
                or min(w, h) < 0.09 * min(frame.shape)
            )
        ):
            return
    # Verify texture on pixels around the consensus, not on the feature vectors.
    aligned = cv.warpAffine(src, transform, dst.shape[::-1])
    valid = cv.warpAffine(np.ones(src.shape, np.uint8), transform, dst.shape[::-1])
    region = cv.fillConvexPoly(np.zeros_like(dst), cv.convexHull(np.int32(q)), 1)
    check = (valid & region).astype(bool)
    if check.sum() < 300:
        return

    def detail(x):
        f = x.astype(np.float32)
        return (f - cv.GaussianBlur(f, (0, 0), 4.0))[check]

    u, v = detail(aligned), detail(dst)
    if min(u.std(), v.std()) < 1.8:
        return
    score = float(np.corrcoef(u, v)[0, 1])
    if not np.isfinite(score) or score < 0.71:
        return
    if flip:
        transform[:, 2] += transform[:, 0] * (src.shape[1] - 1)
        transform[:, 0] *= -1
        p[:, 0] = src.shape[1] - 1 - p[:, 0]
    detail_density = float(np.mean((np.abs(u) > 4) & (np.abs(v) > 4)))
    bright = float(np.mean(dst[check] > 244))
    if limited and (score < 0.90 or check.sum() < 4000 or detail_density < 0.60 or bright > 0.15):
        return
    return dict(
        kind="copy-move" if within else "overlap",
        mirror=flip,
        limited_support=bool(limited),
        detail_density=detail_density,
        brightness_fraction=bright,
        box_a=coordinates(a, p),
        box_b=coordinates(b, q),
        inliers=len(p),
        detail_correlation=score,
        thumbnail_affine=transform.tolist(),
        thumb_shapes=[list(src.shape), list(dst.shape)],
        verified_pixels=int(check.sum()),
    )


def oriented_pairs(images, allowed):
    """Recover low-keypoint whole images. Always label the comparison grayscale."""
    seen = defaultdict(list)
    for i, obj in images.items():
        thumb = obj["_thumb"]
        reduced = cv.resize(thumb, (48, 48), interpolation=cv.INTER_AREA)
        if reduced.std() < 5 or np.mean(reduced < 244) < 0.012:
            continue
        # Use an orientation-independent key then verify actual thumbnail pixels.
        variants = [np.rot90(z, k) for z in (reduced, reduced[:, ::-1]) for k in range(4)]
        key = min(np.packbits(v < v.mean()).tobytes() for v in variants)
        for j, other in seen[key][:12]:
            if not allowed(j, i) or obj["pixels"] == images[j]["pixels"]:
                continue
            for k, v in enumerate(variants):
                if cv.norm(v, other, cv.NORM_L2) > 48 * 4:
                    continue
                left = images[j]
                right = np.rot90(thumb[:, ::-1] if k >= 4 else thumb, k % 4)
                if (
                    abs((right.shape[1] / right.shape[0]) / (left["width"] / left["height"]) - 1)
                    > 0.02
                ):
                    continue
                x, y = (
                    cv.resize(z, (192, 192), interpolation=cv.INTER_AREA)
                    for z in (left["_thumb"], right)
                )
                if min(np.std(x), np.std(y)) < 4:
                    continue
                quality = float(np.corrcoef(x.ravel(), y.ravel())[0, 1])
                if quality > 0.994:
                    yield dict(
                        a=j,
                        b=i,
                        kind="reoriented",
                        mirror_b=k >= 4,
                        rotate_b_ccw=90 * (k % 4),
                        gray_correlation=quality,
                        box_a=[0, 0, left["width"], left["height"]],
                        box_b=[0, 0, obj["width"], obj["height"]],
                    )
                    break
            else:
                continue
            break
        seen[key].append((i, reduced))


def find(items, stats, all_pairs, allowed, memo, scope, papers):
    images = {i: v for i, v in enumerate(items) if v["kind"] == "image"}
    stats["images"] = len(images)
    stats["image_pairs_possible"] = len(images) * (len(images) - 1) // 2
    result = []
    stats["image_verifications_reused"] = 0

    def get(a, b, within=False):
        key = a["pixels"] + ":" + b["pixels"] + ":" + str(within)
        if key in memo:
            stats["image_verifications_reused"] += 1
            return memo[key]
        hit = verify(a, b, False, within)
        if not hit and not within:
            hit = verify(a, b, True, False)
        memo[key] = hit
        return hit

    # One representative per exact pixel group, but retain every occurrence.
    groups = defaultdict(list)
    for i, obj in images.items():
        groups[obj["pixels"]].append(i)
    exact_groups = defaultdict(list)
    for i, obj in images.items():
        if scope == "within":
            key = obj["pixels"], papers[obj["file"]]
        else:
            key = obj["pixels"]
        exact_groups[key].append(i)
    for members in exact_groups.values():
        representative = members[0]
        alternative = next((k for k in members[1:] if allowed(representative, k)), None)
        for j in members[1:]:
            i = representative if allowed(representative, j) else alternative
            if i is None or not allowed(i, j):
                continue
            a = images[i]
            box = [0, 0, a["width"], a["height"]]
            result.append(dict(kind="identical-pixels", a=i, b=j, box_a=box, box_b=box))
    representatives = {g[0]: images[g[0]] for g in groups.values()}

    # Always index the same pixel representatives, independently of scope.
    # Resolve occurrences only after retrieval, so a shared illustration
    # cannot hide a legitimate within-paper target in a later file.
    def occurrences(i, j):
        left = groups[images[i]["pixels"]]
        right = groups[images[j]["pixels"]]
        if allowed(i, j):
            return i, j
        return next(((x, y) for x in left for y in right if allowed(x, y)), None)

    whole = list(oriented_pairs(representatives, lambda i, j: True))
    oriented = set()
    for hit in whole:
        i, j = hit["a"], hit["b"]
        oriented.add((i, j))
        pair = occurrences(i, j)
        if pair:
            result.append(dict(hit, a=pair[0], b=pair[1]))
    unique = {i: o for i, o in representatives.items() if "_desc" in o}
    stats["feature_images"] = len(unique)
    full = all_pairs or len(unique) <= 20
    pairs = combinations(unique, 2) if full else local_pairs(unique, stats)
    tried = set()
    neighbors = defaultdict(set)

    def compare(i, j):
        if (i, j) in oriented or (i, j) in tried:
            return
        pair = occurrences(i, j)
        if not pair:
            return
        if not full:
            tried.add((i, j))
        x, y = pair
        a, b = images[x], images[y]
        if (
            a.get("parent") == b.get("parent")
            and a["file"] == b["file"]
            and ("crop" not in a or "crop" not in b)
        ):
            return
        stats["image_pairs_verified"] += 1
        hit = get(a, b)
        if hit:
            result.append(dict(a=x, b=y, **hit))
            neighbors[i].add(j)
            neighbors[j].add(i)

    for i, j in pairs:
        compare(i, j)
    if not full:
        # One bounded expansion. A—B and B—C never establish A—C.
        extra = set()
        for adjacent in neighbors.values():
            if len(adjacent) <= 24:
                extra.update(combinations(sorted(adjacent), 2))
        for i, j in sorted(extra - tried):
            compare(i, j)
    for i, a in unique.items():
        if not allowed(i, i):
            continue
        hit = get(a, a, True)
        if hit:
            result.append(dict(a=i, b=i, **hit))
    return result


def seam_hints(items):
    """Exploratory, full-span discontinuities only. Keep out of the pair queue."""
    for i, item in enumerate(items):
        if item["kind"] != "image" or not item["photo"]:
            continue
        thumb = item["_thumb"]
        if min(thumb.shape) < 96:
            continue
        # Suppress binary line charts, axes and high-contrast white/black graphic collages.
        if float(np.mean((thumb > 245) | (thumb < 10))) > 0.55:
            continue
        for axis, frame, dimension in (
            ("x", thumb, item["width"]),
            ("y", thumb.T, item["height"]),
        ):
            changes = np.abs(np.diff(frame.astype(np.int16), axis=1))
            # Look for a coherent intensity step along most scan lines, not a single edge.
            edge = np.quantile(changes, 0.25, axis=0)
            center = np.median(edge)
            deviation = np.median(np.abs(edge - center))
            cut = max(18, center + 12 * max(deviation, 1))
            for n in np.flatnonzero(edge > cut):
                if n < 12 or n > len(edge) - 13:
                    continue
                if np.count_nonzero(edge[n - 6 : n + 7] > 0.6 * edge[n]) > 1:
                    continue
                left, right = frame[:, n], frame[:, n + 1]
                mid_both = (left > 10) & (left < 245) & (right > 10) & (right < 245)
                if float(np.mean(mid_both)) < 0.55:
                    continue
                if max(
                    float(np.mean(left >= 245)),
                    float(np.mean(right >= 245)),
                    float(np.mean(left <= 10)),
                    float(np.mean(right <= 10)),
                ) > 0.40:
                    continue
                yield dict(
                    item=i,
                    axis=axis,
                    position=round((int(n) + 1) * dimension / frame.shape[1]),
                    thumbnail_step=float(edge[n]),
                    review="context",
                )


def context(m, a, b, x, y):
    """Route weak and expected relationships to context without erasing evidence."""
    reasons = []
    if (
        x is y
        and a is not b
        and a.get("page_box")
        and a.get("page") == b.get("page")
        and not (a.get("crop") or b.get("crop"))
        and a["page_box"] == b.get("page_box")
    ):
        reasons.append("coincident PDF layers; verify rendered page")
    if (
        x is not y
        and x["paper"] == y["paper"]
        and any(
            f.get("asset") == "source"
            or f.get("label", "")
            .lower()
            .startswith(("source data", "supplementary data", "unmodified images"))
            for f in (x, y)
        )
    ):
        reasons.append("check source-to-display mapping before treating as independent")
    if any("schematic" in k.get("caption_candidate", "").lower() for k in (a, b)):
        reasons.append("possible schematic")
    if m.get("kind") not in ("copy-move", "overlap"):
        return reasons
    area = []
    for obj, side in ((a, "a"), (b, "b")):
        bx, by, bw, bh = m["box_" + side]
        area.append(bw * bh / (obj["width"] * obj["height"]))
        if (
            by + bh < 0.19 * obj["height"]
            or by > 0.81 * obj["height"]
            or bx + bw < 0.18 * obj["width"]
            or bx > 0.82 * obj["width"]
        ):
            reasons.append("margin-only support; check footer or axis")
    if a is b:
        # Fractional inset at a different scale on the same panel.
        scale = abs(np.linalg.det(np.array(m["thumbnail_affine"])[:, :2]))
        if min(area) < 0.23 and abs(scale - 1) > 0.09:
            reasons.append("possible magnified inset; inspect borders and legend")
    if min(area) < 0.16 or (min(area) < 0.32 and m["verified_pixels"] < 8000):
        reasons.append("localized support; check scale bar, label or lane marker")
    if m["detail_density"] < 0.32:
        reasons.append("limited texture outside annotations or markers")
    if a.get("parent") == b.get("parent") and x is y and a is not b:
        if (
            a.get("channel") is not None
            and b.get("channel") is not None
            and a["channel"] != b["channel"]
        ):
            reasons.append("color channels may share a field; check composite")
        # A single textured swatch reused for all bars creates convincing keypoint votes.
        if all(k.get("periodic_fill") for k in (a, b)):
            reasons.append("repeated graphic texture")
    if a.get("periodic_fill") and a is b:
        reasons.append("repeated graphic texture")
    return reasons


def fill_texture(g):
    # Strong repetition away from the origin in more than one direction.
    if min(g.shape) < 36:
        return False
    a = cv.resize(g, (128, 128), interpolation=cv.INTER_AREA).astype(np.float32)
    a -= cv.GaussianBlur(a, (0, 0), 2)
    power = np.abs(np.fft.rfft2(a)) ** 2
    corr = np.fft.irfft2(power)
    return bool(corr[0, 0] > 1 and np.count_nonzero(corr[4:65, :65] > 0.50 * corr[0, 0]) >= 2)


def framed_traces(image, label, warnings, meta):
    """Find boxed, stacked color traces in multi-plot figures; return parent pixel coordinates."""
    if image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3:
        return
    g = gray(image)
    h, w = g.shape
    if min(h, w) < 160 or h * w > 4500000 or np.mean(g > 222) < 0.45:
        return
    mask = (g < 190).astype(np.uint8)
    # A complete outer box remains a single component even with labels and touching lines.
    boxes = cv.connectedComponentsWithStats(mask)[2][1:]
    frames = 0
    for x, y, bw, bh, area in boxes.tolist():
        if bw < 180 or bh < 90 or area > 0.42 * bw * bh or bw < w * 0.24:
            continue
        part = mask[y : y + bh, x : x + bw]
        if (part.mean(axis=1) > 0.72).sum() < 2 or (part.mean(axis=0) > 0.65).sum() < 2:
            continue
        if frames >= 10:
            warnings.append(label + ": frame cap reached")
            break
        frames += 1
        x += 3
        y += 3
        bw -= 6
        bh -= 6
        rgb = image[y : y + bh, x : x + bw]
        hsv = cv.cvtColor(rgb, cv.COLOR_BGR2HSV)
        active = (hsv[:, :, 1] > 60) & (hsv[:, :, 2] > 55)
        if active.mean() > 0.36:
            continue
        buckets = ((hsv[:, :, 0].astype(int) + 10) % 180) // 20
        # Anti-aliasing often splits one ink between neighboring hue bins.
        strongest = rgb.argmax(axis=2)
        for channel in range(3):
            dominant = (strongest == channel) & active
            bins, freq = np.unique(buckets[dominant], return_counts=True)
            bins = bins[freq > max(5, 0.01 * freq.sum())]
            if len(bins) == 2 and (int(bins[1] - bins[0]) in (1, 8)):
                buckets[dominant] = 9 + channel
        for group in np.unique(buckets[active]):
            use = active & (buckets == group)
            if use.any(axis=0).mean() < 0.80:
                continue
            # Split vertical components rather than mixing same-hue series into one centroid.
            joined = cv.morphologyEx(
                use.astype(np.uint8), cv.MORPH_CLOSE, np.ones((3, 3), np.uint8)
            )
            _, cc, stats, _ = cv.connectedComponentsWithStats(joined)
            for k, (u, v, ww, hh, _) in enumerate(stats[1:].tolist(), 1):
                if ww < 0.82 * bw or hh < 7:
                    continue
                ys, xs = np.nonzero((cc == k) & use)
                n = np.bincount(xs, minlength=bw)
                if np.mean(n > 0) < 0.82:
                    continue
                top = np.full(bw, bh)
                bottom = np.zeros(bw)
                np.minimum.at(top, xs, ys)
                np.maximum.at(bottom, xs, ys)
                if np.mean(bottom - top + 1 > n + 4) > 0.08:
                    continue
                trace = np.bincount(xs, weights=ys, minlength=bw) / np.maximum(n, 1)
                trace[n == 0] = np.nan
                yield from series(
                    np.arange(bw, dtype=float) + x,
                    -trace - y,
                    f"{label} frame {frames} hue {group} part {k}",
                    warnings,
                    kind="raster",
                    axis="pixel",
                    start=x,
                    ink=int(group),
                    frame=[x, y, bw, bh],
                    pixel_box=[x + u, y + v, ww, hh],
                    plot_height=h,
                    median_width_px=float(np.median(n)),
                    **meta,
                )
