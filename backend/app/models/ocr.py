"""OCR document processing jobs and human-reviewable extracted laboratory candidates."""

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class ProcessingJobStatus(enum.StrEnum):
    """Lifecycle status for asynchronous document OCR extraction jobs."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class OutboxEventStatus(enum.StrEnum):
    """Durable dispatch lifecycle for PostgreSQL transactional outbox events."""

    PENDING = "pending"
    RETRY_PENDING = "retry_pending"
    PUBLISHED = "published"
    FAILED = "failed"
    CANCELLED = "cancelled"


class CandidateReviewStatus(enum.StrEnum):
    """Human verification status separating OCR candidates from confirmed results."""

    PENDING = "pending"
    EDITED = "edited"
    APPROVED = "approved"
    REJECTED = "rejected"


class DocumentProcessingJob(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Asynchronous OCR & text-extraction execution record for a medical document."""

    __tablename__ = "document_processing_jobs"
    __table_args__ = (
        Index("ix_doc_proc_jobs_doc_created", "document_id", "created_at"),
        Index(
            "ix_doc_proc_jobs_org_status_created",
            "organization_id",
            "status",
            "created_at",
        ),
        Index(
            "uq_doc_proc_jobs_active_document",
            "document_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
            sqlite_where=text("status IN ('queued', 'running')"),
        ),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("medical_documents.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("patients.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    purpose: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        default="clinical_review",
        server_default="clinical_review",
    )
    status: Mapped[ProcessingJobStatus] = mapped_column(
        Enum(
            ProcessingJobStatus,
            name="processing_job_status",
            native_enum=False,
            values_callable=lambda enum_cls: [item.value for item in enum_cls],
        ),
        index=True,
        nullable=False,
        default=ProcessingJobStatus.QUEUED,
    )
    processing_stage: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="queued",
    )
    extraction_method: Mapped[str | None] = mapped_column(String(32), nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    extracted_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    extracted_pages_json: Mapped[list[dict[str, object]] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=True,
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message_safe: Mapped[str | None] = mapped_column(String(255), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_retries: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default="3"
    )
    celery_task_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True, index=True
    )
    dispatcher_backend: Mapped[str | None] = mapped_column(String(64), nullable=True)
    queue_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    worker_hostname: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    execution_lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    processing_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    candidates = relationship(
        "ExtractedLabCandidate",
        back_populates="processing_job",
        cascade="all, delete-orphan",
    )
    outbox_events = relationship(
        "OcrDispatchOutboxEvent",
        back_populates="processing_job",
        cascade="all, delete-orphan",
    )


class ExtractedLabCandidate(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Unconfirmed candidate laboratory entry extracted via PyMuPDF/Tesseract requiring review."""

    __tablename__ = "extracted_lab_candidates"
    __table_args__ = (
        Index(
            "ix_extracted_candidates_doc_org_page",
            "document_id",
            "organization_id",
            "page_number",
            "created_at",
        ),
    )

    processing_job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("document_processing_jobs.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("medical_documents.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("patients.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    test_name_original: Mapped[str] = mapped_column(String(200), nullable=False)
    normalized_test_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    result_value_original: Mapped[str] = mapped_column(String(200), nullable=False)
    is_numeric: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    numeric_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    unit_original: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reference_range_original: Mapped[str | None] = mapped_column(String(160), nullable=True)
    printed_flag: Mapped[str | None] = mapped_column(String(48), nullable=True)
    specimen: Mapped[str | None] = mapped_column(String(80), nullable=True)
    collection_date: Mapped[str | None] = mapped_column(String(64), nullable=True)
    page_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    source_text: Mapped[str] = mapped_column(Text, nullable=False)
    ocr_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    parser_confidence: Mapped[Decimal] = mapped_column(
        Numeric(5, 4), nullable=False, default=Decimal("0.0000")
    )
    extraction_confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    review_notes: Mapped[str | None] = mapped_column(String(255), nullable=True)
    review_status: Mapped[CandidateReviewStatus] = mapped_column(
        Enum(
            CandidateReviewStatus,
            name="candidate_review_status",
            native_enum=False,
            values_callable=lambda enum_cls: [item.value for item in enum_cls],
        ),
        index=True,
        nullable=False,
        default=CandidateReviewStatus.PENDING,
    )
    reviewed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    suggested_parameter_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("test_parameters.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    mapping_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="unmapped",
        server_default="unmapped",
    )
    mapping_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    mapping_rationale: Mapped[str | None] = mapped_column(String(500), nullable=True)
    mapped_parameter_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("test_parameters.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    mapped_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    mapped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    convert_to_standard_unit: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    confirmed_test_result_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "test_results.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_extracted_lab_candidates_confirmed_test_result_id",
        ),
        nullable=True,
    )

    processing_job = relationship("DocumentProcessingJob", back_populates="candidates")


class OcrDispatchOutboxEvent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Transactional outbox record storing durable non-PHI OCR broker dispatch intent."""

    __tablename__ = "ocr_dispatch_outbox_events"
    __table_args__ = (
        Index(
            "ix_ocr_outbox_pending_schedule",
            "status",
            "next_attempt_at",
            "created_at",
        ),
        Index(
            "uq_ocr_outbox_active_job",
            "job_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'retry_pending')"),
            sqlite_where=text("status IN ('pending', 'retry_pending')"),
        ),
    )

    job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("document_processing_jobs.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="ocr.dispatch_requested",
        server_default="ocr.dispatch_requested",
    )
    destination_queue: Mapped[str] = mapped_column(String(64), nullable=False)
    celery_task_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    payload_json: Mapped[dict[str, object]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
    )
    status: Mapped[OutboxEventStatus] = mapped_column(
        Enum(
            OutboxEventStatus,
            name="ocr_outbox_event_status",
            native_enum=False,
            values_callable=lambda enum_cls: [item.value for item in enum_cls],
        ),
        index=True,
        nullable=False,
        default=OutboxEventStatus.PENDING,
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default="5"
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    last_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_safe: Mapped[str | None] = mapped_column(String(255), nullable=True)

    processing_job = relationship("DocumentProcessingJob", back_populates="outbox_events")
