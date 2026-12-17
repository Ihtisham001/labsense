"""Pydantic schemas for Milestone 05A secure longitudinal PDF report generation."""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class GenerateLongitudinalReportRequest(BaseModel):
    """Validated request to generate an authorized longitudinal laboratory PDF report."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    category_slug: str | None = Field(default=None, max_length=64)
    start_date: date | None = None
    end_date: date | None = None
    purpose: str = Field(default="clinical_review", min_length=1, max_length=64)
    include_ai_summary_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def validate_fields(self) -> "GenerateLongitudinalReportRequest":
        if self.start_date is not None and self.end_date is not None:
            if self.start_date > self.end_date:
                raise ValueError("start_date cannot be after end_date.")
        if self.title is not None and not self.title.strip():
            raise ValueError("title cannot be blank.")
        if not self.purpose.strip():
            raise ValueError("purpose cannot be blank.")
        return self


class GeneratedReportResponse(BaseModel):
    """Sanitized report metadata (never exposes internal object storage keys or paths)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    report_identifier: str
    patient_id: uuid.UUID
    organization_id: uuid.UUID | None = None
    requested_by_user_id: uuid.UUID | None = None
    requested_by_role: str
    scope_mode: Literal["patient_self_multi_lab", "organization_scoped"]
    purpose: str
    title: str
    category_slug: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    measurement_count: int
    biomarker_count: int
    unmapped_result_count: int
    flag_count: int
    summary_json: dict[str, object] | None = None
    filename: str
    mime_type: str
    file_size_bytes: int
    sha256_checksum: str
    generated_at: datetime
    created_at: datetime
    retention_expires_at: datetime | None = None
    purged_at: datetime | None = None
    legal_hold: bool = False
    legal_hold_reason: str | None = None
    storage_purge_status: str = "active"


class GeneratedReportLegalHoldRequest(BaseModel):
    """Platform-admin request to enable or release legal hold on a generated report."""

    model_config = ConfigDict(extra="forbid")

    legal_hold: bool
    reason: str | None = Field(default=None, max_length=500)


class GeneratedReportLegalHoldResponse(BaseModel):
    """Sanitized response reflecting generated report legal-hold state."""

    id: uuid.UUID
    legal_hold: bool
    legal_hold_reason: str | None = None


class GeneratedReportListResponse(BaseModel):
    """Paginated generated longitudinal report history for an authorized patient/scope."""

    items: list[GeneratedReportResponse]
    total: int
    offset: int
    limit: int
