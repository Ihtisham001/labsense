"""Verify synthetic LabSense FHIR R4 exports against an isolated HAPI FHIR R4 server."""

from __future__ import annotations

import os
import sys
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx

from app.fhir.mappers import (
    build_fhir_bundle,
    map_consent_to_fhir,
    map_document_to_document_reference,
    map_organization_to_fhir,
    map_patient_to_fhir,
    map_practitioner_to_fhir,
    map_report_to_diagnostic_report,
    map_result_to_fhir_observation,
)
from app.models.consent import ConsentStatus, PatientConsent
from app.models.document import DocumentCategory, DocumentStatus, DocumentType, MedicalDocument
from app.models.lab_report import (
    LaboratoryReport,
    ReportValidationStatus,
    ResultFlag,
    TestParameter,
    TestResult,
)
from app.models.organization import Organization, OrganizationStatus, OrganizationType
from app.models.patient import Patient
from app.models.user import User, UserRole


def verify_against_hapi_fhir(base_url: str) -> None:
    """Validate synthetic LabSense FHIR R4 exports and Bundles against live HAPI FHIR R4."""
    now = datetime.now(UTC)
    org_id = uuid.uuid4()
    pat_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    user_id = uuid.uuid4()
    rep_id = uuid.uuid4()
    res_id = uuid.uuid4()
    con_id = uuid.uuid4()

    org = Organization(
        id=org_id,
        name="Apex Synthetic Lab",
        organization_type=OrganizationType.DIAGNOSTIC_LAB,
        registration_identifier="LAB-001",
        status=OrganizationStatus.ACTIVE,
    )
    pat = Patient(
        id=pat_id,
        mrn="MRN-HAPI-VERIFY",
        full_name="Synthetic FHIR Patient",
        date_of_birth=date(1990, 5, 10),
        sex="female",
        is_synthetic=True,
    )
    usr = User(
        id=user_id,
        email="doc.hapi@example.org",
        full_name="Dr Synthetic",
        role=UserRole.DOCTOR,
        is_active=True,
    )
    doc = MedicalDocument(
        id=doc_id,
        patient_id=pat_id,
        organization_id=org_id,
        uploaded_by_user_id=user_id,
        document_type=DocumentType.LAB_REPORT,
        document_category=DocumentCategory.LABORATORY_REPORT,
        document_status=DocumentStatus.ACTIVE,
        original_filename="panel.pdf",
        mime_type="application/pdf",
        file_size_bytes=1234,
        sha256_checksum="ab" * 32,
        storage_provider="local",
        object_storage_bucket="synthetic-bucket",
        object_storage_key="synthetic-key",
        legal_hold=True,
        created_at=now,
        updated_at=now,
    )
    rep = LaboratoryReport(
        id=rep_id,
        patient_id=pat_id,
        organization_id=org_id,
        document_id=doc_id,
        lab_name="Apex Synthetic Lab",
        report_code="HAPI-VERIFY-01",
        collected_at=now - timedelta(hours=2),
        reported_at=now,
        validation_status=ReportValidationStatus.VALIDATED,
        reviewed_by_user_id=user_id,
        created_at=now,
        updated_at=now,
    )
    param = TestParameter(
        id=uuid.uuid4(),
        code="HGB",
        name="Hemoglobin",
        category="CBC",
        loinc_code="718-7",
        value_type="numeric",
        standard_unit="g/dL",
    )
    res = TestResult(
        id=res_id,
        report_id=rep_id,
        parameter_id=param.id,
        raw_parameter_name="Hemoglobin",
        numeric_value=Decimal("13.8"),
        original_numeric_value=Decimal("13.8"),
        original_unit="g/dL",
        unit="g/dL",
        reference_low=Decimal("12.0"),
        reference_high=Decimal("15.5"),
        flag=ResultFlag.NORMAL,
        is_verified=True,
        approved_by_user_id=user_id,
        approved_at=now,
        created_at=now,
        updated_at=now,
    )
    con = PatientConsent(
        id=con_id,
        patient_id=pat_id,
        organization_id=org_id,
        granted_to_user_id=user_id,
        purpose="clinical_review",
        status=ConsentStatus.GRANTED,
        granted_at=now - timedelta(days=1),
        expires_at=now + timedelta(days=30),
        policy_version="v1.0",
    )

    resources = [
        map_patient_to_fhir(pat),
        map_organization_to_fhir(org),
        map_practitioner_to_fhir(usr),
        map_report_to_diagnostic_report(rep, verified_results=[res], presented_document=doc),
        map_result_to_fhir_observation(res, report=rep, parameter=param)[0],
        map_document_to_document_reference(doc),
        map_consent_to_fhir(con),
    ]

    with httpx.Client(timeout=30.0) as hc:
        deadline = time.monotonic() + 60.0
        meta_resp = None
        while time.monotonic() < deadline:
            try:
                meta_resp = hc.get(f"{base_url}/metadata")
                if meta_resp.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1.0)
        assert meta_resp is not None and meta_resp.status_code == 200
        assert meta_resp.json().get("fhirVersion", "").startswith("4.0.")

        for resource in resources:
            resp = hc.post(
                f"{base_url}/{resource['resourceType']}/$validate",
                json=resource,
                headers={"Content-Type": "application/fhir+json"},
            )
            errors = [
                issue
                for issue in resp.json().get("issue", [])
                if issue.get("severity") in {"fatal", "error"}
            ]
            assert resp.status_code == 200 and not errors, (resource["resourceType"], errors)
            print(f"$validate {resource['resourceType']}: HTTP {resp.status_code}, errors=0")

        tx = build_fhir_bundle(
            bundle_id=str(uuid.uuid4()),
            bundle_type="transaction",
            patient_id=pat_id,
            resources=resources,
        ).bundle
        tx_resp = hc.post(base_url, json=tx, headers={"Content-Type": "application/fhir+json"})
        assert tx_resp.status_code == 200, tx_resp.text
        print(f"POST transaction Bundle: HTTP {tx_resp.status_code}")

        for b_type in ("collection", "document"):
            bundle = build_fhir_bundle(
                bundle_id=str(uuid.uuid4()),
                bundle_type=b_type,
                patient_id=pat_id,
                resources=resources,
                composition_author_ref=f"Practitioner/{user_id}",
                composition_custodian_org_id=org_id,
            ).bundle
            val_resp = hc.post(
                f"{base_url}/Bundle/$validate",
                json=bundle,
                headers={"Content-Type": "application/fhir+json"},
            )
            errors = [
                issue
                for issue in val_resp.json().get("issue", [])
                if issue.get("severity") in {"fatal", "error"}
            ]
            assert val_resp.status_code == 200 and not errors, (b_type, errors)
            print(f"$validate {b_type} Bundle: HTTP {val_resp.status_code}, errors=0")


if __name__ == "__main__":
    target = os.getenv("HAPI_FHIR_URL", "http://127.0.0.1:8090/fhir").rstrip("/")
    verify_against_hapi_fhir(target)
