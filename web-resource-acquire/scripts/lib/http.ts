import path from "node:path";
import { htmlToCleanMarkdown } from "./markdown.ts";
import { evidenceUrl, requestPinned } from "./transport.ts";
import { SsrfBlockedError } from "./ssrf.ts";
import type { AcquireAttempt, AcquireResult, FetchOptions } from "./types.ts";
import {
  commitFileWithManifest,
  commitPageWithManifest,
  deriveFilenameFromResponse,
  detectChallengeInHtml,
  detectSoftNotFoundInHtml,
  extractLinksFromHtml,
  extractTextAndTitleFromHtml,
  inspectFileBytes,
  isLikelyJsShell,
  normalizeExtension,
} from "./validate.ts";

const DEFAULT_USER_AGENT =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36";

function isDocumentUrlHint(urlStr: string, expectedExt?: string | null): boolean {
  if (expectedExt && expectedExt !== ".html" && expectedExt !== ".htm") {
    return true;
  }
  try {
    const ext = path.posix.extname(new URL(urlStr).pathname).toLowerCase();
    return Boolean(ext && ext !== ".html" && ext !== ".htm" && ext !== ".php" && ext !== ".aspx");
  } catch {
    return false;
  }
}

async function readResponseWithLimit(
  response: Response,
  maxBytes: number,
  onProgress?: () => void,
): Promise<Uint8Array> {
  const contentLen = response.headers.get("content-length");
  if (contentLen) {
    const parsed = Number(contentLen);
    if (Number.isFinite(parsed) && parsed > maxBytes) {
      await response.body?.cancel();
      throw new Error(`Response Content-Length (${parsed}) exceeds maxBytes (${maxBytes}).`);
    }
  }

  if (!response.body) {
    return new Uint8Array(0);
  }

  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    if (value && value.byteLength > 0) {
      total += value.byteLength;
      if (total > maxBytes) {
        await reader.cancel().catch(() => undefined);
        throw new Error(`Response body exceeded maxBytes (${maxBytes}).`);
      }
      chunks.push(value);
      onProgress?.();
    }
  }

  const out = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return out;
}

const MAX_REDIRECT_HOPS = 10;
const REDIRECT_STATUSES = new Set([301, 302, 303, 307, 308]);

async function fetchWithSsrfGuard(
  initialUrl: string,
  headers: Record<string, string>,
  signal: AbortSignal,
  allowPrivateIp: boolean,
  onProgress: () => void,
): Promise<{ response: Response; finalUrl: string }> {
  let currentUrl = initialUrl;

  const defaults = {
    "user-agent": DEFAULT_USER_AGENT,
    accept: "application/pdf,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,application/octet-stream,text/html,application/xhtml+xml,*/*;q=0.8",
    "accept-language": "en-US,en;q=0.9,zh;q=0.7",
  };
  let includeCustomHeaders = true;
  for (let hop = 0; hop <= MAX_REDIRECT_HOPS; hop++) {
    const response = await requestPinned(currentUrl,
      includeCustomHeaders ? { ...defaults, ...headers } : defaults, signal, allowPrivateIp);
    onProgress();

    if (REDIRECT_STATUSES.has(response.status)) {
      const location = response.headers.get("location");
      if (!location) {
        return { response, finalUrl: currentUrl };
      }
      await response.body?.cancel().catch(() => undefined);
      if (hop === MAX_REDIRECT_HOPS) {
        throw new Error(`Exceeded maximum redirects (${MAX_REDIRECT_HOPS}).`);
      }
      const nextUrl = new URL(location, currentUrl).toString();
      if (new URL(nextUrl).origin !== new URL(currentUrl).origin) includeCustomHeaders = false;
      currentUrl = nextUrl;
      continue;
    }

    return { response, finalUrl: response.url || currentUrl };
  }

  throw new Error(`Exceeded maximum redirects (${MAX_REDIRECT_HOPS}).`);
}

/**
 * Tier 1: Fast HTTP retrieval using native Node fetch.
 */
export async function runHttpAcquire(
  options: FetchOptions,
  runId: string,
  startedAtMs: number,
): Promise<AcquireResult> {
  const attemptStart = Date.now();
  const controller = new AbortController();
  const stallTimeoutMs = options.timeoutSec * 1000;
  const hardCapMs =
    options.maxTotalSec !== undefined
      ? options.maxTotalSec * 1000
      : Math.max(stallTimeoutMs * 10, 600_000);

  let stallHandle: ReturnType<typeof setTimeout> | undefined;
  let hardCapHandle: ReturnType<typeof setTimeout> | undefined;

  const resetStallTimer = () => {
    if (stallHandle) clearTimeout(stallHandle);
    stallHandle = setTimeout(() => controller.abort(new Error(`HTTP activity stalled for ${options.timeoutSec}s`)), stallTimeoutMs);
  };
  resetStallTimer();
  hardCapHandle = setTimeout(
    () => controller.abort(new Error(`HTTP download exceeded hard cap (${Math.round(hardCapMs / 1000)}s)`)),
    hardCapMs,
  );

  let response: Response;
  let bytesData: Uint8Array;
  let resolvedFinalUrl = options.url;

  try {
    const fetched = await fetchWithSsrfGuard(
      options.url,
      options.headers,
      controller.signal,
      options.allowPrivateIp,
      resetStallTimer,
    );
    response = fetched.response;
    resolvedFinalUrl = fetched.finalUrl;
    bytesData = await readResponseWithLimit(response, options.maxBytes, resetStallTimer);
  } catch (err) {
    const durationMs = Date.now() - attemptStart;
    if (err instanceof SsrfBlockedError) {
      return {
        status: "error",
        runId,
        requestedUrl: evidenceUrl(options.url),
        modeRequested: options.mode,
        modeUsed: "http",
        errorCode: "PRIVATE_IP_BLOCKED",
        reason: err.message,
        attempts: [
          {
            mode: "http",
            outcome: "error",
            durationMs,
            errorCode: "PRIVATE_IP_BLOCKED",
            reason: err.message,
          },
        ],
        timingsMs: { total: Date.now() - startedAtMs },
      };
    }
    const cause = controller.signal.aborted ? controller.signal.reason : err;
    const message = cause instanceof Error ? cause.message : String(cause);
    const attempt: AcquireAttempt = {
      mode: "http",
      outcome: "escalation_required",
      durationMs,
      errorCode: "HTTP_TRANSPORT_ERROR",
      reason: message,
    };
    return {
      status: "escalation_required",
      runId,
      requestedUrl: evidenceUrl(options.url),
      modeRequested: options.mode,
      recommendedMode: "headless",
      errorCode: "HTTP_TRANSPORT_ERROR",
      reason: `HTTP fetch failed (${message}).`,
      attempts: [attempt],
      timingsMs: { total: Date.now() - startedAtMs },
    };
  } finally {
    if (stallHandle) clearTimeout(stallHandle);
    if (hardCapHandle) clearTimeout(hardCapHandle);
  }

  const durationMs = Date.now() - attemptStart;
  const finalUrl = evidenceUrl(resolvedFinalUrl);
  const contentType = response.headers.get("content-type");
  const contentDisposition = response.headers.get("content-disposition");
  const httpStatus = response.status;

  if (httpStatus === 401) {
    const htmlPreview = Buffer.from(bytesData.subarray(0, 65536)).toString("utf8");
    const { title } = extractTextAndTitleFromHtml(htmlPreview);
    const challenge = detectChallengeInHtml(htmlPreview, title, finalUrl, httpStatus);
    const attempt: AcquireAttempt = {
      mode: "http",
      outcome: "escalation_required",
      durationMs,
      httpStatus,
      errorCode: "HTTP_AUTH_REQUIRED",
      reason: "HTTP 401 unauthorized",
    };
    return {
      status: "escalation_required",
      runId,
      requestedUrl: evidenceUrl(options.url),
      finalUrl,
      modeRequested: options.mode,
      recommendedMode: "headed",
      errorCode: "HTTP_AUTH_REQUIRED",
      reason: "HTTP 401 returned; authentication or institutional access required.",
      challenge,
      attempts: [attempt],
      timingsMs: { total: Date.now() - startedAtMs },
    };
  }

  if (httpStatus === 403 || httpStatus === 429 || httpStatus >= 500) {
    const htmlPreview = Buffer.from(bytesData.subarray(0, 65536)).toString("utf8");
    const { title } = extractTextAndTitleFromHtml(htmlPreview);
    const challenge = detectChallengeInHtml(htmlPreview, title, finalUrl, httpStatus);
    const recommendedMode = httpStatus === 429 || challenge.kind === "captcha" || challenge.kind === "auth" || challenge.kind === "waf" ? "headed" : "headless";
    const attempt: AcquireAttempt = {
      mode: "http",
      outcome: "escalation_required",
      durationMs,
      httpStatus,
      errorCode: `HTTP_${httpStatus}`,
      reason: `HTTP status ${httpStatus}`,
    };
    return {
      status: "escalation_required",
      runId,
      requestedUrl: evidenceUrl(options.url),
      finalUrl,
      modeRequested: options.mode,
      recommendedMode,
      errorCode: `HTTP_${httpStatus}`,
      reason: `HTTP status ${httpStatus} returned by server.`,
      challenge,
      attempts: [attempt],
      timingsMs: { total: Date.now() - startedAtMs },
    };
  }

  if (httpStatus === 404 || httpStatus === 410) {
    const attempt: AcquireAttempt = {
      mode: "http",
      outcome: "error",
      durationMs,
      httpStatus,
      errorCode: "HTTP_NOT_FOUND",
      reason: `HTTP ${httpStatus} Not Found`,
    };
    return {
      status: "error",
      runId,
      requestedUrl: evidenceUrl(options.url),
      finalUrl,
      modeRequested: options.mode,
      errorCode: "HTTP_NOT_FOUND",
      reason: `HTTP status ${httpStatus} Not Found returned by server.`,
      attempts: [attempt],
      timingsMs: { total: Date.now() - startedAtMs },
    };
  }

  if (!response.ok) {
    const errorCode = `HTTP_${httpStatus}`;
    return {
      status: "error", runId, requestedUrl: evidenceUrl(options.url), finalUrl,
      modeRequested: options.mode, modeUsed: "http", errorCode,
      reason: `HTTP ${httpStatus} returned by server.`,
      attempts: [{ mode: "http", outcome: "error", httpStatus, durationMs, errorCode }],
      timingsMs: { total: Date.now() - startedAtMs },
    };
  }

  const hintedExt = normalizeExtension(options.expectedExt) ??
    (options.filename ? normalizeExtension(path.extname(options.filename)) : null) ??
    (isDocumentUrlHint(finalUrl, options.expectedExt)
      ? normalizeExtension(path.posix.extname(new URL(finalUrl).pathname))
      : null);

  const inspectExt = hintedExt ?? (contentDisposition
    ? normalizeExtension(path.extname(deriveFilenameFromResponse(finalUrl, contentDisposition, contentType)))
    : null);
  const inspection = inspectFileBytes(bytesData, inspectExt, contentType);

  const needsBrowser = Boolean(options.clickSelector || options.clickText || options.waitSelector || options.captureNetwork);
  function browserRequired(discoveredLinks?: AcquireResult["discoveredLinks"]): AcquireResult {
    const errorCode = "INTERACTION_REQUIRED";
    return {
      status: "escalation_required", runId, requestedUrl: evidenceUrl(options.url), finalUrl,
      modeRequested: options.mode, recommendedMode: "headless", errorCode,
      reason: "The requested interaction or network capture requires the browser.",
      ...(discoveredLinks ? { discoveredLinks } : {}),
      attempts: [{ mode: "http", outcome: "escalation_required", durationMs, httpStatus, errorCode }],
      timingsMs: { total: Date.now() - startedAtMs },
    };
  }
  if (!inspection.isHtml && needsBrowser) return browserRequired();

  if (inspection.isHtml) {
    const html = Buffer.from(bytesData).toString("utf8");
    const { title, text } = extractTextAndTitleFromHtml(html);
    const challenge = detectChallengeInHtml(html, title, finalUrl, httpStatus);
    const links = extractLinksFromHtml(html, resolvedFinalUrl).map(link => ({ ...link, href: evidenceUrl(link.href) }));

    if (challenge.detected) {
      const recommendedMode =
        challenge.kind === "captcha" || challenge.kind === "auth" || challenge.kind === "waf" ? "headed" : "headless";
      return {
        status: "escalation_required",
        runId,
        requestedUrl: evidenceUrl(options.url),
        finalUrl,
        modeRequested: options.mode,
        recommendedMode,
        errorCode: "CHALLENGE_DETECTED",
        reason: challenge.reasons.join("; "),
        challenge,
        discoveredLinks: links.slice(0, 20),
        attempts: [
          {
            mode: "http",
            outcome: "escalation_required",
            durationMs,
            httpStatus,
            errorCode: "CHALLENGE_DETECTED",
            reason: challenge.reasons.join("; "),
          },
        ],
        timingsMs: { total: Date.now() - startedAtMs },
      };
    }

    const soft404 = detectSoftNotFoundInHtml(html, title, text, httpStatus);
    if (soft404.detected) {
      const errorCode = soft404.errorCode ?? "SOFT_404_NOT_FOUND";
      const reason = soft404.reason ?? "Soft 404 page detected.";
      return {
        status: "error",
        runId,
        requestedUrl: evidenceUrl(options.url),
        finalUrl,
        modeRequested: options.mode,
        errorCode,
        reason,
        discoveredLinks: links.slice(0, 20),
        attempts: [
          {
            mode: "http",
            outcome: "error",
            durationMs,
            httpStatus,
            errorCode,
            reason,
          },
        ],
        timingsMs: { total: Date.now() - startedAtMs },
      };
    }

    if (options.kind === "file") {
      return {
        status: "escalation_required",
        runId,
        requestedUrl: evidenceUrl(options.url),
        finalUrl,
        modeRequested: options.mode,
        recommendedMode: "headless",
        errorCode: inspection.errorCode ?? "HTML_INTERSTITIAL_FOR_DOCUMENT",
        reason:
          "Target URL returned an HTML landing page instead of a binary file; browser rendering or link selection may be needed.",
        discoveredLinks: links.slice(0, 30),
        attempts: [
          {
            mode: "http",
            outcome: "escalation_required",
            durationMs,
            httpStatus,
            errorCode: inspection.errorCode ?? "HTML_INTERSTITIAL_FOR_DOCUMENT",
          },
        ],
        timingsMs: { total: Date.now() - startedAtMs },
      };
    }

    if (needsBrowser) return browserRequired(links.slice(0, 20));

    if (isLikelyJsShell(html, text) || (text.trim().length < 40 && links.length === 0)) {
      return {
        status: "escalation_required",
        runId,
        requestedUrl: evidenceUrl(options.url),
        finalUrl,
        modeRequested: options.mode,
        recommendedMode: "headless",
        errorCode: "JS_RENDER_REQUIRED",
        reason: "HTML looks like an empty JavaScript application shell; escalating to headless browser.",
        attempts: [
          {
            mode: "http",
            outcome: "escalation_required",
            durationMs,
            httpStatus,
            errorCode: "JS_RENDER_REQUIRED",
          },
        ],
        timingsMs: { total: Date.now() - startedAtMs },
      };
    }

    const baseName = deriveFilenameFromResponse(
      finalUrl,
      contentDisposition,
      contentType,
      options.filename,
      ".html",
    );
    const stem = path.posix.parse(baseName).name || "page";
    const aiClean = options.aiTargeted
      ? htmlToCleanMarkdown(html, finalUrl, { title, aiTargeted: true })
      : null;
    const outputText = aiClean ? aiClean.text : text;
    let htmlPath: string | undefined;
    let textPath: string | undefined;
    let markdownPath: string | undefined;
    let linksPath: string | undefined;
    let manifestPath: string | undefined;

    if (options.savePage) {
      const committed = await commitPageWithManifest({
        outDir: options.outDir,
        targetFilename: `${stem}.html`,
        runId,
        overwrite: options.overwrite,
        bytesData,
        text: outputText,
        markdown: aiClean?.markdown,
        links,
        manifest: {
          runId,
          requestedUrl: evidenceUrl(options.url),
          finalUrl,
          modeUsed: "http",
          kind: "page",
          contentType,
          detectedFormat: "html",
          accessBasis: "public_http",
          ...(options.parentDoi ? { parentDoi: options.parentDoi } : {}),
          acquiredAt: new Date().toISOString(),
          httpStatus,
          timingsMs: { total: Date.now() - startedAtMs },
        },
      });
      htmlPath = committed.savedPath;
      manifestPath = committed.manifestPath;
      textPath = committed.textPath;
      markdownPath = committed.markdownPath;
      linksPath = committed.linksPath;
    }

    return {
      status: "ok",
      runId,
      requestedUrl: evidenceUrl(options.url),
      finalUrl,
      modeRequested: options.mode,
      modeUsed: "http",
      page: {
        title,
        ...(htmlPath ? { htmlPath } : {}),
        ...(textPath ? { textPath } : {}),
        ...(markdownPath ? { markdownPath } : {}),
        ...(linksPath ? { linksPath } : {}),
        ...(aiClean ? { aiTargeted: true, strippedBlocks: aiClean.strippedBlocks } : {}),
        textPreview: outputText.slice(0, 1200),
        textLength: outputText.length,
        links,
      },
      ...(manifestPath ? { manifestPath } : {}),
      attempts: [{ mode: "http", outcome: "ok", durationMs, httpStatus }],
      timingsMs: { total: Date.now() - startedAtMs },
    };
  }

  if (!inspection.ok) {
    return {
      status: "escalation_required",
      runId,
      requestedUrl: evidenceUrl(options.url),
      finalUrl,
      modeRequested: options.mode,
      recommendedMode: "headless",
      errorCode: inspection.errorCode ?? "INVALID_FILE_PAYLOAD",
      reason: inspection.reason ?? "Downloaded file failed byte-level validation.",
      attempts: [
        {
          mode: "http",
          outcome: "escalation_required",
          durationMs,
          httpStatus,
          errorCode: inspection.errorCode ?? "INVALID_FILE_PAYLOAD",
          ...(inspection.reason ? { reason: inspection.reason } : {}),
        },
      ],
      timingsMs: { total: Date.now() - startedAtMs },
    };
  }

  const targetFilename = deriveFilenameFromResponse(
    finalUrl,
    contentDisposition,
    contentType,
    options.filename,
    options.expectedExt ?? `.${inspection.detectedFormat}`,
  );

  const committed = await commitFileWithManifest({
    outDir: options.outDir,
    targetFilename,
    runId,
    overwrite: options.overwrite,
    bytesData,
    manifest: {
      runId,
      requestedUrl: evidenceUrl(options.url),
      finalUrl,
      modeUsed: "http",
      kind: "file",
      contentType,
      detectedFormat: inspection.detectedFormat,
      accessBasis: "public_http",
      ...(options.parentDoi ? { parentDoi: options.parentDoi } : {}),
      acquiredAt: new Date().toISOString(),
      httpStatus,
      timingsMs: { total: Date.now() - startedAtMs },
    },
  });

  return {
    status: "ok",
    runId,
    requestedUrl: evidenceUrl(options.url),
    finalUrl,
    modeRequested: options.mode,
    modeUsed: "http",
    file: {
      path: committed.savedPath,
      filename: path.basename(committed.savedPath),
      sha256: committed.sha256,
      bytes: committed.bytes,
      detectedFormat: inspection.detectedFormat,
      contentType,
    },
    manifestPath: committed.manifestPath,
    attempts: [{ mode: "http", outcome: "ok", durationMs, httpStatus }],
    timingsMs: { total: Date.now() - startedAtMs },
  };
}
