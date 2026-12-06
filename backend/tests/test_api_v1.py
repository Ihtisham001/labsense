"""Tests for API v1 system endpoints and structured logging redaction."""

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.logging import _redact_mapping


def test_api_v1_system_health(client: TestClient) -> None:
    with patch("app.services.health_service.check_database_connection", return_value=True):
        response = client.get("/api/v1/system/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_api_v1_system_info_marks_auth_as_future_milestone(client: TestClient) -> None:
    with patch("app.services.health_service.check_database_connection", return_value=True):
        response = client.get("/api/v1/system/info")

    assert response.status_code == 200
    data = response.json()
    assert data["api_version"] == "v1"
    assert data["authentication_status"] == "not_implemented_future_milestone"
    assert data["synthetic_data_only"] is True
    assert "not a diagnostic or treatment recommendation system" in data["clinical_disclaimer"]


def test_log_redaction_masks_sensitive_fields() -> None:
    sample = {
        "patient_name": "Synthetic Patient",
        "email": "demo@example.org",
        "nested": {"aadhaar": "1234-5678-9012", "action": "report.read"},
        "status": "ok",
    }
    redacted = _redact_mapping(sample)
    assert redacted["patient_name"] == "[REDACTED]"
    assert redacted["email"] == "[REDACTED]"
    assert redacted["nested"]["aadhaar"] == "[REDACTED]"
    assert redacted["nested"]["action"] == "report.read"
    assert redacted["status"] == "ok"


def test_settings_parses_comma_separated_cors_origins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
    loaded = Settings()
    assert loaded.cors_origins == ["http://localhost:3000", "http://127.0.0.1:3000"]
