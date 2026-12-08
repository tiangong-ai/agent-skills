import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { lstat, mkdir, mkdtemp, readdir, readFile, rm, symlink, writeFile } from "node:fs/promises";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const SKILL_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const ACQUIRE_SCRIPT = path.join(SKILL_DIR, "scripts", "acquire.ts");

const SAMPLE_PDF = Buffer.from(
  "%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n",
  "latin1",
);

// Minimal valid ZIP local file header + central directory end signature (used for .xlsx/.zip tests)
const SAMPLE_XLSX = Buffer.from([
  0x50, 0x4b, 0x03, 0x04, 0x14, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
  0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
  0x50, 0x4b, 0x05, 0x06, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
  0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
]);

function runAcquire(args: string[]): Promise<{ code: number | null; stdout: string; stderr: string }> {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [ACQUIRE_SCRIPT, ...args], {
      stdio: ["ignore", "pipe", "pipe"],
      shell: false,
    });
    let stdout = "";
    let stderr = "";
    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    child.stdout.on("data", (d) => (stdout += d));
    child.stderr.on("data", (d) => (stderr += d));
    child.on("error", reject);
    child.on("close", (code) => resolve({ code, stdout, stderr }));
  });
}

async function startFixtureServer(): Promise<{ baseUrl: string; close: () => Promise<void> }> {
  const server = http.createServer((req, res) => {
    const reqUrl = new URL(req.url ?? "/", "http://127.0.0.1");

    if (reqUrl.pathname === "/direct.pdf") {
      res.writeHead(200, {
        "content-type": "application/pdf",
        "content-disposition": 'attachment; filename="epd-direct.pdf"',
      });
      res.end(SAMPLE_PDF);
      return;
    }

    if (reqUrl.pathname === "/si-table.xlsx") {
      res.writeHead(200, {
        "content-type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      });
      res.end(SAMPLE_XLSX);
      return;
    }

    if (reqUrl.pathname === "/interstitial.pdf") {
      res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
      res.end("<!doctype html><html><head><title>Preview</title></head><body><p>Click download first.</p></body></html>");
      return;
    }

    if (reqUrl.pathname === "/epd-js-landing") {
      // Simulate WAF blocking raw fetch without browser UA/JS or returning an HTML page with a JS-triggered download button
      res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
      res.end(`<!doctype html>
<html>
  <head><title>EPD Portal</title></head>
  <body>
    <h1>Product EPD 2026</h1>
    <button id="dl-btn" onclick="window.location='/epd-download.pdf'">Download PDF</button>
  </body>
</html>`);
      return;
    }

    if (reqUrl.pathname === "/epd-download.pdf") {
      res.writeHead(200, {
        "content-type": "application/pdf",
        "content-disposition": 'attachment; filename="js-epd-report.pdf"',
      });
      res.end(SAMPLE_PDF);
      return;
    }

    if (reqUrl.pathname === "/js-page") {
      res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
      res.end(`<!doctype html>
<html>
  <head><title>Dynamic Spec</title></head>
  <body>
    <div id="root"></div>
    <noscript>Enable JavaScript to view specification</noscript>
    <script>
      document.getElementById('root').innerHTML = '<h1>Clinker Kiln Specs</h1><p>Energy intensity: 3150 MJ/t clinker.</p><a href="/direct.pdf">Full EPD</a>';
    </script>
  </body>
</html>`);
      return;
    }

    if (reqUrl.pathname === "/captcha-gate") {
      res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
      res.end(`<!doctype html>
<html>
  <head><title>Just a moment...</title></head>
  <body>
    <div class="cf-turnstile" data-sitekey="dummy"></div>
    <p>Verify you are human</p>
  </body>
</html>`);
      return;
    }

    if (reqUrl.pathname === "/waf-f5-200") {
      res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
      res.end(`<!doctype html>
<html>
  <head><title>Request Rejected</title></head>
  <body>
    <p>The requested URL was rejected. Please consult with your administrator.</p>
    <p>Your support ID is: 1234567890123456789</p>
  </body>
</html>`);
      return;
    }

    if (reqUrl.pathname === "/soft-404") {
      res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
      res.end(`<!doctype html>
<html>
  <head><title>404 Page Not Found | Example Corp</title></head>
  <body>
    <h1>Page Not Found</h1>
    <p>The requested document could not be found.</p>
  </body>
</html>`);
      return;
    }

    if (reqUrl.pathname === "/empty-page") {
      res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
      res.end("<!doctype html><html><head><title>Blank</title></head><body></body></html>");
      return;
    }

    if (reqUrl.pathname === "/slow-download-page") {
      res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
      res.end(`<!doctype html>
<html>
  <head><title>Slow EPD Portal</title></head>
  <body>
    <h1>Large EPD Download</h1>
    <button id="slow-dl-btn" onclick="window.location='/slow-epd.pdf'">Download Slow EPD</button>
  </body>
</html>`);
      return;
    }

    if (reqUrl.pathname === "/slow-epd.pdf") {
      res.writeHead(200, {
        "content-type": "application/pdf",
        "content-disposition": 'attachment; filename="slow-epd-report.pdf"',
      });
      const padLine = `% ${"A".repeat(32760)}\n`;
      const chunks: Buffer[] = [
        Buffer.from("%PDF-1.4\n", "latin1"),
        ...Array.from({ length: 7 }, () => Buffer.from(padLine, "latin1")),
        Buffer.from("1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n", "latin1"),
      ];
      let idx = 0;
      const pushNext = () => {
        if (res.destroyed || res.writableEnded) return;
        if (idx < chunks.length) {
          res.write(chunks[idx++]!);
          setTimeout(pushNext, 350);
        } else {
          res.end();
        }
      };
      pushNext();
      return;
    }

    res.writeHead(404, { "content-type": "text/plain" });
    res.end("Not found");
  });

  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
  const addr = server.address();
  assert.ok(addr && typeof addr === "object");
  return {
    baseUrl: `http://127.0.0.1:${addr.port}`,
    close: () => new Promise<void>((resolve, reject) => server.close((e) => (e ? reject(e) : resolve()))),
  };
}

test("doctor --json reports runtime and browser availability", async () => {
  const res = await runAcquire(["doctor", "--json"]);
  assert.equal(res.code, 0, res.stderr);
  const parsed = JSON.parse(res.stdout);
  assert.equal(parsed.ok, true);
  assert.equal(parsed.globalFetch, true);
  assert.equal(parsed.globalWebSocket, true);
  assert.equal(parsed.headlessBrowser.found, true);
});

test("HTTP direct download validates PDF and XLSX bytes and writes provenance manifest", async () => {
  const srv = await startFixtureServer();
  const root = await mkdtemp(path.join(os.tmpdir(), "wra-http-"));
  try {
    const outPdf = path.join(root, "pdf");
    const pdfRes = await runAcquire([
      "fetch",
      "--url",
      `${srv.baseUrl}/direct.pdf`,
      "--kind",
      "file",
      "--out-dir",
      outPdf,
      "--json",
    ]);
    assert.equal(pdfRes.code, 0, pdfRes.stderr + pdfRes.stdout);
    const pdfJson = JSON.parse(pdfRes.stdout);
    assert.equal(pdfJson.status, "ok");
    assert.equal(pdfJson.modeUsed, "http");
    assert.equal(pdfJson.file.detectedFormat, "pdf");
    assert.equal(pdfJson.file.filename, "epd-direct.pdf");
    assert.ok(existsSync(pdfJson.file.path));
    assert.ok(existsSync(pdfJson.manifestPath));

    const outXlsx = path.join(root, "xlsx");
    const xlsxRes = await runAcquire([
      "fetch",
      "--url",
      `${srv.baseUrl}/si-table.xlsx`,
      "--kind",
      "file",
      "--expected-ext",
      ".xlsx",
      "--out-dir",
      outXlsx,
      "--json",
    ]);
    assert.equal(xlsxRes.code, 0, xlsxRes.stderr + xlsxRes.stdout);
    const xlsxJson = JSON.parse(xlsxRes.stdout);
    assert.equal(xlsxJson.status, "ok");
    assert.equal(xlsxJson.file.detectedFormat, "xlsx");
  } finally {
    await srv.close();
    await rm(root, { recursive: true, force: true });
  }
});

test("HTTP rejects HTML interstitial masquerading as PDF and returns escalation_required", async () => {
  const srv = await startFixtureServer();
  const root = await mkdtemp(path.join(os.tmpdir(), "wra-interstitial-"));
  try {
    const res = await runAcquire([
      "fetch",
      "--url",
      `${srv.baseUrl}/interstitial.pdf`,
      "--mode",
      "http",
      "--kind",
      "file",
      "--out-dir",
      root,
      "--json",
    ]);
    assert.equal(res.code, 3, res.stderr + res.stdout);
    const parsed = JSON.parse(res.stdout);
    assert.equal(parsed.status, "escalation_required");
    assert.equal(parsed.errorCode, "HTML_INTERSTITIAL_FOR_DOCUMENT");
    const entries = await readdir(root);
    assert.deepEqual(entries, []);
  } finally {
    await srv.close();
    await rm(root, { recursive: true, force: true });
  }
});

test("Progressive auto mode escalates HTTP -> Headless Chromium CDP for JS click download and JS-rendered page", async () => {
  const srv = await startFixtureServer();
  const root = await mkdtemp(path.join(os.tmpdir(), "wra-headless-"));
  try {
    const epdOut = path.join(root, "epd");
    const res = await runAcquire([
      "fetch",
      "--url",
      `${srv.baseUrl}/epd-js-landing`,
      "--kind",
      "file",
      "--click-text",
      "Download PDF",
      "--expected-ext",
      ".pdf",
      "--out-dir",
      epdOut,
      "--json",
    ]);
    assert.equal(res.code, 0, res.stderr + res.stdout);
    const parsed = JSON.parse(res.stdout);
    assert.equal(parsed.status, "ok");
    assert.equal(parsed.modeUsed, "headless");
    assert.equal(parsed.file.detectedFormat, "pdf");
    assert.equal(parsed.file.filename, "js-epd-report.pdf");
    assert.equal(parsed.attempts.length, 2);
    assert.equal(parsed.attempts[0].mode, "http");
    assert.equal(parsed.attempts[1].mode, "headless");
    const epdEntries = await readdir(epdOut);
    assert.ok(!epdEntries.some((name) => name.startsWith(".acquire-tmp-")), "temp dir must be cleaned up");

    const pageOut = path.join(root, "page");
    const pageRes = await runAcquire([
      "fetch",
      "--url",
      `${srv.baseUrl}/js-page`,
      "--kind",
      "page",
      "--out-dir",
      pageOut,
      "--json",
    ]);
    assert.equal(pageRes.code, 0, pageRes.stderr + pageRes.stdout);
    const pageJson = JSON.parse(pageRes.stdout);
    assert.equal(pageJson.status, "ok");
    assert.equal(pageJson.modeUsed, "headless");
    assert.match(pageJson.page.textPreview, /3150 MJ\/t clinker/);
    assert.ok(pageJson.page.links.some((l: { href: string }) => l.href.endsWith("/direct.pdf")));
  } finally {
    await srv.close();
    await rm(root, { recursive: true, force: true });
  }
});

test("Challenge/CAPTCHA page stops cleanly and escalates to headed mode without bypass", async () => {
  const srv = await startFixtureServer();
  const root = await mkdtemp(path.join(os.tmpdir(), "wra-captcha-"));
  try {
    const res = await runAcquire([
      "fetch",
      "--url",
      `${srv.baseUrl}/captcha-gate`,
      "--kind",
      "page",
      "--out-dir",
      root,
      "--json",
    ]);
    assert.equal(res.code, 3, res.stderr + res.stdout);
    const parsed = JSON.parse(res.stdout);
    assert.equal(parsed.status, "escalation_required");
    assert.equal(parsed.recommendedMode, "headed");
    assert.equal(parsed.challenge.detected, true);
    assert.equal(parsed.challenge.kind, "captcha");
    assert.ok(parsed.nextCommand);
  } finally {
    await srv.close();
    await rm(root, { recursive: true, force: true });
  }
});

test("High-concurrency parallel runs (8 simultaneous HTTP + Headless Chromium) stay isolated with zero collisions", async () => {
  const srv = await startFixtureServer();
  const root = await mkdtemp(path.join(os.tmpdir(), "wra-concurrent-"));
  const sharedLog = path.join(root, "runs.jsonl");
  try {
    const tasks = Array.from({ length: 8 }, async (_, idx) => {
      const taskOut = path.join(root, `task-${idx}`);
      const isHeadlessTask = idx % 2 === 1;
      const args = isHeadlessTask
        ? [
            "fetch",
            "--url",
            `${srv.baseUrl}/epd-js-landing`,
            "--kind",
            "file",
            "--click-text",
            "Download PDF",
            "--expected-ext",
            ".pdf",
            "--out-dir",
            taskOut,
            "--log-file",
            sharedLog,
            "--json",
          ]
        : [
            "fetch",
            "--url",
            `${srv.baseUrl}/direct.pdf`,
            "--kind",
            "file",
            "--out-dir",
            taskOut,
            "--log-file",
            sharedLog,
            "--json",
          ];
      const res = await runAcquire(args);
      assert.equal(res.code, 0, `Task ${idx} failed: ${res.stderr}\n${res.stdout}`);
      const parsed = JSON.parse(res.stdout);
      assert.equal(parsed.status, "ok");
      assert.ok(existsSync(parsed.file.path));
      const entries = await readdir(taskOut);
      assert.ok(!entries.some((e) => e.startsWith(".acquire-tmp-")));
      return parsed.runId as string;
    });

    const runIds = await Promise.all(tasks);
    assert.equal(new Set(runIds).size, 8);
    const logLines = (await readFile(sharedLog, "utf8")).trim().split("\n");
    assert.equal(logLines.length, 8);
  } finally {
    await srv.close();
    await rm(root, { recursive: true, force: true });
  }
});

test("Headed two-step handoff binds exact new SI/EPD files and rejects pre-snapshot, partial, symlink, or HTML fakes", async () => {
  const root = await mkdtemp(path.join(os.tmpdir(), "wra-headed-"));
  const watchDir = path.join(root, "downloads");
  const outDir = path.join(root, "artifacts");
  await mkdir(watchDir, { recursive: true });
  await mkdir(outDir, { recursive: true });

  try {
    // Pre-existing file in Downloads must NOT be picked up
    await writeFile(path.join(watchDir, "old-file.pdf"), SAMPLE_PDF);

    const prepRes = await runAcquire([
      "headed-prepare",
      "--url",
      "https://publisher.example/si",
      "--out-dir",
      outDir,
      "--watch-dir",
      watchDir,
      "--expected-filename",
      "table_s1.xlsx",
      "--json",
    ]);
    assert.equal(prepRes.code, 3, prepRes.stderr + prepRes.stdout);
    const prepJson = JSON.parse(prepRes.stdout);
    assert.equal(prepJson.status, "awaiting_human");
    assert.ok(existsSync(prepJson.snapshotPath));

    // Before file arrives, finalize returns awaiting_human (code 3)
    const earlyRes = await runAcquire([
      "headed-finalize",
      "--out-dir",
      outDir,
      "--snapshot",
      prepJson.snapshotPath,
      "--expected-ext",
      ".xlsx",
      "--json",
    ]);
    assert.equal(earlyRes.code, 3);

    // Partial download should be ignored
    await writeFile(path.join(watchDir, "table_s1.xlsx.crdownload"), SAMPLE_XLSX);

    // Real XLSX SI arrives (no DOI required!)
    await writeFile(path.join(watchDir, "table_s1.xlsx"), SAMPLE_XLSX);

    const finRes = await runAcquire([
      "headed-finalize",
      "--out-dir",
      outDir,
      "--snapshot",
      prepJson.snapshotPath,
      "--expected-ext",
      ".xlsx",
      "--parent-doi",
      "10.1021/example.si",
      "--json",
    ]);
    assert.equal(finRes.code, 0, finRes.stderr + finRes.stdout);
    const finJson = JSON.parse(finRes.stdout);
    assert.equal(finJson.status, "ok");
    assert.equal(finJson.modeUsed, "headed");
    assert.equal(finJson.file.detectedFormat, "xlsx");
    const manifest = JSON.parse(await readFile(finJson.manifestPath, "utf8"));
    assert.equal(manifest.accessBasis, "user_authorized_browser");
    assert.equal(manifest.parentDoi, "10.1021/example.si");
    assert.ok((await lstat(path.join(watchDir, "table_s1.xlsx"))).isFile());

    // Symlink must be rejected
    const linkPath = path.join(watchDir, "symlink.pdf");
    await symlink(path.join(watchDir, "old-file.pdf"), linkPath);
    const symRes = await runAcquire([
      "headed-finalize",
      "--out-dir",
      outDir,
      "--file",
      linkPath,
      "--expected-ext",
      ".pdf",
      "--json",
    ]);
    assert.equal(symRes.code, 1);

    // HTML masquerading as PDF must be rejected
    const fakePdf = path.join(watchDir, "login-page.pdf");
    await writeFile(fakePdf, "<!doctype html><html><body>Please log in</body></html>");
    const fakeRes = await runAcquire([
      "headed-finalize",
      "--out-dir",
      outDir,
      "--file",
      fakePdf,
      "--expected-ext",
      ".pdf",
      "--json",
    ]);
    assert.equal(fakeRes.code, 1);
    const fakeJson = JSON.parse(fakeRes.stdout);
    assert.equal(fakeJson.errorCode, "HTML_INTERSTITIAL_FOR_DOCUMENT");
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("HTTP 200 F5 WAF rejection, soft-404, and empty rendered pages are never misclassified as ok", async () => {
  const srv = await startFixtureServer();
  const root = await mkdtemp(path.join(os.tmpdir(), "wra-edgecases-"));
  try {
    const wafOut = path.join(root, "waf");
    const wafRes = await runAcquire([
      "fetch",
      "--url",
      `${srv.baseUrl}/waf-f5-200`,
      "--kind",
      "page",
      "--out-dir",
      wafOut,
      "--json",
    ]);
    assert.equal(wafRes.code, 3, wafRes.stderr + wafRes.stdout);
    const wafJson = JSON.parse(wafRes.stdout);
    assert.equal(wafJson.status, "escalation_required");
    assert.equal(wafJson.challenge.detected, true);
    assert.equal(wafJson.challenge.kind, "waf");
    assert.equal(wafJson.recommendedMode, "headed");

    const soft404Out = path.join(root, "soft404");
    const soft404Res = await runAcquire([
      "fetch",
      "--url",
      `${srv.baseUrl}/soft-404`,
      "--kind",
      "page",
      "--out-dir",
      soft404Out,
      "--json",
    ]);
    assert.equal(soft404Res.code, 1, soft404Res.stderr + soft404Res.stdout);
    const soft404Json = JSON.parse(soft404Res.stdout);
    assert.equal(soft404Json.status, "error");
    assert.equal(soft404Json.errorCode, "SOFT_404_NOT_FOUND");
    assert.equal(soft404Json.attempts.length, 1);
    assert.equal(existsSync(soft404Out), false);

    const emptyOut = path.join(root, "empty");
    const emptyRes = await runAcquire([
      "fetch",
      "--url",
      `${srv.baseUrl}/empty-page`,
      "--kind",
      "page",
      "--timeout-sec",
      "2",
      "--out-dir",
      emptyOut,
      "--json",
    ]);
    assert.equal(emptyRes.code, 3, emptyRes.stderr + emptyRes.stdout);
    const emptyJson = JSON.parse(emptyRes.stdout);
    assert.equal(emptyJson.status, "escalation_required");
    assert.equal(emptyJson.recommendedMode, "headed");
    assert.equal(emptyJson.errorCode, "EMPTY_RENDERED_PAGE");
  } finally {
    await srv.close();
    await rm(root, { recursive: true, force: true });
  }
});

test("Active streaming download exceeding total timeout-sec succeeds via activity stall timeout", async () => {
  const srv = await startFixtureServer();
  const root = await mkdtemp(path.join(os.tmpdir(), "wra-slowdl-"));
  try {
    const httpOut = path.join(root, "http");
    const httpRes = await runAcquire([
      "fetch",
      "--url",
      `${srv.baseUrl}/slow-epd.pdf`,
      "--mode",
      "http",
      "--kind",
      "file",
      "--timeout-sec",
      "2",
      "--out-dir",
      httpOut,
      "--json",
    ]);
    assert.equal(httpRes.code, 0, httpRes.stderr + httpRes.stdout);
    const httpJson = JSON.parse(httpRes.stdout);
    assert.equal(httpJson.status, "ok");
    assert.equal(httpJson.modeUsed, "http");
    assert.equal(httpJson.file.detectedFormat, "pdf");

    const headlessOut = path.join(root, "headless");
    const headlessRes = await runAcquire([
      "fetch",
      "--url",
      `${srv.baseUrl}/slow-download-page`,
      "--kind",
      "file",
      "--click-text",
      "Download Slow EPD",
      "--expected-ext",
      ".pdf",
      "--timeout-sec",
      "2",
      "--out-dir",
      headlessOut,
      "--json",
    ]);
    assert.equal(headlessRes.code, 0, headlessRes.stderr + headlessRes.stdout);
    const headlessJson = JSON.parse(headlessRes.stdout);
    assert.equal(headlessJson.status, "ok");
    assert.equal(headlessJson.modeUsed, "headless");
    assert.equal(headlessJson.file.detectedFormat, "pdf");
    assert.equal(headlessJson.file.filename, "slow-epd-report.pdf");
    assert.ok(headlessJson.timingsMs.total >= 2400);
  } finally {
    await srv.close();
    await rm(root, { recursive: true, force: true });
  }
});
