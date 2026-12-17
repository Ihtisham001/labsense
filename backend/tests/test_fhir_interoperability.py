"""Comprehensive tests for Milestone 06B: HL7 FHIR R4 Interoperability."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.test_catalogue_seed import ensure_catalogue_seeded
from app.fhir import (
    build_fhir_bundle,
    map_patient_to_fhir,
    map_result_to_fhir_observation,
    validate_fhir_payload,
)
from app.models import (
    AuditLog,
    ConsentStatus,
    FhirExportRecord,
    LaboratoryReport,
    LabReferenceInterval,
    Patient,
    PatientConsent,
    PatientOrganization,
    PatientOrganizationStatus,
    ReportValidationStatus,
    ResultFlag,
    TestParameter,
    TestResult,
)
from tests.test_ocr import _make_text_pdf, _upload_and_wait_ocr, ocr_env  # noqa: F401


def _seed_fhir_clinical_dataset(ocr_env: dict) -> dict[str, object]:  # noqa: F811
    SessionFactory = ocr_env["session_factory"]
    client: TestClient = ocr_env["client"]
    org_a = ocr_env["org_a"]
    org_b = ocr_env["org_b"]
    patient: Patient = ocr_env["patient"]
    doctor = ocr_env["doctor"]
    doc_token = ocr_env["doctor_token"]

    # Upload & process a real PDF document (kept non-deleted and placed on legal_hold)
    doc_id_str, _ = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="cbc_panel.pdf",
        content=_make_text_pdf(["Hemoglobin 13.8 g/dL", "Glucose 94 mg/dL"]),
        mime_type="application/pdf",
    )
    doc_id = uuid.UUID(doc_id_str)

    with SessionFactory() as db:
        ensure_catalogue_seeded(db)
        pat_row = db.get(Patient, patient.id)
        assert pat_row is not None
        pat_row.sex = "female"
        pat_row.date_of_birth = date(1990, 4, 12)
        pat_row.city = "Mumbai"
        pat_row.country = "India"

        # Add Org B link + Org B report to test strict tenant isolation
        db.add(
            PatientOrganization(
                patient_id=pat_row.id,
                organization_id=org_b.id,
                external_patient_reference="ORGB-EXT-999",
                status=PatientOrganizationStatus.ACTIVE,
            )
        )
        db.add(
            PatientConsent(
                patient_id=pat_row.id,
                organization_id=org_b.id,
                purpose="clinical_review",
                status=ConsentStatus.GRANTED,
                granted_at=datetime.now(UTC) - timedelta(days=2),
                expires_at=datetime.now(UTC) + timedelta(days=30),
                policy_version="v1.0",
            )
        )

        hgb = db.scalar(select(TestParameter).where(TestParameter.code == "HGB"))
        assert hgb is not None

        # Parameter intentionally WITHOUT LOINC code to verify non-guessing behavior
        no_loinc_param = TestParameter(
            code="CUSTOM_LAB_MARKER",
            name="Custom Serum Index",
            category="Special Chemistry",
            category_slug="special_chemistry",
            loinc_code=None,
            value_type="numeric",
            standard_unit="U/L",
            is_active=True,
        )
        db.add(no_loinc_param)
        db.flush()

        ref_interval = LabReferenceInterval(
            organization_id=org_a.id,
            parameter_id=hgb.id,
            laboratory_name="Apex Diagnostics",
            unit="g/dL",
            interval_type="lab_reference_interval",
            sex_applicability="female",
            reference_low=Decimal("12.0"),
            reference_high=Decimal("15.5"),
            reference_text="12.0 - 15.5 g/dL",
            is_active=True,
        )
        db.add(ref_interval)
        db.flush()

        # Primary validated Org A report linked to active MedicalDocument
        report_a = LaboratoryReport(
            patient_id=pat_row.id,
            organization_id=org_a.id,
            document_id=doc_id,
            lab_name="Apex Diagnostics",
            report_code="APEX-FHIR-01",
            collected_at=datetime(2026, 2, 10, 9, 30, tzinfo=UTC),
            reported_at=datetime(2026, 2, 10, 14, 0, tzinfo=UTC),
            validation_status=ReportValidationStatus.VALIDATED,
            reviewed_by_user_id=doctor.id,
        )
        # Rejected report + unverified result that MUST NEVER appear in Observations
        report_rejected = LaboratoryReport(
            patient_id=pat_row.id,
            organization_id=org_a.id,
            lab_name="Apex Diagnostics",
            report_code="APEX-REJECTED-02",
            collected_at=datetime(2026, 2, 12, 9, 0, tzinfo=UTC),
            validation_status=ReportValidationStatus.REJECTED,
        )
        # Org B report (isolated from Org A calls)
        report_b = LaboratoryReport(
            patient_id=pat_row.id,
            organization_id=org_b.id,
            lab_name="Beta Lab",
            report_code="BETA-FHIR-01",
            collected_at=datetime(2026, 2, 15, 10, 0, tzinfo=UTC),
            validation_status=ReportValidationStatus.VALIDATED,
        )
        db.add_all([report_a, report_rejected, report_b])
        db.flush()

        # 1. Verified HGB result with LOINC + UCUM conversion metadata preserved
        res_hgb = TestResult(
            report_id=report_a.id,
            parameter_id=hgb.id,
            raw_parameter_name="Hemoglobin",
            numeric_value=Decimal("13.8000"),
            original_value_text="13.8",
            original_numeric_value=Decimal("13.8000"),
            original_unit="g/dL",
            standardized_numeric_value=Decimal("138.0000"),
            standardized_unit="g/L",
            unit_conversion_applied=True,
            unit="g/dL",
            reference_low=Decimal("12.0"),
            reference_high=Decimal("15.5"),
            reference_range_text="12.0 - 15.5 g/dL",
            lab_reference_interval_id=ref_interval.id,
            flag=ResultFlag.NORMAL,
            is_verified=True,
            approved_by_user_id=doctor.id,
            approved_at=datetime(2026, 2, 10, 14, 15, tzinfo=UTC),
        )
        # 2. Verified parameter WITHOUT LOINC code (must NOT invent LOINC)
        res_no_loinc = TestResult(
            report_id=report_a.id,
            parameter_id=no_loinc_param.id,
            raw_parameter_name="Custom Serum Index",
            numeric_value=Decimal("42.0"),
            original_value_text="42",
            original_numeric_value=Decimal("42.0"),
            original_unit="U/L",
            unit="U/L",
            flag=ResultFlag.HIGH,
            is_verified=True,
            approved_by_user_id=doctor.id,
            approved_at=datetime(2026, 2, 10, 14, 16, tzinfo=UTC),
        )
        # 3. Verified completely unmapped parameter (parameter_id=None)
        res_unmapped = TestResult(
            report_id=report_a.id,
            parameter_id=None,
            raw_parameter_name="Exotic Lab Marker X",
            text_value="Reactive Borderline",
            original_value_text="Reactive Borderline",
            unit="",
            flag=ResultFlag.QUALITY_ALERT,
            is_verified=True,
            approved_by_user_id=doctor.id,
            approved_at=datetime(2026, 2, 10, 14, 17, tzinfo=UTC),
        )
        # 4. Unverified result inside report_a (must NEVER leak into DiagnosticReport or Bundle)
        res_unverified = TestResult(
            report_id=report_a.id,
            parameter_id=hgb.id,
            raw_parameter_name="Hemoglobin Draft",
            numeric_value=Decimal("9.1"),
            unit="g/dL",
            flag=ResultFlag.LOW,
            is_verified=False,
        )
        # 5. Rejected report result (must NEVER leak)
        res_from_rejected = TestResult(
            report_id=report_rejected.id,
            parameter_id=hgb.id,
            raw_parameter_name="Hemoglobin Rejected",
            numeric_value=Decimal("5.0"),
            unit="g/dL",
            flag=ResultFlag.CRITICAL_LOW,
            is_verified=True,
        )
        # 6. Org B verified result
        res_org_b = TestResult(
            report_id=report_b.id,
            parameter_id=hgb.id,
            raw_parameter_name="Hemoglobin",
            numeric_value=Decimal("14.1"),
            original_numeric_value=Decimal("14.1"),
            original_unit="g/dL",
            unit="g/dL",
            flag=ResultFlag.NORMAL,
            is_verified=True,
        )
        db.add_all(
            [
                res_hgb,
                res_no_loinc,
                res_unmapped,
                res_unverified,
                res_from_rejected,
                res_org_b,
            ]
        )
        db.commit()
        return {
            "doc_id": doc_id,
            "report_a_id": report_a.id,
            "report_rejected_id": report_rejected.id,
            "report_b_id": report_b.id,
            "res_hgb_id": res_hgb.id,
            "res_no_loinc_id": res_no_loinc.id,
            "res_unmapped_id": res_unmapped.id,
            "res_unverified_id": res_unverified.id,
            "res_from_rejected_id": res_from_rejected.id,
            "res_org_b_id": res_org_b.id,
        }


def test_fhir_capabilities_patient_bundle_mappings_and_non_guessing(
    ocr_env: dict,  # noqa: F811
    caplog,
) -> None:
    ids = _seed_fhir_clinical_dataset(ocr_env)
    client: TestClient = ocr_env["client"]
    org_a = ocr_env["org_a"]
    patient: Patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]
    patient_token = ocr_env["patient_token"]
    consent = ocr_env["consent"]

    caplog.set_level(logging.INFO)

    # 1. Capabilities check
    cap_resp = client.get(
        "/api/v1/fhir/capabilities",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert cap_resp.status_code == 200
    cap_data = cap_resp.json()
    assert cap_data["fhir_version"] == "4.0.1"
    assert cap_data["external_fhir_sync_live"] is False
    assert cap_data["inbound_fhir_writes_enabled"] is False
    assert "Observation" in cap_data["supported_resource_types"]

    # 2. Organization-scoped clinician Bundle export (collection)
    bundle_resp = client.get(
        f"/api/v1/fhir/patients/{patient.id}/bundle?bundle_type=collection",
        headers={
            "Authorization": f"Bearer {doc_token}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert bundle_resp.status_code == 200
    env = bundle_resp.json()
    assert env["validation"]["valid"] is True
    assert env["validation"]["status"] == "valid_with_warnings"
    assert env["validation"]["error_count"] == 0
    assert env["validation"]["unmapped_terminology_count"] == 2
    assert env["export_record"]["fhir_version"] == "4.0.1"
    assert env["export_record"]["observation_count"] == 3

    bundle = env["fhir_payload"]
    assert bundle["resourceType"] == "Bundle"
    assert bundle["type"] == "collection"
    entries = bundle["entry"]
    resource_pairs = [(e["resource"]["resourceType"], e["resource"]["id"]) for e in entries]
    # Zero duplicate resources inside Bundle
    assert len(resource_pairs) == len(set(resource_pairs))

    by_key = {(e["resource"]["resourceType"], e["resource"]["id"]): e["resource"] for e in entries}
    assert ("Patient", str(patient.id)) in by_key
    assert ("Organization", str(org_a.id)) in by_key
    assert ("Practitioner", str(ocr_env["doctor"].id)) in by_key
    dr_res = by_key[("DiagnosticReport", str(ids["report_a_id"]))]
    assert "basedOn" not in dr_res
    assert "supportingInfo" not in dr_res
    assert dr_res["presentedForm"][0]["title"] == "cbc_panel.pdf"
    # Semantic guard: completed laboratory reports MUST NOT fabricate ServiceRequests
    assert not any(rt == "ServiceRequest" for rt, _ in by_key)
    assert "total" not in bundle
    assert ("DocumentReference", str(ids["doc_id"])) in by_key
    con_res = by_key[("Consent", str(consent.id))]
    assert con_res["category"][0]["coding"][0]["code"] == "59284-0"
    assert con_res["policyRule"]["text"]

    # Unverified, rejected, and Org B resources MUST NOT appear in Org A Bundle
    assert ("Observation", str(ids["res_unverified_id"])) not in by_key
    assert ("Observation", str(ids["res_from_rejected_id"])) not in by_key
    assert ("Observation", str(ids["res_org_b_id"])) not in by_key
    assert ("DiagnosticReport", str(ids["report_rejected_id"])) not in by_key
    assert ("DiagnosticReport", str(ids["report_b_id"])) not in by_key

    # Patient resource strips Org B external identifier when exported inside Org A scope
    pat_res = by_key[("Patient", str(patient.id))]
    ext_vals = [ident.get("value") for ident in pat_res["identifier"]]
    assert "ORGB-EXT-999" not in ext_vals

    # HGB Observation preserves LOINC 718-7, UCUM unit, original value, and conversion notes
    obs_hgb = by_key[("Observation", str(ids["res_hgb_id"]))]
    assert obs_hgb["status"] == "final"
    assert any(
        c.get("system") == "http://loinc.org" and c.get("code") == "718-7"
        for c in obs_hgb["code"]["coding"]
    )
    assert obs_hgb["valueQuantity"]["value"] == 13.8
    assert obs_hgb["valueQuantity"]["code"] == "g/dL"
    assert obs_hgb["referenceRange"][0]["low"]["value"] == 12
    assert obs_hgb["referenceRange"][0]["high"]["value"] == 15.5

    # Missing LOINC and unmapped analyte NEVER invent LOINC codings
    obs_no_loinc = by_key[("Observation", str(ids["res_no_loinc_id"]))]
    assert not any(
        c.get("system") == "http://loinc.org"
        for c in obs_no_loinc["code"].get("coding", [])
    )
    obs_unmapped = by_key[("Observation", str(ids["res_unmapped_id"]))]
    assert "coding" not in obs_unmapped["code"]
    assert obs_unmapped["code"]["text"] == "Exotic Lab Marker X"
    assert obs_unmapped["valueString"] == "Reactive Borderline"

    # 3. Document Bundle includes Composition at entry[0] and Transaction Bundle includes request
    doc_bundle_resp = client.get(
        f"/api/v1/fhir/patients/{patient.id}/bundle?bundle_type=document",
        headers={
            "Authorization": f"Bearer {doc_token}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert doc_bundle_resp.status_code == 200
    assert doc_bundle_resp.json()["validation"]["valid"] is True
    doc_payload = doc_bundle_resp.json()["fhir_payload"]
    assert doc_payload["identifier"]["value"] == doc_payload["id"]
    first_doc_entry = doc_payload["entry"][0]["resource"]
    assert first_doc_entry["resourceType"] == "Composition"

    tx_bundle_resp = client.get(
        f"/api/v1/fhir/patients/{patient.id}/bundle?bundle_type=transaction",
        headers={
            "Authorization": f"Bearer {doc_token}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert tx_bundle_resp.status_code == 200
    assert tx_bundle_resp.json()["validation"]["valid"] is True
    assert tx_bundle_resp.json()["fhir_payload"]["entry"][0]["request"]["method"] == "PUT"

    # 4. Raw application/fhir+json download endpoint
    dl_resp = client.get(
        "/api/v1/fhir/patients/me/bundle/download",
        headers={"Authorization": f"Bearer {patient_token}"},
    )
    assert dl_resp.status_code == 200
    assert "application/fhir+json" in dl_resp.headers["content-type"]
    assert "attachment;" in dl_resp.headers["content-disposition"]
    dl_json = dl_resp.json()
    assert dl_json["resourceType"] == "Bundle"
    # Multi-lab patient self export includes both Org A and Org B verified observations (4 total)
    dl_obs = [e for e in dl_json["entry"] if e["resource"]["resourceType"] == "Observation"]
    assert len(dl_obs) == 4

    # 5. Standalone resource endpoints (Organization, DiagnosticReport, DocumentReference, Consent)
    org_resp = client.get(
        f"/api/v1/fhir/organizations/{org_a.id}",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert org_resp.status_code == 200
    assert org_resp.json()["resourceType"] == "Organization"

    rep_bundle_resp = client.get(
        f"/api/v1/fhir/patients/{patient.id}/reports/{ids['report_a_id']}/bundle",
        headers={
            "Authorization": f"Bearer {doc_token}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert rep_bundle_resp.status_code == 200
    assert rep_bundle_resp.json()["validation"]["valid"] is True

    # Ensure logs NEVER leaked PHI strings like raw patient names or diagnostic text
    combined_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "Exotic Lab Marker X" not in combined_logs
    assert "Reactive Borderline" not in combined_logs
    assert patient.full_name not in combined_logs

    with ocr_env["session_factory"]() as db:
        bundle_audits = list(
            db.scalars(
                select(AuditLog).where(AuditLog.action == "fhir.bundle_exported")
            ).all()
        )
        assert len(bundle_audits) >= 4
        for row in bundle_audits:
            meta_str = str(row.metadata_json or {})
            assert "Exotic Lab Marker X" not in meta_str
            assert patient.full_name not in meta_str


def test_fhir_security_consent_retention_and_validation_edges(
    ocr_env: dict,  # noqa: F811
) -> None:
    ids = _seed_fhir_clinical_dataset(ocr_env)
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    org_b = ocr_env["org_b"]
    patient: Patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]
    viewer_token = ocr_env["viewer_token"]
    other_doc_token = ocr_env["other_doc_token"]
    other_patient_token = ocr_env["other_patient_token"]
    consent = ocr_env["consent"]

    # 1. Unverified observation export strictly rejected (409)
    unverified_resp = client.get(
        f"/api/v1/fhir/patients/{patient.id}/observations/{ids['res_unverified_id']}",
        headers={
            "Authorization": f"Bearer {doc_token}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert unverified_resp.status_code == 409
    assert unverified_resp.json()["error"]["code"] == "unverified_observation_export_forbidden"

    # 2. Rejected report export strictly rejected (409)
    rejected_resp = client.get(
        f"/api/v1/fhir/patients/{patient.id}/reports/{ids['report_rejected_id']}",
        headers={
            "Authorization": f"Bearer {doc_token}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert rejected_resp.status_code == 409
    assert rejected_resp.json()["error"]["code"] == "rejected_report_export_forbidden"

    # 3. Cross-tenant single resource isolation: doctor in Org A cannot read Org B report
    cross_rep_resp = client.get(
        f"/api/v1/fhir/patients/{patient.id}/reports/{ids['report_b_id']}",
        headers={
            "Authorization": f"Bearer {doc_token}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert cross_rep_resp.status_code == 404

    # 4. VIEWER blocked (403)
    viewer_resp = client.get(
        f"/api/v1/fhir/patients/{patient.id}/bundle",
        headers={
            "Authorization": f"Bearer {viewer_token}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert viewer_resp.status_code == 403

    # 5. Another patient blocked (403)
    other_pat_resp = client.get(
        f"/api/v1/fhir/patients/{patient.id}/bundle",
        headers={"Authorization": f"Bearer {other_patient_token}"},
    )
    assert other_pat_resp.status_code == 403

    # 6. Clinician without membership in Org A blocked (403)
    other_doc_resp = client.get(
        f"/api/v1/fhir/patients/{patient.id}/bundle",
        headers={
            "Authorization": f"Bearer {other_doc_token}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert other_doc_resp.status_code == 403

    # 7. Legal hold preserved on DocumentReference, then soft-deleted doc fails closed (410)
    with SessionFactory() as db:
        from app.models import MedicalDocument

        doc_row = db.get(MedicalDocument, ids["doc_id"])
        assert doc_row is not None
        doc_row.legal_hold = True
        doc_row.legal_hold_reason = "Litigation hold test"
        db.commit()

    doc_ref_resp = client.get(
        f"/api/v1/fhir/patients/{patient.id}/documents/{ids['doc_id']}",
        headers={
            "Authorization": f"Bearer {doc_token}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert doc_ref_resp.status_code == 200
    assert doc_ref_resp.json()["fhir_payload"]["securityLabel"][0]["text"] == "LEGAL_HOLD_ACTIVE"

    with SessionFactory() as db:
        from app.models import MedicalDocument

        doc_row = db.get(MedicalDocument, ids["doc_id"])
        assert doc_row is not None
        doc_row.deleted_at = datetime.now(UTC)
        db.commit()

    deleted_doc_resp = client.get(
        f"/api/v1/fhir/patients/{patient.id}/documents/{ids['doc_id']}",
        headers={
            "Authorization": f"Bearer {doc_token}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert deleted_doc_resp.status_code == 410
    assert deleted_doc_resp.json()["error"]["code"] == "document_deleted_by_retention"

    # 8. Consent revocation blocks subsequent clinician export (403) + maps REVOKED -> inactive
    consent_export_ok = client.get(
        f"/api/v1/fhir/patients/{patient.id}/consents/{consent.id}",
        headers={
            "Authorization": f"Bearer {doc_token}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert consent_export_ok.status_code == 200
    assert consent_export_ok.json()["fhir_payload"]["status"] == "active"

    with SessionFactory() as db:
        con_row = db.get(PatientConsent, consent.id)
        assert con_row is not None
        con_row.status = ConsentStatus.REVOKED
        con_row.revoked_at = datetime.now(UTC)
        db.commit()

    revoked_bundle_resp = client.get(
        f"/api/v1/fhir/patients/{patient.id}/bundle",
        headers={
            "Authorization": f"Bearer {doc_token}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert revoked_bundle_resp.status_code == 403
    assert revoked_bundle_resp.json()["error"]["code"] == "consent_required"

    # Patient self export still works when Org A consent was revoked (Consent.status=inactive)
    self_consent_resp = client.get(
        f"/api/v1/fhir/patients/me/consents/{consent.id}",
        headers={"Authorization": f"Bearer {ocr_env['patient_token']}"},
    )
    assert self_consent_resp.status_code == 200
    assert self_consent_resp.json()["fhir_payload"]["status"] == "inactive"

    # 9. Validation endpoint detects broken Bundle references, duplicates, and cross-patient refs
    bad_bundle = {
        "resourceType": "Bundle",
        "id": "bad-bundle-1",
        "type": "collection",
        "entry": [
            {
                "resource": {
                    "resourceType": "Observation",
                    "id": "obs-1",
                    "status": "final",
                    "code": {"coding": [{"system": "http://loinc.org", "code": "INVALID"}]},
                    "subject": {"reference": f"Patient/{uuid.uuid4()}"},
                }
            },
            {
                "resource": {
                    "resourceType": "Observation",
                    "id": "obs-1",
                    "status": "final",
                    "code": {"text": "Dup"},
                    "subject": {"reference": f"Patient/{patient.id}"},
                }
            },
        ],
    }
    val_resp = client.post(
        "/api/v1/fhir/validate",
        json={"resource": bad_bundle, "patient_id": str(patient.id)},
        headers={"Authorization": f"Bearer {ocr_env['patient_token']}"},
    )
    assert val_resp.status_code == 200
    val_data = val_resp.json()
    assert val_data["valid"] is False
    issue_codes = {item["code"] for item in val_data["issues"]}
    assert {
        "invalid-loinc-syntax",
        "dangling-bundle-reference",
        "duplicate-bundle-resource",
        "patient-scope-mismatch",
        "multiple-patients-in-bundle",
    }.issubset(issue_codes)

    # 10. Export history & immutable audit entries exist without PHI payloads
    hist_resp = client.get(
        "/api/v1/fhir/patients/me/exports",
        headers={"Authorization": f"Bearer {ocr_env['patient_token']}"},
    )
    assert hist_resp.status_code == 200
    assert hist_resp.json()["total"] >= 2

    with SessionFactory() as db:
        export_count = len(list(db.scalars(select(FhirExportRecord)).all()))
        assert export_count >= 2
        audit_actions = set(
            db.scalars(select(AuditLog.action).where(AuditLog.action.like("fhir.%"))).all()
        )
        assert "fhir.resource_exported" in audit_actions
        assert "fhir.export_denied" in audit_actions
        assert "fhir.payload_validated" in audit_actions
        _ = org_b


def test_fhir_mapper_guards_unit() -> None:
    """Direct unit tests on mapper safety invariants & Bundle validation."""
    deleted_patient = Patient(
        id=uuid.uuid4(),
        mrn="MRN-DEL",
        full_name="Deleted Test",
        deleted_at=datetime.now(UTC),
    )
    try:
        map_patient_to_fhir(deleted_patient)
        raise AssertionError("Expected ValueError for deleted patient")
    except ValueError:
        pass

    report = LaboratoryReport(
        id=uuid.uuid4(),
        patient_id=uuid.uuid4(),
        lab_name="Unit Test Lab",
        report_code="UT-01",
        validation_status=ReportValidationStatus.VALIDATED,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    unverified = TestResult(
        id=uuid.uuid4(),
        report_id=report.id,
        raw_parameter_name="Test",
        is_verified=False,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    try:
        map_result_to_fhir_observation(unverified, report=report)
        raise AssertionError("Expected ValueError for unverified result")
    except ValueError:
        pass

    # Document Bundle without Composition fails validation
    bad_doc_bundle = build_fhir_bundle(
        bundle_id=str(uuid.uuid4()),
        bundle_type="collection",
        patient_id=report.patient_id,
        resources=[],
    ).bundle
    bad_doc_bundle["type"] = "document"
    report_val = validate_fhir_payload(bad_doc_bundle)
    assert not report_val.valid
    assert not report_val.fhir_conformant
    assert any(i.code == "document-bundle-composition" for i in report_val.issues)
    assert any(i.code == "document-bundle-identifier" for i in report_val.issues)


def test_fhir_conformance_hardening_r4_invariants_terminology_and_units() -> None:
    """Verify R4 schema/invariant enforcement against invalid elements, units, and codes."""
    pat_id = uuid.uuid4()
    rep_id = uuid.uuid4()

    # 1. R4 DiagnosticReport must reject R5/R4B-invalid supportingInfo
    bad_dr = {
        "resourceType": "DiagnosticReport",
        "id": str(rep_id),
        "status": "final",
        "code": {"text": "Panel"},
        "subject": {"reference": f"Patient/{pat_id}"},
        "supportingInfo": [{"reference": f"DocumentReference/{uuid.uuid4()}"}],
    }
    dr_val = validate_fhir_payload(bad_dr)
    assert not dr_val.valid
    assert dr_val.external_server_accepted is None
    assert any(i.code == "non-r4-element" for i in dr_val.issues)

    # 2. bdl-1: collection Bundle with total fails; bdl-3: collection Bundle with request fails
    bad_col = {
        "resourceType": "Bundle",
        "id": str(uuid.uuid4()),
        "type": "collection",
        "total": 1,
        "entry": [
            {
                "request": {"method": "PUT", "url": f"Patient/{pat_id}"},
                "resource": {
                    "resourceType": "Patient",
                    "id": str(pat_id),
                    "active": True,
                },
            }
        ],
    }
    col_val = validate_fhir_payload(bad_col)
    assert not col_val.valid
    col_codes = {i.code for i in col_val.issues}
    assert {"bundle-total-disallowed", "bundle-request-disallowed"}.issubset(col_codes)

    # 3. Consent without policy/policyRule fails ppc-1
    bad_consent = {
        "resourceType": "Consent",
        "id": str(uuid.uuid4()),
        "status": "active",
        "scope": {
            "coding": [
                {
                    "system": "http://terminology.hl7.org/CodeSystem/consentscope",
                    "code": "patient-privacy",
                }
            ]
        },
        "category": [{"coding": [{"system": "http://loinc.org", "code": "59284-0"}]}],
        "patient": {"reference": f"Patient/{pat_id}"},
    }
    con_val = validate_fhir_payload(bad_consent)
    assert not con_val.valid
    assert any(i.code == "consent-policy-required" for i in con_val.issues)

    # 4. Unverified UCUM system code & wrong Pydantic datatype/extra field fail cleanly
    bad_obs = {
        "resourceType": "Observation",
        "id": str(uuid.uuid4()),
        "status": "final",
        "code": {"text": "Weird Unit Analyte"},
        "subject": {"reference": f"Patient/{pat_id}"},
        "effectiveDateTime": "not-an-iso-datetime",
        "unexpectedField": True,
        "valueQuantity": {
            "value": 5.0,
            "unit": "drops/hpf",
            "system": "http://unitsofmeasure.org",
            "code": "drops_hpf_invented",
        },
    }
    obs_val = validate_fhir_payload(bad_obs)
    assert not obs_val.valid
    obs_codes = {i.code for i in obs_val.issues}
    assert "unverified-ucum-code" in obs_codes
    assert "schema-validation-error" in obs_codes

    # 5. Unknown non-UCUM unit in mapper omits UCUM code/system without inventing one
    report = LaboratoryReport(
        id=rep_id,
        patient_id=pat_id,
        lab_name="Apex Lab",
        report_code="R-UNK-1",
        validation_status=ReportValidationStatus.FLAGGED_QUALITY_ALERT,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    unknown_unit_res = TestResult(
        id=uuid.uuid4(),
        report_id=rep_id,
        parameter_id=None,
        raw_parameter_name="Ambiguous Lipid Marker",
        numeric_value=Decimal("180"),
        original_numeric_value=Decimal("180"),
        original_unit="drops/hpf",
        unit="drops/hpf",
        flag=ResultFlag.QUALITY_ALERT,
        is_verified=True,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    obs_dict, term_issue = map_result_to_fhir_observation(unknown_unit_res, report=report)
    assert obs_dict["valueQuantity"] == {"value": 180, "unit": "drops/hpf"}
    assert "system" not in obs_dict["valueQuantity"]
    assert "code" not in obs_dict["valueQuantity"]
    assert term_issue is not None and term_issue.code == "unmapped_parameter"
    obs_check = validate_fhir_payload(obs_dict)
    assert obs_check.valid is True
    assert obs_check.unmapped_terminology_count == 1

    # 6. TestParameter carrying malformed LOINC syntax is excluded cleanly from http://loinc.org
    bad_loinc_param = TestParameter(
        id=uuid.uuid4(),
        code="BAD_LOINC_TEST",
        name="Malformed LOINC Analyte",
        category="Chemistry",
        loinc_code="NOT-VALID-LOINC",
        value_type="numeric",
        standard_unit="mg/dL",
    )
    bad_loinc_res = TestResult(
        id=uuid.uuid4(),
        report_id=rep_id,
        parameter_id=bad_loinc_param.id,
        raw_parameter_name="Cholesterol",
        numeric_value=Decimal("195"),
        original_numeric_value=Decimal("195"),
        original_unit="mg/dL",
        unit="mg/dL",
        flag=ResultFlag.NORMAL,
        is_verified=True,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    bad_loinc_obs, bad_loinc_issue = map_result_to_fhir_observation(
        bad_loinc_res, report=report, parameter=bad_loinc_param
    )
    assert not any(
        c.get("system") == "http://loinc.org"
        for c in bad_loinc_obs["code"].get("coding", [])
    )
    assert bad_loinc_issue is not None
    assert bad_loinc_issue.code == "invalid_loinc_code"
    assert any(
        ext.get("valueCode") == "catalogue_local_only_invalid_loinc"
        for ext in bad_loinc_obs["extension"]
    )


def test_fhir_org_enumeration_expired_consent_and_rate_limit(
    ocr_env: dict,  # noqa: F811
    monkeypatch,
) -> None:
    """Verify org enumeration protection, expired consent enforcement, and FHIR rate limits."""
    ids = _seed_fhir_clinical_dataset(ocr_env)
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    org_b = ocr_env["org_b"]
    patient: Patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]
    consent = ocr_env["consent"]

    # 1. Doctor in Org A cannot enumerate or export Org B metadata -> 403
    org_enum_resp = client.get(
        f"/api/v1/fhir/organizations/{org_b.id}",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert org_enum_resp.status_code == 403

    # 2. Expired consent immediately fails closed for clinician FHIR export
    with SessionFactory() as db:
        con_row = db.get(PatientConsent, consent.id)
        assert con_row is not None
        con_row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        db.commit()

    expired_resp = client.get(
        f"/api/v1/fhir/patients/{patient.id}/reports/{ids['report_a_id']}",
        headers={
            "Authorization": f"Bearer {doc_token}",
            "X-Organization-ID": str(org_a.id),
        },
    )
    assert expired_resp.status_code == 403
    assert expired_resp.json()["error"]["code"] == "consent_required"

    # 3. Rate limit triggers HTTP 429 cleanly
    from app.api.deps import get_app_settings
    from app.core.config import get_settings

    base_settings = get_settings()
    tight_settings = base_settings.model_copy(
        update={"fhir_export_rate_limit_max": 2, "fhir_export_rate_limit_window_seconds": 60}
    )
    client.app.dependency_overrides[get_app_settings] = lambda: tight_settings  # type: ignore[union-attr]
    try:
        r1 = client.get(
            "/api/v1/fhir/patients/me/patient",
            headers={"Authorization": f"Bearer {ocr_env['patient_token']}"},
        )
        r2 = client.get(
            "/api/v1/fhir/patients/me/patient",
            headers={"Authorization": f"Bearer {ocr_env['patient_token']}"},
        )
        r3 = client.get(
            "/api/v1/fhir/patients/me/patient",
            headers={"Authorization": f"Bearer {ocr_env['patient_token']}"},
        )
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert r3.status_code == 429
    finally:
        client.app.dependency_overrides.pop(get_app_settings, None)  # type: ignore[union-attr]
        _ = monkeypatch
