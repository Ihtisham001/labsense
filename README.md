# LabSense

**An intelligent patient records and laboratory analytics platform featuring OCR, longitudinal biomarker analysis, secure workflows, and HL7 FHIR interoperability.**

[![LabSense CI & Staging Pipeline](https://github.com/Ihtisham001/labsense/actions/workflows/ci.yml/badge.svg)](https://github.com/Ihtisham001/labsense/actions/workflows/ci.yml)

---

## Project Overview

LabSense unifies multi-tenant clinical document management, local optical character recognition (OCR) with mandatory human-in-the-loop verification, standardized laboratory test catalogues, longitudinal biomarker analytics, programmatic PDF reporting, and standards-based HL7 FHIR R4 interoperability in a single full-stack platform.

The system is built around strict clinical safety and data-governance boundaries: unverified OCR candidates and externally received FHIR payloads are strictly isolated from confirmed patient records until reviewed and explicitly approved by an authorized clinician under active patient consent.

### End-to-End Synthetic Workflow Demo

![LabSense End-to-End Synthetic Workflow Demo](docs/assets/demo/labsense-workflow.gif)

---

## Application Screenshots

All screenshots below are captured directly from a running local stack using **100% synthetic demonstration data** (`Northside Clinical Diagnostics`, synthetic patient `Jordan Taylor`, and synthetic clinician `Dr. Maya Lin`).

### 1. Clinical Dashboard Overview

![Dashboard Overview](docs/assets/screenshots/01-dashboard.png)

### 2. Medical Records & Encrypted Private Storage

![Medical Records Workspace](docs/assets/screenshots/02-patient-records.png)

### 3. Local OCR Extraction & Clinician Verification

![OCR Extraction and Human Review](docs/assets/screenshots/03-ocr-review.png)

### 4. Longitudinal Biomarker Analytics & Reference Evaluation

![Longitudinal Biomarker Analytics](docs/assets/screenshots/04-laboratory-analytics.png)

### 5. HL7 FHIR R4 Interoperability & Bundle Validation

![HL7 FHIR R4 Interoperability](docs/assets/screenshots/05-fhir-interoperability.png)

### 6. Controlled Inbound FHIR R4 Quarantine & Clinical Review

![Inbound FHIR Quarantine Workspace](docs/assets/screenshots/06-inbound-quarantine.png)

---

## Key Features

- **Authentication, MFA & Least-Privilege Sessions:** Argon2id password hashing, in-memory short-lived JWT access tokens bound to revocable PostgreSQL sessions, `HttpOnly` refresh cookies with atomic `SELECT ... FOR UPDATE` rotation and replay detection, CSRF double-submit + Origin validation, TOTP multi-factor authentication with AES-256-GCM encrypted seeds (`AUTH_MFA_ENCRYPTION_KEY`) and single-use hashed recovery codes, email verification, and password recovery.
- **Multi-Tenant Organizations & Explicit Patient Consent:** Tenant isolation across organizations (`DIAGNOSTIC_LAB`, `HOSPITAL`, `CLINIC`) and roles (`ORG_ADMIN`, `DOCTOR`, `LABORATORY_STAFF`, `VIEWER`), verified patient onboarding via channel-verified invitations, and a centralized 6-step clinical consent gate (`authorize_patient_clinical_access`) with endpoint-specific purpose allowlists and immediate revocation enforcement.
- **Private Medical Document Ingestion:** Magic-byte validation (`PDF`, `JPEG`, `PNG`), SHA-256 digest calculation, organization quota enforcement, randomized opaque storage keys outside PostgreSQL (`LocalPrivateFilesystemStorage` for dev and SigV4 SSE-KMS `S3CompatibleStorage` for object storage), sandboxed in-browser previews, optional ClamAV scanning, retention controls, and legal holds.
- **Durable OCR Pipeline with Mandatory Human Review:** Asynchronous background processing via Celery + Redis backed by a PostgreSQL transactional outbox (`FOR UPDATE SKIP LOCKED`), worker execution leases, stalled-job recovery, PyMuPDF embedded text extraction, and Pillow + Tesseract OCR fallback. Extracted laboratory candidates never promote automatically—clinicians can edit, map, approve, or reject individual measurements while preserving full conversion provenance.
- **Canonical Test Catalogue & Unit Governance:** Pre-seeded 9-category clinical catalogue, canonical unit registry, analyte-specific unit conversion rules, ambiguous-label surfacing, and tenant-scoped laboratory reference intervals (`test_parameter_org_overrides`, `lab_reference_intervals`).
- **Longitudinal Analytics, PDF Reports & Grounded AI Summaries:** Chronological biomarker series restricted to confirmed (`is_verified=true`) measurements, demographic- and unit-aware reference interval evaluation (withholding uncertain classifications), configurable mathematical screening heuristics, programmatic PyMuPDF longitudinal PDF reports, and provider-independent evidence-grounded AI educational summaries traced to verified `source_result_ids`.
- **HL7 FHIR R4 Export, SMART OAuth & Inbound Quarantine:** Decoupled FHIR R4 (`4.0.1`) resource mapping (`Patient`, `Organization`, `Practitioner`, `DiagnosticReport`, `Observation`, `DocumentReference`, `Consent`, `Composition`, `Bundle`) validated with `fhir.resources.R4B` plus R4 invariants; organization integration registry with SSRF/DNS-rebinding protection and SMART App Launch OAuth 2.0 + PKCE (`S256`) + OIDC; and HMAC-SHA256 + single-use nonce authenticated inbound FHIR ingestion quarantined with AES-256-GCM encryption until clinician approval.

---

## Technology Stack

| Layer | Technologies |
| --- | --- |
| **Frontend** | Next.js 16 (App Router), React 19, TypeScript (strict), Tailwind CSS v4, Recharts, Lucide React, Framer Motion, Vitest, ESLint |
| **Backend & API** | Python 3.12+ (CI on 3.12; local dev verified on 3.14), FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic (migrations `0001`–`0021`), Ruff, Pytest |
| **Async & Scheduling** | Celery, Redis 7 (broker + Lua sliding-window rate limiter; zero PHI stored in Redis), PostgreSQL Transactional Outbox |
| **OCR, PDF & Analytics** | PyMuPDF (`pymupdf`), Pillow, Tesseract OCR (`pytesseract`), Pandas, NumPy, Scikit-learn |
| **Security & Crypto** | Argon2id (`argon2-cffi`), PyJWT, `cryptography` (AES-256-GCM & HKDF-SHA256), Authlib, ClamAV (`clamd` profile) |
| **FHIR Interoperability** | `fhir.resources` (R4B), custom HL7 FHIR R4 (`4.0.1`) conformance rules, optional isolated HAPI FHIR R4 & SMART sandbox profiles |
| **Infrastructure & CI** | PostgreSQL 16 (least-privilege `labsense_app` runtime role + immutable `audit_logs` trigger), Docker, Docker Compose, Nginx TLS overlay, GitHub Actions, Gitleaks, `pip-audit`, Trivy |

---

## System Architecture

```mermaid
flowchart TB
    User["Clinician / Patient / External EHR"] --> FE["Next.js 16 Frontend (TypeScript, Recharts)"]
    User -->|"Signed HMAC-SHA256 + Nonce"| INB_EP["Inbound FHIR Quarantine API"]
    FE -->|"Bearer JWT + HttpOnly Refresh / CSRF"| API["FastAPI Backend (/api/v1)"]
    INB_EP --> API

    subgraph Core["Security, Consent & Domain Services"]
        AUTH["Auth, TOTP MFA & Session Guard"]
        CONSENT["6-Step Tenant & Consent Gate"]
        DOCS["Private Storage + Magic-Byte + ClamAV"]
        ANALYTICS["Longitudinal Analytics, PyMuPDF Reports & Grounded AI"]
        FHIR_MOD["HL7 FHIR R4 Mapper, Validator & SMART OAuth"]
    end

    API --> AUTH
    API --> CONSENT
    API --> DOCS
    API --> ANALYTICS
    API --> FHIR_MOD
    API --> OUTBOX["PostgreSQL Transactional Outbox"]

    subgraph Data["Data & Async Infrastructure"]
        PG[("PostgreSQL 16\n(labsense_app role + immutable audit_logs)")]
        REDIS[("Redis 7\n(Celery Broker & Rate Limits, zero PHI)")]
        STORE[("Private Binary / S3 SSE-KMS Storage")]
        WORKER["Celery Worker + Beat Scheduler\n(OCR, Inbound Quarantine, Retention)"]
    end

    AUTH --> PG
    CONSENT --> PG
    DOCS --> PG
    DOCS --> STORE
    ANALYTICS --> PG
    ANALYTICS --> STORE
    FHIR_MOD --> PG
    OUTBOX --> PG
    API --> REDIS
    OUTBOX -->|"FOR UPDATE SKIP LOCKED relay"| REDIS
    REDIS --> WORKER
    WORKER -->|"Consent Re-Check + OCR (PyMuPDF / Tesseract)"| PG
    WORKER --> STORE
```

---

## Repository Structure

```text
LabSense/
├── frontend/                  # Next.js 16 clinical workflows, Recharts analytics & Vitest suite
├── backend/                   # FastAPI API, SQLAlchemy models, Alembic (0001–0021), Celery & Pytest
├── docs/
│   ├── assets/
│   │   ├── demo/              # Optimized workflow demonstration GIF
│   │   └── screenshots/       # Verified 1440x900 high-DPI application screenshots
│   ├── architecture.md        # Layered architecture & complete milestone implementation log
│   ├── database-schema.md     # Relational schema, role separation & audit immutability
│   ├── security-and-compliance.md # Threat model, MFA, crypto & retention policies
│   ├── inbound-fhir-architecture.md # Controlled inbound FHIR R4 quarantine design
│   ├── deployment-and-dr.md   # Backup, restore & operational disaster recovery runbook
│   ├── staging-preparation-07a.md # Dependency pinning, IAM/KMS & TLS proxy hardening
│   └── release-candidate-07c.md # Release candidate artifact manifest & validation notes
├── infrastructure/            # PostgreSQL init, Nginx TLS config, IAM/KMS templates & SMART sandbox
├── .github/workflows/ci.yml   # Lint, Gitleaks, PostgreSQL Pytest, Vitest, pip-audit, Trivy CI
├── .env.example               # Local environment placeholder template (no real secrets)
├── .env.staging.example       # Hardened staging environment placeholder template
├── docker-compose.yml         # Full-stack Compose (Postgres, Redis, API, Celery Worker/Beat, UI)
├── docker-compose.staging.yml # Hardened staging Compose overlay
└── docker-compose.staging-tls.yml # Reverse-proxy TLS overlay
```

---

## Installation & Local Setup

### Prerequisites

- **Docker Desktop / Docker Engine** with Docker Compose v2 (recommended full-stack path)
- **Git** (`>= 2.30`)
- *(Standalone local development only)* Python 3.12+, Node.js 22+, PostgreSQL 16, Redis 7, and Tesseract OCR (`brew install tesseract` on macOS or `apt-get install tesseract-ocr tesseract-ocr-eng` on Debian/Ubuntu)

### Option A: Docker Compose (Recommended Full Stack)

1. **Clone the repository:**
   ```bash
   git clone https://github.com/Ihtisham001/labsense.git
   cd labsense
   ```

2. **Configure environment variables from the example template:**
   ```bash
   cp .env.example .env
   ```
   Update the Redis/Celery host settings inside `.env` so containers talk to the Compose `redis` service rather than container-local `localhost`:
   ```dotenv
   RATE_LIMIT_BACKEND=redis
   RATE_LIMIT_REDIS_URL=redis://redis:6379/0
   OCR_PROCESSING_BACKEND=celery_redis
   CELERY_BROKER_URL=redis://redis:6379/0
   ```
   > **Port conflict note:** Default host ports are `3000` (Frontend), `8000` (Backend API), and `5432` (PostgreSQL). If those ports are occupied on your machine, override `BACKEND_PORT` (and matching `NEXT_PUBLIC_API_BASE_URL`) and `POSTGRES_PORT` in `.env` before building.

3. **Build and start all core services (`postgres`, `redis`, `backend`, `celery-worker`, `celery-beat`, `frontend`):**
   ```bash
   docker compose up -d --build
   ```
   The `backend` entrypoint automatically provisions the least-privilege `labsense_app` PostgreSQL role and runs `alembic upgrade head` (`0001` through `0021`) before starting Uvicorn.

4. **Verify service health and applied migrations:**
   ```bash
   curl -s http://localhost:8000/health
   curl -s http://localhost:8000/ready
   docker compose exec backend alembic current
   docker compose exec celery-worker celery -A app.core.celery_app:celery_app inspect ping
   ```

5. **Open the application:**
   - **Frontend Workspace:** `http://localhost:3000`
   - **Backend Health / Readiness:** `http://localhost:8000/health` and `http://localhost:8000/ready`
   - **Interactive OpenAPI Docs (development mode):** `http://localhost:8000/docs`

*(Optional Compose profiles: `--profile security` for ClamAV, `--profile storage` for MinIO, `--profile smart-sandbox` for isolated HAPI FHIR R4 + SMART App Launch sandbox.)*

### Option B: Standalone Local Development

1. **Start infrastructure dependencies** (or point `.env` at local PostgreSQL 16 + Redis 7):
   ```bash
   cp .env.example .env
   docker compose up -d postgres redis
   ```

2. **Backend (FastAPI + Alembic):**
   ```bash
   cd backend
   python3 -m venv .venv
   source .venv/bin/activate
   pip install --upgrade pip
   pip install -r requirements.txt
   python scripts/provision_db_runtime_role.py --admin-url-env DATABASE_URL --runtime-role labsense_app --password-env APP_DB_PASSWORD --allow-weak-dev-password
   alembic upgrade head
   uvicorn app.main:app --reload --port 8000
   ```

3. **Frontend (Next.js):**
   ```bash
   cd frontend
   npm ci
   npm run dev
   ```

---

## Testing & Verification

### Running Checks Locally

```bash
# Backend static lint, Alembic SQL check & full PostgreSQL test suite
cd backend
.venv/bin/ruff check app tests alembic scripts
TEST_POSTGRES_REQUIRED=1 .venv/bin/pytest -q
.venv/bin/alembic upgrade head --sql > /dev/null

# Frontend lint, strict TypeScript check, Vitest suite & production build
cd ../frontend
npm run lint
npm run typecheck
npm test
npm run build
```

### Verified Test & CI Results

- **Backend (`pytest` with `TEST_POSTGRES_REQUIRED=1` on CI PostgreSQL 16 + Redis 7, run [`50044661883`](https://github.com/Ihtisham001/labsense/actions/runs/50044661883)):** `186 passed`
- **Frontend (`vitest run`, ESLint, `tsc --noEmit`):** `11 test files, 42 passed` (plus clean `next build` in CI)
- **Supply Chain, Secret & Container Security (CI Run [`50044661883`](https://github.com/Ihtisham001/labsense/actions/runs/50044661883)):**
  - `Gitleaks` full commit history & directory scan: `0` leaks detected
  - `pip-audit` against hash-pinned `backend/requirements.lock`: passed
  - `npm audit` against frontend lockfile: passed
  - `Trivy` container scans (`labsense-backend` Debian 13 + `labsense-frontend` Alpine 3.25, `CRITICAL,HIGH`, `ignore-unfixed: true`, `exit-code: 1`): passed

---

## Security Architecture & Design Decisions

- **Role Separation & Database Audit Immutability:** DDL migrations execute using `MIGRATION_DATABASE_URL`, while application APIs and Celery workers run under the non-superuser `labsense_app` PostgreSQL role. `audit_logs` is enforced append-only via `trg_audit_logs_immutable` plus PostgreSQL privilege restrictions (`SELECT`, `INSERT` only; `UPDATE`, `DELETE`, `TRUNCATE`, `ALTER` denied).
- **Zero PHI in Redis:** Redis stores opaque rate-limit counters (hashed keys) and opaque UUID Celery task references (`job_id`, `transfer_job_id`). All clinical payloads and OCR outputs stay inside PostgreSQL or encrypted object storage (`q1:` AES-256-GCM quarantine envelopes).
- **Cryptographic Key Isolation:** Dedicated master keys with HKDF-SHA256 domain separation isolate JWT signing (`AUTH_JWT_SECRET`), TOTP MFA seed encryption (`AUTH_MFA_ENCRYPTION_KEY`), external OAuth/HMAC credentials (`INTEGRATION_SECRET_ENCRYPTION_KEY`), and inbound quarantine payloads (`INBOUND_QUARANTINE_ENCRYPTION_KEY`), with key-ID versioning for non-destructive rotation.
- **No Silent Clinical Promotion:** Deterministic OCR extraction (`app/core/lab_parser.py`) and inbound FHIR ingestion (`app/services/inbound_fhir_service.py`) explicitly disallow automatic diagnosis, unit guessing, demographic auto-merging, or unreviewed promotion into `test_results`. Workers re-verify active user status, organization membership, patient-organization linkage, and non-expired consent immediately prior to reading binaries and committing results.
- **Sandboxed File Handling & SSRF Controls:** Medical document previews stream with `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Cross-Origin-Resource-Policy: same-origin`, and strict sandbox CSP headers. Outbound FHIR capability discovery and SMART OAuth endpoints block loopback, RFC 1918 private networks, link-local metadata endpoints, redirects, and DNS rebinding.

---

## Known Limitations

- **Development Stubs vs. Production Infrastructure:** Default local/Compose configuration uses `LocalPrivateFilesystemStorage`, `local_dev_mailbox`, `local_grounded` AI intelligence, and `MALWARE_SCANNER_BACKEND=disabled_dev` unless the optional `clamav` / `minio` profiles or external SMTP, S3 SSE-KMS, AI API keys, and KMS secrets are configured. Production startup fails closed when required external security providers are unconfigured.
- **OCR Accuracy Evaluation Scope:** Included OCR evaluation fixtures verify deterministic parser behavior on synthetic text strings rather than statistically calibrated accuracy across real-world skewed, multi-hospital scanned images.
- **No External EHR Certification / Live Cloud Sync:** External FHIR integrations (`SMART App Launch` and `HAPI FHIR`) are verified against isolated local synthetic sandboxes (`--profile smart-sandbox`), not live clinical EHR deployments or institutional HIPAA/ONC certifications.
- **Portfolio Scope:** LabSense is published as a local/Docker-reproducible engineering portfolio repository without hosted cloud infrastructure.

---

## Non-Diagnostic & Synthetic-Data Disclaimer

> **Non-Diagnostic Platform:** LabSense is strictly an educational and software-engineering demonstration of healthcare record management, mathematical laboratory trend visualization, and HL7 FHIR R4 interoperability. It is **not** a medical device, does **not** perform clinical diagnosis, and does **not** generate treatment recommendations.
>
> **Synthetic Data Only:** All patient names, MRNs, laboratory measurements, documents, clinicians, organizations, and FHIR bundles in this repository and its screenshots are **100% synthetic demonstration data**. Detailed milestone implementation history is documented in [docs/architecture.md](docs/architecture.md).

---

## Further Documentation

- [Architecture Overview & Milestone History](docs/architecture.md)
- [Database Foundation & Access Control](docs/database-schema.md)
- [Security & Regulatory Compliance](docs/security-and-compliance.md)
- [Inbound FHIR Quarantine Architecture](docs/inbound-fhir-architecture.md)
- [Production Deployment & Disaster Recovery](docs/deployment-and-dr.md)
- [Controlled Staging Preparation & TLS Architecture](docs/staging-preparation-07a.md)
- [Release Candidate Operations](docs/release-candidate-07c.md)
