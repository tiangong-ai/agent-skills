import { spawnSync } from "node:child_process";
import {
  accessSync,
  constants,
  existsSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  statSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, isAbsolute, join, resolve } from "node:path";
import process from "node:process";

const FATAL_RENDERER_PATTERNS = [
  /Missing language pack/i,
  /Unknown font tag/i,
  /No font in show(?:\/space)?/i,
  /Couldn['’]t find .* CMap file/i,
];
const MIN_VISIBLE_PIXELS = 100;
const MAX_BUFFER = 16 * 1024 * 1024;

function isExecutable(path) {
  try {
    accessSync(path, constants.X_OK);
    return statSync(path).isFile();
  } catch {
    return false;
  }
}

export function discoverCandidates(explicitCandidates) {
  const raw = [];
  if (explicitCandidates.length > 0) {
    raw.push(...explicitCandidates);
  } else {
    if (process.env.PDFTOPPM?.trim()) raw.push(process.env.PDFTOPPM.trim());
    for (const directory of (process.env.PATH ?? "").split(delimiter)) {
      if (directory) raw.push(join(directory, "pdftoppm"));
    }
    raw.push("/opt/homebrew/bin/pdftoppm", "/usr/local/bin/pdftoppm", "/usr/bin/pdftoppm");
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

export function run(candidate, args) {
  return spawnSync(candidate, args, {
    encoding: "utf8",
    maxBuffer: MAX_BUFFER,
    timeout: 30000,
  });
}

export function rendererVersion(candidate) {
  const result = run(candidate, ["-v"]);
  const combined = `${result.stdout ?? ""}\n${result.stderr ?? ""}`;
  return combined
    .split(/\r?\n/)
    .map((line) => line.trim())
    .find(Boolean) ?? "unknown";
}

export function fatalDiagnostics(result) {
  const combined = `${result.stdout ?? ""}\n${result.stderr ?? ""}`;
  return combined
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line && FATAL_RENDERER_PATTERNS.some((pattern) => pattern.test(line)));
}

function parsePpm(path) {
  const buffer = readFileSync(path);
  let offset = 0;

  function skipSpaceAndComments() {
    while (offset < buffer.length) {
      const byte = buffer[offset];
      if (byte === 35) {
        while (offset < buffer.length && buffer[offset] !== 10) offset += 1;
        continue;
      }
      if (byte === 9 || byte === 10 || byte === 13 || byte === 32) {
        offset += 1;
        continue;
      }
      break;
    }
  }

  function token() {
    skipSpaceAndComments();
    const start = offset;
    while (offset < buffer.length) {
      const byte = buffer[offset];
      if (byte === 9 || byte === 10 || byte === 13 || byte === 32 || byte === 35) break;
      offset += 1;
    }
    if (start === offset) throw new Error("invalid PPM header");
    return buffer.toString("ascii", start, offset);
  }

  const magic = token();
  const width = Number(token());
  const height = Number(token());
  const maxValue = Number(token());
  if (magic !== "P6" || !Number.isInteger(width) || !Number.isInteger(height) || maxValue !== 255) {
    throw new Error("unsupported PPM output");
  }
  if (buffer[offset] === 13 && buffer[offset + 1] === 10) offset += 2;
  else if ([9, 10, 13, 32].includes(buffer[offset])) offset += 1;

  const expectedBytes = width * height * 3;
  if (buffer.length - offset < expectedBytes) throw new Error("truncated PPM output");
  let nonWhitePixels = 0;
  for (let index = offset; index < offset + expectedBytes; index += 3) {
    if (buffer[index] < 250 || buffer[index + 1] < 250 || buffer[index + 2] < 250) {
      nonWhitePixels += 1;
    }
  }
  return { height, nonWhitePixels, totalPixels: width * height, width };
}

export function probeRenderer(candidate, input, page) {
  const probeDir = mkdtempSync(join(tmpdir(), "tsinghua-pdftoppm-probe-"));
  const prefix = join(probeDir, "page");
  try {
    const result = run(candidate, [
      "-f",
      String(page),
      "-l",
      String(page),
      "-singlefile",
      "-r",
      "72",
      input,
      prefix,
    ]);
    const diagnostics = fatalDiagnostics(result);
    if (result.error) {
      return {
        diagnostics: [result.error.message],
        exitCode: null,
        status: "renderer_process_error",
      };
    }
    if (diagnostics.length > 0) {
      return {
        diagnostics,
        exitCode: result.status,
        status: "renderer_environment_error",
      };
    }
    if (result.status !== 0) {
      return {
        diagnostics: [result.stderr.trim() || `pdftoppm exited ${result.status}`],
        exitCode: result.status,
        status: "renderer_process_error",
      };
    }
    const ppm = `${prefix}.ppm`;
    if (!existsSync(ppm)) {
      return {
        diagnostics: ["pdftoppm returned success without a PPM probe"],
        exitCode: result.status,
        status: "renderer_environment_error",
      };
    }
    const metrics = parsePpm(ppm);
    if (metrics.nonWhitePixels < MIN_VISIBLE_PIXELS) {
      return {
        diagnostics: [
          `probe page contains only ${metrics.nonWhitePixels} non-white pixels; choose a known nonblank --probe-page or repair the renderer`,
        ],
        exitCode: result.status,
        probe: metrics,
        status: "renderer_probe_inconclusive",
      };
    }
    return {
      diagnostics: [],
      exitCode: result.status,
      probe: metrics,
      status: "ok",
    };
  } catch (error) {
    return {
      diagnostics: [error.message],
      exitCode: null,
      status: "renderer_process_error",
    };
  } finally {
    rmSync(probeDir, { recursive: true, force: true });
  }
}
