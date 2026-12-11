"""Tests for the synchronous InboxFound client (all single endpoints, polling, retries, errors)."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import pytest

from inboxfound import (
    AuthenticationError,
    ConflictError,
    InboxFound,
    InboxFoundError,
    InsufficientBalanceError,
    NotFoundError,
    RateLimitError,
    ServerError,
    TimeoutError as InboxFoundTimeoutError,
    TransportRequest,
    TransportResponse,
    ValidationError,
)

from conftest import (
    TEST_BASE_URL,
    TEST_TOKEN,
    json_response,
    sample_account_payload,
    sample_find_job,
    sample_verify_job,
)


def test_client_requires_api_key_and_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("INBOXFOUND_API_KEY", raising=False)
    with pytest.raises(AuthenticationError) as exc_info:
        InboxFound()
    assert exc_info.value.code == "missing_api_key"

    monkeypatch.setenv("INBOXFOUND_API_KEY", TEST_TOKEN)
    with InboxFound(base_url=f"{TEST_BASE_URL}/", user_agent="custom-agent/1.0") as client:
        assert client.base_url == TEST_BASE_URL
        assert client.user_agent == "custom-agent/1.0"
        assert TEST_TOKEN not in repr(client)


def test_account_endpoint() -> None:
    seen: list[TransportRequest] = []

    def transport(req: TransportRequest) -> TransportResponse:
        seen.append(req)
        return json_response(sample_account_payload())

    with InboxFound(api_key=TEST_TOKEN, base_url=TEST_BASE_URL, transport=transport) as client:
        info = client.account()

    assert len(seen) == 1
    assert seen[0].method == "GET"
    assert seen[0].url == f"{TEST_BASE_URL}/api/v1/account"
    assert seen[0].headers["Authorization"] == f"Bearer {TEST_TOKEN}"
    assert info.available_micros == 5_000_000
    assert info.rates.verify_micros == 2000


def test_find_with_name_and_first_last_and_validation() -> None:
    seen: list[TransportRequest] = []

    def transport(req: TransportRequest) -> TransportResponse:
        seen.append(req)
        return json_response(
            sample_find_job(),
            headers={"Idempotency-Key": "server-echoed-idem-key-0001"},
        )

    with InboxFound(api_key=TEST_TOKEN, base_url=TEST_BASE_URL, transport=transport) as client:
        res1 = client.find("example.com", name="Rachel Okafor", idempotency_key="client-idem-key-0001")
        res2 = client.find("example.com", first_name="Rachel", last_name="Okafor")

        with pytest.raises(ValidationError):
            client.find("example.com")
        with pytest.raises(ValidationError):
            client.find("example.com", name="Rachel Okafor", first_name="Rachel", last_name="Okafor")
        with pytest.raises(ValidationError):
            client.find("", name="Rachel Okafor")

    assert res1.status == "found"
    assert res1.email == "r.okafor@example.com"
    assert res1.idempotency_key == "server-echoed-idem-key-0001"
    assert seen[0].headers["Idempotency-Key"] == "client-idem-key-0001"
    assert json.loads(seen[0].body.decode("utf-8")) == {"name": "Rachel Okafor", "domain": "example.com"}
    assert "wait=true" in seen[0].url

    assert res2.status == "found"
    assert json.loads(seen[1].body.decode("utf-8")) == {
        "first_name": "Rachel",
        "last_name": "Okafor",
        "domain": "example.com",
    }


def test_find_and_verify_auto_poll_on_202() -> None:
    calls: list[TransportRequest] = []
    sleeps: list[float] = []

    def transport(req: TransportRequest) -> TransportResponse:
        calls.append(req)
        if req.method == "POST" and "/api/v1/verify" in req.url:
            return json_response(
                sample_verify_job(execution_state="queued", include_result=False),
                status_code=202,
                headers={"Idempotency-Key": "verify-idem-key-0001"},
            )
        if len(calls) == 2:
            return json_response(
                sample_verify_job(execution_state="running", include_result=False),
                status_code=200,
            )
        return json_response(
            sample_verify_job(
                execution_state="complete",
                status="valid",
                reason="profile_linked",
                catch_all=True,
            ),
            status_code=200,
        )

    client = InboxFound(
        api_key=TEST_TOKEN,
        base_url=TEST_BASE_URL,
        transport=transport,
        poll_interval=0.5,
        _sleep=sleeps.append,
    )
    job = client.verify("rachel@example.com")

    assert len(calls) == 3
    assert calls[0].method == "POST"
    assert calls[1].method == "GET"
    assert "/api/v1/jobs/3f6b1c2e-8d47-4a0b-9e21-6c5d4b3a2f10" in calls[1].url
    assert parse_qs(urlparse(calls[1].url).query) == {"wait": ["true"]}
    assert job.execution_state == "complete"
    assert job.status == "valid"
    assert job.result is not None
    assert job.result.reason == "profile_linked"
    assert job.idempotency_key == "verify-idem-key-0001"
    assert len(sleeps) == 1


def test_poll_stops_on_review_and_incomplete_and_respects_no_poll() -> None:
    calls: list[TransportRequest] = []

    def transport(req: TransportRequest) -> TransportResponse:
        calls.append(req)
        if req.method == "POST":
            return json_response(
                sample_find_job(execution_state="queued", include_result=False),
                status_code=202,
            )
        return json_response(
            sample_find_job(execution_state="review", include_result=False),
            status_code=200,
        )

    client = InboxFound(
        api_key=TEST_TOKEN,
        base_url=TEST_BASE_URL,
        transport=transport,
        _sleep=lambda _: None,
    )
    # poll=False returns 202 queued immediately
    queued = client.find("example.com", name="Rachel Okafor", poll=False)
    assert queued.execution_state == "queued"
    assert len(calls) == 1

    # poll=True stops immediately when job enters `review` (never resubmits)
    reviewed = client.find("example.com", name="Rachel Okafor", poll=True)
    assert reviewed.execution_state == "review"
    assert reviewed.is_terminal is True
    assert len(calls) == 3


def test_poll_timeout_raises_timeout_error() -> None:
    now = [0.0]

    def monotonic() -> float:
        return now[0]

    def sleep(dt: float) -> None:
        now[0] += dt

    def transport(req: TransportRequest) -> TransportResponse:
        now[0] += 1.0
        return json_response(
            sample_verify_job(execution_state="running", include_result=False),
            status_code=202 if req.method == "POST" else 200,
        )

    client = InboxFound(
        api_key=TEST_TOKEN,
        base_url=TEST_BASE_URL,
        transport=transport,
        poll_interval=1.0,
        _sleep=sleep,
        _monotonic=monotonic,
    )
    with pytest.raises(InboxFoundTimeoutError) as exc_info:
        client.verify("rachel@example.com", max_poll_seconds=2.5)
    assert exc_info.value.code == "poll_timeout"


def test_verify_catch_all_second_pass_local_zero_dollar_skip() -> None:
    calls: list[TransportRequest] = []

    def transport(req: TransportRequest) -> TransportResponse:
        calls.append(req)
        return json_response(sample_verify_job(email="jordan@example.com", status="valid", reason="profile_linked"))

    client = InboxFound(api_key=TEST_TOKEN, base_url=TEST_BASE_URL, transport=transport)

    # Decided valid -> local $0 short-circuit, zero HTTP calls
    skipped_valid = client.verify(
        "rachel@example.com",
        upstream_status="deliverable",
        only_catch_all_or_risky=True,
    )
    assert skipped_valid.skipped_upstream is True
    assert skipped_valid.charged_micros == 0
    assert skipped_valid.status == "valid"
    assert skipped_valid.upstream_status == "deliverable"
    assert skipped_valid.result is not None
    assert skipped_valid.result.reason == "upstream_decided"
    assert len(calls) == 0

    # Decided invalid -> local $0 short-circuit, zero HTTP calls
    skipped_invalid = client.verify(
        "bounce@example.com",
        upstream_status="undeliverable",
        only_catch_all_or_risky=True,
    )
    assert skipped_invalid.skipped_upstream is True
    assert skipped_invalid.charged_micros == 0
    assert skipped_invalid.status == "invalid"
    assert len(calls) == 0

    # Catch-all -> calls API, and body does NOT contain extra properties
    verified = client.verify(
        "jordan@example.com",
        upstream_status="catch_all",
        only_catch_all_or_risky=True,
    )
    assert verified.skipped_upstream is False
    assert verified.charged_micros == 2000
    assert verified.status == "valid"
    assert verified.upstream_status == "catch_all"
    assert len(calls) == 1
    assert json.loads(calls[0].body.decode("utf-8")) == {"email": "jordan@example.com"}


def test_retry_pending_408_handling_and_wait_clamping() -> None:
    calls: list[TransportRequest] = []

    def transport(req: TransportRequest) -> TransportResponse:
        calls.append(req)
        return json_response(
            sample_verify_job(execution_state="running", include_result=False),
            status_code=408,
            headers={"Retry-After": "15"},
        )

    client = InboxFound(api_key=TEST_TOKEN, base_url=TEST_BASE_URL, transport=transport)
    job = client.get_job("3f6b1c2e-8d47-4a0b-9e21-6c5d4b3a2f10", wait=99, retry_pending=True)
    assert job.execution_state == "running"
    qs = parse_qs(urlparse(calls[0].url).query)
    assert qs == {"wait": ["25"], "retry_pending": ["true"]}

    with pytest.raises(ValidationError):
        client.get_job("3f6b1c2e-8d47-4a0b-9e21-6c5d4b3a2f10", wait=False, retry_pending=True)


def test_rate_limit_429_honors_retry_after_and_retries() -> None:
    attempts = [0]
    sleeps: list[float] = []

    def transport(req: TransportRequest) -> TransportResponse:
        attempts[0] += 1
        if attempts[0] == 1:
            return json_response(
                {"error": "rate_limit_exceeded", "requestId": "req-429-1"},
                status_code=429,
                headers={"Retry-After": "7"},
            )
        return json_response(sample_account_payload())

    client = InboxFound(
        api_key=TEST_TOKEN,
        base_url=TEST_BASE_URL,
        max_retries=2,
        transport=transport,
        _sleep=sleeps.append,
    )
    info = client.account()
    assert info.id == "acct-test-001"
    assert attempts[0] == 2
    assert sleeps == [7.0]


def test_rate_limit_exhausted_raises_rate_limit_error() -> None:
    sleeps: list[float] = []

    def transport(req: TransportRequest) -> TransportResponse:
        return json_response(
            {"error": "rate_limit_exceeded", "requestId": "req-429-x"},
            status_code=429,
            headers={"Retry-After": "12"},
        )

    client = InboxFound(
        api_key=TEST_TOKEN,
        base_url=TEST_BASE_URL,
        max_retries=2,
        transport=transport,
        _sleep=sleeps.append,
    )
    with pytest.raises(RateLimitError) as exc_info:
        client.account()
    assert exc_info.value.status_code == 429
    assert exc_info.value.retry_after == 12.0
    assert exc_info.value.code == "rate_limit_exceeded"
    assert exc_info.value.request_id == "req-429-x"
    assert sleeps == [12.0, 12.0]


def test_5xx_retries_with_exponential_backoff() -> None:
    attempts = [0]
    sleeps: list[float] = []

    def transport(req: TransportRequest) -> TransportResponse:
        attempts[0] += 1
        if attempts[0] <= 2:
            return json_response(
                {"error": "engine_temporarily_unavailable", "requestId": f"req-503-{attempts[0]}"},
                status_code=503,
            )
        return json_response(sample_account_payload())

    client = InboxFound(
        api_key=TEST_TOKEN,
        base_url=TEST_BASE_URL,
        max_retries=3,
        transport=transport,
        _sleep=sleeps.append,
    )
    info = client.account()
    assert info.id == "acct-test-001"
    assert attempts[0] == 3
    assert len(sleeps) == 2
    assert 0.25 <= sleeps[0] <= 0.5
    assert 0.5 <= sleeps[1] <= 1.0


@pytest.mark.parametrize(
    ("status_code", "error_code", "expected_cls"),
    [
        (400, "invalid_email", ValidationError),
        (401, "valid_api_key_required", AuthenticationError),
        (402, "insufficient_funds", InsufficientBalanceError),
        (403, "key_scope_denied", AuthenticationError),
        (404, "job_not_found", NotFoundError),
        (409, "idempotency_conflict", ConflictError),
        (413, "request_too_large", ValidationError),
        (500, "internal_error", ServerError),
    ],
)
def test_typed_http_exceptions(
    status_code: int,
    error_code: str,
    expected_cls: type[InboxFoundError],
) -> None:
    attempts = [0]

    def transport(req: TransportRequest) -> TransportResponse:
        attempts[0] += 1
        return json_response(
            {"error": error_code, "requestId": "req-err-1"},
            status_code=status_code,
        )

    client = InboxFound(
        api_key=TEST_TOKEN,
        base_url=TEST_BASE_URL,
        max_retries=2,
        transport=transport,
        _sleep=lambda _: None,
    )
    with pytest.raises(expected_cls) as exc_info:
        client.account()

    assert exc_info.value.status_code == status_code
    assert exc_info.value.code == error_code
    assert exc_info.value.request_id == "req-err-1"
    # Non-5xx/non-429 errors must NOT retry
    if status_code < 500:
        assert attempts[0] == 1
    else:
        assert attempts[0] == 3
