"""Private object-storage abstraction with local dev filesystem and S3 fail-closed stub."""

import hashlib
import os
import secrets
import uuid
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import status

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class StoredObject:
    """Internal storage descriptor persisted alongside metadata (never exposed publicly)."""

    storage_provider: str
    bucket: str
    object_key: str
    size_bytes: int
    sha256_checksum: str
    encryption_key_id: str | None = None


class DocumentStorageBackend(ABC):
    """Storage interface decoupling medical document persistence from PostgreSQL."""

    provider_name: str

    @abstractmethod
    def put_bytes(
        self,
        *,
        organization_id: uuid.UUID | None,
        patient_id: uuid.UUID,
        document_id: uuid.UUID,
        extension: str,
        data: bytes,
    ) -> StoredObject:
        """Persist raw verified document bytes under an opaque, randomized storage key."""

    @abstractmethod
    def open_stream(self, *, object_key: str, chunk_size: int = 65536) -> Iterator[bytes]:
        """Yield stored document bytes in chunks without caching publicly."""

    @abstractmethod
    def delete_object(self, *, object_key: str) -> None:
        """Delete an orphaned object during failed upload rollback."""

    @abstractmethod
    def mark_archived(self, *, object_key: str) -> None:
        """Apply non-destructive archival protection without deleting retained objects."""

    @abstractmethod
    def exists(self, *, object_key: str) -> bool:
        """Return whether an internal object key currently exists."""

    @abstractmethod
    def probe_health(self) -> tuple[bool, str]:
        """Return whether private storage is reachable/writable without exposing credentials."""


class LocalPrivateFilesystemStorage(DocumentStorageBackend):
    """Private local filesystem storage for development and test environments.

    Files are written outside web-accessible directories using randomized internal keys,
    strict path-traversal checks, and owner-only permissions (0700 dirs, 0600 files).
    """

    provider_name = "local_private_fs"

    def __init__(self, *, root_dir: str | Path, bucket: str) -> None:
        self.root_dir = Path(root_dir).resolve()
        self.bucket = bucket
        self.root_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.root_dir, 0o700)
        except PermissionError:
            pass

    @staticmethod
    def _redacted_key_ref(object_key: str) -> str:
        return hashlib.sha256(object_key.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _validate_object_key(object_key: str) -> str:
        """Prevent object-key path traversal, null-byte, or unscoped key manipulation."""
        if (
            not object_key
            or "\x00" in object_key
            or "\\" in object_key
            or object_key.startswith("/")
            or ".." in object_key.split("/")
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in object_key)
        ):
            raise AppError(
                "Invalid internal storage key.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="invalid_storage_key",
            )
        if not (
            object_key.startswith("org/")
            or object_key.startswith("reports/")
        ):
            raise AppError(
                "Unscoped object storage key is prohibited.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="invalid_storage_key",
            )
        return object_key

    def _resolve_safe_path(self, object_key: str) -> Path:
        if (
            not object_key
            or "\x00" in object_key
            or "\\" in object_key
            or object_key.startswith("/")
        ):
            raise AppError(
                "Invalid internal storage key.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="invalid_storage_key",
            )
        parts = [part for part in object_key.split("/") if part]
        if not parts or any(part in {".", ".."} for part in parts):
            raise AppError(
                "Invalid internal storage key.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="invalid_storage_key",
            )
        candidate = (self.root_dir / Path(*parts)).resolve()
        if not candidate.is_relative_to(self.root_dir) or candidate == self.root_dir:
            raise AppError(
                "Storage key escaped private storage boundary.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="storage_boundary_violation",
            )
        return candidate

    def put_bytes(
        self,
        *,
        organization_id: uuid.UUID | None,
        patient_id: uuid.UUID,
        document_id: uuid.UUID,
        extension: str,
        data: bytes,
    ) -> StoredObject:
        safe_ext = extension.lower() if extension.startswith(".") else f".{extension.lower()}"
        now = datetime.now(UTC)
        tenant_prefix = f"org_{organization_id}" if organization_id else "patient_owned"
        random_suffix = secrets.token_hex(16)
        object_key = (
            f"{tenant_prefix}/patient_{patient_id}/{now:%Y/%m}/"
            f"{document_id}_{random_suffix}{safe_ext}"
        )
        target_path = self._resolve_safe_path(object_key)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        for parent in (
            target_path.parent,
            target_path.parent.parent,
            target_path.parent.parent.parent,
        ):
            if parent.is_relative_to(self.root_dir) and parent != self.root_dir:
                try:
                    os.chmod(parent, 0o700)
                except PermissionError:
                    pass

        temp_path = target_path.with_name(f".tmp_{document_id}_{secrets.token_hex(8)}")
        try:
            fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, target_path)
            os.chmod(target_path, 0o600)
        except BaseException as exc:
            # Always clean up incomplete temp files on IO failure or task cancellation.
            if temp_path.exists():
                temp_path.unlink(missing_ok=True)
            logger.error(
                "Private document storage write aborted",
                extra={
                    "extra_data": {
                        "document_id": str(document_id),
                        "error_type": type(exc).__name__,
                    }
                },
            )
            raise

        checksum = hashlib.sha256(data).hexdigest()
        return StoredObject(
            storage_provider=self.provider_name,
            bucket=self.bucket,
            object_key=object_key,
            size_bytes=len(data),
            sha256_checksum=checksum,
        )

    def open_stream(self, *, object_key: str, chunk_size: int = 65536) -> Iterator[bytes]:
        target_path = self._resolve_safe_path(object_key)
        if not target_path.is_file():
            logger.error(
                "Stored document binary missing during retrieval",
                extra={
                    "extra_data": {
                        "storage_key_hash": self._redacted_key_ref(object_key),
                    }
                },
            )
            raise AppError(
                "Stored document content could not be located.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="document_blob_missing",
            )

        def _reader() -> Iterator[bytes]:
            with open(target_path, "rb") as handle:
                while True:
                    chunk = handle.read(chunk_size)
                    if not chunk:
                        break
                    yield chunk

        return _reader()

    def delete_object(self, *, object_key: str) -> None:
        target_path = self._resolve_safe_path(object_key)
        if target_path.is_file():
            target_path.unlink(missing_ok=True)

    def mark_archived(self, *, object_key: str) -> None:
        """Transition retained object permissions to read-only (0400) without deleting it."""
        target_path = self._resolve_safe_path(object_key)
        if not target_path.is_file():
            raise AppError(
                "Stored object could not be located during archival verification.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="document_blob_missing",
            )
        os.chmod(target_path, 0o400)

    def exists(self, *, object_key: str) -> bool:
        target_path = self._resolve_safe_path(object_key)
        return target_path.is_file()

    def probe_health(self) -> tuple[bool, str]:
        if self.root_dir.is_dir() and os.access(self.root_dir, os.R_OK | os.W_OK):
            return True, "local_filesystem_ready"
        return False, "local_filesystem_unavailable"


class S3CompatibleStorage(DocumentStorageBackend):
    """Private S3-compatible object storage with SSE-KMS/AES256 and opaque keys."""

    provider_name = "s3_compatible"

    def __init__(
        self,
        *,
        bucket: str,
        region: str = "ap-south-1",
        endpoint_url: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        use_iam_role: bool = False,
        sse_algorithm: str = "aws:kms",
        kms_key_id: str | None = None,
        require_kms: bool = False,
        force_path_style: bool = True,
        max_file_size_bytes: int | None = None,
        require_https: bool = False,
        client: Any | None = None,
    ) -> None:
        self.bucket = bucket.strip()
        self.region = region.strip()
        self.endpoint_url = endpoint_url.strip() if endpoint_url and endpoint_url.strip() else None
        self.sse_algorithm = sse_algorithm
        self.kms_key_id = kms_key_id.strip() if kms_key_id and kms_key_id.strip() else None
        self.require_kms = require_kms
        self.max_file_size_bytes = max_file_size_bytes

        if require_https and self.endpoint_url and not self.endpoint_url.lower().startswith("https://"):
            raise AppError(
                "S3 endpoint URL must use HTTPS in production.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_code="document_storage_insecure_endpoint",
            )

        if self.require_kms and (self.sse_algorithm != "aws:kms" or not self.kms_key_id):
            raise AppError(
                "S3 KMS encryption key configuration is incomplete.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_code="document_storage_unconfigured",
            )

        if client is not None:
            self.client = client
        else:
            kwargs: dict[str, Any] = {
                "service_name": "s3",
                "region_name": self.region,
                "config": BotoConfig(
                    signature_version="s3v4",
                    s3={"addressing_style": "path" if force_path_style else "auto"},
                    connect_timeout=5,
                    read_timeout=15,
                    retries={"max_attempts": 2, "mode": "standard"},
                ),
            }
            if self.endpoint_url:
                kwargs["endpoint_url"] = self.endpoint_url
            if not use_iam_role:
                kwargs["aws_access_key_id"] = access_key_id
                kwargs["aws_secret_access_key"] = secret_access_key
            self.client = boto3.client(**kwargs)

    @staticmethod
    def _redacted_key_ref(object_key: str) -> str:
        return hashlib.sha256(object_key.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _validate_object_key(object_key: str) -> str:
        """Prevent object-key path traversal, null-byte, or unscoped key manipulation."""
        if (
            not object_key
            or "\x00" in object_key
            or "\\" in object_key
            or object_key.startswith("/")
            or ".." in object_key.split("/")
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in object_key)
        ):
            raise AppError(
                "Invalid internal storage key.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="invalid_storage_key",
            )
        if not (
            object_key.startswith("org/")
            or object_key.startswith("reports/")
        ):
            raise AppError(
                "Unscoped object storage key is prohibited.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_code="invalid_storage_key",
            )
        return object_key

    @staticmethod
    def _build_opaque_object_key(
        *,
        organization_id: uuid.UUID | None,
        patient_id: uuid.UUID,
        document_id: uuid.UUID,
        extension: str,
    ) -> str:
        now = datetime.now(UTC)
        safe_ext = extension.lstrip(".").lower() or "bin"
        org_segment = str(organization_id) if organization_id else "patient-self"
        nonce = secrets.token_hex(12)
        return (
            f"org/{org_segment}/patient/{patient_id}/"
            f"{now:%Y/%m}/{document_id}_{nonce}.{safe_ext}"
        )

    def put_bytes(
        self,
        *,
        organization_id: uuid.UUID | None,
        patient_id: uuid.UUID,
        document_id: uuid.UUID,
        extension: str,
        data: bytes,
    ) -> StoredObject:
        if not data:
            raise AppError(
                "Document upload payload cannot be empty.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="empty_document_payload",
            )
        if self.max_file_size_bytes is not None and len(data) > self.max_file_size_bytes:
            raise AppError(
                "Document upload exceeds configured storage object size limit.",
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                error_code="document_storage_size_exceeded",
            )
        checksum = hashlib.sha256(data).hexdigest()
        object_key = self._build_opaque_object_key(
            organization_id=organization_id,
            patient_id=patient_id,
            document_id=document_id,
            extension=extension,
        )
        put_kwargs: dict[str, Any] = {
            "Bucket": self.bucket,
            "Key": object_key,
            "Body": data,
            "ContentLength": len(data),
            "ACL": "private",
            "Metadata": {"document_id": str(document_id), "sha256": checksum},
        }
        if self.sse_algorithm != "none":
            put_kwargs["ServerSideEncryption"] = self.sse_algorithm
        if self.sse_algorithm == "aws:kms" and self.kms_key_id:
            put_kwargs["SSEKMSKeyId"] = self.kms_key_id

        try:
            response = self.client.put_object(**put_kwargs)
        except (ClientError, BotoCoreError) as exc:
            logger.error(
                "S3 private document upload failed",
                extra={
                    "extra_data": {
                        "document_id": str(document_id),
                        "error_type": type(exc).__name__,
                    }
                },
            )
            raise AppError(
                "Unable to store medical document in private S3 object storage.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_code="document_storage_write_failed",
            ) from exc

        effective_key_id = (
            response.get("SSEKMSKeyId") if isinstance(response, dict) else None
        ) or self.kms_key_id
        return StoredObject(
            storage_provider=self.provider_name,
            bucket=self.bucket,
            object_key=object_key,
            size_bytes=len(data),
            sha256_checksum=checksum,
            encryption_key_id=effective_key_id,
        )

    def open_stream(self, *, object_key: str, chunk_size: int = 65536) -> Iterator[bytes]:
        validated_key = self._validate_object_key(object_key)
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=validated_key)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in {"NoSuchKey", "404", "NotFound"}:
                logger.error(
                    "Stored S3 document binary missing during retrieval",
                    extra={"extra_data": {"storage_key_hash": self._redacted_key_ref(object_key)}},
                )
                raise AppError(
                    "Stored document content could not be located.",
                    status_code=status.HTTP_404_NOT_FOUND,
                    error_code="document_blob_missing",
                ) from exc
            raise AppError(
                "Unable to read document from private S3 storage.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_code="document_storage_unavailable",
            ) from exc
        except BotoCoreError as exc:
            raise AppError(
                "Unable to read document from private S3 storage.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_code="document_storage_unavailable",
            ) from exc

        body = response["Body"]
        expected_sha256 = (
            (response.get("Metadata") or {}).get("sha256")
            if isinstance(response, dict)
            else None
        )

        def _reader() -> Iterator[bytes]:
            hasher = hashlib.sha256()
            try:
                for chunk in body.iter_chunks(chunk_size=chunk_size):
                    hasher.update(chunk)
                    yield chunk
                if expected_sha256 and hasher.hexdigest() != expected_sha256:
                    logger.error(
                        "S3 object SHA-256 integrity mismatch",
                        extra={
                            "extra_data": {
                                "storage_key_hash": self._redacted_key_ref(object_key)
                            }
                        },
                    )
                    raise AppError(
                        "Stored object integrity check failed.",
                        status_code=status.HTTP_502_BAD_GATEWAY,
                        error_code="document_integrity_mismatch",
                    )
            finally:
                close_fn = getattr(body, "close", None)
                if callable(close_fn):
                    close_fn()

        return _reader()

    def delete_object(self, *, object_key: str) -> None:
        validated_key = self._validate_object_key(object_key)
        try:
            self.client.delete_object(Bucket=self.bucket, Key=validated_key)
        except (ClientError, BotoCoreError) as exc:
            logger.error(
                "Failed to delete S3 object",
                extra={
                    "extra_data": {
                        "storage_key_hash": self._redacted_key_ref(object_key),
                        "error_type": type(exc).__name__,
                    }
                },
            )
            raise AppError(
                "Unable to delete object from private S3 storage.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_code="document_storage_unavailable",
            ) from exc

    def mark_archived(self, *, object_key: str) -> None:
        """Apply non-destructive archival tag on S3 object without deleting retained data."""
        validated_key = self._validate_object_key(object_key)
        if not self.exists(object_key=validated_key):
            raise AppError(
                "Stored object could not be located during archival verification.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="document_blob_missing",
            )
        try:
            self.client.put_object_tagging(
                Bucket=self.bucket,
                Key=validated_key,
                Tagging={
                    "TagSet": [
                        {"Key": "labsense_archived", "Value": "true"},
                        {"Key": "archived_at", "Value": datetime.now(UTC).strftime("%Y-%m-%d")},
                    ]
                },
            )
        except (ClientError, BotoCoreError) as exc:
            logger.warning(
                "S3 archival tag update skipped on compatible endpoint",
                extra={
                    "extra_data": {
                        "storage_key_hash": self._redacted_key_ref(object_key),
                        "error_type": type(exc).__name__,
                    }
                },
            )

    def exists(self, *, object_key: str) -> bool:
        validated_key = self._validate_object_key(object_key)
        try:
            self.client.head_object(Bucket=self.bucket, Key=validated_key)
            return True
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in {"NoSuchKey", "404", "NotFound"}:
                return False
            return False
        except BotoCoreError:
            return False

    def probe_health(self) -> tuple[bool, str]:
        try:
            self.client.head_bucket(Bucket=self.bucket)
            return True, "s3_ready"
        except (ClientError, BotoCoreError, OSError) as exc:
            logger.warning(
                "S3 private document storage health probe failed",
                extra={"extra_data": {"error_type": type(exc).__name__}},
            )
            return False, "s3_unavailable"


class S3UnconfiguredStorage(DocumentStorageBackend):
    """Fail-closed placeholder until encrypted S3-compatible object storage is wired."""

    provider_name = "s3_compatible"

    def put_bytes(
        self,
        *,
        organization_id: uuid.UUID | None,
        patient_id: uuid.UUID,
        document_id: uuid.UUID,
        extension: str,
        data: bytes,
    ) -> StoredObject:
        raise AppError(
            "External encrypted S3 document storage is not configured in this environment.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="document_storage_unconfigured",
        )

    def open_stream(self, *, object_key: str, chunk_size: int = 65536) -> Iterator[bytes]:
        raise AppError(
            "External encrypted S3 document storage is not configured in this environment.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="document_storage_unconfigured",
        )

    def delete_object(self, *, object_key: str) -> None:
        raise AppError(
            "External encrypted S3 document storage is not configured in this environment.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="document_storage_unconfigured",
        )

    def mark_archived(self, *, object_key: str) -> None:
        raise AppError(
            "External encrypted S3 document storage is not configured in this environment.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="document_storage_unconfigured",
        )

    def exists(self, *, object_key: str) -> bool:
        return False

    def probe_health(self) -> tuple[bool, str]:
        return False, "s3_unconfigured"


def get_document_storage(settings: Settings) -> DocumentStorageBackend:
    """Resolve active document storage backend according to environment settings."""
    backend = settings.effective_document_storage_backend
    if backend == "local_filesystem":
        return LocalPrivateFilesystemStorage(
            root_dir=settings.document_storage_dir,
            bucket=settings.document_storage_bucket,
        )
    if backend == "s3_compatible":
        if not settings.document_storage_bucket.strip():
            return S3UnconfiguredStorage()
        if not settings.document_storage_use_iam_role and not (
            settings.document_storage_access_key_id
            and settings.document_storage_secret_access_key
        ):
            return S3UnconfiguredStorage()
        return S3CompatibleStorage(
            bucket=settings.document_storage_bucket,
            region=settings.document_storage_region,
            endpoint_url=settings.document_storage_endpoint_url,
            access_key_id=settings.document_storage_access_key_id,
            secret_access_key=settings.document_storage_secret_access_key,
            use_iam_role=settings.document_storage_use_iam_role,
            sse_algorithm=settings.document_storage_sse_algorithm,
            kms_key_id=settings.document_storage_kms_key_id,
            require_kms=settings.document_storage_require_kms,
            force_path_style=settings.document_storage_force_path_style,
            max_file_size_bytes=settings.document_max_file_size_bytes,
            require_https=settings.environment == "production",
        )
    return S3UnconfiguredStorage()
