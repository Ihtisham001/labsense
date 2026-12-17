"""Tenant- and consent-enforced longitudinal PDF report generation and download endpoints."""

import re
import uuid
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, Query, Request, status
from fastapi.responses import StreamingResponse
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
from app.core.rate_limit import enforce_report_generate_rate_limit
from app.models.user import User
from app.repositories.patient_repository import PatientRepository
from app.schemas.report import (
    GeneratedReportLegalHoldRequest,
    GeneratedReportLegalHoldResponse,
    GeneratedReportListResponse,
    GeneratedReportResponse,
    GenerateLongitudinalReportRequest,
)
from app.services.analytics_service import DEFAULT_ANALYTICS_PURPOSE
from app.services.report_service import (
    delete_generated_report,
    generate_longitudinal_report,
    get_generated_report_metadata,
    list_generated_reports_for_patient,
    prepare_generated_report_download,
    set_generated_report_legal_hold,
)

router = APIRouter(prefix="/reports", tags=["longitudinal-reports"])

_HEADER_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _build_attachment_disposition(filename: str) -> str:
    ascii_fallback = _HEADER_FILENAME_SAFE_RE.sub("_", filename).strip("._") or "report.pdf"
    encoded = quote(filename, safe="")
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"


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
    response_model=GeneratedReportResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate an authorized longitudinal PDF report for the signed-in patient",
)
def generate_my_longitudinal_report_endpoint(
    request: Request,
    payload: GenerateLongitudinalReportRequest = Body(
        default_factory=GenerateLongitudinalReportRequest
    ),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> GeneratedReportResponse:
    """Generate and privately store a longitudinal PDF report for the owning patient."""
    enforce_report_generate_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
    )
    own_patient_id = _resolve_self_patient_id(db, current_user)
    return generate_longitudinal_report(
        db,
        settings=settings,
        current_user=current_user,
        patient_id=own_patient_id,
        request=payload,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/patients/{patient_id}",
    response_model=GeneratedReportResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate a longitudinal PDF report for an authorized patient",
)
def generate_patient_longitudinal_report_endpoint(
    patient_id: uuid.UUID,
    request: Request,
    payload: GenerateLongitudinalReportRequest = Body(
        default_factory=GenerateLongitudinalReportRequest
    ),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> GeneratedReportResponse:
    """Generate a PDF report from verified measurements under strict consent and tenant checks."""
    enforce_report_generate_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
    )
    return generate_longitudinal_report(
        db,
        settings=settings,
        current_user=current_user,
        patient_id=patient_id,
        request=payload,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/me",
    response_model=GeneratedReportListResponse,
    summary="List longitudinal PDF reports generated for the signed-in patient",
)
def list_my_generated_reports_endpoint(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> GeneratedReportListResponse:
    """Return generated report history scoped to the signed-in patient."""
    own_patient_id = _resolve_self_patient_id(db, current_user)
    return list_generated_reports_for_patient(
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
    response_model=GeneratedReportListResponse,
    summary="List longitudinal PDF reports generated for an authorized patient",
)
def list_patient_generated_reports_endpoint(
    patient_id: uuid.UUID,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> GeneratedReportListResponse:
    """Return generated report history strictly within caller ownership or tenant scope."""
    return list_generated_reports_for_patient(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        offset=offset,
        limit=limit,
        purpose=purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/{report_id}",
    response_model=GeneratedReportResponse,
    summary="Retrieve sanitized metadata for a single generated report",
)
def get_generated_report_metadata_endpoint(
    report_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> GeneratedReportResponse:
    """Return report metadata after independent authorization check."""
    return get_generated_report_metadata(
        db,
        current_user=current_user,
        report_id=report_id,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/{report_id}/download",
    summary="Download an authorized generated longitudinal laboratory PDF report",
)
def download_generated_report_endpoint(
    report_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> StreamingResponse:
    """Authorize independently, audit download, and stream PDF with strict security headers."""
    report, stream = prepare_generated_report_download(
        db,
        settings=settings,
        current_user=current_user,
        report_id=report_id,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )
    headers = {
        "Content-Disposition": _build_attachment_disposition(report.filename),
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Cache-Control": "no-store, private, max-age=0",
        "Pragma": "no-cache",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Content-Length": str(report.file_size_bytes),
    }
    return StreamingResponse(stream, media_type=report.mime_type, headers=headers)


@router.post(
    "/{report_id}/legal-hold",
    response_model=GeneratedReportLegalHoldResponse,
    summary="Enable or release legal hold on a generated longitudinal report (Platform Admin only)",
)
def set_generated_report_legal_hold_endpoint(
    report_id: uuid.UUID,
    payload: GeneratedReportLegalHoldRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> GeneratedReportLegalHoldResponse:
    """Toggle legal hold flag preventing retention purge or deletion of a generated report."""
    return set_generated_report_legal_hold(
        db,
        report_id=report_id,
        legal_hold=payload.legal_hold,
        reason=payload.reason,
        current_user=current_user,
        ip_address_hash=ip_hash,
    )


@router.delete(
    "/{report_id}",
    response_model=GeneratedReportResponse,
    summary="Purge an authorized generated longitudinal report (unless under legal hold)",
)
def delete_generated_report_endpoint(
    report_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> GeneratedReportResponse:
    """Purge a generated report after authorization and legal-hold checks."""
    return delete_generated_report(
        db,
        settings=settings,
        current_user=current_user,
        report_id=report_id,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )
