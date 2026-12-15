"""SQLite-backed outbox with token-bucket rate limiting and SHA-256 deduplication."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = Path.home() / ".slack-notifier-mcp" / "outbox.db"
DEFAULT_DEDUP_WINDOW_SECONDS = 300.0
DEFAULT_RATE_CAPACITY = 5.0
DEFAULT_RATE_REFILL_PER_SEC = 1.0

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS outbox_messages (
    id TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    channel TEXT NOT NULL,
    severity TEXT NOT NULL,
    status TEXT NOT NULL,
    mode TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    redaction_count INTEGER NOT NULL DEFAULT 0,
    duplicate_of TEXT,
    http_status INTEGER,
    error_message TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_outbox_hash_created
    ON outbox_messages (content_hash, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_outbox_status_created
    ON outbox_messages (status, created_at DESC);

CREATE TABLE IF NOT EXISTS rate_limit_buckets (
    bucket_key TEXT PRIMARY KEY,
    tokens REAL NOT NULL,
    capacity REAL NOT NULL,
    refill_rate REAL NOT NULL,
    last_refill REAL NOT NULL
);
"""


@dataclass(frozen=True)
class RateLimitDecision:
    """Result of checking and optionally consuming a rate-limit token."""

    allowed: bool
    bucket_key: str
    remaining_tokens: float
    capacity: float
    refill_rate: float
    retry_after_seconds: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "bucket_key": self.bucket_key,
            "remaining_tokens": round(self.remaining_tokens, 4),
            "capacity": self.capacity,
            "refill_rate": self.refill_rate,
            "retry_after_seconds": round(self.retry_after_seconds, 4),
        }


@dataclass(frozen=True)
class OutboxRecord:
    """Single notification record stored in the SQLite outbox."""

    id: str
    content_hash: str
    channel: str
    severity: str
    status: str
    mode: str
    payload: dict[str, Any]
    redaction_count: int
    duplicate_of: str | None
    http_status: int | None
    error_message: str | None
    created_at: float
    updated_at: float

    def to_dict(self, *, include_payload: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "content_hash": self.content_hash,
            "channel": self.channel,
            "severity": self.severity,
            "status": self.status,
            "mode": self.mode,
            "redaction_count": self.redaction_count,
            "duplicate_of": self.duplicate_of,
            "http_status": self.http_status,
            "error_message": self.error_message,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if include_payload:
            data["payload"] = self.payload
        return data


def compute_content_hash(channel: str, payload: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 digest over target channel and canonical payload JSON."""
    canonical = json.dumps(
        {"channel": channel.strip(), "payload": payload},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class OutboxStore:
    """Persistent SQLite outbox managing staging, deduplication, and token-bucket rate limits."""

    def __init__(
        self,
        db_path: str | Path = DEFAULT_DB_PATH,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._db_path_str = str(db_path)
        self._is_memory = self._db_path_str == ":memory:"
        self._clock: Callable[[], float] = clock or time.time

        if not self._is_memory:
            path = Path(self._db_path_str).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
            self._db_path_str = str(path)

        self._conn = sqlite3.connect(
            self._db_path_str,
            timeout=15.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        if not self._is_memory:
            self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.executescript(_SCHEMA_SQL)

    @property
    def db_path(self) -> str:
        return self._db_path_str

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> OutboxStore:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def find_recent_duplicate(
        self,
        content_hash: str,
        *,
        window_seconds: float = DEFAULT_DEDUP_WINDOW_SECONDS,
    ) -> OutboxRecord | None:
        """Return the most recent staged or sent message matching `content_hash` within window."""
        if window_seconds <= 0:
            return None
        cutoff = self._clock() - window_seconds
        row = self._conn.execute(
            """
            SELECT * FROM outbox_messages
            WHERE content_hash = ?
              AND status IN ('staged', 'sent')
              AND created_at >= ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (content_hash, cutoff),
        ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def consume_rate_limit(
        self,
        bucket_key: str,
        *,
        capacity: float = DEFAULT_RATE_CAPACITY,
        refill_rate: float = DEFAULT_RATE_REFILL_PER_SEC,
        cost: float = 1.0,
    ) -> RateLimitDecision:
        """Atomically refill and consume from a persistent token bucket."""
        if capacity <= 0:
            raise ValueError("capacity must be > 0")
        if refill_rate < 0:
            raise ValueError("refill_rate must be >= 0")
        if cost <= 0:
            raise ValueError("cost must be > 0")

        now = self._clock()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                """
                SELECT tokens, capacity, refill_rate, last_refill
                FROM rate_limit_buckets
                WHERE bucket_key = ?
                """,
                (bucket_key,),
            ).fetchone()

            if row is None:
                tokens = capacity
                last_refill = now
            else:
                prev_tokens = float(row["tokens"])
                last_refill = float(row["last_refill"])
                elapsed = max(0.0, now - last_refill)
                tokens = min(capacity, prev_tokens + elapsed * refill_rate)

            if tokens >= cost:
                new_tokens = tokens - cost
                self._conn.execute(
                    """
                    INSERT INTO rate_limit_buckets
                        (bucket_key, tokens, capacity, refill_rate, last_refill)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(bucket_key) DO UPDATE SET
                        tokens = excluded.tokens,
                        capacity = excluded.capacity,
                        refill_rate = excluded.refill_rate,
                        last_refill = excluded.last_refill
                    """,
                    (bucket_key, new_tokens, capacity, refill_rate, now),
                )
                self._conn.execute("COMMIT")
                return RateLimitDecision(
                    allowed=True,
                    bucket_key=bucket_key,
                    remaining_tokens=new_tokens,
                    capacity=capacity,
                    refill_rate=refill_rate,
                    retry_after_seconds=0.0,
                )

            # Denied: persist refilled balance without consuming tokens
            self._conn.execute(
                """
                INSERT INTO rate_limit_buckets
                    (bucket_key, tokens, capacity, refill_rate, last_refill)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(bucket_key) DO UPDATE SET
                    tokens = excluded.tokens,
                    capacity = excluded.capacity,
                    refill_rate = excluded.refill_rate,
                    last_refill = excluded.last_refill
                """,
                (bucket_key, tokens, capacity, refill_rate, now),
            )
            self._conn.execute("COMMIT")
            deficit = cost - tokens
            retry_after = (deficit / refill_rate) if refill_rate > 0 else float("inf")
            return RateLimitDecision(
                allowed=False,
                bucket_key=bucket_key,
                remaining_tokens=tokens,
                capacity=capacity,
                refill_rate=refill_rate,
                retry_after_seconds=retry_after,
            )
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def record_message(
        self,
        *,
        content_hash: str,
        channel: str,
        severity: str,
        status: str,
        mode: str,
        payload: dict[str, Any],
        redaction_count: int = 0,
        duplicate_of: str | None = None,
        http_status: int | None = None,
        error_message: str | None = None,
    ) -> OutboxRecord:
        """Insert a new message record into the outbox."""
        now = self._clock()
        msg_id = f"msg_{uuid.uuid4().hex[:12]}"
        payload_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        self._conn.execute(
            """
            INSERT INTO outbox_messages (
                id, content_hash, channel, severity, status, mode, payload_json,
                redaction_count, duplicate_of, http_status, error_message, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                msg_id,
                content_hash,
                channel,
                severity,
                status,
                mode,
                payload_json,
                redaction_count,
                duplicate_of,
                http_status,
                error_message,
                now,
                now,
            ),
        )
        return OutboxRecord(
            id=msg_id,
            content_hash=content_hash,
            channel=channel,
            severity=severity,
            status=status,
            mode=mode,
            payload=payload,
            redaction_count=redaction_count,
            duplicate_of=duplicate_of,
            http_status=http_status,
            error_message=error_message,
            created_at=now,
            updated_at=now,
        )

    def update_message_delivery(
        self,
        message_id: str,
        *,
        status: str,
        mode: str,
        http_status: int | None = None,
        error_message: str | None = None,
    ) -> OutboxRecord | None:
        """Update delivery status of an existing outbox record (for staged flushes)."""
        now = self._clock()
        self._conn.execute(
            """
            UPDATE outbox_messages
            SET status = ?, mode = ?, http_status = ?, error_message = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, mode, http_status, error_message, now, message_id),
        )
        return self.get_message(message_id)

    def get_message(self, message_id: str) -> OutboxRecord | None:
        row = self._conn.execute(
            "SELECT * FROM outbox_messages WHERE id = ?", (message_id,)
        ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_messages(
        self,
        *,
        status: str | None = None,
        channel: str | None = None,
        limit: int = 20,
        oldest_first: bool = False,
    ) -> list[OutboxRecord]:
        """List outbox messages filtered optionally by status and channel."""
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if channel:
            clauses.append("channel = ?")
            params.append(channel)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order = "ASC" if oldest_first else "DESC"
        params.append(max(1, min(limit, 500)))

        rows = self._conn.execute(
            f"SELECT * FROM outbox_messages {where_sql} ORDER BY created_at {order} LIMIT ?",
            params,
        ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def stats(self) -> dict[str, Any]:
        """Return aggregate counts by status and current rate-limit bucket states."""
        status_rows = self._conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM outbox_messages GROUP BY status"
        ).fetchall()
        counts_by_status = {str(r["status"]): int(r["cnt"]) for r in status_rows}
        total = sum(counts_by_status.values())

        redaction_row = self._conn.execute(
            "SELECT COALESCE(SUM(redaction_count), 0) AS total_redactions FROM outbox_messages"
        ).fetchone()
        total_redactions = int(redaction_row["total_redactions"]) if redaction_row else 0

        now = self._clock()
        bucket_rows = self._conn.execute(
            """
            SELECT bucket_key, tokens, capacity, refill_rate, last_refill
            FROM rate_limit_buckets
            ORDER BY bucket_key
            """
        ).fetchall()
        buckets = []
        for brow in bucket_rows:
            elapsed = max(0.0, now - float(brow["last_refill"]))
            effective = min(
                float(brow["capacity"]),
                float(brow["tokens"]) + elapsed * float(brow["refill_rate"]),
            )
            buckets.append(
                {
                    "bucket_key": str(brow["bucket_key"]),
                    "available_tokens": round(effective, 4),
                    "capacity": float(brow["capacity"]),
                    "refill_rate": float(brow["refill_rate"]),
                }
            )

        return {
            "db_path": self._db_path_str,
            "total_messages": total,
            "counts_by_status": counts_by_status,
            "total_redactions": total_redactions,
            "rate_limit_buckets": buckets,
        }

    def purge(self, *, older_than_seconds: float | None = None, status: str | None = None) -> int:
        """Delete messages matching optional age/status filters; return deleted row count."""
        clauses: list[str] = []
        params: list[Any] = []
        if older_than_seconds is not None:
            cutoff = self._clock() - older_than_seconds
            clauses.append("created_at < ?")
            params.append(cutoff)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        cursor = self._conn.execute(f"DELETE FROM outbox_messages {where_sql}", params)
        return cursor.rowcount

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> OutboxRecord:
        return OutboxRecord(
            id=str(row["id"]),
            content_hash=str(row["content_hash"]),
            channel=str(row["channel"]),
            severity=str(row["severity"]),
            status=str(row["status"]),
            mode=str(row["mode"]),
            payload=json.loads(str(row["payload_json"])),
            redaction_count=int(row["redaction_count"]),
            duplicate_of=str(row["duplicate_of"]) if row["duplicate_of"] is not None else None,
            http_status=int(row["http_status"]) if row["http_status"] is not None else None,
            error_message=str(row["error_message"]) if row["error_message"] is not None else None,
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )
