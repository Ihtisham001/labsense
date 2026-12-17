"""Controlled inbound HL7 FHIR R4 quarantine & clinician review API endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Header, Query, Request, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_app_settings,
    get_current_user,
    get_db_session,
    get_optional_current_user,
    get_request_ip_hash,
)
from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.rate_limit import enforce_inbound_fhir_rate_limit, enforce_integration_rate_limit
from app.models.inbound_fhir import InboundIngestionStatus, PatientMatchStatus
from app.models.user import User
from app.schemas.inbound_fhir import (
    EnableInboundFhirRequest,
    InboundIntegrationConfigResponse,
    InboundJobListResponse,
    InboundJobResponse,
    InboundMatchPatientRequest,
    InboundOperationsSummaryResponse,
    InboundQuarantineItemDetailResponse,
    InboundQuarantineItemListResponse,
    InboundQuarantineItemResponse,
    InboundRecoveryResponse,
    InboundReviewDecisionRequest,
)
from app.services.inbound_fhir_service import (
    approve_quarantine_item,
    enable_inbound_integration,
    get_inbound_item_detail,
    get_inbound_operations_summary,
    link_quarantine_item_patient,
    list_inbound_jobs,
    list_inbound_quarantine_items,
    recover_stalled_inbound_jobs,
    reject_quarantine_item,
    request_additional_review,
    submit_inbound_fhir_payload,
)

router = APIRouter(
    prefix="/organizations/{organization_id}",
    tags=["inbound-fhir-quarantine"],
)


@router.post(
    "/integrations/{integration_id}/inbound/configure",
    response_model=InboundIntegrationConfigResponse,
    summary="Enable or disable inbound FHIR ingestion & rotate HMAC secret for an integration",
)
def configure_inbound_integration_endpoint(
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    payload: EnableInboundFhirRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> InboundIntegrationConfigResponse:
    """Configure an organization integration for authenticated inbound FHIR quarantine."""
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="inbound_configure",
    )
    return enable_inbound_integration(
        db,
        settings=settings,
        current_user=current_user,
        organization_id=organization_id,
        integration_id=integration_id,
        request=payload,
        ip_address_hash=ip_address_hash,
    )


@router.post(
    "/integrations/{integration_id}/inbound",
    response_model=InboundJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Submit authenticated HL7 FHIR R4 payload into isolated quarantine storage",
)
async def ingest_inbound_fhir_endpoint(
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    request: Request,
    x_labsense_signature: str | None = Header(default=None, alias="X-LabSense-Signature"),
    x_labsense_timestamp: str | None = Header(default=None, alias="X-LabSense-Timestamp"),
    x_labsense_nonce: str | None = Header(default=None, alias="X-LabSense-Nonce"),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User | None = Depends(get_optional_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> InboundJobResponse:
    """Receive signed partner or clinician FHIR R4 data into encrypted quarantine."""
    enforce_inbound_fhir_rate_limit(
        request=request,
        settings=settings,
        integration_id=str(integration_id),
        scope="inbound_ingest",
    )
    max_bytes = settings.inbound_fhir_max_payload_bytes
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_len = int(content_length)
        except ValueError:
            declared_len = -1
        if declared_len > max_bytes:
            raise AppError(
                f"Inbound FHIR payload exceeds maximum allowed size ({max_bytes} bytes).",
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                error_code="inbound_payload_too_large",
            )
    chunks: list[bytes] = []
    total_read = 0
    async for chunk in request.stream():
        total_read += len(chunk)
        if total_read > max_bytes:
            raise AppError(
                f"Inbound FHIR payload exceeds maximum allowed size ({max_bytes} bytes).",
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                error_code="inbound_payload_too_large",
            )
        chunks.append(chunk)
    raw_bytes = b"".join(chunks)
    return submit_inbound_fhir_payload(
        db,
        settings=settings,
        organization_id=organization_id,
        integration_id=integration_id,
        raw_bytes=raw_bytes,
        current_user=current_user,
        signature_header=x_labsense_signature,
        timestamp_header=x_labsense_timestamp,
        nonce_header=x_labsense_nonce,
        idempotency_key=idempotency_key,
        ip_address_hash=ip_address_hash,
    )


@router.get(
    "/inbound-fhir/jobs",
    response_model=InboundJobListResponse,
    summary="List organization-scoped inbound FHIR ingestion jobs",
)
def list_inbound_jobs_endpoint(
    organization_id: uuid.UUID,
    request: Request,
    status_filter: InboundIngestionStatus | None = Query(default=None, alias="status"),
    integration_id: uuid.UUID | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=25, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> InboundJobListResponse:
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="inbound_list",
    )
    return list_inbound_jobs(
        db,
        current_user=current_user,
        organization_id=organization_id,
        status_filter=status_filter,
        integration_id=integration_id,
        offset=offset,
        limit=limit,
        ip_address_hash=ip_address_hash,
    )


@router.get(
    "/inbound-fhir/items",
    response_model=InboundQuarantineItemListResponse,
    summary="List organization-scoped quarantined FHIR items awaiting clinician review",
)
def list_inbound_items_endpoint(
    organization_id: uuid.UUID,
    request: Request,
    review_status: InboundIngestionStatus | None = Query(default=None),
    patient_match_status: PatientMatchStatus | None = Query(default=None),
    resource_type: str | None = Query(default=None),
    integration_id: uuid.UUID | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> InboundQuarantineItemListResponse:
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="inbound_list",
    )
    return list_inbound_quarantine_items(
        db,
        current_user=current_user,
        organization_id=organization_id,
        review_status=review_status,
        patient_match_status=patient_match_status,
        resource_type=resource_type,
        integration_id=integration_id,
        offset=offset,
        limit=limit,
        ip_address_hash=ip_address_hash,
    )


@router.get(
    "/inbound-fhir/items/{item_id}",
    response_model=InboundQuarantineItemDetailResponse,
    summary="Inspect a quarantined FHIR item with decrypted source payload and conflict comparison",
)
def get_inbound_item_detail_endpoint(
    organization_id: uuid.UUID,
    item_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> InboundQuarantineItemDetailResponse:
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="inbound_detail",
    )
    return get_inbound_item_detail(
        db,
        settings=settings,
        current_user=current_user,
        organization_id=organization_id,
        item_id=item_id,
        ip_address_hash=ip_address_hash,
    )


@router.post(
    "/inbound-fhir/items/{item_id}/match-patient",
    response_model=InboundQuarantineItemResponse,
    summary="Manually link an unmatched/ambiguous quarantined item to a consented org patient",
)
def match_inbound_item_patient_endpoint(
    organization_id: uuid.UUID,
    item_id: uuid.UUID,
    payload: InboundMatchPatientRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> InboundQuarantineItemResponse:
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="inbound_review",
    )
    return link_quarantine_item_patient(
        db,
        current_user=current_user,
        organization_id=organization_id,
        item_id=item_id,
        request=payload,
        ip_address_hash=ip_address_hash,
    )


@router.post(
    "/inbound-fhir/items/{item_id}/approve",
    response_model=InboundQuarantineItemResponse,
    summary="Approve a quarantined FHIR item and promote into verified patient records",
)
def approve_inbound_item_endpoint(
    organization_id: uuid.UUID,
    item_id: uuid.UUID,
    request: Request,
    payload: InboundReviewDecisionRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> InboundQuarantineItemResponse:
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="inbound_review",
    )
    return approve_quarantine_item(
        db,
        settings=settings,
        current_user=current_user,
        organization_id=organization_id,
        item_id=item_id,
        request=payload or InboundReviewDecisionRequest(),
        ip_address_hash=ip_address_hash,
    )


@router.post(
    "/inbound-fhir/items/{item_id}/reject",
    response_model=InboundQuarantineItemResponse,
    summary="Reject a quarantined FHIR item without creating patient records",
)
def reject_inbound_item_endpoint(
    organization_id: uuid.UUID,
    item_id: uuid.UUID,
    request: Request,
    payload: InboundReviewDecisionRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> InboundQuarantineItemResponse:
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="inbound_review",
    )
    return reject_quarantine_item(
        db,
        current_user=current_user,
        organization_id=organization_id,
        item_id=item_id,
        request=payload or InboundReviewDecisionRequest(),
        ip_address_hash=ip_address_hash,
    )


@router.post(
    "/inbound-fhir/items/{item_id}/request-review",
    response_model=InboundQuarantineItemResponse,
    summary="Flag a quarantined FHIR item for additional clinician review",
)
def request_review_inbound_item_endpoint(
    organization_id: uuid.UUID,
    item_id: uuid.UUID,
    request: Request,
    payload: InboundReviewDecisionRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> InboundQuarantineItemResponse:
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="inbound_review",
    )
    return request_additional_review(
        db,
        current_user=current_user,
        organization_id=organization_id,
        item_id=item_id,
        request=payload or InboundReviewDecisionRequest(),
        ip_address_hash=ip_address_hash,
    )


@router.post(
    "/inbound-fhir/jobs/recover",
    response_model=InboundRecoveryResponse,
    summary="Recover stalled or un-dispatched inbound FHIR ingestion jobs via SKIP LOCKED",
)
def recover_inbound_jobs_endpoint(
    organization_id: uuid.UUID,
    request: Request,
    stale_seconds: int = Query(default=180, ge=30, le=86400),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> InboundRecoveryResponse:
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="inbound_recover",
    )
    return recover_stalled_inbound_jobs(
        db,
        settings=settings,
        current_user=current_user,
        organization_id=organization_id,
        ip_address_hash=ip_address_hash,
        stale_seconds=stale_seconds,
    )


@router.get(
    "/inbound-fhir/operations",
    response_model=InboundOperationsSummaryResponse,
    summary="Inspect non-PHI inbound FHIR operational diagnostics, scanner, and worker health",
)
def get_inbound_operations_endpoint(
    organization_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> InboundOperationsSummaryResponse:
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="inbound_operations",
    )
    return get_inbound_operations_summary(
        db,
        settings=settings,
        current_user=current_user,
        organization_id=organization_id,
        ip_address_hash=ip_address_hash,
    )
