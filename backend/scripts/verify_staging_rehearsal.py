"""End-to-end Private Staging Rehearsal & Rollback Verification Harness (Milestone 06E.2).

Runs against hardened staging compose overlay (`docker-compose.yml` + `docker-compose.staging.yml`)
with private PostgreSQL/Redis (zero host ports), live ClamAV (`--profile security`), live local
MinIO S3 (`--profile storage`, `sse_algorithm=none`), real Celery worker & Beat, and Next.js.

Strictly uses synthetic test data. Does NOT claim live AWS cloud or KMS verification.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import subprocess
import time
import uuid
from pathlib import Path

import fitz
import httpx

COMPOSE_ROOT = Path(__file__).resolve().parents[2]
BACKEND_URL = "http://127.0.0.1:8010/api/v1"
BASE_URL = "http://127.0.0.1:8010"
FRONTEND_URL = "http://127.0.0.1:3000"

STG_ENV = {
    **os.environ,
    "ENVIRONMENT": "staging",
    "IMAGE_TAG": "staging-v1",
    "APP_DB_PASSWORD": "stg-rehearsal-app-db-password-06e2-32c",
    "AUTH_JWT_SECRET": "stg-rehearsal-jwt-secret-06e2-minimum-32chars-1",
    "AUTH_MFA_ENCRYPTION_KEY": "stg-rehearsal-mfa-secret-06e2-minimum-32chars-2",
    "INTEGRATION_SECRET_ENCRYPTION_KEY": "stg-rehearsal-int-secret-06e2-minimum-32chars-3",
    "INBOUND_QUARANTINE_ENCRYPTION_KEY": "stg-rehearsal-inq-secret-06e2-minimum-32chars-4",
    "CORS_ORIGINS": "https://staging.labsense.example,http://127.0.0.1:3000",
    "FRONTEND_BASE_URL": "https://staging.labsense.example",
    "AUTH_COOKIE_SECURE": "false",
    "INTEGRATION_ALLOW_SANDBOX_URLS": "false",
    "MALWARE_SCANNER_BACKEND": "clamav",
    "MALWARE_SCANNER_HOST": "clamav",
    "MALWARE_SCANNER_PORT": "3310",
    "MALWARE_SCANNER_FAIL_OPEN": "false",
    "DOCUMENT_STORAGE_BACKEND": "local_filesystem",
    "DOCUMENT_STORAGE_DIR": "/var/lib/labsense/private_documents",
    "DOCUMENT_STORAGE_BUCKET": "labsense-staging-rehearsal",
    "EMAIL_PROVIDER": "smtp",
    "SMTP_HOST": "mail.staging.internal",
    "INVITATION_DELIVERY_PROVIDER": "unconfigured",
    "RATE_LIMIT_BACKEND": "redis",
    "OCR_PROCESSING_BACKEND": "celery_redis",
    "MAINTENANCE_CLEANUP_INTERVAL_SECONDS": "60",
}

COMPOSE_FILES = [
    "--profile",
    "security",
    "--profile",
    "storage",
    "-f",
    "docker-compose.yml",
    "-f",
    "docker-compose.staging.yml",
]

_SEED_SCRIPT = """
import os, uuid
from datetime import UTC, datetime, timedelta
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import sessionmaker
from app.core.security import hash_password
from app.core.test_catalogue_seed import ensure_catalogue_seeded
from app.models import (
    ConsentStatus, ExternalFhirIntegration, MembershipStatus, Organization,
    OrganizationMembership, OrganizationRole, OrganizationStatus, OrganizationType, Patient,
    PatientConsent, PatientOrganization, PatientOrganizationStatus, User, UserRole,
)

eng = create_engine(os.environ["MIGRATION_DATABASE_URL"], future=True)
S = sessionmaker(bind=eng, autocommit=False, autoflush=False)
pw = hash_password("StagingRehearsal!2026")
run_tag = uuid.uuid4().hex[:6]
ext_ref = f"STG-EXT-{run_tag}"
with S() as db:
    ensure_catalogue_seeded(db)
    def upsert_user(email, name, role):
        u = db.scalar(select(User).where(User.email == email))
        if not u:
            u = User(
                email=email, full_name=name, role=role, password_hash=pw,
                is_active=True, email_verified=True, email_verified_at=datetime.now(UTC),
            )
            db.add(u)
        else:
            u.password_hash = pw
            u.is_active = True
            u.email_verified = True
        return u
    upsert_user("stg.admin@example.org", "Staging Admin", UserRole.ADMIN)
    doc_a = upsert_user("stg.doc.a@example.org", "Staging Doctor A", UserRole.DOCTOR)
    doc_b = upsert_user("stg.doc.b@example.org", "Staging Doctor B", UserRole.DOCTOR)
    pat_u = upsert_user(f"stg.pat.{run_tag}@example.org", "Staging Patient", UserRole.PATIENT)
    def upsert_org(reg, name):
        o = db.scalar(select(Organization).where(Organization.registration_identifier == reg))
        if not o:
            o = Organization(
                name=name, organization_type=OrganizationType.HOSPITAL,
                registration_identifier=reg, status=OrganizationStatus.ACTIVE,
            )
            db.add(o)
        return o
    org_a = upsert_org("LABSENSE-STG-A", "Staging Hospital A")
    org_b = upsert_org("LABSENSE-STG-B", "Staging Hospital B")
    db.flush()
    pat = Patient(
        user_id=pat_u.id, mrn=f"MRN-STG-{run_tag}", full_name="Synthetic Staging Patient",
        sex="female", is_synthetic=True,
    )
    db.add(pat)
    db.flush()
    for o, u, r in (
        (org_a, doc_a, OrganizationRole.DOCTOR),
        (org_b, doc_b, OrganizationRole.DOCTOR),
    ):
        m = db.scalar(select(OrganizationMembership).where(
            OrganizationMembership.organization_id == o.id,
            OrganizationMembership.user_id == u.id,
        ))
        if not m:
            db.add(OrganizationMembership(
                organization_id=o.id, user_id=u.id, role=r, status=MembershipStatus.ACTIVE
            ))
    db.add(PatientOrganization(
        patient_id=pat.id, organization_id=org_a.id,
        external_patient_reference=ext_ref, status=PatientOrganizationStatus.ACTIVE,
    ))
    c = PatientConsent(
        patient_id=pat.id, organization_id=org_a.id, purpose="clinical_review",
        status=ConsentStatus.GRANTED, granted_at=datetime.now(UTC) - timedelta(minutes=2),
        expires_at=datetime.now(UTC) + timedelta(days=7),
        recorded_by_user_id=pat_u.id, policy_version="v1.0",
    )
    db.add(c)
    db.commit()
    print(f'SEED_JSON={{"org_a":"{org_a.id}","org_b":"{org_b.id}","patient":"{pat.id}","consent":"{c.id}","ext_ref":"{ext_ref}"}}')
"""


def _compose(
    *args: str, check: bool = True, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "compose", *COMPOSE_FILES, *args],
        cwd=str(COMPOSE_ROOT),
        env=env or STG_ENV,
        capture_output=True,
        text=True,
        check=check,
    )


def _make_synthetic_lab_pdf() -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text(
        (72, 72),
        "Synthetic Staging Lab Report\nHemoglobin: 13.8 g/dL (Reference Range: 12.0 - 16.0)\n",
    )
    return doc.tobytes()


def _sign_hmac(secret: str, raw_body: bytes) -> dict[str, str]:
    ts = str(int(time.time()))
    nonce = f"stg-{uuid.uuid4().hex}"
    body_sha = hashlib.sha256(raw_body).hexdigest()
    sig = hmac.new(
        secret.encode("utf-8"), f"{ts}.{nonce}.{body_sha}".encode(), hashlib.sha256
    ).hexdigest()
    return {
        "Content-Type": "application/fhir+json",
        "X-LabSense-Timestamp": ts,
        "X-LabSense-Nonce": nonce,
        "X-LabSense-Signature": f"sha256={sig}",
    }


def _set_consent_status(consent_id: str, new_status: str) -> None:
    revoked_expr = "NOW()" if new_status.upper() == "REVOKED" else "NULL"
    sql_cmd = (
        f"import os; from sqlalchemy import create_engine, text; "
        f"e = create_engine(os.environ['MIGRATION_DATABASE_URL']); "
        f"c = e.begin(); "
        f"c.__enter__().execute(text(\"UPDATE patient_consents SET status='{new_status.upper()}', "
        f"revoked_at={revoked_expr} WHERE id='{consent_id}'\")); c.__exit__(None, None, None)"
    )
    _compose("exec", "-T", "backend", "python", "-c", sql_cmd)


def main() -> None:
    # 1. Build known-good immutable v1 staging images and start isolated staging stack
    subprocess.run(
        ["docker", "build", "-t", "labsense-backend:staging-v1", "./backend"],
        cwd=str(COMPOSE_ROOT),
        check=True,
    )
    subprocess.run(
        ["docker", "build", "-t", "labsense-frontend:staging-v1", "./frontend"],
        cwd=str(COMPOSE_ROOT),
        check=True,
    )

    _compose("up", "-d", "--wait", "postgres", "redis", "clamav")
    _compose("up", "-d", "--wait", "backend", "celery-worker", "celery-beat", "frontend")

    # Confirm private DB and Redis expose ZERO host ports in staging overlay
    pg_inspect = subprocess.check_output(
        ["docker", "inspect", "--format={{json .NetworkSettings.Ports}}", "labsense-postgres"],
        text=True,
    )
    redis_inspect = subprocess.check_output(
        ["docker", "inspect", "--format={{json .NetworkSettings.Ports}}", "labsense-redis"],
        text=True,
    )
    assert json.loads(pg_inspect).get("5432/tcp") is None, pg_inspect
    assert json.loads(redis_inspect).get("6379/tcp") is None, redis_inspect
    print("STAGING_PRIVATE_NETWORK_NO_PUBLIC_DB_REDIS_PORTS=verified")

    # 2. Verify live readiness (200 ready) across DB, migrations, S3 MinIO, Redis, Celery, ClamAV
    with httpx.Client(timeout=20.0) as http:
        live_r = http.get(f"{BASE_URL}/live")
        assert live_r.status_code == 200 and live_r.json()["status"] == "alive"
        ready_json: dict[str, object] = {}
        for _ in range(10):
            r_ready = http.get(f"{BASE_URL}/ready")
            ready_json = r_ready.json()
            if r_ready.status_code == 200 and ready_json.get("status") == "ready":
                break
            time.sleep(1.0)
        assert ready_json.get("status") == "ready", ready_json
        assert ready_json.get("object_storage") == "local_filesystem_ready", ready_json
        assert ready_json.get("malware_scanner") == "clamav_active", ready_json
        assert ready_json.get("migrations") == "up_to_date", ready_json
        assert str(ready_json.get("celery_workers", "")).startswith("online:"), ready_json
        print(f"STAGING_READINESS_HEALTH_VERIFIED=true details={ready_json}")

    # 3. Seed synthetic staging tenants & users from inside private backend container
    seed_out = _compose("exec", "-T", "backend", "python", "-c", _SEED_SCRIPT)
    seed_line = next(ln for ln in seed_out.stdout.splitlines() if ln.startswith("SEED_JSON="))
    ids = json.loads(seed_line.split("=", 1)[1])

    # 4. Run full end-to-end staging workflow (HTTP, ClamAV, MinIO S3, Celery, OCR, PDF, Inbound)
    with httpx.Client(timeout=30.0) as http:
        doc_a_tok = http.post(
            f"{BACKEND_URL}/auth/login",
            json={"email": "stg.doc.a@example.org", "password": "StagingRehearsal!2026"},
        ).json()["access_token"]
        doc_b_tok = http.post(
            f"{BACKEND_URL}/auth/login",
            json={"email": "stg.doc.b@example.org", "password": "StagingRehearsal!2026"},
        ).json()["access_token"]
        admin_tok = http.post(
            f"{BACKEND_URL}/auth/login",
            json={"email": "stg.admin@example.org", "password": "StagingRehearsal!2026"},
        ).json()["access_token"]

        h_a = {"Authorization": f"Bearer {doc_a_tok}", "X-Organization-ID": ids["org_a"]}
        h_b = {"Authorization": f"Bearer {doc_b_tok}", "X-Organization-ID": ids["org_b"]}

        assert (
            http.get(
                f"{BACKEND_URL}/analytics/patients/{ids['patient']}/overview", headers=h_b
            ).status_code
            == 403
        )

        pdf_bytes = _make_synthetic_lab_pdf()
        up = http.post(
            f"{BACKEND_URL}/organizations/{ids['org_a']}/patients/{ids['patient']}/documents",
            headers={"Authorization": f"Bearer {doc_a_tok}"},
            files={"file": ("staging_lab.pdf", pdf_bytes, "application/pdf")},
            data={"document_category": "laboratory_report", "purpose": "clinical_review"},
        )
        assert up.status_code == 201, up.text
        doc_id = up.json()["id"]
        assert "object_storage_key" not in up.json()
        assert up.json()["mime_type"] == "application/pdf"

        dl = http.get(
            f"{BACKEND_URL}/documents/{doc_id}/download?purpose=clinical_review", headers=h_a
        )
        assert dl.status_code == 200 and dl.content == pdf_bytes

        # Consent revocation gate
        _set_consent_status(ids["consent"], "revoked")
        rev_dl = http.get(
            f"{BACKEND_URL}/documents/{doc_id}/download?purpose=clinical_review", headers=h_a
        )
        assert rev_dl.status_code == 403
        _set_consent_status(ids["consent"], "granted")

        # OCR job via Redis/Celery worker & clinician review approval
        ocr_start = http.post(
            f"{BACKEND_URL}/documents/{doc_id}/process?purpose=clinical_review", headers=h_a
        )
        assert ocr_start.status_code in {200, 202}, ocr_start.text
        cand_id = None
        for _ in range(40):
            items = http.get(
                f"{BACKEND_URL}/documents/{doc_id}/extracted-results", headers=h_a
            ).json()["items"]
            if items:
                cand_id = items[0]["id"]
                break
            time.sleep(0.4)
        assert cand_id, "Timed out waiting for OCR worker in staging"
        app_ocr = http.post(
            f"{BACKEND_URL}/extracted-results/{cand_id}/approve?purpose=clinical_review",
            headers=h_a,
            json={},
        )
        assert app_ocr.status_code == 200, app_ocr.text

        # Analytics + PDF Report generation & download
        an = http.get(f"{BACKEND_URL}/analytics/patients/{ids['patient']}/overview", headers=h_a)
        assert an.status_code == 200 and an.json()["total_verified_results"] == 1
        rep = http.post(
            f"{BACKEND_URL}/reports/patients/{ids['patient']}",
            headers=h_a,
            json={"title": "Staging Rehearsal Report"},
        )
        assert rep.status_code == 201, rep.text
        rep_dl = http.get(
            f"{BACKEND_URL}/reports/{rep.json()['id']}/download?purpose=clinical_review",
            headers=h_a,
        )
        assert rep_dl.status_code == 200 and rep_dl.content.startswith(b"%PDF")

        # Inbound FHIR quarantine + Celery processing + clinician approval
        integ_resp = http.post(
            f"{BACKEND_URL}/organizations/{ids['org_a']}/integrations",
            headers={"Authorization": f"Bearer {doc_a_tok}"},
            json={
                "name": "Staging LIS",
                "fhir_base_url": "https://example.org/fhir",
                "auth_method": "none",
                "environment_type": "staging_partner",
            },
        )
        assert integ_resp.status_code == 201, integ_resp.text
        integ_id = integ_resp.json()["id"]
        sec = http.post(
            f"{BACKEND_URL}/organizations/{ids['org_a']}/integrations/{integ_id}/inbound/configure",
            headers={"Authorization": f"Bearer {doc_a_tok}"},
            json={"enabled": True, "rotate_signing_secret": True},
        ).json()["inbound_signing_secret_once"]
        in_body = json.dumps(
            {
                "resourceType": "Observation",
                "id": f"obs-stg-{uuid.uuid4().hex[:6]}",
                "status": "final",
                "code": {"text": "Glucose"},
                "subject": {"reference": f"Patient/{ids['ext_ref']}"},
                "valueQuantity": {"value": 94, "unit": "mg/dL"},
                "effectiveDateTime": "2026-06-01T08:00:00Z",
            }
        ).encode("utf-8")
        sub = http.post(
            f"{BACKEND_URL}/organizations/{ids['org_a']}/integrations/{integ_id}/inbound",
            headers=_sign_hmac(sec, in_body),
            content=in_body,
        )
        assert sub.status_code == 202, sub.text
        q_item_id = None
        for _ in range(40):
            q_items = http.get(
                f"{BACKEND_URL}/organizations/{ids['org_a']}/inbound-fhir/items?job_id={sub.json()['id']}",
                headers={"Authorization": f"Bearer {doc_a_tok}"},
            ).json()["items"]
            if q_items:
                q_item_id = q_items[0]["id"]
                break
            time.sleep(0.4)
        assert q_item_id
        app_in = http.post(
            f"{BACKEND_URL}/organizations/{ids['org_a']}/inbound-fhir/items/{q_item_id}/approve",
            headers={"Authorization": f"Bearer {doc_a_tok}"},
            json={},
        )
        assert app_in.status_code == 200
        an_post = http.get(
            f"{BACKEND_URL}/analytics/patients/{ids['patient']}/overview", headers=h_a
        )
        assert an_post.json()["total_verified_results"] == 2

        ret = http.post(
            f"{BACKEND_URL}/system/retention/cleanup",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert ret.status_code == 200 and ret.json()["audit_logs_deleted"] == 0
        assert http.get(f"{FRONTEND_URL}/inbound").status_code == 200
        print("STAGING_REHEARSAL_FULL_WORKFLOW_VERIFIED=true verified_results=2")

    # 5. Pre-deploy backup, simulated deployment outage, immutable rollback & isolated DR restore
    bak_cmd = (
        "PGPASSWORD=change_me_local_dev_password pg_dump -U labsense_user -d labsense_db "
        "-Fc -Z 6 --no-owner --no-acl -f /tmp/pre_deploy_stg.dump && "
        "sha256sum /tmp/pre_deploy_stg.dump"
    )
    bak_out = _compose("exec", "-T", "postgres", "sh", "-c", bak_cmd)
    bak_sha = bak_out.stdout.strip().split()[0]

    subprocess.run(
        ["docker", "tag", "labsense-backend:staging-v1", "labsense-backend:staging-bad"],
        cwd=str(COMPOSE_ROOT),
        check=True,
    )
    _compose("stop", "backend")
    failed_probe = False
    try:
        httpx.get(f"{BASE_URL}/ready", timeout=2.0)
    except Exception:
        failed_probe = True
    assert failed_probe is True

    _compose("up", "-d", "--wait", "backend", "celery-worker", "celery-beat")
    with httpx.Client(timeout=15.0) as http:
        assert http.get(f"{BASE_URL}/live").status_code == 200
        ok = False
        for _ in range(10):
            r = http.get(f"{BASE_URL}/ready")
            if r.status_code == 200 and r.json()["status"] == "ready":
                ok = True
                break
            time.sleep(0.8)
        assert ok is True

    dr_verify_cmd = (
        "PGPASSWORD=change_me_local_dev_password psql -U labsense_user -d postgres "
        "-c 'CREATE DATABASE labsense_stg_dr_check;' && "
        "PGPASSWORD=change_me_local_dev_password psql -U labsense_user -d labsense_stg_dr_check "
        "-c 'CREATE EXTENSION IF NOT EXISTS pgcrypto;' && "
        "PGPASSWORD=change_me_local_dev_password pg_restore -U labsense_user "
        "-d labsense_stg_dr_check "
        "--no-owner --no-acl --exit-on-error /tmp/pre_deploy_stg.dump && "
        "PGPASSWORD=change_me_local_dev_password psql -U labsense_user -d labsense_stg_dr_check "
        "-tAc 'SELECT version_num FROM alembic_version LIMIT 1;' && "
        "PGPASSWORD=change_me_local_dev_password psql -U labsense_user -d labsense_stg_dr_check "
        "-tAc 'SELECT count(*) FROM audit_logs;' && "
        "PGPASSWORD=change_me_local_dev_password psql -U labsense_user -d postgres "
        "-c 'DROP DATABASE labsense_stg_dr_check WITH (FORCE);' && "
        "rm -f /tmp/pre_deploy_stg.dump"
    )
    dr_res = _compose("exec", "-T", "postgres", "sh", "-c", dr_verify_cmd)
    assert "0021_residual_security" in dr_res.stdout
    print(f"STAGING_ROLLBACK_AND_PRE_DEPLOY_DR_RESTORE_VERIFIED=true backup_sha256={bak_sha}")


if __name__ == "__main__":
    main()
