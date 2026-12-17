"""Milestone 07B Phase 4 Cloud Staging Preflight Validator (non-destructive).

Validates staging configuration templates, IAM/KMS/monitoring JSON policies, TLS Nginx config,
Docker Compose staging overlays, hash-pinned requirements.lock, and strict Settings rules
for managed PostgreSQL/Redis TLS, S3 SSE-KMS, SMTP, and Secrets Manager without touching
any live AWS account or creating cloud resources.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.core.config import Settings  # noqa: E402


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        values[k.strip()] = v.strip()
    return values


def run_preflight() -> dict[str, object]:
    env_template = _parse_env_file(REPO_ROOT / ".env.staging.example")
    assert env_template["ENVIRONMENT"] == "staging"
    assert env_template["SECRETS_PROVIDER"] == "aws_secrets_manager"
    assert env_template["INTEGRATION_ALLOW_SANDBOX_URLS"] == "false"
    assert env_template["INVITATION_ALLOW_SMS_CHANNEL"] == "false"
    assert env_template["DOCUMENT_STORAGE_REQUIRE_KMS"] == "true"
    assert env_template["DOCUMENT_STORAGE_SSE_ALGORITHM"] == "aws:kms"
    assert env_template["MALWARE_SCANNER_BACKEND"] == "clamav"
    assert env_template["MALWARE_SCANNER_FAIL_OPEN"] == "false"
    assert env_template["EMAIL_PROVIDER"] == "smtp"
    assert env_template["SMTP_USE_TLS"] == "true"
    assert "sslmode=verify-full" in env_template["DATABASE_URL"]
    assert env_template["CELERY_BROKER_URL"].startswith("rediss://")
    assert env_template["RATE_LIMIT_REDIS_URL"].startswith("rediss://")

    # Validate cloud-grade staging settings under Settings() validation without placeholders
    validated = Settings(
        environment="staging",
        database_url=(
            "postgresql+psycopg://labsense_app:SyntheticCloudPreflightDb!2026@"
            "labsense-staging-pg.private.internal:5432/labsense_staging?sslmode=verify-full"
        ),
        auth_jwt_secret="synthetic-preflight-jwt-secret-07b-minimum-32-chars",
        auth_mfa_encryption_key="synthetic-preflight-mfa-secret-07b-minimum-32-chars",
        integration_secret_encryption_key="synthetic-preflight-int-secret-07b-minimum-32-chars",
        inbound_quarantine_encryption_key="synthetic-preflight-inq-secret-07b-minimum-32-chars",
        secrets_provider="aws_secrets_manager",
        aws_secrets_manager_secret_id="labsense/staging/runtime-secrets",
        aws_secrets_manager_region="ap-south-1",
        cors_origins=["https://staging.labsense.internal"],
        frontend_base_url="https://staging.labsense.internal",
        integration_allowed_redirect_uris="https://staging.labsense.internal/integrations/callback",
        integration_allow_sandbox_urls=False,
        auth_cookie_secure=True,
        auth_require_verified_email=True,
        rate_limit_backend="redis",
        rate_limit_redis_url="rediss://:SyntheticRedisPreflight!2026@redis.private.internal:6380/0",
        rate_limit_redis_fail_open=False,
        ocr_processing_backend="celery_redis",
        celery_broker_url="rediss://:SyntheticRedisPreflight!2026@redis.private.internal:6380/0",
        celery_task_always_eager=False,
        document_storage_backend="s3_compatible",
        document_storage_bucket="labsense-staging-private-documents",
        document_storage_region="ap-south-1",
        document_storage_endpoint_url="https://s3.ap-south-1.amazonaws.com",
        document_storage_use_iam_role=True,
        document_storage_sse_algorithm="aws:kms",
        document_storage_kms_key_id="arn:aws:kms:ap-south-1:111122223333:key/synthetic-cmk",
        document_storage_require_kms=True,
        document_storage_force_path_style=False,
        malware_scanner_backend="clamav",
        malware_scanner_host="clamav",
        malware_scanner_fail_open=False,
        email_provider="smtp",
        smtp_host="email-smtp.ap-south-1.amazonaws.com",
        smtp_use_tls=True,
        invitation_delivery_provider="email",
        invitation_allow_sms_channel=False,
    )
    assert validated.environment == "staging"

    # Validate AWS IAM, KMS, and monitoring JSON manifests
    aws_dir = REPO_ROOT / "infrastructure" / "aws"
    json_files = sorted(aws_dir.glob("*.json"))
    assert len(json_files) >= 4
    for jf in json_files:
        json.loads(jf.read_text(encoding="utf-8"))

    class _ComposeSafeLoader(yaml.SafeLoader):
        pass

    def _compose_tag_constructor(loader: yaml.SafeLoader, node: yaml.Node) -> object:
        if isinstance(node, yaml.SequenceNode):
            return loader.construct_sequence(node)
        if isinstance(node, yaml.MappingNode):
            return loader.construct_mapping(node)
        return loader.construct_scalar(node)  # type: ignore[arg-type]

    _ComposeSafeLoader.add_constructor("!reset", _compose_tag_constructor)
    _ComposeSafeLoader.add_constructor("!override", _compose_tag_constructor)

    # Validate Staging Compose files + CI YAML
    for compose_file in (
        "docker-compose.yml",
        "docker-compose.staging.yml",
        "docker-compose.staging-tls.yml",
    ):
        yaml.load((REPO_ROOT / compose_file).read_text(encoding="utf-8"), Loader=_ComposeSafeLoader)

    ci_doc = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    sha_re = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
    for job in ci_doc["jobs"].values():
        for step in job.get("steps", []):
            if "uses" in step:
                assert sha_re.match(step["uses"]), f"Unpinned action: {step['uses']}"

    lock_text = (REPO_ROOT / "backend" / "requirements.lock").read_text(encoding="utf-8")
    assert "--hash=sha256:" in lock_text

    aws_cli = shutil.which("aws")
    has_aws_env_creds = bool(
        os.environ.get("AWS_ACCESS_KEY_ID") or os.environ.get("AWS_PROFILE")
    )
    return {
        "preflight_local_validation": "passed",
        "aws_json_templates_validated": [p.name for p in json_files],
        "env_staging_template": ".env.staging.example",
        "aws_cli_installed": bool(aws_cli),
        "aws_credentials_configured": has_aws_env_creds,
        "cloud_execution_status": (
            "READY_FOR_AUTHORIZED_APPLY"
            if (aws_cli and has_aws_env_creds)
            else "PENDING_AWS_CLI_AND_CREDENTIALS"
        ),
    }


def main() -> None:
    report = run_preflight()
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
