# LabSense Security & Regulatory Architecture

Healthcare information is treated as sensitive personal data (SPDI / health data). All development and testing during Phase 1 uses **exclusively synthetic data**.

## 1. Role-Based Access Control (RBAC)
Four core roles are modeled in `app/models/user.py`:
- `patient` — Read-only access to own records, reports, and consent management.
- `doctor` — Read/review access limited to patients with active, unrevoked `patient_consents`.
- `lab_technician` — Ingestion, OCR verification, and data-quality validation access.
- `admin` — System configuration and audit log oversight without unrestricted PHI browsing.

## 2. Consent & Revocation Enforcement
Every clinical read, analytics aggregation, or AI-summary request will validate an active record in `patient_consents` matching `(patient_id, actor_user_id, purpose)` where `status = 'granted'` and `expires_at` is null or in the future. Revoking consent records `revoked_at` and immediately blocks subsequent non-emergency access.

## 3. Encryption in Transit & at Rest
- **In Transit:** Enforce TLS 1.2+ / TLS 1.3 via reverse proxy / ingress controller (`HTTPS` only, HSTS enabled, strict CORS allowlists).
- **At Rest:**
  - PostgreSQL volume encryption (cloud KMS-backed disk encryption + column-level encryption or application-layer envelope encryption for sensitive identifiers in production).
  - Object storage server-side encryption with customer-managed KMS keys (`SSE-KMS`), tracked per object via `medical_documents.encryption_key_id`.

## 4. Audit Logging & Zero-PHI Application Logs
- Application JSON logs (`app/core/logging.py`) include `request_id` correlation and automatically redact sensitive field names (`patient_name`, `full_name`, `dob`, `aadhaar`, `email`, `phone`, `token`, `password`).
- Sensitive data reads, exports, consent mutations, and document accesses will emit immutable rows to `audit_logs`.

## 5. Secure Document Access
- Document payloads are never stored in PostgreSQL and never served from public static buckets.
- Upload and download flows (Milestone 3) will validate MIME type, enforce size limits, compute SHA-256 checksums, scan files for malware, and issue short-lived (e.g. 60–120s) presigned URLs.

## 6. Session Management (Milestone 2 Plan)
- Short-lived access tokens paired with HTTP-only, `Secure`, `SameSite=Lax` refresh tokens with rotation and server-side revocation list (backed by Redis).
- Idle session timeouts and explicit logout revocation for clinical workstations.

## 7. Data Retention & Deletion Policies
- `medical_documents.retention_until` and `patients.deleted_at` support configurable statutory retention schedules.
- Upon patient erasure request (where not overridden by mandatory statutory medical retention rules), soft-delete triggers scheduled purging of object-storage keys and cryptographic erasure while preserving anonymized audit integrity.

## 8. Regulatory Review for Indian Deployment
Before handling any real Indian patient data, legal and Data Protection Officer (DPO) sign-off is required against:
- **Digital Personal Data Protection Act, 2023 (DPDP Act):** Explicit, itemized, revocable consent notices; purpose limitation; data principal rights (access, correction, erasure, grievance redressal); breach notification workflows; and cross-border transfer restrictions.
- **ABDM / Health Data Management Policy (HDMP) & DISHA Alignment:** Consent artefacts, standardized clinical vocabularies (LOINC / SNOMED CT / HL7 FHIR), and federated health-record exchange readiness.
- **IT Act 2000 & SPDI Rules:** Reasonable security practices (ISO/IEC 27001 alignment) and data localization checks for cloud infrastructure in India (e.g., `ap-south-1` / Mumbai or `ap-south-2` / Hyderabad regions).
