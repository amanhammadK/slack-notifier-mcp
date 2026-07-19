import { describe, it, expect, vi } from "vitest";
import { WebClient } from "@slack/web-api";
import { sendMessage, listChannels, reactToMessage } from "../src/tools/slack.js";

describe("slack tools", () => {
  it("sendMessage posts to chat.postMessage", async () => {
    const postMessage = vi.fn(async () => ({ ok: true, ts: "123.45", channel: "C1" }));
    vi.doMock("@slack/web-api", () => ({
      WebClient: class { chat = { postMessage }; reactions = { add: vi.fn() }; conversations = { list: vi.fn() }; auth = { test: vi.fn() }; },
    }));
    const res = await sendMessage("C1", "hi");
    expect(res.ok).toBe(true);
    expect(postMessage.mock.calls[0][0]).toMatchObject({ channel: "C1", text: "hi" });
  });

  it("sendMessage rejects without token", async () => {
    const tok = process.env.SLACK_BOT_TOKEN;
    delete process.env.SLACK_BOT_TOKEN;
    await expect(sendMessage("C1", "hi")).rejects.toThrow(/SLACK_BOT_TOKEN/);
    if (tok) process.env.SLACK_BOT_TOKEN = tok;
  });

  it("listChannels calls conversations.list", async () => {
    const list = vi.fn(async () => ({ channels: [{ id: "C1", name: "general", num_members: 3 }] }));
    vi.doMock("@slack/web-api", () => ({
      WebClient: class { conversations = { list }; chat = { postMessage: vi.fn() }; reactions = { add: vi.fn() }; auth = { test: vi.fn() }; },
    }));
    const res = await listChannels();
    expect(res[0]).toMatchObject({ id: "C1", name: "general" });
  });

  it("reactToMessage calls reactions.add", async () => {
    const add = vi.fn(async () => ({ ok: true }));
    vi.doMock("@slack/web-api", () => ({
      WebClient: class { reactions = { add }; chat = { postMessage: vi.fn() }; conversations = { list: vi.fn() }; auth = { test: vi.fn() }; },
    }));
    const res = await reactToMessage("C1", "123.45", "thumbsup");
    expect(res.ok).toBe(true);
    expect(add.mock.calls[0][0]).toMatchObject({ channel: "C1", timestamp: "123.45", name: "thumbsup" });
  });
});
