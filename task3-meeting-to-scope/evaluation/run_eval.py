"""Evaluation script for Task 3 Meeting to Scope across models."""

from __future__ import annotations

import asyncio
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agents.transcript_analyst import chunk_transcript
from app.config import get_settings
from app.db import ScopeDB
from app.knowledge_client import KnowledgeBrainClient
from app.llm import GeminiAgentClient
from app.pipeline import run_followup_meeting_pipeline, run_initial_meeting_pipeline


async def evaluate_model(model: str, settings, kb_client: KnowledgeBrainClient) -> list[dict]:
    db_path = ROOT / "data" / f"eval_scope_{model.replace('/', '_')}.db"
    if db_path.exists():
        db_path.unlink()
    db = ScopeDB(db_path)
    llm = GeminiAgentClient(settings)

    t_a = (ROOT / "transcripts" / "meeting_a_website_search.txt").read_text(encoding="utf-8")
    t_b = (ROOT / "transcripts" / "meeting_b_ecommerce_checkout.txt").read_text(encoding="utf-8")
    t_c = (ROOT / "transcripts" / "meeting_c_followup_changes.txt").read_text(encoding="utf-8")

    proj_a = await run_initial_meeting_pipeline(
        db=db,
        settings=settings,
        kb_client=kb_client,
        llm=llm,
        project_name="Search & Mobile Refresh",
        client_name="Maya Patel",
        transcript_text=t_a,
        meeting_label="Meeting A",
        meeting_date="2026-10-10",
        model=model,
    )
    # Approve Meeting A baseline before running Meeting C
    with db.connection() as conn:
        conn.execute(
            "UPDATE project_versions SET approval_status = 'approved', reviewer_name = 'Reviewer' WHERE project_id = ? AND version_number = 1",
            (proj_a["project_id"],),
        )
        conn.execute(
            "UPDATE projects SET approved_version = 1 WHERE id = ?",
            (proj_a["project_id"],),
        )

    proj_c = await run_followup_meeting_pipeline(
        db=db,
        settings=settings,
        kb_client=kb_client,
        llm=llm,
        project_id=proj_a["project_id"],
        transcript_text=t_c,
        meeting_label="Meeting C",
        meeting_date="2026-10-14",
        model=model,
    )
    proj_b = await run_initial_meeting_pipeline(
        db=db,
        settings=settings,
        kb_client=kb_client,
        llm=llm,
        project_name="E-commerce Checkout",
        client_name="David Kim",
        transcript_text=t_b,
        meeting_label="Meeting B",
        meeting_date="2026-10-12",
        model=model,
    )

    reqs_a = proj_a["scope"]["agreed_requirements"]
    reqs_b = proj_b["scope"]["agreed_requirements"]
    changes_c = proj_c["change_report"]["changes"]

    cases = json.loads((ROOT / "evaluation" / "cases.json").read_text(encoding="utf-8"))
    results: list[dict] = []

    def _find_req(reqs: list[dict], kw: str) -> dict | None:
        for r in reqs:
            if kw in (r["title"] + " " + r["description"]).lower():
                return r
        return None

    for c in cases:
        cid = c["case_id"]
        passed = False
        reason = ""
        if c["kind"] == "extraction":
            pool = reqs_a if "Meeting A" in c["input"] else reqs_b
            r = _find_req(pool, c["expected_req_keyword"])
            passed = r is not None
            if not passed:
                reason = f"missing requirement '{c['expected_req_keyword']}'"
        elif c["kind"] == "diff":
            if "expected_deadline_conflict" in c:
                passed = bool(proj_c["change_report"]["deadline_change"])
                if not passed:
                    reason = "deadline change not detected"
            else:
                hit = any(
                    ch["change_type"] == c["expected_change_type"]
                    and c["expected_keyword"] in (ch["title"] + " " + ch["detail"]).lower()
                    for ch in changes_c
                )
                passed = hit
                if not passed:
                    reason = f"missing {c['expected_change_type']} for {c['expected_keyword']}"
        elif c["kind"] == "long_transcript":
            long_text = "\n".join(f"[00:00:{i:02d}] Client: Line {i}" for i in range(60))
            passed = len(chunk_transcript(long_text)) >= c["expected_min_chunks"]
        elif c["kind"] == "estimation":
            tasks = proj_a["estimate"]["tasks"]
            if "expected_ordered" in c:
                passed = all(t["low_hours"] <= t["likely_hours"] <= t["high_hours"] for t in tasks)
            else:
                cfg_h = [t["likely_hours"] for t in tasks if t["category"] == "Configuration"]
                dev_h = [t["likely_hours"] for t in tasks if t["category"] == "Backend"]
                passed = (max(cfg_h) < min(dev_h)) if (cfg_h and dev_h) else True
        elif c["kind"] == "provenance":
            passed = all(bool(r["source_quote"]) and bool(r["speaker"]) for r in reqs_a)
        elif c["kind"] == "baseline_integrity":
            passed = proj_c["change_report"]["baseline_version"] == 1
        else:
            passed = True

        results.append(
            {
                "task": "scope",
                "case_id": cid,
                "model": model,
                "latency_ms": proj_a["latency_ms"] + proj_b["latency_ms"] + proj_c["latency_ms"],
                "cost_usd": round(proj_a["cost_usd"] + proj_b["cost_usd"] + proj_c["cost_usd"], 6),
                "passed": passed,
                "failure_reason": reason,
            }
        )
    return results


async def main() -> None:
    settings = get_settings()
    llm = GeminiAgentClient(settings)
    if not llm.is_live_configured and settings.llm_mode != "mock":
        print("GEMINI_API_KEY not set. Skipping live Gemini scope evaluation.")
        print("Set GEMINI_API_KEY in .env (or LLM_MODE=mock for harness check) and re-run.")
        return

    kb_client = KnowledgeBrainClient(settings.knowledge_brain_url, settings.knowledge_api_key)
    all_rows: list[dict] = []
    for model in (settings.fast_model, settings.main_model):
        rows = await evaluate_model(model, settings, kb_client)
        all_rows.extend(rows)
        passed = sum(1 for r in rows if r["passed"])
        print(
            f"[Model {model}] Passed {passed}/{len(rows)} ({passed/len(rows):.1%}) "
            f"| Pipeline total latency: {rows[0]['latency_ms']} ms | Cost: ${rows[0]['cost_usd']:.5f}"
        )

    out_dir = ROOT / "evaluation" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_csv = out_dir / "scope_eval_results.csv"
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(all_rows[0].keys()))
        writer.writeheader()
        writer.writerows(all_rows)
    print(f"Saved results to {out_csv}")


if __name__ == "__main__":
    asyncio.run(main())
