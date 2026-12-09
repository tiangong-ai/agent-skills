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

## Dedicated Isolated Research Browser + Loopback `--cdp-url` (For Batch Authorized Access)

When downloading multiple files under one campus/institutional session without exposing or touching the user's daily personal Chrome profile:

1. Let the user launch a dedicated Chrome instance with a non-default `--user-data-dir` and loopback `--remote-debugging-port` and log in once:

```bash
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --user-data-dir="$HOME/.cache/web-resource-acquire-research" \
  --remote-debugging-port=9222
```

2. Point batch `fetch` calls at `--cdp-url http://127.0.0.1:9222` (only `127.0.0.1`, `localhost`, or `[::1]` endpoints are accepted; non-loopback endpoints are rejected). `acquire.ts` opens a new tab inside that session, saves the verified file with `accessBasis: "user_authorized_browser"`, resets download behavior, and closes only the tab it created while leaving existing user tabs and the browser open.

If you only want to launch a dedicated isolated profile for manual downloads without CDP attachment, pass `--profile-dir /abs/dedicated-profile` to `headed-prepare` or `--mode headed` (system default Chrome profile directories are refused automatically).
