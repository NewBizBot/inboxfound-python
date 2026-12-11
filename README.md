# InboxFound Python SDK & CLI

Official, **zero-dependency** Python 3.10+ SDK and CLI for [InboxFound](https://inboxfound.com/integrations/sdk) — B2B email finding and catch-all email verification backed by live mailbox & identity resolution.

- **Zero mandatory runtime dependencies** (`pip install inboxfound` uses Python stdlib only — no version conflicts).
- **Sync & Async clients** (`InboxFound` via `urllib.request`, `AsyncInboxFound` via `httpx.AsyncClient` when installed or zero-install `asyncio.to_thread` fallback).
- **100% OpenAPI v1 parity** across all 7 REST endpoints with typed frozen dataclasses (`py.typed` / PEP 561).
- **Built-in polling, chunking, and retries**: auto-polls `202` jobs via `GET /api/v1/jobs/:id?wait=true`, auto-chunks `>20` IDs on `POST /api/v1/jobs/batch` and `>1,000` rows on batch submits, and retries `429`/`5xx` with jittered exponential backoff honoring `Retry-After`.
- **Catch-All Second-Pass `$0.00` short-circuit**: skip already-decided `valid`/`invalid` rows from BounceVerify, ZeroBounce, MillionVerifier, or NeverBounce locally at `$0.00` — both in Python and via `inboxfound rescue`.

## Pricing

Pay only for definite answers. Unresolved, `catch_all`, `unknown`, `not_found`, and failed lookups are released at **`$0.00`**:

| Operation | Price | Billed When | Unresolved / Failed |
|---|---:|---|---:|
| **Email Find** (`POST /api/v1/find`) | **$0.008** (`$8 / 1k`) | Exactly one candidate qualifies (`status="found"`) | **$0.00** |
| **Email Verify** (`POST /api/v1/verify`) | **$0.002** (`$2 / 1k`) | Definite `valid` (incl. catch-all `profile_linked`) or `invalid` | **$0.00** |
| **Account / Job Status** | **$0.00** | Always free (`GET /api/v1/account`, `GET /api/v1/jobs/:id`, `POST /api/v1/jobs/batch`) | **$0.00** |

## Verified Catch-All Benchmark (Dec 11, 2026)

Live blind Wave-4 production benchmark across 246 unique jobs (176 confirmed SMTP catch-all & enterprise-gateway targets + 70 blind fabricated nonexistent negative controls on the exact same domains, 100% completion):

| Mail Stack (Confirmed SMTP Catch-All / Gateway) | Real Targets | Resolved `valid` | Unresolved (`$0.00` billed) | Blind Negative-Control FP Rate |
|---|---:|---:|---:|---:|
| **Google Workspace** (SMTP catch-all) | 60 | **59 / 60 (98.3%)** | 1 (`catch_all`) | **0 / 20 (0.0%)** |
| **Microsoft 365** (SMTP catch-all) | 39 | **37 / 39 (94.9%)** | 2 (`catch_all`) | **0 / 20 (0.0%)** |
| **Enterprise Security Gateways** (Proofpoint, Barracuda, Mimecast) | 40 | **39 / 40 (97.5%)** | 1 (`unknown`) | **0 / 15 (0.0%)** |
| — Proofpoint | 28 | 27 / 28 (96.4%) | 1 | — |
| — Barracuda | 7 | 7 / 7 (100.0%) | 0 | — |
| — Mimecast | 5 | 5 / 5 (100.0%) | 0 | — |
| **Custom MX (GWS/M365-backed)** | 15 | **15 / 15 (100.0%)** | 0 | **0 / 15 (0.0%)** |
| **Opaque Self-Hosted Catch-All** | 12 | 0 / 12 (0.0%) | 12 (`$0.00`) | — |
| **Custom MX Historical Comparator-Invalid (Disagreements)** | 10 | 6 / 10 (unverified disagreement) | 4 (`$0.00`) | — |
| **All Blind Fabricated Negative Controls** | **70** | **0 false positives** | **69 held + 1 `invalid`** | **0 / 70 (0.00%)** |

> *Methodology note:* Positive target cohorts are stratified from historical third-party comparator (AMF) labels rather than live inbox-send delivery receipts; the 10 historical comparator-invalid rows are disclosed separately as unverified disagreements. Observed `0 / 70` control FP does not establish a 0% population FP rate. Catch-all median latency is ~89s (p95 ~194s); the SDK defaults to `max_poll_seconds=300.0`.

## Installation

Install directly from GitHub (zero mandatory dependencies — Python stdlib only):

```bash
pip install git+https://github.com/NewBizBot/inboxfound-python.git
# Once published to PyPI:
# pip install inboxfound
```

Optional native async HTTP transport via `httpx` (not required — `AsyncInboxFound` works out of the box via `asyncio.to_thread`):

```bash
pip install "inboxfound[async] @ git+https://github.com/NewBizBot/inboxfound-python.git"
```

Set your API key via environment variable:

```bash
export INBOXFOUND_API_KEY="ak_your_api_key"
```

## Quickstart

### Synchronous Client

```python
from inboxfound import InboxFound

with InboxFound() as client:  # reads INBOXFOUND_API_KEY
    # Pre-flight wallet check ($0.00)
    acct = client.account()
    print(f"Available: ${acct.available_usd:.2f} (~{acct.estimates.verifies:,} verifies)")

    # Find a work email (auto-polls if 202 queued/running)
    found = client.find("example.com", name="Rachel Okafor")
    print(found.email, found.status, found.result.confidence, found.charged_usd)

    # Or split first/last name
    found2 = client.find("example.com", first_name="Rachel", last_name="Okafor")

    # Verify a single address (including catch-all identity resolution)
    verified = client.verify("rachel@example.com")
    print(verified.status, verified.result.reason, verified.result.provider)

    # Catch-All Second-Pass local $0.00 short-circuit
    skipped = client.verify(
        "rachel@example.com",
        upstream_status="deliverable",
        only_catch_all_or_risky=True,
    )
    assert skipped.skipped_upstream is True
    assert skipped.charged_micros == 0
```

### Asynchronous Client

```python
import asyncio
from inboxfound import AsyncInboxFound

async def main() -> None:
    async with AsyncInboxFound() as client:
        res = await client.verify("rachel@example.com")
        print(res.status, res.result.reason, res.charged_usd)

asyncio.run(main())
```

### Batch Find & Batch Catch-All Rescue

Both `find_batch` and `verify_batch` automatically generate deterministic idempotency keys, chunk payloads larger than 1,000 rows, skip already-decided upstream rows locally at `$0.00` (when `only_catch_all_or_risky=True`), and poll pending jobs in chunks of 20 via `POST /api/v1/jobs/batch`:

```python
from inboxfound import InboxFound, VerifyBatchInput

rows = [
    VerifyBatchInput(email="rachel@example.com", upstream_status="valid"),      # skipped at $0.00
    VerifyBatchInput(email="jordan@example.com", upstream_status="catch_all"),  # verified via API
    VerifyBatchInput(email="sam@example.com", upstream_status="risky"),         # verified via API
    VerifyBatchInput(email="bounce@example.com", upstream_status="invalid"),    # skipped at $0.00
]

with InboxFound() as client:
    batch = client.verify_batch(
        rows,
        only_catch_all_or_risky=True,
        poll=True,
        on_progress=lambda p: print(f"{p.completed}/{p.total} settled ({p.pending} pending)"),
    )
    print(f"Skipped at $0: {batch.skipped_upstream_count}, charged: ${batch.total_charged_usd:.4f}")
```

## CLI Usage

```bash
# Check live wallet balance, rates, and key scopes
inboxfound account
inboxfound account --json

# Find a work email
inboxfound find --name "Rachel Okafor" --domain example.com
inboxfound find --first Rachel --last Okafor --domain example.com --json

# Verify an email (with optional $0 local skip for upstream-decided statuses)
inboxfound verify rachel@example.com
inboxfound verify rachel@example.com --upstream-status catch_all --only-catch-all

# Inspect an existing job
inboxfound job 3f6b1c2e-8d47-4a0b-9e21-6c5d4b3a2f10 --wait

# Rescue catch-all / risky / unknown rows from an upstream verifier CSV
# Auto-detects email + status columns from BounceVerify, ZeroBounce, MillionVerifier, NeverBounce
inboxfound rescue exports/leads.csv --dry-run
inboxfound rescue exports/leads.csv -o exports/leads.rescued.csv
```

## Error Handling

All API and client failures raise typed subclasses of `InboxFoundError`:

- `AuthenticationError` (`401`, `403`, or missing API key)
- `InsufficientBalanceError` (`402`)
- `ValidationError` (`400`, `413`, or invalid local arguments)
- `NotFoundError` (`404`)
- `ConflictError` (`409` idempotency conflict)
- `RateLimitError` (`429`, includes `.retry_after` in seconds; retried automatically up to `max_retries`)
- `TimeoutError` (`408`, socket timeout, or polling deadline exceeded)
- `ServerError` (`5xx`; retried automatically up to `max_retries`)

## Links & Support

- **Docs:** [docs.inboxfound.com](https://docs.inboxfound.com)
- **SDK Portal:** [inboxfound.com/integrations/sdk](https://inboxfound.com/integrations/sdk)
- **Source:** [github.com/NewBizBot/inboxfound-python](https://github.com/NewBizBot/inboxfound-python)
- **Support:** [jarvis@newbizbot.ai](mailto:jarvis@newbizbot.ai)

## License

MIT — Copyright (c) 2026 NewBizBot, Inc.
