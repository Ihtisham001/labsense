# LabSense Release Candidate Deployment Guide (Milestone 07C)

This document captures the Milestone 07C **Release Candidate Finalization** hardening, reproducible deployment bundle assembly, and exact staging deployment procedure.

---

## 1. Milestone 07C Hardening Fixes Applied

1. **AWS Secrets Manager Compose & Migration Compatibility**:
   - [`docker-compose.staging.yml`](../docker-compose.staging.yml) no longer blocks Compose interpolation when `AUTH_JWT_SECRET`, `AUTH_MFA_ENCRYPTION_KEY`, `INTEGRATION_SECRET_ENCRYPTION_KEY`, or `INBOUND_QUARANTINE_ENCRYPTION_KEY` are intentionally omitted from host environment variables for `SECRETS_PROVIDER=aws_secrets_manager`. Application startup still fails closed in `app/core/config.py` (`ValidationError`) if any secret remains empty, weak, placeholder, or reused across domains.
   - [`secrets.py`](../backend/app/core/secrets.py) now includes `APP_DB_PASSWORD` and `MIGRATION_DATABASE_URL` in `MANAGED_RUNTIME_SECRET_KEYS`.
   - [`provision_db_runtime_role.py`](../backend/scripts/provision_db_runtime_role.py) calls `load_managed_secrets_if_configured()` before resolving `ADMIN_DATABASE_URL` / `MIGRATION_DATABASE_URL`.
   - [`alembic/env.py`](../backend/alembic/env.py) normalizes empty `MIGRATION_DATABASE_URL` strings and falls back cleanly to `ADMIN_DATABASE_URL` before `settings.database_url`.
2. **Same-Origin Reverse-Proxy Frontend URL Fix**:
   - [`api.ts`](../frontend/src/lib/api.ts) preserves explicit empty `NEXT_PUBLIC_API_BASE_URL=""` builds (`rawApiBaseUrl !== undefined`) so a single frontend container image can route relative `/api/v1/...` requests cleanly through [`nginx.staging.conf`](../infrastructure/staging/nginx.staging.conf) without falling back to `http://localhost:8000`.
3. **CI Preflight Integration**:
   - [`ci.yml`](../.github/workflows/ci.yml) runs `python scripts/verify_cloud_staging_preflight.py` in `lint-static-analysis` alongside Ruff, Gitleaks, `--require-hashes` lockfile install, `tesseract-ocr` installation, `pip-audit --strict`, `npm audit`, and Trivy scans.

---

## 2. Reproducible Release-Candidate Deployment Package

Build and checksum-verify a self-contained staging deployment bundle (written under `.gitignore`-excluded `dist/`):

```bash
backend/.venv/bin/python backend/scripts/package_release_candidate.py --tag 07c-rc1
backend/.venv/bin/python backend/scripts/package_release_candidate.py --verify dist/labsense-rc-07c-rc1
```

The package outputs `dist/labsense-rc-07c-rc1/` and deterministic `dist/labsense-rc-07c-rc1.tar.gz` containing:
- Compose overlays (`docker-compose.yml`, `docker-compose.staging.yml`, `docker-compose.staging-tls.yml`)
- Dockerfiles + hash/lock files (`backend/Dockerfile`, `backend/requirements.lock`, `frontend/Dockerfile`, `frontend/package-lock.json`)
- Alembic configuration & migrations (`backend/alembic.ini`, `backend/alembic/`)
- Cloud & staging infrastructure templates (`infrastructure/aws/*.json`, `infrastructure/staging/nginx.staging.conf`, `infrastructure/postgres/init.sql`, `.env.staging.example`)
- Operational DR, preflight, provisioning, and AWS verification scripts (`backend/scripts/`)
- Verification manifest & integrity digests (`MANIFEST.json`, `SHA256SUMS`)

Secrets (`.env`), private keys/certificates (`*.pem`, `*.key`, `*.crt`, `certs/`), and runtime dependencies are strictly rejected from the bundle.

---

## 3. Private Staging Deployment Runbook (When Cloud Credentials Are Authorized)

1. **Pre-deploy verification**: Confirm `ci.yml` jobs `1`–`6` pass remotely and verify the RC bundle (`package_release_candidate.py --verify ...`).
2. **Provision cloud prerequisites**: Private VPC/subnets/security groups, ACM/internal CA certs mounted at `${TLS_CERT_DIR}`, KMS CMKs, private versioned S3 buckets, Secrets Manager runtime bundle, RDS PostgreSQL 16 (TLS `verify-full`), ElastiCache Redis (`rediss://`), and SMTP relay.
3. **Pre-deploy PostgreSQL snapshot** (for upgrades):
   ```bash
   python backend/scripts/postgres_backup_dr.py backup --encrypt
   ```
4. **Provision runtime DB role & apply forward migrations (`0001`–`0021`)**:
   ```bash
   python backend/scripts/provision_db_runtime_role.py --admin-url-env MIGRATION_DATABASE_URL --password-env APP_DB_PASSWORD
   alembic upgrade head
   ```
5. **Deploy hardened staging stack behind Nginx TLS edge**:
   ```bash
   docker compose --profile security -f docker-compose.yml -f docker-compose.staging.yml -f docker-compose.staging-tls.yml up -d --wait
   ```
6. **Verify live staging controls**:
   - Probe `GET https://staging.labsense.internal/live` (`200`) and `GET https://staging.labsense.internal/ready` (`200`, `alembic_revision: 0021_residual_security`, `malware_scanner: clamav_active`).
   - Run `python backend/scripts/verify_aws_s3_kms.py --require-live`.
   - Execute rollback by reverting `IMAGE_TAG` (and restoring pre-deploy DB dump into a clean database if schema rollback is ever required).
