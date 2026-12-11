"""Tests for upstream verifier classification and CSV column auto-detection."""

from __future__ import annotations

import pytest

from inboxfound import (
    classify_upstream_status,
    detect_email_column,
    detect_status_column,
    should_skip_upstream,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("valid", "valid"),
        ("Valid", "valid"),
        ("deliverable", "valid"),
        ("ok", "valid"),
        ("safe_to_send", "valid"),
        ("safe to send", "valid"),
        ("invalid", "invalid"),
        ("undeliverable", "invalid"),
        ("do_not_mail", "invalid"),
        ("disposable", "invalid"),
        ("spamtrap", "invalid"),
        ("abuse", "invalid"),
        ("bounce", "invalid"),
        ("catch_all", "verify"),
        ("catch-all", "verify"),
        ("catchall", "verify"),
        ("accept_all", "verify"),
        ("accept-all", "verify"),
        ("risky", "verify"),
        ("unknown", "verify"),
        ("greylisted", "verify"),
        ("timeout", "verify"),
        ("", "verify"),
        (None, "verify"),
        ("custom_indeterminate", "verify"),
    ],
)
def test_classify_upstream_status(raw: str | None, expected: str) -> None:
    assert classify_upstream_status(raw) == expected


def test_should_skip_upstream_flag_behavior() -> None:
    assert should_skip_upstream("valid", only_catch_all_or_risky=False) is None
    assert should_skip_upstream("valid", only_catch_all_or_risky=True) == "valid"
    assert should_skip_upstream("deliverable", only_catch_all_or_risky=True) == "valid"
    assert should_skip_upstream("undeliverable", only_catch_all_or_risky=True) == "invalid"
    assert should_skip_upstream("catch_all", only_catch_all_or_risky=True) is None
    assert should_skip_upstream("risky", only_catch_all_or_risky=True) is None
    assert should_skip_upstream(None, only_catch_all_or_risky=True) is None


@pytest.mark.parametrize(
    ("headers", "expected_email", "expected_status"),
    [
        # BounceVerify style
        (["email", "status", "provider"], "email", "status"),
        # ZeroBounce style
        (["Email Address", "ZB Status", "ZB Sub Status"], "Email Address", "ZB Status"),
        # MillionVerifier style
        (["email", "quality", "result", "free"], "email", "result"),
        # NeverBounce style
        (["First Name", "Email", "email_status"], "Email", "email_status"),
        # No status column
        (["Company", "Work Email", "Title"], "Work Email", None),
    ],
)
def test_csv_column_detection(
    headers: list[str],
    expected_email: str | None,
    expected_status: str | None,
) -> None:
    assert detect_email_column(headers) == expected_email
    assert detect_status_column(headers) == expected_status
