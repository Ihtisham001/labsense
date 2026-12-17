"""Organization-scoped external FHIR integration registry, SMART OAuth states & transfer jobs."""

import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class IntegrationEnvironmentType(enum.StrEnum):
    """Deployment classification of a configured external FHIR endpoint."""

    SANDBOX = "sandbox"
    STAGING_PARTNER = "staging_partner"
    PRODUCTION_CANDIDATE = "production_candidate"


class IntegrationAuthMethod(enum.StrEnum):
    """Supported authentication mechanisms for external FHIR servers."""

    NONE = "none"
    SMART_OAUTH2_PKCE = "smart_oauth2_pkce"
    CLIENT_CREDENTIALS = "client_credentials"


class IntegrationConnectionStatus(enum.StrEnum):
    """Observed runtime state of an external FHIR integration."""

    CONFIGURED = "configured"
    CONNECTED = "connected"
    AUTH_REQUIRED = "auth_required"
    ERROR = "error"
    DISABLED = "disabled"


class OutboundTransferStatus(enum.StrEnum):
    """Lifecycle status for durable Celery-executed outbound FHIR transfers."""

    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ExternalFhirIntegration(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Organization-scoped external HIS/LIS/EHR FHIR R4 endpoint registry.

    OAuth client secrets, access tokens, and refresh tokens are stored strictly as
    AES-256-GCM ciphertexts encrypted under a dedicated integration key — never plaintext.
    """

    __tablename__ = "external_fhir_integrations"
    __table_args__ = (
        Index("ix_ext_fhir_org_active", "organization_id", "is_active"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    environment_type: Mapped[IntegrationEnvironmentType] = mapped_column(
        Enum(
            IntegrationEnvironmentType,
            name="integration_environment_type",
            native_enum=False,
        ),
        nullable=False,
        default=IntegrationEnvironmentType.SANDBOX,
    )
    is_local_sandbox: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    fhir_base_url: Mapped[str] = mapped_column(String(500), nullable=False)
    fhir_version: Mapped[str] = mapped_column(
        String(24), nullable=False, default="4.0.1", server_default="4.0.1"
    )
    auth_method: Mapped[IntegrationAuthMethod] = mapped_column(
        Enum(IntegrationAuthMethod, name="integration_auth_method", native_enum=False),
        nullable=False,
        default=IntegrationAuthMethod.NONE,
    )

    # SMART on FHIR / OAuth 2.0 / OIDC public configuration
    smart_authorize_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    smart_token_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    smart_issuer: Mapped[str | None] = mapped_column(String(500), nullable=True)
    smart_jwks_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    smart_client_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    smart_scopes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    smart_redirect_uri: Mapped[str | None] = mapped_column(String(500), nullable=True)
    oidc_audience: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # AES-256-GCM encrypted credentials/tokens ONLY (never returned in API responses)
    encrypted_client_secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_access_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_refresh_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    token_scope: Mapped[str | None] = mapped_column(String(500), nullable=True)
    token_subject_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tokens_revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    connection_status: Mapped[IntegrationConnectionStatus] = mapped_column(
        Enum(
            IntegrationConnectionStatus,
            name="integration_connection_status",
            native_enum=False,
        ),
        nullable=False,
        default=IntegrationConnectionStatus.CONFIGURED,
    )
    last_health_check_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_successful_health_check_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_message_safe: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # Non-PHI CapabilityStatement summary
    capability_statement_json: Mapped[dict[str, object] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=True,
    )
    capability_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    inbound_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    encrypted_inbound_signing_secret: Mapped[str | None] = mapped_column(Text, nullable=True)

    organization = relationship("Organization")


class SmartOAuthLaunchState(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Short-lived, single-use OAuth 2.0 + PKCE + OIDC launch state bound to an org user."""

    __tablename__ = "smart_oauth_launch_states"
    __table_args__ = (
        Index("ix_smart_oauth_states_expires", "expires_at"),
    )

    integration_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("external_fhir_integrations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    initiated_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    state_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    encrypted_pkce_verifier: Mapped[str] = mapped_column(Text, nullable=False)
    nonce_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    redirect_uri: Mapped[str] = mapped_column(String(500), nullable=False)
    requested_scope: Mapped[str] = mapped_column(String(500), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class FhirOutboundTransferJob(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Idempotent Celery-backed outbound FHIR transfer record (no raw PHI payloads stored)."""

    __tablename__ = "fhir_outbound_transfer_jobs"
    __table_args__ = (
        Index(
            "uq_fhir_outbound_idempotency",
            "integration_id",
            "idempotency_key_hash",
            unique=True,
            postgresql_where=text("idempotency_key_hash IS NOT NULL"),
            sqlite_where=text("idempotency_key_hash IS NOT NULL"),
        ),
        Index(
            "ix_fhir_outbound_org_created",
            "organization_id",
            "created_at",
        ),
    )

    transfer_identifier: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False
    )
    idempotency_key_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    integration_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("external_fhir_integrations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("patients.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    requested_by_role: Mapped[str] = mapped_column(String(48), nullable=False)
    purpose: Mapped[str] = mapped_column(String(64), nullable=False, default="clinical_review")
    resource_type: Mapped[str] = mapped_column(String(48), nullable=False)
    target_resource_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    bundle_type: Mapped[str | None] = mapped_column(String(24), nullable=True)
    status: Mapped[OutboundTransferStatus] = mapped_column(
        Enum(OutboundTransferStatus, name="outbound_transfer_status", native_enum=False),
        nullable=False,
        default=OutboundTransferStatus.QUEUED,
    )
    celery_task_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    remote_status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    remote_location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_message_safe: Mapped[str | None] = mapped_column(String(500), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    queued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )

    integration = relationship("ExternalFhirIntegration")
    patient = relationship("Patient")
    organization = relationship("Organization")
