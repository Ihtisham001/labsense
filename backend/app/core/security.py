"""Cryptographic, origin, and CSRF helpers for Argon2id, JWT, and cookie auth."""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Request, status

from app.core.config import Settings
from app.core.exceptions import AppError
from app.models.user import UserRole

_password_hasher = PasswordHasher()
# Precomputed once at import to equalize login timing when an email is unknown.
_DUMMY_PASSWORD_HASH = _password_hasher.hash("LabSense-Dummy-Timing-Guard-99!")


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    try:
        return bool(_password_hasher.verify(password_hash, plain_password))
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def verify_dummy_password(plain_password: str) -> None:
    """Execute an Argon2id verification against a dummy hash to mitigate user enumeration."""
    verify_password(plain_password, _DUMMY_PASSWORD_HASH)


def create_access_token(
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    role: UserRole,
    settings: Settings,
    expires_delta: timedelta | None = None,
) -> tuple[str, int]:
    """Create a signed JWT access token bound to a persistent session ID (`sid`)."""
    now = datetime.now(UTC)
    ttl = expires_delta or timedelta(minutes=settings.auth_access_token_expire_minutes)
    expires_at = now + ttl

    payload = {
        "sub": str(user_id),
        "sid": str(session_id),
        "role": role.value,
        "type": "access",
        "iss": settings.auth_jwt_issuer,
        "aud": settings.auth_jwt_audience,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
        "jti": str(uuid.uuid4()),
    }
    encoded = jwt.encode(
        payload,
        settings.auth_jwt_secret,
        algorithm=settings.auth_jwt_algorithm,
    )
    return encoded, max(int(ttl.total_seconds()), 0)


def decode_access_token(token: str, settings: Settings) -> dict[str, Any]:
    """Validate JWT signature, expiration, issuer, audience, session ID, and claims."""
    try:
        payload = jwt.decode(
            token,
            settings.auth_jwt_secret,
            algorithms=[settings.auth_jwt_algorithm],
            issuer=settings.auth_jwt_issuer,
            audience=settings.auth_jwt_audience,
            options={"require": ["sub", "sid", "role", "type", "exp", "iat", "iss", "aud"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AppError(
            "Access token has expired.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="token_expired",
        ) from exc
    except jwt.PyJWTError as exc:
        raise AppError(
            "Invalid authentication credentials.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="invalid_token",
        ) from exc

    if payload.get("type") != "access":
        raise AppError(
            "Invalid token type.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="invalid_token",
        )

    try:
        uuid.UUID(str(payload["sub"]))
        uuid.UUID(str(payload["sid"]))
        UserRole(str(payload["role"]))
    except (ValueError, KeyError) as exc:
        raise AppError(
            "Invalid authentication credentials.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="invalid_token",
        ) from exc

    return payload


def generate_refresh_token() -> str:
    """Generate a cryptographically random opaque refresh token."""
    return secrets.token_urlsafe(48)


def generate_csrf_token() -> str:
    """Generate a cryptographically random double-submit CSRF token."""
    return secrets.token_urlsafe(32)


def generate_invitation_token() -> str:
    """Generate a cryptographically random single-use patient invitation token."""
    return secrets.token_urlsafe(32)


def generate_verification_code() -> str:
    """Generate an 8-character cryptographic channel verification code."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def hash_refresh_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest of an opaque token or verification secret."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _normalize_origin(raw_url: str) -> str | None:
    parsed = urlsplit(raw_url.strip())
    if not parsed.scheme or not parsed.netloc:
        return None
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def validate_cookie_request_origin(request: Request, settings: Settings) -> None:
    """Reject cookie-authenticated state changes originating from untrusted origins."""
    allowed = {
        normalized
        for origin in settings.cors_origins
        if (normalized := _normalize_origin(origin)) is not None
    }

    origin_header = request.headers.get("Origin")
    if origin_header:
        normalized_origin = _normalize_origin(origin_header)
        if normalized_origin is None or normalized_origin not in allowed:
            raise AppError(
                "Request origin is not permitted for cookie-authenticated operations.",
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="csrf_origin_denied",
            )
        return

    referer_header = request.headers.get("Referer")
    if referer_header:
        normalized_referer = _normalize_origin(referer_header)
        if normalized_referer is None or normalized_referer not in allowed:
            raise AppError(
                "Request referer is not permitted for cookie-authenticated operations.",
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="csrf_origin_denied",
            )


def validate_csrf_token(request: Request, settings: Settings) -> None:
    """Enforce double-submit CSRF cookie and X-CSRF-Token header validation."""
    cookie_token = request.cookies.get(settings.auth_csrf_cookie_name)
    header_token = request.headers.get("X-CSRF-Token")
    if (
        not cookie_token
        or not header_token
        or not secrets.compare_digest(cookie_token, header_token)
    ):
        raise AppError(
            "CSRF token verification failed.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="csrf_validation_failed",
        )
