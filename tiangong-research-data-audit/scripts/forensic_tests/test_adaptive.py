"""Offline checks for local verification and evidence retention."""

import sys
import unittest
from pathlib import Path

import cv2 as cv
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adaptive import advance, route
from forensic import focus


class Adaptive(unittest.TestCase):
    def test_ledger(self):
        first = [
            dict(
                id="a",
                files=["F0001"],
                paper="P",
                location="Fig 2",
                observation="local match",
                status="retain",
                risk="material",
            ),
            dict(
                id="b",
                files=["F0002"],
                paper="P",
                location="Fig 3",
                observation="axis",
                status="unresolved",
                risk="routine",
            ),
        ]
        state = route(first, {"F0001", "F0002"}, "packet")
        self.assertEqual(state["next"], "D")
        nxt = advance(
            state, "D", [dict(id="a", status="retain", test="other patch", evidence="matches")]
        )
        self.assertEqual(nxt["next"], "E")
        self.assertEqual(len(nxt["ledger"]), 2)
        self.assertEqual(len(state["ledger"][0]["history"]), 1)
        with self.assertRaises(ValueError):
            advance(nxt, "E", [])
        end = advance(
            nxt, "E", [dict(id="a", status="exclude", test="overlay", evidence="same legend")]
        )
        self.assertEqual(end["ledger"][0]["status"], "disputed")
        self.assertEqual(end["next"], "review")
        self.assertEqual(len(end["ledger"][0]["history"]), 3)
        with self.assertRaises(ValueError):
            route(first + first, {"F0001", "F0002"}, "x")
        with self.assertRaises(ValueError):
            route(first, {"F0001"}, "x")

    def test_blot(self):
        rng = np.random.default_rng(21)
        a = np.clip(rng.normal(210, 1.5, (90, 460)), 0, 255).astype(np.uint8)
        for x in range(50, 455, 100):
            cv.ellipse(a, (x, 48), (30, 7), 0, 0, 360, 55, -1)
        self.assertFalse(focus.background(a))
        a[8:25, 235:420] += 12
        changes = focus.background(a)
        self.assertTrue(any(x["axis"] == "y" and abs(x["position"] - 25) < 3 for x in changes))

    def test_direct_strip(self):
        g = np.random.default_rng(8).integers(0, 255, (126, 360), dtype=np.uint8)
        a = g[:, :140]
        b = g[:, 119:259]
        self.assertTrue(focus.strip(a, b))
        self.assertFalse(focus.strip(a, np.flip(b, 1)))
        self.assertFalse(focus.strip(a, np.full_like(a, 120)))

    def test_numeric(self):
        x = np.array([1.6228761, 1.3319512, 1.5517864, 1.2837587, 1.11754, 1.279668])
        self.assertEqual(
            focus.numeric(x, x + np.array([0, 1, -1, 0, 4, -2]))["pattern"], "fractional"
        )
        self.assertEqual(focus.numeric(x, x[::-1])["pattern"], "permutation")
        self.assertIsNone(focus.numeric(x, x + 273.15))
        self.assertIsNone(focus.numeric(x, x / np.sqrt(3)))
        self.assertIsNone(focus.numeric(x, 100 - x))
        self.assertIsNone(focus.numeric(np.arange(8.0), np.arange(8.0) * 3))

    def test_trace_control(self):
        rng = np.random.default_rng(319)
        u = np.arange(380)
        p = sum(35 * np.exp(-(((u - j) / 6) ** 2)) for j in (50, 120, 250))
        x = p + rng.normal(size=len(u))
        self.assertFalse(focus.noise(x, p + rng.normal(size=len(u))))
        self.assertTrue(focus.noise(x, 1.5 * x + 11))

    def test_controls_and_limits(self):
        from adaptive import expected, summarize

        c = dict(
            a=dict(file="F0001", paper="Q", label="x", labels=["Temperature C"]),
            b=dict(file="F0002", paper="W", label="y", labels=["Temperature K"]),
            kind="numeric",
            id=9,
            review="candidate",
            test=dict(gain=1, offset=273.15),
            local_overlap=False,
            other_examples=0,
        )
        self.assertTrue(expected(c))
        q = dict(cards=[c])
        lines, miss = summarize(q, dict(observations=[], coverage=[]), 12)
        self.assertEqual((lines, miss), ([], 1))
        self.assertEqual(q["cards"][0]["review"], "candidate")
        c.update(test=dict(gain=1, offset=95))
        self.assertFalse(expected(c))

    def test_preview_includes_local_and_gap_despite_long_primary_queue(self):
        import json
        from copy import deepcopy

        from adaptive import summarize

        side = dict(file="F0001", paper="P", label="Sheet", cells="C1:C8")
        q = dict(
            cards=[
                dict(
                    a=side,
                    b=side,
                    id=i,
                    review="candidate",
                    kind="numeric",
                    test={},
                    other_examples=0,
                )
                for i in range(80)
            ]
        )
        sample = dict(kind="numbers", left=["F0001", "x", "B1:B7"], right=["F0002", "x", "A1:A7"])
        obs = [dict(sample, pattern="partial") for _ in range(50)]
        obs.extend([dict(sample, pattern="fractional"), dict(kind="grid", view="F0004@1")])
        d = dict(observations=obs, coverage=[dict(file="F0002", kind="run-limit")])
        original = deepcopy((q, d))
        lines, missed = summarize(q, d, 1400)
        shown = [json.loads(s) for s in lines]
        self.assertEqual({r[0] for r in shown}, {"C", "D", "gap"})
        self.assertTrue({1, 51, 52} <= {r[1] for r in shown if r[0] == "D"})
        self.assertEqual(len(shown) + missed, 133)
        self.assertEqual(len(set((r[0], r[1]) for r in shown)), len(shown))
        self.assertLessEqual(sum(len(s) + 1 for s in lines), 1400)
        self.assertEqual((q, d), original)
        self.assertEqual(summarize(q, d, 1400), (lines, missed))
        # The first warning cannot fit. A smaller sibling must get its
        # turn before the high-priority queue consumes the remaining budget.
        d["coverage"].insert(0, dict(d["coverage"][0], note="x" * 5000))
        lines, _ = summarize(q, d, 1400)
        head = [json.loads(line)[:2] for line in lines[:3]]
        self.assertIn(["gap", 2], head)

    def test_preview_can_skip_large_head_but_keep_small_warning(self):
        import json

        from adaptive import summarize

        gap = dict(kind="run-limit", file="F0001")
        d = dict(observations=[], coverage=[dict(gap, note="x" * 5000), gap])
        lines, missed = summarize(dict(cards=[]), d, 256)
        self.assertEqual([json.loads(s) for s in lines], [["gap", 2, gap]])
        self.assertEqual(missed, 1)

    def test_twenty_five_each_of_four_benign_families(self):
        rng = np.random.default_rng(94102)
        for _ in range(25):
            x = rng.uniform(2, 100, 30)
            self.assertIsNone(focus.numeric(x, x + 273.15))
            self.assertIsNone(focus.numeric(x, 100 - x))
            a, b = rng.integers(0, 240, (2, 110, 150), dtype=np.uint8)
            self.assertFalse(focus.strip(a, b))
            t = np.arange(430)
            common = sum(42 * np.exp(-(((t - k) / 5) ** 2)) for k in [27, 116, 300])
            x, y = common + rng.normal(size=(2, 430))
            self.assertFalse(focus.noise(x, y))

    def test_duplicate_forms_are_not_an_independent_challenge(self):
        from adaptive import append

        r = dict(
            id="a",
            paper="Q",
            files=["F0002"],
            location="A3:B55",
            observation="odd",
            status="retain",
            risk="cross",
        )
        s = route([r], {"F0002"}, "link")
        with self.assertRaises(ValueError):
            append(s, [dict(r, id="new")])
        with self.assertRaises(ValueError):
            advance(s, "E", [])
        u = advance(
            s, "D", [dict(id="a", test="control", status="retain", evidence="two conditions")]
        )
        v = advance(
            u, "E", [dict(id="a", test="fresh check", status="retain", evidence="shift confirmed")]
        )
        with self.assertRaises(ValueError):
            append(v, [r])
        w = append(v, [dict(r, id="new")])
        self.assertEqual(w["pending"], ["new"])
        self.assertEqual(len(w["ledger"][0]["history"]), 3)

    def test_gaps_and_blank_figures(self):
        a = np.full((300, 400, 3), 255, np.uint8)
        cv.rectangle(a, (40, 15), (380, 255), (0, 0, 0), 2)
        self.assertFalse(list(focus.inspect_view("F1", a, [])))
        z = np.random.default_rng(48).normal(size=320)
        z[80:280] = np.nan
        self.assertFalse(focus.noise(z[:120], z[::-1][:120]))

    def test_atlas_matches_view(self):
        import tempfile
        from adaptive import atlas

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            im = np.random.default_rng(982).integers(130, 205, (100, 220), dtype=np.uint8)
            cv.imwrite(str(base / "view.png"), im)
            meta = dict(files=[dict(id="F0001", views=[dict(page=1, path="view.png")])])
            item = dict(kind="flank", view="F0001@1", box=[8, 20, 155, 55])
            d = dict(observations=[item])
            atlas(base, meta, d, base)
            self.assertEqual(d["background_sheets"], 1)
            self.assertTrue((base / item["diagnostic"]).is_file())
            np.testing.assert_array_equal(cv.imread(str(base / "view.png"), 0), im)

    def test_tiled_rotation_requires_interior(self):
        rng = np.random.default_rng(140)
        entries = [rng.integers(35, 206, (120, 150), dtype=np.uint8) for _ in range(9)]

        def grid():
            a = np.full((366, 456), 255, dtype=np.uint8)
            for i, b in enumerate(entries):
                y = i // 3 * 122
                x = i % 3 * 152
                a[y : y + 120, x : x + 150] = b
            return a

        self.assertFalse(list(focus.grid_matches(grid())))
        entries[8] = np.rot90(entries[5], 2)
        matches = list(focus.grid_matches(grid()))
        self.assertTrue(any(r["turn_ccw"] == 180 for r in matches))

    def test_local_active_queue_fairness_and_capacity_redistribution(self):
        import json
        import tempfile
        from adaptive import local

        # 1 big workbook (250 runs) + 50 small workbooks (1 run each) -> all 300 runs inspected (zero wasted capacity).
        with tempfile.TemporaryDirectory() as tmp:
            pkt = Path(tmp)
            files = []
            # Big file F0001: 250 distinct 5-element runs (columns 1..250)
            lines = []
            for col_idx in range(1, 251):
                col_let = focus.letters(col_idx)
                for row_idx in range(1, 6):
                    lines.append(json.dumps(["S", f"{col_let}{row_idx}", "number", str(col_idx * 10 + row_idx + 0.123)]))
            (pkt / "F0001-cells.jsonl").write_text("\n".join(lines) + "\n", encoding="utf8")
            files.append(dict(id="F0001", usable=True, views=[], warnings=[], cells="F0001-cells.jsonl"))
            for k in range(2, 52):
                fid = f"F{k:04d}"
                slines = [
                    json.dumps(["S", f"A{r}", "number", str(k * 100 + r + 0.456)]) for r in range(1, 6)
                ]
                (pkt / f"{fid}-cells.jsonl").write_text("\n".join(slines) + "\n", encoding="utf8")
                files.append(dict(id=fid, usable=True, views=[], warnings=[], cells=f"{fid}-cells.jsonl"))
            res = local(pkt, dict(files=files), dict(cards=[]), set(), 10)
            self.assertEqual(res["numeric_runs"], 300)

    def test_local_bounded_memory_under_many_large_workbooks(self):
        import json
        import tempfile
        from unittest.mock import patch
        import adaptive
        from adaptive import local

        # 40 files x 25 runs each (20 cols + 5 rows = 1,000 total runs) under LOCAL_GLOBAL_CAP=200:
        # peak live vectors passed to number_hints MUST be bounded to 200 (5 per file, never 1,000!).
        with tempfile.TemporaryDirectory() as tmp:
            pkt = Path(tmp)
            files = []
            for k in range(1, 41):
                fid = f"F{k:04d}"
                lines = []
                for col_idx in range(1, 21):
                    col_let = focus.letters(col_idx)
                    for row_idx in range(1, 6):
                        lines.append(json.dumps(["S", f"{col_let}{row_idx}", "number", str(k * 1000 + col_idx * 10 + row_idx + 0.123)]))
                (pkt / f"{fid}-cells.jsonl").write_text("\n".join(lines) + "\n", encoding="utf8")
                files.append(dict(id=fid, usable=True, views=[], warnings=[], cells=f"{fid}-cells.jsonl"))
            peak_seen = []
            real_hints = focus.number_hints
            def spy_hints(vecs):
                peak_seen.append(len(vecs))
                return real_hints(vecs)
            with patch.object(adaptive, "LOCAL_GLOBAL_CAP", 200), patch.object(focus, "number_hints", side_effect=spy_hints):
                res = local(pkt, dict(files=files), dict(cards=[]), set(), 10)
            self.assertEqual(res["numeric_runs"], 200)
            self.assertEqual(peak_seen, [200])
            # All 40 files receive fair 5-run coverage and explicit vector-limit gaps.
            vlim_gaps = [g for g in res["coverage"] if g["kind"] == "vector-limit"]
            self.assertEqual(len(vlim_gaps), 40)
            self.assertTrue(all(g["kept"] == 5 for g in vlim_gaps))
