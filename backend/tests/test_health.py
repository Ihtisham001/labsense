"""Tests for root health check, CORS headers, request IDs, and error handling."""

from unittest.mock import patch

from fastapi.testclient import TestClient


def test_health_endpoint_when_db_connected(client: TestClient) -> None:
    with patch("app.services.health_service.check_database_connection", return_value=True):
        response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["database"] == "connected"
    assert payload["service"] == "LabSense API"
    assert "timestamp" in payload
    assert "X-Request-ID" in response.headers


def test_health_endpoint_when_db_unavailable(client: TestClient) -> None:
    with patch("app.services.health_service.check_database_connection", return_value=False):
        response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "degraded"
    assert payload["database"] == "unavailable"


def test_cors_allows_configured_origin(client: TestClient) -> None:
    with patch("app.services.health_service.check_database_connection", return_value=True):
        response = client.get("/health", headers={"Origin": "http://localhost:3000"})

    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "http://localhost:3000"


def test_unknown_route_returns_structured_error(client: TestClient) -> None:
    response = client.get("/api/v1/does-not-exist")

    assert response.status_code == 404
    payload = response.json()
    assert payload["error"]["code"] == "http_404"
    assert "request_id" in payload["error"]
