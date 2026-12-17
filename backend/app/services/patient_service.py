"""Patient profile retrieval and consent-enforced access services."""

import uuid

from fastapi import status
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.models.organization import OrganizationRole
from app.models.user import User, UserRole
from app.repositories.audit_repository import AuditRepository
from app.repositories.patient_repository import PatientRepository
from app.schemas.patient import (
    AuthorizedPatientProfileResponse,
    PatientProfileMeResponse,
    PatientProfileUpdateRequest,
)
from app.services.authorization_service import authorize_patient_clinical_access


def get_my_patient_profile(
    db: Session,
    *,
    current_user: User,
    ip_address_hash: str | None = None,
) -> PatientProfileMeResponse:
    """Return the authenticated patient's own profile (creating once if PATIENT lacks one)."""
    patient_repo = PatientRepository(db)
    patient = patient_repo.get_by_user_id(current_user.id)

    if patient is None:
        if current_user.role != UserRole.PATIENT:
            raise AppError(
                "No patient profile is associated with this account.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="patient_profile_not_found",
            )
        patient = patient_repo.create_for_user(
            user_id=current_user.id,
            full_name=current_user.full_name,
            email=current_user.email,
            is_synthetic=True,
        )
        AuditRepository(db).record(
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            action="patient.profile_created",
            resource_type="patient",
            resource_id=str(patient.id),
            outcome="success",
            ip_address_hash=ip_address_hash,
        )
        db.commit()
        db.refresh(patient)

    return PatientProfileMeResponse.model_validate(patient)


def update_my_patient_profile(
    db: Session,
    *,
    current_user: User,
    request: PatientProfileUpdateRequest,
    ip_address_hash: str | None = None,
) -> PatientProfileMeResponse:
    """Update only the authenticated owning patient's profile fields."""
    patient_repo = PatientRepository(db)
    patient = patient_repo.get_by_user_id(current_user.id)
    if patient is None:
        if current_user.role != UserRole.PATIENT:
            raise AppError(
                "Only the owning patient account may update a personal profile.",
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="patient_profile_forbidden",
            )
        patient = patient_repo.create_for_user(
            user_id=current_user.id,
            full_name=current_user.full_name,
            email=current_user.email,
            is_synthetic=True,
        )

    updates = request.model_dump(exclude_unset=True)
    changed_fields: list[str] = []
    for field_name, new_value in updates.items():
        if getattr(patient, field_name) != new_value:
            setattr(patient, field_name, new_value)
            changed_fields.append(field_name)

    if "phone_number" in changed_fields:
        # Self-entered phone numbers are never treated as verified identity.
        patient.phone_verified = False
        patient.phone_verified_at = None

    if "gender" in updates:
        patient.sex = updates["gender"]

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        action="patient.profile_updated",
        resource_type="patient",
        resource_id=str(patient.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"updated_fields": sorted(changed_fields)},
    )
    db.commit()
    db.refresh(patient)
    return PatientProfileMeResponse.model_validate(patient)


def get_patient_profile_by_id(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    organization_id_header: uuid.UUID | None,
    purpose: str = "clinical_review",
    ip_address_hash: str | None = None,
) -> AuthorizedPatientProfileResponse:
    """Return a patient profile to the owning patient or a consent-authorized org member."""
    patient_repo = PatientRepository(db)
    own_patient = patient_repo.get_active_by_id(patient_id)
    if (
        own_patient is not None
        and own_patient.user_id is not None
        and own_patient.user_id == current_user.id
    ):
        return AuthorizedPatientProfileResponse(
            id=own_patient.id,
            full_name=own_patient.full_name,
            date_of_birth=own_patient.date_of_birth,
            gender=own_patient.gender or own_patient.sex,
            phone_number=own_patient.phone_number,
            phone_verified=bool(own_patient.phone_verified),
            email=own_patient.email,
            blood_group=own_patient.blood_group,
            address=own_patient.address,
            city=own_patient.city,
            state=own_patient.state,
            postal_code=own_patient.postal_code,
            country=own_patient.country,
            emergency_contact_name=own_patient.emergency_contact_name,
            emergency_contact_phone=own_patient.emergency_contact_phone,
            is_synthetic=own_patient.is_synthetic,
            created_at=own_patient.created_at,
            updated_at=own_patient.updated_at,
        )

    authorized = authorize_patient_clinical_access(
        db,
        current_user=current_user,
        organization_id=organization_id_header,
        patient_id=patient_id,
        required_org_roles={
            OrganizationRole.ORG_ADMIN,
            OrganizationRole.DOCTOR,
            OrganizationRole.LABORATORY_STAFF,
        },
        purpose=purpose,
        operation="patient.profile.read",
        ip_address_hash=ip_address_hash,
    )
    p = authorized.patient
    return AuthorizedPatientProfileResponse(
        id=p.id,
        organization_id=authorized.org_context.organization.id,
        external_patient_reference=authorized.patient_link.external_patient_reference,
        consent_id=authorized.consent.id,
        consent_purpose=authorized.consent.purpose,
        full_name=p.full_name,
        date_of_birth=p.date_of_birth,
        gender=p.gender or p.sex,
        phone_number=p.phone_number,
        phone_verified=bool(p.phone_verified),
        email=p.email,
        blood_group=p.blood_group,
        address=p.address,
        city=p.city,
        state=p.state,
        postal_code=p.postal_code,
        country=p.country,
        emergency_contact_name=p.emergency_contact_name,
        emergency_contact_phone=p.emergency_contact_phone,
        is_synthetic=p.is_synthetic,
        created_at=p.created_at,
        updated_at=p.updated_at,
    )
