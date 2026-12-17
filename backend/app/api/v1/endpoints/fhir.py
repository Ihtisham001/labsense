"""Tenant- and consent-enforced HL7 FHIR R4 interoperability endpoints."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api.deps import (
    get_app_settings,
    get_current_user,
    get_db_session,
    get_optional_organization_id,
    get_request_ip_hash,
)
from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.rate_limit import enforce_fhir_export_rate_limit
from app.fhir.constants import FHIR_MIME_TYPE
from app.models.user import User
from app.repositories.patient_repository import PatientRepository
from app.schemas.fhir import (
    FhirCapabilitiesResponse,
    FhirExportEnvelopeResponse,
    FhirExportHistoryResponse,
    FhirValidateRequest,
    FhirValidationResponse,
)
from app.services.analytics_service import DEFAULT_ANALYTICS_PURPOSE
from app.services.fhir_service import (
    export_consent_resource,
    export_diagnostic_report_resource,
    export_document_reference_resource,
    export_observation_resource,
    export_organization_resource,
    export_patient_fhir_bundle,
    export_patient_resource,
    export_report_fhir_bundle,
    get_fhir_capabilities,
    list_patient_fhir_exports,
    validate_fhir_resource_request,
)

router = APIRouter(prefix="/fhir", tags=["fhir-interoperability"])


def _resolve_self_patient_id(db: Session, current_user: User) -> uuid.UUID:
    patient = PatientRepository(db).get_by_user_id(current_user.id)
    if patient is None:
        raise AppError(
            "No active patient profile is linked to this account.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="patient_profile_not_found",
        )
    return patient.id


def _clean_purpose(raw: str) -> str:
    return raw.strip().lower() or DEFAULT_ANALYTICS_PURPOSE


@router.get(
    "/capabilities",
    response_model=FhirCapabilitiesResponse,
    summary="Inspect supported HL7 FHIR R4 (4.0.1) resources, terminology rules, and scope",
)
def fhir_capabilities_endpoint(
    current_user: User = Depends(get_current_user),
) -> FhirCapabilitiesResponse:
    """Return HL7 FHIR R4 capability metadata for authenticated users."""
    _ = current_user
    return get_fhir_capabilities()


@router.post(
    "/validate",
    response_model=FhirValidationResponse,
    summary="Validate a FHIR R4 resource or Bundle locally without logging PHI",
)
def validate_fhir_payload_endpoint(
    request: Request,
    payload: FhirValidateRequest = Body(...),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> FhirValidationResponse:
    """Validate an R4 resource/Bundle structure, references, and terminology mappings."""
    enforce_fhir_export_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
    )
    return validate_fhir_resource_request(
        db,
        current_user=current_user,
        request=payload,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/organizations/{organization_id}",
    summary="Export an authorized Organization as a FHIR R4 Organization resource",
)
def export_fhir_organization_endpoint(
    organization_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> dict[str, Any]:
    """Export active organization metadata as HL7 FHIR R4 Organization."""
    enforce_fhir_export_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
    )
    return export_organization_resource(
        db,
        current_user=current_user,
        organization_id=organization_id,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/me/bundle",
    response_model=FhirExportEnvelopeResponse,
    summary="Export signed-in patient longitudinal record as a validated FHIR R4 Bundle",
)
def export_my_fhir_bundle_endpoint(
    request: Request,
    bundle_type: str = Query(default="collection", max_length=24),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    include_documents: bool = Query(default=True),
    include_consents: bool = Query(default=True),
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> FhirExportEnvelopeResponse:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    own_patient_id = _resolve_self_patient_id(db, current_user)
    return export_patient_fhir_bundle(
        db,
        current_user=current_user,
        patient_id=own_patient_id,
        bundle_type=bundle_type,
        start_date=start_date,
        end_date=end_date,
        include_documents=include_documents,
        include_consents=include_consents,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/{patient_id}/bundle",
    response_model=FhirExportEnvelopeResponse,
    summary="Export an authorized patient record as a validated HL7 FHIR R4 Bundle",
)
def export_patient_fhir_bundle_endpoint(
    patient_id: uuid.UUID,
    request: Request,
    bundle_type: str = Query(default="collection", max_length=24),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    include_documents: bool = Query(default=True),
    include_consents: bool = Query(default=True),
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> FhirExportEnvelopeResponse:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    return export_patient_fhir_bundle(
        db,
        current_user=current_user,
        patient_id=patient_id,
        bundle_type=bundle_type,
        start_date=start_date,
        end_date=end_date,
        include_documents=include_documents,
        include_consents=include_consents,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/me/bundle/download",
    summary="Download signed-in patient FHIR R4 Bundle as application/fhir+json",
)
def download_my_fhir_bundle_endpoint(
    request: Request,
    bundle_type: str = Query(default="collection", max_length=24),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    include_documents: bool = Query(default=True),
    include_consents: bool = Query(default=True),
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> Response:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    own_patient_id = _resolve_self_patient_id(db, current_user)
    envelope = export_patient_fhir_bundle(
        db,
        current_user=current_user,
        patient_id=own_patient_id,
        bundle_type=bundle_type,
        start_date=start_date,
        end_date=end_date,
        include_documents=include_documents,
        include_consents=include_consents,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_hash,
    )
    return JSONResponse(
        content=envelope.fhir_payload,
        media_type=FHIR_MIME_TYPE,
        headers={
            "Content-Disposition": (
                f'attachment; filename="labsense-fhir-bundle-{own_patient_id}.fhir.json"'
            )
        },
    )


@router.get(
    "/patients/{patient_id}/bundle/download",
    summary="Download authorized patient FHIR R4 Bundle as application/fhir+json",
)
def download_patient_fhir_bundle_endpoint(
    patient_id: uuid.UUID,
    request: Request,
    bundle_type: str = Query(default="collection", max_length=24),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    include_documents: bool = Query(default=True),
    include_consents: bool = Query(default=True),
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> Response:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    envelope = export_patient_fhir_bundle(
        db,
        current_user=current_user,
        patient_id=patient_id,
        bundle_type=bundle_type,
        start_date=start_date,
        end_date=end_date,
        include_documents=include_documents,
        include_consents=include_consents,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_hash,
    )
    return JSONResponse(
        content=envelope.fhir_payload,
        media_type=FHIR_MIME_TYPE,
        headers={
            "Content-Disposition": (
                f'attachment; filename="labsense-fhir-bundle-{patient_id}.fhir.json"'
            )
        },
    )


@router.get(
    "/patients/me/exports",
    response_model=FhirExportHistoryResponse,
    summary="List FHIR export history metadata for the signed-in patient",
)
def list_my_fhir_exports_endpoint(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> FhirExportHistoryResponse:
    own_patient_id = _resolve_self_patient_id(db, current_user)
    return list_patient_fhir_exports(
        db,
        current_user=current_user,
        patient_id=own_patient_id,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        offset=offset,
        limit=limit,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/{patient_id}/exports",
    response_model=FhirExportHistoryResponse,
    summary="List tenant-scoped FHIR export history metadata for an authorized patient",
)
def list_patient_fhir_exports_endpoint(
    patient_id: uuid.UUID,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> FhirExportHistoryResponse:
    return list_patient_fhir_exports(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        offset=offset,
        limit=limit,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/me/patient",
    response_model=FhirExportEnvelopeResponse,
    summary="Export signed-in patient demographics as a FHIR R4 Patient resource",
)
def export_my_fhir_patient_endpoint(
    request: Request,
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> FhirExportEnvelopeResponse:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    own_patient_id = _resolve_self_patient_id(db, current_user)
    return export_patient_resource(
        db,
        current_user=current_user,
        patient_id=own_patient_id,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/{patient_id}/patient",
    response_model=FhirExportEnvelopeResponse,
    summary="Export an authorized Patient resource as HL7 FHIR R4 Patient",
)
def export_fhir_patient_endpoint(
    patient_id: uuid.UUID,
    request: Request,
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> FhirExportEnvelopeResponse:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    return export_patient_resource(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_address_hash,
    )


@router.get(
    "/patients/me/reports/{report_id}",
    response_model=FhirExportEnvelopeResponse,
    summary="Export signed-in patient's laboratory report as a FHIR R4 DiagnosticReport",
)
def export_my_fhir_diagnostic_report_endpoint(
    report_id: uuid.UUID,
    request: Request,
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> FhirExportEnvelopeResponse:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    own_patient_id = _resolve_self_patient_id(db, current_user)
    return export_diagnostic_report_resource(
        db,
        current_user=current_user,
        patient_id=own_patient_id,
        report_id=report_id,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/{patient_id}/reports/{report_id}",
    response_model=FhirExportEnvelopeResponse,
    summary="Export an authorized laboratory report as a FHIR R4 DiagnosticReport",
)
def export_fhir_diagnostic_report_endpoint(
    patient_id: uuid.UUID,
    report_id: uuid.UUID,
    request: Request,
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> FhirExportEnvelopeResponse:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    return export_diagnostic_report_resource(
        db,
        current_user=current_user,
        patient_id=patient_id,
        report_id=report_id,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/me/reports/{report_id}/bundle",
    response_model=FhirExportEnvelopeResponse,
    summary="Export one report for signed-in patient as a self-contained FHIR R4 Bundle",
)
def export_my_fhir_report_bundle_endpoint(
    report_id: uuid.UUID,
    request: Request,
    bundle_type: str = Query(default="collection", max_length=24),
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> FhirExportEnvelopeResponse:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    own_patient_id = _resolve_self_patient_id(db, current_user)
    return export_report_fhir_bundle(
        db,
        current_user=current_user,
        patient_id=own_patient_id,
        report_id=report_id,
        bundle_type=bundle_type,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/{patient_id}/reports/{report_id}/bundle",
    response_model=FhirExportEnvelopeResponse,
    summary="Export one laboratory report as a self-contained FHIR R4 Bundle",
)
def export_fhir_report_bundle_endpoint(
    patient_id: uuid.UUID,
    report_id: uuid.UUID,
    request: Request,
    bundle_type: str = Query(default="collection", max_length=24),
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> FhirExportEnvelopeResponse:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    return export_report_fhir_bundle(
        db,
        current_user=current_user,
        patient_id=patient_id,
        report_id=report_id,
        bundle_type=bundle_type,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/me/observations/{result_id}",
    response_model=FhirExportEnvelopeResponse,
    summary="Export one verified result for signed-in patient as a FHIR R4 Observation",
)
def export_my_fhir_observation_endpoint(
    result_id: uuid.UUID,
    request: Request,
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> FhirExportEnvelopeResponse:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    own_patient_id = _resolve_self_patient_id(db, current_user)
    return export_observation_resource(
        db,
        current_user=current_user,
        patient_id=own_patient_id,
        result_id=result_id,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/{patient_id}/observations/{result_id}",
    response_model=FhirExportEnvelopeResponse,
    summary="Export one verified TestResult as a FHIR R4 Observation",
)
def export_fhir_observation_endpoint(
    patient_id: uuid.UUID,
    result_id: uuid.UUID,
    request: Request,
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> FhirExportEnvelopeResponse:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    return export_observation_resource(
        db,
        current_user=current_user,
        patient_id=patient_id,
        result_id=result_id,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/me/documents/{document_id}",
    response_model=FhirExportEnvelopeResponse,
    summary="Export signed-in patient's medical document as a FHIR R4 DocumentReference",
)
def export_my_fhir_document_endpoint(
    document_id: uuid.UUID,
    request: Request,
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> FhirExportEnvelopeResponse:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    own_patient_id = _resolve_self_patient_id(db, current_user)
    return export_document_reference_resource(
        db,
        current_user=current_user,
        patient_id=own_patient_id,
        document_id=document_id,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/{patient_id}/documents/{document_id}",
    response_model=FhirExportEnvelopeResponse,
    summary="Export an active MedicalDocument as a FHIR R4 DocumentReference",
)
def export_fhir_document_endpoint(
    patient_id: uuid.UUID,
    document_id: uuid.UUID,
    request: Request,
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> FhirExportEnvelopeResponse:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    return export_document_reference_resource(
        db,
        current_user=current_user,
        patient_id=patient_id,
        document_id=document_id,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_address_hash,
    )


@router.get(
    "/patients/me/consents/{consent_id}",
    response_model=FhirExportEnvelopeResponse,
    summary="Export signed-in patient consent record as a FHIR R4 Consent",
)
def export_my_fhir_consent_endpoint(
    consent_id: uuid.UUID,
    request: Request,
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> FhirExportEnvelopeResponse:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    own_patient_id = _resolve_self_patient_id(db, current_user)
    return export_consent_resource(
        db,
        current_user=current_user,
        patient_id=own_patient_id,
        consent_id=consent_id,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/{patient_id}/consents/{consent_id}",
    response_model=FhirExportEnvelopeResponse,
    summary="Export an authorized PatientConsent record as a FHIR R4 Consent",
)
def export_fhir_consent_endpoint(
    patient_id: uuid.UUID,
    consent_id: uuid.UUID,
    request: Request,
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> FhirExportEnvelopeResponse:
    enforce_fhir_export_rate_limit(
        request=request, settings=settings, actor_user_id=str(current_user.id)
    )
    return export_consent_resource(
        db,
        current_user=current_user,
        patient_id=patient_id,
        consent_id=consent_id,
        organization_id_header=organization_id_header,
        purpose=_clean_purpose(purpose),
        ip_address_hash=ip_hash,
    )
