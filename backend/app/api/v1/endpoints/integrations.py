"""Organization-scoped external FHIR integration and SMART on FHIR endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.orm import Session

from app.api.deps import (
    get_app_settings,
    get_current_user,
    get_db_session,
    get_request_ip_hash,
)
from app.core.config import Settings
from app.core.rate_limit import enforce_integration_rate_limit
from app.models.user import User
from app.schemas.integration import (
    CreateIntegrationRequest,
    IntegrationListResponse,
    IntegrationResponse,
    OutboundTransferCreateRequest,
    OutboundTransferJobResponse,
    OutboundTransferListResponse,
    SmartAuthorizeRequest,
    SmartAuthorizeResponse,
    SmartCallbackRequest,
)
from app.services.integration_service import (
    complete_smart_oauth_callback,
    create_external_integration,
    discover_and_test_integration,
    initiate_smart_oauth_launch,
    list_organization_integrations,
    list_organization_outbound_transfers,
    queue_outbound_fhir_transfer,
    recover_stalled_outbound_transfers,
    refresh_integration_token,
    revoke_integration_tokens,
)

router = APIRouter(
    prefix="/organizations/{organization_id}/integrations",
    tags=["external-integrations"],
)


@router.post(
    "",
    response_model=IntegrationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register an organization-scoped external FHIR endpoint or local sandbox",
)
def register_integration_endpoint(
    organization_id: uuid.UUID,
    payload: CreateIntegrationRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> IntegrationResponse:
    """Create a tenant-isolated external FHIR integration with encrypted credentials."""
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="register",
    )
    return create_external_integration(
        db,
        settings=settings,
        current_user=current_user,
        organization_id=organization_id,
        request=payload,
        ip_address_hash=ip_address_hash,
    )


@router.get(
    "",
    response_model=IntegrationListResponse,
    summary="List organization-scoped external FHIR integrations",
)
def list_integrations_endpoint(
    organization_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> IntegrationListResponse:
    """List registered external FHIR servers and non-secret metadata for an organization."""
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="list",
    )
    return list_organization_integrations(
        db,
        current_user=current_user,
        organization_id=organization_id,
        ip_address_hash=ip_address_hash,
    )


@router.post(
    "/{integration_id}/discover",
    response_model=IntegrationResponse,
    summary="Fetch external FHIR CapabilityStatement and test connection health",
)
def discover_integration_endpoint(
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> IntegrationResponse:
    """Validate SSRF controls, request /metadata CapabilityStatement, and update health state."""
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="discover",
    )
    return discover_and_test_integration(
        db,
        settings=settings,
        current_user=current_user,
        organization_id=organization_id,
        integration_id=integration_id,
        ip_address_hash=ip_address_hash,
    )


@router.post(
    "/{integration_id}/smart/authorize",
    response_model=SmartAuthorizeResponse,
    summary="Initiate SMART App Launch OAuth 2.0 + PKCE (S256) flow",
)
def smart_authorize_endpoint(
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    request: Request,
    payload: SmartAuthorizeRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> SmartAuthorizeResponse:
    """Generate a single-use CSRF state + PKCE S256 challenge and return authorization URL."""
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="smart_authorize",
    )
    return initiate_smart_oauth_launch(
        db,
        settings=settings,
        current_user=current_user,
        organization_id=organization_id,
        integration_id=integration_id,
        request=payload or SmartAuthorizeRequest(),
        ip_address_hash=ip_address_hash,
    )


@router.post(
    "/{integration_id}/smart/callback",
    response_model=IntegrationResponse,
    summary="Exchange SMART OAuth authorization code and store encrypted tokens",
)
def smart_callback_endpoint(
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    payload: SmartCallbackRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> IntegrationResponse:
    """Consume single-use OAuth state, exchange PKCE verifier for tokens, validate OIDC ID token."""
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="smart_callback",
    )
    return complete_smart_oauth_callback(
        db,
        settings=settings,
        current_user=current_user,
        organization_id=organization_id,
        integration_id=integration_id,
        request=payload,
        ip_address_hash=ip_address_hash,
    )


@router.post(
    "/{integration_id}/smart/refresh",
    response_model=IntegrationResponse,
    summary="Refresh SMART OAuth access token using stored encrypted refresh token",
)
def smart_refresh_endpoint(
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> IntegrationResponse:
    """Refresh stored OAuth token credentials server-side without exposing raw tokens."""
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="smart_refresh",
    )
    return refresh_integration_token(
        db,
        settings=settings,
        current_user=current_user,
        organization_id=organization_id,
        integration_id=integration_id,
        ip_address_hash=ip_address_hash,
    )


@router.post(
    "/{integration_id}/smart/revoke",
    response_model=IntegrationResponse,
    summary="Revoke and wipe stored SMART OAuth tokens for an integration",
)
def smart_revoke_endpoint(
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> IntegrationResponse:
    """Wipe stored access/refresh tokens immediately and mark connection disconnected."""
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="smart_revoke",
    )
    return revoke_integration_tokens(
        db,
        current_user=current_user,
        organization_id=organization_id,
        integration_id=integration_id,
        ip_address_hash=ip_address_hash,
    )


@router.post(
    "/{integration_id}/patients/{patient_id}/transfers",
    response_model=OutboundTransferJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue an explicit consent-verified outbound FHIR transfer job",
)
def queue_outbound_transfer_endpoint(
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    patient_id: uuid.UUID,
    payload: OutboundTransferCreateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> OutboundTransferJobResponse:
    """Validate clinical consent, capabilities, and idempotency before queuing outbound transfer."""
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="outbound_transfer",
    )
    return queue_outbound_fhir_transfer(
        db,
        settings=settings,
        current_user=current_user,
        organization_id=organization_id,
        integration_id=integration_id,
        patient_id=patient_id,
        request=payload,
        ip_address_hash=ip_address_hash,
    )


@router.get(
    "/{integration_id}/transfers",
    response_model=OutboundTransferListResponse,
    summary="List outbound FHIR transfer jobs for a specific external integration",
)
def list_integration_transfers_endpoint(
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    request: Request,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> OutboundTransferListResponse:
    """Return non-PHI outbound transfer history scoped to organization and integration."""
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="list_transfers",
    )
    return list_organization_outbound_transfers(
        db,
        current_user=current_user,
        organization_id=organization_id,
        integration_id=integration_id,
        offset=offset,
        limit=limit,
        ip_address_hash=ip_address_hash,
    )


@router.get(
    "/transfers",
    response_model=OutboundTransferListResponse,
    summary="List all outbound FHIR transfer jobs for an organization",
)
def list_organization_transfers_endpoint(
    organization_id: uuid.UUID,
    request: Request,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> OutboundTransferListResponse:
    """Return non-PHI outbound transfer history scoped to the organization."""
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="list_transfers",
    )
    return list_organization_outbound_transfers(
        db,
        current_user=current_user,
        organization_id=organization_id,
        integration_id=None,
        offset=offset,
        limit=limit,
        ip_address_hash=ip_address_hash,
    )


@router.post(
    "/transfers/recover",
    summary="Recover stalled or un-dispatched outbound FHIR transfers using SKIP LOCKED",
)
def recover_outbound_transfers_endpoint(
    organization_id: uuid.UUID,
    request: Request,
    stale_seconds: int = Query(default=180, ge=30, le=86400),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> dict[str, int]:
    """Re-dispatch un-queued or stalled outbound transfers while preserving consent checks."""
    enforce_integration_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
        scope="recover_transfers",
    )
    return recover_stalled_outbound_transfers(
        db,
        settings=settings,
        current_user=current_user,
        organization_id=organization_id,
        ip_address_hash=ip_address_hash,
        stale_seconds=stale_seconds,
    )
