"""Command-line interface for InboxFound (`inboxfound` / `python -m inboxfound`)."""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Sequence

from ._version import __version__
from .client import DEFAULT_BASE_URL, DEFAULT_TIMEOUT, InboxFound
from .exceptions import InboxFoundError, ValidationError
from .models import AccountInfo, BatchProgress, FindResult, JobResponse, VerifyBatchInput, VerifyResult
from .upstream import classify_upstream_status, detect_email_column, detect_status_column

VERIFY_UNIT_USD = 0.002

RESCUE_COLUMNS: tuple[str, ...] = (
    "inboxfound_status",
    "inboxfound_reason",
    "inboxfound_provider",
    "inboxfound_catch_all",
    "inboxfound_action",
    "inboxfound_charged_micros",
    "inboxfound_job_id",
    "inboxfound_error",
)


def _format_usd(amount: float) -> str:
    if amount == 0:
        return "$0.00"
    if abs(amount) < 0.01:
        return f"${amount:.4f}"
    return f"${amount:.2f}"


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, sort_keys=False))


def _print_account(info: AccountInfo) -> None:
    print(f"Account ID:     {info.id}")
    print(f"Available:      {_format_usd(info.available_usd)} {info.currency} ({info.available_micros:,} micros)")
    print(f"Purchased:      {_format_usd(info.purchased_usd)} {info.currency}")
    print(f"Reserved:       {_format_usd(info.reserved_usd)} {info.currency}")
    print(
        f"Rates:          find={_format_usd(info.rates.find_usd)} "
        f"verify={_format_usd(info.rates.verify_usd)}"
    )
    print(
        f"Estimates:      {info.estimates.finds:,} finds | {info.estimates.verifies:,} verifies"
    )
    print(f"Scopes:         {', '.join(info.scopes) if info.scopes else '(none)'}")
    print(f"Auto top-up:    {'enabled' if info.auto_top_up_enabled else 'disabled'}")
    print(f"Checked at:     {info.checked_at}")


def _print_job(job: JobResponse[Any]) -> None:
    print(f"Job ID:         {job.id or '(skipped locally)'}")
    print(f"Operation:      {job.operation}")
    print(f"State:          {job.execution_state}")
    print(f"Billing:        {job.billing} ({_format_usd(job.charged_usd)})")
    if job.skipped_upstream:
        print(f"Upstream skip:  yes (upstream_status={job.upstream_status}, billed=$0.00)")
    if isinstance(job.result, VerifyResult):
        res = job.result
        print(f"Email:          {res.email or '-'}")
        print(f"Status:         {res.status}")
        print(f"Reason:         {res.reason}")
        print(f"Provider:       {res.provider or '-'}")
        print(f"Catch-all:      {res.catch_all}")
        print(
            f"Flags:          role={res.role} free={res.free} "
            f"disposable={res.disposable} retryable={res.retryable}"
        )
    elif isinstance(job.result, FindResult):
        res = job.result
        print(f"Email:          {res.email or '-'}")
        print(f"Status:         {res.status}")
        print(f"Reason:         {res.reason}")
        print(f"Confidence:     {res.confidence or '-'}")
        print(f"Mailbox:        {res.mailbox}")
        print(f"Provider:       {res.provider or '-'}")


def _default_output_path(input_path: Path) -> Path:
    if input_path.suffix:
        return input_path.with_name(f"{input_path.stem}.rescued{input_path.suffix}")
    return input_path.with_name(f"{input_path.name}.rescued.csv")


def _add_shared_client_args(parser: argparse.ArgumentParser, *, suppress_defaults: bool) -> None:
    if suppress_defaults:
        parser.add_argument("--api-key", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        parser.add_argument("--base-url", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        parser.add_argument("--timeout", type=float, default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    else:
        parser.add_argument(
            "--api-key",
            default=None,
            help="InboxFound API key (defaults to INBOXFOUND_API_KEY).",
        )
        parser.add_argument(
            "--base-url",
            default=os.environ.get("INBOXFOUND_BASE_URL", DEFAULT_BASE_URL),
            help=f"API base URL (default: {DEFAULT_BASE_URL}).",
        )
        parser.add_argument(
            "--timeout",
            type=float,
            default=DEFAULT_TIMEOUT,
            help=f"HTTP request timeout in seconds (default: {DEFAULT_TIMEOUT}).",
        )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="inboxfound",
        description=(
            "InboxFound CLI — find B2B emails, verify addresses, and rescue catch-all CSVs "
            "(support: https://inboxfound.com/integrations/sdk)."
        ),
    )
    parser.add_argument("--version", action="version", version=f"inboxfound {__version__}")
    _add_shared_client_args(parser, suppress_defaults=False)

    subparsers = parser.add_subparsers(dest="command", required=True)

    # account
    p_account = subparsers.add_parser("account", help="Inspect wallet balance, live rates, and scopes.")
    _add_shared_client_args(p_account, suppress_defaults=True)
    p_account.add_argument("--json", action="store_true", help="Output raw JSON.")

    # find
    p_find = subparsers.add_parser("find", help="Find a person's work email address.")
    _add_shared_client_args(p_find, suppress_defaults=True)
    p_find.add_argument("--domain", required=True, help="Company domain or website URL.")
    p_find.add_argument("--name", default=None, help='Full name (e.g. "Rachel Okafor").')
    p_find.add_argument("--first", "--first-name", dest="first_name", default=None, help="Given name.")
    p_find.add_argument("--last", "--last-name", dest="last_name", default=None, help="Family name.")
    p_find.add_argument("--idempotency-key", default=None, help="Optional 16-100 char Idempotency-Key.")
    p_find.add_argument("--no-wait", action="store_true", help="Do not pass ?wait=true on initial submit.")
    p_find.add_argument("--no-poll", action="store_true", help="Return immediately without polling to completion.")
    p_find.add_argument("--max-poll-seconds", type=float, default=300.0, help="Max polling time in seconds (default 300).")
    p_find.add_argument("--json", action="store_true", help="Output raw JSON.")

    # verify
    p_verify = subparsers.add_parser("verify", help="Verify an email address (including catch-all identity checks).")
    _add_shared_client_args(p_verify, suppress_defaults=True)
    p_verify.add_argument("email", help="Email address to verify.")
    p_verify.add_argument(
        "--upstream-status",
        default=None,
        help="Optional upstream verifier status (e.g. valid, invalid, catch_all, risky, unknown).",
    )
    p_verify.add_argument(
        "--only-catch-all",
        action="store_true",
        help="Skip at $0.00 locally if --upstream-status is already decided valid/invalid.",
    )
    p_verify.add_argument("--idempotency-key", default=None, help="Optional 16-100 char Idempotency-Key.")
    p_verify.add_argument("--no-wait", action="store_true", help="Do not pass ?wait=true on initial submit.")
    p_verify.add_argument("--no-poll", action="store_true", help="Return immediately without polling to completion.")
    p_verify.add_argument("--max-poll-seconds", type=float, default=300.0, help="Max polling time in seconds (default 300).")
    p_verify.add_argument("--json", action="store_true", help="Output raw JSON.")

    # job
    p_job = subparsers.add_parser("job", help="Inspect a job by ID.")
    _add_shared_client_args(p_job, suppress_defaults=True)
    p_job.add_argument("job_id", help="Lookup job UUID.")
    p_job.add_argument("--wait", action="store_true", help="Long-poll up to 25 seconds server-side.")
    p_job.add_argument("--retry-pending", action="store_true", help="Return HTTP 408 job payload if still pending.")
    p_job.add_argument("--json", action="store_true", help="Output raw JSON.")

    # rescue
    p_rescue = subparsers.add_parser(
        "rescue",
        help=(
            "Second-pass rescue for BounceVerify/ZeroBounce/MillionVerifier/NeverBounce CSVs: "
            "skips decided valid/invalid rows at $0.00 and verifies only catch-all/risky/unknown rows."
        ),
    )
    _add_shared_client_args(p_rescue, suppress_defaults=True)
    p_rescue.add_argument("input_csv", help="Path to upstream verifier CSV file.")
    p_rescue.add_argument("-o", "--output", default=None, help="Path for enriched output CSV.")
    p_rescue.add_argument("--email-col", default=None, help="Override email column name.")
    p_rescue.add_argument("--status-col", default=None, help="Override upstream status column name.")
    p_rescue.add_argument(
        "--dry-run",
        action="store_true",
        help="Analyze CSV and report exact counts and estimated max cost without calling the API.",
    )
    p_rescue.add_argument(
        "--max-poll-seconds",
        type=float,
        default=600.0,
        help="Max polling time in seconds (default: 600).",
    )
    p_rescue.add_argument("--json", action="store_true", help="Output structured JSON summary.")

    return parser


def _run_rescue(
    args: argparse.Namespace,
    client_factory: Callable[[], InboxFound],
) -> int:
    input_path = Path(args.input_csv)
    if not input_path.is_file():
        print(f"Error: input CSV not found: {input_path}", file=sys.stderr)
        return 2

    with input_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            print(f"Error: CSV file has no header row: {input_path}", file=sys.stderr)
            return 2
        fieldnames = list(reader.fieldnames)
        rows = list(reader)

    email_col = args.email_col or detect_email_column(fieldnames)
    if not email_col or email_col not in fieldnames:
        print(
            f"Error: could not find email column {args.email_col!r} in headers: {fieldnames}. "
            "Pass --email-col explicitly.",
            file=sys.stderr,
        )
        return 2

    if args.status_col:
        if args.status_col not in fieldnames:
            print(
                f"Error: status column {args.status_col!r} not found in headers: {fieldnames}.",
                file=sys.stderr,
            )
            return 2
        status_col: str | None = args.status_col
    else:
        status_col = detect_status_column(fieldnames)

    skipped_empty = 0
    skipped_valid = 0
    skipped_invalid = 0
    to_verify = 0
    breakdown: Counter[str] = Counter()

    non_empty_indices: list[int] = []
    batch_inputs: list[VerifyBatchInput] = []

    for idx, row in enumerate(rows):
        email = (row.get(email_col) or "").strip()
        raw_status = (row.get(status_col) or "").strip() if status_col else ""
        breakdown[raw_status or "(blank)"] += 1
        if not email:
            skipped_empty += 1
            continue
        decision = classify_upstream_status(raw_status if status_col else None)
        if decision == "valid":
            skipped_valid += 1
        elif decision == "invalid":
            skipped_invalid += 1
        else:
            to_verify += 1
        non_empty_indices.append(idx)
        batch_inputs.append(
            VerifyBatchInput(
                email=email,
                upstream_status=raw_status if status_col else None,
            )
        )

    estimated_max_cost_usd = round(to_verify * VERIFY_UNIT_USD, 6)
    savings_usd = round((skipped_valid + skipped_invalid) * VERIFY_UNIT_USD, 6)

    if args.dry_run:
        summary: dict[str, Any] = {
            "dry_run": True,
            "input_csv": str(input_path),
            "email_column": email_col,
            "status_column": status_col,
            "total_rows": len(rows),
            "to_verify": to_verify,
            "skipped_valid": skipped_valid,
            "skipped_invalid": skipped_invalid,
            "skipped_empty": skipped_empty,
            "estimated_max_cost_usd": estimated_max_cost_usd,
            "savings_vs_full_list_usd": savings_usd,
            "upstream_status_breakdown": dict(breakdown),
        }
        if args.json:
            _print_json(summary)
        else:
            print(f"Dry run:        {input_path}")
            print(f"Email column:   {email_col}")
            print(f"Status column:  {status_col or '(none detected — verifying all rows)'}")
            print(f"Total rows:     {len(rows):,}")
            print(f"To verify:      {to_verify:,} (catch-all / risky / unknown)")
            print(f"Skip valid:     {skipped_valid:,} ($0.00)")
            print(f"Skip invalid:   {skipped_invalid:,} ($0.00)")
            if skipped_empty:
                print(f"Skip blank:     {skipped_empty:,} ($0.00)")
            print(
                f"Est. max cost:  {_format_usd(estimated_max_cost_usd)} "
                f"(unresolved rows are billed $0.00; saved {_format_usd(savings_usd)} vs full list)"
            )
        return 0

    output_path = Path(args.output) if args.output else _default_output_path(input_path)

    def _on_progress(progress: BatchProgress) -> None:
        if not args.json:
            print(
                f"Progress: {progress.completed}/{progress.total} settled "
                f"({progress.pending} pending, {progress.skipped_upstream} skipped @ $0, "
                f"{progress.elapsed_seconds:.1f}s)",
                file=sys.stderr,
            )

    with client_factory() as client:
        batch_resp = client.verify_batch(
            batch_inputs,
            poll=True,
            only_catch_all_or_risky=True,
            on_progress=_on_progress,
            max_poll_seconds=args.max_poll_seconds,
        )

    result_by_row_idx = {
        row_idx: item for row_idx, item in zip(non_empty_indices, batch_resp.results)
    }

    rescued_valid = 0
    confirmed_invalid = 0
    still_unresolved = 0
    error_rows = 0

    out_fieldnames = list(fieldnames)
    for col in RESCUE_COLUMNS:
        if col not in out_fieldnames:
            out_fieldnames.append(col)

    enriched_rows: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        out_row = dict(row)
        item = result_by_row_idx.get(idx)
        if item is None:
            out_row.update(
                {
                    "inboxfound_status": "",
                    "inboxfound_reason": "",
                    "inboxfound_provider": "",
                    "inboxfound_catch_all": "",
                    "inboxfound_action": "skipped_empty",
                    "inboxfound_charged_micros": "0",
                    "inboxfound_job_id": "",
                    "inboxfound_error": "",
                }
            )
            enriched_rows.append(out_row)
            continue

        if item.error is not None:
            error_rows += 1
            out_row.update(
                {
                    "inboxfound_status": "",
                    "inboxfound_reason": "",
                    "inboxfound_provider": "",
                    "inboxfound_catch_all": "",
                    "inboxfound_action": "error",
                    "inboxfound_charged_micros": "0",
                    "inboxfound_job_id": item.job.id if item.job and item.job.id else "",
                    "inboxfound_error": item.error,
                }
            )
            enriched_rows.append(out_row)
            continue

        job = item.job
        res = job.result if job is not None else None
        status = res.status if isinstance(res, VerifyResult) else ""
        reason = res.reason if isinstance(res, VerifyResult) else ""
        provider = (res.provider or "") if isinstance(res, VerifyResult) else ""
        catch_all_str = (
            ""
            if not isinstance(res, VerifyResult) or res.catch_all is None
            else ("true" if res.catch_all else "false")
        )

        if item.skipped_upstream:
            action = (
                "skipped_upstream_valid" if status == "valid" else "skipped_upstream_invalid"
            )
        elif status == "valid":
            rescued_valid += 1
            action = "rescued_valid"
        elif status == "invalid":
            confirmed_invalid += 1
            action = "confirmed_invalid"
        else:
            still_unresolved += 1
            action = "still_unresolved"

        out_row.update(
            {
                "inboxfound_status": status,
                "inboxfound_reason": reason,
                "inboxfound_provider": provider,
                "inboxfound_catch_all": catch_all_str,
                "inboxfound_action": action,
                "inboxfound_charged_micros": str(item.charged_micros),
                "inboxfound_job_id": job.id if job and job.id else "",
                "inboxfound_error": "",
            }
        )
        enriched_rows.append(out_row)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=out_fieldnames)
        writer.writeheader()
        writer.writerows(enriched_rows)

    summary = {
        "dry_run": False,
        "input_csv": str(input_path),
        "output_csv": str(output_path),
        "email_column": email_col,
        "status_column": status_col,
        "total_rows": len(rows),
        "verified_via_api": to_verify,
        "rescued_valid": rescued_valid,
        "confirmed_invalid": confirmed_invalid,
        "still_unresolved": still_unresolved,
        "skipped_valid": skipped_valid,
        "skipped_invalid": skipped_invalid,
        "skipped_empty": skipped_empty,
        "errors": error_rows,
        "total_charged_micros": batch_resp.total_charged_micros,
        "total_charged_usd": batch_resp.total_charged_usd,
    }
    if args.json:
        _print_json(summary)
    else:
        print(f"Rescued CSV:    {output_path}")
        print(f"Total rows:     {len(rows):,}")
        print(f"Rescued valid:  {rescued_valid:,}")
        print(f"Confirmed bad:  {confirmed_invalid:,}")
        print(f"Unresolved:     {still_unresolved:,} ($0.00 billed)")
        print(
            f"Skipped ($0):   {skipped_valid + skipped_invalid:,} "
            f"({skipped_valid:,} valid, {skipped_invalid:,} invalid)"
        )
        if error_rows:
            print(f"Row errors:     {error_rows:,}")
        print(
            f"Total charged:  {_format_usd(batch_resp.total_charged_usd)} "
            f"({batch_resp.total_charged_micros:,} micros)"
        )
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    client: InboxFound | None = None,
) -> int:
    """Entry point for the `inboxfound` CLI."""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    def _get_client() -> InboxFound:
        if client is not None:
            return client
        return InboxFound(
            api_key=args.api_key,
            base_url=args.base_url,
            timeout=args.timeout,
        )

    try:
        if args.command == "rescue":
            return _run_rescue(args, _get_client)

        if args.command == "account":
            with _get_client() as c:
                info = c.account()
            if args.json:
                _print_json(info.to_dict())
            else:
                _print_account(info)
            return 0

        if args.command == "find":
            with _get_client() as c:
                job = c.find(
                    args.domain,
                    name=args.name,
                    first_name=args.first_name,
                    last_name=args.last_name,
                    wait=not args.no_wait,
                    idempotency_key=args.idempotency_key,
                    poll=not args.no_poll,
                    max_poll_seconds=args.max_poll_seconds,
                )
            if args.json:
                _print_json(job.to_dict())
            else:
                _print_job(job)
            return 0

        if args.command == "verify":
            # Allow local $0 upstream short-circuit without requiring an API key
            # if user passes --only-catch-all with an already-decided upstream status.
            if client is None and args.only_catch_all and args.upstream_status:
                decision = classify_upstream_status(args.upstream_status)
                if decision in ("valid", "invalid"):
                    skipped = JobResponse.skipped_upstream_verify(
                        email=args.email.strip(),
                        decided_status=decision,
                        upstream_status=args.upstream_status,
                        idempotency_key=args.idempotency_key,
                    )
                    if args.json:
                        _print_json(skipped.to_dict())
                    else:
                        _print_job(skipped)
                    return 0

            with _get_client() as c:
                job = c.verify(
                    args.email,
                    wait=not args.no_wait,
                    idempotency_key=args.idempotency_key,
                    upstream_status=args.upstream_status,
                    only_catch_all_or_risky=args.only_catch_all,
                    poll=not args.no_poll,
                    max_poll_seconds=args.max_poll_seconds,
                )
            if args.json:
                _print_json(job.to_dict())
            else:
                _print_job(job)
            return 0

        if args.command == "job":
            with _get_client() as c:
                job = c.get_job(
                    args.job_id,
                    wait=args.wait,
                    retry_pending=args.retry_pending,
                )
            if args.json:
                _print_json(job.to_dict())
            else:
                _print_job(job)
            return 0

        parser.print_help()
        return 2
    except ValidationError as exc:
        print(f"Validation error: {exc}", file=sys.stderr)
        return 2
    except InboxFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
