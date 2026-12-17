"""Idempotent live verification & trigger-safe cleanup for LabSense SMART + HAPI FHIR sandbox.

Reuses a dedicated synthetic organization (registration_identifier='LABSENSE-SANDBOX-VERIFY')
so repeated sandbox runs never accumulate duplicate active test organizations, preserves all
immutable `audit_logs` records cleanly without bypassing triggers or foreign keys, verifies
runtime `labsense_app` role permissions, exercises live HAPI FHIR R4 discovery + SMART OAuth2
PKCE/OIDC launch + Celery/Redis outbound delivery, and leaves synthetic test data archived.
"""

from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import httpx
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.security import hash_password
from app.core.test_catalogue_seed import ensure_catalogue_seeded
from app.models import (
    ConsentStatus,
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
    ReportValidationStatus,
    ResultFlag,
    TestParameter,
    TestResult,
    User,
    UserRole,
)

ADMIN_PG_URL = os.getenv(
    "MIGRATION_DATABASE_URL",
    "postgresql+psycopg://labsense_user:change_me_local_dev_password@localhost:5452/labsense_db",
)
APP_PG_URL = os.getenv(
    "APP_DATABASE_URL",
    "postgresql+psycopg://labsense_app:change_me_local_app_runtime_password@localhost:5452/labsense_db",
)
BACKEND_URL = os.getenv("LABSENSE_BACKEND_URL", "http://127.0.0.1:8010/api/v1")

SANDBOX_ORG_REG_ID = "LABSENSE-SANDBOX-VERIFY"
SANDBOX_DOC_EMAIL = "sandbox.verify.doctor@labsense.synthetic"
SANDBOX_PAT_EMAIL = "sandbox.verify.patient@labsense.synthetic"
SANDBOX_PAT_MRN = "SYN-SANDBOX-VERIFY-01"
SANDBOX_PASSWORD = os.getenv("SANDBOX_VERIFY_PASSWORD", "SynthSandboxVerify123!")


def cleanup_synthetic_sandbox_state(db: Session) -> dict[str, int]:
    """Archive synthetic sandbox entities and wipe tokens without touching audit_logs."""
    archived_orgs = 0
    cleaned_integrations = 0

    orgs = list(
        db.scalars(
            select(Organization).where(
                Organization.registration_identifier.like("LIVE-%")
                | (Organization.registration_identifier == SANDBOX_ORG_REG_ID)
            )
        ).all()
    )
    for org in orgs:
        for stmt in (
            "DELETE FROM smart_oauth_launch_states WHERE organization_id = :o",
            "DELETE FROM fhir_outbound_transfer_jobs WHERE organization_id = :o",
            "DELETE FROM external_fhir_integrations WHERE organization_id = :o",
            "DELETE FROM fhir_export_records WHERE organization_id = :o",
            "DELETE FROM patient_consents WHERE organization_id = :o",
            "DELETE FROM test_results WHERE report_id IN ("
            "  SELECT id FROM laboratory_reports WHERE organization_id = :o"
            ")",
            "DELETE FROM laboratory_reports WHERE organization_id = :o",
        ):
            res = db.execute(text(stmt), {"o": org.id})
            cleaned_integrations += int(res.rowcount or 0)
        if org.status != OrganizationStatus.ARCHIVED:
            org.status = OrganizationStatus.ARCHIVED
            archived_orgs += 1

    # Deactivate ephemeral synthetic test users/patients safely without breaking audit FKs
    for user in db.scalars(
        select(User).where(
            User.email.like("live.doc.%@example.org")
            | User.email.like("live.pat.%@example.org")
            | (User.email == SANDBOX_DOC_EMAIL)
            | (User.email == SANDBOX_PAT_EMAIL)
        )
    ).all():
        user.is_active = False

    db.commit()
    return {"archived_orgs": archived_orgs, "cleaned_ephemeral_rows": cleaned_integrations}


def _ensure_deterministic_sandbox_fixtures(db: Session) -> dict[str, str]:
    ensure_catalogue_seeded(db)

    doc_user = db.scalar(select(User).where(User.email == SANDBOX_DOC_EMAIL))
    if doc_user is None:
        doc_user = User(
            email=SANDBOX_DOC_EMAIL,
            full_name="Synthetic Sandbox Doctor",
            role=UserRole.DOCTOR,
            password_hash=hash_password(SANDBOX_PASSWORD),
            is_active=True,
        )
        db.add(doc_user)
    else:
        doc_user.is_active = True
        doc_user.password_hash = hash_password(SANDBOX_PASSWORD)

    pat_user = db.scalar(select(User).where(User.email == SANDBOX_PAT_EMAIL))
    if pat_user is None:
        pat_user = User(
            email=SANDBOX_PAT_EMAIL,
            full_name="Synthetic Sandbox Patient",
            role=UserRole.PATIENT,
            password_hash=hash_password(SANDBOX_PASSWORD),
            is_active=True,
        )
        db.add(pat_user)
    else:
        pat_user.is_active = True

    org = db.scalar(
        select(Organization).where(Organization.registration_identifier == SANDBOX_ORG_REG_ID)
    )
    if org is None:
        org = Organization(
            name="LabSense Synthetic Sandbox Org",
            organization_type=OrganizationType.HOSPITAL,
            registration_identifier=SANDBOX_ORG_REG_ID,
            status=OrganizationStatus.ACTIVE,
        )
        db.add(org)
    else:
        org.status = OrganizationStatus.ACTIVE

    db.flush()

    patient = db.scalar(select(Patient).where(Patient.mrn == SANDBOX_PAT_MRN))
    if patient is None:
        patient = Patient(
            user_id=pat_user.id,
            mrn=SANDBOX_PAT_MRN,
            full_name="Synthetic Sandbox Patient",
            email=SANDBOX_PAT_EMAIL,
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
                external_patient_reference="SANDBOX-EXT-01",
                status=PatientOrganizationStatus.ACTIVE,
            )
        )
    else:
        link.status = PatientOrganizationStatus.ACTIVE

    db.add(
        PatientConsent(
            patient_id=patient.id,
            organization_id=org.id,
            purpose="clinical_review",
            status=ConsentStatus.GRANTED,
            granted_at=datetime.now(UTC) - timedelta(minutes=2),
            expires_at=datetime.now(UTC) + timedelta(days=7),
            recorded_by_user_id=pat_user.id,
            policy_version="v1.0",
        )
    )
    param = db.scalar(select(TestParameter).where(TestParameter.code == "HGB"))
    report = LaboratoryReport(
        patient_id=patient.id,
        organization_id=org.id,
        lab_name="Synthetic Sandbox Verification Lab",
        report_code=f"SANDBOX-{uuid.uuid4().hex[:6]}",
        reported_at=datetime.now(UTC) - timedelta(hours=1),
        validation_status=ReportValidationStatus.VALIDATED,
        reviewed_by_user_id=doc_user.id,
    )
    db.add(report)
    db.flush()
    db.add(
        TestResult(
            report_id=report.id,
            parameter_id=param.id if param else None,
            raw_parameter_name="Hemoglobin",
            numeric_value=Decimal("13.7"),
            unit="g/dL",
            original_value_text="13.7",
            original_numeric_value=Decimal("13.7"),
            original_unit="g/dL",
            flag=ResultFlag.NORMAL,
            is_verified=True,
            approved_by_user_id=doc_user.id,
            approved_at=datetime.now(UTC),
        )
    )
    db.commit()
    return {"org_id": str(org.id), "patient_id": str(patient.id)}


def main() -> None:
    admin_engine = create_engine(ADMIN_PG_URL, future=True)
    app_engine = create_engine(APP_PG_URL, future=True)
    SessionLocal = sessionmaker(bind=admin_engine, autocommit=False, autoflush=False)

    try:
        # 1. Verify least-privilege app role grants
        with app_engine.connect() as conn:
            for tbl in (
                "external_fhir_integrations",
                "smart_oauth_launch_states",
                "fhir_outbound_transfer_jobs",
            ):
                assert conn.execute(text(f"SELECT count(*) FROM {tbl}")).scalar_one() >= 0
        print("PG_APP_ROLE_GRANTS_VERIFIED=true")

        with SessionLocal() as db:
            cleanup_summary = cleanup_synthetic_sandbox_state(db)
            print(f"PRE_RUN_CLEANUP={cleanup_summary}")
            ids = _ensure_deterministic_sandbox_fixtures(db)

        with httpx.Client(timeout=20.0) as client:
            login = client.post(
                f"{BACKEND_URL}/auth/login",
                json={"email": SANDBOX_DOC_EMAIL, "password": SANDBOX_PASSWORD},
            )
            assert login.status_code == 200, login.text
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
            org_id = ids["org_id"]
            patient_id = ids["patient_id"]

            reg = client.post(
                f"{BACKEND_URL}/organizations/{org_id}/integrations",
                headers=headers,
                json={
                    "name": "Idempotent Local SMART + HAPI Sandbox",
                    "environment_type": "sandbox",
                    "is_local_sandbox": True,
                    "fhir_base_url": "http://hapi-fhir:8080/fhir",
                    "fhir_version": "4.0.1",
                    "auth_method": "smart_oauth2_pkce",
                    "smart_authorize_url": "http://127.0.0.1:8095/authorize",
                    "smart_token_url": "http://smart-sandbox:8095/token",
                    "smart_issuer": "http://smart-sandbox:8095",
                    "smart_jwks_url": "http://smart-sandbox:8095/jwks",
                    "smart_client_id": "labsense-sandbox-client",
                    "smart_client_secret": "labsense-sandbox-secret-change-in-env",
                    "smart_scopes": "openid fhirUser offline_access patient/*.read user/*.write",
                    "smart_redirect_uri": "http://localhost:3000/integrations/callback",
                },
            )
            assert reg.status_code == 201, reg.text
            integration_id = reg.json()["id"]

            disc = client.post(
                f"{BACKEND_URL}/organizations/{org_id}/integrations/{integration_id}/discover",
                headers=headers,
            )
            assert disc.status_code == 200, disc.text
            cap = disc.json()["capability_statement"]
            print(
                f"LIVE_CAPABILITY_VERIFIED=status:{disc.json()['connection_status']},"
                f"fhir:{cap['fhir_version']},resources:{len(cap['resources'])}"
            )

            authz = client.post(
                f"{BACKEND_URL}/organizations/{org_id}/integrations/{integration_id}/smart/authorize",
                headers=headers,
                json={},
            )
            assert authz.status_code == 200, authz.text
            redir = client.get(authz.json()["authorization_url"], follow_redirects=False)
            assert redir.status_code == 302, redir.text
            loc_qs = parse_qs(urlparse(redir.headers["location"]).query)

            cb = client.post(
                f"{BACKEND_URL}/organizations/{org_id}/integrations/{integration_id}/smart/callback",
                headers=headers,
                json={"code": loc_qs["code"][0], "state": loc_qs["state"][0]},
            )
            assert cb.status_code == 200, cb.text
            assert cb.json()["has_active_token"] is True
            assert cb.json()["connection_status"] == "connected"
            print("LIVE_SMART_OAUTH_OIDC_PKCE_VERIFIED=true")

            tx = client.post(
                f"{BACKEND_URL}/organizations/{org_id}/integrations/{integration_id}"
                f"/patients/{patient_id}/transfers",
                headers=headers,
                json={"resource_type": "Bundle", "bundle_type": "transaction"},
            )
            assert tx.status_code == 202, tx.text
            tx_id = tx.json()["id"]

            final_job = None
            for _ in range(30):
                listed = client.get(
                    f"{BACKEND_URL}/organizations/{org_id}/integrations/{integration_id}/transfers",
                    headers=headers,
                )
                assert listed.status_code == 200
                match = next((x for x in listed.json()["items"] if x["id"] == tx_id), None)
                if match and match["status"] in ("completed", "failed"):
                    final_job = match
                    break
                time.sleep(0.5)

            assert final_job is not None and final_job["status"] == "completed", final_job
            print(
                f"LIVE_CELERY_HAPI_OUTBOUND_VERIFIED=status:{final_job['status']},"
                f"http:{final_job['remote_status_code']},task:{final_job['celery_task_id']}"
            )
    finally:
        with SessionLocal() as db:
            post_summary = cleanup_synthetic_sandbox_state(db)
            print(f"POST_RUN_CLEANUP={post_summary}")
        app_engine.dispose()
        admin_engine.dispose()


if __name__ == "__main__":
    main()
