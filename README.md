# Slack Notifier MCP

A production-ready **Model Context Protocol (MCP) server** for Slack integration. Send messages, manage channels, fetch history, and react — all through a standardized MCP interface.

## Why This Exists

Most AI agents can't talk to Slack without brittle custom code. This MCP server gives any MCP-compatible agent (Claude, Copilot, custom LLM apps) full Slack access through 6 clean tools.

## Features

- **5 Slack Operations**: Send messages, list channels, get history, create channels, add reactions
- **Connection Verification**: Built-in `verify` tool for debugging auth
- **Type-Safe**: Full Zod validation on all inputs
- **Thread Support**: Reply in threads with `threadTs`
- **Pagination**: Cursor-based channel listing for large workspaces
- **Dockerized**: Multi-stage build, 1 command to deploy

## Quickstart

```bash
# 1. Set up Slack app
# Go to https://api.slack.com/apps -> Create New App
# Add Bot Token Scopes: chat:write, channels:read, channels:history, channels:manage, reactions:write

# 2. Install & run
npm install
export SLACK_BOT_TOKEN=xoxb-your-token-here
npm run dev

# 3. Test the connection
curl -X POST http://localhost:8080/message -H "Content-Type: application/json" -d '{}'
```

## MCP Tools

| Tool | Description | Required Args |
|------|-------------|---------------|
| `send_message` | Send message to a channel | `channel`, `text` |
| `list_channels` | List public channels (paginated) | — |
| `get_channel_history` | Get recent messages | `channelId` |
| `create_channel` | Create a new channel | `name` |
| `react_to_message` | Add emoji reaction | `channelId`, `timestamp`, `reaction` |
| `verify` | Test Slack connection | — |

## Examples

```bash
# Send a message
curl http://localhost:8080/sse

# List channels (via direct API)
curl -X POST http://localhost:8080/message \
  -H "Content-Type: application/json" \
  -d '{"method": "tools/call", "params": {"name": "list_channels", "arguments": {"limit": 10}}}'
```

## Slack App Setup

1. Go to https://api.slack.com/apps → **Create New App**
2. Choose **From scratch**, name it, pick your workspace
3. Navigate to **OAuth & Permissions**
4. Add these **Bot Token Scopes**:
   - `chat:write` — Send messages
   - `channels:read` — List channels
   - `channels:history` — View message history
   - `channels:manage` — Create channels
   - `reactions:write` — Add reactions
5. **Install to Workspace**, copy the **Bot User OAuth Token**
6. Set as `SLACK_BOT_TOKEN` environment variable

## Architecture

```
┌─────────────┐     SSE      ┌──────────────────┐     HTTP      ┌─────────────┐
│  AI Agent   │◄───────────►│  MCP Server      │◄────────────►│  Slack API  │
│  (Claude)   │             │  (Express + SDK)  │              │  web-api    │
└─────────────┘             └──────────────────┘              └─────────────┘
```

## Deployment

```bash
docker build -t slack-notifier-mcp .
docker run -e SLACK_BOT_TOKEN=xoxb-... -p 8080:8080 slack-notifier-mcp
```

## Pricing (for resale)

This MCP server is part of the **NxM Mastermind Ecosystem** — a distributed marketplace of AI-ready micro-services. License under MIT for self-hosting, or contact for white-label / managed hosting options.

## License

MIT © NxM Mastermind Ecosystem