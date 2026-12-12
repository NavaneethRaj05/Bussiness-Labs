from pathlib import Path
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _make_test_client(tmp_path: Path) -> TestClient:
    settings = Settings(
        gemini_api_key="",
        llm_mode="mock",
        api_key="test-key",
        data_dir=tmp_path,
    )
    app = create_app(custom_settings=settings)
    # Seed manually for TestClient without relying on lifespan order edge cases.
    client = TestClient(app)
    return client


def test_health_and_seed_query_flow(tmp_path: Path):
    # Copy seed_articles.json into tmp_path so create_app loads it cleanly
    real_seed = Path(__file__).resolve().parents[1] / "data" / "seed_articles.json"
    (tmp_path / "seed_articles.json").write_text(real_seed.read_text(encoding="utf-8"), encoding="utf-8")

    with _make_test_client(tmp_path) as client:
        h = client.get("/health")
        assert h.status_code == 200
        assert h.json()["active_articles"] == 10

        res = client.post(
            "/query",
            headers={"X-API-Key": "test-key"},
            json={"question": "How do I refund a payment and cancel a subscription?"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "answered"
        assert body["needs_human"] is False
        assert len(body["sources"]) >= 1
        assert "refund" in body["answer"].lower()


def test_unanswerable_creates_escalation_and_expert_resolution_feeds_memory(tmp_path: Path):
    real_seed = Path(__file__).resolve().parents[1] / "data" / "seed_articles.json"
    (tmp_path / "seed_articles.json").write_text(real_seed.read_text(encoding="utf-8"), encoding="utf-8")

    with _make_test_client(tmp_path) as client:
        res = client.post(
            "/query",
            headers={"X-API-Key": "test-key"},
            json={"question": "How do I enable quantum teleportation billing mode?"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "insufficient_evidence"
        assert body["needs_human"] is True
        esc_id = body["escalation_id"]
        assert esc_id is not None

        resolve = client.post(
            f"/escalations/{esc_id}/resolve",
            headers={"X-API-Key": "test-key"},
            json={
                "expert_name": "Priya Nair",
                "expert_answer": "Quantum teleportation billing mode is an internal custom flag enabled only by engineering.",
                "supporting_url": "https://support.brilliantdirectories.com/internal/billing",
                "expires_days": 90,
            },
        )
        assert resolve.status_code == 200
        assert resolve.json()["status"] == "resolved"

        follow_up = client.post(
            "/query",
            headers={"X-API-Key": "test-key"},
            json={"question": "How do I enable quantum teleportation billing mode?"},
        )
        assert follow_up.status_code == 200
        f_body = follow_up.json()
        assert any("Expert Answer" in s["title"] for s in f_body["sources"])


def test_invalid_api_key_rejected(tmp_path: Path):
    real_seed = Path(__file__).resolve().parents[1] / "data" / "seed_articles.json"
    (tmp_path / "seed_articles.json").write_text(real_seed.read_text(encoding="utf-8"), encoding="utf-8")

    with _make_test_client(tmp_path) as client:
        res = client.post(
            "/query",
            headers={"X-API-Key": "wrong-key"},
            json={"question": "How do I connect Stripe?"},
        )
        assert res.status_code == 401
