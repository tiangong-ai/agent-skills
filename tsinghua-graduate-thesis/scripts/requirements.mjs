#!/usr/bin/env node

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const scriptDir = dirname(fileURLToPath(import.meta.url));
const manifest = JSON.parse(
  readFileSync(join(scriptDir, "..", "references", "format-requirements.json"), "utf8"),
);

const flagToDimension = {
  "degree": "degree",
  "degree-type": "degreeType",
  "language": "language",
  "output": "output",
  "secrecy": "secrecy",
};

const optionalFlagToDimension = {
  "source-format": "sourceFormat",
  "citation-style": "citationStyle",
};

function usage() {
  return [
    "Usage: requirements.mjs --id requirement-id [filters] [--format markdown|json]",
    "   or: requirements.mjs --lookup terms [filters] [--format markdown|json]",
    "   or: requirements.mjs --degree master|doctor --degree-type academic|professional",
    "  --language chinese|english --output print|electronic --secrecy public|secret",
    "  [--source-format latex|docx|pdf] [--citation-style numeric|author-year] [--categories id,id]",
    "  [--format markdown|json]",
  ].join("\n");
}

function fail(message) {
  process.stderr.write(`${message}\n${usage()}\n`);
  process.exit(2);
}

function parseArguments(argv) {
  const options = { format: "markdown" };
  for (let index = 0; index < argv.length; index += 1) {
    const token = argv[index];
    if (token === "--help") {
      process.stdout.write(`${usage()}\n`);
      process.exit(0);
    }
    if (!token.startsWith("--")) fail(`Unexpected argument: ${token}`);
    const key = token.slice(2);
    if (!Object.hasOwn(flagToDimension, key) && !Object.hasOwn(optionalFlagToDimension, key)
        && !["id", "categories", "format", "lookup"].includes(key)) fail(`Unknown option --${key}`);
    const value = argv[index + 1];
    if (!value || value.startsWith("--")) fail(`Missing value for --${key}`);
    options[key] = value;
    index += 1;
  }
  return options;
}

function buildProfile(options) {
  const profile = {};
  const partial = options.id || options.lookup;
  const filters = { ...flagToDimension, ...optionalFlagToDimension };
  for (const [flag, dimension] of Object.entries(filters)) {
    const value = options[flag] ?? (!partial && flag === "source-format" ? "latex" : undefined);
    if (!value) {
      if (!partial && Object.hasOwn(flagToDimension, flag)) fail(`Missing required profile flag --${flag}`);
      continue;
    }
    const allowed = manifest.dimensions[dimension];
    if (!allowed.includes(value)) fail(`Invalid --${flag} value '${value}'; expected ${allowed.join(" or ")}`);
    profile[dimension] = value;
  }
  return profile;
}

function applies(rule, profile) {
  return Object.entries(rule.appliesTo ?? {}).every(([dimension, allowed]) =>
    profile[dimension] === undefined || allowed.includes(profile[dimension]),
  );
}

function selectRequirements(profile, options) {
  let selected = manifest.requirements.filter((rule) => applies(rule, profile));
  if (options.categories) {
    const categories = new Set(options.categories.split(",").filter(Boolean));
    const known = new Set(manifest.categories.map((item) => item.id));
    for (const category of categories) {
      if (!known.has(category)) fail(`Unknown category '${category}'`);
    }
    selected = selected.filter((rule) => categories.has(rule.category));
  }
  if (options.id) {
    selected = selected.filter((rule) => rule.id === options.id);
    if (selected.length === 0) fail(`Requirement '${options.id}' does not apply or exist`);
  }
  return selected;
}

function formatImplementationLine(rule, sourceFormat) {
  if (sourceFormat === "docx") {
    const status =
      rule.docx?.status ??
      (["automatic", "configure"].includes(rule.thuthesis.status)
        ? "template-or-manual"
        : rule.thuthesis.status);
    return `  - Word (.docx): ${status}`;
  }
  if (sourceFormat === "pdf") {
    const status = rule.pdfAudit?.status ?? "manual-review";
    return `  - PDF 审计: ${status}`;
  }
  return `  - ThuThesis: ${rule.thuthesis.status}`;
}

function renderMarkdown(profile, requirements, sources) {
  const lines = [
    "# 清华研究生学位论文格式清单",
    "",
    ...Object.entries({ ...flagToDimension, ...optionalFlagToDimension })
      .filter(([, dimension]) => profile[dimension])
      .map(([flag, dimension]) => `- ${flag}: ${profile[dimension]}`),
    `- 指南 ${manifest.baseline.graduateGuideVersion}，模板 ThuThesis ${manifest.baseline.thuthesisVersion}（含 ${manifest.baseline.deltaVersion} 授权页变更说明）`,
    "",
  ];
  const categoryTitles = new Map(manifest.categories.map((item) => [item.id, item.title]));
  let activeCategory = null;
  for (const rule of requirements) {
    if (rule.category !== activeCategory) {
      activeCategory = rule.category;
      lines.push(`## ${categoryTitles.get(activeCategory)}`, "");
    }
    const source = sources.find(entry => entry.id === rule.source.id);
    const conditions = Object.entries(rule.appliesTo)
      .filter(([key]) => !profile[key])
      .map(([key, values]) => `${key}=${values.join("|")}`);
    lines.push(
      `- [ ] **${rule.id}** (${rule.severity}) ${rule.requirement}`,
      ...(conditions.length ? [`  - 适用条件: ${conditions.join(", ")}`] : []),
      `  - 来源: ${source.title} (${source.id}) ${rule.source.locator}`,
      ...(profile.sourceFormat ? [formatImplementationLine(rule, profile.sourceFormat)] : []),
      `  - 验证: ${rule.verification.join("；")}`,
    );
  }
  return `${lines.join("\n")}\n`;
}

// A policy question needs the applicability and authority of each clause,
// without assuming that a student uses any particular typesetting system.
function lookupGuide(options, profile, rules) {
  const tokens = [...new Set(options.lookup.toLowerCase().split(/[\s,，、]+/).filter(Boolean))];
  if (!tokens.length) fail("Provide at least one lookup term");
  const categories = new Map(manifest.categories.map(c => [c.id, c.title]));
  const institutions = new Map(manifest.sources.filter(s => s.kind === "institution").map(s => [s.id, s]));
  const matches = rules.filter(r => institutions.has(r.source.id)).map(rule => {
    const content = rule.requirement.toLowerCase();
    const category = categories.get(rule.category) ?? "";
    const score = tokens.reduce((n, term) => n + (content.includes(term) ? 2 : category.includes(term) ? 1 : 0), 0);
    return { rule, score };
  }).filter(r => r.score > 0).sort((a, b) => b.score - a.score);
  const requirements = matches.slice(0, 12).map(({ rule }) => {
    const { id, requirement, appliesTo, severity, source } = rule;
    return { id, requirement, appliesTo, severity, source };
  });
  const ids = new Set(requirements.map(r => r.source.id));
  const sources = [...institutions.values()].filter(s => ids.has(s.id));
  return { schemaVersion: manifest.schemaVersion, profile, requirements, sources,
    omitted: matches.length - requirements.length };
}

function renderLookup(result) {
  const titles = new Map(result.sources.map(s => [s.id, s.title]));
  const lines = result.requirements.map(row => {
    const conditions = Object.entries(row.appliesTo ?? {}).map(([k, v]) => k + "=" + v.join("/"));
    const scope = conditions.length ? "（适用条件 " + conditions.join("，") + "）" : "";
    return "- " + row.requirement + scope + "  " + titles.get(row.source.id) + " " + row.source.locator;
  });
  if (result.omitted) lines.push("另有 " + result.omitted + " 项，请缩小查询范围。");
  if (!lines.length) lines.push("没有匹配的学校条款，请换用其他关键词或核对院系文件。");
  return lines.join("\n") + "\n";
}

const options = parseArguments(process.argv.slice(2));
if (!(["markdown", "json"].includes(options.format))) {
  fail(`Invalid --format value '${options.format}'; expected markdown or json`);
}
if (options.lookup && options.id) fail("Choose either --lookup or --id");
const profile = buildProfile(options);
const requirements = selectRequirements(profile, options);
const used = new Set(requirements.map(rule => rule.source.id));
const sources = manifest.sources.filter(source => used.has(source.id));
const payload = options.lookup ? lookupGuide(options, profile, requirements) : {
  schemaVersion: manifest.schemaVersion,
  baseline: manifest.baseline,
  profile,
  sources,
  requirements,
};

if (options.format === "json") {
  process.stdout.write(`${JSON.stringify(payload, null, 2)}\n`);
} else {
  process.stdout.write(options.lookup ? renderLookup(payload) : renderMarkdown(profile, requirements, sources));
}
