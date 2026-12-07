"""Efficient tenant- and patient-scoped repository for verified longitudinal biomarker data."""

import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.test_catalogue_seed import normalize_unit_symbol
from app.models.lab_report import (
    LaboratoryReport,
    ReportValidationStatus,
    TestParameter,
    TestResult,
)
from app.models.test_catalogue import LabReferenceInterval, UnitConversionRule

VerifiedMeasurementRow = tuple[
    TestResult,
    LaboratoryReport,
    TestParameter | None,
    LabReferenceInterval | None,
]


def _effective_measurement_dt():
    """SQL expression matching ``_resolve_measurement_date`` precedence."""
    return func.coalesce(
        LaboratoryReport.collected_at,
        LaboratoryReport.reported_at,
        TestResult.approved_at,
        TestResult.created_at,
    )


class LongitudinalAnalyticsRepository:
    """Queries strictly approved/verified TestResults joined with reports and catalogue metadata."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def _base_conditions(
        self,
        *,
        patient_id: uuid.UUID,
        organization_id: uuid.UUID | None = None,
        parameter_id: uuid.UUID | None = None,
        category_slug: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list:
        conditions = [
            LaboratoryReport.patient_id == patient_id,
            LaboratoryReport.validation_status != ReportValidationStatus.REJECTED,
            TestResult.is_verified.is_(True),
        ]
        if organization_id is not None:
            conditions.append(LaboratoryReport.organization_id == organization_id)
        if parameter_id is not None:
            conditions.append(TestResult.parameter_id == parameter_id)
        if category_slug is not None and category_slug.strip():
            conditions.append(TestParameter.category_slug == category_slug.strip().lower())
        eff_dt = _effective_measurement_dt()
        if start_date is not None:
            start_bound = datetime(start_date.year, start_date.month, start_date.day, tzinfo=UTC)
            conditions.append(eff_dt >= start_bound)
        if end_date is not None:
            end_exclusive = datetime(
                end_date.year, end_date.month, end_date.day, tzinfo=UTC
            ) + timedelta(days=1)
            conditions.append(eff_dt < end_exclusive)
        return conditions

    def fetch_verified_measurements(
        self,
        *,
        patient_id: uuid.UUID,
        organization_id: uuid.UUID | None = None,
        parameter_id: uuid.UUID | None = None,
        category_slug: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[VerifiedMeasurementRow]:
        """Return verified TestResults paired with LaboratoryReport, TestParameter, and interval.

        Unconfirmed OCR candidates and unverified (``is_verified=False``) or rejected reports
        are strictly excluded. When ``organization_id`` is provided, results are strictly scoped
        to that organization. Date filters execute in SQL via COALESCE date precedence.
        """
        eff_dt = _effective_measurement_dt()
        conditions = self._base_conditions(
            patient_id=patient_id,
            organization_id=organization_id,
            parameter_id=parameter_id,
            category_slug=category_slug,
            start_date=start_date,
            end_date=end_date,
        )
        stmt = (
            select(TestResult, LaboratoryReport, TestParameter, LabReferenceInterval)
            .join(LaboratoryReport, TestResult.report_id == LaboratoryReport.id)
            .outerjoin(TestParameter, TestResult.parameter_id == TestParameter.id)
            .outerjoin(
                LabReferenceInterval,
                TestResult.lab_reference_interval_id == LabReferenceInterval.id,
            )
            .where(*conditions)
            .order_by(eff_dt.asc(), TestResult.created_at.asc())
        )
        return list(self.session.execute(stmt).all())

    def fetch_verified_measurements_page(
        self,
        *,
        patient_id: uuid.UUID,
        organization_id: uuid.UUID | None = None,
        parameter_id: uuid.UUID | None = None,
        category_slug: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[VerifiedMeasurementRow], int]:
        """Return a paginated descending historical slice using SQL COUNT/OFFSET/LIMIT."""
        eff_dt = _effective_measurement_dt()
        conditions = self._base_conditions(
            patient_id=patient_id,
            organization_id=organization_id,
            parameter_id=parameter_id,
            category_slug=category_slug,
            start_date=start_date,
            end_date=end_date,
        )
        count_stmt = (
            select(func.count(TestResult.id))
            .select_from(TestResult)
            .join(LaboratoryReport, TestResult.report_id == LaboratoryReport.id)
            .outerjoin(TestParameter, TestResult.parameter_id == TestParameter.id)
            .where(*conditions)
        )
        total = int(self.session.scalar(count_stmt) or 0)
        if total == 0:
            return [], 0

        data_stmt = (
            select(TestResult, LaboratoryReport, TestParameter, LabReferenceInterval)
            .join(LaboratoryReport, TestResult.report_id == LaboratoryReport.id)
            .outerjoin(TestParameter, TestResult.parameter_id == TestParameter.id)
            .outerjoin(
                LabReferenceInterval,
                TestResult.lab_reference_interval_id == LabReferenceInterval.id,
            )
            .where(*conditions)
            .order_by(eff_dt.desc(), TestResult.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(self.session.execute(data_stmt).all()), total

    def fetch_active_intervals_batch(
        self,
        *,
        parameter_ids: set[uuid.UUID],
        organization_ids: set[uuid.UUID],
    ) -> dict[tuple[uuid.UUID, uuid.UUID], list[LabReferenceInterval]]:
        """Batch-load active LabReferenceIntervals keyed by (organization_id, parameter_id)."""
        if not parameter_ids or not organization_ids:
            return {}
        stmt = (
            select(LabReferenceInterval)
            .where(
                LabReferenceInterval.is_active.is_(True),
                LabReferenceInterval.parameter_id.in_(parameter_ids),
                LabReferenceInterval.organization_id.in_(organization_ids),
            )
            .order_by(
                LabReferenceInterval.laboratory_name.asc(),
                LabReferenceInterval.created_at.asc(),
            )
        )
        grouped: dict[tuple[uuid.UUID, uuid.UUID], list[LabReferenceInterval]] = {}
        for interval in self.session.scalars(stmt).all():
            grouped.setdefault((interval.organization_id, interval.parameter_id), []).append(
                interval
            )
        return grouped

    def fetch_active_conversion_rules_batch(
        self,
        *,
        parameter_ids: set[uuid.UUID],
    ) -> dict[tuple[uuid.UUID, str, str], UnitConversionRule]:
        """Batch-load active conversion rules keyed by (parameter_id, norm_from, norm_to)."""
        if not parameter_ids:
            return {}
        stmt = select(UnitConversionRule).where(
            UnitConversionRule.is_active.is_(True),
            UnitConversionRule.parameter_id.in_(parameter_ids),
        )
        rule_map: dict[tuple[uuid.UUID, str, str], UnitConversionRule] = {}
        for rule in self.session.scalars(stmt).all():
            from_norm = (normalize_unit_symbol(rule.from_unit) or rule.from_unit.strip()).lower()
            to_norm = (normalize_unit_symbol(rule.to_unit) or rule.to_unit.strip()).lower()
            rule_map[(rule.parameter_id, from_norm, to_norm)] = rule
        return rule_map
