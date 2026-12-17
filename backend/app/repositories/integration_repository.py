"""Organization-scoped persistence queries for external FHIR integrations."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.models.integration import (
    ExternalFhirIntegration,
    FhirOutboundTransferJob,
    OutboundTransferStatus,
    SmartOAuthLaunchState,
)


class IntegrationRepository:
    """Tenant-scoped queries for integration registries, OAuth states, and transfer jobs."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_by_id(self, integration_id: uuid.UUID) -> ExternalFhirIntegration | None:
        return self.session.scalar(
            select(ExternalFhirIntegration).where(
                ExternalFhirIntegration.id == integration_id
            )
        )

    def get_for_update(self, integration_id: uuid.UUID) -> ExternalFhirIntegration | None:
        return self.session.scalar(
            select(ExternalFhirIntegration)
            .where(ExternalFhirIntegration.id == integration_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    def list_for_organization(
        self,
        *,
        organization_id: uuid.UUID,
        include_inactive: bool = False,
    ) -> list[ExternalFhirIntegration]:
        conditions = [ExternalFhirIntegration.organization_id == organization_id]
        if not include_inactive:
            conditions.append(ExternalFhirIntegration.is_active.is_(True))
        stmt = (
            select(ExternalFhirIntegration)
            .where(*conditions)
            .order_by(ExternalFhirIntegration.created_at.desc())
        )
        return list(self.session.scalars(stmt).all())

    def get_launch_state_for_update(
        self,
        *,
        integration_id: uuid.UUID,
        state_hash: str,
    ) -> SmartOAuthLaunchState | None:
        stmt = (
            select(SmartOAuthLaunchState)
            .where(
                SmartOAuthLaunchState.integration_id == integration_id,
                SmartOAuthLaunchState.state_hash == state_hash,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return self.session.scalar(stmt)

    def get_transfer_job_by_id(
        self, transfer_job_id: uuid.UUID
    ) -> FhirOutboundTransferJob | None:
        return self.session.scalar(
            select(FhirOutboundTransferJob).where(
                FhirOutboundTransferJob.id == transfer_job_id
            )
        )

    def get_transfer_job_for_update(
        self, transfer_job_id: uuid.UUID
    ) -> FhirOutboundTransferJob | None:
        return self.session.scalar(
            select(FhirOutboundTransferJob)
            .where(FhirOutboundTransferJob.id == transfer_job_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    def find_transfer_by_idempotency_key(
        self,
        *,
        integration_id: uuid.UUID,
        idempotency_key_hash: str,
    ) -> FhirOutboundTransferJob | None:
        stmt = select(FhirOutboundTransferJob).where(
            FhirOutboundTransferJob.integration_id == integration_id,
            FhirOutboundTransferJob.idempotency_key_hash == idempotency_key_hash,
        )
        return self.session.scalar(stmt)

    def list_transfers_for_organization(
        self,
        *,
        organization_id: uuid.UUID,
        integration_id: uuid.UUID | None = None,
        offset: int = 0,
        limit: int = 25,
    ) -> tuple[list[FhirOutboundTransferJob], int]:
        conditions = [FhirOutboundTransferJob.organization_id == organization_id]
        if integration_id is not None:
            conditions.append(FhirOutboundTransferJob.integration_id == integration_id)

        total = int(
            self.session.scalar(
                select(func.count(FhirOutboundTransferJob.id)).where(*conditions)
            )
            or 0
        )
        if total == 0:
            return [], 0
        stmt = (
            select(FhirOutboundTransferJob)
            .where(*conditions)
            .order_by(FhirOutboundTransferJob.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(self.session.scalars(stmt).all()), total

    def list_stalled_outbound_transfers_for_update(
        self,
        *,
        organization_id: uuid.UUID,
        stale_before: datetime,
        limit: int = 25,
    ) -> list[FhirOutboundTransferJob]:
        stmt = (
            select(FhirOutboundTransferJob)
            .where(
                FhirOutboundTransferJob.organization_id == organization_id,
                or_(
                    and_(
                        FhirOutboundTransferJob.status == OutboundTransferStatus.QUEUED,
                        or_(
                            FhirOutboundTransferJob.celery_task_id.is_(None),
                            FhirOutboundTransferJob.queued_at <= stale_before,
                        ),
                    ),
                    and_(
                        FhirOutboundTransferJob.status == OutboundTransferStatus.PROCESSING,
                        FhirOutboundTransferJob.started_at <= stale_before,
                    ),
                ),
            )
            .order_by(FhirOutboundTransferJob.created_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list(self.session.scalars(stmt).all())
