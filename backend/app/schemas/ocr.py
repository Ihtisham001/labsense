"""Pydantic schemas for asynchronous OCR processing jobs and human review workflow."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.ocr import CandidateReviewStatus, ProcessingJobStatus
from app.schemas.test_catalogue import UnitCompatibilityCheckResponse


class ExtractedPageTextResponse(BaseModel):
    """Page-level OCR/text extraction slice for review side-by-side inspection."""

    page_number: int
    method: str
    text: str
    ocr_confidence: Decimal | None = None


class DocumentProcessingRequest(BaseModel):
    """Optional configuration when requesting OCR extraction for a medical document."""

    model_config = ConfigDict(extra="forbid")

    force_reprocess: bool = False


class DocumentProcessingJobResponse(BaseModel):
    """Processing status, safe error details, and page-indexed OCR text."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    document_id: uuid.UUID
    organization_id: uuid.UUID
    patient_id: uuid.UUID
    purpose: str = "clinical_review"
    status: ProcessingJobStatus
    processing_stage: str
    extraction_method: str | None = None
    page_count: int | None = None
    extracted_text: str | None = None
    extracted_pages: list[ExtractedPageTextResponse] = Field(default_factory=list)
    error_code: str | None = None
    error_message_safe: str | None = None
    last_error_category: str | None = None
    retry_count: int
    max_retries: int = 3
    celery_task_id: str | None = None
    dispatcher_backend: str | None = None
    queue_name: str | None = None
    worker_hostname: str | None = None
    next_retry_at: datetime | None = None
    processing_duration_ms: int | None = None
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None


class ExtractedCandidateResponse(BaseModel):
    """Structured OCR candidate laboratory item awaiting or completing human review."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    processing_job_id: uuid.UUID
    document_id: uuid.UUID
    organization_id: uuid.UUID
    patient_id: uuid.UUID
    test_name_original: str
    normalized_test_name: str | None = None
    result_value_original: str
    is_numeric: bool
    numeric_value: Decimal | None = None
    unit_original: str | None = None
    reference_range_original: str | None = None
    printed_flag: str | None = None
    specimen: str | None = None
    collection_date: str | None = None
    page_number: int
    source_text: str
    ocr_confidence: Decimal | None = None
    parser_confidence: Decimal
    extraction_confidence: Decimal
    needs_review: bool
    review_notes: str | None = None
    review_status: CandidateReviewStatus
    reviewed_by_user_id: uuid.UUID | None = None
    reviewed_at: datetime | None = None
    rejection_reason: str | None = None
    suggested_parameter_id: uuid.UUID | None = None
    suggested_parameter_code: str | None = None
    suggested_parameter_name: str | None = None
    suggested_standard_unit: str | None = None
    mapping_status: str = "unmapped"
    mapping_confidence: Decimal | None = None
    mapping_rationale: str | None = None
    mapped_parameter_id: uuid.UUID | None = None
    mapped_parameter_code: str | None = None
    mapped_parameter_name: str | None = None
    mapped_standard_unit: str | None = None
    mapped_by_user_id: uuid.UUID | None = None
    mapped_at: datetime | None = None
    convert_to_standard_unit: bool = False
    unit_compatibility: UnitCompatibilityCheckResponse | None = None
    confirmed_test_result_id: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class ConfirmedTestResultSummary(BaseModel):
    """Human-verified laboratory measurement persisted in test_results after approval."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    report_id: uuid.UUID
    parameter_id: uuid.UUID | None = None
    source_candidate_id: uuid.UUID | None = None
    raw_parameter_name: str
    numeric_value: Decimal | None = None
    text_value: str | None = None
    unit: str
    reference_low: Decimal | None = None
    reference_high: Decimal | None = None
    reference_range_text: str | None = None
    printed_flag: str | None = None
    page_number: int | None = None
    extraction_confidence: Decimal | None = None
    original_value_text: str | None = None
    original_numeric_value: Decimal | None = None
    original_unit: str | None = None
    standardized_numeric_value: Decimal | None = None
    standardized_unit: str | None = None
    unit_conversion_applied: bool = False
    conversion_provenance_json: dict[str, object] | None = None
    lab_reference_interval_id: uuid.UUID | None = None
    is_verified: bool
    approved_by_user_id: uuid.UUID | None = None
    approved_at: datetime | None = None


class ExtractedResultsListResponse(BaseModel):
    """Paginated candidate review list paired with latest job state and confirmed results."""

    document_id: uuid.UUID
    processing_job: DocumentProcessingJobResponse | None = None
    items: list[ExtractedCandidateResponse]
    confirmed_results: list[ConfirmedTestResultSummary]
    total: int
    offset: int
    limit: int


class CandidateEditRequest(BaseModel):
    """Clinician/lab staff corrections to an unconfirmed OCR candidate."""

    model_config = ConfigDict(extra="forbid")

    test_name_original: str | None = Field(default=None, min_length=1, max_length=200)
    result_value_original: str | None = Field(default=None, min_length=1, max_length=200)
    unit_original: str | None = Field(default=None, max_length=64)
    reference_range_original: str | None = Field(default=None, max_length=160)
    printed_flag: str | None = Field(default=None, max_length=48)


class CandidateRejectRequest(BaseModel):
    """Optional clinical/data-quality reason when rejecting an OCR candidate."""

    model_config = ConfigDict(extra="forbid")

    rejection_reason: str | None = Field(default=None, max_length=500)


class CandidateMappingReviewRequest(BaseModel):
    """Explicit clinical decision confirming or rejecting canonical test mapping."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["confirm", "reject"]
    parameter_id: uuid.UUID | None = None
    convert_to_standard_unit: bool = False


class CandidateApproveRequest(BaseModel):
    """Optional multi-report routing & explicit standardization when approving a candidate."""

    model_config = ConfigDict(extra="forbid")

    report_id: uuid.UUID | None = None
    report_code: str | None = Field(default=None, min_length=1, max_length=80)
    lab_name: str | None = Field(default=None, min_length=1, max_length=180)
    mapped_parameter_id: uuid.UUID | None = None
    confirm_suggested_mapping: bool = False
    convert_to_standard_unit: bool | None = None
    lab_reference_interval_id: uuid.UUID | None = None


class CandidateApproveResponse(BaseModel):
    """Confirmed approval pairing the reviewed candidate and persisted TestResult."""

    candidate: ExtractedCandidateResponse
    confirmed_result: ConfirmedTestResultSummary


class OcrJobOperationalItem(BaseModel):
    """Non-PHI operational view of an OCR background processing job."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    document_id: uuid.UUID
    status: ProcessingJobStatus
    processing_stage: str
    dispatcher_backend: str | None = None
    queue_name: str | None = None
    celery_task_id: str | None = None
    worker_hostname: str | None = None
    retry_count: int
    max_retries: int = 3
    last_error_category: str | None = None
    error_code: str | None = None
    error_message_safe: str | None = None
    processing_duration_ms: int | None = None
    next_retry_at: datetime | None = None
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None


class OcrWorkerStatusResponse(BaseModel):
    """Non-PHI live Celery broker and worker availability probe."""

    backend: str
    queue_name: str
    broker_reachable: bool | None = None
    worker_available: bool | None = None
    active_workers: int = 0
    active_worker_tasks: int = 0
    reserved_worker_tasks: int = 0
    redis_queue_depth: int | None = None
    status_detail: str | None = None


class OcrOperationsSummaryResponse(BaseModel):
    """Organization-scoped operational summary of background OCR jobs (zero PHI)."""

    organization_id: uuid.UUID
    worker_status: OcrWorkerStatusResponse
    queued_count: int
    running_count: int
    completed_count: int
    failed_count: int
    stalled_count: int
    total_retries: int
    average_duration_ms: int | None = None
    outbox_pending_count: int = 0
    outbox_retry_pending_count: int = 0
    outbox_failed_count: int = 0
    recent_failed_jobs: list[OcrJobOperationalItem] = Field(default_factory=list)
    active_jobs: list[OcrJobOperationalItem] = Field(default_factory=list)


class StalledJobsRecoveryRequest(BaseModel):
    """Optional timeout override and re-queue option for stalled OCR job recovery."""

    model_config = ConfigDict(extra="forbid")

    stalled_after_seconds: int | None = Field(default=None, ge=30, le=3600)
    requeue: bool = False


class StalledJobsRecoveryResponse(BaseModel):
    """Result summary for organization-scoped stalled OCR job recovery."""

    organization_id: uuid.UUID
    scanned_active_jobs: int
    recovered_job_ids: list[uuid.UUID] = Field(default_factory=list)
    requeued_job_ids: list[uuid.UUID] = Field(default_factory=list)
    republished_outbox_job_ids: list[uuid.UUID] = Field(default_factory=list)


class OutboxPublishBatchResponse(BaseModel):
    """Non-PHI summary of transactional outbox relay execution."""

    organization_id: uuid.UUID
    published_job_ids: list[uuid.UUID] = Field(default_factory=list)
    retry_scheduled_job_ids: list[uuid.UUID] = Field(default_factory=list)
    failed_job_ids: list[uuid.UUID] = Field(default_factory=list)
