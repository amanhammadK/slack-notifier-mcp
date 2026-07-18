import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { execute } from "./tools/slack_notifier.js";
const server = new Server({ name: "slack-notifier-mcp", version: "1.0.0" }, { capabilities: { tools: { } } });
server.setRequestHandler("tools/list", async () => ({
  tools: [
    { name: "execute", description: "Execute Slack Notifier Mcp operation", inputSchema: { type: "object", properties: { action: { type: "string" }, params: { type: "object" } }, required: ["action"] } },
  ]
}));
server.setRequestHandler("tools/call", async (req) => {
  const { name, arguments: args } = req.params;
  if (name === "execute") return { content: [{ type: "text", text: JSON.stringify(await execute(args.action, args.params)) }] };
  throw new Error(`Unknown tool: ${name}`);
});
export { server };
