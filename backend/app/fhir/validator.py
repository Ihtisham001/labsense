"""HL7 FHIR R4 (4.0.1) structural & official Pydantic schema validator.

Validation architecture (honestly scoped, zero external server claims):
1. Official maintained schema/datatype/cardinality validation via
   ``fhir.resources.R4B.get_fhir_model_class(...)`` (Pydantic FHIR schema engine).
2. Strict LabSense HL7 FHIR R4 (4.0.1) invariants & interoperability rules:
   - Rejects elements absent in R4 (e.g. ``DiagnosticReport.supportingInfo``).
   - Enforces ``bdl-1`` (``Bundle.total`` forbidden on collection/document/transaction).
   - Enforces ``bdl-3``/``bdl-4`` (``request`` required for transaction, forbidden otherwise).
   - Enforces internal Bundle reference resolution, duplicate prevention, and single-patient
     scope boundaries.
   - Enforces strict non-guessing LOINC syntax and allowlisted UCUM verification.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from fhir.resources.R4B import get_fhir_model_class
from pydantic import ValidationError

from app.fhir.constants import (
    FHIR_ID_PATTERN,
    FHIR_VERSION,
    LOINC_CODE_PATTERN,
    LOINC_SYSTEM,
    SUPPORTED_BUNDLE_TYPES,
    UCUM_SYSTEM,
    VALIDATED_UCUM_UNIT_MAP,
)

_SUPPORTED_VALIDATABLE_TYPES = {
    "Patient",
    "Organization",
    "Practitioner",
    "DiagnosticReport",
    "Observation",
    "DocumentReference",
    "Consent",
    "Composition",
    "Bundle",
}

SCHEMA_VALIDATION_ENGINE = "fhir.resources.R4B (4.3.0) + LabSense R4 (4.0.1) invariants"
VALIDATION_SCOPE = "local_r4_structural_and_schema"

_DATE_RE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
_VALID_UCUM_CODES = set(VALIDATED_UCUM_UNIT_MAP.values())
_PATIENT_GENDER_SET = {"male", "female", "other", "unknown"}
_OBSERVATION_STATUS_SET = {
    "registered",
    "preliminary",
    "final",
    "amended",
    "corrected",
    "cancelled",
    "entered-in-error",
    "unknown",
}
_DIAGNOSTIC_REPORT_STATUS_SET = {
    "registered",
    "partial",
    "preliminary",
    "final",
    "amended",
    "corrected",
    "appended",
    "cancelled",
    "entered-in-error",
    "unknown",
}
_DOCUMENT_REF_STATUS_SET = {"current", "superseded", "entered-in-error"}
_CONSENT_STATUS_SET = {"draft", "proposed", "active", "rejected", "inactive", "entered-in-error"}


@dataclass(frozen=True)
class FhirValidationIssue:
    """Single structural, schema, reference, or terminology validation finding."""

    severity: str  # "error" | "warning" | "information"
    code: str
    location: str
    details: str
    resource_type: str | None = None
    resource_id: str | None = None


@dataclass
class FhirValidationReport:
    """Structured outcome of local HL7 FHIR R4 validation."""

    valid: bool
    structurally_valid: bool
    fhir_conformant: bool
    status: str  # "valid" | "valid_with_warnings" | "invalid"
    fhir_version: str = FHIR_VERSION
    validation_scope: str = VALIDATION_SCOPE
    schema_validation_engine: str = SCHEMA_VALIDATION_ENGINE
    external_server_accepted: bool | None = None
    resource_type: str | None = None
    error_count: int = 0
    warning_count: int = 0
    terminology_mapped_count: int = 0
    unmapped_terminology_count: int = 0
    issues: list[FhirValidationIssue] = field(default_factory=list)


def _is_iso_datetime(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        datetime.fromisoformat(candidate)
        return True
    except ValueError:
        return False


def _is_iso_date(value: Any) -> bool:
    if not isinstance(value, str) or not _DATE_RE.match(value.strip()):
        return False
    parts = value.strip().split("-")
    if len(parts) == 3:
        try:
            date.fromisoformat(value.strip())
            return True
        except ValueError:
            return False
    return True


def _collect_internal_references(obj: Any) -> list[tuple[str, str]]:
    """Collect relative FHIR and urn:uuid references with dotted path hints."""
    refs: list[tuple[str, str]] = []

    def _walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            ref_val = node.get("reference")
            if isinstance(ref_val, str) and (
                ("/" in ref_val and not ref_val.startswith("http"))
                or ref_val.startswith("urn:uuid:")
            ):
                refs.append((path, ref_val))
            for k, v in node.items():
                _walk(v, f"{path}.{k}" if path else k)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]")

    _walk(obj, "")
    return refs


def _run_fhir_model_validation(
    resource: dict[str, Any],
    *,
    res_type: str,
    res_id_str: str | None,
    location_base: str,
) -> list[FhirValidationIssue]:
    """Validate datatypes, cardinality, and allowed elements with ``fhir.resources.R4B``."""
    try:
        model_cls = get_fhir_model_class(res_type)
    except KeyError:
        return [
            FhirValidationIssue(
                severity="error",
                code="unsupported-resource-type",
                location=f"{location_base}.resourceType",
                details=f"No FHIR schema model found for resourceType {res_type!r}.",
                resource_type=res_type,
                resource_id=res_id_str,
            )
        ]

    try:
        model_cls.model_validate(resource)
    except ValidationError as exc:
        schema_issues: list[FhirValidationIssue] = []
        for err in exc.errors():
            loc_parts = ".".join(str(part) for part in err.get("loc", ()))
            full_loc = f"{location_base}.{loc_parts}" if loc_parts else location_base
            schema_issues.append(
                FhirValidationIssue(
                    severity="error",
                    code="schema-validation-error",
                    location=full_loc,
                    details=str(err.get("msg", "Invalid FHIR element or datatype.")),
                    resource_type=res_type,
                    resource_id=res_id_str,
                )
            )
        return schema_issues
    return []


def _validate_single_resource(
    resource: dict[str, Any],
    *,
    location_prefix: str = "",
) -> tuple[list[FhirValidationIssue], int, int]:
    """Validate one FHIR R4 resource; return ``(issues, mapped_count, unmapped_count)``."""
    issues: list[FhirValidationIssue] = []
    mapped_count = 0
    unmapped_count = 0

    res_type = resource.get("resourceType")
    res_id = resource.get("id")
    res_id_str = str(res_id) if res_id is not None else None
    loc = (
        f"{location_prefix}.{res_type}"
        if location_prefix and res_type
        else (str(res_type) if res_type else "Resource")
    )

    def add(severity: str, code: str, field_path: str, details: str) -> None:
        issues.append(
            FhirValidationIssue(
                severity=severity,
                code=code,
                location=f"{loc}.{field_path}" if field_path else loc,
                details=details,
                resource_type=str(res_type) if res_type is not None else None,
                resource_id=res_id_str,
            )
        )

    if not isinstance(res_type, str) or res_type not in _SUPPORTED_VALIDATABLE_TYPES:
        add(
            "error",
            "unsupported-resource-type",
            "resourceType",
            f"Unsupported or missing FHIR R4 resourceType: {res_type!r}.",
        )
        return issues, 0, 0

    if res_id is not None and (not isinstance(res_id, str) or not FHIR_ID_PATTERN.match(res_id)):
        add(
            "error",
            "invalid-resource-id",
            "id",
            "FHIR R4 id must match [A-Za-z0-9\\-\\.]{1,64}.",
        )

    # Layer 1: Maintained Pydantic FHIR model validation (datatypes, cardinalities, extra keys).
    issues.extend(
        _run_fhir_model_validation(
            resource,
            res_type=res_type,
            res_id_str=res_id_str,
            location_base=loc,
        )
    )

    # Layer 2: Strict R4 (4.0.1) invariants, dom-6 narrative, and terminology verification.
    if not isinstance(resource.get("text"), dict) or not resource["text"].get("div"):
        add(
            "warning",
            "recommended-narrative",
            "text",
            "FHIR R4 dom-6 best practice recommends a human-readable XHTML narrative.",
        )

    if res_type == "Patient":
        gender = resource.get("gender")
        if gender is not None and gender not in _PATIENT_GENDER_SET:
            add("error", "invalid-code", "gender", f"Invalid Patient.gender {gender!r}.")
        birth_date = resource.get("birthDate")
        if birth_date is not None and not _is_iso_date(birth_date):
            add("error", "invalid-date", "birthDate", "Patient.birthDate must be valid ISO date.")

    elif res_type == "Organization":
        if not isinstance(resource.get("name"), str) or not resource["name"].strip():
            add("warning", "recommended-element", "name", "Organization.name should be non-empty.")

    elif res_type == "Practitioner":
        names = resource.get("name")
        if not isinstance(names, list) or not names:
            add("warning", "recommended-element", "name", "Practitioner.name is recommended.")

    elif res_type == "Observation":
        obs_status = resource.get("status")
        if obs_status not in _OBSERVATION_STATUS_SET:
            add("error", "required-code", "status", f"Invalid Observation.status {obs_status!r}.")
        code_obj = resource.get("code")
        if not isinstance(code_obj, dict) or (
            not code_obj.get("coding") and not code_obj.get("text")
        ):
            add(
                "error",
                "required-element",
                "code",
                "Observation.code must contain coding or text.",
            )
        else:
            codings = code_obj.get("coding") or []
            has_valid_loinc = False
            for idx, coding in enumerate(codings):
                if isinstance(coding, dict) and coding.get("system") == LOINC_SYSTEM:
                    code_val = coding.get("code")
                    if not isinstance(code_val, str) or not LOINC_CODE_PATTERN.match(code_val):
                        add(
                            "error",
                            "invalid-loinc-syntax",
                            f"code.coding[{idx}].code",
                            f"Invalid LOINC code format {code_val!r}.",
                        )
                    else:
                        has_valid_loinc = True
            if has_valid_loinc:
                mapped_count += 1
            else:
                unmapped_count += 1
                add(
                    "warning",
                    "unmapped-terminology",
                    "code",
                    (
                        "Observation lacks a standard http://loinc.org coding; "
                        "preserved local/raw label without guessing."
                    ),
                )

        subj = resource.get("subject")
        if not isinstance(subj, dict) or not subj.get("reference"):
            add(
                "error",
                "required-element",
                "subject",
                "Observation.subject reference is required.",
            )
        eff = resource.get("effectiveDateTime")
        if eff is not None and not _is_iso_datetime(eff):
            add(
                "error",
                "invalid-datetime",
                "effectiveDateTime",
                "Observation.effectiveDateTime must be valid ISO-8601 datetime.",
            )
        qty = resource.get("valueQuantity")
        if isinstance(qty, dict) and qty.get("system") == UCUM_SYSTEM:
            ucum_code = qty.get("code")
            if not isinstance(ucum_code, str) or not ucum_code.strip():
                add(
                    "error",
                    "invalid-ucum",
                    "valueQuantity.code",
                    "UCUM system requires non-empty valueQuantity.code.",
                )
            elif ucum_code not in _VALID_UCUM_CODES:
                add(
                    "error",
                    "unverified-ucum-code",
                    "valueQuantity.code",
                    (
                        f"UCUM code {ucum_code!r} is not in LabSense's validated "
                        "UCUM unit registry."
                    ),
                )

    elif res_type == "DiagnosticReport":
        if "supportingInfo" in resource:
            add(
                "error",
                "non-r4-element",
                "supportingInfo",
                (
                    "DiagnosticReport.supportingInfo is not valid in HL7 FHIR R4 "
                    "(4.0.1); use presentedForm."
                ),
            )
        dr_status = resource.get("status")
        if dr_status not in _DIAGNOSTIC_REPORT_STATUS_SET:
            add(
                "error",
                "required-code",
                "status",
                f"Invalid DiagnosticReport.status {dr_status!r}.",
            )
        code_obj = resource.get("code")
        if not isinstance(code_obj, dict) or (
            not code_obj.get("coding") and not code_obj.get("text")
        ):
            add("error", "required-element", "code", "DiagnosticReport.code is required.")
        subj = resource.get("subject")
        if not isinstance(subj, dict) or not subj.get("reference"):
            add("error", "recommended-element", "subject", "DiagnosticReport.subject is required.")
        issued = resource.get("issued")
        if issued is not None and not _is_iso_datetime(issued):
            add(
                "error",
                "invalid-datetime",
                "issued",
                "DiagnosticReport.issued must be valid ISO-8601 datetime.",
            )

    elif res_type == "DocumentReference":
        doc_status = resource.get("status")
        if doc_status not in _DOCUMENT_REF_STATUS_SET:
            add(
                "error",
                "required-code",
                "status",
                f"Invalid DocumentReference.status {doc_status!r}.",
            )
        content = resource.get("content")
        if not isinstance(content, list) or not content:
            add(
                "error",
                "required-element",
                "content",
                "DocumentReference.content requires at least one entry.",
            )
        else:
            for idx, item in enumerate(content):
                att = item.get("attachment") if isinstance(item, dict) else None
                if not isinstance(att, dict) or not att.get("contentType"):
                    add(
                        "error",
                        "required-element",
                        f"content[{idx}].attachment.contentType",
                        "DocumentReference attachment contentType is required.",
                    )

    elif res_type == "Consent":
        c_status = resource.get("status")
        if c_status not in _CONSENT_STATUS_SET:
            add("error", "required-code", "status", f"Invalid Consent.status {c_status!r}.")
        scope = resource.get("scope")
        if not isinstance(scope, dict) or (not scope.get("coding") and not scope.get("text")):
            add("error", "required-element", "scope", "Consent.scope is required in FHIR R4.")
        category = resource.get("category")
        if not isinstance(category, list) or not category:
            add("error", "required-element", "category", "Consent.category requires >= 1 item.")
        patient_ref = resource.get("patient")
        if not isinstance(patient_ref, dict) or not patient_ref.get("reference"):
            add("error", "recommended-element", "patient", "Consent.patient reference missing.")
        if not resource.get("policy") and not resource.get("policyRule"):
            add(
                "error",
                "consent-policy-required",
                "policyRule",
                "FHIR R4 ppc-1 requires Consent.policy or Consent.policyRule.",
            )

    elif res_type == "Composition":
        if resource.get("status") not in {"preliminary", "final", "amended", "entered-in-error"}:
            add("error", "required-code", "status", "Composition.status is invalid or missing.")
        for req_field in ("type", "date", "author", "title"):
            if not resource.get(req_field):
                add("error", "required-element", req_field, f"Composition.{req_field} is required.")

    return issues, mapped_count, unmapped_count


def validate_fhir_payload(
    payload: dict[str, Any],
    *,
    expected_patient_id: str | None = None,
) -> FhirValidationReport:
    """Validate any FHIR R4 resource or Bundle including official schemas & R4 invariants."""
    if not isinstance(payload, dict):
        issue = FhirValidationIssue(
            severity="error",
            code="invalid-json-object",
            location="",
            details="FHIR payload must be a JSON object.",
        )
        return FhirValidationReport(
            valid=False,
            structurally_valid=False,
            fhir_conformant=False,
            status="invalid",
            error_count=1,
            issues=[issue],
        )

    res_type = payload.get("resourceType")
    if res_type != "Bundle":
        issues, mapped_count, unmapped_count = _validate_single_resource(payload)
        if expected_patient_id:
            _check_patient_scope_references(
                payload,
                expected_patient_id=expected_patient_id,
                issues=issues,
                loc=str(res_type or ""),
            )
        return _summarize_report(
            str(res_type) if res_type else None, issues, mapped_count, unmapped_count
        )

    issues: list[FhirValidationIssue] = []
    mapped_count = 0
    unmapped_count = 0
    bundle_id = payload.get("id")
    if bundle_id is not None and (
        not isinstance(bundle_id, str) or not FHIR_ID_PATTERN.match(bundle_id)
    ):
        issues.append(
            FhirValidationIssue(
                severity="error",
                code="invalid-resource-id",
                location="Bundle.id",
                details="Bundle.id must match FHIR R4 id syntax.",
                resource_type="Bundle",
            )
        )

    bundle_type = payload.get("type")
    if bundle_type not in SUPPORTED_BUNDLE_TYPES:
        issues.append(
            FhirValidationIssue(
                severity="error",
                code="invalid-bundle-type",
                location="Bundle.type",
                details=f"Unsupported or missing Bundle.type {bundle_type!r}.",
                resource_type="Bundle",
                resource_id=str(bundle_id) if bundle_id else None,
            )
        )

    # HL7 FHIR R4 bdl-1: total SHALL only be present if type is 'searchset' or 'history'.
    if "total" in payload and bundle_type not in {"searchset", "history"}:
        issues.append(
            FhirValidationIssue(
                severity="error",
                code="bundle-total-disallowed",
                location="Bundle.total",
                details=(
                    "FHIR R4 bdl-1 prohibits Bundle.total when Bundle.type is not "
                    "'searchset' or 'history'."
                ),
                resource_type="Bundle",
                resource_id=str(bundle_id) if bundle_id else None,
            )
        )

    # Top-level Bundle Pydantic validation (validates Bundle envelope + nested entry types).
    issues.extend(
        _run_fhir_model_validation(
            payload,
            res_type="Bundle",
            res_id_str=str(bundle_id) if bundle_id else None,
            location_base="Bundle",
        )
    )

    entries = payload.get("entry")
    if not isinstance(entries, list):
        issues.append(
            FhirValidationIssue(
                severity="error",
                code="required-element",
                location="Bundle.entry",
                details="Bundle.entry must be a list of entry objects.",
                resource_type="Bundle",
            )
        )
        return _summarize_report("Bundle", issues, 0, 0)

    if bundle_type == "document":
        bundle_ident = payload.get("identifier")
        if (
            not isinstance(bundle_ident, dict)
            or not bundle_ident.get("system")
            or not bundle_ident.get("value")
        ):
            issues.append(
                FhirValidationIssue(
                    severity="error",
                    code="document-bundle-identifier",
                    location="Bundle.identifier",
                    details=(
                        "FHIR R4 bdl-9 requires document Bundles to include "
                        "identifier.system and identifier.value."
                    ),
                    resource_type="Bundle",
                )
            )
        if not payload.get("timestamp") or not _is_iso_datetime(payload.get("timestamp")):
            issues.append(
                FhirValidationIssue(
                    severity="error",
                    code="required-element",
                    location="Bundle.timestamp",
                    details="FHIR document Bundle requires a valid ISO-8601 timestamp.",
                    resource_type="Bundle",
                )
            )
        first_res = (
            entries[0].get("resource") if entries and isinstance(entries[0], dict) else None
        )
        if not isinstance(first_res, dict) or first_res.get("resourceType") != "Composition":
            issues.append(
                FhirValidationIssue(
                    severity="error",
                    code="document-bundle-composition",
                    location="Bundle.entry[0].resource",
                    details="FHIR document Bundle must start with a Composition resource.",
                    resource_type="Bundle",
                )
            )

    present_keys: set[tuple[str, str]] = set()
    present_full_urls: dict[str, tuple[str | None, str | None]] = {}
    entry_resources: list[tuple[int, dict[str, Any]]] = []

    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict) or not isinstance(entry.get("resource"), dict):
            issues.append(
                FhirValidationIssue(
                    severity="error",
                    code="invalid-bundle-entry",
                    location=f"Bundle.entry[{idx}]",
                    details="Each Bundle.entry must contain a valid 'resource' object.",
                    resource_type="Bundle",
                )
            )
            continue

        full_url = entry.get("fullUrl")
        res = entry["resource"]
        r_type = res.get("resourceType")
        r_id = res.get("id")
        if full_url is not None and (
            not isinstance(full_url, str)
            or not (
                full_url.startswith("http://")
                or full_url.startswith("https://")
                or full_url.startswith("urn:uuid:")
            )
        ):
            issues.append(
                FhirValidationIssue(
                    severity="error",
                    code="invalid-full-url",
                    location=f"Bundle.entry[{idx}].fullUrl",
                    details=f"Invalid Bundle.entry.fullUrl {full_url!r}.",
                    resource_type="Bundle",
                )
            )
        elif isinstance(full_url, str):
            if full_url in present_full_urls:
                issues.append(
                    FhirValidationIssue(
                        severity="error",
                        code="duplicate-full-url",
                        location=f"Bundle.entry[{idx}].fullUrl",
                        details=f"Duplicate Bundle.entry.fullUrl {full_url!r} inside Bundle.",
                        resource_type=str(r_type) if r_type else "Bundle",
                        resource_id=str(r_id) if r_id else None,
                    )
                )
            else:
                present_full_urls[full_url] = (
                    str(r_type) if r_type else None,
                    str(r_id) if r_id else None,
                )

        if r_type == "Bundle":
            issues.append(
                FhirValidationIssue(
                    severity="error",
                    code="nested-bundle-disallowed",
                    location=f"Bundle.entry[{idx}].resource",
                    details="Nested Bundle resources are not allowed in LabSense export Bundles.",
                    resource_type="Bundle",
                )
            )
            continue

        if isinstance(r_type, str) and isinstance(r_id, str):
            key = (r_type, r_id)
            if key in present_keys:
                issues.append(
                    FhirValidationIssue(
                        severity="error",
                        code="duplicate-bundle-resource",
                        location=f"Bundle.entry[{idx}].resource",
                        details=f"Duplicate resource {r_type}/{r_id} inside Bundle.",
                        resource_type=r_type,
                        resource_id=r_id,
                    )
                )
            present_keys.add(key)

        req = entry.get("request")
        if bundle_type == "transaction":
            if not isinstance(req, dict) or not req.get("method") or not req.get("url"):
                issues.append(
                    FhirValidationIssue(
                        severity="error",
                        code="transaction-request-required",
                        location=f"Bundle.entry[{idx}].request",
                        details=(
                            "Transaction Bundle entries require request.method and request.url."
                        ),
                        resource_type=str(r_type) if r_type else None,
                        resource_id=str(r_id) if r_id else None,
                    )
                )
        elif req is not None:
            issues.append(
                FhirValidationIssue(
                    severity="error",
                    code="bundle-request-disallowed",
                    location=f"Bundle.entry[{idx}].request",
                    details=(
                        f"FHIR R4 bdl-3 prohibits Bundle.entry.request on '{bundle_type}' Bundles."
                    ),
                    resource_type=str(r_type) if r_type else None,
                    resource_id=str(r_id) if r_id else None,
                )
            )

        res_issues, res_mapped, res_unmapped = _validate_single_resource(
            res, location_prefix=f"Bundle.entry[{idx}].resource"
        )
        issues.extend(res_issues)
        mapped_count += res_mapped
        unmapped_count += res_unmapped
        entry_resources.append((idx, res))

    patient_refs_in_bundle: set[str] = set()
    org_refs_in_bundle: set[str] = set()
    for idx, res in entry_resources:
        r_type = str(res.get("resourceType"))
        r_id = str(res.get("id")) if res.get("id") else None
        if r_type == "Patient" and r_id:
            patient_refs_in_bundle.add(f"Patient/{r_id}")
        if r_type == "Organization" and r_id:
            org_refs_in_bundle.add(f"Organization/{r_id}")
        loc_base = f"Bundle.entry[{idx}].resource.{r_type}"

        for field_path, ref in _collect_internal_references(res):
            if ref.startswith("urn:uuid:"):
                target_meta = present_full_urls.get(ref)
                if target_meta is None:
                    issues.append(
                        FhirValidationIssue(
                            severity="error",
                            code="dangling-bundle-reference",
                            location=f"{loc_base}.{field_path}",
                            details=f"Internal reference {ref!r} does not match any Bundle entry.",
                            resource_type=r_type,
                            resource_id=r_id,
                        )
                    )
                elif target_meta[0] == "Patient":
                    patient_refs_in_bundle.add(
                        f"Patient/{target_meta[1]}" if target_meta[1] else ref
                    )
                elif target_meta[0] == "Organization":
                    org_refs_in_bundle.add(
                        f"Organization/{target_meta[1]}" if target_meta[1] else ref
                    )
                continue

            ref_parts = ref.split("/", 1)
            if len(ref_parts) == 2 and (ref_parts[0], ref_parts[1]) not in present_keys:
                issues.append(
                    FhirValidationIssue(
                        severity="error",
                        code="dangling-bundle-reference",
                        location=f"{loc_base}.{field_path}",
                        details=f"Internal reference {ref!r} does not match any Bundle entry.",
                        resource_type=r_type,
                        resource_id=r_id,
                    )
                )
            if ref.startswith("Patient/"):
                patient_refs_in_bundle.add(ref)
            elif ref.startswith("Organization/"):
                org_refs_in_bundle.add(ref)

        if expected_patient_id:
            _check_patient_scope_references(
                res, expected_patient_id=expected_patient_id, issues=issues, loc=loc_base
            )

    if len(patient_refs_in_bundle) > 1:
        issues.append(
            FhirValidationIssue(
                severity="error",
                code="multiple-patients-in-bundle",
                location="Bundle",
                details=(
                    "Single-patient interoperability Bundle references multiple Patient IDs: "
                    + ", ".join(sorted(patient_refs_in_bundle))
                ),
                resource_type="Bundle",
            )
        )
    if len(org_refs_in_bundle) > 1:
        issues.append(
            FhirValidationIssue(
                severity="error",
                code="cross-organization-reference",
                location="Bundle",
                details=(
                    "Bundle contains or references multiple Organization scopes: "
                    + ", ".join(sorted(org_refs_in_bundle))
                ),
                resource_type="Bundle",
            )
        )

    return _summarize_report("Bundle", issues, mapped_count, unmapped_count)


def _check_patient_scope_references(
    resource: dict[str, Any],
    *,
    expected_patient_id: str,
    issues: list[FhirValidationIssue],
    loc: str,
) -> None:
    expected_ref = f"Patient/{expected_patient_id}"
    r_type = str(resource.get("resourceType") or "")
    r_id = str(resource.get("id")) if resource.get("id") else None
    if r_type == "Patient" and r_id != expected_patient_id:
        issues.append(
            FhirValidationIssue(
                severity="error",
                code="patient-scope-mismatch",
                location=f"{loc}.id",
                details=f"Expected Patient/{expected_patient_id}, found Patient/{r_id}.",
                resource_type=r_type,
                resource_id=r_id,
            )
        )
    for field_path, ref in _collect_internal_references(resource):
        if ref.startswith("Patient/") and ref != expected_ref:
            issues.append(
                FhirValidationIssue(
                    severity="error",
                    code="patient-scope-mismatch",
                    location=f"{loc}.{field_path}",
                    details=f"Cross-patient reference {ref!r} violates scope {expected_ref}.",
                    resource_type=r_type,
                    resource_id=r_id,
                )
            )


def _summarize_report(
    resource_type: str | None,
    issues: list[FhirValidationIssue],
    mapped_count: int,
    unmapped_count: int,
) -> FhirValidationReport:
    # Deduplicate identical issues (e.g. caught by both Pydantic schema and custom rules).
    deduped: list[FhirValidationIssue] = []
    seen: set[tuple[str, str, str]] = set()
    for item in issues:
        key = (item.severity, item.location, item.details)
        if key not in seen:
            seen.add(key)
            deduped.append(item)

    error_count = sum(1 for item in deduped if item.severity == "error")
    warning_count = sum(1 for item in deduped if item.severity == "warning")
    schema_error_codes = {
        "schema-validation-error",
        "invalid-json-object",
        "unsupported-resource-type",
    }
    schema_errors = any(
        item.severity == "error" and item.code in schema_error_codes
        for item in deduped
    )
    structurally_valid = not schema_errors and error_count == 0
    fhir_conformant = error_count == 0

    if error_count > 0:
        status_str = "invalid"
    elif warning_count > 0:
        status_str = "valid_with_warnings"
    else:
        status_str = "valid"

    return FhirValidationReport(
        valid=fhir_conformant,
        structurally_valid=structurally_valid,
        fhir_conformant=fhir_conformant,
        status=status_str,
        fhir_version=FHIR_VERSION,
        validation_scope=VALIDATION_SCOPE,
        schema_validation_engine=SCHEMA_VALIDATION_ENGINE,
        external_server_accepted=None,
        resource_type=resource_type,
        error_count=error_count,
        warning_count=warning_count,
        terminology_mapped_count=mapped_count,
        unmapped_terminology_count=unmapped_count,
        issues=deduped,
    )
