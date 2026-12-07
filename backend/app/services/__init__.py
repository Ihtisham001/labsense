"""Service layer exports."""

from app.services.auth_service import (
    login_user,
    logout_session,
    refresh_session,
    register_user,
)
from app.services.authorization_service import (
    AuthorizedPatientAccess,
    OrganizationContext,
    authorize_patient_clinical_access,
    verify_organization_access,
)
from app.services.consent_service import (
    grant_patient_consent,
    list_patient_consents,
    revoke_patient_consent,
)
from app.services.document_service import (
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
from app.services.health_service import get_health_status, get_system_info
from app.services.invitation_service import (
    accept_patient_invitation,
    create_patient_invitation,
    list_organization_invitations,
    revoke_patient_invitation,
)
from app.services.ocr_service import (
    approve_extracted_candidate,
    edit_extracted_candidate,
    execute_ocr_processing_job,
    get_document_processing_status,
    list_extracted_results,
    reject_extracted_candidate,
    request_document_processing,
)
from app.services.organization_service import (
    create_organization,
    get_authorized_patient_summary,
    get_organization_detail,
    link_patient_to_organization,
    list_organization_members,
    list_user_organizations,
    upsert_organization_member,
)
from app.services.patient_service import (
    get_my_patient_profile,
    get_patient_profile_by_id,
    update_my_patient_profile,
)

__all__ = [
    "AuthorizedPatientAccess",
    "OrganizationContext",
    "accept_patient_invitation",
    "approve_extracted_candidate",
    "archive_document",
    "authorize_document_upload",
    "authorize_patient_clinical_access",
    "check_organization_upload_quota",
    "complete_document_upload",
    "create_organization",
    "create_patient_invitation",
    "edit_extracted_candidate",
    "execute_ocr_processing_job",
    "get_authorized_patient_summary",
    "get_document_metadata",
    "get_document_processing_status",
    "get_health_status",
    "get_my_patient_profile",
    "get_organization_detail",
    "get_patient_profile_by_id",
    "get_system_info",
    "grant_patient_consent",
    "link_patient_to_organization",
    "list_extracted_results",
    "list_my_patient_documents",
    "list_organization_invitations",
    "list_organization_members",
    "list_patient_consents",
    "list_patient_documents",
    "list_user_organizations",
    "login_user",
    "logout_session",
    "prepare_document_download",
    "prepare_document_preview",
    "record_rejected_document_upload",
    "refresh_session",
    "register_user",
    "reject_extracted_candidate",
    "request_document_processing",
    "revoke_patient_consent",
    "revoke_patient_invitation",
    "update_my_patient_profile",
    "upsert_organization_member",
    "verify_organization_access",
]
