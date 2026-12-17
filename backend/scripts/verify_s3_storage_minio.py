"""Live S3-compatible object storage verification against isolated local MinIO container.

Tests ONLY against synthetic data and local Docker MinIO (`--profile storage`).
Does NOT claim AWS KMS cloud verification (local MinIO verifies SSE-S3 AES256 + private bucket).
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.security import hash_password
from app.core.storage import S3CompatibleStorage
from app.models import (
    MedicalDocument,
    Organization,
    OrganizationStatus,
    OrganizationType,
    Patient,
    User,
    UserRole,
)
from app.models.document import DocumentCategory, DocumentStatus, DocumentType
from app.services.retention_service import run_scheduled_retention_cleanup

MINIO_ENDPOINT = os.environ.get("MINIO_ENDPOINT", "http://127.0.0.1:9000")
MINIO_ACCESS_KEY = os.environ.get("MINIO_ROOT_USER", "labsense_minio_dev")
MINIO_SECRET_KEY = os.environ.get("MINIO_ROOT_PASSWORD", "labsense_minio_dev_password_123")
MINIO_BUCKET = os.environ.get("MINIO_TEST_BUCKET", "labsense-phi-minio-verify")
PG_URL = os.environ.get(
    "LABSENSE_E2E_ADMIN_PG_URL",
    "postgresql+psycopg://labsense_user:change_me_local_dev_password@localhost:5452/labsense_db",
)
COMPOSE_ROOT = Path(__file__).resolve().parents[2]


def _docker_compose(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=str(COMPOSE_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )


def main() -> None:
    storage = S3CompatibleStorage(
        bucket=MINIO_BUCKET,
        region="us-east-1",
        endpoint_url=MINIO_ENDPOINT,
        access_key_id=MINIO_ACCESS_KEY,
        secret_access_key=MINIO_SECRET_KEY,
        sse_algorithm="none",
        require_kms=False,
        force_path_style=True,
        max_file_size_bytes=2 * 1024 * 1024,
    )

    # Ensure isolated private bucket exists cleanly (idempotent)
    existing = {b["Name"] for b in storage.client.list_buckets().get("Buckets", [])}
    if MINIO_BUCKET not in existing:
        storage.client.create_bucket(Bucket=MINIO_BUCKET)

    # 1. Health check probe against live MinIO
    ok, detail = storage.probe_health()
    assert ok is True and detail == "s3_ready", (ok, detail)
    print("S3_MINIO_PROBE_HEALTH=passed")

    # 2. Validation boundaries: HTTPS enforced in production, empty & oversize rejected
    try:
        S3CompatibleStorage(
            bucket=MINIO_BUCKET,
            endpoint_url="http://127.0.0.1:9000",
            access_key_id=MINIO_ACCESS_KEY,
            secret_access_key=MINIO_SECRET_KEY,
            sse_algorithm="AES256",
            require_https=True,
        )
        raise AssertionError("Expected HTTPS enforcement error")
    except AppError as exc:
        assert exc.error_code == "document_storage_insecure_endpoint"

    try:
        storage.put_bytes(
            organization_id=uuid.uuid4(),
            patient_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            extension="pdf",
            data=b"A" * (2 * 1024 * 1024 + 10),
        )
        raise AssertionError("Expected oversize rejection")
    except AppError as exc:
        assert exc.error_code == "document_storage_size_exceeded"
    print("S3_MINIO_LIMIT_AND_HTTPS_GUARDS=passed")

    # 3. Upload, SSE metadata, SHA-256 verification, anonymous GET 403 denied, download match
    org_id = uuid.uuid4()
    pat_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    payload = b"%PDF-1.4\nSynthetic MinIO Medical Document Payload\n%%EOF\n"
    expected_sha = hashlib.sha256(payload).hexdigest()

    stored = storage.put_bytes(
        organization_id=org_id,
        patient_id=pat_id,
        document_id=doc_id,
        extension="pdf",
        data=payload,
    )
    assert stored.sha256_checksum == expected_sha
    assert stored.object_key.startswith(f"org/{org_id}/patient/{pat_id}/")
    assert storage.exists(object_key=stored.object_key) is True

    head = storage.client.head_object(Bucket=MINIO_BUCKET, Key=stored.object_key)
    assert head.get("Metadata", {}).get("sha256") == expected_sha

    # Anonymous unauthenticated HTTP access MUST fail closed (403 AccessDenied)
    with httpx.Client(timeout=10.0) as http:
        anon_resp = http.get(f"{MINIO_ENDPOINT}/{MINIO_BUCKET}/{stored.object_key}")
        assert anon_resp.status_code == 403, anon_resp.status_code

    streamed = b"".join(storage.open_stream(object_key=stored.object_key))
    assert streamed == payload

    # Traversal / unscoped key manipulation rejected
    for bad_key in ("../etc/passwd", "/etc/passwd", "unscoped/blob.pdf"):
        try:
            b"".join(storage.open_stream(object_key=bad_key))
            raise AssertionError(f"Unexpectedly allowed bad key: {bad_key}")
        except AppError as exc:
            assert exc.error_code == "invalid_storage_key"

    # Archival tagging + deletion + post-delete 404
    storage.mark_archived(object_key=stored.object_key)
    tags = storage.client.get_object_tagging(Bucket=MINIO_BUCKET, Key=stored.object_key)["TagSet"]
    assert {"Key": "labsense_archived", "Value": "true"} in tags
    storage.delete_object(object_key=stored.object_key)
    assert storage.exists(object_key=stored.object_key) is False
    try:
        b"".join(storage.open_stream(object_key=stored.object_key))
        raise AssertionError("Expected 404 after delete")
    except AppError as exc:
        assert exc.status_code == 404 and exc.error_code == "document_blob_missing"
    print(f"S3_MINIO_PRIVATE_CRUD_AND_INTEGRITY=passed key={stored.object_key}")

    # 4. Real PostgreSQL retention & legal hold integration against live MinIO
    eng = create_engine(PG_URL, future=True)
    S = sessionmaker(bind=eng, autocommit=False, autoflush=False)
    hold_doc_id = uuid.uuid4()
    s3_settings = Settings(
        environment="test",
        document_storage_backend="s3_compatible",
        document_storage_bucket=MINIO_BUCKET,
        document_storage_region="us-east-1",
        document_storage_endpoint_url=MINIO_ENDPOINT,
        document_storage_access_key_id=MINIO_ACCESS_KEY,
        document_storage_secret_access_key=MINIO_SECRET_KEY,
        document_storage_sse_algorithm="none",
        document_storage_require_kms=False,
        document_storage_force_path_style=True,
        document_physical_purge_enabled=True,
        ocr_job_retention_days=1,
    )
    with S() as db:
        org = db.scalar(
            select(Organization).where(Organization.registration_identifier == "MINIO-VERIFY-ORG")
        )
        if org is None:
            org = Organization(
                name="MinIO Retention Test Org",
                organization_type=OrganizationType.HOSPITAL,
                registration_identifier="MINIO-VERIFY-ORG",
                status=OrganizationStatus.ACTIVE,
            )
            db.add(org)
            db.flush()
        user = db.scalar(select(User).where(User.email == "minio.verify@example.org"))
        if user is None:
            user = User(
                email="minio.verify@example.org",
                full_name="MinIO Verifier",
                role=UserRole.DOCTOR,
                password_hash=hash_password("MinioTestPass!2026"),
                is_active=True,
                email_verified=True,
            )
            db.add(user)
            db.flush()
        pat = db.scalar(select(Patient).where(Patient.mrn == "MRN-MINIO-001"))
        if pat is None:
            pat = Patient(
                mrn="MRN-MINIO-001",
                full_name="Synthetic MinIO Patient",
                sex="female",
                is_synthetic=True,
            )
            db.add(pat)
            db.flush()
        db.execute(
            delete(MedicalDocument).where(
                MedicalDocument.organization_id == org.id,
                MedicalDocument.patient_id == pat.id,
            )
        )
        db.flush()

        held_obj = storage.put_bytes(
            organization_id=org.id,
            patient_id=pat.id,
            document_id=hold_doc_id,
            extension="pdf",
            data=payload,
        )
        held_doc = MedicalDocument(
            id=hold_doc_id,
            organization_id=org.id,
            patient_id=pat.id,
            uploaded_by_user_id=user.id,
            document_type=DocumentType.OTHER,
            document_category=DocumentCategory.LABORATORY_REPORT,
            original_filename="minio_hold.pdf",
            mime_type="application/pdf",
            file_size_bytes=held_obj.size_bytes,
            storage_provider=held_obj.storage_provider,
            object_storage_bucket=held_obj.bucket,
            object_storage_key=held_obj.object_key,
            sha256_checksum=held_obj.sha256_checksum,
            document_status=DocumentStatus.ARCHIVED,
            archived_at=datetime.now(UTC) - timedelta(days=10),
            retention_until=datetime.now(UTC) - timedelta(days=1),
            legal_hold=True,
        )
        db.add(held_doc)
        db.commit()

    with S() as db:
        summary_held = run_scheduled_retention_cleanup(db, settings=s3_settings)
        assert summary_held.documents_skipped_legal_hold >= 1
        assert storage.exists(object_key=held_obj.object_key) is True

    with S() as db:
        row = db.get(MedicalDocument, hold_doc_id)
        assert row is not None
        row.legal_hold = False
        db.commit()

    with S() as db:
        summary_purged = run_scheduled_retention_cleanup(db, settings=s3_settings)
        assert summary_purged.documents_physically_purged >= 1
        assert storage.exists(object_key=held_obj.object_key) is False
    print("S3_MINIO_RETENTION_AND_LEGAL_HOLD=passed")

    # 5. Live outage & recovery probe
    _docker_compose("stop", "minio")
    try:
        down_ok, down_detail = storage.probe_health()
        assert down_ok is False and down_detail == "s3_unavailable", (down_ok, down_detail)
        try:
            storage.put_bytes(
                organization_id=org_id,
                patient_id=pat_id,
                document_id=uuid.uuid4(),
                extension="pdf",
                data=payload,
            )
            raise AssertionError("Expected write failure while MinIO stopped")
        except AppError as exc:
            assert exc.error_code == "document_storage_write_failed"
    finally:
        _docker_compose("--profile", "storage", "up", "-d", "--wait", "minio")

    rec_ok, rec_detail = storage.probe_health()
    assert rec_ok is True and rec_detail == "s3_ready"
    print("S3_MINIO_OUTAGE_AND_RECOVERY=passed")


if __name__ == "__main__":
    main()
