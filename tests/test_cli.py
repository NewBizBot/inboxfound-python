"""Tests for the InboxFound CLI (account, find, verify, job, and rescue)."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from inboxfound import InboxFound, TransportRequest, TransportResponse
from inboxfound.cli import _build_parser, main

from conftest import (
    TEST_BASE_URL,
    TEST_TOKEN,
    json_response,
    sample_account_payload,
    sample_find_job,
    sample_verify_job,
)


@pytest.mark.parametrize("command", [["find", "--name", "Sample", "--domain", "example.invalid"], ["verify", "sample@example.invalid"]])
def test_single_lookup_poll_window(command: list[str]) -> None:
    parser = _build_parser()
    assert parser.parse_args(command).max_poll_seconds == 300
    assert parser.parse_args([*command, "--max-poll-seconds", "17"]).max_poll_seconds == 17


def test_cli_account_find_verify_job(capsys: pytest.CaptureFixture[str]) -> None:
    def transport(req: TransportRequest) -> TransportResponse:
        if req.url.endswith("/api/v1/account"):
            return json_response(sample_account_payload())
        if "/api/v1/find" in req.url:
            return json_response(sample_find_job())
        if "/api/v1/verify" in req.url:
            return json_response(sample_verify_job(email="rachel@example.com"))
        if "/api/v1/jobs/job-123" in req.url:
            return json_response(sample_verify_job(job_id="job-123"))
        raise AssertionError(f"Unexpected URL: {req.url}")

    client = InboxFound(api_key=TEST_TOKEN, base_url=TEST_BASE_URL, transport=transport)

    # account --json
    assert main(["account", "--json"], client=client) == 0
    acct_out = json.loads(capsys.readouterr().out)
    assert acct_out["id"] == "acct-test-001"

    # find --name --domain --json
    assert main(["find", "--name", "Rachel Okafor", "--domain", "example.com", "--json"], client=client) == 0
    find_out = json.loads(capsys.readouterr().out)
    assert find_out["result"]["email"] == "r.okafor@example.com"

    # find --first --last
    assert main(["find", "--first", "Rachel", "--last", "Okafor", "--domain", "example.com"], client=client) == 0
    assert "r.okafor@example.com" in capsys.readouterr().out

    # verify live
    assert main(["verify", "rachel@example.com", "--json"], client=client) == 0
    ver_out = json.loads(capsys.readouterr().out)
    assert ver_out["result"]["status"] == "valid"

    # job
    assert main(["job", "job-123", "--wait", "--json"], client=client) == 0
    job_out = json.loads(capsys.readouterr().out)
    assert job_out["id"] == "job-123"


def test_cli_verify_only_catch_all_skips_without_api_key(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("INBOXFOUND_API_KEY", raising=False)
    rc = main(
        [
            "verify",
            "rachel@example.com",
            "--upstream-status",
            "deliverable",
            "--only-catch-all",
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["skipped_upstream"] is True
    assert payload["charged_micros"] == 0
    assert payload["result"]["status"] == "valid"


def test_cli_rescue_dry_run_zerobounce_headers_no_api_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("INBOXFOUND_API_KEY", raising=False)
    csv_path = tmp_path / "zerobounce_export.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["Email Address", "ZB Status", "ZB Sub Status", "Company"])
        writer.writeheader()
        writer.writerow({"Email Address": "rachel@example.com", "ZB Status": "valid", "ZB Sub Status": "", "Company": "Example"})
        writer.writerow({"Email Address": "bounce@example.com", "ZB Status": "invalid", "ZB Sub Status": "mailbox_not_found", "Company": "Example"})
        writer.writerow({"Email Address": "jordan@example.com", "ZB Status": "catch-all", "ZB Sub Status": "", "Company": "Example"})
        writer.writerow({"Email Address": "sam@example.org", "ZB Status": "unknown", "ZB Sub Status": "greylisted", "Company": "Example Org"})
        writer.writerow({"Email Address": "", "ZB Status": "", "ZB Sub Status": "", "Company": "Blank"})

    rc = main(["rescue", str(csv_path), "--dry-run", "--json"])
    assert rc == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["dry_run"] is True
    assert summary["email_column"] == "Email Address"
    assert summary["status_column"] == "ZB Status"
    assert summary["total_rows"] == 5
    assert summary["to_verify"] == 2
    assert summary["skipped_valid"] == 1
    assert summary["skipped_invalid"] == 1
    assert summary["skipped_empty"] == 1
    assert summary["estimated_max_cost_usd"] == pytest.approx(0.004)
    assert summary["savings_vs_full_list_usd"] == pytest.approx(0.004)


def test_cli_rescue_full_mocked_run_writes_enriched_csv(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    input_csv = tmp_path / "bounceverify.csv"
    output_csv = tmp_path / "rescued.csv"

    with input_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["name", "email", "status"])
        writer.writeheader()
        writer.writerow({"name": "Rachel Okafor", "email": "rachel@example.com", "status": "deliverable"})
        writer.writerow({"name": "Bad Bounce", "email": "bounce@example.com", "status": "undeliverable"})
        writer.writerow({"name": "Jordan Lee", "email": "jordan@example.com", "status": "catch_all"})
        writer.writerow({"name": "Sam Patel", "email": "sam@example.org", "status": "risky"})
        writer.writerow({"name": "Alex Kim", "email": "alex@example.net", "status": "unknown"})
        writer.writerow({"name": "Missing Email", "email": "", "status": "catch_all"})

    submitted_emails: list[str] = []

    def transport(req: TransportRequest) -> TransportResponse:
        if req.url.endswith("/api/v1/verify/batch"):
            items = json.loads(req.body.decode("utf-8"))["jobs"]
            submitted_emails.extend(i["email"] for i in items)
            results = []
            for idx, item in enumerate(items):
                results.append(
                    {
                        "key": item["key"],
                        "email": item["email"],
                        "job": sample_verify_job(
                            job_id=f"rescue-job-{idx}",
                            email=item["email"],
                            execution_state="queued",
                            include_result=False,
                        ),
                        "error": None,
                    }
                )
            return json_response({"results": results}, status_code=202)

        if req.url.endswith("/api/v1/jobs/batch"):
            ids = json.loads(req.body.decode("utf-8"))["ids"]
            mapping = {
                "rescue-job-0": sample_verify_job(
                    job_id="rescue-job-0",
                    email="jordan@example.com",
                    status="valid",
                    reason="profile_linked",
                    provider="google",
                    catch_all=True,
                ),
                "rescue-job-1": sample_verify_job(
                    job_id="rescue-job-1",
                    email="sam@example.org",
                    status="invalid",
                    reason="recipient_rejected",
                    provider="microsoft",
                    catch_all=False,
                ),
                "rescue-job-2": sample_verify_job(
                    job_id="rescue-job-2",
                    email="alex@example.net",
                    status="catch_all",
                    reason="catch_all_domain",
                    provider=None,
                    catch_all=True,
                ),
            }
            return json_response({"jobs": [mapping[jid] for jid in ids]})

        raise AssertionError(f"Unexpected URL: {req.url}")

    client = InboxFound(
        api_key=TEST_TOKEN,
        base_url=TEST_BASE_URL,
        transport=transport,
        batch_poll_interval=0.0,
        _sleep=lambda _: None,
    )
    rc = main(["rescue", str(input_csv), "-o", str(output_csv), "--json"], client=client)
    assert rc == 0

    # Only the 3 catch_all/risky/unknown rows hit the API
    assert submitted_emails == [
        "jordan@example.com",
        "sam@example.org",
        "alex@example.net",
    ]

    summary = json.loads(capsys.readouterr().out)
    assert summary["verified_via_api"] == 3
    assert summary["rescued_valid"] == 1
    assert summary["confirmed_invalid"] == 1
    assert summary["still_unresolved"] == 1
    assert summary["skipped_valid"] == 1
    assert summary["skipped_invalid"] == 1
    assert summary["skipped_empty"] == 1
    assert summary["total_charged_micros"] == 4000
    assert summary["total_charged_usd"] == pytest.approx(0.004)

    with output_csv.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 6

    assert rows[0]["inboxfound_action"] == "skipped_upstream_valid"
    assert rows[0]["inboxfound_charged_micros"] == "0"
    assert rows[0]["inboxfound_status"] == "valid"

    assert rows[1]["inboxfound_action"] == "skipped_upstream_invalid"
    assert rows[1]["inboxfound_charged_micros"] == "0"
    assert rows[1]["inboxfound_status"] == "invalid"

    assert rows[2]["inboxfound_action"] == "rescued_valid"
    assert rows[2]["inboxfound_reason"] == "profile_linked"
    assert rows[2]["inboxfound_provider"] == "google"
    assert rows[2]["inboxfound_catch_all"] == "true"
    assert rows[2]["inboxfound_charged_micros"] == "2000"

    assert rows[3]["inboxfound_action"] == "confirmed_invalid"
    assert rows[3]["inboxfound_charged_micros"] == "2000"

    assert rows[4]["inboxfound_action"] == "still_unresolved"
    assert rows[4]["inboxfound_status"] == "catch_all"
    assert rows[4]["inboxfound_charged_micros"] == "0"

    assert rows[5]["inboxfound_action"] == "skipped_empty"
    assert rows[5]["inboxfound_charged_micros"] == "0"
