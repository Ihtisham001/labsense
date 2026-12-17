"""Safe pre-migration & rotation provisioning for the least-privilege PostgreSQL runtime role.

Creates or updates the non-owner runtime role (default: `labsense_app`) using a client-computed
SCRAM-SHA-256 verifier so the plaintext password never appears in SQL statements, PostgreSQL query
logs, or shell process arguments (`argv`).

Usage (run BEFORE `alembic upgrade head` on fresh databases, or post-upgrade to rotate/harden):
    LABSENSE_DB_APP_PASSWORD="<managed-secret>" \
      python backend/scripts/provision_db_runtime_role.py --admin-url-env ADMIN_DATABASE_URL

Or pulling from AWS Secrets Manager (`SECRETS_PROVIDER=aws_secrets_manager`):
    SECRETS_PROVIDER=aws_secrets_manager AWS_SECRETS_MANAGER_SECRET_ID=labsense/prod/app \
      python backend/scripts/provision_db_runtime_role.py --admin-url-env ADMIN_DATABASE_URL
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from psycopg import sql

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import _PLACEHOLDER_PASSWORDS, load_managed_secrets_if_configured  # noqa: E402
from app.core.secrets import fetch_aws_secrets_bundle  # noqa: E402

_ROLE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,62}$")


def build_scram_sha256_verifier(
    password: str, *, salt: bytes | None = None, iterations: int = 4096
) -> str:
    """Compute a PostgreSQL-compatible SCRAM-SHA-256 verifier without sending plaintext SQL."""
    if not password:
        raise ValueError("Runtime database password must not be empty.")
    salt_bytes = salt if salt is not None else secrets.token_bytes(16)
    salted_pw = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, iterations)
    client_key = hmac.new(salted_pw, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted_pw, b"Server Key", hashlib.sha256).digest()
    return (
        f"SCRAM-SHA-256${iterations}:"
        f"{base64.b64encode(salt_bytes).decode('ascii')}$"
        f"{base64.b64encode(stored_key).decode('ascii')}:"
        f"{base64.b64encode(server_key).decode('ascii')}"
    )


def _normalize_psycopg_dsn(raw_url: str) -> str:
    cleaned = raw_url.strip()
    if cleaned.startswith("postgresql+psycopg://"):
        return "postgresql://" + cleaned[len("postgresql+psycopg://") :]
    return cleaned


def resolve_runtime_password(
    *,
    password_file: str | None = None,
    read_stdin: bool = False,
    password_env: str = "LABSENSE_DB_APP_PASSWORD",
    allow_weak_dev_password: bool = False,
) -> str:
    """Resolve runtime role password strictly from managed secrets, file, stdin, or env."""
    candidate: str | None = None
    if password_file:
        candidate = Path(password_file).read_text(encoding="utf-8").rstrip("\r\n")
    elif read_stdin:
        candidate = sys.stdin.read().rstrip("\r\n")
    elif os.environ.get("SECRETS_PROVIDER", "env").strip().lower() == "aws_secrets_manager":
        secret_id = os.environ.get("AWS_SECRETS_MANAGER_SECRET_ID", "").strip()
        region = os.environ.get("AWS_SECRETS_MANAGER_REGION", "ap-south-1").strip()
        bundle = fetch_aws_secrets_bundle(secret_id=secret_id, region_name=region)
        candidate = bundle.get("LABSENSE_DB_APP_PASSWORD")
        if not candidate and bundle.get("DATABASE_URL"):
            parsed = urlsplit(bundle["DATABASE_URL"])
            candidate = parsed.password or None
    else:
        candidate = os.environ.get(password_env)

    if candidate is None or not candidate.strip():
        raise ValueError(
            f"Runtime database password not provided; supply {password_env}, "
            "--password-file, --password-stdin, or AWS Secrets Manager bundle."
        )

    cleaned = candidate.strip()
    if not allow_weak_dev_password and (
        len(cleaned) < 16
        or cleaned.lower() in _PLACEHOLDER_PASSWORDS
        or cleaned.lower().startswith("change_me")
    ):
        raise ValueError(
            "Refusing placeholder or weak (< 16 char) database password for runtime role."
        )
    return cleaned


def provision_runtime_role(
    *,
    admin_database_url: str,
    runtime_role: str = "labsense_app",
    runtime_password: str,
    migration_owner_role: str | None = None,
) -> dict[str, object]:
    """Create or harden runtime role with SCRAM-SHA-256 verifier and least privileges."""
    if not _ROLE_NAME_RE.match(runtime_role):
        raise ValueError("Invalid PostgreSQL role identifier.")
    if migration_owner_role is not None and not _ROLE_NAME_RE.match(migration_owner_role):
        raise ValueError("Invalid migration owner role identifier.")

    verifier = build_scram_sha256_verifier(runtime_password)
    dsn = _normalize_psycopg_dsn(admin_database_url)
    role_ident = sql.Identifier(runtime_role)

    with psycopg.connect(dsn) as conn:
        owner_name = migration_owner_role
        if owner_name is None:
            owner_row = conn.execute("SELECT current_user").fetchone()
            owner_name = str(owner_row[0]) if owner_row else None
        if owner_name == runtime_role:
            raise ValueError("Runtime role must be distinct from the migration/table owner role.")

        exists_row = conn.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = %s",
            (runtime_role,),
        ).fetchone()
        created = exists_row is None

        if created:
            conn.execute(
                sql.SQL(
                    "CREATE ROLE {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT LOGIN PASSWORD {}"
                ).format(role_ident, sql.Literal(verifier))
            )
        else:
            conn.execute(
                sql.SQL(
                    "ALTER ROLE {} WITH NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOINHERIT LOGIN PASSWORD {}"
                ).format(role_ident, sql.Literal(verifier))
            )

        conn.execute(sql.SQL("REVOKE CREATE ON SCHEMA public FROM PUBLIC, {}").format(role_ident))
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role_ident))
        conn.execute(
            sql.SQL(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}"
            ).format(role_ident)
        )
        conn.execute(
            sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(
                role_ident
            )
        )
        if owner_name and _ROLE_NAME_RE.match(owner_name):
            owner_ident = sql.Identifier(owner_name)
            conn.execute(
                sql.SQL(
                    "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public "
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}"
                ).format(owner_ident, role_ident)
            )
            conn.execute(
                sql.SQL(
                    "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public "
                    "GRANT USAGE, SELECT ON SEQUENCES TO {}"
                ).format(owner_ident, role_ident)
            )

        audit_table_exists = conn.execute(
            "SELECT to_regclass('public.audit_logs') IS NOT NULL"
        ).fetchone()
        audit_enforced = bool(audit_table_exists and audit_table_exists[0])
        if audit_enforced:
            conn.execute(
                sql.SQL("REVOKE ALL ON TABLE public.audit_logs FROM PUBLIC, {}").format(role_ident)
            )
            conn.execute(
                sql.SQL("GRANT SELECT, INSERT ON TABLE public.audit_logs TO {}").format(role_ident)
            )

        conn.commit()

    return {
        "status": "provisioned",
        "role": runtime_role,
        "created": created,
        "scram_sha256_hashed": True,
        "audit_logs_append_only_enforced": audit_enforced,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Provision or rotate the least-privilege LabSense PostgreSQL runtime role."
    )
    parser.add_argument(
        "--admin-url-env",
        default="ADMIN_DATABASE_URL",
        help="Environment variable holding privileged migration/owner DB URL.",
    )
    parser.add_argument("--runtime-role", default="labsense_app")
    parser.add_argument("--password-env", default="LABSENSE_DB_APP_PASSWORD")
    parser.add_argument("--password-file", default=None)
    parser.add_argument("--password-stdin", action="store_true")
    parser.add_argument("--allow-weak-dev-password", action="store_true")
    args = parser.parse_args(argv)

    load_managed_secrets_if_configured()

    admin_url = os.environ.get(args.admin_url_env, "").strip()
    if not admin_url:
        print(
            json.dumps(
                {
                    "status": "error",
                    "detail": f"Missing privileged database URL env var: {args.admin_url_env}",
                }
            ),
            file=sys.stderr,
        )
        return 1

    try:
        runtime_password = resolve_runtime_password(
            password_file=args.password_file,
            read_stdin=args.password_stdin,
            password_env=args.password_env,
            allow_weak_dev_password=args.allow_weak_dev_password,
        )
        result = provision_runtime_role(
            admin_database_url=admin_url,
            runtime_role=args.runtime_role,
            runtime_password=runtime_password,
        )
    except Exception as exc:
        print(
            json.dumps({"status": "error", "detail": str(exc)}),
            file=sys.stderr,
        )
        return 1

    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
