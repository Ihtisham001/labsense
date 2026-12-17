"""Repeatable PostgreSQL backup, integrity verification, and isolated restore drill tool.

Creates consistent compressed custom-format (`-Fc`) pg_dump archives with 0600 file permissions
and SHA-256 verification manifests, optional AES-256-GCM encryption at rest, and automated restore
verification into a temporary separate database (NEVER overwriting the active database).

Never prints database passwords, encryption keys, or connection strings with credentials.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import shutil
import subprocess
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import create_engine, text

CRITICAL_TABLES = (
    "organizations",
    "users",
    "patients",
    "patient_consents",
    "medical_documents",
    "laboratory_reports",
    "test_results",
    "inbound_fhir_ingestion_jobs",
    "audit_logs",
)

EXPECTED_ALEMBIC_HEAD = "0021_residual_security"


def _find_pg_binary(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    homebrew_candidate = Path("/opt/homebrew/opt/libpq/bin") / name
    if homebrew_candidate.is_file():
        return str(homebrew_candidate)
    usr_candidate = Path("/usr/local/opt/libpq/bin") / name
    if usr_candidate.is_file():
        return str(usr_candidate)
    raise RuntimeError(f"Required PostgreSQL client binary '{name}' not found on PATH.")


def _server_major_version(database_url: str) -> int | None:
    try:
        eng = create_engine(database_url, future=True)
        try:
            with eng.connect() as conn:
                ver_num = int(conn.execute(text("SHOW server_version_num")).scalar_one())
                return ver_num // 10000
        finally:
            eng.dispose()
    except Exception:
        return None


def _local_pg_major(binary_path: str) -> int | None:
    try:
        out = subprocess.check_output([binary_path, "--version"], text=True).strip()
        # e.g. "pg_dump (PostgreSQL) 18.1"
        for token in out.split():
            if token and token[0].isdigit():
                return int(token.split(".", 1)[0])
    except Exception:
        return None
    return None


def _run_pg_dump(
    *,
    pg: dict[str, str],
    out_file: Path,
    database_url: str,
) -> None:
    server_major = _server_major_version(database_url)
    pg_dump_bin = _find_pg_binary("pg_dump")
    local_major = _local_pg_major(pg_dump_bin)

    # Use matching server binary inside Docker if host libpq is newer (e.g. PG 18 vs PG 16)
    if (
        server_major is not None
        and local_major is not None
        and local_major != server_major
        and pg["host"] in {"localhost", "127.0.0.1"}
    ):
        compose_root = Path(__file__).resolve().parents[2]
        res = subprocess.run(
            [
                "docker",
                "compose",
                "exec",
                "-T",
                "-e",
                f"PGPASSWORD={pg['password']}",
                "postgres",
                "pg_dump",
                "-U",
                pg["user"],
                "-d",
                pg["database"],
                "--format=custom",
                "--compress=6",
                "--no-owner",
                "--no-acl",
            ],
            cwd=str(compose_root),
            check=True,
            capture_output=True,
        )
        out_file.write_bytes(res.stdout)
        return

    env = os.environ.copy()
    env["PGPASSWORD"] = pg["password"]
    subprocess.run(
        [
            pg_dump_bin,
            "--host",
            pg["host"],
            "--port",
            pg["port"],
            "--username",
            pg["user"],
            "--dbname",
            pg["database"],
            "--format=custom",
            "--compress=6",
            "--no-owner",
            "--no-acl",
            "--file",
            str(out_file),
        ],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


def _run_pg_restore(
    *,
    pg: dict[str, str],
    target_db: str,
    restore_file: Path,
    database_url: str,
) -> None:
    server_major = _server_major_version(database_url)
    pg_restore_bin = _find_pg_binary("pg_restore")
    local_major = _local_pg_major(pg_restore_bin)

    if (
        server_major is not None
        and local_major is not None
        and local_major != server_major
        and pg["host"] in {"localhost", "127.0.0.1"}
    ):
        compose_root = Path(__file__).resolve().parents[2]
        subprocess.run(
            [
                "docker",
                "compose",
                "exec",
                "-T",
                "-e",
                f"PGPASSWORD={pg['password']}",
                "postgres",
                "pg_restore",
                "-U",
                pg["user"],
                "-d",
                target_db,
                "--no-owner",
                "--no-acl",
                "--exit-on-error",
            ],
            cwd=str(compose_root),
            input=restore_file.read_bytes(),
            check=True,
            capture_output=True,
        )
        return

    env = os.environ.copy()
    env["PGPASSWORD"] = pg["password"]
    subprocess.run(
        [
            pg_restore_bin,
            "--host",
            pg["host"],
            "--port",
            pg["port"],
            "--username",
            pg["user"],
            "--dbname",
            target_db,
            "--no-owner",
            "--no-acl",
            "--exit-on-error",
            str(restore_file),
        ],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


def _parse_pg_url(db_url: str) -> dict[str, str]:
    normalized = db_url.replace("postgresql+psycopg://", "postgresql://", 1)
    parsed = urlsplit(normalized)
    if not parsed.scheme.startswith("postgresql") or not parsed.hostname:
        raise ValueError("DATABASE_URL must be a valid PostgreSQL connection URI.")
    return {
        "host": parsed.hostname,
        "port": str(parsed.port or 5432),
        "user": parsed.username or "postgres",
        "password": parsed.password or "",
        "database": parsed.path.lstrip("/") or "postgres",
    }


def _derive_backup_key(master_key: str) -> bytes:
    if len(master_key.strip()) < 32:
        raise ValueError("Backup encryption key must be at least 32 characters.")
    return HKDF(
        algorithm=SHA256(),
        length=32,
        salt=b"labsense-pg-backup-v1",
        info=b"pg_dump-aes256-gcm",
    ).derive(master_key.encode("utf-8"))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def encrypt_backup_file(src_dump: Path, dst_enc: Path, master_key: str) -> Path:
    """Encrypt backup archive using authenticated AES-256-GCM and restricted 0600 mode."""
    key = _derive_backup_key(master_key)
    nonce = secrets.token_bytes(12)
    plaintext = src_dump.read_bytes()
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, b"labsense-backup-v1")
    dst_enc.write_bytes(b"LSBK1" + nonce + ciphertext)
    os.chmod(dst_enc, 0o600)
    return dst_enc


def decrypt_backup_file(src_enc: Path, dst_dump: Path, master_key: str) -> Path:
    raw = src_enc.read_bytes()
    if len(raw) < 17 or not raw.startswith(b"LSBK1"):
        raise ValueError("Invalid encrypted backup envelope.")
    key = _derive_backup_key(master_key)
    nonce = raw[5:17]
    ciphertext = raw[17:]
    plaintext = AESGCM(key).decrypt(nonce, ciphertext, b"labsense-backup-v1")
    dst_dump.write_bytes(plaintext)
    os.chmod(dst_dump, 0o600)
    return dst_dump


def write_checksum_manifest(artifact: Path) -> Path:
    digest = sha256_file(artifact)
    manifest = artifact.with_name(f"{artifact.name}.sha256")
    manifest.write_text(f"{digest}  {artifact.name}\n", encoding="utf-8")
    os.chmod(manifest, 0o600)
    return manifest


def verify_checksum_manifest(artifact: Path) -> str:
    manifest = artifact.with_name(f"{artifact.name}.sha256")
    if not manifest.is_file():
        raise FileNotFoundError(f"Checksum manifest missing for {artifact.name}")
    recorded = manifest.read_text(encoding="utf-8").strip().split()[0]
    actual = sha256_file(artifact)
    if recorded != actual:
        raise ValueError(
            f"Backup checksum verification failed for {artifact.name}: "
            f"expected {recorded[:12]}..., got {actual[:12]}..."
        )
    return actual


def create_backup(
    *,
    database_url: str,
    output_dir: Path,
    encryption_key: str | None = None,
) -> tuple[Path, Path]:
    """Create a consistent MVCC snapshot pg_dump archive and SHA-256 verification file."""
    pg = _parse_pg_url(database_url)
    output_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(output_dir, 0o700)

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    raw_dump = output_dir / f"labsense_{pg['database']}_{stamp}.dump"

    _run_pg_dump(pg=pg, out_file=raw_dump, database_url=database_url)
    os.chmod(raw_dump, 0o600)

    if encryption_key:
        enc_path = output_dir / f"{raw_dump.name}.enc"
        encrypt_backup_file(raw_dump, enc_path, encryption_key)
        raw_dump.unlink(missing_ok=True)
        manifest = write_checksum_manifest(enc_path)
        return enc_path, manifest

    manifest = write_checksum_manifest(raw_dump)
    return raw_dump, manifest


def verify_restore_to_isolated_db(
    *,
    source_database_url: str,
    backup_artifact: Path,
    encryption_key: str | None = None,
) -> dict[str, object]:
    """Verify checksum and restore archive into a fresh temporary scratch database."""
    checksum = verify_checksum_manifest(backup_artifact)
    pg = _parse_pg_url(source_database_url)

    temp_db_name = f"labsense_dr_verify_{uuid.uuid4().hex[:8]}"
    base_url = f"postgresql+psycopg://{pg['user']}:{pg['password']}@{pg['host']}:{pg['port']}"
    admin_engine = create_engine(f"{base_url}/postgres", isolation_level="AUTOCOMMIT", future=True)
    source_engine = create_engine(
        f"{base_url}/{pg['database']}", future=True
    )
    restore_engine = create_engine(f"{base_url}/{temp_db_name}", future=True)

    source_counts: dict[str, int] = {}
    restored_counts: dict[str, int] = {}
    alembic_rev: str | None = None
    audit_trigger_blocked = False

    with tempfile.TemporaryDirectory(prefix="labsense_dr_") as tmp_dir:
        restore_file = backup_artifact
        if backup_artifact.name.endswith(".enc"):
            if not encryption_key:
                raise ValueError("Encrypted backup requires decryption key.")
            dec_path = Path(tmp_dir) / "decrypted.dump"
            decrypt_backup_file(backup_artifact, dec_path, encryption_key)
            restore_file = dec_path

        try:
            with admin_engine.connect() as conn:
                conn.execute(text(f'CREATE DATABASE "{temp_db_name}"'))
            with restore_engine.connect() as conn:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS pgcrypto"))
                conn.commit()

            _run_pg_restore(
                pg=pg,
                target_db=temp_db_name,
                restore_file=restore_file,
                database_url=source_database_url,
            )

            with source_engine.connect() as s_conn, restore_engine.connect() as r_conn:
                alembic_rev = r_conn.execute(
                    text("SELECT version_num FROM alembic_version LIMIT 1")
                ).scalar_one_or_none()
                if alembic_rev != EXPECTED_ALEMBIC_HEAD:
                    raise AssertionError(
                        f"Restored alembic_version {alembic_rev!r} != {EXPECTED_ALEMBIC_HEAD!r}"
                    )

                for table in CRITICAL_TABLES:
                    s_cnt = int(s_conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())
                    r_cnt = int(r_conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())
                    source_counts[table] = s_cnt
                    restored_counts[table] = r_cnt
                    if r_cnt < s_cnt:
                        raise AssertionError(
                            f"Row count regression in restored '{table}': {r_cnt} < {s_cnt}"
                        )

                # Confirm audit_logs immutability trigger survived pg_restore
                has_trg = r_conn.execute(
                    text(
                        "SELECT count(*) FROM pg_trigger "
                        "WHERE tgname = 'trg_audit_logs_immutable'"
                    )
                ).scalar_one()
                if int(has_trg) != 1:
                    raise AssertionError("Restored DB missing trg_audit_logs_immutable trigger.")

                has_audit = restored_counts["audit_logs"] > 0
                if has_audit:
                    try:
                        r_conn.execute(
                            text(
                                "UPDATE audit_logs SET outcome = 'tampered' "
                                "WHERE id = (SELECT id FROM audit_logs LIMIT 1)"
                            )
                        )
                    except Exception:
                        r_conn.rollback()
                        audit_trigger_blocked = True
                else:
                    audit_trigger_blocked = True
                if not audit_trigger_blocked:
                    raise AssertionError("Immutable audit trigger did not block UPDATE on restore!")
        finally:
            restore_engine.dispose()
            source_engine.dispose()
            with admin_engine.connect() as conn:
                conn.execute(text(f'DROP DATABASE IF EXISTS "{temp_db_name}" WITH (FORCE)'))
            admin_engine.dispose()

    return {
        "verified_sha256": checksum,
        "restored_db_tested": temp_db_name,
        "alembic_revision": alembic_rev,
        "source_counts": source_counts,
        "restored_counts": restored_counts,
        "audit_trigger_enforced": audit_trigger_blocked,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="LabSense PostgreSQL Backup & Restore Drill")
    sub = parser.add_subparsers(dest="command", required=True)

    p_bak = sub.add_parser("backup", help="Create a verified PostgreSQL backup")
    p_bak.add_argument(
        "--database-url",
        default=os.environ.get(
            "DATABASE_URL",
            "postgresql+psycopg://labsense_user:change_me_local_dev_password@localhost:5452/labsense_db",
        ),
    )
    p_bak.add_argument("--output-dir", default="/tmp/labsense-dr-backups")
    p_bak.add_argument("--encryption-key", default=os.environ.get("BACKUP_ENCRYPTION_KEY"))

    p_res = sub.add_parser("verify-restore", help="Verify checksum and restore into scratch DB")
    p_res.add_argument(
        "--database-url",
        default=os.environ.get(
            "DATABASE_URL",
            "postgresql+psycopg://labsense_user:change_me_local_dev_password@localhost:5452/labsense_db",
        ),
    )
    p_res.add_argument("--backup-file", required=True)
    p_res.add_argument("--encryption-key", default=os.environ.get("BACKUP_ENCRYPTION_KEY"))

    args = parser.parse_args()
    if args.command == "backup":
        artifact, manifest = create_backup(
            database_url=args.database_url,
            output_dir=Path(args.output_dir),
            encryption_key=args.encryption_key,
        )
        print(f"BACKUP_CREATED artifact={artifact} manifest={manifest}")
    elif args.command == "verify-restore":
        summary = verify_restore_to_isolated_db(
            source_database_url=args.database_url,
            backup_artifact=Path(args.backup_file),
            encryption_key=args.encryption_key,
        )
        print(f"RESTORE_VERIFICATION_PASSED {summary}")


if __name__ == "__main__":
    main()
