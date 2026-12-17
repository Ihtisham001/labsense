"""Pydantic schemas for LabSense canonical test catalogue, units, aliases, and intervals."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class TestCategoryResponse(BaseModel):
    """Canonical diagnostic test category summary."""

    slug: str
    name: str
    test_count: int


class LabUnitResponse(BaseModel):
    """Supported laboratory measurement unit."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    display_name: str
    dimension: str
    is_active: bool


class TestParameterAliasResponse(BaseModel):
    """Alias mapping record linked to a canonical laboratory test."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID | None = None
    parameter_id: uuid.UUID
    canonical_test_name: str
    canonical_test_code: str
    alias_name: str
    normalized_alias: str
    is_ambiguous: bool
    match_priority: int
    notes: str | None = None


class UnitConversionRuleResponse(BaseModel):
    """Analyte-specific validated unit conversion rule."""

    id: uuid.UUID
    parameter_id: uuid.UUID
    parameter_code: str
    parameter_name: str
    from_unit: str
    to_unit: str
    multiplier: Decimal
    offset_value: Decimal
    formula_description: str
    scientific_basis: str
    is_active: bool


class LabReferenceIntervalResponse(BaseModel):
    """Laboratory- and tenant-specific reference interval (not a clinical diagnostic rule)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    parameter_id: uuid.UUID
    parameter_code: str
    parameter_name: str
    laboratory_name: str
    unit: str
    interval_type: str
    interval_disclaimer: str = (
        "Laboratory-provided reference interval for informational display only; "
        "not a clinical diagnostic or treatment threshold."
    )
    sex_applicability: str
    age_min_years: Decimal | None = None
    age_max_years: Decimal | None = None
    reference_low: Decimal | None = None
    reference_high: Decimal | None = None
    reference_text: str | None = None
    source_note: str | None = None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class TestParameterOrgOverrideResponse(BaseModel):
    """Organization-scoped display and preference override over a canonical analyte."""

    id: uuid.UUID
    organization_id: uuid.UUID
    parameter_id: uuid.UUID
    parameter_code: str
    parameter_name: str
    custom_display_name: str | None = None
    custom_category: str | None = None
    preferred_unit: str | None = None
    notes: str | None = None
    is_hidden: bool = False
    version: int
    updated_at: datetime


class CanonicalTestSummaryResponse(BaseModel):
    """Canonical laboratory test catalogue item."""

    id: uuid.UUID
    organization_id: uuid.UUID | None = None
    code: str
    name: str
    category: str
    category_slug: str | None = None
    loinc_code: str | None = None
    value_type: str
    standard_unit: str
    description: str | None = None
    is_active: bool
    version: int = 1
    aliases: list[str] = Field(default_factory=list)
    conversion_rule_count: int = 0
    org_override: TestParameterOrgOverrideResponse | None = None


class CanonicalTestDetailResponse(CanonicalTestSummaryResponse):
    """Full canonical test detail including aliases, conversions, and org intervals."""

    alias_records: list[TestParameterAliasResponse] = Field(default_factory=list)
    conversion_rules: list[UnitConversionRuleResponse] = Field(default_factory=list)
    reference_intervals: list[LabReferenceIntervalResponse] = Field(default_factory=list)
    clinical_threshold_disclaimer: str = (
        "Canonical test definitions do not invent authoritative normal ranges. "
        "Only laboratory-specific reference intervals or report-printed ranges apply."
    )


class CanonicalTestListResponse(BaseModel):
    """Paginated catalogue search result."""

    items: list[CanonicalTestSummaryResponse]
    total: int
    offset: int
    limit: int


class CanonicalTestCreateRequest(BaseModel):
    """Authorized request to add a canonical laboratory test without inventing ranges."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=160)
    category: str = Field(min_length=1, max_length=80)
    category_slug: str | None = Field(default=None, max_length=64)
    standard_unit: str = Field(min_length=1, max_length=32)
    value_type: Literal["numeric", "qualitative", "mixed"] = "numeric"
    loinc_code: str | None = Field(default=None, max_length=32)
    description: str | None = Field(default=None, max_length=1000)


class CanonicalTestUpdateRequest(BaseModel):
    """Authorized request to update a tenant-owned test or platform global test."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=160)
    category: str | None = Field(default=None, min_length=1, max_length=80)
    category_slug: str | None = Field(default=None, max_length=64)
    loinc_code: str | None = Field(default=None, max_length=32)
    description: str | None = Field(default=None, max_length=1000)
    is_active: bool | None = None
    expected_version: int | None = Field(default=None, ge=1)
    resolution_strategy: Literal["fail_on_conflict", "last_write_wins"] = "fail_on_conflict"


class TestParameterOrgOverrideUpsertRequest(BaseModel):
    """Tenant-scoped override settings on a canonical analyte without mutating global seed."""

    __test__ = False
    model_config = ConfigDict(extra="forbid")

    custom_display_name: str | None = Field(default=None, max_length=160)
    custom_category: str | None = Field(default=None, max_length=80)
    preferred_unit: str | None = Field(default=None, max_length=32)
    notes: str | None = Field(default=None, max_length=255)
    is_hidden: bool = False
    expected_version: int | None = Field(default=None, ge=1)
    resolution_strategy: Literal["fail_on_conflict", "last_write_wins"] = "fail_on_conflict"


class AliasCreateRequest(BaseModel):
    """Authorized request to register an alias for an existing canonical test."""

    model_config = ConfigDict(extra="forbid")

    alias_name: str = Field(min_length=1, max_length=160)
    is_ambiguous: bool = False
    match_priority: int = Field(default=100, ge=1, le=1000)
    notes: str | None = Field(default=None, max_length=255)


class UnitCompatibilityCheckResponse(BaseModel):
    """Compatibility & conversion availability assessment for a reported unit."""

    original_unit: str | None = None
    normalized_original_unit: str | None = None
    standard_unit: str
    is_compatible: bool
    conversion_available: bool
    rule_id: uuid.UUID | None = None
    formula_description: str | None = None
    note: str


class SuggestMatchRequest(BaseModel):
    """Input for canonical test matching suggestion."""

    model_config = ConfigDict(extra="forbid")

    raw_test_name: str = Field(min_length=1, max_length=200)
    unit: str | None = Field(default=None, max_length=64)
    is_numeric: bool = True


class SuggestMatchCandidateOption(BaseModel):
    """Candidate parameter option surfaced when evaluating exact or ambiguous matches."""

    parameter_id: uuid.UUID
    code: str
    name: str
    category: str
    standard_unit: str
    match_source: str
    matched_text: str
    is_ambiguous: bool


class SuggestMatchResponse(BaseModel):
    """Conservative canonical test matching suggestion requiring human confirmation."""

    raw_test_name: str
    normalized_query: str
    mapping_status: Literal["suggested", "needs_manual_review", "unmapped"]
    suggested_parameter_id: uuid.UUID | None = None
    suggested_code: str | None = None
    suggested_name: str | None = None
    suggested_standard_unit: str | None = None
    mapping_confidence: Decimal | None = None
    mapping_rationale: str
    candidate_options: list[SuggestMatchCandidateOption] = Field(default_factory=list)
    unit_compatibility: UnitCompatibilityCheckResponse | None = None


class UnitConversionPreviewRequest(BaseModel):
    """Preview an explicit analyte-specific unit conversion."""

    model_config = ConfigDict(extra="forbid")

    parameter_id: uuid.UUID
    numeric_value: Decimal | None = None
    is_numeric: bool = True
    from_unit: str = Field(min_length=1, max_length=64)
    to_unit: str | None = Field(default=None, max_length=64)


class UnitConversionPreviewResponse(BaseModel):
    """Validated analyte-specific conversion output with provenance."""

    parameter_id: uuid.UUID
    parameter_code: str
    parameter_name: str
    original_numeric_value: Decimal
    original_unit: str
    converted_numeric_value: Decimal
    converted_unit: str
    rule_id: uuid.UUID | None = None
    formula_description: str
    scientific_basis: str


class LabReferenceIntervalCreateRequest(BaseModel):
    """Create a laboratory-specific, tenant-scoped reference interval."""

    model_config = ConfigDict(extra="forbid")

    parameter_id: uuid.UUID
    laboratory_name: str = Field(min_length=1, max_length=180)
    unit: str = Field(min_length=1, max_length=64)
    sex_applicability: Literal["all", "female", "male", "other"] = "all"
    age_min_years: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("130"))
    age_max_years: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("130"))
    reference_low: Decimal | None = None
    reference_high: Decimal | None = None
    reference_text: str | None = Field(default=None, max_length=200)
    source_note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_bounds(self) -> "LabReferenceIntervalCreateRequest":
        if (
            self.age_min_years is not None
            and self.age_max_years is not None
            and self.age_min_years > self.age_max_years
        ):
            raise ValueError("age_min_years cannot exceed age_max_years.")
        if (
            self.reference_low is not None
            and self.reference_high is not None
            and self.reference_low > self.reference_high
        ):
            raise ValueError("reference_low cannot exceed reference_high.")
        if (
            self.reference_low is None
            and self.reference_high is None
            and not (self.reference_text and self.reference_text.strip())
        ):
            raise ValueError(
                "Provide reference_low, reference_high, or reference_text for the interval."
            )
        return self


class LabReferenceIntervalUpdateRequest(BaseModel):
    """Update a tenant-scoped laboratory reference interval."""

    model_config = ConfigDict(extra="forbid")

    laboratory_name: str | None = Field(default=None, min_length=1, max_length=180)
    unit: str | None = Field(default=None, min_length=1, max_length=64)
    sex_applicability: Literal["all", "female", "male", "other"] | None = None
    age_min_years: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("130"))
    age_max_years: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("130"))
    reference_low: Decimal | None = None
    reference_high: Decimal | None = None
    reference_text: str | None = Field(default=None, max_length=200)
    source_note: str | None = Field(default=None, max_length=500)
    is_active: bool | None = None
