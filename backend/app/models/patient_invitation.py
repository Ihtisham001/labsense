"""Organization-scoped patient invitation model with hashed single-use token."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class InvitationChannel(enum.StrEnum):
    """Supported delivery channels for patient invitations."""

    EMAIL = "email"
    SMS = "sms"


class InvitationStatus(enum.StrEnum):
    """Lifecycle status of an organization patient invitation."""

    PENDING = "pending"
    ACCEPTED = "accepted"
    EXPIRED = "expired"
    REVOKED = "revoked"


class PatientInvitation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Stores hashed single-use invitation tokens and verification codes; never raw tokens."""

    __tablename__ = "patient_invitations"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    invited_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    accepted_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    accepted_patient_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("patients.id", ondelete="SET NULL"),
        nullable=True,
    )
    token_hash: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        index=True,
        nullable=False,
    )
    verification_code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    delivery_channel: Mapped[InvitationChannel] = mapped_column(
        Enum(InvitationChannel, name="invitation_channel", native_enum=False),
        nullable=False,
    )
    invited_email: Mapped[str | None] = mapped_column(String(255), index=True, nullable=True)
    invited_phone: Mapped[str | None] = mapped_column(String(32), index=True, nullable=True)
    external_patient_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[InvitationStatus] = mapped_column(
        Enum(InvitationStatus, name="invitation_status", native_enum=False),
        nullable=False,
        default=InvitationStatus.PENDING,
        index=True,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
        nullable=False,
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    revocation_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    verification_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    organization = relationship("Organization", back_populates="patient_invitations")
