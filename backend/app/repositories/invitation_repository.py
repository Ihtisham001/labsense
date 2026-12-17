"""Repository for organization-scoped patient invitations."""

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.patient_invitation import (
    InvitationChannel,
    InvitationStatus,
    PatientInvitation,
)
from app.repositories.base import BaseRepository


class InvitationRepository(BaseRepository[PatientInvitation]):
    """Data-access operations for PatientInvitation entities."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, PatientInvitation)

    def get_by_token_hash(
        self, token_hash: str, *, for_update: bool = False
    ) -> PatientInvitation | None:
        """Fetch an invitation by its SHA-256 token hash (optionally row-locked)."""
        stmt = select(PatientInvitation).where(PatientInvitation.token_hash == token_hash)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(stmt)

    def get_by_id_for_organization(
        self,
        invitation_id: uuid.UUID,
        organization_id: uuid.UUID,
        *,
        for_update: bool = False,
    ) -> PatientInvitation | None:
        """Fetch an invitation strictly scoped to one organization."""
        stmt = select(PatientInvitation).where(
            PatientInvitation.id == invitation_id,
            PatientInvitation.organization_id == organization_id,
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(stmt)

    def list_for_organization(self, organization_id: uuid.UUID) -> list[PatientInvitation]:
        """List invitations belonging to one organization, newest first."""
        stmt = (
            select(PatientInvitation)
            .where(PatientInvitation.organization_id == organization_id)
            .order_by(PatientInvitation.created_at.desc())
        )
        return list(self.session.scalars(stmt).all())

    def create_invitation(
        self,
        *,
        organization_id: uuid.UUID,
        invited_by_user_id: uuid.UUID,
        token_hash: str,
        verification_code_hash: str,
        delivery_channel: InvitationChannel,
        invited_email: str | None,
        invited_phone: str | None,
        external_patient_reference: str | None,
        expires_at: datetime,
    ) -> PatientInvitation:
        """Create and flush a PENDING patient invitation record."""
        invitation = PatientInvitation(
            organization_id=organization_id,
            invited_by_user_id=invited_by_user_id,
            token_hash=token_hash,
            verification_code_hash=verification_code_hash,
            delivery_channel=delivery_channel,
            invited_email=invited_email,
            invited_phone=invited_phone,
            external_patient_reference=(
                external_patient_reference.strip() if external_patient_reference else None
            ),
            status=InvitationStatus.PENDING,
            expires_at=expires_at,
        )
        self.session.add(invitation)
        self.session.flush()
        return invitation
