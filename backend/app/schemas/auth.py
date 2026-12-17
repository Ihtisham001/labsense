"""Pydantic schemas for cookie/JWT authentication requests and responses."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.models.user import UserRole
from app.schemas.validators import normalize_optional_phone

_WEAK_PASSWORDS = frozenset(
    {
        "password1234",
        "password12345",
        "password123456",
        "qwerty123456",
        "labsense1234",
        "labsense12345",
        "admin1234567",
        "changeme1234",
    }
)


def validate_password_complexity(value: str, *, email: str | None = None) -> str:
    """Enforce password complexity, whitespace/control hygiene, and anti-email checks."""
    if value != value.strip():
        raise ValueError("Password cannot start or end with whitespace.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("Password contains invalid control characters.")
    if value.lower() in _WEAK_PASSWORDS or len(set(value.lower())) < 5:
        raise ValueError("Password is too predictable; choose a stronger passphrase.")
    has_upper = any(ch.isupper() for ch in value)
    has_lower = any(ch.islower() for ch in value)
    has_digit = any(ch.isdigit() for ch in value)
    if not (has_upper and has_lower and has_digit):
        raise ValueError(
            "Password must include at least one uppercase letter, "
            "one lowercase letter, and one digit."
        )
    if email is not None:
        email_str = email.lower()
        local_part = email_str.split("@", 1)[0]
        pw_lower = value.lower()
        if pw_lower == email_str or (len(local_part) >= 5 and local_part in pw_lower):
            raise ValueError("Password must not match or embed your email identifier.")
    return value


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
        return validate_password_complexity(value)

    @model_validator(mode="after")
    def reject_email_derived_password(self) -> "RegisterRequest":
        """Reject passwords identical to or trivially containing the email local-part."""
        validate_password_complexity(self.password, email=str(self.email))
        return self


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
    email_verified: bool = False
    mfa_enabled: bool = False
    created_at: datetime
    last_login_at: datetime | None = None


class AuthSessionResponse(BaseModel):
    """Issued short-lived JWT access token and user profile (refresh token stays in cookie)."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    csrf_token: str
    user: UserResponse


class MfaChallengeResponse(BaseModel):
    """Response returned when primary password succeeds and TOTP/recovery MFA is required."""

    mfa_required: Literal[True] = True
    mfa_challenge_token: str
    expires_in: int
    allowed_methods: list[Literal["totp", "recovery_code"]] = ["totp", "recovery_code"]


class MfaEnrollStartRequest(BaseModel):
    """Optional password confirmation payload when initiating TOTP MFA enrollment."""

    model_config = ConfigDict(extra="forbid")

    current_password: str | None = Field(default=None, min_length=1, max_length=128)


class MfaEnrollStartResponse(BaseModel):
    """One-time TOTP enrollment secret & provisioning URI prior to confirmation."""

    secret: str
    otpauth_uri: str
    issuer: str
    mfa_enabled: bool = False


class MfaEnrollConfirmRequest(BaseModel):
    """Request confirming a valid TOTP code from the authenticator app."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=6, max_length=16)
    current_password: str | None = Field(default=None, min_length=1, max_length=128)


class MfaEnrollConfirmResponse(BaseModel):
    """One-time confirmation output revealing plaintext backup recovery codes once."""

    mfa_enabled: bool = True
    recovery_codes: list[str]
    message: str = "Two-factor authentication is active. Store recovery codes safely."


class MfaChallengeVerifyRequest(BaseModel):
    """Second-factor challenge verification payload completing password login."""

    model_config = ConfigDict(extra="forbid")

    mfa_challenge_token: str = Field(min_length=16, max_length=256)
    code: str = Field(min_length=4, max_length=32)


class MfaReauthRequest(BaseModel):
    """Reauthentication payload required to disable MFA or rotate backup codes."""

    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=4, max_length=32)


class MfaStatusResponse(BaseModel):
    """Non-secret MFA configuration status for the current user."""

    mfa_enabled: bool
    mfa_enrolled_at: datetime | None = None
    unused_recovery_codes_count: int = 0


class EmailVerificationRequest(BaseModel):
    """Optional email target for requesting a fresh account verification link."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr | None = None

    @field_validator("email", mode="before")
    @classmethod
    def normalize_optional_email(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Email must be a valid string.")
        cleaned = value.strip().lower()
        return cleaned or None


class EmailVerificationConfirmRequest(BaseModel):
    """Single-use verification token submitted to confirm account email ownership."""

    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=16, max_length=256)


class PasswordResetRequest(BaseModel):
    """Email submission requesting a single-use password recovery token."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("Email must be a valid string.")
        return value.strip().lower()


class PasswordResetConfirmRequest(BaseModel):
    """Single-use password reset token and validated replacement password."""

    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=16, max_length=256)
    new_password: str = Field(min_length=12, max_length=128)

    @field_validator("new_password")
    @classmethod
    def validate_new_password_strength(cls, value: str) -> str:
        """Enforce full password complexity on password reset."""
        return validate_password_complexity(value)


class AccountSecurityMessageResponse(BaseModel):
    """Generic non-enumerating status message for verification and recovery workflows."""

    message: str


class ActiveSessionItemResponse(BaseModel):
    """Sanitized active session descriptor for user session management."""

    session_id: uuid.UUID
    created_at: datetime
    expires_at: datetime
    is_current: bool


class ActiveSessionListResponse(BaseModel):
    """List of active non-revoked sessions belonging to the authenticated user."""

    items: list[ActiveSessionItemResponse]
    total: int


class RevokeSessionsResponse(BaseModel):
    """Summary of revoked authentication sessions."""

    revoked_count: int
    message: str


class CsrfTokenResponse(BaseModel):
    """CSRF double-submit bootstrap metadata for browser clients."""

    csrf_token: str
    has_refresh_cookie: bool


class LogoutResponse(BaseModel):
    """Confirmation payload after revoking the active session and refresh-token family."""

    message: str = "Successfully logged out."
