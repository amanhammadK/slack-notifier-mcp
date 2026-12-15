"""Command-line interface for slack-notifier-mcp (`slack-mcp`)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from slack_mcp import __version__
from slack_mcp.compiler import ActionButton, compile_notification, validate_payload
from slack_mcp.dispatcher import NotificationDispatcher
from slack_mcp.mcp_server import SlackMcpServer
from slack_mcp.outbox import (
    DEFAULT_DB_PATH,
    DEFAULT_DEDUP_WINDOW_SECONDS,
    DEFAULT_RATE_CAPACITY,
    DEFAULT_RATE_REFILL_PER_SEC,
    OutboxStore,
)
from slack_mcp.scrubber import SecretScrubber


def _parse_key_value_pairs(items: list[str] | None, flag_name: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for raw in items or []:
        if "=" not in raw:
            raise ValueError(f"{flag_name} expects KEY=VALUE format, got: {raw!r}")
        key, val = raw.split("=", 1)
        pairs.append((key.strip(), val.strip()))
    return pairs


def _parse_buttons(items: list[str] | None) -> list[ActionButton]:
    buttons: list[ActionButton] = []
    for raw in items or []:
        if "=" not in raw:
            raise ValueError(f"--button expects LABEL=URL or LABEL=URL|STYLE, got: {raw!r}")
        label, rest = raw.split("=", 1)
        style: str | None = None
        url = rest.strip()
        if "|" in url:
            url_part, style_part = url.rsplit("|", 1)
            if style_part.strip() in {"primary", "danger"}:
                url = url_part.strip()
                style = style_part.strip()
        buttons.append(ActionButton(text=label.strip(), url=url, style=style))
    return buttons


def _read_text_input(text_arg: str | None, file_arg: str | None) -> str:
    if text_arg is not None and file_arg is not None:
        raise ValueError("Provide either inline text or a file path, not both")
    if file_arg is not None:
        if file_arg == "-":
            return sys.stdin.read()
        return Path(file_arg).read_text(encoding="utf-8")
    if text_arg is not None:
        return text_arg
    if not sys.stdin.isatty():
        return sys.stdin.read()
    return ""


def _resolve_db_path(cli_db: str | None) -> str:
    if cli_db:
        return cli_db
    env_db = os.environ.get("SLACK_MCP_DB_PATH")
    if env_db:
        return env_db
    return str(DEFAULT_DB_PATH)


def _resolve_webhook(cli_webhook: str | None) -> str | None:
    if cli_webhook:
        return cli_webhook
    return os.environ.get("SLACK_WEBHOOK_URL")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="slack-mcp",
        description=(
            "Block Kit compiler, secret-leak scrubber, rate-limited SQLite outbox, "
            "and dry-run-first Slack notification MCP server."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--db",
        default=None,
        help=(
            "Path to SQLite outbox DB "
            "(default: ~/.slack-notifier-mcp/outbox.db or SLACK_MCP_DB_PATH)"
        ),
    )

    sub = parser.add_subparsers(dest="command", required=True)

    # compile
    p_compile = sub.add_parser("compile", help="Compile Markdown/alert fields into Block Kit JSON")
    p_compile.add_argument("--title", default=None, help="Header title")
    p_compile.add_argument(
        "--severity",
        default="info",
        choices=["info", "success", "warning", "error", "critical"],
        help="Severity tag (default: info)",
    )
    p_compile.add_argument("--body", default=None, help="Markdown message body")
    p_compile.add_argument(
        "--body-file", default=None, help="Read Markdown body from file (or '-' for stdin)"
    )
    p_compile.add_argument(
        "--field", action="append", default=[], help="Key-value field KEY=VALUE (repeatable)"
    )
    p_compile.add_argument(
        "--button",
        action="append",
        default=[],
        help="Action button LABEL=URL or LABEL=URL|primary|danger (repeatable)",
    )
    p_compile.add_argument(
        "--context", action="append", default=[], help="Footer context string (repeatable)"
    )
    p_compile.add_argument("--source", default=None, help="Originating service or job name")
    p_compile.add_argument(
        "--no-scrub", action="store_true", help="Disable secret scrubbing during compilation"
    )
    p_compile.add_argument(
        "--compact",
        action="store_true",
        help="Emit single-line compact JSON instead of pretty JSON",
    )

    # validate
    p_val = sub.add_parser("validate", help="Validate a Slack Block Kit JSON payload")
    p_val.add_argument("file", nargs="?", default="-", help="JSON file path or '-' for stdin")
    p_val.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON report")

    # scrub
    p_scrub = sub.add_parser("scrub", help="Redact secrets from text or JSON payloads")
    p_scrub.add_argument("--text", default=None, help="Inline text to scrub")
    p_scrub.add_argument("--file", default=None, help="File path to scrub (or '-' for stdin)")
    p_scrub.add_argument(
        "--parse-json",
        action="store_true",
        help="Parse input as JSON and scrub string values recursively",
    )
    p_scrub.add_argument(
        "--json", action="store_true", dest="as_json", help="Emit structured JSON scrub report"
    )
    p_scrub.add_argument(
        "--fail-on-findings",
        action="store_true",
        help="Exit with code 2 when one or more secrets are detected",
    )

    # send
    p_send = sub.add_parser(
        "send", help="Compile, scrub, dedup, rate-limit, and stage (or live send) a notification"
    )
    p_send.add_argument("--channel", default="default", help="Logical channel / bucket name")
    p_send.add_argument("--title", default=None, help="Header title")
    p_send.add_argument(
        "--severity",
        default="info",
        choices=["info", "success", "warning", "error", "critical"],
    )
    p_send.add_argument("--body", default=None, help="Markdown body")
    p_send.add_argument("--body-file", default=None, help="Markdown body file (or '-' for stdin)")
    p_send.add_argument("--field", action="append", default=[], help="KEY=VALUE field (repeatable)")
    p_send.add_argument(
        "--button", action="append", default=[], help="LABEL=URL[|style] (repeatable)"
    )
    p_send.add_argument(
        "--context", action="append", default=[], help="Context footer (repeatable)"
    )
    p_send.add_argument("--source", default=None, help="Originating service name")
    p_send.add_argument(
        "--payload-file",
        default=None,
        help="Send a prebuilt Block Kit JSON file instead of compiling title/body",
    )
    p_send.add_argument(
        "--live",
        action="store_true",
        help="Enable live webhook POST (default is dry-run staging in SQLite)",
    )
    p_send.add_argument(
        "--webhook-url",
        default=None,
        help="Slack Incoming Webhook URL (or set SLACK_WEBHOOK_URL)",
    )
    p_send.add_argument(
        "--dedup-window",
        type=float,
        default=DEFAULT_DEDUP_WINDOW_SECONDS,
        help=(
            "SHA-256 deduplication window in seconds "
            f"(default: {int(DEFAULT_DEDUP_WINDOW_SECONDS)})"
        ),
    )
    p_send.add_argument(
        "--rate-capacity",
        type=float,
        default=DEFAULT_RATE_CAPACITY,
        help=f"Token-bucket burst capacity (default: {DEFAULT_RATE_CAPACITY:g})",
    )
    p_send.add_argument(
        "--rate-refill",
        type=float,
        default=DEFAULT_RATE_REFILL_PER_SEC,
        help=f"Token-bucket refill tokens/sec (default: {DEFAULT_RATE_REFILL_PER_SEC:g})",
    )
    p_send.add_argument(
        "--skip-dedup", action="store_true", help="Bypass SHA-256 deduplication check"
    )
    p_send.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    # outbox
    p_outbox = sub.add_parser("outbox", help="Inspect, flush, or purge the local SQLite outbox")
    outbox_sub = p_outbox.add_subparsers(dest="outbox_cmd", required=True)

    p_ob_list = outbox_sub.add_parser("list", help="List stored outbox messages")
    p_ob_list.add_argument(
        "--status",
        choices=["staged", "sent", "deduplicated", "rate_limited", "failed"],
        default=None,
    )
    p_ob_list.add_argument("--channel", default=None)
    p_ob_list.add_argument("--limit", type=int, default=20)
    p_ob_list.add_argument("--json", action="store_true", dest="as_json")

    p_ob_show = outbox_sub.add_parser("show", help="Inspect a single outbox message by ID")
    p_ob_show.add_argument("message_id", help="Outbox message ID (e.g. msg_...)")

    p_ob_stats = outbox_sub.add_parser("stats", help="Show outbox counts and rate-limit buckets")
    p_ob_stats.add_argument("--json", action="store_true", dest="as_json")

    p_ob_flush = outbox_sub.add_parser(
        "flush", help="Preview or live-deliver staged outbox messages"
    )
    p_ob_flush.add_argument("--live", action="store_true", help="Actually POST staged messages")
    p_ob_flush.add_argument("--webhook-url", default=None, help="Slack Incoming Webhook URL")
    p_ob_flush.add_argument("--limit", type=int, default=20)
    p_ob_flush.add_argument("--json", action="store_true", dest="as_json")

    p_ob_purge = outbox_sub.add_parser("purge", help="Delete records from the outbox")
    p_ob_purge.add_argument("--older-than-days", type=float, default=None)
    p_ob_purge.add_argument(
        "--status",
        choices=["staged", "sent", "deduplicated", "rate_limited", "failed"],
        default=None,
    )

    # serve
    p_serve = sub.add_parser("serve", help="Run the stdio JSON-RPC 2.0 MCP server")
    p_serve.add_argument(
        "--live",
        action="store_true",
        help="Allow live webhook delivery when MCP callers pass live=true",
    )
    p_serve.add_argument(
        "--webhook-url", default=None, help="Slack Incoming Webhook URL (or SLACK_WEBHOOK_URL)"
    )
    p_serve.add_argument("--dedup-window", type=float, default=DEFAULT_DEDUP_WINDOW_SECONDS)
    p_serve.add_argument("--rate-capacity", type=float, default=DEFAULT_RATE_CAPACITY)
    p_serve.add_argument("--rate-refill", type=float, default=DEFAULT_RATE_REFILL_PER_SEC)

    return parser


def _cmd_compile(args: argparse.Namespace) -> int:
    body = _read_text_input(args.body, args.body_file)
    fields = _parse_key_value_pairs(args.field, "--field")
    buttons = _parse_buttons(args.button)
    compiled = compile_notification(
        title=args.title,
        body=body,
        severity=args.severity,
        fields=fields or None,
        context=args.context or None,
        actions=buttons or None,
        source=args.source,
    )
    payload = compiled.payload
    if not args.no_scrub:
        scrub_res = SecretScrubber().scrub_payload(payload)
        payload = scrub_res.redacted
        if scrub_res.has_secrets:
            print(
                f"Warning: scrubbed {scrub_res.redaction_count} secret(s) from compiled payload",
                file=sys.stderr,
            )

    for warn in compiled.warnings:
        print(f"Warning: {warn}", file=sys.stderr)

    if args.compact:
        print(json.dumps(payload, separators=(",", ":"), ensure_ascii=False))
    else:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    raw = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        if args.as_json:
            print(json.dumps({"valid": False, "errors": [f"Invalid JSON: {exc.msg}"]}, indent=2))
        else:
            print(f"INVALID: JSON parse error: {exc.msg}", file=sys.stderr)
        return 1

    result = validate_payload(payload)
    if args.as_json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    else:
        status = "VALID" if result.valid else "INVALID"
        print(f"{status} ({result.block_count} blocks, {result.payload_bytes} bytes)")
        for err in result.errors:
            print(f"  ERROR: {err}")
        for warn in result.warnings:
            print(f"  WARN: {warn}")
    return 0 if result.valid else 1


def _cmd_scrub(args: argparse.Namespace) -> int:
    raw = _read_text_input(args.text, args.file)
    scrubber = SecretScrubber()

    if args.parse_json:
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError as exc:
            print(f"Error: invalid JSON input: {exc.msg}", file=sys.stderr)
            return 1
        result = scrubber.scrub_payload(decoded)
        if args.as_json:
            print(
                json.dumps(
                    {"redacted": result.redacted, **result.to_report()},
                    indent=2,
                    ensure_ascii=False,
                )
            )
        else:
            print(json.dumps(result.redacted, indent=2, ensure_ascii=False))
    else:
        result = scrubber.scrub_text(raw)
        if args.as_json:
            print(
                json.dumps(
                    {"redacted": result.redacted, **result.to_report()},
                    indent=2,
                    ensure_ascii=False,
                )
            )
        else:
            print(result.redacted, end="" if result.redacted.endswith("\n") else "\n")

    if args.fail_on_findings and result.has_secrets:
        return 2
    return 0


def _cmd_send(args: argparse.Namespace, db_path: str) -> int:
    raw_payload: dict[str, Any] | None = None
    body = ""
    fields: list[tuple[str, str]] = []
    buttons: list[ActionButton] = []

    if args.payload_file:
        text = (
            sys.stdin.read()
            if args.payload_file == "-"
            else Path(args.payload_file).read_text(encoding="utf-8")
        )
        try:
            decoded = json.loads(text)
        except json.JSONDecodeError as exc:
            print(f"Error: invalid payload JSON: {exc.msg}", file=sys.stderr)
            return 1
        if not isinstance(decoded, dict):
            print("Error: payload JSON must be an object", file=sys.stderr)
            return 1
        raw_payload = decoded
    else:
        body = _read_text_input(args.body, args.body_file)
        fields = _parse_key_value_pairs(args.field, "--field")
        buttons = _parse_buttons(args.button)

    webhook_url = _resolve_webhook(args.webhook_url)
    with OutboxStore(db_path) as outbox:
        dispatcher = NotificationDispatcher(
            outbox,
            webhook_url=webhook_url,
            live_enabled=args.live,
            dedup_window_seconds=args.dedup_window,
            rate_capacity=args.rate_capacity,
            rate_refill_per_sec=args.rate_refill,
        )
        result = dispatcher.dispatch(
            channel=args.channel,
            title=args.title,
            body=body,
            severity=args.severity,
            fields=fields or None,
            context=args.context or None,
            actions=buttons or None,
            source=args.source,
            raw_payload=raw_payload,
            live=args.live,
            webhook_url=webhook_url,
            skip_dedup=args.skip_dedup,
        )

    if args.as_json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(
            f"status={result.status} mode={result.mode} id={result.message_id or '-'} "
            f"channel={result.channel} redactions={result.redaction_count}"
        )
        if result.duplicate_of:
            print(f"  duplicate_of={result.duplicate_of}")
        if result.rate_limit and not result.rate_limit.allowed:
            print(f"  retry_after={result.rate_limit.retry_after_seconds:.2f}s")
        for warn in result.warnings:
            print(f"  WARN: {warn}")
        for err in result.errors:
            print(f"  ERROR: {err}", file=sys.stderr)

    if result.status == "rate_limited":
        return 2
    return 0 if result.ok else 1


def _cmd_outbox(args: argparse.Namespace, db_path: str) -> int:
    with OutboxStore(db_path) as outbox:
        if args.outbox_cmd == "list":
            records = outbox.list_messages(
                status=args.status, channel=args.channel, limit=args.limit
            )
            if args.as_json:
                print(
                    json.dumps(
                        [r.to_dict(include_payload=False) for r in records],
                        indent=2,
                        ensure_ascii=False,
                    )
                )
            else:
                if not records:
                    print("Outbox is empty.")
                for r in records:
                    print(
                        f"{r.id}  {r.status:<12}  {r.mode:<7}  ch={r.channel:<12}  "
                        f"sev={r.severity:<8}  redactions={r.redaction_count}"
                    )
            return 0

        if args.outbox_cmd == "show":
            record = outbox.get_message(args.message_id)
            if record is None:
                print(f"Error: message not found: {args.message_id}", file=sys.stderr)
                return 1
            print(json.dumps(record.to_dict(include_payload=True), indent=2, ensure_ascii=False))
            return 0

        if args.outbox_cmd == "stats":
            stats = outbox.stats()
            if args.as_json:
                print(json.dumps(stats, indent=2, ensure_ascii=False))
            else:
                print(f"db={stats['db_path']}")
                print(
                    f"total={stats['total_messages']} redactions={stats['total_redactions']} "
                    f"by_status={stats['counts_by_status']}"
                )
                for b in stats["rate_limit_buckets"]:
                    print(
                        f"  bucket={b['bucket_key']} "
                        f"tokens={b['available_tokens']}/{b['capacity']} "
                        f"refill={b['refill_rate']}/s"
                    )
            return 0

        if args.outbox_cmd == "flush":
            webhook_url = _resolve_webhook(args.webhook_url)
            dispatcher = NotificationDispatcher(
                outbox, webhook_url=webhook_url, live_enabled=args.live
            )
            results = dispatcher.flush_staged(
                live=args.live, webhook_url=webhook_url, limit=args.limit
            )
            if args.as_json:
                print(json.dumps(results, indent=2, ensure_ascii=False))
            else:
                if not results:
                    print("No staged messages to flush.")
                for item in results:
                    print(f"{item['id']}  channel={item['channel']}  status={item['status']}")
            return 0

        if args.outbox_cmd == "purge":
            older_sec = args.older_than_days * 86400.0 if args.older_than_days is not None else None
            deleted = outbox.purge(older_than_seconds=older_sec, status=args.status)
            print(f"Purged {deleted} outbox record(s).")
            return 0

    return 1


def _cmd_serve(args: argparse.Namespace, db_path: str) -> int:
    webhook_url = _resolve_webhook(args.webhook_url)
    if args.live and not webhook_url:
        print(
            "Error: `slack-mcp serve --live` requires --webhook-url or SLACK_WEBHOOK_URL",
            file=sys.stderr,
        )
        return 1

    with OutboxStore(db_path) as outbox:
        dispatcher = NotificationDispatcher(
            outbox,
            webhook_url=webhook_url,
            live_enabled=args.live,
            dedup_window_seconds=args.dedup_window,
            rate_capacity=args.rate_capacity,
            rate_refill_per_sec=args.rate_refill,
        )
        server = SlackMcpServer(dispatcher)
        server.serve_stdio()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    db_path = _resolve_db_path(args.db)

    try:
        if args.command == "compile":
            return _cmd_compile(args)
        if args.command == "validate":
            return _cmd_validate(args)
        if args.command == "scrub":
            return _cmd_scrub(args)
        if args.command == "send":
            return _cmd_send(args, db_path)
        if args.command == "outbox":
            return _cmd_outbox(args, db_path)
        if args.command == "serve":
            return _cmd_serve(args, db_path)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        print(f"Error: file not found: {exc.filename}", file=sys.stderr)
        return 1

    return 1
