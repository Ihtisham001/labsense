"""Application settings loaded from environment variables."""

import json
from decimal import Decimal
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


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

    # --- Rate Limiting ---
    rate_limit_enabled: bool = Field(default=True, alias="RATE_LIMIT_ENABLED")
    trust_proxy_headers: bool = Field(default=False, alias="TRUST_PROXY_HEADERS")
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
    auth_rate_limit_refresh_max: int = Field(
        default=30, ge=1, le=10000, alias="AUTH_RATE_LIMIT_REFRESH_MAX"
    )
    auth_rate_limit_refresh_window_seconds: int = Field(
        default=60, ge=1, le=86400, alias="AUTH_RATE_LIMIT_REFRESH_WINDOW_SECONDS"
    )

    # --- Medical Document Storage ---
    document_storage_backend: Literal["local_filesystem", "s3_unconfigured"] | None = Field(
        default=None, alias="DOCUMENT_STORAGE_BACKEND"
    )
    document_storage_dir: str = Field(
        default="/tmp/labsense-private-documents",
        alias="DOCUMENT_STORAGE_DIR",
    )
    document_storage_bucket: str = Field(
        default="labsense-private-dev",
        alias="DOCUMENT_STORAGE_BUCKET",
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
    ) -> Literal["local_filesystem", "s3_unconfigured"]:
        """Default to local private filesystem in dev/test; require explicit S3 config in prod."""
        if self.document_storage_backend is not None:
            return self.document_storage_backend
        if self.environment in ("development", "test"):
            return "local_filesystem"
        return "s3_unconfigured"

    # --- OCR Extraction & Asynchronous Processing ---
    ocr_processing_backend: Literal["local_thread_pool", "celery_unconfigured"] | None = Field(
        default=None, alias="OCR_PROCESSING_BACKEND"
    )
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

    @property
    def effective_ocr_processing_backend(
        self,
    ) -> Literal["local_thread_pool", "celery_unconfigured"]:
        """Use bounded local thread-pool workers in dev/test; require Celery/Redis in prod."""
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
    invitation_delivery_provider: Literal["local_dev_mailbox", "unconfigured"] | None = Field(
        default=None, alias="INVITATION_DELIVERY_PROVIDER"
    )

    @property
    def effective_invitation_delivery_provider(
        self,
    ) -> Literal["local_dev_mailbox", "unconfigured"]:
        """Default to isolated local dev mailbox in dev/test; require explicit config in prod."""
        if self.invitation_delivery_provider is not None:
            return self.invitation_delivery_provider
        if self.environment in ("development", "test"):
            return "local_dev_mailbox"
        return "unconfigured"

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

    @property
    def cookie_secure_effective(self) -> bool:
        """Use Secure cookies by default in staging/production while permitting HTTP localhost."""
        if self.auth_cookie_secure is not None:
            return self.auth_cookie_secure
        return self.environment in ("production", "staging")

    @model_validator(mode="after")
    def validate_production_auth_secret(self) -> "Settings":
        """Reject unsafe JWT secrets, wildcard CORS, or insecure SameSite=None settings."""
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
        return self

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


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
