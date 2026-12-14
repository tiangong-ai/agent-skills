#!/usr/bin/env node
// Merge scoped facts. A passing check never implies the whole rule or thesis passed.
import { readFileSync } from "node:fs";
import { parseArgs } from "node:util";

const read = path => JSON.parse(readFileSync(path, "utf8"));
const manifest = read(new URL("../references/format-requirements.json", import.meta.url));
const rules = new Map(manifest.requirements.map(item => [item.id, item]));
const results = ["pass", "fail", "unknown", "not_applicable"];
const evidenceTypes = ["machine", "source", "visual", "human", "assessment"];
const repairs = ["not_needed", "fixed", "pending", "confirm"];

// A reviewer may interpret an observed field. Never treat their verdict as
// machine output, mark a repair complete or grant visual coverage from it.
function assessment(item, pdf) {
  const pages = item.pages ?? [];
  let basis;
  if (item.ruleId === "page.electronic-blanks" && pdf?.outputMode === "electronic" &&
      pages.length && pages.every(page => pdf.pageMap?.blankPages.includes(page))) {
    basis = "pageMap.blankPages";
  } else if (item.ruleId === "pdf.bookmarks-metadata" && pdf?.pdfInfo?.metadata && !pages.length) {
    basis = "pdfInfo.metadata";
  } else if (item.ruleId === "pdf.fonts" && pdf?.fonts?.parseComplete && !pages.length) {
    basis = "fonts.items";
  } else if (item.ruleId === "pdf.a4-consistency" && pdf?.pdfInfo?.sizesComplete) {
    basis = "pdfInfo.nonA4Pages";
    if (pages.some(page => !pdf.pdfInfo.nonA4Pages.some(row => row.page === page))) basis = null;
  }
  if (!basis || item.repairStatus === "fixed") {
    throw new Error(`Unsupported assessment for ${item.ruleId}. Check the audit field and page numbers or provide separate evidence.`);
  }
  return { ...item, evidence: "assessment", basis };
}

function assemble({ audit, docx, observations, requirements }) {
  const pdf = audit && read(audit);
  const word = docx && read(docx);
  const selected = requirements && read(requirements);
  const notes = observations && read(observations);
  if (!pdf && !word) throw new Error("Supply --audit or --docx.");
  if (pdf && (pdf.status !== "ok" || !pdf.inputSha256 || (!pdf.fonts && pdf.scope !== "sizes") || !Array.isArray(pdf.findings))) {
    throw new Error("Expected a successful PDF audit.");
  }
  if (word && (word.status !== "ok" || !(word.outputSha256 || word.sha256) ||
      !Array.isArray(word.afterFindings ?? word.findings))) throw new Error("Expected DOCX inspect or repair results.");
  const modes = [pdf?.outputMode, word?.outputMode, selected?.profile.output].filter(Boolean);
  if (new Set(modes).size > 1) throw new Error("Inconsistent print/electronic modes.");
  const inputSha256 = pdf?.inputSha256 ?? word.outputSha256 ?? word.sha256;
  if (notes && (notes.inputSha256 !== inputSha256 || !Array.isArray(notes.items))) {
    throw new Error("Observations must match the reviewed file hash.");
  }

  const items = [];
  const viewed = new Set();
  function add(item) {
    if (!rules.has(item.ruleId)) throw new Error(`Unknown rule: ${item.ruleId}`);
    if (!results.includes(item.result) || !evidenceTypes.includes(item.evidence) ||
        !repairs.includes(item.repairStatus) || !item.message?.trim()) {
      throw new Error(`Incomplete evidence for ${item.ruleId}`);
    }
    if (item.pages && (!Array.isArray(item.pages) || item.pages.some(page =>
      !Number.isInteger(page) || page < 1 || !(page <= pdf?.pdfInfo?.pages)))) {
      throw new Error("Page outside the reviewed PDF.");
    }
    if (item.evidence === "visual") {
      if (!item.pages?.length) throw new Error("Visual evidence requires viewed pages.");
      for (const page of item.pages) viewed.add(page);
    }
    if ((item.result === "fail" && item.repairStatus !== "pending") ||
        (item.repairStatus === "fixed" && item.result !== "pass")) {
      throw new Error("Repairs must be rechecked before marking them fixed.");
    }
    items.push(item);
  }

  function findings(list, evidence) {
    for (const finding of list) {
      const result = finding.result ?? (finding.severity === "required" ? "fail" : "unknown");
      add({ ...finding, evidence, result, repairStatus: result === "fail" ? "pending" : "confirm" });
    }
  }
  if (word) findings(word.afterFindings ?? word.findings, "source");
  if (pdf) {
    findings(pdf.findings, "machine");
    const info = pdf.pdfInfo;
    if (info?.sizesComplete && !info.nonA4Pages.length) {
      add({ ruleId: "pdf.a4-consistency", evidence: "machine", result: "pass", repairStatus: "not_needed",
        message: `A4 dimensions verified on ${info.perPageChecked} pages. Rotation and cropping require separate review.` });
    }
    if (pdf.fonts && !pdf.fonts.unembedded.length) {
      const verified = pdf.fonts.total > 0 && pdf.fonts.parseComplete === true;
      add({ ruleId: "pdf.fonts", evidence: "machine", result: verified ? "pass" : "unknown",
        repairStatus: verified ? "not_needed" : "confirm",
        message: verified ? "All listed fonts embedded. Glyph appearance not checked." : "Font embedding not established." });
    }
  }
  for (const item of notes?.items ?? []) {
    const interpretsAudit = ["machine", "assessment"].includes(item.evidence);
    add(interpretsAudit ? assessment(item, pdf) : item);
  }
  const noted = new Set(items.map(i => i.ruleId));
  const pendingRules = selected?.requirements.map(rule => rule.id).filter(id => !noted.has(id)) ?? null;
  const summary = Object.fromEntries(results.map(key => [key, items.filter(i => i.result === key).length]));
  return {
    schemaVersion: 1, status: "ok", inputSha256, outputMode: modes[0] ?? null,
    docxSha256: word?.outputSha256 ?? word?.sha256 ?? null,
    coverage: {
      pages: pdf?.pdfInfo?.pages ?? null,
      sizesChecked: pdf?.pdfInfo?.perPageChecked ?? 0,
      bookmarksChecked: pdf?.pdfInfo?.bookmarksChecked ?? false,
      sourceRebuild: "unknown",
      viewedPages: [...viewed].sort((a, b) => a - b),
      unreviewedRisks: Object.keys(pdf?.pageMap?.riskReasons ?? {}).map(Number).filter(p => !viewed.has(p)),
      rulesWithoutEvidence: pendingRules,
    },
    summary, items,
    changes: word?.changes ?? [], warnings: word?.warnings ?? [],
  };
}

try {
  const { values } = parseArgs({ options: {
    audit: { type: "string" }, docx: { type: "string" }, observations: { type: "string" },
    requirements: { type: "string" }, json: { type: "boolean" }, help: { type: "boolean" },
  } });
  if (values.help) {
    console.log("review-report.mjs [--audit audit.json] [--docx inspect-or-repair.json] [--requirements rules.json] [--observations notes.json]");
  } else {
    console.log(JSON.stringify(assemble(values), null, 2));
  }
} catch (error) {
  console.log(JSON.stringify({ status: "error", error: error.message }));
  process.exitCode = 2;
}
