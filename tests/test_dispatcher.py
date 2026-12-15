"""Tests for the notification dispatcher (dry-run-first, scrubbing, dedup, rate limits, live)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from slack_mcp.dispatcher import HttpResponse, NotificationDispatcher
from slack_mcp.outbox import OutboxStore


def test_dry_run_default_stages_and_scrubs_without_http_call(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def spy_transport(url: str, payload: dict[str, Any], timeout: float) -> HttpResponse:
        calls.append((url, payload))
        return HttpResponse(status_code=200, body="ok")

    secret_key = "AKIA" + "IOSFODNN7EXAMPLE"
    with OutboxStore(tmp_path / "outbox.db") as store:
        dispatcher = NotificationDispatcher(
            store,
            webhook_url="https://hooks.slack.com/services/T00000000/B00000000/XXXXXXXXXXXXXXXXXXXXXXXX",
            live_enabled=False,
            http_transport=spy_transport,
        )
        res = dispatcher.dispatch(
            channel="#deploys",
            title="Release failed",
            body=f"Key leaked: {secret_key}",
            severity="error",
        )

        assert res.ok
        assert res.status == "staged"
        assert res.mode == "dry_run"
        assert res.redaction_count == 1
        assert calls == []
        assert secret_key not in str(res.payload)
        assert "[REDACTED:AWS_ACCESS_KEY]" in str(res.payload)


def test_deduplication_and_rate_limiting_in_pipeline(tmp_path: Path) -> None:
    now = [1_700_000_000.0]

    with OutboxStore(tmp_path / "outbox.db", clock=lambda: now[0]) as store:
        dispatcher = NotificationDispatcher(
            store,
            dedup_window_seconds=120.0,
            rate_capacity=2.0,
            rate_refill_per_sec=0.1,
        )
        r1 = dispatcher.dispatch(channel="#ops", title="Disk full", body="Node 1 at 95%")
        r2 = dispatcher.dispatch(channel="#ops", title="Disk full", body="Node 1 at 95%")
        assert r1.status == "staged"
        assert r2.status == "deduplicated"
        assert r2.duplicate_of == r1.message_id

        # Distinct message consumes 2nd token, 3rd distinct hits rate limit
        r3 = dispatcher.dispatch(channel="#ops", title="Disk full", body="Node 2 at 96%")
        r4 = dispatcher.dispatch(channel="#ops", title="Disk full", body="Node 3 at 97%")
        assert r3.status == "staged"
        assert r4.status == "rate_limited"
        assert not r4.ok


def test_live_mode_requires_valid_https_webhook_and_handles_http_responses(tmp_path: Path) -> None:
    sent_payloads: list[dict[str, Any]] = []

    def ok_transport(url: str, payload: dict[str, Any], timeout: float) -> HttpResponse:
        sent_payloads.append(payload)
        return HttpResponse(status_code=200, body="ok")

    with OutboxStore(tmp_path / "outbox.db") as store:
        dispatcher = NotificationDispatcher(store, http_transport=ok_transport)

        # Missing webhook
        no_url = dispatcher.dispatch(title="Test", body="Hi", live=True)
        assert not no_url.ok
        assert no_url.status == "failed"

        # Non-HTTPS webhook rejected
        bad_scheme = dispatcher.dispatch(
            title="Test", body="Hi", live=True, webhook_url="http://example.com/hook"
        )
        assert not bad_scheme.ok
        assert "https://" in bad_scheme.errors[0]

        # Valid live delivery succeeds and scrubs bearer token before POST
        valid = dispatcher.dispatch(
            channel="#prod",
            title="Deploy complete",
            body="Authorization: Bearer secret_token_abc123456789",
            live=True,
            webhook_url="https://hooks.slack.com/services/T11111111/B22222222/ABCDEFGHIJKLMNOPQRSTUVWX",
        )
        assert valid.ok
        assert valid.status == "sent"
        assert valid.http_status == 200
        assert len(sent_payloads) == 1
        assert "secret_token_abc123456789" not in str(sent_payloads[0])

    # Verify HTTP 429 error recording
    def rate_429_transport(url: str, payload: dict[str, Any], timeout: float) -> HttpResponse:
        return HttpResponse(status_code=429, body="rate_limited", retry_after=30.0)

    with OutboxStore(tmp_path / "outbox2.db") as store:
        d429 = NotificationDispatcher(store, http_transport=rate_429_transport)
        res = d429.dispatch(
            title="Burst",
            body="Alert",
            live=True,
            webhook_url="https://hooks.slack.com/services/T11111111/B22222222/ABCDEFGHIJKLMNOPQRSTUVWX",
        )
        assert not res.ok
        assert res.status == "failed"
        assert res.http_status == 429
        assert any("Retry-After: 30.0s" in e for e in res.errors)


def test_flush_staged_preview_and_live_delivery(tmp_path: Path) -> None:
    delivered: list[dict[str, Any]] = []

    def ok_transport(url: str, payload: dict[str, Any], timeout: float) -> HttpResponse:
        delivered.append(payload)
        return HttpResponse(status_code=200, body="ok")

    webhook = "https://hooks.slack.com/services/T11111111/B22222222/ABCDEFGHIJKLMNOPQRSTUVWX"
    with OutboxStore(tmp_path / "outbox.db") as store:
        dispatcher = NotificationDispatcher(store, http_transport=ok_transport)
        staged = dispatcher.dispatch(channel="#ops", title="Queued Alert", body="Details")
        assert staged.status == "staged"

        preview = dispatcher.flush_staged(live=False)
        assert len(preview) == 1
        assert preview[0]["action"] == "dry_run_preview"
        assert delivered == []

        flushed = dispatcher.flush_staged(live=True, webhook_url=webhook)
        assert len(flushed) == 1
        assert flushed[0]["status"] == "sent"
        assert len(delivered) == 1
        updated = store.get_message(staged.message_id or "")
        assert updated is not None
        assert updated.status == "sent"
