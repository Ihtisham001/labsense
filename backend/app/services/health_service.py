"""Health and system status service logic."""

from datetime import UTC, datetime

from app.core.config import Settings
from app.core.database import check_database_connection
from app.schemas.health import HealthResponse, SystemInfoResponse


def get_health_status(settings: Settings) -> HealthResponse:
    """Build current health status including non-fatal PostgreSQL probe."""
    db_connected = check_database_connection()
    return HealthResponse(
        status="ok" if db_connected else "degraded",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.environment,
        database="connected" if db_connected else "unavailable",
        timestamp=datetime.now(UTC),
    )


def get_system_info(settings: Settings) -> SystemInfoResponse:
    """Return API v1 platform metadata and milestone status."""
    db_connected = check_database_connection()
    return SystemInfoResponse(
        service=settings.app_name,
        environment=settings.environment,
        database="connected" if db_connected else "unavailable",
    )
