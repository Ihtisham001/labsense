"""Milestone 06A.1 security regression tests: MFA, recovery, PG roles, S3, ClamAV, retention."""

from __future__ import annotations

import hashlib
import socket
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.api.deps import get_app_settings
from app.core.config import Settings, get_settings
from app.core.email_delivery import get_local_dev_email_outbox
from app.core.exceptions import AppError
from app.core.malware_scan import ClamAVStreamScanner
from app.core.rate_limit import reset_rate_limiter
from app.core.security import hash_password
from app.core.storage import (
    LocalPrivateFilesystemStorage,
    S3CompatibleStorage,
    get_document_storage,
)
from app.core.totp import compute_totp_code
from app.models import (
    AccountSecurityToken,
    AiLabSummary,
    AuditLog,
    AuthSession,
    DocumentCategory,
    DocumentProcessingJob,
    DocumentProcessingStatus,
    DocumentStatus,
    DocumentType,
    MedicalDocument,
    MfaChallenge,
    MfaRecoveryCode,
    Patient,
    ProcessingJobStatus,
    RefreshToken,
    SecurityTokenPurpose,
    User,
    UserRole,
)
from app.services.retention_service import run_scheduled_retention_cleanup, set_document_legal_hold
from tests.test_ocr_postgres_integration import pg_env  # noqa: F401


def _register_and_login_tokens(
    client: TestClient, *, email: str, password: str = "StrongTestPass!123"
) -> tuple[str, str]:
    resp = client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": "Synthetic Security User", "password": password},
    )
    assert resp.status_code == status.HTTP_201_CREATED
    body = resp.json()
    return body["access_token"], body["csrf_token"]


def test_mfa_enrollment_challenge_recovery_single_use_and_bypass_prevention(
    auth_client: TestClient, db_session: Session
) -> None:
    email = "mfa.patient@example.org"
    password = "StrongTestPass!123"
    access_token, csrf = _register_and_login_tokens(auth_client, email=email, password=password)
    headers = {"Authorization": f"Bearer {access_token}"}

    # 1. Start enrollment
    start_resp = auth_client.post("/api/v1/auth/mfa/enroll", headers=headers)
    assert start_resp.status_code == status.HTTP_200_OK
    secret = start_resp.json()["secret"]
    assert start_resp.json()["otpauth_uri"].startswith("otpauth://totp/")
    assert start_resp.json()["mfa_enabled"] is False

    # 2. Confirm enrollment using live RFC 6238 code
    current_step = int(time.time() // 30)
    live_code = compute_totp_code(secret, counter=current_step)
    confirm_resp = auth_client.post(
        "/api/v1/auth/mfa/enroll/confirm",
        headers=headers,
        json={"code": live_code},
    )
    assert confirm_resp.status_code == status.HTTP_200_OK
    confirm_body = confirm_resp.json()
    assert confirm_body["mfa_enabled"] is True
    recovery_codes = confirm_body["recovery_codes"]
    assert len(recovery_codes) == 10

    # Ensure DB never stores plaintext secret or plaintext recovery codes
    db_user = db_session.query(User).filter(User.email == email).one()
    assert db_user.mfa_secret_encrypted is not None
    assert secret not in db_user.mfa_secret_encrypted
    stored_hashes = [row.code_hash for row in db_session.query(MfaRecoveryCode).all()]
    assert len(stored_hashes) == 10
    assert all(rc not in stored_hashes for rc in recovery_codes)

    # Clear existing cookies via logout to verify login challenge cannot be bypassed
    auth_client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})

    # 3. Password login returns mfa_required and ZERO session/refresh cookies
    login_resp = auth_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login_resp.status_code == status.HTTP_200_OK
    challenge_body = login_resp.json()
    assert challenge_body["mfa_required"] is True
    assert "access_token" not in challenge_body
    assert "labsense_refresh_token" not in auth_client.cookies

    # Attempting /refresh before MFA challenge fails closed
    refresh_attempt = auth_client.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert refresh_attempt.status_code == status.HTTP_403_FORBIDDEN or (
        refresh_attempt.status_code == status.HTTP_401_UNAUTHORIZED
    )

    challenge_token = challenge_body["mfa_challenge_token"]

    # Wrong code fails and emits audit event
    bad_verify = auth_client.post(
        "/api/v1/auth/mfa/challenge",
        json={"mfa_challenge_token": challenge_token, "code": "000000"},
    )
    assert bad_verify.status_code == status.HTTP_401_UNAUTHORIZED
    assert bad_verify.json()["error"]["code"] == "invalid_mfa_code"

    # Valid TOTP (step + 1 so replay protection on step from enrollment doesn't block)
    step_next = current_step + 1
    totp_next = compute_totp_code(secret, counter=step_next)
    ok_verify = auth_client.post(
        "/api/v1/auth/mfa/challenge",
        json={"mfa_challenge_token": challenge_token, "code": totp_next},
    )
    assert ok_verify.status_code == status.HTTP_200_OK
    assert "access_token" in ok_verify.json()

    # Replaying the same mfa_challenge_token fails closed
    replay_challenge = auth_client.post(
        "/api/v1/auth/mfa/challenge",
        json={"mfa_challenge_token": challenge_token, "code": totp_next},
    )
    assert replay_challenge.status_code == status.HTTP_401_UNAUTHORIZED

    # 4. Login again and consume a single-use recovery code
    login_2 = auth_client.post("/api/v1/auth/login", json={"email": email, "password": password})
    ch_2 = login_2.json()["mfa_challenge_token"]
    rc_verify = auth_client.post(
        "/api/v1/auth/mfa/challenge",
        json={"mfa_challenge_token": ch_2, "code": recovery_codes[0]},
    )
    assert rc_verify.status_code == status.HTTP_200_OK
    tok_2 = rc_verify.json()["access_token"]

    status_resp = auth_client.get(
        "/api/v1/auth/mfa/status",
        headers={"Authorization": f"Bearer {tok_2}"},
    )
    assert status_resp.status_code == status.HTTP_200_OK
    assert status_resp.json()["unused_recovery_codes_count"] == 9

    # Replaying used recovery code fails closed
    login_3 = auth_client.post("/api/v1/auth/login", json={"email": email, "password": password})
    ch_3 = login_3.json()["mfa_challenge_token"]
    rc_replay = auth_client.post(
        "/api/v1/auth/mfa/challenge",
        json={"mfa_challenge_token": ch_3, "code": recovery_codes[0]},
    )
    assert rc_replay.status_code == status.HTTP_401_UNAUTHORIZED

    # 5. Disable MFA requires valid password + recovery/TOTP reauthentication
    bad_disable = auth_client.post(
        "/api/v1/auth/mfa/disable",
        headers={"Authorization": f"Bearer {tok_2}"},
        json={"current_password": "WrongPassword!99", "code": recovery_codes[1]},
    )
    assert bad_disable.status_code == status.HTTP_401_UNAUTHORIZED

    ok_disable = auth_client.post(
        "/api/v1/auth/mfa/disable",
        headers={"Authorization": f"Bearer {tok_2}"},
        json={"current_password": password, "code": recovery_codes[1]},
    )
    assert ok_disable.status_code == status.HTTP_200_OK
    assert ok_disable.json()["mfa_enabled"] is False

    # Verify all MFA audit actions were recorded without plaintext secrets
    actions = {row.action for row in db_session.query(AuditLog).all()}
    assert {
        "auth.mfa.enrolled",
        "auth.mfa.challenge_issued",
        "auth.mfa.verification_failed",
        "auth.mfa.verified",
        "auth.mfa.recovery_used",
        "auth.mfa.disable_denied",
        "auth.mfa.disabled",
    }.issubset(actions)


def test_mfa_rate_limiting(auth_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_RATE_LIMIT_MFA_MAX", "2")
    monkeypatch.setenv("AUTH_RATE_LIMIT_MFA_WINDOW_SECONDS", "300")
    get_settings.cache_clear()
    reset_rate_limiter()

    token, _ = _register_and_login_tokens(auth_client, email="mfa.ratelimit@example.org")
    headers = {"Authorization": f"Bearer {token}"}
    start = auth_client.post("/api/v1/auth/mfa/enroll", headers=headers)
    assert start.status_code == status.HTTP_200_OK

    for _ in range(2):
        r = auth_client.post(
            "/api/v1/auth/mfa/enroll/confirm",
            headers=headers,
            json={"code": "000000"},
        )
        assert r.status_code == status.HTTP_401_UNAUTHORIZED

    limited = auth_client.post(
        "/api/v1/auth/mfa/enroll/confirm",
        headers=headers,
        json={"code": "000000"},
    )
    assert limited.status_code == status.HTTP_429_TOO_MANY_REQUESTS
    assert limited.json()["error"]["code"] == "rate_limit_exceeded"


def test_email_verification_and_password_reset_security_and_session_revocation(
    auth_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    email = "recovery.user@example.org"
    old_password = "StrongTestPass!123"
    new_password = "RotatedStrongPass!456"
    old_access_token, old_csrf = _register_and_login_tokens(
        auth_client, email=email, password=old_password
    )

    # 1. Request email verification -> token hashed in DB, raw token sent to isolated dev outbox
    req_ver = auth_client.post(
        "/api/v1/auth/email-verification/request",
        json={"email": email},
    )
    assert req_ver.status_code == status.HTTP_202_ACCEPTED
    outbox = get_local_dev_email_outbox().list_messages()
    assert len(outbox) == 1
    verify_token = outbox[0].raw_token
    stored_token = db_session.query(AccountSecurityToken).one()
    assert stored_token.token_hash == hashlib.sha256(verify_token.encode()).hexdigest()
    assert stored_token.token_hash != verify_token

    # Expired token rejected
    stored_token.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.commit()
    exp_resp = auth_client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": verify_token},
    )
    assert exp_resp.status_code == status.HTTP_400_BAD_REQUEST

    # Fresh token verifies email and blocks replay
    req_ver2 = auth_client.post("/api/v1/auth/email-verification/request", json={"email": email})
    assert req_ver2.status_code == status.HTTP_202_ACCEPTED
    verify_token2 = get_local_dev_email_outbox().list_messages()[0].raw_token
    ok_ver = auth_client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": verify_token2},
    )
    assert ok_ver.status_code == status.HTTP_200_OK
    assert db_session.query(User).filter(User.email == email).one().email_verified is True
    replay_ver = auth_client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": verify_token2},
    )
    assert replay_ver.status_code == status.HTTP_400_BAD_REQUEST

    # 2. Password reset anti-enumeration & session revocation
    unknown_req = auth_client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": "does.not.exist@example.org"},
    )
    known_req = auth_client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": email},
    )
    assert unknown_req.status_code == known_req.status_code == status.HTTP_202_ACCEPTED
    assert unknown_req.json() == known_req.json()

    reset_token = get_local_dev_email_outbox().list_messages()[0].raw_token
    ok_reset = auth_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": reset_token, "new_password": new_password},
    )
    assert ok_reset.status_code == status.HTTP_200_OK

    # Replay reset token fails closed
    replay_reset = auth_client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": reset_token, "new_password": "AnotherPassword!789"},
    )
    assert replay_reset.status_code == status.HTTP_400_BAD_REQUEST

    # Prior access token and refresh cookie MUST be immediately revoked!
    me_after = auth_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {old_access_token}"},
    )
    assert me_after.status_code == status.HTTP_401_UNAUTHORIZED
    refresh_after = auth_client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": old_csrf},
    )
    assert refresh_after.status_code == status.HTTP_401_UNAUTHORIZED

    # Staging/production without configured email provider fails closed 503
    prod_settings = Settings(
        environment="staging",
        auth_jwt_secret="a-very-strong-production-secret-string-06a-32plus",
        cors_origins=["https://labsense.example.org"],
        invitation_delivery_provider="unconfigured",
        document_storage_backend="s3_unconfigured",
        ocr_processing_backend="celery_redis",
        celery_broker_url="rediss://redis.internal:6379/0",
        rate_limit_backend="redis",
        rate_limit_enabled=False,
        malware_scanner_backend="clamav_unconfigured",
        email_provider="unconfigured",
    )
    app = auth_client.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_app_settings] = lambda: prod_settings
    no_email = auth_client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": email},
    )
    assert no_email.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert no_email.json()["error"]["code"] == "email_provider_not_configured"

    # Production MFA rejects placeholder encryption key fail-closed
    prod_tok, _ = _register_and_login_tokens(auth_client, email="mfa.prod@example.org")
    mfa_unconf = auth_client.post(
        "/api/v1/auth/mfa/enroll",
        headers={"Authorization": f"Bearer {prod_tok}"},
    )
    assert mfa_unconf.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert mfa_unconf.json()["error"]["code"] == "mfa_encryption_key_unconfigured"


def test_postgresql_least_privilege_app_role_cannot_mutate_or_truncate_audit_logs(
    pg_env: dict,  # noqa: F811
) -> None:
    """Prove runtime role `labsense_app` cannot UPDATE, DELETE, TRUNCATE, or alter audit_logs."""
    admin_engine = pg_env["engine"]
    audit_id = uuid.uuid4()
    with Session(admin_engine) as admin_session:
        entry = AuditLog(
            id=audit_id,
            actor_role="system",
            action="security.role_test_seed",
            resource_type="audit_log",
            outcome="success",
        )
        admin_session.add(entry)
        admin_session.commit()

    app_url = admin_engine.url.set(
        username="labsense_app",
        password="change_me_local_app_runtime_password",
    )
    app_engine = create_engine(app_url, future=True)
    try:
        # 1. Role is non-superuser and does not own audit_logs
        with app_engine.connect() as conn:
            row = conn.execute(
                text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
            ).one()
            assert row[0] is False
            owner = conn.execute(
                text("SELECT tableowner FROM pg_tables WHERE tablename = 'audit_logs'")
            ).one()
            assert owner[0] != "labsense_app"

        # 2. Allowed operations: SELECT and INSERT into audit_logs work
        with Session(app_engine) as app_session:
            inserted_entry = AuditLog(
                actor_role="system",
                action="security.app_insert",
                resource_type="audit_log",
                outcome="success",
            )
            app_session.add(inserted_entry)
            app_session.commit()
            found = (
                app_session.query(AuditLog)
                .filter(AuditLog.id == inserted_entry.id)
                .count()
            )
            assert found == 1

        # 3. Prohibited operations: UPDATE, DELETE, TRUNCATE, DISABLE TRIGGER, DROP TRIGGER
        prohibited_statements = [
            "UPDATE audit_logs SET outcome = 'tampered' WHERE id = :id",
            "DELETE FROM audit_logs WHERE id = :id",
            "TRUNCATE TABLE audit_logs",
            "ALTER TABLE audit_logs DISABLE TRIGGER ALL",
            "DROP TRIGGER trg_audit_logs_immutable ON audit_logs",
        ]
        for sql in prohibited_statements:
            with pytest.raises(ProgrammingError):
                with app_engine.begin() as conn:
                    conn.execute(text(sql), {"id": audit_id})
    finally:
        app_engine.dispose()


def test_clamav_timeout_unavailable_and_honest_readiness_status(
    auth_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. disabled_dev must NEVER claim malware protection is active
    info_dev = auth_client.get("/api/v1/system/info")
    assert info_dev.status_code == status.HTTP_200_OK
    assert info_dev.json()["malware_scanner_active"] is False
    assert info_dev.json()["malware_scanner_status"] == "disabled_dev"

    # 2. Unreachable clamav port -> scanner ping False, scan_bytes fails closed 503
    dead_scanner = ClamAVStreamScanner(host="127.0.0.1", port=65498, timeout_seconds=0.5)
    assert dead_scanner.ping() is False
    with pytest.raises(AppError) as dead_exc:
        dead_scanner.scan_bytes(data=b"%PDF-1.4\n%%EOF")
    assert dead_exc.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert dead_exc.value.error_code == "malware_scanner_unavailable"

    # 3. Socket timeout -> fails closed 503
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    timeout_port = int(srv.getsockname()[1])

    def _stall_server() -> None:
        conn, _ = srv.accept()
        time.sleep(0.7)
        conn.close()
        srv.close()

    t = threading.Thread(target=_stall_server, daemon=True)
    t.start()
    slow_scanner = ClamAVStreamScanner(host="127.0.0.1", port=timeout_port, timeout_seconds=0.2)
    with pytest.raises(AppError) as timeout_exc:
        slow_scanner.scan_bytes(data=b"%PDF-1.4\n%%EOF")
    t.join(timeout=2)
    assert timeout_exc.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE

    # 4. Live clamd responding PONG reports malware_scanner_active=True
    ping_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ping_srv.bind(("127.0.0.1", 0))
    ping_srv.listen(1)
    ping_port = int(ping_srv.getsockname()[1])

    def _pong_server() -> None:
        conn, _ = ping_srv.accept()
        with conn:
            data = conn.recv(32)
            if data == b"zPING\x00":
                conn.sendall(b"PONG\x00")
        ping_srv.close()

    t_pong = threading.Thread(target=_pong_server, daemon=True)
    t_pong.start()
    monkeypatch.setenv("MALWARE_SCANNER_BACKEND", "clamav")
    monkeypatch.setenv("MALWARE_SCANNER_HOST", "127.0.0.1")
    monkeypatch.setenv("MALWARE_SCANNER_PORT", str(ping_port))
    get_settings.cache_clear()
    info_live = auth_client.get("/api/v1/system/info")
    t_pong.join(timeout=2)
    assert info_live.status_code == status.HTTP_200_OK
    assert info_live.json()["malware_scanner_active"] is True
    assert info_live.json()["malware_scanner_status"] == "clamav_active"


def test_s3_compatible_storage_private_kms_isolation() -> None:
    objects: dict[str, tuple[bytes, dict[str, str]]] = {}

    class _MockS3Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return None

        def do_PUT(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            key = self.path.lstrip("/")
            if "?tagging" in key:
                self.send_response(200)
                self.end_headers()
                return
            hdrs = {k.lower(): v for k, v in self.headers.items()}
            objects[key] = (body, hdrs)
            self.send_response(200)
            if "x-amz-server-side-encryption-aws-kms-key-id" in hdrs:
                self.send_header(
                    "x-amz-server-side-encryption-aws-kms-key-id",
                    hdrs["x-amz-server-side-encryption-aws-kms-key-id"],
                )
            self.end_headers()

        def do_HEAD(self) -> None:  # noqa: N802
            key = self.path.lstrip("/")
            if key in objects:
                self.send_response(200)
                self.send_header("Content-Length", str(len(objects[key][0])))
                self.end_headers()
            else:
                self.send_response(404)
                self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            key = self.path.lstrip("/")
            if key not in objects:
                self.send_response(404)
                self.end_headers()
                return
            payload = objects[key][0]
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_DELETE(self) -> None:  # noqa: N802
            key = self.path.lstrip("/")
            objects.pop(key, None)
            self.send_response(204)
            self.end_headers()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockS3Handler)
    port = httpd.server_port
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        storage = S3CompatibleStorage(
            bucket="labsense-phi-vault",
            region="ap-south-1",
            endpoint_url=f"http://127.0.0.1:{port}",
            access_key_id="test-access-key",
            secret_access_key="test-secret-key",
            sse_algorithm="aws:kms",
            kms_key_id="arn:aws:kms:ap-south-1:111122223333:key/labsense-test",
            require_kms=True,
        )
        org_id = uuid.uuid4()
        patient_id = uuid.uuid4()
        doc_id = uuid.uuid4()
        payload = b"%PDF-1.4\nPrivateLabDocument\n%%EOF"
        stored = storage.put_bytes(
            organization_id=org_id,
            patient_id=patient_id,
            document_id=doc_id,
            extension="pdf",
            data=payload,
        )
        assert stored.storage_provider == "s3_compatible"
        assert stored.encryption_key_id == "arn:aws:kms:ap-south-1:111122223333:key/labsense-test"
        stored_hdrs = objects[f"labsense-phi-vault/{stored.object_key}"][1]
        assert stored_hdrs["x-amz-acl"] == "private"
        assert stored_hdrs["x-amz-server-side-encryption"] == "aws:kms"
        assert storage.exists(object_key=stored.object_key) is True
        assert b"".join(storage.open_stream(object_key=stored.object_key)) == payload
        storage.mark_archived(object_key=stored.object_key)
        storage.delete_object(object_key=stored.object_key)
        assert storage.exists(object_key=stored.object_key) is False

        # Missing credentials or missing KMS key fails closed in staging/production
        with pytest.raises(ValidationError, match="DOCUMENT_STORAGE_ACCESS_KEY_ID"):
            Settings(
                environment="staging",
                auth_jwt_secret="a-very-strong-production-secret-string-06a-32plus",
                auth_mfa_encryption_key="a-very-strong-mfa-encryption-secret-06a1-32plus",
                cors_origins=["https://labsense.example.org"],
                invitation_delivery_provider="unconfigured",
                ocr_processing_backend="celery_redis",
                celery_broker_url="rediss://redis.internal:6379/0",
                rate_limit_backend="redis",
                malware_scanner_backend="clamav_unconfigured",
                email_provider="unconfigured",
                document_storage_backend="s3_compatible",
            )

        prod_unconf = Settings(
            environment="staging",
            auth_jwt_secret="a-very-strong-production-secret-string-06a-32plus",
            auth_mfa_encryption_key="a-very-strong-mfa-encryption-secret-06a1-32plus",
            cors_origins=["https://labsense.example.org"],
            invitation_delivery_provider="unconfigured",
            ocr_processing_backend="celery_redis",
            celery_broker_url="rediss://redis.internal:6379/0",
            rate_limit_backend="redis",
            malware_scanner_backend="clamav_unconfigured",
            email_provider="unconfigured",
        )
        assert get_document_storage(prod_unconf).__class__.__name__ == "S3UnconfiguredStorage"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def test_retention_cleanup_legal_holds_and_idempotency(
    db_session: Session, tmp_path: Path
) -> None:
    now = datetime.now(UTC)
    old_ts = now - timedelta(days=200)

    admin = User(
        id=uuid.uuid4(),
        email="retention.admin@example.org",
        full_name="Retention Admin",
        role=UserRole.ADMIN,
        password_hash=hash_password("StrongTestPass!123"),
        is_active=True,
    )
    patient_user = User(
        id=uuid.uuid4(),
        email="retention.patient@example.org",
        full_name="Retention Patient",
        role=UserRole.PATIENT,
        password_hash=hash_password("StrongTestPass!123"),
        is_active=True,
    )
    db_session.add_all([admin, patient_user])
    db_session.flush()

    patient = Patient(
        id=uuid.uuid4(),
        user_id=patient_user.id,
        mrn="SYNTH-RET-001",
        full_name="Retention Patient",
    )
    db_session.add(patient)
    db_session.flush()

    storage = LocalPrivateFilesystemStorage(root_dir=tmp_path / "vault", bucket="ret-test")
    purge_obj = storage.put_bytes(
        organization_id=None,
        patient_id=patient.id,
        document_id=uuid.uuid4(),
        extension="pdf",
        data=b"%PDF-1.4\nExpired\n%%EOF",
    )
    hold_obj = storage.put_bytes(
        organization_id=None,
        patient_id=patient.id,
        document_id=uuid.uuid4(),
        extension="pdf",
        data=b"%PDF-1.4\nLegalHold\n%%EOF",
    )

    doc_purge = MedicalDocument(
        id=uuid.uuid4(),
        patient_id=patient.id,
        organization_id=None,
        uploaded_by_user_id=patient_user.id,
        document_type=DocumentType.LAB_REPORT,
        document_category=DocumentCategory.LABORATORY_REPORT,
        document_status=DocumentStatus.ARCHIVED,
        archived_at=old_ts,
        retention_until=now - timedelta(days=5),
        legal_hold=False,
        original_filename="expired.pdf",
        mime_type="application/pdf",
        file_size_bytes=purge_obj.size_bytes,
        sha256_checksum=purge_obj.sha256_checksum,
        storage_provider=purge_obj.storage_provider,
        object_storage_bucket=purge_obj.bucket,
        object_storage_key=purge_obj.object_key,
        processing_status=DocumentProcessingStatus.EXTRACTED,
    )
    doc_hold = MedicalDocument(
        id=uuid.uuid4(),
        patient_id=patient.id,
        organization_id=None,
        uploaded_by_user_id=patient_user.id,
        document_type=DocumentType.LAB_REPORT,
        document_category=DocumentCategory.LABORATORY_REPORT,
        document_status=DocumentStatus.ARCHIVED,
        archived_at=old_ts,
        retention_until=now - timedelta(days=5),
        legal_hold=False,
        original_filename="held.pdf",
        mime_type="application/pdf",
        file_size_bytes=hold_obj.size_bytes,
        sha256_checksum=hold_obj.sha256_checksum,
        storage_provider=hold_obj.storage_provider,
        object_storage_bucket=hold_obj.bucket,
        object_storage_key=hold_obj.object_key,
        processing_status=DocumentProcessingStatus.EXTRACTED,
    )
    db_session.add_all([doc_purge, doc_hold])
    db_session.flush()

    # Admin enables legal hold on doc_hold cleanly
    set_document_legal_hold(
        db_session,
        document_id=doc_hold.id,
        legal_hold=True,
        reason="Active regulatory audit preservation",
        current_user=admin,
    )

    expired_session = AuthSession(
        id=uuid.uuid4(),
        user_id=patient_user.id,
        expires_at=old_ts,
    )
    expired_token = RefreshToken(
        user_id=patient_user.id,
        token_hash=hashlib.sha256(b"old-rt").hexdigest(),
        token_family_id=expired_session.id,
        expires_at=old_ts,
    )
    expired_challenge = MfaChallenge(
        user_id=patient_user.id,
        token_hash=hashlib.sha256(b"old-ch").hexdigest(),
        expires_at=old_ts,
    )
    expired_sec_token = AccountSecurityToken(
        user_id=patient_user.id,
        purpose=SecurityTokenPurpose.PASSWORD_RESET,
        token_hash=hashlib.sha256(b"old-sec").hexdigest(),
        expires_at=old_ts,
    )
    expired_ai = AiLabSummary(
        summary_identifier=f"AI-{uuid.uuid4().hex[:8]}",
        patient_id=patient.id,
        organization_id=None,
        requested_by_user_id=patient_user.id,
        requested_by_role="patient",
        scope_mode="patient_self",
        provider_name="local_grounded",
        model_name="local-grounded-v1",
        prompt_version="05c-grounded-v1",
        input_digest_sha256="abc",
        summary_json={"overall_summary": "Sensitive educational note"},
        source_references_json=[{"result_id": "r1"}],
        generated_at=old_ts,
        retention_expires_at=now - timedelta(days=1),
    )
    db_session.add_all(
        [expired_session, expired_token, expired_challenge, expired_sec_token, expired_ai]
    )

    # Seed an old audit log and confirm cleanup NEVER deletes audit logs
    preserved_audit = AuditLog(
        actor_role="system",
        action="historical.preserved",
        resource_type="audit_log",
        outcome="success",
    )
    db_session.add(preserved_audit)
    db_session.commit()

    settings = Settings(
        environment="test",
        document_physical_purge_enabled=True,
        document_storage_dir=str(tmp_path / "vault"),
    )
    # Also attach old OCR job for expired doc_purge (created_at explicitly aged)
    old_job = DocumentProcessingJob(
        document_id=doc_purge.id,
        organization_id=uuid.uuid4(),
        patient_id=patient.id,
        status=ProcessingJobStatus.COMPLETED,
        extracted_text="Hemoglobin 13.4 g/dL",
        created_at=old_ts,
    )
    # Verify SQLite/PG purge path with explicitly aged job record
    db_session.add(old_job)
    db_session.commit()

    before_audits = db_session.query(AuditLog).count()
    summary = run_scheduled_retention_cleanup(
        db_session,
        settings=settings,
        storage_backend=storage,
        now=now,
        actor_user_id=admin.id,
        actor_role=admin.role.value,
    )

    assert summary.sessions_purged == 1
    assert summary.refresh_tokens_purged == 1
    assert summary.mfa_challenges_purged == 1
    assert summary.security_tokens_purged == 1
    assert summary.ai_payloads_wiped == 1
    assert summary.documents_physically_purged == 1
    assert summary.documents_skipped_legal_hold == 1
    assert summary.ocr_jobs_scrubbed == 1
    assert summary.audit_logs_deleted == 0

    assert storage.exists(object_key=purge_obj.object_key) is False
    assert storage.exists(object_key=hold_obj.object_key) is True
    db_session.refresh(doc_purge)
    db_session.refresh(doc_hold)
    db_session.refresh(expired_ai)
    db_session.refresh(old_job)
    assert doc_purge.deleted_at is not None
    assert doc_hold.deleted_at is None
    assert expired_ai.summary_json is None
    assert expired_ai.source_references_json is None
    assert old_job.extracted_text is None
    assert old_job.purged_at is not None
    # One per-summary `ai_summary.retention_purged` audit plus `retention.cleanup_executed`
    assert db_session.query(AuditLog).count() == before_audits + 2

    # Second run is completely idempotent on data mutations
    second = run_scheduled_retention_cleanup(
        db_session,
        settings=settings,
        storage_backend=storage,
        now=now,
    )
    assert second.sessions_purged == 0
    assert second.ai_payloads_wiped == 0
    assert second.documents_physically_purged == 0
    assert second.documents_skipped_legal_hold == 1
    assert second.ocr_jobs_scrubbed == 0
