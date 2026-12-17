"""Pydantic response schemas for health and system metadata endpoints."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """Response payload for service liveness and database connectivity."""

    status: Literal["ok", "degraded"]
    service: str
    version: str
    environment: str
    database: Literal["connected", "unavailable"]
    timestamp: datetime


class SystemInfoResponse(BaseModel):
    """API v1 metadata and milestone readiness status."""

    api_version: str = "v1"
    service: str
    environment: str
    authentication_status: str = Field(
        default="jwt_argon2_active_rbac_foundation",
        description=(
            "JWT/Argon2id authentication active; patient consent enforcement is scheduled next."
        ),
    )
    clinical_disclaimer: str = Field(
        default=(
            "LabSense is a healthcare information-management and analytics platform, "
            "not a diagnostic or treatment recommendation system."
        )
    )
    synthetic_data_only: bool = True
    database: Literal["connected", "unavailable"]
    migrations_up_to_date: bool = False
    alembic_revision: str | None = None
    object_storage_status: str = "unconfigured"
    malware_scanner_active: bool = False
    malware_scanner_status: str = "disabled_dev"
    redis_broker_status: Literal["connected", "unavailable", "not_configured"] = "not_configured"
    celery_workers_online: int = 0
    celery_beat_status: str = "disabled"
    retention_scheduler_enabled: bool = False


class ReadinessResponse(BaseModel):
    """Strict non-PHI dependency readiness status (returns 503 if not_ready)."""

    status: Literal["ready", "not_ready"]
    service: str
    version: str
    environment: str
    database: Literal["connected", "unavailable"]
    migrations: Literal["up_to_date", "behind_head", "uninitialized", "unavailable"]
    alembic_revision: str | None = None
    alembic_head: str | None = None
    object_storage: str
    redis_broker: Literal["connected", "unavailable", "not_required"]
    celery_workers: str
    celery_beat: str
    malware_scanner: str
    timestamp: datetime
