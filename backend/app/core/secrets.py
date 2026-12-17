"""Pluggable secrets-management loader (environment vs AWS Secrets Manager).

Never logs or includes raw secret values in exceptions or diagnostic summaries.
Maintains strict separation between JWT, MFA, integration OAuth, and inbound quarantine keys.
"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

REQUIRED_SECRET_KEYS = (
    "AUTH_JWT_SECRET",
    "AUTH_MFA_ENCRYPTION_KEY",
    "INTEGRATION_SECRET_ENCRYPTION_KEY",
    "INBOUND_QUARANTINE_ENCRYPTION_KEY",
)

MANAGED_RUNTIME_SECRET_KEYS = REQUIRED_SECRET_KEYS + (
    "AUTH_MFA_PREVIOUS_ENCRYPTION_KEYS",
    "INTEGRATION_PREVIOUS_ENCRYPTION_KEYS",
    "INBOUND_QUARANTINE_PREVIOUS_ENCRYPTION_KEYS",
    "DATABASE_URL",
    "CELERY_BROKER_URL",
    "RATE_LIMIT_REDIS_URL",
    "SMTP_PASSWORD",
    "BACKUP_ENCRYPTION_KEY",
    "AI_API_KEY",
    "DOCUMENT_STORAGE_ACCESS_KEY_ID",
    "DOCUMENT_STORAGE_SECRET_ACCESS_KEY",
    "APP_DB_PASSWORD",
    "MIGRATION_DATABASE_URL",
    "LABSENSE_DB_APP_PASSWORD",
    "ADMIN_DATABASE_URL",
)


def fetch_aws_secrets_bundle(
    *,
    secret_id: str,
    region_name: str,
    client: Any | None = None,
) -> dict[str, str]:
    """Fetch JSON secret bundle from AWS Secrets Manager without caching raw plaintext in logs."""
    cleaned_id = secret_id.strip()
    if not cleaned_id:
        raise ValueError("AWS_SECRETS_MANAGER_SECRET_ID must be non-empty.")

    sm_client = client or boto3.client(
        "secretsmanager",
        region_name=region_name,
        config=BotoConfig(
            connect_timeout=5,
            read_timeout=10,
            retries={"max_attempts": 2, "mode": "standard"},
        ),
    )
    try:
        resp = sm_client.get_secret_value(SecretId=cleaned_id)
    except (ClientError, BotoCoreError, OSError) as exc:
        raise RuntimeError(
            f"Failed to retrieve managed secret bundle ({type(exc).__name__})."
        ) from exc

    raw_string = resp.get("SecretString")
    if not raw_string:
        raise ValueError("Managed secret bundle returned empty SecretString.")

    try:
        parsed = json.loads(raw_string)
    except json.JSONDecodeError as exc:
        raise ValueError("Managed secret bundle must be valid JSON key/value pairs.") from exc

    if not isinstance(parsed, dict):
        raise ValueError("Managed secret bundle JSON root must be an object.")

    normalized: dict[str, str] = {}
    for key, val in parsed.items():
        if isinstance(key, str) and val is not None:
            normalized[key] = str(val)
    return normalized


def apply_managed_secrets_to_env(
    bundle: dict[str, str],
    *,
    overwrite: bool = False,
) -> list[str]:
    """Populate allowed runtime environment keys from managed bundle, returning loaded key names."""
    loaded_names: list[str] = []
    allowed = set(MANAGED_RUNTIME_SECRET_KEYS)
    for key_name, secret_val in bundle.items():
        if key_name not in allowed:
            continue
        if not secret_val.strip():
            continue
        if overwrite or not os.environ.get(key_name):
            os.environ[key_name] = secret_val
            loaded_names.append(key_name)
    return sorted(loaded_names)


def verify_secret_bundle_separation(bundle: dict[str, str]) -> dict[str, object]:
    """Audit loaded secret bundle for completeness & non-overlap without revealing secret bytes."""
    missing = [k for k in REQUIRED_SECRET_KEYS if not bundle.get(k, "").strip()]
    present = [bundle[k].strip() for k in REQUIRED_SECRET_KEYS if bundle.get(k, "").strip()]
    distinct = len(set(present)) == len(present)
    min_length_ok = all(len(v) >= 32 for v in present)
    return {
        "missing_required_keys": missing,
        "all_required_present": len(missing) == 0,
        "all_required_distinct": distinct,
        "all_min_32_chars": min_length_ok,
        "loaded_key_names": sorted(k for k in bundle if k in set(MANAGED_RUNTIME_SECRET_KEYS)),
    }
