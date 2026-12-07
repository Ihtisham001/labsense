"""HTTP cookie helpers for refresh-token and CSRF double-submit cookies."""

from datetime import UTC, datetime, timedelta

from fastapi import Response

from app.core.config import Settings


def set_auth_cookies(
    response: Response,
    *,
    refresh_token: str,
    csrf_token: str,
    settings: Settings,
) -> None:
    """Set HttpOnly refresh-token cookie and readable double-submit CSRF cookie."""
    max_age_seconds = settings.auth_refresh_token_expire_days * 86400
    expires_at = datetime.now(UTC) + timedelta(seconds=max_age_seconds)

    response.set_cookie(
        key=settings.auth_refresh_cookie_name,
        value=refresh_token,
        max_age=max_age_seconds,
        expires=expires_at,
        path=settings.auth_refresh_cookie_path,
        domain=settings.auth_cookie_domain,
        secure=settings.cookie_secure_effective,
        httponly=True,
        samesite=settings.auth_cookie_samesite,
    )
    set_csrf_cookie(response, csrf_token=csrf_token, settings=settings)


def set_csrf_cookie(
    response: Response,
    *,
    csrf_token: str,
    settings: Settings,
) -> None:
    """Set the double-submit CSRF token cookie (non-HttpOnly for SPA header attachment)."""
    max_age_seconds = settings.auth_refresh_token_expire_days * 86400
    expires_at = datetime.now(UTC) + timedelta(seconds=max_age_seconds)

    response.set_cookie(
        key=settings.auth_csrf_cookie_name,
        value=csrf_token,
        max_age=max_age_seconds,
        expires=expires_at,
        path="/",
        domain=settings.auth_cookie_domain,
        secure=settings.cookie_secure_effective,
        httponly=False,
        samesite=settings.auth_cookie_samesite,
    )


def clear_auth_cookies(response: Response, *, settings: Settings) -> None:
    """Expire both the HttpOnly refresh cookie and the CSRF cookie."""
    response.delete_cookie(
        key=settings.auth_refresh_cookie_name,
        path=settings.auth_refresh_cookie_path,
        domain=settings.auth_cookie_domain,
        secure=settings.cookie_secure_effective,
        httponly=True,
        samesite=settings.auth_cookie_samesite,
    )
    response.delete_cookie(
        key=settings.auth_csrf_cookie_name,
        path="/",
        domain=settings.auth_cookie_domain,
        secure=settings.cookie_secure_effective,
        httponly=False,
        samesite=settings.auth_cookie_samesite,
    )
