"""Read-only sources. Coordinates always refer to a named source, never guessed samples."""

import csv
import ctypes
import json
from hashlib import sha256
from itertools import combinations

import cv2 as cv
import numpy as np
import pypdfium2 as pdf
from audit_tables import unique_object

from . import instruments, vision
from .spectrum import MIN_POINTS, series

IMAGE = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
TABLE = {".csv", ".tsv", ".xy", ".txt", ".dat", ".json", ".xlsx"}
INSTRUMENT = {".jdx", ".dx", ".xrdml"}
FORMATS = IMAGE | TABLE | INSTRUMENT | {".pdf"}
MAX_PIXELS = 32_000_000


def numbers(values):
    try:
        return np.asarray(values, dtype=np.float64)
    except (ValueError, TypeError):

        def parse(v):
            try:
                return float(v)
            except (ValueError, TypeError):
                return np.nan

        return np.fromiter(map(parse, values), dtype=np.float64)


def rows_of(path, cfg):
    if path.suffix.lower() in (".json", ".xlsx"):
        from audit_tables import read_table

        table, _ = read_table(path, cfg.get("sheet"))
        return [list(table[0])] + [list(row.values()) for row in table], 2
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        sep = cfg.get(
            "separator",
            {".csv": ",", ".tsv": "\t", ".dat": "\t"}.get(path.suffix.lower()),
        )
        reader = csv.reader(f, delimiter=sep, strict=True) if sep else (r.split() for r in f)
        rows = []
        for n, row in enumerate(reader):
            if n < cfg.get("skip", 0):
                continue
            if not rows and not row:
                raise ValueError("empty header; specify skip")
            if rows and not row:
                row = [""] * len(rows[0])
            if rows and len(row) != len(rows[0]):
                raise ValueError(f"uneven columns at record {n + 1}")
            if len(row) > 20000 or (n + 1) * len(row) > 5_000_000:
                raise ValueError("table too large; partition by experiment")
            rows.append(row)
    if not rows:
        raise ValueError("empty table")
    if cfg.get("header") is False or ("header" not in cfg and np.isfinite(numbers(rows[0])).all()):
        rows.insert(0, [f"c{i + 1}" for i in range(len(rows[0]))])
        return rows, cfg.get("skip", 0) + 1
    return rows, cfg.get("skip", 0) + 2


def read_table(path, cfg, warnings):
    if path.suffix.lower() == ".json" and cfg.get("kind") != "table":
        if path.stat().st_size > 16 * 1024**2:
            raise ValueError("partition JSON files above 16 MiB")
        data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
        if isinstance(data, dict) and {"intensities", "two_theta_values"} <= data.keys():
            x, y = numbers(data["two_theta_values"]), numbers(data["intensities"])
            if x.ndim != 1 or x.shape != y.shape:
                raise ValueError("expected aligned opXRD arrays")
            yield from series(
                x,
                y,
                "intensities",
                warnings,
                start=0,
                axis="2theta",
                column="intensities",
            )
            return
    rows, start = rows_of(path, cfg)
    header = rows.pop(0)
    if len(set(header)) != len(header) or not all(header):
        raise ValueError("use unique, nonempty headings")
    if not rows:
        raise ValueError("empty data")
    if cfg.get("kind") == "table":
        names = cfg.get("columns", header)
        if len(set(names)) < 2 or len(set(names)) != len(names):
            raise ValueError("block check needs two or more distinct columns")
        cols = [header.index(c) for c in names]
        # Avoid identifiers, repeated constants and single-column axes.
        cells = np.asarray([numbers([row[k] for k in cols]) for row in rows], dtype="<f8")
        yield dict(
            kind="table",
            label=cfg.get("label", path.stem),
            columns=names,
            first=start,
            count=len(rows),
            _cells=cells,
        )
        return
    if cfg.get("layout") == "rows":
        offset = cfg["axis_start"]
        if not 0 <= offset < len(header):
            raise ValueError("bad axis_start")
        x = numbers(header[offset:])
        for n, row in enumerate(rows, start):
            yield from series(
                x,
                numbers(row[offset:]),
                f"row {n}",
                warnings,
                start=offset + 1,
                row=n,
                axis=cfg.get("axis", "columns"),
            )
        return
    xname = cfg.get("x", header[0])
    column = header.index(xname)
    x = numbers([r[column] for r in rows])
    if not np.isfinite(x).any():
        raise ValueError("no numeric axis; choose x or kind=table")
    cols = cfg.get("columns", [h for h in header if h != xname])
    if xname in cols or not cols or len(set(cols)) != len(cols):
        raise ValueError("choose distinct signal columns")
    for name in cols:
        k = header.index(name)
        yield from series(
            x,
            numbers([r[k] for r in rows]),
            name,
            warnings,
            start=start,
            axis=cfg.get("axis", xname),
            column=name,
            minimum=2 if cfg.get("compare_to") else MIN_POINTS,
        )


def table_matches(items, stats):
    """Hash four-row anchors then extend exact numeric blocks, excluding degenerate runs."""
    index = {}
    stop = set()
    for i, obj in enumerate(items):
        if obj["kind"] != "table":
            continue
        a = obj["_cells"]
        for start in range(len(a) - 3):
            block = a[start : start + 4]
            if not np.isfinite(block).all() or np.count_nonzero(np.ptp(block, axis=0)) < 2:
                continue
            key = sha256(block.tobytes()).digest()
            if key in stop:
                continue
            bucket = index.setdefault(key, [])
            bucket.append((i, start))
            if len(bucket) > 24:
                stop.add(key)
                del index[key]
    stats["common_table_blocks"] = len(stop)
    seen = {}
    for bucket in index.values():
        for (i, u), (j, v) in combinations(bucket, 2):
            a, b = items[i], items[j]
            x, y = a["_cells"], b["_cells"]
            if (i == j and v - u < 4) or u < seen.get((i, j, v - u), 0):
                continue
            n = 4
            while (
                u + n < len(x)
                and v + n < len(y)
                and (i != j or u + n < v)
                and np.isfinite(x[u + n]).all()
                and np.array_equal(x[u + n], y[v + n])
            ):
                n += 1
            seen[i, j, v - u] = u + n
            if len(np.unique(x[u : u + n])) < 8:
                continue
            yield dict(
                kind="table-block",
                caution="regular design grid"
                if np.allclose(np.diff(x[u : u + n], n=2, axis=0), 0, atol=1e-10)
                else "",
                a=i,
                b=j,
                rows=n,
                a_rows=[a["first"] + u, a["first"] + u + n - 1],
                b_rows=[b["first"] + v, b["first"] + v + n - 1],
            )


def rectangles(image, regions, warnings, **meta):
    h, w = image.shape[:2]
    for n, region in enumerate(regions):
        x, y, bw, bh = region["box"]
        if min(x, y) < 0 or min(bw, bh) < 32 or x + bw > w or y + bh > h:
            raise ValueError("region outside source or below 32px")
        label = region.get("label", f"region {n + 1}")
        yield from vision.objects(
            image[y : y + bh, x : x + bw],
            label,
            warnings,
            region=region,
            roi=[x, y, bw, bh],
            parent=f"roi{n}",
            **meta,
        )


def path_curves(obj, matrix, warnings):
    api = pdf.raw
    length = api.FPDFPath_CountSegments(obj)
    if length < MIN_POINTS:
        return
    if length > 50000:
        warnings.append("long vector path skipped")
        return
    px, py = ctypes.c_float(), ctypes.c_float()
    points = []
    for n in range(length):
        seg = api.FPDFPath_GetPathSegment(obj, n)
        if not seg:
            return
        cmd = api.FPDFPathSegment_GetType(seg)
        if cmd == api.FPDF_SEGMENT_MOVETO:
            if len(points) >= MIN_POINTS:
                yield np.asarray(points)
            points = []
        elif cmd != api.FPDF_SEGMENT_LINETO:
            warnings.append("nonlinear vector path excluded")
            return
        if not api.FPDFPathSegment_GetPoint(seg, px, py):
            return
        points.append(matrix.on_point(px.value, py.value))
    if len(points) >= MIN_POINTS:
        yield np.asarray(points)


def pdf_page(page, pg, regions, warnings):
    if regions is not None:
        if not regions:
            return
        if page.get_width() * page.get_height() * 4 > MAX_PIXELS:
            raise ValueError("oversized page")
        bitmap = page.render(scale=2)
        yield from rectangles(bitmap.to_numpy(), regions, warnings, page=pg, render_scale=2)
        return
    raw = pdf.raw
    stack = {0: pdf.PdfMatrix()}
    text = None
    count = 0
    for n, obj in enumerate(
        page.get_objects([raw.FPDF_PAGEOBJ_FORM, raw.FPDF_PAGEOBJ_PATH, raw.FPDF_PAGEOBJ_IMAGE]),
        1,
    ):
        if n > 20000 or count >= 160:
            warnings.append(f"page {pg}: object cap reached")
            break
        mat = obj.get_matrix().multiply(stack[obj.level])
        if obj.type == raw.FPDF_PAGEOBJ_FORM:
            stack[obj.level + 1] = mat
            continue
        label = f"p{pg} object {n}"
        if obj.type == raw.FPDF_PAGEOBJ_PATH:
            for k, xy in enumerate(path_curves(obj, mat, warnings)):
                if np.ptp(xy[:, 0]) < 40:
                    continue
                yield from series(
                    xy[:, 0],
                    xy[:, 1],
                    label + f" path {k}",
                    warnings,
                    kind="vector",
                    start=0,
                    page=pg,
                    object=n,
                    axis="page-points",
                )
                count += 1
            continue
        w, h = obj.get_px_size()
        box = mat.on_rect(0, 0, 1, 1)
        if min(w, h) < 64 or min(box[2] - box[0], box[3] - box[1]) < 22:
            continue
        if w * h > MAX_PIXELS:
            warnings.append(label + ": image too large")
            continue
        full = (box[2] - box[0]) * (box[3] - box[1]) > 0.92 * page.get_width() * page.get_height()
        if text is None:
            text = page.get_textpage()
        if min(box[2] - box[0], box[3] - box[1]) < 35 and (
            box[1] > 0.90 * page.get_height() or box[3] < 0.10 * page.get_height()
        ):
            warnings.append(label + ": small margin object excluded")
            continue
        if full and text.count_chars() > 60:
            warnings.append(label + ": full-page layer excluded, check rendered page")
            continue
        caption = text.get_text_bounded(box[0], box[1] - 52, box[2], box[1])[:350]
        try:
            bitmap = obj.get_bitmap()
            array = bitmap.to_numpy()
            for item in vision.objects(
                array,
                label,
                warnings,
                page=pg,
                object=n,
                page_box=list(box),
                page_wh=[round(float(page.get_width()), 1), round(float(page.get_height()), 1)],
                matrix=list(mat.get()),
                parent=label,
                caption_candidate=caption,
            ):
                count += 1
                yield item
            del array, bitmap
        except (ValueError, RuntimeError, cv.error) as exc:
            warnings.append(f"{label}: {exc}")
    if not count:
        warnings.append(f"page {pg}: no supported graphic")


def extract(path, cfg):
    suffix = path.suffix.lower()
    warnings = []
    regions = cfg.get("regions")
    pages = None
    if suffix == ".xlsx" and (
        cfg.get("kind") == "workbook"
        or not {
            "kind",
            "x",
            "columns",
            "compare_to",
            "layout",
            "axis_start",
            "axis",
        }.intersection(cfg)
    ):
        from . import workbook

        items = workbook.read(path, cfg.get("sheet"), warnings)
        # Keep implicit XY support for the original single, flat, pure-value worksheets.
        if "kind" not in cfg and len(items) == 1 and not warnings:
            try:
                items.extend(list(read_table(path, cfg, warnings)))
            except (ValueError, KeyError, IndexError):
                warnings.append("no automatic XY interpretation; use explicit axes for spectra")
    elif suffix in TABLE:
        items = list(read_table(path, cfg, warnings))
    elif suffix in INSTRUMENT:
        items = instruments.read(path, warnings)
    elif suffix == ".pdf":
        items = []
        with pdf.PdfDocument(path) as doc:
            pages = len(doc)
            if pages > 500 or (regions and any(not 1 <= r["page"] <= pages for r in regions)):
                raise ValueError("unsupported page count or region")
            for n in range(pages):
                chosen = None if regions is None else [r for r in regions if r["page"] == n + 1]
                if chosen == []:
                    continue
                page = doc[n]
                try:
                    items.extend(pdf_page(page, n + 1, chosen, warnings))
                except (ValueError, RuntimeError, cv.error) as exc:
                    warnings.append(f"page {n + 1}: {exc}")
                finally:
                    page.close()
    else:
        if suffix in (".tif", ".tiff") and cv.imcount(str(path)) != 1:
            raise ValueError("export individual TIFF pages first")
        image = cv.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv.IMREAD_UNCHANGED)
        if image is None or image.size == 0 or image.shape[0] * image.shape[1] > MAX_PIXELS:
            raise ValueError("image not decodable or too large")
        items = list(
            rectangles(image, regions, warnings)
            if regions
            else vision.objects(image, cfg.get("label", path.name), warnings, parent="source")
        )
    return dict(items=items, warnings=list(dict.fromkeys(warnings)), pages=pages)
