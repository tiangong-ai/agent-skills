"""Portable publisher-style test workbooks. No spreadsheet application required."""

import html
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ENTRY = Path(__file__).resolve().parents[1] / "forensics.py"


def book(path, sheets, prefix="", external=False):
    links, names = [], []
    with zipfile.ZipFile(path, "w") as z:
        for j, (name, rows) in enumerate(sheets.items(), 1):
            names.append(f'<sheet name="{html.escape(name)}" r:id="s{j}"/>')
            mode = ' TargetMode="External"' if external else ""
            links.append(f'<Relationship Id="s{j}" Target="worksheets/s{j}.xml"{mode}/>')
            data = []
            for i, row in enumerate(rows, 1):
                cells = []
                for c, v in enumerate(row):
                    ref = chr(65 + c) + str(i)
                    if v is None:
                        continue
                    if isinstance(v, str):
                        if v.startswith("="):
                            cell = f'<c r="{ref}"><f>{html.escape(v[1:])}</f><v>42</v></c>'
                        else:
                            cell = (
                                f'<c r="{ref}" t="inlineStr"><is><t>{html.escape(v)}</t></is></c>'
                            )
                    else:
                        cell = f'<c r="{ref}"><v>{v}</v></c>'
                    cells.append(cell)
                data.append(f'<row r="{i}">{"".join(cells)}</row>')
            z.writestr(
                f"xl/worksheets/s{j}.xml",
                prefix
                + "<worksheet><sheetData>"
                + "".join(data)
                + '</sheetData><mergeCells><mergeCell ref="A1:B1"/></mergeCells></worksheet>',
            )
        z.writestr(
            "xl/workbook.xml",
            '<workbook xmlns:r="urn:test"><sheets>' + "".join(names) + "</sheets></workbook>",
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            "<Relationships>" + "".join(links) + "</Relationships>",
        )


class Workbook(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "papers"
        self.root.mkdir()
        self.i = 0

    def scan(self, *args):
        self.i += 1
        out = self.root.parent / str(self.i)
        p = subprocess.run(
            [sys.executable, str(ENTRY), str(self.root), "--out", str(out), *args],
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertNotIn("<script>bad()", (out / "report.html").read_text())
        return json.loads((out / "report.json").read_text())

    def test_short_and_long(self):
        a = [1.63, 3.45, 2.38, 1.07, 2.79]
        b = [x + i for x, i in zip(a, [2, -1, 8, 1, 3])]
        c = [4.3, 1.23, 3.1, 5.32, 1.2, 3.6, 2.8, 7.9]
        book(
            self.root / "book.xlsx",
            {
                "<script>bad()": [
                    ["measurements"],
                    ["A", *a],
                    ["B", *b],
                    ["computed", "=B2+1"],
                ],
                "second": [["Group X", "Group Y"], *[[x, x + 0.3] for x in c]],
                "third": [["D", *a[:-1], 3.32]],
            },
        )
        d = self.scan()
        self.assertEqual(d["stats"]["worksheets"], 3)
        self.assertEqual(d["stats"]["formula_cells"], 1)
        kinds = {m["pattern"] for m in d["matches"]}
        self.assertTrue({"decimal-tail", "shift", "near-copy"} <= kinds, kinds)
        m = next(m for m in d["matches"] if m["pattern"] == "shift")
        self.assertEqual(m["cells_a"], "A2:A9")
        self.assertEqual(m["cells_b"], "B2:B9")
        self.assertIn("Group X", str(m["labels_a"]))
        self.assertFalse(self.scan("--scope", "cross")["matches"])

    def test_derived_and_hostile(self):
        book(
            self.root / "negative.xlsx",
            {
                "axes": [
                    ["id", "time", "fit"],
                    *[[i, 2 * i, "=B2*2"] for i in range(30)],
                ]
            },
        )
        book(
            self.root / "hostile.xlsx",
            {"a": [[1]]},
            '<!DOCTYPE worksheet [<!ENTITY t "unused">]>',
        )
        book(self.root / "external.xlsx", {"a": [[1]]}, external=True)
        d = self.scan()
        self.assertFalse(d["matches"])
        self.assertEqual(d["stats"]["failed"], 2)

    def test_cross_and_cache(self):
        a = [11.392, 15.138, 2.31, 4.523, 15.71, 2.34, 6.29, 9.141]
        for i in [1, 2]:
            book(
                self.root / f"{i}.xlsx",
                {"measurements": [[f"sample {i}", *[x * i + 7 for x in a]]]},
            )
        flags = ["--scope", "cross", "--cache", str(self.root.parent / "cache")]
        d = self.scan(*flags)
        self.assertTrue(
            any(m["pattern"] == "affine" and m["relation"] == "cross-paper" for m in d["matches"])
        )
        self.assertEqual(d["matches"], self.scan(*flags)["matches"])
        self.assertFalse(self.scan("--scope", "within")["matches"])

    def test_formula_transition_and_gaps(self):
        book(
            self.root / "x.xlsx",
            {
                "source": [
                    ["sample", "raw", "derived"],
                    [1, 1.88, "=B2/A2"],
                    [2, 2.01, "=B3/A3"],
                    [3, 1.31, "=B4/A3"],
                    [4, None, "=B5/A4"],
                    [5, 1.88],
                    [6, 2.01],
                ]
            },
        )
        d = self.scan()
        self.assertEqual(d["stats"]["formula_cells"], 4)
        self.assertEqual(
            d["items"][0]["formula_transitions"],
            [{"before": ["C3", "B3/A3"], "after": ["C4", "B4/A3"]}],
        )
        self.assertFalse(d["matches"])

    def test_precision_and_design(self):
        u = [1.045768, 1.513421, 1.315911, 1.745616, 1.368051, 1.432776]
        book(
            self.root / "x.xlsx",
            {
                "table": [
                    ["A", *u],
                    ["B", *[x + 0.1 * k for k, x in enumerate(u)]],
                    ["raw", *[x * 2 for x in u]],
                    ["normalized", *[x / 10 for x in u]],
                    ["level", 2.553427, 2.553427, 2.553427],
                ]
            },
        )
        r = self.scan()
        self.assertIn(
            "decimal-suffix",
            {m["pattern"] for m in r["matches"] if m["review"] == "candidate"},
        )
        self.assertIn("constant-replicates", {m["pattern"] for m in r["matches"]})
        self.assertTrue(
            all(
                m["review"] == "context"
                for m in r["matches"]
                if "normalized" in m["labels_a"] + m["labels_b"]
            )
        )
        self.assertIn("decimal-suffix", (self.root.parent / "1" / "review.csv").read_text())

    def test_design_grid_context(self):
        for name in ["a", "b"]:
            (self.root / (name + ".csv")).write_text(
                "minutes,dose\n" + "".join(f"{i},{i * 3 + 40}\n" for i in range(12))
            )
        (self.root / "papers.json").write_text(
            json.dumps(dict(files=[dict(path=k + ".csv", kind="table") for k in ("a", "b")]))
        )
        r = self.scan()
        self.assertTrue(r["matches"])
        self.assertTrue(all(m["review"] == "context" for m in r["matches"]))

    def test_negative_batch(self):
        import random

        rng = random.Random(47)
        book(
            self.root / "controls.xlsx",
            {
                "r" + str(i): [
                    [f"sample {r}", *[round(rng.random() * 70, 2) for _ in range(9)]]
                    for r in range(18)
                ]
                for i in range(20)
            },
        )
        self.assertFalse([m for m in self.scan()["matches"] if m["review"] == "candidate"])

    def test_plotted_fine_structure_and_control(self):
        import cv2 as cv
        import numpy as np

        rng = np.random.default_rng(545)
        noise = rng.normal(size=340) * 4
        for repeat in (True, False):
            image = np.full((290, 420, 3), 255, np.uint8)
            cv.rectangle(image, (35, 25), (380, 240), (0, 0, 0), 2)
            t = np.arange(len(noise))
            for i, color in enumerate([(200, 35, 0), (30, 10, 210)]):
                y = 111 + 92 * i + (noise if repeat or not i else rng.normal(size=340) * 4)
                for center in (90, 160, 255):
                    y -= 42 * np.exp(-(((t - center) / 4) ** 2))
                cv.polylines(
                    image,
                    [np.column_stack((t + 38, y)).astype(np.int32)],
                    False,
                    color,
                    2,
                )
            cv.imwrite(str(self.root / "plot.png"), image)
            got = self.scan()
            self.assertEqual(any("quarter_correlations" in m for m in got["matches"]), repeat)
            self.assertTrue(all(m["review"] == "context" for m in got["matches"]))

    def test_collector(self):
        import sys
        from io import BytesIO

        sys.path.insert(0, str(ENTRY.parent))
        import collect_evidence as ce

        self.addCleanup(sys.path.pop, 0)
        data = BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            z.writestr("../../out.pdf", b"%PDF-content")
            z.writestr("source/one.pdf", b"%PDF-content")
        link = "https://static-content.springer.com/esm/art%3A10.1038%2Fs41467-021-12345-x/MediaObjects/a.zip"

        def fetch(url, limit):
            if url == link:
                return data.getvalue()
            if url.endswith(".pdf"):
                return b"%PDF-paper"
            self.assertTrue(url.startswith("https://www.nature.com/articles/"))
            return f'<a href="{link}" data-track-label="Source data"><a href="https://invalid.test/x.pdf">'.encode()

        out = self.root / "collection"
        self.assertEqual(ce.collect(["10.1038/s41467-021-12345-x"], out, fetch), 2)
        self.assertFalse((self.root / "out.pdf").exists())
        papers = json.loads((out / "papers/papers.json").read_text())["files"]
        self.assertEqual(papers[1]["asset"], "source")
        self.assertFalse(ce.allowed("https://www.nature.com@invalid.test/sample"))
        self.assertFalse(ce.allowed("file:///home"))
        with self.assertRaises(ValueError):
            ce.collect(["../bad"], out, fetch)

    def test_timestamp_audit_and_adc_quantization(self):
        # Build workbook with Excel date style (numFmtId=22) having a -62 h backward jump
        # and an ADC-quantized conductivity column (step 0.125).
        main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        ts_vals = [45000.0 + i * (1.0 / 24.0) for i in range(12)]
        ts_vals[7] = ts_vals[6] - (62.0 / 24.0)  # -62 h backward jump
        for i in range(8, 12):
            ts_vals[i] = ts_vals[i - 1] + (1.0 / 24.0)
        adc_vals = [10.0 + (i % 15) * 0.125 + (i // 15) * 1.125 for i in range(30)]
        rows_xml = [
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Time</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>Conductivity</t></is></c></row>'
        ]
        for idx in range(30):
            r = idx + 2
            cells = []
            if idx < len(ts_vals):
                cells.append(f'<c r="A{r}" s="1"><v>{ts_vals[idx]!r}</v></c>')
            cells.append(f'<c r="B{r}"><v>{adc_vals[idx]!r}</v></c>')
            rows_xml.append(f'<row r="{r}">{"".join(cells)}</row>')
        with zipfile.ZipFile(self.root / "sensor.xlsx", "w") as z:
            z.writestr(
                "xl/styles.xml",
                f'<styleSheet xmlns="{main}"><cellXfs count="2">'
                '<xf numFmtId="0"/><xf numFmtId="22"/></cellXfs></styleSheet>',
            )
            z.writestr(
                "xl/workbook.xml",
                f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'
                '<sheet name="Log" r:id="s1"/></sheets></workbook>',
            )
            z.writestr(
                "xl/_rels/workbook.xml.rels",
                f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'<Relationship Id="s1" Type="{rel}/worksheet" Target="worksheets/s1.xml"/></Relationships>',
            )
            z.writestr(
                "xl/worksheets/s1.xml",
                f'<worksheet xmlns="{main}"><sheetData>{"".join(rows_xml)}</sheetData></worksheet>',
            )
        d = self.scan()
        anomalies = d["items"][0]["timestamp_anomalies"]
        jumps = [a for a in anomalies if a["kind"] == "backward_jump"]
        self.assertEqual(len(jumps), 1)
        self.assertAlmostEqual(jumps[0]["delta_hours"], -62.0, places=2)
        dig = [m for m in d["matches"] if m["pattern"] == "digit-concentration"]
        self.assertTrue(dig)
        self.assertEqual(dig[0]["quantization_step"], 0.125)
        self.assertEqual(dig[0]["review"], "context")

    def test_fair_workbook_budget_prevents_starvation(self):
        import sys
        from unittest.mock import patch

        sys.path.insert(0, str(ENTRY.parent))
        try:
            from forensic import patterns

            # File 0 has 120 vectors; File 1 has 2 matching vectors. Under a tight MAX_INDEX=40,
            # sequential scanning would starve File 1 completely, whereas fair round-robin finds it.
            rng = __import__("numpy").random.default_rng(77)
            big_vecs = [
                dict(line=k + 1, first=1, orientation="column", labels=[f"c{k}"], data=rng.uniform(1, 50, 20))
                for k in range(120)
            ]
            base = __import__("numpy").array([1.631, 3.452, 2.384, 1.079, 2.796, 4.112, 2.905])
            small_vecs = [
                dict(line=1, first=2, orientation="column", labels=["X"], data=base),
                dict(line=2, first=2, orientation="column", labels=["Y"], data=base + 0.5),
            ]
            items = [
                dict(kind="worksheet", file=0, formulas=0, literals=2400, vectors=len(big_vecs), _vectors=big_vecs),
                dict(kind="worksheet", file=1, formulas=0, literals=14, vectors=len(small_vecs), _vectors=small_vecs),
            ]
            stats = {}
            with patch.object(patterns, "MAX_INDEX", 200):
                hits = patterns.find(items, stats, lambda i, j: True)
            self.assertTrue(any(m["a"] == 1 and m["b"] == 1 and m["pattern"] == "shift" for m in hits))
            self.assertIn(0, stats.get("_truncated_files", {}))
            self.assertNotIn(1, stats.get("_truncated_files", {}))

            # Anchor-chunk interleaving across many long-vector files (Codex Review 3 P2-10):
            # 10 files each with 1x512-point vector under MAX_INDEX=640 -> ALL 10 files get anchor work
            # (instead of file 0 consuming all 640 anchors and starving files 1..9!).
            long_items = []
            for k in range(10):
                arr = rng.uniform(1, 50, 512)
                if k == 9:
                    # Plant a shift match in the very first 12 positions of file 9 matching file 0!
                    arr[:12] = long_items[0]["_vectors"][0]["data"][:12] + 2.5
                long_items.append(
                    dict(
                        kind="worksheet",
                        file=k,
                        formulas=0,
                        literals=512,
                        vectors=1,
                        _vectors=[dict(line=1, first=1, orientation="column", labels=[f"v{k}"], data=arr)],
                    )
                )
            stats_long = {}
            with patch.object(patterns, "MAX_INDEX", 640):
                hits_long = patterns.find(
                    long_items, stats_long, lambda i, j: True, papers=[f"P{k}" for k in range(10)]
                )
            self.assertTrue(any({m["a"], m["b"]} == {0, 9} for m in hits_long), hits_long)
        finally:
            sys.path.pop(0)

    def test_timestamp_only_workbook_10ms_precision_and_consecutive_rows(self):
        # Timestamp-only workbook (ZERO ordinary numeric vectors) with:
        # 1) repeated 5-sample block spaced 10 ms apart (must be caught at 9-decimal precision),
        # 2) alternating-row repeated timestamps (must NOT be misreported as contiguous block),
        # 3) must NOT fail as unsupported / exit 3!
        main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        step_10ms = 0.01 / 86400.0
        # Column A: consecutive 10 ms block duplicated at rows 2..6 and rows 8..12.
        col_a = [45000.0 + i * step_10ms for i in range(5)]
        col_a_all = [(2 + i, col_a[i]) for i in range(5)] + [(7, 45000.5)] + [(8 + i, col_a[i]) for i in range(5)]
        # Column B: same 5 timestamps placed on ALTERNATING rows (2,4,6,8,10 and 12,14,16,18,20).
        col_b = [45010.0 + i * (1.0 / 24.0) for i in range(5)]
        col_b_all = [(2 + 2 * i, col_b[i]) for i in range(5)] + [(12 + 2 * i, col_b[i]) for i in range(5)]
        by_row = {}
        for r, v in col_a_all:
            by_row.setdefault(r, []).append(f'<c r="A{r}" s="1"><v>{v!r}</v></c>')
        for r, v in col_b_all:
            by_row.setdefault(r, []).append(f'<c r="B{r}" s="1"><v>{v!r}</v></c>')
        rows_xml = [
            '<row r="1"><c r="A1" t="inlineStr"><is><t>HighFreq</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>Alternating</t></is></c></row>'
        ]
        for r in sorted(by_row):
            rows_xml.append(f'<row r="{r}">{"".join(by_row[r])}</row>')
        with zipfile.ZipFile(self.root / "ts_only.xlsx", "w") as z:
            z.writestr(
                "xl/styles.xml",
                f'<styleSheet xmlns="{main}"><cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="22"/></cellXfs></styleSheet>',
            )
            z.writestr(
                "xl/workbook.xml",
                f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets><sheet name="Clock" r:id="s1"/></sheets></workbook>',
            )
            z.writestr(
                "xl/_rels/workbook.xml.rels",
                f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'<Relationship Id="s1" Type="{rel}/worksheet" Target="worksheets/s1.xml"/></Relationships>',
            )
            z.writestr(
                "xl/worksheets/s1.xml",
                f'<worksheet xmlns="{main}"><sheetData>{"".join(rows_xml)}</sheetData></worksheet>',
            )
        # Must succeed with exit 0 (NOT exit 3 / status="unsupported"!) and detect ONLY column A's consecutive 10ms block.
        d = self.scan()
        self.assertNotEqual(d["files"][0]["status"], "unsupported")
        self.assertEqual(d["items"][0]["date_columns_audited"], 2)
        anomalies = d["items"][0]["timestamp_anomalies"]
        dups = [a for a in anomalies if a["kind"] == "duplicate_block"]
        self.assertEqual(len(dups), 1)
        self.assertEqual(dups[0]["column"], "A")
        self.assertEqual(dups[0]["cells_a"], "A2:A6")
        self.assertEqual(dups[0]["cells_b"], "A8:A12")
