"""Google Gemini client for Task 3 multi-agent orchestration."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from app.config import Settings

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"

MODEL_PRICING: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.5-flash": (0.75, 3.75),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-flash-lite-latest": (0.30, 2.50),
    "gemini-flash-latest": (0.75, 3.75),
}


@dataclass
class AgentLLMResult:
    data: dict[str, Any]
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: int


def compute_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = MODEL_PRICING.get(model, (0.75, 3.75))
    return round((input_tokens * in_rate + output_tokens * out_rate) / 1_000_000, 6)


def parse_json_payload(raw: str) -> dict[str, Any]:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        obj = json.loads(cleaned)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                obj = json.loads(cleaned[start : end + 1])
                return obj if isinstance(obj, dict) else {}
            except json.JSONDecodeError:
                return {}
        return {}


class GeminiAgentClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @property
    def is_live_configured(self) -> bool:
        return self.settings.llm_mode == "gemini" and bool(self.settings.gemini_api_key)

    async def complete_json(
        self,
        *,
        system: str,
        user_prompt: str,
        mock_factory: Callable[[], dict[str, Any]],
        model: str | None = None,
        max_tokens: int = 2400,
    ) -> AgentLLMResult:
        chosen_model = model or self.settings.main_model
        started = time.perf_counter()

        if self.settings.llm_mode == "mock":
            elapsed = int((time.perf_counter() - started) * 1000)
            return AgentLLMResult(
                data=mock_factory(),
                model=f"{chosen_model} (mock)",
                input_tokens=420,
                output_tokens=240,
                cost_usd=0.0,
                latency_ms=elapsed,
            )

        if not self.settings.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")

        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": max_tokens,
                "responseMimeType": "application/json",
            },
        }
        url = f"{GEMINI_BASE_URL}/{chosen_model}:generateContent"
        headers = {
            "x-goog-api-key": self.settings.gemini_api_key,
            "content-type": "application/json",
        }

        last_err: Exception | None = None
        for attempt in range(4):
            try:
                async with httpx.AsyncClient(timeout=60.0) as client:
                    resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code == 429:
                    retry_after = float(resp.headers.get("retry-after", "10"))
                    if attempt < 3:
                        await asyncio.sleep(min(max(retry_after, 6.0 * (attempt + 1)), 35.0))
                        continue
                    raise RuntimeError(f"Gemini HTTP 429 rate limit: {resp.text[:200]}")
                if resp.status_code in (500, 502, 503, 504):
                    raise httpx.HTTPStatusError(
                        f"Transient HTTP {resp.status_code}",
                        request=resp.request,
                        response=resp,
                    )
                if resp.status_code >= 400:
                    raise RuntimeError(f"Gemini HTTP {resp.status_code}: {resp.text[:300]}")
                body = resp.json()
                candidates = body.get("candidates", [])
                resp_parts = (
                    candidates[0].get("content", {}).get("parts", [])
                    if candidates
                    else []
                )
                text_parts = [p.get("text", "") for p in resp_parts if p.get("text")]
                usage = body.get("usageMetadata", {})
                in_tok = int(usage.get("promptTokenCount", 0))
                out_tok = int(usage.get("candidatesTokenCount", 0)) + int(
                    usage.get("thoughtsTokenCount", 0)
                )
                elapsed = int((time.perf_counter() - started) * 1000)
                parsed = parse_json_payload("\n".join(text_parts))
                if not parsed:
                    raise ValueError("Model returned non-JSON payload")
                return AgentLLMResult(
                    data=parsed,
                    model=chosen_model,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cost_usd=compute_cost(chosen_model, in_tok, out_tok),
                    latency_ms=elapsed,
                )
            except (httpx.TimeoutException, httpx.HTTPStatusError, httpx.NetworkError, ValueError) as exc:
                last_err = exc
                if attempt < 2:
                    await asyncio.sleep(1.0 * (2**attempt))
            except Exception as exc:
                last_err = exc
                break

        raise RuntimeError(f"Gemini agent call failed: {last_err}")
