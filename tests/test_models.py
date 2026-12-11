"""Tests for frozen dataclass models and forward-compatible serialization."""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from inboxfound import (
    AccountInfo,
    BatchPollResponse,
    BillingInfo,
    FindResult,
    JobResponse,
    VerifyResult,
)

from conftest import sample_account_payload, sample_find_job, sample_verify_job


def test_account_info_parsing_and_forward_compat() -> None:
    payload = sample_account_payload(futureFlag="enabled_v2")
    payload["rates"]["futureRateMicros"] = 500
    info = AccountInfo.from_dict(payload)

    assert info.id == "acct-test-001"
    assert info.currency == "USD"
    assert info.available_micros == 5_000_000
    assert info.available_usd == pytest.approx(5.0)
    assert info.purchased_usd == pytest.approx(4.0)
    assert info.reserved_usd == pytest.approx(0.01)
    assert info.estimates.finds == 625
    assert info.estimates.verifies == 2500
    assert info.rates.find_micros == 8000
    assert info.rates.verify_micros == 2000
    assert info.rates.find_usd == pytest.approx(0.008)
    assert info.rates.verify_usd == pytest.approx(0.002)
    assert info.scopes == ["find", "verify"]
    assert info.raw["futureFlag"] == "enabled_v2"

    serialized = info.to_dict()
    assert serialized["futureFlag"] == "enabled_v2"
    assert serialized["rates"]["futureRateMicros"] == 500
    assert serialized["availableMicros"] == 5_000_000

    with pytest.raises(FrozenInstanceError):
        info.currency = "EUR"  # type: ignore[misc]


def test_verify_job_response_and_billing_info() -> None:
    payload = sample_verify_job(
        email="rachel@example.com",
        status="valid",
        reason="profile_linked",
        catch_all=True,
    )
    payload["future_job_field"] = 42
    payload["result"]["future_result_field"] = "alpha"

    job = JobResponse.from_dict(payload, idempotency_key="idem-key-12345678")
    assert isinstance(job.result, VerifyResult)
    assert isinstance(job.billing_info, BillingInfo)
    assert job.is_terminal is True
    assert job.is_pending is False
    assert job.is_complete is True
    assert job.is_charged is True
    assert job.charged_micros == 2000
    assert job.charged_usd == pytest.approx(0.002)
    assert job.billing_info.state == "charged"
    assert job.billing_info.charged_usd == pytest.approx(0.002)
    assert job.status == "valid"
    assert job.email == "rachel@example.com"
    assert job.result.reason == "profile_linked"
    assert job.result.catch_all is True
    assert job.idempotency_key == "idem-key-12345678"
    assert job.raw["future_job_field"] == 42
    assert job.result.raw["future_result_field"] == "alpha"

    as_dict = job.to_dict()
    assert as_dict["future_job_field"] == 42
    assert as_dict["result"]["future_result_field"] == "alpha"
    assert as_dict["idempotency_key"] == "idem-key-12345678"


def test_find_job_response_and_terminal_states() -> None:
    found = JobResponse.from_dict(sample_find_job())
    assert isinstance(found.result, FindResult)
    assert found.status == "found"
    assert found.email == "r.okafor@example.com"
    assert found.result.confidence == "high"
    assert found.result.mailbox == "valid"
    assert found.charged_usd == pytest.approx(0.008)

    for state, expected_terminal in [
        ("queued", False),
        ("running", False),
        ("complete", True),
        ("incomplete", True),
        ("review", True),
    ]:
        job = JobResponse.from_dict(sample_find_job(execution_state=state, include_result=False))
        assert job.is_terminal is expected_terminal
        assert job.is_pending is (not expected_terminal)


def test_batch_poll_response_helpers() -> None:
    j1 = JobResponse.from_dict(sample_verify_job(job_id="job-1", execution_state="complete"))
    j2 = JobResponse.from_dict(sample_verify_job(job_id="job-2", execution_state="running"))
    poll = BatchPollResponse(jobs=[j1, j2], chunks=1, raw={"jobs": [j1.raw, j2.raw]})

    assert poll.completed_count == 1
    assert poll.pending_count == 1
    assert poll.pending_ids == ["job-2"]
    assert poll.all_terminal is False
    assert poll.total_charged_micros == 2000
    assert poll.by_id["job-1"].status == "valid"
    assert len(poll.to_dict()["jobs"]) == 2
