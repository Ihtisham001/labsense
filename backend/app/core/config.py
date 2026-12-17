"""Application settings loaded from environment variables."""

import json
import os
from decimal import Decimal
from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import parse_qs, urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_PLACEHOLDER_SECRETS = frozenset(
    {
        "dev-only-insecure-change-me-32-chars-minimum",
        "dev-only-mfa-encryption-key-change-me-32",
        "dev-only-integration-secret-key-change-me-32",
        "dev-only-quarantine-encryption-key-change-me-32",
    }
)
_PLACEHOLDER_PASSWORDS = frozenset(
    {
        "",
        "change_me",
        "change_me_local_dev_password",
        "change_me_local_app_runtime_password",
        "postgres",
        "password",
        "secret",
        "admin",
        "minioadmin",
    }
)


def _is_weak_or_placeholder_secret(value: str | None) -> bool:
    if not value:
        return True
    cleaned = value.strip()
    lowered = cleaned.lower()
    return (
        len(cleaned) < 32
        or cleaned in _PLACEHOLDER_SECRETS
        or lowered.startswith("change_me")
        or lowered.startswith("dev-only-")
        or len(set(cleaned)) < 4
    )


def _has_redis_password(redis_url: str) -> bool:
    parsed = urlsplit(redis_url.strip())
    return bool(parsed.password and not parsed.password.lower().startswith("change_me"))


class Settings(BaseSettings):
    """Typed runtime configuration for the LabSense backend."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = Field(default="LabSense API", alias="APP_NAME")
    app_version: str = Field(default="0.1.0", alias="APP_VERSION")
    environment: Literal["development", "staging", "production", "test"] = Field(
        default="development", alias="ENVIRONMENT"
    )
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    api_v1_prefix: str = Field(default="/api/v1", alias="API_V1_PREFIX")
    backend_host: str = Field(default="0.0.0.0", alias="BACKEND_HOST")
    backend_port: int = Field(default=8000, alias="BACKEND_PORT")

    cors_origins: Annotated[list[str], NoDecode] = Field(
        default=["http://localhost:3000", "http://127.0.0.1:3000"],
        alias="CORS_ORIGINS",
    )

    database_url: str = Field(
        default="postgresql+psycopg://labsense_user:change_me_local_dev_password@localhost:5432/labsense_db",
        alias="DATABASE_URL",
    )
    db_pool_size: int = Field(default=5, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(default=10, alias="DB_MAX_OVERFLOW")
    db_echo: bool = Field(default=False, alias="DB_ECHO")
    db_allow_insecure_transport: bool = Field(
        default=False, alias="DB_ALLOW_INSECURE_TRANSPORT"
    )
    redis_allow_insecure_transport: bool = Field(
        default=False, alias="REDIS_ALLOW_INSECURE_TRANSPORT"
    )
    secrets_provider: Literal["env", "aws_secrets_manager"] = Field(
        default="env", alias="SECRETS_PROVIDER"
    )
    aws_secrets_manager_secret_id: str | None = Field(
        default=None, alias="AWS_SECRETS_MANAGER_SECRET_ID"
    )
    aws_secrets_manager_region: str = Field(
        default="ap-south-1", alias="AWS_SECRETS_MANAGER_REGION"
    )

    # --- Authentication, Cookies & JWT ---
    auth_jwt_secret: str = Field(
        default="dev-only-insecure-change-me-32-chars-minimum",
        alias="AUTH_JWT_SECRET",
    )
    auth_jwt_algorithm: Literal["HS256", "HS384", "HS512"] = Field(
        default="HS256", alias="AUTH_JWT_ALGORITHM"
    )
    auth_jwt_issuer: str = Field(default="labsense-api", alias="AUTH_JWT_ISSUER")
    auth_jwt_audience: str = Field(default="labsense-client", alias="AUTH_JWT_AUDIENCE")
    auth_access_token_expire_minutes: int = Field(
        default=15, ge=1, le=1440, alias="AUTH_ACCESS_TOKEN_EXPIRE_MINUTES"
    )
    auth_refresh_token_expire_days: int = Field(
        default=7, ge=1, le=90, alias="AUTH_REFRESH_TOKEN_EXPIRE_DAYS"
    )
    auth_session_absolute_max_days: int = Field(
        default=30, ge=1, le=365, alias="AUTH_SESSION_ABSOLUTE_MAX_DAYS"
    )
    auth_refresh_cookie_name: str = Field(
        default="labsense_refresh_token", alias="AUTH_REFRESH_COOKIE_NAME"
    )
    auth_csrf_cookie_name: str = Field(
        default="labsense_csrf_token", alias="AUTH_CSRF_COOKIE_NAME"
    )
    auth_cookie_secure: bool | None = Field(default=None, alias="AUTH_COOKIE_SECURE")
    auth_cookie_samesite: Literal["lax", "strict", "none"] = Field(
        default="lax", alias="AUTH_COOKIE_SAMESITE"
    )
    auth_cookie_domain: str | None = Field(default=None, alias="AUTH_COOKIE_DOMAIN")
    auth_refresh_cookie_path: str = Field(
        default="/api/v1/auth", alias="AUTH_REFRESH_COOKIE_PATH"
    )
    auth_mfa_issuer: str = Field(default="LabSense", alias="AUTH_MFA_ISSUER")
    auth_mfa_encryption_key_id: str = Field(
        default="k1", min_length=1, max_length=32, alias="AUTH_MFA_ENCRYPTION_KEY_ID"
    )
    auth_mfa_encryption_key: str = Field(
        default="dev-only-mfa-encryption-key-change-me-32",
        alias="AUTH_MFA_ENCRYPTION_KEY",
    )
    auth_mfa_previous_encryption_keys: Annotated[dict[str, str], NoDecode] = Field(
        default_factory=dict,
        alias="AUTH_MFA_PREVIOUS_ENCRYPTION_KEYS",
    )
    auth_mfa_challenge_expire_seconds: int = Field(
        default=300, ge=60, le=900, alias="AUTH_MFA_CHALLENGE_EXPIRE_SECONDS"
    )
    auth_mfa_challenge_max_attempts: int = Field(
        default=5, ge=1, le=20, alias="AUTH_MFA_CHALLENGE_MAX_ATTEMPTS"
    )
    auth_mfa_enrollment_ttl_minutes: int = Field(
        default=30, ge=5, le=1440, alias="AUTH_MFA_ENROLLMENT_TTL_MINUTES"
    )
    auth_mfa_enrollment_max_attempts: int = Field(
        default=5, ge=1, le=20, alias="AUTH_MFA_ENROLLMENT_MAX_ATTEMPTS"
    )
    auth_mfa_require_password_on_enroll: bool = Field(
        default=False, alias="AUTH_MFA_REQUIRE_PASSWORD_ON_ENROLL"
    )

    @property
    def effective_mfa_require_password_on_enroll(self) -> bool:
        """Require password reauth on MFA enrollment when configured."""
        return self.auth_mfa_require_password_on_enroll
    auth_require_verified_email: bool = Field(
        default=False, alias="AUTH_REQUIRE_VERIFIED_EMAIL"
    )
    email_verification_expire_hours: int = Field(
        default=24, ge=1, le=168, alias="EMAIL_VERIFICATION_EXPIRE_HOURS"
    )
    password_reset_expire_minutes: int = Field(
        default=30, ge=5, le=240, alias="PASSWORD_RESET_EXPIRE_MINUTES"
    )
    security_token_max_attempts: int = Field(
        default=5, ge=1, le=20, alias="SECURITY_TOKEN_MAX_ATTEMPTS"
    )

    # --- Rate Limiting ---
    rate_limit_enabled: bool = Field(default=True, alias="RATE_LIMIT_ENABLED")
    rate_limit_backend: Literal["local_memory", "redis"] | None = Field(
        default=None, alias="RATE_LIMIT_BACKEND"
    )
    rate_limit_redis_url: str | None = Field(default=None, alias="RATE_LIMIT_REDIS_URL")
    rate_limit_redis_fail_open: bool | None = Field(
        default=None, alias="RATE_LIMIT_REDIS_FAIL_OPEN"
    )
    trust_proxy_headers: bool = Field(default=False, alias="TRUST_PROXY_HEADERS")
    trust_proxy_count: int = Field(default=1, ge=1, le=10, alias="TRUST_PROXY_COUNT")
    auth_rate_limit_register_max: int = Field(
        default=15, ge=1, le=10000, alias="AUTH_RATE_LIMIT_REGISTER_MAX"
    )
    auth_rate_limit_register_window_seconds: int = Field(
        default=300, ge=1, le=86400, alias="AUTH_RATE_LIMIT_REGISTER_WINDOW_SECONDS"
    )
    auth_rate_limit_login_max: int = Field(
        default=20, ge=1, le=10000, alias="AUTH_RATE_LIMIT_LOGIN_MAX"
    )
    auth_rate_limit_login_window_seconds: int = Field(
        default=60, ge=1, le=86400, alias="AUTH_RATE_LIMIT_LOGIN_WINDOW_SECONDS"
    )
    auth_rate_limit_login_account_max: int = Field(
        default=10, ge=1, le=10000, alias="AUTH_RATE_LIMIT_LOGIN_ACCOUNT_MAX"
    )
    auth_rate_limit_login_account_window_seconds: int = Field(
        default=300, ge=1, le=86400, alias="AUTH_RATE_LIMIT_LOGIN_ACCOUNT_WINDOW_SECONDS"
    )
    auth_rate_limit_refresh_max: int = Field(
        default=30, ge=1, le=10000, alias="AUTH_RATE_LIMIT_REFRESH_MAX"
    )
    auth_rate_limit_refresh_window_seconds: int = Field(
        default=60, ge=1, le=86400, alias="AUTH_RATE_LIMIT_REFRESH_WINDOW_SECONDS"
    )
    auth_rate_limit_mfa_max: int = Field(
        default=10, ge=1, le=10000, alias="AUTH_RATE_LIMIT_MFA_MAX"
    )
    auth_rate_limit_mfa_window_seconds: int = Field(
        default=300, ge=1, le=86400, alias="AUTH_RATE_LIMIT_MFA_WINDOW_SECONDS"
    )
    auth_rate_limit_recovery_max: int = Field(
        default=10, ge=1, le=10000, alias="AUTH_RATE_LIMIT_RECOVERY_MAX"
    )
    auth_rate_limit_recovery_window_seconds: int = Field(
        default=300, ge=1, le=86400, alias="AUTH_RATE_LIMIT_RECOVERY_WINDOW_SECONDS"
    )
    ai_summary_rate_limit_max: int = Field(
        default=15, ge=1, le=10000, alias="AI_SUMMARY_RATE_LIMIT_MAX"
    )
    ai_summary_rate_limit_window_seconds: int = Field(
        default=60, ge=1, le=86400, alias="AI_SUMMARY_RATE_LIMIT_WINDOW_SECONDS"
    )
    report_generate_rate_limit_max: int = Field(
        default=20, ge=1, le=10000, alias="REPORT_GENERATE_RATE_LIMIT_MAX"
    )
    report_generate_rate_limit_window_seconds: int = Field(
        default=60, ge=1, le=86400, alias="REPORT_GENERATE_RATE_LIMIT_WINDOW_SECONDS"
    )
    fhir_export_rate_limit_max: int = Field(
        default=40, ge=1, le=10000, alias="FHIR_EXPORT_RATE_LIMIT_MAX"
    )
    fhir_export_rate_limit_window_seconds: int = Field(
        default=60, ge=1, le=86400, alias="FHIR_EXPORT_RATE_LIMIT_WINDOW_SECONDS"
    )
    integration_rate_limit_max: int = Field(
        default=30, ge=1, le=10000, alias="INTEGRATION_RATE_LIMIT_MAX"
    )
    integration_rate_limit_window_seconds: int = Field(
        default=60, ge=1, le=86400, alias="INTEGRATION_RATE_LIMIT_WINDOW_SECONDS"
    )
    inbound_fhir_rate_limit_max: int = Field(
        default=30, ge=1, le=10000, alias="INBOUND_FHIR_RATE_LIMIT_MAX"
    )
    inbound_fhir_rate_limit_window_seconds: int = Field(
        default=60, ge=1, le=86400, alias="INBOUND_FHIR_RATE_LIMIT_WINDOW_SECONDS"
    )

    @property
    def effective_rate_limit_backend(self) -> Literal["local_memory", "redis"]:
        """Use local memory in dev/test unless Redis is set; require Redis in prod."""
        if self.rate_limit_backend is not None:
            return self.rate_limit_backend
        if self.environment in ("development", "test"):
            return "local_memory"
        return "redis"

    @property
    def effective_rate_limit_redis_url(self) -> str:
        """Resolve Redis URL for distributed rate limiting from dedicated or broker setting."""
        return (self.rate_limit_redis_url or self.celery_broker_url).strip()

    @property
    def effective_rate_limit_fail_open(self) -> bool:
        """Fail closed in staging/production when Redis rate limiter is unavailable."""
        if self.rate_limit_redis_fail_open is not None:
            return self.rate_limit_redis_fail_open
        return False

    # --- Malware Scanning Abstraction (Milestone 06A) ---
    malware_scanner_backend: Literal["disabled_dev", "clamav", "clamav_unconfigured"] | None = (
        Field(default=None, alias="MALWARE_SCANNER_BACKEND")
    )
    malware_scanner_host: str | None = Field(default=None, alias="MALWARE_SCANNER_HOST")
    malware_scanner_port: int = Field(default=3310, ge=1, le=65535, alias="MALWARE_SCANNER_PORT")
    malware_scanner_socket_path: str | None = Field(
        default=None, alias="MALWARE_SCANNER_SOCKET_PATH"
    )
    malware_scanner_timeout_seconds: float = Field(
        default=10.0, ge=0.5, le=120.0, alias="MALWARE_SCANNER_TIMEOUT_SECONDS"
    )
    malware_scanner_fail_open: bool = Field(default=False, alias="MALWARE_SCANNER_FAIL_OPEN")

    @property
    def effective_malware_scanner_backend(
        self,
    ) -> Literal["disabled_dev", "clamav", "clamav_unconfigured"]:
        """Require explicit scanner in staging/prod; allow disabled_dev stub locally."""
        if self.malware_scanner_backend is not None:
            return self.malware_scanner_backend
        if self.environment in ("development", "test"):
            return "disabled_dev"
        return "clamav_unconfigured"

    # --- Medical Document Storage ---
    document_storage_backend: (
        Literal["local_filesystem", "s3_compatible", "s3_unconfigured"] | None
    ) = Field(default=None, alias="DOCUMENT_STORAGE_BACKEND")
    document_storage_dir: str = Field(
        default="/tmp/labsense-private-documents",
        alias="DOCUMENT_STORAGE_DIR",
    )
    document_storage_bucket: str = Field(
        default="labsense-private-dev",
        alias="DOCUMENT_STORAGE_BUCKET",
    )
    document_storage_endpoint_url: str | None = Field(
        default=None, alias="DOCUMENT_STORAGE_ENDPOINT_URL"
    )
    document_storage_region: str = Field(
        default="ap-south-1", alias="DOCUMENT_STORAGE_REGION"
    )
    document_storage_access_key_id: str | None = Field(
        default=None, alias="DOCUMENT_STORAGE_ACCESS_KEY_ID"
    )
    document_storage_secret_access_key: str | None = Field(
        default=None, alias="DOCUMENT_STORAGE_SECRET_ACCESS_KEY"
    )
    document_storage_use_iam_role: bool = Field(
        default=False, alias="DOCUMENT_STORAGE_USE_IAM_ROLE"
    )
    document_storage_kms_key_id: str | None = Field(
        default=None, alias="DOCUMENT_STORAGE_KMS_KEY_ID"
    )
    document_storage_sse_algorithm: Literal["aws:kms", "AES256", "none"] = Field(
        default="aws:kms", alias="DOCUMENT_STORAGE_SSE_ALGORITHM"
    )
    document_storage_require_kms: bool = Field(
        default=False, alias="DOCUMENT_STORAGE_REQUIRE_KMS"
    )
    document_storage_force_path_style: bool = Field(
        default=True, alias="DOCUMENT_STORAGE_FORCE_PATH_STYLE"
    )
    document_max_file_size_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=1024,
        le=100 * 1024 * 1024,
        alias="DOCUMENT_MAX_FILE_SIZE_BYTES",
    )
    document_org_max_total_bytes: int = Field(
        default=500 * 1024 * 1024,
        ge=1024,
        alias="DOCUMENT_ORG_MAX_TOTAL_BYTES",
    )
    document_org_max_count: int = Field(
        default=1000,
        ge=1,
        le=1_000_000,
        alias="DOCUMENT_ORG_MAX_COUNT",
    )
    document_upload_rate_limit_max: int = Field(
        default=20,
        ge=1,
        le=10000,
        alias="DOCUMENT_UPLOAD_RATE_LIMIT_MAX",
    )
    document_upload_rate_limit_window_seconds: int = Field(
        default=60,
        ge=1,
        le=86400,
        alias="DOCUMENT_UPLOAD_RATE_LIMIT_WINDOW_SECONDS",
    )

    @property
    def effective_document_storage_backend(
        self,
    ) -> Literal["local_filesystem", "s3_compatible", "s3_unconfigured"]:
        """Default to local private filesystem in dev/test; require explicit S3 config in prod."""
        if self.document_storage_backend is not None:
            return self.document_storage_backend
        if self.environment in ("development", "test"):
            return "local_filesystem"
        return "s3_unconfigured"

    # --- Transactional Email & Retention Maintenance (Milestone 06A.1) ---
    email_provider: Literal["local_dev_mailbox", "smtp", "unconfigured"] | None = Field(
        default=None, alias="EMAIL_PROVIDER"
    )
    email_from_address: str = Field(
        default="noreply@labsense.local", alias="EMAIL_FROM_ADDRESS"
    )
    smtp_host: str | None = Field(default=None, alias="SMTP_HOST")
    smtp_port: int = Field(default=587, ge=1, le=65535, alias="SMTP_PORT")
    smtp_username: str | None = Field(default=None, alias="SMTP_USERNAME")
    smtp_password: str | None = Field(default=None, alias="SMTP_PASSWORD")
    smtp_use_tls: bool = Field(default=True, alias="SMTP_USE_TLS")
    frontend_base_url: str = Field(default="http://localhost:3000", alias="FRONTEND_BASE_URL")

    @property
    def effective_email_provider(
        self,
    ) -> Literal["local_dev_mailbox", "smtp", "unconfigured"]:
        """Use isolated in-memory outbox in dev/test; require real provider in staging/prod."""
        if self.email_provider is not None:
            return self.email_provider
        if self.environment in ("development", "test"):
            return "local_dev_mailbox"
        return "unconfigured"

    auth_session_retention_days: int = Field(
        default=30, ge=1, le=3650, alias="AUTH_SESSION_RETENTION_DAYS"
    )
    security_token_retention_days: int = Field(
        default=7, ge=1, le=365, alias="SECURITY_TOKEN_RETENTION_DAYS"
    )
    ocr_job_retention_days: int = Field(
        default=180, ge=1, le=3650, alias="OCR_JOB_RETENTION_DAYS"
    )
    generated_report_retention_days: int = Field(
        default=365, ge=1, le=3650, alias="GENERATED_REPORT_RETENTION_DAYS"
    )
    document_physical_purge_enabled: bool = Field(
        default=False, alias="DOCUMENT_PHYSICAL_PURGE_ENABLED"
    )
    maintenance_cleanup_enabled: bool = Field(
        default=True, alias="MAINTENANCE_CLEANUP_ENABLED"
    )
    maintenance_cleanup_interval_seconds: int = Field(
        default=3600, ge=60, le=86400, alias="MAINTENANCE_CLEANUP_INTERVAL_SECONDS"
    )

    # --- OCR Extraction & Asynchronous Processing ---
    ocr_processing_backend: (
        Literal["local_thread_pool", "celery_redis", "celery_unconfigured"] | None
    ) = Field(default=None, alias="OCR_PROCESSING_BACKEND")
    ocr_max_pages: int = Field(default=20, ge=1, le=200, alias="OCR_MAX_PAGES")
    ocr_max_image_pixels: int = Field(
        default=25_000_000, ge=100_000, le=100_000_000, alias="OCR_MAX_IMAGE_PIXELS"
    )
    ocr_max_image_dimension: int = Field(
        default=8000, ge=500, le=20000, alias="OCR_MAX_IMAGE_DIMENSION"
    )
    ocr_render_dpi: int = Field(default=200, ge=100, le=400, alias="OCR_RENDER_DPI")
    ocr_min_embedded_text_chars: int = Field(
        default=40, ge=5, le=1000, alias="OCR_MIN_EMBEDDED_TEXT_CHARS"
    )
    ocr_job_timeout_seconds: int = Field(
        default=60, ge=5, le=600, alias="OCR_JOB_TIMEOUT_SECONDS"
    )
    ocr_max_retries: int = Field(default=3, ge=0, le=10, alias="OCR_MAX_RETRIES")
    ocr_worker_threads: int = Field(default=2, ge=1, le=8, alias="OCR_WORKER_THREADS")
    ocr_stalled_job_timeout_seconds: int = Field(
        default=180, ge=30, le=3600, alias="OCR_STALLED_JOB_TIMEOUT_SECONDS"
    )

    # --- Durable Background Processing (Celery + Redis) ---
    celery_broker_url: str = Field(
        default="redis://localhost:6379/0", alias="CELERY_BROKER_URL"
    )
    celery_result_backend: str | None = Field(
        default=None, alias="CELERY_RESULT_BACKEND"
    )
    celery_task_default_queue: str = Field(
        default="ocr_processing",
        min_length=1,
        max_length=64,
        alias="CELERY_TASK_DEFAULT_QUEUE",
    )
    celery_task_always_eager: bool = Field(
        default=False, alias="CELERY_TASK_ALWAYS_EAGER"
    )
    celery_task_soft_time_limit_seconds: int = Field(
        default=60, ge=5, le=600, alias="CELERY_TASK_SOFT_TIME_LIMIT_SECONDS"
    )
    celery_task_time_limit_seconds: int = Field(
        default=90, ge=10, le=900, alias="CELERY_TASK_TIME_LIMIT_SECONDS"
    )
    celery_task_max_retries: int = Field(
        default=3, ge=0, le=10, alias="CELERY_TASK_MAX_RETRIES"
    )
    celery_task_retry_backoff_seconds: int = Field(
        default=5, ge=1, le=300, alias="CELERY_TASK_RETRY_BACKOFF_SECONDS"
    )
    celery_task_retry_backoff_max_seconds: int = Field(
        default=120, ge=5, le=3600, alias="CELERY_TASK_RETRY_BACKOFF_MAX_SECONDS"
    )
    celery_worker_concurrency: int = Field(
        default=2, ge=1, le=16, alias="CELERY_WORKER_CONCURRENCY"
    )
    celery_broker_connection_timeout: float = Field(
        default=3.0, ge=0.5, le=30.0, alias="CELERY_BROKER_CONNECTION_TIMEOUT"
    )
    ocr_outbox_relay_enabled: bool = Field(
        default=True, alias="OCR_OUTBOX_RELAY_ENABLED"
    )
    ocr_outbox_poll_interval_seconds: float = Field(
        default=2.0, ge=0.2, le=60.0, alias="OCR_OUTBOX_POLL_INTERVAL_SECONDS"
    )
    ocr_outbox_batch_size: int = Field(
        default=20, ge=1, le=200, alias="OCR_OUTBOX_BATCH_SIZE"
    )
    ocr_outbox_max_attempts: int = Field(
        default=5, ge=1, le=20, alias="OCR_OUTBOX_MAX_ATTEMPTS"
    )
    ocr_outbox_retry_backoff_seconds: int = Field(
        default=3, ge=1, le=300, alias="OCR_OUTBOX_RETRY_BACKOFF_SECONDS"
    )
    ocr_outbox_retry_backoff_max_seconds: int = Field(
        default=120, ge=5, le=3600, alias="OCR_OUTBOX_RETRY_BACKOFF_MAX_SECONDS"
    )
    ocr_execution_lease_seconds: int = Field(
        default=120, ge=30, le=900, alias="OCR_EXECUTION_LEASE_SECONDS"
    )

    @property
    def effective_ocr_processing_backend(
        self,
    ) -> Literal["local_thread_pool", "celery_redis", "celery_unconfigured"]:
        """Use bounded local thread-pool in dev/test; require Celery/Redis in staging/prod."""
        if self.ocr_processing_backend is not None:
            return self.ocr_processing_backend
        if self.environment in ("development", "test"):
            return "local_thread_pool"
        return "celery_unconfigured"

    # --- Patient Invitations & Delivery ---
    invitation_default_expire_hours: int = Field(
        default=72, ge=1, le=720, alias="INVITATION_DEFAULT_EXPIRE_HOURS"
    )
    invitation_max_verification_attempts: int = Field(
        default=5, ge=1, le=20, alias="INVITATION_MAX_VERIFICATION_ATTEMPTS"
    )
    invitation_delivery_provider: (
        Literal["local_dev_mailbox", "email", "unconfigured"] | None
    ) = Field(default=None, alias="INVITATION_DELIVERY_PROVIDER")
    invitation_allow_sms_channel: bool | None = Field(
        default=None, alias="INVITATION_ALLOW_SMS_CHANNEL"
    )
    invitation_require_verified_phone: bool | None = Field(
        default=None, alias="INVITATION_REQUIRE_VERIFIED_PHONE"
    )

    @property
    def effective_invitation_delivery_provider(
        self,
    ) -> Literal["local_dev_mailbox", "email", "unconfigured"]:
        """Default to isolated local dev mailbox in dev/test; require explicit config in prod."""
        if self.invitation_delivery_provider is not None:
            return self.invitation_delivery_provider
        if self.environment in ("development", "test"):
            return "local_dev_mailbox"
        return "unconfigured"

    @property
    def effective_invitation_allow_sms_channel(self) -> bool:
        """Allow SMS invitations in dev/test unless disabled; restrict to email in staging/prod."""
        if self.invitation_allow_sms_channel is not None:
            return bool(self.invitation_allow_sms_channel)
        return self.environment in ("development", "test")

    @property
    def effective_invitation_require_verified_phone(self) -> bool:
        """Require verified phone identity in staging/production when SMS channel is ever used."""
        if self.invitation_require_verified_phone is not None:
            return bool(self.invitation_require_verified_phone)
        return self.environment in ("staging", "production")

    # --- Longitudinal Analytics Heuristics (Non-Diagnostic) ---
    # Configurable mathematical screening parameters only; never clinical diagnostic thresholds.
    analytics_consecutive_change_threshold: Decimal = Field(
        default=Decimal("0.25"),
        ge=Decimal("0.01"),
        le=Decimal("10.00"),
        alias="ANALYTICS_CONSECUTIVE_CHANGE_THRESHOLD",
    )
    analytics_sparse_gap_days: int = Field(
        default=365,
        ge=1,
        le=3650,
        alias="ANALYTICS_SPARSE_GAP_DAYS",
    )

    # --- AI-Assisted Laboratory Report Intelligence (Milestone 05C) ---
    ai_provider: Literal["disabled", "local_grounded", "gemini", "openai"] | None = Field(
        default=None, alias="AI_PROVIDER"
    )
    ai_api_key: str | None = Field(default=None, alias="AI_API_KEY")
    ai_model: str = Field(
        default="local-grounded-v1", min_length=1, max_length=120, alias="AI_MODEL"
    )
    ai_request_timeout_seconds: float = Field(
        default=15.0, ge=1.0, le=60.0, alias="AI_REQUEST_TIMEOUT_SECONDS"
    )
    ai_max_retries: int = Field(default=2, ge=0, le=5, alias="AI_MAX_RETRIES")
    ai_summary_retention_days: int = Field(
        default=90, ge=1, le=3650, alias="AI_SUMMARY_RETENTION_DAYS"
    )

    # --- External Healthcare Integrations & SMART on FHIR (Milestone 06C) ---
    integration_secret_encryption_key_id: str = Field(
        default="k1",
        min_length=1,
        max_length=32,
        alias="INTEGRATION_SECRET_ENCRYPTION_KEY_ID",
    )
    integration_secret_encryption_key: str = Field(
        default="dev-only-integration-secret-key-change-me-32",
        alias="INTEGRATION_SECRET_ENCRYPTION_KEY",
    )
    integration_previous_encryption_keys: Annotated[dict[str, str], NoDecode] = Field(
        default_factory=dict,
        alias="INTEGRATION_PREVIOUS_ENCRYPTION_KEYS",
    )
    integration_capability_cache_ttl_seconds: int = Field(
        default=3600, ge=60, le=86400, alias="INTEGRATION_CAPABILITY_CACHE_TTL_SECONDS"
    )
    integration_request_timeout_seconds: float = Field(
        default=10.0, ge=1.0, le=60.0, alias="INTEGRATION_REQUEST_TIMEOUT_SECONDS"
    )
    integration_allow_sandbox_urls: bool | None = Field(
        default=None, alias="INTEGRATION_ALLOW_SANDBOX_URLS"
    )
    integration_sandbox_allowed_origins: str = Field(
        default=(
            "http://127.0.0.1:8090,http://localhost:8090,"
            "http://127.0.0.1:8095,http://localhost:8095,"
            "http://hapi-fhir:8080,http://smart-sandbox:8095"
        ),
        alias="INTEGRATION_SANDBOX_ALLOWED_ORIGINS",
    )
    integration_allowed_redirect_uris: str = Field(
        default=(
            "http://localhost:3000/integrations/callback,"
            "http://127.0.0.1:3000/integrations/callback"
        ),
        alias="INTEGRATION_ALLOWED_REDIRECT_URIS",
    )
    integration_max_retries: int = Field(
        default=3, ge=0, le=5, alias="INTEGRATION_MAX_RETRIES"
    )
    inbound_quarantine_encryption_key_id: str = Field(
        default="qk1",
        min_length=1,
        max_length=32,
        alias="INBOUND_QUARANTINE_ENCRYPTION_KEY_ID",
    )
    inbound_quarantine_encryption_key: str | None = Field(
        default=None, alias="INBOUND_QUARANTINE_ENCRYPTION_KEY"
    )
    inbound_quarantine_previous_encryption_keys: Annotated[dict[str, str], NoDecode] = Field(
        default_factory=dict,
        alias="INBOUND_QUARANTINE_PREVIOUS_ENCRYPTION_KEYS",
    )
    inbound_fhir_max_payload_bytes: int = Field(
        default=1_048_576,
        ge=4096,
        le=10_485_760,
        alias="INBOUND_FHIR_MAX_PAYLOAD_BYTES",
    )
    inbound_fhir_quarantine_retention_days: int = Field(
        default=30, ge=1, le=365, alias="INBOUND_FHIR_QUARANTINE_RETENTION_DAYS"
    )
    inbound_fhir_max_retries: int = Field(
        default=3, ge=0, le=5, alias="INBOUND_FHIR_MAX_RETRIES"
    )
    inbound_fhir_timestamp_skew_seconds: int = Field(
        default=300, ge=30, le=900, alias="INBOUND_FHIR_TIMESTAMP_SKEW_SECONDS"
    )

    @property
    def effective_inbound_quarantine_encryption_key(self) -> str:
        """Return dedicated quarantine payload encryption key, or fall back to integration key."""
        if (
            self.inbound_quarantine_encryption_key
            and self.inbound_quarantine_encryption_key.strip()
        ):
            return self.inbound_quarantine_encryption_key.strip()
        return self.integration_secret_encryption_key

    @property
    def effective_inbound_quarantine_encryption_key_id(self) -> str:
        if (
            self.inbound_quarantine_encryption_key
            and self.inbound_quarantine_encryption_key.strip()
        ):
            return self.inbound_quarantine_encryption_key_id
        return self.integration_secret_encryption_key_id

    @property
    def effective_inbound_quarantine_previous_keys(self) -> dict[str, str]:
        if (
            self.inbound_quarantine_encryption_key
            and self.inbound_quarantine_encryption_key.strip()
        ):
            return self.inbound_quarantine_previous_encryption_keys
        return self.integration_previous_encryption_keys

    @property
    def effective_integration_allow_sandbox_urls(self) -> bool:
        """Allow isolated dev/test sandbox HTTP origins strictly outside staging/production."""
        if self.environment in ("production", "staging"):
            return False
        if self.integration_allow_sandbox_urls is not None:
            return self.integration_allow_sandbox_urls
        return True

    @property
    def effective_ai_provider(
        self,
    ) -> Literal["disabled", "local_grounded", "gemini", "openai"]:
        """Use non-external local_grounded in dev/test; require explicit config in staging/prod."""
        if self.ai_provider is not None:
            return self.ai_provider
        if self.environment in ("development", "test"):
            return "local_grounded"
        return "disabled"

    @property
    def cookie_secure_effective(self) -> bool:
        """Use Secure cookies by default in staging/production while permitting HTTP localhost."""
        if self.auth_cookie_secure is not None:
            return self.auth_cookie_secure
        return self.environment in ("production", "staging")

    @model_validator(mode="after")
    def validate_production_auth_secret(self) -> "Settings":
        """Reject unsafe secrets, storage, malware, CORS, TLS, and broker settings."""
        if self.auth_cookie_samesite == "none" and not self.cookie_secure_effective:
            raise ValueError("AUTH_COOKIE_SAMESITE='none' requires AUTH_COOKIE_SECURE=true.")
        if self.environment in ("production", "staging"):
            secret = self.auth_jwt_secret.strip()
            if (
                len(secret) < 32
                or secret.startswith("change_me")
                or secret == "dev-only-insecure-change-me-32-chars-minimum"
            ):
                raise ValueError(
                    "AUTH_JWT_SECRET must be at least 32 characters and non-placeholder "
                    "in staging/production."
                )
            if "*" in self.cors_origins:
                raise ValueError("Wildcard CORS origins are disallowed in staging/production.")
            if self.effective_invitation_delivery_provider == "local_dev_mailbox":
                raise ValueError(
                    "local_dev_mailbox invitation delivery is prohibited in staging/production."
                )
            if (
                self.effective_document_storage_backend == "local_filesystem"
                and self.document_storage_dir.startswith("/tmp")
            ):
                raise ValueError(
                    "Ephemeral /tmp document storage is prohibited in staging/production."
                )
            if self.effective_ocr_processing_backend == "local_thread_pool":
                raise ValueError(
                    "local_thread_pool OCR processing is prohibited in staging/production; "
                    "configure celery_redis."
                )
            if self.effective_ocr_processing_backend == "celery_redis":
                broker = self.celery_broker_url.strip()
                if not (broker.startswith("redis://") or broker.startswith("rediss://")):
                    raise ValueError(
                        "CELERY_BROKER_URL must use redis:// or rediss:// in staging/production."
                    )
            if self.effective_rate_limit_backend == "local_memory":
                raise ValueError(
                    "local_memory rate limiting is prohibited in staging/production; "
                    "configure redis."
                )
            if self.effective_rate_limit_backend == "redis":
                rl_url = self.effective_rate_limit_redis_url
                if not (rl_url.startswith("redis://") or rl_url.startswith("rediss://")):
                    raise ValueError(
                        "RATE_LIMIT_REDIS_URL must use redis:// or rediss://."
                    )
            if self.effective_malware_scanner_backend == "disabled_dev":
                raise ValueError(
                    "disabled_dev malware scanning is prohibited in staging/production."
                )
            if self.malware_scanner_fail_open:
                raise ValueError(
                    "MALWARE_SCANNER_FAIL_OPEN=true is prohibited in staging/production."
                )
            if self.effective_rate_limit_fail_open:
                raise ValueError(
                    "RATE_LIMIT_REDIS_FAIL_OPEN=true is prohibited in staging/production."
                )
            if self.celery_task_always_eager:
                raise ValueError(
                    "CELERY_TASK_ALWAYS_EAGER=true is prohibited in staging/production."
                )
            if (
                self.effective_document_storage_backend == "s3_compatible"
                and self.document_storage_sse_algorithm == "none"
            ):
                raise ValueError(
                    "Unencrypted S3 storage (DOCUMENT_STORAGE_SSE_ALGORITHM='none') "
                    "is prohibited in staging/production."
                )
            if self.effective_email_provider == "local_dev_mailbox":
                raise ValueError(
                    "local_dev_mailbox transactional email delivery is prohibited in "
                    "staging/production."
                )
            int_secret = self.integration_secret_encryption_key.strip()
            if (
                "integration_secret_encryption_key" in self.model_fields_set
                and (
                    len(int_secret) < 32
                    or int_secret.startswith("change_me")
                    or int_secret == "dev-only-integration-secret-key-change-me-32"
                    or int_secret == self.auth_jwt_secret.strip()
                    or int_secret == self.auth_mfa_encryption_key.strip()
                )
            ):
                raise ValueError(
                    "INTEGRATION_SECRET_ENCRYPTION_KEY must be >= 32 characters, "
                    "non-placeholder, and distinct from JWT/MFA secrets in staging/production."
                )
            if self.integration_allow_sandbox_urls:
                raise ValueError(
                    "INTEGRATION_ALLOW_SANDBOX_URLS=true is prohibited in staging/production."
                )
            if self.invitation_allow_sms_channel is True:
                raise ValueError(
                    "INVITATION_ALLOW_SMS_CHANNEL=true is prohibited without a verified SMS "
                    "verification provider in staging/production."
                )
            q_secret = (self.inbound_quarantine_encryption_key or "").strip()
            if q_secret and (
                len(q_secret) < 32
                or q_secret.startswith("change_me")
                or q_secret == "dev-only-quarantine-encryption-key-change-me-32"
                or q_secret == self.auth_jwt_secret.strip()
                or q_secret == self.auth_mfa_encryption_key.strip()
                or q_secret == self.integration_secret_encryption_key.strip()
            ):
                raise ValueError(
                    "INBOUND_QUARANTINE_ENCRYPTION_KEY must be >= 32 characters, "
                    "non-placeholder, and distinct from JWT, MFA, and integration keys."
                )

        if self.environment == "production":
            # 1. Cookie & TLS/CORS policy
            if self.auth_cookie_secure is False:
                raise ValueError("AUTH_COOKIE_SECURE=false is prohibited in production.")
            if not self.cors_origins or any(
                not origin.lower().startswith("https://") for origin in self.cors_origins
            ):
                raise ValueError(
                    "CORS_ORIGINS must specify explicit https:// origins in production."
                )
            if not self.frontend_base_url.strip().lower().startswith("https://"):
                raise ValueError("FRONTEND_BASE_URL must use https:// in production.")
            redirects = [
                u.strip()
                for u in self.integration_allowed_redirect_uris.split(",")
                if u.strip()
            ]
            if any(not uri.lower().startswith("https://") for uri in redirects):
                raise ValueError(
                    "INTEGRATION_ALLOWED_REDIRECT_URIS must use https:// in production."
                )

            # 2. Required non-placeholder, distinct keys (JWT, MFA, Integration, Inbound)
            jwt_key = self.auth_jwt_secret.strip()
            mfa_key = self.auth_mfa_encryption_key.strip()
            int_key = self.integration_secret_encryption_key.strip()
            inq_key = (self.inbound_quarantine_encryption_key or "").strip()
            for field_label, val in (
                ("AUTH_JWT_SECRET", jwt_key),
                ("AUTH_MFA_ENCRYPTION_KEY", mfa_key),
                ("INTEGRATION_SECRET_ENCRYPTION_KEY", int_key),
                ("INBOUND_QUARANTINE_ENCRYPTION_KEY", inq_key),
            ):
                if _is_weak_or_placeholder_secret(val):
                    raise ValueError(
                        f"{field_label} must be explicitly configured (>= 32 high-entropy chars, "
                        "non-placeholder) in production."
                    )
            if len({jwt_key, mfa_key, int_key, inq_key}) != 4:
                raise ValueError(
                    "AUTH_JWT_SECRET, AUTH_MFA_ENCRYPTION_KEY, "
                    "INTEGRATION_SECRET_ENCRYPTION_KEY, and INBOUND_QUARANTINE_ENCRYPTION_KEY "
                    "must all be mutually distinct in production."
                )
            for rot_label, prev_map, active_val in (
                (
                    "AUTH_MFA_PREVIOUS_ENCRYPTION_KEYS",
                    self.auth_mfa_previous_encryption_keys,
                    mfa_key,
                ),
                (
                    "INTEGRATION_PREVIOUS_ENCRYPTION_KEYS",
                    self.integration_previous_encryption_keys,
                    int_key,
                ),
                (
                    "INBOUND_QUARANTINE_PREVIOUS_ENCRYPTION_KEYS",
                    self.inbound_quarantine_previous_encryption_keys,
                    inq_key,
                ),
            ):
                for prev_secret in prev_map.values():
                    if _is_weak_or_placeholder_secret(prev_secret) or prev_secret == active_val:
                        raise ValueError(
                            f"{rot_label} entries must be non-placeholder, >= 32 chars, "
                            "and distinct from the active key."
                        )

            # 3. Database security & TLS policy
            db_parsed = urlsplit(self.database_url.strip())
            if not db_parsed.scheme.startswith("postgresql"):
                raise ValueError("Production DATABASE_URL must use PostgreSQL.")
            db_pw = (db_parsed.password or "").strip().lower()
            if db_pw in _PLACEHOLDER_PASSWORDS or db_pw.startswith("change_me"):
                raise ValueError(
                    "Production DATABASE_URL must use a non-placeholder database password."
                )
            db_host = (db_parsed.hostname or "").lower()
            if not self.db_allow_insecure_transport:
                if db_host in {"localhost", "127.0.0.1", "::1"}:
                    raise ValueError(
                        "Production DATABASE_URL must not target localhost unless "
                        "DB_ALLOW_INSECURE_TRANSPORT=true."
                    )
                qs = parse_qs(db_parsed.query)
                sslmode = (qs.get("sslmode", [""])[0] or "").lower()
                if sslmode not in {"require", "verify-ca", "verify-full"}:
                    raise ValueError(
                        "Production DATABASE_URL requires sslmode=require|verify-ca|verify-full "
                        "unless DB_ALLOW_INSECURE_TRANSPORT=true."
                    )

            # 4. Redis / Celery broker hardening
            if self.effective_ocr_processing_backend != "celery_redis":
                raise ValueError("Production requires OCR_PROCESSING_BACKEND=celery_redis.")
            if self.effective_rate_limit_backend != "redis":
                raise ValueError("Production requires RATE_LIMIT_BACKEND=redis.")
            for redis_label, r_url in (
                ("CELERY_BROKER_URL", self.celery_broker_url.strip()),
                ("RATE_LIMIT_REDIS_URL", self.effective_rate_limit_redis_url),
            ):
                if not _has_redis_password(r_url):
                    raise ValueError(
                        f"Production {redis_label} requires non-placeholder Redis authentication."
                    )
                if not self.redis_allow_insecure_transport and not r_url.startswith("rediss://"):
                    raise ValueError(
                        f"Production {redis_label} must use TLS (rediss://) unless "
                        "REDIS_ALLOW_INSECURE_TRANSPORT=true."
                    )

            # 5. Object storage hardening (prevent accidental local_filesystem or placeholders)
            if self.effective_document_storage_backend != "s3_compatible":
                raise ValueError(
                    "Production requires DOCUMENT_STORAGE_BACKEND=s3_compatible "
                    "(local_filesystem and s3_unconfigured are prohibited)."
                )
            if (
                self.document_storage_endpoint_url
                and self.document_storage_endpoint_url.strip()
                and not self.document_storage_endpoint_url.strip().lower().startswith("https://")
            ):
                raise ValueError(
                    "DOCUMENT_STORAGE_ENDPOINT_URL must use https:// in production."
                )
            if not self.document_storage_use_iam_role:
                acc = (self.document_storage_access_key_id or "").strip().lower()
                sec = (self.document_storage_secret_access_key or "").strip().lower()
                if acc in _PLACEHOLDER_PASSWORDS or sec in _PLACEHOLDER_PASSWORDS:
                    raise ValueError(
                        "Production S3 credentials must not use default/placeholder values."
                    )

            # 6. Malware scanning and email delivery must be configured
            if self.effective_malware_scanner_backend != "clamav":
                raise ValueError("Production requires MALWARE_SCANNER_BACKEND=clamav.")
            if self.effective_email_provider != "smtp" or not self.smtp_use_tls:
                raise ValueError(
                    "Production requires EMAIL_PROVIDER=smtp with SMTP_USE_TLS=true."
                )
            if self.effective_invitation_delivery_provider != "email":
                raise ValueError("Production requires INVITATION_DELIVERY_PROVIDER=email.")
        if self.effective_email_provider == "smtp" and not (
            self.smtp_host and self.smtp_host.strip()
        ):
            raise ValueError("SMTP_HOST is required when EMAIL_PROVIDER=smtp.")
        if self.effective_document_storage_backend == "s3_compatible":
            if not self.document_storage_bucket.strip():
                raise ValueError("DOCUMENT_STORAGE_BUCKET is required for s3_compatible storage.")
            if not self.document_storage_use_iam_role and not (
                self.document_storage_access_key_id
                and self.document_storage_access_key_id.strip()
                and self.document_storage_secret_access_key
                and self.document_storage_secret_access_key.strip()
            ):
                raise ValueError(
                    "S3 storage requires DOCUMENT_STORAGE_ACCESS_KEY_ID and "
                    "DOCUMENT_STORAGE_SECRET_ACCESS_KEY unless DOCUMENT_STORAGE_USE_IAM_ROLE=true."
                )
            if self.document_storage_require_kms and (
                self.document_storage_sse_algorithm != "aws:kms"
                or not (
                    self.document_storage_kms_key_id
                    and self.document_storage_kms_key_id.strip()
                )
            ):
                raise ValueError(
                    "DOCUMENT_STORAGE_REQUIRE_KMS=true requires aws:kms and "
                    "DOCUMENT_STORAGE_KMS_KEY_ID."
                )
        if self.effective_malware_scanner_backend == "clamav" and not (
            (self.malware_scanner_host and self.malware_scanner_host.strip())
            or (self.malware_scanner_socket_path and self.malware_scanner_socket_path.strip())
        ):
            raise ValueError(
                "ClamAV malware scanner requires MALWARE_SCANNER_HOST "
                "or MALWARE_SCANNER_SOCKET_PATH."
            )
        if self.celery_task_time_limit_seconds <= self.celery_task_soft_time_limit_seconds:
            raise ValueError(
                "CELERY_TASK_TIME_LIMIT_SECONDS must exceed CELERY_TASK_SOFT_TIME_LIMIT_SECONDS."
            )
        if self.secrets_provider == "aws_secrets_manager" and not (
            self.aws_secrets_manager_secret_id and self.aws_secrets_manager_secret_id.strip()
        ):
            raise ValueError(
                "AWS_SECRETS_MANAGER_SECRET_ID is required when "
                "SECRETS_PROVIDER=aws_secrets_manager."
            )
        return self

    @field_validator(
        "auth_mfa_previous_encryption_keys",
        "integration_previous_encryption_keys",
        "inbound_quarantine_previous_encryption_keys",
        mode="before",
    )
    @classmethod
    def parse_previous_mfa_keys(cls, value: object) -> dict[str, str]:
        """Parse comma-separated `key_id=secret` pairs or JSON object for key rotation."""
        if value is None or value == "":
            return {}
        if isinstance(value, dict):
            return {str(k).strip(): str(v).strip() for k, v in value.items() if str(k).strip()}
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("{"):
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    return {
                        str(k).strip(): str(v).strip()
                        for k, v in parsed.items()
                        if str(k).strip()
                    }
            result: dict[str, str] = {}
            for item in stripped.split(","):
                if "=" in item:
                    k, v = item.split("=", 1)
                    if k.strip() and v.strip():
                        result[k.strip()] = v.strip()
            return result
        raise ValueError("AUTH_MFA_PREVIOUS_ENCRYPTION_KEYS must be a JSON object or key=val list.")

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: str | list[str]) -> list[str]:
        """Parse comma-separated CORS origins or JSON list."""
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("["):
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    return [str(origin).strip() for origin in parsed if str(origin).strip()]
            return [origin.strip() for origin in stripped.split(",") if origin.strip()]
        return value

    @field_validator("log_level")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        """Normalize log level name."""
        return value.upper()

    def safe_diagnostics_summary(self) -> dict[str, object]:
        """Return strictly non-secret configuration flags for startup/diagnostics logging."""
        return {
            "environment": self.environment,
            "version": self.app_version,
            "api_v1_prefix": self.api_v1_prefix,
            "secrets_provider": self.secrets_provider,
            "ocr_backend": self.effective_ocr_processing_backend,
            "rate_limit_backend": self.effective_rate_limit_backend,
            "storage_backend": self.effective_document_storage_backend,
            "malware_scanner_backend": self.effective_malware_scanner_backend,
            "email_provider": self.effective_email_provider,
            "cookie_secure": self.cookie_secure_effective,
            "retention_scheduler_enabled": self.maintenance_cleanup_enabled,
        }


def load_managed_secrets_if_configured() -> list[str]:
    """Load AWS Secrets Manager runtime bundle into env before constructing Settings."""
    provider = os.environ.get("SECRETS_PROVIDER", "env").strip().lower()
    if provider != "aws_secrets_manager":
        return []
    from app.core.secrets import apply_managed_secrets_to_env, fetch_aws_secrets_bundle

    secret_id = os.environ.get("AWS_SECRETS_MANAGER_SECRET_ID", "")
    region = os.environ.get("AWS_SECRETS_MANAGER_REGION", "ap-south-1")
    bundle = fetch_aws_secrets_bundle(secret_id=secret_id, region_name=region)
    return apply_managed_secrets_to_env(bundle, overwrite=False)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    load_managed_secrets_if_configured()
    return Settings()
