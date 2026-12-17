"""Retention enforcement, legal-hold checks, and idempotent scheduled cleanup service."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import status
from sqlalchemy import delete, null, or_, select, text, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.core.storage import DocumentStorageBackend, get_document_storage
from app.models.ai_summary import AiLabSummary
from app.models.audit_log import AuditLog
from app.models.auth_session import AuthSession
from app.models.document import DocumentStatus, MedicalDocument
from app.models.generated_report import GeneratedReport
from app.models.inbound_fhir import (
    InboundFhirIngestionJob,
    InboundFhirQuarantineItem,
    InboundIngestionStatus,
)
from app.models.lab_report import LaboratoryReport, TestResult
from app.models.ocr import DocumentProcessingJob, ProcessingJobStatus
from app.models.refresh_token import RefreshToken
from app.models.security_auth import AccountSecurityToken, MfaChallenge
from app.models.user import User, UserRole

logger = get_logger(__name__)


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


@dataclass(frozen=True)
class RetentionCleanupSummary:
    """Non-PHI summary counts produced by an idempotent retention cleanup run."""

    sessions_purged: int
    refresh_tokens_purged: int
    mfa_challenges_purged: int
    security_tokens_purged: int
    ai_payloads_wiped: int
    documents_physically_purged: int
    documents_skipped_legal_hold: int
    ocr_jobs_scrubbed: int
    ai_summaries_skipped_legal_hold: int = 0
    inbound_quarantine_purged: int = 0
    inbound_quarantine_skipped_legal_hold: int = 0
    reports_purged: int = 0
    reports_skipped_legal_hold: int = 0
    reports_storage_retried_purged: int = 0
    audit_logs_deleted: int = 0
    skipped_locked: bool = False


def has_inherited_legal_hold_for_ai_summary(db: Session, summary: AiLabSummary) -> bool:
    """Return True if any source document or referencing generated report holds a legal hold."""
    source_uuid_ids: list[uuid.UUID] = []
    for raw_id in summary.source_result_ids_json or []:
        try:
            source_uuid_ids.append(uuid.UUID(str(raw_id)))
        except (TypeError, ValueError):
            continue

    if source_uuid_ids:
        held_source_doc = db.scalar(
            select(MedicalDocument.id)
            .join(LaboratoryReport, LaboratoryReport.document_id == MedicalDocument.id)
            .join(TestResult, TestResult.report_id == LaboratoryReport.id)
            .where(
                TestResult.id.in_(source_uuid_ids),
                MedicalDocument.legal_hold.is_(True),
            )
            .limit(1)
        )
        if held_source_doc is not None:
            return True

    rep_stmt = select(GeneratedReport).where(
        GeneratedReport.patient_id == summary.patient_id,
        GeneratedReport.legal_hold.is_(True),
    )
    if summary.organization_id is not None:
        rep_stmt = rep_stmt.where(GeneratedReport.organization_id == summary.organization_id)

    summary_id_str = str(summary.id)
    for held_rep in db.scalars(rep_stmt).all():
        meta = held_rep.summary_json or {}
        if str(meta.get("included_ai_summary_id") or "") == summary_id_str:
            return True

    return False


def set_document_legal_hold(
    db: Session,
    *,
    document_id: uuid.UUID,
    legal_hold: bool,
    reason: str | None,
    current_user: User,
    ip_address_hash: str | None = None,
) -> MedicalDocument:
    """Toggle legal hold flag on a medical document (PLATFORM ADMIN only) with audit trail."""
    if current_user.role != UserRole.ADMIN:
        raise AppError(
            "Only platform administrators may modify document legal holds.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="insufficient_role",
        )

    doc = db.scalar(
        select(MedicalDocument)
        .where(MedicalDocument.id == document_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if doc is None:
        raise AppError(
            "Medical document not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="document_not_found",
        )
    if legal_hold and doc.deleted_at is not None:
        raise AppError(
            "Medical document has already been purged and cannot be placed on legal hold.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="document_already_purged",
        )

    cleaned_reason = reason.strip()[:500] if reason and reason.strip() else None
    doc.legal_hold = legal_hold
    doc.legal_hold_reason = cleaned_reason if legal_hold else None

    db.add(
        AuditLog(
            actor_user_id=current_user.id,
            organization_id=doc.organization_id,
            actor_role=current_user.role.value,
            action="document.legal_hold_enabled" if legal_hold else "document.legal_hold_released",
            resource_type="medical_document",
            resource_id=str(doc.id),
            outcome="success",
            ip_address_hash=ip_address_hash,
            metadata_json={"legal_hold": legal_hold},
        )
    )
    db.commit()
    db.refresh(doc)
    return doc


def run_scheduled_retention_cleanup(
    db: Session,
    *,
    settings: Settings,
    storage_backend: DocumentStorageBackend | None = None,
    now: datetime | None = None,
    actor_user_id: uuid.UUID | None = None,
    actor_role: str = "system",
) -> RetentionCleanupSummary:
    """Execute idempotent cleanup of expired credentials, AI narratives, OCR text, and docs.

    Never deletes audit_logs automatically and always respects `legal_hold=true` and
    `retention_until` timestamps. Soft archival (`document_status='archived'`) remains
    non-destructive unless `DOCUMENT_PHYSICAL_PURGE_ENABLED=true` and retention has expired.
    """
    current_time = _ensure_utc(now or datetime.now(UTC))
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        acquired = bool(db.scalar(text("SELECT pg_try_advisory_xact_lock(604201)")))
        if not acquired:
            logger.info("Skipping retention cleanup because another worker holds the lock")
            return RetentionCleanupSummary(
                sessions_purged=0,
                refresh_tokens_purged=0,
                mfa_challenges_purged=0,
                security_tokens_purged=0,
                ai_payloads_wiped=0,
                documents_physically_purged=0,
                documents_skipped_legal_hold=0,
                ocr_jobs_scrubbed=0,
                inbound_quarantine_purged=0,
                inbound_quarantine_skipped_legal_hold=0,
                reports_purged=0,
                reports_skipped_legal_hold=0,
                reports_storage_retried_purged=0,
                audit_logs_deleted=0,
                skipped_locked=True,
            )

    session_cutoff = current_time - timedelta(days=settings.auth_session_retention_days)
    token_cutoff = current_time - timedelta(days=settings.security_token_retention_days)
    ocr_cutoff = current_time - timedelta(days=settings.ocr_job_retention_days)

    # 1. Purge expired/revoked refresh tokens & auth sessions past grace period.
    tokens_res = db.execute(
        delete(RefreshToken).where(
            (RefreshToken.expires_at <= session_cutoff)
            | (
                RefreshToken.revoked_at.is_not(None)
                & (RefreshToken.revoked_at <= session_cutoff)
            )
        )
    )
    refresh_tokens_purged = int(getattr(tokens_res, "rowcount", 0) or 0)

    active_session_ids = select(RefreshToken.token_family_id).distinct()
    sessions_res = db.execute(
        delete(AuthSession).where(
            (
                (AuthSession.expires_at <= session_cutoff)
                | (
                    AuthSession.revoked_at.is_not(None)
                    & (AuthSession.revoked_at <= session_cutoff)
                )
            )
            & ~AuthSession.id.in_(active_session_ids)
        )
    )
    sessions_purged = int(getattr(sessions_res, "rowcount", 0) or 0)

    # 2. Purge expired or consumed MFA challenges and account verification/reset tokens.
    mfa_res = db.execute(
        delete(MfaChallenge).where(
            (MfaChallenge.expires_at <= token_cutoff)
            | (
                MfaChallenge.consumed_at.is_not(None)
                & (MfaChallenge.consumed_at <= token_cutoff)
            )
        )
    )
    mfa_challenges_purged = int(getattr(mfa_res, "rowcount", 0) or 0)

    sec_res = db.execute(
        delete(AccountSecurityToken).where(
            (AccountSecurityToken.expires_at <= token_cutoff)
            | (
                AccountSecurityToken.consumed_at.is_not(None)
                & (AccountSecurityToken.consumed_at <= token_cutoff)
            )
            | (
                AccountSecurityToken.invalidated_at.is_not(None)
                & (AccountSecurityToken.invalidated_at <= token_cutoff)
            )
        )
    )
    security_tokens_purged = int(getattr(sec_res, "rowcount", 0) or 0)

    # 3. Wipe narrative payloads on retention-expired or soft-deleted AI summaries cleanly,
    # skipping any summary whose source documents, reports, or patient records hold a legal hold.
    ai_candidates = list(
        db.scalars(
            select(AiLabSummary)
            .where(
                (
                    (AiLabSummary.retention_expires_at <= current_time)
                    | AiLabSummary.deleted_at.is_not(None)
                )
                & (
                    AiLabSummary.summary_json.is_not(None)
                    | AiLabSummary.source_references_json.is_not(None)
                )
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
    )
    ai_payloads_wiped = 0
    ai_summaries_skipped_legal_hold = 0
    for ai_row in ai_candidates:
        if has_inherited_legal_hold_for_ai_summary(db, ai_row):
            ai_summaries_skipped_legal_hold += 1
            continue
        ai_row.summary_json = null()
        ai_row.source_references_json = null()
        if ai_row.deleted_at is None:
            ai_row.deleted_at = current_time
        ai_payloads_wiped += 1
        db.add(
            AuditLog(
                actor_user_id=actor_user_id,
                organization_id=ai_row.organization_id,
                actor_role=actor_role,
                action="ai_summary.retention_purged",
                resource_type="ai_lab_summary",
                resource_id=str(ai_row.id),
                outcome="success",
                metadata_json={
                    "summary_identifier": ai_row.summary_identifier,
                    "patient_id": str(ai_row.patient_id),
                },
            )
        )

    # 4. Physical deletion for archived medical documents strictly after retention_until,
    # skipping legal holds and preserving soft-archived docs when physical purge is disabled.
    expired_docs = list(
        db.scalars(
            select(MedicalDocument)
            .where(
                MedicalDocument.document_status == DocumentStatus.ARCHIVED,
                MedicalDocument.retention_until.is_not(None),
                MedicalDocument.retention_until <= current_time,
                MedicalDocument.deleted_at.is_(None),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
    )
    documents_skipped_legal_hold = 0
    documents_physically_purged = 0
    storage = storage_backend
    doc_keys_to_delete: list[str] = []
    for doc in expired_docs:
        if doc.legal_hold:
            documents_skipped_legal_hold += 1
            continue
        if not settings.document_physical_purge_enabled:
            continue
        doc_keys_to_delete.append(doc.object_storage_key)
        doc.deleted_at = current_time
        documents_physically_purged += 1

    # 5. Scrub stale raw OCR extraction text older than ocr_cutoff (skipping legal holds).
    stale_ocr_jobs = list(
        db.scalars(
            select(DocumentProcessingJob)
            .join(MedicalDocument, MedicalDocument.id == DocumentProcessingJob.document_id)
            .where(
                DocumentProcessingJob.status.in_(
                    [ProcessingJobStatus.COMPLETED, ProcessingJobStatus.FAILED]
                ),
                DocumentProcessingJob.purged_at.is_(None),
                DocumentProcessingJob.created_at <= ocr_cutoff,
                MedicalDocument.legal_hold.is_(False),
                (
                    DocumentProcessingJob.extracted_text.is_not(None)
                    | DocumentProcessingJob.extracted_pages_json.is_not(None)
                ),
            )
        ).all()
    )
    ocr_jobs_scrubbed = 0
    for job in stale_ocr_jobs:
        job.extracted_text = None
        job.extracted_pages_json = None
        job.purged_at = current_time
        ocr_jobs_scrubbed += 1

    # 6. Purge expired inbound FHIR quarantine storage blobs & wipe encrypted resource JSON
    # on finalized/abandoned jobs while preserving provenance/audit logs and honoring legal holds.
    expired_inbound_jobs = list(
        db.scalars(
            select(InboundFhirIngestionJob)
            .where(
                InboundFhirIngestionJob.quarantine_purged_at.is_(None),
                InboundFhirIngestionJob.retention_expires_at.is_not(None),
                InboundFhirIngestionJob.retention_expires_at <= current_time,
                InboundFhirIngestionJob.status.in_(
                    [
                        InboundIngestionStatus.APPROVED,
                        InboundIngestionStatus.REJECTED,
                        InboundIngestionStatus.FAILED,
                        InboundIngestionStatus.QUARANTINED,
                        InboundIngestionStatus.AWAITING_REVIEW,
                    ]
                ),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
    )
    inbound_quarantine_purged = 0
    inbound_quarantine_skipped_legal_hold = 0
    inbound_keys_to_delete: list[str] = []
    for inb_job in expired_inbound_jobs:
        held_via_report = (
            select(LaboratoryReport.id)
            .join(MedicalDocument, MedicalDocument.id == LaboratoryReport.document_id)
            .where(
                LaboratoryReport.id == InboundFhirQuarantineItem.approved_report_id,
                MedicalDocument.legal_hold.is_(True),
            )
            .exists()
        )
        has_hold = db.scalar(
            select(InboundFhirQuarantineItem.id).where(
                InboundFhirQuarantineItem.ingestion_job_id == inb_job.id,
                or_(
                    select(MedicalDocument.id)
                    .where(
                        MedicalDocument.legal_hold.is_(True),
                        or_(
                            MedicalDocument.id == InboundFhirQuarantineItem.approved_document_id,
                            MedicalDocument.patient_id
                            == InboundFhirQuarantineItem.matched_patient_id,
                        ),
                    )
                    .exists(),
                    held_via_report,
                ),
            )
        )
        if has_hold is not None:
            inbound_quarantine_skipped_legal_hold += 1
            continue

        inbound_keys_to_delete.append(inb_job.quarantine_object_key)
        # Transition any unapproved items to REJECTED before wiping encrypted payload so they can
        # never be approved with empty `{}` payloads after retention cleanup.
        db.execute(
            update(InboundFhirQuarantineItem)
            .where(
                InboundFhirQuarantineItem.ingestion_job_id == inb_job.id,
                InboundFhirQuarantineItem.review_status.in_(
                    [
                        InboundIngestionStatus.QUARANTINED,
                        InboundIngestionStatus.AWAITING_REVIEW,
                    ]
                ),
            )
            .values(
                review_status=InboundIngestionStatus.REJECTED,
                reviewed_at=current_time,
                review_notes="Quarantine payload purged upon retention expiration prior to review.",
            )
            .execution_options(synchronize_session=False)
        )
        db.execute(
            update(InboundFhirQuarantineItem)
            .where(InboundFhirQuarantineItem.ingestion_job_id == inb_job.id)
            .values(encrypted_resource_json=null())
            .execution_options(synchronize_session=False)
        )
        inb_job.quarantine_purged_at = current_time
        inbound_quarantine_purged += 1

    # 7. Purge expired GeneratedReport PDFs & retry any partial-failure pending storage deletions
    # while skipping any report protected by an active legal hold.
    report_candidates = list(
        db.scalars(
            select(GeneratedReport)
            .where(
                or_(
                    (
                        GeneratedReport.purged_at.is_(None)
                        & GeneratedReport.retention_expires_at.is_not(None)
                        & (GeneratedReport.retention_expires_at <= current_time)
                    ),
                    GeneratedReport.storage_purge_status == "pending_storage_delete",
                )
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
    )
    reports_purged = 0
    reports_skipped_legal_hold = 0
    pending_report_deletions: list[tuple[uuid.UUID, uuid.UUID | None, str, bool]] = []
    for rep in report_candidates:
        if rep.legal_hold:
            reports_skipped_legal_hold += 1
            continue
        is_retry = rep.storage_purge_status == "pending_storage_delete"
        if not is_retry:
            rep.purged_at = current_time
            rep.storage_purge_status = "pending_storage_delete"
            reports_purged += 1
            db.add(
                AuditLog(
                    actor_user_id=actor_user_id,
                    organization_id=rep.organization_id,
                    actor_role=actor_role,
                    action="report.retention_purged",
                    resource_type="generated_report",
                    resource_id=str(rep.id),
                    outcome="success",
                    metadata_json={
                        "report_identifier": rep.report_identifier,
                        "patient_id": str(rep.patient_id),
                    },
                )
            )
        pending_report_deletions.append(
            (rep.id, rep.organization_id, rep.object_storage_key, is_retry)
        )

    summary = RetentionCleanupSummary(
        sessions_purged=sessions_purged,
        refresh_tokens_purged=refresh_tokens_purged,
        mfa_challenges_purged=mfa_challenges_purged,
        security_tokens_purged=security_tokens_purged,
        ai_payloads_wiped=ai_payloads_wiped,
        ai_summaries_skipped_legal_hold=ai_summaries_skipped_legal_hold,
        documents_physically_purged=documents_physically_purged,
        documents_skipped_legal_hold=documents_skipped_legal_hold,
        ocr_jobs_scrubbed=ocr_jobs_scrubbed,
        inbound_quarantine_purged=inbound_quarantine_purged,
        inbound_quarantine_skipped_legal_hold=inbound_quarantine_skipped_legal_hold,
        reports_purged=reports_purged,
        reports_skipped_legal_hold=reports_skipped_legal_hold,
        reports_storage_retried_purged=0,
        audit_logs_deleted=0,
    )

    db.add(
        AuditLog(
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action="retention.cleanup_executed",
            resource_type="retention_maintenance",
            outcome="success",
            metadata_json={
                "sessions_purged": summary.sessions_purged,
                "refresh_tokens_purged": summary.refresh_tokens_purged,
                "mfa_challenges_purged": summary.mfa_challenges_purged,
                "security_tokens_purged": summary.security_tokens_purged,
                "ai_payloads_wiped": summary.ai_payloads_wiped,
                "ai_summaries_skipped_legal_hold": summary.ai_summaries_skipped_legal_hold,
                "documents_physically_purged": summary.documents_physically_purged,
                "documents_skipped_legal_hold": summary.documents_skipped_legal_hold,
                "ocr_jobs_scrubbed": summary.ocr_jobs_scrubbed,
                "inbound_quarantine_purged": summary.inbound_quarantine_purged,
                "inbound_quarantine_skipped_legal_hold": (
                    summary.inbound_quarantine_skipped_legal_hold
                ),
                "reports_purged": summary.reports_purged,
                "reports_skipped_legal_hold": summary.reports_skipped_legal_hold,
                "audit_logs_deleted": 0,
            },
        )
    )
    db.commit()
    for obj_key in doc_keys_to_delete:
        if storage is None:
            storage = get_document_storage(settings)
        try:
            storage.delete_object(object_key=obj_key)
        except AppError as exc:
            if exc.status_code != 404:
                logger.warning(
                    "Retention document storage deletion deferred due to storage error",
                    extra={"extra_data": {"error_code": exc.error_code}},
                )
        except Exception as exc:
            logger.warning(
                "Retention document storage deletion deferred due to unexpected error",
                extra={"extra_data": {"error_type": type(exc).__name__}},
            )
    for inb_key in inbound_keys_to_delete:
        if storage is None:
            storage = get_document_storage(settings)
        try:
            storage.delete_object(object_key=inb_key)
        except AppError as exc:
            if exc.status_code != 404:
                logger.warning(
                    "Retention inbound quarantine storage deletion deferred due to storage error",
                    extra={"extra_data": {"error_code": exc.error_code}},
                )
        except Exception as exc:
            logger.warning(
                "Retention inbound quarantine storage deletion deferred due to unexpected error",
                extra={"extra_data": {"error_type": type(exc).__name__}},
            )

    reports_storage_retried_purged = 0
    for rep_id, rep_org_id, rep_obj_key, is_retry in pending_report_deletions:
        if storage is None:
            storage = get_document_storage(settings)
        try:
            try:
                storage.delete_object(object_key=rep_obj_key)
            except AppError as exc:
                if exc.status_code != 404:
                    raise
            db.execute(
                update(GeneratedReport)
                .where(GeneratedReport.id == rep_id)
                .values(storage_purge_status="purged", storage_purge_last_error=null())
                .execution_options(synchronize_session=False)
            )
            db.add(
                AuditLog(
                    actor_user_id=actor_user_id,
                    organization_id=rep_org_id,
                    actor_role=actor_role,
                    action="report.storage_object_deleted",
                    resource_type="generated_report",
                    resource_id=str(rep_id),
                    outcome="success",
                    metadata_json={"retry": is_retry},
                )
            )
            db.commit()
            if is_retry:
                reports_storage_retried_purged += 1
        except Exception as exc:
            db.rollback()
            db.execute(
                update(GeneratedReport)
                .where(GeneratedReport.id == rep_id)
                .values(
                    storage_purge_attempts=GeneratedReport.storage_purge_attempts + 1,
                    storage_purge_last_error=type(exc).__name__[:250],
                )
                .execution_options(synchronize_session=False)
            )
            db.add(
                AuditLog(
                    actor_user_id=actor_user_id,
                    organization_id=rep_org_id,
                    actor_role=actor_role,
                    action="report.storage_purge_failed",
                    resource_type="generated_report",
                    resource_id=str(rep_id),
                    outcome="failed",
                    metadata_json={"error_type": type(exc).__name__, "retry": is_retry},
                )
            )
            db.commit()

    summary = RetentionCleanupSummary(
        sessions_purged=summary.sessions_purged,
        refresh_tokens_purged=summary.refresh_tokens_purged,
        mfa_challenges_purged=summary.mfa_challenges_purged,
        security_tokens_purged=summary.security_tokens_purged,
        ai_payloads_wiped=summary.ai_payloads_wiped,
        ai_summaries_skipped_legal_hold=summary.ai_summaries_skipped_legal_hold,
        documents_physically_purged=summary.documents_physically_purged,
        documents_skipped_legal_hold=summary.documents_skipped_legal_hold,
        ocr_jobs_scrubbed=summary.ocr_jobs_scrubbed,
        inbound_quarantine_purged=summary.inbound_quarantine_purged,
        inbound_quarantine_skipped_legal_hold=summary.inbound_quarantine_skipped_legal_hold,
        reports_purged=summary.reports_purged,
        reports_skipped_legal_hold=summary.reports_skipped_legal_hold,
        reports_storage_retried_purged=reports_storage_retried_purged,
        audit_logs_deleted=0,
    )
    logger.info(
        "Executed scheduled retention cleanup",
        extra={
            "extra_data": {
                "sessions_purged": summary.sessions_purged,
                "ai_payloads_wiped": summary.ai_payloads_wiped,
                "ai_summaries_skipped_legal_hold": summary.ai_summaries_skipped_legal_hold,
                "documents_physically_purged": summary.documents_physically_purged,
                "documents_skipped_legal_hold": summary.documents_skipped_legal_hold,
                "ocr_jobs_scrubbed": summary.ocr_jobs_scrubbed,
            }
        },
    )
    return summary
