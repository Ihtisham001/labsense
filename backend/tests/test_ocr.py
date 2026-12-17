"""Comprehensive tests for Milestone 04A OCR extraction, deterministic parsing, and review."""

import io
import time
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import fitz
import pytest
from fastapi import status
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_db_session
from app.core.config import Settings, get_settings
from app.core.lab_parser import parse_lab_candidates_from_pages
from app.core.ocr_engine import PageTextResult
from app.core.security import hash_password
from app.main import create_app
from app.models import (
    AuditLog,
    Base,
    CandidateReviewStatus,
    ConsentStatus,
    DocumentProcessingJob,
    ExtractedLabCandidate,
    LaboratoryReport,
    MembershipStatus,
    Organization,
    OrganizationMembership,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
    Patient,
    PatientConsent,
    PatientOrganization,
    PatientOrganizationStatus,
    ProcessingJobStatus,
    ReportValidationStatus,
    ResultFlag,
    TestParameter,
    TestResult,
    User,
    UserRole,
)
from app.services import ocr_service

SYNTHETIC_PASSWORD = "SynthOcrPassword123!"


def _make_text_pdf(lines: list[str], *, pages_count: int = 1) -> bytes:
    doc = fitz.open()
    for page_idx in range(pages_count):
        page = doc.new_page(width=595, height=842)
        y = 72
        for line in lines:
            text_line = line if pages_count == 1 else f"{line} (p{page_idx + 1})"
            page.insert_text((50, y), text_line, fontsize=12)
            y += 22
    raw = doc.tobytes()
    doc.close()
    return raw


def _make_lab_image_bytes(lines: list[str], *, image_format: str = "PNG") -> bytes:
    img = Image.new("RGB", (1300, 620), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=32)
    y = 48
    for line in lines:
        draw.text((48, y), line, fill=(0, 0, 0), font=font)
        y += 64
    buf = io.BytesIO()
    img.save(buf, format=image_format)
    return buf.getvalue()


def _make_scanned_pdf(lines: list[str]) -> bytes:
    png_bytes = _make_lab_image_bytes(lines, image_format="PNG")
    doc = fitz.open()
    page = doc.new_page(width=650, height=340)
    page.insert_image(fitz.Rect(10, 10, 640, 330), stream=png_bytes)
    raw = doc.tobytes()
    doc.close()
    return raw


def _create_user_and_login(
    client: TestClient,
    db: Session,
    *,
    email: str,
    full_name: str,
    role: UserRole,
) -> tuple[User, str]:
    user = User(
        email=email,
        full_name=full_name,
        role=role,
        password_hash=hash_password(SYNTHETIC_PASSWORD),
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": SYNTHETIC_PASSWORD},
    )
    assert resp.status_code == status.HTTP_200_OK
    return user, resp.json()["access_token"]


@pytest.fixture()
def ocr_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide file-backed SQLite DB + isolated storage so real worker threads run end-to-end."""
    db_path = tmp_path / "ocr_test.sqlite3"
    engine = create_engine(
        f"sqlite+pysqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )
    monkeypatch.setattr(ocr_service, "SessionLocal", TestingSessionLocal)

    app = create_app()

    def _override_db():
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db_session] = _override_db

    with TestClient(app) as client, TestingSessionLocal() as db:
        doctor, doctor_token = _create_user_and_login(
            client,
            db,
            email="ocr.doc@example.org",
            full_name="Dr. OCR Clinician",
            role=UserRole.DOCTOR,
        )
        lab, lab_token = _create_user_and_login(
            client,
            db,
            email="ocr.lab@example.org",
            full_name="Lab Specialist",
            role=UserRole.LABORATORY_STAFF,
        )
        viewer, viewer_token = _create_user_and_login(
            client,
            db,
            email="ocr.viewer@example.org",
            full_name="Org Viewer",
            role=UserRole.DOCTOR,
        )
        other_doc, other_doc_token = _create_user_and_login(
            client,
            db,
            email="ocr.other@example.org",
            full_name="Dr. Other Tenant",
            role=UserRole.DOCTOR,
        )
        patient_user, patient_token = _create_user_and_login(
            client,
            db,
            email="ocr.patient@example.org",
            full_name="Synthetic OCR Patient",
            role=UserRole.PATIENT,
        )
        other_patient_user, other_patient_token = _create_user_and_login(
            client,
            db,
            email="ocr.patient2@example.org",
            full_name="Other Patient",
            role=UserRole.PATIENT,
        )

        org_a = Organization(
            name="OCR Alpha Lab",
            organization_type=OrganizationType.DIAGNOSTIC_LAB,
            status=OrganizationStatus.ACTIVE,
        )
        org_b = Organization(
            name="OCR Beta Clinic",
            organization_type=OrganizationType.CLINIC,
            status=OrganizationStatus.ACTIVE,
        )
        db.add_all([org_a, org_b])
        db.flush()

        db.add_all(
            [
                OrganizationMembership(
                    user_id=doctor.id,
                    organization_id=org_a.id,
                    role=OrganizationRole.DOCTOR,
                    status=MembershipStatus.ACTIVE,
                ),
                OrganizationMembership(
                    user_id=lab.id,
                    organization_id=org_a.id,
                    role=OrganizationRole.LABORATORY_STAFF,
                    status=MembershipStatus.ACTIVE,
                ),
                OrganizationMembership(
                    user_id=viewer.id,
                    organization_id=org_a.id,
                    role=OrganizationRole.VIEWER,
                    status=MembershipStatus.ACTIVE,
                ),
                OrganizationMembership(
                    user_id=other_doc.id,
                    organization_id=org_b.id,
                    role=OrganizationRole.DOCTOR,
                    status=MembershipStatus.ACTIVE,
                ),
            ]
        )

        patient = Patient(
            user_id=patient_user.id,
            mrn="LS-OCR-001",
            full_name="Synthetic OCR Patient",
            email="ocr.patient@example.org",
            is_synthetic=True,
        )
        other_patient = Patient(
            user_id=other_patient_user.id,
            mrn="LS-OCR-002",
            full_name="Other Patient",
            email="ocr.patient2@example.org",
            is_synthetic=True,
        )
        db.add_all([patient, other_patient])
        db.flush()

        db.add(
            PatientOrganization(
                patient_id=patient.id,
                organization_id=org_a.id,
                external_patient_reference="OCR-EXT-001",
                status=PatientOrganizationStatus.ACTIVE,
            )
        )
        consent = PatientConsent(
            patient_id=patient.id,
            organization_id=org_a.id,
            purpose="clinical_review",
            status=ConsentStatus.GRANTED,
            granted_at=datetime.now(UTC) - timedelta(minutes=5),
            expires_at=datetime.now(UTC) + timedelta(days=30),
            recorded_by_user_id=patient_user.id,
            policy_version="v1.0",
        )
        hgb_param = TestParameter(
            code="HGB",
            name="Hemoglobin",
            category="Hematology",
            standard_unit="g/dL",
            reference_low=Decimal("13.0"),
            reference_high=Decimal("17.0"),
        )
        db.add_all([consent, hgb_param])
        db.commit()

        yield {
            "client": client,
            "session_factory": TestingSessionLocal,
            "org_a": org_a,
            "org_b": org_b,
            "patient": patient,
            "doctor": doctor,
            "doctor_token": doctor_token,
            "lab_token": lab_token,
            "viewer_token": viewer_token,
            "other_doc_token": other_doc_token,
            "patient_token": patient_token,
            "other_patient_token": other_patient_token,
            "consent": consent,
        }

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def _upload_and_wait_ocr(
    client: TestClient,
    *,
    org_id: uuid.UUID,
    patient_id: uuid.UUID,
    token: str,
    filename: str,
    content: bytes,
    mime_type: str,
    expect_status: str = "completed",
) -> tuple[str, dict]:
    up = client.post(
        f"/api/v1/organizations/{org_id}/patients/{patient_id}/documents",
        headers={"Authorization": f"Bearer {token}"},
        data={"document_category": "laboratory_report"},
        files={"file": (filename, content, mime_type)},
    )
    assert up.status_code == status.HTTP_201_CREATED, up.text
    doc_id = up.json()["id"]

    proc = client.post(
        f"/api/v1/documents/{doc_id}/process",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert proc.status_code == status.HTTP_202_ACCEPTED, proc.text

    deadline = time.monotonic() + 20.0
    job_payload: dict = {}
    while time.monotonic() < deadline:
        poll = client.get(
            f"/api/v1/documents/{doc_id}/processing",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert poll.status_code == status.HTTP_200_OK
        job_payload = poll.json()
        if job_payload["status"] in ("completed", "failed"):
            break
        time.sleep(0.05)

    assert job_payload.get("status") == expect_status, job_payload
    return doc_id, job_payload


def test_text_pdf_extraction_and_full_human_review_approval_rejection_workflow(
    ocr_env: dict,
) -> None:
    client: TestClient = ocr_env["client"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]
    SessionFactory = ocr_env["session_factory"]

    pdf_bytes = _make_text_pdf(
        [
            "Specimen: Whole Blood",
            "Collection Date: 2026-12-01",
            "Patient ID: 987654",
            "Phone: 5551234567",
            "Hemoglobin: 13.5 g/dL",
            "Reference Range: 13.0 - 17.0",
            "WBC Count: 7,500 cells/cumm",
            "Reference Range: 4,000 - 11,000",
            "Platelet Count: 250,000 /cumm",
            "Reference Range: 150,000 - 450,000",
            "Urine Ketones: Negative",
        ]
    )
    doc_id, job = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="synthetic_cbc.pdf",
        content=pdf_bytes,
        mime_type="application/pdf",
    )
    assert job["extraction_method"] == "pymupdf_text"
    assert job["page_count"] == 1
    assert "Hemoglobin: 13.5 g/dL" in job["extracted_text"]

    # Immediately after OCR: candidates exist as pending, ZERO confirmed TestResults exist!
    listed = client.get(
        f"/api/v1/documents/{doc_id}/extracted-results",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert listed.status_code == status.HTTP_200_OK
    payload = listed.json()
    assert payload["confirmed_results"] == []
    names = [item["test_name_original"] for item in payload["items"]]
    assert names == ["Hemoglobin", "WBC Count", "Platelet Count", "Urine Ketones"]
    assert "Patient ID" not in names
    assert "Phone" not in names

    hgb = payload["items"][0]
    wbc = payload["items"][1]
    ketones = payload["items"][3]
    assert hgb["review_status"] == CandidateReviewStatus.PENDING.value
    assert hgb["reference_range_original"] == "13.0 - 17.0"
    assert wbc["result_value_original"] == "7,500"
    assert Decimal(str(wbc["numeric_value"])) == Decimal("7500")
    assert ketones["is_numeric"] is False
    assert ketones["result_value_original"] == "Negative"

    # Edit Hemoglobin before approval -> still unconfirmed until explicit approve!
    edited = client.put(
        f"/api/v1/extracted-results/{hgb['id']}",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"result_value_original": "13.8", "printed_flag": "H"},
    )
    assert edited.status_code == status.HTTP_200_OK
    assert edited.json()["review_status"] == CandidateReviewStatus.EDITED.value
    assert edited.json()["result_value_original"] == "13.8"

    # Approve Hemoglobin -> persists confirmed TestResult linked to LaboratoryReport.
    approved = client.post(
        f"/api/v1/extracted-results/{hgb['id']}/approve",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert approved.status_code == status.HTTP_200_OK
    app_data = approved.json()
    assert app_data["candidate"]["review_status"] == CandidateReviewStatus.APPROVED.value
    assert app_data["confirmed_result"]["is_verified"] is True
    assert Decimal(str(app_data["confirmed_result"]["numeric_value"])) == Decimal("13.8")
    assert app_data["confirmed_result"]["reference_range_text"] == "13.0 - 17.0"

    # Duplicate approval must fail closed with 409 without creating a second TestResult.
    dup_approve = client.post(
        f"/api/v1/extracted-results/{hgb['id']}/approve",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert dup_approve.status_code == status.HTTP_409_CONFLICT
    assert dup_approve.json()["error"]["code"] == "candidate_already_approved"

    # Reject WBC Count -> cannot subsequently be approved!
    rejected = client.post(
        f"/api/v1/extracted-results/{wbc['id']}/reject",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"rejection_reason": "Smear clumping artifact"},
    )
    assert rejected.status_code == status.HTTP_200_OK
    assert rejected.json()["review_status"] == CandidateReviewStatus.REJECTED.value

    approve_rejected = client.post(
        f"/api/v1/extracted-results/{wbc['id']}/approve",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert approve_rejected.status_code == status.HTTP_409_CONFLICT
    assert approve_rejected.json()["error"]["code"] == "candidate_rejected_cannot_approve"

    with SessionFactory() as db:
        results = db.scalars(select(TestResult)).all()
        assert len(results) == 1
        assert results[0].flag == ResultFlag.HIGH
        reports = db.scalars(select(LaboratoryReport)).all()
        assert len(reports) == 1
        assert reports[0].validation_status == ReportValidationStatus.PENDING_REVIEW

        # Verify audit actions exclude raw extracted medical text & values.
        logs = db.scalars(select(AuditLog)).all()
        actions = {log.action for log in logs}
        assert {
            "ocr_processing_requested",
            "ocr_processing_completed",
            "ocr_candidate_edited",
            "ocr_candidate_approved",
            "ocr_candidate_rejected",
        }.issubset(actions)
        for log in logs:
            meta_str = str(log.metadata_json or {})
            assert "13.8" not in meta_str
            assert "Hemoglobin" not in meta_str


def test_real_tesseract_ocr_on_scanned_pdf_png_and_jpeg(ocr_env: dict) -> None:
    client: TestClient = ocr_env["client"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    lab_token = ocr_env["lab_token"]

    sample_lines = [
        "Hemoglobin: 14.2 g/dL",
        "Reference Range: 13.0 - 17.0",
        "WBC Count: 6800 cells/cumm",
    ]

    # 1. Scanned PDF (image-only, zero text layer) -> real PyMuPDF rasterize + Tesseract OCR.
    scanned_pdf = _make_scanned_pdf(sample_lines)
    pdf_doc_id, pdf_job = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=lab_token,
        filename="scanned_report.pdf",
        content=scanned_pdf,
        mime_type="application/pdf",
    )
    assert pdf_job["extraction_method"] == "pymupdf_ocr"
    assert "Hemoglobin" in pdf_job["extracted_text"]

    # 2. Real PNG image -> Pillow preprocessing + Tesseract OCR.
    png_bytes = _make_lab_image_bytes(sample_lines, image_format="PNG")
    png_doc_id, png_job = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=lab_token,
        filename="lab_scan.png",
        content=png_bytes,
        mime_type="image/png",
    )
    assert png_job["extraction_method"] == "tesseract_image"
    assert "Hemoglobin" in png_job["extracted_text"]

    # 3. Real JPEG image -> Pillow preprocessing + Tesseract OCR.
    jpeg_bytes = _make_lab_image_bytes(sample_lines, image_format="JPEG")
    jpeg_doc_id, jpeg_job = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=lab_token,
        filename="lab_scan.jpg",
        content=jpeg_bytes,
        mime_type="image/jpeg",
    )
    assert jpeg_job["extraction_method"] == "tesseract_image"
    assert "Hemoglobin" in jpeg_job["extracted_text"]

    # Confirm extracted candidates exist and NO results auto-confirmed across any format.
    for d_id in (pdf_doc_id, png_doc_id, jpeg_doc_id):
        res = client.get(
            f"/api/v1/documents/{d_id}/extracted-results",
            headers={"Authorization": f"Bearer {lab_token}"},
        )
        assert res.status_code == status.HTTP_200_OK
        body = res.json()
        assert body["total"] >= 1
        assert body["confirmed_results"] == []


def test_corrupted_files_page_limit_empty_extraction_and_retry_recovery(
    ocr_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = ocr_env["client"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]
    SessionFactory = ocr_env["session_factory"]

    # 1. Corrupted PDF fails cleanly.
    bad_pdf = b"%PDF-1.4\n%%%broken_xref_and_objects"
    corrupt_pdf_id, bad_pdf_job = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="corrupted.pdf",
        content=bad_pdf,
        mime_type="application/pdf",
        expect_status="failed",
    )
    assert bad_pdf_job["error_code"] == "malformed_pdf"

    # Retry failed job up to OCR_MAX_RETRIES=1, then exceed retry cap.
    monkeypatch.setenv("OCR_MAX_RETRIES", "1")
    get_settings.cache_clear()
    retry_resp = client.post(
        f"/api/v1/documents/{corrupt_pdf_id}/process",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert retry_resp.status_code == status.HTTP_202_ACCEPTED
    assert retry_resp.json()["retry_count"] == 1
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        st = client.get(
            f"/api/v1/documents/{corrupt_pdf_id}/processing",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).json()["status"]
        if st == "failed":
            break
        time.sleep(0.05)

    exceeded_retry = client.post(
        f"/api/v1/documents/{corrupt_pdf_id}/process",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert exceeded_retry.status_code == status.HTTP_409_CONFLICT
    assert exceeded_retry.json()["error"]["code"] == "ocr_retry_limit_exceeded"
    monkeypatch.delenv("OCR_MAX_RETRIES", raising=False)
    get_settings.cache_clear()

    # 2. Corrupted PNG passes magic-byte header but fails image decode safely.
    bad_png = (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR\x00\x00\x00\x10\x00\x00\x00\x10\x08\x02\x00\x00\x00corrupt!"
    )
    _, bad_img_job = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="broken.png",
        content=bad_png,
        mime_type="image/png",
        expect_status="failed",
    )
    assert bad_img_job["error_code"] == "malformed_image"

    # 3. Excessive page count rejected cleanly.
    monkeypatch.setenv("OCR_MAX_PAGES", "2")
    get_settings.cache_clear()
    four_page_pdf = _make_text_pdf(["Hemoglobin: 13.5 g/dL"], pages_count=4)
    _, page_limit_job = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="too_many_pages.pdf",
        content=four_page_pdf,
        mime_type="application/pdf",
        expect_status="failed",
    )
    assert page_limit_job["error_code"] == "page_limit_exceeded"
    monkeypatch.delenv("OCR_MAX_PAGES", raising=False)
    get_settings.cache_clear()

    # 4. Empty text extraction (blank white image) completes gracefully with 0 candidates.
    blank_buf = io.BytesIO()
    Image.new("RGB", (900, 300), color=(255, 255, 255)).save(blank_buf, format="PNG")
    blank_id, blank_job = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="blank.png",
        content=blank_buf.getvalue(),
        mime_type="image/png",
    )
    assert blank_job["extraction_method"] == "none"

    # Duplicate job protection: active queued job blocks concurrent duplicate dispatch.
    with SessionFactory() as db:
        active_job = DocumentProcessingJob(
            document_id=uuid.UUID(blank_id),
            organization_id=org_a.id,
            patient_id=patient.id,
            status=ProcessingJobStatus.QUEUED,
            processing_stage="queued",
            retry_count=1,
        )
        db.add(active_job)
        db.commit()

    dup_job = client.post(
        f"/api/v1/documents/{blank_id}/process",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"force_reprocess": True},
    )
    assert dup_job.status_code == status.HTTP_409_CONFLICT
    assert dup_job.json()["error"]["code"] == "processing_already_in_progress"


def test_ambiguous_parsing_and_ocr_authorization_consent_isolation(ocr_env: dict) -> None:
    # Ambiguous deterministic parser test: missing unit & noisy tail flagged for review.
    pages = [
        PageTextResult(
            page_number=1,
            method="ocr",
            text="Hemoglobin: 11.2 HIGH approx review\nCustom Marker: 42\nInvoice: 10023",
        )
    ]
    parsed = parse_lab_candidates_from_pages(pages)
    assert len(parsed) == 1
    assert parsed[0].test_name_original == "Hemoglobin"
    assert parsed[0].printed_flag == "HIGH"
    assert parsed[0].needs_review is True
    assert parsed[0].extraction_confidence < Decimal("0.85")

    # End-to-end authorization checks on OCR routes.
    client: TestClient = ocr_env["client"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]

    pdf_bytes = _make_text_pdf(["Hemoglobin: 13.5 g/dL", "Reference Range: 13.0 - 17.0"])
    doc_id, _ = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="auth_check.pdf",
        content=pdf_bytes,
        mime_type="application/pdf",
    )
    cand_id = client.get(
        f"/api/v1/documents/{doc_id}/extracted-results",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()["items"][0]["id"]

    # 1. Owning patient may READ processing & results, but CANNOT process/edit/approve/reject.
    assert (
        client.get(
            f"/api/v1/documents/{doc_id}/extracted-results",
            headers={"Authorization": f"Bearer {ocr_env['patient_token']}"},
        ).status_code
        == status.HTTP_200_OK
    )
    for method, path in (
        ("POST", f"/api/v1/documents/{doc_id}/process"),
        ("PUT", f"/api/v1/extracted-results/{cand_id}"),
        ("POST", f"/api/v1/extracted-results/{cand_id}/approve"),
        ("POST", f"/api/v1/extracted-results/{cand_id}/reject"),
    ):
        resp = client.request(
            method,
            path,
            headers={"Authorization": f"Bearer {ocr_env['patient_token']}"},
            json={"test_name_original": "Edited"} if method == "PUT" else None,
        )
        assert resp.status_code == status.HTTP_403_FORBIDDEN

    # 2. Other tenant doctor, VIEWER, and unrelated patient are blocked on ALL OCR routes.
    for bad_token in (
        ocr_env["other_doc_token"],
        ocr_env["viewer_token"],
        ocr_env["other_patient_token"],
    ):
        assert (
            client.get(
                f"/api/v1/documents/{doc_id}/extracted-results",
                headers={"Authorization": f"Bearer {bad_token}"},
            ).status_code
            == status.HTTP_403_FORBIDDEN
        )
        assert (
            client.post(
                f"/api/v1/extracted-results/{cand_id}/approve",
                headers={"Authorization": f"Bearer {bad_token}"},
            ).status_code
            == status.HTTP_403_FORBIDDEN
        )

    # 3. Consent revocation immediately blocks Org A clinical staff.
    revoke = client.post(
        f"/api/v1/consents/{ocr_env['consent'].id}/revoke",
        headers={"Authorization": f"Bearer {ocr_env['patient_token']}"},
        json={"revocation_reason": "Revoke OCR access"},
    )
    assert revoke.status_code == status.HTTP_200_OK
    assert (
        client.get(
            f"/api/v1/documents/{doc_id}/extracted-results",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        client.post(
            f"/api/v1/extracted-results/{cand_id}/approve",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    with ocr_env["session_factory"]() as db:
        denied = db.scalars(
            select(AuditLog).where(AuditLog.action == "ocr_access_denied")
        ).all()
        assert len(denied) >= 6
        assert db.scalar(select(ExtractedLabCandidate)) is not None

    # Verify Celery fail-closed setting in staging/prod.
    staging_settings = Settings(
        environment="staging",
        auth_jwt_secret="x" * 40,
        cors_origins=["https://app.labsense.example"],
    )
    assert staging_settings.effective_ocr_processing_backend == "celery_unconfigured"
