"""Upstream verifier status classification and CSV column auto-detection."""

from __future__ import annotations

import re
from typing import Literal, Sequence

_SEP_RE = re.compile(r"[\s\-/]+")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9_]+")

# Upstream verifier labels that are already definitively valid (skip at $0.00 in second-pass mode).
UPSTREAM_DECIDED_VALID: frozenset[str] = frozenset(
    {
        "valid",
        "deliverable",
        "ok",
        "safe",
        "safe_to_send",
        "verified",
        "good",
        "passed",
    }
)

# Upstream verifier labels that are already definitively invalid (skip at $0.00 in second-pass mode).
UPSTREAM_DECIDED_INVALID: frozenset[str] = frozenset(
    {
        "invalid",
        "undeliverable",
        "bounce",
        "bounced",
        "hard_bounce",
        "bad",
        "do_not_mail",
        "disposable",
        "spamtrap",
        "spam_trap",
        "abuse",
        "invalid_syntax",
        "syntax_error",
        "mailbox_not_found",
        "rejected",
        "failed",
        "dead",
        "complainer",
        "toxic",
        "invalid_domain",
        "no_mx",
    }
)

# Known indeterminate / catch-all / risky statuses that benefit from InboxFound second-pass rescue.
UPSTREAM_SECOND_PASS_STATUSES: frozenset[str] = frozenset(
    {
        "catch_all",
        "catchall",
        "accept_all",
        "acceptall",
        "risky",
        "unknown",
        "unverifiable",
        "unverified",
        "inconclusive",
        "greylisted",
        "graylisted",
        "timeout",
        "timed_out",
        "temp_error",
        "temporary_error",
        "pending",
        "retry",
        "antispam_system",
        "mail_server_temporary_error",
        "forcible_disconnect",
        "role_based_catch_all",
        "catch_all_valid",
        "ok_for_all",
        "domain_accepts_all",
    }
)

_EMAIL_COL_PRIORITY: tuple[str, ...] = (
    "email",
    "email_address",
    "e_mail",
    "work_email",
    "contact_email",
    "business_email",
    "email_addr",
    "zb_email",
    "mv_email",
    "nb_email",
    "bv_email",
    "address",
)

_STATUS_COL_PRIORITY: tuple[str, ...] = (
    "status",
    "zb_status",
    "zerobounce_status",
    "mv_result",
    "millionverifier_result",
    "nb_status",
    "neverbounce_status",
    "bv_status",
    "bounceverify_status",
    "verification_status",
    "email_status",
    "email_verification_status",
    "result",
    "deliverability",
    "state",
)


def normalize_token(value: str | None) -> str:
    """Normalize a status or column header name into lowercase snake_case."""
    if not value:
        return ""
    cleaned = _SEP_RE.sub("_", value.strip().lower())
    cleaned = _NON_ALNUM_RE.sub("", cleaned)
    return re.sub(r"_+", "_", cleaned).strip("_")


def classify_upstream_status(status: str | None) -> Literal["valid", "invalid", "verify"]:
    """Classify an upstream email verification status for second-pass filtering.

    Returns:
        - ``"valid"`` if the upstream verifier already marked the address definitively valid.
        - ``"invalid"`` if the upstream verifier already marked the address definitively invalid.
        - ``"verify"`` if the address is catch-all, risky, unknown, blank, or otherwise
          indeterminate and should be verified by InboxFound.
    """
    normalized = normalize_token(status)
    if not normalized:
        return "verify"
    if normalized in UPSTREAM_DECIDED_VALID:
        return "valid"
    if normalized in UPSTREAM_DECIDED_INVALID:
        return "invalid"
    return "verify"


def should_skip_upstream(
    upstream_status: str | None,
    *,
    only_catch_all_or_risky: bool,
) -> Literal["valid", "invalid"] | None:
    """Return the decided local status if this email should be skipped at $0.00."""
    if not only_catch_all_or_risky:
        return None
    decision = classify_upstream_status(upstream_status)
    if decision in ("valid", "invalid"):
        return decision
    return None


def detect_email_column(fieldnames: Sequence[str]) -> str | None:
    """Auto-detect the email column from common verifier / CRM CSV headers."""
    normalized_map = {normalize_token(name): name for name in fieldnames if name}
    for candidate in _EMAIL_COL_PRIORITY:
        if candidate in normalized_map:
            return normalized_map[candidate]
    for name in fieldnames:
        norm = normalize_token(name)
        if "email" in norm and "status" not in norm and "result" not in norm and "sub" not in norm:
            return name
    return None


def detect_status_column(fieldnames: Sequence[str]) -> str | None:
    """Auto-detect the upstream status column from BounceVerify/ZeroBounce/MillionVerifier/NeverBounce CSVs."""
    normalized_map = {normalize_token(name): name for name in fieldnames if name}
    for candidate in _STATUS_COL_PRIORITY:
        if candidate in normalized_map:
            return normalized_map[candidate]
    for name in fieldnames:
        norm = normalize_token(name)
        if ("status" in norm or "result" in norm) and "sub" not in norm and "inboxfound" not in norm:
            return name
    return None
