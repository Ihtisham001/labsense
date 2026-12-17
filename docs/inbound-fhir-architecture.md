# LabSense — Controlled Inbound HL7 FHIR Ingestion & Quarantine Architecture

> **Status (Milestone 06D):** Implemented as an isolated, consent-enforced **quarantine and clinician-review pipeline**. Incoming FHIR R4 payloads are authenticated, strictly validated, encrypted at rest, matched conservatively inside the target organization only, checked for duplicates/conflicts, and held in quarantine until an authorized clinician (`DOCTOR` or `LABORATORY_STAFF`) approves promotion into verified `laboratory_reports` / `test_results` records. Existing verified clinical measurements are never overwritten automatically.

## 1. Scope & Safety Principle

LabSense treats external HL7 FHIR payloads with the same untrusted-input discipline applied to uploaded PDFs and OCR extractions: **external clinical data must never automatically overwrite verified patient history or issue clinical decisions without authentication, validation, tenant isolation, consent verification, provenance tracking, deduplication, and clinician review.**

Supported FHIR R4 (`4.0.1`) resource types (`inbound_validator.py`):
- `Patient`
- `Observation`
- `DiagnosticReport`
- `DocumentReference`
- `Organization`
- `Practitioner`
- `Bundle` (strictly `collection` or `transaction` Bundles whose entries contain only those 6 resource types)

**Explicit Decisions (Milestone 06D.2):**
- **FHIR `document` Bundles Unsupported (Option B):** `Bundle.type = "document"` requires a mandatory `Composition` resource. Because `Composition` is outside the inbound quarantine resource allowlist without a reviewed clinical-composition workflow, inbound `document` (and `batch`) Bundles are explicitly rejected upfront with `400 unsupported_inbound_bundle_type`.
- **`DocumentReference.attachment.url` Unsupported:** LabSense never fetches arbitrary external attachment URLs during inbound quarantine. Any `DocumentReference` declaring `attachment.url` is explicitly rejected with `400 inbound_external_attachment_url_unsupported`; only inline base64 `attachment.data` (allowlisted MIME types, decoded byte size bounds, and mandatory malware scan before promotion) is accepted.

## 2. Implemented Control Gates

### 2.1 Inbound Authentication & Anti-Replay (`inbound_fhir.py` / `inbound_fhir_service.py`)
- Submissions target `POST /api/v1/organizations/{organization_id}/integrations/{integration_id}/inbound` and require `external_fhir_integrations.inbound_enabled = true` and an active (`!= REVOKED`) organization integration.
- Supports EITHER:
  1. Authenticated organization member Bearer session (`DOCTOR`, `LABORATORY_STAFF`, or `ORG_ADMIN` — `VIEWER` and `PATIENT` denied), OR
  2. Signed external source request headers: `X-LabSense-Signature` (`sha256=<hex>` computed as `HMAC-SHA256(signing_secret, f"{timestamp}.{nonce}.{sha256_hex(raw_body)}")` over the exact raw HTTP body bytes, checked with `hmac.compare_digest`), `X-LabSense-Timestamp` (integer UNIX epoch seconds bounded by `±INBOUND_FHIR_TIMESTAMP_SKEW_SECONDS`), and single-use `X-LabSense-Nonce` (12–128 chars) enforced via PostgreSQL unique constraint `uq_inbound_fhir_job_nonce` + atomic DB rollback cleanup on concurrent replay collisions (`409 Conflict`).
- Early `Content-Length` bounds + sliding-window rate limiting (`INBOUND_FHIR_RATE_LIMIT_MAX`) protect endpoints before buffering large bodies. All auth failures record non-PHI `inbound.auth_failed` audit entries without exposing secrets, signatures, or nonces.

### 2.2 Payload Quarantine, Sanitization, Encryption & Retention
- Enforces `INBOUND_FHIR_MAX_PAYLOAD_BYTES` (`1 MiB` default), strict JSON parsing (rejecting `NaN`/`Infinity` and nesting > 24), FHIR ID regex (`[A-Za-z0-9\-\.]{1,64}`), path/query-injection guards on `reference`, active HTML/script/XSS URI checks (`<script`, `javascript:`, `onerror=`, `<iframe>`/`<svg>`), strict attachment allowlisting (`application/pdf`, `text/plain`, `application/fhir+json`, `application/json`, `image/png`, `image/jpeg`), base64 decode validation + size caps, HTTPS-only `attachment.url` enforcement (never auto-fetched), and HL7 FHIR R4 (`4.0.1`) Bundle/resource validation (`fhir.resources.R4B` + LabSense R4 invariants including duplicate `fullUrl`, dangling `urn:uuid:`/`Resource/id` refs, single-patient/single-org Bundle checks, and strict `transaction`/`document` structure rules).
- Raw incoming payloads (`q1:` blobs in `DocumentStorageBackend`) and extracted per-resource JSON (`inbound_fhir_quarantine_items.encrypted_resource_json`) are encrypted via domain-separated HKDF-SHA256 + AES-256-GCM (`INBOUND_QUARANTINE_ENCRYPTION_KEY`, required in staging/prod to be ≥ 32 chars and distinct from JWT, MFA, and integration OAuth keys).
- **Attachment Malware Scanning:** Approving a `DocumentReference` with inline base64 `attachment.data` decodes and scans bytes via `scan_document_bytes_or_reject` (`ClamAVStreamScanner` in staging/prod; fails closed with `503`/`422` if unconfigured or unreachable) before persisting an encrypted `MedicalDocument` in `DocumentStorageBackend`.
- **Scheduled Retention Cleanup (`retention_service.py`):** Idempotent periodic cleanup (`run_scheduled_retention_cleanup`) deletes expired `.fhir.enc` storage blobs and wipes `encrypted_resource_json` once `retention_expires_at` has elapsed, while preserving non-PHI job provenance and `audit_logs` forever and skipping items under `MedicalDocument.legal_hold = true`.

### 2.3 Conservative Organization-Scoped Patient Identity Matching & Limitations
- Matching runs **strictly within `organization_id`** using verified `PatientOrganization.external_patient_reference` or organization-linked `Patient.mrn` (including `subject.identifier.value` and in-bundle `Patient` `fullUrl` resolution). Unresolved `urn:uuid:` or non-Patient references never trigger identifier matching.
- Never auto-merges or links patients based solely on name, date of birth, email, or phone number (`AMBIGUOUS` / `UNMATCHED` require manual clinician linking). LabSense currently assumes patient identities are pre-onboarded inside the receiving organization or manually verified by a clinician.

### 2.4 Clinical Integrity, DiagnosticReport Linkage & Known Interoperability Limitations
- Extracts verbatim external values, units, codes, display names, effective timestamps, and source identifiers without coercing incompatible units or fabricating LOINC codes.
- Duplicate/conflict checks across verified and historical org items record `unique`, `exact_duplicate`, `updated_version`, `conflicting_measurement` (preserving prior verified `TestResult` intact), or `repeated_report`.
- Approving a `DiagnosticReport` that declares `result` `Observation/...` references requires those observations to belong to the same matched patient and be approved (`409 inbound_report_missing_observations` otherwise), preventing incomplete verified reports.
- **Production & Staging Configuration (ClamAV + Beat + Broker):**
  - Malware scanning: set `MALWARE_SCANNER_BACKEND=clamav`, `MALWARE_SCANNER_HOST=clamav`, `MALWARE_SCANNER_PORT=3310`, `MALWARE_SCANNER_TIMEOUT_SECONDS=10`, `MALWARE_SCANNER_MAX_STREAM_BYTES=26214400`, `MALWARE_SCANNER_FAIL_OPEN=false`, and deploy with `--profile security` (private Docker network only — never publish port `3310`).
  - Scheduled retention cleanup: deploy the `celery-beat` service (`celery -A app.core.celery_app:celery_app beat`) with `MAINTENANCE_CLEANUP_INTERVAL_SECONDS=3600` (configurable), Redis `maintenance_retention_cleanup_lock` (`SET NX EX`) overlap protection, and non-PHI `audit_logs` tracking (`retention.cleanup_executed` / `retention.cleanup_failed`).
  - Redis & Celery recovery: Redis runs with AOF (`appendonly yes`), `visibility_timeout=3600`, `task_acks_late=True`, `task_reject_on_worker_lost=True`, and PostgreSQL transactional state + `recover_stalled_inbound_jobs` (`FOR UPDATE SKIP LOCKED`) so queued jobs recover cleanly across Redis or worker restarts.
- **Limitations & Production Prerequisites:** LabSense provides HL7 FHIR R4 (`4.0.1`) quarantine support only (unsupported resources such as `MedicationRequest`/`AllergyIntolerance` and `document`/`batch` Bundles are rejected). LabSense does **not** claim HL7 Inferno certification, ABDM certification, or turnkey Epic/Cerner compatibility. Production deployment requires: separate `AUTH_JWT_SECRET`, `AUTH_MFA_ENCRYPTION_KEY`, `INTEGRATION_SECRET_ENCRYPTION_KEY`, and `INBOUND_QUARANTINE_ENCRYPTION_KEY` (≥ 32 chars via KMS/secrets manager), live ClamAV (`MALWARE_SCANNER_BACKEND=clamav`), private S3 SSE-KMS storage (`DOCUMENT_STORAGE_BACKEND=s3_compatible`), and Redis/TLS broker isolation.

### 2.5 Background Processing & Recovery (`app/tasks/inbound_fhir_tasks.py`)
- Celery task `labsense.integration.process_inbound_fhir(job_id)` receives only the opaque `job_id`, validates that the integration and job remain active (`FAILED` on revoked integration), executes bounded retries (`INBOUND_FHIR_MAX_RETRIES`), and supports concurrency-safe `FOR UPDATE SKIP LOCKED` stalled-job recovery (`POST /inbound-fhir/jobs/recover`).

### 2.6 Clinician Approval, Consent Verification & Immutable Audit
- `DOCTOR` or `LABORATORY_STAFF` can inspect full decrypted detail (`GET /inbound-fhir/items/{item_id}`), link a verified org patient, request extra review, reject, or approve.
- **Consent Gate:** Before promoting an `Observation` or `DiagnosticReport` to a verified `LaboratoryReport` / `TestResult`, `approve` enforces `authorize_patient_clinical_access` (`ClinicalAccessPurpose.RECORD_WRITE`) requiring active, non-expired `PatientConsent` AND active non-revoked source integration.
- Every lifecycle transition emits non-PHI append-only `audit_logs` events (`fhir.inbound_received`, `fhir.inbound_processed`, `fhir.inbound_patient_matched`, `fhir.inbound_approved`, `fhir.inbound_rejected`, `fhir.inbound_review_requested`, `fhir.inbound_failed`, `fhir.inbound_quarantine_purged`).
