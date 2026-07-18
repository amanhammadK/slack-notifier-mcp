import { WebClient } from "@slack/web-api";

let client: WebClient | null = null;

function getClient(): WebClient {
  if (!client) {
    const token = process.env.SLACK_BOT_TOKEN;
    if (!token) throw new Error("SLACK_BOT_TOKEN environment variable is required");
    client = new WebClient(token);
  }
  return client;
}

export interface SlackMessage {
  channel: string;
  text: string;
  threadTs?: string;
  iconEmoji?: string;
  username?: string;
}

export interface SlackChannel {
  id: string;
  name: string;
  topic?: string;
  purpose?: string;
  memberCount?: number;
  isArchived?: boolean;
}

export async function sendMessage(msg: SlackMessage): Promise<any> {
  const c = getClient();
  const result = await c.chat.postMessage({
    channel: msg.channel,
    text: msg.text,
    thread_ts: msg.threadTs,
    icon_emoji: msg.iconEmoji,
    username: msg.username,
  });
  return { ok: result.ok, ts: result.ts, channel: result.channel };
}

export async function listChannels(limit = 100, cursor?: string): Promise<{ channels: SlackChannel[]; nextCursor?: string }> {
  const c = getClient();
  const result = await c.conversations.list({
    types: "public_channel",
    exclude_archived: true,
    limit,
    cursor,
  });
  const channels: SlackChannel[] = (result.channels || []).map((ch: any) => ({
    id: ch.id!,
    name: ch.name!,
    topic: ch.topic?.value,
    purpose: ch.purpose?.value,
    memberCount: ch.num_members,
    isArchived: ch.is_archived,
  }));
  return { channels, nextCursor: result.response_metadata?.next_cursor };
}

export async function getChannelHistory(channelId: string, limit = 10): Promise<any[]> {
  const c = getClient();
  const result = await c.conversations.history({ channel: channelId, limit });
  return (result.messages || []).map((msg: any) => ({
    ts: msg.ts,
    user: msg.user,
    text: msg.text,
    threadTs: msg.thread_ts,
    reactions: msg.reactions,
    timestamp: msg.ts ? new Date(parseFloat(msg.ts) * 1000).toISOString() : null,
  }));
}

export async function createChannel(name: string, isPrivate = false): Promise<SlackChannel> {
  const c = getClient();
  const result = isPrivate
    ? await c.conversations.create({ name, is_private: true })
    : await c.conversations.create({ name });
  return { id: result.channel!.id!, name: result.channel!.name! };
}

export async function reactToMessage(channelId: string, timestamp: string, reaction: string): Promise<boolean> {
  const c = getClient();
  const result = await c.reactions.add({ channel: channelId, timestamp, name: reaction });
  return result.ok;
}

export async function verifyConnection(): Promise<{ ok: boolean; team?: string; user?: string }> {
  const c = getClient();
  const result = await c.auth.test();
  return { ok: result.ok, team: result.team, user: result.user };
}