"""Google Gemini REST API wrapper with retries, cost accounting, vision, and test stub."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"

# USD per 1M tokens (input, output including thinking tokens)
MODEL_PRICING: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.5-flash": (0.75, 3.75),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-flash-lite-latest": (0.30, 2.50),
    "gemini-flash-latest": (0.75, 3.75),
}


@dataclass
class LLMResult:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: int


def compute_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = MODEL_PRICING.get(model, (0.75, 3.75))
    return round((input_tokens * in_rate + output_tokens * out_rate) / 1_000_000, 6)


class GeminiClient:
    """Calls Google Gemini generateContent API with exponential backoff retries."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @property
    def is_live_configured(self) -> bool:
        return self.settings.llm_mode == "gemini" and bool(self.settings.gemini_api_key)

    async def complete(
        self,
        *,
        system: str,
        user_content: str | list[dict[str, Any]],
        model: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
    ) -> LLMResult:
        chosen_model = model or self.settings.main_model
        started = time.perf_counter()

        if self.settings.llm_mode == "mock":
            text = self._mock_response(user_content)
            elapsed = int((time.perf_counter() - started) * 1000)
            return LLMResult(
                text=text,
                model=f"{chosen_model} (mock)",
                input_tokens=180,
                output_tokens=90,
                cost_usd=0.0,
                latency_ms=elapsed,
            )

        if not self.settings.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")

        parts = (
            [{"text": user_content}]
            if isinstance(user_content, str)
            else user_content
        )

        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": temperature,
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
                async with httpx.AsyncClient(timeout=45.0) as client:
                    resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code == 429:
                    retry_after = float(resp.headers.get("retry-after", "10"))
                    if attempt < 3:
                        await asyncio.sleep(min(max(retry_after, 5.0 * (attempt + 1)), 35.0))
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
                data = resp.json()
                candidates = data.get("candidates", [])
                resp_parts = (
                    candidates[0].get("content", {}).get("parts", [])
                    if candidates
                    else []
                )
                text_parts = [p.get("text", "") for p in resp_parts if p.get("text")]
                usage = data.get("usageMetadata", {})
                in_tok = int(usage.get("promptTokenCount", 0))
                out_tok = int(usage.get("candidatesTokenCount", 0)) + int(
                    usage.get("thoughtsTokenCount", 0)
                )
                elapsed = int((time.perf_counter() - started) * 1000)
                return LLMResult(
                    text="\n".join(text_parts).strip(),
                    model=chosen_model,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cost_usd=compute_cost(chosen_model, in_tok, out_tok),
                    latency_ms=elapsed,
                )
            except (httpx.TimeoutException, httpx.HTTPStatusError, httpx.NetworkError) as exc:
                last_err = exc
                if attempt < 2:
                    await asyncio.sleep(1.0 * (2**attempt))
            except Exception as exc:
                last_err = exc
                break

        raise RuntimeError(f"Gemini request failed: {last_err}")

    async def describe_image(
        self,
        *,
        image_path: Path,
        article_title: str,
        surrounding_text: str,
        model: str | None = None,
    ) -> tuple[str, str]:
        """Extract visible UI labels, button text, and uncertainty from a screenshot."""
        if self.settings.llm_mode == "mock":
            return (
                f"Mock UI screenshot for {article_title}: shows admin menu and settings fields.",
                "",
            )

        if not self.settings.gemini_api_key or not image_path.is_file():
            return ("", "Image could not be inspected (missing API key or file)")

        raw_bytes = image_path.read_bytes()
        if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            media_type = "image/png"
        elif raw_bytes.startswith(b"\xff\xd8\xff"):
            media_type = "image/jpeg"
        elif raw_bytes.startswith(b"GIF8"):
            media_type = "image/gif"
        elif raw_bytes.startswith(b"RIFF") and raw_bytes[8:12] == b"WEBP":
            media_type = "image/webp"
        else:
            media_type = "image/png"

        b64 = base64.b64encode(raw_bytes).decode("ascii")
        prompt = (
            f"Article title: {article_title}\n"
            f"Nearby article text: {surrounding_text[:400]}\n\n"
            "Describe what is visible in this software screenshot so a support agent can answer questions.\n"
            "List exact menu paths, button labels, field names, and toggle states you can clearly read.\n"
            "If any label is blurry, cropped, or ambiguous, state that explicitly in uncertainty.\n"
            'Return strict JSON: {"description": "...", "uncertainty": "..."}'
        )

        res = await self.complete(
            system="You transcribe software help-center screenshots accurately without guessing unreadable text.",
            user_content=[
                {
                    "inlineData": {
                        "mimeType": media_type,
                        "data": b64,
                    }
                },
                {"text": prompt},
            ],
            model=model or self.settings.fast_model,
            max_tokens=450,
        )
        parsed = extract_json_object(res.text)
        return (
            str(parsed.get("description", res.text)).strip(),
            str(parsed.get("uncertainty", "")).strip(),
        )

    @staticmethod
    def _mock_response(user_content: str | list[dict[str, Any]]) -> str:
        """Deterministic offline responder used strictly in automated tests."""
        text = user_content if isinstance(user_content, str) else str(user_content)
        if "NO_EVIDENCE_MARKER" in text or (
            "teleportation" in text.lower() and "Approved Expert Answer:" not in text
        ):
            return json.dumps(
                {
                    "answer": "The knowledge base does not contain documentation covering this topic.",
                    "status": "insufficient_evidence",
                    "cited_chunk_ids": [],
                    "confidence": 0.15,
                    "uncertainty_notes": "No matching article section found.",
                }
            )
        chunk_ids: list[str] = []
        marker = 'chunk id="'
        pos = 0
        while True:
            idx = text.find(marker, pos)
            if idx == -1:
                break
            end = text.find('"', idx + len(marker))
            if end != -1:
                chunk_ids.append(text[idx + len(marker) : end])
            pos = idx + len(marker)
            if len(chunk_ids) >= 2:
                break

        snippet = "Follow the documented admin settings steps in the referenced article."
        if chunk_ids:
            body_start = text.find(">", text.find(f'chunk id="{chunk_ids[0]}"')) + 1
            body_end = text.find("</chunk>", body_start)
            if body_start > 0 and body_end > body_start:
                raw_chunk = text[body_start:body_end].strip().replace("\n", " ")
                snippet = raw_chunk[:280]

        return json.dumps(
            {
                "answer": snippet,
                "status": "answered",
                "cited_chunk_ids": chunk_ids,
                "confidence": 0.84 if chunk_ids else 0.25,
                "uncertainty_notes": "",
            }
        )


def extract_json_object(raw: str) -> dict[str, Any]:
    """Parse JSON from a model reply even if wrapped in markdown fences."""
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        data = json.loads(cleaned)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                data = json.loads(cleaned[start : end + 1])
                return data if isinstance(data, dict) else {}
            except json.JSONDecodeError:
                return {}
        return {}
