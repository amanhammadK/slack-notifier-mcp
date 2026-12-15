"""Slack Block Kit compiler and strict schema/limit validator.

Compiles Markdown text and structured alert metadata into Slack Block Kit JSON
while enforcing Slack API limits (50 blocks per payload, 150-char headers,
3000-char section text, 10 fields per section, 2000-char fields, 75-char button
labels, safe URL schemes, and serialized byte size caps).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

MAX_BLOCKS = 50
MAX_HEADER_CHARS = 150
MAX_SECTION_TEXT_CHARS = 3000
MAX_SECTION_FIELDS = 10
MAX_FIELD_CHARS = 2000
MAX_CONTEXT_ELEMENTS = 10
MAX_ACTION_ELEMENTS = 25
MAX_BUTTON_TEXT_CHARS = 75
MAX_URL_CHARS = 3000
MAX_ALT_TEXT_CHARS = 2000
MAX_PAYLOAD_BYTES = 40_000

VALID_SEVERITIES: dict[str, str] = {
    "info": "INFO",
    "success": "OK",
    "warning": "WARN",
    "error": "ERROR",
    "critical": "CRITICAL",
}

ALLOWED_LINK_SCHEMES = {"http", "https", "mailto"}
ALLOWED_BUTTON_SCHEMES = {"http", "https"}

_FENCE_RE = re.compile(r"^```([A-Za-z0-9_+-]*)\s*$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_HR_RE = re.compile(r"^\s*(?:---+|\*\*\*+|___+)\s*$")
_BULLET_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_INLINE_CODE_SPLIT_RE = re.compile(r"(`[^`]+`)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_MD_BOLD_STAR_RE = re.compile(r"\*\*(.+?)\*\*")
_MD_BOLD_UNDER_RE = re.compile(r"__(.+?)__")
_MD_ITALIC_STAR_RE = re.compile(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)")
_MD_STRIKE_RE = re.compile(r"~~(.+?)~~")


@dataclass
class ActionButton:
    """URL button definition for a Slack actions block."""

    text: str
    url: str
    style: str | None = None  # "primary", "danger", or None


@dataclass
class CompileResult:
    """Compiled Block Kit payload plus compilation metadata and warnings."""

    payload: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    block_count: int = 0
    payload_bytes: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "payload": self.payload,
            "warnings": self.warnings,
            "block_count": self.block_count,
            "payload_bytes": self.payload_bytes,
        }


@dataclass
class ValidationResult:
    """Validation outcome for a Slack Block Kit payload."""

    valid: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    block_count: int = 0
    payload_bytes: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "errors": self.errors,
            "warnings": self.warnings,
            "block_count": self.block_count,
            "payload_bytes": self.payload_bytes,
        }


def _truncate_text(text: str, limit: int) -> tuple[str, bool]:
    """Truncate text cleanly to fit within `limit` characters."""
    if len(text) <= limit:
        return text, False
    if limit <= 3:
        return text[:limit], True
    return text[: limit - 3].rstrip() + "...", True


def _is_safe_url(url: str, allowed_schemes: set[str]) -> bool:
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in allowed_schemes:
        return False
    if parsed.scheme.lower() in {"http", "https"} and not parsed.netloc:
        return False
    return len(url.strip()) <= MAX_URL_CHARS


def _convert_inline_markdown(line: str, warnings: list[str]) -> str:
    """Convert inline Markdown constructs to Slack mrkdwn while preserving inline code."""
    segments = _INLINE_CODE_SPLIT_RE.split(line)
    out: list[str] = []

    for segment in segments:
        if segment.startswith("`") and segment.endswith("`") and len(segment) >= 2:
            out.append(segment)
            continue

        # Protect bold spans with temporary placeholders so italic conversion won't touch them.
        bold_tokens: list[str] = []

        def _hold_bold(match: re.Match[str], tokens: list[str] = bold_tokens) -> str:
            idx = len(tokens)
            tokens.append(f"*{match.group(1)}*")
            return f"\x00BOLD{idx}\x00"

        text = _MD_BOLD_STAR_RE.sub(_hold_bold, segment)
        text = _MD_BOLD_UNDER_RE.sub(_hold_bold, text)
        text = _MD_ITALIC_STAR_RE.sub(r"_\1_", text)
        text = _MD_STRIKE_RE.sub(r"~\1~", text)

        def _convert_link(match: re.Match[str]) -> str:
            label = match.group(1).strip()
            url = match.group(2).strip()
            if _is_safe_url(url, ALLOWED_LINK_SCHEMES):
                safe_label = label.replace("|", "/").replace(">", "")
                return f"<{url}|{safe_label}>"
            warnings.append(f"Blocked unsafe or invalid Markdown link URL for label '{label}'")
            return f"{label} [blocked-url]"

        text = _MD_LINK_RE.sub(_convert_link, text)

        for idx, token in enumerate(bold_tokens):
            text = text.replace(f"\x00BOLD{idx}\x00", token)

        out.append(text)

    return "".join(out)


def _chunk_mrkdwn(text: str, limit: int = MAX_SECTION_TEXT_CHARS) -> list[str]:
    """Split mrkdwn text into chunks of at most `limit` characters."""
    cleaned = text.strip("\n")
    if not cleaned:
        return []
    if len(cleaned) <= limit:
        return [cleaned]

    chunks: list[str] = []
    remaining = cleaned
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        # Prefer splitting at a paragraph or newline boundary.
        split_at = remaining.rfind("\n\n", 0, limit)
        if split_at == -1 or split_at < limit // 3:
            split_at = remaining.rfind("\n", 0, limit)
        if split_at == -1 or split_at < limit // 3:
            split_at = remaining.rfind(" ", 0, limit)
        if split_at == -1 or split_at < 1:
            split_at = limit

        piece = remaining[:split_at].rstrip()
        if piece:
            chunks.append(piece)
        remaining = remaining[split_at:].lstrip("\n")

    return chunks


def _markdown_to_blocks(markdown_text: str, warnings: list[str]) -> list[dict[str, Any]]:
    """Compile Markdown body into a sequence of Slack section/header/divider blocks."""
    blocks: list[dict[str, Any]] = []
    buffer_lines: list[str] = []
    in_code_fence = False
    code_lines: list[str] = []

    def flush_buffer() -> None:
        if not buffer_lines:
            return
        combined = "\n".join(buffer_lines).strip("\n")
        buffer_lines.clear()
        if not combined:
            return
        for chunk in _chunk_mrkdwn(combined, MAX_SECTION_TEXT_CHARS):
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": chunk},
                }
            )

    def flush_code_block() -> None:
        body = "\n".join(code_lines)
        code_lines.clear()
        max_inner = MAX_SECTION_TEXT_CHARS - 8  # space for ```\n...\n```
        if len(body) <= max_inner:
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": f"```\n{body}\n```"},
                }
            )
        else:
            warnings.append("Long fenced code block was split across multiple Slack sections")
            for chunk in _chunk_mrkdwn(body, max_inner):
                blocks.append(
                    {
                        "type": "section",
                        "text": {"type": "mrkdwn", "text": f"```\n{chunk}\n```"},
                    }
                )

    for raw_line in markdown_text.splitlines():
        if _FENCE_RE.match(raw_line):
            if in_code_fence:
                in_code_fence = False
                flush_code_block()
            else:
                flush_buffer()
                in_code_fence = True
            continue

        if in_code_fence:
            code_lines.append(raw_line)
            continue

        if _HR_RE.match(raw_line):
            flush_buffer()
            blocks.append({"type": "divider"})
            continue

        heading_match = _HEADING_RE.match(raw_line)
        if heading_match:
            level = len(heading_match.group(1))
            heading_text = heading_match.group(2).strip()
            if level == 1:
                flush_buffer()
                truncated, was_truncated = _truncate_text(heading_text, MAX_HEADER_CHARS)
                if was_truncated:
                    warnings.append(
                        f"H1 heading exceeded {MAX_HEADER_CHARS} chars and was truncated"
                    )
                blocks.append(
                    {
                        "type": "header",
                        "text": {
                            "type": "plain_text",
                            "text": truncated,
                            "emoji": False,
                        },
                    }
                )
            else:
                converted = _convert_inline_markdown(heading_text, warnings)
                buffer_lines.append(f"*{converted}*")
            continue

        bullet_match = _BULLET_RE.match(raw_line)
        if bullet_match:
            indent = bullet_match.group(1)
            item_text = _convert_inline_markdown(bullet_match.group(2), warnings)
            buffer_lines.append(f"{indent}• {item_text}")
            continue

        buffer_lines.append(_convert_inline_markdown(raw_line, warnings))

    if in_code_fence:
        warnings.append("Unclosed Markdown code fence was automatically closed")
        flush_code_block()
    flush_buffer()

    return blocks


def compile_notification(
    *,
    title: str | None = None,
    body: str = "",
    severity: str = "info",
    fields: dict[str, str] | list[tuple[str, str]] | None = None,
    context: list[str] | None = None,
    actions: list[ActionButton | dict[str, Any]] | None = None,
    source: str | None = None,
    fallback_text: str | None = None,
) -> CompileResult:
    """Compile structured alert inputs and Markdown into a valid Slack Block Kit payload."""
    warnings: list[str] = []
    severity_key = severity.strip().lower() if severity else "info"
    if severity_key not in VALID_SEVERITIES:
        warnings.append(f"Unknown severity '{severity}'; defaulted to 'info'")
        severity_key = "info"
    severity_badge = VALID_SEVERITIES[severity_key]

    blocks: list[dict[str, Any]] = []

    if title and title.strip():
        raw_header = f"[{severity_badge}] {title.strip()}"
        header_text, was_truncated = _truncate_text(raw_header, MAX_HEADER_CHARS)
        if was_truncated:
            warnings.append(f"Header exceeded {MAX_HEADER_CHARS} chars and was truncated")
        blocks.append(
            {
                "type": "header",
                "text": {"type": "plain_text", "text": header_text, "emoji": False},
            }
        )

    if body and body.strip():
        blocks.extend(_markdown_to_blocks(body, warnings))

    # Structured key-value fields (batched at max 10 per Slack section)
    if fields:
        field_items = list(fields.items()) if isinstance(fields, dict) else list(fields)
        mrkdwn_fields: list[dict[str, str]] = []
        for raw_key, raw_val in field_items:
            key_str = str(raw_key).strip()
            val_str = str(raw_val).strip()
            formatted = f"*{key_str}*\n{val_str}" if key_str else val_str
            truncated, was_truncated = _truncate_text(formatted, MAX_FIELD_CHARS)
            if was_truncated:
                warnings.append(
                    f"Field '{key_str}' exceeded {MAX_FIELD_CHARS} chars and was truncated"
                )
            mrkdwn_fields.append({"type": "mrkdwn", "text": truncated})

        for idx in range(0, len(mrkdwn_fields), MAX_SECTION_FIELDS):
            batch = mrkdwn_fields[idx : idx + MAX_SECTION_FIELDS]
            blocks.append({"type": "section", "fields": batch})

    # Action URL buttons
    if actions:
        action_elements: list[dict[str, Any]] = []
        for idx, raw_action in enumerate(actions):
            if isinstance(raw_action, ActionButton):
                btn_text = raw_action.text
                btn_url = raw_action.url
                btn_style = raw_action.style
            else:
                btn_text = str(raw_action.get("text", "")).strip()
                btn_url = str(raw_action.get("url", "")).strip()
                btn_style = raw_action.get("style")

            if not btn_text or not btn_url:
                warnings.append(f"Skipped action button at index {idx}: missing text or url")
                continue
            if not _is_safe_url(btn_url, ALLOWED_BUTTON_SCHEMES):
                warnings.append(
                    f"Skipped action button '{btn_text}': "
                    f"URL must use http(s) and be <= {MAX_URL_CHARS} chars"
                )
                continue

            label, was_truncated = _truncate_text(btn_text, MAX_BUTTON_TEXT_CHARS)
            if was_truncated:
                warnings.append(
                    f"Action button '{btn_text}' exceeded "
                    f"{MAX_BUTTON_TEXT_CHARS} chars and was truncated"
                )

            element: dict[str, Any] = {
                "type": "button",
                "text": {"type": "plain_text", "text": label, "emoji": False},
                "url": btn_url,
                "action_id": f"slack_mcp_btn_{idx}",
            }
            if btn_style in {"primary", "danger"}:
                element["style"] = btn_style
            elif btn_style is not None:
                warnings.append(f"Ignored invalid button style '{btn_style}' on '{label}'")
            action_elements.append(element)

        for idx in range(0, len(action_elements), MAX_ACTION_ELEMENTS):
            batch = action_elements[idx : idx + MAX_ACTION_ELEMENTS]
            blocks.append({"type": "actions", "elements": batch})

    # Context footer
    context_items: list[str] = []
    if source and source.strip():
        context_items.append(f"Source: `{source.strip()}`")
    if not title:
        context_items.append(f"Severity: *{severity_badge}*")
    if context:
        context_items.extend(str(item).strip() for item in context if str(item).strip())

    if context_items:
        for idx in range(0, len(context_items), MAX_CONTEXT_ELEMENTS):
            batch = context_items[idx : idx + MAX_CONTEXT_ELEMENTS]
            elements = []
            for item in batch:
                truncated, was_truncated = _truncate_text(item, MAX_FIELD_CHARS)
                if was_truncated:
                    warnings.append(
                        f"Context item exceeded {MAX_FIELD_CHARS} chars and was truncated"
                    )
                elements.append({"type": "mrkdwn", "text": truncated})
            blocks.append({"type": "context", "elements": elements})

    # Ensure at least one block exists
    if not blocks:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"[{severity_badge}] (empty notification)"},
            }
        )
        warnings.append("Empty notification body/title; inserted placeholder section block")

    # Enforce Slack's 50-block hard limit
    if len(blocks) > MAX_BLOCKS:
        overflow = len(blocks) - (MAX_BLOCKS - 1)
        blocks = blocks[: MAX_BLOCKS - 1]
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": (
                            f"_Truncated {overflow} additional block(s) to comply "
                            f"with Slack's {MAX_BLOCKS}-block limit._"
                        ),
                    }
                ],
            }
        )
        warnings.append(
            f"Compiled payload exceeded Slack's {MAX_BLOCKS}-block limit; "
            f"truncated {overflow} block(s)"
        )

    # Plain-text fallback for notifications / accessibility
    if fallback_text and fallback_text.strip():
        text_fallback = fallback_text.strip()
    elif title and title.strip():
        text_fallback = f"[{severity_badge}] {title.strip()}"
    elif body and body.strip():
        first_line = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
        text_fallback, _ = _truncate_text(f"[{severity_badge}] {first_line}", 200)
    else:
        text_fallback = f"[{severity_badge}] Notification"

    payload: dict[str, Any] = {
        "text": text_fallback,
        "blocks": blocks,
    }
    serialized = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    payload_bytes = len(serialized)
    if payload_bytes > MAX_PAYLOAD_BYTES:
        warnings.append(
            f"Serialized payload is {payload_bytes} bytes "
            f"(recommended max {MAX_PAYLOAD_BYTES} bytes)"
        )

    return CompileResult(
        payload=payload,
        warnings=warnings,
        block_count=len(blocks),
        payload_bytes=payload_bytes,
    )


def validate_payload(payload: Any) -> ValidationResult:
    """Validate a Slack Block Kit payload against Slack API structural and size limits."""
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(payload, dict):
        return ValidationResult(valid=False, errors=["Payload must be a JSON object"])

    try:
        serialized = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        payload_bytes = len(serialized)
    except (TypeError, ValueError) as exc:
        return ValidationResult(valid=False, errors=[f"Payload is not JSON-serializable: {exc}"])

    if payload_bytes > MAX_PAYLOAD_BYTES:
        errors.append(
            f"Payload size ({payload_bytes} bytes) exceeds "
            f"maximum limit ({MAX_PAYLOAD_BYTES} bytes)"
        )

    blocks = payload.get("blocks")
    text = payload.get("text")

    if blocks is None and not (isinstance(text, str) and text.strip()):
        errors.append("Payload must include a non-empty 'blocks' list or fallback 'text'")
        return ValidationResult(
            valid=False,
            errors=errors,
            warnings=warnings,
            block_count=0,
            payload_bytes=payload_bytes,
        )

    if blocks is None:
        warnings.append("Payload has 'text' only and no 'blocks' array")
        return ValidationResult(
            valid=len(errors) == 0,
            errors=errors,
            warnings=warnings,
            block_count=0,
            payload_bytes=payload_bytes,
        )

    if not isinstance(blocks, list):
        errors.append("'blocks' must be a JSON array")
        return ValidationResult(
            valid=False,
            errors=errors,
            warnings=warnings,
            block_count=0,
            payload_bytes=payload_bytes,
        )

    if len(blocks) == 0:
        errors.append("'blocks' array must not be empty")
    if len(blocks) > MAX_BLOCKS:
        errors.append(f"Payload has {len(blocks)} blocks, exceeding Slack limit of {MAX_BLOCKS}")

    if not isinstance(text, str) or not text.strip():
        warnings.append("Top-level fallback 'text' is missing or empty (recommended for previews)")

    for idx, block in enumerate(blocks):
        prefix = f"blocks[{idx}]"
        if not isinstance(block, dict):
            errors.append(f"{prefix}: block must be an object")
            continue

        block_type = block.get("type")
        if not isinstance(block_type, str) or not block_type:
            errors.append(f"{prefix}: missing or invalid 'type'")
            continue

        if block_type == "header":
            _validate_text_object(
                block.get("text"),
                f"{prefix}.text",
                allowed_types={"plain_text"},
                max_len=MAX_HEADER_CHARS,
                errors=errors,
            )
        elif block_type == "section":
            sec_text = block.get("text")
            sec_fields = block.get("fields")
            if sec_text is None and sec_fields is None:
                errors.append(f"{prefix}: section requires 'text' or 'fields'")
            if sec_text is not None:
                _validate_text_object(
                    sec_text,
                    f"{prefix}.text",
                    allowed_types={"mrkdwn", "plain_text"},
                    max_len=MAX_SECTION_TEXT_CHARS,
                    errors=errors,
                )
            if sec_fields is not None:
                if not isinstance(sec_fields, list) or len(sec_fields) == 0:
                    errors.append(f"{prefix}.fields: must be a non-empty list")
                else:
                    if len(sec_fields) > MAX_SECTION_FIELDS:
                        errors.append(
                            f"{prefix}.fields: has {len(sec_fields)} items "
                            f"(max {MAX_SECTION_FIELDS})"
                        )
                    for f_idx, fld in enumerate(sec_fields):
                        _validate_text_object(
                            fld,
                            f"{prefix}.fields[{f_idx}]",
                            allowed_types={"mrkdwn", "plain_text"},
                            max_len=MAX_FIELD_CHARS,
                            errors=errors,
                        )
        elif block_type == "divider":
            pass
        elif block_type == "context":
            elements = block.get("elements")
            if not isinstance(elements, list) or len(elements) == 0:
                errors.append(f"{prefix}.elements: must be a non-empty list")
            else:
                if len(elements) > MAX_CONTEXT_ELEMENTS:
                    errors.append(
                        f"{prefix}.elements: has {len(elements)} items (max {MAX_CONTEXT_ELEMENTS})"
                    )
                for e_idx, elem in enumerate(elements):
                    if not isinstance(elem, dict):
                        errors.append(f"{prefix}.elements[{e_idx}]: must be an object")
                        continue
                    etype = elem.get("type")
                    if etype in {"mrkdwn", "plain_text"}:
                        _validate_text_object(
                            elem,
                            f"{prefix}.elements[{e_idx}]",
                            allowed_types={"mrkdwn", "plain_text"},
                            max_len=MAX_FIELD_CHARS,
                            errors=errors,
                        )
                    elif etype == "image":
                        _validate_image_fields(elem, f"{prefix}.elements[{e_idx}]", errors)
                    else:
                        errors.append(
                            f"{prefix}.elements[{e_idx}]: "
                            f"unsupported context element type '{etype}'"
                        )
        elif block_type == "actions":
            elements = block.get("elements")
            if not isinstance(elements, list) or len(elements) == 0:
                errors.append(f"{prefix}.elements: must be a non-empty list")
            else:
                if len(elements) > MAX_ACTION_ELEMENTS:
                    errors.append(
                        f"{prefix}.elements: has {len(elements)} items (max {MAX_ACTION_ELEMENTS})"
                    )
                for e_idx, elem in enumerate(elements):
                    eprefix = f"{prefix}.elements[{e_idx}]"
                    if not isinstance(elem, dict):
                        errors.append(f"{eprefix}: must be an object")
                        continue
                    etype = elem.get("type")
                    if etype == "button":
                        _validate_text_object(
                            elem.get("text"),
                            f"{eprefix}.text",
                            allowed_types={"plain_text"},
                            max_len=MAX_BUTTON_TEXT_CHARS,
                            errors=errors,
                        )
                        url = elem.get("url")
                        if url is not None and (
                            not isinstance(url, str)
                            or not _is_safe_url(url, ALLOWED_BUTTON_SCHEMES)
                        ):
                            errors.append(f"{eprefix}.url: invalid or unsafe URL")
                        style = elem.get("style")
                        if style is not None and style not in {"primary", "danger"}:
                            errors.append(f"{eprefix}.style: must be 'primary' or 'danger'")
                    elif not isinstance(etype, str):
                        errors.append(f"{eprefix}: missing element 'type'")
        elif block_type == "image":
            _validate_image_fields(block, prefix, errors)
        elif block_type == "rich_text":
            if not isinstance(block.get("elements"), list):
                errors.append(f"{prefix}.elements: rich_text requires an 'elements' list")
        else:
            errors.append(f"{prefix}: unsupported block type '{block_type}'")

    return ValidationResult(
        valid=len(errors) == 0,
        errors=errors,
        warnings=warnings,
        block_count=len(blocks),
        payload_bytes=payload_bytes,
    )


def _validate_text_object(
    obj: Any,
    path: str,
    *,
    allowed_types: set[str],
    max_len: int,
    errors: list[str],
) -> None:
    if not isinstance(obj, dict):
        errors.append(f"{path}: must be a text object")
        return
    obj_type = obj.get("type")
    if obj_type not in allowed_types:
        errors.append(f"{path}.type: expected one of {sorted(allowed_types)}, got '{obj_type}'")
    text_val = obj.get("text")
    if not isinstance(text_val, str) or len(text_val) == 0:
        errors.append(f"{path}.text: must be a non-empty string")
    elif len(text_val) > max_len:
        errors.append(f"{path}.text: length {len(text_val)} exceeds limit of {max_len} chars")


def _validate_image_fields(obj: dict[str, Any], path: str, errors: list[str]) -> None:
    url = obj.get("image_url")
    if not isinstance(url, str) or not _is_safe_url(url, ALLOWED_BUTTON_SCHEMES):
        errors.append(f"{path}.image_url: must be a valid http(s) URL <= {MAX_URL_CHARS} chars")
    alt_text = obj.get("alt_text")
    if not isinstance(alt_text, str) or not alt_text.strip():
        errors.append(f"{path}.alt_text: must be a non-empty string")
    elif len(alt_text) > MAX_ALT_TEXT_CHARS:
        errors.append(
            f"{path}.alt_text: length {len(alt_text)} exceeds limit of {MAX_ALT_TEXT_CHARS} chars"
        )
