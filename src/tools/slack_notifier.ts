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

interface SlackMessage {
  channel: string;
  text: string;
  threadTs?: string;
  iconEmoji?: string;
  username?: string;
}

interface SlackChannel {
  id: string;
  name: string;
  topic?: string;
  purpose?: string;
  memberCount?: number;
  isArchived?: boolean;
}

interface MessageAnalysis {
  sentiment: number;
  urgency: number;
  topics: string[];
  intent: "question" | "complaint" | "request" | "update" | "statement";
  escalationScore: number;
  keywords: string[];
}

const URGENCY_KEYWORDS: Record<string, number> = {
  urgent: 5, critical: 5, down: 4, outage: 5, blocked: 3, blocker: 4,
  asap: 4, immediately: 4, emergency: 5, p0: 5, p1: 4, p2: 3, p3: 2,
  broken: 3, failing: 3, error: 2, crash: 4, production: 3, sev1: 5,
  sev2: 4, deadline: 3, escalate: 4, hotfix: 4, regression: 3,
  outage: 5, degraded: 3, incident: 4, fire: 3,
};

const SENTIMENT_POSITIVE = [
  "thanks", "thank", "great", "awesome", "perfect", "excellent", "good",
  "love", "happy", "nice", "helpful", "resolved", "fixed", "working",
  "improved", "appreciate", "wonderful", "fantastic", "amazing", "stellar",
  "brilliant", "solved", "complete", "done", "successful", "approval",
];

const SENTIMENT_NEGATIVE = [
  "bad", "terrible", "awful", "horrible", "hate", "angry", "frustrated",
  "annoying", "broken", "wrong", "fail", "failure", "error", "problem",
  "issue", "bug", "crash", "unacceptable", "disappointed", "useless",
  "worst", "slow", "stuck", "pain", "suffering", "struggling", "furious",
  "outraged", "incompetent", "waste", "ridiculous",
];

const ESCALATION_KEYWORDS = [
  "manager", "legal", "lawyer", "sue", "lawsuit", "escalate",
  "supervisor", "ceo", "cto", "vp", "executive", "board",
  "report", "formal complaint", "hr", "human resources",
  "refund", "cancel", "termination", "breach", "violation",
];

const CHANNEL_ROUTING: Record<string, string[]> = {
  billing: ["invoice", "payment", "charge", "refund", "subscription", "plan", "price", "cost", "bill", "receipt", "upgrade", "downgrade"],
  security: ["security", "vulnerability", "breach", "hack", "password", "auth", "encrypt", "ssl", "tls", "penetration", "cve", "exploit", "phishing"],
  bugs: ["bug", "error", "crash", "broken", "issue", "defect", "regression", "fix", "failing", "exception", "unexpected"],
  support: ["help", "assist", "question", "how to", "guide", "docs", "documentation", "tutorial", "example"],
  ops: ["deploy", "release", "ci", "cd", "pipeline", "build", "infrastructure", "server", "downtime", "latency", "monitoring"],
  product: ["feature", "request", "enhancement", "improve", "suggest", "idea", "roadmap", "backlog", "priority"],
  sales: ["lead", "prospect", "demo", "trial", "convert", "pipeline", "deal", "opportunity", "close", "revenue"],
};

const TOPIC_PATTERNS: Record<string, RegExp> = {
  authentication: /(?:auth|login|sso|oauth|token|session|credential)/i,
  performance: /(?:slow|latency|speed|timeout|cache|optimize|bottleneck)/i,
  api: /(?:api|endpoint|rest|graphql|webhook|integration)/i,
  database: /(?:database|db|sql|query|migration|schema|table)/i,
  ui: /(?:ui|ux|design|layout|button|form|modal|page|screen|frontend)/i,
  devops: /(?:deploy|ci|cd|pipeline|docker|k8s|kubernetes|aws|gcp|azure)/i,
  security: /(?:security|auth|encrypt|ssl|vulnerability|cve|hack)/i,
  billing: /(?:billing|invoice|payment|charge|subscription|plan)/i,
  mobile: /(?:ios|android|mobile|app|responsive)/i,
  data: /(?:data|analytics|report|dashboard|metric|kpi|insight)/i,
};

function extractKeywords(text: string): string[] {
  const stopWords = new Set([
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "do", "does", "did", "will", "would", "could",
    "should", "may", "might", "shall", "can", "to", "of", "in", "for",
    "on", "with", "at", "by", "from", "as", "into", "through", "during",
    "before", "after", "above", "below", "between", "under", "again",
    "further", "then", "once", "here", "there", "when", "where", "why",
    "how", "all", "both", "each", "few", "more", "most", "other", "some",
    "such", "no", "nor", "not", "only", "own", "same", "so", "than",
    "too", "very", "just", "don", "now", "and", "but", "or", "if", "this",
    "that", "these", "those", "it", "its", "i", "me", "my", "we", "our",
    "you", "your", "he", "him", "his", "she", "her", "they", "them", "their",
  ]);
  return text
    .toLowerCase()
    .replace(/[^a-z0-9\s]/g, " ")
    .split(/\s+/)
    .filter((w) => w.length > 2 && !stopWords.has(w))
    .slice(0, 20);
}

function detectTopics(text: string): string[] {
  const topics: string[] = [];
  for (const [topic, pattern] of Object.entries(TOPIC_PATTERNS)) {
    if (pattern.test(text)) topics.push(topic);
  }
  return topics;
}

function analyzeSentiment(text: string): number {
  const lower = text.toLowerCase();
  let score = 0;
  let totalWords = 0;
  for (const word of SENTIMENT_POSITIVE) {
    if (lower.includes(word)) { score += 1; totalWords++; }
  }
  for (const word of SENTIMENT_NEGATIVE) {
    if (lower.includes(word)) { score -= 1; totalWords++; }
  }
  const exclamationCount = (text.match(/!/g) || []).length;
  const capsRatio = (text.replace(/[^A-Z]/g, "").length) / Math.max(text.replace(/[^a-zA-Z]/g, "").length, 1);
  if (exclamationCount > 2) score -= exclamationCount * 0.3;
  if (capsRatio > 0.5 && text.length > 10) score -= 2;
  return Math.max(-10, Math.min(10, score));
}

function detectIntent(text: string): MessageAnalysis["intent"] {
  const lower = text.toLowerCase();
  if (/\?|how do|what is|where can|could you|would you|can you please|can someone/i.test(text)) return "question";
  if (/complaint|unacceptable|disappointed|terrible|worst|furious|outraged|incompetent|waste|ridiculous/i.test(text)) return "complaint";
  if (/please|request|need|want|could we|can we|should we|let's|i'd like|i would like|requesting/i.test(text)) return "request";
  if (/fyi|update|status|report|noting|informing|just letting|heads up|note that/i.test(text)) return "update";
  return "statement";
}

function calculateUrgency(text: string): number {
  let score = 0;
  const lower = text.toLowerCase();
  for (const [keyword, weight] of Object.entries(URGENCY_KEYWORDS)) {
    if (lower.includes(keyword)) score += weight;
  }
  const capsRatio = (text.replace(/[^A-Z]/g, "").length) / Math.max(text.replace(/[^a-zA-Z]/g, "").length, 1);
  if (capsRatio > 0.6 && text.length > 5) score += 3;
  const exclamationCount = (text.match(/!/g) || []).length;
  if (exclamationCount >= 3) score += 2;
  const questionMarks = (text.match(/\?/g) || []).length;
  if (questionMarks >= 2) score += 1;
  return Math.min(score, 15);
}

function calculateEscalationScore(text: string): number {
  let score = 0;
  const lower = text.toLowerCase();
  for (const keyword of ESCALATION_KEYWORDS) {
    if (lower.includes(keyword)) score += 3;
  }
  const capsRatio = (text.replace(/[^A-Z]/g, "").length) / Math.max(text.replace(/[^a-zA-Z]/g, "").length, 1);
  if (capsRatio > 0.6 && text.length > 5) score += 4;
  const exclamationCount = (text.match(/!/g) || []).length;
  if (exclamationCount >= 3) score += 2;
  if (exclamationCount >= 5) score += 3;
  if (/(?:again|repeated|multiple times|keep|keeps|still|every day|every time)/i.test(text)) score += 2;
  return Math.min(score, 15);
}

function analyzeMessage(text: string): MessageAnalysis {
  return {
    sentiment: analyzeSentiment(text),
    urgency: calculateUrgency(text),
    topics: detectTopics(text),
    intent: detectIntent(text),
    escalationScore: calculateEscalationScore(text),
    keywords: extractKeywords(text),
  };
}

function resolveChannel(text: string, context?: string): string {
  const combined = `${text} ${context || ""}`.toLowerCase();
  let bestMatch = "general";
  let bestScore = 0;
  for (const [channel, keywords] of Object.entries(CHANNEL_ROUTING)) {
    let score = 0;
    for (const kw of keywords) {
      if (combined.includes(kw)) score++;
    }
    if (score > bestScore) { bestScore = score; bestMatch = channel; }
  }
  return bestMatch;
}

function formatMention(analysis: MessageAnalysis, context?: string): string {
  const mentions: string[] = [];
  if (analysis.urgency >= 8) mentions.push("<!channel>");
  else if (analysis.urgency >= 5) mentions.push("<!here>");
  if (analysis.escalationScore >= 6) mentions.push("<!channel>");
  if (context) {
    const userMatch = context.match(/@\w+/);
    if (userMatch) mentions.push(userMatch[0]);
  }
  return mentions.length > 0 ? mentions.join(" ") + " " : "";
}

function getEmoji(analysis: MessageAnalysis): string {
  if (analysis.urgency >= 8) return ":rotating_light:";
  if (analysis.urgency >= 5) return ":fire:";
  if (analysis.escalationScore >= 6) return ":warning:";
  if (analysis.sentiment <= -5) return ":red_circle:";
  if (analysis.sentiment <= -2) return ":yellow_circle:";
  if (analysis.sentiment >= 5) return ":white_check_mark:";
  if (analysis.intent === "question") return ":grey_question:";
  if (analysis.intent === "request") return ":handshake:";
  return ":speech_balloon:";
}

function categorizeMessage(text: string): string {
  const lower = text.toLowerCase();
  if (/\?|how|what|where|when|why|who/i.test(text)) return "question";
  if (/bug|error|crash|broken|issue|fail/i.test(lower)) return "bug_report";
  if (/feature|request|enhancement|improve|suggest/i.test(lower)) return "feature_request";
  if (/deploy|release|push|ship|go live/i.test(lower)) return "deployment";
  if (/security|vulnerability|breach|hack|phishing/i.test(lower)) return "security";
  if (/billing|invoice|payment|charge|refund/i.test(lower)) return "billing";
  if (/update|status|progress|complete|done/i.test(lower)) return "status_update";
  return "general";
}

function isResolved(messages: Array<{ text: string }>): boolean {
  const resolvePatterns = /(?:fixed|resolved|done|closed|completed|working|solved|verified|confirmed)/i;
  return messages.some((m) => resolvePatterns.test(m.text));
}

export async function smartSend(msg: SlackMessage, context?: string): Promise<any> {
  const c = getClient();
  const analysis = analyzeMessage(msg.text);
  const channelHint = resolveChannel(msg.text, context);
  const mention = formatMention(analysis, context);
  const emoji = getEmoji(analysis);
  const urgencyTag = analysis.urgency >= 8 ? "[CRITICAL] " : analysis.urgency >= 5 ? "[URGENT] " : "";
  const topicTag = analysis.topics.length > 0 ? `[${analysis.topics[0].toUpperCase()}] ` : "";
  const formattedText = `${mention}${emoji} ${urgencyTag}${topicTag}${msg.text}`;
  const targetChannel = msg.channel || `#${channelHint}`;
  const result = await c.chat.postMessage({
    channel: targetChannel,
    text: formattedText,
    thread_ts: msg.threadTs,
    icon_emoji: msg.iconEmoji || (analysis.urgency >= 5 ? "fire" : "speech_balloon"),
    username: msg.username,
  });
  return {
    ok: result.ok,
    ts: result.ts,
    channel: result.channel,
    analysis: {
      sentiment: analysis.sentiment,
      urgency: analysis.urgency,
      topics: analysis.topics,
      intent: analysis.intent,
      escalationScore: analysis.escalationScore,
      resolvedChannel: targetChannel,
    },
  };
}

export async function analyzeChannel(channelId: string, days = 7): Promise<any> {
  const c = getClient();
  const cutoff = Math.floor((Date.now() - days * 24 * 60 * 60 * 1000) / 1000);
  let allMessages: any[] = [];
  let cursor: string | undefined;
  do {
    const result = await c.conversations.history({
      channel: channelId,
      limit: 200,
      oldest: String(cutoff),
      cursor,
    });
    allMessages = allMessages.concat(result.messages || []);
    cursor = result.response_metadata?.next_cursor;
  } while (cursor);

  const analyses = allMessages.map((m) => ({ text: m.text || "", ts: m.ts, analysis: analyzeMessage(m.text || "") }));
  const sentimentTrend = analyses.map((a) => a.analysis.sentiment);
  const avgSentiment = sentimentTrend.length > 0 ? sentimentTrend.reduce((s, v) => s + v, 0) / sentimentTrend.length : 0;
  const urgentMessages = analyses.filter((a) => a.analysis.urgency >= 5);
  const escalatedMessages = analyses.filter((a) => a.analysis.escalationScore >= 6);
  const topicCounts: Record<string, number> = {};
  const intentCounts: Record<string, number> = {};
  for (const a of analyses) {
    for (const t of a.analysis.topics) topicCounts[t] = (topicCounts[t] || 0) + 1;
    intentCounts[a.analysis.intent] = (intentCounts[a.analysis.intent] || 0) + 1;
  }
  const topTopics = Object.entries(topicCounts)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 10);
  const recentSentiment = sentimentTrend.slice(-20);
  const olderSentiment = sentimentTrend.slice(0, 20);
  const recentAvg = recentSentiment.length > 0 ? recentSentiment.reduce((s, v) => s + v, 0) / recentSentiment.length : 0;
  const olderAvg = olderSentiment.length > 0 ? olderSentiment.reduce((s, v) => s + v, 0) / olderSentiment.length : 0;
  const sentimentDirection = recentAvg - olderAvg;
  const frustrationSignals = analyses.filter(
    (a) =>
      a.analysis.sentiment <= -3 ||
      a.analysis.escalationScore >= 4 ||
      /[A-Z]{5,}/.test(a.text) ||
      (a.text.match(/!/g) || []).length >= 3
  );
  return {
    period: `${days} days`,
    totalMessages: allMessages.length,
    sentiment: {
      average: Math.round(avgSentiment * 100) / 100,
      direction: sentimentDirection > 1 ? "improving" : sentimentDirection < -1 ? "declining" : "stable",
      directionScore: Math.round(sentimentDirection * 100) / 100,
    },
    urgency: {
      urgentCount: urgentMessages.length,
      escalatedCount: escalatedMessages.length,
      urgentPercentage: allMessages.length > 0 ? Math.round((urgentMessages.length / allMessages.length) * 100) : 0,
    },
    topics: topTopics.map(([topic, count]) => ({ topic, count })),
    intents: Object.entries(intentCounts).map(([intent, count]) => ({ intent, count })),
    frustrationSignals: frustrationSignals.length,
    messagesAnalyzed: analyses.length,
  };
}

export async function detectEscalation(channelId: string): Promise<any> {
  const c = getClient();
  let allMessages: any[] = [];
  let cursor: string | undefined;
  do {
    const result = await c.conversations.history({ channel: channelId, limit: 200, cursor });
    allMessages = allMessages.concat(result.messages || []);
    cursor = result.response_metadata?.next_cursor;
  } while (cursor && allMessages.length < 1000);

  const analyses = allMessages.map((m) => ({
    ts: m.ts,
    user: m.user,
    text: m.text || "",
    timestamp: m.ts ? new Date(parseFloat(m.ts) * 1000).toISOString() : null,
    analysis: analyzeMessage(m.text || ""),
  }));

  const escalated = analyses.filter((a) => a.analysis.escalationScore >= 4);
  const userEscalation: Record<string, number> = {};
  for (const msg of escalated) {
    userEscalation[msg.user] = (userEscalation[msg.user] || 0) + msg.analysis.escalationScore;
  }
  const repeatOffenders = Object.entries(userEscalation)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 10)
    .map(([user, score]) => ({ user, escalationScore: score }));

  const repeatedComplaintPatterns: Array<{ pattern: RegExp; description: string }> = [
    { pattern: /(?:again|repeated|multiple times|keep|keeps|still|every day|every time|third time|fourth time)/i, description: "Repeated complaint" },
    { pattern: /(?:not the first|this keeps|happening again|yet again|once more)/i, description: "Ongoing issue" },
    { pattern: /(?:manager|supervisor|escalate|legal|lawyer|refund|cancel)/i, description: "Escalation threat" },
    { pattern: /[A-Z]{5,}/, description: "Excessive caps usage" },
    { pattern: /!{3,}/, description: "Multiple exclamation marks" },
  ];

  const flaggedConversations: Array<{ pattern: string; messages: typeof analyses }> = [];
  for (const { pattern, description } of repeatedComplaintPatterns) {
    const matching = analyses.filter((a) => pattern.test(a.text));
    if (matching.length > 0) {
      flaggedConversations.push({ pattern: description, messages: matching.slice(0, 5) });
    }
  }

  return {
    totalMessages: allMessages.length,
    escalatedCount: escalated.length,
    escalationPercentage: allMessages.length > 0 ? Math.round((escalated.length / allMessages.length) * 100) : 0,
    topEscalatedUsers: repeatOffenders,
    flaggedConversations,
    highRiskMessages: analyses
      .filter((a) => a.analysis.escalationScore >= 7)
      .slice(0, 10)
      .map((a) => ({
        ts: a.ts,
        user: a.user,
        text: a.text.substring(0, 200),
        escalationScore: a.analysis.escalationScore,
        sentiment: a.analysis.sentiment,
        timestamp: a.timestamp,
      })),
  };
}

export async function generateReport(channelId: string, period = "7d"): Promise<any> {
  const days = period.endsWith("d") ? parseInt(period) : period.endsWith("w") ? parseInt(period) * 7 : 7;
  const c = getClient();
  const cutoff = Math.floor((Date.now() - days * 24 * 60 * 60 * 1000) / 1000);
  let allMessages: any[] = [];
  let cursor: string | undefined;
  do {
    const result = await c.conversations.history({ channel: channelId, limit: 200, oldest: String(cutoff), cursor });
    allMessages = allMessages.concat(result.messages || []);
    cursor = result.response_metadata?.next_cursor;
  } while (cursor);

  const analyses = allMessages.map((m) => ({
    ts: m.ts,
    user: m.user,
    text: m.text || "",
    timestamp: m.ts ? new Date(parseFloat(m.ts) * 1000).toISOString() : null,
    analysis: analyzeMessage(m.text || ""),
    category: categorizeMessage(m.text || ""),
  }));

  const categoryBreakdown: Record<string, number> = {};
  const sentimentByCategory: Record<string, number[]> = {};
  const resolvedByCategory: Record<string, { total: number; resolved: number }> = {};
  for (const a of analyses) {
    categoryBreakdown[a.category] = (categoryBreakdown[a.category] || 0) + 1;
    if (!sentimentByCategory[a.category]) sentimentByCategory[a.category] = [];
    sentimentByCategory[a.category].push(a.analysis.sentiment);
    if (!resolvedByCategory[a.category]) resolvedByCategory[a.category] = { total: 0, resolved: 0 };
    resolvedByCategory[a.category].total++;
  }
  for (const [cat, data] of Object.entries(resolvedByCategory)) {
    const catMessages = analyses.filter((a) => a.category === cat);
    data.resolved = catMessages.length > 0 && isResolved(catMessages) ? 1 : 0;
  }

  const sentimentByCategorySummary: Record<string, { avg: number }> = {};
  for (const [cat, scores] of Object.entries(sentimentByCategory)) {
    sentimentByCategorySummary[cat] = {
      avg: scores.length > 0 ? Math.round((scores.reduce((s, v) => s + v, 0) / scores.length) * 100) / 100 : 0,
    };
  }

  const userActivity: Record<string, number> = {};
  for (const a of analyses) userActivity[a.user || "unknown"] = (userActivity[a.user || "unknown"] || 0) + 1;
  const topContributors = Object.entries(userActivity)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 10)
    .map(([user, count]) => ({ user, messageCount: count }));

  const allSentiments = analyses.map((a) => a.analysis.sentiment);
  const overallSentiment = allSentiments.length > 0 ? allSentiments.reduce((s, v) => s + v, 0) / allSentiments.length : 0;

  return {
    period,
    summary: {
      totalMessages: allMessages.length,
      uniqueContributors: Object.keys(userActivity).length,
      overallSentiment: Math.round(overallSentiment * 100) / 100,
      overallSentimentLabel: overallSentiment > 2 ? "Positive" : overallSentiment < -2 ? "Negative" : "Neutral",
    },
    categories: Object.entries(categoryBreakdown).map(([category, count]) => ({
      category,
      count,
      percentage: Math.round((count / Math.max(allMessages.length, 1)) * 100),
      avgSentiment: sentimentByCategorySummary[category]?.avg || 0,
    })),
    topContributors,
    urgentMessages: analyses.filter((a) => a.analysis.urgency >= 5).length,
    escalatedMessages: analyses.filter((a) => a.analysis.escalationScore >= 6).length,
    topicDistribution: Object.entries(
      analyses.reduce((acc: Record<string, number>, a) => {
        for (const t of a.analysis.topics) acc[t] = (acc[t] || 0) + 1;
        return acc;
      }, {})
    )
      .sort((a, b) => b[1] - a[1])
      .slice(0, 10)
      .map(([topic, count]) => ({ topic, count })),
  };
}

export async function routeMessage(text: string): Promise<any> {
  const analysis = analyzeMessage(text);
  const channelHint = resolveChannel(text);
  const suggestedChannel = `#${channelHint}`;
  const intent = analysis.intent;
  const sentimentLabel = analysis.sentiment > 3 ? "positive" : analysis.sentiment < -3 ? "negative" : "neutral";
  const urgencyLabel = analysis.urgency >= 8 ? "critical" : analysis.urgency >= 5 ? "high" : analysis.urgency >= 3 ? "medium" : "low";
  const suggestedAction =
    intent === "question"
      ? `Route to support team in ${suggestedChannel}`
      : intent === "complaint"
      ? `Escalate to ${analysis.escalationScore >= 6 ? "management" : "team lead"} in ${suggestedChannel}`
      : intent === "request"
      ? `Forward to product team in ${suggestedChannel}`
      : intent === "update"
      ? `Post as status update in ${suggestedChannel}`
      : `Post in ${suggestedChannel}`;

  return {
    classification: {
      intent,
      sentiment: sentimentLabel,
      sentimentScore: analysis.sentiment,
      urgency: urgencyLabel,
      urgencyScore: analysis.urgency,
      topics: analysis.topics,
      keywords: analysis.keywords,
      escalationRisk: analysis.escalationScore >= 6 ? "high" : analysis.escalationScore >= 3 ? "medium" : "low",
      escalationScore: analysis.escalationScore,
    },
    routing: {
      suggestedChannel,
      suggestedAction,
      requiresAttention: analysis.urgency >= 5 || analysis.escalationScore >= 6,
      suggestedResponseTime:
        analysis.urgency >= 8 ? "immediate" : analysis.urgency >= 5 ? "within 1 hour" : analysis.urgency >= 3 ? "within 24 hours" : "within 48 hours",
    },
  };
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

export async function sendMessage(msg: SlackMessage): Promise<any> {
  return smartSend(msg);
}
