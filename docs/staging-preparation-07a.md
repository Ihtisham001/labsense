# LabSense Controlled Staging Preparation Guide (Milestone 07A)

This document details the Milestone 07A operational controls preparing LabSense for a **controlled, private staging deployment**. It strictly separates controls verified locally from external cloud/CI steps that require live AWS credentials or GitHub-hosted runners.

---

## 1. Dependency & Supply-Chain Security

- **Python hash-pinned lockfile (`backend/requirements.lock`)**:
  - Generated from `backend/requirements.txt` resolving 81 direct and transitive runtime packages.
  - Every entry includes PyPI SHA-256 digests (`--hash=sha256:...`) across platform wheels and sdists.
  - Installed in both `backend/Dockerfile` and `.github/workflows/ci.yml` with `pip install --require-hashes --no-deps -r requirements.lock`.
- **Frontend lockfile (`frontend/package-lock.json`)**:
  - Verified with `npm ci --dry-run` and built inside `frontend/Dockerfile` via `npm ci`.
- **Container base image digest pinning**:
  - `backend/Dockerfile`: `python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`
  - `frontend/Dockerfile`: `node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400`
  - `infrastructure/smart-sandbox/Dockerfile`: `python:3.12.8-slim@sha256:2199a62885a12290dc9c5be3ca0681d367576ab7bf037da120e564723292a2f0`
  - `docker-compose.staging-tls.yml`: `nginx:1.27-alpine@sha256:65645c7bb6a0661892a8b03b89d0743208a18dd2f3f17a54ef4b76fb8e2f2a10`
  - `docker-compose.yml`: `postgres:16-alpine`, `redis:7-alpine`, `clamav/clamav:stable`, `hapiproject/hapi`, `cgr.dev/chainguard/minio` pinned via `@sha256:...`.
- **CI GitHub Actions pinning & secret scanning (`.github/workflows/ci.yml`, `.gitleaks.toml`)**:
  - All third-party GitHub Actions are pinned to verified 40-character full commit SHAs (`actions/checkout`, `actions/setup-python`, `actions/setup-node`, `aquasecurity/trivy-action`, `aws-actions/configure-aws-credentials`, `gitleaks/gitleaks-action`).
  - Top-level `permissions: {}` with minimal job-level `contents: read` (`id-token: write` strictly isolated to `staging-deploy-prepare`).
  - Gitleaks uses `.gitleaks.toml` (allowing only curated synthetic test fixtures and ignored virtualenvs/build artifacts).
  - Staging preparation runs only on manual `workflow_dispatch` targeting GitHub `environment: staging`; production is never auto-deployed.

---

## 2. AWS Integration Readiness (IAM, S3 SSE-KMS, Secrets Manager, Backups)

Configuration templates live under `infrastructure/aws/` (no AWS resources or IAM policies are created automatically):

1. **Application runtime policy (`infrastructure/aws/iam-s3-kms-least-privilege.json`)**:
   - Scopes S3 object actions strictly to `org/*` and `reports/*` over HTTPS (`aws:SecureTransport: true`).
   - Enforces `aws:kms` on `s3:PutObject` (`RequireSseKmsOnPut`).
   - Explicitly **denies** `s3:DeleteBucket`, `s3:PutBucketPolicy`, `s3:PutBucketPublicAccessBlock`, `s3:DeleteObjectVersion`, and `s3:BypassGovernanceRetention`.
   - Separates KMS permissions by `kms:ViaService` (`s3.<region>.amazonaws.com` for document CMK; `secretsmanager.<region>.amazonaws.com` for secret-bundle CMK).
2. **PostgreSQL backup & restore verification policy (`infrastructure/aws/iam-backup-restore-least-privilege.json`)**:
   - Permits `s3:PutObject` (with mandatory `aws:kms`), `s3:GetObject`, and `s3:ListBucket` scoped to `postgres/*`.
   - Explicitly **denies** `s3:DeleteObject`, `s3:DeleteObjectVersion`, `s3:DeleteBucket`, and `s3:BypassGovernanceRetention`.
3. **KMS Customer-Managed Key policy (`infrastructure/aws/kms-key-policy.json`)**:
   - Separates KMS key administration & annual rotation from runtime service-scoped cryptographic operations (`kms:ViaService`).
4. **Application secret injection (`app/core/secrets.py`)**:
   - Enforces mutual separation and >=32-character entropy for `AUTH_JWT_SECRET`, `AUTH_MFA_ENCRYPTION_KEY`, `INTEGRATION_SECRET_ENCRYPTION_KEY`, and `INBOUND_QUARANTINE_ENCRYPTION_KEY`.
   -Supports `SECRETS_PROVIDER=aws_secrets_manager` with explicit `AWS_SECRETS_MANAGER_SECRET_ID`.
   - When deploying via `docker-compose.staging.yml`, inject secrets from Secrets Manager into process/runtime environment before compose interpolation (or inject via ECS Task Definition `secrets` in ECS deployments).

---

## 3. Private Staging Network, TLS & Firewall Topology

1. **Overlay composition**:
   - `docker-compose.yml` + `docker-compose.staging.yml` binds backend (`8010`) and frontend (`3000`) to `127.0.0.1` only; PostgreSQL, Redis, ClamAV, Celery Worker, and Celery Beat expose **zero host ports**.
   - Adding `-f docker-compose.staging-tls.yml` resets backend/frontend host ports (`!reset []`), enables `TRUST_PROXY_HEADERS=true` and `AUTH_COOKIE_SECURE=true`, and fronts traffic with Nginx TLS termination (`infrastructure/staging/nginx.staging.conf`).
2. **Required staging DNS, TLS & firewall controls**:
   - **DNS**: Private hosted zone `staging.labsense.internal` resolving strictly to the private VPN/bastion/ALB IP.
   - **TLS certificates**: Issued via private ACM/internal CA or ACME DNS-01 and mounted read-only at `/etc/labsense/tls/fullchain.pem` and `/etc/labsense/tls/privkey.pem` (`infrastructure/staging/certs/` is `.gitignore`-excluded).
   - **TLS cipher & header policy**: TLSv1.2 and TLSv1.3 only, `server_tokens off`, HSTS `max-age=31536000; includeSubDomains`, client `X-Forwarded-*` stripped and overwritten cleanly by Nginx, `client_max_body_size 15m`, `/docs`/`/redoc`/`/openapi.json` return `404`, and Nginx request rate limiting zones (`30r/s` API, `5r/s` auth) sit in front of FastAPI/Redis rate limiting.
   - **Firewall / VPC Security Groups**:
     - Inbound to `reverse-proxy`: TCP `443` (and `80` redirect) **strictly from corporate VPN / private staging CIDR** (never `0.0.0.0/0`).
     - Inbound to `postgres` (`5432`) and `redis` (`6379`): Private Docker/VPC app subnet **only**.
     - Outbound egress from backend/worker: Explicit allowlist only (`smtp` relay, approved HTTPS SMART/FHIR origins, AWS S3/KMS/Secrets Manager endpoints); block metadata IP `169.254.169.254` from untrusted containers via IMDSv2 hop-limit `1`.

---

## 4. External Integrations & Channel Readiness

- **Email delivery**: `EMAIL_PROVIDER=smtp`, `SMTP_USE_TLS=true`, non-empty `SMTP_HOST`, `INVITATION_DELIVERY_PROVIDER=email`, `AUTH_REQUIRE_VERIFIED_EMAIL=true`.
- **SMS invitations (fail-closed)**: `INVITATION_ALLOW_SMS_CHANNEL=true` is rejected by `app/core/config.py` in **both `staging` and `production`** until a real verified SMS verification provider is integrated.
- **External SMART-on-FHIR & inbound FHIR**:
  - `INTEGRATION_ALLOW_SANDBOX_URLS=false` is strictly enforced in `staging` and `production`.
  - `INTEGRATION_ALLOWED_REDIRECT_URIS` and `CORS_ORIGINS` must use `https://` in public/TLS staging (and `production` rejects non-HTTPS origins/redirects cleanly at startup).

---

## 5. Disaster Recovery Matrix (Tested vs. Pending Cloud Execution)

| Recovery Scenario | Tooling / Procedure | Verification Status |
| --- | --- | --- |
| **PostgreSQL encrypted backup & isolated restore** | `backend/scripts/postgres_backup_dr.py backup` + `restore-verify` (compressed `-Fc` dump, AES-256-GCM, SHA-256 manifest, temporary scratch DB restore, Alembic head `0021_residual_security` & critical table verification) | **Verified locally** against Docker PostgreSQL (`Milestone 06E.1` & `verify_staging_rehearsal.py`) |
| **Staging outage / container image rollback** | Tag-pinned rollback (`IMAGE_TAG=<prior_good_tag>` via `docker-compose.staging.yml` + forward-only DB migrations) | **Verified locally** in private staging rehearsal harness (`Milestone 06E.2`) |
| **Celery / Redis queue loss or worker crash recovery** | PostgreSQL transactional outbox (`ocr_outbox_events`) + `recover_stalled_ocr_jobs` + late acks (`task_acks_late=True`) reconstruct dispatch state even if Redis queue drops | **Verified locally** against live PostgreSQL + Redis + Celery worker (`Milestones 05B.1` & `06D.2`) |
| **S3 object recovery (versioning / CRR)** | Restore deleted/prior object versions via S3 Bucket Versioning + Object Lock / legal hold protection (`verify_aws_s3_kms.py`) | **Documented; pending live AWS verification** (MinIO local S3 tested without KMS/versioning CRR) |
| **Encryption key recovery (Secrets Manager / KMS)** | Retain backup copy of `AUTH_MFA_ENCRYPTION_KEY`, `INTEGRATION_SECRET_ENCRYPTION_KEY`, `INBOUND_QUARANTINE_ENCRYPTION_KEY`, and `BACKUP_ENCRYPTION_KEY` in AWS Secrets Manager / KMS CMK with deletion protection (`PendingWindowInDays >= 7`) **before** restoring encrypted backups | **Documented; pending live AWS verification** |
| **Managed RDS Automated Backups & PITR** | Provision RDS PostgreSQL with Multi-AZ + >=7-day automated backups + KMS storage encryption and test point-in-time recovery in staging account | **Documented; pending live AWS verification** |
