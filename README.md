# InboxFound Python SDK & CLI

Official, **zero-dependency** Python 3.10+ SDK and CLI for [InboxFound](https://inboxfound.com/integrations/sdk) — B2B email finding and catch-all email verification backed by live mailbox & identity resolution.

- **Zero mandatory runtime dependencies** for the standard library client.
- **Sync & Async clients** (`InboxFound` via `urllib.request`, `AsyncInboxFound` via `httpx.AsyncClient` when installed or zero-install `asyncio.to_thread` fallback).
- **100% OpenAPI v1 parity** across all 7 REST endpoints with typed frozen dataclasses (`py.typed` / PEP 561).
- **Built-in polling, chunking, and retries**: auto-polls `202` jobs via `GET /api/v1/jobs/:id?wait=true`, auto-chunks `>20` IDs on `POST /api/v1/jobs/batch` and `>1,000` rows on batch submits, and retries `429`/`5xx` with jittered exponential backoff honoring `Retry-After`.
- **Catch-All Second-Pass `$0.00` short-circuit**: skip already-decided `valid`/`invalid` rows from BounceVerify, ZeroBounce, MillionVerifier, or NeverBounce locally at `$0.00` — both in Python and via `inboxfound rescue`.

[Connect to Claude](https://claude.ai/plugins/id/plugin_01HEw5ib4zvTAFjSdHye28Jp) · [Five Claude workflows](https://inboxfound.com/integrations/claude?utm_source=github&utm_medium=referral&utm_campaign=claude#workflows)

## Pricing

Pay only for definite answers. Unresolved, `catch_all`, `unknown`, `not_found`, and failed lookups are released at **`$0.00`**:

| Operation | Price | Billed When | Unresolved / Failed |
|---|---:|---|---:|
| **Email Find** (`POST /api/v1/find`) | **$0.008** (`$8 / 1k`) | Exactly one candidate qualifies (`status="found"`) | **$0.00** |
| **Email Verify** (`POST /api/v1/verify`) | **$0.002** (`$2 / 1k`) | Definite `valid` (incl. catch-all `profile_linked`) or `invalid` | **$0.00** |
| **Account / Job Status** | **$0.00** | Always free (`GET /api/v1/account`, `GET /api/v1/jobs/:id`, `POST /api/v1/jobs/batch`) | **$0.00** |

> **Catch-all latency note:** Standard SMTP checks finish in seconds; catch-all second-pass checks typically take ~1–2 minutes (zero test emails sent). The SDK defaults to `max_poll_seconds=300.0` so slow catch-all jobs settle cleanly.

## Installation

Install the prebuilt Python 3.10+ wheel in a virtual environment. Preview an existing CSV locally before setting up an account.

```sh
python -m pip install https://github.com/NewBizBot/inboxfound-python/releases/download/v1.0.0/inboxfound-1.0.0-py3-none-any.whl
inboxfound rescue leads.csv --dry-run
```

The preview shows how many rows need a second check and what they could cost. It requires no API key and sends no rows to InboxFound. Check the counts before running a live batch, especially if the status column is missing or has empty cells.

For live checks, [create an account](https://inboxfound.com/sign-up?utm_source=github&utm_medium=package&utm_campaign=python), [create a scoped API key](https://inboxfound.com/app/keys) and set `INBOXFOUND_API_KEY` in your server environment. The async client uses `asyncio.to_thread` by default and can use `httpx` if installed.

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
    print(found.email, found.status, found.result.confidence if found.result else None, found.charged_usd)

    # Or split first/last name
    found2 = client.find("example.com", first_name="Rachel", last_name="Okafor")

    # Verify a single address (including catch-all identity resolution)
    verified = client.verify("rachel@example.com")
    print(verified.status, verified.result.reason if verified.result else None)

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
        print(res.status, res.result.reason if res.result else None, res.charged_usd)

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
- [Report a problem](https://github.com/NewBizBot/inboxfound-python/issues)

## License

MIT — Copyright (c) 2026 NewBizBot, Inc.
