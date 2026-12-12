import crypto from "node:crypto";
import type { DatabaseSync } from "node:sqlite";
import type {
  CustomerEmail,
  DraftRecord,
  EmailCategory,
  KnowledgeQueryResult,
  ReviewOutcome,
  StructuredDraft,
} from "../types.js";
import { isDraftUnedited, recordAutonomyOutcome } from "./autonomy.js";

export class InboxStore {
  constructor(
    private readonly db: DatabaseSync,
    private readonly autonomyThreshold: number
  ) {}

  seedEmails(emails: CustomerEmail[]): number {
    const stmt = this.db.prepare(`
      INSERT OR IGNORE INTO emails
      (id, sender_name, sender_email, subject, body, received_at, thread_context, expected_category, expected_risk, expected_behavior, split, status)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')
    `);
    let inserted = 0;
    for (const em of emails) {
      const info = stmt.run(
        em.id,
        em.sender_name,
        em.sender_email,
        em.subject,
        em.body,
        em.received_at,
        em.thread_context ?? "",
        em.expected_category ?? "",
        em.expected_risk ?? "",
        em.expected_behavior ?? "",
        em.split ?? "dev"
      );
      if (info.changes > 0) inserted++;
    }
    return inserted;
  }

  getActivePromptVersion(): string {
    const row = this.db
      .prepare("SELECT value FROM app_settings WHERE key = 'active_prompt_version'")
      .get() as { value: string } | undefined;
    return row?.value ?? "v2";
  }

  setActivePromptVersion(version: string): void {
    this.db
      .prepare(
        "INSERT INTO app_settings (key, value) VALUES ('active_prompt_version', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value"
      )
      .run(version);
  }

  listEmails(): Array<CustomerEmail & { status: string; latest_draft: DraftRecord | null }> {
    const rows = this.db
      .prepare("SELECT * FROM emails ORDER BY received_at DESC")
      .all() as Array<Record<string, unknown>>;
    return rows.map((r) => {
      const draftRow = this.db
        .prepare("SELECT * FROM draft_interactions WHERE email_id = ? ORDER BY created_at DESC LIMIT 1")
        .get(String(r.id)) as Record<string, unknown> | undefined;
      return {
        id: String(r.id),
        sender_name: String(r.sender_name),
        sender_email: String(r.sender_email),
        subject: String(r.subject),
        body: String(r.body),
        received_at: String(r.received_at),
        thread_context: String(r.thread_context ?? ""),
        expected_category: (r.expected_category as EmailCategory) || undefined,
        expected_risk: (r.expected_risk as CustomerEmail["expected_risk"]) || undefined,
        expected_behavior: String(r.expected_behavior ?? ""),
        split: (r.split as "dev" | "test") ?? "dev",
        status: String(r.status),
        latest_draft: draftRow ? this.mapDraftRow(draftRow) : null,
      };
    });
  }

  getEmail(emailId: string): CustomerEmail | null {
    const r = this.db.prepare("SELECT * FROM emails WHERE id = ?").get(emailId) as
      | Record<string, unknown>
      | undefined;
    if (!r) return null;
    return {
      id: String(r.id),
      sender_name: String(r.sender_name),
      sender_email: String(r.sender_email),
      subject: String(r.subject),
      body: String(r.body),
      received_at: String(r.received_at),
      thread_context: String(r.thread_context ?? ""),
    };
  }

  saveDraft(params: {
    emailId: string;
    draft: StructuredDraft;
    knowledge: KnowledgeQueryResult;
    promptVersion: string;
    modelUsed: string;
    latencyMs: number;
    costUsd: number;
    autoSent?: boolean;
  }): DraftRecord {
    const id = `dr-${crypto.randomBytes(5).toString("hex")}`;
    const now = new Date().toISOString();
    const outcome = params.autoSent ? "auto_sent" : "pending_review";

    this.db
      .prepare(
        `INSERT INTO draft_interactions
        (id, email_id, category, urgency, risk_level, request_summary, suggested_reply,
         evidence_urls_json, sources_json, requires_human_approval, escalation_recommended,
         suggested_followup_date, policy_flags_json, prompt_version, model_used,
         latency_ms, cost_usd, knowledge_status, outcome, human_final_reply, created_at, reviewed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
      )
      .run(
        id,
        params.emailId,
        params.draft.category,
        params.draft.urgency,
        params.draft.risk_level,
        params.draft.request_summary,
        params.draft.suggested_reply,
        JSON.stringify(params.draft.evidence_urls),
        JSON.stringify(params.knowledge.sources),
        params.draft.requires_human_approval ? 1 : 0,
        params.draft.escalation_recommended ? 1 : 0,
        params.draft.suggested_followup_date,
        JSON.stringify(params.draft.policy_flags),
        params.promptVersion,
        params.modelUsed,
        params.latencyMs,
        params.costUsd,
        params.knowledge.status,
        outcome,
        params.autoSent ? params.draft.suggested_reply : null,
        now,
        params.autoSent ? now : null
      );

    this.db
      .prepare("UPDATE emails SET status = ? WHERE id = ?")
      .run(params.autoSent ? "sent" : "drafted", params.emailId);

    if (params.autoSent) {
      recordAutonomyOutcome({
        db: this.db,
        category: params.draft.category,
        outcome: "auto_sent",
        unedited: true,
        threshold: this.autonomyThreshold,
      });
    }

    return this.getDraft(id)!;
  }

  getDraft(draftId: string): DraftRecord | null {
    const row = this.db
      .prepare("SELECT * FROM draft_interactions WHERE id = ?")
      .get(draftId) as Record<string, unknown> | undefined;
    return row ? this.mapDraftRow(row) : null;
  }

  reviewDraft(params: {
    draftId: string;
    action: "approve" | "edit" | "reject" | "escalate";
    finalReply?: string;
    correctionReason?: string;
    idempotencyKey?: string;
  }): { draft: DraftRecord; duplicateBlocked: boolean } {
    if (params.idempotencyKey) {
      const dup = this.db
        .prepare("SELECT * FROM draft_interactions WHERE send_idempotency_key = ?")
        .get(params.idempotencyKey) as Record<string, unknown> | undefined;
      if (dup) {
        return { draft: this.mapDraftRow(dup), duplicateBlocked: true };
      }
    }

    const existing = this.getDraft(params.draftId);
    if (!existing) {
      throw new Error("Draft not found");
    }

    const now = new Date().toISOString();
    const sentReply = params.finalReply ?? existing.suggested_reply;
    const unedited = isDraftUnedited(existing.suggested_reply, sentReply);

    let outcome: ReviewOutcome;
    let emailStatus = "sent";

    if (params.action === "escalate") {
      outcome = "escalated";
      emailStatus = "escalated";
    } else if (params.action === "reject") {
      outcome = "rejected";
      emailStatus = params.finalReply ? "sent" : "rejected";
    } else if (params.action === "approve" && unedited) {
      outcome = "approved_unchanged";
    } else {
      // Even if caller passed action="approve", any text difference counts as edited.
      outcome = "edited";
    }

    this.db
      .prepare(
        `UPDATE draft_interactions
         SET outcome = ?,
             human_final_reply = ?,
             was_edited = ?,
             correction_reason = ?,
             send_idempotency_key = ?,
             reviewed_at = ?
         WHERE id = ?`
      )
      .run(
        outcome,
        sentReply,
        unedited ? 0 : 1,
        params.correctionReason ?? null,
        params.idempotencyKey ?? null,
        now,
        params.draftId
      );

    this.db
      .prepare("UPDATE emails SET status = ? WHERE id = ?")
      .run(emailStatus, existing.email_id);

    recordAutonomyOutcome({
      db: this.db,
      category: existing.category,
      outcome,
      unedited,
      threshold: this.autonomyThreshold,
      reason: params.correctionReason,
    });

    return { draft: this.getDraft(params.draftId)!, duplicateBlocked: false };
  }

  listFeedbackHistory(limit = 40): DraftRecord[] {
    const rows = this.db
      .prepare(
        "SELECT * FROM draft_interactions WHERE outcome != 'pending_review' ORDER BY reviewed_at DESC LIMIT ?"
      )
      .all(limit) as Array<Record<string, unknown>>;
    return rows.map((r) => this.mapDraftRow(r));
  }

  private mapDraftRow(r: Record<string, unknown>): DraftRecord {
    return {
      id: String(r.id),
      email_id: String(r.email_id),
      category: r.category as EmailCategory,
      urgency: r.urgency as DraftRecord["urgency"],
      risk_level: r.risk_level as DraftRecord["risk_level"],
      request_summary: String(r.request_summary),
      suggested_reply: String(r.suggested_reply),
      evidence_urls: JSON.parse(String(r.evidence_urls_json)) as string[],
      sources_json: String(r.sources_json),
      requires_human_approval: Boolean(r.requires_human_approval),
      escalation_recommended: Boolean(r.escalation_recommended),
      suggested_followup_date: (r.suggested_followup_date as string | null) ?? null,
      policy_flags: JSON.parse(String(r.policy_flags_json)) as string[],
      prompt_version: String(r.prompt_version),
      model_used: String(r.model_used),
      latency_ms: Number(r.latency_ms),
      cost_usd: Number(r.cost_usd),
      knowledge_status: String(r.knowledge_status),
      outcome: r.outcome as DraftRecord["outcome"],
      human_final_reply: (r.human_final_reply as string | null) ?? null,
      was_edited: Boolean(r.was_edited),
      correction_reason: (r.correction_reason as string | null) ?? null,
      created_at: String(r.created_at),
      reviewed_at: (r.reviewed_at as string | null) ?? null,
    };
  }
}
