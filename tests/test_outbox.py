"""Tests for SQLite outbox, SHA-256 deduplication, and token-bucket rate limiting."""

from __future__ import annotations

from pathlib import Path

from slack_mcp.outbox import OutboxStore, compute_content_hash


class FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_content_hash_is_canonical_and_channel_scoped() -> None:
    p1 = {"text": "hi", "blocks": [{"type": "divider"}]}
    p2 = {"blocks": [{"type": "divider"}], "text": "hi"}
    assert compute_content_hash("#ops", p1) == compute_content_hash("#ops", p2)
    assert compute_content_hash("#ops", p1) != compute_content_hash("#sec", p1)


def test_token_bucket_rate_limit_and_refill(tmp_path: Path) -> None:
    clock = FakeClock()
    db_file = tmp_path / "outbox.db"

    with OutboxStore(db_file, clock=clock) as store:
        d1 = store.consume_rate_limit("#alerts", capacity=2.0, refill_rate=0.5)
        d2 = store.consume_rate_limit("#alerts", capacity=2.0, refill_rate=0.5)
        d3 = store.consume_rate_limit("#alerts", capacity=2.0, refill_rate=0.5)

        assert d1.allowed and d1.remaining_tokens == 1.0
        assert d2.allowed and d2.remaining_tokens == 0.0
        assert not d3.allowed
        assert d3.retry_after_seconds == 2.0

        # Advance 1.0s -> 0.5 tokens refilled (still < 1.0)
        clock.advance(1.0)
        d4 = store.consume_rate_limit("#alerts", capacity=2.0, refill_rate=0.5)
        assert not d4.allowed
        assert d4.retry_after_seconds == 1.0

        # Advance another 1.0s -> 1.0 token available
        clock.advance(1.0)
        d5 = store.consume_rate_limit("#alerts", capacity=2.0, refill_rate=0.5)
        assert d5.allowed
        assert d5.remaining_tokens == 0.0


def test_dedup_window_and_purge(tmp_path: Path) -> None:
    clock = FakeClock()
    db_file = tmp_path / "outbox.db"
    payload = {
        "text": "db cpu high",
        "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": "db cpu high"}}],
    }
    digest = compute_content_hash("#infra", payload)

    with OutboxStore(db_file, clock=clock) as store:
        rec = store.record_message(
            content_hash=digest,
            channel="#infra",
            severity="warning",
            status="staged",
            mode="dry_run",
            payload=payload,
            redaction_count=1,
        )
        found = store.find_recent_duplicate(digest, window_seconds=60.0)
        assert found is not None
        assert found.id == rec.id

        clock.advance(61.0)
        assert store.find_recent_duplicate(digest, window_seconds=60.0) is None

        stats = store.stats()
        assert stats["total_messages"] == 1
        assert stats["total_redactions"] == 1

        deleted = store.purge(older_than_seconds=30.0)
        assert deleted == 1
        assert store.list_messages() == []
