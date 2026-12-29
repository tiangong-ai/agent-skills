#!/usr/bin/env node
import { handoffCommand } from "./lib/handoff-command.ts";
import { evidenceUrl } from "./lib/transport.ts";
import { randomUUID } from "node:crypto";
import path from "node:path";
import process from "node:process";
import { discoverBrowserBinary, runHeadlessAcquire } from "./lib/cdp.ts";
import {
  defaultWatchDir,
  finalizeHeadedDownload,
  prepareHeadedHandoff,
  runHeadedInteractive,
} from "./lib/headed.ts";
import { runHttpAcquire } from "./lib/http.ts";
import { validateLoopbackCdpUrl } from "./lib/ssrf.ts";
import type {
  AcquireKind,
  AcquireMode,
  AcquireResult,
  FetchOptions,
} from "./lib/types.ts";
import { appendLogRecord } from "./lib/validate.ts";

function printHelp(): void {
  console.log(
    `web-resource-acquire (Native Node TypeScript)

Usage:
  acquire.ts doctor [--browser-bin <path>] [--json]
  acquire.ts fetch --url <url> --out-dir <abs-dir> [options]
  acquire.ts headed-prepare --url <url> --out-dir <abs-dir> [options]
  acquire.ts headed-finalize --out-dir <abs-dir> (--file <abs-path> | --snapshot <abs-path>) [options]

Fetch options:
  --mode auto|http|headless|headed   Acquisition tier (default: auto)
  --kind auto|file|page              Expected target kind (default: auto)
  --filename <name>                  Target filename inside --out-dir
  --expected-ext <ext>               Expected extension (e.g. .pdf, .xlsx, .zip)
  --click-selector <css>             CSS selector to click in headless mode
  --click-text <text>                Visible link/button text to click in headless mode
  --wait-selector <css>              Wait for selector in headless mode
  --wait-ms <ms>                     Extra post-load settle time in ms (default: 800)
  --timeout-sec <sec>                Request/navigation/stall timeout in sec (default: 30)
  --max-total-sec <sec>              Hard total download cap in sec (default: max(10*timeout-sec, 600))
  --max-bytes <n>                    Maximum payload bytes (default: 209715200)
  --allow-headed                     In auto mode, wait interactively in headed browser if escalated
  --notify                           Trigger native OS notification when human action is needed
  --watch-dir <dir>                  Browser download directory (default: ~/Downloads)
  --expected-filename <name>         Exact filename expected from browser download
  --wait-timeout-sec <sec>           Interactive headed wait timeout in sec (default: 180)
  --parent-doi <doi>                 Optional parent DOI provenance tag (e.g. for SI files)
  --browser-bin <path>               Explicit Chrome/Chromium binary path
  --profile-dir <dir>                Dedicated isolated headed browser profile directory
  --browser-app <name>               macOS app name for native open (default: Google Chrome)
  --cdp-url <url>                    Isolated loopback fixture attachment; signed-in sessions use manual handoff
  --ai-targeted                      Extract Markdown with hidden-content and instruction heuristics
  --capture-network                  Capture XHR/document network responses into networkResources & .network-links.json
  --allow-private-ip                 Allow private/loopback/reserved IPs (SSRF guardrail blocks them by default)
  --header "Key: Value"              Extra HTTP header (repeatable)
  --log-file <abs-path>              Append non-secret JSONL execution log
  --no-save-page                     Return the page result without writing page artifacts
  --overwrite                        Overwrite existing filename in --out-dir
  --keep-tmp                         Keep temporary staging/snapshot artifacts
  --json                             Print structured JSON result

Exit codes:
  0  Success
  1  Error
  2  Invalid arguments
  3  Escalation or human action required
`.trim(),
  );
}

class ArgError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ArgError";
  }
}

function takeValue(argv: string[], index: number, flag: string): [string, number] {
  const eqIdx = argv[index]!.indexOf("=");
  if (eqIdx !== -1) {
    return [argv[index]!.slice(eqIdx + 1), index];
  }
  const next = argv[index + 1];
  if (next === undefined) {
    throw new ArgError(`Missing value for ${flag}`);
  }
  return [next, index + 1];
}

function parsePositiveInt(raw: string, flag: string): number {
  const n = Number(raw);
  if (!Number.isInteger(n) || n <= 0) {
    throw new ArgError(`${flag} must be a positive integer (got: ${raw})`);
  }
  return n;
}

function parseNonNegativeInt(raw: string, flag: string): number {
  const n = Number(raw);
  if (!Number.isInteger(n) || n < 0) {
    throw new ArgError(`${flag} must be a non-negative integer (got: ${raw})`);
  }
  return n;
}

function parseHeader(raw: string, headers: Record<string, string>): void {
  const idx = raw.indexOf(":");
  if (idx <= 0) {
    throw new ArgError('Invalid --header value (expected "Key: Value").');
  }
  const key = raw.slice(0, idx).trim();
  const val = raw.slice(idx + 1).trim();
  if (!/^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/.test(key) || /[^\t\x20-\x7e\x80-\xff]/.test(val)) {
    throw new ArgError("Invalid HTTP header name or value.");
  }
  headers[key.toLowerCase()] = val;
}

function validateHttpUrl(rawUrl: string): string {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    throw new ArgError("Invalid --url.");
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new ArgError(`Only http:// and https:// URLs are supported (got: ${parsed.protocol})`);
  }
  if (parsed.username || parsed.password) throw new ArgError("Embedded URL credentials are not accepted.");
  return parsed.toString();
}

function makeLogRecord(result: AcquireResult): Record<string, unknown> {
  let host = "";
  try {
    host = new URL(result.requestedUrl).host;
  } catch {
    host = "";
  }
  return {
    timestamp: new Date().toISOString(),
    runId: result.runId,
    host,
    modeRequested: result.modeRequested,
    modeUsed: result.modeUsed ?? null,
    recommendedMode: result.recommendedMode ?? null,
    status: result.status,
    errorCode: result.errorCode ?? null,
    bytes: result.file?.bytes ?? null,
    detectedFormat: result.file?.detectedFormat ?? (result.page ? "html" : null),
    durationMs: result.timingsMs.total,
    attempts: result.attempts,
  };
}

function exitCodeForResult(result: AcquireResult): number {
  if (result.status === "ok") return 0;
  if (result.status === "escalation_required" || result.status === "awaiting_human") return 3;
  return 1;
}

async function emitResult(result: AcquireResult, logFile?: string, asJson = false): Promise<number> {
  if (logFile) {
    await appendLogRecord(logFile, makeLogRecord(result));
  }
  if (asJson) {
    console.log(JSON.stringify(result, null, 2));
  } else {
    const target = result.file?.path ?? result.page?.htmlPath ?? result.snapshotPath ?? "";
    console.log(
      `[${result.status}] runId=${result.runId} mode=${result.modeUsed ?? result.modeRequested}${target ? ` path=${target}` : ""}${result.tmpDir ? ` tmpDir=${result.tmpDir}` : ""}${result.reason ? ` reason=${result.reason}` : ""}`,
    );
  }
  return exitCodeForResult(result);
}

async function handleDoctor(argv: string[]): Promise<number> {
  let browserBin: string | undefined;
  let asJson = false;
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]!;
    const flag = arg.includes("=") ? arg.slice(0, arg.indexOf("=")) : arg;
    if (flag === "--help" || flag === "-h") {
      printHelp();
      return 0;
    } else if (flag === "--json") {
      asJson = true;
    } else if (flag === "--browser-bin") {
      [browserBin, i] = takeValue(argv, i, flag);
    } else {
      throw new ArgError(`Unknown doctor option: ${arg}`);
    }
  }

  const browser = discoverBrowserBinary(browserBin);
  const payload = {
    ok: typeof fetch === "function" && typeof WebSocket === "function",
    nodeVersion: process.version,
    platform: process.platform,
    arch: process.arch,
    globalFetch: typeof fetch === "function",
    globalWebSocket: typeof WebSocket === "function",
    defaultWatchDir: defaultWatchDir(),
    headlessBrowser: browser
      ? {
          found: true,
          executablePath: browser.executablePath,
          isHeadlessShell: browser.isHeadlessShell,
        }
      : { found: false },
  };
  if (asJson) {
    console.log(JSON.stringify(payload, null, 2));
  } else {
    console.log(
      `Node=${payload.nodeVersion} fetch=${payload.globalFetch} ws=${payload.globalWebSocket} browser=${browser ? browser.executablePath : "NOT_FOUND"}`,
    );
  }
  return payload.ok ? 0 : 1;
}

async function handleFetch(argv: string[]): Promise<number> {
  const startedAtMs = Date.now();
  const runId = randomUUID();
  let url = "";
  let outDir = "";
  let mode: AcquireMode = "auto";
  let kind: AcquireKind = "auto";
  let filename: string | undefined;
  let expectedExt: string | undefined;
  let clickSelector: string | undefined;
  let clickText: string | undefined;
  let waitSelector: string | undefined;
  let waitMs = 800;
  let timeoutSec = 30;
  let maxTotalSec: number | undefined;
  let maxBytes = 200 * 1024 * 1024;
  let allowHeaded = false;
  let notify = false;
  let watchDir: string | undefined;
  let expectedFilename: string | undefined;
  let waitTimeoutSec = 180;
  let parentDoi: string | undefined;
  let browserBin: string | undefined;
  let profileDir: string | undefined;
  let browserApp: string | undefined;
  let cdpUrl: string | undefined;
  let aiTargeted = false;
  let captureNetwork = false;
  let allowPrivateIp = false;
  let logFile: string | undefined;
  let savePage = true;
  let overwrite = false;
  let keepTmp = false;
  let asJson = false;
  const headers: Record<string, string> = {};

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]!;
    const flag = arg.includes("=") ? arg.slice(0, arg.indexOf("=")) : arg;
    if (flag === "--help" || flag === "-h") {
      printHelp();
      return 0;
    } else if (flag === "--url") {
      [url, i] = takeValue(argv, i, flag);
    } else if (flag === "--out-dir") {
      [outDir, i] = takeValue(argv, i, flag);
    } else if (flag === "--mode") {
      const [val, nextIdx] = takeValue(argv, i, flag);
      i = nextIdx;
      if (val !== "auto" && val !== "http" && val !== "headless" && val !== "headed") {
        throw new ArgError(`Invalid --mode: ${val}`);
      }
      mode = val;
    } else if (flag === "--kind") {
      const [val, nextIdx] = takeValue(argv, i, flag);
      i = nextIdx;
      if (val !== "auto" && val !== "file" && val !== "page") {
        throw new ArgError(`Invalid --kind: ${val}`);
      }
      kind = val;
    } else if (flag === "--filename") {
      [filename, i] = takeValue(argv, i, flag);
    } else if (flag === "--expected-ext") {
      [expectedExt, i] = takeValue(argv, i, flag);
    } else if (flag === "--click-selector") {
      [clickSelector, i] = takeValue(argv, i, flag);
    } else if (flag === "--click-text") {
      [clickText, i] = takeValue(argv, i, flag);
    } else if (flag === "--wait-selector") {
      [waitSelector, i] = takeValue(argv, i, flag);
    } else if (flag === "--wait-ms") {
      const [val, nextIdx] = takeValue(argv, i, flag);
      i = nextIdx;
      waitMs = parseNonNegativeInt(val, flag);
    } else if (flag === "--timeout-sec") {
      const [val, nextIdx] = takeValue(argv, i, flag);
      i = nextIdx;
      timeoutSec = parsePositiveInt(val, flag);
    } else if (flag === "--max-total-sec") {
      const [val, nextIdx] = takeValue(argv, i, flag);
      i = nextIdx;
      maxTotalSec = parsePositiveInt(val, flag);
    } else if (flag === "--max-bytes") {
      const [val, nextIdx] = takeValue(argv, i, flag);
      i = nextIdx;
      maxBytes = parsePositiveInt(val, flag);
    } else if (flag === "--allow-headed") {
      allowHeaded = true;
    } else if (flag === "--notify") {
      notify = true;
    } else if (flag === "--watch-dir") {
      [watchDir, i] = takeValue(argv, i, flag);
    } else if (flag === "--expected-filename") {
      [expectedFilename, i] = takeValue(argv, i, flag);
    } else if (flag === "--wait-timeout-sec") {
      const [val, nextIdx] = takeValue(argv, i, flag);
      i = nextIdx;
      waitTimeoutSec = parsePositiveInt(val, flag);
    } else if (flag === "--parent-doi") {
      [parentDoi, i] = takeValue(argv, i, flag);
    } else if (flag === "--browser-bin") {
      [browserBin, i] = takeValue(argv, i, flag);
    } else if (flag === "--profile-dir") {
      [profileDir, i] = takeValue(argv, i, flag);
    } else if (flag === "--browser-app") {
      [browserApp, i] = takeValue(argv, i, flag);
    } else if (flag === "--cdp-url") {
      [cdpUrl, i] = takeValue(argv, i, flag);
    } else if (flag === "--ai-targeted") {
      aiTargeted = true;
    } else if (flag === "--capture-network") {
      captureNetwork = true;
    } else if (flag === "--allow-private-ip") {
      allowPrivateIp = true;
    } else if (flag === "--log-file") {
      [logFile, i] = takeValue(argv, i, flag);
    } else if (flag === "--header") {
      const [val, nextIdx] = takeValue(argv, i, flag);
      i = nextIdx;
      parseHeader(val, headers);
    } else if (flag === "--no-save-page") {
      savePage = false;
    } else if (flag === "--overwrite") {
      overwrite = true;
    } else if (flag === "--keep-tmp") {
      keepTmp = true;
    } else if (flag === "--json") {
      asJson = true;
    } else {
      throw new ArgError(`Unknown fetch option: ${arg}`);
    }
  }

  if (!url) throw new ArgError("fetch requires --url");
  if (!outDir) throw new ArgError("fetch requires --out-dir");

  let validatedCdpUrl: string | undefined;
  if (cdpUrl) {
    try {
      validatedCdpUrl = validateLoopbackCdpUrl(cdpUrl);
    } catch (err) {
      throw new ArgError(err instanceof Error ? err.message : String(err));
    }
  }

  const options: FetchOptions = {
    url: validateHttpUrl(url),
    outDir: path.resolve(outDir),
    mode,
    kind,
    filename,
    expectedExt,
    clickSelector,
    clickText,
    waitSelector,
    waitMs,
    timeoutSec,
    maxTotalSec,
    maxBytes,
    allowHeaded,
    notify,
    watchDir,
    expectedFilename,
    waitTimeoutSec,
    parentDoi,
    browserBin,
    profileDir,
    browserApp,
    cdpUrl: validatedCdpUrl,
    aiTargeted,
    captureNetwork,
    allowPrivateIp,
    logFile,
    headers,
    savePage,
    overwrite,
    keepTmp,
  };

  function emitFetchResult(result: AcquireResult): Promise<number> {
    if (result.recommendedMode === "headed" && !result.snapshotPath) {
      const urlArg = options.url === evidenceUrl(options.url) ? options.url : "<original URL>";
      Object.assign(result, handoffCommand(["headed-prepare", "--url", urlArg, "--out-dir", options.outDir, "--json"]));
    }
    return emitResult(result, logFile, asJson);
  }

  if (mode === "http") {
    if (options.cdpUrl) {
      throw new ArgError("--cdp-url cannot be combined with --mode http");
    }
    const res = await runHttpAcquire(options, runId, startedAtMs);
    return await emitFetchResult(res);
  }

  if (mode === "headless") {
    const res = await runHeadlessAcquire(options, runId, startedAtMs);
    return await emitFetchResult(res);
  }

  if (mode === "headed") {
    const res = await runHeadedInteractive({
      runId,
      url: options.url,
      outDir: options.outDir,
      watchDir: options.watchDir,
      expectedFilename: options.expectedFilename,
      expectedExt: options.expectedExt,
      filename: options.filename,
      parentDoi: options.parentDoi,
      notify: options.notify,
      allowPrivateIp: options.allowPrivateIp,
      browserApp: options.browserApp,
      profileDir: options.profileDir,
      browserBin: options.browserBin,
      waitTimeoutSec: options.waitTimeoutSec,
      maxBytes: options.maxBytes,
      overwrite: options.overwrite,
      keepTmp: options.keepTmp,
      startedAtMs,
    });
    return await emitFetchResult(res);
  }

  if (options.cdpUrl) {
    const cdpRes = await runHeadlessAcquire(options, runId, startedAtMs);
    return await emitFetchResult(cdpRes);
  }

  // Progressive auto mode: HTTP -> Headless (if needed) -> Headed (when allowed or surfaced cleanly)
  const httpRes = await runHttpAcquire(options, runId, startedAtMs);
  if (httpRes.status === "ok" || httpRes.status === "error") {
    return await emitFetchResult(httpRes);
  }

  const headlessRes = httpRes.recommendedMode === "headed"
    ? httpRes
    : await runHeadlessAcquire(options, runId, startedAtMs, httpRes.attempts);
  if (headlessRes.status === "ok" || headlessRes.status === "error") {
    return await emitFetchResult(headlessRes);
  }

  if (options.allowHeaded) {
    const headedRes = await runHeadedInteractive({
      runId,
      url: options.url,
      outDir: options.outDir,
      watchDir: options.watchDir,
      expectedFilename: options.expectedFilename,
      expectedExt: options.expectedExt,
      filename: options.filename,
      parentDoi: options.parentDoi,
      notify: options.notify,
      allowPrivateIp: options.allowPrivateIp,
      browserApp: options.browserApp,
      profileDir: options.profileDir,
      browserBin: options.browserBin,
      waitTimeoutSec: options.waitTimeoutSec,
      maxBytes: options.maxBytes,
      overwrite: options.overwrite,
      keepTmp: options.keepTmp,
      priorAttempts: headlessRes.attempts,
      startedAtMs,
    });
    return await emitFetchResult(
      headlessRes.tmpDir ? { ...headedRes, tmpDir: headlessRes.tmpDir } : headedRes,
    );
  }

  return await emitFetchResult(headlessRes);
}

async function handleHeadedPrepare(argv: string[]): Promise<number> {
  const startedAtMs = Date.now();
  const runId = randomUUID();
  let url = "";
  let outDir = "";
  let watchDir: string | undefined;
  let expectedFilename: string | undefined;
  let open = false;
  let notify = false;
  let browserApp: string | undefined;
  let profileDir: string | undefined;
  let browserBin: string | undefined;
  let logFile: string | undefined;
  let asJson = false;

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]!;
    const flag = arg.includes("=") ? arg.slice(0, arg.indexOf("=")) : arg;
    if (flag === "--help" || flag === "-h") {
      printHelp();
      return 0;
    } else if (flag === "--url") {
      [url, i] = takeValue(argv, i, flag);
    } else if (flag === "--out-dir") {
      [outDir, i] = takeValue(argv, i, flag);
    } else if (flag === "--watch-dir") {
      [watchDir, i] = takeValue(argv, i, flag);
    } else if (flag === "--expected-filename") {
      [expectedFilename, i] = takeValue(argv, i, flag);
    } else if (flag === "--open") {
      open = true;
    } else if (flag === "--notify") {
      notify = true;
    } else if (flag === "--browser-app") {
      [browserApp, i] = takeValue(argv, i, flag);
    } else if (flag === "--profile-dir") {
      [profileDir, i] = takeValue(argv, i, flag);
    } else if (flag === "--browser-bin") {
      [browserBin, i] = takeValue(argv, i, flag);
    } else if (flag === "--log-file") {
      [logFile, i] = takeValue(argv, i, flag);
    } else if (flag === "--json") {
      asJson = true;
    } else {
      throw new ArgError(`Unknown headed-prepare option: ${arg}`);
    }
  }

  if (!url) throw new ArgError("headed-prepare requires --url");
  if (!outDir) throw new ArgError("headed-prepare requires --out-dir");

  const res = await prepareHeadedHandoff({
    runId,
    url: validateHttpUrl(url),
    outDir: path.resolve(outDir),
    watchDir,
    expectedFilename,
    open,
    notify,
    browserApp,
    profileDir,
    browserBin,
    startedAtMs,
  });
  return await emitResult(res, logFile, asJson);
}

async function handleHeadedFinalize(argv: string[]): Promise<number> {
  const startedAtMs = Date.now();
  const runId = randomUUID();
  let outDir = "";
  let file: string | undefined;
  let snapshotPath: string | undefined;
  let expectedFilename: string | undefined;
  let expectedExt: string | undefined;
  let filename: string | undefined;
  let sourceUrl: string | undefined;
  let parentDoi: string | undefined;
  let maxBytes = 200 * 1024 * 1024;
  let logFile: string | undefined;
  let overwrite = false;
  let keepTmp = false;
  let asJson = false;

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]!;
    const flag = arg.includes("=") ? arg.slice(0, arg.indexOf("=")) : arg;
    if (flag === "--help" || flag === "-h") {
      printHelp();
      return 0;
    } else if (flag === "--out-dir") {
      [outDir, i] = takeValue(argv, i, flag);
    } else if (flag === "--file") {
      [file, i] = takeValue(argv, i, flag);
    } else if (flag === "--snapshot") {
      [snapshotPath, i] = takeValue(argv, i, flag);
    } else if (flag === "--expected-filename") {
      [expectedFilename, i] = takeValue(argv, i, flag);
    } else if (flag === "--expected-ext") {
      [expectedExt, i] = takeValue(argv, i, flag);
    } else if (flag === "--filename") {
      [filename, i] = takeValue(argv, i, flag);
    } else if (flag === "--source-url") {
      [sourceUrl, i] = takeValue(argv, i, flag);
    } else if (flag === "--parent-doi") {
      [parentDoi, i] = takeValue(argv, i, flag);
    } else if (flag === "--max-bytes") {
      const [val, nextIdx] = takeValue(argv, i, flag);
      i = nextIdx;
      maxBytes = parsePositiveInt(val, flag);
    } else if (flag === "--log-file") {
      [logFile, i] = takeValue(argv, i, flag);
    } else if (flag === "--overwrite") {
      overwrite = true;
    } else if (flag === "--keep-tmp") {
      keepTmp = true;
    } else if (flag === "--json") {
      asJson = true;
    } else {
      throw new ArgError(`Unknown headed-finalize option: ${arg}`);
    }
  }

  if (!outDir) throw new ArgError("headed-finalize requires --out-dir");
  if (!file && !snapshotPath) {
    throw new ArgError("headed-finalize requires --file or --snapshot");
  }

  const res = await finalizeHeadedDownload({
    runId,
    outDir: path.resolve(outDir),
    file,
    snapshotPath,
    expectedFilename,
    expectedExt,
    filename,
    sourceUrl,
    parentDoi,
    maxBytes,
    overwrite,
    keepTmp,
    startedAtMs,
  });
  return await emitResult(res, logFile, asJson);
}

async function main(): Promise<void> {
  const [subcommand, ...rest] = process.argv.slice(2);
  if (!subcommand || subcommand === "--help" || subcommand === "-h") {
    printHelp();
    process.exitCode = 0;
    return;
  }

  if (subcommand === "doctor") {
    process.exitCode = await handleDoctor(rest);
  } else if (subcommand === "fetch") {
    process.exitCode = await handleFetch(rest);
  } else if (subcommand === "headed-prepare") {
    process.exitCode = await handleHeadedPrepare(rest);
  } else if (subcommand === "headed-finalize") {
    process.exitCode = await handleHeadedFinalize(rest);
  } else if (
    subcommand.startsWith("--") &&
    [subcommand, ...rest].some((arg) => arg === "--url" || arg.startsWith("--url="))
  ) {
    process.exitCode = await handleFetch([subcommand, ...rest]);
  } else {
    throw new ArgError(
      `Unknown subcommand: ${subcommand}. Supported subcommands: doctor, fetch, headed-prepare, headed-finalize.`,
    );
  }
}

main().catch((err) => {
  if (err instanceof ArgError) {
    console.error(JSON.stringify({ status: "error", errorCode: "INVALID_ARGS", reason: err.message }));
    process.exitCode = 2;
    return;
  }
  const msg = err instanceof Error ? err.message : String(err);
  console.error(JSON.stringify({ status: "error", errorCode: "UNEXPECTED_ERROR", reason: msg }));
  process.exitCode = 1;
});
