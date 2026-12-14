import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import {
  existsSync,
  mkdtempSync,
  readFileSync,
  rmSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { buildTestDocx } from "./docx-fixture.mjs";

const testDir = dirname(fileURLToPath(import.meta.url));
const skillRoot = resolve(testDir, "..", "..");
const docxTool = join(skillRoot, "scripts", "docx-tool.py");

function sha256(filePath) {
  return createHash("sha256").update(readFileSync(filePath)).digest("hex");
}

test("docx-tool inspect detects page, style, updateFields, and abstract violations", () => {
  const workDir = mkdtempSync(join(tmpdir(), "tsinghua-docx-inspect-"));
  const inputDocx = join(workDir, "thesis.docx");
  try {
    buildTestDocx(inputDocx, { mode: "bad" });
    const res = spawnSync("python3", [docxTool, "inspect", "--input", inputDocx, "--json"], {
      encoding: "utf8",
    });
    assert.equal(res.status, 0, res.stderr);
    const payload = JSON.parse(res.stdout);
    assert.equal(payload.status, "ok");
    assert.equal(payload.sections.length, 3);
    const ruleIds = new Set(payload.findings.map((f) => f.ruleId));
    assert.ok(ruleIds.has("page.content-margins"));
    assert.ok(ruleIds.has("page.header-footer-distance"));
    assert.ok(ruleIds.has("body-text.font"));
    assert.ok(ruleIds.has("body-text.paragraph"));
    assert.ok(ruleIds.has("heading.chapter"));
    assert.ok(ruleIds.has("heading.level-one"));
    assert.ok(ruleIds.has("docx.fields-toc-update"));
    assert.ok(ruleIds.has("abstract-cn.length"));
    assert.ok(ruleIds.has("abstract-cn.no-graphics"));
  } finally {
    rmSync(workDir, { recursive: true, force: true });
  }
});

test("docx-tool repair refuses in-place overwrite and fixes layout/styles/updateFields in a copy", () => {
  const workDir = mkdtempSync(join(tmpdir(), "tsinghua-docx-repair-"));
  const inputDocx = join(workDir, "original.docx");
  const repairedDocx = join(workDir, "repaired.docx");
  try {
    buildTestDocx(inputDocx, { mode: "bad" });
    const originalDigest = sha256(inputDocx);

    const samePathRes = spawnSync(
      "python3",
      [docxTool, "repair", "--input", inputDocx, "--output", inputDocx, "--overwrite", "--json"],
      { encoding: "utf8" },
    );
    assert.equal(samePathRes.status, 2);
    assert.equal(sha256(inputDocx), originalDigest);

    const repairRes = spawnSync(
      "python3",
      [
        docxTool,
        "repair",
        "--input",
        inputDocx,
        "--output",
        repairedDocx,
        "--cover-cn-section",
        "1",
        "--cover-en-section",
        "2",
        "--content-sections",
        "3",
        "--json",
      ],
      { encoding: "utf8" },
    );
    assert.equal(repairRes.status, 0, repairRes.stderr);
    assert.ok(existsSync(repairedDocx));
    assert.equal(sha256(inputDocx), originalDigest);

    const payload = JSON.parse(repairRes.stdout);
    assert.equal(payload.status, "ok");
    assert.equal(payload.inputSha256, originalDigest);
    assert.ok(payload.changes.length >= 8);

    const afterRuleIds = new Set(payload.afterFindings.map((f) => f.ruleId));
    assert.ok(!afterRuleIds.has("page.content-margins"));
    assert.ok(!afterRuleIds.has("page.header-footer-distance"));
    assert.ok(!afterRuleIds.has("body-text.font"));
    assert.ok(!afterRuleIds.has("body-text.paragraph"));
    assert.ok(!afterRuleIds.has("heading.chapter"));
    assert.ok(!afterRuleIds.has("heading.level-one"));
    assert.ok(!afterRuleIds.has("header.style"));
    assert.ok(!afterRuleIds.has("pagination.footer-style"));
    assert.ok(!afterRuleIds.has("docx.fields-toc-update"));

    const inspectAfter = spawnSync("python3", [docxTool, "inspect", "--input", repairedDocx, "--json"], {
      encoding: "utf8",
    });
    assert.equal(inspectAfter.status, 0, inspectAfter.stderr);
    const inspected = JSON.parse(inspectAfter.stdout);
    assert.equal(inspected.sections[0].preset, "cover-chinese");
    assert.equal(inspected.sections[1].preset, "cover-english");
    assert.equal(inspected.sections[2].preset, "content-a4");
    assert.equal(inspected.settings.updateFields, true);

    const inspectPrint = spawnSync(
      "python3",
      [docxTool, "inspect", "--input", repairedDocx, "--output-mode", "print", "--json"],
      { encoding: "utf8" },
    );
    assert.equal(inspectPrint.status, 0, inspectPrint.stderr);
    const printRuleIds = new Set(JSON.parse(inspectPrint.stdout).findings.map((f) => f.ruleId));
    assert.ok(printRuleIds.has("print.body-right-page"));

    const checkKeep = spawnSync(
      "python3",
      [
        "-c",
        "import sys, zipfile; zf=zipfile.ZipFile(sys.argv[1]); print(zf.read('docProps/custom-keep.txt').decode()); assert '正文测试段落内容保留不变' in zf.read('word/document.xml').decode()",
        repairedDocx,
      ],
      { encoding: "utf8" },
    );
    assert.equal(checkKeep.status, 0, checkKeep.stderr);
    assert.match(checkKeep.stdout, /preserve-raw-part/);
  } finally {
    rmSync(workDir, { recursive: true, force: true });
  }
});

test("docx-tool rejects macro-enabled .docm, vbaProject.bin, and ZIP path traversal", () => {
  const workDir = mkdtempSync(join(tmpdir(), "tsinghua-docx-sec-"));
  const vbaDocx = join(workDir, "macro.docx");
  const traversalDocx = join(workDir, "traversal.docx");
  const docmFile = join(workDir, "thesis.docm");
  try {
    buildTestDocx(vbaDocx, { mode: "vba" });
    buildTestDocx(traversalDocx, { mode: "traversal" });
    buildTestDocx(docmFile, { mode: "bad" });

    for (const target of [vbaDocx, traversalDocx, docmFile]) {
      const res = spawnSync("python3", [docxTool, "inspect", "--input", target, "--json"], {
        encoding: "utf8",
      });
      assert.equal(res.status, 2, `expected rejection for ${target}`);
    }
  } finally {
    rmSync(workDir, { recursive: true, force: true });
  }
});

test("docx-tool respects implicit OOXML defaults, checks Heading4, output-mode, and cover headers", () => {
  const workDir = mkdtempSync(join(tmpdir(), "tsinghua-docx-edge-"));
  const compliantDocx = join(workDir, "implicit-compliant.docx");
  const edgeDocx = join(workDir, "edge-cases.docx");
  const edgeRepaired = join(workDir, "edge-repaired.docx");
  try {
    const script = `
import sys, zipfile

compliant_path, edge_path = sys.argv[1], sys.argv[2]

content_types = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>
</Types>'''

rels = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>'''

doc_compliant = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p><w:r><w:t>正文</w:t></w:r></w:p>
    <w:sectPr>
      <w:pgSz w:w="11906" w:h="16838"/>
      <w:pgMar w:top="1701" w:bottom="1701" w:left="1701" w:right="1701" w:header="1247" w:footer="1247" w:gutter="0"/>
    </w:sectPr>
  </w:body>
</w:document>'''

# Implicit defaults: omitted before/after=0, omitted jc=left, omitted single lineRule, Footer with Times New Roman only
styles_compliant = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/>
    <w:pPr><w:jc w:val="both"/><w:spacing w:line="400" w:lineRule="exact"/><w:ind w:firstLineChars="200"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:eastAsia="SimSun"/><w:sz w:val="24"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="heading 2"/>
    <w:pPr><w:spacing w:before="480" w:after="120" w:line="400" w:lineRule="exact"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:eastAsia="SimHei"/><w:sz w:val="28"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Footer">
    <w:name w:val="footer"/>
    <w:pPr><w:jc w:val="center"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman"/><w:sz w:val="21"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="FootnoteText">
    <w:name w:val="footnote text"/>
    <w:pPr><w:jc w:val="both"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:eastAsia="SimSun"/><w:sz w:val="18"/></w:rPr>
  </w:style>
</w:styles>'''

settings_ok = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:settings xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:updateFields w:val="true"/>
</w:settings>'''

with zipfile.ZipFile(compliant_path, "w", zipfile.ZIP_DEFLATED) as zf:
    zf.writestr("[Content_Types].xml", content_types)
    zf.writestr("_rels/.rels", rels)
    zf.writestr("word/document.xml", doc_compliant)
    zf.writestr("word/styles.xml", styles_compliant)
    zf.writestr("word/settings.xml", settings_ok)

doc_edge = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <w:body>
    <w:p>
      <w:r><w:t>封面</w:t></w:r>
      <w:pPr>
        <w:sectPr>
          <w:headerReference w:type="default" r:id="rId2"/>
          <w:pgSz w:w="11906" w:h="16838"/>
          <w:pgMar w:top="3402" w:bottom="3402" w:left="2268" w:right="2268" w:gutter="0"/>
        </w:sectPr>
      </w:pPr>
    </w:p>
    <w:p><w:r><w:t>正文</w:t></w:r></w:p>
    <w:sectPr>
      <w:type w:val="oddPage"/>
      <w:pgSz w:w="11906" w:h="16838"/>
      <w:pgMar w:top="1701" w:bottom="1701" w:left="1701" w:right="1701" w:header="1247" w:footer="1247" w:gutter="0"/>
    </w:sectPr>
  </w:body>
</w:document>'''

styles_bad_h4 = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:styleId="Heading4">
    <w:name w:val="heading 4"/>
    <w:pPr><w:jc w:val="center"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Calibri" w:eastAsia="微软雅黑"/><w:sz w:val="20"/></w:rPr>
  </w:style>
</w:styles>'''

with zipfile.ZipFile(edge_path, "w", zipfile.ZIP_DEFLATED) as zf:
    zf.writestr("[Content_Types].xml", content_types)
    zf.writestr("_rels/.rels", rels)
    zf.writestr("word/document.xml", doc_edge)
    zf.writestr("word/styles.xml", styles_bad_h4)
    zf.writestr("word/settings.xml", settings_ok)
`;
    const prep = spawnSync("python3", ["-c", script, compliantDocx, edgeDocx], { encoding: "utf8" });
    assert.equal(prep.status, 0, prep.stderr);

    const compliantRes = spawnSync(
      "python3",
      [docxTool, "inspect", "--input", compliantDocx, "--output-mode", "electronic", "--json"],
      { encoding: "utf8" },
    );
    assert.equal(compliantRes.status, 0, compliantRes.stderr);
    const compliantPayload = JSON.parse(compliantRes.stdout);
    assert.equal(compliantPayload.findings.length, 0, JSON.stringify(compliantPayload.findings));

    const electronicRes = spawnSync(
      "python3",
      [docxTool, "inspect", "--input", edgeDocx, "--output-mode", "electronic", "--json"],
      { encoding: "utf8" },
    );
    assert.equal(electronicRes.status, 0, electronicRes.stderr);
    const electronicIds = new Set(JSON.parse(electronicRes.stdout).findings.map((f) => f.ruleId));
    assert.ok(electronicIds.has("pagination.footer-style"));
    assert.ok(electronicIds.has("page.electronic-blanks"));
    assert.ok(electronicIds.has("heading.level-three"));

    const printRes = spawnSync(
      "python3",
      [docxTool, "inspect", "--input", compliantDocx, "--output-mode", "print", "--json"],
      { encoding: "utf8" },
    );
    assert.equal(printRes.status, 0, printRes.stderr);
    assert.equal(JSON.parse(printRes.stdout).findings.length, 0);

    const repairRes = spawnSync(
      "python3",
      [docxTool, "repair", "--input", edgeDocx, "--output", edgeRepaired, "--cover-cn-section", "1", "--json"],
      { encoding: "utf8" },
    );
    assert.equal(repairRes.status, 0, repairRes.stderr);
    const repairPayload = JSON.parse(repairRes.stdout);
    const remainingIds = new Set(repairPayload.afterFindings.map((f) => f.ruleId));
    assert.ok(!remainingIds.has("heading.level-three"));
  } finally {
    rmSync(workDir, { recursive: true, force: true });
  }
});

test("Word reports exact Chinese names for known half-point sizes without rounding unknown sizes", () => {
  const result = spawnSync("python3", ["-c", `
import json, runpy, sys, xml.etree.ElementTree as ET
module = runpy.run_path(sys.argv[1])
styles = ET.fromstring("""<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:styleId="Normal">
    <w:name w:val="Normal"/><w:rPr><w:sz/></w:rPr>
  </w:style>
</w:styles>""")
tag = module["w_tag"]
results = []
for size in [21, 22, 24, 28, 30, 32, 33]:
    styles.find(".//" + tag("sz")).set(tag("val"), str(size))
    style = module["parse_styles"](styles)["Normal"]
    results.append([style["sizePt"], style["sizeNameZh"]])
print(json.dumps(results))
`, docxTool], { encoding: "utf8" });
  assert.equal(result.status, 0, result.stderr);
  assert.deepEqual(JSON.parse(result.stdout), [
    [10.5, "五号"], [11, null], [12, "小四"], [14, "四号"], [15, "小三"], [16, "三号"], [16.5, null],
  ]);
});
