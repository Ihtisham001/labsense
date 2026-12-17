# LabSense

**Intelligent Patient Records & Laboratory Analytics Platform**

> **Non-Diagnostic Notice:** LabSense is a healthcare information-management and laboratory analytics platform. It does **not** provide medical diagnoses or treatment recommendations. All data currently included in the application is **100% synthetic demonstration data**.

## Technology Stack

- **Frontend:** Next.js 16 (App Router), React 19, TypeScript (strict), Tailwind CSS v4, Framer Motion, Lucide React, Recharts, Vitest
- **Backend:** Python 3.12+ (tested locally on 3.14 & CI on 3.12), FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic, Argon2id (`argon2-cffi`), PyJWT, Pytest, Ruff
- **Database:** PostgreSQL 16
- **Analytics Foundation:** Pandas, NumPy, Scikit-learn
- **Infrastructure:** Docker, Docker Compose, GitHub Actions CI

## Repository Structure

```text
LabSense/
├── frontend/                  # Next.js TypeScript healthcare analytics & workflow UI
├── backend/                   # FastAPI API, SQLAlchemy models, Alembic (0001–0021), Celery workers
├── docs/                      # Architecture, schema, security, FHIR, DR & operations docs
├── infrastructure/            # PostgreSQL init, Nginx TLS config, AWS IAM/KMS templates & SMART sandbox
├── .github/workflows/         # GitHub Actions CI & manual staging verification workflow
├── .env.example               # Local environment variable placeholders (no secrets)
├── .env.staging.example       # Hardened staging environment placeholders (no secrets)
├── .gitleaks.toml             # Repository secret-scanning configuration
├── docker-compose.yml         # Local full-stack orchestration (Postgres, Redis, API, Celery, Next.js)
├── docker-compose.staging.yml # Hardened staging Compose overlay
└── docker-compose.staging-tls.yml # Reverse-proxy TLS overlay
```

## Quick Start on macOS

### Option A: Docker Compose (Recommended Full Stack)

1. Copy the environment template:
   ```bash
   cp .env.example .env
   ```
2. Build and start PostgreSQL, FastAPI (runs `alembic upgrade head` automatically), and Next.js:
   ```bash
   docker compose up --build
   ```
3. Access the services:
   - Frontend Dashboard: http://localhost:3000
   - Backend Health Check: http://localhost:8000/health
   - Backend API Docs (Swagger): http://localhost:8000/docs

### Option B: Standalone Local Development (macOS)

#### 1. Backend (FastAPI)

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

> **Note:** If PostgreSQL is not running locally yet, `/health` gracefully reports `"status": "degraded"` and `"database": "unavailable"` without crashing the API. When PostgreSQL is running (e.g., `docker compose up -d postgres`), apply migrations with:
> ```bash
> alembic upgrade head
> ```

#### 2. Frontend (Next.js)

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:3000 in your browser.

## Authentication Foundation & Hardening (Milestone 02A / 02A.1)

LabSense provides an Argon2id + JWT + `HttpOnly` cookie authentication foundation under `/api/v1/auth`:

- `GET /api/v1/auth/csrf` — Sets/reads the double-submit `labsense_csrf_token` cookie and reports `has_refresh_cookie` for browser session restoration.
- `POST /api/v1/auth/register` — Rate-limited; creates a least-privilege `patient` account with Argon2id hashing, stores the refresh token in an `HttpOnly` cookie (`labsense_refresh_token`), and returns a session-bound JWT access token.
- `POST /api/v1/auth/login` — Rate-limited; verifies credentials with anti-enumeration dummy hashing, sets the `HttpOnly` refresh cookie + CSRF cookie, and returns an in-memory JWT access token.
- `POST /api/v1/auth/refresh` — Rate-limited and CSRF/Origin-protected; atomically rotates the `HttpOnly` refresh cookie (`SELECT ... FOR UPDATE`), and revokes the entire token family + `auth_sessions` row if reuse is detected.
- `POST /api/v1/auth/logout` — CSRF/Origin-protected; immediately revokes the `auth_sessions` record and entire refresh-token family, invalidating active JWT access tokens immediately and clearing cookies.
- `GET /api/v1/auth/me` — Validates the Bearer JWT (`sid`, `sub`, signature, `exp`) and verifies the persistent `auth_sessions` row is active and unrevoked.

Role-based access control (`ADMIN`, `LABORATORY_STAFF`, `DOCTOR`, `PATIENT`) is modeled in `app/models/user.py` and `app/api/deps.py` (`require_roles`). Patient-record consent enforcement is scheduled for Milestone 02B.

Configure tokens, cookies, and rate limits via `.env` (see `.env.example`): `AUTH_JWT_SECRET`, `AUTH_JWT_ALGORITHM`, `AUTH_JWT_ISSUER`, `AUTH_JWT_AUDIENCE`, `AUTH_ACCESS_TOKEN_EXPIRE_MINUTES`, `AUTH_REFRESH_TOKEN_EXPIRE_DAYS`, `AUTH_COOKIE_SAMESITE`, `AUTH_COOKIE_SECURE`, `RATE_LIMIT_ENABLED`, `TRUST_PROXY_HEADERS`, and `AUTH_RATE_LIMIT_*`.

## Multi-Tenant Organizations & Consent Enforcement (Milestone 02B)

LabSense enforces tenant isolation and explicit patient consent across organizations (`DIAGNOSTIC_LAB`, `HOSPITAL`, `CLINIC`):

- `POST /api/v1/organizations` — Create a tenant organization (`ADMIN` only; assigns creator `ORG_ADMIN` membership).
- `GET /api/v1/organizations` — List active organizations where the authenticated user holds active membership.
- `GET /api/v1/organizations/{organization_id}` — Fetch tenant metadata (requires active membership).
- `POST /api/v1/organizations/{organization_id}/members` & `GET /api/v1/organizations/{organization_id}/members` — Manage organization-scoped memberships (`ORG_ADMIN`, `DOCTOR`, `LABORATORY_STAFF`, `VIEWER`; requires `ORG_ADMIN`).
- `POST /api/v1/organizations/{organization_id}/patients` — Fails closed (`403 patient_identity_verification_required`) on raw UUID linking until verified patient onboarding is implemented.
- `GET /api/v1/organizations/{organization_id}/patients/{patient_id}/authorized-summary` — Enforces all 6 authorization checks (authentication, active membership, org role, patient-org link, active consent, permitted operation).
- `POST /api/v1/patients/{patient_id}/consents`, `GET /api/v1/patients/{patient_id}/consents`, `POST /api/v1/consents/{consent_id}/revoke` — Patient-only consent grant/revocation (representative delegation explicitly rejected until supported), tenant-scoped status inspection, expiration enforcement, and immediate revocation.

## Patient Onboarding & Profile Management (Milestone 03A)

- **Registration & Profile Ownership:** `POST /api/v1/auth/register` creates a single `Patient` profile linked to the `PATIENT` user (`GET /api/v1/patients/me`, `PUT /api/v1/patients/me`). Logins never create duplicate profiles.
- **Consent-Enforced Clinical Profile Read:** `GET /api/v1/patients/{patient_id}` requires owning-patient identity or full organization membership, role, `patient_organizations` link, and active `PatientConsent` via `authorize_patient_clinical_access`.
- **Channel-Verified Patient Invitations:**
  - `POST /api/v1/organizations/{organization_id}/patient-invitations` & `GET /api/v1/organizations/{organization_id}/patient-invitations`
  - `POST /api/v1/patient-invitations/accept` (requires authenticated `PATIENT` + single-use token + channel verification code + verified recipient email/phone match; never grants clinical consent automatically)
  - `POST /api/v1/patient-invitations/{invitation_id}/revoke`
- **Production Delivery Requirement:** Development uses an isolated in-memory `LocalDevMailboxDeliveryProvider` (never returning tokens in production responses or logging tokens). Staging/production fail closed (`503 delivery_provider_not_configured`) until a real SMTP/SES/SMS verification provider is configured.

## Secure Medical Document Management (Milestone 03B)

- **Supported Categories & Formats:** Supports `laboratory_report`, `blood_test_report`, `radiology_report`, `prescription`, `discharge_summary`, `medical_history`, and `other` across strict magic-byte validated `PDF`, `JPEG`, and `PNG` uploads (OCR and lab extraction intentionally excluded in 03B).
- **Private Storage & Verification:** `app/core/file_validation.py` verifies magic bytes (`%PDF-`, JPEG `\xff\xd8\xff`, PNG `\x89PNG\r\n\x1a\n`), rejects empty/oversized/executable/HTML/SVG/mismatched uploads, sanitizes filenames, and computes SHA-256 digests. `app/core/storage.py` stores binaries outside PostgreSQL and web-accessible directories using randomized opaque keys (`0700`/`0600` permissions) in `LocalPrivateFilesystemStorage` for dev/test and fails closed (`503 document_storage_unconfigured`) in staging/production until encrypted S3-compatible object storage is wired.
- **Endpoints & Access Control:**
  - `POST /api/v1/organizations/{organization_id}/patients/{patient_id}/documents` (rate-limited per actor/IP via `DOCUMENT_UPLOAD_RATE_LIMIT_*` and quota-enforced per organization via `DOCUMENT_ORG_MAX_*`)
  - `GET /api/v1/organizations/{organization_id}/patients/{patient_id}/documents`
  - `GET /api/v1/patients/me/documents`
  - `GET /api/v1/documents/{document_id}` (sanitized metadata; never exposes storage keys)
  - `GET /api/v1/documents/{document_id}/preview` (streams with `X-Frame-Options: DENY`, `Cross-Origin-Resource-Policy: same-origin`, `X-Content-Type-Options: nosniff`, and strict `Content-Security-Policy: default-src 'none'; sandbox; script-src 'none'; object-src 'none'; frame-ancestors 'none'`)
  - `GET /api/v1/documents/{document_id}/download` (streams with `Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`, `Cache-Control: no-store, private`, and `Content-Security-Policy: default-src 'none'; sandbox`)
  - `DELETE /api/v1/documents/{document_id}` (soft-delete/archival only; audit trail preserved)
- **File Security Limitations:** Magic-byte and MIME checks verify structural headers only and are **not** malware scanning. Uploaded PDFs and images remain untrusted input rendered inside restrictive sandboxes; production deployments must integrate dedicated malware/AV scanning and distributed Redis-backed rate limiting before clinical exposure.
- **Frontend `/records`:** Provides authenticated drag-and-drop upload with client-side checks & progress bar, patient/organization document listing, sandboxed `<iframe sandbox="">` PDF preview / image preview with deterministic `URL.revokeObjectURL` cleanup, attachment download, archival, and integrated **OCR Laboratory Extraction & Human Review**, clearly separated from the synthetic demonstration metadata table.

## OCR Laboratory Extraction & Human Verification (Milestone 04A / 04A.1 / 04A.2)

- **Local OCR Pipeline:** Extracts embedded text from PDFs via **PyMuPDF (`fitz`)** first; falls back per page to rasterized image preprocessing (**Pillow**) and local **Tesseract OCR (`pytesseract`)** for scanned PDFs and JPEG/PNG uploads. Never calls external AI/cloud APIs.
- **Asynchronous Processing & Worker Consent Guard:** `app/core/processing_queue.py` provides `DocumentProcessingDispatcher` (`celery_redis` for Docker/distributed workers, `local_thread_pool` for standalone local dev/testing, and `celery_unconfigured` failing closed when unconfigured in staging/prod). Celery payloads carry only opaque `job_id` UUIDs (`task_ignore_result=True`), leaving PostgreSQL as the authoritative state store. The worker persists `purpose` and re-verifies user activity, active org membership, patient-org association, and active patient consent before opening bytes and before writing extracted text or candidates.
- **Human-in-the-Loop & Lifecycle Preservation:** Deterministic candidate extraction (`app/core/lab_parser.py`) never automatically creates confirmed laboratory results, never invents units or reference ranges, never converts units, and never emits diagnostic guidance. `force_reprocess=true` preserves all existing `pending`, clinician-`edited`, `approved`, and `rejected` candidates without overwriting or duplicating rows. Explicit approval supports multiple distinct `LaboratoryReport` records per multi-section document via optional `report_code` / `report_id`.
- **Evaluation Limitations:** `tests/synthetic_ocr_eval_dataset.py` measures only deterministic parser extraction performance on clean synthetic text strings—not Tesseract `ocr_confidence`, end-to-end raster OCR error rates, or real-world clinical accuracy. Real-world validation requires an ethics-approved de-identified multi-hospital dataset covering skewed/low-DPI scans, clinician-adjudicated ground truth, precision/recall/omission intervals, and confidence calibration.

## Laboratory Test Catalogue & Standardization (Milestone 04B)

- **Canonical Catalogue (`/catalogue` & `/api/v1/catalogue/...`):** Seeds 9 clinical test categories (`Complete Blood Count (CBC)`, `Blood Glucose`, `Lipid Profile`, `Liver Function`, `Kidney Function`, `Thyroid Function`, `Urine Analysis`, `Electrolytes`, `Inflammatory Markers`), common analytes, unit catalogue entries, and curated aliases without inventing generic reference ranges.
- **Ambiguity & Lossless Provenance:** Ambiguous labels (e.g., `Blood Sugar`, `Cholesterol`, `Bilirubin`) surface manual-review options without guessing. Explicit unit conversions require analyte-specific `unit_conversion_rules` and preserve verbatim `original_value_text`, `original_numeric_value`, `original_unit`, and `conversion_provenance_json` alongside standardized results.
- **Tenant Reference Intervals:** `lab_reference_intervals` isolates laboratory-provided age/sex intervals per organization (`ORG_ADMIN`, `DOCTOR`, `LABORATORY_STAFF` only) while preserving original printed ranges verbatim.

## Longitudinal Biomarker Analytics (Milestone 04C)

- **Verified Historical Tracking (`/analytics` & `/api/v1/analytics/...`):** Groups confirmed `is_verified=true` laboratory results chronologically using canonical test identity (`0011_longitudinal_analytics` indexes) while preserving original printed values, units, and unmapped historical markers safely.
- **Unit, Reference Interval & Comparison Safety:** Plotted series and date-to-date comparisons combine values only when units match or convert via validated analyte-specific rules. Reference interval evaluation enforces age/sex applicability when known, withholds automatic classification when intervals are missing or overlapping, and separates lab intervals from clinical diagnoses.
- **Transparent Mathematical Pattern Flags:** Surfaces interval outliers, ≥25% consecutive step shifts, 3-point monotonic sequences, and sparse baselines with explicit rule explanations and non-diagnostic disclaimers.
- **Secure Longitudinal Report Generation (`/api/v1/reports/...` & `/analytics`):** Programmatic PyMuPDF report generation producing downloadable PDFs over strictly verified measurements, evaluated intervals, unit-conversion provenance, non-diagnostic mathematical indicators (`0012_longitudinal_reports`), and optional evidence-linked AI educational summary section (`include_ai_summary_id`). Persists metadata with SHA-256 checksums, stores PDFs privately outside public web directories without exposing internal storage keys, enforces independent authorization checks at creation and download, and audits every view/generate/download attempt.
- **AI-Assisted Laboratory Intelligence (`/api/v1/ai-summaries/...` & `/analytics`):** Provider-independent non-diagnostic intelligence (`local_grounded`, `disabled`, or key-isolated `gemini`/`openai`) generating structured 7-part summaries strictly from verified analytics (`0015_ai_intelligence_summaries`). Traces every finding back to verified `source_result_ids`, distinguishes observed data, mathematical flags, missing/uncertain gaps, and general education, defends against prompt injection in untrusted lab text, and enforces tenant/consent authorization plus retention/deletion policies.
- **OCR & Durable Background Worker Endpoints:**
  - `POST /api/v1/documents/{document_id}/process` (`202 Accepted`, atomic PostgreSQL job + transactional outbox insert, duplicate job & retry caps enforced; retries broker outages via outbox relay)
  - `GET /api/v1/documents/{document_id}/processing`
  - `GET /api/v1/documents/{document_id}/extracted-results`
  - `PUT /api/v1/extracted-results/{candidate_id}`
  - `POST /api/v1/extracted-results/{candidate_id}/approve`
  - `POST /api/v1/extracted-results/{candidate_id}/reject`
  - `GET /api/v1/ocr/operations` (org-scoped non-PHI Celery/Redis queue health, outbox counters, worker availability, failed job & retry summary)
  - `POST /api/v1/ocr/outbox/publish` (org-scoped manual relay trigger for pending/retry outbox events using `FOR UPDATE SKIP LOCKED`)
  - `POST /api/v1/ocr/jobs/{job_id}/retry` (manual recovery of failed jobs preserving historical records)
  - `POST /api/v1/ocr/jobs/recover-stalled` (concurrency-safe `SKIP LOCKED` stalled/unpublished/lost-worker recovery and optional re-queue)
- **Local Setup & Docker Celery/Redis Operations:** Install Tesseract OCR locally (`brew install tesseract` on macOS, `tesseract-ocr` + `tesseract-ocr-eng` on Debian/Docker) alongside `pymupdf`, `pillow`, `pytesseract`, `celery`, and `redis`. In Docker Compose, `labsense-redis` (internal network only, `--appendonly yes`, `--appendfsync everysec`, `--save 60 1`, `--maxmemory-policy noeviction`) and `labsense-celery-worker` run automatically with `OCR_PROCESSING_BACKEND=celery_redis`.
  - Inspect worker health: `docker compose exec celery-worker celery -A app.core.celery_app:celery_app inspect ping`
  - Inspect queue depth (zero PHI): `docker compose exec redis redis-cli llen ocr_processing`
  - Recover failed, unpublished, or stalled jobs: query `GET /api/v1/ocr/operations`, trigger `POST /api/v1/ocr/outbox/publish`, or call `POST /api/v1/ocr/jobs/{job_id}/retry` / `POST /api/v1/ocr/jobs/recover-stalled`.

## Production Security & Reliability Hardening (Milestone 06A / 06A.1)

- **Distributed Redis Rate Limiting (`app/core/rate_limit.py`):** Atomic Lua sorted-set sliding windows across workers/replicas (`RATE_LIMIT_BACKEND=redis` required in staging/production and active in Docker Compose without exposing Redis host ports), hashed account-level login throttling, MFA/recovery throttling, and AI/report generation limits — storing zero PHI or raw emails in Redis.
- **TOTP MFA, Email Verification & Password Recovery (`app/services/security_auth_service.py`):** RFC 6238 TOTP enrollment with Encrypt-then-MAC secrets (`AUTH_MFA_ENCRYPTION_KEY`), 10 single-use hashed recovery codes, single-use `/auth/mfa/challenge` login enforcement, reauthentication before MFA disablement, single-use CSPRNG hashed verification/reset tokens (`local_dev_mailbox` in dev, `smtp` or fail-closed `503` in prod), and immediate full session revocation on password recovery.
- **PostgreSQL Audit Role & Immutability (`0016` & `0017`):** Trigger `trg_audit_logs_immutable` plus dedicated non-superuser runtime role `labsense_app` (`SELECT, INSERT` only on `audit_logs`; `UPDATE`, `DELETE`, `TRUNCATE`, `ALTER` denied), separated from migration owner `MIGRATION_DATABASE_URL`.
- **Private S3 SSE-KMS Storage & ClamAV Profile (`app/core/storage.py`, `app/core/malware_scan.py`):** `S3CompatibleStorage` (`boto3` SigV4, `ACL=private`, `aws:kms` / `AES256`, opaque keys) + optional internal-only Docker `clamav` service (`docker compose --profile security up -d`). `GET /api/v1/system/info` reports `malware_scanner_active: true` only when ClamAV is live and responding `PONG`.
- **Retention & Legal Holds (`app/services/retention_service.py`, `app/tasks/maintenance_tasks.py`):** Idempotent scheduled cleanup purging expired credentials/AI narratives/stale OCR text while preserving `audit_logs` and honoring `medical_documents.legal_hold` (`POST /api/v1/documents/{document_id}/legal-hold`). See [Security & Regulatory Compliance](docs/security-and-compliance.md).

## HL7 FHIR R4 Interoperability (Milestone 06B / 06B.1)

- **Decoupled FHIR R4 (`4.0.1`) Layer (`backend/app/fhir/`):** Exports standardized `Patient`, `Organization`, `Practitioner`, `DiagnosticReport`, `Observation`, `DocumentReference`, `Consent`, `Composition`, and `Bundle` (`collection`, `document`, `transaction`) payloads without altering internal relational models or fabricating `ServiceRequest` orders.
- **Schema Conformance & Non-Guessing Terminology:** Combines `fhir.resources.R4B` Pydantic schema checks with LabSense HL7 FHIR R4 (`4.0.1`) rules (`bdl-1`, `bdl-3`, `bdl-9`, `ppc-1`), verified-only non-rejected observations, `DiagnosticReport.presentedForm`, `v3-Confidentiality#R` legal-hold labeling, original units/values alongside conversion provenance, and strict LOINC/UCUM allowlists.
- **Tenant, Consent, Retention & Local vs External Clarity (`/fhir` & `/api/v1/fhir/...`):** Enforces patient ownership or 6-step clinical consent, legal-hold/retention gates (`410` on soft-deleted documents), sliding-window rate limits, audit logging, and metadata-only `fhir_export_records` (`0018_fhir_interoperability`). External FHIR synchronization remains disabled (`external_fhir_sync_live: false`); isolated synthetic HAPI FHIR R4 verification is available via `docker compose --profile fhir-test up -d` and `backend/scripts/verify_hapi_fhir_r4.py`.

## External Healthcare Integrations & SMART Sandbox (Milestone 06C)

- **Organization Integration Registry & SSRF Policy (`app/integrations/`, `/api/v1/organizations/{organization_id}/integrations`):** Tenant-scoped external HIS/LIS/EHR FHIR configuration (`external_fhir_integrations`, `0019`) with dedicated HKDF + AES-256-GCM encryption for client secrets, OAuth tokens, and PKCE verifiers (`INTEGRATION_SECRET_ENCRYPTION_KEY`), plus SSRF protection blocking loopback, private RFC 1918, cloud metadata endpoints, DNS rebinding, redirects, and non-HTTPS schemes outside explicitly allowlisted dev sandboxes.
- **SMART on FHIR OAuth 2.0 + PKCE + OIDC (`app/integrations/smart_oauth.py`):** Authorization Code + PKCE `S256` flow backed by `Authlib` & `PyJWT`, redirect URI validation, single-use CSRF `state`, token refresh/revocation, and JWKS RS256 OIDC `id_token` validation.
- **Capability Discovery & Consent-Verified Outbound Transfers (`app/tasks/integration_tasks.py`):** `/discover` fetches and parses `CapabilityStatement`; explicit user-triggered outbound transfers execute in Celery (`transfer_job_id` opaque argument only), re-checking `authorize_patient_clinical_access` (active patient consent) and server capabilities before transmission.
- **Controlled Inbound FHIR Ingestion & Quarantine (Milestone 06D / 06D.2, `/inbound`, `0020_inbound_fhir_quarantine`):** External FHIR R4 payloads (`Patient`, `Observation`, `DiagnosticReport`, `DocumentReference` with inline base64 attachments only, `Organization`, `Practitioner`, or `collection`/`transaction` `Bundle` — `document` Bundles unsupported without Composition workflow) authenticate via organization member Bearer token or signed `X-LabSense-Signature` HMAC-SHA256 + single-use PostgreSQL-enforced `X-LabSense-Nonce`, pass structural & sanitization gates (`app/fhir/inbound_validator.py`), store encrypted `q1:` payloads in private storage + AES-256-GCM quarantine items processed asynchronously via Celery (`app/tasks/inbound_fhir_tasks.py`), expose non-PHI operations telemetry (`GET .../inbound-fhir/operations`), enforce live ClamAV scanning before `DocumentReference` approval and Celery Beat periodic retention cleanup, run conservative org-scoped patient matching (never auto-merging on demographics) and conflict detection, and require explicit clinician (`DOCTOR`/`LABORATORY_STAFF`) review plus active `PatientConsent` before appending verified `TestResult` measurements. See [Inbound FHIR Architecture](docs/inbound-fhir-architecture.md).
- **Isolated Local SMART + HAPI Sandbox & UI (`/integrations`):** Run `docker compose --profile smart-sandbox up -d` to launch the isolated pinned `smart-sandbox` (port `8095`) and `hapi-fhir` (port `8090`) development services (disabled in the default production stack, synthetic test data only).

## Running Automated Checks & Tests

### Backend
```bash
cd backend
.venv/bin/ruff check app tests alembic scripts
TEST_POSTGRES_REQUIRED=1 .venv/bin/pytest -q
.venv/bin/alembic upgrade head --sql > /dev/null
```

### Frontend
```bash
cd frontend
npm run lint
npm run typecheck
npm test
npm run build
```

## Documentation

- [Architecture Overview](docs/architecture.md)
- [Database Foundation & Access Control](docs/database-schema.md)
- [Security & Regulatory Compliance](docs/security-and-compliance.md)
- [Inbound FHIR Architecture (Design Assessment)](docs/inbound-fhir-architecture.md)
- [Production Deployment & Disaster Recovery Readiness](docs/deployment-and-dr.md)
- [Controlled Staging Preparation & TLS Architecture](docs/staging-preparation-07a.md)
- [Release Candidate Operations & Packaging](docs/release-candidate-07c.md)
