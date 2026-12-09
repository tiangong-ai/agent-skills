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

const MAX_BUFFER = 16 * 1024 * 1024;
const A4_WIDTH_PT = 595.28;
const A4_HEIGHT_PT = 841.89;
const PT_TOLERANCE = 3.0;

const SUBSTITUTE_FONT_PATTERN = /\b(Fandol|Noto\s*(?:Serif|Sans)|Liberation|DejaVu|WenQuanYi|Songti\s*SC|Heiti\s*SC|FreeSerif|FreeSans)\b/i;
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
    json: false,
  };
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === "--help") return { help: true };
    if (arg === "--json") {
      options.json = true;
      continue;
    }
    if (
      arg === "--input" ||
      arg === "--pdfinfo" ||
      arg === "--pdffonts" ||
      arg === "--pdftotext"
    ) {
      const value = argv[index + 1];
      if (!value || value.startsWith("--")) failUsage(`${arg} requires a value`);
      index += 1;
      if (arg === "--input") options.input = value;
      if (arg === "--pdfinfo") options.pdfinfo = value;
      if (arg === "--pdffonts") options.pdffonts = value;
      if (arg === "--pdftotext") options.pdftotext = value;
      continue;
    }
    failUsage(`unknown option: ${arg}`);
  }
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
  let encrypted = false;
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
    if (key === "Pages") pages = Number(val);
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

  const nonA4Pages = perPageSizes.filter((item) => !item.isA4);
  return {
    pages,
    encrypted,
    pdfVersion,
    pageSize,
    perPageChecked: perPageSizes.length,
    nonA4Pages,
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
  if (separatorIdx === -1) return [];

  const fonts = [];
  for (const line of lines.slice(separatorIdx + 1)) {
    if (!line.trim()) continue;
    const match = line.match(/^(.*?)\s+(\S+)\s+(yes|no)\s+(yes|no)\s+(yes|no)\s+(\d+\s+\d+)\s*$/);
    if (!match) continue;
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
  return fonts;
}

function analyzePageMap(pdftotextBin, input, totalPages, fonts) {
  const emptyResult = {
    checked: false,
    textLayerReliable: false,
    blankPages: [],
    detectedRoles: {},
    recommendedSamplePages: [],
  };
  if (!pdftotextBin || !totalPages || totalPages > 500) {
    return emptyResult;
  }

  const textRes = spawnSync(pdftotextBin, [input, "-"], {
    encoding: "utf8",
    maxBuffer: MAX_BUFFER,
  });
  if (textRes.error || textRes.status !== 0 || typeof textRes.stdout !== "string") {
    return emptyResult;
  }

  const rawPages = textRes.stdout.split("\f");
  if (rawPages.length > totalPages && rawPages[rawPages.length - 1] === "") {
    rawPages.pop();
  }
  const pageCount = Math.min(rawPages.length, totalPages);
  const pageEntries = [];
  for (let idx = 0; idx < pageCount; idx += 1) {
    const raw = rawPages[idx] ?? "";
    const trimmed = raw.trim();
    const lines = raw
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    pageEntries.push({
      page: idx + 1,
      raw,
      trimmed,
      lines,
      head5: lines.slice(0, 5),
      head8: lines.slice(0, 8),
    });
  }

  const nonBlankEntries = pageEntries.filter((entry) => entry.trimmed.length > 0);
  const allMissingToUnicode =
    fonts.length > 0 && fonts.every((f) => !f.toUnicode);
  if (
    allMissingToUnicode ||
    (nonBlankEntries.length === 0 && fonts.some((f) => !f.toUnicode))
  ) {
    const fallbackPages = totalPages === 1 ? [1] : [1, totalPages];
    return {
      checked: true,
      textLayerReliable: false,
      blankPages: [],
      detectedRoles: {},
      recommendedSamplePages: fallbackPages,
    };
  }

  const blankPages = pageEntries
    .filter((entry) => entry.trimmed.length === 0)
    .map((entry) => entry.page);
  const blankSet = new Set(blankPages);

  const isTocOrListPage = (entry) =>
    entry.head5.some((line) =>
      /^(?:目\s*录|Contents|插图清单|附表清单|List\s+of\s+(?:Figures|Tables))$/i.test(line),
    );

  const detectedRoles = {};
  const chineseCoverEntry =
    nonBlankEntries.find((entry) =>
      /(?:清华大学|学位论文|培养单位)/.test(entry.trimmed),
    ) ?? nonBlankEntries[0];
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

  const lastNonBlank = nonBlankEntries[nonBlankEntries.length - 1];
  if (lastNonBlank) {
    detectedRoles["final-material"] = lastNonBlank.page;
  }

  const orderedRoleKeys = [
    "chinese-cover",
    "english-cover",
    "authorization",
    "chinese-abstract",
    "table-of-contents",
    "body-opening",
    "figure-table-equation",
    "references",
    "statement",
    "final-material",
  ];
  const sampleSet = new Set();
  for (const key of orderedRoleKeys) {
    const page = detectedRoles[key];
    if (page && !blankSet.has(page)) {
      sampleSet.add(page);
    }
  }
  if (sampleSet.size === 0 && nonBlankEntries[0]) {
    sampleSet.add(nonBlankEntries[0].page);
  }
  const recommendedSamplePages = Array.from(sampleSet)
    .sort((a, b) => a - b)
    .slice(0, 10);

  return {
    checked: true,
    textLayerReliable: true,
    blankPages,
    detectedRoles,
    recommendedSamplePages,
  };
}

function buildFindings(info, fonts, pageMap) {
  const findings = [];

  if (info.encrypted) {
    findings.push({
      ruleId: "pdf-audit.machine-preflight",
      severity: "required",
      message: "PDF is encrypted; submission requires unencrypted PDF.",
    });
  }

  if (info.nonA4Pages.length > 0) {
    findings.push({
      ruleId: "pdf.a4-consistency",
      severity: "required",
      message: `Found ${info.nonA4Pages.length} non-A4 page(s): ${info.nonA4Pages
        .slice(0, 10)
        .map((p) => `p.${p.page} (${p.widthPt}x${p.heightPt}pt)`)
        .join(", ")}.`,
    });
  } else if (info.pageSize && !info.pageSize.isA4) {
    findings.push({
      ruleId: "pdf.a4-consistency",
      severity: "required",
      message: `Page size ${info.pageSize.widthPt}x${info.pageSize.heightPt}pt is not A4.`,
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

  if (!info.metadata.title && !info.metadata.author) {
    findings.push({
      ruleId: "pdf.bookmarks-metadata",
      severity: "recommended",
      message: "PDF Title and Author metadata are both empty (note: outline bookmark tree is not parsed by pdfinfo; verify bookmark order separately).",
    });
  } else {
    findings.push({
      ruleId: "pdf.bookmarks-metadata",
      severity: "recommended",
      message: "PDF metadata checked; outline bookmark tree is not parsed by pdfinfo (verify bookmark order separately).",
    });
  }

  if (pageMap?.checked && pageMap.textLayerReliable && pageMap.blankPages.length > 0) {
    findings.push({
      ruleId: "headers.blank-pages",
      severity: "recommended",
      message: `Detected ${pageMap.blankPages.length} blank page(s): ${pageMap.blankPages.map((p) => `p.${p}`).join(", ")}. Double-sided print editions commonly insert blank even pages before major sections; for electronic submission, confirm whether blank pages should be removed or retained per department electronic rules.`,
    });
  }

  let recommendedCeiling = "conditional";
  if (info.encrypted || unembedded.length > 0) {
    recommendedCeiling = "unverified";
  }

  return { findings, recommendedCeiling };
}

function formatHuman(payload) {
  if (payload.status !== "ok") {
    return `PDF audit tool environment error: ${payload.diagnostics.join("; ")}`;
  }
  const lines = [
    `PDF Audit: ${payload.input}`,
    `SHA-256: ${payload.inputSha256} (${payload.bytes} bytes)`,
    `Pages: ${payload.pdfInfo.pages ?? "unknown"} | PDF v${payload.pdfInfo.pdfVersion ?? "?"} | Encrypted: ${payload.pdfInfo.encrypted}`,
    `Page Size: ${payload.pdfInfo.pageSize?.raw ?? "unknown"} (A4=${payload.pdfInfo.pageSize?.isA4 ?? "unknown"})`,
    `Bookmarks Checked: ${payload.pdfInfo.bookmarksChecked} (metadata checked only; verify outline tree separately)`,
    `Fonts: ${payload.fonts.total} total, ${payload.fonts.unembedded.length} unembedded, ${payload.fonts.noToUnicode.length} without ToUnicode`,
    `Blank Pages: ${payload.pageMap?.checked ? (payload.pageMap.blankPages.length > 0 ? payload.pageMap.blankPages.join(", ") : "none") : "not checked"}`,
    `Recommended Sample Pages: ${payload.pageMap?.recommendedSamplePages?.length ? payload.pageMap.recommendedSamplePages.join(", ") : "none"}`,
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

  const pdfinfoBin = findBinary(options.pdfinfo, "pdfinfo");
  const pdffontsBin = findBinary(options.pdffonts, "pdffonts");
  const pdftotextBin = findBinary(options.pdftotext, "pdftotext");
  if (!pdfinfoBin || !pdffontsBin) {
    const diagnostics = [];
    if (!pdfinfoBin) diagnostics.push("pdfinfo executable not found");
    if (!pdffontsBin) diagnostics.push("pdffonts executable not found");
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

  const baseInfo = parsePdfInfo(baseInfoRes.stdout);
  let detailedStdout = baseInfoRes.stdout;
  if (baseInfo.pages && baseInfo.pages >= 1 && baseInfo.pages <= 500) {
    const pageInfoRes = spawnSync(
      pdfinfoBin,
      ["-f", "1", "-l", String(baseInfo.pages), input],
      { encoding: "utf8", maxBuffer: MAX_BUFFER },
    );
    if (!pageInfoRes.error && pageInfoRes.status === 0) {
      detailedStdout = pageInfoRes.stdout;
    }
  }
  const info = parsePdfInfo(detailedStdout);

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

  const fonts = parsePdfFonts(fontsRes.stdout);
  const pageMap = analyzePageMap(pdftotextBin, input, info.pages, fonts);
  const { findings, recommendedCeiling } = buildFindings(info, fonts, pageMap);

  const payload = {
    schemaVersion: 1,
    status: "ok",
    input,
    inputSha256,
    bytes,
    tools: {
      pdfinfo: pdfinfoBin,
      pdffonts: pdffontsBin,
      pdftotext: pdftotextBin,
    },
    pdfInfo: info,
    pageMap,
    fonts: {
      total: fonts.length,
      items: fonts,
      unembedded: fonts.filter((f) => !f.embedded).map((f) => f.name),
      noToUnicode: fonts.filter((f) => !f.toUnicode).map((f) => f.name),
      cidType0C: fonts.filter((f) => f.type === "CID Type 0C").map((f) => f.name),
      substituteFonts: fonts.filter((f) => SUBSTITUTE_FONT_PATTERN.test(f.name)).map((f) => f.name),
      preferredFonts: fonts.filter((f) => PREFERRED_FONT_PATTERN.test(f.name)).map((f) => f.name),
    },
    recommendedCeiling,
    findings,
  };

  console.log(options.json ? JSON.stringify(payload, null, 2) : formatHuman(payload));
  return 0;
}

process.exitCode = main();
