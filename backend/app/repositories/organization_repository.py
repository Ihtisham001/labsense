"""Repository for tenant organizations and user-organization memberships."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.organization import (
    MembershipStatus,
    Organization,
    OrganizationMembership,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
)
from app.models.user import User
from app.repositories.base import BaseRepository


class OrganizationRepository(BaseRepository[Organization]):
    """Data-access operations for Organizations and OrganizationMemberships."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, Organization)

    def get_by_registration_identifier(self, identifier: str) -> Organization | None:
        """Fetch an organization by registration/reference identifier."""
        stmt = select(Organization).where(
            Organization.registration_identifier == identifier.strip()
        )
        return self.session.scalar(stmt)

    def create_organization(
        self,
        *,
        name: str,
        organization_type: OrganizationType,
        registration_identifier: str | None = None,
    ) -> Organization:
        """Persist a new active Organization tenant."""
        org = Organization(
            name=name.strip(),
            organization_type=organization_type,
            registration_identifier=(
                registration_identifier.strip() if registration_identifier else None
            ),
            status=OrganizationStatus.ACTIVE,
        )
        self.session.add(org)
        self.session.flush()
        return org

    def list_active_for_user(
        self, user_id: uuid.UUID
    ) -> list[tuple[Organization, OrganizationMembership]]:
        """List only active organizations where the user holds an active membership."""
        stmt = (
            select(Organization, OrganizationMembership)
            .join(
                OrganizationMembership,
                OrganizationMembership.organization_id == Organization.id,
            )
            .where(
                OrganizationMembership.user_id == user_id,
                OrganizationMembership.status == MembershipStatus.ACTIVE,
                Organization.status == OrganizationStatus.ACTIVE,
            )
            .order_by(Organization.name.asc())
        )
        return list(self.session.execute(stmt).all())  # type: ignore[arg-type]

    def get_membership(
        self, user_id: uuid.UUID, organization_id: uuid.UUID
    ) -> OrganizationMembership | None:
        """Fetch a user's membership in a specific organization."""
        stmt = select(OrganizationMembership).where(
            OrganizationMembership.user_id == user_id,
            OrganizationMembership.organization_id == organization_id,
        )
        return self.session.scalar(stmt)

    def list_memberships_for_org(
        self, organization_id: uuid.UUID
    ) -> list[tuple[OrganizationMembership, User]]:
        """List memberships strictly scoped to a single organization."""
        stmt = (
            select(OrganizationMembership, User)
            .join(User, User.id == OrganizationMembership.user_id)
            .where(OrganizationMembership.organization_id == organization_id)
            .order_by(OrganizationMembership.created_at.asc())
        )
        return list(self.session.execute(stmt).all())  # type: ignore[arg-type]

    def upsert_membership(
        self,
        *,
        user_id: uuid.UUID,
        organization_id: uuid.UUID,
        role: OrganizationRole,
        status: MembershipStatus = MembershipStatus.ACTIVE,
    ) -> tuple[OrganizationMembership, bool]:
        """Create or update a user's organization-scoped membership."""
        existing = self.get_membership(user_id, organization_id)
        if existing is not None:
            existing.role = role
            existing.status = status
            self.session.flush()
            return existing, False

        membership = OrganizationMembership(
            user_id=user_id,
            organization_id=organization_id,
            role=role,
            status=status,
        )
        self.session.add(membership)
        self.session.flush()
        return membership, True
