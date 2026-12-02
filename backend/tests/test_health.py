from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app


def test_health_returns_ok():
    response = TestClient(app).get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_model_provider_defaults_to_mock(monkeypatch):
    monkeypatch.delenv("MODEL_PROVIDER", raising=False)
    assert Settings(_env_file=None).MODEL_PROVIDER == "mock"
