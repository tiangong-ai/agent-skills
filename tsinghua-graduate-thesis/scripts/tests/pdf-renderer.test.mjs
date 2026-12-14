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

const testDir = dirname(fileURLToPath(import.meta.url));
const skillRoot = resolve(testDir, "..", "..");
const renderer = join(skillRoot, "scripts", "render-pdf.mjs");
const fixture = join(testDir, "fixtures", "adobe-gb1-no-tounicode.pdf");
const provenance = JSON.parse(
  readFileSync(
    join(testDir, "fixtures", "adobe-gb1-no-tounicode.provenance.json"),
    "utf8",
  ),
);
const brokenRenderer = join(testDir, "fixtures", "broken-pdftoppm.sh");
const healthyRenderer = "/usr/bin/pdftoppm";

function runRenderer(candidates) {
  const outputDir = mkdtempSync(join(tmpdir(), "tsinghua-pdf-render-"));
  const args = [
    renderer,
    "--input",
    fixture,
    "--output-dir",
    outputDir,
    "--first-page",
    "1",
    "--last-page",
    "1",
    "--dpi",
    "150",
    "--json",
  ];
  for (const candidate of candidates) {
    args.push("--candidate", candidate);
  }
  const result = spawnSync(process.execPath, args, {
    encoding: "utf8",
    env: { ...process.env, PDFTOPPM: "" },
  });
  let payload;
  try {
    payload = JSON.parse(result.stdout);
  } catch {
    payload = null;
  }
  return { result, payload, outputDir };
}

test("the regression fixture is a real embedded Adobe-GB1 PDF", () => {
  const digest = createHash("sha256").update(readFileSync(fixture)).digest("hex");
  assert.equal(digest, provenance.fixture.sha256);
  assert.equal(provenance.pdf.fontType, "CID Type 0C");
  assert.equal(provenance.pdf.toUnicodePresent, false);

  const fonts = spawnSync("pdffonts", [fixture], { encoding: "utf8" });
  assert.equal(fonts.status, 0, fonts.stderr);
  assert.match(fonts.stdout, /CID Type 0C/);
  assert.match(fonts.stdout, /Identity-H/);
  assert.match(fonts.stdout, /yes\s+yes\s+no/);
});

test("a healthy Poppler renders visible pixels from the real PDF", () => {
  const { result, payload, outputDir } = runRenderer([healthyRenderer]);
  try {
    assert.equal(result.status, 0, result.stderr || result.stdout);
    assert.equal(payload?.status, "ok");
    assert.equal(payload?.renderer, healthyRenderer);
    assert.ok(payload?.probe?.nonWhitePixels > 1000);
    assert.equal(payload?.outputs?.length, 1);
    assert.ok(existsSync(payload.outputs[0]));
  } finally {
    rmSync(outputDir, { recursive: true, force: true });
  }
});

test("a relocated poppler-data failure is not reported as thesis content loss", () => {
  const { result, payload, outputDir } = runRenderer([brokenRenderer]);
  try {
    assert.equal(result.status, 3, result.stderr || result.stdout);
    assert.equal(payload?.status, "renderer_environment_error");
    assert.equal(payload?.attempts?.length, 1);
    assert.equal(payload?.attempts?.[0]?.status, "renderer_environment_error");
    assert.ok(
      payload?.attempts?.[0]?.diagnostics?.some((item) =>
        item.includes("Missing language pack"),
      ),
    );
  } finally {
    rmSync(outputDir, { recursive: true, force: true });
  }
});

test("the renderer falls through from broken Poppler to a healthy candidate", () => {
  const { result, payload, outputDir } = runRenderer([
    brokenRenderer,
    healthyRenderer,
  ]);
  try {
    assert.equal(result.status, 0, result.stderr || result.stdout);
    assert.equal(payload?.status, "ok");
    assert.equal(payload?.renderer, healthyRenderer);
    assert.equal(payload?.attempts?.length, 2);
    assert.equal(payload?.attempts?.[0]?.status, "renderer_environment_error");
    assert.equal(payload?.attempts?.[1]?.status, "ok");
  } finally {
    rmSync(outputDir, { recursive: true, force: true });
  }
});

test("render-pdf supports --pages with deduplication on real fixture", () => {
  const outputDir = mkdtempSync(join(tmpdir(), "tsinghua-pdf-render-pages-"));
  try {
    const result = spawnSync(
      process.execPath,
      [
        renderer,
        "--input",
        fixture,
        "--output-dir",
        outputDir,
        "--pages",
        "1,1",
        "--dpi",
        "150",
        "--candidate",
        healthyRenderer,
        "--json",
      ],
      { encoding: "utf8", env: { ...process.env, PDFTOPPM: "" } },
    );
    assert.equal(result.status, 0, result.stderr || result.stdout);
    const payload = JSON.parse(result.stdout);
    assert.equal(payload?.status, "ok");
    assert.deepEqual(payload?.pages, [1]);
    assert.equal(payload?.outputs?.length, 1);
    assert.ok(existsSync(payload.outputs[0]));
  } finally {
    rmSync(outputDir, { recursive: true, force: true });
  }
});

test("render-pdf rejects combining --pages with --first-page or --last-page", () => {
  const outputDir = mkdtempSync(join(tmpdir(), "tsinghua-pdf-render-conflict-"));
  try {
    const result = spawnSync(
      process.execPath,
      [
        renderer,
        "--input",
        fixture,
        "--output-dir",
        outputDir,
        "--pages",
        "1",
        "--first-page",
        "1",
      ],
      { encoding: "utf8", env: { ...process.env, PDFTOPPM: "" } },
    );
    assert.equal(result.status, 2);
  } finally {
    rmSync(outputDir, { recursive: true, force: true });
  }
});

test("an empty control page is inconclusive, and a visible control can validate the same PDF", t => {
  const dir = mkdtempSync(join(tmpdir(), "thesis-control-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const input = join(testDir, "fixtures", "scan-and-blank.pdf");
  function attempt(probe) {
    const run = spawnSync(process.execPath, [renderer, "--input", input, "--pages", "2",
      "--output-dir", dir, "--candidate", healthyRenderer, "--probe-page", probe, "--json"],
    { encoding: "utf8" });
    return { code: run.status, ...JSON.parse(run.stdout) };
  }
  const blank = attempt("2");
  assert.equal(blank.code, 3);
  assert.equal(blank.status, "renderer_probe_inconclusive");
  assert.ok(!existsSync(join(dir, "page-2.png")));
  const visible = attempt("1");
  assert.equal(visible.code, 0);
  assert.equal(visible.status, "ok");
  assert.ok(existsSync(visible.outputs[0]));
  const saved = readFileSync(visible.outputs[0]);
  assert.equal(attempt("1").status, "output_conflict");
  assert.deepEqual(readFileSync(visible.outputs[0]), saved);
});

test("requested ink measurements tie visible and white images to physical page numbers", t => {
  const dir = mkdtempSync(join(tmpdir(), "thesis-page-ink-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const input = join(testDir, "fixtures", "scan-and-blank.pdf");
  const render = (candidate, probe) => {
    const run = spawnSync(process.execPath, [renderer, "--input", input, "--output-dir", dir, "--json",
      "--pages", "2,1", "--probe-page", probe, "--candidate", candidate, "--check-ink"], { encoding: "utf8" });
    assert.notEqual(run.status, 2, run.stderr);
    return JSON.parse(run.stdout);
  };
  const uncertain = render(healthyRenderer, "2");
  assert.equal(uncertain.status, "renderer_probe_inconclusive");
  assert.equal(uncertain.pageInk, undefined);
  const result = render(healthyRenderer, "1");
  assert.equal(result.status, "ok");
  assert.deepEqual(result.pageInk.map(row => row.page), result.pages);
  assert.equal(result.pageInk[0].state, "visible");
  assert.ok(result.pageInk[0].nonWhitePixels > 0);
  assert.equal(result.pageInk[1].state, "zero");
  assert.equal(result.pageInk[1].nonWhitePixels, 0);
});
