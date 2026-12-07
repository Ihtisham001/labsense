"""Tenant- and consent-enforced longitudinal biomarker tracking & analytics API endpoints."""

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_current_user,
    get_db_session,
    get_optional_organization_id,
    get_request_ip_hash,
)
from app.core.exceptions import AppError
from app.models.user import User
from app.repositories.patient_repository import PatientRepository
from app.schemas.analytics import (
    AnalyticalPatternFlagResponse,
    BiomarkerComparisonResponse,
    BiomarkerDetailResponse,
    HistoricalResultsPageResponse,
    PatientAnalyticsOverviewResponse,
)
from app.schemas.test_catalogue import LabReferenceIntervalResponse, TestCategoryResponse
from app.services.analytics_service import (
    DEFAULT_ANALYTICS_PURPOSE,
    compare_patient_measurements,
    get_biomarker_detail,
    get_patient_analytics_overview,
    list_patient_historical_results,
)
from app.services.test_catalogue_service import list_test_categories

router = APIRouter(prefix="/analytics", tags=["longitudinal-analytics"])


def _resolve_self_patient_id(db: Session, current_user: User) -> uuid.UUID:
    patient = PatientRepository(db).get_by_user_id(current_user.id)
    if patient is None:
        raise AppError(
            "No active patient profile is linked to this account.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="patient_profile_not_found",
        )
    return patient.id


@router.get(
    "/categories",
    response_model=list[TestCategoryResponse],
    summary="List supported biomarker categories for longitudinal tracking",
)
def list_analytics_categories_endpoint(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
) -> list[TestCategoryResponse]:
    """Return canonical biomarker categories supported by longitudinal analytics."""
    _ = current_user
    return list_test_categories(db)


@router.get(
    "/patients/me/overview",
    response_model=PatientAnalyticsOverviewResponse,
    summary="Retrieve authenticated patient's own multi-lab longitudinal biomarker overview",
)
def get_my_analytics_overview_endpoint(
    category_slug: str | None = Query(default=None, max_length=64),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> PatientAnalyticsOverviewResponse:
    """Return longitudinal biomarker trajectories strictly for the signed-in patient."""
    own_patient_id = _resolve_self_patient_id(db, current_user)
    return get_patient_analytics_overview(
        db,
        current_user=current_user,
        patient_id=own_patient_id,
        organization_id_header=organization_id_header,
        category_slug=category_slug,
        start_date=start_date,
        end_date=end_date,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/{patient_id}/overview",
    response_model=PatientAnalyticsOverviewResponse,
    summary="Retrieve longitudinal biomarker overview for an authorized patient",
)
def get_patient_overview_endpoint(
    patient_id: uuid.UUID,
    category_slug: str | None = Query(default=None, max_length=64),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> PatientAnalyticsOverviewResponse:
    """Return verified biomarker trends, comparisons, and non-diagnostic flags."""
    return get_patient_analytics_overview(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        category_slug=category_slug,
        start_date=start_date,
        end_date=end_date,
        purpose=purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/{patient_id}/results",
    response_model=HistoricalResultsPageResponse,
    summary="Retrieve paginated historical verified laboratory measurements",
)
def list_patient_historical_results_endpoint(
    patient_id: uuid.UUID,
    parameter_id: uuid.UUID | None = Query(default=None),
    category_slug: str | None = Query(default=None, max_length=64),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> HistoricalResultsPageResponse:
    """Return chronological verified measurements (excluding unconfirmed OCR candidates)."""
    return list_patient_historical_results(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        parameter_id=parameter_id,
        category_slug=category_slug,
        start_date=start_date,
        end_date=end_date,
        offset=offset,
        limit=limit,
        purpose=purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/{patient_id}/biomarkers/{parameter_id}",
    response_model=BiomarkerDetailResponse,
    summary="Retrieve historical series, reference intervals, and flags for one biomarker",
)
def get_biomarker_detail_endpoint(
    patient_id: uuid.UUID,
    parameter_id: uuid.UUID,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> BiomarkerDetailResponse:
    """Return one canonical biomarker's verified trajectory and applicable intervals."""
    return get_biomarker_detail(
        db,
        current_user=current_user,
        patient_id=patient_id,
        parameter_id=parameter_id,
        organization_id_header=organization_id_header,
        start_date=start_date,
        end_date=end_date,
        purpose=purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/{patient_id}/biomarkers/{parameter_id}/compare",
    response_model=BiomarkerComparisonResponse,
    summary="Compare two verified biomarker measurements across dates",
)
def compare_biomarker_measurements_endpoint(
    patient_id: uuid.UUID,
    parameter_id: uuid.UUID,
    previous_result_id: uuid.UUID | None = Query(default=None),
    latest_result_id: uuid.UUID | None = Query(default=None),
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> BiomarkerComparisonResponse:
    """Compute neutral mathematical absolute and percentage difference across measurements."""
    return compare_patient_measurements(
        db,
        current_user=current_user,
        patient_id=patient_id,
        parameter_id=parameter_id,
        previous_result_id=previous_result_id,
        latest_result_id=latest_result_id,
        organization_id_header=organization_id_header,
        purpose=purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/{patient_id}/biomarkers/{parameter_id}/reference-intervals",
    response_model=list[LabReferenceIntervalResponse],
    summary="Retrieve tenant-scoped laboratory reference intervals applicable to a biomarker",
)
def get_biomarker_reference_intervals_endpoint(
    patient_id: uuid.UUID,
    parameter_id: uuid.UUID,
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> list[LabReferenceIntervalResponse]:
    """Return authorized reference interval context for a biomarker and patient."""
    detail = get_biomarker_detail(
        db,
        current_user=current_user,
        patient_id=patient_id,
        parameter_id=parameter_id,
        organization_id_header=organization_id_header,
        purpose=purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE,
        ip_address_hash=ip_hash,
    )
    return detail.applicable_intervals


@router.get(
    "/patients/{patient_id}/flags",
    response_model=list[AnalyticalPatternFlagResponse],
    summary="Retrieve transparent mathematical pattern flags for a patient's verified labs",
)
def list_patient_analytical_flags_endpoint(
    patient_id: uuid.UUID,
    category_slug: str | None = Query(default=None, max_length=64),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    purpose: str = Query(default=DEFAULT_ANALYTICS_PURPOSE, max_length=64),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> list[AnalyticalPatternFlagResponse]:
    """Return explainable non-diagnostic mathematical pattern flags."""
    overview = get_patient_analytics_overview(
        db,
        current_user=current_user,
        patient_id=patient_id,
        organization_id_header=organization_id_header,
        category_slug=category_slug,
        start_date=start_date,
        end_date=end_date,
        purpose=purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE,
        ip_address_hash=ip_hash,
    )
    return overview.flags
