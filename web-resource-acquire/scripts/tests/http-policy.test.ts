import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdtemp, readdir, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { runHttpAcquire } from "../lib/http.ts";

test("HTTP respects response status, server filenames and page persistence", async () => {
  const server = createServer((req, res) => {
    if (req.url === "/export") {
      res.writeHead(200, {
        "content-type": "text/csv",
        "content-disposition": 'attachment; filename="inventory.csv"',
      });
      res.end("country,year\nCN,2025\n");
    } else if (req.url === "/page") {
      res.writeHead(200, { "content-type": "text/html" });
      res.end(
        "<article>This public report contains inventory estimates for the reporting period.</article>",
      );
    } else {
      res.writeHead(400, { "content-type": "application/json" });
      res.end('{"message":"missing parameters"}');
    }
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const outDir = await mkdtemp(join(tmpdir(), "wra-http-policy-"));
  try {
    const base =
      "http://127.0.0.1:" + (server.address() as { port: number }).port;
    const fetchFixture = (route: string, options = {}) =>
      runHttpAcquire(
        {
          url: base + route,
          mode: "http",
          kind: "file",
          outDir,
          allowPrivateIp: true,
          maxBytes: 65536,
          timeoutSec: 3,
          headers: {},
          savePage: false,
          overwrite: false,
          ...options,
        } as Parameters<typeof runHttpAcquire>[0],
        "fixture",
        Date.now(),
      );
    assert.equal((await fetchFixture("/error")).status, "error");
    assert.equal((await fetchFixture("/page", { kind: "page" })).status, "ok");
    assert.deepEqual(await readdir(outDir), []);
    assert.equal(
      (await fetchFixture("/page", { kind: "page", waitSelector: "article" }))
        .recommendedMode,
      "headless",
    );
    const csv = await fetchFixture("/export");
    assert.equal(csv.status, "ok");
    assert.equal(csv.file?.filename, "inventory.csv");
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve) => server.close(() => resolve()));
    await rm(outDir, { recursive: true, force: true });
  }
});

test("a redirect keeps task headers on their original origin and omits query data from the receipt", async () => {
  const editions: Array<string | undefined> = [];
  const final = createServer((req, res) => {
    editions.push(req.headers["x-edition"] as string | undefined);
    res.writeHead(200, {
      "content-type": "text/csv",
      "content-disposition": 'attachment; filename="report.csv"',
    });
    res.end("country,year\nCN,2025\n");
  });
  await new Promise<void>((resolve) => final.listen(0, "127.0.0.1", resolve));
  const origin = createServer((req, res) => {
    editions.push(req.headers["x-edition"] as string | undefined);
    res.writeHead(302, {
      location: `http://127.0.0.1:${(final.address() as { port: number }).port}/report?edition=2025`,
    });
    res.end();
  });
  await new Promise<void>((resolve) => origin.listen(0, "127.0.0.1", resolve));
  const outDir = await mkdtemp(join(tmpdir(), "wra-redirect-"));
  try {
    const url = `http://127.0.0.1:${(origin.address() as { port: number }).port}/report?edition=2025`;
    const result = await runHttpAcquire(
      {
        url,
        mode: "http",
        kind: "file",
        outDir,
        allowPrivateIp: true,
        maxBytes: 4096,
        timeoutSec: 3,
        headers: { "x-edition": "2025" },
        savePage: false,
        overwrite: false,
      } as Parameters<typeof runHttpAcquire>[0],
      "edition",
      Date.now(),
    );
    assert.equal(result.status, "ok");
    assert.deepEqual(editions, ["2025", undefined]);
    assert.equal(new URL(result.finalUrl!).search, "");
    assert.equal(new URL(result.requestedUrl).search, "");
  } finally {
    await Promise.all(
      [origin, final].map(
        (s) => new Promise<void>((resolve) => s.close(() => resolve())),
      ),
    );
    await rm(outDir, { recursive: true, force: true });
  }
});
