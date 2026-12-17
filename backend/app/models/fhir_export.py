"""Metadata-only export tracking model for HL7 FHIR R4 interoperability exports."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class FhirExportRecord(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Metadata-only record of an authorized HL7 FHIR R4 interoperability export.

    Raw FHIR resource JSON and PHI clinical values are NEVER persisted in this table;
    only export identity, tenant/patient attribution, resource counts, and structural/
    terminology validation status are recorded.
    """

    __tablename__ = "fhir_export_records"
    __table_args__ = (
        Index("ix_fhir_exports_patient_exported", "patient_id", "exported_at"),
        Index(
            "ix_fhir_exports_org_patient_exported",
            "organization_id",
            "patient_id",
            "exported_at",
        ),
    )

    export_identifier: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("patients.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    requested_by_role: Mapped[str] = mapped_column(String(48), nullable=False)
    scope_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    purpose: Mapped[str] = mapped_column(String(64), nullable=False, default="clinical_review")
    fhir_version: Mapped[str] = mapped_column(String(16), nullable=False, default="4.0.1")
    resource_type: Mapped[str] = mapped_column(String(48), nullable=False)
    target_resource_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    bundle_type: Mapped[str | None] = mapped_column(String(24), nullable=True)
    resource_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    observation_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unmapped_terminology_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    validation_status: Mapped[str] = mapped_column(String(32), nullable=False, default="valid")
    validation_error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    validation_warning_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    summary_json: Mapped[dict[str, object] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=True,
    )
    exported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )

    patient = relationship("Patient")
    organization = relationship("Organization")
