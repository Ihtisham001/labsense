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
        default="not_implemented_future_milestone",
        description="Authentication and RBAC enforcement are scheduled for a subsequent milestone.",
    )
    clinical_disclaimer: str = Field(
        default=(
            "LabSense is a healthcare information-management and analytics platform, "
            "not a diagnostic or treatment recommendation system."
        )
    )
    synthetic_data_only: bool = True
    database: Literal["connected", "unavailable"]
