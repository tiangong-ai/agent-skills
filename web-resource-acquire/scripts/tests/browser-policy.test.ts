import assert from "node:assert/strict";
import { test } from "node:test";
import {
  browserRequestHeaders,
  createBrowserRequestPolicy,
} from "../lib/browser-network.ts";

test("browser custom headers stay on their approved origin", () => {
  const extra = {
    Authorization: "fixture-authorization",
    "X-Project-Key": "fixture-key",
  };
  assert.equal(
    browserRequestHeaders(
      "https://one.example/page",
      "https://one.example/file",
      {},
      extra,
    ).Authorization,
    "fixture-authorization",
  );
  assert.deepEqual(
    browserRequestHeaders(
      "https://one.example/page",
      "https://two.example/file",
      {
        Accept: "text/html",
        Cookie: "fixture-cookie",
        Referer: "https://one.example/page?format=html",
        "X-Project-Key": "fixture-key",
      },
      extra,
    ),
    { Accept: "text/html" },
  );
});

test("browser GET is fulfilled only through the pinned transport", async () => {
  const calls: Array<{ method: string; params: Record<string, unknown> }> = [];
  const requests: string[] = [];
  const policy = createBrowserRequestPolicy({
    initialUrl: "https://one.example/page",
    headers: {},
    allowPrivateIp: false,
    maxBytes: 1024,
    timeoutMs: 100,
    signal: new AbortController().signal,
    send: async (method, params) => {
      calls.push({ method, params });
    },
    request: async (url) => {
      requests.push(url);
      return new Response("fixture", {
        headers: { "content-type": "text/plain" },
      });
    },
  });
  await policy.handle({
    requestId: "fixture-request",
    request: { method: "GET", url: "https://one.example/page", headers: {} },
  });
  assert.deepEqual(requests, ["https://one.example/page"]);
  assert.equal(calls[0]?.method, "Fetch.fulfillRequest");
  assert.equal(
    Buffer.from(calls[0]!.params.body as string, "base64").toString(),
    "fixture",
  );
  policy.throwIfFailed();
});

test("browser unsupported methods stop before transport and produce handoff policy errors", async () => {
  let requests = 0;
  const calls: string[] = [];
  const policy = createBrowserRequestPolicy({
    initialUrl: "https://one.example/page",
    headers: {},
    allowPrivateIp: false,
    maxBytes: 1024,
    timeoutMs: 100,
    signal: new AbortController().signal,
    send: async (method) => {
      calls.push(method);
    },
    request: async () => {
      requests += 1;
      return new Response("fixture");
    },
  });
  await policy.handle({
    requestId: "fixture-request",
    request: { method: "POST", url: "https://one.example/form", headers: {} },
  });
  assert.equal(requests, 0);
  assert.deepEqual(calls, ["Fetch.failRequest"]);
  assert.throws(() => policy.throwIfFailed(), /GET/);
});

test("browser response byte limits apply before fulfillment", async () => {
  const calls: string[] = [];
  const policy = createBrowserRequestPolicy({
    initialUrl: "https://one.example/page",
    headers: {},
    allowPrivateIp: false,
    maxBytes: 4,
    timeoutMs: 100,
    signal: new AbortController().signal,
    send: async (method) => {
      calls.push(method);
    },
    request: async () => new Response("fixture"),
  });
  await policy.handle({
    requestId: "fixture-request",
    request: { method: "GET", url: "https://one.example/page", headers: {} },
  });
  assert.deepEqual(calls, ["Fetch.failRequest"]);
  assert.throws(() => policy.throwIfFailed(), /byte limit/);
});

import { EventEmitter } from "node:events";
import { PassThrough } from "node:stream";
import type { ChildProcess, spawn } from "node:child_process";
import { mkdir, mkdtemp, readdir, realpath, rm, stat, symlink } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import {
  launchHeadlessBrowser,
  resolveCdpWsUrl,
  resolveIsolatedTempRoot,
  runHeadlessAcquire,
} from "../lib/cdp.ts";
import type { FetchOptions } from "../lib/types.ts";

function fixtureOptions(outDir = "/unused-fixture-output"): FetchOptions {
  return {
    url: "http://127.0.0.1/fixture",
    outDir,
    mode: "headless",
    kind: "page",
    waitMs: 0,
    timeoutSec: 1,
    maxTotalSec: 2,
    maxBytes: 4096,
    allowHeaded: false,
    notify: false,
    waitTimeoutSec: 1,
    aiTargeted: false,
    captureNetwork: false,
    allowPrivateIp: true,
    headers: {},
    savePage: false,
    overwrite: false,
    keepTmp: false,
    cdpUrl: "ws://127.0.0.1/devtools/browser/fixture",
  };
}

test("production shared CDP returns handoff without connecting, even with private-address opt-in", async () => {
  const options = { ...fixtureOptions(), url: "https://one.example/page" };
  const result = await runHeadlessAcquire(options, "fixture", Date.now());
  assert.equal(result.status, "escalation_required");
  assert.equal(result.errorCode, "CDP_ISOLATION_REQUIRED");
});

test("CDP discovery disables automatic redirects", async (t) => {
  let redirect: RequestRedirect | undefined;
  t.mock.method(
    globalThis,
    "fetch",
    async (
      _url: Parameters<typeof fetch>[0],
      init?: Parameters<typeof fetch>[1],
    ) => {
      redirect = init?.redirect;
      return new Response(null, {
        status: 302,
        headers: { location: "/new-version" },
      });
    },
  );
  await assert.rejects(
    resolveCdpWsUrl("http://127.0.0.1:9222", 100),
    /HTTP 302/,
  );
  assert.equal(redirect, "manual");
});

test("startup timeout reclaims the browser child and installs native network restrictions", async () => {
  const child = Object.assign(new EventEmitter(), {
    stdout: new PassThrough(),
    stderr: new PassThrough(),
    exitCode: null as number | null,
    signalCode: null as NodeJS.Signals | null,
    kill: (_signal?: NodeJS.Signals) => true,
  });
  let killed = false;
  let argumentsUsed: string[] = [];
  child.kill = () => {
    killed = true;
    child.exitCode = 0;
    child.emit("exit", 0, null);
    return true;
  };
  const spawnFixture = ((_binary: string, args: string[]) => {
    argumentsUsed = args;
    return child as unknown as ChildProcess;
  }) as typeof spawn;
  await assert.rejects(
    launchHeadlessBrowser(
      { executablePath: "/fixture-browser", isHeadlessShell: false },
      "/fixture-profile",
      10,
      "http://127.0.0.1:9123",
      spawnFixture,
    ),
    /Timed out/,
  );
  assert.equal(killed, true);
  for (const flag of [
    "--proxy-bypass-list=<-loopback>",
    "--host-resolver-rules=MAP * ~NOTFOUND",
    "--disable-quic",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
  ]) {
    assert.ok(argumentsUsed.includes(flag));
  }
});

class FixtureWebSocket extends EventTarget {
  static mainStatus = 200;
  static foreignDownload = false;
  static commands: Array<{
    method: string;
    params: Record<string, unknown>;
    sessionId?: string;
  }> = [];
  constructor(_url: string) {
    super();
    queueMicrotask(() => this.dispatchEvent(new Event("open")));
  }
  send(raw: string) {
    const message = JSON.parse(raw);
    FixtureWebSocket.commands.push(message);
    let result: unknown = {};
    if (message.method === "Target.createBrowserContext")
      result = { browserContextId: "fixture-context" };
    if (message.method === "Target.createTarget")
      result = { targetId: "fixture-target" };
    if (message.method === "Target.attachToTarget")
      result = { sessionId: "fixture-session" };
    if (message.method === "Page.getFrameTree")
      result = { frameTree: { frame: { id: "fixture-frame" } } };
    if (message.method === "Runtime.evaluate")
      result = {
        result: {
          value: {
            finalUrl: "http://127.0.0.1/fixture",
            title: "Fixture report",
            html: "<html><body><h1>Fixture report</h1><p>Controlled offline fixture content.</p></body></html>",
            text: "Fixture report. Controlled offline fixture content.",
            links: [],
          },
        },
      };
    queueMicrotask(() => {
      this.dispatchEvent(
        new MessageEvent("message", {
          data: JSON.stringify({ id: message.id, result }),
        }),
      );
      if (message.method === "Page.navigate") {
        this.dispatchEvent(
          new MessageEvent("message", {
            data: JSON.stringify({
              method: "Network.responseReceived",
              sessionId: "fixture-session",
              params: {
                type: "Document",
                frameId: "fixture-frame",
                response: {
                  status: FixtureWebSocket.mainStatus,
                  mimeType: "text/html",
                  url: "http://127.0.0.1/fixture?format=html",
                },
              },
            }),
          }),
        );
        if (FixtureWebSocket.foreignDownload)
          this.dispatchEvent(
            new MessageEvent("message", {
              data: JSON.stringify({
                method: "Browser.downloadWillBegin",
                params: {
                  frameId: "other-fixture-frame",
                  guid: "other-fixture-download",
                  url: "http://127.0.0.1/other.pdf",
                },
              }),
            }),
          );
        this.dispatchEvent(
          new MessageEvent("message", {
            data: JSON.stringify({
              method: "Page.loadEventFired",
              sessionId: "fixture-session",
              params: {},
            }),
          }),
        );
      }
    });
  }
  close() {
    this.dispatchEvent(new Event("close"));
  }
}

test("fixture CDP uses an exclusive context and no-save-page writes no page artifacts", async (t) => {
  const outDir = await mkdtemp(path.join(os.tmpdir(), "wra-browser-policy-"));
  FixtureWebSocket.commands = [];
  const originalWebSocket = globalThis.WebSocket;
  globalThis.WebSocket = FixtureWebSocket as unknown as typeof WebSocket;
  try {
    const result = await runHeadlessAcquire(
      fixtureOptions(outDir),
      "fixture-run",
      Date.now(),
    );
    assert.equal(result.status, "ok", JSON.stringify(result));
    assert.equal(result.page?.htmlPath, undefined);
    assert.equal(result.manifestPath, undefined);
    assert.deepEqual(await readdir(outDir), []);
    const commands = FixtureWebSocket.commands;
    const downloadCommands = commands.filter(
      (c) => c.method === "Browser.setDownloadBehavior",
    );
    assert.equal(downloadCommands.length, 1);
    assert.equal(
      downloadCommands[0]?.params.browserContextId,
      "fixture-context",
    );
    assert.equal(
      commands.find((c) => c.method === "Target.createTarget")?.params
        .browserContextId,
      "fixture-context",
    );
    assert.equal(
      commands.find((c) => c.method === "Target.disposeBrowserContext")?.params
        .browserContextId,
      "fixture-context",
    );
    assert.ok(commands.some((c) => c.method === "Fetch.enable"));
    assert.ok(
      !commands.some((c) => c.method === "Network.setExtraHTTPHeaders"),
    );
  } finally {
    globalThis.WebSocket = originalWebSocket;
    await rm(outDir, { recursive: true, force: true });
  }
});

test("browser response stall aborts even when a response stream produces no bytes", async () => {
  const policy = createBrowserRequestPolicy({
    initialUrl: "https://one.example/page",
    headers: {},
    allowPrivateIp: false,
    maxBytes: 1024,
    timeoutMs: 15,
    signal: new AbortController().signal,
    send: async () => {},
    request: async () =>
      new Response(new ReadableStream({ start() {}, cancel() {} })),
  });
  await policy.handle({
    requestId: "fixture-request",
    request: { method: "GET", url: "https://one.example/page", headers: {} },
  });
  assert.throws(() => policy.throwIfFailed(), /stalled/);
});

test("active slow browser response resets the activity timeout", async () => {
  let timer: ReturnType<typeof setInterval>;
  const policy = createBrowserRequestPolicy({
    initialUrl: "https://one.example/page",
    headers: {},
    allowPrivateIp: false,
    maxBytes: 1024,
    timeoutMs: 40,
    signal: new AbortController().signal,
    send: async () => {},
    request: async () =>
      new Response(
        new ReadableStream({
          start(controller) {
            let count = 0;
            timer = setInterval(() => {
              controller.enqueue(Buffer.from("fixture"));
              if (++count === 12) {
                clearInterval(timer);
                controller.close();
              }
            }, 5);
          },
          cancel() {
            clearInterval(timer);
          },
        }),
      ),
  });
  await policy.handle({
    requestId: "fixture-request",
    request: { method: "GET", url: "https://one.example/page", headers: {} },
  });
  policy.throwIfFailed();
});

import { createBrowserNetworkBarrier } from "../lib/browser-network.ts";
import http from "node:http";
import { waitForDownloadWithStallTimeout } from "../lib/cdp.ts";

test("native browser network barrier denies requests without forwarding", async () => {
  let refused = 0;
  const barrier = await createBrowserNetworkBarrier(() => {
    refused += 1;
  });
  try {
    const status = await new Promise<number | undefined>((resolve, reject) => {
      http
        .get(barrier.proxyUrl, (response) => {
          response.resume();
          resolve(response.statusCode);
        })
        .once("error", reject);
    });
    assert.equal(status, 403);
    assert.equal(refused, 1);
  } finally {
    await barrier.close();
  }
});

test("download hard cap still expires while activity continues", async () => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "wra-download-policy-"));
  const state = {
    guid: "fixture",
    url: "http://127.0.0.1/file",
    suggestedFilename: "fixture.pdf",
    state: "inProgress" as const,
    receivedBytes: 0,
    totalBytes: 1024,
    startedAtMs: Date.now(),
    lastProgressAtMs: Date.now(),
  };
  const timer = setInterval(() => {
    state.receivedBytes += 1;
    state.lastProgressAtMs = Date.now();
  }, 5);
  const started = Date.now();
  try {
    await assert.rejects(
      waitForDownloadWithStallTimeout({
        downloads: new Map([["fixture", state]]),
        downloadDonePromise: new Promise(() => {}),
        downloadPath: dir,
        stallTimeoutMs: 100,
        maxTotalMs: 20,
        maxBytes: 1024,
      }),
      /hard cap/,
    );
    assert.ok(Date.now() - started < 150);
  } finally {
    clearInterval(timer);
    await rm(dir, { recursive: true, force: true });
  }
});

test("collision-renamed browser page companions share the committed basename", async () => {
  const outDir = await mkdtemp(
    path.join(os.tmpdir(), "wra-browser-collision-"),
  );
  const originalWebSocket = globalThis.WebSocket;
  globalThis.WebSocket = FixtureWebSocket as unknown as typeof WebSocket;
  try {
    const options = { ...fixtureOptions(outDir), savePage: true };
    const first = await runHeadlessAcquire(
      options,
      "fixture-first",
      Date.now(),
    );
    const second = await runHeadlessAcquire(
      options,
      "fixture-second",
      Date.now(),
    );
    assert.equal(first.status, "ok");
    assert.equal(second.status, "ok", JSON.stringify(second));
    assert.notEqual(first.page?.htmlPath, second.page?.htmlPath);
    const committedStem = path.parse(second.page!.htmlPath!).name;
    assert.equal(path.parse(second.page!.textPath!).name, committedStem);
    assert.equal(
      path.basename(second.page!.linksPath!),
      committedStem + ".links.json",
    );
  } finally {
    globalThis.WebSocket = originalWebSocket;
    await rm(outDir, { recursive: true, force: true });
  }
});

test("browser GETs wait for capacity instead of failing a normal resource burst", async () => {
  let requested = 0;
  let finishFirst: ((response: Response) => void) | undefined;
  const policy = createBrowserRequestPolicy({
    initialUrl: "https://one.example/page",
    headers: {},
    allowPrivateIp: false,
    maxBytes: 1024,
    timeoutMs: 100,
    signal: new AbortController().signal,
    maxConcurrentRequests: 1,
    send: async () => {},
    request: async () => {
      requested += 1;
      if (requested === 1)
        return await new Promise<Response>((resolve) => {
          finishFirst = resolve;
        });
      return new Response("fixture");
    },
  });
  const params = {
    requestId: "fixture-request",
    request: { method: "GET", url: "https://one.example/page", headers: {} },
  };
  const first = policy.handle(params);
  await Promise.resolve();
  const second = policy.handle({
    ...params,
    requestId: "second-fixture-request",
  });
  assert.equal(requested, 1);
  finishFirst!(new Response("fixture"));
  await Promise.all([first, second]);
  assert.equal(requested, 2);
  policy.throwIfFailed();
});

test("browser shared response buffer budget is bounded across GETs", async () => {
  const policy = createBrowserRequestPolicy({
    initialUrl: "https://one.example/page",
    headers: {},
    allowPrivateIp: false,
    maxBytes: 1024,
    maxBufferedBytes: 3,
    timeoutMs: 100,
    signal: new AbortController().signal,
    send: async () => {},
    request: async () =>
      new Response(
        new ReadableStream({
          start(controller) {
            controller.enqueue(Buffer.from("ok"));
          },
          cancel() {},
        }),
      ),
  });
  const params = {
    requestId: "fixture-request",
    request: { method: "GET", url: "https://one.example/page", headers: {} },
  };
  const first = policy.handle(params);
  await new Promise((resolve) => setTimeout(resolve, 5));
  await policy.handle({ ...params, requestId: "second-fixture-request" });
  await first;
  assert.throws(() => policy.throwIfFailed(), /buffered response byte limit/);
});

test("ordinary XHR PDF responses are fulfilled without claiming a document download", async () => {
  let documents = 0;
  const calls: string[] = [];
  const policy = createBrowserRequestPolicy({
    initialUrl: "https://one.example/page",
    headers: {},
    allowPrivateIp: false,
    maxBytes: 1024,
    timeoutMs: 100,
    signal: new AbortController().signal,
    send: async (method) => {
      calls.push(method);
    },
    request: async () =>
      new Response("fixture", {
        headers: { "content-type": "application/pdf" },
      }),
    onDocument: async () => {
      documents += 1;
      return true;
    },
  });
  await policy.handle({
    requestId: "fixture-request",
    resourceType: "XHR",
    request: {
      method: "GET",
      url: "https://one.example/chart.pdf",
      headers: {},
    },
  });
  assert.equal(documents, 0);
  assert.deepEqual(calls, ["Fetch.fulfillRequest"]);
});

test("a final HTTP 400 browser document is rejected before page persistence", async () => {
  const outDir = await mkdtemp(path.join(os.tmpdir(), "wra-browser-status-"));
  const original = globalThis.WebSocket;
  globalThis.WebSocket = FixtureWebSocket as unknown as typeof WebSocket;
  FixtureWebSocket.mainStatus = 400;
  try {
    const result = await runHeadlessAcquire(
      { ...fixtureOptions(outDir), savePage: true },
      "fixture-run",
      Date.now(),
    );
    assert.equal(result.status, "error");
    assert.equal(result.errorCode, "HTTP_400");
    assert.deepEqual(await readdir(outDir), []);
  } finally {
    FixtureWebSocket.mainStatus = 200;
    globalThis.WebSocket = original;
    await rm(outDir, { recursive: true, force: true });
  }
});

test("a concurrent other-frame download is outside the task and network URL metadata is projected", async () => {
  const outDir = await mkdtemp(path.join(os.tmpdir(), "wra-browser-scope-"));
  const original = globalThis.WebSocket;
  globalThis.WebSocket = FixtureWebSocket as unknown as typeof WebSocket;
  FixtureWebSocket.foreignDownload = true;
  try {
    const result = await runHeadlessAcquire(
      { ...fixtureOptions(outDir), captureNetwork: true },
      "fixture-run",
      Date.now(),
    );
    assert.equal(result.status, "ok");
    assert.equal(result.file, undefined);
    assert.equal(result.networkResources?.[0]?.url, "http://127.0.0.1/fixture");
  } finally {
    FixtureWebSocket.foreignDownload = false;
    globalThis.WebSocket = original;
    await rm(outDir, { recursive: true, force: true });
  }
});

test("browser queue overflow stops admitted and waiting GETs", async () => {
  let requested = 0;
  const policy = createBrowserRequestPolicy({
    initialUrl: "https://one.example/page",
    headers: {},
    allowPrivateIp: false,
    maxBytes: 1024,
    timeoutMs: 100,
    signal: new AbortController().signal,
    maxConcurrentRequests: 1,
    maxQueuedRequests: 1,
    send: async () => {},
    request: async () => {
      requested += 1;
      return new Promise(() => {});
    },
  });
  const params = {
    requestId: "fixture-request",
    request: { method: "GET", url: "https://one.example/page", headers: {} },
  };
  const first = policy.handle(params);
  await Promise.resolve();
  const second = policy.handle({
    ...params,
    requestId: "second-fixture-request",
  });
  const third = policy.handle({
    ...params,
    requestId: "third-fixture-request",
  });
  await Promise.all([first, second, third]);
  assert.equal(requested, 1);
  assert.throws(() => policy.throwIfFailed(), /queued GET limit/);
});

test("browser total abort clears queued requests without starting their transport", async () => {
  let requested = 0;
  const controller = new AbortController();
  const policy = createBrowserRequestPolicy({
    initialUrl: "https://one.example/page",
    headers: {},
    allowPrivateIp: false,
    maxBytes: 1024,
    timeoutMs: 100,
    signal: controller.signal,
    maxConcurrentRequests: 1,
    send: async () => {},
    request: async () => {
      requested += 1;
      return new Promise(() => {});
    },
  });
  const params = {
    requestId: "fixture-request",
    request: { method: "GET", url: "https://one.example/page", headers: {} },
  };
  const first = policy.handle(params);
  await Promise.resolve();
  const second = policy.handle({
    ...params,
    requestId: "second-fixture-request",
  });
  controller.abort(new Error("Fixture total deadline"));
  await Promise.all([first, second]);
  assert.equal(requested, 1);
  assert.throws(() => policy.throwIfFailed(), /total deadline/);
});

test("a noncritical missing subresource is fulfilled as 404 without failing the page policy", async () => {
  const codes: unknown[] = [];
  const policy = createBrowserRequestPolicy({
    initialUrl: "https://one.example/page",
    headers: {},
    allowPrivateIp: false,
    maxBytes: 1024,
    timeoutMs: 100,
    signal: new AbortController().signal,
    send: async (method, params) => {
      if (method === "Fetch.fulfillRequest") codes.push(params.responseCode);
    },
    request: async () =>
      new Response("Fixture image not present", { status: 404 }),
  });
  await policy.handle({
    requestId: "fixture-request",
    resourceType: "Image",
    request: {
      method: "GET",
      url: "https://one.example/image.png",
      headers: {},
    },
  });
  assert.deepEqual(codes, [404]);
  policy.throwIfFailed();
});

test("headless temporary run dir is created under os.tmpdir() outside --out-dir and cleaned up", async () => {
  const outDir = await mkdtemp(path.join(os.tmpdir(), "wra-out-isolation-"));
  const canonicalTmpRoot = await realpath(os.tmpdir());
  const canonicalOutDir = await realpath(outDir);
  let outEntriesDuringRun: string[] | null = null;
  let observedDownloadPath: string | null = null;
  let observedTmpRunMode: number | null = null;
  let keptDirToClean: string | null = null;

  class ObservingWebSocket extends FixtureWebSocket {
    send(raw: string) {
      const message = JSON.parse(raw);
      if (message.method === "Browser.setDownloadBehavior") {
        observedDownloadPath = String(message.params.downloadPath ?? "");
        const tmpRunDir = path.dirname(observedDownloadPath);
        Promise.all([readdir(outDir), stat(tmpRunDir)])
          .then(([entries, st]) => {
            outEntriesDuringRun = entries;
            observedTmpRunMode = st.mode & 0o777;
            super.send(raw);
          })
          .catch(() => super.send(raw));
        return;
      }
      super.send(raw);
    }
  }

  const originalWebSocket = globalThis.WebSocket;
  globalThis.WebSocket = ObservingWebSocket as unknown as typeof WebSocket;
  try {
    const result = await runHeadlessAcquire(
      fixtureOptions(outDir),
      "isolation-normal",
      Date.now(),
    );
    assert.equal(result.status, "ok", JSON.stringify(result));
    assert.equal(result.tmpDir, undefined, "tmpDir must be omitted when keepTmp is false");
    assert.ok(observedDownloadPath, "Browser.setDownloadBehavior must receive a downloadPath");
    const tmpRunDir = path.resolve(path.dirname(observedDownloadPath!));
    assert.equal(
      path.dirname(tmpRunDir),
      canonicalTmpRoot,
      `temp run dir ${tmpRunDir} must live directly under canonical os.tmpdir() (${canonicalTmpRoot})`,
    );
    assert.ok(
      path.basename(tmpRunDir).startsWith("wra-"),
      `temp run dir basename must use short 'wra-' prefix, got ${path.basename(tmpRunDir)}`,
    );
    assert.ok(
      tmpRunDir !== canonicalOutDir &&
        !tmpRunDir.startsWith(canonicalOutDir + path.sep),
      `temp run dir ${tmpRunDir} must not reside inside --out-dir (${canonicalOutDir})`,
    );
    assert.deepEqual(
      outEntriesDuringRun,
      [],
      "--out-dir must remain completely free of temporary directories during execution",
    );
    if (process.platform !== "win32") {
      assert.equal(observedTmpRunMode, 0o700, "temp run dir must have 0o700 permissions");
    }
    await assert.rejects(
      stat(tmpRunDir),
      { code: "ENOENT" },
      "temp run dir must be removed on normal exit when keepTmp is false",
    );

    // Verify --keep-tmp preserves the OS temp run dir outside --out-dir and exposes tmpDir
    observedDownloadPath = null;
    const kept = await runHeadlessAcquire(
      { ...fixtureOptions(outDir), keepTmp: true },
      "isolation-kept",
      Date.now(),
    );
    assert.equal(kept.status, "ok", JSON.stringify(kept));
    assert.ok(kept.tmpDir, "keepTmp=true must expose tmpDir on AcquireResult");
    keptDirToClean = await realpath(kept.tmpDir!);
    assert.equal(path.dirname(keptDirToClean), canonicalTmpRoot);
    assert.ok(!keptDirToClean.startsWith(canonicalOutDir + path.sep));
    assert.equal((await stat(keptDirToClean)).isDirectory(), true);
    assert.deepEqual(await readdir(outDir), []);
  } finally {
    globalThis.WebSocket = originalWebSocket;
    if (keptDirToClean) {
      await rm(keptDirToClean, { recursive: true, force: true });
    }
    await rm(outDir, { recursive: true, force: true });
  }
});

test("resolveIsolatedTempRoot rejects equal, nested, and symlink-aliased overlapping temp roots", async () => {
  const root = await mkdtemp(path.join(os.tmpdir(), "wra-overlap-"));
  const outDir = path.join(root, "out");
  const nestedTmp = path.join(outDir, "tmp");
  const siblingTmp = path.join(root, "tmp");
  const aliasTmp = path.join(root, "tmp-alias");
  await mkdir(nestedTmp, { recursive: true });
  await mkdir(siblingTmp, { recursive: true });
  await symlink(outDir, aliasTmp);
  try {
    // Sibling temp root outside outDir is allowed
    assert.equal(
      await resolveIsolatedTempRoot(outDir, siblingTmp),
      await realpath(siblingTmp),
    );
    // outDir inside parent tmp root is allowed
    assert.equal(
      await resolveIsolatedTempRoot(outDir, root),
      await realpath(root),
    );
    // Equal, nested, and symlink-aliased temp roots inside outDir are rejected
    await assert.rejects(
      resolveIsolatedTempRoot(outDir, outDir),
      /outside --out-dir/,
    );
    await assert.rejects(
      resolveIsolatedTempRoot(outDir, nestedTmp),
      /outside --out-dir/,
    );
    await assert.rejects(
      resolveIsolatedTempRoot(outDir, aliasTmp),
      /outside --out-dir/,
    );
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("launchHeadlessBrowser isolates browser temp environment variables including MAC_CHROMIUM_TMPDIR", async () => {
  const child = Object.assign(new EventEmitter(), {
    stdout: new PassThrough(),
    stderr: new PassThrough(),
    exitCode: null as number | null,
    signalCode: null as NodeJS.Signals | null,
    kill: () => {
      child.exitCode = 0;
      child.emit("exit", 0, null);
      return true;
    },
  });
  let spawnedEnv: NodeJS.ProcessEnv | undefined;
  const spawnFixture = ((_binary: string, _args: string[], opts?: { env?: NodeJS.ProcessEnv }) => {
    spawnedEnv = opts?.env;
    return child as unknown as ChildProcess;
  }) as unknown as typeof spawn;

  const prevMacTmp = process.env.MAC_CHROMIUM_TMPDIR;
  process.env.MAC_CHROMIUM_TMPDIR = "/unsafe/out-dir";
  try {
    await assert.rejects(
      launchHeadlessBrowser(
        { executablePath: "/fixture-browser", isHeadlessShell: false },
        "/safe/tmp/wra-123/profile",
        10,
        "http://127.0.0.1:9123",
        spawnFixture,
        "/safe/tmp",
      ),
      /Timed out/,
    );
    assert.equal(spawnedEnv?.TMPDIR, "/safe/tmp");
    assert.equal(spawnedEnv?.TEMP, "/safe/tmp");
    assert.equal(spawnedEnv?.TMP, "/safe/tmp");
    if (process.platform === "darwin") {
      assert.equal(spawnedEnv?.MAC_CHROMIUM_TMPDIR, "/safe/tmp");
    } else {
      assert.equal(spawnedEnv?.MAC_CHROMIUM_TMPDIR, undefined);
    }
  } finally {
    if (prevMacTmp === undefined) delete process.env.MAC_CHROMIUM_TMPDIR;
    else process.env.MAC_CHROMIUM_TMPDIR = prevMacTmp;
  }
});
