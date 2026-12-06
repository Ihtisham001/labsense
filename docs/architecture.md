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
3. **Authentication Deferred to Milestone 2:** Rather than shipping insecure placeholder login logic, the backend explicitly exposes `authentication_status: "not_implemented_future_milestone"` in `/api/v1/system/info`, and the frontend `/login` route is clearly labelled as a UI preview.
4. **System-First `Inter` Font Stack:** Avoids build-time network fetches from Google Fonts so Docker, air-gapped, and CI builds remain deterministic.

## 5. Planned Integration Milestones

- **Milestone 2 (Identity & Access):** OIDC/JWT authentication, password hashing (`argon2`), RBAC guards, session management, and consent enforcement middleware.
- **Milestone 3 (Document Pipeline):** S3-compatible encrypted object storage, Celery + Redis asynchronous workers, PyMuPDF + Tesseract OCR extraction, and unit normalization.
- **Milestone 4 (Analytics & Interoperability):** Pandas/NumPy/Scikit-learn longitudinal anomaly detection, AI-assisted non-diagnostic summaries, and HL7 FHIR R4 resource mapping (`DiagnosticReport`, `Observation`, `Patient`).
