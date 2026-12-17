# LabSense Database Foundation

LabSense uses **PostgreSQL 16** managed through **SQLAlchemy 2.0** and **Alembic** (`0001_initial_foundation_schema.py`, `0002_auth_foundation.py`, `0003_auth_hardening.py`, `0004_multi_tenant_and_consent.py`, `0005_patient_onboarding_and_invitations.py`, `0006_medical_documents.py`, `0007_ocr_extraction.py`, `0008_ocr_hardening.py`).

## Entity-Relationship Overview

```
organizations 1 ──< organization_memberships >── 1 users
      │                                              │
      ├──< patient_invitations                       │
      ├──< patient_organizations >── 1 patients ─────┘ (0..1)
      │                                  │
      ├──< patient_consents ─────────────┤
      ├──< medical_documents ────────────┤
      │         │                        │
      │         └──< laboratory_reports ─┘
      │                   │
      │                   └──< test_results >── test_parameters
      └──< audit_logs >── users
```

## Table Reference

### 1. `users`
Stores portal identities for RBAC (`patient`, `doctor`, `laboratory_staff`, `admin`).
- Includes `password_hash` (Argon2id hash, never plaintext), `is_active`, and `last_login_at`.
- Access control: Only `admin` and identity-management services can list or mutate user accounts.

### 1a. `auth_sessions`
Tracks active and revoked authentication sessions (`id` matches JWT `sid` and `refresh_tokens.token_family_id`).
- Tracks `user_id`, `expires_at`, `revoked_at`, and `revocation_reason` for immediate JWT session revocation on logout or refresh-token replay.

### 1b. `refresh_tokens`
Stores SHA-256 hashes of opaque refresh tokens (`token_hash`, 64-char hex) for rotation and revocation.
- Tracks `user_id`, `token_family_id`, `replaced_by_token_id`, `expires_at`, `revoked_at`, and `revocation_reason`.
- Plaintext refresh tokens are never stored in PostgreSQL.

### 2. `organizations`, `organization_memberships`, and `patient_organizations`
- `organizations`: Tenant entities (`diagnostic_lab`, `hospital`, `clinic`) with `status` (`active`, `suspended`, `archived`) and optional unique `registration_identifier`.
- `organization_memberships`: Associates a `user_id` with an `organization_id`, organization-scoped `role` (`org_admin`, `doctor`, `laboratory_staff`, `viewer`), and `status` (`active`, `invited`, `suspended`, `revoked`), enforced unique per `(user_id, organization_id)`.
- `patient_organizations`: Links a `patient_id` to zero or more organizations (`status`: `active`, `inactive`, `revoked`) with an optional `external_patient_reference` unique within `(organization_id, external_patient_reference)` so internal identifiers never leak across tenants.

### 2a. `patients`
Anchors demographic, contact, and clinical-record profiles, linked uniquely to `users.id` (`unique`).
- Extended in `0005` with optional `gender`, `phone_number`, `email`, `blood_group`, `address`, `city`, `state`, `postal_code`, `country`, `emergency_contact_name`, `emergency_contact_phone` (no government ID numbers stored).
- Includes `is_synthetic` (`BOOLEAN`, default `true`) and `deleted_at` for soft-delete retention workflows.
- Access control: Editable only by the owning `patient` (`PUT /api/v1/patients/me`); readable by org members only via `authorize_patient_clinical_access` (`GET /api/v1/patients/{patient_id}`).

### 2b. `patient_invitations`
Stores organization-scoped, single-use onboarding invitations (`token_hash`, `verification_code_hash` SHA-256 digests; never plaintext).
- Tracks `delivery_channel` (`email`, `sms`), `invited_email`, `invited_phone`, `external_patient_reference`, `status` (`pending`, `accepted`, `expired`, `revoked`), `expires_at`, `accepted_at`, `revoked_at`, and `verification_attempts`.
- Accepting an invitation creates a `patient_organizations` link only and never grants `patient_consents`.

### 3. `patient_consents`
Tracks granular, organization-scoped, time-bounded, revocable patient consent (`granted`, `revoked`, `expired`).
- Fields: `patient_id`, `organization_id`, `granted_to_user_id`, `recorded_by_user_id`, `revoked_by_user_id`, `purpose`, `policy_version`, `status`, `granted_at`, `revoked_at`, `expires_at`, `revocation_reason`, `audit_metadata`.
- Access control: Never created automatically on registration; enforced by `authorize_patient_clinical_access` before any clinical read.

### 4. `medical_documents`
Indexes uploaded medical files **without storing file bytes in PostgreSQL**, scoped via `organization_id` and `patient_id`.
- Milestone 03B metadata & archival columns (`0006`): `document_category` (`laboratory_report`, `blood_test_report`, `radiology_report`, `prescription`, `discharge_summary`, `medical_history`, `other`), `description`, `document_date`, `document_status` (`active`, `archived`), `archived_at`, `archived_by_user_id`, `archive_reason`, and composite indexes `(organization_id, patient_id, document_status, created_at)` and `(patient_id, document_status, created_at)`.
- Internal storage pointers (never returned by API responses): `storage_provider`, `object_storage_bucket`, `object_storage_key` (unique randomized key), `sha256_checksum`, `encryption_key_id`.
- Pipeline state: `processing_status` (`pending`, `processing`, `extracted`, `review_required`, `failed`) and `retention_until`.
- Access control: Upload/list/metadata/download/archival require owning-patient access or full 6-step `authorize_patient_clinical_access` enforcement, emit audit log rows (`document.uploaded`, `document.upload_rejected`, `document.listed`, `document.viewed`, `document.downloaded`, `document.archived`), and stream downloads privately without public URLs.

### 5. `laboratory_reports`
Structured diagnostic report headers optionally linked to a source `medical_documents.id`.
- Fields: `lab_name`, `report_code`, `collected_at`, `reported_at`, `validation_status` (`pending_review`, `validated`, `flagged_quality_alert`, `rejected`), `reviewed_by_user_id`.
- Access control: `laboratory_staff` and `doctor` roles may update `validation_status`; `patient` role has read-only access to validated reports.

### 6. `test_parameters`, `test_parameter_aliases`, `lab_units`, `unit_conversion_rules`, and `lab_reference_intervals` (Milestone 04B)
Canonical dictionary and standardization catalogue (`0010_lab_test_catalogue`):
- `test_parameters`: Canonical analytes (`code`, `name`, `category`, `category_slug`, `loinc_code`, `value_type`, `standard_unit`, `is_active`). `reference_low`, `reference_high`, `critical_low`, `critical_high` remain nullable (`NULL` for seeded items) so LabSense never invents clinically authoritative reference ranges.
- `test_parameter_aliases`: Alternative names (`alias_name`, `normalized_alias`, `is_ambiguous`, `match_priority`) decoupled from canonical names with unique `(parameter_id, normalized_alias)` so ambiguous aliases can point to multiple parameters and require manual confirmation.
- `lab_units`: Canonical measurement units (`code`, `display_name`, `dimension`, `is_active`).
- `unit_conversion_rules`: Strictly analyte-bound conversion rules (`parameter_id`, `from_unit`, `to_unit`, `multiplier`, `offset_value`, `formula_description`, `scientific_basis`) preventing generic unvalidated conversions or qualitative coercion.
- `lab_reference_intervals`: Tenant- and laboratory-specific reference intervals (`organization_id`, `parameter_id`, `laboratory_name`, `unit`, `interval_type`, `sex_applicability`, `age_min_years`, `age_max_years`, `reference_low`, `reference_high`, `reference_text`, `source_note`), strictly separated from clinical diagnostic thresholds.
- Access control: Catalogue reads available to authenticated users; global canonical test/alias writes require `ADMIN` or clinical/admin org staff; laboratory reference intervals are strictly tenant-isolated and editable only by `ORG_ADMIN`, `DOCTOR`, and `LABORATORY_STAFF`. Patients and `VIEWER` accounts cannot mutate catalogue or interval entries.

### 7. `test_results`
Individual measurements tied to a `laboratory_reports` header and optional canonical `test_parameters` entry (`nullable` by design so clinician-approved analytes from external laboratories that have no pre-seeded canonical `TestParameter` dictionary code or rejected mappings retain their exact original name, unit, and printed reference range without forcing dictionary coercion or inventing ranges).
- Captures `raw_parameter_name`, `numeric_value` (`NUMERIC(12,4)`), `text_value`, `unit` (`VARCHAR(64)`), original verbatim snapshot (`original_value_text`, `original_numeric_value`, `original_unit`), optional explicitly approved conversion outputs (`standardized_numeric_value`, `standardized_unit`, `unit_conversion_applied`, `conversion_provenance_json`), optional `lab_reference_interval_id`, `reference_low`, `reference_high`, `reference_range_text`, `printed_flag`, `page_number`, `flag` (`normal`, `low`, `high`, `critical_low`, `critical_high`, `quality_alert`), `extraction_confidence`, `is_verified`, `source_candidate_id` (`UNIQUE` FK ensuring idempotent single confirmation per candidate), `approved_by_user_id`, and `approved_at`.

### 7a. `document_processing_jobs`, `ocr_dispatch_outbox_events`, and `extracted_lab_candidates` (Milestone 04A–05B.1)
- `document_processing_jobs`: Tracks async OCR `purpose`, status (`queued`, `running`, `completed`, `failed`), `processing_stage`, `extraction_method`, `page_count`, `extracted_text`, `extracted_pages_json` (including per-page `ocr_confidence`), safe `error_code`/`error_message_safe`, `retry_count`, and durable Celery correlation/telemetry (`celery_task_id`, `dispatcher_backend`, `queue_name`, `worker_hostname`, `max_retries`, `last_error_category`, `next_retry_at`, `execution_lease_expires_at`, `processing_duration_ms` via `0013`–`0014`), with partial unique index `uq_doc_proc_jobs_active_document` preventing duplicate concurrent jobs per document and `(organization_id, status, created_at)` index for non-PHI operational telemetry.
- `ocr_dispatch_outbox_events` (`0014_ocr_transactional_outbox`): Stores durable non-PHI dispatch intent (`job_id` `NOT NULL` FK `ON DELETE CASCADE`, `organization_id`, `event_type`, `destination_queue`, `celery_task_id`, opaque `payload_json`, `status` [`pending`, `retry_pending`, `published`, `failed`, `cancelled`], `attempt_count`, `max_attempts`, `next_attempt_at`, `last_attempt_at`, `published_at`, `last_error_category`, `last_error_safe`), indexed by `(status, next_attempt_at, created_at)` and constrained by partial unique index `uq_ocr_outbox_active_job` for at-most-one active dispatch intent per job.
- `ai_lab_summaries` (`0015_ai_intelligence_summaries`): Persists authorized structured AI educational summaries (`summary_identifier`, `patient_id`, `organization_id`, `requested_by_user_id`, `scope_mode`, `purpose`, filter metadata, `provider_name`, `model_name`, `prompt_version`, `input_digest_sha256`, `source_result_ids_json`, `source_references_json`, `summary_json`, `generated_at`, `retention_expires_at`, `deleted_at`) so AI interpretations stay auditable, retention-bounded, deletable, and isolated from `test_results`.
- `extracted_lab_candidates`: Stores unconfirmed deterministic extractions (`test_name_original`, optional `normalized_test_name`, `result_value_original`, `is_numeric`, `numeric_value`, `unit_original`, `reference_range_original`, `printed_flag`, `specimen`, `collection_date`, `page_number`, `source_text`, separate `ocr_confidence` vs. heuristic `parser_confidence`, conservative `extraction_confidence`, `needs_review`, `review_notes`, `review_status` [`pending`, `edited`, `approved`, `rejected`], reviewer/rejection audit columns, and `confirmed_test_result_id`). `laboratory_reports` enforces unique `(document_id, organization_id, report_code)` via `uq_laboratory_reports_doc_org_code` (`WHERE document_id IS NOT NULL`), allowing multiple distinct reports from one document while preserving concurrency-safe default-report creation. Only explicitly approved candidates are promoted to `test_results`.

### 8. `fhir_export_records` (`0018_fhir_interoperability`, Milestone 06B)
Metadata-only ledger tracking authorized HL7 FHIR R4 (`4.0.1`) exports:
- Tracks `export_identifier` (`UNIQUE`), `patient_id`, `organization_id`, `requested_by_user_id`, `requested_by_role`, `scope_mode`, `purpose`, `fhir_version`, `resource_type`, `target_resource_id`, `bundle_type`, `resource_count`, `observation_count`, `unmapped_terminology_count`, `validation_status`, `validation_error_count`, `validation_warning_count`, non-PHI `summary_json` (issue/unmapped code counts only), and `exported_at`.
- **Privacy Guarantee:** Raw exported FHIR JSON bundles and patient/clinical PHI values are never persisted in `fhir_export_records`.

### 8a. `external_fhir_integrations`, `smart_oauth_launch_states`, and `fhir_outbound_transfer_jobs` (`0019`, Milestone 06C)
- `external_fhir_integrations`: Organization-scoped registry storing `fhir_base_url`, `fhir_version`, `environment_type`, explicit `is_local_sandbox` flag, `auth_method`, SMART/OIDC endpoints (`smart_authorize_url`, `smart_token_url`, `smart_issuer`, `smart_jwks_url`, `smart_client_id`), AES-256-GCM encrypted credentials/tokens (`encrypted_client_secret`, `encrypted_access_token`, `encrypted_refresh_token` — zero raw secrets returned by APIs), connection health status, and parsed non-PHI `capability_summary_json`.
- `smart_oauth_launch_states`: Single-use short-lived OAuth CSRF state tokens (`state_hash` SHA-256 unique, `consumed_at`, `expires_at`), `oidc_nonce`, and AES-GCM `encrypted_pkce_verifier` consumed under row-level locking during `/smart/callback`.
- `fhir_outbound_transfer_jobs`: Explicit outbound transfer audit & retry state (`transfer_identifier`, `idempotency_key_hash` with partial unique index `uq_fhir_outbound_idempotency`, `celery_task_id`, `attempt_count`, `remote_status_code`, safe non-PHI `last_error_category`/`last_error_message_safe`). Never stores raw FHIR payloads, OAuth tokens, or clinical PHI.

### 9. `audit_logs`
Append-only security and compliance trail recording `actor_user_id`, `actor_role`, `action`, `resource_type`, `resource_id`, `outcome`, `ip_address_hash`, and sanitized `metadata_json`.
- **Policy:** Never store raw patient names, test values, or credentials in `metadata_json` or application logs.
- Access control: Write-only from backend services; read-only for `admin` / compliance officers; updates and deletes prohibited at the database role level in production.

### `inbound_fhir_ingestion_jobs` & `inbound_fhir_quarantine_items` (Migration `0020`)
- Tenant-isolated quarantine staging for external HL7 FHIR R4 submissions (`PATIENT`, `OBSERVATION`, `DIAGNOSTIC_REPORT`, `DOCUMENT_REFERENCE`, `ORGANIZATION`, `PRACTITIONER`, and `BUNDLE`).
- Raw payloads are stored encrypted in `DocumentStorageBackend` (`payload_storage_key` + `payload_sha256`); per-item FHIR JSON is encrypted at rest (`encrypted_resource_json`) using HKDF + AES-256-GCM so zero plaintext FHIR clinical payloads reside in database JSON columns, Redis, or logs.
- Enforces `uq_inbound_job_idempotency` `(organization_id, integration_id, idempotency_key)` and `uq_inbound_item_approved_result` (`approved_test_result_id WHERE approved_test_result_id IS NOT NULL`), plus non-overwriting conflict linkage (`conflicting_test_result_id`) and conservative patient matching (`UNMATCHED`, `AMBIGUOUS`, `MATCHED_VERIFIED_IDENTIFIER`, `MANUALLY_LINKED`).
