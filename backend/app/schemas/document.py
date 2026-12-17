"""Pydantic schemas for secure medical document metadata, upload, and archival."""

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.document import DocumentCategory, DocumentStatus, DocumentType


class DocumentResponse(BaseModel):
    """Sanitized document metadata (never exposes internal object storage keys or paths)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    patient_id: uuid.UUID
    organization_id: uuid.UUID | None
    uploaded_by_user_id: uuid.UUID | None
    document_category: DocumentCategory
    document_type: DocumentType
    original_filename: str
    mime_type: str
    file_size_bytes: int
    sha256_checksum: str
    description: str | None = None
    document_date: date | None = None
    document_status: DocumentStatus
    legal_hold: bool = False
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None = None
    deleted_at: datetime | None = None


class DocumentListResponse(BaseModel):
    """Paginated/scoped list wrapper for patient medical documents."""

    items: list[DocumentResponse]
    total: int


class DocumentArchiveRequest(BaseModel):
    """Optional archival justification when soft-deleting a medical document."""

    model_config = ConfigDict(extra="forbid")

    archive_reason: str | None = Field(default=None, max_length=500)


class DocumentArchiveResponse(BaseModel):
    """Confirmation payload after archiving a medical document."""

    id: uuid.UUID
    patient_id: uuid.UUID
    organization_id: uuid.UUID | None
    document_status: DocumentStatus
    archived_at: datetime
    archived_by_user_id: uuid.UUID | None
    archive_reason: str | None = None


class DocumentLegalHoldRequest(BaseModel):
    """Administrative payload toggling legal retention hold on a stored document."""

    model_config = ConfigDict(extra="forbid")

    legal_hold: bool
    reason: str | None = Field(default=None, max_length=500)


class DocumentLegalHoldResponse(BaseModel):
    """Updated legal hold state for a medical document."""

    id: uuid.UUID
    legal_hold: bool
    legal_hold_reason: str | None = None
