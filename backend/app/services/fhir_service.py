"""Authorization-enforced, audited HL7 FHIR R4 interoperability export & validation service."""

from __future__ import annotations

import secrets
import uuid
from datetime import UTC, date, datetime
from typing import Any

from fastapi import status
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.fhir.constants import (
    FHIR_MIME_TYPE,
    FHIR_VERSION,
    SUPPORTED_BUNDLE_TYPES,
    SUPPORTED_FHIR_RESOURCE_TYPES,
)
from app.fhir.mappers import (
    TerminologyMappingIssue,
    build_fhir_bundle,
    map_consent_to_fhir,
    map_document_to_document_reference,
    map_organization_to_fhir,
    map_patient_to_fhir,
    map_practitioner_to_fhir,
    map_report_to_diagnostic_report,
    map_result_to_fhir_observation,
)
from app.fhir.validator import FhirValidationReport, validate_fhir_payload
from app.models.fhir_export import FhirExportRecord
from app.models.lab_report import ReportValidationStatus
from app.models.user import User
from app.repositories.audit_repository import AuditRepository
from app.repositories.fhir_repository import FhirRepository
from app.schemas.fhir import (
    FhirCapabilitiesResponse,
    FhirExportEnvelopeResponse,
    FhirExportHistoryResponse,
    FhirExportRecordResponse,
    FhirTerminologyIssueResponse,
    FhirValidateRequest,
    FhirValidationIssueResponse,
    FhirValidationResponse,
)
from app.services.analytics_service import (
    ANALYTICS_CLINICAL_ROLES,
    DEFAULT_ANALYTICS_PURPOSE,
    _authorize_analytics_scope,
    _validate_date_range,
)
from app.services.authorization_service import verify_organization_access

logger = get_logger(__name__)


def _generate_export_identifier(now: datetime) -> str:
    return f"LAB-FHIR-{now.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(4).upper()}"


def _to_validation_response(report: FhirValidationReport) -> FhirValidationResponse:
    return FhirValidationResponse(
        valid=report.valid,
        structurally_valid=report.structurally_valid,
        fhir_conformant=report.fhir_conformant,
        status=report.status,  # type: ignore[arg-type]
        fhir_version=report.fhir_version,
        validation_scope=report.validation_scope,
        schema_validation_engine=report.schema_validation_engine,
        external_server_accepted=report.external_server_accepted,
        resource_type=report.resource_type,
        error_count=report.error_count,
        warning_count=report.warning_count,
        terminology_mapped_count=report.terminology_mapped_count,
        unmapped_terminology_count=report.unmapped_terminology_count,
        issues=[
            FhirValidationIssueResponse(
                severity=issue.severity,  # type: ignore[arg-type]
                code=issue.code,
                location=issue.location,
                details=issue.details,
                resource_type=issue.resource_type,
                resource_id=issue.resource_id,
            )
            for issue in report.issues
        ],
    )


def _to_terminology_issues_response(
    issues: list[TerminologyMappingIssue],
) -> list[FhirTerminologyIssueResponse]:
    return [
        FhirTerminologyIssueResponse(
            resource_type=item.resource_type,
            resource_id=item.resource_id,
            code=item.code,
            raw_label=item.raw_label,
            parameter_code=item.parameter_code,
            reason=item.reason,
        )
        for item in issues
    ]


def _to_export_record_response(row: FhirExportRecord) -> FhirExportRecordResponse:
    return FhirExportRecordResponse(
        id=row.id,
        export_identifier=row.export_identifier,
        patient_id=row.patient_id,
        organization_id=row.organization_id,
        requested_by_user_id=row.requested_by_user_id,
        requested_by_role=row.requested_by_role,
        scope_mode=row.scope_mode,
        purpose=row.purpose,
        fhir_version=row.fhir_version,
        resource_type=row.resource_type,
        target_resource_id=row.target_resource_id,
        bundle_type=row.bundle_type,
        resource_count=row.resource_count,
        observation_count=row.observation_count,
        unmapped_terminology_count=row.unmapped_terminology_count,
        validation_status=row.validation_status,
        validation_error_count=row.validation_error_count,
        validation_warning_count=row.validation_warning_count,
        exported_at=row.exported_at,
    )


def _record_export_denied(
    db: Session,
    *,
    actor_user: User,
    organization_id: uuid.UUID | None,
    resource_type: str,
    resource_id: str,
    reason: str,
    ip_address_hash: str | None,
) -> None:
    AuditRepository(db).record(
        actor_user_id=actor_user.id,
        organization_id=organization_id,
        actor_role=actor_user.role.value,
        action="fhir.export_denied",
        resource_type=resource_type,
        resource_id=resource_id,
        outcome="denied",
        ip_address_hash=ip_address_hash,
        metadata_json={"reason": reason},
    )
    db.commit()


def _persist_export_and_audit(
    db: Session,
    *,
    repo: FhirRepository,
    current_user: User,
    patient_id: uuid.UUID,
    scope_org_id: uuid.UUID | None,
    scope_mode: str,
    purpose: str,
    resource_type: str,
    target_resource_id: str | None,
    bundle_type: str | None,
    resource_count: int,
    observation_count: int,
    validation_report: FhirValidationReport,
    terminology_issues: list[TerminologyMappingIssue],
    ip_address_hash: str | None,
    persist: bool = True,
) -> FhirExportRecord:
    now = datetime.now(UTC)
    export_identifier = _generate_export_identifier(now)
    record = FhirExportRecord(
        id=uuid.uuid4(),
        export_identifier=export_identifier,
        patient_id=patient_id,
        organization_id=scope_org_id,
        requested_by_user_id=current_user.id,
        requested_by_role=current_user.role.value,
        scope_mode=scope_mode,
        purpose=purpose,
        fhir_version=FHIR_VERSION,
        resource_type=resource_type,
        target_resource_id=target_resource_id,
        bundle_type=bundle_type,
        resource_count=resource_count,
        observation_count=observation_count,
        unmapped_terminology_count=len(terminology_issues),
        validation_status=validation_report.status,
        validation_error_count=validation_report.error_count,
        validation_warning_count=validation_report.warning_count,
        summary_json={
            "unmapped_codes": [
                {"code": item.code, "parameter_code": item.parameter_code}
                for item in terminology_issues[:50]
            ],
            "validation_issue_codes": [issue.code for issue in validation_report.issues[:50]],
        },
        exported_at=now,
    )
    if not persist:
        return record
    saved = repo.record_export(record)

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=scope_org_id,
        actor_role=current_user.role.value,
        action="fhir.bundle_exported" if resource_type == "Bundle" else "fhir.resource_exported",
        resource_type=f"fhir_{resource_type.lower()}",
        resource_id=str(saved.id),
        outcome="success" if validation_report.valid else "warning",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "export_identifier": export_identifier,
            "patient_id": str(patient_id),
            "scope_mode": scope_mode,
            "purpose": purpose,
            "fhir_version": FHIR_VERSION,
            "fhir_resource_type": resource_type,
            "bundle_type": bundle_type,
            "resource_count": resource_count,
            "observation_count": observation_count,
            "unmapped_terminology_count": len(terminology_issues),
            "validation_status": validation_report.status,
        },
    )
    db.commit()

    logger.info(
        "FHIR R4 export completed",
        extra={
            "extra_data": {
                "export_identifier": export_identifier,
                "fhir_resource_type": resource_type,
                "resource_count": resource_count,
                "observation_count": observation_count,
                "validation_status": validation_report.status,
            }
        },
    )
    return saved


def get_fhir_capabilities() -> FhirCapabilitiesResponse:
    """Return supported HL7 FHIR R4 capabilities without claiming live external integration."""
    return FhirCapabilitiesResponse(
        fhir_version=FHIR_VERSION,
        fhir_mime_type=FHIR_MIME_TYPE,
        supported_resource_types=list(SUPPORTED_FHIR_RESOURCE_TYPES),
        supported_bundle_types=list(SUPPORTED_BUNDLE_TYPES),
        external_fhir_sync_live=False,
        inbound_fhir_writes_enabled=False,
        terminology_policy=(
            "Strict non-guessing policy: validated LOINC and UCUM codes are emitted only "
            "from verified catalogue definitions. Unmapped analytes retain verbatim local "
            "codes/labels and are surfaced as terminology warnings."
        ),
        validation_scope=(
            "Local HL7 FHIR schema validation (fhir.resources.R4B Pydantic models) plus "
            "LabSense R4 (4.0.1) structural invariants, bdl-1/bdl-3 Bundle checks, "
            "reference integrity, non-guessing LOINC/UCUM rules, and patient-scope isolation. "
            "Does not claim external FHIR server acceptance."
        ),
        disclaimer=(
            "LabSense FHIR R4 interoperability exports verified stored clinical measurements "
            "for authorized interoperability workflows. External FHIR server synchronization "
            "and inbound FHIR writes are not enabled."
        ),
    )


def _assemble_patient_or_report_bundle(
    repo: FhirRepository,
    *,
    patient,
    scope_org_id: uuid.UUID | None,
    bundle_type: str,
    bundle_id: str,
    reports: list,
    documents: list,
    consents: list,
    include_documents: bool,
    include_consents: bool,
    practitioner_fallback_user: User,
) -> tuple[dict[str, Any], int, int, list[TerminologyMappingIssue]]:
    authorized_links = repo.get_authorized_org_links(
        patient_id=patient.id, organization_id=scope_org_id
    )
    patient_resource = map_patient_to_fhir(
        patient, authorized_org_links=authorized_links
    )

    report_ids = [rep.id for rep in reports]
    verified_rows = repo.fetch_verified_results_for_reports(report_ids=report_ids)
    results_by_report: dict[uuid.UUID, list] = {rep.id: [] for rep in reports}
    observations: list[dict[str, Any]] = []
    terminology_issues: list[TerminologyMappingIssue] = []

    reports_by_id = {rep.id: rep for rep in reports}
    for result, param, ref_interval in verified_rows:
        parent_report = reports_by_id.get(result.report_id)
        if parent_report is None:
            continue
        results_by_report[parent_report.id].append(result)
        obs_res, issue = map_result_to_fhir_observation(
            result,
            report=parent_report,
            parameter=param,
            reference_interval=ref_interval,
        )
        observations.append(obs_res)
        if issue is not None:
            terminology_issues.append(issue)

    docs_by_id = {doc.id: doc for doc in documents}
    diagnostic_reports = [
        map_report_to_diagnostic_report(
            rep,
            verified_results=results_by_report.get(rep.id, []),
            presented_document=(
                docs_by_id.get(rep.document_id)
                if include_documents and rep.document_id is not None
                else None
            ),
        )
        for rep in reports
    ]
    doc_resources = (
        [map_document_to_document_reference(doc) for doc in documents]
        if include_documents
        else []
    )
    consent_resources = (
        [map_consent_to_fhir(con) for con in consents]
        if include_consents
        else []
    )

    # Collect all referenced Organization & Practitioner IDs to guarantee zero dangling refs.
    referenced_org_ids: set[uuid.UUID] = {
        link.organization_id for link in authorized_links
    }
    referenced_user_ids: set[uuid.UUID] = set()
    for rep in reports:
        if rep.organization_id is not None:
            referenced_org_ids.add(rep.organization_id)
        if rep.reviewed_by_user_id is not None:
            referenced_user_ids.add(rep.reviewed_by_user_id)
    for result, _param, _iv in verified_rows:
        if result.approved_by_user_id is not None:
            referenced_user_ids.add(result.approved_by_user_id)
    if include_documents:
        for doc in documents:
            if doc.organization_id is not None:
                referenced_org_ids.add(doc.organization_id)
            if doc.uploaded_by_user_id is not None:
                referenced_user_ids.add(doc.uploaded_by_user_id)
    if include_consents:
        for con in consents:
            referenced_org_ids.add(con.organization_id)
            if con.granted_to_user_id is not None:
                referenced_user_ids.add(con.granted_to_user_id)

    orgs_map = repo.get_organizations_by_ids(sorted(referenced_org_ids, key=str))
    users_map = repo.get_users_by_ids(sorted(referenced_user_ids, key=str))

    org_resources = [map_organization_to_fhir(org) for org in orgs_map.values()]
    practitioner_resources = [map_practitioner_to_fhir(usr) for usr in users_map.values()]

    author_ref = (
        f"Practitioner/{practitioner_fallback_user.id}"
        if practitioner_fallback_user.id in users_map
        else f"Patient/{patient.id}"
    )

    all_resources: list[dict[str, Any]] = [
        patient_resource,
        *org_resources,
        *practitioner_resources,
        *diagnostic_reports,
        *observations,
        *doc_resources,
        *consent_resources,
    ]
    assembled = build_fhir_bundle(
        bundle_id=bundle_id,
        bundle_type=bundle_type,
        patient_id=patient.id,
        resources=all_resources,
        unmapped_issues=terminology_issues,
        composition_author_ref=author_ref,
        composition_custodian_org_id=scope_org_id,
    )
    return (
        assembled.bundle,
        assembled.resource_count,
        assembled.observation_count,
        assembled.unmapped_terminology_items,
    )


def export_patient_fhir_bundle(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    bundle_type: str = "collection",
    start_date: date | None = None,
    end_date: date | None = None,
    include_documents: bool = True,
    include_consents: bool = True,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
    persist_export: bool = True,
) -> FhirExportEnvelopeResponse:
    """Authorize, assemble, validate, audit, and return a patient's FHIR R4 Bundle."""
    if bundle_type not in SUPPORTED_BUNDLE_TYPES:
        raise AppError(
            f"Unsupported FHIR Bundle type '{bundle_type}'.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_fhir_bundle_type",
        )
    _validate_date_range(start_date, end_date)
    normalized_purpose = purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE

    patient, scope_org_id, scope_mode = _authorize_analytics_scope(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        operation="fhir_export_patient_bundle",
        purpose=normalized_purpose,
        ip_address_hash=ip_address_hash,
    )
    repo = FhirRepository(db)
    reports = repo.fetch_non_rejected_reports(
        patient_id=patient.id,
        organization_id=scope_org_id,
        start_date=start_date,
        end_date=end_date,
    )
    documents = (
        repo.fetch_active_documents_for_patient(
            patient_id=patient.id, organization_id=scope_org_id
        )
        if include_documents
        else []
    )
    consents = (
        repo.fetch_consents_for_patient(
            patient_id=patient.id, organization_id=scope_org_id
        )
        if include_consents
        else []
    )

    bundle_id = str(uuid.uuid4())
    bundle, resource_count, obs_count, term_issues = _assemble_patient_or_report_bundle(
        repo,
        patient=patient,
        scope_org_id=scope_org_id,
        bundle_type=bundle_type,
        bundle_id=bundle_id,
        reports=reports,
        documents=documents,
        consents=consents,
        include_documents=include_documents,
        include_consents=include_consents,
        practitioner_fallback_user=current_user,
    )
    validation = validate_fhir_payload(bundle, expected_patient_id=str(patient.id))
    saved = _persist_export_and_audit(
        db,
        repo=repo,
        current_user=current_user,
        patient_id=patient.id,
        scope_org_id=scope_org_id,
        scope_mode=scope_mode,
        purpose=normalized_purpose,
        resource_type="Bundle",
        target_resource_id=str(patient.id),
        bundle_type=bundle_type,
        resource_count=resource_count,
        observation_count=obs_count,
        validation_report=validation,
        terminology_issues=term_issues,
        ip_address_hash=ip_address_hash,
        persist=persist_export,
    )
    return FhirExportEnvelopeResponse(
        export_record=_to_export_record_response(saved),
        validation=_to_validation_response(validation),
        terminology_issues=_to_terminology_issues_response(term_issues),
        fhir_payload=bundle,
    )


def export_report_fhir_bundle(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    report_id: uuid.UUID,
    bundle_type: str = "collection",
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
) -> FhirExportEnvelopeResponse:
    """Export one authorized LaboratoryReport as a self-contained FHIR R4 Bundle."""
    if bundle_type not in SUPPORTED_BUNDLE_TYPES:
        raise AppError(
            f"Unsupported FHIR Bundle type '{bundle_type}'.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_fhir_bundle_type",
        )
    normalized_purpose = purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE
    patient, scope_org_id, scope_mode = _authorize_analytics_scope(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        operation="fhir_export_report_bundle",
        purpose=normalized_purpose,
        ip_address_hash=ip_address_hash,
    )
    repo = FhirRepository(db)
    report = repo.get_report_by_id(report_id)
    if (
        report is None
        or report.patient_id != patient.id
        or (scope_org_id is not None and report.organization_id != scope_org_id)
    ):
        _record_export_denied(
            db,
            actor_user=current_user,
            organization_id=scope_org_id,
            resource_type="laboratory_report",
            resource_id=str(report_id),
            reason="report_not_found_in_authorized_scope",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Laboratory report not found in authorized patient scope.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="laboratory_report_not_found",
        )
    if report.validation_status == ReportValidationStatus.REJECTED:
        _record_export_denied(
            db,
            actor_user=current_user,
            organization_id=scope_org_id,
            resource_type="laboratory_report",
            resource_id=str(report_id),
            reason="rejected_report_export_forbidden",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Rejected laboratory reports cannot be exported to FHIR Bundles.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="rejected_report_export_forbidden",
        )

    documents = []
    if report.document_id is not None:
        doc = repo.get_document_by_id(report.document_id)
        if doc is not None and doc.deleted_at is None:
            documents = [doc]

    bundle, resource_count, obs_count, term_issues = _assemble_patient_or_report_bundle(
        repo,
        patient=patient,
        scope_org_id=scope_org_id,
        bundle_type=bundle_type,
        bundle_id=str(uuid.uuid4()),
        reports=[report],
        documents=documents,
        consents=[],
        include_documents=bool(documents),
        include_consents=False,
        practitioner_fallback_user=current_user,
    )
    validation = validate_fhir_payload(bundle, expected_patient_id=str(patient.id))
    saved = _persist_export_and_audit(
        db,
        repo=repo,
        current_user=current_user,
        patient_id=patient.id,
        scope_org_id=scope_org_id,
        scope_mode=scope_mode,
        purpose=normalized_purpose,
        resource_type="Bundle",
        target_resource_id=str(report.id),
        bundle_type=bundle_type,
        resource_count=resource_count,
        observation_count=obs_count,
        validation_report=validation,
        terminology_issues=term_issues,
        ip_address_hash=ip_address_hash,
    )
    return FhirExportEnvelopeResponse(
        export_record=_to_export_record_response(saved),
        validation=_to_validation_response(validation),
        terminology_issues=_to_terminology_issues_response(term_issues),
        fhir_payload=bundle,
    )


def export_patient_resource(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
    persist_export: bool = True,
) -> FhirExportEnvelopeResponse:
    """Export an authorized Patient as an individual HL7 FHIR R4 Patient resource."""
    normalized_purpose = purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE
    patient, scope_org_id, scope_mode = _authorize_analytics_scope(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        operation="fhir_export_patient",
        purpose=normalized_purpose,
        ip_address_hash=ip_address_hash,
    )
    repo = FhirRepository(db)
    links = repo.get_authorized_org_links(patient_id=patient.id, organization_id=scope_org_id)
    resource = map_patient_to_fhir(patient, authorized_org_links=links)
    validation = validate_fhir_payload(resource, expected_patient_id=str(patient.id))
    saved = _persist_export_and_audit(
        db,
        repo=repo,
        current_user=current_user,
        patient_id=patient.id,
        scope_org_id=scope_org_id,
        scope_mode=scope_mode,
        purpose=normalized_purpose,
        resource_type="Patient",
        target_resource_id=str(patient.id),
        bundle_type=None,
        resource_count=1,
        observation_count=0,
        validation_report=validation,
        terminology_issues=[],
        ip_address_hash=ip_address_hash,
        persist=persist_export,
    )
    return FhirExportEnvelopeResponse(
        export_record=_to_export_record_response(saved),
        validation=_to_validation_response(validation),
        terminology_issues=[],
        fhir_payload=resource,
    )


def export_diagnostic_report_resource(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    report_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
    persist_export: bool = True,
) -> FhirExportEnvelopeResponse:
    """Export one DiagnosticReport resource with strictly verified Observation references."""
    normalized_purpose = purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE
    patient, scope_org_id, scope_mode = _authorize_analytics_scope(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        operation="fhir_export_diagnostic_report",
        purpose=normalized_purpose,
        ip_address_hash=ip_address_hash,
    )
    repo = FhirRepository(db)
    report = repo.get_report_by_id(report_id)
    if (
        report is None
        or report.patient_id != patient.id
        or (scope_org_id is not None and report.organization_id != scope_org_id)
    ):
        _record_export_denied(
            db,
            actor_user=current_user,
            organization_id=scope_org_id,
            resource_type="laboratory_report",
            resource_id=str(report_id),
            reason="report_not_found_in_authorized_scope",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Laboratory report not found in authorized patient scope.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="laboratory_report_not_found",
        )
    if report.validation_status == ReportValidationStatus.REJECTED:
        _record_export_denied(
            db,
            actor_user=current_user,
            organization_id=scope_org_id,
            resource_type="laboratory_report",
            resource_id=str(report_id),
            reason="rejected_report_export_forbidden",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Rejected laboratory reports cannot be exported as FHIR DiagnosticReports.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="rejected_report_export_forbidden",
        )

    verified_rows = repo.fetch_verified_results_for_reports(report_ids=[report.id])
    verified_results = [row[0] for row in verified_rows]
    presented_doc = None
    if report.document_id is not None:
        doc = repo.get_document_by_id(report.document_id)
        if doc is not None and doc.deleted_at is None:
            presented_doc = doc

    resource = map_report_to_diagnostic_report(
        report, verified_results=verified_results, presented_document=presented_doc
    )
    validation = validate_fhir_payload(resource, expected_patient_id=str(patient.id))
    saved = _persist_export_and_audit(
        db,
        repo=repo,
        current_user=current_user,
        patient_id=patient.id,
        scope_org_id=scope_org_id,
        scope_mode=scope_mode,
        purpose=normalized_purpose,
        resource_type="DiagnosticReport",
        target_resource_id=str(report.id),
        bundle_type=None,
        resource_count=1,
        observation_count=len(verified_results),
        validation_report=validation,
        terminology_issues=[],
        ip_address_hash=ip_address_hash,
        persist=persist_export,
    )
    return FhirExportEnvelopeResponse(
        export_record=_to_export_record_response(saved),
        validation=_to_validation_response(validation),
        terminology_issues=[],
        fhir_payload=resource,
    )


def export_observation_resource(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    result_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
    persist_export: bool = True,
) -> FhirExportEnvelopeResponse:
    """Export one strictly verified TestResult as an HL7 FHIR R4 Observation."""
    normalized_purpose = purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE
    patient, scope_org_id, scope_mode = _authorize_analytics_scope(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        operation="fhir_export_observation",
        purpose=normalized_purpose,
        ip_address_hash=ip_address_hash,
    )
    repo = FhirRepository(db)
    loaded = repo.get_result_with_report(result_id)
    if loaded is None:
        _record_export_denied(
            db,
            actor_user=current_user,
            organization_id=scope_org_id,
            resource_type="test_result",
            resource_id=str(result_id),
            reason="observation_not_found",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Observation not found in authorized patient scope.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="observation_not_found",
        )
    result, report, param, ref_interval = loaded
    if report.patient_id != patient.id or (
        scope_org_id is not None and report.organization_id != scope_org_id
    ):
        _record_export_denied(
            db,
            actor_user=current_user,
            organization_id=scope_org_id,
            resource_type="test_result",
            resource_id=str(result_id),
            reason="observation_outside_authorized_scope",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Observation not found in authorized patient scope.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="observation_not_found",
        )
    if not result.is_verified or report.validation_status == ReportValidationStatus.REJECTED:
        _record_export_denied(
            db,
            actor_user=current_user,
            organization_id=scope_org_id,
            resource_type="test_result",
            resource_id=str(result_id),
            reason="unverified_or_rejected_observation_forbidden",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Only clinician-verified results from non-rejected reports may be exported to FHIR.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="unverified_observation_export_forbidden",
        )

    obs_res, issue = map_result_to_fhir_observation(
        result, report=report, parameter=param, reference_interval=ref_interval
    )
    issues = [issue] if issue is not None else []
    validation = validate_fhir_payload(obs_res, expected_patient_id=str(patient.id))
    saved = _persist_export_and_audit(
        db,
        repo=repo,
        current_user=current_user,
        patient_id=patient.id,
        scope_org_id=scope_org_id,
        scope_mode=scope_mode,
        purpose=normalized_purpose,
        resource_type="Observation",
        target_resource_id=str(result.id),
        bundle_type=None,
        resource_count=1,
        observation_count=1,
        validation_report=validation,
        terminology_issues=issues,
        ip_address_hash=ip_address_hash,
        persist=persist_export,
    )
    return FhirExportEnvelopeResponse(
        export_record=_to_export_record_response(saved),
        validation=_to_validation_response(validation),
        terminology_issues=_to_terminology_issues_response(issues),
        fhir_payload=obs_res,
    )


def export_document_reference_resource(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    document_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
    persist_export: bool = True,
) -> FhirExportEnvelopeResponse:
    """Export an authorized non-deleted MedicalDocument as a FHIR R4 DocumentReference."""
    normalized_purpose = purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE
    patient, scope_org_id, scope_mode = _authorize_analytics_scope(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        operation="fhir_export_document_reference",
        purpose=normalized_purpose,
        ip_address_hash=ip_address_hash,
    )
    repo = FhirRepository(db)
    doc = repo.get_document_by_id(document_id)
    if (
        doc is None
        or doc.patient_id != patient.id
        or (scope_org_id is not None and doc.organization_id != scope_org_id)
    ):
        _record_export_denied(
            db,
            actor_user=current_user,
            organization_id=scope_org_id,
            resource_type="medical_document",
            resource_id=str(document_id),
            reason="document_not_found_in_authorized_scope",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Document not found in authorized patient scope.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="document_not_found",
        )
    if doc.deleted_at is not None:
        _record_export_denied(
            db,
            actor_user=current_user,
            organization_id=scope_org_id,
            resource_type="medical_document",
            resource_id=str(document_id),
            reason="document_deleted_by_retention",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "This medical document has been soft-deleted under retention policy "
            "and cannot be exported.",
            status_code=status.HTTP_410_GONE,
            error_code="document_deleted_by_retention",
        )

    doc_res = map_document_to_document_reference(doc)
    validation = validate_fhir_payload(doc_res, expected_patient_id=str(patient.id))
    saved = _persist_export_and_audit(
        db,
        repo=repo,
        current_user=current_user,
        patient_id=patient.id,
        scope_org_id=scope_org_id,
        scope_mode=scope_mode,
        purpose=normalized_purpose,
        resource_type="DocumentReference",
        target_resource_id=str(doc.id),
        bundle_type=None,
        resource_count=1,
        observation_count=0,
        validation_report=validation,
        terminology_issues=[],
        ip_address_hash=ip_address_hash,
        persist=persist_export,
    )
    return FhirExportEnvelopeResponse(
        export_record=_to_export_record_response(saved),
        validation=_to_validation_response(validation),
        terminology_issues=[],
        fhir_payload=doc_res,
    )


def export_consent_resource(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    consent_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
) -> FhirExportEnvelopeResponse:
    """Export an authorized PatientConsent record as an HL7 FHIR R4 Consent."""
    normalized_purpose = purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE
    patient, scope_org_id, scope_mode = _authorize_analytics_scope(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        operation="fhir_export_consent",
        purpose=normalized_purpose,
        ip_address_hash=ip_address_hash,
    )
    repo = FhirRepository(db)
    consent = repo.get_consent_by_id(consent_id)
    if (
        consent is None
        or consent.patient_id != patient.id
        or (scope_org_id is not None and consent.organization_id != scope_org_id)
    ):
        _record_export_denied(
            db,
            actor_user=current_user,
            organization_id=scope_org_id,
            resource_type="patient_consent",
            resource_id=str(consent_id),
            reason="consent_not_found_in_authorized_scope",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Consent record not found in authorized patient scope.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="consent_not_found",
        )

    consent_res = map_consent_to_fhir(consent)
    validation = validate_fhir_payload(consent_res, expected_patient_id=str(patient.id))
    saved = _persist_export_and_audit(
        db,
        repo=repo,
        current_user=current_user,
        patient_id=patient.id,
        scope_org_id=scope_org_id,
        scope_mode=scope_mode,
        purpose=normalized_purpose,
        resource_type="Consent",
        target_resource_id=str(consent.id),
        bundle_type=None,
        resource_count=1,
        observation_count=0,
        validation_report=validation,
        terminology_issues=[],
        ip_address_hash=ip_address_hash,
    )
    return FhirExportEnvelopeResponse(
        export_record=_to_export_record_response(saved),
        validation=_to_validation_response(validation),
        terminology_issues=[],
        fhir_payload=consent_res,
    )


def export_organization_resource(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    ip_address_hash: str | None = None,
) -> dict[str, Any]:
    """Export an authorized Organization as a standalone HL7 FHIR R4 Organization."""
    org_context = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=ANALYTICS_CLINICAL_ROLES,
        ip_address_hash=ip_address_hash,
    )
    resource = map_organization_to_fhir(org_context.organization)
    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_context.organization.id,
        actor_role=org_context.membership.role.value,
        action="fhir.organization_exported",
        resource_type="fhir_organization",
        resource_id=str(org_context.organization.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"fhir_version": FHIR_VERSION},
    )
    db.commit()
    return resource


def validate_fhir_resource_request(
    db: Session,
    *,
    current_user: User,
    request: FhirValidateRequest,
    organization_id_header: uuid.UUID | None = None,
    ip_address_hash: str | None = None,
) -> FhirValidationResponse:
    """Validate an arbitrary FHIR R4 JSON payload without logging or persisting PHI."""
    expected_patient_id: str | None = None
    scope_org_id = organization_id_header
    if request.patient_id is not None:
        normalized_purpose = request.purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE
        patient, resolved_org_id, _mode = _authorize_analytics_scope(
            db,
            current_user=current_user,
            patient_id=request.patient_id,
            organization_id_header=organization_id_header,
            operation="fhir_validate_payload",
            purpose=normalized_purpose,
            ip_address_hash=ip_address_hash,
        )
        expected_patient_id = str(patient.id)
        scope_org_id = resolved_org_id

    report = validate_fhir_payload(
        request.resource, expected_patient_id=expected_patient_id
    )
    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=scope_org_id,
        actor_role=current_user.role.value,
        action="fhir.payload_validated",
        resource_type="fhir_validation",
        resource_id=expected_patient_id,
        outcome="success" if report.valid else "warning",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "fhir_version": report.fhir_version,
            "fhir_resource_type": report.resource_type,
            "validation_status": report.status,
            "error_count": report.error_count,
            "warning_count": report.warning_count,
            "unmapped_terminology_count": report.unmapped_terminology_count,
        },
    )
    db.commit()
    return _to_validation_response(report)


def list_patient_fhir_exports(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    offset: int = 0,
    limit: int = 20,
    ip_address_hash: str | None = None,
) -> FhirExportHistoryResponse:
    """List tenant- and patient-scoped metadata-only FHIR export history."""
    normalized_purpose = purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE
    patient, scope_org_id, _mode = _authorize_analytics_scope(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        operation="fhir_list_exports",
        purpose=normalized_purpose,
        ip_address_hash=ip_address_hash,
    )
    rows, total = FhirRepository(db).list_exports_for_patient(
        patient_id=patient.id,
        organization_id=scope_org_id,
        offset=offset,
        limit=limit,
    )
    return FhirExportHistoryResponse(
        items=[_to_export_record_response(row) for row in rows],
        total=total,
    )
