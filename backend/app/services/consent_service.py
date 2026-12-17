"""Patient consent grant, listing, expiration sync, and revocation services."""

import uuid
from datetime import UTC, datetime

from fastapi import status
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.core.logging import _redact_mapping
from app.models.consent import ConsentStatus
from app.models.organization import (
    MembershipStatus,
    OrganizationRole,
    OrganizationStatus,
    PatientOrganizationStatus,
)
from app.models.user import User
from app.repositories.audit_repository import AuditRepository
from app.repositories.consent_repository import ConsentRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.patient_repository import PatientRepository
from app.schemas.consent import ConsentGrantRequest, ConsentResponse, ConsentRevokeRequest
from app.services.authorization_service import (
    ensure_utc,
    synchronize_consent_expiration,
    verify_organization_access,
)

CLINICAL_CONSENT_VIEW_ROLES = {
    OrganizationRole.ORG_ADMIN,
    OrganizationRole.DOCTOR,
    OrganizationRole.LABORATORY_STAFF,
}


def grant_patient_consent(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    request: ConsentGrantRequest,
    organization_id_header: uuid.UUID | None,
    ip_address_hash: str | None = None,
) -> ConsentResponse:
    """Record explicit consent; strictly requires the authenticated owning patient."""
    patient_repo = PatientRepository(db)
    org_repo = OrganizationRepository(db)
    audit_repo = AuditRepository(db)

    patient = patient_repo.get_active_by_id(patient_id)
    is_owning_patient = (
        patient is not None
        and patient.user_id is not None
        and patient.user_id == current_user.id
    )
    if not is_owning_patient:
        # Representative delegation is not yet implemented; fail closed without leaking existence.
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=organization_id_header or request.organization_id,
            actor_role=current_user.role.value,
            action="authz.consent_access_denied",
            resource_type="patient_consent",
            resource_id=str(patient_id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "patient_identity_or_representative_required"},
        )
        db.commit()
        raise AppError(
            "Only the authenticated patient may grant consent; "
            "representative delegation is not supported.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="consent_authorization_denied",
        )

    assert patient is not None
    if organization_id_header is not None and organization_id_header != request.organization_id:
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=organization_id_header,
            actor_role=current_user.role.value,
            action="authz.consent_access_denied",
            resource_type="patient_consent",
            resource_id=str(patient.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "organization_header_mismatch"},
        )
        db.commit()
        raise AppError(
            "Organization context does not match consent organization_id.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="organization_context_mismatch",
        )

    org = org_repo.get_by_id(request.organization_id)
    patient_link = patient_repo.get_org_link(patient.id, request.organization_id)
    if (
        org is None
        or org.status != OrganizationStatus.ACTIVE
        or patient_link is None
        or patient_link.status != PatientOrganizationStatus.ACTIVE
    ):
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=request.organization_id,
            actor_role=current_user.role.value,
            action="authz.consent_access_denied",
            resource_type="patient_consent",
            resource_id=str(patient.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "patient_not_linked_to_active_organization"},
        )
        db.commit()
        raise AppError(
            "Patient must have an active relationship with an active organization.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="patient_not_in_organization",
        )

    if request.granted_to_user_id is not None:
        grantee_membership = org_repo.get_membership(
            request.granted_to_user_id, request.organization_id
        )
        if grantee_membership is None or grantee_membership.status != MembershipStatus.ACTIVE:
            raise AppError(
                "Specified practitioner does not hold active membership in the organization.",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="invalid_consent_grantee",
            )

    now = datetime.now(UTC)
    if request.expires_at is not None and ensure_utc(request.expires_at) <= now:
        raise AppError(
            "Consent expiration timestamp must be in the future.",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            error_code="invalid_consent_expiration",
        )

    sanitized_client_meta = (
        _redact_mapping(request.audit_metadata) if request.audit_metadata else {}
    )
    verified_metadata = {
        **sanitized_client_meta,
        "verification_method": "authenticated_patient_session",
        "recorded_by_user_id": str(current_user.id),
    }

    consent = ConsentRepository(db).create_consent(
        patient_id=patient.id,
        organization_id=request.organization_id,
        purpose=request.purpose,
        granted_at=now,
        expires_at=ensure_utc(request.expires_at) if request.expires_at else None,
        policy_version=request.policy_version,
        recorded_by_user_id=current_user.id,
        granted_to_user_id=request.granted_to_user_id,
        audit_metadata=verified_metadata,
    )
    audit_repo.record(
        actor_user_id=current_user.id,
        organization_id=request.organization_id,
        actor_role=current_user.role.value,
        action="consent.granted",
        resource_type="patient_consent",
        resource_id=str(consent.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "patient_id": str(patient.id),
            "purpose": consent.purpose,
            "policy_version": consent.policy_version,
        },
    )
    db.commit()
    db.refresh(consent)
    return ConsentResponse.model_validate(consent)


def list_patient_consents(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    organization_id_header: uuid.UUID | None,
    ip_address_hash: str | None = None,
) -> list[ConsentResponse]:
    """List consents for a patient, scoped to owning patient or active clinical org."""
    patient_repo = PatientRepository(db)
    consent_repo = ConsentRepository(db)
    audit_repo = AuditRepository(db)

    patient = patient_repo.get_active_by_id(patient_id)
    is_owning_patient = (
        patient is not None
        and patient.user_id is not None
        and patient.user_id == current_user.id
    )
    actor_role = current_user.role.value

    if is_owning_patient:
        assert patient is not None
        if organization_id_header is not None:
            consents = consent_repo.list_for_patient_in_organization(
                patient.id, organization_id_header
            )
        else:
            consents = consent_repo.list_for_patient(patient.id)
    else:
        ctx = verify_organization_access(
            db,
            current_user=current_user,
            organization_id=organization_id_header,
            allowed_org_roles=CLINICAL_CONSENT_VIEW_ROLES,
            ip_address_hash=ip_address_hash,
        )
        actor_role = ctx.membership.role.value
        patient_link = (
            patient_repo.get_org_link(patient.id, ctx.organization.id)
            if patient is not None
            else None
        )
        if (
            patient is None
            or patient_link is None
            or patient_link.status != PatientOrganizationStatus.ACTIVE
        ):
            audit_repo.record(
                actor_user_id=current_user.id,
                organization_id=ctx.organization.id,
                actor_role=actor_role,
                action="authz.consent_access_denied",
                resource_type="patient_consent",
                resource_id=str(patient_id),
                outcome="denied",
                ip_address_hash=ip_address_hash,
                metadata_json={"reason": "patient_not_linked_to_organization"},
            )
            db.commit()
            raise AppError(
                "Patient is not associated with the active organization.",
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="patient_not_in_organization",
            )
        consents = consent_repo.list_for_patient_in_organization(patient.id, ctx.organization.id)

    now = datetime.now(UTC)
    expired_any = False
    for consent in consents:
        if synchronize_consent_expiration(
            db,
            consent,
            actor_user_id=current_user.id,
            actor_role=actor_role,
            now=now,
            ip_address_hash=ip_address_hash,
        ):
            expired_any = True

    if expired_any:
        db.commit()
        for consent in consents:
            db.refresh(consent)

    return [ConsentResponse.model_validate(item) for item in consents]


def revoke_patient_consent(
    db: Session,
    *,
    current_user: User,
    consent_id: uuid.UUID,
    request: ConsentRevokeRequest,
    organization_id_header: uuid.UUID | None,
    ip_address_hash: str | None = None,
) -> ConsentResponse:
    """Revoke an active consent; strictly requires the authenticated owning patient."""
    consent_repo = ConsentRepository(db)
    patient_repo = PatientRepository(db)
    audit_repo = AuditRepository(db)
    now = datetime.now(UTC)

    consent = consent_repo.get_by_id(consent_id, for_update=True)
    patient = patient_repo.get_active_by_id(consent.patient_id) if consent is not None else None
    is_owning_patient = (
        consent is not None
        and patient is not None
        and patient.user_id is not None
        and patient.user_id == current_user.id
    )

    if not is_owning_patient or (
        organization_id_header is not None
        and consent is not None
        and consent.organization_id != organization_id_header
    ):
        # Uniform 403 prevents cross-tenant or guessed consent UUID enumeration.
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=organization_id_header,
            actor_role=current_user.role.value,
            action="authz.consent_access_denied",
            resource_type="patient_consent",
            resource_id=str(consent_id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "unauthorized_consent_revocation"},
        )
        db.commit()
        raise AppError(
            "You are not authorized to revoke this consent.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="consent_authorization_denied",
        )

    assert consent is not None
    actor_role = current_user.role.value

    if synchronize_consent_expiration(
        db,
        consent,
        actor_user_id=current_user.id,
        actor_role=actor_role,
        now=now,
        ip_address_hash=ip_address_hash,
    ):
        db.commit()
        raise AppError(
            "Consent has already expired and cannot be revoked.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="consent_already_expired",
        )

    if consent.status == ConsentStatus.REVOKED:
        raise AppError(
            "Consent has already been revoked.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="consent_already_revoked",
        )

    consent.status = ConsentStatus.REVOKED
    consent.revoked_at = now
    consent.revoked_by_user_id = current_user.id
    consent.revocation_reason = request.revocation_reason

    audit_repo.record(
        actor_user_id=current_user.id,
        organization_id=consent.organization_id,
        actor_role=actor_role,
        action="consent.revoked",
        resource_type="patient_consent",
        resource_id=str(consent.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "patient_id": str(consent.patient_id),
            "purpose": consent.purpose,
        },
    )
    db.commit()
    db.refresh(consent)
    return ConsentResponse.model_validate(consent)
