"""Security, validation, multi-tenancy, consent, and audit tests for medical documents."""

import hashlib
import os
import stat
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.core.rate_limit import reset_rate_limiter
from app.core.security import hash_password
from app.core.storage import LocalPrivateFilesystemStorage, S3UnconfiguredStorage
from app.models import (
    AuditLog,
    ConsentStatus,
    DocumentCategory,
    DocumentStatus,
    MedicalDocument,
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

SYNTHETIC_PASSWORD = "SynthPassword123!"
PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _create_user_and_login(
    auth_client: TestClient,
    db_session: Session,
    *,
    email: str,
    full_name: str,
    role: UserRole,
) -> tuple[User, str]:
    user = User(
        email=email,
        full_name=full_name,
        role=role,
        password_hash=hash_password(SYNTHETIC_PASSWORD),
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    resp = auth_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": SYNTHETIC_PASSWORD},
    )
    assert resp.status_code == status.HTTP_200_OK
    return user, resp.json()["access_token"]


def _seed_org_and_consented_patient(db_session: Session, auth_client: TestClient) -> dict:
    """Create two organizations, roles, a linked consented patient, and a second patient."""
    doctor_user, doctor_token = _create_user_and_login(
        auth_client,
        db_session,
        email="doc.alpha@example.org",
        full_name="Dr. Alpha Synthetic",
        role=UserRole.DOCTOR,
    )
    lab_user, lab_token = _create_user_and_login(
        auth_client,
        db_session,
        email="lab.alpha@example.org",
        full_name="Lab Tech Alpha",
        role=UserRole.LABORATORY_STAFF,
    )
    viewer_user, viewer_token = _create_user_and_login(
        auth_client,
        db_session,
        email="viewer.alpha@example.org",
        full_name="Viewer Alpha",
        role=UserRole.DOCTOR,
    )
    other_org_doctor, other_org_token = _create_user_and_login(
        auth_client,
        db_session,
        email="doc.beta@example.org",
        full_name="Dr. Beta OtherTenant",
        role=UserRole.DOCTOR,
    )
    patient_user, patient_token = _create_user_and_login(
        auth_client,
        db_session,
        email="patient.one@example.org",
        full_name="Synthetic Patient One",
        role=UserRole.PATIENT,
    )
    other_patient_user, other_patient_token = _create_user_and_login(
        auth_client,
        db_session,
        email="patient.two@example.org",
        full_name="Synthetic Patient Two",
        role=UserRole.PATIENT,
    )

    org_a = Organization(
        name="Alpha Synthetic Diagnostics",
        organization_type=OrganizationType.DIAGNOSTIC_LAB,
        status=OrganizationStatus.ACTIVE,
    )
    org_b = Organization(
        name="Beta Synthetic Clinic",
        organization_type=OrganizationType.CLINIC,
        status=OrganizationStatus.ACTIVE,
    )
    db_session.add_all([org_a, org_b])
    db_session.flush()

    db_session.add_all(
        [
            OrganizationMembership(
                user_id=doctor_user.id,
                organization_id=org_a.id,
                role=OrganizationRole.DOCTOR,
                status=MembershipStatus.ACTIVE,
            ),
            OrganizationMembership(
                user_id=lab_user.id,
                organization_id=org_a.id,
                role=OrganizationRole.LABORATORY_STAFF,
                status=MembershipStatus.ACTIVE,
            ),
            OrganizationMembership(
                user_id=viewer_user.id,
                organization_id=org_a.id,
                role=OrganizationRole.VIEWER,
                status=MembershipStatus.ACTIVE,
            ),
            OrganizationMembership(
                user_id=other_org_doctor.id,
                organization_id=org_b.id,
                role=OrganizationRole.DOCTOR,
                status=MembershipStatus.ACTIVE,
            ),
        ]
    )

    patient_one = Patient(
        user_id=patient_user.id,
        mrn="LS-PAT-DOC001",
        full_name="Synthetic Patient One",
        email="patient.one@example.org",
        is_synthetic=True,
    )
    patient_unlinked = Patient(
        user_id=other_patient_user.id,
        mrn="LS-PAT-DOC002",
        full_name="Synthetic Patient Two",
        email="patient.two@example.org",
        is_synthetic=True,
    )
    db_session.add_all([patient_one, patient_unlinked])
    db_session.flush()

    db_session.add(
        PatientOrganization(
            patient_id=patient_one.id,
            organization_id=org_a.id,
            external_patient_reference="ALPHA-001",
            status=PatientOrganizationStatus.ACTIVE,
        )
    )
    consent = PatientConsent(
        patient_id=patient_one.id,
        organization_id=org_a.id,
        purpose="clinical_review",
        status=ConsentStatus.GRANTED,
        granted_at=datetime.now(UTC) - timedelta(minutes=5),
        expires_at=datetime.now(UTC) + timedelta(days=30),
        recorded_by_user_id=patient_user.id,
        policy_version="v1.0",
    )
    db_session.add(consent)
    db_session.commit()

    return {
        "org_a": org_a,
        "org_b": org_b,
        "doctor_user": doctor_user,
        "doctor_token": doctor_token,
        "lab_token": lab_token,
        "viewer_token": viewer_token,
        "other_org_token": other_org_token,
        "patient_one": patient_one,
        "patient_token": patient_token,
        "patient_unlinked": patient_unlinked,
        "other_patient_token": other_patient_token,
        "consent": consent,
    }


@pytest.mark.parametrize(
    ("category", "filename", "mime_type", "payload"),
    [
        (DocumentCategory.LABORATORY_REPORT.value, "cbc_panel.pdf", "application/pdf", PDF_BYTES),
        (DocumentCategory.BLOOD_TEST_REPORT.value, "lipid_scan.jpg", "image/jpeg", JPEG_BYTES),
        (DocumentCategory.RADIOLOGY_REPORT.value, "chest_xray.png", "image/png", PNG_BYTES),
        (DocumentCategory.PRESCRIPTION.value, "rx_note.pdf", "application/pdf", PDF_BYTES),
        (DocumentCategory.DISCHARGE_SUMMARY.value, "discharge.pdf", "application/pdf", PDF_BYTES),
        (DocumentCategory.MEDICAL_HISTORY.value, "history.jpeg", "image/jpeg", JPEG_BYTES),
        (DocumentCategory.OTHER.value, "referral.png", "image/png", PNG_BYTES),
    ],
)
def test_authorized_upload_list_metadata_download_and_private_storage(
    auth_client: TestClient,
    db_session: Session,
    category: str,
    filename: str,
    mime_type: str,
    payload: bytes,
) -> None:
    env = _seed_org_and_consented_patient(db_session, auth_client)
    org_a = env["org_a"]
    patient = env["patient_one"]

    upload_resp = auth_client.post(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {env['lab_token']}"},
        data={
            "document_category": category,
            "description": "Synthetic verification upload",
            "document_date": "2026-12-01",
        },
        files={"file": (filename, payload, mime_type)},
    )
    assert upload_resp.status_code == status.HTTP_201_CREATED
    doc = upload_resp.json()

    expected_sha256 = hashlib.sha256(payload).hexdigest()
    assert doc["patient_id"] == str(patient.id)
    assert doc["organization_id"] == str(org_a.id)
    assert doc["document_category"] == category
    assert doc["document_status"] == DocumentStatus.ACTIVE.value
    assert doc["mime_type"] == mime_type
    assert doc["file_size_bytes"] == len(payload)
    assert doc["sha256_checksum"] == expected_sha256
    assert "object_storage_key" not in doc
    assert "object_storage_bucket" not in doc
    assert "storage_provider" not in doc

    # Inspect storage directly to confirm private key hygiene and restrictive permissions.
    db_doc = db_session.scalar(
        select(MedicalDocument).where(MedicalDocument.id == uuid.UUID(doc["id"]))
    )
    assert db_doc is not None
    assert filename not in db_doc.object_storage_key
    storage_root = Path(get_settings().document_storage_dir).resolve()
    stored_path = (storage_root / db_doc.object_storage_key).resolve()
    assert stored_path.is_file()
    assert stored_path.read_bytes() == payload
    assert stat.S_IMODE(stored_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(storage_root.stat().st_mode) == 0o700

    # List patient documents scoped to Org A.
    list_resp = auth_client.get(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {env['doctor_token']}"},
    )
    assert list_resp.status_code == status.HTTP_200_OK
    listed = list_resp.json()
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == doc["id"]
    assert "object_storage_key" not in listed["items"][0]

    # Single-document metadata lookup with Org header.
    meta_resp = auth_client.get(
        f"/api/v1/documents/{doc['id']}",
        headers={
            "Authorization": f"Bearer {env['doctor_token']}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert meta_resp.status_code == status.HTTP_200_OK
    assert meta_resp.json()["sha256_checksum"] == expected_sha256

    # Stream download and verify security headers & exact bytes.
    dl_resp = auth_client.get(
        f"/api/v1/documents/{doc['id']}/download",
        headers={
            "Authorization": f"Bearer {env['doctor_token']}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert dl_resp.status_code == status.HTTP_200_OK
    assert dl_resp.content == payload
    assert dl_resp.headers["content-type"].startswith(mime_type)
    assert dl_resp.headers["x-content-type-options"] == "nosniff"
    assert dl_resp.headers["cache-control"] == "no-store, private, max-age=0"
    assert dl_resp.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert dl_resp.headers["content-disposition"].startswith("attachment; filename=")

    actions = set(
        db_session.scalars(
            select(AuditLog.action).where(AuditLog.resource_id == doc["id"])
        ).all()
    )
    assert {"document_uploaded", "document_viewed", "document_downloaded"}.issubset(actions)


def test_file_validation_rejects_spoofed_executable_markup_empty_mismatch_and_oversize(
    auth_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _seed_org_and_consented_patient(db_session, auth_client)
    url = f"/api/v1/organizations/{env['org_a'].id}/patients/{env['patient_one'].id}/documents"
    headers = {"Authorization": f"Bearer {env['doctor_token']}"}

    # 1. PE executable disguised with .pdf filename & MIME.
    exe_resp = auth_client.post(
        url,
        headers=headers,
        data={"document_category": "laboratory_report"},
        files={"file": ("malware.pdf", b"MZ\x90\x00\x03\x00\x00\x00binary", "application/pdf")},
    )
    assert exe_resp.status_code == status.HTTP_400_BAD_REQUEST
    assert exe_resp.json()["error"]["code"] == "dangerous_file_rejected"

    # 2. SVG/HTML payload disguised as PNG.
    svg_resp = auth_client.post(
        url,
        headers=headers,
        data={"document_category": "radiology_report"},
        files={"file": ("xss.png", b"<svg onload=alert(1)></svg>", "image/png")},
    )
    assert svg_resp.status_code == status.HTTP_400_BAD_REQUEST
    assert svg_resp.json()["error"]["code"] == "dangerous_file_rejected"

    # 3. Magic bytes are JPEG while extension & declared MIME claim PDF.
    mismatch_resp = auth_client.post(
        url,
        headers=headers,
        data={"document_category": "laboratory_report"},
        files={"file": ("fake.pdf", JPEG_BYTES, "application/pdf")},
    )
    assert mismatch_resp.status_code == status.HTTP_400_BAD_REQUEST
    assert mismatch_resp.json()["error"]["code"] == "file_extension_mismatch"

    # 4. Empty file rejected.
    empty_resp = auth_client.post(
        url,
        headers=headers,
        data={"document_category": "other"},
        files={"file": ("empty.pdf", b"", "application/pdf")},
    )
    assert empty_resp.status_code == status.HTTP_400_BAD_REQUEST
    assert empty_resp.json()["error"]["code"] == "empty_file_rejected"

    # 5. Oversize file rejected with HTTP 413 cleanly.
    monkeypatch.setenv("DOCUMENT_MAX_FILE_SIZE_BYTES", "1024")
    get_settings.cache_clear()
    big_pdf = b"%PDF-1.4\n" + (b"0" * 1500)
    big_resp = auth_client.post(
        url,
        headers=headers,
        data={"document_category": "laboratory_report"},
        files={"file": ("oversize.pdf", big_pdf, "application/pdf")},
    )
    assert big_resp.status_code == status.HTTP_413_CONTENT_TOO_LARGE
    assert big_resp.json()["error"]["code"] == "file_too_large"

    rejected_logs = db_session.scalars(
        select(AuditLog).where(AuditLog.action == "document_upload_rejected")
    ).all()
    assert len(rejected_logs) == 5
    assert db_session.scalars(select(MedicalDocument)).all() == []


def test_tenant_isolation_rbac_consent_revocation_and_uniform_403_enumeration_guard(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    env = _seed_org_and_consented_patient(db_session, auth_client)
    org_a = env["org_a"]
    org_b = env["org_b"]
    patient = env["patient_one"]

    # Unauthenticated fails closed with 401.
    unauth = auth_client.get(f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents")
    assert unauth.status_code == status.HTTP_401_UNAUTHORIZED

    # VIEWER role in Org A cannot upload or list.
    viewer_upload = auth_client.post(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {env['viewer_token']}"},
        data={"document_category": "laboratory_report"},
        files={"file": ("viewer.pdf", PDF_BYTES, "application/pdf")},
    )
    assert viewer_upload.status_code == status.HTTP_403_FORBIDDEN

    viewer_list = auth_client.get(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {env['viewer_token']}"},
    )
    assert viewer_list.status_code == status.HTTP_403_FORBIDDEN

    # Unlinked patient fails closed even for Org A doctor.
    unlinked_upload = auth_client.post(
        f"/api/v1/organizations/{org_a.id}/patients/{env['patient_unlinked'].id}/documents",
        headers={"Authorization": f"Bearer {env['doctor_token']}"},
        data={"document_category": "laboratory_report"},
        files={"file": ("unlinked.pdf", PDF_BYTES, "application/pdf")},
    )
    assert unlinked_upload.status_code == status.HTTP_403_FORBIDDEN

    # Upload one legitimate document inside Org A.
    upload_resp = auth_client.post(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {env['doctor_token']}"},
        data={"document_category": "blood_test_report"},
        files={"file": ("cbc.pdf", PDF_BYTES, "application/pdf")},
    )
    assert upload_resp.status_code == status.HTTP_201_CREATED
    doc_id = upload_resp.json()["id"]

    # Org B doctor cannot upload, list, view metadata, download, or archive Org A's document.
    assert (
        auth_client.post(
            f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
            headers={"Authorization": f"Bearer {env['other_org_token']}"},
            data={"document_category": "laboratory_report"},
            files={"file": ("cross.pdf", PDF_BYTES, "application/pdf")},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        auth_client.get(
            f"/api/v1/documents/{doc_id}",
            headers={"Authorization": f"Bearer {env['other_org_token']}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        auth_client.get(
            f"/api/v1/documents/{doc_id}/download",
            headers={"Authorization": f"Bearer {env['other_org_token']}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        auth_client.delete(
            f"/api/v1/documents/{doc_id}",
            headers={"Authorization": f"Bearer {env['other_org_token']}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    # Mismatched X-Organization-ID header from Org A doctor fails cross-tenant check.
    mismatch_header = auth_client.get(
        f"/api/v1/documents/{doc_id}",
        headers={
            "Authorization": f"Bearer {env['doctor_token']}",
            "X-Organization-ID": str(org_b.id),
        },
    )
    assert mismatch_header.status_code == status.HTTP_403_FORBIDDEN

    # Guessed unknown document UUID returns uniform 403 (never 404).
    unknown_id = uuid.uuid4()
    for method, suffix in (("GET", ""), ("GET", "/preview"), ("GET", "/download"), ("DELETE", "")):
        resp = auth_client.request(
            method,
            f"/api/v1/documents/{unknown_id}{suffix}",
            headers={"Authorization": f"Bearer {env['other_org_token']}"},
        )
        assert resp.status_code == status.HTTP_403_FORBIDDEN

    # Patient revokes consent; Org A clinical staff access immediately stops.
    revoke_resp = auth_client.post(
        f"/api/v1/consents/{env['consent'].id}/revoke",
        headers={"Authorization": f"Bearer {env['patient_token']}"},
        json={"revocation_reason": "Switching providers"},
    )
    assert revoke_resp.status_code == status.HTTP_200_OK

    for method, target in (
        ("GET", f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents"),
        ("GET", f"/api/v1/documents/{doc_id}"),
        ("GET", f"/api/v1/documents/{doc_id}/preview"),
        ("GET", f"/api/v1/documents/{doc_id}/download"),
        ("DELETE", f"/api/v1/documents/{doc_id}"),
    ):
        denied = auth_client.request(
            method,
            target,
            headers={"Authorization": f"Bearer {env['doctor_token']}"},
        )
        assert denied.status_code == status.HTTP_403_FORBIDDEN

    denied_logs = db_session.scalars(
        select(AuditLog).where(AuditLog.action == "document_access_denied")
    ).all()
    assert len(denied_logs) >= 12

    # Owning patient still retains view & download access to their own document.
    self_list = auth_client.get(
        "/api/v1/patients/me/documents",
        headers={"Authorization": f"Bearer {env['patient_token']}"},
    )
    assert self_list.status_code == status.HTTP_200_OK
    assert self_list.json()["total"] == 1

    self_dl = auth_client.get(
        f"/api/v1/documents/{doc_id}/download",
        headers={"Authorization": f"Bearer {env['patient_token']}"},
    )
    assert self_dl.status_code == status.HTTP_200_OK
    assert self_dl.content == PDF_BYTES

    # Unrelated patient is denied with 403.
    other_patient_dl = auth_client.get(
        f"/api/v1/documents/{doc_id}/download",
        headers={"Authorization": f"Bearer {env['other_patient_token']}"},
    )
    assert other_patient_dl.status_code == status.HTTP_403_FORBIDDEN


def test_soft_delete_archival_preserves_audit_trail_and_storage_guards(
    auth_client: TestClient,
    db_session: Session,
    tmp_path: Path,
) -> None:
    env = _seed_org_and_consented_patient(db_session, auth_client)
    org_a = env["org_a"]
    patient = env["patient_one"]

    upload_resp = auth_client.post(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {env['doctor_token']}"},
        data={"document_category": "prescription"},
        files={"file": ("rx.png", PNG_BYTES, "image/png")},
    )
    assert upload_resp.status_code == status.HTTP_201_CREATED
    doc_id = upload_resp.json()["id"]

    # Archive document as authorized doctor.
    archive_resp = auth_client.request(
        "DELETE",
        f"/api/v1/documents/{doc_id}",
        headers={"Authorization": f"Bearer {env['doctor_token']}"},
        json={"archive_reason": "Superseded by corrected copy"},
    )
    assert archive_resp.status_code == status.HTTP_200_OK
    archived = archive_resp.json()
    assert archived["document_status"] == DocumentStatus.ARCHIVED.value
    assert archived["archive_reason"] == "Superseded by corrected copy"

    # Second archive fails cleanly with 409.
    repeat_archive = auth_client.delete(
        f"/api/v1/documents/{doc_id}",
        headers={"Authorization": f"Bearer {env['doctor_token']}"},
    )
    assert repeat_archive.status_code == status.HTTP_409_CONFLICT

    # Excluded from default active listing, visible with include_archived=true.
    active_list = auth_client.get(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {env['doctor_token']}"},
    )
    assert active_list.status_code == status.HTTP_200_OK
    assert active_list.json()["total"] == 0

    full_list = auth_client.get(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents?include_archived=true",
        headers={"Authorization": f"Bearer {env['doctor_token']}"},
    )
    assert full_list.status_code == status.HTTP_200_OK
    assert full_list.json()["total"] == 1
    assert full_list.json()["items"][0]["document_status"] == DocumentStatus.ARCHIVED.value

    # Downloads of archived document are blocked.
    dl_archived = auth_client.get(
        f"/api/v1/documents/{doc_id}/download",
        headers={"Authorization": f"Bearer {env['doctor_token']}"},
    )
    assert dl_archived.status_code == status.HTTP_404_NOT_FOUND

    # Audit logs are retained intact.
    audit_actions = db_session.scalars(
        select(AuditLog.action).where(AuditLog.resource_id == doc_id)
    ).all()
    assert "document_uploaded" in audit_actions
    assert "document_archived" in audit_actions

    # Verify path traversal guard & fail-closed S3/production settings directly.
    storage = LocalPrivateFilesystemStorage(root_dir=tmp_path / "vault", bucket="test-bucket")
    for bad_key in ("../etc/passwd", "/etc/passwd", "org_1/../../secret", "bad\\key"):
        with pytest.raises(AppError):
            storage._resolve_safe_path(bad_key)

    s3_stub = S3UnconfiguredStorage()
    with pytest.raises(AppError) as exc_info:
        s3_stub.put_bytes(
            organization_id=org_a.id,
            patient_id=patient.id,
            document_id=uuid.uuid4(),
            extension=".pdf",
            data=PDF_BYTES,
        )
    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE

    staging_settings = Settings(
        environment="staging",
        auth_jwt_secret="x" * 40,
        cors_origins=["https://app.labsense.example"],
    )
    assert staging_settings.effective_document_storage_backend == "s3_unconfigured"

    with pytest.raises(ValueError, match="Ephemeral /tmp document storage"):
        Settings(
            environment="staging",
            auth_jwt_secret="x" * 40,
            cors_origins=["https://app.labsense.example"],
            document_storage_backend="local_filesystem",
            document_storage_dir="/tmp/unsafe",
        )
    os.chmod(tmp_path / "vault", 0o700)


def test_sandboxed_preview_headers_authorization_and_audit_completeness(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    env = _seed_org_and_consented_patient(db_session, auth_client)
    org_a = env["org_a"]
    patient = env["patient_one"]

    upload_resp = auth_client.post(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {env['doctor_token']}"},
        data={"document_category": "laboratory_report"},
        files={"file": ("panel_preview.pdf", PDF_BYTES, "application/pdf")},
    )
    assert upload_resp.status_code == status.HTTP_201_CREATED
    doc_id = upload_resp.json()["id"]

    # Unauthorized callers cannot preview.
    assert auth_client.get(f"/api/v1/documents/{doc_id}/preview").status_code == 401
    assert (
        auth_client.get(
            f"/api/v1/documents/{doc_id}/preview",
            headers={"Authorization": f"Bearer {env['other_org_token']}"},
        ).status_code
        == 403
    )
    assert (
        auth_client.get(
            f"/api/v1/documents/{doc_id}/preview",
            headers={"Authorization": f"Bearer {env['viewer_token']}"},
        ).status_code
        == 403
    )

    # Authorized preview enforces strict sandbox CSP, X-Frame-Options DENY, and nosniff.
    preview_resp = auth_client.get(
        f"/api/v1/documents/{doc_id}/preview",
        headers={"Authorization": f"Bearer {env['doctor_token']}"},
    )
    assert preview_resp.status_code == status.HTTP_200_OK
    assert preview_resp.content == PDF_BYTES
    assert preview_resp.headers["x-content-type-options"] == "nosniff"
    assert preview_resp.headers["x-frame-options"] == "DENY"
    assert preview_resp.headers["cross-origin-resource-policy"] == "same-origin"
    assert preview_resp.headers["cache-control"] == "no-store, private, max-age=0"
    csp = preview_resp.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "sandbox" in csp
    assert "script-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp

    # Ensure all 6 milestone audit event types are recorded with sanitized metadata.
    assert (
        auth_client.post(
            f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
            headers={"Authorization": f"Bearer {env['doctor_token']}"},
            data={"document_category": "laboratory_report"},
            files={"file": ("secret_patient_name.pdf", b"MZ\x00exe", "application/pdf")},
        ).status_code
        == status.HTTP_400_BAD_REQUEST
    )
    assert (
        auth_client.get(
            f"/api/v1/documents/{doc_id}/download",
            headers={"Authorization": f"Bearer {env['doctor_token']}"},
        ).status_code
        == status.HTTP_200_OK
    )
    assert (
        auth_client.delete(
            f"/api/v1/documents/{doc_id}",
            headers={"Authorization": f"Bearer {env['doctor_token']}"},
        ).status_code
        == status.HTTP_200_OK
    )

    all_logs = db_session.scalars(select(AuditLog)).all()
    recorded_actions = {entry.action for entry in all_logs}
    assert {
        "document_uploaded",
        "document_viewed",
        "document_downloaded",
        "document_archived",
        "document_upload_rejected",
        "document_access_denied",
    }.issubset(recorded_actions)
    for entry in all_logs:
        assert entry.occurred_at is not None
        assert entry.actor_user_id is not None
        serialized_meta = str(entry.metadata_json or {})
        assert "secret_patient_name.pdf" not in serialized_meta
        assert "%PDF-" not in serialized_meta


def test_storage_and_database_partial_failures_and_interrupted_upload_cleanup(
    auth_client: TestClient,
    db_session: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.document_service import (
        archive_document,
        authorize_document_upload,
        complete_document_upload,
    )

    env = _seed_org_and_consented_patient(db_session, auth_client)
    org_a = env["org_a"]
    patient = env["patient_one"]
    doctor = env["doctor_user"]

    # Seed one valid document that must remain untouched across later failures.
    seed_resp = auth_client.post(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {env['doctor_token']}"},
        data={"document_category": "laboratory_report"},
        files={"file": ("valid_existing.pdf", PDF_BYTES, "application/pdf")},
    )
    assert seed_resp.status_code == status.HTTP_201_CREATED
    existing_doc_id = uuid.UUID(seed_resp.json()["id"])

    authorized = authorize_document_upload(
        db_session,
        current_user=doctor,
        organization_id=org_a.id,
        patient_id=patient.id,
    )
    vault = LocalPrivateFilesystemStorage(root_dir=tmp_path / "fail_vault", bucket="b")

    # 1. File storage succeeds, DB commit fails -> newly written blob cleaned up cleanly.
    def _boom_commit() -> None:
        raise RuntimeError("Simulated DB commit failure")

    monkeypatch.setattr(db_session, "commit", _boom_commit)
    with pytest.raises(AppError, match="Unable to save medical document metadata"):
        complete_document_upload(
            db_session,
            settings=get_settings(),
            authorized=authorized,
            current_user=doctor,
            raw_filename="orphan_test.pdf",
            declared_content_type="application/pdf",
            file_bytes=PDF_BYTES,
            document_category=DocumentCategory.LABORATORY_REPORT,
            storage_backend=vault,
        )
    monkeypatch.undo()
    assert list((tmp_path / "fail_vault").rglob("*.pdf")) == []

    # 2. Storage write fails with OSError -> DB rolled back cleanly with zero new rows.
    class FailingWriteStorage(LocalPrivateFilesystemStorage):
        def put_bytes(self, **kwargs):  # type: ignore[override]
            raise OSError("Simulated disk full")

    failing_writer = FailingWriteStorage(root_dir=tmp_path / "fail_vault", bucket="b")
    with pytest.raises(AppError) as write_exc:
        complete_document_upload(
            db_session,
            settings=get_settings(),
            authorized=authorized,
            current_user=doctor,
            raw_filename="disk_full.pdf",
            declared_content_type="application/pdf",
            file_bytes=PDF_BYTES,
            document_category=DocumentCategory.LABORATORY_REPORT,
            storage_backend=failing_writer,
        )
    assert write_exc.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert len(db_session.scalars(select(MedicalDocument)).all()) == 1

    # 3. Interrupted upload inside put_bytes cleans up any .tmp_* partial file.
    with pytest.raises(RuntimeError, match="Simulated mid-write interrupt"):
        orig_replace = os.replace

        def _interrupt_replace(src, dst):  # type: ignore[no-untyped-def]
            raise RuntimeError("Simulated mid-write interrupt")

        monkeypatch.setattr(os, "replace", _interrupt_replace)
        try:
            vault.put_bytes(
                organization_id=org_a.id,
                patient_id=patient.id,
                document_id=uuid.uuid4(),
                extension=".pdf",
                data=PDF_BYTES,
            )
        finally:
            monkeypatch.setattr(os, "replace", orig_replace)
    assert list((tmp_path / "fail_vault").rglob(".tmp_*")) == []

    # 4. Archival succeeds in DB even if storage archival hook fails; DB record & audit intact.
    class FailingArchiveStorage(LocalPrivateFilesystemStorage):
        def mark_archived(self, *, object_key: str) -> None:
            raise OSError("Simulated storage chmod error")

    arch_result = archive_document(
        db_session,
        settings=get_settings(),
        current_user=doctor,
        document_id=existing_doc_id,
        archive_reason="Partial storage failure tolerance check",
        storage_backend=FailingArchiveStorage(
            root_dir=get_settings().document_storage_dir, bucket="b"
        ),
    )
    assert arch_result.document_status == DocumentStatus.ARCHIVED

    # 5. Missing stored blob on disk returns clean 404 without deleting DB metadata.
    existing_doc = db_session.scalar(
        select(MedicalDocument).where(MedicalDocument.id == existing_doc_id)
    )
    assert existing_doc is not None
    existing_doc.document_status = DocumentStatus.ACTIVE
    db_session.commit()
    stored_file = (
        Path(get_settings().document_storage_dir).resolve() / existing_doc.object_storage_key
    )
    stored_file.unlink()

    for suffix in ("/download", "/preview"):
        missing_resp = auth_client.get(
            f"/api/v1/documents/{existing_doc_id}{suffix}",
            headers={"Authorization": f"Bearer {env['doctor_token']}"},
        )
        assert missing_resp.status_code == status.HTTP_404_NOT_FOUND
        assert missing_resp.json()["error"]["code"] == "document_blob_missing"

    os.chmod(tmp_path / "fail_vault", 0o700)


def test_organization_storage_quota_and_upload_rate_limit_cannot_be_bypassed(
    auth_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _seed_org_and_consented_patient(db_session, auth_client)
    url = f"/api/v1/organizations/{env['org_a'].id}/patients/{env['patient_one'].id}/documents"
    headers = {"Authorization": f"Bearer {env['doctor_token']}"}

    # Restrict org byte quota to 1024 bytes (while count allows multiple).
    monkeypatch.setenv("DOCUMENT_ORG_MAX_TOTAL_BYTES", "1024")
    monkeypatch.setenv("DOCUMENT_ORG_MAX_COUNT", "10")
    monkeypatch.setenv("DOCUMENT_UPLOAD_RATE_LIMIT_MAX", "20")
    get_settings.cache_clear()

    payload_600 = b"%PDF-1.4\n" + (b"A" * (600 - 9))
    first = auth_client.post(
        url,
        headers=headers,
        data={"document_category": "laboratory_report"},
        files={"file": ("first.pdf", payload_600, "application/pdf")},
    )
    assert first.status_code == status.HTTP_201_CREATED
    first_id = first.json()["id"]

    # Exceeding byte quota with a different filename fails closed.
    second = auth_client.post(
        url,
        headers=headers,
        data={"document_category": "laboratory_report"},
        files={"file": ("renamed_bypass.pdf", payload_600, "application/pdf")},
    )
    assert second.status_code == status.HTTP_413_CONTENT_TOO_LARGE
    assert second.json()["error"]["code"] == "organization_storage_quota_exceeded"

    # Archiving the first document does NOT free org quota (retained objects still count).
    assert auth_client.delete(f"/api/v1/documents/{first_id}", headers=headers).status_code == 200
    after_archive = auth_client.post(
        url,
        headers=headers,
        data={"document_category": "laboratory_report"},
        files={"file": ("post_archive_bypass.pdf", payload_600, "application/pdf")},
    )
    assert after_archive.status_code == status.HTTP_413_CONTENT_TOO_LARGE

    # Now enforce tight document count limit & tight upload rate limit.
    monkeypatch.setenv("DOCUMENT_ORG_MAX_TOTAL_BYTES", "100000")
    monkeypatch.setenv("DOCUMENT_ORG_MAX_COUNT", "1")
    get_settings.cache_clear()
    count_exceeded = auth_client.post(
        url,
        headers=headers,
        data={"document_category": "laboratory_report"},
        files={"file": ("count_limit.pdf", PDF_BYTES, "application/pdf")},
    )
    assert count_exceeded.status_code == status.HTTP_413_CONTENT_TOO_LARGE

    reset_rate_limiter()
    monkeypatch.setenv("DOCUMENT_ORG_MAX_COUNT", "100")
    monkeypatch.setenv("DOCUMENT_UPLOAD_RATE_LIMIT_MAX", "2")
    monkeypatch.setenv("DOCUMENT_UPLOAD_RATE_LIMIT_WINDOW_SECONDS", "60")
    get_settings.cache_clear()

    # Even rejected/renamed retry uploads consume rate limit and trigger 429 on 3rd attempt.
    assert (
        auth_client.post(
            url,
            headers=headers,
            data={"document_category": "laboratory_report"},
            files={"file": ("rl1.pdf", PDF_BYTES, "application/pdf")},
        ).status_code
        == status.HTTP_201_CREATED
    )
    assert (
        auth_client.post(
            url,
            headers=headers,
            data={"document_category": "laboratory_report"},
            files={"file": ("rl2_bad.pdf", b"MZ\x00exe", "application/pdf")},
        ).status_code
        == status.HTTP_400_BAD_REQUEST
    )
    rate_limited = auth_client.post(
        url,
        headers=headers,
        data={"document_category": "laboratory_report"},
        files={"file": ("rl3_renamed.pdf", PDF_BYTES, "application/pdf")},
    )
    assert rate_limited.status_code == status.HTTP_429_TOO_MANY_REQUESTS
    assert rate_limited.json()["error"]["code"] == "rate_limit_exceeded"
    assert "retry-after" in rate_limited.headers
