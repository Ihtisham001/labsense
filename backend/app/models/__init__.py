"""SQLAlchemy ORM model exports for Alembic metadata discovery."""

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
from app.models.generated_report import GeneratedReport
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
from app.models.test_catalogue import (
    LabReferenceInterval,
    LabUnit,
    TestParameterAlias,
    UnitConversionRule,
)
from app.models.user import User, UserRole

__all__ = [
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
    "GeneratedReport",
    "InvitationChannel",
    "InvitationStatus",
    "LaboratoryReport",
    "LabReferenceInterval",
    "LabUnit",
    "MedicalDocument",
    "MembershipStatus",
    "Organization",
    "OrganizationMembership",
    "OrganizationRole",
    "OrganizationStatus",
    "OrganizationType",
    "Patient",
    "PatientConsent",
    "PatientInvitation",
    "PatientOrganization",
    "PatientOrganizationStatus",
    "ProcessingJobStatus",
    "RefreshToken",
    "ReportValidationStatus",
    "ResultFlag",
    "TestParameter",
    "TestParameterAlias",
    "TestResult",
    "UnitConversionRule",
    "User",
    "UserRole",
]
