"""Milestone 06A.2 security validation, crypto, concurrency, and workflow hardening tests."""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.email_delivery import get_local_dev_email_outbox
from app.core.exceptions import AppError
from app.core.malware_scan import ClamAVStreamScanner
from app.core.security import hash_password
from app.core.storage import S3CompatibleStorage
from app.core.totp import (
    compute_totp_code,
    decrypt_mfa_secret,
    encrypt_mfa_secret,
    generate_recovery_codes,
    hash_recovery_code,
    rotate_mfa_secret_ciphertext,
)
from app.models import (
    SecurityTokenPurpose,
    User,
    UserRole,
)
from app.repositories.security_auth_repository import MfaRepository, SecurityTokenRepository
from app.services.retention_service import run_scheduled_retention_cleanup
from app.services.security_auth_service import (
    confirm_email_verification,
    confirm_password_reset,
    verify_mfa_login_challenge,
)
from tests.test_ocr_postgres_integration import pg_env  # noqa: F401


def test_aes_gcm_mfa_crypto_tampering_wrong_key_malformed_and_rotation() -> None:
    key_k1 = "primary-mfa-aes-gcm-secret-key-k1-32chars"
    key_k2 = "rotated-mfa-aes-gcm-secret-key-k2-32chars"
    secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"

    ct_a = encrypt_mfa_secret(secret, master_key=key_k1, key_id="k1")
    ct_b = encrypt_mfa_secret(secret, master_key=key_k1, key_id="k1")
    assert ct_a.startswith("v2:k1:")
    assert ct_a != ct_b  # Unique random 96-bit GCM nonce per encryption

    decrypted, used_kid = decrypt_mfa_secret(ct_a, master_key=key_k1, active_key_id="k1")
    assert decrypted == secret
    assert used_kid == "k1"

    # Tampered ciphertext, wrong key, malformed envelopes, and custom v1 format fail strictly
    parts = ct_a.split(":")
    tamper_char = "B" if parts[3][0] == "A" else "A"
    tampered_ct = f"{parts[0]}:{parts[1]}:{parts[2]}:{tamper_char}{parts[3][1:]}"
    for bad_blob in (
        tampered_ct,
        f"{parts[0]}:k2:{parts[2]}:{parts[3]}",  # AAD / key ID mismatch
        f"{parts[0]}:{parts[1]}:AAAA:{parts[3]}",  # Invalid nonce length
        "v1:fake:cipher:mac",
        "not-even-valid",
        "",
    ):
        with pytest.raises(ValueError):
            decrypt_mfa_secret(
                bad_blob,
                master_key=key_k1,
                active_key_id="k1",
                previous_keys={"k2": key_k2},
            )

    with pytest.raises(ValueError, match="authentication check"):
        decrypt_mfa_secret(
            ct_a,
            master_key="wrong-key-of-sufficient-length-32ch",
            active_key_id="k1",
        )

    # Key rotation: decrypts k1 via previous_keys and re-encrypts cleanly under k2
    rotated = rotate_mfa_secret_ciphertext(
        ct_a,
        new_master_key=key_k2,
        new_key_id="k2",
        previous_keys={"k1": key_k1},
    )
    assert rotated.startswith("v2:k2:")
    rot_pt, rot_kid = decrypt_mfa_secret(rotated, master_key=key_k2, active_key_id="k2")
    assert rot_pt == secret
    assert rot_kid == "k2"


def test_mfa_key_separation_and_opportunistic_rotation_on_login(
    auth_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Reject MFA encryption key reusing AUTH_JWT_SECRET
    shared_secret = "shared-secret-that-violates-key-isolation-32"
    monkeypatch.setenv("AUTH_JWT_SECRET", shared_secret)
    monkeypatch.setenv("AUTH_MFA_ENCRYPTION_KEY", shared_secret)
    get_settings.cache_clear()

    reg = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "isolation.check@example.org",
            "full_name": "Key Isolation User",
            "password": "StrongTestPass!123",
        },
    )
    assert reg.status_code == status.HTTP_201_CREATED
    tok = reg.json()["access_token"]
    bad_enroll = auth_client.post(
        "/api/v1/auth/mfa/enroll",
        headers={"Authorization": f"Bearer {tok}"},
    )
    assert bad_enroll.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert bad_enroll.json()["error"]["code"] == "mfa_encryption_key_not_isolated"

    # Now enroll under k1, rotate config to k2 (keeping k1 in previous_keys), verify auto-rotation
    k1_secret = "old-mfa-aes-key-k1-must-be-32-chars"
    k2_secret = "new-mfa-aes-key-k2-must-be-32-chars"
    monkeypatch.setenv("AUTH_JWT_SECRET", "separate-jwt-signing-secret-32-chars")
    monkeypatch.setenv("AUTH_MFA_ENCRYPTION_KEY_ID", "k1")
    monkeypatch.setenv("AUTH_MFA_ENCRYPTION_KEY", k1_secret)
    get_settings.cache_clear()

    # Re-authenticate cleanly after changing AUTH_JWT_SECRET
    tok = auth_client.post(
        "/api/v1/auth/login",
        json={"email": "isolation.check@example.org", "password": "StrongTestPass!123"},
    ).json()["access_token"]
    start = auth_client.post("/api/v1/auth/mfa/enroll", headers={"Authorization": f"Bearer {tok}"})
    assert start.status_code == status.HTTP_200_OK
    totp_secret = start.json()["secret"]
    step = int(time.time() // 30)
    conf = auth_client.post(
        "/api/v1/auth/mfa/enroll/confirm",
        headers={"Authorization": f"Bearer {tok}"},
        json={"code": compute_totp_code(totp_secret, counter=step)},
    )
    assert conf.status_code == status.HTTP_200_OK
    db_user = db_session.query(User).filter(User.email == "isolation.check@example.org").one()
    assert db_user.mfa_secret_encrypted is not None
    assert db_user.mfa_secret_encrypted.startswith("v2:k1:")

    # Rotate environment to k2 with k1 in previous keys
    monkeypatch.setenv("AUTH_MFA_ENCRYPTION_KEY_ID", "k2")
    monkeypatch.setenv("AUTH_MFA_ENCRYPTION_KEY", k2_secret)
    monkeypatch.setenv("AUTH_MFA_PREVIOUS_ENCRYPTION_KEYS", f"k1={k1_secret}")
    get_settings.cache_clear()

    login_ch = auth_client.post(
        "/api/v1/auth/login",
        json={"email": "isolation.check@example.org", "password": "StrongTestPass!123"},
    ).json()
    ok = auth_client.post(
        "/api/v1/auth/mfa/challenge",
        json={
            "mfa_challenge_token": login_ch["mfa_challenge_token"],
            "code": compute_totp_code(totp_secret, counter=step + 1),
        },
    )
    assert ok.status_code == status.HTTP_200_OK
    db_session.refresh(db_user)
    assert db_user.mfa_secret_encrypted is not None
    assert db_user.mfa_secret_encrypted.startswith("v2:k2:")


def test_email_verification_enforcement_across_register_login_refresh_and_bearer(
    auth_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AUTH_REQUIRE_VERIFIED_EMAIL", "true")
    get_settings.cache_clear()

    email = "enforced.verify@example.org"
    pw = "StrongTestPass!123"

    # Registration MUST NOT mint access token or refresh cookie when verification is enforced
    reg = auth_client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": "Enforced Verify", "password": pw},
    )
    assert reg.status_code == status.HTTP_201_CREATED
    assert "access_token" not in reg.json()
    assert "labsense_refresh_token" not in auth_client.cookies

    # Login blocked until verified
    blocked_login = auth_client.post("/api/v1/auth/login", json={"email": email, "password": pw})
    assert blocked_login.status_code == status.HTTP_403_FORBIDDEN
    assert blocked_login.json()["error"]["code"] == "email_verification_required"

    # Confirm via dispatched token
    token = get_local_dev_email_outbox().list_messages()[0].raw_token
    conf = auth_client.post("/api/v1/auth/email-verification/confirm", json={"token": token})
    assert conf.status_code == status.HTTP_200_OK

    # Login now succeeds cleanly
    ok_login = auth_client.post("/api/v1/auth/login", json={"email": email, "password": pw})
    assert ok_login.status_code == status.HTTP_200_OK
    access_tok = ok_login.json()["access_token"]
    assert auth_client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {access_tok}"}
    ).status_code == status.HTTP_200_OK


def test_mfa_bypass_recovery_regeneration_and_session_management(
    auth_client: TestClient, db_session: Session
) -> None:
    email = "session.mgmt@example.org"
    pw = "StrongTestPass!123"
    r1 = auth_client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": "Session Mgmt", "password": pw},
    ).json()
    tok1 = r1["access_token"]
    h1 = {"Authorization": f"Bearer {tok1}"}

    # Pending MFA enrollment does NOT trigger login MFA bypass or allow incomplete confirmation
    start = auth_client.post("/api/v1/auth/mfa/enroll", headers=h1).json()
    secret = start["secret"]
    login_unconfirmed = auth_client.post(
        "/api/v1/auth/login", json={"email": email, "password": pw}
    )
    assert "access_token" in login_unconfirmed.json()

    # Complete enrollment
    step = int(time.time() // 30)
    conf = auth_client.post(
        "/api/v1/auth/mfa/enroll/confirm",
        headers=h1,
        json={"code": compute_totp_code(secret, counter=step)},
    ).json()
    old_codes = conf["recovery_codes"]

    # Regenerate recovery codes invalidates all previous recovery codes
    regen = auth_client.post(
        "/api/v1/auth/mfa/recovery-codes/regenerate",
        headers=h1,
        json={
            "current_password": pw,
            "code": compute_totp_code(secret, counter=step + 1),
        },
    )
    assert regen.status_code == status.HTTP_200_OK
    new_codes = regen.json()["recovery_codes"]
    assert set(old_codes).isdisjoint(set(new_codes))

    # Create a second session via MFA login and verify old recovery code fails
    ch_resp = auth_client.post("/api/v1/auth/login", json={"email": email, "password": pw}).json()
    old_rc_try = auth_client.post(
        "/api/v1/auth/mfa/challenge",
        json={"mfa_challenge_token": ch_resp["mfa_challenge_token"], "code": old_codes[0]},
    )
    assert old_rc_try.status_code == status.HTTP_401_UNAUTHORIZED

    # Password reset while MFA challenge is pending must invalidate the pending challenge too!
    auth_client.post("/api/v1/auth/password-reset/request", json={"email": email})
    rst_tok = get_local_dev_email_outbox().list_messages()[0].raw_token
    auth_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": rst_tok, "new_password": "UpdatedPassword!987"},
    )
    post_reset_ch = auth_client.post(
        "/api/v1/auth/mfa/challenge",
        json={"mfa_challenge_token": ch_resp["mfa_challenge_token"], "code": new_codes[0]},
    )
    assert post_reset_ch.status_code == status.HTTP_401_UNAUTHORIZED

    # Sign in twice with updated password + MFA, then test /auth/sessions listing and revocations
    ch_a = auth_client.post(
        "/api/v1/auth/login", json={"email": email, "password": "UpdatedPassword!987"}
    ).json()
    s_a = auth_client.post(
        "/api/v1/auth/mfa/challenge",
        json={"mfa_challenge_token": ch_a["mfa_challenge_token"], "code": new_codes[0]},
    ).json()
    ch_b = auth_client.post(
        "/api/v1/auth/login", json={"email": email, "password": "UpdatedPassword!987"}
    ).json()
    s_b = auth_client.post(
        "/api/v1/auth/mfa/challenge",
        json={"mfa_challenge_token": ch_b["mfa_challenge_token"], "code": new_codes[1]},
    ).json()

    sessions_resp = auth_client.get(
        "/api/v1/auth/sessions",
        headers={"Authorization": f"Bearer {s_b['access_token']}"},
    )
    assert sessions_resp.status_code == status.HTTP_200_OK
    assert sessions_resp.json()["total"] == 2
    assert sum(1 for item in sessions_resp.json()["items"] if item["is_current"]) == 1

    # Revoke other sessions kills s_a immediately while keeping s_b active
    rev_others = auth_client.post(
        "/api/v1/auth/sessions/revoke-others",
        headers={"Authorization": f"Bearer {s_b['access_token']}"},
    )
    assert rev_others.status_code == status.HTTP_200_OK
    assert rev_others.json()["revoked_count"] == 1
    assert (
        auth_client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {s_a['access_token']}"}
        ).status_code
        == status.HTTP_401_UNAUTHORIZED
    )
    assert (
        auth_client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {s_b['access_token']}"}
        ).status_code
        == status.HTTP_200_OK
    )


def test_concurrent_totp_recovery_and_token_consumption_on_postgres(pg_env: dict) -> None:  # noqa: F811
    """Validate PostgreSQL row locks serialize concurrent TOTP/recovery/token replays cleanly."""
    engine = pg_env["engine"]
    SessionFactory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    settings = Settings(environment="test")

    user_id = uuid.uuid4()
    totp_secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
    recovery_codes = generate_recovery_codes(count=2)
    step = int(time.time() // 30)
    totp_code = compute_totp_code(totp_secret, counter=step)

    ch1_raw = secrets.token_urlsafe(32)
    ch2_raw = secrets.token_urlsafe(32)
    ch3_raw = secrets.token_urlsafe(32)
    ch4_raw = secrets.token_urlsafe(32)
    email_tok_raw = secrets.token_urlsafe(32)
    reset_tok_raw = secrets.token_urlsafe(32)

    with SessionFactory() as db:
        user = User(
            id=user_id,
            email=f"conc.{uuid.uuid4().hex[:6]}@example.org",
            full_name="Concurrent User",
            role=UserRole.PATIENT,
            password_hash=hash_password("StrongTestPass!123"),
            is_active=True,
            mfa_enabled=True,
            mfa_secret_encrypted=encrypt_mfa_secret(
                totp_secret,
                master_key=settings.auth_mfa_encryption_key,
                key_id=settings.auth_mfa_encryption_key_id,
            ),
        )
        db.add(user)
        db.flush()
        mfa_repo = MfaRepository(db)
        mfa_repo.replace_recovery_codes(
            user_id=user_id,
            code_hashes=[hash_recovery_code(user_id=user_id, raw_code=rc) for rc in recovery_codes],
        )
        exp = datetime.now(UTC) + timedelta(minutes=10)
        for raw in (ch1_raw, ch2_raw, ch3_raw, ch4_raw):
            mfa_repo.create_challenge(
                user_id=user_id,
                token_hash=hashlib.sha256(raw.encode()).hexdigest(),
                expires_at=exp,
                max_attempts=5,
            )
        sec_repo = SecurityTokenRepository(db)
        sec_repo.create_token(
            user_id=user_id,
            purpose=SecurityTokenPurpose.EMAIL_VERIFICATION,
            token_hash=hashlib.sha256(email_tok_raw.encode()).hexdigest(),
            expires_at=exp,
            max_attempts=5,
        )
        sec_repo.create_token(
            user_id=user_id,
            purpose=SecurityTokenPurpose.PASSWORD_RESET,
            token_hash=hashlib.sha256(reset_tok_raw.encode()).hexdigest(),
            expires_at=exp,
            max_attempts=5,
        )
        db.commit()

    def _run_parallel(fn_a, fn_b) -> list[str]:
        barrier = threading.Barrier(2)
        outcomes: list[str] = []

        def _invoke(fn):
            barrier.wait(timeout=5)
            with SessionFactory() as s:
                try:
                    fn(s)
                    outcomes.append("ok")
                except AppError:
                    s.rollback()
                    outcomes.append("rejected")

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_invoke, fn_a)
            f2 = pool.submit(_invoke, fn_b)
            f1.result()
            f2.result()
        return sorted(outcomes)

    # 1. Concurrent TOTP replay across two separate challenges in same time step
    assert _run_parallel(
        lambda s: verify_mfa_login_challenge(
            s, raw_challenge_token=ch1_raw, code=totp_code, settings=settings
        ),
        lambda s: verify_mfa_login_challenge(
            s, raw_challenge_token=ch2_raw, code=totp_code, settings=settings
        ),
    ) == ["ok", "rejected"]

    # 2. Concurrent single-use recovery code consumption across two challenges
    assert _run_parallel(
        lambda s: verify_mfa_login_challenge(
            s, raw_challenge_token=ch3_raw, code=recovery_codes[0], settings=settings
        ),
        lambda s: verify_mfa_login_challenge(
            s, raw_challenge_token=ch4_raw, code=recovery_codes[0], settings=settings
        ),
    ) == ["ok", "rejected"]

    # 3. Concurrent email verification token consumption
    assert _run_parallel(
        lambda s: confirm_email_verification(s, raw_token=email_tok_raw),
        lambda s: confirm_email_verification(s, raw_token=email_tok_raw),
    ) == ["ok", "rejected"]

    # 4. Concurrent password reset token consumption
    assert _run_parallel(
        lambda s: confirm_password_reset(
            s, raw_token=reset_tok_raw, new_password="ConcurrentStrong!123"
        ),
        lambda s: confirm_password_reset(
            s, raw_token=reset_tok_raw, new_password="ConcurrentStrong!456"
        ),
    ) == ["ok", "rejected"]


def test_s3_object_key_guard_clamav_size_limit_pg_schema_perms_and_advisory_lock(
    pg_env: dict,  # noqa: F811
) -> None:
    # 1. S3 object-key manipulation fails closed before calling S3 client
    mock_client = MagicMock()
    s3 = S3CompatibleStorage(
        bucket="private-vault",
        sse_algorithm="aws:kms",
        kms_key_id="arn:aws:kms:ap-south-1:111122223333:key/test",
        require_kms=True,
        client=mock_client,
    )
    for bad_key in ("../escape.pdf", "/etc/passwd", "org\\bad", "public/unscoped.pdf", ""):
        with pytest.raises(AppError) as exc:
            s3.open_stream(object_key=bad_key)
        assert exc.value.error_code == "invalid_storage_key"
        mock_client.get_object.assert_not_called()

    # 2. ClamAV stream scanner rejects oversized files before opening socket
    scanner = ClamAVStreamScanner(host="127.0.0.1", port=3310, max_scan_bytes=64)
    with pytest.raises(AppError) as size_exc:
        scanner.scan_bytes(data=b"A" * 128)
    assert size_exc.value.status_code == status.HTTP_413_CONTENT_TOO_LARGE
    assert size_exc.value.error_code == "malware_scan_size_exceeded"

    # 3. Real PostgreSQL schema/table permissions & retention advisory lock concurrency
    admin_engine = pg_env["engine"]
    app_url = admin_engine.url.set(
        username="labsense_app",
        password="change_me_local_app_runtime_password",
    )
    app_engine = create_engine(app_url, future=True)
    try:
        with pytest.raises(ProgrammingError):
            with app_engine.begin() as conn:
                conn.execute(text("CREATE TABLE rogue_table (id int)"))

        # Verify concurrent retention cleanup advisory lock prevents double execution
        with admin_engine.connect() as lock_conn:
            acquired = lock_conn.scalar(text("SELECT pg_try_advisory_xact_lock(604201)"))
            assert acquired is True
            SessionFactory = sessionmaker(bind=admin_engine, autocommit=False, autoflush=False)
            with SessionFactory() as worker_session:
                res = run_scheduled_retention_cleanup(
                    worker_session,
                    settings=Settings(environment="test"),
                )
                assert res.skipped_locked is True
            lock_conn.rollback()
    finally:
        app_engine.dispose()
