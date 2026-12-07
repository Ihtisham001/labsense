"""Service layer for Laboratory Test Catalogue matching, unit conversions, and intervals."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from fastapi import status
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.core.test_catalogue_seed import (
    ensure_catalogue_seeded,
    normalize_test_label,
    normalize_unit_symbol,
)
from app.models.lab_report import TestParameter
from app.models.organization import OrganizationRole
from app.models.test_catalogue import LabReferenceInterval, TestParameterAlias
from app.models.user import User, UserRole
from app.repositories.audit_repository import AuditRepository
from app.repositories.test_catalogue_repository import TestCatalogueRepository
from app.schemas.test_catalogue import (
    AliasCreateRequest,
    CanonicalTestCreateRequest,
    CanonicalTestDetailResponse,
    CanonicalTestListResponse,
    CanonicalTestSummaryResponse,
    LabReferenceIntervalCreateRequest,
    LabReferenceIntervalResponse,
    LabReferenceIntervalUpdateRequest,
    LabUnitResponse,
    SuggestMatchCandidateOption,
    SuggestMatchResponse,
    TestCategoryResponse,
    TestParameterAliasResponse,
    UnitCompatibilityCheckResponse,
    UnitConversionPreviewResponse,
    UnitConversionRuleResponse,
)
from app.services.authorization_service import verify_organization_access

CATALOGUE_STAFF_ORG_ROLES: set[OrganizationRole] = {
    OrganizationRole.ORG_ADMIN,
    OrganizationRole.DOCTOR,
    OrganizationRole.LABORATORY_STAFF,
}

# Platform + active clinical/org roles allowed to add custom tests or aliases.
# Ordinary PATIENT and VIEWER accounts are explicitly denied.
CATALOGUE_READ_ALLOWED_ROLES: set[UserRole] = {
    UserRole.ADMIN,
    UserRole.DOCTOR,
    UserRole.LABORATORY_STAFF,
    UserRole.PATIENT,
}


def _record_catalogue_access_denied(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID | None,
    resource_type: str,
    resource_id: str,
    reason: str,
    ip_address_hash: str | None = None,
) -> None:
    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=organization_id,
        actor_role=current_user.role.value,
        action="catalogue_access_denied",
        resource_type=resource_type,
        resource_id=resource_id,
        outcome="denied",
        ip_address_hash=ip_address_hash,
        metadata_json={"reason": reason},
    )
    db.commit()


def _authorize_catalogue_modification(
    db: Session,
    *,
    current_user: User,
    organization_id_header: uuid.UUID | None,
    resource_type: str,
    resource_id: str,
    ip_address_hash: str | None = None,
) -> tuple[str, uuid.UUID | None]:
    """Authorize platform ADMIN or active org clinical/admin staff for catalogue edits."""
    if not current_user.is_active:
        raise AppError(
            "Inactive accounts cannot modify the test catalogue.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="catalogue_access_denied",
        )

    if current_user.role == UserRole.PATIENT:
        _record_catalogue_access_denied(
            db,
            current_user=current_user,
            organization_id=organization_id_header,
            resource_type=resource_type,
            resource_id=resource_id,
            reason="patient_catalogue_modification_forbidden",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Patients are not permitted to modify the laboratory test catalogue.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="catalogue_modification_forbidden",
        )

    if current_user.role == UserRole.ADMIN and organization_id_header is None:
        return UserRole.ADMIN.value, None

    try:
        org_ctx = verify_organization_access(
            db,
            current_user=current_user,
            organization_id=organization_id_header,
            allowed_org_roles=CATALOGUE_STAFF_ORG_ROLES,
            ip_address_hash=ip_address_hash,
        )
        return org_ctx.membership.role.value, org_ctx.organization.id
    except AppError as exc:
        _record_catalogue_access_denied(
            db,
            current_user=current_user,
            organization_id=organization_id_header,
            resource_type=resource_type,
            resource_id=resource_id,
            reason=exc.error_code,
            ip_address_hash=ip_address_hash,
        )
        raise


def _rule_to_response(rule, param: TestParameter) -> UnitConversionRuleResponse:
    return UnitConversionRuleResponse(
        id=rule.id,
        parameter_id=param.id,
        parameter_code=param.code,
        parameter_name=param.name,
        from_unit=rule.from_unit,
        to_unit=rule.to_unit,
        multiplier=rule.multiplier,
        offset_value=rule.offset_value,
        formula_description=rule.formula_description,
        scientific_basis=rule.scientific_basis,
        is_active=rule.is_active,
    )


def _interval_to_response(
    interval: LabReferenceInterval, param: TestParameter
) -> LabReferenceIntervalResponse:
    return LabReferenceIntervalResponse(
        id=interval.id,
        organization_id=interval.organization_id,
        parameter_id=interval.parameter_id,
        parameter_code=param.code,
        parameter_name=param.name,
        laboratory_name=interval.laboratory_name,
        unit=interval.unit,
        interval_type=interval.interval_type,
        sex_applicability=interval.sex_applicability,
        age_min_years=interval.age_min_years,
        age_max_years=interval.age_max_years,
        reference_low=interval.reference_low,
        reference_high=interval.reference_high,
        reference_text=interval.reference_text,
        source_note=interval.source_note,
        is_active=interval.is_active,
        created_at=interval.created_at,
        updated_at=interval.updated_at,
    )


def _param_to_summary(
    repo: TestCatalogueRepository, param: TestParameter
) -> CanonicalTestSummaryResponse:
    aliases = [a.alias_name for a in repo.list_aliases_for_parameter(param.id)]
    rules = repo.list_conversion_rules(parameter_id=param.id)
    return CanonicalTestSummaryResponse(
        id=param.id,
        code=param.code,
        name=param.name,
        category=param.category,
        category_slug=param.category_slug,
        loinc_code=param.loinc_code,
        value_type=param.value_type,
        standard_unit=param.standard_unit,
        description=param.description,
        is_active=param.is_active,
        aliases=aliases,
        conversion_rule_count=len(rules),
    )


def list_test_categories(db: Session) -> list[TestCategoryResponse]:
    """Ensure seed data exists and return canonical laboratory test categories."""
    ensure_catalogue_seeded(db)
    db.commit()
    rows = TestCatalogueRepository(db).list_categories()
    return [
        TestCategoryResponse(
            slug=slug or normalize_test_label(name).replace(" ", "_"),
            name=name,
            test_count=cnt,
        )
        for slug, name, cnt in rows
    ]


def search_canonical_tests(
    db: Session,
    *,
    q: str | None = None,
    category_slug: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> CanonicalTestListResponse:
    """Search canonical laboratory tests by canonical name, code, alias, or category."""
    ensure_catalogue_seeded(db)
    db.commit()
    repo = TestCatalogueRepository(db)
    norm_q = normalize_test_label(q) if q and q.strip() else None
    params, total = repo.search_parameters(
        q=q,
        normalized_q=norm_q,
        category_slug=category_slug,
        offset=offset,
        limit=limit,
    )
    items = [_param_to_summary(repo, p) for p in params]
    return CanonicalTestListResponse(items=items, total=total, offset=offset, limit=limit)


def get_canonical_test_detail(
    db: Session,
    *,
    current_user: User,
    parameter_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
) -> CanonicalTestDetailResponse:
    """Return canonical test details, aliases, conversion rules, and tenant intervals if scoped."""
    ensure_catalogue_seeded(db)
    db.commit()
    repo = TestCatalogueRepository(db)
    param = repo.get_parameter_by_id(parameter_id)
    if param is None:
        raise AppError(
            "Canonical test parameter was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="test_parameter_not_found",
        )

    aliases = repo.list_aliases_for_parameter(param.id)
    rules = repo.list_conversion_rules(parameter_id=param.id)

    intervals: list[LabReferenceIntervalResponse] = []
    if organization_id_header is not None:
        org_ctx = verify_organization_access(
            db,
            current_user=current_user,
            organization_id=organization_id_header,
        )
        raw_intervals = repo.list_reference_intervals_for_org(
            organization_id=org_ctx.organization.id,
            parameter_id=param.id,
        )
        intervals = [_interval_to_response(iv, p) for iv, p in raw_intervals]

    return CanonicalTestDetailResponse(
        id=param.id,
        code=param.code,
        name=param.name,
        category=param.category,
        category_slug=param.category_slug,
        loinc_code=param.loinc_code,
        value_type=param.value_type,
        standard_unit=param.standard_unit,
        description=param.description,
        is_active=param.is_active,
        aliases=[a.alias_name for a in aliases],
        conversion_rule_count=len(rules),
        alias_records=[
            TestParameterAliasResponse(
                id=a.id,
                parameter_id=a.parameter_id,
                canonical_test_name=param.name,
                canonical_test_code=param.code,
                alias_name=a.alias_name,
                normalized_alias=a.normalized_alias,
                is_ambiguous=a.is_ambiguous,
                match_priority=a.match_priority,
                notes=a.notes,
            )
            for a in aliases
        ],
        conversion_rules=[_rule_to_response(r, p) for r, p in rules],
        reference_intervals=intervals,
    )


def create_canonical_test(
    db: Session,
    *,
    current_user: User,
    request: CanonicalTestCreateRequest,
    organization_id_header: uuid.UUID | None = None,
    ip_address_hash: str | None = None,
) -> CanonicalTestSummaryResponse:
    """Create a new canonical test definition cleanly (no invented reference ranges)."""
    ensure_catalogue_seeded(db)
    actor_role, org_id = _authorize_catalogue_modification(
        db,
        current_user=current_user,
        organization_id_header=organization_id_header,
        resource_type="test_parameter",
        resource_id=request.code.strip().upper(),
        ip_address_hash=ip_address_hash,
    )

    repo = TestCatalogueRepository(db)
    code_clean = request.code.strip().upper()
    name_clean = request.name.strip()
    if repo.get_parameter_by_code_or_name(code=code_clean, name=name_clean) is not None:
        raise AppError(
            "A canonical test with this code or name already exists.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="canonical_test_duplicate",
        )

    cat_slug = (
        request.category_slug.strip().lower()
        if request.category_slug and request.category_slug.strip()
        else normalize_test_label(request.category).replace(" ", "_")
    )
    std_unit = normalize_unit_symbol(request.standard_unit) or request.standard_unit.strip()
    param = TestParameter(
        code=code_clean,
        name=name_clean,
        category=request.category.strip(),
        category_slug=cat_slug,
        loinc_code=request.loinc_code.strip() if request.loinc_code else None,
        value_type=request.value_type,
        standard_unit=std_unit,
        description=request.description.strip() if request.description else None,
        is_active=True,
    )
    db.add(param)
    db.flush()

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_id,
        actor_role=actor_role,
        action="catalogue_test_created",
        resource_type="test_parameter",
        resource_id=str(param.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"code": param.code, "category": param.category},
    )
    db.commit()
    db.refresh(param)
    return _param_to_summary(repo, param)


def list_aliases(db: Session, *, q: str | None = None) -> list[TestParameterAliasResponse]:
    """Search and list canonical test aliases."""
    ensure_catalogue_seeded(db)
    db.commit()
    norm_q = normalize_test_label(q) if q and q.strip() else None
    rows = TestCatalogueRepository(db).search_aliases(q=q, normalized_q=norm_q)
    return [
        TestParameterAliasResponse(
            id=alias.id,
            parameter_id=param.id,
            canonical_test_name=param.name,
            canonical_test_code=param.code,
            alias_name=alias.alias_name,
            normalized_alias=alias.normalized_alias,
            is_ambiguous=alias.is_ambiguous,
            match_priority=alias.match_priority,
            notes=alias.notes,
        )
        for alias, param in rows
    ]


def add_parameter_alias(
    db: Session,
    *,
    current_user: User,
    parameter_id: uuid.UUID,
    request: AliasCreateRequest,
    organization_id_header: uuid.UUID | None = None,
    ip_address_hash: str | None = None,
) -> TestParameterAliasResponse:
    """Register a custom alias for an existing canonical laboratory test."""
    ensure_catalogue_seeded(db)
    actor_role, org_id = _authorize_catalogue_modification(
        db,
        current_user=current_user,
        organization_id_header=organization_id_header,
        resource_type="test_parameter_alias",
        resource_id=str(parameter_id),
        ip_address_hash=ip_address_hash,
    )
    repo = TestCatalogueRepository(db)
    param = repo.get_parameter_by_id(parameter_id)
    if param is None:
        raise AppError(
            "Canonical test parameter was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="test_parameter_not_found",
        )

    cleaned_alias = request.alias_name.strip()
    norm_alias = normalize_test_label(cleaned_alias)
    if not norm_alias:
        raise AppError(
            "Alias name must contain valid alphanumeric characters.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_alias_name",
        )

    for existing in repo.list_aliases_for_parameter(param.id):
        if existing.normalized_alias == norm_alias:
            raise AppError(
                "This alias is already registered for the specified canonical test.",
                status_code=status.HTTP_409_CONFLICT,
                error_code="duplicate_parameter_alias",
            )

    alias = TestParameterAlias(
        parameter_id=param.id,
        alias_name=cleaned_alias,
        normalized_alias=norm_alias,
        is_ambiguous=request.is_ambiguous,
        match_priority=request.match_priority,
        notes=request.notes.strip() if request.notes else None,
    )
    db.add(alias)
    db.flush()

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_id,
        actor_role=actor_role,
        action="catalogue_alias_created",
        resource_type="test_parameter_alias",
        resource_id=str(alias.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"parameter_id": str(param.id), "normalized_alias": norm_alias},
    )
    db.commit()
    db.refresh(alias)
    return TestParameterAliasResponse(
        id=alias.id,
        parameter_id=param.id,
        canonical_test_name=param.name,
        canonical_test_code=param.code,
        alias_name=alias.alias_name,
        normalized_alias=alias.normalized_alias,
        is_ambiguous=alias.is_ambiguous,
        match_priority=alias.match_priority,
        notes=alias.notes,
    )


def list_units_and_conversions(
    db: Session, *, parameter_id: uuid.UUID | None = None
) -> tuple[list[LabUnitResponse], list[UnitConversionRuleResponse]]:
    """Return supported lab units and analyte-specific validated conversion rules."""
    ensure_catalogue_seeded(db)
    db.commit()
    repo = TestCatalogueRepository(db)
    units = [LabUnitResponse.model_validate(u) for u in repo.list_units()]
    rules = [
        _rule_to_response(r, p)
        for r, p in repo.list_conversion_rules(parameter_id=parameter_id)
    ]
    return units, rules


def check_unit_compatibility(
    db: Session,
    *,
    param: TestParameter,
    reported_unit: str | None,
    is_numeric: bool = True,
) -> UnitCompatibilityCheckResponse:
    """Assess whether reported_unit matches canonical unit or has an analyte conversion rule."""
    if not is_numeric:
        return UnitCompatibilityCheckResponse(
            original_unit=reported_unit,
            normalized_original_unit=normalize_unit_symbol(reported_unit),
            standard_unit=param.standard_unit,
            is_compatible=(param.value_type in {"qualitative", "mixed"}),
            conversion_available=False,
            note="Qualitative result: numeric unit conversion is never applied.",
        )

    if reported_unit is None or not reported_unit.strip():
        return UnitCompatibilityCheckResponse(
            original_unit=None,
            normalized_original_unit=None,
            standard_unit=param.standard_unit,
            is_compatible=(param.standard_unit in {"pH", "ratio", "qualitative"}),
            conversion_available=False,
            note="Original unit was not reported; LabSense will not infer a missing unit.",
        )

    norm_orig = normalize_unit_symbol(reported_unit) or reported_unit.strip()
    norm_std = normalize_unit_symbol(param.standard_unit) or param.standard_unit
    if norm_orig.lower() == norm_std.lower():
        return UnitCompatibilityCheckResponse(
            original_unit=reported_unit,
            normalized_original_unit=norm_orig,
            standard_unit=param.standard_unit,
            is_compatible=True,
            conversion_available=False,
            note=(
                f"Reported unit '{reported_unit}' already matches standard unit "
                f"'{param.standard_unit}'."
            ),
        )

    rule = TestCatalogueRepository(db).find_conversion_rule(
        parameter_id=param.id,
        from_unit=norm_orig,
        to_unit=norm_std,
    )
    if rule is not None:
        return UnitCompatibilityCheckResponse(
            original_unit=reported_unit,
            normalized_original_unit=norm_orig,
            standard_unit=param.standard_unit,
            is_compatible=True,
            conversion_available=True,
            rule_id=rule.id,
            formula_description=rule.formula_description,
            note=f"Explicit validated conversion available: {rule.formula_description}",
        )

    return UnitCompatibilityCheckResponse(
        original_unit=reported_unit,
        normalized_original_unit=norm_orig,
        standard_unit=param.standard_unit,
        is_compatible=False,
        conversion_available=False,
        note=(
            f"No validated conversion rule from '{reported_unit}' to '{param.standard_unit}' "
            f"for {param.name}. Original value and unit will be preserved unchanged."
        ),
    )


def convert_analyte_value(
    db: Session,
    *,
    parameter_id: uuid.UUID,
    numeric_value: Decimal | None,
    is_numeric: bool,
    from_unit: str | None,
    to_unit: str | None = None,
    actor_user_id: uuid.UUID | None = None,
) -> tuple[Decimal, dict[str, object], UnitConversionPreviewResponse]:
    """Validate and apply an explicit analyte-specific unit conversion with provenance."""
    ensure_catalogue_seeded(db)
    if not is_numeric or numeric_value is None:
        raise AppError(
            "Qualitative or non-numeric values cannot undergo unit conversion.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="qualitative_unit_conversion_forbidden",
        )
    if from_unit is None or not from_unit.strip():
        raise AppError(
            "Cannot apply unit conversion when the original reported unit is missing.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="missing_original_unit",
        )

    repo = TestCatalogueRepository(db)
    param = repo.get_parameter_by_id(parameter_id)
    if param is None:
        raise AppError(
            "Canonical test parameter was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="test_parameter_not_found",
        )
    if param.value_type == "qualitative":
        raise AppError(
            "Qualitative analytes do not support numeric unit conversion.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="qualitative_unit_conversion_forbidden",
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
            "converted_by_user_id": str(actor_user_id) if actor_user_id else None,
            "converted_at": datetime.now(UTC).isoformat(),
        }
        preview = UnitConversionPreviewResponse(
            parameter_id=param.id,
            parameter_code=param.code,
            parameter_name=param.name,
            original_numeric_value=numeric_value,
            original_unit=from_unit,
            converted_numeric_value=converted,
            converted_unit=target_unit,
            rule_id=None,
            formula_description="Identity unit match",
            scientific_basis="Identical unit representation",
        )
        return converted, provenance, preview

    rule = repo.find_conversion_rule(
        parameter_id=param.id,
        from_unit=norm_from,
        to_unit=target_unit,
    )
    if rule is None:
        raise AppError(
            f"No validated conversion rule exists for {param.name} from "
            f"'{from_unit}' to '{target_unit}'.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="unsupported_unit_conversion",
        )

    converted_val = (numeric_value * rule.multiplier + rule.offset_value).quantize(
        Decimal("0.0001")
    )
    provenance = {
        "rule_id": str(rule.id),
        "from_unit": from_unit,
        "normalized_from_unit": norm_from,
        "to_unit": rule.to_unit,
        "multiplier": str(rule.multiplier),
        "offset_value": str(rule.offset_value),
        "formula_description": rule.formula_description,
        "scientific_basis": rule.scientific_basis,
        "converted_by_user_id": str(actor_user_id) if actor_user_id else None,
        "converted_at": datetime.now(UTC).isoformat(),
    }
    preview = UnitConversionPreviewResponse(
        parameter_id=param.id,
        parameter_code=param.code,
        parameter_name=param.name,
        original_numeric_value=numeric_value,
        original_unit=from_unit,
        converted_numeric_value=converted_val,
        converted_unit=rule.to_unit,
        rule_id=rule.id,
        formula_description=rule.formula_description,
        scientific_basis=rule.scientific_basis,
    )
    return converted_val, provenance, preview


def suggest_canonical_match(
    db: Session,
    *,
    raw_test_name: str,
    reported_unit: str | None = None,
    is_numeric: bool = True,
) -> SuggestMatchResponse:
    """Suggest a canonical test for an extracted label without confirming automatically."""
    ensure_catalogue_seeded(db)
    repo = TestCatalogueRepository(db)
    norm = normalize_test_label(raw_test_name)
    if not norm:
        return SuggestMatchResponse(
            raw_test_name=raw_test_name,
            normalized_query="",
            mapping_status="unmapped",
            mapping_rationale="Test label is blank after normalization.",
        )

    # 1. Exact canonical test name or code match.
    exact_params = repo.find_exact_parameter_by_label(
        raw_label=raw_test_name, normalized_label=norm
    )
    if len(exact_params) == 1:
        param = exact_params[0]
        compat = check_unit_compatibility(
            db, param=param, reported_unit=reported_unit, is_numeric=is_numeric
        )
        return SuggestMatchResponse(
            raw_test_name=raw_test_name,
            normalized_query=norm,
            mapping_status="suggested",
            suggested_parameter_id=param.id,
            suggested_code=param.code,
            suggested_name=param.name,
            suggested_standard_unit=param.standard_unit,
            mapping_confidence=Decimal("0.9800"),
            mapping_rationale=(
                f"Exact canonical label/code match to '{param.name}' ({param.code}). "
                "Human confirmation required before recording."
            ),
            candidate_options=[
                SuggestMatchCandidateOption(
                    parameter_id=param.id,
                    code=param.code,
                    name=param.name,
                    category=param.category,
                    standard_unit=param.standard_unit,
                    match_source="canonical_exact",
                    matched_text=param.name,
                    is_ambiguous=False,
                )
            ],
            unit_compatibility=compat,
        )

    # 2. Exact alias lookup (preserving ambiguity detection across shared aliases).
    alias_hits = repo.find_aliases_by_normalized(norm)
    if alias_hits:
        unique_by_param: dict[uuid.UUID, tuple[TestParameterAlias, TestParameter]] = {}
        for alias_row, param in alias_hits:
            if param.id not in unique_by_param:
                unique_by_param[param.id] = (alias_row, param)

        options = [
            SuggestMatchCandidateOption(
                parameter_id=param.id,
                code=param.code,
                name=param.name,
                category=param.category,
                standard_unit=param.standard_unit,
                match_source="alias_exact",
                matched_text=alias_row.alias_name,
                is_ambiguous=(alias_row.is_ambiguous or len(unique_by_param) > 1),
            )
            for alias_row, param in unique_by_param.values()
        ]
        is_multi = len(unique_by_param) > 1
        any_flagged_ambiguous = any(a.is_ambiguous for a, _ in unique_by_param.values())

        if is_multi or any_flagged_ambiguous:
            candidate_names = ", ".join(p.name for _, p in unique_by_param.values())
            notes_hint = next(
                (a.notes for a, _ in unique_by_param.values() if a.notes),
                "Ambiguous clinical label",
            )
            return SuggestMatchResponse(
                raw_test_name=raw_test_name,
                normalized_query=norm,
                mapping_status="needs_manual_review",
                suggested_parameter_id=None if is_multi else options[0].parameter_id,
                suggested_code=None if is_multi else options[0].code,
                suggested_name=None if is_multi else options[0].name,
                suggested_standard_unit=None if is_multi else options[0].standard_unit,
                mapping_confidence=Decimal("0.4500"),
                mapping_rationale=(
                    f"Ambiguous alias '{raw_test_name}' ({notes_hint}); "
                    f"manual selection required among: {candidate_names}."
                ),
                candidate_options=options,
                unit_compatibility=None
                if is_multi
                else check_unit_compatibility(
                    db,
                    param=next(iter(unique_by_param.values()))[1],
                    reported_unit=reported_unit,
                    is_numeric=is_numeric,
                ),
            )

        alias_row, param = next(iter(unique_by_param.values()))
        compat = check_unit_compatibility(
            db, param=param, reported_unit=reported_unit, is_numeric=is_numeric
        )
        return SuggestMatchResponse(
            raw_test_name=raw_test_name,
            normalized_query=norm,
            mapping_status="suggested",
            suggested_parameter_id=param.id,
            suggested_code=param.code,
            suggested_name=param.name,
            suggested_standard_unit=param.standard_unit,
            mapping_confidence=Decimal("0.9200"),
            mapping_rationale=(
                f"Matched curated alias '{alias_row.alias_name}' -> {param.name} ({param.code}). "
                "Human confirmation required before recording."
            ),
            candidate_options=options,
            unit_compatibility=compat,
        )

    # 3. Conservative token-overlap fallback (always flagged needs_manual_review, never confident).
    query_tokens = {t for t in norm.split() if len(t) >= 3}
    partial_matches: list[TestParameter] = []
    if query_tokens:
        for param in repo.list_active_parameters():
            param_tokens = {t for t in normalize_test_label(param.name).split() if len(t) >= 3}
            if query_tokens and (query_tokens <= param_tokens or param_tokens <= query_tokens):
                partial_matches.append(param)

    if partial_matches:
        partial_options = [
            SuggestMatchCandidateOption(
                parameter_id=p.id,
                code=p.code,
                name=p.name,
                category=p.category,
                standard_unit=p.standard_unit,
                match_source="token_overlap_low_confidence",
                matched_text=p.name,
                is_ambiguous=True,
            )
            for p in partial_matches[:5]
        ]
        return SuggestMatchResponse(
            raw_test_name=raw_test_name,
            normalized_query=norm,
            mapping_status="needs_manual_review",
            suggested_parameter_id=partial_matches[0].id if len(partial_matches) == 1 else None,
            suggested_code=partial_matches[0].code if len(partial_matches) == 1 else None,
            suggested_name=partial_matches[0].name if len(partial_matches) == 1 else None,
            suggested_standard_unit=(
                partial_matches[0].standard_unit if len(partial_matches) == 1 else None
            ),
            mapping_confidence=Decimal("0.5500"),
            mapping_rationale=(
                f"Low-confidence partial token overlap for '{raw_test_name}' "
                f"({', '.join(p.name for p in partial_matches[:3])}); manual review required."
            ),
            candidate_options=partial_options,
        )

    return SuggestMatchResponse(
        raw_test_name=raw_test_name,
        normalized_query=norm,
        mapping_status="unmapped",
        mapping_rationale=(
            f"No canonical test or alias match found for '{raw_test_name}'. "
            "Original parameter name will be preserved verbatim unless manually mapped."
        ),
    )


def list_lab_reference_intervals(
    db: Session,
    *,
    current_user: User,
    organization_id_header: uuid.UUID | None = None,
    parameter_id: uuid.UUID | None = None,
    include_inactive: bool = False,
    ip_address_hash: str | None = None,
) -> list[LabReferenceIntervalResponse]:
    """List tenant-scoped laboratory reference intervals for authorized org members."""
    ensure_catalogue_seeded(db)
    db.commit()
    try:
        org_ctx = verify_organization_access(
            db,
            current_user=current_user,
            organization_id=organization_id_header,
            ip_address_hash=ip_address_hash,
        )
    except AppError as exc:
        _record_catalogue_access_denied(
            db,
            current_user=current_user,
            organization_id=organization_id_header,
            resource_type="lab_reference_interval",
            resource_id="list",
            reason=exc.error_code,
            ip_address_hash=ip_address_hash,
        )
        raise

    rows = TestCatalogueRepository(db).list_reference_intervals_for_org(
        organization_id=org_ctx.organization.id,
        parameter_id=parameter_id,
        include_inactive=include_inactive,
    )
    return [_interval_to_response(iv, param) for iv, param in rows]


def create_lab_reference_interval(
    db: Session,
    *,
    current_user: User,
    request: LabReferenceIntervalCreateRequest,
    organization_id_header: uuid.UUID | None = None,
    ip_address_hash: str | None = None,
) -> LabReferenceIntervalResponse:
    """Create a laboratory- and tenant-specific reference interval."""
    ensure_catalogue_seeded(db)
    try:
        org_ctx = verify_organization_access(
            db,
            current_user=current_user,
            organization_id=organization_id_header,
            allowed_org_roles=CATALOGUE_STAFF_ORG_ROLES,
            ip_address_hash=ip_address_hash,
        )
    except AppError as exc:
        _record_catalogue_access_denied(
            db,
            current_user=current_user,
            organization_id=organization_id_header,
            resource_type="lab_reference_interval",
            resource_id="create",
            reason=exc.error_code,
            ip_address_hash=ip_address_hash,
        )
        raise

    repo = TestCatalogueRepository(db)
    param = repo.get_parameter_by_id(request.parameter_id)
    if param is None:
        raise AppError(
            "Canonical test parameter was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="test_parameter_not_found",
        )

    cleaned_unit = normalize_unit_symbol(request.unit) or request.unit.strip()
    interval = LabReferenceInterval(
        organization_id=org_ctx.organization.id,
        parameter_id=param.id,
        laboratory_name=request.laboratory_name.strip(),
        unit=cleaned_unit,
        interval_type="lab_reference_interval",
        sex_applicability=request.sex_applicability,
        age_min_years=request.age_min_years,
        age_max_years=request.age_max_years,
        reference_low=request.reference_low,
        reference_high=request.reference_high,
        reference_text=request.reference_text.strip() if request.reference_text else None,
        source_note=request.source_note.strip() if request.source_note else None,
        created_by_user_id=current_user.id,
        is_active=True,
    )
    db.add(interval)
    db.flush()

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="lab_reference_interval_created",
        resource_type="lab_reference_interval",
        resource_id=str(interval.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"parameter_id": str(param.id), "sex": interval.sex_applicability},
    )
    db.commit()
    db.refresh(interval)
    return _interval_to_response(interval, param)


def update_lab_reference_interval(
    db: Session,
    *,
    current_user: User,
    interval_id: uuid.UUID,
    request: LabReferenceIntervalUpdateRequest,
    organization_id_header: uuid.UUID | None = None,
    ip_address_hash: str | None = None,
) -> LabReferenceIntervalResponse:
    """Update or deactivate one tenant-scoped laboratory reference interval."""
    ensure_catalogue_seeded(db)
    repo = TestCatalogueRepository(db)
    interval = repo.get_reference_interval_by_id(interval_id)
    if interval is None:
        raise AppError(
            "Laboratory reference interval was not found.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="reference_interval_not_found",
        )

    if organization_id_header is not None and organization_id_header != interval.organization_id:
        _record_catalogue_access_denied(
            db,
            current_user=current_user,
            organization_id=organization_id_header,
            resource_type="lab_reference_interval",
            resource_id=str(interval_id),
            reason="cross_tenant_interval_access_denied",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Cross-organization access to laboratory reference intervals is prohibited.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="cross_tenant_access_denied",
        )

    try:
        org_ctx = verify_organization_access(
            db,
            current_user=current_user,
            organization_id=interval.organization_id,
            allowed_org_roles=CATALOGUE_STAFF_ORG_ROLES,
            ip_address_hash=ip_address_hash,
        )
    except AppError as exc:
        _record_catalogue_access_denied(
            db,
            current_user=current_user,
            organization_id=interval.organization_id,
            resource_type="lab_reference_interval",
            resource_id=str(interval_id),
            reason=exc.error_code,
            ip_address_hash=ip_address_hash,
        )
        raise

    updates = request.model_dump(exclude_unset=True)
    if "laboratory_name" in updates and updates["laboratory_name"] is not None:
        interval.laboratory_name = updates["laboratory_name"].strip()
    if "unit" in updates and updates["unit"] is not None:
        interval.unit = normalize_unit_symbol(updates["unit"]) or updates["unit"].strip()
    if "sex_applicability" in updates and updates["sex_applicability"] is not None:
        interval.sex_applicability = updates["sex_applicability"]
    if "age_min_years" in updates:
        interval.age_min_years = updates["age_min_years"]
    if "age_max_years" in updates:
        interval.age_max_years = updates["age_max_years"]
    if "reference_low" in updates:
        interval.reference_low = updates["reference_low"]
    if "reference_high" in updates:
        interval.reference_high = updates["reference_high"]
    if "reference_text" in updates:
        raw_text = updates["reference_text"]
        interval.reference_text = raw_text.strip() if raw_text and raw_text.strip() else None
    if "source_note" in updates:
        raw_note = updates["source_note"]
        interval.source_note = raw_note.strip() if raw_note and raw_note.strip() else None
    if "is_active" in updates and updates["is_active"] is not None:
        interval.is_active = bool(updates["is_active"])

    if (
        interval.age_min_years is not None
        and interval.age_max_years is not None
        and interval.age_min_years > interval.age_max_years
    ):
        raise AppError(
            "age_min_years cannot exceed age_max_years.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_reference_interval_bounds",
        )
    if (
        interval.reference_low is not None
        and interval.reference_high is not None
        and interval.reference_low > interval.reference_high
    ):
        raise AppError(
            "reference_low cannot exceed reference_high.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_reference_interval_bounds",
        )

    param = repo.get_parameter_by_id(interval.parameter_id)
    assert param is not None

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="lab_reference_interval_updated",
        resource_type="lab_reference_interval",
        resource_id=str(interval.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"changed_fields": sorted(updates.keys())},
    )
    db.commit()
    db.refresh(interval)
    return _interval_to_response(interval, param)
