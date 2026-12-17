"""System status and API v1 readiness endpoints."""

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_app_settings, get_db_session, require_roles
from app.core.config import Settings
from app.models.user import User, UserRole
from app.schemas.health import HealthResponse, ReadinessResponse, SystemInfoResponse
from app.services.health_service import get_health_status, get_readiness_status, get_system_info
from app.services.retention_service import run_scheduled_retention_cleanup

router = APIRouter(prefix="/system", tags=["System"])


class RetentionCleanupResponse(BaseModel):
    sessions_purged: int
    refresh_tokens_purged: int
    mfa_challenges_purged: int
    security_tokens_purged: int
    ai_payloads_wiped: int
    ai_summaries_skipped_legal_hold: int = 0
    documents_physically_purged: int
    documents_skipped_legal_hold: int
    ocr_jobs_scrubbed: int
    inbound_quarantine_purged: int = 0
    inbound_quarantine_skipped_legal_hold: int = 0
    reports_purged: int = 0
    reports_skipped_legal_hold: int = 0
    reports_storage_retried_purged: int = 0
    audit_logs_deleted: int
    skipped_locked: bool = False


@router.get("/health", response_model=HealthResponse, summary="API v1 liveness health status")
def read_v1_health(settings: Settings = Depends(get_app_settings)) -> HealthResponse:
    """Return service and database liveness under the versioned API prefix."""
    return get_health_status(settings)


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    summary="Strict dependency readiness check (200 ready / 503 not_ready)",
)
def read_v1_readiness(settings: Settings = Depends(get_app_settings)) -> JSONResponse:
    """Verify database, migrations, object storage, Redis, workers, Beat, and AV scanner."""
    payload, is_ready = get_readiness_status(settings)
    return JSONResponse(
        status_code=status.HTTP_200_OK if is_ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        content=payload.model_dump(mode="json"),
    )


@router.get("/info", response_model=SystemInfoResponse, summary="Platform milestone metadata")
def read_system_info(settings: Settings = Depends(get_app_settings)) -> SystemInfoResponse:
    """Return API v1 platform metadata, synthetic-data notice, and auth milestone status."""
    return get_system_info(settings)


@router.post(
    "/retention/cleanup",
    response_model=RetentionCleanupResponse,
    summary="Execute idempotent retention cleanup respecting legal holds and audit immutability",
)
def trigger_retention_cleanup(
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> RetentionCleanupResponse:
    summary = run_scheduled_retention_cleanup(
        db,
        settings=settings,
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
    )
    return RetentionCleanupResponse(**summary.__dict__)
