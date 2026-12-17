"""Pydantic schemas for patient profile retrieval and self-service updates."""

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.schemas.validators import (
    ALLOWED_BLOOD_GROUPS,
    normalize_optional_phone,
    normalize_optional_text,
)


class PatientProfileMeResponse(BaseModel):
    """Full profile returned only to the authenticated owning patient."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID | None = None
    mrn: str
    full_name: str
    date_of_birth: date | None = None
    gender: str | None = None
    phone_number: str | None = None
    phone_verified: bool = False
    email: EmailStr | None = None
    blood_group: str | None = None
    address: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    country: str | None = None
    emergency_contact_name: str | None = None
    emergency_contact_phone: str | None = None
    is_synthetic: bool
    created_at: datetime
    updated_at: datetime


class PatientProfileUpdateRequest(BaseModel):
    """Validated self-service update payload for a patient's own profile."""

    model_config = ConfigDict(extra="forbid")

    full_name: str | None = Field(default=None, min_length=2, max_length=160)
    date_of_birth: date | None = None
    gender: str | None = Field(default=None, max_length=32)
    phone_number: str | None = Field(default=None, max_length=32)
    email: EmailStr | None = None
    blood_group: str | None = Field(default=None, max_length=16)
    address: str | None = Field(default=None, max_length=255)
    city: str | None = Field(default=None, max_length=100)
    state: str | None = Field(default=None, max_length=100)
    postal_code: str | None = Field(default=None, max_length=24)
    country: str | None = Field(default=None, max_length=100)
    emergency_contact_name: str | None = Field(default=None, max_length=160)
    emergency_contact_phone: str | None = Field(default=None, max_length=32)

    @field_validator("full_name")
    @classmethod
    def clean_full_name(cls, value: str | None) -> str | None:
        """Trim full_name and reject blank strings."""
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Full name must contain at least 2 non-space characters.")
        return cleaned

    @field_validator("date_of_birth")
    @classmethod
    def validate_dob(cls, value: date | None) -> date | None:
        """Reject future dates of birth."""
        if value is not None and value > date.today():
            raise ValueError("Date of birth cannot be in the future.")
        return value

    @field_validator("email", mode="before")
    @classmethod
    def clean_email(cls, value: object) -> str | None:
        """Normalize optional email address."""
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Email must be a string.")
        cleaned = value.strip().lower()
        return cleaned or None

    @field_validator("phone_number", "emergency_contact_phone", mode="before")
    @classmethod
    def validate_phones(cls, value: object) -> str | None:
        """Normalize and validate optional phone numbers."""
        return normalize_optional_phone(value)

    @field_validator("blood_group", mode="before")
    @classmethod
    def validate_blood_group(cls, value: object) -> str | None:
        """Validate optional ABO/Rh blood group notation."""
        cleaned = normalize_optional_text(value)
        if cleaned is None:
            return None
        normalized = cleaned.upper()
        if normalized not in ALLOWED_BLOOD_GROUPS:
            raise ValueError("Blood group must be one of A+, A-, B+, B-, AB+, AB-, O+, O-.")
        return normalized

    @field_validator(
        "gender",
        "address",
        "city",
        "state",
        "postal_code",
        "country",
        "emergency_contact_name",
        mode="before",
    )
    @classmethod
    def clean_optional_fields(cls, value: object) -> str | None:
        """Trim optional text fields."""
        return normalize_optional_text(value)


class AuthorizedPatientProfileResponse(BaseModel):
    """Patient profile returned to owning patient or consent-authorized org member."""

    id: uuid.UUID
    organization_id: uuid.UUID | None = None
    external_patient_reference: str | None = None
    consent_id: uuid.UUID | None = None
    consent_purpose: str | None = None
    full_name: str
    date_of_birth: date | None = None
    gender: str | None = None
    phone_number: str | None = None
    phone_verified: bool = False
    email: EmailStr | None = None
    blood_group: str | None = None
    address: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    country: str | None = None
    emergency_contact_name: str | None = None
    emergency_contact_phone: str | None = None
    is_synthetic: bool
    created_at: datetime
    updated_at: datetime
