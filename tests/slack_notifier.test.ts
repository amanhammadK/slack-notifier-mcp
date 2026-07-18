import { describe, it, expect } from "vitest";
import { execute } from "../src/tools/slack_notifier.js";
describe("Slack Notifier Mcp", () => {
  it("should execute successfully", async () => {
    const result = await execute("test", {});
    expect(result).toHaveProperty("status", "completed");
    expect(result).toHaveProperty("action", "test");
  });
});
