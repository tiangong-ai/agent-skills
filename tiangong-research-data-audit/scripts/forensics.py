#!/usr/bin/env python3
"""Local candidate screening only. No uploads, author scoring or automatic verdicts."""

import argparse
from xml.parsers.expat import ExpatError
from zlib import error as ZlibError
import csv
import hashlib
import json
import os
import re
import sys
from concurrent.futures import ProcessPoolExecutor
from importlib.metadata import version
from pathlib import Path
from time import perf_counter
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

for name in (
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "OMP_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
):
    os.environ[name] = "1"
os.environ["OPENCV_IO_MAX_IMAGE_PIXELS"] = "32000000"
os.environ["OPENCV_OPENCL_RUNTIME"] = "disabled"

try:
    import cv2 as cv
    import numpy as np
    from forensic import ingest, patterns, report, spectrum, vision
except ImportError as error:
    sys.exit(f"{error}. Install the optional CPU wheels in scripts/forensic/requirements.lock")

cv.setNumThreads(1)
from audit_tables import unique_object

MAX_SIZE = 128 * 1024 * 1024
FIELDS = {
    "path",
    "paper",
    "version",
    "source",
    "label",
    "disclosure",
    "kind",
    "sheet",
    "x",
    "columns",
    "axis",
    "layout",
    "axis_start",
    "header",
    "skip",
    "separator",
    "regions",
    "compare_to",
    "role",
    "sample",
    "asset",
    "run",
}


def sources(root, skipped):
    base = root if root.is_dir() else root.parent
    manifest = root / "papers.json"
    if root.is_file():
        rows = [{"path": root.name}]
    elif manifest.is_file():
        if manifest.is_symlink() or manifest.stat().st_size > 4_000_000:
            raise ValueError("use a local manifest up to 4 MB")
        doc = json.loads(manifest.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
        if set(doc) != {"files"} or not isinstance(doc["files"], list):
            raise ValueError('expected {"files":[...]} in papers.json')
        rows = doc["files"]
    else:
        rows = []
        for p in sorted(base.rglob("*")):
            rel = p.relative_to(base)
            if any(part.startswith(".") for part in rel.parts):
                continue
            if p.is_symlink() or (p.is_file() and p.suffix.lower() not in ingest.FORMATS):
                skipped.append(rel.as_posix())
            elif p.is_file():
                rows.append({"path": rel.as_posix()})
    if not 1 <= len(rows) <= 3000:
        raise ValueError("choose 1 to 3000 local inputs")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) - FIELDS or not isinstance(row.get("path"), str):
            raise ValueError("unknown or malformed file option in papers.json")
        rel = Path(row["path"])
        p = base / rel
        if (
            rel.is_absolute()
            or ".." in rel.parts
            or not rel.parts
            or p.is_symlink()
            or not p.resolve().is_relative_to(base)
            or p.resolve() in seen
            or p == manifest
        ):
            raise ValueError("use unique, project-local relative paths")
        seen.add(p.resolve())
        row.setdefault("paper", rel.as_posix())
        for name in (
            "paper",
            "version",
            "source",
            "label",
            "disclosure",
            "axis",
            "sheet",
            "x",
            "compare_to",
            "role",
            "sample",
            "run",
        ):
            if name in row and (not isinstance(row[name], str) or not row[name].strip()):
                raise ValueError(f"{name} must be a nonempty string")
        if row.get("kind") == "workbook" and (
            p.suffix.lower() != ".xlsx"
            or {"columns", "x", "axis_start", "layout", "compare_to"} & row.keys()
        ):
            raise ValueError(
                "workbook mode needs an XLSX, optional sheet, and no spectrum selectors"
            )
        if row.get("kind", "spectrum") not in (
            "spectrum",
            "table",
            "workbook",
        ) or row.get("layout", "columns") not in ("rows", "columns"):
            raise ValueError("unsupported table mode")
        if row.get("asset", "main") not in ("main", "supplement", "source"):
            raise ValueError("invalid asset type")
        if row.get("role", "unknown") not in (
            "observed",
            "published",
            "roi",
            "fit",
            "background",
            "simulation",
            "reference",
            "residual",
            "unknown",
        ):
            raise ValueError("unsupported signal role")
        for num in ("skip", "axis_start"):
            if num in row and (type(row[num]) is not int or row[num] < 0):
                raise ValueError(f"{num} must be nonnegative")
        if "header" in row and not isinstance(row["header"], bool):
            raise ValueError("header must be a boolean")
        if "columns" in row and (
            not isinstance(row["columns"], list)
            or not all(isinstance(k, str) for k in row["columns"])
        ):
            raise ValueError("columns must be a list of column names")
        if "regions" in row:
            if not row["regions"] or p.suffix.lower() not in ingest.IMAGE | {".pdf"}:
                raise ValueError("regions require a PDF or image")
            for region in row["regions"]:
                if (
                    set(region) - {"page", "box", "xlim", "ylim", "type", "label"}
                    or len(region["box"]) != 4
                    or any(type(i) != int for i in region["box"])
                    or region.get("type", "image") not in ("image", "plot")
                ):
                    raise ValueError("invalid region")
                for key in ("xlim", "ylim"):
                    if key in region:
                        lo, hi = region[key]
                        if not np.isfinite([lo, hi]).all() or lo == hi:
                            raise ValueError("bad linear calibration")
    for row in rows:
        if "compare_to" in row and (
            row["compare_to"] == row["path"] or row["compare_to"] not in {r["path"] for r in rows}
        ):
            raise ValueError("compare_to must name another listed file")
    return [(base / r["path"], r) for r in rows]


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=False).encode()).hexdigest()


def write_cache(dest, bundle):
    """Flat JSON descriptors and raw arrays. Never load pickles or executable objects."""
    data = bytearray()

    def pack(a):
        raw = a.tobytes()
        data.extend(raw)
        return {"dtype": a.dtype.str, "shape": a.shape, "offset": len(data) - len(raw)}

    spec = json.dumps(bundle, default=pack, allow_nan=False).encode()
    tmp = dest.with_suffix(f".{os.getpid()}.tmp")
    with tmp.open("xb") as stream:
        stream.write(hashlib.sha256(spec + data).digest())
        stream.write(len(spec).to_bytes(8, "little"))
        stream.write(spec)
        stream.write(data)
    tmp.replace(dest)


def read_cache(path):
    raw = path.read_bytes()
    if hashlib.sha256(memoryview(raw)[40:]).digest() != raw[:32]:
        raise ValueError("invalid cache checksum")
    start = 40 + int.from_bytes(raw[32:40], "little")

    def unpack(spec):
        if set(spec) == {"dtype", "shape", "offset"}:
            if spec["dtype"] not in ("<f8", "<f4", "|u1"):
                raise ValueError("unexpected cache type")
            return np.ndarray(spec["shape"], spec["dtype"], raw, start + spec["offset"])
        return spec

    return json.loads(raw[40:start], object_hook=unpack)


def extract_file(job):
    path, cfg, cache, engine = job
    meta = dict(cfg, status="failed", warnings=[])
    try:
        if (
            not path.is_file()
            or path.stat().st_size > MAX_SIZE
            or path.suffix.lower() not in ingest.FORMATS
        ):
            raise ValueError("missing, unsupported or over 128 MiB")
        with path.open("rb") as f:
            meta["sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
        key = fingerprint([engine, meta])
        hit = False
        bundle = None
        if cache:
            entry = cache / (key + ".bin")
            if entry.is_file():
                try:
                    bundle = read_cache(entry)
                    hit = True
                except (ValueError, TypeError, KeyError, OverflowError):
                    meta["warnings"].append("cache rejected, re-extracted")
        if bundle is None:
            bundle = ingest.extract(path, cfg)
            if cache:
                write_cache(entry, bundle)
        items = bundle["items"]
        meta["warnings"].extend(bundle["warnings"])
        only = sum(o["kind"] == "image" and "_desc" not in o for o in items)
        if only:
            meta["warnings"].append(f"{only} image(s) limited to whole-image screening")
        meta.update(
            objects=len(items),
            pages=bundle["pages"],
            status=(
                "unsupported"
                if not any(o.get("vectors", 1) or o.get("date_columns_audited", 0) for o in items)
                else "partial"
                if meta["warnings"]
                else "screened"
            ),
        )
        return meta, items, hit
    except (
        OSError,
        ValueError,
        RuntimeError,
        KeyError,
        IndexError,
        TypeError,
        csv.Error,
        BadZipFile,
        ParseError,
        ExpatError,
        ZlibError,
        NotImplementedError,
        ArithmeticError,
        cv.error,
    ) as exc:
        meta["warnings"].append(str(exc)[:500])
        return meta, [], False


def classify(match, items, files):
    a, b = items[match["a"]], items[match["b"]]
    x, y = files[a["file"]], files[b["file"]]
    version = (
        x["paper"] == y["paper"]
        and x.get("version")
        and y.get("version")
        and x["version"] != y["version"]
    )
    relation = (
        "within-object"
        if a is b
        else "cross-paper"
        if x["paper"] != y["paper"]
        else "version"
        if version
        else "within-paper"
    )
    reasons = []
    if match.get("caution"):
        reasons.append(match["caution"])
    if match["kind"] == "numeric":
        if a.get("hidden") or b.get("hidden"):
            reasons.append("hidden sheet")

    if version:
        reasons.append("different versions of the same paper")
    if x is not y and x["sha256"] == y["sha256"]:
        reasons.append("same file bytes")
    if x.get("source") and x["source"] == y.get("source"):
        reasons.append("declared common source")
    if x.get("disclosure") or y.get("disclosure"):
        reasons.append("disclosure to check")
    if x is not y and any(x.get(key) and x[key] == y.get(key) for key in ("run", "sample")):
        reasons.append("shared sample or acquisition")
    if (
        a["kind"] == "vector"
        and x is y
        and a.get("page") == b.get("page")
        and a.get("object") == b.get("object")
    ):
        reasons.append("possible shared outline")
    if match.get("axis_gain", 1) > 10 or match.get("axis_gain", 1) < 0.1:
        reasons.append("check axis units and range")
    if a["kind"] in ("raster", "vector") or b["kind"] in ("raster", "vector"):
        reasons.append("plotted geometry only")
    if any(
        f.get("role") in ("fit", "simulation", "background", "reference", "roi", "residual")
        for f in (x, y)
    ):
        reasons.append("derived or reference signal")
    if a["kind"] == "image":
        reasons.extend(vision.context(match, a, b, x, y))
    if a.get("axis") != b.get("axis"):
        reasons.append("different axis labels")
    if a.get("columns") != b.get("columns"):
        reasons.append("different column labels")
    if match.get("detail_density", 1) < 0.22 or match.get("brightness_fraction", 0) > 0.30:
        reasons.append("weak interior texture or common background")
    if match.get("limited_support") or match.get("inliers", 20) < 12:
        reasons.append("limited geometric support")
    if match.get("verified_pixels", 5000) < 2500:
        reasons.append("small matched area")
    if a["kind"] == "image" and any(
        "page_box" in side
        and min(
            side["page_box"][2] - side["page_box"][0],
            side["page_box"][3] - side["page_box"][1],
        )
        < 68
        for side in (a, b)
    ):
        reasons.append("small PDF object: check publisher graphics")
    if match["kind"] == "reoriented":
        reasons.append("normalized grayscale similarity")
    if a["kind"] == "image" and not (a["photo"] and b["photo"]):
        reasons.append("illustration or sparse graphic")
    return dict(
        match,
        relation=relation,
        review="context" if reasons else "candidate",
        check=reasons,
    )


FIG_CAPTION_RX = re.compile(
    r"(?:(?<![A-Za-z0-9_])(?:fig(?:ure)?|table|scheme|chart|graph|plot|panel)\s*\.?\s*s?\d|图\s*s?\d|表\s*s?\d)",
    re.I,
)


def separate_boilerplate_logos(matches, items, files):
    """Fold repeated page-1 small margin publisher badges (>=3 papers).

    Strictly excludes photographs, cropped panels, figure-captioned graphics, plotted charts
    (objects sharing a parent with extracted raster/vector traces), and non-badge dimensions so
    scientific figures can never be suppressed from the review queue.
    """
    plot_parents = {
        (obj.get("file"), obj.get("page"), obj.get("parent"))
        for obj in items
        if obj.get("kind") in ("raster", "vector") and obj.get("parent")
    }
    margin_pos = {}
    for idx, obj in enumerate(items):
        if obj["kind"] != "image" or obj.get("page") != 1:
            continue
        # Never fold photographic objects, cropped panels, figure-captioned objects, or plots.
        if obj.get("photo") or "crop" in obj:
            continue
        caption = obj.get("caption_candidate") or ""
        if caption and FIG_CAPTION_RX.search(caption):
            continue
        if (obj.get("file"), obj.get("page"), obj.get("parent")) in plot_parents:
            continue
        box = obj.get("page_box")
        wh = obj.get("page_wh")
        if not box or not wh or wh[0] <= 0 or wh[1] <= 0:
            continue
        pw, ph = float(wh[0]), float(wh[1])
        x0, y0, x1, y1 = min(box[0], box[2]), min(box[1], box[3]), max(box[0], box[2]), max(box[1], box[3])
        bw, bh = x1 - x0, y1 - y0
        area = bw * bh
        # Compact header/footer publisher/OA badges only (<=2.5% page area, <=180pt wide, <=80pt tall).
        if area <= 0 or area > 0.025 * pw * ph or bw > 180 or bh > 80 or bh > 0.10 * ph or bw > 0.30 * pw:
            continue
        cy_frac = (y0 + y1) / (2.0 * ph)
        if cy_frac >= 0.88 or cy_frac <= 0.12:
            margin_pos[idx] = ((x0 + x1) / (2.0 * pw), cy_frac, obj.get("pixels", ""))
    if len(margin_pos) < 3:
        return matches, []
    # Group exact pixel hashes (or whole-object reoriented matches) that span >=3 distinct papers.
    adj = {}
    candidate_idx = set()
    for pos, m in enumerate(matches):
        if m.get("kind") != "identical-pixels":
            continue
        a, b = m["a"], m["b"]
        if a == b or a not in margin_pos or b not in margin_pos:
            continue
        ax, ay, pa = margin_pos[a]
        bx, by, pb = margin_pos[b]
        if abs(ax - bx) <= 0.05 and abs(ay - by) <= 0.05 and pa == pb:
            adj.setdefault(a, set()).add(b)
            adj.setdefault(b, set()).add(a)
            candidate_idx.add(pos)
    if not candidate_idx:
        return matches, []
    visited = set()
    boilerplate_nodes = set()
    for node in adj:
        if node in visited:
            continue
        comp = set()
        stack = [node]
        while stack:
            cur = stack.pop()
            if cur in comp:
                continue
            comp.add(cur)
            stack.extend(adj[cur] - comp)
        visited |= comp
        papers = {files[items[k]["file"]]["paper"] for k in comp}
        if len(papers) >= 3:
            boilerplate_nodes |= comp
    if not boilerplate_nodes:
        return matches, []
    kept, folded = [], []
    for pos, m in enumerate(matches):
        if pos in candidate_idx and m["a"] in boilerplate_nodes and m["b"] in boilerplate_nodes:
            checks = list(m.get("check", []))
            reason = "repeated page-1 publisher/header logo across >=3 papers"
            if reason not in checks:
                checks.append(reason)
            folded.append(dict(m, review="context", boilerplate_logo=True, check=checks))
        else:
            kept.append(m)
    return kept, folded


def screen(args):
    started = perf_counter()
    root = args.input.resolve(strict=True)
    out = args.out.resolve()
    cache = args.cache.resolve() if args.cache else None
    if out.exists() or (root.is_dir() and out.is_relative_to(root)):
        raise ValueError("choose a new output directory outside the input folder")
    if cache:
        if (
            cache.is_relative_to(root)
            or root.is_relative_to(cache)
            or out.is_relative_to(cache)
            or cache.is_relative_to(out)
        ):
            raise ValueError("use a separate, private cache outside input/output")
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    skipped = []
    paths = sources(root, skipped)
    deps = {p: version(p) for p in ("numpy", "opencv-python-headless", "pypdfium2")}
    scripts = Path(__file__).parent
    engine = fingerprint(
        [
            deps,
            sys.version,
            [
                hashlib.sha256(p.read_bytes()).hexdigest()
                for p in [
                    Path(__file__),
                    scripts / "audit_tables.py",
                    *sorted((scripts / "forensic").glob("*.py")),
                ]
            ],
        ]
    )
    tasks = [(p, cfg, cache, engine) for p, cfg in paths]
    stats = dict(cache_hits=0, image_pairs_verified=0, lags_verified=0, graph_lags=0)
    files, items = [], []

    def collect(results):
        for i, (meta, objs, hit) in enumerate(results):
            stats["cache_hits"] += int(hit)
            files.append(meta)
            for o in objs:
                o["file"] = i
                items.append(o)

    if args.jobs == 1 or len(paths) == 1:
        collect(map(extract_file, tasks))
    else:
        # PDFium must be isolated by process, not shared between threads.
        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            collect(pool.map(extract_file, tasks))
    extracted = perf_counter()

    def allowed(i, j):
        same = files[items[i]["file"]]["paper"] == files[items[j]["file"]]["paper"]
        return args.scope == "all" or (args.scope == "within") == same

    plan = fingerprint([engine, files, args.exhaustive, args.scope])
    stored = cache / (plan + ".results") if cache else None
    stats["results_reused"] = False
    matches = None
    boilerplate_matches = []
    numeric_truncations = []
    if stored and stored.is_file():
        try:
            cached = read_cache(stored)
            if len(cached) == 4:
                matches, boilerplate_matches, numeric_truncations, summary = cached
            else:
                matches, summary = cached
            stats.update(summary, results_reused=True)
        except (ValueError, KeyError, TypeError):
            matches = None
    if matches is None:
        matches = spectrum.find(items, stats, args.exhaustive, allowed)
        memo = {}
        if cache:
            pairs = cache / (engine + ".pairs")
            if pairs.is_file():
                try:
                    memo = read_cache(pairs)
                except (ValueError, TypeError, KeyError, OverflowError):
                    pass
        matches.extend(
            vision.find(
                items,
                stats,
                args.exhaustive,
                allowed,
                memo,
                args.scope,
                [f["paper"] for f in files],
            )
        )
        matches.extend(m for m in ingest.table_matches(items, stats) if allowed(m["a"], m["b"]))
        matches.extend(patterns.find(items, stats, allowed, papers=[f["paper"] for f in files]))
        raw_trunc = stats.pop("_truncated_files", None) or {}
        numeric_truncations = [
            dict(path=files[fidx]["path"], paper=files[fidx]["paper"], truncated_vectors=cnt)
            for fidx, cnt in sorted(raw_trunc.items())
            if 0 <= fidx < len(files)
        ]
        if cache and memo:
            write_cache(pairs, memo)
        matches = [classify(m, items, files) for m in matches]
        matches, boilerplate_matches = separate_boilerplate_logos(matches, items, files)
        stats["boilerplate_logo_matches"] = len(boilerplate_matches)
        matches.sort(
            key=lambda m: (
                m["review"],
                m["relation"] != "cross-paper",
                m["kind"],
                m["a"],
                m["b"],
            )
        )
        if stored:
            write_cache(
                stored,
                [
                    matches,
                    boilerplate_matches,
                    numeric_truncations,
                    {k: v for k, v in stats.items() if k != "cache_hits"},
                ],
            )
    compared = perf_counter()
    stats.update(
        extract_s=round(extracted - started, 4),
        compare_s=round(compared - extracted, 4),
        papers=len({f["paper"] for f in files}),
        objects=len(items),
        candidates=sum(m["review"] == "candidate" for m in matches),
        matches=len(matches),
        failed=sum(f["status"] == "failed" for f in files),
    )
    seams = list(vision.seam_hints(items)) if args.inspect_seams else []
    results = dict(
        schema=1,
        skipped_files=skipped,
        seams=seams,
        inspect_seams=args.inspect_seams,
        engine=engine,
        versions=deps,
        scope=args.scope,
        mode="all-pairs" if args.exhaustive else "indexed",
        jobs=args.jobs,
        files=files,
        checks=spectrum.compare_sources(files, items),
        items=[{k: v for k, v in obj.items() if not k.startswith("_")} for obj in items],
        matches=matches,
        boilerplate_matches=boilerplate_matches,
        numeric_truncations=numeric_truncations,
        stats=stats,
    )
    out.mkdir(parents=True, mode=0o700)
    report.write(results, items, out, args.preview_limit)
    stats["elapsed_s"] = round(perf_counter() - started, 4)
    (out / "report.json").write_text(
        json.dumps(results, ensure_ascii=False, allow_nan=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(stats))
    if not any(f["status"] in ("screened", "partial") for f in files):
        return 3
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "input", type=Path, help="local file or folder, optionally with papers.json"
    )
    parser.add_argument("--out", type=Path, required=True, help="new directory outside input")
    parser.add_argument("--cache", type=Path, help="optional private project cache")
    parser.add_argument("--scope", choices=("all", "cross", "within"), default="all")
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=1)
    parser.add_argument("--preview-limit", type=int, default=100)
    parser.add_argument(
        "--inspect-seams",
        action="store_true",
        help="optional full-span intensity step hints, separate from pair evidence",
    )
    parser.add_argument(
        "--exhaustive", action="store_true", help="small-set all-pair retrieval control"
    )
    args = parser.parse_args()
    try:
        if args.preview_limit < 0:
            raise ValueError("preview limit must be nonnegative")
        return screen(args)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, cv.error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
