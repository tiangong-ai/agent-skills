from __future__ import annotations

import email.parser
import email.policy
import email.utils
import http.client
import importlib.util
import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock
from urllib import parse
from urllib.error import URLError


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "mineru_fulltext_extract.py"
SPEC = importlib.util.spec_from_file_location("mineru_fulltext_extract", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def parse_multipart(
    content_type: str, body: bytes
) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    raw_headers = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
    message = email.parser.BytesParser(policy=email.policy.default).parsebytes(raw_headers + body)
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if not name:
            continue
        if filename is not None:
            files[name] = (filename, payload)
        else:
            fields[name] = payload.decode("utf-8")
    return fields, files


class AsyncUnstructuredStub:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.ready_response: tuple[int, dict[str, Any]] = (
            200,
            {"status": "ready", "parse": True, "images": True},
        )
        self.receipt_response: tuple[int, dict[str, Any]] = (
            200,
            {"task_id": "11111111-2222-3333-4444-555555555555", "state": "STARTED"},
        )
        self.submit_response: tuple[int, dict[str, Any]] = (
            200,
            {"task_id": "11111111-2222-3333-4444-555555555555", "state": "PENDING"},
        )
        self.status_responses: list[tuple[int, dict[str, Any]]] = [
            (200, {"task_id": "11111111-2222-3333-4444-555555555555", "state": "PENDING"}),
            (200, {"task_id": "11111111-2222-3333-4444-555555555555", "state": "STARTED"}),
            (200, {"task_id": "11111111-2222-3333-4444-555555555555", "state": "SUCCESS"}),
        ]
        self.result_responses: list[tuple[int, dict[str, Any]]] = []
        self.result_response: tuple[int, dict[str, Any]] = (
            200,
            {"txt": r"UNSTRUCTURE\_CANARY\_42 keeps C:\notes and \*literal\*"},
        )
        self.response_headers: dict[str, dict[str, str]] = {}
        self.raw_override: dict[str, tuple[int, dict[str, str], bytes]] = {}
        self._lock = threading.Lock()
        self._status_index = 0
        self._result_index = 0
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.base_url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def _send_json(
                self, code: int, payload: dict[str, Any], extra_headers: dict[str, str] | None = None
            ) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                if extra_headers:
                    for key, value in extra_headers.items():
                        self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def _send_raw(self, code: int, headers: dict[str, str], body: bytes) -> None:
                self.send_response(code)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def _record(self, method: str, body: bytes = b"") -> parse.SplitResult:
                split = parse.urlsplit(self.path)
                content_type = self.headers.get("Content-Type", "")
                fields: dict[str, str] = {}
                files: dict[str, tuple[str, bytes]] = {}
                if body and content_type.startswith("multipart/form-data"):
                    fields, files = parse_multipart(content_type, body)
                with stub._lock:
                    stub.requests.append(
                        {
                            "method": method,
                            "path": split.path,
                            "query": dict(parse.parse_qsl(split.query, keep_blank_values=True)),
                            "headers": {k.lower(): v for k, v in self.headers.items()},
                            "fields": fields,
                            "files": files,
                        }
                    )
                return split

            def do_GET(self) -> None:
                split = self._record("GET")
                if split.path in stub.raw_override:
                    code, headers, body = stub.raw_override[split.path]
                    self._send_raw(code, headers, body)
                    return
                if split.path == "/ready":
                    code, payload = stub.ready_response
                    self._send_json(code, payload)
                    return
                if split.path in ("/receipts/parse", "/receipts/two-stage", "/receipts/images"):
                    code, payload = stub.receipt_response
                    self._send_json(code, payload)
                    return
                if split.path.startswith("/tasks/") and split.path.endswith("/status"):
                    with stub._lock:
                        idx = min(stub._status_index, len(stub.status_responses) - 1)
                        stub._status_index += 1
                        code, payload = stub.status_responses[idx]
                    self._send_json(code, payload, stub.response_headers.get("status"))
                    return
                if split.path.startswith("/tasks/") and split.path.endswith("/result"):
                    with stub._lock:
                        if stub.result_responses:
                            idx = min(stub._result_index, len(stub.result_responses) - 1)
                            stub._result_index += 1
                            code, payload = stub.result_responses[idx]
                        else:
                            code, payload = stub.result_response
                    self._send_json(code, payload, stub.response_headers.get("result"))
                    return
                self._send_json(404, {"detail": "Not Found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length > 0 else b""
                split = self._record("POST", body)
                if split.path in stub.raw_override:
                    code, headers, raw_body = stub.raw_override[split.path]
                    self._send_raw(code, headers, raw_body)
                    return
                if split.path in ("/mineru/task", "/two_stage/task", "/mineru_with_images/task"):
                    code, payload = stub.submit_response
                    self._send_json(code, payload)
                    return
                self._send_json(404, {"detail": "Not Found"})

        return Handler

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


class MineruAsyncExtractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.stub = AsyncUnstructuredStub()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.sample_pdf = Path(self.temp_dir.name) / "sample.pdf"
        self.sample_pdf.write_bytes(b"%PDF-1.4\n%fixture\n")

    def tearDown(self) -> None:
        self.stub.close()
        self.temp_dir.cleanup()

    def run_cli(
        self,
        args: list[str],
        *,
        env_overrides: dict[str, str | None] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "UNSTRUCTURED_API_BASE_URL": self.stub.base_url,
            "UNSTRUCTURED_AUTH_TOKEN": "secret-token-value-do-not-leak",
        }
        if env_overrides:
            for key, value in env_overrides.items():
                if value is None:
                    env.pop(key, None)
                else:
                    env[key] = value
        return subprocess.run(
            [sys.executable, str(SCRIPT_PATH), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
        )

    def test_async_default_parse_submit_poll_result_txt_and_underscore_normalization(self) -> None:
        self.stub.result_response = (
            200,
            {
                "txt": r"UNSTRUCTURE\_CANARY\_42 keeps C:\notes and \*literal\*",
                "result": [{"text": "fallback_should_not_win"}],
            },
        )
        proc = self.run_cli(
            ["--file", str(self.sample_pdf), "--poll-interval", "0.01"],
            env_overrides={
                "UNSTRUCTURED_PROVIDER": "obsolete-provider",
                "UNSTRUCTURED_MODEL": "obsolete-model",
            },
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr!r}")
        self.assertEqual(
            proc.stdout.strip(),
            r"UNSTRUCTURE_CANARY_42 keeps C:\notes and \*literal\*",
        )
        self.assertIn("11111111-2222-3333-4444-555555555555", proc.stderr)
        self.assertIn("Idempotency-Key", proc.stderr)
        self.assertNotIn("secret-token-value-do-not-leak", proc.stdout)
        self.assertNotIn("secret-token-value-do-not-leak", proc.stderr)

        post_reqs = [r for r in self.stub.requests if r["method"] == "POST"]
        self.assertEqual(len(post_reqs), 1)
        submit = post_reqs[0]
        self.assertEqual(submit["path"], "/mineru/task")
        self.assertEqual(submit["query"], {"chunk_type": "false", "return_txt": "true"})
        self.assertEqual(
            submit["headers"]["authorization"],
            "Bearer secret-token-value-do-not-leak",
        )
        self.assertTrue(submit["headers"].get("content-length", "").isdigit())
        generated_key = submit["headers"].get("idempotency-key", "")
        parsed_uuid = uuid.UUID(generated_key)
        self.assertEqual(parsed_uuid.version, 4)
        self.assertEqual(submit["fields"], {"tier": "advanced", "priority": "normal"})
        self.assertNotIn("chunk_type", submit["fields"])
        self.assertNotIn("return_txt", submit["fields"])
        self.assertNotIn("provider", submit["fields"])
        self.assertNotIn("model", submit["fields"])
        self.assertEqual(submit["files"]["file"][0], "sample.pdf")
        self.assertEqual(submit["files"]["file"][1], b"%PDF-1.4\n%fixture\n")

        get_reqs = [r for r in self.stub.requests if r["method"] == "GET"]
        self.assertEqual(
            [r["path"] for r in get_reqs],
            [
                "/tasks/11111111-2222-3333-4444-555555555555/status",
                "/tasks/11111111-2222-3333-4444-555555555555/status",
                "/tasks/11111111-2222-3333-4444-555555555555/status",
                "/tasks/11111111-2222-3333-4444-555555555555/result",
            ],
        )
        for req in get_reqs:
            self.assertEqual(
                req["headers"]["authorization"],
                "Bearer secret-token-value-do-not-leak",
            )

    def test_two_stage_and_images_modes_param_placement_and_env_mode(self) -> None:
        self.stub.status_responses = [
            (200, {"task_id": "11111111-2222-3333-4444-555555555555", "state": "SUCCESS"}),
        ]
        self.stub.result_response = (200, {"txt": "two stage text"})
        proc_ts = self.run_cli(
            ["--file", str(self.sample_pdf), "--poll-interval", "0.01"],
            env_overrides={"UNSTRUCTURED_MODE": "two-stage"},
        )
        self.assertEqual(proc_ts.returncode, 0, msg=f"stderr={proc_ts.stderr!r}")
        self.assertEqual(proc_ts.stdout.strip(), "two stage text")
        ts_submit = [r for r in self.stub.requests if r["method"] == "POST"][-1]
        self.assertEqual(ts_submit["path"], "/two_stage/task")
        self.assertEqual(ts_submit["query"], {})
        self.assertEqual(
            ts_submit["fields"],
            {
                "tier": "advanced",
                "priority": "normal",
                "chunk_type": "false",
                "return_txt": "true",
            },
        )

        self.stub.result_response = (200, {"txt": "images text"})
        proc_img = self.run_cli(
            ["--file", str(self.sample_pdf), "--mode", "images", "--poll-interval", "0.01"],
            env_overrides={"UNSTRUCTURED_MODE": "two-stage"},
        )
        self.assertEqual(proc_img.returncode, 0, msg=f"stderr={proc_img.stderr!r}")
        self.assertEqual(proc_img.stdout.strip(), "images text")
        img_submit = [r for r in self.stub.requests if r["method"] == "POST"][-1]
        self.assertEqual(img_submit["path"], "/mineru_with_images/task")
        self.assertEqual(img_submit["query"], {"chunk_type": "false", "return_txt": "true"})
        self.assertEqual(img_submit["fields"], {"tier": "advanced", "priority": "normal"})

        # --api-url compatibility for /two_stage/task overrides UNSTRUCTURED_MODE
        self.stub.result_response = (200, {"txt": "two stage via api-url"})
        proc_url = self.run_cli(
            [
                "--file",
                str(self.sample_pdf),
                "--api-url",
                f"{self.stub.base_url}/two_stage/task",
                "--poll-interval",
                "0.01",
            ],
            env_overrides={
                "UNSTRUCTURED_API_BASE_URL": None,
                "UNSTRUCTURED_MODE": "parse",
            },
        )
        self.assertEqual(proc_url.returncode, 0, msg=f"stderr={proc_url.stderr!r}")
        self.assertEqual(proc_url.stdout.strip(), "two stage via api-url")
        url_submit = [r for r in self.stub.requests if r["method"] == "POST"][-1]
        self.assertEqual(url_submit["path"], "/two_stage/task")
        self.assertEqual(url_submit["query"], {})
        self.assertEqual(url_submit["fields"]["return_txt"], "true")

    def test_receipt_recovery_without_reupload(self) -> None:
        self.stub.receipt_response = (
            200,
            {"task_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "state": "STARTED"},
        )
        self.stub.status_responses = [
            (200, {"task_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "state": "SUCCESS"}),
        ]
        self.stub.result_response = (200, {"txt": "recovered from receipt"})
        proc = self.run_cli(
            [
                "--idempotency-key",
                "idem-recover-01",
                "--mode",
                "two-stage",
                "--poll-interval",
                "0.01",
            ],
            env_overrides={"UNSTRUCTURED_TIER": "invalid-ignored-on-receipt"},
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr!r}")
        self.assertEqual(proc.stdout.strip(), "recovered from receipt")
        self.assertIn("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", proc.stderr)
        self.assertEqual([r for r in self.stub.requests if r["method"] == "POST"], [])
        self.assertEqual(
            [r["path"] for r in self.stub.requests],
            [
                "/receipts/two-stage",
                "/tasks/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/status",
                "/tasks/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/result",
            ],
        )
        self.assertEqual(self.stub.requests[0]["headers"]["idempotency-key"], "idem-recover-01")

    def test_result_chunks_fallback_normalizes_escaped_underscores(self) -> None:
        self.stub.status_responses = [
            (200, {"task_id": "11111111-2222-3333-4444-555555555555", "state": "SUCCESS"}),
        ]
        self.stub.result_response = (
            200,
            {
                "result": [
                    {"text": r"first\_field"},
                    {"text": "second_field"},
                    {"metadata": "ignored"},
                ]
            },
        )
        proc = self.run_cli(["--file", str(self.sample_pdf), "--poll-interval", "0.01"])
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr!r}")
        self.assertEqual(proc.stdout.strip(), "first_field\n\nsecond_field")

    def test_parse_mode_tier_priority_and_explicit_idempotency_key(self) -> None:
        self.stub.status_responses = [
            (200, {"task_id": "11111111-2222-3333-4444-555555555555", "state": "SUCCESS"}),
        ]
        self.stub.result_response = (200, {"txt": "parsed text"})
        out_path = Path(self.temp_dir.name) / "out.txt"
        proc = self.run_cli(
            [
                "--file",
                str(self.sample_pdf),
                "--mode",
                "parse",
                "--idempotency-key",
                "batch-01-item-07",
                "--output",
                str(out_path),
                "--poll-interval",
                "0.01",
            ],
            env_overrides={
                "UNSTRUCTURED_TIER": "standard",
                "UNSTRUCTURED_PRIORITY": "urgent",
            },
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr!r}")
        self.assertEqual(proc.stdout.strip(), str(out_path.resolve()))
        self.assertEqual(out_path.read_text(encoding="utf-8"), "parsed text")
        submit = next(r for r in self.stub.requests if r["method"] == "POST")
        self.assertEqual(submit["path"], "/mineru/task")
        self.assertEqual(submit["query"], {"chunk_type": "false", "return_txt": "true"})
        self.assertEqual(submit["headers"]["idempotency-key"], "batch-01-item-07")
        self.assertEqual(submit["fields"], {"tier": "standard", "priority": "urgent"})

    def test_resume_by_task_id_skips_upload_and_ignores_stale_submit_env(self) -> None:
        self.stub.status_responses = [
            (200, {"task_id": "existing-task-99", "state": "STARTED"}),
            (200, {"task_id": "existing-task-99", "state": "SUCCESS"}),
        ]
        self.stub.result_response = (200, {"txt": "resumed fulltext"})
        proc = self.run_cli(
            ["--task-id", "existing-task-99", "--poll-interval", "0.01"],
            env_overrides={
                "UNSTRUCTURED_TIER": "invalid-stale-tier",
                "UNSTRUCTURED_PRIORITY": "invalid-stale-priority",
            },
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr!r}")
        self.assertEqual(proc.stdout.strip(), "resumed fulltext")
        self.assertEqual([r for r in self.stub.requests if r["method"] == "POST"], [])
        self.assertEqual(
            [r["path"] for r in self.stub.requests],
            [
                "/tasks/existing-task-99/status",
                "/tasks/existing-task-99/status",
                "/tasks/existing-task-99/result",
            ],
        )

    def test_check_ready_strict_status_and_auth_error(self) -> None:
        ok = self.run_cli(
            ["--check-ready"],
            env_overrides={
                "UNSTRUCTURED_MODE": "invalid-ignored-on-ready",
                "UNSTRUCTURED_TIER": "invalid-ignored-on-ready",
            },
        )
        self.assertEqual(ok.returncode, 0, msg=f"stderr={ok.stderr!r}")
        ready_json = json.loads(ok.stdout)
        self.assertEqual(ready_json, {"status": "ready", "parse": True, "images": True})
        self.assertEqual(self.stub.requests[-1]["path"], "/ready")

        self.stub.ready_response = (200, {})
        empty_ready = self.run_cli(["--check-ready"])
        self.assertEqual(empty_ready.returncode, 1)
        self.assertIn("not ready", empty_ready.stderr.lower())

        self.stub.ready_response = (200, {"status": ""})
        blank_ready = self.run_cli(["--check-ready"])
        self.assertEqual(blank_ready.returncode, 1)

        self.stub.ready_response = (401, {"detail": "Invalid credentials"})
        denied = self.run_cli(["--check-ready"])
        self.assertEqual(denied.returncode, 1)
        self.assertIn("401", denied.stderr)
        self.assertNotIn("secret-token-value-do-not-leak", denied.stderr)

    def test_token_never_leaks_on_reflected_error_or_malformed_token(self) -> None:
        token = "synthetic-secret-token-999"
        self.stub.submit_response = (
            401,
            {"detail": f"Rejected credential {token} from legacy gateway"},
        )
        reflected = self.run_cli(
            ["--file", str(self.sample_pdf)],
            env_overrides={"UNSTRUCTURED_AUTH_TOKEN": token},
        )
        self.assertEqual(reflected.returncode, 1)
        self.assertIn("401", reflected.stderr)
        self.assertIn("[REDACTED]", reflected.stderr)
        self.assertNotIn(token, reflected.stderr)
        self.assertNotIn(token, reflected.stdout)

        before_count = len(self.stub.requests)
        bad_token = "bad-token\r\nX-Injected: yes"
        malformed = self.run_cli(
            ["--file", str(self.sample_pdf)],
            env_overrides={"UNSTRUCTURED_AUTH_TOKEN": bad_token},
        )
        self.assertEqual(malformed.returncode, 2)
        self.assertNotIn("bad-token", malformed.stderr)
        self.assertNotIn("X-Injected", malformed.stderr)
        self.assertEqual(len(self.stub.requests), before_count)

    def test_submit_auth_401_and_403_report_clear_error(self) -> None:
        self.stub.submit_response = (401, {"detail": "Invalid credentials"})
        proc_401 = self.run_cli(["--file", str(self.sample_pdf)])
        self.assertEqual(proc_401.returncode, 1)
        self.assertIn("401", proc_401.stderr)
        self.assertIn("UNSTRUCTURED_AUTH_TOKEN", proc_401.stderr)
        self.assertNotIn("secret-token-value-do-not-leak", proc_401.stderr)

        self.stub.submit_response = (403, {"detail": "Mode images not allowed for project"})
        proc_403 = self.run_cli(["--file", str(self.sample_pdf)])
        self.assertEqual(proc_403.returncode, 1)
        self.assertIn("403", proc_403.stderr)
        self.assertIn("Mode images not allowed", proc_403.stderr)

    def test_task_failure_exits_one_without_fetching_result(self) -> None:
        self.stub.status_responses = [
            (
                200,
                {
                    "task_id": "11111111-2222-3333-4444-555555555555",
                    "state": "FAILURE",
                    "error": "OCR worker crashed",
                },
            ),
        ]
        proc = self.run_cli(["--file", str(self.sample_pdf), "--poll-interval", "0.01"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("FAILURE", proc.stderr)
        self.assertIn("OCR worker crashed", proc.stderr)
        self.assertFalse(
            any(r["path"].endswith("/result") for r in self.stub.requests),
            "must not fetch /result when task failed",
        )

    def test_polling_timeout_and_backoff_deterministic_clock(self) -> None:
        now = [0.0]
        sleeps: list[float] = []

        def fake_monotonic() -> float:
            return now[0]

        def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds

        with (
            mock.patch.object(MODULE.time, "monotonic", side_effect=fake_monotonic),
            mock.patch.object(MODULE.time, "sleep", side_effect=fake_sleep),
            mock.patch.object(
                MODULE,
                "_open_json",
                return_value={"task_id": "task-timeout-1", "state": "PENDING"},
            ),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                MODULE.poll_task_until_success(
                    base_url="http://127.0.0.1:9",
                    task_id="task-timeout-1",
                    token="test-token",
                    deadline=10.0,
                    poll_interval=2.0,
                    max_poll_interval=5.0,
                )
        self.assertIn("timed out", str(ctx.exception).lower())
        self.assertIn("task-timeout-1", str(ctx.exception))
        # Backoff sequence: 2.0 -> 3.0 -> 4.5 -> clamped to 0.5 remaining (total 10.0s)
        self.assertEqual(sleeps, [2.0, 3.0, 4.5, 0.5])

    def test_deadline_enforced_across_upload_prep_and_result_read(self) -> None:
        now = [0.0]

        def slow_multipart(*_args: Any, **_kwargs: Any) -> tuple[bytes, str]:
            now[0] += 2.0
            return b"body", "boundary"

        with (
            mock.patch.object(MODULE.time, "monotonic", side_effect=lambda: now[0]),
            mock.patch.object(MODULE, "build_multipart_body", side_effect=slow_multipart),
            mock.patch.object(MODULE, "_open_json") as open_mock,
        ):
            with self.assertRaises(RuntimeError) as ctx:
                MODULE.submit_task(
                    base_url="http://127.0.0.1:9",
                    submit_path="/mineru_with_images/task",
                    file_path=self.sample_pdf,
                    token="test-token",
                    idempotency_key="idem-key-1",
                    deadline=1.0,
                )
        open_mock.assert_not_called()
        self.assertIn("timed out", str(ctx.exception).lower())

        now[0] = 0.0

        class SlowResponse:
            def __init__(self) -> None:
                self._done = False

            def __enter__(self) -> "SlowResponse":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def read(self, _size: int = -1) -> bytes:
                if self._done:
                    return b""
                self._done = True
                now[0] += 2.0
                return b'{"txt":"late"}'

        fake_opener = mock.Mock()
        fake_opener.open.return_value = SlowResponse()
        with (
            mock.patch.object(MODULE.time, "monotonic", side_effect=lambda: now[0]),
            mock.patch.object(MODULE.request, "build_opener", return_value=fake_opener),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                MODULE.fetch_task_result(
                    base_url="http://127.0.0.1:9",
                    task_id="task-late-1",
                    token="test-token",
                    deadline=1.0,
                )
        self.assertIn("timed out", str(ctx.exception).lower())

    def test_malformed_http_responses_and_invalid_urls_do_not_traceback(self) -> None:
        bad_port = self.run_cli(
            ["--check-ready", "--api-base-url", "http://127.0.0.1:notaport"],
            env_overrides={"UNSTRUCTURED_API_BASE_URL": None},
        )
        self.assertEqual(bad_port.returncode, 2)
        self.assertNotIn("Traceback", bad_port.stderr)

        self.stub.raw_override["/ready"] = (
            200,
            {"Content-Type": "application/json", "Content-Length": "4"},
            b"\xff\xfe\xfd\xfc",
        )
        bad_utf8 = self.run_cli(["--check-ready"])
        self.assertEqual(bad_utf8.returncode, 1)
        self.assertIn("UTF-8", bad_utf8.stderr)
        self.assertNotIn("Traceback", bad_utf8.stderr)

        self.stub.raw_override["/ready"] = (
            302,
            {"Location": "http://[::1:bad-port/redirect", "Content-Length": "0"},
            b"",
        )
        bad_redirect = self.run_cli(["--check-ready"])
        self.assertEqual(bad_redirect.returncode, 1)
        self.assertIn("302", bad_redirect.stderr)
        self.assertNotIn("Traceback", bad_redirect.stderr)

        fake_opener = mock.Mock()
        fake_opener.open.side_effect = http.client.IncompleteRead(b'{"txt":')
        with mock.patch.object(MODULE.request, "build_opener", return_value=fake_opener):
            with self.assertRaises(RuntimeError) as ctx:
                MODULE.check_ready(
                    base_url="http://127.0.0.1:9",
                    token="test-token",
                    timeout=5.0,
                )
        self.assertIn("Malformed or interrupted HTTP response", str(ctx.exception))

    def test_validation_guards_for_keys_modes_task_ids_and_intervals(self) -> None:
        empty_key = self.run_cli(["--file", str(self.sample_pdf), "--idempotency-key", ""])
        self.assertEqual(empty_key.returncode, 2)
        self.assertEqual(self.stub.requests, [])

        padded_key = self.run_cli(["--file", str(self.sample_pdf), "--idempotency-key", " key "])
        self.assertEqual(padded_key.returncode, 2)
        self.assertEqual(self.stub.requests, [])

        conflict_mode = self.run_cli(
            [
                "--file",
                str(self.sample_pdf),
                "--mode",
                "parse",
                "--api-url",
                f"{self.stub.base_url}/mineru_with_images/task",
            ],
            env_overrides={"UNSTRUCTURED_API_BASE_URL": None},
        )
        self.assertEqual(conflict_mode.returncode, 2)
        self.assertIn("Conflicting", conflict_mode.stderr)

        dot_id = self.run_cli(["--task-id", "."])
        self.assertEqual(dot_id.returncode, 2)
        traversal_id = self.run_cli(["--task-id", "../ready"])
        self.assertEqual(traversal_id.returncode, 2)
        both = self.run_cli(["--file", str(self.sample_pdf), "--task-id", "abc-123"])
        self.assertEqual(both.returncode, 2)
        task_and_key = self.run_cli(["--task-id", "abc-123", "--idempotency-key", "key-1"])
        self.assertEqual(task_and_key.returncode, 2)

        inf_poll = self.run_cli(["--file", str(self.sample_pdf), "--poll-interval", "inf"])
        self.assertEqual(inf_poll.returncode, 2)
        nan_poll = self.run_cli(["--file", str(self.sample_pdf), "--poll-interval", "nan"])
        self.assertEqual(nan_poll.returncode, 2)

        for unsupported_name in ("payload.exe", "anim.gif", "scan.jp2"):
            bad_file = Path(self.temp_dir.name) / unsupported_name
            bad_file.write_bytes(b"data")
            unsupported = self.run_cli(["--file", str(bad_file)])
            self.assertEqual(unsupported.returncode, 2, msg=unsupported_name)
        self.assertEqual(self.stub.requests, [])

        tif_file = Path(self.temp_dir.name) / "scan.tif"
        tif_file.write_bytes(b"II*\x00")
        MODULE.validate_file_type(tif_file)

    def test_404_422_503_and_cli_overrides(self) -> None:
        self.stub.status_responses = [(404, {"detail": "Unknown durable task."})]
        not_found = self.run_cli(["--task-id", "missing-task-404", "--poll-interval", "0.01"])
        self.assertEqual(not_found.returncode, 1)
        self.assertIn("404", not_found.stderr)
        self.assertIn("Unknown durable task", not_found.stderr)

        self.stub.submit_response = (
            422,
            {"detail": [{"loc": ["body", "tier"], "msg": "invalid tier"}]},
        )
        invalid = self.run_cli(["--file", str(self.sample_pdf)])
        self.assertEqual(invalid.returncode, 1)
        self.assertIn("422", invalid.stderr)
        self.assertIn("invalid tier", invalid.stderr)

        self.stub.submit_response = (
            503,
            {
                "detail": {
                    "task_id": "99999999-aaaa-bbbb-cccc-dddddddddddd",
                    "publication": "uncertain",
                    "message": "Submission outcome uncertain; the job and input are retained.",
                }
            },
        )
        uncertain = self.run_cli(["--file", str(self.sample_pdf)])
        self.assertEqual(uncertain.returncode, 1)
        self.assertIn("503", uncertain.stderr)
        self.assertIn("99999999-aaaa-bbbb-cccc-dddddddddddd", uncertain.stderr)

        # 142 cluster gateway 503 uncertain publication format (no task_id, provides receipt path)
        self.stub.submit_response = (
            503,
            {"detail": {"publication": "uncertain", "receipt": "/receipts/two-stage"}},
        )
        cluster_uncertain = self.run_cli(
            [
                "--file",
                str(self.sample_pdf),
                "--mode",
                "two-stage",
                "--tier",
                "flash",
                "--priority",
                "urgent",
                "--idempotency-key=-job-503",
            ]
        )
        self.assertEqual(cluster_uncertain.returncode, 1)
        self.assertIn("503", cluster_uncertain.stderr)
        self.assertIn("--idempotency-key=-job-503 --mode two-stage", cluster_uncertain.stderr)
        self.assertIn("--tier flash --priority urgent", cluster_uncertain.stderr)

        # Following the generated leading-hyphen recovery syntax works cleanly
        self.stub.receipt_response = (
            200,
            {"task_id": "11111111-2222-3333-4444-555555555555", "state": "SUCCESS"},
        )
        self.stub.status_responses = [
            (200, {"task_id": "11111111-2222-3333-4444-555555555555", "state": "SUCCESS"}),
        ]
        self.stub.result_response = (200, {"txt": "recovered dash key"})
        dash_recover = self.run_cli(
            ["--idempotency-key=-job-503", "--mode", "two-stage", "--poll-interval", "0.01"]
        )
        self.assertEqual(dash_recover.returncode, 0, msg=f"stderr={dash_recover.stderr!r}")
        self.assertEqual(dash_recover.stdout.strip(), "recovered dash key")

        legacy = self.run_cli(
            [
                "--file",
                str(self.sample_pdf),
                "--api-url",
                f"{self.stub.base_url}/mineru_with_images",
            ],
            env_overrides={"UNSTRUCTURED_API_BASE_URL": None},
        )
        self.assertEqual(legacy.returncode, 2)
        self.assertIn("Legacy synchronous endpoint", legacy.stderr)

        legacy_ts = self.run_cli(
            [
                "--file",
                str(self.sample_pdf),
                "--api-url",
                f"{self.stub.base_url}/two_stage",
            ],
            env_overrides={"UNSTRUCTURED_API_BASE_URL": None},
        )
        self.assertEqual(legacy_ts.returncode, 2)
        self.assertIn("Legacy synchronous endpoint", legacy_ts.stderr)

        self.stub.submit_response = (
            200,
            {"task_id": "22222222-3333-4444-5555-666666666666", "state": "PENDING"},
        )
        self.stub.status_responses = [
            (200, {"task_id": "22222222-3333-4444-5555-666666666666", "state": "SUCCESS"}),
        ]
        self.stub.result_response = (200, {"txt": "override ok"})
        override = self.run_cli(
            [
                "--file",
                str(self.sample_pdf),
                "--api-base-url",
                self.stub.base_url,
                "--tier",
                "flash",
                "--priority",
                "normal",
                "--poll-interval",
                "0.01",
            ],
            env_overrides={
                "UNSTRUCTURED_API_BASE_URL": None,
                "UNSTRUCTURED_TIER": "advanced",
                "UNSTRUCTURED_PRIORITY": "urgent",
            },
        )
        self.assertEqual(override.returncode, 0, msg=f"stderr={override.stderr!r}")
        self.assertEqual(override.stdout.strip(), "override ok")
        last_post = [r for r in self.stub.requests if r["method"] == "POST"][-1]
        self.assertEqual(last_post["fields"], {"tier": "flash", "priority": "normal"})

    def test_filename_sanitization_preserves_extension(self) -> None:
        self.assertEqual(MODULE._sanitize_header_filename('odd\\"name\n.pdf'), "odd__name.pdf")

    def test_strict_ready_200_truncated_body_and_redaction_edges(self) -> None:
        token = "secret-edge-token-77"
        # HTTP 202 must not satisfy GET /ready (requires HTTP 200)
        self.stub.ready_response = (202, {"status": "ready"})
        accepted = self.run_cli(["--check-ready"], env_overrides={"UNSTRUCTURED_AUTH_TOKEN": token})
        self.assertEqual(accepted.returncode, 1)
        self.assertIn("202", accepted.stderr)

        # Reflected token in ready payload must not leak to stdout
        self.stub.ready_response = (200, {"status": "ready", "echo": token, "mineru_vlm": token})
        ready_ok = self.run_cli(["--check-ready"], env_overrides={"UNSTRUCTURED_AUTH_TOKEN": token})
        self.assertEqual(ready_ok.returncode, 0)
        self.assertNotIn(token, ready_ok.stdout)
        self.assertNotIn(token, ready_ok.stderr)

        # Credential-bearing URL rejected without printing credentials
        cred_url = self.run_cli(
            ["--check-ready", "--api-base-url", f"http://user:{token}@127.0.0.1:9999"],
            env_overrides={"UNSTRUCTURED_API_BASE_URL": None, "UNSTRUCTURED_AUTH_TOKEN": token},
        )
        self.assertEqual(cred_url.returncode, 2)
        self.assertNotIn(token, cred_url.stderr)

        # Padded token rejected before normalization
        padded_tok = self.run_cli(
            ["--check-ready"],
            env_overrides={"UNSTRUCTURED_AUTH_TOKEN": f" {token} "},
        )
        self.assertEqual(padded_tok.returncode, 2)
        self.assertNotIn(token, padded_tok.stderr)

        # Blank --task-id rejected even alongside --file
        blank_tid = self.run_cli(["--file", str(self.sample_pdf), "--task-id", "   "])
        self.assertEqual(blank_tid.returncode, 2)

        # Truncated Content-Length body rejected instead of succeeding
        self.stub.raw_override["/ready"] = (
            200,
            {"Content-Type": "application/json", "Content-Length": "200"},
            b'{"status":"ready"}',
        )
        trunc = self.run_cli(["--check-ready"])
        self.assertEqual(trunc.returncode, 1)
        self.assertIn("Truncated", trunc.stderr)

    def test_transient_get_retries_on_status_and_result_never_on_post(self) -> None:
        self.stub.status_responses = [
            (503, {"detail": "RedisError"}),
            (429, {"detail": "Window full"}),
            (200, {"task_id": "retry-task-1", "state": "SUCCESS"}),
        ]
        self.stub.result_responses = [
            (502, {"detail": "Bad Gateway"}),
            (200, {"txt": "survived transient errors"}),
        ]
        sleeps: list[float] = []
        with (
            mock.patch.object(MODULE, "TRANSIENT_GET_RETRY_DELAYS", (0.01, 0.02, 0.04, 0.08)),
            mock.patch.object(MODULE.time, "sleep", side_effect=sleeps.append),
        ):
            text = MODULE.request_fulltext(
                base_url=self.stub.base_url,
                token="secret-token",
                task_id="retry-task-1",
                timeout=30,
                poll_interval=0.01,
            )
        self.assertEqual(text, "survived transient errors")
        self.assertEqual(sleeps, [0.01, 0.02, 0.01])

        # POST submit must never auto-retry on 503
        self.stub.requests.clear()
        self.stub.submit_response = (
            503,
            {"detail": {"publication": "uncertain", "receipt": "/receipts/parse"}},
        )
        with self.assertRaises(RuntimeError) as ctx:
            MODULE.submit_task(
                base_url=self.stub.base_url,
                submit_path="/mineru/task",
                file_path=self.sample_pdf,
                token="secret-token",
                idempotency_key="no-retry-post",
                deadline=MODULE.time.monotonic() + 30.0,
            )
        self.assertIn("503", str(ctx.exception))
        self.assertEqual(len([r for r in self.stub.requests if r["method"] == "POST"]), 1)

    def test_transient_get_retries_on_per_attempt_timeout_and_truncated_body(self) -> None:
        now = [0.0]
        sleeps: list[float] = []

        def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds

        class _FakeOKResponse:
            def __init__(self, body: bytes, headers: dict[str, str] | None = None) -> None:
                self._chunks = [body]
                self.status = 200
                self.headers = headers or {"Content-Length": str(len(body))}

            def __enter__(self) -> "_FakeOKResponse":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def read1(self, _size: int = -1) -> bytes:
                return self._chunks.pop(0) if self._chunks else b""

            def read(self, _size: int = -1) -> bytes:
                return self.read1(_size)

        # Direct socket.timeout and URLError(socket.timeout) on GET status retry when budget remains
        fake_opener = mock.Mock()
        fake_opener.open.side_effect = [
            socket.timeout("per-attempt timeout 1"),
            URLError(socket.timeout("per-attempt timeout 2")),
            _FakeOKResponse(b'{"task_id": "t-1", "state": "SUCCESS"}'),
        ]
        with (
            mock.patch.object(MODULE.time, "monotonic", side_effect=lambda: now[0]),
            mock.patch.object(MODULE.time, "sleep", side_effect=fake_sleep),
            mock.patch.object(MODULE, "TRANSIENT_GET_RETRY_DELAYS", (1.0, 2.0, 4.0, 8.0)),
            mock.patch.object(MODULE.request, "build_opener", return_value=fake_opener),
        ):
            payload = MODULE.poll_task_until_success(
                base_url="http://127.0.0.1:9",
                task_id="t-1",
                token="secret-token",
                deadline=600.0,
                poll_interval=0.1,
            )
        self.assertEqual(payload["state"], "SUCCESS")
        self.assertEqual(sleeps, [1.0, 2.0])
        self.assertEqual(fake_opener.open.call_count, 3)

        # Truncated GET /result retries and succeeds on next response
        sleeps.clear()
        now[0] = 0.0
        trunc_opener = mock.Mock()
        trunc_opener.open.side_effect = [
            _FakeOKResponse(b'{"txt":"half', headers={"Content-Length": "200"}),
            _FakeOKResponse(b'{"txt":"recovered after truncation"}'),
        ]
        with (
            mock.patch.object(MODULE.time, "monotonic", side_effect=lambda: now[0]),
            mock.patch.object(MODULE.time, "sleep", side_effect=fake_sleep),
            mock.patch.object(MODULE, "TRANSIENT_GET_RETRY_DELAYS", (1.0, 2.0, 4.0, 8.0)),
            mock.patch.object(MODULE.request, "build_opener", return_value=trunc_opener),
        ):
            text = MODULE.fetch_task_result(
                base_url="http://127.0.0.1:9",
                task_id="t-1",
                token="secret-token",
                deadline=600.0,
            )
        self.assertEqual(text, "recovered after truncation")
        self.assertEqual(sleeps, [1.0])
        self.assertEqual(trunc_opener.open.call_count, 2)

        # POST submit timeout must never retry and must include mode/tier/priority recovery flags
        post_opener = mock.Mock()
        post_opener.open.side_effect = socket.timeout("submit timeout")
        sleeps.clear()
        now[0] = 0.0
        with (
            mock.patch.object(MODULE.time, "monotonic", side_effect=lambda: now[0]),
            mock.patch.object(MODULE.time, "sleep", side_effect=fake_sleep),
            mock.patch.object(MODULE.request, "build_opener", return_value=post_opener),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                MODULE.submit_task(
                    base_url="http://127.0.0.1:9",
                    submit_path="/two_stage/task",
                    file_path=self.sample_pdf,
                    token="secret-token",
                    tier="flash",
                    priority="urgent",
                    idempotency_key="-sub-1",
                    deadline=600.0,
                )
        self.assertEqual(post_opener.open.call_count, 1)
        self.assertEqual(sleeps, [])
        self.assertIn("--idempotency-key=-sub-1 --mode two-stage", str(ctx.exception))
        self.assertIn("--tier flash --priority urgent", str(ctx.exception))

        # Exhausted overall deadline fails immediately without sleeping
        now[0] = 5.0
        sleeps.clear()
        exhausted_opener = mock.Mock()

        def expire_on_open(*_args: Any, **_kwargs: Any) -> Any:
            now[0] = 10.5
            raise socket.timeout("deadline crossed")

        exhausted_opener.open.side_effect = expire_on_open
        with (
            mock.patch.object(MODULE.time, "monotonic", side_effect=lambda: now[0]),
            mock.patch.object(MODULE.time, "sleep", side_effect=fake_sleep),
            mock.patch.object(MODULE.request, "build_opener", return_value=exhausted_opener),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                MODULE.poll_task_until_success(
                    base_url="http://127.0.0.1:9",
                    task_id="t-expired",
                    token="secret-token",
                    deadline=10.0,
                )
        self.assertIn("timed out", str(ctx.exception).lower())
        self.assertEqual(exhausted_opener.open.call_count, 1)
        self.assertEqual(sleeps, [])

    def test_retry_after_honors_full_delay_http_date_and_budget_bounds(self) -> None:
        # Retry-After: 120 with only 90s remaining must NOT shorten to 60s and retry
        self.stub.status_responses = [
            (429, {"detail": "Window full"}),
            (200, {"task_id": "ra-1", "state": "SUCCESS"}),
        ]
        self.stub.response_headers["status"] = {"Retry-After": "120"}
        now = [0.0]
        sleeps: list[float] = []
        with (
            mock.patch.object(MODULE.time, "monotonic", side_effect=lambda: now[0]),
            mock.patch.object(MODULE.time, "sleep", side_effect=sleeps.append),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                MODULE.poll_task_until_success(
                    base_url=self.stub.base_url,
                    task_id="ra-1",
                    token="secret-token",
                    deadline=90.0,
                )
        self.assertIn("429", str(ctx.exception))
        self.assertEqual(sleeps, [])

        # Retry-After HTTP-date and Retry-After: 0 parsing
        base_now = datetime(2026, 12, 29, 4, 0, 0, tzinfo=timezone.utc)
        future_hdr = email.utils.format_datetime(base_now + timedelta(seconds=75), usegmt=True)
        with mock.patch.object(MODULE.time, "time", return_value=base_now.timestamp()):
            parsed_date = MODULE._parse_retry_after({"Retry-After": future_hdr})
        self.assertIsNotNone(parsed_date)
        self.assertAlmostEqual(parsed_date or 0.0, 75.0, places=1)
        self.assertEqual(MODULE._parse_retry_after({"Retry-After": "120"}), 120.0)
        self.assertEqual(MODULE._parse_retry_after({"Retry-After": "0"}), 0.0)
        self.assertIsNone(MODULE._parse_retry_after({"Retry-After": "not-a-date"}))
        self.assertIsNone(MODULE._parse_retry_after({"Retry-After": "-5"}))

        # Retry-After: 0 retries immediately without substituting default backoff
        self.stub._status_index = 0
        self.stub.status_responses = [
            (429, {"detail": "Retry now"}),
            (200, {"task_id": "ra-0", "state": "SUCCESS"}),
        ]
        self.stub.response_headers["status"] = {"Retry-After": "0"}
        sleeps.clear()
        with (
            mock.patch.object(MODULE.time, "sleep", side_effect=sleeps.append),
        ):
            payload = MODULE.poll_task_until_success(
                base_url=self.stub.base_url,
                task_id="ra-0",
                token="secret-token",
                deadline=MODULE.time.monotonic() + 30.0,
            )
        self.assertEqual(payload["state"], "SUCCESS")
        self.assertEqual(sleeps, [0.0])

    def test_bounded_incremental_read1_and_per_attempt_socket_cap(self) -> None:
        now = [0.0]
        timeouts_seen: list[float] = []

        class _FakeSock:
            def settimeout(self, value: float) -> None:
                timeouts_seen.append(value)

        class _FakeRaw:
            def __init__(self) -> None:
                self._sock = _FakeSock()

        class _FakeFP:
            def __init__(self) -> None:
                self.raw = _FakeRaw()

        class _SlowIncrementalResponse:
            def __init__(self) -> None:
                self.fp = _FakeFP()
                self.headers = {}
                self._calls = 0

            def read1(self, _size: int = -1) -> bytes:
                self._calls += 1
                now[0] += 0.6
                return b"x"

            def read(self, _size: int = -1) -> bytes:
                raise AssertionError("read1() must be preferred over buffered read()")

        # Deadline of 2.0s triggers right after crossing 2.0s (not after 6.5s)
        slow_resp = _SlowIncrementalResponse()
        with mock.patch.object(MODULE.time, "monotonic", side_effect=lambda: now[0]):
            with self.assertRaises(RuntimeError) as ctx:
                MODULE._read_response_bounded(
                    slow_resp,
                    deadline=2.0,
                    timeout_cap=20.0,
                    timeout_message="bounded read timed out",
                )
        self.assertIn("bounded read timed out", str(ctx.exception))
        self.assertLessEqual(now[0], 2.5)
        self.assertGreaterEqual(slow_resp._calls, 3)

        # Socket timeout stays capped at timeout_cap (20.0s) even when 500s remain
        timeouts_seen.clear()
        now[0] = 0.0

        class _QuickResponse:
            def __init__(self) -> None:
                self.fp = _FakeFP()
                self.headers = {"Content-Length": "2"}
                self._done = False

            def read1(self, _size: int = -1) -> bytes:
                if self._done:
                    return b""
                self._done = True
                return b"{}"

        with mock.patch.object(MODULE.time, "monotonic", side_effect=lambda: now[0]):
            data = MODULE._read_response_bounded(
                _QuickResponse(),
                deadline=500.0,
                timeout_cap=20.0,
                timeout_message="unused",
            )
        self.assertEqual(data, b"{}")
        self.assertTrue(timeouts_seen)
        self.assertTrue(all(t <= 20.0 for t in timeouts_seen), msg=f"timeouts={timeouts_seen}")

    def test_successful_result_rejects_reflected_auth_token(self) -> None:
        token = "secret-reflect-token-999"
        self.stub.status_responses = [
            (200, {"task_id": "reflect-1", "state": "SUCCESS"}),
        ]
        # Case 1: reflected in txt field (stdout)
        self.stub.result_response = (200, {"txt": f"doc text leaked {token} here"})
        proc_txt = self.run_cli(
            ["--task-id", "reflect-1", "--poll-interval", "0.01"],
            env_overrides={"UNSTRUCTURED_AUTH_TOKEN": token},
        )
        self.assertEqual(proc_txt.returncode, 1)
        self.assertNotIn(token, proc_txt.stdout)
        self.assertNotIn(token, proc_txt.stderr)
        self.assertIn("authentication token", proc_txt.stderr.lower())

        # Case 2: reflected in result[].text fallback (--output must not be written)
        self.stub._status_index = 0
        self.stub.result_response = (
            200,
            {"result": [{"text": f"chunk leaked {token}", "page_number": 1}]},
        )
        out_path = Path(self.temp_dir.name) / "must-not-exist.txt"
        proc_chunks = self.run_cli(
            ["--task-id", "reflect-1", "--output", str(out_path), "--poll-interval", "0.01"],
            env_overrides={"UNSTRUCTURED_AUTH_TOKEN": token},
        )
        self.assertEqual(proc_chunks.returncode, 1)
        self.assertNotIn(token, proc_chunks.stdout)
        self.assertNotIn(token, proc_chunks.stderr)
        self.assertFalse(out_path.exists())

    def test_max_length_and_quote_heavy_idempotency_key_recovery_not_truncated(self) -> None:
        max_key = "k" * 200
        quote_key = "'q" * 50  # 100 chars, expands heavily under shlex.quote
        self.stub.submit_response = (
            503,
            {"detail": {"publication": "uncertain", "receipt": "/receipts/two-stage"}},
        )
        for key in (max_key, quote_key):
            proc = self.run_cli(
                [
                    "--file",
                    str(self.sample_pdf),
                    "--mode",
                    "two-stage",
                    "--tier",
                    "flash",
                    "--priority",
                    "urgent",
                    f"--idempotency-key={key}",
                ]
            )
            self.assertEqual(proc.returncode, 1)
            expected_flag = f"--idempotency-key={shlex.quote(key)}"
            self.assertEqual(proc.stderr.count(expected_flag), 2, msg=proc.stderr)
            self.assertIn(
                f"{expected_flag} --mode two-stage --tier flash --priority urgent",
                proc.stderr,
            )
            parsed = MODULE.parse_args(
                shlex.split(f"{expected_flag} --mode two-stage --tier flash --priority urgent")
            )
            self.assertEqual(parsed.idempotency_key, key)
            self.assertEqual(parsed.mode, "two-stage")
            self.assertEqual(parsed.tier, "flash")
            self.assertEqual(parsed.priority, "urgent")

    def test_http_error_stalled_body_respects_socket_timeout_cap(self) -> None:
        from urllib.error import HTTPError

        s_client, s_server = socket.socketpair()
        s_client.settimeout(0.4)

        def send_headers_and_stall() -> None:
            try:
                s_server.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Content-Length: 100\r\n\r\n"
                )
                MODULE.time.sleep(0.5)
            except OSError:
                pass
            finally:
                s_server.close()

        thread = threading.Thread(target=send_headers_and_stall, daemon=True)
        thread.start()
        resp = http.client.HTTPResponse(s_client)
        try:
            resp.begin()
            err = HTTPError(
                "http://127.0.0.1/mineru/task",
                503,
                "Service Unavailable",
                resp.headers,
                resp,
            )
            start = MODULE.time.monotonic()
            with mock.patch.object(MODULE, "STATUS_HTTP_TIMEOUT_CAP", 0.05):
                try:
                    msg = MODULE.parse_api_error(
                        err,
                        deadline=start + 0.08,
                        timeout_message="error body timed out",
                    )
                    self.assertIn("503", msg)
                except RuntimeError as exc:
                    self.assertIn("timed out", str(exc).lower())
            elapsed = MODULE.time.monotonic() - start
            self.assertLess(elapsed, 0.22, msg=f"HTTPError stalled for {elapsed:.3f}s")
        finally:
            resp.close()
            s_client.close()

    def test_chunked_http_response_fragmented_framing_enforces_deadline(self) -> None:
        s_client, s_server = socket.socketpair()
        s_client.settimeout(1.0)

        def send_fragmented_chunks() -> None:
            try:
                s_server.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
                for part in (b"4", b"\r", b"\n", b"a", b"b", b"c", b"d", b"\r\n", b"0\r\n\r\n"):
                    MODULE.time.sleep(0.05)
                    s_server.sendall(part)
            except OSError:
                pass
            finally:
                s_server.close()

        thread = threading.Thread(target=send_fragmented_chunks, daemon=True)
        thread.start()
        resp = http.client.HTTPResponse(s_client)
        try:
            resp.begin()
            start = MODULE.time.monotonic()
            with self.assertRaises((RuntimeError, TimeoutError)):
                MODULE._read_response_bounded(
                    resp,
                    deadline=start + 0.12,
                    timeout_cap=5.0,
                    timeout_message="chunked deadline exceeded",
                )
            elapsed = MODULE.time.monotonic() - start
            self.assertLess(elapsed, 0.20, msg=f"Chunked read exceeded deadline: {elapsed:.3f}s")
        finally:
            resp.close()
            s_client.close()


if __name__ == "__main__":
    unittest.main()
