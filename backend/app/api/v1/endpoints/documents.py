"""Secure medical document upload, listing, metadata, preview, download, and archival API."""

import re
import uuid
from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, File, Form, Query, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from starlette.requests import ClientDisconnect

from app.api.deps import (
    get_app_settings,
    get_current_user,
    get_db_session,
    get_optional_organization_id,
    get_request_ip_hash,
)
from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.core.rate_limit import enforce_document_upload_rate_limit
from app.models.document import DocumentCategory
from app.models.user import User
from app.schemas.document import (
    DocumentArchiveRequest,
    DocumentArchiveResponse,
    DocumentLegalHoldRequest,
    DocumentLegalHoldResponse,
    DocumentListResponse,
    DocumentResponse,
)
from app.services.document_service import (
    DEFAULT_DOCUMENT_PURPOSE,
    archive_document,
    authorize_document_upload,
    check_organization_upload_quota,
    complete_document_upload,
    get_document_metadata,
    list_my_patient_documents,
    list_patient_documents,
    prepare_document_download,
    prepare_document_preview,
    record_rejected_document_upload,
)
from app.services.retention_service import set_document_legal_hold

logger = get_logger(__name__)
router = APIRouter(tags=["Medical Documents"])

_HEADER_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _build_content_disposition(filename: str, *, disposition: str = "attachment") -> str:
    ascii_fallback = _HEADER_FILENAME_SAFE_RE.sub("_", filename).strip("._") or "document"
    encoded = quote(filename, safe="")
    return f"{disposition}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"


@router.post(
    "/organizations/{organization_id}/patients/{patient_id}/documents",
    response_model=DocumentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a validated medical document scoped to an authorized organization and patient",
)
async def upload_patient_document_endpoint(
    request: Request,
    organization_id: uuid.UUID,
    patient_id: uuid.UUID,
    file: UploadFile = File(...),
    document_category: DocumentCategory = Form(...),
    description: str | None = Form(default=None),
    document_date: date | None = Form(default=None),
    purpose: str = Form(default=DEFAULT_DOCUMENT_PURPOSE),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> DocumentResponse:
    """Rate-limit, verify authorization and quota, inspect magic bytes, and store privately."""
    enforce_document_upload_rate_limit(
        request=request,
        settings=settings,
        actor_user_id=str(current_user.id),
    )

    normalized_purpose = purpose.strip().lower() or DEFAULT_DOCUMENT_PURPOSE
    authorized = authorize_document_upload(
        db,
        current_user=current_user,
        organization_id=organization_id,
        patient_id=patient_id,
        purpose=normalized_purpose,
        ip_address_hash=ip_hash,
    )

    check_organization_upload_quota(
        db,
        settings=settings,
        authorized=authorized,
        current_user=current_user,
        incoming_bytes=0,
        ip_address_hash=ip_hash,
    )

    max_bytes = settings.document_max_file_size_bytes
    chunks: list[bytes] = []
    total_read = 0
    try:
        while True:
            chunk = await file.read(65536)
            if not chunk:
                break
            total_read += len(chunk)
            if total_read > max_bytes:
                record_rejected_document_upload(
                    db,
                    authorized=authorized,
                    current_user=current_user,
                    reason_code="file_too_large",
                    ip_address_hash=ip_hash,
                )
                raise AppError(
                    f"Uploaded file exceeds the maximum allowed size of {max_bytes} bytes.",
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    error_code="file_too_large",
                )
            chunks.append(chunk)
    except ClientDisconnect as exc:
        logger.warning(
            "Client disconnected during medical document upload",
            extra={
                "extra_data": {
                    "organization_id": str(organization_id),
                    "patient_id": str(patient_id),
                }
            },
        )
        raise AppError(
            "Upload stream was interrupted before completion.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="upload_interrupted",
        ) from exc
    finally:
        await file.close()

    raw_bytes = b"".join(chunks)

    return complete_document_upload(
        db,
        settings=settings,
        authorized=authorized,
        current_user=current_user,
        raw_filename=file.filename,
        declared_content_type=file.content_type,
        file_bytes=raw_bytes,
        document_category=document_category,
        description=description,
        document_date=document_date,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/organizations/{organization_id}/patients/{patient_id}/documents",
    response_model=DocumentListResponse,
    summary="List organization-scoped medical documents for an authorized consented patient",
)
def list_patient_documents_endpoint(
    organization_id: uuid.UUID,
    patient_id: uuid.UUID,
    category: DocumentCategory | None = Query(default=None),
    include_archived: bool = Query(default=False),
    purpose: str = Query(default=DEFAULT_DOCUMENT_PURPOSE),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> DocumentListResponse:
    """List documents strictly within the requested tenant for a linked consented patient."""
    return list_patient_documents(
        db,
        current_user=current_user,
        organization_id=organization_id,
        patient_id=patient_id,
        category=category,
        include_archived=include_archived,
        purpose=purpose.strip().lower() or DEFAULT_DOCUMENT_PURPOSE,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/patients/me/documents",
    response_model=DocumentListResponse,
    summary="List medical documents belonging to the authenticated patient",
)
def list_my_documents_endpoint(
    category: DocumentCategory | None = Query(default=None),
    include_archived: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> DocumentListResponse:
    """Return the authenticated patient's own documents without exposing other tenants."""
    return list_my_patient_documents(
        db,
        current_user=current_user,
        category=category,
        include_archived=include_archived,
        ip_address_hash=ip_hash,
    )


@router.get(
    "/documents/{document_id}",
    response_model=DocumentResponse,
    summary="Inspect sanitized metadata for one authorized medical document",
)
def get_document_metadata_endpoint(
    document_id: uuid.UUID,
    purpose: str = Query(default=DEFAULT_DOCUMENT_PURPOSE),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    ip_address_hash: str = Depends(get_request_ip_hash),
) -> DocumentResponse:
    """Inspect metadata without exposing internal object storage keys."""
    return get_document_metadata(
        db,
        current_user=current_user,
        document_id=document_id,
        organization_id_header=organization_id_header,
        purpose=purpose.strip().lower() or DEFAULT_DOCUMENT_PURPOSE,
        ip_address_hash=ip_address_hash,
    )


@router.get(
    "/documents/{document_id}/preview",
    summary="Stream an authorized medical document inside a strict sandboxed inline preview policy",
)
def preview_document_endpoint(
    document_id: uuid.UUID,
    purpose: str = Query(default=DEFAULT_DOCUMENT_PURPOSE),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> StreamingResponse:
    """Stream private bytes with strict sandbox CSP, X-Frame-Options DENY, and nosniff headers."""
    doc, stream = prepare_document_preview(
        db,
        settings=settings,
        current_user=current_user,
        document_id=document_id,
        organization_id_header=organization_id_header,
        purpose=purpose.strip().lower() or DEFAULT_DOCUMENT_PURPOSE,
        ip_address_hash=ip_hash,
    )
    headers = {
        "Content-Disposition": _build_content_disposition(
            doc.original_filename, disposition="inline"
        ),
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Cache-Control": "no-store, private, max-age=0",
        "Pragma": "no-cache",
        "Content-Security-Policy": (
            "default-src 'none'; sandbox; script-src 'none'; object-src 'none'; "
            "frame-ancestors 'none'"
        ),
        "Content-Length": str(doc.file_size_bytes),
    }
    return StreamingResponse(stream, media_type=doc.mime_type, headers=headers)


@router.get(
    "/documents/{document_id}/download",
    summary="Stream an authorized medical document as an isolated attachment download",
)
def download_document_endpoint(
    document_id: uuid.UUID,
    purpose: str = Query(default=DEFAULT_DOCUMENT_PURPOSE),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> StreamingResponse:
    """Stream private bytes with nosniff, attachment disposition, and sandbox CSP headers."""
    doc, stream = prepare_document_download(
        db,
        settings=settings,
        current_user=current_user,
        document_id=document_id,
        organization_id_header=organization_id_header,
        purpose=purpose.strip().lower() or DEFAULT_DOCUMENT_PURPOSE,
        ip_address_hash=ip_hash,
    )
    headers = {
        "Content-Disposition": _build_content_disposition(
            doc.original_filename, disposition="attachment"
        ),
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Cache-Control": "no-store, private, max-age=0",
        "Pragma": "no-cache",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Content-Length": str(doc.file_size_bytes),
    }
    return StreamingResponse(stream, media_type=doc.mime_type, headers=headers)


@router.delete(
    "/documents/{document_id}",
    response_model=DocumentArchiveResponse,
    summary="Soft-delete (archive) an authorized medical document while retaining audit trail",
)
def archive_document_endpoint(
    document_id: uuid.UUID,
    payload: DocumentArchiveRequest | None = Body(default=None),
    purpose: str = Query(default=DEFAULT_DOCUMENT_PURPOSE),
    current_user: User = Depends(get_current_user),
    organization_id_header: uuid.UUID | None = Depends(get_optional_organization_id),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
    ip_hash: str = Depends(get_request_ip_hash),
) -> DocumentArchiveResponse:
    """Archive a document without destroying immutable audit history."""
    return archive_document(
        db,
        settings=settings,
        current_user=current_user,
        document_id=document_id,
        archive_reason=payload.archive_reason if payload else None,
        organization_id_header=organization_id_header,
        purpose=purpose.strip().lower() or DEFAULT_DOCUMENT_PURPOSE,
        ip_address_hash=ip_hash,
    )


@router.post(
    "/documents/{document_id}/legal-hold",
    response_model=DocumentLegalHoldResponse,
    summary="Enable or release legal hold on a medical document (Platform Admin only)",
)
def set_document_legal_hold_endpoint(
    document_id: uuid.UUID,
    payload: DocumentLegalHoldRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db_session),
    ip_hash: str = Depends(get_request_ip_hash),
) -> DocumentLegalHoldResponse:
    doc = set_document_legal_hold(
        db,
        document_id=document_id,
        legal_hold=payload.legal_hold,
        reason=payload.reason,
        current_user=current_user,
        ip_address_hash=ip_hash,
    )
    return DocumentLegalHoldResponse(
        id=doc.id,
        legal_hold=doc.legal_hold,
        legal_hold_reason=doc.legal_hold_reason,
    )
