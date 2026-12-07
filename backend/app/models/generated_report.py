"""Generated longitudinal PDF report metadata model (PDF binaries live in private storage)."""

import uuid
from datetime import UTC, date, datetime

from sqlalchemy import JSON, BigInteger, Date, DateTime, ForeignKey, Index, Integer, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class GeneratedReport(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Metadata and private storage pointer for a generated longitudinal PDF report.

    Generated PDF binaries are stored exclusively in private object storage (never in DB columns)
    and accessed only through authorized, audited endpoints.
    """

    __tablename__ = "generated_reports"
    __table_args__ = (
        Index("ix_generated_reports_patient_gen", "patient_id", "generated_at"),
        Index(
            "ix_generated_reports_org_patient_gen",
            "organization_id",
            "patient_id",
            "generated_at",
        ),
    )

    report_identifier: Mapped[str] = mapped_column(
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
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    category_slug: Mapped[str | None] = mapped_column(String(64), nullable=True)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    measurement_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    biomarker_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unmapped_result_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    flag_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    summary_json: Mapped[dict[str, object] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=True,
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(
        String(120), nullable=False, default="application/pdf"
    )
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_provider: Mapped[str] = mapped_column(String(64), nullable=False)
    object_storage_bucket: Mapped[str] = mapped_column(String(128), nullable=False)
    object_storage_key: Mapped[str] = mapped_column(String(512), unique=True, nullable=False)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )

    patient = relationship("Patient")
    organization = relationship("Organization")
