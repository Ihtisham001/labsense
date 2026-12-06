"""System status and API v1 readiness endpoints."""

from fastapi import APIRouter, Depends

from app.api.deps import get_app_settings
from app.core.config import Settings
from app.schemas.health import HealthResponse, SystemInfoResponse
from app.services.health_service import get_health_status, get_system_info

router = APIRouter(prefix="/system", tags=["System"])


@router.get("/health", response_model=HealthResponse, summary="API v1 health status")
def read_v1_health(settings: Settings = Depends(get_app_settings)) -> HealthResponse:
    """Return service and database readiness under the versioned API prefix."""
    return get_health_status(settings)


@router.get("/info", response_model=SystemInfoResponse, summary="Platform milestone metadata")
def read_system_info(settings: Settings = Depends(get_app_settings)) -> SystemInfoResponse:
    """Return API v1 platform metadata, synthetic-data notice, and auth milestone status."""
    return get_system_info(settings)
