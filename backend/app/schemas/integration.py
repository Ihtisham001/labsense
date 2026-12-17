"""Pydantic schemas for Milestone 06C external FHIR integrations & SMART on FHIR sandbox."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.models.integration import (
    IntegrationAuthMethod,
    IntegrationConnectionStatus,
    IntegrationEnvironmentType,
    OutboundTransferStatus,
)


class CreateIntegrationRequest(BaseModel):
    """Register an organization-scoped external HIS/LIS/EHR FHIR endpoint or local sandbox."""

    name: str = Field(..., min_length=2, max_length=160)
    environment_type: IntegrationEnvironmentType = IntegrationEnvironmentType.SANDBOX
    is_local_sandbox: bool = False
    fhir_base_url: str = Field(..., min_length=8, max_length=500)
    fhir_version: str = Field(default="4.0.1", min_length=3, max_length=24)
    auth_method: IntegrationAuthMethod = IntegrationAuthMethod.NONE
    smart_authorize_url: str | None = Field(default=None, max_length=500)
    smart_token_url: str | None = Field(default=None, max_length=500)
    smart_issuer: str | None = Field(default=None, max_length=500)
    smart_jwks_url: str | None = Field(default=None, max_length=500)
    smart_client_id: str | None = Field(default=None, max_length=160)
    smart_client_secret: str | None = Field(default=None, max_length=500)
    smart_scopes: str | None = Field(
        default="openid fhirUser patient/*.read user/*.write", max_length=500
    )
    smart_redirect_uri: str | None = Field(default=None, max_length=500)
    oidc_audience: str | None = Field(default=None, max_length=255)


class IntegrationResponse(BaseModel):
    """Sanitized organization-scoped integration view (never exposes raw secrets/tokens)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    environment_type: IntegrationEnvironmentType
    is_local_sandbox: bool
    fhir_base_url: str
    fhir_version: str
    auth_method: IntegrationAuthMethod
    smart_authorize_url: str | None = None
    smart_token_url: str | None = None
    smart_issuer: str | None = None
    smart_jwks_url: str | None = None
    smart_client_id: str | None = None
    smart_scopes: str | None = None
    smart_redirect_uri: str | None = None
    oidc_audience: str | None = None
    has_client_secret: bool
    has_active_token: bool
    has_refresh_token: bool
    is_token_expired: bool
    token_expires_at: datetime | None = None
    token_scope: str | None = None
    connection_status: IntegrationConnectionStatus
    last_health_check_at: datetime | None = None
    last_successful_health_check_at: datetime | None = None
    last_error_code: str | None = None
    last_error_message_safe: str | None = None
    capability_statement: dict[str, Any] | None = None
    capability_checked_at: datetime | None = None
    is_active: bool
    inbound_enabled: bool = False
    has_inbound_signing_secret: bool = False
    created_at: datetime
    updated_at: datetime


class IntegrationListResponse(BaseModel):
    """List of organization-scoped external integrations."""

    items: list[IntegrationResponse]
    inbound_fhir_writes_enabled: bool = False
    production_interoperability_active: bool = False


class SmartAuthorizeRequest(BaseModel):
    """Initiate SMART App Launch OAuth 2.0 + PKCE (S256) flow."""

    redirect_uri: str | None = Field(default=None, max_length=500)
    scopes: str | None = Field(default=None, max_length=500)


class SmartAuthorizeResponse(BaseModel):
    """Authorization redirect URL + opaque state identifier (verifier stays server-side)."""

    authorization_url: str
    state: str
    redirect_uri: str
    scope: str
    expires_at: datetime


class SmartCallbackRequest(BaseModel):
    """Exchange single-use OAuth authorization code + CSRF state at SMART token endpoint."""

    code: str = Field(..., min_length=4, max_length=2048)
    state: str = Field(..., min_length=16, max_length=256)


class OutboundTransferCreateRequest(BaseModel):
    """Explicit authorized user request to transmit verified patient FHIR data outbound."""

    resource_type: Literal[
        "Patient", "Observation", "DiagnosticReport", "DocumentReference", "Bundle"
    ]
    target_resource_id: uuid.UUID | None = None
    bundle_type: Literal["collection", "document", "transaction"] | None = "transaction"
    purpose: str = Field(default="clinical_review", max_length=64)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)


class OutboundTransferJobResponse(BaseModel):
    """Non-PHI status record of an outbound FHIR transfer job."""

    id: uuid.UUID
    transfer_identifier: str
    integration_id: uuid.UUID
    organization_id: uuid.UUID
    patient_id: uuid.UUID
    requested_by_user_id: uuid.UUID | None = None
    requested_by_role: str
    purpose: str
    resource_type: str
    target_resource_id: str | None = None
    bundle_type: str | None = None
    status: OutboundTransferStatus
    celery_task_id: str | None = None
    attempt_count: int
    max_retries: int
    remote_status_code: int | None = None
    remote_location: str | None = None
    last_error_category: str | None = None
    last_error_message_safe: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    queued_at: datetime


class OutboundTransferListResponse(BaseModel):
    """Paginated organization-scoped outbound transfer history."""

    items: list[OutboundTransferJobResponse]
    total: int
