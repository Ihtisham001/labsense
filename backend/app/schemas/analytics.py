"""Pydantic schemas for Milestone 04C longitudinal biomarker tracking and analytics."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.test_catalogue import LabReferenceIntervalResponse


class ReferenceIntervalEvaluationResponse(BaseModel):
    """Transparent reference-interval evaluation distinguishing lab ranges from diagnoses."""

    status: Literal["evaluated", "missing", "uncertain"]
    source: Literal["linked_lab_interval", "org_lab_interval", "report_printed_range", "none"]
    interval_id: uuid.UUID | None = None
    laboratory_name: str | None = None
    unit: str | None = None
    sex_applicability: str | None = None
    age_min_years: Decimal | None = None
    age_max_years: Decimal | None = None
    reference_low: Decimal | None = None
    reference_high: Decimal | None = None
    reference_text: str | None = None
    position: Literal["within_reference", "below_reference", "above_reference", "unclassified"]
    rationale: str
    disclaimer: str = (
        "Laboratory reference interval comparison only; not a medical diagnosis or "
        "clinical treatment threshold."
    )


class BiomarkerMeasurementPointResponse(BaseModel):
    """One verified historical laboratory measurement preserving original value and unit."""

    result_id: uuid.UUID
    report_id: uuid.UUID
    document_id: uuid.UUID | None = None
    organization_id: uuid.UUID | None = None
    laboratory_name: str
    report_code: str
    measurement_date: datetime
    measurement_date_source: Literal["collected_at", "reported_at", "approved_at", "created_at"]
    parameter_id: uuid.UUID | None = None
    canonical_code: str | None = None
    canonical_name: str | None = None
    category: str | None = None
    category_slug: str | None = None
    raw_parameter_name: str
    is_numeric: bool
    original_value_text: str
    original_numeric_value: Decimal | None = None
    original_unit: str
    comparable_numeric_value: Decimal | None = None
    comparable_unit: str | None = None
    unit_conversion_applied: bool = False
    conversion_provenance: dict[str, object] | None = None
    chart_compatible: bool = False
    unit_compatibility_note: str
    printed_flag: str | None = None
    reference_evaluation: ReferenceIntervalEvaluationResponse


class BiomarkerComparisonResponse(BaseModel):
    """Mathematical comparison between two verified measurements across dates."""

    parameter_id: uuid.UUID | None = None
    canonical_code: str | None = None
    canonical_name: str
    comparison_status: Literal[
        "compared",
        "insufficient_data",
        "incompatible_units",
        "qualitative_not_comparable",
    ]
    previous_measurement: BiomarkerMeasurementPointResponse | None = None
    latest_measurement: BiomarkerMeasurementPointResponse | None = None
    comparable_unit: str | None = None
    absolute_difference: Decimal | None = None
    percentage_change: Decimal | None = None
    percentage_change_note: str | None = None
    direction: Literal["increased", "decreased", "unchanged", "not_comparable"] = "not_comparable"
    reference_interval_context: ReferenceIntervalEvaluationResponse | None = None
    interpretation_disclaimer: str = (
        "Numerical change describes mathematical difference between verified measurements only "
        "and must not be interpreted autonomously as clinical improvement or deterioration."
    )


class AnalyticalPatternFlagResponse(BaseModel):
    """Explainable mathematical pattern flag requiring clinician/human interpretation."""

    flag_id: str
    parameter_id: uuid.UUID | None = None
    canonical_code: str | None = None
    canonical_name: str
    flag_type: Literal[
        "outside_reference_interval",
        "large_consecutive_change",
        "monotone_consecutive_trend",
        "sparse_or_missing_history",
    ]
    severity: Literal["info", "attention"]
    title: str
    explanation: str
    rule_basis: str
    measurement_date: datetime | None = None
    result_id: uuid.UUID | None = None
    non_diagnostic_notice: str = (
        "Mathematical screening observation only; never a diagnosis or treatment recommendation."
    )


class BiomarkerSeriesSummaryResponse(BaseModel):
    """Grouped longitudinal trajectory for one canonical biomarker (or unmapped series)."""

    group_key: str
    is_canonical: bool
    parameter_id: uuid.UUID | None = None
    canonical_code: str | None = None
    canonical_name: str
    category: str | None = None
    category_slug: str | None = None
    standard_unit: str | None = None
    display_unit: str | None = None
    unit_compatible: bool
    unit_incompatibility_reason: str | None = None
    measurement_count: int
    latest_measurement: BiomarkerMeasurementPointResponse | None = None
    previous_measurement: BiomarkerMeasurementPointResponse | None = None
    comparison: BiomarkerComparisonResponse | None = None
    active_reference_interval: ReferenceIntervalEvaluationResponse | None = None
    measurements: list[BiomarkerMeasurementPointResponse] = Field(default_factory=list)
    flags: list[AnalyticalPatternFlagResponse] = Field(default_factory=list)


class AnalyticsCategorySummaryResponse(BaseModel):
    """Supported biomarker categories observed or configured in the catalogue."""

    slug: str
    name: str
    biomarker_count: int
    measurement_count: int


class PatientAnalyticsOverviewResponse(BaseModel):
    """Longitudinal biomarker overview for an authorized patient within scope."""

    patient_id: uuid.UUID
    scope_organization_id: uuid.UUID | None = None
    scope_mode: Literal["patient_self_multi_lab", "organization_scoped"]
    start_date: date | None = None
    end_date: date | None = None
    total_verified_results: int
    canonical_biomarker_count: int
    unmapped_result_count: int
    categories: list[AnalyticsCategorySummaryResponse] = Field(default_factory=list)
    series: list[BiomarkerSeriesSummaryResponse] = Field(default_factory=list)
    unmapped_results: list[BiomarkerMeasurementPointResponse] = Field(default_factory=list)
    flags: list[AnalyticalPatternFlagResponse] = Field(default_factory=list)
    non_diagnostic_disclaimer: str = (
        "LabSense longitudinal analytics summarize verified historical records mathematically. "
        "Statistical or interval flags require clinical review and are never diagnoses."
    )


class HistoricalResultsPageResponse(BaseModel):
    """Paginated chronological list of verified measurements (canonical + unmapped)."""

    patient_id: uuid.UUID
    scope_organization_id: uuid.UUID | None = None
    total: int
    offset: int
    limit: int
    items: list[BiomarkerMeasurementPointResponse] = Field(default_factory=list)


class BiomarkerDetailResponse(BaseModel):
    """Single canonical biomarker longitudinal detail, intervals, comparison, and flags."""

    patient_id: uuid.UUID
    scope_organization_id: uuid.UUID | None = None
    series: BiomarkerSeriesSummaryResponse
    applicable_intervals: list[LabReferenceIntervalResponse] = Field(default_factory=list)
    non_diagnostic_disclaimer: str = (
        "Displays verified measurements and documented mathematical observations only; "
        "no diagnostic or treatment advice."
    )
