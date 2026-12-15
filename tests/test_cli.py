"""CLI subcommand and exit-code tests for slack-mcp."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from slack_mcp.cli import main


def test_cli_compile_and_validate_roundtrip(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(
        [
            "compile",
            "--title",
            "Nightly Backup",
            "--severity",
            "success",
            "--body",
            "Completed **42** snapshots.",
            "--field",
            "Region=eu-west-1",
            "--button",
            "Logs=https://logs.example.com/123|primary",
        ]
    )
    assert rc == 0
    compiled_json = capsys.readouterr().out
    payload_file = tmp_path / "payload.json"
    payload_file.write_text(compiled_json, encoding="utf-8")

    rc_val = main(["validate", str(payload_file), "--json"])
    assert rc_val == 0
    val_report = json.loads(capsys.readouterr().out)
    assert val_report["valid"] is True

    # Invalid payload exits 1
    bad_file = tmp_path / "bad.json"
    bad_file.write_text('{"blocks": []}', encoding="utf-8")
    rc_bad = main(["validate", str(bad_file)])
    assert rc_bad == 1


def test_cli_scrub_exit_codes(capsys: pytest.CaptureFixture[str]) -> None:
    rc_clean = main(["scrub", "--text", "all clear", "--fail-on-findings"])
    assert rc_clean == 0
    capsys.readouterr()

    secret = "AKIA" + "IOSFODNN7EXAMPLE"
    rc_found = main(["scrub", "--text", f"key={secret}", "--json", "--fail-on-findings"])
    assert rc_found == 2
    report = json.loads(capsys.readouterr().out)
    assert report["redaction_count"] == 1
    assert secret not in report["redacted"]


def test_cli_send_dedup_rate_limit_and_outbox_subcommands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = str(tmp_path / "cli_outbox.db")

    # 1. Stage first notification (dry-run default)
    rc1 = main(
        [
            "--db",
            db_path,
            "send",
            "--channel",
            "#ops",
            "--title",
            "CPU Spike",
            "--body",
            "Host web-01 at 92%",
            "--rate-capacity",
            "1",
            "--rate-refill",
            "0.01",
            "--json",
        ]
    )
    assert rc1 == 0
    res1 = json.loads(capsys.readouterr().out)
    assert res1["status"] == "staged"
    msg_id = res1["message_id"]

    # 2. Duplicate within window
    rc2 = main(
        [
            "--db",
            db_path,
            "send",
            "--channel",
            "#ops",
            "--title",
            "CPU Spike",
            "--body",
            "Host web-01 at 92%",
            "--json",
        ]
    )
    assert rc2 == 0
    res2 = json.loads(capsys.readouterr().out)
    assert res2["status"] == "deduplicated"
    assert res2["duplicate_of"] == msg_id

    # 3. Distinct message hits rate limit -> exit code 2
    rc3 = main(
        [
            "--db",
            db_path,
            "send",
            "--channel",
            "#ops",
            "--title",
            "CPU Spike",
            "--body",
            "Host web-02 at 94%",
            "--rate-capacity",
            "1",
            "--rate-refill",
            "0.01",
            "--json",
        ]
    )
    assert rc3 == 2
    res3 = json.loads(capsys.readouterr().out)
    assert res3["status"] == "rate_limited"

    # 4. --live without webhook URL fails cleanly (exit 1)
    rc_live_err = main(
        [
            "--db",
            db_path,
            "send",
            "--title",
            "Live test",
            "--body",
            "No webhook",
            "--live",
            "--webhook-url",
            "",
        ]
    )
    assert rc_live_err == 1
    capsys.readouterr()

    # 5. Outbox inspect commands
    assert main(["--db", db_path, "outbox", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 3

    assert main(["--db", db_path, "outbox", "show", msg_id]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["id"] == msg_id

    assert main(["--db", db_path, "outbox", "stats", "--json"]) == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["total_messages"] == 3

    assert main(["--db", db_path, "outbox", "flush", "--json"]) == 0
    flushed = json.loads(capsys.readouterr().out)
    assert flushed[0]["action"] == "dry_run_preview"

    assert main(["--db", db_path, "outbox", "purge", "--status", "rate_limited"]) == 0
    assert "Purged 1" in capsys.readouterr().out
