"""Tenant- and patient-scoped database queries for HL7 FHIR R4 interoperability."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.consent import PatientConsent
from app.models.document import MedicalDocument
from app.models.fhir_export import FhirExportRecord
from app.models.lab_report import (
    LaboratoryReport,
    ReportValidationStatus,
    TestParameter,
    TestResult,
)
from app.models.organization import Organization, PatientOrganization, PatientOrganizationStatus
from app.models.test_catalogue import LabReferenceInterval
from app.models.user import User


def _effective_report_dt():
    return func.coalesce(
        LaboratoryReport.collected_at,
        LaboratoryReport.reported_at,
        LaboratoryReport.created_at,
    )


class FhirRepository:
    """Isolated SQLAlchemy queries for FHIR R4 export assembly and export history."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_authorized_org_links(
        self,
        *,
        patient_id: uuid.UUID,
        organization_id: uuid.UUID | None,
    ) -> list[PatientOrganization]:
        conditions = [
            PatientOrganization.patient_id == patient_id,
            PatientOrganization.status == PatientOrganizationStatus.ACTIVE,
        ]
        if organization_id is not None:
            conditions.append(PatientOrganization.organization_id == organization_id)
        stmt = select(PatientOrganization).where(*conditions)
        return list(self.session.scalars(stmt).all())

    def fetch_non_rejected_reports(
        self,
        *,
        patient_id: uuid.UUID,
        organization_id: uuid.UUID | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[LaboratoryReport]:
        conditions = [
            LaboratoryReport.patient_id == patient_id,
            LaboratoryReport.validation_status != ReportValidationStatus.REJECTED,
        ]
        if organization_id is not None:
            conditions.append(LaboratoryReport.organization_id == organization_id)
        eff_dt = _effective_report_dt()
        if start_date is not None:
            conditions.append(
                eff_dt >= datetime(start_date.year, start_date.month, start_date.day, tzinfo=UTC)
            )
        if end_date is not None:
            conditions.append(
                eff_dt
                < (
                    datetime(end_date.year, end_date.month, end_date.day, tzinfo=UTC)
                    + timedelta(days=1)
                )
            )
        stmt = (
            select(LaboratoryReport)
            .where(*conditions)
            .order_by(eff_dt.desc(), LaboratoryReport.created_at.desc())
        )
        return list(self.session.scalars(stmt).all())

    def get_report_by_id(self, report_id: uuid.UUID) -> LaboratoryReport | None:
        return self.session.scalar(
            select(LaboratoryReport).where(LaboratoryReport.id == report_id)
        )

    def fetch_verified_results_for_reports(
        self,
        *,
        report_ids: list[uuid.UUID],
    ) -> list[tuple[TestResult, TestParameter | None, LabReferenceInterval | None]]:
        if not report_ids:
            return []
        stmt = (
            select(TestResult, TestParameter, LabReferenceInterval)
            .outerjoin(TestParameter, TestResult.parameter_id == TestParameter.id)
            .outerjoin(
                LabReferenceInterval,
                TestResult.lab_reference_interval_id == LabReferenceInterval.id,
            )
            .where(
                TestResult.report_id.in_(report_ids),
                TestResult.is_verified.is_(True),
            )
            .order_by(TestResult.created_at.asc(), TestResult.id.asc())
        )
        return list(self.session.execute(stmt).all())

    def get_result_with_report(
        self, result_id: uuid.UUID
    ) -> tuple[
        TestResult, LaboratoryReport, TestParameter | None, LabReferenceInterval | None
    ] | None:
        stmt = (
            select(TestResult, LaboratoryReport, TestParameter, LabReferenceInterval)
            .join(LaboratoryReport, TestResult.report_id == LaboratoryReport.id)
            .outerjoin(TestParameter, TestResult.parameter_id == TestParameter.id)
            .outerjoin(
                LabReferenceInterval,
                TestResult.lab_reference_interval_id == LabReferenceInterval.id,
            )
            .where(TestResult.id == result_id)
        )
        row = self.session.execute(stmt).first()
        return tuple(row) if row is not None else None  # type: ignore[return-value]

    def fetch_active_documents_for_patient(
        self,
        *,
        patient_id: uuid.UUID,
        organization_id: uuid.UUID | None = None,
    ) -> list[MedicalDocument]:
        conditions = [
            MedicalDocument.patient_id == patient_id,
            MedicalDocument.deleted_at.is_(None),
        ]
        if organization_id is not None:
            conditions.append(MedicalDocument.organization_id == organization_id)
        stmt = (
            select(MedicalDocument)
            .where(*conditions)
            .order_by(MedicalDocument.created_at.desc())
        )
        return list(self.session.scalars(stmt).all())

    def get_document_by_id(self, document_id: uuid.UUID) -> MedicalDocument | None:
        return self.session.scalar(select(MedicalDocument).where(MedicalDocument.id == document_id))

    def fetch_consents_for_patient(
        self,
        *,
        patient_id: uuid.UUID,
        organization_id: uuid.UUID | None = None,
    ) -> list[PatientConsent]:
        conditions = [PatientConsent.patient_id == patient_id]
        if organization_id is not None:
            conditions.append(PatientConsent.organization_id == organization_id)
        stmt = (
            select(PatientConsent)
            .where(*conditions)
            .order_by(PatientConsent.granted_at.desc())
        )
        return list(self.session.scalars(stmt).all())

    def get_consent_by_id(self, consent_id: uuid.UUID) -> PatientConsent | None:
        return self.session.scalar(select(PatientConsent).where(PatientConsent.id == consent_id))

    def get_organizations_by_ids(self, org_ids: list[uuid.UUID]) -> dict[uuid.UUID, Organization]:
        if not org_ids:
            return {}
        rows = self.session.scalars(
            select(Organization).where(Organization.id.in_(org_ids))
        ).all()
        return {row.id: row for row in rows}

    def get_users_by_ids(self, user_ids: list[uuid.UUID]) -> dict[uuid.UUID, User]:
        if not user_ids:
            return {}
        rows = self.session.scalars(select(User).where(User.id.in_(user_ids))).all()
        return {row.id: row for row in rows}

    def record_export(self, record: FhirExportRecord) -> FhirExportRecord:
        self.session.add(record)
        self.session.flush()
        return record

    def list_exports_for_patient(
        self,
        *,
        patient_id: uuid.UUID,
        organization_id: uuid.UUID | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[FhirExportRecord], int]:
        conditions = [FhirExportRecord.patient_id == patient_id]
        if organization_id is not None:
            conditions.append(FhirExportRecord.organization_id == organization_id)

        total = int(
            self.session.scalar(
                select(func.count(FhirExportRecord.id)).where(*conditions)
            )
            or 0
        )
        if total == 0:
            return [], 0
        stmt = (
            select(FhirExportRecord)
            .where(*conditions)
            .order_by(FhirExportRecord.exported_at.desc(), FhirExportRecord.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(self.session.scalars(stmt).all()), total
