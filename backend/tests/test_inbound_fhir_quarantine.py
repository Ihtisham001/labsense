"""Comprehensive tests for Milestone 06D: Controlled Inbound FHIR Quarantine & Review."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import shutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi import status
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.core.exceptions import TransientIntegrationError
from app.core.security import hash_password
from app.core.test_catalogue_seed import ensure_catalogue_seeded
from app.integrations.crypto import (
    decrypt_quarantine_payload_with_key_id,
    encrypt_quarantine_payload,
)
from app.models import (
    AuditLog,
    ConsentStatus,
    ExternalFhirIntegration,
    InboundFhirIngestionJob,
    InboundFhirQuarantineItem,
    InboundIngestionStatus,
    IntegrationAuthMethod,
    IntegrationConnectionStatus,
    IntegrationEnvironmentType,
    LaboratoryReport,
    MedicalDocument,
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
    ReportValidationStatus,
    ResultFlag,
    User,
    UserRole,
)
from app.models import (
    TestParameter as _TestParameter,
)
from app.models import (
    TestResult as _TestResult,
)
from app.repositories.auth_session_repository import AuthSessionRepository
from app.services import inbound_fhir_service
from app.services.inbound_fhir_service import (
    approve_quarantine_item,
    process_inbound_fhir_job,
    recover_stalled_inbound_jobs,
    submit_inbound_fhir_payload,
)
from app.services.retention_service import run_scheduled_retention_cleanup
from app.tasks import inbound_fhir_tasks
from app.tasks.inbound_fhir_tasks import process_inbound_fhir_task
from tests.test_ocr import ocr_env  # noqa: F401


def _sign_hmac_headers(
    secret: str,
    raw_body: bytes,
    *,
    nonce: str | None = None,
    ts: int | None = None,
) -> dict[str, str]:
    now_ts = ts if ts is not None else int(time.time())
    used_nonce = nonce or uuid.uuid4().hex
    body_sha256 = hashlib.sha256(raw_body).hexdigest()
    msg = f"{now_ts}.{used_nonce}.{body_sha256}".encode()
    digest = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-LabSense-Signature": f"sha256={digest}",
        "X-LabSense-Timestamp": str(now_ts),
        "X-LabSense-Nonce": used_nonce,
    }


def _configure_inbound_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    env: dict[str, Any],
) -> tuple[uuid.UUID, str, list[tuple[Any, ...]]]:
    monkeypatch.setattr(inbound_fhir_service, "SessionLocal", env["session_factory"])
    monkeypatch.setattr(inbound_fhir_tasks, "SessionLocal", env["session_factory"])
    monkeypatch.setenv("DOCUMENT_STORAGE_BACKEND", "local_filesystem")
    monkeypatch.setenv("DOCUMENT_STORAGE_DIR", str(tmp_path / "quarantine_storage"))
    monkeypatch.setenv("INTEGRATION_ALLOW_SANDBOX_URLS", "true")
    monkeypatch.setenv("OCR_PROCESSING_BACKEND", "celery_redis")
    get_settings.cache_clear()

    dispatched: list[tuple[Any, ...]] = []

    class _DummyAsyncResult:
        id = "celery-inbound-task-001"

    def _fake_send_task(name: str, *, args: list[Any], queue: str) -> _DummyAsyncResult:
        dispatched.append((name, queue, tuple(args)))
        return _DummyAsyncResult()

    monkeypatch.setattr("app.core.celery_app.celery_app.send_task", _fake_send_task)

    client = env["client"]
    org_a = env["org_a"]
    doc_token = env["doctor_token"]

    create_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={
            "name": "LabSense Synthetic Partner LIS",
            "environment_type": "sandbox",
            "is_local_sandbox": True,
            "fhir_base_url": "http://hapi-fhir:8080/fhir",
            "auth_method": "none",
        },
    )
    assert create_resp.status_code == status.HTTP_201_CREATED
    integration_id = uuid.UUID(create_resp.json()["id"])

    cfg_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound/configure",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"enabled": True, "rotate_signing_secret": True},
    )
    assert cfg_resp.status_code == status.HTTP_200_OK
    secret = cfg_resp.json()["inbound_signing_secret_once"]
    assert isinstance(secret, str) and len(secret) >= 32
    return integration_id, secret, dispatched


def test_inbound_fhir_auth_hmac_replay_and_validation(
    ocr_env: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client = ocr_env["client"]
    org_a = ocr_env["org_a"]
    org_b = ocr_env["org_b"]
    doc_token = ocr_env["doctor_token"]
    viewer_token = ocr_env["viewer_token"]
    patient_token = ocr_env["patient_token"]
    other_doc_token = ocr_env["other_doc_token"]
    SessionFactory = ocr_env["session_factory"]

    integration_id, secret, dispatched = _configure_inbound_env(monkeypatch, tmp_path, ocr_env)

    # Disabled integration rejects submissions with 403
    disable_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound/configure",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"enabled": False, "rotate_signing_secret": False},
    )
    assert disable_resp.status_code == status.HTTP_200_OK

    valid_obs = {
        "resourceType": "Observation",
        "id": "obs-auth-1",
        "status": "final",
        "code": {
            "coding": [{"system": "http://loinc.org", "code": "718-7", "display": "Hemoglobin"}]
        },
        "subject": {"reference": "Patient/OCR-EXT-001"},
        "effectiveDateTime": "2026-12-08T10:00:00Z",
        "valueQuantity": {
            "value": 13.8,
            "unit": "g/dL",
            "system": "http://unitsofmeasure.org",
            "code": "g/dL",
        },
    }
    raw_bytes = json.dumps(valid_obs).encode("utf-8")

    disabled_sub = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
        headers={"Authorization": f"Bearer {doc_token}", "Content-Type": "application/json"},
        content=raw_bytes,
    )
    assert disabled_sub.status_code == status.HTTP_403_FORBIDDEN

    # Re-enable inbound without rotating secret
    client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound/configure",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"enabled": True, "rotate_signing_secret": False},
    )

    # Unauthenticated fails 401; VIEWER / PATIENT / cross-tenant fail 403
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            content=raw_bytes,
            headers={"Content-Type": "application/json"},
        ).status_code
        == status.HTTP_401_UNAUTHORIZED
    )
    for bad_token in (viewer_token, patient_token, other_doc_token):
        assert (
            client.post(
                f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
                headers={
                    "Authorization": f"Bearer {bad_token}",
                    "Content-Type": "application/json",
                },
                content=raw_bytes,
            ).status_code
            == status.HTTP_403_FORBIDDEN
        )
    # Cross-org target rejects
    assert (
        client.post(
            f"/api/v1/organizations/{org_b.id}/integrations/{integration_id}/inbound",
            headers={
                "Authorization": f"Bearer {other_doc_token}",
                "Content-Type": "application/json",
            },
            content=raw_bytes,
        ).status_code
        == status.HTTP_404_NOT_FOUND
    )

    # Bad HMAC fails 401
    bad_headers = _sign_hmac_headers("wrong-secret-000", raw_bytes)
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=bad_headers,
            content=raw_bytes,
        ).status_code
        == status.HTTP_401_UNAUTHORIZED
    )

    # Expired timestamp fails 401
    expired_headers = _sign_hmac_headers(secret, raw_bytes, ts=int(time.time()) - 900)
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=expired_headers,
            content=raw_bytes,
        ).status_code
        == status.HTTP_401_UNAUTHORIZED
    )

    # Valid HMAC succeeds with 202 and queues opaque Celery job_id only
    good_headers = _sign_hmac_headers(secret, raw_bytes, nonce="unique-nonce-001")
    ok_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
        headers=good_headers,
        content=raw_bytes,
    )
    assert ok_resp.status_code == status.HTTP_202_ACCEPTED
    job_body = ok_resp.json()
    assert job_body["submission_auth_mode"] == "hmac_signed_system"
    assert job_body["status"] == "validated"
    assert len(dispatched) == 1
    assert dispatched[0][0] == "labsense.integration.process_inbound_fhir"
    assert dispatched[0][2] == (job_body["id"],)

    # Replaying identical nonce fails 409
    replay_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
        headers=good_headers,
        content=raw_bytes,
    )
    assert replay_resp.status_code == status.HTTP_409_CONFLICT

    # Unsupported resource type, script injection, and executable MIME checks
    unsupported = json.dumps(
        {
            "resourceType": "MedicationRequest",
            "status": "active",
            "intent": "order",
            "subject": {"reference": "Patient/1"},
        }
    ).encode("utf-8")
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(secret, unsupported),
            content=unsupported,
        ).status_code
        == status.HTTP_400_BAD_REQUEST
    )

    xss_obs = json.dumps(
        {
            **valid_obs,
            "text": {
                "status": "generated",
                "div": "<div xmlns='http://www.w3.org/1999/xhtml'><script>alert(1)</script></div>",
            },
        }
    ).encode("utf-8")
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(secret, xss_obs),
            content=xss_obs,
        ).status_code
        == status.HTTP_400_BAD_REQUEST
    )

    exec_doc = json.dumps(
        {
            "resourceType": "DocumentReference",
            "status": "current",
            "content": [
                {
                    "attachment": {
                        "contentType": "text/html",
                        "data": "PGh0bWw+PC9odG1sPg==",
                    }
                }
            ],
        }
    ).encode("utf-8")
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(secret, exec_doc),
            content=exec_doc,
        ).status_code
        == status.HTTP_400_BAD_REQUEST
    )

    # Stored payload on disk is AES-256-GCM encrypted (no plaintext patient ref or value)
    with SessionFactory() as db:
        job_row = db.get(InboundFhirIngestionJob, uuid.UUID(job_body["id"]))
        assert job_row is not None
        storage_root = Path(get_settings().document_storage_dir)
        raw_disk_bytes = (storage_root / job_row.quarantine_object_key).read_bytes()
        assert b"OCR-EXT-001" not in raw_disk_bytes
        assert b"Hemoglobin" not in raw_disk_bytes


def test_inbound_quarantine_isolation_matching_conflicts_consent_and_approval(
    ocr_env: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    client = ocr_env["client"]
    org_a = ocr_env["org_a"]
    doc_token = ocr_env["doctor_token"]
    lab_token = ocr_env["lab_token"]
    viewer_token = ocr_env["viewer_token"]
    patient_token = ocr_env["patient_token"]
    other_doc_token = ocr_env["other_doc_token"]
    patient = ocr_env["patient"]
    consent = ocr_env["consent"]
    doctor = ocr_env["doctor"]
    SessionFactory = ocr_env["session_factory"]

    with SessionFactory() as db:
        other_patient = db.scalar(select(Patient).where(Patient.mrn == "LS-OCR-002"))
        assert other_patient is not None

    integration_id, secret, _dispatched = _configure_inbound_env(monkeypatch, tmp_path, ocr_env)

    # Seed catalogue & create ORG_ADMIN + an existing verified TestResult for conflict check
    with SessionFactory() as db:
        ensure_catalogue_seeded(db)
        org_admin = User(
            email="inbound.admin@example.org",
            full_name="Org Admin Readonly",
            role=UserRole.DOCTOR,
            password_hash=hash_password("InboundAdmin123!"),
            is_active=True,
        )
        db.add(org_admin)
        db.flush()
        db.add(
            OrganizationMembership(
                user_id=org_admin.id,
                organization_id=org_a.id,
                role=OrganizationRole.ORG_ADMIN,
                status=MembershipStatus.ACTIVE,
            )
        )
        hgb_param = db.scalar(select(_TestParameter).where(_TestParameter.code == "HGB"))
        assert hgb_param is not None
        hgb_param.loinc_code = "718-7"
        existing_rep = LaboratoryReport(
            patient_id=patient.id,
            organization_id=org_a.id,
            lab_name="Baseline Verified Lab",
            report_code=f"BASELINE-{uuid.uuid4().hex[:8]}",
            reported_at=datetime(2026, 12, 8, 10, 0, tzinfo=UTC),
            validation_status=ReportValidationStatus.VALIDATED,
            reviewed_by_user_id=doctor.id,
        )
        db.add(existing_rep)
        db.flush()
        existing_res = _TestResult(
            report_id=existing_rep.id,
            parameter_id=hgb_param.id,
            raw_parameter_name="Hemoglobin",
            numeric_value=Decimal("14.0"),
            original_numeric_value=Decimal("14.0"),
            unit="g/dL",
            original_unit="g/dL",
            flag=ResultFlag.NORMAL,
            is_verified=True,
            approved_by_user_id=doctor.id,
            approved_at=datetime(2026, 12, 8, 10, 0, tzinfo=UTC),
        )
        db.add(existing_res)
        db.commit()
        existing_res_id = existing_res.id

    admin_login = client.post(
        "/api/v1/auth/login",
        json={"email": "inbound.admin@example.org", "password": "InboundAdmin123!"},
    )
    assert admin_login.status_code == status.HTTP_200_OK
    org_admin_token = admin_login.json()["access_token"]

    # Submit:
    # 1) Standalone Patient name-only match -> AMBIGUOUS (must NOT auto-merge!)
    # 2) Valid single-patient collection Bundle with Patient/OCR-EXT-001 + conflicting obs
    # 3) Standalone Observation with unknown unit/code & cross-tenant MRN -> UNMATCHED + unmapped
    ambiguous_patient = {
        "resourceType": "Patient",
        "id": "pat-name-only",
        "name": [{"text": "Synthetic OCR Patient"}],
        "birthDate": "1985-05-05",
    }
    bundle: dict[str, Any] = {
        "resourceType": "Bundle",
        "type": "collection",
        "entry": [
            {
                "fullUrl": "urn:uuid:11111111-1111-4111-8111-111111111101",
                "resource": {
                    "resourceType": "Patient",
                    "id": "OCR-EXT-001",
                    "identifier": [{"system": "http://example.org/mrn", "value": "OCR-EXT-001"}],
                    "name": [{"text": "Synthetic OCR Patient"}],
                },
            },
            {
                "fullUrl": "urn:uuid:11111111-1111-4111-8111-111111111102",
                "resource": {
                    "resourceType": "Observation",
                    "id": "obs-hgb-conflict",
                    "meta": {"versionId": "1"},
                    "status": "final",
                    "code": {
                        "coding": [
                            {
                                "system": "http://loinc.org",
                                "code": "718-7",
                                "display": "Hemoglobin",
                            }
                        ],
                        "text": "Hemoglobin",
                    },
                    "subject": {"reference": "urn:uuid:11111111-1111-4111-8111-111111111101"},
                    "effectiveDateTime": "2026-12-08T10:00:00Z",
                    "valueQuantity": {
                        "value": 11.2,
                        "unit": "g/dL",
                        "system": "http://unitsofmeasure.org",
                        "code": "g/dL",
                    },
                },
            },
        ],
    }
    custom_obs = {
        "resourceType": "Observation",
        "id": "obs-cross-tenant-custom",
        "status": "final",
        "code": {
            "coding": [
                {
                    "system": "http://example.org/local",
                    "code": "CUSTOM-99",
                    "display": "Custom Serum Marker",
                }
            ],
            "text": "Custom Serum Marker",
        },
        "subject": {"reference": f"Patient/{other_patient.mrn}"},
        "effectiveDateTime": "2026-12-08T11:00:00Z",
        "valueQuantity": {"value": 42.5, "unit": "arbUnits/mL"},
    }

    for payload_obj in (ambiguous_patient, bundle, custom_obs):
        raw_p = json.dumps(payload_obj).encode("utf-8")
        resp = client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(secret, raw_p),
            content=raw_p,
        )
        assert resp.status_code == status.HTTP_202_ACCEPTED
        assert process_inbound_fhir_task(resp.json()["id"]) == "processed"

    # Zero PHI leakage in logs!
    combined_logs = " ".join(
        rec.getMessage() + json.dumps(getattr(rec, "extra_data", {})) for rec in caplog.records
    )
    assert "11.2" not in combined_logs
    assert "Synthetic OCR Patient" not in combined_logs

    # CRITICAL QUARANTINE CHECK: analytics & FHIR exports MUST NOT include quarantined 11.2!
    analytics_before = client.get(
        f"/api/v1/analytics/patients/{patient.id}/overview",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert analytics_before.status_code == status.HTTP_200_OK
    assert "11.2" not in json.dumps(analytics_before.json())

    fhir_before = client.get(
        f"/api/v1/fhir/patients/{patient.id}/bundle?bundle_type=collection",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert fhir_before.status_code == status.HTTP_200_OK
    assert "11.2" not in json.dumps(fhir_before.json())

    # Inspect quarantined items
    items_resp = client.get(
        f"/api/v1/organizations/{org_a.id}/inbound-fhir/items",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert items_resp.status_code == status.HTTP_200_OK
    items_list = items_resp.json()["items"]
    assert len(items_list) == 4

    by_ext = {item["external_resource_id"]: item for item in items_list}
    pat_item = by_ext["pat-name-only"]
    hgb_item = by_ext["obs-hgb-conflict"]
    custom_item = by_ext["obs-cross-tenant-custom"]

    assert pat_item["patient_match_status"] == "ambiguous"
    assert pat_item["matched_patient_id"] is None
    assert pat_item["review_status"] == "quarantined"

    assert hgb_item["patient_match_status"] == "matched_verified_identifier"
    assert hgb_item["matched_patient_id"] == str(patient.id)
    assert hgb_item["duplicate_status"] == "conflicting_measurement"
    assert hgb_item["conflicting_test_result_id"] == str(existing_res_id)
    assert hgb_item["review_status"] == "quarantined"

    assert custom_item["patient_match_status"] == "unmatched"
    assert custom_item["matched_patient_id"] is None
    assert custom_item["mapping_status"] == "unmapped"
    assert custom_item["raw_unit"] == "arbUnits/mL"

    # Detail view decrypts FHIR JSON only for authorized org staff
    detail_ok = client.get(
        f"/api/v1/organizations/{org_a.id}/inbound-fhir/items/{hgb_item['id']}",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert detail_ok.status_code == status.HTTP_200_OK
    assert detail_ok.json()["decrypted_resource_json"]["id"] == "obs-hgb-conflict"

    # Cross-tenant / VIEWER / PATIENT / ORG_ADMIN restrictions
    assert (
        client.get(
            f"/api/v1/organizations/{org_a.id}/inbound-fhir/items/{hgb_item['id']}",
            headers={"Authorization": f"Bearer {other_doc_token}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    for bad_approve_tok in (viewer_token, patient_token, org_admin_token, other_doc_token):
        assert (
            client.post(
                f"/api/v1/organizations/{org_a.id}/inbound-fhir/items/{hgb_item['id']}/approve",
                headers={"Authorization": f"Bearer {bad_approve_tok}"},
                json={},
            ).status_code
            == status.HTTP_403_FORBIDDEN
        )

    # Cannot link a cross-tenant patient manually
    bad_match = client.post(
        f"/api/v1/organizations/{org_a.id}/inbound-fhir/items/{custom_item['id']}/match-patient",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"patient_id": str(other_patient.id)},
    )
    assert bad_match.status_code == status.HTTP_403_FORBIDDEN

    # Revoked consent blocks clinician approval!
    with SessionFactory() as db:
        c_row = db.get(PatientConsent, consent.id)
        assert c_row is not None
        c_row.status = ConsentStatus.REVOKED
        c_row.revoked_at = datetime.now(UTC)
        db.commit()

    revoked_approve = client.post(
        f"/api/v1/organizations/{org_a.id}/inbound-fhir/items/{hgb_item['id']}/approve",
        headers={"Authorization": f"Bearer {lab_token}"},
        json={"notes": "Should fail while revoked"},
    )
    assert revoked_approve.status_code == status.HTTP_403_FORBIDDEN

    # Restore consent -> request additional review -> approve without overwriting existing result!
    with SessionFactory() as db:
        c_row = db.get(PatientConsent, consent.id)
        assert c_row is not None
        c_row.status = ConsentStatus.GRANTED
        c_row.revoked_at = None
        db.commit()

    req_rev = client.post(
        f"/api/v1/organizations/{org_a.id}/inbound-fhir/items/{hgb_item['id']}/request-review",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"notes": "Confirm discrepancy vs 14.0 g/dL"},
    )
    assert req_rev.status_code == status.HTTP_200_OK
    assert req_rev.json()["review_status"] == "quarantined"

    app_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/inbound-fhir/items/{hgb_item['id']}/approve",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"notes": "Verified secondary LIS reading"},
    )
    assert app_resp.status_code == status.HTTP_200_OK
    approved_item = app_resp.json()
    assert approved_item["review_status"] == "approved"
    assert approved_item["approved_test_result_id"] is not None
    assert approved_item["approved_test_result_id"] != str(existing_res_id)

    # Original verified result stays intact (14.0) while promoted result (11.2) enters analytics
    with SessionFactory() as db:
        orig = db.get(_TestResult, existing_res_id)
        promoted = db.get(_TestResult, uuid.UUID(approved_item["approved_test_result_id"]))
        assert orig is not None and orig.numeric_value == Decimal("14.0")
        assert promoted is not None and promoted.numeric_value == Decimal("11.2")
        assert promoted.original_unit == "g/dL"

    analytics_after = client.get(
        f"/api/v1/analytics/patients/{patient.id}/overview",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert analytics_after.status_code == status.HTTP_200_OK
    assert "11.2" in json.dumps(analytics_after.json())

    # Rejecting the custom item preserves review history cleanly
    rej_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/inbound-fhir/items/{custom_item['id']}/reject",
        headers={"Authorization": f"Bearer {lab_token}"},
        json={"rejection_reason": "Unmapped cross-tenant sample"},
    )
    assert rej_resp.status_code == status.HTTP_200_OK
    assert rej_resp.json()["review_status"] == "rejected"

    # Versioned re-submission triggers updated_version / conflicting_measurement detection
    obs_v2 = {
        **bundle["entry"][1]["resource"],
        "meta": {"versionId": "2"},
        "subject": {"reference": "Patient/OCR-EXT-001"},
        "valueQuantity": {
            "value": 11.4,
            "unit": "g/dL",
            "system": "http://unitsofmeasure.org",
            "code": "g/dL",
        },
    }
    v2_bytes = json.dumps(obs_v2).encode("utf-8")
    sub_v2 = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
        headers=_sign_hmac_headers(secret, v2_bytes),
        content=v2_bytes,
    )
    assert sub_v2.status_code == status.HTTP_202_ACCEPTED
    assert process_inbound_fhir_task(sub_v2.json()["id"]) == "processed"

    items_after_v2 = client.get(
        f"/api/v1/organizations/{org_a.id}/inbound-fhir/items",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()["items"]
    v2_match = [
        it
        for it in items_after_v2
        if it["external_resource_id"] == "obs-hgb-conflict" and it["id"] != hgb_item["id"]
    ]
    assert v2_match
    assert v2_match[0]["duplicate_status"] in {"updated_version", "conflicting_measurement"}

    # Verify audit trail includes inbound lifecycle events without PHI
    with SessionFactory() as db:
        actions = set(
            db.scalars(select(AuditLog.action).where(AuditLog.organization_id == org_a.id)).all()
        )
        assert {
            "inbound.received",
            "inbound.quarantined",
            "inbound.review_requested",
            "inbound.approved",
            "inbound.rejected",
        }.issubset(actions)


def test_inbound_revocation_transient_retry_and_recovery(
    ocr_env: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client = ocr_env["client"]
    org_a = ocr_env["org_a"]
    doctor = ocr_env["doctor"]
    SessionFactory = ocr_env["session_factory"]

    integration_id, secret, _dispatched = _configure_inbound_env(monkeypatch, tmp_path, ocr_env)
    obs = {
        "resourceType": "Observation",
        "id": "obs-rev-1",
        "status": "final",
        "code": {
            "coding": [{"system": "http://loinc.org", "code": "718-7", "display": "Hemoglobin"}]
        },
        "subject": {"reference": "Patient/OCR-EXT-001"},
        "effectiveDateTime": "2026-12-08T10:00:00Z",
        "valueQuantity": {"value": 12.1, "unit": "g/dL"},
    }
    obs_bytes = json.dumps(obs).encode("utf-8")
    r1 = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
        headers=_sign_hmac_headers(secret, obs_bytes),
        content=obs_bytes,
    )
    assert r1.status_code == status.HTTP_202_ACCEPTED
    job_id = uuid.UUID(r1.json()["id"])

    # Disable integration -> worker marks job FAILED cleanly instead of staging quarantined rows
    with SessionFactory() as db:
        integ = db.get(ExternalFhirIntegration, integration_id)
        assert integ is not None
        integ.is_active = False
        integ.connection_status = IntegrationConnectionStatus.DISABLED
        db.commit()

    assert process_inbound_fhir_task(str(job_id)) == "processed"
    with SessionFactory() as db:
        job_row = db.get(InboundFhirIngestionJob, job_id)
        assert job_row is not None
        assert job_row.status == InboundIngestionStatus.FAILED
        assert job_row.last_error_category == "inbound_integration_revoked"

    # Re-enable integration and test stalled job recovery + exhausted retry failure
    with SessionFactory() as db:
        integ = db.get(ExternalFhirIntegration, integration_id)
        assert integ is not None
        integ.is_active = True
        integ.inbound_enabled = True
        integ.connection_status = IntegrationConnectionStatus.CONFIGURED

        orphan = InboundFhirIngestionJob(
            ingestion_identifier=f"inb-orphan-{uuid.uuid4().hex[:8]}",
            organization_id=org_a.id,
            integration_id=integration_id,
            submission_auth_mode="bearer_staff",
            quarantine_storage_provider="local_filesystem",
            quarantine_storage_bucket="local-private",
            quarantine_object_key="missing/key.fhir.enc",
            payload_sha256="a" * 64,
            payload_size_bytes=120,
            fhir_version="4.0.1",
            root_resource_type="Observation",
            resource_count=1,
            status=InboundIngestionStatus.RECEIVED,
            received_at=datetime.now(UTC) - timedelta(minutes=20),
            attempt_count=0,
            max_retries=3,
        )
        exhausted = InboundFhirIngestionJob(
            ingestion_identifier=f"inb-exhausted-{uuid.uuid4().hex[:8]}",
            organization_id=org_a.id,
            integration_id=integration_id,
            submission_auth_mode="bearer_staff",
            quarantine_storage_provider="local_filesystem",
            quarantine_storage_bucket="local-private",
            quarantine_object_key="missing/key2.fhir.enc",
            payload_sha256="b" * 64,
            payload_size_bytes=120,
            fhir_version="4.0.1",
            root_resource_type="Observation",
            resource_count=1,
            status=InboundIngestionStatus.RECEIVED,
            received_at=datetime.now(UTC) - timedelta(minutes=20),
            attempt_count=4,
            max_retries=3,
        )
        db.add_all([orphan, exhausted])
        db.commit()
        orphan_id, exhausted_id = orphan.id, exhausted.id

    with SessionFactory() as db:
        rec = recover_stalled_inbound_jobs(
            db, settings=get_settings(), current_user=doctor, organization_id=org_a.id
        )
        assert rec.recovered_count == 1
        assert rec.failed_exhausted_count == 1

    with SessionFactory() as db:
        assert (
            db.get(InboundFhirIngestionJob, orphan_id).status == InboundIngestionStatus.RECEIVED  # type: ignore[union-attr]
        )
        assert (
            db.get(InboundFhirIngestionJob, exhausted_id).status == InboundIngestionStatus.FAILED  # type: ignore[union-attr]
        )

    with SessionFactory() as db:
        with pytest.raises(TransientIntegrationError):
            process_inbound_fhir_job(orphan_id, db=db, settings=get_settings(), allow_retry=True)


def test_postgres_0020_inbound_quarantine_migration_and_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url = os.environ.get(
        "TEST_POSTGRES_URL",
        "postgresql+psycopg://labsense_user:change_me_local_dev_password@localhost:5452/labsense_db",
    )
    parsed = make_url(base_url)
    temp_db = f"labsense_pg_06d_{uuid.uuid4().hex[:8]}"
    admin_engine = create_engine(
        parsed, isolation_level="AUTOCOMMIT", connect_args={"connect_timeout": 2}
    )
    try:
        with admin_engine.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{temp_db}"'))
    except Exception as exc:
        admin_engine.dispose()
        if os.environ.get("TEST_POSTGRES_REQUIRED") == "1":
            raise
        pytest.skip(f"PostgreSQL unavailable: {exc}")

    test_url = parsed.set(database=temp_db).render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", test_url)
    get_settings.cache_clear()

    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "alembic"))
    cfg.set_main_option("sqlalchemy.url", test_url)

    engine = create_engine(test_url, future=True)
    storage_dir: Path | None = None
    try:
        command.upgrade(cfg, "head")
        command.downgrade(cfg, "0019_external_fhir_integrations")
        command.upgrade(cfg, "0020_inbound_fhir_quarantine")

        tables = set(inspect(engine).get_table_names())
        assert {
            "inbound_fhir_ingestion_jobs",
            "inbound_fhir_quarantine_items",
        }.issubset(tables)

        integ_cols = {c["name"] for c in inspect(engine).get_columns("external_fhir_integrations")}
        assert {"inbound_enabled", "encrypted_inbound_signing_secret"}.issubset(integ_cols)

        with engine.connect() as conn:
            ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            assert ver == "0020_inbound_fhir_quarantine"

            has_app_role = conn.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = 'labsense_app'")
            ).scalar_one_or_none()
            if has_app_role:
                can_sel = conn.execute(
                    text(
                        "SELECT has_table_privilege('labsense_app', "
                        "'inbound_fhir_quarantine_items', 'SELECT')"
                    )
                ).scalar_one()
                can_ins = conn.execute(
                    text(
                        "SELECT has_table_privilege('labsense_app', "
                        "'inbound_fhir_ingestion_jobs', 'INSERT')"
                    )
                ).scalar_one()
                audit_upd = conn.execute(
                    text("SELECT has_table_privilege('labsense_app', 'audit_logs', 'UPDATE')")
                ).scalar_one()
                audit_del = conn.execute(
                    text("SELECT has_table_privilege('labsense_app', 'audit_logs', 'DELETE')")
                ).scalar_one()
                assert can_sel and can_ins
                assert not audit_upd and not audit_del

        command.upgrade(cfg, "head")

        # Verify concurrent HMAC nonce replay & concurrent clinician approval on real PostgreSQL
        PgSession = sessionmaker(
            bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
        )
        with PgSession() as db:
            ensure_catalogue_seeded(db)
            pg_doc = User(
                email="pg.inbound.doc@example.org",
                full_name="PG Inbound Clinician",
                role=UserRole.DOCTOR,
                password_hash=hash_password("PgInboundDoc123!"),
                is_active=True,
            )
            pg_pat_user = User(
                email="pg.inbound.pat@example.org",
                full_name="PG Inbound Patient",
                role=UserRole.PATIENT,
                password_hash=hash_password("PgInboundPat123!"),
                is_active=True,
            )
            pg_org = Organization(
                name="PG Inbound Hospital",
                organization_type=OrganizationType.HOSPITAL,
                registration_identifier="PG-INB-01",
                status=OrganizationStatus.ACTIVE,
            )
            db.add_all([pg_doc, pg_pat_user, pg_org])
            db.flush()
            db.add(
                OrganizationMembership(
                    user_id=pg_doc.id,
                    organization_id=pg_org.id,
                    role=OrganizationRole.DOCTOR,
                    status=MembershipStatus.ACTIVE,
                )
            )
            pg_pat = Patient(
                user_id=pg_pat_user.id,
                mrn="PG-MRN-001",
                full_name="PG Inbound Patient",
                email="pg.inbound.pat@example.org",
                is_synthetic=True,
            )
            db.add(pg_pat)
            db.flush()
            db.add(
                PatientOrganization(
                    patient_id=pg_pat.id,
                    organization_id=pg_org.id,
                    external_patient_reference="PG-EXT-001",
                    status=PatientOrganizationStatus.ACTIVE,
                )
            )
            db.add(
                PatientConsent(
                    patient_id=pg_pat.id,
                    organization_id=pg_org.id,
                    purpose="clinical_review",
                    status=ConsentStatus.GRANTED,
                    granted_at=datetime.now(UTC) - timedelta(minutes=5),
                    expires_at=datetime.now(UTC) + timedelta(days=30),
                    recorded_by_user_id=pg_pat_user.id,
                    policy_version="v1.0",
                )
            )
            pg_integ = ExternalFhirIntegration(
                organization_id=pg_org.id,
                created_by_user_id=pg_doc.id,
                name="PG Inbound LIS",
                environment_type=IntegrationEnvironmentType.SANDBOX,
                is_local_sandbox=True,
                fhir_base_url="http://hapi-fhir:8080/fhir",
                fhir_version="4.0.1",
                auth_method=IntegrationAuthMethod.NONE,
                connection_status=IntegrationConnectionStatus.CONFIGURED,
                inbound_enabled=True,
                is_active=True,
            )
            db.add(pg_integ)
            db.commit()
            pg_org_id, pg_integ_id, pg_doc_id = pg_org.id, pg_integ.id, pg_doc.id

        storage_dir = Path(f"/tmp/labsense-pg-06d-{uuid.uuid4().hex[:8]}")
        monkeypatch.setenv("DOCUMENT_STORAGE_BACKEND", "local_filesystem")
        monkeypatch.setenv("DOCUMENT_STORAGE_DIR", str(storage_dir))
        monkeypatch.setenv("OCR_PROCESSING_BACKEND", "local_thread_pool")
        get_settings.cache_clear()
        pg_settings = get_settings()

        pg_obs = json.dumps(
            {
                "resourceType": "Observation",
                "id": "pg-obs-1",
                "status": "final",
                "code": {
                    "coding": [
                        {"system": "http://loinc.org", "code": "718-7", "display": "Hemoglobin"}
                    ]
                },
                "subject": {"reference": "Patient/PG-EXT-001"},
                "effectiveDateTime": "2026-12-09T08:00:00Z",
                "valueQuantity": {"value": 13.5, "unit": "g/dL"},
            }
        ).encode("utf-8")

        def _race_submit() -> int:
            with PgSession() as race_db:
                u = race_db.get(User, pg_doc_id)
                try:
                    submit_inbound_fhir_payload(
                        race_db,
                        settings=pg_settings,
                        organization_id=pg_org_id,
                        integration_id=pg_integ_id,
                        raw_bytes=pg_obs,
                        current_user=u,
                        nonce_header="pg-concurrent-nonce-00112233",
                        dispatch_celery=False,
                    )
                    return 202
                except Exception as exc:
                    return int(getattr(exc, "status_code", 500))

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_race_submit)
            f2 = pool.submit(_race_submit)
            sub_outcomes = sorted([f1.result(), f2.result()])
        assert sub_outcomes == [202, 409]
        # Orphan encrypted blob from losing transaction MUST be cleaned up!
        stored_blobs = list(storage_dir.rglob("*.fhir.enc"))
        assert len(stored_blobs) == 1

        # Process job twice (duplicate Celery redelivery) -> strictly 1 quarantine item!
        with PgSession() as db:
            job_row = db.scalar(
                select(InboundFhirIngestionJob).where(
                    InboundFhirIngestionJob.organization_id == pg_org_id
                )
            )
            assert job_row is not None
            pg_job_id = job_row.id
        process_inbound_fhir_job(pg_job_id, db=PgSession(), settings=pg_settings)
        process_inbound_fhir_job(pg_job_id, db=PgSession(), settings=pg_settings)
        with PgSession() as db:
            items = list(
                db.scalars(
                    select(InboundFhirQuarantineItem).where(
                        InboundFhirQuarantineItem.ingestion_job_id == pg_job_id
                    )
                ).all()
            )
            assert len(items) == 1
            pg_item_id = items[0].id

        # Concurrent clinician approvals MUST create strictly 1 LaboratoryReport & 1 TestResult
        from app.schemas.inbound_fhir import InboundReviewDecisionRequest

        def _race_approve() -> int:
            with PgSession() as race_db:
                u = race_db.get(User, pg_doc_id)
                assert u is not None
                approve_quarantine_item(
                    race_db,
                    settings=pg_settings,
                    current_user=u,
                    organization_id=pg_org_id,
                    item_id=pg_item_id,
                    request=InboundReviewDecisionRequest(notes="PG concurrent approve"),
                )
                return 200

        with ThreadPoolExecutor(max_workers=2) as pool:
            a1 = pool.submit(_race_approve)
            a2 = pool.submit(_race_approve)
            assert [a1.result(), a2.result()] == [200, 200]

        with PgSession() as db:
            results = list(db.scalars(select(_TestResult)).all())
            assert len(results) == 1
    finally:
        if storage_dir is not None:
            shutil.rmtree(storage_dir, ignore_errors=True)
        engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :db AND pid <> pg_backend_pid()"
                ),
                {"db": temp_db},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{temp_db}"'))
        admin_engine.dispose()


def test_inbound_hmac_exact_body_skew_boundaries_rotation_and_audit(
    ocr_env: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client = ocr_env["client"]
    org_a = ocr_env["org_a"]
    doc_token = ocr_env["doctor_token"]
    SessionFactory = ocr_env["session_factory"]

    integration_id, secret_v1, _dispatched = _configure_inbound_env(monkeypatch, tmp_path, ocr_env)
    obs = {
        "resourceType": "Observation",
        "id": "obs-hmac-edge",
        "status": "final",
        "code": {"coding": [{"system": "http://loinc.org", "code": "718-7", "display": "Hgb"}]},
        "subject": {"reference": "Patient/OCR-EXT-001"},
        "effectiveDateTime": "2026-12-09T09:00:00Z",
        "valueQuantity": {"value": 13.4, "unit": "g/dL"},
    }
    raw_compact = json.dumps(obs, separators=(",", ":")).encode("utf-8")
    raw_pretty = json.dumps(obs, indent=2).encode("utf-8")

    # Signature over compact body fails when pretty-printed raw bytes arrive (exact body integrity)
    headers_compact = _sign_hmac_headers(secret_v1, raw_compact)
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=headers_compact,
            content=raw_pretty,
        ).status_code
        == status.HTTP_401_UNAUTHORIZED
    )

    # Skew boundaries: future >300s rejected, past >300s rejected, <=295s future/past accepted
    now_s = int(time.time())
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(secret_v1, raw_compact, ts=now_s + 305),
            content=raw_compact,
        ).status_code
        == status.HTTP_401_UNAUTHORIZED
    )
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(secret_v1, raw_compact, ts=now_s - 305),
            content=raw_compact,
        ).status_code
        == status.HTTP_401_UNAUTHORIZED
    )
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers={
                **_sign_hmac_headers(secret_v1, raw_compact, ts=now_s),
                "X-LabSense-Timestamp": "not-an-int",
            },
            content=raw_compact,
        ).status_code
        == status.HTTP_401_UNAUTHORIZED
    )
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(secret_v1, raw_compact, ts=now_s + 290),
            content=raw_compact,
        ).status_code
        == status.HTTP_202_ACCEPTED
    )

    # Rotate secret -> old secret rejected immediately, new secret succeeds
    rot = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound/configure",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"enabled": True, "rotate_signing_secret": True},
    )
    assert rot.status_code == status.HTTP_200_OK
    secret_v2 = rot.json()["inbound_signing_secret_once"]
    assert secret_v2 != secret_v1
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(secret_v1, raw_compact),
            content=raw_compact,
        ).status_code
        == status.HTTP_401_UNAUTHORIZED
    )
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(secret_v2, raw_compact),
            content=raw_compact,
        ).status_code
        == status.HTTP_202_ACCEPTED
    )

    # Failed auth created ZERO jobs beyond the 2 accepted and audit logs never store secrets/nonces
    with SessionFactory() as db:
        jobs = list(db.scalars(select(InboundFhirIngestionJob)).all())
        assert len(jobs) == 2
        auth_fails = list(
            db.scalars(select(AuditLog).where(AuditLog.action == "inbound.auth_failed")).all()
        )
        assert len(auth_fails) >= 4
        audit_dump = json.dumps([a.metadata_json for a in auth_fails])
        assert secret_v1 not in audit_dump
        assert secret_v2 not in audit_dump
        assert "13.4" not in audit_dump


def test_inbound_validator_fuzz_and_bundle_conformance(
    ocr_env: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client = ocr_env["client"]
    org_a = ocr_env["org_a"]
    doc_token = ocr_env["doctor_token"]
    integration_id, secret, _dispatched = _configure_inbound_env(monkeypatch, tmp_path, ocr_env)

    # Invalid UTF-8, malformed JSON, NaN constant, deep nesting, oversized Content-Length
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(secret, b"\xff\xfe"),
            content=b"\xff\xfe",
        ).status_code
        == status.HTTP_400_BAD_REQUEST
    )
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(secret, b"{bad"),
            content=b"{bad",
        ).status_code
        == status.HTTP_400_BAD_REQUEST
    )
    nan_body = b'{"resourceType":"Observation","status":"final","valueQuantity":{"value":NaN}}'
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(secret, nan_body),
            content=nan_body,
        ).status_code
        == status.HTTP_400_BAD_REQUEST
    )

    deep_obj: dict[str, Any] = {"leaf": "ok"}
    for _ in range(28):
        deep_obj = {"nested": deep_obj}
    deep_bytes = json.dumps({"resourceType": "Patient", **deep_obj}).encode("utf-8")
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(secret, deep_bytes),
            content=deep_bytes,
        ).status_code
        == status.HTTP_400_BAD_REQUEST
    )

    # Content-Length limit exceeded returns 413 cleanly
    oversized = b'{"resourceType":"Patient","id":"x","note":[{"text":"' + b"A" * 1_100_000 + b'"}]}'
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers={"Authorization": f"Bearer {doc_token}", "Content-Type": "application/json"},
            content=oversized,
        ).status_code
        == status.HTTP_413_CONTENT_TOO_LARGE
    )

    invalid_payloads: list[tuple[dict[str, Any], int]] = [
        # Invalid FHIR ID path traversal
        ({"resourceType": "Patient", "id": "../../etc/passwd"}, 422),
        # Unsafe FHIR reference path traversal / query injection
        (
            {
                "resourceType": "Observation",
                "status": "final",
                "code": {"text": "Glucose"},
                "subject": {"reference": "Patient/../other?admin=true"},
            },
            400,
        ),
        # Disallowed batch Bundle type
        (
            {
                "resourceType": "Bundle",
                "type": "batch",
                "entry": [{"resource": {"resourceType": "Patient", "id": "p1"}}],
            },
            400,
        ),
        # Invalid transaction Bundle (missing entry.request)
        (
            {
                "resourceType": "Bundle",
                "type": "transaction",
                "entry": [
                    {
                        "fullUrl": "urn:uuid:11111111-1111-4111-8111-111111111101",
                        "resource": {"resourceType": "Patient", "id": "p1"},
                    }
                ],
            },
            422,
        ),
        # Unsupported document Bundle (explicit Option B rejection)
        (
            {
                "resourceType": "Bundle",
                "type": "document",
                "entry": [{"resource": {"resourceType": "Patient", "id": "p1"}}],
            },
            400,
        ),
        # Duplicate fullUrl in Bundle
        (
            {
                "resourceType": "Bundle",
                "type": "collection",
                "entry": [
                    {
                        "fullUrl": "urn:uuid:11111111-1111-4111-8111-111111111101",
                        "resource": {"resourceType": "Patient", "id": "p1"},
                    },
                    {
                        "fullUrl": "urn:uuid:11111111-1111-4111-8111-111111111101",
                        "resource": {"resourceType": "Organization", "id": "org1", "name": "Org"},
                    },
                ],
            },
            422,
        ),
        # Dangling urn:uuid Bundle reference
        (
            {
                "resourceType": "Bundle",
                "type": "collection",
                "entry": [
                    {
                        "fullUrl": "urn:uuid:11111111-1111-4111-8111-111111111102",
                        "resource": {
                            "resourceType": "Observation",
                            "status": "final",
                            "code": {"text": "Glu"},
                            "subject": {
                                "reference": "urn:uuid:99999999-9999-4999-8999-999999999999"
                            },
                        },
                    }
                ],
            },
            422,
        ),
        # Cross-organization Bundle scope
        (
            {
                "resourceType": "Bundle",
                "type": "collection",
                "entry": [
                    {"resource": {"resourceType": "Organization", "id": "org1", "name": "Org A"}},
                    {"resource": {"resourceType": "Organization", "id": "org2", "name": "Org B"}},
                ],
            },
            422,
        ),
        # Disallowed attachment URLs (javascript & external URL) & invalid base64
        (
            {
                "resourceType": "DocumentReference",
                "status": "current",
                "content": [
                    {"attachment": {"contentType": "application/pdf", "url": "javascript:alert(1)"}}
                ],
            },
            400,
        ),
        (
            {
                "resourceType": "DocumentReference",
                "status": "current",
                "content": [
                    {
                        "attachment": {
                            "contentType": "application/pdf",
                            "url": "https://external.example.org/lab.pdf",
                        }
                    }
                ],
            },
            400,
        ),
        (
            {
                "resourceType": "DocumentReference",
                "status": "current",
                "content": [
                    {"attachment": {"contentType": "application/pdf", "data": "not!valid!b64"}}
                ],
            },
            400,
        ),
    ]
    for obj, expected_code in invalid_payloads:
        raw = json.dumps(obj).encode("utf-8")
        resp = client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(secret, raw),
            content=raw,
        )
        assert resp.status_code == expected_code


def test_inbound_quarantine_crypto_separation_malware_scan_and_retention(
    ocr_env: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # 1. Domain-separated HKDF q1: encryption rejects integration OAuth key and tampering
    ct = encrypt_quarantine_payload(
        '{"resourceType":"Patient","id":"p-secret"}',
        master_key="quarantine-master-key-32-chars-minimum",
        key_id="qk1",
    )
    assert ct.startswith("q1:qk1:")
    pt, _ = decrypt_quarantine_payload_with_key_id(
        ct, master_key="quarantine-master-key-32-chars-minimum", active_key_id="qk1"
    )
    assert "p-secret" in pt
    with pytest.raises(ValueError):
        decrypt_quarantine_payload_with_key_id(
            ct, master_key="wrong-key-32-chars-minimum-0000", active_key_id="qk1"
        )
    parts = ct.split(":")
    tampered = f"{parts[0]}:{parts[1]}:{parts[2]}:A{parts[3][1:]}"
    with pytest.raises(ValueError):
        decrypt_quarantine_payload_with_key_id(
            tampered, master_key="quarantine-master-key-32-chars-minimum", active_key_id="qk1"
        )
    with pytest.raises(ValidationError):
        Settings(
            environment="production",
            auth_jwt_secret="jwt-prod-secret-minimum-32-characters-1",
            auth_mfa_encryption_key="mfa-prod-secret-minimum-32-characters-1",
            integration_secret_encryption_key="int-prod-secret-minimum-32-characters-1",
            inbound_quarantine_encryption_key="int-prod-secret-minimum-32-characters-1",
            rate_limit_backend="redis",
            malware_scanner_backend="clamav",
            malware_scanner_host="clamav",
            email_provider="smtp",
            smtp_host="smtp.example.org",
            invitation_delivery_provider="email",
            ocr_processing_backend="celery_redis",
            document_storage_backend="local_filesystem",
            document_storage_dir="/var/labsense/docs",
            integration_allow_sandbox_urls=False,
        )

    # 2. Inline DocumentReference attachment scan fails closed if ClamAV unconfigured
    client = ocr_env["client"]
    org_a = ocr_env["org_a"]
    doc_token = ocr_env["doctor_token"]
    SessionFactory = ocr_env["session_factory"]
    integration_id, secret, _ = _configure_inbound_env(monkeypatch, tmp_path, ocr_env)

    pdf_b64 = base64.b64encode(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF").decode(
        "ascii"
    )
    doc_ref = {
        "resourceType": "DocumentReference",
        "id": "doc-att-1",
        "status": "current",
        "subject": {"reference": "Patient/OCR-EXT-001"},
        "description": "Scanned External Lab PDF",
        "content": [
            {
                "attachment": {
                    "contentType": "application/pdf",
                    "title": "lab_scan.pdf",
                    "data": pdf_b64,
                }
            }
        ],
    }
    raw_doc = json.dumps(doc_ref).encode("utf-8")
    r_sub = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
        headers=_sign_hmac_headers(secret, raw_doc),
        content=raw_doc,
    )
    assert r_sub.status_code == status.HTTP_202_ACCEPTED
    doc_job_id = uuid.UUID(r_sub.json()["id"])
    assert process_inbound_fhir_task(str(doc_job_id)) == "processed"

    items = client.get(
        f"/api/v1/organizations/{org_a.id}/inbound-fhir/items",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()["items"]
    doc_item_id = items[0]["id"]

    # Production fail-closed scanner blocks approval of inline DocumentReference attachment with 503
    monkeypatch.setenv("MALWARE_SCANNER_BACKEND", "clamav_unconfigured")
    get_settings.cache_clear()
    fail_app = client.post(
        f"/api/v1/organizations/{org_a.id}/inbound-fhir/items/{doc_item_id}/approve",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={},
    )
    assert fail_app.status_code == status.HTTP_503_SERVICE_UNAVAILABLE

    # EICAR / malware detection blocks promotion with 422 without creating any MedicalDocument
    eicar_bytes = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    eicar_doc_ref = {
        "resourceType": "DocumentReference",
        "id": "doc-ref-eicar-1",
        "status": "current",
        "subject": {"reference": "Patient/OCR-EXT-001"},
        "description": "EICAR Test Attachment",
        "content": [
            {
                "attachment": {
                    "contentType": "text/plain",
                    "title": "eicar.txt",
                    "data": base64.b64encode(eicar_bytes).decode("ascii"),
                }
            }
        ],
    }
    raw_eicar = json.dumps(eicar_doc_ref).encode("utf-8")
    r_eicar = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
        headers=_sign_hmac_headers(secret, raw_eicar),
        content=raw_eicar,
    )
    assert r_eicar.status_code == status.HTTP_202_ACCEPTED
    assert process_inbound_fhir_task(r_eicar.json()["id"]) == "processed"
    eicar_items = client.get(
        f"/api/v1/organizations/{org_a.id}/inbound-fhir/items?job_id={r_eicar.json()['id']}",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()["items"]
    eicar_item_id = eicar_items[0]["id"]

    from app.core.malware_scan import MalwareScanResult

    monkeypatch.setenv("MALWARE_SCANNER_BACKEND", "clamav")
    monkeypatch.setenv("MALWARE_SCANNER_HOST", "clamav")
    get_settings.cache_clear()
    monkeypatch.setattr(
        "app.core.malware_scan.ClamAVStreamScanner.scan_bytes",
        lambda self, *, data, original_filename=None: MalwareScanResult(
            clean=False,
            scanner_name="clamav",
            active=True,
            signature_name="Win.Test.EICAR_HDB-1",
        ),
    )
    infected_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/inbound-fhir/items/{eicar_item_id}/approve",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={},
    )
    assert infected_resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert infected_resp.json()["error"]["code"] == "malware_detected"
    with SessionFactory() as db:
        assert (
            db.scalar(
                select(MedicalDocument.id).where(MedicalDocument.original_filename == "eicar.txt")
            )
            is None
        )

    # disabled_dev allows promotion & persists scanned bytes + SHA-256 in storage
    monkeypatch.setenv("MALWARE_SCANNER_BACKEND", "disabled_dev")
    get_settings.cache_clear()
    ok_app = client.post(
        f"/api/v1/organizations/{org_a.id}/inbound-fhir/items/{doc_item_id}/approve",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"notes": "Clean inline PDF"},
    )
    assert ok_app.status_code == status.HTTP_200_OK
    approved_doc_id = uuid.UUID(ok_app.json()["approved_document_id"])

    dl_resp = client.get(
        f"/api/v1/documents/{approved_doc_id}/download?purpose=clinical_review",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert dl_resp.status_code == status.HTTP_200_OK
    assert dl_resp.content == base64.b64decode(pdf_b64)

    with SessionFactory() as db:
        med_doc = db.get(MedicalDocument, approved_doc_id)
        assert med_doc is not None
        assert med_doc.storage_provider == "local_private_fs"
        assert (Path(get_settings().document_storage_dir) / med_doc.object_storage_key).is_file()

        # Expire quarantine job retention, set legal_hold=True -> skipped; release hold -> purged!
        j_row = db.get(InboundFhirIngestionJob, doc_job_id)
        assert j_row is not None
        j_row.retention_expires_at = datetime.now(UTC) - timedelta(days=1)
        med_doc.legal_hold = True
        db.commit()

    with SessionFactory() as db:
        sum_held = run_scheduled_retention_cleanup(db, settings=get_settings())
        assert sum_held.inbound_quarantine_skipped_legal_hold == 1
        assert sum_held.inbound_quarantine_purged == 0

    with SessionFactory() as db:
        med_doc = db.get(MedicalDocument, approved_doc_id)
        assert med_doc is not None
        med_doc.legal_hold = False
        db.commit()

    with SessionFactory() as db:
        sum_purged = run_scheduled_retention_cleanup(db, settings=get_settings())
        assert sum_purged.inbound_quarantine_purged == 1
        j_row = db.get(InboundFhirIngestionJob, doc_job_id)
        q_item = db.get(InboundFhirQuarantineItem, uuid.UUID(doc_item_id))
        assert j_row is not None and j_row.quarantine_purged_at is not None
        assert not (
            Path(get_settings().document_storage_dir) / j_row.quarantine_object_key
        ).exists()
        assert q_item is not None and q_item.encrypted_resource_json is None
        assert db.scalar(select(AuditLog.id).where(AuditLog.action == "retention.cleanup_executed"))


def test_inbound_diagnostic_report_linkage_session_revocation_and_rate_limit(
    ocr_env: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client = ocr_env["client"]
    org_a = ocr_env["org_a"]
    doc_token = ocr_env["doctor_token"]
    doctor = ocr_env["doctor"]
    SessionFactory = ocr_env["session_factory"]

    integration_id, secret, _ = _configure_inbound_env(monkeypatch, tmp_path, ocr_env)

    # Submit a DiagnosticReport referencing Observation/obs-link-1 inside a valid collection Bundle
    linked_bundle = {
        "resourceType": "Bundle",
        "type": "collection",
        "entry": [
            {
                "fullUrl": "urn:uuid:11111111-1111-4111-8111-111111111111",
                "resource": {
                    "resourceType": "Patient",
                    "id": "OCR-EXT-001",
                    "identifier": [{"system": "http://example.org/mrn", "value": "OCR-EXT-001"}],
                },
            },
            {
                "fullUrl": "urn:uuid:11111111-1111-4111-8111-111111111112",
                "resource": {
                    "resourceType": "Observation",
                    "id": "obs-link-1",
                    "status": "final",
                    "code": {
                        "coding": [
                            {"system": "http://loinc.org", "code": "718-7", "display": "Hgb"}
                        ]
                    },
                    "subject": {"reference": "Patient/OCR-EXT-001"},
                    "effectiveDateTime": "2026-12-09T07:00:00Z",
                    "valueQuantity": {"value": 13.9, "unit": "g/dL"},
                },
            },
            {
                "fullUrl": "urn:uuid:11111111-1111-4111-8111-111111111113",
                "resource": {
                    "resourceType": "DiagnosticReport",
                    "id": "dr-link-1",
                    "status": "final",
                    "code": {"text": "CBC Panel"},
                    "subject": {"reference": "Patient/OCR-EXT-001"},
                    "effectiveDateTime": "2026-12-09T07:00:00Z",
                    "result": [{"reference": "Observation/obs-link-1"}],
                },
            },
        ],
    }
    raw_b = json.dumps(linked_bundle).encode("utf-8")
    r_sub = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
        headers=_sign_hmac_headers(secret, raw_b),
        content=raw_b,
    )
    assert r_sub.status_code == status.HTTP_202_ACCEPTED
    assert process_inbound_fhir_task(r_sub.json()["id"]) == "processed"

    items = client.get(
        f"/api/v1/organizations/{org_a.id}/inbound-fhir/items",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()["items"]
    by_type = {it["resource_type"]: it for it in items}
    pat_item_id = by_type["Patient"]["id"]
    obs_item_id = by_type["Observation"]["id"]
    dr_item_id = by_type["DiagnosticReport"]["id"]

    # Administrative Patient cannot approve into clinical records (400)
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/inbound-fhir/items/{pat_item_id}/approve",
            headers={"Authorization": f"Bearer {doc_token}"},
            json={},
        ).status_code
        == status.HTTP_400_BAD_REQUEST
    )

    # DiagnosticReport cannot approve while referenced Observation is unapproved (409)
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/inbound-fhir/items/{dr_item_id}/approve",
            headers={"Authorization": f"Bearer {doc_token}"},
            json={},
        ).status_code
        == status.HTTP_409_CONFLICT
    )

    # Approving referenced Observation unblocks DiagnosticReport approval cleanly
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/inbound-fhir/items/{obs_item_id}/approve",
            headers={"Authorization": f"Bearer {doc_token}"},
            json={},
        ).status_code
        == status.HTTP_200_OK
    )
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/inbound-fhir/items/{dr_item_id}/approve",
            headers={"Authorization": f"Bearer {doc_token}"},
            json={},
        ).status_code
        == status.HTTP_200_OK
    )

    # Revoking doctor's auth sessions immediately blocks inbound access (401)
    with SessionFactory() as db:
        AuthSessionRepository(db).revoke_all_for_user(
            user_id=doctor.id, revoked_at=datetime.now(UTC), reason="security_test"
        )
        db.commit()
    assert (
        client.get(
            f"/api/v1/organizations/{org_a.id}/inbound-fhir/items",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == status.HTTP_401_UNAUTHORIZED
    )

    # Rate limit triggers 429 on tight window
    monkeypatch.setenv("INBOUND_FHIR_RATE_LIMIT_MAX", "2")
    get_settings.cache_clear()
    ping_obs = json.dumps(
        {
            "resourceType": "Observation",
            "status": "final",
            "code": {"text": "Glu"},
            "subject": {"reference": "Patient/OCR-EXT-001"},
        }
    ).encode("utf-8")
    codes = [
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(secret, ping_obs),
            content=ping_obs,
        ).status_code
        for _ in range(3)
    ]
    assert 429 in codes


def test_inbound_operations_observability_and_transaction_bundle(
    ocr_env: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client = ocr_env["client"]
    org_a = ocr_env["org_a"]
    org_b = ocr_env["org_b"]
    doc_token = ocr_env["doctor_token"]
    viewer_token = ocr_env["viewer_token"]
    org_b_doc_token = ocr_env["other_doc_token"]
    integration_id, secret, _ = _configure_inbound_env(monkeypatch, tmp_path, ocr_env)

    # Valid transaction Bundle with urn:uuid resolution enters quarantine cleanly
    tx_bundle = {
        "resourceType": "Bundle",
        "type": "transaction",
        "entry": [
            {
                "fullUrl": "urn:uuid:11111111-1111-4111-8111-111111111101",
                "request": {"method": "POST", "url": "Patient"},
                "resource": {
                    "resourceType": "Patient",
                    "id": "pat-tx-1",
                    "identifier": [{"value": "OCR-EXT-001"}],
                },
            },
            {
                "fullUrl": "urn:uuid:11111111-1111-4111-8111-111111111199",
                "request": {"method": "POST", "url": "Observation"},
                "resource": {
                    "resourceType": "Observation",
                    "id": "obs-tx-1",
                    "status": "final",
                    "code": {"text": "ALT"},
                    "subject": {"reference": "urn:uuid:11111111-1111-4111-8111-111111111101"},
                    "valueQuantity": {"value": 24, "unit": "U/L"},
                    "effectiveDateTime": "2026-04-12T10:00:00Z",
                },
            },
        ],
    }
    raw_tx = json.dumps(tx_bundle).encode("utf-8")
    r_tx = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/inbound",
        headers=_sign_hmac_headers(secret, raw_tx),
        content=raw_tx,
    )
    assert r_tx.status_code == status.HTTP_202_ACCEPTED
    assert process_inbound_fhir_task(r_tx.json()["id"]) == "processed"

    # Authorized doctor retrieves strictly non-PHI operations metrics
    ops = client.get(
        f"/api/v1/organizations/{org_a.id}/inbound-fhir/operations",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert ops.status_code == status.HTTP_200_OK
    data = ops.json()
    assert data["jobs_received_total"] >= 1
    assert data["jobs_awaiting_review"] >= 1
    assert data["items_awaiting_review"] >= 1
    assert data["latest_processing_duration_ms"] is not None
    assert "retention_beat_enabled" in data
    assert "malware_scanner_status" in data
    serialized = json.dumps(data)
    assert "OCR-EXT-001" not in serialized
    assert "obs-tx-1" not in serialized

    # VIEWER and cross-org clinician denied
    assert (
        client.get(
            f"/api/v1/organizations/{org_a.id}/inbound-fhir/operations",
            headers={"Authorization": f"Bearer {viewer_token}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_b.id}/inbound-fhir/operations",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        client.get(
            f"/api/v1/organizations/{org_a.id}/inbound-fhir/operations",
            headers={"Authorization": f"Bearer {org_b_doc_token}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    sys_info = client.get("/api/v1/system/info")
    assert sys_info.status_code == status.HTTP_200_OK
    info_json = sys_info.json()
    assert "redis_broker_status" in info_json
    assert "celery_workers_online" in info_json
    assert info_json["retention_scheduler_enabled"] is True
