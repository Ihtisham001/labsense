"""Milestone 06F.3 release-gate adversarial, concurrency, retention, and fresh-install tests."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi import status
from fastapi.testclient import TestClient
from scripts.provision_db_runtime_role import (
    provision_runtime_role,
    resolve_runtime_password,
)
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_app_settings, get_db_session
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.core.security import hash_password, hash_refresh_token
from app.core.storage import LocalPrivateFilesystemStorage
from app.core.totp import compute_totp_code
from app.main import create_app
from app.models import (
    AuditLog,
    ConsentStatus,
    DocumentCategory,
    DocumentStatus,
    ExtractedLabCandidate,
    GeneratedReport,
    InvitationChannel,
    InvitationStatus,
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
    PatientInvitation,
    PatientOrganization,
    PatientOrganizationStatus,
    TestParameter,
    User,
    UserRole,
)
from app.repositories.document_repository import DocumentRepository
from app.schemas.invitation import PatientInvitationAcceptRequest, PatientInvitationRevokeRequest
from app.services.invitation_service import accept_patient_invitation, revoke_patient_invitation
from app.services.report_service import set_generated_report_legal_hold
from app.services.retention_service import run_scheduled_retention_cleanup, set_document_legal_hold
from app.services.security_auth_service import (
    confirm_mfa_enrollment,
    disable_mfa,
    start_mfa_enrollment,
)
from tests.test_ocr import (  # noqa: F401
    _create_user_and_login,
    _make_text_pdf,
    _upload_and_wait_ocr,
    ocr_env,
)


def test_cross_tenant_parameter_isolation_across_ocr_catalogue_and_analytics(
    ocr_env: dict,  # noqa: F811
) -> None:
    """Private Org A TestParameters must never be usable by Org B."""
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a: Organization = ocr_env["org_a"]
    org_b: Organization = ocr_env["org_b"]
    doctor_token: str = ocr_env["doctor_token"]
    other_doc_token: str = ocr_env["other_doc_token"]

    # Create a patient linked with Org B + consented in Org B so Org B has valid clinical scope.
    with SessionFactory() as db:
        doc_b = db.scalar(select(User).where(User.email == "ocr.other@example.org"))
        assert doc_b is not None
        org_b_param = TestParameter(
            organization_id=org_a.id,
            code="ORG_A_PRIV_IRON",
            name="Org A Private Ferritin Marker",
            category="Chemistry",
            category_slug="chemistry",
            standard_unit="ng/mL",
            value_type="numeric",
        )
        pat_b_user = User(
            email="pat.b.06f3@example.org",
            full_name="Synthetic Patient B",
            role=UserRole.PATIENT,
            password_hash=hash_password("StrongTestPass!2026"),
            is_active=True,
            email_verified=True,
        )
        db.add_all([org_b_param, pat_b_user])
        db.flush()
        pat_b = Patient(
            user_id=pat_b_user.id,
            mrn="MRN-06F3-ORGB",
            full_name="Synthetic Patient B",
            sex="female",
            is_synthetic=True,
        )
        db.add(pat_b)
        db.flush()
        db.add(
            PatientOrganization(
                patient_id=pat_b.id,
                organization_id=org_b.id,
                external_patient_reference="EXT-ORGB-06F3",
                status=PatientOrganizationStatus.ACTIVE,
            )
        )
        db.add(
            PatientConsent(
                patient_id=pat_b.id,
                organization_id=org_b.id,
                purpose="clinical_review",
                status=ConsentStatus.GRANTED,
                granted_at=datetime.now(UTC) - timedelta(minutes=5),
                expires_at=datetime.now(UTC) + timedelta(days=7),
                recorded_by_user_id=pat_b_user.id,
                policy_version="v1.0",
            )
        )
        db.commit()
        org_a_param_id = org_b_param.id
        pat_b_id = pat_b.id

    # Upload an Org B PDF document with an extractable line and run OCR.
    pdf_bytes = _make_text_pdf(["Hemoglobin: 13.5 g/dL (Ref: 12.0 - 16.0)"])
    doc_b_id, _ = _upload_and_wait_ocr(
        client,
        org_id=org_b.id,
        patient_id=pat_b_id,
        token=other_doc_token,
        filename="orgb_marker.pdf",
        content=pdf_bytes,
        mime_type="application/pdf",
    )
    cand_resp = client.get(
        f"/api/v1/documents/{doc_b_id}/extracted-results",
        headers={"Authorization": f"Bearer {other_doc_token}"},
    )
    assert cand_resp.status_code == status.HTTP_200_OK
    candidates = cand_resp.json()["items"]
    assert len(candidates) >= 1
    candidate_id = candidates[0]["id"]

    # 1. Org B clinician cannot map candidate onto Org A's private TestParameter.
    map_resp = client.post(
        f"/api/v1/extracted-results/{candidate_id}/mapping",
        headers={"Authorization": f"Bearer {other_doc_token}"},
        json={"action": "confirm", "parameter_id": str(org_a_param_id)},
    )
    assert map_resp.status_code == status.HTTP_403_FORBIDDEN
    assert map_resp.json()["error"]["code"] == "cross_tenant_access_denied"

    # 2. Even if an unreviewed candidate referenced Org A's parameter, approve refuses cross-tenant.
    with SessionFactory() as db:
        cand_row = db.get(ExtractedLabCandidate, uuid.UUID(candidate_id))
        assert cand_row is not None
        cand_row.mapped_parameter_id = org_a_param_id
        cand_row.mapping_status = "confirmed"
        db.commit()

    approve_resp = client.post(
        f"/api/v1/extracted-results/{candidate_id}/approve",
        headers={"Authorization": f"Bearer {other_doc_token}"},
        json={},
    )
    assert approve_resp.status_code == status.HTTP_403_FORBIDDEN
    assert approve_resp.json()["error"]["code"] == "cross_tenant_access_denied"

    # 3. Org B cannot create intervals, list conversions, preview conversions, or view analytics
    # using Org A's private TestParameter ID.
    org_b_headers = {
        "Authorization": f"Bearer {other_doc_token}",
        "X-Organization-Id": str(org_b.id),
    }
    iv_resp = client.post(
        "/api/v1/catalogue/reference-intervals",
        headers=org_b_headers,
        json={
            "parameter_id": str(org_a_param_id),
            "laboratory_name": "Org B Lab",
            "unit": "ng/mL",
            "reference_low": "15",
            "reference_high": "150",
        },
    )
    assert iv_resp.status_code == status.HTTP_403_FORBIDDEN
    assert iv_resp.json()["error"]["code"] == "cross_tenant_access_denied"

    iv_list_resp = client.get(
        f"/api/v1/catalogue/reference-intervals?parameter_id={org_a_param_id}",
        headers=org_b_headers,
    )
    assert iv_list_resp.status_code == status.HTTP_403_FORBIDDEN

    conv_list_resp = client.get(
        f"/api/v1/catalogue/conversion-rules?parameter_id={org_a_param_id}",
        headers=org_b_headers,
    )
    assert conv_list_resp.status_code == status.HTTP_403_FORBIDDEN

    conv_prev_resp = client.post(
        "/api/v1/catalogue/conversions/preview",
        headers=org_b_headers,
        json={
            "parameter_id": str(org_a_param_id),
            "numeric_value": "42",
            "from_unit": "ng/mL",
            "to_unit": "ng/mL",
        },
    )
    assert conv_prev_resp.status_code == status.HTTP_403_FORBIDDEN

    analytics_resp = client.get(
        f"/api/v1/analytics/patients/{pat_b_id}/biomarkers/{org_a_param_id}?purpose=clinical_review",
        headers=org_b_headers,
    )
    assert analytics_resp.status_code == status.HTTP_403_FORBIDDEN

    # Sanity check: Org A clinician CAN inspect Org A's private parameter cleanly.
    ok_resp = client.get(
        f"/api/v1/catalogue/tests/{org_a_param_id}",
        headers={
            "Authorization": f"Bearer {doctor_token}",
            "X-Organization-Id": str(org_a.id),
        },
    )
    assert ok_resp.status_code == status.HTTP_200_OK


def test_legal_hold_blocks_archive_and_purged_artifacts_reject_hold_and_release_quota(
    ocr_env: dict,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Legal holds must block archiving, purged blobs must free quota & block re-hold/re-delete."""
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a: Organization = ocr_env["org_a"]
    patient: Patient = ocr_env["patient"]
    doctor_token: str = ocr_env["doctor_token"]
    patient_token: str = ocr_env["patient_token"]

    settings = Settings(
        ENVIRONMENT="test",
        DOCUMENT_STORAGE_BACKEND="local_filesystem",
        DOCUMENT_STORAGE_DIR=str(tmp_path / "vault_06f3"),
        DOCUMENT_PHYSICAL_PURGE_ENABLED=True,
        GENERATED_REPORT_RETENTION_DAYS=30,
        RATE_LIMIT_ENABLED=False,
    )
    storage = LocalPrivateFilesystemStorage(
        root_dir=tmp_path / "vault_06f3",
        bucket="test-bucket",
    )
    app = client.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_app_settings] = lambda: settings

    pdf_bytes = _make_text_pdf(["Glucose: 92 mg/dL"])
    up_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {doctor_token}"},
        data={"document_category": "laboratory_report"},
        files={"file": ("hold_doc.pdf", pdf_bytes, "application/pdf")},
    )
    assert up_resp.status_code == status.HTTP_201_CREATED
    doc_id = uuid.UUID(up_resp.json()["id"])

    with SessionFactory() as db:
        admin, _ = _create_user_and_login(
            client,
            db,
            email="hold.admin.06f3@example.org",
            full_name="Hold Admin",
            role=UserRole.ADMIN,
        )
        set_document_legal_hold(
            db,
            document_id=doc_id,
            legal_hold=True,
            reason="Synthetic litigation preservation",
            current_user=admin,
        )

    # Active legal hold blocks archival deletion via API.
    arch_blocked = client.delete(
        f"/api/v1/documents/{doc_id}",
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert arch_blocked.status_code == status.HTTP_409_CONFLICT
    assert arch_blocked.json()["error"]["code"] == "document_under_legal_hold"

    # Release hold, archive, expire retention, and run retention cleanup.
    with SessionFactory() as db:
        admin = db.scalar(select(User).where(User.email == "hold.admin.06f3@example.org"))
        assert admin is not None
        set_document_legal_hold(
            db,
            document_id=doc_id,
            legal_hold=False,
            reason=None,
            current_user=admin,
        )
    arch_ok = client.delete(
        f"/api/v1/documents/{doc_id}",
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert arch_ok.status_code == status.HTTP_200_OK

    with SessionFactory() as db:
        doc_row = db.get(MedicalDocument, doc_id)
        assert doc_row is not None
        doc_row.retention_until = datetime.now(UTC) - timedelta(days=1)
        db.commit()

        summary = run_scheduled_retention_cleanup(db, settings=settings, storage_backend=storage)
        assert summary.documents_physically_purged == 1

        # Purged doc releases organization quota & disappears from normal listing.
        count, used_bytes = DocumentRepository(db).get_organization_storage_usage(org_a.id)
        assert count == 0
        assert used_bytes == 0
        listed = DocumentRepository(db).list_for_patient_in_organization(
            patient.id, org_a.id, include_archived=True
        )
        assert all(item.id != doc_id for item in listed)

        # Purged document cannot be placed on legal hold retroactively.
        admin = db.scalar(select(User).where(User.email == "hold.admin.06f3@example.org"))
        assert admin is not None
        with pytest.raises(AppError) as hold_purged_exc:
            set_document_legal_hold(
                db,
                document_id=doc_id,
                legal_hold=True,
                reason="Too late",
                current_user=admin,
            )
        assert hold_purged_exc.value.error_code == "document_already_purged"

        # GeneratedReport: once deleted/purged, cannot be placed on legal hold or re-deleted.
        created_rep = client.post(
            "/api/v1/reports/patients/me",
            headers={"Authorization": f"Bearer {patient_token}"},
            json={"title": "06F.3 Purge Check"},
        )
        assert created_rep.status_code == status.HTTP_201_CREATED
        rep_id = uuid.UUID(created_rep.json()["id"])
        del_ok = client.delete(
            f"/api/v1/reports/{rep_id}",
            headers={"Authorization": f"Bearer {patient_token}"},
        )
        assert del_ok.status_code == status.HTTP_200_OK
        assert del_ok.json()["storage_purge_status"] == "purged"

        with pytest.raises(AppError) as rep_hold_exc:
            set_generated_report_legal_hold(
                db,
                report_id=rep_id,
                legal_hold=True,
                reason="Too late",
                current_user=admin,
            )
        assert rep_hold_exc.value.error_code == "report_already_purged"

        del_again = client.delete(
            f"/api/v1/reports/{rep_id}",
            headers={"Authorization": f"Bearer {patient_token}"},
        )
        assert del_again.status_code == status.HTTP_409_CONFLICT
        assert del_again.json()["error"]["code"] == "report_already_purged"


def test_retention_cleanup_isolates_step4_and_step6_storage_failures(
    ocr_env: dict,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Transient storage deletion failure in Step 4 must not abort Step 7 report storage purge."""
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a: Organization = ocr_env["org_a"]
    patient: Patient = ocr_env["patient"]
    doctor: User = ocr_env["doctor"]
    patient_token: str = ocr_env["patient_token"]

    settings = Settings(
        ENVIRONMENT="test",
        DOCUMENT_STORAGE_BACKEND="local_filesystem",
        DOCUMENT_STORAGE_DIR=str(tmp_path / "vault_iso"),
        DOCUMENT_PHYSICAL_PURGE_ENABLED=True,
        RATE_LIMIT_ENABLED=False,
    )
    app = client.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_app_settings] = lambda: settings

    class FlakyStorage(LocalPrivateFilesystemStorage):
        def delete_object(self, *, object_key: str) -> None:
            if object_key.endswith(".faildoc"):
                raise RuntimeError("transient_doc_delete_error")
            super().delete_object(object_key=object_key)

    flaky = FlakyStorage(root_dir=tmp_path / "vault_iso", bucket="test-bucket")

    created_rep = client.post(
        "/api/v1/reports/patients/me",
        headers={"Authorization": f"Bearer {patient_token}"},
        json={"title": "Report Must Still Purge"},
    )
    assert created_rep.status_code == status.HTTP_201_CREATED
    rep_id = uuid.UUID(created_rep.json()["id"])

    with SessionFactory() as db:
        past = datetime.now(UTC) - timedelta(days=5)
        db.add(
            MedicalDocument(
                patient_id=patient.id,
                organization_id=org_a.id,
                uploaded_by_user_id=doctor.id,
                document_category=DocumentCategory.LABORATORY_REPORT,
                document_status=DocumentStatus.ARCHIVED,
                original_filename="flaky.pdf",
                mime_type="application/pdf",
                file_size_bytes=128,
                sha256_checksum="0" * 64,
                object_storage_key=f"org_{org_a.id}/flaky_{uuid.uuid4()}.faildoc",
                object_storage_bucket="test-bucket",
                retention_until=past,
            )
        )
        rep = db.get(GeneratedReport, rep_id)
        assert rep is not None
        rep_key = rep.object_storage_key
        rep.retention_expires_at = past
        db.commit()

        summary = run_scheduled_retention_cleanup(db, settings=settings, storage_backend=flaky)
        assert summary.documents_physically_purged == 1
        assert summary.reports_purged == 1

    with SessionFactory() as db:
        refreshed_rep = db.get(GeneratedReport, rep_id)
        assert refreshed_rep is not None
        assert refreshed_rep.storage_purge_status == "purged"
        assert not (tmp_path / "vault_iso" / rep_key).exists()


def test_mfa_enrollment_attempt_audit_count_corrupted_ciphertext_and_disable_clears_challenges(
    ocr_env: dict,  # noqa: F811
) -> None:
    """Enrollment lockout audits real attempts; bad ciphertext fails safely; disable revokes."""
    SessionFactory = ocr_env["session_factory"]
    settings = Settings(
        ENVIRONMENT="test",
        AUTH_MFA_ENCRYPTION_KEY="06f3-test-mfa-encryption-key-32-chars",
        AUTH_MFA_ENCRYPTION_KEY_ID="k1",
        AUTH_MFA_ENROLLMENT_MAX_ATTEMPTS=3,
    )

    with SessionFactory() as db:
        usr = User(
            email="mfa.06f3@example.org",
            full_name="MFA Edge User",
            role=UserRole.DOCTOR,
            password_hash=hash_password("MfaPass!2026"),
            is_active=True,
            email_verified=True,
        )
        db.add(usr)
        db.commit()
        db.refresh(usr)

        # 1. Exhaust max attempts and verify recorded AuditLog attempts count == 3 (not 0).
        start_mfa_enrollment(db, current_user=usr, settings=settings)
        for idx in range(3):
            with pytest.raises(AppError) as exc:
                confirm_mfa_enrollment(db, current_user=usr, code="000000", settings=settings)
            expected_code = "mfa_enrollment_attempts_exceeded" if idx == 2 else "invalid_mfa_code"
            assert exc.value.error_code == expected_code

        lock_audit = db.scalar(
            select(AuditLog)
            .where(AuditLog.actor_user_id == usr.id, AuditLog.action == "auth.mfa.enroll_locked")
            .order_by(AuditLog.occurred_at.desc())
        )
        assert lock_audit is not None
        assert lock_audit.metadata_json is not None
        assert lock_audit.metadata_json["attempts"] == 3

        # 2. Tampered pending secret raises structured 400 mfa_enrollment_corrupted instead of 500.
        start = start_mfa_enrollment(db, current_user=usr, settings=settings)
        db_user = db.get(User, usr.id)
        assert db_user is not None
        db_user.mfa_pending_secret_encrypted = "v1:k1:invalid-tampered-ciphertext"
        db.commit()
        with pytest.raises(AppError) as bad_ct:
            confirm_mfa_enrollment(db, current_user=usr, code="123456", settings=settings)
        assert bad_ct.value.status_code == status.HTTP_400_BAD_REQUEST
        assert bad_ct.value.error_code == "mfa_enrollment_corrupted"

        # 3. Complete enrollment, seed pending MfaChallenge, then disable -> challenge consumed.
        start = start_mfa_enrollment(db, current_user=usr, settings=settings)
        current_counter = int(datetime.now(UTC).timestamp() // 30)
        confirm_mfa_enrollment(
            db,
            current_user=usr,
            code=compute_totp_code(start.secret, counter=current_counter),
            settings=settings,
        )
        chal = MfaChallenge(
            user_id=usr.id,
            token_hash=hash_refresh_token("pending-challenge-token-06f3"),
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
            max_attempts=5,
        )
        db.add(chal)
        db.commit()
        chal_id = chal.id

        disable_mfa(
            db,
            current_user=usr,
            current_password="MfaPass!2026",
            code=compute_totp_code(start.secret, counter=current_counter + 1),
            settings=settings,
        )
        db.expire_all()
        db_chal = db.get(MfaChallenge, chal_id)
        assert db_chal is not None
        assert db_chal.consumed_at is not None


def test_postgres_concurrent_invitation_accept_versus_revoke_serializes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent accept vs revoke on real PostgreSQL must serialize cleanly via FOR UPDATE."""
    base_url = os.environ.get(
        "TEST_POSTGRES_URL",
        "postgresql+psycopg://labsense_user:change_me_local_dev_password@localhost:5452/labsense_db",
    )
    parsed = make_url(base_url)
    temp_db = f"labsense_pg_06f3_inv_{uuid.uuid4().hex[:8]}"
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
        raw_token = f"inv-race-{uuid.uuid4().hex}"
        raw_code = "AB12CD"
        settings = Settings(ENVIRONMENT="test", AUTH_REQUIRE_VERIFIED_EMAIL=True)

        with PgSession() as db:
            staff = User(
                email="inv.staff.06f3@example.org",
                full_name="Inv Staff",
                role=UserRole.DOCTOR,
                is_active=True,
                email_verified=True,
            )
            pat_user = User(
                email="inv.pat.06f3@example.org",
                full_name="Inv Patient",
                role=UserRole.PATIENT,
                is_active=True,
                email_verified=True,
            )
            org = Organization(
                name="Inv Race Clinic",
                organization_type=OrganizationType.CLINIC,
                registration_identifier="INV-RACE-06F3",
                status=OrganizationStatus.ACTIVE,
            )
            db.add_all([staff, pat_user, org])
            db.flush()
            db.add(
                OrganizationMembership(
                    user_id=staff.id,
                    organization_id=org.id,
                    role=OrganizationRole.ORG_ADMIN,
                    status=MembershipStatus.ACTIVE,
                )
            )
            pat = Patient(
                user_id=pat_user.id,
                mrn="MRN-INV-06F3",
                full_name="Inv Patient",
                is_synthetic=True,
            )
            db.add(pat)
            db.flush()
            inv = PatientInvitation(
                organization_id=org.id,
                invited_by_user_id=staff.id,
                token_hash=hash_refresh_token(raw_token),
                verification_code_hash=hash_refresh_token(raw_code),
                delivery_channel=InvitationChannel.EMAIL,
                invited_email=pat_user.email,
                external_patient_reference="EXT-RACE-06F3",
                status=InvitationStatus.PENDING,
                expires_at=datetime.now(UTC) + timedelta(days=3),
            )
            db.add(inv)
            db.commit()
            staff_id, pat_user_id, org_id, inv_id, pat_id = (
                staff.id,
                pat_user.id,
                org.id,
                inv.id,
                pat.id,
            )

        barrier = threading.Barrier(2)
        results: list[tuple[str, str]] = []
        lock = threading.Lock()

        def _accept() -> None:
            with PgSession() as s:
                u = s.get(User, pat_user_id)
                assert u is not None
                barrier.wait(timeout=10)
                try:
                    accept_patient_invitation(
                        s,
                        current_user=u,
                        request=PatientInvitationAcceptRequest(
                            invitation_token=raw_token,
                            verification_code=raw_code,
                            expected_organization_id=org_id,
                        ),
                        settings=settings,
                    )
                    outcome = "accepted"
                except AppError as exc:
                    outcome = f"err:{exc.error_code}"
                with lock:
                    results.append(("accept", outcome))

        def _revoke() -> None:
            with PgSession() as s:
                u = s.get(User, staff_id)
                assert u is not None
                barrier.wait(timeout=10)
                try:
                    revoke_patient_invitation(
                        s,
                        current_user=u,
                        invitation_id=inv_id,
                        request=PatientInvitationRevokeRequest(
                            revocation_reason="Concurrent race test"
                        ),
                        organization_id_header=org_id,
                    )
                    outcome = "revoked"
                except AppError as exc:
                    outcome = f"err:{exc.error_code}"
                with lock:
                    results.append(("revoke", outcome))

        t1 = threading.Thread(target=_accept)
        t2 = threading.Thread(target=_revoke)
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)

        outcome_map = dict(results)
        assert (
            (
                outcome_map["accept"] == "accepted"
                and outcome_map["revoke"] == "err:invitation_already_accepted"
            )
            or (
                outcome_map["revoke"] == "revoked"
                and outcome_map["accept"] == "err:invitation_revoked"
            )
        ), outcome_map

        with PgSession() as db:
            final_inv = db.get(PatientInvitation, inv_id)
            link = db.scalar(
                select(PatientOrganization).where(
                    PatientOrganization.patient_id == pat_id,
                    PatientOrganization.organization_id == org_id,
                )
            )
            assert final_inv is not None
            if outcome_map["revoke"] == "revoked":
                assert final_inv.status == InvitationStatus.REVOKED
                assert link is None
            else:
                assert final_inv.status == InvitationStatus.ACCEPTED
                assert link is not None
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


def test_postgres_fresh_install_restricted_runtime_role_app_boot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fresh empty DB + pre-provisioned runtime role must boot & run app without superuser."""
    base_url = os.environ.get(
        "TEST_POSTGRES_URL",
        "postgresql+psycopg://labsense_user:change_me_local_dev_password@localhost:5452/labsense_db",
    )
    parsed = make_url(base_url)
    temp_db = f"labsense_pg_06f3_boot_{uuid.uuid4().hex[:8]}"
    rt_role = f"labsense_rt_06f3_{uuid.uuid4().hex[:6]}"
    managed_pw = f"FreshGate06F3!{uuid.uuid4().hex[:12]}"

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

    # Test --password-env resolution strictly rejects placeholder unless allow_weak_dev_password.
    monkeypatch.setenv("CUSTOM_APP_DB_PW_06F3", "change_me_local_app_runtime_password")
    with pytest.raises(ValueError, match="placeholder"):
        resolve_runtime_password(
            password_env="CUSTOM_APP_DB_PW_06F3", allow_weak_dev_password=False
        )
    assert (
        resolve_runtime_password(
            password_env="CUSTOM_APP_DB_PW_06F3", allow_weak_dev_password=True
        )
        == "change_me_local_app_runtime_password"
    )

    admin_temp_url = parsed.set(database=temp_db).render_as_string(hide_password=False)
    runtime_url = (
        parsed.set(database=temp_db, username=rt_role, password=managed_pw).render_as_string(
            hide_password=False
        )
    )
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "alembic"))
    cfg.set_main_option("sqlalchemy.url", admin_temp_url)

    admin_temp_engine = create_engine(admin_temp_url, future=True)
    runtime_engine = create_engine(runtime_url, future=True)
    try:
        # 1. Pre-provision runtime role via CLI --password-env BEFORE running migrations 0001..0021.
        monkeypatch.setenv("TEST_ADMIN_URL_06F3", admin_temp_url)
        monkeypatch.setenv("TEST_RUNTIME_PW_06F3", managed_pw)
        script_path = (
            Path(__file__).resolve().parents[1] / "scripts" / "provision_db_runtime_role.py"
        )
        cli_proc = subprocess.run(
            [
                sys.executable,
                str(script_path),
                "--admin-url-env",
                "TEST_ADMIN_URL_06F3",
                "--runtime-role",
                rt_role,
                "--password-env",
                "TEST_RUNTIME_PW_06F3",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert '"status": "provisioned"' in cli_proc.stdout

        # 2. Run migrations 0001 -> 0021, seed catalogue, enforce table-level audit rule.
        monkeypatch.setenv("DATABASE_URL", admin_temp_url)
        get_settings.cache_clear()
        command.upgrade(cfg, "head")
        from app.core.test_catalogue_seed import ensure_catalogue_seeded

        AdminSession = sessionmaker(bind=admin_temp_engine, autocommit=False, autoflush=False)
        with AdminSession() as db:
            ensure_catalogue_seeded(db)
        provision_runtime_role(
            admin_database_url=admin_temp_url,
            runtime_role=rt_role,
            runtime_password=managed_pw,
        )

        # 3. Boot FastAPI connected strictly as restricted non-superuser runtime role.
        monkeypatch.setenv("DATABASE_URL", runtime_url)
        get_settings.cache_clear()
        monkeypatch.setattr("app.core.database.engine", runtime_engine)
        RuntimeSession = sessionmaker(bind=runtime_engine, autocommit=False, autoflush=False)
        app = create_app()
        runtime_settings = Settings(
            ENVIRONMENT="test",
            DATABASE_URL=runtime_url,
            RATE_LIMIT_ENABLED=False,
            RATE_LIMIT_BACKEND="local_memory",
            OCR_PROCESSING_BACKEND="local_thread_pool",
        )

        def _override_runtime_db():
            session = RuntimeSession()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db_session] = _override_runtime_db
        app.dependency_overrides[get_app_settings] = lambda: runtime_settings

        with TestClient(app) as client:
            ready_resp = client.get("/api/v1/system/ready")
            assert ready_resp.status_code == status.HTTP_200_OK, ready_resp.text
            assert ready_resp.json()["database"] == "connected"
            assert ready_resp.json()["migrations"] == "up_to_date"
            assert ready_resp.json()["alembic_revision"] == "0021_residual_security"

            sys_resp = client.get("/api/v1/system/info")
            assert sys_resp.status_code == status.HTTP_200_OK

            reg_resp = client.post(
                "/api/v1/auth/register",
                json={
                    "email": "boot.user.06f3@example.org",
                    "full_name": "Boot Runtime User",
                    "password": "RuntimeBootPass!2026",
                },
            )
            assert reg_resp.status_code == status.HTTP_201_CREATED, reg_resp.text

            login_resp = client.post(
                "/api/v1/auth/login",
                json={
                    "email": "boot.user.06f3@example.org",
                    "password": "RuntimeBootPass!2026",
                },
            )
            assert login_resp.status_code == status.HTTP_200_OK
            token = login_resp.json()["access_token"]

            cat_resp = client.get(
                "/api/v1/catalogue/tests",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert cat_resp.status_code == status.HTTP_200_OK
            assert cat_resp.json()["total"] >= 1

        # 4. Prove runtime role still cannot tamper with or truncate audit_logs.
        raw_runtime_dsn = runtime_url.replace("postgresql+psycopg://", "postgresql://")
        with psycopg.connect(raw_runtime_dsn) as app_conn:
            for bad_sql in (
                "UPDATE audit_logs SET outcome = 'forged'",
                "DELETE FROM audit_logs",
                "TRUNCATE TABLE audit_logs",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    app_conn.execute(bad_sql)
                app_conn.rollback()
    finally:
        runtime_engine.dispose()
        with admin_temp_engine.connect() as cleanup_conn:
            cleanup_conn.execute(text(f'REASSIGN OWNED BY "{rt_role}" TO CURRENT_USER'))
            cleanup_conn.execute(text(f'DROP OWNED BY "{rt_role}"'))
            cleanup_conn.commit()
        admin_temp_engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) "
                    "FROM pg_stat_activity WHERE datname = :db AND pid <> pg_backend_pid()"
                ),
                {"db": temp_db},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{temp_db}"'))
            conn.execute(text(f'DROP ROLE IF EXISTS "{rt_role}"'))
        admin_engine.dispose()
