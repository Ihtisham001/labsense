"""Authorization-enforced longitudinal PDF report generation, history, and download service."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

from fastapi import status
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.core.report_pdf import render_longitudinal_report_pdf
from app.core.storage import DocumentStorageBackend, get_document_storage
from app.models.generated_report import GeneratedReport
from app.models.user import User, UserRole
from app.repositories.audit_repository import AuditRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.patient_repository import PatientRepository
from app.repositories.report_repository import GeneratedReportRepository
from app.schemas.report import (
    GeneratedReportListResponse,
    GeneratedReportResponse,
    GenerateLongitudinalReportRequest,
)
from app.services.analytics_service import (
    ANALYTICS_CLINICAL_ROLES,
    DEFAULT_ANALYTICS_PURPOSE,
    _authorize_analytics_scope,
    get_patient_analytics_overview,
)
from app.services.authorization_service import authorize_patient_clinical_access

logger = get_logger(__name__)

DEFAULT_REPORT_TITLE = "LabSense Longitudinal Laboratory Report"


def _record_report_access_denied(
    db: Session,
    *,
    actor_user_id: uuid.UUID | None,
    actor_role: str,
    organization_id: uuid.UUID | None,
    resource_type: str,
    resource_id: str,
    operation: str,
    reason: str,
    ip_address_hash: str | None = None,
) -> None:
    AuditRepository(db).record(
        actor_user_id=actor_user_id,
        organization_id=organization_id,
        actor_role=actor_role,
        action="report_access_denied",
        resource_type=resource_type,
        resource_id=resource_id,
        outcome="denied",
        ip_address_hash=ip_address_hash,
        metadata_json={"operation": operation, "reason": reason},
    )
    db.commit()


def generate_longitudinal_report(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    patient_id: uuid.UUID,
    request: GenerateLongitudinalReportRequest,
    organization_id_header: uuid.UUID | None = None,
    ip_address_hash: str | None = None,
    storage_backend: DocumentStorageBackend | None = None,
    pdf_renderer=render_longitudinal_report_pdf,
) -> GeneratedReportResponse:
    """Authorize first, aggregate verified measurements, render PDF safely, and store privately."""
    purpose = request.purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE
    title = (request.title.strip() if request.title else "") or DEFAULT_REPORT_TITLE
    category_slug = (
        request.category_slug.strip().lower()
        if request.category_slug and request.category_slug.strip()
        else None
    )

    # Authorization + verified data retrieval happens cleanly inside analytics service.
    overview = get_patient_analytics_overview(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        category_slug=category_slug,
        start_date=request.start_date,
        end_date=request.end_date,
        purpose=purpose,
        ip_address_hash=ip_address_hash,
        settings=settings,
    )

    patient = PatientRepository(db).get_active_by_id(overview.patient_id)
    if patient is None:
        raise AppError(
            "Patient profile was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="patient_not_found",
        )

    organization_name: str | None = None
    actor_role = current_user.role.value
    if overview.scope_organization_id is not None:
        org_repo = OrganizationRepository(db)
        org = org_repo.get_by_id(overview.scope_organization_id)
        if org is not None:
            organization_name = org.name
        membership = org_repo.get_membership(current_user.id, overview.scope_organization_id)
        if membership is not None:
            actor_role = membership.role.value

    generated_at = datetime.now(UTC)
    report_uuid = uuid.uuid4()
    report_identifier = f"LS-RPT-{generated_at:%Y%m%d}-{report_uuid.hex[:8].upper()}"
    filename = f"labsense_longitudinal_report_{report_identifier.lower()}.pdf"

    patient_summary = {
        "patient_id": str(patient.id),
        "full_name": patient.full_name,
        "mrn": patient.mrn,
        "date_of_birth": patient.date_of_birth,
        "sex": patient.sex,
    }
    requested_by_label = current_user.full_name or "Authorized User"

    try:
        pdf_bytes = pdf_renderer(
            report_identifier=report_identifier,
            title=title,
            generated_at=generated_at,
            requested_by_label=requested_by_label,
            requested_by_role=actor_role,
            patient_summary=patient_summary,
            organization_name=organization_name,
            start_date=request.start_date,
            end_date=request.end_date,
            category_slug=category_slug,
            overview=overview,
        )
        if not pdf_bytes or not pdf_bytes.startswith(b"%PDF-"):
            raise ValueError("Generated output did not produce valid PDF bytes.")
    except AppError:
        AuditRepository(db).record(
            actor_user_id=current_user.id,
            organization_id=overview.scope_organization_id,
            actor_role=actor_role,
            action="report_generation_failed",
            resource_type="patient",
            resource_id=str(patient.id),
            outcome="failed",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "pdf_render_app_error"},
        )
        db.commit()
        raise
    except Exception as exc:
        logger.error(
            "Longitudinal PDF rendering failed",
            extra={
                "extra_data": {
                    "patient_id": str(patient.id),
                    "organization_id": (
                        str(overview.scope_organization_id)
                        if overview.scope_organization_id
                        else None
                    ),
                    "error_type": type(exc).__name__,
                }
            },
        )
        AuditRepository(db).record(
            actor_user_id=current_user.id,
            organization_id=overview.scope_organization_id,
            actor_role=actor_role,
            action="report_generation_failed",
            resource_type="patient",
            resource_id=str(patient.id),
            outcome="failed",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "pdf_render_failed", "error_type": type(exc).__name__},
        )
        db.commit()
        raise AppError(
            "Unable to generate longitudinal laboratory PDF report.",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            error_code="report_pdf_generation_failed",
        ) from exc

    storage = storage_backend or get_document_storage(settings)
    stored_obj = storage.put_bytes(
        organization_id=overview.scope_organization_id,
        patient_id=patient.id,
        document_id=report_uuid,
        extension=".pdf",
        data=pdf_bytes,
    )

    summary_json: dict[str, object] = {
        "categories_included": [c.name for c in overview.categories],
        "biomarkers_included": [s.canonical_code or s.canonical_name for s in overview.series],
        "empty_measurements": overview.total_verified_results == 0,
        "verified_results_only": True,
    }

    report = GeneratedReport(
        id=report_uuid,
        report_identifier=report_identifier,
        patient_id=patient.id,
        organization_id=overview.scope_organization_id,
        requested_by_user_id=current_user.id,
        requested_by_role=actor_role,
        scope_mode=overview.scope_mode,
        purpose=purpose,
        title=title,
        category_slug=category_slug,
        start_date=request.start_date,
        end_date=request.end_date,
        measurement_count=overview.total_verified_results,
        biomarker_count=overview.canonical_biomarker_count,
        unmapped_result_count=overview.unmapped_result_count,
        flag_count=len(overview.flags),
        summary_json=summary_json,
        filename=filename,
        mime_type="application/pdf",
        file_size_bytes=stored_obj.size_bytes,
        sha256_checksum=stored_obj.sha256_checksum,
        storage_provider=stored_obj.storage_provider,
        object_storage_bucket=stored_obj.bucket,
        object_storage_key=stored_obj.object_key,
        generated_at=generated_at,
    )

    try:
        db.add(report)
        db.flush()
        AuditRepository(db).record(
            actor_user_id=current_user.id,
            organization_id=overview.scope_organization_id,
            actor_role=actor_role,
            action="report_generated",
            resource_type="generated_report",
            resource_id=str(report.id),
            outcome="success",
            ip_address_hash=ip_address_hash,
            metadata_json={
                "report_identifier": report_identifier,
                "patient_id": str(patient.id),
                "scope_mode": overview.scope_mode,
                "purpose": purpose,
                "measurement_count": overview.total_verified_results,
                "biomarker_count": overview.canonical_biomarker_count,
                "flag_count": len(overview.flags),
            },
        )
        db.commit()
        db.refresh(report)
    except Exception as exc:
        db.rollback()
        try:
            storage.delete_object(object_key=stored_obj.object_key)
        except Exception:
            pass
        logger.error(
            "Report metadata persistence failed; private artifact cleaned up",
            extra={
                "extra_data": {
                    "report_identifier": report_identifier,
                    "error_type": type(exc).__name__,
                }
            },
        )
        AuditRepository(db).record(
            actor_user_id=current_user.id,
            organization_id=overview.scope_organization_id,
            actor_role=actor_role,
            action="report_generation_failed",
            resource_type="patient",
            resource_id=str(patient.id),
            outcome="failed",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "persistence_failed", "error_type": type(exc).__name__},
        )
        db.commit()
        raise AppError(
            "Failed to finalize longitudinal report record.",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            error_code="report_persistence_failed",
        ) from exc

    return GeneratedReportResponse.model_validate(report)


def list_generated_reports_for_patient(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    offset: int = 0,
    limit: int = 20,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
) -> GeneratedReportListResponse:
    """List authorized generated report history for a patient within caller scope."""
    patient, scope_org_id, _scope_mode = _authorize_analytics_scope(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        operation="report.list",
        purpose=purpose,
        ip_address_hash=ip_address_hash,
    )
    items, total = GeneratedReportRepository(db).list_for_patient(
        patient_id=patient.id,
        organization_id=scope_org_id,
        offset=offset,
        limit=limit,
    )
    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=scope_org_id,
        actor_role=current_user.role.value,
        action="report_viewed",
        resource_type="patient",
        resource_id=str(patient.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"mode": "list", "count": len(items)},
    )
    db.commit()
    return GeneratedReportListResponse(
        items=[GeneratedReportResponse.model_validate(r) for r in items],
        total=total,
        offset=offset,
        limit=limit,
    )


def _authorize_existing_report_access(
    db: Session,
    *,
    current_user: User,
    report_id: uuid.UUID,
    organization_id_header: uuid.UUID | None,
    operation: str,
    ip_address_hash: str | None = None,
) -> tuple[GeneratedReport, str, uuid.UUID | None, uuid.UUID | None]:
    """Independently authorize access/download against current consent, org, and role state."""
    report = GeneratedReportRepository(db).get_by_id(report_id)
    if report is None:
        _record_report_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=organization_id_header,
            resource_type="generated_report",
            resource_id=str(report_id),
            operation=operation,
            reason="report_not_found",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "You are not authorized to access this generated report.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="report_access_denied",
        )

    if current_user.role == UserRole.PATIENT:
        own_patient = PatientRepository(db).get_by_user_id(current_user.id)
        if (
            own_patient is None
            or own_patient.id != report.patient_id
            or (
                organization_id_header is not None
                and organization_id_header != report.organization_id
            )
        ):
            _record_report_access_denied(
                db,
                actor_user_id=current_user.id,
                actor_role=current_user.role.value,
                organization_id=organization_id_header,
                resource_type="generated_report",
                resource_id=str(report.id),
                operation=operation,
                reason="patient_ownership_mismatch",
                ip_address_hash=ip_address_hash,
            )
            raise AppError(
                "You are not authorized to access this generated report.",
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="report_access_denied",
            )
        return report, current_user.role.value, report.organization_id, None

    if report.organization_id is None:
        _record_report_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=organization_id_header,
            resource_type="generated_report",
            resource_id=str(report.id),
            operation=operation,
            reason="patient_multi_lab_report_org_forbidden",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Organization staff cannot access a patient-owned multi-laboratory report.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="report_access_denied",
        )

    if organization_id_header is not None and organization_id_header != report.organization_id:
        _record_report_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=organization_id_header,
            resource_type="generated_report",
            resource_id=str(report.id),
            operation=operation,
            reason="header_organization_mismatch",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Cross-organization access is prohibited.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="cross_tenant_access_denied",
        )

    try:
        authorized = authorize_patient_clinical_access(
            db,
            current_user=current_user,
            organization_id=report.organization_id,
            patient_id=report.patient_id,
            required_org_roles=ANALYTICS_CLINICAL_ROLES,
            purpose=report.purpose,
            operation=operation,
            ip_address_hash=ip_address_hash,
        )
    except AppError as exc:
        _record_report_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=report.organization_id,
            resource_type="generated_report",
            resource_id=str(report.id),
            operation=operation,
            reason=exc.error_code,
            ip_address_hash=ip_address_hash,
        )
        raise

    return (
        report,
        authorized.org_context.membership.role.value,
        authorized.org_context.organization.id,
        authorized.consent.id,
    )


def get_generated_report_metadata(
    db: Session,
    *,
    current_user: User,
    report_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    ip_address_hash: str | None = None,
) -> GeneratedReportResponse:
    """Return authorized metadata for a single generated report and audit view."""
    report, actor_role, org_id, consent_id = _authorize_existing_report_access(
        db,
        current_user=current_user,
        report_id=report_id,
        organization_id_header=organization_id_header,
        operation="report.view",
        ip_address_hash=ip_address_hash,
    )
    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_id,
        actor_role=actor_role,
        action="report_viewed",
        resource_type="generated_report",
        resource_id=str(report.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "mode": "metadata",
            "report_identifier": report.report_identifier,
            "patient_id": str(report.patient_id),
            **({"consent_id": str(consent_id)} if consent_id else {}),
        },
    )
    db.commit()
    return GeneratedReportResponse.model_validate(report)


def prepare_generated_report_download(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    report_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    ip_address_hash: str | None = None,
    storage_backend: DocumentStorageBackend | None = None,
) -> tuple[GeneratedReport, Iterator[bytes]]:
    """Independently authorize, open private PDF stream, and record report_downloaded audit."""
    report, actor_role, org_id, consent_id = _authorize_existing_report_access(
        db,
        current_user=current_user,
        report_id=report_id,
        organization_id_header=organization_id_header,
        operation="report.download",
        ip_address_hash=ip_address_hash,
    )

    storage = storage_backend or get_document_storage(settings)
    try:
        stream = storage.open_stream(object_key=report.object_storage_key)
    except AppError as exc:
        logger.error(
            "Authorized generated report download failed at storage layer",
            extra={
                "extra_data": {
                    "report_id": str(report.id),
                    "organization_id": str(org_id) if org_id else None,
                    "error_code": exc.error_code,
                }
            },
        )
        AuditRepository(db).record(
            actor_user_id=current_user.id,
            organization_id=org_id,
            actor_role=actor_role,
            action="report_downloaded",
            resource_type="generated_report",
            resource_id=str(report.id),
            outcome="failed",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": exc.error_code},
        )
        db.commit()
        raise

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_id,
        actor_role=actor_role,
        action="report_downloaded",
        resource_type="generated_report",
        resource_id=str(report.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "report_identifier": report.report_identifier,
            "patient_id": str(report.patient_id),
            "sha256_checksum": report.sha256_checksum,
            **({"consent_id": str(consent_id)} if consent_id else {}),
        },
    )
    db.commit()
    return report, stream
