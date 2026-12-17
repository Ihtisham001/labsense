"""Laboratory report, canonical test parameter, and test result models."""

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


class ReportValidationStatus(enum.StrEnum):
    """Quality-assurance state of a laboratory report."""

    PENDING_REVIEW = "pending_review"
    VALIDATED = "validated"
    FLAGGED_QUALITY_ALERT = "flagged_quality_alert"
    REJECTED = "rejected"


class ResultFlag(enum.StrEnum):
    """Reference-range and data-quality classification for an individual test result."""

    NORMAL = "normal"
    LOW = "low"
    HIGH = "high"
    CRITICAL_LOW = "critical_low"
    CRITICAL_HIGH = "critical_high"
    QUALITY_ALERT = "quality_alert"


class LaboratoryReport(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Structured header for a laboratory diagnostic report."""

    __tablename__ = "laboratory_reports"
    __table_args__ = (
        Index(
            "uq_laboratory_reports_doc_org_code",
            "document_id",
            "organization_id",
            "report_code",
            unique=True,
            postgresql_where=text("document_id IS NOT NULL"),
            sqlite_where=text("document_id IS NOT NULL"),
        ),
        Index(
            "ix_lab_reports_patient_org_dates",
            "patient_id",
            "organization_id",
            "collected_at",
            "reported_at",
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
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("medical_documents.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    lab_name: Mapped[str] = mapped_column(String(180), nullable=False)
    report_code: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    collected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    validation_status: Mapped[ReportValidationStatus] = mapped_column(
        Enum(ReportValidationStatus, name="report_validation_status", native_enum=False),
        nullable=False,
        default=ReportValidationStatus.PENDING_REVIEW,
    )
    reviewed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    patient = relationship("Patient", back_populates="laboratory_reports")
    document = relationship("MedicalDocument", back_populates="laboratory_reports")
    results = relationship(
        "TestResult",
        back_populates="report",
        cascade="all, delete-orphan",
    )


class TestParameter(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Canonical or organization-scoped laboratory analyte definition."""

    __test__ = False
    __tablename__ = "test_parameters"
    __table_args__ = (
        Index("ix_test_parameters_code", "code"),
        Index(
            "uq_test_parameters_global_code",
            "code",
            unique=True,
            postgresql_where=text("organization_id IS NULL"),
            sqlite_where=text("organization_id IS NULL"),
        ),
        Index(
            "uq_test_parameters_org_code",
            "organization_id",
            "code",
            unique=True,
            postgresql_where=text("organization_id IS NOT NULL"),
            sqlite_where=text("organization_id IS NOT NULL"),
        ),
    )

    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    category: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    category_slug: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    loinc_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    value_type: Mapped[str] = mapped_column(
        String(24), nullable=False, default="numeric", server_default="numeric"
    )
    standard_unit: Mapped[str] = mapped_column(String(32), nullable=False)
    reference_low: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    reference_high: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    critical_low: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    critical_high: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )

    organization = relationship("Organization")
    results = relationship("TestResult", back_populates="parameter")
    aliases = relationship(
        "TestParameterAlias",
        back_populates="parameter",
        cascade="all, delete-orphan",
    )
    org_overrides = relationship(
        "TestParameterOrgOverride",
        back_populates="parameter",
        cascade="all, delete-orphan",
    )
    conversion_rules = relationship(
        "UnitConversionRule",
        back_populates="parameter",
        cascade="all, delete-orphan",
    )
    reference_intervals = relationship("LabReferenceInterval", back_populates="parameter")


class TestResult(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Individual extracted or entered laboratory measurement linked to a report and parameter.

    ``parameter_id`` is intentionally nullable so clinician-approved results from external
    reports whose analyte names or units do not map cleanly to a pre-seeded ``TestParameter``
    dictionary entry are preserved verbatim without inventing normalizations or ranges.
    """

    __test__ = False
    __tablename__ = "test_results"
    __table_args__ = (
        Index(
            "ix_test_results_param_verified_approved",
            "parameter_id",
            "is_verified",
            "approved_at",
        ),
        Index(
            "ix_test_results_report_param_verified",
            "report_id",
            "parameter_id",
            "is_verified",
        ),
    )

    report_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("laboratory_reports.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    parameter_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("test_parameters.id", ondelete="RESTRICT"),
        index=True,
        nullable=True,
    )
    source_candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("extracted_lab_candidates.id", ondelete="SET NULL"),
        unique=True,
        nullable=True,
    )
    raw_parameter_name: Mapped[str] = mapped_column(String(160), nullable=False)
    numeric_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    text_value: Mapped[str | None] = mapped_column(String(160), nullable=True)
    unit: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    reference_low: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    reference_high: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    reference_range_text: Mapped[str | None] = mapped_column(String(160), nullable=True)
    printed_flag: Mapped[str | None] = mapped_column(String(48), nullable=True)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    flag: Mapped[ResultFlag] = mapped_column(
        Enum(ResultFlag, name="result_flag", native_enum=False),
        nullable=False,
        default=ResultFlag.NORMAL,
    )
    extraction_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    original_value_text: Mapped[str | None] = mapped_column(String(200), nullable=True)
    original_numeric_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    original_unit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    standardized_numeric_value: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 4), nullable=True
    )
    standardized_unit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    unit_conversion_applied: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    conversion_provenance_json: Mapped[dict[str, object] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=True,
    )
    lab_reference_interval_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("lab_reference_intervals.id", ondelete="SET NULL"),
        nullable=True,
    )
    is_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    report = relationship("LaboratoryReport", back_populates="results")
    parameter = relationship("TestParameter", back_populates="results")
