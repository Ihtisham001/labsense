"""Tests for HttpOnly cookie auth, CSRF, immediate session revocation, rate limits, and RBAC."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import Depends, status
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_app_settings, require_roles
from app.core.config import Settings, get_settings
from app.core.security import create_access_token
from app.models import AuthSession, RefreshToken, User, UserRole

SYNTHETIC_EMAIL = "synth.patient@example.org"
SYNTHETIC_PASSWORD = "SynthPassword123!"


def _register_synthetic_user(
    auth_client: TestClient,
    email: str = SYNTHETIC_EMAIL,
    full_name: str = "Synthetic Patient User",
    password: str = SYNTHETIC_PASSWORD,
) -> tuple[dict, str]:
    response = auth_client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": full_name, "password": password},
    )
    assert response.status_code == status.HTTP_201_CREATED
    csrf_token = response.cookies.get("labsense_csrf_token") or response.json()["csrf_token"]
    return response.json(), csrf_token


def test_register_sets_httponly_refresh_cookie_and_hashes_credentials(
    auth_client: TestClient, db_session: Session
) -> None:
    resp = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "  Synth.Patient@Example.Org ",
            "full_name": "Synthetic Patient User",
            "password": SYNTHETIC_PASSWORD,
        },
    )
    assert resp.status_code == status.HTTP_201_CREATED
    data = resp.json()

    assert data["token_type"] == "bearer"
    assert "refresh_token" not in data
    assert data["user"]["email"] == "synth.patient@example.org"
    assert data["user"]["role"] == UserRole.PATIENT.value
    assert "password_hash" not in data["user"]

    raw_set_cookies = resp.headers.get_list("set-cookie")
    refresh_headers = [h for h in raw_set_cookies if h.startswith("labsense_refresh_token=")]
    assert len(refresh_headers) == 1
    refresh_header = refresh_headers[0]
    assert "HttpOnly" in refresh_header
    assert "SameSite=lax" in refresh_header.lower().replace("samesite=lax", "SameSite=lax")
    assert "Path=/api/v1/auth" in refresh_header
    assert "Max-Age=604800" in refresh_header
    assert "expires=" in refresh_header.lower()

    stored_user = db_session.scalar(
        select(User).where(User.email == "synth.patient@example.org")
    )
    assert stored_user is not None
    assert stored_user.password_hash is not None
    assert stored_user.password_hash.startswith("$argon2id$")
    assert stored_user.password_hash != SYNTHETIC_PASSWORD

    stored_session = db_session.scalar(
        select(AuthSession).where(AuthSession.user_id == stored_user.id)
    )
    assert stored_session is not None
    assert stored_session.revoked_at is None

    stored_token = db_session.scalar(
        select(RefreshToken).where(RefreshToken.user_id == stored_user.id)
    )
    assert stored_token is not None
    assert stored_token.token_family_id == stored_session.id
    assert len(stored_token.token_hash) == 64


def test_production_cookie_uses_secure_attribute() -> None:
    prod_settings = Settings(
        ENVIRONMENT="production",
        AUTH_JWT_SECRET="prod-secret-key-with-at-least-32-characters-01",
    )
    assert prod_settings.cookie_secure_effective is True

    from fastapi import Response

    from app.core.cookies import set_auth_cookies

    response = Response()
    set_auth_cookies(
        response,
        refresh_token="opaque-token-value",
        csrf_token="csrf-token-value",
        settings=prod_settings,
    )
    cookie_headers = [v for k, v in response.headers.items() if k.lower() == "set-cookie"]
    joined = "\n".join(cookie_headers)
    assert "Secure" in joined
    assert "HttpOnly" in joined
    assert "Max-Age=604800" in joined


def test_duplicate_email_registration_rejected(auth_client: TestClient) -> None:
    _register_synthetic_user(auth_client)
    duplicate = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "SYNTH.PATIENT@example.org",
            "full_name": "Duplicate User",
            "password": SYNTHETIC_PASSWORD,
        },
    )

    assert duplicate.status_code == status.HTTP_409_CONFLICT
    assert duplicate.json()["error"]["code"] == "email_already_registered"


def test_register_rejects_role_injection_and_weak_password(auth_client: TestClient) -> None:
    role_injection = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "attacker@example.org",
            "full_name": "Role Injection Attempt",
            "password": SYNTHETIC_PASSWORD,
            "role": "admin",
        },
    )
    assert role_injection.status_code == 422

    weak_pw = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "weak@example.org",
            "full_name": "Weak Password",
            "password": "short",
        },
    )
    assert weak_pw.status_code == 422


def test_login_success_and_generic_invalid_credentials(auth_client: TestClient) -> None:
    _register_synthetic_user(auth_client)

    ok_resp = auth_client.post(
        "/api/v1/auth/login",
        json={"email": SYNTHETIC_EMAIL, "password": SYNTHETIC_PASSWORD},
    )
    assert ok_resp.status_code == status.HTTP_200_OK
    ok_data = ok_resp.json()
    assert ok_data["access_token"]
    assert "refresh_token" not in ok_data
    assert ok_resp.cookies.get("labsense_refresh_token")
    assert ok_resp.cookies.get("labsense_csrf_token")
    assert ok_data["user"]["last_login_at"] is not None

    wrong_pw = auth_client.post(
        "/api/v1/auth/login",
        json={"email": SYNTHETIC_EMAIL, "password": "WrongPassword999"},
    )
    unknown_email = auth_client.post(
        "/api/v1/auth/login",
        json={"email": "missing.user@example.org", "password": "WrongPassword999"},
    )

    assert wrong_pw.status_code == status.HTTP_401_UNAUTHORIZED
    assert unknown_email.status_code == status.HTTP_401_UNAUTHORIZED
    assert wrong_pw.json()["error"]["message"] == unknown_email.json()["error"]["message"]


def test_auth_me_with_valid_missing_expired_and_tampered_token(
    auth_client: TestClient, db_session: Session
) -> None:
    data, _csrf = _register_synthetic_user(auth_client)

    me_ok = auth_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {data['access_token']}"},
    )
    assert me_ok.status_code == status.HTTP_200_OK
    assert me_ok.json()["email"] == SYNTHETIC_EMAIL

    me_missing = auth_client.get("/api/v1/auth/me")
    assert me_missing.status_code == status.HTTP_401_UNAUTHORIZED

    stored_user = db_session.scalar(select(User).where(User.email == SYNTHETIC_EMAIL))
    stored_session = db_session.scalar(
        select(AuthSession).where(AuthSession.user_id == stored_user.id)  # type: ignore[union-attr]
    )
    assert stored_user is not None
    assert stored_session is not None
    expired_token, _ = create_access_token(
        user_id=stored_user.id,
        session_id=stored_session.id,
        role=stored_user.role,
        settings=get_settings(),
        expires_delta=timedelta(seconds=-10),
    )
    me_expired = auth_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert me_expired.status_code == status.HTTP_401_UNAUTHORIZED
    assert me_expired.json()["error"]["code"] == "token_expired"

    header, payload, signature = data["access_token"].split(".")
    tampered_sig = ("A" if signature[0] != "A" else "B") + signature[1:]
    me_tampered = auth_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {header}.{payload}.{tampered_sig}"},
    )
    assert me_tampered.status_code == status.HTTP_401_UNAUTHORIZED
    assert me_tampered.json()["error"]["code"] == "invalid_token"


def test_csrf_and_origin_protection_enforced_on_cookie_endpoints(auth_client: TestClient) -> None:
    _data, csrf = _register_synthetic_user(auth_client)

    missing_csrf = auth_client.post("/api/v1/auth/refresh")
    assert missing_csrf.status_code == status.HTTP_403_FORBIDDEN
    assert missing_csrf.json()["error"]["code"] == "csrf_validation_failed"

    wrong_csrf = auth_client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": "invalid-csrf-token"},
    )
    assert wrong_csrf.status_code == status.HTTP_403_FORBIDDEN
    assert wrong_csrf.json()["error"]["code"] == "csrf_validation_failed"

    bad_origin = auth_client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": csrf, "Origin": "https://evil.example.net"},
    )
    assert bad_origin.status_code == status.HTTP_403_FORBIDDEN
    assert bad_origin.json()["error"]["code"] == "csrf_origin_denied"

    logout_missing_csrf = auth_client.post("/api/v1/auth/logout")
    assert logout_missing_csrf.status_code == status.HTTP_403_FORBIDDEN

    allowed_refresh = auth_client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": csrf, "Origin": "http://localhost:3000"},
    )
    assert allowed_refresh.status_code == status.HTTP_200_OK


def test_refresh_token_rotation_and_replay_revokes_family_and_active_session(
    auth_client: TestClient, db_session: Session
) -> None:
    initial, csrf = _register_synthetic_user(auth_client)
    first_refresh_cookie = auth_client.cookies.get("labsense_refresh_token")
    assert first_refresh_cookie is not None

    rotated_resp = auth_client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": csrf},
    )
    assert rotated_resp.status_code == status.HTTP_200_OK
    rotated_data = rotated_resp.json()
    second_refresh_cookie = auth_client.cookies.get("labsense_refresh_token")
    second_csrf = rotated_data["csrf_token"]
    assert second_refresh_cookie is not None
    assert second_refresh_cookie != first_refresh_cookie

    # Replay the already-rotated first refresh cookie -> must revoke family + session.
    auth_client.cookies.set("labsense_refresh_token", first_refresh_cookie, path="/api/v1/auth")
    reuse_resp = auth_client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": second_csrf},
    )
    assert reuse_resp.status_code == status.HTTP_401_UNAUTHORIZED
    assert reuse_resp.json()["error"]["code"] == "refresh_token_revoked"

    # Attempting to use the newer second refresh cookie must now also fail.
    auth_client.cookies.set("labsense_refresh_token", second_refresh_cookie, path="/api/v1/auth")
    auth_client.cookies.set("labsense_csrf_token", second_csrf, path="/")
    compromised_follow_up = auth_client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": second_csrf},
    )
    assert compromised_follow_up.status_code == status.HTTP_401_UNAUTHORIZED

    # Previously minted access token must be immediately rejected because session is revoked.
    me_after_replay = auth_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {rotated_data['access_token']}"},
    )
    assert me_after_replay.status_code == status.HTTP_401_UNAUTHORIZED
    assert me_after_replay.json()["error"]["code"] == "session_revoked"

    db_session.expire_all()
    tokens = db_session.scalars(select(RefreshToken)).all()
    assert len(tokens) == 2
    assert all(tok.revoked_at is not None for tok in tokens)
    session_row = db_session.scalar(select(AuthSession))
    assert session_row is not None
    assert session_row.revoked_at is not None
    assert session_row.revocation_reason == "reuse_detected"


def test_logout_immediately_revokes_active_session_and_refresh_family(
    auth_client: TestClient, db_session: Session
) -> None:
    initial, csrf = _register_synthetic_user(auth_client)
    access_token = initial["access_token"]
    saved_refresh = auth_client.cookies.get("labsense_refresh_token")
    assert saved_refresh is not None

    logout_resp = auth_client.post(
        "/api/v1/auth/logout",
        headers={"X-CSRF-Token": csrf},
    )
    assert logout_resp.status_code == status.HTTP_200_OK

    # Active JWT access token is immediately rejected after logout.
    me_after_logout = auth_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert me_after_logout.status_code == status.HTTP_401_UNAUTHORIZED
    assert me_after_logout.json()["error"]["code"] == "session_revoked"

    # Replaying the old refresh cookie after logout is rejected.
    auth_client.cookies.set("labsense_refresh_token", saved_refresh, path="/api/v1/auth")
    auth_client.cookies.set("labsense_csrf_token", csrf, path="/")
    refresh_after_logout = auth_client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": csrf},
    )
    assert refresh_after_logout.status_code == status.HTTP_401_UNAUTHORIZED

    db_session.expire_all()
    session_row = db_session.scalar(select(AuthSession))
    assert session_row is not None
    assert session_row.revoked_at is not None
    assert session_row.revocation_reason == "logout"


def test_rate_limit_enforced_on_register_login_and_refresh(auth_client: TestClient) -> None:
    app = auth_client.app  # type: ignore[attr-defined]
    tight_settings = Settings(
        ENVIRONMENT="test",
        RATE_LIMIT_ENABLED=True,
        AUTH_RATE_LIMIT_REGISTER_MAX=2,
        AUTH_RATE_LIMIT_REGISTER_WINDOW_SECONDS=60,
        AUTH_RATE_LIMIT_LOGIN_MAX=2,
        AUTH_RATE_LIMIT_LOGIN_WINDOW_SECONDS=60,
        AUTH_RATE_LIMIT_REFRESH_MAX=2,
        AUTH_RATE_LIMIT_REFRESH_WINDOW_SECONDS=60,
    )
    app.dependency_overrides[get_app_settings] = lambda: tight_settings

    # Register limit (2 allowed, 3rd -> 429)
    for idx in range(2):
        r = auth_client.post(
            "/api/v1/auth/register",
            json={
                "email": f"ratelimit.{idx}@example.org",
                "full_name": "Rate Limit User",
                "password": SYNTHETIC_PASSWORD,
            },
        )
        assert r.status_code == status.HTTP_201_CREATED
    r_reg_limited = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "ratelimit.blocked@example.org",
            "full_name": "Rate Limit User",
            "password": SYNTHETIC_PASSWORD,
        },
    )
    assert r_reg_limited.status_code == status.HTTP_429_TOO_MANY_REQUESTS
    assert r_reg_limited.json()["error"]["code"] == "rate_limit_exceeded"
    assert "Retry-After" in r_reg_limited.headers

    # Login limit (2 allowed, 3rd -> 429)
    csrf = ""
    for _ in range(2):
        r_login = auth_client.post(
            "/api/v1/auth/login",
            json={"email": "ratelimit.0@example.org", "password": SYNTHETIC_PASSWORD},
        )
        assert r_login.status_code == status.HTTP_200_OK
        csrf = r_login.json()["csrf_token"]
    r_login_limited = auth_client.post(
        "/api/v1/auth/login",
        json={"email": "ratelimit.0@example.org", "password": SYNTHETIC_PASSWORD},
    )
    assert r_login_limited.status_code == status.HTTP_429_TOO_MANY_REQUESTS

    # Refresh limit (2 allowed, 3rd -> 429)
    for _ in range(2):
        r_ref = auth_client.post(
            "/api/v1/auth/refresh",
            headers={"X-CSRF-Token": csrf},
        )
        assert r_ref.status_code == status.HTTP_200_OK
        csrf = r_ref.json()["csrf_token"]
    r_ref_limited = auth_client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": csrf},
    )
    assert r_ref_limited.status_code == status.HTTP_429_TOO_MANY_REQUESTS


def test_expired_refresh_token_rejected(auth_client: TestClient, db_session: Session) -> None:
    _initial, csrf = _register_synthetic_user(auth_client)
    stored_token = db_session.scalar(select(RefreshToken))
    assert stored_token is not None
    stored_token.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.commit()

    resp = auth_client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code == status.HTTP_401_UNAUTHORIZED
    assert resp.json()["error"]["code"] == "invalid_refresh_token"


def test_inactive_user_blocked_from_login_refresh_and_me(
    auth_client: TestClient, db_session: Session
) -> None:
    initial, csrf = _register_synthetic_user(auth_client)
    stored_user = db_session.scalar(select(User).where(User.email == SYNTHETIC_EMAIL))
    assert stored_user is not None
    stored_user.is_active = False
    db_session.commit()

    me_resp = auth_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {initial['access_token']}"},
    )
    assert me_resp.status_code == status.HTTP_401_UNAUTHORIZED

    login_resp = auth_client.post(
        "/api/v1/auth/login",
        json={"email": SYNTHETIC_EMAIL, "password": SYNTHETIC_PASSWORD},
    )
    assert login_resp.status_code == status.HTTP_401_UNAUTHORIZED
    assert login_resp.json()["error"]["code"] == "invalid_credentials"

    refresh_resp = auth_client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": csrf},
    )
    assert refresh_resp.status_code == status.HTTP_401_UNAUTHORIZED


def test_require_roles_guard_enforces_rbac(
    auth_client: TestClient, db_session: Session
) -> None:
    app = auth_client.app  # type: ignore[attr-defined]

    @app.get("/api/v1/_test/lab-only")
    def _lab_only_route(
        user: User = Depends(require_roles(UserRole.ADMIN, UserRole.LABORATORY_STAFF)),
    ) -> dict[str, str]:
        return {"role": user.role.value}

    patient_tokens, _csrf = _register_synthetic_user(auth_client)
    denied = auth_client.get(
        "/api/v1/_test/lab-only",
        headers={"Authorization": f"Bearer {patient_tokens['access_token']}"},
    )
    assert denied.status_code == status.HTTP_403_FORBIDDEN

    stored_user = db_session.scalar(select(User).where(User.email == SYNTHETIC_EMAIL))
    assert stored_user is not None
    stored_user.role = UserRole.LABORATORY_STAFF
    db_session.commit()

    staff_login = auth_client.post(
        "/api/v1/auth/login",
        json={"email": SYNTHETIC_EMAIL, "password": SYNTHETIC_PASSWORD},
    ).json()
    allowed = auth_client.get(
        "/api/v1/_test/lab-only",
        headers={"Authorization": f"Bearer {staff_login['access_token']}"},
    )
    assert allowed.status_code == status.HTTP_200_OK
    assert allowed.json() == {"role": UserRole.LABORATORY_STAFF.value}


def test_user_roles_enum_contains_expected_four_roles() -> None:
    assert {role.value for role in UserRole} == {
        "admin",
        "laboratory_staff",
        "doctor",
        "patient",
    }


def test_production_rejects_placeholder_jwt_secret_and_wildcard_cors() -> None:
    with pytest.raises(ValueError, match="AUTH_JWT_SECRET"):
        Settings(
            ENVIRONMENT="production",
            AUTH_JWT_SECRET="change_me_generate_at_least_32_char_secret",
        )

    with pytest.raises(ValueError, match="CORS"):
        Settings(
            ENVIRONMENT="production",
            AUTH_JWT_SECRET="prod-secret-key-with-at-least-32-characters-01",
            CORS_ORIGINS="*",
        )


def test_csrf_endpoint_reports_cookie_presence(auth_client: TestClient) -> None:
    before = auth_client.get("/api/v1/auth/csrf")
    assert before.status_code == status.HTTP_200_OK
    assert before.json()["has_refresh_cookie"] is False
    assert before.json()["csrf_token"]

    _register_synthetic_user(auth_client)
    after = auth_client.get("/api/v1/auth/csrf")
    assert after.status_code == status.HTTP_200_OK
    assert after.json()["has_refresh_cookie"] is True
    assert uuid.UUID  # keep import clean
