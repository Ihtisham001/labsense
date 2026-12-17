"""Milestone 07C tests for release-candidate secrets loading, compose safety, and packaging."""

from __future__ import annotations

import json
import tarfile
from pathlib import Path

import pytest
from pydantic import ValidationError
from scripts import package_release_candidate, provision_db_runtime_role

from app.core.config import Settings
from app.core.secrets import apply_managed_secrets_to_env


def test_staging_empty_secret_strings_fail_closed() -> None:
    with pytest.raises(ValidationError, match="AUTH_JWT_SECRET"):
        Settings(
            environment="staging",
            auth_jwt_secret="",
            auth_mfa_encryption_key="",
            integration_secret_encryption_key="",
            inbound_quarantine_encryption_key="",
            cors_origins=["https://staging.labsense.internal"],
            rate_limit_backend="redis",
            ocr_processing_backend="celery_redis",
            malware_scanner_backend="clamav",
            malware_scanner_host="clamav",
            email_provider="smtp",
            smtp_host="smtp.staging.internal",
        )


def test_managed_secrets_populate_empty_compose_vars_and_runtime_role_loader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUTH_JWT_SECRET", "")
    monkeypatch.setenv("APP_DB_PASSWORD", "")
    monkeypatch.setenv("MIGRATION_DATABASE_URL", "")
    loaded = apply_managed_secrets_to_env(
        {
            "AUTH_JWT_SECRET": "managed-secret-jwt-07c-32chars-minimum-1",
            "APP_DB_PASSWORD": "managed-app-db-password-07c-strong",
            "MIGRATION_DATABASE_URL": "postgresql+psycopg://mig:pw@db.internal:5432/labsense",
            "DISALLOWED_ARBITRARY_KEY": "ignored",
        },
        overwrite=False,
    )
    assert loaded == ["APP_DB_PASSWORD", "AUTH_JWT_SECRET", "MIGRATION_DATABASE_URL"]

    called: dict[str, object] = {}

    def fake_load_managed() -> list[str]:
        called["loaded"] = True
        monkeypatch.setenv(
            "MIGRATION_DATABASE_URL",
            "postgresql+psycopg://mig:pw@db.internal:5432/labsense?sslmode=verify-full",
        )
        return ["MIGRATION_DATABASE_URL"]

    def fake_resolve(**_kwargs: object) -> str:
        return "managed-app-db-password-07c-strong"

    def fake_provision(
        *, admin_database_url: str, runtime_role: str, runtime_password: str
    ) -> dict:
        called["admin_url"] = admin_database_url
        called["role"] = runtime_role
        called["pw_len"] = len(runtime_password)
        return {"status": "provisioned", "role": runtime_role}

    monkeypatch.setattr(
        provision_db_runtime_role, "load_managed_secrets_if_configured", fake_load_managed
    )
    monkeypatch.setattr(provision_db_runtime_role, "resolve_runtime_password", fake_resolve)
    monkeypatch.setattr(provision_db_runtime_role, "provision_runtime_role", fake_provision)

    rc = provision_db_runtime_role.main(["--admin-url-env", "MIGRATION_DATABASE_URL"])
    assert rc == 0
    assert called["loaded"] is True
    assert "sslmode=verify-full" in str(called["admin_url"])


def test_release_candidate_package_build_and_verify(tmp_path: Path) -> None:
    res = package_release_candidate.build_rc_package(tag="test-07c", output_dir=tmp_path)
    assert res["status"] == "packaged"
    bundle_dir = Path(str(res["bundle_dir"]))
    archive_path = Path(str(res["archive_path"]))
    assert bundle_dir.is_dir()
    assert archive_path.is_file()

    verify_res = package_release_candidate.verify_rc_package(bundle_dir)
    assert verify_res["status"] == "verified"
    assert verify_res["alembic_head"] == "0021_residual_security"

    assert (bundle_dir / "backend" / "requirements.lock").is_file()
    assert (bundle_dir / "frontend" / "package-lock.json").is_file()
    assert (bundle_dir / "docker-compose.staging-tls.yml").is_file()
    assert (bundle_dir / "infrastructure" / "staging" / "nginx.staging.conf").is_file()
    assert (bundle_dir / "docs" / "release-candidate-07c.md").is_file()
    assert not (bundle_dir / ".env").exists()

    with tarfile.open(archive_path, "r:gz") as tar:
        names = tar.getnames()
        assert any(name.endswith("/SHA256SUMS") for name in names)
        assert any(name.endswith("/MANIFEST.json") for name in names)
        assert not any(name.endswith("/.env") or name.endswith(".pem") for name in names)
        manifest = json.loads((bundle_dir / "MANIFEST.json").read_text(encoding="utf-8"))
        assert manifest["artifact_count"] == verify_res["verified_files"]
