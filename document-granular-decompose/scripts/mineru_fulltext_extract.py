#!/usr/bin/env python3
"""Extract plain fulltext from the asynchronous TianGong Unstructured API."""

from __future__ import annotations

import argparse
import contextlib
import email.utils
import http.client
import json
import math
import os
import re
import shlex
import socket
import ssl
import sys
import time
import uuid
from datetime import timezone
from pathlib import Path
from typing import Any, Iterator
from urllib import parse, request
from urllib.error import HTTPError, URLError

MODE_PATHS: dict[str, str] = {
    "parse": "/mineru/task",
    "two-stage": "/two_stage/task",
    "images": "/mineru_with_images/task",
}
PATH_TO_MODE: dict[str, str] = {path: mode for mode, path in MODE_PATHS.items()}
LEGACY_SYNC_PATHS = frozenset({"/mineru_with_images", "/mineru", "/two_stage"})
VALID_MODES = tuple(MODE_PATHS.keys())
DEFAULT_MODE = "parse"
VALID_TIERS = ("flash", "basic", "standard", "advanced")
DEFAULT_TIER = "advanced"
VALID_PRIORITIES = ("normal", "urgent")
DEFAULT_PRIORITY = "normal"

ENV_AUTH_TOKEN = "UNSTRUCTURED_AUTH_TOKEN"
ENV_API_BASE_URL = "UNSTRUCTURED_API_BASE_URL"
ENV_MODE = "UNSTRUCTURED_MODE"
ENV_TIER = "UNSTRUCTURED_TIER"
ENV_PRIORITY = "UNSTRUCTURED_PRIORITY"

ACTIVE_TASK_STATES = frozenset({"PENDING", "STARTED"})
TRANSIENT_HTTP_STATUSES = frozenset({429, 502, 503, 504})
TRANSIENT_GET_RETRY_DELAYS = (2.0, 4.0, 8.0, 16.0)
STATUS_HTTP_TIMEOUT_CAP = 20.0
TRANSFER_HTTP_TIMEOUT_CAP = 600.0
DEFAULT_POLL_INTERVAL = 2.0
MAX_POLL_INTERVAL = 5.0
POLL_BACKOFF_FACTOR = 1.5
READ_CHUNK_BYTES = 65536
MAX_ERROR_DETAIL_CHARS = 500
TASK_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")

SUPPORTED_FILE_TYPES = (
    ".bmp",
    ".doc",
    ".docm",
    ".docx",
    ".dot",
    ".dotx",
    ".jpeg",
    ".jpg",
    ".odp",
    ".odt",
    ".pdf",
    ".png",
    ".pot",
    ".potx",
    ".pps",
    ".ppsx",
    ".ppt",
    ".pptm",
    ".pptx",
    ".tif",
    ".tiff",
    ".webp",
    ".xls",
    ".xlsm",
    ".xlsx",
    ".xlt",
    ".xltx",
)
OFFICE_FILE_TYPES = (
    ".doc",
    ".docm",
    ".docx",
    ".dot",
    ".dotx",
    ".odp",
    ".odt",
    ".pot",
    ".potx",
    ".pps",
    ".ppsx",
    ".ppt",
    ".pptm",
    ".pptx",
    ".xls",
    ".xlsm",
    ".xlsx",
    ".xlt",
    ".xltx",
)
SUPPORTED_FILE_TYPES_SET = set(SUPPORTED_FILE_TYPES)
SUPPORTED_FILE_TYPES_TEXT = ", ".join(SUPPORTED_FILE_TYPES)
OFFICE_FILE_TYPES_TEXT = ", ".join(OFFICE_FILE_TYPES)


class _NoRedirectHandler(request.HTTPRedirectHandler):
    def _reject_redirect(
        self,
        req: request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
    ) -> Any:
        raise HTTPError(req.full_url, code, f"Unexpected HTTP {code} redirect", headers, fp)

    http_error_301 = _reject_redirect
    http_error_302 = _reject_redirect
    http_error_303 = _reject_redirect
    http_error_307 = _reject_redirect
    http_error_308 = _reject_redirect


class _TruncatedResponseError(RuntimeError):
    """Raised when an HTTP response body ends before its declared Content-Length."""


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Submit a local file to the asynchronous TianGong Unstructured API "
            "(/mineru/task, /two_stage/task, or /mineru_with_images/task), "
            "recover receipts via /receipts/{mode}, poll task status, and "
            "output plain fulltext only."
        )
    )
    parser.add_argument(
        "--file",
        default="",
        help="Local file path to upload and parse (mutually exclusive with --task-id).",
    )
    parser.add_argument(
        "--task-id",
        default=None,
        help="Resume polling and downloading an existing task ID without re-uploading.",
    )
    parser.add_argument(
        "--check-ready",
        action="store_true",
        help="Check GET /ready with Bearer authentication (standalone or as preflight).",
    )
    parser.add_argument(
        "--mode",
        choices=VALID_MODES,
        default=None,
        help=(
            "Task mode: 'parse' (/mineru/task, default), "
            "'two-stage' (/two_stage/task, recommended for image descriptions), or "
            "'images' (/mineru_with_images/task). "
            f"Defaults to {ENV_MODE} or '{DEFAULT_MODE}'."
        ),
    )
    parser.add_argument(
        "--tier",
        default="",
        help=(
            f"Parsing tier ({'|'.join(VALID_TIERS)}). "
            f"Defaults to {ENV_TIER} or '{DEFAULT_TIER}'."
        ),
    )
    parser.add_argument(
        "--priority",
        default="",
        help=(
            f"Queue priority ({'|'.join(VALID_PRIORITIES)}). "
            f"Defaults to {ENV_PRIORITY} or '{DEFAULT_PRIORITY}'."
        ),
    )
    parser.add_argument(
        "--idempotency-key",
        default=None,
        help=(
            "Idempotency-Key header (1..200 printable ASCII characters, no spaces). "
            "With --file, defaults to a generated UUID4; without --file or --task-id, "
            "looks up GET /receipts/{mode} and resumes polling without re-uploading."
        ),
    )
    parser.add_argument(
        "--api-base-url",
        default="",
        help=f"Optional API base URL override. Defaults to {ENV_API_BASE_URL}.",
    )
    parser.add_argument(
        "--api-url",
        default="",
        help=(
            "Optional compatibility URL override (base URL or full async task endpoint "
            "/mineru/task, /two_stage/task, or /mineru_with_images/task)."
        ),
    )
    parser.add_argument(
        "--output",
        default="",
        help="Optional output path to save fulltext. Defaults to stdout.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=600,
        help="Overall task timeout budget in seconds (default: 600).",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=DEFAULT_POLL_INTERVAL,
        help=(
            f"Initial status polling interval in seconds (default: {DEFAULT_POLL_INTERVAL}, "
            f"bounded by {MAX_POLL_INTERVAL}s backoff ceiling)."
        ),
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable TLS certificate verification (debug use only).",
    )
    return parser.parse_args(argv)


def env_optional(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


def load_auth_token() -> str:
    token = os.environ.get(ENV_AUTH_TOKEN, "")
    if not token:
        raise ValueError(f"Missing required environment variable: {ENV_AUTH_TOKEN}")
    if any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise ValueError(
            f"Invalid environment variable {ENV_AUTH_TOKEN}: "
            "must contain printable ASCII characters without spaces or control characters."
        )
    return token


def redact_secret(text: str, secret: str | None = None) -> str:
    if not secret:
        return text
    return re.sub(re.escape(secret), "[REDACTED]", text, flags=re.IGNORECASE)


def sanitize_diagnostic(text: str, secret: str | None = None) -> str:
    cleaned = redact_secret(text, secret)
    if len(cleaned) > MAX_ERROR_DETAIL_CHARS:
        cleaned = cleaned[:MAX_ERROR_DETAIL_CHARS] + "...(truncated)"
    return cleaned


def validate_file_type(file_path: Path) -> None:
    suffix = file_path.suffix.lower()
    if not suffix:
        raise ValueError(
            "File must include an extension. "
            f"Supported file types: {SUPPORTED_FILE_TYPES_TEXT}."
        )
    if suffix not in SUPPORTED_FILE_TYPES_SET:
        raise ValueError(
            f"Unsupported file type '{suffix}'. "
            f"Supported file types: {SUPPORTED_FILE_TYPES_TEXT}."
        )


def resolve_choice(
    cli_value: str,
    env_name: str,
    default: str,
    valid_choices: tuple[str, ...],
    label: str,
) -> str:
    raw = cli_value.strip() or (env_optional(env_name) or default)
    normalized = raw.lower()
    if normalized not in valid_choices:
        allowed = ", ".join(valid_choices)
        raise ValueError(f"Invalid {label} '{raw}'. Allowed values: {allowed}.")
    return normalized


def validate_idempotency_key(raw_key: str | None) -> str:
    if raw_key is None:
        return str(uuid.uuid4())
    if (
        not raw_key
        or len(raw_key) > 200
        or not raw_key.isascii()
        or any(ord(c) < 33 or ord(c) > 126 for c in raw_key)
    ):
        raise ValueError(
            "Invalid --idempotency-key: must be 1..200 printable ASCII characters with no spaces."
        )
    return raw_key


def validate_task_id(raw_task_id: str) -> str:
    task_id = raw_task_id.strip()
    if not task_id or ".." in task_id or not TASK_ID_PATTERN.fullmatch(task_id):
        raise ValueError(
            "Invalid --task-id: must be 1..200 characters matching [A-Za-z0-9][A-Za-z0-9._-]* "
            "without '..'."
        )
    return task_id


def resolve_endpoint(
    api_base_url_arg: str,
    api_url_arg: str,
    mode_arg: str | None,
    *,
    use_mode_env: bool = True,
) -> tuple[str, str]:
    base_arg = api_base_url_arg.strip()
    url_arg = api_url_arg.strip()
    if base_arg and url_arg:
        raise ValueError("Provide either --api-base-url or --api-url, not both.")

    raw_url = base_arg or url_arg or os.environ.get(ENV_API_BASE_URL, "").strip()
    if not raw_url:
        raise ValueError(
            f"Missing required environment variable: {ENV_API_BASE_URL} "
            "(for example: https://your-unstructured-host:7770)"
        )

    parsed = parse.urlsplit(raw_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(
            "Invalid API URL: expected an http:// or https:// URL with a host."
        )
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(
            f"API URL must not embed credentials; pass bearer auth via {ENV_AUTH_TOKEN}."
        )
    try:
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid API URL port: {exc}") from exc
    if not hostname:
        raise ValueError("Invalid API URL: missing hostname.")
    if parsed.fragment:
        raise ValueError("API URL must not include a URL fragment.")
    if parsed.query:
        raise ValueError(
            "API URL must not include query parameters; query flags are managed by this script."
        )

    clean_path = parsed.path.rstrip("/")
    for legacy_path in LEGACY_SYNC_PATHS:
        if clean_path == legacy_path or clean_path.endswith(legacy_path):
            raise ValueError(
                f"Legacy synchronous endpoint '{legacy_path}' is no longer supported. "
                "Provide the API base URL (or /mineru/task, /two_stage/task, or "
                "/mineru_with_images/task)."
            )

    matched_url_mode: str | None = None
    base_path = clean_path
    for known_mode, known_path in MODE_PATHS.items():
        if clean_path == known_path or clean_path.endswith(known_path):
            if url_arg and not base_arg:
                if mode_arg is not None and mode_arg != known_mode:
                    raise ValueError(
                        f"Conflicting --mode '{mode_arg}' and --api-url endpoint '{known_path}' "
                        f"(which corresponds to --mode '{known_mode}')."
                    )
                matched_url_mode = known_mode
                base_path = clean_path[: -len(known_path)]
                break
            raise ValueError(
                f"Pass the service base URL (without '{known_path}') to "
                f"{ENV_API_BASE_URL}/--api-base-url and select the route with --mode {known_mode}."
            )

    if matched_url_mode is not None:
        effective_mode = matched_url_mode
    elif mode_arg is not None:
        effective_mode = mode_arg
    elif use_mode_env:
        effective_mode = resolve_choice("", ENV_MODE, DEFAULT_MODE, VALID_MODES, "mode")
    else:
        effective_mode = DEFAULT_MODE
    submit_path = MODE_PATHS[effective_mode]

    base_url = parse.urlunsplit((parsed.scheme, parsed.netloc, base_path.rstrip("/"), "", ""))
    return base_url, submit_path


def build_submit_url(base_url: str, submit_path: str) -> str:
    if PATH_TO_MODE.get(submit_path) == "two-stage":
        return f"{base_url.rstrip('/')}{submit_path}"
    query = parse.urlencode([("chunk_type", "false"), ("return_txt", "true")])
    return f"{base_url.rstrip('/')}{submit_path}?{query}"


def build_receipt_url(base_url: str, mode: str) -> str:
    encoded_mode = parse.quote(mode, safe="")
    return f"{base_url.rstrip('/')}/receipts/{encoded_mode}"


def build_task_url(base_url: str, task_id: str, suffix: str) -> str:
    encoded_id = parse.quote(task_id, safe="")
    return f"{base_url.rstrip('/')}/tasks/{encoded_id}/{suffix}"


def _sanitize_header_filename(filename: str) -> str:
    path_obj = Path(filename)
    ext = path_obj.suffix
    stem = path_obj.stem or "document"
    safe_stem = "".join(
        ch if (32 <= ord(ch) <= 126 and ch not in {'"', "\\", "/"}) else "_"
        for ch in stem
    ).strip("._ ")
    if not safe_stem:
        safe_stem = "document"
    safe_ext = "".join(
        ch for ch in ext if 33 <= ord(ch) <= 126 and ch not in {'"', "\\", "/"}
    )
    return f"{safe_stem}{safe_ext}"


def build_multipart_body(
    fields: dict[str, str], file_field: str, file_path: Path
) -> tuple[bytes, str]:
    boundary = f"----tiangong-skill-{uuid.uuid4().hex}"
    boundary_bytes = boundary.encode("utf-8")
    body = bytearray()

    for key, value in fields.items():
        body.extend(b"--" + boundary_bytes + b"\r\n")
        body.extend(
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode("utf-8")
        )

    try:
        file_bytes = file_path.read_bytes()
    except OSError as exc:
        raise RuntimeError(f"Failed to read input file '{file_path}': {exc}") from exc
    safe_filename = _sanitize_header_filename(file_path.name)
    body.extend(b"--" + boundary_bytes + b"\r\n")
    body.extend(
        (
            f'Content-Disposition: form-data; name="{file_field}"; '
            f'filename="{safe_filename}"\r\n'
        ).encode("utf-8")
    )
    body.extend(b"Content-Type: application/octet-stream\r\n\r\n")
    body.extend(file_bytes)
    body.extend(b"\r\n")
    body.extend(b"--" + boundary_bytes + b"--\r\n")

    return bytes(body), boundary


def _format_detail(detail: Any, secret: str | None = None) -> str:
    raw = detail.strip() if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)
    return sanitize_diagnostic(raw, secret)


def _extract_response_raw_and_socket(response: Any) -> tuple[Any | None, Any | None]:
    curr = response
    seen: set[int] = set()
    for _ in range(5):
        if curr is None or id(curr) in seen:
            break
        seen.add(id(curr))
        raw = getattr(curr, "raw", None)
        if raw is not None:
            sock = getattr(raw, "_sock", None)
            if sock is not None and hasattr(sock, "settimeout"):
                return raw, sock
        sock = getattr(curr, "_sock", None)
        if sock is not None and hasattr(sock, "settimeout"):
            return (curr if hasattr(curr, "readinto") else None), sock
        curr = getattr(curr, "fp", None)
    return None, None


def _set_response_socket_timeout(response: Any, remaining: float) -> None:
    try:
        _, sock = _extract_response_raw_and_socket(response)
        if sock is not None:
            sock.settimeout(max(0.001, remaining))
    except Exception:
        return


@contextlib.contextmanager
def _bounded_transport_reads(
    response: Any,
    *,
    deadline: float | None,
    timeout_cap: float,
) -> Iterator[None]:
    if deadline is None:
        yield
        return
    raw, sock = _extract_response_raw_and_socket(response)
    attempt_deadline = min(deadline, time.monotonic() + timeout_cap)
    if sock is not None:
        remaining = attempt_deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Read deadline exceeded")
        try:
            sock.settimeout(max(0.001, remaining))
        except Exception:
            pass
    orig_readinto = getattr(raw, "readinto", None) if raw is not None else None
    patched = False
    if raw is not None and sock is not None and callable(orig_readinto):
        def _bounded_readinto(buf: Any) -> Any:
            rem = attempt_deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("Read deadline exceeded")
            try:
                sock.settimeout(max(0.001, rem))
            except Exception:
                pass
            result = orig_readinto(buf)
            if attempt_deadline - time.monotonic() <= 0:
                raise TimeoutError("Read deadline exceeded")
            return result

        try:
            setattr(raw, "readinto", _bounded_readinto)
            patched = True
        except Exception:
            patched = False
    try:
        yield
    finally:
        if patched and raw is not None:
            try:
                setattr(raw, "readinto", orig_readinto)
            except Exception:
                pass


def _format_idempotency_flag(idempotency_key: str, secret: str | None = None) -> str:
    safe_key = redact_secret(idempotency_key, secret)
    return f"--idempotency-key={shlex.quote(safe_key)}"


def _format_retry_flags(
    mode: str | None = None,
    tier: str | None = None,
    priority: str | None = None,
) -> str:
    parts: list[str] = []
    if mode:
        parts.append(f"--mode {mode}")
    if tier:
        parts.append(f"--tier {tier}")
    if priority:
        parts.append(f"--priority {priority}")
    return (" " + " ".join(parts)) if parts else ""


def _read_error_body_bounded(
    error: HTTPError,
    *,
    max_bytes: int = 8192,
    deadline: float | None = None,
    timeout_cap: float = STATUS_HTTP_TIMEOUT_CAP,
    timeout_message: str | None = None,
) -> str:
    chunks: list[bytes] = []
    received = 0
    source = getattr(error, "fp", None) or error
    reader = getattr(source, "read1", None)
    attempt_deadline = (
        min(deadline, time.monotonic() + timeout_cap) if deadline is not None else None
    )
    try:
        with _bounded_transport_reads(error, deadline=deadline, timeout_cap=timeout_cap):
            while received < max_bytes:
                if deadline is not None and attempt_deadline is not None:
                    now = time.monotonic()
                    if deadline - now <= 0:
                        raise RuntimeError(timeout_message or "Request timed out.")
                    attempt_rem = attempt_deadline - now
                    if attempt_rem <= 0:
                        break
                    _set_response_socket_timeout(error, attempt_rem)
                to_read = max_bytes - received
                try:
                    chunk = reader(to_read) if callable(reader) else source.read(to_read)
                except (TimeoutError, socket.timeout) as exc:
                    if deadline is not None and deadline - time.monotonic() <= 0:
                        raise RuntimeError(timeout_message or "Request timed out.") from exc
                    break
                except Exception:
                    break
                if not chunk:
                    break
                chunks.append(chunk)
                received += len(chunk)
                if deadline is not None and deadline - time.monotonic() <= 0:
                    raise RuntimeError(timeout_message or "Request timed out.")
    except (TimeoutError, socket.timeout) as exc:
        if deadline is not None and deadline - time.monotonic() <= 0:
            raise RuntimeError(timeout_message or "Request timed out.") from exc
    if deadline is not None and deadline - time.monotonic() <= 0:
        raise RuntimeError(timeout_message or "Request timed out.")
    return b"".join(chunks).decode("utf-8", errors="replace").strip()


def parse_api_error(
    error: HTTPError,
    *,
    secret: str | None = None,
    deadline: float | None = None,
    timeout_message: str | None = None,
    idempotency_key: str | None = None,
    mode: str | None = None,
    tier: str | None = None,
    priority: str | None = None,
) -> str:
    payload = _read_error_body_bounded(
        error,
        deadline=deadline,
        timeout_cap=STATUS_HTTP_TIMEOUT_CAP,
        timeout_message=timeout_message,
    )

    detail_obj: Any = None
    detail_text = ""
    if payload:
        try:
            data = json.loads(payload)
            if isinstance(data, dict) and "detail" in data and data["detail"] is not None:
                detail_obj = data["detail"]
                detail_text = _format_detail(detail_obj, secret)
            else:
                detail_text = sanitize_diagnostic(payload, secret)
        except json.JSONDecodeError:
            detail_text = sanitize_diagnostic(payload, secret)

    reason = detail_text or sanitize_diagnostic(str(error.reason), secret)
    hints = {
        400: "bad request; check supported file type and extension",
        401: (
            f"authentication failed; check {ENV_AUTH_TOKEN} "
            "(key may be invalid, expired, or from the removed legacy gateway)"
        ),
        403: (
            "forbidden; API key may lack permission for this mode "
            "(--mode parse|two-stage|images) or queue priority (--priority normal|urgent)"
        ),
        404: f"not found; check {ENV_API_BASE_URL}, task_id, or receipt mode/idempotency key",
        409: "conflict; task not ready or Idempotency-Key reused with different input/parameters",
        410: "gone; retained task or idempotency record has expired",
        411: "length required; gateway requires explicit Content-Length",
        413: "file exceeds gateway upload size limit",
        415: "unsupported file format",
        421: f"misdirected request; verify Host in {ENV_API_BASE_URL} (reverse proxy / host check)",
        422: "validation error; check file, Idempotency-Key, tier, priority, and parameters",
        429: "in-flight task limit reached; retry later",
    }

    if error.code == 503 and isinstance(detail_obj, dict):
        if detail_obj.get("task_id"):
            raw_retained = str(detail_obj["task_id"])
            try:
                retained_id = validate_task_id(raw_retained)
                return (
                    f"HTTP 503 (submission publication uncertain; task retained as {retained_id} — "
                    f"resume polling with --task-id {retained_id}): {reason}"
                )
            except ValueError:
                pass
        if detail_obj.get("publication") == "uncertain":
            receipt_path = detail_obj.get("receipt")
            receipt_mode = mode
            if isinstance(receipt_path, str) and receipt_path.startswith("/receipts/"):
                candidate = receipt_path.removeprefix("/receipts/").strip()
                if candidate in MODE_PATHS:
                    receipt_mode = candidate
            if idempotency_key:
                key_flag = _format_idempotency_flag(idempotency_key, secret)
                mode_flag = f" --mode {receipt_mode}" if receipt_mode else ""
                retry_flags = _format_retry_flags(receipt_mode, tier, priority)
                return (
                    "HTTP 503 (submission publication uncertain; on cluster gateway check receipt "
                    f"without re-uploading via {key_flag}{mode_flag}, "
                    f"or retry the unchanged file with the same caller key and "
                    f"{key_flag}{retry_flags} if 404): "
                    f"{reason}"
                )
            if isinstance(receipt_path, str) and receipt_path.strip():
                safe_receipt = sanitize_diagnostic(receipt_path.strip(), secret)
                return (
                    f"HTTP 503 (submission publication uncertain; check receipt {safe_receipt} "
                    f"with the original Idempotency-Key before re-uploading): {reason}"
                )

    hint = hints.get(error.code)
    if hint:
        return f"HTTP {error.code} ({hint}): {reason}"
    return f"HTTP {error.code}: {reason}"


def normalize_plain_fulltext(value: str) -> str:
    """Normalize the confirmed Markdown underscore escape in plain-text output."""
    return value.replace("\\_", "_")


def extract_fulltext(payload: Any) -> str:
    if not isinstance(payload, dict):
        raise RuntimeError("API result payload must be a JSON object.")

    txt = payload.get("txt")
    if isinstance(txt, str) and txt.strip():
        return normalize_plain_fulltext(txt.strip())

    result = payload.get("result")
    if isinstance(result, list):
        chunks: list[str] = []
        for item in result:
            if isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    chunks.append(normalize_plain_fulltext(text.strip()))
        if chunks:
            return "\n\n".join(chunks)

    raise RuntimeError("No fulltext content found in API response ('txt' or 'result[].text').")


def _remaining_timeout(deadline: float, cap: float, context_msg: str) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise RuntimeError(context_msg)
    return min(cap, remaining)


def _read_response_bounded(
    response: Any,
    *,
    deadline: float,
    timeout_cap: float = TRANSFER_HTTP_TIMEOUT_CAP,
    timeout_message: str,
) -> bytes:
    expected_length: int | None = None
    headers = getattr(response, "headers", None)
    if headers is not None and hasattr(headers, "get"):
        raw_cl = headers.get("Content-Length")
        if raw_cl is not None:
            try:
                parsed_cl = int(str(raw_cl).strip())
                if parsed_cl >= 0:
                    expected_length = parsed_cl
            except ValueError:
                expected_length = None

    chunks: list[bytes] = []
    received = 0
    reader = getattr(response, "read1", None)
    attempt_deadline = min(deadline, time.monotonic() + timeout_cap)
    with _bounded_transport_reads(response, deadline=deadline, timeout_cap=timeout_cap):
        while True:
            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                raise RuntimeError(timeout_message)
            attempt_rem = attempt_deadline - now
            if attempt_rem <= 0:
                raise TimeoutError("Per-attempt read timeout exceeded")
            _set_response_socket_timeout(response, min(timeout_cap, attempt_rem))
            chunk = (
                reader(READ_CHUNK_BYTES)
                if callable(reader)
                else response.read(READ_CHUNK_BYTES)
            )
            if not chunk:
                break
            chunks.append(chunk)
            received += len(chunk)
            now_after = time.monotonic()
            if deadline - now_after <= 0:
                raise RuntimeError(timeout_message)
            if attempt_deadline - now_after <= 0:
                raise TimeoutError("Per-attempt read timeout exceeded")
    if deadline - time.monotonic() <= 0:
        raise RuntimeError(timeout_message)
    if expected_length is not None and received < expected_length:
        raise _TruncatedResponseError(
            f"Truncated HTTP response body (received {received} of {expected_length} bytes)."
        )
    return b"".join(chunks)


def _parse_retry_after(headers: Any) -> float | None:
    if headers is None or not hasattr(headers, "get"):
        return None
    raw = headers.get("Retry-After")
    if raw is None:
        return None
    raw_str = str(raw).strip()
    if not raw_str:
        return None
    try:
        seconds = float(raw_str)
    except ValueError:
        try:
            dt = email.utils.parsedate_to_datetime(raw_str)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = dt.timestamp() - time.time()
        return max(0.0, delta)
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def _can_retry(delay: float, deadline: float) -> bool:
    remaining = deadline - time.monotonic()
    return remaining > 0 and delay < remaining


def _open_json(
    req: request.Request,
    *,
    deadline: float,
    timeout_cap: float,
    insecure: bool,
    timeout_message: str,
    secret: str | None = None,
    expected_status: int | None = None,
    retry_transient: bool = False,
    idempotency_key: str | None = None,
    mode: str | None = None,
    tier: str | None = None,
    priority: str | None = None,
) -> dict[str, Any]:
    handlers: list[Any] = [_NoRedirectHandler()]
    if insecure:
        handlers.append(request.HTTPSHandler(context=ssl._create_unverified_context()))
    opener = request.build_opener(*handlers)
    max_retries = len(TRANSIENT_GET_RETRY_DELAYS) if retry_transient else 0

    raw_bytes: bytes = b""
    for attempt in range(max_retries + 1):
        per_req_timeout = _remaining_timeout(deadline, timeout_cap, timeout_message)
        try:
            with opener.open(req, timeout=per_req_timeout) as response:
                status_code = getattr(response, "status", None)
                if status_code is None and hasattr(response, "getcode"):
                    status_code = response.getcode()
                if (
                    expected_status is not None
                    and status_code is not None
                    and status_code != expected_status
                ):
                    raise RuntimeError(
                        f"Unexpected HTTP {status_code} response (expected HTTP {expected_status})."
                    )
                raw_bytes = _read_response_bounded(
                    response,
                    deadline=deadline,
                    timeout_cap=timeout_cap,
                    timeout_message=timeout_message,
                )
            break
        except _TruncatedResponseError:
            if retry_transient and attempt < max_retries:
                delay = TRANSIENT_GET_RETRY_DELAYS[attempt]
                if _can_retry(delay, deadline):
                    time.sleep(delay)
                    if deadline - time.monotonic() > 0:
                        continue
                    raise RuntimeError(timeout_message) from None
            raise
        except HTTPError as exc:
            if (
                retry_transient
                and exc.code in TRANSIENT_HTTP_STATUSES
                and attempt < max_retries
            ):
                parsed_retry_after = _parse_retry_after(exc.headers)
                delay = (
                    parsed_retry_after
                    if parsed_retry_after is not None
                    else TRANSIENT_GET_RETRY_DELAYS[attempt]
                )
                if _can_retry(delay, deadline):
                    try:
                        exc.close()
                    except Exception:
                        pass
                    time.sleep(delay)
                    if deadline - time.monotonic() > 0:
                        continue
                    raise RuntimeError(timeout_message) from exc
            raise RuntimeError(
                parse_api_error(
                    exc,
                    secret=secret,
                    deadline=deadline,
                    timeout_message=timeout_message,
                    idempotency_key=idempotency_key,
                    mode=mode,
                    tier=tier,
                    priority=priority,
                )
            ) from exc
        except (TimeoutError, socket.timeout) as exc:
            if retry_transient and attempt < max_retries and deadline - time.monotonic() > 0:
                delay = TRANSIENT_GET_RETRY_DELAYS[attempt]
                if _can_retry(delay, deadline):
                    time.sleep(delay)
                    if deadline - time.monotonic() > 0:
                        continue
            raise RuntimeError(timeout_message) from exc
        except URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                if retry_transient and attempt < max_retries and deadline - time.monotonic() > 0:
                    delay = TRANSIENT_GET_RETRY_DELAYS[attempt]
                    if _can_retry(delay, deadline):
                        time.sleep(delay)
                        if deadline - time.monotonic() > 0:
                            continue
                raise RuntimeError(timeout_message) from exc
            if retry_transient and attempt < max_retries:
                delay = TRANSIENT_GET_RETRY_DELAYS[attempt]
                if _can_retry(delay, deadline):
                    time.sleep(delay)
                    if deadline - time.monotonic() > 0:
                        continue
                    raise RuntimeError(timeout_message) from exc
            raise RuntimeError(
                f"Request failed: {sanitize_diagnostic(str(exc), secret)}"
            ) from exc
        except http.client.HTTPException as exc:
            if retry_transient and attempt < max_retries:
                delay = TRANSIENT_GET_RETRY_DELAYS[attempt]
                if _can_retry(delay, deadline):
                    time.sleep(delay)
                    if deadline - time.monotonic() > 0:
                        continue
                    raise RuntimeError(timeout_message) from exc
            raise RuntimeError(
                f"Malformed or interrupted HTTP response: {sanitize_diagnostic(str(exc), secret)}"
            ) from exc
        except (OSError, ValueError) as exc:
            if retry_transient and isinstance(exc, OSError) and attempt < max_retries:
                delay = TRANSIENT_GET_RETRY_DELAYS[attempt]
                if _can_retry(delay, deadline):
                    time.sleep(delay)
                    if deadline - time.monotonic() > 0:
                        continue
                    raise RuntimeError(timeout_message) from exc
            raise RuntimeError(
                f"Transport error: {sanitize_diagnostic(str(exc), secret)}"
            ) from exc

    try:
        payload_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RuntimeError("API response body is not valid UTF-8.") from exc

    try:
        payload = json.loads(payload_text)
    except (json.JSONDecodeError, ValueError) as exc:
        raise RuntimeError("API did not return valid JSON.") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("API response must be a JSON object.")
    return payload


def check_ready(
    base_url: str,
    token: str,
    *,
    deadline: float | None = None,
    timeout: float = STATUS_HTTP_TIMEOUT_CAP,
    insecure: bool = False,
) -> dict[str, Any]:
    effective_deadline = deadline if deadline is not None else time.monotonic() + timeout
    req = request.Request(f"{base_url.rstrip('/')}/ready", method="GET")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/json")
    payload = _open_json(
        req,
        deadline=effective_deadline,
        timeout_cap=STATUS_HTTP_TIMEOUT_CAP,
        insecure=insecure,
        timeout_message="Readiness check (GET /ready) timed out.",
        secret=token,
        expected_status=200,
    )
    status_value = payload.get("status")
    if not isinstance(status_value, str) or status_value.strip().lower() != "ready":
        raise RuntimeError(
            f"Service is not ready (expected status='ready'): "
            f"{sanitize_diagnostic(json.dumps(payload, ensure_ascii=False), token)}"
        )
    return payload


def submit_task(
    base_url: str,
    submit_path: str,
    file_path: Path,
    token: str,
    *,
    tier: str = DEFAULT_TIER,
    priority: str = DEFAULT_PRIORITY,
    idempotency_key: str,
    deadline: float,
    insecure: bool = False,
) -> str:
    mode = PATH_TO_MODE.get(submit_path, DEFAULT_MODE)
    key_flag = _format_idempotency_flag(idempotency_key, token)
    retry_flags = _format_retry_flags(mode, tier, priority)
    timeout_message = (
        "Task submission timed out before receiving a task_id. "
        f"On cluster gateway check receipt without re-uploading via {key_flag} --mode {mode}, "
        f"or retry the unchanged file with the same caller key and "
        f"{key_flag}{retry_flags} if 404 (or directly on single-node)."
    )
    _remaining_timeout(deadline, TRANSFER_HTTP_TIMEOUT_CAP, timeout_message)
    url = build_submit_url(base_url, submit_path)
    fields: dict[str, str] = {"tier": tier, "priority": priority}
    if mode == "two-stage":
        fields["chunk_type"] = "false"
        fields["return_txt"] = "true"
    body, boundary = build_multipart_body(
        fields=fields,
        file_field="file",
        file_path=file_path,
    )
    # Re-verify deadline after disk read and multipart encoding so expired runs never POST.
    _remaining_timeout(deadline, TRANSFER_HTTP_TIMEOUT_CAP, timeout_message)

    req = request.Request(url, data=body, method="POST")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Idempotency-Key", idempotency_key)
    req.add_header("Accept", "application/json")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")

    payload = _open_json(
        req,
        deadline=deadline,
        timeout_cap=TRANSFER_HTTP_TIMEOUT_CAP,
        insecure=insecure,
        timeout_message=timeout_message,
        secret=token,
        idempotency_key=idempotency_key,
        mode=mode,
        tier=tier,
        priority=priority,
    )
    task_id = payload.get("task_id")
    if not isinstance(task_id, str) or not task_id.strip():
        raise RuntimeError(
            "Task submission response missing 'task_id': "
            f"{sanitize_diagnostic(json.dumps(payload, ensure_ascii=False), token)}"
        )
    try:
        return validate_task_id(task_id)
    except ValueError as exc:
        raise RuntimeError(f"Task submission returned invalid task_id: {exc}") from exc


def lookup_receipt(
    base_url: str,
    mode: str,
    idempotency_key: str,
    token: str,
    *,
    deadline: float,
    insecure: bool = False,
) -> str:
    receipt_url = build_receipt_url(base_url, mode)
    key_flag = _format_idempotency_flag(idempotency_key, token)
    timeout_message = (
        f"Receipt lookup (GET /receipts/{mode}) timed out. "
        f"Retry with {key_flag} --mode {mode}."
    )
    req = request.Request(receipt_url, method="GET")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Idempotency-Key", idempotency_key)
    req.add_header("Accept", "application/json")
    payload = _open_json(
        req,
        deadline=deadline,
        timeout_cap=STATUS_HTTP_TIMEOUT_CAP,
        insecure=insecure,
        timeout_message=timeout_message,
        secret=token,
        retry_transient=True,
    )
    task_id = payload.get("task_id")
    if not isinstance(task_id, str) or not task_id.strip():
        raise RuntimeError(
            f"Receipt response missing 'task_id': "
            f"{sanitize_diagnostic(json.dumps(payload, ensure_ascii=False), token)}"
        )
    try:
        return validate_task_id(task_id)
    except ValueError as exc:
        raise RuntimeError(f"Receipt lookup returned invalid task_id: {exc}") from exc


def poll_task_until_success(
    base_url: str,
    task_id: str,
    token: str,
    *,
    deadline: float,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    max_poll_interval: float = MAX_POLL_INTERVAL,
    insecure: bool = False,
) -> dict[str, Any]:
    status_url = build_task_url(base_url, task_id, "status")
    ceiling = max(0.01, max_poll_interval)
    interval = min(ceiling, max(0.01, poll_interval))
    last_state = "UNKNOWN"

    while True:
        timeout_msg = (
            f"Task {task_id} timed out (last state: {last_state}). "
            f"Resume polling with --task-id {task_id}."
        )
        req = request.Request(status_url, method="GET")
        req.add_header("Authorization", f"Bearer {token}")
        req.add_header("Accept", "application/json")

        payload = _open_json(
            req,
            deadline=deadline,
            timeout_cap=STATUS_HTTP_TIMEOUT_CAP,
            insecure=insecure,
            timeout_message=timeout_msg,
            secret=token,
            retry_transient=True,
        )
        raw_state = payload.get("state")
        state = raw_state.strip().upper() if isinstance(raw_state, str) else ""
        if not state:
            raise RuntimeError(
                f"Task {task_id} status response missing 'state': "
                f"{sanitize_diagnostic(json.dumps(payload, ensure_ascii=False), token)}"
            )
        last_state = state

        if state == "SUCCESS":
            return payload

        if state in ACTIVE_TASK_STATES:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(
                    f"Task {task_id} timed out (last state: {state}). "
                    f"Resume polling with --task-id {task_id}."
                )
            time.sleep(min(interval, remaining))
            interval = min(ceiling, interval * POLL_BACKOFF_FACTOR)
            continue

        error_detail = payload.get("error") or payload.get("detail")
        stage = payload.get("stage")
        parts = [f"Task {task_id} failed with state {state}"]
        if isinstance(stage, str) and stage.strip():
            parts.append(f"(stage: {sanitize_diagnostic(stage.strip(), token)})")
        if error_detail is not None:
            parts.append(f": {_format_detail(error_detail, token)}")
        raise RuntimeError(" ".join(parts).replace(" :", ":"))


def fetch_task_result(
    base_url: str,
    task_id: str,
    token: str,
    *,
    deadline: float,
    insecure: bool = False,
) -> str:
    result_url = build_task_url(base_url, task_id, "result")
    timeout_msg = (
        f"Downloading result for task {task_id} timed out. "
        f"Retry with --task-id {task_id}."
    )
    req = request.Request(result_url, method="GET")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/json")
    payload = _open_json(
        req,
        deadline=deadline,
        timeout_cap=TRANSFER_HTTP_TIMEOUT_CAP,
        insecure=insecure,
        timeout_message=timeout_msg,
        secret=token,
        retry_transient=True,
    )
    if deadline - time.monotonic() <= 0:
        raise RuntimeError(timeout_msg)
    fulltext = extract_fulltext(payload)
    if token and token in fulltext:
        raise RuntimeError(
            "API result unexpectedly reflected the configured authentication token; "
            "refusing to emit output."
        )
    return fulltext


def request_fulltext(
    *,
    base_url: str,
    token: str,
    file_path: Path | None = None,
    task_id: str | None = None,
    submit_path: str = MODE_PATHS[DEFAULT_MODE],
    tier: str = DEFAULT_TIER,
    priority: str = DEFAULT_PRIORITY,
    idempotency_key: str | None = None,
    timeout: int = 600,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    insecure: bool = False,
    verify_ready: bool = False,
) -> str:
    deadline = time.monotonic() + max(1, timeout)

    if verify_ready:
        check_ready(base_url, token, deadline=deadline, insecure=insecure)

    active_task_id = task_id
    if active_task_id is None:
        if file_path is not None:
            resolved_key = validate_idempotency_key(idempotency_key)
            print(
                f"Idempotency-Key: {redact_secret(resolved_key, token)}",
                file=sys.stderr,
                flush=True,
            )
            active_task_id = submit_task(
                base_url=base_url,
                submit_path=submit_path,
                file_path=file_path,
                token=token,
                tier=tier,
                priority=priority,
                idempotency_key=resolved_key,
                deadline=deadline,
                insecure=insecure,
            )
            print(
                f"Task ID: {redact_secret(active_task_id, token)}",
                file=sys.stderr,
                flush=True,
            )
        elif idempotency_key is not None:
            resolved_key = validate_idempotency_key(idempotency_key)
            mode = PATH_TO_MODE.get(submit_path, DEFAULT_MODE)
            active_task_id = lookup_receipt(
                base_url=base_url,
                mode=mode,
                idempotency_key=resolved_key,
                token=token,
                deadline=deadline,
                insecure=insecure,
            )
            print(
                f"Task ID: {redact_secret(active_task_id, token)}",
                file=sys.stderr,
                flush=True,
            )
        else:
            raise ValueError("One of file_path, task_id, or idempotency_key must be provided.")
    else:
        active_task_id = validate_task_id(active_task_id)

    poll_task_until_success(
        base_url=base_url,
        task_id=active_task_id,
        token=token,
        deadline=deadline,
        poll_interval=poll_interval,
        insecure=insecure,
    )
    return fetch_task_result(
        base_url=base_url,
        task_id=active_task_id,
        token=token,
        deadline=deadline,
        insecure=insecure,
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    raw_token_for_redaction = os.environ.get(ENV_AUTH_TOKEN, "") or None

    has_file = bool(args.file.strip())
    has_task_id = args.task_id is not None
    has_idempotency_key = args.idempotency_key is not None
    if has_file and has_task_id:
        print("Provide either --file or --task-id, not both.", file=sys.stderr)
        return 2
    if has_task_id and has_idempotency_key:
        print("Provide either --task-id or --idempotency-key, not both.", file=sys.stderr)
        return 2
    if not has_file and not has_task_id and not has_idempotency_key and not args.check_ready:
        print(
            "Provide --file to submit a document, --task-id to resume a task, "
            "--idempotency-key to look up a receipt, or --check-ready to verify gateway readiness.",
            file=sys.stderr,
        )
        return 2
    if args.timeout < 1 or args.timeout > 86400:
        print("--timeout must be between 1 and 86400 seconds.", file=sys.stderr)
        return 2
    if not math.isfinite(args.poll_interval) or args.poll_interval <= 0:
        print("--poll-interval must be a finite number greater than 0.", file=sys.stderr)
        return 2

    try:
        needs_mode = has_file or has_idempotency_key
        base_url, submit_path = resolve_endpoint(
            args.api_base_url,
            args.api_url,
            args.mode,
            use_mode_env=needs_mode,
        )
        token = load_auth_token()
        resolved_task_id = validate_task_id(args.task_id) if has_task_id else None
        tier = DEFAULT_TIER
        priority = DEFAULT_PRIORITY
        resolved_key: str | None = None
        if has_file:
            tier = resolve_choice(args.tier, ENV_TIER, DEFAULT_TIER, VALID_TIERS, "tier")
            priority = resolve_choice(
                args.priority, ENV_PRIORITY, DEFAULT_PRIORITY, VALID_PRIORITIES, "priority"
            )
            resolved_key = validate_idempotency_key(args.idempotency_key)
        elif has_idempotency_key:
            resolved_key = validate_idempotency_key(args.idempotency_key)
    except ValueError as exc:
        print(redact_secret(str(exc), raw_token_for_redaction), file=sys.stderr)
        return 2

    file_path: Path | None = None
    if has_file:
        file_path = Path(args.file).expanduser().resolve()
        if not file_path.exists():
            print(f"File not found: {file_path}", file=sys.stderr)
            return 2
        if not file_path.is_file():
            print(f"Not a regular file: {file_path}", file=sys.stderr)
            return 2
        try:
            validate_file_type(file_path)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            print(f"Office formats supported: {OFFICE_FILE_TYPES_TEXT}.", file=sys.stderr)
            return 2

    if args.check_ready and not has_file and not has_task_id and not has_idempotency_key:
        try:
            payload = check_ready(
                base_url=base_url,
                token=token,
                timeout=float(args.timeout),
                insecure=bool(args.insecure),
            )
        except RuntimeError as exc:
            print(redact_secret(str(exc), token), file=sys.stderr)
            return 1
        safe_ready: dict[str, Any] = {"status": "ready"}
        for flag in ("parse", "images"):
            if isinstance(payload.get(flag), bool):
                safe_ready[flag] = payload[flag]
        if isinstance(payload.get("mineru_vlm"), str):
            safe_ready["mineru_vlm"] = sanitize_diagnostic(payload["mineru_vlm"], token)
        print(json.dumps(safe_ready, ensure_ascii=False))
        return 0

    try:
        fulltext = request_fulltext(
            base_url=base_url,
            token=token,
            file_path=file_path,
            task_id=resolved_task_id,
            submit_path=submit_path,
            tier=tier,
            priority=priority,
            idempotency_key=resolved_key,
            timeout=args.timeout,
            poll_interval=args.poll_interval,
            insecure=bool(args.insecure),
            verify_ready=bool(args.check_ready),
        )
    except RuntimeError as exc:
        print(redact_secret(str(exc), token), file=sys.stderr)
        return 1

    if args.output:
        output_path = Path(args.output).expanduser().resolve()
        try:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(fulltext, encoding="utf-8")
        except OSError as exc:
            print(f"Failed to write output file '{output_path}': {exc}", file=sys.stderr)
            return 1
        print(str(output_path))
    else:
        print(fulltext)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
