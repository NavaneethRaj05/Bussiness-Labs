import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { GeminiStructuredClient } from "../src/gemini.js";
import type { AppConfig } from "../src/config.js";
import { initInboxDb, redactPII } from "../src/db.js";
import {
  getCategoryAutonomy,
  isDraftUnedited,
  setCategoryAutonomyEnabled,
} from "../src/feedback/autonomy.js";
import { InboxStore } from "../src/feedback/store.js";
import { KnowledgeBrainClient } from "../src/knowledge-client/client.js";
import { processEmailThroughPipeline } from "../src/pipeline.js";
import type { CustomerEmail } from "../src/types.js";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..");

function makeTestConfig(): AppConfig {
  return {
    geminiApiKey: "",
    fastModel: "gemini-3.5-flash-lite",
    mainModel: "gemini-3.5-flash",
    llmMode: "mock",
    port: 0,
    knowledgeBrainUrl: "http://127.0.0.1:59999",
    knowledgeApiKey: "test",
    autonomyThreshold: 20,
    simulateEmailSend: true,
    dbPath: ":memory:",
  };
}

test("50 realistic emails dataset exists with balanced categories", () => {
  const emails = JSON.parse(
    fs.readFileSync(path.join(root, "data/emails.json"), "utf-8")
  ) as CustomerEmail[];
  assert.ok(emails.length >= 50, `Expected >= 50 emails, found ${emails.length}`);
  const categories = new Set(emails.map((e) => e.expected_category));
  assert.equal(categories.size, 7);
});

test("20 consecutive unedited approvals unlock eligible non-locked category and edit resets it", () => {
  const db = initInboxDb(":memory:");
  const store = new InboxStore(db, 20);
  const config = makeTestConfig();
  const llm = new GeminiStructuredClient(config);

  const mockKb = {
    async query() {
      return {
        ok: true,
        unavailable: false,
        status: "answered" as const,
        answer: "Upload a 300x75px PNG under Settings > Design Settings.",
        sources: [
          {
            article_id: "a1",
            title: "Upload Logo",
            url: "https://support.brilliantdirectories.com/logo",
            section: "Header Logo",
            relevance: 0.9,
            excerpt: "Recommended 300x75px PNG.",
          },
        ],
        confidence: 0.91,
        needs_human: false,
        escalation_id: null,
      };
    },
    async checkHealth() {
      return { healthy: true, detail: "ok" };
    },
    async createEscalation() {
      return null;
    },
  } as unknown as KnowledgeBrainClient;

  return (async () => {
    for (let i = 1; i <= 20; i++) {
      const email: CustomerEmail = {
        id: `streak-${i}`,
        sender_name: "Alex",
        sender_email: "alex@example.com",
        subject: "How do I update my website logo?",
        body: "Where do I upload the header PNG logo?",
        received_at: new Date().toISOString(),
      };
      store.seedEmails([email]);
      const res = await processEmailThroughPipeline({
        email,
        db,
        store,
        kbClient: mockKb,
        llm,
        config,
      });
      store.reviewDraft({
        draftId: res.draft.id,
        action: "approve",
        finalReply: res.draft.suggested_reply,
        idempotencyKey: `key-${i}`,
      });
    }

    let state = getCategoryAutonomy(db, "how_to");
    assert.equal(state.consecutive_unchanged_count, 20);
    assert.equal(state.autonomy_eligible, true);
    assert.equal(state.autonomy_enabled, false);

    // Operator enables autonomy trial for how_to
    state = setCategoryAutonomyEnabled(db, "how_to", true);
    assert.equal(state.autonomy_enabled, true);

    // Safety-locked category (refund_cancellation) must remain blocked even if forced
    assert.throws(() => setCategoryAutonomyEnabled(db, "refund_cancellation", true));

    // A single human edit must reset streak & revoke autonomy even if action="approve" was clicked
    const email21: CustomerEmail = {
      id: "streak-21",
      sender_name: "Alex",
      sender_email: "alex@example.com",
      subject: "How do I update my website logo?",
      body: "Where do I upload the header PNG logo?",
      received_at: new Date().toISOString(),
    };
    store.seedEmails([email21]);
    const res21 = await processEmailThroughPipeline({
      email: email21,
      db,
      store,
      kbClient: mockKb,
      llm,
      config,
    });
    assert.equal(res21.autoSent, true);

    // Simulate post-hoc edit/quality drop via reviewDraft with modified text
    store.reviewDraft({
      draftId: res21.draft.id,
      action: "approve",
      finalReply: res21.draft.suggested_reply + " Added clarification.",
      correctionReason: "Needed clearer wording",
    });

    const resetState = getCategoryAutonomy(db, "how_to");
    assert.equal(resetState.consecutive_unchanged_count, 0);
    assert.equal(resetState.autonomy_eligible, false);
    assert.equal(resetState.autonomy_enabled, false);
  })();
});

test("Knowledge Brain failure degrades safely without fabricating product steps", async () => {
  const db = initInboxDb(":memory:");
  const store = new InboxStore(db, 20);
  const config = makeTestConfig();
  const llm = new GeminiStructuredClient(config);
  const brokenKb = new KnowledgeBrainClient("http://127.0.0.1:59999", "bad", 250);

  const email: CustomerEmail = {
    id: "down-1",
    sender_name: "Sam",
    sender_email: "sam@example.com",
    subject: "How do I connect Stripe?",
    body: "Where do I put Stripe keys?",
    received_at: new Date().toISOString(),
  };
  store.seedEmails([email]);

  const res = await processEmailThroughPipeline({
    email,
    db,
    store,
    kbClient: brokenKb,
    llm,
    config,
  });
  assert.equal(res.knowledge.unavailable, true);
  assert.equal(res.draft.requires_human_approval, true);
  assert.equal(res.draft.escalation_recommended, true);
  assert.ok(res.draft.policy_flags.includes("knowledge_service_unavailable"));
});

test("Idempotency prevents duplicate send and PII redaction masks sensitive fields", () => {
  const db = initInboxDb(":memory:");
  const store = new InboxStore(db, 20);
  const email: CustomerEmail = {
    id: "dup-1",
    sender_name: "Lee",
    sender_email: "lee@example.com",
    subject: "Test",
    body: "Call me at +1 415 555 0199 or email lee@example.com",
    received_at: new Date().toISOString(),
  };
  store.seedEmails([email]);
  const saved = store.saveDraft({
    emailId: "dup-1",
    draft: {
      category: "how_to",
      urgency: "low",
      risk_level: "low",
      request_summary: "Test summary",
      suggested_reply: "Here are the steps.",
      evidence_urls: [],
      requires_human_approval: false,
      escalation_recommended: false,
      suggested_followup_date: null,
      policy_flags: [],
    },
    knowledge: {
      ok: true,
      unavailable: false,
      status: "answered",
      answer: "Here are the steps.",
      sources: [],
      confidence: 0.9,
      needs_human: false,
      escalation_id: null,
    },
    promptVersion: "v2",
    modelUsed: "mock",
    latencyMs: 10,
    costUsd: 0,
  });

  const first = store.reviewDraft({
    draftId: saved.id,
    action: "approve",
    idempotencyKey: "send-once-123",
  });
  const second = store.reviewDraft({
    draftId: saved.id,
    action: "approve",
    idempotencyKey: "send-once-123",
  });
  assert.equal(first.duplicateBlocked, false);
  assert.equal(second.duplicateBlocked, true);
  assert.equal(isDraftUnedited("Hello   world", "  Hello world "), true);

  const masked = redactPII(email.body);
  assert.ok(!masked.includes("lee@example.com"));
  assert.ok(masked.includes("[EMAIL_REDACTED]"));
});
