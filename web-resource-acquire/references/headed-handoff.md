# Native Headed Browser Handoff

Use headed mode when HTTP and isolated headless Chromium cannot reach the resource because the site requires institutional IP access (such as campus/library access), interactive login/SSO, or human verification (CAPTCHA/Turnstile).

## Safety Invariants

- Never read, export, or request Chrome cookies, passwords, session tokens, or storage state.
- Never attempt to solve or bypass CAPTCHAs, Turnstile, paywalls, or authentication checks.
- Do not scan `~/Downloads` heuristically for the newest file. Bind downloads via a pre-download directory snapshot (`headed-prepare`) or an explicit `--file` path (`headed-finalize`).

## Two-Step Non-Blocking Handoff (Recommended for Batch Work)

1. Capture a snapshot of the browser download folder (`~/Downloads` by default) and open the URL in the user's running Chrome session:

```bash
node "$SKILL_DIR/scripts/acquire.ts" headed-prepare \
  --url "https://publisher.example/supplements" \
  --out-dir "/abs/task/artifacts" \
  --expected-filename "table_s1.xlsx" \
  --open \
  --notify \
  --json
```

2. Wait for the user to sign in inside their browser and **manually click Download / Save into `~/Downloads`** (note: Chrome isolates the user's personal profile from the agent, so signing in inside personal Chrome does not give the agent click control over personal tabs).

3. Finalize the download using the exact snapshot (or explicit `--file` path). `headed-finalize` rejects symlinks, partial `.crdownload`/`.part`/`.tmp` files, pre-snapshot files, ambiguous multi-file matches, and HTML pages masquerading as documents:

```bash
node "$SKILL_DIR/scripts/acquire.ts" headed-finalize \
  --out-dir "/abs/task/artifacts" \
  --snapshot "/abs/task/artifacts/headed-snapshot-<runId>.json" \
  --expected-filename "table_s1.xlsx" \
  --expected-ext ".xlsx" \
  --parent-doi "10.1021/example" \
  --source-url "https://publisher.example/supplements" \
  --json
```

## Single-Command Interactive Wait

For a single interactive wait (blocks until `--wait-timeout-sec` expires or one stable new file appears):

```bash
node "$SKILL_DIR/scripts/acquire.ts" fetch \
  --url "https://publisher.example/report.pdf" \
  --mode headed \
  --kind file \
  --expected-ext ".pdf" \
  --notify \
  --out-dir "/abs/task/artifacts" \
  --json
```

## Authenticated sites and local CDP fixtures

For authenticated websites, use the manual prepare/finalize workflow above.
It lets the operator choose the document in their existing session. A separate
`--profile-dir` can also be used for a dedicated manual browser.

`--cdp-url` accepts an explicit loopback test fixture with `--allow-private-ip`.
The tool creates a fresh browser context with its own download directory and
disposes that context at the end. The fixture context starts without the
existing browser's cookies or tabs. A production request for a shared session
returns a headed handoff. If the original URL had a query string, supply it
again from its original source when the handoff requests it.
