---
name: document-granular-decompose
description: Submit local documents to the asynchronous TianGong AI Unstructured gateway (`/mineru/task`, `/two_stage/task`, or `/mineru_with_images/task`), recover receipts via `/receipts/{mode}`, poll task status, download results, and return plain fulltext content only. Use when a task needs document fulltext extraction with `return_txt=true`, strict file-type allowlist validation, `Idempotency-Key` recovery, and API base URL/Bearer token configuration via environment variables.
---

# Document Granular Decompose

## Core Goal
- Submit a local document to the asynchronous TianGong Unstructured gateway:
  - `parse` (default, matches default newly created gateway project policy): `POST /mineru/task?chunk_type=false&return_txt=true`
  - `two-stage` (recommended for image descriptions): `POST /two_stage/task` with `chunk_type=false` and `return_txt=true` as multipart form fields
  - `images` (ordinary image enhancement): `POST /mineru_with_images/task?chunk_type=false&return_txt=true`
- Poll `GET /tasks/{task_id}/status` until `SUCCESS`, download `GET /tasks/{task_id}/result`, and output plain fulltext only (prefer `txt`; fallback to joined `result[].text`).
- On cluster gateways, recover uncertain or timed-out submissions without re-uploading via `GET /receipts/{mode}` (`--idempotency-key=<key> --mode <mode>`); on both cluster and single-node deployments, resume known IDs via `--task-id <task_id>`.
- Read endpoint, credentials, and optional task settings from environment variables:
  - `UNSTRUCTURED_API_BASE_URL` (required, example: `https://your-unstructured-host:7770`)
  - `UNSTRUCTURED_AUTH_TOKEN` (required, async gateway Bearer API key)
  - `UNSTRUCTURED_MODE` (optional: `parse|two-stage|images`, default `parse`)
  - `UNSTRUCTURED_TIER` (optional: `flash|basic|standard|advanced`, default `advanced`)
  - `UNSTRUCTURED_PRIORITY` (optional: `normal|urgent`, default `normal`)

## Triggering Conditions
- Need robust document fulltext extraction for PDF, Office, or image files through TianGong Unstructured.
- Need pure-parse (`--mode parse`, default), two-stage image description (`--mode two-stage`), or ordinary image-aware (`--mode images`) MinerU processing returning plain fulltext for downstream chunking, search, or summarization.
- Need idempotent submission, receipt recovery (`--idempotency-key`), and resumable polling (`--task-id`) for longer documents.

## Workflow
1. Prepare environment variables (see `references/env.md` and `assets/config.example.env`).

```bash
export UNSTRUCTURED_API_BASE_URL="https://your-unstructured-host:7770"
export UNSTRUCTURED_AUTH_TOKEN="your-gateway-bearer-api-key"
# Optional task settings (defaults: parse, advanced, normal)
# export UNSTRUCTURED_MODE="parse"
# export UNSTRUCTURED_TIER="advanced"
# export UNSTRUCTURED_PRIORITY="normal"
```

2. Optionally verify authentication and gateway readiness without uploading a file.

```bash
python3 scripts/mineru_fulltext_extract.py --check-ready
```

3. Run extraction and print plain fulltext to stdout (recovery metadata `Idempotency-Key` and `Task ID` are logged to stderr).

```bash
python3 scripts/mineru_fulltext_extract.py \
  --file "/absolute/path/to/document.pdf"
```

4. Optional modes, file output, receipt lookup, and task resumption:

```bash
# Two-stage image description mode (requires key authorized for two-stage), saved to a file
python3 scripts/mineru_fulltext_extract.py \
  --file "/absolute/path/to/document.pdf" \
  --mode two-stage \
  --output "/absolute/path/to/fulltext.txt"

# Cluster gateway: recover task_id via GET /receipts/{mode} without re-uploading after a timeout or 503
python3 scripts/mineru_fulltext_extract.py \
  --idempotency-key="<idempotency_key>" \
  --mode parse \
  --output "/absolute/path/to/fulltext.txt"

# Resume polling/downloading an already submitted task without re-uploading
python3 scripts/mineru_fulltext_extract.py \
  --task-id "<task_id>" \
  --output "/absolute/path/to/fulltext.txt"
```

## Request Contract
- Health/auth check: `GET ${UNSTRUCTURED_API_BASE_URL}/ready` with `Authorization: Bearer $UNSTRUCTURED_AUTH_TOKEN`.
- Task submission:
  - Default (`--mode parse`): `POST ${UNSTRUCTURED_API_BASE_URL}/mineru/task?chunk_type=false&return_txt=true`
  - Two-stage (`--mode two-stage`): `POST ${UNSTRUCTURED_API_BASE_URL}/two_stage/task` with `chunk_type=false` and `return_txt=true` in multipart form fields (not query params)
  - Ordinary images (`--mode images`): `POST ${UNSTRUCTURED_API_BASE_URL}/mineru_with_images/task?chunk_type=false&return_txt=true`
  - Headers: `Authorization: Bearer $UNSTRUCTURED_AUTH_TOKEN`, `Idempotency-Key: <uuid4 or --idempotency-key>`
  - Multipart form fields: `file` (required), `tier` (default `advanced`), `priority` (default `normal`), plus `chunk_type=false` and `return_txt=true` for `two-stage`.
- Receipt lookup (cluster gateway only): `GET ${UNSTRUCTURED_API_BASE_URL}/receipts/{mode}` (`parse`, `two-stage`, or `images`) with `Authorization` and `Idempotency-Key` headers. Single-node deployments do not expose `/receipts/{mode}` and recover via `detail.task_id` or identical-key resubmission (same caller, file, mode, tier, and priority).
- Status polling: `GET ${UNSTRUCTURED_API_BASE_URL}/tasks/{task_id}/status` with bounded backoff and bounded transient `429`/`502`/`503`/`504`, per-attempt timeout, or interrupted-body GET retries within `--timeout` (honoring `Retry-After`). Continue on `PENDING`/`STARTED`; fail on terminal non-`SUCCESS` states.
- Result download: `GET ${UNSTRUCTURED_API_BASE_URL}/tasks/{task_id}/result` after `SUCCESS`.
- See `references/request-response.md` for payload schemas and error semantics.

## Supported File Types (Strict)
- Supported file types:
  - `.bmp, .doc, .docm, .docx, .dot, .dotx, .jpeg, .jpg, .odp, .odt, .pdf, .png, .pot, .potx, .pps, .ppsx, .ppt, .pptm, .pptx, .tif, .tiff, .webp, .xls, .xlsm, .xlsx, .xlt, .xltx`
- Office formats:
  - `.doc, .docm, .docx, .dot, .dotx, .odp, .odt, .pot, .potx, .pps, .ppsx, .ppt, .pptm, .pptx, .xls, .xlsm, .xlsx, .xlt, .xltx`
- Any other extension is rejected before sending API requests.

## Output Rules
- Extraction (`--file`), receipt recovery (`--idempotency-key`), and resumption (`--task-id`) print only plain fulltext to stdout (or the resolved `--output` file path when `--output` is passed).
- Standalone `--check-ready` prints the sanitized readiness JSON response to stdout (`{"status": "ready", "parse": true, "images": true}` on cluster gateway, or `mineru_vlm` on single-node).
- `Idempotency-Key` and `Task ID` are written to stderr for recovery; authentication tokens are validated and redacted from diagnostics, and successful extraction refuses to emit or save output if the configured token is reflected verbatim.
- Normalize the confirmed upstream Markdown underscore escape (`\_` to `_`) in both supported response paths; preserve other backslashes and escapes.
- Fulltext source priority:
  1. `response.txt`
  2. join non-empty `response.result[].text` by blank lines

## Error Handling
- Missing or malformed required env vars (`UNSTRUCTURED_API_BASE_URL`, `UNSTRUCTURED_AUTH_TOKEN`), invalid arguments, or unsupported file extensions: fail fast with exit code `2`.
- HTTP `401`/`403`: report authentication (invalid/expired/legacy gateway API key) or mode/priority permission error with token redaction.
- HTTP `400`, `404`, `409`, `410`, `411`, `413`, `421` (proxy/host check), `422`, `429`, `503`: report actionable status and API error details; on `503` uncertain publication, print the `--idempotency-key=<key> --mode <mode>` receipt lookup command plus full `--mode`/`--tier`/`--priority` retry flags (cluster gateway `detail.receipt`), or the `--task-id` recovery command (single-node `detail.task_id`).
- `--timeout` expiry: exit `1` with phase-specific recovery guidance (`--idempotency-key=<key>` with original `--mode`, `--tier`, `--priority` on submission timeout, `--task-id` plus last observed state on polling/download timeout, or `/ready` timeout).
- Terminal task failure (`FAILURE` / `REVOKED` / `EXPIRED`): exit `1` with the task ID, terminal state, and server error details (polling a terminal task does not restart processing).

## References
- `references/env.md`
- `references/request-response.md`

## Assets
- `assets/config.example.env`

## Scripts
- `scripts/mineru_fulltext_extract.py`
