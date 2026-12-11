"""Tests for AsyncInboxFound (all endpoints, polling, retries, zero-dep fallback, and httpx backend)."""

from __future__ import annotations

import asyncio
import json

import pytest

from inboxfound import (
    AsyncInboxFound,
    BatchProgress,
    DefaultAsyncTransport,
    RateLimitError,
    TransportRequest,
    TransportResponse,
    VerifyBatchInput,
)

from conftest import (
    TEST_BASE_URL,
    TEST_TOKEN,
    json_response,
    sample_account_payload,
    sample_find_job,
    sample_verify_job,
)


def test_async_client_all_endpoints_and_polling() -> None:
    async def scenario() -> None:
        calls: list[TransportRequest] = []
        progress_log: list[BatchProgress] = []
        poll_count = [0]

        async def transport(req: TransportRequest) -> TransportResponse:
            calls.append(req)
            if req.url.endswith("/api/v1/account"):
                return json_response(sample_account_payload())
            if "/api/v1/find/batch" in req.url:
                items = json.loads(req.body.decode("utf-8"))["jobs"]
                return json_response(
                    {
                        "results": [
                            {
                                "key": i["key"],
                                "name": i["name"],
                                "domain": i["domain"],
                                "job": sample_find_job(job_id="f-1", execution_state="complete"),
                                "error": None,
                            }
                            for i in items
                        ]
                    },
                    status_code=202,
                )
            if "/api/v1/find" in req.url:
                return json_response(sample_find_job(job_id="f-single"), status_code=200)
            if "/api/v1/verify/batch" in req.url:
                items = json.loads(req.body.decode("utf-8"))["jobs"]
                return json_response(
                    {
                        "results": [
                            {
                                "key": i["key"],
                                "email": i["email"],
                                "job": sample_verify_job(
                                    job_id="v-batch-1",
                                    email=i["email"],
                                    execution_state="queued",
                                    include_result=False,
                                ),
                                "error": None,
                            }
                            for i in items
                        ]
                    },
                    status_code=202,
                )
            if "/api/v1/verify" in req.url:
                return json_response(
                    sample_verify_job(job_id="v-single", execution_state="queued", include_result=False),
                    status_code=202,
                )
            if "/api/v1/jobs/batch" in req.url:
                ids = json.loads(req.body.decode("utf-8"))["ids"]
                return json_response(
                    {
                        "jobs": [
                            sample_verify_job(
                                job_id=jid,
                                email="jordan@example.com",
                                execution_state="complete",
                                status="valid",
                                reason="profile_linked",
                                catch_all=True,
                            )
                            for jid in ids
                        ]
                    }
                )
            if "/api/v1/jobs/v-single" in req.url:
                poll_count[0] += 1
                return json_response(
                    sample_verify_job(job_id="v-single", execution_state="complete", status="valid")
                )
            raise AssertionError(f"Unexpected URL: {req.url}")

        async def fake_sleep(_: float) -> None:
            return None

        async def on_progress(p: BatchProgress) -> None:
            progress_log.append(p)

        async with AsyncInboxFound(
            api_key=TEST_TOKEN,
            base_url=TEST_BASE_URL,
            transport=transport,
            poll_interval=0.0,
            batch_poll_interval=0.0,
            _sleep=fake_sleep,
        ) as client:
            acct = await client.account()
            assert acct.id == "acct-test-001"

            found = await client.find("example.com", name="Rachel Okafor")
            assert found.status == "found"

            verified = await client.verify("rachel@example.com")
            assert verified.status == "valid"
            assert poll_count[0] == 1

            skipped = await client.verify(
                "rachel@example.com",
                upstream_status="valid",
                only_catch_all_or_risky=True,
            )
            assert skipped.skipped_upstream is True
            assert skipped.charged_micros == 0

            single_job = await client.get_job("v-single")
            assert single_job.id == "v-single"

            fbatch = await client.find_batch([{"name": "Rachel Okafor", "domain": "example.com"}])
            assert fbatch.completed_count == 1

            vbatch = await client.verify_batch(
                [
                    VerifyBatchInput(email="rachel@example.com", upstream_status="deliverable"),
                    VerifyBatchInput(email="jordan@example.com", upstream_status="catch_all"),
                ],
                only_catch_all_or_risky=True,
                on_progress=on_progress,
            )
            assert vbatch.skipped_upstream_count == 1
            assert vbatch.submitted_count == 1
            assert vbatch.results[1].status == "valid"
            assert len(progress_log) >= 2

    asyncio.run(scenario())


def test_async_429_retry_after_and_zero_dependency_thread_fallback() -> None:
    async def scenario() -> None:
        sleeps: list[float] = []
        attempts = [0]

        def sync_stub(req: TransportRequest) -> TransportResponse:
            attempts[0] += 1
            if attempts[0] == 1:
                return json_response(
                    {"error": "rate_limit_exceeded", "requestId": "req-async-429"},
                    status_code=429,
                    headers={"Retry-After": "3"},
                )
            return json_response(sample_account_payload())

        async def fake_sleep(dt: float) -> None:
            sleeps.append(dt)

        fallback_transport = DefaultAsyncTransport(use_httpx=False, sync_fallback=sync_stub)
        assert fallback_transport.backend == "urllib_thread"

        async with AsyncInboxFound(
            api_key=TEST_TOKEN,
            base_url=TEST_BASE_URL,
            transport=fallback_transport,
            max_retries=2,
            _sleep=fake_sleep,
        ) as client:
            assert client.transport_backend == "urllib_thread"
            acct = await client.account()
            assert acct.id == "acct-test-001"
            assert attempts[0] == 2
            assert sleeps == [3.0]

        # Also test exhausting retries raises RateLimitError
        async def always_429(req: TransportRequest) -> TransportResponse:
            return json_response(
                {"error": "rate_limit_exceeded", "requestId": "req-async-429-end"},
                status_code=429,
                headers={"Retry-After": "9"},
            )

        async with AsyncInboxFound(
            api_key=TEST_TOKEN,
            base_url=TEST_BASE_URL,
            transport=always_429,
            max_retries=1,
            _sleep=fake_sleep,
        ) as client2:
            with pytest.raises(RateLimitError) as exc_info:
                await client2.account()
            assert exc_info.value.retry_after == 9.0

    asyncio.run(scenario())
