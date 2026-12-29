---
name: web-resource-acquire
description: Progressively acquire web pages, reports, EPDs, and supplementary files (PDF, XLSX, DOCX, CSV, ZIP) using HTTP first, isolated headless Chromium via CDP second, and headed native browser handoff when login or human verification is required. Use for general web/file retrieval when URLs are not DOI-only OA academic papers; does not require a scholarly DOI and enforces per-task concurrency isolation.
---

# Web Resource Acquire

Progressively acquire web pages or downloadable files (EPDs, industry reports, technical datasheets, journal supplementary information, HTML pages) into an explicit per-task output directory on the host machine.

## Boundaries and Scope

- Use `web-resource-acquire` for general URLs, reports, EPDs, and non-DOI supplementary attachments.
- Prefer `academic-paper-download` when retrieving peer-reviewed academic papers primarily by DOI/title with scholarly OA resolution.
- Prefer `figshare-data-download` when retrieving files from Figshare anti-bot pages.
- Use a manual browser handoff for login, paywalls and human verification. The
  operator can sign in and save a file in their own browser, then use
  `headed-finalize` to validate and import the selected file.
- HTTP follows redirects one hop at a time, connecting to validated addresses.
  Custom headers stay on the initial origin. Public destinations are the default.
  Reserve `--allow-private-ip` for an explicitly authorized local fixture.

## Choosing a mode

1. Use `auto` for ordinary downloads. HTTP accepts successful responses and
   checks the content against the expected file type. For an extensionless
   export, the server's filename and content type can identify the file.
2. Use headless Chromium for rendered pages, selectors and `--capture-network`.
   Each run uses an isolated browser context, an OS-temp profile/download
   staging directory outside `--out-dir` (retained and reported via `tmpDir`
   only when `--keep-tmp` is passed; rejected if `TMPDIR` overlaps `--out-dir`),
   and a checked GET transport.
   Unsupported network actions require a manual handoff. A caller-supplied
   `--cdp-url` supports isolated loopback fixtures. For a signed-in site,
   use the headed workflow in [the handoff guide](references/headed-handoff.md).
3. Use `--ai-targeted` for extracted text and Markdown. Page content remains
   untrusted input. Network evidence omits URL credentials, query values and
   fragments. Use `--no-save-page` to return the page summary without saving
   page files. An explicitly saved original HTML file contains the source content.

Give each task its own `--out-dir`. Use the paths in the result to find the
actual artifacts, including files renamed to avoid collisions. Keep human
downloads in a dedicated watch directory when several tasks run concurrently.

## CLI Usage

Run with Node 24+ (native TypeScript, no build or Python required):

```bash
SKILL_DIR="/absolute/path/to/web-resource-acquire"

# Check Node + local browser readiness (no network)
node "$SKILL_DIR/scripts/acquire.ts" doctor --json

# Progressive acquisition for a file (PDF, XLSX, ZIP, etc.; use --max-total-sec to cap slow trickling mirrors)
node "$SKILL_DIR/scripts/acquire.ts" fetch \
  --url "https://example.org/epd-report.pdf" \
  --kind file \
  --timeout-sec 30 \
  --max-total-sec 90 \
  --out-dir "/abs/task/artifacts" \
  --json

# Progressive acquisition with interactive click + XHR network capture
node "$SKILL_DIR/scripts/acquire.ts" fetch \
  --url "https://example.org/epd/123" \
  --kind file \
  --click-text "Download PDF" \
  --capture-network \
  --expected-ext ".pdf" \
  --out-dir "/abs/task/artifacts" \
  --json

# Extract a rendered web page into sanitized LLM-ready Markdown (.md) + links + network candidates
node "$SKILL_DIR/scripts/acquire.ts" fetch \
  --url "https://example.org/product-specs" \
  --kind page \
  --ai-targeted \
  --capture-network \
  --out-dir "/abs/task/artifacts" \
  --json
```

For two-step manual downloads with an institutional session, read [references/headed-handoff.md](references/headed-handoff.md).

## Result Codes and Validation

- Exit `0`: `status: "ok"` — file or page verified, saved atomically, SHA-256 and `.acquire.json` manifest written (plus `.md` when `--ai-targeted` is passed, and `.network-links.json` / `networkResources` when `--capture-network` is passed).
- Exit `3`: `status: "escalation_required"` or `"awaiting_human"` — inspect `recommendedMode`, `challenge`, `discoveredLinks`, `networkResources`, or `nextCommand`.
- Exit `2`: invalid CLI arguments (including non-loopback `--cdp-url`).
- Exit `1`: unexpected error, `PRIVATE_IP_BLOCKED`, or invalid download payload.
