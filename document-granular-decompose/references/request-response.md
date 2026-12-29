# Asynchronous TianGong Unstructured Task API Contract

## Readiness / Authentication Check

- `GET ${UNSTRUCTURED_API_BASE_URL}/ready`
- Header: `Authorization: Bearer $UNSTRUCTURED_AUTH_TOKEN`
- `200`: gateway ready (`{"status": "ready", "parse": true, "images": true}` on cluster gateway, or `{"status": "ready", "mineru_vlm": ...}` on single-node).
- `401`/`403`: invalid, expired, or unauthorized gateway API key.
- `503`: service not ready.

## Task Submission

| Mode | POST Endpoint | `chunk_type` & `return_txt` Placement | Receipt Endpoint |
| --- | --- | --- | --- |
| `parse` (default) | `POST /mineru/task?chunk_type=false&return_txt=true` | URL query parameters | `GET /receipts/parse` |
| `two-stage` (recommended for image descriptions) | `POST /two_stage/task` | Multipart form fields (`chunk_type=false`, `return_txt=true`) | `GET /receipts/two-stage` |
| `images` (ordinary image enhancement) | `POST /mineru_with_images/task?chunk_type=false&return_txt=true` | URL query parameters | `GET /receipts/images` |

- On cluster gateways, permissions are project-scoped: newly created gateway projects default to `parse` + `normal` priority (additional keys created for a project inherit that project's policy); `two-stage`, `images`, and `urgent` require explicit project policy grants. Single-node deployments use separately configured Bearer authentication without cluster project-policy middleware.
- Note the path punctuation: submit uses underscore `/two_stage/task`, while cluster receipt lookup uses hyphen `/receipts/two-stage`.
- Headers:
  - `Authorization: Bearer $UNSTRUCTURED_AUTH_TOKEN`
  - `Idempotency-Key: <1..200 printable non-space ASCII chars; auto-generated UUID4 if omitted>`
  - `Content-Length` (automatically sent for buffered multipart body; cluster gateways enforce explicit `Content-Length` on `/task` uploads and return `411` if absent)
- Multipart form fields:
  - `file` (required)
  - `tier` (`flash`, `basic`, `standard`, or `advanced`; default `advanced`, env `UNSTRUCTURED_TIER`)
  - `priority` (`normal` or `urgent`; default `normal`, env `UNSTRUCTURED_PRIORITY`)
  - `chunk_type=false`, `return_txt=true` (form fields for `two-stage` only; URL query parameters for `parse` and `images`)
- Supported file types only (27 extensions matching gateway `ACCEPTED_EXTENSIONS`):
  - `.bmp, .doc, .docm, .docx, .dot, .dotx, .jpeg, .jpg, .odp, .odt, .pdf, .png, .pot, .potx, .pps, .ppsx, .ppt, .pptm, .pptx, .tif, .tiff, .webp, .xls, .xlsm, .xlsx, .xlt, .xltx`
- Supported Office formats:
  - `.doc, .docm, .docx, .dot, .dotx, .odp, .odt, .pot, .potx, .pps, .ppsx, .ppt, .pptm, .pptx, .xls, .xlsm, .xlsx, .xlt, .xltx`
- Unsupported extensions are rejected locally before any network request.

Submission response shape:

```json
{
  "task_id": "11111111-2222-3333-4444-555555555555",
  "state": "PENDING"
}
```

## Receipt Lookup (Cluster Gateway Only, No Re-Upload)

- `GET ${UNSTRUCTURED_API_BASE_URL}/receipts/{mode}` (`parse`, `two-stage`, or `images`)
- Headers:
  - `Authorization: Bearer $UNSTRUCTURED_AUTH_TOKEN`
  - `Idempotency-Key: <original Idempotency-Key>`
- Registered by the cluster gateway only; single-node deployments do not mount `/receipts/{mode}` and return `404`.
- On cluster gateways, returns `200` with `{"task_id": "...", "state": "...", ...}` when the original submission was recorded, or `404` when no submission exists under that caller, mode, and key.
- Invoke without `--file` using `--idempotency-key=<key> --mode <mode>` (with the same caller key) to look up `task_id` and resume polling/downloading without re-uploading. If retrying a submission after a cluster receipt `404` (or after a lost single-node POST response), reuse the exact original file, caller key, `--idempotency-key=<key>`, `--mode`, `--tier`, and `--priority` to avoid creating a duplicate task or triggering `409`.
- On single-node deployments, uncertain `503` responses return `detail.task_id`, which can be resumed directly via `--task-id <task_id>`.

## Status Polling

- `GET ${UNSTRUCTURED_API_BASE_URL}/tasks/{task_id}/status`
- Header: `Authorization: Bearer $UNSTRUCTURED_AUTH_TOKEN`
- Active states (`PENDING`, `STARTED`): continue polling with bounded backoff within `--timeout`.
- Transient `GET` failures (`429`, `502`, `503`, `504`, per-attempt socket timeouts, truncated responses, or brief transport errors) use bounded backoff retries within `--timeout` (honoring `Retry-After` seconds or HTTP-date without shortening it; stopping if the requested delay exceeds remaining budget). `POST` submissions are never auto-retried.
- `SUCCESS`: proceed to download `/tasks/{task_id}/result`.
- Any other terminal state (`FAILURE`, `REVOKED`, `EXPIRED`, etc.): exit `1` with state and error details.
- Existing tasks can be resumed directly without re-uploading via `--task-id <task_id>`.

## Result Download

- `GET ${UNSTRUCTURED_API_BASE_URL}/tasks/{task_id}/result`
- Header: `Authorization: Bearer $UNSTRUCTURED_AUTH_TOKEN`

Result JSON shape (relevant fields):

```json
{
  "result": [
    { "text": "chunk text", "page_number": 1 }
  ],
  "txt": "full plain text"
}
```

Fulltext extraction rules:

1. Use `txt` when non-empty.
2. Fallback to joining non-empty `result[].text` with blank lines (`\n\n`).
3. Normalize `\_` to `_` while preserving other backslashes and escapes.
4. Output plain fulltext only to stdout (or save to `--output`).

## Common Error Codes

- `400`: unsupported file type or missing extension.
- `401`: invalid, expired, or legacy gateway API key.
- `403`: (cluster gateway) API key/project lacks permission for the selected mode or priority (or requires `urgent`).
- `404`: unknown task ID, unknown receipt (or `/receipts/{mode}` called against a single-node deployment), or disallowed route.
- `409`: idempotency conflict (different file/params for same key) or `/result` requested before `SUCCESS`.
- `410`: task or idempotency record expired.
- `411` / `413`: (cluster gateway) missing `Content-Length` or upload exceeds configured project size limit.
- `421`: misdirected request / unknown `Host` header (reverse-proxy deployment check).
- `422`: invalid `Idempotency-Key`, filename, or enum value (note: misplaced optional `chunk_type`/`return_txt` flags may be ignored by FastAPI instead of raising `422`, falling back to server defaults).
- `429`: (cluster gateway) caller in-flight window full (`Retry-After` header returned).
- `503`: service unavailable or uncertain publication (`detail.receipt` on cluster gateway; `detail.task_id` on single-node).
