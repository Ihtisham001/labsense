"""Pure deterministic HL7 FHIR R4 (4.0.1) resource mappers and Bundle builder.

Safety guarantees:
- Decoupled from persistence/HTTP layers (zero DB queries or network calls here).
- Never guesses LOINC codes, clinical diagnoses, or unprinted reference ranges.
- Strictly rejects unverified TestResult observations or soft-deleted records.
- Preserves original reported measurements alongside unit-conversion provenance.
"""

from __future__ import annotations

import base64
import html
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.core.test_catalogue_seed import normalize_unit_symbol
from app.fhir.constants import (
    CONFIDENTIALITY_SYSTEM,
    CONSENT_SCOPE_SYSTEM,
    DIAGNOSTIC_SERVICE_SECTION_SYSTEM,
    FHIR_VERSION,
    LABSENSE_CONSENT_PURPOSE_SYSTEM,
    LABSENSE_CONVERSION_EXT_URL,
    LABSENSE_DOCUMENT_CATEGORY_SYSTEM,
    LABSENSE_EXTERNAL_PATIENT_REF_SYSTEM,
    LABSENSE_GOVERNANCE_LABEL_SYSTEM,
    LABSENSE_LEGAL_HOLD_EXT_URL,
    LABSENSE_MRN_SYSTEM,
    LABSENSE_ORG_REG_SYSTEM,
    LABSENSE_PROVENANCE_EXT_URL,
    LABSENSE_REPORT_CODE_SYSTEM,
    LABSENSE_REPORT_TYPE_SYSTEM,
    LABSENSE_SYNTHETIC_TAG_SYSTEM,
    LABSENSE_SYSTEM_PREFIX,
    LABSENSE_TERMINOLOGY_PROVENANCE_EXT_URL,
    LABSENSE_TEST_PARAMETER_SYSTEM,
    LOINC_CODE_PATTERN,
    LOINC_SYSTEM,
    OBSERVATION_CATEGORY_SYSTEM,
    OBSERVATION_INTERPRETATION_SYSTEM,
    ORGANIZATION_TYPE_SYSTEM,
    UCUM_SYSTEM,
    VALIDATED_UCUM_UNIT_MAP,
)
from app.models.consent import ConsentStatus, PatientConsent
from app.models.document import DocumentStatus, MedicalDocument
from app.models.lab_report import (
    LaboratoryReport,
    ReportValidationStatus,
    ResultFlag,
    TestParameter,
    TestResult,
)
from app.models.organization import (
    Organization,
    OrganizationStatus,
    OrganizationType,
    PatientOrganization,
)
from app.models.patient import Patient
from app.models.test_catalogue import LabReferenceInterval
from app.models.user import User

_DISCLAIMER_NOTE = (
    "LabSense interoperability export contains verified stored laboratory facts and "
    "provenance metadata. Reference comparisons and trend annotations are informational "
    "only and do not constitute clinical diagnosis or medical advice."
)

_RESULT_FLAG_INTERPRETATION: dict[ResultFlag, tuple[str, str]] = {
    ResultFlag.NORMAL: ("N", "Normal"),
    ResultFlag.LOW: ("L", "Low"),
    ResultFlag.HIGH: ("H", "High"),
    ResultFlag.CRITICAL_LOW: ("LL", "Critical low"),
    ResultFlag.CRITICAL_HIGH: ("HH", "Critical high"),
    ResultFlag.QUALITY_ALERT: ("IND", "Indeterminate (quality alert)"),
}

_ORG_TYPE_CODING: dict[OrganizationType, tuple[str, str]] = {
    OrganizationType.CLINIC: ("prov", "Healthcare Provider"),
    OrganizationType.HOSPITAL: ("prov", "Healthcare Provider"),
    OrganizationType.DIAGNOSTIC_LAB: ("prov", "Healthcare Provider"),
}


@dataclass(frozen=True)
class TerminologyMappingIssue:
    """Tracks unmapped or incomplete standard terminology without inventing codes."""

    resource_type: str
    resource_id: str
    code: str
    raw_label: str
    parameter_code: str | None
    reason: str


@dataclass
class BundleAssemblyResult:
    """Constructed FHIR R4 Bundle paired with terminology provenance counts."""

    bundle: dict[str, Any]
    resource_count: int
    observation_count: int
    unmapped_terminology_items: list[TerminologyMappingIssue] = field(default_factory=list)


def _ensure_utc_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    normalized = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return normalized.isoformat()


def _resolve_effective_datetime(result: TestResult, report: LaboratoryReport) -> datetime:
    return (
        report.collected_at
        or report.reported_at
        or result.approved_at
        or result.created_at
    )


def _format_decimal_number(value: Decimal | None) -> float | int | None:
    if value is None or not value.is_finite():
        return None
    normalized = value.normalize()
    if normalized == normalized.to_integral_value():
        return int(normalized)
    return float(normalized)


def _resolve_ucum_quantity(value: Decimal, unit_text: str | None) -> dict[str, Any]:
    clean_unit = unit_text.strip() if unit_text and unit_text.strip() else ""
    qty: dict[str, Any] = {"value": _format_decimal_number(value)}
    if clean_unit:
        qty["unit"] = clean_unit
        norm_unit = normalize_unit_symbol(clean_unit)
        ucum_code = (
            VALIDATED_UCUM_UNIT_MAP.get(norm_unit.lower())
            if norm_unit is not None
            else None
        )
        if ucum_code:
            qty["system"] = UCUM_SYSTEM
            qty["code"] = ucum_code
    return qty


def _build_narrative(summary_text: str) -> dict[str, str]:
    escaped = html.escape(summary_text, quote=True)
    return {
        "status": "generated",
        "div": f'<div xmlns="http://www.w3.org/1999/xhtml"><p>{escaped}</p></div>',
    }


def _build_meta(
    *, is_synthetic: bool = False, extra_tags: Sequence[dict[str, str]] = ()
) -> dict[str, Any]:
    tags: list[dict[str, str]] = []
    if is_synthetic:
        tags.append(
            {
                "system": LABSENSE_SYNTHETIC_TAG_SYSTEM,
                "code": "synthetic-record",
                "display": "Synthetic Evaluation Record",
            }
        )
    tags.extend(extra_tags)
    meta: dict[str, Any] = {"lastUpdated": _ensure_utc_iso(datetime.now(UTC))}
    if tags:
        meta["tag"] = tags
    return meta


def _split_human_name(full_name: str) -> dict[str, Any]:
    cleaned = " ".join(full_name.strip().split())
    if not cleaned:
        return {"text": "Unknown"}
    parts = cleaned.split(" ")
    if len(parts) == 1:
        return {"text": cleaned, "family": parts[0]}
    return {"text": cleaned, "family": parts[-1], "given": parts[:-1]}


def _map_fhir_administrative_gender(raw_sex: str | None, raw_gender: str | None) -> str:
    candidate = (raw_gender or raw_sex or "").strip().lower()
    if candidate in {"male", "m", "man"}:
        return "male"
    if candidate in {"female", "f", "woman"}:
        return "female"
    if candidate in {"other", "non-binary", "nonbinary", "x"}:
        return "other"
    return "unknown"


def is_valid_loinc_code(code: str | None) -> bool:
    """Return True only for syntactically valid LOINC identifiers stored in TestParameter."""
    if not code:
        return False
    return bool(LOINC_CODE_PATTERN.match(code.strip()))


def map_patient_to_fhir(
    patient: Patient,
    *,
    authorized_org_links: Sequence[PatientOrganization] = (),
) -> dict[str, Any]:
    """Map a LabSense Patient into an HL7 FHIR R4 Patient resource."""
    if patient.deleted_at is not None:
        raise ValueError(
            "Soft-deleted patients cannot be exported as active FHIR Patient resources."
        )

    identifiers: list[dict[str, Any]] = [
        {
            "use": "official",
            "system": LABSENSE_MRN_SYSTEM,
            "value": patient.mrn,
        }
    ]
    for link in authorized_org_links:
        if link.external_patient_reference:
            identifiers.append(
                {
                    "use": "secondary",
                    "system": LABSENSE_EXTERNAL_PATIENT_REF_SYSTEM,
                    "value": link.external_patient_reference,
                    "assigner": {"reference": f"Organization/{link.organization_id}"},
                }
            )

    telecom: list[dict[str, Any]] = []
    if patient.phone_number:
        telecom.append({"system": "phone", "value": patient.phone_number, "use": "home"})
    if patient.email:
        telecom.append({"system": "email", "value": patient.email})

    address_entry: dict[str, Any] = {}
    if patient.address:
        address_entry["line"] = [patient.address]
    if patient.city:
        address_entry["city"] = patient.city
    if patient.state:
        address_entry["state"] = patient.state
    if patient.postal_code:
        address_entry["postalCode"] = patient.postal_code
    if patient.country:
        address_entry["country"] = patient.country

    resource: dict[str, Any] = {
        "resourceType": "Patient",
        "id": str(patient.id),
        "meta": _build_meta(is_synthetic=bool(patient.is_synthetic)),
        "text": _build_narrative(f"Patient record {patient.mrn}"),
        "identifier": identifiers,
        "active": patient.deleted_at is None,
        "name": [_split_human_name(patient.full_name)],
        "gender": _map_fhir_administrative_gender(patient.sex, patient.gender),
    }
    if telecom:
        resource["telecom"] = telecom
    if patient.date_of_birth is not None:
        resource["birthDate"] = patient.date_of_birth.isoformat()
    if address_entry:
        resource["address"] = [address_entry]
    return resource


def map_organization_to_fhir(organization: Organization) -> dict[str, Any]:
    """Map a LabSense Organization into an HL7 FHIR R4 Organization resource."""
    type_code, type_display = _ORG_TYPE_CODING.get(
        organization.organization_type, ("other", "Other")
    )
    resource: dict[str, Any] = {
        "resourceType": "Organization",
        "id": str(organization.id),
        "meta": _build_meta(),
        "text": _build_narrative(f"Organization {organization.name}"),
        "active": organization.status == OrganizationStatus.ACTIVE,
        "name": organization.name,
        "type": [
            {
                "coding": [
                    {
                        "system": ORGANIZATION_TYPE_SYSTEM,
                        "code": type_code,
                        "display": type_display,
                    }
                ],
                "text": organization.organization_type.value,
            }
        ],
    }
    if organization.registration_identifier:
        resource["identifier"] = [
            {
                "use": "official",
                "system": LABSENSE_ORG_REG_SYSTEM,
                "value": organization.registration_identifier,
            }
        ]
    return resource


def map_practitioner_to_fhir(
    user: User,
    *,
    organization_role: str | None = None,
) -> dict[str, Any]:
    """Map a clinician/staff User into an HL7 FHIR R4 Practitioner resource (no PII secrets)."""
    role_text = organization_role or user.role.value
    return {
        "resourceType": "Practitioner",
        "id": str(user.id),
        "meta": _build_meta(),
        "text": _build_narrative(f"Practitioner {user.full_name} ({role_text})"),
        "active": bool(user.is_active),
        "name": [_split_human_name(user.full_name)],
        "qualification": [
            {
                "code": {
                    "coding": [
                        {
                            "system": f"{LABSENSE_SYSTEM_PREFIX}/CodeSystem/user-role",
                            "code": role_text,
                            "display": role_text.replace("_", " ").title(),
                        }
                    ],
                    "text": role_text,
                }
            }
        ],
    }


def map_result_to_fhir_observation(
    result: TestResult,
    *,
    report: LaboratoryReport,
    parameter: TestParameter | None = None,
    reference_interval: LabReferenceInterval | None = None,
) -> tuple[dict[str, Any], TerminologyMappingIssue | None]:
    """Map a strictly verified TestResult into a FHIR R4 Observation + terminology status."""
    if not result.is_verified:
        raise ValueError(
            "Unverified TestResult measurements cannot be exported as FHIR Observations."
        )
    if report.validation_status == ReportValidationStatus.REJECTED:
        raise ValueError("Rejected LaboratoryReports cannot be exported as FHIR Observations.")

    codings: list[dict[str, Any]] = []
    terminology_issue: TerminologyMappingIssue | None = None
    terminology_source = "unmapped_raw_label"

    if parameter is not None and is_valid_loinc_code(parameter.loinc_code):
        codings.append(
            {
                "system": LOINC_SYSTEM,
                "code": parameter.loinc_code.strip(),  # type: ignore[union-attr]
                "display": parameter.name,
            }
        )
        codings.append(
            {
                "system": LABSENSE_TEST_PARAMETER_SYSTEM,
                "code": parameter.code,
                "display": parameter.name,
            }
        )
        terminology_source = "catalogue_loinc_mapped_unverified_external"
    elif parameter is not None:
        codings.append(
            {
                "system": LABSENSE_TEST_PARAMETER_SYSTEM,
                "code": parameter.code,
                "display": parameter.name,
            }
        )
        raw_loinc = parameter.loinc_code.strip() if parameter.loinc_code else ""
        has_invalid_loinc = bool(raw_loinc)
        terminology_source = (
            "catalogue_local_only_invalid_loinc"
            if has_invalid_loinc
            else "catalogue_local_only_no_loinc"
        )
        terminology_issue = TerminologyMappingIssue(
            resource_type="Observation",
            resource_id=str(result.id),
            code="invalid_loinc_code" if has_invalid_loinc else "missing_loinc_code",
            raw_label=result.raw_parameter_name,
            parameter_code=parameter.code,
            reason=(
                f"TestParameter '{parameter.code}' stores invalid LOINC syntax "
                f"'{raw_loinc}'; excluded from http://loinc.org and kept local."
                if has_invalid_loinc
                else f"TestParameter '{parameter.code}' does not carry a validated LOINC code; "
                "LabSense preserved the local catalogue code without guessing LOINC."
            ),
        )
    else:
        terminology_issue = TerminologyMappingIssue(
            resource_type="Observation",
            resource_id=str(result.id),
            code="unmapped_parameter",
            raw_label=result.raw_parameter_name,
            parameter_code=None,
            reason=(
                f"Analyte '{result.raw_parameter_name}' is unmapped in the canonical catalogue; "
                "original verbatim label preserved without LOINC coding."
            ),
        )

    code_concept: dict[str, Any] = {"text": result.raw_parameter_name}
    if codings:
        code_concept["coding"] = codings

    effective_dt = _resolve_effective_datetime(result, report)
    issued_dt = result.approved_at or report.reported_at or result.created_at

    performers: list[dict[str, Any]] = []
    if report.organization_id is not None:
        performers.append(
            {
                "reference": f"Organization/{report.organization_id}",
                "display": report.lab_name,
            }
        )
    if result.approved_by_user_id is not None:
        performers.append({"reference": f"Practitioner/{result.approved_by_user_id}"})

    obs: dict[str, Any] = {
        "resourceType": "Observation",
        "id": str(result.id),
        "meta": _build_meta(),
        "text": _build_narrative(
            f"Verified laboratory observation: {result.raw_parameter_name} "
            f"(Report {report.report_code})"
        ),
        "status": "final",
        "category": [
            {
                "coding": [
                    {
                        "system": OBSERVATION_CATEGORY_SYSTEM,
                        "code": "laboratory",
                        "display": "Laboratory",
                    }
                ],
                "text": parameter.category if parameter is not None else "Laboratory",
            }
        ],
        "code": code_concept,
        "subject": {"reference": f"Patient/{report.patient_id}"},
        "effectiveDateTime": _ensure_utc_iso(effective_dt),
        "issued": _ensure_utc_iso(issued_dt),
        "extension": [
            {
                "url": LABSENSE_PROVENANCE_EXT_URL,
                "valueString": (
                    f"Verified TestResult {result.id} from LaboratoryReport "
                    f"{report.report_code} ({report.lab_name})"
                ),
            },
            {
                "url": LABSENSE_TERMINOLOGY_PROVENANCE_EXT_URL,
                "valueCode": terminology_source,
            },
        ],
    }
    if performers:
        obs["performer"] = performers

    # Preserve original reported measurement without silently altering units.
    raw_numeric = (
        result.original_numeric_value
        if result.original_numeric_value is not None
        else result.numeric_value
    )
    raw_unit = (
        result.original_unit
        if result.original_unit is not None and result.original_unit.strip()
        else result.unit
    )
    notes: list[dict[str, str]] = []

    if raw_numeric is not None and raw_numeric.is_finite():
        obs["valueQuantity"] = _resolve_ucum_quantity(raw_numeric, raw_unit)
        if result.unit_conversion_applied and result.standardized_numeric_value is not None:
            conv_unit = result.standardized_unit or ""
            notes.append(
                {
                    "text": (
                        f"Unit normalization available: {raw_numeric} {raw_unit} -> "
                        f"{result.standardized_numeric_value} {conv_unit} "
                        "(original measurement preserved in valueQuantity)."
                    )
                }
            )
            obs["extension"].append(
                {
                    "url": LABSENSE_CONVERSION_EXT_URL,
                    "valueQuantity": _resolve_ucum_quantity(
                        result.standardized_numeric_value, conv_unit
                    ),
                }
            )
    elif result.text_value or result.original_value_text:
        obs["valueString"] = (result.original_value_text or result.text_value or "").strip()
    else:
        obs["dataAbsentReason"] = {
            "coding": [
                {
                    "system": "http://terminology.hl7.org/CodeSystem/data-absent-reason",
                    "code": "unknown",
                    "display": "Unknown",
                }
            ]
        }

    interp_code, interp_display = _RESULT_FLAG_INTERPRETATION.get(
        result.flag, ("N", "Normal")
    )
    obs["interpretation"] = [
        {
            "coding": [
                {
                    "system": OBSERVATION_INTERPRETATION_SYSTEM,
                    "code": interp_code,
                    "display": interp_display,
                }
            ],
            "text": result.printed_flag or result.flag.value,
        }
    ]

    ref_range = _build_observation_reference_range(
        result=result,
        reference_interval=reference_interval,
    )
    if ref_range is not None:
        obs["referenceRange"] = [ref_range]

    if terminology_issue is not None:
        notes.append({"text": terminology_issue.reason})
    notes.append({"text": _DISCLAIMER_NOTE})
    obs["note"] = notes

    return obs, terminology_issue


def _build_observation_reference_range(
    *,
    result: TestResult,
    reference_interval: LabReferenceInterval | None,
) -> dict[str, Any] | None:
    """Use linked lab reference interval or printed result range; never guess defaults."""
    if reference_interval is not None and reference_interval.is_active:
        range_obj: dict[str, Any] = {}
        if reference_interval.reference_low is not None:
            range_obj["low"] = _resolve_ucum_quantity(
                reference_interval.reference_low, reference_interval.unit
            )
        if reference_interval.reference_high is not None:
            range_obj["high"] = _resolve_ucum_quantity(
                reference_interval.reference_high, reference_interval.unit
            )
        if reference_interval.reference_text:
            range_obj["text"] = reference_interval.reference_text
        if range_obj:
            return range_obj

    result_unit = (
        result.original_unit
        if result.original_unit is not None and result.original_unit.strip()
        else result.unit
    )
    printed_range: dict[str, Any] = {}
    if result.reference_low is not None:
        printed_range["low"] = _resolve_ucum_quantity(result.reference_low, result_unit)
    if result.reference_high is not None:
        printed_range["high"] = _resolve_ucum_quantity(result.reference_high, result_unit)
    if result.reference_range_text:
        printed_range["text"] = result.reference_range_text
    return printed_range or None


def _build_document_attachment(document: MedicalDocument) -> dict[str, Any]:
    sha_bytes_b64: str | None = None
    try:
        sha_bytes_b64 = base64.b64encode(bytes.fromhex(document.sha256_checksum)).decode("ascii")
    except ValueError:
        sha_bytes_b64 = None

    attachment: dict[str, Any] = {
        "contentType": document.mime_type,
        "title": document.original_filename,
        "size": int(document.file_size_bytes),
        "creation": _ensure_utc_iso(document.created_at),
        "url": f"{LABSENSE_SYSTEM_PREFIX}/documents/{document.id}/download",
    }
    if sha_bytes_b64:
        attachment["hash"] = sha_bytes_b64
    return attachment


def map_report_to_diagnostic_report(
    report: LaboratoryReport,
    *,
    verified_results: Sequence[TestResult],
    presented_document: MedicalDocument | None = None,
) -> dict[str, Any]:
    """Map a LaboratoryReport and its verified results to a FHIR R4 DiagnosticReport."""
    if report.validation_status == ReportValidationStatus.REJECTED:
        raise ValueError(
            "Rejected LaboratoryReports cannot be exported as active DiagnosticReports."
        )

    if report.validation_status == ReportValidationStatus.FLAGGED_QUALITY_ALERT:
        dr_status = "partial"
    elif report.validation_status == ReportValidationStatus.VALIDATED:
        dr_status = "final"
    else:
        dr_status = "preliminary"

    effective_dt = report.collected_at or report.reported_at or report.created_at
    issued_dt = report.reported_at or report.updated_at or report.created_at

    resource: dict[str, Any] = {
        "resourceType": "DiagnosticReport",
        "id": str(report.id),
        "meta": _build_meta(),
        "text": _build_narrative(
            f"Laboratory Diagnostic Report {report.report_code} ({report.lab_name})"
        ),
        "identifier": [
            {
                "use": "official",
                "system": LABSENSE_REPORT_CODE_SYSTEM,
                "value": report.report_code,
            }
        ],
        "status": dr_status,
        "category": [
            {
                "coding": [
                    {
                        "system": DIAGNOSTIC_SERVICE_SECTION_SYSTEM,
                        "code": "LAB",
                        "display": "Laboratory",
                    }
                ]
            }
        ],
        "code": {
            "coding": [
                {
                    "system": LABSENSE_REPORT_TYPE_SYSTEM,
                    "code": "laboratory-diagnostic-report",
                    "display": "Laboratory Diagnostic Report",
                }
            ],
            "text": f"Laboratory Diagnostic Report ({report.lab_name} - {report.report_code})",
        },
        "subject": {"reference": f"Patient/{report.patient_id}"},
        "effectiveDateTime": _ensure_utc_iso(effective_dt),
        "issued": _ensure_utc_iso(issued_dt),
        "result": [
            {"reference": f"Observation/{item.id}", "display": item.raw_parameter_name}
            for item in verified_results
            if item.is_verified
        ],
        "conclusion": (
            f"Verified laboratory measurements exported from {report.lab_name} report "
            f"{report.report_code}. {_DISCLAIMER_NOTE}"
        ),
    }

    if report.organization_id is not None:
        resource["performer"] = [
            {
                "reference": f"Organization/{report.organization_id}",
                "display": report.lab_name,
            }
        ]
    if report.reviewed_by_user_id is not None:
        resource["resultsInterpreter"] = [
            {"reference": f"Practitioner/{report.reviewed_by_user_id}"}
        ]
    if presented_document is not None and presented_document.deleted_at is None:
        resource["presentedForm"] = [_build_document_attachment(presented_document)]
    return resource


def map_document_to_document_reference(document: MedicalDocument) -> dict[str, Any]:
    """Map an active/archived (non-deleted) MedicalDocument to a FHIR R4 DocumentReference."""
    if document.deleted_at is not None:
        raise ValueError("Deleted/purged MedicalDocuments cannot be exported in FHIR responses.")

    doc_ref_status = (
        "superseded" if document.document_status == DocumentStatus.ARCHIVED else "current"
    )
    attachment = _build_document_attachment(document)

    resource: dict[str, Any] = {
        "resourceType": "DocumentReference",
        "id": str(document.id),
        "meta": _build_meta(),
        "text": _build_narrative(
            f"Medical document metadata: {document.original_filename}"
        ),
        "status": doc_ref_status,
        "type": {
            "coding": [
                {
                    "system": LABSENSE_DOCUMENT_CATEGORY_SYSTEM,
                    "code": document.document_category.value,
                    "display": document.document_category.value.replace("_", " ").title(),
                }
            ],
            "text": document.description or document.original_filename,
        },
        "category": [
            {
                "coding": [
                    {
                        "system": LABSENSE_DOCUMENT_CATEGORY_SYSTEM,
                        "code": document.document_type.value,
                        "display": document.document_type.value.replace("_", " ").title(),
                    }
                ]
            }
        ],
        "subject": {"reference": f"Patient/{document.patient_id}"},
        "date": _ensure_utc_iso(document.created_at),
        "content": [{"attachment": attachment}],
    }
    if document.uploaded_by_user_id is not None:
        resource["author"] = [{"reference": f"Practitioner/{document.uploaded_by_user_id}"}]
    if document.organization_id is not None:
        resource["custodian"] = {"reference": f"Organization/{document.organization_id}"}
    if document.description:
        resource["description"] = document.description
    if document.legal_hold:
        resource["securityLabel"] = [
            {
                "coding": [
                    {
                        "system": CONFIDENTIALITY_SYSTEM,
                        "code": "R",
                        "display": "restricted",
                    },
                    {
                        "system": LABSENSE_GOVERNANCE_LABEL_SYSTEM,
                        "code": "legal-hold",
                        "display": "Legal Hold Active",
                    },
                ],
                "text": "LEGAL_HOLD_ACTIVE",
            }
        ]
        resource["extension"] = [
            {
                "url": LABSENSE_LEGAL_HOLD_EXT_URL,
                "valueBoolean": True,
            }
        ]
    return resource


def map_consent_to_fhir(consent: PatientConsent) -> dict[str, Any]:
    """Map a LabSense PatientConsent into a FHIR R4 Consent resource."""
    fhir_status = "active" if consent.status == ConsentStatus.GRANTED else "inactive"
    provision_type = "permit" if consent.status == ConsentStatus.GRANTED else "deny"

    period: dict[str, Any] = {"start": _ensure_utc_iso(consent.granted_at)}
    if consent.revoked_at is not None:
        period["end"] = _ensure_utc_iso(consent.revoked_at)
    elif consent.expires_at is not None:
        period["end"] = _ensure_utc_iso(consent.expires_at)

    provision: dict[str, Any] = {
        "type": provision_type,
        "period": period,
        "purpose": [
            {
                "system": LABSENSE_CONSENT_PURPOSE_SYSTEM,
                "code": consent.purpose,
                "display": consent.purpose.replace("_", " ").title(),
            }
        ],
    }
    if consent.granted_to_user_id is not None:
        provision["actor"] = [
            {
                "role": {"text": "Authorized Recipient"},
                "reference": {"reference": f"Practitioner/{consent.granted_to_user_id}"},
            }
        ]

    resource: dict[str, Any] = {
        "resourceType": "Consent",
        "id": str(consent.id),
        "meta": _build_meta(),
        "text": _build_narrative(
            f"Patient consent ({consent.status.value}) for purpose '{consent.purpose}'"
        ),
        "status": fhir_status,
        "scope": {
            "coding": [
                {
                    "system": CONSENT_SCOPE_SYSTEM,
                    "code": "patient-privacy",
                    "display": "Privacy Consent",
                }
            ]
        },
        "category": [
            {
                "coding": [
                    {
                        "system": LOINC_SYSTEM,
                        "code": "59284-0",
                        "display": "Patient Consent",
                    }
                ]
            }
        ],
        "patient": {"reference": f"Patient/{consent.patient_id}"},
        "dateTime": _ensure_utc_iso(consent.granted_at),
        "organization": [{"reference": f"Organization/{consent.organization_id}"}],
        "policyRule": {
            "text": (
                f"LabSense Consent Policy {consent.policy_version}"
                if consent.policy_version
                else "LabSense Standard Patient Consent Policy"
            )
        },
        "provision": provision,
    }
    return resource


def _entry_full_url(resource: dict[str, Any]) -> str:
    res_type = str(resource.get("resourceType") or "Resource")
    raw_id = str(resource.get("id") or uuid.uuid4())
    return f"{LABSENSE_SYSTEM_PREFIX}/{res_type}/{raw_id}"


def _build_document_composition(
    *,
    composition_id: str,
    patient_id: uuid.UUID,
    author_ref: str,
    custodian_org_id: uuid.UUID | None,
    entries: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    sections: list[dict[str, Any]] = []
    report_refs = [
        {"reference": f"DiagnosticReport/{r['id']}"}
        for r in entries
        if r.get("resourceType") == "DiagnosticReport"
    ]
    obs_refs = [
        {"reference": f"Observation/{r['id']}"}
        for r in entries
        if r.get("resourceType") == "Observation"
    ]
    doc_refs = [
        {"reference": f"DocumentReference/{r['id']}"}
        for r in entries
        if r.get("resourceType") == "DocumentReference"
    ]
    if report_refs or obs_refs:
        sections.append(
            {
                "title": "Laboratory Diagnostic Reports and Verified Observations",
                "entry": report_refs + obs_refs,
            }
        )
    if doc_refs:
        sections.append({"title": "Source Medical Documents", "entry": doc_refs})

    comp: dict[str, Any] = {
        "resourceType": "Composition",
        "id": composition_id,
        "meta": _build_meta(),
        "text": _build_narrative("LabSense Longitudinal Laboratory Interoperability Document"),
        "status": "final",
        "type": {
            "coding": [
                {
                    "system": LABSENSE_REPORT_TYPE_SYSTEM,
                    "code": "longitudinal-lab-export",
                    "display": "Longitudinal Laboratory Export",
                }
            ],
            "text": "LabSense Longitudinal Laboratory FHIR Document",
        },
        "subject": {"reference": f"Patient/{patient_id}"},
        "date": _ensure_utc_iso(datetime.now(UTC)),
        "author": [{"reference": author_ref}],
        "title": "LabSense Longitudinal Laboratory Interoperability Record",
    }
    if custodian_org_id is not None:
        comp["custodian"] = {"reference": f"Organization/{custodian_org_id}"}
    if sections:
        comp["section"] = sections
    return comp


def build_fhir_bundle(
    *,
    bundle_id: str,
    bundle_type: str,
    patient_id: uuid.UUID,
    resources: Sequence[dict[str, Any]],
    unmapped_issues: Sequence[TerminologyMappingIssue] = (),
    composition_author_ref: str | None = None,
    composition_custodian_org_id: uuid.UUID | None = None,
) -> BundleAssemblyResult:
    """Assemble a deduplicated, internally consistent HL7 FHIR R4 Bundle."""
    if bundle_type not in {"collection", "document", "transaction"}:
        raise ValueError(f"Unsupported FHIR Bundle type: {bundle_type}")

    seen_keys: set[tuple[str, str]] = set()
    unique_resources: list[dict[str, Any]] = []
    observation_count = 0

    for resource in resources:
        res_type = str(resource.get("resourceType") or "")
        res_id = str(resource.get("id") or "")
        key = (res_type, res_id)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        unique_resources.append(resource)
        if res_type == "Observation":
            observation_count += 1

    if bundle_type == "document":
        comp_id = f"comp-{bundle_id}"
        author_ref = composition_author_ref or f"Patient/{patient_id}"
        composition = _build_document_composition(
            composition_id=comp_id,
            patient_id=patient_id,
            author_ref=author_ref,
            custodian_org_id=composition_custodian_org_id,
            entries=unique_resources,
        )
        unique_resources = [composition, *unique_resources]

    entries: list[dict[str, Any]] = []
    for resource in unique_resources:
        entry: dict[str, Any] = {
            "fullUrl": _entry_full_url(resource),
            "resource": resource,
        }
        if bundle_type == "transaction":
            entry["request"] = {
                "method": "PUT",
                "url": f"{resource['resourceType']}/{resource['id']}",
            }
        entries.append(entry)

    bundle: dict[str, Any] = {
        "resourceType": "Bundle",
        "id": bundle_id,
        "meta": _build_meta(
            extra_tags=[
                {
                    "system": f"{LABSENSE_SYSTEM_PREFIX}/CodeSystem/fhir-version",
                    "code": FHIR_VERSION,
                    "display": f"HL7 FHIR R4 ({FHIR_VERSION})",
                }
            ]
        ),
        "type": bundle_type,
        "timestamp": _ensure_utc_iso(datetime.now(UTC)),
        "entry": entries,
    }
    if bundle_type == "document":
        bundle["identifier"] = {
            "system": f"{LABSENSE_SYSTEM_PREFIX}/sid/document-bundle",
            "value": bundle_id,
        }

    return BundleAssemblyResult(
        bundle=bundle,
        resource_count=len(entries),
        observation_count=observation_count,
        unmapped_terminology_items=list(unmapped_issues),
    )
