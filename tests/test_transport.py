"""Hermetic loopback HTTP transport tests for UrllibTransport and DefaultAsyncTransport."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import threading
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterator

import pytest

from inboxfound import AsyncInboxFound, AuthenticationError, InboxFound
from inboxfound.exceptions import parse_retry_after

from conftest import TEST_TOKEN, sample_account_payload, sample_verify_job


class _LoopbackHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _send_json(self, status: int, payload: dict[str, object], headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if headers:
            for k, v in headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.headers.get("Authorization") != f"Bearer {TEST_TOKEN}":
            self._send_json(401, {"error": "valid_api_key_required", "requestId": "req-unauth"})
            return
        if self.path == "/api/v1/account":
            self._send_json(200, sample_account_payload())
            return
        self._send_json(404, {"error": "not_found", "requestId": "req-404"})

    def do_POST(self) -> None:
        if self.headers.get("Authorization") != f"Bearer {TEST_TOKEN}":
            self._send_json(401, {"error": "valid_api_key_required", "requestId": "req-unauth"})
            return
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length)
        data = json.loads(raw_body.decode("utf-8"))
        if self.path.startswith("/api/v1/verify"):
            self._send_json(
                200,
                sample_verify_job(email=data["email"], status="valid", reason="recipient_accepted"),
                headers={"Idempotency-Key": "loopback-idem-key-0001"},
            )
            return
        self._send_json(404, {"error": "not_found", "requestId": "req-404"})


@pytest.fixture()
def loopback_base_url() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _LoopbackHandler)
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_parse_retry_after_formats() -> None:
    assert parse_retry_after(None) is None
    assert parse_retry_after("") is None
    assert parse_retry_after("15") == 15.0
    assert parse_retry_after("2.5") == 2.5
    assert parse_retry_after("not-a-date") is None

    future = datetime.now(timezone.utc) + timedelta(seconds=10)
    parsed = parse_retry_after(format_datetime(future, usegmt=True))
    assert parsed is not None
    assert 5.0 <= parsed <= 12.0


def test_urllib_transport_loopback_sync(loopback_base_url: str) -> None:
    with InboxFound(api_key=TEST_TOKEN, base_url=loopback_base_url) as client:
        acct = client.account()
        assert acct.id == "acct-test-001"
        res = client.verify("rachel@example.com")
        assert res.status == "valid"
        assert res.idempotency_key == "loopback-idem-key-0001"

    with InboxFound(api_key="wrong_test_token", base_url=loopback_base_url) as bad_client:
        with pytest.raises(AuthenticationError) as exc_info:
            bad_client.account()
        assert exc_info.value.status_code == 401
        assert exc_info.value.code == "valid_api_key_required"


def test_async_transport_loopback_thread_and_httpx(loopback_base_url: str) -> None:
    async def run_check(use_httpx: bool) -> None:
        async with AsyncInboxFound(
            api_key=TEST_TOKEN,
            base_url=loopback_base_url,
            use_httpx=use_httpx,
        ) as client:
            expected_backend = (
                "httpx"
                if (use_httpx and importlib.util.find_spec("httpx") is not None)
                else "urllib_thread"
            )
            assert client.transport_backend == expected_backend
            acct = await client.account()
            assert acct.id == "acct-test-001"
            res = await client.verify("rachel@example.com")
            assert res.status == "valid"
            assert res.idempotency_key == "loopback-idem-key-0001"

    asyncio.run(run_check(use_httpx=False))
    asyncio.run(run_check(use_httpx=True))
