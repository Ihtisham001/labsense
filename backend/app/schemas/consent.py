"""Pydantic schemas for patient consent grant, inspection, and revocation."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.consent import ConsentStatus
from app.services.authorization_service import CANONICAL_CONSENT_PURPOSES


class ConsentGrantRequest(BaseModel):
    """Payload to record an explicit patient consent for a specific organization and purpose."""

    model_config = ConfigDict(extra="forbid")

    organization_id: uuid.UUID
    purpose: str = Field(min_length=2, max_length=100)
    expires_at: datetime | None = None
    policy_version: str | None = Field(default="v1.0", min_length=1, max_length=64)
    granted_to_user_id: uuid.UUID | None = None
    audit_metadata: dict[str, Any] | None = None

    @field_validator("purpose")
    @classmethod
    def normalize_purpose(cls, value: str) -> str:
        """Normalize and validate consent purpose against canonical LabSense scopes."""
        cleaned = value.strip().lower()
        if len(cleaned) < 2:
            raise ValueError("Consent purpose must contain at least 2 characters.")
        if cleaned not in CANONICAL_CONSENT_PURPOSES:
            raise ValueError(
                "Unsupported consent purpose. Allowed values: "
                + ", ".join(sorted(CANONICAL_CONSENT_PURPOSES))
            )
        return cleaned


class ConsentRevokeRequest(BaseModel):
    """Optional revocation reason recorded when withdrawing consent."""

    model_config = ConfigDict(extra="forbid")

    revocation_reason: str | None = Field(default=None, max_length=500)


class ConsentResponse(BaseModel):
    """Consent lifecycle record."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    patient_id: uuid.UUID
    organization_id: uuid.UUID | None = None
    granted_to_user_id: uuid.UUID | None = None
    recorded_by_user_id: uuid.UUID | None = None
    revoked_by_user_id: uuid.UUID | None = None
    purpose: str
    policy_version: str | None = None
    status: ConsentStatus
    granted_at: datetime
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    revocation_reason: str | None = None
    audit_metadata: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime
