"""Offline checks on isolated copies. All cases are synthetic."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


class Screen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.skill = shutil.copytree(Path(__file__).resolve().parents[2], cls.root / "install",
                                    ignore=shutil.ignore_patterns("tests", "__pycache__"))

    def run_check(self, mode, data, *flags, error=False, suffix=".csv"):
        path = self.root / ("input" + suffix)
        if data is not None:
            path.write_text(data, encoding="utf8")
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        proc = subprocess.run([sys.executable, "-B", str(self.skill / "scripts/screen.py"),
                               mode, str(path), *flags], cwd=self.root, capture_output=True,
                              text=True, timeout=10)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.assertNotIn("Traceback", proc.stderr)
        if error:
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(proc.stdout)
            return
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["sha256"], before)
        self.assertEqual(report["mode"], mode)
        return report

    def test_trace(self):
        table = ("id,locator,kind,dataset,run,group,metric,unit,aggregation,value,precision\n"
                 "c,P1,claim,v1,r2,A,p,%,weighted,10.0,rounded\n"
                 "x,S1,evidence,v1,r1,A,p,%,weighted,10,exact\n"
                 "y,S2,evidence,v1,r2,A,p,%,weighted,9.7,exact\n")
        self.assertEqual(self.run_check("trace", table)["results"][0]["result"], "incompatible")
        self.assertEqual(self.run_check("trace", table.replace("r1", "?"))["results"][0]["result"], "incomplete")
        self.assertEqual(self.run_check("trace", table.replace("r1", "r2"))["results"][0]["result"], "ambiguous")

    def test_grim_trailing_zero_and_boundary(self):
        data = ("id,locator,kind,value,n,items\n"
                "1,p1,integer_mean,2.30,3,1\n2,p2,integer_mean,2.3,3,1\n3,p3,percent,12,8,1")
        rows = self.run_check("grim", data)["results"]
        self.assertEqual([r["result"] for r in rows], ["incompatible", "compatible", "tie_only"])

    def test_profile(self):
        result = self.run_check("profile", "id,x\n01,1\n01,\n02,<2\n03,0\n", "--key", "id")
        self.assertEqual(result["duplicate_keys"], [[2, 3]])
        self.assertEqual(result["columns"]["x"]["missing"], [3])
        self.assertEqual(result["columns"]["x"]["non_numeric"], [4])
        self.assertEqual(result["columns"]["x"]["min"], "0")

    def test_grouped_independent_units(self):
        table = "arm,vial,value\nA,x,1\nA,x,3\nA,y,6\nB,z,0"
        a, b = self.run_check("recalculate", table, "--group", "arm", "--replicate", "vial")["results"]
        self.assertEqual((a["count"], a["n_units"], a["mean"]), (3, 2, "4"))
        self.assertAlmostEqual(float(a["sample_sd"]), 8**0.5)
        self.assertIsNone(b["sample_sd"])

    def test_incomplete(self):
        for value in ("", "ND", "<1", "NaN", "inf", "1e99999"):
            report = self.run_check("recalculate", "value,id\n1,a\n" + value + ",b")
            self.assertEqual(report["results"][0]["incomplete_rows"], [3])
            self.assertNotIn("mean", report["results"][0])

    def test_weight_and_units(self):
        table = "value,w,unit\n2,3,kg\n10,1,kg"
        a = self.run_check("recalculate", table, "--weight", "w")["results"][0]
        self.assertEqual(a["weighted_mean"], "4")
        self.run_check("recalculate", table.replace("3,kg", "-3,kg"), "--weight", "w", error=True)
        self.run_check("recalculate", table.replace("10,1,kg", "10,1,g"), error=True)

    def test_unit_conversions(self):
        header = "id,locator,value,unit,target\n"
        data = header + "a,p1,1,kWh,MJ\nb,p2,1000,lbCO2e/MWh,kgCO2e/kWh"
        rows = self.run_check("units", data)["results"]
        self.assertEqual([r["converted"] for r in rows], ["3.6", "0.45359237"])
        for pair in ("kg,L", "kgCO2,kgCO2e", "MJ,kW", "t,CNY"):
            self.run_check("units", header + "q,p,1," + pair, error=True)

    def test_balance(self):
        table = ("id,locator,group,kind,value,unit\n1,p1,S,in,100,kg\n"
                 "2,p2,S,out,105,kg\n3,p3,S,stock_change,-5,kg")
        a = self.run_check("balance", table, "--tolerance", "0")["results"][0]
        self.assertEqual(a["residual"], "0")
        b = self.run_check("balance", table.replace("-5", "-4"), "--tolerance", "0.1")
        self.assertFalse(b["results"][0]["within_tolerance"])
        self.run_check("balance", table.split("\n3,")[0], "--tolerance", "0", error=True)

    def test_mapping(self):
        table = ("id,locator,kind,source,target,share\n1,a,source,A,,\n2,b,source,B,,\n"
                 "3,c,target,,X,\n4,d,target,,Y,\n5,e,link,A,X,0.4\n6,f,link,A,Y,0.6")
        a = self.run_check("mapping", table)
        self.assertEqual(a["unmapped"], ["B"])
        self.assertEqual(a["unbalanced"], {})
        b = self.run_check("mapping", table.replace("A,Y,0.6", "A,X,0.4"))
        self.assertEqual(b["duplicate_links"], [[6, 7]])
        self.assertEqual(b["unbalanced"], {"A": "0.8"})
        self.run_check("mapping", table.replace("A,Y,0.6", "A,Z,0.6"), error=True)

    def test_threshold(self):
        data = ("id,locator,low,high,a0,a1,b0,b1\n"
                "p,t,0.3,0.7,0.2,2,0.7,1\nq,t,0.5,0.6,0.2,2,0.7,1\n"
                "r,t,1,5,1,2,0,2\ns,t,1,5,1,2,1,2")
        rows = self.run_check("sensitivity", data)["results"]
        self.assertEqual(rows[0]["crossing"], "0.5")
        self.assertEqual([r["result"] for r in rows], ["reversal", "endpoint_tie", "stable", "always_tied"])

    def test_qc(self):
        table = ("id,locator,kind,x,y,reference,lower,upper,unit\n"
                 "r,t,recovery,12,3,10,80,110,mg/L\n"
                 "d,t,rpd,0,0,,0,20,mg/L\nb,t,blank,0.05,,,0,0.04,mg/L")
        rows = self.run_check("qc", table)["results"]
        self.assertEqual(rows[0]["observed"], "90")
        self.assertEqual([r["result"] for r in rows], ["within", "undefined", "outside"])

    def test_invalid_records(self):
        for bad in ("x,x\n1,2", "x,y\n1", "", "val\n", "x\n1,2", "x\n1\n\n2"):
            self.run_check("profile", bad, error=True)
        for bad in ('[{"x":2,"x":3}]', '[{"x":2},{"z":3}]', '[{"x":NaN}]', '[{"x":[1]}]'):
            self.run_check("profile", bad, error=True, suffix=".json")

    def test_json_preserves_digits(self):
        obj = '[{"id":"1","locator":"t","kind":"integer_mean","value":2.30,"n":3,"items":1}]'
        self.assertEqual(self.run_check("grim", obj, suffix=".json")["results"][0]["result"], "incompatible")

    def test_workbook(self):
        main = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
        rel = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
        def workbook(cell, extra=""):
            with ZipFile(self.root / "input.xlsx", "w") as z:
                z.writestr("xl/workbook.xml", f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'
                           '<sheet name="test" r:id="r1"/></sheets></workbook>')
                z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                           f'<Relationship Id="r1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
                z.writestr("xl/sharedStrings.xml", f'<sst xmlns="{main}"><si><t>value</t></si></sst>')
                z.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="{main}"><sheetData>'
                           '<row r="1"><c r="A1" t="s"><v>0</v></c></row>'
                           f'<row r="2"><c r="A2">{cell}</c></row></sheetData></worksheet>')
                if extra:
                    z.writestr(extra, "test")
        workbook("<v>15</v>")
        self.assertEqual(self.run_check("recalculate", None, "--sheet", "test", suffix=".xlsx")["results"][0]["mean"], "15")
        for cell, extra in [("<f>1+1</f><v>2</v>", ""), ("<v>3</v>", "../hack"), ("<v>3</v>", "xl/vbaProject.bin")]:
            workbook(cell, extra)
            self.run_check("profile", None, "--sheet", "test", suffix=".xlsx", error=True)

    def test_unresolved_independent_unit(self):
        for marker in ("-", "N/A", "不详", " "):
            table = f"unit,vial,value\nmg/L,v1,1\nmg/L,{marker},3"
            row = self.run_check("recalculate", table, "--replicate", "vial")["results"][0]
            self.assertEqual(row["incomplete_rows"], [3])

    def test_unconfirmed_units_and_selectors(self):
        self.run_check("recalculate", "value,unit\n10,N/A\n20,N/A", error=True)
        self.run_check("recalculate", "value,id\n1,1\n2,2", "--weight", "value", error=True)
        self.run_check("profile", "value\n2", "--key", "typo", error=True)
        self.run_check("profile", "value\n2", "--key", "value", "--key", "value", error=True)

    def test_limits_and_observations(self):
        data = ("id,locator,kind,x,y,reference,lower,upper,unit\n"
                "a,k1,blank,0.10,,,0,0.1,mg/L\nb,k2,rpd,9,11,,0,20,mg/L")
        rows = self.run_check("qc", data)["results"]
        self.assertEqual([r["result"] for r in rows], ["within", "within"])
        self.run_check("qc", data.replace("0.10", "<0.1"), error=True)
        self.run_check("qc", data.replace("0.10", "ND"), error=True)

    def test_controlled_weight_and_order(self):
        data = "value,weight,unit\n1,90,kg\n5,10,kg"
        row = self.run_check("recalculate", data, "--weight", "weight")["results"][0]
        self.assertEqual((row["mean"], row["weighted_mean"]), ("3", "1.4"))
        data = "id,locator,low,high,a0,a1,b0,b1\nx,S1,0.3,0.4,0.2,2,0.7,1"
        case = self.run_check("sensitivity", data)["results"][0]
        self.assertEqual((case["result"], case["high"]["A-B"]), ("stable", "-0.1"))

    def test_documented_examples_and_links(self):
        import re
        docs = [self.skill / "SKILL.md", *(self.skill / "references").glob("*.md")]
        for doc in docs:
            text = doc.read_text(encoding="utf8")
            for link in re.findall(r'\]\(([^)#]+)(?:#[^)]*)?\)', text):
                if "://" not in link:
                    resolved = (doc.parent / link).resolve()
                    self.assertTrue(resolved.is_relative_to(self.skill.resolve()) and resolved.is_file(), link)
        for name, commands in (
            ("tools", ["units", "balance", "mapping", "sensitivity", "qc"]),
            ("numbers", ["trace", "grim"]),
        ):
            doc = (self.skill / "references" / (name + ".md")).read_text(encoding="utf8")
            blocks = re.findall(r'```csv\n(.*?)```', doc, re.S)
            self.assertEqual(len(blocks), len(commands))
            for mode, table in zip(commands, blocks):
                flags = ["--tolerance", "0.1"] if mode == "balance" else []
                self.run_check(mode, table, *flags)
