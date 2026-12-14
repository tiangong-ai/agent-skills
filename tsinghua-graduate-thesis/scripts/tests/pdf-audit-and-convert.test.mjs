import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import {
  chmodSync,
  existsSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { buildTestDocx } from "./docx-fixture.mjs";

const testDir = dirname(fileURLToPath(import.meta.url));
const skillRoot = resolve(testDir, "..", "..");
const auditScript = join(skillRoot, "scripts", "audit-pdf.mjs");
const convertScript = join(skillRoot, "scripts", "docx-to-pdf.mjs");
const fixturePdf = join(testDir, "fixtures", "adobe-gb1-no-tounicode.pdf");
const provenance = JSON.parse(
  readFileSync(join(testDir, "fixtures", "adobe-gb1-no-tounicode.provenance.json"), "utf8"),
);

function sha256(filePath) {
  return createHash("sha256").update(readFileSync(filePath)).digest("hex");
}

test("audit-pdf reads real Adobe-GB1 fixture without modifying it", () => {
  const beforeDigest = sha256(fixturePdf);
  assert.equal(beforeDigest, provenance.fixture.sha256);

  const res = spawnSync(
    process.execPath,
    [auditScript, "--input", fixturePdf, "--json"],
    { encoding: "utf8" },
  );
  assert.equal(res.status, 0, res.stderr || res.stdout);
  const payload = JSON.parse(res.stdout);
  assert.equal(payload.status, "ok");
  assert.equal(payload.inputSha256, provenance.fixture.sha256);
  assert.equal(payload.pdfInfo.pages, 1);
  assert.equal(payload.pdfInfo.encrypted, false);
  assert.equal(payload.pdfInfo.pageSize.isA4, true);
  assert.equal(payload.pdfInfo.bookmarksChecked, false);
  assert.equal(payload.fonts.total, 1);
  assert.equal(payload.fonts.unembedded.length, 0);
  assert.equal(payload.fonts.noToUnicode.length, 1);
  assert.equal(payload.fonts.cidType0C.length, 1);
  assert.equal(payload.recommendedCeiling, "conditional");
  assert.equal(payload.pageMap.checked, true);
  assert.equal(payload.pageMap.textLayerReliable, false);
  assert.deepEqual(payload.pageMap.blankPages, []);
  assert.ok(Array.isArray(payload.pageMap.recommendedSamplePages));
  assert.ok(payload.pageMap.recommendedSamplePages.includes(1));
  assert.equal(sha256(fixturePdf), beforeDigest);
});

test("audit-pdf fails open when pdftotext is unavailable", () => {
  const res = spawnSync(
    process.execPath,
    [
      auditScript,
      "--input",
      fixturePdf,
      "--pdftotext",
      "/nonexistent/pdftotext",
      "--json",
    ],
    { encoding: "utf8" },
  );
  assert.equal(res.status, 0, res.stderr || res.stdout);
  const payload = JSON.parse(res.stdout);
  assert.equal(payload.status, "ok");
  assert.equal(payload.pageMap.checked, false);
  assert.deepEqual(payload.pageMap.blankPages, []);
});

test("audit-pdf detects blank pages and representative page roles via pdftotext", () => {
  const workDir = mkdtempSync(join(tmpdir(), "tsinghua-audit-pagemap-"));
  const stubPdfInfo = join(workDir, "stub-pdfinfo.sh");
  const stubPdfFonts = join(workDir, "stub-pdffonts.sh");
  const stubPdfToText = join(workDir, "stub-pdftotext.sh");
  try {
    const pages = Array.from({ length: 34 }, (_, idx) => `Dummy page ${idx + 1}`);
    pages[0] = "清华大学学位论文\n使用示例文档\n培养单位：计算机科学与技术系";
    pages[1] = "";
    pages[2] = "An Introduction to Thesis Template\nThesis submitted to\nTsinghua University";
    pages[6] = "关于学位论文使用授权的说明\n本人完全了解清华大学有关保留、使用学位论文的规定";
    pages[8] = "摘 要\n论文的摘要是对论文研究内容和成果的高度概括。";
    pages[10] = "目 录\n摘要......I\n第 1 章 绪论......1\n参考文献......12\n声明......15";
    pages[16] = "第 1 章 绪论\n研究生学位论文撰写正文开始。";
    pages[18] = "第 1 章 绪论\n这是单独留在一页的最后一行正文。\n3";
    pages[20] = "第 2 章 图表示例\n如图 2.1 与表 2.1 所示，公式 (2.1) 如下：";
    pages[25] = "参考文献\n[1] 张昆, 冯立群. 研究[J].";
    pages[30] = "声 明\n本人郑重声明：所呈交的学位论文……";
    pages[33] = "答辩委员会决议书\n论文提出了……";
    const textDump = pages.join("\f") + "\f";
    const textFile = join(workDir, "pages.txt");
    writeFileSync(textFile, textDump, "utf8");

    const perPageLines = Array.from(
      { length: 34 },
      (_, idx) => `Page ${idx + 1} size: 595.28 x 841.89 pts (A4)`,
    ).join("\n");
    writeFileSync(
      stubPdfInfo,
      `#!/bin/sh
cat <<'EOF'
Title: Sample Thesis
Pages: 34
Encrypted: no
Page size: 595.28 x 841.89 pts (A4)
PDF version: 1.7
${perPageLines}
EOF
`,
    );
    writeFileSync(
      stubPdfFonts,
      `#!/bin/sh
cat <<'EOF'
name                                 type              encoding         emb sub uni object ID
------------------------------------ ----------------- ---------------- --- --- --- ---------
AAAAAA+SimSun                        CID TrueType      Identity-H       yes yes yes      5  0
EOF
`,
    );
    writeFileSync(
      stubPdfToText,
      `#!/bin/sh
cat "${textFile}"
`,
    );
    chmodSync(stubPdfInfo, 0o755);
    chmodSync(stubPdfFonts, 0o755);
    chmodSync(stubPdfToText, 0o755);

    const res = spawnSync(
      process.execPath,
      [
        auditScript,
        "--input",
        fixturePdf,
        "--pdfinfo",
        stubPdfInfo,
        "--pdffonts",
        stubPdfFonts,
        "--pdftotext",
        stubPdfToText,
        "--json",
      ],
      { encoding: "utf8" },
    );
    assert.equal(res.status, 0, res.stderr || res.stdout);
    const payload = JSON.parse(res.stdout);
    assert.equal(payload.status, "ok");
    assert.equal(payload.pageMap.checked, true);
    assert.equal(payload.pageMap.textLayerReliable, true);
    // The fake text dump has 34 pages but the underlying PDF has only one.
    // No renderer can confirm that page 2 of this input is blank.
    assert.deepEqual(payload.pageMap.blankPages, []);
    assert.ok(payload.pageMap.unverifiedPages.includes(2));
    assert.ok(payload.pageMap.additionalSamplePages.includes(19));
    assert.ok(payload.pageMap.additionalSamplePages.length <= 4);
    assert.equal(payload.pageMap.detectedRoles["chinese-cover"], 1);
    assert.equal(payload.pageMap.detectedRoles["english-cover"], 3);
    assert.equal(payload.pageMap.detectedRoles.authorization, 7);
    assert.equal(payload.pageMap.detectedRoles["chinese-abstract"], 9);
    assert.equal(payload.pageMap.detectedRoles["table-of-contents"], 11);
    assert.equal(payload.pageMap.detectedRoles["body-opening"], 17);
    assert.equal(payload.pageMap.detectedRoles["figure-table-equation"], 21);
    assert.equal(payload.pageMap.detectedRoles.references, 26);
    assert.equal(payload.pageMap.detectedRoles.statement, 31);
    assert.equal(payload.pageMap.detectedRoles["final-material"], 34);

    const sample = payload.pageMap.recommendedSamplePages;
    assert.ok(Array.isArray(sample));
    assert.ok(sample.length <= 10);
    assert.ok(!sample.includes(2));
    for (let i = 1; i < sample.length; i += 1) {
      assert.ok(sample[i] > sample[i - 1], "recommendedSamplePages must be sorted & deduplicated");
    }
    for (const p of [1, 3, 7, 9, 11, 17, 21, 26, 31, 34]) {
      assert.ok(sample.includes(p), `recommendedSamplePages missing page ${p}`);
    }
  } finally {
    rmSync(workDir, { recursive: true, force: true });
  }
});

test("audit-pdf reports tool_environment_error when poppler binaries are missing", () => {
  const res = spawnSync(
    process.execPath,
    [
      auditScript,
      "--input",
      fixturePdf,
      "--pdfinfo",
      "/nonexistent/pdfinfo",
      "--pdffonts",
      "/nonexistent/pdffonts",
      "--json",
    ],
    { encoding: "utf8" },
  );
  assert.equal(res.status, 3);
  const payload = JSON.parse(res.stdout);
  assert.equal(payload.status, "tool_environment_error");
});

test("docx-to-pdf returns converter_environment_error when candidate fails", () => {
  const workDir = mkdtempSync(join(tmpdir(), "tsinghua-docx2pdf-fail-"));
  const fakeDocx = join(workDir, "thesis.docx");
  const outPdf = join(workDir, "thesis.pdf");
  const failingStub = join(workDir, "failing-soffice.sh");
  try {
    buildTestDocx(fakeDocx);
    writeFileSync(failingStub, "#!/bin/sh\necho 'soffice missing' >&2\nexit 1\n");
    chmodSync(failingStub, 0o755);

    const res = spawnSync(
      process.execPath,
      [
        convertScript,
        "--input",
        fakeDocx,
        "--output",
        outPdf,
        "--candidate",
        failingStub,
        "--json",
      ],
      { encoding: "utf8", env: { ...process.env, SOFFICE: "" } },
    );
    assert.equal(res.status, 3);
    const payload = JSON.parse(res.stdout);
    assert.equal(payload.status, "converter_environment_error");
    assert.equal(payload.attempts.length, 1);
    assert.ok(!existsSync(outPdf));
  } finally {
    rmSync(workDir, { recursive: true, force: true });
  }
});

test("docx-to-pdf isolates UserInstallation, enforces overwrite protection, and records fidelityWarning", () => {
  const workDir = mkdtempSync(join(tmpdir(), "tsinghua-docx2pdf-ok-"));
  const fakeDocx = join(workDir, "thesis.docx");
  const outPdf = join(workDir, "thesis.pdf");
  const stubSoffice = join(workDir, "stub-soffice.sh");
  try {
    buildTestDocx(fakeDocx);
    writeFileSync(
      stubSoffice,
      `#!/bin/sh
set -eu
if [ "\${1:-}" = "--version" ]; then
  echo "LibreOffice 24.8.0 stub"
  exit 0
fi
outdir=""
user_inst=""
for arg in "$@"; do
  case "$arg" in
    -env:UserInstallation=file://*) user_inst="$arg" ;;
  esac
done
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--outdir" ]; then
    outdir="$2"
    shift 2
    continue
  fi
  shift
done
[ -n "$user_inst" ] || { echo "missing isolated UserInstallation" >&2; exit 4; }
[ -n "$outdir" ] || { echo "missing outdir" >&2; exit 5; }
cp "${fixturePdf}" "$outdir/thesis.pdf"
`,
    );
    chmodSync(stubSoffice, 0o755);

    const res = spawnSync(
      process.execPath,
      [
        convertScript,
        "--input",
        fakeDocx,
        "--output",
        outPdf,
        "--candidate",
        stubSoffice,
        "--json",
      ],
      { encoding: "utf8" },
    );
    assert.equal(res.status, 0, res.stderr || res.stdout);
    const payload = JSON.parse(res.stdout);
    assert.equal(payload.status, "ok");
    assert.equal(payload.outputSha256, provenance.fixture.sha256);
    assert.match(payload.fidelityWarning, /LibreOffice/);
    assert.ok(existsSync(outPdf));

    const noOverwrite = spawnSync(
      process.execPath,
      [
        convertScript,
        "--input",
        fakeDocx,
        "--output",
        outPdf,
        "--candidate",
        stubSoffice,
        "--json",
      ],
      { encoding: "utf8" },
    );
    assert.equal(noOverwrite.status, 2);
  } finally {
    rmSync(workDir, { recursive: true, force: true });
  }
});
