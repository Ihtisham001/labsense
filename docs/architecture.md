# LabSense Architecture Overview

## 1. Product Scope & Clinical Boundary

LabSense is an **Intelligent Patient Records & Laboratory Analytics Platform** designed to organize medical documents, extract and validate laboratory parameters, track longitudinal trends, and compute statistical quality summaries.

> **Important:** LabSense is strictly an **information-management and analytics platform**. It is **not** a diagnostic system and does **not** generate treatment recommendations.

## 2. Monorepo Structure

- `frontend/` — Next.js (App Router, TypeScript strict mode, Tailwind CSS, Framer Motion, Lucide React, Recharts).
- `backend/` — Python FastAPI application with Pydantic settings, structured JSON logging, SQLAlchemy 2.0 ORM, and Alembic migrations.
- `infrastructure/` — Local PostgreSQL initialization scripts and future deployment templates.
- `docs/` — Architecture, database schema, and security/compliance specifications.
- `.github/workflows/` — Continuous integration pipeline for linting, typechecking, unit tests, builds, and Compose validation.

## 3. Architectural Layers (Backend)

```
HTTP Request
   │
   ▼
FastAPI Routers (app/api/v1/endpoints/*)   ── Request validation & OpenAPI contracts
   │
   ▼
Services (app/services/*)                  ── Business workflows & orchestration
   │
   ▼
Repositories (app/repositories/*)          ── Isolated SQLAlchemy queries
   │
   ▼
PostgreSQL (app/models/*)                  ── Normalized relational metadata & lab values
```

## 4. Key Engineering Trade-offs

1. **Object Storage Separation (`medical_documents`):** Document binaries (PDFs, scanned reports) are never stored in PostgreSQL `BYTEA` columns. PostgreSQL stores metadata (`object_storage_bucket`, `object_storage_key`, `sha256_checksum`, `encryption_key_id`), keeping database backups lean and enabling presigned encrypted downloads in Milestone 3.
2. **Cross-Dialect ORM Types (`Uuid`, `JSON().with_variant(JSONB(), "postgresql")`):** Allows PostgreSQL to use native `UUID` and `JSONB` types in production/Docker while enabling fast, zero-dependency in-memory SQLite schema tests in CI.
3. **Authentication, Cookies & Session Revocation Architecture (Milestone 02A / 02A.1):**
   - Passwords are hashed with Argon2id (`argon2-cffi`) and verified against a precomputed dummy hash on unknown emails to mitigate user enumeration.
   - Access tokens are signed JWTs (`HS256`/`HS384`/`HS512`, 15-minute default TTL) held strictly in browser memory (never `localStorage` or `sessionStorage`) and bound to a persistent `auth_sessions.id` (`sid` claim). `get_current_user` validates both JWT claims and the active `auth_sessions` record in PostgreSQL, trading one lightweight indexed primary-key lookup per protected request for immediate logout/replay revocation without adding Redis yet.
   - Refresh tokens are cryptographically random opaque tokens (`secrets.token_urlsafe(48)`) delivered solely via `HttpOnly`, `SameSite=Lax` (`Secure` in staging/production) cookies scoped to `/api/v1/auth`, stored as SHA-256 hashes in `refresh_tokens`, and protected against CSRF by Origin/Referer validation plus a double-submit `X-CSRF-Token` header.
   - Concurrent refresh safety is enforced via PostgreSQL `SELECT ... FOR UPDATE` row locking on `refresh_tokens` combined with frontend single-flight promise deduplication.
   - Authentication endpoints (`/register`, `/login`, `/refresh`) enforce configurable sliding-window rate limits (`429 Too Many Requests` with `Retry-After`).
   - `/api/v1/system/info` reports `authentication_status: "jwt_argon2_active_rbac_foundation"`, and the frontend `/login` page authenticates via `credentials: "include"`.
4. **System-First `Inter` Font Stack:** Avoids build-time network fetches from Google Fonts so Docker, air-gapped, and CI builds remain deterministic.

## 5. Planned Integration Milestones

- **Milestone 2A / 2A.1 (Authentication Foundation & Security Hardening — Complete):** Argon2id password hashing, `HttpOnly` refresh cookies, double-submit CSRF + Origin validation, immediate PostgreSQL-backed session revocation (`auth_sessions`), sliding-window rate limiting, RBAC dependency guards (`ADMIN`, `LABORATORY_STAFF`, `DOCTOR`, `PATIENT`), and in-memory frontend auth flow.
- **Milestone 2B / 2B.1 (Multi-Tenant Architecture, Consent & Hardening — Complete):** `Organization` (`DIAGNOSTIC_LAB`, `HOSPITAL`, `CLINIC`), `OrganizationMembership` (`ORG_ADMIN`, `DOCTOR`, `LABORATORY_STAFF`, `VIEWER`), `PatientOrganization` multi-org relationships with isolated `external_patient_reference`, patient-only consent grant/revocation, centralized 6-step authorization service, immutable `AuditLog` ORM guards, and frontend organization context selector.
- **Milestone 3A (Patient Onboarding & Profile Management — Complete):** Automatic single `Patient` profile creation on registration (`GET/PUT /api/v1/patients/me`), consent-enforced `GET /api/v1/patients/{patient_id}`, hashed single-use `PatientInvitation` workflow with channel verification codes and isolated delivery-provider abstraction (`app/core/delivery.py`), plus `/patients/profile`, `/invitations`, and `/invitations/accept` UI routes.
- **Milestone 3B (Secure Medical Document Management — Complete):** Extended `medical_documents` (`0006_medical_documents`), strict magic-byte validation + SHA-256 integrity (`app/core/file_validation.py`), private storage abstraction (`LocalPrivateFilesystemStorage` with opaque keys & traversal guards for dev/test + fail-closed `S3UnconfiguredStorage` for staging/prod), consent- and tenant-isolated upload/list/metadata/streaming download/soft-delete archival APIs, and `/records` upload/preview workspace.
- **Milestone 4A (OCR Laboratory Report Extraction — Complete):** Local PyMuPDF + Pillow + Tesseract OCR pipeline (`app/core/ocr_engine.py`), deterministic rule-based lab table/line parser (`app/core/lab_parser.py`), asynchronous `DocumentProcessingDispatcher` (`LocalThreadPoolProcessingDispatcher` dev/single-node implementation + `CeleryUnconfiguredDispatcher` fail-closed production stub), `document_processing_jobs` & `extracted_lab_candidates` schema (`0007_ocr_extraction`), and mandatory human review/edit/approve/reject UI inside `/records`.
- **Milestone 4B (Laboratory Test Catalogue & Standardization — Complete):** Canonical 9-category test dictionary, curated unambiguous & ambiguous alias registry (`test_parameter_aliases`), standardized `lab_units` & analyte-specific `unit_conversion_rules`, tenant-isolated `lab_reference_intervals` with sex/age metadata and clear clinical-threshold separation (`0010_lab_test_catalogue`), non-binding suggestion & opt-in conversion provenance inside `/records`, and dedicated `/catalogue` browser & interval management workspace.
- **Milestone 4C / 4C.1 (Longitudinal Biomarker Analytics & Hardening — Complete):** Verified-only historical tracking across `test_results` and `laboratory_reports` (`0011_longitudinal_analytics` indexes with SQL date/pagination pushdown and batched unit-conversion rules), canonical grouping with explicit unit-compatibility, conversion provenance traceability (`conversion_provenance`), unit-converted & demographic-aware reference interval evaluation (withholding classification when uncertain/missing), configurable mathematical pattern heuristics (`ANALYTICS_CONSECUTIVE_CHANGE_THRESHOLD`, `ANALYTICS_SPARSE_GAP_DAYS`), neutral previous-vs-latest/custom comparisons, and interactive `/analytics` + `/` Recharts workspaces.
- **Milestone 5A (Secure Longitudinal Report Generation — Complete):** Programmatic PyMuPDF PDF builder (`app/core/report_pdf.py`), `generated_reports` metadata & checksum schema (`0012_longitudinal_reports`), private object storage persistence (`app/services/report_service.py`) without executing uploaded files or exposing storage paths, independently authorized `/api/v1/reports` creation/listing/metadata/download APIs, and integrated `/analytics` report builder & history panel.
- **Next Milestones (5+):** Encrypted S3 backend + Redis/Celery worker wiring and HL7 FHIR R4 interoperability (`DiagnosticReport`, `Observation`, `Patient`).
