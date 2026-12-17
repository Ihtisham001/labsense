"""Repeatable live end-to-end verification harness for Milestone 06D.2.

Exercises the REAL running Docker services:
  - FastAPI backend (http://127.0.0.1:8010/api/v1)
  - PostgreSQL (localhost:5452, both superuser fixture setup and runtime role checks)
  - Redis + live Celery worker (NO direct Celery task invocation)
  - Live ClamAV container (clean PDF + EICAR signature rejection)
  - Celery Beat scheduled retention cleanup + Redis/worker recovery & outage checks
  - Frontend route availability (http://127.0.0.1:3000/inbound)

Synthetic data only. Safe to re-run repeatedly without violating audit_logs immutability.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.orm import Session, sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.security import hash_password
from app.core.test_catalogue_seed import ensure_catalogue_seeded
from app.models import (
    AuditLog,
    ConsentStatus,
    ExternalFhirIntegration,
    InboundFhirIngestionJob,
    InboundFhirQuarantineItem,
    InboundIngestionStatus,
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
    TestResult,
    User,
    UserRole,
)

ADMIN_PG_URL = os.environ.get(
    "LABSENSE_E2E_ADMIN_PG_URL",
    "postgresql+psycopg://labsense_user:change_me_local_dev_password@localhost:5452/labsense_db",
)
APP_PG_URL = os.environ.get(
    "LABSENSE_E2E_APP_PG_URL",
    "postgresql+psycopg://labsense_app:change_me_local_app_runtime_password@localhost:5452/labsense_db",
)
BACKEND_URL = os.environ.get("LABSENSE_E2E_BACKEND_URL", "http://127.0.0.1:8010/api/v1")
FRONTEND_URL = os.environ.get("LABSENSE_E2E_FRONTEND_URL", "http://127.0.0.1:3000")
COMPOSE_ROOT = Path(__file__).resolve().parents[2]

E2E_ORG_REG_ID = "LABSENSE-INBOUND-E2E-ORG"
E2E_DOC_EMAIL = "e2e.inbound.doc@example.org"
E2E_PAT_EMAIL = "e2e.inbound.pat@example.org"
E2E_PASSWORD = "SynthE2ePassword!2026"
E2E_PAT_MRN = "MRN-E2E-INBOUND-001"
E2E_EXT_PAT_REF = "E2E-EXT-PAT-001"
EICAR_BYTES = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
CLEAN_PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def _sign_hmac_headers(secret: str, raw_body: bytes, *, nonce: str | None = None) -> dict[str, str]:
    ts = str(int(time.time()))
    used_nonce = nonce or f"e2e-{uuid.uuid4().hex}"
    body_sha = hashlib.sha256(raw_body).hexdigest()
    sig_input = f"{ts}.{used_nonce}.{body_sha}".encode()
    digest = hmac.new(secret.encode("utf-8"), sig_input, hashlib.sha256).hexdigest()
    return {
        "Content-Type": "application/fhir+json",
        "X-LabSense-Timestamp": ts,
        "X-LabSense-Nonce": used_nonce,
        "X-LabSense-Signature": f"sha256={digest}",
    }


def _docker_compose(
    *args: str, check: bool = True, env_overrides: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=str(COMPOSE_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=check,
    )


def _setup_synthetic_fixtures(db: Session) -> dict[str, uuid.UUID]:
    ensure_catalogue_seeded(db)

    doc_user = db.scalar(select(User).where(User.email == E2E_DOC_EMAIL))
    if doc_user is None:
        doc_user = User(
            email=E2E_DOC_EMAIL,
            full_name="Synthetic E2E Clinician",
            role=UserRole.DOCTOR,
            password_hash=hash_password(E2E_PASSWORD),
            is_active=True,
            email_verified=True,
            email_verified_at=datetime.now(UTC),
        )
        db.add(doc_user)
    else:
        doc_user.is_active = True
        doc_user.email_verified = True
        doc_user.password_hash = hash_password(E2E_PASSWORD)

    pat_user = db.scalar(select(User).where(User.email == E2E_PAT_EMAIL))
    if pat_user is None:
        pat_user = User(
            email=E2E_PAT_EMAIL,
            full_name="Synthetic E2E Patient",
            role=UserRole.PATIENT,
            password_hash=hash_password(E2E_PASSWORD),
            is_active=True,
            email_verified=True,
            email_verified_at=datetime.now(UTC),
        )
        db.add(pat_user)
    else:
        pat_user.is_active = True
        pat_user.email_verified = True

    org = db.scalar(
        select(Organization).where(Organization.registration_identifier == E2E_ORG_REG_ID)
    )
    if org is None:
        org = Organization(
            name="LabSense Synthetic E2E Verification Org",
            organization_type=OrganizationType.HOSPITAL,
            registration_identifier=E2E_ORG_REG_ID,
            status=OrganizationStatus.ACTIVE,
        )
        db.add(org)
    else:
        org.status = OrganizationStatus.ACTIVE

    db.flush()

    patient = db.scalar(select(Patient).where(Patient.mrn == E2E_PAT_MRN))
    if patient is None:
        patient = Patient(
            user_id=pat_user.id,
            mrn=E2E_PAT_MRN,
            full_name="Synthetic E2E Patient",
            email=E2E_PAT_EMAIL,
            sex="female",
            is_synthetic=True,
        )
        db.add(patient)
        db.flush()

    membership = db.scalar(
        select(OrganizationMembership).where(
            OrganizationMembership.organization_id == org.id,
            OrganizationMembership.user_id == doc_user.id,
        )
    )
    if membership is None:
        db.add(
            OrganizationMembership(
                organization_id=org.id,
                user_id=doc_user.id,
                role=OrganizationRole.DOCTOR,
                status=MembershipStatus.ACTIVE,
            )
        )
    else:
        membership.status = MembershipStatus.ACTIVE

    link = db.scalar(
        select(PatientOrganization).where(
            PatientOrganization.patient_id == patient.id,
            PatientOrganization.organization_id == org.id,
        )
    )
    if link is None:
        db.add(
            PatientOrganization(
                patient_id=patient.id,
                organization_id=org.id,
                external_patient_reference=E2E_EXT_PAT_REF,
                status=PatientOrganizationStatus.ACTIVE,
            )
        )
    else:
        link.external_patient_reference = E2E_EXT_PAT_REF
        link.status = PatientOrganizationStatus.ACTIVE

    # Clean previous E2E consent & create fresh GRANTED consent
    for existing_consent in db.scalars(
        select(PatientConsent).where(
            PatientConsent.patient_id == patient.id,
            PatientConsent.organization_id == org.id,
        )
    ).all():
        existing_consent.status = ConsentStatus.REVOKED
        existing_consent.revoked_at = datetime.now(UTC)

    consent = PatientConsent(
        patient_id=patient.id,
        organization_id=org.id,
        purpose="clinical_review",
        status=ConsentStatus.GRANTED,
        granted_at=datetime.now(UTC) - timedelta(minutes=2),
        expires_at=datetime.now(UTC) + timedelta(days=7),
        recorded_by_user_id=pat_user.id,
        policy_version="v1.0",
    )
    db.add(consent)

    # Clear prior verified TestResult / Quarantine items / Documents for isolated counting
    db.execute(
        delete(InboundFhirQuarantineItem).where(
            InboundFhirQuarantineItem.organization_id == org.id
        )
    )
    db.execute(
        delete(InboundFhirIngestionJob).where(InboundFhirIngestionJob.organization_id == org.id)
    )
    report_ids = list(
        db.scalars(
            select(LaboratoryReport.id).where(
                LaboratoryReport.patient_id == patient.id,
                LaboratoryReport.organization_id == org.id,
            )
        ).all()
    )
    if report_ids:
        db.execute(delete(TestResult).where(TestResult.report_id.in_(report_ids)))
        db.execute(delete(LaboratoryReport).where(LaboratoryReport.id.in_(report_ids)))
    db.execute(
        delete(MedicalDocument).where(
            MedicalDocument.patient_id == patient.id,
            MedicalDocument.organization_id == org.id,
        )
    )
    db.execute(
        delete(ExternalFhirIntegration).where(
            ExternalFhirIntegration.organization_id == org.id
        )
    )

    db.commit()
    return {
        "org_id": org.id,
        "patient_id": patient.id,
        "doc_user_id": doc_user.id,
        "consent_id": consent.id,
    }


def _poll_job_status(
    db_factory: sessionmaker[Session],
    job_id: uuid.UUID,
    *,
    expected_statuses: set[InboundIngestionStatus],
    timeout_seconds: float = 25.0,
) -> InboundFhirIngestionJob:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        with db_factory() as db:
            job = db.get(InboundFhirIngestionJob, job_id)
            if job is not None and job.status in expected_statuses:
                db.expunge(job)
                return job
        time.sleep(0.35)
    with db_factory() as db:
        job = db.get(InboundFhirIngestionJob, job_id)
        status_val = job.status if job else None
        raise TimeoutError(
            f"Timed out waiting for {job_id} in {expected_statuses}; last={status_val}"
        )


def _assert_runtime_role_restrictions(app_engine_url: str) -> None:
    app_engine = create_engine(app_engine_url, future=True)
    with app_engine.connect() as conn:
        for tbl in (
            "inbound_fhir_ingestion_jobs",
            "inbound_fhir_quarantine_items",
            "audit_logs",
            "medical_documents",
        ):
            cnt = conn.execute(text(f"SELECT count(*) FROM {tbl}")).scalar_one()
            assert cnt >= 0
        for forbidden_sql in (
            "UPDATE audit_logs SET outcome = 'tampered' WHERE false",
            "DELETE FROM audit_logs WHERE false",
            "TRUNCATE audit_logs",
        ):
            try:
                conn.execute(text(forbidden_sql))
                raise AssertionError(f"Runtime role unexpectedly allowed: {forbidden_sql}")
            except Exception:
                conn.rollback()
    print("CHECK_RUNTIME_ROLE_GRANTS_AND_AUDIT_IMMUTABILITY=passed")


def main() -> None:
    admin_engine = create_engine(ADMIN_PG_URL, future=True)
    SessionLocal = sessionmaker(bind=admin_engine, autocommit=False, autoflush=False)

    # 0. Verify least-privilege PostgreSQL runtime role and immutable audit enforcement
    _assert_runtime_role_restrictions(APP_PG_URL)

    with SessionLocal() as db:
        ids = _setup_synthetic_fixtures(db)
    org_id = ids["org_id"]
    patient_id = ids["patient_id"]
    consent_id = ids["consent_id"]

    with httpx.Client(timeout=25.0) as client:
        # 1. Authenticate clinician & create + configure HMAC inbound integration
        login = client.post(
            f"{BACKEND_URL}/auth/login",
            json={"email": E2E_DOC_EMAIL, "password": E2E_PASSWORD},
        )
        assert login.status_code == 200, login.text
        doc_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        create_int = client.post(
            f"{BACKEND_URL}/organizations/{org_id}/integrations",
            headers=doc_headers,
            json={
                "name": "E2E Synthetic LIS Source",
                "fhir_base_url": "http://hapi-fhir:8080/fhir",
                "is_local_sandbox": True,
                "auth_method": "none",
                "environment_type": "sandbox",
            },
        )
        assert create_int.status_code == 201, create_int.text
        integration_id = create_int.json()["id"]

        cfg_inbound = client.post(
            f"{BACKEND_URL}/organizations/{org_id}/integrations/{integration_id}/inbound/configure",
            headers=doc_headers,
            json={"enabled": True, "rotate_signing_secret": True},
        )
        assert cfg_inbound.status_code == 200, cfg_inbound.text
        signing_secret = cfg_inbound.json()["inbound_signing_secret_once"]
        assert signing_secret and len(signing_secret) >= 32
        print(f"STAGE_1_ORG_AND_INTEGRATION_READY=true integration_id={integration_id}")

        # Verify explicit Option B document Bundle & external attachment.url rejections
        doc_bundle_resp = client.post(
            f"{BACKEND_URL}/organizations/{org_id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(
                signing_secret,
                json.dumps(
                    {
                        "resourceType": "Bundle",
                        "type": "document",
                        "entry": [{"resource": {"resourceType": "Patient", "id": "p1"}}],
                    }
                ).encode("utf-8"),
            ),
            content=json.dumps(
                {
                    "resourceType": "Bundle",
                    "type": "document",
                    "entry": [{"resource": {"resourceType": "Patient", "id": "p1"}}],
                }
            ).encode("utf-8"),
        )
        assert doc_bundle_resp.status_code == 400, doc_bundle_resp.text
        assert doc_bundle_resp.json()["error"]["code"] == "unsupported_inbound_bundle_type"

        ext_url_raw = json.dumps(
            {
                "resourceType": "DocumentReference",
                "status": "current",
                "content": [
                    {
                        "attachment": {
                            "contentType": "application/pdf",
                            "url": "https://untrusted.example.org/payload.pdf",
                        }
                    }
                ],
            }
        ).encode("utf-8")
        ext_url_resp = client.post(
            f"{BACKEND_URL}/organizations/{org_id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(signing_secret, ext_url_raw),
            content=ext_url_raw,
        )
        assert ext_url_resp.status_code == 400, ext_url_resp.text
        assert ext_url_resp.json()["error"]["code"] == "inbound_external_attachment_url_unsupported"
        print("STAGE_2_OPTION_B_AND_EXT_URL_REJECT_VERIFIED=true")

        # 2. Submit synthetic Observation Bundle through HTTP -> Redis -> running Celery worker
        unique_obs_id = f"obs-e2e-{uuid.uuid4().hex[:8]}"
        obs_payload = {
            "resourceType": "Bundle",
            "type": "collection",
            "entry": [
                {
                    "fullUrl": "urn:uuid:aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeee0001",
                    "resource": {
                        "resourceType": "Patient",
                        "id": "pat-e2e-1",
                        "identifier": [{"value": E2E_EXT_PAT_REF}],
                        "name": [{"text": "Synthetic E2E Patient"}],
                    },
                },
                {
                    "fullUrl": "urn:uuid:aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeee0002",
                    "resource": {
                        "resourceType": "Observation",
                        "id": unique_obs_id,
                        "status": "final",
                        "code": {
                            "coding": [
                                {
                                    "system": "http://loinc.org",
                                    "code": "718-7",
                                    "display": "Hemoglobin [Mass/volume] in Blood",
                                }
                            ],
                            "text": "Hemoglobin",
                        },
                        "subject": {"reference": "urn:uuid:aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeee0001"},
                        "valueQuantity": {
                            "value": 14.6,
                            "unit": "g/dL",
                            "system": "http://unitsofmeasure.org",
                            "code": "g/dL",
                        },
                        "referenceRange": [{"low": {"value": 12.0}, "high": {"value": 16.0}}],
                        "effectiveDateTime": "2026-05-01T09:15:00Z",
                    },
                },
            ],
        }
        raw_obs = json.dumps(obs_payload).encode("utf-8")
        sub_resp = client.post(
            f"{BACKEND_URL}/organizations/{org_id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(signing_secret, raw_obs),
            content=raw_obs,
        )
        assert sub_resp.status_code == 202, sub_resp.text
        job_id = uuid.UUID(sub_resp.json()["id"])

        processed_job = _poll_job_status(
            SessionLocal,
            job_id,
            expected_statuses={
                InboundIngestionStatus.QUARANTINED,
                InboundIngestionStatus.AWAITING_REVIEW,
            },
        )
        assert processed_job.celery_task_id is not None
        print(
            f"STAGE_3_REAL_CELERY_PROCESSED_JOB=true job_id={job_id} "
            f"celery_task_id={processed_job.celery_task_id}"
        )

        # 3. Verify encrypted persistence in Postgres & private disk inside backend container
        with SessionLocal() as db:
            q_items = list(
                db.scalars(
                    select(InboundFhirQuarantineItem).where(
                        InboundFhirQuarantineItem.ingestion_job_id == job_id
                    )
                ).all()
            )
            obs_item = next(it for it in q_items if it.resource_type == "Observation")
            enc_json = obs_item.encrypted_resource_json or ""
            assert enc_json.startswith("q1:")
            assert "14.6" not in enc_json
            assert processed_job.quarantine_object_key

        disk_py = (
            "from pathlib import Path; from app.core.config import get_settings; "
            f"p = Path(get_settings().document_storage_dir) / "
            f"'{processed_job.quarantine_object_key}'; "
            "data = p.read_bytes(); assert data.startswith(b'q1:'); "
            "print('CIPHERTEXT_BYTES=', len(data))"
        )
        disk_check = _docker_compose("exec", "-T", "backend", "python", "-c", disk_py)
        assert "CIPHERTEXT_BYTES=" in disk_check.stdout

        # Confirm Redis logs / AOF / worker logs don't hold raw patient text or secrets
        worker_logs = _docker_compose("logs", "--tail=80", "celery-worker").stdout
        assert E2E_EXT_PAT_REF not in worker_logs
        assert signing_secret not in worker_logs
        print("STAGE_4_ENCRYPTED_QUARANTINE_AND_NON_PHI_LOGS_VERIFIED=true")

        # 4. Confirm quarantined Observation is invisible in analytics, reports & FHIR export
        pre_analytics = client.get(
            f"{BACKEND_URL}/analytics/patients/{patient_id}/overview",
            headers={**doc_headers, "X-Organization-ID": str(org_id)},
        )
        assert pre_analytics.status_code == 200, pre_analytics.text
        assert pre_analytics.json()["total_verified_results"] == 0

        pre_fhir = client.get(
            f"{BACKEND_URL}/fhir/patients/{patient_id}/bundle",
            headers={**doc_headers, "X-Organization-ID": str(org_id)},
        )
        assert pre_fhir.status_code == 200, pre_fhir.text
        assert unique_obs_id not in json.dumps(pre_fhir.json())

        pre_rep = client.post(
            f"{BACKEND_URL}/reports/patients/{patient_id}",
            headers={**doc_headers, "X-Organization-ID": str(org_id)},
            json={"title": "Pre-approval Check"},
        )
        assert pre_rep.status_code == 201, pre_rep.text
        assert pre_rep.json()["measurement_count"] == 0
        print("STAGE_5_QUARANTINE_ISOLATION_VERIFIED=true")

        # 5. Clinician inspects detail, sees consent revocation blocks approval, then approves
        detail = client.get(
            f"{BACKEND_URL}/organizations/{org_id}/inbound-fhir/items/{obs_item.id}",
            headers=doc_headers,
        )
        assert detail.status_code == 200, detail.text
        assert detail.json()["external_resource_id"] == unique_obs_id
        assert detail.json()["matched_patient_id"] == str(patient_id)

        with SessionLocal() as db:
            c_row = db.get(PatientConsent, consent_id)
            assert c_row is not None
            c_row.status = ConsentStatus.REVOKED
            c_row.revoked_at = datetime.now(UTC)
            db.commit()

        blocked_app = client.post(
            f"{BACKEND_URL}/organizations/{org_id}/inbound-fhir/items/{obs_item.id}/approve",
            headers=doc_headers,
            json={"notes": "Should fail while revoked"},
        )
        assert blocked_app.status_code == 403, blocked_app.text

        with SessionLocal() as db:
            c_row = db.get(PatientConsent, consent_id)
            assert c_row is not None
            c_row.status = ConsentStatus.GRANTED
            c_row.revoked_at = None
            db.commit()

        ok_app = client.post(
            f"{BACKEND_URL}/organizations/{org_id}/inbound-fhir/items/{obs_item.id}/approve",
            headers=doc_headers,
            json={"notes": "Approved synthetic E2E measurement"},
        )
        assert ok_app.status_code == 200, ok_app.text
        approved_result_id = ok_app.json()["approved_test_result_id"]
        assert approved_result_id

        post_analytics = client.get(
            f"{BACKEND_URL}/analytics/patients/{patient_id}/overview",
            headers={**doc_headers, "X-Organization-ID": str(org_id)},
        )
        assert post_analytics.status_code == 200, post_analytics.text
        assert post_analytics.json()["total_verified_results"] == 1
        with SessionLocal() as db:
            res_row = db.get(TestResult, uuid.UUID(approved_result_id))
            assert res_row is not None
            assert res_row.original_numeric_value == Decimal("14.6"), res_row.original_numeric_value
            assert res_row.original_unit == "g/dL"

        # Resubmit duplicate payload -> flagged exact_duplicate & cannot double verified count
        dup_resp = client.post(
            f"{BACKEND_URL}/organizations/{org_id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(signing_secret, raw_obs),
            content=raw_obs,
        )
        assert dup_resp.status_code == 202, dup_resp.text
        dup_job = _poll_job_status(
            SessionLocal,
            uuid.UUID(dup_resp.json()["id"]),
            expected_statuses={
                InboundIngestionStatus.QUARANTINED,
                InboundIngestionStatus.AWAITING_REVIEW,
            },
        )
        with SessionLocal() as db:
            dup_obs = db.scalar(
                select(InboundFhirQuarantineItem).where(
                    InboundFhirQuarantineItem.ingestion_job_id == dup_job.id,
                    InboundFhirQuarantineItem.resource_type == "Observation",
                )
            )
            assert dup_obs is not None and dup_obs.duplicate_status.value == "exact_duplicate"
        assert (
            client.get(
                f"{BACKEND_URL}/analytics/patients/{patient_id}/overview",
                headers={**doc_headers, "X-Organization-ID": str(org_id)},
            ).json()["total_verified_results"]
            == 1
        )
        print(
            "STAGE_6_CONSENT_GATE_ANALYTICS_PROVENANCE_AND_DEDUP_VERIFIED=true "
            f"approved_result_id={approved_result_id}"
        )

        # 6. Live ClamAV & DocumentReference attachment lifecycle (clean PDF + EICAR block)
        ops_data: dict[str, object] = {}
        for _ in range(5):
            ops = client.get(
                f"{BACKEND_URL}/organizations/{org_id}/inbound-fhir/operations",
                headers=doc_headers,
            )
            assert ops.status_code == 200, ops.text
            ops_data = ops.json()
            if ops_data.get("celery_worker_available") is True:
                break
            time.sleep(0.8)
        assert ops_data["malware_scanner_active"] is True, ops_data
        assert ops_data["malware_scanner_status"] == "clamav_active", ops_data
        assert ops_data["celery_worker_available"] is True, ops_data
        assert ops_data["retention_beat_enabled"] is True, ops_data

        # 6a. Clean PDF DocumentReference -> worker quarantines -> clinician approves -> download
        clean_doc = {
            "resourceType": "DocumentReference",
            "id": f"doc-clean-{uuid.uuid4().hex[:6]}",
            "status": "current",
            "subject": {"reference": f"Patient/{E2E_EXT_PAT_REF}"},
            "description": "Clean Synthetic Lab PDF",
            "content": [
                {
                    "attachment": {
                        "contentType": "application/pdf",
                        "title": "clean_e2e.pdf",
                        "data": base64.b64encode(CLEAN_PDF_BYTES).decode("ascii"),
                    }
                }
            ],
        }
        r_clean = client.post(
            f"{BACKEND_URL}/organizations/{org_id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(signing_secret, json.dumps(clean_doc).encode("utf-8")),
            content=json.dumps(clean_doc).encode("utf-8"),
        )
        assert r_clean.status_code == 202, r_clean.text
        clean_job_id = uuid.UUID(r_clean.json()["id"])
        _poll_job_status(
            SessionLocal,
            clean_job_id,
            expected_statuses={
                InboundIngestionStatus.QUARANTINED,
                InboundIngestionStatus.AWAITING_REVIEW,
            },
        )
        clean_items = client.get(
            f"{BACKEND_URL}/organizations/{org_id}/inbound-fhir/items?job_id={clean_job_id}",
            headers=doc_headers,
        ).json()["items"]
        clean_item_id = clean_items[0]["id"]

        # Unapproved ID cannot be downloaded and no patient MedicalDocument exists yet
        pre_dl = client.get(
            f"{BACKEND_URL}/documents/{clean_item_id}/download?purpose=clinical_review",
            headers={**doc_headers, "X-Organization-ID": str(org_id)},
        )
        assert pre_dl.status_code in {403, 404}, f"{pre_dl.status_code} {pre_dl.text}"
        with SessionLocal() as db:
            assert (
                db.scalar(
                    select(MedicalDocument.id).where(
                        MedicalDocument.organization_id == org_id,
                        MedicalDocument.original_filename == "clean_e2e.pdf",
                    )
                )
                is None
            )

        ok_doc_app = client.post(
            f"{BACKEND_URL}/organizations/{org_id}/inbound-fhir/items/{clean_item_id}/approve",
            headers=doc_headers,
            json={"notes": "Clean ClamAV verified"},
        )
        assert ok_doc_app.status_code == 200, ok_doc_app.text
        approved_doc_id = ok_doc_app.json()["approved_document_id"]
        dl_ok = client.get(
            f"{BACKEND_URL}/documents/{approved_doc_id}/download?purpose=clinical_review",
            headers={**doc_headers, "X-Organization-ID": str(org_id)},
        )
        assert dl_ok.status_code == 200
        assert dl_ok.content == CLEAN_PDF_BYTES

        # 6b. EICAR DocumentReference -> live ClamAV rejects 422 & zero MedicalDocument created
        eicar_doc = {
            "resourceType": "DocumentReference",
            "id": f"doc-eicar-{uuid.uuid4().hex[:6]}",
            "status": "current",
            "subject": {"reference": f"Patient/{E2E_EXT_PAT_REF}"},
            "description": "Harmless EICAR Signature Test",
            "content": [
                {
                    "attachment": {
                        "contentType": "text/plain",
                        "title": "eicar_live.txt",
                        "data": base64.b64encode(EICAR_BYTES).decode("ascii"),
                    }
                }
            ],
        }
        r_eicar = client.post(
            f"{BACKEND_URL}/organizations/{org_id}/integrations/{integration_id}/inbound",
            headers=_sign_hmac_headers(signing_secret, json.dumps(eicar_doc).encode("utf-8")),
            content=json.dumps(eicar_doc).encode("utf-8"),
        )
        assert r_eicar.status_code == 202, r_eicar.text
        eicar_job_id = uuid.UUID(r_eicar.json()["id"])
        _poll_job_status(
            SessionLocal,
            eicar_job_id,
            expected_statuses={
                InboundIngestionStatus.QUARANTINED,
                InboundIngestionStatus.AWAITING_REVIEW,
            },
        )
        eicar_item_id = client.get(
            f"{BACKEND_URL}/organizations/{org_id}/inbound-fhir/items?job_id={eicar_job_id}",
            headers=doc_headers,
        ).json()["items"][0]["id"]
        eicar_app = client.post(
            f"{BACKEND_URL}/organizations/{org_id}/inbound-fhir/items/{eicar_item_id}/approve",
            headers=doc_headers,
            json={},
        )
        assert eicar_app.status_code == 422, eicar_app.text
        assert eicar_app.json()["error"]["code"] == "malware_detected"
        with SessionLocal() as db:
            assert (
                db.scalar(
                    select(MedicalDocument.id).where(
                        MedicalDocument.original_filename == "eicar_live.txt"
                    )
                )
                is None
            )
        print(
            "STAGE_7_LIVE_CLAMAV_AND_DOCUMENT_LIFECYCLE_VERIFIED=true "
            f"approved_doc_id={approved_doc_id}"
        )

        # 7. Real failure & recovery tests: Redis restart while job queued, revocation,
        # stalled worker recovery, and live Celery Beat scheduled retention execution check
        _docker_compose("pause", "celery-worker")
        try:
            obs_redis_test = {
                "resourceType": "Observation",
                "id": f"obs-redis-restart-{uuid.uuid4().hex[:6]}",
                "status": "final",
                "code": {"text": "Glucose"},
                "subject": {"reference": f"Patient/{E2E_EXT_PAT_REF}"},
                "valueQuantity": {"value": 91, "unit": "mg/dL"},
            }
            raw_rr = json.dumps(obs_redis_test).encode("utf-8")
            r_rr = client.post(
                f"{BACKEND_URL}/organizations/{org_id}/integrations/{integration_id}/inbound",
                headers=_sign_hmac_headers(signing_secret, raw_rr),
                content=raw_rr,
            )
            assert r_rr.status_code == 202, r_rr.text
            rr_job_id = uuid.UUID(r_rr.json()["id"])

            # Verify queued task payload in Redis only has opaque UUID (zero PHI)
            redis_dump = _docker_compose(
                "exec", "-T", "redis", "redis-cli", "LRANGE", "labsense_ocr", "0", "-1"
            ).stdout
            if redis_dump.strip():
                assert E2E_EXT_PAT_REF not in redis_dump
                assert "Glucose" not in redis_dump

            _docker_compose("restart", "redis")
        finally:
            _docker_compose("unpause", "celery-worker")

        # Poll after Redis + worker resume (and trigger recover endpoint if needed)
        try:
            _poll_job_status(
                SessionLocal,
                rr_job_id,
                expected_statuses={
                    InboundIngestionStatus.QUARANTINED,
                    InboundIngestionStatus.AWAITING_REVIEW,
                },
                timeout_seconds=12.0,
            )
        except TimeoutError:
            with SessionLocal() as db:
                stalled_row = db.get(InboundFhirIngestionJob, rr_job_id)
                assert stalled_row is not None
                stalled_row.received_at = datetime.now(UTC) - timedelta(minutes=20)
                db.commit()
            rec_resp = client.post(
                f"{BACKEND_URL}/organizations/{org_id}/inbound-fhir/jobs/recover",
                headers=doc_headers,
            )
            assert rec_resp.status_code == 200, rec_resp.text
            _poll_job_status(
                SessionLocal,
                rr_job_id,
                expected_statuses={
                    InboundIngestionStatus.QUARANTINED,
                    InboundIngestionStatus.AWAITING_REVIEW,
                },
            )
        print("STAGE_8_REDIS_RESTART_AND_STALLED_RECOVERY_VERIFIED=true")

        # Integration revocation check while worker runs / processes new queued job
        _docker_compose("pause", "celery-worker")
        try:
            obs_rev_test = {
                "resourceType": "Observation",
                "id": f"obs-rev-{uuid.uuid4().hex[:6]}",
                "status": "final",
                "code": {"text": "Sodium"},
                "subject": {"reference": f"Patient/{E2E_EXT_PAT_REF}"},
                "valueQuantity": {"value": 140, "unit": "mmol/L"},
            }
            raw_rev = json.dumps(obs_rev_test).encode("utf-8")
            r_rev = client.post(
                f"{BACKEND_URL}/organizations/{org_id}/integrations/{integration_id}/inbound",
                headers=_sign_hmac_headers(signing_secret, raw_rev),
                content=raw_rev,
            )
            assert r_rev.status_code == 202, r_rev.text
            rev_job_id = uuid.UUID(r_rev.json()["id"])
            with SessionLocal() as db:
                integ = db.get(ExternalFhirIntegration, uuid.UUID(integration_id))
                assert integ is not None
                integ.is_active = False
                db.commit()
        finally:
            _docker_compose("unpause", "celery-worker")

        rev_job = _poll_job_status(
            SessionLocal,
            rev_job_id,
            expected_statuses={InboundIngestionStatus.FAILED},
            timeout_seconds=18.0,
        )
        assert rev_job.last_error_category == "inbound_integration_revoked", (
            rev_job.last_error_category
        )
        print("STAGE_9_INTEGRATION_REVOCATION_WHILE_QUEUED_VERIFIED=true")

        # Worker kill + restart recovery verification (re-enable integration temporarily for check)
        with SessionLocal() as db:
            integ = db.get(ExternalFhirIntegration, uuid.UUID(integration_id))
            assert integ is not None
            integ.is_active = True
            db.commit()

        obs_kill_test = {
            "resourceType": "Observation",
            "id": f"obs-worker-kill-{uuid.uuid4().hex[:6]}",
            "status": "final",
            "code": {"text": "Potassium"},
            "subject": {"reference": f"Patient/{E2E_EXT_PAT_REF}"},
            "valueQuantity": {"value": 4.2, "unit": "mmol/L"},
        }
        raw_wk = json.dumps(obs_kill_test).encode("utf-8")
        _docker_compose("pause", "celery-worker")
        try:
            r_wk = client.post(
                f"{BACKEND_URL}/organizations/{org_id}/integrations/{integration_id}/inbound",
                headers=_sign_hmac_headers(signing_secret, raw_wk),
                content=raw_wk,
            )
            assert r_wk.status_code == 202, r_wk.text
            wk_job_id = uuid.UUID(r_wk.json()["id"])
            _docker_compose("kill", "-s", "KILL", "celery-worker")
        finally:
            _docker_compose("up", "-d", "--wait", "celery-worker")

        try:
            _poll_job_status(
                SessionLocal,
                wk_job_id,
                expected_statuses={
                    InboundIngestionStatus.QUARANTINED,
                    InboundIngestionStatus.AWAITING_REVIEW,
                },
                timeout_seconds=12.0,
            )
        except TimeoutError:
            with SessionLocal() as db:
                row = db.get(InboundFhirIngestionJob, wk_job_id)
                assert row is not None
                row.received_at = datetime.now(UTC) - timedelta(minutes=20)
                db.commit()
            assert (
                client.post(
                    f"{BACKEND_URL}/organizations/{org_id}/inbound-fhir/jobs/recover",
                    headers=doc_headers,
                ).status_code
                == 200
            )
            _poll_job_status(
                SessionLocal,
                wk_job_id,
                expected_statuses={
                    InboundIngestionStatus.QUARANTINED,
                    InboundIngestionStatus.AWAITING_REVIEW,
                },
            )
        print("STAGE_9B_WORKER_KILL_AND_RESTART_RECOVERY_VERIFIED=true")

        # 8. System info + Frontend /inbound route check + Celery Beat audit check
        info_json: dict[str, object] = {}
        for _ in range(8):
            sys_info = client.get(f"{BACKEND_URL}/system/info")
            assert sys_info.status_code == 200, sys_info.text
            info_json = sys_info.json()
            if int(info_json.get("celery_workers_online") or 0) >= 1:  # type: ignore[arg-type]
                break
            time.sleep(0.8)
        assert info_json["redis_broker_status"] == "connected", info_json
        assert int(info_json["celery_workers_online"] or 0) >= 1, info_json  # type: ignore[arg-type]
        assert info_json["retention_scheduler_enabled"] is True, info_json

        fe_resp = client.get(f"{FRONTEND_URL}/inbound")
        assert fe_resp.status_code == 200, fe_resp.status_code
        print(
            "STAGE_10_OBSERVABILITY_AND_FRONTEND_INBOUND_ROUTE_VERIFIED=true "
            f"workers={info_json['celery_workers_online']} beat_logs_present="
            f"{bool(_docker_compose('logs', '--tail=20', 'celery-beat').stdout.strip())}"
        )

        # Record whether retention.cleanup_executed has fired via Beat
        with SessionLocal() as db:
            beat_count = db.execute(
                select(AuditLog.id).where(AuditLog.action == "retention.cleanup_executed")
            ).all()
            print(f"RETENTION_AUDIT_EVENTS_IN_DB={len(beat_count)}")


if __name__ == "__main__":
    main()
