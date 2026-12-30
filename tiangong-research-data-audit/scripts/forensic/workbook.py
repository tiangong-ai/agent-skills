"""Bounded, read-only OOXML evidence. No formula evaluation, package extraction or URI resolution."""

from __future__ import annotations

import math
import posixpath
import re
from collections import defaultdict
from functools import lru_cache
from xml.etree import ElementTree as ET
from xml.parsers import expat
from zipfile import ZipFile

import numpy as np

ADDRESS = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})$")
LIMIT = 1024**2


@lru_cache(16384)
def letters(i):
    text = ""
    while i:
        i, c = divmod(i - 1, 26)
        text = chr(65 + c) + text
    return text


@lru_cache(16384)
def col(s):
    n = 0
    for c in s:
        n = n * 26 + ord(c) - 64
    return n


def markup(z, name):
    raw = z.read(name)
    # Only accept UTF-8 compatible XML. Reject DTDs before parsing, including UTF-16/32.
    if b"\0" in raw or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ValueError("unsupported XML encoding or declaration")
    return raw


def xml(z, name):
    if z.getinfo(name).file_size > 8 * LIMIT:
        raise ValueError("oversized workbook metadata")
    return ET.fromstring(markup(z, name))


def dates(z):
    if "xl/styles.xml" not in z.namelist():
        return set()
    root = xml(z, "xl/styles.xml")
    ids = set(range(14, 23)) | set(range(27, 37)) | set(range(45, 48)) | set(range(50, 59))
    for el in root.findall("{*}numFmts/{*}numFmt"):
        pattern = re.sub(r'"[^"]*"|\\.|\[[^]]+\]', "", el.get("formatCode", "").lower())
        if re.search(r"[ymdhs]", pattern):
            ids.add(int(el.get("numFmtId", "-1")))
    return {
        i
        for i, xf in enumerate(root.findall("{*}cellXfs/{*}xf"))
        if int(xf.get("numFmtId", "0")) in ids
    }


def strings(z):
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    data = []
    # Streaming callbacks retain only short, inert labels, including rich-text runs.
    parser = expat.ParserCreate()
    label = []

    def start(k, attrs):
        if k.split(":")[-1] == "si":
            label.clear()

    def end(k):
        if k.split(":")[-1] == "si":
            if len(data) >= 600000:
                raise ValueError("shared string limit")
            data.append("".join(label).strip()[:110])

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = lambda s: label.append(s[:110]) if len(label) < 16 else None
    parser.Parse(markup(z, "xl/sharedStrings.xml"), True)
    return data


def vectors(by_line, orientation, labels):
    for line, points in by_line.items():
        if len(points) < 3:
            continue
        start = 0
        for stop in range(1, len(points) + 1):
            if stop < len(points) and points[stop][0] == points[stop - 1][0] + 1:
                continue
            if stop - start >= 3:
                first = points[start][0]
                row, c = (line, first) if orientation == "row" else (first, line)
                context = []
                for dy, dx in [(0, 1), (0, 2), (1, 0), (2, 0), (3, 0), (4, 0)]:
                    value = labels.get((row - dy, c - dx))
                    if value and value not in context:
                        context.append(value)
                yield dict(
                    line=line,
                    first=first,
                    orientation=orientation,
                    labels=context,
                    data=np.fromiter(
                        (p[1] for p in points[start:stop]),
                        dtype="<f8",
                        count=stop - start,
                    ),
                )
            start = stop


def audit_timestamps(date_cols, labels):
    """Detect backward jumps, repeated contiguous timestamp blocks and extreme gaps."""
    anomalies = []
    truncated = 0

    def record(entry):
        nonlocal truncated
        if len(anomalies) < 16:
            anomalies.append(entry)
        else:
            truncated += 1

    audited_cols = 0
    for c, points in sorted(date_cols.items()):
        if len(points) < 6:
            continue
        adj = [
            (points[i - 1], points[i], points[i][1] - points[i - 1][1])
            for i in range(1, len(points))
            if 1 <= points[i][0] - points[i - 1][0] <= 5
        ]
        if len(adj) < 5:
            continue
        nonzero = [d for _, _, d in adj if abs(d) > 1e-9]
        if len(nonzero) < 4:
            continue
        pos = [d for d in nonzero if d > 0]
        if len(pos) / len(nonzero) < 0.75:
            continue
        audited_cols += 1
        header = next((labels.get((r, c)) for r in range(1, min(6, points[0][0] + 1)) if labels.get((r, c))), "")
        col_ref = letters(c)
        for (r0, v0), (r1, v1), d in adj:
            if d < -1e-6:
                record(
                    dict(
                        kind="backward_jump",
                        column=col_ref,
                        label=header,
                        cells=[f"{col_ref}{r0}", f"{col_ref}{r1}"],
                        values=[round(v0, 9), round(v1, 9)],
                        delta_hours=round(d * 24.0, 4),
                    )
                )
        # Detect repeated strictly consecutive row timestamp blocks (>=5 identical consecutive stamps).
        # Round to 9 decimal days (~0.086 ms) so sub-second 10 ms logs remain distinct.
        vals = [round(v, 9) for _, v in points]
        seen = {}
        for i in range(len(vals) - 4):
            # Require strictly consecutive row indices (r, r+1, r+2, r+3, r+4).
            if any(points[i + k][0] != points[i][0] + k for k in range(1, 5)):
                continue
            win = tuple(vals[i : i + 5])
            if len(set(win)) < 4:
                continue
            if win in seen:
                prev_i = seen[win]
                if i - prev_i >= 5:
                    record(
                        dict(
                            kind="duplicate_block",
                            column=col_ref,
                            label=header,
                            cells_a=f"{col_ref}{points[prev_i][0]}:{col_ref}{points[prev_i + 4][0]}",
                            cells_b=f"{col_ref}{points[i][0]}:{col_ref}{points[i + 4][0]}",
                        )
                    )
                    break
            else:
                seen[win] = i
        med = float(np.median(pos))
        q25, q75 = np.percentile(pos, [25, 75])
        if med > 1e-6 and (q75 - q25) <= 0.5 * med:
            for (r0, v0), (r1, v1), d in adj:
                if d > max(20.0 * med, 1.0):
                    record(
                        dict(
                            kind="large_gap",
                            column=col_ref,
                            label=header,
                            cells=[f"{col_ref}{r0}", f"{col_ref}{r1}"],
                            delta_days=round(d, 4),
                            median_step_days=round(med, 6),
                        )
                    )
    return anomalies, truncated, audited_cols


def sheet(raw, name, hidden, shared, date_styles, budget, warnings, capture=None):
    columns = defaultdict(list)
    rows = defaultdict(list)
    date_cols = defaultdict(list)
    date_count = 0
    date_truncated = 0
    labels = {}
    forms = []
    ratios = defaultdict(list)
    context = dict(
        kind="worksheet",
        label=name,
        sheet=name,
        hidden=hidden,
        formulas=0,
        literals=0,
        merged=0,
        hidden_ranges=0,
        excluded=0,
        formula_examples=forms,
    )
    field = None
    ref = None
    last = (0, 0)
    fmt = 0
    depth = 0
    content = []
    formula = None

    def start(tag, attr):
        nonlocal field, ref, last, fmt, formula, depth
        depth += 1
        if depth > 96:
            raise ValueError("XML nesting limit")
        k = tag.rsplit(":", 1)[-1]
        if k == "c":
            budget[0] -= 1
            if budget[0] < 0:
                raise ValueError("workbook cell limit")
            addr = attr.get("r", "")
            match = ADDRESS.fullmatch(addr)
            letter, i = match.groups() if match else ("", 0)
            r, c = int(i), col(letter)
            if ref or not c or c > 16384 or r > 1048576 or (r, c) <= last:
                raise ValueError("invalid, duplicate or unordered cell")
            last = (r, c)
            ref = addr
            field = attr.get("t", "n")
            fmt = int(attr.get("s", 0))
            formula = None
            content.clear()
        elif k == "f" and ref:
            formula = []
        elif k == "mergeCell":
            context["merged"] += 1
        elif k in ("col", "row") and attr.get("hidden") in ("1", "true"):
            context["hidden_ranges"] += 1
        stack.append(k)

    stack = []

    def text(s):
        if not ref:
            return
        dest = formula if stack[-1] == "f" else content if stack[-1] in ("t", "v") else None
        if dest is not None:
            if len(dest) > 256 or len(s) > 65536:
                raise ValueError("cell text limit")
            dest.append(s)

    def end(tag):
        nonlocal ref, depth, date_count, date_truncated
        depth -= 1
        if stack.pop() != "c":
            return
        r, c = last
        addr, ref = ref, None
        v = "".join(content).strip()
        if formula is not None:
            context["formulas"] += 1
            # Compare relative row references only. Do not execute formulas or trust cached results.
            expression = "".join(formula)
            if capture is not None:
                capture(name, addr, "formula", expression)
            parts = re.fullmatch(r"([A-Z]{1,3})([0-9]{1,7})/([A-Z]{1,3})([0-9]{1,7})", expression)
            if parts and context["formulas"] <= 20000:
                x, p, y, q = parts.groups()
                ratios[c, x, y].append((r, int(p) - r, int(q) - r, addr, expression))
            if len(forms) < 12:
                forms.append([addr, "".join(formula)[:150]])
            return
        if not v:
            return
        if field in ("s", "inlineStr", "str"):
            if field == "s":
                idx = int(v)
                if not 0 <= idx < len(shared):
                    raise ValueError("unknown shared string")
                v = shared[idx]
            if capture is not None:
                capture(name, addr, "label", v)
            if len(labels) < 40000:
                labels[r, c] = v[:110]
            return
        if field != "n" or fmt in date_styles:
            if field == "n" and fmt in date_styles:
                if date_count < 50000:
                    try:
                        dt = float(v)
                        if math.isfinite(dt) and 0.0 <= dt <= 2958465.0:
                            date_cols[c].append((r, dt))
                            date_count += 1
                    except ValueError:
                        pass
                else:
                    date_truncated += 1
            context["excluded"] += 1
            return
        x = float(v)
        if not math.isfinite(x) or abs(x) > 1e12:
            context["excluded"] += 1
            return
        if capture is not None:
            capture(name, addr, "number", v)
        context["literals"] += 1
        columns[c].append((r, x))
        if r <= 1000:
            rows[r].append((c, x))

    parser = expat.ParserCreate()
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text
    parser.Parse(raw, True)
    # Long matrices: keep vertical runs, do not treat every gene as an independent experiment.
    many = last[0] > 1000
    vec = []
    for lines, orientation in [(columns, "column"), (rows, "row")]:
        if many and orientation == "row":
            continue
        for v in vectors(lines, orientation, labels):
            if len(vec) >= 5000 or budget[1] <= 0:
                warnings.append(f"{name}: vector limit")
                break
            budget[1] -= 1
            vec.append(v)
    if many:
        warnings.append(f"{name}: large matrix, column runs only")
    for k in ["formulas", "excluded", "hidden_ranges"]:
        if context[k]:
            warnings.append(
                f"{name}: {context[k]} {k} (formulas, dates and non-measurements excluded; hidden literals retained)"
            )
    if hidden:
        warnings.append(f"{name}: hidden worksheet retained")
    if not vec:
        warnings.append(f"{name}: no continuous numerical triples")
    shifts = []
    for group in ratios.values():
        for a, b in zip(group, group[1:]):
            if b[0] == a[0] + 1 and a[1:3] != b[1:3] and len(shifts) < 16:
                shifts.append(dict(before=a[3:], after=b[3:]))
    nonlocal_ts, ts_truncated, ts_cols = audit_timestamps(date_cols, labels)
    context["timestamp_anomalies"] = nonlocal_ts
    context["date_columns_audited"] = ts_cols
    if date_truncated:
        context["date_cells_truncated"] = date_truncated
        warnings.append(f"{name}: {date_truncated} date cells beyond 50,000 timestamp audit cap")
    if ts_truncated:
        context["timestamp_anomalies_truncated"] = ts_truncated
    hard_ts = sum(t["kind"] in ("backward_jump", "duplicate_block") for t in nonlocal_ts)
    if hard_ts:
        warnings.append(f"{name}: {hard_ts} timestamp anomaly(ies) in date-formatted cells")
    context["formula_transitions"] = shifts
    context.update(vectors=len(vec), _vectors=vec)
    return context


def read(path, requested, warnings, *, capture=None):
    with ZipFile(path) as z:
        entries = z.infolist()
        names = [x.filename for x in entries]
        if (
            len(entries) > 4096
            or len(set(names)) != len(names)
            or sum(i.file_size for i in entries) > 192 * LIMIT
            or any(
                i.file_size > 96 * LIMIT
                or i.flag_bits & 1
                or i.filename.startswith(("/", "\\"))
                or ".." in i.filename.replace("\\", "/").split("/")
                for i in entries
            )
        ):
            raise ValueError("invalid or oversized workbook package")
        if any(x.lower().endswith("vbaproject.bin") for x in names):
            raise ValueError("macro-enabled workbook is not supported")
        rels = {}
        for e in xml(z, "xl/_rels/workbook.xml.rels"):
            key = e.get("Id")
            if not key or key in rels:
                raise ValueError("duplicate relationship")
            t = e.get("Target", "")
            if e.get("TargetMode", "Internal") != "Internal" or ":" in t or "\\" in t:
                rels[key] = None
            else:
                rels[key] = posixpath.normpath(posixpath.join("xl", t)).lstrip("/")
        tabs = xml(z, "xl/workbook.xml").findall("{*}sheets/{*}sheet")
        if not 1 <= len(tabs) <= 256:
            raise ValueError("workbook sheet count limit")
        shared = strings(z)
        styles = dates(z)
        used = set()
        budget = [1600000, 18000]
        result = []
        for tab in tabs:
            title = tab.attrib["name"]
            if requested is not None and requested != title:
                continue
            link = next((v for k, v in tab.attrib.items() if k.endswith("}id")), None)
            part = rels.get(link)
            if not part or not part.startswith("xl/worksheets/") or part in used or title in used:
                raise ValueError("external, missing or ambiguous sheet reference")
            used.update([part, title])
            try:
                result.append(
                    sheet(
                        markup(z, part),
                        title,
                        tab.get("state", "visible") != "visible",
                        shared,
                        styles,
                        budget,
                        warnings,
                        capture,
                    )
                )
            except (ValueError, expat.ExpatError, KeyError) as exc:
                warnings.append(f"{title}: worksheet skipped: {exc}")
        if not result:
            raise ValueError("; ".join(warnings[:3]) or "sheet not found")
        return result
