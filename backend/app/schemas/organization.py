"""Pydantic schemas for multi-tenant organizations, memberships, and patient-org links."""

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.organization import (
    MembershipStatus,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
    PatientOrganizationStatus,
)


class OrganizationCreateRequest(BaseModel):
    """Payload to register a new healthcare tenant organization."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=180)
    organization_type: OrganizationType
    registration_identifier: str | None = Field(default=None, min_length=2, max_length=120)


class OrganizationResponse(BaseModel):
    """Public representation of an organization."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    organization_type: OrganizationType
    registration_identifier: str | None = None
    status: OrganizationStatus
    created_at: datetime
    updated_at: datetime


class UserOrganizationResponse(OrganizationResponse):
    """Organization representation paired with the caller's membership role and status."""

    membership_role: OrganizationRole
    membership_status: MembershipStatus


class MembershipUpsertRequest(BaseModel):
    """Payload for adding or updating a user's organization-scoped membership."""

    model_config = ConfigDict(extra="forbid")

    user_id: uuid.UUID
    role: OrganizationRole
    status: MembershipStatus = MembershipStatus.ACTIVE


class OrganizationMembershipResponse(BaseModel):
    """Organization membership metadata scoped to a single tenant."""

    id: uuid.UUID
    user_id: uuid.UUID
    organization_id: uuid.UUID
    role: OrganizationRole
    status: MembershipStatus
    user_email: EmailStr | None = None
    user_full_name: str | None = None
    created_at: datetime
    updated_at: datetime


class PatientOrganizationLinkRequest(BaseModel):
    """Payload associating a patient with an organization and optional org-scoped reference."""

    model_config = ConfigDict(extra="forbid")

    patient_id: uuid.UUID
    status: PatientOrganizationStatus = PatientOrganizationStatus.ACTIVE
    external_patient_reference: str | None = Field(default=None, min_length=2, max_length=128)


class PatientOrganizationResponse(BaseModel):
    """Organization-scoped patient relationship metadata."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    patient_id: uuid.UUID
    organization_id: uuid.UUID
    status: PatientOrganizationStatus
    external_patient_reference: str | None = None
    created_at: datetime
    updated_at: datetime


class AuthorizedPatientSummaryResponse(BaseModel):
    """Consent-verified, tenant-scoped patient summary (excludes other org identifiers)."""

    patient_id: uuid.UUID
    organization_id: uuid.UUID
    external_patient_reference: str | None = None
    full_name: str
    date_of_birth: date
    sex: str
    is_synthetic: bool
    consent_id: uuid.UUID
    consent_purpose: str
