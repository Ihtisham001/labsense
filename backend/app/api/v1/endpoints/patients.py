"""Authenticated patient profile and consent-enforced clinical profile endpoints."""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import (
    get_current_user,
    get_db_session,
    get_optional_organization_id,
    get_request_ip_hash,
)
from app.models.user import User
from app.schemas.patient import (
    AuthorizedPatientProfileResponse,
    PatientProfileMeResponse,
    PatientProfileUpdateRequest,
)
from app.services.patient_service import (
    get_my_patient_profile,
    get_patient_profile_by_id,
    update_my_patient_profile,
)

router = APIRouter(prefix="/patients", tags=["Patient Profiles"])


@router.get(
    "/me",
    response_model=PatientProfileMeResponse,
    summary="Get the authenticated patient's own profile",
)
def read_my_patient_profile(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> PatientProfileMeResponse:
    """Return full profile metadata for the authenticated owning patient."""
    return get_my_patient_profile(db, current_user=current_user, ip_address_hash=ip_hash)


@router.put(
    "/me",
    response_model=PatientProfileMeResponse,
    summary="Update the authenticated patient's own profile",
)
def update_my_profile(
    payload: PatientProfileUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> PatientProfileMeResponse:
    """Update demographic and contact fields owned by the authenticated patient."""
    return update_my_patient_profile(
        db,
        current_user=current_user,
        request=payload,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/{patient_id}",
    response_model=AuthorizedPatientProfileResponse,
    summary="Retrieve a patient profile when authorized by ownership or org consent",
)
def read_authorized_patient_profile(
    patient_id: uuid.UUID,
    purpose: str = Query(default="clinical_review", min_length=2, max_length=100),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> AuthorizedPatientProfileResponse:
    """Enforce ownership or full tenant + org role + link + consent checks."""
    return get_patient_profile_by_id(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        purpose=purpose,
        ip_address_hash=ip_hash,
    )
