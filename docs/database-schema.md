# LabSense Database Foundation

LabSense uses **PostgreSQL 16** managed through **SQLAlchemy 2.0** and **Alembic** (`backend/alembic/versions/0001_initial_foundation_schema.py`).

## Entity-Relationship Overview

```
users 1 ─── 0..1 patients
                  │
                  ├──< patient_consents >── (optional) users (granted_to_user_id)
                  ├──< medical_documents
                  │         │
                  │         └──< laboratory_reports
                  │                   │
                  │                   └──< test_results >── test_parameters
users 1 ───< audit_logs
```

## Table Reference

### 1. `users`
Stores portal identities for RBAC (`patient`, `doctor`, `lab_technician`, `admin`).
- `password_hash` is nullable during Milestone 1 while authentication is pending.
- Access control: Only `admin` and identity-management services can list or mutate user accounts.

### 2. `patients`
Anchors demographic records and links optionally to a portal `users.id`.
- Includes `is_synthetic` (`BOOLEAN`, default `true`) to strictly segregate demonstration data from real clinical deployments.
- Includes `deleted_at` for soft-delete retention workflows prior to scheduled cryptographic purge.
- Access control: Accessible by the owning `patient`, explicitly consented `doctor` accounts, or `lab_technician` within scoped workflows.

### 3. `patient_consents`
Tracks granular, time-bounded, revocable patient consent (`granted`, `revoked`, `expired`).
- Fields: `patient_id`, `granted_to_user_id`, `purpose` (e.g., `lab_analytics`, `clinical_review`, `ai_summary`), `granted_at`, `revoked_at`, `expires_at`, `revocation_reason`.
- Access control: Only the patient (or authorized legal guardian/admin under documented policy) can grant or revoke consent; API services must check active consent before releasing clinical views.

### 4. `medical_documents`
Indexes uploaded medical files **without storing file bytes in PostgreSQL**.
- Storage pointers: `storage_provider`, `object_storage_bucket`, `object_storage_key` (unique), `sha256_checksum`, `encryption_key_id`.
- Pipeline state: `processing_status` (`pending`, `processing`, `extracted`, `review_required`, `failed`) and `retention_until`.
- Access control: Download access requires valid RBAC + active consent + audit log write, issuing short-lived presigned object-storage URLs.

### 5. `laboratory_reports`
Structured diagnostic report headers optionally linked to a source `medical_documents.id`.
- Fields: `lab_name`, `report_code`, `collected_at`, `reported_at`, `validation_status` (`pending_review`, `validated`, `flagged_quality_alert`, `rejected`), `reviewed_by_user_id`.
- Access control: `lab_technician` and `doctor` roles may update `validation_status`; `patient` role has read-only access to validated reports.

### 6. `test_parameters`
Canonical dictionary of laboratory analytes (`code`, `name`, `category`, `standard_unit`, `reference_low`, `reference_high`, `critical_low`, `critical_high`).
- Access control: Reference data readable by authenticated users; editable only by `admin` / clinical governance roles.

### 7. `test_results`
Individual measurements tied to a `laboratory_reports` header and canonical `test_parameters` entry.
- Captures `raw_parameter_name`, `numeric_value` (`NUMERIC(12,4)`), `text_value`, `unit`, `flag` (`normal`, `low`, `high`, `critical_low`, `critical_high`, `quality_alert`), `extraction_confidence`, and `is_verified`.

### 8. `audit_logs`
Append-only security and compliance trail recording `actor_user_id`, `actor_role`, `action`, `resource_type`, `resource_id`, `outcome`, `ip_address_hash`, and sanitized `metadata_json`.
- **Policy:** Never store raw patient names, test values, or credentials in `metadata_json` or application logs.
- Access control: Write-only from backend services; read-only for `admin` / compliance officers; updates and deletes prohibited at the database role level in production.
