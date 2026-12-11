"""Synchronous and asynchronous clients for the InboxFound REST v1 API."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import random
import sys
import time
from typing import Any, Awaitable, Callable, Mapping, Sequence
from urllib.parse import quote, urlencode

from ._version import __version__
from .exceptions import (
    AuthenticationError,
    InboxFoundError,
    RateLimitError,
    ServerError,
    TimeoutError as InboxFoundTimeoutError,
    ValidationError,
    error_from_response,
)
from .models import (
    AccountInfo,
    BatchItemResult,
    BatchPollResponse,
    BatchProgress,
    BatchSubmitResponse,
    FindBatchInput,
    FindResult,
    JobResponse,
    Operation,
    VerifyBatchInput,
    VerifyResult,
)
from .transport import (
    AsyncTransport,
    DefaultAsyncTransport,
    SyncTransport,
    TransportRequest,
    TransportResponse,
    UrllibTransport,
)
from .upstream import should_skip_upstream

DEFAULT_BASE_URL = "https://inboxfound.com"
DEFAULT_TIMEOUT = 45.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_POLL_INTERVAL = 1.0
DEFAULT_BATCH_POLL_INTERVAL = 2.0

MAX_BATCH_SUBMIT_ITEMS = 1000
MAX_BATCH_SUBMIT_BYTES = 900_000
MAX_JOBS_BATCH_IDS = 20

FindBatchItemLike = FindBatchInput | Mapping[str, Any]
VerifyBatchItemLike = str | VerifyBatchInput | Mapping[str, Any]
ProgressCallback = Callable[[BatchProgress], Any]
AsyncProgressCallback = Callable[[BatchProgress], Any | Awaitable[Any]]


def _default_user_agent() -> str:
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    return f"inboxfound-python/{__version__} (python/{py_ver})"


def _normalize_canonical_domain(domain: str) -> str:
    cleaned = domain.strip().lower()
    for prefix in ("https://", "http://"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
    cleaned = cleaned.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    cleaned = cleaned.split(":", 1)[0]
    if cleaned.startswith("www."):
        cleaned = cleaned[4:]
    return cleaned


def _make_batch_key(operation: Operation, canonical_input: str) -> str:
    """Create a deterministic 16-100 char idempotency key matching ^[a-zA-Z0-9_-]{16,100}$."""
    digest = hashlib.sha256(f"{operation}|{canonical_input}".encode("utf-8")).hexdigest()[:32]
    return f"if_{operation}_{digest}"


def _build_wait_query(*, wait: bool | int = False, retry_pending: bool = False) -> dict[str, str]:
    params: dict[str, str] = {}
    if isinstance(wait, bool):
        if wait:
            params["wait"] = "true"
    elif isinstance(wait, int):
        if wait < 0:
            raise ValidationError("wait must be >= 0", code="invalid_wait")
        if wait > 0:
            params["wait"] = str(min(wait, 25))
    else:
        raise ValidationError("wait must be a bool or non-negative int", code="invalid_wait")

    if retry_pending:
        if "wait" not in params:
            raise ValidationError(
                "retry_pending=True requires wait=True or wait=1..25",
                code="invalid_retry_pending",
            )
        params["retry_pending"] = "true"
    return params


def _build_find_payload(
    domain: str,
    *,
    name: str | None = None,
    first_name: str | None = None,
    last_name: str | None = None,
) -> dict[str, str]:
    if not isinstance(domain, str) or not domain.strip():
        raise ValidationError("domain is required", code="invalid_domain")
    cleaned_domain = domain.strip()

    has_name = name is not None and name.strip() != ""
    has_first = first_name is not None and first_name.strip() != ""
    has_last = last_name is not None and last_name.strip() != ""

    if has_name and (has_first or has_last):
        raise ValidationError(
            "Provide either 'name' or both 'first_name' and 'last_name', not both.",
            code="ambiguous_name_input",
        )
    if has_name:
        assert name is not None
        return {"name": name.strip(), "domain": cleaned_domain}
    if has_first and has_last:
        assert first_name is not None and last_name is not None
        return {
            "first_name": first_name.strip(),
            "last_name": last_name.strip(),
            "domain": cleaned_domain,
        }
    raise ValidationError(
        "Provide 'name' or both 'first_name' and 'last_name'.",
        code="missing_name_input",
    )


def _chunk_payload_items(
    items: list[dict[str, Any]],
    *,
    max_items: int = MAX_BATCH_SUBMIT_ITEMS,
    max_bytes: int = MAX_BATCH_SUBMIT_BYTES,
) -> list[list[dict[str, Any]]]:
    """Split batch items into chunks obeying both max item count and 1 MB JSON body limit."""
    if not items:
        return []
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    # Overhead for '{"jobs":[]}'
    current_bytes = 12
    for item in items:
        encoded_len = len(json.dumps(item, separators=(",", ":")).encode("utf-8")) + 1
        if current and (len(current) >= max_items or current_bytes + encoded_len > max_bytes):
            chunks.append(current)
            current = []
            current_bytes = 12
        current.append(item)
        current_bytes += encoded_len
    if current:
        chunks.append(current)
    return chunks


def _prepare_find_batch_items(jobs: Sequence[FindBatchItemLike]) -> list[dict[str, str]]:
    prepared: list[dict[str, str]] = []
    for idx, item in enumerate(jobs):
        if isinstance(item, FindBatchInput):
            domain = item.domain
            name = item.name
            first_name = item.first_name
            last_name = item.last_name
            key = item.key
        elif isinstance(item, Mapping):
            domain = str(item.get("domain", ""))
            raw_name = item.get("name")
            raw_first = item.get("first_name")
            raw_last = item.get("last_name")
            raw_key = item.get("key")
            name = str(raw_name) if raw_name is not None else None
            first_name = str(raw_first) if raw_first is not None else None
            last_name = str(raw_last) if raw_last is not None else None
            key = str(raw_key) if raw_key is not None else None
        else:
            raise ValidationError(
                f"find_batch item at index {idx} must be a dict or FindBatchInput",
                code="invalid_batch_item",
            )

        cleaned_domain = domain.strip()
        if not cleaned_domain:
            raise ValidationError(
                f"find_batch item at index {idx} is missing 'domain'",
                code="invalid_domain",
            )

        if name is not None and name.strip():
            resolved_name = " ".join(name.strip().split())
        elif first_name is not None and last_name is not None and first_name.strip() and last_name.strip():
            resolved_name = f"{first_name.strip()} {last_name.strip()}"
        else:
            raise ValidationError(
                f"find_batch item at index {idx} requires 'name' or both 'first_name' and 'last_name'",
                code="missing_name_input",
            )

        if key is None or not key.strip():
            canonical = f"{resolved_name.lower()}|{_normalize_canonical_domain(cleaned_domain)}"
            resolved_key = _make_batch_key("find", canonical)
        else:
            resolved_key = key.strip()

        prepared.append(
            {
                "key": resolved_key,
                "name": resolved_name,
                "domain": cleaned_domain,
            }
        )
    return prepared


def _prepare_verify_batch_items(
    jobs: Sequence[VerifyBatchItemLike],
    *,
    only_catch_all_or_risky: bool,
) -> tuple[list[BatchItemResult[VerifyResult] | None], list[tuple[int, dict[str, str], str | None]]]:
    """Partition verify_batch inputs into locally skipped results and API submission items."""
    slots: list[BatchItemResult[VerifyResult] | None] = [None] * len(jobs)
    to_submit: list[tuple[int, dict[str, str], str | None]] = []

    for idx, item in enumerate(jobs):
        if isinstance(item, str):
            email = item.strip()
            key: str | None = None
            upstream_status: str | None = None
        elif isinstance(item, VerifyBatchInput):
            email = item.email.strip()
            key = item.key
            upstream_status = item.upstream_status
        elif isinstance(item, Mapping):
            raw_email = item.get("email")
            email = str(raw_email).strip() if raw_email is not None else ""
            raw_key = item.get("key")
            key = str(raw_key).strip() if raw_key is not None else None
            raw_upstream = item.get("upstream_status")
            upstream_status = str(raw_upstream) if raw_upstream is not None else None
        else:
            raise ValidationError(
                f"verify_batch item at index {idx} must be a str, dict, or VerifyBatchInput",
                code="invalid_batch_item",
            )

        if not email:
            raise ValidationError(
                f"verify_batch item at index {idx} is missing 'email'",
                code="invalid_email",
            )

        resolved_key = key if (key and key.strip()) else _make_batch_key("verify", email.lower())

        decided = should_skip_upstream(
            upstream_status,
            only_catch_all_or_risky=only_catch_all_or_risky,
        )
        if decided is not None:
            assert upstream_status is not None
            skipped_job = JobResponse.skipped_upstream_verify(
                email=email,
                decided_status=decided,
                upstream_status=upstream_status,
                idempotency_key=resolved_key,
            )
            slots[idx] = BatchItemResult(
                key=resolved_key,
                email=email,
                job=skipped_job,
                error=None,
                skipped_upstream=True,
                upstream_status=upstream_status,
                raw={
                    "key": resolved_key,
                    "email": email,
                    "job": skipped_job.to_dict(),
                    "error": None,
                    "skipped_upstream": True,
                    "upstream_status": upstream_status,
                },
            )
            continue

        to_submit.append((idx, {"key": resolved_key, "email": email}, upstream_status))

    return slots, to_submit


def _parse_batch_item_result(
    operation: Operation,
    data: Mapping[str, Any],
    *,
    upstream_status: str | None = None,
) -> BatchItemResult[Any]:
    raw_job = data.get("job")
    parsed_job: JobResponse[Any] | None = None
    if isinstance(raw_job, Mapping):
        parsed_job = JobResponse.from_dict(raw_job)
        if upstream_status is not None and parsed_job.upstream_status is None:
            parsed_job = JobResponse(
                id=parsed_job.id,
                operation=parsed_job.operation,
                execution_state=parsed_job.execution_state,
                billing=parsed_job.billing,
                charged_micros=parsed_job.charged_micros,
                rate_micros=parsed_job.rate_micros,
                result=parsed_job.result,
                billing_info=parsed_job.billing_info,
                skipped_upstream=parsed_job.skipped_upstream,
                upstream_status=upstream_status,
                idempotency_key=parsed_job.idempotency_key,
                raw=parsed_job.raw,
            )

    raw_error = data.get("error")
    error_str = str(raw_error) if raw_error is not None else None
    raw_email = data.get("email")
    raw_name = data.get("name")
    raw_domain = data.get("domain")

    return BatchItemResult(
        key=str(data.get("key", "")),
        job=parsed_job,
        error=error_str,
        email=str(raw_email) if isinstance(raw_email, str) else None,
        name=str(raw_name) if isinstance(raw_name, str) else None,
        domain=str(raw_domain) if isinstance(raw_domain, str) else None,
        skipped_upstream=False,
        upstream_status=upstream_status,
        raw=dict(data),
    )


def _build_batch_progress(
    operation: Operation,
    results: Sequence[BatchItemResult[Any]],
    started_at: float,
    now: float,
) -> BatchProgress:
    skipped = sum(1 for r in results if r.skipped_upstream)
    errors = sum(1 for r in results if r.error is not None)
    pending = sum(1 for r in results if r.is_pending)
    completed = sum(1 for r in results if r.job is not None and r.job.is_terminal)
    return BatchProgress(
        operation=operation,
        total=len(results),
        submitted=len(results) - skipped,
        skipped_upstream=skipped,
        completed=completed,
        pending=pending,
        errors=errors,
        elapsed_seconds=max(0.0, now - started_at),
    )


def _compute_retry_delay(attempt: int, exc: InboxFoundError) -> float:
    if isinstance(exc, RateLimitError) and exc.retry_after is not None:
        return max(0.0, exc.retry_after)
    base = min(30.0, 0.5 * (2**attempt))
    return base * random.uniform(0.5, 1.0)


class _BaseClient:
    """Shared configuration, serialization, and error handling for sync and async clients."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        user_agent: str | None = None,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        batch_poll_interval: float = DEFAULT_BATCH_POLL_INTERVAL,
    ) -> None:
        resolved_key = api_key if api_key is not None else os.environ.get("INBOXFOUND_API_KEY")
        if not resolved_key or not resolved_key.strip():
            raise AuthenticationError(
                "InboxFound API key is required. Pass api_key=... or set INBOXFOUND_API_KEY.",
                code="missing_api_key",
            )
        if not base_url or not (base_url.startswith("http://") or base_url.startswith("https://")):
            raise ValidationError(
                "base_url must be a valid http:// or https:// URL",
                code="invalid_base_url",
            )
        if timeout <= 0:
            raise ValidationError("timeout must be > 0", code="invalid_timeout")
        if max_retries < 0:
            raise ValidationError("max_retries must be >= 0", code="invalid_max_retries")
        if poll_interval < 0 or batch_poll_interval < 0:
            raise ValidationError("poll_interval must be >= 0", code="invalid_poll_interval")

        self._api_key = resolved_key.strip()
        self._base_url = base_url.rstrip("/")
        self._timeout = float(timeout)
        self._max_retries = int(max_retries)
        self._user_agent = user_agent or _default_user_agent()
        self._poll_interval = float(poll_interval)
        self._batch_poll_interval = float(batch_poll_interval)

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def timeout(self) -> float:
        return self._timeout

    @property
    def max_retries(self) -> int:
        return self._max_retries

    @property
    def user_agent(self) -> str:
        return self._user_agent

    def __repr__(self) -> str:
        return f"{type(self).__name__}(base_url={self._base_url!r}, timeout={self._timeout!r})"

    def _build_request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        json_body: Any = None,
        extra_headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> TransportRequest:
        url = f"{self._base_url}{path}"
        if query:
            url = f"{url}?{urlencode(query)}"

        headers: dict[str, str] = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
            "User-Agent": self._user_agent,
        }
        body: bytes | None = None
        if json_body is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(json_body, separators=(",", ":")).encode("utf-8")
        if extra_headers:
            headers.update(extra_headers)

        return TransportRequest(
            method=method.upper(),
            url=url,
            headers=headers,
            body=body,
            timeout=float(timeout) if timeout is not None else self._timeout,
        )

    def _decode_response(
        self,
        response: TransportResponse,
        *,
        allow_retry_pending_408: bool = False,
    ) -> tuple[int, Any, dict[str, str]]:
        parsed: Any = None
        if response.body:
            text = response.body.decode("utf-8", errors="replace")
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = text

        if 200 <= response.status_code < 300:
            return response.status_code, parsed, response.headers

        if (
            response.status_code == 408
            and allow_retry_pending_408
            and isinstance(parsed, dict)
            and "id" in parsed
            and "execution_state" in parsed
        ):
            return response.status_code, parsed, response.headers

        raise error_from_response(response.status_code, parsed, response.headers)


class InboxFound(_BaseClient):
    """Synchronous zero-dependency Python client for the InboxFound REST v1 API.

    Example::

        with InboxFound(api_key="...") as client:
            res = client.verify("rachel@example.com")
            print(res.status, res.charged_usd)
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        user_agent: str | None = None,
        transport: SyncTransport | None = None,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        batch_poll_interval: float = DEFAULT_BATCH_POLL_INTERVAL,
        _sleep: Callable[[float], None] | None = None,
        _monotonic: Callable[[], float] | None = None,
    ) -> None:
        super().__init__(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            user_agent=user_agent,
            poll_interval=poll_interval,
            batch_poll_interval=batch_poll_interval,
        )
        self._transport: SyncTransport = transport or UrllibTransport()
        self._sleep: Callable[[float], None] = _sleep or time.sleep
        self._monotonic: Callable[[], float] = _monotonic or time.monotonic

    def close(self) -> None:
        close_fn = getattr(self._transport, "close", None)
        if callable(close_fn):
            close_fn()

    def __enter__(self) -> InboxFound:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        json_body: Any = None,
        extra_headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        allow_retry_pending_408: bool = False,
    ) -> tuple[int, Any, dict[str, str]]:
        req = self._build_request(
            method,
            path,
            query=query,
            json_body=json_body,
            extra_headers=extra_headers,
            timeout=timeout,
        )
        for attempt in range(self._max_retries + 1):
            try:
                resp = self._transport(req)
                return self._decode_response(
                    resp,
                    allow_retry_pending_408=allow_retry_pending_408,
                )
            except (RateLimitError, ServerError) as exc:
                if attempt >= self._max_retries:
                    raise
                delay = _compute_retry_delay(attempt, exc)
                if delay > 0:
                    self._sleep(delay)
        raise InboxFoundError("Retry loop terminated unexpectedly")  # pragma: no cover

    def _poll_job_to_terminal(
        self,
        job: JobResponse[Any],
        *,
        max_poll_seconds: float,
    ) -> JobResponse[Any]:
        if job.is_terminal or job.id is None:
            return job
        deadline = self._monotonic() + max_poll_seconds
        current = job
        sleep_delay = self._poll_interval

        while current.is_pending and current.id is not None:
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise InboxFoundTimeoutError(
                    f"Job {current.id} did not settle within {max_poll_seconds}s "
                    f"(execution_state={current.execution_state})",
                    code="poll_timeout",
                    body=current.raw,
                )
            call_started = self._monotonic()
            current = self.get_job(current.id, wait=True)
            if current.is_terminal:
                return current
            call_elapsed = self._monotonic() - call_started
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise InboxFoundTimeoutError(
                    f"Job {current.id} did not settle within {max_poll_seconds}s "
                    f"(execution_state={current.execution_state})",
                    code="poll_timeout",
                    body=current.raw,
                )
            wait_for = min(max(0.0, sleep_delay - call_elapsed), remaining)
            if wait_for > 0:
                self._sleep(wait_for)
            sleep_delay = min(max(sleep_delay * 1.5, 0.25), 5.0)

        return current

    def account(self) -> AccountInfo:
        """Read your live wallet balance, rates, lookup estimates, and API key scopes."""
        _, data, _ = self._request("GET", "/api/v1/account")
        if not isinstance(data, Mapping):
            raise InboxFoundError("Unexpected response body from /api/v1/account", body=data)
        return AccountInfo.from_dict(data)

    def get_job(
        self,
        job_id: str,
        *,
        wait: bool | int = False,
        retry_pending: bool = False,
    ) -> JobResponse[Any]:
        """Read and optionally long-poll a single lookup job via GET /api/v1/jobs/{id}."""
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValidationError("job_id is required", code="invalid_job_id")
        query = _build_wait_query(wait=wait, retry_pending=retry_pending)
        encoded_id = quote(job_id.strip(), safe="")
        _, data, headers = self._request(
            "GET",
            f"/api/v1/jobs/{encoded_id}",
            query=query,
            allow_retry_pending_408=retry_pending,
        )
        if not isinstance(data, Mapping):
            raise InboxFoundError("Unexpected response body from /api/v1/jobs/{id}", body=data)
        return JobResponse.from_dict(data, idempotency_key=headers.get("idempotency-key"))

    def get_jobs_batch(self, job_ids: Sequence[str]) -> BatchPollResponse:
        """Read up to N jobs via POST /api/v1/jobs/batch, auto-chunking into slices of 20."""
        ids_list = [str(jid).strip() for jid in job_ids]
        if not ids_list:
            return BatchPollResponse(jobs=[], chunks=0, raw={"jobs": []})
        if any(not jid for jid in ids_list):
            raise ValidationError("job_ids cannot contain empty strings", code="invalid_job_id")

        all_jobs: list[JobResponse[Any]] = []
        raw_jobs: list[Any] = []
        chunks = 0
        for start in range(0, len(ids_list), MAX_JOBS_BATCH_IDS):
            slice_ids = ids_list[start : start + MAX_JOBS_BATCH_IDS]
            _, data, _ = self._request("POST", "/api/v1/jobs/batch", json_body={"ids": slice_ids})
            chunks += 1
            if not isinstance(data, Mapping) or not isinstance(data.get("jobs"), list):
                raise InboxFoundError(
                    "Unexpected response body from /api/v1/jobs/batch",
                    body=data,
                )
            for item in data["jobs"]:
                if isinstance(item, Mapping):
                    all_jobs.append(JobResponse.from_dict(item))
                    raw_jobs.append(dict(item))

        return BatchPollResponse(jobs=all_jobs, chunks=chunks, raw={"jobs": raw_jobs})

    def find(
        self,
        domain: str,
        *,
        name: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        wait: bool | int = True,
        retry_pending: bool = False,
        idempotency_key: str | None = None,
        poll: bool = True,
        max_poll_seconds: float = 300.0,
    ) -> JobResponse[FindResult]:
        """Find a person's work email address via POST /api/v1/find (+ automatic polling)."""
        payload = _build_find_payload(
            domain,
            name=name,
            first_name=first_name,
            last_name=last_name,
        )
        query = _build_wait_query(wait=wait, retry_pending=retry_pending)
        extra_headers: dict[str, str] = {}
        if idempotency_key is not None:
            extra_headers["Idempotency-Key"] = idempotency_key

        _, data, headers = self._request(
            "POST",
            "/api/v1/find",
            query=query,
            json_body=payload,
            extra_headers=extra_headers,
            allow_retry_pending_408=retry_pending,
        )
        if not isinstance(data, Mapping):
            raise InboxFoundError("Unexpected response body from /api/v1/find", body=data)
        job: JobResponse[FindResult] = JobResponse.from_dict(
            data,
            idempotency_key=headers.get("idempotency-key") or idempotency_key,
        )
        if poll and job.is_pending:
            polled = self._poll_job_to_terminal(job, max_poll_seconds=max_poll_seconds)
            if polled.idempotency_key is None and job.idempotency_key is not None:
                polled = JobResponse(
                    id=polled.id,
                    operation=polled.operation,
                    execution_state=polled.execution_state,
                    billing=polled.billing,
                    charged_micros=polled.charged_micros,
                    rate_micros=polled.rate_micros,
                    result=polled.result,
                    billing_info=polled.billing_info,
                    skipped_upstream=polled.skipped_upstream,
                    upstream_status=polled.upstream_status,
                    idempotency_key=job.idempotency_key,
                    raw=polled.raw,
                )
            return polled
        return job

    def verify(
        self,
        email: str,
        *,
        wait: bool | int = True,
        retry_pending: bool = False,
        idempotency_key: str | None = None,
        upstream_status: str | None = None,
        only_catch_all_or_risky: bool = False,
        poll: bool = True,
        max_poll_seconds: float = 300.0,
    ) -> JobResponse[VerifyResult]:
        """Verify an email address via POST /api/v1/verify with optional $0 upstream short-circuit."""
        if not isinstance(email, str) or not email.strip():
            raise ValidationError("email is required", code="invalid_email")
        cleaned_email = email.strip()

        decided = should_skip_upstream(
            upstream_status,
            only_catch_all_or_risky=only_catch_all_or_risky,
        )
        if decided is not None:
            assert upstream_status is not None
            return JobResponse.skipped_upstream_verify(
                email=cleaned_email,
                decided_status=decided,
                upstream_status=upstream_status,
                idempotency_key=idempotency_key,
            )

        query = _build_wait_query(wait=wait, retry_pending=retry_pending)
        extra_headers: dict[str, str] = {}
        if idempotency_key is not None:
            extra_headers["Idempotency-Key"] = idempotency_key

        _, data, headers = self._request(
            "POST",
            "/api/v1/verify",
            query=query,
            json_body={"email": cleaned_email},
            extra_headers=extra_headers,
            allow_retry_pending_408=retry_pending,
        )
        if not isinstance(data, Mapping):
            raise InboxFoundError("Unexpected response body from /api/v1/verify", body=data)
        job: JobResponse[VerifyResult] = JobResponse.from_dict(
            data,
            idempotency_key=headers.get("idempotency-key") or idempotency_key,
        )
        if upstream_status is not None and job.upstream_status is None:
            job = JobResponse(
                id=job.id,
                operation=job.operation,
                execution_state=job.execution_state,
                billing=job.billing,
                charged_micros=job.charged_micros,
                rate_micros=job.rate_micros,
                result=job.result,
                billing_info=job.billing_info,
                skipped_upstream=job.skipped_upstream,
                upstream_status=upstream_status,
                idempotency_key=job.idempotency_key,
                raw=job.raw,
            )

        if poll and job.is_pending:
            polled = self._poll_job_to_terminal(job, max_poll_seconds=max_poll_seconds)
            if polled.idempotency_key is None or (
                upstream_status is not None and polled.upstream_status is None
            ):
                polled = JobResponse(
                    id=polled.id,
                    operation=polled.operation,
                    execution_state=polled.execution_state,
                    billing=polled.billing,
                    charged_micros=polled.charged_micros,
                    rate_micros=polled.rate_micros,
                    result=polled.result,
                    billing_info=polled.billing_info,
                    skipped_upstream=polled.skipped_upstream,
                    upstream_status=polled.upstream_status or upstream_status,
                    idempotency_key=polled.idempotency_key or job.idempotency_key,
                    raw=polled.raw,
                )
            return polled
        return job

    def _poll_batch_results(
        self,
        operation: Operation,
        results: list[BatchItemResult[Any]],
        *,
        on_progress: ProgressCallback | None,
        max_poll_seconds: float,
        started_at: float,
    ) -> list[BatchItemResult[Any]]:
        deadline = self._monotonic() + max_poll_seconds
        sleep_delay = self._batch_poll_interval

        while True:
            pending_indices_by_id: dict[str, list[int]] = {}
            for idx, item in enumerate(results):
                if item.is_pending and item.job is not None and item.job.id is not None:
                    pending_indices_by_id.setdefault(item.job.id, []).append(idx)

            if not pending_indices_by_id:
                return results

            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise InboxFoundTimeoutError(
                    f"Batch {operation} had {len(pending_indices_by_id)} pending job(s) after "
                    f"{max_poll_seconds}s",
                    code="poll_timeout",
                )

            poll_resp = self.get_jobs_batch(list(pending_indices_by_id.keys()))
            for updated_job in poll_resp.jobs:
                if updated_job.id is None:
                    continue
                for idx in pending_indices_by_id.get(updated_job.id, ()):
                    orig = results[idx]
                    merged_job = updated_job
                    if orig.upstream_status is not None and merged_job.upstream_status is None:
                        merged_job = JobResponse(
                            id=merged_job.id,
                            operation=merged_job.operation,
                            execution_state=merged_job.execution_state,
                            billing=merged_job.billing,
                            charged_micros=merged_job.charged_micros,
                            rate_micros=merged_job.rate_micros,
                            result=merged_job.result,
                            billing_info=merged_job.billing_info,
                            skipped_upstream=merged_job.skipped_upstream,
                            upstream_status=orig.upstream_status,
                            idempotency_key=merged_job.idempotency_key,
                            raw=merged_job.raw,
                        )
                    results[idx] = orig.with_job(merged_job)

            if on_progress is not None:
                on_progress(_build_batch_progress(operation, results, started_at, self._monotonic()))

            still_pending = any(item.is_pending for item in results)
            if not still_pending:
                return results

            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise InboxFoundTimeoutError(
                    f"Batch {operation} did not settle within {max_poll_seconds}s",
                    code="poll_timeout",
                )
            wait_for = min(sleep_delay, remaining)
            if wait_for > 0:
                self._sleep(wait_for)
            sleep_delay = min(max(sleep_delay * 1.25, 0.25), 5.0)

    def find_batch(
        self,
        jobs: Sequence[FindBatchItemLike],
        *,
        poll: bool = True,
        on_progress: ProgressCallback | None = None,
        max_poll_seconds: float = 600.0,
    ) -> BatchSubmitResponse[FindResult]:
        """Submit any number of find jobs via POST /api/v1/find/batch (auto-chunks >1,000) and optionally poll."""
        if not jobs:
            return BatchSubmitResponse(
                operation="find",
                results=[],
                chunks=0,
                polled=poll,
                raw={"results": []},
            )

        started_at = self._monotonic()
        prepared = _prepare_find_batch_items(jobs)
        chunks_payload = _chunk_payload_items(prepared)

        all_results: list[BatchItemResult[FindResult]] = []
        raw_results: list[Any] = []
        for chunk in chunks_payload:
            _, data, _ = self._request("POST", "/api/v1/find/batch", json_body={"jobs": chunk})
            if not isinstance(data, Mapping) or not isinstance(data.get("results"), list):
                raise InboxFoundError(
                    "Unexpected response body from /api/v1/find/batch",
                    body=data,
                )
            for item in data["results"]:
                if isinstance(item, Mapping):
                    all_results.append(_parse_batch_item_result("find", item))
                    raw_results.append(dict(item))

        if on_progress is not None:
            on_progress(_build_batch_progress("find", all_results, started_at, self._monotonic()))

        if poll and any(item.is_pending for item in all_results):
            all_results = self._poll_batch_results(
                "find",
                all_results,
                on_progress=on_progress,
                max_poll_seconds=max_poll_seconds,
                started_at=started_at,
            )

        return BatchSubmitResponse(
            operation="find",
            results=all_results,
            chunks=len(chunks_payload),
            polled=poll,
            raw={"results": [r.to_dict() for r in all_results] if poll else raw_results},
        )

    def verify_batch(
        self,
        jobs: Sequence[VerifyBatchItemLike],
        *,
        poll: bool = True,
        only_catch_all_or_risky: bool = False,
        on_progress: ProgressCallback | None = None,
        max_poll_seconds: float = 600.0,
    ) -> BatchSubmitResponse[VerifyResult]:
        """Submit any number of verify jobs via POST /api/v1/verify/batch with $0 upstream skipping and optional polling."""
        if not jobs:
            return BatchSubmitResponse(
                operation="verify",
                results=[],
                chunks=0,
                polled=poll,
                raw={"results": []},
            )

        started_at = self._monotonic()
        slots, to_submit = _prepare_verify_batch_items(
            jobs,
            only_catch_all_or_risky=only_catch_all_or_risky,
        )

        chunks_sent = 0
        if to_submit:
            payload_items = [entry[1] for entry in to_submit]
            chunks_payload = _chunk_payload_items(payload_items)
            cursor = 0
            for chunk in chunks_payload:
                _, data, _ = self._request(
                    "POST",
                    "/api/v1/verify/batch",
                    json_body={"jobs": chunk},
                )
                chunks_sent += 1
                if not isinstance(data, Mapping) or not isinstance(data.get("results"), list):
                    raise InboxFoundError(
                        "Unexpected response body from /api/v1/verify/batch",
                        body=data,
                    )
                chunk_results = data["results"]
                for offset, item in enumerate(chunk_results):
                    orig_idx, _, upstream_status = to_submit[cursor + offset]
                    if isinstance(item, Mapping):
                        slots[orig_idx] = _parse_batch_item_result(
                            "verify",
                            item,
                            upstream_status=upstream_status,
                        )
                cursor += len(chunk)

        final_results: list[BatchItemResult[VerifyResult]] = [
            slot for slot in slots if slot is not None
        ]

        if on_progress is not None:
            on_progress(
                _build_batch_progress("verify", final_results, started_at, self._monotonic())
            )

        if poll and any(item.is_pending for item in final_results):
            final_results = self._poll_batch_results(
                "verify",
                final_results,
                on_progress=on_progress,
                max_poll_seconds=max_poll_seconds,
                started_at=started_at,
            )

        return BatchSubmitResponse(
            operation="verify",
            results=final_results,
            chunks=chunks_sent,
            polled=poll,
            raw={"results": [r.to_dict() for r in final_results]},
        )


class AsyncInboxFound(_BaseClient):
    """Asynchronous Python client for InboxFound (`httpx.AsyncClient` if installed, else `asyncio.to_thread`).

    Example::

        async with AsyncInboxFound(api_key="...") as client:
            res = await client.verify("rachel@example.com")
            print(res.status, res.charged_usd)
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        user_agent: str | None = None,
        transport: AsyncTransport | None = None,
        use_httpx: bool = True,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        batch_poll_interval: float = DEFAULT_BATCH_POLL_INTERVAL,
        _sleep: Callable[[float], Awaitable[None]] | None = None,
        _monotonic: Callable[[], float] | None = None,
    ) -> None:
        super().__init__(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            user_agent=user_agent,
            poll_interval=poll_interval,
            batch_poll_interval=batch_poll_interval,
        )
        self._transport: AsyncTransport = transport or DefaultAsyncTransport(use_httpx=use_httpx)
        self._sleep: Callable[[float], Awaitable[None]] = _sleep or asyncio.sleep
        self._monotonic: Callable[[], float] = _monotonic or time.monotonic

    @property
    def transport_backend(self) -> str:
        backend = getattr(self._transport, "backend", None)
        return str(backend) if backend is not None else "custom"

    async def aclose(self) -> None:
        aclose_fn = getattr(self._transport, "aclose", None)
        if callable(aclose_fn):
            result = aclose_fn()
            if inspect.isawaitable(result):
                await result

    async def __aenter__(self) -> AsyncInboxFound:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.aclose()

    async def _emit_progress(
        self,
        on_progress: AsyncProgressCallback | None,
        progress: BatchProgress,
    ) -> None:
        if on_progress is None:
            return
        maybe_awaitable = on_progress(progress)
        if inspect.isawaitable(maybe_awaitable):
            await maybe_awaitable

    async def _request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        json_body: Any = None,
        extra_headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        allow_retry_pending_408: bool = False,
    ) -> tuple[int, Any, dict[str, str]]:
        req = self._build_request(
            method,
            path,
            query=query,
            json_body=json_body,
            extra_headers=extra_headers,
            timeout=timeout,
        )
        for attempt in range(self._max_retries + 1):
            try:
                resp = await self._transport(req)
                return self._decode_response(
                    resp,
                    allow_retry_pending_408=allow_retry_pending_408,
                )
            except (RateLimitError, ServerError) as exc:
                if attempt >= self._max_retries:
                    raise
                delay = _compute_retry_delay(attempt, exc)
                if delay > 0:
                    await self._sleep(delay)
        raise InboxFoundError("Retry loop terminated unexpectedly")  # pragma: no cover

    async def _poll_job_to_terminal(
        self,
        job: JobResponse[Any],
        *,
        max_poll_seconds: float,
    ) -> JobResponse[Any]:
        if job.is_terminal or job.id is None:
            return job
        deadline = self._monotonic() + max_poll_seconds
        current = job
        sleep_delay = self._poll_interval

        while current.is_pending and current.id is not None:
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise InboxFoundTimeoutError(
                    f"Job {current.id} did not settle within {max_poll_seconds}s "
                    f"(execution_state={current.execution_state})",
                    code="poll_timeout",
                    body=current.raw,
                )
            call_started = self._monotonic()
            current = await self.get_job(current.id, wait=True)
            if current.is_terminal:
                return current
            call_elapsed = self._monotonic() - call_started
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise InboxFoundTimeoutError(
                    f"Job {current.id} did not settle within {max_poll_seconds}s "
                    f"(execution_state={current.execution_state})",
                    code="poll_timeout",
                    body=current.raw,
                )
            wait_for = min(max(0.0, sleep_delay - call_elapsed), remaining)
            if wait_for > 0:
                await self._sleep(wait_for)
            sleep_delay = min(max(sleep_delay * 1.5, 0.25), 5.0)

        return current

    async def account(self) -> AccountInfo:
        """Read your live wallet balance, rates, lookup estimates, and API key scopes."""
        _, data, _ = await self._request("GET", "/api/v1/account")
        if not isinstance(data, Mapping):
            raise InboxFoundError("Unexpected response body from /api/v1/account", body=data)
        return AccountInfo.from_dict(data)

    async def get_job(
        self,
        job_id: str,
        *,
        wait: bool | int = False,
        retry_pending: bool = False,
    ) -> JobResponse[Any]:
        """Read and optionally long-poll a single lookup job via GET /api/v1/jobs/{id}."""
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValidationError("job_id is required", code="invalid_job_id")
        query = _build_wait_query(wait=wait, retry_pending=retry_pending)
        encoded_id = quote(job_id.strip(), safe="")
        _, data, headers = await self._request(
            "GET",
            f"/api/v1/jobs/{encoded_id}",
            query=query,
            allow_retry_pending_408=retry_pending,
        )
        if not isinstance(data, Mapping):
            raise InboxFoundError("Unexpected response body from /api/v1/jobs/{id}", body=data)
        return JobResponse.from_dict(data, idempotency_key=headers.get("idempotency-key"))

    async def get_jobs_batch(self, job_ids: Sequence[str]) -> BatchPollResponse:
        """Read up to N jobs via POST /api/v1/jobs/batch, auto-chunking into slices of 20."""
        ids_list = [str(jid).strip() for jid in job_ids]
        if not ids_list:
            return BatchPollResponse(jobs=[], chunks=0, raw={"jobs": []})
        if any(not jid for jid in ids_list):
            raise ValidationError("job_ids cannot contain empty strings", code="invalid_job_id")

        all_jobs: list[JobResponse[Any]] = []
        raw_jobs: list[Any] = []
        chunks = 0
        for start in range(0, len(ids_list), MAX_JOBS_BATCH_IDS):
            slice_ids = ids_list[start : start + MAX_JOBS_BATCH_IDS]
            _, data, _ = await self._request(
                "POST",
                "/api/v1/jobs/batch",
                json_body={"ids": slice_ids},
            )
            chunks += 1
            if not isinstance(data, Mapping) or not isinstance(data.get("jobs"), list):
                raise InboxFoundError(
                    "Unexpected response body from /api/v1/jobs/batch",
                    body=data,
                )
            for item in data["jobs"]:
                if isinstance(item, Mapping):
                    all_jobs.append(JobResponse.from_dict(item))
                    raw_jobs.append(dict(item))

        return BatchPollResponse(jobs=all_jobs, chunks=chunks, raw={"jobs": raw_jobs})

    async def find(
        self,
        domain: str,
        *,
        name: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        wait: bool | int = True,
        retry_pending: bool = False,
        idempotency_key: str | None = None,
        poll: bool = True,
        max_poll_seconds: float = 300.0,
    ) -> JobResponse[FindResult]:
        """Find a person's work email address via POST /api/v1/find (+ automatic polling)."""
        payload = _build_find_payload(
            domain,
            name=name,
            first_name=first_name,
            last_name=last_name,
        )
        query = _build_wait_query(wait=wait, retry_pending=retry_pending)
        extra_headers: dict[str, str] = {}
        if idempotency_key is not None:
            extra_headers["Idempotency-Key"] = idempotency_key

        _, data, headers = await self._request(
            "POST",
            "/api/v1/find",
            query=query,
            json_body=payload,
            extra_headers=extra_headers,
            allow_retry_pending_408=retry_pending,
        )
        if not isinstance(data, Mapping):
            raise InboxFoundError("Unexpected response body from /api/v1/find", body=data)
        job: JobResponse[FindResult] = JobResponse.from_dict(
            data,
            idempotency_key=headers.get("idempotency-key") or idempotency_key,
        )
        if poll and job.is_pending:
            polled = await self._poll_job_to_terminal(job, max_poll_seconds=max_poll_seconds)
            if polled.idempotency_key is None and job.idempotency_key is not None:
                polled = JobResponse(
                    id=polled.id,
                    operation=polled.operation,
                    execution_state=polled.execution_state,
                    billing=polled.billing,
                    charged_micros=polled.charged_micros,
                    rate_micros=polled.rate_micros,
                    result=polled.result,
                    billing_info=polled.billing_info,
                    skipped_upstream=polled.skipped_upstream,
                    upstream_status=polled.upstream_status,
                    idempotency_key=job.idempotency_key,
                    raw=polled.raw,
                )
            return polled
        return job

    async def verify(
        self,
        email: str,
        *,
        wait: bool | int = True,
        retry_pending: bool = False,
        idempotency_key: str | None = None,
        upstream_status: str | None = None,
        only_catch_all_or_risky: bool = False,
        poll: bool = True,
        max_poll_seconds: float = 300.0,
    ) -> JobResponse[VerifyResult]:
        """Verify an email address via POST /api/v1/verify with optional $0 upstream short-circuit."""
        if not isinstance(email, str) or not email.strip():
            raise ValidationError("email is required", code="invalid_email")
        cleaned_email = email.strip()

        decided = should_skip_upstream(
            upstream_status,
            only_catch_all_or_risky=only_catch_all_or_risky,
        )
        if decided is not None:
            assert upstream_status is not None
            return JobResponse.skipped_upstream_verify(
                email=cleaned_email,
                decided_status=decided,
                upstream_status=upstream_status,
                idempotency_key=idempotency_key,
            )

        query = _build_wait_query(wait=wait, retry_pending=retry_pending)
        extra_headers: dict[str, str] = {}
        if idempotency_key is not None:
            extra_headers["Idempotency-Key"] = idempotency_key

        _, data, headers = await self._request(
            "POST",
            "/api/v1/verify",
            query=query,
            json_body={"email": cleaned_email},
            extra_headers=extra_headers,
            allow_retry_pending_408=retry_pending,
        )
        if not isinstance(data, Mapping):
            raise InboxFoundError("Unexpected response body from /api/v1/verify", body=data)
        job: JobResponse[VerifyResult] = JobResponse.from_dict(
            data,
            idempotency_key=headers.get("idempotency-key") or idempotency_key,
        )
        if upstream_status is not None and job.upstream_status is None:
            job = JobResponse(
                id=job.id,
                operation=job.operation,
                execution_state=job.execution_state,
                billing=job.billing,
                charged_micros=job.charged_micros,
                rate_micros=job.rate_micros,
                result=job.result,
                billing_info=job.billing_info,
                skipped_upstream=job.skipped_upstream,
                upstream_status=upstream_status,
                idempotency_key=job.idempotency_key,
                raw=job.raw,
            )

        if poll and job.is_pending:
            polled = await self._poll_job_to_terminal(job, max_poll_seconds=max_poll_seconds)
            if polled.idempotency_key is None or (
                upstream_status is not None and polled.upstream_status is None
            ):
                polled = JobResponse(
                    id=polled.id,
                    operation=polled.operation,
                    execution_state=polled.execution_state,
                    billing=polled.billing,
                    charged_micros=polled.charged_micros,
                    rate_micros=polled.rate_micros,
                    result=polled.result,
                    billing_info=polled.billing_info,
                    skipped_upstream=polled.skipped_upstream,
                    upstream_status=polled.upstream_status or upstream_status,
                    idempotency_key=polled.idempotency_key or job.idempotency_key,
                    raw=polled.raw,
                )
            return polled
        return job

    async def _poll_batch_results(
        self,
        operation: Operation,
        results: list[BatchItemResult[Any]],
        *,
        on_progress: AsyncProgressCallback | None,
        max_poll_seconds: float,
        started_at: float,
    ) -> list[BatchItemResult[Any]]:
        deadline = self._monotonic() + max_poll_seconds
        sleep_delay = self._batch_poll_interval

        while True:
            pending_indices_by_id: dict[str, list[int]] = {}
            for idx, item in enumerate(results):
                if item.is_pending and item.job is not None and item.job.id is not None:
                    pending_indices_by_id.setdefault(item.job.id, []).append(idx)

            if not pending_indices_by_id:
                return results

            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise InboxFoundTimeoutError(
                    f"Batch {operation} had {len(pending_indices_by_id)} pending job(s) after "
                    f"{max_poll_seconds}s",
                    code="poll_timeout",
                )

            poll_resp = await self.get_jobs_batch(list(pending_indices_by_id.keys()))
            for updated_job in poll_resp.jobs:
                if updated_job.id is None:
                    continue
                for idx in pending_indices_by_id.get(updated_job.id, ()):
                    orig = results[idx]
                    merged_job = updated_job
                    if orig.upstream_status is not None and merged_job.upstream_status is None:
                        merged_job = JobResponse(
                            id=merged_job.id,
                            operation=merged_job.operation,
                            execution_state=merged_job.execution_state,
                            billing=merged_job.billing,
                            charged_micros=merged_job.charged_micros,
                            rate_micros=merged_job.rate_micros,
                            result=merged_job.result,
                            billing_info=merged_job.billing_info,
                            skipped_upstream=merged_job.skipped_upstream,
                            upstream_status=orig.upstream_status,
                            idempotency_key=merged_job.idempotency_key,
                            raw=merged_job.raw,
                        )
                    results[idx] = orig.with_job(merged_job)

            await self._emit_progress(
                on_progress,
                _build_batch_progress(operation, results, started_at, self._monotonic()),
            )

            still_pending = any(item.is_pending for item in results)
            if not still_pending:
                return results

            remaining = deadline - self._monotonic()
            if remaining <= 0:
                raise InboxFoundTimeoutError(
                    f"Batch {operation} did not settle within {max_poll_seconds}s",
                    code="poll_timeout",
                )
            wait_for = min(sleep_delay, remaining)
            if wait_for > 0:
                await self._sleep(wait_for)
            sleep_delay = min(max(sleep_delay * 1.25, 0.25), 5.0)

    async def find_batch(
        self,
        jobs: Sequence[FindBatchItemLike],
        *,
        poll: bool = True,
        on_progress: AsyncProgressCallback | None = None,
        max_poll_seconds: float = 600.0,
    ) -> BatchSubmitResponse[FindResult]:
        """Submit any number of find jobs via POST /api/v1/find/batch (auto-chunks >1,000) and optionally poll."""
        if not jobs:
            return BatchSubmitResponse(
                operation="find",
                results=[],
                chunks=0,
                polled=poll,
                raw={"results": []},
            )

        started_at = self._monotonic()
        prepared = _prepare_find_batch_items(jobs)
        chunks_payload = _chunk_payload_items(prepared)

        all_results: list[BatchItemResult[FindResult]] = []
        raw_results: list[Any] = []
        for chunk in chunks_payload:
            _, data, _ = await self._request(
                "POST",
                "/api/v1/find/batch",
                json_body={"jobs": chunk},
            )
            if not isinstance(data, Mapping) or not isinstance(data.get("results"), list):
                raise InboxFoundError(
                    "Unexpected response body from /api/v1/find/batch",
                    body=data,
                )
            for item in data["results"]:
                if isinstance(item, Mapping):
                    all_results.append(_parse_batch_item_result("find", item))
                    raw_results.append(dict(item))

        await self._emit_progress(
            on_progress,
            _build_batch_progress("find", all_results, started_at, self._monotonic()),
        )

        if poll and any(item.is_pending for item in all_results):
            all_results = await self._poll_batch_results(
                "find",
                all_results,
                on_progress=on_progress,
                max_poll_seconds=max_poll_seconds,
                started_at=started_at,
            )

        return BatchSubmitResponse(
            operation="find",
            results=all_results,
            chunks=len(chunks_payload),
            polled=poll,
            raw={"results": [r.to_dict() for r in all_results] if poll else raw_results},
        )

    async def verify_batch(
        self,
        jobs: Sequence[VerifyBatchItemLike],
        *,
        poll: bool = True,
        only_catch_all_or_risky: bool = False,
        on_progress: AsyncProgressCallback | None = None,
        max_poll_seconds: float = 600.0,
    ) -> BatchSubmitResponse[VerifyResult]:
        """Submit any number of verify jobs via POST /api/v1/verify/batch with $0 upstream skipping and optional polling."""
        if not jobs:
            return BatchSubmitResponse(
                operation="verify",
                results=[],
                chunks=0,
                polled=poll,
                raw={"results": []},
            )

        started_at = self._monotonic()
        slots, to_submit = _prepare_verify_batch_items(
            jobs,
            only_catch_all_or_risky=only_catch_all_or_risky,
        )

        chunks_sent = 0
        if to_submit:
            payload_items = [entry[1] for entry in to_submit]
            chunks_payload = _chunk_payload_items(payload_items)
            cursor = 0
            for chunk in chunks_payload:
                _, data, _ = await self._request(
                    "POST",
                    "/api/v1/verify/batch",
                    json_body={"jobs": chunk},
                )
                chunks_sent += 1
                if not isinstance(data, Mapping) or not isinstance(data.get("results"), list):
                    raise InboxFoundError(
                        "Unexpected response body from /api/v1/verify/batch",
                        body=data,
                    )
                chunk_results = data["results"]
                for offset, item in enumerate(chunk_results):
                    orig_idx, _, upstream_status = to_submit[cursor + offset]
                    if isinstance(item, Mapping):
                        slots[orig_idx] = _parse_batch_item_result(
                            "verify",
                            item,
                            upstream_status=upstream_status,
                        )
                cursor += len(chunk)

        final_results: list[BatchItemResult[VerifyResult]] = [
            slot for slot in slots if slot is not None
        ]

        await self._emit_progress(
            on_progress,
            _build_batch_progress("verify", final_results, started_at, self._monotonic()),
        )

        if poll and any(item.is_pending for item in final_results):
            final_results = await self._poll_batch_results(
                "verify",
                final_results,
                on_progress=on_progress,
                max_poll_seconds=max_poll_seconds,
                started_at=started_at,
            )

        return BatchSubmitResponse(
            operation="verify",
            results=final_results,
            chunks=chunks_sent,
            polled=poll,
            raw={"results": [r.to_dict() for r in final_results]},
        )
