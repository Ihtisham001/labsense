"""Tenant organization, membership, and scoped patient-authorization endpoints."""

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_current_user,
    get_db_session,
    get_request_ip_hash,
    require_roles,
)
from app.models.user import User, UserRole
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
from app.services.organization_service import (
    create_organization,
    get_authorized_patient_summary,
    get_organization_detail,
    link_patient_to_organization,
    list_organization_members,
    list_user_organizations,
    upsert_organization_member,
)

router = APIRouter(prefix="/organizations", tags=["Organizations & Multi-Tenancy"])


@router.post(
    "",
    response_model=OrganizationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a healthcare organization (platform ADMIN only)",
)
def create_org_endpoint(
    payload: OrganizationCreateRequest,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> OrganizationResponse:
    """Create a tenant organization and grant creator ORG_ADMIN membership."""
    return create_organization(
        db,
        current_user=current_user,
        request=payload,
        ip_address_hash=ip_hash,
    )


@router.get(
    "",
    response_model=list[UserOrganizationResponse],
    summary="List organizations where the current user has active membership",
)
def list_my_orgs_endpoint(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
) -> list[UserOrganizationResponse]:
    """Return only organizations in which the authenticated user is an active member."""
    return list_user_organizations(db, current_user=current_user)


@router.get(
    "/{organization_id}",
    response_model=UserOrganizationResponse,
    summary="Get details for an organization in which the user has active membership",
)
def get_org_detail_endpoint(
    organization_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> UserOrganizationResponse:
    """Verify server-side membership before returning tenant metadata."""
    return get_organization_detail(
        db,
        current_user=current_user,
        organization_id=organization_id,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/{organization_id}/members",
    response_model=OrganizationMembershipResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add or update a member within an organization (ORG_ADMIN only)",
)
def upsert_org_member_endpoint(
    organization_id: uuid.UUID,
    payload: MembershipUpsertRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> OrganizationMembershipResponse:
    """Assign an organization-scoped role to a user (requires active ORG_ADMIN role)."""
    return upsert_organization_member(
        db,
        current_user=current_user,
        organization_id=organization_id,
        request=payload,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/{organization_id}/members",
    response_model=list[OrganizationMembershipResponse],
    summary="List members of an organization (ORG_ADMIN only)",
)
def list_org_members_endpoint(
    organization_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> list[OrganizationMembershipResponse]:
    """Return organization members strictly scoped to one tenant."""
    return list_organization_members(
        db,
        current_user=current_user,
        organization_id=organization_id,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/{organization_id}/patients",
    response_model=PatientOrganizationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Associate a patient with an organization (requires verified onboarding)",
)
def link_org_patient_endpoint(
    organization_id: uuid.UUID,
    payload: PatientOrganizationLinkRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> PatientOrganizationResponse:
    """Fail closed on raw UUID patient association until verified onboarding exists."""
    return link_patient_to_organization(
        db,
        current_user=current_user,
        organization_id=organization_id,
        request=payload,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/{organization_id}/patients/{patient_id}/authorized-summary",
    response_model=AuthorizedPatientSummaryResponse,
    summary="Read a consent-verified, tenant-scoped patient summary",
)
def read_authorized_patient_summary_endpoint(
    organization_id: uuid.UUID,
    patient_id: uuid.UUID,
    purpose: str = Query(default="clinical_review", min_length=2, max_length=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> AuthorizedPatientSummaryResponse:
    """Enforce active org membership, org role, patient-org link, and active consent."""
    return get_authorized_patient_summary(
        db,
        current_user=current_user,
        organization_id=organization_id,
        patient_id=patient_id,
        purpose=purpose,
        ip_address_hash=ip_hash,
    )
