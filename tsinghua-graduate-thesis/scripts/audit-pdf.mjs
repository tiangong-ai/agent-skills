#!/usr/bin/env node

import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  accessSync,
  constants,
  existsSync,
  readFileSync,
  statSync,
} from "node:fs";
import { delimiter, isAbsolute, join, resolve } from "node:path";
import process from "node:process";
import { discoverCandidates, probeRenderer } from "./pdf-renderer.mjs";

const MAX_BUFFER = 16 * 1024 * 1024;
const manifest = JSON.parse(readFileSync(new URL("../references/format-requirements.json", import.meta.url)));
const { sizePt: [A4_WIDTH_PT, A4_HEIGHT_PT], tolerancePt: PT_TOLERANCE } = manifest.parameters.pdf;
const MAX_PIXEL_PROBES = 12;
const MAX_TEXT_PAGES = 500;

const SUBSTITUTE_FONT_PATTERN = /^(?:[A-Z]{6}\+)?(?:Fandol|Noto|Liberation|DejaVu|WenQuanYi|Songti\s*SC|Heiti\s*SC|FreeSerif|FreeSans)/i;
const PREFERRED_FONT_PATTERN = /(SimSun|SimHei|FangSong|KaiTi|Times\s*New\s*Roman|Arial|NSimSun)/i;

const KNOWN_FONT_TYPES = [
  "CID TrueType",
  "CID Type 0C",
  "CID Type 0",
  "Type 1C",
  "Type 1",
  "TrueType",
  "Type 3",
  "Unknown",
  "[none]",
];

function usage() {
  return `Usage: node scripts/audit-pdf.mjs --input <thesis.pdf> [options]

Options:
  --candidate <path>  Renderer for no-text checks (repeatable)
  --output-mode <mode>  print or electronic, if known
  --summary           Compact JSON for initial, sizes-only or fonts-only (defaults to initial)
  --initial           Check metadata, page sizes and fonts without text or rendering
  --sizes-only        Check only page dimensions with pdfinfo
  --fonts-only        Inspect fonts without page text or rendering
  --pdfinfo <path>    Explicit pdfinfo executable
  --pdffonts <path>   Explicit pdffonts executable
  --pdftotext <path>  Explicit pdftotext executable
  --json              Emit one machine-readable JSON object
  --help              Show this help`;
}

function failUsage(message) {
  const error = new Error(message);
  error.isUsageError = true;
  throw error;
}

function parseArgs(argv) {
  const options = {
    input: null,
    pdfinfo: null,
    pdffonts: null,
    pdftotext: null,
    candidates: [],
    outputMode: null,
    initial: false,
    summary: false,
    fontsOnly: false,
    sizesOnly: false,
    json: false,
  };
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === "--help") return { help: true };
    if (arg === "--summary") {
      options.summary = true;
      continue;
    }
    if (arg === "--initial") {
      options.initial = true;
      continue;
    }
    if (arg === "--sizes-only") {
      options.sizesOnly = true;
      continue;
    }
    if (arg === "--fonts-only") {
      options.fontsOnly = true;
      continue;
    }
    if (arg === "--json") {
      options.json = true;
      continue;
    }
    if (
      arg === "--input" ||
      arg === "--candidate" ||
      arg === "--output-mode" ||
      arg === "--pdfinfo" ||
      arg === "--pdffonts" ||
      arg === "--pdftotext"
    ) {
      const value = argv[index + 1];
      if (!value || value.startsWith("--")) failUsage(`${arg} requires a value`);
      index += 1;
      if (arg === "--input") options.input = value;
      if (arg === "--candidate") options.candidates.push(value);
      if (arg === "--output-mode") {
        if (!["print", "electronic"].includes(value)) failUsage("Invalid --output-mode");
        options.outputMode = value;
      }
      if (arg === "--pdfinfo") options.pdfinfo = value;
      if (arg === "--pdffonts") options.pdffonts = value;
      if (arg === "--pdftotext") options.pdftotext = value;
      continue;
    }
    failUsage(`unknown option: ${arg}`);
  }
  if ([options.initial, options.sizesOnly, options.fontsOnly].filter(Boolean).length > 1) failUsage("Select only one scope");
  if (options.summary && !options.sizesOnly && !options.fontsOnly) options.initial = true;
  if (!options.input) failUsage("--input is required");
  return options;
}

function isExecutable(filePath) {
  try {
    accessSync(filePath, constants.X_OK);
    return statSync(filePath).isFile();
  } catch {
    return false;
  }
}

function findBinary(explicitPath, binaryName) {
  const candidates = [];
  if (explicitPath) {
    candidates.push(explicitPath);
  } else {
    for (const directory of (process.env.PATH ?? "").split(delimiter)) {
      if (directory) candidates.push(join(directory, binaryName));
    }
    candidates.push(
      `/opt/homebrew/bin/${binaryName}`,
      `/usr/local/bin/${binaryName}`,
      `/usr/bin/${binaryName}`,
    );
  }
  for (const candidate of candidates) {
    const abs = isAbsolute(candidate) ? candidate : resolve(candidate);
    if (isExecutable(abs)) return abs;
  }
  return null;
}

function isA4Dimensions(widthPt, heightPt) {
  const portrait =
    Math.abs(widthPt - A4_WIDTH_PT) <= PT_TOLERANCE &&
    Math.abs(heightPt - A4_HEIGHT_PT) <= PT_TOLERANCE;
  const landscape =
    Math.abs(widthPt - A4_HEIGHT_PT) <= PT_TOLERANCE &&
    Math.abs(heightPt - A4_WIDTH_PT) <= PT_TOLERANCE;
  return portrait || landscape;
}

function parsePageSizeValue(rawValue) {
  const match = rawValue.match(/^([\d.]+)\s*x\s*([\d.]+)\s*pts(?:\s*\(([^)]+)\))?/i);
  if (!match) return null;
  const widthPt = Number(match[1]);
  const heightPt = Number(match[2]);
  return {
    widthPt,
    heightPt,
    label: match[3] ?? null,
    isA4: isA4Dimensions(widthPt, heightPt),
    raw: rawValue,
  };
}

function parsePdfInfo(stdout) {
  const metadata = {
    title: null,
    author: null,
    subject: null,
    keywords: null,
    creator: null,
    producer: null,
  };
  let pages = null;
  let encrypted = null;
  let pdfVersion = null;
  let defaultPageSize = null;
  const perPageSizes = [];

  for (const line of stdout.split(/\r?\n/)) {
    const pageMatch = line.match(/^Page\s+(\d+)\s+size:\s*(.+)$/);
    if (pageMatch) {
      const parsed = parsePageSizeValue(pageMatch[2].trim());
      if (parsed) {
        perPageSizes.push({ page: Number(pageMatch[1]), ...parsed });
      }
      continue;
    }

    const kv = line.match(/^([^:]+):\s*(.*)$/);
    if (!kv) continue;
    const key = kv[1].trim();
    const val = kv[2].trim();
    if (key === "Pages") pages = Number.isSafeInteger(Number(val)) && Number(val) > 0 ? Number(val) : null;
    else if (key === "Encrypted") encrypted = !val.toLowerCase().startsWith("no");
    else if (key === "PDF version") pdfVersion = val;
    else if (key === "Page size") defaultPageSize = parsePageSizeValue(val);
    else if (key === "Title") metadata.title = val || null;
    else if (key === "Author") metadata.author = val || null;
    else if (key === "Subject") metadata.subject = val || null;
    else if (key === "Keywords") metadata.keywords = val || null;
    else if (key === "Creator") metadata.creator = val || null;
    else if (key === "Producer") metadata.producer = val || null;
  }

  const pageSize = defaultPageSize ?? (perPageSizes[0] ? {
    widthPt: perPageSizes[0].widthPt,
    heightPt: perPageSizes[0].heightPt,
    label: perPageSizes[0].label,
    isA4: perPageSizes[0].isA4,
    raw: perPageSizes[0].raw,
  } : null);

  return {
    pages,
    encrypted,
    pdfVersion,
    pageSize,
    perPageSizes,
    bookmarksChecked: false,
    metadata,
  };
}

function splitNameAndType(nameAndType) {
  const trimmed = nameAndType.trimEnd();
  for (const knownType of KNOWN_FONT_TYPES) {
    if (trimmed.toLowerCase().endsWith(knownType.toLowerCase())) {
      const idx = trimmed.length - knownType.length;
      if (idx === 0 || /\s/.test(trimmed[idx - 1])) {
        return {
          name: trimmed.slice(0, idx).trim(),
          type: trimmed.slice(idx).trim(),
        };
      }
    }
  }
  const lastSpace = trimmed.search(/\s+\S+$/);
  if (lastSpace > 0) {
    return {
      name: trimmed.slice(0, lastSpace).trim(),
      type: trimmed.slice(lastSpace).trim(),
    };
  }
  return { name: trimmed, type: "unknown" };
}

function parsePdfFonts(stdout) {
  const lines = stdout.split(/\r?\n/);
  const separatorIdx = lines.findIndex((line) => /^-{3,}/.test(line.trim()));
  if (separatorIdx === -1) return { fonts: [], parseComplete: false };

  const fonts = [];
  let parseComplete = true;
  for (const line of lines.slice(separatorIdx + 1)) {
    if (!line.trim()) continue;
    const match = line.match(/^(.*?)\s+(\S+)\s+(yes|no)\s+(yes|no)\s+(yes|no)\s+(\d+\s+\d+)\s*$/);
    if (!match) {
      parseComplete = false;
      continue;
    }
    const { name, type } = splitNameAndType(match[1]);
    fonts.push({
      name,
      type,
      encoding: match[2],
      embedded: match[3] === "yes",
      subset: match[4] === "yes",
      toUnicode: match[5] === "yes",
      objectId: match[6].replace(/\s+/g, " "),
    });
  }
  return { fonts, parseComplete };
}

function checkPageSizes(binary, input, base) {
  const { perPageSizes, ...info } = base;
  const sizes = new Map();
  for (let first = 1; first <= base.pages; first += 500) {
    const last = Math.min(first + 499, base.pages);
    const res = spawnSync(binary, ["-f", String(first), "-l", String(last), input], {
      encoding: "utf8", maxBuffer: MAX_BUFFER, timeout: 30000,
    });
    if (res.error || res.status !== 0) continue;
    for (const row of parsePdfInfo(res.stdout).perPageSizes) {
      if (row.page >= first && row.page <= last) sizes.set(row.page, row);
    }
  }
  const rows = [...sizes.values()];
  return {
    ...info,
    perPageChecked: sizes.size,
    sizesComplete: sizes.size > 0 && sizes.size === base.pages,
    nonA4Pages: rows.filter(row => !row.isA4),
    landscapePages: rows.filter(row => row.widthPt > row.heightPt).map(row => row.page),
  };
}

// A page without text could be a scan. Only count zero-ink pages when the
// same renderer also saw visible content in this exact document.
function checkNoTextPages(input, pages, textPage, candidates) {
  const uncertain = { blankPages: [], visibleNonTextPages: [], unverifiedPages: pages, probePage: null };
  if (!pages.length) return { ...uncertain, probePage: textPage };
  for (const renderer of discoverCandidates(candidates)) {
    let probePage = null;
    if (textPage) {
      if (probeRenderer(renderer, input, textPage).status !== "ok") continue;
      probePage = textPage;
    }
    const visibleNonTextPages = [];
    const blankPages = [];
    for (const page of pages.slice(0, MAX_PIXEL_PROBES)) {
      const result = probeRenderer(renderer, input, page);
      if (result.status === "ok") {
        visibleNonTextPages.push(page);
        probePage ??= page;
      } else if (result.status === "renderer_probe_inconclusive" && result.probe.nonWhitePixels === 0) {
        blankPages.push(page);
      }
    }
    if (probePage) {
      const classified = new Set([...visibleNonTextPages, ...blankPages]);
      return { renderer, probePage, blankPages, visibleNonTextPages,
        unverifiedPages: pages.filter(page => !classified.has(page)) };
    }
  }
  return uncertain;
}

function unavailableMap(total, reason) {
  return {
    checked: false, reason, textLayerReliable: false, probePage: null, blankPages: [],
    unverifiedPages: [], visibleNonTextPages: [], detectedRoles: {},
    recommendedSamplePages: total > 1 ? [1, total] : total === 1 ? [1] : [],
    additionalSamplePages: [], riskReasons: {},
  };
}

function analyzePageMap(pdftotextBin, input, info, fonts, candidates) {
  const totalPages = info.pages;
  if (!pdftotextBin) return unavailableMap(totalPages, "pdftotext_unavailable");
  if (!totalPages) return unavailableMap(totalPages, "page_count_unknown");
  if (totalPages > MAX_TEXT_PAGES) return unavailableMap(totalPages, "text_page_budget");

  const textRes = spawnSync(pdftotextBin, [input, "-"], {
    encoding: "utf8",
    maxBuffer: MAX_BUFFER,
  });
  if (textRes.error || textRes.status !== 0 || typeof textRes.stdout !== "string") {
    return unavailableMap(totalPages, "text_extraction_failed");
  }

  const rawPages = textRes.stdout.split("\f");
  if (rawPages.length > totalPages && rawPages[rawPages.length - 1] === "") {
    rawPages.pop();
  }
  if (rawPages.length !== totalPages) return unavailableMap(totalPages, "text_page_count_mismatch");
  const pageEntries = [];
  for (let idx = 0; idx < totalPages; idx += 1) {
    const raw = rawPages[idx] ?? "";
    const trimmed = raw.trim();
    const lines = raw
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    pageEntries.push({
      page: idx + 1,
      trimmed,
      lines,
      head5: lines.slice(0, 5),
      head8: lines.slice(0, 8),
    });
  }

  const nonBlankEntries = pageEntries.filter((entry) => entry.trimmed.length > 0);
  const allMissingToUnicode =
    fonts.length > 0 && fonts.every((f) => !f.toUnicode);
  if (allMissingToUnicode && nonBlankEntries.length) {
    return { ...unavailableMap(totalPages, "unreliable_text_mapping"), checked: true };
  }
  const noTextPages = pageEntries.filter(entry => !entry.trimmed).map(entry => entry.page);
  const pixels = checkNoTextPages(input, noTextPages, nonBlankEntries[0]?.page ?? null, candidates);
  const blankSet = new Set(pixels.blankPages);

  const isTocOrListPage = (entry) =>
    entry.head5.some((line) =>
      /^(?:目\s*录|Contents|插图清单|附表清单|List\s+of\s+(?:Figures|Tables))$/i.test(line),
    );

  const detectedRoles = {};
  const chineseCoverEntry =
    nonBlankEntries.find((entry) =>
      /(?:清华大学|学位论文|培养单位)/.test(entry.trimmed),
    );
  if (chineseCoverEntry) {
    detectedRoles["chinese-cover"] = chineseCoverEntry.page;
  }

  const englishCoverEntry = nonBlankEntries.find(
    (entry) =>
      entry.page !== detectedRoles["chinese-cover"] &&
      /(?:Thesis\s+submitted\s+to|Tsinghua\s+University|Dissertation)/i.test(entry.trimmed),
  );
  if (englishCoverEntry) {
    detectedRoles["english-cover"] = englishCoverEntry.page;
  }

  const authorizationEntry = nonBlankEntries.find((entry) =>
    /(?:关于学位论文使用授权的说明|学位论文使用授权)/.test(entry.trimmed),
  );
  if (authorizationEntry) {
    detectedRoles.authorization = authorizationEntry.page;
  }

  const tocEntry = nonBlankEntries.find((entry) =>
    entry.head5.some((line) => /^(?:目\s*录|Contents)$/i.test(line)),
  );
  if (tocEntry) {
    detectedRoles["table-of-contents"] = tocEntry.page;
  }

  const tocPage = detectedRoles["table-of-contents"] ?? 0;
  const coverPages = new Set(
    [detectedRoles["chinese-cover"], detectedRoles["english-cover"]].filter(Boolean),
  );

  const abstractEntry = nonBlankEntries.find(
    (entry) =>
      !coverPages.has(entry.page) &&
      entry.page !== tocPage &&
      entry.head8.some(
        (line) => /^摘\s*要$/.test(line) && !/\.{4,}/.test(line),
      ),
  );
  if (abstractEntry) {
    detectedRoles["chinese-abstract"] = abstractEntry.page;
  }

  const bodyOpeningMinPage = tocPage > 0 ? tocPage + 1 : 2;
  const bodyOpeningEntry =
    nonBlankEntries.find(
      (entry) =>
        entry.page >= bodyOpeningMinPage &&
        !isTocOrListPage(entry) &&
        entry.head8.some(
          (line) =>
            (/^(?:第\s*[1一]\s*章|Chapter\s+1\b)/i.test(line)) &&
            !/\.{4,}/.test(line),
        ),
    ) ??
    nonBlankEntries.find(
      (entry) =>
        entry.page >= 1 &&
        !coverPages.has(entry.page) &&
        !isTocOrListPage(entry) &&
        entry.head8.some(
          (line) =>
            (/^(?:第\s*[1一]\s*章|Chapter\s+1\b)/i.test(line)) &&
            !/\.{4,}/.test(line),
        ),
    );
  if (bodyOpeningEntry) {
    detectedRoles["body-opening"] = bodyOpeningEntry.page;
  }

  const bodyStartPage = detectedRoles["body-opening"] ?? bodyOpeningMinPage;
  const figureTablePattern =
    /(?:图\s*\d+[.\-]\d+|表\s*\d+[.\-]\d+|续表|Figure\s+\d|Table\s+\d|\(\d+[.\-]\d+\))/i;
  const figureTableEntry =
    nonBlankEntries.find(
      (entry) =>
        entry.page > bodyStartPage &&
        !isTocOrListPage(entry) &&
        figureTablePattern.test(entry.trimmed),
    ) ??
    nonBlankEntries.find(
      (entry) =>
        entry.page >= bodyStartPage &&
        !isTocOrListPage(entry) &&
        figureTablePattern.test(entry.trimmed),
    );
  if (figureTableEntry) {
    detectedRoles["figure-table-equation"] = figureTableEntry.page;
  }

  const refMinPage = detectedRoles["body-opening"] ?? tocPage;
  const referencesEntry = nonBlankEntries.find(
    (entry) =>
      entry.page > refMinPage &&
      !isTocOrListPage(entry) &&
      entry.head5.some(
        (line) =>
          (/^(?:参\s*考\s*文\s*献|References)$/i.test(line)) &&
          !/\.{4,}/.test(line),
      ),
  );
  if (referencesEntry) {
    detectedRoles.references = referencesEntry.page;
  }

  const statementEntry = nonBlankEntries.find(
    (entry) =>
      entry.page !== tocPage &&
      !isTocOrListPage(entry) &&
      entry.head8.some((line) =>
        /^(?:声\s*明|独创性声明)$|本人郑重声明/.test(line),
      ),
  );
  if (statementEntry) {
    detectedRoles.statement = statementEntry.page;
  }

  const lastVisible = Math.max(nonBlankEntries.at(-1)?.page ?? 0, pixels.visibleNonTextPages.at(-1) ?? 0);
  if (lastVisible) detectedRoles["final-material"] = lastVisible;

  const orderedRoleKeys = manifest.visualReview.pageRoles.map(role => role.id);
  const sampleSet = new Set();
  for (const key of orderedRoleKeys) {
    const page = detectedRoles[key];
    if (page && sampleSet.size < 10 && !blankSet.has(page)) {
      sampleSet.add(page);
    }
  }
  if (sampleSet.size < 10 && pixels.probePage) sampleSet.add(pixels.probePage);
  const recommendedSamplePages = [...sampleSet].sort((a, b) => a - b);
  const risks = new Map();
  function flag(page, reason) {
    if (!page || sampleSet.has(page) || blankSet.has(page)) return;
    if (!risks.has(page)) risks.set(page, []);
    risks.get(page).push(reason);
  }
  for (const item of info.nonA4Pages) flag(item.page, "non_a4");
  for (const page of info.landscapePages) flag(page, "landscape");
  for (const page of pixels.visibleNonTextPages) flag(page, "visible_without_text");
  for (const entry of nonBlankEntries) {
    if (entry.page > bodyStartPage && entry.page < (detectedRoles.references ?? totalPages + 1)
        && entry.lines.length <= 3) flag(entry.page, "sparse_body");
  }
  for (const page of pixels.unverifiedPages) flag(page, "no_text_unverified");
  return {
    checked: true,
    textLayerReliable: nonBlankEntries.length > 0,
    ...pixels,
    detectedRoles,
    recommendedSamplePages,
    additionalSamplePages: [...risks.keys()].slice(0, 4),
    riskReasons: Object.fromEntries(risks),
  };
}

function dimensionFindings(info) {
  const findings = [];

  if (info && !info.sizesComplete) {
    findings.push({
      ruleId: "pdf.a4-consistency", severity: "required", result: "unknown",
      message: `Only ${info.perPageChecked}/${info.pages ?? "?"} page sizes checked.`,
    });
  }
  if (info?.nonA4Pages.length > 0) {
    findings.push({
      ruleId: "pdf.a4-consistency",
      severity: "required",
      pages: info.nonA4Pages.map(item => item.page),
      message: `Found ${info.nonA4Pages.length} non-A4 page(s): ${info.nonA4Pages
        .slice(0, 10)
        .map((p) => `p.${p.page} (${p.widthPt}x${p.heightPt}pt)`)
        .join(", ")}.`,
    });
  } else if (info?.pageSize && !info.pageSize.isA4) {
    findings.push({
      ruleId: "pdf.a4-consistency",
      severity: "required",
      message: `Page size ${info.pageSize.widthPt}x${info.pageSize.heightPt}pt is not A4.`,
    });
  }

  return findings;
}

function buildFindings(info, fonts, pageMap, outputMode) {
  const findings = dimensionFindings(info);
  if (info?.encrypted) {
    findings.push({
      ruleId: "pdf-audit.machine-preflight",
      severity: "required",
      message: "PDF is encrypted; submission requires unencrypted PDF.",
    });
  }

  const unembedded = fonts.filter((f) => !f.embedded);
  if (unembedded.length > 0) {
    findings.push({
      ruleId: "pdf.fonts",
      severity: "required",
      message: `${unembedded.length} font(s) are not embedded: ${unembedded.map((f) => f.name).join(", ")}.`,
    });
  }

  const substitute = fonts.filter((f) => SUBSTITUTE_FONT_PATTERN.test(f.name));
  if (substitute.length > 0) {
    findings.push({
      ruleId: "pdf.fonts",
      severity: "recommended",
      message: `Detected non-Windows substitute font(s): ${substitute.map((f) => f.name).join(", ")}; final submission prefers Zhongyi/Times/Arial.`,
    });
  }

  const noToUnicode = fonts.filter((f) => !f.toUnicode);
  if (noToUnicode.length > 0) {
    findings.push({
      ruleId: "pdf.fonts",
      severity: "recommended",
      message: `${noToUnicode.length} font(s) lack ToUnicode CMap (text extraction may fail; rely on healthy render-pdf.mjs visual check).`,
    });
  }

  if (info && (!info.metadata.title || !info.metadata.author)) {
    findings.push({
      ruleId: "pdf.bookmarks-metadata", severity: "recommended", result: "unknown",
      message: "Missing Title or Author metadata. Verify metadata and bookmarks manually.",
    });
  }
  if (pageMap?.blankPages.length) {
    findings.push({
      ruleId: outputMode === "electronic" ? "page.electronic-blanks" : "pdf.no-source-defects",
      severity: "recommended", result: "unknown", pages: pageMap.blankPages,
      message: `Blank pages: ${pageMap.blankPages.join(", ")}. Verify print layout and department exceptions before removing any.`,
    });
  }
  if (pageMap && (pageMap.reason || pageMap.unverifiedPages.length)) {
    findings.push({
      ruleId: "visual.high-risk-pages", severity: "recommended", result: "unknown",
      message: pageMap.reason ?? `Unverified no-text pages: ${pageMap.unverifiedPages.join(", ")}.`,
    });
  }
  const recommendedCeiling = !info || !info.sizesComplete || info.encrypted !== false ||
    info.nonA4Pages.length || unembedded.length ? "unverified" : "conditional";

  return { findings, recommendedCeiling };
}

// Keep the full audit JSON stable for review-report and its other consumers.
function initialSummary({ scope, inputSha256, pdfInfo, fonts }) {
  const checked = [];
  const findings = [];
  const limits = [];
  if (pdfInfo) {
    const { pages, perPageChecked, sizesComplete, nonA4Pages, encrypted } = pdfInfo;
    checked.push(`纸张尺寸 ${perPageChecked}/${pages ?? "未知"} 页`);
    if (!sizesComplete) limits.push("未取得全部页面尺寸");
    for (const page of nonA4Pages) {
      findings.push({
        item: "纸张尺寸", location: `PDF 第 ${page.page} 页`,
        actual: `${page.widthPt} × ${page.heightPt} pt (${page.label ?? "非 A4"})`,
        expected: "A4", action: "在源稿中核对此页纸张，导出后复查。",
      });
    }
    if (scope === "initial") {
      if (encrypted === true) findings.push({
        item: "加密状态", location: "整份 PDF", actual: "已加密",
        expected: "提交稿不加密", action: "若为提交稿，请从源文件导出未加密版本。",
      });
      if (encrypted == null) limits.push("未能确认加密状态");
      else checked.push("加密状态");
    }
  }
  if (fonts) {
    checked.push(`字体表 ${fonts.total} 项`);
    if (!fonts.parseComplete || !fonts.total) limits.push("字体表不完整或为空，不能判断全部字体");
    if (fonts.unembedded.length) findings.push({
      item: "字体嵌入", location: "整份 PDF",
      actual: `${fonts.unembedded.length} 种未嵌入`, expected: "嵌入字体",
      action: "在源稿中选用允许嵌入的字体，重新导出。",
    });
    if (fonts.noToUnicode.length) limits.push("部分字体缺少文字映射，可能影响复制或检索，不能据此判断缺字");
  }
  return {
    schemaVersion: 1, status: "ok", scope, format: "pdf", inputSha256, checked,
    findings: findings.slice(0, 10), omitted: Math.max(0, findings.length - 10), limits,
  };
}

function printResult(payload, options) {
  if (options.summary) console.log(JSON.stringify(initialSummary(payload)));
  else console.log(options.json ? JSON.stringify(payload, null, 2) : formatHuman(payload));
}

function formatHuman(payload) {
  if (payload.status !== "ok") {
    return `PDF audit tool environment error: ${payload.diagnostics.join("; ")}`;
  }
  if (payload.scope === "initial") {
    const { perPageChecked, pages, encrypted } = payload.pdfInfo;
    return [
      `Initial check only: page sizes checked: ${perPageChecked}/${pages}, encrypted: ${encrypted}`,
      `Fonts: ${payload.fonts.total}, unembedded: ${payload.fonts.unembedded.length}`,
      ...payload.findings.map(f => f.message),
    ].join("\n");
  }
  if (payload.scope === "sizes") {
    const { perPageChecked, pages } = payload.pdfInfo;
    return [`Page sizes checked: ${perPageChecked}/${pages}`, ...payload.findings.map(f => f.message)].join("\n");
  }
  if (payload.scope === "fonts") {
    return [`Fonts: ${payload.fonts.total}`, ...payload.findings.map(f => f.message)].join("\n");
  }
  const lines = [
    `PDF Audit: ${payload.input}`,
    `SHA-256: ${payload.inputSha256} (${payload.bytes} bytes)`,
    `Pages: ${payload.pdfInfo.pages ?? "unknown"} | PDF v${payload.pdfInfo.pdfVersion ?? "?"} | Encrypted: ${payload.pdfInfo.encrypted}`,
    `Page sizes checked: ${payload.pdfInfo.perPageChecked}/${payload.pdfInfo.pages}`,
    `Page Size: ${payload.pdfInfo.pageSize?.raw ?? "unknown"} (A4=${payload.pdfInfo.pageSize?.isA4 ?? "unknown"})`,
    `Bookmarks Checked: ${payload.pdfInfo.bookmarksChecked} (metadata checked only; verify outline tree separately)`,
    `Fonts: ${payload.fonts.total} total, ${payload.fonts.unembedded.length} unembedded, ${payload.fonts.noToUnicode.length} without ToUnicode`,
    `Confirmed blank pages: ${payload.pageMap.blankPages.join(", ") || "none confirmed"}`,
    `Unverified pages: ${payload.pageMap.reason ?? (payload.pageMap.unverifiedPages.join(", ") || "none")}`,
    `Recommended Sample Pages: ${payload.pageMap?.recommendedSamplePages?.length ? payload.pageMap.recommendedSamplePages.join(", ") : "none"}`,
    `Additional pages: ${payload.pageMap.additionalSamplePages.join(", ") || "none"}`,
    `Recommended ceiling (read-only audit without source rebuild): ${payload.recommendedCeiling}`,
    `Findings (${payload.findings.length}):`,
  ];
  for (const item of payload.findings) {
    lines.push(`  - [${item.severity}] ${item.ruleId}: ${item.message}`);
  }
  return lines.join("\n");
}

function main() {
  let options;
  try {
    options = parseArgs(process.argv.slice(2));
  } catch (error) {
    console.error(error.message);
    console.error(usage());
    return 2;
  }
  if (options.help) {
    console.log(usage());
    return 0;
  }

  const input = resolve(options.input);
  if (!existsSync(input) || !statSync(input).isFile()) {
    console.error(`input PDF does not exist or is not a regular file: ${input}`);
    return 2;
  }

  const pdfinfoBin = options.fontsOnly ? null : findBinary(options.pdfinfo, "pdfinfo");
  const pdffontsBin = options.sizesOnly ? null : findBinary(options.pdffonts, "pdffonts");
  const scope = options.initial ? "initial" : options.sizesOnly ? "sizes" : options.fontsOnly ? "fonts" : "pdf";
  const pdftotextBin = scope === "pdf" ? findBinary(options.pdftotext, "pdftotext") : null;
  if ((!options.fontsOnly && !pdfinfoBin) || (!options.sizesOnly && !pdffontsBin)) {
    const diagnostics = [];
    if (!options.fontsOnly && !pdfinfoBin) diagnostics.push("pdfinfo executable not found");
    if (!options.sizesOnly && !pdffontsBin) diagnostics.push("pdffonts executable not found");
    const payload = {
      schemaVersion: 1,
      status: "tool_environment_error",
      input,
      diagnostics,
    };
    if (options.json) console.log(JSON.stringify(payload, null, 2));
    else console.error(formatHuman(payload));
    return 3;
  }

  const inputSha256 = createHash("sha256").update(readFileSync(input)).digest("hex");
  const bytes = statSync(input).size;

  let info = null;
  if (!options.fontsOnly) {
    const baseInfoRes = spawnSync(pdfinfoBin, [input], {
      encoding: "utf8",
      maxBuffer: MAX_BUFFER,
    });
    if (baseInfoRes.error || baseInfoRes.status !== 0) {
      const payload = {
        schemaVersion: 1,
        status: "tool_environment_error",
        input,
        diagnostics: [
          baseInfoRes.error?.message || baseInfoRes.stderr.trim() || `pdfinfo exited ${baseInfoRes.status}`,
        ],
      };
      if (options.json) console.log(JSON.stringify(payload, null, 2));
      else console.error(formatHuman(payload));
      return 3;
    }

    info = checkPageSizes(pdfinfoBin, input, parsePdfInfo(baseInfoRes.stdout));
  }

  if (options.sizesOnly) {
    const { pages, perPageChecked, sizesComplete, nonA4Pages, landscapePages, pageSize } = info;
    const payload = {
      schemaVersion: 1, status: "ok", scope: "sizes", input, inputSha256, bytes,
      pdfInfo: { pages, perPageChecked, sizesComplete, nonA4Pages, landscapePages, pageSize },
      tools: { pdfinfo: pdfinfoBin }, fonts: null, pageMap: null,
      findings: dimensionFindings(info),
    };
    printResult(payload, options);
    return 0;
  }
  const fontsRes = spawnSync(pdffontsBin, [input], {
    encoding: "utf8",
    maxBuffer: MAX_BUFFER,
  });
  if (fontsRes.error || fontsRes.status !== 0) {
    const payload = {
      schemaVersion: 1,
      status: "tool_environment_error",
      input,
      diagnostics: [
        fontsRes.error?.message || fontsRes.stderr.trim() || `pdffonts exited ${fontsRes.status}`,
      ],
    };
    if (options.json) console.log(JSON.stringify(payload, null, 2));
    else console.error(formatHuman(payload));
    return 3;
  }

  const { fonts, parseComplete } = parsePdfFonts(fontsRes.stdout);
  const pageMap = scope === "pdf" ? analyzePageMap(pdftotextBin, input, info, fonts, options.candidates) : null;
  const { findings, recommendedCeiling } = buildFindings(info, fonts, pageMap, options.outputMode);

  if (!parseComplete) {
    findings.push({ ruleId: "pdf.fonts", severity: "required", result: "unknown",
      message: "Incomplete font table. Verify the font listing before concluding." });
  }
  const payload = {
    schemaVersion: 1,
    status: "ok",
    input,
    inputSha256,
    scope,
    outputMode: options.outputMode,
    bytes,
    tools: {
      pdfinfo: pdfinfoBin,
      pdffonts: pdffontsBin,
      pdftotext: pdftotextBin,
    },
    pdfInfo: info,
    pageMap,
    fonts: {
      parseComplete,
      total: fonts.length,
      items: fonts,
      unembedded: fonts.filter((f) => !f.embedded).map((f) => f.name),
      noToUnicode: fonts.filter((f) => !f.toUnicode).map((f) => f.name),
      cidType0C: fonts.filter((f) => f.type === "CID Type 0C").map((f) => f.name),
      substituteFonts: fonts.filter((f) => SUBSTITUTE_FONT_PATTERN.test(f.name)).map((f) => f.name),
      preferredFonts: fonts.filter((f) => PREFERRED_FONT_PATTERN.test(f.name)).map((f) => f.name),
    },
    recommendedCeiling: scope === "pdf" && parseComplete ? recommendedCeiling : "unverified",
    findings,
  };

  printResult(payload, options);
  return 0;
}

process.exitCode = main();
