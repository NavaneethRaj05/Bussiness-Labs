import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

function loadDotEnv(): void {
  const here = path.dirname(fileURLToPath(import.meta.url));
  const candidates = [
    path.resolve(process.cwd(), ".env"),
    path.resolve(here, "../../.env"),
  ];
  for (const filePath of candidates) {
    if (!fs.existsSync(filePath)) continue;
    const lines = fs.readFileSync(filePath, "utf-8").split(/\r?\n/);
    for (const raw of lines) {
      const line = raw.trim();
      if (!line || line.startsWith("#") || !line.includes("=")) continue;
      const idx = line.indexOf("=");
      const key = line.slice(0, idx).trim();
      const val = line.slice(idx + 1).trim().replace(/^["']|["']$/g, "");
      if (key && !(key in process.env)) {
        process.env[key] = val;
      }
    }
    break;
  }
}

loadDotEnv();

export interface AppConfig {
  geminiApiKey: string;
  fastModel: string;
  mainModel: string;
  llmMode: "gemini" | "mock";
  port: number;
  knowledgeBrainUrl: string;
  knowledgeApiKey: string;
  autonomyThreshold: number;
  simulateEmailSend: boolean;
  dbPath: string;
}

export function getConfig(): AppConfig {
  const here = path.dirname(fileURLToPath(import.meta.url));
  return {
    geminiApiKey: process.env.GEMINI_API_KEY ?? "",
    fastModel: process.env.GEMINI_FAST_MODEL ?? "gemini-3.5-flash-lite",
    mainModel: process.env.GEMINI_MAIN_MODEL ?? "gemini-3.5-flash",
    llmMode: process.env.LLM_MODE === "mock" ? "mock" : "gemini",
    port: Number(process.env.INBOX_PORT ?? "3000"),
    knowledgeBrainUrl: (process.env.KNOWLEDGE_BRAIN_URL ?? "http://127.0.0.1:8001").replace(/\/$/, ""),
    knowledgeApiKey: process.env.KB_API_KEY ?? "dev-local-key",
    autonomyThreshold: Number(process.env.INBOX_AUTONOMY_THRESHOLD ?? "20"),
    simulateEmailSend: (process.env.INBOX_SIMULATE_EMAIL_SEND ?? "true") !== "false",
    dbPath: process.env.INBOX_DB_PATH ?? path.resolve(here, "../data/inbox_agent.db"),
  };
}
