"""Milestone 06F.4 final security gap closure & PostgreSQL concurrency tests."""

from __future__ import annotations

import os
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_app_settings
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.core.security import decode_access_token, hash_password, hash_refresh_token
from app.core.storage import LocalPrivateFilesystemStorage
from app.core.totp import compute_totp_code
from app.models import (
    AiLabSummary,
    AuditLog,
    AuthSession,
    ConsentStatus,
    DocumentCategory,
    DocumentStatus,
    LaboratoryReport,
    MedicalDocument,
    MembershipStatus,
    MfaChallenge,
    Organization,
    OrganizationMembership,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
    Patient,
    PatientConsent,
    PatientOrganization,
    PatientOrganizationStatus,
    TestResult,
    User,
    UserRole,
)
from app.schemas.auth import LoginRequest
from app.services.auth_service import login_user, refresh_session
from app.services.authorization_service import authorize_patient_clinical_access
from app.services.document_service import authorize_document_upload, complete_document_upload
from app.services.retention_service import run_scheduled_retention_cleanup, set_document_legal_hold
from tests.test_ai_summaries import _seed_verified_patient_panel
from tests.test_ocr import (  # noqa: F401
    SYNTHETIC_PASSWORD,
    _create_user_and_login,
    _make_text_pdf,
    ocr_env,
)


def test_consent_purpose_allowlist_and_cross_purpose_isolation(
    ocr_env: dict,  # noqa: F811
) -> None:
    """Arbitrary consent purposes fail closed; domain consent scopes cannot cross endpoints."""
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_b: Organization = ocr_env["org_b"]
    patient: Patient = ocr_env["patient"]
    other_doc_token: str = ocr_env["other_doc_token"]
    patient_token: str = ocr_env["patient_token"]

    with SessionFactory() as db:
        other_doc = db.scalar(select(User).where(User.email == "ocr.other@example.org"))
        assert other_doc is not None
        db.add(
            PatientOrganization(
                patient_id=patient.id,
                organization_id=org_b.id,
                external_patient_reference="EXT-PURP-06F4",
                status=PatientOrganizationStatus.ACTIVE,
            )
        )
        db.commit()

    # 1. Patient cannot grant arbitrary unapproved consent purpose strings.
    bad_grant = client.post(
        f"/api/v1/patients/{patient.id}/consents",
        headers={"Authorization": f"Bearer {patient_token}"},
        json={"organization_id": str(org_b.id), "purpose": "arbitrary_hacker_purpose"},
    )
    assert bad_grant.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    # 2. Grant strictly `lab_analytics` consent for Org B (no document/FHIR permission).
    good_grant = client.post(
        f"/api/v1/patients/{patient.id}/consents",
        headers={"Authorization": f"Bearer {patient_token}"},
        json={"organization_id": str(org_b.id), "purpose": "lab_analytics"},
    )
    assert good_grant.status_code == status.HTTP_201_CREATED
    consent_id = good_grant.json()["id"]

    org_b_headers = {
        "Authorization": f"Bearer {other_doc_token}",
        "X-Organization-Id": str(org_b.id),
    }

    # `lab_analytics` consent authorizes longitudinal analytics.
    ok_analytics = client.get(
        f"/api/v1/analytics/patients/{patient.id}/overview?purpose=lab_analytics",
        headers=org_b_headers,
    )
    assert ok_analytics.status_code == status.HTTP_200_OK

    # `lab_analytics` consent CANNOT authorize document upload, FHIR export, or unknown purposes.
    pdf_bytes = _make_text_pdf(["Glucose: 90 mg/dL"])
    doc_cross = client.post(
        f"/api/v1/organizations/{org_b.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {other_doc_token}"},
        data={"document_category": "laboratory_report", "purpose": "lab_analytics"},
        files={"file": ("cross_purpose.pdf", pdf_bytes, "application/pdf")},
    )
    assert doc_cross.status_code == status.HTTP_403_FORBIDDEN
    assert doc_cross.json()["error"]["code"] == "consent_purpose_mismatch"

    fhir_cross = client.get(
        f"/api/v1/fhir/patients/{patient.id}/bundle?purpose=lab_analytics",
        headers=org_b_headers,
    )
    assert fhir_cross.status_code == status.HTTP_403_FORBIDDEN
    assert fhir_cross.json()["error"]["code"] == "consent_purpose_mismatch"

    with SessionFactory() as db:
        doc_b = db.scalar(select(User).where(User.email == "ocr.other@example.org"))
        assert doc_b is not None
        with pytest.raises(AppError) as unk_op:
            authorize_patient_clinical_access(
                db,
                current_user=doc_b,
                organization_id=org_b.id,
                patient_id=patient.id,
                required_org_roles={OrganizationRole.DOCTOR},
                purpose="clinical_review",
                operation="unknown.arbitrary.operation",
            )
        assert unk_op.value.error_code == "consent_purpose_mismatch"

    # 3. Revoking `lab_analytics` consent immediately blocks future analytics calls.
    revoke_resp = client.post(
        f"/api/v1/consents/{consent_id}/revoke",
        headers={"Authorization": f"Bearer {patient_token}"},
        json={"revocation_reason": "Revoke analytics test"},
    )
    assert revoke_resp.status_code == status.HTTP_200_OK
    blocked_analytics = client.get(
        f"/api/v1/analytics/patients/{patient.id}/overview?purpose=lab_analytics",
        headers=org_b_headers,
    )
    assert blocked_analytics.status_code == status.HTTP_403_FORBIDDEN
    assert blocked_analytics.json()["error"]["code"] == "consent_required"


def test_postgres_concurrent_uploads_quota_and_revoked_consent_atomic_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Concurrent PostgreSQL uploads must serialize quota atomically and never leak blobs."""
    base_url = os.environ.get(
        "TEST_POSTGRES_URL",
        "postgresql+psycopg://labsense_user:change_me_local_dev_password@localhost:5452/labsense_db",
    )
    parsed = make_url(base_url)
    temp_db = f"labsense_pg_06f4_up_{uuid.uuid4().hex[:8]}"
    admin_engine = create_engine(
        parsed, isolation_level="AUTOCOMMIT", connect_args={"connect_timeout": 2}
    )
    try:
        with admin_engine.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{temp_db}"'))
    except Exception as exc:
        admin_engine.dispose()
        if os.environ.get("TEST_POSTGRES_REQUIRED") == "1":
            raise
        pytest.skip(f"PostgreSQL unavailable: {exc}")

    test_url = parsed.set(database=temp_db).render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", test_url)
    get_settings.cache_clear()
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "alembic"))
    cfg.set_main_option("sqlalchemy.url", test_url)
    engine = create_engine(test_url, future=True)

    try:
        command.upgrade(cfg, "head")
        PgSession = sessionmaker(
            bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
        )
        vault_dir = tmp_path / "pg_vault_06f4"
        settings = Settings(
            ENVIRONMENT="test",
            DATABASE_URL=test_url,
            DOCUMENT_STORAGE_BACKEND="local_filesystem",
            DOCUMENT_STORAGE_DIR=str(vault_dir),
            DOCUMENT_ORG_MAX_COUNT=1,
            DOCUMENT_ORG_MAX_TOTAL_BYTES=200_000,
        )
        storage = LocalPrivateFilesystemStorage(root_dir=vault_dir, bucket="pg-test-bucket")

        with PgSession() as db:
            doc = User(
                email="pg.up.doc@example.org",
                full_name="PG Upload Doctor",
                role=UserRole.DOCTOR,
                is_active=True,
                email_verified=True,
            )
            pat_user = User(
                email="pg.up.pat@example.org",
                full_name="PG Upload Patient",
                role=UserRole.PATIENT,
                is_active=True,
                email_verified=True,
            )
            org = Organization(
                name="Quota Race Lab",
                organization_type=OrganizationType.DIAGNOSTIC_LAB,
                registration_identifier="QUOTA-RACE-06F4",
                status=OrganizationStatus.ACTIVE,
            )
            db.add_all([doc, pat_user, org])
            db.flush()
            db.add(
                OrganizationMembership(
                    user_id=doc.id,
                    organization_id=org.id,
                    role=OrganizationRole.DOCTOR,
                    status=MembershipStatus.ACTIVE,
                )
            )
            pat = Patient(
                user_id=pat_user.id,
                mrn="MRN-PGUP-06F4",
                full_name="PG Upload Patient",
                is_synthetic=True,
            )
            db.add(pat)
            db.flush()
            db.add(
                PatientOrganization(
                    patient_id=pat.id,
                    organization_id=org.id,
                    external_patient_reference="EXT-PGUP-06F4",
                    status=PatientOrganizationStatus.ACTIVE,
                )
            )
            consent = PatientConsent(
                patient_id=pat.id,
                organization_id=org.id,
                purpose="clinical_review",
                status=ConsentStatus.GRANTED,
                granted_at=datetime.now(UTC) - timedelta(minutes=2),
                expires_at=datetime.now(UTC) + timedelta(days=7),
                recorded_by_user_id=pat_user.id,
                policy_version="v1.0",
            )
            db.add(consent)
            db.commit()
            doc_id, org_id, pat_id, consent_id = doc.id, org.id, pat.id, consent.id

        pdf_bytes = _make_text_pdf(["Hemoglobin: 14.1 g/dL"])
        barrier = threading.Barrier(2)
        outcomes: list[str] = []
        lock = threading.Lock()

        def _upload_worker(idx: int) -> None:
            with PgSession() as s:
                u = s.get(User, doc_id)
                assert u is not None
                auth_ctx = authorize_document_upload(
                    s,
                    current_user=u,
                    organization_id=org_id,
                    patient_id=pat_id,
                    purpose="clinical_review",
                )
                barrier.wait(timeout=10)
                try:
                    complete_document_upload(
                        s,
                        settings=settings,
                        authorized=auth_ctx,
                        current_user=u,
                        raw_filename=f"race_{idx}.pdf",
                        declared_content_type="application/pdf",
                        file_bytes=pdf_bytes,
                        document_category=DocumentCategory.LABORATORY_REPORT,
                        storage_backend=storage,
                    )
                    res = "uploaded"
                except AppError as exc:
                    res = f"err:{exc.error_code}"
                with lock:
                    outcomes.append(res)

        t1 = threading.Thread(target=_upload_worker, args=(1,))
        t2 = threading.Thread(target=_upload_worker, args=(2,))
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)

        assert sorted(outcomes) == ["err:organization_storage_quota_exceeded", "uploaded"], outcomes

        with PgSession() as db:
            docs = list(
                db.scalars(
                    select(MedicalDocument).where(MedicalDocument.organization_id == org_id)
                ).all()
            )
            assert len(docs) == 1
            # Verify no orphaned blob files exist in the vault directory!
            stored_files = [p for p in vault_dir.rglob("*") if p.is_file()]
            assert len(stored_files) == 1

            # Raise quota, authorize upload, then REVOKE consent pre-completion -> blocked, no blob.
            settings_more = Settings(
                ENVIRONMENT="test",
                DATABASE_URL=test_url,
                DOCUMENT_STORAGE_BACKEND="local_filesystem",
                DOCUMENT_STORAGE_DIR=str(vault_dir),
                DOCUMENT_ORG_MAX_COUNT=5,
                DOCUMENT_ORG_MAX_TOTAL_BYTES=500_000,
            )
            u = db.get(User, doc_id)
            assert u is not None
            pre_auth = authorize_document_upload(
                db,
                current_user=u,
                organization_id=org_id,
                patient_id=pat_id,
                purpose="clinical_review",
            )
            c_row = db.get(PatientConsent, consent_id)
            assert c_row is not None
            c_row.status = ConsentStatus.REVOKED
            c_row.revoked_at = datetime.now(UTC)
            db.commit()

            with pytest.raises(AppError) as rev_exc:
                complete_document_upload(
                    db,
                    settings=settings_more,
                    authorized=pre_auth,
                    current_user=u,
                    raw_filename="post_revoke.pdf",
                    declared_content_type="application/pdf",
                    file_bytes=pdf_bytes,
                    document_category=DocumentCategory.LABORATORY_REPORT,
                    storage_backend=storage,
                )
            assert rev_exc.value.error_code == "consent_required"
            assert len([p for p in vault_dir.rglob("*") if p.is_file()]) == 1
    finally:
        engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) "
                    "FROM pg_stat_activity WHERE datname = :db AND pid <> pg_backend_pid()"
                ),
                {"db": temp_db},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{temp_db}"'))
        admin_engine.dispose()


def test_ai_summary_inherited_legal_hold_retention_and_expiry_audit(
    ocr_env: dict,  # noqa: F811
) -> None:
    """AI summaries inherit source legal holds, block deletion, and wipe only on hold release."""
    seeded = _seed_verified_patient_panel(ocr_env)
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a: Organization = ocr_env["org_a"]
    patient: Patient = ocr_env["patient"]
    doc_token: str = ocr_env["doctor_token"]

    with SessionFactory() as db:
        tr = db.get(TestResult, seeded["hgb_1"])
        assert tr is not None
        rpt = db.get(LaboratoryReport, tr.report_id)
        assert rpt is not None
        src_doc = MedicalDocument(
            patient_id=patient.id,
            organization_id=org_a.id,
            uploaded_by_user_id=seeded["doctor_id"],
            document_category=DocumentCategory.LABORATORY_REPORT,
            document_status=DocumentStatus.ACTIVE,
            original_filename="source_panel.pdf",
            mime_type="application/pdf",
            file_size_bytes=512,
            sha256_checksum="a" * 64,
            object_storage_key=f"org_{org_a.id}/source_{uuid.uuid4()}.pdf",
            object_storage_bucket="test-bucket",
            retention_until=datetime.now(UTC) + timedelta(days=365),
        )
        db.add(src_doc)
        db.flush()
        rpt.document_id = src_doc.id
        db.commit()
        src_doc_id = src_doc.id

        admin, _ = _create_user_and_login(
            client,
            db,
            email="ai.hold.admin@example.org",
            full_name="AI Hold Admin",
            role=UserRole.ADMIN,
        )

    gen = client.post(
        f"/api/v1/ai-summaries/patients/{patient.id}",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={"purpose": "clinical_review"},
    )
    assert gen.status_code == status.HTTP_201_CREATED
    sum_id = uuid.UUID(gen.json()["id"])

    with SessionFactory() as db:
        ai_row = db.get(AiLabSummary, sum_id)
        assert ai_row is not None
        assert (ai_row.retention_expires_at - ai_row.generated_at) > timedelta(days=300)

        # Place legal hold on the patient's source MedicalDocument.
        admin = db.scalar(select(User).where(User.email == "ai.hold.admin@example.org"))
        assert admin is not None
        set_document_legal_hold(
            db,
            document_id=src_doc_id,
            legal_hold=True,
            reason="Preserve source & derived AI summary",
            current_user=admin,
        )

    # Deletion via DELETE endpoint is blocked while source legal hold is active.
    del_held = client.delete(
        f"/api/v1/ai-summaries/{sum_id}",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert del_held.status_code == status.HTTP_409_CONFLICT
    assert del_held.json()["error"]["code"] == "ai_summary_under_legal_hold"

    # Force summary past retention window and run cleanup while legal hold is active.
    with SessionFactory() as db:
        ai_row = db.get(AiLabSummary, sum_id)
        assert ai_row is not None
        ai_row.retention_expires_at = datetime.now(UTC) - timedelta(days=1)
        db.commit()

        settings = Settings(ENVIRONMENT="test")
        s1 = run_scheduled_retention_cleanup(db, settings=settings)
        assert s1.ai_summaries_skipped_legal_hold == 1
        assert s1.ai_payloads_wiped == 0

        db.expire_all()
        preserved = db.get(AiLabSummary, sum_id)
        assert preserved is not None
        assert preserved.summary_json is not None

    # Expired summary must STILL fail closed to API readers and log `ai_summary_access_denied`.
    exp_get = client.get(
        f"/api/v1/ai-summaries/{sum_id}",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert exp_get.status_code == status.HTTP_404_NOT_FOUND
    assert exp_get.json()["error"]["code"] == "ai_summary_unavailable"

    # Release legal hold -> retention cleanup wipes payload & records `ai_summary.retention_purged`.
    with SessionFactory() as db:
        admin = db.scalar(select(User).where(User.email == "ai.hold.admin@example.org"))
        assert admin is not None
        set_document_legal_hold(
            db,
            document_id=src_doc_id,
            legal_hold=False,
            reason=None,
            current_user=admin,
        )
        s2 = run_scheduled_retention_cleanup(db, settings=Settings(ENVIRONMENT="test"))
        assert s2.ai_payloads_wiped == 1
        assert s2.ai_summaries_skipped_legal_hold == 0

        db.expire_all()
        wiped = db.get(AiLabSummary, sum_id)
        assert wiped is not None
        assert wiped.summary_json is None
        assert wiped.deleted_at is not None
        audit_actions = set(db.scalars(select(AuditLog.action)).all())
        assert "ai_summary.retention_purged" in audit_actions
        assert "ai_summary_access_denied" in audit_actions


def test_mfa_enrollment_reauth_replay_and_session_absolute_lifetime_cap(
    ocr_env: dict,  # noqa: F811
) -> None:
    """Password reauth required when configured; same TOTP step blocked; sessions cap cleanly."""
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    strict_settings = Settings(
        ENVIRONMENT="test",
        AUTH_JWT_SECRET="strict-06f4-jwt-secret-32-chars-minimum",
        AUTH_MFA_ENCRYPTION_KEY="strict-06f4-mfa-key-32-chars-minimum",
        AUTH_MFA_ENCRYPTION_KEY_ID="k1",
        AUTH_MFA_REQUIRE_PASSWORD_ON_ENROLL=True,
        AUTH_REFRESH_TOKEN_EXPIRE_DAYS=7,
        AUTH_SESSION_ABSOLUTE_MAX_DAYS=10,
        RATE_LIMIT_ENABLED=False,
    )
    app = client.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_app_settings] = lambda: strict_settings

    with SessionFactory() as db:
        usr, _ = _create_user_and_login(
            client,
            db,
            email="strict.mfa.06f4@example.org",
            full_name="Strict MFA User",
            role=UserRole.DOCTOR,
        )
        stale_chal = MfaChallenge(
            user_id=usr.id,
            token_hash=hash_refresh_token("stale-chal-before-enroll-06f4"),
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
            max_attempts=5,
        )
        db.add(stale_chal)
        db.commit()
        stale_chal_id = stale_chal.id

    login_r = client.post(
        "/api/v1/auth/login",
        json={"email": "strict.mfa.06f4@example.org", "password": SYNTHETIC_PASSWORD},
    )
    assert login_r.status_code == status.HTTP_200_OK
    tok = login_r.json()["access_token"]
    csrf = login_r.json()["csrf_token"]

    # 1. Missing or wrong password fails closed on enrollment start when configured.
    no_pw = client.post("/api/v1/auth/mfa/enroll", headers={"Authorization": f"Bearer {tok}"})
    assert no_pw.status_code == status.HTTP_401_UNAUTHORIZED
    assert no_pw.json()["error"]["code"] == "reauthentication_failed"

    wrong_pw = client.post(
        "/api/v1/auth/mfa/enroll",
        headers={"Authorization": f"Bearer {tok}"},
        json={"current_password": "WrongPassword!999"},
    )
    assert wrong_pw.status_code == status.HTTP_401_UNAUTHORIZED

    ok_start = client.post(
        "/api/v1/auth/mfa/enroll",
        headers={"Authorization": f"Bearer {tok}"},
        json={"current_password": SYNTHETIC_PASSWORD},
    )
    assert ok_start.status_code == status.HTTP_200_OK
    secret = ok_start.json()["secret"]

    with SessionFactory() as db:
        stale_row = db.get(MfaChallenge, stale_chal_id)
        assert stale_row is not None
        assert stale_row.consumed_at is not None

    # 2. Confirm enrollment with current step; verify immediate replay in same step is blocked.
    step = int(time.time() // 30)
    code = compute_totp_code(secret, counter=step)
    conf_ok = client.post(
        "/api/v1/auth/mfa/enroll/confirm",
        headers={"Authorization": f"Bearer {tok}"},
        json={"code": code, "current_password": SYNTHETIC_PASSWORD},
    )
    assert conf_ok.status_code == status.HTTP_200_OK

    # Disable MFA with SAME step code must fail replay check!
    replay_disable = client.post(
        "/api/v1/auth/mfa/disable",
        headers={"Authorization": f"Bearer {tok}"},
        json={"current_password": SYNTHETIC_PASSWORD, "code": code},
    )
    assert replay_disable.status_code == status.HTTP_401_UNAUTHORIZED

    # 3. Absolute session lifetime cap: clamp refresh expiry & revoke past 10 days!
    login_sid = uuid.UUID(str(decode_access_token(tok, strict_settings)["sid"]))
    with SessionFactory() as db:
        sess = db.get(AuthSession, login_sid)
        assert sess is not None
        sess.created_at = datetime.now(UTC) - timedelta(days=9)
        sess.expires_at = datetime.now(UTC) + timedelta(days=6)
        db.commit()
        sess_id = sess.id

    rot = client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": csrf, "Origin": "http://localhost:3000"},
    )
    assert rot.status_code == status.HTTP_200_OK
    new_tok = rot.json()["access_token"]
    new_csrf = rot.json()["csrf_token"]

    with SessionFactory() as db:
        sess = db.get(AuthSession, sess_id)
        assert sess is not None
        # Must clamp to created_at + 10 days (~1 day remaining), NOT extend +7 days!
        exp = (
            sess.expires_at.replace(tzinfo=UTC)
            if sess.expires_at.tzinfo is None
            else sess.expires_at
        )
        crt = (
            sess.created_at.replace(tzinfo=UTC)
            if sess.created_at.tzinfo is None
            else sess.created_at
        )
        assert exp <= crt + timedelta(days=10, seconds=5)
        assert exp < datetime.now(UTC) + timedelta(days=2)

        # Push created_at past 10-day absolute cap -> both bearer token & refresh fail!
        sess.created_at = datetime.now(UTC) - timedelta(days=10, minutes=1)
        db.commit()

    me_expired = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_tok}"})
    assert me_expired.status_code == status.HTTP_401_UNAUTHORIZED

    rot_expired = client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": new_csrf, "Origin": "http://localhost:3000"},
    )
    assert rot_expired.status_code == status.HTTP_401_UNAUTHORIZED
    assert rot_expired.json()["error"]["code"] == "session_lifetime_exceeded"


def test_postgres_concurrent_refresh_rotation_and_replay_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent PostgreSQL refresh rotation serializes safely without double minting."""
    base_url = os.environ.get(
        "TEST_POSTGRES_URL",
        "postgresql+psycopg://labsense_user:change_me_local_dev_password@localhost:5452/labsense_db",
    )
    parsed = make_url(base_url)
    temp_db = f"labsense_pg_06f4_ref_{uuid.uuid4().hex[:8]}"
    admin_engine = create_engine(
        parsed, isolation_level="AUTOCOMMIT", connect_args={"connect_timeout": 2}
    )
    try:
        with admin_engine.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{temp_db}"'))
    except Exception as exc:
        admin_engine.dispose()
        if os.environ.get("TEST_POSTGRES_REQUIRED") == "1":
            raise
        pytest.skip(f"PostgreSQL unavailable: {exc}")

    test_url = parsed.set(database=temp_db).render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", test_url)
    get_settings.cache_clear()
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "alembic"))
    cfg.set_main_option("sqlalchemy.url", test_url)
    engine = create_engine(test_url, future=True)

    try:
        command.upgrade(cfg, "head")
        PgSession = sessionmaker(
            bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
        )
        settings = Settings(
            ENVIRONMENT="test",
            DATABASE_URL=test_url,
            AUTH_JWT_SECRET="pg-refresh-conc-secret-32-chars-min",
            AUTH_SESSION_ABSOLUTE_MAX_DAYS=30,
        )
        with PgSession() as db:
            u = User(
                email="pg.refresh@example.org",
                full_name="PG Refresh User",
                role=UserRole.PATIENT,
                password_hash=hash_password("RefreshRace!2026"),
                is_active=True,
                email_verified=True,
            )
            db.add(u)
            db.commit()
            issued = login_user(
                db,
                request=LoginRequest(email="pg.refresh@example.org", password="RefreshRace!2026"),
                settings=settings,
            )
            assert hasattr(issued, "refresh_token")
            raw_refresh = issued.refresh_token

        barrier = threading.Barrier(2)
        outcomes: list[str] = []
        lock = threading.Lock()

        def _refresh_worker() -> None:
            with PgSession() as s:
                barrier.wait(timeout=10)
                try:
                    refresh_session(s, raw_refresh, settings)
                    out = "rotated"
                except AppError as exc:
                    out = f"err:{exc.error_code}"
                with lock:
                    outcomes.append(out)

        t1 = threading.Thread(target=_refresh_worker)
        t2 = threading.Thread(target=_refresh_worker)
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)

        assert sorted(outcomes) == ["err:refresh_token_revoked", "rotated"], outcomes
    finally:
        engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) "
                    "FROM pg_stat_activity WHERE datname = :db AND pid <> pg_backend_pid()"
                ),
                {"db": temp_db},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{temp_db}"'))
        admin_engine.dispose()
