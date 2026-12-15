"""Deterministic secret-leak scrubber for outbound Slack notifications.

Scans raw text or arbitrary JSON-serializable payloads (including compiled Slack
Block Kit trees) and replaces recognized credentials, tokens, private keys, and
sensitive connection strings with deterministic redaction markers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ScrubRule:
    """Single deterministic regex redaction rule."""

    rule_id: str
    category: str
    pattern: re.Pattern[str]
    replacement: str
    preserve_prefix_group: int | None = None


@dataclass(frozen=True)
class ScrubFinding:
    """Metadata for a single redacted match without exposing the raw secret."""

    rule_id: str
    category: str
    path: str
    masked_preview: str
    match_length: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "category": self.category,
            "path": self.path,
            "masked_preview": self.masked_preview,
            "match_length": self.match_length,
        }


@dataclass
class ScrubResult:
    """Result of scrubbing a string or structured payload."""

    redacted: Any
    findings: list[ScrubFinding] = field(default_factory=list)

    @property
    def redaction_count(self) -> int:
        return len(self.findings)

    @property
    def has_secrets(self) -> bool:
        return bool(self.findings)

    def to_report(self) -> dict[str, Any]:
        counts_by_rule: dict[str, int] = {}
        for item in self.findings:
            counts_by_rule[item.rule_id] = counts_by_rule.get(item.rule_id, 0) + 1
        return {
            "has_secrets": self.has_secrets,
            "redaction_count": self.redaction_count,
            "counts_by_rule": counts_by_rule,
            "findings": [item.to_dict() for item in self.findings],
        }


DEFAULT_RULES: tuple[ScrubRule, ...] = (
    # 1. PEM private keys (multi-line or escaped \n single-line blocks)
    ScrubRule(
        rule_id="PEM_PRIVATE_KEY",
        category="private_key",
        pattern=re.compile(
            r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----"
            r"[\s\S]*?"
            r"-----END (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----"
        ),
        replacement="[REDACTED:PEM_PRIVATE_KEY]",
    ),
    # 2. Slack incoming webhook URLs (avoid leaking webhook secrets into channels)
    ScrubRule(
        rule_id="SLACK_WEBHOOK_URL",
        category="webhook",
        pattern=re.compile(
            r"https://hooks\.slack\.com/services/T[A-Z0-9]{6,}/B[A-Z0-9]{6,}/[A-Za-z0-9]{16,}"
        ),
        replacement="[REDACTED:SLACK_WEBHOOK_URL]",
    ),
    # 3. Slack API tokens (xoxb-, xoxp-, xoxa-, xoxr-, xoxs-, xapp-)
    ScrubRule(
        rule_id="SLACK_TOKEN",
        category="token",
        pattern=re.compile(r"\bx(?:ox[abprs]|app)-[0-9A-Za-z-]{10,}\b"),
        replacement="[REDACTED:SLACK_TOKEN]",
    ),
    # 4. AWS Access Key IDs (AKIA, ASIA, ABIA, ACCA, AGPA, AIDA, AIPA, ANPA, ANVA, APKA, AROA)
    ScrubRule(
        rule_id="AWS_ACCESS_KEY",
        category="cloud_credential",
        pattern=re.compile(
            r"\b(?:AKIA|ASIA|ABIA|ACCA|AGPA|AIDA|AIPA|ANPA|ANVA|APKA|AROA)[0-9A-Z]{16}\b"
        ),
        replacement="[REDACTED:AWS_ACCESS_KEY]",
    ),
    # 5. AWS Secret Access Key contextual assignments
    ScrubRule(
        rule_id="AWS_SECRET_KEY",
        category="cloud_credential",
        pattern=re.compile(
            r"(?i)(\baws[_-]?secret[_-]?(?:access[_-]?)?key\s*[:=]\s*['\"]?)([A-Za-z0-9/+=]{40})(['\"]?)"
        ),
        replacement="[REDACTED:AWS_SECRET_KEY]",
        preserve_prefix_group=1,
    ),
    # 6. GitHub personal access, OAuth, app, refresh, and fine-grained tokens
    ScrubRule(
        rule_id="GITHUB_TOKEN",
        category="vcs_token",
        pattern=re.compile(
            r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,255}|github_pat_[A-Za-z0-9_]{22,255})\b"
        ),
        replacement="[REDACTED:GITHUB_TOKEN]",
    ),
    # 7. Authorization Bearer / Basic credentials
    ScrubRule(
        rule_id="BEARER_TOKEN",
        category="auth_header",
        pattern=re.compile(r"(?i)(\bBearer\s+)([A-Za-z0-9\-._~+/]+=*)"),
        replacement="[REDACTED:BEARER_TOKEN]",
        preserve_prefix_group=1,
    ),
    ScrubRule(
        rule_id="BASIC_AUTH",
        category="auth_header",
        pattern=re.compile(r"(?i)(\bBasic\s+)([A-Za-z0-9+/]{12,}={0,2})"),
        replacement="[REDACTED:BASIC_AUTH]",
        preserve_prefix_group=1,
    ),
    # 8. JSON Web Tokens (three base64url segments starting with eyJ)
    ScrubRule(
        rule_id="JWT_TOKEN",
        category="token",
        pattern=re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
        replacement="[REDACTED:JWT_TOKEN]",
    ),
    # 9. Database / broker URIs with embedded credentials
    ScrubRule(
        rule_id="DATABASE_URI_CREDENTIAL",
        category="connection_string",
        pattern=re.compile(
            r"(\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqp|amqps)://[^/\s:@]*:)([^\s@/?#]+)(@)"
        ),
        replacement="[REDACTED:DB_PASSWORD]",
        preserve_prefix_group=1,
    ),
    # 10. Vendor API keys (Stripe, OpenAI, Anthropic, Google Cloud)
    ScrubRule(
        rule_id="API_KEY_PREFIXED",
        category="api_key",
        pattern=re.compile(
            r"\b(?:sk_(?:live|test)_[A-Za-z0-9]{16,}|sk-(?:proj-|ant-api\d+-)?[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{35})\b"
        ),
        replacement="[REDACTED:API_KEY]",
    ),
    # 11. Generic key=value / key: value secret assignments
    ScrubRule(
        rule_id="GENERIC_SECRET_ASSIGNMENT",
        category="secret_assignment",
        pattern=re.compile(
            r"(?i)(\b(?:api[_-]?key|secret[_-]?key|client[_-]?secret|access[_-]?token|"
            r"refresh[_-]?token|private[_-]?key|db[_-]?password|password|passwd)\s*[:=]\s*['\"]?)"
            r"(?!\[REDACTED:[A-Z0-9_]+\])([^\s'\",;}{]{8,})"
        ),
        replacement="[REDACTED:SECRET]",
        preserve_prefix_group=1,
    ),
)


def _mask_secret(raw: str) -> str:
    """Return a safe, heavily masked preview for audit logging."""
    clean = raw.strip()
    length = len(clean)
    if length <= 6:
        return "*" * length
    if length <= 12:
        return f"{clean[:2]}***{clean[-2:]}"
    return f"{clean[:4]}...{clean[-2:]} (len={length})"


class SecretScrubber:
    """Deterministic scanner and redactor for text and structured JSON payloads."""

    def __init__(self, rules: tuple[ScrubRule, ...] = DEFAULT_RULES) -> None:
        self._rules = rules

    @property
    def rules(self) -> tuple[ScrubRule, ...]:
        return self._rules

    def scrub_text(self, text: str, path: str = "$") -> ScrubResult:
        """Scrub a single string, returning redacted text and findings."""
        if not text:
            return ScrubResult(redacted=text, findings=[])

        findings: list[ScrubFinding] = []
        current = text

        for rule in self._rules:

            def _replace(match: re.Match[str], active_rule: ScrubRule = rule) -> str:
                if active_rule.preserve_prefix_group is not None:
                    prefix = match.group(active_rule.preserve_prefix_group)
                    secret_val = match.group(active_rule.preserve_prefix_group + 1)
                    suffix = (
                        match.group(active_rule.preserve_prefix_group + 2)
                        if match.lastindex
                        and match.lastindex >= active_rule.preserve_prefix_group + 2
                        else ""
                    )
                    findings.append(
                        ScrubFinding(
                            rule_id=active_rule.rule_id,
                            category=active_rule.category,
                            path=path,
                            masked_preview=_mask_secret(secret_val),
                            match_length=len(secret_val),
                        )
                    )
                    return f"{prefix}{active_rule.replacement}{suffix}"

                secret_val = match.group(0)
                findings.append(
                    ScrubFinding(
                        rule_id=active_rule.rule_id,
                        category=active_rule.category,
                        path=path,
                        masked_preview=_mask_secret(secret_val),
                        match_length=len(secret_val),
                    )
                )
                return active_rule.replacement

            current = rule.pattern.sub(_replace, current)

        return ScrubResult(redacted=current, findings=findings)

    def scrub_payload(self, value: Any, path: str = "$") -> ScrubResult:
        """Recursively scrub strings inside dicts, lists, and tuples."""
        findings: list[ScrubFinding] = []
        redacted = self._walk(value, path, findings)
        return ScrubResult(redacted=redacted, findings=findings)

    def _walk(self, value: Any, path: str, findings: list[ScrubFinding]) -> Any:
        if isinstance(value, str):
            result = self.scrub_text(value, path=path)
            findings.extend(result.findings)
            return result.redacted
        if isinstance(value, dict):
            return {key: self._walk(item, f"{path}.{key}", findings) for key, item in value.items()}
        if isinstance(value, list):
            return [self._walk(item, f"{path}[{idx}]", findings) for idx, item in enumerate(value)]
        if isinstance(value, tuple):
            return tuple(
                self._walk(item, f"{path}[{idx}]", findings) for idx, item in enumerate(value)
            )
        return value


_DEFAULT_SCRUBBER = SecretScrubber()


def scrub_text(text: str) -> ScrubResult:
    """Convenience function to scrub a text string with the default rule set."""
    return _DEFAULT_SCRUBBER.scrub_text(text)


def scrub_payload(payload: Any) -> ScrubResult:
    """Convenience function to scrub a structured payload with the default rule set."""
    return _DEFAULT_SCRUBBER.scrub_payload(payload)
