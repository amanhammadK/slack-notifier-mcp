import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { z } from "zod";
import {
  sendMessage, listChannels, getChannelHistory,
  createChannel, reactToMessage, verifyConnection
} from "./tools/slack_notifier.js";

const server = new Server(
  { name: "slack-notifier-mcp", version: "1.0.0" },
  { capabilities: { tools: {} } }
);

const SendMessageSchema = z.object({
  channel: z.string().describe("Channel ID or name (e.g. C12345 or #general)"),
  text: z.string().describe("Message text to send"),
  threadTs: z.string().optional().describe("Parent timestamp to reply in thread"),
  iconEmoji: z.string().optional().describe("Emoji override for bot icon"),
  username: z.string().optional().describe("Username override for bot name"),
});

const ListChannelsSchema = z.object({
  limit: z.number().min(1).max(200).default(100).describe("Max channels to return"),
  cursor: z.string().optional().describe("Pagination cursor from previous response"),
});

const ChannelHistorySchema = z.object({
  channelId: z.string().describe("Channel ID to fetch history from"),
  limit: z.number().min(1).max(100).default(10).describe("Number of messages to return"),
});

const CreateChannelSchema = z.object({
  name: z.string().min(1).max(80).describe("Channel name (lowercase, no spaces)"),
  isPrivate: z.boolean().default(false).describe("Create as private channel"),
});

const ReactSchema = z.object({
  channelId: z.string().describe("Channel ID"),
  timestamp: z.string().describe("Message timestamp (ts) to react to"),
  reaction: z.string().describe("Emoji reaction name (without colons, e.g. 'thumbsup')"),
});

server.setRequestHandler("tools/list", async () => ({
  tools: [
    {
      name: "send_message",
      description: "Send a message to a Slack channel",
      inputSchema: { type: "object", properties: { channel: { type: "string" }, text: { type: "string" }, threadTs: { type: "string" }, iconEmoji: { type: "string" }, username: { type: "string" } }, required: ["channel", "text"] },
    },
    {
      name: "list_channels",
      description: "List public Slack channels",
      inputSchema: { type: "object", properties: { limit: { type: "number" }, cursor: { type: "string" } } },
    },
    {
      name: "get_channel_history",
      description: "Get recent messages from a channel",
      inputSchema: { type: "object", properties: { channelId: { type: "string" }, limit: { type: "number" } }, required: ["channelId"] },
    },
    {
      name: "create_channel",
      description: "Create a new Slack channel",
      inputSchema: { type: "object", properties: { name: { type: "string" }, isPrivate: { type: "boolean" } }, required: ["name"] },
    },
    {
      name: "react_to_message",
      description: "Add an emoji reaction to a message",
      inputSchema: { type: "object", properties: { channelId: { type: "string" }, timestamp: { type: "string" }, reaction: { type: "string" } }, required: ["channelId", "timestamp", "reaction"] },
    },
    {
      name: "verify",
      description: "Verify Slack connection and authentication",
      inputSchema: { type: "object", properties: {} },
    },
  ]
}));

server.setRequestHandler("tools/call", async (req) => {
  const { name, arguments: args } = req.params;
  switch (name) {
    case "send_message": {
      const { channel, text, threadTs, iconEmoji, username } = SendMessageSchema.parse(args);
      return { content: [{ type: "text", text: JSON.stringify(await sendMessage({ channel, text, threadTs, iconEmoji, username })) }] };
    }
    case "list_channels": {
      const { limit, cursor } = ListChannelsSchema.parse(args);
      return { content: [{ type: "text", text: JSON.stringify(await listChannels(limit, cursor)) }] };
    }
    case "get_channel_history": {
      const { channelId, limit } = ChannelHistorySchema.parse(args);
      return { content: [{ type: "text", text: JSON.stringify(await getChannelHistory(channelId, limit)) }] };
    }
    case "create_channel": {
      const { name, isPrivate } = CreateChannelSchema.parse(args);
      return { content: [{ type: "text", text: JSON.stringify(await createChannel(name, isPrivate)) }] };
    }
    case "react_to_message": {
      const { channelId, timestamp, reaction } = ReactSchema.parse(args);
      return { content: [{ type: "text", text: JSON.stringify(await reactToMessage(channelId, timestamp, reaction)) }] };
    }
    case "verify": {
      return { content: [{ type: "text", text: JSON.stringify(await verifyConnection()) }] };
    }
    default:
      throw new Error(`Unknown tool: ${name}`);
  }
});

export { server };