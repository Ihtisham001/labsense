"""Authorization-gated, audited medical document management service."""

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

from fastapi import status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.file_validation import validate_medical_document_upload
from app.core.logging import get_logger
from app.core.malware_scan import DocumentMalwareScanner, scan_document_bytes_or_reject
from app.core.storage import DocumentStorageBackend, get_document_storage
from app.models.consent import ConsentStatus
from app.models.document import (
    DocumentCategory,
    DocumentProcessingStatus,
    DocumentStatus,
    DocumentType,
    MedicalDocument,
)
from app.models.organization import (
    MembershipStatus,
    Organization,
    OrganizationRole,
    OrganizationStatus,
    PatientOrganizationStatus,
)
from app.models.user import User, UserRole
from app.repositories.audit_repository import AuditRepository
from app.repositories.consent_repository import ConsentRepository
from app.repositories.document_repository import DocumentRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.patient_repository import PatientRepository
from app.schemas.document import (
    DocumentArchiveResponse,
    DocumentListResponse,
    DocumentResponse,
)
from app.services.authorization_service import (
    AuthorizedPatientAccess,
    authorize_patient_clinical_access,
)

logger = get_logger(__name__)

CLINICAL_DOCUMENT_ORG_ROLES: set[OrganizationRole] = {
    OrganizationRole.ORG_ADMIN,
    OrganizationRole.DOCTOR,
    OrganizationRole.LABORATORY_STAFF,
}

DOCUMENT_CATEGORY_TO_TYPE: dict[DocumentCategory, DocumentType] = {
    DocumentCategory.LABORATORY_REPORT: DocumentType.LAB_REPORT,
    DocumentCategory.BLOOD_TEST_REPORT: DocumentType.LAB_REPORT,
    DocumentCategory.RADIOLOGY_REPORT: DocumentType.IMAGING_REPORT,
    DocumentCategory.PRESCRIPTION: DocumentType.PRESCRIPTION,
    DocumentCategory.DISCHARGE_SUMMARY: DocumentType.DISCHARGE_SUMMARY,
    DocumentCategory.MEDICAL_HISTORY: DocumentType.OTHER,
    DocumentCategory.OTHER: DocumentType.OTHER,
}

DEFAULT_DOCUMENT_PURPOSE = "clinical_review"


def _normalize_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _record_document_access_denied(
    db: Session,
    *,
    actor_user_id: uuid.UUID,
    actor_role: str,
    organization_id: uuid.UUID | None,
    resource_type: str,
    resource_id: str,
    operation: str,
    reason: str,
    ip_address_hash: str | None = None,
) -> None:
    """Persist an explicit document_access_denied audit entry without modifying documents."""
    AuditRepository(db).record(
        actor_user_id=actor_user_id,
        organization_id=organization_id,
        actor_role=actor_role,
        action="document_access_denied",
        resource_type=resource_type,
        resource_id=resource_id,
        outcome="denied",
        ip_address_hash=ip_address_hash,
        metadata_json={"operation": operation, "reason": reason},
    )
    db.commit()


def authorize_document_upload(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    patient_id: uuid.UUID,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
) -> AuthorizedPatientAccess:
    """Enforce tenant membership, role, patient link, and active consent prior to reading bytes."""
    try:
        return authorize_patient_clinical_access(
            db,
            current_user=current_user,
            organization_id=organization_id,
            patient_id=patient_id,
            required_org_roles=CLINICAL_DOCUMENT_ORG_ROLES,
            purpose=purpose,
            operation="document.upload",
            ip_address_hash=ip_address_hash,
        )
    except AppError as exc:
        _record_document_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=organization_id,
            resource_type="patient",
            resource_id=str(patient_id),
            operation="document.upload",
            reason=exc.error_code,
            ip_address_hash=ip_address_hash,
        )
        raise


def record_rejected_document_upload(
    db: Session,
    *,
    authorized: AuthorizedPatientAccess,
    current_user: User,
    reason_code: str,
    ip_address_hash: str | None = None,
) -> None:
    """Persist an audit trail entry when file validation, rate limit, or quota rejects an upload."""
    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=authorized.org_context.organization.id,
        actor_role=authorized.org_context.membership.role.value,
        action="document_upload_rejected",
        resource_type="patient",
        resource_id=str(authorized.patient.id),
        outcome="denied",
        ip_address_hash=ip_address_hash,
        metadata_json={"reason": reason_code},
    )
    db.commit()


def check_organization_upload_quota(
    db: Session,
    *,
    settings: Settings,
    authorized: AuthorizedPatientAccess,
    current_user: User,
    incoming_bytes: int = 0,
    ip_address_hash: str | None = None,
    lock_organization: bool = False,
) -> None:
    """Enforce per-organization document count and byte storage limits (active + archived)."""
    org_id = authorized.org_context.organization.id
    if lock_organization:
        db.scalar(select(Organization).where(Organization.id == org_id).with_for_update())
    doc_count, total_bytes = DocumentRepository(db).get_organization_storage_usage(org_id)

    if doc_count >= settings.document_org_max_count:
        record_rejected_document_upload(
            db,
            authorized=authorized,
            current_user=current_user,
            reason_code="organization_document_count_quota_exceeded",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Organization medical document count quota has been reached.",
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            error_code="organization_storage_quota_exceeded",
        )

    projected_bytes = total_bytes + max(incoming_bytes, 0)
    if (incoming_bytes == 0 and total_bytes >= settings.document_org_max_total_bytes) or (
        incoming_bytes > 0 and projected_bytes > settings.document_org_max_total_bytes
    ):
        record_rejected_document_upload(
            db,
            authorized=authorized,
            current_user=current_user,
            reason_code="organization_storage_bytes_quota_exceeded",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Organization medical document storage quota has been reached.",
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            error_code="organization_storage_quota_exceeded",
        )


def _verify_live_upload_authorization(
    db: Session,
    *,
    authorized: AuthorizedPatientAccess,
    user_id: uuid.UUID,
    ip_address_hash: str | None = None,
    for_update_consent: bool = False,
) -> User:
    """Re-verify user, org, membership, patient link, and consent without intermediate commit."""
    now_check = datetime.now(UTC)
    org_id = authorized.org_context.organization.id
    patient_id = authorized.patient.id
    consent_id = authorized.consent.id

    db.expire_all()
    fresh_user = db.get(User, user_id)
    fresh_org = db.get(Organization, org_id)
    fresh_membership = OrganizationRepository(db).get_membership(user_id, org_id)
    fresh_link = PatientRepository(db).get_org_link(patient_id, org_id)
    fresh_consent = ConsentRepository(db).get_by_id(consent_id, for_update=for_update_consent)

    expired = bool(
        fresh_consent is not None
        and fresh_consent.expires_at is not None
        and (
            fresh_consent.expires_at.replace(tzinfo=UTC)
            if fresh_consent.expires_at.tzinfo is None
            else fresh_consent.expires_at.astimezone(UTC)
        )
        <= now_check
    )
    if (
        fresh_user is None
        or not fresh_user.is_active
        or fresh_org is None
        or fresh_org.status != OrganizationStatus.ACTIVE
        or fresh_membership is None
        or fresh_membership.status != MembershipStatus.ACTIVE
        or fresh_membership.role not in CLINICAL_DOCUMENT_ORG_ROLES
        or fresh_link is None
        or fresh_link.status != PatientOrganizationStatus.ACTIVE
        or fresh_consent is None
        or fresh_consent.status != ConsentStatus.GRANTED
        or expired
    ):
        db.rollback()
        _record_document_access_denied(
            db,
            actor_user_id=user_id,
            actor_role=fresh_user.role.value if fresh_user else "unknown",
            organization_id=org_id,
            resource_type="patient",
            resource_id=str(patient_id),
            operation="document.upload.complete",
            reason="authorization_or_consent_changed_during_upload",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Authorization or patient consent changed during upload completion.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="consent_required",
        )
    return fresh_user


def complete_document_upload(
    db: Session,
    *,
    settings: Settings,
    authorized: AuthorizedPatientAccess,
    current_user: User,
    raw_filename: str | None,
    declared_content_type: str | None,
    file_bytes: bytes,
    document_category: DocumentCategory,
    description: str | None = None,
    document_date: date | None = None,
    ip_address_hash: str | None = None,
    storage_backend: DocumentStorageBackend | None = None,
    malware_scanner: DocumentMalwareScanner | None = None,
) -> DocumentResponse:
    """Validate uploaded bytes, enforce org quota, store blob privately, and commit metadata."""
    # Revalidate current user, active membership, patient link, and active consent before
    # validation/malware scanning/storage to close TOCTOU gaps without an extra DB commit.
    fresh_user = _verify_live_upload_authorization(
        db,
        authorized=authorized,
        user_id=current_user.id,
        ip_address_hash=ip_address_hash,
        for_update_consent=False,
    )

    if document_date is not None and document_date > (datetime.now(UTC).date() + timedelta(days=1)):
        record_rejected_document_upload(
            db,
            authorized=authorized,
            current_user=current_user,
            reason_code="future_document_date",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Document date cannot be in the future.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_document_date",
        )

    cleaned_description = _normalize_optional_text(description)
    if cleaned_description and len(cleaned_description) > 1000:
        record_rejected_document_upload(
            db,
            authorized=authorized,
            current_user=current_user,
            reason_code="description_too_long",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Description must be 1000 characters or fewer.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="description_too_long",
        )

    try:
        validated = validate_medical_document_upload(
            raw_filename=raw_filename,
            declared_content_type=declared_content_type,
            data=file_bytes,
            max_file_size_bytes=settings.document_max_file_size_bytes,
        )
    except AppError as exc:
        record_rejected_document_upload(
            db,
            authorized=authorized,
            current_user=current_user,
            reason_code=exc.error_code,
            ip_address_hash=ip_address_hash,
        )
        raise

    try:
        scan_result = scan_document_bytes_or_reject(
            data=file_bytes,
            original_filename=validated.original_filename,
            settings=settings,
            scanner=malware_scanner,
        )
    except AppError as exc:
        record_rejected_document_upload(
            db,
            authorized=authorized,
            current_user=fresh_user,
            reason_code=exc.error_code,
            ip_address_hash=ip_address_hash,
        )
        raise

    # Acquire Organization row lock AFTER malware scanning so slow AV IO never blocks other tenants,
    # and hold the lock + locked consent check across quota check -> storage write -> DB commit.
    check_organization_upload_quota(
        db,
        settings=settings,
        authorized=authorized,
        current_user=fresh_user,
        incoming_bytes=validated.file_size_bytes,
        ip_address_hash=ip_address_hash,
        lock_organization=True,
    )
    fresh_user = _verify_live_upload_authorization(
        db,
        authorized=authorized,
        user_id=fresh_user.id,
        ip_address_hash=ip_address_hash,
        for_update_consent=True,
    )

    storage = storage_backend or get_document_storage(settings)
    document_id = uuid.uuid4()
    try:
        stored = storage.put_bytes(
            organization_id=authorized.org_context.organization.id,
            patient_id=authorized.patient.id,
            document_id=document_id,
            extension=validated.canonical_extension,
            data=file_bytes,
        )
    except AppError:
        db.rollback()
        raise
    except OSError as exc:
        db.rollback()
        logger.error(
            "Document storage write failed before database commit",
            extra={
                "extra_data": {
                    "document_id": str(document_id),
                    "organization_id": str(authorized.org_context.organization.id),
                    "error_type": type(exc).__name__,
                }
            },
        )
        raise AppError(
            "Unable to store medical document in private storage.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="document_storage_write_failed",
        ) from exc

    doc = MedicalDocument(
        id=document_id,
        patient_id=authorized.patient.id,
        organization_id=authorized.org_context.organization.id,
        uploaded_by_user_id=current_user.id,
        document_type=DOCUMENT_CATEGORY_TO_TYPE[document_category],
        document_category=document_category,
        description=cleaned_description,
        document_date=document_date,
        document_status=DocumentStatus.ACTIVE,
        original_filename=validated.original_filename,
        mime_type=validated.canonical_mime_type,
        file_size_bytes=validated.file_size_bytes,
        sha256_checksum=validated.sha256_checksum,
        storage_provider=stored.storage_provider,
        object_storage_bucket=stored.bucket,
        object_storage_key=stored.object_key,
        encryption_key_id=stored.encryption_key_id,
        processing_status=DocumentProcessingStatus.PENDING,
    )

    try:
        db.add(doc)
        db.flush()
        AuditRepository(db).record(
            actor_user_id=current_user.id,
            organization_id=authorized.org_context.organization.id,
            actor_role=authorized.org_context.membership.role.value,
            action="document_uploaded",
            resource_type="medical_document",
            resource_id=str(doc.id),
            outcome="success",
            ip_address_hash=ip_address_hash,
            metadata_json={
                "patient_id": str(authorized.patient.id),
                "document_category": document_category.value,
                "mime_type": validated.canonical_mime_type,
                "file_size_bytes": validated.file_size_bytes,
                "sha256_checksum": validated.sha256_checksum,
                "consent_id": str(authorized.consent.id),
                "malware_scanner": scan_result.scanner_name,
                "malware_scan_active": scan_result.active,
            },
        )
        db.commit()
    except BaseException as exc:
        db.rollback()
        logger.error(
            "Database metadata commit failed after private storage write; cleaning up new blob",
            extra={
                "extra_data": {
                    "document_id": str(document_id),
                    "organization_id": str(authorized.org_context.organization.id),
                    "error_type": type(exc).__name__,
                }
            },
        )
        try:
            storage.delete_object(object_key=stored.object_key)
        except Exception as cleanup_exc:
            logger.error(
                "Orphaned medical document blob cleanup failed",
                extra={
                    "extra_data": {
                        "document_id": str(document_id),
                        "error_type": type(cleanup_exc).__name__,
                    }
                },
            )
        if isinstance(exc, AppError):
            raise
        raise AppError(
            "Unable to save medical document metadata.",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            error_code="document_metadata_commit_failed",
        ) from exc

    db.refresh(doc)
    return DocumentResponse.model_validate(doc)


def list_patient_documents(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    patient_id: uuid.UUID,
    category: DocumentCategory | None = None,
    include_archived: bool = False,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
) -> DocumentListResponse:
    """List documents for a patient strictly within one organization after consent check."""
    try:
        authorized = authorize_patient_clinical_access(
            db,
            current_user=current_user,
            organization_id=organization_id,
            patient_id=patient_id,
            required_org_roles=CLINICAL_DOCUMENT_ORG_ROLES,
            purpose=purpose,
            operation="document.list",
            ip_address_hash=ip_address_hash,
        )
    except AppError as exc:
        _record_document_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=organization_id,
            resource_type="patient",
            resource_id=str(patient_id),
            operation="document.list",
            reason=exc.error_code,
            ip_address_hash=ip_address_hash,
        )
        raise

    docs = DocumentRepository(db).list_for_patient_in_organization(
        patient_id=authorized.patient.id,
        organization_id=authorized.org_context.organization.id,
        category=category,
        include_archived=include_archived,
    )
    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=authorized.org_context.organization.id,
        actor_role=authorized.org_context.membership.role.value,
        action="document_viewed",
        resource_type="patient",
        resource_id=str(authorized.patient.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "mode": "list",
            "count": len(docs),
            "include_archived": include_archived,
            "consent_id": str(authorized.consent.id),
        },
    )
    db.commit()
    items = [DocumentResponse.model_validate(doc) for doc in docs]
    return DocumentListResponse(items=items, total=len(items))


def list_my_patient_documents(
    db: Session,
    *,
    current_user: User,
    category: DocumentCategory | None = None,
    include_archived: bool = False,
    ip_address_hash: str | None = None,
) -> DocumentListResponse:
    """List medical documents belonging to the authenticated patient across their links."""
    patient = PatientRepository(db).get_by_user_id(current_user.id)
    if patient is None:
        if current_user.role != UserRole.PATIENT:
            _record_document_access_denied(
                db,
                actor_user_id=current_user.id,
                actor_role=current_user.role.value,
                organization_id=None,
                resource_type="patient",
                resource_id="self",
                operation="document.list_self",
                reason="patient_profile_forbidden",
                ip_address_hash=ip_address_hash,
            )
            raise AppError(
                "Only patient accounts may view personal medical documents without "
                "an organization.",
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="patient_profile_forbidden",
            )
        return DocumentListResponse(items=[], total=0)

    docs = DocumentRepository(db).list_for_patient(
        patient.id,
        category=category,
        include_archived=include_archived,
    )
    AuditRepository(db).record(
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        action="document_viewed",
        resource_type="patient",
        resource_id=str(patient.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"mode": "list_self", "count": len(docs)},
    )
    db.commit()
    items = [DocumentResponse.model_validate(doc) for doc in docs]
    return DocumentListResponse(items=items, total=len(items))


def _authorize_single_document_access(
    db: Session,
    *,
    current_user: User,
    document_id: uuid.UUID,
    organization_id_header: uuid.UUID | None,
    operation: str,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
    for_update: bool = False,
) -> tuple[MedicalDocument, str, uuid.UUID | None, uuid.UUID | None]:
    """Verify owning patient or consent-authorized tenant access to a single document.

    Always fails with uniform 403 when a document UUID does not exist or caller lacks access.
    Returns (document, effective_actor_role, effective_org_id, consent_id).
    """
    doc = DocumentRepository(db).get_by_id(document_id, for_update=for_update)
    if doc is None:
        _record_document_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=organization_id_header,
            resource_type="medical_document",
            resource_id=str(document_id),
            operation=operation,
            reason="document_not_found",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "You are not authorized to access this medical document.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="document_access_denied",
        )

    patient = PatientRepository(db).get_active_by_id(doc.patient_id)
    if (
        patient is not None
        and patient.user_id is not None
        and patient.user_id == current_user.id
        and (organization_id_header is None or organization_id_header == doc.organization_id)
    ):
        return doc, current_user.role.value, doc.organization_id, None

    if doc.organization_id is None:
        _record_document_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=organization_id_header,
            resource_type="medical_document",
            resource_id=str(doc.id),
            operation=operation,
            reason="document_missing_organization_scope",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "You are not authorized to access this medical document.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="document_access_denied",
        )

    if organization_id_header is not None and organization_id_header != doc.organization_id:
        _record_document_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=organization_id_header,
            resource_type="medical_document",
            resource_id=str(doc.id),
            operation=operation,
            reason="header_organization_mismatch",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Cross-organization access is prohibited.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="cross_tenant_access_denied",
        )

    try:
        authorized = authorize_patient_clinical_access(
            db,
            current_user=current_user,
            organization_id=doc.organization_id,
            patient_id=doc.patient_id,
            required_org_roles=CLINICAL_DOCUMENT_ORG_ROLES,
            purpose=purpose,
            operation=operation,
            ip_address_hash=ip_address_hash,
        )
    except AppError as exc:
        _record_document_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            organization_id=doc.organization_id,
            resource_type="medical_document",
            resource_id=str(doc.id),
            operation=operation,
            reason=exc.error_code,
            ip_address_hash=ip_address_hash,
        )
        raise

    return (
        doc,
        authorized.org_context.membership.role.value,
        authorized.org_context.organization.id,
        authorized.consent.id,
    )


def get_document_metadata(
    db: Session,
    *,
    current_user: User,
    document_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
) -> DocumentResponse:
    """Return authorized metadata for a single document and record a document_viewed audit event."""
    doc, actor_role, org_id, consent_id = _authorize_single_document_access(
        db,
        current_user=current_user,
        document_id=document_id,
        organization_id_header=organization_id_header,
        operation="document.view",
        purpose=purpose,
        ip_address_hash=ip_address_hash,
    )
    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_id,
        actor_role=actor_role,
        action="document_viewed",
        resource_type="medical_document",
        resource_id=str(doc.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "mode": "metadata",
            "patient_id": str(doc.patient_id),
            **({"consent_id": str(consent_id)} if consent_id else {}),
        },
    )
    db.commit()
    return DocumentResponse.model_validate(doc)


def _open_authorized_document_stream(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    document_id: uuid.UUID,
    organization_id_header: uuid.UUID | None,
    operation: str,
    audit_action: str,
    mode: str,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
    storage_backend: DocumentStorageBackend | None = None,
) -> tuple[MedicalDocument, Iterator[bytes]]:
    """Shared authorization, missing-blob handling, and audit logging for download/preview."""
    doc, actor_role, org_id, consent_id = _authorize_single_document_access(
        db,
        current_user=current_user,
        document_id=document_id,
        organization_id_header=organization_id_header,
        operation=operation,
        purpose=purpose,
        ip_address_hash=ip_address_hash,
    )
    if doc.document_status == DocumentStatus.ARCHIVED:
        AuditRepository(db).record(
            actor_user_id=current_user.id,
            organization_id=org_id,
            actor_role=actor_role,
            action=audit_action,
            resource_type="medical_document",
            resource_id=str(doc.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"mode": mode, "reason": "document_archived"},
        )
        db.commit()
        raise AppError(
            "Archived medical documents cannot be retrieved.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="document_archived",
        )

    storage = storage_backend or get_document_storage(settings)
    try:
        stream = storage.open_stream(object_key=doc.object_storage_key)
    except AppError as exc:
        logger.error(
            "Authorized medical document retrieval failed at storage layer",
            extra={
                "extra_data": {
                    "document_id": str(doc.id),
                    "organization_id": str(org_id) if org_id else None,
                    "error_code": exc.error_code,
                }
            },
        )
        AuditRepository(db).record(
            actor_user_id=current_user.id,
            organization_id=org_id,
            actor_role=actor_role,
            action=audit_action,
            resource_type="medical_document",
            resource_id=str(doc.id),
            outcome="failed",
            ip_address_hash=ip_address_hash,
            metadata_json={"mode": mode, "reason": exc.error_code},
        )
        db.commit()
        raise

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_id,
        actor_role=actor_role,
        action=audit_action,
        resource_type="medical_document",
        resource_id=str(doc.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "mode": mode,
            "patient_id": str(doc.patient_id),
            "sha256_checksum": doc.sha256_checksum,
            **({"consent_id": str(consent_id)} if consent_id else {}),
        },
    )
    db.commit()
    return doc, stream


def prepare_document_download(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    document_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
    storage_backend: DocumentStorageBackend | None = None,
) -> tuple[MedicalDocument, Iterator[bytes]]:
    """Authorize document download, open private stream, and record document_downloaded."""
    return _open_authorized_document_stream(
        db,
        settings=settings,
        current_user=current_user,
        document_id=document_id,
        organization_id_header=organization_id_header,
        operation="document.download",
        audit_action="document_downloaded",
        mode="download",
        purpose=purpose,
        ip_address_hash=ip_address_hash,
        storage_backend=storage_backend,
    )


def prepare_document_preview(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    document_id: uuid.UUID,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
    storage_backend: DocumentStorageBackend | None = None,
) -> tuple[MedicalDocument, Iterator[bytes]]:
    """Authorize sandboxed document preview, open stream, and record document_viewed."""
    return _open_authorized_document_stream(
        db,
        settings=settings,
        current_user=current_user,
        document_id=document_id,
        organization_id_header=organization_id_header,
        operation="document.preview",
        audit_action="document_viewed",
        mode="preview",
        purpose=purpose,
        ip_address_hash=ip_address_hash,
        storage_backend=storage_backend,
    )


def archive_document(
    db: Session,
    *,
    settings: Settings | None = None,
    current_user: User,
    document_id: uuid.UUID,
    archive_reason: str | None = None,
    organization_id_header: uuid.UUID | None = None,
    purpose: str = DEFAULT_DOCUMENT_PURPOSE,
    ip_address_hash: str | None = None,
    storage_backend: DocumentStorageBackend | None = None,
) -> DocumentArchiveResponse:
    """Soft-delete (archive) a medical document while preserving audit logs and retained blobs."""
    doc, actor_role, org_id, consent_id = _authorize_single_document_access(
        db,
        current_user=current_user,
        document_id=document_id,
        organization_id_header=organization_id_header,
        operation="document.archive",
        purpose=purpose,
        ip_address_hash=ip_address_hash,
        for_update=True,
    )
    if doc.legal_hold:
        _record_document_access_denied(
            db,
            actor_user_id=current_user.id,
            actor_role=actor_role,
            organization_id=org_id,
            resource_type="medical_document",
            resource_id=str(doc.id),
            operation="document.archive",
            reason="document_under_legal_hold",
            ip_address_hash=ip_address_hash,
        )
        raise AppError(
            "Medical document is protected by an active legal hold and cannot be archived.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="document_under_legal_hold",
        )
    if doc.document_status == DocumentStatus.ARCHIVED:
        raise AppError(
            "Medical document has already been archived.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="document_already_archived",
        )

    now = datetime.now(UTC)
    cleaned_reason = _normalize_optional_text(archive_reason)
    doc.document_status = DocumentStatus.ARCHIVED
    doc.archived_at = now
    doc.archived_by_user_id = current_user.id
    doc.archive_reason = cleaned_reason

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_id,
        actor_role=actor_role,
        action="document_archived",
        resource_type="medical_document",
        resource_id=str(doc.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "patient_id": str(doc.patient_id),
            **({"consent_id": str(consent_id)} if consent_id else {}),
            **({"reason": cleaned_reason} if cleaned_reason else {}),
        },
    )
    db.commit()
    db.refresh(doc)

    # Apply non-destructive archival storage state; preserve valid DB archival on storage error.
    if storage_backend is not None or settings is not None:
        storage = storage_backend or get_document_storage(settings)  # type: ignore[arg-type]
        try:
            storage.mark_archived(object_key=doc.object_storage_key)
        except Exception as exc:
            logger.warning(
                "Storage archival state update failed; database archival preserved",
                extra={
                    "extra_data": {
                        "document_id": str(doc.id),
                        "organization_id": str(org_id) if org_id else None,
                        "error_type": type(exc).__name__,
                    }
                },
            )

    return DocumentArchiveResponse(
        id=doc.id,
        patient_id=doc.patient_id,
        organization_id=doc.organization_id,
        document_status=doc.document_status,
        archived_at=doc.archived_at or now,
        archived_by_user_id=doc.archived_by_user_id,
        archive_reason=doc.archive_reason,
    )
