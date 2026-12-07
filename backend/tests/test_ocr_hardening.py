"""Hardening tests for Milestone 04A.1: confidence separation, clinical roles, lifecycle, eval."""

import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.lab_parser import parse_lab_candidates_from_pages
from app.core.ocr_engine import PageTextResult
from app.models import (
    CandidateReviewStatus,
    LaboratoryReport,
    MedicalDocument,
    MembershipStatus,
    OrganizationMembership,
    OrganizationRole,
    ProcessingJobStatus,
    ResultFlag,
    TestResult,
    UserRole,
)
from tests.synthetic_ocr_eval_dataset import evaluate_parser_quality
from tests.test_ocr import (
    _create_user_and_login,
    _make_lab_image_bytes,
    _make_text_pdf,
    _upload_and_wait_ocr,
    ocr_env,  # noqa: F401
)


def test_confidence_separation_and_low_confidence_cannot_bypass_review(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]

    # 1. Embedded-text PDF: ocr_confidence is None; parser_confidence is heuristic.
    pdf_bytes = _make_text_pdf(["Hemoglobin: 13.5 g/dL", "Reference Range: 13.0 - 17.0"])
    pdf_doc_id, pdf_job = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="embedded_conf.pdf",
        content=pdf_bytes,
        mime_type="application/pdf",
    )
    assert pdf_job["extracted_pages"][0]["ocr_confidence"] is None

    pdf_results = client.get(
        f"/api/v1/documents/{pdf_doc_id}/extracted-results",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()
    cand = pdf_results["items"][0]
    assert cand["ocr_confidence"] is None
    assert Decimal(str(cand["parser_confidence"])) >= Decimal("0.90")
    assert cand["normalized_test_name"] is None
    assert cand["review_status"] == CandidateReviewStatus.PENDING.value

    # 2. Real PNG image: Tesseract populates numeric word-level ocr_confidence separately.
    png_bytes = _make_lab_image_bytes(
        ["Hemoglobin: 14.1 g/dL", "Reference Range: 13.0 - 17.0"], image_format="PNG"
    )
    png_doc_id, png_job = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="png_conf.png",
        content=png_bytes,
        mime_type="image/png",
    )
    assert png_job["extracted_pages"][0]["ocr_confidence"] is not None
    png_cand = client.get(
        f"/api/v1/documents/{png_doc_id}/extracted-results",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()["items"][0]
    assert png_cand["ocr_confidence"] is not None
    assert Decimal("0.0") <= Decimal(str(png_cand["ocr_confidence"])) <= Decimal("1.0")

    # 3. Low OCR engine confidence bounds extraction_confidence and forces needs_review.
    low_ocr_parsed = parse_lab_candidates_from_pages(
        [
            PageTextResult(
                page_number=1,
                method="ocr",
                text="Hemoglobin: 13.5 g/dL\nReference Range: 13.0 - 17.0",
                ocr_confidence=Decimal("0.5400"),
            )
        ]
    )
    assert len(low_ocr_parsed) == 1
    assert low_ocr_parsed[0].ocr_confidence == Decimal("0.5400")
    assert low_ocr_parsed[0].parser_confidence >= Decimal("0.85")
    assert low_ocr_parsed[0].extraction_confidence == Decimal("0.5400")
    assert low_ocr_parsed[0].needs_review is True
    assert "low_ocr_confidence" in (low_ocr_parsed[0].review_notes or "")


def test_org_admin_blocked_from_clinical_candidate_edit_approve_reject(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]

    with SessionFactory() as db:
        admin_user, admin_token = _create_user_and_login(
            client,
            db,
            email="ocr.orgadmin@example.org",
            full_name="Non-Clinical Org Admin",
            role=UserRole.ADMIN,
        )
        db.add(
            OrganizationMembership(
                user_id=admin_user.id,
                organization_id=org_a.id,
                role=OrganizationRole.ORG_ADMIN,
                status=MembershipStatus.ACTIVE,
            )
        )
        db.commit()

    pdf_bytes = _make_text_pdf(["Hemoglobin: 13.2 g/dL", "Reference Range: 13.0 - 17.0"])
    up = client.post(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {admin_token}"},
        data={"document_category": "laboratory_report"},
        files={"file": ("admin_upload.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == status.HTTP_201_CREATED
    doc_id = up.json()["id"]

    # ORG_ADMIN may trigger operational OCR extraction, wait for completion, and inspect status.
    proc_doc_id, _ = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="clinical_signoff.pdf",
        content=pdf_bytes,
        mime_type="application/pdf",
    )
    assert doc_id != proc_doc_id

    cand_id = client.get(
        f"/api/v1/documents/{proc_doc_id}/extracted-results",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()["items"][0]["id"]

    # ORG_ADMIN MUST NOT edit, approve, or reject clinical test results.
    assert (
        client.put(
            f"/api/v1/extracted-results/{cand_id}",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"result_value_original": "99.9"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        client.post(
            f"/api/v1/extracted-results/{cand_id}/approve",
            headers={"Authorization": f"Bearer {admin_token}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        client.post(
            f"/api/v1/extracted-results/{cand_id}/reject",
            headers={"Authorization": f"Bearer {admin_token}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    # Qualified DOCTOR approves cleanly and records exact approving user identity.
    approved = client.post(
        f"/api/v1/extracted-results/{cand_id}/approve",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert approved.status_code == status.HTTP_200_OK
    assert approved.json()["confirmed_result"]["approved_by_user_id"] == str(ocr_env["doctor"].id)


def test_reprocessing_preserves_approved_and_rejected_without_duplicates_and_concurrent_approval(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]
    lab_token = ocr_env["lab_token"]

    pdf_bytes = _make_text_pdf(
        [
            "Hemoglobin: 13.5 g/dL",
            "Reference Range: 13.0 - 17.0",
            "WBC Count: 7,500 cells/cumm",
            "Platelet Count: 250,000 /cumm",
            "Custom Marker: 12 CRITICAL",
        ]
    )
    doc_id, _ = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="reprocess_test.pdf",
        content=pdf_bytes,
        mime_type="application/pdf",
    )

    items = client.get(
        f"/api/v1/documents/{doc_id}/extracted-results",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()["items"]
    assert len(items) == 4
    hgb, wbc, plt_cand, custom_cand = items

    # 1. Approve Hemoglobin, Reject WBC Count, Edit Platelet Count.
    assert (
        client.post(
            f"/api/v1/extracted-results/{hgb['id']}/approve",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/extracted-results/{wbc['id']}/reject",
            headers={"Authorization": f"Bearer {doc_token}"},
            json={"rejection_reason": "Artifact"},
        ).status_code
        == 200
    )
    assert (
        client.put(
            f"/api/v1/extracted-results/{plt_cand['id']}",
            headers={"Authorization": f"Bearer {doc_token}"},
            json={"result_value_original": "255,000"},
        ).status_code
        == 200
    )

    # 2. Force-reprocess the completed document.
    reproc = client.post(
        f"/api/v1/documents/{doc_id}/process",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"force_reprocess": True},
    )
    assert reproc.status_code == status.HTTP_202_ACCEPTED

    for _ in range(100):
        st = client.get(
            f"/api/v1/documents/{doc_id}/processing",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).json()["status"]
        if st == ProcessingJobStatus.COMPLETED.value:
            break
        time.sleep(0.05)

    # Finalized Hemoglobin (APPROVED) & WBC (REJECTED) must NOT be duplicated or overwritten!
    after = client.get(
        f"/api/v1/documents/{doc_id}/extracted-results",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()
    after_names = [i["test_name_original"] for i in after["items"]]
    assert after_names.count("Hemoglobin") == 1
    assert after_names.count("WBC Count") == 1
    assert after_names.count("Platelet Count") == 1
    assert len(after["confirmed_results"]) == 1

    # 3. Concurrent approval race on the same candidate (Custom Marker): exactly one 200, one 409!
    refreshed_custom = [i for i in after["items"] if i["test_name_original"] == "Custom Marker"][0]
    refreshed_plt = [i for i in after["items"] if i["test_name_original"] == "Platelet Count"][0]

    def _approve_with(tok: str, cid: str) -> int:
        return client.post(
            f"/api/v1/extracted-results/{cid}/approve",
            headers={"Authorization": f"Bearer {tok}"},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_approve_with, doc_token, refreshed_custom["id"])
        f2 = pool.submit(_approve_with, lab_token, refreshed_custom["id"])
        statuses = sorted([f1.result(), f2.result()])
    assert statuses == [200, 409]

    # Concurrent approval of Platelet Count shares the single LaboratoryReport cleanly.
    assert _approve_with(lab_token, refreshed_plt["id"]) == 200

    with SessionFactory() as db:
        reports = db.scalars(select(LaboratoryReport)).all()
        assert len(reports) == 1
        results = db.scalars(select(TestResult)).all()
        assert len(results) == 3
        custom_res = [r for r in results if r.raw_parameter_name == "Custom Marker"][0]
        assert custom_res.parameter_id is None
        assert custom_res.flag == ResultFlag.QUALITY_ALERT


def test_document_lifecycle_archived_missing_blob_and_tampered_checksum(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]

    pdf_bytes = _make_text_pdf(["Hemoglobin: 13.5 g/dL", "Reference Range: 13.0 - 17.0"])
    doc_id, _ = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="lifecycle.pdf",
        content=pdf_bytes,
        mime_type="application/pdf",
    )
    cand_id = client.get(
        f"/api/v1/documents/{doc_id}/extracted-results",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()["items"][0]["id"]

    # Archive document -> blocks process, edit, approve, and reject cleanly.
    assert (
        client.delete(
            f"/api/v1/documents/{doc_id}",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/documents/{doc_id}/process",
            headers={"Authorization": f"Bearer {doc_token}"},
            json={"force_reprocess": True},
        ).status_code
        == 404
    )
    assert (
        client.put(
            f"/api/v1/extracted-results/{cand_id}",
            headers={"Authorization": f"Bearer {doc_token}"},
            json={"result_value_original": "14.0"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/extracted-results/{cand_id}/approve",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/extracted-results/{cand_id}/reject",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == 404
    )

    # Missing file on disk fails fast BEFORE queuing a job.
    up2 = client.post(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {doc_token}"},
        data={"document_category": "laboratory_report"},
        files={"file": ("missing_blob.pdf", pdf_bytes, "application/pdf")},
    )
    assert up2.status_code == 201
    missing_doc_id = up2.json()["id"]

    with SessionFactory() as db:
        d = db.scalar(
            select(MedicalDocument).where(MedicalDocument.id == uuid.UUID(missing_doc_id))
        )
        assert d is not None
        (Path(get_settings().document_storage_dir).resolve() / d.object_storage_key).unlink()

    missing_proc = client.post(
        f"/api/v1/documents/{missing_doc_id}/process",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert missing_proc.status_code == status.HTTP_404_NOT_FOUND
    assert missing_proc.json()["error"]["code"] == "document_blob_missing"

    # Tampered file fails integrity check during OCR execution.
    up3 = client.post(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {doc_token}"},
        data={"document_category": "laboratory_report"},
        files={"file": ("tampered.pdf", pdf_bytes, "application/pdf")},
    )
    tampered_doc_id = up3.json()["id"]
    with SessionFactory() as db:
        td = db.scalar(
            select(MedicalDocument).where(MedicalDocument.id == uuid.UUID(tampered_doc_id))
        )
        assert td is not None
        path = Path(get_settings().document_storage_dir).resolve() / td.object_storage_key
        path.write_bytes(b"%PDF-1.4\ntampered_payload")

    assert (
        client.post(
            f"/api/v1/documents/{tampered_doc_id}/process",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == 202
    )

    job_res = {}
    for _ in range(100):
        job_res = client.get(
            f"/api/v1/documents/{tampered_doc_id}/processing",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).json()
        if job_res["status"] == "failed":
            break
        time.sleep(0.05)
    assert job_res["status"] == "failed"
    assert job_res["error_code"] == "file_integrity_mismatch"


def test_synthetic_parser_quality_evaluation_benchmark() -> None:
    metrics = evaluate_parser_quality()
    assert metrics["total_expected"] >= 25
    assert metrics["test_name_accuracy"] >= 0.90  # type: ignore[operator]
    assert metrics["result_value_accuracy"] >= 0.90  # type: ignore[operator]
    assert metrics["unit_accuracy"] >= 0.85  # type: ignore[operator]
    assert metrics["reference_range_accuracy"] >= 0.85  # type: ignore[operator]
