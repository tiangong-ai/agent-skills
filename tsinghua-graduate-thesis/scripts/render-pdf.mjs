#!/usr/bin/env node

import { existsSync, mkdirSync, rmSync, statSync } from "node:fs";
import { join, resolve } from "node:path";
import process from "node:process";
import { discoverCandidates, fatalDiagnostics, probeRenderer, rendererVersion, run } from "./pdf-renderer.mjs";

function usage() {
  return `Usage: node scripts/render-pdf.mjs --input <pdf> --output-dir <dir> [options]

Options:
  --first-page <n>   First page to render (default: 1)
  --last-page <n>    Last page to render (default: first page)
  --pages <n1,n2,...> Explicit comma-separated pages to render (max 1000)
  --probe-page <n>   Known nonblank page used to validate the renderer
  --check-ink        Measure visible pixels for each requested page using the validated renderer
  --dpi <n>          PNG resolution from 36 to 600 (default: 150)
  --candidate <path> Try an exact pdftoppm executable; may be repeated
  --json             Emit one machine-readable result
  --help             Show this help

Without --candidate, PDFTOPPM, every pdftoppm on PATH, and common Homebrew
locations are tried in order. A renderer that emits language-pack/font errors
or produces a blank probe is rejected before any visual conclusion is made.`;
}

function fail(message) {
  const error = new Error(message);
  error.isUsageError = true;
  throw error;
}

function parsePositiveInteger(raw, option, minimum = 1, maximum = 100000) {
  if (!/^\d+$/.test(raw ?? "")) fail(`${option} requires an integer`);
  const value = Number(raw);
  if (!Number.isSafeInteger(value) || value < minimum || value > maximum) {
    fail(`${option} must be between ${minimum} and ${maximum}`);
  }
  return value;
}

function parsePagesList(raw) {
  const parts = String(raw ?? "")
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
  if (parts.length === 0) fail("--pages requires at least one page number");
  const unique = new Set();
  for (const part of parts) {
    unique.add(parsePositiveInteger(part, "--pages"));
  }
  const sorted = Array.from(unique).sort((a, b) => a - b);
  if (sorted.length > 1000) {
    fail("a single render may contain at most 1000 pages");
  }
  return sorted;
}

function parseArgs(argv) {
  const options = {
    candidates: [],
    checkInk: false,
    dpi: 150,
    firstPage: 1,
    hasFirstPage: false,
    hasLastPage: false,
    input: null,
    json: false,
    lastPage: null,
    outputDir: null,
    pages: null,
    probePage: null,
  };

  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === "--help") return { help: true };
    if (arg === "--check-ink") {
      options.checkInk = true;
      continue;
    }
    if (arg === "--json") {
      options.json = true;
      continue;
    }
    const valueOptions = new Set([
      "--candidate",
      "--dpi",
      "--first-page",
      "--input",
      "--last-page",
      "--output-dir",
      "--pages",
      "--probe-page",
    ]);
    if (!valueOptions.has(arg)) fail(`unknown option: ${arg}`);
    const value = argv[index + 1];
    if (!value || value.startsWith("--")) fail(`${arg} requires a value`);
    index += 1;
    if (arg === "--candidate") options.candidates.push(value);
    if (arg === "--dpi") options.dpi = parsePositiveInteger(value, arg, 36, 600);
    if (arg === "--first-page") {
      options.firstPage = parsePositiveInteger(value, arg);
      options.hasFirstPage = true;
    }
    if (arg === "--input") options.input = value;
    if (arg === "--last-page") {
      options.lastPage = parsePositiveInteger(value, arg);
      options.hasLastPage = true;
    }
    if (arg === "--output-dir") options.outputDir = value;
    if (arg === "--pages") options.pages = parsePagesList(value);
    if (arg === "--probe-page") {
      options.probePage = parsePositiveInteger(value, arg);
    }
  }

  if (!options.input) fail("--input is required");
  if (!options.outputDir) fail("--output-dir is required");
  if (options.pages) {
    if (options.hasFirstPage || options.hasLastPage) {
      fail("--pages cannot be combined with --first-page or --last-page");
    }
  } else {
    options.lastPage ??= options.firstPage;
    if (options.lastPage < options.firstPage) {
      fail("--last-page must be greater than or equal to --first-page");
    }
    if (options.lastPage - options.firstPage > 999) {
      fail("a single render may contain at most 1000 pages");
    }
    options.pages = [];
    for (let page = options.firstPage; page <= options.lastPage; page += 1) {
      options.pages.push(page);
    }
  }
  options.probePage ??= options.pages[0];
  return options;
}

function renderPages(candidate, input, outputDir, pages, dpi) {
  const outputs = [];
  for (const page of pages) {
    const prefix = join(outputDir, `page-${page}`);
    const expected = `${prefix}.png`;
    if (existsSync(expected)) {
      return {
        diagnostics: [`refusing to overwrite existing output: ${expected}`],
        outputs,
        status: "output_conflict",
      };
    }
    const result = run(candidate, [
      "-f",
      String(page),
      "-l",
      String(page),
      "-singlefile",
      "-png",
      "-r",
      String(dpi),
      input,
      prefix,
    ]);
    const diagnostics = fatalDiagnostics(result);
    if (diagnostics.length > 0) {
      rmSync(expected, { force: true });
      return { diagnostics, outputs, status: "renderer_environment_error" };
    }
    if (result.error || result.status !== 0 || !existsSync(expected) || statSync(expected).size === 0) {
      rmSync(expected, { force: true });
      return {
        diagnostics: [
          result.error?.message ?? result.stderr.trim() ?? `pdftoppm did not create page ${page}`,
        ],
        outputs,
        status: "renderer_process_error",
      };
    }
    outputs.push(expected);
  }
  return { diagnostics: [], outputs, status: "ok" };
}

function cleanFailedOutputs(outputs) {
  for (const output of outputs ?? []) rmSync(output, { force: true });
}

// Only run after a visible control succeeds on this renderer and document.
// Keep faint marks and failed probes distinct from a genuine zero reading.
function measurePageInk(candidate, input, page, controlPage, control) {
  const result = page === controlPage ? control : probeRenderer(candidate, input, page);
  const count = result.probe?.nonWhitePixels ?? null;
  let state = "unverified";
  if (result.status === "ok") state = "visible";
  else if (result.status === "renderer_probe_inconclusive" && count === 0) state = "zero";
  return { page, state, nonWhitePixels: count,
    ...(state === "unverified" && { diagnostics: result.diagnostics }) };
}

function formatHuman(payload) {
  if (payload.status === "ok") {
    return [
      `Renderer: ${payload.renderer}`,
      `Probe page ${payload.probe.page}: ${payload.probe.nonWhitePixels} visible pixels`,
      ...(payload.pageInk ?? []).map(row =>
        `Page ${row.page}: ${row.state} (${row.nonWhitePixels ?? "unknown"} non-white control pixels)`),
      ...payload.outputs.map((output) => `Rendered: ${output}`),
    ].join("\n");
  }
  const reason = {
    renderer_probe_inconclusive: "Use a visibly nonblank page for --probe-page and retry.",
    output_conflict: "Choose an empty output directory.",
    renderer_environment_error: "No renderer completed the check. See diagnostics.",
  };
  const lines = [`PDF rendering incomplete. ${reason[payload.status]}`];
  for (const attempt of payload.attempts) {
    lines.push(`${attempt.candidate}: ${attempt.status}`);
    for (const diagnostic of attempt.diagnostics) lines.push(`  ${diagnostic}`);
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
  const outputDir = resolve(options.outputDir);
  if (!existsSync(input) || !statSync(input).isFile()) {
    console.error(`input PDF does not exist or is not a regular file: ${input}`);
    return 2;
  }
  mkdirSync(outputDir, { recursive: true });

  const candidates = discoverCandidates(options.candidates);
  const attempts = [];
  for (const candidate of candidates) {
    const version = rendererVersion(candidate);
    const probe = probeRenderer(candidate, input, options.probePage);
    const attempt = {
      candidate,
      diagnostics: probe.diagnostics,
      exitCode: probe.exitCode,
      probe: probe.probe ?? null,
      status: probe.status,
      version,
    };
    attempts.push(attempt);
    if (probe.status !== "ok") continue;

    const rendered = renderPages(
      candidate,
      input,
      outputDir,
      options.pages,
      options.dpi,
    );
    if (rendered.status !== "ok") {
      attempt.status = rendered.status;
      attempt.diagnostics.push(...rendered.diagnostics);
      cleanFailedOutputs(rendered.outputs);
      if (rendered.status === "output_conflict") break;
      continue;
    }

    const payload = {
      attempts,
      dpi: options.dpi,
      firstPage: options.pages[0],
      input,
      lastPage: options.pages[options.pages.length - 1],
      outputs: rendered.outputs,
      pages: options.pages,
      ...(options.checkInk && {
        pageInk: options.pages.map(page => measurePageInk(candidate, input, page, options.probePage, probe)),
      }),
      probe: { page: options.probePage, ...probe.probe },
      renderer: candidate,
      rendererVersion: version,
      schemaVersion: 1,
      status: "ok",
    };
    console.log(options.json ? JSON.stringify(payload) : formatHuman(payload));
    return 0;
  }

  // An empty probe cannot distinguish a white page from a renderer problem.
  let status = "renderer_environment_error";
  if (attempts.some(a => a.status === "output_conflict")) status = "output_conflict";
  else if (attempts.some(a => a.status === "renderer_probe_inconclusive")) status = "renderer_probe_inconclusive";
  const payload = { attempts, input, schemaVersion: 1, status };
  if (options.json) console.log(JSON.stringify(payload));
  else console.error(formatHuman(payload));
  return 3;
}

process.exitCode = main();
