import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { randomUUID } from "node:crypto";
import { existsSync, readdirSync, statSync } from "node:fs";
import { chmod, mkdir, mkdtemp, realpath, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import type {
  AcquireAttempt,
  AcquireResult,
  ExtractedLink,
  FetchOptions,
  NetworkResourceEntry,
} from "./types.ts";
import { htmlToCleanMarkdown } from "./markdown.ts";
import {
  assertPublicUrl,
  SsrfBlockedError,
  validateLoopbackCdpUrl,
} from "./ssrf.ts";
import { evidenceUrl } from "./transport.ts";
import {
  createBrowserNetworkBarrier,
  createBrowserRequestPolicy,
  BrowserPolicyError,
} from "./browser-network.ts";
import {
  commitFileWithManifest,
  commitPageWithManifest,
  deriveFilenameFromResponse,
  detectChallengeInHtml,
  detectSoftNotFoundInHtml,
  ensureSafeOutDir,
  extractLinksFromHtml,
  inspectFileBytes,
  normalizeExtension,
  readFileBytesBounded,
  sanitizeFilename,
  writeAtomicallyInDir,
} from "./validate.ts";

export interface DiscoveredBrowser {
  executablePath: string;
  isHeadlessShell: boolean;
}

function findPlaywrightChromium(
  preferHeadlessShell: boolean,
): DiscoveredBrowser | null {
  const cacheDirs = [
    path.join(os.homedir(), "Library", "Caches", "ms-playwright"),
    path.join(os.homedir(), ".cache", "ms-playwright"),
  ];

  for (const cacheDir of cacheDirs) {
    if (!existsSync(cacheDir)) continue;
    let entries: string[];
    try {
      entries = readdirSync(cacheDir).sort().reverse();
    } catch {
      continue;
    }

    if (!preferHeadlessShell) {
      for (const entry of entries) {
        if (!entry.startsWith("chromium-")) continue;
        const candidates = [
          path.join(
            cacheDir,
            entry,
            "chrome-mac-arm64",
            "Google Chrome for Testing.app",
            "Contents",
            "MacOS",
            "Google Chrome for Testing",
          ),
          path.join(
            cacheDir,
            entry,
            "chrome-mac",
            "Chromium.app",
            "Contents",
            "MacOS",
            "Chromium",
          ),
          path.join(cacheDir, entry, "chrome-linux", "chrome"),
        ];
        for (const candidate of candidates) {
          if (existsSync(candidate)) {
            return { executablePath: candidate, isHeadlessShell: false };
          }
        }
      }
    }

    if (preferHeadlessShell) {
      for (const entry of entries) {
        if (!entry.startsWith("chromium_headless_shell-")) continue;
        const candidates = [
          path.join(
            cacheDir,
            entry,
            "chrome-headless-shell-mac-arm64",
            "chrome-headless-shell",
          ),
          path.join(
            cacheDir,
            entry,
            "chrome-headless-shell-mac-x64",
            "chrome-headless-shell",
          ),
          path.join(
            cacheDir,
            entry,
            "chrome-headless-shell-linux",
            "chrome-headless-shell",
          ),
        ];
        for (const candidate of candidates) {
          if (existsSync(candidate)) {
            return { executablePath: candidate, isHeadlessShell: true };
          }
        }
      }
    }
  }
  return null;
}

/**
 * Discover local Chrome/Chromium binary without downloading anything at runtime.
 */
export function discoverBrowserBinary(
  override?: string,
): DiscoveredBrowser | null {
  const explicit = override ?? process.env.WEB_RESOURCE_ACQUIRE_BROWSER_BIN;
  if (explicit) {
    const resolved = path.resolve(explicit);
    if (existsSync(resolved) && statSync(resolved).isFile()) {
      return {
        executablePath: resolved,
        isHeadlessShell: path
          .basename(resolved)
          .includes("chrome-headless-shell"),
      };
    }
    return null;
  }

  if (process.platform === "darwin") {
    const macCandidates = [
      "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
      "/Applications/Chromium.app/Contents/MacOS/Chromium",
      "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ];
    for (const candidate of macCandidates) {
      if (existsSync(candidate)) {
        return { executablePath: candidate, isHeadlessShell: false };
      }
    }
    return findPlaywrightChromium(false) ?? findPlaywrightChromium(true);
  }

  if (process.platform === "win32") {
    const winCandidates = [
      "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
      "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
      "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
    ];
    for (const candidate of winCandidates) {
      if (existsSync(candidate)) {
        return { executablePath: candidate, isHeadlessShell: false };
      }
    }
    return null;
  }

  const linuxNames = [
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
  ];
  for (const binName of linuxNames) {
    const res = spawnSync("which", [binName], {
      encoding: "utf8",
      shell: false,
    });
    if (res.status === 0 && res.stdout.trim()) {
      return {
        executablePath: res.stdout.trim().split("\n")[0]!,
        isHeadlessShell: false,
      };
    }
  }
  return findPlaywrightChromium(false) ?? findPlaywrightChromium(true);
}

interface PendingRpc {
  resolve: (value: unknown) => void;
  reject: (err: Error) => void;
  timer: ReturnType<typeof setTimeout>;
}

type CdpEventHandler = (
  params: Record<string, unknown>,
  sessionId?: string,
) => void;

class CdpClient {
  private ws: WebSocket;
  private nextId = 1;
  private pending = new Map<number, PendingRpc>();
  private listeners = new Map<string, Set<CdpEventHandler>>();
  private closed = false;
  private deadlineAt = Number.POSITIVE_INFINITY;

  private constructor(ws: WebSocket) {
    this.ws = ws;
    this.ws.addEventListener("message", (event) => {
      const raw =
        typeof event.data === "string" ? event.data : String(event.data);
      let msg: Record<string, unknown>;
      try {
        msg = JSON.parse(raw) as Record<string, unknown>;
      } catch {
        return;
      }

      if (typeof msg.id === "number") {
        const entry = this.pending.get(msg.id);
        if (!entry) return;
        this.pending.delete(msg.id);
        clearTimeout(entry.timer);
        if (msg.error && typeof msg.error === "object") {
          const errObj = msg.error as Record<string, unknown>;
          entry.reject(
            new Error(String(errObj.message ?? JSON.stringify(errObj))),
          );
        } else {
          entry.resolve(msg.result);
        }
        return;
      }

      if (typeof msg.method === "string") {
        const handlers = this.listeners.get(msg.method);
        if (!handlers) return;
        const params =
          msg.params && typeof msg.params === "object"
            ? (msg.params as Record<string, unknown>)
            : {};
        const sessionId =
          typeof msg.sessionId === "string" ? msg.sessionId : undefined;
        for (const handler of handlers) {
          handler(params, sessionId);
        }
      }
    });

    this.ws.addEventListener("close", () => {
      this.closed = true;
      for (const [id, entry] of this.pending.entries()) {
        clearTimeout(entry.timer);
        entry.reject(new Error("CDP WebSocket closed before response."));
        this.pending.delete(id);
      }
    });
  }

  static async connect(wsUrl: string, timeoutMs: number): Promise<CdpClient> {
    return await new Promise((resolve, reject) => {
      const ws = new WebSocket(wsUrl);
      const timer = setTimeout(() => {
        ws.close();
        reject(new Error(`Timed out connecting to CDP endpoint: ${wsUrl}`));
      }, timeoutMs);

      ws.addEventListener("open", () => {
        clearTimeout(timer);
        resolve(new CdpClient(ws));
      });
      ws.addEventListener("error", (ev) => {
        clearTimeout(timer);
        reject(
          new Error(
            `CDP WebSocket connection error: ${String((ev as { message?: string }).message ?? "error")}`,
          ),
        );
      });
    });
  }

  setDeadline(deadlineAt: number): void {
    this.deadlineAt = deadlineAt;
  }

  on(method: string, handler: CdpEventHandler): () => void {
    let set = this.listeners.get(method);
    if (!set) {
      set = new Set();
      this.listeners.set(method, set);
    }
    set.add(handler);
    return () => {
      set?.delete(handler);
    };
  }

  send<T = Record<string, unknown>>(
    method: string,
    params?: Record<string, unknown>,
    sessionId?: string,
    timeoutMs = 30000,
  ): Promise<T> {
    if (this.closed) {
      return Promise.reject(new Error(`CDP closed before sending ${method}`));
    }
    timeoutMs = Math.min(timeoutMs, this.deadlineAt - Date.now());
    if (timeoutMs <= 0)
      return Promise.reject(
        new Error("Browser acquisition exceeded its hard cap."),
      );
    const id = this.nextId++;
    const payload: Record<string, unknown> = { id, method };
    if (params) payload.params = params;
    if (sessionId) payload.sessionId = sessionId;

    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`CDP command timed out (${method})`));
      }, timeoutMs);
      this.pending.set(id, {
        resolve: resolve as (v: unknown) => void,
        reject,
        timer,
      });
      this.ws.send(JSON.stringify(payload));
    });
  }

  async close(): Promise<void> {
    if (!this.closed) {
      this.closed = true;
      try {
        this.ws.close();
      } catch {
        // ignore
      }
    }
  }
}

export async function resolveIsolatedTempRoot(
  safeOutDir: string,
  candidateTmpDir: string = os.tmpdir(),
): Promise<string> {
  const canonicalOutDir = await realpath(safeOutDir);
  const canonicalTmpDir = await realpath(candidateTmpDir);
  const rel = path.relative(canonicalOutDir, canonicalTmpDir);
  const overlapsOutDir =
    rel === "" || (!rel.startsWith("..") && !path.isAbsolute(rel));
  if (overlapsOutDir) {
    throw new BrowserPolicyError(
      "TEMP_DIR_OVERLAPS_OUT_DIR",
      "Refusing to stage temporary browser files inside --out-dir; configure TMPDIR outside --out-dir.",
    );
  }
  return canonicalTmpDir;
}

async function resolveBrowserSocketTmpRoot(
  isolatedTmpRoot: string,
  safeOutDir: string,
): Promise<string> {
  if (
    process.platform !== "win32" &&
    Buffer.byteLength(isolatedTmpRoot) > 64 &&
    existsSync("/tmp")
  ) {
    try {
      return await resolveIsolatedTempRoot(safeOutDir, "/tmp");
    } catch {
      // Fall back to the already-validated isolated temp root if /tmp overlaps outDir.
    }
  }
  return isolatedTmpRoot;
}

export async function launchHeadlessBrowser(
  browser: DiscoveredBrowser,
  profileDir: string,
  timeoutMs: number,
  proxyUrl: string,
  spawnBrowser: typeof spawn = spawn,
  browserTmpRoot?: string,
): Promise<{ child: ChildProcess; wsUrl: string }> {
  const args = [
    ...(browser.isHeadlessShell ? [] : ["--headless=new"]),
    "--remote-debugging-port=0",
    `--proxy-server=${proxyUrl}`,
    "--proxy-bypass-list=<-loopback>",
    "--host-resolver-rules=MAP * ~NOTFOUND",
    "--disable-quic",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    `--user-data-dir=${profileDir}`,
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-gpu",
    "--disable-dev-shm-usage",
    "--disable-background-networking",
    "--disable-sync",
    "--disable-extensions",
    "--window-size=1440,900",
  ];
  if (
    process.platform === "linux" &&
    typeof process.getuid === "function" &&
    process.getuid() === 0
  ) {
    args.push("--no-sandbox");
  }
  args.push("about:blank");

  const effectiveTmpRoot = browserTmpRoot ?? path.dirname(profileDir);
  const childEnv: NodeJS.ProcessEnv = {
    ...process.env,
    TMPDIR: effectiveTmpRoot,
    TEMP: effectiveTmpRoot,
    TMP: effectiveTmpRoot,
  };
  if (process.platform === "darwin") {
    childEnv.MAC_CHROMIUM_TMPDIR = effectiveTmpRoot;
  } else {
    delete childEnv.MAC_CHROMIUM_TMPDIR;
  }

  const child = spawnBrowser(browser.executablePath, args, {
    stdio: ["ignore", "pipe", "pipe"],
    shell: false,
    detached: process.platform !== "win32",
    env: childEnv,
  });
  child.stdout?.resume();

  try {
    const wsUrl = await new Promise<string>((resolve, reject) => {
      let stderrBuf = "";
      const timer = setTimeout(() => {
        reject(new Error("Timed out waiting for Chromium DevTools endpoint."));
        cleanup();
      }, timeoutMs);

      const onData = (chunk: Buffer | string) => {
        stderrBuf = (
          stderrBuf +
          (typeof chunk === "string" ? chunk : chunk.toString("utf8"))
        ).slice(-8192);
        const match = stderrBuf.match(/DevTools listening on (ws:\/\/[^\s]+)/);
        if (match?.[1]) {
          clearTimeout(timer);
          cleanup();
          try {
            const endpoint = validateLoopbackCdpUrl(match[1]);
            if (new URL(endpoint).protocol !== "ws:")
              throw new Error("Invalid browser debug endpoint.");
            resolve(endpoint);
          } catch (error) {
            reject(error);
          }
        }
      };

      const onExit = (code: number | null, signal: NodeJS.Signals | null) => {
        clearTimeout(timer);
        cleanup();
        reject(
          new Error(
            `Chromium exited before DevTools ready (code=${code}, signal=${signal}).`,
          ),
        );
      };

      const onError = (err: Error) => {
        clearTimeout(timer);
        cleanup();
        reject(err);
      };

      const cleanup = () => {
        child.stderr?.off("data", onData);
        child.off("exit", onExit);
        child.off("error", onError);
      };

      child.stderr?.on("data", onData);
      child.once("exit", onExit);
      child.once("error", onError);
    });

    return { child, wsUrl };
  } catch (error) {
    await terminateProcess(child);
    throw error;
  }
}

async function terminateProcess(child: ChildProcess | null): Promise<void> {
  if (!child) return;
  const signal = (kind: NodeJS.Signals) => {
    if (process.platform !== "win32" && child.pid) {
      try {
        process.kill(-child.pid, kind);
      } catch {
        /* The owned process group exited. */
      }
    }
    try {
      child.kill(kind);
    } catch {
      /* The owned child exited. */
    }
  };
  if (child.exitCode !== null || child.signalCode !== null) {
    signal("SIGKILL");
    return;
  }
  const exited = new Promise<boolean>((resolve) => {
    const timer = setTimeout(() => {
      child.off("exit", onExit);
      resolve(false);
    }, 2500);
    const onExit = () => {
      clearTimeout(timer);
      resolve(true);
    };
    child.once("exit", onExit);
  });
  signal("SIGTERM");
  if (!(await exited)) signal("SIGKILL");
}

interface DownloadState {
  guid: string;
  url: string;
  suggestedFilename: string;
  state: "inProgress" | "completed" | "canceled";
  totalBytes: number;
  receivedBytes: number;
  startedAtMs: number;
  lastProgressAtMs: number;
}

interface DomSnapshot {
  finalUrl: string;
  title: string;
  html: string;
  text: string;
  links: Array<{ href: string; text: string; downloadAttr: string | null }>;
}

export async function resolveCdpWsUrl(
  cdpUrl: string,
  timeoutMs: number,
): Promise<string> {
  const parsed = new URL(validateLoopbackCdpUrl(cdpUrl));
  if (parsed.protocol === "ws:") {
    return parsed.toString();
  }
  const versionUrl = new URL(
    "/json/version",
    `${parsed.protocol}//${parsed.host}`,
  ).toString();
  const controller = new AbortController();
  const timer = setTimeout(
    () => controller.abort(),
    Math.min(timeoutMs, 10000),
  );
  try {
    const resp = await fetch(versionUrl, {
      signal: controller.signal,
      redirect: "manual",
    });
    if (!resp.ok) {
      throw new Error(`CDP /json/version returned HTTP ${resp.status}`);
    }
    const payload = (await resp.json()) as { webSocketDebuggerUrl?: string };
    if (!payload.webSocketDebuggerUrl) {
      throw new Error(
        "CDP /json/version did not include webSocketDebuggerUrl.",
      );
    }
    const endpoint = validateLoopbackCdpUrl(payload.webSocketDebuggerUrl);
    if (new URL(endpoint).protocol !== "ws:")
      throw new Error("CDP requires a loopback WebSocket endpoint.");
    return endpoint;
  } finally {
    clearTimeout(timer);
  }
}

const NETWORK_DOCUMENT_EXTS = new Set([
  ".pdf",
  ".xlsx",
  ".xls",
  ".docx",
  ".doc",
  ".pptx",
  ".csv",
  ".tsv",
  ".zip",
  ".ods",
  ".odt",
  ".xml",
]);

function classifyNetworkResource(
  urlStr: string,
  status: number | undefined,
  mimeType: string | null,
  resourceType: string,
): NetworkResourceEntry {
  let guessedExt: string | null = null;
  try {
    const ext = path.posix.extname(new URL(urlStr).pathname).toLowerCase();
    if (ext && (NETWORK_DOCUMENT_EXTS.has(ext) || ext === ".json")) {
      guessedExt = ext;
    }
  } catch {
    guessedExt = null;
  }

  const ct = (mimeType ?? "").split(";")[0]?.trim().toLowerCase() ?? "";
  const hasDocMime =
    ct.includes("application/pdf") ||
    ct.includes("spreadsheetml") ||
    ct.includes("wordprocessingml") ||
    ct.includes("ms-excel") ||
    ct.includes("application/zip") ||
    ct.includes("text/csv") ||
    ct.includes("tab-separated-values") ||
    ct === "application/octet-stream";

  const hasApiDocHint =
    (resourceType === "XHR" || resourceType === "Fetch") &&
    (Boolean(guessedExt && guessedExt !== ".json") ||
      hasDocMime ||
      (ct.includes("json") &&
        /(download|export|report|epd|document|attachment|file|supplement)/i.test(
          urlStr,
        )));

  const isDocumentCandidate =
    (status === undefined || (status >= 200 && status < 400)) &&
    (Boolean(guessedExt && NETWORK_DOCUMENT_EXTS.has(guessedExt)) ||
      hasDocMime ||
      hasApiDocHint);

  return {
    url: evidenceUrl(urlStr),
    ...(status !== undefined ? { status } : {}),
    mimeType,
    resourceType,
    guessedExt,
    isDocumentCandidate,
  };
}

function mergeNetworkCandidatesIntoLinks(
  links: ExtractedLink[],
  networkResources: NetworkResourceEntry[],
): ExtractedLink[] {
  const seen = new Set(links.map((l) => l.href));
  const merged = [...links];
  for (const res of networkResources) {
    if (!res.isDocumentCandidate || seen.has(res.url)) continue;
    seen.add(res.url);
    merged.push({
      href: res.url,
      text: `[${res.resourceType}] ${res.mimeType ?? res.guessedExt ?? "document"}`,
      downloadAttr: null,
      guessedExt: res.guessedExt,
    });
  }
  return merged;
}

async function captureDomSnapshot(
  client: CdpClient,
  sessionId: string,
  aiTargeted: boolean,
): Promise<DomSnapshot> {
  return await evaluateJson<DomSnapshot>(
    client,
    sessionId,
    `((aiTargeted) => {
      const links = Array.from(document.querySelectorAll('a[href]')).slice(0, 200).map((a) => ({
        href: a.href,
        text: (a.innerText || a.textContent || '').replace(/\\s+/g, ' ').trim(),
        downloadAttr: a.hasAttribute('download') ? (a.getAttribute('download') || '') : null,
      }));
      let htmlOut = document.documentElement ? document.documentElement.outerHTML : '';
      let textOut = document.body ? (document.body.innerText || '') : '';
      if (aiTargeted && document.body) {
        const hiddenMarkers = [];
        const bodyNodes = Array.from(document.body.querySelectorAll('*'));
        for (let idx = 0; idx < bodyNodes.length; idx++) {
          const node = bodyNodes[idx];
          const style = window.getComputedStyle(node);
          const fontSize = parseFloat(style.fontSize || '12');
          if (
            node.hasAttribute('hidden') ||
            node.getAttribute('aria-hidden') === 'true' ||
            style.display === 'none' ||
            style.visibility === 'hidden' ||
            style.opacity === '0' ||
            (Number.isFinite(fontSize) && fontSize === 0)
          ) {
            hiddenMarkers.push(idx);
          }
        }
        const cloneBody = document.body.cloneNode(true);
        const cloneNodes = Array.from(cloneBody.querySelectorAll('*'));
        for (let j = hiddenMarkers.length - 1; j >= 0; j--) {
          const target = cloneNodes[hiddenMarkers[j]];
          if (target && target.parentNode) target.parentNode.removeChild(target);
        }
        cloneBody.querySelectorAll('script,style,noscript,template,nav,footer,aside').forEach((n) => n.remove());
        const headTitle = document.title ? ('<head><title>' + document.title.replace(/</g, '&lt;') + '</title></head>') : '';
        htmlOut = '<!doctype html><html>' + headTitle + '<body>' + cloneBody.innerHTML + '</body></html>';
        textOut = (cloneBody.textContent || textOut).replace(/\\s+/g, ' ').trim();
      }
      return {
        finalUrl: location.href,
        title: document.title || '',
        html: htmlOut,
        text: textOut,
        links,
      };
    })(${JSON.stringify(aiTargeted)})`,
  );
}

function getDirTotalBytes(dirPath: string): number {
  let total = 0;
  try {
    for (const entry of readdirSync(dirPath)) {
      try {
        const st = statSync(path.join(dirPath, entry));
        if (st.isFile()) total += st.size;
      } catch {
        // ignore transient file rename/delete while Chrome commits download
      }
    }
  } catch {
    // ignore
  }
  return total;
}

export async function waitForDownloadWithStallTimeout(input: {
  downloads: Map<string, DownloadState>;
  downloadDonePromise: Promise<DownloadState>;
  downloadPath: string;
  stallTimeoutMs: number;
  maxTotalMs?: number;
  maxBytes: number;
}): Promise<DownloadState> {
  const {
    downloads,
    downloadDonePromise,
    downloadPath,
    stallTimeoutMs,
    maxTotalMs,
    maxBytes,
  } = input;
  const waitStart = Date.now();
  const hardCapMs = maxTotalMs ?? Math.max(stallTimeoutMs * 10, 600_000);
  let lastDirBytes = getDirTotalBytes(downloadPath);
  let lastDirActivityAtMs = Date.now();
  let earlyTerminal: DownloadState | undefined;

  void downloadDonePromise.then((d) => {
    earlyTerminal = d;
  });

  while (true) {
    const completed = Array.from(downloads.values()).find(
      (d) => d.state === "completed",
    );
    if (completed) {
      return completed;
    }

    const oversized = Array.from(downloads.values()).find(
      (d) => d.receivedBytes > maxBytes,
    );
    if (oversized) {
      throw new Error(
        `Browser download exceeded maxBytes (${oversized.receivedBytes} > ${maxBytes}).`,
      );
    }

    const active = Array.from(downloads.values()).filter(
      (d) => d.state === "inProgress",
    );
    if (active.length === 0) {
      const canceled =
        earlyTerminal ??
        Array.from(downloads.values()).find((d) => d.state === "canceled");
      if (canceled) {
        throw new Error(
          `Browser download was canceled (receivedBytes=${canceled.receivedBytes}, totalBytes=${canceled.totalBytes}).`,
        );
      }
    }

    const currentDirBytes = getDirTotalBytes(downloadPath);
    const now = Date.now();
    if (currentDirBytes > lastDirBytes) {
      lastDirBytes = currentDirBytes;
      lastDirActivityAtMs = now;
    }

    let lastActivity = lastDirActivityAtMs;
    for (const d of downloads.values()) {
      if (d.lastProgressAtMs > lastActivity) {
        lastActivity = d.lastProgressAtMs;
      }
    }

    const lead = active[0] ?? Array.from(downloads.values())[0];
    if (now - lastActivity >= stallTimeoutMs) {
      throw new Error(
        `Browser download stalled for ${Math.round((now - lastActivity) / 1000)}s (receivedBytes=${lead?.receivedBytes ?? 0}, totalBytes=${lead?.totalBytes ?? 0}).`,
      );
    }
    if (now - waitStart >= hardCapMs) {
      throw new Error(
        `Browser download exceeded hard cap of ${Math.round(hardCapMs / 1000)}s (receivedBytes=${lead?.receivedBytes ?? 0}, totalBytes=${lead?.totalBytes ?? 0}).`,
      );
    }

    const wakeMs = Math.max(
      1,
      Math.min(
        250,
        hardCapMs - (now - waitStart),
        stallTimeoutMs - (now - lastActivity),
      ),
    );
    await Promise.race([downloadDonePromise, delay(wakeMs)]);
  }
}

/**
 * Tier 2: Isolated headless Chromium or attached loopback CDP retrieval via Chrome DevTools Protocol.
 */
export async function runHeadlessAcquire(
  options: FetchOptions,
  runId: string,
  startedAtMs: number,
  priorAttempts: AcquireAttempt[] = [],
): Promise<AcquireResult> {
  const attemptStart = Date.now();
  const fixtureHost = new URL(options.url).hostname
    .replace(/^\[|\]$/g, "")
    .toLowerCase();
  const localFixture =
    options.allowPrivateIp &&
    ["127.0.0.1", "localhost", "::1"].includes(fixtureHost);
  if (options.cdpUrl && !localFixture) {
    return {
      status: "escalation_required",
      runId,
      requestedUrl: evidenceUrl(options.url),
      modeRequested: options.mode,
      recommendedMode: "headed",
      errorCode: "CDP_ISOLATION_REQUIRED",
      reason:
        "An existing browser's native network policy cannot be established. Use headed-prepare/headed-finalize for authenticated sessions, or the isolated local headless browser for public pages. CDP attachment is limited to explicitly authorized local fixtures in a fresh context.",
      attempts: priorAttempts,
      timingsMs: { total: Date.now() - startedAtMs },
    };
  }
  try {
    await assertPublicUrl(options.url, {
      allowPrivateIp: options.allowPrivateIp,
    });
  } catch (err) {
    if (err instanceof SsrfBlockedError) {
      return {
        status: "error",
        runId,
        requestedUrl: evidenceUrl(options.url),
        modeRequested: options.mode,
        modeUsed: "headless",
        errorCode: "PRIVATE_IP_BLOCKED",
        reason: err.message,
        attempts: [
          ...priorAttempts,
          {
            mode: "headless",
            outcome: "error",
            durationMs: Date.now() - attemptStart,
            errorCode: "PRIVATE_IP_BLOCKED",
            reason: err.message,
          },
        ],
        timingsMs: { total: Date.now() - startedAtMs },
      };
    }
    throw err;
  }

  const isRemoteCdp = Boolean(options.cdpUrl);
  const browser = isRemoteCdp
    ? null
    : discoverBrowserBinary(options.browserBin);
  if (!isRemoteCdp && !browser) {
    const attempt: AcquireAttempt = {
      mode: "headless",
      outcome: "escalation_required",
      durationMs: Date.now() - attemptStart,
      errorCode: "HEADLESS_BROWSER_NOT_FOUND",
      reason: "No local Chrome/Chromium binary found.",
    };
    return {
      status: "escalation_required",
      runId,
      requestedUrl: evidenceUrl(options.url),
      modeRequested: options.mode,
      recommendedMode: "headed",
      errorCode: "HEADLESS_BROWSER_NOT_FOUND",
      reason:
        "No local Chrome or Chromium binary discovered; set --browser-bin or use headed mode.",
      attempts: [...priorAttempts, attempt],
      timingsMs: { total: Date.now() - startedAtMs },
    };
  }

  const safeOutDir = await ensureSafeOutDir(options.outDir);
  let isolatedTmpRoot: string;
  try {
    isolatedTmpRoot = await resolveIsolatedTempRoot(safeOutDir);
  } catch (err) {
    if (err instanceof BrowserPolicyError) {
      return {
        status: "error",
        runId,
        requestedUrl: evidenceUrl(options.url),
        modeRequested: options.mode,
        modeUsed: "headless",
        errorCode: err.code,
        reason: err.message,
        attempts: [
          ...priorAttempts,
          {
            mode: "headless",
            outcome: "error",
            durationMs: Date.now() - attemptStart,
            errorCode: err.code,
            reason: err.message,
          },
        ],
        timingsMs: { total: Date.now() - startedAtMs },
      };
    }
    throw err;
  }

  let tmpRunDir: string | null = null;
  const withTmp = (result: AcquireResult): AcquireResult =>
    options.keepTmp && tmpRunDir ? { ...result, tmpDir: tmpRunDir } : result;

  let child: ChildProcess | null = null;
  let client: CdpClient | null = null;
  let browserContextId: string | null = null;
  let barrier: Awaited<ReturnType<typeof createBrowserNetworkBarrier>> | null =
    null;
  let requestPolicy: ReturnType<typeof createBrowserRequestPolicy> | null =
    null;
  const hardCapMs =
    options.maxTotalSec !== undefined
      ? options.maxTotalSec * 1000
      : Math.max(options.timeoutSec * 10_000, 600_000);
  const deadlineAt = attemptStart + hardCapMs;
  const deadlineController = new AbortController();
  const deadlineTimer = setTimeout(
    () =>
      deadlineController.abort(
        new Error("Browser acquisition exceeded its hard cap."),
      ),
    hardCapMs,
  );
  const checkPolicy = () => {
    deadlineController.signal.throwIfAborted();
    requestPolicy?.throwIfFailed();
  };

  const httpFailure = (status: number): AcquireResult =>
    withTmp({
      status: "error",
      runId,
      requestedUrl: evidenceUrl(options.url),
      modeRequested: options.mode,
      modeUsed: "headless",
      errorCode: `HTTP_${status}`,
      reason: `The final browser document returned HTTP ${status}.`,
      attempts: [
        ...priorAttempts,
        {
          mode: "headless",
          outcome: "error",
          durationMs: Date.now() - attemptStart,
          httpStatus: status,
          errorCode: `HTTP_${status}`,
        },
      ],
      timingsMs: { total: Date.now() - startedAtMs },
    });

  try {
    tmpRunDir = await mkdtemp(path.join(isolatedTmpRoot, "wra-"));
    if (process.platform !== "win32") {
      await chmod(tmpRunDir, 0o700);
    }
    const profileDir = path.join(tmpRunDir, "profile");
    const downloadPath = path.join(tmpRunDir, "downloads");
    if (!isRemoteCdp) {
      await mkdir(profileDir, { recursive: true, mode: 0o700 });
    }
    await mkdir(downloadPath, { recursive: true, mode: 0o700 });
    const browserSocketTmpRoot = await resolveBrowserSocketTmpRoot(
      isolatedTmpRoot,
      safeOutDir,
    );
    const timeoutMs = options.timeoutSec * 1000;
    barrier = await createBrowserNetworkBarrier(() => {});
    const wsUrl = isRemoteCdp
      ? await resolveCdpWsUrl(options.cdpUrl!, timeoutMs)
      : await (async () => {
          const launched = await launchHeadlessBrowser(
            browser!,
            profileDir,
            Math.min(timeoutMs, 20000),
            barrier!.proxyUrl,
            spawn,
            browserSocketTmpRoot,
          );
          child = launched.child;
          return launched.wsUrl;
        })();
    client = await CdpClient.connect(
      wsUrl,
      Math.min(10000, deadlineAt - Date.now()),
    );
    client.setDeadline(deadlineAt);
    const context = await client.send<{ browserContextId: string }>(
      "Target.createBrowserContext",
      {
        disposeOnDetach: true,
        proxyServer: barrier.proxyUrl,
        proxyBypassList: "<-loopback>",
      },
    );
    browserContextId = context.browserContextId;
    if (!browserContextId)
      throw new Error("Browser did not create an isolated context.");

    await client.send("Browser.setDownloadBehavior", {
      behavior: "allowAndName",
      downloadPath,
      eventsEnabled: true,
      browserContextId,
    });

    const downloads = new Map<string, DownloadState>();
    let downloadDoneResolve: ((d: DownloadState) => void) | null = null;
    const downloadDonePromise = new Promise<DownloadState>((resolve) => {
      downloadDoneResolve = resolve;
    });

    const ownedFrames = new Set<string>();
    client.on("Browser.downloadWillBegin", (params) => {
      if (!ownedFrames.has(String(params.frameId ?? ""))) return;
      const guid = String(params.guid ?? "");
      if (!guid) return;
      const now = Date.now();
      downloads.set(guid, {
        guid,
        url: String(params.url ?? options.url),
        suggestedFilename: String(params.suggestedFilename ?? ""),
        state: "inProgress",
        totalBytes: 0,
        receivedBytes: 0,
        startedAtMs: now,
        lastProgressAtMs: now,
      });
    });

    client.on("Browser.downloadProgress", (params) => {
      const guid = String(params.guid ?? "");
      const state = String(params.state ?? "") as DownloadState["state"];
      const existing = downloads.get(guid);
      if (!existing) return;
      if (
        typeof params.totalBytes === "number" &&
        Number.isFinite(params.totalBytes)
      ) {
        existing.totalBytes = params.totalBytes;
      }
      if (
        typeof params.receivedBytes === "number" &&
        Number.isFinite(params.receivedBytes)
      ) {
        if (params.receivedBytes > existing.receivedBytes) {
          existing.receivedBytes = params.receivedBytes;
          existing.lastProgressAtMs = Date.now();
        }
      }
      existing.state = state;
      if (state === "completed" || state === "canceled") {
        existing.lastProgressAtMs = Date.now();
        downloadDoneResolve?.(existing);
      }
    });

    const { targetId } = await client.send<{ targetId: string }>(
      "Target.createTarget",
      { url: "about:blank", browserContextId },
    );
    const { sessionId } = await client.send<{ sessionId: string }>(
      "Target.attachToTarget",
      { targetId, flatten: true },
    );

    await client.send("Page.enable", {}, sessionId);
    await client.send("Runtime.enable", {}, sessionId);
    await client.send("Network.enable", {}, sessionId);

    await client.send(
      "Network.setBypassServiceWorker",
      { bypass: true },
      sessionId,
    );
    const frameTree = await client.send<{
      frameTree: { frame: { id: string } };
    }>("Page.getFrameTree", {}, sessionId);
    const mainFrameId = frameTree.frameTree.frame.id;
    ownedFrames.add(mainFrameId);
    client.on("Page.frameAttached", (params, sid) => {
      if (
        sid === sessionId &&
        ownedFrames.has(String(params.parentFrameId ?? ""))
      )
        ownedFrames.add(String(params.frameId));
    });
    requestPolicy = createBrowserRequestPolicy({
      initialUrl: options.url,
      headers: options.headers,
      allowPrivateIp: options.allowPrivateIp,
      maxBytes: options.maxBytes,
      timeoutMs,
      signal: deadlineController.signal,
      send: (method, params) => client!.send(method, params, sessionId),
      onDocument: async (document) => {
        if (document.frameId !== mainFrameId) return false;
        mainStatus = document.status;
        mainContentType = document.contentType;
        if (document.status < 200 || document.status >= 300) return false;
        const attachment = /\battachment\b/i.test(
          document.contentDisposition ?? "",
        );
        const documentMime =
          /^(?:application\/(?:pdf|octet-stream|zip|vnd\.ms-excel|vnd\.openxmlformats-officedocument\.(?:spreadsheetml|wordprocessingml|presentationml)))/i.test(
            document.contentType ?? "",
          );
        if (!attachment && !documentMime) return false;
        const guid = randomUUID();
        await writeAtomicallyInDir(
          downloadPath,
          guid,
          document.bytes,
          runId,
          false,
        );
        mainStatus = document.status;
        mainContentType = document.contentType;
        const now = Date.now();
        const completed: DownloadState = {
          guid,
          url: document.url,
          suggestedFilename: deriveFilenameFromResponse(
            document.url,
            document.contentDisposition,
            document.contentType,
            options.filename,
            options.expectedExt,
          ),
          state: "completed",
          totalBytes: document.bytes.length,
          receivedBytes: document.bytes.length,
          startedAtMs: now,
          lastProgressAtMs: now,
        };
        downloads.set(guid, completed);
        downloadDoneResolve?.(completed);
        return true;
      },
    });
    client.on("Fetch.requestPaused", (params, sid) => {
      if (sid === sessionId) void requestPolicy!.handle(params);
    });
    await client.send(
      "Fetch.enable",
      { patterns: [{ urlPattern: "*", requestStage: "Request" }] },
      sessionId,
    );

    let loadFiredResolve: (() => void) | null = null;
    const loadFiredPromise = new Promise<void>((resolve) => {
      loadFiredResolve = resolve;
    });
    let mainStatus: number | undefined;
    let mainContentType: string | null = null;
    const networkMap = new Map<string, NetworkResourceEntry>();

    client.on("Page.loadEventFired", (_p, sid) => {
      if (sid === sessionId) loadFiredResolve?.();
    });

    client.on("Network.responseReceived", (params, sid) => {
      if (sid !== sessionId) return;
      if (params.response && typeof params.response === "object") {
        const resp = params.response as Record<string, unknown>;
        if (params.type === "Document" && params.frameId === mainFrameId) {
          if (typeof resp.status === "number") mainStatus = resp.status;
          if (typeof resp.mimeType === "string")
            mainContentType = resp.mimeType;
        }
        if (
          options.captureNetwork &&
          networkMap.size < 200 &&
          typeof resp.url === "string"
        ) {
          if (
            resp.url.startsWith("http://") ||
            resp.url.startsWith("https://")
          ) {
            const status =
              typeof resp.status === "number" ? resp.status : undefined;
            const mimeType =
              typeof resp.mimeType === "string" ? resp.mimeType : null;
            const resourceType =
              typeof params.type === "string" ? params.type : "Other";
            const publicUrl = evidenceUrl(resp.url);
            networkMap.set(
              publicUrl,
              classifyNetworkResource(
                publicUrl,
                status,
                mimeType,
                resourceType,
              ),
            );
          }
        }
      }
    });

    const navResult = await client.send<{ errorText?: string }>(
      "Page.navigate",
      { url: options.url },
      sessionId,
      Math.max(1, deadlineAt - Date.now()),
    );
    checkPolicy();

    if (navResult.errorText) {
      if (navResult.errorText === "net::ERR_ABORTED") {
        // Direct download URLs often trigger ERR_ABORTED on Page.navigate while Browser.downloadWillBegin fires.
        await Promise.race([downloadDonePromise, delay(2000)]);
      }
      if (downloads.size === 0) {
        throw new Error(`Navigation failed: ${navResult.errorText}`);
      }
    }

    if (downloads.size === 0) {
      await Promise.race([
        loadFiredPromise,
        downloadDonePromise,
        delay(Math.min(timeoutMs, 15000)),
      ]);
      await delay(Math.min(options.waitMs, 5000));
    }

    checkPolicy();
    if (options.waitSelector && downloads.size === 0) {
      const deadline = Math.min(deadlineAt, Date.now() + timeoutMs);
      let found = false;
      while (Date.now() < deadline) {
        found = await evaluateJson<boolean>(
          client,
          sessionId,
          `((sel) => Boolean(document.querySelector(sel)))(${JSON.stringify(options.waitSelector)})`,
        );
        if (found) break;
        await delay(Math.max(0, Math.min(250, deadline - Date.now())));
      }
      if (!found) throw new BrowserPolicyError("WAIT_SELECTOR_TIMEOUT", "The requested element did not appear before the timeout.");
    }

    if ((options.clickSelector || options.clickText) && downloads.size === 0) {
      const clicked = await evaluateJson<{ clicked: boolean; reason?: string }>(
        client,
        sessionId,
        `((sel, txt) => {
          let el = sel ? document.querySelector(sel) : null;
          if (!el && txt) {
            const needle = txt.toLowerCase();
            const candidates = Array.from(document.querySelectorAll('a,button,[role="button"],input[type="submit"],input[type="button"]'));
            el = candidates.find((node) => {
              const label = (node.textContent || node.getAttribute('aria-label') || node.getAttribute('value') || '').trim().toLowerCase();
              return label.includes(needle);
            }) || null;
          }
          if (!el) return { clicked: false, reason: 'Target click element not found' };
          el.scrollIntoView({ block: 'center' });
          el.click();
          return { clicked: true };
        })(${JSON.stringify(options.clickSelector ?? null)}, ${JSON.stringify(options.clickText ?? null)})`,
      );
      if (!clicked.clicked) throw new BrowserPolicyError("CLICK_TARGET_MISSING", "The requested click target was not found.");
      await Promise.race([downloadDonePromise, delay(Math.min(timeoutMs, 8000))]);
      if (downloads.size === 0) await delay(1200);
    }

    checkPolicy();
    // If a download started, wait for it to finish with activity-based stall timeout
    if (downloads.size > 0) {
      const completedDownload = await waitForDownloadWithStallTimeout({
        downloads,
        downloadDonePromise,
        downloadPath,
        stallTimeoutMs: timeoutMs,
        maxTotalMs: Math.max(1, deadlineAt - Date.now()),
        maxBytes: options.maxBytes,
      });

      checkPolicy();
      if (mainStatus !== undefined && (mainStatus < 200 || mainStatus >= 300))
        return httpFailure(mainStatus);
      const guidPath = path.join(
        downloadPath,
        sanitizeFilename(completedDownload.guid),
      );
      const fallbackNamedPath = completedDownload.suggestedFilename
        ? path.join(
            downloadPath,
            sanitizeFilename(completedDownload.suggestedFilename),
          )
        : "";
      const stagedPath = existsSync(guidPath)
        ? guidPath
        : fallbackNamedPath && existsSync(fallbackNamedPath)
          ? fallbackNamedPath
          : null;

      if (!stagedPath) {
        throw new Error(
          `Completed download file missing at staging path (${guidPath}).`,
        );
      }

      const fileBytes = await readFileBytesBounded(
        stagedPath,
        options.maxBytes,
      );
      const targetName = options.filename
        ? sanitizeFilename(options.filename, options.expectedExt)
        : sanitizeFilename(
            completedDownload.suggestedFilename ||
              deriveFilenameFromResponse(
                completedDownload.url,
                null,
                null,
                undefined,
                options.expectedExt,
              ),
            options.expectedExt,
          );
      const inspectExt =
        normalizeExtension(options.expectedExt) ??
        normalizeExtension(path.extname(targetName));
      const inspection = inspectFileBytes(
        fileBytes,
        inspectExt,
        mainContentType,
      );

      if (!inspection.ok) {
        const attempt: AcquireAttempt = {
          mode: "headless",
          outcome: "escalation_required",
          durationMs: Date.now() - attemptStart,
          httpStatus: mainStatus,
          errorCode: inspection.errorCode ?? "INVALID_DOWNLOAD",
          reason: inspection.reason,
        };
        return withTmp({
          status: "escalation_required",
          runId,
          requestedUrl: evidenceUrl(options.url),
          finalUrl: evidenceUrl(completedDownload.url),
          modeRequested: options.mode,
          recommendedMode: "headed",
          errorCode: inspection.errorCode ?? "INVALID_DOWNLOAD",
          reason: inspection.reason,
          attempts: [...priorAttempts, attempt],
          timingsMs: { total: Date.now() - startedAtMs },
        });
      }

      const committed = await commitFileWithManifest({
        outDir: safeOutDir,
        targetFilename: targetName,
        runId,
        overwrite: options.overwrite,
        bytesData: fileBytes,
        manifest: {
          runId,
          requestedUrl: evidenceUrl(options.url),
          finalUrl: evidenceUrl(completedDownload.url || options.url),
          modeUsed: "headless",
          kind: "file",
          contentType: mainContentType,
          detectedFormat: inspection.detectedFormat,
          accessBasis: isRemoteCdp
            ? "user_authorized_browser"
            : "headless_browser",
          ...(options.parentDoi ? { parentDoi: options.parentDoi } : {}),
          acquiredAt: new Date().toISOString(),
          ...(mainStatus ? { httpStatus: mainStatus } : {}),
          timingsMs: { total: Date.now() - startedAtMs },
        },
      });

      const networkResources = options.captureNetwork
        ? Array.from(networkMap.values())
        : undefined;
      return withTmp({
        status: "ok",
        runId,
        requestedUrl: evidenceUrl(options.url),
        finalUrl: evidenceUrl(completedDownload.url || options.url),
        modeRequested: options.mode,
        modeUsed: "headless",
        file: {
          path: committed.savedPath,
          filename: path.basename(committed.savedPath),
          sha256: committed.sha256,
          bytes: committed.bytes,
          detectedFormat: inspection.detectedFormat,
          contentType: mainContentType,
        },
        ...(networkResources ? { networkResources } : {}),
        manifestPath: committed.manifestPath,
        attempts: [
          ...priorAttempts,
          {
            mode: "headless",
            outcome: "ok",
            durationMs: Date.now() - attemptStart,
            httpStatus: mainStatus,
          },
        ],
        timingsMs: { total: Date.now() - startedAtMs },
      });
    }

    // No download triggered; inspect rendered DOM (with hydration wait if blank)
    let domSnapshot = await captureDomSnapshot(
      client,
      sessionId,
      options.aiTargeted,
    );
    checkPolicy();
    if (
      domSnapshot.finalUrl.startsWith("http://") ||
      domSnapshot.finalUrl.startsWith("https://")
    ) {
      try {
        await assertPublicUrl(domSnapshot.finalUrl, {
          allowPrivateIp: options.allowPrivateIp,
        });
      } catch (err) {
        if (err instanceof SsrfBlockedError) {
          return withTmp({
            status: "error",
            runId,
            requestedUrl: evidenceUrl(options.url),
            finalUrl: evidenceUrl(domSnapshot.finalUrl),
            modeRequested: options.mode,
            modeUsed: "headless",
            errorCode: "PRIVATE_IP_BLOCKED",
            reason: err.message,
            attempts: [
              ...priorAttempts,
              {
                mode: "headless",
                outcome: "error",
                durationMs: Date.now() - attemptStart,
                httpStatus: mainStatus,
                errorCode: "PRIVATE_IP_BLOCKED",
                reason: err.message,
              },
            ],
            timingsMs: { total: Date.now() - startedAtMs },
          });
        }
        throw err;
      }
    }
    let challenge = detectChallengeInHtml(
      domSnapshot.html,
      domSnapshot.title,
      domSnapshot.finalUrl,
      mainStatus,
    );
    let parsedLinks: ExtractedLink[] = extractLinksFromHtml(
      domSnapshot.html,
      domSnapshot.finalUrl,
    );
    let soft404 = detectSoftNotFoundInHtml(
      domSnapshot.html,
      domSnapshot.title,
      domSnapshot.text,
      mainStatus,
    );

    if (
      !challenge.detected &&
      !soft404.detected &&
      options.kind !== "file" &&
      domSnapshot.text.trim().length === 0 &&
      parsedLinks.length === 0
    ) {
      const hydrationDeadline = Date.now() + Math.min(timeoutMs, 5000);
      while (Date.now() < hydrationDeadline) {
        await delay(500);
        const retrySnap = await captureDomSnapshot(
          client,
          sessionId,
          options.aiTargeted,
        );
        const retryLinks = extractLinksFromHtml(
          retrySnap.html,
          retrySnap.finalUrl,
        );
        if (retrySnap.text.trim().length > 0 || retryLinks.length > 0) {
          domSnapshot = retrySnap;
          parsedLinks = retryLinks;
          challenge = detectChallengeInHtml(
            domSnapshot.html,
            domSnapshot.title,
            domSnapshot.finalUrl,
            mainStatus,
          );
          soft404 = detectSoftNotFoundInHtml(
            domSnapshot.html,
            domSnapshot.title,
            domSnapshot.text,
            mainStatus,
          );
          break;
        }
      }
    }

    checkPolicy();
    parsedLinks = parsedLinks.map((link) => ({
      ...link,
      href: evidenceUrl(link.href),
    }));
    const networkResources = options.captureNetwork
      ? Array.from(networkMap.values())
      : undefined;
    if (networkResources && networkResources.length > 0) {
      parsedLinks = mergeNetworkCandidatesIntoLinks(
        parsedLinks,
        networkResources,
      );
    }

    if (challenge.detected) {
      const attempt: AcquireAttempt = {
        mode: "headless",
        outcome: "escalation_required",
        durationMs: Date.now() - attemptStart,
        httpStatus: mainStatus,
        errorCode: "CHALLENGE_OR_LOGIN_REQUIRED",
        reason: challenge.reasons.join("; "),
      };
      return withTmp({
        status: "escalation_required",
        runId,
        requestedUrl: evidenceUrl(options.url),
        finalUrl: evidenceUrl(domSnapshot.finalUrl),
        modeRequested: options.mode,
        recommendedMode: "headed",
        errorCode: "CHALLENGE_OR_LOGIN_REQUIRED",
        reason: `${challenge.reasons.join("; ")}. Escalate to headed native browser with human verification.`,
        challenge,
        discoveredLinks: parsedLinks.slice(0, 25),
        ...(networkResources ? { networkResources } : {}),
        attempts: [...priorAttempts, attempt],
        timingsMs: { total: Date.now() - startedAtMs },
      });
    }

    if (soft404.detected) {
      const errorCode = soft404.errorCode ?? "SOFT_404_NOT_FOUND";
      const reason = soft404.reason ?? "Soft 404 page detected.";
      const attempt: AcquireAttempt = {
        mode: "headless",
        outcome: "error",
        durationMs: Date.now() - attemptStart,
        httpStatus: mainStatus,
        errorCode,
        reason,
      };
      return withTmp({
        status: "error",
        runId,
        requestedUrl: evidenceUrl(options.url),
        finalUrl: evidenceUrl(domSnapshot.finalUrl),
        modeRequested: options.mode,
        modeUsed: "headless",
        errorCode,
        reason,
        discoveredLinks: parsedLinks.slice(0, 20),
        attempts: [...priorAttempts, attempt],
        timingsMs: { total: Date.now() - startedAtMs },
      });
    }

    if (mainStatus !== undefined && (mainStatus < 200 || mainStatus >= 300))
      return httpFailure(mainStatus);

    if (
      options.kind !== "file" &&
      domSnapshot.text.trim().length === 0 &&
      parsedLinks.length === 0
    ) {
      const reason =
        "Headless browser rendered an empty page (0 visible text and 0 links after hydration wait); site may require interactive consent or headed browser.";
      const attempt: AcquireAttempt = {
        mode: "headless",
        outcome: "escalation_required",
        durationMs: Date.now() - attemptStart,
        httpStatus: mainStatus,
        errorCode: "EMPTY_RENDERED_PAGE",
        reason,
      };
      return withTmp({
        status: "escalation_required",
        runId,
        requestedUrl: evidenceUrl(options.url),
        finalUrl: evidenceUrl(domSnapshot.finalUrl),
        modeRequested: options.mode,
        recommendedMode: "headed",
        errorCode: "EMPTY_RENDERED_PAGE",
        reason,
        attempts: [...priorAttempts, attempt],
        timingsMs: { total: Date.now() - startedAtMs },
      });
    }

    if (options.kind === "file") {
      const attempt: AcquireAttempt = {
        mode: "headless",
        outcome: "escalation_required",
        durationMs: Date.now() - attemptStart,
        httpStatus: mainStatus,
        errorCode: "NO_FILE_DOWNLOAD_TRIGGERED",
        reason: "Rendered page loaded without triggering a file download.",
      };
      return withTmp({
        status: "escalation_required",
        runId,
        requestedUrl: evidenceUrl(options.url),
        finalUrl: evidenceUrl(domSnapshot.finalUrl),
        modeRequested: options.mode,
        recommendedMode: "headed",
        errorCode: "NO_FILE_DOWNLOAD_TRIGGERED",
        reason:
          "Rendered page did not trigger a file download; inspect discoveredLinks or use --click-selector / headed mode.",
        discoveredLinks: parsedLinks.slice(0, 30),
        ...(networkResources ? { networkResources } : {}),
        attempts: [...priorAttempts, attempt],
        timingsMs: { total: Date.now() - startedAtMs },
      });
    }

    const baseName = deriveFilenameFromResponse(
      domSnapshot.finalUrl,
      null,
      "text/html",
      options.filename,
      ".html",
    );
    const stem = path.posix.parse(baseName).name || "page";
    const htmlBytes = Buffer.from(domSnapshot.html, "utf8");
    const aiClean = options.aiTargeted
      ? htmlToCleanMarkdown(domSnapshot.html, domSnapshot.finalUrl, {
          title: domSnapshot.title,
          aiTargeted: true,
        })
      : null;
    const outputText = aiClean ? aiClean.text : domSnapshot.text;

    let committed:
      | Awaited<ReturnType<typeof commitPageWithManifest>>
      | undefined;
    let textPath: string | undefined;
    let markdownPath: string | undefined;
    let linksPath: string | undefined;
    let networkLinksPath: string | undefined;
    if (options.savePage) {
      committed = await commitPageWithManifest({
        outDir: safeOutDir,
        targetFilename: `${stem}.html`,
        runId,
        overwrite: options.overwrite,
        bytesData: htmlBytes,
        text: outputText,
        markdown: aiClean?.markdown,
        links: parsedLinks,
        networkResources,
        manifest: {
          runId,
          requestedUrl: evidenceUrl(options.url),
          finalUrl: evidenceUrl(domSnapshot.finalUrl),
          modeUsed: "headless",
          kind: "page",
          contentType: "text/html",
          detectedFormat: "html",
          accessBasis: isRemoteCdp
            ? "user_authorized_browser"
            : "headless_browser",
          ...(options.parentDoi ? { parentDoi: options.parentDoi } : {}),
          acquiredAt: new Date().toISOString(),
          ...(mainStatus ? { httpStatus: mainStatus } : {}),
          timingsMs: { total: Date.now() - startedAtMs },
        },
      });

      textPath = committed.textPath;
      markdownPath = committed.markdownPath;
      linksPath = committed.linksPath;
      networkLinksPath = committed.networkLinksPath;
    }

    return withTmp({
      status: "ok",
      runId,
      requestedUrl: evidenceUrl(options.url),
      finalUrl: evidenceUrl(domSnapshot.finalUrl),
      modeRequested: options.mode,
      modeUsed: "headless",
      page: {
        title: domSnapshot.title,
        ...(committed ? { htmlPath: committed.savedPath } : {}),
        ...(textPath ? { textPath } : {}),
        ...(markdownPath ? { markdownPath } : {}),
        ...(linksPath ? { linksPath } : {}),
        ...(networkLinksPath ? { networkLinksPath } : {}),
        ...(aiClean
          ? { aiTargeted: true, strippedBlocks: aiClean.strippedBlocks }
          : {}),
        textPreview: outputText.slice(0, 1200),
        textLength: outputText.length,
        links: parsedLinks,
      },
      ...(networkResources ? { networkResources } : {}),
      ...(committed ? { manifestPath: committed.manifestPath } : {}),
      attempts: [
        ...priorAttempts,
        {
          mode: "headless",
          outcome: "ok",
          durationMs: Date.now() - attemptStart,
          httpStatus: mainStatus,
        },
      ],
      timingsMs: { total: Date.now() - startedAtMs },
    });
  } catch (err) {
    const blocked = err instanceof SsrfBlockedError;
    const errorCode = blocked
      ? "PRIVATE_IP_BLOCKED"
      : err instanceof BrowserPolicyError
        ? err.code
        : "HEADLESS_EXECUTION_FAILED";
    const outcome = blocked ? "error" : "escalation_required";
    const message = blocked
      ? "A browser request was refused by the network address policy."
      : err instanceof BrowserPolicyError
        ? err.message
        : "Browser acquisition could not complete under its network, response, or time limits. Use manual headed handoff.";
    const attempt: AcquireAttempt = {
      mode: "headless",
      outcome,
      durationMs: Date.now() - attemptStart,
      errorCode,
      reason: message,
    };
    return withTmp({
      status: outcome,
      runId,
      requestedUrl: evidenceUrl(options.url),
      modeRequested: options.mode,
      ...(blocked ? {} : { recommendedMode: "headed" as const }),
      errorCode,
      reason: `Headless Chromium acquisition failed (${message}).`,
      attempts: [...priorAttempts, attempt],
      timingsMs: { total: Date.now() - startedAtMs },
    });
  } finally {
    clearTimeout(deadlineTimer);
    deadlineController.abort();
    requestPolicy?.abort();
    if (client && browserContextId) {
      client.setDeadline(Date.now() + 3000);
      await client
        .send(
          "Target.disposeBrowserContext",
          { browserContextId },
          undefined,
          3000,
        )
        .catch(() => undefined);
    }
    await client?.close().catch(() => undefined);
    if (!isRemoteCdp) {
      await terminateProcess(child);
    }
    await barrier?.close().catch(() => undefined);
    if (tmpRunDir && !options.keepTmp) {
      await rm(tmpRunDir, { recursive: true, force: true }).catch(
        () => undefined,
      );
    }
  }
}

async function evaluateJson<T>(
  client: CdpClient,
  sessionId: string,
  expression: string,
): Promise<T> {
  const res = await client.send<{
    result?: { value?: T };
    exceptionDetails?: { text?: string };
  }>(
    "Runtime.evaluate",
    {
      expression,
      returnByValue: true,
      awaitPromise: true,
    },
    sessionId,
  );
  if (res.exceptionDetails) {
    throw new Error(
      `Runtime.evaluate exception: ${res.exceptionDetails.text ?? "unknown"}`,
    );
  }
  return res.result?.value as T;
}
