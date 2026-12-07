"""Tenant-scoped patient, profile, and patient-organization relationship repository."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.organization import PatientOrganization, PatientOrganizationStatus
from app.models.patient import Patient
from app.repositories.base import BaseRepository


class PatientRepository(BaseRepository[Patient]):
    """Data-access operations for Patient profiles and organization links."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, Patient)

    def get_active_by_id(self, patient_id: uuid.UUID) -> Patient | None:
        """Fetch a non-soft-deleted Patient by primary key."""
        stmt = select(Patient).where(Patient.id == patient_id, Patient.deleted_at.is_(None))
        return self.session.scalar(stmt)

    def get_by_user_id(self, user_id: uuid.UUID) -> Patient | None:
        """Fetch the unique non-deleted Patient profile owned by a user account."""
        stmt = select(Patient).where(Patient.user_id == user_id, Patient.deleted_at.is_(None))
        return self.session.scalar(stmt)

    def create_for_user(
        self,
        *,
        user_id: uuid.UUID,
        full_name: str,
        email: str,
        phone_number: str | None = None,
        is_synthetic: bool = True,
    ) -> Patient:
        """Create and flush a single Patient profile bound to a User account."""
        existing = self.get_by_user_id(user_id)
        if existing is not None:
            return existing

        mrn = f"LS-PAT-{uuid.uuid4().hex[:10].upper()}"
        patient = Patient(
            user_id=user_id,
            mrn=mrn,
            full_name=full_name.strip(),
            email=email.strip().lower(),
            phone_number=phone_number,
            is_synthetic=is_synthetic,
        )
        self.session.add(patient)
        self.session.flush()
        return patient

    def get_org_link(
        self, patient_id: uuid.UUID, organization_id: uuid.UUID
    ) -> PatientOrganization | None:
        """Fetch a patient's relationship with a specific organization."""
        stmt = select(PatientOrganization).where(
            PatientOrganization.patient_id == patient_id,
            PatientOrganization.organization_id == organization_id,
        )
        return self.session.scalar(stmt)

    def get_by_external_reference(
        self, organization_id: uuid.UUID, external_patient_reference: str
    ) -> PatientOrganization | None:
        """Look up an org-scoped external patient reference within one organization only."""
        stmt = select(PatientOrganization).where(
            PatientOrganization.organization_id == organization_id,
            PatientOrganization.external_patient_reference == external_patient_reference.strip(),
        )
        return self.session.scalar(stmt)

    def upsert_org_link(
        self,
        *,
        patient_id: uuid.UUID,
        organization_id: uuid.UUID,
        status: PatientOrganizationStatus = PatientOrganizationStatus.ACTIVE,
        external_patient_reference: str | None = None,
    ) -> tuple[PatientOrganization, bool]:
        """Create or update a patient's relationship with a single organization."""
        cleaned_ref = external_patient_reference.strip() if external_patient_reference else None
        existing = self.get_org_link(patient_id, organization_id)
        if existing is not None:
            existing.status = status
            if cleaned_ref is not None:
                existing.external_patient_reference = cleaned_ref
            self.session.flush()
            return existing, False

        link = PatientOrganization(
            patient_id=patient_id,
            organization_id=organization_id,
            status=status,
            external_patient_reference=cleaned_ref,
        )
        self.session.add(link)
        self.session.flush()
        return link, True
