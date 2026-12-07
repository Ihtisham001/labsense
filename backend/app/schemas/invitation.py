"""Pydantic schemas for organization patient invitations and channel verification."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.models.patient_invitation import InvitationChannel, InvitationStatus
from app.schemas.validators import normalize_optional_phone, normalize_optional_text


class PatientInvitationCreateRequest(BaseModel):
    """Request payload for an organization to invite a patient."""

    model_config = ConfigDict(extra="forbid")

    delivery_channel: InvitationChannel
    invited_email: EmailStr | None = None
    invited_phone: str | None = Field(default=None, max_length=32)
    external_patient_reference: str | None = Field(default=None, min_length=2, max_length=128)
    expires_in_hours: int | None = Field(default=None, ge=1, le=720)

    @field_validator("invited_email", mode="before")
    @classmethod
    def clean_email(cls, value: object) -> str | None:
        """Normalize invited email address."""
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Invited email must be a string.")
        cleaned = value.strip().lower()
        return cleaned or None

    @field_validator("invited_phone", mode="before")
    @classmethod
    def clean_phone(cls, value: object) -> str | None:
        """Validate and normalize invited SMS phone number."""
        return normalize_optional_phone(value)

    @field_validator("external_patient_reference", mode="before")
    @classmethod
    def clean_ext_ref(cls, value: object) -> str | None:
        """Trim optional organization-scoped external patient reference."""
        return normalize_optional_text(value, min_len=2)

    @model_validator(mode="after")
    def validate_channel_recipient(self) -> "PatientInvitationCreateRequest":
        """Require the recipient matching the selected delivery channel."""
        if self.delivery_channel == InvitationChannel.EMAIL:
            if not self.invited_email:
                raise ValueError("invited_email is required when delivery_channel is 'email'.")
            self.invited_phone = None
        elif self.delivery_channel == InvitationChannel.SMS:
            if not self.invited_phone:
                raise ValueError("invited_phone is required when delivery_channel is 'sms'.")
            self.invited_email = None
        return self


class PatientInvitationResponse(BaseModel):
    """Public invitation metadata (never exposes raw invitation tokens or codes)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    delivery_channel: InvitationChannel
    invited_email: EmailStr | None = None
    invited_phone: str | None = None
    external_patient_reference: str | None = None
    status: InvitationStatus
    expires_at: datetime
    accepted_at: datetime | None = None
    revoked_at: datetime | None = None
    revocation_reason: str | None = None
    created_at: datetime
    updated_at: datetime


class PatientInvitationAcceptRequest(BaseModel):
    """Payload for an authenticated patient accepting a channel-verified invitation."""

    model_config = ConfigDict(extra="forbid")

    invitation_token: str = Field(min_length=20, max_length=256)
    verification_code: str = Field(min_length=6, max_length=16)
    expected_organization_id: uuid.UUID | None = None

    @field_validator("invitation_token", "verification_code")
    @classmethod
    def strip_secret(cls, value: str) -> str:
        """Trim surrounding whitespace from submitted secrets."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank.")
        return cleaned


class PatientInvitationAcceptResponse(BaseModel):
    """Confirmation returned when a patient establishes an organization relationship."""

    organization_id: uuid.UUID
    organization_name: str
    patient_id: uuid.UUID
    external_patient_reference: str | None = None
    consent_granted: Literal[False] = False
    message: str = (
        "Invitation accepted and organization link created. "
        "Explicit patient consent is still required before clinical data access."
    )


class PatientInvitationRevokeRequest(BaseModel):
    """Optional revocation reason when cancelling a pending invitation."""

    model_config = ConfigDict(extra="forbid")

    revocation_reason: str | None = Field(default=None, max_length=255)


class DevMailboxMessageResponse(BaseModel):
    """Development-only representation of local invitation dispatch (disabled in prod/staging)."""

    invitation_id: uuid.UUID
    organization_id: uuid.UUID
    organization_name: str
    channel: InvitationChannel
    recipient: str
    invitation_token: str
    verification_code: str
    expires_at: datetime
