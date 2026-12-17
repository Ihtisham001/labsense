"""Strict HL7 FHIR R4 inbound payload validation & malicious content guard."""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass
from typing import Any

from fastapi import status

from app.core.exceptions import AppError
from app.core.file_validation import (
    _DANGEROUS_PREFIXES,
    MIME_CANONICAL_ALIASES,
    detect_mime_from_magic_bytes,
)
from app.fhir.constants import FHIR_ID_PATTERN
from app.fhir.validator import FhirValidationReport, validate_fhir_payload

ALLOWED_INBOUND_RESOURCE_TYPES: frozenset[str] = frozenset(
    {
        "Patient",
        "Observation",
        "DiagnosticReport",
        "DocumentReference",
        "Organization",
        "Practitioner",
    }
)
ALLOWED_INBOUND_BUNDLE_TYPES: frozenset[str] = frozenset({"collection", "transaction"})
ALLOWED_ATTACHMENT_MIME_TYPES: frozenset[str] = frozenset(
    {
        "application/pdf",
        "text/plain",
        "application/fhir+json",
        "application/json",
        "image/png",
        "image/jpeg",
    }
)
_BLOCKED_ATTACHMENT_MIME_TYPES: frozenset[str] = frozenset(
    {
        "text/html",
        "application/xhtml+xml",
        "application/javascript",
        "text/javascript",
        "image/svg+xml",
    }
)
_MALICIOUS_PATTERNS = (
    re.compile(r"<\s*script\b", re.IGNORECASE),
    re.compile(r"javascript\s*:", re.IGNORECASE),
    re.compile(r"vbscript\s*:", re.IGNORECASE),
    re.compile(r"\bon(?:error|load|click|mouseover|focus)\s*=", re.IGNORECASE),
    re.compile(r"<\s*(?:iframe|object|embed|svg)\b", re.IGNORECASE),
)
_MAX_JSON_DEPTH = 24
_REFERENCE_UNSAFE_RE = re.compile(r"(?:\.\.|[?\\<>]|\s)")
_URL_ALLOWED_SCHEME_RE = re.compile(r"^https://", re.IGNORECASE)


@dataclass(frozen=True)
class InboundValidationOutcome:
    """Validated parsed FHIR R4 payload plus structural/resource summary."""

    parsed_payload: dict[str, Any]
    root_resource_type: str
    bundle_type: str | None
    resources: list[dict[str, Any]]
    validation_report: FhirValidationReport


def validate_inbound_attachment_bytes(
    *,
    decoded: bytes,
    declared_mime: str | None,
) -> None:
    """Validate decoded attachment bytes against dangerous prefixes, magic bytes, and scripts."""
    if not decoded:
        raise AppError(
            "Inbound attachment data cannot be empty.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="inbound_invalid_attachment",
        )
    head_lower = decoded[:64].lstrip().lower()
    for prefix in _DANGEROUS_PREFIXES:
        if decoded.startswith(prefix) or head_lower.startswith(prefix.lower()):
            raise AppError(
                "Inbound attachment contains disallowed executable, archive, or markup content.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="dangerous_file_rejected",
            )
    norm_mime = declared_mime.split(";", 1)[0].strip().lower() if declared_mime else ""
    if norm_mime in MIME_CANONICAL_ALIASES:
        detected = detect_mime_from_magic_bytes(decoded)
        if detected != MIME_CANONICAL_ALIASES[norm_mime]:
            raise AppError(
                "Attachment contentType does not match inspected file magic bytes.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="content_type_mismatch",
            )
    elif norm_mime in {"text/plain", "application/json", "application/fhir+json"}:
        try:
            text = decoded.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AppError(
                "Text/JSON inbound attachment must be valid UTF-8.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="inbound_invalid_attachment",
            ) from exc
        for pat in _MALICIOUS_PATTERNS:
            if pat.search(text):
                raise AppError(
                    "Inbound attachment contains disallowed active HTML or script content.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                    error_code="inbound_malicious_content",
                )
        if norm_mime in {"application/json", "application/fhir+json"}:
            try:
                json.loads(text, parse_constant=_reject_nonstandard_constant)
            except (ValueError, RecursionError) as exc:
                raise AppError(
                    "JSON inbound attachment is not well-formed JSON.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                    error_code="inbound_invalid_attachment",
                ) from exc


def _check_depth_and_malicious_strings(
    obj: Any, *, depth: int = 0, max_bytes: int = 1_048_576
) -> None:
    if depth > _MAX_JSON_DEPTH:
        raise AppError(
            "Inbound FHIR JSON exceeds maximum allowed nesting depth.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="inbound_json_too_deep",
        )
    if isinstance(obj, dict):
        # Guard FHIR reference strings against path traversal / query injection.
        ref_val = obj.get("reference")
        if isinstance(ref_val, str) and ref_val.strip():
            stripped_ref = ref_val.strip()
            if _REFERENCE_UNSAFE_RE.search(stripped_ref):
                raise AppError(
                    "Inbound FHIR reference contains unsafe path or query characters.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                    error_code="inbound_unsafe_reference",
                )
        # Guard attachments against executable MIME types, malformed base64, and unsafe URLs.
        if "contentType" in obj or "data" in obj or ("url" in obj and "title" in obj):
            if "contentType" in obj and isinstance(obj.get("contentType"), str):
                mime = obj["contentType"].split(";", 1)[0].strip().lower()
                if mime in _BLOCKED_ATTACHMENT_MIME_TYPES or (
                    mime and mime not in ALLOWED_ATTACHMENT_MIME_TYPES
                ):
                    raise AppError(
                        f"Disallowed attachment MIME type '{mime}'.",
                        status_code=status.HTTP_400_BAD_REQUEST,
                        error_code="inbound_malicious_content",
                    )
            if "url" in obj and isinstance(obj.get("url"), str):
                att_url = obj["url"].strip()
                if att_url and ("contentType" in obj or "data" in obj or "title" in obj):
                    raise AppError(
                        "External attachment URLs are unsupported in inbound quarantine; "
                        "submit inline base64 attachment.data instead.",
                        status_code=status.HTTP_400_BAD_REQUEST,
                        error_code="inbound_external_attachment_url_unsupported",
                    )
                if att_url and not _URL_ALLOWED_SCHEME_RE.match(att_url):
                    raise AppError(
                        "Inbound URI must use HTTPS (no active/local URI schemes).",
                        status_code=status.HTTP_400_BAD_REQUEST,
                        error_code="inbound_malicious_content",
                    )
            if "data" in obj and isinstance(obj.get("data"), str):
                raw_b64 = obj["data"].strip()
                if len(raw_b64) > (max_bytes * 2):
                    raise AppError(
                        "Inbound attachment data exceeds maximum permitted size.",
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        error_code="inbound_payload_too_large",
                    )
                try:
                    decoded = base64.b64decode(raw_b64, validate=True)
                except (binascii.Error, ValueError) as exc:
                    raise AppError(
                        "Inbound attachment contains malformed base64 data.",
                        status_code=status.HTTP_400_BAD_REQUEST,
                        error_code="inbound_invalid_attachment",
                    ) from exc
                if len(decoded) > max_bytes:
                    raise AppError(
                        "Decoded inbound attachment exceeds maximum allowed bytes.",
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        error_code="inbound_payload_too_large",
                    )
                ct = obj.get("contentType") if isinstance(obj.get("contentType"), str) else None
                validate_inbound_attachment_bytes(decoded=decoded, declared_mime=ct)
        for v in obj.values():
            _check_depth_and_malicious_strings(v, depth=depth + 1, max_bytes=max_bytes)
    elif isinstance(obj, list):
        for item in obj:
            _check_depth_and_malicious_strings(item, depth=depth + 1, max_bytes=max_bytes)
    elif isinstance(obj, str):
        for pat in _MALICIOUS_PATTERNS:
            if pat.search(obj):
                raise AppError(
                    "Inbound FHIR payload contains disallowed active HTML or script content.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                    error_code="inbound_malicious_content",
                )


def _reject_nonstandard_constant(val: str) -> Any:
    raise ValueError(f"Unsupported non-standard JSON numeric constant: {val}")


def parse_and_validate_inbound_fhir(
    raw_bytes: bytes,
    *,
    max_bytes: int,
) -> InboundValidationOutcome:
    """Parse raw UTF-8 FHIR JSON, enforce safety & R4 invariants, and extract resources."""
    if not raw_bytes or not raw_bytes.strip():
        raise AppError(
            "Inbound FHIR payload cannot be empty.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="inbound_empty_payload",
        )
    if len(raw_bytes) > max_bytes:
        raise AppError(
            f"Inbound FHIR payload exceeds maximum allowed size ({max_bytes} bytes).",
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            error_code="inbound_payload_too_large",
        )

    try:
        decoded = raw_bytes.decode("utf-8")
        parsed = json.loads(decoded, parse_constant=_reject_nonstandard_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise AppError(
            "Inbound FHIR body is not valid UTF-8 JSON.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="inbound_invalid_json",
        ) from exc

    if not isinstance(parsed, dict):
        raise AppError(
            "Inbound FHIR root payload must be a JSON object.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="inbound_invalid_json",
        )

    _check_depth_and_malicious_strings(parsed, max_bytes=max_bytes)

    root_type = parsed.get("resourceType")
    if not isinstance(root_type, str) or not root_type.strip():
        raise AppError(
            "Inbound FHIR payload must declare a valid FHIR R4 'resourceType'.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="inbound_missing_resource_type",
        )

    raw_id = parsed.get("id")
    if raw_id is not None and (not isinstance(raw_id, str) or not FHIR_ID_PATTERN.match(raw_id)):
        raise AppError(
            "Inbound FHIR resource id must match [A-Za-z0-9\\-\\.]{1,64}.",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            error_code="inbound_invalid_resource_id",
        )

    bundle_type: str | None = None
    extracted_resources: list[dict[str, Any]] = []

    if root_type == "Bundle":
        raw_btype = parsed.get("type")
        if not isinstance(raw_btype, str) or raw_btype not in ALLOWED_INBOUND_BUNDLE_TYPES:
            raise AppError(
                "Inbound Bundle 'type' must be 'collection' or 'transaction'. FHIR 'document' "
                "Bundles require a Composition workflow and are unsupported in inbound quarantine.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="unsupported_inbound_bundle_type",
            )
        bundle_type = raw_btype
        entries = parsed.get("entry")
        if not isinstance(entries, list) or not entries:
            raise AppError(
                "Inbound FHIR Bundle must include at least one entry.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="inbound_empty_bundle",
            )
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("resource"), dict):
                raise AppError(
                    "Each inbound Bundle entry must contain an object 'resource'.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                    error_code="inbound_invalid_bundle_entry",
                )
            res = entry["resource"]
            res_type = res.get("resourceType")
            if not isinstance(res_type, str) or res_type not in ALLOWED_INBOUND_RESOURCE_TYPES:
                raise AppError(
                    f"Inbound FHIR resourceType '{res_type}' is not supported "
                    "for quarantine ingestion.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                    error_code="unsupported_inbound_fhir_resource",
                )
            extracted_resources.append(res)
    elif root_type in ALLOWED_INBOUND_RESOURCE_TYPES:
        extracted_resources.append(parsed)
    else:
        raise AppError(
            f"Inbound FHIR resourceType '{root_type}' is not supported for quarantine ingestion.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="unsupported_inbound_fhir_resource",
        )

    validation_report = validate_fhir_payload(parsed)
    if not validation_report.valid:
        raise AppError(
            f"Inbound FHIR R4 structural validation failed with "
            f"{validation_report.error_count} errors.",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            error_code="inbound_fhir_validation_failed",
        )

    return InboundValidationOutcome(
        parsed_payload=parsed,
        root_resource_type=root_type,
        bundle_type=bundle_type,
        resources=extracted_resources,
        validation_report=validation_report,
    )
