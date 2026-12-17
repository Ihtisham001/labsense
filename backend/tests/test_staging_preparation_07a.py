"""Milestone 07A tests for staging preparation, supply-chain pinning, TLS, and AWS IAM templates."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.core.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_staging_rejects_sms_invitations_without_verified_provider() -> None:
    with pytest.raises(ValidationError, match="INVITATION_ALLOW_SMS_CHANNEL"):
        Settings(
            environment="staging",
            auth_jwt_secret="stg-strong-jwt-key-07a-minimum-32chars-1",
            auth_mfa_encryption_key="stg-strong-mfa-key-07a-minimum-32chars-2",
            integration_secret_encryption_key="stg-strong-int-key-07a-minimum-32chars-3",
            inbound_quarantine_encryption_key="stg-strong-inq-key-07a-minimum-32chars-4",
            cors_origins=["https://staging.labsense.internal"],
            frontend_base_url="https://staging.labsense.internal",
            rate_limit_backend="redis",
            rate_limit_redis_url="redis://redis:6379/0",
            ocr_processing_backend="celery_redis",
            celery_broker_url="redis://redis:6379/0",
            malware_scanner_backend="clamav",
            malware_scanner_host="clamav",
            email_provider="smtp",
            smtp_host="smtp.staging.internal",
            invitation_delivery_provider="email",
            invitation_allow_sms_channel=True,
        )


def test_python_lockfile_and_dockerfiles_are_hash_and_digest_pinned() -> None:
    lock_path = REPO_ROOT / "backend" / "requirements.lock"
    assert lock_path.is_file()
    lock_text = lock_path.read_text(encoding="utf-8")
    pinned_packages = re.findall(r"^([A-Za-z0-9._-]+)==([A-Za-z0-9._+!-]+)\s+\\", lock_text, re.M)
    assert len(pinned_packages) >= 70
    assert "--hash=sha256:" in lock_text

    # Every pinned entry must be followed by at least one sha256 hash line.
    for pkg, ver in pinned_packages:
        pattern = re.compile(
            rf"^{re.escape(pkg)}=={re.escape(ver)}\s+\\\n\s+--hash=sha256:[0-9a-f]{{64}}",
            re.M,
        )
        assert pattern.search(lock_text), f"Missing sha256 hash entry for {pkg}=={ver}"

    backend_dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "@sha256:" in backend_dockerfile
    assert "--require-hashes" in backend_dockerfile
    assert "requirements.lock" in backend_dockerfile

    frontend_dockerfile = (REPO_ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    from_lines = [
        line.strip()
        for line in frontend_dockerfile.splitlines()
        if line.strip().startswith("FROM ")
    ]
    assert len(from_lines) == 3
    assert all("@sha256:" in line for line in from_lines)

    sandbox_dockerfile = (
        REPO_ROOT / "infrastructure" / "smart-sandbox" / "Dockerfile"
    ).read_text(encoding="utf-8")
    assert "@sha256:" in sandbox_dockerfile


def test_ci_workflow_pins_actions_by_full_sha_and_uses_least_privilege() -> None:
    ci_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    workflow = yaml.safe_load(ci_path.read_text(encoding="utf-8"))
    assert workflow["permissions"] == {}
    on_block = workflow.get(True, workflow.get("on", {}))
    assert "production" not in on_block.get("workflow_dispatch", {}).get(
        "inputs", {}
    ).get("target_environment", {}).get("options", [])

    sha_uses_re = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
    jobs = workflow["jobs"]
    assert isinstance(jobs, dict)

    found_gitleaks = False
    found_pip_audit = False
    for job_name, job in jobs.items():
        perms = job.get("permissions", {})
        if job_name == "staging-deploy-prepare":
            assert perms == {"id-token": "write", "contents": "read"}
        else:
            assert perms == {"contents": "read"}
        for step in job.get("steps", []):
            uses = step.get("uses")
            if uses:
                assert sha_uses_re.match(uses), f"Action not pinned to 40-char SHA: {uses}"
                if uses.startswith("gitleaks/gitleaks-action@"):
                    found_gitleaks = True
            run_cmd = step.get("run", "")
            if "pip-audit" in run_cmd:
                assert "requirements.lock" in run_cmd
                found_pip_audit = True

    assert found_gitleaks is True
    assert found_pip_audit is True
    backend_steps_run = "\n".join(
        step.get("run", "") for step in jobs["backend-tests"].get("steps", [])
    )
    assert "tesseract-ocr" in backend_steps_run


def test_staging_overlays_and_nginx_tls_configuration() -> None:
    stg_raw = (REPO_ROOT / "docker-compose.staging.yml").read_text(encoding="utf-8")
    assert "INBOUND_QUARANTINE_ENCRYPTION_KEY" in stg_raw
    assert "STAGING_DATABASE_URL" in stg_raw
    assert "STAGING_CELERY_BROKER_URL" in stg_raw
    assert 'INTEGRATION_ALLOW_SANDBOX_URLS: "false"' in stg_raw

    class _ComposeLoader(yaml.SafeLoader):
        pass

    def _compose_tag(loader: yaml.SafeLoader, node: yaml.Node) -> object:
        if isinstance(node, yaml.SequenceNode):
            return loader.construct_sequence(node)
        if isinstance(node, yaml.MappingNode):
            return loader.construct_mapping(node)
        return loader.construct_scalar(node)  # type: ignore[arg-type]

    _ComposeLoader.add_constructor("!reset", _compose_tag)
    _ComposeLoader.add_constructor("!override", _compose_tag)
    stg_yaml = yaml.load(stg_raw, Loader=_ComposeLoader)
    assert "MALWARE_SCANNER_HOST" in stg_yaml["services"]["celery-beat"]["environment"]

    tls_overlay_raw = (REPO_ROOT / "docker-compose.staging-tls.yml").read_text(encoding="utf-8")
    assert "nginx:1.27-alpine@sha256:" in tls_overlay_raw
    assert 'TRUST_PROXY_HEADERS: "true"' in tls_overlay_raw
    assert 'AUTH_COOKIE_SECURE: "true"' in tls_overlay_raw

    nginx_conf = (
        REPO_ROOT / "infrastructure" / "staging" / "nginx.staging.conf"
    ).read_text(encoding="utf-8")
    assert "ssl_protocols TLSv1.2 TLSv1.3;" in nginx_conf
    assert "http2 on;" in nginx_conf
    assert "location ^~ /api/v1/auth/" in nginx_conf
    assert "Strict-Transport-Security" in nginx_conf
    assert "proxy_set_header X-Forwarded-Proto https;" in nginx_conf
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in nginx_conf
    assert "return 301 https://$host$request_uri;" in nginx_conf
    assert "location ~ ^/(docs|redoc|openapi\\.json)$" in nginx_conf


def test_aws_iam_and_kms_policy_templates_are_valid_and_least_privilege() -> None:
    app_policy = json.loads(
        (
            REPO_ROOT / "infrastructure" / "aws" / "iam-s3-kms-least-privilege.json"
        ).read_text(encoding="utf-8")
    )
    app_sids = {stmt["Sid"]: stmt for stmt in app_policy["Statement"]}
    assert "RequireSseKmsOnPut" in app_sids
    assert app_sids["RequireSseKmsOnPut"]["Effect"] == "Deny"
    assert "DenyBucketAndLegalHoldTampering" in app_sids
    assert "s3:BypassGovernanceRetention" in app_sids["DenyBucketAndLegalHoldTampering"]["Action"]
    assert "DecryptManagedRuntimeSecretsWithKms" in app_sids

    backup_policy = json.loads(
        (
            REPO_ROOT / "infrastructure" / "aws" / "iam-backup-restore-least-privilege.json"
        ).read_text(encoding="utf-8")
    )
    backup_sids = {stmt["Sid"]: stmt for stmt in backup_policy["Statement"]}
    assert backup_sids["RequireSseKmsForBackupUploads"]["Effect"] == "Deny"
    assert backup_sids["DenyBackupDestructionByRuntimeBackupRole"]["Effect"] == "Deny"
    assert "s3:DeleteObject" in backup_sids["DenyBackupDestructionByRuntimeBackupRole"]["Action"]

    kms_policy = json.loads(
        (REPO_ROOT / "infrastructure" / "aws" / "kms-key-policy.json").read_text(encoding="utf-8")
    )
    kms_sids = {stmt["Sid"]: stmt for stmt in kms_policy["Statement"]}
    assert "AllowKmsKeyAdministrationWithoutDataDecryption" in kms_sids
    assert "AllowRuntimeAppRoleCryptographicUseViaAwsServicesOnly" in kms_sids

    monitoring_cfg = json.loads(
        (REPO_ROOT / "infrastructure" / "aws" / "staging-monitoring-backup.json").read_text(
            encoding="utf-8"
        )
    )
    assert monitoring_cfg["backup_policy_template"]["rds_storage_encrypted_kms"] is True
    assert "malware_scanner" in monitoring_cfg["health_probes"]["readiness"]["required_components"]
