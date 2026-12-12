export interface DraftingPromptVersion {
  version: string;
  notes: string;
  instructions: string;
}

export const PROMPT_VERSIONS: Record<string, DraftingPromptVersion> = {
  v1: {
    version: "v1",
    notes: "Initial general support template",
    instructions: [
      "Write a polite, clear email reply in a helpful SaaS support tone.",
      "Ground product steps strictly in the Knowledge Brain evidence provided.",
      "Include relevant documentation URLs when available.",
      "Do not promise refunds, discounts, fixed delivery dates, or custom pricing.",
    ].join(" "),
  },
  v2: {
    version: "v2",
    notes: "Tuned from reviewer edits: shorter opening, numbered steps, explicit next-step owner",
    instructions: [
      "Start with one brief sentence acknowledging the customer's exact goal — skip filler pleasantries.",
      "Present configuration steps as a tight numbered list grounded only in Knowledge Brain evidence.",
      "Cite the exact help article URL(s) inline or in a short Reference line.",
      "If evidence is missing or the request involves a refund, complaint, custom scope, or quote, state clearly that a specialist will confirm next steps rather than guessing.",
      "End with one concrete next step and a follow-up timeframe only if it is an internal review target, never a delivery promise.",
    ].join(" "),
  },
};

export function getPromptVersion(version: string): DraftingPromptVersion {
  return PROMPT_VERSIONS[version] ?? PROMPT_VERSIONS.v2!;
}
