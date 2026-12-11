"""Shared synthetic fixtures and mock transport helpers for pytest."""

from __future__ import annotations

import json
from typing import Any

from inboxfound import TransportResponse

TEST_TOKEN = "test_token_not_a_real_key"
TEST_BASE_URL = "https://inboxfound.example.test"


def json_response(
    payload: Any,
    *,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> TransportResponse:
    merged_headers = {"content-type": "application/json"}
    if headers:
        merged_headers.update({k.lower(): v for k, v in headers.items()})
    return TransportResponse(
        status_code=status_code,
        headers=merged_headers,
        body=json.dumps(payload).encode("utf-8"),
    )


def sample_account_payload(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "acct-test-001",
        "currency": "USD",
        "availableMicros": 5000000,
        "purchasedMicros": 4000000,
        "reservedMicros": 10000,
        "estimates": {"finds": 625, "verifies": 2500},
        "rates": {
            "findMicros": 8000,
            "verifyMicros": 2000,
            "findChargingEnabled": True,
        },
        "scopes": ["find", "verify"],
        "autoTopUpEnabled": False,
        "checkedAt": "2026-12-11T12:00:00.000Z",
    }
    data.update(overrides)
    return data


def sample_verify_job(
    *,
    job_id: str = "3f6b1c2e-8d47-4a0b-9e21-6c5d4b3a2f10",
    email: str = "rachel@example.com",
    execution_state: str = "complete",
    status: str = "valid",
    reason: str = "recipient_accepted",
    provider: str | None = "google",
    catch_all: bool | None = False,
    billing: str | None = None,
    charged_micros: int | None = None,
    rate_micros: int = 2000,
    include_result: bool | None = None,
) -> dict[str, Any]:
    if include_result is None:
        include_result = execution_state == "complete"
    if billing is None:
        if execution_state in ("queued", "running"):
            billing = "reserved"
        elif include_result and status in ("valid", "invalid"):
            billing = "charged"
        else:
            billing = "released"
    if charged_micros is None:
        charged_micros = rate_micros if billing == "charged" else 0

    result: dict[str, Any] | None = None
    if include_result:
        domain = email.split("@", 1)[1] if "@" in email else None
        result = {
            "operation": "verify",
            "email": email,
            "status": status,
            "reason": reason,
            "provider": provider,
            "domain": domain,
            "catch_all": catch_all,
            "role": False,
            "free": False,
            "disposable": False,
            "retryable": False,
            "checked_at": "2026-12-11T12:01:00.000Z",
        }
    return {
        "id": job_id,
        "operation": "verify",
        "execution_state": execution_state,
        "billing": billing,
        "charged_micros": charged_micros,
        "rate_micros": rate_micros,
        "result": result,
    }


def sample_find_job(
    *,
    job_id: str = "b7d2e9a4-1c3f-4e8a-a5b6-2d9f0c1e7a34",
    email: str | None = "r.okafor@example.com",
    domain: str = "example.com",
    execution_state: str = "complete",
    status: str = "found",
    reason: str = "qualified",
    confidence: str | None = "high",
    mailbox: str = "valid",
    provider: str | None = "microsoft",
    billing: str | None = None,
    charged_micros: int | None = None,
    rate_micros: int = 8000,
    include_result: bool | None = None,
) -> dict[str, Any]:
    if include_result is None:
        include_result = execution_state == "complete"
    if billing is None:
        if execution_state in ("queued", "running"):
            billing = "reserved"
        elif include_result and status == "found":
            billing = "charged"
        else:
            billing = "released"
    if charged_micros is None:
        charged_micros = rate_micros if billing == "charged" else 0

    result: dict[str, Any] | None = None
    if include_result:
        result = {
            "operation": "find",
            "email": email,
            "status": status,
            "reason": reason,
            "confidence": confidence,
            "mailbox": mailbox,
            "provider": provider,
            "domain": domain,
            "role": False,
            "free": False,
            "disposable": False,
        }
    return {
        "id": job_id,
        "operation": "find",
        "execution_state": execution_state,
        "billing": billing,
        "charged_micros": charged_micros,
        "rate_micros": rate_micros,
        "result": result,
    }
