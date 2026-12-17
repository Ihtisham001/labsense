"""OCR processing and human-review endpoints for medical laboratory documents."""

import uuid

from fastapi import APIRouter, Body, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_app_settings,
    get_current_user,
    get_db_session,
    get_optional_organization_id,
    get_request_ip_hash,
)
from app.core.config import Settings
from app.models.ocr import CandidateReviewStatus
from app.models.user import User
from app.schemas.ocr import (
    CandidateApproveRequest,
    CandidateApproveResponse,
    CandidateEditRequest,
    CandidateMappingReviewRequest,
    CandidateRejectRequest,
    DocumentProcessingJobResponse,
    DocumentProcessingRequest,
    ExtractedCandidateResponse,
    ExtractedResultsListResponse,
    OcrOperationsSummaryResponse,
    OutboxPublishBatchResponse,
    StalledJobsRecoveryRequest,
    StalledJobsRecoveryResponse,
)
from app.services.document_service import DEFAULT_DOCUMENT_PURPOSE
from app.services.ocr_service import (
    approve_extracted_candidate,
    edit_extracted_candidate,
    get_document_processing_status,
    get_ocr_operations_summary,
    list_extracted_results,
    recover_stalled_ocr_jobs,
    reject_extracted_candidate,
    request_document_processing,
    retry_failed_ocr_job,
    review_candidate_mapping,
    trigger_outbox_publish_for_organization,
)

router = APIRouter(tags=["OCR Laboratory Extraction"])


@router.post(
    "/documents/{document_id}/process",
    response_model=DocumentProcessingJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue asynchronous PyMuPDF + Tesseract OCR processing for a laboratory document",
)
def process_document_endpoint(
    document_id: uuid.UUID,
    payload: DocumentProcessingRequest | None = Body(default=None),
    purpose: str = Query(default=DEFAULT_DOCUMENT_PURPOSE),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> DocumentProcessingJobResponse:
    """Enqueue non-blocking local OCR extraction; never confirms medical results automatically."""
    return request_document_processing(
        db,
        settings=settings,
        current_user=current_user,
        document_id=document_id,
        force_reprocess=payload.force_reprocess if payload else False,
        organization_id_header=organization_id_header,
        purpose=purpose.strip().lower() or DEFAULT_DOCUMENT_PURPOSE,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/documents/{document_id}/processing",
    response_model=DocumentProcessingJobResponse,
    summary="Get latest OCR extraction job status and extracted text for a document",
)
def get_document_processing_endpoint(
    document_id: uuid.UUID,
    purpose: str = Query(default=DEFAULT_DOCUMENT_PURPOSE),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> DocumentProcessingJobResponse:
    """Return job status, page count, safe error codes, and extracted text."""
    return get_document_processing_status(
        db,
        current_user=current_user,
        document_id=document_id,
        organization_id_header=organization_id_header,
        purpose=purpose.strip().lower() or DEFAULT_DOCUMENT_PURPOSE,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/documents/{document_id}/extracted-results",
    response_model=ExtractedResultsListResponse,
    summary="List OCR candidate laboratory entries and confirmed results for human review",
)
def list_extracted_results_endpoint(
    document_id: uuid.UUID,
    review_status: CandidateReviewStatus | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    purpose: str = Query(default=DEFAULT_DOCUMENT_PURPOSE),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> ExtractedResultsListResponse:
    """Return paginated unconfirmed OCR candidates alongside confirmed laboratory results."""
    return list_extracted_results(
        db,
        current_user=current_user,
        document_id=document_id,
        review_status=review_status,
        offset=offset,
        limit=limit,
        organization_id_header=organization_id_header,
        purpose=purpose.strip().lower() or DEFAULT_DOCUMENT_PURPOSE,
        ip_address_hash=ip_hash,
    )


@router.put(
    "/extracted-results/{candidate_id}",
    response_model=ExtractedCandidateResponse,
    summary="Edit extracted test name, value, unit, or reference range prior to approval",
)
def edit_extracted_candidate_endpoint(
    candidate_id: uuid.UUID,
    payload: CandidateEditRequest,
    purpose: str = Query(default=DEFAULT_DOCUMENT_PURPOSE),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> ExtractedCandidateResponse:
    """Modify candidate fields prior to human confirmation."""
    return edit_extracted_candidate(
        db,
        current_user=current_user,
        candidate_id=candidate_id,
        request=payload,
        organization_id_header=organization_id_header,
        purpose=purpose.strip().lower() or DEFAULT_DOCUMENT_PURPOSE,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/extracted-results/{candidate_id}/mapping",
    response_model=ExtractedCandidateResponse,
    summary="Confirm or reject a canonical test mapping for an OCR candidate",
)
def review_candidate_mapping_endpoint(
    candidate_id: uuid.UUID,
    payload: CandidateMappingReviewRequest,
    purpose: str = Query(default=DEFAULT_DOCUMENT_PURPOSE),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> ExtractedCandidateResponse:
    """Confirm or reject suggested canonical test mapping prior to approval."""
    return review_candidate_mapping(
        db,
        current_user=current_user,
        candidate_id=candidate_id,
        request=payload,
        organization_id_header=organization_id_header,
        purpose=purpose.strip().lower() or DEFAULT_DOCUMENT_PURPOSE,
        ip_address_hash=ip_address_hash,
    )


@router.post(
    "/extracted-results/{candidate_id}/approve",
    response_model=CandidateApproveResponse,
    summary="Explicitly approve one reviewed candidate into confirmed test_results",
)
def approve_extracted_candidate_endpoint(
    candidate_id: uuid.UUID,
    payload: CandidateApproveRequest | None = Body(default=None),
    purpose: str = Query(default=DEFAULT_DOCUMENT_PURPOSE),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> CandidateApproveResponse:
    """Persist an idempotent confirmed TestResult only after explicit human approval."""
    return approve_extracted_candidate(
        db,
        current_user=current_user,
        candidate_id=candidate_id,
        request=payload,
        organization_id_header=organization_id_header,
        purpose=purpose.strip().lower() or DEFAULT_DOCUMENT_PURPOSE,
        ip_address_hash=ip_address_hash,
    )


@router.post(
    "/extracted-results/{candidate_id}/reject",
    response_model=ExtractedCandidateResponse,
    summary="Reject an extracted candidate so it never becomes a confirmed laboratory result",
)
def reject_extracted_candidate_endpoint(
    candidate_id: uuid.UUID,
    payload: CandidateRejectRequest | None = Body(default=None),
    purpose: str = Query(default=DEFAULT_DOCUMENT_PURPOSE),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> ExtractedCandidateResponse:
    """Mark candidate rejected and prevent subsequent promotion to confirmed results."""
    return reject_extracted_candidate(
        db,
        current_user=current_user,
        candidate_id=candidate_id,
        rejection_reason=payload.rejection_reason if payload else None,
        organization_id_header=organization_id_header,
        purpose=purpose.strip().lower() or DEFAULT_DOCUMENT_PURPOSE,
        ip_address_hash=ip_address_hash,
    )


@router.get(
    "/ocr/operations",
    response_model=OcrOperationsSummaryResponse,
    summary="Inspect non-PHI Celery/Redis queue health and organization OCR job telemetry",
)
def get_ocr_operations_endpoint(
    organization_id: uuid.UUID | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> OcrOperationsSummaryResponse:
    """Return non-PHI operational telemetry for Celery workers and org-scoped OCR jobs."""
    return get_ocr_operations_summary(
        db,
        settings=settings,
        current_user=current_user,
        organization_id=organization_id or organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/ocr/jobs/{job_id}/retry",
    response_model=DocumentProcessingJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Manually retry a failed OCR processing job while preserving historical records",
)
def retry_ocr_job_endpoint(
    job_id: uuid.UUID,
    purpose: str = Query(default=DEFAULT_DOCUMENT_PURPOSE),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> DocumentProcessingJobResponse:
    """Create and dispatch a fresh OCR job from a failed historical job."""
    return retry_failed_ocr_job(
        db,
        settings=settings,
        current_user=current_user,
        job_id=job_id,
        organization_id_header=organization_id_header,
        purpose=purpose.strip().lower() or DEFAULT_DOCUMENT_PURPOSE,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/ocr/jobs/recover-stalled",
    response_model=StalledJobsRecoveryResponse,
    summary="Mark stalled active OCR jobs as failed and optionally re-queue eligible documents",
)
def recover_stalled_ocr_jobs_endpoint(
    payload: StalledJobsRecoveryRequest | None = Body(default=None),
    organization_id: uuid.UUID | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> StalledJobsRecoveryResponse:
    """Safely recover stalled queued/running OCR jobs inside the caller's organization."""
    return recover_stalled_ocr_jobs(
        db,
        settings=settings,
        current_user=current_user,
        organization_id=organization_id or organization_id_header,
        stalled_after_seconds=payload.stalled_after_seconds if payload else None,
        requeue=payload.requeue if payload else False,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/ocr/outbox/publish",
    response_model=OutboxPublishBatchResponse,
    summary="Relay due PostgreSQL transactional outbox OCR dispatch events",
)
def publish_ocr_outbox_endpoint(
    organization_id: uuid.UUID | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> OutboxPublishBatchResponse:
    """Publish due organization-scoped outbox events safely using FOR UPDATE SKIP LOCKED."""
    return trigger_outbox_publish_for_organization(
        db,
        settings=settings,
        current_user=current_user,
        organization_id=organization_id or organization_id_header,
        ip_address_hash=ip_hash,
    )
