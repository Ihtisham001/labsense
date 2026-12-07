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


def get_document_storage(settings: Settings) -> DocumentStorageBackend:
    """Resolve active document storage backend according to environment settings."""
    if settings.effective_document_storage_backend == "local_filesystem":
        return LocalPrivateFilesystemStorage(
            root_dir=settings.document_storage_dir,
            bucket=settings.document_storage_bucket,
        )
    return S3UnconfiguredStorage()
