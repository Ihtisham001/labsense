"""Organization patient-invitation workflow and channel-verified acceptance endpoints."""

import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_app_settings,
    get_current_user,
    get_db_session,
    get_optional_organization_id,
    get_request_ip_hash,
)
from app.core.config import Settings
from app.core.delivery import get_local_dev_mailbox
from app.models.organization import OrganizationRole
from app.models.user import User
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.patient_repository import PatientRepository
from app.schemas.invitation import (
    DevMailboxMessageResponse,
    PatientInvitationAcceptRequest,
    PatientInvitationAcceptResponse,
    PatientInvitationCreateRequest,
    PatientInvitationResponse,
    PatientInvitationRevokeRequest,
)
from app.services.invitation_service import (
    INVITATION_STAFF_ROLES,
    accept_patient_invitation,
    create_patient_invitation,
    list_organization_invitations,
    revoke_patient_invitation,
)

router = APIRouter(tags=["Patient Invitations"])


@router.post(
    "/organizations/{organization_id}/patient-invitations",
    response_model=PatientInvitationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a single-use patient invitation for an organization",
)
def create_invitation_endpoint(
    organization_id: uuid.UUID,
    payload: PatientInvitationCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> PatientInvitationResponse:
    """Create and dispatch a channel-verified invitation (raw token never returned)."""
    return create_patient_invitation(
        db,
        current_user=current_user,
        organization_id=organization_id,
        request=payload,
        settings=settings,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/organizations/{organization_id}/patient-invitations",
    response_model=list[PatientInvitationResponse],
    summary="List patient invitations scoped to an organization",
)
def list_invitations_endpoint(
    organization_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> list[PatientInvitationResponse]:
    """List invitations strictly scoped to the authorized organization."""
    return list_organization_invitations(
        db,
        current_user=current_user,
        organization_id=organization_id,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/patient-invitations/accept",
    response_model=PatientInvitationAcceptResponse,
    summary="Accept an organization patient invitation with channel verification",
)
def accept_invitation_endpoint(
    payload: PatientInvitationAcceptRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> PatientInvitationAcceptResponse:
    """Verify token + channel code for the authenticated patient and establish org link."""
    return accept_patient_invitation(
        db,
        current_user=current_user,
        request=payload,
        settings=settings,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/patient-invitations/{invitation_id}/revoke",
    response_model=PatientInvitationResponse,
    summary="Revoke a pending organization patient invitation",
)
def revoke_invitation_endpoint(
    invitation_id: uuid.UUID,
    payload: PatientInvitationRevokeRequest = Body(default_factory=PatientInvitationRevokeRequest),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> PatientInvitationResponse:
    """Revoke a pending invitation strictly within the authorized organization."""
    return revoke_patient_invitation(
        db,
        current_user=current_user,
        invitation_id=invitation_id,
        request=payload,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/dev/invitation-mailbox",
    response_model=list[DevMailboxMessageResponse],
    summary="Development-only local invitation mailbox preview (404 outside development)",
)
def read_dev_invitation_mailbox(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> list[DevMailboxMessageResponse]:
    """Return local dev mailbox dispatches visible to the caller; disabled outside development."""
    if (
        settings.environment != "development"
        or settings.effective_invitation_delivery_provider != "local_dev_mailbox"
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    staff_org_ids = {
        org.id
        for org, membership in OrganizationRepository(db).list_active_for_user(current_user.id)
        if membership.role in INVITATION_STAFF_ROLES
        and isinstance(membership.role, OrganizationRole)
    }
    own_patient = PatientRepository(db).get_by_user_id(current_user.id)
    own_phone = own_patient.phone_number if own_patient else None

    visible: list[DevMailboxMessageResponse] = []
    for msg in get_local_dev_mailbox().list_messages():
        is_recipient = (
            msg.recipient == current_user.email
            or (own_phone is not None and msg.recipient == own_phone)
        )
        is_inviting_staff = msg.organization_id in staff_org_ids
        if is_recipient or is_inviting_staff:
            visible.append(
                DevMailboxMessageResponse(
                    invitation_id=msg.invitation_id,
                    organization_id=msg.organization_id,
                    organization_name=msg.organization_name,
                    channel=msg.channel,
                    recipient=msg.recipient,
                    invitation_token=msg.invitation_token,
                    verification_code=msg.verification_code,
                    expires_at=msg.expires_at,
                )
            )
    return visible
