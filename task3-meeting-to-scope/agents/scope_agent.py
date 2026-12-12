"""Scope Agent generating deliverables, testable acceptance criteria, and exclusions."""

from __future__ import annotations

from app.llm import GeminiAgentClient
from app.models import (
    DeliverableItem,
    RequirementItem,
    ScopeOfWork,
    TranscriptExtraction,
)

SYSTEM_PROMPT = """You are the Scope Agent in a software consulting team.
Convert extracted requirements and Knowledge Brain feasibility results into a clear Scope of Work.
Rules:
1. Keep unclear requirements marked as investigate_first; never turn vague wishes into firm promises.
2. Every deliverable must have concrete, testable acceptance criteria.
3. Explicitly list exclusions so unrequested work does not creep into scope.

Return strict JSON matching:
{
  "proposed_solution": "...",
  "deliverables": [
    {
      "deliverable_id": "DEL-001",
      "req_id": "REQ-001",
      "name": "...",
      "approach": "configure_existing" | "custom_build" | "investigate_first",
      "acceptance_criteria": "...",
      "owner": "Engineering | Consulting"
    }
  ],
  "explicit_exclusions": ["..."],
  "assumptions_and_dependencies": ["..."],
  "client_responsibilities": ["..."],
  "open_questions_and_risks": ["..."]
}"""


def _mock_scope(extraction: TranscriptExtraction, reqs: list[RequirementItem]) -> dict:
    deliverables: list[dict] = []
    for idx, req in enumerate(reqs, start=1):
        if req.feasibility == "existing_configuration":
            approach = "configure_existing"
        elif req.feasibility == "needs_clarification" or req.status == "unclear":
            approach = "investigate_first"
        else:
            approach = "custom_build"

        deliverables.append(
            {
                "deliverable_id": f"DEL-{idx:03d}",
                "req_id": req.req_id,
                "name": req.title,
                "approach": approach,
                "acceptance_criteria": req.acceptance_criteria
                or f"Client verifies {req.title} on staging environment.",
                "owner": "Consulting" if approach == "configure_existing" else "Engineering",
            }
        )

    config_count = sum(1 for r in reqs if r.feasibility == "existing_configuration")
    custom_count = sum(1 for r in reqs if r.feasibility != "existing_configuration")
    return {
        "proposed_solution": (
            f"Configure {config_count} item(s) using native product settings first to minimize cost, "
            f"and scope {custom_count} item(s) for targeted custom development or discovery."
        ),
        "deliverables": deliverables,
        "explicit_exclusions": [
            "Third-party SaaS subscription fees (e.g., Stripe, Avalara, external APIs)",
            "Content migration or copywriting not listed in agreed deliverables",
            "Post-launch feature additions outside approved baseline",
        ],
        "assumptions_and_dependencies": [
            "Admin access and staging site credentials provided before sprint start",
            "Built-in settings validated against Knowledge Brain documentation",
            *extraction.constraints,
        ],
        "client_responsibilities": extraction.client_commitments
        or [
            "Provide timely feedback on staging deliverables within 2 business days",
            "Supply API keys/test credentials for third-party payment or tax accounts",
        ],
        "open_questions_and_risks": [
            *extraction.open_questions,
            *[
                f"{r.req_id} ({r.title}): {r.feasibility_notes}"
                for r in reqs
                if r.feasibility == "needs_clarification" or r.status == "unclear"
            ],
        ],
    }


async def generate_scope(
    *,
    extraction: TranscriptExtraction,
    requirements: list[RequirementItem],
    llm: GeminiAgentClient,
    model: str | None = None,
) -> tuple[ScopeOfWork, int, float]:
    prompt = (
        f"Objective: {extraction.project_objective}\n"
        f"Problem: {extraction.current_problem}\n"
        f"Open Questions: {extraction.open_questions}\n"
        f"Requirements & Feasibility:\n"
        + "\n".join(r.model_dump_json() for r in requirements)
    )
    res = await llm.complete_json(
        system=SYSTEM_PROMPT,
        user_prompt=prompt,
        mock_factory=lambda: _mock_scope(extraction, requirements),
        model=model,
        max_tokens=1500,
    )
    d = res.data
    deliverables = [DeliverableItem(**item) for item in d.get("deliverables", [])]
    scope = ScopeOfWork(
        project_objective=extraction.project_objective,
        current_problem=extraction.current_problem,
        agreed_requirements=requirements,
        proposed_solution=str(d.get("proposed_solution") or "Phased configuration and development."),
        deliverables=deliverables,
        explicit_exclusions=[str(x) for x in d.get("explicit_exclusions", [])],
        assumptions_and_dependencies=[str(x) for x in d.get("assumptions_and_dependencies", [])],
        client_responsibilities=[str(x) for x in d.get("client_responsibilities", [])],
        open_questions_and_risks=[str(x) for x in d.get("open_questions_and_risks", [])],
    )
    return scope, res.latency_ms, res.cost_usd
