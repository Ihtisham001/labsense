"""Medical document metadata model (binaries live in external encrypted object storage)."""

import enum
import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, Boolean, Date, DateTime, Enum, ForeignKey, Index, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class DocumentCategory(enum.StrEnum):
    """Supported Milestone 03B medical document categories."""

    LABORATORY_REPORT = "laboratory_report"
    BLOOD_TEST_REPORT = "blood_test_report"
    RADIOLOGY_REPORT = "radiology_report"
    PRESCRIPTION = "prescription"
    DISCHARGE_SUMMARY = "discharge_summary"
    MEDICAL_HISTORY = "medical_history"
    OTHER = "other"


class DocumentStatus(enum.StrEnum):
    """Lifecycle visibility status for stored medical documents."""

    ACTIVE = "active"
    ARCHIVED = "archived"


class DocumentType(enum.StrEnum):
    """Supported medical document classifications."""

    LAB_REPORT = "lab_report"
    PRESCRIPTION = "prescription"
    DISCHARGE_SUMMARY = "discharge_summary"
    IMAGING_REPORT = "imaging_report"
    OTHER = "other"


class DocumentProcessingStatus(enum.StrEnum):
    """Extraction and validation pipeline status for uploaded documents."""

    PENDING = "pending"
    PROCESSING = "processing"
    EXTRACTED = "extracted"
    REVIEW_REQUIRED = "review_required"
    FAILED = "failed"


class MedicalDocument(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Metadata and object-storage pointer for a medical document.

    Document payloads must never be stored in PostgreSQL columns.
    """

    __tablename__ = "medical_documents"
    __table_args__ = (
        Index(
            "ix_medical_documents_org_patient_status_created",
            "organization_id",
            "patient_id",
            "document_status",
            "created_at",
        ),
        Index(
            "ix_medical_documents_patient_status_created",
            "patient_id",
            "document_status",
            "created_at",
        ),
    )

    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("patients.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        index=True,
        nullable=True,
    )
    uploaded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    document_type: Mapped[DocumentType] = mapped_column(
        Enum(DocumentType, name="document_type", native_enum=False),
        nullable=False,
        default=DocumentType.LAB_REPORT,
    )
    document_category: Mapped[DocumentCategory] = mapped_column(
        Enum(DocumentCategory, name="document_category", native_enum=False),
        index=True,
        nullable=False,
        default=DocumentCategory.OTHER,
    )
    description: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    document_date: Mapped[date | None] = mapped_column(Date, index=True, nullable=True)
    document_status: Mapped[DocumentStatus] = mapped_column(
        Enum(DocumentStatus, name="document_status", native_enum=False),
        index=True,
        nullable=False,
        default=DocumentStatus.ACTIVE,
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    archive_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(120), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_provider: Mapped[str] = mapped_column(
        String(64), nullable=False, default="s3_compatible"
    )
    object_storage_bucket: Mapped[str] = mapped_column(String(128), nullable=False)
    object_storage_key: Mapped[str] = mapped_column(String(512), unique=True, nullable=False)
    encryption_key_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    processing_status: Mapped[DocumentProcessingStatus] = mapped_column(
        Enum(DocumentProcessingStatus, name="document_processing_status", native_enum=False),
        nullable=False,
        default=DocumentProcessingStatus.PENDING,
    )
    retention_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    legal_hold: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    legal_hold_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True, nullable=True
    )

    patient = relationship("Patient", back_populates="documents")
    laboratory_reports = relationship("LaboratoryReport", back_populates="document")
