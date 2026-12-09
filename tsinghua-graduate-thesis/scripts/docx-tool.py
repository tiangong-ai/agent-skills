#!/usr/bin/env python3
"""Inspect and safely repair Tsinghua graduate thesis Word (.docx) files."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

COMMON_NAMESPACES = {
    "w": W_NS,
    "r": R_NS,
    "m": M_NS,
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "o": "urn:schemas-microsoft-com:office:office",
    "v": "urn:schemas-microsoft-com:vml",
    "w10": "urn:schemas-microsoft-com:office:word",
    "w14": "http://schemas.microsoft.com/office/word/2010/wordml",
    "w15": "http://schemas.microsoft.com/office/word/2012/wordml",
    "w16": "http://schemas.microsoft.com/office/word/2018/wordml",
    "w16cid": "http://schemas.microsoft.com/office/word/2016/wordml/cid",
    "wpc": "http://schemas.microsoft.com/office/word/2010/wordprocessingCanvas",
    "wpi": "http://schemas.microsoft.com/office/word/2010/wordprocessingInk",
    "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
    "wpg": "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
    "wne": "http://schemas.microsoft.com/office/word/2006/wordml",
    "xml": "http://www.w3.org/XML/1998/namespace",
}

MAX_ZIP_ENTRIES = 10000
MAX_UNCOMPRESSED_BYTES = 256 * 1024 * 1024

A4_WIDTH_TWIPS = 11906
A4_HEIGHT_TWIPS = 16838

# 1 inch = 1440 twips = 2.54 cm
TWIPS_PER_CM = 1440.0 / 2.54

PRESET_SPECS = {
    "cover-chinese": {
        "top": 3402,
        "bottom": 3402,
        "left": 2268,
        "right": 2268,
        "gutter": 0,
    },
    "cover-english": {
        "top": 3118,
        "bottom": 2835,
        "left": 2041,
        "right": 2041,
        "gutter": 0,
    },
    "content-a4": {
        "top": 1701,
        "bottom": 1701,
        "left": 1701,
        "right": 1701,
        "gutter": 0,
        "header": 1247,
        "footer": 1247,
    },
}

STYLE_SPECS = {
    "Normal": {
        "aliases": {"normal", "正文"},
        "eastAsia": "SimSun",
        "ascii": "Times New Roman",
        "hAnsi": "Times New Roman",
        "sz": 24,  # 12pt (小四)
        "jc": "both",
        "line": 400,  # 20pt exact
        "lineRule": "exact",
        "before": 0,
        "after": 0,
        "firstLineChars": 200,
    },
    "Heading1": {
        "aliases": {"heading1", "heading 1", "1", "标题 1", "标题1"},
        "eastAsia": "SimHei",
        "ascii": "Arial",
        "hAnsi": "Arial",
        "sz": 32,  # 16pt (三号)
        "jc": "center",
        "line": 240,  # single
        "lineRule": "auto",
        "before": 480,  # 24pt
        "after": 360,  # 18pt
        "firstLineChars": 0,
    },
    "Heading2": {
        "aliases": {"heading2", "heading 2", "2", "标题 2", "标题2"},
        "eastAsia": "SimHei",
        "ascii": "Arial",
        "hAnsi": "Arial",
        "sz": 28,  # 14pt (四号)
        "jc": "left",
        "line": 400,  # 20pt exact
        "lineRule": "exact",
        "before": 480,  # 24pt
        "after": 120,  # 6pt
        "firstLineChars": 0,
    },
    "Heading3": {
        "aliases": {"heading3", "heading 3", "3", "标题 3", "标题3"},
        "eastAsia": "SimHei",
        "ascii": "Arial",
        "hAnsi": "Arial",
        "sz": 26,  # 13pt
        "jc": "left",
        "line": 400,  # 20pt exact
        "lineRule": "exact",
        "before": 240,  # 12pt
        "after": 120,  # 6pt
        "firstLineChars": 0,
    },
    "Heading4": {
        "aliases": {"heading4", "heading 4", "4", "标题 4", "标题4"},
        "eastAsia": "SimHei",
        "ascii": "Arial",
        "hAnsi": "Arial",
        "sz": 24,  # 12pt (小四)
        "jc": "left",
        "line": 400,  # 20pt exact
        "lineRule": "exact",
        "before": 240,  # 12pt
        "after": 120,  # 6pt
        "firstLineChars": 0,
        "severity": "recommended",
    },
    "Header": {
        "aliases": {"header", "页眉"},
        "eastAsia": "SimSun",
        "ascii": "Times New Roman",
        "hAnsi": "Times New Roman",
        "sz": 21,  # 10.5pt (五号)
        "jc": "center",
        "before": 0,
        "after": 0,
    },
    "Footer": {
        "aliases": {"footer", "页脚"},
        "eastAsia": "SimSun",
        "requireEastAsia": False,
        "ascii": "Times New Roman",
        "hAnsi": "Times New Roman",
        "sz": 21,  # 10.5pt (五号)
        "jc": "center",
        "before": 0,
        "after": 0,
    },
    "FootnoteText": {
        "aliases": {"footnotetext", "footnote text", "脚注文本"},
        "eastAsia": "SimSun",
        "ascii": "Times New Roman",
        "hAnsi": "Times New Roman",
        "sz": 18,  # 9pt (小五)
        "jc": "both",
        "line": 240,  # single
        "lineRule": "auto",
        "before": 0,
        "after": 0,
    },
}

FONT_EQUIVALENTS = {
    "SimSun": {"simsun", "宋体", "nsimsun", "新宋体"},
    "SimHei": {"simhei", "黑体"},
    "FangSong": {"fangsong", "仿宋", "fangsong_gb2312"},
    "Times New Roman": {"times new roman"},
    "Arial": {"arial"},
}

MAJOR_PART_PATTERNS = [
    ("abstract-cn", re.compile(r"^摘\s*要$")),
    ("abstract-en", re.compile(r"^abstract$", re.IGNORECASE)),
    ("toc", re.compile(r"^目\s*录$")),
    ("lists", re.compile(r"^(插图|附表|图表)清单$")),
    ("symbols", re.compile(r"^符号和缩略语说明$")),
    ("references", re.compile(r"^参考文献$")),
    ("appendix", re.compile(r"^附\s*录")),
    ("acknowledgements", re.compile(r"^致\s*谢$")),
    ("statement", re.compile(r"^(声明|学位论文原创性声明)")),
    ("resume", re.compile(r"^个人简历")),
    ("advisor-comments", re.compile(r"^(指导教师|指导小组).*评语$")),
    ("resolution", re.compile(r"^答辩委员会决议书$")),
]


class DocxToolError(Exception):
    def __init__(self, message: str, code: int = 2) -> None:
        super().__init__(message)
        self.code = code


def w_tag(name: str) -> str:
    return f"{{{W_NS}}}{name}"


def w_attr(el: ET.Element | None, name: str) -> str | None:
    if el is None:
        return None
    return el.attrib.get(w_tag(name))


def to_int(val: str | None) -> int | None:
    if val is None:
        return None
    try:
        return int(val)
    except ValueError:
        return None


def twips_to_cm(val: int | None) -> float | None:
    if val is None:
        return None
    return round(val / TWIPS_PER_CM, 2)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def register_xml_namespaces(raw_xml: bytes) -> None:
    for prefix, uri in COMMON_NAMESPACES.items():
        if prefix != "xml":
            ET.register_namespace(prefix, uri)
    try:
        text = raw_xml.decode("utf-8", errors="ignore")
        for match in re.finditer(r'xmlns:([A-Za-z0-9_.-]+)="([^"]+)"', text[:4096]):
            prefix, uri = match.groups()
            if prefix != "xml":
                ET.register_namespace(prefix, uri)
    except Exception:
        pass


def validate_zip_archive(path: Path) -> zipfile.ZipFile:
    if not path.exists() or not path.is_file():
        raise DocxToolError(f"Input file does not exist or is not a regular file: {path}", 2)
    if path.suffix.lower() == ".docm":
        raise DocxToolError("Macro-enabled .docm documents are rejected by security policy.", 2)

    try:
        zf = zipfile.ZipFile(path, "r")
    except zipfile.BadZipFile as exc:
        raise DocxToolError(f"Input is not a valid ZIP/OOXML archive: {exc}", 2) from exc

    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        zf.close()
        raise DocxToolError(f"Archive has too many entries ({len(infos)} > {MAX_ZIP_ENTRIES}).", 2)

    total_uncompressed = 0
    names = set()
    for info in infos:
        name = info.filename
        if (
            not name
            or name.startswith("/")
            or "\\" in name
            or re.match(r"^[A-Za-z]:", name)
            or ".." in name.split("/")
        ):
            zf.close()
            raise DocxToolError(f"Unsafe ZIP entry path rejected: {name!r}", 2)
        total_uncompressed += info.file_size
        if total_uncompressed > MAX_UNCOMPRESSED_BYTES:
            zf.close()
            raise DocxToolError("Archive exceeds uncompressed size safety limit (256MB).", 2)
        names.add(name)

    if "word/document.xml" not in names:
        zf.close()
        raise DocxToolError("Archive is missing required word/document.xml part.", 2)
    if "word/vbaProject.bin" in names or any(n.lower().endswith("vbaproject.bin") for n in names):
        zf.close()
        raise DocxToolError("Archive contains embedded VBA macros (vbaProject.bin) and was rejected.", 2)

    return zf


def approx_cm(actual: float | None, target: float, tol: float = 0.12) -> bool:
    return actual is not None and abs(actual - target) <= tol


def classify_section(sec: dict) -> str:
    if not sec["isA4"]:
        return "non-compliant"
    m = sec["marginsCm"]
    if sec["orientation"] == "portrait":
        if (
            approx_cm(m["top"], 6.0)
            and approx_cm(m["bottom"], 6.0)
            and approx_cm(m["left"], 4.0)
            and approx_cm(m["right"], 4.0)
            and approx_cm(m["gutter"] or 0.0, 0.0)
        ):
            return "cover-chinese"
        if (
            approx_cm(m["top"], 5.5)
            and approx_cm(m["bottom"], 5.0)
            and approx_cm(m["left"], 3.6)
            and approx_cm(m["right"], 3.6)
            and approx_cm(m["gutter"] or 0.0, 0.0)
        ):
            return "cover-english"
    if (
        approx_cm(m["top"], 3.0)
        and approx_cm(m["bottom"], 3.0)
        and approx_cm(m["left"], 3.0)
        and approx_cm(m["right"], 3.0)
        and approx_cm(m["gutter"] or 0.0, 0.0)
        and approx_cm(m["header"], 2.2)
        and approx_cm(m["footer"], 2.2)
    ):
        return "content-a4"
    return "non-compliant"


def parse_section(sect_pr: ET.Element, index: int) -> dict:
    pg_sz = sect_pr.find(w_tag("pgSz"))
    pg_mar = sect_pr.find(w_tag("pgMar"))
    pg_num = sect_pr.find(w_tag("pgNumType"))
    sec_type_el = sect_pr.find(w_tag("type"))
    section_type = w_attr(sec_type_el, "val")

    w_twips = to_int(w_attr(pg_sz, "w"))
    h_twips = to_int(w_attr(pg_sz, "h"))
    orient = w_attr(pg_sz, "orient")
    if not orient:
        if w_twips and h_twips and w_twips > h_twips:
            orient = "landscape"
        else:
            orient = "portrait"

    w_cm = twips_to_cm(w_twips)
    h_cm = twips_to_cm(h_twips)
    if orient == "landscape":
        is_a4 = approx_cm(w_cm, 29.7, 0.2) and approx_cm(h_cm, 21.0, 0.2)
    else:
        is_a4 = approx_cm(w_cm, 21.0, 0.2) and approx_cm(h_cm, 29.7, 0.2)

    margins = {
        "top": twips_to_cm(to_int(w_attr(pg_mar, "top"))),
        "bottom": twips_to_cm(to_int(w_attr(pg_mar, "bottom"))),
        "left": twips_to_cm(to_int(w_attr(pg_mar, "left"))),
        "right": twips_to_cm(to_int(w_attr(pg_mar, "right"))),
        "gutter": twips_to_cm(to_int(w_attr(pg_mar, "gutter")) or 0),
        "header": twips_to_cm(to_int(w_attr(pg_mar, "header"))),
        "footer": twips_to_cm(to_int(w_attr(pg_mar, "footer"))),
    }

    headers = [w_attr(el, "type") or "default" for el in sect_pr.findall(w_tag("headerReference"))]
    footers = [w_attr(el, "type") or "default" for el in sect_pr.findall(w_tag("footerReference"))]

    sec = {
        "index": index,
        "sectionType": section_type,
        "orientation": orient,
        "widthCm": w_cm,
        "heightCm": h_cm,
        "isA4": is_a4,
        "marginsCm": margins,
        "pageNumbering": {
            "fmt": w_attr(pg_num, "fmt"),
            "start": to_int(w_attr(pg_num, "start")),
        },
        "headers": headers,
        "footers": footers,
    }
    sec["preset"] = classify_section(sec)
    return sec


def collect_sections(doc_root: ET.Element) -> list[tuple[ET.Element, dict]]:
    body = doc_root.find(w_tag("body"))
    if body is None:
        return []
    elements: list[ET.Element] = []
    for p in body.findall(w_tag("p")):
        p_pr = p.find(w_tag("pPr"))
        if p_pr is not None:
            sect_pr = p_pr.find(w_tag("sectPr"))
            if sect_pr is not None:
                elements.append(sect_pr)
    trailing = body.find(w_tag("sectPr"))
    if trailing is not None:
        elements.append(trailing)
    return [(el, parse_section(el, idx + 1)) for idx, el in enumerate(elements)]


def font_matches(actual: str | None, expected: str) -> bool:
    if not actual:
        return False
    return actual.strip().lower() in FONT_EQUIVALENTS.get(expected, {expected.lower()})


def match_core_style_key(style_id: str | None, style_name: str | None) -> str | None:
    candidates = {
        (style_id or "").strip().lower(),
        (style_name or "").strip().lower(),
    }
    for key, spec in STYLE_SPECS.items():
        if key.lower() in candidates or (candidates & spec["aliases"]):
            return key
    return None


def parse_styles(styles_root: ET.Element | None) -> dict[str, dict]:
    if styles_root is None:
        return {}
    found: dict[str, dict] = {}
    for style_el in styles_root.findall(w_tag("style")):
        style_id = w_attr(style_el, "styleId")
        name_el = style_el.find(w_tag("name"))
        style_name = w_attr(name_el, "val")
        key = match_core_style_key(style_id, style_name)
        if not key or key in found:
            continue
        r_pr = style_el.find(w_tag("rPr"))
        r_fonts = r_pr.find(w_tag("rFonts")) if r_pr is not None else None
        sz_el = r_pr.find(w_tag("sz")) if r_pr is not None else None
        p_pr = style_el.find(w_tag("pPr"))
        spacing = p_pr.find(w_tag("spacing")) if p_pr is not None else None
        jc_el = p_pr.find(w_tag("jc")) if p_pr is not None else None
        ind_el = p_pr.find(w_tag("ind")) if p_pr is not None else None

        sz_half = to_int(w_attr(sz_el, "val"))
        line_val = to_int(w_attr(spacing, "line"))
        line_rule = w_attr(spacing, "lineRule")
        before_twips = to_int(w_attr(spacing, "before"))
        after_twips = to_int(w_attr(spacing, "after"))
        first_line = to_int(w_attr(ind_el, "firstLine"))
        first_line_chars = to_int(w_attr(ind_el, "firstLineChars"))

        found[key] = {
            "styleId": style_id,
            "name": style_name,
            "eastAsia": w_attr(r_fonts, "eastAsia"),
            "ascii": w_attr(r_fonts, "ascii"),
            "hAnsi": w_attr(r_fonts, "hAnsi"),
            "sizePt": round(sz_half / 2.0, 2) if sz_half is not None else None,
            "jc": w_attr(jc_el, "val"),
            "line": line_val,
            "linePt": round(line_val / 20.0, 2) if line_val is not None and line_rule in ("exact", "atLeast") else None,
            "lineRule": line_rule,
            "beforePt": round(before_twips / 20.0, 2) if before_twips is not None else None,
            "afterPt": round(after_twips / 20.0, 2) if after_twips is not None else None,
            "firstLine": first_line,
            "firstLineChars": first_line_chars,
        }
    return found


def bool_val(el: ET.Element | None) -> bool | None:
    if el is None:
        return None
    val = w_attr(el, "val")
    if val is None:
        return True
    return val.lower() in {"1", "true", "on", "yes"}


def parse_settings(settings_root: ET.Element | None) -> dict:
    if settings_root is None:
        return {"present": False, "updateFields": False, "evenAndOddHeaders": False}
    return {
        "present": True,
        "updateFields": bool(bool_val(settings_root.find(w_tag("updateFields")))),
        "evenAndOddHeaders": bool(bool_val(settings_root.find(w_tag("evenAndOddHeaders")))),
    }


def paragraph_text(p: ET.Element) -> str:
    parts = [el.text for el in p.iter(w_tag("t")) if el.text]
    return "".join(parts).strip()


def scan_structure(doc_root: ET.Element) -> dict:
    body = doc_root.find(w_tag("body"))
    if body is None:
        return {
            "detectedParts": [],
            "tocFieldPresent": False,
            "tableCount": 0,
            "drawingCount": 0,
            "mathCount": 0,
            "consecutiveEmptyParagraphRuns": 0,
            "localOverrideParagraphs": 0,
            "chineseAbstract": {"found": False},
        }

    detected_parts: list[dict] = []
    toc_field_present = False
    consecutive_empty = 0
    empty_runs = 0
    local_override_paragraphs = 0
    abstract_state = "none"  # none -> inside -> done
    abstract_chars = 0
    abstract_has_graphics = False

    children = list(body)
    for idx, child in enumerate(children):
        tag = child.tag
        if tag == w_tag("tbl"):
            if abstract_state == "inside":
                abstract_has_graphics = True
            consecutive_empty = 0
            continue
        if tag != w_tag("p"):
            continue

        text = paragraph_text(child)
        has_drawing = child.find(f".//{w_tag('drawing')}") is not None or child.find(f".//{w_tag('pict')}") is not None
        p_pr = child.find(w_tag("pPr"))
        p_style = w_attr(p_pr.find(w_tag("pStyle")) if p_pr is not None else None, "val")
        has_sect_break = p_pr is not None and p_pr.find(w_tag("sectPr")) is not None

        for instr in child.iter(w_tag("instrText")):
            if instr.text and "TOC" in instr.text.upper():
                toc_field_present = True
        for fld in child.iter(w_tag("fldSimple")):
            instr_attr = w_attr(fld, "instr") or ""
            if "TOC" in instr_attr.upper():
                toc_field_present = True

        # Check direct run font/size overrides on ordinary body paragraphs
        if (p_style is None or p_style.lower() in {"normal", "bodytext"}) and text:
            has_local_override = False
            for r in child.findall(w_tag("r")):
                r_pr = r.find(w_tag("rPr"))
                if r_pr is not None and (r_pr.find(w_tag("rFonts")) is not None or r_pr.find(w_tag("sz")) is not None):
                    has_local_override = True
                    break
            if has_local_override:
                local_override_paragraphs += 1

        if not text and not has_drawing and not has_sect_break:
            consecutive_empty += 1
            if consecutive_empty == 2:
                empty_runs += 1
        else:
            consecutive_empty = 0

        normalized = re.sub(r"\s+", "", text)
        matched_part = None
        if normalized:
            for part_id, pattern in MAJOR_PART_PATTERNS:
                if pattern.match(text.strip()) or pattern.match(normalized):
                    matched_part = part_id
                    break
        if matched_part:
            detected_parts.append({"part": matched_part, "heading": text[:60], "blockIndex": idx})

        if matched_part == "abstract-cn" and abstract_state == "none":
            abstract_state = "inside"
            continue
        if abstract_state == "inside":
            is_heading_style = bool(p_style and ("heading" in p_style.lower() or p_style in {"1", "2", "3"}))
            if matched_part or is_heading_style or has_sect_break:
                abstract_state = "done"
            else:
                if has_drawing:
                    abstract_has_graphics = True
                if text and not re.match(r"^关键词[:：]", text):
                    abstract_chars += len(re.sub(r"\s+", "", text))

    table_count = len(body.findall(f".//{w_tag('tbl')}"))
    drawing_count = len(body.findall(f".//{w_tag('drawing')}")) + len(body.findall(f".//{w_tag('pict')}"))
    math_count = len(body.findall(f".//{{{M_NS}}}oMath"))

    return {
        "detectedParts": detected_parts,
        "tocFieldPresent": toc_field_present,
        "tableCount": table_count,
        "drawingCount": drawing_count,
        "mathCount": math_count,
        "consecutiveEmptyParagraphRuns": empty_runs,
        "localOverrideParagraphs": local_override_paragraphs,
        "chineseAbstract": {
            "found": abstract_state != "none",
            "charCount": abstract_chars if abstract_state != "none" else 0,
            "hasGraphicsOrTables": abstract_has_graphics if abstract_state != "none" else False,
        },
    }


def evaluate_findings(
    sections: list[dict],
    styles: dict[str, dict],
    settings: dict,
    structure: dict,
    has_styles: bool,
    output_mode: str = "electronic",
) -> list[dict]:
    findings: list[dict] = []

    for sec in sections:
        idx = sec["index"]
        m = sec["marginsCm"]
        if not sec["isA4"]:
            findings.append({
                "ruleId": "page.content-margins",
                "severity": "required",
                "location": f"section {idx}",
                "message": f"Page size {sec['widthCm']}cm x {sec['heightCm']}cm ({sec['orientation']}) is not A4.",
                "repairable": True,
            })
        if sec["preset"] == "non-compliant":
            findings.append({
                "ruleId": "page.content-margins",
                "severity": "required",
                "location": f"section {idx}",
                "message": (
                    f"Margins (T={m['top']}, B={m['bottom']}, L={m['left']}, R={m['right']}, "
                    f"gutter={m['gutter']}) do not match Tsinghua cover or 3.0cm content layout."
                ),
                "repairable": True,
            })
        if sec["preset"] in ("cover-chinese", "cover-english"):
            if sec["headers"] or sec["footers"]:
                findings.append({
                    "ruleId": "pagination.footer-style",
                    "severity": "required",
                    "location": f"section {idx}",
                    "message": (
                        f"Cover section ({sec['preset']}) should not attach headers/footers "
                        f"(headers={sec['headers']}, footers={sec['footers']})."
                    ),
                    "repairable": False,
                })
        else:
            if not (approx_cm(m["header"], 2.2) and approx_cm(m["footer"], 2.2)):
                findings.append({
                    "ruleId": "page.header-footer-distance",
                    "severity": "required",
                    "location": f"section {idx}",
                    "message": f"Header/footer distances ({m['header']}cm / {m['footer']}cm) should be 2.2cm.",
                    "repairable": True,
                })

        if output_mode == "electronic" and sec.get("sectionType") in ("oddPage", "evenPage"):
            findings.append({
                "ruleId": "page.electronic-blanks",
                "severity": "recommended",
                "location": f"section {idx}",
                "message": (
                    f"Section uses w:type={sec['sectionType']!r}, which can insert blank pages "
                    "for electronic submission unless required by department."
                ),
                "repairable": False,
            })

    if output_mode == "print" and len(sections) >= 2 and not any(s.get("sectionType") == "oddPage" for s in sections):
        findings.append({
            "ruleId": "print.body-right-page",
            "severity": "recommended",
            "location": "sections",
            "message": "Print mode multi-section document has no w:type='oddPage' break; verify body chapter 1 starts on a right-hand page.",
            "repairable": False,
        })

    if not has_styles:
        findings.append({
            "ruleId": "docx.core-styles",
            "severity": "required",
            "location": "word/styles.xml",
            "message": "Missing word/styles.xml; core Word styles cannot be verified.",
            "repairable": False,
        })
    else:
        style_rule_map = {
            "Normal": ("body-text.font", "body-text.paragraph"),
            "Heading1": ("heading.chapter", "heading.chapter"),
            "Heading2": ("heading.level-one", "heading.level-one"),
            "Heading3": ("heading.level-two", "heading.level-two"),
            "Heading4": ("heading.level-three", "heading.level-three"),
            "Header": ("header.style", "header.style"),
            "Footer": ("pagination.footer-style", "pagination.footer-style"),
            "FootnoteText": ("footnote.text-style", "footnote.text-style"),
        }
        for key, spec in STYLE_SPECS.items():
            actual = styles.get(key)
            if not actual:
                continue
            font_rule, para_rule = style_rule_map[key]
            severity = spec.get("severity", "required")
            expected_pt = round(spec["sz"] / 2.0, 2)
            font_issues = []
            if spec.get("requireEastAsia", True) and not font_matches(actual["eastAsia"], spec["eastAsia"]):
                font_issues.append(f"eastAsia={actual['eastAsia']!r} (expected {spec['eastAsia']})")
            if not font_matches(actual["ascii"], spec["ascii"]):
                font_issues.append(f"ascii={actual['ascii']!r} (expected {spec['ascii']})")
            if actual["sizePt"] != expected_pt:
                font_issues.append(f"size={actual['sizePt']}pt (expected {expected_pt}pt)")
            if font_issues:
                findings.append({
                    "ruleId": font_rule,
                    "severity": severity,
                    "location": f"styles.xml:{key}",
                    "message": f"Style {key} font mismatch: {'; '.join(font_issues)}.",
                    "repairable": True,
                })

            para_issues = []
            if "jc" in spec:
                actual_jc = actual["jc"] if actual["jc"] is not None else "left"
                if actual_jc != spec["jc"]:
                    para_issues.append(f"jc={actual['jc']!r} (expected {spec['jc']!r})")
            if "line" in spec:
                if spec["lineRule"] == "exact":
                    expected_line_pt = round(spec["line"] / 20.0, 2)
                    if actual["lineRule"] != "exact" or actual["linePt"] != expected_line_pt:
                        para_issues.append(f"line={actual['linePt']}pt/{actual['lineRule']} (expected {expected_line_pt}pt/exact)")
                else:
                    is_implicit_single = actual["line"] is None and actual["lineRule"] in (None, "auto")
                    is_explicit_single = actual["line"] == spec["line"] and actual["lineRule"] in (None, "auto")
                    if not (is_implicit_single or is_explicit_single):
                        para_issues.append(f"line={actual['line']}/{actual['lineRule']} (expected single)")
            if "before" in spec:
                expected_before = round(spec["before"] / 20.0, 2)
                actual_before = 0.0 if (expected_before == 0.0 and actual["beforePt"] is None) else actual["beforePt"]
                if actual_before != expected_before:
                    para_issues.append(f"before={actual['beforePt']}pt (expected {expected_before}pt)")
            if "after" in spec:
                expected_after = round(spec["after"] / 20.0, 2)
                actual_after = 0.0 if (expected_after == 0.0 and actual["afterPt"] is None) else actual["afterPt"]
                if actual_after != expected_after:
                    para_issues.append(f"after={actual['afterPt']}pt (expected {expected_after}pt)")
            if key == "Normal":
                has_two_chars = (
                    actual["firstLineChars"] == 200
                    or (actual["firstLine"] is not None and 420 <= actual["firstLine"] <= 560)
                )
                if not has_two_chars:
                    para_issues.append("missing 2-character first-line indent")
            if para_issues:
                findings.append({
                    "ruleId": para_rule,
                    "severity": severity,
                    "location": f"styles.xml:{key}",
                    "message": f"Style {key} paragraph mismatch: {'; '.join(para_issues)}.",
                    "repairable": True,
                })

    if not settings["updateFields"]:
        findings.append({
            "ruleId": "docx.fields-toc-update",
            "severity": "required",
            "location": "word/settings.xml",
            "message": "word/settings.xml does not enable w:updateFields=true.",
            "repairable": True,
        })

    cn_abs = structure["chineseAbstract"]
    if cn_abs["found"]:
        if cn_abs["charCount"] > 1000 or cn_abs["charCount"] < 800:
            findings.append({
                "ruleId": "abstract-cn.length",
                "severity": "required",
                "location": "chinese-abstract",
                "message": f"Chinese abstract has {cn_abs['charCount']} non-space chars (expected 800-1000).",
                "repairable": False,
            })
        if cn_abs["hasGraphicsOrTables"]:
            findings.append({
                "ruleId": "abstract-cn.no-graphics",
                "severity": "required",
                "location": "chinese-abstract",
                "message": "Chinese abstract contains embedded drawing/picture/table elements.",
                "repairable": False,
            })

    if structure["localOverrideParagraphs"] > 0:
        findings.append({
            "ruleId": "docx.core-styles",
            "severity": "recommended",
            "location": "word/document.xml",
            "message": f"{structure['localOverrideParagraphs']} body paragraph(s) have direct run font/size overrides.",
            "repairable": False,
        })

    if structure["consecutiveEmptyParagraphRuns"] > 0:
        findings.append({
            "ruleId": "structure.new-page",
            "severity": "recommended",
            "location": "word/document.xml",
            "message": f"Found {structure['consecutiveEmptyParagraphRuns']} run(s) of consecutive empty paragraphs; prefer explicit page/section breaks.",
            "repairable": False,
        })

    return findings


def inspect_docx(path: Path, output_mode: str = "electronic") -> dict:
    with validate_zip_archive(path) as zf:
        names = set(zf.namelist())
        doc_bytes = zf.read("word/document.xml")
        doc_root = ET.fromstring(doc_bytes)

        styles_root = ET.fromstring(zf.read("word/styles.xml")) if "word/styles.xml" in names else None
        settings_root = ET.fromstring(zf.read("word/settings.xml")) if "word/settings.xml" in names else None

    sections = [sec for _, sec in collect_sections(doc_root)]
    styles = parse_styles(styles_root)
    settings = parse_settings(settings_root)
    structure = scan_structure(doc_root)
    findings = evaluate_findings(
        sections, styles, settings, structure, styles_root is not None, output_mode=output_mode
    )

    parts = {
        "hasStyles": "word/styles.xml" in names,
        "hasSettings": "word/settings.xml" in names,
        "hasFootnotes": "word/footnotes.xml" in names,
        "hasFontTable": "word/fontTable.xml" in names,
        "hasVbaProject": False,
        "headers": sorted(n for n in names if re.match(r"^word/header\d*\.xml$", n)),
        "footers": sorted(n for n in names if re.match(r"^word/footer\d*\.xml$", n)),
    }

    return {
        "schemaVersion": 1,
        "status": "ok",
        "outputMode": output_mode,
        "input": str(path.resolve()),
        "sha256": sha256_file(path),
        "bytes": path.stat().st_size,
        "parts": parts,
        "sections": sections,
        "styles": styles,
        "settings": settings,
        "structure": structure,
        "findings": findings,
    }


def parse_section_spec(spec: str | None, total: int, excluded: set[int]) -> set[int]:
    if not spec or spec.strip().lower() == "all":
        return {i for i in range(1, total + 1) if i not in excluded}
    selected: set[int] = set()
    for token in spec.split(","):
        token = token.strip()
        if not token:
            continue
        if "-" in token:
            start_s, end_s = token.split("-", 1)
            start_i, end_i = int(start_s), int(end_s)
            if start_i < 1 or end_i > total or start_i > end_i:
                raise DocxToolError(f"Invalid section range {token!r} for {total} section(s).", 2)
            selected.update(range(start_i, end_i + 1))
        else:
            idx = int(token)
            if idx < 1 or idx > total:
                raise DocxToolError(f"Invalid section index {idx} for {total} section(s).", 2)
            selected.add(idx)
    return selected - excluded


def ensure_child(parent: ET.Element, tag_name: str, insert_first: bool = False) -> ET.Element:
    child = parent.find(w_tag(tag_name))
    if child is None:
        child = ET.Element(w_tag(tag_name))
        if insert_first:
            parent.insert(0, child)
        else:
            parent.append(child)
    return child


def apply_section_preset(sect_pr: ET.Element, preset_name: str, orientation: str) -> None:
    pg_sz = ensure_child(sect_pr, "pgSz", insert_first=True)
    if orientation == "landscape" and preset_name == "content-a4":
        pg_sz.set(w_tag("w"), str(A4_HEIGHT_TWIPS))
        pg_sz.set(w_tag("h"), str(A4_WIDTH_TWIPS))
        pg_sz.set(w_tag("orient"), "landscape")
    else:
        pg_sz.set(w_tag("w"), str(A4_WIDTH_TWIPS))
        pg_sz.set(w_tag("h"), str(A4_HEIGHT_TWIPS))
        if w_tag("orient") in pg_sz.attrib:
            del pg_sz.attrib[w_tag("orient")]

    pg_mar = ensure_child(sect_pr, "pgMar")
    spec = PRESET_SPECS[preset_name]
    for key, val in spec.items():
        pg_mar.set(w_tag(key), str(val))


def apply_style_spec(style_el: ET.Element, key: str) -> None:
    spec = STYLE_SPECS[key]
    r_pr = ensure_child(style_el, "rPr")
    r_fonts = ensure_child(r_pr, "rFonts", insert_first=True)
    r_fonts.set(w_tag("eastAsia"), spec["eastAsia"])
    r_fonts.set(w_tag("ascii"), spec["ascii"])
    r_fonts.set(w_tag("hAnsi"), spec["hAnsi"])

    sz = ensure_child(r_pr, "sz")
    sz.set(w_tag("val"), str(spec["sz"]))
    sz_cs = ensure_child(r_pr, "szCs")
    sz_cs.set(w_tag("val"), str(spec["sz"]))

    p_pr = ensure_child(style_el, "pPr")
    if "jc" in spec:
        jc = ensure_child(p_pr, "jc")
        jc.set(w_tag("val"), spec["jc"])

    spacing = ensure_child(p_pr, "spacing")
    if "before" in spec:
        spacing.set(w_tag("before"), str(spec["before"]))
    if "after" in spec:
        spacing.set(w_tag("after"), str(spec["after"]))
    if "line" in spec:
        spacing.set(w_tag("line"), str(spec["line"]))
        spacing.set(w_tag("lineRule"), spec["lineRule"])

    if "firstLineChars" in spec:
        ind = ensure_child(p_pr, "ind")
        if spec["firstLineChars"] > 0:
            ind.set(w_tag("firstLineChars"), str(spec["firstLineChars"]))
            if w_tag("firstLine") in ind.attrib:
                del ind.attrib[w_tag("firstLine")]
        else:
            ind.set(w_tag("firstLineChars"), "0")
            ind.set(w_tag("firstLine"), "0")


def repair_docx(args: argparse.Namespace) -> dict:
    input_path = Path(args.input)
    output_path = Path(args.output)
    if input_path.resolve() == output_path.resolve():
        raise DocxToolError("Refusing to overwrite input .docx in place; specify a separate --output path.", 2)
    if output_path.exists() and not args.overwrite:
        raise DocxToolError(f"Output file already exists: {output_path} (pass --overwrite to replace).", 2)

    changes: list[str] = []
    warnings: list[str] = []
    updated_parts: dict[str, bytes] = {}

    with validate_zip_archive(input_path) as zf:
        raw_parts = {info.filename: zf.read(info.filename) for info in zf.infolist()}

    input_sha = sha256_file(input_path)

    # 1. Fix page/section layout in word/document.xml
    if args.fix_page_layout:
        doc_bytes = raw_parts["word/document.xml"]
        register_xml_namespaces(doc_bytes)
        doc_root = ET.fromstring(doc_bytes)
        section_pairs = collect_sections(doc_root)
        total_sections = len(section_pairs)
        excluded: set[int] = set()

        if args.cover_cn_section is not None:
            if args.cover_cn_section < 1 or args.cover_cn_section > total_sections:
                raise DocxToolError(f"--cover-cn-section {args.cover_cn_section} out of range (1..{total_sections}).", 2)
            excluded.add(args.cover_cn_section)
        if args.cover_en_section is not None:
            if args.cover_en_section < 1 or args.cover_en_section > total_sections:
                raise DocxToolError(f"--cover-en-section {args.cover_en_section} out of range (1..{total_sections}).", 2)
            excluded.add(args.cover_en_section)

        content_sections = parse_section_spec(args.content_sections, total_sections, excluded)
        for sect_pr, sec_info in section_pairs:
            idx = sec_info["index"]
            if idx == args.cover_cn_section:
                apply_section_preset(sect_pr, "cover-chinese", "portrait")
                changes.append(f"section {idx}: applied cover-chinese A4 margins (6.0/6.0/4.0/4.0cm)")
            elif idx == args.cover_en_section:
                apply_section_preset(sect_pr, "cover-english", "portrait")
                changes.append(f"section {idx}: applied cover-english A4 margins (5.5/5.0/3.6/3.6cm)")
            elif idx in content_sections:
                apply_section_preset(sect_pr, "content-a4", sec_info["orientation"])
                changes.append(
                    f"section {idx}: applied content-a4 ({sec_info['orientation']}) 3.0cm margins & 2.2cm header/footer"
                )
        updated_parts["word/document.xml"] = ET.tostring(doc_root, encoding="utf-8", xml_declaration=True)

    # 2. Fix core styles in word/styles.xml
    if args.fix_styles:
        if "word/styles.xml" not in raw_parts:
            warnings.append("word/styles.xml is missing; skipped style repair.")
        else:
            styles_bytes = raw_parts["word/styles.xml"]
            register_xml_namespaces(styles_bytes)
            styles_root = ET.fromstring(styles_bytes)
            patched_keys: set[str] = set()
            for style_el in styles_root.findall(w_tag("style")):
                style_id = w_attr(style_el, "styleId")
                name_el = style_el.find(w_tag("name"))
                style_name = w_attr(name_el, "val")
                key = match_core_style_key(style_id, style_name)
                if key and key not in patched_keys:
                    apply_style_spec(style_el, key)
                    patched_keys.add(key)
                    changes.append(f"styles.xml:{key}: updated fonts, size, alignment, and spacing")
            updated_parts["word/styles.xml"] = ET.tostring(styles_root, encoding="utf-8", xml_declaration=True)

    # 3. Enable updateFields in word/settings.xml
    if args.enable_update_fields:
        if "word/settings.xml" not in raw_parts:
            warnings.append("word/settings.xml is missing; skipped updateFields repair.")
        else:
            settings_bytes = raw_parts["word/settings.xml"]
            register_xml_namespaces(settings_bytes)
            settings_root = ET.fromstring(settings_bytes)
            uf = ensure_child(settings_root, "updateFields")
            uf.set(w_tag("val"), "true")
            changes.append("settings.xml: set w:updateFields w:val='true'")
            updated_parts["word/settings.xml"] = ET.tostring(settings_root, encoding="utf-8", xml_declaration=True)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as out_zf:
        for name, data in raw_parts.items():
            out_zf.writestr(name, updated_parts.get(name, data))

    after_report = inspect_docx(output_path)
    return {
        "schemaVersion": 1,
        "status": "ok",
        "input": str(input_path.resolve()),
        "inputSha256": input_sha,
        "output": str(output_path.resolve()),
        "outputSha256": after_report["sha256"],
        "changes": changes,
        "warnings": warnings,
        "afterFindings": after_report["findings"],
        "manualReviewReminders": [
            "Open the repaired .docx in Word or convert with scripts/docx-to-pdf.mjs to verify refreshed TOC/field page numbers.",
            "Verify Chinese cover spacing, 2026-05 authorization wording, real signature scans, and three-line tables visually.",
        ],
    }


def format_inspect_human(report: dict) -> str:
    lines = [
        f"DOCX Inspect: {report['input']}",
        f"SHA-256: {report['sha256']} ({report['bytes']} bytes)",
        f"Sections: {len(report['sections'])} | Tables: {report['structure']['tableCount']} | Drawings: {report['structure']['drawingCount']} | Math: {report['structure']['mathCount']}",
        f"Settings: updateFields={report['settings']['updateFields']}, evenAndOddHeaders={report['settings']['evenAndOddHeaders']}",
        f"Findings ({len(report['findings'])}):",
    ]
    for item in report["findings"]:
        lines.append(f"  - [{item['severity']}] {item['ruleId']} ({item['location']}): {item['message']}")
    return "\n".join(lines)


def format_repair_human(report: dict) -> str:
    lines = [
        f"DOCX Repaired: {report['output']}",
        f"Input SHA-256:  {report['inputSha256']}",
        f"Output SHA-256: {report['outputSha256']}",
        f"Changes ({len(report['changes'])}):",
        *[f"  - {c}" for c in report["changes"]],
        f"Remaining findings ({len(report['afterFindings'])}):",
        *[f"  - [{f['severity']}] {f['ruleId']} ({f['location']}): {f['message']}" for f in report["afterFindings"]],
    ]
    if report["warnings"]:
        lines.append("Warnings:")
        lines.extend(f"  - {w}" for w in report["warnings"])
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Inspect and safely repair Tsinghua thesis .docx files.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_inspect = subparsers.add_parser("inspect", help="Read-only OOXML inspection")
    p_inspect.add_argument("--input", required=True, help="Input .docx path")
    p_inspect.add_argument("--output-mode", choices=["electronic", "print"], default="electronic")
    p_inspect.add_argument("--json", action="store_true", help="Emit JSON output")

    p_repair = subparsers.add_parser("repair", help="Repair page layout, core styles, and updateFields into a copy")
    p_repair.add_argument("--input", required=True, help="Input .docx path (left untouched)")
    p_repair.add_argument("--output", required=True, help="Output .docx copy path")
    p_repair.add_argument("--cover-cn-section", type=int, default=None, help="1-based section index for Chinese cover")
    p_repair.add_argument("--cover-en-section", type=int, default=None, help="1-based section index for English cover")
    p_repair.add_argument("--content-sections", default=None, help="1-based content section spec (e.g. '3-5' or 'all')")
    p_repair.add_argument("--no-fix-page-layout", action="store_false", dest="fix_page_layout", default=True)
    p_repair.add_argument("--no-fix-styles", action="store_false", dest="fix_styles", default=True)
    p_repair.add_argument("--no-enable-update-fields", action="store_false", dest="enable_update_fields", default=True)
    p_repair.add_argument("--overwrite", action="store_true", help="Allow overwriting an existing output copy")
    p_repair.add_argument("--json", action="store_true", help="Emit JSON output")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.command == "inspect":
            report = inspect_docx(Path(args.input), output_mode=args.output_mode)
            print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else format_inspect_human(report))
            return 0
        if args.command == "repair":
            report = repair_docx(args)
            print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else format_repair_human(report))
            return 0
    except DocxToolError as exc:
        if getattr(args, "json", False):
            print(json.dumps({"schemaVersion": 1, "status": "error", "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return exc.code
    return 2


if __name__ == "__main__":
    sys.exit(main())
