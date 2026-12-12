from pathlib import Path
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from agents.transcript_analyst import chunk_transcript


def _make_client(tmp_path: Path) -> TestClient:
    settings = Settings(
        gemini_api_key="",
        llm_mode="mock",
        knowledge_brain_url="http://127.0.0.1:59999",
        data_dir=tmp_path,
    )
    return TestClient(create_app(custom_settings=settings))


def test_long_transcript_chunking_preserves_overlap():
    lines = "\n".join(f"[00:00:{i:02d}] Client (Maya): Requirement item {i}" for i in range(65))
    chunks = chunk_transcript(lines, max_lines=25, overlap_lines=5)
    assert len(chunks) == 3
    assert "Requirement item 24" in chunks[0]
    assert "Requirement item 24" in chunks[1]


def test_create_project_and_human_approval_gate(tmp_path: Path):
    transcript = Path(__file__).resolve().parents[1] / "transcripts" / "meeting_a_website_search.txt"
    text = transcript.read_text(encoding="utf-8")

    with _make_client(tmp_path) as client:
        res = client.post(
            "/api/projects",
            json={
                "name": "Search & Mobile Refresh",
                "client_name": "Maya Patel",
                "meeting_label": "Meeting A",
                "transcript_text": text,
            },
        )
        assert res.status_code == 201
        data = res.json()
        pid = data["project_id"]
        assert data["approval_status"] == "pending_approval"
        assert len(data["scope"]["agreed_requirements"]) >= 3
        assert all(
            t["low_hours"] <= t["likely_hours"] <= t["high_hours"]
            for t in data["estimate"]["tasks"]
        )

        # Unapproved proposal must be blocked from sending (409).
        blocked = client.post(f"/api/projects/{pid}/versions/1/send")
        assert blocked.status_code == 409

        # Approve baseline
        app_res = client.post(
            f"/api/projects/{pid}/versions/1/approve",
            json={"reviewer_name": "Akshay", "decision": "approved", "notes": "Baseline approved"},
        )
        assert app_res.status_code == 200
        assert app_res.json()["approval_status"] == "approved"

        # Now sending succeeds
        sent = client.post(f"/api/projects/{pid}/versions/1/send")
        assert sent.status_code == 200
        assert sent.json()["delivery"] == "simulated"
