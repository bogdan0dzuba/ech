from fastapi.testclient import TestClient

from echo_api.main import app


def test_health_returns_release_version(monkeypatch):
    monkeypatch.setenv("ECHO_VERSION", "a" * 40)
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "b" * 40}


def test_health_has_development_default(monkeypatch):
    monkeypatch.delenv("ECHO_VERSION", raising=False)
    assert TestClient(app).get("/health").json()["version"] == "development"
