"""Structured JSON logging with request context and sensitive-field redaction."""

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

request_id_ctx: ContextVar[str | None] = ContextVar("request_id", default=None)

SENSITIVE_KEYS = frozenset(
    {
        "password",
        "password_hash",
        "token",
        "access_token",
        "refresh_token",
        "invitation_token",
        "verification_code",
        "raw_token",
        "csrf_token",
        "x-csrf-token",
        "authorization",
        "secret",
        "jwt_secret",
        "ssn",
        "aadhaar",
        "patient_name",
        "full_name",
        "dob",
        "date_of_birth",
        "mrn",
        "sex",
        "gender",
        "phone",
        "email",
        "address",
        "source_text",
        "extracted_text",
        "raw_text",
        "test_name",
        "test_name_original",
        "raw_parameter_name",
        "result_value",
        "result_value_original",
        "original_value_text",
        "original_numeric_value",
        "comparable_numeric_value",
        "reference_range_text",
        "notes",
        "summary_json",
        "ai_summary",
        "ai_api_key",
        "prompt",
        "raw_response",
        "educational_explanation",
        "overall_summary",
        "totp_secret",
        "mfa_secret",
        "mfa_secret_encrypted",
        "recovery_code",
        "recovery_codes",
        "mfa_challenge_token",
        "reset_token",
        "verification_token",
        "new_password",
        "current_password",
        "aws_secret_access_key",
        "document_storage_secret_access_key",
        "smtp_password",
        "client_secret",
        "encrypted_client_secret",
        "encrypted_access_token",
        "encrypted_refresh_token",
        "code_verifier",
        "encrypted_pkce_verifier",
        "authorization_code",
        "id_token",
        "fhir_payload",
        "inbound_signing_secret",
        "encrypted_inbound_signing_secret",
        "encrypted_resource_json",
        "raw_payload",
        "resource_json",
        "x-labsense-signature",
        "x-labsense-nonce",
    }
)


def _redact_mapping(data: dict[str, Any]) -> dict[str, Any]:
    """Redact potential PII/PHI or credential keys from structured log extras."""
    sanitized: dict[str, Any] = {}
    for key, val in data.items():
        if key.lower() in SENSITIVE_KEYS:
            sanitized[key] = "[REDACTED]"
        elif isinstance(val, dict):
            sanitized[key] = _redact_mapping(val)
        else:
            sanitized[key] = val
    return sanitized


class JsonFormatter(logging.Formatter):
    """Formats log records as single-line JSON for log aggregation."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        req_id = request_id_ctx.get()
        if req_id:
            payload["request_id"] = req_id

        extra = getattr(record, "extra_data", None)
        if isinstance(extra, dict):
            payload["context"] = _redact_mapping(extra)

        if record.exc_info and record.exc_info[0] is not None:
            payload["exception_type"] = record.exc_info[0].__name__

        return json.dumps(payload, default=str)


def configure_logging(log_level: str = "INFO") -> None:
    """Configure root logger and uvicorn loggers with structured JSON formatting."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(getattr(logging, log_level, logging.INFO))

    for logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lib_logger = logging.getLogger(logger_name)
        lib_logger.handlers.clear()
        lib_logger.addHandler(handler)
        lib_logger.propagate = False


def get_logger(name: str) -> logging.Logger:
    """Return a module-scoped logger."""
    return logging.getLogger(name)
