"""Compare a follow-up meeting against the human-approved baseline scope."""

from __future__ import annotations

import re

from app.llm import GeminiAgentClient
from app.models import (
    ChangeReport,
    EstimateSummary,
    RequirementItem,
    ScopeChangeItem,
    TranscriptExtraction,
)

SYSTEM_PROMPT = """You are comparing a follow-up meeting's requirements against an APPROVED baseline scope.
Classify each difference accurately:
- added: new work requested that relates to existing scope
- out_of_scope: net-new capability/integration outside the approved baseline (flag requires_extra_quote=true)
- modified: existing baseline requirement whose behavior, target, or deadline changed
- removed: baseline requirement explicitly dropped by the client

Return strict JSON:
{
  "summary": "...",
  "deadline_change": "..." or null,
  "changes": [
    {
      "change_type": "added" | "modified" | "removed" | "out_of_scope",
      "req_id": "REQ-...",
      "title": "...",
      "detail": "...",
      "requires_extra_quote": true | false
    }
  ],
  "unresolved_conflicts": ["..."]
}"""


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{3,}", text.lower())}


def _best_baseline_match(
    req: RequirementItem, baseline_reqs: list[RequirementItem]
) -> RequirementItem | None:
    q_toks = _tokens(f"{req.title} {req.description}")
    best: RequirementItem | None = None
    best_overlap = 0.0
    for base in baseline_reqs:
        b_toks = _tokens(f"{base.title} {base.description}")
        if not q_toks or not b_toks:
            continue
        jaccard = len(q_toks & b_toks) / len(q_toks | b_toks)
        if jaccard > best_overlap:
            best_overlap = jaccard
            best = base
    return best if best_overlap >= 0.22 else None


def _mock_diff(
    baseline_reqs: list[RequirementItem],
    baseline_deadline: str | None,
    followup_extraction: TranscriptExtraction,
    followup_reqs: list[RequirementItem],
) -> dict:
    changes: list[dict] = []
    matched_baseline_ids: set[str] = set()
    conflicts: list[str] = []

    for req in followup_reqs:
        lower = f"{req.title} {req.description}".lower()
        match = _best_baseline_match(req, baseline_reqs)

        if any(w in lower for w in ("drop ", "remove ", "don't need", "no longer need", "skip the")):
            target_id = match.req_id if match else req.req_id
            if match:
                matched_baseline_ids.add(match.req_id)
            changes.append(
                {
                    "change_type": "removed",
                    "req_id": target_id,
                    "title": match.title if match else req.title,
                    "detail": f"Client requested removal: {req.source_quote}",
                    "requires_extra_quote": False,
                }
            )
            continue

        if match:
            matched_baseline_ids.add(match.req_id)
            changes.append(
                {
                    "change_type": "modified",
                    "req_id": match.req_id,
                    "title": match.title,
                    "detail": f"Updated in follow-up ({req.timestamp}): {req.source_quote}",
                    "requires_extra_quote": False,
                }
            )
        else:
            # Brand new requirement not in approved baseline -> out_of_scope for extra quote
            is_out_of_scope = any(
                w in lower for w in ("slack", "crm", "webhook", "ai ", "booking", "erp", "avalara", "new ")
            )
            changes.append(
                {
                    "change_type": "out_of_scope" if is_out_of_scope else "added",
                    "req_id": req.req_id,
                    "title": req.title,
                    "detail": f"New request not in approved baseline: {req.source_quote}",
                    "requires_extra_quote": is_out_of_scope,
                }
            )

    deadline_change: str | None = None
    if followup_extraction.target_deadline and followup_extraction.target_deadline != baseline_deadline:
        deadline_change = f"Changed from '{baseline_deadline or 'unspecified'}' to '{followup_extraction.target_deadline}'"
        if "earlier" in followup_extraction.target_deadline.lower() or "two weeks" in followup_extraction.target_deadline.lower():
            conflicts.append(
                "Delivery timeline shortened while adding new scope — verify capacity before committing."
            )

    return {
        "summary": f"Detected {len(changes)} scope change(s) compared against approved baseline.",
        "deadline_change": deadline_change,
        "changes": changes,
        "unresolved_conflicts": conflicts,
    }


async def compare_against_baseline(
    *,
    baseline_version: int,
    new_version: int,
    baseline_reqs: list[RequirementItem],
    baseline_estimate: EstimateSummary,
    baseline_deadline: str | None,
    followup_extraction: TranscriptExtraction,
    followup_reqs: list[RequirementItem],
    new_estimate: EstimateSummary,
    llm: GeminiAgentClient,
    model: str | None = None,
) -> tuple[ChangeReport, int, float]:
    prompt = (
        f"Approved Baseline (v{baseline_version}), deadline={baseline_deadline}, constraints={followup_extraction.constraints}:\n"
        + "\n".join(r.model_dump_json() for r in baseline_reqs)
        + f"\n\nFollow-up Meeting (target_deadline={followup_extraction.target_deadline}, decisions={followup_extraction.decisions}, constraints={followup_extraction.constraints}):\n"
        + "\n".join(r.model_dump_json() for r in followup_reqs)
    )
    res = await llm.complete_json(
        system=SYSTEM_PROMPT,
        user_prompt=prompt,
        mock_factory=lambda: _mock_diff(
            baseline_reqs, baseline_deadline, followup_extraction, followup_reqs
        ),
        model=model,
        max_tokens=1400,
    )

    base_hours_by_req: dict[str, float] = {}
    for t in baseline_estimate.tasks:
        base_hours_by_req[t.req_id] = base_hours_by_req.get(t.req_id, 0.0) + t.likely_hours

    new_hours_by_req: dict[str, float] = {}
    for t in new_estimate.tasks:
        new_hours_by_req[t.req_id] = new_hours_by_req.get(t.req_id, 0.0) + t.likely_hours

    changes: list[ScopeChangeItem] = []
    for raw in res.data.get("changes", []):
        ctype = raw.get("change_type", "added")
        rid = str(raw.get("req_id") or "")
        if ctype == "removed":
            delta = -round(base_hours_by_req.get(rid, 4.0), 2)
        elif ctype in ("added", "out_of_scope"):
            delta = round(new_hours_by_req.get(rid, 6.0), 2)
        else:
            delta = round(new_hours_by_req.get(rid, 0.0) - base_hours_by_req.get(rid, 0.0), 2)

        changes.append(
            ScopeChangeItem(
                change_type=ctype,
                req_id=rid,
                title=str(raw.get("title") or rid),
                detail=str(raw.get("detail") or ""),
                hours_delta_likely=delta,
                requires_extra_quote=bool(raw.get("requires_extra_quote", ctype == "out_of_scope")),
            )
        )

    net_delta = round(sum(c.hours_delta_likely for c in changes), 2)
    deadline_change = res.data.get("deadline_change")
    if not deadline_change and followup_extraction.target_deadline and followup_extraction.target_deadline != baseline_deadline:
        deadline_change = (
            f"Changed from '{baseline_deadline or 'unspecified'}' to '{followup_extraction.target_deadline}'"
        )

    conflicts = [str(x) for x in res.data.get("unresolved_conflicts", [])]
    if deadline_change and any(
        w in deadline_change.lower() for w in ("earlier", "shorter", "moved up", "november 1")
    ) and not conflicts:
        conflicts.append(
            "Delivery timeline moved earlier while adding/changing scope — confirm team capacity."
        )

    report = ChangeReport(
        baseline_version=baseline_version,
        new_version=new_version,
        summary=str(res.data.get("summary") or f"{len(changes)} changes detected vs baseline v{baseline_version}."),
        deadline_change=deadline_change,
        changes=changes,
        net_likely_hours_delta=net_delta,
        unresolved_conflicts=conflicts,
    )
    return report, res.latency_ms, res.cost_usd
