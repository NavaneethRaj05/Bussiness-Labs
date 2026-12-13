"""Staged long-transcript analyst preserving speaker, timestamp, and exact quotes."""

from __future__ import annotations

import re
from typing import Any

from app.llm import GeminiAgentClient
from app.models import RequirementItem, TranscriptExtraction

LINE_TS_RE = re.compile(r"^\[(?P<ts>[^\]]+)\]\s*(?P<speaker>[^:]+):\s*(?P<text>.+)$")


def chunk_transcript(transcript_text: str, max_lines: int = 28, overlap_lines: int = 4) -> list[str]:
    """Split long meeting transcripts into overlapping speaker-line windows."""
    lines = [ln.strip() for ln in transcript_text.splitlines() if ln.strip()]
    if len(lines) <= max_lines:
        return ["\n".join(lines)]

    chunks: list[str] = []
    start = 0
    while start < len(lines):
        end = min(start + max_lines, len(lines))
        chunks.append("\n".join(lines[start:end]))
        if end >= len(lines):
            break
        start = max(end - overlap_lines, start + 1)
    return chunks


def _heuristic_extract_chunk(chunk_text: str, meeting_label: str) -> dict[str, Any]:
    """Deterministic fallback extractor used strictly in LLM_MODE=mock."""
    reqs: list[dict[str, Any]] = []
    decisions: list[str] = []
    open_questions: list[str] = []
    constraints: list[str] = []
    commitments: list[str] = []
    deadline: str | None = None

    for line in chunk_text.splitlines():
        m = LINE_TS_RE.match(line.strip())
        ts = m.group("ts").strip() if m else ""
        speaker = m.group("speaker").strip() if m else "Participant"
        text = m.group("text").strip() if m else line.strip()
        lower = text.lower()

        if "deadline" in lower or "launch" in lower or "november" in lower or "october" in lower or "weeks" in lower:
            if any(w in lower for w in ("by ", "before ", "target ", "move ", "weeks")):
                deadline = text
                constraints.append(text)

        if "?" in text and any(w in lower for w in ("what ", "which ", "how ", "do we", "can you confirm", "budget")):
            open_questions.append(f"[{ts}] {speaker}: {text}")

        if "client" in speaker.lower() or speaker.lower().startswith(("maya", "priya", "david", "alex")):
            # Identify actionable client feature/change lines
            action_hits = (
                "need ", "want ", "would like", "add ", "filter", "mobile", "search",
                "checkout", "notification", "payment", "stripe", "avalara", "tax",
                "drop ", "remove ", "instead", "slack", "webhook", "export", "booking",
            )
            if any(tok in lower for tok in action_hits):
                if "drop " in lower or "remove " in lower or "don't need" in lower or "cancel the" in lower:
                    decisions.append(f"Dropped/changed: {text}")
                    reqs.append(
                        {
                            "title": f"Removal/Change: {text[:55]}",
                            "description": text,
                            "source_quote": text,
                            "speaker": speaker,
                            "timestamp": ts,
                            "origin": "explicit_client_request",
                            "status": "confirmed",
                            "priority": "must_have",
                            "action_hint": "remove" if ("drop " in lower or "remove " in lower or "don't need" in lower) else "modify",
                        }
                    )
                else:
                    is_vague = any(w in lower for w in ("maybe", "better", "something like", "not sure"))
                    reqs.append(
                        {
                            "title": text[:65].rstrip(".,"),
                            "description": text,
                            "source_quote": text,
                            "speaker": speaker,
                            "timestamp": ts,
                            "origin": "explicit_client_request",
                            "status": "unclear" if is_vague else "confirmed",
                            "priority": "optional" if "maybe" in lower else "must_have",
                        }
                    )
            elif any(w in lower for w in ("we will send", "i'll send", "we can provide", "i will share")):
                commitments.append(f"{speaker}: {text}")

    return {
        "project_objective": f"Deliver updates discussed in {meeting_label}",
        "current_problem": "Client needs clearer product workflows, search/checkout reliability, and mobile usability.",
        "target_deadline": deadline,
        "requirements": reqs,
        "decisions": decisions,
        "constraints": constraints,
        "open_questions": open_questions,
        "client_commitments": commitments,
    }


SYSTEM_PROMPT = """You are the Transcript Analyst in a consulting team.
Extract structured project facts ONLY from the provided transcript chunk.
Never invent requirements, dates, or budgets not stated in the transcript.
Distinguish explicit_client_request from inferred_need.
Preserve exact source_quote, speaker, and timestamp for every requirement.
Always extract target_deadline whenever any launch date, delivery date, or schedule change is mentioned (for example "November 15" or "November 1 instead of November 15").

Return strict JSON:
{
  "project_objective": "...",
  "current_problem": "...",
  "target_deadline": "..." or null,
  "requirements": [
    {
      "title": "Short requirement name",
      "description": "Clear requirement statement",
      "source_quote": "Verbatim quote from transcript",
      "speaker": "Speaker name",
      "timestamp": "HH:MM:SS or empty",
      "origin": "explicit_client_request" | "inferred_need",
      "status": "confirmed" | "unclear" | "disputed",
      "priority": "must_have" | "should_have" | "optional"
    }
  ],
  "decisions": ["..."],
  "constraints": ["..."],
  "open_questions": ["..."],
  "client_commitments": ["..."]
}"""


async def analyze_transcript(
    *,
    transcript_text: str,
    meeting_label: str,
    llm: GeminiAgentClient,
    model: str | None = None,
) -> tuple[TranscriptExtraction, int, float, str]:
    """Run staged chunk extraction, merge duplicates, and assign stable REQ-xxx IDs."""
    chunks = chunk_transcript(transcript_text)
    merged_reqs: list[RequirementItem] = []
    seen_quotes: set[str] = set()
    decisions: list[str] = []
    constraints: list[str] = []
    open_questions: list[str] = []
    client_commitments: list[str] = []
    project_objective = f"Project scope from {meeting_label}"
    current_problem = ""
    target_deadline: str | None = None

    total_latency = 0
    total_cost = 0.0
    model_used = ""

    for idx, chunk in enumerate(chunks, start=1):
        prompt = (
            f"Meeting: {meeting_label} (Chunk {idx}/{len(chunks)})\n\n"
            f"<transcript_chunk>\n{chunk}\n</transcript_chunk>"
        )
        res = await llm.complete_json(
            system=SYSTEM_PROMPT,
            user_prompt=prompt,
            mock_factory=lambda c=chunk: _heuristic_extract_chunk(c, meeting_label),
            model=model,
            max_tokens=1600,
        )
        total_latency += res.latency_ms
        total_cost += res.cost_usd
        model_used = res.model
        d = res.data

        if idx == 1 and d.get("project_objective"):
            project_objective = str(d["project_objective"])
        if not current_problem and d.get("current_problem"):
            current_problem = str(d["current_problem"])
        if d.get("target_deadline"):
            target_deadline = str(d["target_deadline"])

        for raw in d.get("requirements", []):
            quote = str(raw.get("source_quote") or raw.get("description") or "").strip()
            norm_q = " ".join(quote.lower().split())
            if not norm_q or norm_q in seen_quotes:
                continue
            seen_quotes.add(norm_q)
            req_num = len(merged_reqs) + 1
            merged_reqs.append(
                RequirementItem(
                    req_id=f"REQ-{req_num:03d}",
                    title=str(raw.get("title") or f"Requirement {req_num}"),
                    description=str(raw.get("description") or quote),
                    source_meeting=meeting_label,
                    source_quote=quote,
                    speaker=str(raw.get("speaker") or "Client"),
                    timestamp=str(raw.get("timestamp") or ""),
                    origin=raw.get("origin", "explicit_client_request"),
                    status=raw.get("status", "unclear"),
                    priority=raw.get("priority", "should_have"),
                )
            )

        for key, target in (
            ("decisions", decisions),
            ("constraints", constraints),
            ("open_questions", open_questions),
            ("client_commitments", client_commitments),
        ):
            for item in d.get(key, []):
                s = str(item).strip()
                if s and s not in target:
                    target.append(s)

    extraction = TranscriptExtraction(
        project_objective=project_objective,
        current_problem=current_problem or "Client requested platform and workflow improvements.",
        target_deadline=target_deadline,
        requirements=merged_reqs,
        decisions=decisions,
        constraints=constraints,
        open_questions=open_questions,
        client_commitments=client_commitments,
    )
    return extraction, total_latency, round(total_cost, 6), model_used
