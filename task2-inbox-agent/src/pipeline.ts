import type { DatabaseSync } from "node:sqlite";
import type { GeminiStructuredClient } from "./gemini.js";
import type { AppConfig } from "./config.js";
import { generateDraft } from "./drafting/drafter.js";
import { classifyEmail } from "./email/classifier.js";
import { getCategoryAutonomy } from "./feedback/autonomy.js";
import type { InboxStore } from "./feedback/store.js";
import type { KnowledgeBrainClient } from "./knowledge-client/client.js";
import type { CustomerEmail, DraftRecord, KnowledgeQueryResult } from "./types.js";

export interface ProcessEmailResult {
  draft: DraftRecord;
  knowledge: KnowledgeQueryResult;
  autoSent: boolean;
}

export async function processEmailThroughPipeline(params: {
  email: CustomerEmail;
  db: DatabaseSync;
  store: InboxStore;
  kbClient: KnowledgeBrainClient;
  llm: GeminiStructuredClient;
  config: AppConfig;
  modelOverride?: string;
}): Promise<ProcessEmailResult> {
  const { email, db, store, kbClient, llm, config } = params;

  const clsRes = await classifyEmail(email, llm, config, params.modelOverride);
  const cls = clsRes.classification;

  // Always check Task 1 Knowledge Brain via its HTTP API for product facts.
  const knowledge: KnowledgeQueryResult = cls.needs_knowledge_lookup
    ? await kbClient.query(cls.knowledge_query, `Email category: ${cls.category}`)
    : {
        ok: true,
        unavailable: false,
        status: "answered",
        answer: "Complaint triage routed to human review.",
        sources: [],
        confidence: 0.7,
        needs_human: true,
        escalation_id: null,
      };

  const promptVersion = store.getActivePromptVersion();
  const draftRes = await generateDraft({
    email,
    classification: cls,
    knowledge,
    promptVersion,
    llm,
    config,
    modelOverride: params.modelOverride,
  });

  const autonomy = getCategoryAutonomy(db, cls.category);
  const eligibleForAutoSend =
    autonomy.autonomy_enabled &&
    !autonomy.safety_locked &&
    !draftRes.draft.requires_human_approval &&
    !knowledge.unavailable &&
    !knowledge.needs_human &&
    knowledge.status === "answered" &&
    !cls.prompt_injection_detected;

  const saved = store.saveDraft({
    emailId: email.id,
    draft: draftRes.draft,
    knowledge,
    promptVersion,
    modelUsed: `${clsRes.model} -> ${draftRes.model}`,
    latencyMs: clsRes.latencyMs + draftRes.latencyMs,
    costUsd: Number((clsRes.costUsd + draftRes.costUsd).toFixed(6)),
    autoSent: eligibleForAutoSend,
  });

  return {
    draft: saved,
    knowledge,
    autoSent: eligibleForAutoSend,
  };
}
