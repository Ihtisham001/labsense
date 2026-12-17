"""Repository for generated longitudinal PDF report metadata queries."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.generated_report import GeneratedReport


class GeneratedReportRepository:
    """Isolated SQLAlchemy queries for generated longitudinal reports."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_by_id(
        self, report_id: uuid.UUID, *, for_update: bool = False
    ) -> GeneratedReport | None:
        stmt = select(GeneratedReport).where(GeneratedReport.id == report_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(stmt)

    def list_for_patient(
        self,
        *,
        patient_id: uuid.UUID,
        organization_id: uuid.UUID | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[GeneratedReport], int]:
        conditions = [GeneratedReport.patient_id == patient_id]
        if organization_id is not None:
            conditions.append(GeneratedReport.organization_id == organization_id)

        total = int(
            self.session.scalar(
                select(func.count(GeneratedReport.id)).where(*conditions)
            )
            or 0
        )
        if total == 0:
            return [], 0

        stmt = (
            select(GeneratedReport)
            .where(*conditions)
            .order_by(GeneratedReport.generated_at.desc(), GeneratedReport.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(self.session.scalars(stmt).all()), total
