"""Services for TOTP MFA, recovery codes, email verification, and password recovery."""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import status
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.email_delivery import (
    TransactionalEmailMessage,
    UnconfiguredFailClosedEmailProvider,
    get_transactional_email_provider,
)
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.core.security import hash_password, hash_refresh_token, verify_password
from app.core.totp import (
    build_otpauth_uri,
    decrypt_mfa_secret,
    encrypt_mfa_secret,
    generate_recovery_codes,
    generate_totp_secret,
    hash_recovery_code,
    verify_totp_code,
)
from app.models.audit_log import AuditLog
from app.models.security_auth import SecurityTokenPurpose
from app.models.user import User
from app.repositories.auth_session_repository import AuthSessionRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.security_auth_repository import MfaRepository, SecurityTokenRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import (
    AccountSecurityMessageResponse,
    ActiveSessionItemResponse,
    ActiveSessionListResponse,
    MfaEnrollConfirmResponse,
    MfaEnrollStartResponse,
    MfaStatusResponse,
    RevokeSessionsResponse,
    validate_password_complexity,
)
from app.services.auth_service import IssuedSessionResult, _ensure_utc, _issue_session_tokens

logger = get_logger(__name__)


def _require_mfa_encryption_key(settings: Settings) -> tuple[str, str, dict[str, str]]:
    """Enforce dedicated non-placeholder MFA AES-GCM key isolated from JWT secret."""
    key = settings.auth_mfa_encryption_key.strip()
    key_id = settings.auth_mfa_encryption_key_id.strip()
    if settings.environment in ("staging", "production") and (
        len(key) < 32
        or key.startswith("change_me")
        or key == "dev-only-mfa-encryption-key-change-me-32"
    ):
        raise AppError(
            "MFA encryption key is not configured for this environment.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="mfa_encryption_key_unconfigured",
        )
    if len(key) < 16:
        raise AppError(
            "MFA encryption key must be at least 16 characters.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="mfa_encryption_key_unconfigured",
        )
    if key == settings.auth_jwt_secret.strip():
        raise AppError(
            "MFA encryption key must be separate from AUTH_JWT_SECRET.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="mfa_encryption_key_not_isolated",
        )
    return key, key_id, settings.auth_mfa_previous_encryption_keys


def _record_security_audit(
    db: Session,
    *,
    actor_user_id: uuid.UUID | None,
    actor_role: str,
    action: str,
    resource_type: str,
    outcome: str,
    resource_id: str | None = None,
    ip_address_hash: str | None = None,
    metadata_json: dict[str, object] | None = None,
) -> None:
    db.add(
        AuditLog(
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=outcome,
            ip_address_hash=ip_address_hash,
            metadata_json=metadata_json,
        )
    )


def _verify_second_factor_for_user(
    db: Session,
    *,
    user: User,
    code: str,
    settings: Settings,
    allow_recovery: bool,
    now: datetime,
) -> tuple[bool, str]:
    """Verify TOTP (preferred) or optional single-use recovery code without leaking secrets."""
    if not user.mfa_enabled or not user.mfa_secret_encrypted:
        return False, "mfa_not_enabled"

    active_key, active_key_id, prev_keys = _require_mfa_encryption_key(settings)
    try:
        plaintext_secret, used_key_id = decrypt_mfa_secret(
            user.mfa_secret_encrypted,
            master_key=active_key,
            active_key_id=active_key_id,
            previous_keys=prev_keys,
        )
    except ValueError:
        return False, "secret_decryption_failed"

    matched_step = verify_totp_code(
        secret=plaintext_secret,
        code=code,
        now_timestamp=now.timestamp(),
        valid_window=1,
        last_verified_step=user.mfa_last_verified_step,
    )
    if matched_step is not None:
        user.mfa_last_verified_step = matched_step
        if used_key_id != active_key_id:
            user.mfa_secret_encrypted = encrypt_mfa_secret(
                plaintext_secret, master_key=active_key, key_id=active_key_id
            )
            _record_security_audit(
                db,
                actor_user_id=user.id,
                actor_role=user.role.value,
                action="auth.mfa.secret_key_rotated",
                resource_type="user_mfa",
                resource_id=str(user.id),
                outcome="success",
                metadata_json={"from_key_id": used_key_id, "to_key_id": active_key_id},
            )
        return True, "totp"

    if allow_recovery:
        code_hash = hash_recovery_code(user_id=user.id, raw_code=code)
        recovery_row = MfaRepository(db).find_unused_recovery_code(
            user_id=user.id,
            code_hash=code_hash,
            for_update=True,
        )
        if recovery_row is not None:
            recovery_row.used_at = now
            return True, "recovery_code"

    return False, "invalid_code"


def start_mfa_enrollment(
    db: Session,
    *,
    current_user: User,
    settings: Settings,
    current_password: str | None = None,
    ip_address_hash: str | None = None,
) -> MfaEnrollStartResponse:
    """Generate a pending encrypted TOTP seed and provisioning URI (inactive until confirmed)."""
    locked_user = UserRepository(db).get_by_id(current_user.id, for_update=True)
    if locked_user is None or not locked_user.is_active:
        raise AppError(
            "User account is inactive.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="inactive_or_missing_user",
        )
    if locked_user.mfa_enabled:
        raise AppError(
            "Two-factor authentication is already enabled on this account.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="mfa_already_enabled",
        )
    if current_password is not None or settings.effective_mfa_require_password_on_enroll:
        pw_ok = bool(
            current_password
            and locked_user.password_hash
            and verify_password(current_password, locked_user.password_hash)
        )
        if not pw_ok:
            _record_security_audit(
                db,
                actor_user_id=locked_user.id,
                actor_role=locked_user.role.value,
                action="auth.mfa.enroll_denied",
                resource_type="user_mfa",
                resource_id=str(locked_user.id),
                outcome="denied",
                ip_address_hash=ip_address_hash,
                metadata_json={"reason": "reauthentication_failed", "stage": "enroll_start"},
            )
            db.commit()
            raise AppError(
                "Current password confirmation is required to enroll MFA.",
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="reauthentication_failed",
            )

    active_key, active_key_id, _prev_keys = _require_mfa_encryption_key(settings)
    secret = generate_totp_secret()
    now = datetime.now(UTC)
    locked_user.mfa_pending_secret_encrypted = encrypt_mfa_secret(
        secret, master_key=active_key, key_id=active_key_id
    )
    locked_user.mfa_pending_attempts = 0
    locked_user.mfa_pending_expires_at = now + timedelta(
        minutes=settings.auth_mfa_enrollment_ttl_minutes
    )
    MfaRepository(db).invalidate_pending_challenges(user_id=locked_user.id, now=now)
    _record_security_audit(
        db,
        actor_user_id=locked_user.id,
        actor_role=locked_user.role.value,
        action="auth.mfa.enroll_initiated",
        resource_type="user_mfa",
        resource_id=str(locked_user.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
    )
    db.commit()

    return MfaEnrollStartResponse(
        secret=secret,
        otpauth_uri=build_otpauth_uri(
            secret=secret,
            account_email=locked_user.email,
            issuer=settings.auth_mfa_issuer,
        ),
        issuer=settings.auth_mfa_issuer,
        mfa_enabled=False,
    )


def confirm_mfa_enrollment(
    db: Session,
    *,
    current_user: User,
    code: str,
    settings: Settings,
    current_password: str | None = None,
    ip_address_hash: str | None = None,
) -> MfaEnrollConfirmResponse:
    """Confirm pending TOTP enrollment with a live code and issue single-view recovery codes."""
    locked_user = UserRepository(db).get_by_id(current_user.id, for_update=True)
    if locked_user is None or not locked_user.is_active:
        raise AppError(
            "User account is inactive.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="inactive_or_missing_user",
        )
    if locked_user.mfa_enabled:
        raise AppError(
            "Two-factor authentication is already enabled on this account.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="mfa_already_enabled",
        )
    if current_password is not None or settings.effective_mfa_require_password_on_enroll:
        pw_ok = bool(
            current_password
            and locked_user.password_hash
            and verify_password(current_password, locked_user.password_hash)
        )
        if not pw_ok:
            _record_security_audit(
                db,
                actor_user_id=locked_user.id,
                actor_role=locked_user.role.value,
                action="auth.mfa.enroll_denied",
                resource_type="user_mfa",
                resource_id=str(locked_user.id),
                outcome="denied",
                ip_address_hash=ip_address_hash,
                metadata_json={"reason": "reauthentication_failed", "stage": "enroll_confirm"},
            )
            db.commit()
            raise AppError(
                "Current password confirmation is required to complete MFA enrollment.",
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="reauthentication_failed",
            )
    if not locked_user.mfa_pending_secret_encrypted:
        raise AppError(
            "No pending MFA enrollment exists; start enrollment first.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="mfa_enrollment_not_started",
        )

    now = datetime.now(UTC)
    if (
        locked_user.mfa_pending_expires_at is not None
        and _ensure_utc(locked_user.mfa_pending_expires_at) <= now
    ):
        locked_user.mfa_pending_secret_encrypted = None
        locked_user.mfa_pending_attempts = 0
        locked_user.mfa_pending_expires_at = None
        _record_security_audit(
            db,
            actor_user_id=locked_user.id,
            actor_role=locked_user.role.value,
            action="auth.mfa.enroll_expired",
            resource_type="user_mfa",
            resource_id=str(locked_user.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
        )
        db.commit()
        raise AppError(
            "Pending MFA enrollment has expired; start enrollment again.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="mfa_enrollment_expired",
        )

    if locked_user.mfa_pending_attempts >= settings.auth_mfa_enrollment_max_attempts:
        locked_user.mfa_pending_secret_encrypted = None
        locked_user.mfa_pending_attempts = 0
        locked_user.mfa_pending_expires_at = None
        _record_security_audit(
            db,
            actor_user_id=locked_user.id,
            actor_role=locked_user.role.value,
            action="auth.mfa.enroll_locked",
            resource_type="user_mfa",
            resource_id=str(locked_user.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
        )
        db.commit()
        raise AppError(
            "Maximum MFA enrollment verification attempts exceeded; restart enrollment.",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            error_code="mfa_enrollment_attempts_exceeded",
        )

    active_key, active_key_id, prev_keys = _require_mfa_encryption_key(settings)
    try:
        plaintext_secret, _pending_kid = decrypt_mfa_secret(
            locked_user.mfa_pending_secret_encrypted,
            master_key=active_key,
            active_key_id=active_key_id,
            previous_keys=prev_keys,
        )
    except ValueError as exc:
        raise AppError(
            "Pending MFA secret could not be decrypted; restart enrollment.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="mfa_enrollment_corrupted",
        ) from exc
    matched_step = verify_totp_code(
        secret=plaintext_secret,
        code=code,
        now_timestamp=now.timestamp(),
        valid_window=1,
        last_verified_step=locked_user.mfa_last_verified_step,
    )
    if matched_step is None:
        locked_user.mfa_pending_attempts += 1
        recorded_attempts = locked_user.mfa_pending_attempts
        exhausted = recorded_attempts >= settings.auth_mfa_enrollment_max_attempts
        if exhausted:
            locked_user.mfa_pending_secret_encrypted = None
            locked_user.mfa_pending_expires_at = None
            locked_user.mfa_pending_attempts = 0
        _record_security_audit(
            db,
            actor_user_id=locked_user.id,
            actor_role=locked_user.role.value,
            action="auth.mfa.enroll_locked" if exhausted else "auth.mfa.verification_failed",
            resource_type="user_mfa",
            resource_id=str(locked_user.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={
                "stage": "enroll_confirm",
                "attempts": recorded_attempts,
                "pending_cleared": exhausted,
            },
        )
        db.commit()
        if exhausted:
            raise AppError(
                "Maximum MFA enrollment verification attempts exceeded; restart enrollment.",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                error_code="mfa_enrollment_attempts_exceeded",
            )
        raise AppError(
            "Invalid two-factor authentication verification code.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="invalid_mfa_code",
        )

    recovery_codes = generate_recovery_codes(count=10)
    code_hashes = [
        hash_recovery_code(user_id=locked_user.id, raw_code=rc) for rc in recovery_codes
    ]

    locked_user.mfa_secret_encrypted = encrypt_mfa_secret(
        plaintext_secret, master_key=active_key, key_id=active_key_id
    )
    locked_user.mfa_pending_secret_encrypted = None
    locked_user.mfa_pending_attempts = 0
    locked_user.mfa_pending_expires_at = None
    locked_user.mfa_enabled = True
    locked_user.mfa_enrolled_at = now
    locked_user.mfa_last_verified_step = matched_step
    mfa_repo = MfaRepository(db)
    mfa_repo.replace_recovery_codes(user_id=locked_user.id, code_hashes=code_hashes)
    mfa_repo.invalidate_pending_challenges(user_id=locked_user.id, now=now)

    _record_security_audit(
        db,
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        action="auth.mfa.enrolled",
        resource_type="user_mfa",
        resource_id=str(current_user.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"recovery_codes_issued": len(recovery_codes)},
    )
    db.commit()
    return MfaEnrollConfirmResponse(recovery_codes=recovery_codes)


def get_mfa_status(db: Session, *, current_user: User) -> MfaStatusResponse:
    """Return non-secret MFA enrollment state and unused recovery code count."""
    unused = MfaRepository(db).count_unused_recovery_codes(user_id=current_user.id)
    return MfaStatusResponse(
        mfa_enabled=current_user.mfa_enabled,
        mfa_enrolled_at=current_user.mfa_enrolled_at,
        unused_recovery_codes_count=unused,
    )


def verify_mfa_login_challenge(
    db: Session,
    *,
    raw_challenge_token: str,
    code: str,
    settings: Settings,
    ip_address_hash: str | None = None,
) -> IssuedSessionResult:
    """Verify second-factor TOTP or single-use recovery code to complete login cleanly."""
    mfa_repo = MfaRepository(db)
    token_hash = hash_refresh_token(raw_challenge_token)
    challenge = mfa_repo.get_challenge_by_hash(token_hash, for_update=True)
    now = datetime.now(UTC)

    if challenge is None or challenge.consumed_at is not None:
        raise AppError(
            "Invalid or already consumed MFA challenge.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="invalid_mfa_challenge",
        )

    if _ensure_utc(challenge.expires_at) <= now:
        challenge.consumed_at = now
        _record_security_audit(
            db,
            actor_user_id=challenge.user_id,
            actor_role="authenticated",
            action="auth.mfa.verification_failed",
            resource_type="mfa_challenge",
            resource_id=str(challenge.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "expired"},
        )
        db.commit()
        raise AppError(
            "MFA challenge has expired. Please sign in again.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="mfa_challenge_expired",
        )

    if challenge.attempts >= challenge.max_attempts:
        challenge.consumed_at = now
        db.commit()
        raise AppError(
            "Maximum MFA verification attempts exceeded. Please sign in again.",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            error_code="mfa_attempts_exceeded",
        )

    user = UserRepository(db).get_by_id(challenge.user_id, for_update=True)
    if user is None or not user.is_active or not user.mfa_enabled:
        challenge.consumed_at = now
        db.commit()
        raise AppError(
            "Authentication credentials could not be verified.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="invalid_mfa_challenge",
        )
    if settings.auth_require_verified_email and not user.email_verified:
        challenge.consumed_at = now
        db.commit()
        raise AppError(
            "Email address verification is required before signing in.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="email_verification_required",
        )

    verified, method = _verify_second_factor_for_user(
        db,
        user=user,
        code=code,
        settings=settings,
        allow_recovery=True,
        now=now,
    )
    if not verified:
        challenge.attempts += 1
        if challenge.attempts >= challenge.max_attempts:
            challenge.consumed_at = now
        _record_security_audit(
            db,
            actor_user_id=user.id,
            actor_role=user.role.value,
            action="auth.mfa.verification_failed",
            resource_type="mfa_challenge",
            resource_id=str(challenge.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"attempts": challenge.attempts},
        )
        db.commit()
        raise AppError(
            "Invalid two-factor authentication verification code.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="invalid_mfa_code",
        )

    challenge.consumed_at = now
    user.last_login_at = now
    issued, _refresh_id, session_id = _issue_session_tokens(
        user=user,
        session_repo=AuthSessionRepository(db),
        token_repo=RefreshTokenRepository(db),
        settings=settings,
    )
    _record_security_audit(
        db,
        actor_user_id=user.id,
        actor_role=user.role.value,
        action="auth.mfa.recovery_used" if method == "recovery_code" else "auth.mfa.verified",
        resource_type="mfa_challenge",
        resource_id=str(challenge.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"method": method, "session_id": str(session_id)},
    )
    _record_security_audit(
        db,
        actor_user_id=user.id,
        actor_role=user.role.value,
        action="auth.login",
        resource_type="auth_session",
        resource_id=str(session_id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"mfa_method": method},
    )
    db.commit()
    return issued


def disable_mfa(
    db: Session,
    *,
    current_user: User,
    current_password: str,
    code: str,
    settings: Settings,
    ip_address_hash: str | None = None,
) -> MfaStatusResponse:
    """Disable TOTP MFA strictly after verifying password AND live TOTP/recovery code."""
    locked_user = UserRepository(db).get_by_id(current_user.id, for_update=True)
    if locked_user is None or not locked_user.mfa_enabled:
        raise AppError(
            "Two-factor authentication is not currently enabled.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="mfa_not_enabled",
        )

    password_ok = bool(
        locked_user.password_hash
        and verify_password(current_password, locked_user.password_hash)
    )
    now = datetime.now(UTC)
    factor_ok, method = (
        _verify_second_factor_for_user(
            db,
            user=locked_user,
            code=code,
            settings=settings,
            allow_recovery=True,
            now=now,
        )
        if password_ok
        else (False, "invalid_password")
    )
    if not password_ok or not factor_ok:
        _record_security_audit(
            db,
            actor_user_id=locked_user.id,
            actor_role=locked_user.role.value,
            action="auth.mfa.disable_denied",
            resource_type="user_mfa",
            resource_id=str(locked_user.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "reauthentication_failed"},
        )
        db.commit()
        raise AppError(
            "Reauthentication failed; provide current password and valid verification code.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="reauthentication_failed",
        )

    locked_user.mfa_enabled = False
    locked_user.mfa_secret_encrypted = None
    locked_user.mfa_pending_secret_encrypted = None
    locked_user.mfa_pending_attempts = 0
    locked_user.mfa_pending_expires_at = None
    locked_user.mfa_enrolled_at = None
    locked_user.mfa_last_verified_step = None
    mfa_repo = MfaRepository(db)
    mfa_repo.delete_recovery_codes(user_id=locked_user.id)
    mfa_repo.invalidate_pending_challenges(user_id=locked_user.id, now=now)
    _record_security_audit(
        db,
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        action="auth.mfa.disabled",
        resource_type="user_mfa",
        resource_id=str(current_user.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"method": method},
    )
    db.commit()
    return MfaStatusResponse(mfa_enabled=False, mfa_enrolled_at=None, unused_recovery_codes_count=0)


def regenerate_mfa_recovery_codes(
    db: Session,
    *,
    current_user: User,
    current_password: str,
    code: str,
    settings: Settings,
    ip_address_hash: str | None = None,
) -> MfaEnrollConfirmResponse:
    """Replace all MFA backup codes after password + live TOTP verification."""
    locked_user = UserRepository(db).get_by_id(current_user.id, for_update=True)
    if locked_user is None or not locked_user.mfa_enabled:
        raise AppError(
            "Two-factor authentication is not enabled.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="mfa_not_enabled",
        )
    password_ok = bool(
        locked_user.password_hash
        and verify_password(current_password, locked_user.password_hash)
    )
    now = datetime.now(UTC)
    factor_ok, _ = (
        _verify_second_factor_for_user(
            db,
            user=locked_user,
            code=code,
            settings=settings,
            allow_recovery=False,
            now=now,
        )
        if password_ok
        else (False, "invalid_password")
    )
    if not password_ok or not factor_ok:
        _record_security_audit(
            db,
            actor_user_id=locked_user.id,
            actor_role=locked_user.role.value,
            action="auth.mfa.verification_failed",
            resource_type="user_mfa",
            resource_id=str(locked_user.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"stage": "regenerate_recovery_codes"},
        )
        db.commit()
        raise AppError(
            "Reauthentication failed; provide current password and live TOTP code.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="reauthentication_failed",
        )

    recovery_codes = generate_recovery_codes(count=10)
    code_hashes = [
        hash_recovery_code(user_id=locked_user.id, raw_code=rc) for rc in recovery_codes
    ]
    mfa_repo = MfaRepository(db)
    mfa_repo.replace_recovery_codes(user_id=locked_user.id, code_hashes=code_hashes)
    mfa_repo.invalidate_pending_challenges(user_id=locked_user.id, now=now)
    _record_security_audit(
        db,
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        action="auth.mfa.recovery_codes_regenerated",
        resource_type="user_mfa",
        resource_id=str(current_user.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"recovery_codes_issued": len(recovery_codes)},
    )
    db.commit()
    return MfaEnrollConfirmResponse(
        recovery_codes=recovery_codes,
        message="Recovery codes regenerated; previous unused codes are invalid.",
    )


def request_email_verification(
    db: Session,
    *,
    target_email: str,
    settings: Settings,
    ip_address_hash: str | None = None,
) -> AccountSecurityMessageResponse:
    """Issue a single-use email verification token if user exists (fails closed if unconfigured)."""
    provider = get_transactional_email_provider(settings)
    if isinstance(provider, UnconfiguredFailClosedEmailProvider):
        # Fail closed explicitly in staging/prod rather than claiming an email was dispatched.
        provider.send_email(
            TransactionalEmailMessage(
                category="email_verification",
                recipient_email="redacted",
                subject="",
                body_text="",
                action_url="",
                raw_token="",
                expires_at=datetime.now(UTC),
            )
        )

    user = UserRepository(db).get_by_email(target_email)
    if user is not None and user.is_active and not user.email_verified:
        now = datetime.now(UTC)
        expires_at = now + timedelta(hours=settings.email_verification_expire_hours)
        raw_token = secrets.token_urlsafe(32)
        token_repo = SecurityTokenRepository(db)
        token_repo.invalidate_pending_tokens(
            user_id=user.id,
            purpose=SecurityTokenPurpose.EMAIL_VERIFICATION,
            invalidated_at=now,
        )
        token_repo.create_token(
            user_id=user.id,
            purpose=SecurityTokenPurpose.EMAIL_VERIFICATION,
            token_hash=hash_refresh_token(raw_token),
            expires_at=expires_at,
            max_attempts=settings.security_token_max_attempts,
        )
        action_url = f"{settings.frontend_base_url.rstrip('/')}/login?verify_token={raw_token}"
        provider.send_email(
            TransactionalEmailMessage(
                category="email_verification",
                recipient_email=user.email,
                subject="Verify your LabSense account email",
                body_text=(
                    f"Use this single-use verification link before {expires_at.isoformat()} UTC: "
                    f"{action_url}"
                ),
                action_url=action_url,
                raw_token=raw_token,
                expires_at=expires_at,
            )
        )
        _record_security_audit(
            db,
            actor_user_id=user.id,
            actor_role=user.role.value,
            action="auth.email_verification_requested",
            resource_type="user_account",
            resource_id=str(user.id),
            outcome="success",
            ip_address_hash=ip_address_hash,
        )
        db.commit()

    return AccountSecurityMessageResponse(
        message="If an eligible unverified account exists, a verification email has been sent."
    )


def confirm_email_verification(
    db: Session,
    *,
    raw_token: str,
    ip_address_hash: str | None = None,
) -> AccountSecurityMessageResponse:
    """Verify email ownership using a single-use cryptographic token hash."""
    token_repo = SecurityTokenRepository(db)
    record = token_repo.get_by_hash(
        token_hash=hash_refresh_token(raw_token),
        purpose=SecurityTokenPurpose.EMAIL_VERIFICATION,
        for_update=True,
    )
    now = datetime.now(UTC)
    if (
        record is None
        or record.consumed_at is not None
        or record.invalidated_at is not None
        or _ensure_utc(record.expires_at) <= now
    ):
        raise AppError(
            "Invalid or expired email verification token.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_verification_token",
        )

    user = UserRepository(db).get_by_id(record.user_id, for_update=True)
    if user is None or not user.is_active:
        raise AppError(
            "Invalid or expired email verification token.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_verification_token",
        )

    record.consumed_at = now
    if not user.email_verified:
        user.email_verified = True
        user.email_verified_at = now
    _record_security_audit(
        db,
        actor_user_id=user.id,
        actor_role=user.role.value,
        action="auth.email_verified",
        resource_type="user_account",
        resource_id=str(user.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
    )
    db.commit()
    return AccountSecurityMessageResponse(message="Account email verified successfully.")


def request_password_reset(
    db: Session,
    *,
    email: str,
    settings: Settings,
    ip_address_hash: str | None = None,
) -> AccountSecurityMessageResponse:
    """Issue a single-use password reset token with anti-enumeration and fail-closed delivery."""
    provider = get_transactional_email_provider(settings)
    if isinstance(provider, UnconfiguredFailClosedEmailProvider):
        provider.send_email(
            TransactionalEmailMessage(
                category="password_reset",
                recipient_email="redacted",
                subject="",
                body_text="",
                action_url="",
                raw_token="",
                expires_at=datetime.now(UTC),
            )
        )

    user = UserRepository(db).get_by_email(email)
    if user is not None and user.is_active:
        now = datetime.now(UTC)
        expires_at = now + timedelta(minutes=settings.password_reset_expire_minutes)
        raw_token = secrets.token_urlsafe(32)
        token_repo = SecurityTokenRepository(db)
        token_repo.invalidate_pending_tokens(
            user_id=user.id,
            purpose=SecurityTokenPurpose.PASSWORD_RESET,
            invalidated_at=now,
        )
        token_repo.create_token(
            user_id=user.id,
            purpose=SecurityTokenPurpose.PASSWORD_RESET,
            token_hash=hash_refresh_token(raw_token),
            expires_at=expires_at,
            max_attempts=settings.security_token_max_attempts,
        )
        action_url = f"{settings.frontend_base_url.rstrip('/')}/login?reset_token={raw_token}"
        provider.send_email(
            TransactionalEmailMessage(
                category="password_reset",
                recipient_email=user.email,
                subject="LabSense password recovery",
                body_text=(
                    f"Reset your LabSense password before {expires_at.isoformat()} UTC: "
                    f"{action_url}"
                ),
                action_url=action_url,
                raw_token=raw_token,
                expires_at=expires_at,
            )
        )
        _record_security_audit(
            db,
            actor_user_id=user.id,
            actor_role=user.role.value,
            action="auth.password_reset_requested",
            resource_type="user_account",
            resource_id=str(user.id),
            outcome="success",
            ip_address_hash=ip_address_hash,
        )
        db.commit()

    return AccountSecurityMessageResponse(
        message="If an account matches that address, password recovery instructions have been sent."
    )


def confirm_password_reset(
    db: Session,
    *,
    raw_token: str,
    new_password: str,
    ip_address_hash: str | None = None,
) -> AccountSecurityMessageResponse:
    """Validate single-use reset token, update password, and revoke all active sessions/tokens."""
    token_repo = SecurityTokenRepository(db)
    record = token_repo.get_by_hash(
        token_hash=hash_refresh_token(raw_token),
        purpose=SecurityTokenPurpose.PASSWORD_RESET,
        for_update=True,
    )
    now = datetime.now(UTC)
    if (
        record is None
        or record.consumed_at is not None
        or record.invalidated_at is not None
        or _ensure_utc(record.expires_at) <= now
    ):
        raise AppError(
            "Invalid or expired password reset token.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_reset_token",
        )

    user = UserRepository(db).get_by_id(record.user_id, for_update=True)
    if user is None or not user.is_active:
        raise AppError(
            "Invalid or expired password reset token.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_reset_token",
        )

    try:
        validate_password_complexity(new_password, email=user.email)
    except ValueError as exc:
        raise AppError(
            str(exc),
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            error_code="weak_password",
        ) from exc

    user.password_hash = hash_password(new_password)
    user.password_changed_at = now
    record.consumed_at = now

    revoked_sessions = AuthSessionRepository(db).revoke_all_for_user(
        user_id=user.id,
        revoked_at=now,
        reason="password_reset",
    )
    revoked_tokens = RefreshTokenRepository(db).revoke_all_for_user(
        user_id=user.id,
        revoked_at=now,
        reason="password_reset",
    )
    MfaRepository(db).invalidate_pending_challenges(user_id=user.id, now=now)
    _record_security_audit(
        db,
        actor_user_id=user.id,
        actor_role=user.role.value,
        action="auth.password_reset_completed",
        resource_type="user_account",
        resource_id=str(user.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "revoked_sessions": revoked_sessions,
            "revoked_refresh_tokens": revoked_tokens,
        },
    )
    db.commit()
    return AccountSecurityMessageResponse(
        message="Password updated and all active sessions have been revoked."
    )


def list_active_sessions_for_user(
    db: Session,
    *,
    current_user: User,
    current_session_id: uuid.UUID,
) -> ActiveSessionListResponse:
    """List non-revoked, unexpired sessions for the signed-in user."""
    now = datetime.now(UTC)
    rows = AuthSessionRepository(db).list_active_for_user(user_id=current_user.id, now=now)
    items = [
        ActiveSessionItemResponse(
            session_id=row.id,
            created_at=row.created_at,
            expires_at=row.expires_at,
            is_current=row.id == current_session_id,
        )
        for row in rows
    ]
    return ActiveSessionListResponse(items=items, total=len(items))


def revoke_other_sessions_for_user(
    db: Session,
    *,
    current_user: User,
    current_session_id: uuid.UUID,
    ip_address_hash: str | None = None,
) -> RevokeSessionsResponse:
    """Revoke every active session & refresh token family except the caller's current session."""
    now = datetime.now(UTC)
    session_repo = AuthSessionRepository(db)
    other_rows = [
        row
        for row in session_repo.list_active_for_user(user_id=current_user.id, now=now)
        if row.id != current_session_id
    ]
    token_repo = RefreshTokenRepository(db)
    for row in other_rows:
        token_repo.revoke_family(
            token_family_id=row.id,
            revoked_at=now,
            reason="revoke_other_sessions",
        )
    revoked_count = session_repo.revoke_other_for_user(
        user_id=current_user.id,
        keep_session_id=current_session_id,
        revoked_at=now,
        reason="revoke_other_sessions",
    )
    _record_security_audit(
        db,
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        action="auth.sessions.revoked_others",
        resource_type="auth_session",
        resource_id=str(current_session_id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"revoked_count": revoked_count},
    )
    db.commit()
    return RevokeSessionsResponse(
        revoked_count=revoked_count,
        message=f"Revoked {revoked_count} other active session(s).",
    )


def revoke_specific_session_for_user(
    db: Session,
    *,
    current_user: User,
    target_session_id: uuid.UUID,
    ip_address_hash: str | None = None,
) -> RevokeSessionsResponse:
    """Revoke one active session strictly owned by current_user."""
    now = datetime.now(UTC)
    session_repo = AuthSessionRepository(db)
    target = session_repo.get_active_or_any(target_session_id)
    if target is None or target.user_id != current_user.id:
        raise AppError(
            "Authentication session not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="session_not_found",
        )
    RefreshTokenRepository(db).revoke_family(
        token_family_id=target.id,
        revoked_at=now,
        reason="user_session_revoked",
    )
    session_repo.revoke_session(
        session_id=target.id,
        revoked_at=now,
        reason="user_session_revoked",
    )
    _record_security_audit(
        db,
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        action="auth.sessions.revoked",
        resource_type="auth_session",
        resource_id=str(target.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
    )
    db.commit()
    return RevokeSessionsResponse(
        revoked_count=1,
        message="Session revoked successfully.",
    )
