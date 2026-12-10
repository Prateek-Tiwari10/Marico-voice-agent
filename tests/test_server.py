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
