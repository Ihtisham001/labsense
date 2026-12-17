"""Tenant-scoped repository for OCR processing jobs, extracted candidates, and lab results."""

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.document import MedicalDocument
from app.models.lab_report import LaboratoryReport, TestParameter, TestResult
from app.models.ocr import (
    CandidateReviewStatus,
    DocumentProcessingJob,
    ExtractedLabCandidate,
    OcrDispatchOutboxEvent,
    OutboxEventStatus,
    ProcessingJobStatus,
)
from app.repositories.base import BaseRepository


class OcrProcessingRepository(BaseRepository[DocumentProcessingJob]):
    """Persistence helpers for OCR jobs, candidate review workflow, and confirmed results."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, DocumentProcessingJob)

    def get_job_by_id(
        self, job_id: uuid.UUID, *, for_update: bool = False
    ) -> DocumentProcessingJob | None:
        """Fetch an OCR processing job by ID, optionally acquiring a row-level lock."""
        stmt = select(DocumentProcessingJob).where(DocumentProcessingJob.id == job_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(stmt)

    def get_active_job_for_document(self, document_id: uuid.UUID) -> DocumentProcessingJob | None:
        """Return currently queued or running job for a document, if any."""
        stmt = (
            select(DocumentProcessingJob)
            .where(
                DocumentProcessingJob.document_id == document_id,
                DocumentProcessingJob.status.in_(
                    [ProcessingJobStatus.QUEUED, ProcessingJobStatus.RUNNING]
                ),
            )
            .order_by(DocumentProcessingJob.created_at.desc())
        )
        return self.session.scalar(stmt)

    def get_latest_job_for_document(
        self,
        document_id: uuid.UUID,
        organization_id: uuid.UUID | None = None,
    ) -> DocumentProcessingJob | None:
        """Return most recent processing job scoped to a document and optional organization."""
        stmt = select(DocumentProcessingJob).where(
            DocumentProcessingJob.document_id == document_id
        )
        if organization_id is not None:
            stmt = stmt.where(DocumentProcessingJob.organization_id == organization_id)
        stmt = stmt.order_by(DocumentProcessingJob.created_at.desc())
        return self.session.scalar(stmt)

    def lock_document_for_processing(self, document_id: uuid.UUID) -> MedicalDocument | None:
        """Acquire a row-level lock on MedicalDocument when supported by Postgres."""
        stmt = select(MedicalDocument).where(MedicalDocument.id == document_id).with_for_update()
        return self.session.scalar(stmt)

    def count_jobs_for_document(self, document_id: uuid.UUID) -> int:
        """Count total OCR processing attempts recorded for a document."""
        stmt = select(func.count(DocumentProcessingJob.id)).where(
            DocumentProcessingJob.document_id == document_id
        )
        return int(self.session.scalar(stmt) or 0)

    def list_existing_source_keys(self, document_id: uuid.UUID) -> set[tuple[int, str]]:
        """Return (page_number, source_text) keys for all existing candidates on a document.

        Preserves historical PENDING, EDITED, APPROVED, and REJECTED candidates across
        reprocessing while preventing duplicate pending candidates on identical re-runs.
        """
        stmt = select(
            ExtractedLabCandidate.page_number,
            ExtractedLabCandidate.source_text,
        ).where(ExtractedLabCandidate.document_id == document_id)
        return {(int(page), str(src).strip()) for page, src in self.session.execute(stmt).all()}

    def has_unreviewed_candidates(self, document_id: uuid.UUID) -> bool:
        """Return True if any PENDING or EDITED candidate still awaits clinical confirmation."""
        stmt = select(func.count(ExtractedLabCandidate.id)).where(
            ExtractedLabCandidate.document_id == document_id,
            ExtractedLabCandidate.review_status.in_(
                [CandidateReviewStatus.PENDING, CandidateReviewStatus.EDITED]
            ),
        )
        return int(self.session.scalar(stmt) or 0) > 0

    def list_candidates_for_document(
        self,
        document_id: uuid.UUID,
        organization_id: uuid.UUID | None = None,
        *,
        review_status: CandidateReviewStatus | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[ExtractedLabCandidate], int]:
        """List extracted candidates scoped to document and optional tenant with pagination."""
        base_stmt = select(ExtractedLabCandidate).where(
            ExtractedLabCandidate.document_id == document_id
        )
        count_stmt = select(func.count(ExtractedLabCandidate.id)).where(
            ExtractedLabCandidate.document_id == document_id
        )
        if organization_id is not None:
            base_stmt = base_stmt.where(ExtractedLabCandidate.organization_id == organization_id)
            count_stmt = count_stmt.where(ExtractedLabCandidate.organization_id == organization_id)
        if review_status is not None:
            base_stmt = base_stmt.where(ExtractedLabCandidate.review_status == review_status)
            count_stmt = count_stmt.where(ExtractedLabCandidate.review_status == review_status)

        total = int(self.session.scalar(count_stmt) or 0)
        stmt = (
            base_stmt.order_by(
                ExtractedLabCandidate.page_number.asc(),
                ExtractedLabCandidate.created_at.asc(),
            )
            .offset(offset)
            .limit(limit)
        )
        items = list(self.session.scalars(stmt).all())
        return items, total

    def get_candidate_by_id(
        self, candidate_id: uuid.UUID, *, for_update: bool = False
    ) -> ExtractedLabCandidate | None:
        """Fetch an extracted lab candidate, locking row on approval/mutation when supported."""
        stmt = select(ExtractedLabCandidate).where(ExtractedLabCandidate.id == candidate_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(stmt)

    def find_confirmed_result_by_candidate(self, candidate_id: uuid.UUID) -> TestResult | None:
        """Return confirmed TestResult linked to a candidate, if already approved."""
        stmt = select(TestResult).where(TestResult.source_candidate_id == candidate_id)
        return self.session.scalar(stmt)

    def get_report_by_id(self, report_id: uuid.UUID) -> LaboratoryReport | None:
        """Return a LaboratoryReport by primary key."""
        return self.session.scalar(
            select(LaboratoryReport).where(LaboratoryReport.id == report_id)
        )

    def get_report_for_document(
        self,
        *,
        document_id: uuid.UUID,
        organization_id: uuid.UUID,
        report_code: str | None = None,
    ) -> LaboratoryReport | None:
        """Return existing LaboratoryReport scoped to document, org, and optional report_code."""
        stmt = select(LaboratoryReport).where(
            LaboratoryReport.document_id == document_id,
            LaboratoryReport.organization_id == organization_id,
        )
        if report_code is not None:
            stmt = stmt.where(LaboratoryReport.report_code == report_code)
        stmt = stmt.order_by(LaboratoryReport.created_at.asc())
        return self.session.scalar(stmt)

    def list_reports_for_document(
        self,
        *,
        document_id: uuid.UUID,
        organization_id: uuid.UUID,
    ) -> list[LaboratoryReport]:
        """List all LaboratoryReport records linked to a medical document within an organization."""
        stmt = (
            select(LaboratoryReport)
            .where(
                LaboratoryReport.document_id == document_id,
                LaboratoryReport.organization_id == organization_id,
            )
            .order_by(LaboratoryReport.created_at.asc())
        )
        return list(self.session.scalars(stmt).all())

    def find_matching_parameter(
        self, normalized_name: str | None, raw_name: str
    ) -> TestParameter | None:
        """Conservatively look up an existing canonical TestParameter without inventing new ones."""
        candidates = [name.strip().lower() for name in (normalized_name, raw_name) if name]
        if not candidates:
            return None
        for candidate in candidates:
            stmt = select(TestParameter).where(
                (func.lower(TestParameter.name) == candidate)
                | (func.lower(TestParameter.code) == candidate)
            )
            found = self.session.scalar(stmt)
            if found is not None:
                return found
        return None

    def list_confirmed_results_for_document(
        self,
        document_id: uuid.UUID,
        organization_id: uuid.UUID | None = None,
    ) -> list[TestResult]:
        """List human-verified TestResult records linked to a document's LaboratoryReport."""
        stmt = (
            select(TestResult)
            .join(LaboratoryReport, TestResult.report_id == LaboratoryReport.id)
            .where(LaboratoryReport.document_id == document_id)
        )
        if organization_id is not None:
            stmt = stmt.where(LaboratoryReport.organization_id == organization_id)
        stmt = stmt.order_by(TestResult.created_at.asc())
        return list(self.session.scalars(stmt).all())

    def get_job_for_organization(
        self, job_id: uuid.UUID, organization_id: uuid.UUID
    ) -> DocumentProcessingJob | None:
        """Fetch an OCR processing job scoped strictly to an organization."""
        stmt = select(DocumentProcessingJob).where(
            DocumentProcessingJob.id == job_id,
            DocumentProcessingJob.organization_id == organization_id,
        )
        return self.session.scalar(stmt)

    def list_active_jobs_for_organization(
        self, organization_id: uuid.UUID, *, limit: int = 50
    ) -> list[DocumentProcessingJob]:
        """Return queued or running jobs scoped to an organization."""
        stmt = (
            select(DocumentProcessingJob)
            .where(
                DocumentProcessingJob.organization_id == organization_id,
                DocumentProcessingJob.status.in_(
                    [ProcessingJobStatus.QUEUED, ProcessingJobStatus.RUNNING]
                ),
            )
            .order_by(DocumentProcessingJob.created_at.desc())
            .limit(limit)
        )
        return list(self.session.scalars(stmt).all())

    def list_recent_failed_jobs_for_organization(
        self, organization_id: uuid.UUID, *, limit: int = 20
    ) -> list[DocumentProcessingJob]:
        """Return recent failed OCR jobs scoped to an organization."""
        stmt = (
            select(DocumentProcessingJob)
            .where(
                DocumentProcessingJob.organization_id == organization_id,
                DocumentProcessingJob.status == ProcessingJobStatus.FAILED,
            )
            .order_by(
                DocumentProcessingJob.completed_at.desc(),
                DocumentProcessingJob.created_at.desc(),
            )
            .limit(limit)
        )
        return list(self.session.scalars(stmt).all())

    def list_stalled_jobs_for_organization(
        self,
        organization_id: uuid.UUID,
        *,
        stalled_cutoff: datetime,
        skip_locked: bool = False,
    ) -> list[DocumentProcessingJob]:
        """Return active jobs past retry/lease/start deadlines using optional SKIP LOCKED."""
        stmt = (
            select(DocumentProcessingJob)
            .where(
                DocumentProcessingJob.organization_id == organization_id,
                DocumentProcessingJob.status.in_(
                    [ProcessingJobStatus.QUEUED, ProcessingJobStatus.RUNNING]
                ),
                func.coalesce(
                    DocumentProcessingJob.next_retry_at,
                    DocumentProcessingJob.execution_lease_expires_at,
                    DocumentProcessingJob.started_at,
                    DocumentProcessingJob.created_at,
                )
                < stalled_cutoff,
            )
            .order_by(DocumentProcessingJob.created_at.asc())
        )
        if skip_locked:
            stmt = stmt.with_for_update(skip_locked=True).execution_options(
                populate_existing=True
            )
        return list(self.session.scalars(stmt).all())

    def claim_pending_outbox_events(
        self,
        *,
        now: datetime,
        limit: int = 20,
        organization_id: uuid.UUID | None = None,
        target_outbox_id: uuid.UUID | None = None,
    ) -> list[OcrDispatchOutboxEvent]:
        """Select due pending/retry outbox events using PostgreSQL FOR UPDATE SKIP LOCKED."""
        stmt = select(OcrDispatchOutboxEvent).where(
            OcrDispatchOutboxEvent.status.in_(
                [OutboxEventStatus.PENDING, OutboxEventStatus.RETRY_PENDING]
            ),
            OcrDispatchOutboxEvent.next_attempt_at.is_(None)
            | (OcrDispatchOutboxEvent.next_attempt_at <= now),
        )
        if organization_id is not None:
            stmt = stmt.where(OcrDispatchOutboxEvent.organization_id == organization_id)
        if target_outbox_id is not None:
            stmt = stmt.where(OcrDispatchOutboxEvent.id == target_outbox_id)
        stmt = (
            stmt.order_by(OcrDispatchOutboxEvent.created_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        return list(self.session.scalars(stmt).all())

    def list_active_outbox_for_job(
        self, job_id: uuid.UUID, *, for_update: bool = False
    ) -> list[OcrDispatchOutboxEvent]:
        """Return pending or retry-scheduled outbox events linked to a processing job."""
        stmt = select(OcrDispatchOutboxEvent).where(
            OcrDispatchOutboxEvent.job_id == job_id,
            OcrDispatchOutboxEvent.status.in_(
                [OutboxEventStatus.PENDING, OutboxEventStatus.RETRY_PENDING]
            ),
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list(self.session.scalars(stmt).all())

    def get_latest_outbox_for_job(self, job_id: uuid.UUID) -> OcrDispatchOutboxEvent | None:
        """Fetch most recent transactional outbox event for an OCR job."""
        stmt = (
            select(OcrDispatchOutboxEvent)
            .where(OcrDispatchOutboxEvent.job_id == job_id)
            .order_by(OcrDispatchOutboxEvent.created_at.desc())
        )
        return self.session.scalar(stmt)

    def summarize_organization_outbox(self, organization_id: uuid.UUID) -> dict[str, int]:
        """Count outbox events by lifecycle state for an organization (zero PHI)."""
        rows = self.session.execute(
            select(
                OcrDispatchOutboxEvent.status,
                func.count(OcrDispatchOutboxEvent.id),
            )
            .where(OcrDispatchOutboxEvent.organization_id == organization_id)
            .group_by(OcrDispatchOutboxEvent.status)
        ).all()
        counts: dict[OutboxEventStatus, int] = {
            status_val: 0 for status_val in OutboxEventStatus
        }
        for outbox_status, count_val in rows:
            counts[outbox_status] = int(count_val or 0)
        return {
            "outbox_pending_count": counts[OutboxEventStatus.PENDING],
            "outbox_retry_pending_count": counts[OutboxEventStatus.RETRY_PENDING],
            "outbox_failed_count": counts[OutboxEventStatus.FAILED],
        }

    def summarize_organization_jobs(
        self, organization_id: uuid.UUID, *, stalled_cutoff: datetime
    ) -> dict[str, int | None]:
        """Aggregate non-PHI operational counters and average duration for an organization."""
        rows = self.session.execute(
            select(
                DocumentProcessingJob.status,
                func.count(DocumentProcessingJob.id),
            )
            .where(DocumentProcessingJob.organization_id == organization_id)
            .group_by(DocumentProcessingJob.status)
        ).all()
        counts: dict[ProcessingJobStatus, int] = {
            status_val: 0 for status_val in ProcessingJobStatus
        }
        for job_status, count_val in rows:
            counts[job_status] = int(count_val or 0)

        stalled_count = int(
            self.session.scalar(
                select(func.count(DocumentProcessingJob.id)).where(
                    DocumentProcessingJob.organization_id == organization_id,
                    DocumentProcessingJob.status.in_(
                        [ProcessingJobStatus.QUEUED, ProcessingJobStatus.RUNNING]
                    ),
                    func.coalesce(
                        DocumentProcessingJob.next_retry_at,
                        DocumentProcessingJob.execution_lease_expires_at,
                        DocumentProcessingJob.started_at,
                        DocumentProcessingJob.created_at,
                    )
                    < stalled_cutoff,
                )
            )
            or 0
        )

        total_retries = int(
            self.session.scalar(
                select(func.coalesce(func.sum(DocumentProcessingJob.retry_count), 0)).where(
                    DocumentProcessingJob.organization_id == organization_id
                )
            )
            or 0
        )

        avg_duration_raw = self.session.scalar(
            select(func.avg(DocumentProcessingJob.processing_duration_ms)).where(
                DocumentProcessingJob.organization_id == organization_id,
                DocumentProcessingJob.status == ProcessingJobStatus.COMPLETED,
                DocumentProcessingJob.processing_duration_ms.is_not(None),
            )
        )
        avg_duration_ms = (
            int(round(float(avg_duration_raw))) if avg_duration_raw is not None else None
        )

        return {
            "queued_count": counts[ProcessingJobStatus.QUEUED],
            "running_count": counts[ProcessingJobStatus.RUNNING],
            "completed_count": counts[ProcessingJobStatus.COMPLETED],
            "failed_count": counts[ProcessingJobStatus.FAILED],
            "stalled_count": stalled_count,
            "total_retries": total_retries,
            "average_duration_ms": avg_duration_ms,
        }
