"""Tenant-scoped repository for medical document metadata persistence."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.document import DocumentCategory, DocumentStatus, MedicalDocument
from app.repositories.base import BaseRepository


class DocumentRepository(BaseRepository[MedicalDocument]):
    """Data-access operations for MedicalDocument metadata records."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, MedicalDocument)

    def get_by_id(
        self, document_id: uuid.UUID, *, for_update: bool = False
    ) -> MedicalDocument | None:
        """Fetch a document record by primary key."""
        stmt = select(MedicalDocument).where(MedicalDocument.id == document_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(stmt)

    def get_by_id_for_organization(
        self,
        document_id: uuid.UUID,
        organization_id: uuid.UUID,
        *,
        include_archived: bool = False,
    ) -> MedicalDocument | None:
        """Fetch a document record strictly scoped to one organization."""
        stmt = select(MedicalDocument).where(
            MedicalDocument.id == document_id,
            MedicalDocument.organization_id == organization_id,
        )
        if not include_archived:
            stmt = stmt.where(MedicalDocument.document_status == DocumentStatus.ACTIVE)
        return self.session.scalar(stmt)

    def list_for_patient_in_organization(
        self,
        patient_id: uuid.UUID,
        organization_id: uuid.UUID,
        *,
        category: DocumentCategory | None = None,
        include_archived: bool = False,
    ) -> list[MedicalDocument]:
        """List medical documents for a patient strictly within one organization."""
        stmt = select(MedicalDocument).where(
            MedicalDocument.patient_id == patient_id,
            MedicalDocument.organization_id == organization_id,
            MedicalDocument.deleted_at.is_(None),
        )
        if category is not None:
            stmt = stmt.where(MedicalDocument.document_category == category)
        if not include_archived:
            stmt = stmt.where(MedicalDocument.document_status == DocumentStatus.ACTIVE)
        stmt = stmt.order_by(MedicalDocument.created_at.desc())
        return list(self.session.scalars(stmt).all())

    def list_for_patient(
        self,
        patient_id: uuid.UUID,
        *,
        category: DocumentCategory | None = None,
        include_archived: bool = False,
    ) -> list[MedicalDocument]:
        """List medical documents belonging to the owning patient."""
        stmt = select(MedicalDocument).where(
            MedicalDocument.patient_id == patient_id,
            MedicalDocument.deleted_at.is_(None),
        )
        if category is not None:
            stmt = stmt.where(MedicalDocument.document_category == category)
        if not include_archived:
            stmt = stmt.where(MedicalDocument.document_status == DocumentStatus.ACTIVE)
        stmt = stmt.order_by(MedicalDocument.created_at.desc())
        return list(self.session.scalars(stmt).all())

    def get_organization_storage_usage(self, organization_id: uuid.UUID) -> tuple[int, int]:
        """Return (total_document_count, total_stored_bytes) across non-purged org documents.

        Includes both active and soft-archived records until physical purge (`deleted_at`)
        completes, preventing simple archiving from bypassing quotas while releasing purged space.
        """
        stmt = select(
            func.count(MedicalDocument.id),
            func.coalesce(func.sum(MedicalDocument.file_size_bytes), 0),
        ).where(
            MedicalDocument.organization_id == organization_id,
            MedicalDocument.deleted_at.is_(None),
        )
        row = self.session.execute(stmt).one()
        return int(row[0] or 0), int(row[1] or 0)
