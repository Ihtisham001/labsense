"""Organization-scoped external FHIR integration registry, SMART OAuth2 & outbound service."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import status
from sqlalchemy.orm import Session

from app.core.celery_app import celery_app
from app.core.config import Settings, get_settings
from app.core.database import SessionLocal
from app.core.exceptions import AppError, TransientIntegrationError
from app.core.logging import get_logger
from app.fhir.constants import FHIR_MIME_TYPE
from app.integrations.capability import (
    fetch_capability_statement,
    verify_capability_support,
)
from app.integrations.crypto import (
    decrypt_integration_secret_with_key_id,
    encrypt_integration_secret,
)
from app.integrations.smart_oauth import (
    create_smart_authorization_launch,
    exchange_smart_authorization_code,
    exchange_smart_refresh_token,
    validate_smart_redirect_uri,
    validate_smart_scopes,
)
from app.integrations.ssrf import (
    DnsResolverFn,
    build_ssrf_safe_httpx_client,
    validate_and_pin_integration_url,
    validate_outbound_integration_url,
)
from app.models.integration import (
    ExternalFhirIntegration,
    FhirOutboundTransferJob,
    IntegrationAuthMethod,
    IntegrationConnectionStatus,
    OutboundTransferStatus,
    SmartOAuthLaunchState,
)
from app.models.organization import OrganizationRole
from app.models.user import User
from app.repositories.audit_repository import AuditRepository
from app.repositories.integration_repository import IntegrationRepository
from app.repositories.user_repository import UserRepository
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
from app.services.analytics_service import ANALYTICS_CLINICAL_ROLES, DEFAULT_ANALYTICS_PURPOSE
from app.services.authorization_service import (
    authorize_patient_clinical_access,
    ensure_utc,
    verify_organization_access,
)
from app.services.fhir_service import (
    export_diagnostic_report_resource,
    export_document_reference_resource,
    export_observation_resource,
    export_patient_fhir_bundle,
    export_patient_resource,
)

logger = get_logger(__name__)

INTEGRATION_MANAGE_ROLES: set[OrganizationRole] = {
    OrganizationRole.ORG_ADMIN,
    OrganizationRole.DOCTOR,
}
INTEGRATION_VIEW_AND_TRANSFER_ROLES: set[OrganizationRole] = ANALYTICS_CLINICAL_ROLES
_LAUNCH_STATE_TTL_MINUTES = 10


def _generate_transfer_identifier(now: datetime) -> str:
    return f"LAB-XFER-{now.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(4).upper()}"


def _to_integration_response(
    row: ExternalFhirIntegration, *, now: datetime | None = None
) -> IntegrationResponse:
    ref_now = now or datetime.now(UTC)
    has_access = bool(row.encrypted_access_token)
    expires_at = ensure_utc(row.token_expires_at) if row.token_expires_at else None
    is_expired = bool(has_access and expires_at is not None and expires_at <= ref_now)
    return IntegrationResponse(
        id=row.id,
        organization_id=row.organization_id,
        name=row.name,
        environment_type=row.environment_type,
        is_local_sandbox=row.is_local_sandbox,
        fhir_base_url=row.fhir_base_url,
        fhir_version=row.fhir_version,
        auth_method=row.auth_method,
        smart_authorize_url=row.smart_authorize_url,
        smart_token_url=row.smart_token_url,
        smart_issuer=row.smart_issuer,
        smart_jwks_url=row.smart_jwks_url,
        smart_client_id=row.smart_client_id,
        smart_scopes=row.smart_scopes,
        smart_redirect_uri=row.smart_redirect_uri,
        oidc_audience=row.oidc_audience,
        has_client_secret=bool(row.encrypted_client_secret),
        has_active_token=bool(has_access and not is_expired and row.tokens_revoked_at is None),
        has_refresh_token=bool(row.encrypted_refresh_token),
        is_token_expired=is_expired,
        token_expires_at=row.token_expires_at,
        token_scope=row.token_scope,
        connection_status=row.connection_status,
        last_health_check_at=row.last_health_check_at,
        last_successful_health_check_at=row.last_successful_health_check_at,
        last_error_code=row.last_error_code,
        last_error_message_safe=row.last_error_message_safe,
        capability_statement=row.capability_statement_json,
        capability_checked_at=row.capability_checked_at,
        is_active=row.is_active,
        inbound_enabled=row.inbound_enabled,
        has_inbound_signing_secret=bool(row.encrypted_inbound_signing_secret),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_transfer_response(row: FhirOutboundTransferJob) -> OutboundTransferJobResponse:
    return OutboundTransferJobResponse(
        id=row.id,
        transfer_identifier=row.transfer_identifier,
        integration_id=row.integration_id,
        organization_id=row.organization_id,
        patient_id=row.patient_id,
        requested_by_user_id=row.requested_by_user_id,
        requested_by_role=row.requested_by_role,
        purpose=row.purpose,
        resource_type=row.resource_type,
        target_resource_id=row.target_resource_id,
        bundle_type=row.bundle_type,
        status=row.status,
        celery_task_id=row.celery_task_id,
        attempt_count=row.attempt_count,
        max_retries=row.max_retries,
        remote_status_code=row.remote_status_code,
        remote_location=row.remote_location,
        last_error_category=row.last_error_category,
        last_error_message_safe=row.last_error_message_safe,
        started_at=row.started_at,
        completed_at=row.completed_at,
        queued_at=row.queued_at,
    )


def _load_org_integration(
    db: Session,
    *,
    integration_id: uuid.UUID,
    organization_id: uuid.UUID,
) -> ExternalFhirIntegration:
    row = IntegrationRepository(db).get_by_id(integration_id)
    if row is None or row.organization_id != organization_id or not row.is_active:
        raise AppError(
            "External FHIR integration not found in this organization.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="integration_not_found",
        )
    return row


def _decrypt_and_rotate_secret(
    row: object,
    attr_name: str,
    *,
    settings: Settings,
) -> str:
    """Decrypt ciphertext safely using active or rotated keys, re-encrypting under active key."""
    blob = getattr(row, attr_name, None)
    if not blob:
        raise AppError(
            "Required integration credential is not configured.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="integration_secret_missing",
        )
    try:
        plaintext, key_id = decrypt_integration_secret_with_key_id(
            blob,
            master_key=settings.integration_secret_encryption_key,
            active_key_id=settings.integration_secret_encryption_key_id,
            previous_keys=settings.integration_previous_encryption_keys,
        )
    except ValueError as exc:
        raise AppError(
            "Unable to decrypt stored integration secret; verify encryption key configuration.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="integration_secret_decryption_failed",
        ) from exc

    if key_id != settings.integration_secret_encryption_key_id.strip():
        setattr(
            row,
            attr_name,
            encrypt_integration_secret(
                plaintext,
                master_key=settings.integration_secret_encryption_key,
                key_id=settings.integration_secret_encryption_key_id,
            ),
        )
    return plaintext


def _is_capability_cache_stale(
    row: ExternalFhirIntegration, *, settings: Settings, now: datetime
) -> bool:
    if row.capability_statement_json is None or row.capability_checked_at is None:
        return True
    age = (now - ensure_utc(row.capability_checked_at)).total_seconds()
    return age > settings.integration_capability_cache_ttl_seconds


def _ensure_integration_key_ready(settings: Settings) -> None:
    """Fail closed in staging/production if integration secret key uses dev placeholder."""
    if settings.environment not in ("production", "staging"):
        return
    key = settings.integration_secret_encryption_key.strip()
    if (
        len(key) < 32
        or key.startswith("change_me")
        or key == "dev-only-integration-secret-key-change-me-32"
        or key == settings.auth_jwt_secret.strip()
        or key == settings.auth_mfa_encryption_key.strip()
    ):
        raise AppError(
            "External integration encryption key is not configured for this environment.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="integration_encryption_unconfigured",
        )


def create_external_integration(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    organization_id: uuid.UUID,
    request: CreateIntegrationRequest,
    ip_address_hash: str | None = None,
    resolver: DnsResolverFn | None = None,
) -> IntegrationResponse:
    """Register an organization-scoped external FHIR or isolated sandbox integration."""
    _ensure_integration_key_ready(settings)
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INTEGRATION_MANAGE_ROLES,
        ip_address_hash=ip_address_hash,
    )

    if request.is_local_sandbox and not settings.effective_integration_allow_sandbox_urls:
        raise AppError(
            "Local development sandboxes cannot be registered in this environment.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="sandbox_disabled_in_environment",
        )

    fhir_base_url = validate_outbound_integration_url(
        request.fhir_base_url,
        settings=settings,
        is_local_sandbox=request.is_local_sandbox,
        resolver=resolver,
        field_name="fhir_base_url",
    )

    smart_auth_url = (
        validate_outbound_integration_url(
            request.smart_authorize_url,
            settings=settings,
            is_local_sandbox=request.is_local_sandbox,
            resolver=resolver,
            field_name="smart_authorize_url",
        )
        if request.smart_authorize_url
        else None
    )
    smart_token_url = (
        validate_outbound_integration_url(
            request.smart_token_url,
            settings=settings,
            is_local_sandbox=request.is_local_sandbox,
            resolver=resolver,
            field_name="smart_token_url",
        )
        if request.smart_token_url
        else None
    )
    smart_jwks_url = (
        validate_outbound_integration_url(
            request.smart_jwks_url,
            settings=settings,
            is_local_sandbox=request.is_local_sandbox,
            resolver=resolver,
            field_name="smart_jwks_url",
        )
        if request.smart_jwks_url
        else None
    )

    validated_redirect_uri = (
        validate_smart_redirect_uri(
            request.smart_redirect_uri,
            configured_redirect_uri=None,
            settings=settings,
        )
        if request.smart_redirect_uri and request.smart_redirect_uri.strip()
        else None
    )

    if request.auth_method == IntegrationAuthMethod.SMART_OAUTH2_PKCE:
        if not (smart_auth_url and smart_token_url and request.smart_client_id):
            raise AppError(
                "SMART OAuth 2.0 integrations require authorize URL, token URL, and client_id.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="incomplete_smart_configuration",
            )
        validate_smart_scopes(request.smart_scopes)

    encrypted_secret = (
        encrypt_integration_secret(
            request.smart_client_secret.strip(),
            master_key=settings.integration_secret_encryption_key,
            key_id=settings.integration_secret_encryption_key_id,
        )
        if request.smart_client_secret and request.smart_client_secret.strip()
        else None
    )

    initial_status = (
        IntegrationConnectionStatus.AUTH_REQUIRED
        if request.auth_method != IntegrationAuthMethod.NONE
        else IntegrationConnectionStatus.CONFIGURED
    )

    row = ExternalFhirIntegration(
        organization_id=org_ctx.organization.id,
        created_by_user_id=current_user.id,
        name=request.name.strip(),
        environment_type=request.environment_type,
        is_local_sandbox=request.is_local_sandbox,
        fhir_base_url=fhir_base_url,
        fhir_version=request.fhir_version.strip(),
        auth_method=request.auth_method,
        smart_authorize_url=smart_auth_url,
        smart_token_url=smart_token_url,
        smart_issuer=request.smart_issuer.strip().rstrip("/") if request.smart_issuer else None,
        smart_jwks_url=smart_jwks_url,
        smart_client_id=request.smart_client_id.strip() if request.smart_client_id else None,
        smart_scopes=request.smart_scopes.strip() if request.smart_scopes else None,
        smart_redirect_uri=validated_redirect_uri,
        oidc_audience=request.oidc_audience.strip() if request.oidc_audience else None,
        encrypted_client_secret=encrypted_secret,
        connection_status=initial_status,
        is_active=True,
    )
    db.add(row)
    db.flush()

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="integration.registered",
        resource_type="external_fhir_integration",
        resource_id=str(row.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "environment_type": row.environment_type.value,
            "is_local_sandbox": row.is_local_sandbox,
            "auth_method": row.auth_method.value,
        },
    )
    db.commit()
    db.refresh(row)
    return _to_integration_response(row)


def list_organization_integrations(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    ip_address_hash: str | None = None,
) -> IntegrationListResponse:
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INTEGRATION_VIEW_AND_TRANSFER_ROLES,
        ip_address_hash=ip_address_hash,
    )
    rows = IntegrationRepository(db).list_for_organization(
        organization_id=org_ctx.organization.id
    )
    now = datetime.now(UTC)
    return IntegrationListResponse(
        items=[_to_integration_response(r, now=now) for r in rows],
        inbound_fhir_writes_enabled=False,
        production_interoperability_active=False,
    )


def discover_and_test_integration(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    ip_address_hash: str | None = None,
    http_client: httpx.Client | None = None,
    resolver: DnsResolverFn | None = None,
) -> IntegrationResponse:
    """Connect to configured FHIR server /metadata and record genuine health & capabilities."""
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INTEGRATION_VIEW_AND_TRANSFER_ROLES,
        ip_address_hash=ip_address_hash,
    )
    row = _load_org_integration(
        db, integration_id=integration_id, organization_id=org_ctx.organization.id
    )
    now = datetime.now(UTC)
    row.last_health_check_at = now

    try:
        cap_summary = fetch_capability_statement(
            fhir_base_url=row.fhir_base_url,
            settings=settings,
            is_local_sandbox=row.is_local_sandbox,
            http_client=http_client,
            resolver=resolver,
        )
    except AppError as exc:
        row.connection_status = IntegrationConnectionStatus.ERROR
        row.last_error_code = exc.error_code
        row.last_error_message_safe = exc.message[:500]
        AuditRepository(db).record(
            actor_user_id=current_user.id,
            organization_id=org_ctx.organization.id,
            actor_role=org_ctx.membership.role.value,
            action="integration.capability_discovery_failed",
            resource_type="external_fhir_integration",
            resource_id=str(row.id),
            outcome="failure",
            ip_address_hash=ip_address_hash,
            metadata_json={"error_code": exc.error_code},
        )
        db.commit()
        raise

    row.capability_statement_json = cap_summary
    row.capability_checked_at = now
    row.fhir_version = str(cap_summary.get("fhir_version") or row.fhir_version)
    row.last_successful_health_check_at = now
    row.last_error_code = None
    row.last_error_message_safe = None

    # Never report `connected` if OAuth2 requires authorization and no valid active token exists.
    has_valid_token = bool(
        row.encrypted_access_token
        and row.tokens_revoked_at is None
        and (row.token_expires_at is None or ensure_utc(row.token_expires_at) > now)
    )
    if row.auth_method == IntegrationAuthMethod.NONE or has_valid_token:
        row.connection_status = IntegrationConnectionStatus.CONNECTED
    else:
        row.connection_status = IntegrationConnectionStatus.AUTH_REQUIRED

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="integration.capability_discovered",
        resource_type="external_fhir_integration",
        resource_id=str(row.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "fhir_version": row.fhir_version,
            "resource_count": len(cap_summary.get("resources") or []),
            "connection_status": row.connection_status.value,
        },
    )
    db.commit()
    db.refresh(row)
    return _to_integration_response(row, now=now)


def initiate_smart_oauth_launch(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    request: SmartAuthorizeRequest,
    ip_address_hash: str | None = None,
    resolver: DnsResolverFn | None = None,
) -> SmartAuthorizeResponse:
    """Create a single-use PKCE/OIDC authorization URL stored hashed & encrypted in PostgreSQL."""
    _ensure_integration_key_ready(settings)
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INTEGRATION_MANAGE_ROLES,
        ip_address_hash=ip_address_hash,
    )
    row = _load_org_integration(
        db, integration_id=integration_id, organization_id=org_ctx.organization.id
    )
    if row.auth_method != IntegrationAuthMethod.SMART_OAUTH2_PKCE:
        raise AppError(
            "This integration is not configured for SMART on FHIR OAuth 2.0 PKCE launch.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="smart_oauth_not_configured",
        )
    if not row.smart_authorize_url or not row.smart_token_url or not row.smart_client_id:
        raise AppError(
            "SMART authorization endpoints or client_id are incomplete.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="incomplete_smart_configuration",
        )

    redirect_uri = request.redirect_uri or row.smart_redirect_uri or ""
    scopes = request.scopes or row.smart_scopes or ""
    launch = create_smart_authorization_launch(
        authorize_url=row.smart_authorize_url,
        client_id=row.smart_client_id,
        redirect_uri=redirect_uri,
        configured_redirect_uri=row.smart_redirect_uri,
        scopes=scopes,
        fhir_base_url=row.fhir_base_url,
        settings=settings,
        is_local_sandbox=row.is_local_sandbox,
        resolver=resolver,
    )

    now = datetime.now(UTC)
    expires_at = now + timedelta(minutes=_LAUNCH_STATE_TTL_MINUTES)
    enc_verifier = encrypt_integration_secret(
        launch.code_verifier,
        master_key=settings.integration_secret_encryption_key,
        key_id=settings.integration_secret_encryption_key_id,
    )
    state_row = SmartOAuthLaunchState(
        integration_id=row.id,
        organization_id=org_ctx.organization.id,
        initiated_by_user_id=current_user.id,
        state_hash=launch.state_hash,
        encrypted_pkce_verifier=enc_verifier,
        nonce_hash=launch.nonce_hash,
        redirect_uri=launch.redirect_uri,
        requested_scope=launch.scope,
        expires_at=expires_at,
    )
    db.add(state_row)
    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="integration.smart_launch_initiated",
        resource_type="external_fhir_integration",
        resource_id=str(row.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"is_local_sandbox": row.is_local_sandbox},
    )
    db.commit()
    return SmartAuthorizeResponse(
        authorization_url=launch.authorization_url,
        state=launch.raw_state,
        redirect_uri=launch.redirect_uri,
        scope=launch.scope,
        expires_at=expires_at,
    )


def complete_smart_oauth_callback(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    request: SmartCallbackRequest,
    ip_address_hash: str | None = None,
    http_client: httpx.Client | None = None,
    resolver: DnsResolverFn | None = None,
) -> IntegrationResponse:
    """Atomically consume OAuth state + PKCE verifier, verify OIDC tokens, and store encrypted."""
    _ensure_integration_key_ready(settings)
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INTEGRATION_MANAGE_ROLES,
        ip_address_hash=ip_address_hash,
    )
    row = IntegrationRepository(db).get_for_update(integration_id)
    if row is None or row.organization_id != org_ctx.organization.id or not row.is_active:
        raise AppError(
            "External FHIR integration not found in this organization.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="integration_not_found",
        )

    state_hash = hashlib.sha256(request.state.encode("utf-8")).hexdigest()
    state_row = IntegrationRepository(db).get_launch_state_for_update(
        integration_id=row.id, state_hash=state_hash
    )
    now = datetime.now(UTC)
    if (
        state_row is None
        or state_row.consumed_at is not None
        or state_row.revoked_at is not None
        or ensure_utc(state_row.expires_at) <= now
        or state_row.initiated_by_user_id != current_user.id
    ):
        raise AppError(
            "Invalid, expired, or already-consumed SMART OAuth launch state.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_or_expired_smart_state",
        )

    state_row.consumed_at = now
    verifier = _decrypt_and_rotate_secret(
        state_row, "encrypted_pkce_verifier", settings=settings
    )
    client_secret = (
        _decrypt_and_rotate_secret(row, "encrypted_client_secret", settings=settings)
        if row.encrypted_client_secret
        else None
    )
    redirect_uri_snapshot = state_row.redirect_uri
    nonce_hash_snapshot = state_row.nonce_hash
    requested_scope_snapshot = state_row.requested_scope
    token_url_snapshot = row.smart_token_url
    client_id_snapshot = row.smart_client_id
    issuer_snapshot = row.smart_issuer
    audience_snapshot = row.oidc_audience or row.smart_client_id
    jwks_url_snapshot = row.smart_jwks_url
    is_local_sandbox_snapshot = row.is_local_sandbox
    # Persist single-use `consumed_at` BEFORE calling the external token endpoint so
    # failed/error exchanges cannot leave the OAuth state replayable on transaction rollback.
    db.commit()

    assert token_url_snapshot and client_id_snapshot
    exchange = exchange_smart_authorization_code(
        token_url=token_url_snapshot,
        client_id=client_id_snapshot,
        client_secret=client_secret,
        code=request.code,
        redirect_uri=redirect_uri_snapshot,
        code_verifier=verifier,
        expected_issuer=issuer_snapshot,
        expected_audience=audience_snapshot,
        expected_nonce_hash=nonce_hash_snapshot,
        jwks_url=jwks_url_snapshot,
        requested_scopes=requested_scope_snapshot,
        settings=settings,
        is_local_sandbox=is_local_sandbox_snapshot,
        http_client=http_client,
        resolver=resolver,
    )

    locked_row = IntegrationRepository(db).get_for_update(integration_id)
    if (
        locked_row is None
        or locked_row.organization_id != org_ctx.organization.id
        or not locked_row.is_active
    ):
        raise AppError(
            "External FHIR integration is no longer active.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="integration_not_found",
        )
    row = locked_row

    row.encrypted_access_token = encrypt_integration_secret(
        exchange.access_token,
        master_key=settings.integration_secret_encryption_key,
        key_id=settings.integration_secret_encryption_key_id,
    )
    row.encrypted_refresh_token = (
        encrypt_integration_secret(
            exchange.refresh_token,
            master_key=settings.integration_secret_encryption_key,
            key_id=settings.integration_secret_encryption_key_id,
        )
        if exchange.refresh_token
        else None
    )
    row.token_type = exchange.token_type
    row.token_expires_at = now + timedelta(seconds=exchange.expires_in)
    row.token_scope = exchange.scope
    row.token_subject_hash = exchange.subject_hash
    row.tokens_revoked_at = None
    row.connection_status = IntegrationConnectionStatus.CONNECTED
    row.last_error_code = None
    row.last_error_message_safe = None

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="integration.smart_token_acquired",
        resource_type="external_fhir_integration",
        resource_id=str(row.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "id_token_verified": exchange.id_token_verified,
            "has_refresh_token": bool(exchange.refresh_token),
        },
    )
    db.commit()
    db.refresh(row)
    return _to_integration_response(row, now=now)


def refresh_integration_token(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    ip_address_hash: str | None = None,
    http_client: httpx.Client | None = None,
    resolver: DnsResolverFn | None = None,
) -> IntegrationResponse:
    """Refresh an integration's OAuth 2.0 access token via encrypted refresh token."""
    _ensure_integration_key_ready(settings)
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INTEGRATION_MANAGE_ROLES,
        ip_address_hash=ip_address_hash,
    )
    row = IntegrationRepository(db).get_for_update(integration_id)
    if row is None or row.organization_id != org_ctx.organization.id or not row.is_active:
        raise AppError(
            "External FHIR integration not found in this organization.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="integration_not_found",
        )
    if not row.encrypted_refresh_token or not row.smart_token_url or not row.smart_client_id:
        raise AppError(
            "No refresh token is available for this integration; re-authorization is required.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="refresh_token_unavailable",
        )

    refresh_tok = _decrypt_and_rotate_secret(row, "encrypted_refresh_token", settings=settings)
    client_secret = (
        _decrypt_and_rotate_secret(row, "encrypted_client_secret", settings=settings)
        if row.encrypted_client_secret
        else None
    )

    exchange = exchange_smart_refresh_token(
        token_url=row.smart_token_url,
        client_id=row.smart_client_id,
        client_secret=client_secret,
        refresh_token=refresh_tok,
        scope=row.token_scope or row.smart_scopes,
        settings=settings,
        is_local_sandbox=row.is_local_sandbox,
        http_client=http_client,
        resolver=resolver,
    )
    now = datetime.now(UTC)
    row.encrypted_access_token = encrypt_integration_secret(
        exchange.access_token,
        master_key=settings.integration_secret_encryption_key,
        key_id=settings.integration_secret_encryption_key_id,
    )
    if exchange.refresh_token:
        row.encrypted_refresh_token = encrypt_integration_secret(
            exchange.refresh_token,
            master_key=settings.integration_secret_encryption_key,
            key_id=settings.integration_secret_encryption_key_id,
        )
    row.token_expires_at = now + timedelta(seconds=exchange.expires_in)
    row.tokens_revoked_at = None
    row.connection_status = IntegrationConnectionStatus.CONNECTED

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="integration.smart_token_refreshed",
        resource_type="external_fhir_integration",
        resource_id=str(row.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
    )
    db.commit()
    db.refresh(row)
    return _to_integration_response(row, now=now)


def revoke_integration_tokens(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    ip_address_hash: str | None = None,
) -> IntegrationResponse:
    """Immediately revoke stored integration OAuth access & refresh tokens."""
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INTEGRATION_MANAGE_ROLES,
        ip_address_hash=ip_address_hash,
    )
    row = IntegrationRepository(db).get_for_update(integration_id)
    if row is None or row.organization_id != org_ctx.organization.id or not row.is_active:
        raise AppError(
            "External FHIR integration not found in this organization.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="integration_not_found",
        )
    now = datetime.now(UTC)
    row.encrypted_access_token = None
    row.encrypted_refresh_token = None
    row.token_expires_at = None
    row.token_scope = None
    row.tokens_revoked_at = now
    row.connection_status = IntegrationConnectionStatus.AUTH_REQUIRED

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="integration.tokens_revoked",
        resource_type="external_fhir_integration",
        resource_id=str(row.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
    )
    db.commit()
    db.refresh(row)
    return _to_integration_response(row, now=now)


def queue_outbound_fhir_transfer(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    patient_id: uuid.UUID,
    request: OutboundTransferCreateRequest,
    ip_address_hash: str | None = None,
    dispatch_celery: bool = True,
) -> OutboundTransferJobResponse:
    """Explicit authorized request to transfer verified patient FHIR data outbound."""
    normalized_purpose = request.purpose.strip().lower() or DEFAULT_ANALYTICS_PURPOSE
    # Enforce org role + patient linkage + active consent BEFORE inspecting integration/patient!
    authorized = authorize_patient_clinical_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        patient_id=patient_id,
        required_org_roles=INTEGRATION_VIEW_AND_TRANSFER_ROLES,
        purpose=normalized_purpose,
        operation="integration_outbound_transfer_queue",
        ip_address_hash=ip_address_hash,
    )
    row = _load_org_integration(
        db, integration_id=integration_id, organization_id=authorized.org_context.organization.id
    )

    if request.resource_type in {"Observation", "DiagnosticReport", "DocumentReference"} and (
        request.target_resource_id is None
    ):
        raise AppError(
            f"{request.resource_type} outbound transfer requires target_resource_id.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="target_resource_id_required",
        )

    bundle_type = request.bundle_type if request.resource_type == "Bundle" else None
    now = datetime.now(UTC)
    if _is_capability_cache_stale(row, settings=settings, now=now):
        raise AppError(
            "External FHIR CapabilityStatement cache is missing or expired; "
            "run capability discovery before queuing outbound transfer.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="capability_discovery_stale",
        )
    verify_capability_support(
        row.capability_statement_json,
        resource_type=request.resource_type,
        bundle_type=bundle_type,
    )
    if row.auth_method != IntegrationAuthMethod.NONE:
        has_valid_token = bool(
            row.encrypted_access_token
            and row.tokens_revoked_at is None
            and (row.token_expires_at is None or ensure_utc(row.token_expires_at) > now)
        )
        if not has_valid_token and not row.encrypted_refresh_token:
            raise AppError(
                "SMART OAuth authorization is required before transmitting outbound FHIR data.",
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="integration_auth_required",
            )

    repo = IntegrationRepository(db)
    idem_hash: str | None = None
    if request.idempotency_key:
        idem_hash = hashlib.sha256(request.idempotency_key.strip().encode("utf-8")).hexdigest()
        existing = repo.find_transfer_by_idempotency_key(
            integration_id=row.id, idempotency_key_hash=idem_hash
        )
        if existing is not None:
            return _to_transfer_response(existing)

    job = FhirOutboundTransferJob(
        transfer_identifier=_generate_transfer_identifier(now),
        idempotency_key_hash=idem_hash,
        integration_id=row.id,
        organization_id=authorized.org_context.organization.id,
        patient_id=authorized.patient.id,
        requested_by_user_id=current_user.id,
        requested_by_role=authorized.org_context.membership.role.value,
        purpose=normalized_purpose,
        resource_type=request.resource_type,
        target_resource_id=str(request.target_resource_id) if request.target_resource_id else None,
        bundle_type=bundle_type,
        status=OutboundTransferStatus.QUEUED,
        max_retries=settings.integration_max_retries,
        queued_at=now,
    )
    db.add(job)
    db.flush()

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=authorized.org_context.organization.id,
        actor_role=authorized.org_context.membership.role.value,
        action="integration.outbound_queued",
        resource_type="fhir_outbound_transfer_job",
        resource_id=str(job.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "transfer_identifier": job.transfer_identifier,
            "integration_id": str(row.id),
            "patient_id": str(authorized.patient.id),
            "fhir_resource_type": job.resource_type,
            "bundle_type": job.bundle_type,
        },
    )
    db.commit()

    if dispatch_celery:
        try:
            async_res = celery_app.send_task(
                "labsense.integration.execute_outbound_transfer",
                args=[str(job.id)],
                queue=settings.celery_task_default_queue,
            )
            job.celery_task_id = str(async_res.id) if async_res.id else None
            db.commit()
        except Exception as exc:
            logger.warning(
                "Unable to enqueue outbound FHIR transfer to Celery broker",
                extra={"extra_data": {"transfer_job_id": str(job.id), "error": type(exc).__name__}},
            )

    db.refresh(job)
    return _to_transfer_response(job)


def list_organization_outbound_transfers(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    integration_id: uuid.UUID | None = None,
    offset: int = 0,
    limit: int = 25,
    ip_address_hash: str | None = None,
) -> OutboundTransferListResponse:
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INTEGRATION_VIEW_AND_TRANSFER_ROLES,
        ip_address_hash=ip_address_hash,
    )
    rows, total = IntegrationRepository(db).list_transfers_for_organization(
        organization_id=org_ctx.organization.id,
        integration_id=integration_id,
        offset=offset,
        limit=limit,
    )
    return OutboundTransferListResponse(
        items=[_to_transfer_response(r) for r in rows],
        total=total,
    )


def execute_outbound_transfer_job(
    transfer_job_id: uuid.UUID,
    *,
    db: Session | None = None,
    settings: Settings | None = None,
    celery_task_id: str | None = None,
    http_client: httpx.Client | None = None,
    resolver: DnsResolverFn | None = None,
    allow_retry: bool = True,
) -> OutboundTransferJobResponse:
    """Re-verify consent & capability, build FHIR R4 payload, validate & transmit safely."""
    own_session = db is None
    session = db or SessionLocal()
    active_settings = settings or get_settings()

    try:
        repo = IntegrationRepository(session)
        job = repo.get_transfer_job_for_update(transfer_job_id)
        if job is None:
            raise AppError(
                "Outbound FHIR transfer job not found.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="transfer_job_not_found",
            )
        if job.status in {
            OutboundTransferStatus.COMPLETED,
            OutboundTransferStatus.CANCELLED,
            OutboundTransferStatus.FAILED,
        }:
            return _to_transfer_response(job)

        now = datetime.now(UTC)
        lease_window = timedelta(seconds=active_settings.integration_request_timeout_seconds + 30)
        if (
            job.status == OutboundTransferStatus.PROCESSING
            and job.started_at is not None
            and (ensure_utc(job.started_at) + lease_window) > now
        ):
            return _to_transfer_response(job)

        integration = repo.get_by_id(job.integration_id)
        actor = (
            UserRepository(session).get_by_id(job.requested_by_user_id)
            if job.requested_by_user_id
            else None
        )
        if integration is None or not integration.is_active or actor is None:
            job.status = OutboundTransferStatus.FAILED
            job.last_error_category = "integration_or_actor_unavailable"
            job.last_error_message_safe = "Integration or requesting user is unavailable."
            job.completed_at = now
            session.commit()
            return _to_transfer_response(job)

        job.status = OutboundTransferStatus.PROCESSING
        job.started_at = now
        job.next_retry_at = None
        job.attempt_count += 1
        if celery_task_id:
            job.celery_task_id = celery_task_id
        session.commit()

        # Re-verify org membership + active consent RIGHT BEFORE touching patient data!
        try:
            authorize_patient_clinical_access(
                session,
                current_user=actor,
                organization_id=job.organization_id,
                patient_id=job.patient_id,
                required_org_roles=INTEGRATION_VIEW_AND_TRANSFER_ROLES,
                purpose=job.purpose,
                operation="integration_outbound_transfer_execute",
            )
        except AppError as exc:
            job.status = OutboundTransferStatus.FAILED
            job.last_error_category = exc.error_code
            job.last_error_message_safe = exc.message[:500]
            job.completed_at = datetime.now(UTC)
            AuditRepository(session).record(
                actor_user_id=actor.id,
                organization_id=job.organization_id,
                actor_role=job.requested_by_role,
                action="integration.outbound_denied",
                resource_type="fhir_outbound_transfer_job",
                resource_id=str(job.id),
                outcome="denied",
                metadata_json={"reason": exc.error_code},
            )
            session.commit()
            return _to_transfer_response(job)

        # Revalidate stale capabilities at execution time before trusting cached capability JSON
        try:
            if _is_capability_cache_stale(integration, settings=active_settings, now=now):
                refreshed_cap = fetch_capability_statement(
                    fhir_base_url=integration.fhir_base_url,
                    settings=active_settings,
                    is_local_sandbox=integration.is_local_sandbox,
                    http_client=http_client,
                    resolver=resolver,
                )
                integration.capability_statement_json = refreshed_cap
                integration.capability_checked_at = datetime.now(UTC)
                integration.fhir_version = str(
                    refreshed_cap.get("fhir_version") or integration.fhir_version
                )
                session.commit()

            interaction = verify_capability_support(
                integration.capability_statement_json,
                resource_type=job.resource_type,
                bundle_type=job.bundle_type,
            )
            envelope = _build_authorized_fhir_envelope(
                session, actor=actor, job=job
            )
        except AppError as exc:
            job.status = OutboundTransferStatus.FAILED
            job.last_error_category = exc.error_code
            job.last_error_message_safe = exc.message[:500]
            job.completed_at = datetime.now(UTC)
            session.commit()
            return _to_transfer_response(job)

        if not envelope.validation.valid:
            job.status = OutboundTransferStatus.FAILED
            job.last_error_category = "fhir_validation_failed"
            job.last_error_message_safe = (
                f"Local FHIR R4 validation failed with {envelope.validation.error_count} errors."
            )
            job.completed_at = datetime.now(UTC)
            session.commit()
            return _to_transfer_response(job)

        # Decrypt/refresh token & pin outbound URL inside fail-closed AppError handling
        headers: dict[str, str] = {
            "Content-Type": FHIR_MIME_TYPE,
            "Accept": f"{FHIR_MIME_TYPE}, application/json",
        }
        try:
            refreshed_token = False
            if integration.auth_method != IntegrationAuthMethod.NONE:
                token_now = datetime.now(UTC)
                needs_refresh = (
                    integration.encrypted_access_token is None
                    or integration.tokens_revoked_at is not None
                    or (
                        integration.token_expires_at is not None
                        and ensure_utc(integration.token_expires_at) <= token_now
                    )
                )
                if needs_refresh and integration.encrypted_refresh_token:
                    refresh_integration_token(
                        session,
                        settings=active_settings,
                        current_user=actor,
                        organization_id=job.organization_id,
                        integration_id=integration.id,
                        http_client=http_client,
                        resolver=resolver,
                    )
                    refreshed_token = True
                    session.refresh(integration)
                if not integration.encrypted_access_token or (
                    integration.token_expires_at is not None
                    and ensure_utc(integration.token_expires_at) <= datetime.now(UTC)
                ):
                    job.status = OutboundTransferStatus.FAILED
                    job.last_error_category = "integration_auth_required"
                    job.last_error_message_safe = (
                        "External FHIR access token is missing or expired; "
                        "re-authorize integration."
                    )
                    job.completed_at = datetime.now(UTC)
                    session.commit()
                    return _to_transfer_response(job)

                access_tok = _decrypt_and_rotate_secret(
                    integration, "encrypted_access_token", settings=active_settings
                )
                headers["Authorization"] = f"{integration.token_type or 'Bearer'} {access_tok}"

            # Re-verify integration revocation AND consent right before outbound HTTP send
            session.refresh(integration)
            if not integration.is_active or (
                integration.auth_method != IntegrationAuthMethod.NONE
                and integration.tokens_revoked_at is not None
            ):
                job.status = OutboundTransferStatus.FAILED
                job.last_error_category = "integration_auth_revoked"
                job.last_error_message_safe = (
                    "Integration tokens were revoked before transmission completed."
                )
                job.completed_at = datetime.now(UTC)
                session.commit()
                return _to_transfer_response(job)

            if refreshed_token:
                authorize_patient_clinical_access(
                    session,
                    current_user=actor,
                    organization_id=job.organization_id,
                    patient_id=job.patient_id,
                    required_org_roles=INTEGRATION_VIEW_AND_TRANSFER_ROLES,
                    purpose=job.purpose,
                    operation="integration_outbound_transfer_send_recheck",
                )

            target = validate_and_pin_integration_url(
                integration.fhir_base_url,
                settings=active_settings,
                is_local_sandbox=integration.is_local_sandbox,
                resolver=resolver,
                field_name="fhir_base_url",
            )
        except AppError as exc:
            job.status = OutboundTransferStatus.FAILED
            job.last_error_category = exc.error_code
            job.last_error_message_safe = exc.message[:500]
            job.completed_at = datetime.now(UTC)
            AuditRepository(session).record(
                actor_user_id=actor.id,
                organization_id=job.organization_id,
                actor_role=job.requested_by_role,
                action="integration.outbound_failed",
                resource_type="fhir_outbound_transfer_job",
                resource_id=str(job.id),
                outcome="failure",
                metadata_json={"error_category": exc.error_code},
            )
            session.commit()
            return _to_transfer_response(job)
        validated_base = target.normalized_url
        fhir_payload = envelope.fhir_payload
        res_id = str(fhir_payload.get("id") or "")
        if interaction == "transaction":
            method = "POST"
            target_url = validated_base
        elif interaction == "update" and res_id:
            method = "PUT"
            target_url = f"{validated_base}/{job.resource_type}/{res_id}"
        else:
            method = "POST"
            target_url = f"{validated_base}/{job.resource_type}"

        try:
            if http_client is not None:
                resp = http_client.request(
                    method,
                    target_url,
                    json=fhir_payload,
                    headers=headers,
                    follow_redirects=False,
                    timeout=active_settings.integration_request_timeout_seconds,
                )
            else:
                with build_ssrf_safe_httpx_client(
                    target=target,
                    timeout_seconds=active_settings.integration_request_timeout_seconds,
                ) as client:
                    resp = client.request(
                        method,
                        target_url,
                        json=fhir_payload,
                        headers=headers,
                    )
        except (httpx.TimeoutException, httpx.HTTPError) as exc:
            category = (
                "outbound_timeout"
                if isinstance(exc, httpx.TimeoutException)
                else "outbound_network"
            )
            return _handle_transient_or_fail(
                session,
                job=job,
                actor=actor,
                category=category,
                message=(
                    "Temporary network or timeout error communicating with external FHIR server."
                ),
                allow_retry=allow_retry,
            )

        job.remote_status_code = resp.status_code
        if resp.status_code in {200, 201}:
            job.status = OutboundTransferStatus.COMPLETED
            loc = resp.headers.get("Content-Location") or resp.headers.get("Location")
            job.remote_location = loc[:255] if loc else None
            job.last_error_category = None
            job.last_error_message_safe = None
            job.completed_at = datetime.now(UTC)
            AuditRepository(session).record(
                actor_user_id=actor.id,
                organization_id=job.organization_id,
                actor_role=job.requested_by_role,
                action="integration.outbound_completed",
                resource_type="fhir_outbound_transfer_job",
                resource_id=str(job.id),
                outcome="success",
                metadata_json={
                    "transfer_identifier": job.transfer_identifier,
                    "fhir_resource_type": job.resource_type,
                    "remote_status_code": resp.status_code,
                },
            )
            session.commit()
            return _to_transfer_response(job)

        if resp.status_code >= 500 or resp.status_code == 429:
            return _handle_transient_or_fail(
                session,
                job=job,
                actor=actor,
                category=f"remote_http_{resp.status_code}",
                message=f"External FHIR server temporarily returned HTTP {resp.status_code}.",
                allow_retry=allow_retry,
            )

        is_redirect = 300 <= resp.status_code < 400
        job.status = OutboundTransferStatus.FAILED
        job.last_error_category = (
            "ssrf_redirect_blocked" if is_redirect else f"remote_http_{resp.status_code}"
        )
        job.last_error_message_safe = (
            "External FHIR server attempted an HTTP redirect (3xx), blocked by SSRF policy."
            if is_redirect
            else f"External FHIR server rejected payload with HTTP {resp.status_code}."
        )
        job.completed_at = datetime.now(UTC)
        AuditRepository(session).record(
            actor_user_id=actor.id,
            organization_id=job.organization_id,
            actor_role=job.requested_by_role,
            action="integration.outbound_failed",
            resource_type="fhir_outbound_transfer_job",
            resource_id=str(job.id),
            outcome="failure",
            metadata_json={
                "remote_status_code": resp.status_code,
                "error_category": job.last_error_category,
            },
        )
        session.commit()
        return _to_transfer_response(job)
    finally:
        if own_session:
            session.close()


def _handle_transient_or_fail(
    session: Session,
    *,
    job: FhirOutboundTransferJob,
    actor: User,
    category: str,
    message: str,
    allow_retry: bool,
) -> OutboundTransferJobResponse:
    if allow_retry and job.attempt_count <= job.max_retries:
        countdown = min(5 * (2 ** max(job.attempt_count - 1, 0)), 120)
        job.status = OutboundTransferStatus.QUEUED
        job.next_retry_at = datetime.now(UTC) + timedelta(seconds=countdown)
        job.last_error_category = category
        job.last_error_message_safe = message[:500]
        session.commit()
        raise TransientIntegrationError(
            message,
            retry_countdown=countdown,
            max_retries=job.max_retries,
            error_category=category,
        )
    job.status = OutboundTransferStatus.FAILED
    job.last_error_category = category
    job.last_error_message_safe = message[:500]
    job.completed_at = datetime.now(UTC)
    AuditRepository(session).record(
        actor_user_id=actor.id,
        organization_id=job.organization_id,
        actor_role=job.requested_by_role,
        action="integration.outbound_failed",
        resource_type="fhir_outbound_transfer_job",
        resource_id=str(job.id),
        outcome="failure",
        metadata_json={"error_category": category},
    )
    session.commit()
    return _to_transfer_response(job)


def recover_stalled_outbound_transfers(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    organization_id: uuid.UUID,
    ip_address_hash: str | None = None,
    stale_seconds: int = 180,
) -> dict[str, int]:
    """Safely re-queue stalled or un-dispatched outbound transfers using SKIP LOCKED."""
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INTEGRATION_MANAGE_ROLES,
        ip_address_hash=ip_address_hash,
    )
    now = datetime.now(UTC)
    stale_before = now - timedelta(seconds=stale_seconds)
    jobs = IntegrationRepository(db).list_stalled_outbound_transfers_for_update(
        organization_id=org_ctx.organization.id,
        stale_before=stale_before,
    )
    recovered = 0
    failed_exhausted = 0
    to_dispatch: list[uuid.UUID] = []
    for job in jobs:
        if job.attempt_count > job.max_retries:
            job.status = OutboundTransferStatus.FAILED
            job.last_error_category = "max_retries_exhausted"
            job.last_error_message_safe = (
                "Outbound transfer exceeded maximum allowed retry attempts."
            )
            job.completed_at = now
            failed_exhausted += 1
        else:
            job.status = OutboundTransferStatus.QUEUED
            job.celery_task_id = None
            job.last_error_category = "recovered_stalled_dispatch"
            recovered += 1
            to_dispatch.append(job.id)

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="integration.outbound_recovery_run",
        resource_type="external_fhir_integration",
        resource_id=str(org_ctx.organization.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"recovered_count": recovered, "failed_exhausted_count": failed_exhausted},
    )
    db.commit()

    for jid in to_dispatch:
        try:
            async_res = celery_app.send_task(
                "labsense.integration.execute_outbound_transfer",
                args=[str(jid)],
                queue=settings.celery_task_default_queue,
            )
            job_row = IntegrationRepository(db).get_transfer_job_for_update(jid)
            if job_row is not None:
                job_row.celery_task_id = str(async_res.id) if async_res.id else None
                db.commit()
        except Exception as exc:
            logger.warning(
                "Stalled outbound transfer re-dispatch failed; broker unavailable",
                extra={"extra_data": {"transfer_job_id": str(jid), "error": type(exc).__name__}},
            )

    return {"recovered_count": recovered, "failed_exhausted_count": failed_exhausted}


def _build_authorized_fhir_envelope(
    session: Session,
    *,
    actor: User,
    job: FhirOutboundTransferJob,
):
    if job.resource_type == "Bundle":
        return export_patient_fhir_bundle(
            session,
            current_user=actor,
            patient_id=job.patient_id,
            bundle_type=job.bundle_type or "transaction",
            organization_id_header=job.organization_id,
            purpose=job.purpose,
            persist_export=False,
        )
    if job.resource_type == "Patient":
        return export_patient_resource(
            session,
            current_user=actor,
            patient_id=job.patient_id,
            organization_id_header=job.organization_id,
            purpose=job.purpose,
            persist_export=False,
        )
    target_uuid = uuid.UUID(str(job.target_resource_id))
    if job.resource_type == "Observation":
        return export_observation_resource(
            session,
            current_user=actor,
            patient_id=job.patient_id,
            result_id=target_uuid,
            organization_id_header=job.organization_id,
            purpose=job.purpose,
            persist_export=False,
        )
    if job.resource_type == "DiagnosticReport":
        return export_diagnostic_report_resource(
            session,
            current_user=actor,
            patient_id=job.patient_id,
            report_id=target_uuid,
            organization_id_header=job.organization_id,
            purpose=job.purpose,
            persist_export=False,
        )
    return export_document_reference_resource(
        session,
        current_user=actor,
        patient_id=job.patient_id,
        document_id=target_uuid,
        organization_id_header=job.organization_id,
        purpose=job.purpose,
        persist_export=False,
    )
