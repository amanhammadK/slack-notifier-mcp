"""Tests for Slack Block Kit compiler and schema validator."""

from __future__ import annotations

from slack_mcp.compiler import (
    MAX_BLOCKS,
    MAX_HEADER_CHARS,
    MAX_SECTION_TEXT_CHARS,
    ActionButton,
    compile_notification,
    validate_payload,
)


def test_compiles_markdown_constructs_preserving_code() -> None:
    md = (
        "## Incident Summary\n"
        "Service **checkout-api** saw *elevated* ~~timeouts~~ errors.\n"
        "- Check [Runbook](https://ops.example.com/runbook)\n"
        "- Inline `**not_bold**` stays literal\n"
        "---\n"
        "```python\n"
        "def keep_literal():\n"
        "    return '**bold** and *italic*'\n"
        "```\n"
    )
    compiled = compile_notification(
        title="Checkout latency spike",
        body=md,
        severity="error",
        fields={"Region": "us-east-1", "p99": "1420ms"},
        actions=[
            ActionButton(text="Open Dashboard", url="https://metrics.example.com", style="primary")
        ],
        source="alertmanager",
    )

    validation = validate_payload(compiled.payload)
    assert validation.valid, validation.errors
    blocks = compiled.payload["blocks"]
    assert blocks[0]["type"] == "header"
    assert blocks[0]["text"]["text"] == "[ERROR] Checkout latency spike"

    mrkdwn_block = blocks[1]["text"]["text"]
    assert "*Incident Summary*" in mrkdwn_block
    assert "*checkout-api*" in mrkdwn_block
    assert "_elevated_" in mrkdwn_block
    assert "~timeouts~" in mrkdwn_block
    assert "• Check <https://ops.example.com/runbook|Runbook>" in mrkdwn_block
    assert "`*not_bold*`" not in mrkdwn_block
    assert "`**not_bold**`" in mrkdwn_block

    assert any(b["type"] == "divider" for b in blocks)
    code_blocks = [
        b
        for b in blocks
        if b["type"] == "section" and b.get("text", {}).get("text", "").startswith("```")
    ]
    assert len(code_blocks) == 1
    assert "'**bold** and *italic*'" in code_blocks[0]["text"]["text"]


def test_blocks_unsafe_javascript_urls_in_markdown_and_buttons() -> None:
    compiled = compile_notification(
        title="Security Notice",
        body="Click [here](javascript:alert(1)) for details",
        actions=[ActionButton(text="Bad Button", url="javascript:void(0)")],
    )

    assert validate_payload(compiled.payload).valid
    section_text = compiled.payload["blocks"][1]["text"]["text"]
    assert "javascript:" not in section_text
    assert "[blocked-url]" in section_text
    assert not any(b["type"] == "actions" for b in compiled.payload["blocks"])
    assert len(compiled.warnings) >= 2


def test_chunks_long_body_and_batches_fields_and_caps_50_blocks() -> None:
    long_paragraph = ("line of operational diagnostics " * 20 + "\n") * 12  # > 3000 chars
    many_fields = {f"Key{i}": f"Value{i}" for i in range(15)}

    compiled = compile_notification(
        title="A" * 200,
        body=long_paragraph,
        fields=many_fields,
    )
    assert validate_payload(compiled.payload).valid
    assert len(compiled.payload["blocks"][0]["text"]["text"]) <= MAX_HEADER_CHARS
    field_sections = [b for b in compiled.payload["blocks"] if b.get("fields")]
    assert len(field_sections) == 2
    assert len(field_sections[0]["fields"]) == 10
    assert len(field_sections[1]["fields"]) == 5

    # Test >50 blocks overflow truncation
    huge_md = "\n---\n".join(f"Section {i}" for i in range(60))
    overflow_compiled = compile_notification(title="Huge", body=huge_md)
    assert overflow_compiled.block_count == MAX_BLOCKS
    assert validate_payload(overflow_compiled.payload).valid
    assert any("50-block limit" in w for w in overflow_compiled.warnings)


def test_validator_rejects_malformed_and_oversized_payloads() -> None:
    bad_payload = {
        "blocks": [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": "x" * (MAX_HEADER_CHARS + 5)},
            },
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "y" * (MAX_SECTION_TEXT_CHARS + 10)},
            },
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Go"},
                        "url": "ftp://invalid.example.com",
                        "style": "neon",
                    }
                ],
            },
            {"type": "unknown_block"},
        ]
    }
    res = validate_payload(bad_payload)
    assert not res.valid
    assert any("exceeds limit of 150" in e for e in res.errors)
    assert any("exceeds limit of 3000" in e for e in res.errors)
    assert any("invalid or unsafe URL" in e for e in res.errors)
    assert any("must be 'primary' or 'danger'" in e for e in res.errors)
    assert any("unsupported block type" in e for e in res.errors)
