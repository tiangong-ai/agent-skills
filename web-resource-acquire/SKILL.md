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
- Do not bypass CAPTCHAs, Turnstile, paywalls, or login walls. When a challenge or authentication gate is detected, stop and hand off cleanly to headed native browser mode (or attach to an explicitly user-authorized dedicated research browser via loopback `--cdp-url`).
- **SSRF guardrail (default on)**: private, loopback, link-local, metadata, and reserved IPs/hostnames (including DNS targets and redirect hops) are blocked by default (`PRIVATE_IP_BLOCKED`). Pass `--allow-private-ip` only when testing local fixtures intentionally.

## Progressive Principles

Use the lightest tier that succeeds for the target URL, or choose a specific `--mode` directly when already known:

1. **HTTP first (`http`)**: Direct native `fetch` with per-hop SSRF validation, byte-level format verification (PDF `%PDF-` + `%%EOF`, OOXML/ZIP, OLE2, images, text/HTML), and automatic rejection of HTML landing/login pages masquerading as documents.
2. **Isolated headless Chromium or user-authorized CDP (`headless` / `--cdp-url`)**: Launches local Chrome/Chromium on `--remote-debugging-port=0` with a per-run temporary profile and download staging directory via native CDP — or attaches via loopback `--cdp-url` to a dedicated user-authorized Chrome session, creating and closing only its own tab. Supports `--wait-selector`, `--click-selector`, `--click-text`, `--ai-targeted` (prompt-injection & hidden-DOM stripping + clean `.md`), and `--capture-network` (XHR/API attachment candidate sniffing).
3. **Headed native browser (`headed`)**: Opens the URL in the user's native browser (preserving institutional IP / logged-in sessions without reading cookies or passwords) or a dedicated profile (`--profile-dir`). Users sign in and manually click Download/Save into `~/Downloads`, then `headed-finalize` binds the exact file via snapshot diff or `--file` and writes a SHA-256 manifest.

In `--mode auto` (default), `acquire.ts` checks SSRF policy, tries `http`, escalates to `headless` when JS rendering, interaction, or a 403/interstitial blocks HTTP (or attaches immediately when `--cdp-url` is provided), and returns structured `escalation_required` (exit code `3`) with `recommendedMode: "headed"` and `nextCommand` if login/CAPTCHA/manual verification is needed (or waits interactively when `--allow-headed` is passed).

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

For two-step non-blocking, batch institutional-IP downloads (`headed-prepare` / `headed-finalize`), or attaching to a dedicated user-authorized Chrome session (`--cdp-url`), read [references/headed-handoff.md](references/headed-handoff.md).

## Result Codes and Validation

- Exit `0`: `status: "ok"` — file or page verified, saved atomically, SHA-256 and `.acquire.json` manifest written (plus `.md` when `--ai-targeted` is passed, and `.network-links.json` / `networkResources` when `--capture-network` is passed).
- Exit `3`: `status: "escalation_required"` or `"awaiting_human"` — inspect `recommendedMode`, `challenge`, `discoveredLinks`, `networkResources`, or `nextCommand`.
- Exit `2`: invalid CLI arguments (including non-loopback `--cdp-url`).
- Exit `1`: unexpected error, `PRIVATE_IP_BLOCKED`, or invalid download payload.
