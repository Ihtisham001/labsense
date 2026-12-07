"""Pydantic schemas for cookie/JWT authentication requests and responses."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.models.user import UserRole
from app.schemas.validators import normalize_optional_phone


class RegisterRequest(BaseModel):
    """Request payload for creating a new LabSense account."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    full_name: str = Field(min_length=2, max_length=160)
    password: str = Field(min_length=12, max_length=128)
    phone_number: str | None = Field(default=None, max_length=32)

    @field_validator("phone_number", mode="before")
    @classmethod
    def validate_phone(cls, value: object) -> str | None:
        """Validate optional registration phone number."""
        return normalize_optional_phone(value)

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> str:
        """Normalize email address to lowercase and strip surrounding whitespace."""
        if not isinstance(value, str):
            raise ValueError("Email must be a valid string.")
        return value.strip().lower()

    @field_validator("full_name")
    @classmethod
    def clean_full_name(cls, value: str) -> str:
        """Trim whitespace and reject blank names."""
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Full name must contain at least 2 non-space characters.")
        return cleaned

    @field_validator("password")
    @classmethod
    def validate_password_strength(cls, value: str) -> str:
        """Enforce baseline password complexity for clinical system accounts."""
        has_upper = any(ch.isupper() for ch in value)
        has_lower = any(ch.islower() for ch in value)
        has_digit = any(ch.isdigit() for ch in value)
        if not (has_upper and has_lower and has_digit):
            raise ValueError(
                "Password must include at least one uppercase letter, "
                "one lowercase letter, and one digit."
            )
        return value


class LoginRequest(BaseModel):
    """Request payload for email/password authentication."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> str:
        """Normalize email address to lowercase and strip surrounding whitespace."""
        if not isinstance(value, str):
            raise ValueError("Email must be a valid string.")
        return value.strip().lower()


class UserResponse(BaseModel):
    """Public representation of an authenticated user (excludes credentials)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    full_name: str
    role: UserRole
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None = None


class AuthSessionResponse(BaseModel):
    """Issued short-lived JWT access token and user profile (refresh token stays in cookie)."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    csrf_token: str
    user: UserResponse


class CsrfTokenResponse(BaseModel):
    """CSRF double-submit bootstrap metadata for browser clients."""

    csrf_token: str
    has_refresh_cookie: bool


class LogoutResponse(BaseModel):
    """Confirmation payload after revoking the active session and refresh-token family."""

    message: str = "Successfully logged out."
