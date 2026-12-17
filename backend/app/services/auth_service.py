"""Authentication service encapsulating registration, login, rotation, and revocation."""

import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.core.rate_limit import enforce_login_account_rate_limit
from app.core.security import (
    create_access_token,
    generate_csrf_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_dummy_password,
    verify_password,
)
from app.models.audit_log import AuditLog
from app.models.user import User, UserRole
from app.repositories.auth_session_repository import AuthSessionRepository
from app.repositories.patient_repository import PatientRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.security_auth_repository import MfaRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import (
    AccountSecurityMessageResponse,
    AuthSessionResponse,
    LoginRequest,
    LogoutResponse,
    MfaChallengeResponse,
    RegisterRequest,
    UserResponse,
)

logger = get_logger(__name__)


@dataclass(frozen=True)
class IssuedSessionResult:
    """Service output pairing public response data with cookie-only refresh credentials."""

    response: AuthSessionResponse
    refresh_token: str
    csrf_token: str


def _ensure_utc(dt: datetime) -> datetime:
    """Normalize SQLite naive datetimes to UTC for consistent expiration checks."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _record_auth_audit(
    db: Session,
    *,
    actor_user_id: uuid.UUID | None,
    actor_role: str,
    action: str,
    outcome: str,
    resource_id: str | None = None,
) -> None:
    """Append a non-PII authentication audit entry."""
    db.add(
        AuditLog(
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action=action,
            resource_type="auth_session",
            resource_id=resource_id,
            outcome=outcome,
        )
    )


def _issue_session_tokens(
    *,
    user: User,
    session_repo: AuthSessionRepository,
    token_repo: RefreshTokenRepository,
    settings: Settings,
    existing_session_id: uuid.UUID | None = None,
) -> tuple[IssuedSessionResult, uuid.UUID, uuid.UUID]:
    """Mint a session-bound JWT access token, CSRF token, and hashed opaque refresh token."""
    now = datetime.now(UTC)
    session_id = existing_session_id or uuid.uuid4()
    raw_refresh = generate_refresh_token()
    csrf_token = generate_csrf_token()
    sliding_expires = now + timedelta(days=settings.auth_refresh_token_expire_days)
    max_session_span = timedelta(days=settings.auth_session_absolute_max_days)

    if existing_session_id is None:
        effective_expires = min(sliding_expires, now + max_session_span)
        session_repo.create_session(
            session_id=session_id,
            user_id=user.id,
            expires_at=effective_expires,
        )
    else:
        auth_session = session_repo.get_active_or_any(session_id)
        if auth_session is not None:
            absolute_cap = _ensure_utc(auth_session.created_at) + max_session_span
            effective_expires = min(sliding_expires, absolute_cap)
            auth_session.expires_at = effective_expires
        else:
            effective_expires = min(sliding_expires, now + max_session_span)

    refresh_record = token_repo.create_token(
        user_id=user.id,
        token_hash=hash_refresh_token(raw_refresh),
        token_family_id=session_id,
        expires_at=effective_expires,
    )
    access_token, expires_in = create_access_token(
        user_id=user.id,
        session_id=session_id,
        role=user.role,
        settings=settings,
    )

    payload = AuthSessionResponse(
        access_token=access_token,
        expires_in=expires_in,
        csrf_token=csrf_token,
        user=UserResponse.model_validate(user),
    )
    result = IssuedSessionResult(
        response=payload,
        refresh_token=raw_refresh,
        csrf_token=csrf_token,
    )
    return result, refresh_record.id, session_id


def register_user(
    db: Session,
    request: RegisterRequest,
    settings: Settings,
) -> IssuedSessionResult | AccountSecurityMessageResponse:
    """Register a new user with least-privilege PATIENT role.

    When AUTH_REQUIRE_VERIFIED_EMAIL is enabled, no session or refresh cookie is issued
    until the verification token sent to the email address is confirmed.
    """
    user_repo = UserRepository(db)
    session_repo = AuthSessionRepository(db)
    token_repo = RefreshTokenRepository(db)

    if user_repo.get_by_email(request.email) is not None:
        raise AppError(
            "An account with this email address already exists.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="email_already_registered",
        )

    if settings.auth_require_verified_email:
        from app.core.email_delivery import (
            UnconfiguredFailClosedEmailProvider,
            get_transactional_email_provider,
        )

        provider = get_transactional_email_provider(settings)
        if isinstance(provider, UnconfiguredFailClosedEmailProvider):
            raise AppError(
                "Transactional email delivery provider is not configured.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_code="email_provider_not_configured",
            )

    user = user_repo.create_user(
        email=request.email,
        full_name=request.full_name,
        password_hash=hash_password(request.password),
        role=UserRole.PATIENT,
    )
    if not settings.auth_require_verified_email:
        user.last_login_at = datetime.now(UTC)

    patient = PatientRepository(db).create_for_user(
        user_id=user.id,
        full_name=user.full_name,
        email=user.email,
        phone_number=request.phone_number,
        is_synthetic=True,
    )

    db.add(
        AuditLog(
            actor_user_id=user.id,
            actor_role=user.role.value,
            action="patient.profile_created",
            resource_type="patient",
            resource_id=str(patient.id),
            outcome="success",
        )
    )

    if settings.auth_require_verified_email:
        _record_auth_audit(
            db,
            actor_user_id=user.id,
            actor_role=user.role.value,
            action="auth.register_pending_verification",
            outcome="success",
            resource_id=str(user.id),
        )
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise AppError(
                "An account with this email address already exists.",
                status_code=status.HTTP_409_CONFLICT,
                error_code="email_already_registered",
            ) from exc
        from app.services.security_auth_service import request_email_verification

        return request_email_verification(
            db,
            target_email=user.email,
            settings=settings,
        )

    issued, _token_id, session_id = _issue_session_tokens(
        user=user,
        session_repo=session_repo,
        token_repo=token_repo,
        settings=settings,
    )
    _record_auth_audit(
        db,
        actor_user_id=user.id,
        actor_role=user.role.value,
        action="auth.register",
        outcome="success",
        resource_id=str(session_id),
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "An account with this email address already exists.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="email_already_registered",
        ) from exc
    db.refresh(user)
    logger.info(
        "Registered user account",
        extra={
            "extra_data": {
                "user_id": str(user.id),
                "session_id": str(session_id),
                "role": user.role.value,
            }
        },
    )
    return issued


def login_user(
    db: Session,
    request: LoginRequest,
    settings: Settings,
    *,
    ip_address_hash: str | None = None,
) -> IssuedSessionResult | MfaChallengeResponse:
    """Authenticate credentials and enforce TOTP MFA challenge before issuing session."""
    enforce_login_account_rate_limit(
        normalized_email=str(request.email),
        settings=settings,
    )
    user_repo = UserRepository(db)
    session_repo = AuthSessionRepository(db)
    token_repo = RefreshTokenRepository(db)

    user = user_repo.get_by_email(request.email)
    if user is None or user.password_hash is None:
        verify_dummy_password(request.password)
        _record_auth_audit(
            db,
            actor_user_id=None,
            actor_role="anonymous",
            action="auth.login",
            outcome="denied",
        )
        db.commit()
        raise AppError(
            "Invalid email or password.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="invalid_credentials",
        )

    if not verify_password(request.password, user.password_hash) or not user.is_active:
        _record_auth_audit(
            db,
            actor_user_id=user.id,
            actor_role=user.role.value,
            action="auth.login",
            outcome="denied",
        )
        db.commit()
        raise AppError(
            "Invalid email or password.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="invalid_credentials",
        )

    if settings.auth_require_verified_email and not user.email_verified:
        _record_auth_audit(
            db,
            actor_user_id=user.id,
            actor_role=user.role.value,
            action="auth.login.unverified_email_denied",
            outcome="denied",
        )
        db.commit()
        raise AppError(
            "Email address verification is required before signing in.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="email_verification_required",
        )

    if user.mfa_enabled:
        now = datetime.now(UTC)
        raw_challenge = secrets.token_urlsafe(32)
        ttl_seconds = settings.auth_mfa_challenge_expire_seconds
        challenge = MfaRepository(db).create_challenge(
            user_id=user.id,
            token_hash=hash_refresh_token(raw_challenge),
            expires_at=now + timedelta(seconds=ttl_seconds),
            max_attempts=settings.auth_mfa_challenge_max_attempts,
            ip_address_hash=ip_address_hash,
        )
        _record_auth_audit(
            db,
            actor_user_id=user.id,
            actor_role=user.role.value,
            action="auth.mfa.challenge_issued",
            outcome="success",
            resource_id=str(challenge.id),
        )
        db.commit()
        return MfaChallengeResponse(
            mfa_required=True,
            mfa_challenge_token=raw_challenge,
            expires_in=ttl_seconds,
        )

    user.last_login_at = datetime.now(UTC)
    issued, _token_id, session_id = _issue_session_tokens(
        user=user,
        session_repo=session_repo,
        token_repo=token_repo,
        settings=settings,
    )
    _record_auth_audit(
        db,
        actor_user_id=user.id,
        actor_role=user.role.value,
        action="auth.login",
        outcome="success",
        resource_id=str(session_id),
    )
    db.commit()
    logger.info(
        "Authenticated user session",
        extra={
            "extra_data": {
                "user_id": str(user.id),
                "session_id": str(session_id),
                "role": user.role.value,
            }
        },
    )
    return issued


def refresh_session(
    db: Session,
    raw_refresh_token: str | None,
    settings: Settings,
) -> IssuedSessionResult:
    """Rotate a cookie refresh token; revoke token family and auth session on reuse."""
    if not raw_refresh_token:
        raise AppError(
            "Refresh cookie is missing.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="missing_refresh_token",
        )

    user_repo = UserRepository(db)
    session_repo = AuthSessionRepository(db)
    token_repo = RefreshTokenRepository(db)
    now = datetime.now(UTC)

    existing = token_repo.get_by_token_hash(
        hash_refresh_token(raw_refresh_token), for_update=True
    )
    if existing is None:
        raise AppError(
            "Invalid or expired refresh token.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="invalid_refresh_token",
        )

    auth_session = session_repo.get_active_or_any(existing.token_family_id)

    if existing.revoked_at is not None:
        token_repo.revoke_family(
            token_family_id=existing.token_family_id,
            revoked_at=now,
            reason="reuse_detected",
        )
        session_repo.revoke_session(
            session_id=existing.token_family_id,
            revoked_at=now,
            reason="reuse_detected",
        )
        token_owner = user_repo.get_by_id(existing.user_id)
        _record_auth_audit(
            db,
            actor_user_id=existing.user_id,
            actor_role=token_owner.role.value if token_owner else "unknown",
            action="auth.refresh.reuse_detected",
            outcome="denied",
            resource_id=str(existing.token_family_id),
        )
        db.commit()
        logger.warning(
            "Refresh token reuse detected; revoked token family and session",
            extra={"extra_data": {"token_family_id": str(existing.token_family_id)}},
        )
        raise AppError(
            "Refresh token has been revoked.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="refresh_token_revoked",
        )

    if auth_session is None or auth_session.revoked_at is not None:
        token_repo.revoke_family(
            token_family_id=existing.token_family_id,
            revoked_at=now,
            reason="session_revoked",
        )
        db.commit()
        raise AppError(
            "Authentication session has been revoked.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="session_revoked",
        )

    absolute_cap = _ensure_utc(auth_session.created_at) + timedelta(
        days=settings.auth_session_absolute_max_days
    )
    if now >= absolute_cap:
        existing.revoked_at = now
        existing.revocation_reason = "absolute_lifetime_exceeded"
        token_repo.revoke_family(
            token_family_id=existing.token_family_id,
            revoked_at=now,
            reason="absolute_lifetime_exceeded",
        )
        session_repo.revoke_session(
            session_id=existing.token_family_id,
            revoked_at=now,
            reason="absolute_lifetime_exceeded",
        )
        _record_auth_audit(
            db,
            actor_user_id=existing.user_id,
            actor_role="unknown",
            action="auth.refresh.absolute_expired",
            outcome="denied",
            resource_id=str(existing.token_family_id),
        )
        db.commit()
        raise AppError(
            "Session reached its maximum allowed lifetime; please sign in again.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="session_lifetime_exceeded",
        )

    if _ensure_utc(existing.expires_at) <= now or _ensure_utc(auth_session.expires_at) <= now:
        existing.revoked_at = now
        existing.revocation_reason = "expired"
        session_repo.revoke_session(
            session_id=existing.token_family_id,
            revoked_at=now,
            reason="expired",
        )
        _record_auth_audit(
            db,
            actor_user_id=existing.user_id,
            actor_role="unknown",
            action="auth.refresh.expired",
            outcome="denied",
            resource_id=str(existing.token_family_id),
        )
        db.commit()
        raise AppError(
            "Invalid or expired refresh token.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="invalid_refresh_token",
        )

    user = user_repo.get_by_id(existing.user_id)
    if user is None or not user.is_active:
        token_repo.revoke_family(
            token_family_id=existing.token_family_id,
            revoked_at=now,
            reason="user_inactive",
        )
        session_repo.revoke_session(
            session_id=existing.token_family_id,
            revoked_at=now,
            reason="user_inactive",
        )
        db.commit()
        raise AppError(
            "Invalid or expired refresh token.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="invalid_refresh_token",
        )

    if settings.auth_require_verified_email and not user.email_verified:
        raise AppError(
            "Email address verification is required.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="email_verification_required",
        )

    issued, new_token_id, session_id = _issue_session_tokens(
        user=user,
        session_repo=session_repo,
        token_repo=token_repo,
        settings=settings,
        existing_session_id=existing.token_family_id,
    )
    existing.revoked_at = now
    existing.revocation_reason = "rotated"
    existing.replaced_by_token_id = new_token_id

    _record_auth_audit(
        db,
        actor_user_id=user.id,
        actor_role=user.role.value,
        action="auth.refresh.rotated",
        outcome="success",
        resource_id=str(session_id),
    )
    db.commit()
    return issued


def logout_session(
    db: Session,
    raw_refresh_token: str | None,
    *,
    bearer_session_id: uuid.UUID | None = None,
) -> LogoutResponse:
    """Revoke the entire refresh-token family and persistent auth session on logout."""
    session_repo = AuthSessionRepository(db)
    token_repo = RefreshTokenRepository(db)
    now = datetime.now(UTC)

    target_family_id: uuid.UUID | None = None
    actor_user_id: uuid.UUID | None = None

    if raw_refresh_token:
        existing = token_repo.get_by_token_hash(
            hash_refresh_token(raw_refresh_token), for_update=True
        )
        if existing is not None:
            target_family_id = existing.token_family_id
            actor_user_id = existing.user_id

    if target_family_id is None and bearer_session_id is not None:
        auth_session = session_repo.get_active_or_any(bearer_session_id)
        if auth_session is not None:
            target_family_id = auth_session.id
            actor_user_id = auth_session.user_id

    if target_family_id is not None:
        token_repo.revoke_family(
            token_family_id=target_family_id,
            revoked_at=now,
            reason="logout",
        )
        session_repo.revoke_session(
            session_id=target_family_id,
            revoked_at=now,
            reason="logout",
        )
        token_owner = UserRepository(db).get_by_id(actor_user_id) if actor_user_id else None
        _record_auth_audit(
            db,
            actor_user_id=actor_user_id,
            actor_role=token_owner.role.value if token_owner else "authenticated",
            action="auth.logout",
            outcome="success",
            resource_id=str(target_family_id),
        )
        db.commit()

    return LogoutResponse()
