"""Bounded, read-only input for the offline screens. No implicit type inference."""
import csv
import hashlib
import io
import json
import re
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

LIMIT = 16 * 1024 * 1024
MAX_CELLS = 250_000
MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def invalid_constant(_):
    raise ValueError("non-finite JSON number")


def json_table(text):
    data = json.loads(text, object_pairs_hook=unique_object, parse_float=str,
                      parse_int=str, parse_constant=invalid_constant)
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        raise ValueError("expected a nonempty array of flat objects")
    header = list(data[0])
    yield header
    for index, obj in enumerate(data, 1):
        if not isinstance(obj, dict) or obj.keys() != data[0].keys():
            raise ValueError(f"object {index}: inconsistent keys")
        if any(v is not None and not isinstance(v, str) for v in obj.values()):
            raise ValueError(f"object {index}: only numbers, strings and null are supported")
        yield [obj[k] or "" for k in header]


def xml(book, name):
    raw = book.read(name)
    # Accept UTF-8 XML only. Reject DTDs before handing bytes to the parser.
    text = raw.decode("utf-8-sig")
    if "\0" in text or "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("unsupported workbook XML")
    return ET.fromstring(text)


def string_value(node):
    if node is None:
        raise ValueError("missing inline string")
    return "".join(el.text or "" for el in node.iter(MAIN + "t"))


def workbook_table(data, sheet):
    """One explicit worksheet, rectangular values starting at A1, stored text/numbers."""
    with ZipFile(io.BytesIO(data)) as book:
        names = book.namelist()
        if len(names) > 1024 or len(set(names)) != len(names):
            raise ValueError("too many or duplicate workbook parts")
        if sum(item.file_size for item in book.infolist()) > 2 * LIMIT:
            raise ValueError("workbook exceeds uncompressed limit")
        for name in names:
            if (name.startswith("/") or "\\" in name or ".." in name.split("/")
                    or name.lower().endswith(".bin") or "macrosheets/" in name.lower()
                    or name.lower().startswith("xl/externallinks/")):
                raise ValueError("unsupported workbook part")
        if "[Content_Types].xml" in names:
            types = xml(book, "[Content_Types].xml")
            if any("macro" in item.get("ContentType", "").lower() for item in types):
                raise ValueError("macro-enabled workbook")
        matches = [s for s in xml(book, "xl/workbook.xml").iter(MAIN + "sheet")
                   if s.get("name") == sheet]
        if len(matches) != 1 or matches[0].get("state", "visible") != "visible":
            raise ValueError("expected one visible worksheet matching --sheet")
        links = [link for link in xml(book, "xl/_rels/workbook.xml.rels")
                 if link.get("Id") == matches[0].attrib[REL]]
        if len(links) != 1 or links[0].get("TargetMode", "Internal") != "Internal":
            raise ValueError("invalid worksheet reference")
        part = links[0].attrib["Target"].removeprefix("/xl/")
        if not re.fullmatch(r"worksheets/[^/]+\.xml", part):
            raise ValueError("unsupported worksheet path")
        root = xml(book, "xl/" + part)
        excluded = {MAIN + k for k in ("f", "mergeCells", "autoFilter")}
        for node in root.iter():
            if (node.tag in excluded
                    or node.get("hidden", "0") not in ("0", "false")
                    or node.get("zeroHeight", "0") not in ("0", "false")):
                raise ValueError("export a verified values-only table without filters, merged or hidden cells")
        strings = []
        if "xl/sharedStrings.xml" in names:
            strings = [string_value(s) for s in xml(book, "xl/sharedStrings.xml").findall(MAIN + "si")]
        width = size = 0
        for line, row in enumerate(root.findall(f"{MAIN}sheetData/{MAIN}row"), 1):
            if row.get("r") != str(line):
                raise ValueError("expected contiguous rows from row 1")
            values = []
            for c in row.findall(MAIN + "c"):
                coord = re.fullmatch(r"([A-Z]{1,3})([1-9]\d*)", c.get("r", ""))
                if not coord or coord[2] != str(line):
                    raise ValueError("invalid cell address")
                col = 0
                for letter in coord[1]:
                    col = col * 26 + ord(letter) - 64
                if col <= len(values) or col > (width or 1024):
                    raise ValueError("duplicate, unordered or out-of-range cell")
                kind = c.get("t", "n")
                value = c.findtext(MAIN + "v", "")
                if kind == "s":
                    if not value.isdigit() or int(value) >= len(strings):
                        raise ValueError("invalid shared string")
                    value = strings[int(value)]
                elif kind == "inlineStr":
                    value = string_value(c.find(MAIN + "is"))
                elif kind != "n" or c.get("s", "0") != "0":
                    raise ValueError("only unstyled numbers and plain text supported")
                size += len(value)
                if size > LIMIT:
                    raise ValueError("worksheet text too large")
                values.extend([""] * (col - len(values) - 1))
                values.append(value)
            if line == 1:
                width = len(values)
            yield values + [""] * (width - len(values))


def read_table(path, sheet):
    source = Path(path)
    if not source.is_file() or source.stat().st_size > LIMIT:
        raise ValueError("expected a regular file up to 16 MiB")
    raw = source.read_bytes()
    suffix = source.suffix.lower()
    if suffix == ".xlsx":
        if not sheet:
            raise ValueError("specify --sheet for .xlsx")
        table = workbook_table(raw, sheet)
    else:
        if sheet:
            raise ValueError("--sheet is only for .xlsx")
        text = raw.decode("utf-8-sig")
        if suffix == ".csv":
            table = csv.reader(io.StringIO(text, newline=""), strict=True)
        elif suffix == ".json":
            table = json_table(text)
        else:
            raise ValueError("expected .csv, .json or .xlsx")
    header = next(table, [])
    if not header or len(header) > 1024 or len(set(header)) != len(header) or any(
            not h.strip() or h != h.strip() for h in header):
        raise ValueError("expected nonempty, unique headers without surrounding whitespace")
    rows = []
    for line, values in enumerate(table, 2):
        if len(values) != len(header) or line * len(header) > MAX_CELLS:
            raise ValueError(f"record {line}: invalid width or table exceeds limit")
        rows.append(dict(zip(header, values)))
    if not rows:
        raise ValueError("no data rows")
    return rows, hashlib.sha256(raw).hexdigest()
