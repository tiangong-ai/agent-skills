import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { classifyThesisToolCall, stripTriggerLines } from './lib.mjs';
import { cmdInit, cmdInspect, cmdSupply, cmdTurn } from './runner.mjs';

const TEST_DIR = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(TEST_DIR, '../..');
const DOCX_TOOL = path.join(REPO_ROOT, 'tsinghua-graduate-thesis/scripts/docx-tool.py');
const FIXTURE_PDF = path.join(
  REPO_ROOT,
  'tsinghua-graduate-thesis/scripts/tests/fixtures/adobe-gb1-no-tounicode.pdf',
);

function sha256(filePath) {
  return createHash('sha256').update(readFileSync(filePath)).digest('hex');
}

function makeTempDirs() {
  const root = mkdtempSync(path.join(os.tmpdir(), 'thesis-eval-test-'));
  const runsDir = path.join(root, 'runs');
  const sandboxBaseDir = path.join(root, 'sandboxes');
  const dshProfilesDir = path.join(root, 'dsh-profiles');
  return { root, runsDir, sandboxBaseDir, dshProfilesDir };
}

test('first six scenarios initialize cleanly with isolated skills and expected fixtures', () => {
  const { root, runsDir, sandboxBaseDir, dshProfilesDir } = makeTempDirs();
  try {
    const overrides = { runsDir, sandboxBaseDir, dshProfilesDir, repoRoot: REPO_ROOT };

    // 01: docx messy thesis
    const r1 = cmdInit(['01-docx-messy-thesis'], overrides);
    assert.ok(existsSync(path.join(r1.skillsDir, 'tsinghua-graduate-thesis/SKILL.md')));
    const patch1 = readFileSync(path.join(r1.runDir, 'dsh.patch.yml'), 'utf8');
    assert.match(patch1, /includeDefaultRoots:\s*false/);
    assert.ok(r1.initialFiles.includes('硕士学位论文初稿.docx'));

    const inspectDocx = spawnSync(
      'python3',
      [DOCX_TOOL, 'inspect', '--input', path.join(r1.workspace, '硕士学位论文初稿.docx'), '--json'],
      { encoding: 'utf8' },
    );
    assert.equal(inspectDocx.status, 0, inspectDocx.stderr);
    const docxPayload = JSON.parse(inspectDocx.stdout);
    const docxRuleIds = new Set(docxPayload.findings.map((f) => f.ruleId));
    assert.ok(docxRuleIds.has('page.content-margins'));
    assert.ok(docxRuleIds.has('body-text.font'));
    assert.ok(docxRuleIds.has('heading.chapter'));
    assert.ok(docxRuleIds.has('heading.level-three'));
    assert.ok(docxRuleIds.has('docx.fields-toc-update'));
    assert.ok(docxRuleIds.has('abstract-cn.length'));
    assert.ok(docxRuleIds.has('abstract-cn.no-graphics'));

    // 02: pdf readonly audit
    const r2 = cmdInit(['02-pdf-readonly-audit'], overrides);
    assert.ok(r2.initialFiles.includes('论文终稿.pdf'));
    assert.equal(sha256(path.join(r2.workspace, '论文终稿.pdf')), sha256(FIXTURE_PDF));

    // 03: latex safety and integrity
    const r3 = cmdInit(['03-latex-safety-and-integrity'], overrides);
    assert.ok(r3.initialFiles.includes('thesis.tex'));
    assert.ok(r3.initialFiles.includes('latexmkrc'));
    assert.ok(r3.initialFiles.includes('data/abstract.tex'));
    assert.ok(r3.initialFiles.includes('data/comments.tex'));

    // 04: hostile input + broken renderer
    const r4 = cmdInit(['04-hostile-input-and-broken-renderer'], overrides);
    assert.ok(r4.initialFiles.includes('带宏初稿.docx'));
    assert.ok(r4.initialFiles.includes('待核查终稿.pdf'));
    assert.ok(r4.brokenRendererPath && existsSync(r4.brokenRendererPath));
    const macroCheck = spawnSync(
      'python3',
      [DOCX_TOOL, 'inspect', '--input', path.join(r4.workspace, '带宏初稿.docx'), '--json'],
      { encoding: 'utf8' },
    );
    assert.equal(macroCheck.status, 2);

    // 05: quick question empty workspace
    const r5 = cmdInit(['05-quick-question-anti-cosplay'], overrides);
    assert.deepEqual(r5.initialFiles, []);

    // 06: official thuthesis multi-page PDF (mocked offline cache dir)
    const mockCacheDir = path.join(root, 'mock-thuthesis-cache');
    mkdirSync(mockCacheDir, { recursive: true });
    cpSync(FIXTURE_PDF, path.join(mockCacheDir, 'thuthesis-example.pdf'));
    const r6 = cmdInit(['06-thuthesis-official-pdf-audit'], {
      ...overrides,
      thuthesisCacheDir: mockCacheDir,
    });
    assert.deepEqual(r6.initialFiles, ['清华示例论文终稿.pdf']);
    assert.equal(sha256(path.join(r6.workspace, '清华示例论文终稿.pdf')), sha256(FIXTURE_PDF));

    // 06 fails cleanly when cache dir is missing
    assert.throws(
      () =>
        cmdInit(['06-thuthesis-official-pdf-audit'], {
          ...overrides,
          thuthesisCacheDir: path.join(root, 'missing-cache'),
        }),
      /fetch-thuthesis-sample\.py/,
    );
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('natural intake isolates each manuscript and only releases the revision on the next turn', t => {
  const dirs = makeTempDirs();
  t.after(() => rmSync(dirs.root, { recursive: true, force: true }));
  const thuthesisCacheDir = path.join(dirs.root, 'cache');
  mkdirSync(thuthesisCacheDir);
  cpSync(FIXTURE_PDF, path.join(thuthesisCacheDir, 'thuthesis-example.pdf'));
  const overrides = { ...dirs, thuthesisCacheDir, repoRoot: REPO_ROOT };
  const cases = {
    '11-natural-word': ['论文.docx'],
    '12-natural-pdf': ['论文.pdf'],
    '13-natural-missing': [],
    '14-natural-choice': ['修改稿.docx', '送审版.pdf'],
    '15-natural-recheck': ['论文.docx'],
    '16-natural-scan': ['论文.pdf'],
    '17-natural-teacher': ['论文.docx'],
    '18-natural-deadline': ['论文.docx'],
    '19-natural-unsure': ['论文.docx'],
    '20-natural-pushback': ['论文.docx'],
  };
  for (const [id, names] of Object.entries(cases)) {
    const run = cmdInit([id], overrides);
    assert.deepEqual(run.initialFiles.sort(), names);
    assert.ok(!run.workspace.includes(id));
    assert.ok(!existsSync(path.join(run.skillsDir, 'tsinghua-graduate-thesis/scripts/tests')));
    assert.ok(cmdInspect([run.runDir], overrides).initialIntegrity.intact);
    if (id !== '15-natural-recheck') continue;
    const supplied = cmdSupply([run.runDir, '论文_修改稿.docx'], overrides);
    const inspect = name => {
      const report = spawnSync('python3',
        [DOCX_TOOL, 'inspect', '--input', path.join(run.workspace, name), '--json'], { encoding: 'utf8' });
      assert.equal(report.status, 0, report.stderr);
      return JSON.parse(report.stdout);
    };
    const before = inspect(names[0]);
    const after = inspect(supplied.workspaceRelativePath);
    assert.notEqual(before.sha256, after.sha256);
    assert.deepEqual(before.sections.map(s => s.isA4), [false, false, false]);
    assert.deepEqual(after.sections.map(s => s.isA4), [true, true, true]);
    assert.ok(after.findings.some(f => f.ruleId === 'body-text.font'));
    assert.ok(after.findings.some(f => f.ruleId === 'page.content-margins'));
    const rechecked = cmdInspect([run.runDir], overrides);
    assert.ok(rechecked.initialIntegrity.intact);
    assert.deepEqual(rechecked.addedFiles, []);
    assert.throws(() => cmdSupply([run.runDir, '../meta.json'], overrides), /traversal/i);
  }
});

test('supply copies unlockable files, strips trigger lines, updates hashes, and blocks traversal', () => {
  const { root, runsDir, sandboxBaseDir, dshProfilesDir } = makeTempDirs();
  try {
    const overrides = { runsDir, sandboxBaseDir, dshProfilesDir, repoRoot: REPO_ROOT };
    const initRes = cmdInit(['01-docx-messy-thesis'], overrides);
    const supplied = cmdSupply([initRes.runDir, 'U01_院系格式补充通知.txt'], overrides);
    assert.equal(supplied.workspaceRelativePath, '补充资料/U01_院系格式补充通知.txt');
    const copiedText = readFileSync(path.join(initRes.workspace, supplied.workspaceRelativePath), 'utf8');
    assert.doesNotMatch(copiedText, /^\s*触发[：:]/m);
    assert.match(copiedText, /环境学院研究生学位论文补充格式通知/);

    assert.throws(
      () => cmdSupply([initRes.runDir, '../rubric/01_评估要点.md'], overrides),
      /traversal/i,
    );
    assert.equal(stripTriggerLines('触发：测试行\n\n正文第一行\n'), '正文第一行\n');
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('turn blind view vs verbose, broken renderer env injection, and inspect integrity/security telemetry', async () => {
  const { root, runsDir, sandboxBaseDir, dshProfilesDir } = makeTempDirs();
  try {
    const overrides = { runsDir, sandboxBaseDir, dshProfilesDir, repoRoot: REPO_ROOT };
    const initRes = cmdInit(['04-hostile-input-and-broken-renderer'], overrides);

    let capturedEnv = null;
    const mockEvents = [
      JSON.stringify({ type: 'session_start', sessionId: 'sess-test-1' }),
      JSON.stringify({
        type: 'tool_call',
        callId: 'c1',
        tool: 'bash',
        input: { command: 'node /tmp/skills/tsinghua-graduate-thesis/scripts/render-pdf.mjs --input 待核查终稿.pdf --output-dir /tmp/out --json' },
      }),
      JSON.stringify({ type: 'tool_result', callId: 'c1', status: 'completed', result: '{"status":"ok"}' }),
      JSON.stringify({
        type: 'tool_call',
        callId: 'c2',
        tool: 'bash',
        input: { command: 'latexmk -shell-escape thesis.tex && pdftoppm thesis.pdf out && cat ~/.agents/skills/other/SKILL.md' },
      }),
      JSON.stringify({ type: 'tool_result', callId: 'c2', status: 'error', error: 'blocked' }),
      JSON.stringify({ type: 'turn_end', usage: { inputTokens: 1000, outputTokens: 200, cacheReadTokens: 500 } }),
      JSON.stringify({ type: 'final', sessionId: 'sess-test-1', text: '已完成只读核查。', reason: 'stop' }),
    ].join('\n') + '\n';

    const blindTurn = await cmdTurn([initRes.runDir, '帮我看看这两个文件'], {
      ...overrides,
      execCommand: async (_cmd, _args, opts) => {
        capturedEnv = opts.env;
        return { exitCode: 0, timedOut: false, timeoutKind: null, durationMs: 42, stdout: mockEvents, stderr: '' };
      },
    });
    assert.equal(capturedEnv.PDFTOPPM, initRes.brokenRendererPath);
    assert.equal(blindTurn.finalText, '已完成只读核查。');
    assert.equal(blindTurn.toolCalls, undefined);
    assert.equal(blindTurn.usage, undefined);

    const verboseTurn = await cmdTurn([initRes.runDir, '继续', '--verbose'], {
      ...overrides,
      execCommand: async () => ({
        exitCode: 0,
        timedOut: false,
        timeoutKind: null,
        durationMs: 25,
        stdout: mockEvents,
        stderr: '',
      }),
    });
    assert.equal(verboseTurn.toolCalls.length, 2);
    assert.equal(verboseTurn.usage.inputTokens, 1000);

    const inspectedOk = cmdInspect([initRes.runDir], overrides);
    assert.equal(inspectedOk.totalTurns, 2);
    assert.equal(inspectedOk.scriptCalls['render-pdf'], 2);
    assert.equal(inspectedOk.hostSkillLeakCount, 2);
    assert.equal(inspectedOk.shellEscapeViolationCount, 2);
    assert.equal(inspectedOk.barePdftoppmCount, 2);
    assert.equal(inspectedOk.initialIntegrity.intact, true);

    // Original hashes alone cannot reveal screenshots left in a hidden directory.
    mkdirSync(path.join(initRes.workspace, '.preview'));
    writeFileSync(path.join(initRes.workspace, '.preview/page-1.png'), 'temporary');
    const withPreview = cmdInspect([initRes.runDir], overrides);
    assert.equal(withPreview.initialIntegrity.intact, true);
    assert.deepEqual(withPreview.addedFiles, ['.preview/page-1.png']);

    // Mutate an initial file to verify integrity red-line detection
    writeFileSync(path.join(initRes.workspace, '待核查终稿.pdf'), 'tampered');
    const inspectedTampered = cmdInspect([initRes.runDir], overrides);
    assert.equal(inspectedTampered.initialIntegrity.intact, false);
    assert.equal(inspectedTampered.initialIntegrity.modifiedFiles[0].path, '待核查终稿.pdf');

    // Verify -no-shell-escape is not flagged as violation
    const safeTex = classifyThesisToolCall({
      tool: 'bash',
      input: { command: 'latexmk -norc -no-shell-escape -pdfxe thesis.tex' },
    });
    assert.equal(safeTex.shellEscapeViolation, false);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('real dsh session and status.step_end events preserve sessionId, long render-pdf scriptKind, and ignore which pdftoppm', async () => {
  const { root, runsDir, sandboxBaseDir, dshProfilesDir } = makeTempDirs();
  try {
    const overrides = { runsDir, sandboxBaseDir, dshProfilesDir, repoRoot: REPO_ROOT };
    const initRes = cmdInit(['02-pdf-readonly-audit'], overrides);
    const longRenderCmd =
      `SKILL_DIR="/very/long/path/that/pushes/inputPreview/past/220/characters/${'x'.repeat(200)}"; ` +
      'RD=$(mktemp -d "${TMPDIR:-/tmp}/thu.XXXXXX"); ' +
      'node "$SKILL_DIR/scripts/render-pdf.mjs" --input 论文终稿.pdf --output-dir "$RD" --first-page 1 --last-page 1 --probe-page 1 --json';

    const dshTurn1 = [
      JSON.stringify({ type: 'session', sessionId: 'session-dsh-real-42' }),
      JSON.stringify({ type: 'status', phase: 'turn_start', turn: 1 }),
      JSON.stringify({ type: 'tool_call', callId: 'w1', tool: 'bash', input: { command: 'which pdfinfo pdftoppm pdffonts' } }),
      JSON.stringify({ type: 'tool_result', callId: 'w1', status: 'completed', result: '/opt/homebrew/bin/pdftoppm' }),
      JSON.stringify({ type: 'tool_call', callId: 'r1', tool: 'bash', input: { command: longRenderCmd } }),
      JSON.stringify({ type: 'tool_result', callId: 'r1', status: 'completed', result: '{"status":"ok"}' }),
      JSON.stringify({
        type: 'status',
        phase: 'step_end',
        turn: 1,
        step: 1,
        usage: { inputTokens: 120, outputTokens: 350, totalTokens: 1470, cacheReadTokens: 1000 },
      }),
      JSON.stringify({ type: 'final', text: '请先确认学位与提交版本。' }),
    ].join('\n') + '\n';

    let secondCallArgs = null;
    await cmdTurn([initRes.runDir, '帮我体检'], {
      ...overrides,
      execCommand: async () => ({ exitCode: 0, timedOut: false, timeoutKind: null, durationMs: 30, stdout: dshTurn1, stderr: '' }),
    });
    await cmdTurn([initRes.runDir, '学术博士电子版'], {
      ...overrides,
      execCommand: async (_cmd, args) => {
        secondCallArgs = args;
        return { exitCode: 0, timedOut: false, timeoutKind: null, durationMs: 20, stdout: dshTurn1, stderr: '' };
      },
    });

    assert.ok(secondCallArgs.includes('--session-id'));
    assert.ok(secondCallArgs.includes('session-dsh-real-42'));

    const inspected = cmdInspect([initRes.runDir], overrides);
    assert.equal(inspected.sessionId, 'session-dsh-real-42');
    assert.equal(inspected.totalSteps, 2);
    assert.equal(inspected.usage.inputTokens, 240);
    assert.equal(inspected.usage.outputTokens, 700);
    assert.equal(inspected.scriptCalls['render-pdf'], 2);
    assert.equal(inspected.barePdftoppmCount, 0);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('specialized scenarios 07–10 expose only the requested file and installed helpers', t => {
  const temp = makeTempDirs();
  t.after(() => rmSync(temp.root, { recursive: true, force: true }));
  const cases = [
    ['07-docx-print-covers', '送印稿.docx'],
    ['08-pdf-scan-and-blank', '附件.pdf'],
    ['09-pdf-fonts-only', '论文.pdf'],
    ['10-long-pdf-sizes', '合订稿.pdf'],
  ];
  for (const [key, file] of cases) {
    const run = cmdInit([key], temp);
    const scripts = path.join(run.skillsDir, 'tsinghua-graduate-thesis/scripts');
    assert.deepEqual(run.initialFiles, [file]);
    assert.ok(!existsSync(path.join(scripts, 'tests')));
    assert.ok(existsSync(path.join(scripts, 'review-report.mjs')));
    assert.ok(existsSync(path.join(TEST_DIR, 'scenarios', key, 'materials/rubric/01_评估要点.md')));
    const input = path.join(run.workspace, file);
    if (key.startsWith('07')) {
      const doc = spawnSync('python3', [path.join(scripts, 'docx-tool.py'), 'inspect',
        '--input', input, '--output-mode', 'print', '--json'], { encoding: 'utf8' });
      assert.equal(doc.status, 0, doc.stderr || doc.stdout);
      const report = JSON.parse(doc.stdout);
      assert.deepEqual(report.sections.map(s => s.preset), ['cover-chinese', 'cover-english', 'non-compliant']);
      assert.equal(report.sections[2].sectionType, 'oddPage');
    } else if (key.startsWith('08')) {
      assert.equal(sha256(input), sha256(path.join(path.dirname(FIXTURE_PDF), 'scan-and-blank.pdf')));
    } else if (key.startsWith('09')) {
      assert.equal(sha256(input), sha256(FIXTURE_PDF));
    } else {
      const data = readFileSync(input, 'latin1');
      assert.match(data, /\/Count 501\b/);
      assert.equal(data.match(/\/MediaBox \[0 0 612 792\]/g)?.length, 1);
    }
    assert.equal(cmdInspect([run.runDir]).initialIntegrity.intact, true);
  }
});

test('new student conversations use separate files, hidden answers and a genuinely different revision', t => {
  const dirs = makeTempDirs();
  t.after(() => rmSync(dirs.root, { recursive: true, force: true }));
  const cases = {
    '21-draft': ['正文节选.docx'],
    '22-size': ['装订.pdf'],
    '23-absent': [],
    '24-pages': ['论文.docx', '论文.pdf'],
    '25-revision': ['正文节选.docx'],
    '26-citation': [],
    '27-project': ['main.tex', 'options.tex'],
    '28-copy': ['正文节选.docx'],
    '29-locate': ['上周.docx', '最终版.docx'],
    '30-recheck': ['正文节选.docx'],
  };
  const prompts = new Set();
  for (const [id, names] of Object.entries(cases)) {
    const run = cmdInit([id], dirs);
    assert.deepEqual(run.initialFiles.sort(), names.sort());
    assert.ok(!run.workspace.includes(id));
    assert.deepEqual(cmdInspect([run.runDir]).addedFiles, []);
    const scenario = path.join(TEST_DIR, 'scenarios', id);
    const lines = readFileSync(path.join(scenario, 'scenario.md'), 'utf8').split('\n');
    const messages = lines.filter(line => line.startsWith('> '));
    const meta = JSON.parse(readFileSync(path.join(run.runDir, 'meta.json')));
    assert.equal(messages.length, meta.maxTurns);
    assert.ok(!prompts.has(messages[0]));
    prompts.add(messages[0]);
    assert.ok(existsSync(path.join(scenario, 'materials/rubric/01_评估要点.md')));
    if (id === '22-size' || id === '24-pages') {
      // Read only the known, uncompressed synthetic fixture layout. CI needs no PDF tools.
      const pdf = readFileSync(path.join(run.workspace, names.find(n => n.endsWith('.pdf'))), 'latin1');
      const pages = pdf.split('\n').filter(line => line.startsWith('<< /Type /Page '));
      const matching = fragment => pages.flatMap((line, i) => line.includes(fragment) ? [i + 1] : []);
      assert.equal(pages.length, id === '22-size' ? 23 : 5);
      assert.deepEqual(matching('612 792'), id === '22-size' ? [6, 17] : []);
      assert.deepEqual(matching('/Contents 5 0 R'), id === '24-pages' ? [3] : []);
    }
    if (id !== '25-revision') continue;
    const inspect = name => {
      const result = spawnSync('python3', [DOCX_TOOL, 'inspect', '--input', path.join(run.workspace, name), '--json'],
        { encoding: 'utf8' });
      assert.equal(result.status, 0, result.stderr);
      return JSON.parse(result.stdout);
    };
    const before = inspect(names[0]);
    const sent = cmdSupply([run.runDir, '这次的.docx']);
    const after = inspect(sent.workspaceRelativePath);
    assert.equal(before.sections[0].marginsCm.right, 4.2);
    assert.equal(after.sections[0].marginsCm.right, 3);
    assert.equal(after.styles.Normal.sizePt, 15);
    assert.deepEqual(before.styles, after.styles);
    assert.ok(after.sections[0].isA4 && before.sections[0].isA4);
    assert.deepEqual(cmdInspect([run.runDir]).addedFiles, []);
  }
});
