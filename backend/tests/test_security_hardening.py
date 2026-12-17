"""Milestone 06A security hardening tests: rate limits, malware scan, headers, and audit SQL."""

from __future__ import annotations

import hashlib
import socket
import struct
import threading
import uuid
from datetime import UTC, datetime

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.malware_scan import (
    ClamAVStreamScanner,
    DisabledDevMalwareScanner,
    UnconfiguredFailClosedMalwareScanner,
)
from app.core.rate_limit import (
    RedisSlidingWindowRateLimiter,
    enforce_rate_limit,
    reset_rate_limiter,
)
from app.core.security import hash_password
from app.models import (
    AuditLog,
    ConsentStatus,
    DocumentCategory,
    MembershipStatus,
    Organization,
    OrganizationMembership,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
    Patient,
    PatientConsent,
    PatientOrganization,
    PatientOrganizationStatus,
    User,
    UserRole,
)
from app.services.authorization_service import authorize_patient_clinical_access
from app.services.document_service import complete_document_upload
from tests.test_ocr_postgres_integration import pg_env  # noqa: F401


def _seed_clinical_upload_context(db_session: Session) -> tuple[Organization, Patient, User]:
    org = Organization(
        id=uuid.uuid4(),
        name="Security Clinic",
        organization_type=OrganizationType.CLINIC,
        status=OrganizationStatus.ACTIVE,
    )
    doctor = User(
        id=uuid.uuid4(),
        email=f"sec.doctor.{uuid.uuid4().hex[:6]}@example.org",
        full_name="Security Doctor",
        role=UserRole.DOCTOR,
        password_hash=hash_password("StrongTestPass!123"),
        is_active=True,
    )
    patient_user = User(
        id=uuid.uuid4(),
        email=f"sec.patient.{uuid.uuid4().hex[:6]}@example.org",
        full_name="Security Patient",
        role=UserRole.PATIENT,
        password_hash=hash_password("StrongTestPass!123"),
        is_active=True,
    )
    db_session.add_all([org, doctor, patient_user])
    db_session.flush()

    patient = Patient(
        id=uuid.uuid4(),
        user_id=patient_user.id,
        mrn=f"SYNTH-SEC-{uuid.uuid4().hex[:8].upper()}",
        full_name="Security Patient",
    )
    db_session.add(patient)
    db_session.flush()

    db_session.add_all(
        [
            OrganizationMembership(
                organization_id=org.id,
                user_id=doctor.id,
                role=OrganizationRole.DOCTOR,
                status=MembershipStatus.ACTIVE,
            ),
            PatientOrganization(
                patient_id=patient.id,
                organization_id=org.id,
                status=PatientOrganizationStatus.ACTIVE,
            ),
            PatientConsent(
                patient_id=patient.id,
                organization_id=org.id,
                recorded_by_user_id=patient_user.id,
                purpose="medical_records_view",
                status=ConsentStatus.GRANTED,
                granted_at=datetime.now(UTC),
            ),
        ]
    )
    db_session.commit()
    return org, patient, doctor


def test_production_config_enforces_redis_rate_limit_and_no_disabled_scanner() -> None:
    base_kwargs = {
        "environment": "staging",
        "auth_jwt_secret": "a-very-strong-production-secret-string-06a-32plus",
        "cors_origins": ["https://labsense.example.org"],
        "invitation_delivery_provider": "unconfigured",
        "document_storage_backend": "s3_unconfigured",
        "ocr_processing_backend": "celery_redis",
        "celery_broker_url": "rediss://redis.internal:6379/0",
    }

    with pytest.raises(ValidationError, match="local_memory rate limiting is prohibited"):
        Settings(**base_kwargs, rate_limit_backend="local_memory")

    with pytest.raises(ValidationError, match="disabled_dev malware scanning is prohibited"):
        Settings(**base_kwargs, rate_limit_backend="redis", malware_scanner_backend="disabled_dev")

    with pytest.raises(ValidationError, match="MALWARE_SCANNER_HOST"):
        Settings(**base_kwargs, rate_limit_backend="redis", malware_scanner_backend="clamav")

    valid_prod = Settings(**base_kwargs)
    assert valid_prod.effective_rate_limit_backend == "redis"
    assert valid_prod.effective_malware_scanner_backend == "clamav_unconfigured"


def test_password_policy_rejects_weak_and_email_derived_passwords(auth_client: TestClient) -> None:
    weak_candidates = [
        "password1234",
        "Password1234",
        "aaaaaaaaaaaa",
        " StrongPass123! ",
        "SynthUser123!pass",
    ]
    for candidate in weak_candidates:
        resp = auth_client.post(
            "/api/v1/auth/register",
            json={
                "email": "synthuser@example.org",
                "full_name": "Test User",
                "password": candidate,
            },
        )
        assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT, candidate


def test_login_account_rate_limit_blocks_distributed_ip_stuffing(
    auth_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TRUST_PROXY_HEADERS", "true")
    monkeypatch.setenv("AUTH_RATE_LIMIT_LOGIN_MAX", "20")
    monkeypatch.setenv("AUTH_RATE_LIMIT_LOGIN_ACCOUNT_MAX", "2")
    monkeypatch.setenv("AUTH_RATE_LIMIT_LOGIN_ACCOUNT_WINDOW_SECONDS", "300")
    get_settings.cache_clear()
    reset_rate_limiter()

    target_email = "distributed.target@example.org"
    for idx in range(2):
        resp = auth_client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": f"198.51.100.{idx + 10}"},
            json={"email": target_email, "password": "WrongPassword!99"},
        )
        assert resp.status_code == status.HTTP_401_UNAUTHORIZED

    throttled = auth_client.post(
        "/api/v1/auth/login",
        headers={"X-Forwarded-For": "203.0.113.55"},
        json={"email": target_email.upper(), "password": "WrongPassword!99"},
    )
    assert throttled.status_code == status.HTTP_429_TOO_MANY_REQUESTS
    assert throttled.json()["error"]["code"] == "rate_limit_exceeded"
    assert "Retry-After" in throttled.headers


def test_security_response_headers_attached_to_api_and_health(auth_client: TestClient) -> None:
    health_resp = auth_client.get("/health")
    assert health_resp.status_code == status.HTTP_200_OK
    assert health_resp.headers["X-Content-Type-Options"] == "nosniff"
    assert health_resp.headers["X-Frame-Options"] == "DENY"
    assert health_resp.headers["Referrer-Policy"] == "no-referrer"
    assert "camera=()" in health_resp.headers["Permissions-Policy"]
    assert health_resp.headers["Cross-Origin-Opener-Policy"] == "same-origin"

    info_resp = auth_client.get("/api/v1/system/info")
    assert info_resp.status_code == status.HTTP_200_OK
    assert info_resp.headers["Cache-Control"] == "no-store"


def test_ai_and_report_endpoints_enforce_rate_limits(
    auth_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AI_SUMMARY_RATE_LIMIT_MAX", "1")
    monkeypatch.setenv("REPORT_GENERATE_RATE_LIMIT_MAX", "1")
    get_settings.cache_clear()
    reset_rate_limiter()

    reg = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "ratelimit.ai@example.org",
            "full_name": "Rate Limited Patient",
            "password": "StrongTestPass!123",
        },
    )
    assert reg.status_code == status.HTTP_201_CREATED
    token = reg.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # First AI request consumes quota (422 empty analytics -> still passes rate limit first)
    r1 = auth_client.post("/api/v1/ai-summaries/patients/me", json={}, headers=headers)
    assert r1.status_code != status.HTTP_429_TOO_MANY_REQUESTS
    r2 = auth_client.post("/api/v1/ai-summaries/patients/me", json={}, headers=headers)
    assert r2.status_code == status.HTTP_429_TOO_MANY_REQUESTS

    # Report generation also rate-limited independently
    p1 = auth_client.post("/api/v1/reports/patients/me", json={}, headers=headers)
    assert p1.status_code != status.HTTP_429_TOO_MANY_REQUESTS
    p2 = auth_client.post("/api/v1/reports/patients/me", json={}, headers=headers)
    assert p2.status_code == status.HTTP_429_TOO_MANY_REQUESTS


def test_redis_rate_limiter_sliding_window_with_mock_or_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeRedis:
        def __init__(self) -> None:
            self.calls: list[tuple[str, int]] = []
            self.keys_seen: list[str] = []

        def eval(self, _script: str, _numkeys: int, key: str, *args: str):
            self.keys_seen.append(key)
            max_req = int(args[2])
            self.calls.append((key, max_req))
            current = len(self.calls)
            if current > max_req:
                return [0, 0, 12, current - 1]
            return [1, max_req - current, 0, current]

        def close(self) -> None:
            return None

    fake = _FakeRedis()
    limiter = RedisSlidingWindowRateLimiter()
    monkeypatch.setattr(limiter, "_get_client", lambda _url: fake)
    res1 = limiter.check(
        redis_url="redis://redis:6379/0",
        key="scope:abc123",
        max_requests=1,
        window_seconds=60,
    )
    res2 = limiter.check(
        redis_url="redis://redis:6379/0",
        key="scope:abc123",
        max_requests=1,
        window_seconds=60,
    )
    assert res1.allowed is True
    assert res2.allowed is False
    assert res2.retry_after_seconds == 12
    assert fake.keys_seen == ["labsense:rl:scope:abc123", "labsense:rl:scope:abc123"]

    # When Redis is unreachable in staging/prod (fail_open=False), rate limiting fails closed 503.
    prod_settings = Settings(
        environment="staging",
        auth_jwt_secret="a-very-strong-production-secret-string-06a-32plus",
        cors_origins=["https://labsense.example.org"],
        invitation_delivery_provider="unconfigured",
        document_storage_backend="s3_unconfigured",
        ocr_processing_backend="celery_redis",
        celery_broker_url="redis://127.0.0.1:65499/0",
        rate_limit_backend="redis",
        rate_limit_redis_url="redis://127.0.0.1:65499/0",
        rate_limit_redis_fail_open=False,
    )
    from app.core.exceptions import AppError

    with pytest.raises(AppError) as exc_info:
        enforce_rate_limit(
            scope="login",
            key=hashlib.sha256(b"127.0.0.1").hexdigest()[:16],
            max_requests=5,
            window_seconds=60,
            error_message="Too many",
            log_message="Rate limit",
            settings=prod_settings,
        )
    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert exc_info.value.error_code == "rate_limiter_unavailable"


def _run_mock_clamd_server(response_bytes: bytes) -> tuple[int, threading.Thread]:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = int(server.getsockname()[1])

    def _serve() -> None:
        try:
            conn, _ = server.accept()
            with conn:
                header = conn.recv(10)
                if header == b"zINSTREAM\x00":
                    while True:
                        len_bytes = conn.recv(4)
                        if len(len_bytes) < 4:
                            break
                        (chunk_len,) = struct.unpack(">I", len_bytes)
                        if chunk_len == 0:
                            break
                        remaining = chunk_len
                        while remaining > 0:
                            chunk = conn.recv(remaining)
                            if not chunk:
                                break
                            remaining -= len(chunk)
                conn.sendall(response_bytes)
        finally:
            server.close()

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    return port, thread


def test_malware_scanner_abstraction_and_upload_enforcement(
    db_session: Session, tmp_path
) -> None:
    # 1. Honest inactive dev stub
    dev_res = DisabledDevMalwareScanner().scan_bytes(data=b"%PDF-1.4\n%%EOF")
    assert dev_res.clean is True
    assert dev_res.active is False
    assert dev_res.scanner_name == "disabled_dev"

    # 2. Unconfigured fail-closed scanner blocks uploads before storage write
    org, patient, doctor = _seed_clinical_upload_context(db_session)
    auth_ctx = authorize_patient_clinical_access(
        db_session,
        current_user=doctor,
        organization_id=org.id,
        patient_id=patient.id,
        required_org_roles={OrganizationRole.DOCTOR},
        purpose="medical_records_view",
        operation="document.upload",
    )
    local_settings = Settings(
        environment="test",
        document_storage_dir=str(tmp_path / "vault"),
    )
    from app.core.exceptions import AppError

    with pytest.raises(AppError) as unconf_exc:
        complete_document_upload(
            db_session,
            settings=local_settings,
            authorized=auth_ctx,
            current_user=doctor,
            raw_filename="report.pdf",
            declared_content_type="application/pdf",
            file_bytes=b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF",
            document_category=DocumentCategory.LABORATORY_REPORT,
            malware_scanner=UnconfiguredFailClosedMalwareScanner(),
        )
    assert unconf_exc.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert unconf_exc.value.error_code == "malware_scanner_unconfigured"

    # 3. Real TCP ClamAV INSTREAM protocol: infected EICAR stream -> 422, zero files saved
    port_inf, t_inf = _run_mock_clamd_server(b"stream: Eicar-Test-Signature FOUND\x00")
    infected_scanner = ClamAVStreamScanner(host="127.0.0.1", port=port_inf, timeout_seconds=3.0)
    with pytest.raises(AppError) as inf_exc:
        complete_document_upload(
            db_session,
            settings=local_settings,
            authorized=auth_ctx,
            current_user=doctor,
            raw_filename="infected.pdf",
            declared_content_type="application/pdf",
            file_bytes=b"%PDF-1.4\nX5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR\n%%EOF",
            document_category=DocumentCategory.LABORATORY_REPORT,
            malware_scanner=infected_scanner,
        )
    t_inf.join(timeout=2)
    assert inf_exc.value.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert inf_exc.value.error_code == "malware_detected"
    assert not (tmp_path / "vault").exists() or not any((tmp_path / "vault").rglob("*.*"))

    # 4. Real TCP ClamAV INSTREAM protocol: clean scan -> saved & audited as clamav active
    port_ok, t_ok = _run_mock_clamd_server(b"stream: OK\x00")
    clean_scanner = ClamAVStreamScanner(host="127.0.0.1", port=port_ok, timeout_seconds=3.0)
    uploaded = complete_document_upload(
        db_session,
        settings=local_settings,
        authorized=auth_ctx,
        current_user=doctor,
        raw_filename="clean.pdf",
        declared_content_type="application/pdf",
        file_bytes=b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF",
        document_category=DocumentCategory.LABORATORY_REPORT,
        malware_scanner=clean_scanner,
    )
    t_ok.join(timeout=2)
    assert uploaded.original_filename == "clean.pdf"

    latest_audit = (
        db_session.query(AuditLog)
        .filter(AuditLog.action == "document_uploaded", AuditLog.resource_id == str(uploaded.id))
        .one()
    )
    assert latest_audit.metadata_json is not None
    assert latest_audit.metadata_json["malware_scanner"] == "clamav"
    assert latest_audit.metadata_json["malware_scan_active"] is True


def test_postgresql_audit_logs_immutable_trigger(pg_env: dict) -> None:  # noqa: F811
    """Verify migration 0016 blocks direct SQL UPDATE and DELETE on audit_logs in PostgreSQL."""
    engine = pg_env["engine"]
    with Session(engine) as pg_session:
        entry = AuditLog(
            actor_role="system",
            action="security.test_append",
            resource_type="audit_log",
            outcome="success",
        )
        pg_session.add(entry)
        pg_session.commit()
        audit_id = entry.id

    with pytest.raises(ProgrammingError, match="append-only immutable"):
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE audit_logs SET outcome = 'tampered' WHERE id = :id"),
                {"id": audit_id},
            )

    with pytest.raises(ProgrammingError, match="append-only immutable"):
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM audit_logs WHERE id = :id"),
                {"id": audit_id},
            )
