"""Centralized multi-tenant and patient-consent authorization enforcement."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import status
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.models.consent import ConsentStatus, PatientConsent
from app.models.organization import (
    MembershipStatus,
    Organization,
    OrganizationMembership,
    OrganizationRole,
    OrganizationStatus,
    PatientOrganization,
    PatientOrganizationStatus,
)
from app.models.patient import Patient
from app.models.user import User
from app.repositories.audit_repository import AuditRepository
from app.repositories.consent_repository import ConsentRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.patient_repository import PatientRepository

# Canonical consent purposes and strict endpoint/operation allowlists.
# "clinical_review" is preserved explicitly as a documented backward-compatibility
# clinical review scope for existing tenant consents; narrower domain purposes fail
# closed when used on unrelated clinical endpoints.
CANONICAL_CONSENT_PURPOSES: frozenset[str] = frozenset(
    {
        "clinical_review",
        "patient_identity",
        "document_management",
        "medical_records_view",
        "ocr_extraction",
        "lab_analytics",
        "ai_summary",
        "report_generation",
        "fhir_export",
        "external_data_sharing",
        "inbound_fhir_ingestion",
    }
)

_DOCUMENT_PURPOSES: frozenset[str] = frozenset(
    {"clinical_review", "document_management", "medical_records_view"}
)
_OCR_PURPOSES: frozenset[str] = frozenset(
    {"clinical_review", "ocr_extraction", "document_management", "medical_records_view"}
)
_PATIENT_IDENTITY_PURPOSES: frozenset[str] = frozenset(
    {"clinical_review", "patient_identity", "medical_records_view"}
)
_ANALYTICS_PURPOSES: frozenset[str] = frozenset({"clinical_review", "lab_analytics"})
_AI_SUMMARY_PURPOSES: frozenset[str] = frozenset(
    {"clinical_review", "lab_analytics", "ai_summary"}
)
_REPORT_PURPOSES: frozenset[str] = frozenset(
    {"clinical_review", "lab_analytics", "report_generation"}
)
_FHIR_EXPORT_PURPOSES: frozenset[str] = frozenset(
    {"clinical_review", "fhir_export", "external_data_sharing"}
)
_INBOUND_FHIR_PURPOSES: frozenset[str] = frozenset(
    {"clinical_review", "inbound_fhir_ingestion"}
)

OPERATION_ALLOWED_CONSENT_PURPOSES: dict[str, frozenset[str]] = {
    "patient.profile.read": _PATIENT_IDENTITY_PURPOSES,
    "patient.summary.read": _PATIENT_IDENTITY_PURPOSES,
    "document.upload": _DOCUMENT_PURPOSES,
    "document.upload.complete": _DOCUMENT_PURPOSES,
    "document.list": _DOCUMENT_PURPOSES,
    "document.view": _DOCUMENT_PURPOSES,
    "document.download": _DOCUMENT_PURPOSES,
    "document.preview": _DOCUMENT_PURPOSES,
    "document.archive": _DOCUMENT_PURPOSES,
    "ocr.process": _OCR_PURPOSES,
    "ocr.status.read": _OCR_PURPOSES,
    "ocr.results.list": _OCR_PURPOSES,
    "ocr.candidate.edit": _OCR_PURPOSES,
    "ocr.candidate.mapping": _OCR_PURPOSES,
    "ocr.candidate.approve": _OCR_PURPOSES,
    "ocr.candidate.reject": _OCR_PURPOSES,
    "ocr.job.retry": _OCR_PURPOSES,
    "ocr.execute": _OCR_PURPOSES,
    "analytics.overview.read": _ANALYTICS_PURPOSES,
    "analytics.biomarker.read": _ANALYTICS_PURPOSES,
    "analytics.results.list": _ANALYTICS_PURPOSES,
    "ai_summary.generate": _AI_SUMMARY_PURPOSES,
    "ai_summary.list": _AI_SUMMARY_PURPOSES,
    "ai_summary.read": _AI_SUMMARY_PURPOSES,
    "ai_summary.delete": _AI_SUMMARY_PURPOSES,
    "report.generate": _REPORT_PURPOSES,
    "report.list": _REPORT_PURPOSES,
    "report.view": _REPORT_PURPOSES,
    "report.download": _REPORT_PURPOSES,
    "report.delete": _REPORT_PURPOSES,
    "fhir_export_patient_bundle": _FHIR_EXPORT_PURPOSES,
    "fhir_export_report_bundle": _FHIR_EXPORT_PURPOSES,
    "fhir_export_patient": _FHIR_EXPORT_PURPOSES,
    "fhir_export_diagnostic_report": _FHIR_EXPORT_PURPOSES,
    "fhir_export_observation": _FHIR_EXPORT_PURPOSES,
    "fhir_export_document_reference": _FHIR_EXPORT_PURPOSES,
    "fhir_export_consent": _FHIR_EXPORT_PURPOSES,
    "fhir_validate_payload": _FHIR_EXPORT_PURPOSES,
    "fhir_list_exports": _FHIR_EXPORT_PURPOSES,
    "integration_outbound_transfer_queue": _FHIR_EXPORT_PURPOSES,
    "integration_outbound_transfer_execute": _FHIR_EXPORT_PURPOSES,
    "integration_outbound_transfer_send_recheck": _FHIR_EXPORT_PURPOSES,
    "inbound_manual_patient_match": _INBOUND_FHIR_PURPOSES,
    "inbound_quarantine_approve": _INBOUND_FHIR_PURPOSES,
}


def ensure_utc(dt: datetime) -> datetime:
    """Normalize SQLite naive datetimes to UTC for expiration comparisons."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


@dataclass(frozen=True)
class OrganizationContext:
    """Validated tenant context pairing an authenticated user with active org membership."""

    user: User
    organization: Organization
    membership: OrganizationMembership


@dataclass(frozen=True)
class AuthorizedPatientAccess:
    """Result of full 6-step clinical authorization verification."""

    org_context: OrganizationContext
    patient: Patient
    patient_link: PatientOrganization
    consent: PatientConsent


def verify_organization_access(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID | None,
    allowed_org_roles: set[OrganizationRole] | None = None,
    ip_address_hash: str | None = None,
) -> OrganizationContext:
    """Fail-closed server-side verification of user, organization status, membership, and role."""
    audit_repo = AuditRepository(db)
    if not current_user.is_active:
        audit_repo.record(
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            action="authz.tenant_access_denied",
            resource_type="organization",
            resource_id=str(organization_id) if organization_id else None,
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "inactive_user_account"},
        )
        db.commit()
        raise AppError(
            "User account is inactive.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="inactive_user",
        )

    if organization_id is None:
        audit_repo.record(
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
            action="authz.tenant_access_denied",
            resource_type="organization",
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "missing_organization_context"},
        )
        db.commit()
        raise AppError(
            "Organization context is required.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="missing_organization_context",
        )

    org_repo = OrganizationRepository(db)
    organization = org_repo.get_by_id(organization_id)
    membership = org_repo.get_membership(current_user.id, organization_id)

    if (
        organization is None
        or organization.status != OrganizationStatus.ACTIVE
        or membership is None
        or membership.status != MembershipStatus.ACTIVE
    ):
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=organization.id if organization else None,
            actor_role=current_user.role.value,
            action="authz.tenant_access_denied",
            resource_type="organization",
            resource_id=str(organization_id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "inactive_or_missing_membership"},
        )
        db.commit()
        raise AppError(
            "You do not have active membership in this organization.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="organization_access_denied",
        )

    if allowed_org_roles is not None and membership.role not in allowed_org_roles:
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=organization.id,
            actor_role=membership.role.value,
            action="authz.org_role_denied",
            resource_type="organization",
            resource_id=str(organization.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"required_roles": sorted(r.value for r in allowed_org_roles)},
        )
        db.commit()
        raise AppError(
            "Your organization role does not permit this operation.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="insufficient_organization_role",
        )

    return OrganizationContext(
        user=current_user,
        organization=organization,
        membership=membership,
    )


def synchronize_consent_expiration(
    db: Session,
    consent: PatientConsent,
    *,
    actor_user_id: uuid.UUID | None,
    actor_role: str,
    now: datetime,
    ip_address_hash: str | None = None,
) -> bool:
    """Transition expired GRANTED consents to EXPIRED and record an audit entry."""
    if (
        consent.status == ConsentStatus.GRANTED
        and consent.expires_at is not None
        and ensure_utc(consent.expires_at) <= now
    ):
        consent.status = ConsentStatus.EXPIRED
        AuditRepository(db).record(
            actor_user_id=actor_user_id,
            organization_id=consent.organization_id,
            actor_role=actor_role,
            action="consent.expired",
            resource_type="patient_consent",
            resource_id=str(consent.id),
            outcome="expired",
            ip_address_hash=ip_address_hash,
            metadata_json={
                "patient_id": str(consent.patient_id),
                "purpose": consent.purpose,
            },
        )
        return True
    return False


def authorize_patient_clinical_access(
    db: Session,
    *,
    current_user: User,
    organization_id: uuid.UUID | None,
    patient_id: uuid.UUID,
    required_org_roles: set[OrganizationRole],
    purpose: str,
    operation: str,
    ip_address_hash: str | None = None,
) -> AuthorizedPatientAccess:
    """Enforce all 6 mandatory tenant, role, patient-link, consent, and operation checks."""
    # Steps 1-3: Authenticated user + active org membership + org-level role.
    org_context = verify_organization_access(
        db,
        current_user=current_user,
        organization_id=organization_id,
        allowed_org_roles=required_org_roles,
        ip_address_hash=ip_address_hash,
    )
    audit_repo = AuditRepository(db)
    patient_repo = PatientRepository(db)
    consent_repo = ConsentRepository(db)
    now = datetime.now(UTC)

    # Step 4: Patient exists and has an ACTIVE relationship with this organization.
    patient = patient_repo.get_active_by_id(patient_id)
    patient_link = patient_repo.get_org_link(patient_id, org_context.organization.id)
    if (
        patient is None
        or patient_link is None
        or patient_link.status != PatientOrganizationStatus.ACTIVE
    ):
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=org_context.organization.id,
            actor_role=org_context.membership.role.value,
            action="authz.patient_access_denied",
            resource_type="patient",
            resource_id=str(patient_id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={
                "reason": "patient_not_linked_to_organization",
                "operation": operation,
            },
        )
        db.commit()
        raise AppError(
            "Patient is not associated with the active organization.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="patient_not_in_organization",
        )

    # Step 5: Appropriate patient consent exists for (patient, organization, purpose) and is active.
    allowed_purposes = OPERATION_ALLOWED_CONSENT_PURPOSES.get(operation)
    normalized_purpose = purpose.strip().lower()
    if (
        allowed_purposes is None
        or normalized_purpose not in CANONICAL_CONSENT_PURPOSES
        or normalized_purpose not in allowed_purposes
    ):
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=org_context.organization.id,
            actor_role=org_context.membership.role.value,
            action="authz.patient_access_denied",
            resource_type="patient",
            resource_id=str(patient.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={
                "reason": (
                    "unsupported_clinical_operation"
                    if allowed_purposes is None
                    else "purpose_not_permitted_for_operation"
                ),
                "purpose": normalized_purpose,
                "operation": operation,
            },
        )
        db.commit()
        raise AppError(
            "Requested consent purpose is not valid or not permitted for this clinical operation.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="consent_purpose_mismatch",
        )

    consents = consent_repo.find_by_patient_org_purpose(
        patient_id=patient.id,
        organization_id=org_context.organization.id,
        purpose=normalized_purpose,
    )

    active_consent: PatientConsent | None = None
    for candidate in consents:
        was_expired = synchronize_consent_expiration(
            db,
            candidate,
            actor_user_id=current_user.id,
            actor_role=org_context.membership.role.value,
            now=now,
            ip_address_hash=ip_address_hash,
        )
        if was_expired:
            continue
        if (
            candidate.status == ConsentStatus.GRANTED
            and (candidate.expires_at is None or ensure_utc(candidate.expires_at) > now)
            and (
                candidate.granted_to_user_id is None
                or candidate.granted_to_user_id == current_user.id
            )
        ):
            active_consent = candidate
            break

    if active_consent is None:
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=org_context.organization.id,
            actor_role=org_context.membership.role.value,
            action="authz.patient_access_denied",
            resource_type="patient",
            resource_id=str(patient.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={
                "reason": "no_active_consent",
                "purpose": normalized_purpose,
                "operation": operation,
            },
        )
        db.commit()
        raise AppError(
            "Active patient consent is required for this organization and purpose.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="consent_required",
        )

    # Step 6: Operation permitted (VIEWER cannot access clinical summaries even with consent).
    if org_context.membership.role == OrganizationRole.VIEWER:
        audit_repo.record(
            actor_user_id=current_user.id,
            organization_id=org_context.organization.id,
            actor_role=org_context.membership.role.value,
            action="authz.patient_access_denied",
            resource_type="patient",
            resource_id=str(patient.id),
            outcome="denied",
            ip_address_hash=ip_address_hash,
            metadata_json={"reason": "operation_not_permitted_for_role", "operation": operation},
        )
        db.commit()
        raise AppError(
            "Requested operation is not permitted for your organization role.",
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="operation_not_permitted",
        )

    audit_repo.record(
        actor_user_id=current_user.id,
        organization_id=org_context.organization.id,
        actor_role=org_context.membership.role.value,
        action="patient.clinical_access",
        resource_type="patient",
        resource_id=str(patient.id),
        outcome="success",
        ip_address_hash=ip_address_hash,
        metadata_json={
            "purpose": normalized_purpose,
            "operation": operation,
            "consent_id": str(active_consent.id),
        },
    )
    db.commit()

    return AuthorizedPatientAccess(
        org_context=org_context,
        patient=patient,
        patient_link=patient_link,
        consent=active_consent,
    )
