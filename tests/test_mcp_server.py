"""End-to-end tests for the stdio JSON-RPC 2.0 MCP server."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from slack_mcp.dispatcher import HttpResponse, NotificationDispatcher
from slack_mcp.mcp_server import (
    ERR_INVALID_PARAMS,
    ERR_INVALID_REQUEST,
    ERR_METHOD_NOT_FOUND,
    ERR_PARSE_ERROR,
    SlackMcpServer,
)
from slack_mcp.outbox import OutboxStore


def _run_session(server: SlackMcpServer, lines: list[str]) -> list[dict[str, Any]]:
    stdin = io.StringIO("\n".join(lines) + "\n")
    stdout = io.StringIO()
    server.serve_stdio(stdin=stdin, stdout=stdout)
    out_lines = [ln for ln in stdout.getvalue().splitlines() if ln.strip()]
    return [json.loads(ln) for ln in out_lines]


def test_mcp_full_jsonrpc_lifecycle_and_tool_annotations(tmp_path: Path) -> None:
    with OutboxStore(tmp_path / "mcp.db") as store:
        dispatcher = NotificationDispatcher(store)
        server = SlackMcpServer(dispatcher)

        messages = [
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26", "clientInfo": {"name": "pytest"}},
                }
            ),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "compile_block_kit",
                        "arguments": {
                            "title": "Build Green",
                            "body": (
                                "Commit **abc123** passed with token "
                                "ghp_123456789012345678901234567890123456"
                            ),
                            "severity": "success",
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "send_notification",
                        "arguments": {
                            "channel": "#ci",
                            "title": "Pipeline OK",
                            "body": "All checks green",
                            "severity": "success",
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "list_outbox", "arguments": {"limit": 10}},
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {"name": "outbox_stats", "arguments": {}},
                }
            ),
        ]

        responses = _run_session(server, messages)
        # notifications/initialized produces no response -> 7 responses total
        assert len(responses) == 7

        # 1. initialize
        init_res = responses[0]["result"]
        assert init_res["protocolVersion"] == "2025-03-26"
        assert init_res["serverInfo"]["name"] == "slack-notifier-mcp"
        assert "tools" in init_res["capabilities"]

        # 2. ping
        assert responses[1]["id"] == 2
        assert responses[1]["result"] == {}

        # 3. tools/list with annotations & schemas
        tools = responses[2]["result"]["tools"]
        tool_map = {t["name"]: t for t in tools}
        assert {
            "compile_block_kit",
            "validate_block_kit",
            "scrub_secrets",
            "send_notification",
            "list_outbox",
            "outbox_stats",
        }.issubset(tool_map.keys())
        assert tool_map["compile_block_kit"]["annotations"]["readOnlyHint"] is True
        assert tool_map["compile_block_kit"]["annotations"]["destructiveHint"] is False
        assert tool_map["send_notification"]["annotations"]["readOnlyHint"] is False
        assert tool_map["send_notification"]["inputSchema"]["type"] == "object"

        # 4. compile_block_kit scrubbed the GitHub token
        compile_out = responses[3]["result"]["structuredContent"]
        assert responses[3]["result"]["isError"] is False
        assert compile_out["scrub"]["redaction_count"] == 1
        assert "[REDACTED:GITHUB_TOKEN]" in json.dumps(compile_out["payload"])

        # 5. send_notification defaults to dry-run staged
        send_out = responses[4]["result"]["structuredContent"]
        assert send_out["ok"] is True
        assert send_out["status"] == "staged"
        assert send_out["mode"] == "dry_run"

        # 6. list_outbox returns staged message
        list_out = responses[5]["result"]["structuredContent"]
        assert list_out["count"] == 1
        assert list_out["messages"][0]["channel"] == "#ci"

        # 7. outbox_stats
        stats_out = responses[6]["result"]["structuredContent"]
        assert stats_out["total_messages"] == 1
        assert stats_out["live_delivery_enabled"] is False


def test_mcp_error_codes_and_live_guardrail(tmp_path: Path) -> None:
    with OutboxStore(tmp_path / "mcp_err.db") as store:
        server = SlackMcpServer(NotificationDispatcher(store, live_enabled=False))

        lines = [
            "{not valid json",
            json.dumps({"jsonrpc": "1.0", "id": 1, "method": "ping"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "unknown/method"}),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "nonexistent_tool", "arguments": {}},
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "send_notification",
                        "arguments": {"title": "Attempt live", "body": "test", "live": True},
                    },
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "validate_block_kit",
                        "arguments": {"payload": {"blocks": []}},
                    },
                }
            ),
        ]

        responses = _run_session(server, lines)
        assert responses[0]["error"]["code"] == ERR_PARSE_ERROR
        assert responses[1]["error"]["code"] == ERR_INVALID_REQUEST
        assert responses[2]["error"]["code"] == ERR_METHOD_NOT_FOUND
        assert responses[3]["error"]["code"] == ERR_INVALID_PARAMS

        # Live delivery blocked on dry-run server
        blocked = responses[4]["result"]
        assert blocked["isError"] is True
        assert blocked["structuredContent"]["status"] == "blocked"

        # Invalid Block Kit payload returns isError=True with errors
        invalid_bk = responses[5]["result"]
        assert invalid_bk["isError"] is True
        assert invalid_bk["structuredContent"]["valid"] is False


def test_mcp_live_enabled_server_sends_when_explicit(tmp_path: Path) -> None:
    posted: list[dict[str, Any]] = []

    def fake_transport(url: str, payload: dict[str, Any], timeout: float) -> HttpResponse:
        posted.append(payload)
        return HttpResponse(status_code=200, body="ok")

    with OutboxStore(tmp_path / "mcp_live.db") as store:
        dispatcher = NotificationDispatcher(
            store,
            webhook_url="https://hooks.slack.com/services/T11111111/B22222222/ABCDEFGHIJKLMNOPQRSTUVWX",
            live_enabled=True,
            http_transport=fake_transport,
        )
        server = SlackMcpServer(dispatcher)
        responses = _run_session(
            server,
            [
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "send_notification",
                            "arguments": {"title": "Live Alert", "body": "All clear", "live": True},
                        },
                    }
                )
            ],
        )
        res = responses[0]["result"]["structuredContent"]
        assert res["status"] == "sent"
        assert res["mode"] == "live"
        assert len(posted) == 1


def test_mcp_serve_subprocess_stdio_roundtrip(tmp_path: Path) -> None:
    db_file = tmp_path / "subproc.db"
    env = os.environ.copy()
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    input_payload = (
        "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "scrub_secrets",
                            "arguments": {"text": "key=AKIAIOSFODNN7EXAMPLE"},
                        },
                    }
                ),
            ]
        )
        + "\n"
    )

    proc = subprocess.run(
        [sys.executable, "-m", "slack_mcp", "--db", str(db_file), "serve"],
        input=input_payload,
        text=True,
        capture_output=True,
        env=env,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
    assert len(lines) == 2
    assert lines[0]["result"]["serverInfo"]["name"] == "slack-notifier-mcp"
    scrub_out = lines[1]["result"]["structuredContent"]
    assert scrub_out["redaction_count"] == 1
    assert "[REDACTED:AWS_ACCESS_KEY]" in scrub_out["redacted_text"]
