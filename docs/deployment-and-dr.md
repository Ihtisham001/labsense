# LabSense Production Deployment & Disaster Recovery Readiness (Milestone 06E.1)

This guide covers LabSense's production configuration controls, persistent storage hardening, PostgreSQL backup/recovery drills, operational readiness endpoints, and an honest accounting of what has been verified locally versus what requires external cloud infrastructure.

> **Important Notice:** LabSense is an informational/analytical clinical data platform using synthetic records during development. LabSense is **not** HIPAA-certified, SOC 2 audited, HITRUST certified, or cleared as a medical device, and must not be deployed with real patient data without independent organizational compliance verification and external cloud security provisioning.

---

## 1. Local Development Setup

- **Default Local Compose Stack (6 core services):**
  ```bash
  docker compose up -d --build --wait
  ```
  Starts `postgres` (`postgres:16-alpine`), `redis` (`redis:7-alpine`, internal network only, AOF enabled), `backend` (FastAPI + Alembic `0001`–`0021`), `celery-worker`, `celery-beat`, and `frontend` (Next.js).
- **Optional Profiles (Disabled in Default Stack):**
  - Malware Scanning: `MALWARE_SCANNER_BACKEND=clamav docker compose --profile security up -d --wait` (`clamav` internal port `3310`).
  - Local S3-Compatible Testing: `docker compose --profile storage up -d --wait minio` (Chainguard MinIO pinned by SHA-256 digest on `127.0.0.1:9000` / `9001`).
  - External FHIR / SMART Sandbox Testing: `docker compose --profile smart-sandbox up -d --wait`.

---

## 2. Strict Production Startup Configuration (`app/core/config.py`)

When `ENVIRONMENT=production`, Pydantic `Settings` fails closed at startup unless **all** of the following hold:

1. **Cryptographic Secrets Separation & Strength:**
   - `AUTH_JWT_SECRET`, `AUTH_MFA_ENCRYPTION_KEY`, `INTEGRATION_SECRET_ENCRYPTION_KEY`, and `INBOUND_QUARANTINE_ENCRYPTION_KEY` must all be explicitly set, `>= 32` high-entropy characters, free of placeholder prefixes (`change_me*`, `dev-only-*`), and **mutually distinct**.
   - Key rotation maps (`*_PREVIOUS_ENCRYPTION_KEYS`) must not reuse placeholder secrets or the currently active key.
2. **PostgreSQL & Transport Security:**
   - `DATABASE_URL` must use PostgreSQL (never SQLite), non-placeholder credentials, non-localhost host, and `sslmode=require|verify-ca|verify-full` unless `DB_ALLOW_INSECURE_TRANSPORT=true` is explicitly set for an internal VPC SSL-terminating proxy.
   - Runtime backend/worker services should connect using the least-privilege `labsense_app` role (migration `0017` + pre-migration bootstrap `provision_db_runtime_role.py`), keeping DDL/migration owner credentials separate.
   - **Pre-Migration & Existing-Installation Role Bootstrap (No Hardcoded Passwords):**
     Run `python backend/scripts/provision_db_runtime_role.py --admin-url-env ADMIN_DATABASE_URL` with `LABSENSE_DB_APP_PASSWORD` (or `SECRETS_PROVIDER=aws_secrets_manager`) **before** `alembic upgrade head` on fresh installs (so migration `0017` sees `labsense_app` already exists and never sets its local fallback password), or run it on existing installs to rotate the runtime role cleanly via a client-computed `SCRAM-SHA-256` verifier (never sending plaintext passwords in SQL logs or shell `argv`).
   - Audit immutability enforces row-level `BEFORE UPDATE OR DELETE` (`0016`), least-privilege `SELECT, INSERT` grants for `labsense_app` (`0017`), and statement-level owner-blocking `BEFORE TRUNCATE ON audit_logs` (`0021`).
3. **Redis & Celery Hardening:**
   - Requires `OCR_PROCESSING_BACKEND=celery_redis` and `RATE_LIMIT_BACKEND=redis`.
   - Prohibits `RATE_LIMIT_REDIS_FAIL_OPEN=true`, `CELERY_TASK_ALWAYS_EAGER=true`, and `REDIS` URLs without password authentication.
   - Requires `rediss://` TLS transport unless `REDIS_ALLOW_INSECURE_TRANSPORT=true`.
   - Redis port `6379` is never published externally (`expose` only on internal Docker network).
4. **Object Storage (`DOCUMENT_STORAGE_BACKEND`):**
   - Requires `DOCUMENT_STORAGE_BACKEND=s3_compatible` (`local_filesystem` and `s3_unconfigured` are rejected in `production`).
   - Prohibits `DOCUMENT_STORAGE_SSE_ALGORITHM=none`, placeholder S3 credentials (`minioadmin` / `change_me`), and non-`https://` custom `DOCUMENT_STORAGE_ENDPOINT_URL`.
5. **Malware Scanner & Delivery:**
   - Requires `MALWARE_SCANNER_BACKEND=clamav` and `MALWARE_SCANNER_FAIL_OPEN=false`.
   - Requires `EMAIL_PROVIDER=smtp` (`SMTP_USE_TLS=true`) and `INVITATION_DELIVERY_PROVIDER=email`.
6. **TLS, Cookies & CORS:**
   - Prohibits `AUTH_COOKIE_SECURE=false`, wildcard `*` CORS, and any non-`https://` entry in `CORS_ORIGINS`, `FRONTEND_BASE_URL`, or `INTEGRATION_ALLOWED_REDIRECT_URIS`.
   - Prohibits `INTEGRATION_ALLOW_SANDBOX_URLS=true`.

Startup diagnostics (`Settings.safe_diagnostics_summary()`) log strictly non-secret configuration flags—never passwords, encryption keys, or credentialed URLs.

---

## 3. Secrets Management Requirements

- Store `AUTH_JWT_SECRET`, `AUTH_MFA_ENCRYPTION_KEY`, `INTEGRATION_SECRET_ENCRYPTION_KEY`, `INBOUND_QUARANTINE_ENCRYPTION_KEY`, PostgreSQL/Redis passwords, AI API keys, and backup encryption keys in an external KMS / Secrets Manager (e.g., AWS Secrets Manager, Vault). Never commit `.env` or secret files.
- Perform symmetric key rotation by assigning a new `*_KEY_ID` + active key while placing the previous secret into `*_PREVIOUS_ENCRYPTION_KEYS` until historical ciphertexts are re-encrypted or expired.

---

## 4. Object Storage Configuration (`app/core/storage.py`)

- **Production Target (AWS S3 SSE-KMS):**
  - `DOCUMENT_STORAGE_BACKEND=s3_compatible`
  - `DOCUMENT_STORAGE_USE_IAM_ROLE=true` (recommended over static keys)
  - `DOCUMENT_STORAGE_SSE_ALGORITHM=aws:kms`
  - `DOCUMENT_STORAGE_KMS_KEY_ID=<kms-key-arn>`
  - `DOCUMENT_STORAGE_REQUIRE_KMS=true`
  - Enforce S3 Block Public Access, bucket encryption policy, versioning, and private VPC endpoint at infrastructure provisioning time.
- **Adapter Controls Enforced in Code:**
  - Randomized opaque object keys (`org/<org>/patient/<patient>/YYYY/MM/<doc_id>_<nonce>.<ext>`) with strict path-traversal rejection.
  - `ContentLength` validation, `document_max_file_size_bytes` enforcement, and SHA-256 checksum verification (`Metadata["sha256"]`) during streaming download.
  - Archival sets `labsense_archived=true` object tags; physical deletion occurs only during retention cleanup when `DOCUMENT_PHYSICAL_PURGE_ENABLED=true` AND `legal_hold=false`.

---

## 5. PostgreSQL Backup & Disaster Recovery (`backend/scripts/postgres_backup_dr.py`)

### Repeatably Creating and Verifying Backups
```bash
# 1. Create consistent MVCC custom-format backup (+ AES-256-GCM encryption + SHA-256 manifest)
python backend/scripts/postgres_backup_dr.py backup \
  --database-url "$ADMIN_DATABASE_URL" \
  --output-dir /var/backups/labsense \
  --encryption-key "$BACKUP_ENCRYPTION_KEY"

# 2. Verify SHA-256 + restore into an isolated scratch DB (never touches live DB)
python backend/scripts/postgres_backup_dr.py verify-restore \
  --database-url "$ADMIN_DATABASE_URL" \
  --backup-file /var/backups/labsense/labsense_labsense_db_<timestamp>.dump.enc \
  --encryption-key "$BACKUP_ENCRYPTION_KEY"
```

### Recovery & Backup Boundaries (Critical)
- **What PostgreSQL backups restore:** schema + Alembic head revision, organizations, memberships, users, MFA/session states, patients, consents, document/quarantine metadata, verified `laboratory_reports` / `test_results`, longitudinal PDF metadata, AI summaries, FHIR export/transfer tracking, and immutable `audit_logs` + `trg_audit_logs_immutable`.
- **What CANNOT be restored from PostgreSQL backup alone:**
  1. Encrypted medical documents and raw `.fhir.enc` inbound quarantine payloads persisted in S3/filesystem object storage (must have S3 bucket versioning/cross-region replication).
  2. External KMS/Secrets Manager keys (`AUTH_MFA_ENCRYPTION_KEY`, `INTEGRATION_SECRET_ENCRYPTION_KEY`, `INBOUND_QUARANTINE_ENCRYPTION_KEY`, `BACKUP_ENCRYPTION_KEY`)—without these, encrypted DB/quarantine ciphertexts cannot be decrypted.
  3. Ephemeral Redis keys (sliding-window rate-limit counters, active Celery queue messages prior to DB recovery reconciliation, and Beat heartbeat keys).

---

## 6. Health & Readiness Monitoring (`app/services/health_service.py`)

- `GET /live`: fast process liveness probe (`200 {"status": "alive", ...}`).
- `GET /health` and `GET /api/v1/system/health`: non-fatal liveness + PostgreSQL ping (`status="ok"|"degraded"`).
- `GET /ready` and `GET /api/v1/system/ready`: strict non-PHI dependency readiness returning **`200 ready`** only when **all** required components pass, and **`503 not_ready`** if any required dependency fails:
  - `database` (`SELECT 1`)
  - `migrations` (`alembic_version` equals script head `0021_residual_security`)
  - `object_storage` (`head_bucket` / writable directory probe)
  - `redis_broker` (`PING` when `celery_redis` or `rate_limit_backend=redis`)
  - `celery_workers` (`active_workers >= 1` when `celery_redis`)
  - `celery_beat` (`active` once `labsense:beat:last_execution` recorded, or `scheduled_pending` while broker healthy; `unavailable` on broker failure)
  - `malware_scanner` (`clamav_active` required when `MALWARE_SCANNER_BACKEND=clamav`)

---

## 7. Staging Compose Overlay, CI/CD & Rollback Procedures

- **Hardened Private Staging Overlay ([`docker-compose.staging.yml`](../docker-compose.staging.yml) + [`docker-compose.staging-tls.yml`](../docker-compose.staging-tls.yml)):**
  - Removes host port publishing on `postgres` and `redis` (`ports: !reset []`), runs `backend` and `frontend` bound solely to `127.0.0.1` (or behind [`nginx.staging.conf`](../infrastructure/staging/nginx.staging.conf) TLS termination), sets `no-new-privileges:true` and container memory limits, and wires `SECRETS_PROVIDER` (`env` or `aws_secrets_manager`), `AUTH_MFA_ENCRYPTION_KEY`, `INBOUND_QUARANTINE_ENCRYPTION_KEY`, `INTEGRATION_SECRET_ENCRYPTION_KEY`, `S3`/`KMS`, and `SMTP` parameters into `backend`, `celery-worker`, and `celery-beat`.
- **Staged CI/CD Pipeline ([`ci.yml`](../.github/workflows/ci.yml)):**
  - Pins every third-party GitHub Action to verified 40-character commit SHAs, installs hash-pinned [`requirements.lock`](../backend/requirements.lock) (`--require-hashes`), runs Gitleaks ([`.gitleaks.toml`](../.gitleaks.toml)), Ruff lint + Compose validation, PostgreSQL 16 + Redis + Alembic + Pytest, Frontend lint/typecheck/tests/build, Python/Node dependency audits (`pip-audit`/`npm audit`), digest-pinned Docker builds, and Trivy (`CRITICAL,HIGH`) image scans.
  - Stages `7`–`8` (`staging-deploy-prepare` & `staging-post-deploy-verify`) trigger **only manually** (`workflow_dispatch` + `environment: staging` approval gate) using GitHub OIDC (`aws-actions/configure-aws-credentials`) without static cloud keys, never automatically deploy production, and never auto-merge pull requests.
- **Controlled AWS S3 + KMS, Backup IAM & Secrets Manager Verification:**
  - IAM/Bucket/KMS baseline policy: [`iam-s3-kms-least-privilege.json`](../infrastructure/aws/iam-s3-kms-least-privilege.json), DB backup/restore policy: [`iam-backup-restore-least-privilege.json`](../infrastructure/aws/iam-backup-restore-least-privilege.json), and KMS CMK key policy: [`kms-key-policy.json`](../infrastructure/aws/kms-key-policy.json). See [`staging-preparation-07a.md`](./staging-preparation-07a.md) and [`release-candidate-07c.md`](./release-candidate-07c.md) for the complete staging network, TLS, RC packaging, external integrations, and DR readiness guide.
  - Controlled AWS integration test script: `python backend/scripts/verify_aws_s3_kms.py` (checks Block Public Access, bucket versioning, `aws:kms`, `SSEKMSKeyId`, anonymous `403`, and round-trip SHA-256; reports `PENDING_AWS_CREDENTIALS` cleanly when AWS credentials are unavailable).
  - Secrets loader ([`secrets.py`](../backend/app/core/secrets.py)): supports `SECRETS_PROVIDER=aws_secrets_manager` loading JSON key bundles at startup without logging plaintext keys.
- **Deployment & Rollback Safety:**
  1. Take a pre-deploy backup (`postgres_backup_dr.py backup`) and tag immutable release images (`staging-v1`, `staging-v2`).
  2. Run forward-only `alembic upgrade head` (never alter historical `0001`–`0021`).
  3. Roll out containers and gate traffic on `GET /live` + `GET /ready` (`200 ready`).
  4. On failed `/ready` check or unhealthy container, redeploy the previous immutable `IMAGE_TAG` (`docker compose ... up -d --wait`) and, if schema rollback is needed, restore the pre-deploy `pg_dump` snapshot into a clean database instead of running destructive automatic `alembic downgrade`.
- **Incident Recovery:**
  - **Broker / Worker interruption:** Restart Redis (`appendonly yes`) and `celery-worker`; call organization-scoped `POST /api/v1/organizations/{org_id}/inbound-fhir/jobs/recover` and `/ocr/recover` (`FOR UPDATE SKIP LOCKED` safe under concurrent backends).
  - **Compromised Inbound Signing Secret:** Disable integration immediately (`is_active=false`) or rotate secret via `POST .../inbound/configure` (revoked integrations fail queued tasks cleanly).
  - **ClamAV / Storage Outage:** Both fail closed (`503`), preventing unscanned uploads or corrupted document commits; `/ready` immediately transitions to `503 not_ready`.

---

## 8. Honest Verification Matrix

| Control / Component | Verified Locally (Milestone 06D.2 – 06E.2) | Requires External Cloud / Infrastructure |
| --- | --- | --- |
| Strict `Settings(environment="production")` rejections | Automated pytest suite (`test_production_readiness_06e1.py`) | Real KMS/Secrets Manager secret injection |
| Managed Secrets Manager loader & separation check | Mocked boto3 `SecretsManager` test (`secrets.py`) | Live AWS Secrets Manager ARN & IAM OIDC role |
| PostgreSQL roles (`labsense_app`) & `audit_logs` immutability | Live Docker PostgreSQL 16 + pytest + staging overlay (`ports: !reset []`) | Cloud RDS IAM/SSL CA certificate rotation |
| Encrypted `pg_dump` backup + isolated `pg_restore` drill | Live Docker PostgreSQL 16 (`labsense_dr_verify_*` & staging rehearsal) | Automated off-site S3 backup storage & WAL PITR |
| S3-compatible private bucket, SHA-256 integrity, delete, legal hold, outage probe | Live local Chainguard MinIO (`sse_algorithm="none"`) & mock HTTPS KMS test | Real AWS S3 + AWS KMS (`verify_aws_s3_kms.py` with live AWS creds) |
| ClamAV clean/EICAR/timeout/oversize/outage | Live Docker `clamav/clamav:stable` + staging rehearsal | Managed production AV updates (`freshclam` egress) |
| Redis / Celery Worker / Celery Beat scheduling & rollback drill | Live Docker staging overlay (`staging-v1` -> outage -> rollback -> `/ready` 200) | `rediss://` TLS certificates, GitHub runner OIDC, SMTP TLS relay, Trivy cloud run |
