"""Controlled inbound HL7 FHIR R4 quarantine & clinician review service."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import PurePosixPath
from typing import Any

from fastapi import status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.celery_app import celery_app
from app.core.config import Settings, get_settings
from app.core.database import SessionLocal
from app.core.exceptions import AppError, TransientIntegrationError
from app.core.file_validation import (
    ALLOWED_MIME_EXTENSIONS,
    MIME_CANONICAL_ALIASES,
    sanitize_original_filename,
)
from app.core.logging import get_logger
from app.core.malware_scan import probe_malware_scanner_status, scan_document_bytes_or_reject
from app.core.processing_queue import inspect_celery_worker_status
from app.core.storage import get_document_storage
from app.fhir.constants import FHIR_VERSION, LOINC_SYSTEM
from app.fhir.inbound_validator import (
    parse_and_validate_inbound_fhir,
    validate_inbound_attachment_bytes,
)
from app.integrations.crypto import (
    decrypt_integration_secret_with_key_id,
    decrypt_quarantine_payload_with_key_id,
    encrypt_integration_secret,
    encrypt_quarantine_payload,
)
from app.models.consent import ConsentStatus, PatientConsent
from app.models.document import DocumentCategory, DocumentType, MedicalDocument
from app.models.inbound_fhir import (
    InboundDuplicateStatus,
    InboundFhirIngestionJob,
    InboundFhirQuarantineItem,
    InboundIngestionStatus,
    PatientMatchStatus,
)
from app.models.integration import ExternalFhirIntegration
from app.models.lab_report import (
    LaboratoryReport,
    ReportValidationStatus,
    ResultFlag,
    TestParameter,
    TestResult,
)
from app.models.organization import (
    OrganizationRole,
    PatientOrganization,
    PatientOrganizationStatus,
)
from app.models.patient import Patient
from app.models.test_catalogue import TestParameterAlias
from app.models.user import User
from app.repositories.audit_repository import AuditRepository
from app.repositories.inbound_fhir_repository import InboundFhirRepository
from app.repositories.integration_repository import IntegrationRepository
from app.schemas.inbound_fhir import (
    EnableInboundFhirRequest,
    InboundIntegrationConfigResponse,
    InboundJobListResponse,
    InboundJobResponse,
    InboundMatchPatientRequest,
    InboundOperationsSummaryResponse,
    InboundQuarantineItemDetailResponse,
    InboundQuarantineItemListResponse,
    InboundQuarantineItemResponse,
    InboundRecoveryResponse,
    InboundReviewDecisionRequest,
)
from app.services.analytics_service import DEFAULT_ANALYTICS_PURPOSE
from app.services.authorization_service import (
    authorize_patient_clinical_access,
    ensure_utc,
    verify_organization_access,
)
from app.services.document_service import check_organization_upload_quota
from app.services.integration_service import (
    INTEGRATION_MANAGE_ROLES,
    INTEGRATION_VIEW_AND_TRANSFER_ROLES,
    _ensure_integration_key_ready,
)

logger = get_logger(__name__)

INBOUND_CLINICAL_APPROVE_ROLES: set[OrganizationRole] = {
    OrganizationRole.DOCTOR,
    OrganizationRole.LABORATORY_STAFF,
}
INBOUND_VIEW_ROLES: set[OrganizationRole] = INTEGRATION_VIEW_AND_TRANSFER_ROLES


def _generate_ingestion_identifier(now: datetime) -> str:
    return f"LAB-ING-{now.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(4).upper()}"


def _to_job_response(row: InboundFhirIngestionJob) -> InboundJobResponse:
    return InboundJobResponse(
        id=row.id,
        ingestion_identifier=row.ingestion_identifier,
        organization_id=row.organization_id,
        integration_id=row.integration_id,
        submitted_by_user_id=row.submitted_by_user_id,
        submission_auth_mode=row.submission_auth_mode,
        payload_sha256=row.payload_sha256,
        payload_size_bytes=row.payload_size_bytes,
        fhir_version=row.fhir_version,
        root_resource_type=row.root_resource_type,
        bundle_type=row.bundle_type,
        resource_count=row.resource_count,
        status=row.status,
        validation_valid=row.validation_valid,
        validation_error_count=row.validation_error_count,
        validation_warning_count=row.validation_warning_count,
        celery_task_id=row.celery_task_id,
        attempt_count=row.attempt_count,
        max_retries=row.max_retries,
        last_error_category=row.last_error_category,
        last_error_message_safe=row.last_error_message_safe,
        received_at=row.received_at,
        validated_at=row.validated_at,
        completed_at=row.completed_at,
        retention_expires_at=row.retention_expires_at,
    )


def _to_item_response(
    row: InboundFhirQuarantineItem, *, integration_name: str | None = None
) -> InboundQuarantineItemResponse:
    return InboundQuarantineItemResponse(
        id=row.id,
        ingestion_job_id=row.ingestion_job_id,
        organization_id=row.organization_id,
        integration_id=row.integration_id,
        integration_name=integration_name,
        resource_type=row.resource_type,
        external_resource_id=row.external_resource_id,
        external_identifier_system=row.external_identifier_system,
        external_identifier_value=row.external_identifier_value,
        external_version_id=row.external_version_id,
        source_resource_hash=row.source_resource_hash,
        matched_patient_id=row.matched_patient_id,
        patient_match_status=row.patient_match_status,
        patient_match_notes_json=row.patient_match_notes_json,
        consent_verified=row.consent_verified,
        duplicate_status=row.duplicate_status,
        conflicting_test_result_id=row.conflicting_test_result_id,
        conflict_summary_json=row.conflict_summary_json,
        raw_code_system=row.raw_code_system,
        raw_code=row.raw_code,
        raw_display_name=row.raw_display_name,
        effective_at=row.effective_at,
        source_report_reference=row.source_report_reference,
        raw_value_numeric=row.raw_value_numeric,
        raw_value_text=row.raw_value_text,
        raw_unit=row.raw_unit,
        reference_low=row.reference_low,
        reference_high=row.reference_high,
        reference_range_text=row.reference_range_text,
        printed_flag=row.printed_flag,
        mapped_parameter_id=row.mapped_parameter_id,
        mapping_status=row.mapping_status,
        mapping_confidence=row.mapping_confidence,
        validation_status=row.validation_status,
        validation_issues_json=row.validation_issues_json,
        provenance_json=row.provenance_json,
        review_status=row.review_status,
        reviewed_by_user_id=row.reviewed_by_user_id,
        reviewed_at=row.reviewed_at,
        review_notes=row.review_notes,
        rejection_reason=row.rejection_reason,
        approved_test_result_id=row.approved_test_result_id,
        approved_report_id=row.approved_report_id,
        approved_document_id=row.approved_document_id,
        created_at=row.created_at,
    )


def enable_inbound_integration(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    request: EnableInboundFhirRequest,
    ip_address_hash: str | None = None,
) -> InboundIntegrationConfigResponse:
    """Configure inbound quarantine eligibility and HMAC signing secret for an integration."""
    _ensure_integration_key_ready(settings)
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INTEGRATION_MANAGE_ROLES,
        ip_address_hash=ip_address_hash,
    )
    row = IntegrationRepository(db).get_for_update(integration_id)
    if row is None or row.organization_id != org_ctx.organization.id or not row.is_active:
        raise AppError(
            "External FHIR integration not found in this organization.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="integration_not_found",
        )

    raw_secret_once: str | None = None
    row.inbound_enabled = request.enabled
    if request.enabled and (
        not row.encrypted_inbound_signing_secret or request.rotate_signing_secret
    ):
        raw_secret_once = f"ls_inb_{secrets.token_urlsafe(32)}"
        row.encrypted_inbound_signing_secret = encrypt_integration_secret(
            raw_secret_once,
            master_key=settings.integration_secret_encryption_key,
            key_id=settings.integration_secret_encryption_key_id,
        )

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="integration.inbound_configured",
        resource_type="external_fhir_integration",
        resource_id=str(row.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "inbound_enabled": row.inbound_enabled,
            "rotated_secret": bool(raw_secret_once),
        },
    )
    db.commit()
    return InboundIntegrationConfigResponse(
        integration_id=row.id,
        organization_id=row.organization_id,
        inbound_enabled=row.inbound_enabled,
        has_inbound_signing_secret=bool(row.encrypted_inbound_signing_secret),
        inbound_signing_secret_once=raw_secret_once,
        inbound_endpoint_path=(
            f"/api/v1/organizations/{row.organization_id}/integrations/{row.id}/inbound"
        ),
    )


def _authenticate_inbound_submission(
    db: Session,
    *,
    settings: Settings,
    integration: ExternalFhirIntegration,
    current_user: User | None,
    raw_bytes: bytes,
    signature_header: str | None,
    timestamp_header: str | None,
    nonce_header: str | None,
    ip_address_hash: str | None,
) -> tuple[str, User | None, str | None]:
    """Authenticate an inbound FHIR submission via org session OR HMAC signature+nonce."""
    if not integration.is_active or not integration.inbound_enabled:
        raise AppError(
            "Inbound FHIR ingestion is disabled or unavailable for this integration.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="inbound_integration_disabled",
        )
    if integration.tokens_revoked_at is not None:
        raise AppError(
            "Source integration credentials have been revoked.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="inbound_integration_revoked",
        )

    # Path A: Authorized clinician / lab staff / org admin session pushing to approved integration
    if current_user is not None:
        verify_organization_access(
            db,
            current_user=current_user,
            organization_id=integration.organization_id,
            allowed_org_roles=INBOUND_VIEW_ROLES,
            ip_address_hash=ip_address_hash,
        )
        nonce_hash = (
            hashlib.sha256(nonce_header.strip().encode("utf-8")).hexdigest()
            if nonce_header and nonce_header.strip()
            else None
        )
        if nonce_hash:
            existing_nonce = InboundFhirRepository(db).find_job_by_nonce(
                integration_id=integration.id, request_nonce_hash=nonce_hash
            )
            if existing_nonce is not None:
                AuditRepository(db).record(
                    actor_user_id=current_user.id,
                    organization_id=integration.organization_id,
                    actor_role=current_user.role.value,
                    action="inbound.auth_failed",
                    resource_type="external_fhir_integration",
                    resource_id=str(integration.id),
                    outcome="denied",
                    ip_address_hash=ip_address_hash,
                    metadata_json={"reason": "nonce_replay_detected"},
                )
                db.commit()
                raise AppError(
                    "Replay detected: request nonce has already been consumed.",
                    status_code=status.HTTP_409_CONFLICT,
                    error_code="inbound_replay_detected",
                )
        return "user_session", current_user, nonce_hash

    # Path B: External signed system submission (HMAC-SHA256 + Timestamp + Single-use Nonce)
    if not (signature_header and timestamp_header and nonce_header):
        raise AppError(
            "Inbound submission requires authenticated session or valid HMAC signature headers.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="inbound_auth_required",
        )
    if not integration.encrypted_inbound_signing_secret:
        raise AppError(
            "Inbound signing secret is not configured for this integration.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="inbound_signing_unconfigured",
        )
    try:
        ts_val = int(timestamp_header.strip())
    except ValueError as exc:
        AuditRepository(db).record(
            actor_user_id=None,
            organization_id=integration.organization_id,
            actor_role="external_system",
            action="inbound.auth_failed",
            resource_type="external_fhir_integration",
            resource_id=str(integration.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "invalid_timestamp_format"},
        )
        db.commit()
        raise AppError(
            "Invalid X-LabSense-Timestamp header.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="inbound_invalid_timestamp",
        ) from exc

    now_epoch = int(datetime.now(UTC).timestamp())
    if abs(now_epoch - ts_val) > settings.inbound_fhir_timestamp_skew_seconds:
        AuditRepository(db).record(
            actor_user_id=None,
            organization_id=integration.organization_id,
            actor_role="external_system",
            action="inbound.auth_failed",
            resource_type="external_fhir_integration",
            resource_id=str(integration.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "timestamp_outside_skew_window"},
        )
        db.commit()
        raise AppError(
            "Inbound request timestamp is outside the permitted clock-skew window.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="inbound_timestamp_expired",
        )

    cleaned_nonce = nonce_header.strip()
    if len(cleaned_nonce) < 12 or len(cleaned_nonce) > 128:
        raise AppError(
            "Invalid X-LabSense-Nonce length.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="inbound_invalid_nonce",
        )
    nonce_hash = hashlib.sha256(cleaned_nonce.encode("utf-8")).hexdigest()
    if InboundFhirRepository(db).find_job_by_nonce(
        integration_id=integration.id, request_nonce_hash=nonce_hash
    ):
        AuditRepository(db).record(
            actor_user_id=None,
            organization_id=integration.organization_id,
            actor_role="external_system",
            action="inbound.auth_failed",
            resource_type="external_fhir_integration",
            resource_id=str(integration.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "nonce_replay_detected"},
        )
        db.commit()
        raise AppError(
            "Replay detected: inbound nonce has already been used.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="inbound_replay_detected",
        )

    try:
        signing_secret, _ = decrypt_integration_secret_with_key_id(
            integration.encrypted_inbound_signing_secret,
            master_key=settings.integration_secret_encryption_key,
            active_key_id=settings.integration_secret_encryption_key_id,
            previous_keys=settings.integration_previous_encryption_keys,
        )
    except ValueError as exc:
        raise AppError(
            "Unable to verify inbound signing secret.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="integration_secret_decryption_failed",
        ) from exc

    body_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    signing_input = f"{ts_val}.{cleaned_nonce}.{body_sha256}".encode()
    expected_sig = hmac.new(
        signing_secret.encode("utf-8"), signing_input, hashlib.sha256
    ).hexdigest()
    provided = signature_header.strip()
    if provided.startswith("sha256="):
        provided = provided[7:]
    if not hmac.compare_digest(expected_sig.lower(), provided.lower()):
        AuditRepository(db).record(
            actor_user_id=None,
            organization_id=integration.organization_id,
            actor_role="external_system",
            action="inbound.auth_failed",
            resource_type="external_fhir_integration",
            resource_id=str(integration.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "hmac_signature_mismatch"},
        )
        db.commit()
        raise AppError(
            "Invalid inbound HMAC-SHA256 signature.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="inbound_invalid_signature",
        )

    return "hmac_signed_system", None, nonce_hash


def submit_inbound_fhir_payload(
    db: Session,
    *,
    settings: Settings,
    organization_id: uuid.UUID,
    integration_id: uuid.UUID,
    raw_bytes: bytes,
    current_user: User | None = None,
    signature_header: str | None = None,
    timestamp_header: str | None = None,
    nonce_header: str | None = None,
    idempotency_key: str | None = None,
    ip_address_hash: str | None = None,
    dispatch_celery: bool = True,
) -> InboundJobResponse:
    """Authenticate, validate, encrypt into quarantine storage, and stage inbound FHIR."""
    _ensure_integration_key_ready(settings)
    integration = IntegrationRepository(db).get_by_id(integration_id)
    if integration is None or integration.organization_id != organization_id:
        raise AppError(
            "External FHIR integration not found in this organization.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="integration_not_found",
        )

    auth_mode, actor, nonce_hash = _authenticate_inbound_submission(
        db,
        settings=settings,
        integration=integration,
        current_user=current_user,
        raw_bytes=raw_bytes,
        signature_header=signature_header,
        timestamp_header=timestamp_header,
        nonce_header=nonce_header,
        ip_address_hash=ip_address_hash,
    )

    repo = InboundFhirRepository(db)
    payload_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    idem_hash: str | None = None
    if idempotency_key and idempotency_key.strip():
        idem_hash = hashlib.sha256(idempotency_key.strip().encode("utf-8")).hexdigest()
        existing = repo.find_job_by_idempotency_key(
            integration_id=integration.id, idempotency_key_hash=idem_hash
        )
        if existing is not None:
            if existing.payload_sha256 != payload_sha256:
                raise AppError(
                    "Idempotency-Key was reused with a different inbound FHIR payload.",
                    status_code=status.HTTP_409_CONFLICT,
                    error_code="idempotency_key_payload_mismatch",
                )
            return _to_job_response(existing)

    # Parse, size-check, malicious-content check, supported-type & R4 schema check
    try:
        outcome = parse_and_validate_inbound_fhir(
            raw_bytes, max_bytes=settings.inbound_fhir_max_payload_bytes
        )
    except AppError as exc:
        AuditRepository(db).record(
            actor_user_id=actor.id if actor else None,
            organization_id=integration.organization_id,
            actor_role=actor.role.value if actor else "external_system",
            action="inbound.rejected_validation",
            resource_type="external_fhir_integration",
            resource_id=str(integration.id),
            outcome="failure",
            ip_address_hash=ip_address_hash,
            metadata_json={
                "error_code": exc.error_code,
                "payload_size_bytes": len(raw_bytes),
            },
        )
        db.commit()
        raise

    now = datetime.now(UTC)
    job_id = uuid.uuid4()
    ingestion_identifier = _generate_ingestion_identifier(now)

    # Store original raw payload encrypted with domain-separated AES-256-GCM inside private storage
    ciphertext_payload = encrypt_quarantine_payload(
        json.dumps(outcome.parsed_payload, separators=(",", ":"), sort_keys=True),
        master_key=settings.effective_inbound_quarantine_encryption_key,
        key_id=settings.effective_inbound_quarantine_encryption_key_id,
    )
    storage = get_document_storage(settings)
    stored = storage.put_bytes(
        organization_id=integration.organization_id,
        patient_id=integration.id,
        document_id=job_id,
        extension=".fhir.enc",
        data=ciphertext_payload.encode("utf-8"),
    )

    issue_summary = [
        {"severity": iss.severity, "code": iss.code, "location": iss.location}
        for iss in outcome.validation_report.issues[:25]
    ]
    job = InboundFhirIngestionJob(
        id=job_id,
        ingestion_identifier=ingestion_identifier,
        organization_id=integration.organization_id,
        integration_id=integration.id,
        submitted_by_user_id=actor.id if actor else None,
        submission_auth_mode=auth_mode,
        request_nonce_hash=nonce_hash,
        idempotency_key_hash=idem_hash,
        payload_sha256=payload_sha256,
        payload_size_bytes=len(raw_bytes),
        quarantine_storage_provider=stored.storage_provider,
        quarantine_storage_bucket=stored.bucket,
        quarantine_object_key=stored.object_key,
        fhir_version=FHIR_VERSION,
        root_resource_type=outcome.root_resource_type,
        bundle_type=outcome.bundle_type,
        resource_count=len(outcome.resources),
        status=InboundIngestionStatus.VALIDATED,
        validation_valid=outcome.validation_report.valid,
        validation_error_count=outcome.validation_report.error_count,
        validation_warning_count=outcome.validation_report.warning_count,
        validation_summary_json={"issues": issue_summary},
        max_retries=settings.inbound_fhir_max_retries,
        received_at=now,
        validated_at=now,
        retention_expires_at=now + timedelta(days=settings.inbound_fhir_quarantine_retention_days),
    )
    try:
        db.add(job)
        db.flush()

        AuditRepository(db).record(
            actor_user_id=actor.id if actor else None,
            organization_id=integration.organization_id,
            actor_role=actor.role.value if actor else "external_system",
            action="inbound.received",
            resource_type="inbound_fhir_ingestion_job",
            resource_id=str(job.id),
            outcome="success",
            ip_address_hash=ip_address_hash,
            metadata_json={
                "ingestion_identifier": job.ingestion_identifier,
                "integration_id": str(integration.id),
                "root_resource_type": job.root_resource_type,
                "resource_count": job.resource_count,
                "submission_auth_mode": auth_mode,
            },
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        try:
            storage.delete_object(object_key=stored.object_key)
        except Exception:
            pass
        if idem_hash:
            existing_idem = repo.find_job_by_idempotency_key(
                integration_id=integration.id, idempotency_key_hash=idem_hash
            )
            if existing_idem is not None:
                return _to_job_response(existing_idem)
        raise AppError(
            "Replay detected: inbound request nonce or idempotency key collided concurrently.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="inbound_replay_detected",
        ) from exc
    except Exception:
        db.rollback()
        try:
            storage.delete_object(object_key=stored.object_key)
        except Exception:
            pass
        raise

    if dispatch_celery:
        try:
            async_res = celery_app.send_task(
                "labsense.integration.process_inbound_fhir",
                args=[str(job.id)],
                queue=settings.celery_task_default_queue,
            )
            job.celery_task_id = str(async_res.id) if async_res.id else None
            db.commit()
        except Exception as exc:
            logger.warning(
                "Unable to dispatch inbound FHIR quarantine job to Celery broker",
                extra={
                    "extra_data": {"ingestion_job_id": str(job.id), "error": type(exc).__name__}
                },
            )

    db.refresh(job)
    return _to_job_response(job)


def _extract_bundle_patient_resources(
    resources: list[dict[str, Any]],
    *,
    raw_root: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    by_ref: dict[str, dict[str, Any]] = {}
    if isinstance(raw_root, dict) and isinstance(raw_root.get("entry"), list):
        for entry in raw_root["entry"]:
            if not isinstance(entry, dict) or not isinstance(entry.get("resource"), dict):
                continue
            res = entry["resource"]
            if res.get("resourceType") == "Patient":
                if isinstance(entry.get("fullUrl"), str) and entry["fullUrl"].strip():
                    by_ref[entry["fullUrl"].strip()] = res
                if res.get("id"):
                    by_ref[f"Patient/{res['id']}"] = res
                    by_ref[str(res["id"])] = res
    for res in resources:
        if res.get("resourceType") == "Patient" and res.get("id"):
            by_ref[f"Patient/{res['id']}"] = res
            by_ref[str(res["id"])] = res
    return by_ref


def _match_patient_in_organization(
    db: Session,
    *,
    organization_id: uuid.UUID,
    resource: dict[str, Any],
    bundle_patients: dict[str, dict[str, Any]],
) -> tuple[uuid.UUID | None, PatientMatchStatus, dict[str, Any]]:
    """Deterministically match an inbound resource strictly within `organization_id`.

    NEVER auto-matches by name, date of birth, email, or phone number, and NEVER
    exposes or matches patients outside the active organization.
    """
    rtype = str(resource.get("resourceType") or "")
    if rtype in {"Organization", "Practitioner"}:
        return None, PatientMatchStatus.NOT_APPLICABLE, {"reason": "non_patient_resource"}

    # Locate candidate Patient resource & external identifier values
    patient_obj: dict[str, Any] | None = resource if rtype == "Patient" else None
    candidate_refs: list[str] = []

    if rtype == "Patient":
        if resource.get("id"):
            candidate_refs.append(str(resource["id"]))
    else:
        subj = resource.get("subject")
        if isinstance(subj, dict):
            if isinstance(subj.get("reference"), str):
                ref_str = subj["reference"].strip()
                if ref_str in bundle_patients:
                    patient_obj = bundle_patients[ref_str]
                elif ref_str.startswith("Patient/"):
                    cleaned_ref = ref_str.split("Patient/", 1)[1].strip()
                    if cleaned_ref:
                        candidate_refs.append(cleaned_ref)
            subj_ident = subj.get("identifier")
            if isinstance(subj_ident, dict) and isinstance(subj_ident.get("value"), str):
                ident_val = subj_ident["value"].strip()
                if ident_val and ident_val not in candidate_refs:
                    candidate_refs.append(ident_val)
        if patient_obj is not None and patient_obj.get("id"):
            pat_id_val = str(patient_obj["id"]).strip()
            if pat_id_val and pat_id_val not in candidate_refs:
                candidate_refs.append(pat_id_val)

    if patient_obj is not None and isinstance(patient_obj.get("identifier"), list):
        for ident in patient_obj["identifier"]:
            if isinstance(ident, dict) and isinstance(ident.get("value"), str):
                val = ident["value"].strip()
                if val and val not in candidate_refs:
                    candidate_refs.append(val)

    matched_ids: set[uuid.UUID] = set()
    match_signals: list[str] = []

    if candidate_refs:
        # 1. Verified PatientOrganization.external_patient_reference inside THIS org
        ext_links = list(
            db.scalars(
                select(PatientOrganization).where(
                    PatientOrganization.organization_id == organization_id,
                    PatientOrganization.status == PatientOrganizationStatus.ACTIVE,
                    PatientOrganization.external_patient_reference.in_(candidate_refs),
                )
            ).all()
        )
        for lnk in ext_links:
            matched_ids.add(lnk.patient_id)
            match_signals.append("external_patient_reference")

        # 2. Exact Patient.mrn ONLY for patients already actively linked to THIS org
        if not matched_ids:
            org_mrn_patients = list(
                db.scalars(
                    select(Patient)
                    .join(PatientOrganization, PatientOrganization.patient_id == Patient.id)
                    .where(
                        PatientOrganization.organization_id == organization_id,
                        PatientOrganization.status == PatientOrganizationStatus.ACTIVE,
                        Patient.deleted_at.is_(None),
                        Patient.mrn.in_(candidate_refs),
                    )
                ).all()
            )
            for pat in org_mrn_patients:
                matched_ids.add(pat.id)
                match_signals.append("org_scoped_mrn")

    if len(matched_ids) == 1:
        pid = next(iter(matched_ids))
        return (
            pid,
            PatientMatchStatus.MATCHED_VERIFIED_IDENTIFIER,
            {"signals": sorted(set(match_signals)), "candidate_ref_count": len(candidate_refs)},
        )

    if len(matched_ids) > 1:
        return (
            None,
            PatientMatchStatus.AMBIGUOUS,
            {
                "reason": "multiple_organization_patient_matches",
                "candidate_count": len(matched_ids),
            },
        )

    # Demographic similarity inside THIS org marks AMBIGUOUS (never auto-merge!).
    if patient_obj is not None:
        raw_name = ""
        names = patient_obj.get("name")
        if isinstance(names, list) and names and isinstance(names[0], dict):
            raw_name = str(names[0].get("text") or "").strip()
            if not raw_name:
                given = " ".join(str(g) for g in (names[0].get("given") or []) if g)
                family = str(names[0].get("family") or "")
                raw_name = f"{given} {family}".strip()
        if raw_name:
            demo_hits = list(
                db.scalars(
                    select(Patient.id)
                    .join(PatientOrganization, PatientOrganization.patient_id == Patient.id)
                    .where(
                        PatientOrganization.organization_id == organization_id,
                        PatientOrganization.status == PatientOrganizationStatus.ACTIVE,
                        Patient.deleted_at.is_(None),
                        Patient.full_name.ilike(raw_name),
                    )
                ).all()
            )
            if demo_hits:
                return (
                    None,
                    PatientMatchStatus.AMBIGUOUS,
                    {
                        "reason": "demographic_only_similarity_blocked",
                        "note": (
                            "Name/DOB/email/phone similarity alone never merges patient records; "
                            "clinician verification required."
                        ),
                    },
                )

    return None, PatientMatchStatus.UNMATCHED, {"reason": "no_verified_org_identifier_match"}


def _map_observation_to_catalogue(
    db: Session, *, resource: dict[str, Any], organization_id: uuid.UUID | None = None
) -> tuple[uuid.UUID | None, str, Decimal | None, str | None, str | None, str | None]:
    """Extract LOINC / display verbatim fields and suggest catalogue parameter without guessing."""
    code_obj = resource.get("code") if isinstance(resource.get("code"), dict) else {}
    codings = code_obj.get("coding") if isinstance(code_obj.get("coding"), list) else []

    raw_system: str | None = None
    raw_code: str | None = None
    raw_display: str | None = (
        str(code_obj.get("text")).strip() if isinstance(code_obj.get("text"), str) else None
    )

    loinc_code: str | None = None
    for coding in codings:
        if not isinstance(coding, dict):
            continue
        sys_uri = str(coding.get("system") or "").strip() or None
        c_val = str(coding.get("code") or "").strip() or None
        c_disp = str(coding.get("display") or "").strip() or None
        if raw_code is None and c_val:
            raw_system = sys_uri
            raw_code = c_val
        if raw_display is None and c_disp:
            raw_display = c_disp
        if sys_uri == LOINC_SYSTEM and c_val:
            loinc_code = c_val

    if loinc_code:
        param_scope = (
            TestParameter.organization_id.is_(None)
            if organization_id is None
            else (
                TestParameter.organization_id.is_(None)
                | (TestParameter.organization_id == organization_id)
            )
        )
        param = db.scalar(
            select(TestParameter)
            .where(
                TestParameter.loinc_code == loinc_code,
                TestParameter.is_active.is_(True),
                param_scope,
            )
            .order_by(TestParameter.organization_id.is_(None).asc())
        )
        if param is not None:
            return param.id, "mapped_loinc", Decimal("0.9800"), raw_system, raw_code, raw_display

    if raw_display:
        norm = " ".join(raw_display.lower().split())
        alias_scope = (
            TestParameterAlias.organization_id.is_(None)
            if organization_id is None
            else (
                TestParameterAlias.organization_id.is_(None)
                | (TestParameterAlias.organization_id == organization_id)
            )
        )
        aliases = list(
            db.scalars(
                select(TestParameterAlias)
                .join(TestParameter, TestParameterAlias.parameter_id == TestParameter.id)
                .where(
                    TestParameterAlias.normalized_alias == norm,
                    TestParameter.is_active.is_(True),
                    alias_scope,
                )
            ).all()
        )
        tenant_aliases = [
            a
            for a in aliases
            if organization_id is not None and a.organization_id == organization_id
        ]
        effective_aliases = tenant_aliases if len(tenant_aliases) == 1 else aliases
        if len(effective_aliases) == 1 and not effective_aliases[0].is_ambiguous:
            return (
                effective_aliases[0].parameter_id,
                "mapped_alias",
                Decimal("0.8500"),
                raw_system,
                raw_code,
                raw_display,
            )

    return None, "unmapped", None, raw_system, raw_code, raw_display


def _parse_iso_datetime(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    txt = raw.strip()
    if len(txt) == 10:
        txt = f"{txt}T00:00:00+00:00"
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
        return ensure_utc(dt)
    except ValueError:
        return None


def _has_active_consent(
    db: Session, *, patient_id: uuid.UUID, organization_id: uuid.UUID, now: datetime
) -> bool:
    row = db.scalar(
        select(PatientConsent).where(
            PatientConsent.patient_id == patient_id,
            PatientConsent.organization_id == organization_id,
            PatientConsent.status == ConsentStatus.GRANTED,
        )
    )
    if row is None or row.revoked_at is not None:
        return False
    if row.expires_at is not None and ensure_utc(row.expires_at) <= now:
        return False
    return True


def process_inbound_fhir_job(
    job_id: uuid.UUID,
    *,
    db: Session | None = None,
    settings: Settings | None = None,
    celery_task_id: str | None = None,
    allow_retry: bool = True,
) -> InboundJobResponse:
    """Decrypt quarantine payload, match patient safely, detect conflicts, and stage items."""
    own_session = db is None
    session = db or SessionLocal()
    active_settings = settings or get_settings()

    try:
        repo = InboundFhirRepository(session)
        job = repo.get_job_for_update(job_id)
        if job is None:
            raise AppError(
                "Inbound FHIR ingestion job not found.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="inbound_job_not_found",
            )
        if job.status in {
            InboundIngestionStatus.QUARANTINED,
            InboundIngestionStatus.AWAITING_REVIEW,
            InboundIngestionStatus.APPROVED,
            InboundIngestionStatus.REJECTED,
            InboundIngestionStatus.FAILED,
        } or (
            session.scalar(
                select(InboundFhirQuarantineItem.id).where(
                    InboundFhirQuarantineItem.ingestion_job_id == job.id
                )
            )
            is not None
        ):
            return _to_job_response(job)

        integration = IntegrationRepository(session).get_by_id(job.integration_id)
        if (
            integration is None
            or not integration.is_active
            or not integration.inbound_enabled
            or integration.tokens_revoked_at is not None
        ):
            job.status = InboundIngestionStatus.FAILED
            job.last_error_category = "inbound_integration_revoked"
            job.last_error_message_safe = (
                "Source integration is disabled, inactive, or revoked before staging completed."
            )
            job.completed_at = datetime.now(UTC)
            AuditRepository(session).record(
                actor_user_id=job.submitted_by_user_id,
                organization_id=job.organization_id,
                actor_role="celery_worker",
                action="inbound.failed",
                resource_type="inbound_fhir_ingestion_job",
                resource_id=str(job.id),
                outcome="failure",
                metadata_json={"reason": "inbound_integration_revoked"},
            )
            session.commit()
            return _to_job_response(job)

        job.attempt_count += 1
        if celery_task_id:
            job.celery_task_id = celery_task_id
        session.commit()
        # Re-acquire FOR UPDATE after persisting attempt_count so concurrent workers cannot
        # execute staging simultaneously while job.status is still VALIDATED.
        job = repo.get_job_for_update(job_id)
        if job is None:
            return _to_job_response(job) if job else None  # type: ignore[return-value]
        if job.status in {
            InboundIngestionStatus.QUARANTINED,
            InboundIngestionStatus.AWAITING_REVIEW,
            InboundIngestionStatus.APPROVED,
            InboundIngestionStatus.REJECTED,
            InboundIngestionStatus.FAILED,
        } or (
            session.scalar(
                select(InboundFhirQuarantineItem.id).where(
                    InboundFhirQuarantineItem.ingestion_job_id == job.id
                )
            )
            is not None
        ):
            return _to_job_response(job)

        # Decrypt quarantined payload from private object storage
        try:
            storage = get_document_storage(active_settings)
            enc_bytes = b"".join(storage.open_stream(object_key=job.quarantine_object_key))
            raw_json_str, _ = decrypt_quarantine_payload_with_key_id(
                enc_bytes.decode("utf-8"),
                master_key=active_settings.effective_inbound_quarantine_encryption_key,
                active_key_id=active_settings.effective_inbound_quarantine_encryption_key_id,
                previous_keys=active_settings.effective_inbound_quarantine_previous_keys,
                fallback_integration_key=active_settings.integration_secret_encryption_key,
                fallback_integration_key_id=active_settings.integration_secret_encryption_key_id,
                fallback_integration_previous_keys=(
                    active_settings.integration_previous_encryption_keys
                ),
            )
            outcome = parse_and_validate_inbound_fhir(
                raw_json_str.encode("utf-8"),
                max_bytes=active_settings.inbound_fhir_max_payload_bytes,
            )
        except Exception as exc:
            if allow_retry and job.attempt_count <= job.max_retries:
                countdown = min(5 * (2 ** max(job.attempt_count - 1, 0)), 120)
                job.next_retry_at = datetime.now(UTC) + timedelta(seconds=countdown)
                job.last_error_category = type(exc).__name__[:64]
                job.last_error_message_safe = "Temporary error staging quarantined payload."
                session.commit()
                raise TransientIntegrationError(
                    "Temporary error staging inbound quarantine payload.",
                    retry_countdown=countdown,
                    max_retries=job.max_retries,
                    error_category="quarantine_staging_error",
                ) from exc
            job.status = InboundIngestionStatus.FAILED
            job.last_error_category = "quarantine_staging_failed"
            job.last_error_message_safe = "Unable to decrypt or stage quarantined FHIR payload."
            job.completed_at = datetime.now(UTC)
            session.commit()
            return _to_job_response(job)

        now = datetime.now(UTC)
        bundle_patients = _extract_bundle_patient_resources(
            outcome.resources, raw_root=outcome.parsed_payload
        )
        needs_clinician_review = False

        for res in outcome.resources:
            rtype = str(res.get("resourceType") or "")
            ext_id = str(res.get("id")).strip() if res.get("id") else None
            meta_obj = res.get("meta") if isinstance(res.get("meta"), dict) else {}
            ext_ver = str(meta_obj.get("versionId")).strip() if meta_obj.get("versionId") else None

            ident_sys: str | None = None
            ident_val: str | None = None
            idents = res.get("identifier")
            if isinstance(idents, list) and idents and isinstance(idents[0], dict):
                ident_sys = str(idents[0].get("system") or "") or None
                ident_val = str(idents[0].get("value") or "") or None

            res_canon = json.dumps(res, separators=(",", ":"), sort_keys=True)
            res_hash = hashlib.sha256(res_canon.encode("utf-8")).hexdigest()
            enc_res = encrypt_quarantine_payload(
                res_canon,
                master_key=active_settings.effective_inbound_quarantine_encryption_key,
                key_id=active_settings.effective_inbound_quarantine_encryption_key_id,
            )

            matched_pid, match_status, match_notes = _match_patient_in_organization(
                session,
                organization_id=job.organization_id,
                resource=res,
                bundle_patients=bundle_patients,
            )
            consent_ok = (
                _has_active_consent(
                    session, patient_id=matched_pid, organization_id=job.organization_id, now=now
                )
                if matched_pid is not None
                else False
            )

            # Extract clinical metadata without altering original source values/units
            mapped_param_id: uuid.UUID | None = None
            mapping_status = "not_applicable"
            mapping_conf: Decimal | None = None
            raw_sys: str | None = None
            raw_code: str | None = None
            raw_disp: str | None = None
            eff_at: datetime | None = _parse_iso_datetime(
                res.get("effectiveDateTime") or res.get("issued") or res.get("date")
            )
            val_num: Decimal | None = None
            val_txt: str | None = None
            raw_unit: str | None = None
            ref_low: Decimal | None = None
            ref_high: Decimal | None = None
            ref_text: str | None = None
            printed_flag: str | None = None
            src_report_ref: str | None = None

            if rtype == "Observation":
                (
                    mapped_param_id,
                    mapping_status,
                    mapping_conf,
                    raw_sys,
                    raw_code,
                    raw_disp,
                ) = _map_observation_to_catalogue(
                    session, resource=res, organization_id=integration.organization_id
                )
                vq = res.get("valueQuantity")
                if isinstance(vq, dict) and vq.get("value") is not None:
                    try:
                        parsed_val = Decimal(str(vq["value"]))
                        if not parsed_val.is_finite() or abs(parsed_val) > Decimal("99999999.9999"):
                            val_txt = str(vq["value"])[:200]
                        else:
                            val_num = parsed_val.quantize(Decimal("0.0001"))
                    except (InvalidOperation, ValueError):
                        val_txt = str(vq["value"])[:200]
                    raw_unit = str(vq.get("unit") or vq.get("code") or "")[:64]
                elif isinstance(res.get("valueString"), str):
                    val_txt = res["valueString"][:200]

                rr_list = res.get("referenceRange")
                if isinstance(rr_list, list) and rr_list and isinstance(rr_list[0], dict):
                    rr0 = rr_list[0]
                    if isinstance(rr0.get("low"), dict) and rr0["low"].get("value") is not None:
                        try:
                            parsed_low = Decimal(str(rr0["low"]["value"]))
                            if (
                                parsed_low.is_finite()
                                and abs(parsed_low) <= Decimal("99999999.9999")
                            ):
                                ref_low = parsed_low.quantize(Decimal("0.0001"))
                        except (InvalidOperation, ValueError):
                            pass
                    if isinstance(rr0.get("high"), dict) and rr0["high"].get("value") is not None:
                        try:
                            parsed_high = Decimal(str(rr0["high"]["value"]))
                            if (
                                parsed_high.is_finite()
                                and abs(parsed_high) <= Decimal("99999999.9999")
                            ):
                                ref_high = parsed_high.quantize(Decimal("0.0001"))
                        except (InvalidOperation, ValueError):
                            pass
                    if isinstance(rr0.get("text"), str):
                        ref_text = rr0["text"][:160]

                interp = res.get("interpretation")
                if isinstance(interp, list) and interp and isinstance(interp[0], dict):
                    ic = interp[0].get("coding")
                    if isinstance(ic, list) and ic and isinstance(ic[0], dict):
                        printed_flag = str(ic[0].get("code") or "")[:48] or None

                der = res.get("derivedFrom")
                if isinstance(der, list) and der and isinstance(der[0], dict):
                    src_report_ref = str(der[0].get("reference") or "")[:160] or None

            elif rtype == "DiagnosticReport":
                code_obj = res.get("code") if isinstance(res.get("code"), dict) else {}
                raw_disp = (
                    str(code_obj.get("text") or "External Diagnostic Report")[:200]
                )
                mapping_status = "report_header"

            # Duplicate & Conflict Detection
            dup_status = InboundDuplicateStatus.UNIQUE
            conflicting_id: uuid.UUID | None = None
            conflict_summary: dict[str, Any] | None = None

            if ext_id:
                prior = repo.find_existing_items_by_external_id(
                    organization_id=job.organization_id,
                    integration_id=job.integration_id,
                    resource_type=rtype,
                    external_resource_id=ext_id,
                )
                if prior:
                    latest_prior = prior[0]
                    if latest_prior.source_resource_hash == res_hash or (
                        ext_ver and latest_prior.external_version_id == ext_ver
                    ):
                        dup_status = InboundDuplicateStatus.EXACT_DUPLICATE
                    else:
                        dup_status = InboundDuplicateStatus.UPDATED_VERSION

            if rtype == "Observation" and matched_pid is not None:
                verified_matches = repo.find_verified_results_for_conflict_check(
                    organization_id=job.organization_id,
                    patient_id=matched_pid,
                    parameter_id=mapped_param_id,
                    raw_display_name=raw_disp,
                )
                for vr, vr_report in verified_matches:
                    existing_date = vr_report.reported_at.date() if vr_report.reported_at else None
                    incoming_date = eff_at.date() if eff_at else None
                    same_day = (
                        existing_date is None
                        or incoming_date is None
                        or existing_date == incoming_date
                    )
                    val_differs = (
                        val_num is not None
                        and vr.numeric_value is not None
                        and vr.numeric_value != val_num
                    ) or (raw_unit is not None and vr.unit and vr.unit != raw_unit)
                    if same_day and val_differs:
                        dup_status = InboundDuplicateStatus.CONFLICTING_MEASUREMENT
                        conflicting_id = vr.id
                        conflict_summary = {
                            "existing_result_id": str(vr.id),
                            "existing_numeric_value": (
                                str(vr.numeric_value) if vr.numeric_value is not None else None
                            ),
                            "existing_unit": vr.unit,
                            "incoming_numeric_value": (
                                str(val_num) if val_num is not None else None
                            ),
                            "incoming_unit": raw_unit,
                        }
                        break

            elif rtype == "DiagnosticReport" and matched_pid is not None and ext_id:
                existing_rpt = session.scalar(
                    select(LaboratoryReport).where(
                        LaboratoryReport.organization_id == job.organization_id,
                        LaboratoryReport.patient_id == matched_pid,
                        LaboratoryReport.report_code == f"FHIR-{ext_id}"[:80],
                    )
                )
                if existing_rpt is not None:
                    dup_status = InboundDuplicateStatus.REPEATED_REPORT
                    conflict_summary = {"existing_report_id": str(existing_rpt.id)}

            if rtype in {"Observation", "DiagnosticReport"} and (
                match_status == PatientMatchStatus.MATCHED_VERIFIED_IDENTIFIER
                and consent_ok
                and dup_status == InboundDuplicateStatus.UNIQUE
            ):
                item_status = InboundIngestionStatus.AWAITING_REVIEW
                needs_clinician_review = True
            else:
                item_status = InboundIngestionStatus.QUARANTINED

            item = InboundFhirQuarantineItem(
                ingestion_job_id=job.id,
                organization_id=job.organization_id,
                integration_id=job.integration_id,
                resource_type=rtype,
                external_resource_id=ext_id,
                external_identifier_system=ident_sys,
                external_identifier_value=ident_val,
                external_version_id=ext_ver,
                source_resource_hash=res_hash,
                encrypted_resource_json=enc_res,
                matched_patient_id=matched_pid,
                patient_match_status=match_status,
                patient_match_notes_json=match_notes,
                consent_verified=consent_ok,
                duplicate_status=dup_status,
                conflicting_test_result_id=conflicting_id,
                conflict_summary_json=conflict_summary,
                raw_code_system=raw_sys,
                raw_code=raw_code,
                raw_display_name=raw_disp,
                effective_at=eff_at,
                source_report_reference=src_report_ref,
                raw_value_numeric=val_num,
                raw_value_text=val_txt,
                raw_unit=raw_unit,
                reference_low=ref_low,
                reference_high=ref_high,
                reference_range_text=ref_text,
                printed_flag=printed_flag,
                mapped_parameter_id=mapped_param_id,
                mapping_status=mapping_status,
                mapping_confidence=mapping_conf,
                validation_status="valid" if outcome.validation_report.valid else "warnings",
                validation_issues_json=[
                    {"severity": i.severity, "code": i.code, "location": i.location}
                    for i in outcome.validation_report.issues[:10]
                ],
                provenance_json={
                    "ingestion_identifier": job.ingestion_identifier,
                    "source_integration_id": str(integration.id),
                    "source_fhir_base_url": integration.fhir_base_url,
                    "received_at": job.received_at.isoformat(),
                },
                review_status=item_status,
            )
            session.add(item)

        job.status = (
            InboundIngestionStatus.AWAITING_REVIEW
            if needs_clinician_review
            else InboundIngestionStatus.QUARANTINED
        )
        job.completed_at = now
        duration_ms = max(
            int((now - ensure_utc(job.received_at)).total_seconds() * 1000),
            0,
        )
        AuditRepository(session).record(
            actor_user_id=job.submitted_by_user_id,
            organization_id=job.organization_id,
            actor_role="celery_worker",
            action="inbound.quarantined",
            resource_type="inbound_fhir_ingestion_job",
            resource_id=str(job.id),
            outcome="success",
            metadata_json={
                "ingestion_identifier": job.ingestion_identifier,
                "status": job.status.value,
                "resource_count": len(outcome.resources),
                "processing_duration_ms": duration_ms,
            },
        )
        session.commit()
        logger.info(
            "Inbound FHIR quarantine staging completed",
            extra={
                "extra_data": {
                    "ingestion_job_id": str(job.id),
                    "status": job.status.value,
                    "resource_count": len(outcome.resources),
                    "duration_ms": duration_ms,
                }
            },
        )
        return _to_job_response(job)
    finally:
        if own_session:
            session.close()


def list_inbound_jobs(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    status_filter: InboundIngestionStatus | None = None,
    integration_id: uuid.UUID | None = None,
    offset: int = 0,
    limit: int = 25,
    ip_address_hash: str | None = None,
) -> InboundJobListResponse:
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INBOUND_VIEW_ROLES,
        ip_address_hash=ip_address_hash,
    )
    rows, total = InboundFhirRepository(db).list_jobs_for_organization(
        organization_id=org_ctx.organization.id,
        status_filter=status_filter,
        integration_id=integration_id,
        offset=offset,
        limit=limit,
    )
    return InboundJobListResponse(items=[_to_job_response(r) for r in rows], total=total)


def list_inbound_quarantine_items(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    review_status: InboundIngestionStatus | None = None,
    patient_match_status: PatientMatchStatus | None = None,
    resource_type: str | None = None,
    integration_id: uuid.UUID | None = None,
    offset: int = 0,
    limit: int = 50,
    ip_address_hash: str | None = None,
) -> InboundQuarantineItemListResponse:
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INBOUND_VIEW_ROLES,
        ip_address_hash=ip_address_hash,
    )
    rows, total = InboundFhirRepository(db).list_items_for_organization(
        organization_id=org_ctx.organization.id,
        review_status=review_status,
        patient_match_status=patient_match_status,
        resource_type=resource_type,
        integration_id=integration_id,
        offset=offset,
        limit=limit,
    )
    int_ids = {r.integration_id for r in rows}
    names_map: dict[uuid.UUID, str] = {}
    if int_ids:
        for row_int in db.scalars(
            select(ExternalFhirIntegration).where(ExternalFhirIntegration.id.in_(int_ids))
        ).all():
            names_map[row_int.id] = row_int.name

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="inbound.quarantine_listed",
        resource_type="inbound_fhir_quarantine_item",
        resource_id=str(org_ctx.organization.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"item_count": len(rows)},
    )
    db.commit()
    return InboundQuarantineItemListResponse(
        items=[
            _to_item_response(r, integration_name=names_map.get(r.integration_id))
            for r in rows
        ],
        total=total,
    )


def get_inbound_item_detail(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    organization_id: uuid.UUID,
    item_id: uuid.UUID,
    ip_address_hash: str | None = None,
) -> InboundQuarantineItemDetailResponse:
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INBOUND_CLINICAL_APPROVE_ROLES,
        ip_address_hash=ip_address_hash,
    )
    item = InboundFhirRepository(db).get_item_by_id(item_id)
    if item is None or item.organization_id != org_ctx.organization.id:
        raise AppError(
            "Quarantined FHIR item not found in this organization.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="inbound_item_not_found",
        )

    decrypted_json: dict[str, Any] | None = None
    if item.encrypted_resource_json:
        raw_str, _ = decrypt_quarantine_payload_with_key_id(
            item.encrypted_resource_json,
            master_key=settings.effective_inbound_quarantine_encryption_key,
            active_key_id=settings.effective_inbound_quarantine_encryption_key_id,
            previous_keys=settings.effective_inbound_quarantine_previous_keys,
            fallback_integration_key=settings.integration_secret_encryption_key,
            fallback_integration_key_id=settings.integration_secret_encryption_key_id,
            fallback_integration_previous_keys=settings.integration_previous_encryption_keys,
        )
        decrypted_json = json.loads(raw_str)

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="inbound.quarantine_viewed",
        resource_type="inbound_fhir_quarantine_item",
        resource_id=str(item.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"resource_type": item.resource_type},
    )
    db.commit()
    integration = IntegrationRepository(db).get_by_id(item.integration_id)
    base = _to_item_response(
        item, integration_name=integration.name if integration else None
    )
    return InboundQuarantineItemDetailResponse(
        **base.model_dump(), decrypted_resource_json=decrypted_json
    )


def link_quarantine_item_patient(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    item_id: uuid.UUID,
    request: InboundMatchPatientRequest,
    ip_address_hash: str | None = None,
) -> InboundQuarantineItemResponse:
    """Manually bind an unmatched/ambiguous quarantined item to a consented org patient."""
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INBOUND_CLINICAL_APPROVE_ROLES,
        ip_address_hash=ip_address_hash,
    )
    item = InboundFhirRepository(db).get_item_for_update(item_id)
    if item is None or item.organization_id != org_ctx.organization.id:
        raise AppError(
            "Quarantined FHIR item not found in this organization.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="inbound_item_not_found",
        )
    if item.review_status in {InboundIngestionStatus.APPROVED, InboundIngestionStatus.REJECTED}:
        raise AppError(
            "Cannot modify patient linkage after clinical decision is finalized.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="inbound_item_finalized",
        )

    # Verify target patient is actively linked AND has consent inside THIS organization
    authorized = authorize_patient_clinical_access(
        db,
        current_user=current_user,
        organization_id=org_ctx.organization.id,
        patient_id=request.patient_id,
        required_org_roles=INBOUND_CLINICAL_APPROVE_ROLES,
        purpose=DEFAULT_ANALYTICS_PURPOSE,
        operation="inbound_manual_patient_match",
        ip_address_hash=ip_address_hash,
    )
    # Re-lock item inside the mutation transaction since authorize_patient_clinical_access commits.
    item = InboundFhirRepository(db).get_item_for_update(item_id)
    if item is None or item.organization_id != org_ctx.organization.id:
        raise AppError(
            "Quarantined FHIR item not found in this organization.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="inbound_item_not_found",
        )
    if item.review_status in {InboundIngestionStatus.APPROVED, InboundIngestionStatus.REJECTED}:
        raise AppError(
            "Cannot modify patient linkage after clinical decision is finalized.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="inbound_item_finalized",
        )
    item.matched_patient_id = authorized.patient.id
    item.patient_match_status = PatientMatchStatus.MANUAL_LINKED
    item.consent_verified = True
    item.patient_match_notes_json = {
        **(item.patient_match_notes_json or {}),
        "manually_linked_by_user_id": str(current_user.id),
        "manual_notes": request.notes,
    }
    if item.resource_type in {"Observation", "DiagnosticReport"}:
        item.review_status = InboundIngestionStatus.AWAITING_REVIEW

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="inbound.patient_matched",
        resource_type="inbound_fhir_quarantine_item",
        resource_id=str(item.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"patient_id": str(authorized.patient.id)},
    )
    db.commit()
    db.refresh(item)
    return _to_item_response(item)


def approve_quarantine_item(
    db: Session,
    *,
    settings: Settings | None = None,
    current_user: User,
    organization_id: uuid.UUID,
    item_id: uuid.UUID,
    request: InboundReviewDecisionRequest,
    ip_address_hash: str | None = None,
) -> InboundQuarantineItemResponse:
    """Explicit clinician/lab-staff approval promoting Observation/DiagnosticReport safely."""
    active_settings = settings or get_settings()
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INBOUND_CLINICAL_APPROVE_ROLES,
        ip_address_hash=ip_address_hash,
    )
    item = InboundFhirRepository(db).get_item_for_update(item_id)
    if item is None or item.organization_id != org_ctx.organization.id:
        raise AppError(
            "Quarantined FHIR item not found in this organization.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="inbound_item_not_found",
        )
    if item.review_status == InboundIngestionStatus.APPROVED:
        return _to_item_response(item)
    if item.review_status == InboundIngestionStatus.REJECTED:
        raise AppError(
            "Rejected inbound FHIR items cannot be approved.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="inbound_item_rejected",
        )
    if item.resource_type not in {"Observation", "DiagnosticReport", "DocumentReference"}:
        raise AppError(
            f"Administrative resource '{item.resource_type}' does not promote into lab results.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="inbound_resource_not_clinical_approval_eligible",
        )

    integration = IntegrationRepository(db).get_by_id(item.integration_id)
    if (
        integration is None
        or not integration.is_active
        or not integration.inbound_enabled
        or integration.tokens_revoked_at is not None
    ):
        raise AppError(
            "Cannot approve item from a disabled or revoked external integration.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="inbound_integration_revoked",
        )

    if item.matched_patient_id is None or item.patient_match_status not in {
        PatientMatchStatus.MATCHED_VERIFIED_IDENTIFIER,
        PatientMatchStatus.MANUAL_LINKED,
    }:
        raise AppError(
            "Patient identity must be verified and matched before clinical approval.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="inbound_patient_match_required",
        )

    # Mandatory revalidation of patient linkage & active non-revoked consent right before promotion!
    authorized = authorize_patient_clinical_access(
        db,
        current_user=current_user,
        organization_id=org_ctx.organization.id,
        patient_id=item.matched_patient_id,
        required_org_roles=INBOUND_CLINICAL_APPROVE_ROLES,
        purpose=DEFAULT_ANALYTICS_PURPOSE,
        operation="inbound_quarantine_approve",
        ip_address_hash=ip_address_hash,
    )
    # Re-acquire FOR UPDATE row lock AFTER authorize_patient_clinical_access() (which commits
    # the access audit event) so concurrent clinician approvals serialize strictly on the row.
    item = InboundFhirRepository(db).get_item_for_update(item_id)
    if item is None or item.organization_id != org_ctx.organization.id:
        raise AppError(
            "Quarantined FHIR item not found in this organization.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="inbound_item_not_found",
        )
    if item.review_status == InboundIngestionStatus.APPROVED:
        return _to_item_response(item, integration_name=integration.name)
    if item.review_status == InboundIngestionStatus.REJECTED:
        raise AppError(
            "Rejected inbound FHIR items cannot be approved.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="inbound_item_rejected",
        )
    now = datetime.now(UTC)

    param_id = request.override_parameter_id or item.mapped_parameter_id
    if request.override_parameter_id is not None:
        param_row = db.get(TestParameter, request.override_parameter_id)
        if (
            param_row is None
            or not param_row.is_active
            or param_row.organization_id not in (None, org_ctx.organization.id)
        ):
            raise AppError(
                "Requested override parameter does not exist.",
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="parameter_not_found",
            )
        item.mapped_parameter_id = param_row.id
        item.mapping_status = "manual_override"

    if item.resource_type == "Observation":
        report_code = f"FHIR-IN-{str(item.ingestion_job_id)[:8]}-{str(item.id)[:6]}".upper()
        report = LaboratoryReport(
            patient_id=authorized.patient.id,
            organization_id=org_ctx.organization.id,
            lab_name=integration.name[:180],
            report_code=report_code[:80],
            reported_at=item.effective_at or now,
            validation_status=ReportValidationStatus.VALIDATED,
            reviewed_by_user_id=current_user.id,
            notes=(
                "Promoted from quarantined inbound HL7 FHIR R4 Observation after clinician review."
            ),
        )
        db.add(report)
        db.flush()

        # Preserve verbatim values & units — zero silent coercion or overwritten verified results!
        flag_val = ResultFlag.NORMAL
        if item.raw_value_numeric is not None and item.reference_high is not None:
            if item.raw_value_numeric > item.reference_high:
                flag_val = ResultFlag.HIGH
        if item.raw_value_numeric is not None and item.reference_low is not None:
            if item.raw_value_numeric < item.reference_low:
                flag_val = ResultFlag.LOW

        result = TestResult(
            report_id=report.id,
            parameter_id=param_id,
            raw_parameter_name=(
                item.raw_display_name or item.raw_code or "External FHIR Observation"
            )[:160],
            numeric_value=item.raw_value_numeric,
            text_value=item.raw_value_text,
            unit=item.raw_unit or "",
            original_value_text=(
                str(item.raw_value_numeric)
                if item.raw_value_numeric is not None
                else item.raw_value_text
            ),
            original_numeric_value=item.raw_value_numeric,
            original_unit=item.raw_unit,
            unit_conversion_applied=False,
            conversion_provenance_json={
                "source": "inbound_fhir_quarantine",
                "integration_id": str(integration.id),
                "ingestion_job_id": str(item.ingestion_job_id),
                "quarantine_item_id": str(item.id),
                "external_resource_id": item.external_resource_id,
                "external_version_id": item.external_version_id,
                "source_report_reference": item.source_report_reference,
                "raw_code_system": item.raw_code_system,
                "raw_code": item.raw_code,
                "mapping_status": item.mapping_status,
                "approved_by_user_id": str(current_user.id),
            },
            reference_low=item.reference_low,
            reference_high=item.reference_high,
            reference_range_text=item.reference_range_text,
            printed_flag=item.printed_flag,
            flag=flag_val,
            is_verified=True,
            approved_by_user_id=current_user.id,
            approved_at=now,
        )
        db.add(result)
        db.flush()
        item.approved_report_id = report.id
        item.approved_test_result_id = result.id

    elif item.resource_type == "DiagnosticReport":
        # Fail closed if the quarantined payload was already purged prior to review.
        if not item.encrypted_resource_json:
            raise AppError(
                "Quarantined DiagnosticReport payload has been purged and cannot be approved.",
                status_code=status.HTTP_410_GONE,
                error_code="inbound_quarantine_payload_purged",
            )
        raw_rpt, _ = decrypt_quarantine_payload_with_key_id(
            item.encrypted_resource_json,
            master_key=active_settings.effective_inbound_quarantine_encryption_key,
            active_key_id=active_settings.effective_inbound_quarantine_encryption_key_id,
            previous_keys=active_settings.effective_inbound_quarantine_previous_keys,
            fallback_integration_key=active_settings.integration_secret_encryption_key,
            fallback_integration_key_id=active_settings.integration_secret_encryption_key_id,
            fallback_integration_previous_keys=(
                active_settings.integration_previous_encryption_keys
            ),
        )
        dec_report: dict[str, Any] = json.loads(raw_rpt)

        linked_obs_ext_ids: list[str] = []
        result_refs = dec_report.get("result")
        if isinstance(result_refs, list):
            for ref_obj in result_refs:
                if not isinstance(ref_obj, dict) or not isinstance(ref_obj.get("reference"), str):
                    continue
                ref_s = ref_obj["reference"].strip()
                obs_ext = (
                    ref_s.split("Observation/", 1)[1].strip()
                    if ref_s.startswith("Observation/")
                    else ref_s
                )
                if obs_ext:
                    linked_obs_ext_ids.append(obs_ext)

        if linked_obs_ext_ids:
            related_obs = list(
                db.scalars(
                    select(InboundFhirQuarantineItem).where(
                        InboundFhirQuarantineItem.organization_id == org_ctx.organization.id,
                        InboundFhirQuarantineItem.integration_id == item.integration_id,
                        InboundFhirQuarantineItem.resource_type == "Observation",
                        InboundFhirQuarantineItem.external_resource_id.in_(linked_obs_ext_ids),
                    )
                ).all()
            )
            by_ext_obs = {r.external_resource_id: r for r in related_obs}
            missing_or_rejected = [
                oid
                for oid in linked_obs_ext_ids
                if oid not in by_ext_obs
                or by_ext_obs[oid].review_status != InboundIngestionStatus.APPROVED
                or by_ext_obs[oid].matched_patient_id != authorized.patient.id
            ]
            if missing_or_rejected:
                raise AppError(
                    "DiagnosticReport references Observation entries that are missing, "
                    "rejected, mismatched, or not yet approved.",
                    status_code=status.HTTP_409_CONFLICT,
                    error_code="inbound_report_missing_observations",
                )

        report_code = (
            f"FHIR-{item.external_resource_id or str(item.id)[:8]}"
        )[:80]
        existing_rpt = db.scalar(
            select(LaboratoryReport).where(
                LaboratoryReport.organization_id == org_ctx.organization.id,
                LaboratoryReport.patient_id == authorized.patient.id,
                LaboratoryReport.report_code == report_code,
            )
        )
        if existing_rpt is not None:
            report_code = f"{report_code[:68]}-{str(item.id)[:8]}"
        report = LaboratoryReport(
            patient_id=authorized.patient.id,
            organization_id=org_ctx.organization.id,
            lab_name=integration.name[:180],
            report_code=report_code,
            reported_at=item.effective_at or now,
            validation_status=ReportValidationStatus.VALIDATED,
            reviewed_by_user_id=current_user.id,
            notes=(
                "Promoted from quarantined inbound HL7 FHIR R4 DiagnosticReport "
                f"(source_ext_id={item.external_resource_id or 'none'}, "
                f"version={item.external_version_id or 'unspecified'}, "
                f"job={item.ingestion_job_id})."
            )[:500],
        )
        db.add(report)
        db.flush()
        item.approved_report_id = report.id

    else:
        # DocumentReference promotion: inspect inline base64 data & fail closed on malware scan.
        if not item.encrypted_resource_json:
            raise AppError(
                "Quarantined DocumentReference payload has been purged and cannot be approved.",
                status_code=status.HTTP_410_GONE,
                error_code="inbound_quarantine_payload_purged",
            )
        raw_doc_json, _ = decrypt_quarantine_payload_with_key_id(
            item.encrypted_resource_json,
            master_key=active_settings.effective_inbound_quarantine_encryption_key,
            active_key_id=active_settings.effective_inbound_quarantine_encryption_key_id,
            previous_keys=active_settings.effective_inbound_quarantine_previous_keys,
            fallback_integration_key=active_settings.integration_secret_encryption_key,
            fallback_integration_key_id=active_settings.integration_secret_encryption_key_id,
            fallback_integration_previous_keys=(
                active_settings.integration_previous_encryption_keys
            ),
        )
        dec_doc: dict[str, Any] = json.loads(raw_doc_json)

        attachment_bytes = json.dumps(
            {
                "resourceType": "DocumentReference",
                "quarantine_item_id": str(item.id),
                "external_resource_id": item.external_resource_id,
                "source_resource_hash": item.source_resource_hash,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        att_mime = "application/fhir+json"
        att_filename = "external_fhir_reference.json"

        ext_map = {
            "application/pdf": ".pdf",
            "text/plain": ".txt",
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "application/fhir+json": ".json",
            "application/json": ".json",
        }
        contents = dec_doc.get("content")
        has_inline_attachment_data = False
        if isinstance(contents, list) and contents and isinstance(contents[0], dict):
            att = contents[0].get("attachment")
            if isinstance(att, dict):
                if isinstance(att.get("contentType"), str) and att["contentType"].strip():
                    att_mime = att["contentType"].split(";", 1)[0].strip().lower()
                if isinstance(att.get("title"), str) and att["title"].strip():
                    att_filename = att["title"].strip()[:120]
                if isinstance(att.get("data"), str) and att["data"].strip():
                    has_inline_attachment_data = True
                    try:
                        attachment_bytes = base64.b64decode(att["data"].strip(), validate=True)
                    except (binascii.Error, ValueError) as exc:
                        raise AppError(
                            "Quarantined DocumentReference attachment contains malformed base64.",
                            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                            error_code="inbound_invalid_attachment",
                        ) from exc

        # Enforce file size, magic-byte/script safety, filename hygiene, and org storage quota.
        if len(attachment_bytes) > active_settings.document_max_file_size_bytes:
            raise AppError(
                f"Attachment exceeds maximum allowed document size "
                f"({active_settings.document_max_file_size_bytes} bytes).",
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                error_code="file_too_large",
            )
        validate_inbound_attachment_bytes(decoded=attachment_bytes, declared_mime=att_mime)
        if not PurePosixPath(att_filename).suffix and att_mime in ext_map:
            att_filename = f"{att_filename}{ext_map[att_mime]}"
        att_filename, att_ext_lower = sanitize_original_filename(att_filename)
        if att_mime in MIME_CANONICAL_ALIASES:
            canonical_att_mime = MIME_CANONICAL_ALIASES[att_mime]
            if att_ext_lower not in ALLOWED_MIME_EXTENSIONS[canonical_att_mime]:
                raise AppError(
                    "Attachment filename extension does not match its content type.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                    error_code="file_extension_mismatch",
                )
            att_mime = canonical_att_mime

        check_organization_upload_quota(
            db,
            settings=active_settings,
            authorized=authorized,
            current_user=current_user,
            incoming_bytes=len(attachment_bytes),
            ip_address_hash=ip_address_hash,
        )
        if has_inline_attachment_data:
            # Fail closed in staging/prod if malware scanner is unconfigured or unavailable.
            scan_document_bytes_or_reject(
                data=attachment_bytes,
                original_filename=att_filename,
                settings=active_settings,
            )

        doc_id = uuid.uuid4()
        storage = get_document_storage(active_settings)
        stored_doc = storage.put_bytes(
            organization_id=org_ctx.organization.id,
            patient_id=authorized.patient.id,
            document_id=doc_id,
            extension=ext_map.get(att_mime, ".bin"),
            data=attachment_bytes,
        )
        try:
            doc_row = MedicalDocument(
                id=doc_id,
                organization_id=org_ctx.organization.id,
                patient_id=authorized.patient.id,
                uploaded_by_user_id=current_user.id,
                document_type=DocumentType.OTHER,
                document_category=DocumentCategory.LABORATORY_REPORT,
                document_date=item.effective_at.date() if item.effective_at else None,
                description=(
                    item.raw_display_name
                    or f"External FHIR Document {item.external_resource_id or ''}"
                ).strip()[:1000],
                original_filename=att_filename,
                mime_type=att_mime,
                file_size_bytes=stored_doc.size_bytes,
                storage_provider=stored_doc.storage_provider,
                object_storage_bucket=stored_doc.bucket,
                object_storage_key=stored_doc.object_key,
                sha256_checksum=stored_doc.sha256_checksum,
            )
            db.add(doc_row)
            db.flush()
        except Exception:
            try:
                storage.delete_object(object_key=stored_doc.object_key)
            except Exception:
                pass
            raise
        item.approved_document_id = doc_row.id

    item.consent_verified = True
    item.review_status = InboundIngestionStatus.APPROVED
    item.reviewed_by_user_id = current_user.id
    item.reviewed_at = now
    item.review_notes = request.notes
    item.provenance_json = {
        **(item.provenance_json or {}),
        "approved_by_user_id": str(current_user.id),
        "approved_at": now.isoformat(),
    }

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="inbound.approved",
        resource_type="inbound_fhir_quarantine_item",
        resource_id=str(item.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "patient_id": str(authorized.patient.id),
            "fhir_resource_type": item.resource_type,
            "approved_test_result_id": (
                str(item.approved_test_result_id) if item.approved_test_result_id else None
            ),
            "approved_report_id": (
                str(item.approved_report_id) if item.approved_report_id else None
            ),
        },
    )
    db.commit()
    db.refresh(item)
    return _to_item_response(item, integration_name=integration.name)


def reject_quarantine_item(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    item_id: uuid.UUID,
    request: InboundReviewDecisionRequest,
    ip_address_hash: str | None = None,
) -> InboundQuarantineItemResponse:
    """Explicitly reject a quarantined FHIR item so it never enters verified patient records."""
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INBOUND_CLINICAL_APPROVE_ROLES,
        ip_address_hash=ip_address_hash,
    )
    item = InboundFhirRepository(db).get_item_for_update(item_id)
    if item is None or item.organization_id != org_ctx.organization.id:
        raise AppError(
            "Quarantined FHIR item not found in this organization.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="inbound_item_not_found",
        )
    if item.review_status == InboundIngestionStatus.APPROVED:
        raise AppError(
            "Already approved items cannot be rejected.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="inbound_item_already_approved",
        )

    now = datetime.now(UTC)
    item.review_status = InboundIngestionStatus.REJECTED
    item.reviewed_by_user_id = current_user.id
    item.reviewed_at = now
    item.review_notes = request.notes
    item.rejection_reason = request.rejection_reason or "Rejected during clinician review."

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="inbound.rejected",
        resource_type="inbound_fhir_quarantine_item",
        resource_id=str(item.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"fhir_resource_type": item.resource_type},
    )
    db.commit()
    db.refresh(item)
    return _to_item_response(item)


def request_additional_review(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID,
    item_id: uuid.UUID,
    request: InboundReviewDecisionRequest,
    ip_address_hash: str | None = None,
) -> InboundQuarantineItemResponse:
    """Flag a quarantined FHIR item for additional clinician review without approving it."""
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INBOUND_CLINICAL_APPROVE_ROLES,
        ip_address_hash=ip_address_hash,
    )
    item = InboundFhirRepository(db).get_item_for_update(item_id)
    if item is None or item.organization_id != org_ctx.organization.id:
        raise AppError(
            "Quarantined FHIR item not found in this organization.",
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="inbound_item_not_found",
        )
    if item.review_status in {InboundIngestionStatus.APPROVED, InboundIngestionStatus.REJECTED}:
        raise AppError(
            "Finalized items cannot be returned to review.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="inbound_item_finalized",
        )

    item.review_status = InboundIngestionStatus.QUARANTINED
    item.review_notes = request.notes or "Escalated for secondary clinician review."
    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="inbound.review_requested",
        resource_type="inbound_fhir_quarantine_item",
        resource_id=str(item.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"fhir_resource_type": item.resource_type},
    )
    db.commit()
    db.refresh(item)
    return _to_item_response(item)


def recover_stalled_inbound_jobs(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    organization_id: uuid.UUID,
    ip_address_hash: str | None = None,
    stale_seconds: int = 180,
) -> InboundRecoveryResponse:
    """Safely re-dispatch stalled or un-queued inbound ingestion jobs via SKIP LOCKED."""
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INTEGRATION_MANAGE_ROLES,
        ip_address_hash=ip_address_hash,
    )
    now = datetime.now(UTC)
    stale_before = now - timedelta(seconds=stale_seconds)
    jobs = InboundFhirRepository(db).list_stalled_jobs_for_update(
        organization_id=org_ctx.organization.id,
        stale_before=stale_before,
    )
    recovered = 0
    failed_exhausted = 0
    to_dispatch: list[uuid.UUID] = []
    for job in jobs:
        if job.attempt_count > job.max_retries:
            job.status = InboundIngestionStatus.FAILED
            job.last_error_category = "max_retries_exhausted"
            job.last_error_message_safe = "Inbound staging exceeded maximum allowed retries."
            job.completed_at = now
            failed_exhausted += 1
        else:
            job.celery_task_id = None
            job.last_error_category = "recovered_stalled_dispatch"
            recovered += 1
            to_dispatch.append(job.id)

    AuditRepository(db).record(
        actor_user_id=current_user.id,
        organization_id=org_ctx.organization.id,
        actor_role=org_ctx.membership.role.value,
        action="inbound.recovery_run",
        resource_type="inbound_fhir_ingestion_job",
        resource_id=str(org_ctx.organization.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={"recovered_count": recovered, "failed_exhausted_count": failed_exhausted},
    )
    db.commit()

    for jid in to_dispatch:
        try:
            async_res = celery_app.send_task(
                "labsense.integration.process_inbound_fhir",
                args=[str(jid)],
                queue=settings.celery_task_default_queue,
            )
            row = InboundFhirRepository(db).get_job_for_update(jid)
            if row is not None:
                row.celery_task_id = str(async_res.id) if async_res.id else None
                db.commit()
        except Exception as exc:
            logger.warning(
                "Stalled inbound recovery re-dispatch failed",
                extra={"extra_data": {"ingestion_job_id": str(jid), "error": type(exc).__name__}},
            )

    return InboundRecoveryResponse(
        recovered_count=recovered,
        failed_exhausted_count=failed_exhausted,
    )


def get_inbound_operations_summary(
    db: Session,
    *,
    settings: Settings,
    current_user: User,
    organization_id: uuid.UUID,
    ip_address_hash: str | None = None,
) -> InboundOperationsSummaryResponse:
    """Return non-PHI inbound quarantine metrics, scanner health, and worker/Beat status."""
    org_ctx = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=INBOUND_VIEW_ROLES,
        ip_address_hash=ip_address_hash,
    )
    since_24h = datetime.now(UTC) - timedelta(hours=24)
    metrics = InboundFhirRepository(db).summarize_organization_operations(
        organization_id=org_ctx.organization.id,
        since_24h=since_24h,
    )
    scanner_active, scanner_status = probe_malware_scanner_status(settings)
    worker_probe = inspect_celery_worker_status(settings)
    return InboundOperationsSummaryResponse(
        organization_id=org_ctx.organization.id,
        jobs_received_total=int(metrics["jobs_received_total"]),  # type: ignore[arg-type]
        jobs_validated=int(metrics["jobs_validated"]),  # type: ignore[arg-type]
        jobs_quarantined=int(metrics["jobs_quarantined"]),  # type: ignore[arg-type]
        jobs_awaiting_review=int(metrics["jobs_awaiting_review"]),  # type: ignore[arg-type]
        jobs_failed=int(metrics["jobs_failed"]),  # type: ignore[arg-type]
        jobs_retrying=int(metrics["jobs_retrying"]),  # type: ignore[arg-type]
        items_quarantined=int(metrics["items_quarantined"]),  # type: ignore[arg-type]
        items_awaiting_review=int(metrics["items_awaiting_review"]),  # type: ignore[arg-type]
        items_approved=int(metrics["items_approved"]),  # type: ignore[arg-type]
        items_rejected=int(metrics["items_rejected"]),  # type: ignore[arg-type]
        auth_failures_24h=int(metrics["auth_failures_24h"]),  # type: ignore[arg-type]
        validation_failures_24h=int(metrics["validation_failures_24h"]),  # type: ignore[arg-type]
        avg_processing_duration_ms=metrics["avg_processing_duration_ms"],  # type: ignore[arg-type]
        latest_processing_duration_ms=metrics["latest_processing_duration_ms"],  # type: ignore[arg-type]
        last_recovery_run_at=metrics["last_recovery_run_at"],  # type: ignore[arg-type]
        last_recovery_summary=metrics["last_recovery_summary"],  # type: ignore[arg-type]
        last_retention_cleanup_at=metrics["last_retention_cleanup_at"],  # type: ignore[arg-type]
        last_retention_summary=metrics["last_retention_summary"],  # type: ignore[arg-type]
        malware_scanner_active=scanner_active,
        malware_scanner_status=scanner_status,
        redis_broker_connected=worker_probe.broker_reachable,
        celery_worker_available=worker_probe.worker_available,
        celery_worker_count=worker_probe.active_workers,
        retention_beat_enabled=settings.maintenance_cleanup_enabled,
    )
