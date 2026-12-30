"""Pure-Python read-only CFBF/BIFF8 (.xls) parser and minimal pure-value OOXML writer.

Security boundaries:
- Read-only; never executes macros, formulas, or external references.
- Explicitly rejects VBA/macro storages, Excel 4.0 macro sheets, and encrypted workbooks.
- Ignores cached formula results (identical to workbook.py).
"""

from __future__ import annotations

import html
import math
import re
import struct
from collections import defaultdict
from zipfile import ZIP_DEFLATED, ZipFile

CFBF_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
FREESECT = 0xFFFFFFFF
ENDOFCHAIN = 0xFFFFFFFE
FATSECT = 0xFFFFFFFD
DIFSECT = 0xFFFFFFFC
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_CELLS = 1_600_000
MAX_SHEETS = 256

MACRO_NAMES = {
    "_vba_project_cur",
    "_vba_project",
    "macros",
    "vba",
    "encryptioninfo",
    "encryptedpackage",
}
BUILTIN_DATE_IDS = set(range(14, 23)) | set(range(27, 37)) | set(range(45, 48)) | set(range(50, 59))
DATE_PATTERN = re.compile(r"[ymdhs]")
STRIP_QUOTES = re.compile(r'"[^"]*"|\\.|\[[^]]+\]')
XML_ILLEGAL_RX = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
MAX_SHEET_XML_BYTES = 90 * 1024 * 1024


def _letters(col_1based: int) -> str:
    text = ""
    n = col_1based
    while n:
        n, c = divmod(n - 1, 26)
        text = chr(65 + c) + text
    return text


def _read_chain(data: bytes, fat: list[int], start: int, sec_size: int, max_bytes: int) -> bytes:
    if start in (FREESECT, ENDOFCHAIN):
        return b""
    out = bytearray()
    seen = set()
    sec = start
    while sec not in (FREESECT, ENDOFCHAIN):
        if sec in seen or sec >= len(fat) or sec in (FATSECT, DIFSECT):
            raise ValueError("corrupt or cyclic CFBF sector chain")
        seen.add(sec)
        offset = (sec + 1) * sec_size
        if offset + sec_size > len(data):
            raise ValueError("truncated CFBF sector")
        out.extend(data[offset : offset + sec_size])
        if len(out) > max_bytes + sec_size:
            raise ValueError("CFBF stream exceeds size limit")
        sec = fat[sec]
    return bytes(out)


def _read_mini_chain(
    mini_stream: bytes, minifat: list[int], start: int, mini_size: int, size: int
) -> bytes:
    out = bytearray()
    seen = set()
    sec = start
    while sec not in (FREESECT, ENDOFCHAIN) and len(out) < size:
        if sec in seen or sec >= len(minifat):
            raise ValueError("corrupt or cyclic CFBF mini-stream chain")
        seen.add(sec)
        offset = sec * mini_size
        if offset + mini_size > len(mini_stream):
            raise ValueError("truncated CFBF mini-stream")
        out.extend(mini_stream[offset : offset + mini_size])
        sec = minifat[sec]
    return bytes(out[:size])


def _extract_workbook_stream(data: bytes) -> bytes:
    if len(data) < 512 or data[:8] != CFBF_MAGIC:
        raise ValueError("not an OLE2/CFBF .xls file")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("legacy .xls exceeds 64 MiB limit")
    sec_shift, mini_shift = struct.unpack_from("<HH", data, 30)
    if sec_shift not in (9, 12) or mini_shift != 6:
        raise ValueError("unsupported CFBF sector geometry")
    sec_size = 1 << sec_shift
    mini_size = 1 << mini_shift
    _, first_dir, _, mini_cutoff, first_minifat, num_minifat, first_difat, num_difat = (
        struct.unpack_from("<IIIIIIII", data, 44)
    )
    difat = [s for s in struct.unpack_from("<109I", data, 76) if s != FREESECT]
    cur = first_difat
    seen_difat = set()
    entries_per_sec = sec_size // 4
    for _ in range(num_difat):
        if cur in (FREESECT, ENDOFCHAIN) or cur in seen_difat:
            break
        seen_difat.add(cur)
        off = (cur + 1) * sec_size
        if off + sec_size > len(data):
            raise ValueError("truncated DIFAT sector")
        vals = struct.unpack_from(f"<{entries_per_sec}I", data, off)
        difat.extend(s for s in vals[:-1] if s != FREESECT)
        cur = vals[-1]
    fat = []
    for sec in difat:
        off = (sec + 1) * sec_size
        if off + sec_size > len(data):
            raise ValueError("truncated FAT sector")
        fat.extend(struct.unpack_from(f"<{entries_per_sec}I", data, off))
    dir_raw = _read_chain(data, fat, first_dir, sec_size, 8 * 1024 * 1024)
    if len(dir_raw) < 128:
        raise ValueError("empty CFBF directory")
    root_start = None
    root_size = 0
    wb_entry = None
    for off in range(0, len(dir_raw) - 127, 128):
        entry = dir_raw[off : off + 128]
        name_len = struct.unpack_from("<H", entry, 64)[0]
        obj_type = entry[66]
        if obj_type == 0 or name_len < 2 or name_len > 64:
            continue
        name = entry[: name_len - 2].decode("utf-16le", "replace")
        low = name.lower()
        if low in MACRO_NAMES or low.startswith("_vba"):
            raise ValueError("macro-enabled or encrypted .xls is not supported")
        start_sec = struct.unpack_from("<I", entry, 116)[0]
        raw_size = struct.unpack_from("<Q", entry, 120)[0]
        size = raw_size & 0xFFFFFFFF if sec_shift == 9 else raw_size
        if obj_type == 5:
            root_start, root_size = start_sec, size
        elif obj_type == 2 and low == "workbook":
            wb_entry = (start_sec, size)
        elif obj_type == 2 and low == "book" and wb_entry is None:
            wb_entry = ("biff5", size)
    if wb_entry is None:
        raise ValueError("missing Workbook stream in .xls")
    if wb_entry[0] == "biff5":
        raise ValueError("pre-BIFF8 (.xls Excel 5/95) is not supported")
    start_sec, size = wb_entry
    if size > MAX_FILE_BYTES:
        raise ValueError("Workbook stream exceeds 64 MiB limit")
    if size < mini_cutoff:
        if root_start is None:
            raise ValueError("missing CFBF root stream")
        mini_stream = _read_chain(data, fat, root_start, sec_size, MAX_FILE_BYTES)[:root_size]
        minifat_raw = _read_chain(
            data, fat, first_minifat, sec_size, max(sec_size, num_minifat * sec_size)
        )
        minifat = list(struct.unpack_from(f"<{len(minifat_raw) // 4}I", minifat_raw, 0))
        return _read_mini_chain(mini_stream, minifat, start_sec, mini_size, size)
    return _read_chain(data, fat, start_sec, sec_size, MAX_FILE_BYTES)[:size]


def _iter_records(stream: bytes, start: int = 0):
    pos = start
    n = len(stream)
    while pos + 4 <= n:
        opcode, length = struct.unpack_from("<HH", stream, pos)
        end = pos + 4 + length
        if end > n:
            raise ValueError("truncated BIFF8 record")
        yield pos, opcode, stream[pos + 4 : end]
        pos = end


def _decode_rk(rk: int) -> float:
    is_div100 = bool(rk & 1)
    is_int = bool(rk & 2)
    if is_int:
        signed = struct.unpack("<i", struct.pack("<I", rk))[0] >> 2
        val = float(signed)
    else:
        val = struct.unpack("<d", struct.pack("<II", 0, rk & 0xFFFFFFFC))[0]
    return val / 100.0 if is_div100 else val


def _biff8_str(buf: bytes, off: int, len_bytes: int = 2) -> tuple[str, int]:
    if len_bytes == 1:
        nchars = buf[off]
        off += 1
    else:
        nchars = struct.unpack_from("<H", buf, off)[0]
        off += 2
    flags = buf[off]
    off += 1
    high = bool(flags & 0x01)
    ext = bool(flags & 0x04)
    rich = bool(flags & 0x08)
    rt = struct.unpack_from("<H", buf, off)[0] if rich else 0
    if rich:
        off += 2
    ext_len = struct.unpack_from("<I", buf, off)[0] if ext else 0
    if ext:
        off += 4
    nbytes = nchars * (2 if high else 1)
    raw = buf[off : off + nbytes]
    off += nbytes + rt * 4 + ext_len
    text = raw.decode("utf-16le" if high else "latin-1", "replace")
    return text, off


def _parse_sst(chunks: list[bytes]) -> list[str]:
    if not chunks or len(chunks[0]) < 8:
        return []
    unique_count = struct.unpack_from("<I", chunks[0], 4)[0]
    if unique_count > 600_000:
        raise ValueError("BIFF8 shared string limit")
    ci = 0
    pos = 8

    def read_bytes(k: int) -> bytes:
        nonlocal ci, pos
        out = bytearray()
        while len(out) < k:
            if ci >= len(chunks):
                raise ValueError("truncated BIFF8 SST")
            avail = len(chunks[ci]) - pos
            if avail <= 0:
                ci += 1
                pos = 0
                continue
            take = min(k - len(out), avail)
            out.extend(chunks[ci][pos : pos + take])
            pos += take
        return bytes(out)

    strings = []
    for _ in range(unique_count):
        if ci >= len(chunks):
            break
        if pos >= len(chunks[ci]):
            ci += 1
            pos = 0
            if ci >= len(chunks):
                break
        nchars = struct.unpack_from("<H", read_bytes(2), 0)[0]
        flags = read_bytes(1)[0]
        high = bool(flags & 0x01)
        ext = bool(flags & 0x04)
        rich = bool(flags & 0x08)
        rt = struct.unpack_from("<H", read_bytes(2), 0)[0] if rich else 0
        ext_len = struct.unpack_from("<I", read_bytes(4), 0)[0] if ext else 0
        parts = []
        rem = nchars
        while rem > 0:
            if ci >= len(chunks):
                raise ValueError("truncated BIFF8 SST string")
            if pos >= len(chunks[ci]):
                ci += 1
                pos = 0
                if ci >= len(chunks):
                    raise ValueError("truncated BIFF8 SST continue")
                # BIFF8 CONTINUE record starts with a 1-byte compression flag for split strings.
                high = bool(chunks[ci][0] & 0x01)
                pos = 1
            bpc = 2 if high else 1
            avail_chars = (len(chunks[ci]) - pos) // bpc
            take = min(rem, avail_chars)
            if take <= 0:
                raise ValueError("malformed BIFF8 SST character boundary")
            raw = chunks[ci][pos : pos + take * bpc]
            pos += take * bpc
            parts.append(raw.decode("utf-16le" if high else "latin-1", "replace"))
            rem -= take
        skip = rt * 4 + ext_len
        if skip:
            read_bytes(skip)
        strings.append("".join(parts).strip()[:512])
    return strings


def read_xls(path) -> dict:
    """Parse a legacy BIFF8 .xls workbook read-only without executing macros or formulas."""
    data = path.read_bytes()
    stream = _extract_workbook_stream(data)

    date_fmt_ids = set(BUILTIN_DATE_IDS)
    date_xfs = set()
    xf_index = 0
    datemode = 0
    boundsheets = []
    skipped_sheets = []
    sst_chunks = []
    in_sst = False
    first_rec = True
    for _, opcode, payload in _iter_records(stream, 0):
        if first_rec:
            if opcode != 0x0809 or len(payload) < 4:
                raise ValueError("missing BIFF8 BOF record")
            vers, substream = struct.unpack_from("<HH", payload, 0)
            if vers != 0x0600 or substream != 0x0005:
                raise ValueError("unsupported BIFF version; only BIFF8 workbooks are supported")
            first_rec = False
            continue
        if opcode == 0x000A:  # EOF globals
            break
        if opcode == 0x002F:  # FILEPASS
            raise ValueError("encrypted .xls workbook is not supported")
        if opcode == 0x00D3:  # OBPROJ (VBA macro)
            raise ValueError("macro-enabled .xls workbook is not supported")
        if opcode == 0x0022 and len(payload) >= 2:  # DATEMODE
            datemode = struct.unpack_from("<H", payload, 0)[0]
        elif opcode == 0x041E and len(payload) >= 5:  # FORMAT
            fmt_id = struct.unpack_from("<H", payload, 0)[0]
            fmt_str, _ = _biff8_str(payload, 2, 2)
            cleaned = STRIP_QUOTES.sub("", fmt_str.lower())
            if DATE_PATTERN.search(cleaned):
                date_fmt_ids.add(fmt_id)
        elif opcode == 0x00E0 and len(payload) >= 4:  # XF
            fmt_id = struct.unpack_from("<H", payload, 2)[0]
            if fmt_id in date_fmt_ids:
                date_xfs.add(xf_index)
            xf_index += 1
        elif opcode == 0x0085 and len(payload) >= 8:  # BOUNDSHEET (MS-XLS BoundSheet8)
            bof_off = struct.unpack_from("<I", payload, 0)[0]
            vis = payload[4] & 0x03
            stype = payload[5]
            # MS-XLS BoundSheet8 dt: 0x00=worksheet, 0x01=Excel 4.0 macro sheet,
            # 0x02=chart sheet, 0x06=Visual Basic module.
            if stype in (0x01, 0x06):
                raise ValueError("macro or VBA module sheet in .xls is not supported")
            sname, _ = _biff8_str(payload, 6, 1)
            if stype == 0x00:
                boundsheets.append((bof_off, sname, vis != 0))
            elif stype == 0x02:
                skipped_sheets.append(dict(name=sname, kind="chart"))
            else:
                raise ValueError(f"unsupported BIFF8 sheet type 0x{stype:02x}")
        elif opcode == 0x00FC:  # SST
            sst_chunks = [payload]
            in_sst = True
        elif opcode == 0x003C and in_sst:  # CONTINUE for SST
            sst_chunks.append(payload)
        else:
            in_sst = False
    if first_rec or not 1 <= len(boundsheets) <= MAX_SHEETS:
        raise ValueError("no valid worksheets or sheet limit exceeded")
    shared = _parse_sst(sst_chunks) if sst_chunks else []

    sheets = []
    total_cells = 0
    for bof_off, sname, hidden in boundsheets:
        cells = {}
        formulas = 0
        hidden_ranges = 0
        merged = 0
        first = True
        for _, opcode, payload in _iter_records(stream, bof_off):
            if first:
                if opcode != 0x0809 or len(payload) < 4:
                    raise ValueError(f"bad worksheet BOF for {sname}")
                _, ws_sub = struct.unpack_from("<HH", payload, 0)
                if ws_sub == 0x0040:
                    raise ValueError("Excel 4.0 macro substream in .xls is not supported")
                if ws_sub != 0x0010:
                    raise ValueError(f"unexpected substream type 0x{ws_sub:04x} for {sname}")
                first = False
                continue
            if opcode == 0x000A:
                break
            if opcode == 0x0203 and len(payload) >= 14:  # NUMBER
                r, c, xf = struct.unpack_from("<HHH", payload, 0)
                val = struct.unpack_from("<d", payload, 6)[0]
                if math.isfinite(val):
                    kind = "date" if xf in date_xfs else "number"
                    cells[r + 1, c + 1] = (kind, val)
                    total_cells += 1
            elif opcode == 0x027E and len(payload) >= 10:  # RK
                r, c, xf = struct.unpack_from("<HHH", payload, 0)
                val = _decode_rk(struct.unpack_from("<I", payload, 6)[0])
                if math.isfinite(val):
                    kind = "date" if xf in date_xfs else "number"
                    cells[r + 1, c + 1] = (kind, val)
                    total_cells += 1
            elif opcode == 0x00BD and len(payload) >= 6:  # MULRK
                r, c_first = struct.unpack_from("<HH", payload, 0)
                c_last = struct.unpack_from("<H", payload, len(payload) - 2)[0]
                pos = 4
                for c in range(c_first, c_last + 1):
                    if pos + 6 > len(payload) - 2:
                        break
                    xf, rk = struct.unpack_from("<HI", payload, pos)
                    pos += 6
                    val = _decode_rk(rk)
                    if math.isfinite(val):
                        kind = "date" if xf in date_xfs else "number"
                        cells[r + 1, c + 1] = (kind, val)
                        total_cells += 1
            elif opcode == 0x00FD and len(payload) >= 10:  # LABELSST
                r, c, _ = struct.unpack_from("<HHH", payload, 0)
                idx = struct.unpack_from("<I", payload, 6)[0]
                if 0 <= idx < len(shared):
                    cells[r + 1, c + 1] = ("string", shared[idx])
                    total_cells += 1
            elif opcode == 0x0204 and len(payload) >= 9:  # LABEL
                r, c, _ = struct.unpack_from("<HHH", payload, 0)
                txt, _ = _biff8_str(payload, 6, 2)
                cells[r + 1, c + 1] = ("string", txt[:512])
                total_cells += 1
            elif opcode == 0x0006 and len(payload) >= 6:  # FORMULA (never trust cache)
                formulas += 1
            elif opcode == 0x0208 and len(payload) >= 14:  # ROW
                grbit = struct.unpack_from("<H", payload, 12)[0]
                if grbit & 0x0020:
                    hidden_ranges += 1
            elif opcode == 0x007D and len(payload) >= 10:  # COLINFO
                grbit = struct.unpack_from("<H", payload, 8)[0]
                if grbit & 0x0001:
                    hidden_ranges += 1
            elif opcode == 0x00E5 and len(payload) >= 2:  # MERGEDCELLS
                merged += struct.unpack_from("<H", payload, 0)[0]
            if total_cells > MAX_CELLS:
                raise ValueError("legacy .xls exceeds cell limit")
        sheets.append(
            dict(
                name=sname,
                hidden=hidden,
                cells=cells,
                formulas=formulas,
                hidden_ranges=hidden_ranges,
                merged=merged,
            )
        )
    return dict(datemode=datemode, sheets=sheets, skipped_sheets=skipped_sheets)


def write_xlsx(sheets: list[dict], dest, *, datemode: int = 0) -> dict[str, str]:
    """Write a minimal, pure-value OOXML workbook compatible with forensic/workbook.py and openpyxl.

    Each sheet dict has: name (str), hidden (bool, optional), cells (dict[(r, c), (kind, val)]).
    kind is 'number', 'date', or 'string'. Formula cells are intentionally omitted.
    Returns a mapping from each original sheet name to the exact serialized sheet name.
    """
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg_rel = "http://schemas.openxmlformats.org/package/2006/relationships"
    ct_ns = "http://schemas.openxmlformats.org/package/2006/content-types"
    sheet_tags = []
    rel_tags = []
    ct_overrides = [
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
    ]
    used_names = set()
    name_map: dict[str, str] = {}
    with ZipFile(dest, "w", compression=ZIP_DEFLATED) as z:
        z.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{pkg_rel}">'
            f'<Relationship Id="rId1" Type="{rel_ns}/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        z.writestr(
            "xl/styles.xml",
            f'<styleSheet xmlns="{ns}">'
            '<fonts count="1"><font/></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
            '<borders count="1"><border/></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="2">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="22" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
            "</cellXfs></styleSheet>",
        )
        for idx, sh in enumerate(sheets, 1):
            orig_name = sh["name"] or f"Sheet{idx}"
            clean_title = XML_ILLEGAL_RX.sub("", orig_name)
            # Preserve valid leading/trailing spaces in Excel sheet names; replace only forbidden characters.
            base_name = re.sub(r'[:\\/?*\[\]]', "_", clean_title)[:31]
            name = base_name if base_name.strip() else f"Sheet{idx}"
            suffix = 1
            while name in used_names:
                tag = f"_{suffix}"
                name = base_name[: 31 - len(tag)] + tag
                suffix += 1
            used_names.add(name)
            name_map[orig_name] = name
            state_attr = ' state="hidden"' if sh.get("hidden") else ""
            sheet_tags.append(
                f'<sheet name="{html.escape(name)}" sheetId="{idx}" r:id="rId{idx}"{state_attr}/>'
            )
            rel_tags.append(
                f'<Relationship Id="rId{idx}" Type="{rel_ns}/worksheet" '
                f'Target="worksheets/sheet{idx}.xml"/>'
            )
            ct_overrides.append(
                f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            )
            by_row = defaultdict(list)
            for (r, c), item in sh["cells"].items():
                if r >= 1 and c >= 1:
                    by_row[r].append((c, item))
            with z.open(f"xl/worksheets/sheet{idx}.xml", "w") as ws_out:
                head = f'<worksheet xmlns="{ns}"><sheetData>'.encode("utf-8")
                written = len(head)
                ws_out.write(head)
                for r in sorted(by_row):
                    c_xml = []
                    for c, (kind, val) in sorted(by_row[r]):
                        ref = f"{_letters(c)}{r}"
                        if kind == "string":
                            txt = html.escape(XML_ILLEGAL_RX.sub("", str(val)))
                            c_xml.append(f'<c r="{ref}" t="inlineStr"><is><t>{txt}</t></is></c>')
                        elif kind == "date":
                            num = 0.0 if val == 0 else val
                            c_xml.append(f'<c r="{ref}" s="1"><v>{num!r}</v></c>')
                        elif kind == "number":
                            num = 0.0 if val == 0 else val
                            c_xml.append(f'<c r="{ref}"><v>{num!r}</v></c>')
                    if c_xml:
                        chunk = f'<row r="{r}">{"".join(c_xml)}</row>'.encode("utf-8")
                        written += len(chunk)
                        if written > MAX_SHEET_XML_BYTES:
                            raise ValueError(f"staged worksheet XML exceeds size limit: {name}")
                        ws_out.write(chunk)
                ws_out.write(b"</sheetData></worksheet>")
        rel_tags.append(
            f'<Relationship Id="rId{len(sheets) + 1}" Type="{rel_ns}/styles" Target="styles.xml"/>'
        )
        wb_pr = '<workbookPr date1904="1"/>' if datemode else ""
        z.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{ns}" xmlns:r="{rel_ns}">{wb_pr}<sheets>{"".join(sheet_tags)}</sheets></workbook>',
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="{pkg_rel}">{"".join(rel_tags)}</Relationships>',
        )
        z.writestr(
            "[Content_Types].xml",
            f'<Types xmlns="{ct_ns}">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'{"".join(ct_overrides)}</Types>',
        )
    return name_map
