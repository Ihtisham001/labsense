"""HL7 FHIR R4 (4.0.1) interoperability subpackage."""

from app.fhir.constants import (
    FHIR_MIME_TYPE,
    FHIR_VERSION,
    SUPPORTED_BUNDLE_TYPES,
    SUPPORTED_FHIR_RESOURCE_TYPES,
)
from app.fhir.mappers import (
    BundleAssemblyResult,
    TerminologyMappingIssue,
    build_fhir_bundle,
    is_valid_loinc_code,
    map_consent_to_fhir,
    map_document_to_document_reference,
    map_organization_to_fhir,
    map_patient_to_fhir,
    map_practitioner_to_fhir,
    map_report_to_diagnostic_report,
    map_result_to_fhir_observation,
)
from app.fhir.validator import (
    FhirValidationIssue,
    FhirValidationReport,
    validate_fhir_payload,
)

__all__ = [
    "BundleAssemblyResult",
    "FHIR_MIME_TYPE",
    "FHIR_VERSION",
    "FhirValidationIssue",
    "FhirValidationReport",
    "SUPPORTED_BUNDLE_TYPES",
    "SUPPORTED_FHIR_RESOURCE_TYPES",
    "TerminologyMappingIssue",
    "build_fhir_bundle",
    "is_valid_loinc_code",
    "map_consent_to_fhir",
    "map_document_to_document_reference",
    "map_organization_to_fhir",
    "map_patient_to_fhir",
    "map_practitioner_to_fhir",
    "map_report_to_diagnostic_report",
    "map_result_to_fhir_observation",
    "validate_fhir_payload",
]
