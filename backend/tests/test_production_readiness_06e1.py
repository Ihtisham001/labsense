"""Milestone 06E.1 tests for strict production validation, readiness, S3, and DR backups."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from cryptography.exceptions import InvalidTag
from fastapi import status
from fastapi.testclient import TestClient
from pydantic import ValidationError
from scripts.postgres_backup_dr import (
    _parse_pg_url,
    decrypt_backup_file,
    encrypt_backup_file,
    verify_checksum_manifest,
    write_checksum_manifest,
)

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.storage import S3CompatibleStorage


def _valid_prod_kwargs(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "environment": "production",
        "database_url": (
            "postgresql+psycopg://labsense_app:ProdStrongPassword!99@db.internal:5432/"
            "labsense_prod?sslmode=verify-full"
        ),
        "auth_jwt_secret": "jwt-prod-strong-key-06e1-minimum-32chars-A",
        "auth_mfa_encryption_key": "mfa-prod-strong-key-06e1-minimum-32chars-B",
        "integration_secret_encryption_key": "int-prod-strong-key-06e1-minimum-32chars-C",
        "inbound_quarantine_encryption_key": "inq-prod-strong-key-06e1-minimum-32chars-D",
        "cors_origins": ["https://app.labsense.example"],
        "frontend_base_url": "https://app.labsense.example",
        "integration_allowed_redirect_uris": "https://app.labsense.example/integrations/callback",
        "integration_allow_sandbox_urls": False,
        "auth_cookie_secure": True,
        "rate_limit_backend": "redis",
        "rate_limit_redis_url": "rediss://:RedisStrongAuth!99@redis.internal:6380/0",
        "rate_limit_redis_fail_open": False,
        "ocr_processing_backend": "celery_redis",
        "celery_broker_url": "rediss://:RedisStrongAuth!99@redis.internal:6380/0",
        "celery_task_always_eager": False,
        "document_storage_backend": "s3_compatible",
        "document_storage_dir": "/var/lib/labsense/private_documents",
        "document_storage_bucket": "labsense-prod-documents",
        "document_storage_endpoint_url": "https://s3.ap-south-1.amazonaws.com",
        "document_storage_use_iam_role": True,
        "document_storage_sse_algorithm": "aws:kms",
        "document_storage_kms_key_id": "arn:aws:kms:ap-south-1:111122223333:key/prod-key",
        "document_storage_require_kms": True,
        "malware_scanner_backend": "clamav",
        "malware_scanner_host": "clamav.internal",
        "malware_scanner_fail_open": False,
        "email_provider": "smtp",
        "smtp_host": "smtp.internal.example",
        "smtp_use_tls": True,
        "invitation_delivery_provider": "email",
    }
    base.update(overrides)
    return base


def test_strict_production_startup_validation_rejects_all_unsafe_configs() -> None:
    valid = Settings(**_valid_prod_kwargs())
    assert valid.environment == "production"
    diag_json = json.dumps(valid.safe_diagnostics_summary())
    assert "ProdStrongPassword" not in diag_json
    assert "RedisStrongAuth" not in diag_json
    assert "jwt-prod-strong-key" not in diag_json

    bad_cases: list[tuple[dict[str, Any], str]] = [
        ({"auth_jwt_secret": "change_me_too_short"}, "AUTH_JWT_SECRET"),
        ({"auth_mfa_encryption_key": "dev-only-mfa-encryption-key-change-me-32"}, "AUTH_MFA"),
        (
            {
                "inbound_quarantine_encryption_key": "int-prod-strong-key-06e1-minimum-32chars-C",
            },
            "distinct",
        ),
        (
            {
                "auth_mfa_previous_encryption_keys": {
                    "k0": "mfa-prod-strong-key-06e1-minimum-32chars-B"
                }
            },
            "AUTH_MFA_PREVIOUS_ENCRYPTION_KEYS",
        ),
        ({"database_url": "sqlite:///./prod.db"}, "PostgreSQL"),
        (
            {
                "database_url": (
                    "postgresql+psycopg://labsense_user:change_me_local_dev_password@"
                    "db.internal:5432/labsense?sslmode=require"
                )
            },
            "non-placeholder database password",
        ),
        (
            {
                "database_url": (
                    "postgresql+psycopg://labsense_app:ProdStrongPassword!99@"
                    "db.internal:5432/labsense"
                )
            },
            "sslmode",
        ),
        (
            {"celery_broker_url": "redis://:RedisStrongAuth!99@redis.internal:6379/0"},
            "rediss://",
        ),
        (
            {"rate_limit_redis_url": "rediss://redis.internal:6380/0"},
            "Redis authentication",
        ),
        ({"rate_limit_redis_fail_open": True}, "RATE_LIMIT_REDIS_FAIL_OPEN"),
        ({"celery_task_always_eager": True}, "CELERY_TASK_ALWAYS_EAGER"),
        ({"document_storage_backend": "local_filesystem"}, "s3_compatible"),
        ({"document_storage_backend": "s3_unconfigured"}, "s3_compatible"),
        ({"document_storage_sse_algorithm": "none"}, "Unencrypted S3 storage"),
        (
            {"document_storage_endpoint_url": "http://minio.internal:9000"},
            "DOCUMENT_STORAGE_ENDPOINT_URL",
        ),
        ({"malware_scanner_backend": "disabled_dev"}, "disabled_dev"),
        ({"malware_scanner_backend": "clamav_unconfigured"}, "MALWARE_SCANNER_BACKEND=clamav"),
        ({"malware_scanner_fail_open": True}, "MALWARE_SCANNER_FAIL_OPEN"),
        ({"auth_cookie_secure": False}, "AUTH_COOKIE_SECURE=false"),
        ({"cors_origins": ["http://app.labsense.example"]}, "https://"),
        ({"frontend_base_url": "http://app.labsense.example"}, "FRONTEND_BASE_URL"),
        (
            {"integration_allowed_redirect_uris": "http://app.labsense.example/cb"},
            "INTEGRATION_ALLOWED_REDIRECT_URIS",
        ),
        ({"email_provider": "unconfigured"}, "EMAIL_PROVIDER=smtp"),
        ({"invitation_delivery_provider": "unconfigured"}, "INVITATION_DELIVERY_PROVIDER=email"),
    ]
    for overrides, pattern in bad_cases:
        with pytest.raises(ValidationError, match=pattern):
            Settings(**_valid_prod_kwargs(**overrides))


def test_readiness_liveness_and_outage_reporting(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = client.get("/live")
    assert live.status_code == status.HTTP_200_OK
    assert live.json()["status"] == "alive"

    # Healthy readiness -> 200 ready
    monkeypatch.setattr("app.services.health_service.check_database_connection", lambda: True)
    monkeypatch.setattr(
        "app.services.health_service.probe_migration_status",
        lambda: (
            True,
            "0020_inbound_fhir_quarantine",
            "0020_inbound_fhir_quarantine",
            "up_to_date",
        ),
    )

    class _OkStorage:
        def probe_health(self) -> tuple[bool, str]:
            return True, "local_filesystem_ready"

    monkeypatch.setattr(
        "app.services.health_service.get_document_storage", lambda _s: _OkStorage()
    )
    ready = client.get("/ready")
    assert ready.status_code == status.HTTP_200_OK
    body = ready.json()
    assert body["status"] == "ready"
    assert body["migrations"] == "up_to_date"
    assert body["object_storage"] == "local_filesystem_ready"

    # V1 /system/info exposes migrations + storage + Beat metadata without secrets
    info = client.get("/api/v1/system/info")
    assert info.status_code == status.HTTP_200_OK
    assert info.json()["migrations_up_to_date"] is True
    assert info.json()["alembic_revision"] == "0020_inbound_fhir_quarantine"

    # Dependency outages MUST return 503 not_ready (DB down, behind migration, storage down)
    monkeypatch.setattr(
        "app.services.health_service.probe_migration_status",
        lambda: (False, "0019_old", "0020_inbound_fhir_quarantine", "behind_head"),
    )
    behind_resp = client.get("/api/v1/system/ready")
    assert behind_resp.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert behind_resp.json()["status"] == "not_ready"
    assert behind_resp.json()["migrations"] == "behind_head"

    monkeypatch.setattr(
        "app.services.health_service.probe_migration_status",
        lambda: (
            True,
            "0020_inbound_fhir_quarantine",
            "0020_inbound_fhir_quarantine",
            "up_to_date",
        ),
    )
    monkeypatch.setattr("app.services.health_service.check_database_connection", lambda: False)
    db_down = client.get("/ready")
    assert db_down.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert db_down.json()["database"] == "unavailable"


def test_s3_storage_hardening_guards_and_integrity_verification() -> None:
    class _FakeStreamBody:
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = chunks
            self.closed = False

        def iter_chunks(self, chunk_size: int = 65536) -> Any:  # noqa: ARG002
            return iter(self._chunks)

        def close(self) -> None:
            self.closed = True

    class _FakeS3Client:
        def __init__(self) -> None:
            self.fail_health = False
            self.tampered = False
            self.stored: dict[str, tuple[bytes, dict[str, str]]] = {}

        def head_bucket(self, *, Bucket: str) -> dict[str, Any]:  # noqa: N803
            if self.fail_health:
                raise OSError("S3 unreachable")
            return {"Bucket": Bucket}

        def put_object(self, **kwargs: Any) -> dict[str, Any]:
            self.stored[kwargs["Key"]] = (kwargs["Body"], kwargs["Metadata"])
            return {"ETag": '"fake"'}

        def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
            _ = Bucket
            data, meta = self.stored[Key]
            body = b"corrupted" if self.tampered else data
            return {"Body": _FakeStreamBody([body]), "Metadata": meta}

    fake = _FakeS3Client()
    storage = S3CompatibleStorage(
        bucket="labsense-test",
        sse_algorithm="aws:kms",
        kms_key_id="arn:aws:kms:ap-south-1:111122223333:key/test",
        require_kms=True,
        max_file_size_bytes=64,
        client=fake,
    )
    assert storage.probe_health() == (True, "s3_ready")
    fake.fail_health = True
    assert storage.probe_health() == (False, "s3_unavailable")

    with pytest.raises(AppError, match="cannot be empty"):
        storage.put_bytes(
            organization_id=uuid.uuid4(),
            patient_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            extension="pdf",
            data=b"",
        )

    with pytest.raises(AppError, match="exceeds configured storage object size limit"):
        storage.put_bytes(
            organization_id=uuid.uuid4(),
            patient_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            extension="pdf",
            data=b"x" * 128,
        )

    good = storage.put_bytes(
        organization_id=uuid.uuid4(),
        patient_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        extension="pdf",
        data=b"%PDF-1.4\nok\n%%EOF",
    )
    assert good.sha256_checksum == hashlib.sha256(b"%PDF-1.4\nok\n%%EOF").hexdigest()
    assert b"".join(storage.open_stream(object_key=good.object_key)) == b"%PDF-1.4\nok\n%%EOF"

    fake.tampered = True
    with pytest.raises(AppError, match="integrity check failed"):
        b"".join(storage.open_stream(object_key=good.object_key))


def test_postgres_backup_dr_encryption_checksum_and_url_parsing(tmp_path: Path) -> None:
    parsed = _parse_pg_url(
        "postgresql+psycopg://app_user:secret_val@db.internal:5433/labsense_prod"
    )
    assert parsed["host"] == "db.internal"
    assert parsed["port"] == "5433"
    assert parsed["database"] == "labsense_prod"

    raw_dump = tmp_path / "sample.dump"
    raw_dump.write_bytes(b"PGDMP-SYNTHETIC-ARCHIVE-DATA-06E1")
    enc_dump = tmp_path / "sample.dump.enc"
    key = "synthetic-dr-encryption-master-key-32-chars"
    encrypt_backup_file(raw_dump, enc_dump, key)
    assert oct(enc_dump.stat().st_mode & 0o777) == "0o600"
    manifest = write_checksum_manifest(enc_dump)
    assert manifest.is_file()
    verify_checksum_manifest(enc_dump)

    dec_dump = tmp_path / "restored.dump"
    decrypt_backup_file(enc_dump, dec_dump, key)
    assert dec_dump.read_bytes() == raw_dump.read_bytes()

    with pytest.raises(InvalidTag):
        decrypt_backup_file(enc_dump, dec_dump, "wrong-dr-encryption-master-key-32-chars")

    # Tampered artifact fails SHA-256 verification before any restore command can run
    enc_dump.write_bytes(enc_dump.read_bytes() + b"\x00")
    with pytest.raises(ValueError, match="checksum verification failed"):
        verify_checksum_manifest(enc_dump)


def test_secrets_manager_loader_and_separation(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import get_settings, load_managed_secrets_if_configured
    from app.core.secrets import (
        apply_managed_secrets_to_env,
        fetch_aws_secrets_bundle,
        verify_secret_bundle_separation,
    )

    class _FakeSecretsClient:
        def get_secret_value(self, *, SecretId: str) -> dict[str, Any]:  # noqa: N803
            _ = SecretId
            return {
                "SecretString": json.dumps(
                    {
                        "AUTH_JWT_SECRET": "sm-jwt-secret-key-06e2-minimum-32-chars-A",
                        "AUTH_MFA_ENCRYPTION_KEY": "sm-mfa-secret-key-06e2-minimum-32-chars-B",
                        "INTEGRATION_SECRET_ENCRYPTION_KEY": (
                            "sm-int-secret-key-06e2-minimum-32-chars-C"
                        ),
                        "INBOUND_QUARANTINE_ENCRYPTION_KEY": (
                            "sm-inq-secret-key-06e2-minimum-32-chars-D"
                        ),
                        "UNRELATED_KEY": "ignored-secret",
                    }
                )
            }

    bundle = fetch_aws_secrets_bundle(
        secret_id="labsense/staging/runtime",
        region_name="ap-south-1",
        client=_FakeSecretsClient(),
    )
    audit = verify_secret_bundle_separation(bundle)
    assert audit["all_required_present"] is True
    assert audit["all_required_distinct"] is True
    assert audit["all_min_32_chars"] is True
    assert "UNRELATED_KEY" not in audit["loaded_key_names"]

    monkeypatch.delenv("AUTH_JWT_SECRET", raising=False)
    monkeypatch.setenv("AUTH_MFA_ENCRYPTION_KEY", "already-set-key")
    loaded = apply_managed_secrets_to_env(bundle, overwrite=False)
    assert "AUTH_JWT_SECRET" in loaded
    assert "AUTH_MFA_ENCRYPTION_KEY" not in loaded
    assert "UNRELATED_KEY" not in loaded

    # Settings rejects aws_secrets_manager when secret ID is missing
    with pytest.raises(ValidationError, match="AWS_SECRETS_MANAGER_SECRET_ID"):
        Settings(secrets_provider="aws_secrets_manager")

    # Reset cleanly
    monkeypatch.setenv("SECRETS_PROVIDER", "env")
    assert load_managed_secrets_if_configured() == []
    get_settings.cache_clear()
