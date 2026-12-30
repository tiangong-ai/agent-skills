"""Offline stdlib tests for BIFF8 .xls parsing, corpus staging, static code audit,
text/citation screening, and adaptive ledger v2 merge/lint gates. All fixtures are synthetic.
"""

from __future__ import annotations

import base64
import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from forensic import biff8


def _biff_rec(opcode: int, payload: bytes) -> bytes:
    return struct.pack("<HH", opcode, len(payload)) + payload


def _biff_str16(text: str) -> bytes:
    raw = text.encode("latin-1")
    return struct.pack("<HB", len(raw), 0) + raw


def _biff_str8(text: str) -> bytes:
    raw = text.encode("latin-1")
    return struct.pack("<BB", len(raw), 0) + raw


def build_minimal_xls(
    rows: list[list[tuple[str, object]]],
    *,
    sheet_name: str = "Data",
    include_macro_storage: bool = False,
    include_filepass: bool = False,
    sheet_type: int = 0x00,
    split_sst_continue: bool = False,
) -> bytes:
    """Build a valid minimal OLE2/CFBF + BIFF8 .xls binary for offline unit tests."""
    sst_list: list[str] = []
    sst_index: dict[str, int] = {}
    for row in rows:
        for kind, val in row:
            if kind == "string" and str(val) not in sst_index:
                sst_index[str(val)] = len(sst_list)
                sst_list.append(str(val))

    ws_parts = [_biff_rec(0x0809, struct.pack("<HHHHHHHH", 0x0600, 0x0010, 0, 0, 0, 0, 0, 0))]
    for r, row in enumerate(rows):
        for c, (kind, val) in enumerate(row):
            xf = 1 if kind == "date" else 0
            if kind in ("number", "date"):
                ws_parts.append(_biff_rec(0x0203, struct.pack("<HHHd", r, c, xf, float(val))))
            elif kind == "rk_int":
                rk = (int(val) << 2) | 2
                ws_parts.append(_biff_rec(0x027E, struct.pack("<HHHI", r, c, xf, rk & 0xFFFFFFFF)))
            elif kind == "string":
                ws_parts.append(_biff_rec(0x00FD, struct.pack("<HHHI", r, c, 0, sst_index[str(val)])))
            elif kind == "formula":
                ws_parts.append(_biff_rec(0x0006, struct.pack("<HHHdH", r, c, 0, 999.0, 0)))
    ws_parts.append(_biff_rec(0x000A, b""))
    ws_stream = b"".join(ws_parts)

    g_head = [_biff_rec(0x0809, struct.pack("<HHHHHHHH", 0x0600, 0x0005, 0, 0, 0, 0, 0, 0))]
    if include_filepass:
        g_head.append(_biff_rec(0x002F, b"\x00\x00"))
    g_head.append(_biff_rec(0x00E0, struct.pack("<HH", 0, 0) + b"\x00" * 16))
    g_head.append(_biff_rec(0x00E0, struct.pack("<HH", 0, 22) + b"\x00" * 16))
    bs_idx = len(g_head)
    g_head.append(_biff_rec(0x0085, struct.pack("<IBB", 0, 0, sheet_type) + _biff_str8(sheet_name)))

    if sst_list:
        if split_sst_continue and len(sst_list[0]) >= 4:
            first = sst_list[0]
            raw = first.encode("latin-1")
            split = len(raw) // 2
            p1 = struct.pack("<II", len(sst_list), len(sst_list)) + struct.pack("<HB", len(raw), 0) + raw[:split]
            p2 = b"\x00" + raw[split:] + b"".join(_biff_str16(s) for s in sst_list[1:])
            g_head.append(_biff_rec(0x00FC, p1))
            g_head.append(_biff_rec(0x003C, p2))
        else:
            payload = struct.pack("<II", len(sst_list), len(sst_list)) + b"".join(
                _biff_str16(s) for s in sst_list
            )
            g_head.append(_biff_rec(0x00FC, payload))
    g_head.append(_biff_rec(0x000A, b""))

    ws_offset = sum(len(p) for p in g_head)
    g_head[bs_idx] = _biff_rec(
        0x0085, struct.pack("<IBB", ws_offset, 0, sheet_type) + _biff_str8(sheet_name)
    )
    wb_stream = b"".join(g_head) + ws_stream
    if len(wb_stream) < 4096:
        wb_stream += b"\x00" * (4096 - len(wb_stream))

    sec_size = 512
    wb_secs = (len(wb_stream) + sec_size - 1) // sec_size
    wb_padded = wb_stream.ljust(wb_secs * sec_size, b"\x00")

    fat = [biff8.FREESECT] * 128
    fat[0] = biff8.FATSECT
    fat[1] = biff8.ENDOFCHAIN
    for i in range(wb_secs):
        sec_id = 2 + i
        fat[sec_id] = (sec_id + 1) if i + 1 < wb_secs else biff8.ENDOFCHAIN
    fat_bytes = struct.pack("<128I", *fat)

    def dir_entry(name: str, obj_type: int, start_sec: int, size: int) -> bytes:
        enc = (name + "\x00").encode("utf-16le")
        buf = bytearray(128)
        buf[: len(enc)] = enc
        struct.pack_into("<H", buf, 64, len(enc))
        buf[66] = obj_type
        buf[67] = 1
        struct.pack_into("<III", buf, 68, biff8.FREESECT, biff8.FREESECT, biff8.FREESECT)
        struct.pack_into("<I", buf, 116, start_sec)
        struct.pack_into("<Q", buf, 120, size)
        return bytes(buf)

    entries = [
        dir_entry("Root Entry", 5, biff8.ENDOFCHAIN, 0),
        dir_entry("Workbook", 2, 2, len(wb_stream)),
    ]
    if include_macro_storage:
        entries.append(dir_entry("_VBA_PROJECT_CUR", 1, biff8.ENDOFCHAIN, 0))
    dir_bytes = b"".join(entries).ljust(sec_size, b"\x00")

    header = bytearray(sec_size)
    header[:8] = biff8.CFBF_MAGIC
    struct.pack_into("<HH", header, 24, 0x003E, 0x0003)
    struct.pack_into("<H", header, 28, 0xFFFE)
    struct.pack_into("<HH", header, 30, 9, 6)
    struct.pack_into("<I", header, 44, 1)
    struct.pack_into("<I", header, 48, 1)
    struct.pack_into("<I", header, 56, 4096)
    struct.pack_into("<I", header, 60, biff8.ENDOFCHAIN)
    struct.pack_into("<I", header, 64, 0)
    struct.pack_into("<I", header, 68, biff8.ENDOFCHAIN)
    struct.pack_into("<I", header, 72, 0)
    difat = [0] + [biff8.FREESECT] * 108
    struct.pack_into("<109I", header, 76, *difat)

    return bytes(header) + fat_bytes + dir_bytes + wb_padded


def build_minimal_docx(
    path: Path,
    tables: list[list[list[str]]],
    media: dict[str, bytes] | None = None,
    macro: bool = False,
    body_text: str = "Supplementary material text.",
):
    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    tbl_xml = []
    for grid in tables:
        tr_xml = []
        for row in grid:
            tc_xml = [f"<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>" for cell in row]
            tr_xml.append(f"<w:tr>{''.join(tc_xml)}</w:tr>")
        tbl_xml.append(f"<w:tbl>{''.join(tr_xml)}</w:tbl>")
    doc_xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:document xmlns:w="{w_ns}"><w:body>'
        f"<w:p><w:r><w:t>{body_text}</w:t></w:r></w:p>"
        f"{''.join(tbl_xml)}"
        f"</w:body></w:document>"
    )
    with ZipFile(path, "w") as z:
        z.writestr("word/document.xml", doc_xml)
        for name, blob in (media or {}).items():
            z.writestr(f"word/media/{name}", blob)
        if macro:
            z.writestr("word/vbaProject.bin", b"macro-bytes")


TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class NewToolsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_biff8_read_xml_sanitization_and_official_macro_types(self):
        xls_path = self.root / "sample.xls"
        # Include vertical tab (\x0b) inside a label to verify XML-illegal control char stripping.
        xls_bytes = build_minimal_xls(
            [
                [("string", "Time\x0bstamp"), ("string", "Conductivity"), ("string", "Calc")],
                [("date", 45000.0), ("number", 12.125), ("formula", None)],
                [("date", 45000.5), ("rk_int", 42), ("number", 3.5)],
            ],
            split_sst_continue=True,
        )
        xls_path.write_bytes(xls_bytes)
        before = hashlib.sha256(xls_bytes).hexdigest()
        parsed = biff8.read_xls(xls_path)
        self.assertEqual(hashlib.sha256(xls_path.read_bytes()).hexdigest(), before)
        sh = parsed["sheets"][0]
        self.assertEqual(sh["formulas"], 1)
        self.assertNotIn((2, 3), sh["cells"])

        out_xlsx = self.root / "out.xlsx"
        biff8.write_xlsx(parsed["sheets"], out_xlsx, datemode=parsed["datemode"])
        with ZipFile(out_xlsx) as z:
            ws_xml = z.read("xl/worksheets/sheet1.xml")
            self.assertNotIn(b"\x0b", ws_xml)
            self.assertIn(b's="1"', ws_xml)

        # Official MS-XLS BoundSheet8 dt macro sheet (0x01) and VB module (0x06) must be rejected.
        for label, kwargs in [
            ("macro_storage", dict(include_macro_storage=True)),
            ("filepass", dict(include_filepass=True)),
            ("xl4_macro_dt01", dict(sheet_type=0x01)),
            ("vba_module_dt06", dict(sheet_type=0x06)),
        ]:
            bad = self.root / f"{label}.xls"
            bad.write_bytes(build_minimal_xls([[("number", 1.0)]], **kwargs))
            with self.assertRaises(ValueError, msg=label):
                biff8.read_xls(bad)

    def test_stage_corpus_manifest_preservation_docx_commas_and_no_disclosure_injection(self):
        raw = self.root / "raw"
        raw.mkdir()
        xls_bytes = build_minimal_xls(
            [
                [("string", "Time"), ("string", "Value")],
                [("date", 45001.0), ("number", 1.25)],
                [("date", 45002.0), ("number", 2.5)],
            ]
        )
        (raw / "only.xls").write_bytes(xls_bytes)
        (raw / "unlisted.csv").write_text("x,y\n1,2\n", encoding="utf8")
        # Authorized manifest lists ONLY only.xls with explicit paper, version, and sheet selector.
        (raw / "papers.json").write_text(
            json.dumps(
                {
                    "files": [
                        {
                            "path": "only.xls",
                            "paper": "AUTH-P1",
                            "version": "v2",
                            "sheet": "Data",
                        }
                    ]
                }
            ),
            encoding="utf8",
        )
        out = self.root / "stage_manifest"
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "stage_corpus.py"), str(raw), "--out", str(out)],
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        staged_papers = json.loads((out / "staged/papers.json").read_text())["files"]
        # Must NOT include unlisted.csv or papers.json itself!
        self.assertEqual(len(staged_papers), 1)
        self.assertEqual(staged_papers[0]["paper"], "AUTH-P1")
        self.assertEqual(staged_papers[0]["version"], "v2")
        self.assertEqual(staged_papers[0]["sheet"], "Data")
        # Must NOT inject fake author disclosure (which would downgrade candidates to context).
        self.assertNotIn("disclosure", staged_papers[0])

        # Verify DOCX table preserves blank rows and never mangles European decimals like '1,25' or '0,125'.
        docx_dir = self.root / "docx_only"
        docx_dir.mkdir()
        build_minimal_docx(
            docx_dir / "P02_SI.docx",
            tables=[
                [
                    ["Sample", "EU_Dec", "US_Thou", "Plain"],
                    ["S1", "1,25", "1,234.5", "2.2"],
                    ["", "", "", ""],  # blank separator row MUST be preserved!
                    ["S2", "0,125", "1,2,3", "4.4"],
                ]
            ],
            media={"fig1.png": TINY_PNG},
        )
        out2 = self.root / "stage_docx"
        proc2 = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "stage_corpus.py"), str(docx_dir), "--out", str(out2)],
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        wb_file = next((out2 / "staged").glob("*_tables.xlsx"))
        with ZipFile(wb_file) as z:
            ws = z.read("xl/worksheets/sheet1.xml").decode()
        # '1,25', '0,125', and '1,2,3' must remain strings (NOT 125 or 123); row 4 stays r="4" (not shifted to r="3").
        self.assertIn("<t>1,25</t>", ws)
        self.assertIn("<t>0,125</t>", ws)
        self.assertIn("<t>1,2,3</t>", ws)
        self.assertIn("<v>1234.5</v>", ws)
        self.assertIn('<row r="4">', ws)

    def test_static_code_audit_exact_cell_lines_collision_free_figs_and_no_false_positives(self):
        code_dir = self.root / "code"
        (code_dir / "sub_a").mkdir(parents=True)
        (code_dir / "sub_b").mkdir(parents=True)
        sentinel = self.root / "should_not_exist.txt"

        def make_nb(cells):
            return json.dumps({"cells": cells, "metadata": {}, "nbformat": 4, "nbformat_minor": 5})

        (code_dir / "sub_a" / "analysis.ipynb").write_text(
            make_nb(
                [
                    {
                        "cell_type": "code",
                        "source": [f"open({str(sentinel)!r}, 'w').write('NO')\n", "x = 1\n"],
                        "outputs": [
                            {
                                "output_type": "display_data",
                                "data": {"image/png": base64.b64encode(TINY_PNG).decode()},
                            }
                        ],
                    },
                    {
                        "cell_type": "code",
                        "source": [
                            "top_features = feat_df.sort_values('imp', ascending=True).head(10)\n",
                            "df = df.dropna(thresh=40)\n",
                        ],
                        "outputs": [],
                    },
                    {
                        "cell_type": "code",
                        "source": ["def broken_cell(:\n"],  # syntax error must NOT blind cell 1!
                        "outputs": [],
                    },
                ]
            ),
            encoding="utf8",
        )
        # Same filename in another folder must NOT overwrite extracted PNG.
        (code_dir / "sub_b" / "analysis.ipynb").write_text(
            make_nb(
                [
                    {
                        "cell_type": "code",
                        "source": ["y = 2\n"],
                        "outputs": [
                            {
                                "output_type": "display_data",
                                "data": {"image/png": base64.b64encode(TINY_PNG + b"\x00").decode()},
                            }
                        ],
                    }
                ]
            ),
            encoding="utf8",
        )
        # False-positive controls: .tail(10), argsort()[-3:], and StandardScaler() constructor before split.
        (code_dir / "clean_ml.py").write_text(
            "from sklearn.preprocessing import StandardScaler\n"
            "from sklearn.model_selection import train_test_split\n"
            "scaler = StandardScaler()\n"
            "X_tr, X_te = train_test_split(X, random_state=42)\n"
            "X_tr_s = scaler.fit_transform(X_tr)\n"
            "top_df = df.sort_values('imp', ascending=True).tail(10)\n"
            "top_idx = np.argsort(scores)[-3:]\n",
            encoding="utf8",
        )

        out = self.root / "code_audit"
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "static_code_audit.py"), str(code_dir), "--out", str(out)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(sentinel.exists())
        report = json.loads((out / "audit.json").read_text())
        self.assertEqual(report["extracted_figures"], 2)
        # Two distinct PNG files with intact matching hashes.
        fig_paths = [fig["path"] for rec in report["files"] for fig in rec["extracted_figures"]]
        self.assertEqual(len(set(fig_paths)), 2)
        for rec in report["files"]:
            for fig in rec["extracted_figures"]:
                actual = hashlib.sha256((out / fig["path"]).read_bytes()).hexdigest()
                self.assertEqual(actual, fig["sha256"])

        # Exact cell/line attribution despite cell 2 having a syntax error!
        inv = [
            f
            for f in report["findings"]
            if f["file"] == "sub_a/analysis.ipynb" and f["kind"] == "sort_slice_inversion"
        ]
        self.assertEqual(len(inv), 1)
        self.assertEqual((inv[0]["cell"], inv[0]["cell_line"]), (1, 1))
        # Clean ML file must have ZERO high-severity false positives.
        clean_high = [
            f
            for f in report["findings"]
            if f["file"] == "clean_ml.py" and f["severity"] == "high"
        ]
        self.assertEqual(clean_high, [])

    def test_text_overlap_subdirs_docx_tables_header_safety_and_strict_citation_gate(self):
        corpus = self.root / "docs"
        (corpus / "A").mkdir(parents=True)
        (corpus / "B").mkdir(parents=True)
        shared_para = (
            "The catalytic membrane reactor operated continuously under constant permeate flux "
            "and controlled transmembrane pressure across all experimental cycles in triplicate."
        )
        refs_exact = "\n".join(
            f"[{i}] Smith A, Liu B. Water study {i}. Env Sci 202{i % 5}." for i in range(1, 11)
        )
        refs_author_year = "\n".join(
            f"Smith, A., Liu, B. (202{i % 5}). Water process study number {i} in municipal systems. Env Sci."
            for i in range(1, 8)
        )
        # Identical basenames in different subdirs (A/main.txt vs B/main.txt) must be distinct papers!
        (corpus / "A" / "main.txt").write_text(
            f"Intro\n{shared_para} See [1-10].\nRow 14.82 0.943 287.4 0.0182\n\nReferences\n{refs_exact}\n",
            encoding="utf8",
        )
        # B/main.txt has numbered refs WITHOUT inline citations -> MUST block percentage!
        (corpus / "B" / "main.txt").write_text(
            f"Methods\n{shared_para}\nRow 14.82 0.943 287.4 0.0182\n\nReferences\n{refs_exact}\n",
            encoding="utf8",
        )
        # Author-year file MUST also keep exact percentage blocked!
        (corpus / "C_ay.txt").write_text(
            f"Body mentions (Smith et al., 2021).\n\nReferences\n{refs_author_year}\n",
            encoding="utf8",
        )
        # DOCX table with 4 numeric cells in one row MUST match A/main.txt numeric 4-tuple!
        build_minimal_docx(
            corpus / "D_si.docx",
            tables=[[["Sample", "C1", "C2", "C3", "C4"], ["Row", "14.82", "0.943", "287.4", "0.0182"]]],
        )
        out = self.root / "text_out"
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPTS / "text_overlap.py"),
                str(corpus),
                "--out",
                str(out),
                "--authors",
                "Smith,Liu",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        res = json.loads((out / "overlap_report.json").read_text())
        self.assertEqual(len(res["text_overlap_pairs"]), 1)
        # Both A/main <-> B/main and DOCX table row matches are captured.
        self.assertTrue(any("D_si.docx" in (p["path_a"], p["path_b"]) for p in res["numeric_row_pairs"]))
        by_path = {d["path"]: d["references"] for d in res["documents"]}
        self.assertTrue(by_path["A/main.txt"]["coverage_ok"])
        self.assertEqual(by_path["A/main.txt"]["author_match_share"], 1.0)
        # Missing inline denominator blocks B/main.txt; author-year blocks C_ay.txt.
        self.assertFalse(by_path["B/main.txt"]["coverage_ok"])
        self.assertIsNone(by_path["B/main.txt"]["author_match_share"])
        self.assertFalse(by_path["C_ay.txt"]["coverage_ok"])
        self.assertIsNone(by_path["C_ay.txt"]["author_match_share"])

    def test_adaptive_blocking_lint_namespace_merge_and_fact_preservation(self):
        import adaptive

        # 1. C=exclude -> D=retain(mechA, recomputed=10) -> E=retain(mechB, recomputed=20)
        # Must preserve BOTH mechanisms AND both stages' recomputed numbers in fact_lock!
        c_rows = [
            dict(
                id="m1",
                files=["F0001"],
                paper="P1",
                location="Table 2",
                observation="ratio shift",
                status="exclude",
                evidence="initial note",
                risk="material",
                facts=dict(
                    file_id="F0001",
                    printed={"slope": 3.5},
                    sample_scope={"raw": 29},
                    interval_kind="monte_carlo_sample",
                ),
            )
        ]
        # Reject unbound file_id in facts!
        bad_fact = [dict(c_rows[0], facts=dict(file_id="F9999"))]
        with self.assertRaises(ValueError):
            adaptive.route(bad_fact, {"F0001", "F9999"}, "pkt1")

        s_c = adaptive.route(c_rows, {"F0001"}, "pkt1_aaaaaaaa")
        s_d = adaptive.advance(
            s_c,
            "D",
            [
                dict(
                    id="m1",
                    test="drop run 2",
                    evidence="ratio varies",
                    status="retain",
                    mechanism="drop_run2_2.8",
                    facts=dict(recomputed={"slope": 3.49}, sample_scope={"filtered": 27}),
                )
            ],
        )
        s_e = adaptive.advance(
            s_d,
            "E",
            [
                dict(
                    id="m1",
                    test="drop run 1",
                    evidence="constant 3.5x",
                    status="retain",
                    mechanism="drop_run1_1.4",
                    facts=dict(recomputed={"slope": 3.50}),
                )
            ],
        )
        self.assertEqual(s_e["ledger"][0]["competing_mechanisms"], ["drop_run2_2.8", "drop_run1_1.4"])
        self.assertTrue(s_e["ledger"][0]["mechanism_conflict"])
        locks = adaptive.fact_lock(s_e)
        self.assertEqual(locks[0]["sample_scope"], {"raw": 29, "filtered": 27})
        self.assertTrue(locks[0]["numerical_disagreement"])
        self.assertEqual(len(locks[0]["stage_facts"]), 3)

        # 2. Merge two DIFFERENT packets that both use F0001 -> must namespace file IDs!
        b1, b2, merged = self.root / "b1", self.root / "b2", self.root / "merged"
        b1.mkdir()
        b2.mkdir()
        adaptive.save(s_e, b1)
        s2_c = adaptive.route(
            [
                dict(
                    id="m2",
                    files=["F0001"],
                    paper="P2",
                    location="Fig 1",
                    observation="ok",
                    status="exclude",
                    risk="routine",
                    evidence="verified clean",
                )
            ],
            {"F0001"},
            "pkt2_bbbbbbbb",
        )
        adaptive.save(s2_c, b2)
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPTS / "adaptive.py"),
                "merge",
                str(b1 / "ledger.json"),
                str(b2 / "ledger.json"),
                "--out",
                str(merged),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        m_state = json.loads((merged / "ledger.json").read_text())
        self.assertEqual(len(m_state["files"]), 2)
        self.assertTrue(all(":" in fid for fid in m_state["files"]))
        # append() on a merged schema-2 ledger must preserve schema=2 and bindings!
        appended = adaptive.append(
            m_state,
            [
                dict(
                    id="m3",
                    files=[m_state["files"][0]],
                    paper="P1",
                    location="Fig 2",
                    observation="extra",
                    status="exclude",
                    risk="routine",
                    evidence="clean",
                )
            ],
        )
        self.assertEqual(appended["schema"], 2)
        self.assertIn("bindings", appended)

        # 3. Blocking numerical-only lint checks (zero jargon, pure numerical/mechanism errors!)
        # 3a. Un-negated exact-bound wording on MC claim MUST FAIL.
        r1 = adaptive.lint_report("P1 Table 2 印刷 3.5，过滤后 27，drop_run2_2.8 与 drop_run1_1.4，精确区间 [0.92, 0.94]。", m_state)
        self.assertFalse(r1["passed"])
        self.assertIn("monte_carlo_mislabeled_exact", {i["kind"] for i in r1["blocking_ledger_issues"]})

        # 3b. Omitted competing mechanism MUST FAIL.
        r2 = adaptive.lint_report("P1 Table 2 印刷 3.5，原始 29 过滤后 27，抽样验证区间（非严格边界）。", m_state)
        self.assertFalse(r2["passed"])
        self.assertIn("omitted_competing_mechanism", {i["kind"] for i in r2["blocking_ledger_issues"]})

        # 3c. Citing raw=29 without filtered=27 MUST FAIL.
        r3 = adaptive.lint_report("P1 Table 2 印刷 3.5，共 29 省，drop_run2_2.8 与 drop_run1_1.4，抽样验证区间（非严格边界）。", m_state)
        self.assertFalse(r3["passed"])
        self.assertIn("sample_scope_filtered_omitted", {i["kind"] for i in r3["blocking_ledger_issues"]})

        # 3d. Altered printed value (999 instead of 3.5) MUST FAIL.
        r4 = adaptive.lint_report("P1 Table 2 原文为 999，共 29 过滤后 27，drop_run2_2.8 与 drop_run1_1.4，抽样验证区间（非严格边界）。", m_state)
        self.assertFalse(r4["passed"])
        self.assertIn("locked_printed_value_missing", {i["kind"] for i in r4["blocking_ledger_issues"]})

        # 3e. Legitimate experimental "阴性对照菌株" + negated "非严格边界" + all locked facts MUST PASS!
        r5 = adaptive.lint_report(
            "实验含阴性对照菌株。P1 Table 2 印刷值 3.5，原始 29 省过滤后 27 省；并列保留 drop_run2_2.8 与 drop_run1_1.4；抽样验证区间（非严格边界）[0.92, 0.94]。",
            m_state,
        )
        self.assertTrue(r5["passed"], r5)
        self.assertEqual(r5["blocking_ledger_issues"], [])

        # 4. Stoichiometric expected() must NOT false-trigger on "Total wt%" or "Density %".
        self.assertEqual(
            adaptive.expected(
                dict(a=dict(labels=["Total wt%"]), b=dict(labels=["Mass wt%"]), test=dict(gain=1.8895, offset=0.0))
            ),
            "",
        )
        self.assertEqual(
            adaptive.expected(
                dict(a=dict(labels=["Density %"]), b=dict(labels=["Porosity %"]), test=dict(gain=2.1393, offset=0.0))
            ),
            "",
        )
        self.assertIn(
            "Al2O3/Al",
            adaptive.expected(
                dict(a=dict(labels=["Al wt%"]), b=dict(labels=["Al2O3 wt%"]), test=dict(gain=1.8895, offset=0.0))
            ),
        )

    def test_review2_regressions_stdlib(self):
        import adaptive
        import stage_corpus as sc
        import static_code_audit as sca
        import text_overlap as to
        from unittest.mock import patch

        # 1. biff8.write_xlsx emits standard OOXML package parts ([Content_Types].xml, _rels/.rels, styles rel).
        xls_path = self.root / "ooxml_check.xls"
        xls_path.write_bytes(
            build_minimal_xls(
                [
                    [("string", "energy"), ("string", "counts")],
                    [("number", 100.0), ("number", 12.5)],
                    [("number", 101.0), ("number", 15.0)],
                ],
                sheet_name="Data",
            )
        )
        parsed = biff8.read_xls(xls_path)
        out_xlsx = self.root / "ooxml_check.xlsx"
        biff8.write_xlsx(parsed["sheets"], out_xlsx, datemode=parsed["datemode"])
        with ZipFile(out_xlsx) as z:
            names = set(z.namelist())
            self.assertTrue({"[Content_Types].xml", "_rels/.rels", "xl/workbook.xml", "xl/_rels/workbook.xml.rels", "xl/styles.xml"} <= names)
            self.assertIn("styles.xml", z.read("xl/_rels/workbook.xml.rels").decode())
            self.assertIn("spreadsheetml.sheet.main+xml", z.read("[Content_Types].xml").decode())

        # 2. stage_corpus preserves spectrum/table selectors & compare_to on .xls, and keeps distinct relative-path paper IDs.
        raw = self.root / "xls_sel"
        (raw / "papers").mkdir(parents=True)
        (raw / "papers" / "spec.xls").write_bytes(xls_path.read_bytes())
        (raw / "papers" / "source.csv").write_text("energy,counts\n100,12.5\n101,15.0\n", encoding="utf8")
        (raw / "papers" / "A.txt").write_text("x y\n1 2\n", encoding="utf8")
        (raw / "papers" / "B.txt").write_text("x y\n3 4\n", encoding="utf8")
        (raw / "papers.json").write_text(
            json.dumps(
                {
                    "files": [
                        {
                            "path": "papers/spec.xls",
                            "kind": "spectrum",
                            "sheet": "Data",
                            "x": "energy",
                            "columns": ["counts"],
                            "compare_to": "papers/source.csv",
                        },
                        {"path": "papers/source.csv", "kind": "spectrum", "x": "energy", "columns": ["counts"]},
                        {"path": "papers/A.txt"},
                        {"path": "papers/B.txt"},
                    ]
                }
            ),
            encoding="utf8",
        )
        st_out = self.root / "xls_sel_out"
        sc.stage_corpus(raw, st_out)
        st_files = json.loads((st_out / "staged/papers.json").read_text())["files"]
        by_label = {f["label"]: f for f in st_files}
        spec_entry = by_label["spec.xls"]
        src_entry = by_label["source.csv"]
        self.assertEqual(spec_entry["kind"], "spectrum")
        self.assertEqual(spec_entry["sheet"], "Data")
        self.assertEqual(spec_entry["x"], "energy")
        self.assertEqual(spec_entry["columns"], ["counts"])
        self.assertEqual(spec_entry["compare_to"], src_entry["path"])
        # Distinct relative paths in same directory MUST NOT collapse to paper="papers"!
        self.assertEqual(by_label["A.txt"]["paper"], "papers/A.txt")
        self.assertEqual(by_label["B.txt"]["paper"], "papers/B.txt")

        # 3. stage_corpus image headers: JPEG 0xFF padding, BMP core header (12B), and multipage TIFF rejection.
        jpg_padded = (
            b"\xff\xd8"
            + b"\xff\xff\xff\xc0"  # repeated 0xFF fill bytes before SOF0
            + struct.pack(">HBHHB", 11, 8, 5000, 6500, 1)
            + b"\x00\x00\x00"
            + b"\xff\xd9"
        )
        self.assertEqual(sc.image_dimensions(jpg_padded, ".jpg"), (6500, 5000))
        bmp_core = b"BM" + struct.pack("<IHHI", 26, 0, 0, 26) + struct.pack("<IHHHH", 12, 6000, 6000, 1, 24)
        self.assertEqual(sc.image_dimensions(bmp_core, ".bmp"), (6000, 6000))
        # Minimal 2-IFD classic TIFF (next_ifd_off != 0) must be detected as multipage and skipped.
        tif_ifd1 = struct.pack("<H", 2) + struct.pack("<HHII", 256, 4, 1, 64) + struct.pack("<HHII", 257, 4, 1, 64) + struct.pack("<I", 40)
        tif_ifd2 = struct.pack("<H", 2) + struct.pack("<HHII", 256, 4, 1, 64) + struct.pack("<HHII", 257, 4, 1, 64) + struct.pack("<I", 0)
        tif_multi = b"II" + struct.pack("<HI", 42, 8) + tif_ifd1 + tif_ifd2
        self.assertEqual(sc._tiff_info(tif_multi), ((64, 64), True))
        tif_dir = self.root / "tif_in"
        tif_dir.mkdir()
        (tif_dir / "multi.tif").write_bytes(tif_multi)
        tif_out = self.root / "tif_out"
        tif_res = sc.stage_corpus(tif_dir, tif_out)
        self.assertEqual(tif_res["staged_files"], 0)
        self.assertEqual(tif_res["skipped_files"], 1)
        self.assertIn("multipage TIFF", tif_res["skipped"][0]["reason"])

        # 4. adaptive.py claim-scoped lint_report, signed decimals, whole-token mechs, CJK jargon,
        # D/E retain_disputed_mechanism precedence, nested merge, and expected() stoichiometry guards.
        c_alpha = [
            dict(
                id="a1",
                files=["F0001"],
                paper="Alpha",
                location="Table 2",
                observation="slope shift",
                status="exclude",
                evidence="initial",
                risk="material",
                facts=dict(
                    file_id="F0001",
                    printed={"v": 3.5},
                    sample_scope={"raw": 29},
                    interval_kind="monte_carlo_sample",
                ),
            )
        ]
        sa_c = adaptive.route(c_alpha, {"F0001"}, "aaaa1111_pktA")
        sa_d = adaptive.advance(
            sa_c,
            "D",
            [dict(id="a1", test="t1", evidence="e1", status="retain", mechanism="run1", facts=dict(sample_scope={"filtered": 27}))],
        )
        sa_e = adaptive.advance(
            sa_d,
            "E",
            [dict(id="a1", test="t2", evidence="e2", status="retain", mechanism="run10")],
        )
        # C=exclude, D=retain/run1, E=retain/run10 MUST yield retain_disputed_mechanism + prior_stage_conflict!
        self.assertEqual(sa_e["ledger"][0]["status"], "retain_disputed_mechanism")
        self.assertTrue(sa_e["ledger"][0].get("prior_stage_conflict"))

        # Alpha wrong + Beta right MUST FAIL (claim-scoped)!
        res_cross = adaptive.lint_report(
            "Alpha Table 2 printed 999 (raw 29), run1 and run10.\nBeta Table 2 printed 3.5 from 27 patients.",
            sa_e,
        )
        self.assertFalse(res_cross["passed"])
        kinds_cross = {i["kind"] for i in res_cross["blocking_ledger_issues"]}
        self.assertIn("locked_printed_value_missing", kinds_cross)
        self.assertIn("sample_scope_filtered_omitted", kinds_cross)

        # Sign error (-3.5 instead of 3.5) MUST FAIL; 3.5. and 3.50 MUST PASS.
        res_sign = adaptive.lint_report("Alpha Table 2 printed -3.5 (raw 29, filtered 27), run1 and run10.", sa_e)
        self.assertFalse(res_sign["passed"])
        self.assertIn("locked_printed_value_missing", {i["kind"] for i in res_sign["blocking_ledger_issues"]})
        res_fmt = adaptive.lint_report("Alpha Table 2 printed 3.50. Raw 29, filtered 27; run1 and run10.", sa_e)
        self.assertTrue(res_fmt["passed"], res_fmt)

        # Substring mechanism 'run10' MUST NOT satisfy 'run1'!
        res_mech = adaptive.lint_report("Alpha Table 2 printed 3.5 (raw 29, filtered 27), only run10.", sa_e)
        self.assertFalse(res_mech["passed"])
        self.assertIn("omitted_competing_mechanism", {i["kind"] for i in res_mech["blocking_ledger_issues"]})

        # '严格最坏界' MUST FAIL for MC claim, while Beta's 'exact bound' MUST NOT block Alpha!
        res_mc_bad = adaptive.lint_report("Alpha Table 2 printed 3.5 (29->27), run1 vs run10, 严格最坏界 [0.9, 0.95].", sa_e)
        self.assertFalse(res_mc_bad["passed"])
        self.assertIn("monte_carlo_mislabeled_exact", {i["kind"] for i in res_mc_bad["blocking_ledger_issues"]})
        res_mixed = adaptive.lint_report(
            "Alpha Table 2 printed 3.5 (raw 29, filtered 27), run1 and run10, Monte Carlo sample [0.9, 0.95].\n"
            "Beta Table 2 enumerated exact bound [0.1, 0.2].",
            sa_e,
        )
        self.assertTrue(res_mixed["passed"], res_mixed)

        # CJK-adjacent jargon MUST BE CAUGHT!
        for txt in ("使用adaptive.py运行", "在Stage C完成", "运行handoff.json后", "使用Schema 2.0"):
            jr = adaptive.lint_report(txt)
            self.assertFalse(jr["passed"], txt)

        # Nested merge(merge(A, B), C) with colliding 8-char binding prefix preserves all 3 leaf bindings & remaps namespaces.
        sb = adaptive.route(
            [dict(id="b1", files=["F0001"], paper="Beta", location="Fig 1", observation="o", status="exclude", evidence="ok", risk="routine")],
            {"F0001"},
            "bbbb2222_pktB",
        )
        sc_state = adaptive.route(
            [dict(id="c1", files=["F0001"], paper="Gamma", location="Fig 2", observation="o", status="exclude", evidence="ok", risk="routine")],
            {"F0001"},
            "aaaa1111_pktC",  # intentionally collides with sa_e's first 8 chars!
        )
        ab = adaptive.merge([sa_e, sb], ["digA", "digB"])
        abc = adaptive.merge([ab, sc_state], ["digAB", "digC"])
        self.assertEqual(len(abc["bindings"]), 3)
        self.assertEqual({b["binding"] for b in abc["bindings"]}, {"aaaa1111_pktA", "bbbb2222_pktB", "aaaa1111_pktC"})
        self.assertEqual(len(abc["files"]), 3)
        self.assertEqual(len({b["namespace"] for b in abc["bindings"]}), 3)

        # expected() must NOT false-trigger on 'Pb mass (mg)' vs 'Cu mass (mg)' or 'Al at%' vs 'Al2O3 at%'.
        self.assertEqual(
            adaptive.expected(dict(a=dict(labels=["Pb mass (mg)"]), b=dict(labels=["Cu mass (mg)"]), test=dict(gain=1.6583, offset=0.0))),
            "",
        )
        self.assertEqual(
            adaptive.expected(dict(a=dict(labels=["Al at%"]), b=dict(labels=["Al2O3 at%"]), test=dict(gain=1.8895, offset=0.0))),
            "",
        )

        # 5. static_code_audit: trailing blank lines, triple-quote across cells, .iloc[-k:], nested fit_transform inside split, RecursionError guard.
        nb_dir = self.root / "nb_edge"
        nb_dir.mkdir()
        (nb_dir / "tricky.ipynb").write_text(
            json.dumps(
                {
                    "cells": [
                        {"cell_type": "code", "source": ["x = 1\n\n"], "outputs": []},
                        {"cell_type": "code", "source": ["df = df.dropna()\n"], "outputs": []},
                        {"cell_type": "code", "source": ["df = df.query('a > 0')\n"], "outputs": []},
                    ],
                    "metadata": {},
                    "nbformat": 4,
                    "nbformat_minor": 5,
                }
            ),
            encoding="utf8",
        )
        (nb_dir / "triple.ipynb").write_text(
            json.dumps(
                {
                    "cells": [
                        {"cell_type": "code", "source": ["'''\n"], "outputs": []},
                        {"cell_type": "code", "source": ["df = df.dropna()\n"], "outputs": []},
                        {"cell_type": "code", "source": ["'''\n"], "outputs": []},
                    ],
                    "metadata": {},
                    "nbformat": 4,
                    "nbformat_minor": 5,
                }
            ),
            encoding="utf8",
        )
        (nb_dir / "order_and_iloc.py").write_text(
            "top = df.sort_values('x').iloc[-10:]\n"
            "X_tr, X_te = train_test_split(StandardScaler().fit_transform(X), random_state=1)\n",
            encoding="utf8",
        )
        (nb_dir / "deep.py").write_text("y = " + " + ".join(["1"] * 1200) + "\n", encoding="utf8")
        nb_out = self.root / "nb_edge_out"
        nb_rep = sca.run_audit(nb_dir, nb_out)
        by_file = {f["path"]: f["findings"] for f in nb_rep["files"]}
        # Cell 1 dropna must be attributed to cell 1 (NOT cell 2) despite trailing blank lines in cell 0!
        drop_tricky = [f for f in by_file["tricky.ipynb"] if f["kind"] == "filtering_collapse" and "dropna" in f["detail"]]
        self.assertEqual(drop_tricky[0]["cell"], 1)
        # Triple-quote in cells 0 and 2 must NOT swallow cell 1's df.dropna()!
        self.assertTrue(any(f["kind"] == "filtering_collapse" and f["cell"] == 1 for f in by_file["triple.ipynb"]))
        # .iloc[-10:] must NOT fire sort_slice_inversion; nested fit_transform inside train_test_split MUST fire pre_split_leakage!
        self.assertFalse(any(f["kind"] == "sort_slice_inversion" for f in by_file["order_and_iloc.py"]))
        self.assertTrue(any(f["kind"] == "pre_split_leakage" for f in by_file["order_and_iloc.py"]))
        # 1200-term expression must complete safely without crashing the audit.
        self.assertIn("deep.py", by_file)

        # 6. text_overlap: semicolon citations, unresolved range missing ID 20, comma-number non-splitting,
        # bounded per-doc dedup, and orphan-posting safety on read error.
        ref5 = "\n".join(f"[{i}] Smith A. Study {i}. J 2021." for i in range(1, 6))
        r_semi = to.parse_references("See [1-5] and [6; 7; 8; 9; 10].", ref5, authors=["Smith"])
        self.assertFalse(r_semi["coverage_ok"])
        self.assertIsNone(r_semi["author_match_share"])

        ref19 = "\n".join(f"[{i}] Smith A. Study {i}. J 2021." for i in range(1, 20))
        r_miss20 = to.parse_references("See [1-20].", ref19, authors=["Smith"])
        self.assertFalse(r_miss20["coverage_ok"])
        self.assertEqual(r_miss20["missing_cited_ids"], [20])
        self.assertIsNone(r_miss20["author_match_share"])

        # Comma-grouped numbers '1,125 2,237 3,384 4,496' vs '9,125 8,237 7,384 6,496' MUST NOT produce (125,237,384,496).
        to_dir = self.root / "to_edge"
        to_dir.mkdir()
        (to_dir / "a.txt").write_text("Row 1,125 2,237 3,384 4,496\n" + " ".join(f"tok{i}" for i in range(60)), encoding="utf8")
        (to_dir / "b.txt").write_text("Row 9,125 8,237 7,384 6,496\n" + " ".join(f"word{i}" for i in range(60)), encoding="utf8")
        to_out = self.root / "to_edge_out"
        with patch.object(to, "MAX_UNIQUE_SHINGLES", 5):
            rep_to = to.screen_corpus(to_dir, to_out)
        self.assertEqual(rep_to["numeric_row_pairs"], [])
        self.assertTrue(all(d["shingles"] <= 5 and d["shingle_denominator_incomplete"] for d in rep_to["documents"]))

        # Simulated OSError during sha256_file MUST NOT leave orphan postings or crash aggregation!
        real_sha = to.sha256_file
        def flaky_sha(p):
            if p.name == "a.txt":
                raise OSError("simulated read error")
            return real_sha(p)
        to_out2 = self.root / "to_edge_out2"
        with patch.object(to, "sha256_file", side_effect=flaky_sha):
            rep_err = to.screen_corpus(to_dir, to_out2)
        self.assertEqual(rep_err["documents_screened"], 1)
        self.assertEqual(len(rep_err["skipped"]), 1)

    def test_review3_regressions_stdlib(self):
        import adaptive
        import stage_corpus as sc
        import static_code_audit as sca
        import text_overlap as to

        # 1. Nested Markdown headings (# Alpha / ## Table A) AND same-paper multi-location sentence isolation
        # AND printed/recomputed & raw/filtered semantic role swaps AND string facts.printed!
        c_rows = [
            dict(
                id="cA",
                files=["F0001"],
                paper="Alpha",
                location="Table A",
                observation="o1",
                status="retain",
                risk="material",
                facts=dict(
                    file_id="F0001",
                    printed="42",
                    recomputed={"val": "99"},
                    sample_scope={"raw": 29, "filtered": 27},
                    interval_kind="monte_carlo_sample",
                ),
            ),
            dict(
                id="cB",
                files=["F0001"],
                paper="Alpha",
                location="Table B",
                observation="o2",
                status="retain",
                risk="material",
                facts=dict(file_id="F0001", printed={"value": "99"}),
            ),
        ]
        st = adaptive.route(c_rows, {"F0001"}, "pkt_r3")
        # Swapped Table A / Table B in same paragraph under # Alpha MUST FAIL!
        r_swap_loc = adaptive.lint_report("# Alpha\nTable A printed 99. Table B printed 42.", st)
        self.assertFalse(r_swap_loc["passed"])
        self.assertEqual(len(r_swap_loc["blocking_ledger_issues"]), 2)
        # Swapped printed vs recomputed in same claim MUST FAIL!
        r_swap_pr = adaptive.lint_report("Alpha Table A printed 99, recomputed 42 (raw 29, filtered 27).", st)
        self.assertFalse(r_swap_pr["passed"])
        self.assertIn("printed_recomputed_role_mismatch", {i["kind"] for i in r_swap_pr["blocking_ledger_issues"]})
        # Reversed raw vs filtered MUST FAIL!
        r_swap_rf = adaptive.lint_report("Alpha Table A printed 42, recomputed 99 (raw 27, filtered 29).", st)
        self.assertFalse(r_swap_rf["passed"])
        self.assertIn("sample_scope_role_mismatch", {i["kind"] for i in r_swap_rf["blocking_ledger_issues"]})
        # Nested Markdown heading: # Alpha / ## Table A MUST catch exact interval AND pass valid printed=42!
        r_nest_bad = adaptive.lint_report("# Alpha\n## Table A\nPrinted 42, recomputed 99. The exact interval is [1,2].", st)
        self.assertFalse(r_nest_bad["passed"])
        self.assertIn("monte_carlo_mislabeled_exact", {i["kind"] for i in r_nest_bad["blocking_ledger_issues"]})
        r_nest_ok = adaptive.lint_report("# Alpha\n## Table A\nPrinted 42, recomputed 99 (raw 29, filtered 27).\n## Table B\nPrinted 99.", st)
        self.assertTrue(r_nest_ok["passed"], r_nest_ok)

        # 2. Directional oxide/element stoichiometry: Al2O3->Al requires gain ~0.52924 (NOT 1.8895!).
        self.assertEqual(
            adaptive.expected(dict(a=dict(labels=["Al2O3 wt%"]), b=dict(labels=["Al wt%"]), test=dict(gain=1.8895, offset=0.0))),
            "",
        )
        self.assertIn(
            "Al2O3/Al",
            adaptive.expected(dict(a=dict(labels=["Al2O3 wt%"]), b=dict(labels=["Al wt%"]), test=dict(gain=1.0 / 1.8895, offset=0.0))),
        )

        # 3. Direct XLSX staging preserves absence of 'kind' (retaining implicit XY spectrum extraction),
        # and BIFF8 preserves valid whitespace sheet name ' Data '.
        raw_x = self.root / "xlsx_direct"
        raw_x.mkdir()
        biff8.write_xlsx(
            [dict(name="Data", hidden=False, cells={(1, 1): ("string", "x"), (1, 2): ("string", "y"), (2, 1): ("number", 1.0), (2, 2): ("number", 2.0)})],
            raw_x / "run.xlsx",
        )
        (raw_x / "spaced.xls").write_bytes(
            build_minimal_xls([[( "string", "a"), ("string", "b")], [("number", 1.0), ("number", 2.0)]], sheet_name=" Data ")
        )
        (raw_x / "papers.json").write_text(
            json.dumps({"files": [{"path": "run.xlsx", "sheet": "Data"}, {"path": "spaced.xls", "sheet": " Data "}]}),
            encoding="utf8",
        )
        st_x = self.root / "xlsx_direct_out"
        sc.stage_corpus(raw_x, st_x)
        st_entries = {e["label"]: e for e in json.loads((st_x / "staged/papers.json").read_text())["files"]}
        self.assertNotIn("kind", st_entries["run.xlsx"])
        self.assertEqual(st_entries["spaced.xls"]["sheet"], " Data ")
        # Verify the staged .xlsx actually has worksheet name=" Data " in xl/workbook.xml!
        with ZipFile(st_x / "staged" / st_entries["spaced.xls"]["path"]) as z:
            self.assertIn('name=" Data "', z.read("xl/workbook.xml").decode())

        # 4. DOCX table extraction honors w:gridBefore and w:gridAfter.
        w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        docx_sparse = self.root / "sparse.docx"
        doc_xml = (
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<w:document xmlns:w="{w_ns}"><w:body>'
            f'<w:tbl><w:tblGrid><w:gridCol w:w="1000"/><w:gridCol w:w="1000"/></w:tblGrid>'
            f'<w:tr><w:tc><w:p><w:r><w:t>X</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Y</w:t></w:r></w:p></w:tc></w:tr>'
            f'<w:tr><w:trPr><w:gridBefore w:val="1"/></w:trPr><w:tc><w:p><w:r><w:t>99</w:t></w:r></w:p></w:tc></w:tr>'
            f'</w:tbl></w:body></w:document>'
        )
        with ZipFile(docx_sparse, "w") as z:
            z.writestr("word/document.xml", doc_xml)
        _, tbls, _ = sc.extract_docx(docx_sparse.read_bytes())
        self.assertEqual(tbls[0], [["X", "Y"], ["", "99"]])

        # 5. text_overlap blocks out-of-range single citation IDs like [401], normalizes Unicode minus '−',
        # and never bridges across omitted single-digit cells.
        ref5 = "\n".join(f"[{i}] Smith A. Study {i}. J 2021." for i in range(1, 6))
        r_401 = to.parse_references("See [1-5] and [401].", ref5, authors=["Smith"])
        self.assertFalse(r_401["coverage_ok"])
        self.assertIsNone(r_401["author_match_share"])
        self.assertIn(401, r_401["unresolved_citation_ids"])

        to_sign = self.root / "to_sign"
        to_sign.mkdir()
        (to_sign / "p1.txt").write_text("Row \u221212.4 22.9 15.3 112\nBridge 12.4 5 22.9 15.3 112\n", encoding="utf8")
        (to_sign / "p2.txt").write_text("Row 12.4 22.9 15.3 112\n", encoding="utf8")
        rep_sign = to.screen_corpus(to_sign, self.root / "to_sign_out")
        self.assertEqual(rep_sign["numeric_row_pairs"], [])

        # 6. static_code_audit scopes leakage per execution block (helper def before split != leakage!)
        # and preserves exception tracebacks in cells_archive.
        sc_dir = self.root / "scope_code"
        sc_dir.mkdir()
        (sc_dir / "helper.py").write_text(
            "def train_helper(X_tr):\n"
            "    return StandardScaler().fit_transform(X_tr)\n"
            "X_tr, X_te = train_test_split(X, random_state=42)\n"
            "res = train_helper(X_tr)\n",
            encoding="utf8",
        )
        (sc_dir / "err_tb.ipynb").write_text(
            json.dumps(
                {
                    "cells": [
                        {
                            "cell_type": "code",
                            "source": ["x = missing\n"],
                            "outputs": [
                                {
                                    "output_type": "error",
                                    "ename": "NameError",
                                    "evalue": "missing",
                                    "traceback": ["\x1b[0;31mTraceback (most recent call last)\x1b[0m", "  File cell 0, line 1", "NameError: missing"],
                                }
                            ],
                        }
                    ],
                    "metadata": {},
                    "nbformat": 4,
                    "nbformat_minor": 5,
                }
            ),
            encoding="utf8",
        )
        sc_out = self.root / "scope_code_out"
        sc_rep = sca.run_audit(sc_dir, sc_out)
        by_f = {f["path"]: f for f in sc_rep["files"]}
        self.assertFalse(any(x["kind"] == "pre_split_leakage" for x in by_f["helper.py"]["findings"]))
        archived = json.loads((sc_out / by_f["err_tb.ipynb"]["cells_archive"]).read_text())
        self.assertIn("Traceback (most recent call last)", archived[0]["outputs"][0])
