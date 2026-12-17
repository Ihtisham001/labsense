"""Comprehensive tests for Milestone 06C: External FHIR Integrations & SMART Sandbox."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import status
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.core.celery_app import celery_app
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, TransientIntegrationError
from app.core.security import hash_password
from app.core.test_catalogue_seed import ensure_catalogue_seeded
from app.integrations.capability import parse_capability_statement, verify_capability_support
from app.integrations.crypto import (
    decrypt_integration_secret,
    encrypt_integration_secret,
    rotate_integration_secret_ciphertext,
)
from app.integrations.smart_oauth import validate_smart_scopes
from app.integrations.ssrf import (
    validate_and_pin_integration_url,
    validate_outbound_integration_url,
)
from app.models import (
    AuditLog,
    ConsentStatus,
    ExternalFhirIntegration,
    FhirOutboundTransferJob,
    IntegrationAuthMethod,
    IntegrationConnectionStatus,
    IntegrationEnvironmentType,
    LaboratoryReport,
    OutboundTransferStatus,
    Patient,
    PatientConsent,
    ReportValidationStatus,
    ResultFlag,
    SmartOAuthLaunchState,
    TestParameter,
    TestResult,
    User,
    UserRole,
)
from app.schemas.integration import SmartCallbackRequest
from app.services.integration_service import (
    complete_smart_oauth_callback,
    execute_outbound_transfer_job,
    recover_stalled_outbound_transfers,
)
from app.tasks.integration_tasks import execute_outbound_fhir_transfer_task
from tests.test_ocr import _make_text_pdf, _upload_and_wait_ocr, ocr_env  # noqa: F401

_VALID_CAPABILITY = {
    "resourceType": "CapabilityStatement",
    "status": "active",
    "fhirVersion": "4.0.1",
    "software": {"name": "HAPI FHIR R4 Test Sandbox", "version": "7.4.0"},
    "implementationGuide": ["http://hl7.org/fhir/us/core/ImplementationGuide/hl7.fhir.us.core"],
    "rest": [
        {
            "mode": "server",
            "interaction": [{"code": "transaction"}],
            "resource": [
                {
                    "type": "Patient",
                    "interaction": [{"code": "read"}, {"code": "update"}, {"code": "create"}],
                    "searchParam": [{"name": "_id"}],
                },
                {
                    "type": "Observation",
                    "interaction": [{"code": "read"}, {"code": "update"}, {"code": "create"}],
                    "searchParam": [{"name": "patient"}, {"name": "code"}],
                },
                {
                    "type": "DiagnosticReport",
                    "interaction": [{"code": "read"}, {"code": "update"}, {"code": "create"}],
                    "searchParam": [{"name": "patient"}],
                },
                {
                    "type": "DocumentReference",
                    "interaction": [{"code": "read"}, {"code": "update"}],
                    "searchParam": [{"name": "patient"}],
                },
                {
                    "type": "Bundle",
                    "interaction": [{"code": "read"}, {"code": "create"}],
                    "operation": [{"name": "validate"}],
                },
            ],
        }
    ],
}


def _seed_verified_clinical_patient(ocr_env: dict) -> dict[str, Any]:  # noqa: F811
    SessionFactory = ocr_env["session_factory"]
    client: TestClient = ocr_env["client"]
    org_a = ocr_env["org_a"]
    patient: Patient = ocr_env["patient"]
    doctor = ocr_env["doctor"]
    doc_token = ocr_env["doctor_token"]

    doc_id_str, _ = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="integration_panel.pdf",
        content=_make_text_pdf(["Hemoglobin 13.9 g/dL"]),
        mime_type="application/pdf",
    )
    with SessionFactory() as db:
        ensure_catalogue_seeded(db)
        param = db.scalar(select(TestParameter).where(TestParameter.code == "HGB"))
        report = LaboratoryReport(
            patient_id=patient.id,
            organization_id=org_a.id,
            document_id=uuid.UUID(doc_id_str),
            lab_name="Synthetic Integration Lab",
            report_code=f"INT-{uuid.uuid4().hex[:6]}",
            reported_at=datetime.now(UTC) - timedelta(days=1),
            validation_status=ReportValidationStatus.VALIDATED,
            reviewed_by_user_id=doctor.id,
        )
        db.add(report)
        db.flush()
        result = TestResult(
            report_id=report.id,
            parameter_id=param.id if param else None,
            raw_parameter_name="Hemoglobin",
            numeric_value=Decimal("13.9"),
            unit="g/dL",
            original_value_text="13.9",
            original_numeric_value=Decimal("13.9"),
            original_unit="g/dL",
            flag=ResultFlag.NORMAL,
            is_verified=True,
            approved_by_user_id=doctor.id,
            approved_at=datetime.now(UTC),
        )
        db.add(result)
        db.commit()
        return {
            "report_id": report.id,
            "result_id": result.id,
            "document_id": uuid.UUID(doc_id_str),
        }


def _build_rsa_idp() -> tuple[Any, dict[str, Any]]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_pub = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(priv.public_key()))
    jwk_pub.update({"kid": "test-smart-key-1", "use": "sig", "alg": "RS256"})
    return priv, {"keys": [jwk_pub]}


def test_integration_secret_crypto_and_settings_isolation() -> None:
    master_key = "integration-only-key-32-bytes-min"
    ciphertext = encrypt_integration_secret(
        "super-secret-oauth-token",
        master_key=master_key,
        key_id="ik1",
    )
    assert ciphertext.startswith("v1:ik1:")
    assert "super-secret-oauth-token" not in ciphertext
    assert (
        decrypt_integration_secret(
            ciphertext, master_key=master_key, active_key_id="ik1"
        )
        == "super-secret-oauth-token"
    )

    # Wrong key fails closed
    with pytest.raises(ValueError, match="authentication"):
        decrypt_integration_secret(
            ciphertext,
            master_key="wrong-key-value-32-bytes-minimum",
            active_key_id="ik1",
        )

    # Tampered ciphertext fails closed
    parts = ciphertext.split(":")
    tampered_blob = parts[2][:-4] + ("AAAA" if not parts[2].endswith("AAAA") else "BBBB")
    with pytest.raises(ValueError):
        decrypt_integration_secret(
            f"{parts[0]}:{parts[1]}:{tampered_blob}",
            master_key=master_key,
            active_key_id="ik1",
        )

    # Staging/production rejects shared JWT/MFA keys or sandbox URL allowance
    with pytest.raises(ValidationError, match="distinct from JWT/MFA secrets"):
        Settings(
            ENVIRONMENT="staging",
            AUTH_JWT_SECRET="prod-jwt-secret-value-at-least-32-bytes",
            INTEGRATION_SECRET_ENCRYPTION_KEY="prod-jwt-secret-value-at-least-32-bytes",
            AUTH_MFA_ENCRYPTION_KEY="prod-mfa-secret-value-at-least-32-bytes",
            CORS_ORIGINS=["https://app.labsense.example"],
            RATE_LIMIT_BACKEND="redis",
            EMAIL_PROVIDER="smtp",
            SMTP_HOST="smtp.example.org",
            INVITATION_DELIVERY_PROVIDER="unconfigured",
            DOCUMENT_STORAGE_BACKEND="s3_compatible",
            DOCUMENT_STORAGE_USE_IAM_ROLE=True,
            DOCUMENT_STORAGE_BUCKET="labsense-prod-docs",
            DOCUMENT_STORAGE_ENDPOINT_URL="https://s3.ap-south-1.amazonaws.com",
            DOCUMENT_STORAGE_KMS_KEY_ID="arn:aws:kms:ap-south-1:111122223333:key/abc",
            AI_PROVIDER="disabled",
            CELERY_BROKER_URL="rediss://redis.internal:6379/0",
        )

    with pytest.raises(ValidationError, match="INTEGRATION_ALLOW_SANDBOX_URLS"):
        Settings(
            ENVIRONMENT="staging",
            AUTH_JWT_SECRET="prod-jwt-secret-value-at-least-32-bytes",
            INTEGRATION_SECRET_ENCRYPTION_KEY="prod-int-secret-value-at-least-32-bytes",
            AUTH_MFA_ENCRYPTION_KEY="prod-mfa-secret-value-at-least-32-bytes",
            INTEGRATION_ALLOW_SANDBOX_URLS=True,
            CORS_ORIGINS=["https://app.labsense.example"],
            RATE_LIMIT_BACKEND="redis",
            EMAIL_PROVIDER="smtp",
            SMTP_HOST="smtp.example.org",
            INVITATION_DELIVERY_PROVIDER="unconfigured",
            DOCUMENT_STORAGE_BACKEND="s3_compatible",
            DOCUMENT_STORAGE_USE_IAM_ROLE=True,
            DOCUMENT_STORAGE_BUCKET="labsense-prod-docs",
            DOCUMENT_STORAGE_ENDPOINT_URL="https://s3.ap-south-1.amazonaws.com",
            DOCUMENT_STORAGE_KMS_KEY_ID="arn:aws:kms:ap-south-1:111122223333:key/abc",
            AI_PROVIDER="disabled",
            CELERY_BROKER_URL="rediss://redis.internal:6379/0",
        )


    # Staging/production runtime integration operations fail closed if key is still dev placeholder
    from app.services.integration_service import _ensure_integration_key_ready

    default_prod = Settings(
        ENVIRONMENT="staging",
        AUTH_JWT_SECRET="prod-jwt-secret-value-at-least-32-bytes",
        AUTH_MFA_ENCRYPTION_KEY="prod-mfa-secret-value-at-least-32-bytes",
        CORS_ORIGINS=["https://app.labsense.example"],
        RATE_LIMIT_BACKEND="redis",
        EMAIL_PROVIDER="smtp",
        SMTP_HOST="smtp.example.org",
        INVITATION_DELIVERY_PROVIDER="unconfigured",
        DOCUMENT_STORAGE_BACKEND="s3_compatible",
        DOCUMENT_STORAGE_USE_IAM_ROLE=True,
        DOCUMENT_STORAGE_BUCKET="labsense-prod-docs",
        DOCUMENT_STORAGE_ENDPOINT_URL="https://s3.ap-south-1.amazonaws.com",
        DOCUMENT_STORAGE_KMS_KEY_ID="arn:aws:kms:ap-south-1:111122223333:key/abc",
        AI_PROVIDER="disabled",
        CELERY_BROKER_URL="rediss://redis.internal:6379/0",
    )
    with pytest.raises(AppError) as key_exc:
        _ensure_integration_key_ready(default_prod)
    assert key_exc.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert key_exc.value.error_code == "integration_encryption_unconfigured"


def test_ssrf_blocks_private_metadata_and_dns_rebinding() -> None:
    dev_settings = get_settings()

    # Non-HTTPS external URL blocked
    with pytest.raises(AppError) as exc_info:
        validate_outbound_integration_url(
            "http://fhir.hospital.example.org/r4",
            settings=dev_settings,
            is_local_sandbox=False,
        )
    assert exc_info.value.status_code == status.HTTP_400_BAD_REQUEST

    # Loopback, cloud metadata, RFC1918, and userinfo blocked
    for blocked in (
        "https://127.0.0.1:8000/api/v1",
        "https://localhost/fhir",
        "https://169.254.169.254/latest/meta-data/",
        "https://metadata.google.internal/computeMetadata/v1",
        "https://10.0.0.12/fhir",
        "https://192.168.1.5/fhir",
        "https://172.16.10.2/fhir",
        "https://user:secret@fhir.example.org/r4",
    ):
        with pytest.raises(AppError):
            validate_outbound_integration_url(
                blocked,
                settings=dev_settings,
                is_local_sandbox=False,
                resolver=lambda h, p: [],
            )

    # DNS rebinding to private IP blocked even with HTTPS public hostname
    with pytest.raises(AppError) as rebind_exc:
        validate_outbound_integration_url(
            "https://rebind.attacker.example/fhir",
            settings=dev_settings,
            is_local_sandbox=False,
            resolver=lambda h, p: [(2, 1, 6, "", ("10.20.30.40", 443))],
        )
    assert rebind_exc.value.error_code == "ssrf_blocked_destination"

    # Allowlisted sandbox HTTP blocked unless explicitly flagged is_local_sandbox=True
    with pytest.raises(AppError):
        validate_outbound_integration_url(
            "http://hapi-fhir:8080/fhir",
            settings=dev_settings,
            is_local_sandbox=False,
        )

    assert (
        validate_outbound_integration_url(
            "http://hapi-fhir:8080/fhir/",
            settings=dev_settings,
            is_local_sandbox=True,
        )
        == "http://hapi-fhir:8080/fhir"
    )


def test_capability_parsing_and_compatibility_validation() -> None:
    parsed = parse_capability_statement(_VALID_CAPABILITY)
    assert parsed["fhir_version"] == "4.0.1"
    assert "transaction" in parsed["system_interactions"]
    resource_names = {entry["type"] for entry in parsed["resources"]}
    assert "Observation" in resource_names
    assert (
        verify_capability_support(parsed, resource_type="Bundle", bundle_type="transaction")
        == "transaction"
    )
    assert verify_capability_support(parsed, resource_type="Patient") == "update"

    # Reject wrong FHIR version
    r3 = dict(_VALID_CAPABILITY, fhirVersion="3.0.1")
    with pytest.raises(AppError) as ver_exc:
        verify_capability_support(parse_capability_statement(r3), resource_type="Observation")
    assert ver_exc.value.error_code == "capability_fhir_version_mismatch"

    # Reject unsupported resource type
    with pytest.raises(AppError) as res_exc:
        verify_capability_support(parsed, resource_type="ServiceRequest")
    assert res_exc.value.error_code == "capability_resource_unsupported"


def test_smart_oauth_pkce_oidc_discovery_consent_and_outbound_celery(
    ocr_env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient: Patient = ocr_env["patient"]
    doc_token: str = ocr_env["doctor_token"]
    viewer_token: str = ocr_env["viewer_token"]
    other_doc_token: str = ocr_env["other_doc_token"]
    seeded = _seed_verified_clinical_patient(ocr_env)

    # 1. RBAC & Cross-tenant restrictions
    viewer_resp = client.get(
        f"/api/v1/organizations/{org_a.id}/integrations",
        headers={"Authorization": f"Bearer {viewer_token}"},
    )
    assert viewer_resp.status_code == status.HTTP_403_FORBIDDEN

    cross_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations",
        headers={"Authorization": f"Bearer {other_doc_token}"},
        json={
            "name": "Cross Tenant Probe",
            "environment_type": "sandbox",
            "is_local_sandbox": True,
            "fhir_base_url": "http://hapi-fhir:8080/fhir",
            "auth_method": "none",
        },
    )
    assert cross_resp.status_code == status.HTTP_403_FORBIDDEN

    # Register local sandbox integration as Org A doctor
    reg_payload = {
        "name": "Isolated Local SMART + HAPI Sandbox",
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
        "smart_client_secret": "synthetic-client-secret-value-never-returned",
        "smart_scopes": "openid fhirUser offline_access patient/*.read user/*.write",
        "smart_redirect_uri": "http://localhost:3000/integrations/callback",
    }
    reg_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations",
        headers={"Authorization": f"Bearer {doc_token}"},
        json=reg_payload,
    )
    assert reg_resp.status_code == status.HTTP_201_CREATED, reg_resp.text
    reg_body = reg_resp.json()
    integration_id = reg_body["id"]
    assert reg_body["is_local_sandbox"] is True
    assert reg_body["has_client_secret"] is True
    assert "synthetic-client-secret-value-never-returned" not in json.dumps(reg_body)

    # Disallowed redirect URI fails
    bad_authz = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/smart/authorize",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"redirect_uri": "https://evil-phishing.example/steal"},
    )
    assert bad_authz.status_code == status.HTTP_400_BAD_REQUEST

    # Valid SMART launch generates PKCE S256 & single-use encrypted verifier
    authz_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/smart/authorize",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={},
    )
    assert authz_resp.status_code == status.HTTP_200_OK
    authz_data = authz_resp.json()
    parsed_url = urlparse(authz_data["authorization_url"])
    qs = parse_qs(parsed_url.query)
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["redirect_uri"] == ["http://localhost:3000/integrations/callback"]
    challenge = qs["code_challenge"][0]
    nonce = qs["nonce"][0]
    state = authz_data["state"]

    # Mock SMART OAuth + JWKS + HAPI FHIR HTTP calls cleanly
    priv_key, jwks_doc = _build_rsa_idp()
    outbound_requests: list[tuple[str, str, dict[str, Any]]] = []
    http_mode = {"capability_ok": True, "outbound_status_sequence": [503, 200]}

    def mock_send(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if url.endswith("/metadata"):
            if not http_mode["capability_ok"]:
                raise httpx.ConnectError("Connection refused", request=req)
            return httpx.Response(200, json=_VALID_CAPABILITY, request=req)
        if url.endswith("/jwks"):
            return httpx.Response(200, json=jwks_doc, request=req)
        if url.endswith("/token"):
            form = parse_qs(req.content.decode("utf-8"))
            if form.get("grant_type") == ["authorization_code"]:
                verifier = form["code_verifier"][0]
                expected_ch = (
                    base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
                    .rstrip(b"=")
                    .decode("ascii")
                )
                assert expected_ch == challenge
                now = int(time.time())
                id_token = jwt.encode(
                    {
                        "iss": "http://smart-sandbox:8095",
                        "sub": "synthetic-practitioner-1",
                        "aud": "labsense-sandbox-client",
                        "nonce": nonce,
                        "iat": now,
                        "exp": now + 600,
                    },
                    priv_key,
                    algorithm="RS256",
                    headers={"kid": "test-smart-key-1"},
                )
                return httpx.Response(
                    200,
                    json={
                        "access_token": "sandbox-access-secret-111",
                        "refresh_token": "sandbox-refresh-secret-222",
                        "token_type": "Bearer",
                        "expires_in": 900,
                        "scope": "openid fhirUser offline_access patient/*.read user/*.write",
                        "id_token": id_token,
                    },
                    request=req,
                )
            if form.get("grant_type") == ["refresh_token"]:
                return httpx.Response(
                    200,
                    json={
                        "access_token": "sandbox-access-rotated-333",
                        "refresh_token": "sandbox-refresh-rotated-444",
                        "token_type": "Bearer",
                        "expires_in": 900,
                    },
                    request=req,
                )
        if url.startswith("http://hapi-fhir:8080/fhir"):
            payload = json.loads(req.content.decode("utf-8"))
            outbound_requests.append((req.method, url, payload))
            code_to_send = http_mode["outbound_status_sequence"].pop(0)
            if code_to_send == 200:
                return httpx.Response(
                    200,
                    json={"resourceType": "Bundle", "type": "transaction-response"},
                    headers={"Location": "Bundle/tx-1"},
                    request=req,
                )
            return httpx.Response(code_to_send, json={"issue": "busy"}, request=req)
        raise AssertionError(f"Unexpected outbound URL: {url}")

    transport = httpx.MockTransport(mock_send)
    orig_client = httpx.Client

    def patched_client(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", patched_client)

    # Complete SMART callback -> encrypted tokens persisted, never leaked
    cb_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/smart/callback",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"code": "auth-code-001", "state": state},
    )
    assert cb_resp.status_code == status.HTTP_200_OK
    cb_body = cb_resp.json()
    assert cb_body["has_active_token"] is True
    assert cb_body["has_refresh_token"] is True
    assert "sandbox-access-secret-111" not in json.dumps(cb_body)
    assert "sandbox-refresh-secret-222" not in json.dumps(cb_body)

    # Replay same state must fail 400
    replay_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/smart/callback",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"code": "auth-code-001", "state": state},
    )
    assert replay_resp.status_code == status.HTTP_400_BAD_REQUEST

    # Capability discovery when unreachable -> safe error
    http_mode["capability_ok"] = False
    fail_disc = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/discover",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert fail_disc.status_code == status.HTTP_502_BAD_GATEWAY
    listed_err = client.get(
        f"/api/v1/organizations/{org_a.id}/integrations",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert listed_err.status_code == status.HTTP_200_OK
    assert listed_err.json()["items"][0]["connection_status"] == "error"

    # Capability discovery succeeds when online
    http_mode["capability_ok"] = True
    ok_disc = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/discover",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert ok_disc.status_code == status.HTTP_200_OK
    assert ok_disc.json()["connection_status"] == "connected"
    assert ok_disc.json()["capability_statement"]["fhir_version"] == "4.0.1"

    # Revoke patient consent -> valid SMART OAuth token MUST NOT bypass missing consent!
    with SessionFactory() as db:
        consent_row = db.get(PatientConsent, ocr_env["consent"].id)
        assert consent_row is not None
        consent_row.status = ConsentStatus.REVOKED
        consent_row.revoked_at = datetime.now(UTC)
        db.commit()

    denied_tx = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/patients/{patient.id}/transfers",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"resource_type": "Bundle", "bundle_type": "transaction"},
    )
    assert denied_tx.status_code == status.HTTP_403_FORBIDDEN

    # Re-grant consent and queue idempotent transfer twice
    with SessionFactory() as db:
        consent_row = db.get(PatientConsent, ocr_env["consent"].id)
        assert consent_row is not None
        consent_row.status = ConsentStatus.GRANTED
        consent_row.revoked_at = None
        db.commit()

    # Keep execution inline-tested after queueing without auto-eager execution
    dispatched_task_args: list[tuple[Any, ...]] = []

    assert (
        execute_outbound_fhir_transfer_task.name
        == "labsense.integration.execute_outbound_transfer"
    )

    class _DummyAsyncResult:
        id = "celery-task-id-001"

    def fake_send_task(name: str, *, args: list[Any], queue: str) -> _DummyAsyncResult:
        dispatched_task_args.append((name, queue, tuple(args)))
        return _DummyAsyncResult()

    monkeypatch.setattr(celery_app, "send_task", fake_send_task)

    tx1 = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/patients/{patient.id}/transfers",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={
            "resource_type": "Bundle",
            "bundle_type": "transaction",
            "idempotency_key": "idem-key-123456",
        },
    )
    tx2 = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/patients/{patient.id}/transfers",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={
            "resource_type": "Bundle",
            "bundle_type": "transaction",
            "idempotency_key": "idem-key-123456",
        },
    )
    assert tx1.status_code == status.HTTP_202_ACCEPTED
    assert tx2.status_code == status.HTTP_202_ACCEPTED
    assert tx1.json()["id"] == tx2.json()["id"]
    assert len(dispatched_task_args) == 1
    # Zero PHI in Celery args: single UUID string only
    assert dispatched_task_args[0][2] == (tx1.json()["id"],)

    job_uuid = uuid.UUID(tx1.json()["id"])

    # Simulate transient 503 retry then success inside worker
    with pytest.raises(TransientIntegrationError):
        with SessionFactory() as worker_db:
            execute_outbound_transfer_job(
                job_uuid, db=worker_db, settings=get_settings(), allow_retry=True
            )
    with SessionFactory() as worker_db:
        completed = execute_outbound_transfer_job(
            job_uuid, db=worker_db, settings=get_settings(), allow_retry=True
        )
    assert completed.status == OutboundTransferStatus.COMPLETED
    assert completed.remote_status_code == 200
    assert len(outbound_requests) == 2

    # Consent revoked BETWEEN queuing and execution fails closed inside worker
    tx_revoked = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/patients/{patient.id}/transfers",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"resource_type": "Observation", "target_resource_id": str(seeded["result_id"])},
    )
    assert tx_revoked.status_code == status.HTTP_202_ACCEPTED
    with SessionFactory() as db:
        consent_row = db.get(PatientConsent, ocr_env["consent"].id)
        assert consent_row is not None
        consent_row.status = ConsentStatus.REVOKED
        consent_row.revoked_at = datetime.now(UTC)
        db.commit()

    before_count = len(outbound_requests)
    with SessionFactory() as worker_db:
        failed_worker = execute_outbound_transfer_job(
            uuid.UUID(tx_revoked.json()["id"]),
            db=worker_db,
            settings=get_settings(),
            allow_retry=False,
        )
    assert failed_worker.status == OutboundTransferStatus.FAILED
    assert failed_worker.last_error_category == "consent_required"
    assert len(outbound_requests) == before_count

    # Refresh & revoke tokens
    refreshed = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/smart/refresh",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert refreshed.status_code == status.HTTP_200_OK
    revoked = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/smart/revoke",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert revoked.status_code == status.HTTP_200_OK
    assert revoked.json()["has_active_token"] is False
    assert revoked.json()["has_refresh_token"] is False

    # Audit logs, Celery task registration & PHI log check
    with SessionFactory() as db:
        actions = set(db.scalars(select(AuditLog.action)).all())
    assert {
        "integration.registered",
        "integration.smart_launch_initiated",
        "integration.smart_token_acquired",
        "integration.capability_discovery_failed",
        "integration.capability_discovered",
        "integration.smart_token_refreshed",
        "integration.tokens_revoked",
        "integration.outbound_queued",
        "integration.outbound_completed",
        "integration.outbound_denied",
    }.issubset(actions)

    assert "labsense.integration.execute_outbound_transfer" in celery_app.tasks
    joined_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "sandbox-access-secret-111" not in joined_logs
    assert "sandbox-refresh-secret-222" not in joined_logs
    assert "Hemoglobin" not in joined_logs


def test_smart_oidc_negative_claims_and_rate_limiting(
    ocr_env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = ocr_env["client"]
    org_a = ocr_env["org_a"]
    doc_token: str = ocr_env["doctor_token"]

    reg_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={
            "name": "OIDC Claims Sandbox",
            "environment_type": "sandbox",
            "is_local_sandbox": True,
            "fhir_base_url": "http://hapi-fhir:8080/fhir",
            "auth_method": "smart_oauth2_pkce",
            "smart_authorize_url": "http://127.0.0.1:8095/authorize",
            "smart_token_url": "http://smart-sandbox:8095/token",
            "smart_issuer": "http://smart-sandbox:8095",
            "smart_jwks_url": "http://smart-sandbox:8095/jwks",
            "smart_client_id": "labsense-sandbox-client",
            "smart_redirect_uri": "http://localhost:3000/integrations/callback",
        },
    )
    assert reg_resp.status_code == status.HTTP_201_CREATED, reg_resp.text
    integration_id = reg_resp.json()["id"]

    priv_key, jwks_doc = _build_rsa_idp()
    bad_claim_mode = {"mode": "wrong_iss"}

    def mock_send(req: httpx.Request) -> httpx.Response:
        if str(req.url).endswith("/jwks"):
            return httpx.Response(200, json=jwks_doc, request=req)
        if str(req.url).endswith("/token"):
            now = int(time.time())
            claims = {
                "iss": "https://wrong-issuer.example"
                if bad_claim_mode["mode"] == "wrong_iss"
                else "http://smart-sandbox:8095",
                "sub": "subj",
                "aud": "wrong-aud"
                if bad_claim_mode["mode"] == "wrong_aud"
                else "labsense-sandbox-client",
                "iat": now - 1200,
                "exp": now - 60 if bad_claim_mode["mode"] == "expired" else now + 600,
            }
            id_token = jwt.encode(
                claims,
                priv_key,
                algorithm="RS256",
                headers={"kid": "test-smart-key-1"},
            )
            return httpx.Response(
                200,
                json={"access_token": "tok", "expires_in": 60, "id_token": id_token},
                request=req,
            )
        raise AssertionError(str(req.url))

    transport = httpx.MockTransport(mock_send)
    orig_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": transport}),
    )

    for mode in ("wrong_iss", "wrong_aud", "expired"):
        bad_claim_mode["mode"] = mode
        launch = client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/smart/authorize",
            headers={"Authorization": f"Bearer {doc_token}"},
            json={},
        )
        assert launch.status_code == status.HTTP_200_OK
        cb = client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/smart/callback",
            headers={"Authorization": f"Bearer {doc_token}"},
            json={"code": f"code-{mode}", "state": launch.json()["state"]},
        )
        assert cb.status_code == status.HTTP_401_UNAUTHORIZED

    # Enforce rate limiting
    monkeypatch.setenv("INTEGRATION_RATE_LIMIT_MAX", "2")
    get_settings.cache_clear()
    r1 = client.get(
        f"/api/v1/organizations/{org_a.id}/integrations",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    r2 = client.get(
        f"/api/v1/organizations/{org_a.id}/integrations",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    r3 = client.get(
        f"/api/v1/organizations/{org_a.id}/integrations",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert r1.status_code == 200 and r2.status_code == 200
    assert r3.status_code == status.HTTP_429_TOO_MANY_REQUESTS


def test_key_rotation_and_decryption_failure_handling() -> None:
    key_v1 = "old-integration-master-key-32-chars"
    key_v2 = "new-integration-master-key-32-chars"
    blob_v1 = encrypt_integration_secret("client-secret-abc", master_key=key_v1, key_id="ik1")

    # Decrypt old blob with active ik2 + previous_keys
    assert (
        decrypt_integration_secret(
            blob_v1,
            master_key=key_v2,
            active_key_id="ik2",
            previous_keys={"ik1": key_v1},
        )
        == "client-secret-abc"
    )

    # Rotate ciphertext from ik1 -> ik2
    blob_v2 = rotate_integration_secret_ciphertext(
        blob_v1,
        new_master_key=key_v2,
        new_key_id="ik2",
        previous_keys={"ik1": key_v1},
    )
    assert blob_v2.startswith("v1:ik2:")
    assert (
        decrypt_integration_secret(blob_v2, master_key=key_v2, active_key_id="ik2")
        == "client-secret-abc"
    )

    # Retiring ik1 from previous_keys rejects ik1 ciphertext strictly
    with pytest.raises(ValueError, match="Unknown integration encryption key"):
        decrypt_integration_secret(blob_v1, master_key=key_v2, active_key_id="ik2")

    # Short/missing key rejects
    with pytest.raises(ValueError, match="missing or too short"):
        encrypt_integration_secret("abc", master_key="short", key_id="k1")


def test_ssrf_alternate_ips_mixed_dns_pinning_and_redirects(
    ocr_env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dev_settings = get_settings()

    # Alternate IP encodings, trailing dot, IPv4-mapped IPv6, IPv6 loopback, CGNAT, percent-encoded
    for blocked in (
        "https://[::1]/fhir",
        "https://[::ffff:127.0.0.1]/fhir",
        "https://[::ffff:169.254.169.254]/latest/meta-data",
        "https://localhost./fhir",
        "https://169.254.169.254./latest/meta-data",
        "https://2130706433/fhir",
        "https://0x7f000001/fhir",
        "https://0177.0.0.1/fhir",
        "https://127.1/fhir",
        "https://100.64.0.5/fhir",
        "https://169%2e254%2e169%2e254/latest",
    ):
        with pytest.raises(AppError):
            validate_outbound_integration_url(
                blocked,
                settings=dev_settings,
                is_local_sandbox=False,
                resolver=lambda h, p: [(2, 1, 6, "", ("93.184.216.34", 443))],
            )

    # Mixed DNS response (first public IP, second private IP) must still fail closed
    with pytest.raises(AppError) as mix_exc:
        validate_outbound_integration_url(
            "https://dual-dns.hospital.example/fhir",
            settings=dev_settings,
            is_local_sandbox=False,
            resolver=lambda h, p: [
                (2, 1, 6, "", ("93.184.216.34", 443)),
                (2, 1, 6, "", ("172.16.0.12", 443)),
            ],
        )
    assert mix_exc.value.error_code == "ssrf_blocked_destination"

    # Valid public hostname returns exact DNS-pinned IP
    pinned = validate_and_pin_integration_url(
        "https://fhir.partner.example/r4/",
        settings=dev_settings,
        is_local_sandbox=False,
        resolver=lambda h, p: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    assert pinned.normalized_url == "https://fhir.partner.example/r4"
    assert pinned.pinned_ip == "93.184.216.34"
    assert pinned.is_sandbox_exempt is False

    # 302 Redirects are blocked explicitly on /metadata AND outbound transfers
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient: Patient = ocr_env["patient"]
    doc_token: str = ocr_env["doctor_token"]
    _seed_verified_clinical_patient(ocr_env)

    reg = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={
            "name": "Redirect Block Sandbox",
            "environment_type": "sandbox",
            "is_local_sandbox": True,
            "fhir_base_url": "http://hapi-fhir:8080/fhir",
            "auth_method": "none",
        },
    )
    assert reg.status_code == 201
    integration_id = reg.json()["id"]

    mode = {"redirect_meta": True, "redirect_tx": True}

    def mock_send(req: httpx.Request) -> httpx.Response:
        if str(req.url).endswith("/metadata"):
            if mode["redirect_meta"]:
                return httpx.Response(
                    302,
                    headers={"Location": "http://169.254.169.254/latest/meta-data/"},
                    request=req,
                )
            return httpx.Response(200, json=_VALID_CAPABILITY, request=req)
        if str(req.url).startswith("http://hapi-fhir:8080/fhir"):
            return httpx.Response(
                307,
                headers={"Location": "http://127.0.0.1:8000/api/v1/system/health"},
                request=req,
            )
        raise AssertionError(str(req.url))

    transport = httpx.MockTransport(mock_send)
    orig_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": transport}),
    )

    disc_redir = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/discover",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert disc_redir.status_code == status.HTTP_502_BAD_GATEWAY
    assert disc_redir.json()["error"]["code"] == "ssrf_redirect_blocked"

    # Now allow discovery, then verify outbound 307 redirect fails closed without following
    mode["redirect_meta"] = False
    disc_ok = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/discover",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert disc_ok.status_code == 200
    monkeypatch.setattr(celery_app, "send_task", lambda *a, **kw: type("R", (), {"id": "t-1"})())
    tx = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/patients/{patient.id}/transfers",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"resource_type": "Bundle", "bundle_type": "transaction"},
    )
    assert tx.status_code == 202
    with SessionFactory() as worker_db:
        res = execute_outbound_transfer_job(
            uuid.UUID(tx.json()["id"]), db=worker_db, settings=get_settings(), allow_retry=False
        )
    assert res.status == OutboundTransferStatus.FAILED
    assert res.last_error_category == "ssrf_redirect_blocked"


def test_smart_scope_syntax_jwks_constraints_and_replay_on_error(
    ocr_env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Malformed scopes fail validation
    assert (
        validate_smart_scopes("openid fhirUser patient/*.read")
        == "openid fhirUser patient/*.read"
    )
    for bad_scope in ("", "admin:superuser", "patient/*.*", "foo/bar.read", "openid bad\nscope"):
        with pytest.raises(AppError) as sc_exc:
            validate_smart_scopes(bad_scope)
        assert sc_exc.value.error_code == "invalid_smart_scope"

    client: TestClient = ocr_env["client"]
    org_a = ocr_env["org_a"]
    doc_token: str = ocr_env["doctor_token"]
    pat_token: str = ocr_env["patient_token"]

    # Patient self-access denied on org integration endpoints
    assert (
        client.get(
            f"/api/v1/organizations/{org_a.id}/integrations",
            headers={"Authorization": f"Bearer {pat_token}"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    reg = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={
            "name": "Replay On Failure Test",
            "environment_type": "sandbox",
            "is_local_sandbox": True,
            "fhir_base_url": "http://hapi-fhir:8080/fhir",
            "auth_method": "smart_oauth2_pkce",
            "smart_authorize_url": "http://127.0.0.1:8095/authorize",
            "smart_token_url": "http://smart-sandbox:8095/token",
            "smart_issuer": "http://smart-sandbox:8095",
            "smart_jwks_url": "http://smart-sandbox:8095/jwks",
            "smart_client_id": "labsense-sandbox-client",
            "smart_redirect_uri": "http://localhost:3000/integrations/callback",
        },
    )
    assert reg.status_code == 201
    integration_id = reg.json()["id"]

    priv_key, jwks_doc = _build_rsa_idp()
    second_key = dict(jwks_doc["keys"][0], kid="second-key")
    multi_jwks = {"keys": [jwks_doc["keys"][0], second_key]}
    test_mode = {"send_missing_kid_on_multi": True}

    def mock_send(req: httpx.Request) -> httpx.Response:
        if str(req.url).endswith("/jwks"):
            return httpx.Response(200, json=multi_jwks, request=req)
        if str(req.url).endswith("/token"):
            now = int(time.time())
            headers_jwt = (
                {} if test_mode["send_missing_kid_on_multi"] else {"kid": "test-smart-key-1"}
            )
            id_token = jwt.encode(
                {
                    "iss": "http://smart-sandbox:8095",
                    "sub": "subj",
                    "aud": "labsense-sandbox-client",
                    "iat": now,
                    "exp": now + 600,
                },
                priv_key,
                algorithm="RS256",
                headers=headers_jwt,
            )
            return httpx.Response(
                200,
                json={"access_token": "tok", "expires_in": 60, "id_token": id_token},
                request=req,
            )
        raise AssertionError(str(req.url))

    transport = httpx.MockTransport(mock_send)
    orig_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": transport}),
    )

    launch = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/smart/authorize",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={},
    )
    assert launch.status_code == 200
    state = launch.json()["state"]

    # First attempt fails due to missing kid when multiple JWKS keys exist (401)
    first_cb = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/smart/callback",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"code": "code-1", "state": state},
    )
    assert first_cb.status_code == status.HTTP_401_UNAUTHORIZED

    # Replay attempt of the same state MUST fail with 400 because consumed_at was committed!
    test_mode["send_missing_kid_on_multi"] = False
    replay_cb = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/smart/callback",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"code": "code-1", "state": state},
    )
    assert replay_cb.status_code == status.HTTP_400_BAD_REQUEST


def test_capability_ttl_stale_revalidation_duplicate_delivery_and_recovery(
    ocr_env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    doctor = ocr_env["doctor"]
    patient: Patient = ocr_env["patient"]
    doc_token: str = ocr_env["doctor_token"]
    _seed_verified_clinical_patient(ocr_env)

    reg = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={
            "name": "Capability TTL & Recovery Test",
            "environment_type": "sandbox",
            "is_local_sandbox": True,
            "fhir_base_url": "http://hapi-fhir:8080/fhir",
            "auth_method": "none",
        },
    )
    assert reg.status_code == 201
    integration_id = reg.json()["id"]

    call_counts = {"metadata": 0, "tx": 0}
    server_state = {"support_tx": True}

    def mock_send(req: httpx.Request) -> httpx.Response:
        if str(req.url).endswith("/metadata"):
            call_counts["metadata"] += 1
            if server_state["support_tx"]:
                return httpx.Response(200, json=_VALID_CAPABILITY, request=req)
            no_tx = json.loads(json.dumps(_VALID_CAPABILITY))
            no_tx["rest"][0]["interaction"] = []
            return httpx.Response(200, json=no_tx, request=req)
        if str(req.url).startswith("http://hapi-fhir:8080/fhir"):
            call_counts["tx"] += 1
            return httpx.Response(
                200, json={"resourceType": "Bundle", "type": "transaction-response"}, request=req
            )
        raise AssertionError(str(req.url))

    transport = httpx.MockTransport(mock_send)
    orig_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": transport}),
    )

    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/discover",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == 200
    )

    # Expire capability cache timestamp -> queueing MUST reject as stale (409)
    with SessionFactory() as db:
        int_row = db.get(ExternalFhirIntegration, uuid.UUID(integration_id))
        assert int_row is not None
        int_row.capability_checked_at = datetime.now(UTC) - timedelta(hours=2)
        db.commit()

    stale_resp = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/patients/{patient.id}/transfers",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"resource_type": "Bundle", "bundle_type": "transaction"},
    )
    assert stale_resp.status_code == status.HTTP_409_CONFLICT
    assert stale_resp.json()["error"]["code"] == "capability_discovery_stale"

    # Refresh discovery, queue transfer cleanly
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/discover",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == 200
    )
    monkeypatch.setattr(celery_app, "send_task", lambda *a, **kw: type("R", (), {"id": "t-ok"})())
    tx_ok = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/patients/{patient.id}/transfers",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"resource_type": "Bundle", "bundle_type": "transaction"},
    )
    assert tx_ok.status_code == 202
    ok_job_id = uuid.UUID(tx_ok.json()["id"])

    # Make cache stale AFTER queueing & remove `transaction` -> worker refreshes & fails closed!
    with SessionFactory() as db:
        int_row = db.get(ExternalFhirIntegration, uuid.UUID(integration_id))
        assert int_row is not None
        int_row.capability_checked_at = datetime.now(UTC) - timedelta(hours=2)
        db.commit()
    server_state["support_tx"] = False
    with SessionFactory() as worker_db:
        failed_stale = execute_outbound_transfer_job(
            ok_job_id, db=worker_db, settings=get_settings(), allow_retry=False
        )
    assert failed_stale.status == OutboundTransferStatus.FAILED
    assert failed_stale.last_error_category == "capability_transaction_unsupported"
    assert call_counts["tx"] == 0

    # Restore capability & create complete job + verify duplicate delivery is idempotent no-op
    server_state["support_tx"] = True
    assert (
        client.post(
            f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/discover",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == 200
    )
    tx2 = client.post(
        f"/api/v1/organizations/{org_a.id}/integrations/{integration_id}/patients/{patient.id}/transfers",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"resource_type": "Bundle", "bundle_type": "transaction"},
    )
    assert tx2.status_code == 202
    tx2_id = uuid.UUID(tx2.json()["id"])
    with SessionFactory() as worker_db:
        execute_outbound_transfer_job(tx2_id, db=worker_db, settings=get_settings())
        execute_outbound_transfer_job(tx2_id, db=worker_db, settings=get_settings())
    assert call_counts["tx"] == 1

    # Stalled outbound job recovery: orphan queued job recovered, exhausted marked failed
    with SessionFactory() as db:
        orphan = FhirOutboundTransferJob(
            transfer_identifier=f"LAB-ORPH-{uuid.uuid4().hex[:6]}",
            integration_id=uuid.UUID(integration_id),
            organization_id=org_a.id,
            patient_id=patient.id,
            requested_by_user_id=doctor.id,
            requested_by_role="doctor",
            purpose="clinical_review",
            resource_type="Bundle",
            bundle_type="transaction",
            status=OutboundTransferStatus.QUEUED,
            celery_task_id=None,
            attempt_count=0,
            max_retries=3,
            queued_at=datetime.now(UTC) - timedelta(minutes=10),
        )
        exhausted = FhirOutboundTransferJob(
            transfer_identifier=f"LAB-EXH-{uuid.uuid4().hex[:6]}",
            integration_id=uuid.UUID(integration_id),
            organization_id=org_a.id,
            patient_id=patient.id,
            requested_by_user_id=doctor.id,
            requested_by_role="doctor",
            purpose="clinical_review",
            resource_type="Bundle",
            bundle_type="transaction",
            status=OutboundTransferStatus.PROCESSING,
            celery_task_id="old-worker",
            attempt_count=4,
            max_retries=3,
            started_at=datetime.now(UTC) - timedelta(minutes=10),
            queued_at=datetime.now(UTC) - timedelta(minutes=15),
        )
        db.add_all([orphan, exhausted])
        db.commit()
        orphan_id, exhausted_id = orphan.id, exhausted.id

    with SessionFactory() as db:
        rec = recover_stalled_outbound_transfers(
            db, settings=get_settings(), current_user=doctor, organization_id=org_a.id
        )
    assert rec == {"recovered_count": 1, "failed_exhausted_count": 1}
    with SessionFactory() as db:
        assert db.get(FhirOutboundTransferJob, orphan_id).status == OutboundTransferStatus.QUEUED  # type: ignore[union-attr]
        assert db.get(FhirOutboundTransferJob, exhausted_id).status == OutboundTransferStatus.FAILED  # type: ignore[union-attr]
        assert db.get(FhirOutboundTransferJob, tx2_id).status == OutboundTransferStatus.COMPLETED  # type: ignore[union-attr]


def test_postgres_0019_external_integration_migration_and_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url = os.environ.get(
        "TEST_POSTGRES_URL",
        "postgresql+psycopg://labsense_user:change_me_local_dev_password@localhost:5452/labsense_db",
    )
    parsed = make_url(base_url)
    temp_db = f"labsense_pg_06c_{uuid.uuid4().hex[:8]}"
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
    try:
        command.upgrade(cfg, "0019_external_fhir_integrations")
        command.downgrade(cfg, "0018_fhir_interoperability")
        command.upgrade(cfg, "0019_external_fhir_integrations")

        tables = set(inspect(engine).get_table_names())
        assert {
            "external_fhir_integrations",
            "smart_oauth_launch_states",
            "fhir_outbound_transfer_jobs",
        }.issubset(tables)

        with engine.connect() as conn:
            ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            assert ver == "0019_external_fhir_integrations"

        # Advance to head before running ORM concurrency test against latest column definitions
        command.upgrade(cfg, "head")

        # Verify concurrent SMART OAuth state consumption on real PostgreSQL row locking
        PgSession = sessionmaker(
            bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
        )
        from app.models import (
            MembershipStatus,
            Organization,
            OrganizationMembership,
            OrganizationRole,
            OrganizationStatus,
            OrganizationType,
        )

        with PgSession() as db:
            user = User(
                email="pg.smart@example.org",
                full_name="PG SMART Doctor",
                role=UserRole.DOCTOR,
                password_hash=hash_password("PgSmartTest123!"),
                is_active=True,
            )
            org = Organization(
                name="PG Concurrency Org",
                organization_type=OrganizationType.HOSPITAL,
                registration_identifier="PG-CONC-01",
                status=OrganizationStatus.ACTIVE,
            )
            db.add_all([user, org])
            db.flush()
            db.add(
                OrganizationMembership(
                    organization_id=org.id,
                    user_id=user.id,
                    role=OrganizationRole.DOCTOR,
                    status=MembershipStatus.ACTIVE,
                )
            )
            integration = ExternalFhirIntegration(
                organization_id=org.id,
                created_by_user_id=user.id,
                name="PG Concurrency Sandbox",
                environment_type=IntegrationEnvironmentType.SANDBOX,
                is_local_sandbox=True,
                fhir_base_url="http://hapi-fhir:8080/fhir",
                fhir_version="4.0.1",
                auth_method=IntegrationAuthMethod.SMART_OAUTH2_PKCE,
                smart_authorize_url="http://127.0.0.1:8095/authorize",
                smart_token_url="http://smart-sandbox:8095/token",
                smart_client_id="labsense-sandbox-client",
                connection_status=IntegrationConnectionStatus.AUTH_REQUIRED,
                is_active=True,
            )
            db.add(integration)
            db.flush()
            raw_state = "pg-concurrent-state-token-00112233"
            state_hash = hashlib.sha256(raw_state.encode("utf-8")).hexdigest()
            enc_verifier = encrypt_integration_secret(
                "v" * 48,
                master_key=get_settings().integration_secret_encryption_key,
                key_id=get_settings().integration_secret_encryption_key_id,
            )
            db.add(
                SmartOAuthLaunchState(
                    integration_id=integration.id,
                    organization_id=org.id,
                    initiated_by_user_id=user.id,
                    state_hash=state_hash,
                    encrypted_pkce_verifier=enc_verifier,
                    nonce_hash=hashlib.sha256(b"pg-nonce-1").hexdigest(),
                    redirect_uri="http://localhost:3000/integrations/callback",
                    requested_scope="patient/*.read",
                    expires_at=datetime.now(UTC) + timedelta(minutes=10),
                )
            )
            db.commit()
            org_id, int_id, user_id = org.id, integration.id, user.id

        def _mock_token(req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"access_token": "pg-at", "expires_in": 300, "scope": "patient/*.read"},
                request=req,
            )

        transport = httpx.MockTransport(_mock_token)

        def _race_callback() -> int:
            with PgSession() as race_db, httpx.Client(transport=transport) as hc:
                race_user = race_db.get(User, user_id)
                assert race_user is not None
                try:
                    complete_smart_oauth_callback(
                        race_db,
                        settings=get_settings(),
                        current_user=race_user,
                        organization_id=org_id,
                        integration_id=int_id,
                        request=SmartCallbackRequest(code="pg-code-1", state=raw_state),
                        http_client=hc,
                    )
                    return 200
                except AppError as exc:
                    return exc.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_race_callback)
            f2 = pool.submit(_race_callback)
            outcomes = sorted([f1.result(), f2.result()])
        assert outcomes == [200, 400]
    finally:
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
