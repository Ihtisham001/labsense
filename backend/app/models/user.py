"""User account model for RBAC and clinical/laboratory portal roles."""

import enum

from sqlalchemy import Boolean, Enum, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class UserRole(enum.StrEnum):
    """Supported platform roles for role-based access control."""

    PATIENT = "patient"
    DOCTOR = "doctor"
    LAB_TECHNICIAN = "lab_technician"
    ADMIN = "admin"


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Platform user account (authentication planned for a future milestone)."""

    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, name="user_role", native_enum=False),
        nullable=False,
        default=UserRole.DOCTOR,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Nullable until the authentication milestone introduces password/SSO credentials.
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)

    patient_profile = relationship("Patient", back_populates="user", uselist=False)
