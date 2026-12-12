import type { KnowledgeQueryResult } from "../types.js";

export class KnowledgeBrainClient {
  constructor(
    private readonly baseUrl: string,
    private readonly apiKey: string,
    private readonly timeoutMs = 15000
  ) {}

  async checkHealth(): Promise<{ healthy: boolean; detail: string }> {
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 3000);
      const res = await fetch(`${this.baseUrl}/health`, {
        signal: controller.signal,
      });
      clearTimeout(timer);
      if (!res.ok) {
        return { healthy: false, detail: `HTTP ${res.status}` };
      }
      const data = (await res.json()) as { status?: string; active_articles?: number };
      return {
        healthy: data.status === "ok",
        detail: `active_articles=${data.active_articles ?? 0}`,
      };
    } catch (err) {
      return {
        healthy: false,
        detail: err instanceof Error ? err.message : "Connection failed",
      };
    }
  }

  async query(question: string, context?: string): Promise<KnowledgeQueryResult> {
    let lastErr = "Knowledge Brain request failed";

    for (let attempt = 0; attempt < 2; attempt++) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), this.timeoutMs);
      try {
        const res = await fetch(`${this.baseUrl}/query`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-API-Key": this.apiKey,
          },
          body: JSON.stringify({
            question,
            context: context ?? null,
            top_k: 5,
            retrieval_mode: "hybrid",
            auto_escalate: true,
          }),
          signal: controller.signal,
        });
        clearTimeout(timer);

        if (!res.ok) {
          lastErr = `Knowledge Brain returned HTTP ${res.status}`;
          if (res.status >= 500 && attempt === 0) continue;
          return {
            ok: false,
            unavailable: true,
            status: "service_error",
            answer: "",
            sources: [],
            confidence: 0,
            needs_human: true,
            escalation_id: null,
            error_message: lastErr,
          };
        }

        const data = (await res.json()) as {
          status: "answered" | "insufficient_evidence" | "llm_unavailable";
          answer: string;
          sources?: KnowledgeQueryResult["sources"];
          confidence?: number;
          needs_human?: boolean;
          escalation_id?: string | null;
        };

        return {
          ok: true,
          unavailable: false,
          status: data.status,
          answer: data.answer ?? "",
          sources: data.sources ?? [],
          confidence: data.confidence ?? 0,
          needs_human: Boolean(data.needs_human),
          escalation_id: data.escalation_id ?? null,
        };
      } catch (err) {
        clearTimeout(timer);
        lastErr = err instanceof Error ? err.message : "Network error";
      }
    }

    return {
      ok: false,
      unavailable: true,
      status: "service_error",
      answer: "",
      sources: [],
      confidence: 0,
      needs_human: true,
      escalation_id: null,
      error_message: `Knowledge service unavailable (${lastErr})`,
    };
  }

  async createEscalation(question: string, context: string, reason: string): Promise<string | null> {
    try {
      const res = await fetch(`${this.baseUrl}/escalations`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-API-Key": this.apiKey,
        },
        body: JSON.stringify({ question, context, reason }),
      });
      if (!res.ok) return null;
      const data = (await res.json()) as { id?: string };
      return data.id ?? null;
    } catch {
      return null;
    }
  }
}
