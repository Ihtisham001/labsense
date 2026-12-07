"""ORM schema and relationship tests for LabSense foundation models."""

from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app import models


def test_expected_tables_registered(db_session: Session) -> None:
    inspector = inspect(db_session.bind)
    table_names = set(inspector.get_table_names())
    expected = {
        "users",
        "auth_sessions",
        "refresh_tokens",
        "organizations",
        "organization_memberships",
        "patient_organizations",
        "patient_invitations",
        "patients",
        "patient_consents",
        "medical_documents",
        "laboratory_reports",
        "test_parameters",
        "test_results",
        "audit_logs",
    }
    assert expected.issubset(table_names)


def test_medical_document_excludes_binary_payload_column(db_session: Session) -> None:
    inspector = inspect(db_session.bind)
    doc_columns = {col["name"] for col in inspector.get_columns("medical_documents")}
    assert "object_storage_key" in doc_columns
    assert "object_storage_bucket" in doc_columns
    assert "content" not in doc_columns
    assert "file_bytes" not in doc_columns
    assert "blob" not in doc_columns


def test_synthetic_patient_workflow_relationships(db_session: Session) -> None:
    doctor = models.User(
        email="demo.doctor@labsense.local",
        full_name="Dr. Synthetic Clinician",
        role=models.UserRole.DOCTOR,
    )
    patient = models.Patient(
        mrn="SYNTH-MRN-0001",
        full_name="Synthetic Demo Patient",
        date_of_birth=date(1990, 5, 14),
        sex="female",
        is_synthetic=True,
    )
    db_session.add_all([doctor, patient])
    db_session.flush()

    consent = models.PatientConsent(
        patient_id=patient.id,
        granted_to_user_id=doctor.id,
        purpose="lab_analytics",
        status=models.ConsentStatus.GRANTED,
        granted_at=datetime.now(UTC),
    )
    document = models.MedicalDocument(
        patient_id=patient.id,
        uploaded_by_user_id=doctor.id,
        document_type=models.DocumentType.LAB_REPORT,
        original_filename="synthetic_cbc_panel.pdf",
        mime_type="application/pdf",
        file_size_bytes=48210,
        sha256_checksum="a" * 64,
        storage_provider="s3_compatible",
        object_storage_bucket="labsense-documents-dev",
        object_storage_key="patients/synth-0001/reports/synthetic_cbc_panel.pdf",
        processing_status=models.DocumentProcessingStatus.EXTRACTED,
    )
    parameter = models.TestParameter(
        code="HGB",
        name="Hemoglobin",
        category="Hematology",
        standard_unit="g/dL",
        reference_low=Decimal("12.0"),
        reference_high=Decimal("15.5"),
    )
    db_session.add_all([consent, document, parameter])
    db_session.flush()

    report = models.LaboratoryReport(
        patient_id=patient.id,
        document_id=document.id,
        lab_name="Synthetic Reference Diagnostics",
        report_code="SYNTH-LAB-1001",
        validation_status=models.ReportValidationStatus.VALIDATED,
        reviewed_by_user_id=doctor.id,
    )
    db_session.add(report)
    db_session.flush()

    result = models.TestResult(
        report_id=report.id,
        parameter_id=parameter.id,
        raw_parameter_name="Haemoglobin (Hb)",
        numeric_value=Decimal("13.4"),
        unit="g/dL",
        reference_low=Decimal("12.0"),
        reference_high=Decimal("15.5"),
        flag=models.ResultFlag.NORMAL,
        extraction_confidence=Decimal("0.9850"),
        is_verified=True,
    )
    audit = models.AuditLog(
        actor_user_id=doctor.id,
        actor_role=doctor.role.value,
        action="report.validate",
        resource_type="laboratory_report",
        resource_id=str(report.id),
        outcome="success",
        metadata_json={"synthetic": True},
    )
    db_session.add_all([result, audit])
    db_session.commit()

    db_session.refresh(patient)
    assert len(patient.consents) == 1
    assert len(patient.documents) == 1
    assert len(patient.laboratory_reports) == 1
    assert patient.laboratory_reports[0].results[0].parameter.code == "HGB"
