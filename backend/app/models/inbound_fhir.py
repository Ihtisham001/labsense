"""Isolated inbound HL7 FHIR R4 quarantine & clinician review models (Milestone 06D)."""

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


class InboundIngestionStatus(enum.StrEnum):
    """Lifecycle status for controlled inbound FHIR submissions and quarantined items."""

    RECEIVED = "received"
    VALIDATED = "validated"
    QUARANTINED = "quarantined"
    AWAITING_REVIEW = "awaiting_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    FAILED = "failed"


class PatientMatchStatus(enum.StrEnum):
    """Deterministic vs ambiguous vs clinician-verified patient matching outcomes."""

    UNMATCHED = "unmatched"
    MATCHED_VERIFIED_IDENTIFIER = "matched_verified_identifier"
    AMBIGUOUS = "ambiguous"
    MANUAL_LINKED = "manual_linked"
    NOT_APPLICABLE = "not_applicable"


class InboundDuplicateStatus(enum.StrEnum):
    """Duplicate & measurement conflict classification for quarantined FHIR resources."""

    UNIQUE = "unique"
    EXACT_DUPLICATE = "exact_duplicate"
    UPDATED_VERSION = "updated_version"
    CONFLICTING_MEASUREMENT = "conflicting_measurement"
    REPEATED_REPORT = "repeated_report"


class InboundFhirIngestionJob(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Quarantined inbound FHIR submission tracked separately from clinical tables.

    Raw FHIR JSON payloads are stored ONLY AES-256-GCM encrypted in private object
    storage (`quarantine_object_key`), never plaintext in PostgreSQL, Redis, or logs.
    """

    __tablename__ = "inbound_fhir_ingestion_jobs"
    __table_args__ = (
        Index(
            "ix_inbound_fhir_jobs_org_created",
            "organization_id",
            "created_at",
        ),
        Index(
            "ix_inbound_fhir_jobs_status_org",
            "organization_id",
            "status",
        ),
        Index(
            "uq_inbound_fhir_job_nonce",
            "integration_id",
            "request_nonce_hash",
            unique=True,
            postgresql_where=text("request_nonce_hash IS NOT NULL"),
        ),
        Index(
            "uq_inbound_fhir_job_idempotency",
            "integration_id",
            "idempotency_key_hash",
            unique=True,
            postgresql_where=text("idempotency_key_hash IS NOT NULL"),
        ),
    )

    ingestion_identifier: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    integration_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("external_fhir_integrations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    submitted_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    submission_auth_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    request_nonce_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    quarantine_storage_provider: Mapped[str] = mapped_column(String(48), nullable=False)
    quarantine_storage_bucket: Mapped[str] = mapped_column(String(128), nullable=False)
    quarantine_object_key: Mapped[str] = mapped_column(
        String(255), unique=True, nullable=False
    )

    fhir_version: Mapped[str] = mapped_column(String(24), nullable=False, default="4.0.1")
    root_resource_type: Mapped[str] = mapped_column(String(48), nullable=False)
    bundle_type: Mapped[str | None] = mapped_column(String(24), nullable=True)
    resource_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    status: Mapped[InboundIngestionStatus] = mapped_column(
        Enum(InboundIngestionStatus, name="inbound_ingestion_status", native_enum=False),
        nullable=False,
        default=InboundIngestionStatus.RECEIVED,
    )
    validation_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    validation_error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    validation_warning_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    validation_summary_json: Mapped[dict[str, object] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )

    celery_task_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_message_safe: Mapped[str | None] = mapped_column(String(500), nullable=True)

    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retention_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    quarantine_purged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    items = relationship(
        "InboundFhirQuarantineItem",
        back_populates="ingestion_job",
        cascade="all, delete-orphan",
    )


class InboundFhirQuarantineItem(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Individual quarantined FHIR resource staged for clinician review & provenance."""

    __tablename__ = "inbound_fhir_quarantine_items"
    __table_args__ = (
        Index(
            "ix_inbound_items_org_status",
            "organization_id",
            "review_status",
            "created_at",
        ),
        Index(
            "ix_inbound_items_ext_lookup",
            "organization_id",
            "integration_id",
            "resource_type",
            "external_resource_id",
        ),
        Index(
            "uq_inbound_item_approved_result",
            "approved_test_result_id",
            unique=True,
            postgresql_where=text("approved_test_result_id IS NOT NULL"),
        ),
    )

    ingestion_job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("inbound_fhir_ingestion_jobs.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    integration_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("external_fhir_integrations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    resource_type: Mapped[str] = mapped_column(String(48), nullable=False)
    external_resource_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    external_identifier_system: Mapped[str | None] = mapped_column(String(255), nullable=True)
    external_identifier_value: Mapped[str | None] = mapped_column(String(160), nullable=True)
    external_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_resource_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    # AES-256-GCM encrypted FHIR JSON snippet (never stored plaintext in DB)
    encrypted_resource_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    matched_patient_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("patients.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    patient_match_status: Mapped[PatientMatchStatus] = mapped_column(
        Enum(PatientMatchStatus, name="inbound_patient_match_status", native_enum=False),
        nullable=False,
        default=PatientMatchStatus.UNMATCHED,
    )
    patient_match_notes_json: Mapped[dict[str, object] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )
    consent_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    duplicate_status: Mapped[InboundDuplicateStatus] = mapped_column(
        Enum(InboundDuplicateStatus, name="inbound_duplicate_status", native_enum=False),
        nullable=False,
        default=InboundDuplicateStatus.UNIQUE,
    )
    conflicting_test_result_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("test_results.id", ondelete="SET NULL"),
        nullable=True,
    )
    conflict_summary_json: Mapped[dict[str, object] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )

    # Verbatim clinical fields preserved without silent coercion or guessing
    raw_code_system: Mapped[str | None] = mapped_column(String(255), nullable=True)
    raw_code: Mapped[str | None] = mapped_column(String(96), nullable=True)
    raw_display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    effective_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source_report_reference: Mapped[str | None] = mapped_column(String(160), nullable=True)
    raw_value_numeric: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    raw_value_text: Mapped[str | None] = mapped_column(String(200), nullable=True)
    raw_unit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reference_low: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    reference_high: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    reference_range_text: Mapped[str | None] = mapped_column(String(160), nullable=True)
    printed_flag: Mapped[str | None] = mapped_column(String(48), nullable=True)

    mapped_parameter_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("test_parameters.id", ondelete="SET NULL"),
        nullable=True,
    )
    mapping_status: Mapped[str] = mapped_column(String(32), nullable=False, default="unmapped")
    mapping_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)

    validation_status: Mapped[str] = mapped_column(String(32), nullable=False, default="valid")
    validation_issues_json: Mapped[list[dict[str, object]] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )
    provenance_json: Mapped[dict[str, object] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )

    review_status: Mapped[InboundIngestionStatus] = mapped_column(
        Enum(InboundIngestionStatus, name="inbound_review_status", native_enum=False),
        nullable=False,
        default=InboundIngestionStatus.QUARANTINED,
    )
    reviewed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)

    approved_test_result_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("test_results.id", ondelete="SET NULL"),
        nullable=True,
    )
    approved_report_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("laboratory_reports.id", ondelete="SET NULL"),
        nullable=True,
    )
    approved_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("medical_documents.id", ondelete="SET NULL"),
        nullable=True,
    )

    ingestion_job = relationship("InboundFhirIngestionJob", back_populates="items")
    matched_patient = relationship("Patient")
    mapped_parameter = relationship("TestParameter")
    conflicting_test_result = relationship(
        "TestResult", foreign_keys=[conflicting_test_result_id]
    )
    approved_test_result = relationship(
        "TestResult", foreign_keys=[approved_test_result_id]
    )
