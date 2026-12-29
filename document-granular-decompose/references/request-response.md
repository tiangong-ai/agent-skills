# Asynchronous TianGong Unstructured Task API Contract

## Readiness / Authentication Check

- `GET ${UNSTRUCTURED_API_BASE_URL}/ready`
- Header: `Authorization: Bearer $UNSTRUCTURED_AUTH_TOKEN`
- `200`: gateway/VLM ready (`{"status": "ready", ...}`).
- `401`/`403`: invalid, expired, or unauthorized gateway API key.
- `503`: service not ready.

## Task Submission

- Image-aware mode (`--mode images`, default):
  `POST ${UNSTRUCTURED_API_BASE_URL}/mineru_with_images/task?chunk_type=false&return_txt=true`
- Pure parse mode (`--mode parse`):
  `POST ${UNSTRUCTURED_API_BASE_URL}/mineru/task?chunk_type=false&return_txt=true`
- **Important**: `chunk_type` and `return_txt` are URL query parameters, not multipart form fields.
- Headers:
  - `Authorization: Bearer $UNSTRUCTURED_AUTH_TOKEN`
  - `Idempotency-Key: <1..200 printable non-space ASCII chars; auto-generated UUID4 if omitted>`
- Multipart form fields:
  - `file` (required)
  - `tier` (`flash`, `basic`, `standard`, or `advanced`; default `advanced`, env `UNSTRUCTURED_TIER`)
  - `priority` (`normal` or `urgent`; default `normal`, env `UNSTRUCTURED_PRIORITY`)
- Supported file types only:
  - `.bmp, .doc, .docm, .docx, .dot, .dotx, .gif, .jp2, .jpeg, .jpg, .odp, .odt, .pdf, .png, .pot, .potx, .pps, .ppsx, .ppt, .pptm, .pptx, .tiff, .webp, .xls, .xlsm, .xlsx, .xlt, .xltx`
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

## Status Polling

- `GET ${UNSTRUCTURED_API_BASE_URL}/tasks/{task_id}/status`
- Header: `Authorization: Bearer $UNSTRUCTURED_AUTH_TOKEN`
- Active states (`PENDING`, `STARTED`): continue polling with bounded backoff within `--timeout`.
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
