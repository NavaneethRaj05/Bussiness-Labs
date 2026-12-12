import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { GeminiStructuredClient } from "./gemini.js";
import { getConfig } from "./config.js";
import { initInboxDb, redactPII } from "./db.js";
import { PROMPT_VERSIONS } from "./drafting/prompts.js";
import { listAllAutonomyStates, setCategoryAutonomyEnabled } from "./feedback/autonomy.js";
import { InboxStore } from "./feedback/store.js";
import { KnowledgeBrainClient } from "./knowledge-client/client.js";
import { processEmailThroughPipeline } from "./pipeline.js";
import type { CustomerEmail, EmailCategory } from "./types.js";

const here = path.dirname(fileURLToPath(import.meta.url));
const config = getConfig();
const db = initInboxDb(config.dbPath);
const store = new InboxStore(db, config.autonomyThreshold);
const kbClient = new KnowledgeBrainClient(config.knowledgeBrainUrl, config.knowledgeApiKey);
const llm = new GeminiStructuredClient(config);

const seedPath = path.resolve(here, "../data/emails.json");
if (fs.existsSync(seedPath)) {
  const seedEmails = JSON.parse(fs.readFileSync(seedPath, "utf-8")) as CustomerEmail[];
  store.seedEmails(seedEmails);
}

function sendJson(res: http.ServerResponse, status: number, payload: unknown): void {
  res.writeHead(status, {
    "Content-Type": "application/json",
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
  });
  res.end(JSON.stringify(payload));
}

async function readBody(req: http.IncomingMessage): Promise<Record<string, unknown>> {
  const chunks: Buffer[] = [];
  for await (const chunk of req) {
    chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
  }
  const raw = Buffer.concat(chunks).toString("utf-8").trim();
  if (!raw) return {};
  return JSON.parse(raw) as Record<string, unknown>;
}

const server = http.createServer(async (req, res) => {
  const method = req.method ?? "GET";
  const url = new URL(req.url ?? "/", `http://127.0.0.1:${config.port}`);

  if (method === "OPTIONS") {
    res.writeHead(204, {
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
      "Access-Control-Allow-Headers": "Content-Type",
    });
    res.end();
    return;
  }

  try {
    if (method === "GET" && (url.pathname === "/" || url.pathname === "/ui")) {
      const htmlPath = path.resolve(here, "public/index.html");
      res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
      res.end(fs.readFileSync(htmlPath, "utf-8"));
      return;
    }

    if (method === "GET" && url.pathname === "/health") {
      const kbHealth = await kbClient.checkHealth();
      sendJson(res, 200, {
        status: "ok",
        service: "inbox-agent",
        gemini_configured: llm.isLiveConfigured,
        knowledge_brain: kbHealth,
        active_prompt_version: store.getActivePromptVersion(),
        simulated_send: config.simulateEmailSend,
      });
      return;
    }

    if (method === "GET" && url.pathname === "/api/emails") {
      sendJson(res, 200, {
        emails: store.listEmails(),
        autonomy: listAllAutonomyStates(db),
        active_prompt_version: store.getActivePromptVersion(),
        prompt_versions: Object.values(PROMPT_VERSIONS),
      });
      return;
    }

    if (method === "POST" && url.pathname === "/api/emails") {
      const body = await readBody(req);
      const email: CustomerEmail = {
        id: String(body.id ?? `em-${Date.now()}`),
        sender_name: String(body.sender_name ?? "Customer"),
        sender_email: String(body.sender_email ?? "customer@example.com"),
        subject: String(body.subject ?? "Support request"),
        body: String(body.body ?? ""),
        received_at: new Date().toISOString(),
        thread_context: body.thread_context ? String(body.thread_context) : undefined,
      };
      store.seedEmails([email]);
      sendJson(res, 201, email);
      return;
    }

    const draftMatch = url.pathname.match(/^\/api\/emails\/([^/]+)\/draft$/);
    if (method === "POST" && draftMatch) {
      const emailId = draftMatch[1]!;
      const email = store.getEmail(emailId);
      if (!email) {
        sendJson(res, 404, { error: "Email not found" });
        return;
      }
      if (!llm.isLiveConfigured && config.llmMode !== "mock") {
        sendJson(res, 503, {
          error: "GEMINI_API_KEY not configured in .env — cannot run live Gemini drafting.",
        });
        return;
      }
      const result = await processEmailThroughPipeline({
        email,
        db,
        store,
        kbClient,
        llm,
        config,
      });
      sendJson(res, 200, result);
      return;
    }

    const reviewMatch = url.pathname.match(/^\/api\/drafts\/([^/]+)\/review$/);
    if (method === "POST" && reviewMatch) {
      const draftId = reviewMatch[1]!;
      const body = await readBody(req);
      const action = String(body.action ?? "approve") as "approve" | "edit" | "reject" | "escalate";
      const out = store.reviewDraft({
        draftId,
        action,
        finalReply: body.final_reply ? String(body.final_reply) : undefined,
        correctionReason: body.correction_reason ? String(body.correction_reason) : undefined,
        idempotencyKey: body.idempotency_key ? String(body.idempotency_key) : undefined,
      });
      if (action === "escalate") {
        const email = store.getEmail(out.draft.email_id);
        await kbClient.createEscalation(
          email?.subject ?? out.draft.request_summary,
          redactPII(email?.body ?? ""),
          String(body.correction_reason ?? "Escalated by human inbox reviewer")
        );
      }
      sendJson(res, 200, {
        ...out,
        autonomy: listAllAutonomyStates(db),
        delivery: config.simulateEmailSend ? "simulated" : "live",
      });
      return;
    }

    if (method === "POST" && url.pathname === "/api/prompt-version") {
      const body = await readBody(req);
      const ver = String(body.version ?? "v2");
      if (!PROMPT_VERSIONS[ver]) {
        sendJson(res, 400, { error: `Unknown prompt version: ${ver}` });
        return;
      }
      store.setActivePromptVersion(ver);
      sendJson(res, 200, { active_prompt_version: ver });
      return;
    }

    if (method === "POST" && url.pathname === "/api/autonomy/toggle") {
      const body = await readBody(req);
      const category = String(body.category ?? "") as EmailCategory;
      const enabled = Boolean(body.enabled);
      const state = setCategoryAutonomyEnabled(db, category, enabled);
      sendJson(res, 200, state);
      return;
    }

    if (method === "GET" && url.pathname === "/api/feedback") {
      sendJson(res, 200, {
        history: store.listFeedbackHistory(),
        autonomy: listAllAutonomyStates(db),
      });
      return;
    }

    sendJson(res, 404, { error: "Not found" });
  } catch (err) {
    sendJson(res, 500, {
      error: err instanceof Error ? err.message : "Internal server error",
    });
  }
});

server.listen(config.port, "127.0.0.1", () => {
  console.log(`Inbox Agent listening on http://127.0.0.1:${config.port}`);
});
