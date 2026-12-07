"""Comprehensive tests for Milestone 05A: Secure Longitudinal Report Generation."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.core.storage import LocalPrivateFilesystemStorage
from app.core.test_catalogue_seed import ensure_catalogue_seeded
from app.models import (
    AuditLog,
    AuthSession,
    ConsentStatus,
    GeneratedReport,
    LaboratoryReport,
    LabReferenceInterval,
    MembershipStatus,
    OrganizationMembership,
    OrganizationRole,
    Patient,
    PatientConsent,
    PatientOrganization,
    PatientOrganizationStatus,
    ReportValidationStatus,
    TestParameter,
    TestResult,
    User,
    UserRole,
)
from app.schemas.report import GenerateLongitudinalReportRequest
from app.services.report_service import generate_longitudinal_report
from tests.test_analytics import _seed_report_with_results
from tests.test_ocr import _make_text_pdf, _upload_and_wait_ocr, ocr_env  # noqa: F401


def _extract_pdf_text(pdf_bytes: bytes) -> str:
    assert pdf_bytes.startswith(b"%PDF-")
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    return "\n".join(page.get_text() for page in doc)


def test_report_generation_pdf_content_provenance_date_filter_and_verified_only(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    org_b = ocr_env["org_b"]
    patient: Patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]
    patient_token = ocr_env["patient_token"]

    with SessionFactory() as db:
        ensure_catalogue_seeded(db)
        pat_row = db.get(Patient, patient.id)
        assert pat_row is not None
        pat_row.sex = "female"
        pat_row.date_of_birth = date(1992, 6, 15)

        glu = db.scalar(select(TestParameter).where(TestParameter.code == "GLU_FASTING"))
        hgb = db.scalar(select(TestParameter).where(TestParameter.code == "HGB"))
        hba1c = db.scalar(select(TestParameter).where(TestParameter.code == "HBA1C"))
        assert glu and hgb and hba1c

        db.add(
            PatientOrganization(
                patient_id=pat_row.id,
                organization_id=org_b.id,
                external_patient_reference="RPT-B-01",
                status=PatientOrganizationStatus.ACTIVE,
            )
        )
        db.add(
            PatientConsent(
                patient_id=pat_row.id,
                organization_id=org_b.id,
                purpose="clinical_review",
                status=ConsentStatus.GRANTED,
                granted_at=datetime.now(UTC) - timedelta(days=5),
                expires_at=datetime.now(UTC) + timedelta(days=30),
                policy_version="v1.0",
            )
        )
        db.add(
            LabReferenceInterval(
                organization_id=org_a.id,
                parameter_id=glu.id,
                laboratory_name="Org A Central Lab",
                unit="mg/dL",
                sex_applicability="all",
                reference_low=Decimal("70"),
                reference_high=Decimal("99"),
                is_active=True,
            )
        )

        # January: Glucose 5.0 mmol/L (will convert to mg/dL with provenance)
        _seed_report_with_results(
            db,
            patient_id=pat_row.id,
            organization_id=org_a.id,
            lab_name="Org A Central Lab",
            report_code="RPT-A-JAN",
            collected_at=datetime(2026, 1, 15, 9, 0, tzinfo=UTC),
            results=[
                {
                    "parameter_id": glu.id,
                    "raw_name": "FBS",
                    "numeric_value": Decimal("5.0"),
                    "original_value_text": "5.0",
                    "unit": "mmol/L",
                },
                {
                    "parameter_id": hgb.id,
                    "raw_name": "Hemoglobin",
                    "numeric_value": Decimal("13.2"),
                    "original_value_text": "13.2",
                    "unit": "g/dL",
                },
                # Unverified result (MUST NEVER appear in report!)
                {
                    "parameter_id": hgb.id,
                    "raw_name": "Unverified Secret HGB",
                    "numeric_value": Decimal("99.9"),
                    "original_value_text": "99.9",
                    "unit": "g/dL",
                    "is_verified": False,
                },
            ],
        )
        # May: Glucose 135 mg/dL (triggers outside reference & >25% shift flags)
        _seed_report_with_results(
            db,
            patient_id=pat_row.id,
            organization_id=org_a.id,
            lab_name="Org A Central Lab",
            report_code="RPT-A-MAY",
            collected_at=datetime(2026, 5, 20, 9, 0, tzinfo=UTC),
            results=[
                {
                    "parameter_id": glu.id,
                    "raw_name": "Fasting Glucose",
                    "numeric_value": Decimal("135"),
                    "original_value_text": "135",
                    "unit": "mg/dL",
                },
                {
                    "parameter_id": None,
                    "raw_name": "Custom Marker Alpha",
                    "numeric_value": Decimal("42.5"),
                    "original_value_text": "42.5",
                    "unit": "U/mL",
                },
            ],
        )
        # REJECTED report (MUST NEVER appear!)
        rej_rep = LaboratoryReport(
            patient_id=pat_row.id,
            organization_id=org_a.id,
            lab_name="Org A Central Lab",
            report_code="RPT-REJECTED",
            collected_at=datetime(2026, 6, 1, 9, 0, tzinfo=UTC),
            validation_status=ReportValidationStatus.REJECTED,
        )
        db.add(rej_rep)
        db.flush()
        db.add(
            TestResult(
                report_id=rej_rep.id,
                parameter_id=hgb.id,
                raw_parameter_name="Rejected HGB",
                numeric_value=Decimal("88.8"),
                unit="g/dL",
                original_value_text="88.8",
                original_numeric_value=Decimal("88.8"),
                original_unit="g/dL",
                is_verified=True,
            )
        )
        # Org B measurement (for patient multi-lab report, hidden from Org A)
        _seed_report_with_results(
            db,
            patient_id=pat_row.id,
            organization_id=org_b.id,
            lab_name="Org B Partner Lab",
            report_code="RPT-B-AUG",
            collected_at=datetime(2026, 8, 10, 9, 0, tzinfo=UTC),
            results=[
                {
                    "parameter_id": hba1c.id,
                    "raw_name": "HbA1c",
                    "numeric_value": Decimal("6.1"),
                    "original_value_text": "6.1",
                    "unit": "%",
                }
            ],
        )
        db.commit()

    # Upload an unapproved pending OCR candidate -> MUST NOT appear in generated PDF!
    _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="pending_ocr_excluded.pdf",
        content=_make_text_pdf(["Platelet Count: 777000 /cumm (150000-450000)"]),
        mime_type="application/pdf",
    )

    # 1. Org A Doctor generates report -> must expose Org A verified data only.
    gen_resp = client.post(
        f"/api/v1/reports/patients/{patient.id}",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={"title": "Org A Longitudinal Summary"},
    )
    assert gen_resp.status_code == 201, gen_resp.text
    meta = gen_resp.json()
    assert meta["title"] == "Org A Longitudinal Summary"
    assert meta["measurement_count"] == 4
    assert meta["biomarker_count"] == 2
    assert meta["unmapped_result_count"] == 1
    assert meta["flag_count"] >= 2
    assert meta["mime_type"] == "application/pdf"
    assert "object_storage_key" not in meta
    assert "object_storage_bucket" not in meta

    # Download generated PDF and verify structured contents
    dl_resp = client.get(
        f"/api/v1/reports/{meta['id']}/download",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert dl_resp.status_code == 200
    assert dl_resp.headers["content-type"].startswith("application/pdf")
    assert dl_resp.headers["x-content-type-options"] == "nosniff"
    assert dl_resp.headers["x-frame-options"] == "DENY"
    assert "sandbox" in dl_resp.headers["content-security-policy"]
    assert "attachment" in dl_resp.headers["content-disposition"]

    pdf_text = _extract_pdf_text(dl_resp.content)
    assert "Org A Longitudinal Summary" in pdf_text
    assert meta["report_identifier"] in pdf_text
    assert pat_row.mrn in pdf_text
    assert "Org A Central Lab" in pdf_text
    assert "5.0 mmol/L" in pdf_text
    assert "135 mg/dL" in pdf_text
    assert "Custom Marker Alpha" in pdf_text
    assert "Unit Conversion Provenance" in pdf_text
    pdf_flat = pdf_text.replace("\n", "")
    assert "outside_reference_interval" in pdf_flat
    assert "large_consecutive_change" in pdf_flat
    # Ensure unverified / rejected / pending OCR / cross-tenant data are excluded
    assert "99.9" not in pdf_text
    assert "88.8" not in pdf_text
    assert "777000" not in pdf_text
    assert "Org B Partner Lab" not in pdf_text

    # 2. Date-range filtered report (May only -> 2 results: Fasting Glucose 135 & Custom Marker)
    may_resp = client.post(
        f"/api/v1/reports/patients/{patient.id}",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={
            "title": "May Filtered Report",
            "start_date": "2026-05-01",
            "end_date": "2026-05-31",
        },
    )
    assert may_resp.status_code == 201
    assert may_resp.json()["measurement_count"] == 2
    may_pdf = _extract_pdf_text(
        client.get(
            f"/api/v1/reports/{may_resp.json()['id']}/download",
            headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        ).content
    )
    assert "135 mg/dL" in may_pdf
    assert "5.0 mmol/L" not in may_pdf

    # 3. Patient generates own multi-lab report via /patients/me -> includes Org B HbA1c too!
    pat_gen = client.post(
        "/api/v1/reports/patients/me",
        headers={"Authorization": f"Bearer {patient_token}"},
        json={},
    )
    assert pat_gen.status_code == 201
    pat_meta = pat_gen.json()
    assert pat_meta["scope_mode"] == "patient_self_multi_lab"
    assert pat_meta["measurement_count"] == 5
    pat_pdf = _extract_pdf_text(
        client.get(
            f"/api/v1/reports/{pat_meta['id']}/download",
            headers={"Authorization": f"Bearer {patient_token}"},
        ).content
    )
    assert "Org A Central Lab" in pat_pdf
    assert "Org B Partner Lab" in pat_pdf
    assert "6.1 %" in pat_pdf


def test_report_empty_history_and_malformed_requests(ocr_env: dict) -> None:  # noqa: F811
    client: TestClient = ocr_env["client"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]

    # Empty patient history still builds a clean non-diagnostic PDF notice.
    empty_resp = client.post(
        f"/api/v1/reports/patients/{patient.id}",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={"title": "Empty Window Check"},
    )
    assert empty_resp.status_code == 201
    assert empty_resp.json()["measurement_count"] == 0
    pdf_text = _extract_pdf_text(
        client.get(
            f"/api/v1/reports/{empty_resp.json()['id']}/download",
            headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        ).content
    )
    assert "No Verified Laboratory Measurements Found" in pdf_text

    # Inverted date range & unknown extra body fields fail closed with 422.
    bad_range = client.post(
        f"/api/v1/reports/patients/{patient.id}",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={"start_date": "2026-10-01", "end_date": "2026-01-01"},
    )
    assert bad_range.status_code == 422

    bad_extra = client.post(
        f"/api/v1/reports/patients/{patient.id}",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={"unexpected_field": "x"},
    )
    assert bad_extra.status_code == 422


def test_report_authorization_org_admin_viewer_cross_tenant_revocation_and_audit(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    org_b = ocr_env["org_b"]
    patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]
    viewer_token = ocr_env["viewer_token"]
    other_doc_token = ocr_env["other_doc_token"]
    patient_token = ocr_env["patient_token"]
    other_patient_token = ocr_env["other_patient_token"]
    consent = ocr_env["consent"]

    with SessionFactory() as db:
        admin_user = User(
            email="orgadmin.reports@example.org",
            full_name="Report Org Admin",
            role=UserRole.ADMIN,
            password_hash=hash_password("StrongTestPass!123"),
            is_active=True,
        )
        db.add(admin_user)
        db.flush()
        db.add(
            OrganizationMembership(
                user_id=admin_user.id,
                organization_id=org_a.id,
                role=OrganizationRole.ORG_ADMIN,
                status=MembershipStatus.ACTIVE,
            )
        )
        sess = AuthSession(
            user_id=admin_user.id,
            expires_at=datetime.now(UTC) + timedelta(hours=2),
        )
        db.add(sess)
        db.flush()
        admin_token, _ = create_access_token(
            user_id=admin_user.id,
            session_id=sess.id,
            role=admin_user.role,
            settings=get_settings(),
        )
        db.commit()

    # 1. ORG_ADMIN allowed (consented read-only analytics/report policy) & VIEWER denied.
    org_admin_gen = client.post(
        f"/api/v1/reports/patients/{patient.id}",
        headers={"Authorization": f"Bearer {admin_token}", "X-Organization-Id": str(org_a.id)},
        json={},
    )
    assert org_admin_gen.status_code == 201
    org_report_id = org_admin_gen.json()["id"]

    assert (
        client.post(
            f"/api/v1/reports/patients/{patient.id}",
            headers={
                "Authorization": f"Bearer {viewer_token}",
                "X-Organization-Id": str(org_a.id),
            },
            json={},
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/reports/{org_report_id}/download",
            headers={
                "Authorization": f"Bearer {viewer_token}",
                "X-Organization-Id": str(org_a.id),
            },
        ).status_code
        == 403
    )

    # 2. Cross-tenant doctor & mismatched header rejected; other patient rejected.
    assert (
        client.post(
            f"/api/v1/reports/patients/{patient.id}",
            headers={
                "Authorization": f"Bearer {other_doc_token}",
                "X-Organization-Id": str(org_b.id),
            },
            json={},
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/reports/{org_report_id}/download",
            headers={
                "Authorization": f"Bearer {other_doc_token}",
                "X-Organization-Id": str(org_b.id),
            },
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/reports/{org_report_id}/download",
            headers={"Authorization": f"Bearer {other_patient_token}"},
        ).status_code
        == 403
    )

    # 3. Patient creates multi-lab self-report; Org A doctor MUST NOT download it!
    pat_gen = client.post(
        "/api/v1/reports/patients/me",
        headers={"Authorization": f"Bearer {patient_token}"},
        json={},
    )
    assert pat_gen.status_code == 201
    pat_report_id = pat_gen.json()["id"]
    assert (
        client.get(
            f"/api/v1/reports/{pat_report_id}/download",
            headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        ).status_code
        == 403
    )

    # 4. Revoke consent -> org report download AND new generation immediately fail closed!
    with SessionFactory() as db:
        c_row = db.get(PatientConsent, consent.id)
        assert c_row is not None
        c_row.status = ConsentStatus.REVOKED
        c_row.revoked_at = datetime.now(UTC)
        db.commit()

    revoked_dl = client.get(
        f"/api/v1/reports/{org_report_id}/download",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert revoked_dl.status_code == 403
    assert revoked_dl.json()["error"]["code"] == "consent_required"

    revoked_gen = client.post(
        f"/api/v1/reports/patients/{patient.id}",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={},
    )
    assert revoked_gen.status_code == 403
    assert revoked_gen.json()["error"]["code"] == "consent_required"

    # 5. History listing for patient + audit event verification.
    list_resp = client.get(
        "/api/v1/reports/patients/me",
        headers={"Authorization": f"Bearer {patient_token}"},
    )
    assert list_resp.status_code == 200
    assert list_resp.json()["total"] >= 2

    with SessionFactory() as db:
        actions = set(db.scalars(select(AuditLog.action)).all())
        assert {
            "report_generated",
            "report_viewed",
            "report_access_denied",
        }.issubset(actions)


def test_report_generation_failure_cleanup_and_orphan_prevention(
    ocr_env: dict,  # noqa: F811
    tmp_path: Path,
) -> None:
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doctor = ocr_env["doctor"]

    storage_dir = tmp_path / "report_failure_storage"
    storage = LocalPrivateFilesystemStorage(root_dir=storage_dir, bucket="test-bucket")

    def _failing_renderer(**_kwargs) -> bytes:
        raise RuntimeError("Simulated PDF rendering crash")

    with SessionFactory() as db:
        doc_user = db.get(User, doctor.id)
        assert doc_user is not None
        try:
            generate_longitudinal_report(
                db,
                settings=get_settings(),
                current_user=doc_user,
                patient_id=patient.id,
                request=GenerateLongitudinalReportRequest(title="Failing Build"),
                organization_id_header=org_a.id,
                storage_backend=storage,
                pdf_renderer=_failing_renderer,
            )
            raise AssertionError("Expected report_pdf_generation_failed AppError")
        except Exception as exc:
            assert getattr(exc, "error_code", None) == "report_pdf_generation_failed"

        # No GeneratedReport row persisted, no orphaned PDF file left, failure audited.
        assert db.scalars(select(GeneratedReport)).all() == []
        assert list(storage_dir.rglob("*.pdf")) == []
        actions = set(db.scalars(select(AuditLog.action)).all())
        assert "report_generation_failed" in actions
