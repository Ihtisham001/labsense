"""Authentication endpoints using HttpOnly refresh cookies, CSRF protection, and JWTs."""

import uuid

from fastapi import APIRouter, Body, Depends, Request, Response, status
from sqlalchemy.orm import Session

from app.api.deps import (
    auth_rate_limit,
    bearer_scheme,
    get_app_settings,
    get_current_session_id,
    get_current_user,
    get_db_session,
    get_request_ip_hash,
    require_csrf_protection,
)
from app.core.config import Settings
from app.core.cookies import clear_auth_cookies, set_auth_cookies, set_csrf_cookie
from app.core.email_delivery import get_local_dev_email_outbox
from app.core.exceptions import AppError
from app.core.rate_limit import enforce_mfa_rate_limit, enforce_recovery_rate_limit
from app.core.security import decode_access_token, generate_csrf_token
from app.models.user import User
from app.schemas.auth import (
    AccountSecurityMessageResponse,
    ActiveSessionListResponse,
    AuthSessionResponse,
    CsrfTokenResponse,
    EmailVerificationConfirmRequest,
    EmailVerificationRequest,
    LoginRequest,
    LogoutResponse,
    MfaChallengeResponse,
    MfaChallengeVerifyRequest,
    MfaEnrollConfirmRequest,
    MfaEnrollConfirmResponse,
    MfaEnrollStartRequest,
    MfaEnrollStartResponse,
    MfaReauthRequest,
    MfaStatusResponse,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    RegisterRequest,
    RevokeSessionsResponse,
    UserResponse,
)
from app.services.auth_service import (
    IssuedSessionResult,
    login_user,
    logout_session,
    refresh_session,
    register_user,
)
from app.services.security_auth_service import (
    confirm_email_verification,
    confirm_mfa_enrollment,
    confirm_password_reset,
    disable_mfa,
    get_mfa_status,
    list_active_sessions_for_user,
    regenerate_mfa_recovery_codes,
    request_email_verification,
    request_password_reset,
    revoke_other_sessions_for_user,
    revoke_specific_session_for_user,
    start_mfa_enrollment,
    verify_mfa_login_challenge,
)

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.get(
    "/csrf",
    response_model=CsrfTokenResponse,
    summary="Issue or read a double-submit CSRF token and refresh-cookie presence flag",
)
def get_csrf_token(
    request: Request,
    response: Response,
    settings: Settings = Depends(get_app_settings),
) -> CsrfTokenResponse:
    """Provide a CSRF token cookie for browser sessions before cookie-authenticated POSTs."""
    csrf_token = request.cookies.get(settings.auth_csrf_cookie_name) or generate_csrf_token()
    set_csrf_cookie(response, csrf_token=csrf_token, settings=settings)
    has_refresh_cookie = bool(request.cookies.get(settings.auth_refresh_cookie_name))
    return CsrfTokenResponse(csrf_token=csrf_token, has_refresh_cookie=has_refresh_cookie)


@router.post(
    "/register",
    response_model=AuthSessionResponse | AccountSecurityMessageResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new LabSense account",
    dependencies=[Depends(auth_rate_limit("register"))],
)
def register(
    payload: RegisterRequest,
    response: Response,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> AuthSessionResponse | AccountSecurityMessageResponse:
    """Create a user, issue session cookies or require email verification when enforced."""
    issued = register_user(db=db, request=payload, settings=settings)
    if not isinstance(issued, IssuedSessionResult):
        clear_auth_cookies(response, settings=settings)
        return issued
    set_auth_cookies(
        response,
        refresh_token=issued.refresh_token,
        csrf_token=issued.csrf_token,
        settings=settings,
    )
    return issued.response


@router.post(
    "/login",
    response_model=AuthSessionResponse | MfaChallengeResponse,
    summary="Authenticate with email and password (or return MFA challenge when enabled)",
    dependencies=[Depends(auth_rate_limit("login"))],
)
def login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> AuthSessionResponse | MfaChallengeResponse:
    """Verify credentials; issue session cookies directly or return an MFA challenge."""
    issued = login_user(
        db=db, request=payload, settings=settings, ip_address_hash=ip_hash
    )
    if not isinstance(issued, IssuedSessionResult):
        # Never leave stale refresh cookies behind when primary auth stops at MFA challenge.
        clear_auth_cookies(response, settings=settings)
        return issued
    set_auth_cookies(
        response,
        refresh_token=issued.refresh_token,
        csrf_token=issued.csrf_token,
        settings=settings,
    )
    return issued.response


@router.post(
    "/refresh",
    response_model=AuthSessionResponse,
    summary="Rotate the HttpOnly refresh cookie and issue a fresh JWT access token",
    dependencies=[Depends(auth_rate_limit("refresh")), Depends(require_csrf_protection)],
)
def refresh(
    request: Request,
    response: Response,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> AuthSessionResponse:
    """Validate and rotate the HttpOnly refresh cookie; revokes family and session on reuse."""
    raw_refresh_token = request.cookies.get(settings.auth_refresh_cookie_name)
    try:
        issued = refresh_session(db=db, raw_refresh_token=raw_refresh_token, settings=settings)
    except AppError as exc:
        raise AppError(
            exc.message,
            status_code=exc.status_code,
            error_code=exc.error_code,
            headers=exc.headers,
            clear_cookies=True,
        ) from exc

    set_auth_cookies(
        response,
        refresh_token=issued.refresh_token,
        csrf_token=issued.csrf_token,
        settings=settings,
    )
    return issued.response


@router.post(
    "/logout",
    response_model=LogoutResponse,
    summary="Revoke the active session and refresh-token family",
    dependencies=[Depends(require_csrf_protection)],
)
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    credentials=Depends(bearer_scheme),
) -> LogoutResponse:
    """Revoke the refresh-token family and active session, and clear auth cookies."""
    raw_refresh_token = request.cookies.get(settings.auth_refresh_cookie_name)
    bearer_session_id: uuid.UUID | None = None
    if credentials is not None and credentials.scheme.lower() == "bearer":
        try:
            payload = decode_access_token(credentials.credentials, settings)
            bearer_session_id = uuid.UUID(str(payload["sid"]))
        except (AppError, ValueError, KeyError):
            bearer_session_id = None

    result = logout_session(
        db=db,
        raw_refresh_token=raw_refresh_token,
        bearer_session_id=bearer_session_id,
    )
    clear_auth_cookies(response, settings=settings)
    return result


@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get the currently authenticated user",
)
def read_current_user(current_user: User = Depends(get_current_user)) -> UserResponse:
    """Return profile metadata for the Bearer JWT's active, non-revoked session."""
    return UserResponse.model_validate(current_user)


@router.get(
    "/sessions",
    response_model=ActiveSessionListResponse,
    summary="List active sessions for the authenticated user",
)
def read_active_sessions(
    current_user: User = Depends(get_current_user),
    current_session_id: uuid.UUID = Depends(get_current_session_id),
    db: Session = Depends(get_db_session),
) -> ActiveSessionListResponse:
    return list_active_sessions_for_user(
        db, current_user=current_user, current_session_id=current_session_id
    )


@router.post(
    "/sessions/revoke-others",
    response_model=RevokeSessionsResponse,
    summary="Revoke all active sessions except the current session",
)
def revoke_other_sessions_endpoint(
    current_user: User = Depends(get_current_user),
    current_session_id: uuid.UUID = Depends(get_current_session_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> RevokeSessionsResponse:
    return revoke_other_sessions_for_user(
        db,
        current_user=current_user,
        current_session_id=current_session_id,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/sessions/{session_id}/revoke",
    response_model=RevokeSessionsResponse,
    summary="Revoke a specific active session owned by the user",
)
def revoke_specific_session_endpoint(
    session_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> RevokeSessionsResponse:
    return revoke_specific_session_for_user(
        db,
        current_user=current_user,
        target_session_id=session_id,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/mfa/status",
    response_model=MfaStatusResponse,
    summary="Inspect TOTP MFA status and remaining unused recovery codes",
)
def read_mfa_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
) -> MfaStatusResponse:
    return get_mfa_status(db, current_user=current_user)


@router.post(
    "/mfa/enroll",
    response_model=MfaEnrollStartResponse,
    summary="Begin TOTP MFA enrollment and generate a secret provisioning URI",
)
def mfa_enroll_start(
    request: Request,
    payload: MfaEnrollStartRequest | None = Body(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> MfaEnrollStartResponse:
    enforce_mfa_rate_limit(
        request=request,
        settings=settings,
        subject_identifier=str(current_user.id),
        scope="mfa_enroll",
    )
    return start_mfa_enrollment(
        db,
        current_user=current_user,
        settings=settings,
        current_password=payload.current_password if payload else None,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/mfa/enroll/confirm",
    response_model=MfaEnrollConfirmResponse,
    summary="Confirm TOTP enrollment and issue one-time recovery codes",
)
def mfa_enroll_confirm(
    payload: MfaEnrollConfirmRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> MfaEnrollConfirmResponse:
    enforce_mfa_rate_limit(
        request=request,
        settings=settings,
        subject_identifier=str(current_user.id),
    )
    return confirm_mfa_enrollment(
        db,
        current_user=current_user,
        code=payload.code,
        settings=settings,
        current_password=payload.current_password,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/mfa/challenge",
    response_model=AuthSessionResponse,
    summary="Complete MFA login challenge using TOTP or single-use recovery code",
)
def mfa_verify_challenge(
    payload: MfaChallengeVerifyRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> AuthSessionResponse:
    enforce_mfa_rate_limit(
        request=request,
        settings=settings,
        subject_identifier=payload.mfa_challenge_token,
    )
    issued = verify_mfa_login_challenge(
        db,
        raw_challenge_token=payload.mfa_challenge_token,
        code=payload.code,
        settings=settings,
        ip_address_hash=ip_hash,
    )
    set_auth_cookies(
        response,
        refresh_token=issued.refresh_token,
        csrf_token=issued.csrf_token,
        settings=settings,
    )
    return issued.response


@router.post(
    "/mfa/disable",
    response_model=MfaStatusResponse,
    summary="Disable TOTP MFA after password and second-factor reauthentication",
)
def mfa_disable(
    payload: MfaReauthRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> MfaStatusResponse:
    enforce_mfa_rate_limit(
        request=request,
        settings=settings,
        subject_identifier=str(current_user.id),
    )
    return disable_mfa(
        db,
        current_user=current_user,
        current_password=payload.current_password,
        code=payload.code,
        settings=settings,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/mfa/recovery-codes/regenerate",
    response_model=MfaEnrollConfirmResponse,
    summary="Regenerate MFA recovery codes after password and live TOTP reauthentication",
)
def mfa_regenerate_recovery_codes(
    payload: MfaReauthRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> MfaEnrollConfirmResponse:
    enforce_mfa_rate_limit(
        request=request,
        settings=settings,
        subject_identifier=str(current_user.id),
    )
    return regenerate_mfa_recovery_codes(
        db,
        current_user=current_user,
        current_password=payload.current_password,
        code=payload.code,
        settings=settings,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/email-verification/request",
    response_model=AccountSecurityMessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request a single-use email verification link",
)
def request_email_verification_endpoint(
    request: Request,
    payload: EmailVerificationRequest | None = None,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
    credentials=Depends(bearer_scheme),
) -> AccountSecurityMessageResponse:
    target_email = payload.email if payload else None
    if target_email is None and credentials is not None and credentials.scheme.lower() == "bearer":
        user = get_current_user(credentials=credentials, db=db, settings=settings)
        target_email = user.email
    if not target_email:
        raise AppError(
            "An email address is required to request verification.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="email_required",
        )
    enforce_recovery_rate_limit(
        request=request,
        settings=settings,
        scope="email_verification_request",
        target_identifier=target_email,
    )
    return request_email_verification(
        db,
        target_email=target_email,
        settings=settings,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/email-verification/confirm",
    response_model=AccountSecurityMessageResponse,
    summary="Confirm account email address via single-use cryptographic token",
)
def confirm_email_verification_endpoint(
    payload: EmailVerificationConfirmRequest,
    request: Request,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> AccountSecurityMessageResponse:
    enforce_recovery_rate_limit(
        request=request,
        settings=settings,
        scope="email_verification_confirm",
    )
    return confirm_email_verification(
        db,
        raw_token=payload.token,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/password-reset/request",
    response_model=AccountSecurityMessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request a single-use password reset token (anti-enumeration)",
)
def request_password_reset_endpoint(
    payload: PasswordResetRequest,
    request: Request,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> AccountSecurityMessageResponse:
    enforce_recovery_rate_limit(
        request=request,
        settings=settings,
        scope="password_reset_request",
        target_identifier=str(payload.email),
    )
    return request_password_reset(
        db,
        email=str(payload.email),
        settings=settings,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/password-reset/confirm",
    response_model=AccountSecurityMessageResponse,
    summary="Confirm password recovery token, rotate password, and revoke active sessions",
)
def confirm_password_reset_endpoint(
    payload: PasswordResetConfirmRequest,
    request: Request,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> AccountSecurityMessageResponse:
    enforce_recovery_rate_limit(
        request=request,
        settings=settings,
        scope="password_reset_confirm",
    )
    return confirm_password_reset(
        db,
        raw_token=payload.token,
        new_password=payload.new_password,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/dev/email-outbox",
    summary="Development-only outbox inspection for verification and password reset emails",
)
def list_dev_email_outbox(
    settings: Settings = Depends(get_app_settings),
) -> list[dict[str, str]]:
    if (
        settings.environment != "development"
        or settings.effective_email_provider != "local_dev_mailbox"
    ):
        raise AppError(
            "Development email outbox is disabled outside development.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="not_found",
        )
    return [
        {
            "category": msg.category,
            "recipient_email": msg.recipient_email,
            "subject": msg.subject,
            "action_url": msg.action_url,
            "token": msg.raw_token,
            "expires_at": msg.expires_at.isoformat(),
        }
        for msg in get_local_dev_email_outbox().list_messages()
    ]
