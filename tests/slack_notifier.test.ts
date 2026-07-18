import { vi, describe, it, expect, beforeEach } from "vitest";

vi.mock("@slack/web-api", () => {
  const mockPostMessage = vi.fn().mockResolvedValue({ ok: true, ts: "12345.6789", channel: "C123" });
  const mockList = vi.fn().mockResolvedValue({
    ok: true,
    channels: [{ id: "C1", name: "general", topic: { value: "General chat" }, purpose: { value: "Company-wide" }, num_members: 42, is_archived: false }],
    response_metadata: { next_cursor: "" },
  });
  const mockHistory = vi.fn().mockResolvedValue({
    ok: true,
    messages: [{ ts: "12345.0001", user: "U1", text: "Hello" }],
  });
  const mockCreate = vi.fn().mockResolvedValue({ ok: true, channel: { id: "Cnew", name: "new-channel" } });
  const mockReactionsAdd = vi.fn().mockResolvedValue({ ok: true });
  const mockAuthTest = vi.fn().mockResolvedValue({ ok: true, team: "Test Team", user: "botuser" });

  return {
    WebClient: vi.fn(() => ({
      chat: { postMessage: mockPostMessage },
      conversations: { list: mockList, history: mockHistory, create: mockCreate },
      reactions: { add: mockReactionsAdd },
      auth: { test: mockAuthTest },
    })),
  };
});

describe("Slack Notifier MCP", () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it("sends a message successfully", async () => {
    const { sendMessage } = await import("../src/tools/slack_notifier.js");
    const result = await sendMessage({ channel: "#general", text: "Hello from MCP" });
    expect(result.ok).toBe(true);
    expect(result.ts).toBe("12345.6789");
    expect(result.channel).toBe("C123");
  });

  it("lists channels with pagination", async () => {
    const { listChannels } = await import("../src/tools/slack_notifier.js");
    const result = await listChannels(50);
    expect(result.channels).toHaveLength(1);
    expect(result.channels[0].name).toBe("general");
    expect(result.channels[0].memberCount).toBe(42);
  });

  it("gets channel history", async () => {
    const { getChannelHistory } = await import("../src/tools/slack_notifier.js");
    const messages = await getChannelHistory("C123", 5);
    expect(messages).toHaveLength(1);
    expect(messages[0].text).toBe("Hello");
  });

  it("creates a channel", async () => {
    const { createChannel } = await import("../src/tools/slack_notifier.js");
    const channel = await createChannel("new-channel");
    expect(channel.id).toBe("Cnew");
    expect(channel.name).toBe("new-channel");
  });

  it("adds a reaction", async () => {
    const { reactToMessage } = await import("../src/tools/slack_notifier.js");
    const ok = await reactToMessage("C123", "12345.0001", "thumbsup");
    expect(ok).toBe(true);
  });

  it("verifies connection", async () => {
    const { verifyConnection } = await import("../src/tools/slack_notifier.js");
    const result = await verifyConnection();
    expect(result.ok).toBe(true);
    expect(result.team).toBe("Test Team");
  });

  it("throws without SLACK_BOT_TOKEN", async () => {
    const orig = process.env.SLACK_BOT_TOKEN;
    delete process.env.SLACK_BOT_TOKEN;
    const { sendMessage } = await import("../src/tools/slack_notifier.js");
    await expect(sendMessage({ channel: "C1", text: "x" })).rejects.toThrow("SLACK_BOT_TOKEN");
    if (orig) process.env.SLACK_BOT_TOKEN = orig;
  });
});