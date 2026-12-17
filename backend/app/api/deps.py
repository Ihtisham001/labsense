"""FastAPI dependency providers for settings, DB sessions, auth, CSRF, rate limits, and RBAC."""

import uuid
from collections.abc import Callable, Generator
from datetime import UTC, datetime, timedelta

from fastapi import Depends, Header, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.exceptions import AppError
from app.core.rate_limit import enforce_auth_rate_limit, get_client_key_hash
from app.core.security import (
    decode_access_token,
    validate_cookie_request_origin,
    validate_csrf_token,
)
from app.models.organization import OrganizationRole
from app.models.user import User, UserRole
from app.repositories.auth_session_repository import AuthSessionRepository
from app.repositories.user_repository import UserRepository
from app.services.authorization_service import OrganizationContext, verify_organization_access

bearer_scheme = HTTPBearer(auto_error=False)


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def get_app_settings() -> Settings:
    """Provide application settings."""
    return get_settings()


def get_db_session() -> Generator[Session, None, None]:
    """Provide request-scoped SQLAlchemy session."""
    yield from get_db()


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> User:
    """Authenticate Bearer JWT, verify active persistent session, and resolve active User."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AppError(
            "Authentication credentials were not provided.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="missing_credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    payload = decode_access_token(credentials.credentials, settings)
    user_id = uuid.UUID(str(payload["sub"]))
    session_id = uuid.UUID(str(payload["sid"]))

    auth_session = AuthSessionRepository(db).get_active_or_any(session_id)
    now = datetime.now(UTC)
    if (
        auth_session is None
        or auth_session.user_id != user_id
        or auth_session.revoked_at is not None
        or _ensure_utc(auth_session.expires_at) <= now
        or (
            _ensure_utc(auth_session.created_at)
            + timedelta(days=settings.auth_session_absolute_max_days)
        )
        <= now
    ):
        raise AppError(
            "Authentication session has been revoked or expired.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="session_revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = UserRepository(db).get_by_id(user_id)
    if user is None or not user.is_active:
        raise AppError(
            "Invalid or inactive user account.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="inactive_or_missing_user",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if settings.auth_require_verified_email and not user.email_verified:
        raise AppError(
            "Email address verification is required.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="email_verification_required",
        )
    return user


def get_optional_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> User | None:
    """Return authenticated user if Bearer header exists, else None (for HMAC webhooks)."""
    if credentials is None:
        return None
    return get_current_user(credentials=credentials, db=db, settings=settings)


def get_current_session_id(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    settings: Settings = Depends(get_app_settings),
) -> uuid.UUID:
    """Extract verified active session ID (`sid`) from the Bearer access token."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AppError(
            "Authentication credentials were not provided.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="missing_credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
    payload = decode_access_token(credentials.credentials, settings)
    return uuid.UUID(str(payload["sid"]))


def require_roles(*allowed_roles: UserRole) -> Callable[[User], User]:
    """Build an RBAC dependency enforcing role membership.

    Note: Role membership alone never grants access to patient records; subsequent
    milestones will combine RBAC with explicit patient consent checks.
    """

    def _role_guard(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in allowed_roles:
            raise AppError(
                "You do not have permission to perform this action.",
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="insufficient_role",
            )
        return current_user

    return _role_guard


def require_csrf_protection(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> None:
    """Enforce origin validation and double-submit CSRF token on cookie-authenticated calls."""
    validate_cookie_request_origin(request, settings)
    validate_csrf_token(request, settings)


def auth_rate_limit(scope: str) -> Callable[[Request, Settings], None]:
    """Build a configurable rate-limiting dependency for authentication endpoints."""

    def _check_limit(
        request: Request,
        settings: Settings = Depends(get_app_settings),
    ) -> None:
        if scope == "register":
            max_requests = settings.auth_rate_limit_register_max
            window_seconds = settings.auth_rate_limit_register_window_seconds
        elif scope == "login":
            max_requests = settings.auth_rate_limit_login_max
            window_seconds = settings.auth_rate_limit_login_window_seconds
        elif scope == "refresh":
            max_requests = settings.auth_rate_limit_refresh_max
            window_seconds = settings.auth_rate_limit_refresh_window_seconds
        else:
            raise ValueError(f"Unknown auth rate-limit scope: {scope}")

        enforce_auth_rate_limit(
            request=request,
            settings=settings,
            scope=scope,
            max_requests=max_requests,
            window_seconds=window_seconds,
        )

    return _check_limit


def get_request_ip_hash(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> str:
    """Provide a truncated SHA-256 hash of the client IP for non-PII audit logs."""
    return get_client_key_hash(request, settings)


def get_optional_organization_id(
    x_organization_id: str | None = Header(default=None, alias="X-Organization-ID"),
) -> uuid.UUID | None:
    """Parse optional X-Organization-ID header and fail closed on malformed UUIDs."""
    if x_organization_id is None or not x_organization_id.strip():
        return None
    try:
        return uuid.UUID(x_organization_id.strip())
    except ValueError as exc:
        raise AppError(
            "Invalid X-Organization-ID header format.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_organization_id",
        ) from exc


def require_organization_context(
    *allowed_org_roles: OrganizationRole,
) -> Callable[..., OrganizationContext]:
    """Build a reusable tenant dependency validating org membership and org-level role."""

    def _org_guard(
        organization_id: uuid.UUID,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db_session),
        ip_hash: str = Depends(get_request_ip_hash),
    ) -> OrganizationContext:
        return verify_organization_access(
            db,
            current_user=current_user,
            organization_id=organization_id,
            allowed_org_roles=set(allowed_org_roles) if allowed_org_roles else None,
            ip_address_hash=ip_hash,
        )

    return _org_guard
