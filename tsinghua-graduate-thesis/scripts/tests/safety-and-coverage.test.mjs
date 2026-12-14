import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { buildTestDocx } from "./docx-fixture.mjs";

const scripts = join(import.meta.dirname, "..");
const fixture = join(import.meta.dirname, "fixtures", "scan-and-blank.pdf");
const manifest = JSON.parse(readFileSync(join(scripts, "../references/format-requirements.json")));
const knownIds = new Set(manifest.requirements.map(rule => rule.id));

function workspace(t) {
  const dir = mkdtempSync(join(tmpdir(), "thesis-review-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

function run(script, args, code = 0) {
  const command = script.endsWith(".py") ? "python3" : process.execPath;
  const res = spawnSync(command, [join(scripts, script), ...args, "--json"], { encoding: "utf8" });
  assert.equal(res.status, code, res.stderr || res.stdout);
  const result = JSON.parse(res.stdout);
  for (const f of result.findings ?? result.afterFindings ?? []) assert.ok(knownIds.has(f.ruleId), f.ruleId);
  return result;
}

test("Word inspection without a submission mode checks shared rules only", t => {
  const input = join(workspace(t), "论文.docx");
  buildTestDocx(input, { mode: "print" });
  const args = ["inspect", "--input", input];
  const initial = run("docx-tool.py", args);
  assert.equal(initial.outputMode, null);
  assert.ok(initial.findings.some(f => f.ruleId === "page.content-margins"));
  assert.ok(!initial.findings.some(f => f.ruleId === "page.electronic-blanks"));
  const electronic = run("docx-tool.py", [...args, "--output-mode", "electronic"]);
  assert.ok(electronic.findings.some(f => f.ruleId === "page.electronic-blanks"));
});

test("initial PDF check reads sizes and fonts without text extraction or rendering", t => {
  const stub = join(workspace(t), "unexpected");
  writeFileSync(stub, '#!/bin/sh\ntouch "' + stub + '.ran"\nexit 1\n', { mode: 0o755 });
  const args = ["--input", fixture, "--initial", "--candidate", stub, "--pdftotext", stub];
  const initial = run("audit-pdf.mjs", args);
  assert.equal(initial.scope, "initial");
  assert.equal(initial.pdfInfo.perPageChecked, 2);
  assert.equal(initial.fonts.total, 0);
  assert.equal(initial.pageMap, null);
  assert.equal(initial.tools.pdftotext, null);
  assert.equal(initial.recommendedCeiling, "unverified");
  const human = spawnSync(process.execPath, [join(scripts, "audit-pdf.mjs"), ...args], { encoding: "utf8" });
  assert.equal(human.status, 0, human.stderr);
  assert.ok(!existsSync(stub + ".ran"));
  for (const flag of ["--fonts-only", "--sizes-only"]) {
    const conflict = spawnSync(process.execPath, [join(scripts, "audit-pdf.mjs"), ...args, flag]);
    assert.equal(conflict.status, 2);
  }
});

test("verified covers survive a second repair and uncertain sections stay untouched", t => {
  const dir = workspace(t);
  const input = join(dir, "orig.docx");
  const covered = join(dir, "covers.docx");
  const out = join(dir, "out.docx");
  buildTestDocx(input);
  const args = ["repair", "--input", input, "--output", covered, "--cover-cn-section", "1", "--cover-en-section", "2"];
  const plan = run("docx-tool.py", [...args, "--dry-run"]);
  assert.ok(!existsSync(covered));
  const repaired = run("docx-tool.py", args);
  assert.deepEqual(plan.sectionPlan, repaired.sectionPlan);
  assert.deepEqual(repaired.sectionPlan.map(item => item.action), ["cover-chinese", "cover-english", "preserve"]);
  run("docx-tool.py", ["repair", "--input", covered, "--output", out]);
  const check = run("docx-tool.py", ["inspect", "--input", out]);
  assert.deepEqual(check.sections.map(s => s.preset), ["cover-chinese", "cover-english", "non-compliant"]);
  assert.equal(check.sections[2].marginsCm.top, 2.54);
  const second = run("docx-tool.py", ["repair", "--input", out, "--content-sections", "all", "--output", input + ".docx"]);
  assert.deepEqual(second.sectionPlan.map(item => item.action), ["preserve", "preserve", "content-a4"]);
  run("docx-tool.py", [...args, "--cover-en-section", "1", "--dry-run"], 2);
});

test("print after-check keeps mode and preserves MC prefix declarations in every modified part", t => {
  const dir = workspace(t);
  const input = join(dir, "input.docx");
  const output = join(dir, "print.docx");
  buildTestDocx(input, { mode: "print" });
  const result = run("docx-tool.py", ["repair", "--input", input, "--output", output,
    "--content-sections", "3", "--output-mode", "print"]);
  assert.equal(result.outputMode, "print");
  assert.ok(!result.afterFindings.some(f => f.ruleId === "page.electronic-blanks"));
  const verified = spawnSync("python3", ["-c", `
import zipfile, sys
with zipfile.ZipFile(sys.argv[1]) as doc:
    for part in ("document", "settings", "styles"):
        xml = doc.read(f"word/{part}.xml").decode()
        assert 'mc:Ignorable="w14"' in xml and 'xmlns:w14=' in xml, part
`, output], { encoding: "utf8" });
  assert.equal(verified.status, 0, verified.stderr);
});

test("conversion, inspection and repair reject unsafe packages before starting a converter", t => {
  const dir = workspace(t);
  const marker = join(dir, "invoked");
  const converter = join(dir, "converter");
  writeFileSync(converter, '#!/bin/sh\ntouch "' + marker + '"\nexit 1\n', { mode: 0o755 });
  for (const mode of ["docm", "vba", "traversal", "macro-type", "macro-rel", "invalid"]) {
    const input = join(dir, mode === "docm" ? "test.docm" : mode + ".docx");
    if (mode === "invalid") writeFileSync(input, "not a package");
    else buildTestDocx(input, { mode });
    const out = join(dir, "out.docx");
    const preview = run("docx-to-pdf.mjs", ["--input", input, "--output", out + ".pdf", "--candidate", converter], 2);
    assert.equal(preview.status, "input_rejected");
    assert.ok(!existsSync(marker));
    run("docx-tool.py", ["inspect", "--input", input], 2);
    run("docx-tool.py", ["repair", "--input", input, "--output", out], 2);
    assert.ok(!existsSync(out));
  }
});

test("real scan survives blank detection and supplies a visible probe", () => {
  const audit = run("audit-pdf.mjs", ["--input", fixture, "--output-mode", "electronic"]);
  assert.equal(audit.pageMap.textLayerReliable, false);
  assert.deepEqual(audit.pageMap.visibleNonTextPages, [1]);
  assert.deepEqual(audit.pageMap.blankPages, [2]);
  assert.deepEqual(audit.pageMap.recommendedSamplePages, [1]);
  assert.equal(audit.pageMap.probePage, 1);
  assert.ok(audit.findings.some(f => f.ruleId === "page.electronic-blanks"));
});

test("no renderer evidence never implies blank pages", () => {
  const audit = run("audit-pdf.mjs", ["--input", fixture, "--candidate", "/missing/renderer"]);
  assert.deepEqual(audit.pageMap.blankPages, []);
  assert.deepEqual(audit.pageMap.unverifiedPages, [1, 2]);
  assert.equal(audit.pageMap.probePage, null);
});

test("A4 check reaches a Letter page after page 500, even with no page map", t => {
  const file = join(workspace(t), "long.pdf");
  const built = spawnSync("python3", [join(import.meta.dirname, "fixtures/build-coverage-pdf.py"), file]);
  assert.equal(built.status, 0);
  const audit = run("audit-pdf.mjs", ["--input", file]);
  assert.equal(audit.pdfInfo.perPageChecked, 501);
  assert.deepEqual(audit.pdfInfo.nonA4Pages.map(p => p.page), [501]);
  assert.equal(audit.pageMap.checked, false);
  assert.ok(audit.pageMap.reason);
  assert.equal(audit.recommendedCeiling, "unverified");
});

test("font family detection handles subset prefixes and PostScript names", t => {
  const fonts = join(workspace(t), "fonts");
  const names = ["FandolSong-Regular", "NotoSerifCJKsc-Regular", "LiberationSerif", "DejaVuSans"];
  writeFileSync(fonts, "#!/bin/sh\ncat <<'DATA'\nname  type\n-----  ----\n" +
    names.map((name, i) => "ABCDEF+" + name + " CID TrueType Identity-H yes yes yes " + (i + 1) + " 0").join("\n") +
    "\nDATA\n", {mode: 0o755});
  const audit = run("audit-pdf.mjs", ["--input", fixture, "--pdffonts", fonts]);
  assert.deepEqual(audit.fonts.substituteFonts, names.map(name => "ABCDEF+" + name));
});

test("default PDF audit cannot label the raster fixture as two blanks", () => {
  const res = spawnSync(process.execPath, [join(scripts, "audit-pdf.mjs"), "--input", fixture, "--json"], { encoding: "utf8" });
  assert.equal(res.status, 0, res.stderr);
  const data = JSON.parse(res.stdout);
  assert.deepEqual(data.pageMap.blankPages, [2]);
  assert.ok(data.pageMap.recommendedSamplePages.includes(1));
});

test("font-only requests never invoke text, renderer or metadata helpers", t => {
  const dir = workspace(t);
  const stub = join(dir, "unexpected");
  writeFileSync(stub, '#!/bin/sh\ntouch "' + stub + '.ran"\nexit 1\n', { mode: 0o755 });
  const audit = run("audit-pdf.mjs", ["--input", fixture, "--fonts-only",
    "--candidate", stub, "--pdfinfo", stub, "--pdftotext", stub]);
  assert.equal(audit.scope, "fonts");
  assert.equal(audit.pdfInfo, null);
  assert.equal(audit.pageMap, null);
  assert.equal(audit.fonts.total, 0);
  assert.ok(!existsSync(stub + ".ran"));
});

test("review distinguishes unverified, pass and observed defects, and rejects mismatched evidence", t => {
  const dir = workspace(t);
  const audit = run("audit-pdf.mjs", ["--input", fixture]);
  const file = join(dir, "audit.json");
  const notes = join(dir, "review.json");
  writeFileSync(file, JSON.stringify(audit));
  const args = ["--audit", file, "--observations", notes];
  const observations = { inputSha256: audit.inputSha256, items: [{
    ruleId: "visual.rendering-defects", result: "fail", evidence: "visual", pages: [1],
    message: "Cropped scan", repairStatus: "pending",
  }] };
  writeFileSync(notes, JSON.stringify(observations));
  const report = run("review-report.mjs", args);
  assert.equal(report.summary.fail, 1);
  assert.ok(report.items.some(i => i.ruleId === "pdf.a4-consistency" && i.result === "pass"));
  assert.ok(report.items.some(i => i.ruleId === "pdf.fonts" && i.result === "unknown"));
  assert.ok(report.items.some(i => i.ruleId === "visual.rendering-defects" && i.evidence === "visual"));
  assert.equal(report.coverage.bookmarksChecked, false);
  assert.equal(report.coverage.sourceRebuild, "unknown");
  assert.deepEqual(report.coverage.viewedPages, [1]);
  for (const bad of [{ inputSha256: "old" }, { items: [{...observations.items[0], pages: [3]}] },
      { items: [{...observations.items[0], ruleId: "no.such.rule"}] }]) {
    writeFileSync(notes, JSON.stringify({ ...observations, ...bad }));
    assert.equal(run("review-report.mjs", args, 2).status, "error");
  }
});

test("a partial page-size response is not reported as a verified A4 document", t => {
  const dir = workspace(t);
  const stub = join(dir, "info");
  writeFileSync(stub, "#!/bin/sh\necho 'Pages: 2'\necho 'Encrypted: no'\necho 'Page 1 size: 595.28 x 841.89 pts (A4)'\n", {mode: 0o755});
  const audit = run("audit-pdf.mjs", ["--input", fixture, "--pdfinfo", stub]);
  assert.equal(audit.pdfInfo.sizesComplete, false);
  assert.equal(audit.recommendedCeiling, "unverified");
  assert.ok(audit.findings.some(f => f.ruleId === "pdf.a4-consistency" && f.result === "unknown"));
});

test("every literal rule ID emitted by a helper resolves to the shared manifest", () => {
  for (const name of ["audit-pdf.mjs", "docx-tool.py", "review-report.mjs"]) {
    const code = readFileSync(join(scripts, name), "utf8");
    for (const [, id] of code.matchAll(/"?ruleId"?:\s*"([^"]+)"/g)) assert.ok(knownIds.has(id), id);
  }
});

test("page-size request runs only pdfinfo", t => {
  const dir = workspace(t);
  const stub = join(dir, "unexpected");
  writeFileSync(stub, '#!/bin/sh\ntouch "' + stub + '.ran"\nexit 1\n', { mode: 0o755 });
  const audit = run("audit-pdf.mjs", ["--input", fixture, "--sizes-only",
    "--candidate", stub, "--pdffonts", stub, "--pdftotext", stub]);
  assert.equal(audit.scope, "sizes");
  assert.equal(audit.pdfInfo.perPageChecked, 2);
  assert.equal(audit.fonts, null);
  assert.equal(audit.pageMap, null);
  assert.deepEqual(audit.findings, []);
  assert.ok(!existsSync(stub + ".ran"));
  assert.ok(!("metadata" in audit.pdfInfo));
});

test("review keeps interpretations of measured facts separate from machine output", t => {
  const dir = workspace(t);
  const audit = run("audit-pdf.mjs", ["--input", fixture, "--output-mode", "electronic"]);
  const file = join(dir, "audit.json");
  const notes = join(dir, "observations.json");
  writeFileSync(file, JSON.stringify(audit));
  const args = ["--audit", file, "--observations", notes];
  const blank = { ruleId: "page.electronic-blanks", result: "fail", evidence: "machine",
    repairStatus: "pending", pages: [2], message: "No exception for this print separator." };
  const metadata = { ruleId: "pdf.bookmarks-metadata", result: "unknown", evidence: "assessment",
    repairStatus: "confirm", pages: [], message: "Verify the title separately." };
  const write = items => writeFileSync(notes, JSON.stringify({ inputSha256: audit.inputSha256, items }));
  write([blank, metadata]);
  const result = run("review-report.mjs", args);
  assert.equal(result.status, "ok");
  assert.deepEqual(result.items.filter(i => i.evidence === "assessment").map(i => i.basis),
    ["pageMap.blankPages", "pdfInfo.metadata"]);
  assert.equal(result.items.find(i => i.ruleId === blank.ruleId && i.evidence === "machine").result, "unknown");
  assert.deepEqual(result.coverage.viewedPages, []);
  assert.equal(result.coverage.bookmarksChecked, false);
  for (const item of [{ ...blank, pages: [1] }, { ...blank, ruleId: "profile.degree" },
    { ...metadata, pages: [1] }, { ...blank, result: "pass", repairStatus: "fixed" }]) {
    write([item]);
    assert.equal(run("review-report.mjs", args, 2).status, "error");
  }
});
