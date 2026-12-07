"""Tenant-scoped repository for OCR processing jobs, extracted candidates, and lab results."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.document import MedicalDocument
from app.models.lab_report import LaboratoryReport, TestParameter, TestResult
from app.models.ocr import (
    CandidateReviewStatus,
    DocumentProcessingJob,
    ExtractedLabCandidate,
    ProcessingJobStatus,
)
from app.repositories.base import BaseRepository


class OcrProcessingRepository(BaseRepository[DocumentProcessingJob]):
    """Persistence helpers for OCR jobs, candidate review workflow, and confirmed results."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, DocumentProcessingJob)

    def get_job_by_id(self, job_id: uuid.UUID) -> DocumentProcessingJob | None:
        """Fetch an OCR processing job by ID."""
        return self.session.scalar(
            select(DocumentProcessingJob).where(DocumentProcessingJob.id == job_id)
        )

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
            stmt = stmt.with_for_update()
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
