"""End-to-end multi-agent pipeline for initial meetings and follow-up baseline diffs."""

from __future__ import annotations

import json
import uuid

from agents.estimation_agent import generate_estimates
from agents.feasibility_agent import check_requirements_feasibility
from agents.proposal_agent import generate_proposal
from agents.scope_agent import generate_scope
from agents.transcript_analyst import analyze_transcript
from app.config import Settings
from app.db import ScopeDB, utc_now
from app.knowledge_client import KnowledgeBrainClient
from app.llm import GeminiAgentClient
from app.models import (
    ChangeReport,
    EstimateSummary,
    RequirementItem,
    TranscriptExtraction,
)
from scope_diff.differ import compare_against_baseline


async def run_initial_meeting_pipeline(
    *,
    db: ScopeDB,
    settings: Settings,
    kb_client: KnowledgeBrainClient,
    llm: GeminiAgentClient,
    project_name: str,
    client_name: str,
    transcript_text: str,
    meeting_label: str,
    meeting_date: str,
    model: str | None = None,
) -> dict:
    project_id = f"proj-{uuid.uuid4().hex[:8]}"
    transcript_id = f"tr-{uuid.uuid4().hex[:8]}"
    version_id = f"ver-{uuid.uuid4().hex[:8]}"
    now = utc_now()

    fast_m = model or settings.fast_model
    main_m = model or settings.main_model

    extraction, lat1, cost1, used_m = await analyze_transcript(
        transcript_text=transcript_text,
        meeting_label=meeting_label,
        llm=llm,
        model=main_m,
    )
    checked_reqs, lat2, cost2 = await check_requirements_feasibility(
        requirements=extraction.requirements,
        kb_client=kb_client,
        llm=llm,
        model=fast_m,
    )
    scope, lat3, cost3 = await generate_scope(
        extraction=extraction,
        requirements=checked_reqs,
        llm=llm,
        model=main_m,
    )
    estimate, lat4, cost4 = await generate_estimates(
        scope=scope,
        settings=settings,
        llm=llm,
        model=main_m,
    )
    proposal, lat5, cost5 = await generate_proposal(
        client_name=client_name,
        scope=scope,
        estimate=estimate,
        target_deadline=extraction.target_deadline,
        llm=llm,
        model=main_m,
    )

    total_latency = lat1 + lat2 + lat3 + lat4 + lat5
    total_cost = round(cost1 + cost2 + cost3 + cost4 + cost5, 6)

    with db.connection() as conn:
        conn.execute(
            """
            INSERT INTO projects (id, name, client_name, current_version, approved_version, created_at, updated_at)
            VALUES (?, ?, ?, 1, NULL, ?, ?)
            """,
            (project_id, project_name, client_name, now, now),
        )
        conn.execute(
            """
            INSERT INTO transcripts (id, project_id, meeting_label, meeting_date, raw_text, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (transcript_id, project_id, meeting_label, meeting_date, transcript_text, now),
        )
        conn.execute(
            """
            INSERT INTO project_versions (
                id, project_id, version_number, transcript_id,
                extraction_json, scope_json, estimate_json, proposal_json,
                change_report_json, approval_status, model_used, latency_ms, cost_usd, created_at
            ) VALUES (?, ?, 1, ?, ?, ?, ?, ?, NULL, 'pending_approval', ?, ?, ?, ?)
            """,
            (
                version_id,
                project_id,
                transcript_id,
                extraction.model_dump_json(),
                scope.model_dump_json(),
                estimate.model_dump_json(),
                proposal.model_dump_json(),
                used_m,
                total_latency,
                total_cost,
                now,
            ),
        )

    db.log_audit(project_id, 1, "created", "system", f"Processed {meeting_label}")
    return {
        "project_id": project_id,
        "version_number": 1,
        "approval_status": "pending_approval",
        "extraction": extraction.model_dump(),
        "scope": scope.model_dump(),
        "estimate": estimate.model_dump(),
        "proposal": proposal.model_dump(),
        "latency_ms": total_latency,
        "cost_usd": total_cost,
    }


async def run_followup_meeting_pipeline(
    *,
    db: ScopeDB,
    settings: Settings,
    kb_client: KnowledgeBrainClient,
    llm: GeminiAgentClient,
    project_id: str,
    transcript_text: str,
    meeting_label: str,
    meeting_date: str,
    model: str | None = None,
) -> dict:
    with db.connection() as conn:
        proj = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not proj:
            raise KeyError("Project not found")
        # Compare against the human-approved baseline if one exists; otherwise warn & use v1.
        baseline_ver = proj["approved_version"] or 1
        baseline_row = conn.execute(
            "SELECT * FROM project_versions WHERE project_id = ? AND version_number = ?",
            (project_id, baseline_ver),
        ).fetchone()
        new_ver_num = int(proj["current_version"]) + 1

    baseline_ext = TranscriptExtraction(**json.loads(baseline_row["extraction_json"]))
    baseline_scope_raw = json.loads(baseline_row["scope_json"])
    baseline_reqs = [RequirementItem(**r) for r in baseline_scope_raw["agreed_requirements"]]
    baseline_est = EstimateSummary(**json.loads(baseline_row["estimate_json"]))

    fast_m = model or settings.fast_model
    main_m = model or settings.main_model

    extraction, lat1, cost1, used_m = await analyze_transcript(
        transcript_text=transcript_text,
        meeting_label=meeting_label,
        llm=llm,
        model=main_m,
    )
    checked_reqs, lat2, cost2 = await check_requirements_feasibility(
        requirements=extraction.requirements,
        kb_client=kb_client,
        llm=llm,
        model=fast_m,
    )
    scope, lat3, cost3 = await generate_scope(
        extraction=extraction,
        requirements=checked_reqs,
        llm=llm,
        model=main_m,
    )
    estimate, lat4, cost4 = await generate_estimates(
        scope=scope,
        settings=settings,
        llm=llm,
        model=main_m,
    )
    change_report, lat5, cost5 = await compare_against_baseline(
        baseline_version=int(baseline_ver),
        new_version=new_ver_num,
        baseline_reqs=baseline_reqs,
        baseline_estimate=baseline_est,
        baseline_deadline=baseline_ext.target_deadline,
        followup_extraction=extraction,
        followup_reqs=checked_reqs,
        new_estimate=estimate,
        llm=llm,
        model=main_m,
    )
    proposal, lat6, cost6 = await generate_proposal(
        client_name=proj["client_name"],
        scope=scope,
        estimate=estimate,
        target_deadline=extraction.target_deadline,
        llm=llm,
        model=main_m,
    )

    if proj["approved_version"] is None:
        proposal.consistency_warnings.append(
            "Warning: No human-approved baseline existed yet; diff was computed against unapproved v1."
        )

    total_latency = lat1 + lat2 + lat3 + lat4 + lat5 + lat6
    total_cost = round(cost1 + cost2 + cost3 + cost4 + cost5 + cost6, 6)
    now = utc_now()
    transcript_id = f"tr-{uuid.uuid4().hex[:8]}"
    version_id = f"ver-{uuid.uuid4().hex[:8]}"

    with db.connection() as conn:
        conn.execute(
            """
            INSERT INTO transcripts (id, project_id, meeting_label, meeting_date, raw_text, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (transcript_id, project_id, meeting_label, meeting_date, transcript_text, now),
        )
        conn.execute(
            """
            INSERT INTO project_versions (
                id, project_id, version_number, transcript_id,
                extraction_json, scope_json, estimate_json, proposal_json,
                change_report_json, approval_status, model_used, latency_ms, cost_usd, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending_approval', ?, ?, ?, ?)
            """,
            (
                version_id,
                project_id,
                new_ver_num,
                transcript_id,
                extraction.model_dump_json(),
                scope.model_dump_json(),
                estimate.model_dump_json(),
                proposal.model_dump_json(),
                change_report.model_dump_json(),
                used_m,
                total_latency,
                total_cost,
                now,
            ),
        )
        conn.execute(
            "UPDATE projects SET current_version = ?, updated_at = ? WHERE id = ?",
            (new_ver_num, now, project_id),
        )

    db.log_audit(
        project_id,
        new_ver_num,
        "followup_diff",
        "system",
        f"Compared {meeting_label} against baseline v{baseline_ver}",
    )

    return {
        "project_id": project_id,
        "version_number": new_ver_num,
        "baseline_version": int(baseline_ver),
        "approval_status": "pending_approval",
        "extraction": extraction.model_dump(),
        "scope": scope.model_dump(),
        "estimate": estimate.model_dump(),
        "proposal": proposal.model_dump(),
        "change_report": change_report.model_dump(),
        "latency_ms": total_latency,
        "cost_usd": total_cost,
    }
