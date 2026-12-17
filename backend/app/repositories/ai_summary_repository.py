"""Tenant- and patient-scoped repository for AI-assisted laboratory summaries."""

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.ai_summary import AiLabSummary
from app.repositories.base import BaseRepository


class AiSummaryRepository(BaseRepository[AiLabSummary]):
    """Persistence helpers for non-deleted, within-retention AI laboratory summaries."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, AiLabSummary)

    def get_by_id(self, summary_id: uuid.UUID, *, for_update: bool = False) -> AiLabSummary | None:
        """Fetch an AI summary record by primary key."""
        stmt = select(AiLabSummary).where(AiLabSummary.id == summary_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(stmt)

    def list_for_patient(
        self,
        *,
        patient_id: uuid.UUID,
        organization_id: uuid.UUID | None,
        now: datetime,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[AiLabSummary], int]:
        """List active (non-deleted, non-expired) summaries scoped to patient and optional org."""
        base_stmt = select(AiLabSummary).where(
            AiLabSummary.patient_id == patient_id,
            AiLabSummary.deleted_at.is_(None),
            AiLabSummary.retention_expires_at > now,
        )
        count_stmt = select(func.count(AiLabSummary.id)).where(
            AiLabSummary.patient_id == patient_id,
            AiLabSummary.deleted_at.is_(None),
            AiLabSummary.retention_expires_at > now,
        )
        if organization_id is not None:
            base_stmt = base_stmt.where(AiLabSummary.organization_id == organization_id)
            count_stmt = count_stmt.where(AiLabSummary.organization_id == organization_id)

        total = int(self.session.scalar(count_stmt) or 0)
        stmt = (
            base_stmt.order_by(AiLabSummary.generated_at.desc())
            .offset(offset)
            .limit(limit)
        )
        items = list(self.session.scalars(stmt).all())
        return items, total
