"""Tenant-, consent-, and self-access-enforced AI laboratory intelligence API endpoints."""

import uuid

from fastapi import APIRouter, Body, Depends, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_app_settings,
    get_current_user,
    get_db_session,
    get_optional_organization_id,
    get_request_ip_hash,
)
from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.rate_limit import enforce_ai_summary_rate_limit
from app.models.user import User
from app.repositories.patient_repository import PatientRepository
from app.schemas.ai_summary import (
    AiSummaryListResponse,
    AiSummaryResponse,
    GenerateAiSummaryRequest,
)
from app.services.ai_summary_service import (
    delete_ai_summary_by_id,
    generate_patient_ai_summary,
    get_ai_summary_by_id,
    list_patient_ai_summaries,
)

router = APIRouter(prefix="/ai-summaries", tags=["ai-intelligence"])


def _resolve_self_patient_id(db: Session, current_user: User) -> uuid.UUID:
    patient = PatientRepository(db).get_by_user_id(current_user.id)
    if patient is None:
        raise AppError(
            "No active patient profile is linked to this account.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="patient_profile_not_found",
        )
    return patient.id


@router.post(
    "/patients/me",
    response_model=AiSummaryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate an evidence-grounded AI educational summary for own verified labs",
)
def generate_my_ai_summary_endpoint(
    request: Request,
    payload: GenerateAiSummaryRequest | None = Body(default=None),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> AiSummaryResponse:
    """Generate and persist a traceable AI educational summary for the signed-in patient."""
    enforce_ai_summary_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
    )
    own_patient_id = _resolve_self_patient_id(db, current_user)
    return generate_patient_ai_summary(
        db,
        settings=settings,
        current_user=current_user,
        patient_id=own_patient_id,
        request=payload or GenerateAiSummaryRequest(),
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/patients/{patient_id}",
    response_model=AiSummaryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate an evidence-grounded AI educational summary for a consented patient",
)
def generate_patient_ai_summary_endpoint(
    patient_id: uuid.UUID,
    request: Request,
    payload: GenerateAiSummaryRequest | None = Body(default=None),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> AiSummaryResponse:
    """Generate and persist a traceable AI educational summary within clinical consent scope."""
    enforce_ai_summary_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
    )
    return generate_patient_ai_summary(
        db,
        settings=settings,
        current_user=current_user,
        patient_id=patient_id,
        request=payload or GenerateAiSummaryRequest(),
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/me",
    response_model=AiSummaryListResponse,
    summary="List active AI educational summaries for the authenticated patient",
)
def list_my_ai_summaries_endpoint(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> AiSummaryListResponse:
    """List non-deleted, non-expired AI summaries strictly for own patient profile."""
    own_patient_id = _resolve_self_patient_id(db, current_user)
    return list_patient_ai_summaries(
        db,
        current_user=current_user,
        patient_id=own_patient_id,
        organization_id_header=organization_id_header,
        offset=offset,
        limit=limit,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/{patient_id}",
    response_model=AiSummaryListResponse,
    summary="List active AI educational summaries for an authorized patient",
)
def list_patient_ai_summaries_endpoint(
    patient_id: uuid.UUID,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> AiSummaryListResponse:
    """List non-deleted, non-expired AI summaries within tenant/consent scope."""
    return list_patient_ai_summaries(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        offset=offset,
        limit=limit,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/{summary_id}",
    response_model=AiSummaryResponse,
    summary="Retrieve one evidence-grounded AI educational summary",
)
def get_ai_summary_endpoint(
    summary_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> AiSummaryResponse:
    """Fetch a generated AI summary after re-verifying tenant and consent authorization."""
    return get_ai_summary_by_id(
        db,
        current_user=current_user,
        summary_id=summary_id,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.delete(
    "/{summary_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a generated AI educational summary and purge stored narrative payload",
)
def delete_ai_summary_endpoint(
    summary_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> Response:
    """Soft-delete and wipe AI summary JSON content within authorization scope."""
    delete_ai_summary_by_id(
        db,
        current_user=current_user,
        summary_id=summary_id,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
