"""Organization, membership, and tenant-scoped patient-link services."""

import uuid

from fastapi import status
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.models.organization import OrganizationRole
from app.models.user import User
from app.repositories.audit_repository import AuditRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.user_repository import UserRepository
from app.schemas.organization import (
    AuthorizedPatientSummaryResponse,
    MembershipUpsertRequest,
    OrganizationCreateRequest,
    OrganizationMembershipResponse,
    OrganizationResponse,
    PatientOrganizationLinkRequest,
    PatientOrganizationResponse,
    UserOrganizationResponse,
)
from app.services.authorization_service import (
    authorize_patient_clinical_access,
    verify_organization_access,
)


def create_organization(
    db: Session,
    *,
    current_user: User,
    request: OrganizationCreateRequest,
    ip_address_hash: str | None = None,
) -> OrganizationResponse:
    """Create a tenant organization and assign the creator as active ORG_ADMIN."""
    org_repo = OrganizationRepository(db)
    audit_repo = AuditRepository(db)

    if (
        request.registration_identifier
        and org_repo.get_by_registration_identifier(request.registration_identifier) is not None
    ):
        raise AppError(
            "An organization with this registration identifier already exists.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="organization_identifier_exists",
        )

    organization = org_repo.create_organization(
        name=request.name,
        organization_type=request.organization_type,
        registration_identifier=request.registration_identifier,
    )
    membership, _ = org_repo.upsert_membership(
        user_id=current_user.id,
        organization_id=organization.id,
        role=OrganizationRole.ORG_ADMIN,
    )

    audit_repo.record(
        actor_user_id=current_user.id,
        organization_id=organization.id,
        actor_role=current_user.role.value,
        action="organization.created",
        resource_type="organization",
        resource_id=str(organization.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"organization_type": organization.organization_type.value},
    )
    audit_repo.record(
        actor_user_id=current_user.id,
        organization_id=organization.id,
        actor_role=current_user.role.value,
        action="organization.membership_changed",
        resource_type="organization_membership",
        resource_id=str(membership.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "target_user_id": str(current_user.id),
            "role": membership.role.value,
            "status": membership.status.value,
        },
    )
    db.commit()
    db.refresh(organization)
    return OrganizationResponse.model_validate(organization)


def list_user_organizations(
    db: Session,
    *,
    current_user: User,
) -> list[UserOrganizationResponse]:
    """Return only active organizations where the authenticated user holds active membership."""
    rows = OrganizationRepository(db).list_active_for_user(current_user.id)
    return [
        UserOrganizationResponse(
            id=org.id,
            name=org.name,
            organization_type=org.organization_type,
            registration_identifier=org.registration_identifier,
            status=org.status,
            created_at=org.created_at,
            updated_at=org.updated_at,
            membership_role=membership.role,
            membership_status=membership.status,
        )
        for org, membership in rows
    ]


def get_organization_detail(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    ip_address_hash: str | None = None,
) -> UserOrganizationResponse:
    """Return details for a single organization only if caller holds active membership."""
    ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        ip_address_hash=ip_address_hash,
    )
    org = ctx.organization
    return UserOrganizationResponse(
        id=org.id,
        name=org.name,
        organization_type=org.organization_type,
        registration_identifier=org.registration_identifier,
        status=org.status,
        created_at=org.created_at,
        updated_at=org.updated_at,
        membership_role=ctx.membership.role,
        membership_status=ctx.membership.status,
    )


def upsert_organization_member(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    request: MembershipUpsertRequest,
    ip_address_hash: str | None = None,
) -> OrganizationMembershipResponse:
    """Add or update an organization member; strictly requires ORG_ADMIN membership."""
    ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles={OrganizationRole.ORG_ADMIN},
        ip_address_hash=ip_address_hash,
    )

    target_user = UserRepository(db).get_by_id(request.user_id)
    if target_user is None or not target_user.is_active:
        raise AppError(
            "Target active user account was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="user_not_found",
        )

    membership, created = OrganizationRepository(db).upsert_membership(
        user_id=target_user.id,
        organization_id=ctx.organization.id,
        role=request.role,
        status=request.status,
    )
    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=ctx.organization.id,
        actor_role=ctx.membership.role.value,
        action="organization.membership_changed",
        resource_type="organization_membership",
        resource_id=str(membership.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "target_user_id": str(target_user.id),
            "role": membership.role.value,
            "status": membership.status.value,
            "created": created,
        },
    )
    db.commit()
    db.refresh(membership)
    return OrganizationMembershipResponse(
        id=membership.id,
        user_id=membership.user_id,
        organization_id=membership.organization_id,
        role=membership.role,
        status=membership.status,
        user_email=target_user.email,
        user_full_name=target_user.full_name,
        created_at=membership.created_at,
        updated_at=membership.updated_at,
    )


def list_organization_members(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    ip_address_hash: str | None = None,
) -> list[OrganizationMembershipResponse]:
    """List members of a single organization; requires ORG_ADMIN membership."""
    ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles={OrganizationRole.ORG_ADMIN},
        ip_address_hash=ip_address_hash,
    )
    rows = OrganizationRepository(db).list_memberships_for_org(ctx.organization.id)
    return [
        OrganizationMembershipResponse(
            id=membership.id,
            user_id=membership.user_id,
            organization_id=membership.organization_id,
            role=membership.role,
            status=membership.status,
            user_email=user.email,
            user_full_name=user.full_name,
            created_at=membership.created_at,
            updated_at=membership.updated_at,
        )
        for membership, user in rows
    ]


def link_patient_to_organization(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    request: PatientOrganizationLinkRequest,
    ip_address_hash: str | None = None,
) -> PatientOrganizationResponse:
    """Fail closed on raw patient UUID linking until verified patient onboarding exists."""
    ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles={
            OrganizationRole.ORG_ADMIN,
            OrganizationRole.DOCTOR,
            OrganizationRole.LABORATORY_STAFF,
        },
        ip_address_hash=ip_address_hash,
    )

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=ctx.organization.id,
        actor_role=ctx.membership.role.value,
        action="authz.patient_link_denied",
        resource_type="patient_organization",
        resource_id=str(request.patient_id),
        outcome="denied",
        ip_address_hash=ip_address_hash,
        metadata_json={"reason": "patient_onboarding_verification_not_implemented"},
    )
    db.commit()
    raise AppError(
        "Associating patients by raw UUID is disabled until verified "
        "patient identity onboarding is implemented.",
        status_code=status.HTTP_403_FORBIDDEN,
        error_code="patient_identity_verification_required",
    )


def get_authorized_patient_summary(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    patient_id: uuid.UUID,
    purpose: str = "clinical_review",
    ip_address_hash: str | None = None,
) -> AuthorizedPatientSummaryResponse:
    """Return a tenant-isolated, consent-verified patient summary."""
    authorized = authorize_patient_clinical_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        patient_id=patient_id,
        required_org_roles={
            OrganizationRole.ORG_ADMIN,
            OrganizationRole.DOCTOR,
            OrganizationRole.LABORATORY_STAFF,
        },
        purpose=purpose,
        operation="patient.summary.read",
        ip_address_hash=ip_address_hash,
    )
    return AuthorizedPatientSummaryResponse(
        patient_id=authorized.patient.id,
        organization_id=authorized.org_context.organization.id,
        external_patient_reference=authorized.patient_link.external_patient_reference,
        full_name=authorized.patient.full_name,
        date_of_birth=authorized.patient.date_of_birth,
        sex=authorized.patient.sex,
        is_synthetic=authorized.patient.is_synthetic,
        consent_id=authorized.consent.id,
        consent_purpose=authorized.consent.purpose,
    )
