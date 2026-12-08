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

2. Wait for the user to complete verification and trigger the download in their native browser.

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

## Dedicated Isolated Profile (Optional)

If a dedicated non-default headed profile is explicitly desired instead of the user's main Chrome session, pass `--profile-dir /abs/dedicated-profile`. System default Chrome profile directories are rejected automatically.
