"""HL7 FHIR R4 (4.0.1) constants, standard URIs, and deterministic UCUM mappings.

LabSense implements HL7 FHIR R4 (4.0.1) export-oriented representations decoupled from
internal ORM schemas. Standard terminology URIs (LOINC, UCUM, HL7 v2/v3 code systems)
are emitted ONLY when verified database or allowlisted mappings exist.
"""

from __future__ import annotations

import re

FHIR_VERSION = "4.0.1"
FHIR_MIME_TYPE = "application/fhir+json"

LABSENSE_SYSTEM_PREFIX = "https://labsense.local/fhir"
LABSENSE_MRN_SYSTEM = f"{LABSENSE_SYSTEM_PREFIX}/sid/patient-mrn"
LABSENSE_ORG_REG_SYSTEM = f"{LABSENSE_SYSTEM_PREFIX}/sid/organization-registration"
LABSENSE_EXTERNAL_PATIENT_REF_SYSTEM = f"{LABSENSE_SYSTEM_PREFIX}/sid/org-external-patient-ref"
LABSENSE_REPORT_CODE_SYSTEM = f"{LABSENSE_SYSTEM_PREFIX}/sid/laboratory-report-code"
LABSENSE_TEST_PARAMETER_SYSTEM = f"{LABSENSE_SYSTEM_PREFIX}/CodeSystem/test-parameter"
LABSENSE_REPORT_TYPE_SYSTEM = f"{LABSENSE_SYSTEM_PREFIX}/CodeSystem/diagnostic-report-type"
LABSENSE_DOCUMENT_CATEGORY_SYSTEM = f"{LABSENSE_SYSTEM_PREFIX}/CodeSystem/document-category"
LABSENSE_CONSENT_PURPOSE_SYSTEM = f"{LABSENSE_SYSTEM_PREFIX}/CodeSystem/consent-purpose"
LABSENSE_GOVERNANCE_LABEL_SYSTEM = f"{LABSENSE_SYSTEM_PREFIX}/CodeSystem/governance-label"
LABSENSE_PROVENANCE_EXT_URL = f"{LABSENSE_SYSTEM_PREFIX}/StructureDefinition/source-provenance"
LABSENSE_LEGAL_HOLD_EXT_URL = f"{LABSENSE_SYSTEM_PREFIX}/StructureDefinition/document-legal-hold"
LABSENSE_CONVERSION_EXT_URL = f"{LABSENSE_SYSTEM_PREFIX}/StructureDefinition/unit-conversion"
LABSENSE_TERMINOLOGY_PROVENANCE_EXT_URL = (
    f"{LABSENSE_SYSTEM_PREFIX}/StructureDefinition/terminology-provenance"
)
LABSENSE_SYNTHETIC_TAG_SYSTEM = f"{LABSENSE_SYSTEM_PREFIX}/CodeSystem/data-classification"

LOINC_SYSTEM = "http://loinc.org"
UCUM_SYSTEM = "http://unitsofmeasure.org"

OBSERVATION_CATEGORY_SYSTEM = "http://terminology.hl7.org/CodeSystem/observation-category"
DIAGNOSTIC_SERVICE_SECTION_SYSTEM = "http://terminology.hl7.org/CodeSystem/v2-0074"
OBSERVATION_INTERPRETATION_SYSTEM = (
    "http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation"
)
CONSENT_SCOPE_SYSTEM = "http://terminology.hl7.org/CodeSystem/consentscope"
CONSENT_CATEGORY_SYSTEM = "http://terminology.hl7.org/CodeSystem/consentcategorycodes"
ORGANIZATION_TYPE_SYSTEM = "http://terminology.hl7.org/CodeSystem/organization-type"
CONFIDENTIALITY_SYSTEM = "http://terminology.hl7.org/CodeSystem/v3-Confidentiality"

FHIR_ID_PATTERN = re.compile(r"^[A-Za-z0-9\-\.]{1,64}$")
LOINC_CODE_PATTERN = re.compile(r"^[0-9]{1,6}-[0-9]$")

SUPPORTED_FHIR_RESOURCE_TYPES: tuple[str, ...] = (
    "Patient",
    "Organization",
    "Practitioner",
    "DiagnosticReport",
    "Observation",
    "DocumentReference",
    "Consent",
    "Composition",
    "Bundle",
)

SUPPORTED_BUNDLE_TYPES: tuple[str, ...] = ("collection", "document", "transaction")

# Validated UCUM code mappings keyed by LabSense normalized unit symbol (case-insensitive).
# Unlisted or qualitative units intentionally omit UCUM coding and preserve verbatim unit text.
VALIDATED_UCUM_UNIT_MAP: dict[str, str] = {
    "mg/dl": "mg/dL",
    "mmol/l": "mmol/L",
    "µmol/l": "umol/L",
    "umol/l": "umol/L",
    "g/dl": "g/dL",
    "g/l": "g/L",
    "u/l": "U/L",
    "iu/l": "[IU]/L",
    "cells/µl": "/uL",
    "cells/ul": "/uL",
    "10^3/µl": "10*3/uL",
    "10^3/ul": "10*3/uL",
    "10^6/µl": "10*6/uL",
    "10^6/ul": "10*6/uL",
    "ml/min/1.73m²": "mL/min/{1.73_m2}",
    "ml/min/1.73m2": "mL/min/{1.73_m2}",
    "%": "%",
    "meq/l": "meq/L",
    "mg/l": "mg/L",
    "miu/l": "m[IU]/L",
    "uiu/ml": "u[IU]/mL",
    "µiu/ml": "u[IU]/mL",
    "ng/dl": "ng/dL",
    "pg/ml": "pg/mL",
    "ng/ml": "ng/mL",
    "pmol/l": "pmol/L",
    "fl": "fL",
    "pg": "pg",
    "mm/hr": "mm/h",
    "ph": "[pH]",
    "ratio": "{ratio}",
}
