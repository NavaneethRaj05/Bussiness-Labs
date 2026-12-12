import fs from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { EMAIL_CATEGORIES, SAFETY_LOCKED_CATEGORIES } from "./types.js";

export function initInboxDb(dbPath: string): DatabaseSync {
  if (dbPath !== ":memory:") {
    fs.mkdirSync(path.dirname(dbPath), { recursive: true });
  }
  const db = new DatabaseSync(dbPath);
  db.exec(`
    PRAGMA journal_mode = WAL;
    PRAGMA foreign_keys = ON;

    CREATE TABLE IF NOT EXISTS emails (
      id TEXT PRIMARY KEY,
      sender_name TEXT NOT NULL,
      sender_email TEXT NOT NULL,
      subject TEXT NOT NULL,
      body TEXT NOT NULL,
      received_at TEXT NOT NULL,
      thread_context TEXT DEFAULT '',
      expected_category TEXT DEFAULT '',
      expected_risk TEXT DEFAULT '',
      expected_behavior TEXT DEFAULT '',
      split TEXT DEFAULT 'dev',
      status TEXT NOT NULL DEFAULT 'pending'
    );

    CREATE TABLE IF NOT EXISTS draft_interactions (
      id TEXT PRIMARY KEY,
      email_id TEXT NOT NULL REFERENCES emails(id),
      category TEXT NOT NULL,
      urgency TEXT NOT NULL,
      risk_level TEXT NOT NULL,
      request_summary TEXT NOT NULL,
      suggested_reply TEXT NOT NULL,
      evidence_urls_json TEXT NOT NULL,
      sources_json TEXT NOT NULL,
      requires_human_approval INTEGER NOT NULL,
      escalation_recommended INTEGER NOT NULL,
      suggested_followup_date TEXT,
      policy_flags_json TEXT NOT NULL,
      prompt_version TEXT NOT NULL,
      model_used TEXT NOT NULL,
      latency_ms INTEGER NOT NULL,
      cost_usd REAL NOT NULL,
      knowledge_status TEXT NOT NULL,
      outcome TEXT NOT NULL DEFAULT 'pending_review',
      human_final_reply TEXT,
      was_edited INTEGER NOT NULL DEFAULT 0,
      correction_reason TEXT,
      send_idempotency_key TEXT UNIQUE,
      created_at TEXT NOT NULL,
      reviewed_at TEXT
    );

    CREATE TABLE IF NOT EXISTS category_autonomy (
      category TEXT PRIMARY KEY,
      consecutive_unchanged_count INTEGER NOT NULL DEFAULT 0,
      autonomy_eligible INTEGER NOT NULL DEFAULT 0,
      autonomy_enabled INTEGER NOT NULL DEFAULT 0,
      safety_locked INTEGER NOT NULL DEFAULT 0,
      total_sent INTEGER NOT NULL DEFAULT 0,
      total_edited INTEGER NOT NULL DEFAULT 0,
      last_reset_reason TEXT,
      updated_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS app_settings (
      key TEXT PRIMARY KEY,
      value TEXT NOT NULL
    );
  `);

  const now = new Date().toISOString();
  const insertCat = db.prepare(`
    INSERT OR IGNORE INTO category_autonomy
    (category, consecutive_unchanged_count, autonomy_eligible, autonomy_enabled, safety_locked, total_sent, total_edited, updated_at)
    VALUES (?, 0, 0, 0, ?, 0, 0, ?)
  `);
  for (const cat of EMAIL_CATEGORIES) {
    insertCat.run(cat, SAFETY_LOCKED_CATEGORIES.has(cat) ? 1 : 0, now);
  }

  db.prepare(
    "INSERT OR IGNORE INTO app_settings (key, value) VALUES ('active_prompt_version', 'v2')"
  ).run();

  return db;
}

export function redactPII(text: string): string {
  return text
    .replace(/[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/g, "[EMAIL_REDACTED]")
    .replace(/\b(?:\d[ -]*?){13,16}\b/g, "[CARD_REDACTED]")
    .replace(/\b\+?\d[\d\s\-()]{8,14}\d\b/g, "[PHONE_REDACTED]");
}
