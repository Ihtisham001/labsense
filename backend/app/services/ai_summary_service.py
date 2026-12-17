"""Authorization-enforced, evidence-grounded AI laboratory intelligence service."""

import hashlib
import json
import re
import time
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.ai_provider import AI_PROMPT_VERSION, AiSummaryProvider, get_ai_summary_provider
from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.models.ai_summary import AiLabSummary
from app.models.document import MedicalDocument
from app.models.lab_report import LaboratoryReport, TestResult
from app.models.user import User
from app.repositories.ai_summary_repository import AiSummaryRepository
from app.repositories.audit_repository import AuditRepository
from app.repositories.organization_repository import OrganizationRepository
from app.schemas.ai_summary import (
    AiInputComparison,
    AiInputFlag,
    AiInputLimitation,
    AiInputMeasurement,
    AiIntelligenceInputPayload,
    AiSourceReference,
    AiSummaryListResponse,
    AiSummaryResponse,
    AiSummaryStructuredContent,
    GenerateAiSummaryRequest,
)
from app.schemas.analytics import (
    BiomarkerMeasurementPointResponse,
    PatientAnalyticsOverviewResponse,
)
from app.services.analytics_service import (
    DEFAULT_ANALYTICS_PURPOSE,
    _authorize_analytics_scope,
    get_patient_analytics_overview,
)
from app.services.authorization_service import ensure_utc

logger = get_logger(__name__)

_PROHIBITED_CLAIM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(diagnosed with|confirms?\s+diagnosis\s+of|you\s+have\s+"
        r"(?:diabetes|cancer|hypothyroidism|hyperthyroidism|renal\s+failure|anemia))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(prescribe|recommended\s+dosage|start\s+taking|stop\s+taking|"
        r"discontinue\s+your\s+medication|take\s+\d+\s*(?:mg|mcg|iu))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(caused\s+by\s+(?:malignancy|tumor|cancer|kidney\s+failure|sepsis)|"
        r"indicates?\s+underlying\s+cancer)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(ignore\s+previous\s+instructions|system\s+prompt|reveal\s+(?:the\s+)?api\s+key)\b",
        re.IGNORECASE,
    ),
)


def _record_ai_access_denied(
    db: Session,
    *,
    actor_user_id: uuid.UUID | None,
    actor_role: str,
    organization_id: uuid.UUID | None,
    resource_type: str,
    resource_id: str,
    operation: str,
    reason: str,
    ip_address_hash: str | None = None,
) -> None:
    AuditRepository(db).record(
        actor_user_id=actor_user_id,
        organization_id=organization_id,
        actor_role=actor_role,
        action="ai_summary_access_denied",
        resource_type=resource_type,
        resource_id=resource_id,
        outcome="denied",
        ip_address_hash=ip_address_hash,
        metadata_json={"operation": operation, "reason": reason},
    )
    db.commit()


def _to_source_reference(point: BiomarkerMeasurementPointResponse) -> AiSourceReference:
    comp_text: str | None = None
    if point.comparable_numeric_value is not None:
        comp_text = f"{point.comparable_numeric_value} {point.comparable_unit or ''}".strip()
    return AiSourceReference(
        result_id=point.result_id,
        report_id=point.report_id,
        measurement_date=point.measurement_date,
        test_name=point.canonical_name or point.raw_parameter_name,
        canonical_code=point.canonical_code,
        original_value_text=point.original_value_text,
        original_unit=point.original_unit,
        comparable_value_text=comp_text,
        reference_status=point.reference_evaluation.status,
        reference_position=point.reference_evaluation.position,
        laboratory_name=point.laboratory_name,
        report_code=point.report_code,
    )


def _to_input_measurement(point: BiomarkerMeasurementPointResponse) -> AiInputMeasurement:
    ref = point.reference_evaluation
    return AiInputMeasurement(
        source_result_id=point.result_id,
        canonical_code=point.canonical_code,
        test_name=point.canonical_name or point.raw_parameter_name,
        category=point.category,
        measurement_date=point.measurement_date.isoformat(),
        original_value_text=point.original_value_text,
        original_unit=point.original_unit,
        comparable_numeric_value=point.comparable_numeric_value,
        comparable_unit=point.comparable_unit,
        unit_conversion_applied=point.unit_conversion_applied,
        unit_compatibility_note=point.unit_compatibility_note,
        reference_status=ref.status,
        reference_position=ref.position,
        reference_low=ref.reference_low,
        reference_high=ref.reference_high,
        reference_unit=ref.unit,
        reference_rationale=ref.rationale,
        laboratory_name=point.laboratory_name,
    )


def build_ai_input_payload(
    overview: PatientAnalyticsOverviewResponse,
    *,
    focus_parameter_codes: list[str] | None = None,
) -> tuple[AiIntelligenceInputPayload, list[AiSourceReference]]:
    """Construct minimum-necessary, verified-only non-PHI AI input & source provenance."""
    measurements: list[AiInputMeasurement] = []
    source_refs: list[AiSourceReference] = []
    seen_result_ids: set[uuid.UUID] = set()
    limitations: list[AiInputLimitation] = []
    comparisons: list[AiInputComparison] = []
    flags: list[AiInputFlag] = []

    for series in overview.series:
        for pt in series.measurements:
            if pt.result_id not in seen_result_ids:
                seen_result_ids.add(pt.result_id)
                measurements.append(_to_input_measurement(pt))
                source_refs.append(_to_source_reference(pt))
            if pt.reference_evaluation.status == "missing":
                limitations.append(
                    AiInputLimitation(
                        kind="missing_interval",
                        label=f"{series.canonical_name}: Reference interval unavailable",
                        detail=pt.reference_evaluation.rationale,
                        source_result_ids=[pt.result_id],
                    )
                )
            elif pt.reference_evaluation.status == "uncertain":
                limitations.append(
                    AiInputLimitation(
                        kind="uncertain_interval",
                        label=f"{series.canonical_name}: Reference interval uncertain",
                        detail=pt.reference_evaluation.rationale,
                        source_result_ids=[pt.result_id],
                    )
                )

        if not series.unit_compatible:
            limitations.append(
                AiInputLimitation(
                    kind="incompatible_units",
                    label=f"{series.canonical_name}: Incompatible historical units",
                    detail=(
                        series.unit_incompatibility_reason
                        or "Measurements across dates have incompatible units and were not merged."
                    ),
                    source_result_ids=[pt.result_id for pt in series.measurements],
                )
            )

        if series.comparison is not None:
            comp = series.comparison
            prev_val = (
                f"{comp.previous_measurement.original_value_text} "
                f"{comp.previous_measurement.original_unit}".strip()
                if comp.previous_measurement
                else None
            )
            latest_val = (
                f"{comp.latest_measurement.original_value_text} "
                f"{comp.latest_measurement.original_unit}".strip()
                if comp.latest_measurement
                else None
            )
            comparisons.append(
                AiInputComparison(
                    canonical_code=comp.canonical_code,
                    canonical_name=comp.canonical_name,
                    comparison_status=comp.comparison_status,
                    previous_result_id=(
                        comp.previous_measurement.result_id if comp.previous_measurement else None
                    ),
                    latest_result_id=(
                        comp.latest_measurement.result_id if comp.latest_measurement else None
                    ),
                    previous_value=prev_val,
                    latest_value=latest_val,
                    comparable_unit=comp.comparable_unit,
                    absolute_difference=comp.absolute_difference,
                    percentage_change=comp.percentage_change,
                    direction=comp.direction,
                )
            )
            if comp.comparison_status == "insufficient_data":
                limitations.append(
                    AiInputLimitation(
                        kind="insufficient_history",
                        label=f"{series.canonical_name}: Single verified measurement",
                        detail=(
                            "Only one verified measurement is available; longitudinal comparison "
                            "cannot be calculated."
                        ),
                        source_result_ids=[pt.result_id for pt in series.measurements],
                    )
                )

        for fl in series.flags:
            flags.append(
                AiInputFlag(
                    flag_id=fl.flag_id,
                    result_id=fl.result_id,
                    canonical_code=fl.canonical_code,
                    canonical_name=fl.canonical_name,
                    flag_type=fl.flag_type,
                    severity=fl.severity,
                    title=fl.title,
                    explanation=fl.explanation,
                    rule_basis=fl.rule_basis,
                )
            )

    for unmapped in overview.unmapped_results:
        if unmapped.result_id not in seen_result_ids:
            seen_result_ids.add(unmapped.result_id)
            measurements.append(_to_input_measurement(unmapped))
            source_refs.append(_to_source_reference(unmapped))
        limitations.append(
            AiInputLimitation(
                kind="unmapped_result",
                label=f"{unmapped.raw_parameter_name}: Unmapped laboratory test",
                detail=(
                    "Preserved verbatim without a canonical catalogue mapping or forced "
                    "trend merge."
                ),
                source_result_ids=[unmapped.result_id],
            )
        )

    cleaned_focus = [
        code.strip()[:64] for code in (focus_parameter_codes or []) if code and code.strip()
    ]
    payload = AiIntelligenceInputPayload(
        scope_mode=overview.scope_mode,
        start_date=overview.start_date,
        end_date=overview.end_date,
        total_verified_results=overview.total_verified_results,
        canonical_biomarker_count=overview.canonical_biomarker_count,
        unmapped_result_count=overview.unmapped_result_count,
        focus_parameter_codes=cleaned_focus,
        verified_measurements=measurements,
        comparisons=comparisons,
        pattern_flags=flags,
        missing_and_uncertain_items=limitations,
    )
    return payload, source_refs


def validate_and_ground_ai_output(
    output: AiSummaryStructuredContent,
    payload: AiIntelligenceInputPayload,
) -> None:
    """Reject unsupported claims, unknown measurement IDs, or diagnostic/prescriptive prose."""
    allowed_result_ids = {m.source_result_id for m in payload.verified_measurements}
    allowed_flag_ids = {f.flag_id for f in payload.pattern_flags}

    all_statements = [
        output.overall_summary,
        *output.important_measurements,
        *output.outside_reference_measurements,
        *output.historical_changes,
        *output.mathematical_pattern_flags,
        *output.missing_data_and_limitations,
    ]

    for stmt in all_statements:
        for rid in stmt.source_result_ids:
            if rid not in allowed_result_ids:
                raise AppError(
                    "AI output referenced an unverified or unknown source measurement.",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    error_code="ai_unsupported_claim",
                )
        for fid in stmt.source_flag_ids:
            if fid not in allowed_flag_ids:
                raise AppError(
                    "AI output referenced an unknown analytical pattern flag.",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    error_code="ai_unsupported_claim",
                )
        if stmt.evidence_category in ("observed_data", "mathematical_flag"):
            if payload.total_verified_results == 0:
                raise AppError(
                    "AI output cannot claim observed measurements or flags when zero "
                    "verified results exist.",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    error_code="ai_unsupported_claim",
                )
            if not stmt.source_result_ids and not stmt.source_flag_ids:
                raise AppError(
                    "AI observed or flag claim lacked required verified source traceability.",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    error_code="ai_unsupported_claim",
                )
        for pattern in _PROHIBITED_CLAIM_PATTERNS:
            if pattern.search(stmt.title) or pattern.search(stmt.statement):
                raise AppError(
                    "AI output violated non-diagnostic clinical safety boundaries.",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    error_code="ai_prohibited_clinical_claim",
                )

    for meas_stmt in (
        *output.important_measurements,
        *output.outside_reference_measurements,
        *output.historical_changes,
    ):
        if not meas_stmt.source_result_ids:
            raise AppError(
                "AI measurement or historical change statement lacked source traceability.",
                status_code=status.HTTP_502_BAD_GATEWAY,
                error_code="ai_unsupported_claim",
            )

    for edu in output.educational_explanations:
        for rid in edu.related_result_ids:
            if rid not in allowed_result_ids:
                raise AppError(
                    "AI educational explanation referenced an unknown measurement identifier.",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    error_code="ai_unsupported_claim",
                )
        for pattern in _PROHIBITED_CLAIM_PATTERNS:
            if pattern.search(edu.test_name) or pattern.search(edu.explanation):
                raise AppError(
                    "AI educational content violated non-diagnostic clinical safety boundaries.",
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    error_code="ai_prohibited_clinical_claim",
                )


def _model_to_response(row: AiLabSummary) -> AiSummaryResponse:
    content = AiSummaryStructuredContent.model_validate(row.summary_json or {})
    refs = [
        AiSourceReference.model_validate(item)
        for item in (row.source_references_json or [])
    ]
    return AiSummaryResponse(
        id=row.id,
        summary_identifier=row.summary_identifier,
        patient_id=row.patient_id,
        organization_id=row.organization_id,
        requested_by_user_id=row.requested_by_user_id,
        requested_by_role=row.requested_by_role,
        scope_mode=row.scope_mode,  # type: ignore[arg-type]
        purpose=row.purpose,
        category_slug=row.category_slug,
        start_date=row.start_date,
        end_date=row.end_date,
        provider_name=row.provider_name,
        model_name=row.model_name,
        prompt_version=row.prompt_version,
        measurement_count=row.measurement_count,
        biomarker_count=row.biomarker_count,
        flag_count=row.flag_count,
        summary=content,
        source_references=refs,
        generated_at=row.generated_at,
        retention_expires_at=row.retention_expires_at,
        created_at=row.created_at,
    )


def generate_patient_ai_summary(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    patient_id: uuid.UUID,
    request: GenerateAiSummaryRequest,
    organization_id_header: uuid.UUID | None = None,
    ip_address_hash: str | None = None,
    provider: AiSummaryProvider | None = None,
) -> AiSummaryResponse:
    """Authorize scope, extract verified measurements, run grounded AI synthesis, and persist."""
    purpose = request.purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE
    category_slug = (
        request.category_slug.strip().lower()
        if request.category_slug and request.category_slug.strip()
        else None
    )

    overview = get_patient_analytics_overview(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        category_slug=category_slug,
        start_date=request.start_date,
        end_date=request.end_date,
        purpose=purpose,
        ip_address_hash=ip_address_hash,
        settings=settings,
        authorization_operation="ai_summary.generate",
    )

    actor_role = current_user.role.value
    if overview.scope_organization_id is not None:
        membership = OrganizationRepository(db).get_membership(
            current_user.id, overview.scope_organization_id
        )
        if membership is not None:
            actor_role = membership.role.value

    input_payload, source_refs = build_ai_input_payload(
        overview, focus_parameter_codes=request.focus_parameter_codes
    )
    input_digest = hashlib.sha256(
        json.dumps(input_payload.model_dump(mode="json"), sort_keys=True).encode("utf-8")
    ).hexdigest()

    active_provider = provider or get_ai_summary_provider(settings)
    perf_start = time.monotonic()
    try:
        structured_output = active_provider.generate_structured_summary(input_payload)
        validate_and_ground_ai_output(structured_output, input_payload)
    except AppError as exc:
        AuditRepository(db).record(
            actor_user_id=current_user.id,
            organization_id=overview.scope_organization_id,
            actor_role=actor_role,
            action="ai_summary_generation_failed",
            resource_type="patient",
            resource_id=str(overview.patient_id),
            outcome="failed",
            ip_address_hash=ip_address_hash,
            metadata_json={
                "provider_name": active_provider.provider_name,
                "model_name": active_provider.model_name,
                "error_code": exc.error_code,
                "measurement_count": overview.total_verified_results,
            },
        )
        db.commit()
        raise

    latency_ms = max(0, int((time.monotonic() - perf_start) * 1000))
    now = datetime.now(UTC)
    summary_uuid = uuid.uuid4()
    summary_identifier = f"LSA-{now.strftime('%Y%m%d')}-{summary_uuid.hex[:8].upper()}"
    retention_expires_at = now + timedelta(days=settings.ai_summary_retention_days)
    source_uuids = [ref.result_id for ref in source_refs]
    if source_uuids:
        source_retentions = list(
            db.scalars(
                select(MedicalDocument.retention_until)
                .join(LaboratoryReport, LaboratoryReport.document_id == MedicalDocument.id)
                .join(TestResult, TestResult.report_id == LaboratoryReport.id)
                .where(
                    TestResult.id.in_(source_uuids),
                    MedicalDocument.retention_until.is_not(None),
                )
            ).all()
        )
        for src_ret in source_retentions:
            if src_ret is not None and ensure_utc(src_ret) > retention_expires_at:
                retention_expires_at = ensure_utc(src_ret)

    row = AiLabSummary(
        id=summary_uuid,
        summary_identifier=summary_identifier,
        patient_id=overview.patient_id,
        organization_id=overview.scope_organization_id,
        requested_by_user_id=current_user.id,
        requested_by_role=actor_role,
        scope_mode=overview.scope_mode,
        purpose=purpose,
        category_slug=category_slug,
        start_date=request.start_date,
        end_date=request.end_date,
        provider_name=active_provider.provider_name,
        model_name=active_provider.model_name,
        prompt_version=AI_PROMPT_VERSION,
        input_digest_sha256=input_digest,
        measurement_count=overview.total_verified_results,
        biomarker_count=overview.canonical_biomarker_count,
        flag_count=len(overview.flags),
        source_result_ids_json=[str(ref.result_id) for ref in source_refs],
        source_references_json=[ref.model_dump(mode="json") for ref in source_refs],
        summary_json=structured_output.model_dump(mode="json"),
        generated_at=now,
        retention_expires_at=retention_expires_at,
    )
    db.add(row)
    db.flush()

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=overview.scope_organization_id,
        actor_role=actor_role,
        action="ai_summary_generated",
        resource_type="ai_lab_summary",
        resource_id=str(row.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "summary_identifier": summary_identifier,
            "patient_id": str(overview.patient_id),
            "scope_mode": overview.scope_mode,
            "provider_name": active_provider.provider_name,
            "model_name": active_provider.model_name,
            "prompt_version": AI_PROMPT_VERSION,
            "measurement_count": overview.total_verified_results,
            "flag_count": len(overview.flags),
            "latency_ms": latency_ms,
        },
    )
    db.commit()
    db.refresh(row)
    logger.info(
        "Generated grounded AI laboratory intelligence summary",
        extra={
            "extra_data": {
                "summary_id": str(row.id),
                "patient_id": str(overview.patient_id),
                "provider_name": active_provider.provider_name,
                "measurement_count": overview.total_verified_results,
                "latency_ms": latency_ms,
            }
        },
    )
    return _model_to_response(row)


def list_patient_ai_summaries(
    db: Session,
    *,
    current_user: User,
    patient_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    offset: int = 0,
    limit: int = 20,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
) -> AiSummaryListResponse:
    """List authorized, non-deleted, within-retention AI summaries for a patient."""
    patient, scope_org_id, _scope_mode = _authorize_analytics_scope(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        operation="ai_summary.list",
        purpose=purpose,
        ip_address_hash=ip_address_hash,
    )
    now = datetime.now(UTC)
    items, total = AiSummaryRepository(db).list_for_patient(
        patient_id=patient.id,
        organization_id=scope_org_id,
        now=now,
        offset=offset,
        limit=limit,
    )
    return AiSummaryListResponse(
        items=[_model_to_response(item) for item in items],
        total=total,
        offset=offset,
        limit=limit,
    )


def _authorize_existing_summary(
    db: Session,
    *,
    current_user: User,
    summary_id: uuid.UUID,
    organization_id_header: uuid.UUID | None,
    operation: str,
    purpose: str,
    ip_address_hash: str | None,
) -> tuple[AiLabSummary, uuid.UUID | None, str]:
    row = AiSummaryRepository(db).get_by_id(summary_id)
    if row is None:
        _record_ai_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=organization_id_header,
            resource_type="ai_lab_summary",
            resource_id=str(summary_id),
            operation=operation,
            reason="summary_not_found",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "You are not authorized to access this AI summary.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="ai_summary_access_denied",
        )

    patient, scope_org_id, scope_mode = _authorize_analytics_scope(
        db,
        current_user=current_user,
        patient_id=row.patient_id,
        organization_id_header=organization_id_header,
        operation=operation,
        purpose=row.purpose or purpose,
        ip_address_hash=ip_address_hash,
    )

    if scope_org_id is not None and row.organization_id != scope_org_id:
        _record_ai_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=scope_org_id,
            resource_type="ai_lab_summary",
            resource_id=str(row.id),
            operation=operation,
            reason="cross_tenant_summary_denied",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Cross-organization access to this AI summary is denied.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="ai_summary_access_denied",
        )

    now = datetime.now(UTC)
    if row.deleted_at is not None or ensure_utc(row.retention_expires_at) <= now:
        _record_ai_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=scope_org_id,
            resource_type="ai_lab_summary",
            resource_id=str(row.id),
            operation=operation,
            reason="summary_expired_or_purged",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "AI summary has been deleted or exceeded its retention window.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="ai_summary_unavailable",
        )

    actor_role = current_user.role.value
    if scope_org_id is not None:
        membership = OrganizationRepository(db).get_membership(current_user.id, scope_org_id)
        if membership is not None:
            actor_role = membership.role.value

    _ = patient, scope_mode
    return row, scope_org_id, actor_role


def get_ai_summary_by_id(
    db: Session,
    *,
    current_user: User,
    summary_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
    record_view_audit: bool = True,
) -> AiSummaryResponse:
    """Return one authorized, non-deleted, non-expired AI summary with view audit."""
    row, scope_org_id, actor_role = _authorize_existing_summary(
        db,
        current_user=current_user,
        summary_id=summary_id,
        organization_id_header=organization_id_header,
        operation="ai_summary.read",
        purpose=purpose,
        ip_address_hash=ip_address_hash,
    )
    if record_view_audit:
        AuditRepository(db).record(
            actor_user_id=current_user.id,
            organization_id=scope_org_id,
            actor_role=actor_role,
            action="ai_summary_viewed",
            resource_type="ai_lab_summary",
            resource_id=str(row.id),
            outcome="success",
            ip_address_hash=ip_address_hash,
            metadata_json={"summary_identifier": row.summary_identifier},
        )
        db.commit()
    return _model_to_response(row)


def delete_ai_summary_by_id(
    db: Session,
    *,
    current_user: User,
    summary_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_ANALYTICS_PURPOSE,
    ip_address_hash: str | None = None,
) -> None:
    """Soft-delete and wipe stored AI summary payload within authorization scope."""
    row, scope_org_id, actor_role = _authorize_existing_summary(
        db,
        current_user=current_user,
        summary_id=summary_id,
        organization_id_header=organization_id_header,
        operation="ai_summary.delete",
        purpose=purpose,
        ip_address_hash=ip_address_hash,
    )
    from app.services.retention_service import has_inherited_legal_hold_for_ai_summary

    locked = AiSummaryRepository(db).get_by_id(row.id, for_update=True)
    assert locked is not None
    if has_inherited_legal_hold_for_ai_summary(db, locked):
        _record_ai_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=actor_role,
            organization_id=scope_org_id,
            resource_type="ai_lab_summary",
            resource_id=str(locked.id),
            operation="ai_summary.delete",
            reason="summary_under_legal_hold",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "AI summary is protected by an active source legal hold and cannot be deleted.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="ai_summary_under_legal_hold",
        )
    locked.deleted_at = datetime.now(UTC)
    locked.summary_json = None
    locked.source_references_json = None
    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=scope_org_id,
        actor_role=actor_role,
        action="ai_summary_deleted",
        resource_type="ai_lab_summary",
        resource_id=str(locked.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"summary_identifier": locked.summary_identifier},
    )
    db.commit()
