"""Notification dispatch pipeline: compile -> scrub -> dedup -> rate-limit -> stage/send."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from slack_mcp import __version__
from slack_mcp.compiler import ActionButton, compile_notification, validate_payload
from slack_mcp.outbox import (
    DEFAULT_DEDUP_WINDOW_SECONDS,
    DEFAULT_RATE_CAPACITY,
    DEFAULT_RATE_REFILL_PER_SEC,
    OutboxRecord,
    OutboxStore,
    RateLimitDecision,
    compute_content_hash,
)
from slack_mcp.scrubber import ScrubFinding, SecretScrubber


@dataclass(frozen=True)
class HttpResponse:
    """Minimal HTTP response abstraction for webhook delivery and testing."""

    status_code: int
    body: str
    retry_after: float | None = None


HttpTransport = Callable[[str, dict[str, Any], float], HttpResponse]


def validate_webhook_url(url: str, *, allow_http: bool = False) -> str:
    """Validate Slack webhook URL format and transport scheme."""
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("Webhook URL is required for live delivery")
    parsed = urlparse(cleaned)
    allowed_schemes = {"https", "http"} if allow_http else {"https"}
    if parsed.scheme.lower() not in allowed_schemes or not parsed.netloc:
        scheme_hint = "http(s)" if allow_http else "https"
        raise ValueError(f"Webhook URL must be a valid {scheme_hint}:// URL")
    return cleaned


def default_http_transport(
    webhook_url: str,
    payload: dict[str, Any],
    timeout_seconds: float,
) -> HttpResponse:
    """POST JSON payload to a Slack webhook using Python stdlib urllib."""
    body_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=body_bytes,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": f"slack-notifier-mcp/{__version__}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            status = int(getattr(resp, "status", resp.getcode()))
            resp_body = resp.read().decode("utf-8", errors="replace")
            return HttpResponse(status_code=status, body=resp_body)
    except urllib.error.HTTPError as exc:
        resp_body = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc.reason)
        retry_raw = exc.headers.get("Retry-After") if exc.headers else None
        retry_after: float | None = None
        if retry_raw is not None:
            try:
                retry_after = float(retry_raw)
            except ValueError:
                retry_after = None
        return HttpResponse(status_code=int(exc.code), body=resp_body, retry_after=retry_after)
    except urllib.error.URLError as exc:
        raise ConnectionError(f"Webhook delivery failed: {exc.reason}") from exc


@dataclass
class DispatchResult:
    """Structured outcome of a notification dispatch attempt."""

    ok: bool
    status: str  # staged | sent | deduplicated | rate_limited | validation_error | failed
    mode: str  # dry_run | live
    message_id: str | None = None
    content_hash: str | None = None
    channel: str = "default"
    payload: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    redaction_count: int = 0
    scrub_findings: list[ScrubFinding] = field(default_factory=list)
    duplicate_of: str | None = None
    rate_limit: RateLimitDecision | None = None
    http_status: int | None = None

    def to_dict(self, *, include_payload: bool = True) -> dict[str, Any]:
        result: dict[str, Any] = {
            "ok": self.ok,
            "status": self.status,
            "mode": self.mode,
            "message_id": self.message_id,
            "content_hash": self.content_hash,
            "channel": self.channel,
            "warnings": self.warnings,
            "errors": self.errors,
            "redaction_count": self.redaction_count,
            "scrub_findings": [f.to_dict() for f in self.scrub_findings],
            "duplicate_of": self.duplicate_of,
            "rate_limit": self.rate_limit.to_dict() if self.rate_limit else None,
            "http_status": self.http_status,
        }
        if include_payload:
            result["payload"] = self.payload
        return result


class NotificationDispatcher:
    """Executes Slack notification guardrails and dry-run/live delivery."""

    def __init__(
        self,
        outbox: OutboxStore,
        *,
        scrubber: SecretScrubber | None = None,
        webhook_url: str | None = None,
        live_enabled: bool = False,
        dedup_window_seconds: float = DEFAULT_DEDUP_WINDOW_SECONDS,
        rate_capacity: float = DEFAULT_RATE_CAPACITY,
        rate_refill_per_sec: float = DEFAULT_RATE_REFILL_PER_SEC,
        http_timeout_seconds: float = 10.0,
        http_transport: HttpTransport | None = None,
        allow_insecure_http: bool = False,
    ) -> None:
        self._outbox = outbox
        self._scrubber = scrubber or SecretScrubber()
        self._webhook_url = webhook_url.strip() if webhook_url else None
        self._live_enabled = live_enabled
        self._dedup_window_seconds = dedup_window_seconds
        self._rate_capacity = rate_capacity
        self._rate_refill_per_sec = rate_refill_per_sec
        self._http_timeout_seconds = http_timeout_seconds
        self._http_transport = http_transport or default_http_transport
        self._allow_insecure_http = allow_insecure_http

    @property
    def live_ready(self) -> bool:
        """True only when both live mode is enabled and a webhook URL is configured."""
        return bool(self._live_enabled and self._webhook_url)

    @property
    def outbox(self) -> OutboxStore:
        return self._outbox

    def dispatch(
        self,
        *,
        channel: str = "default",
        title: str | None = None,
        body: str = "",
        severity: str = "info",
        fields: dict[str, str] | list[tuple[str, str]] | None = None,
        context: list[str] | None = None,
        actions: list[ActionButton | dict[str, Any]] | None = None,
        source: str | None = None,
        fallback_text: str | None = None,
        raw_payload: dict[str, Any] | None = None,
        live: bool | None = None,
        webhook_url: str | None = None,
        skip_dedup: bool = False,
    ) -> DispatchResult:
        """Run full compile -> scrub -> validate -> dedup -> rate-limit -> stage/send pipeline."""
        target_channel = channel.strip() or "default"
        use_live = self._live_enabled if live is None else live
        active_webhook = (
            webhook_url.strip()
            if webhook_url is not None and webhook_url.strip()
            else self._webhook_url
        )
        mode = "live" if use_live else "dry_run"

        # 1. Compile or accept raw Block Kit payload
        warnings: list[str] = []
        if raw_payload is not None:
            payload = raw_payload
        else:
            compiled = compile_notification(
                title=title,
                body=body,
                severity=severity,
                fields=fields,
                context=context,
                actions=actions,
                source=source,
                fallback_text=fallback_text,
            )
            payload = compiled.payload
            warnings.extend(compiled.warnings)

        # 2. Deterministic secret-leak scrubbing (always runs before validation/hashing/delivery)
        scrub_result = self._scrubber.scrub_payload(payload)
        scrubbed_payload = scrub_result.redacted
        if scrub_result.has_secrets:
            warnings.append(
                f"Scrubbed {scrub_result.redaction_count} potential secret(s) before dispatch"
            )

        # 3. Validate final Block Kit payload
        validation = validate_payload(scrubbed_payload)
        warnings.extend(validation.warnings)
        if not validation.valid:
            return DispatchResult(
                ok=False,
                status="validation_error",
                mode=mode,
                channel=target_channel,
                payload=scrubbed_payload if isinstance(scrubbed_payload, dict) else None,
                warnings=warnings,
                errors=validation.errors,
                redaction_count=scrub_result.redaction_count,
                scrub_findings=scrub_result.findings,
            )

        # Validate live mode requirements upfront before touching rate-limit tokens
        validated_url: str | None = None
        if use_live:
            if not active_webhook:
                return DispatchResult(
                    ok=False,
                    status="failed",
                    mode="live",
                    channel=target_channel,
                    payload=scrubbed_payload,
                    warnings=warnings,
                    errors=[
                        "Live delivery requested (--live), but no webhook URL was provided "
                        "(pass --webhook-url or set SLACK_WEBHOOK_URL)"
                    ],
                    redaction_count=scrub_result.redaction_count,
                    scrub_findings=scrub_result.findings,
                )
            try:
                validated_url = validate_webhook_url(
                    active_webhook, allow_http=self._allow_insecure_http
                )
            except ValueError as exc:
                return DispatchResult(
                    ok=False,
                    status="failed",
                    mode="live",
                    channel=target_channel,
                    payload=scrubbed_payload,
                    warnings=warnings,
                    errors=[str(exc)],
                    redaction_count=scrub_result.redaction_count,
                    scrub_findings=scrub_result.findings,
                )

        # 4. SHA-256 deduplication check
        content_hash = compute_content_hash(target_channel, scrubbed_payload)
        if not skip_dedup:
            existing = self._outbox.find_recent_duplicate(
                content_hash, window_seconds=self._dedup_window_seconds
            )
            if existing is not None:
                dup_record = self._outbox.record_message(
                    content_hash=content_hash,
                    channel=target_channel,
                    severity=severity,
                    status="deduplicated",
                    mode=mode,
                    payload=scrubbed_payload,
                    redaction_count=scrub_result.redaction_count,
                    duplicate_of=existing.id,
                )
                return DispatchResult(
                    ok=True,
                    status="deduplicated",
                    mode=mode,
                    message_id=dup_record.id,
                    content_hash=content_hash,
                    channel=target_channel,
                    payload=scrubbed_payload,
                    warnings=warnings,
                    redaction_count=scrub_result.redaction_count,
                    scrub_findings=scrub_result.findings,
                    duplicate_of=existing.id,
                )

        # 5. Token-bucket rate limit enforcement
        rl = self._outbox.consume_rate_limit(
            target_channel,
            capacity=self._rate_capacity,
            refill_rate=self._rate_refill_per_sec,
        )
        if not rl.allowed:
            rl_record = self._outbox.record_message(
                content_hash=content_hash,
                channel=target_channel,
                severity=severity,
                status="rate_limited",
                mode=mode,
                payload=scrubbed_payload,
                redaction_count=scrub_result.redaction_count,
                error_message=f"Rate limit exceeded; retry after {rl.retry_after_seconds:.2f}s",
            )
            return DispatchResult(
                ok=False,
                status="rate_limited",
                mode=mode,
                message_id=rl_record.id,
                content_hash=content_hash,
                channel=target_channel,
                payload=scrubbed_payload,
                warnings=warnings,
                errors=[
                    f"Rate limit exceeded for '{target_channel}'; "
                    f"retry after {rl.retry_after_seconds:.2f}s"
                ],
                redaction_count=scrub_result.redaction_count,
                scrub_findings=scrub_result.findings,
                rate_limit=rl,
            )

        # 6. Dry-run staging (default) vs explicit live HTTP webhook POST
        if not use_live:
            staged = self._outbox.record_message(
                content_hash=content_hash,
                channel=target_channel,
                severity=severity,
                status="staged",
                mode="dry_run",
                payload=scrubbed_payload,
                redaction_count=scrub_result.redaction_count,
            )
            return DispatchResult(
                ok=True,
                status="staged",
                mode="dry_run",
                message_id=staged.id,
                content_hash=content_hash,
                channel=target_channel,
                payload=scrubbed_payload,
                warnings=warnings,
                redaction_count=scrub_result.redaction_count,
                scrub_findings=scrub_result.findings,
                rate_limit=rl,
            )

        assert validated_url is not None
        return self._deliver_live(
            webhook_url=validated_url,
            content_hash=content_hash,
            channel=target_channel,
            severity=severity,
            payload=scrubbed_payload,
            warnings=warnings,
            redaction_count=scrub_result.redaction_count,
            scrub_findings=scrub_result.findings,
            rate_limit=rl,
        )

    def _deliver_live(
        self,
        *,
        webhook_url: str,
        content_hash: str,
        channel: str,
        severity: str,
        payload: dict[str, Any],
        warnings: list[str],
        redaction_count: int,
        scrub_findings: list[ScrubFinding],
        rate_limit: RateLimitDecision,
    ) -> DispatchResult:
        try:
            resp = self._http_transport(webhook_url, payload, self._http_timeout_seconds)
        except Exception as exc:
            failed = self._outbox.record_message(
                content_hash=content_hash,
                channel=channel,
                severity=severity,
                status="failed",
                mode="live",
                payload=payload,
                redaction_count=redaction_count,
                error_message=str(exc),
            )
            return DispatchResult(
                ok=False,
                status="failed",
                mode="live",
                message_id=failed.id,
                content_hash=content_hash,
                channel=channel,
                payload=payload,
                warnings=warnings,
                errors=[str(exc)],
                redaction_count=redaction_count,
                scrub_findings=scrub_findings,
                rate_limit=rate_limit,
            )

        if 200 <= resp.status_code < 300:
            sent = self._outbox.record_message(
                content_hash=content_hash,
                channel=channel,
                severity=severity,
                status="sent",
                mode="live",
                payload=payload,
                redaction_count=redaction_count,
                http_status=resp.status_code,
            )
            return DispatchResult(
                ok=True,
                status="sent",
                mode="live",
                message_id=sent.id,
                content_hash=content_hash,
                channel=channel,
                payload=payload,
                warnings=warnings,
                redaction_count=redaction_count,
                scrub_findings=scrub_findings,
                rate_limit=rate_limit,
                http_status=resp.status_code,
            )

        err_msg = f"Slack webhook returned HTTP {resp.status_code}: {resp.body.strip()[:200]}"
        if resp.retry_after is not None:
            err_msg += f" (Retry-After: {resp.retry_after}s)"
        failed = self._outbox.record_message(
            content_hash=content_hash,
            channel=channel,
            severity=severity,
            status="failed",
            mode="live",
            payload=payload,
            redaction_count=redaction_count,
            http_status=resp.status_code,
            error_message=err_msg,
        )
        return DispatchResult(
            ok=False,
            status="failed",
            mode="live",
            message_id=failed.id,
            content_hash=content_hash,
            channel=channel,
            payload=payload,
            warnings=warnings,
            errors=[err_msg],
            redaction_count=redaction_count,
            scrub_findings=scrub_findings,
            rate_limit=rate_limit,
            http_status=resp.status_code,
        )

    def flush_staged(
        self,
        *,
        live: bool = False,
        webhook_url: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Flush staged outbox messages to Slack when live mode + webhook URL are enabled."""
        staged_items: list[OutboxRecord] = self._outbox.list_messages(
            status="staged", limit=limit, oldest_first=True
        )
        if not staged_items:
            return []

        if not live:
            return [
                {
                    "id": item.id,
                    "channel": item.channel,
                    "status": "staged",
                    "action": "dry_run_preview",
                }
                for item in staged_items
            ]

        active_webhook = (
            webhook_url.strip()
            if webhook_url is not None and webhook_url.strip()
            else self._webhook_url
        )
        if not active_webhook:
            raise ValueError("Cannot flush staged messages live without a webhook URL")
        validated_url = validate_webhook_url(active_webhook, allow_http=self._allow_insecure_http)

        results: list[dict[str, Any]] = []
        for item in staged_items:
            rl = self._outbox.consume_rate_limit(
                item.channel,
                capacity=self._rate_capacity,
                refill_rate=self._rate_refill_per_sec,
            )
            if not rl.allowed:
                results.append(
                    {
                        "id": item.id,
                        "channel": item.channel,
                        "status": "rate_limited",
                        "retry_after_seconds": round(rl.retry_after_seconds, 4),
                    }
                )
                continue

            # Re-scrub defensively before live flush
            scrubbed = self._scrubber.scrub_payload(item.payload).redacted
            try:
                resp = self._http_transport(validated_url, scrubbed, self._http_timeout_seconds)
            except Exception as exc:
                self._outbox.update_message_delivery(
                    item.id, status="failed", mode="live", error_message=str(exc)
                )
                results.append(
                    {"id": item.id, "channel": item.channel, "status": "failed", "error": str(exc)}
                )
                continue

            if 200 <= resp.status_code < 300:
                self._outbox.update_message_delivery(
                    item.id, status="sent", mode="live", http_status=resp.status_code
                )
                results.append(
                    {
                        "id": item.id,
                        "channel": item.channel,
                        "status": "sent",
                        "http_status": resp.status_code,
                    }
                )
            else:
                err = f"HTTP {resp.status_code}: {resp.body.strip()[:200]}"
                self._outbox.update_message_delivery(
                    item.id,
                    status="failed",
                    mode="live",
                    http_status=resp.status_code,
                    error_message=err,
                )
                results.append(
                    {
                        "id": item.id,
                        "channel": item.channel,
                        "status": "failed",
                        "http_status": resp.status_code,
                        "error": err,
                    }
                )
        return results
