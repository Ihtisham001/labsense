"""Authentication endpoints using HttpOnly refresh cookies, CSRF protection, and JWTs."""

import uuid

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from app.api.deps import (
    auth_rate_limit,
    bearer_scheme,
    get_app_settings,
    get_current_user,
    get_db_session,
    require_csrf_protection,
)
from app.core.config import Settings
from app.core.cookies import clear_auth_cookies, set_auth_cookies, set_csrf_cookie
from app.core.exceptions import AppError
from app.core.security import decode_access_token, generate_csrf_token
from app.models.user import User
from app.schemas.auth import (
    AuthSessionResponse,
    CsrfTokenResponse,
    LoginRequest,
    LogoutResponse,
    RegisterRequest,
    UserResponse,
)
from app.services.auth_service import (
    login_user,
    logout_session,
    refresh_session,
    register_user,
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
    response_model=AuthSessionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new LabSense account",
    dependencies=[Depends(auth_rate_limit("register"))],
)
def register(
    payload: RegisterRequest,
    response: Response,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> AuthSessionResponse:
    """Create a user, issue an access token in JSON, and store the refresh token in a cookie."""
    issued = register_user(db=db, request=payload, settings=settings)
    set_auth_cookies(
        response,
        refresh_token=issued.refresh_token,
        csrf_token=issued.csrf_token,
        settings=settings,
    )
    return issued.response


@router.post(
    "/login",
    response_model=AuthSessionResponse,
    summary="Authenticate with email and password",
    dependencies=[Depends(auth_rate_limit("login"))],
)
def login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> AuthSessionResponse:
    """Verify credentials, return a session-bound JWT, and set HttpOnly refresh cookie."""
    issued = login_user(db=db, request=payload, settings=settings)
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
