#!/usr/bin/env python3
"""Read-only corpus staging for real-world supplements (.xls, .zip, .docx, oversized images).

Respects any existing papers.json manifest (never expanding beyond listed files or dropping
approved selectors), preserves original author disclosures separately from conversion provenance,
quarantines code files to code_static_only/, and never executes macros, formulas, or code.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import struct
import sys
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from audit_tables import unique_object
from forensic import biff8, ooxml_safe

MB = 1024 * 1024
MAX_FILE_BYTES = 128 * MB
MAX_MANIFEST_BYTES = 4_000_000
MAX_DECODE_PIXELS = 250_000_000
DEFAULT_MAX_PIXELS = 32_000_000
DEFAULT_TARGET_PIXELS = 24_000_000

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
DIRECT_EXTS = IMAGE_EXTS | {
    ".pdf",
    ".xlsx",
    ".csv",
    ".tsv",
    ".xy",
    ".txt",
    ".dat",
    ".json",
    ".jdx",
    ".dx",
    ".xrdml",
}
CODE_EXTS = {
    ".ipynb",
    ".py",
    ".r",
    ".rmd",
    ".m",
    ".jl",
    ".sh",
    ".js",
    ".ts",
    ".sql",
    ".sas",
    ".do",
}
BLOCKED_EXTS = {".xlsm", ".docm", ".xlsb", ".pptm", ".vba", ".exe", ".dll", ".so", ".dylib", ".bat", ".ps1"}
MANIFEST_FIELDS = {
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
W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
PLAIN_NUM_RX = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
# Unambiguous thousands-grouped numbers only: either explicit decimal point (1,234.5) or >=2 groups (1,234,567).
THOUSANDS_NUM_RX = re.compile(r"^[+-]?[1-9]\d{0,2}(?:,\d{3})+\.\d+$|^[+-]?[1-9]\d{0,2}(?:,\d{3}){2,}$")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _tiff_info(data: bytes) -> tuple[tuple[int, int] | None, bool]:
    """Header-only TIFF dimensions and multipage detection (classic TIFF & BigTIFF)."""
    if len(data) < 8 or data[:2] not in (b"II", b"MM"):
        return None, False
    endian = "<" if data[:2] == b"II" else ">"
    magic = struct.unpack_from(endian + "H", data, 2)[0]
    if magic == 42:
        ifd_off = struct.unpack_from(endian + "I", data, 4)[0]
        if ifd_off + 2 > len(data):
            return None, False
        count = struct.unpack_from(endian + "H", data, ifd_off)[0]
        pos = ifd_off + 2
        w = h = None
        for _ in range(min(count, 256)):
            if pos + 12 > len(data):
                break
            tag, typ, cnt = struct.unpack_from(endian + "HHI", data, pos)
            if tag in (256, 257) and cnt == 1:
                if typ == 3:  # SHORT
                    val = struct.unpack_from(endian + "H", data, pos + 8)[0]
                elif typ == 4:  # LONG
                    val = struct.unpack_from(endian + "I", data, pos + 8)[0]
                else:
                    val = None
                if tag == 256:
                    w = val
                else:
                    h = val
            pos += 12
        next_ifd_pos = ifd_off + 2 + count * 12
        multipage = (
            next_ifd_pos + 4 <= len(data)
            and struct.unpack_from(endian + "I", data, next_ifd_pos)[0] != 0
        )
        return ((w, h) if w and h else None), multipage
    if magic == 43 and len(data) >= 16:  # BigTIFF
        ifd_off = struct.unpack_from(endian + "Q", data, 8)[0]
        if ifd_off + 8 > len(data):
            return None, False
        count = struct.unpack_from(endian + "Q", data, ifd_off)[0]
        pos = ifd_off + 8
        w = h = None
        for _ in range(min(count, 256)):
            if pos + 20 > len(data):
                break
            tag, typ, cnt = struct.unpack_from(endian + "HHQ", data, pos)
            if tag in (256, 257) and cnt == 1:
                if typ == 3:
                    val = struct.unpack_from(endian + "H", data, pos + 12)[0]
                elif typ == 4:
                    val = struct.unpack_from(endian + "I", data, pos + 12)[0]
                elif typ == 16:
                    val = struct.unpack_from(endian + "Q", data, pos + 12)[0]
                else:
                    val = None
                if tag == 256:
                    w = val
                else:
                    h = val
            pos += 20
        next_ifd_pos = ifd_off + 8 + count * 20
        multipage = (
            next_ifd_pos + 8 <= len(data)
            and struct.unpack_from(endian + "Q", data, next_ifd_pos)[0] != 0
        )
        return ((w, h) if w and h else None), multipage
    return None, False


def _tiff_dimensions(data: bytes) -> tuple[int, int] | None:
    return _tiff_info(data)[0]


def _webp_dimensions(data: bytes) -> tuple[int, int] | None:
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        w = 1 + int.from_bytes(data[24:27], "little")
        h = 1 + int.from_bytes(data[27:30], "little")
        return w, h
    if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        w, h = struct.unpack_from("<HH", data, 26)
        return w & 0x3FFF, h & 0x3FFF
    if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        bits = struct.unpack_from("<I", data, 21)[0]
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    return None


def image_dimensions(data: bytes, ext: str) -> tuple[int, int] | None:
    """Header-only pixel dimensions across all supported raster formats before OpenCV decode."""
    ext = ext.lower()
    if ext == ".png" and len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack_from(">II", data, 16)
    if ext in (".jpg", ".jpeg") and data[:2] == b"\xff\xd8":
        i = 2
        n = len(data)
        while i < n:
            if data[i] != 0xFF:
                break
            # Consume optional repeated 0xFF fill bytes preceding JPEG markers.
            while i < n and data[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = data[i]
            i += 1
            if marker == 0x00:
                continue
            if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
                continue
            if marker == 0xDA:  # Start of Scan (entropy data follows)
                break
            if i + 2 > n:
                break
            seg_len = struct.unpack_from(">H", data, i)[0]
            if seg_len < 2 or i + seg_len > n:
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if seg_len >= 7:
                    h, w = struct.unpack_from(">HH", data, i + 3)
                    if w > 0 and h > 0:
                        return w, h
                break
            i += seg_len
    if ext == ".bmp" and len(data) >= 22 and data[:2] == b"BM":
        dib_size = struct.unpack_from("<I", data, 14)[0]
        if dib_size == 12:  # OS/2 BITMAPCOREHEADER (unsigned 16-bit width/height)
            w, h = struct.unpack_from("<HH", data, 18)
            return (w, h) if w and h else None
        if dib_size >= 40 and len(data) >= 26:  # BITMAPINFOHEADER and newer
            w, h = struct.unpack_from("<ii", data, 18)
            return (abs(w), abs(h)) if w and h else None
        return None
    if ext in (".tif", ".tiff"):
        return _tiff_dimensions(data)
    if ext == ".webp":
        return _webp_dimensions(data)
    return None


def downsample_image(
    data: bytes, target_pixels: int, *, ext: str = "", tmp_dir: Path | None = None
) -> tuple[bytes, list[int], list[int], float]:
    """Produce a downsampled, losslessly encoded PNG screening copy via OpenCV (when available)."""
    prev = os.environ.get("OPENCV_IO_MAX_IMAGE_PIXELS")
    os.environ["OPENCV_IO_MAX_IMAGE_PIXELS"] = str(MAX_DECODE_PIXELS)
    try:
        import cv2 as cv
        import numpy as np

        cv.setNumThreads(1)
        if ext.lower() in (".tif", ".tiff") and tmp_dir is not None:
            tmp_tif = tmp_dir / ".tmp_tiff_check.tif"
            tmp_tif.write_bytes(data)
            try:
                if cv.imcount(str(tmp_tif)) != 1:
                    raise ValueError("multipage TIFF is not supported; export individual pages first")
            except cv.error as exc:
                raise ValueError(f"OpenCV TIFF header check failed: {exc}") from exc
            finally:
                tmp_tif.unlink(missing_ok=True)
        try:
            arr = cv.imdecode(np.frombuffer(data, np.uint8), cv.IMREAD_UNCHANGED)
        except cv.error as exc:
            raise ValueError(f"OpenCV decode error: {exc}") from exc
        if arr is None or arr.size == 0:
            raise ValueError("image decode failed")
        h, w = arr.shape[:2]
        if h * w > MAX_DECODE_PIXELS:
            raise ValueError(f"image exceeds hard decode cap ({w}x{h})")
        scale = (target_pixels / float(w * h)) ** 0.5
        nw, nh = max(32, int(round(w * scale))), max(32, int(round(h * scale)))
        try:
            resized = cv.resize(arr, (nw, nh), interpolation=cv.INTER_AREA)
            ok, buf = cv.imencode(".png", resized)
        except cv.error as exc:
            raise ValueError(f"OpenCV resize/encode error: {exc}") from exc
        if not ok:
            raise ValueError("PNG encode failed")
        return buf.tobytes(), [w, h], [nw, nh], round(nw / w, 6)
    finally:
        if prev is None:
            os.environ.pop("OPENCV_IO_MAX_IMAGE_PIXELS", None)
        else:
            os.environ["OPENCV_IO_MAX_IMAGE_PIXELS"] = prev


def _probe_image_dims_cv(data: bytes, ext: str, tmp_dir: Path) -> tuple[int, int] | None:
    """Fallback bounded decode probe when header parsing returns None (only if OpenCV is installed)."""
    prev = os.environ.get("OPENCV_IO_MAX_IMAGE_PIXELS")
    os.environ["OPENCV_IO_MAX_IMAGE_PIXELS"] = str(MAX_DECODE_PIXELS)
    try:
        import cv2 as cv
        import numpy as np

        cv.setNumThreads(1)
        if ext.lower() in (".tif", ".tiff"):
            tmp_tif = tmp_dir / ".tmp_tiff_probe.tif"
            tmp_tif.write_bytes(data)
            try:
                if cv.imcount(str(tmp_tif)) != 1:
                    raise ValueError("multipage TIFF is not supported; export individual pages first")
            except cv.error as exc:
                raise ValueError(f"OpenCV TIFF check failed: {exc}") from exc
            finally:
                tmp_tif.unlink(missing_ok=True)
        try:
            arr = cv.imdecode(np.frombuffer(data, np.uint8), cv.IMREAD_UNCHANGED)
        except cv.error as exc:
            raise ValueError(f"OpenCV decode error: {exc}") from exc
        if arr is None or arr.size == 0:
            raise ValueError("image decode failed")
        h, w = arr.shape[:2]
        return w, h
    finally:
        if prev is None:
            os.environ.pop("OPENCV_IO_MAX_IMAGE_PIXELS", None)
        else:
            os.environ["OPENCV_IO_MAX_IMAGE_PIXELS"] = prev


def extract_docx(data: bytes) -> tuple[list[tuple[str, bytes]], list[list[list[str]]], list[str]]:
    """Bounded read-only extraction of native media images and <w:tbl> grids.

    Reconstructs columns against w:tblGrid including w:gridBefore, w:gridAfter, w:gridSpan,
    and w:vMerge, and explicitly reports uneven or nested table layouts.
    """
    images = []
    tables = []
    layout_warnings = []
    with ZipFile(BytesIO(data)) as z:
        entries = ooxml_safe.check_zip_safe(z)
        names = [e.filename for e in entries]
        if any(n.lower().endswith("vbaproject.bin") for n in names):
            raise ValueError("macro-enabled Word document is not supported")
        for info in entries:
            if info.is_dir():
                continue
            low = info.filename.lower()
            if low.startswith("word/media/") and Path(low).suffix in IMAGE_EXTS:
                images.append((Path(info.filename).name, z.read(info)))
        if "word/document.xml" in names:
            root = ET.fromstring(ooxml_safe.read_safe_xml(z, "word/document.xml"))
            # Extract top-level body tables directly (flagging any nested tables separately).
            body = root.find(f"{W_NS}body")
            tbl_nodes = (
                [el for el in body if el.tag == f"{W_NS}tbl"]
                if body is not None
                else root.findall(f".//{W_NS}tbl")
            )
            for t_idx, tbl in enumerate(tbl_nodes, 1):
                tbl_grid = tbl.find(f"{W_NS}tblGrid")
                expected_cols = (
                    len(tbl_grid.findall(f"{W_NS}gridCol")) if tbl_grid is not None else 0
                )
                grid = []
                has_nested = False
                for tr in tbl.findall(f"{W_NS}tr"):
                    row = []
                    tr_pr = tr.find(f"{W_NS}trPr")
                    grid_before = 0
                    grid_after = 0
                    if tr_pr is not None:
                        gb = tr_pr.find(f"{W_NS}gridBefore")
                        ga = tr_pr.find(f"{W_NS}gridAfter")
                        if gb is not None:
                            try:
                                grid_before = max(0, min(128, int(gb.get(f"{W_NS}val", "0"))))
                            except ValueError:
                                grid_before = 0
                        if ga is not None:
                            try:
                                grid_after = max(0, min(128, int(ga.get(f"{W_NS}val", "0"))))
                            except ValueError:
                                grid_after = 0
                    if grid_before:
                        row.extend([""] * grid_before)
                    for tc in tr.findall(f"{W_NS}tc"):
                        if tc.find(f".//{W_NS}tbl") is not None:
                            has_nested = True
                        tc_pr = tc.find(f"{W_NS}tcPr")
                        span = 1
                        vmerge_cont = False
                        if tc_pr is not None:
                            gs = tc_pr.find(f"{W_NS}gridSpan")
                            if gs is not None:
                                try:
                                    span = max(1, min(64, int(gs.get(f"{W_NS}val", "1"))))
                                except ValueError:
                                    span = 1
                            vm = tc_pr.find(f"{W_NS}vMerge")
                            if vm is not None and vm.get(f"{W_NS}val", "") != "restart":
                                vmerge_cont = True
                        parts = []
                        # Only collect direct paragraph text of this cell (not nested table cells).
                        for p in tc.findall(f"{W_NS}p"):
                            txt = "".join(t.text or "" for t in p.findall(f".//{W_NS}t")).strip()
                            if txt:
                                parts.append(txt)
                        val = "" if vmerge_cont and not parts else " ".join(parts)
                        row.append(val)
                        for _ in range(span - 1):
                            row.append("")
                    if grid_after:
                        row.extend([""] * grid_after)
                    # Preserve original row positions including blank separator rows.
                    grid.append(row)
                if grid and any(any(cell.strip() for cell in r) for r in grid):
                    widths = {len(r) for r in grid}
                    target_w = max(expected_cols, max(widths))
                    if len(widths) > 1 or (expected_cols and max(widths) != expected_cols):
                        layout_warnings.append(
                            f"Table_{t_idx}: uneven row widths {sorted(widths)} vs tblGrid={expected_cols}; padded trailing blanks"
                        )
                        grid = [r + [""] * (target_w - len(r)) for r in grid]
                    if has_nested:
                        layout_warnings.append(
                            f"Table_{t_idx}: nested Word table detected; verify cell alignment manually"
                        )
                    tables.append(grid)
    return images, tables, layout_warnings


def _infer_paper(rel: Path, paper_map: dict[str, str]) -> str:
    """Default to the complete relative path (consistent with forensics.py); group only via explicit map/paper/container."""
    posix = rel.as_posix()
    if posix in paper_map:
        return paper_map[posix]
    if rel.name in paper_map:
        return paper_map[rel.name]
    return posix


def _parse_float(text: str) -> float | None:
    """Parse unambiguous plain decimals or strict US thousands-grouped numbers only.

    Never strips ambiguous commas (e.g. European '1,25' or list '1,2,3').
    """
    s = text.strip()
    if not s:
        return None
    if PLAIN_NUM_RX.fullmatch(s):
        val = float(s)
    elif THOUSANDS_NUM_RX.fullmatch(s):
        val = float(s.replace(",", ""))
    else:
        return None
    return val if abs(val) <= 1e12 else None


def _load_manifest_entries(root: Path, skipped_files: list) -> list[tuple[Path, Path, dict]]:
    """Share papers.json authorization contract with forensics.py: never expand beyond manifest."""
    manifest = root / "papers.json"
    if manifest.is_symlink() or manifest.stat().st_size > MAX_MANIFEST_BYTES:
        raise ValueError("use a local manifest up to 4 MB")
    doc = json.loads(manifest.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
    if set(doc) != {"files"} or not isinstance(doc["files"], list):
        raise ValueError('expected {"files":[...]} in papers.json')
    rows = doc["files"]
    if not 1 <= len(rows) <= 3000:
        raise ValueError("choose 1 to 3000 local inputs in papers.json")
    seen = set()
    entries = []
    for row in rows:
        if not isinstance(row, dict) or set(row) - MANIFEST_FIELDS or not isinstance(row.get("path"), str):
            raise ValueError("unknown or malformed file option in papers.json")
        rel = Path(row["path"])
        p = root / rel
        if (
            rel.is_absolute()
            or ".." in rel.parts
            or not rel.parts
            or p.is_symlink()
            or not p.resolve().is_relative_to(root)
            or p.resolve() in seen
            or p == manifest
        ):
            raise ValueError("use unique, project-local relative paths in papers.json")
        seen.add(p.resolve())
        entries.append((p, rel, dict(row)))
    return entries


def stage_corpus(
    root: Path,
    out: Path,
    paper_map: dict[str, str] | None = None,
    max_pixels: int = DEFAULT_MAX_PIXELS,
    target_pixels: int = DEFAULT_TARGET_PIXELS,
) -> dict:
    root = root.resolve(strict=True)
    out = out.resolve()
    if out.exists() or (root.is_dir() and out.is_relative_to(root)):
        raise ValueError("choose a new output directory outside inputs")
    paper_map = paper_map or {}
    out.mkdir(mode=0o700, parents=True)
    staged_dir = out / "staged"
    staged_dir.mkdir(mode=0o700)
    code_dir = out / "code_static_only"
    code_dir.mkdir(mode=0o700)
    docx_tables_dir = out / "docx_tables"
    docx_tables_dir.mkdir(mode=0o700)
    oversized_dir = out / "oversized_originals"
    oversized_dir.mkdir(mode=0o700)

    manifest_files = []
    quarantined_code = []
    blocked_files = []
    skipped_files = []
    conversions = []
    path_remap: dict[str, str] = {}
    counter = [0]

    def next_name(prefix: str, ext: str) -> str:
        counter[0] += 1
        safe_prefix = re.sub(r"[^A-Za-z0-9._-]+", "_", prefix)[:48].strip("_") or "item"
        return f"S{counter[0]:04d}_{safe_prefix}{ext.lower()}"

    def inherit_meta(base_cfg: dict | None, *, paper: str, label: str, asset: str, allowed_keys: set[str] | None = None) -> dict:
        entry = {}
        if base_cfg:
            for k, v in base_cfg.items():
                if k == "path":
                    continue
                if allowed_keys is not None and k not in allowed_keys:
                    continue
                entry[k] = v
        entry.setdefault("paper", paper)
        entry.setdefault("label", label)
        entry.setdefault("asset", asset)
        return entry

    def add_image(data: bytes, ext: str, paper: str, source_desc: str, label: str, asset: str, base_cfg: dict | None = None):
        orig_sha = sha256_bytes(data)
        ext = ext.lower()
        if ext in (".tif", ".tiff"):
            dims, is_multipage = _tiff_info(data)
            if is_multipage:
                skipped_files.append(
                    dict(
                        source=source_desc,
                        paper=paper,
                        source_sha256=orig_sha,
                        reason="multipage TIFF is not supported; export individual pages first",
                    )
                )
                return
        else:
            dims = image_dimensions(data, ext)
        dims_unverified = False
        if dims is None:
            try:
                dims = _probe_image_dims_cv(data, ext, out)
            except ImportError:
                dims_unverified = True
            except (ValueError, OSError) as exc:
                skipped_files.append(
                    dict(
                        source=source_desc,
                        paper=paper,
                        source_sha256=orig_sha,
                        reason=f"image header unreadable or unsupported: {exc}",
                    )
                )
                return
        if dims and dims[0] * dims[1] > MAX_DECODE_PIXELS:
            orig_name = next_name(Path(source_desc).stem + "_orig", ext)
            (oversized_dir / orig_name).write_bytes(data)
            skipped_files.append(
                dict(
                    source=source_desc,
                    paper=paper,
                    source_sha256=orig_sha,
                    reason=f"oversized image ({dims[0]}x{dims[1]}) exceeds hard decode cap ({MAX_DECODE_PIXELS} px)",
                    original_copy=f"oversized_originals/{orig_name}",
                )
            )
            return
        if dims and dims[0] * dims[1] > max_pixels:
            if base_cfg and base_cfg.get("regions"):
                skipped_files.append(
                    dict(
                        source=source_desc,
                        paper=paper,
                        source_sha256=orig_sha,
                        reason="oversized image has explicit pixel regions; refusing coordinate-altering downsample",
                    )
                )
                return
            orig_name = next_name(Path(source_desc).stem + "_orig", ext)
            (oversized_dir / orig_name).write_bytes(data)
            try:
                png_bytes, orig_wh, staged_wh, scale = downsample_image(
                    data, target_pixels, ext=ext, tmp_dir=out
                )
                staged_name = next_name(Path(source_desc).stem + "_screen", ".png")
                (staged_dir / staged_name).write_bytes(png_bytes)
                entry = inherit_meta(
                    base_cfg,
                    paper=paper,
                    label=label,
                    asset=asset,
                    allowed_keys={"paper", "version", "source", "label", "disclosure", "role", "sample", "asset", "run"},
                )
                entry["path"] = staged_name
                manifest_files.append(entry)
                if base_cfg and "path" in base_cfg:
                    path_remap[base_cfg["path"]] = staged_name
                conversions.append(
                    dict(
                        kind="oversized_image_downsample",
                        note="downsampled, losslessly encoded PNG screening copy",
                        source=source_desc,
                        source_sha256=orig_sha,
                        original_copy=f"oversized_originals/{orig_name}",
                        staged_path=f"staged/{staged_name}",
                        orig_wh=orig_wh,
                        staged_wh=staged_wh,
                        scale=scale,
                    )
                )
            except (ImportError, ValueError, OSError) as exc:
                skipped_files.append(
                    dict(
                        source=source_desc,
                        paper=paper,
                        source_sha256=orig_sha,
                        reason=f"oversized image ({dims[0]}x{dims[1]}): {exc}",
                        original_copy=f"oversized_originals/{orig_name}",
                    )
                )
            return
        staged_name = next_name(Path(source_desc).stem, ext)
        (staged_dir / staged_name).write_bytes(data)
        entry = inherit_meta(base_cfg, paper=paper, label=label, asset=asset)
        entry["path"] = staged_name
        manifest_files.append(entry)
        if base_cfg and "path" in base_cfg:
            path_remap[base_cfg["path"]] = staged_name
        conv = dict(
            kind="image_staged",
            source=source_desc,
            source_sha256=orig_sha,
            staged_path=f"staged/{staged_name}",
        )
        if dims_unverified:
            conv["dimensions_unverified"] = True
        conversions.append(conv)

    def handle_blob(
        data: bytes,
        rel_desc: str,
        ext: str,
        paper: str,
        allow_zip: bool,
        asset: str,
        base_cfg: dict | None = None,
    ):
        ext = ext.lower()
        orig_sha = sha256_bytes(data)
        if len(data) > MAX_FILE_BYTES:
            skipped_files.append(dict(source=rel_desc, paper=paper, reason="exceeds 128 MiB"))
            return
        if ext in BLOCKED_EXTS:
            blocked_files.append(
                dict(source=rel_desc, paper=paper, sha256=orig_sha, reason="macro or executable format")
            )
            return
        if ext in CODE_EXTS:
            qname = next_name(Path(rel_desc).stem, ext)
            (code_dir / qname).write_bytes(data)
            quarantined_code.append(
                dict(
                    source=rel_desc,
                    paper=paper,
                    sha256=orig_sha,
                    quarantined_path=f"code_static_only/{qname}",
                )
            )
            return
        if ext == ".zip":
            if not allow_zip:
                skipped_files.append(
                    dict(source=rel_desc, paper=paper, reason="nested archive skipped (single-layer limit)")
                )
                return
            try:
                with ZipFile(BytesIO(data)) as z:
                    entries = ooxml_safe.check_zip_safe(z)
                    for info in entries:
                        if info.is_dir():
                            continue
                        parts = info.filename.replace("\\", "/").split("/")
                        if any(p.startswith((".", "__MACOSX")) for p in parts):
                            continue
                        m_ext = Path(info.filename).suffix.lower()
                        child_cfg = (
                            {
                                k: v
                                for k, v in base_cfg.items()
                                if k in {"paper", "version", "source", "disclosure", "role", "sample", "run"}
                            }
                            if base_cfg
                            else None
                        )
                        handle_blob(
                            z.read(info),
                            f"{rel_desc}::{info.filename}",
                            m_ext,
                            paper,
                            allow_zip=False,
                            asset="supplement",
                            base_cfg=child_cfg,
                        )
            except (BadZipFile, ValueError, OSError) as exc:
                skipped_files.append(dict(source=rel_desc, paper=paper, reason=f"zip error: {exc}"))
            return
        if ext == ".xls":
            try:
                if base_cfg:
                    bad_opts = {"regions", "separator", "skip"} & base_cfg.keys()
                    if base_cfg.get("header") is False:
                        bad_opts.add("header=false")
                    if bad_opts:
                        raise ValueError(
                            f"unsupported manifest selector(s) for .xls->.xlsx conversion: {sorted(bad_opts)}"
                        )
                    if base_cfg.get("kind") == "workbook" and (
                        {"columns", "x", "axis_start", "layout", "compare_to"} & base_cfg.keys()
                    ):
                        raise ValueError(
                            "workbook mode cannot be combined with spectrum/table selectors"
                        )
                tmp_path = out / ".tmp_biff8.xls"
                tmp_path.write_bytes(data)
                try:
                    parsed = biff8.read_xls(tmp_path)
                finally:
                    tmp_path.unlink(missing_ok=True)
                req_sheet = base_cfg.get("sheet") if base_cfg else None
                sheets_to_write = parsed["sheets"]
                if req_sheet is not None:
                    matched = [s for s in sheets_to_write if s["name"] == req_sheet]
                    if not matched:
                        raise ValueError(f"requested sheet not found in .xls: {req_sheet}")
                    sheets_to_write = matched
                spectrum_keys = {"x", "columns", "compare_to", "layout", "axis_start", "axis"}
                wants_table_or_spectrum = bool(
                    base_cfg
                    and (
                        base_cfg.get("kind") in ("spectrum", "table")
                        or (spectrum_keys & base_cfg.keys())
                    )
                )
                if wants_table_or_spectrum and req_sheet is None:
                    visible = [s for s in sheets_to_write if not s.get("hidden")]
                    if len(visible) != 1:
                        raise ValueError(
                            "multi-sheet .xls with spectrum/table selectors requires explicit sheet"
                        )
                staged_name = next_name(Path(rel_desc).stem + "_biff8", ".xlsx")
                sheet_name_map = biff8.write_xlsx(
                    sheets_to_write, staged_dir / staged_name, datemode=parsed["datemode"]
                )
                entry = inherit_meta(
                    base_cfg,
                    paper=paper,
                    label=Path(rel_desc).name[:120],
                    asset=asset,
                    allowed_keys={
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
                        "compare_to",
                        "role",
                        "sample",
                        "asset",
                        "run",
                    },
                )
                entry["path"] = staged_name
                if "sheet" in entry and entry["sheet"] in sheet_name_map:
                    entry["sheet"] = sheet_name_map[entry["sheet"]]
                elif wants_table_or_spectrum and "sheet" not in entry:
                    orig_vis = next(s["name"] for s in sheets_to_write if not s.get("hidden"))
                    entry["sheet"] = sheet_name_map.get(orig_vis, orig_vis)
                manifest_files.append(entry)
                if base_cfg and "path" in base_cfg:
                    path_remap[base_cfg["path"]] = staged_name
                remapped = {k: v for k, v in sheet_name_map.items() if k != v}
                conv = dict(
                    kind="biff8_xls_to_xlsx",
                    source=rel_desc,
                    source_sha256=orig_sha,
                    staged_path=f"staged/{staged_name}",
                    datemode=parsed["datemode"],
                    sheets=len(sheets_to_write),
                    formulas_excluded=sum(s["formulas"] for s in sheets_to_write),
                    hidden_ranges=sum(s["hidden_ranges"] for s in sheets_to_write),
                    merged_cells=sum(s["merged"] for s in sheets_to_write),
                    skipped_non_worksheets=parsed.get("skipped_sheets", []),
                )
                if remapped:
                    conv["sheet_name_remap"] = remapped
                conversions.append(conv)
            except (ValueError, OSError, struct.error) as exc:
                target = blocked_files if "macro" in str(exc).lower() or "vba" in str(exc).lower() else skipped_files
                target.append(
                    dict(source=rel_desc, paper=paper, sha256=orig_sha, reason=f"xls rejected: {exc}")
                )
            return
        if ext == ".docx":
            try:
                imgs, tbls, layout_warnings = extract_docx(data)
                child_cfg = (
                    {
                        k: v
                        for k, v in base_cfg.items()
                        if k in {"paper", "version", "source", "disclosure", "role", "sample", "run"}
                    }
                    if base_cfg
                    else None
                )
                for idx, (img_name, img_bytes) in enumerate(imgs, 1):
                    add_image(
                        img_bytes,
                        Path(img_name).suffix.lower(),
                        paper,
                        f"{rel_desc}::word/media/{img_name}",
                        f"{Path(rel_desc).name} media {idx}",
                        "supplement",
                        base_cfg=child_cfg,
                    )
                wb_sheets = []
                for idx, grid in enumerate(tbls, 1):
                    csv_name = next_name(f"{Path(rel_desc).stem}_tbl{idx}", ".csv")
                    with (docx_tables_dir / csv_name).open("w", newline="", encoding="utf-8") as f:
                        csv.writer(f).writerows(grid)
                    cells = {}
                    num_count = 0
                    for r, row in enumerate(grid, 1):
                        for c, txt in enumerate(row, 1):
                            if not txt.strip():
                                continue
                            val = _parse_float(txt)
                            if val is not None:
                                cells[r, c] = ("number", val)
                                num_count += 1
                            else:
                                cells[r, c] = ("string", txt[:256])
                    if num_count >= 3:
                        wb_sheets.append(dict(name=f"Table_{idx}", hidden=False, cells=cells))
                if wb_sheets:
                    wb_name = next_name(Path(rel_desc).stem + "_tables", ".xlsx")
                    biff8.write_xlsx(wb_sheets, staged_dir / wb_name)
                    entry = inherit_meta(
                        child_cfg,
                        paper=paper,
                        label=f"{Path(rel_desc).name} tables",
                        asset="supplement",
                    )
                    entry["path"] = wb_name
                    entry["kind"] = "workbook"
                    manifest_files.append(entry)
                conv = dict(
                    kind="docx_extract",
                    source=rel_desc,
                    source_sha256=orig_sha,
                    images_extracted=len(imgs),
                    tables_extracted=len(tbls),
                    numeric_tables_staged=len(wb_sheets),
                )
                if layout_warnings:
                    conv["layout_warnings"] = layout_warnings
                conversions.append(conv)
            except (BadZipFile, ValueError, ET.ParseError, OSError) as exc:
                target = blocked_files if "macro" in str(exc).lower() else skipped_files
                target.append(
                    dict(source=rel_desc, paper=paper, sha256=orig_sha, reason=f"docx rejected: {exc}")
                )
            return
        if ext in IMAGE_EXTS:
            add_image(data, ext, paper, rel_desc, Path(rel_desc).name[:120], asset, base_cfg=base_cfg)
            return
        if ext in DIRECT_EXTS:
            staged_name = next_name(Path(rel_desc).stem, ext)
            (staged_dir / staged_name).write_bytes(data)
            entry = inherit_meta(base_cfg, paper=paper, label=Path(rel_desc).name[:120], asset=asset)
            entry["path"] = staged_name
            # Preserve absence of 'kind' on direct XLSX copies so ingest.py retains automatic XY spectrum extraction.
            manifest_files.append(entry)
            if base_cfg and "path" in base_cfg:
                path_remap[base_cfg["path"]] = staged_name
            conversions.append(
                dict(
                    kind="direct_copy",
                    source=rel_desc,
                    source_sha256=orig_sha,
                    staged_path=f"staged/{staged_name}",
                )
            )
            return
        skipped_files.append(dict(source=rel_desc, paper=paper, reason=f"unsupported extension {ext or '(none)'}"))

    used_manifest = False
    if root.is_file():
        if root.is_symlink():
            raise ValueError("symlink input refused")
        candidates = [(root, Path(root.name), None)]
    elif (root / "papers.json").is_file():
        used_manifest = True
        candidates = _load_manifest_entries(root, skipped_files)
    else:
        candidates = []
        for p in sorted(root.rglob("*")):
            rel = p.relative_to(root)
            if any(part.startswith(".") for part in rel.parts):
                continue
            if p.is_symlink():
                skipped_files.append(dict(source=rel.as_posix(), reason="symlink skipped"))
                continue
            if p.is_file():
                candidates.append((p, rel, None))

    for p, rel, cfg in candidates:
        rel_str = rel.as_posix()
        paper = (cfg or {}).get("paper") or _infer_paper(rel, paper_map)
        try:
            if not p.is_file():
                skipped_files.append(dict(source=rel_str, paper=paper, reason="missing file"))
                continue
            if p.stat().st_size > MAX_FILE_BYTES:
                skipped_files.append(dict(source=rel_str, paper=paper, reason="exceeds 128 MiB"))
                continue
            asset = (cfg or {}).get("asset") or (
                "supplement" if re.search(r"(?:^|[_\-/])(?:si|supp|esm|source)", rel_str, re.I) else "main"
            )
            handle_blob(p.read_bytes(), rel_str, p.suffix.lower(), paper, allow_zip=True, asset=asset, base_cfg=cfg)
        except OSError as exc:
            skipped_files.append(dict(source=rel_str, paper=paper, reason=str(exc)[:200]))

    # Remap compare_to references from original manifest paths to staged filenames.
    for entry in manifest_files:
        if "compare_to" in entry:
            orig_target = entry["compare_to"]
            if orig_target in path_remap:
                entry["compare_to"] = path_remap[orig_target]
            else:
                raise ValueError(f"compare_to target could not be staged: {orig_target}")

    (staged_dir / "papers.json").write_text(
        json.dumps(dict(files=manifest_files), ensure_ascii=False, indent=2), encoding="utf8"
    )
    summary = dict(
        schema=2,
        used_input_manifest=used_manifest,
        staged_files=len(manifest_files),
        quarantined_code=len(quarantined_code),
        blocked_files=len(blocked_files),
        skipped_files=len(skipped_files),
        conversions=conversions,
        code_static_only=quarantined_code,
        blocked=blocked_files,
        skipped=skipped_files,
    )
    (out / "staging_manifest.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf8"
    )
    return summary


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input", type=Path, help="local file or corpus directory (read-only)")
    cli.add_argument("--out", type=Path, required=True, help="new staging directory outside input")
    cli.add_argument("--paper-map", type=Path, help="optional JSON mapping relative paths to paper IDs")
    cli.add_argument("--max-pixels", type=int, default=DEFAULT_MAX_PIXELS)
    cli.add_argument("--target-pixels", type=int, default=DEFAULT_TARGET_PIXELS)
    args = cli.parse_args()
    try:
        if not 100_000 <= args.target_pixels <= args.max_pixels <= MAX_DECODE_PIXELS:
            raise ValueError("invalid pixel bounds")
        pmap = json.loads(args.paper_map.read_text(encoding="utf8")) if args.paper_map else {}
        if not isinstance(pmap, dict):
            raise ValueError("paper-map must be a JSON object")
        res = stage_corpus(args.input, args.out, pmap, args.max_pixels, args.target_pixels)
        print(
            json.dumps(
                {
                    k: res[k]
                    for k in ("staged_files", "quarantined_code", "blocked_files", "skipped_files")
                }
            )
        )
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
