"""Audit hardening tests for Milestone 04A.2: reprocessing, worker consent, multi-report."""

import uuid
from collections.abc import Callable
from concurrent.futures import Future

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.processing_queue import DocumentProcessingDispatcher
from app.models import (
    AuditLog,
    CandidateReviewStatus,
    DocumentProcessingJob,
    DocumentProcessingStatus,
    ExtractedLabCandidate,
    LaboratoryReport,
    MembershipStatus,
    OrganizationMembership,
    ProcessingJobStatus,
    ReportValidationStatus,
    TestResult,
)
from app.services.ocr_service import execute_ocr_processing_job
from tests.test_ocr import (
    _make_text_pdf,
    _upload_and_wait_ocr,
    ocr_env,  # noqa: F401
)


class _DeferredDispatcher(DocumentProcessingDispatcher):
    """Captures enqueued job IDs so tests can revoke consent before worker execution."""

    backend_name = "deferred_test_dispatcher"

    def __init__(self) -> None:
        self.queued: list[tuple[uuid.UUID, Callable[[uuid.UUID], None]]] = []

    def dispatch(
        self,
        *,
        job_id: uuid.UUID,
        worker_fn: Callable[[uuid.UUID], None],
    ) -> Future[None] | None:
        self.queued.append((job_id, worker_fn))
        return None


def test_force_reprocess_preserves_edited_pending_approved_rejected_and_history(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]

    pdf_bytes = _make_text_pdf(
        [
            "Hemoglobin: 13.5 g/dL",
            "Reference Range: 13.0 - 17.0",
            "WBC Count: 7,500 cells/cumm",
            "Reference Range: 4,000 - 11,000",
            "Platelet Count: 250,000 /cumm",
            "Reference Range: 150,000 - 450,000",
            "Fasting Glucose: 108 mg/dL (70-99) HIGH",
        ]
    )
    doc_id, initial_job = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="reprocess_preserve.pdf",
        content=pdf_bytes,
        mime_type="application/pdf",
    )

    initial_results = client.get(
        f"/api/v1/documents/{doc_id}/extracted-results",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()
    by_name = {item["test_name_original"]: item for item in initial_results["items"]}
    assert set(by_name.keys()) == {
        "Hemoglobin",
        "WBC Count",
        "Platelet Count",
        "Fasting Glucose",
    }

    # 1. Approve Hemoglobin, reject WBC Count, edit Platelet Count, leave Fasting Glucose pending.
    assert (
        client.post(
            f"/api/v1/extracted-results/{by_name['Hemoglobin']['id']}/approve",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/extracted-results/{by_name['WBC Count']['id']}/reject",
            headers={"Authorization": f"Bearer {doc_token}"},
            json={"rejection_reason": "Artifact line"},
        ).status_code
        == 200
    )
    edit_resp = client.put(
        f"/api/v1/extracted-results/{by_name['Platelet Count']['id']}",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"result_value_original": "262,000", "printed_flag": "NORMAL"},
    )
    assert edit_resp.status_code == 200
    assert edit_resp.json()["review_status"] == CandidateReviewStatus.EDITED.value

    edited_id = by_name["Platelet Count"]["id"]
    pending_id = by_name["Fasting Glucose"]["id"]

    # 2. Run force_reprocess=True twice in a row.
    for _run in range(2):
        reproc = client.post(
            f"/api/v1/documents/{doc_id}/process",
            headers={"Authorization": f"Bearer {doc_token}"},
            json={"force_reprocess": True},
        )
        assert reproc.status_code == status.HTTP_202_ACCEPTED
        for _ in range(100):
            proc_status = client.get(
                f"/api/v1/documents/{doc_id}/processing",
                headers={"Authorization": f"Bearer {doc_token}"},
            ).json()["status"]
            if proc_status in {
                ProcessingJobStatus.COMPLETED.value,
                ProcessingJobStatus.FAILED.value,
            }:
                break
        assert proc_status == ProcessingJobStatus.COMPLETED.value

    # 3. Verify all states, clinician edits, IDs, and historical job records are preserved.
    after = client.get(
        f"/api/v1/documents/{doc_id}/extracted-results",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()
    assert after["total"] == 4
    assert len(after["confirmed_results"]) == 1
    after_by_name = {item["test_name_original"]: item for item in after["items"]}

    assert after_by_name["Hemoglobin"]["review_status"] == CandidateReviewStatus.APPROVED.value
    assert after_by_name["WBC Count"]["review_status"] == CandidateReviewStatus.REJECTED.value

    preserved_edited = after_by_name["Platelet Count"]
    assert preserved_edited["id"] == edited_id
    assert preserved_edited["review_status"] == CandidateReviewStatus.EDITED.value
    assert preserved_edited["result_value_original"] == "262,000"

    preserved_pending = after_by_name["Fasting Glucose"]
    assert preserved_pending["id"] == pending_id
    assert preserved_pending["review_status"] == CandidateReviewStatus.PENDING.value

    with SessionFactory() as db:
        jobs = db.scalars(
            select(DocumentProcessingJob)
            .where(DocumentProcessingJob.document_id == uuid.UUID(doc_id))
            .order_by(DocumentProcessingJob.created_at.asc())
        ).all()
        assert len(jobs) == 3
        assert str(jobs[0].id) == initial_job["id"]
        # Unreviewed/edited candidates still exist, so document remains in REVIEW_REQUIRED.
        from app.models import MedicalDocument

        doc_row = db.get(MedicalDocument, uuid.UUID(doc_id))
        assert doc_row is not None
        assert doc_row.processing_status == DocumentProcessingStatus.REVIEW_REQUIRED


def test_worker_aborts_when_consent_revoked_while_queued(
    ocr_env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]
    patient_token = ocr_env["patient_token"]
    consent = ocr_env["consent"]

    deferred = _DeferredDispatcher()
    monkeypatch.setattr("app.services.ocr_service.get_processing_dispatcher", lambda _s: deferred)

    pdf_bytes = _make_text_pdf(["Hemoglobin: 13.5 g/dL", "Reference Range: 13.0 - 17.0"])
    upload_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={
            "Authorization": f"Bearer {doc_token}",
            "X-Organization-Id": str(org_a.id),
        },
        data={"document_category": "laboratory_report", "title": "Queued Consent Revocation"},
        files={"file": ("queued_revoke.pdf", pdf_bytes, "application/pdf")},
    )
    assert upload_resp.status_code == 201
    doc_id = upload_resp.json()["id"]

    queue_resp = client.post(
        f"/api/v1/documents/{doc_id}/process",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert queue_resp.status_code == 202
    job_id = uuid.UUID(queue_resp.json()["id"])
    assert len(deferred.queued) == 1

    # Patient revokes consent BEFORE the worker executes the queued job.
    revoke_resp = client.post(
        f"/api/v1/consents/{consent.id}/revoke",
        headers={"Authorization": f"Bearer {patient_token}"},
        json={"revocation_reason": "No longer wish OCR to run"},
    )
    assert revoke_resp.status_code == 200

    # Execute worker directly as background pool would.
    execute_ocr_processing_job(
        job_id,
        settings=get_settings(),
        session_factory=SessionFactory,
    )

    with SessionFactory() as db:
        job = db.get(DocumentProcessingJob, job_id)
        assert job is not None
        assert job.status == ProcessingJobStatus.FAILED
        assert job.error_code == "consent_or_access_revoked"
        assert job.extracted_text is None
        assert job.extracted_pages_json is None

        candidates = db.scalars(
            select(ExtractedLabCandidate).where(
                ExtractedLabCandidate.document_id == uuid.UUID(doc_id)
            )
        ).all()
        assert candidates == []

        audit_actions = db.scalars(
            select(AuditLog.action).where(AuditLog.resource_id == str(job_id))
        ).all()
        assert "ocr_access_denied" in audit_actions
        assert "ocr_processing_failed" in audit_actions

    # Doctor also cannot read processing status or extracted results after revocation.
    assert (
        client.get(
            f"/api/v1/documents/{doc_id}/processing",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/documents/{doc_id}/extracted-results",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == 403
    )


def test_worker_aborts_before_persist_if_membership_revoked_during_ocr(
    ocr_env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]
    doctor = ocr_env["doctor"]

    deferred = _DeferredDispatcher()
    monkeypatch.setattr("app.services.ocr_service.get_processing_dispatcher", lambda _s: deferred)

    pdf_bytes = _make_text_pdf(["Hemoglobin: 14.2 g/dL", "Reference Range: 13.0 - 17.0"])
    doc_id = client.post(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        data={"document_category": "laboratory_report", "title": "Mid-Run Revocation"},
        files={"file": ("mid_run.pdf", pdf_bytes, "application/pdf")},
    ).json()["id"]

    job_id = uuid.UUID(
        client.post(
            f"/api/v1/documents/{doc_id}/process",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).json()["id"]
    )

    from app.services import ocr_service as ocr_service_mod

    orig_parse = ocr_service_mod.parse_lab_candidates_from_pages

    def _revoke_mid_parse(pages):
        # Simulate clinician membership being revoked while OCR was running.
        with SessionFactory() as admin_db:
            membership = admin_db.scalar(
                select(OrganizationMembership).where(
                    OrganizationMembership.user_id == doctor.id,
                    OrganizationMembership.organization_id == org_a.id,
                )
            )
            assert membership is not None
            membership.status = MembershipStatus.REVOKED
            admin_db.commit()
        return orig_parse(pages)

    monkeypatch.setattr(ocr_service_mod, "parse_lab_candidates_from_pages", _revoke_mid_parse)

    execute_ocr_processing_job(
        job_id,
        settings=get_settings(),
        session_factory=SessionFactory,
    )

    with SessionFactory() as db:
        job = db.get(DocumentProcessingJob, job_id)
        assert job is not None
        assert job.status == ProcessingJobStatus.FAILED
        assert job.error_code == "consent_or_access_revoked"
        assert job.extracted_text is None
        assert job.extracted_pages_json is None
        candidates = db.scalars(
            select(ExtractedLabCandidate).where(
                ExtractedLabCandidate.document_id == uuid.UUID(doc_id)
            )
        ).all()
        assert candidates == []


def test_multi_report_document_approval_with_report_code_and_report_id(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]

    pdf_bytes = _make_text_pdf(
        [
            "Hemoglobin: 13.8 g/dL (13.0-17.0)",
            "Total Cholesterol: 215 mg/dL (< 200) HIGH",
            "Triglycerides: 165 mg/dL (< 150) HIGH",
        ]
    )
    doc_id, _ = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="multi_panel_packet.pdf",
        content=pdf_bytes,
        mime_type="application/pdf",
    )

    items = client.get(
        f"/api/v1/documents/{doc_id}/extracted-results",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()["items"]
    by_name = {i["test_name_original"]: i for i in items}

    # Approve Hemoglobin into default report DOC-<id8>.
    r1 = client.post(
        f"/api/v1/extracted-results/{by_name['Hemoglobin']['id']}/approve",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert r1.status_code == 200
    report1_id = r1.json()["confirmed_result"]["report_id"]

    # Approve Total Cholesterol into a distinct report code for Lipid Annex inside the same PDF.
    r2 = client.post(
        f"/api/v1/extracted-results/{by_name['Total Cholesterol']['id']}/approve",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"report_code": "LIPID-ANNEX-01", "lab_name": "Org A Lipid Annex"},
    )
    assert r2.status_code == 200
    report2_id = r2.json()["confirmed_result"]["report_id"]
    assert report2_id != report1_id

    # Cross-document / nonexistent report_id must be rejected cleanly.
    bad_r = client.post(
        f"/api/v1/extracted-results/{by_name['Triglycerides']['id']}/approve",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"report_id": str(uuid.uuid4())},
    )
    assert bad_r.status_code == 404

    # Attach Triglycerides explicitly to the second report via report_id.
    r3 = client.post(
        f"/api/v1/extracted-results/{by_name['Triglycerides']['id']}/approve",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"report_id": report2_id},
    )
    assert r3.status_code == 200
    assert r3.json()["confirmed_result"]["report_id"] == report2_id

    with SessionFactory() as db:
        reports = db.scalars(
            select(LaboratoryReport)
            .where(LaboratoryReport.document_id == uuid.UUID(doc_id))
            .order_by(LaboratoryReport.created_at.asc())
        ).all()
        assert len(reports) == 2
        assert all(rep.validation_status == ReportValidationStatus.VALIDATED for rep in reports)
        codes = {rep.report_code for rep in reports}
        assert "LIPID-ANNEX-01" in codes
        results = db.scalars(select(TestResult)).all()
        assert len(results) == 3
