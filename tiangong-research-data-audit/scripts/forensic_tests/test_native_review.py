"""Blind preparation, reconciliation and metering without calling a model."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import cv2 as cv
import numpy as np
from test_workbooks import book

ENTRY = Path(__file__).resolve().parents[1] / "native_review.py"


class NativeReview(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.src = self.root / "src"
        self.src.mkdir()
        pixels = np.random.default_rng(88).integers(0, 255, (240, 340, 3), dtype=np.uint8)
        for file in ["p", "q"]:
            cv.imwrite(str(self.src / (file + ".png")), pixels)
        book(self.src / "data.xlsx", {"sheet": [["text", "=2+2", 1.20, 2.351, 4.5]]})
        self.out = self.root / "packet"

    def cli(self, *args, ok=True):
        p = subprocess.run(
            [sys.executable, "-B", str(ENTRY), *map(str, args)],
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(p.returncode == 0, ok, p.stderr)
        return p

    def test_source_only(self):
        self.cli("prepare", self.src, "--out", self.out)
        data = json.loads((self.out / "inventory.json").read_text())
        self.assertEqual(len(data["files"]), 3)
        self.assertNotIn("matches", str(data))
        cells = next(self.out.glob("*.jsonl")).read_text()
        self.assertIn("C1", cells)
        self.assertIn("2+2", cells)
        self.assertNotIn("42", cells)
        self.assertEqual(len(list(self.out.glob("*-view.png"))), 2)
        self.cli("prepare", self.src, "--out", self.out, ok=False)
        self.cli("prepare", self.src, "--out", self.src / "out", ok=False)

    def test_queue_source_binding(self):
        self.cli("prepare", self.src, "--out", self.out)
        dest = self.root / "scan"
        subprocess.run(
            [
                sys.executable,
                "-B",
                str(ENTRY.parent / "forensics.py"),
                str(self.src),
                "--out",
                str(dest),
            ],
            check=True,
            capture_output=True,
        )
        self.cli("queue", self.out, dest / "report.json", "--out", self.root / "second")
        q = json.loads((self.root / "second" / "queue.json").read_text())
        self.assertTrue(q["cards"])
        self.assertTrue(q["unmatched"])
        page = next(self.out.glob("*-view.png"))
        original = page.read_bytes()
        page.write_bytes(b"stale")
        self.cli("queue", self.out, dest / "report.json", "--out", self.root / "stale", ok=False)
        page.write_bytes(original)
        r = json.loads((dest / "report.json").read_text())
        r["files"][0]["sha256"] = "0" * 64
        (dest / "report.json").write_text(json.dumps(r))
        self.cli("queue", self.out, dest / "report.json", "--out", self.root / "wrong", ok=False)

    def test_token_accounting(self):
        log = self.root / "log"
        log.write_text(
            '{"type":"item.completed"}\n'
            + json.dumps(
                {
                    "type": "turn.completed",
                    "usage": dict(
                        input_tokens=180,
                        cached_input_tokens=40,
                        output_tokens=20,
                        reasoning_output_tokens=11,
                    ),
                }
            )
            + "\n"
        )
        row = json.loads(self.cli("usage", log).stdout)
        self.assertEqual(row["total"], 200)
        self.assertEqual(row["uncached_input"], 140)
        log.write_text('{"type":"turn.failed"}\n')
        self.cli("usage", log, ok=False)

    def test_disagree_and_preserve(self):
        candidate = self.root / "one.json"
        candidate.write_text(
            json.dumps(
                [
                    dict(
                        id="u1",
                        paper="P",
                        location="Fig. 1B/3D",
                        observation="similar",
                        status="retain",
                    )
                ]
            )
        )
        challenge = self.root / "two.json"
        rows = [
            dict(
                id="u1", status="exclude", test="matched arrows only", evidence="both label margins"
            )
        ]
        challenge.write_text(json.dumps(rows))
        self.cli("reconcile", candidate, challenge, "--out", self.out)
        r = json.loads((self.out / "adjudication.json").read_text())
        self.assertEqual(r["rows"][0]["status"], "disputed")
        self.assertEqual(r["first_sha256"], hashlib.sha256(candidate.read_bytes()).hexdigest())
        challenge.write_text("[]")
        self.cli("reconcile", candidate, challenge, "--out", self.root / "missing", ok=False)

    def test_partial_budget_does_not_hide_omissions(self):
        self.cli("prepare", self.src, "--out", self.out, "--cells", "1", "--max-views", "1")
        d = json.loads((self.out / "inventory.json").read_text())
        self.assertEqual(d["pages"], 1)
        self.assertEqual(d["cells"], 1)
        self.assertEqual(sum(o["usable"] for o in d["files"]), 2)
        self.assertIn("omitted", str(d))
        self.assertIn("view limit", str(d))

    def test_unknown_usage_is_not_zero(self):
        log = self.root / "unknown.jsonl"
        log.write_text(
            json.dumps(dict(type="turn.completed", usage=dict(input_tokens=11, output_tokens=1)))
            + "\n"
        )
        row = json.loads(self.cli("usage", log).stdout)
        self.assertIsNone(row["uncached_input"])
        self.cli("usage", log, log, ok=False)
