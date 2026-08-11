# slack-notifier-mcp

MCP server for Slack messaging with channel management

## Quick Start

```bash
npm install
cp .env.example .env
# Edit .env with your credentials
npm run dev
```

## Environment Variables

| Variable | Required |
|----------|----------|
| `SLACK_BOT_TOKEN` | Required |

Copy `.env.example` to `.env` and fill in values.


## Tools

- **send_message** — Send a message to a Slack channel
- **list_channels** — List available channels
- **get_channel_history** — Get recent messages from a channel

## Docker

```bash
docker build -t slack-notifier-mcp .
docker run -p 8080:8080 --env-file .env slack-notifier-mcp
```

## Health Check

```bash
curl http://localhost:8080/health
```

## API

Connect via MCP protocol:
- **SSE endpoint:** `http://localhost:8080/sse`
- **Message endpoint:** `http://localhost:8080/message`

## License

MIT
