import { handoffCommand } from "./handoff-command.ts";
import { assertPublicUrl } from "./ssrf.ts";
import { evidenceUrl } from "./transport.ts";
import { spawn, spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { lstat, readdir, readFile, rm, stat } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { discoverBrowserBinary } from "./cdp.ts";
import type {
  AcquireAttempt,
  AcquireResult,
  HeadedSnapshot,
  HeadedSnapshotEntry,
} from "./types.ts";
import {
  commitFileWithManifest,
  deriveFilenameFromResponse,
  ensureSafeOutDir,
  inspectFileBytes,
  isPartialDownloadFilename,
  normalizeExtension,
  readFileBytesBounded,
  sanitizeFilename,
  writeAtomicallyInDir,
} from "./validate.ts";

export function defaultWatchDir(): string {
  return path.join(os.homedir(), "Downloads");
}

function isDisallowedDefaultProfileDir(profileDir: string): boolean {
  const resolved = path.resolve(profileDir);
  const home = os.homedir();
  const forbiddenPrefixes = [
    path.join(home, "Library", "Application Support", "Google", "Chrome"),
    path.join(home, "Library", "Application Support", "Chromium"),
    path.join(home, ".config", "google-chrome"),
    path.join(home, ".config", "chromium"),
  ];
  return forbiddenPrefixes.some(
    (prefix) => resolved === prefix || resolved.startsWith(prefix + path.sep),
  );
}

/**
 * Open URL in the user's running native browser (preserving Tsinghua IP / institutional sessions)
 * or in an explicitly isolated headed profile directory.
 */
export function openInNativeBrowser(
  url: string,
  options?: { browserApp?: string; profileDir?: string; browserBin?: string },
): { opened: boolean; detail: string } {
  if (options?.profileDir) {
    const resolvedProfile = path.resolve(options.profileDir);
    if (isDisallowedDefaultProfileDir(resolvedProfile)) {
      throw new Error(
        `Refusing system default Chrome profile path for isolated launch: ${resolvedProfile}`,
      );
    }
    const browser = discoverBrowserBinary(options.browserBin);
    if (!browser || browser.isHeadlessShell) {
      throw new Error("No full headed Chrome/Chromium binary found for isolated --profile-dir launch.");
    }
    const child = spawn(
      browser.executablePath,
      [
        `--user-data-dir=${resolvedProfile}`,
        "--no-first-run",
        "--no-default-browser-check",
        url,
      ],
      { detached: true, stdio: "ignore", shell: false },
    );
    child.unref();
    return { opened: true, detail: `Launched headed browser with dedicated profile ${resolvedProfile}` };
  }

  if (process.platform === "darwin") {
    const browserApp = options?.browserApp ?? "Google Chrome";
    const res = spawnSync("open", ["-a", browserApp, url], {
      encoding: "utf8",
      shell: false,
    });
    if (res.status === 0) {
      return { opened: true, detail: `Opened in ${browserApp}` };
    }
    const fallback = spawnSync("open", [url], { encoding: "utf8", shell: false });
    return {
      opened: fallback.status === 0,
      detail: fallback.status === 0 ? "Opened in default macOS browser" : fallback.stderr?.trim() || "Browser launcher failed.",
    };
  }

  if (process.platform === "win32") {
    const res = spawnSync("rundll32.exe", ["url.dll,FileProtocolHandler", url], {
      encoding: "utf8",
      shell: false,
    });
    return { opened: res.status === 0, detail: res.status === 0 ? "Opened in default browser" : res.stderr?.trim() || "Browser launcher failed." };
  }

  const res = spawnSync("xdg-open", [url], { encoding: "utf8", shell: false });
  return { opened: res.status === 0, detail: res.status === 0 ? "Opened via xdg-open" : res.stderr?.trim() || "Browser launcher failed." };
}

/**
 * Show a non-blocking/modal user notification on macOS when human action is required.
 */
export function notifyHuman(title: string, message: string): { shown: boolean; fallbackRequired: boolean } {
  if (process.platform !== "darwin") {
    return { shown: false, fallbackRequired: true };
  }
  const escapeAppleScript = (s: string) => s.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
  const script = `display dialog "${escapeAppleScript(message)}" with title "${escapeAppleScript(title)}" buttons {"OK"} default button "OK" giving up after 15`;
  const res = spawnSync("osascript", ["-e", script], {
    encoding: "utf8",
    shell: false,
    timeout: 20000,
  });
  return { shown: res.status === 0, fallbackRequired: res.status !== 0 };
}

async function listWatchDirEntries(watchDir: string): Promise<HeadedSnapshotEntry[]> {
  const resolved = path.resolve(watchDir);
  if (!existsSync(resolved)) return [];
  const names = await readdir(resolved);
  const entries: HeadedSnapshotEntry[] = [];
  for (const name of names) {
    if (name.startsWith(".")) continue;
    const fullPath = path.join(resolved, name);
    try {
      const st = await lstat(fullPath);
      if (st.isSymbolicLink() || !st.isFile()) continue;
      entries.push({ name, size: st.size, mtimeMs: st.mtimeMs });
    } catch {
      // ignore transient files disappearing mid-scan
    }
  }
  return entries;
}

/**
 * Step 1 of two-step headed handoff: capture watchDir snapshot, optionally open native Chrome & notify human.
 */
export async function prepareHeadedHandoff(input: {
  runId: string;
  url: string;
  outDir: string;
  watchDir?: string;
  expectedFilename?: string;
  open?: boolean;
  notify?: boolean;
  allowPrivateIp?: boolean;
  browserApp?: string;
  profileDir?: string;
  browserBin?: string;
  priorAttempts?: AcquireAttempt[];
  startedAtMs?: number;
}): Promise<AcquireResult> {
  const startedAtMs = input.startedAtMs ?? Date.now();
  const watchDir = path.resolve(input.watchDir ?? defaultWatchDir());
  const safeOutDir = await ensureSafeOutDir(input.outDir);
  const entries = await listWatchDirEntries(watchDir);

  const snapshot: HeadedSnapshot = {
    schemaVersion: "web-resource-acquire.snapshot.v1",
    runId: input.runId,
    createdAt: new Date().toISOString(),
    requestedUrl: evidenceUrl(input.url),
    watchDir,
    ...(input.expectedFilename ? { expectedFilename: input.expectedFilename } : {}),
    entries,
  };

  const snapshotPath = await writeAtomicallyInDir(
    safeOutDir,
    `headed-snapshot-${input.runId}.json`,
    JSON.stringify(snapshot, null, 2) + "\n",
    input.runId,
    true,
  );

  let browserNote = "";
  if (input.open) {
    await assertPublicUrl(input.url, { allowPrivateIp: input.allowPrivateIp === true });
    const opened = openInNativeBrowser(input.url, {
      browserApp: input.browserApp,
      profileDir: input.profileDir,
      browserBin: input.browserBin,
    });
    browserNote = opened.detail;
  }

  if (input.notify) {
    notifyHuman(
      "Web Resource Acquire - Action Needed",
      `After signing in inside your browser, manually click Download / Save into:\n${watchDir}\n\nURL: ${evidenceUrl(input.url)}\n(Agent cannot click inside your personal Chrome profile.)`,
    );
  }

  const finalize = handoffCommand(["headed-finalize", "--out-dir", safeOutDir, "--snapshot", snapshotPath,
    ...(input.expectedFilename ? ["--expected-filename", input.expectedFilename] : []), "--json"]);

  return {
    status: "awaiting_human",
    runId: input.runId,
    requestedUrl: evidenceUrl(input.url),
    modeRequested: "headed",
    modeUsed: "headed",
    reason: `After signing in inside your browser, manually click Download / Save into ${watchDir} (Agent cannot click inside your personal Chrome profile).${browserNote ? ` (${browserNote})` : ""}`,
    snapshotPath,
    watchDir,
    ...finalize,
    attempts: [
      ...(input.priorAttempts ?? []),
      {
        mode: "headed",
        outcome: "awaiting_human",
        durationMs: Date.now() - startedAtMs,
        reason: "Snapshot prepared; awaiting human download.",
      },
    ],
    timingsMs: { total: Date.now() - startedAtMs },
  };
}

function findNewCandidates(
  snapshot: HeadedSnapshot,
  current: HeadedSnapshotEntry[],
  expectedFilename?: string,
): HeadedSnapshotEntry[] {
  const prevByName = new Map(snapshot.entries.map((e) => [e.name, e]));
  const changed = current.filter((entry) => {
    if (isPartialDownloadFilename(entry.name)) return false;
    const prev = prevByName.get(entry.name);
    if (!prev) return true;
    return entry.size !== prev.size || entry.mtimeMs > prev.mtimeMs + 1;
  });

  if (expectedFilename) {
    const target = expectedFilename.trim();
    return changed.filter((entry) => entry.name === target);
  }
  return changed;
}

/**
 * Step 2 of two-step headed handoff: verify exact file or snapshot diff, inspect bytes, and commit atomically.
 */
export async function finalizeHeadedDownload(input: {
  runId: string;
  outDir: string;
  file?: string;
  snapshotPath?: string;
  expectedFilename?: string;
  expectedExt?: string;
  filename?: string;
  sourceUrl?: string;
  parentDoi?: string;
  maxBytes: number;
  overwrite: boolean;
  keepTmp: boolean;
  startedAtMs?: number;
}): Promise<AcquireResult> {
  const startedAtMs = input.startedAtMs ?? Date.now();
  const safeOutDir = await ensureSafeOutDir(input.outDir);

  let resolvedSourcePath: string;
  let sourceUrl = input.sourceUrl ?? "about:manual-browser";
  let snapshotLoadedPath: string | undefined;

  if (input.file) {
    resolvedSourcePath = path.resolve(input.file);
    if (isPartialDownloadFilename(resolvedSourcePath)) {
      return {
        status: "error",
        runId: input.runId,
        requestedUrl: evidenceUrl(sourceUrl),
        modeRequested: "headed",
        modeUsed: "headed",
        errorCode: "PARTIAL_DOWNLOAD_FILE",
        reason: `Refusing incomplete browser download file: ${resolvedSourcePath}`,
        attempts: [{ mode: "headed", outcome: "error", durationMs: Date.now() - startedAtMs, errorCode: "PARTIAL_DOWNLOAD_FILE" }],
        timingsMs: { total: Date.now() - startedAtMs },
      };
    }
  } else if (input.snapshotPath) {
    snapshotLoadedPath = path.resolve(input.snapshotPath);
    const rawSnapshot = await readFile(snapshotLoadedPath, "utf8");
    const snapshot = JSON.parse(rawSnapshot) as HeadedSnapshot;
    sourceUrl = input.sourceUrl ?? snapshot.requestedUrl;
    const expectedName = input.expectedFilename ?? snapshot.expectedFilename;
    const currentEntries = await listWatchDirEntries(snapshot.watchDir);
    const candidates = findNewCandidates(snapshot, currentEntries, expectedName);

    if (candidates.length === 0) {
      return {
        status: "awaiting_human",
        runId: input.runId,
        requestedUrl: evidenceUrl(sourceUrl),
        modeRequested: "headed",
        modeUsed: "headed",
        errorCode: "NO_NEW_DOWNLOAD_FOUND",
        reason: expectedName
          ? `Expected file '${expectedName}' not yet present in ${snapshot.watchDir}.`
          : `No new completed non-partial file found in ${snapshot.watchDir} since snapshot.`,
        snapshotPath: snapshotLoadedPath,
        watchDir: snapshot.watchDir,
        attempts: [{ mode: "headed", outcome: "awaiting_human", durationMs: Date.now() - startedAtMs, errorCode: "NO_NEW_DOWNLOAD_FOUND" }],
        timingsMs: { total: Date.now() - startedAtMs },
      };
    }

    if (candidates.length > 1) {
      return {
        status: "error",
        runId: input.runId,
        requestedUrl: evidenceUrl(sourceUrl),
        modeRequested: "headed",
        modeUsed: "headed",
        errorCode: "AMBIGUOUS_DOWNLOAD_CANDIDATES",
        reason: `Multiple new files appeared in ${snapshot.watchDir} (${candidates.map((c) => c.name).join(", ")}); pass --file or --expected-filename to bind exact file.`,
        snapshotPath: snapshotLoadedPath,
        watchDir: snapshot.watchDir,
        attempts: [{ mode: "headed", outcome: "error", durationMs: Date.now() - startedAtMs, errorCode: "AMBIGUOUS_DOWNLOAD_CANDIDATES" }],
        timingsMs: { total: Date.now() - startedAtMs },
      };
    }

    resolvedSourcePath = path.join(snapshot.watchDir, candidates[0]!.name);
  } else {
    return {
      status: "error",
      runId: input.runId,
      requestedUrl: evidenceUrl(sourceUrl),
      modeRequested: "headed",
      modeUsed: "headed",
      errorCode: "MISSING_FINALIZE_SOURCE",
      reason: "Either --file or --snapshot is required for headed-finalize.",
      attempts: [{ mode: "headed", outcome: "error", durationMs: Date.now() - startedAtMs, errorCode: "MISSING_FINALIZE_SOURCE" }],
      timingsMs: { total: Date.now() - startedAtMs },
    };
  }

  let fileBytes: Uint8Array;
  try {
    fileBytes = await readFileBytesBounded(resolvedSourcePath, input.maxBytes);
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    return {
      status: "error",
      runId: input.runId,
      requestedUrl: evidenceUrl(sourceUrl),
      modeRequested: "headed",
      modeUsed: "headed",
      errorCode: "UNREADABLE_DOWNLOAD_FILE",
      reason: msg,
      attempts: [{ mode: "headed", outcome: "error", durationMs: Date.now() - startedAtMs, errorCode: "UNREADABLE_DOWNLOAD_FILE", reason: msg }],
      timingsMs: { total: Date.now() - startedAtMs },
    };
  }

  const targetName = input.filename
    ? sanitizeFilename(input.filename, input.expectedExt)
    : sanitizeFilename(
        path.basename(resolvedSourcePath) || deriveFilenameFromResponse(sourceUrl, null, null, undefined, input.expectedExt),
        input.expectedExt,
      );

  const inspectExt =
    normalizeExtension(input.expectedExt) ?? normalizeExtension(path.extname(targetName));
  const inspection = inspectFileBytes(fileBytes, inspectExt, null);

  if (!inspection.ok) {
    return {
      status: "error",
      runId: input.runId,
      requestedUrl: evidenceUrl(sourceUrl),
      modeRequested: "headed",
      modeUsed: "headed",
      errorCode: inspection.errorCode ?? "INVALID_FILE_PAYLOAD",
      reason: inspection.reason ?? "Downloaded file failed byte-level validation.",
      attempts: [
        {
          mode: "headed",
          outcome: "error",
          durationMs: Date.now() - startedAtMs,
          errorCode: inspection.errorCode ?? "INVALID_FILE_PAYLOAD",
          reason: inspection.reason,
        },
      ],
      timingsMs: { total: Date.now() - startedAtMs },
    };
  }

  const committed = await commitFileWithManifest({
    outDir: safeOutDir,
    targetFilename: targetName,
    runId: input.runId,
    overwrite: input.overwrite,
    bytesData: fileBytes,
    manifest: {
      runId: input.runId,
      requestedUrl: evidenceUrl(sourceUrl),
      finalUrl: evidenceUrl(sourceUrl),
      modeUsed: "headed",
      kind: "file",
      contentType: null,
      detectedFormat: inspection.detectedFormat,
      accessBasis: "user_authorized_browser",
      ...(input.parentDoi ? { parentDoi: input.parentDoi } : {}),
      acquiredAt: new Date().toISOString(),
      timingsMs: { total: Date.now() - startedAtMs },
    },
  });

  if (snapshotLoadedPath && !input.keepTmp) {
    await rm(snapshotLoadedPath, { force: true }).catch(() => undefined);
  }

  return {
    status: "ok",
    runId: input.runId,
    requestedUrl: evidenceUrl(sourceUrl),
    finalUrl: evidenceUrl(sourceUrl),
    modeRequested: "headed",
    modeUsed: "headed",
    file: {
      path: committed.savedPath,
      filename: path.basename(committed.savedPath),
      sha256: committed.sha256,
      bytes: committed.bytes,
      detectedFormat: inspection.detectedFormat,
      contentType: null,
    },
    manifestPath: committed.manifestPath,
    attempts: [{ mode: "headed", outcome: "ok", durationMs: Date.now() - startedAtMs }],
    timingsMs: { total: Date.now() - startedAtMs },
  };
}

/**
 * Interactive headed wait loop: prepare snapshot, open native browser, poll until new stable file appears.
 */
export async function runHeadedInteractive(input: {
  runId: string;
  url: string;
  outDir: string;
  watchDir?: string;
  expectedFilename?: string;
  expectedExt?: string;
  filename?: string;
  parentDoi?: string;
  notify?: boolean;
  allowPrivateIp?: boolean;
  browserApp?: string;
  profileDir?: string;
  browserBin?: string;
  waitTimeoutSec: number;
  maxBytes: number;
  overwrite: boolean;
  keepTmp: boolean;
  priorAttempts?: AcquireAttempt[];
  startedAtMs: number;
}): Promise<AcquireResult> {
  const prep = await prepareHeadedHandoff({
    runId: input.runId,
    url: input.url,
    outDir: input.outDir,
    watchDir: input.watchDir,
    expectedFilename: input.expectedFilename,
    open: true,
    allowPrivateIp: input.allowPrivateIp,
    notify: input.notify,
    browserApp: input.browserApp,
    profileDir: input.profileDir,
    browserBin: input.browserBin,
    priorAttempts: input.priorAttempts,
    startedAtMs: input.startedAtMs,
  });

  if (!prep.snapshotPath || !prep.watchDir) {
    return prep;
  }

  const rawSnap = await readFile(prep.snapshotPath, "utf8");
  const snapshot = JSON.parse(rawSnap) as HeadedSnapshot;
  const deadline = Date.now() + input.waitTimeoutSec * 1000;
  let lastSeenSize = new Map<string, number>();

  while (Date.now() < deadline) {
    const current = await listWatchDirEntries(prep.watchDir);
    const candidates = findNewCandidates(snapshot, current, input.expectedFilename);
    if (candidates.length === 1) {
      const candidate = candidates[0]!;
      const fullPath = path.join(prep.watchDir, candidate.name);
      const st = await stat(fullPath).catch(() => null);
      if (st && st.size > 0 && lastSeenSize.get(candidate.name) === st.size) {
        return await finalizeHeadedDownload({
          runId: input.runId,
          outDir: input.outDir,
          snapshotPath: prep.snapshotPath,
          expectedFilename: input.expectedFilename,
          expectedExt: input.expectedExt,
          filename: input.filename,
          sourceUrl: input.url,
          parentDoi: input.parentDoi,
          maxBytes: input.maxBytes,
          overwrite: input.overwrite,
          keepTmp: input.keepTmp,
          startedAtMs: input.startedAtMs,
        });
      }
      if (st) {
        lastSeenSize.set(candidate.name, st.size);
      }
    }
    await delay(1000);
  }

  return prep;
}
