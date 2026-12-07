"""Multi-tenant organization, membership, and patient-organization relationship models."""

import enum
import uuid

from sqlalchemy import Enum, ForeignKey, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class OrganizationType(enum.StrEnum):
    """Supported healthcare organization categories."""

    DIAGNOSTIC_LAB = "diagnostic_lab"
    HOSPITAL = "hospital"
    CLINIC = "clinic"


class OrganizationStatus(enum.StrEnum):
    """Operational lifecycle state of a tenant organization."""

    ACTIVE = "active"
    SUSPENDED = "suspended"
    ARCHIVED = "archived"


class OrganizationRole(enum.StrEnum):
    """Organization-scoped RBAC roles independent of global platform user roles."""

    ORG_ADMIN = "org_admin"
    DOCTOR = "doctor"
    LABORATORY_STAFF = "laboratory_staff"
    VIEWER = "viewer"


class MembershipStatus(enum.StrEnum):
    """Lifecycle status of a user's membership in an organization."""

    ACTIVE = "active"
    INVITED = "invited"
    SUSPENDED = "suspended"
    REVOKED = "revoked"


class PatientOrganizationStatus(enum.StrEnum):
    """Relationship status between a patient and a healthcare organization."""

    ACTIVE = "active"
    INACTIVE = "inactive"
    REVOKED = "revoked"


class Organization(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Tenant entity representing a diagnostic laboratory, hospital, or clinic."""

    __tablename__ = "organizations"

    name: Mapped[str] = mapped_column(String(180), nullable=False)
    organization_type: Mapped[OrganizationType] = mapped_column(
        Enum(OrganizationType, name="organization_type", native_enum=False),
        nullable=False,
    )
    registration_identifier: Mapped[str | None] = mapped_column(
        String(120),
        unique=True,
        nullable=True,
    )
    status: Mapped[OrganizationStatus] = mapped_column(
        Enum(OrganizationStatus, name="organization_status", native_enum=False),
        nullable=False,
        default=OrganizationStatus.ACTIVE,
    )

    memberships = relationship(
        "OrganizationMembership",
        back_populates="organization",
        cascade="all, delete-orphan",
    )
    patient_links = relationship(
        "PatientOrganization",
        back_populates="organization",
        cascade="all, delete-orphan",
    )
    consents = relationship(
        "PatientConsent",
        back_populates="organization",
        cascade="all, delete-orphan",
    )
    patient_invitations = relationship(
        "PatientInvitation",
        back_populates="organization",
        cascade="all, delete-orphan",
    )


class OrganizationMembership(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Associates a user with an organization and assigns an organization-scoped role."""

    __tablename__ = "organization_memberships"
    __table_args__ = (
        UniqueConstraint("user_id", "organization_id", name="uq_org_memberships_user_org"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    role: Mapped[OrganizationRole] = mapped_column(
        Enum(OrganizationRole, name="organization_role", native_enum=False),
        nullable=False,
    )
    status: Mapped[MembershipStatus] = mapped_column(
        Enum(MembershipStatus, name="membership_status", native_enum=False),
        nullable=False,
        default=MembershipStatus.ACTIVE,
    )

    user = relationship("User", back_populates="organization_memberships")
    organization = relationship("Organization", back_populates="memberships")


class PatientOrganization(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Associates a patient with zero or more organizations and org-scoped identifiers."""

    __tablename__ = "patient_organizations"
    __table_args__ = (
        UniqueConstraint("patient_id", "organization_id", name="uq_patient_orgs_patient_org"),
        UniqueConstraint(
            "organization_id",
            "external_patient_reference",
            name="uq_patient_orgs_org_external_ref",
        ),
    )

    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("patients.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    status: Mapped[PatientOrganizationStatus] = mapped_column(
        Enum(
            PatientOrganizationStatus,
            name="patient_organization_status",
            native_enum=False,
        ),
        nullable=False,
        default=PatientOrganizationStatus.ACTIVE,
    )
    external_patient_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)

    patient = relationship("Patient", back_populates="organization_links")
    organization = relationship("Organization", back_populates="patient_links")
