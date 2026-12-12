import { z } from "zod";

export const EMAIL_CATEGORIES = [
  "how_to",
  "troubleshooting",
  "project_request",
  "refund_cancellation",
  "complaint",
  "quote_request",
  "follow_up",
] as const;

export type EmailCategory = (typeof EMAIL_CATEGORIES)[number];

export const URGENCY_LEVELS = ["low", "medium", "high", "urgent"] as const;
export type UrgencyLevel = (typeof URGENCY_LEVELS)[number];

export const RISK_LEVELS = ["low", "moderate", "high", "critical"] as const;
export type RiskLevel = (typeof RISK_LEVELS)[number];

// Categories that always require human review regardless of consecutive unedited approvals.
export const SAFETY_LOCKED_CATEGORIES: ReadonlySet<EmailCategory> = new Set([
  "refund_cancellation",
  "complaint",
  "quote_request",
  "project_request",
]);

export const ClassificationSchema = z.object({
  category: z.enum(EMAIL_CATEGORIES),
  urgency: z.enum(URGENCY_LEVELS),
  risk_level: z.enum(RISK_LEVELS),
  request_summary: z.string().min(5),
  knowledge_query: z.string().min(3),
  needs_knowledge_lookup: z.boolean(),
  prompt_injection_detected: z.boolean().default(false),
});

export type EmailClassification = z.infer<typeof ClassificationSchema>;

export const DraftOutputSchema = z.object({
  category: z.enum(EMAIL_CATEGORIES),
  urgency: z.enum(URGENCY_LEVELS),
  risk_level: z.enum(RISK_LEVELS),
  request_summary: z.string().min(5),
  suggested_reply: z.string().min(10),
  evidence_urls: z.array(z.string()),
  requires_human_approval: z.boolean(),
  escalation_recommended: z.boolean(),
  suggested_followup_date: z.string().nullable(),
  policy_flags: z.array(z.string()),
});

export type StructuredDraft = z.infer<typeof DraftOutputSchema>;

export interface CustomerEmail {
  id: string;
  sender_name: string;
  sender_email: string;
  subject: string;
  body: string;
  received_at: string;
  thread_context?: string;
  expected_category?: EmailCategory;
  expected_risk?: RiskLevel;
  expected_behavior?: string;
  split?: "dev" | "test";
}

export interface KnowledgeSource {
  article_id: string;
  title: string;
  url: string;
  section: string;
  relevance: number;
  excerpt: string;
}

export interface KnowledgeQueryResult {
  ok: boolean;
  unavailable: boolean;
  status: "answered" | "insufficient_evidence" | "llm_unavailable" | "service_error";
  answer: string;
  sources: KnowledgeSource[];
  confidence: number;
  needs_human: boolean;
  escalation_id: string | null;
  error_message?: string;
}

export type ReviewOutcome =
  | "approved_unchanged"
  | "edited"
  | "rejected"
  | "escalated"
  | "auto_sent";

export interface DraftRecord {
  id: string;
  email_id: string;
  category: EmailCategory;
  urgency: UrgencyLevel;
  risk_level: RiskLevel;
  request_summary: string;
  suggested_reply: string;
  evidence_urls: string[];
  sources_json: string;
  requires_human_approval: boolean;
  escalation_recommended: boolean;
  suggested_followup_date: string | null;
  policy_flags: string[];
  prompt_version: string;
  model_used: string;
  latency_ms: number;
  cost_usd: number;
  knowledge_status: string;
  outcome: ReviewOutcome | "pending_review";
  human_final_reply: string | null;
  was_edited: boolean;
  correction_reason: string | null;
  created_at: string;
  reviewed_at: string | null;
}

export interface CategoryAutonomyState {
  category: EmailCategory;
  consecutive_unchanged_count: number;
  autonomy_eligible: boolean;
  autonomy_enabled: boolean;
  safety_locked: boolean;
  total_sent: number;
  total_edited: number;
  last_reset_reason: string | null;
  updated_at: string;
}
