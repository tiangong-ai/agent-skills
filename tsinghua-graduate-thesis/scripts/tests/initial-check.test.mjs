import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { buildTestDocx } from "./docx-fixture.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const scripts = dirname(here);
function scratch(t) {
  const dir = mkdtempSync(join(tmpdir(), "thesis-initial-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

function run(name, args, status = 0) {
  const child = spawnSync(name.endsWith(".py") ? "python3" : process.execPath,
    [join(scripts, name), ...args, "--json"], { encoding: "utf8" });
  assert.equal(child.status, status, child.stderr + child.stdout.slice(0, 500));
  const result = JSON.parse(child.stdout);
  if (!status) {
    assert.ok(result.checked.length > 0);
    for (const row of result.findings) {
      for (const key of ["item", "location", "actual", "expected", "action"]) assert.ok(row[key], key);
    }
  }
  return result;
}

function word(t, body, styles = "", macro = false) {
  const path = join(scratch(t), "稿.docx");
  buildTestDocx(path);
  const rewrite = spawnSync("python3", ["-c", `
import sys, zipfile
path, body, styles, macro = sys.argv[1:]
with zipfile.ZipFile(path) as z:
    parts={p:z.read(p) for p in z.namelist()}
ns='http://schemas.openxmlformats.org/wordprocessingml/2006/main'
parts['word/document.xml']=f'<w:document xmlns:w="{ns}"><w:body>{body}</w:body></w:document>'
parts['word/styles.xml']=f'<w:styles xmlns:w="{ns}">{styles}</w:styles>'
if macro=='true': parts['word/vbaProject.bin']=b'fixture'
with zipfile.ZipFile(path,'w') as z:
    for p,v in parts.items():z.writestr(p,v)
`, path, body, styles, String(macro)], {encoding:"utf8"});
  assert.equal(rewrite.status, 0, rewrite.stderr);
  return path;
}
const sect = (left = 1701) => `<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:left="${left}" w:top="1701" w:bottom="1701" w:right="1701" w:header="1247" w:footer="1247"/></w:sectPr>`;
const styles = `<w:style w:type="paragraph" w:default="1" w:styleId="Normal">
<w:rPr><w:sz w:val="27"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Draft"><w:basedOn w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="Body"><w:basedOn w:val="Draft"/><w:name w:val="正文段落"/></w:style>`;
const para = (props = "") => `<w:p><w:pPr><w:pStyle w:val="Body"/></w:pPr><w:r><w:rPr>${props}</w:rPr><w:t>正文内容不应出现在结果里</w:t></w:r></w:p>`;
const inspect = (path, status) => run("docx-tool.py", ["inspect", "--input", path, "--initial"], status);

test("Word initial locates section breaks and resolves inherited body sizes", t => {
  const path = word(t, `<w:p><w:pPr>${sect()}</w:pPr></w:p>
    <w:p><w:r><w:t>第四章 结果</w:t></w:r></w:p>${para()}${sect(2041)}`, styles);
  const original = readFileSync(path);
  const result = inspect(path);
  assert.equal(result.findings.length, 2);
  assert.ok(result.findings.some(f => f.location.includes("第四章") && f.location.includes("2") && f.actual.includes("3.6")));
  assert.ok(result.findings.some(f => f.actual.includes("13.5") && f.expected.includes("12")));
  assert.ok(!JSON.stringify(result).includes("正文内容"));
  assert.deepEqual(readFileSync(path), original);
});

test("an unused or overridden style is not a body formatting error", t => {
  const path = word(t, para('<w:sz w:val="24"/>') + sect(), styles);
  assert.deepEqual(inspect(path).findings, []);
});

test("missing settings and cyclic styles remain unknown, and VBA is still blocked", t => {
  const cyclic = styles.replace('w:val="Draft"', 'w:val="Body"');
  const result = inspect(word(t, para() + "<w:sectPr/>", cyclic));
  assert.deepEqual(result.findings, []);
  assert.ok(result.limits.length);
  assert.equal(inspect(word(t, para(), styles, true), 2).status, "error");
});

test("PDF brief retains physical coverage without dumping metadata, text or fonts", () => {
  const input = join(here, "fixtures", "adobe-gb1-no-tounicode.pdf");
  for (const scope of ["--initial", "--sizes-only", "--fonts-only"]) {
    const r = run("audit-pdf.mjs", ["--input", input, scope, "--summary"]);
    assert.ok(!r.pageMap && !r.pdfInfo && !r.fonts);
    assert.match(r.inputSha256, /^[a-f0-9]{64}$/);
    if (scope !== "--fonts-only") assert.match(r.checked.join(" "), /1\/1/);
    if (scope === "--sizes-only") assert.doesNotMatch(JSON.stringify(r), /字体/);
    else assert.ok(r.limits.length, "a missing Unicode map is not a missing glyph");
  }
});

test("TeX follows only referenced files in order, including scoped resets", t => {
  const dir = scratch(t), path = join(dir, "paper.tex");
  writeFileSync(path, String.raw`\documentclass{book}
\usepackage[margin=2cm]{geometry}
\input{settings}
\begin{document}
\chapter{Methods}
\newgeometry{margin=30mm,bottom=42mm}
{\zihao{5} 文字}
\restoregeometry
\end{document}`);
  writeFileSync(join(dir, "settings.tex"), String.raw`\geometry{margin=3cm} % \geometry{top=6cm}`);
  writeFileSync(join(dir, "unused.tex"), String.raw`\geometry{bottom=6cm}`);
  const r = run("inspect-tex.py", ["--input", path]);
  assert.equal(r.findings.length, 2);
  assert.ok(r.findings.some(f => f.location.includes("paper.tex:6") && f.actual.includes("4.2")));
  assert.ok(r.findings.some(f => f.actual.includes("10.5")));
  assert.ok(r.limits.length);
});

test("TeX never executes or follows a link outside the supplied project", t => {
  const dir = scratch(t), other = scratch(t), entry = join(dir, "main.tex");
  writeFileSync(join(other, "outside.tex"), String.raw`\geometry{right=7cm}`);
  symlinkSync(join(other, "outside.tex"), join(dir, "linked.tex"));
  writeFileSync(entry, String.raw`\documentclass{book}
\input{linked}\input{main}\input{missing}
\begin{document}\begin{verbatim}\geometry{right=9cm}\end{verbatim}\end{document}`);
  const result = run("inspect-tex.py", ["--input", entry]);
  assert.deepEqual(result.findings, []);
  assert.ok(result.limits.length > 1);
});

test("paragraph role does not follow font inheritance, and line spacing can be local", t => {
  const s = styles + '<w:style w:type="paragraph" w:styleId="Note"><w:name w:val="说明文字"/><w:basedOn w:val="Normal"/></w:style>';
  const note = para().replace('w:val="Body"', 'w:val="Note"');
  const body = para('<w:sz w:val="24"/>').replace('</w:pPr>', '<w:spacing w:lineRule="exact" w:line="440"/></w:pPr>');
  const r = inspect(word(t, note + body + sect(), s));
  assert.equal(r.findings.length, 1);
  assert.ok(r.findings[0].actual.includes("22"));
});

test("Section settings and missing font sizes are not a blanket pass", t => {
  const r = inspect(word(t, para() + sect(2325), styles.replace('<w:sz w:val="27"/>', '')));
  assert.ok(r.limits.length > 0);
  assert.equal(r.findings.length, 1);
  assert.ok(r.findings[0].location.includes("1"));
});

test("a clean initial report gives positive evidence only where measured", t => {
  const body = para('<w:sz w:val="24"/>');
  const full = body.replace('</w:pPr>', '<w:spacing w:lineRule="exact" w:line="400"/></w:pPr>');
  const clean = inspect(word(t, full + sect(), styles));
  assert.deepEqual(clean.findings, []);
  assert.equal(clean.evidence.fontSizePt, 12);
  assert.equal(clean.evidence.exactLinePt, 20);
  assert.equal(clean.evidence.a4Sections, 1);
  const missing = inspect(word(t, body + '<w:sectPr/>', styles));
  assert.equal(missing.evidence.fontSizePt, 12);
  assert.equal(missing.evidence.exactLinePt, null);
  assert.equal(missing.evidence.a4Sections, 0);
  assert.ok(missing.limits.length);
});
