"""Tests for patient onboarding, profile management, and channel-verified invitations."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_app_settings
from app.core.config import Settings
from app.core.delivery import get_local_dev_mailbox
from app.core.security import hash_password
from app.models import (
    AuditLog,
    InvitationChannel,
    InvitationStatus,
    OrganizationRole,
    Patient,
    PatientConsent,
    PatientInvitation,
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

    resp = auth_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": SYNTHETIC_PASSWORD},
    )
    assert resp.status_code == status.HTTP_200_OK
    return user, resp.json()["access_token"]


def test_patient_registration_creates_single_profile_and_login_does_not_duplicate(
    auth_client: TestClient, db_session: Session
) -> None:
    reg = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "synth.onboard@example.org",
            "full_name": "Synthetic Onboarding Patient",
            "password": SYNTHETIC_PASSWORD,
            "phone_number": "+91 98000-00101",
        },
    )
    assert reg.status_code == status.HTTP_201_CREATED
    reg_data = reg.json()
    assert reg_data["user"]["role"] == UserRole.PATIENT.value

    profiles = db_session.scalars(select(Patient)).all()
    assert len(profiles) == 1
    assert profiles[0].email == "synth.onboard@example.org"
    assert profiles[0].phone_number == "+919800000101"

    # Subsequent login must never create duplicate patient profiles.
    login_resp = auth_client.post(
        "/api/v1/auth/login",
        json={"email": "synth.onboard@example.org", "password": SYNTHETIC_PASSWORD},
    )
    assert login_resp.status_code == status.HTTP_200_OK
    assert len(db_session.scalars(select(Patient)).all()) == 1

    # Invalid phone number rejected cleanly.
    bad_phone = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "synth.badphone@example.org",
            "full_name": "Bad Phone",
            "password": SYNTHETIC_PASSWORD,
            "phone_number": "123",
        },
    )
    assert bad_phone.status_code == 422


def test_patient_self_profile_retrieval_update_and_unauthorized_access_blocked(
    auth_client: TestClient, db_session: Session
) -> None:
    reg_a = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "synth.me.a@example.org",
            "full_name": "Patient Self A",
            "password": SYNTHETIC_PASSWORD,
        },
    ).json()
    reg_b = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "synth.me.b@example.org",
            "full_name": "Patient Self B",
            "password": SYNTHETIC_PASSWORD,
        },
    ).json()
    tok_a = reg_a["access_token"]
    tok_b = reg_b["access_token"]

    me_a = auth_client.get("/api/v1/patients/me", headers={"Authorization": f"Bearer {tok_a}"})
    assert me_a.status_code == status.HTTP_200_OK
    patient_a_id = me_a.json()["id"]

    # Update own profile fields.
    upd = auth_client.put(
        "/api/v1/patients/me",
        headers={"Authorization": f"Bearer {tok_a}"},
        json={
            "full_name": "Patient Self A Updated",
            "date_of_birth": "1992-05-10",
            "gender": "Female",
            "phone_number": "+919800000222",
            "blood_group": "o+",
            "address": "10 Synthetic Wellness Way",
            "city": "Bengaluru",
            "state": "Karnataka",
            "postal_code": "560001",
            "country": "India",
            "emergency_contact_name": "Synthetic Contact",
            "emergency_contact_phone": "+919800000223",
        },
    )
    assert upd.status_code == status.HTTP_200_OK
    assert upd.json()["blood_group"] == "O+"
    assert upd.json()["city"] == "Bengaluru"

    # Patient A can read own profile via /patients/{id}; Patient B gets uniform 403.
    own_by_id = auth_client.get(
        f"/api/v1/patients/{patient_a_id}",
        headers={"Authorization": f"Bearer {tok_a}"},
    )
    assert own_by_id.status_code == status.HTTP_200_OK

    other_by_id = auth_client.get(
        f"/api/v1/patients/{patient_a_id}",
        headers={"Authorization": f"Bearer {tok_b}"},
    )
    assert other_by_id.status_code == status.HTTP_403_FORBIDDEN

    guessed_by_id = auth_client.get(
        f"/api/v1/patients/{uuid.uuid4()}",
        headers={"Authorization": f"Bearer {tok_b}"},
    )
    assert guessed_by_id.status_code == status.HTTP_403_FORBIDDEN
    assert other_by_id.json()["error"]["code"] == guessed_by_id.json()["error"]["code"]

    # Org admin / non-patient account cannot edit patient-owned profile via /patients/me.
    _admin, admin_tok = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.orgadmin.prof@example.org",
        full_name="Admin No Profile",
        role=UserRole.ADMIN,
    )
    admin_edit = auth_client.put(
        "/api/v1/patients/me",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"city": "Tampered"},
    )
    assert admin_edit.status_code == status.HTTP_403_FORBIDDEN

    actions = set(db_session.scalars(select(AuditLog.action)).all())
    assert {
        "patient.profile_created",
        "patient.profile_updated",
        "authz.tenant_access_denied",
    }.issubset(actions)


def test_full_invitation_lifecycle_channel_verification_and_consent_separation(
    auth_client: TestClient, db_session: Session
) -> None:
    _admin, admin_tok = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.inv.admin@example.org",
        full_name="Invite Admin",
        role=UserRole.ADMIN,
    )
    doc_a, doc_a_tok = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.inv.doca@example.org",
        full_name="Invite Doc A",
        role=UserRole.DOCTOR,
    )
    doc_b, doc_b_tok = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.inv.docb@example.org",
        full_name="Invite Doc B",
        role=UserRole.DOCTOR,
    )
    viewer_a, viewer_a_tok = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.inv.viewera@example.org",
        full_name="Invite Viewer A",
        role=UserRole.LABORATORY_STAFF,
    )

    org_a = auth_client.post(
        "/api/v1/organizations",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"name": "Invite Lab Alpha", "organization_type": "diagnostic_lab"},
    ).json()
    org_b = auth_client.post(
        "/api/v1/organizations",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"name": "Invite Clinic Beta", "organization_type": "clinic"},
    ).json()

    auth_client.post(
        f"/api/v1/organizations/{org_a['id']}/members",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"user_id": str(doc_a.id), "role": OrganizationRole.DOCTOR.value},
    )
    auth_client.post(
        f"/api/v1/organizations/{org_a['id']}/members",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"user_id": str(viewer_a.id), "role": OrganizationRole.VIEWER.value},
    )
    auth_client.post(
        f"/api/v1/organizations/{org_b['id']}/members",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"user_id": str(doc_b.id), "role": OrganizationRole.DOCTOR.value},
    )

    # Register intended patient & a second unrelated patient.
    pat_reg = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "synth.invited@example.org",
            "full_name": "Invited Synthetic Patient",
            "password": SYNTHETIC_PASSWORD,
        },
    ).json()
    pat_tok = pat_reg["access_token"]
    other_pat_tok = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "synth.other@example.org",
            "full_name": "Other Synthetic Patient",
            "password": SYNTHETIC_PASSWORD,
        },
    ).json()["access_token"]

    # VIEWER and cross-tenant Doc B cannot create invitations in Org A.
    assert (
        auth_client.post(
            f"/api/v1/organizations/{org_a['id']}/patient-invitations",
            headers={"Authorization": f"Bearer {viewer_a_tok}"},
            json={"delivery_channel": "email", "invited_email": "synth.invited@example.org"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        auth_client.post(
            f"/api/v1/organizations/{org_a['id']}/patient-invitations",
            headers={"Authorization": f"Bearer {doc_b_tok}"},
            json={"delivery_channel": "email", "invited_email": "synth.invited@example.org"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    # Doc A creates email invitation in Org A; API response never exposes raw token/code.
    inv_resp = auth_client.post(
        f"/api/v1/organizations/{org_a['id']}/patient-invitations",
        headers={"Authorization": f"Bearer {doc_a_tok}"},
        json={
            "delivery_channel": InvitationChannel.EMAIL.value,
            "invited_email": "synth.invited@example.org",
            "external_patient_reference": "ALPHA-EXT-9001",
            "expires_in_hours": 24,
        },
    )
    assert inv_resp.status_code == status.HTTP_201_CREATED
    inv_data = inv_resp.json()
    assert "invitation_token" not in inv_data
    assert "verification_code" not in inv_data
    assert inv_data["status"] == InvitationStatus.PENDING.value

    dispatched = get_local_dev_mailbox().list_messages()[0]
    raw_token = dispatched.invitation_token
    raw_code = dispatched.verification_code

    # Arbitrary UUID linking remains blocked.
    pat_me = auth_client.get(
        "/api/v1/patients/me", headers={"Authorization": f"Bearer {pat_tok}"}
    ).json()
    assert (
        auth_client.post(
            f"/api/v1/organizations/{org_a['id']}/patients",
            headers={"Authorization": f"Bearer {doc_a_tok}"},
            json={"patient_id": pat_me["id"]},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    # Cannot accept Org A invitation into Org B.
    wrong_org = auth_client.post(
        "/api/v1/patient-invitations/accept",
        headers={"Authorization": f"Bearer {pat_tok}"},
        json={
            "invitation_token": raw_token,
            "verification_code": raw_code,
            "expected_organization_id": org_b["id"],
        },
    )
    assert wrong_org.status_code == status.HTTP_403_FORBIDDEN

    # Other patient with different email cannot accept even if they obtained the token & code.
    wrong_patient = auth_client.post(
        "/api/v1/patient-invitations/accept",
        headers={"Authorization": f"Bearer {other_pat_tok}"},
        json={"invitation_token": raw_token, "verification_code": raw_code},
    )
    assert wrong_patient.status_code == status.HTTP_403_FORBIDDEN
    assert wrong_patient.json()["error"]["code"] == "invitation_recipient_mismatch"

    # Non-patient (doctor) cannot accept patient invitation.
    doc_accept = auth_client.post(
        "/api/v1/patient-invitations/accept",
        headers={"Authorization": f"Bearer {doc_a_tok}"},
        json={"invitation_token": raw_token, "verification_code": raw_code},
    )
    assert doc_accept.status_code == status.HTTP_403_FORBIDDEN

    # Wrong verification code fails.
    bad_code = auth_client.post(
        "/api/v1/patient-invitations/accept",
        headers={"Authorization": f"Bearer {pat_tok}"},
        json={"invitation_token": raw_token, "verification_code": "WRONGCOD"},
    )
    assert bad_code.status_code == status.HTTP_403_FORBIDDEN
    assert bad_code.json()["error"]["code"] == "invitation_verification_failed"

    # Intended patient accepts with valid token + code -> links patient to Org A, NO consent!
    accepted = auth_client.post(
        "/api/v1/patient-invitations/accept",
        headers={"Authorization": f"Bearer {pat_tok}"},
        json={"invitation_token": raw_token, "verification_code": raw_code},
    )
    assert accepted.status_code == status.HTTP_200_OK
    assert accepted.json()["organization_id"] == org_a["id"]
    assert accepted.json()["external_patient_reference"] == "ALPHA-EXT-9001"
    assert accepted.json()["consent_granted"] is False
    assert db_session.scalars(select(PatientConsent)).all() == []

    # Token cannot be reused.
    reuse = auth_client.post(
        "/api/v1/patient-invitations/accept",
        headers={"Authorization": f"Bearer {pat_tok}"},
        json={"invitation_token": raw_token, "verification_code": raw_code},
    )
    assert reuse.status_code == status.HTTP_409_CONFLICT
    assert reuse.json()["error"]["code"] == "invitation_already_accepted"

    # Accepting invitation does NOT allow Doc A to view patient profile until consent is granted!
    no_consent_read = auth_client.get(
        f"/api/v1/patients/{pat_me['id']}",
        headers={"Authorization": f"Bearer {doc_a_tok}", "X-Organization-ID": org_a["id"]},
    )
    assert no_consent_read.status_code == status.HTTP_403_FORBIDDEN
    assert no_consent_read.json()["error"]["code"] == "consent_required"

    # Patient grants consent -> Doc A reads profile (Org A ref only); Doc B still denied!
    consent = auth_client.post(
        f"/api/v1/patients/{pat_me['id']}/consents",
        headers={"Authorization": f"Bearer {pat_tok}"},
        json={"organization_id": org_a["id"], "purpose": "clinical_review"},
    )
    assert consent.status_code == status.HTTP_201_CREATED

    ok_read = auth_client.get(
        f"/api/v1/patients/{pat_me['id']}",
        headers={"Authorization": f"Bearer {doc_a_tok}", "X-Organization-ID": org_a["id"]},
    )
    assert ok_read.status_code == status.HTTP_200_OK
    assert ok_read.json()["external_patient_reference"] == "ALPHA-EXT-9001"

    assert (
        auth_client.get(
            f"/api/v1/patients/{pat_me['id']}",
            headers={"Authorization": f"Bearer {doc_b_tok}", "X-Organization-ID": org_b["id"]},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    # Revoke consent -> Doc A immediately blocked again.
    consent_id = consent.json()["id"]
    assert (
        auth_client.post(
            f"/api/v1/consents/{consent_id}/revoke",
            headers={"Authorization": f"Bearer {pat_tok}"},
            json={},
        ).status_code
        == status.HTTP_200_OK
    )
    assert (
        auth_client.get(
            f"/api/v1/patients/{pat_me['id']}",
            headers={"Authorization": f"Bearer {doc_a_tok}", "X-Organization-ID": org_a["id"]},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert "authz.invitation_accept_denied" in set(
        db_session.scalars(select(AuditLog.action)).all()
    )


def test_expired_and_revoked_invitations_and_sms_verification(
    auth_client: TestClient, db_session: Session
) -> None:
    _admin, admin_tok = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.exp.admin@example.org",
        full_name="Expiry Admin",
        role=UserRole.ADMIN,
    )
    doc_a, doc_a_tok = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.exp.doca@example.org",
        full_name="Expiry Doc A",
        role=UserRole.DOCTOR,
    )
    doc_b, doc_b_tok = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.exp.docb@example.org",
        full_name="Expiry Doc B",
        role=UserRole.DOCTOR,
    )

    org_a = auth_client.post(
        "/api/v1/organizations",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"name": "Expiry Lab A", "organization_type": "diagnostic_lab"},
    ).json()
    org_b = auth_client.post(
        "/api/v1/organizations",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"name": "Expiry Clinic B", "organization_type": "clinic"},
    ).json()
    auth_client.post(
        f"/api/v1/organizations/{org_a['id']}/members",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"user_id": str(doc_a.id), "role": OrganizationRole.DOCTOR.value},
    )
    auth_client.post(
        f"/api/v1/organizations/{org_b['id']}/members",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"user_id": str(doc_b.id), "role": OrganizationRole.DOCTOR.value},
    )

    pat_tok = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "synth.sms.patient@example.org",
            "full_name": "SMS Patient",
            "password": SYNTHETIC_PASSWORD,
            "phone_number": "+919800000333",
        },
    ).json()["access_token"]

    # 1. Expired SMS invitation cannot be accepted.
    inv1 = auth_client.post(
        f"/api/v1/organizations/{org_a['id']}/patient-invitations",
        headers={"Authorization": f"Bearer {doc_a_tok}"},
        json={"delivery_channel": "sms", "invited_phone": "+919800000333"},
    ).json()
    msg1 = get_local_dev_mailbox().list_messages()[0]

    stored_inv1 = db_session.get(PatientInvitation, uuid.UUID(inv1["id"]))
    assert stored_inv1 is not None
    stored_inv1.expires_at = datetime.now(UTC) - timedelta(minutes=5)
    db_session.commit()

    exp_accept = auth_client.post(
        "/api/v1/patient-invitations/accept",
        headers={"Authorization": f"Bearer {pat_tok}"},
        json={
            "invitation_token": msg1.invitation_token,
            "verification_code": msg1.verification_code,
        },
    )
    assert exp_accept.status_code == status.HTTP_410_GONE
    assert exp_accept.json()["error"]["code"] == "invitation_expired"

    # 2. Revoked invitation cannot be accepted, and Org B cannot revoke Org A's invitation.
    inv2 = auth_client.post(
        f"/api/v1/organizations/{org_a['id']}/patient-invitations",
        headers={"Authorization": f"Bearer {doc_a_tok}"},
        json={"delivery_channel": "sms", "invited_phone": "+919800000333"},
    ).json()
    msg2 = get_local_dev_mailbox().list_messages()[0]

    cross_revoke = auth_client.post(
        f"/api/v1/patient-invitations/{inv2['id']}/revoke",
        headers={"Authorization": f"Bearer {doc_b_tok}", "X-Organization-ID": org_b["id"]},
        json={},
    )
    assert cross_revoke.status_code == status.HTTP_403_FORBIDDEN

    revoke_ok = auth_client.post(
        f"/api/v1/patient-invitations/{inv2['id']}/revoke",
        headers={"Authorization": f"Bearer {doc_a_tok}", "X-Organization-ID": org_a["id"]},
        json={"revocation_reason": "Cancelled"},
    )
    assert revoke_ok.status_code == status.HTTP_200_OK
    assert revoke_ok.json()["status"] == InvitationStatus.REVOKED.value

    revoked_accept = auth_client.post(
        "/api/v1/patient-invitations/accept",
        headers={"Authorization": f"Bearer {pat_tok}"},
        json={
            "invitation_token": msg2.invitation_token,
            "verification_code": msg2.verification_code,
        },
    )
    assert revoked_accept.status_code == status.HTTP_409_CONFLICT
    assert revoked_accept.json()["error"]["code"] == "invitation_revoked"

    # 3. Valid SMS invitation accepted.
    auth_client.post(
        f"/api/v1/organizations/{org_a['id']}/patient-invitations",
        headers={"Authorization": f"Bearer {doc_a_tok}"},
        json={"delivery_channel": "sms", "invited_phone": "+919800000333"},
    )
    msg3 = get_local_dev_mailbox().list_messages()[0]
    ok_sms = auth_client.post(
        "/api/v1/patient-invitations/accept",
        headers={"Authorization": f"Bearer {pat_tok}"},
        json={
            "invitation_token": msg3.invitation_token,
            "verification_code": msg3.verification_code,
        },
    )
    assert ok_sms.status_code == status.HTTP_200_OK

    actions = set(db_session.scalars(select(AuditLog.action)).all())
    assert {
        "invitation.created",
        "invitation.expired",
        "invitation.revoked",
        "invitation.accepted",
        "authz.invitation_access_denied",
    }.issubset(actions)


def test_production_blocks_dev_mailbox_and_unconfigured_delivery(
    auth_client: TestClient, db_session: Session
) -> None:
    with pytest.raises(ValueError, match="local_dev_mailbox"):
        Settings(
            ENVIRONMENT="production",
            AUTH_JWT_SECRET="prod-secret-key-with-at-least-32-characters-01",
            INVITATION_DELIVERY_PROVIDER="local_dev_mailbox",
        )

    prod_settings = Settings(
        ENVIRONMENT="staging",
        AUTH_JWT_SECRET="prod-secret-key-with-at-least-32-characters-01",
        RATE_LIMIT_ENABLED=False,
    )
    app = auth_client.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_app_settings] = lambda: prod_settings

    _admin, prod_admin_tok = _create_user_and_login(
        auth_client,
        db_session,
        email="synth.prod.admin@example.org",
        full_name="Prod Admin",
        role=UserRole.ADMIN,
    )
    org = auth_client.post(
        "/api/v1/organizations",
        headers={"Authorization": f"Bearer {prod_admin_tok}"},
        json={"name": "Prod Lab", "organization_type": "diagnostic_lab"},
    ).json()

    # Dev mailbox endpoint is disabled (404) outside development.
    assert (
        auth_client.get(
            "/api/v1/dev/invitation-mailbox",
            headers={"Authorization": f"Bearer {prod_admin_tok}"},
        ).status_code
        == status.HTTP_404_NOT_FOUND
    )

    # Creating an invitation without a production delivery provider fails closed (503).
    unconfigured = auth_client.post(
        f"/api/v1/organizations/{org['id']}/patient-invitations",
        headers={"Authorization": f"Bearer {prod_admin_tok}"},
        json={"delivery_channel": "email", "invited_email": "someone@example.org"},
    )
    assert unconfigured.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert unconfigured.json()["error"]["code"] == "delivery_provider_not_configured"
