"""Patient consent grant, inspection, and revocation endpoints."""

import uuid

from fastapi import APIRouter, Body, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_current_user,
    get_db_session,
    get_optional_organization_id,
    get_request_ip_hash,
)
from app.models.user import User
from app.schemas.consent import ConsentGrantRequest, ConsentResponse, ConsentRevokeRequest
from app.services.consent_service import (
    grant_patient_consent,
    list_patient_consents,
    revoke_patient_consent,
)

router = APIRouter(tags=["Patient Consents"])


@router.post(
    "/patients/{patient_id}/consents",
    response_model=ConsentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Grant explicit patient consent for an organization and purpose",
)
def grant_consent_endpoint(
    patient_id: uuid.UUID,
    payload: ConsentGrantRequest,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> ConsentResponse:
    """Record explicit consent; requires owning patient or authorized org member."""
    return grant_patient_consent(
        db,
        current_user=current_user,
        patient_id=patient_id,
        request=payload,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/{patient_id}/consents",
    response_model=list[ConsentResponse],
    summary="View patient consent status scoped to owning patient or active organization",
)
def list_consents_endpoint(
    patient_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> list[ConsentResponse]:
    """List consents scoped strictly to the authorized tenant or owning patient."""
    return list_patient_consents(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/consents/{consent_id}/revoke",
    response_model=ConsentResponse,
    summary="Revoke an active patient consent immediately",
)
def revoke_consent_endpoint(
    consent_id: uuid.UUID,
    payload: ConsentRevokeRequest = Body(default_factory=ConsentRevokeRequest),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> ConsentResponse:
    """Revoke consent and block subsequent organization access for that purpose."""
    return revoke_patient_consent(
        db,
        current_user=current_user,
        consent_id=consent_id,
        request=payload,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )
