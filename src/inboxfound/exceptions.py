"""Typed exception hierarchy for the InboxFound SDK."""

from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Mapping


class InboxFoundError(Exception):
    """Base exception for all InboxFound SDK errors."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        request_id: str | None = None,
        body: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.message = message
        self.status_code = status_code
        self.code = code
        self.request_id = request_id
        self.body = body
        self.headers: dict[str, str] = {k.lower(): v for k, v in (headers or {}).items()}
        super().__init__(self._format_message())

    def _format_message(self) -> str:
        details: list[str] = []
        if self.status_code is not None:
            details.append(f"status={self.status_code}")
        if self.code:
            details.append(f"code={self.code}")
        if self.request_id:
            details.append(f"request_id={self.request_id}")
        if details:
            return f"{self.message} ({', '.join(details)})"
        return self.message


class AuthenticationError(InboxFoundError):
    """Raised on HTTP 401/403 authentication or key scope failures."""


class InsufficientBalanceError(InboxFoundError):
    """Raised on HTTP 402 when available credit cannot cover the lookup."""


class ValidationError(InboxFoundError):
    """Raised on HTTP 400/413 or invalid local SDK parameters."""


class NotFoundError(InboxFoundError):
    """Raised on HTTP 404 when a requested resource (e.g. job ID) does not exist."""


class ConflictError(InboxFoundError):
    """Raised on HTTP 409 when an Idempotency-Key is reused with a different input."""


class RateLimitError(InboxFoundError):
    """Raised on HTTP 429 when rate or concurrency limits are exceeded."""

    def __init__(
        self,
        message: str,
        *,
        retry_after: float | None = None,
        status_code: int | None = 429,
        code: str | None = None,
        request_id: str | None = None,
        body: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.retry_after = retry_after
        super().__init__(
            message,
            status_code=status_code,
            code=code,
            request_id=request_id,
            body=body,
            headers=headers,
        )


class TimeoutError(InboxFoundError):
    """Raised when an HTTP request or job polling deadline expires."""


class ServerError(InboxFoundError):
    """Raised on HTTP 5xx responses from the InboxFound API."""


def parse_retry_after(value: str | None) -> float | None:
    """Parse an HTTP Retry-After header value (seconds or HTTP-date) into seconds."""
    if not value:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    try:
        seconds = float(stripped)
        return max(0.0, seconds)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(stripped)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (dt - datetime.now(timezone.utc)).total_seconds()
        return max(0.0, delta)
    except (TypeError, ValueError):
        return None


def error_from_response(
    status_code: int,
    body: Any,
    headers: Mapping[str, str] | None = None,
) -> InboxFoundError:
    """Build the appropriate typed InboxFoundError from an HTTP error response."""
    norm_headers = {k.lower(): v for k, v in (headers or {}).items()}
    code: str | None = None
    request_id: str | None = None
    message: str

    if isinstance(body, dict):
        raw_error = body.get("error")
        if isinstance(raw_error, str) and raw_error:
            code = raw_error
        raw_request_id = body.get("requestId") or body.get("request_id")
        if isinstance(raw_request_id, str) and raw_request_id:
            request_id = raw_request_id
        raw_message = body.get("message")
        if isinstance(raw_message, str) and raw_message:
            message = raw_message
        elif code:
            message = f"InboxFound API error: {code}"
        else:
            message = f"InboxFound API returned HTTP {status_code}"
    elif isinstance(body, str) and body.strip():
        message = f"InboxFound API returned HTTP {status_code}: {body.strip()[:200]}"
    else:
        message = f"InboxFound API returned HTTP {status_code}"

    common = dict(
        status_code=status_code,
        code=code,
        request_id=request_id,
        body=body,
        headers=norm_headers,
    )

    if status_code in (401, 403):
        return AuthenticationError(message, **common)
    if status_code == 402:
        return InsufficientBalanceError(message, **common)
    if status_code in (400, 413):
        return ValidationError(message, **common)
    if status_code == 404:
        return NotFoundError(message, **common)
    if status_code == 408:
        return TimeoutError(message, **common)
    if status_code == 409:
        return ConflictError(message, **common)
    if status_code == 429:
        retry_after = parse_retry_after(norm_headers.get("retry-after"))
        return RateLimitError(message, retry_after=retry_after, **common)
    if status_code >= 500:
        return ServerError(message, **common)
    return InboxFoundError(message, **common)
