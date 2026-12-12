import type { DatabaseSync } from "node:sqlite";
import {
  SAFETY_LOCKED_CATEGORIES,
  type CategoryAutonomyState,
  type EmailCategory,
  type ReviewOutcome,
} from "../types.js";

/**
 * Normalize reply text before deciding whether a human edited the AI draft.
 * Simply clicking "Approve" after changing any wording must count as edited.
 */
export function normalizeReplyText(text: string): string {
  return text.replace(/\r\n/g, "\n").trim().replace(/[ \t]+/g, " ");
}

export function isDraftUnedited(generatedDraft: string, finalSent: string): boolean {
  return normalizeReplyText(generatedDraft) === normalizeReplyText(finalSent);
}

export function recordAutonomyOutcome(params: {
  db: DatabaseSync;
  category: EmailCategory;
  outcome: ReviewOutcome;
  unedited: boolean;
  threshold: number;
  reason?: string;
}): CategoryAutonomyState {
  const { db, category, outcome, unedited, threshold, reason } = params;
  const now = new Date().toISOString();
  const safetyLocked = SAFETY_LOCKED_CATEGORIES.has(category);

  const current = db
    .prepare("SELECT * FROM category_autonomy WHERE category = ?")
    .get(category) as Record<string, unknown> | undefined;

  let streak = Number(current?.consecutive_unchanged_count ?? 0);
  let totalSent = Number(current?.total_sent ?? 0);
  let totalEdited = Number(current?.total_edited ?? 0);
  let eligible = Boolean(current?.autonomy_eligible);
  let enabled = Boolean(current?.autonomy_enabled);
  let lastResetReason = (current?.last_reset_reason as string | null) ?? null;

  if (outcome === "approved_unchanged" && unedited) {
    streak += 1;
    totalSent += 1;
    if (!safetyLocked && streak >= threshold) {
      eligible = true;
    }
  } else if (outcome === "auto_sent") {
    totalSent += 1;
  } else {
    // Any human edit, rejection, or escalation resets the streak and revokes autonomy.
    if (outcome === "edited") {
      totalSent += 1;
      totalEdited += 1;
    }
    streak = 0;
    eligible = false;
    enabled = false;
    lastResetReason = reason || `Reset by ${outcome} on ${now}`;
  }

  db.prepare(
    `UPDATE category_autonomy
     SET consecutive_unchanged_count = ?,
         autonomy_eligible = ?,
         autonomy_enabled = ?,
         safety_locked = ?,
         total_sent = ?,
         total_edited = ?,
         last_reset_reason = ?,
         updated_at = ?
     WHERE category = ?`
  ).run(
    streak,
    eligible ? 1 : 0,
    enabled ? 1 : 0,
    safetyLocked ? 1 : 0,
    totalSent,
    totalEdited,
    lastResetReason,
    now,
    category
  );

  return getCategoryAutonomy(db, category);
}

export function setCategoryAutonomyEnabled(
  db: DatabaseSync,
  category: EmailCategory,
  enabled: boolean
): CategoryAutonomyState {
  const state = getCategoryAutonomy(db, category);
  if (enabled && state.safety_locked) {
    throw new Error(`Category '${category}' is safety-locked and cannot auto-send.`);
  }
  if (enabled && !state.autonomy_eligible) {
    throw new Error(`Category '${category}' has not reached the consecutive unedited threshold.`);
  }
  db.prepare(
    "UPDATE category_autonomy SET autonomy_enabled = ?, updated_at = ? WHERE category = ?"
  ).run(enabled ? 1 : 0, new Date().toISOString(), category);
  return getCategoryAutonomy(db, category);
}

export function getCategoryAutonomy(
  db: DatabaseSync,
  category: EmailCategory
): CategoryAutonomyState {
  const row = db
    .prepare("SELECT * FROM category_autonomy WHERE category = ?")
    .get(category) as Record<string, unknown>;
  return mapAutonomyRow(row);
}

export function listAllAutonomyStates(db: DatabaseSync): CategoryAutonomyState[] {
  const rows = db
    .prepare("SELECT * FROM category_autonomy ORDER BY category ASC")
    .all() as Array<Record<string, unknown>>;
  return rows.map(mapAutonomyRow);
}

function mapAutonomyRow(row: Record<string, unknown>): CategoryAutonomyState {
  return {
    category: row.category as EmailCategory,
    consecutive_unchanged_count: Number(row.consecutive_unchanged_count),
    autonomy_eligible: Boolean(row.autonomy_eligible),
    autonomy_enabled: Boolean(row.autonomy_enabled),
    safety_locked: Boolean(row.safety_locked),
    total_sent: Number(row.total_sent),
    total_edited: Number(row.total_edited),
    last_reset_reason: (row.last_reset_reason as string | null) ?? null,
    updated_at: String(row.updated_at),
  };
}
