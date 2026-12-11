"""Tests for batch endpoints: >20 jobs/batch chunking, >1,000 submit chunking, polling, and $0 upstream skips."""

from __future__ import annotations

import json
import re

from inboxfound import (
    BatchProgress,
    FindBatchInput,
    InboxFound,
    TransportRequest,
    TransportResponse,
    VerifyBatchInput,
)

from conftest import (
    TEST_BASE_URL,
    TEST_TOKEN,
    json_response,
    sample_find_job,
    sample_verify_job,
)

KEY_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{16,100}$")


def test_get_jobs_batch_chunks_by_20_and_preserves_order_and_duplicates() -> None:
    calls: list[list[str]] = []

    def transport(req: TransportRequest) -> TransportResponse:
        assert req.method == "POST"
        assert req.url.endswith("/api/v1/jobs/batch")
        payload = json.loads(req.body.decode("utf-8"))
        ids = payload["ids"]
        assert 1 <= len(ids) <= 20
        calls.append(ids)
        return json_response(
            {
                "jobs": [
                    sample_verify_job(job_id=jid, email=f"{jid}@example.com")
                    for jid in ids
                ]
            }
        )

    client = InboxFound(api_key=TEST_TOKEN, base_url=TEST_BASE_URL, transport=transport)

    empty = client.get_jobs_batch([])
    assert empty.jobs == []
    assert empty.chunks == 0
    assert calls == []

    # 45 IDs including a duplicate
    job_ids = [f"job-{i:03d}" for i in range(44)] + ["job-000"]
    resp = client.get_jobs_batch(job_ids)
    assert resp.chunks == 3
    assert [len(c) for c in calls] == [20, 20, 5]
    assert [j.id for j in resp.jobs] == job_ids
    assert resp.all_terminal is True


def test_find_batch_chunks_over_1000_generates_deterministic_keys_and_polls() -> None:
    submit_chunks: list[int] = []
    poll_calls: list[int] = []
    progress_events: list[BatchProgress] = []
    jobs_store: dict[str, dict[str, object]] = {}

    def transport(req: TransportRequest) -> TransportResponse:
        if req.url.endswith("/api/v1/find/batch"):
            payload = json.loads(req.body.decode("utf-8"))
            items = payload["jobs"]
            submit_chunks.append(len(items))
            results = []
            for item in items:
                assert set(item.keys()) == {"key", "name", "domain"}
                assert KEY_PATTERN.match(item["key"])
                if item["domain"] == "gmail.com":
                    results.append(
                        {
                            "key": item["key"],
                            "name": item["name"],
                            "domain": item["domain"],
                            "job": None,
                            "error": "personal_provider_find_not_supported",
                        }
                    )
                    continue
                jid = f"find-job-{len(jobs_store):04d}"
                # Mark first 25 jobs queued to verify chunked batch polling (>20 IDs)
                is_pending = len(jobs_store) < 25
                jobs_store[jid] = sample_find_job(
                    job_id=jid,
                    email=f"user{len(jobs_store)}@{item['domain']}",
                    domain=item["domain"],
                    execution_state="complete",
                )
                initial = (
                    sample_find_job(
                        job_id=jid,
                        domain=item["domain"],
                        execution_state="queued",
                        include_result=False,
                    )
                    if is_pending
                    else jobs_store[jid]
                )
                results.append(
                    {
                        "key": item["key"],
                        "name": item["name"],
                        "domain": item["domain"],
                        "job": initial,
                        "error": None,
                    }
                )
            return json_response({"results": results}, status_code=202)

        if req.url.endswith("/api/v1/jobs/batch"):
            ids = json.loads(req.body.decode("utf-8"))["ids"]
            poll_calls.append(len(ids))
            return json_response({"jobs": [jobs_store[jid] for jid in ids]})

        raise AssertionError(f"Unexpected URL: {req.url}")

    items: list[object] = [
        FindBatchInput(domain="example.com", first_name="Rachel", last_name="Okafor")
    ] + [
        {"name": f"Person {i}", "domain": "example.org"}
        for i in range(1, 1004)
    ] + [
        {"name": "Sam Patel", "domain": "gmail.com"}
    ]
    assert len(items) == 1005

    client = InboxFound(
        api_key=TEST_TOKEN,
        base_url=TEST_BASE_URL,
        transport=transport,
        batch_poll_interval=0.0,
        _sleep=lambda _: None,
    )
    resp = client.find_batch(items, poll=True, on_progress=progress_events.append)  # type: ignore[arg-type]

    assert resp.chunks == 2
    assert submit_chunks == [1000, 5]
    assert poll_calls == [20, 5]
    assert resp.total_count == 1005
    assert resp.error_count == 1
    assert resp.results[-1].error == "personal_provider_find_not_supported"
    assert resp.results[0].name == "Rachel Okafor"
    assert resp.all_terminal is True
    assert resp.completed_count == 1004
    assert len(progress_events) >= 2
    assert progress_events[-1].pending == 0


def test_verify_batch_local_zero_dollar_skip_and_order_preservation() -> None:
    submitted_payloads: list[list[dict[str, str]]] = []
    poll_round = [0]

    def transport(req: TransportRequest) -> TransportResponse:
        if req.url.endswith("/api/v1/verify/batch"):
            items = json.loads(req.body.decode("utf-8"))["jobs"]
            submitted_payloads.append(items)
            results = []
            for idx, item in enumerate(items):
                assert set(item.keys()) == {"key", "email"}
                assert KEY_PATTERN.match(item["key"])
                results.append(
                    {
                        "key": item["key"],
                        "email": item["email"],
                        "job": sample_verify_job(
                            job_id=f"ver-{idx}",
                            email=item["email"],
                            execution_state="queued",
                            include_result=False,
                        ),
                        "error": None,
                    }
                )
            return json_response({"results": results}, status_code=202)

        if req.url.endswith("/api/v1/jobs/batch"):
            poll_round[0] += 1
            ids = json.loads(req.body.decode("utf-8"))["ids"]
            jobs = []
            for jid in ids:
                if poll_round[0] == 1:
                    jobs.append(sample_verify_job(job_id=jid, execution_state="running", include_result=False))
                else:
                    status = "valid" if jid == "ver-0" else "catch_all"
                    reason = "profile_linked" if status == "valid" else "catch_all_domain"
                    jobs.append(
                        sample_verify_job(
                            job_id=jid,
                            email="jordan@example.com" if jid == "ver-0" else "alex@example.org",
                            execution_state="complete",
                            status=status,
                            reason=reason,
                            catch_all=True,
                        )
                    )
            return json_response({"jobs": jobs})

        raise AssertionError(f"Unexpected URL: {req.url}")

    rows = [
        VerifyBatchInput(email="rachel@example.com", upstream_status="valid"),
        VerifyBatchInput(email="jordan@example.com", upstream_status="catch_all"),
        {"email": "bounce@example.com", "upstream_status": "undeliverable"},
        {"email": "alex@example.org", "upstream_status": "risky"},
    ]

    client = InboxFound(
        api_key=TEST_TOKEN,
        base_url=TEST_BASE_URL,
        transport=transport,
        batch_poll_interval=0.0,
        _sleep=lambda _: None,
    )
    resp = client.verify_batch(rows, only_catch_all_or_risky=True, poll=True)

    # Only the 2 catch_all/risky rows hit the API
    assert resp.chunks == 1
    assert len(submitted_payloads) == 1
    assert [i["email"] for i in submitted_payloads[0]] == [
        "jordan@example.com",
        "alex@example.org",
    ]
    assert resp.total_count == 4
    assert resp.skipped_upstream_count == 2
    assert resp.submitted_count == 2
    assert resp.all_terminal is True

    # Exact input order preserved
    assert resp.results[0].email == "rachel@example.com"
    assert resp.results[0].skipped_upstream is True
    assert resp.results[0].charged_micros == 0
    assert resp.results[0].status == "valid"

    assert resp.results[1].email == "jordan@example.com"
    assert resp.results[1].skipped_upstream is False
    assert resp.results[1].charged_micros == 2000
    assert resp.results[1].status == "valid"

    assert resp.results[2].email == "bounce@example.com"
    assert resp.results[2].skipped_upstream is True
    assert resp.results[2].charged_micros == 0
    assert resp.results[2].status == "invalid"

    assert resp.results[3].email == "alex@example.org"
    assert resp.results[3].skipped_upstream is False
    assert resp.results[3].charged_micros == 0
    assert resp.results[3].status == "catch_all"

    assert resp.total_charged_micros == 2000


def test_verify_batch_all_skipped_makes_zero_http_requests() -> None:
    calls: list[TransportRequest] = []

    def transport(req: TransportRequest) -> TransportResponse:
        calls.append(req)
        raise AssertionError("Should not call API when all rows are already decided")

    client = InboxFound(api_key=TEST_TOKEN, base_url=TEST_BASE_URL, transport=transport)
    resp = client.verify_batch(
        [
            {"email": "rachel@example.com", "upstream_status": "valid"},
            {"email": "bad@example.com", "upstream_status": "invalid"},
        ],
        only_catch_all_or_risky=True,
    )
    assert calls == []
    assert resp.chunks == 0
    assert resp.skipped_upstream_count == 2
    assert resp.total_charged_micros == 0


def test_verify_batch_chunks_over_1000_strings() -> None:
    chunk_sizes: list[int] = []

    def transport(req: TransportRequest) -> TransportResponse:
        items = json.loads(req.body.decode("utf-8"))["jobs"]
        chunk_sizes.append(len(items))
        return json_response(
            {
                "results": [
                    {
                        "key": item["key"],
                        "email": item["email"],
                        "job": sample_verify_job(
                            job_id=f"vj-{item['key'][-8:]}",
                            email=item["email"],
                            execution_state="complete",
                        ),
                        "error": None,
                    }
                    for item in items
                ]
            },
            status_code=202,
        )

    emails = [f"user{i}@example.com" for i in range(1003)]
    client = InboxFound(api_key=TEST_TOKEN, base_url=TEST_BASE_URL, transport=transport)
    resp = client.verify_batch(emails, poll=False)
    assert resp.chunks == 2
    assert chunk_sizes == [1000, 3]
    assert resp.total_count == 1003
