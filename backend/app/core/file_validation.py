"""Strict medical document upload validation, magic-byte inspection, and filename hygiene.

Security Limitations:
- Magic-byte and MIME inspection verify structural headers only and are NOT malware scanning.
- Validation does not guarantee an uploaded PDF, JPEG, or PNG is harmless or exploit-free.
- All uploaded files remain untrusted input; production deployments must run asynchronous
  antivirus/malware scanning before clinical exposure and render previews in sandboxed contexts.
"""

import hashlib
import os
import re
from dataclasses import dataclass

from fastapi import status

from app.core.exceptions import AppError

ALLOWED_MIME_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "application/pdf": (".pdf",),
    "image/jpeg": (".jpg", ".jpeg"),
    "image/png": (".png",),
}

MIME_CANONICAL_ALIASES: dict[str, str] = {
    "application/pdf": "application/pdf",
    "image/jpeg": "image/jpeg",
    "image/jpg": "image/jpeg",
    "image/pjpeg": "image/jpeg",
    "image/png": "image/png",
}

CANONICAL_EXTENSION_BY_MIME: dict[str, str] = {
    "application/pdf": ".pdf",
    "image/jpeg": ".jpg",
    "image/png": ".png",
}

# Known dangerous or mismatched binary/script prefixes rejected fail-closed.
_DANGEROUS_PREFIXES: tuple[bytes, ...] = (
    b"MZ",  # Windows PE/EXE/DLL
    b"\x7fELF",  # Linux ELF binary
    b"#!",  # Shell/script shebang
    b"\xca\xfe\xba\xbe",  # Mach-O / Java class
    b"\xfe\xed\xfa\xce",  # Mach-O 32-bit
    b"\xfe\xed\xfa\xcf",  # Mach-O 64-bit
    b"\xcf\xfa\xed\xfe",  # Mach-O little-endian 64-bit
    b"PK\x03\x04",  # ZIP / JAR / Office archive
    b"Rar!",  # RAR archive
    b"\x1f\x8b",  # GZIP
    b"<?php",
    b"<?xml",
    b"<svg",
    b"<html",
    b"<!doctype html",
    b"<script",
)

_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._ -]+")


@dataclass(frozen=True)
class ValidatedUpload:
    """Validated file metadata and digest prior to object persistence."""

    original_filename: str
    canonical_mime_type: str
    canonical_extension: str
    file_size_bytes: int
    sha256_checksum: str


def sanitize_original_filename(raw_filename: str | None) -> tuple[str, str]:
    """Strip paths/control characters and extract a safe filename and lowercase extension."""
    if not raw_filename or "\x00" in raw_filename:
        raise AppError(
            "A valid filename is required for document upload.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_filename",
        )

    # Reject explicit traversal markers even when embedded inside paths.
    normalized_raw = raw_filename.replace("\\", "/")
    basename = normalized_raw.rsplit("/", 1)[-1].strip()
    basename = "".join(ch for ch in basename if ord(ch) >= 32 and ord(ch) != 127)
    basename = _FILENAME_SAFE_RE.sub("_", basename).strip(" .")

    if not basename or basename in {".", ".."}:
        raise AppError(
            "A valid filename is required for document upload.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_filename",
        )

    stem, ext = os.path.splitext(basename)
    ext_lower = ext.lower()
    if not stem or not ext_lower:
        raise AppError(
            "Uploaded files must include a valid file extension (.pdf, .jpg, .jpeg, .png).",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_filename_extension",
        )

    safe_stem = stem[:180].rstrip(" .")
    if not safe_stem:
        safe_stem = "document"
    sanitized = f"{safe_stem}{ext_lower}"
    return sanitized[:255], ext_lower


def detect_mime_from_magic_bytes(data: bytes) -> str:
    """Inspect leading bytes to verify true PDF, JPEG, or PNG format."""
    if not data:
        raise AppError(
            "Empty files cannot be uploaded.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="empty_file_rejected",
        )

    head_lower = data[:64].lstrip().lower()
    for prefix in _DANGEROUS_PREFIXES:
        if data.startswith(prefix) or head_lower.startswith(prefix.lower()):
            raise AppError(
                "Executable, archive, or markup files are not permitted.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="dangerous_file_rejected",
            )

    if data.startswith(b"%PDF-") and len(data) >= 8:
        return "application/pdf"

    if data.startswith(b"\xff\xd8\xff") and len(data) >= 4:
        return "image/jpeg"

    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24 and data[12:16] == b"IHDR":
        return "image/png"

    raise AppError(
        "Unsupported or unrecognized file signature. Only valid PDF, JPEG, and PNG files "
        "are permitted.",
        status_code=status.HTTP_400_BAD_REQUEST,
        error_code="unsupported_file_signature",
    )


def validate_medical_document_upload(
    *,
    raw_filename: str | None,
    declared_content_type: str | None,
    data: bytes,
    max_file_size_bytes: int,
) -> ValidatedUpload:
    """Enforce size limits, filename safety, magic-byte inspection, and MIME/extension match."""
    if not data:
        raise AppError(
            "Empty files cannot be uploaded.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="empty_file_rejected",
        )

    if len(data) > max_file_size_bytes:
        raise AppError(
            f"Uploaded file exceeds the maximum allowed size of {max_file_size_bytes} bytes.",
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            error_code="file_too_large",
        )

    sanitized_filename, ext_lower = sanitize_original_filename(raw_filename)
    detected_mime = detect_mime_from_magic_bytes(data)

    allowed_extensions = ALLOWED_MIME_EXTENSIONS[detected_mime]
    if ext_lower not in allowed_extensions:
        raise AppError(
            "File extension does not match the detected file content.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="file_extension_mismatch",
        )

    if declared_content_type:
        base_declared = declared_content_type.split(";", 1)[0].strip().lower()
        if base_declared and base_declared != "application/octet-stream":
            normalized_declared = MIME_CANONICAL_ALIASES.get(base_declared)
            if normalized_declared is None:
                raise AppError(
                    "Unsupported Content-Type. Only PDF, JPEG, and PNG documents are allowed.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                    error_code="unsupported_content_type",
                )
            if normalized_declared != detected_mime:
                raise AppError(
                    "Declared Content-Type does not match the inspected file signature.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                    error_code="content_type_mismatch",
                )

    checksum = hashlib.sha256(data).hexdigest()
    return ValidatedUpload(
        original_filename=sanitized_filename,
        canonical_mime_type=detected_mime,
        canonical_extension=CANONICAL_EXTENSION_BY_MIME[detected_mime],
        file_size_bytes=len(data),
        sha256_checksum=checksum,
    )
