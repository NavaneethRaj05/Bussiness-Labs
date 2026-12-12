"""Product Feasibility Agent calling Task 1 Knowledge Brain API per requirement."""

from __future__ import annotations

from app.knowledge_client import KnowledgeBrainClient
from app.llm import GeminiAgentClient
from app.models import FeasibilityType, RequirementItem


SYSTEM_PROMPT = """You are the Product Feasibility Agent.
Given a client requirement and Knowledge Brain search evidence, classify feasibility into exactly one category:
- existing_configuration: Product already supports this via admin settings (no custom dev needed).
- existing_feature_with_limitation: Product covers part of it, but documented limitations require add-on/CSS/extension.
- potential_custom_development: Documentation confirms this is not built-in and needs custom code.
- needs_clarification: Knowledge Brain has insufficient evidence or is unavailable.

Return strict JSON:
{
  "feasibility": "existing_configuration" | "existing_feature_with_limitation" | "potential_custom_development" | "needs_clarification",
  "feasibility_notes": "Concise explanation citing settings or limitations",
  "acceptance_criteria": "Testable criterion the client can verify"
}"""


def _mock_classify_feasibility(req: RequirementItem, answer: str, unavailable: bool, needs_human: bool) -> dict:
    if unavailable or needs_human:
        return {
            "feasibility": "needs_clarification",
            "feasibility_notes": "Knowledge Brain could not verify this capability; flagged for senior consultant review.",
            "acceptance_criteria": f"Confirm technical approach for '{req.title}' before implementation.",
        }

    text = f"{req.title} {req.description} {answer}".lower()
    if any(w in text for w in ("not built", "not native", "custom", "avalara", "semantic ai", "range slider", "slack", "klarna", "swish", "pdf export", "crm")):
        if any(w in text for w in ("dropdown", "category", "location", "flat percentage", "form manager", "menu manager")):
            return {
                "feasibility": "existing_feature_with_limitation",
                "feasibility_notes": f"Core settings support basic filtering/layout; advanced custom portion requires custom work. KB note: {answer[:180]}",
                "acceptance_criteria": f"Built-in settings configured and verified, plus custom extension tested for '{req.title}'.",
            }
        return {
            "feasibility": "potential_custom_development",
            "feasibility_notes": f"Not supported out of the box per Knowledge Brain: {answer[:180]}",
            "acceptance_criteria": f"Custom module/integration for '{req.title}' passes end-to-end QA.",
        }

    return {
        "feasibility": "existing_configuration",
        "feasibility_notes": f"Supported via built-in admin settings: {answer[:200]}",
        "acceptance_criteria": f"Configured in admin settings and verified on staging for '{req.title}'.",
    }


async def check_requirements_feasibility(
    *,
    requirements: list[RequirementItem],
    kb_client: KnowledgeBrainClient,
    llm: GeminiAgentClient,
    model: str | None = None,
) -> tuple[list[RequirementItem], int, float]:
    """Query Task 1 API for every requirement so built-in settings are never misquoted as custom code."""
    updated: list[RequirementItem] = []
    total_latency = 0
    total_cost = 0.0

    for req in requirements:
        kb = await kb_client.query(
            question=f"Does Brilliant Directories support this via existing settings or have limitations: {req.description}",
            context=f"Meeting requirement {req.req_id}: {req.title}",
        )
        citations = [s.get("url", "") for s in kb.sources if s.get("url")]

        if kb.unavailable:
            req_copy = req.model_copy(
                update={
                    "feasibility": "needs_clarification",
                    "feasibility_notes": kb.error_message or "Knowledge service unavailable",
                    "kb_citations": [],
                    "acceptance_criteria": req.acceptance_criteria
                    or f"Verify feasibility for '{req.title}' once Knowledge Brain is online.",
                }
            )
            updated.append(req_copy)
            continue

        evidence_text = (
            f"Knowledge status: {kb.status} (confidence={kb.confidence}, needs_human={kb.needs_human})\n"
            f"Answer: {kb.answer}\n"
            f"Citations: {', '.join(citations)}"
        )
        prompt = (
            f"Requirement ({req.req_id}): {req.title}\n"
            f"Description: {req.description}\n\n"
            f"Knowledge Brain Evidence:\n{evidence_text}"
        )

        res = await llm.complete_json(
            system=SYSTEM_PROMPT,
            user_prompt=prompt,
            mock_factory=lambda r=req, a=kb.answer, u=kb.unavailable, nh=kb.needs_human: _mock_classify_feasibility(
                r, a, u, nh
            ),
            model=model,
            max_tokens=500,
        )
        total_latency += res.latency_ms
        total_cost += res.cost_usd
        feasibility: FeasibilityType = res.data.get("feasibility", "needs_clarification")
        if feasibility not in (
            "existing_configuration",
            "existing_feature_with_limitation",
            "potential_custom_development",
            "needs_clarification",
        ):
            feasibility = "needs_clarification"

        req_copy = req.model_copy(
            update={
                "feasibility": feasibility,
                "feasibility_notes": str(res.data.get("feasibility_notes") or kb.answer[:200]),
                "kb_citations": citations,
                "acceptance_criteria": str(
                    res.data.get("acceptance_criteria") or req.acceptance_criteria
                ),
            }
        )
        updated.append(req_copy)

    return updated, total_latency, round(total_cost, 6)
