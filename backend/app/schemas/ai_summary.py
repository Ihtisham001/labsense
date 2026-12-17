"""Pydantic schemas for Milestone 05C evidence-grounded AI laboratory intelligence."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

EvidenceCategory = Literal[
    "observed_data",
    "mathematical_flag",
    "missing_or_uncertain",
    "general_educational_information",
]


class GenerateAiSummaryRequest(BaseModel):
    """Authorized request scope for generating a grounded AI laboratory summary."""

    model_config = ConfigDict(extra="forbid")

    category_slug: str | None = Field(default=None, max_length=64)
    start_date: date | None = None
    end_date: date | None = None
    purpose: str = Field(default="clinical_review", min_length=1, max_length=64)
    focus_parameter_codes: list[str] | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def validate_scope(self) -> "GenerateAiSummaryRequest":
        if self.start_date is not None and self.end_date is not None:
            if self.start_date > self.end_date:
                raise ValueError("start_date cannot be after end_date.")
        if not self.purpose.strip():
            raise ValueError("purpose cannot be blank.")
        return self


class AiInputMeasurement(BaseModel):
    """Minimum-necessary verified laboratory measurement passed to the AI layer."""

    source_result_id: uuid.UUID
    canonical_code: str | None = None
    test_name: str
    category: str | None = None
    measurement_date: str
    original_value_text: str
    original_unit: str
    comparable_numeric_value: Decimal | None = None
    comparable_unit: str | None = None
    unit_conversion_applied: bool = False
    unit_compatibility_note: str
    reference_status: Literal["evaluated", "missing", "uncertain"]
    reference_position: Literal[
        "within_reference", "below_reference", "above_reference", "unclassified"
    ]
    reference_low: Decimal | None = None
    reference_high: Decimal | None = None
    reference_unit: str | None = None
    reference_rationale: str
    laboratory_name: str


class AiInputComparison(BaseModel):
    """Structured longitudinal mathematical comparison derived by analytics_service."""

    canonical_code: str | None = None
    canonical_name: str
    comparison_status: Literal[
        "compared",
        "insufficient_data",
        "incompatible_units",
        "qualitative_not_comparable",
    ]
    previous_result_id: uuid.UUID | None = None
    latest_result_id: uuid.UUID | None = None
    previous_value: str | None = None
    latest_value: str | None = None
    comparable_unit: str | None = None
    absolute_difference: Decimal | None = None
    percentage_change: Decimal | None = None
    direction: Literal["increased", "decreased", "unchanged", "not_comparable"]


class AiInputFlag(BaseModel):
    """Verified mathematical analytical pattern flag forwarded for structured summary."""

    flag_id: str
    result_id: uuid.UUID | None = None
    canonical_code: str | None = None
    canonical_name: str
    flag_type: str
    severity: Literal["info", "attention"]
    title: str
    explanation: str
    rule_basis: str


class AiInputLimitation(BaseModel):
    """Explicit missing-data, interval-uncertainty, or incompatible-unit gap."""

    kind: Literal[
        "missing_interval",
        "uncertain_interval",
        "incompatible_units",
        "sparse_or_missing_history",
        "unmapped_result",
        "insufficient_history",
    ]
    label: str
    detail: str
    source_result_ids: list[uuid.UUID] = Field(default_factory=list)


class AiIntelligenceInputPayload(BaseModel):
    """Strictly verified, minimal, non-PHI structured input for AI intelligence."""

    scope_mode: Literal["patient_self_multi_lab", "organization_scoped"]
    start_date: date | None = None
    end_date: date | None = None
    total_verified_results: int
    canonical_biomarker_count: int
    unmapped_result_count: int
    focus_parameter_codes: list[str] = Field(default_factory=list)
    verified_measurements: list[AiInputMeasurement] = Field(default_factory=list)
    comparisons: list[AiInputComparison] = Field(default_factory=list)
    pattern_flags: list[AiInputFlag] = Field(default_factory=list)
    missing_and_uncertain_items: list[AiInputLimitation] = Field(default_factory=list)


class AiGroundedStatement(BaseModel):
    """Single structured summary statement traceable to verified source measurements or flags."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    statement: str = Field(min_length=1, max_length=2000)
    evidence_category: EvidenceCategory
    source_result_ids: list[uuid.UUID] = Field(default_factory=list)
    source_flag_ids: list[str] = Field(default_factory=list)


class AiEducationalExplanation(BaseModel):
    """General educational explanation explicitly separated from patient-specific results."""

    model_config = ConfigDict(extra="forbid")

    canonical_code: str | None = Field(default=None, max_length=64)
    test_name: str = Field(min_length=1, max_length=200)
    explanation: str = Field(min_length=1, max_length=1500)
    evidence_category: Literal["general_educational_information"] = (
        "general_educational_information"
    )
    related_result_ids: list[uuid.UUID] = Field(default_factory=list)


class AiSummaryStructuredContent(BaseModel):
    """Validated 7-part AI laboratory summary strictly grounded in verified inputs."""

    model_config = ConfigDict(extra="forbid")

    overall_summary: AiGroundedStatement
    important_measurements: list[AiGroundedStatement] = Field(default_factory=list)
    outside_reference_measurements: list[AiGroundedStatement] = Field(default_factory=list)
    historical_changes: list[AiGroundedStatement] = Field(default_factory=list)
    mathematical_pattern_flags: list[AiGroundedStatement] = Field(default_factory=list)
    missing_data_and_limitations: list[AiGroundedStatement] = Field(default_factory=list)
    educational_explanations: list[AiEducationalExplanation] = Field(default_factory=list)


class AiSourceReference(BaseModel):
    """Exact verified measurement provenance resolving AI source_result_ids for users."""

    result_id: uuid.UUID
    report_id: uuid.UUID
    measurement_date: datetime
    test_name: str
    canonical_code: str | None = None
    original_value_text: str
    original_unit: str
    comparable_value_text: str | None = None
    reference_status: Literal["evaluated", "missing", "uncertain"]
    reference_position: Literal[
        "within_reference", "below_reference", "above_reference", "unclassified"
    ]
    laboratory_name: str
    report_code: str


class AiSummaryResponse(BaseModel):
    """Complete authorized, traceable, non-diagnostic AI laboratory intelligence response."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    summary_identifier: str
    patient_id: uuid.UUID
    organization_id: uuid.UUID | None = None
    requested_by_user_id: uuid.UUID | None = None
    requested_by_role: str
    scope_mode: Literal["patient_self_multi_lab", "organization_scoped"]
    purpose: str
    category_slug: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    provider_name: str
    model_name: str
    prompt_version: str
    measurement_count: int
    biomarker_count: int
    flag_count: int
    summary: AiSummaryStructuredContent
    source_references: list[AiSourceReference] = Field(default_factory=list)
    non_diagnostic_disclaimer: str = (
        "AI-assisted educational and analytical summary generated solely from verified LabSense "
        "records. Never a verified laboratory result, medical diagnosis, or treatment advice."
    )
    verified_only_notice: str = (
        "Strictly excludes pending, edited, rejected, and unverified OCR candidates."
    )
    generated_at: datetime
    retention_expires_at: datetime
    created_at: datetime


class AiSummaryListResponse(BaseModel):
    """Paginated authorized history of non-deleted AI laboratory summaries."""

    items: list[AiSummaryResponse]
    total: int
    offset: int
    limit: int
