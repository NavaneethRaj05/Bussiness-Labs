"""HTTP client for Task 1 Knowledge Brain API (no shared internal code imports)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import httpx


@dataclass
class KnowledgeEvidence:
    ok: bool
    unavailable: bool
    status: str
    answer: str
    sources: list[dict] = field(default_factory=list)
    confidence: float = 0.0
    needs_human: bool = True
    error_message: str = ""


class KnowledgeBrainClient:
    def __init__(self, base_url: str, api_key: str, timeout: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    async def check_health(self) -> dict:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(f"{self.base_url}/health")
            if resp.status_code != 200:
                return {"healthy": False, "detail": f"HTTP {resp.status_code}"}
            data = resp.json()
            return {"healthy": data.get("status") == "ok", "detail": data}
        except Exception as exc:
            return {"healthy": False, "detail": str(exc)}

    async def query(self, question: str, context: str = "") -> KnowledgeEvidence:
        last_err = "Knowledge Brain request failed"
        timeout_cfg = httpx.Timeout(self.timeout, connect=2.0)
        for attempt in range(2):
            try:
                async with httpx.AsyncClient(timeout=timeout_cfg) as client:
                    resp = await client.post(
                        f"{self.base_url}/query",
                        headers={"X-API-Key": self.api_key},
                        json={
                            "question": question,
                            "context": context,
                            "top_k": 5,
                            "retrieval_mode": "hybrid",
                            "auto_escalate": True,
                        },
                    )
                if resp.status_code >= 500 and attempt == 0:
                    await asyncio.sleep(0.6)
                    continue
                if resp.status_code != 200:
                    return KnowledgeEvidence(
                        ok=False,
                        unavailable=True,
                        status="service_error",
                        answer="",
                        error_message=f"HTTP {resp.status_code}",
                    )
                data = resp.json()
                return KnowledgeEvidence(
                    ok=True,
                    unavailable=False,
                    status=data.get("status", "insufficient_evidence"),
                    answer=data.get("answer", ""),
                    sources=data.get("sources", []),
                    confidence=float(data.get("confidence", 0.0)),
                    needs_human=bool(data.get("needs_human", False)),
                )
            except Exception as exc:
                last_err = str(exc)
                if attempt == 0:
                    await asyncio.sleep(0.5)

        return KnowledgeEvidence(
            ok=False,
            unavailable=True,
            status="service_error",
            answer="",
            error_message=f"Knowledge service unavailable ({last_err})",
        )
