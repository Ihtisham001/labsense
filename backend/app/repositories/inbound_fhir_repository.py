"""Organization-scoped queries for inbound FHIR quarantine jobs and staged items."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.models.inbound_fhir import (
    InboundFhirIngestionJob,
    InboundFhirQuarantineItem,
    InboundIngestionStatus,
    PatientMatchStatus,
)
from app.models.lab_report import LaboratoryReport, TestResult


class InboundFhirRepository:
    """Tenant-scoped SQLAlchemy queries for inbound FHIR quarantine workflow."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_job_by_id(self, job_id: uuid.UUID) -> InboundFhirIngestionJob | None:
        return self.session.scalar(
            select(InboundFhirIngestionJob).where(InboundFhirIngestionJob.id == job_id)
        )

    def get_job_for_update(self, job_id: uuid.UUID) -> InboundFhirIngestionJob | None:
        return self.session.scalar(
            select(InboundFhirIngestionJob)
            .where(InboundFhirIngestionJob.id == job_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    def find_job_by_nonce(
        self, *, integration_id: uuid.UUID, request_nonce_hash: str
    ) -> InboundFhirIngestionJob | None:
        return self.session.scalar(
            select(InboundFhirIngestionJob).where(
                InboundFhirIngestionJob.integration_id == integration_id,
                InboundFhirIngestionJob.request_nonce_hash == request_nonce_hash,
            )
        )

    def find_job_by_idempotency_key(
        self, *, integration_id: uuid.UUID, idempotency_key_hash: str
    ) -> InboundFhirIngestionJob | None:
        return self.session.scalar(
            select(InboundFhirIngestionJob).where(
                InboundFhirIngestionJob.integration_id == integration_id,
                InboundFhirIngestionJob.idempotency_key_hash == idempotency_key_hash,
            )
        )

    def list_jobs_for_organization(
        self,
        *,
        organization_id: uuid.UUID,
        status_filter: InboundIngestionStatus | None = None,
        integration_id: uuid.UUID | None = None,
        offset: int = 0,
        limit: int = 25,
    ) -> tuple[list[InboundFhirIngestionJob], int]:
        conditions = [InboundFhirIngestionJob.organization_id == organization_id]
        if status_filter is not None:
            conditions.append(InboundFhirIngestionJob.status == status_filter)
        if integration_id is not None:
            conditions.append(InboundFhirIngestionJob.integration_id == integration_id)

        total = int(
            self.session.scalar(
                select(func.count(InboundFhirIngestionJob.id)).where(*conditions)
            )
            or 0
        )
        if total == 0:
            return [], 0
        stmt = (
            select(InboundFhirIngestionJob)
            .where(*conditions)
            .order_by(InboundFhirIngestionJob.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(self.session.scalars(stmt).all()), total

    def list_stalled_jobs_for_update(
        self,
        *,
        organization_id: uuid.UUID,
        stale_before: datetime,
        limit: int = 25,
    ) -> list[InboundFhirIngestionJob]:
        stmt = (
            select(InboundFhirIngestionJob)
            .where(
                InboundFhirIngestionJob.organization_id == organization_id,
                InboundFhirIngestionJob.status.in_(
                    [InboundIngestionStatus.RECEIVED, InboundIngestionStatus.VALIDATED]
                ),
                or_(
                    InboundFhirIngestionJob.celery_task_id.is_(None),
                    InboundFhirIngestionJob.received_at <= stale_before,
                ),
            )
            .order_by(InboundFhirIngestionJob.created_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list(self.session.scalars(stmt).all())

    def get_item_by_id(self, item_id: uuid.UUID) -> InboundFhirQuarantineItem | None:
        return self.session.scalar(
            select(InboundFhirQuarantineItem).where(InboundFhirQuarantineItem.id == item_id)
        )

    def get_item_for_update(self, item_id: uuid.UUID) -> InboundFhirQuarantineItem | None:
        return self.session.scalar(
            select(InboundFhirQuarantineItem)
            .where(InboundFhirQuarantineItem.id == item_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    def list_items_for_organization(
        self,
        *,
        organization_id: uuid.UUID,
        review_status: InboundIngestionStatus | None = None,
        patient_match_status: PatientMatchStatus | None = None,
        resource_type: str | None = None,
        integration_id: uuid.UUID | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[InboundFhirQuarantineItem], int]:
        conditions = [InboundFhirQuarantineItem.organization_id == organization_id]
        if review_status is not None:
            conditions.append(InboundFhirQuarantineItem.review_status == review_status)
        if patient_match_status is not None:
            conditions.append(
                InboundFhirQuarantineItem.patient_match_status == patient_match_status
            )
        if resource_type:
            conditions.append(InboundFhirQuarantineItem.resource_type == resource_type)
        if integration_id is not None:
            conditions.append(InboundFhirQuarantineItem.integration_id == integration_id)

        total = int(
            self.session.scalar(
                select(func.count(InboundFhirQuarantineItem.id)).where(*conditions)
            )
            or 0
        )
        if total == 0:
            return [], 0
        stmt = (
            select(InboundFhirQuarantineItem)
            .where(*conditions)
            .order_by(InboundFhirQuarantineItem.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(self.session.scalars(stmt).all()), total

    def find_existing_items_by_external_id(
        self,
        *,
        organization_id: uuid.UUID,
        integration_id: uuid.UUID,
        resource_type: str,
        external_resource_id: str,
        exclude_item_id: uuid.UUID | None = None,
    ) -> list[InboundFhirQuarantineItem]:
        conditions = [
            InboundFhirQuarantineItem.organization_id == organization_id,
            InboundFhirQuarantineItem.integration_id == integration_id,
            InboundFhirQuarantineItem.resource_type == resource_type,
            InboundFhirQuarantineItem.external_resource_id == external_resource_id,
            InboundFhirQuarantineItem.review_status != InboundIngestionStatus.REJECTED,
        ]
        if exclude_item_id is not None:
            conditions.append(InboundFhirQuarantineItem.id != exclude_item_id)
        stmt = (
            select(InboundFhirQuarantineItem)
            .where(*conditions)
            .order_by(InboundFhirQuarantineItem.created_at.desc())
        )
        return list(self.session.scalars(stmt).all())

    def find_verified_results_for_conflict_check(
        self,
        *,
        organization_id: uuid.UUID,
        patient_id: uuid.UUID,
        parameter_id: uuid.UUID | None,
        raw_display_name: str | None,
    ) -> list[tuple[TestResult, LaboratoryReport]]:
        """Query verified org-scoped measurements for non-destructive conflict comparison."""
        name_cond = (
            func.lower(TestResult.raw_parameter_name) == raw_display_name.strip().lower()
            if raw_display_name
            else None
        )
        if parameter_id is not None and name_cond is not None:
            match_expr = or_(TestResult.parameter_id == parameter_id, name_cond)
        elif parameter_id is not None:
            match_expr = TestResult.parameter_id == parameter_id
        elif name_cond is not None:
            match_expr = name_cond
        else:
            return []

        stmt = (
            select(TestResult, LaboratoryReport)
            .join(LaboratoryReport, TestResult.report_id == LaboratoryReport.id)
            .where(
                and_(
                    LaboratoryReport.organization_id == organization_id,
                    LaboratoryReport.patient_id == patient_id,
                    TestResult.is_verified.is_(True),
                    match_expr,
                )
            )
            .order_by(LaboratoryReport.reported_at.desc(), TestResult.created_at.desc())
            .limit(5)
        )
        return list(self.session.execute(stmt).tuples().all())

    def summarize_organization_operations(
        self,
        *,
        organization_id: uuid.UUID,
        since_24h: datetime,
    ) -> dict[str, object]:
        """Compute strictly non-PHI counts and durations for organization inbound telemetry."""
        from app.models.audit_log import AuditLog

        jobs = list(
            self.session.scalars(
                select(InboundFhirIngestionJob).where(
                    InboundFhirIngestionJob.organization_id == organization_id
                )
            ).all()
        )
        items = list(
            self.session.scalars(
                select(InboundFhirQuarantineItem).where(
                    InboundFhirQuarantineItem.organization_id == organization_id
                )
            ).all()
        )
        durations_ms: list[int] = []
        for j in jobs:
            if j.completed_at and j.received_at:
                delta_ms = int((j.completed_at - j.received_at).total_seconds() * 1000)
                durations_ms.append(max(delta_ms, 0))

        auth_failures_24h = int(
            self.session.scalar(
                select(func.count(AuditLog.id)).where(
                    AuditLog.organization_id == organization_id,
                    AuditLog.action == "inbound.auth_failed",
                    AuditLog.occurred_at >= since_24h,
                )
            )
            or 0
        )
        validation_failures_24h = int(
            self.session.scalar(
                select(func.count(AuditLog.id)).where(
                    AuditLog.organization_id == organization_id,
                    AuditLog.action == "inbound.rejected_validation",
                    AuditLog.occurred_at >= since_24h,
                )
            )
            or 0
        )
        last_recovery = self.session.scalar(
            select(AuditLog)
            .where(
                AuditLog.organization_id == organization_id,
                AuditLog.action == "inbound.recovery_run",
            )
            .order_by(AuditLog.occurred_at.desc())
            .limit(1)
        )
        last_retention = self.session.scalar(
            select(AuditLog)
            .where(AuditLog.action == "retention.cleanup_executed")
            .order_by(AuditLog.occurred_at.desc())
            .limit(1)
        )
        return {
            "jobs_received_total": len(jobs),
            "jobs_validated": sum(1 for j in jobs if j.status == InboundIngestionStatus.VALIDATED),
            "jobs_quarantined": sum(
                1 for j in jobs if j.status == InboundIngestionStatus.QUARANTINED
            ),
            "jobs_awaiting_review": sum(
                1 for j in jobs if j.status == InboundIngestionStatus.AWAITING_REVIEW
            ),
            "jobs_failed": sum(1 for j in jobs if j.status == InboundIngestionStatus.FAILED),
            "jobs_retrying": sum(
                1
                for j in jobs
                if j.status in {InboundIngestionStatus.RECEIVED, InboundIngestionStatus.VALIDATED}
                and j.attempt_count > 0
            ),
            "items_quarantined": sum(
                1 for it in items if it.review_status == InboundIngestionStatus.QUARANTINED
            ),
            "items_awaiting_review": sum(
                1 for it in items if it.review_status == InboundIngestionStatus.AWAITING_REVIEW
            ),
            "items_approved": sum(
                1 for it in items if it.review_status == InboundIngestionStatus.APPROVED
            ),
            "items_rejected": sum(
                1 for it in items if it.review_status == InboundIngestionStatus.REJECTED
            ),
            "auth_failures_24h": auth_failures_24h,
            "validation_failures_24h": validation_failures_24h,
            "avg_processing_duration_ms": (
                round(sum(durations_ms) / len(durations_ms), 2) if durations_ms else None
            ),
            "latest_processing_duration_ms": durations_ms[-1] if durations_ms else None,
            "last_recovery_run_at": last_recovery.occurred_at if last_recovery else None,
            "last_recovery_summary": last_recovery.metadata_json if last_recovery else None,
            "last_retention_cleanup_at": last_retention.occurred_at if last_retention else None,
            "last_retention_summary": last_retention.metadata_json if last_retention else None,
        }
