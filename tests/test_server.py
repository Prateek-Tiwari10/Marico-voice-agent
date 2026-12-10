from fastapi.testclient import TestClient

from app import config
from app.server import app


def test_no_access_code_means_no_check(monkeypatch):
    monkeypatch.setattr(config, "DEMO_ACCESS_CODE", "")
    assert TestClient(app).get("/api/call-plan").status_code == 200


def test_access_code_required_when_set(monkeypatch):
    monkeypatch.setattr(config, "DEMO_ACCESS_CODE", "demo-123")
    client = TestClient(app)
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/call-plan").status_code == 401
    assert client.get("/api/call-plan", headers={"X-Access-Code": "wrong"}).status_code == 401
    assert client.get("/api/call-plan", headers={"X-Access-Code": "demo-123"}).status_code == 200
    assert client.get("/").status_code == 200


def test_failed_calls_listed(monkeypatch, tmp_path):
    from app import outcomes

    monkeypatch.setattr(config, "DEMO_ACCESS_CODE", "")
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    outcomes.save("calls", {"retailer_id": "R001", "outcome": "order_placed", "started_at": "2026-12-10T10:00:00"})
    outcomes.save("calls", {"retailer_id": "R002", "outcome": "wrong_person", "started_at": "2026-12-10T10:05:00"})
    outcomes.save("calls", {"retailer_id": "R003", "outcome": "no_order", "review_needed": True,
                            "started_at": "2026-12-10T10:10:00"})
    failed = TestClient(app).get("/api/outcomes").json()["failed"]
    assert sorted(call["retailer_id"] for call in failed) == ["R002", "R003"]
