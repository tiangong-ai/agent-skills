"""Black-box regression tests. No web access, real identities or private data."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import cv2 as cv
import numpy as np

ENTRY = Path(__file__).resolve().parents[1] / "forensics.py"


class Cases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "papers"
        self.root.mkdir()
        self.rng = np.random.default_rng(412)
        self.counter = 0

    def run_case(self, *flags, bad=False):
        self.counter += 1
        self.out = self.base / str(self.counter)
        proc = subprocess.run(
            [sys.executable, str(ENTRY), str(self.root), "--out", str(self.out), *map(str, flags)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotIn("Traceback", proc.stderr)
        if bad:
            self.assertNotEqual(proc.returncode, 0)
            return
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((self.out / "report.html").exists())
        return json.loads((self.out / "report.json").read_text())

    def series(self, name, y, x=None):
        x = np.arange(len(y)) if x is None else x
        np.savetxt(
            self.root / name,
            np.column_stack((x, y)),
            delimiter=",",
            header="angle,intensity",
            comments="",
            fmt="%.10f",
        )

    def manifest(self, rows):
        (self.root / "papers.json").write_text(json.dumps({"files": rows}))

    def test_shift_scale_and_cross_check(self):
        a, b = self.rng.normal(size=(2, 600))
        b[102:285] = 12 + 3.4 * a[201:384]
        self.series("a.csv", a)
        self.series("b.csv", b)
        match = self.run_case()["matches"]
        self.assertEqual(len(match), 1)
        self.assertEqual(match[0]["relation"], "cross-paper")
        self.assertAlmostEqual(match[0]["gain"], 3.4, places=4)
        self.assertGreaterEqual(match[0]["points"], 120)
        self.assertEqual(match, self.run_case("--exhaustive")["matches"])

    def test_within_and_negative_controls(self):
        a = self.rng.normal(size=520)
        a[260:421] = a[22:183]
        self.series("a.csv", a)
        self.assertTrue(any(m["a"] == m["b"] for m in self.run_case()["matches"]))
        x = np.linspace(-5, 5, len(a))
        for name in ("a", "b", "c"):
            self.series(name + ".csv", 100 * np.exp(-(x**2)) + self.rng.normal(size=len(a)))
        self.series("flat.csv", x * 0)
        self.series("sine.csv", np.sin(np.arange(512) * np.pi / 4))
        self.assertEqual(self.run_case()["matches"], [])

    def test_does_not_bridge_missing(self):
        a, b = self.rng.normal(size=(2, 240))
        b[:72] = a[:72]
        b[36] = np.nan
        self.series("a.csv", a)
        self.series("b.csv", b)
        report = self.run_case()
        self.assertEqual(report["matches"], [])
        self.assertTrue(any(f["warnings"] for f in report["files"]))

    def test_context_preserved(self):
        a = self.rng.normal(size=256)
        self.series("a.csv", a)
        self.series("b.csv", a[::-1], np.arange(len(a))[::-1])
        self.manifest(
            [
                dict(path=n + ".csv", paper=n, source="S1", disclosure="common reference")
                for n in ("a", "b")
            ]
        )
        match = self.run_case()["matches"][0]
        self.assertEqual(match["review"], "context")
        self.assertEqual(match["a_range"]["x"], [0, 255])
        self.assertEqual(match["b_range"]["x"], [0, 255])

    def test_manifest_boundary(self):
        self.manifest([dict(path="../outside", paper="a")])
        self.run_case(bad=True)

    def test_partial_and_cache(self):
        (self.root / "corrupt.pdf").write_bytes(b"abc")
        cache = self.base / "cache"
        self.series("one.csv", self.rng.normal(size=128))
        one = self.run_case("--cache", cache)
        self.assertTrue(any(f["status"] == "failed" for f in one["files"]))
        self.assertEqual(self.run_case("--cache", cache)["stats"]["cache_hits"], 1)
        self.series("one.csv", self.rng.normal(size=128))
        self.assertEqual(self.run_case("--cache", cache)["stats"]["cache_hits"], 0)

    def image(self):
        return cv.GaussianBlur(self.rng.integers(20, 215, (400, 520, 3), dtype=np.uint8), (5, 5), 1)

    def test_image_overlap_and_control(self):
        img = self.image()
        for name, data in (
            ("orig", img),
            ("mirror", cv.flip(img[55:346, 108:411], 1)),
            ("other", self.image()),
        ):
            cv.imwrite(str(self.root / (name + ".png")), data)
        hits = self.run_case()["matches"]
        self.assertEqual(len(hits), 1)
        self.assertTrue(hits[0]["box_a"] and hits[0]["box_b"])

    def test_copy_move(self):
        img = self.image()
        img[201:351, 290:440] = img[20:170, 60:210]
        cv.imwrite(str(self.root / "image.png"), img)
        self.assertTrue(any(m["a"] == m["b"] for m in self.run_case()["matches"]))

    def test_exact_and_disclosed(self):
        img = self.image()
        for f in ("A.png", "B.png"):
            cv.imwrite(str(self.root / f), img)
        self.manifest(
            [
                dict(path=f, paper="same", version=f, label="<script>bad()</script>")
                for f in ("A.png", "B.png")
            ]
        )
        hits = self.run_case()["matches"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["review"], "context")
        self.assertNotIn("<script>bad()", (self.out / "report.html").read_text())

    def test_table_blocks(self):
        x = self.rng.normal(size=(24, 4))
        y = self.rng.normal(size=(20, 4))
        y[6:15] = x[3:12]
        for name, data in (("a", x), ("b", y)):
            np.savetxt(
                self.root / (name + ".csv"), data, delimiter=",", comments="", header="a,b,c,d"
            )
        self.manifest([dict(path=n + ".csv", kind="table", paper=n) for n in ("a", "b")])
        hits = self.run_case()["matches"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["rows"], 9)

    def test_repeated_corner_label_is_not_a_photo_match(self):
        for name in ("A", "B"):
            img = self.image()
            cv.rectangle(img, (377, 345), (519, 399), (255, 255, 255), -1)
            cv.putText(img, "50 um", (389, 383), cv.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 0), 2)
            cv.imwrite(str(self.root / (name + ".png")), img)
        self.assertFalse(self.run_case()["matches"])

    def test_unlabelled_xy_and_irregular_axis(self):
        y = self.rng.normal(size=380)
        for n in ("a", "b"):
            self.series(n + ".csv", y)
            f = self.root / (n + ".csv")
            f.write_text(f.read_text().replace("angle,intensity", "c1,c2"))
        self.assertEqual(self.run_case()["matches"][0]["a_range"]["records"], [2, 381])
        self.series("b.csv", y, np.arange(len(y)) ** 2)
        self.assertEqual(self.run_case()["matches"], [])

    def test_rows_and_repeated_cache(self):
        header = "material," + ",".join(map(str, range(130)))
        y = ",".join(map(str, self.rng.normal(size=130)))
        (self.root / "file.csv").write_text(header + "\nA," + y + "\nB," + y)
        self.manifest([dict(paper="P", path="file.csv", layout="rows", axis_start=1, header=True)])
        flags = ("--cache", self.base / "cache")
        a = self.run_case(*flags)
        b = self.run_case(*flags)
        self.assertTrue(b["stats"]["results_reused"])
        self.assertEqual([o["row"] for o in b["items"]], [2, 3])
        self.assertEqual(a["matches"], b["matches"])

    def test_plot_and_calibration(self):
        values = self.rng.integers(25, 60, size=300)
        canvas = np.full((160, 300, 3), 255, np.uint8)
        for y, color in [(values, (0, 0, 190)), (values + 70, (210, 0, 0))]:
            cv.polylines(canvas, [np.int32(np.column_stack((np.arange(300), y)))], False, color, 1)
        cv.imwrite(str(self.root / "plot.png"), canvas)
        self.manifest(
            [
                dict(
                    path="plot.png",
                    paper="P",
                    regions=[dict(box=[0, 0, 300, 160], type="plot", xlim=[90, 10])],
                )
            ]
        )
        result = self.run_case()
        self.assertEqual(result["stats"]["series"], 2)
        self.assertIn("plotted", [m["kind"] for m in result["matches"]])
        self.assertTrue(all(m["review"] == "context" for m in result["matches"]))

    def test_vector_paths(self):
        data = " ".join(f"{i} {v} l" for i, v in enumerate(self.rng.integers(30, 60, 200), 11))
        stream = ("10 45 m " + data + " S\n").encode()
        objs = [
            b"<</Type /Catalog /Pages 2 0 R>>",
            b"<</Type /Pages /Kids [3 0 R] /Count 1>>",
            b"<</Type /Page /Parent 2 0 R /MediaBox [0 0 250 100] /Resources <<>> /Contents 4 0 R>>",
            b"<</Length %d>>\nstream\n" % len(stream) + stream + b"endstream",
        ]
        raw = b"%PDF-1.4\n"
        xref = b"xref\n0 5\n0000000000 65535 f \n"
        for i, obj in enumerate(objs, 1):
            xref += b"%010d 00000 n \n" % len(raw)
            raw += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
        raw += xref + b"trailer\n<</Size 5 /Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(raw)
        for name in ("A", "B"):
            (self.root / (name + ".pdf")).write_bytes(raw)
        result = self.run_case("--jobs", 2)
        self.assertEqual(result["items"][0]["kind"], "vector")
        self.assertEqual(result["matches"][0]["review"], "context")

    def test_nonsquare_resize_and_flip(self):
        img = self.image()
        v = cv.resize(img, (640, 310))
        cv.imwrite(str(self.root / "raw.png"), img)
        cv.imwrite(str(self.root / "print.png"), v)
        hits = self.run_case()["matches"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["kind"], "overlap")

    def test_overlapping_colored_curves(self):
        a, b = self.rng.integers(15, 30, (2, 370))
        a[70:72] = 93
        b += 66
        canvas = np.full((145, 370, 3), 255, np.uint8)
        for y, color in [(a, (0, 255, 60)), (b, (220, 0, 220))]:
            cv.polylines(
                canvas, [np.int32(np.column_stack((np.arange(len(y)), y)))], False, color, 2
            )
        cv.imwrite(str(self.root / "f.png"), canvas)
        self.assertGreaterEqual(self.run_case()["stats"]["series"], 2)

    def test_technical_digitization_is_not_a_raw_measurement(self):
        y = self.rng.integers(30, 100, 400)
        canvas = np.full((155, 400, 3), 255, np.uint8)
        cv.polylines(canvas, [np.int32(np.column_stack((np.arange(400), y)))], False, (0, 0, 0), 1)
        for name in ("plot-a", "plot-b"):
            cv.imwrite(str(self.root / (name + ".png")), canvas)
        d = self.run_case()
        self.assertTrue(any(m["kind"] == "plotted" for m in d["matches"]))
        self.assertTrue(all(m["review"] == "context" for m in d["matches"]))

    def test_series_with_physical_gap_not_rejoined(self):
        y = self.rng.normal(size=95)
        x = np.arange(len(y))
        x[40:] += 900
        self.series("a.csv", y, x)
        self.series("b.csv", y, x)
        self.series("control.csv", self.rng.normal(size=128))
        got = self.run_case()
        self.assertFalse(got["matches"])
        self.assertTrue(got["files"][0]["warnings"])

    def test_compound_header_alias(self):
        self.series("bad.csv", self.rng.normal(size=100))
        self.manifest([dict(paper="a", path="bad.csv", columns="intensity")])
        self.run_case(bad=True)

    def test_large_library_and_incremental_cross_scope(self):
        base = self.image()
        cv.imwrite(str(self.root / "a.png"), base)
        for k in range(21):
            cv.imwrite(str(self.root / f"x{k}.png"), self.image()[:128, :180])
        options = ["--scope", "cross", "--cache", self.base / "case-cache"]
        self.assertEqual(self.run_case(*options)["matches"], [])
        cv.imwrite(
            str(self.root / "b.png"), cv.rotate(base[30:360, 120:418], cv.ROTATE_90_CLOCKWISE)
        )
        r = self.run_case(*options)
        self.assertEqual(r["stats"]["cache_hits"], 22)
        self.assertEqual(len(r["matches"]), 1)
        self.assertEqual(r["matches"], self.run_case("--scope", "cross", "--exhaustive")["matches"])
        self.assertGreater(r["stats"]["image_verifications_reused"], 0)

    def test_source_only_and_intra_scope(self):
        a = self.rng.normal(size=412)
        a[202:360] = a[:158]
        self.series("within.csv", a)
        self.assertFalse(self.run_case("--scope", "cross")["matches"])
        self.assertTrue(self.run_case("--scope", "within")["matches"])

    def test_bad_table_does_not_abort_batch(self):
        self.series("good.csv", self.rng.normal(size=100))
        (self.root / "bad.xlsx").write_bytes(b"not-a-zip")
        self.manifest([dict(path="good.csv"), dict(path="bad.xlsx", sheet="s")])
        self.assertEqual(self.run_case()["stats"]["failed"], 1)

    def test_skip_flat_background_keep_frequent_source(self):
        y = self.rng.normal(size=164)
        for n in range(27):
            self.series(f"common{n}.csv", y)
        hits = self.run_case()["matches"]
        self.assertEqual(len(set(m["a"] for m in hits) | set(m["b"] for m in hits)), 27)
        self.assertTrue(all(m["review"] == "context" for m in hits))

    def test_manifest_explicit_input_limits(self):
        self.series("one.csv", self.rng.normal(size=120))
        self.manifest([dict(path="one.csv", skip=-1)])
        self.run_case(bad=True)
        self.manifest([dict(path="one.csv", layout="rows", axis_start=-1)])
        self.run_case(bad=True)

    def test_declared_short_roi(self):
        x = np.arange(500)
        y = self.rng.normal(size=500)
        self.series("raw.csv", y[::-1], x[::-1])
        self.series("roi.csv", y[30:48], x[30:48])
        self.manifest(
            [
                dict(path="raw.csv", paper="study", role="observed"),
                dict(path="roi.csv", paper="study", role="roi", compare_to="raw.csv"),
            ]
        )
        r = self.run_case()
        self.assertEqual(r["checks"][0]["points"], 18)
        self.assertEqual(r["checks"][0]["result"], "same_values")
        self.assertFalse(r["matches"])
        self.series("roi.csv", y[30:48] + 0.5, x[30:48])
        self.assertEqual(self.run_case()["checks"][0]["result"], "different_values")

    def test_source_plot(self):
        y = 60 + 15 * np.sin(np.arange(400) / 10) + self.rng.normal(size=400)
        self.series("source.csv", y)
        canvas = np.full((121, 400, 3), 255, np.uint8)
        cv.polylines(
            canvas, [np.int32(np.column_stack((np.arange(400), 120 - y)))], False, (0, 0, 100), 1
        )
        cv.imwrite(str(self.root / "plotted.png"), canvas)
        self.manifest(
            [
                dict(path="source.csv", paper="T", role="observed"),
                dict(
                    path="plotted.png",
                    paper="T",
                    role="published",
                    compare_to="source.csv",
                    regions=[dict(box=[0, 0, 400, 121], type="plot", xlim=[0, 399], ylim=[0, 120])],
                ),
            ]
        )
        got = self.run_case()
        self.assertLess(got["checks"][0]["rmse_px"], 2)
        self.assertEqual(got["checks"][0]["result"], "measured_plot_error")

    def test_xy_dat_and_open_xrd(self):
        y = self.rng.normal(size=220)
        x = np.arange(len(y))
        np.savetxt(
            self.root / "a.dat",
            np.column_stack((x, y)),
            delimiter="\t",
            header="E\tMS",
            comments="",
        )
        (self.root / "b.json").write_text(
            json.dumps(dict(two_theta_values=x.tolist(), intensities=y.tolist()))
        )
        self.assertEqual(self.run_case()["matches"][0]["points"], 220)

    def test_planted_equal_increments_smooth_false_positive(self):
        self.series("a.csv", np.tile(np.arange(17), 20))
        self.series("b.csv", np.tile(np.arange(17), 20))
        self.assertEqual(self.run_case()["matches"], [])

    def test_sparse_rotated_panel_and_color_integrity(self):
        canvas = np.full((400, 500, 3), 255, np.uint8)
        for k in range(28):
            x, y = self.rng.integers(20, 360, size=2).tolist()
            cv.circle(canvas, (x, y), 6, (80, 80, 80), -1)
        cv.imwrite(str(self.root / "X.png"), canvas)
        cv.imwrite(str(self.root / "Y.png"), cv.rotate(canvas, cv.ROTATE_90_COUNTERCLOCKWISE))
        entries = self.run_case()["matches"]
        self.assertEqual(entries[0]["kind"], "reoriented")
        self.assertEqual(entries[0]["review"], "context")

    def test_xrdml_and_uncompressed_jcamp(self):
        data = self.rng.integers(100, 800, 200).tolist()
        text = (
            '<xrdMeasurements><xrdMeasurement><scan><dataPoints><positions axis="2Theta" unit="deg"><startPosition>10</startPosition><endPosition>209</endPosition></positions><counts unit="counts">'
            + " ".join(map(str, data))
            + "</counts></dataPoints></scan></xrdMeasurement></xrdMeasurements>"
        )
        (self.root / "one.xrdml").write_text(text)
        jdx = (
            "##TITLE=control\n##XUNITS=degrees\n##YFACTOR=2\n##NPOINTS=200\n##XYPOINTS=(XY..XY)\n"
            + "\n".join(f"{n + 10}, {v}" for n, v in enumerate(data))
            + "\n##END=\n"
        )
        (self.root / "two.jdx").write_text(jdx)
        (self.root / "bad.dx").write_text(jdx.replace("NPOINTS=200", "NPOINTS=220"))
        result = self.run_case()
        self.assertEqual(result["matches"][0]["points"], 200)
        self.assertAlmostEqual(result["matches"][0]["gain"], 2)
        self.assertEqual(result["stats"]["failed"], 1)

    def test_numeric_and_periodic_control(self):
        a, b = self.rng.normal(size=(2, 702))
        b[100:403] = a[245:548] * 3 + 10 + self.rng.normal(size=303) * 0.003
        self.series("a.csv", a)
        self.series("b.csv", b)
        r = self.run_case()
        self.assertTrue(any(m["points"] >= 160 for m in r["matches"]))

    def test_unsafe_manifest_and_inconsistent_counts(self):
        self.series("input.csv", self.rng.normal(size=90))
        self.manifest([dict(path="input.csv", role="bad_role")])
        self.run_case(bad=True)
        self.manifest([dict(path="input.csv", regions=[dict(box=[1, 3, 100, 200])])])
        self.run_case(bad=True)

    def test_derived_table_with_columns_and_shared_records(self):
        numbers = self.rng.normal(size=(220, 3))
        np.savetxt(self.root / "v.csv", numbers, delimiter=",", header="a,b,c", comments="")
        self.manifest([dict(path="v.csv", kind="table", paper="A")])
        self.run_case()
        self.assertTrue((self.out / "inventory.csv").is_file())
        self.assertTrue((self.out / "summary.md").is_file())

    def test_irregular_intervals_with_quantization(self):
        x = np.arange(512, dtype=float)
        rng = np.random.default_rng(9092)
        common = sum(40 * np.exp(-(((x - k) / 4) ** 2)) for k in (52, 148, 353, 417))
        for n in range(37):
            a = common + rng.normal(size=len(x))
            b = common + rng.normal(size=len(x))
            if n % 2 == 0:
                u, v = map(int, rng.integers(10, 204, size=2))
                length = int(rng.integers(96, 255))
                gain = float(rng.uniform(0.4, 3))
                b[v : v + length] = a[u : u + length] * gain + rng.uniform(-30, 30)
                if n % 4 == 0:
                    b[v : v + length] += rng.normal(size=length) * gain * 0.0007
                if n in (18, 24, 36):
                    for k, y in enumerate((a, b)):
                        self.series(f"{n}-{k}.csv", y)
        for flags in ([], ["--exhaustive"]):
            r = self.run_case(*flags)
            self.assertEqual(len(r["matches"]), 3)
            self.assertEqual([m["a"] for m in r["matches"]], [0, 2, 4])
            for m, n in zip(r["matches"], (103, 183, 170)):
                self.assertGreaterEqual(m["points"], 0.75 * n)

    def test_gain_changes_do_not_hide_a_local_match_in_all_pairs(self):
        rng = np.random.default_rng(58)
        x = np.arange(800) * 0.1 + 90
        traces = [
            rng.normal(size=len(x)) + 40 * np.exp(-(((x - 124) / 0.55) ** 2)) for _ in range(3)
        ]
        traces[2][152:424] = 4.8 * traces[0][438:710] + 3.2
        self.series("Z.csv", traces[2], x)
        self.series("Q.csv", traces[0], x)
        for args in (["--exhaustive"], []):
            r = self.run_case("--scope", "cross", *args)
            self.assertEqual(len(r["matches"]), 1)
            hit = r["matches"][0]
            self.assertEqual(hit["a_range"]["records"], [440, 711])
            self.assertEqual(hit["b_range"]["records"], [154, 425])

    def test_annotation_and_diagnostic_previews(self):
        img = self.image()
        cv.imwrite(str(self.root / "a.png"), img)
        cv.imwrite(str(self.root / "b.png"), cv.rotate(img[28:340, 36:413], cv.ROTATE_90_CLOCKWISE))
        y = self.rng.normal(size=330)
        self.series("trace1.csv", y)
        self.series("trace2.csv", y * 1.5 + 10)
        got = self.run_case()
        self.assertEqual(len(got["matches"]), 2)
        html = (self.out / "report.html").read_text(encoding="utf8")
        self.assertIn("data:image/png;base64,", html)
        self.assertIn('id="card-2"', html)
        self.assertNotIn('src="http', html)
        self.assertEqual(len(list((self.out / "evidence").glob("*-difference.png"))), 1)
        pairs = list((self.out / "evidence").glob("*-aligned.csv"))
        self.assertEqual(len(pairs), 1)
        values = np.loadtxt(pairs[0], delimiter=",", skiprows=1)
        self.assertLess(np.max(np.abs(values[:, -1])), 1e-8)
        self.assertEqual(len(values), 330)

    def test_suppressed_preview_does_not_drop_json_or_review(self):
        y = self.rng.normal(size=130)
        self.series("a.csv", y)
        self.series("b.csv", y)
        r = self.run_case("--preview-limit", "0")
        self.assertEqual(len(r["matches"]), 1)
        self.assertEqual(len((self.out / "review.csv").read_text(encoding="utf8").splitlines()), 2)

    def test_project_scope_does_not_hide_intra_paper_matches(self):
        img = self.image()
        cv.imwrite(str(self.root / "a.png"), img)
        cv.imwrite(str(self.root / "b.png"), img)
        cv.imwrite(str(self.root / "c.png"), img[30:310, 100:395])
        self.manifest(
            [
                dict(path="a.png", paper="P1"),
                dict(path="b.png", paper="P2"),
                dict(path="c.png", paper="P2"),
            ]
        )
        r = self.run_case("--scope", "within")
        self.assertEqual([(m["a"], m["b"]) for m in r["matches"]], [(1, 2)])

    def test_narrow_strip_requires_texture_confirmation(self):
        a, b = self.image(), self.image()
        b[165:219, 30:480] = a[110:164, 30:480]
        for n, img in enumerate([a, b]):
            cv.imwrite(str(self.root / (str(n) + ".png")), img)
        findings = self.run_case()["matches"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["review"], "context")
        self.assertGreater(findings[0]["verified_pixels"], 4000)

    def test_seam_diagnostic_is_opt_in_and_not_a_duplicate(self):
        original = self.image()
        cv.imwrite(str(self.root / "untouched.png"), original)
        altered = self.image()
        altered[:, 235:] = np.minimum(altered[:, 235:].astype(int) + 60, 255).astype(np.uint8)
        cv.imwrite(str(self.root / "edge.png"), altered)
        self.assertFalse(self.run_case()["seams"])
        report = self.run_case("--inspect-seams")
        self.assertEqual(len(report["seams"]), 1)
        self.assertEqual(report["seams"][0]["axis"], "x")
        self.assertEqual(report["seams"][0]["position"], 235)
        self.assertEqual(report["matches"], [])

    def test_flat_image_is_limited(self):
        cv.imwrite(str(self.root / "flat.png"), np.full((128, 128), 200, np.uint8))
        report = self.run_case()
        self.assertEqual(report["files"][0]["status"], "partial")
        self.assertEqual(report["matches"], [])

    def test_unsupported_file_and_corrupt_cache_are_visible(self):
        self.series("a.csv", self.rng.normal(size=201))
        (self.root / "book.xls").write_bytes(b"fake")
        cache = self.base / "cache"
        r = self.run_case("--cache", cache)
        self.assertIn("book.xls", r["skipped_files"])
        next(cache.glob("*.bin")).write_bytes(b"bad")
        r = self.run_case("--cache", cache)
        self.assertEqual(r["stats"]["cache_hits"], 0)
        self.assertTrue(r["files"][0]["warnings"])

    def test_flat_baseline_does_not_hide_an_independent_fragment(self):
        step = self.rng.uniform(1, 2, 99) * self.rng.choice([-1, 1], 99)
        a = np.r_[np.zeros(64), np.ones(36), step]
        b = np.r_[np.zeros(64), -np.ones(36), step]
        b[150] *= 1.02
        for name, d in (("one", a), ("two", b)):
            self.series(name + ".csv", np.cumsum(np.r_[0, d]))
        r = self.run_case()
        self.assertEqual(len(r["matches"]), 1)
        self.assertGreaterEqual(r["matches"][0]["a_range"]["x"][0], 100)
        self.assertGreaterEqual(r["matches"][0]["points"], 85)

    def test_large_peak_must_not_swallow_unrelated_margins(self):
        step = self.rng.uniform(1, 2, 87) * self.rng.choice([-1, 1], 87)
        for eps, peak, ratio in ((0.1, 50, 1.0), (1, 200, 1.0), (0.1, 50, 1.1), (1, 200, 1.1)):
            same = np.r_[1, -1, 1, -1, np.full(4, peak), np.full(4, -peak), step]
            a = np.r_[eps * np.tile([1, -1], 50), same, np.full(100, 2.0)]
            b = np.r_[eps * ratio * np.tile([1, 1, -1, -1], 25), same, np.full(100, -2.0)]
            b[150] *= 1.02
            for name, d in (("a", a), ("b", b)):
                self.series(name + ".csv", np.cumsum(np.r_[0, d]))
            r = self.run_case()
            hits = [m for m in r["matches"] if m["a"] != m["b"]]
            self.assertTrue(hits)
            for m in hits:
                # At ratio=1 sample 99 is itself exactly equal, sample 98 differs.
                self.assertEqual(m["a_range"]["x"][0], 99 if ratio == 1 else 100)
                self.assertLessEqual(m["a_range"]["x"][1], 199)

    def test_long_period_sweep_is_not_a_copy(self):
        for n in (34, 67, 120):
            x = np.arange(4 * n)
            self.series("sweep.csv", np.sin(2 * np.pi * x / n) + 0.35 * np.sin(12 * np.pi * x / n))
            self.assertEqual(self.run_case()["matches"], [])

    def test_padded_short_burst_does_not_become_long_match(self):
        y = np.r_[np.zeros(100), self.rng.normal(size=47), np.zeros(100)]
        self.series("a.csv", y)
        self.series("b.csv", 2 * y)
        self.assertEqual(self.run_case()["matches"], [])

    def test_common_neighbor_is_only_a_retrieval_hint(self):
        # Force the search index to propose two edges. The third needs pixel proof.
        from unittest.mock import patch

        sys.path.insert(0, str(ENTRY.parent))
        try:
            from forensic import vision

            a = self.image()
            b = a[25:355, 40:490]
            c = a[55:374, 25:460]
            frames = [a, b, c] + [self.image()[:98, :128] for _ in range(19)]
            items = [vision.make_image(x, str(i), file=i) for i, x in enumerate(frames)]
            self.assertTrue(all("_desc" in o for o in items))
            for changed in (False, True):
                if changed:
                    bad = self.image()
                    b = np.hstack([a[:, :260], bad[:, 260:]])
                    items[1] = vision.make_image(b, "B", file=1)
                    items[2] = vision.make_image(bad, "C", file=2)
                with patch.object(vision, "local_pairs", return_value=iter([(0, 1), (1, 2)])):
                    hits = vision.find(
                        items,
                        {"image_pairs_verified": 0},
                        False,
                        lambda i, j: i != j,
                        {},
                        "cross",
                        list(range(22)),
                    )
                pairs = {(m["a"], m["b"]) for m in hits}
                self.assertTrue({(0, 1), (1, 2)} <= pairs)
                self.assertEqual((0, 2) in pairs, not changed)
        finally:
            sys.path.pop(0)

    def test_graphic_correspondence_requires_support_away_from_shared_peak(self):
        sys.path.insert(0, str(ENTRY.parent))
        try:
            from forensic import spectrum

            x = np.arange(512, dtype=float)
            items = [{"_x": x}, {"_x": x}]
            rng = np.random.default_rng(301)
            peak = 140 * np.exp(-(((x - 232) / 6) ** 2))
            a, b = peak + rng.normal(size=x.size), peak + rng.normal(size=x.size)
            stats = {"graph_lags": 0}

            def compare(left, right):
                return list(
                    spectrum.graphic_matches(
                        items, {0: left, 1: right}, set(), stats, False, lambda i, j: i != j
                    )
                )

            self.assertEqual(compare(a, b), [])
            self.assertEqual(compare(b, a), [])
            self.assertGreater(stats["single_peak_windows_rejected"], 0)
            hits = compare(a, 1.6 * a + 3)
            self.assertAlmostEqual(hits[0]["off_peak_correlation"], 1)
            self.assertGreaterEqual(hits[0]["off_peak_steps"], 40)
        finally:
            sys.path.pop(0)

    def test_exhaustive_stretched_spectrum_and_negative_control(self):
        sys.path.insert(0, str(ENTRY.parent))
        try:
            from forensic import spectrum

            x = np.arange(512, dtype=float)
            items = [{"_x": x}, {"_x": x}]
            rng = np.random.default_rng(707)
            peak = 110 * np.exp(-(((x - 210) / 7) ** 2))
            base = peak + rng.normal(size=512) * 2.0
            # Stretch horizontal axis by +5.3% (well outside old ±1.56% range).
            stretched = np.interp(np.linspace(0, 511 / 1.053, 512), np.arange(512), base)
            stats = {"graph_lags": 0}
            hits = list(
                spectrum.graphic_matches(
                    items, {0: base, 1: stretched}, set(), stats, True, lambda i, j: i != j
                )
            )
            self.assertEqual(len(hits), 1)
            self.assertLess(abs(hits[0].get("stretch_ratio", 1.0) - (1.0 / 1.053)), 0.015)
            # Negative control: shared stretched peak only, independent off-peak noise.
            unrelated = np.interp(
                np.linspace(0, 511 / 1.053, 512), np.arange(512), peak + rng.normal(size=512) * 2.0
            )
            self.assertEqual(
                list(
                    spectrum.graphic_matches(
                        items, {0: base, 1: unrelated}, set(), stats, True, lambda i, j: i != j
                    )
                ),
                [],
            )
        finally:
            sys.path.pop(0)

    def test_microscopy_footer_and_top_label_crop_match(self):
        # SEM-like micrograph with full-width black bottom instrument bar and white top banner.
        base = self.image()  # 400x520 continuous texture
        sem_a = base.copy()
        sem_a[352:, :] = 12
        cv.putText(sem_a, "Mag 5000x  10.0 kV  WD 8.2 mm  500 nm", (20, 384), cv.FONT_HERSHEY_SIMPLEX, 0.7, (245, 245, 245), 2)
        cv.rectangle(sem_a, (160, 0), (360, 44), (255, 255, 255), -1)
        cv.putText(sem_a, "Sample-A", (185, 32), cv.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 2)

        # Cropped 11% on right + replaced top white label banner + different bottom bar text.
        sem_b = base[:, :462].copy()
        sem_b[352:, :] = 10
        cv.putText(sem_b, "Mag 10000x  15.0 kV  WD 6.1 mm  200 nm", (15, 384), cv.FONT_HERSHEY_SIMPLEX, 0.65, (245, 245, 245), 2)
        cv.rectangle(sem_b, (130, 0), (340, 48), (255, 255, 255), -1)
        cv.putText(sem_b, "Modified-B", (145, 34), cv.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 2)

        cv.imwrite(str(self.root / "sem_a.png"), sem_a)
        cv.imwrite(str(self.root / "sem_b.png"), sem_b)
        hits = self.run_case()["matches"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["kind"], "overlap")

    def test_bright_border_specimen_preserves_recall(self):
        # Codex P1-14 regression fixture: bright textured specimen region touching top border
        # must NOT be erased by border label-box masking.
        rng = np.random.default_rng(919)
        specimen = np.full((80, 320, 3), 248, dtype=np.uint8)
        for _ in range(70):
            cx = int(rng.integers(10, 310))
            cy = int(rng.integers(8, 72))
            rad = int(rng.integers(3, 8))
            shade = int(rng.integers(35, 160))
            cv.circle(specimen, (cx, cy), rad, (shade, shade, shade), -1)
        specimen = cv.GaussianBlur(specimen, (3, 3), 0.8)
        img_a = np.full((400, 520, 3), 120, dtype=np.uint8)
        img_b = np.full((400, 520, 3), 140, dtype=np.uint8)
        img_a[0:80, 60:380] = specimen
        img_b[0:80, 140:460] = specimen
        cv.imwrite(str(self.root / "spec_a.png"), img_a)
        cv.imwrite(str(self.root / "spec_b.png"), img_b)
        hits = self.run_case()["matches"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["kind"], "overlap")

    def test_seam_hints_suppress_white_gutter_collage_and_axes(self):
        # Two continuous panels separated by a pure white collage gutter should not fire seam_hints.
        left = self.image()[:, :240]
        right = self.image()[:, :240]
        collage = np.hstack([left, np.full((400, 12, 3), 255, dtype=np.uint8), right])
        cv.imwrite(str(self.root / "collage.png"), collage)
        report = self.run_case("--inspect-seams")
        self.assertEqual(report["seams"], [])

    def test_boilerplate_page1_logo_folding_and_oversized_stage(self):
        sys.path.insert(0, str(ENTRY.parent))
        try:
            import forensics as fx

            # 3 papers share an identical page-1 top-margin logo; 3 also have partial-overlap photos on page 1.
            files = [dict(paper=f"P{i}", path=f"P{i}.pdf") for i in range(3)]
            items = [
                dict(kind="image", file=0, page=1, photo=False, pixels="logo", page_box=[20, 720, 90, 770], page_wh=[600, 800]),
                dict(kind="image", file=1, page=1, photo=False, pixels="logo", page_box=[22, 718, 92, 768], page_wh=[600, 800]),
                dict(kind="image", file=2, page=1, photo=False, pixels="logo", page_box=[21, 721, 91, 771], page_wh=[600, 800]),
                dict(kind="image", file=0, page=1, photo=True, pixels="p0", page_box=[100, 20, 300, 150], page_wh=[600, 800]),
                dict(kind="image", file=1, page=1, photo=True, pixels="p1", page_box=[100, 20, 300, 150], page_wh=[600, 800]),
                dict(kind="image", file=2, page=1, photo=True, pixels="p2", page_box=[100, 20, 300, 150], page_wh=[600, 800]),
            ]
            matches = [
                dict(a=0, b=1, kind="identical-pixels", review="candidate", check=[]),
                dict(a=0, b=2, kind="identical-pixels", review="candidate", check=[]),
                dict(a=3, b=4, kind="overlap", review="candidate", check=[]),
                dict(a=4, b=5, kind="overlap", review="candidate", check=[]),
            ]
            kept, folded = fx.separate_boilerplate_logos(matches, items, files)
            self.assertEqual(len(folded), 2)
            # Partial-overlap photographic candidates MUST NOT be folded as logos!
            self.assertEqual(len(kept), 2)
            self.assertEqual({(m["a"], m["b"]) for m in kept}, {(3, 4), (4, 5)})

            # Verify stage_corpus downsamples oversized PNG inside a .docx cleanly using OpenCV.
            import stage_corpus as sc
            from zipfile import ZipFile

            big_img = self.image()  # 400x520 = 208,000 px
            ok, buf = cv.imencode(".png", big_img)
            self.assertTrue(ok)
            docx_path = self.base / "oversized_si.docx"
            with ZipFile(docx_path, "w") as z:
                z.writestr("word/media/huge.png", buf.tobytes())
                z.writestr(
                    "word/document.xml",
                    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>',
                )
            st_out = self.base / "staged_big"
            res = sc.stage_corpus(docx_path, st_out, max_pixels=180_000, target_pixels=120_000)
            self.assertEqual(res["staged_files"], 1)
            self.assertEqual(res["conversions"][0]["kind"], "oversized_image_downsample")
            self.assertTrue(list((st_out / "oversized_originals").glob("*.png")))
        finally:
            sys.path.pop(0)

    def test_review2_border_specimen_logo_photo_and_exhaustive_spectrum(self):
        # 1. Codex P1-1 reproduction: 64x500 border specimen strips (both bright textured AND dark
        # bar-triggering strip where _annotation_mask activates!) with independently textured interiors.
        for label, bg_val, dot_val, y0, n_dots in [
            ("bright_top", 240, 20, 0, 300),
            ("dark_bot", 10, 225, 336, 130),
        ]:
            rng = np.random.default_rng(123 if label == "bright_top" else 456)
            strip = np.full((64, 500, 3), bg_val, dtype=np.uint8)
            for _ in range(n_dots):
                cx = int(rng.integers(5, 495))
                cy = int(rng.integers(4, 60))
                rad = int(rng.integers(1, 4))
                cv.circle(strip, (cx, cy), rad, (dot_val, dot_val, dot_val), -1)
            rng1 = np.random.default_rng(11)
            bg_a = cv.GaussianBlur(rng1.integers(55, 195, (400, 520, 3), dtype=np.uint8), (5, 5), 1.4)
            for _ in range(260):
                cv.circle(bg_a, (int(rng1.integers(10, 510)), int(rng1.integers(70, 330))), int(rng1.integers(4, 14)), (int(rng1.integers(25, 220)),) * 3, -1)
            rng2 = np.random.default_rng(22)
            bg_b = cv.GaussianBlur(rng2.integers(55, 195, (400, 520, 3), dtype=np.uint8), (5, 5), 1.4)
            for _ in range(260):
                cv.circle(bg_b, (int(rng2.integers(10, 510)), int(rng2.integers(70, 330))), int(rng2.integers(4, 14)), (int(rng2.integers(25, 220)),) * 3, -1)
            bg_a[y0 : y0 + 64, 0:500] = strip
            bg_b[y0 : y0 + 64, 20:520] = strip
            sub = self.base / f"border_{label}"
            sub.mkdir()
            cv.imwrite(str(sub / "a.png"), bg_a)
            cv.imwrite(str(sub / "b.png"), bg_b)
            out = self.base / f"out_{label}"
            res = subprocess.run(
                [sys.executable, "-B", str(ENTRY), str(sub), "--out", str(out), "--jobs", "1"],
                capture_output=True,
                text=True,
                check=True,
            )
            hits = json.loads((out / "report.json").read_text())["matches"]
            self.assertTrue(any(h["kind"] == "overlap" for h in hits), (label, hits, res.stderr))

        # 2. Photographic 88x60 margin objects AND figure-captioned monochrome bar charts on page 1
        # must NOT be folded as publisher logos.
        sys.path.insert(0, str(ENTRY.parent))
        try:
            import forensics as fx
            import stage_corpus as sc
            from forensic import biff8, ingest, spectrum

            files = [dict(paper=f"P{i}", path=f"P{i}.pdf") for i in range(3)]
            items = [
                dict(kind="image", file=i, page=1, photo=True, pixels="same_photo", page_box=[20, 720, 108, 780], page_wh=[600, 800])
                for i in range(3)
            ] + [
                dict(
                    kind="image",
                    file=i,
                    page=1,
                    photo=False,
                    pixels="bar_chart",
                    page_box=[40, 664, 260, 765],
                    page_wh=[600, 800],
                    caption_candidate="Figure 1. Signal by treatment",
                )
                for i in range(3)
            ]
            matches = [
                dict(a=0, b=1, kind="identical-pixels", review="candidate", check=[]),
                dict(a=0, b=2, kind="identical-pixels", review="candidate", check=[]),
                dict(a=3, b=4, kind="identical-pixels", review="candidate", check=[]),
                dict(a=3, b=5, kind="identical-pixels", review="candidate", check=[]),
            ]
            kept, folded = fx.separate_boilerplate_logos(matches, items, files)
            self.assertEqual(len(folded), 0)
            self.assertEqual(len(kept), 4)

            # 3. Exhaustive spectrum.find() must NOT suppress a separate width-553 stretched segment
            # when an ordinary unstretched sequence segment already matched elsewhere on the same pair!
            rng3 = np.random.default_rng(314)
            x512 = np.arange(512, dtype=float)
            a_curve = rng3.normal(size=512) * 3.0
            b_curve = rng3.normal(size=512) * 3.0
            # Plant an exact 96-point ordinary segment at [20:116] AND a separate exact width-553 segment at [260:380].
            b_curve[20:116] = a_curve[20:116]
            b_stretched_553 = np.interp(np.linspace(0, 511, 553), np.arange(512), b_curve)
            a_curve[260:380] = b_stretched_553[280:400]
            items_sp = [
                dict(list(spectrum.series(x512, a_curve, "A", [], kind="vector", start=0, axis="page-points"))[0], file=0),
                dict(list(spectrum.series(x512, b_curve, "B", [], kind="vector", start=0, axis="page-points"))[0], file=1),
            ]
            stats = dict(lags_verified=0, graph_lags=0)
            fhits = spectrum.find(items_sp, stats, True, lambda i, j: i != j)
            self.assertTrue(any(h["kind"] == "sequence" for h in fhits), fhits)
            plotted = [h for h in fhits if h["kind"] == "plotted"]
            self.assertEqual(len(plotted), 1, fhits)
            self.assertGreater(plotted[0]["difference_correlation"], 0.99)
            self.assertGreater(plotted[0].get("stretch_ratio", 1.0), 1.05)

            # 4. Direct XLSX staging preserves automatic worksheet + spectrum extraction equivalence!
            raw_x = self.base / "direct_xlsx_in"
            raw_x.mkdir()
            cells = {(1, 1): ("string", "x"), (1, 2): ("string", "y")}
            for idx in range(100):
                cells[idx + 2, 1] = ("number", float(idx))
                cells[idx + 2, 2] = ("number", float(np.sin(idx * 0.2) * 10 + 20))
            biff8.write_xlsx([dict(name="Data", hidden=False, cells=cells)], raw_x / "run.xlsx")
            (raw_x / "papers.json").write_text(
                json.dumps({"files": [{"path": "run.xlsx", "sheet": "Data"}]}), encoding="utf8"
            )
            orig_kinds = sorted(o["kind"] for o in ingest.extract(raw_x / "run.xlsx", {"sheet": "Data"})["items"])
            st_x = self.base / "direct_xlsx_out"
            sc.stage_corpus(raw_x, st_x)
            st_cfg = json.loads((st_x / "staged/papers.json").read_text())["files"][0]
            staged_kinds = sorted(o["kind"] for o in ingest.extract(st_x / "staged" / st_cfg["path"], st_cfg)["items"])
            self.assertEqual(orig_kinds, ["spectrum", "worksheet"])
            self.assertEqual(staged_kinds, orig_kinds)
        finally:
            sys.path.pop(0)
