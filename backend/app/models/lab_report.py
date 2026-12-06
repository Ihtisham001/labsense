"""Laboratory report, canonical test parameter, and test result models."""

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Numeric, String, Text, Uuid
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

    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("patients.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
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
    """Canonical laboratory analyte definition (e.g., Hemoglobin, Fasting Glucose)."""

    __tablename__ = "test_parameters"

    code: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    category: Mapped[str] = mapped_column(String(80), index=True, nullable=False)
    standard_unit: Mapped[str] = mapped_column(String(32), nullable=False)
    reference_low: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    reference_high: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    critical_low: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    critical_high: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    results = relationship("TestResult", back_populates="parameter")


class TestResult(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Individual extracted or entered laboratory measurement linked to a report and parameter."""

    __tablename__ = "test_results"

    report_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("laboratory_reports.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    parameter_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("test_parameters.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    raw_parameter_name: Mapped[str] = mapped_column(String(160), nullable=False)
    numeric_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    text_value: Mapped[str | None] = mapped_column(String(160), nullable=True)
    unit: Mapped[str] = mapped_column(String(32), nullable=False)
    reference_low: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    reference_high: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)
    flag: Mapped[ResultFlag] = mapped_column(
        Enum(ResultFlag, name="result_flag", native_enum=False),
        nullable=False,
        default=ResultFlag.NORMAL,
    )
    extraction_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    is_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    report = relationship("LaboratoryReport", back_populates="results")
    parameter = relationship("TestParameter", back_populates="results")
