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
├── frontend/                 # Next.js TypeScript light-theme healthcare SaaS UI
├── backend/                  # FastAPI API, SQLAlchemy models, Alembic migrations, pytest
├── docs/                     # Architecture, database schema, and security documentation
├── infrastructure/           # PostgreSQL initialization scripts
├── .github/workflows/        # GitHub Actions CI workflow
├── .env.example              # Environment variable placeholders (no secrets)
├── docker-compose.yml        # Local PostgreSQL + Backend + Frontend orchestration
└── README.md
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
- **Asynchronous Processing & Worker Consent Guard:** `app/core/processing_queue.py` provides `DocumentProcessingDispatcher` (`local_thread_pool` dev/single-node; `celery_unconfigured` fails closed in staging/prod). The worker persists `purpose` and re-verifies user activity, active org membership, patient-org association, and active patient consent before opening bytes and before writing extracted text or candidates.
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
- **Secure Longitudinal Report Generation (`/api/v1/reports/...` & `/analytics`):** Programmatic PyMuPDF report generation producing downloadable PDFs over strictly verified measurements, evaluated intervals, unit-conversion provenance, and non-diagnostic mathematical indicators (`0012_longitudinal_reports`). Persists metadata with SHA-256 checksums, stores PDFs privately outside public web directories without exposing internal storage keys, enforces independent authorization checks at creation and download, and audits every view/generate/download attempt.
- **OCR Endpoints:**
  - `POST /api/v1/documents/{document_id}/process` (`202 Accepted`, duplicate job & retry caps enforced)
  - `GET /api/v1/documents/{document_id}/processing`
  - `GET /api/v1/documents/{document_id}/extracted-results`
  - `PUT /api/v1/extracted-results/{candidate_id}`
  - `POST /api/v1/extracted-results/{candidate_id}/approve`
  - `POST /api/v1/extracted-results/{candidate_id}/reject`
- **Local Setup Requirement:** Install Tesseract OCR locally (`brew install tesseract` on macOS, `tesseract-ocr` + `tesseract-ocr-eng` on Debian/Docker) alongside `pymupdf`, `pillow`, and `pytesseract`. Configuration variables (`OCR_MAX_PAGES`, `OCR_MAX_IMAGE_PIXELS`, `OCR_MAX_IMAGE_DIMENSION`, `OCR_RENDER_DPI`, `OCR_JOB_TIMEOUT_SECONDS`, `OCR_MAX_RETRIES`, `OCR_WORKER_THREADS`) are documented in `.env.example`.

## Running Automated Checks & Tests

### Backend
```bash
cd backend
.venv/bin/ruff check app tests alembic
.venv/bin/pytest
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
