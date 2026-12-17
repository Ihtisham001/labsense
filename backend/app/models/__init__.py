"""SQLAlchemy ORM model exports for Alembic metadata discovery."""

from app.models.ai_summary import AiLabSummary
from app.models.audit_log import AuditLog
from app.models.auth_session import AuthSession
from app.models.base import Base
from app.models.consent import ConsentStatus, PatientConsent
from app.models.document import (
    DocumentCategory,
    DocumentProcessingStatus,
    DocumentStatus,
    DocumentType,
    MedicalDocument,
)
from app.models.fhir_export import FhirExportRecord
from app.models.generated_report import GeneratedReport
from app.models.inbound_fhir import (
    InboundDuplicateStatus,
    InboundFhirIngestionJob,
    InboundFhirQuarantineItem,
    InboundIngestionStatus,
    PatientMatchStatus,
)
from app.models.integration import (
    ExternalFhirIntegration,
    FhirOutboundTransferJob,
    IntegrationAuthMethod,
    IntegrationConnectionStatus,
    IntegrationEnvironmentType,
    OutboundTransferStatus,
    SmartOAuthLaunchState,
)
from app.models.lab_report import (
    LaboratoryReport,
    ReportValidationStatus,
    ResultFlag,
    TestParameter,
    TestResult,
)
from app.models.ocr import (
    CandidateReviewStatus,
    DocumentProcessingJob,
    ExtractedLabCandidate,
    OcrDispatchOutboxEvent,
    OutboxEventStatus,
    ProcessingJobStatus,
)
from app.models.organization import (
    MembershipStatus,
    Organization,
    OrganizationMembership,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
    PatientOrganization,
    PatientOrganizationStatus,
)
from app.models.patient import Patient
from app.models.patient_invitation import (
    InvitationChannel,
    InvitationStatus,
    PatientInvitation,
)
from app.models.refresh_token import RefreshToken
from app.models.security_auth import (
    AccountSecurityToken,
    MfaChallenge,
    MfaRecoveryCode,
    SecurityTokenPurpose,
)
from app.models.test_catalogue import (
    LabReferenceInterval,
    LabUnit,
    TestParameterAlias,
    TestParameterOrgOverride,
    UnitConversionRule,
)
from app.models.user import User, UserRole

__all__ = [
    "AccountSecurityToken",
    "AiLabSummary",
    "AuditLog",
    "AuthSession",
    "Base",
    "CandidateReviewStatus",
    "ConsentStatus",
    "DocumentCategory",
    "DocumentProcessingJob",
    "DocumentProcessingStatus",
    "DocumentStatus",
    "DocumentType",
    "ExtractedLabCandidate",
    "ExternalFhirIntegration",
    "FhirExportRecord",
    "FhirOutboundTransferJob",
    "GeneratedReport",
    "InboundDuplicateStatus",
    "InboundFhirIngestionJob",
    "InboundFhirQuarantineItem",
    "InboundIngestionStatus",
    "IntegrationAuthMethod",
    "IntegrationConnectionStatus",
    "IntegrationEnvironmentType",
    "InvitationChannel",
    "OutboundTransferStatus",
    "SmartOAuthLaunchState",
    "InvitationStatus",
    "LaboratoryReport",
    "LabReferenceInterval",
    "LabUnit",
    "MedicalDocument",
    "MembershipStatus",
    "MfaChallenge",
    "MfaRecoveryCode",
    "OcrDispatchOutboxEvent",
    "Organization",
    "OrganizationMembership",
    "OrganizationRole",
    "OrganizationStatus",
    "OrganizationType",
    "OutboxEventStatus",
    "Patient",
    "PatientConsent",
    "PatientInvitation",
    "PatientMatchStatus",
    "PatientOrganization",
    "PatientOrganizationStatus",
    "ProcessingJobStatus",
    "RefreshToken",
    "ReportValidationStatus",
    "ResultFlag",
    "SecurityTokenPurpose",
    "TestParameter",
    "TestParameterAlias",
    "TestParameterOrgOverride",
    "TestResult",
    "UnitConversionRule",
    "User",
    "UserRole",
]
