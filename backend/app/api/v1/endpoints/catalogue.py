"""Laboratory Test Catalogue, alias lookup, unit conversions, and reference intervals API."""

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_current_user,
    get_db_session,
    get_optional_organization_id,
    get_request_ip_hash,
)
from app.models.user import User
from app.schemas.test_catalogue import (
    AliasCreateRequest,
    CanonicalTestCreateRequest,
    CanonicalTestDetailResponse,
    CanonicalTestListResponse,
    CanonicalTestSummaryResponse,
    CanonicalTestUpdateRequest,
    LabReferenceIntervalCreateRequest,
    LabReferenceIntervalResponse,
    LabReferenceIntervalUpdateRequest,
    LabUnitResponse,
    SuggestMatchRequest,
    SuggestMatchResponse,
    TestCategoryResponse,
    TestParameterAliasResponse,
    TestParameterOrgOverrideResponse,
    TestParameterOrgOverrideUpsertRequest,
    UnitConversionPreviewRequest,
    UnitConversionPreviewResponse,
    UnitConversionRuleResponse,
)
from app.services.test_catalogue_service import (
    _resolve_catalogue_read_org_id,
    add_parameter_alias,
    convert_analyte_value,
    create_canonical_test,
    create_lab_reference_interval,
    get_canonical_test_detail,
    list_aliases,
    list_lab_reference_intervals,
    list_test_categories,
    list_units_and_conversions,
    search_canonical_tests,
    suggest_canonical_match,
    update_canonical_test,
    update_lab_reference_interval,
    upsert_parameter_org_override,
)

router = APIRouter(prefix="/catalogue", tags=["test-catalogue"])


@router.get(
    "/categories",
    response_model=list[TestCategoryResponse],
    summary="List canonical laboratory test categories",
)
def list_categories_endpoint(
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
) -> list[TestCategoryResponse]:
    """Return canonical diagnostic categories and test counts scoped safely to caller."""
    return list_test_categories(
        db,
        current_user=current_user,
        organization_id_header=organization_id_header,
    )


@router.get(
    "/tests",
    response_model=CanonicalTestListResponse,
    summary="Search canonical laboratory tests by name, code, alias, or category",
)
def search_tests_endpoint(
    q: str | None = Query(default=None, max_length=160),
    category_slug: str | None = Query(default=None, max_length=64),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
) -> CanonicalTestListResponse:
    """Search global canonical analytes plus caller-scoped org definitions/overrides."""
    return search_canonical_tests(
        db,
        current_user=current_user,
        organization_id_header=organization_id_header,
        q=q,
        category_slug=category_slug,
        offset=offset,
        limit=limit,
    )


@router.post(
    "/tests",
    response_model=CanonicalTestSummaryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new canonical test definition (admin or clinical staff only)",
)
def create_test_endpoint(
    payload: CanonicalTestCreateRequest,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> CanonicalTestSummaryResponse:
    """Create a canonical test entry without inventing authoritative reference intervals."""
    return create_canonical_test(
        db,
        current_user=current_user,
        request=payload,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/tests/{parameter_id}",
    response_model=CanonicalTestDetailResponse,
    summary="View canonical test details, aliases, conversion rules, and org intervals",
)
def get_test_detail_endpoint(
    parameter_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
) -> CanonicalTestDetailResponse:
    """Return canonical test metadata plus tenant-scoped intervals when org header is supplied."""
    return get_canonical_test_detail(
        db,
        current_user=current_user,
        parameter_id=parameter_id,
        organization_id_header=organization_id_header,
    )


@router.patch(
    "/tests/{parameter_id}",
    response_model=CanonicalTestSummaryResponse,
    summary="Update a tenant-owned test or platform global test (never cross-tenant)",
)
def update_test_endpoint(
    parameter_id: uuid.UUID,
    payload: CanonicalTestUpdateRequest,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> CanonicalTestSummaryResponse:
    """Update a tenant-owned canonical definition; shared global definitions remain immutable."""
    return update_canonical_test(
        db,
        current_user=current_user,
        parameter_id=parameter_id,
        request=payload,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.put(
    "/tests/{parameter_id}/override",
    response_model=TestParameterOrgOverrideResponse,
    summary="Create or update an organization-specific override on a canonical test",
)
def upsert_test_org_override_endpoint(
    parameter_id: uuid.UUID,
    payload: TestParameterOrgOverrideUpsertRequest,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> TestParameterOrgOverrideResponse:
    """Persist tenant display/unit preference overrides without altering shared global tests."""
    return upsert_parameter_org_override(
        db,
        current_user=current_user,
        parameter_id=parameter_id,
        request=payload,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/aliases",
    response_model=list[TestParameterAliasResponse],
    summary="Search and inspect laboratory test aliases",
)
def list_aliases_endpoint(
    q: str | None = Query(default=None, max_length=160),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
) -> list[TestParameterAliasResponse]:
    """Return curated global aliases plus caller-scoped organization aliases."""
    return list_aliases(
        db,
        current_user=current_user,
        organization_id_header=organization_id_header,
        q=q,
    )


@router.post(
    "/tests/{parameter_id}/aliases",
    response_model=TestParameterAliasResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register an alias for a canonical laboratory test",
)
def add_alias_endpoint(
    parameter_id: uuid.UUID,
    payload: AliasCreateRequest,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> TestParameterAliasResponse:
    """Add an alias mapping entry; patients and viewer roles are denied."""
    return add_parameter_alias(
        db,
        current_user=current_user,
        parameter_id=parameter_id,
        request=payload,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/units",
    response_model=list[LabUnitResponse],
    summary="List supported laboratory measurement units",
)
def list_units_endpoint(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
) -> list[LabUnitResponse]:
    """Return canonical unit catalogue definitions."""
    _ = current_user
    units, _ = list_units_and_conversions(db)
    return units


@router.get(
    "/conversion-rules",
    response_model=list[UnitConversionRuleResponse],
    summary="List scientifically validated analyte-specific unit conversion rules",
)
def list_conversion_rules_endpoint(
    parameter_id: uuid.UUID | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
) -> list[UnitConversionRuleResponse]:
    """Return analyte-bound conversion rules scoped safely to caller."""
    _, rules = list_units_and_conversions(
        db,
        parameter_id=parameter_id,
        current_user=current_user,
        organization_id_header=organization_id_header,
    )
    return rules


@router.post(
    "/conversions/preview",
    response_model=UnitConversionPreviewResponse,
    summary="Preview an explicit analyte-specific unit conversion",
)
def preview_conversion_endpoint(
    payload: UnitConversionPreviewRequest,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
) -> UnitConversionPreviewResponse:
    """Validate and preview an analyte-specific conversion without mutating records."""
    _, _, preview = convert_analyte_value(
        db,
        parameter_id=payload.parameter_id,
        numeric_value=payload.numeric_value,
        is_numeric=payload.is_numeric,
        from_unit=payload.from_unit,
        to_unit=payload.to_unit,
        actor_user_id=current_user.id,
        current_user=current_user,
        organization_id_header=organization_id_header,
    )
    return preview


@router.post(
    "/suggest-match",
    response_model=SuggestMatchResponse,
    summary="Suggest a non-binding canonical test match and rationale for a test label",
)
def suggest_match_endpoint(
    payload: SuggestMatchRequest,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
) -> SuggestMatchResponse:
    """Return conservative canonical match suggestion without auto-confirming."""
    scope_org_id = _resolve_catalogue_read_org_id(
        db, current_user=current_user, organization_id_header=organization_id_header
    )
    result = suggest_canonical_match(
        db,
        raw_test_name=payload.raw_test_name,
        reported_unit=payload.unit,
        is_numeric=payload.is_numeric,
        organization_id=scope_org_id,
    )
    db.commit()
    return result


@router.get(
    "/reference-intervals",
    response_model=list[LabReferenceIntervalResponse],
    summary="List tenant-scoped laboratory reference intervals",
)
def list_reference_intervals_endpoint(
    parameter_id: uuid.UUID | None = Query(default=None),
    include_inactive: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> list[LabReferenceIntervalResponse]:
    """List organization-scoped laboratory reference intervals."""
    return list_lab_reference_intervals(
        db,
        current_user=current_user,
        organization_id_header=organization_id_header,
        parameter_id=parameter_id,
        include_inactive=include_inactive,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/reference-intervals",
    response_model=LabReferenceIntervalResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a laboratory- and tenant-specific reference interval",
)
def create_reference_interval_endpoint(
    payload: LabReferenceIntervalCreateRequest,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> LabReferenceIntervalResponse:
    """Create a laboratory-specific reference interval scoped to one organization."""
    return create_lab_reference_interval(
        db,
        current_user=current_user,
        request=payload,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )


@router.patch(
    "/reference-intervals/{interval_id}",
    response_model=LabReferenceIntervalResponse,
    summary="Update or deactivate a tenant-scoped laboratory reference interval",
)
def update_reference_interval_endpoint(
    interval_id: uuid.UUID,
    payload: LabReferenceIntervalUpdateRequest,
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> LabReferenceIntervalResponse:
    """Update a laboratory reference interval strictly within its owning organization."""
    return update_lab_reference_interval(
        db,
        current_user=current_user,
        interval_id=interval_id,
        request=payload,
        organization_id_header=organization_id_header,
        ip_address_hash=ip_hash,
    )
