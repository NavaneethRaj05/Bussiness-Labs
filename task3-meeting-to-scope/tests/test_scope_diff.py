from pathlib import Path
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_followup_meeting_c_diffs_against_approved_baseline(tmp_path: Path):
    t_dir = Path(__file__).resolve().parents[1] / "transcripts"
    meeting_a = (t_dir / "meeting_a_website_search.txt").read_text(encoding="utf-8")
    meeting_c = (t_dir / "meeting_c_followup_changes.txt").read_text(encoding="utf-8")

    settings = Settings(
        gemini_api_key="",
        llm_mode="mock",
        knowledge_brain_url="http://127.0.0.1:59999",
        data_dir=tmp_path,
    )
    with TestClient(create_app(custom_settings=settings)) as client:
        p = client.post(
            "/api/projects",
            json={
                "name": "Directory Search Refresh",
                "client_name": "Maya Patel",
                "meeting_label": "Meeting A",
                "transcript_text": meeting_a,
            },
        ).json()
        pid = p["project_id"]

        # Approve v1 to establish baseline
        client.post(
            f"/api/projects/{pid}/versions/1/approve",
            json={"reviewer_name": "Lead", "decision": "approved"},
        )

        # Submit Meeting C follow-up
        f = client.post(
            f"/api/projects/{pid}/followup",
            json={"transcript_text": meeting_c, "meeting_label": "Meeting C"},
        )
        assert f.status_code == 200
        diff = f.json()["change_report"]
        assert diff["baseline_version"] == 1
        assert diff["new_version"] == 2
        assert diff["deadline_change"] is not None

        types = {c["change_type"] for c in diff["changes"]}
        assert "removed" in types
        assert "out_of_scope" in types
        assert any(c["requires_extra_quote"] for c in diff["changes"])

        # Follow-up v2 must require fresh approval before send
        blocked = client.post(f"/api/projects/{pid}/versions/2/send")
        assert blocked.status_code == 409
