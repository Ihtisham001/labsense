"""Organization patient-invitation creation, channel verification, acceptance, and revocation."""

import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import status
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.delivery import InvitationDeliveryMessage, get_invitation_delivery_provider
from app.core.exceptions import AppError
from app.core.security import (
    generate_invitation_token,
    generate_verification_code,
    hash_refresh_token,
)
from app.models.organization import (
    OrganizationRole,
    OrganizationStatus,
    PatientOrganizationStatus,
)
from app.models.patient_invitation import (
    InvitationChannel,
    InvitationStatus,
    PatientInvitation,
)
from app.models.user import User, UserRole
from app.repositories.audit_repository import AuditRepository
from app.repositories.invitation_repository import InvitationRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.patient_repository import PatientRepository
from app.schemas.invitation import (
    PatientInvitationAcceptRequest,
    PatientInvitationAcceptResponse,
    PatientInvitationCreateRequest,
    PatientInvitationResponse,
    PatientInvitationRevokeRequest,
)
from app.services.authorization_service import ensure_utc, verify_organization_access

INVITATION_STAFF_ROLES = {
    OrganizationRole.ORG_ADMIN,
    OrganizationRole.DOCTOR,
    OrganizationRole.LABORATORY_STAFF,
}


def _synchronize_invitation_expiry(
    db: Session,
    invitation: PatientInvitation,
    *,
    actor_user_id: uuid.UUID | None,
    actor_role: str,
    now: datetime,
    ip_address_hash: str | None = None,
) -> bool:
    """Transition expired PENDING invitations to EXPIRED and emit an audit entry."""
    if invitation.status == InvitationStatus.PENDING and ensure_utc(invitation.expires_at) <= now:
        invitation.status = InvitationStatus.EXPIRED
        AuditRepository(db).record(
            actor_user_id=actor_user_id,
            organization_id=invitation.organization_id,
            actor_role=actor_role,
            action="invitation.expired",
            resource_type="patient_invitation",
            resource_id=str(invitation.id),
            outcome="expired",
            ip_address_hash=ip_address_hash,
        )
        return True
    return False


def create_patient_invitation(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    request: PatientInvitationCreateRequest,
    settings: Settings,
    ip_address_hash: str | None = None,
) -> PatientInvitationResponse:
    """Create a single-use hashed invitation and dispatch via the configured delivery provider."""
    ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INVITATION_STAFF_ROLES,
        ip_address_hash=ip_address_hash,
    )

    if (
        request.delivery_channel == InvitationChannel.SMS
        and not settings.effective_invitation_allow_sms_channel
    ):
        AuditRepository(db).record(
            actor_user_id=current_user.id,
            organization_id=ctx.organization.id,
            actor_role=ctx.membership.role.value,
            action="authz.invitation_create_denied",
            resource_type="patient_invitation",
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "sms_invitations_disabled"},
        )
        db.commit()
        raise AppError(
            "SMS invitations are disabled without a verified SMS channel; "
            "use a verified email invitation.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="sms_invitations_disabled",
        )

    if request.external_patient_reference:
        existing_ref = PatientRepository(db).get_by_external_reference(
            ctx.organization.id, request.external_patient_reference
        )
        if existing_ref is not None:
            raise AppError(
                "External patient reference is already assigned within this organization.",
                status_code=status.HTTP_409_CONFLICT,
                error_code="external_patient_reference_conflict",
            )

    now = datetime.now(UTC)
    expire_hours = request.expires_in_hours or settings.invitation_default_expire_hours
    expires_at = now + timedelta(hours=expire_hours)

    raw_token = generate_invitation_token()
    raw_code = generate_verification_code()

    invitation = InvitationRepository(db).create_invitation(
        organization_id=ctx.organization.id,
        invited_by_user_id=current_user.id,
        token_hash=hash_refresh_token(raw_token),
        verification_code_hash=hash_refresh_token(raw_code),
        delivery_channel=request.delivery_channel,
        invited_email=request.invited_email,
        invited_phone=request.invited_phone,
        external_patient_reference=request.external_patient_reference,
        expires_at=expires_at,
    )

    recipient = (
        request.invited_email
        if request.delivery_channel == InvitationChannel.EMAIL
        else request.invited_phone
    )
    assert recipient is not None

    provider = get_invitation_delivery_provider(settings)
    try:
        provider.send_invitation(
            InvitationDeliveryMessage(
                invitation_id=invitation.id,
                organization_id=ctx.organization.id,
                organization_name=ctx.organization.name,
                channel=request.delivery_channel,
                recipient=recipient,
                invitation_token=raw_token,
                verification_code=raw_code,
                expires_at=expires_at,
            )
        )
    except AppError:
        db.rollback()
        raise

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=ctx.organization.id,
        actor_role=ctx.membership.role.value,
        action="invitation.created",
        resource_type="patient_invitation",
        resource_id=str(invitation.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"delivery_channel": request.delivery_channel.value},
    )
    db.commit()
    db.refresh(invitation)
    return PatientInvitationResponse.model_validate(invitation)


def list_organization_invitations(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    ip_address_hash: str | None = None,
) -> list[PatientInvitationResponse]:
    """List invitations scoped strictly to the authorized organization."""
    ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INVITATION_STAFF_ROLES,
        ip_address_hash=ip_address_hash,
    )
    invitations = InvitationRepository(db).list_for_organization(ctx.organization.id)
    now = datetime.now(UTC)
    expired_any = False
    for inv in invitations:
        if _synchronize_invitation_expiry(
            db,
            inv,
            actor_user_id=current_user.id,
            actor_role=ctx.membership.role.value,
            now=now,
            ip_address_hash=ip_address_hash,
        ):
            expired_any = True

    if expired_any:
        db.commit()
        for inv in invitations:
            db.refresh(inv)

    return [PatientInvitationResponse.model_validate(inv) for inv in invitations]


def accept_patient_invitation(
    db: Session,
    *,
    current_user: User,
    request: PatientInvitationAcceptRequest,
    settings: Settings,
    ip_address_hash: str | None = None,
) -> PatientInvitationAcceptResponse:
    """Verify invitation token + channel code for an authenticated patient and link org."""
    patient_repo = PatientRepository(db)
    inv_repo = InvitationRepository(db)
    audit_repo = AuditRepository(db)
    now = datetime.now(UTC)

    patient = patient_repo.get_by_user_id(current_user.id)
    if current_user.role != UserRole.PATIENT or patient is None:
        audit_repo.record(
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            action="authz.invitation_accept_denied",
            resource_type="patient_invitation",
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "authenticated_patient_profile_required"},
        )
        db.commit()
        raise AppError(
            "An authenticated patient account with an active profile is required.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="patient_account_required",
        )

    invitation = inv_repo.get_by_token_hash(
        hash_refresh_token(request.invitation_token),
        for_update=True,
    )
    if invitation is None:
        audit_repo.record(
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            action="authz.invitation_accept_denied",
            resource_type="patient_invitation",
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "invalid_invitation_token"},
        )
        db.commit()
        raise AppError(
            "Invitation token is invalid or has expired.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_invitation",
        )

    if (
        request.expected_organization_id is not None
        and request.expected_organization_id != invitation.organization_id
    ):
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=request.expected_organization_id,
            actor_role=current_user.role.value,
            action="authz.invitation_accept_denied",
            resource_type="patient_invitation",
            resource_id=str(invitation.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "organization_mismatch"},
        )
        db.commit()
        raise AppError(
            "Invitation does not belong to the requested organization.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="invitation_organization_mismatch",
        )

    if _synchronize_invitation_expiry(
        db,
        invitation,
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        now=now,
        ip_address_hash=ip_address_hash,
    ):
        db.commit()
        raise AppError(
            "Invitation has expired.",
            status_code=status.HTTP_410_GONE,
            error_code="invitation_expired",
        )

    if invitation.status == InvitationStatus.EXPIRED:
        raise AppError(
            "Invitation has expired.",
            status_code=status.HTTP_410_GONE,
            error_code="invitation_expired",
        )
    if invitation.status == InvitationStatus.REVOKED:
        raise AppError(
            "Invitation has been revoked.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="invitation_revoked",
        )
    if invitation.status == InvitationStatus.ACCEPTED:
        raise AppError(
            "Invitation has already been accepted.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="invitation_already_accepted",
        )

    if invitation.verification_attempts >= settings.invitation_max_verification_attempts:
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=invitation.organization_id,
            actor_role=current_user.role.value,
            action="authz.invitation_accept_denied",
            resource_type="patient_invitation",
            resource_id=str(invitation.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "verification_attempts_exceeded"},
        )
        db.commit()
        raise AppError(
            "Maximum verification attempts exceeded for this invitation.",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            error_code="invitation_verification_locked",
        )

    submitted_code_hash = hash_refresh_token(request.verification_code.strip().upper())
    if not secrets.compare_digest(submitted_code_hash, invitation.verification_code_hash):
        invitation.verification_attempts += 1
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=invitation.organization_id,
            actor_role=current_user.role.value,
            action="authz.invitation_accept_denied",
            resource_type="patient_invitation",
            resource_id=str(invitation.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "invalid_verification_code"},
        )
        db.commit()
        raise AppError(
            "Invalid channel verification code.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="invitation_verification_failed",
        )

    # Verify the authenticated patient's verified contact matches the invited recipient.
    contact_matches = False
    denial_reason = "recipient_identity_mismatch"
    if invitation.delivery_channel == InvitationChannel.EMAIL:
        email_ok = not settings.auth_require_verified_email or bool(current_user.email_verified)
        if not email_ok:
            denial_reason = "unverified_email_address"
        contact_matches = (
            email_ok
            and invitation.invited_email is not None
            and current_user.email.strip().lower() == invitation.invited_email
        )
    elif invitation.delivery_channel == InvitationChannel.SMS:
        if not settings.effective_invitation_allow_sms_channel:
            denial_reason = "sms_invitations_disabled"
            contact_matches = False
        elif settings.effective_invitation_require_verified_phone and not bool(
            patient.phone_verified
        ):
            denial_reason = "unverified_phone_number"
            contact_matches = False
        else:
            contact_matches = (
                invitation.invited_phone is not None
                and patient.phone_number is not None
                and patient.phone_number.strip() == invitation.invited_phone
            )

    if not contact_matches:
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=invitation.organization_id,
            actor_role=current_user.role.value,
            action="authz.invitation_accept_denied",
            resource_type="patient_invitation",
            resource_id=str(invitation.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": denial_reason},
        )
        db.commit()
        raise AppError(
            "Authenticated patient verified contact does not satisfy invitation requirements.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="invitation_recipient_mismatch",
        )

    org = OrganizationRepository(db).get_by_id(invitation.organization_id)
    if org is None or org.status != OrganizationStatus.ACTIVE:
        raise AppError(
            "Target organization is no longer active.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="organization_inactive",
        )

    if invitation.external_patient_reference:
        existing_ref = patient_repo.get_by_external_reference(
            org.id, invitation.external_patient_reference
        )
        if existing_ref is not None and existing_ref.patient_id != patient.id:
            raise AppError(
                "External patient reference conflicts with another patient in this organization.",
                status_code=status.HTTP_409_CONFLICT,
                error_code="external_patient_reference_conflict",
            )

    link, _ = patient_repo.upsert_org_link(
        patient_id=patient.id,
        organization_id=org.id,
        status=PatientOrganizationStatus.ACTIVE,
        external_patient_reference=invitation.external_patient_reference,
    )

    invitation.status = InvitationStatus.ACCEPTED
    invitation.accepted_at = now
    invitation.accepted_by_user_id = current_user.id
    invitation.accepted_patient_id = patient.id

    audit_repo.record(
        actor_user_id=current_user.id,
        organization_id=org.id,
        actor_role=current_user.role.value,
        action="invitation.accepted",
        resource_type="patient_invitation",
        resource_id=str(invitation.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"patient_id": str(patient.id), "link_id": str(link.id)},
    )
    db.commit()

    return PatientInvitationAcceptResponse(
        organization_id=org.id,
        organization_name=org.name,
        patient_id=patient.id,
        external_patient_reference=link.external_patient_reference,
    )


def revoke_patient_invitation(
    db: Session,
    *,
    current_user: User,
    invitation_id: uuid.UUID,
    request: PatientInvitationRevokeRequest,
    organization_id_header: uuid.UUID | None,
    ip_address_hash: str | None = None,
) -> PatientInvitationResponse:
    """Revoke a pending invitation strictly within the authorized organization."""
    ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id_header,
        allowed_org_roles=INVITATION_STAFF_ROLES,
        ip_address_hash=ip_address_hash,
    )
    audit_repo = AuditRepository(db)
    invitation = InvitationRepository(db).get_by_id_for_organization(
        invitation_id, ctx.organization.id, for_update=True
    )
    if invitation is None:
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=ctx.organization.id,
            actor_role=ctx.membership.role.value,
            action="authz.invitation_access_denied",
            resource_type="patient_invitation",
            resource_id=str(invitation_id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "invitation_not_in_organization"},
        )
        db.commit()
        raise AppError(
            "You are not authorized to revoke this invitation.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="invitation_access_denied",
        )

    now = datetime.now(UTC)
    if _synchronize_invitation_expiry(
        db,
        invitation,
        actor_user_id=current_user.id,
        actor_role=ctx.membership.role.value,
        now=now,
        ip_address_hash=ip_address_hash,
    ):
        db.commit()
        raise AppError(
            "Invitation has already expired.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="invitation_already_expired",
        )

    if invitation.status == InvitationStatus.ACCEPTED:
        raise AppError(
            "Accepted invitations cannot be revoked.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="invitation_already_accepted",
        )
    if invitation.status == InvitationStatus.REVOKED:
        raise AppError(
            "Invitation has already been revoked.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="invitation_already_revoked",
        )

    invitation.status = InvitationStatus.REVOKED
    invitation.revoked_at = now
    invitation.revoked_by_user_id = current_user.id
    invitation.revocation_reason = request.revocation_reason

    audit_repo.record(
        actor_user_id=current_user.id,
        organization_id=ctx.organization.id,
        actor_role=ctx.membership.role.value,
        action="invitation.revoked",
        resource_type="patient_invitation",
        resource_id=str(invitation.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
    )
    db.commit()
    db.refresh(invitation)
    return PatientInvitationResponse.model_validate(invitation)
