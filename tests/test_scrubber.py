"""Tests for deterministic secret-leak scrubbing."""

from __future__ import annotations

from slack_mcp.scrubber import SecretScrubber, scrub_payload, scrub_text


def test_scrubs_aws_github_bearer_and_pem_secrets() -> None:
    aws_key = "AKIA" + "IOSFODNN7EXAMPLE"
    gh_token = "ghp_" + "A1B2C3D4E5F6G7H8I9J0K1L2M3N4O5P6Q7R8"
    bearer = "Bearer " + "eyJhbGciOiJIUzI1NiJ9.payload123456.sig987654"
    pem_block = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEpAIBAAKCAQEAtestkeymaterial1234567890\n"
        "-----END RSA PRIVATE KEY-----"
    )
    sample = f"aws={aws_key}\ngithub={gh_token}\nauth: {bearer}\n{pem_block}\n"

    result = scrub_text(sample)

    assert result.has_secrets
    assert result.redaction_count == 4
    assert aws_key not in result.redacted
    assert gh_token not in result.redacted
    assert "sig987654" not in result.redacted
    assert "MIIEpAIBAAKCAQEAtestkeymaterial1234567890" not in result.redacted
    assert "[REDACTED:AWS_ACCESS_KEY]" in result.redacted
    assert "[REDACTED:GITHUB_TOKEN]" in result.redacted
    assert "Bearer [REDACTED:BEARER_TOKEN]" in result.redacted
    assert "[REDACTED:PEM_PRIVATE_KEY]" in result.redacted

    # Findings must never leak raw secret strings
    for finding in result.findings:
        assert aws_key not in finding.masked_preview
        assert gh_token not in finding.masked_preview


def test_scrubs_slack_tokens_webhooks_and_db_urls() -> None:
    slack_token = "xoxb-" + "123456789012-123456789012-AbCdEfGhIjKlMnOpQrStUvWx"
    webhook = "https://hooks.slack.com/services/T01234567/B89ABCDEF/0123456789abcdefGHIJKL"
    db_uri = "postgresql://admin:SuperSecretPass99@db.internal.example:5432/prod"

    text = f"token={slack_token} hook={webhook} db={db_uri}"
    result = scrub_text(text)

    assert result.redaction_count == 3
    assert "[REDACTED:SLACK_TOKEN]" in result.redacted
    assert "[REDACTED:SLACK_WEBHOOK_URL]" in result.redacted
    assert (
        "postgresql://admin:[REDACTED:DB_PASSWORD]@db.internal.example:5432/prod" in result.redacted
    )
    assert "SuperSecretPass99" not in result.redacted


def test_scrubs_nested_block_kit_payload_recursively() -> None:
    gh_pat = "github_pat_" + "11ABCDEFG0123456789_abcdefghijklmnopqrstuvwx"
    payload = {
        "text": f"Deploy failed with {gh_pat}",
        "blocks": [
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "api_key=super_secret_token_987654"},
            }
        ],
    }

    result = scrub_payload(payload)

    assert result.redaction_count == 2
    assert gh_pat not in result.redacted["text"]
    assert "[REDACTED:GITHUB_TOKEN]" in result.redacted["text"]
    assert "super_secret_token_987654" not in result.redacted["blocks"][0]["text"]["text"]
    assert result.findings[0].path == "$.text"
    assert result.findings[1].path == "$.blocks[0].text.text"


def test_benign_text_passes_unmodified() -> None:
    scrubber = SecretScrubber()
    benign = "Release v2.4.1 deployed to us-east-1 with 0 errors and p99=42ms."
    result = scrubber.scrub_text(benign)

    assert not result.has_secrets
    assert result.redaction_count == 0
    assert result.redacted == benign
