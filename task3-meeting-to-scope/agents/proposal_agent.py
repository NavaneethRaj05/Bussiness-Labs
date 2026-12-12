"""Proposal and Review Agent combining Scope + Estimates + consistency checks."""

from __future__ import annotations

from app.llm import GeminiAgentClient
from app.models import ClientProposal, EstimateSummary, ScopeOfWork

SYSTEM_PROMPT = """You are the Proposal and Review Agent.
Combine the Scope of Work and Estimates into a clear client-ready proposal.
Rules:
1. Never promise an integration or delivery date that was marked needs_clarification or unverified.
2. Highlight any inconsistencies between deliverables, open questions, and estimates inside consistency_warnings.

Return strict JSON:
{
  "executive_summary": "...",
  "problem_and_solution": "...",
  "scope_and_deliverables": "...",
  "timeline_and_milestones": "...",
  "effort_and_pricing_assumptions": "...",
  "approval_and_next_steps": "...",
  "consistency_warnings": ["..."]
}"""


def _mock_proposal(
    client_name: str,
    scope: ScopeOfWork,
    estimate: EstimateSummary,
    deadline: str | None,
) -> dict:
    deliv_lines = "\n".join(
        f"- {d.deliverable_id} ({d.approach}): {d.name} — Acceptance: {d.acceptance_criteria}"
        for d in scope.deliverables
    )
    warnings = [
        f"Unverified requirement {r.req_id} ({r.title}) requires clarification before binding commitment."
        for r in scope.agreed_requirements
        if r.feasibility == "needs_clarification" or r.status == "unclear"
    ]
    return {
        "executive_summary": (
            f"Proposal prepared for {client_name}. {scope.project_objective}. "
            f"Estimated effort ranges from {estimate.total_low_hours}h to {estimate.total_high_hours}h "
            f"(likely {estimate.total_likely_hours}h)."
        ),
        "problem_and_solution": f"Problem: {scope.current_problem}\n\nApproach: {scope.proposed_solution}",
        "scope_and_deliverables": deliv_lines or "No deliverables finalized yet.",
        "timeline_and_milestones": (
            f"Target milestone referenced in meeting: {deadline}. "
            "Milestone 1: Native configuration & discovery. Milestone 2: Custom implementation & UAT."
            if deadline
            else "Milestone 1: Native configuration & discovery. Milestone 2: Custom implementation & UAT."
        ),
        "effort_and_pricing_assumptions": (
            f"Total effort: Low {estimate.total_low_hours}h | Likely {estimate.total_likely_hours}h | "
            f"High {estimate.total_high_hours}h. Likely subtotal: {estimate.currency} "
            f"{estimate.estimated_subtotal_likely:.2f}. {estimate.pricing_disclaimer}"
        ),
        "approval_and_next_steps": (
            "1. Confirm open questions and acceptance criteria. "
            "2. Internal reviewer approves proposal before client dispatch. "
            "3. Client signs off to lock Baseline Scope."
        ),
        "consistency_warnings": warnings,
    }


async def generate_proposal(
    *,
    client_name: str,
    scope: ScopeOfWork,
    estimate: EstimateSummary,
    target_deadline: str | None,
    llm: GeminiAgentClient,
    model: str | None = None,
) -> tuple[ClientProposal, int, float]:
    prompt = (
        f"Client: {client_name}\nTarget deadline: {target_deadline or 'Not specified'}\n\n"
        f"Scope:\n{scope.model_dump_json()}\n\n"
        f"Estimate:\n{estimate.model_dump_json()}"
    )
    res = await llm.complete_json(
        system=SYSTEM_PROMPT,
        user_prompt=prompt,
        mock_factory=lambda: _mock_proposal(client_name, scope, estimate, target_deadline),
        model=model,
        max_tokens=1400,
    )
    d = res.data

    # Deterministic consistency check so unverified items are always surfaced.
    warnings = [str(w) for w in d.get("consistency_warnings", [])]
    for req in scope.agreed_requirements:
        if req.feasibility == "needs_clarification":
            msg = f"{req.req_id} ({req.title}) marked needs_clarification — do not guarantee fixed scope."
            if msg not in warnings:
                warnings.append(msg)

    proposal = ClientProposal(
        executive_summary=str(d.get("executive_summary") or ""),
        problem_and_solution=str(d.get("problem_and_solution") or ""),
        scope_and_deliverables=str(d.get("scope_and_deliverables") or ""),
        timeline_and_milestones=str(d.get("timeline_and_milestones") or ""),
        effort_and_pricing_assumptions=str(d.get("effort_and_pricing_assumptions") or ""),
        client_responsibilities=scope.client_responsibilities,
        exclusions_and_dependencies=[*scope.explicit_exclusions, *scope.assumptions_and_dependencies],
        risks_and_open_questions=scope.open_questions_and_risks,
        approval_and_next_steps=str(d.get("approval_and_next_steps") or ""),
        consistency_warnings=warnings,
    )
    return proposal, res.latency_ms, res.cost_usd
