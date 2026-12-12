import type { AppConfig } from "./config.js";

const GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models";

const MODEL_PRICING: Record<string, [number, number]> = {
  "gemini-3.5-flash-lite": [0.3, 2.5],
  "gemini-3.5-flash": [0.75, 3.75],
  "gemini-3.1-flash-lite": [0.25, 1.5],
  "gemini-flash-lite-latest": [0.3, 2.5],
  "gemini-flash-latest": [0.75, 3.75],
};

export interface GeminiToolSpec {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
}

export interface GeminiCallResult<T> {
  data: T;
  model: string;
  inputTokens: number;
  outputTokens: number;
  costUsd: number;
  latencyMs: number;
}

export function calculateCostUsd(model: string, inputTokens: number, outputTokens: number): number {
  const [inRate, outRate] = MODEL_PRICING[model] ?? [0.75, 3.75];
  return Number((((inputTokens * inRate + outputTokens * outRate) / 1_000_000)).toFixed(6));
}

export class GeminiStructuredClient {
  constructor(private readonly config: AppConfig) {}

  get isLiveConfigured(): boolean {
    return this.config.llmMode === "gemini" && Boolean(this.config.geminiApiKey);
  }

  async callTool<T>(params: {
    system: string;
    userPrompt: string;
    tool: GeminiToolSpec;
    model?: string;
    maxTokens?: number;
    mockFactory: () => T;
  }): Promise<GeminiCallResult<T>> {
    const chosenModel = params.model ?? this.config.mainModel;
    const started = Date.now();

    if (this.config.llmMode === "mock") {
      return {
        data: params.mockFactory(),
        model: `${chosenModel} (mock)`,
        inputTokens: 210,
        outputTokens: 110,
        costUsd: 0,
        latencyMs: Date.now() - started,
      };
    }

    if (!this.config.geminiApiKey) {
      throw new Error("GEMINI_API_KEY is not configured");
    }

    const body = {
      systemInstruction: { parts: [{ text: params.system }] },
      contents: [{ role: "user", parts: [{ text: params.userPrompt }] }],
      tools: [
        {
          functionDeclarations: [
            {
              name: params.tool.name,
              description: params.tool.description,
              parameters: params.tool.parameters,
            },
          ],
        },
      ],
      toolConfig: {
        functionCallingConfig: {
          mode: "ANY",
          allowedFunctionNames: [params.tool.name],
        },
      },
      generationConfig: {
        temperature: 0,
        maxOutputTokens: params.maxTokens ?? 1024,
      },
    };

    const url = `${GEMINI_BASE_URL}/${chosenModel}:generateContent`;
    let lastErr: unknown = null;

    for (let attempt = 0; attempt < 4; attempt++) {
      try {
        const res = await fetch(url, {
          method: "POST",
          headers: {
            "x-goog-api-key": this.config.geminiApiKey,
            "content-type": "application/json",
          },
          body: JSON.stringify(body),
        });

        if (res.status === 429) {
          if (attempt < 3) {
            const waitMs = 6000 * (attempt + 1);
            await new Promise((r) => setTimeout(r, waitMs));
            continue;
          }
          throw new Error(`Gemini HTTP 429 rate limit`);
        }
        if ([500, 502, 503, 504].includes(res.status)) {
          throw new Error(`Gemini transient HTTP ${res.status}`);
        }
        if (!res.ok) {
          const errText = await res.text();
          throw new Error(`Gemini HTTP ${res.status}: ${errText}`);
        }

        const json = (await res.json()) as {
          candidates?: Array<{
            content?: {
              parts?: Array<{
                functionCall?: { name?: string; args?: unknown };
                text?: string;
              }>;
            };
          }>;
          usageMetadata?: {
            promptTokenCount?: number;
            candidatesTokenCount?: number;
            thoughtsTokenCount?: number;
          };
        };

        const parts = json.candidates?.[0]?.content?.parts ?? [];
        const fnPart = parts.find(
          (p) => p.functionCall && p.functionCall.name === params.tool.name
        );

        let toolArgs: unknown = fnPart?.functionCall?.args;
        if (!toolArgs) {
          const textPart = parts.find((p) => p.text)?.text;
          if (textPart) {
            toolArgs = JSON.parse(textPart);
          }
        }
        if (!toolArgs || typeof toolArgs !== "object") {
          throw new Error("Gemini response missing expected functionCall output");
        }

        const inTok = json.usageMetadata?.promptTokenCount ?? 0;
        const outTok =
          (json.usageMetadata?.candidatesTokenCount ?? 0) +
          (json.usageMetadata?.thoughtsTokenCount ?? 0);

        return {
          data: toolArgs as T,
          model: chosenModel,
          inputTokens: inTok,
          outputTokens: outTok,
          costUsd: calculateCostUsd(chosenModel, inTok, outTok),
          latencyMs: Date.now() - started,
        };
      } catch (err) {
        lastErr = err;
        if (attempt < 2) {
          await new Promise((r) => setTimeout(r, 800 * 2 ** attempt));
        }
      }
    }

    throw lastErr instanceof Error ? lastErr : new Error("Gemini call failed");
  }
}
