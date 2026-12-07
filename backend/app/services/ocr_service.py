"""Authorization-gated OCR processing, deterministic extraction, and human-review service."""

import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from fastapi import status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import SessionLocal
from app.core.exceptions import AppError
from app.core.lab_parser import parse_lab_candidates_from_pages
from app.core.logging import get_logger
from app.core.ocr_engine import OcrExtractionError, extract_document_text
from app.core.processing_queue import DocumentProcessingDispatcher, get_processing_dispatcher
from app.core.storage import DocumentStorageBackend, get_document_storage
from app.models.document import DocumentProcessingStatus, DocumentStatus, MedicalDocument
from app.models.lab_report import (
    LaboratoryReport,
    ReportValidationStatus,
    ResultFlag,
    TestParameter,
    TestResult,
)
from app.models.ocr import (
    CandidateReviewStatus,
    DocumentProcessingJob,
    ExtractedLabCandidate,
    ProcessingJobStatus,
)
from app.models.organization import OrganizationRole
from app.models.user import User, UserRole
from app.repositories.audit_repository import AuditRepository
from app.repositories.document_repository import DocumentRepository
from app.repositories.ocr_repository import OcrProcessingRepository
from app.repositories.patient_repository import PatientRepository
from app.repositories.test_catalogue_repository import TestCatalogueRepository
from app.schemas.ocr import (
    CandidateApproveRequest,
    CandidateApproveResponse,
    CandidateEditRequest,
    CandidateMappingReviewRequest,
    ConfirmedTestResultSummary,
    DocumentProcessingJobResponse,
    ExtractedCandidateResponse,
    ExtractedPageTextResponse,
    ExtractedResultsListResponse,
)
from app.services.authorization_service import authorize_patient_clinical_access
from app.services.document_service import DEFAULT_DOCUMENT_PURPOSE
from app.services.test_catalogue_service import (
    check_unit_compatibility,
    convert_analyte_value,
    suggest_canonical_match,
)

logger = get_logger(__name__)

OCR_PROCESSING_ROLES: set[OrganizationRole] = {
    OrganizationRole.ORG_ADMIN,
    OrganizationRole.DOCTOR,
    OrganizationRole.LABORATORY_STAFF,
}

# Only qualified clinical/laboratory staff may edit, approve, or reject clinical test results.
# ORG_ADMIN is intentionally excluded from clinical result sign-off.
OCR_CLINICAL_APPROVAL_ROLES: set[OrganizationRole] = {
    OrganizationRole.DOCTOR,
    OrganizationRole.LABORATORY_STAFF,
}

_RANGE_BOUNDS_RE = re.compile(
    r"^\s*(?P<low>\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"\s*(?:-|–|to)\s*"
    r"(?P<high>\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)\s*$",
    re.IGNORECASE,
)


def _record_ocr_access_denied(
    db: Session,
    *,
    actor_user_id: uuid.UUID | None,
    actor_role: str,
    organization_id: uuid.UUID | None,
    resource_type: str,
    resource_id: str,
    operation: str,
    reason: str,
    ip_address_hash: str | None = None,
) -> None:
    """Persist an explicit ocr_access_denied audit entry without modifying records."""
    AuditRepository(db).record(
        actor_user_id=actor_user_id,
        organization_id=organization_id,
        actor_role=actor_role,
        action="ocr_access_denied",
        resource_type=resource_type,
        resource_id=resource_id,
        outcome="denied",
        ip_address_hash=ip_address_hash,
        metadata_json={"operation": operation, "reason": reason},
    )
    db.commit()


def _authorize_document_for_ocr(
    db: Session,
    *,
    current_user: User,
    document_id: uuid.UUID,
    organization_id_header: uuid.UUID | None,
    operation: str,
    allow_owning_patient_read: bool,
    required_org_roles: set[OrganizationRole] = OCR_PROCESSING_ROLES,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
) -> tuple[MedicalDocument, str, uuid.UUID, str | None, bool]:
    """Authorize clinical org staff (and optionally owning-patient read-only) for OCR endpoints.

    Returns (document, actor_role, organization_id, org_name, is_patient_self).
    """
    doc = DocumentRepository(db).get_by_id(document_id)
    if doc is None or doc.organization_id is None:
        _record_ocr_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=organization_id_header,
            resource_type="medical_document",
            resource_id=str(document_id),
            operation=operation,
            reason="document_not_found" if doc is None else "missing_organization_scope",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "You are not authorized to access OCR records for this document.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="ocr_access_denied",
        )

    patient = PatientRepository(db).get_active_by_id(doc.patient_id)
    is_owning_patient = (
        patient is not None
        and patient.user_id is not None
        and patient.user_id == current_user.id
        and (organization_id_header is None or organization_id_header == doc.organization_id)
    )
    if is_owning_patient:
        if allow_owning_patient_read:
            return doc, current_user.role.value, doc.organization_id, None, True
        _record_ocr_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=doc.organization_id,
            resource_type="medical_document",
            resource_id=str(doc.id),
            operation=operation,
            reason="clinical_role_required",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Only authorized clinical or laboratory staff may process or review OCR results.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="clinical_role_required",
        )

    if organization_id_header is not None and organization_id_header != doc.organization_id:
        _record_ocr_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=organization_id_header,
            resource_type="medical_document",
            resource_id=str(doc.id),
            operation=operation,
            reason="header_organization_mismatch",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Cross-organization access is prohibited.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="cross_tenant_access_denied",
        )

    try:
        authorized = authorize_patient_clinical_access(
            db,
            current_user=current_user,
            organization_id=doc.organization_id,
            patient_id=doc.patient_id,
            required_org_roles=required_org_roles,
            purpose=purpose,
            operation=operation,
            ip_address_hash=ip_address_hash,
        )
    except AppError as exc:
        _record_ocr_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=doc.organization_id,
            resource_type="medical_document",
            resource_id=str(doc.id),
            operation=operation,
            reason=exc.error_code,
            ip_address_hash=ip_address_hash,
        )
        raise

    return (
        doc,
        authorized.org_context.membership.role.value,
        authorized.org_context.organization.id,
        authorized.org_context.organization.name,
        False,
    )


def _candidate_to_response(
    db: Session,
    candidate: ExtractedLabCandidate,
    param_cache: dict[uuid.UUID, TestParameter] | None = None,
) -> ExtractedCandidateResponse:
    """Serialize an ExtractedLabCandidate enriched with canonical test & unit metadata."""
    cache = param_cache if param_cache is not None else {}

    def _get_param(pid: uuid.UUID | None) -> TestParameter | None:
        if pid is None:
            return None
        if pid not in cache:
            found = db.get(TestParameter, pid)
            if found is not None:
                cache[pid] = found
            return found
        return cache[pid]

    suggested_param = _get_param(candidate.suggested_parameter_id)
    mapped_param = _get_param(candidate.mapped_parameter_id)
    active_param = mapped_param or suggested_param
    compat = (
        check_unit_compatibility(
            db,
            param=active_param,
            reported_unit=candidate.unit_original,
            is_numeric=candidate.is_numeric,
        )
        if active_param is not None
        else None
    )

    base = ExtractedCandidateResponse.model_validate(candidate)
    return base.model_copy(
        update={
            "suggested_parameter_code": suggested_param.code if suggested_param else None,
            "suggested_parameter_name": suggested_param.name if suggested_param else None,
            "suggested_standard_unit": suggested_param.standard_unit if suggested_param else None,
            "mapped_parameter_code": mapped_param.code if mapped_param else None,
            "mapped_parameter_name": mapped_param.name if mapped_param else None,
            "mapped_standard_unit": mapped_param.standard_unit if mapped_param else None,
            "unit_compatibility": compat,
        }
    )


def _job_to_response(job: DocumentProcessingJob) -> DocumentProcessingJobResponse:
    pages: list[ExtractedPageTextResponse] = []
    if isinstance(job.extracted_pages_json, list):
        for raw_page in job.extracted_pages_json:
            if isinstance(raw_page, dict):
                raw_conf = raw_page.get("ocr_confidence")
                pages.append(
                    ExtractedPageTextResponse(
                        page_number=int(raw_page.get("page_number", 1)),
                        method=str(raw_page.get("method", "ocr")),
                        text=str(raw_page.get("text", "")),
                        ocr_confidence=Decimal(str(raw_conf)) if raw_conf is not None else None,
                    )
                )
    return DocumentProcessingJobResponse(
        id=job.id,
        document_id=job.document_id,
        organization_id=job.organization_id,
        patient_id=job.patient_id,
        purpose=job.purpose,
        status=job.status,
        processing_stage=job.processing_stage,
        extraction_method=job.extraction_method,
        page_count=job.page_count,
        extracted_text=job.extracted_text,
        extracted_pages=pages,
        error_code=job.error_code,
        error_message_safe=job.error_message_safe,
        retry_count=job.retry_count,
        created_at=job.created_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
    )


def _verify_worker_authorization(
    db: Session,
    *,
    doc: MedicalDocument,
    job: DocumentProcessingJob,
) -> None:
    """Re-verify requester, active membership, patient link, and active consent in worker."""
    if doc.organization_id is None or job.requested_by_user_id is None:
        _record_ocr_access_denied(
            db,
            actor_user_id=job.requested_by_user_id,
            actor_role="system",
            organization_id=job.organization_id,
            resource_type="document_processing_job",
            resource_id=str(job.id),
            operation="ocr.execute",
            reason="missing_requester_or_org_scope",
        )
        raise AppError(
            "Authorization or patient consent was revoked prior to OCR completion.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="consent_or_access_revoked",
        )

    requester = db.get(User, job.requested_by_user_id)
    if requester is None or not requester.is_active:
        _record_ocr_access_denied(
            db,
            actor_user_id=job.requested_by_user_id,
            actor_role="system",
            organization_id=job.organization_id,
            resource_type="document_processing_job",
            resource_id=str(job.id),
            operation="ocr.execute",
            reason="requester_inactive_or_missing",
        )
        raise AppError(
            "Requesting user is inactive or no longer exists.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="consent_or_access_revoked",
        )

    try:
        authorize_patient_clinical_access(
            db,
            current_user=requester,
            organization_id=doc.organization_id,
            patient_id=doc.patient_id,
            required_org_roles=OCR_PROCESSING_ROLES,
            purpose=job.purpose or DEFAULT_DOCUMENT_PURPOSE,
            operation="ocr.execute",
        )
    except AppError as exc:
        _record_ocr_access_denied(
            db,
            actor_user_id=requester.id,
            actor_role=requester.role.value,
            organization_id=doc.organization_id,
            resource_type="document_processing_job",
            resource_id=str(job.id),
            operation="ocr.execute",
            reason=exc.error_code,
        )
        raise AppError(
            "Authorization or patient consent was revoked prior to OCR completion.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="consent_or_access_revoked",
        ) from exc


def execute_ocr_processing_job(
    job_id: uuid.UUID,
    *,
    settings: Settings,
    session_factory: Callable[[], Session] | None = None,
    storage_backend: DocumentStorageBackend | None = None,
) -> None:
    """Execute one asynchronous OCR extraction job using an isolated database session."""
    storage = storage_backend or get_document_storage(settings)
    active_session_factory = session_factory or SessionLocal

    with active_session_factory() as db:
        repo = OcrProcessingRepository(db)
        job = repo.get_job_by_id(job_id)
        if job is None:
            logger.error(
                "OCR job record disappeared before execution",
                extra={"extra_data": {"job_id": str(job_id)}},
            )
            return

        doc = DocumentRepository(db).get_by_id(job.document_id)
        if doc is None or doc.document_status == DocumentStatus.ARCHIVED:
            _persist_failed_ocr_job(
                db,
                job_id=job.id,
                document_id=job.document_id,
                error_code="document_unavailable",
                safe_message="Document is missing or archived and cannot be processed.",
            )
            return

        try:
            # Fail closed before touching stored bytes if consent, link, or membership was revoked.
            _verify_worker_authorization(db, doc=doc, job=job)

            job.status = ProcessingJobStatus.RUNNING
            job.processing_stage = "verifying_integrity"
            job.started_at = datetime.now(UTC)
            doc.processing_status = DocumentProcessingStatus.PROCESSING
            db.commit()

            chunks = list(storage.open_stream(object_key=doc.object_storage_key))
            raw_bytes = b"".join(chunks)

            job.processing_stage = "running_ocr"
            db.commit()

            extraction = extract_document_text(
                data=raw_bytes,
                mime_type=doc.mime_type,
                expected_sha256=doc.sha256_checksum,
                settings=settings,
            )

            job.processing_stage = "parsing_candidates"
            db.commit()

            parsed_candidates = parse_lab_candidates_from_pages(extraction.pages)

            # Re-check document availability & active consent right before persisting extracted PHI.
            db.expire_all()
            doc = DocumentRepository(db).get_by_id(job.document_id)
            job = repo.get_job_by_id(job_id)
            if doc is None or doc.document_status == DocumentStatus.ARCHIVED or job is None:
                raise AppError(
                    "Document became unavailable or was archived during OCR processing.",
                    status_code=status.HTTP_404_NOT_FOUND,
                    error_code="document_unavailable",
                )
            _verify_worker_authorization(db, doc=doc, job=job)

            # Preserve all historical candidates (PENDING, EDITED, APPROVED, REJECTED) so
            # clinician edits and audit history are never silently discarded and duplicate
            # pending candidates are not created on force_reprocess=True.
            existing_keys = repo.list_existing_source_keys(doc.id)
            inserted_count = 0
            for candidate in parsed_candidates:
                candidate_key = (candidate.page_number, candidate.source_text.strip())
                if candidate_key in existing_keys:
                    continue
                existing_keys.add(candidate_key)
                inserted_count += 1
                # Generate non-binding canonical match suggestion without auto-confirming.
                suggestion = suggest_canonical_match(
                    db,
                    raw_test_name=candidate.test_name_original,
                    reported_unit=candidate.unit_original,
                    is_numeric=candidate.is_numeric,
                )
                db.add(
                    ExtractedLabCandidate(
                        processing_job_id=job.id,
                        document_id=doc.id,
                        organization_id=job.organization_id,
                        patient_id=doc.patient_id,
                        test_name_original=candidate.test_name_original,
                        normalized_test_name=None,
                        result_value_original=candidate.result_value_original,
                        is_numeric=candidate.is_numeric,
                        numeric_value=candidate.numeric_value,
                        unit_original=candidate.unit_original,
                        reference_range_original=candidate.reference_range_original,
                        printed_flag=candidate.printed_flag,
                        specimen=candidate.specimen,
                        collection_date=candidate.collection_date,
                        page_number=candidate.page_number,
                        source_text=candidate.source_text,
                        ocr_confidence=candidate.ocr_confidence,
                        parser_confidence=candidate.parser_confidence,
                        extraction_confidence=candidate.extraction_confidence,
                        needs_review=candidate.needs_review,
                        review_notes=candidate.review_notes,
                        review_status=CandidateReviewStatus.PENDING,
                        suggested_parameter_id=suggestion.suggested_parameter_id,
                        mapping_status=suggestion.mapping_status,
                        mapping_confidence=suggestion.mapping_confidence,
                        mapping_rationale=suggestion.mapping_rationale[:500]
                        if suggestion.mapping_rationale
                        else None,
                    )
                )

            db.flush()
            job.status = ProcessingJobStatus.COMPLETED
            job.processing_stage = "completed"
            job.extraction_method = extraction.extraction_method
            job.page_count = extraction.page_count
            job.extracted_text = extraction.full_text
            job.extracted_pages_json = [
                {
                    "page_number": page.page_number,
                    "method": page.method,
                    "text": page.text,
                    "ocr_confidence": (
                        float(page.ocr_confidence) if page.ocr_confidence is not None else None
                    ),
                }
                for page in extraction.pages
            ]
            job.error_code = None
            job.error_message_safe = None
            job.completed_at = datetime.now(UTC)

            doc.processing_status = (
                DocumentProcessingStatus.REVIEW_REQUIRED
                if repo.has_unreviewed_candidates(doc.id)
                else DocumentProcessingStatus.EXTRACTED
            )

            AuditRepository(db).record(
                actor_user_id=job.requested_by_user_id,
                organization_id=job.organization_id,
                actor_role=UserRole.SYSTEM.value if hasattr(UserRole, "SYSTEM") else "system",
                action="ocr_processing_completed",
                resource_type="document_processing_job",
                resource_id=str(job.id),
                outcome="success",
                metadata_json={
                    "document_id": str(doc.id),
                    "page_count": extraction.page_count,
                    "candidate_count": len(parsed_candidates),
                    "inserted_candidate_count": inserted_count,
                    "extraction_method": extraction.extraction_method,
                },
            )
            db.commit()
        except (OcrExtractionError, AppError) as exc:
            db.rollback()
            err_code = exc.error_code
            safe_msg = (
                exc.safe_message if isinstance(exc, OcrExtractionError) else exc.message
            )[:255]
            _persist_failed_ocr_job(
                db,
                job_id=job.id,
                document_id=doc.id,
                error_code=err_code,
                safe_message=safe_msg,
            )
        except Exception as exc:
            db.rollback()
            logger.error(
                "Unexpected OCR processing failure",
                extra={
                    "extra_data": {
                        "job_id": str(job.id),
                        "document_id": str(doc.id),
                        "error_type": type(exc).__name__,
                    }
                },
            )
            _persist_failed_ocr_job(
                db,
                job_id=job.id,
                document_id=doc.id,
                error_code="ocr_internal_error",
                safe_message="OCR processing could not complete safely for this document.",
            )


def _persist_failed_ocr_job(
    db: Session,
    *,
    job_id: uuid.UUID,
    document_id: uuid.UUID,
    error_code: str,
    safe_message: str,
) -> None:
    """Persist failed job state and sanitized audit log safely without raw text or paths."""
    repo = OcrProcessingRepository(db)
    job = repo.get_job_by_id(job_id)
    doc = DocumentRepository(db).get_by_id(document_id)
    if job is None:
        return

    job.status = ProcessingJobStatus.FAILED
    job.processing_stage = "failed"
    job.extracted_text = None
    job.extracted_pages_json = None
    job.error_code = error_code[:64]
    job.error_message_safe = safe_message[:255]
    job.completed_at = datetime.now(UTC)
    if doc is not None:
        doc.processing_status = DocumentProcessingStatus.FAILED

    AuditRepository(db).record(
        actor_user_id=job.requested_by_user_id,
        organization_id=job.organization_id,
        actor_role="system",
        action="ocr_processing_failed",
        resource_type="document_processing_job",
        resource_id=str(job.id),
        outcome="failed",
        metadata_json={"document_id": str(document_id), "error_code": error_code[:64]},
    )
    db.commit()


def request_document_processing(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    document_id: uuid.UUID,
    force_reprocess: bool = False,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
    dispatcher: DocumentProcessingDispatcher | None = None,
    session_factory: Callable[[], Session] | None = None,
    storage_backend: DocumentStorageBackend | None = None,
    wait_for_completion: bool = False,
) -> DocumentProcessingJobResponse:
    """Validate access, prevent duplicate jobs & retry abuse, and enqueue async OCR job."""
    doc, actor_role, org_id, _org_name, _ = _authorize_document_for_ocr(
        db,
        current_user=current_user,
        document_id=document_id,
        organization_id_header=organization_id_header,
        operation="ocr.process",
        allow_owning_patient_read=False,
        purpose=purpose,
        ip_address_hash=ip_address_hash,
    )

    if doc.document_status == DocumentStatus.ARCHIVED:
        raise AppError(
            "Archived medical documents cannot be processed without explicit restoration.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="document_archived",
        )

    storage = storage_backend or get_document_storage(settings)
    if not storage.exists(object_key=doc.object_storage_key):
        logger.error(
            "Cannot queue OCR: underlying stored document binary is missing",
            extra={
                "extra_data": {
                    "document_id": str(doc.id),
                    "organization_id": str(org_id),
                }
            },
        )
        raise AppError(
            "Stored medical document file is missing and cannot be processed.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="document_blob_missing",
        )

    repo = OcrProcessingRepository(db)
    # Lock the document row when supported so concurrent POST /process requests serialize safely.
    locked_doc = repo.lock_document_for_processing(doc.id)
    if locked_doc is not None:
        doc = locked_doc

    if repo.get_active_job_for_document(doc.id) is not None:
        raise AppError(
            "OCR processing is already queued or running for this document.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="processing_already_in_progress",
        )

    latest_job = repo.get_latest_job_for_document(doc.id, org_id)
    if (
        latest_job is not None
        and latest_job.status == ProcessingJobStatus.COMPLETED
        and not force_reprocess
    ):
        raise AppError(
            "This document has already completed OCR extraction. "
            "Pass force_reprocess=true to re-run.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="document_already_processed",
        )

    prior_attempts = repo.count_jobs_for_document(doc.id)
    if prior_attempts > settings.ocr_max_retries:
        raise AppError(
            "Maximum OCR processing retry limit reached for this document.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="ocr_retry_limit_exceeded",
        )

    active_dispatcher = dispatcher or get_processing_dispatcher(settings)
    if active_dispatcher.backend_name == "celery_unconfigured":
        # Trigger explicit 503 fail-closed error before persisting an orphaned queued job.
        active_dispatcher.dispatch(job_id=uuid.uuid4(), worker_fn=lambda _id: None)

    job = DocumentProcessingJob(
        document_id=doc.id,
        organization_id=org_id,
        patient_id=doc.patient_id,
        requested_by_user_id=current_user.id,
        purpose=purpose,
        status=ProcessingJobStatus.QUEUED,
        processing_stage="queued",
        retry_count=prior_attempts,
    )
    doc.processing_status = DocumentProcessingStatus.PROCESSING

    try:
        db.add(job)
        db.flush()
        AuditRepository(db).record(
            actor_user_id=current_user.id,
            organization_id=org_id,
            actor_role=actor_role,
            action="ocr_processing_requested",
            resource_type="document_processing_job",
            resource_id=str(job.id),
            outcome="success",
            ip_address_hash=ip_address_hash,
            metadata_json={
                "document_id": str(doc.id),
                "retry_count": prior_attempts,
                "dispatcher": active_dispatcher.backend_name,
            },
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if (
            "uq_doc_proc_jobs_active_document" in str(exc)
            or repo.get_active_job_for_document(doc.id) is not None
        ):
            raise AppError(
                "OCR processing is already queued or running for this document.",
                status_code=status.HTTP_409_CONFLICT,
                error_code="processing_already_in_progress",
            ) from exc
        logger.error(
            "Unexpected database constraint error creating OCR job",
            extra={
                "extra_data": {
                    "document_id": str(doc.id),
                    "error_type": type(exc).__name__,
                }
            },
        )
        raise AppError(
            "Unable to queue OCR processing job.",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            error_code="ocr_job_creation_failed",
        ) from exc

    db.refresh(job)

    future = active_dispatcher.dispatch(
        job_id=job.id,
        worker_fn=lambda dispatched_job_id: execute_ocr_processing_job(
            dispatched_job_id,
            settings=settings,
            session_factory=session_factory,
            storage_backend=storage_backend,
        ),
    )
    if wait_for_completion and future is not None:
        future.result(timeout=float(settings.ocr_job_timeout_seconds + 5))
        db.expire_all()
        refreshed = repo.get_job_by_id(job.id)
        if refreshed is not None:
            return _job_to_response(refreshed)

    return _job_to_response(job)


def get_document_processing_status(
    db: Session,
    *,
    current_user: User,
    document_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
) -> DocumentProcessingJobResponse:
    """Return latest OCR processing job state for an authorized user or owning patient."""
    doc, _actor_role, org_id, _org_name, _ = _authorize_document_for_ocr(
        db,
        current_user=current_user,
        document_id=document_id,
        organization_id_header=organization_id_header,
        operation="ocr.status.read",
        allow_owning_patient_read=True,
        purpose=purpose,
        ip_address_hash=ip_address_hash,
    )
    job = OcrProcessingRepository(db).get_latest_job_for_document(doc.id, org_id)
    if job is None:
        raise AppError(
            "No OCR processing job has been started for this document yet.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="ocr_job_not_found",
        )
    return _job_to_response(job)


def list_extracted_results(
    db: Session,
    *,
    current_user: User,
    document_id: uuid.UUID,
    review_status: CandidateReviewStatus | None = None,
    offset: int = 0,
    limit: int = 50,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
) -> ExtractedResultsListResponse:
    """List extracted OCR candidates and confirmed lab results for an authorized document."""
    doc, _actor_role, org_id, _org_name, _ = _authorize_document_for_ocr(
        db,
        current_user=current_user,
        document_id=document_id,
        organization_id_header=organization_id_header,
        operation="ocr.results.list",
        allow_owning_patient_read=True,
        purpose=purpose,
        ip_address_hash=ip_address_hash,
    )
    repo = OcrProcessingRepository(db)
    latest_job = repo.get_latest_job_for_document(doc.id, org_id)
    candidates, total = repo.list_candidates_for_document(
        doc.id,
        org_id,
        review_status=review_status,
        offset=offset,
        limit=limit,
    )
    confirmed = repo.list_confirmed_results_for_document(doc.id, org_id)

    param_cache: dict[uuid.UUID, TestParameter] = {}
    return ExtractedResultsListResponse(
        document_id=doc.id,
        processing_job=_job_to_response(latest_job) if latest_job else None,
        items=[_candidate_to_response(db, item, param_cache) for item in candidates],
        confirmed_results=[ConfirmedTestResultSummary.model_validate(res) for res in confirmed],
        total=total,
        offset=offset,
        limit=limit,
    )


def _authorize_candidate_review(
    db: Session,
    *,
    current_user: User,
    candidate_id: uuid.UUID,
    organization_id_header: uuid.UUID | None,
    operation: str,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
    for_update: bool = False,
) -> tuple[ExtractedLabCandidate, MedicalDocument, str, uuid.UUID, str | None]:
    """Authorize clinical staff for editing, approving, or rejecting an OCR candidate."""
    repo = OcrProcessingRepository(db)
    candidate = repo.get_candidate_by_id(candidate_id, for_update=for_update)
    if candidate is None:
        _record_ocr_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=organization_id_header,
            resource_type="extracted_lab_candidate",
            resource_id=str(candidate_id),
            operation=operation,
            reason="candidate_not_found",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "You are not authorized to access this extracted candidate.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="ocr_access_denied",
        )

    doc, actor_role, org_id, org_name, _ = _authorize_document_for_ocr(
        db,
        current_user=current_user,
        document_id=candidate.document_id,
        organization_id_header=organization_id_header,
        operation=operation,
        allow_owning_patient_read=False,
        required_org_roles=OCR_CLINICAL_APPROVAL_ROLES,
        purpose=purpose,
        ip_address_hash=ip_address_hash,
    )
    if doc.document_status == DocumentStatus.ARCHIVED:
        _record_ocr_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=actor_role,
            organization_id=org_id,
            resource_type="extracted_lab_candidate",
            resource_id=str(candidate.id),
            operation=operation,
            reason="document_archived",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Archived medical documents cannot be reviewed or approved without restoration.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="document_archived",
        )
    if candidate.organization_id != org_id:
        _record_ocr_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=actor_role,
            organization_id=org_id,
            resource_type="extracted_lab_candidate",
            resource_id=str(candidate.id),
            operation=operation,
            reason="candidate_tenant_mismatch",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Cross-organization access is prohibited.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="cross_tenant_access_denied",
        )

    return candidate, doc, actor_role, org_id, org_name


def _try_parse_numeric_value(raw_value: str) -> tuple[bool, Decimal | None]:
    cleaned = raw_value.strip().lstrip("<>=").strip().replace(",", "")
    if not re.fullmatch(r"\d+(?:\.\d+)?", cleaned):
        return False, None
    try:
        return True, Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return False, None


def edit_extracted_candidate(
    db: Session,
    *,
    current_user: User,
    candidate_id: uuid.UUID,
    request: CandidateEditRequest,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
) -> ExtractedCandidateResponse:
    """Apply clinician edits to an unconfirmed OCR candidate without auto-confirming."""
    candidate, _doc, actor_role, org_id, _ = _authorize_candidate_review(
        db,
        current_user=current_user,
        candidate_id=candidate_id,
        organization_id_header=organization_id_header,
        operation="ocr.candidate.edit",
        purpose=purpose,
        ip_address_hash=ip_address_hash,
        for_update=True,
    )

    if candidate.review_status in (
        CandidateReviewStatus.APPROVED,
        CandidateReviewStatus.REJECTED,
    ):
        raise AppError(
            "Reviewed candidates that have already been approved or rejected cannot be edited.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="candidate_review_finalized",
        )

    updates = request.model_dump(exclude_unset=True)
    changed_fields: list[str] = []

    if "test_name_original" in updates and updates["test_name_original"] is not None:
        cleaned_name = updates["test_name_original"].strip()
        if not cleaned_name:
            raise AppError(
                "Test name cannot be blank.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="invalid_candidate_field",
            )
        candidate.test_name_original = cleaned_name
        changed_fields.append("test_name_original")

    if "result_value_original" in updates and updates["result_value_original"] is not None:
        cleaned_val = updates["result_value_original"].strip()
        if not cleaned_val:
            raise AppError(
                "Result value cannot be blank.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="invalid_candidate_field",
            )
        is_num, dec_val = _try_parse_numeric_value(cleaned_val)
        candidate.result_value_original = cleaned_val
        candidate.is_numeric = is_num
        candidate.numeric_value = dec_val
        changed_fields.append("result_value_original")

    if "unit_original" in updates:
        raw_unit = updates["unit_original"]
        candidate.unit_original = raw_unit.strip() if raw_unit and raw_unit.strip() else None
        changed_fields.append("unit_original")

    if "reference_range_original" in updates:
        raw_ref = updates["reference_range_original"]
        candidate.reference_range_original = (
            raw_ref.strip() if raw_ref and raw_ref.strip() else None
        )
        changed_fields.append("reference_range_original")

    if "printed_flag" in updates:
        raw_flag = updates["printed_flag"]
        candidate.printed_flag = raw_flag.strip().upper() if raw_flag and raw_flag.strip() else None
        changed_fields.append("printed_flag")

    candidate.review_status = CandidateReviewStatus.EDITED
    candidate.needs_review = (
        candidate.ocr_confidence is not None and candidate.ocr_confidence < Decimal("0.7000")
    )
    candidate.review_notes = (
        "human_edited_low_ocr_confidence"
        if candidate.needs_review
        else "human_edited"
    )
    candidate.reviewed_by_user_id = current_user.id
    candidate.reviewed_at = datetime.now(UTC)

    # Refresh non-binding suggestion when unmapped fields change cleanly.
    if candidate.mapped_parameter_id is None and any(
        f in changed_fields
        for f in ("test_name_original", "unit_original", "result_value_original")
    ):
        suggestion = suggest_canonical_match(
            db,
            raw_test_name=candidate.test_name_original,
            reported_unit=candidate.unit_original,
            is_numeric=candidate.is_numeric,
        )
        candidate.suggested_parameter_id = suggestion.suggested_parameter_id
        candidate.mapping_status = suggestion.mapping_status
        candidate.mapping_confidence = suggestion.mapping_confidence
        candidate.mapping_rationale = (
            suggestion.mapping_rationale[:500] if suggestion.mapping_rationale else None
        )

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_id,
        actor_role=actor_role,
        action="ocr_candidate_edited",
        resource_type="extracted_lab_candidate",
        resource_id=str(candidate.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "document_id": str(candidate.document_id),
            "changed_fields": sorted(changed_fields),
        },
    )
    db.commit()
    db.refresh(candidate)
    return _candidate_to_response(db, candidate)


def review_candidate_mapping(
    db: Session,
    *,
    current_user: User,
    candidate_id: uuid.UUID,
    request: CandidateMappingReviewRequest,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
) -> ExtractedCandidateResponse:
    """Confirm or reject canonical test mapping & optional unit conversion before approval."""
    candidate, _doc, actor_role, org_id, _ = _authorize_candidate_review(
        db,
        current_user=current_user,
        candidate_id=candidate_id,
        organization_id_header=organization_id_header,
        operation="ocr.candidate.mapping",
        purpose=purpose,
        ip_address_hash=ip_address_hash,
        for_update=True,
    )

    if candidate.review_status == CandidateReviewStatus.APPROVED:
        raise AppError(
            "Canonical mapping cannot be altered after clinical result approval.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="candidate_already_approved",
        )
    if candidate.review_status == CandidateReviewStatus.REJECTED:
        raise AppError(
            "Rejected candidates cannot be mapped.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="candidate_rejected_cannot_map",
        )

    now = datetime.now(UTC)
    if request.action == "reject":
        candidate.mapped_parameter_id = None
        candidate.normalized_test_name = None
        candidate.mapping_status = "rejected"
        candidate.convert_to_standard_unit = False
        candidate.mapped_by_user_id = current_user.id
        candidate.mapped_at = now
        audit_action = "ocr_candidate_mapping_rejected"
        meta: dict[str, object] = {"document_id": str(candidate.document_id)}
    else:
        target_param_id = request.parameter_id or candidate.suggested_parameter_id
        if target_param_id is None:
            raise AppError(
                "Select a canonical test parameter to confirm mapping.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="canonical_parameter_required",
            )
        param = TestCatalogueRepository(db).get_parameter_by_id(target_param_id)
        if param is None or not param.is_active:
            raise AppError(
                "Selected canonical test parameter does not exist or is inactive.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="test_parameter_not_found",
            )
        if request.convert_to_standard_unit:
            # Validate upfront so invalid/qualitative/missing-unit conversions fail closed.
            convert_analyte_value(
                db,
                parameter_id=param.id,
                numeric_value=candidate.numeric_value,
                is_numeric=candidate.is_numeric,
                from_unit=candidate.unit_original,
                to_unit=param.standard_unit,
                actor_user_id=current_user.id,
            )

        candidate.mapped_parameter_id = param.id
        candidate.normalized_test_name = param.name
        candidate.mapping_status = "confirmed"
        candidate.convert_to_standard_unit = request.convert_to_standard_unit
        candidate.mapped_by_user_id = current_user.id
        candidate.mapped_at = now
        audit_action = "ocr_candidate_mapping_confirmed"
        meta = {
            "document_id": str(candidate.document_id),
            "mapped_parameter_id": str(param.id),
            "convert_to_standard_unit": request.convert_to_standard_unit,
        }

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_id,
        actor_role=actor_role,
        action=audit_action,
        resource_type="extracted_lab_candidate",
        resource_id=str(candidate.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json=meta,
    )
    db.commit()
    db.refresh(candidate)
    return _candidate_to_response(db, candidate)


def _map_printed_flag(printed_flag: str | None) -> ResultFlag:
    """Preserve literally printed flags conservatively without diagnosing direction."""
    if not printed_flag:
        return ResultFlag.NORMAL
    normalized = printed_flag.strip().upper()
    if normalized in {"H", "HIGH"}:
        return ResultFlag.HIGH
    if normalized in {"L", "LOW"}:
        return ResultFlag.LOW
    if normalized == "CRITICAL_HIGH":
        return ResultFlag.CRITICAL_HIGH
    if normalized == "CRITICAL_LOW":
        return ResultFlag.CRITICAL_LOW
    if normalized in {"CRIT", "CRITICAL", "ABNORMAL", "*", "**", "!"}:
        return ResultFlag.QUALITY_ALERT
    return ResultFlag.NORMAL


def _parse_reference_bounds(ref_text: str | None) -> tuple[Decimal | None, Decimal | None]:
    if not ref_text:
        return None, None
    match = _RANGE_BOUNDS_RE.match(ref_text)
    if not match:
        return None, None
    try:
        low = Decimal(match.group("low").replace(",", ""))
        high = Decimal(match.group("high").replace(",", ""))
        return low, high
    except (InvalidOperation, ValueError):
        return None, None


def approve_extracted_candidate(
    db: Session,
    *,
    current_user: User,
    candidate_id: uuid.UUID,
    request: CandidateApproveRequest | None = None,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
) -> CandidateApproveResponse:
    """Explicitly confirm one OCR candidate into test_results with DB idempotency guards."""
    candidate, doc, actor_role, org_id, org_name = _authorize_candidate_review(
        db,
        current_user=current_user,
        candidate_id=candidate_id,
        organization_id_header=organization_id_header,
        operation="ocr.candidate.approve",
        purpose=purpose,
        ip_address_hash=ip_address_hash,
        for_update=True,
    )

    if candidate.review_status == CandidateReviewStatus.REJECTED:
        raise AppError(
            "Rejected candidates cannot be approved into confirmed laboratory results.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="candidate_rejected_cannot_approve",
        )

    repo = OcrProcessingRepository(db)
    if (
        candidate.review_status == CandidateReviewStatus.APPROVED
        or candidate.confirmed_test_result_id is not None
        or repo.find_confirmed_result_by_candidate(candidate.id) is not None
    ):
        raise AppError(
            "This candidate has already been approved and recorded as a confirmed result.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="candidate_already_approved",
        )

    now = datetime.now(UTC)
    report: LaboratoryReport | None = None
    if request is not None and request.report_id is not None:
        report = repo.get_report_by_id(request.report_id)
        if (
            report is None
            or report.document_id != doc.id
            or report.organization_id != org_id
            or report.patient_id != doc.patient_id
        ):
            raise AppError(
                "Target laboratory report does not belong to this document or organization.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="laboratory_report_not_found",
            )
    else:
        resolved_code = (
            request.report_code.strip()
            if request is not None and request.report_code and request.report_code.strip()
            else f"DOC-{str(doc.id)[:8].upper()}"
        )[:80]
        resolved_lab_name = (
            request.lab_name.strip()
            if request is not None and request.lab_name and request.lab_name.strip()
            else (org_name or "LabSense Verified Report")
        )[:180]
        report = repo.get_report_for_document(
            document_id=doc.id,
            organization_id=org_id,
            report_code=resolved_code,
        )
        if report is None:
            candidate_report = LaboratoryReport(
                patient_id=doc.patient_id,
                organization_id=org_id,
                document_id=doc.id,
                lab_name=resolved_lab_name,
                report_code=resolved_code,
                validation_status=ReportValidationStatus.PENDING_REVIEW,
                reviewed_by_user_id=current_user.id,
            )
            try:
                with db.begin_nested():
                    db.add(candidate_report)
                    db.flush()
                report = candidate_report
            except IntegrityError:
                report = repo.get_report_for_document(
                    document_id=doc.id,
                    organization_id=org_id,
                    report_code=resolved_code,
                )
                if report is None:
                    raise

    # Use only explicitly confirmed canonical mapping (never auto-confirm suggestions).
    cat_repo = TestCatalogueRepository(db)
    confirmed_param: TestParameter | None = None
    explicit_param_id = (
        request.mapped_parameter_id
        if request is not None and request.mapped_parameter_id is not None
        else None
    )
    if explicit_param_id is not None:
        confirmed_param = cat_repo.get_parameter_by_id(explicit_param_id)
        if confirmed_param is None or not confirmed_param.is_active:
            raise AppError(
                "Selected canonical test parameter was not found or is inactive.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="test_parameter_not_found",
            )
        candidate.mapped_parameter_id = confirmed_param.id
        candidate.normalized_test_name = confirmed_param.name
        candidate.mapping_status = "confirmed"
        candidate.mapped_by_user_id = current_user.id
        candidate.mapped_at = now
    elif request is not None and request.confirm_suggested_mapping:
        if (
            candidate.suggested_parameter_id is None
            or candidate.mapping_status == "rejected"
        ):
            raise AppError(
                "No valid suggested canonical test is available to confirm.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="no_suggested_mapping_available",
            )
        confirmed_param = cat_repo.get_parameter_by_id(candidate.suggested_parameter_id)
        if confirmed_param is None or not confirmed_param.is_active:
            raise AppError(
                "Suggested canonical test parameter was not found.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="test_parameter_not_found",
            )
        candidate.mapped_parameter_id = confirmed_param.id
        candidate.normalized_test_name = confirmed_param.name
        candidate.mapping_status = "confirmed"
        candidate.mapped_by_user_id = current_user.id
        candidate.mapped_at = now
    elif candidate.mapped_parameter_id is not None:
        confirmed_param = cat_repo.get_parameter_by_id(candidate.mapped_parameter_id)

    apply_conversion = (
        request.convert_to_standard_unit
        if request is not None and request.convert_to_standard_unit is not None
        else candidate.convert_to_standard_unit
    )
    standardized_num: Decimal | None = None
    standardized_unit: str | None = None
    conversion_applied = False
    conversion_provenance: dict[str, object] | None = None
    if apply_conversion:
        if confirmed_param is None:
            raise AppError(
                "Canonical test mapping must be confirmed before converting units.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="canonical_parameter_required",
            )
        standardized_num, conversion_provenance, _ = convert_analyte_value(
            db,
            parameter_id=confirmed_param.id,
            numeric_value=candidate.numeric_value,
            is_numeric=candidate.is_numeric,
            from_unit=candidate.unit_original,
            to_unit=confirmed_param.standard_unit,
            actor_user_id=current_user.id,
        )
        standardized_unit = confirmed_param.standard_unit
        conversion_applied = True
        candidate.convert_to_standard_unit = True

    verified_interval_id: uuid.UUID | None = None
    if request is not None and request.lab_reference_interval_id is not None:
        interval = cat_repo.get_reference_interval_by_id(request.lab_reference_interval_id)
        if (
            interval is None
            or not interval.is_active
            or interval.organization_id != org_id
        ):
            raise AppError(
                "Laboratory reference interval was not found for this organization.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="reference_interval_not_found",
            )
        if confirmed_param is None or interval.parameter_id != confirmed_param.id:
            raise AppError(
                "Laboratory reference interval does not match the confirmed canonical test.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="reference_interval_parameter_mismatch",
            )
        verified_interval_id = interval.id

    ref_low, ref_high = _parse_reference_bounds(candidate.reference_range_original)

    confirmed_result = TestResult(
        report_id=report.id,
        parameter_id=confirmed_param.id if confirmed_param else None,
        source_candidate_id=candidate.id,
        raw_parameter_name=candidate.test_name_original[:160],
        numeric_value=candidate.numeric_value if candidate.is_numeric else None,
        text_value=None if candidate.is_numeric else candidate.result_value_original[:160],
        unit=(candidate.unit_original or "")[:64],
        original_value_text=candidate.result_value_original[:200],
        original_numeric_value=candidate.numeric_value if candidate.is_numeric else None,
        original_unit=candidate.unit_original[:64] if candidate.unit_original else None,
        standardized_numeric_value=standardized_num,
        standardized_unit=standardized_unit,
        unit_conversion_applied=conversion_applied,
        conversion_provenance_json=conversion_provenance,
        lab_reference_interval_id=verified_interval_id,
        reference_low=ref_low,
        reference_high=ref_high,
        reference_range_text=candidate.reference_range_original,
        printed_flag=candidate.printed_flag,
        page_number=candidate.page_number,
        flag=_map_printed_flag(candidate.printed_flag),
        extraction_confidence=candidate.extraction_confidence,
        is_verified=True,
        approved_by_user_id=current_user.id,
        approved_at=now,
    )

    try:
        db.add(confirmed_result)
        db.flush()

        candidate.review_status = CandidateReviewStatus.APPROVED
        candidate.needs_review = False
        candidate.reviewed_by_user_id = current_user.id
        candidate.reviewed_at = now
        candidate.confirmed_test_result_id = confirmed_result.id
        db.flush()

        # Mark report validated once no unreviewed candidates remain on the document.
        remaining_unreviewed, _ = repo.list_candidates_for_document(
            doc.id, org_id, review_status=CandidateReviewStatus.PENDING, limit=1
        )
        remaining_edited, _ = repo.list_candidates_for_document(
            doc.id, org_id, review_status=CandidateReviewStatus.EDITED, limit=1
        )
        if not remaining_unreviewed and not remaining_edited:
            for doc_report in repo.list_reports_for_document(
                document_id=doc.id, organization_id=org_id
            ):
                if doc_report.validation_status == ReportValidationStatus.PENDING_REVIEW:
                    doc_report.validation_status = ReportValidationStatus.VALIDATED
                    doc_report.reviewed_by_user_id = current_user.id
            doc.processing_status = DocumentProcessingStatus.EXTRACTED

        AuditRepository(db).record(
            actor_user_id=current_user.id,
            organization_id=org_id,
            actor_role=actor_role,
            action="ocr_candidate_approved",
            resource_type="extracted_lab_candidate",
            resource_id=str(candidate.id),
            outcome="success",
            ip_address_hash=ip_address_hash,
            metadata_json={
                "document_id": str(doc.id),
                "test_result_id": str(confirmed_result.id),
                "report_id": str(report.id),
                "report_code": report.report_code,
            },
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "This candidate has already been approved and recorded as a confirmed result.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="candidate_already_approved",
        ) from exc

    db.refresh(candidate)
    db.refresh(confirmed_result)
    return CandidateApproveResponse(
        candidate=_candidate_to_response(db, candidate),
        confirmed_result=ConfirmedTestResultSummary.model_validate(confirmed_result),
    )


def reject_extracted_candidate(
    db: Session,
    *,
    current_user: User,
    candidate_id: uuid.UUID,
    rejection_reason: str | None = None,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
) -> ExtractedCandidateResponse:
    """Mark an OCR candidate as rejected so it can never become a confirmed TestResult."""
    candidate, doc, actor_role, org_id, _ = _authorize_candidate_review(
        db,
        current_user=current_user,
        candidate_id=candidate_id,
        organization_id_header=organization_id_header,
        operation="ocr.candidate.reject",
        purpose=purpose,
        ip_address_hash=ip_address_hash,
        for_update=True,
    )

    if candidate.review_status == CandidateReviewStatus.APPROVED:
        raise AppError(
            "Approved laboratory results cannot be rejected retroactively.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="candidate_already_approved",
        )
    if candidate.review_status == CandidateReviewStatus.REJECTED:
        raise AppError(
            "This candidate has already been rejected.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="candidate_already_rejected",
        )

    cleaned_reason = rejection_reason.strip()[:500] if rejection_reason else None
    candidate.review_status = CandidateReviewStatus.REJECTED
    candidate.needs_review = False
    candidate.rejection_reason = cleaned_reason or None
    candidate.reviewed_by_user_id = current_user.id
    candidate.reviewed_at = datetime.now(UTC)
    db.flush()

    repo = OcrProcessingRepository(db)
    remaining_pending, _ = repo.list_candidates_for_document(
        doc.id, org_id, review_status=CandidateReviewStatus.PENDING, limit=1
    )
    remaining_edited, _ = repo.list_candidates_for_document(
        doc.id, org_id, review_status=CandidateReviewStatus.EDITED, limit=1
    )
    if not remaining_pending and not remaining_edited:
        doc.processing_status = DocumentProcessingStatus.EXTRACTED

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_id,
        actor_role=actor_role,
        action="ocr_candidate_rejected",
        resource_type="extracted_lab_candidate",
        resource_id=str(candidate.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "document_id": str(doc.id),
            **({"reason": cleaned_reason} if cleaned_reason else {}),
        },
    )
    db.commit()
    db.refresh(candidate)
    return _candidate_to_response(db, candidate)
