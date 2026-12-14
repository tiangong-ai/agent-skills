#!/usr/bin/env node

import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  accessSync,
  constants,
  copyFileSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  renameSync,
  rmSync,
  statSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { basename, delimiter, dirname, extname, isAbsolute, join, resolve } from "node:path";
import process from "node:process";
import { fileURLToPath, pathToFileURL } from "node:url";

const MAX_BUFFER = 16 * 1024 * 1024;
const FIDELITY_WARNING =
  "PDF converted via LibreOffice/soffice may differ slightly in font metrics and pagination from Windows Microsoft Word with Zhongyi fonts; visual QA in this environment is at best conditionally verified.";

function usage() {
  return `Usage: node scripts/docx-to-pdf.mjs --input <thesis.docx> --output <thesis.pdf> [options]

Options:
  --candidate <path>   Explicit soffice/libreoffice executable; may be repeated
  --overwrite          Allow replacing an existing --output PDF
  --json               Emit one machine-readable JSON object
  --help               Show this help`;
}

function failUsage(message) {
  const error = new Error(message);
  error.isUsageError = true;
  throw error;
}

function parseArgs(argv) {
  const options = {
    candidates: [],
    input: null,
    output: null,
    overwrite: false,
    json: false,
  };

  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === "--help") return { help: true };
    if (arg === "--json") {
      options.json = true;
      continue;
    }
    if (arg === "--overwrite") {
      options.overwrite = true;
      continue;
    }
    if (arg === "--candidate" || arg === "--input" || arg === "--output") {
      const value = argv[index + 1];
      if (!value || value.startsWith("--")) failUsage(`${arg} requires a value`);
      index += 1;
      if (arg === "--candidate") options.candidates.push(value);
      if (arg === "--input") options.input = value;
      if (arg === "--output") options.output = value;
      continue;
    }
    failUsage(`unknown option: ${arg}`);
  }

  if (!options.input) failUsage("--input is required");
  if (!options.output) failUsage("--output is required");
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

function discoverCandidates(explicitCandidates) {
  const raw = [];
  if (explicitCandidates.length > 0) {
    raw.push(...explicitCandidates);
  } else {
    if (process.env.SOFFICE?.trim()) raw.push(process.env.SOFFICE.trim());
    for (const directory of (process.env.PATH ?? "").split(delimiter)) {
      if (directory) {
        raw.push(join(directory, "soffice"));
        raw.push(join(directory, "libreoffice"));
      }
    }
    raw.push(
      "/Applications/LibreOffice.app/Contents/MacOS/soffice",
      "/opt/homebrew/bin/soffice",
      "/usr/local/bin/soffice",
      "/usr/bin/soffice",
      "/usr/bin/libreoffice",
    );
  }

  const unique = [];
  const seen = new Set();
  for (const candidate of raw) {
    const absolute = isAbsolute(candidate) ? candidate : resolve(candidate);
    if (seen.has(absolute)) continue;
    seen.add(absolute);
    if (isExecutable(absolute)) unique.push(absolute);
  }
  return unique;
}

function sha256File(filePath) {
  return createHash("sha256").update(readFileSync(filePath)).digest("hex");
}

function converterVersion(candidate) {
  const result = spawnSync(candidate, ["--version"], {
    encoding: "utf8",
    maxBuffer: MAX_BUFFER,
  });
  const combined = `${result.stdout ?? ""}\n${result.stderr ?? ""}`;
  return (
    combined
      .split(/\r?\n/)
      .map((line) => line.trim())
      .find(Boolean) ?? "unknown"
  );
}

function runConvert(candidate, input, outputPath, overwrite) {
  const profileDir = mkdtempSync(join(tmpdir(), "tsinghua-soffice-profile-"));
  const outDir = mkdtempSync(join(tmpdir(), "tsinghua-soffice-out-"));
  try {
    const profileUri = pathToFileURL(profileDir).href;
    const args = [
      `-env:UserInstallation=${profileUri}`,
      "--headless",
      "--nologo",
      "--nodefault",
      "--norestore",
      "--convert-to",
      "pdf",
      "--outdir",
      outDir,
      input,
    ];
    const result = spawnSync(candidate, args, {
      encoding: "utf8",
      maxBuffer: MAX_BUFFER,
    });
    if (result.error) {
      return {
        status: "converter_process_error",
        exitCode: null,
        diagnostics: [result.error.message],
      };
    }
    if (result.status !== 0) {
      const msg = (result.stderr || result.stdout || "").trim() || `converter exited ${result.status}`;
      return {
        status: "converter_process_error",
        exitCode: result.status,
        diagnostics: [msg],
      };
    }

    const expectedName = `${basename(input, extname(input))}.pdf`;
    let produced = join(outDir, expectedName);
    if (!existsSync(produced)) {
      const pdfs = readdirSync(outDir).filter((name) => name.toLowerCase().endsWith(".pdf"));
      if (pdfs.length === 1) {
        produced = join(outDir, pdfs[0]);
      }
    }
    if (!existsSync(produced) || statSync(produced).size === 0) {
      return {
        status: "converter_output_missing",
        exitCode: result.status,
        diagnostics: ["converter exited 0 without producing a non-empty PDF"],
      };
    }

    mkdirSync(dirname(outputPath), { recursive: true });
    if (overwrite) {
      const staging = mkdtempSync(join(dirname(outputPath), ".thesis-preview-"));
      try {
        const verified = join(staging, "preview.pdf");
        copyFileSync(produced, verified);
        renameSync(verified, outputPath);
      } finally {
        rmSync(staging, { recursive: true, force: true });
      }
    } else {
      copyFileSync(produced, outputPath, constants.COPYFILE_EXCL);
    }
    return { status: "ok", exitCode: result.status, diagnostics: [] };
  } finally {
    rmSync(profileDir, { recursive: true, force: true });
    rmSync(outDir, { recursive: true, force: true });
  }
}

function formatHuman(payload) {
  if (payload.status === "ok") {
    return [
      `Converter: ${payload.converter} (${payload.converterVersion})`,
      `Input: ${payload.input} (sha256: ${payload.inputSha256})`,
      `Output: ${payload.output} (sha256: ${payload.outputSha256})`,
      `Warning: ${payload.fidelityWarning}`,
    ].join("\n");
  }
  const lines = [
    "DOCX-to-PDF conversion failed because no healthy converter succeeded.",
  ];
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
  const output = resolve(options.output);
  if (!existsSync(input) || !statSync(input).isFile()) {
    console.error(`input DOCX does not exist or is not a regular file: ${input}`);
    return 2;
  }
  if (input === output) {
    console.error("refusing to write PDF over input path");
    return 2;
  }
  if (existsSync(output) && !options.overwrite) {
    console.error(`refusing to overwrite existing output PDF: ${output}`);
    return 2;
  }

  if (extname(output).toLowerCase() !== ".pdf") {
    console.error("output must have a .pdf extension");
    return 2;
  }
  const scratch = mkdtempSync(join(tmpdir(), "tsinghua-docx-check-"));
  try {
    // Validate exactly the private snapshot passed to the converter. Preserve
    // the original extension so .docm is rejected before converter discovery.
    const snapshot = join(scratch, basename(input));
    copyFileSync(input, snapshot, constants.COPYFILE_EXCL);
    const tool = fileURLToPath(new URL("./docx-tool.py", import.meta.url));
    const checked = spawnSync("python3", [tool, "inspect", "--input", snapshot, "--json"], {
      encoding: "utf8", maxBuffer: MAX_BUFFER, timeout: 30000,
    });
    const report = checked.stdout ? JSON.parse(checked.stdout) : null;
    if (checked.status !== 0 || report?.status !== "ok") {
      const rejected = report?.status === "error";
      const payload = {
        status: rejected ? "input_rejected" : "preflight_environment_error",
        input, error: report?.error ?? checked.error?.message ?? "DOCX validation failed", attempts: [],
      };
      console.log(options.json ? JSON.stringify(payload) : payload.error);
      return rejected ? 2 : 3;
    }
    return convertChecked(options, input, output, snapshot, report.sha256);
  } catch (error) {
    const payload = { status: "conversion_error", input, error: error.message };
    console.error(options.json ? JSON.stringify(payload) : payload.error);
    return 3;
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
}

function convertChecked(options, input, output, snapshot, inputSha256) {
  const candidates = discoverCandidates(options.candidates);
  const attempts = [];

  for (const candidate of candidates) {
    const version = converterVersion(candidate);
    const converted = runConvert(candidate, snapshot, output, options.overwrite);
    attempts.push({
      candidate,
      version,
      status: converted.status,
      exitCode: converted.exitCode,
      diagnostics: converted.diagnostics,
    });
    if (converted.status !== "ok") continue;

    const payload = {
      schemaVersion: 1,
      status: "ok",
      converter: candidate,
      converterVersion: version,
      input,
      inputSha256,
      output,
      outputSha256: sha256File(output),
      fidelityWarning: FIDELITY_WARNING,
      attempts,
    };
    console.log(options.json ? JSON.stringify(payload, null, 2) : formatHuman(payload));
    return 0;
  }

  const payload = {
    schemaVersion: 1,
    status: "converter_environment_error",
    input,
    inputSha256,
    output,
    attempts,
  };
  if (options.json) console.log(JSON.stringify(payload, null, 2));
  else console.error(formatHuman(payload));
  return 3;
}

process.exitCode = main();
