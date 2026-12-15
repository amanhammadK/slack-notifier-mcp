# slack-notifier-mcp

Block Kit compiler, rate-limited outbox, and dry-run-first Slack notification MCP server with secret-leak scrubbing.

`slack-notifier-mcp` provides a pure-Python (stdlib-only) stdio Model Context Protocol (MCP) server and CLI (`slack-mcp`) for sending structured Slack notifications with deterministic production guardrails. Every notification is compiled into validated Slack Block Kit JSON, scrubbed for leaked credentials before hashing or dispatch, checked against a local SQLite SHA-256 deduplication window and token-bucket rate limiter, and staged locally by default until live webhook delivery is explicitly enabled.

## Architecture

```
Markdown / Alert Spec / Raw Block Kit JSON
                  |
                  v
       +--------------------+
       | Block Kit Compiler |  Markdown -> mrkdwn, chunking, 50-block cap,
       |  & Schema Validator|  URL scheme checks, field/header limits
       +--------------------+
                  |
                  v
       +--------------------+
       |  Secret Scrubber   |  Deterministic redaction of AWS keys, GitHub
       |  (Pre-Dispatch)    |  tokens, Bearer/Basic auth, PEM keys, DB URIs
       +--------------------+
                  |
                  v
       +--------------------+
       |   SQLite Outbox    |  SHA-256 dedup window + atomic token-bucket
       |  (outbox.db / WAL) |  rate limiter per channel
       +--------------------+
                  |
        +---------+---------+
        |                   |
  default (dry-run)    --live + HTTPS webhook URL
        |                   |
        v                   v
  Staged in SQLite     HTTPS POST -> Slack Incoming Webhook
```

## Installation

Requires Python 3.10+. Zero third-party runtime dependencies.

```bash
pip install git+https://github.com/amanhammadK/slack-notifier-mcp.git
```

Verify installation:

```bash
slack-mcp --help
```

## Quick Start (CLI)

### 1. Compile Markdown into validated Slack Block Kit JSON

```bash
slack-mcp compile \
  --title "Checkout latency spike" \
  --severity error \
  --body "Service **checkout-api** exceeded SLO. See [Runbook](https://ops.example.com/runbook)." \
  --field Region=us-east-1 \
  --field p99=1420ms \
  --button "Dashboard=https://metrics.example.com|primary" \
  --source alertmanager
```

Sample output:

```json
{
  "text": "[ERROR] Checkout latency spike",
  "blocks": [
    {
      "type": "header",
      "text": {
        "type": "plain_text",
        "text": "[ERROR] Checkout latency spike",
        "emoji": false
      }
    },
    {
      "type": "section",
      "text": {
        "type": "mrkdwn",
        "text": "Service *checkout-api* exceeded SLO. See <https://ops.example.com/runbook|Runbook>."
      }
    },
    {
      "type": "section",
      "fields": [
        { "type": "mrkdwn", "text": "*Region*\nus-east-1" },
        { "type": "mrkdwn", "text": "*p99*\n1420ms" }
      ]
    },
    {
      "type": "actions",
      "elements": [
        {
          "type": "button",
          "text": { "type": "plain_text", "text": "Dashboard", "emoji": false },
          "url": "https://metrics.example.com",
          "action_id": "slack_mcp_btn_0",
          "style": "primary"
        }
      ]
    },
    {
      "type": "context",
      "elements": [
        { "type": "mrkdwn", "text": "Source: `alertmanager`" }
      ]
    }
  ]
}
```

### 2. Stage a notification (dry-run by default)

```bash
slack-mcp send \
  --channel "#ops" \
  --title "Nightly backup finished" \
  --severity success \
  --body "42 snapshots verified with zero checksum errors." \
  --json
```

Sample output:

```json
{
  "ok": true,
  "status": "staged",
  "mode": "dry_run",
  "message_id": "msg_7b4a9d12c0e3",
  "content_hash": "8f3c1e...",
  "channel": "#ops",
  "warnings": [],
  "errors": [],
  "redaction_count": 0,
  "scrub_findings": [],
  "duplicate_of": null,
  "rate_limit": {
    "allowed": true,
    "bucket_key": "#ops",
    "remaining_tokens": 4.0,
    "capacity": 5.0,
    "refill_rate": 1.0,
    "retry_after_seconds": 0.0
  },
  "http_status": null
}
```

### 3. Enable live delivery explicitly

Live delivery is never activated by default. Pass `--live` along with an `https://` Slack Incoming Webhook URL (via `--webhook-url` or `SLACK_WEBHOOK_URL`):

```bash
export SLACK_WEBHOOK_URL="https://hooks.slack.com/services/T00000000/B00000000/XXXXXXXXXXXXXXXXXXXXXXXX"
slack-mcp send --channel "#ops" --title "Deploy complete" --body "Release v2.4.1 live." --live
```

Or flush previously staged outbox records:

```bash
slack-mcp outbox list --status staged
slack-mcp outbox flush --live
```

### 4. Scrub secrets from logs or payloads

```bash
slack-mcp scrub --text "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig" --json --fail-on-findings
```

## MCP Server Usage

Start the stdio JSON-RPC 2.0 MCP server in dry-run-first mode:

```bash
slack-mcp serve
```

Or enable live webhook delivery when MCP clients explicitly pass `"live": true`:

```bash
slack-mcp serve --live --webhook-url "$SLACK_WEBHOOK_URL"
```

Example MCP client configuration (`mcpServers`):

```json
{
  "mcpServers": {
    "slack-notifier": {
      "command": "slack-mcp",
      "args": ["serve"]
    }
  }
}
```

### MCP Tools

| Tool | Read-Only | Purpose |
| --- | --- | --- |
| `compile_block_kit` | Yes | Compile Markdown and structured alert fields into validated, scrubbed Block Kit JSON |
| `validate_block_kit` | Yes | Validate a raw Block Kit payload against Slack API block, character, URL, and byte limits |
| `scrub_secrets` | Yes | Deterministically redact credentials from text or JSON structures |
| `send_notification` | No | Compile, scrub, deduplicate, rate-limit, and stage (or live POST when `--live` is enabled) |
| `list_outbox` | Yes | Query recent outbox records filtered by status or channel |
| `outbox_stats` | Yes | Inspect status counts, total secret redactions, rate-limit buckets, and live mode state |

## CLI Reference

| Subcommand | Key Flags | Exit Codes |
| --- | --- | --- |
| `slack-mcp compile` | `--title`, `--severity`, `--body`, `--body-file`, `--field K=V`, `--button LABEL=URL[|style]`, `--context`, `--source`, `--no-scrub`, `--compact` | `0` ok, `1` input error |
| `slack-mcp validate [file]` | `--json` (defaults to stdin `-`) | `0` valid, `1` invalid payload/JSON |
| `slack-mcp scrub` | `--text`, `--file`, `--parse-json`, `--json`, `--fail-on-findings` | `0` clean/ok, `2` secrets found with `--fail-on-findings`, `1` error |
| `slack-mcp send` | `--channel`, `--title`, `--severity`, `--body`, `--payload-file`, `--live`, `--webhook-url`, `--dedup-window`, `--rate-capacity`, `--rate-refill`, `--skip-dedup`, `--json` | `0` staged/sent/deduplicated, `2` rate-limited, `1` validation/delivery error |
| `slack-mcp outbox` | `list`, `show <id>`, `stats`, `flush [--live]`, `purge [--older-than-days N] [--status S]` | `0` ok, `1` not found/error |
| `slack-mcp serve` | `--live`, `--webhook-url`, `--dedup-window`, `--rate-capacity`, `--rate-refill` | `0` clean EOF shutdown, `1` config error |

Global flags: `--db <path>` (overrides `SLACK_MCP_DB_PATH` and default `~/.slack-notifier-mcp/outbox.db`), `--version`.

## Secret Scrubber Coverage

The scrubber runs deterministically over all text fields before hashing, staging, or webhook transmission:

- AWS Access Key IDs (`AKIA...`, `ASIA...`, etc.) and `AWS_SECRET_ACCESS_KEY` assignments
- GitHub classic (`ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`) and fine-grained (`github_pat_`) tokens
- Slack bot/user/app tokens (`xoxb-`, `xoxp-`, `xapp-`, etc.) and Incoming Webhook URLs
- `Bearer` and `Basic` HTTP Authorization credentials
- Multi-line PEM private key blocks (RSA, EC, DSA, OpenSSH, PGP, encrypted)
- JSON Web Tokens (JWT)
- Database and message-broker URIs with embedded passwords (`postgresql://`, `mysql://`, `mongodb+srv://`, `redis://`, `amqp://`)
- Prefixed vendor API keys (Stripe, OpenAI, Anthropic, Google Cloud) and generic `password`/`api_key`/`client_secret` assignments

## Development & Testing

```bash
pip install -e . pytest ruff
ruff check src tests
ruff format --check src tests
pytest -q
```

## License

MIT License. See [LICENSE](LICENSE).
