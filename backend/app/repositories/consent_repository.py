"""Tenant-scoped repository for patient consent lifecycle management."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.consent import ConsentStatus, PatientConsent
from app.repositories.base import BaseRepository


class ConsentRepository(BaseRepository[PatientConsent]):
    """Data-access operations for PatientConsent entities."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, PatientConsent)

    def get_by_id(
        self, consent_id: uuid.UUID, *, for_update: bool = False
    ) -> PatientConsent | None:
        """Fetch a consent record by primary key with optional row lock."""
        stmt = select(PatientConsent).where(PatientConsent.id == consent_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(stmt)

    def get_by_id_for_organization(
        self, consent_id: uuid.UUID, organization_id: uuid.UUID
    ) -> PatientConsent | None:
        """Fetch a consent record strictly scoped to a given organization."""
        stmt = select(PatientConsent).where(
            PatientConsent.id == consent_id,
            PatientConsent.organization_id == organization_id,
        )
        return self.session.scalar(stmt)

    def list_for_patient_in_organization(
        self, patient_id: uuid.UUID, organization_id: uuid.UUID
    ) -> list[PatientConsent]:
        """List consents for a patient within one specific organization."""
        stmt = (
            select(PatientConsent)
            .where(
                PatientConsent.patient_id == patient_id,
                PatientConsent.organization_id == organization_id,
            )
            .order_by(PatientConsent.granted_at.desc())
        )
        return list(self.session.scalars(stmt).all())

    def list_for_patient(self, patient_id: uuid.UUID) -> list[PatientConsent]:
        """List all consents belonging to the owning patient."""
        stmt = (
            select(PatientConsent)
            .where(PatientConsent.patient_id == patient_id)
            .order_by(PatientConsent.granted_at.desc())
        )
        return list(self.session.scalars(stmt).all())

    def find_by_patient_org_purpose(
        self,
        *,
        patient_id: uuid.UUID,
        organization_id: uuid.UUID,
        purpose: str,
    ) -> list[PatientConsent]:
        """Return consent records matching patient, organization, and purpose."""
        stmt = (
            select(PatientConsent)
            .where(
                PatientConsent.patient_id == patient_id,
                PatientConsent.organization_id == organization_id,
                PatientConsent.purpose == purpose.strip().lower(),
            )
            .order_by(PatientConsent.granted_at.desc())
        )
        return list(self.session.scalars(stmt).all())

    def create_consent(
        self,
        *,
        patient_id: uuid.UUID,
        organization_id: uuid.UUID,
        purpose: str,
        granted_at: datetime,
        expires_at: datetime | None,
        policy_version: str | None,
        recorded_by_user_id: uuid.UUID,
        granted_to_user_id: uuid.UUID | None = None,
        audit_metadata: dict[str, Any] | None = None,
    ) -> PatientConsent:
        """Persist a new GRANTED PatientConsent record."""
        consent = PatientConsent(
            patient_id=patient_id,
            organization_id=organization_id,
            granted_to_user_id=granted_to_user_id,
            recorded_by_user_id=recorded_by_user_id,
            purpose=purpose.strip().lower(),
            policy_version=policy_version.strip() if policy_version else None,
            status=ConsentStatus.GRANTED,
            granted_at=granted_at,
            expires_at=expires_at,
            audit_metadata=audit_metadata,
        )
        self.session.add(consent)
        self.session.flush()
        return consent
