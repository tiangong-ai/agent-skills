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
- Do not bypass CAPTCHAs, Turnstile, paywalls, or login walls. When a challenge or authentication gate is detected, stop and hand off cleanly to headed native browser mode.

## Progressive Principles

Use the lightest tier that succeeds for the target URL, or choose a specific `--mode` directly when already known:

1. **HTTP first (`http`)**: Direct native `fetch` with byte-level format verification (PDF `%PDF-` + `%%EOF`, OOXML/ZIP, OLE2, images, text/HTML) and automatic rejection of HTML landing/login pages masquerading as documents.
2. **Isolated headless Chromium (`headless`)**: Launches local Chrome/Chromium on `--remote-debugging-port=0` with a per-run temporary profile and download staging directory via native CDP. Supports `--wait-selector`, `--click-selector`, and `--click-text`.
3. **Headed native browser (`headed`)**: Opens the URL in the user's native browser (preserving institutional IP / logged-in sessions without reading cookies or passwords) or a dedicated profile, binds exact downloads via snapshot diff or `--file`, and validates file bytes + SHA-256 manifest.

In `--mode auto` (default), `acquire.ts` tries `http`, escalates to `headless` when JS rendering, interaction, or a 403/interstitial blocks HTTP, and returns structured `escalation_required` (exit code `3`) with `recommendedMode: "headed"` and `nextCommand` if login/CAPTCHA/manual verification is needed (or waits interactively when `--allow-headed` is passed).

## Concurrency Safety

- Always pass a task-unique `--out-dir <abs-dir>` (and optional `--log-file <abs-path>`).
- Never rely on shared temp paths or scan `~/Downloads` blindly for newest files.
- Every run creates an isolated `.acquire-tmp-<runId>` directory (cleaned up on exit) and writes collision-free files plus a `.acquire.json` provenance manifest.

## CLI Usage

Run with Node 24+ (native TypeScript, no build or Python required):

```bash
SKILL_DIR="/absolute/path/to/web-resource-acquire"

# Check Node + local browser readiness (no network)
node "$SKILL_DIR/scripts/acquire.ts" doctor --json

# Progressive acquisition for a file (PDF, XLSX, ZIP, etc.)
node "$SKILL_DIR/scripts/acquire.ts" fetch \
  --url "https://example.org/epd-report.pdf" \
  --kind file \
  --out-dir "/abs/task/artifacts" \
  --json

# Progressive acquisition with interactive button click in headless mode
node "$SKILL_DIR/scripts/acquire.ts" fetch \
  --url "https://example.org/epd/123" \
  --kind file \
  --click-text "Download PDF" \
  --expected-ext ".pdf" \
  --out-dir "/abs/task/artifacts" \
  --json

# Extract a rendered web page (saves .html, .txt, .links.json + manifest)
node "$SKILL_DIR/scripts/acquire.ts" fetch \
  --url "https://example.org/product-specs" \
  --kind page \
  --out-dir "/abs/task/artifacts" \
  --json
```

For two-step non-blocking or batch institutional-IP downloads (`headed-prepare` and `headed-finalize`), read [references/headed-handoff.md](references/headed-handoff.md).

## Result Codes and Validation

- Exit `0`: `status: "ok"` — file or page verified, saved atomically, SHA-256 and `.acquire.json` manifest written.
- Exit `3`: `status: "escalation_required"` or `"awaiting_human"` — inspect `recommendedMode`, `challenge`, `discoveredLinks`, or `nextCommand`.
- Exit `2`: invalid CLI arguments.
- Exit `1`: unexpected error or invalid download payload.
