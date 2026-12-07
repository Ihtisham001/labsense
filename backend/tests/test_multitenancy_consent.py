"""Security regression tests for multi-tenant isolation, consent, and audit integrity."""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.models import (
    AuditLog,
    ConsentStatus,
    MembershipStatus,
    Organization,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
    Patient,
    PatientConsent,
    PatientOrganization,
    PatientOrganizationStatus,
    User,
    UserRole,
)

SYNTHETIC_PASSWORD = "SynthPassword123!"


def _create_user_and_login(
    auth_client: TestClient,
    db_session: Session,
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
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    login_resp = auth_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": SYNTHETIC_PASSWORD},
    )
    assert login_resp.status_code == status.HTTP_200_OK
    return user, login_resp.json()["access_token"]


def _create_synthetic_patient(
    db_session: Session,
    *,
    mrn: str,
    full_name: str,
    user_id: uuid.UUID | None = None,
) -> Patient:
    patient = Patient(
        user_id=user_id,
        mrn=mrn,
        full_name=full_name,
        date_of_birth=date(1991, 4, 12),
        sex="female",
        is_synthetic=True,
    )
    db_session.add(patient)
    db_session.commit()
    db_session.refresh(patient)
    return patient


def _seed_patient_org_link(
    db_session: Session,
    *,
    patient_id: uuid.UUID,
    organization_id: uuid.UUID,
    external_ref: str | None = None,
    link_status: PatientOrganizationStatus = PatientOrganizationStatus.ACTIVE,
) -> PatientOrganization:
    link = PatientOrganization(
        patient_id=patient_id,
        organization_id=organization_id,
        status=link_status,
        external_patient_reference=external_ref,
    )
    db_session.add(link)
    db_session.commit()
    db_session.refresh(link)
    return link


def _create_org(
    auth_client: TestClient,
    admin_token: str,
    *,
    name: str,
    org_type: OrganizationType = OrganizationType.DIAGNOSTIC_LAB,
    reg_id: str | None = None,
) -> dict:
    resp = auth_client.post(
        "/api/v1/organizations",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "name": name,
            "organization_type": org_type.value,
            "registration_identifier": reg_id,
        },
    )
    assert resp.status_code == status.HTTP_201_CREATED
    return resp.json()


def test_organization_creation_rbac_and_privilege_escalation_blocked(
    auth_client: TestClient, db_session: Session
) -> None:
    _admin_a, admin_a_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.admin.a@example.org",
        full_name="Synthetic Admin A",
        role=UserRole.ADMIN,
    )
    _admin_b, admin_b_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.admin.b@example.org",
        full_name="Synthetic Admin B",
        role=UserRole.ADMIN,
    )
    doctor, doctor_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.doctor@example.org",
        full_name="Dr. Synthetic Clinician",
        role=UserRole.DOCTOR,
    )
    patient_user, patient_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.patient@example.org",
        full_name="Synthetic Patient",
        role=UserRole.PATIENT,
    )

    # Non-admin global roles cannot create organizations.
    assert (
        auth_client.post(
            "/api/v1/organizations",
            headers={"Authorization": f"Bearer {patient_token}"},
            json={"name": "Blocked Lab", "organization_type": "diagnostic_lab"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        auth_client.post(
            "/api/v1/organizations",
            headers={"Authorization": f"Bearer {doctor_token}"},
            json={"name": "Blocked Clinic", "organization_type": "clinic"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    org_a = _create_org(auth_client, admin_a_token, name="Alpha Diagnostics Lab", reg_id="LAB-A")
    org_b = _create_org(auth_client, admin_b_token, name="Beta Care Clinic", reg_id="CLINIC-B")

    # Admin A adds doctor to Org A as DOCTOR; Admin B adds doctor to Org B as LABORATORY_STAFF.
    assert (
        auth_client.post(
            f"/api/v1/organizations/{org_a['id']}/members",
            headers={"Authorization": f"Bearer {admin_a_token}"},
            json={"user_id": str(doctor.id), "role": OrganizationRole.DOCTOR.value},
        ).status_code
        == status.HTTP_201_CREATED
    )
    assert (
        auth_client.post(
            f"/api/v1/organizations/{org_b['id']}/members",
            headers={"Authorization": f"Bearer {admin_b_token}"},
            json={"user_id": str(doctor.id), "role": OrganizationRole.LABORATORY_STAFF.value},
        ).status_code
        == status.HTTP_201_CREATED
    )

    # Admin A CANNOT modify memberships in Org B (cross-tenant admin attack).
    cross_admin_mod = auth_client.post(
        f"/api/v1/organizations/{org_b['id']}/members",
        headers={"Authorization": f"Bearer {admin_a_token}"},
        json={"user_id": str(patient_user.id), "role": OrganizationRole.ORG_ADMIN.value},
    )
    assert cross_admin_mod.status_code == status.HTTP_403_FORBIDDEN
    assert cross_admin_mod.json()["error"]["code"] == "organization_access_denied"

    # Doctor CANNOT self-elevate to ORG_ADMIN in Org A.
    self_elevate = auth_client.post(
        f"/api/v1/organizations/{org_a['id']}/members",
        headers={"Authorization": f"Bearer {doctor_token}"},
        json={"user_id": str(doctor.id), "role": OrganizationRole.ORG_ADMIN.value},
    )
    assert self_elevate.status_code == status.HTTP_403_FORBIDDEN
    assert self_elevate.json()["error"]["code"] == "insufficient_organization_role"

    # Doctor sees both organizations with their respective roles; patient sees none.
    doc_orgs = auth_client.get(
        "/api/v1/organizations",
        headers={"Authorization": f"Bearer {doctor_token}"},
    ).json()
    assert {o["id"]: o["membership_role"] for o in doc_orgs} == {
        org_a["id"]: OrganizationRole.DOCTOR.value,
        org_b["id"]: OrganizationRole.LABORATORY_STAFF.value,
    }
    assert (
        auth_client.get(
            "/api/v1/organizations",
            headers={"Authorization": f"Bearer {patient_token}"},
        ).json()
        == []
    )


def test_patient_identity_enforced_for_consent_grant_and_revocation(
    auth_client: TestClient, db_session: Session
) -> None:
    org_admin, org_admin_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.orgadmin@example.org",
        full_name="Org Admin",
        role=UserRole.ADMIN,
    )
    doctor, doctor_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.doc.consent@example.org",
        full_name="Dr. Consent Tester",
        role=UserRole.DOCTOR,
    )
    lab_staff, lab_staff_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.lab.consent@example.org",
        full_name="Lab Staff Tester",
        role=UserRole.LABORATORY_STAFF,
    )
    patient_a_user, patient_a_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.patient.a@example.org",
        full_name="Synthetic Patient A",
        role=UserRole.PATIENT,
    )
    patient_b_user, patient_b_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.patient.b@example.org",
        full_name="Synthetic Patient B",
        role=UserRole.PATIENT,
    )

    patient_a = _create_synthetic_patient(
        db_session,
        mrn="SYNTH-PAT-A",
        full_name="Synthetic Patient A",
        user_id=patient_a_user.id,
    )
    patient_b = _create_synthetic_patient(
        db_session,
        mrn="SYNTH-PAT-B",
        full_name="Synthetic Patient B",
        user_id=patient_b_user.id,
    )

    org = _create_org(auth_client, org_admin_token, name="Strict Consent Clinic")
    auth_client.post(
        f"/api/v1/organizations/{org['id']}/members",
        headers={"Authorization": f"Bearer {org_admin_token}"},
        json={"user_id": str(doctor.id), "role": OrganizationRole.DOCTOR.value},
    )
    auth_client.post(
        f"/api/v1/organizations/{org['id']}/members",
        headers={"Authorization": f"Bearer {org_admin_token}"},
        json={"user_id": str(lab_staff.id), "role": OrganizationRole.LABORATORY_STAFF.value},
    )

    _seed_patient_org_link(
        db_session, patient_id=patient_a.id, organization_id=uuid.UUID(org["id"])
    )
    _seed_patient_org_link(
        db_session, patient_id=patient_b.id, organization_id=uuid.UUID(org["id"])
    )

    # 1. Patient B cannot grant consent for Patient A.
    pat_b_for_a = auth_client.post(
        f"/api/v1/patients/{patient_a.id}/consents",
        headers={"Authorization": f"Bearer {patient_b_token}"},
        json={"organization_id": org["id"], "purpose": "clinical_review"},
    )
    assert pat_b_for_a.status_code == status.HTTP_403_FORBIDDEN
    assert pat_b_for_a.json()["error"]["code"] == "consent_authorization_denied"

    # 2. Doctor cannot manufacture patient consent.
    doc_manufacture = auth_client.post(
        f"/api/v1/patients/{patient_a.id}/consents",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": org["id"]},
        json={"organization_id": org["id"], "purpose": "clinical_review"},
    )
    assert doc_manufacture.status_code == status.HTTP_403_FORBIDDEN
    assert doc_manufacture.json()["error"]["code"] == "consent_authorization_denied"

    # 3. Organization administrator cannot grant consent merely because they administer the org.
    admin_manufacture = auth_client.post(
        f"/api/v1/patients/{patient_a.id}/consents",
        headers={
            "Authorization": f"Bearer {org_admin_token}",
            "X-Organization-ID": org["id"],
        },
        json={"organization_id": org["id"], "purpose": "clinical_review"},
    )
    assert admin_manufacture.status_code == status.HTTP_403_FORBIDDEN

    # 4. Lab staff cannot manufacture consent either.
    lab_manufacture = auth_client.post(
        f"/api/v1/patients/{patient_a.id}/consents",
        headers={
            "Authorization": f"Bearer {lab_staff_token}",
            "X-Organization-ID": org["id"],
        },
        json={"organization_id": org["id"], "purpose": "clinical_review"},
    )
    assert lab_manufacture.status_code == status.HTTP_403_FORBIDDEN

    # 5. Guessed non-existent patient UUID returns identical 403 (no existence disclosure).
    guessed_patient = auth_client.post(
        f"/api/v1/patients/{uuid.uuid4()}/consents",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": org["id"]},
        json={"organization_id": org["id"], "purpose": "clinical_review"},
    )
    assert guessed_patient.status_code == status.HTTP_403_FORBIDDEN
    assert guessed_patient.json()["error"]["code"] == doc_manufacture.json()["error"]["code"]

    # 6. Patient A legitimately grants consent for themselves (audit metadata sanitized).
    grant_a = auth_client.post(
        f"/api/v1/patients/{patient_a.id}/consents",
        headers={"Authorization": f"Bearer {patient_a_token}"},
        json={
            "organization_id": org["id"],
            "purpose": "clinical_review",
            "policy_version": "DPDP-2026-v1",
            "audit_metadata": {"password": "must-be-redacted", "channel": "patient_portal"},
        },
    )
    assert grant_a.status_code == status.HTTP_201_CREATED
    consent_a_id = grant_a.json()["id"]
    assert grant_a.json()["audit_metadata"]["password"] == "[REDACTED]"
    assert grant_a.json()["audit_metadata"]["verification_method"] == (
        "authenticated_patient_session"
    )

    # 7. Doctor, Org Admin, and Patient B CANNOT revoke Patient A's consent.
    for unauth_token in (doctor_token, org_admin_token, patient_b_token):
        unauth_revoke = auth_client.post(
            f"/api/v1/consents/{consent_a_id}/revoke",
            headers={"Authorization": f"Bearer {unauth_token}"},
            json={"revocation_reason": "unauthorized attempt"},
        )
        assert unauth_revoke.status_code == status.HTTP_403_FORBIDDEN
        assert unauth_revoke.json()["error"]["code"] == "consent_authorization_denied"

    # 8. Guessed non-existent consent UUID returns identical 403 (no 404 existence leak).
    guessed_revoke = auth_client.post(
        f"/api/v1/consents/{uuid.uuid4()}/revoke",
        headers={"Authorization": f"Bearer {doctor_token}"},
        json={},
    )
    assert guessed_revoke.status_code == status.HTTP_403_FORBIDDEN
    assert guessed_revoke.json()["error"]["code"] == "consent_authorization_denied"

    # 9. Doctor can read Patient A's summary while consent is active, then Patient A revokes.
    ok_read = auth_client.get(
        f"/api/v1/organizations/{org['id']}/patients/{patient_a.id}/authorized-summary",
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert ok_read.status_code == status.HTTP_200_OK

    own_revoke = auth_client.post(
        f"/api/v1/consents/{consent_a_id}/revoke",
        headers={"Authorization": f"Bearer {patient_a_token}"},
        json={"revocation_reason": "Patient A revoked"},
    )
    assert own_revoke.status_code == status.HTTP_200_OK
    assert own_revoke.json()["status"] == ConsentStatus.REVOKED.value

    blocked_after_revoke = auth_client.get(
        f"/api/v1/organizations/{org['id']}/patients/{patient_a.id}/authorized-summary",
        headers={"Authorization": f"Bearer {doctor_token}"},
    )
    assert blocked_after_revoke.status_code == status.HTTP_403_FORBIDDEN
    assert blocked_after_revoke.json()["error"]["code"] == "consent_required"
    assert "consent.revoked" in set(db_session.scalars(select(AuditLog.action)).all())
    _ = org_admin


def test_patient_association_fails_closed_for_arbitrary_uuids(
    auth_client: TestClient, db_session: Session
) -> None:
    _admin, admin_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.link.admin@example.org",
        full_name="Link Admin",
        role=UserRole.ADMIN,
    )
    doc_b, doc_b_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.link.docb@example.org",
        full_name="Link Doctor B",
        role=UserRole.DOCTOR,
    )
    _pat_user, pat_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.link.pat@example.org",
        full_name="Link Patient",
        role=UserRole.PATIENT,
    )

    org_a = _create_org(auth_client, admin_token, name="Org A")
    org_b = _create_org(auth_client, admin_token, name="Org B")
    auth_client.post(
        f"/api/v1/organizations/{org_b['id']}/members",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"user_id": str(doc_b.id), "role": OrganizationRole.DOCTOR.value},
    )

    patient = _create_synthetic_patient(
        db_session, mrn="SYNTH-LINK-01", full_name="Synthetic Linked Patient"
    )
    _seed_patient_org_link(
        db_session,
        patient_id=patient.id,
        organization_id=uuid.UUID(org_a["id"]),
        external_ref="ORG-A-100",
    )

    # Unauthorized non-member cannot link patients.
    unauth_link = auth_client.post(
        f"/api/v1/organizations/{org_a['id']}/patients",
        headers={"Authorization": f"Bearer {pat_token}"},
        json={"patient_id": str(patient.id)},
    )
    assert unauth_link.status_code == status.HTTP_403_FORBIDDEN

    # Authorized Org B doctor cannot link Org A's patient (or raw UUID) without onboarding.
    cross_link = auth_client.post(
        f"/api/v1/organizations/{org_b['id']}/patients",
        headers={"Authorization": f"Bearer {doc_b_token}"},
        json={"patient_id": str(patient.id), "external_patient_reference": "HIJACK-B"},
    )
    assert cross_link.status_code == status.HTTP_403_FORBIDDEN
    assert cross_link.json()["error"]["code"] == "patient_identity_verification_required"

    # Same error for non-existent UUID (no patient UUID existence disclosure).
    guessed_link = auth_client.post(
        f"/api/v1/organizations/{org_b['id']}/patients",
        headers={"Authorization": f"Bearer {doc_b_token}"},
        json={"patient_id": str(uuid.uuid4())},
    )
    assert guessed_link.status_code == status.HTTP_403_FORBIDDEN
    assert guessed_link.json()["error"]["code"] == "patient_identity_verification_required"
    assert "authz.patient_link_denied" in set(db_session.scalars(select(AuditLog.action)).all())


def test_cross_tenant_isolation_expired_consent_suspended_states_and_audit_trail(
    auth_client: TestClient, db_session: Session
) -> None:
    _admin, admin_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.iso.admin@example.org",
        full_name="Isolation Admin",
        role=UserRole.ADMIN,
    )
    doc_a, doc_a_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.iso.doca@example.org",
        full_name="Doctor A",
        role=UserRole.DOCTOR,
    )
    doc_b, doc_b_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.iso.docb@example.org",
        full_name="Doctor B",
        role=UserRole.DOCTOR,
    )
    viewer_a, viewer_a_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.iso.viewera@example.org",
        full_name="Viewer A",
        role=UserRole.LABORATORY_STAFF,
    )
    pat_user, pat_token = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.iso.pat@example.org",
        full_name="Isolation Patient",
        role=UserRole.PATIENT,
    )

    org_a = _create_org(auth_client, admin_token, name="Isolation Lab A")
    org_b = _create_org(auth_client, admin_token, name="Isolation Hospital B")

    auth_client.post(
        f"/api/v1/organizations/{org_a['id']}/members",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"user_id": str(doc_a.id), "role": OrganizationRole.DOCTOR.value},
    )
    auth_client.post(
        f"/api/v1/organizations/{org_a['id']}/members",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"user_id": str(viewer_a.id), "role": OrganizationRole.VIEWER.value},
    )
    auth_client.post(
        f"/api/v1/organizations/{org_b['id']}/members",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"user_id": str(doc_b.id), "role": OrganizationRole.DOCTOR.value},
    )

    patient = _create_synthetic_patient(
        db_session,
        mrn="SYNTH-ISO-01",
        full_name="Synthetic Isolation Patient",
        user_id=pat_user.id,
    )
    _seed_patient_org_link(
        db_session,
        patient_id=patient.id,
        organization_id=uuid.UUID(org_a["id"]),
        external_ref="ISO-A-001",
    )
    _seed_patient_org_link(
        db_session,
        patient_id=patient.id,
        organization_id=uuid.UUID(org_b["id"]),
        external_ref="ISO-B-002",
    )

    # Patient grants consent ONLY to Org A with a 10-minute TTL.
    grant_a = auth_client.post(
        f"/api/v1/patients/{patient.id}/consents",
        headers={"Authorization": f"Bearer {pat_token}"},
        json={
            "organization_id": org_a["id"],
            "purpose": "clinical_review",
            "expires_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
        },
    )
    assert grant_a.status_code == status.HTTP_201_CREATED
    consent_a_id = uuid.UUID(grant_a.json()["id"])

    # Org A doctor reads summary and sees ONLY Org A external reference.
    ok_a = auth_client.get(
        f"/api/v1/organizations/{org_a['id']}/patients/{patient.id}/authorized-summary",
        headers={"Authorization": f"Bearer {doc_a_token}"},
    )
    assert ok_a.status_code == status.HTTP_200_OK
    assert ok_a.json()["external_patient_reference"] == "ISO-A-001"
    assert "ISO-B-002" not in ok_a.text

    # Org A VIEWER cannot read summary or list consents.
    assert (
        auth_client.get(
            f"/api/v1/organizations/{org_a['id']}/patients/{patient.id}/authorized-summary",
            headers={"Authorization": f"Bearer {viewer_a_token}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        auth_client.get(
            f"/api/v1/patients/{patient.id}/consents",
            headers={"Authorization": f"Bearer {viewer_a_token}", "X-Organization-ID": org_a["id"]},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    # Org B doctor cannot read Org A's patient summary or Org A's consents.
    assert (
        auth_client.get(
            f"/api/v1/organizations/{org_a['id']}/patients/{patient.id}/authorized-summary",
            headers={"Authorization": f"Bearer {doc_b_token}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        auth_client.get(
            f"/api/v1/patients/{patient.id}/consents",
            headers={"Authorization": f"Bearer {doc_b_token}", "X-Organization-ID": org_b["id"]},
        ).json()
        == []
    )
    assert (
        auth_client.get(
            f"/api/v1/patients/{uuid.uuid4()}/consents",
            headers={"Authorization": f"Bearer {doc_b_token}", "X-Organization-ID": org_b["id"]},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    # Expired consent denies access and transitions to EXPIRED.
    stored_consent = db_session.get(PatientConsent, consent_a_id)
    assert stored_consent is not None
    stored_consent.expires_at = datetime.now(UTC) - timedelta(seconds=5)
    db_session.commit()

    expired_read = auth_client.get(
        f"/api/v1/organizations/{org_a['id']}/patients/{patient.id}/authorized-summary",
        headers={"Authorization": f"Bearer {doc_a_token}"},
    )
    assert expired_read.status_code == status.HTTP_403_FORBIDDEN
    assert expired_read.json()["error"]["code"] == "consent_required"
    db_session.expire_all()
    assert db_session.get(PatientConsent, consent_a_id).status == ConsentStatus.EXPIRED  # type: ignore[union-attr]

    # Suspended membership denies access; suspended organization denies access.
    auth_client.post(
        f"/api/v1/organizations/{org_a['id']}/members",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={
            "user_id": str(doc_a.id),
            "role": OrganizationRole.DOCTOR.value,
            "status": MembershipStatus.SUSPENDED.value,
        },
    )
    assert (
        auth_client.get(
            f"/api/v1/organizations/{org_a['id']}",
            headers={"Authorization": f"Bearer {doc_a_token}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    db_org_b = db_session.get(Organization, uuid.UUID(org_b["id"]))
    assert db_org_b is not None
    db_org_b.status = OrganizationStatus.SUSPENDED
    db_session.commit()
    assert (
        auth_client.get(
            f"/api/v1/organizations/{org_b['id']}",
            headers={"Authorization": f"Bearer {doc_b_token}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    # Audit trail records all required successful & denied actions.
    actions = set(db_session.scalars(select(AuditLog.action)).all())
    assert {
        "organization.created",
        "organization.membership_changed",
        "consent.granted",
        "consent.expired",
        "patient.clinical_access",
        "authz.tenant_access_denied",
        "authz.org_role_denied",
        "authz.consent_access_denied",
        "authz.patient_access_denied",
    }.issubset(actions)


def test_registration_does_not_auto_grant_consent(
    auth_client: TestClient, db_session: Session
) -> None:
    resp = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "synth.no.autoconsent@example.org",
            "full_name": "No Auto Consent",
            "password": SYNTHETIC_PASSWORD,
        },
    )
    assert resp.status_code == status.HTTP_201_CREATED
    assert db_session.scalars(select(PatientConsent)).all() == []


def test_audit_log_records_are_immutable_in_orm(db_session: Session) -> None:
    entry = AuditLog(
        actor_role="system",
        action="test.immutable",
        resource_type="audit_log",
        outcome="success",
    )
    db_session.add(entry)
    db_session.commit()

    entry.outcome = "tampered"
    with pytest.raises(RuntimeError, match="immutable"):
        db_session.flush()
    db_session.rollback()

    persisted = db_session.scalar(select(AuditLog).where(AuditLog.action == "test.immutable"))
    assert persisted is not None
    db_session.delete(persisted)
    with pytest.raises(RuntimeError, match="immutable"):
        db_session.flush()
    db_session.rollback()
