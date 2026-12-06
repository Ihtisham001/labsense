"""Patient record model with synthetic-data flag and soft-delete retention support."""

import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class Patient(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Core patient demographic and clinical-record anchor."""

    __tablename__ = "patients"

    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
    )
    mrn: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    date_of_birth: Mapped[date] = mapped_column(Date, nullable=False)
    sex: Mapped[str] = mapped_column(String(24), nullable=False)
    contact_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user = relationship("User", back_populates="patient_profile")
    consents = relationship(
        "PatientConsent",
        back_populates="patient",
        cascade="all, delete-orphan",
    )
    documents = relationship(
        "MedicalDocument",
        back_populates="patient",
        cascade="all, delete-orphan",
    )
    laboratory_reports = relationship(
        "LaboratoryReport",
        back_populates="patient",
        cascade="all, delete-orphan",
    )
