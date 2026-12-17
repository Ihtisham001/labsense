"""Pydantic schemas for Milestone 06D controlled inbound FHIR quarantine & clinician review."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

from app.models.inbound_fhir import (
    InboundDuplicateStatus,
    InboundIngestionStatus,
    PatientMatchStatus,
)


class EnableInboundFhirRequest(BaseModel):
    """Enable/disable inbound FHIR quarantine submissions & rotate HMAC secret."""

    enabled: bool = True
    rotate_signing_secret: bool = False


class InboundIntegrationConfigResponse(BaseModel):
    """Inbound configuration state; raw signing secret returned ONCE on enable/rotation."""

    integration_id: uuid.UUID
    organization_id: uuid.UUID
    inbound_enabled: bool
    has_inbound_signing_secret: bool
    inbound_signing_secret_once: str | None = None
    inbound_endpoint_path: str


class InboundJobResponse(BaseModel):
    """Non-PHI metadata view of an inbound FHIR quarantine submission."""

    id: uuid.UUID
    ingestion_identifier: str
    organization_id: uuid.UUID
    integration_id: uuid.UUID
    submitted_by_user_id: uuid.UUID | None = None
    submission_auth_mode: str
    payload_sha256: str
    payload_size_bytes: int
    fhir_version: str
    root_resource_type: str
    bundle_type: str | None = None
    resource_count: int
    status: InboundIngestionStatus
    validation_valid: bool
    validation_error_count: int
    validation_warning_count: int
    celery_task_id: str | None = None
    attempt_count: int
    max_retries: int
    last_error_category: str | None = None
    last_error_message_safe: str | None = None
    received_at: datetime
    validated_at: datetime | None = None
    completed_at: datetime | None = None
    retention_expires_at: datetime | None = None


class InboundJobListResponse(BaseModel):
    """Paginated organization-scoped inbound FHIR ingestion jobs."""

    items: list[InboundJobResponse]
    total: int


class InboundQuarantineItemResponse(BaseModel):
    """Quarantined resource summary staged for authorized clinician/lab review."""

    id: uuid.UUID
    ingestion_job_id: uuid.UUID
    organization_id: uuid.UUID
    integration_id: uuid.UUID
    integration_name: str | None = None
    resource_type: str
    external_resource_id: str | None = None
    external_identifier_system: str | None = None
    external_identifier_value: str | None = None
    external_version_id: str | None = None
    source_resource_hash: str
    matched_patient_id: uuid.UUID | None = None
    patient_match_status: PatientMatchStatus
    patient_match_notes_json: dict[str, Any] | None = None
    consent_verified: bool
    duplicate_status: InboundDuplicateStatus
    conflicting_test_result_id: uuid.UUID | None = None
    conflict_summary_json: dict[str, Any] | None = None
    raw_code_system: str | None = None
    raw_code: str | None = None
    raw_display_name: str | None = None
    effective_at: datetime | None = None
    source_report_reference: str | None = None
    raw_value_numeric: Decimal | None = None
    raw_value_text: str | None = None
    raw_unit: str | None = None
    reference_low: Decimal | None = None
    reference_high: Decimal | None = None
    reference_range_text: str | None = None
    printed_flag: str | None = None
    mapped_parameter_id: uuid.UUID | None = None
    mapping_status: str
    mapping_confidence: Decimal | None = None
    validation_status: str
    validation_issues_json: list[dict[str, Any]] | None = None
    provenance_json: dict[str, Any] | None = None
    review_status: InboundIngestionStatus
    reviewed_by_user_id: uuid.UUID | None = None
    reviewed_at: datetime | None = None
    review_notes: str | None = None
    rejection_reason: str | None = None
    approved_test_result_id: uuid.UUID | None = None
    approved_report_id: uuid.UUID | None = None
    approved_document_id: uuid.UUID | None = None
    created_at: datetime


class InboundQuarantineItemDetailResponse(InboundQuarantineItemResponse):
    """Authorized clinical review detail including decrypted quarantined FHIR JSON."""

    decrypted_resource_json: dict[str, Any] | None = None


class InboundQuarantineItemListResponse(BaseModel):
    """Paginated organization-scoped quarantined FHIR items."""

    items: list[InboundQuarantineItemResponse]
    total: int


class InboundMatchPatientRequest(BaseModel):
    """Explicit manual patient link for unmatched/ambiguous quarantined resources."""

    patient_id: uuid.UUID
    notes: str | None = Field(default=None, max_length=500)


class InboundReviewDecisionRequest(BaseModel):
    """Clinician review approval, rejection, or additional-review decision."""

    notes: str | None = Field(default=None, max_length=500)
    rejection_reason: str | None = Field(default=None, max_length=500)
    override_parameter_id: uuid.UUID | None = None


class InboundRecoveryResponse(BaseModel):
    """Summary of recovered stalled/un-dispatched inbound ingestion jobs."""

    recovered_count: int
    failed_exhausted_count: int


class InboundOperationsSummaryResponse(BaseModel):
    """Non-PHI operational visibility for inbound FHIR quarantine, scanner & scheduler."""

    organization_id: uuid.UUID
    jobs_received_total: int
    jobs_validated: int
    jobs_quarantined: int
    jobs_awaiting_review: int
    jobs_failed: int
    jobs_retrying: int
    items_quarantined: int
    items_awaiting_review: int
    items_approved: int
    items_rejected: int
    auth_failures_24h: int
    validation_failures_24h: int
    avg_processing_duration_ms: float | None = None
    latest_processing_duration_ms: int | None = None
    last_recovery_run_at: datetime | None = None
    last_recovery_summary: dict[str, Any] | None = None
    last_retention_cleanup_at: datetime | None = None
    last_retention_summary: dict[str, Any] | None = None
    malware_scanner_active: bool
    malware_scanner_status: str
    redis_broker_connected: bool | None = None
    celery_worker_available: bool
    celery_worker_count: int
    retention_beat_enabled: bool
