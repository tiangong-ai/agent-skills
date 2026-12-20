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
