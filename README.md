# Slack Notifier MCP

A Model Context Protocol server that lets AI agents and automation tools talk to Slack for real - send messages, create channels, react with emojis, and pull conversation history, all through typed MCP tools.

Built on the official @slack/web-api SDK. No webhooks, no bolt apps - just clean, authenticated API calls.

## Why this exists

Most Slack bots are hardcoded notification scripts. This server exposes Slack as a tool surface so any MCP-compatible client (Claude Desktop, custom agents, CI pipelines) can drive Slack conversationally.

## Install

npm install

## Configure

Copy .env.example to .env and set:

SLACK_BOT_TOKEN=xoxb-your-bot-token
SLACK_SIGNING_SECRET=your-signing-secret
PORT=8080

The bot token needs these OAuth scopes:
- chat:write - send messages
- channels:read, channels:history - list and read channels
- channels:manage - create channels
- reactions:write - react to messages

## Run

npm run build
npm start

The server exposes an SSE endpoint at http://localhost:8080/sse.

## Tools

| Tool | Purpose |
|------|---------|
| send_message | Post a message to a channel or thread |
| list_channels | List workspace channels with member counts |
| get_channel_history | Pull recent messages from a channel |
| create_channel | Create a public channel |
| react_to_message | Add an emoji reaction to a message |
| verify | Validate the bot token is active |

## Example

{ tool: send_message, arguments: { channel: C123ABC, text: Deployment finished, threadTs: 1670000000.000100 } }

## Test

npm test

Tests run against a mocked @slack/web-api client, so no real workspace is needed.
