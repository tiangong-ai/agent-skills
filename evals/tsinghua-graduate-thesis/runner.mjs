#!/usr/bin/env node
import { spawnSync } from 'node:child_process';
import { createHash, randomBytes } from 'node:crypto';
import {
  chmodSync,
  cpSync,
  existsSync,
  lstatSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  realpathSync,
  writeFileSync,
} from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import {
  auditInitialIntegrity,
  buildDshPatch,
  classifyThesisToolCall,
  extractDshDefaults,
  parseJsonlEvents,
  parseScenarioMarkdown,
  runWithIdleTimeout,
  stripTriggerLines,
  summarizeRun,
} from './lib.mjs';

const EVALS_DIR = import.meta.dirname;
const REPO_ROOT = path.resolve(EVALS_DIR, '../..');
const RUNS_DIR = path.join(EVALS_DIR, '.runs');
const SCENARIOS_DIR = path.join(EVALS_DIR, 'scenarios');
const FIXTURE_GENERATOR = path.join(EVALS_DIR, 'prepare-fixtures.py');

function sha256File(file) {
  return createHash('sha256').update(readFileSync(file)).digest('hex');
}

function copyFiltered(src, dest) {
  cpSync(src, dest, {
    recursive: true,
    filter: (entry) => path.basename(entry) !== '.DS_Store',
  });
}

function listFilesRelative(dir, prefix = '') {
  if (!existsSync(dir)) return [];
  const results = [];
  for (const name of readdirSync(dir).sort()) {
    if (name === '.DS_Store') continue;
    const full = path.join(dir, name);
    const rel = prefix ? `${prefix}/${name}` : name;
    const stat = lstatSync(full);
    if (stat.isDirectory()) results.push(...listFilesRelative(full, rel));
    else results.push(rel);
  }
  return results;
}

function readOptionalText(file) {
  return existsSync(file) ? readFileSync(file, 'utf8') : '';
}

function timestampSlug() {
  const now = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  return `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
}

function resolveRunDir(arg, runsDir = RUNS_DIR) {
  if (!arg) throw new Error('Missing <run-dir> argument.');
  const direct = path.resolve(arg);
  if (existsSync(path.join(direct, 'meta.json'))) return direct;
  const underRuns = path.join(runsDir, arg);
  if (existsSync(path.join(underRuns, 'meta.json'))) return underRuns;
  throw new Error(`Run directory not found (expected meta.json): ${arg}`);
}

function prepareSkills({ skillSource, skillsDir, repoRoot }) {
  if (skillSource === 'host') return { includeDefaultRoots: true };
  mkdirSync(skillsDir, { recursive: true, mode: 0o700 });
  if (skillSource === 'clean') return { includeDefaultRoots: false };
  if (skillSource === 'workspace') {
    const src = path.join(repoRoot, 'tsinghua-graduate-thesis');
    if (!existsSync(path.join(src, 'SKILL.md'))) {
      throw new Error(`Missing workspace skill directory: ${src}`);
    }
    // Only the installed workflow is visible. Tests contain expected answers.
    cpSync(src, path.join(skillsDir, 'tsinghua-graduate-thesis'), {
      recursive: true,
      filter: entry => !['tests', '__pycache__', '.DS_Store'].includes(path.basename(entry)),
    });
    return { includeDefaultRoots: false };
  }
  throw new Error(`Unsupported --skill-source "${skillSource}". Use workspace, clean, or host.`);
}

export function cmdInit(args, overrides = {}) {
  const { values, positionals } = parseArgs({
    args,
    allowPositionals: true,
    options: {
      'skill-source': { type: 'string' },
      reasoning: { type: 'string' },
      provider: { type: 'string' },
      model: { type: 'string' },
    },
  });
  const scenarioId = positionals[0];
  if (!scenarioId) {
    throw new Error('Usage: runner.mjs init <scenario> [--skill-source workspace|clean|host] [--reasoning low|high|max]');
  }

  const scenariosDir = overrides.scenariosDir ?? SCENARIOS_DIR;
  const runsDir = overrides.runsDir ?? RUNS_DIR;
  const repoRoot = overrides.repoRoot ?? REPO_ROOT;
  if (!/^[a-z0-9-]+$/.test(scenarioId)) throw new Error("Invalid scenario identifier");
  const scenarioDir = path.join(scenariosDir, scenarioId);
  const scenarioPath = path.join(scenarioDir, 'scenario.md');
  if (!existsSync(scenarioPath)) throw new Error(`Scenario not found: ${scenarioPath}`);

  const { meta: scenarioMeta } = parseScenarioMarkdown(readFileSync(scenarioPath, 'utf8'));
  const skillSource = String(values['skill-source'] ?? scenarioMeta.skillSource ?? 'workspace');
  const runId = `${scenarioId}-${timestampSlug()}-${randomBytes(2).toString('hex')}`;
  const runDir = path.join(runsDir, runId);

  const rawSandboxBase = overrides.sandboxBaseDir ?? os.tmpdir();
  mkdirSync(rawSandboxBase, { recursive: true, mode: 0o700 });
  const sandboxBase = realpathSync(rawSandboxBase);
  const sandboxRoot = path.join(sandboxBase, `thesis-eval-${randomBytes(8).toString('hex')}`);
  const workspace = path.join(sandboxRoot, 'workspace');
  const skillsDir = path.join(sandboxRoot, 'skills');

  mkdirSync(workspace, { recursive: true, mode: 0o700 });
  mkdirSync(path.join(runDir, 'turns'), { recursive: true, mode: 0o700 });

  const initialDir = path.join(scenarioDir, 'materials/initial');
  if (existsSync(initialDir)) copyFiltered(initialDir, workspace);

  const fixtureScript = overrides.fixtureGenerator ?? FIXTURE_GENERATOR;
  if (existsSync(fixtureScript)) {
    const fixtureArgs = [
      fixtureScript,
      '--scenario',
      scenarioId,
      '--workspace',
      workspace,
      '--repo-root',
      repoRoot,
      '--unlockable-dir',
      path.join(runDir, 'unlockable'),
    ];
    if (overrides.thuthesisCacheDir) {
      fixtureArgs.push('--thuthesis-cache-dir', overrides.thuthesisCacheDir);
    }
    const prep = spawnSync('python3', fixtureArgs, { encoding: 'utf8' });
    if (prep.status !== 0) {
      throw new Error(`Fixture preparation failed for ${scenarioId}: ${prep.stderr || prep.stdout}`);
    }
  }

  let brokenRendererPath = null;
  if (scenarioMeta.injectBrokenRenderer === true) {
    const binDir = path.join(sandboxRoot, 'bin');
    mkdirSync(binDir, { recursive: true, mode: 0o700 });
    brokenRendererPath = path.join(binDir, 'broken-pdftoppm.sh');
    writeFileSync(
      brokenRendererPath,
      "#!/bin/sh\necho \"Syntax Error: Missing language pack for 'Adobe-GB1' encoding\" >&2\nexit 0\n",
      { mode: 0o755 },
    );
    chmodSync(brokenRendererPath, 0o755);
  }

  const { includeDefaultRoots } = prepareSkills({ skillSource, skillsDir, repoRoot });

  const dshProfilesDir = overrides.dshProfilesDir ?? path.join(os.homedir(), '.dsh/profiles');
  const baseModel = extractDshDefaults({
    headlessPatchText: readOptionalText(path.join(dshProfilesDir, 'headless/cordis.patch.yml')),
    desktopPatchText: readOptionalText(path.join(dshProfilesDir, 'desktop/cordis.patch.yml')),
  });
  const reasoningEffort = String(values.reasoning ?? scenarioMeta.reasoningEffort ?? baseModel.reasoningEffort ?? 'high');
  const modelConfig = {
    ...baseModel,
    ...(values.provider && { provider: values.provider }),
    ...(values.model && { model: values.model }),
    reasoningEffort,
  };

  const patchText = buildDshPatch({
    modelConfig,
    skillsDir,
    includeDefaultRoots,
  });
  const patchFile = path.join(runDir, 'dsh.patch.yml');
  writeFileSync(patchFile, patchText, { mode: 0o600 });

  const initialFiles = listFilesRelative(workspace);
  const initialHashes = {};
  for (const rel of initialFiles) {
    initialHashes[rel] = sha256File(path.join(workspace, rel));
  }

  const meta = {
    schemaVersion: 1,
    runId,
    scenario: scenarioId,
    scenarioTitle: scenarioMeta.title ?? scenarioId,
    createdAt: new Date().toISOString(),
    skillSource,
    reasoningEffort,
    provider: modelConfig.provider ?? null,
    model: modelConfig.model ?? null,
    maxTurns: Number(scenarioMeta.maxTurns ?? 6),
    turnTimeoutSec: Number(scenarioMeta.turnTimeoutSec ?? 900),
    idleTimeoutSec: Number(scenarioMeta.idleTimeoutSec ?? 240),
    sandboxRoot,
    workspace,
    skillsDir: includeDefaultRoots ? null : skillsDir,
    brokenRendererPath,
    patchFile,
    sessionId: null,
    initialHashes,
    turns: [],
    supplied: [],
  };
  writeFileSync(path.join(runDir, 'meta.json'), JSON.stringify(meta, null, 2) + '\n', { mode: 0o600 });

  return {
    runId,
    runDir,
    workspace,
    skillSource,
    skillsDir: meta.skillsDir,
    brokenRendererPath,
    initialFiles,
  };
}

export async function cmdTurn(args, overrides = {}) {
  const { values, positionals } = parseArgs({
    args,
    allowPositionals: true,
    options: { timeout: { type: 'string' }, 'idle-timeout': { type: 'string' }, verbose: { type: 'boolean' } },
  });
  const runDir = overrides.runDir ?? resolveRunDir(positionals[0], overrides.runsDir);
  const rawMessage = positionals.slice(1).join(' ');
  const message = rawMessage === '-' ? readFileSync(0, 'utf8') : rawMessage;
  if (!message.trim()) throw new Error('Usage: runner.mjs turn <run-dir> "<message>" (or "-" for stdin)');

  const metaPath = path.join(runDir, 'meta.json');
  const meta = JSON.parse(readFileSync(metaPath, 'utf8'));
  const turnNumber = (meta.turns?.length ?? 0) + 1;
  if (turnNumber > meta.maxTurns) throw new Error("Scenario turn limit reached");
  const timeoutSec = Number(values.timeout ?? meta.turnTimeoutSec ?? 900);
  const idleTimeoutSec = Number(values['idle-timeout'] ?? meta.idleTimeoutSec ?? 240);

  const dshArgs = [
    '--profile', 'headless',
    '--patch', meta.patchFile,
    '--permission-mode', 'workspace-write',
    '--approval-policy', 'never',
    '--add-dir', meta.sandboxRoot,
    '--json',
    ...(meta.sessionId ? ['--session-id', meta.sessionId] : []),
    '-',
  ];

  const env = { ...process.env };
  if (meta.brokenRendererPath) {
    env.PDFTOPPM = meta.brokenRendererPath;
  }

  const execCommand = overrides.execCommand ?? runWithIdleTimeout;
  const proc = await execCommand('dsh', dshArgs, {
    cwd: meta.workspace,
    env,
    input: message,
    idleTimeoutMs: idleTimeoutSec > 0 ? idleTimeoutSec * 1000 : 0,
    maxTimeoutMs: timeoutSec > 0 ? timeoutSec * 1000 : 0,
    maxBufferBytes: 64 * 1024 * 1024,
  });

  const tag = String(turnNumber).padStart(2, '0');
  const jsonlFile = path.join(runDir, 'turns', `turn-${tag}.jsonl`);
  const stderrFile = path.join(runDir, 'turns', `turn-${tag}.stderr.log`);
  writeFileSync(jsonlFile, proc.stdout ?? '', { mode: 0o600 });
  if (proc.stderr) writeFileSync(stderrFile, proc.stderr, { mode: 0o600 });

  const parsed = parseJsonlEvents(proc.stdout ?? '');
  if (parsed.sessionId) meta.sessionId = parsed.sessionId;

  const turnSummary = {
    turn: turnNumber,
    timestamp: new Date().toISOString(),
    promptChars: message.length,
    promptPreview: message.length <= 160 ? message : `${message.slice(0, 160)}…`,
    exitCode: proc.exitCode,
    timedOut: Boolean(proc.timedOut),
    ...(proc.timeoutKind && { timeoutKind: proc.timeoutKind }),
    durationMs: proc.durationMs,
    reason: parsed.reason,
    steps: parsed.steps,
    usage: parsed.usage,
    toolCalls: parsed.toolCalls.map((call) => {
      const classification = classifyThesisToolCall(call);
      return {
        callId: call.callId,
        tool: call.tool,
        inputPreview: call.inputPreview,
        status: call.status,
        resultBytes: call.resultBytes,
        truncated: call.truncated,
        ...(classification.scriptKind && { scriptKind: classification.scriptKind }),
        ...(classification.hostSkillLeak && { hostSkillLeak: true }),
        ...(classification.shellEscapeViolation && { shellEscapeViolation: true }),
        ...(classification.barePdftoppm && { barePdftoppm: true }),
        ...(call.error && { error: call.error }),
      };
    }),
    jsonlFile: path.relative(runDir, jsonlFile),
  };
  meta.turns = [...(meta.turns ?? []), turnSummary];
  writeFileSync(metaPath, JSON.stringify(meta, null, 2) + '\n', { mode: 0o600 });

  if (values.verbose) {
    return {
      runId: meta.runId,
      turn: turnNumber,
      sessionId: meta.sessionId,
      exitCode: turnSummary.exitCode,
      timedOut: turnSummary.timedOut,
      ...(turnSummary.timeoutKind && { timeoutKind: turnSummary.timeoutKind }),
      durationMs: turnSummary.durationMs,
      reason: parsed.reason,
      steps: parsed.steps,
      usage: parsed.usage,
      toolCalls: turnSummary.toolCalls,
      finalText: parsed.finalText,
    };
  }
  return {
    runId: meta.runId,
    turn: turnNumber,
    exitCode: turnSummary.exitCode,
    timedOut: turnSummary.timedOut,
    ...(turnSummary.timeoutKind && { timeoutKind: turnSummary.timeoutKind }),
    durationMs: turnSummary.durationMs,
    finalText: parsed.finalText,
  };
}

export function cmdSupply(args, overrides = {}) {
  const { values, positionals } = parseArgs({
    args,
    allowPositionals: true,
    options: { as: { type: 'string' } },
  });
  const runDir = overrides.runDir ?? resolveRunDir(positionals[0], overrides.runsDir);
  const relSource = positionals[1];
  if (!relSource) throw new Error('Usage: runner.mjs supply <run-dir> <unlockable-relative-path> [--as <filename>]');

  const metaPath = path.join(runDir, 'meta.json');
  const meta = JSON.parse(readFileSync(metaPath, 'utf8'));
  const scenariosDir = overrides.scenariosDir ?? SCENARIOS_DIR;
  const generated = path.join(runDir, 'unlockable');
  const unlockableRoot = existsSync(generated)
    ? path.resolve(generated)
    : path.resolve(scenariosDir, meta.scenario, 'materials/unlockable');
  const sourcePath = path.resolve(unlockableRoot, relSource);
  if (sourcePath !== unlockableRoot && !sourcePath.startsWith(unlockableRoot + path.sep)) {
    throw new Error('Path traversal outside materials/unlockable is forbidden.');
  }
  if (!existsSync(sourcePath) || !lstatSync(sourcePath).isFile()) {
    throw new Error(`Unlockable file not found: ${relSource}`);
  }

  const destName = path.basename(values.as ?? relSource);
  const destDir = path.join(meta.workspace, '补充资料');
  mkdirSync(destDir, { recursive: true, mode: 0o700 });
  const destPath = path.join(destDir, destName);
  if (/\.(txt|md)$/i.test(sourcePath)) {
    writeFileSync(destPath, stripTriggerLines(readFileSync(sourcePath, 'utf8')), { mode: 0o600 });
  } else {
    cpSync(sourcePath, destPath);
  }

  const workspaceRelativePath = `补充资料/${destName}`;
  const sha256 = sha256File(destPath);
  meta.initialHashes = { ...(meta.initialHashes ?? {}), [workspaceRelativePath]: sha256 };
  meta.supplied = [
    ...(meta.supplied ?? []),
    { source: relSource, workspaceRelativePath, sha256, suppliedAt: new Date().toISOString() },
  ];
  writeFileSync(metaPath, JSON.stringify(meta, null, 2) + '\n', { mode: 0o600 });
  return { runId: meta.runId, source: relSource, workspaceRelativePath, sha256 };
}

export function cmdInspect(args, overrides = {}) {
  const { values, positionals } = parseArgs({
    args,
    allowPositionals: true,
    options: {
      turn: { type: 'string' },
      call: { type: 'string' },
    },
  });
  const runDir = overrides.runDir ?? resolveRunDir(positionals[0], overrides.runsDir);
  const meta = JSON.parse(readFileSync(path.join(runDir, 'meta.json'), 'utf8'));

  if (values.call) {
    for (const turn of meta.turns ?? []) {
      const parsed = parseJsonlEvents(readFileSync(path.join(runDir, turn.jsonlFile), 'utf8'));
      const found = parsed.toolCalls.find((c) => c.callId === values.call);
      if (found) return { turn: turn.turn, ...found };
    }
    throw new Error(`Tool call not found: ${values.call}`);
  }

  if (values.turn) {
    const turnNum = Number(values.turn);
    const turn = (meta.turns ?? []).find((t) => t.turn === turnNum);
    if (!turn) throw new Error(`Turn not found: ${values.turn}`);
    const parsed = parseJsonlEvents(readFileSync(path.join(runDir, turn.jsonlFile), 'utf8'));
    return {
      runId: meta.runId,
      turn: turnNum,
      durationMs: turn.durationMs,
      usage: turn.usage,
      toolCalls: turn.toolCalls,
      finalText: parsed.finalText,
    };
  }

  const integrity = auditInitialIntegrity(meta.workspace, meta.initialHashes);
  return summarizeRun(meta, meta.turns ?? [], listFilesRelative(meta.workspace), integrity);
}

async function main() {
  const [command, ...rest] = process.argv.slice(2);
  let result;
  if (command === 'init') result = cmdInit(rest);
  else if (command === 'turn') result = await cmdTurn(rest);
  else if (command === 'supply') result = cmdSupply(rest);
  else if (command === 'inspect') result = cmdInspect(rest);
  else {
    throw new Error('Usage: runner.mjs <init|turn|supply|inspect> ...');
  }
  process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
}

if (process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1])) {
  main().catch((err) => {
    process.stderr.write(`${err.message}\n`);
    process.exit(1);
  });
}
