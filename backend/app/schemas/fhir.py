"""Pydantic API schemas for HL7 FHIR R4 interoperability capabilities, exports, and validation."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class FhirCapabilitiesResponse(BaseModel):
    """Supported HL7 FHIR R4 interoperability capabilities and honesty guarantees."""

    fhir_version: str
    fhir_mime_type: str
    supported_resource_types: list[str]
    supported_bundle_types: list[str]
    external_fhir_sync_live: bool = False
    inbound_fhir_writes_enabled: bool = False
    terminology_policy: str
    validation_scope: str
    disclaimer: str


class FhirValidationIssueResponse(BaseModel):
    """Single structural, reference, or terminology validation issue."""

    severity: Literal["error", "warning", "information"]
    code: str
    location: str
    details: str
    resource_type: str | None = None
    resource_id: str | None = None


class FhirValidationResponse(BaseModel):
    """Structured outcome of local HL7 FHIR R4 validation."""

    valid: bool
    structurally_valid: bool = True
    fhir_conformant: bool = True
    status: Literal["valid", "valid_with_warnings", "invalid"]
    fhir_version: str
    validation_scope: str = "local_r4_structural_and_schema"
    schema_validation_engine: str = (
        "fhir.resources.R4B (4.3.0) + LabSense R4 (4.0.1) invariants"
    )
    external_server_accepted: bool | None = None
    resource_type: str | None = None
    error_count: int
    warning_count: int
    terminology_mapped_count: int = 0
    unmapped_terminology_count: int
    issues: list[FhirValidationIssueResponse]


class FhirTerminologyIssueResponse(BaseModel):
    """Explicit unmapped-terminology finding without LOINC guesswork."""

    resource_type: str
    resource_id: str
    code: str
    raw_label: str
    parameter_code: str | None = None
    reason: str


class FhirExportRecordResponse(BaseModel):
    """Metadata-only FHIR export record (excludes raw PHI JSON payloads)."""

    id: uuid.UUID
    export_identifier: str
    patient_id: uuid.UUID
    organization_id: uuid.UUID | None = None
    requested_by_user_id: uuid.UUID | None = None
    requested_by_role: str
    scope_mode: str
    purpose: str
    fhir_version: str
    resource_type: str
    target_resource_id: str | None = None
    bundle_type: str | None = None
    resource_count: int
    observation_count: int
    unmapped_terminology_count: int
    validation_status: str
    validation_error_count: int
    validation_warning_count: int
    exported_at: datetime


class FhirExportHistoryResponse(BaseModel):
    """Paginated metadata-only FHIR export history."""

    items: list[FhirExportRecordResponse]
    total: int


class FhirExportEnvelopeResponse(BaseModel):
    """Authorized FHIR R4 resource or Bundle paired with validation and provenance."""

    export_record: FhirExportRecordResponse
    validation: FhirValidationResponse
    terminology_issues: list[FhirTerminologyIssueResponse]
    fhir_payload: dict[str, Any]


class FhirValidateRequest(BaseModel):
    """Validate an arbitrary FHIR R4 JSON resource or Bundle against structural R4 rules."""

    resource: dict[str, Any]
    patient_id: uuid.UUID | None = Field(
        default=None,
        description="Optional Patient UUID to verify zero cross-patient reference leakage.",
    )
    purpose: str = Field(default="clinical_review", max_length=64)
