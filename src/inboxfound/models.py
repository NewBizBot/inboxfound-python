"""Typed frozen dataclass models matching the InboxFound OpenAPI v1 specification."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Generic, Literal, Mapping, TypeVar

Operation = Literal["find", "verify"]
ExecutionState = Literal["queued", "running", "complete", "incomplete", "review"]
BillingState = Literal["reserved", "charged", "released"]
VerifyStatus = Literal["valid", "invalid", "catch_all", "unknown"]
VerifyReason = Literal[
    "recipient_accepted",
    "profile_linked",
    "recipient_rejected",
    "domain_cannot_receive",
    "catch_all_domain",
    "policy_block",
    "temporary_failure",
    "insufficient_evidence",
    "upstream_decided",
]
FindStatus = Literal["found", "not_found", "unknown"]
FindReason = Literal["qualified", "all_rejected", "ambiguous", "unconfirmed", "unavailable"]
FindConfidence = Literal["high", "medium", "low"]
FindMailbox = Literal["valid", "invalid", "catch_all", "unknown", "unverified"]

TERMINAL_EXECUTION_STATES: frozenset[str] = frozenset({"complete", "incomplete", "review"})
PENDING_EXECUTION_STATES: frozenset[str] = frozenset({"queued", "running"})

MICROS_PER_USD = 1_000_000

TResult = TypeVar("TResult", "VerifyResult", "FindResult", Any)


def _merge_raw(raw: Mapping[str, Any], known: dict[str, Any]) -> dict[str, Any]:
    merged = dict(raw)
    merged.update(known)
    return merged


@dataclass(frozen=True)
class AccountEstimates:
    """Estimated lookups remaining based on live balance and rates."""

    finds: int
    verifies: int
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AccountEstimates:
        return cls(
            finds=int(data.get("finds", 0)),
            verifies=int(data.get("verifies", 0)),
            raw=dict(data),
        )

    def to_dict(self) -> dict[str, Any]:
        return _merge_raw(self.raw, {"finds": self.finds, "verifies": self.verifies})


@dataclass(frozen=True)
class AccountRates:
    """Live per-lookup rates in micro-dollars (1 USD = 1,000,000 micros)."""

    find_micros: int
    verify_micros: int
    find_charging_enabled: bool
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def find_usd(self) -> float:
        return self.find_micros / MICROS_PER_USD

    @property
    def verify_usd(self) -> float:
        return self.verify_micros / MICROS_PER_USD

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AccountRates:
        return cls(
            find_micros=int(data.get("findMicros", 0)),
            verify_micros=int(data.get("verifyMicros", 0)),
            find_charging_enabled=bool(data.get("findChargingEnabled", True)),
            raw=dict(data),
        )

    def to_dict(self) -> dict[str, Any]:
        return _merge_raw(
            self.raw,
            {
                "findMicros": self.find_micros,
                "verifyMicros": self.verify_micros,
                "findChargingEnabled": self.find_charging_enabled,
            },
        )


@dataclass(frozen=True)
class AccountInfo:
    """Live wallet, rate, and API key scope snapshot from GET /api/v1/account."""

    id: str
    currency: str
    available_micros: int
    purchased_micros: int
    reserved_micros: int
    estimates: AccountEstimates
    rates: AccountRates
    scopes: list[str]
    auto_top_up_enabled: bool
    checked_at: str
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def available_usd(self) -> float:
        return self.available_micros / MICROS_PER_USD

    @property
    def purchased_usd(self) -> float:
        return self.purchased_micros / MICROS_PER_USD

    @property
    def reserved_usd(self) -> float:
        return self.reserved_micros / MICROS_PER_USD

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AccountInfo:
        estimates_data = data.get("estimates")
        rates_data = data.get("rates")
        scopes_data = data.get("scopes")
        return cls(
            id=str(data.get("id", "")),
            currency=str(data.get("currency", "USD")),
            available_micros=int(data.get("availableMicros", 0)),
            purchased_micros=int(data.get("purchasedMicros", 0)),
            reserved_micros=int(data.get("reservedMicros", 0)),
            estimates=AccountEstimates.from_dict(
                estimates_data if isinstance(estimates_data, Mapping) else {}
            ),
            rates=AccountRates.from_dict(
                rates_data if isinstance(rates_data, Mapping) else {}
            ),
            scopes=[str(s) for s in scopes_data] if isinstance(scopes_data, list) else [],
            auto_top_up_enabled=bool(data.get("autoTopUpEnabled", False)),
            checked_at=str(data.get("checkedAt", "")),
            raw=dict(data),
        )

    def to_dict(self) -> dict[str, Any]:
        return _merge_raw(
            self.raw,
            {
                "id": self.id,
                "currency": self.currency,
                "availableMicros": self.available_micros,
                "purchasedMicros": self.purchased_micros,
                "reservedMicros": self.reserved_micros,
                "estimates": self.estimates.to_dict(),
                "rates": self.rates.to_dict(),
                "scopes": list(self.scopes),
                "autoTopUpEnabled": self.auto_top_up_enabled,
                "checkedAt": self.checked_at,
            },
        )


@dataclass(frozen=True)
class BillingInfo:
    """Billing state and micro-dollar ledger amounts for a job."""

    billing: BillingState | str
    charged_micros: int
    rate_micros: int
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def state(self) -> BillingState | str:
        return self.billing

    @property
    def is_charged(self) -> bool:
        return self.billing == "charged"

    @property
    def charged_usd(self) -> float:
        return self.charged_micros / MICROS_PER_USD

    @property
    def rate_usd(self) -> float:
        return self.rate_micros / MICROS_PER_USD

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BillingInfo:
        billing_val = str(data.get("billing", "released"))
        charged = int(data.get("charged_micros", 0))
        rate = int(data.get("rate_micros", 0))
        return cls(
            billing=billing_val,
            charged_micros=charged,
            rate_micros=rate,
            raw={
                "billing": billing_val,
                "charged_micros": charged,
                "rate_micros": rate,
            },
        )

    def to_dict(self) -> dict[str, Any]:
        return _merge_raw(
            self.raw,
            {
                "billing": self.billing,
                "charged_micros": self.charged_micros,
                "rate_micros": self.rate_micros,
            },
        )


@dataclass(frozen=True)
class VerifyResult:
    """Settled email verification verdict (OpenAPI VerifyResult schema)."""

    operation: Literal["verify"] | str
    email: str | None
    status: VerifyStatus | str
    reason: VerifyReason | str
    provider: str | None
    domain: str | None
    catch_all: bool | None
    role: bool
    free: bool
    disposable: bool
    retryable: bool
    checked_at: str | None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> VerifyResult:
        raw_catch_all = data.get("catch_all")
        return cls(
            operation=str(data.get("operation", "verify")),
            email=data.get("email") if isinstance(data.get("email"), str) else None,
            status=str(data.get("status", "unknown")),
            reason=str(data.get("reason", "insufficient_evidence")),
            provider=data.get("provider") if isinstance(data.get("provider"), str) else None,
            domain=data.get("domain") if isinstance(data.get("domain"), str) else None,
            catch_all=bool(raw_catch_all) if raw_catch_all is not None else None,
            role=bool(data.get("role", False)),
            free=bool(data.get("free", False)),
            disposable=bool(data.get("disposable", False)),
            retryable=bool(data.get("retryable", False)),
            checked_at=data.get("checked_at") if isinstance(data.get("checked_at"), str) else None,
            raw=dict(data),
        )

    def to_dict(self) -> dict[str, Any]:
        return _merge_raw(
            self.raw,
            {
                "operation": self.operation,
                "email": self.email,
                "status": self.status,
                "reason": self.reason,
                "provider": self.provider,
                "domain": self.domain,
                "catch_all": self.catch_all,
                "role": self.role,
                "free": self.free,
                "disposable": self.disposable,
                "retryable": self.retryable,
                "checked_at": self.checked_at,
            },
        )


@dataclass(frozen=True)
class FindResult:
    """Settled email finding verdict (OpenAPI FindResult schema)."""

    operation: Literal["find"] | str
    email: str | None
    status: FindStatus | str
    reason: FindReason | str
    confidence: FindConfidence | str | None
    mailbox: FindMailbox | str
    provider: str | None
    domain: str | None
    role: bool
    free: bool
    disposable: bool
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FindResult:
        raw_conf = data.get("confidence")
        return cls(
            operation=str(data.get("operation", "find")),
            email=data.get("email") if isinstance(data.get("email"), str) else None,
            status=str(data.get("status", "unknown")),
            reason=str(data.get("reason", "unconfirmed")),
            confidence=str(raw_conf) if raw_conf is not None else None,
            mailbox=str(data.get("mailbox", "unverified")),
            provider=data.get("provider") if isinstance(data.get("provider"), str) else None,
            domain=data.get("domain") if isinstance(data.get("domain"), str) else None,
            role=bool(data.get("role", False)),
            free=bool(data.get("free", False)),
            disposable=bool(data.get("disposable", False)),
            raw=dict(data),
        )

    def to_dict(self) -> dict[str, Any]:
        return _merge_raw(
            self.raw,
            {
                "operation": self.operation,
                "email": self.email,
                "status": self.status,
                "reason": self.reason,
                "confidence": self.confidence,
                "mailbox": self.mailbox,
                "provider": self.provider,
                "domain": self.domain,
                "role": self.role,
                "free": self.free,
                "disposable": self.disposable,
            },
        )


@dataclass(frozen=True)
class JobResponse(Generic[TResult]):
    """Durable lookup job envelope matching OpenAPI Job schema."""

    id: str | None
    operation: Operation | str
    execution_state: ExecutionState | str
    billing: BillingState | str
    charged_micros: int
    rate_micros: int
    result: TResult | None
    billing_info: BillingInfo
    skipped_upstream: bool = False
    upstream_status: str | None = None
    idempotency_key: str | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def is_terminal(self) -> bool:
        """True when polling should stop (`complete`, `incomplete`, or `review`)."""
        return self.execution_state in TERMINAL_EXECUTION_STATES

    @property
    def is_pending(self) -> bool:
        """True while the job is still `queued` or `running`."""
        return self.execution_state in PENDING_EXECUTION_STATES

    @property
    def is_complete(self) -> bool:
        return self.execution_state == "complete"

    @property
    def is_charged(self) -> bool:
        return self.billing == "charged"

    @property
    def charged_usd(self) -> float:
        return self.charged_micros / MICROS_PER_USD

    @property
    def rate_usd(self) -> float:
        return self.rate_micros / MICROS_PER_USD

    @property
    def status(self) -> str | None:
        """Convenience accessor for `result.status` when a result is present."""
        return getattr(self.result, "status", None) if self.result is not None else None

    @property
    def email(self) -> str | None:
        """Convenience accessor for `result.email` when a result is present."""
        return getattr(self.result, "email", None) if self.result is not None else None

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> JobResponse[Any]:
        operation = str(data.get("operation", ""))
        raw_result = data.get("result")
        parsed_result: VerifyResult | FindResult | None = None
        if isinstance(raw_result, Mapping):
            result_op = str(raw_result.get("operation") or operation)
            if result_op == "verify":
                parsed_result = VerifyResult.from_dict(raw_result)
            elif result_op == "find":
                parsed_result = FindResult.from_dict(raw_result)
        billing_info = BillingInfo.from_dict(data)
        raw_id = data.get("id")
        return cls(
            id=str(raw_id) if raw_id is not None else None,
            operation=operation,
            execution_state=str(data.get("execution_state", "queued")),
            billing=billing_info.billing,
            charged_micros=billing_info.charged_micros,
            rate_micros=billing_info.rate_micros,
            result=parsed_result,
            billing_info=billing_info,
            skipped_upstream=bool(data.get("skipped_upstream", False)),
            upstream_status=(
                str(data["upstream_status"])
                if data.get("upstream_status") is not None
                else None
            ),
            idempotency_key=idempotency_key,
            raw=dict(data),
        )

    @classmethod
    def skipped_upstream_verify(
        cls,
        *,
        email: str,
        decided_status: Literal["valid", "invalid"],
        upstream_status: str,
        idempotency_key: str | None = None,
    ) -> JobResponse[VerifyResult]:
        """Construct a local $0.00 JobResponse when an upstream verdict is already decided."""
        domain_part = email.split("@", 1)[1].strip().lower() if "@" in email else None
        is_disposable = upstream_status.strip().lower() == "disposable"
        result_raw: dict[str, Any] = {
            "operation": "verify",
            "email": email,
            "status": decided_status,
            "reason": "upstream_decided",
            "provider": None,
            "domain": domain_part,
            "catch_all": False,
            "role": False,
            "free": False,
            "disposable": is_disposable,
            "retryable": False,
            "checked_at": None,
            "skipped_upstream": True,
            "upstream_status": upstream_status,
        }
        result = VerifyResult.from_dict(result_raw)
        billing_info = BillingInfo(
            billing="released",
            charged_micros=0,
            rate_micros=0,
            raw={"billing": "released", "charged_micros": 0, "rate_micros": 0},
        )
        job_raw: dict[str, Any] = {
            "id": None,
            "operation": "verify",
            "execution_state": "complete",
            "billing": "released",
            "charged_micros": 0,
            "rate_micros": 0,
            "skipped_upstream": True,
            "upstream_status": upstream_status,
            "result": result_raw,
        }
        return cls(
            id=None,
            operation="verify",
            execution_state="complete",
            billing="released",
            charged_micros=0,
            rate_micros=0,
            result=result,
            billing_info=billing_info,
            skipped_upstream=True,
            upstream_status=upstream_status,
            idempotency_key=idempotency_key,
            raw=job_raw,
        )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "operation": self.operation,
            "execution_state": self.execution_state,
            "billing": self.billing,
            "charged_micros": self.charged_micros,
            "rate_micros": self.rate_micros,
            "result": self.result.to_dict() if self.result is not None else None,
        }
        if self.skipped_upstream:
            payload["skipped_upstream"] = True
            payload["upstream_status"] = self.upstream_status
        if self.idempotency_key is not None:
            payload["idempotency_key"] = self.idempotency_key
        return _merge_raw(self.raw, payload)


@dataclass(frozen=True)
class FindBatchInput:
    """Typed input item for `find_batch`."""

    domain: str
    name: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    key: str | None = None


@dataclass(frozen=True)
class VerifyBatchInput:
    """Typed input item for `verify_batch`."""

    email: str
    key: str | None = None
    upstream_status: str | None = None


@dataclass(frozen=True)
class BatchItemResult(Generic[TResult]):
    """Per-item outcome inside a `BatchSubmitResponse`."""

    key: str
    job: JobResponse[TResult] | None
    error: str | None
    email: str | None = None
    name: str | None = None
    domain: str | None = None
    skipped_upstream: bool = False
    upstream_status: str | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def charged_micros(self) -> int:
        return self.job.charged_micros if self.job is not None else 0

    @property
    def status(self) -> str | None:
        return self.job.status if self.job is not None else None

    @property
    def is_pending(self) -> bool:
        return self.job is not None and self.job.is_pending

    @property
    def is_terminal(self) -> bool:
        return self.error is not None or self.skipped_upstream or (
            self.job is not None and self.job.is_terminal
        )

    def with_job(self, updated_job: JobResponse[TResult]) -> BatchItemResult[TResult]:
        return BatchItemResult(
            key=self.key,
            job=updated_job,
            error=self.error,
            email=self.email,
            name=self.name,
            domain=self.domain,
            skipped_upstream=self.skipped_upstream,
            upstream_status=self.upstream_status,
            raw={**self.raw, "job": updated_job.to_dict()},
        )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "key": self.key,
            "job": self.job.to_dict() if self.job is not None else None,
            "error": self.error,
        }
        if self.email is not None or "email" in self.raw:
            payload["email"] = self.email
        if self.name is not None or "name" in self.raw:
            payload["name"] = self.name
        if self.domain is not None or "domain" in self.raw:
            payload["domain"] = self.domain
        if self.skipped_upstream:
            payload["skipped_upstream"] = True
            payload["upstream_status"] = self.upstream_status
        return _merge_raw(self.raw, payload)


@dataclass(frozen=True)
class BatchProgress:
    """Progress snapshot passed to `on_progress` during batch polling."""

    operation: Operation | str
    total: int
    submitted: int
    skipped_upstream: int
    completed: int
    pending: int
    errors: int
    elapsed_seconds: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "operation": self.operation,
            "total": self.total,
            "submitted": self.submitted,
            "skipped_upstream": self.skipped_upstream,
            "completed": self.completed,
            "pending": self.pending,
            "errors": self.errors,
            "elapsed_seconds": self.elapsed_seconds,
        }


@dataclass(frozen=True)
class BatchSubmitResponse(Generic[TResult]):
    """Aggregated response from `find_batch` or `verify_batch` across all chunks."""

    operation: Operation | str
    results: list[BatchItemResult[TResult]]
    chunks: int
    polled: bool
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def total_count(self) -> int:
        return len(self.results)

    @property
    def skipped_upstream_count(self) -> int:
        return sum(1 for item in self.results if item.skipped_upstream)

    @property
    def error_count(self) -> int:
        return sum(1 for item in self.results if item.error is not None)

    @property
    def submitted_count(self) -> int:
        return sum(1 for item in self.results if not item.skipped_upstream)

    @property
    def completed_count(self) -> int:
        return sum(
            1
            for item in self.results
            if item.job is not None and item.job.is_terminal
        )

    @property
    def pending_count(self) -> int:
        return sum(1 for item in self.results if item.is_pending)

    @property
    def all_terminal(self) -> bool:
        return self.pending_count == 0

    @property
    def total_charged_micros(self) -> int:
        return sum(item.charged_micros for item in self.results)

    @property
    def total_charged_usd(self) -> float:
        return self.total_charged_micros / MICROS_PER_USD

    @property
    def jobs(self) -> list[JobResponse[TResult]]:
        return [item.job for item in self.results if item.job is not None]

    def to_dict(self) -> dict[str, Any]:
        return _merge_raw(
            self.raw,
            {
                "operation": self.operation,
                "chunks": self.chunks,
                "polled": self.polled,
                "results": [item.to_dict() for item in self.results],
            },
        )


@dataclass(frozen=True)
class BatchPollResponse:
    """Aggregated response from `get_jobs_batch` across all 20-ID chunks."""

    jobs: list[JobResponse[Any]]
    chunks: int
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def pending_ids(self) -> list[str]:
        return [job.id for job in self.jobs if job.is_pending and job.id is not None]

    @property
    def pending_count(self) -> int:
        return sum(1 for job in self.jobs if job.is_pending)

    @property
    def completed_count(self) -> int:
        return sum(1 for job in self.jobs if job.is_terminal)

    @property
    def all_terminal(self) -> bool:
        return self.pending_count == 0

    @property
    def total_charged_micros(self) -> int:
        return sum(job.charged_micros for job in self.jobs)

    @property
    def total_charged_usd(self) -> float:
        return self.total_charged_micros / MICROS_PER_USD

    @property
    def by_id(self) -> dict[str, JobResponse[Any]]:
        return {job.id: job for job in self.jobs if job.id is not None}

    def to_dict(self) -> dict[str, Any]:
        return _merge_raw(
            self.raw,
            {
                "chunks": self.chunks,
                "jobs": [job.to_dict() for job in self.jobs],
            },
        )
