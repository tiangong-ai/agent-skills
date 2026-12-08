import { createHash } from "node:crypto";
import {
  appendFile,
  copyFile,
  lstat,
  mkdir,
  open,
  readFile,
  rename,
  rm,
  writeFile,
} from "node:fs/promises";
import path from "node:path";
import type {
  AcquireManifest,
  ChallengeSignal,
  ExtractedLink,
  FileInspectionResult,
} from "./types.ts";

const DOCUMENT_EXTENSIONS = new Set([
  ".pdf",
  ".xlsx",
  ".xls",
  ".docx",
  ".doc",
  ".pptx",
  ".ppt",
  ".csv",
  ".tsv",
  ".zip",
  ".ods",
  ".odt",
  ".json",
  ".xml",
  ".txt",
  ".md",
]);

const TEXT_EXTENSIONS = new Set([
  ".csv",
  ".tsv",
  ".txt",
  ".md",
  ".json",
  ".xml",
]);

const PARTIAL_EXTENSIONS = new Set([
  ".crdownload",
  ".part",
  ".tmp",
  ".download",
]);

/**
 * Normalize an extension to lowercase with leading dot, or null when empty.
 */
export function normalizeExtension(ext?: string | null): string | null {
  if (!ext) return null;
  const trimmed = ext.trim().toLowerCase();
  if (!trimmed) return null;
  return trimmed.startsWith(".") ? trimmed : `.${trimmed}`;
}

/**
 * Sanitize a raw filename into a safe single-segment basename.
 */
export function sanitizeFilename(rawName: string, fallbackExt?: string | null): string {
  const normalizedExt = normalizeExtension(fallbackExt);
  const base = path.basename(rawName.replace(/[/\\]/g, "_"));
  let cleaned = base
    .replace(/[\x00-\x1f\x7f<>:"/\\|?*]/g, "_")
    .replace(/^\.+/, "")
    .replace(/\s+/g, "_")
    .replace(/_+/g, "_")
    .trim();

  if (!cleaned || cleaned === "." || cleaned === "..") {
    cleaned = "acquired_resource";
  }

  const parsed = path.posix.parse(cleaned);
  let stem = parsed.name || "acquired_resource";
  let ext = parsed.ext.toLowerCase();
  if (!ext && normalizedExt) {
    ext = normalizedExt;
  }

  if (stem.length > 140) {
    stem = stem.slice(0, 140);
  }
  return `${stem}${ext}`;
}

/**
 * Guess a safe filename from Content-Disposition or URL pathname.
 */
export function deriveFilenameFromResponse(
  urlStr: string,
  contentDisposition?: string | null,
  contentType?: string | null,
  explicitFilename?: string,
  expectedExt?: string | null,
): string {
  if (explicitFilename) {
    return sanitizeFilename(explicitFilename, expectedExt);
  }

  if (contentDisposition) {
    const utf8Match = contentDisposition.match(/filename\*\s*=\s*UTF-8''([^;]+)/i);
    if (utf8Match?.[1]) {
      try {
        return sanitizeFilename(decodeURIComponent(utf8Match[1].trim()), expectedExt);
      } catch {
        return sanitizeFilename(utf8Match[1].trim(), expectedExt);
      }
    }
    const plainMatch = contentDisposition.match(/filename\s*=\s*"?([^";]+)"?/i);
    if (plainMatch?.[1]) {
      return sanitizeFilename(plainMatch[1].trim(), expectedExt);
    }
  }

  let fallbackExt = normalizeExtension(expectedExt);
  if (!fallbackExt && contentType) {
    const ct = contentType.split(";")[0]?.trim().toLowerCase() ?? "";
    const mimeToExt: Record<string, string> = {
      "application/pdf": ".pdf",
      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
      "application/vnd.ms-excel": ".xls",
      "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
      "application/msword": ".doc",
      "application/zip": ".zip",
      "text/csv": ".csv",
      "text/tab-separated-values": ".tsv",
      "application/json": ".json",
      "application/xml": ".xml",
      "text/xml": ".xml",
      "text/plain": ".txt",
      "text/markdown": ".md",
      "text/html": ".html",
    };
    fallbackExt = mimeToExt[ct] ?? null;
  }

  try {
    const parsedUrl = new URL(urlStr);
    const segment = decodeURIComponent(parsedUrl.pathname.split("/").filter(Boolean).pop() ?? "");
    if (segment) {
      return sanitizeFilename(segment, fallbackExt);
    }
    return sanitizeFilename(parsedUrl.hostname, fallbackExt ?? ".bin");
  } catch {
    return sanitizeFilename("acquired_resource", fallbackExt ?? ".bin");
  }
}

export function isPartialDownloadFilename(filename: string): boolean {
  const lower = filename.toLowerCase();
  for (const ext of PARTIAL_EXTENSIONS) {
    if (lower.endsWith(ext)) return true;
  }
  return false;
}

/**
 * Inspect file bytes with magic-byte verification and HTML interstitial detection.
 */
export function inspectFileBytes(
  buf: Uint8Array,
  expectedExt?: string | null,
  contentType?: string | null,
): FileInspectionResult {
  const bytes = buf.byteLength;
  if (bytes === 0) {
    return {
      ok: false,
      detectedFormat: "empty",
      isHtml: false,
      bytes: 0,
      errorCode: "EMPTY_FILE",
      reason: "Downloaded payload is empty (0 bytes).",
    };
  }

  const normalizedExpected = normalizeExtension(expectedExt);
  const ct = contentType?.split(";")[0]?.trim().toLowerCase() ?? "";

  const isPdfHeader =
    bytes >= 5 &&
    buf[0] === 0x25 && // %
    buf[1] === 0x50 && // P
    buf[2] === 0x44 && // D
    buf[3] === 0x46 && // F
    buf[4] === 0x2d; // -

  if (isPdfHeader) {
    const tailLen = Math.min(bytes, 2048);
    const tailText = Buffer.from(buf.subarray(bytes - tailLen)).toString("latin1");
    if (!tailText.includes("%%EOF")) {
      return {
        ok: false,
        detectedFormat: "pdf_truncated",
        isHtml: false,
        bytes,
        errorCode: "TRUNCATED_PDF",
        reason: "PDF header detected but trailing %%EOF marker is missing.",
      };
    }
    if (normalizedExpected && normalizedExpected !== ".pdf") {
      return {
        ok: false,
        detectedFormat: "pdf",
        isHtml: false,
        bytes,
        errorCode: "FORMAT_MISMATCH",
        reason: `Expected ${normalizedExpected} but payload is PDF.`,
      };
    }
    return { ok: true, detectedFormat: "pdf", isHtml: false, bytes };
  }

  const isZip =
    bytes >= 4 &&
    buf[0] === 0x50 &&
    buf[1] === 0x4b &&
    ((buf[2] === 0x03 && buf[3] === 0x04) || (buf[2] === 0x05 && buf[3] === 0x06));

  if (isZip) {
    let detectedFormat = "zip";
    if (normalizedExpected === ".xlsx" || normalizedExpected === ".docx" || normalizedExpected === ".pptx" || normalizedExpected === ".ods" || normalizedExpected === ".odt") {
      detectedFormat = normalizedExpected.slice(1);
    } else if (ct.includes("spreadsheetml")) {
      detectedFormat = "xlsx";
    } else if (ct.includes("wordprocessingml")) {
      detectedFormat = "docx";
    } else if (ct.includes("presentationml")) {
      detectedFormat = "pptx";
    }
    return { ok: true, detectedFormat, isHtml: false, bytes };
  }

  const isOle2 =
    bytes >= 8 &&
    buf[0] === 0xd0 &&
    buf[1] === 0xcf &&
    buf[2] === 0x11 &&
    buf[3] === 0xe0 &&
    buf[4] === 0xa1 &&
    buf[5] === 0xb1 &&
    buf[6] === 0x1a &&
    buf[7] === 0xe1;

  if (isOle2) {
    const detectedFormat =
      normalizedExpected === ".xls" || normalizedExpected === ".doc" || normalizedExpected === ".ppt"
        ? normalizedExpected.slice(1)
        : "ole2";
    return { ok: true, detectedFormat, isHtml: false, bytes };
  }

  const isPng =
    bytes >= 8 &&
    buf[0] === 0x89 &&
    buf[1] === 0x50 &&
    buf[2] === 0x4e &&
    buf[3] === 0x47;
  if (isPng) return { ok: true, detectedFormat: "png", isHtml: false, bytes };

  const isJpeg = bytes >= 3 && buf[0] === 0xff && buf[1] === 0xd8 && buf[2] === 0xff;
  if (isJpeg) return { ok: true, detectedFormat: "jpeg", isHtml: false, bytes };

  const isGif =
    bytes >= 4 && buf[0] === 0x47 && buf[1] === 0x49 && buf[2] === 0x46 && buf[3] === 0x38;
  if (isGif) return { ok: true, detectedFormat: "gif", isHtml: false, bytes };

  const isWebp =
    bytes >= 12 &&
    Buffer.from(buf.subarray(0, 4)).toString("ascii") === "RIFF" &&
    Buffer.from(buf.subarray(8, 12)).toString("ascii") === "WEBP";
  if (isWebp) return { ok: true, detectedFormat: "webp", isHtml: false, bytes };

  const headText = Buffer.from(buf.subarray(0, Math.min(bytes, 4096)))
    .toString("utf8")
    .trimStart()
    .toLowerCase();

  const looksHtml =
    headText.startsWith("<!doctype html") ||
    headText.startsWith("<html") ||
    headText.includes("<head>") ||
    headText.includes("<body") ||
    ct === "text/html" ||
    ct === "application/xhtml+xml";

  if (looksHtml) {
    if (normalizedExpected && normalizedExpected !== ".html" && normalizedExpected !== ".htm") {
      return {
        ok: false,
        detectedFormat: "html",
        isHtml: true,
        bytes,
        errorCode: "HTML_INTERSTITIAL_FOR_DOCUMENT",
        reason: `Expected ${normalizedExpected} document, but received HTML content (likely a landing, login, or anti-bot page).`,
      };
    }
    return { ok: true, detectedFormat: "html", isHtml: true, bytes };
  }

  if (normalizedExpected === ".pdf") {
    return {
      ok: false,
      detectedFormat: "unknown",
      isHtml: false,
      bytes,
      errorCode: "INVALID_PDF_HEADER",
      reason: "Expected .pdf file, but payload lacks %PDF- magic header.",
    };
  }

  if (
    normalizedExpected &&
    [".xlsx", ".docx", ".pptx", ".zip", ".ods", ".odt"].includes(normalizedExpected)
  ) {
    return {
      ok: false,
      detectedFormat: "unknown",
      isHtml: false,
      bytes,
      errorCode: "INVALID_ZIP_HEADER",
      reason: `Expected ${normalizedExpected} file, but payload lacks ZIP/OOXML magic header.`,
    };
  }

  if (normalizedExpected && TEXT_EXTENSIONS.has(normalizedExpected)) {
    return { ok: true, detectedFormat: normalizedExpected.slice(1), isHtml: false, bytes };
  }

  if (ct === "text/csv") return { ok: true, detectedFormat: "csv", isHtml: false, bytes };
  if (ct === "application/json") return { ok: true, detectedFormat: "json", isHtml: false, bytes };
  if (ct === "application/xml" || ct === "text/xml") {
    return { ok: true, detectedFormat: "xml", isHtml: false, bytes };
  }
  if (ct === "text/plain") return { ok: true, detectedFormat: "txt", isHtml: false, bytes };

  if (headText.startsWith("{") || headText.startsWith("[")) {
    return { ok: true, detectedFormat: "json", isHtml: false, bytes };
  }
  if (headText.startsWith("<?xml")) {
    return { ok: true, detectedFormat: "xml", isHtml: false, bytes };
  }

  return { ok: true, detectedFormat: "binary", isHtml: false, bytes };
}

/**
 * Inspect HTML/title/URL/HTTP status for login walls, CAPTCHA, Turnstile, or WAF blocks.
 */
export function detectChallengeInHtml(
  html: string,
  title: string,
  finalUrl: string,
  httpStatus?: number,
): ChallengeSignal {
  const reasons: string[] = [];
  const lowerHtml = html.slice(0, 64 * 1024).toLowerCase();
  const lowerTitle = title.toLowerCase();
  const lowerUrl = finalUrl.toLowerCase();

  if (
    lowerHtml.includes("cf-turnstile") ||
    lowerHtml.includes("challenges.cloudflare.com") ||
    lowerTitle.includes("just a moment") ||
    lowerHtml.includes("cf_chl_opt")
  ) {
    reasons.push("Cloudflare Turnstile / browser verification challenge detected");
  }

  if (
    lowerHtml.includes("g-recaptcha") ||
    lowerHtml.includes("recaptcha/api.js") ||
    lowerHtml.includes("hcaptcha.com") ||
    lowerHtml.includes("h-captcha") ||
    lowerHtml.includes("arkoselabs") ||
    lowerHtml.includes("geetest")
  ) {
    reasons.push("CAPTCHA challenge widget detected");
  }

  if (reasons.length > 0) {
    return { detected: true, kind: "captcha", reasons };
  }

  if (
    httpStatus === 401 ||
    lowerUrl.includes("/login") ||
    lowerUrl.includes("/signin") ||
    lowerUrl.includes("shibboleth") ||
    lowerUrl.includes("cas/login") ||
    lowerUrl.includes("idp/") ||
    lowerTitle.includes("sign in") ||
    lowerTitle.includes("log in") ||
    lowerTitle.includes("institutional access") ||
    lowerTitle.includes("university library")
  ) {
    reasons.push("Authentication or institutional login gate detected");
    return { detected: true, kind: "auth", reasons };
  }

  if (httpStatus === 403 || httpStatus === 429) {
    reasons.push(`HTTP ${httpStatus} access restriction returned`);
    return { detected: true, kind: "waf", reasons };
  }

  if (
    lowerTitle.includes("access denied") ||
    lowerTitle.includes("attention required") ||
    lowerTitle.includes("request rejected") ||
    lowerTitle.includes("access to this page has been denied") ||
    lowerHtml.includes("the requested url was rejected") ||
    (lowerHtml.includes("your support id is:") && lowerHtml.length < 16384) ||
    (lowerHtml.includes("consult with your administrator") && lowerHtml.includes("support id")) ||
    (lowerHtml.includes("your request has been blocked") && lowerHtml.length < 16384) ||
    lowerHtml.includes("perimeterx") ||
    lowerHtml.includes("datadome") ||
    lowerHtml.includes("incapsula")
  ) {
    reasons.push("WAF or bot-protection interstitial detected");
    return { detected: true, kind: "waf", reasons };
  }

  return { detected: false, kind: "none", reasons: [] };
}

export interface SoftNotFoundSignal {
  detected: boolean;
  errorCode?: "HTTP_NOT_FOUND" | "SOFT_404_NOT_FOUND";
  reason?: string;
}

/**
 * Detect HTTP 404/410 or soft-404 HTML pages masquerading as HTTP 200.
 */
export function detectSoftNotFoundInHtml(
  _html: string,
  title: string,
  plainText: string,
  httpStatus?: number,
): SoftNotFoundSignal {
  if (httpStatus === 404 || httpStatus === 410) {
    return {
      detected: true,
      errorCode: "HTTP_NOT_FOUND",
      reason: `HTTP ${httpStatus} Not Found returned by server.`,
    };
  }

  const trimmedTitle = title.trim();
  const shortText = plainText.trim().length < 2500;
  const isSoft404Title =
    /^(?:error\s*)?404\b/i.test(trimmedTitle) ||
    /\b404\b.*\bnot\s+found\b/i.test(trimmedTitle) ||
    /\bnot\s+found\b.*\b404\b/i.test(trimmedTitle) ||
    /^(?:page|document|file|resource)\s+not\s+found(?:\s*[|\-–—:]|$)/i.test(trimmedTitle) ||
    (/\bpage\s+not\s+found\b/i.test(trimmedTitle) && shortText);

  if (isSoft404Title) {
    return {
      detected: true,
      errorCode: "SOFT_404_NOT_FOUND",
      reason: `Soft 404 page detected via title (${trimmedTitle}).`,
    };
  }

  return { detected: false };
}

/**
 * Heuristic check for empty SPA / JS-required HTML pages.
 */
export function isLikelyJsShell(html: string, plainText: string): boolean {
  const lower = html.slice(0, 32 * 1024).toLowerCase();
  if (
    plainText.trim().length < 220 &&
    (lower.includes("enable javascript") ||
      lower.includes("requires javascript") ||
      lower.includes("javascript is required") ||
      lower.includes('<div id="root"></div>') ||
      lower.includes('<div id="app"></div>') ||
      lower.includes("__next_data__"))
  ) {
    return true;
  }
  return false;
}

/**
 * Strip tags/scripts/styles for quick HTTP-tier readable text extraction.
 */
export function extractTextAndTitleFromHtml(html: string): {
  title: string;
  text: string;
} {
  const titleMatch = html.match(/<title[^>]*>([\s\S]*?)<\/title>/i);
  const title = decodeHtmlEntities((titleMatch?.[1] ?? "").replace(/\s+/g, " ").trim());

  const stripped = html
    .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, " ")
    .replace(/<style\b[^>]*>[\s\S]*?<\/style>/gi, " ")
    .replace(/<noscript\b[^>]*>[\s\S]*?<\/noscript>/gi, " ")
    .replace(/<\/(p|div|li|tr|h[1-6]|section|article|br)\s*>/gi, "\n")
    .replace(/<[^>]+>/g, " ");

  const lines = decodeHtmlEntities(stripped)
    .split("\n")
    .map((line) => line.replace(/[ \t\r]+/g, " ").trim())
    .filter(Boolean);

  return {
    title,
    text: lines.join("\n"),
  };
}

/**
 * Extract deduplicated absolute links from HTML anchor/embed tags, prioritizing documents.
 */
export function extractLinksFromHtml(html: string, baseUrl: string): ExtractedLink[] {
  const anchorRe = /<a\b([^>]*)>([\s\S]*?)<\/a>/gi;
  const seen = new Set<string>();
  const links: ExtractedLink[] = [];
  let match: RegExpExecArray | null;

  while ((match = anchorRe.exec(html)) !== null) {
    const attrs = match[1] ?? "";
    const hrefMatch = attrs.match(/\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/i);
    const rawHref = (hrefMatch?.[1] ?? hrefMatch?.[2] ?? hrefMatch?.[3] ?? "").trim();
    if (!rawHref || rawHref.startsWith("#") || rawHref.startsWith("javascript:") || rawHref.startsWith("mailto:")) {
      continue;
    }

    let absHref: string;
    try {
      absHref = new URL(decodeHtmlEntities(rawHref), baseUrl).toString();
    } catch {
      continue;
    }
    if (seen.has(absHref)) continue;
    seen.add(absHref);

    const downloadMatch = attrs.match(/\bdownload(?:\s*=\s*(?:"([^"]*)"|'([^']*)'))?/i);
    const downloadAttr = downloadMatch ? (downloadMatch[1] ?? downloadMatch[2] ?? "") : null;
    const text = decodeHtmlEntities((match[2] ?? "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim());

    let guessedExt: string | null = null;
    try {
      const pathname = new URL(absHref).pathname;
      const ext = path.posix.extname(pathname).toLowerCase();
      if (DOCUMENT_EXTENSIONS.has(ext)) {
        guessedExt = ext;
      }
    } catch {
      guessedExt = null;
    }

    links.push({ href: absHref, text, downloadAttr, guessedExt });
  }

  links.sort((a, b) => scoreLinkPriority(b) - scoreLinkPriority(a));
  return links.slice(0, 100);
}

function scoreLinkPriority(link: ExtractedLink): number {
  let score = 0;
  if (link.guessedExt) score += 20;
  if (link.guessedExt === ".pdf" || link.guessedExt === ".xlsx") score += 10;
  if (link.downloadAttr !== null) score += 15;
  const hay = `${link.text} ${link.href}`.toLowerCase();
  if (/(download|epd|supplement|supporting|full.?text|datasheet|pdf|excel|xlsx)/.test(hay)) {
    score += 8;
  }
  return score;
}

function decodeHtmlEntities(input: string): string {
  return input
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;|&apos;/g, "'")
    .replace(/&nbsp;/g, " ");
}

/**
 * Validate output directory exists (or create it) and is not a symlink.
 */
export async function ensureSafeOutDir(outDir: string): Promise<string> {
  const resolved = path.resolve(outDir);
  try {
    const st = await lstat(resolved);
    if (st.isSymbolicLink()) {
      throw new Error(`Refusing symlinked output directory: ${resolved}`);
    }
    if (!st.isDirectory()) {
      throw new Error(`Output path exists and is not a directory: ${resolved}`);
    }
  } catch (err) {
    const code = (err as NodeJS.ErrnoException).code;
    if (code !== "ENOENT") throw err;
    await mkdir(resolved, { recursive: true });
  }
  return resolved;
}

/**
 * Check whether a file path exists via lstat (without following symlinks).
 */
async function pathExistsNoFollow(filePath: string): Promise<boolean> {
  try {
    await lstat(filePath);
    return true;
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code === "ENOENT") return false;
    throw err;
  }
}

/**
 * Resolve a collision-free final path inside outDir unless overwrite=true.
 */
async function resolveFinalTargetPath(
  outDir: string,
  filename: string,
  runId: string,
  overwrite: boolean,
): Promise<string> {
  const direct = path.join(outDir, filename);
  if (overwrite || !(await pathExistsNoFollow(direct))) {
    return direct;
  }
  const parsed = path.posix.parse(filename);
  const candidate = path.join(outDir, `${parsed.name}-${runId.slice(0, 8)}${parsed.ext}`);
  if (!(await pathExistsNoFollow(candidate))) {
    return candidate;
  }
  return path.join(outDir, `${parsed.name}-${runId}${parsed.ext}`);
}

export async function sha256OfBuffer(buf: Uint8Array): Promise<string> {
  return createHash("sha256").update(buf).digest("hex");
}

export async function sha256OfFile(filePath: string): Promise<string> {
  const hash = createHash("sha256");
  const handle = await open(filePath, "r");
  try {
    const buf = Buffer.allocUnsafe(65536);
    while (true) {
      const { bytesRead } = await handle.read(buf, 0, buf.length, null);
      if (bytesRead === 0) break;
      hash.update(buf.subarray(0, bytesRead));
    }
    return hash.digest("hex");
  } finally {
    await handle.close();
  }
}

/**
 * Atomically write text/bytes into outDir with collision-free naming.
 */
export async function writeAtomicallyInDir(
  outDir: string,
  filename: string,
  data: Uint8Array | string,
  runId: string,
  overwrite: boolean,
): Promise<string> {
  const safeDir = await ensureSafeOutDir(outDir);
  const safeName = sanitizeFilename(filename);
  const finalPath = await resolveFinalTargetPath(safeDir, safeName, runId, overwrite);
  const tmpPath = path.join(safeDir, `.tmp-${runId}-${safeName}`);
  try {
    await writeFile(tmpPath, data);
    await rename(tmpPath, finalPath);
    return finalPath;
  } catch (err) {
    await rm(tmpPath, { force: true }).catch(() => undefined);
    throw err;
  }
}

/**
 * Atomically commit a downloaded file (buffer or staging path) + provenance manifest.
 */
export async function commitFileWithManifest(input: {
  outDir: string;
  targetFilename: string;
  runId: string;
  overwrite: boolean;
  bytesData?: Uint8Array;
  sourceFilePath?: string;
  manifest: Omit<AcquireManifest, "schemaVersion" | "savedPath" | "sha256" | "bytes">;
}): Promise<{ savedPath: string; manifestPath: string; sha256: string; bytes: number }> {
  const safeDir = await ensureSafeOutDir(input.outDir);
  const safeName = sanitizeFilename(input.targetFilename);
  const finalPath = await resolveFinalTargetPath(safeDir, safeName, input.runId, input.overwrite);
  const tmpFilePath = path.join(safeDir, `.tmp-${input.runId}-${safeName}`);

  let sha256: string;
  let bytes: number;

  try {
    if (input.bytesData) {
      sha256 = await sha256OfBuffer(input.bytesData);
      bytes = input.bytesData.byteLength;
      await writeFile(tmpFilePath, input.bytesData);
    } else if (input.sourceFilePath) {
      const st = await lstat(input.sourceFilePath);
      if (st.isSymbolicLink() || !st.isFile()) {
        throw new Error(`Refusing non-regular or symlinked staging file: ${input.sourceFilePath}`);
      }
      bytes = st.size;
      sha256 = await sha256OfFile(input.sourceFilePath);
      await copyFile(input.sourceFilePath, tmpFilePath);
    } else {
      throw new Error("Either bytesData or sourceFilePath must be provided.");
    }

    await rename(tmpFilePath, finalPath);
  } catch (err) {
    await rm(tmpFilePath, { force: true }).catch(() => undefined);
    throw err;
  }

  const fullManifest: AcquireManifest = {
    schemaVersion: "web-resource-acquire.manifest.v1",
    ...input.manifest,
    savedPath: finalPath,
    sha256,
    bytes,
  };

  const manifestPath = `${finalPath}.acquire.json`;
  const tmpManifestPath = path.join(safeDir, `.tmp-${input.runId}-${path.basename(manifestPath)}`);
  try {
    await writeFile(tmpManifestPath, JSON.stringify(fullManifest, null, 2) + "\n", "utf8");
    await rename(tmpManifestPath, manifestPath);
  } catch (err) {
    await rm(tmpManifestPath, { force: true }).catch(() => undefined);
    throw err;
  }

  return { savedPath: finalPath, manifestPath, sha256, bytes };
}

/**
 * Append one JSONL telemetry line safely without secrets.
 */
export async function appendLogRecord(logFile: string, record: Record<string, unknown>): Promise<void> {
  const resolved = path.resolve(logFile);
  await mkdir(path.dirname(resolved), { recursive: true });
  await appendFile(resolved, JSON.stringify(record) + "\n", "utf8");
}

/**
 * Read bounded bytes from a file for validation.
 */
export async function readFileBytesBounded(filePath: string, maxBytes: number): Promise<Uint8Array> {
  const st = await lstat(filePath);
  if (st.isSymbolicLink() || !st.isFile()) {
    throw new Error(`Refusing non-regular or symlinked file: ${filePath}`);
  }
  if (st.size > maxBytes) {
    throw new Error(`File exceeds max allowed size (${st.size} > ${maxBytes} bytes).`);
  }
  return await readFile(filePath);
}
