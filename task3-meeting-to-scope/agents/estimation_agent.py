"""Estimation Agent producing 3-point hour estimates (Low/Likely/High) and configurable pricing."""

from __future__ import annotations

from app.config import Settings
from app.llm import GeminiAgentClient
from app.models import (
    DeliverableItem,
    EstimateSummary,
    RequirementItem,
    ScopeOfWork,
    TaskEstimate,
)

SYSTEM_PROMPT = """You are the Estimation Agent.
Break each deliverable into concrete engineering tasks with Low / Likely / High hour estimates.
Rules:
1. If approach is "configure_existing", estimate configuration + verification hours (typically 1-4h total), NOT custom software development hours.
2. If approach is "investigate_first", include a discovery/clarification task and widen the High estimate to expose uncertainty.
3. For custom builds, break work into design/investigation, implementation, testing/QA, and deployment.
4. Keep Low <= Likely <= High.

Return strict JSON:
{
  "tasks": [
    {
      "task_id": "TSK-001",
      "req_id": "REQ-001",
      "task_name": "...",
      "category": "Configuration | Backend | Frontend | Integration | Discovery | Testing",
      "low_hours": 1.0,
      "likely_hours": 2.0,
      "high_hours": 3.5,
      "reasoning": "...",
      "assumptions": ["..."],
      "dependencies": ["..."],
      "uncertainty_note": "..."
    }
  ]
}"""


def _mock_estimate(scope: ScopeOfWork) -> dict:
    tasks: list[dict] = []
    req_map = {r.req_id: r for r in scope.agreed_requirements}
    idx = 1

    for d in scope.deliverables:
        req = req_map.get(d.req_id)
        if d.approach == "configure_existing":
            tasks.append(
                {
                    "task_id": f"TSK-{idx:03d}",
                    "req_id": d.req_id,
                    "task_name": f"Configure native setting: {d.name}",
                    "category": "Configuration",
                    "low_hours": 1.0,
                    "likely_hours": 2.0,
                    "high_hours": 3.0,
                    "reasoning": "Supported via built-in admin panel settings per Knowledge Brain.",
                    "assumptions": ["Admin access available"],
                    "dependencies": [],
                    "uncertainty_note": "Low risk; configuration only.",
                }
            )
            idx += 1
            tasks.append(
                {
                    "task_id": f"TSK-{idx:03d}",
                    "req_id": d.req_id,
                    "task_name": f"Staging QA for {d.name}",
                    "category": "Testing",
                    "low_hours": 0.5,
                    "likely_hours": 1.0,
                    "high_hours": 1.5,
                    "reasoning": "Verify configured behavior and edge cases on staging.",
                    "assumptions": [],
                    "dependencies": [f"TSK-{idx-1:03d}"],
                    "uncertainty_note": "",
                }
            )
            idx += 1
        elif d.approach == "investigate_first":
            tasks.append(
                {
                    "task_id": f"TSK-{idx:03d}",
                    "req_id": d.req_id,
                    "task_name": f"Technical discovery & clarification: {d.name}",
                    "category": "Discovery",
                    "low_hours": 2.0,
                    "likely_hours": 4.0,
                    "high_hours": 8.0,
                    "reasoning": "Requirement or product capability needs clarification before committing build scope.",
                    "assumptions": ["Client confirms exact criteria"],
                    "dependencies": [],
                    "uncertainty_note": "High spread until open questions are answered.",
                }
            )
            idx += 1
        else:
            tasks.extend(
                [
                    {
                        "task_id": f"TSK-{idx:03d}",
                        "req_id": d.req_id,
                        "task_name": f"Technical design & backend changes: {d.name}",
                        "category": "Backend",
                        "low_hours": 4.0,
                        "likely_hours": 7.0,
                        "high_hours": 12.0,
                        "reasoning": "Custom widget/API integration beyond built-in settings.",
                        "assumptions": ["External API docs available"] if req and "api" in req.description.lower() else [],
                        "dependencies": [],
                        "uncertainty_note": "Dependent on edge-case complexity.",
                    },
                    {
                        "task_id": f"TSK-{idx+1:03d}",
                        "req_id": d.req_id,
                        "task_name": f"Frontend UI & responsive pass: {d.name}",
                        "category": "Frontend",
                        "low_hours": 3.0,
                        "likely_hours": 5.0,
                        "high_hours": 8.0,
                        "reasoning": "UI implementation and mobile viewport verification.",
                        "assumptions": [],
                        "dependencies": [f"TSK-{idx:03d}"],
                        "uncertainty_note": "",
                    },
                    {
                        "task_id": f"TSK-{idx+2:03d}",
                        "req_id": d.req_id,
                        "task_name": f"Integration & acceptance testing: {d.name}",
                        "category": "Testing",
                        "low_hours": 2.0,
                        "likely_hours": 3.5,
                        "high_hours": 6.0,
                        "reasoning": "Automated + UAT verification against acceptance criteria.",
                        "assumptions": [],
                        "dependencies": [f"TSK-{idx+1:03d}"],
                        "uncertainty_note": "",
                    },
                ]
            )
            idx += 3

    return {"tasks": tasks}


async def generate_estimates(
    *,
    scope: ScopeOfWork,
    settings: Settings,
    llm: GeminiAgentClient,
    model: str | None = None,
) -> tuple[EstimateSummary, int, float]:
    prompt = (
        f"Deliverables:\n"
        + "\n".join(d.model_dump_json() for d in scope.deliverables)
        + "\n\nRequirements:\n"
        + "\n".join(r.model_dump_json() for r in scope.agreed_requirements)
    )
    res = await llm.complete_json(
        system=SYSTEM_PROMPT,
        user_prompt=prompt,
        mock_factory=lambda: _mock_estimate(scope),
        model=model,
        max_tokens=1700,
    )

    tasks: list[TaskEstimate] = []
    for raw in res.data.get("tasks", []):
        low = float(raw.get("low_hours", 1.0))
        likely = max(float(raw.get("likely_hours", low)), low)
        high = max(float(raw.get("high_hours", likely)), likely)
        tasks.append(
            TaskEstimate(
                task_id=str(raw.get("task_id") or f"TSK-{len(tasks)+1:03d}"),
                req_id=str(raw.get("req_id") or ""),
                task_name=str(raw.get("task_name") or "Engineering task"),
                category=str(raw.get("category") or "Engineering"),
                low_hours=round(low, 2),
                likely_hours=round(likely, 2),
                high_hours=round(high, 2),
                reasoning=str(raw.get("reasoning") or ""),
                assumptions=[str(a) for a in raw.get("assumptions", [])],
                dependencies=[str(dep) for dep in raw.get("dependencies", [])],
                uncertainty_note=str(raw.get("uncertainty_note") or ""),
            )
        )

    total_low = round(sum(t.low_hours for t in tasks), 2)
    total_likely = round(sum(t.likely_hours for t in tasks), 2)
    total_high = round(sum(t.high_hours for t in tasks), 2)
    subtotal = round(total_likely * settings.hourly_rate, 2)
    total_with_tax = round(subtotal * (1.0 + settings.tax_rate), 2)

    summary = EstimateSummary(
        tasks=tasks,
        total_low_hours=total_low,
        total_likely_hours=total_likely,
        total_high_hours=total_high,
        hourly_rate=settings.hourly_rate,
        currency=settings.currency,
        tax_rate=settings.tax_rate,
        estimated_subtotal_likely=subtotal,
        estimated_total_likely=total_with_tax,
        pricing_disclaimer=(
            f"Indicative estimate only at {settings.currency} {settings.hourly_rate:.2f}/hr "
            f"(tax {settings.tax_rate*100:.1f}%). Not a binding commercial quote until human review."
        ),
    )
    return summary, res.latency_ms, res.cost_usd
