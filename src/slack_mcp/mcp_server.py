"""Stdio JSON-RPC 2.0 Model Context Protocol (MCP) server for slack-notifier-mcp."""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from slack_mcp import __version__
from slack_mcp.compiler import compile_notification, validate_payload
from slack_mcp.dispatcher import NotificationDispatcher
from slack_mcp.scrubber import SecretScrubber

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-03-26"

# JSON-RPC 2.0 standard error codes
ERR_PARSE_ERROR = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL_ERROR = -32603


def _build_tool_definitions() -> list[dict[str, Any]]:
    """Return MCP tool descriptors with strict JSON Schemas and safety annotations."""
    return [
        {
            "name": "compile_block_kit",
            "description": (
                "Compile Markdown text and structured alert fields into validated Slack Block Kit "
                "JSON with deterministic secret scrubbing applied."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Optional header title."},
                    "body": {"type": "string", "description": "Markdown notification body."},
                    "severity": {
                        "type": "string",
                        "enum": ["info", "success", "warning", "error", "critical"],
                        "default": "info",
                    },
                    "fields": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                        "description": "Key-value metadata rendered as Block Kit fields.",
                    },
                    "context": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Footer context items.",
                    },
                    "actions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                                "url": {"type": "string"},
                                "style": {"type": "string", "enum": ["primary", "danger"]},
                            },
                            "required": ["text", "url"],
                            "additionalProperties": False,
                        },
                        "description": "Optional URL action buttons.",
                    },
                    "source": {"type": "string", "description": "Originating service or job name."},
                    "scrub": {
                        "type": "boolean",
                        "default": True,
                        "description": "Scrub recognized secrets before returning payload.",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {
                "title": "Compile Slack Block Kit",
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        },
        {
            "name": "validate_block_kit",
            "description": (
                "Validate a raw Slack Block Kit JSON payload against Slack block count, text "
                "length, field count, URL safety, and payload byte size limits."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "payload": {
                        "type": "object",
                        "description": "Slack Block Kit payload object to validate.",
                    },
                },
                "required": ["payload"],
                "additionalProperties": False,
            },
            "annotations": {
                "title": "Validate Slack Block Kit",
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        },
        {
            "name": "scrub_secrets",
            "description": (
                "Run deterministic secret-leak scrubbing over raw text or a JSON payload, "
                "redacting AWS keys, GitHub tokens, Bearer/Basic headers, PEM private keys, "
                "Slack tokens/webhooks, JWTs, and embedded database credentials."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Raw text to scan and redact."},
                    "payload": {
                        "type": "object",
                        "description": "Structured JSON object to scan and redact recursively.",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {
                "title": "Scrub Secrets",
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        },
        {
            "name": "send_notification",
            "description": (
                "Compile, scrub secrets, deduplicate via SHA-256, enforce token-bucket rate "
                "limits, and stage a Slack notification in the local SQLite outbox. Defaults to "
                "dry-run staging; live webhook delivery requires the server to be started with "
                "--live and a webhook URL plus live=true."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "channel": {
                        "type": "string",
                        "default": "default",
                        "description": "Logical channel or rate-limit bucket name.",
                    },
                    "title": {"type": "string", "description": "Optional header title."},
                    "body": {"type": "string", "description": "Markdown notification body."},
                    "severity": {
                        "type": "string",
                        "enum": ["info", "success", "warning", "error", "critical"],
                        "default": "info",
                    },
                    "fields": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                    },
                    "context": {"type": "array", "items": {"type": "string"}},
                    "actions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                                "url": {"type": "string"},
                                "style": {"type": "string", "enum": ["primary", "danger"]},
                            },
                            "required": ["text", "url"],
                            "additionalProperties": False,
                        },
                    },
                    "source": {"type": "string"},
                    "raw_payload": {
                        "type": "object",
                        "description": "Optional prebuilt Block Kit payload instead of title/body.",
                    },
                    "live": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Attempt live webhook POST (only allowed when server was started "
                            "with --live and a configured webhook URL)."
                        ),
                    },
                    "skip_dedup": {
                        "type": "boolean",
                        "default": False,
                        "description": "Bypass SHA-256 deduplication check for this message.",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {
                "title": "Send or Stage Slack Notification",
                "readOnlyHint": False,
                "destructiveHint": False,
                "idempotentHint": False,
                "openWorldHint": True,
            },
        },
        {
            "name": "list_outbox",
            "description": "List recent notifications stored in the local SQLite outbox.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "enum": ["staged", "sent", "deduplicated", "rate_limited", "failed"],
                    },
                    "channel": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                    "include_payload": {"type": "boolean", "default": False},
                },
                "additionalProperties": False,
            },
            "annotations": {
                "title": "List Outbox Messages",
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        },
        {
            "name": "outbox_stats",
            "description": (
                "Inspect outbox status counts, secret redaction totals, active rate-limit "
                "buckets, and whether live delivery is enabled on this server."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            "annotations": {
                "title": "Outbox and Rate-Limit Stats",
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        },
    ]


class SlackMcpServer:
    """JSON-RPC 2.0 MCP server exposing Slack Block Kit compilation and guarded dispatch."""

    def __init__(
        self,
        dispatcher: NotificationDispatcher,
        *,
        scrubber: SecretScrubber | None = None,
    ) -> None:
        self._dispatcher = dispatcher
        self._scrubber = scrubber or SecretScrubber()
        self._tools = _build_tool_definitions()
        self._tool_names = {tool["name"] for tool in self._tools}
        self._initialized = False

    def handle_message(self, message: Any) -> dict[str, Any] | None:
        """Process a decoded JSON-RPC 2.0 request or notification."""
        if not isinstance(message, dict):
            return self._error_response(None, ERR_INVALID_REQUEST, "Request must be a JSON object")

        req_id = message.get("id")
        is_notification = "id" not in message

        if message.get("jsonrpc") != "2.0":
            return self._error_response(
                req_id, ERR_INVALID_REQUEST, "Field 'jsonrpc' must be '2.0'"
            )

        method = message.get("method")
        if not isinstance(method, str) or not method:
            return self._error_response(
                req_id, ERR_INVALID_REQUEST, "Field 'method' must be a non-empty string"
            )

        params = message.get("params")
        if params is not None and not isinstance(params, dict):
            return self._error_response(req_id, ERR_INVALID_PARAMS, "Field 'params' must be object")
        params_dict: dict[str, Any] = params or {}

        # Notifications do not receive a JSON-RPC response
        if method == "notifications/initialized":
            self._initialized = True
            return None
        if method.startswith("notifications/"):
            return None
        if is_notification:
            return None

        if method == "initialize":
            return self._handle_initialize(req_id, params_dict)
        if method == "ping":
            return self._success_response(req_id, {})
        if method == "tools/list":
            return self._success_response(req_id, {"tools": self._tools})
        if method == "tools/call":
            return self._handle_tools_call(req_id, params_dict)

        return self._error_response(req_id, ERR_METHOD_NOT_FOUND, f"Method not found: {method}")

    def handle_raw_line(self, line: str) -> str | None:
        """Decode a single NDJSON line and return serialized JSON-RPC response (or None)."""
        stripped = line.strip()
        if not stripped:
            return None
        try:
            decoded = json.loads(stripped)
        except json.JSONDecodeError as exc:
            err = self._error_response(None, ERR_PARSE_ERROR, f"Parse error: {exc.msg}")
            return json.dumps(err, separators=(",", ":"), ensure_ascii=False)

        response = self.handle_message(decoded)
        if response is None:
            return None
        return json.dumps(response, separators=(",", ":"), ensure_ascii=False)

    def serve_stdio(
        self,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
    ) -> None:
        """Run the blocking newline-delimited JSON-RPC stdio server loop."""
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        for raw_line in in_stream:
            reply = self.handle_raw_line(raw_line)
            if reply is not None:
                out_stream.write(reply + "\n")
                out_stream.flush()

    def _handle_initialize(self, req_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        requested_version = params.get("protocolVersion")
        if isinstance(requested_version, str) and requested_version in SUPPORTED_PROTOCOL_VERSIONS:
            negotiated = requested_version
        else:
            negotiated = DEFAULT_PROTOCOL_VERSION

        mode_note = (
            "Live webhook delivery is enabled when tools pass live=true."
            if self._dispatcher.live_ready
            else "Running in dry-run-first mode: send_notification stages payloads in SQLite only."
        )
        return self._success_response(
            req_id,
            {
                "protocolVersion": negotiated,
                "capabilities": {
                    "tools": {"listChanged": False},
                },
                "serverInfo": {
                    "name": "slack-notifier-mcp",
                    "version": __version__,
                },
                "instructions": mode_note,
            },
        )

    def _handle_tools_call(self, req_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or tool_name not in self._tool_names:
            return self._error_response(req_id, ERR_INVALID_PARAMS, f"Unknown tool: {tool_name!r}")

        arguments = params.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return self._error_response(
                req_id, ERR_INVALID_PARAMS, "Tool 'arguments' must be a JSON object"
            )

        try:
            payload, is_error = self._invoke_tool(tool_name, arguments)
        except ValueError as exc:
            return self._error_response(req_id, ERR_INVALID_PARAMS, str(exc))
        except Exception as exc:
            return self._error_response(req_id, ERR_INTERNAL_ERROR, f"Tool execution error: {exc}")

        return self._success_response(
            req_id,
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(payload, indent=2, ensure_ascii=False),
                    }
                ],
                "structuredContent": payload,
                "isError": is_error,
            },
        )

    def _invoke_tool(self, tool_name: str, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if tool_name == "compile_block_kit":
            compiled = compile_notification(
                title=args.get("title"),
                body=str(args.get("body", "")),
                severity=str(args.get("severity", "info")),
                fields=args.get("fields"),
                context=args.get("context"),
                actions=args.get("actions"),
                source=args.get("source"),
            )
            payload = compiled.payload
            scrub_report: dict[str, Any] | None = None
            if args.get("scrub", True):
                scrub_res = self._scrubber.scrub_payload(payload)
                payload = scrub_res.redacted
                scrub_report = scrub_res.to_report()
            return (
                {
                    "payload": payload,
                    "warnings": compiled.warnings,
                    "block_count": compiled.block_count,
                    "payload_bytes": compiled.payload_bytes,
                    "scrub": scrub_report,
                },
                False,
            )

        if tool_name == "validate_block_kit":
            if "payload" not in args:
                raise ValueError("validate_block_kit requires 'payload'")
            validation = validate_payload(args["payload"])
            return validation.to_dict(), not validation.valid

        if tool_name == "scrub_secrets":
            has_text = "text" in args and args["text"] is not None
            has_payload = "payload" in args and args["payload"] is not None
            if not has_text and not has_payload:
                raise ValueError("scrub_secrets requires either 'text' or 'payload'")
            if has_text and not isinstance(args["text"], str):
                raise ValueError("'text' must be a string")
            if has_text:
                res = self._scrubber.scrub_text(args["text"])
                return {"redacted_text": res.redacted, **res.to_report()}, False
            res = self._scrubber.scrub_payload(args["payload"])
            return {"redacted_payload": res.redacted, **res.to_report()}, False

        if tool_name == "send_notification":
            requested_live = bool(args.get("live", False))
            if requested_live and not self._dispatcher.live_ready:
                return (
                    {
                        "ok": False,
                        "status": "blocked",
                        "mode": "dry_run",
                        "errors": [
                            "Live delivery is disabled on this MCP server. Start with "
                            "`slack-mcp serve --live --webhook-url <url>` to enable live sends, "
                            "or omit live=true to stage in dry-run mode."
                        ],
                    },
                    True,
                )

            result = self._dispatcher.dispatch(
                channel=str(args.get("channel", "default")),
                title=args.get("title"),
                body=str(args.get("body", "")),
                severity=str(args.get("severity", "info")),
                fields=args.get("fields"),
                context=args.get("context"),
                actions=args.get("actions"),
                source=args.get("source"),
                raw_payload=args.get("raw_payload"),
                live=requested_live,
                skip_dedup=bool(args.get("skip_dedup", False)),
            )
            return result.to_dict(), not result.ok

        if tool_name == "list_outbox":
            limit = int(args.get("limit", 20))
            include_payload = bool(args.get("include_payload", False))
            records = self._dispatcher.outbox.list_messages(
                status=args.get("status"),
                channel=args.get("channel"),
                limit=limit,
            )
            return (
                {
                    "count": len(records),
                    "messages": [r.to_dict(include_payload=include_payload) for r in records],
                },
                False,
            )

        if tool_name == "outbox_stats":
            stats = self._dispatcher.outbox.stats()
            stats["live_delivery_enabled"] = self._dispatcher.live_ready
            return stats, False

        raise ValueError(f"Unhandled tool: {tool_name}")

    @staticmethod
    def _success_response(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error_response(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": code, "message": message},
        }
