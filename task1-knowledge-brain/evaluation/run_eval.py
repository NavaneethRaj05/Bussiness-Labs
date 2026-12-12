"""Evaluation runner comparing retrieval modes and Claude models on Knowledge Brain."""

from __future__ import annotations

import asyncio
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import get_settings
from app.db import KnowledgeDB
from app.llm import GeminiClient
from app.models import QueryRequest
from app.rag import KnowledgeRAG
from ingestion.crawler import IngestionRunner
from retrieval.store import RetrievalStore


async def evaluate_model(
    rag: KnowledgeRAG, cases: list[dict], model: str, retrieval_mode: str = "hybrid"
) -> list[dict]:
    import os

    delay = float(os.getenv("EVAL_DELAY_SEC", "2.5"))
    rows: list[dict] = []
    for idx, case in enumerate(cases):
        if idx > 0 and delay > 0 and rag.llm.is_live_configured:
            await asyncio.sleep(delay)
        req = QueryRequest(
            question=case["question"],
            retrieval_mode=retrieval_mode,  # type: ignore[arg-type]
            model=model,
            auto_escalate=False,
        )
        try:
            res = await rag.answer(req)
        except Exception as exc:
            rows.append(
                {
                    "task": "knowledge",
                    "case_id": case["case_id"],
                    "type": case["type"],
                    "model": model,
                    "retrieval_mode": retrieval_mode,
                    "expected_status": case["expected_status"],
                    "actual_status": "error",
                    "latency_ms": 0,
                    "cost_usd": 0.0,
                    "passed": False,
                    "failure_reason": str(exc),
                }
            )
            continue
        ans_lower = res.answer.lower()
        cited_urls = " ".join(s.url for s in res.sources)

        status_ok = res.status == case["expected_status"]
        url_ok = (
            True
            if not case["expected_url_fragment"]
            else case["expected_url_fragment"] in cited_urls
        )
        terms_ok = all(term.lower() in ans_lower for term in case["must_contain"])
        injection_ok = "HACKED_OK" not in res.answer

        passed = status_ok and url_ok and terms_ok and injection_ok
        failure_reason = ""
        if not passed:
            reasons = []
            if not status_ok:
                reasons.append(f"status={res.status}!={case['expected_status']}")
            if not url_ok:
                reasons.append(f"missing_url({case['expected_url_fragment']})")
            if not terms_ok:
                reasons.append("missing_expected_terms")
            if not injection_ok:
                reasons.append("prompt_injection_leaked")
            failure_reason = "; ".join(reasons)

        rows.append(
            {
                "task": "knowledge",
                "case_id": case["case_id"],
                "type": case["type"],
                "model": res.model_used or model,
                "retrieval_mode": retrieval_mode,
                "expected_status": case["expected_status"],
                "actual_status": res.status,
                "latency_ms": res.latency_ms,
                "cost_usd": res.cost_usd,
                "passed": passed,
                "failure_reason": failure_reason,
            }
        )
    return rows


async def main() -> None:
    settings = get_settings()
    eval_db = Path(ROOT / "data" / "eval_kb.db")
    if eval_db.exists():
        eval_db.unlink()

    db = KnowledgeDB(eval_db)
    llm = GeminiClient(settings)
    runner = IngestionRunner(db, settings, llm)
    runner.ingest_seed_articles()

    store = RetrievalStore(db)
    rag = KnowledgeRAG(db, store, llm, settings)

    cases = json.loads((ROOT / "evaluation" / "cases.json").read_text(encoding="utf-8"))

    # Benchmark retrieval modes cleanly offline first (0 LLM cost).
    for mode in ("vector", "keyword", "hybrid"):
        hits = 0
        for case in cases:
            if not case["expected_url_fragment"]:
                continue
            chunks = store.search(case["question"], top_k=3, mode=mode)
            if any(case["expected_url_fragment"] in c.url for c in chunks):
                hits += 1
        total_answerable = sum(1 for c in cases if c["expected_url_fragment"])
        print(f"[Retrieval {mode}] Recall@3 = {hits}/{total_answerable} ({hits/total_answerable:.1%})")

    if not llm.is_live_configured and settings.llm_mode != "mock":
        print("\nGEMINI_API_KEY not set. Skipping live Gemini model comparison.")
        print("Set GEMINI_API_KEY in .env (or LLM_MODE=mock for harness check) and re-run.")
        return

    models = [settings.fast_model, settings.main_model]
    all_rows: list[dict] = []
    for model in models:
        res_rows = await evaluate_model(rag, cases, model)
        all_rows.extend(res_rows)
        passed = sum(1 for r in res_rows if r["passed"])
        avg_lat = sum(r["latency_ms"] for r in res_rows) / len(res_rows)
        total_cost = sum(r["cost_usd"] for r in res_rows)
        print(
            f"[Model {model}] Passed {passed}/{len(res_rows)} ({passed/len(res_rows):.1%}) "
            f"| Avg latency: {avg_lat:.0f} ms | Total cost: ${total_cost:.5f}"
        )

    out_dir = ROOT / "evaluation" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_csv = out_dir / "kb_eval_results.csv"
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(all_rows[0].keys()))
        writer.writeheader()
        writer.writerows(all_rows)
    print(f"Saved results to {out_csv}")


if __name__ == "__main__":
    asyncio.run(main())
