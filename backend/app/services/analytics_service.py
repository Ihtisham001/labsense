"""Authorization-enforced longitudinal biomarker tracking, comparison, and pattern engine."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.core.test_catalogue_seed import (
    ensure_catalogue_seeded,
    normalize_test_label,
    normalize_unit_symbol,
)
from app.models.lab_report import LaboratoryReport, TestParameter, TestResult
from app.models.organization import (
    Organization,
    OrganizationRole,
    OrganizationStatus,
    PatientOrganization,
    PatientOrganizationStatus,
)
from app.models.patient import Patient
from app.models.test_catalogue import LabReferenceInterval, UnitConversionRule
from app.models.user import User, UserRole
from app.repositories.analytics_repository import LongitudinalAnalyticsRepository
from app.repositories.audit_repository import AuditRepository
from app.repositories.patient_repository import PatientRepository
from app.repositories.test_catalogue_repository import TestCatalogueRepository
from app.schemas.analytics import (
    AnalyticalPatternFlagResponse,
    AnalyticsCategorySummaryResponse,
    BiomarkerComparisonResponse,
    BiomarkerDetailResponse,
    BiomarkerMeasurementPointResponse,
    BiomarkerSeriesSummaryResponse,
    HistoricalResultsPageResponse,
    PatientAnalyticsOverviewResponse,
    ReferenceIntervalEvaluationResponse,
)
from app.schemas.test_catalogue import LabReferenceIntervalResponse
from app.services.authorization_service import authorize_patient_clinical_access

DEFAULT_ANALYTICS_PURPOSE = "clinical_review"

# Organizational read-only analytics access requires active membership + valid patient consent
# for the requested purpose. Unlike ``OCR_CLINICAL_APPROVAL_ROLES`` (which excludes ORG_ADMIN
# from editing, approving, or rejecting unverified OCR results), ORG_ADMIN may view read-only
# longitudinal analytics over already-confirmed results for operational/quality oversight
# when explicit patient consent permits it. VIEWER remains blocked in all cases.
ANALYTICS_CLINICAL_ROLES: set[OrganizationRole] = {
    OrganizationRole.ORG_ADMIN,
    OrganizationRole.DOCTOR,
    OrganizationRole.LABORATORY_STAFF,
}

# Default mathematical screening heuristics (overridable via Settings); never clinical thresholds.
CONSECUTIVE_CHANGE_THRESHOLD = Decimal("0.25")
SPARSE_GAP_DAYS = 365

ConversionRuleLookup = dict[tuple[uuid.UUID, str, str], UnitConversionRule]


def _get_heuristic_thresholds(settings: Settings | None = None) -> tuple[Decimal, int]:
    """Return configured mathematical screening thresholds (never clinical rules)."""
    cfg = settings or get_settings()
    return (
        getattr(cfg, "analytics_consecutive_change_threshold", CONSECUTIVE_CHANGE_THRESHOLD),
        getattr(cfg, "analytics_sparse_gap_days", SPARSE_GAP_DAYS),
    )


def _validate_date_range(start_date: date | None, end_date: date | None) -> None:
    if start_date is not None and end_date is not None and start_date > end_date:
        raise AppError(
            "Filter start_date cannot be after end_date.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_date_range",
        )


def _convert_with_cached_rules(
    *,
    param: TestParameter | None,
    numeric_value: Decimal | None,
    from_unit: str | None,
    to_unit: str | None,
    conversion_rules: ConversionRuleLookup,
) -> tuple[Decimal, dict[str, object], str]:
    """Perform analyte-specific numeric unit conversion in memory using preloaded rules."""
    if numeric_value is None or not numeric_value.is_finite():
        raise AppError(
            "Non-numeric or non-finite values cannot undergo unit conversion.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="qualitative_unit_conversion_forbidden",
        )
    if param is None:
        raise AppError(
            "Unmapped analytes without a canonical definition cannot be unit-converted.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="unsupported_unit_conversion",
        )
    if param.value_type == "qualitative":
        raise AppError(
            "Qualitative analytes do not support numeric unit conversion.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="qualitative_unit_conversion_forbidden",
        )
    if from_unit is None or not from_unit.strip():
        raise AppError(
            "Cannot apply unit conversion when the original reported unit is missing.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="missing_original_unit",
        )

    norm_from = normalize_unit_symbol(from_unit) or from_unit.strip()
    target_unit = (
        normalize_unit_symbol(to_unit) if to_unit and to_unit.strip() else param.standard_unit
    ) or param.standard_unit

    if norm_from.lower() == target_unit.lower():
        converted = numeric_value.quantize(Decimal("0.0001"))
        provenance: dict[str, object] = {
            "rule_id": None,
            "from_unit": from_unit,
            "normalized_from_unit": norm_from,
            "to_unit": target_unit,
            "multiplier": "1",
            "offset_value": "0",
            "formula_description": "Identity unit match (no scaling required)",
            "scientific_basis": "Identical unit representation",
            "source": "longitudinal_analytics_batch",
        }
        return converted, provenance, target_unit

    rule = conversion_rules.get((param.id, norm_from.lower(), target_unit.lower()))
    if rule is None:
        raise AppError(
            f"No validated conversion rule exists for {param.name} from "
            f"'{from_unit}' to '{target_unit}'.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="unsupported_unit_conversion",
        )

    try:
        converted_val = (numeric_value * rule.multiplier + rule.offset_value).quantize(
            Decimal("0.0001")
        )
    except InvalidOperation as exc:
        raise AppError(
            f"Numeric overflow during unit conversion for {param.name}.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="numeric_conversion_overflow",
        ) from exc

    provenance = {
        "rule_id": str(rule.id),
        "from_unit": from_unit,
        "normalized_from_unit": norm_from,
        "to_unit": rule.to_unit,
        "multiplier": str(rule.multiplier),
        "offset_value": str(rule.offset_value),
        "formula_description": rule.formula_description,
        "scientific_basis": rule.scientific_basis,
        "source": "longitudinal_analytics_batch",
    }
    return converted_val, provenance, rule.to_unit


def _ensure_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _compute_age_years(dob: date | None, at_dt: datetime) -> Decimal | None:
    if dob is None:
        return None
    ref_day = _ensure_utc(at_dt).date()
    years = ref_day.year - dob.year - ((ref_day.month, ref_day.day) < (dob.month, dob.day))
    return Decimal(max(years, 0))


def _normalize_patient_sex(raw: str | None) -> str | None:
    if not raw or not raw.strip():
        return None
    cleaned = raw.strip().lower()
    if cleaned in {"female", "f"}:
        return "female"
    if cleaned in {"male", "m"}:
        return "male"
    if cleaned in {"other", "non-binary", "nonbinary", "x"}:
        return "other"
    return None


def _resolve_measurement_date(
    result: TestResult, report: LaboratoryReport
) -> tuple[datetime, str]:
    if report.collected_at is not None:
        return _ensure_utc(report.collected_at), "collected_at"
    if report.reported_at is not None:
        return _ensure_utc(report.reported_at), "reported_at"
    if result.approved_at is not None:
        return _ensure_utc(result.approved_at), "approved_at"
    return _ensure_utc(result.created_at), "created_at"


def _authorize_analytics_scope(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    organization_id_header: uuid.UUID | None,
    operation: str,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
) -> tuple[Patient, uuid.UUID | None, str]:
    """Enforce patient ownership OR full 6-step tenant+consent access.

    Returns ``(patient, scope_organization_id, scope_mode)``.
    - Owning ``PATIENT`` accessing their own record receives multi-lab scope
      (``scope_organization_id = None`` unless ``organization_id_header`` explicitly narrows it).
    - Organization clinical/lab staff receive strict ``scope_organization_id`` isolation.
    """
    audit_repo = AuditRepository(db)
    patient_repo = PatientRepository(db)

    if current_user.role == UserRole.PATIENT:
        own_patient = patient_repo.get_by_user_id(current_user.id)
        if own_patient is None or own_patient.id != patient_id:
            audit_repo.record(
                actor_user_id=current_user.id,
                organization_id=organization_id_header,
                actor_role=current_user.role.value,
                action="analytics_access_denied",
                resource_type="patient",
                resource_id=str(patient_id),
                outcome="denied",
                ip_address_hash=ip_address_hash,
                metadata_json={"operation": operation, "reason": "patient_ownership_mismatch"},
            )
            db.commit()
            raise AppError(
                "You may only view longitudinal laboratory analytics for your own patient record.",
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="analytics_access_denied",
            )
        if organization_id_header is not None:
            org_row = db.scalar(
                select(Organization).where(
                    Organization.id == organization_id_header,
                    Organization.status == OrganizationStatus.ACTIVE,
                )
            )
            patient_link = (
                db.scalar(
                    select(PatientOrganization).where(
                        PatientOrganization.patient_id == own_patient.id,
                        PatientOrganization.organization_id == organization_id_header,
                        PatientOrganization.status == PatientOrganizationStatus.ACTIVE,
                    )
                )
                if org_row is not None
                else None
            )
            if org_row is None or patient_link is None:
                audit_repo.record(
                    actor_user_id=current_user.id,
                    organization_id=organization_id_header,
                    actor_role=current_user.role.value,
                    action="analytics_access_denied",
                    resource_type="organization",
                    resource_id=str(organization_id_header),
                    outcome="denied",
                    ip_address_hash=ip_address_hash,
                    metadata_json={
                        "operation": operation,
                        "reason": "patient_not_in_organization",
                    },
                )
                db.commit()
                raise AppError(
                    "You do not have an active patient relationship with this organization.",
                    status_code=status.HTTP_403_FORBIDDEN,
                    error_code="analytics_access_denied",
                )
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=organization_id_header,
            actor_role=current_user.role.value,
            action="analytics_read",
            resource_type="patient",
            resource_id=str(own_patient.id),
            outcome="success",
            ip_address_hash=ip_address_hash,
            metadata_json={"operation": operation, "scope": "patient_self"},
        )
        db.commit()
        return own_patient, organization_id_header, "patient_self_multi_lab"

    authorized = authorize_patient_clinical_access(
        db,
        current_user=current_user,
        organization_id=organization_id_header,
        patient_id=patient_id,
        required_org_roles=ANALYTICS_CLINICAL_ROLES,
        purpose=purpose,
        operation=operation,
        ip_address_hash=ip_address_hash,
    )
    return authorized.patient, authorized.org_context.organization.id, "organization_scoped"


def _evaluate_reference_interval(
    *,
    patient: Patient,
    result: TestResult,
    report: LaboratoryReport,
    param: TestParameter | None,
    linked_interval: LabReferenceInterval | None,
    org_intervals: list[LabReferenceInterval],
    conversion_rules: ConversionRuleLookup,
    orig_numeric_val: Decimal | None,
    orig_unit: str | None,
    eval_numeric_val: Decimal | None,
    eval_unit: str | None,
    measurement_dt: datetime,
) -> ReferenceIntervalEvaluationResponse:
    """Select applicable lab-specific or printed interval without inventing generic bounds."""
    norm_eval_unit = normalize_unit_symbol(eval_unit) if eval_unit else None
    norm_orig_unit = normalize_unit_symbol(orig_unit) if orig_unit else None
    raw_sex = patient.sex.strip() if patient.sex and patient.sex.strip() else None
    patient_sex = _normalize_patient_sex(patient.sex)
    patient_age = _compute_age_years(patient.date_of_birth, measurement_dt)
    lab_name_clean = report.lab_name.strip() if report.lab_name else ""
    lab_display_name = lab_name_clean or "unspecified laboratory"

    def _value_for_interval_unit(target_unit: str) -> tuple[Decimal | None, bool, bool]:
        """Return ``(value_in_target_unit, unit_compatible_or_converted, conversion_applied)``."""
        norm_target = normalize_unit_symbol(target_unit)
        if norm_target is None:
            return None, False, False
        if norm_eval_unit == norm_target and eval_numeric_val is not None:
            return eval_numeric_val, True, False
        if norm_orig_unit == norm_target and orig_numeric_val is not None:
            return orig_numeric_val, True, False
        if orig_numeric_val is None:
            return None, (norm_orig_unit == norm_target), False
        if param is not None and orig_unit:
            try:
                converted_val, _prov, _to = _convert_with_cached_rules(
                    param=param,
                    numeric_value=orig_numeric_val,
                    from_unit=orig_unit,
                    to_unit=target_unit,
                    conversion_rules=conversion_rules,
                )
                return converted_val, True, True
            except AppError:
                return None, False, False
        return None, False, False

    # 1. Explicit linked LabReferenceInterval chosen during clinical approval.
    if linked_interval is not None and linked_interval.is_active:
        val_for_linked, compat_ok, conv_used = _value_for_interval_unit(linked_interval.unit)
        if not compat_ok:
            return ReferenceIntervalEvaluationResponse(
                status="uncertain",
                source="linked_lab_interval",
                interval_id=linked_interval.id,
                laboratory_name=linked_interval.laboratory_name,
                unit=linked_interval.unit,
                sex_applicability=linked_interval.sex_applicability,
                age_min_years=linked_interval.age_min_years,
                age_max_years=linked_interval.age_max_years,
                reference_low=linked_interval.reference_low,
                reference_high=linked_interval.reference_high,
                reference_text=linked_interval.reference_text,
                position="unclassified",
                rationale=(
                    f"Explicitly linked interval from '{linked_interval.laboratory_name}' uses "
                    f"'{linked_interval.unit}', which cannot convert safely from "
                    f"'{orig_unit or ''}'."
                ),
            )
        has_numeric_bounds = (
            linked_interval.reference_low is not None or linked_interval.reference_high is not None
        )
        position = (
            _classify_numeric_against_bounds(
                val_for_linked,
                linked_interval.reference_low,
                linked_interval.reference_high,
            )
            if has_numeric_bounds
            else "unclassified"
        )
        eval_status = (
            "evaluated" if (has_numeric_bounds and val_for_linked is not None) else "uncertain"
        )
        conv_note = " after validated unit conversion" if conv_used else ""
        return ReferenceIntervalEvaluationResponse(
            status=eval_status,  # type: ignore[arg-type]
            source="linked_lab_interval",
            interval_id=linked_interval.id,
            laboratory_name=linked_interval.laboratory_name,
            unit=linked_interval.unit,
            sex_applicability=linked_interval.sex_applicability,
            age_min_years=linked_interval.age_min_years,
            age_max_years=linked_interval.age_max_years,
            reference_low=linked_interval.reference_low,
            reference_high=linked_interval.reference_high,
            reference_text=linked_interval.reference_text,
            position=position,
            rationale=(
                f"Evaluated against explicitly linked interval from "
                f"'{linked_interval.laboratory_name}' ({linked_interval.unit}){conv_note}."
                if eval_status == "evaluated"
                else (
                    f"Explicitly linked interval from '{linked_interval.laboratory_name}' "
                    "lacks comparable numeric bounds."
                )
            ),
        )

    # 2. Candidate organization LabReferenceIntervals (converting units when valid before compare).
    deferred_org_uncertainty: str | None = None
    if (
        param is not None
        and org_intervals
        and (norm_eval_unit is not None or norm_orig_unit is not None)
    ):
        direct_candidates: list[tuple[LabReferenceInterval, Decimal | None, bool]] = []
        convertible_candidates: list[tuple[LabReferenceInterval, Decimal | None, bool]] = []
        for iv in org_intervals:
            iv_unit_norm = normalize_unit_symbol(iv.unit)
            if norm_eval_unit is not None and iv_unit_norm == norm_eval_unit:
                direct_candidates.append((iv, eval_numeric_val, False))
            elif norm_orig_unit is not None and iv_unit_norm == norm_orig_unit:
                direct_candidates.append((iv, orig_numeric_val, False))
            else:
                conv_val, compat_ok, conv_used = _value_for_interval_unit(iv.unit)
                if compat_ok:
                    convertible_candidates.append((iv, conv_val, conv_used))

        unit_pool = direct_candidates if direct_candidates else convertible_candidates
        if unit_pool:
            if not lab_name_clean:
                deferred_org_uncertainty = (
                    "Report laboratory name is unavailable; cannot confirm which organization "
                    "laboratory interval applies."
                )
            else:
                lab_matched = [
                    item
                    for item in unit_pool
                    if item[0].laboratory_name.strip().lower() == lab_name_clean.lower()
                ]
                pool = lab_matched if lab_matched else unit_pool

                eligible: list[tuple[LabReferenceInterval, Decimal | None, bool]] = []
                uncertain_reasons: list[str] = []
                for iv, val_for_iv, conv_used in pool:
                    if iv.sex_applicability != "all":
                        if patient_sex is None:
                            reason_word = (
                                f"ambiguous ('{raw_sex}')" if raw_sex else "unavailable"
                            )
                            uncertain_reasons.append(
                                f"Interval '{iv.laboratory_name}' specifies "
                                f"sex='{iv.sex_applicability}', "
                                f"but patient sex is {reason_word}."
                            )
                            continue
                        if patient_sex == "other" and iv.sex_applicability != "other":
                            uncertain_reasons.append(
                                f"Patient sex is '{raw_sex or patient_sex}', which lacks a "
                                f"matching '{iv.sex_applicability}' interval; "
                                "automatic classification withheld."
                            )
                            continue
                        if patient_sex != iv.sex_applicability:
                            continue

                    if iv.age_min_years is not None or iv.age_max_years is not None:
                        if patient_age is None:
                            uncertain_reasons.append(
                                f"Interval '{iv.laboratory_name}' specifies age limits, "
                                "but patient date_of_birth is unavailable."
                            )
                            continue
                        if iv.age_min_years is not None and patient_age < iv.age_min_years:
                            continue
                        if iv.age_max_years is not None and patient_age > iv.age_max_years:
                            continue
                    eligible.append((iv, val_for_iv, conv_used))

                # Narrow to single demographic-specific interval only when zero ambiguity remains.
                if len(eligible) > 1 and not uncertain_reasons:
                    specific = [
                        item
                        for item in eligible
                        if item[0].sex_applicability != "all"
                        or item[0].age_min_years is not None
                        or item[0].age_max_years is not None
                    ]
                    if len(specific) == 1:
                        eligible = specific

                if len(eligible) == 1 and not uncertain_reasons:
                    iv, val_for_iv, conv_used = eligible[0]
                    has_numeric_bounds = (
                        iv.reference_low is not None or iv.reference_high is not None
                    )
                    position = (
                        _classify_numeric_against_bounds(
                            val_for_iv, iv.reference_low, iv.reference_high
                        )
                        if has_numeric_bounds
                        else "unclassified"
                    )
                    eval_status = (
                        "evaluated"
                        if (has_numeric_bounds and val_for_iv is not None)
                        else "uncertain"
                    )
                    conv_note = " after validated unit conversion" if conv_used else ""
                    return ReferenceIntervalEvaluationResponse(
                        status=eval_status,  # type: ignore[arg-type]
                        source="org_lab_interval",
                        interval_id=iv.id,
                        laboratory_name=iv.laboratory_name,
                        unit=iv.unit,
                        sex_applicability=iv.sex_applicability,
                        age_min_years=iv.age_min_years,
                        age_max_years=iv.age_max_years,
                        reference_low=iv.reference_low,
                        reference_high=iv.reference_high,
                        reference_text=iv.reference_text,
                        position=position,
                        rationale=(
                            f"Matched organization interval from '{iv.laboratory_name}' "
                            f"(sex={iv.sex_applicability}){conv_note}."
                            if eval_status == "evaluated"
                            else (
                                f"Organization interval from '{iv.laboratory_name}' "
                                "lacks comparable numeric bounds."
                            )
                        ),
                    )

                if len(eligible) > 1 or uncertain_reasons:
                    deferred_org_uncertainty = (
                        "Multiple overlapping laboratory reference intervals matched; "
                        "automatic classification withheld."
                        if len(eligible) > 1
                        else uncertain_reasons[0]
                    )

    # 3. Preserve original report-printed bounds in the report's original unit.
    has_printed_range = (
        result.reference_low is not None
        or result.reference_high is not None
        or result.reference_range_text
    )
    if has_printed_range:
        printed_unit = orig_unit or result.unit or None
        printed_val = (
            eval_numeric_val
            if (norm_eval_unit is None or norm_orig_unit == norm_eval_unit)
            else orig_numeric_val
        )
        has_numeric_bounds = result.reference_low is not None or result.reference_high is not None
        position = (
            _classify_numeric_against_bounds(
                printed_val, result.reference_low, result.reference_high
            )
            if has_numeric_bounds
            else "unclassified"
        )
        eval_status = (
            "evaluated" if (has_numeric_bounds and printed_val is not None) else "uncertain"
        )
        return ReferenceIntervalEvaluationResponse(
            status=eval_status,  # type: ignore[arg-type]
            source="report_printed_range",
            laboratory_name=lab_name_clean or None,
            unit=printed_unit,
            reference_low=result.reference_low,
            reference_high=result.reference_high,
            reference_text=result.reference_range_text,
            position=position,
            rationale=(
                f"Evaluated against report-printed interval from '{lab_display_name}'."
                if eval_status == "evaluated"
                else (
                    f"Report from '{lab_display_name}' includes unstructured or "
                    "non-numeric interval context only."
                )
            ),
        )

    if deferred_org_uncertainty is not None:
        return ReferenceIntervalEvaluationResponse(
            status="uncertain",
            source="none",
            position="unclassified",
            rationale=deferred_org_uncertainty,
        )

    return ReferenceIntervalEvaluationResponse(
        status="missing",
        source="none",
        position="unclassified",
        rationale=(
            "No applicable laboratory reference interval available; no generic range invented."
        ),
    )


def _classify_numeric_against_bounds(
    val: Decimal | None,
    low: Decimal | None,
    high: Decimal | None,
) -> str:
    if val is None or not val.is_finite() or (low is None and high is None):
        return "unclassified"
    if low is not None and val < low:
        return "below_reference"
    if high is not None and val > high:
        return "above_reference"
    return "within_reference"


def _build_measurement_point(
    *,
    patient: Patient,
    result: TestResult,
    report: LaboratoryReport,
    param: TestParameter | None,
    linked_interval: LabReferenceInterval | None,
    org_intervals: list[LabReferenceInterval],
    conversion_rules: ConversionRuleLookup,
    target_chart_unit: str | None,
) -> BiomarkerMeasurementPointResponse:
    meas_dt, meas_source = _resolve_measurement_date(result, report)
    orig_text = result.original_value_text or (
        str(result.numeric_value) if result.numeric_value is not None else (result.text_value or "")
    )
    orig_num = (
        result.original_numeric_value
        if result.original_numeric_value is not None
        else result.numeric_value
    )
    is_numeric = orig_num is not None and orig_num.is_finite()
    orig_unit = result.original_unit if result.original_unit is not None else (result.unit or "")

    comp_num: Decimal | None = None
    comp_unit: str | None = None
    conv_applied = False
    conv_provenance: dict[str, object] | None = (
        dict(result.conversion_provenance_json) if result.conversion_provenance_json else None
    )
    chart_compatible = False
    compat_note = "Qualitative or non-numeric result preserved verbatim."

    if is_numeric and orig_num is not None:
        norm_orig_unit = normalize_unit_symbol(orig_unit)
        norm_target = normalize_unit_symbol(target_chart_unit) if target_chart_unit else None

        if (
            result.unit_conversion_applied
            and result.standardized_numeric_value is not None
            and result.standardized_unit is not None
            and (
                norm_target is None
                or normalize_unit_symbol(result.standardized_unit) == norm_target
            )
        ):
            comp_num = result.standardized_numeric_value
            comp_unit = result.standardized_unit
            conv_applied = True
            chart_compatible = True
            compat_note = f"Using previously verified conversion to {result.standardized_unit}."
        elif (
            norm_orig_unit is not None
            and norm_target is not None
            and norm_orig_unit == norm_target
        ):
            comp_num = orig_num
            comp_unit = target_chart_unit or orig_unit
            chart_compatible = True
            compat_note = "Original unit matches series display unit."
        elif param is not None and norm_target is not None and orig_unit:
            try:
                converted_val, provenance, converted_unit = _convert_with_cached_rules(
                    param=param,
                    numeric_value=orig_num,
                    from_unit=orig_unit,
                    to_unit=target_chart_unit or param.standard_unit,
                    conversion_rules=conversion_rules,
                )
                comp_num = converted_val
                comp_unit = converted_unit
                conv_applied = True
                conv_provenance = provenance
                chart_compatible = True
                compat_note = (
                    f"Converted via validated rule from '{orig_unit}' to '{comp_unit}'."
                )
            except AppError as exc:
                chart_compatible = False
                compat_note = exc.message
        else:
            chart_compatible = False
            compat_note = (
                "Missing or incompatible unit; excluded from numeric chart/trend math."
            )

    eval_num = comp_num if chart_compatible else orig_num
    eval_unit = comp_unit if chart_compatible else orig_unit
    ref_eval = _evaluate_reference_interval(
        patient=patient,
        result=result,
        report=report,
        param=param,
        linked_interval=linked_interval,
        org_intervals=org_intervals,
        conversion_rules=conversion_rules,
        orig_numeric_val=orig_num,
        orig_unit=orig_unit,
        eval_numeric_val=eval_num,
        eval_unit=eval_unit,
        measurement_dt=meas_dt,
    )

    return BiomarkerMeasurementPointResponse(
        result_id=result.id,
        report_id=report.id,
        document_id=report.document_id,
        organization_id=report.organization_id,
        laboratory_name=report.lab_name,
        report_code=report.report_code,
        measurement_date=meas_dt,
        measurement_date_source=meas_source,  # type: ignore[arg-type]
        parameter_id=param.id if param else None,
        canonical_code=param.code if param else None,
        canonical_name=param.name if param else None,
        category=param.category if param else None,
        category_slug=param.category_slug if param else None,
        raw_parameter_name=result.raw_parameter_name,
        is_numeric=is_numeric,
        original_value_text=orig_text,
        original_numeric_value=orig_num,
        original_unit=orig_unit,
        comparable_numeric_value=comp_num,
        comparable_unit=comp_unit,
        unit_conversion_applied=conv_applied,
        conversion_provenance=conv_provenance,
        chart_compatible=chart_compatible,
        unit_compatibility_note=compat_note,
        printed_flag=result.printed_flag,
        reference_evaluation=ref_eval,
    )


def _compare_points(
    *,
    parameter_id: uuid.UUID | None,
    canonical_code: str | None,
    canonical_name: str,
    prev_point: BiomarkerMeasurementPointResponse | None,
    latest_point: BiomarkerMeasurementPointResponse | None,
) -> BiomarkerComparisonResponse:
    if prev_point is None or latest_point is None:
        return BiomarkerComparisonResponse(
            parameter_id=parameter_id,
            canonical_code=canonical_code,
            canonical_name=canonical_name,
            comparison_status="insufficient_data",
            previous_measurement=prev_point,
            latest_measurement=latest_point,
            direction="not_comparable",
            reference_interval_context=(
                latest_point.reference_evaluation if latest_point else None
            ),
        )

    if not prev_point.is_numeric or not latest_point.is_numeric:
        return BiomarkerComparisonResponse(
            parameter_id=parameter_id,
            canonical_code=canonical_code,
            canonical_name=canonical_name,
            comparison_status="qualitative_not_comparable",
            previous_measurement=prev_point,
            latest_measurement=latest_point,
            direction="not_comparable",
            reference_interval_context=latest_point.reference_evaluation,
        )

    if (
        not prev_point.chart_compatible
        or not latest_point.chart_compatible
        or prev_point.comparable_numeric_value is None
        or latest_point.comparable_numeric_value is None
        or not prev_point.comparable_numeric_value.is_finite()
        or not latest_point.comparable_numeric_value.is_finite()
        or normalize_unit_symbol(prev_point.comparable_unit)
        != normalize_unit_symbol(latest_point.comparable_unit)
    ):
        return BiomarkerComparisonResponse(
            parameter_id=parameter_id,
            canonical_code=canonical_code,
            canonical_name=canonical_name,
            comparison_status="incompatible_units",
            previous_measurement=prev_point,
            latest_measurement=latest_point,
            direction="not_comparable",
            percentage_change_note="Units are missing or incompatible without validated rule.",
            reference_interval_context=latest_point.reference_evaluation,
        )

    prev_val = prev_point.comparable_numeric_value
    latest_val = latest_point.comparable_numeric_value
    diff = (latest_val - prev_val).quantize(Decimal("0.0001"))

    if diff > Decimal("0"):
        direction = "increased"
    elif diff < Decimal("0"):
        direction = "decreased"
    else:
        direction = "unchanged"

    pct_change: Decimal | None = None
    pct_note: str | None = None
    if prev_val != Decimal("0"):
        pct_change = (((latest_val - prev_val) / abs(prev_val)) * Decimal("100")).quantize(
            Decimal("0.01")
        )
    else:
        pct_note = "Percentage change undefined because previous measurement equals zero."

    return BiomarkerComparisonResponse(
        parameter_id=parameter_id,
        canonical_code=canonical_code,
        canonical_name=canonical_name,
        comparison_status="compared",
        previous_measurement=prev_point,
        latest_measurement=latest_point,
        comparable_unit=latest_point.comparable_unit or prev_point.comparable_unit,
        absolute_difference=diff,
        percentage_change=pct_change,
        percentage_change_note=pct_note,
        direction=direction,  # type: ignore[arg-type]
        reference_interval_context=latest_point.reference_evaluation,
    )


def _detect_unusual_patterns(
    *,
    canonical_name: str,
    canonical_code: str | None,
    parameter_id: uuid.UUID | None,
    points: list[BiomarkerMeasurementPointResponse],
    change_threshold: Decimal = CONSECUTIVE_CHANGE_THRESHOLD,
    sparse_gap_days: int = SPARSE_GAP_DAYS,
) -> list[AnalyticalPatternFlagResponse]:
    flags: list[AnalyticalPatternFlagResponse] = []

    if len(points) == 1:
        only = points[0]
        flags.append(
            AnalyticalPatternFlagResponse(
                flag_id=f"{only.result_id}:sparse",
                parameter_id=parameter_id,
                canonical_code=canonical_code,
                canonical_name=canonical_name,
                flag_type="sparse_or_missing_history",
                severity="info",
                title="Single measurement recorded (no baseline yet)",
                explanation=(
                    f"Only one verified measurement for {canonical_name} "
                    f"({only.original_value_text} {only.original_unit}) exists in this scope. "
                    "Reflects recording history count only and does not imply disease."
                ),
                rule_basis=(
                    "Longitudinal baseline check: count == 1 verified measurement (cadence only)."
                ),
                measurement_date=only.measurement_date,
                result_id=only.result_id,
            )
        )

    # 1. Outside applicable reference interval check (skipped if interval missing/uncertain).
    for pt in points:
        ev = pt.reference_evaluation
        if ev.status == "evaluated" and ev.position in {"below_reference", "above_reference"}:
            comparator = (
                "above upper bound" if ev.position == "above_reference" else "below lower bound"
            )
            val_display = (
                f"{pt.comparable_numeric_value} {pt.comparable_unit}"
                if pt.chart_compatible and pt.comparable_numeric_value is not None
                else f"{pt.original_value_text} {pt.original_unit}".strip()
            )
            low_str = "—" if ev.reference_low is None else str(ev.reference_low)
            high_str = "—" if ev.reference_high is None else str(ev.reference_high)
            bounds = f"{low_str} – {high_str} {ev.unit or ''}".strip()
            flags.append(
                AnalyticalPatternFlagResponse(
                    flag_id=f"{pt.result_id}:outside_ref",
                    parameter_id=parameter_id,
                    canonical_code=canonical_code,
                    canonical_name=canonical_name,
                    flag_type="outside_reference_interval",
                    severity="attention",
                    title=f"{canonical_name} outside laboratory reference interval",
                    explanation=(
                        f"Verified measurement on {pt.measurement_date.date().isoformat()} "
                        f"({val_display}) lies {comparator} of interval [{bounds}] "
                        f"from {ev.source} ({ev.laboratory_name or 'report'})."
                    ),
                    rule_basis=(
                        "Numeric bound check against unambiguous laboratory reference interval."
                    ),
                    measurement_date=pt.measurement_date,
                    result_id=pt.result_id,
                )
            )

    # 2. Adjacent chronological checks (never skip non-numeric/incompatible intermediate points).
    threshold_pct_display = (change_threshold * Decimal("100")).normalize()
    for prev_pt, curr_pt in zip(points, points[1:], strict=False):
        gap_days = (curr_pt.measurement_date.date() - prev_pt.measurement_date.date()).days
        if gap_days > sparse_gap_days:
            flags.append(
                AnalyticalPatternFlagResponse(
                    flag_id=f"{curr_pt.result_id}:gap",
                    parameter_id=parameter_id,
                    canonical_code=canonical_code,
                    canonical_name=canonical_name,
                    flag_type="sparse_or_missing_history",
                    severity="info",
                    title=f"Extended gap between {canonical_name} measurements",
                    explanation=(
                        f"{gap_days} days elapsed between "
                        f"{prev_pt.measurement_date.date().isoformat()} and "
                        f"{curr_pt.measurement_date.date().isoformat()}. "
                        "Reflects measurement timing only and does not imply disease or "
                        "clinical deterioration."
                    ),
                    rule_basis=(
                        f"Configurable calendar cadence check: delta_days > {sparse_gap_days} "
                        "(informational timing heuristic only)."
                    ),
                    measurement_date=curr_pt.measurement_date,
                    result_id=curr_pt.result_id,
                )
            )

        if (
            not prev_pt.is_numeric
            or not curr_pt.is_numeric
            or not prev_pt.chart_compatible
            or not curr_pt.chart_compatible
            or prev_pt.comparable_numeric_value is None
            or curr_pt.comparable_numeric_value is None
            or not prev_pt.comparable_numeric_value.is_finite()
            or not curr_pt.comparable_numeric_value.is_finite()
            or prev_pt.comparable_numeric_value == Decimal("0")
            or normalize_unit_symbol(prev_pt.comparable_unit)
            != normalize_unit_symbol(curr_pt.comparable_unit)
        ):
            continue

        p_val = prev_pt.comparable_numeric_value
        c_val = curr_pt.comparable_numeric_value
        rel_change = abs(c_val - p_val) / abs(p_val)
        if rel_change >= change_threshold:
            pct = (rel_change * Decimal("100")).quantize(Decimal("0.1"))
            verb = "increased" if c_val > p_val else "decreased"
            flags.append(
                AnalyticalPatternFlagResponse(
                    flag_id=f"{curr_pt.result_id}:step_change",
                    parameter_id=parameter_id,
                    canonical_code=canonical_code,
                    canonical_name=canonical_name,
                    flag_type="large_consecutive_change",
                    severity="attention",
                    title=f"Notable consecutive numerical shift in {canonical_name}",
                    explanation=(
                        f"Measurement {verb} by {pct}% from {p_val} "
                        f"({prev_pt.measurement_date.date().isoformat()}) to {c_val} "
                        f"({curr_pt.measurement_date.date().isoformat()}) "
                        f"{curr_pt.comparable_unit or ''}."
                    ),
                    rule_basis=(
                        "Configurable mathematical screening heuristic: "
                        f"|curr - prev| / |prev| >= {change_threshold} "
                        f"({threshold_pct_display}% heuristic; not a clinical threshold)."
                    ),
                    measurement_date=curr_pt.measurement_date,
                    result_id=curr_pt.result_id,
                )
            )

    # 3. Monotonic 3-point check strictly across the latest 3 consecutive measurements.
    if len(points) >= 3:
        tail = points[-3:]
        all_numeric_compatible = all(
            pt.is_numeric
            and pt.chart_compatible
            and pt.comparable_numeric_value is not None
            and pt.comparable_numeric_value.is_finite()
            for pt in tail
        )
        units_equal = (
            len({normalize_unit_symbol(pt.comparable_unit) for pt in tail if pt.comparable_unit})
            == 1
            and all(pt.comparable_unit is not None for pt in tail)
        )
        if all_numeric_compatible and units_equal:
            v0 = tail[0].comparable_numeric_value
            v1 = tail[1].comparable_numeric_value
            v2 = tail[2].comparable_numeric_value
            assert v0 is not None and v1 is not None and v2 is not None
            if (v0 < v1 < v2) or (v0 > v1 > v2):
                direction_word = "upward" if v2 > v0 else "downward"
                flags.append(
                    AnalyticalPatternFlagResponse(
                        flag_id=f"{tail[-1].result_id}:monotone_trend",
                        parameter_id=parameter_id,
                        canonical_code=canonical_code,
                        canonical_name=canonical_name,
                        flag_type="monotone_consecutive_trend",
                        severity="info",
                        title=f"3-point monotonic {direction_word} trajectory",
                        explanation=(
                            f"Latest three consecutive verified {canonical_name} measurements "
                            f"moved monotonically ({v0} -> {v1} -> {v2} "
                            f"{tail[-1].comparable_unit or ''})."
                        ),
                        rule_basis=(
                            "Strict monotonic sequence across latest 3 adjacent comparable points."
                        ),
                        measurement_date=tail[-1].measurement_date,
                        result_id=tail[-1].result_id,
                    )
                )

    return flags


RawMeasurementRow = tuple[
    TestResult, LaboratoryReport, TestParameter | None, LabReferenceInterval | None
]


def _determine_series_display_unit(
    *,
    param: TestParameter | None,
    raw_rows: list[RawMeasurementRow],
    conversion_rules: ConversionRuleLookup,
) -> tuple[str | None, bool, str | None]:
    """Choose a unit for chart plotting only if all numeric points match or convert validly."""
    numeric_rows = [
        (res, rpt)
        for res, rpt, _p, _iv in raw_rows
        if (res.original_numeric_value is not None or res.numeric_value is not None)
    ]
    if not numeric_rows:
        return (param.standard_unit if param else None), True, None

    raw_units = [
        (res.original_unit if res.original_unit is not None else (res.unit or ""))
        for res, _ in numeric_rows
    ]
    if any(not u.strip() for u in raw_units):
        return (
            None,
            False,
            "One or more numeric measurements omit units; missing units are never inferred.",
        )

    normalized_units = {normalize_unit_symbol(u) for u in raw_units}
    if len(normalized_units) == 1:
        sole_unit = next(iter(normalized_units))
        return sole_unit, True, None

    if param is None:
        return (
            None,
            False,
            "Mixed units across unmapped historical results cannot be combined safely.",
        )

    # Mixed units for a canonical analyte: combine only if every point converts validly in memory.
    target = param.standard_unit
    for res, _ in numeric_rows:
        u = res.original_unit if res.original_unit is not None else res.unit
        num = (
            res.original_numeric_value
            if res.original_numeric_value is not None
            else res.numeric_value
        )
        if normalize_unit_symbol(u) == normalize_unit_symbol(target):
            continue
        try:
            _convert_with_cached_rules(
                param=param,
                numeric_value=num,
                from_unit=u,
                to_unit=target,
                conversion_rules=conversion_rules,
            )
        except AppError as exc:
            return None, False, exc.message

    return target, True, None


def get_patient_analytics_overview(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    category_slug: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
    settings: Settings | None = None,
    authorization_operation: str = "analytics.overview.read",
) -> PatientAnalyticsOverviewResponse:
    """Return authorized longitudinal biomarker trajectories, comparisons, and pattern flags."""
    _validate_date_range(start_date, end_date)
    patient, scope_org_id, scope_mode = _authorize_analytics_scope(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        operation=authorization_operation,
        purpose=purpose,
        ip_address_hash=ip_address_hash,
    )
    ensure_catalogue_seeded(db)
    change_threshold, sparse_gap_days = _get_heuristic_thresholds(settings)

    repo = LongitudinalAnalyticsRepository(db)
    filtered_rows = repo.fetch_verified_measurements(
        patient_id=patient.id,
        organization_id=scope_org_id,
        category_slug=category_slug,
        start_date=start_date,
        end_date=end_date,
    )

    param_ids: set[uuid.UUID] = set()
    org_ids: set[uuid.UUID] = set()
    canonical_groups: dict[uuid.UUID, list[RawMeasurementRow]] = {}
    unmapped_rows: list[RawMeasurementRow] = []
    for row in filtered_rows:
        _res, rpt, param, _linked_iv = row
        if param is not None:
            param_ids.add(param.id)
            canonical_groups.setdefault(param.id, []).append(row)
        else:
            unmapped_rows.append(row)
        if rpt.organization_id is not None:
            org_ids.add(rpt.organization_id)

    intervals_map = repo.fetch_active_intervals_batch(
        parameter_ids=param_ids,
        organization_ids=org_ids,
    )
    conversion_rules = repo.fetch_active_conversion_rules_batch(parameter_ids=param_ids)

    series_list: list[BiomarkerSeriesSummaryResponse] = []
    all_flags: list[AnalyticalPatternFlagResponse] = []
    cat_stats: dict[str, dict[str, object]] = {}

    for _param_id, group_rows in canonical_groups.items():
        param = group_rows[0][2]
        assert param is not None
        display_unit, unit_ok, incompat_reason = _determine_series_display_unit(
            param=param,
            raw_rows=group_rows,
            conversion_rules=conversion_rules,
        )
        points = [
            _build_measurement_point(
                patient=patient,
                result=res,
                report=rpt,
                param=param,
                linked_interval=linked_iv,
                org_intervals=intervals_map.get((rpt.organization_id, param.id), [])
                if rpt.organization_id
                else [],
                conversion_rules=conversion_rules,
                target_chart_unit=display_unit if unit_ok else None,
            )
            for res, rpt, _p, linked_iv in group_rows
        ]
        points.sort(key=lambda p: p.measurement_date)
        latest_pt = points[-1] if points else None
        prev_pt = points[-2] if len(points) >= 2 else None
        comparison = _compare_points(
            parameter_id=param.id,
            canonical_code=param.code,
            canonical_name=param.name,
            prev_point=prev_pt,
            latest_point=latest_pt,
        )
        flags = _detect_unusual_patterns(
            canonical_name=param.name,
            canonical_code=param.code,
            parameter_id=param.id,
            points=points,
            change_threshold=change_threshold,
            sparse_gap_days=sparse_gap_days,
        )
        all_flags.extend(flags)

        cat_slug = param.category_slug or normalize_test_label(param.category).replace(" ", "_")
        if cat_slug not in cat_stats:
            cat_stats[cat_slug] = {"name": param.category, "biomarkers": 0, "measurements": 0}
        cat_stats[cat_slug]["biomarkers"] = int(cat_stats[cat_slug]["biomarkers"]) + 1
        cat_stats[cat_slug]["measurements"] = int(cat_stats[cat_slug]["measurements"]) + len(
            points
        )

        series_list.append(
            BiomarkerSeriesSummaryResponse(
                group_key=f"param:{param.code}",
                is_canonical=True,
                parameter_id=param.id,
                canonical_code=param.code,
                canonical_name=param.name,
                category=param.category,
                category_slug=cat_slug,
                standard_unit=param.standard_unit,
                display_unit=display_unit,
                unit_compatible=unit_ok,
                unit_incompatibility_reason=incompat_reason,
                measurement_count=len(points),
                latest_measurement=latest_pt,
                previous_measurement=prev_pt,
                comparison=comparison,
                active_reference_interval=(
                    latest_pt.reference_evaluation if latest_pt else None
                ),
                measurements=points,
                flags=flags,
            )
        )

    series_list.sort(key=lambda s: ((s.category or ""), s.canonical_name))

    unmapped_points = [
        _build_measurement_point(
            patient=patient,
            result=res,
            report=rpt,
            param=None,
            linked_interval=linked_iv,
            org_intervals=[],
            conversion_rules=conversion_rules,
            target_chart_unit=None,
        )
        for res, rpt, _p, linked_iv in unmapped_rows
    ]
    unmapped_points.sort(key=lambda p: p.measurement_date)

    categories = [
        AnalyticsCategorySummaryResponse(
            slug=slug,
            name=str(meta["name"]),
            biomarker_count=int(meta["biomarkers"]),
            measurement_count=int(meta["measurements"]),
        )
        for slug, meta in sorted(cat_stats.items(), key=lambda kv: str(kv[1]["name"]))
    ]

    return PatientAnalyticsOverviewResponse(
        patient_id=patient.id,
        scope_organization_id=scope_org_id,
        scope_mode=scope_mode,  # type: ignore[arg-type]
        start_date=start_date,
        end_date=end_date,
        total_verified_results=len(filtered_rows),
        canonical_biomarker_count=len(series_list),
        unmapped_result_count=len(unmapped_points),
        categories=categories,
        series=series_list,
        unmapped_results=unmapped_points,
        flags=all_flags,
    )


def get_biomarker_detail(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    parameter_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
    settings: Settings | None = None,
) -> BiomarkerDetailResponse:
    """Return longitudinal series, intervals, comparison, and flags for one canonical test."""
    _validate_date_range(start_date, end_date)
    patient, scope_org_id, _scope_mode = _authorize_analytics_scope(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        operation="analytics.biomarker.read",
        purpose=purpose,
        ip_address_hash=ip_address_hash,
    )
    ensure_catalogue_seeded(db)
    change_threshold, sparse_gap_days = _get_heuristic_thresholds(settings)

    cat_repo = TestCatalogueRepository(db)
    param = cat_repo.get_parameter_by_id(parameter_id)
    if param is None:
        raise AppError(
            "Canonical test parameter was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="test_parameter_not_found",
        )
    if (
        scope_org_id is not None
        and param.organization_id is not None
        and param.organization_id != scope_org_id
    ):
        raise AppError(
            "Cross-organization access to laboratory biomarker definitions is prohibited.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="cross_tenant_access_denied",
        )

    repo = LongitudinalAnalyticsRepository(db)
    filtered_rows = repo.fetch_verified_measurements(
        patient_id=patient.id,
        organization_id=scope_org_id,
        parameter_id=param.id,
        start_date=start_date,
        end_date=end_date,
    )
    if scope_org_id is None and param.organization_id is not None and not filtered_rows:
        raise AppError(
            "Canonical test parameter was not found for this patient.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="test_parameter_not_found",
        )
    org_ids: set[uuid.UUID] = {
        rpt.organization_id
        for _res, rpt, _p, _iv in filtered_rows
        if rpt.organization_id is not None
    }

    intervals_map = repo.fetch_active_intervals_batch(
        parameter_ids={param.id},
        organization_ids=org_ids,
    )
    conversion_rules = repo.fetch_active_conversion_rules_batch(parameter_ids={param.id})

    display_unit, unit_ok, incompat_reason = _determine_series_display_unit(
        param=param,
        raw_rows=filtered_rows,
        conversion_rules=conversion_rules,
    )
    points = [
        _build_measurement_point(
            patient=patient,
            result=res,
            report=rpt,
            param=param,
            linked_interval=linked_iv,
            org_intervals=intervals_map.get((rpt.organization_id, param.id), [])
            if rpt.organization_id
            else [],
            conversion_rules=conversion_rules,
            target_chart_unit=display_unit if unit_ok else None,
        )
        for res, rpt, _p, linked_iv in filtered_rows
    ]
    points.sort(key=lambda p: p.measurement_date)
    latest_pt = points[-1] if points else None
    prev_pt = points[-2] if len(points) >= 2 else None
    comparison = _compare_points(
        parameter_id=param.id,
        canonical_code=param.code,
        canonical_name=param.name,
        prev_point=prev_pt,
        latest_point=latest_pt,
    )
    flags = _detect_unusual_patterns(
        canonical_name=param.name,
        canonical_code=param.code,
        parameter_id=param.id,
        points=points,
        change_threshold=change_threshold,
        sparse_gap_days=sparse_gap_days,
    )

    applicable_intervals: list[LabReferenceIntervalResponse] = []
    if scope_org_id is not None:
        raw_ivs = cat_repo.list_reference_intervals_for_org(
            organization_id=scope_org_id,
            parameter_id=param.id,
        )
        applicable_intervals = [
            LabReferenceIntervalResponse(
                id=iv.id,
                organization_id=iv.organization_id,
                parameter_id=iv.parameter_id,
                parameter_code=p.code,
                parameter_name=p.name,
                laboratory_name=iv.laboratory_name,
                unit=iv.unit,
                interval_type=iv.interval_type,
                sex_applicability=iv.sex_applicability,
                age_min_years=iv.age_min_years,
                age_max_years=iv.age_max_years,
                reference_low=iv.reference_low,
                reference_high=iv.reference_high,
                reference_text=iv.reference_text,
                source_note=iv.source_note,
                is_active=iv.is_active,
                created_at=iv.created_at,
                updated_at=iv.updated_at,
            )
            for iv, p in raw_ivs
        ]

    series = BiomarkerSeriesSummaryResponse(
        group_key=f"param:{param.code}",
        is_canonical=True,
        parameter_id=param.id,
        canonical_code=param.code,
        canonical_name=param.name,
        category=param.category,
        category_slug=param.category_slug,
        standard_unit=param.standard_unit,
        display_unit=display_unit,
        unit_compatible=unit_ok,
        unit_incompatibility_reason=incompat_reason,
        measurement_count=len(points),
        latest_measurement=latest_pt,
        previous_measurement=prev_pt,
        comparison=comparison,
        active_reference_interval=latest_pt.reference_evaluation if latest_pt else None,
        measurements=points,
        flags=flags,
    )

    return BiomarkerDetailResponse(
        patient_id=patient.id,
        scope_organization_id=scope_org_id,
        series=series,
        applicable_intervals=applicable_intervals,
    )


def compare_patient_measurements(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    parameter_id: uuid.UUID,
    previous_result_id: uuid.UUID | None = None,
    latest_result_id: uuid.UUID | None = None,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
) -> BiomarkerComparisonResponse:
    """Compare either two specified result IDs or latest vs. previous for one biomarker."""
    detail = get_biomarker_detail(
        db,
        current_user=current_user,
        patient_id=patient_id,
        parameter_id=parameter_id,
        organization_id_header=organization_id_header,
        purpose=purpose,
        ip_address_hash=ip_address_hash,
    )
    points = detail.series.measurements
    if previous_result_id is None and latest_result_id is None:
        if detail.series.comparison is not None:
            return detail.series.comparison
        return BiomarkerComparisonResponse(
            parameter_id=detail.series.parameter_id,
            canonical_code=detail.series.canonical_code,
            canonical_name=detail.series.canonical_name,
            comparison_status="insufficient_data",
            direction="not_comparable",
        )

    by_id = {pt.result_id: pt for pt in points}
    prev_pt = by_id.get(previous_result_id) if previous_result_id else None
    latest_pt = by_id.get(latest_result_id) if latest_result_id else None
    if (previous_result_id and prev_pt is None) or (latest_result_id and latest_pt is None):
        raise AppError(
            "One or both selected measurements do not belong to this biomarker or scope.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="measurement_not_found",
        )

    # If the series had a third incompatible unit blocking series-wide conversion, still allow
    # valid pairwise conversion between the two explicitly selected points when a rule exists.
    if (
        prev_pt is not None
        and latest_pt is not None
        and prev_pt.is_numeric
        and latest_pt.is_numeric
        and prev_pt.original_numeric_value is not None
        and latest_pt.original_numeric_value is not None
        and normalize_unit_symbol(prev_pt.comparable_unit)
        != normalize_unit_symbol(latest_pt.comparable_unit)
        and detail.series.parameter_id is not None
    ):
        param = TestCatalogueRepository(db).get_parameter_by_id(detail.series.parameter_id)
        rules = LongitudinalAnalyticsRepository(db).fetch_active_conversion_rules_batch(
            parameter_ids={detail.series.parameter_id}
        )
        target_u = detail.series.standard_unit
        converted_pair: list[BiomarkerMeasurementPointResponse] = []
        for pt in (prev_pt, latest_pt):
            if target_u and (
                normalize_unit_symbol(pt.original_unit) != normalize_unit_symbol(target_u)
            ):
                try:
                    c_val, c_prov, c_unit = _convert_with_cached_rules(
                        param=param,
                        numeric_value=pt.original_numeric_value,
                        from_unit=pt.original_unit,
                        to_unit=target_u,
                        conversion_rules=rules,
                    )
                    converted_pair.append(
                        pt.model_copy(
                            update={
                                "comparable_numeric_value": c_val,
                                "comparable_unit": c_unit,
                                "unit_conversion_applied": True,
                                "conversion_provenance": c_prov,
                                "chart_compatible": True,
                            }
                        )
                    )
                    continue
                except AppError:
                    pass
            converted_pair.append(pt)
        prev_pt, latest_pt = converted_pair[0], converted_pair[1]

    return _compare_points(
        parameter_id=detail.series.parameter_id,
        canonical_code=detail.series.canonical_code,
        canonical_name=detail.series.canonical_name,
        prev_point=prev_pt,
        latest_point=latest_pt,
    )


def list_patient_historical_results(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    parameter_id: uuid.UUID | None = None,
    category_slug: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    offset: int = 0,
    limit: int = 50,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
) -> HistoricalResultsPageResponse:
    """Return paginated verified chronological measurements using SQL pagination."""
    _validate_date_range(start_date, end_date)
    patient, scope_org_id, _scope_mode = _authorize_analytics_scope(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        operation="analytics.results.list",
        purpose=purpose,
        ip_address_hash=ip_address_hash,
    )

    ensure_catalogue_seeded(db)
    repo = LongitudinalAnalyticsRepository(db)
    sliced, total = repo.fetch_verified_measurements_page(
        patient_id=patient.id,
        organization_id=scope_org_id,
        parameter_id=parameter_id,
        category_slug=category_slug,
        start_date=start_date,
        end_date=end_date,
        offset=offset,
        limit=limit,
    )

    param_ids: set[uuid.UUID] = {param.id for _r, _rpt, param, _iv in sliced if param is not None}
    org_ids: set[uuid.UUID] = {
        rpt.organization_id for _r, rpt, _p, _iv in sliced if rpt.organization_id is not None
    }

    intervals_map = repo.fetch_active_intervals_batch(
        parameter_ids=param_ids,
        organization_ids=org_ids,
    )
    conversion_rules = repo.fetch_active_conversion_rules_batch(parameter_ids=param_ids)
    items = [
        _build_measurement_point(
            patient=patient,
            result=res,
            report=rpt,
            param=param,
            linked_interval=linked_iv,
            org_intervals=intervals_map.get((rpt.organization_id, param.id), [])
            if (param is not None and rpt.organization_id is not None)
            else [],
            conversion_rules=conversion_rules,
            target_chart_unit=(
                res.standardized_unit
                if res.unit_conversion_applied and res.standardized_unit
                else (res.original_unit or res.unit or None)
            ),
        )
        for res, rpt, param, linked_iv in sliced
    ]
    return HistoricalResultsPageResponse(
        patient_id=patient.id,
        scope_organization_id=scope_org_id,
        total=total,
        offset=offset,
        limit=limit,
        items=items,
    )
