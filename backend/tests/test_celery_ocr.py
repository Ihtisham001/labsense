"""Comprehensive tests for Milestone 05B durable Celery + Redis OCR background processing."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from fastapi.testclient import TestClient
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select

from app.core.celery_app import celery_app, create_celery_app
from app.core.config import Settings, get_settings
from app.core.exceptions import TransientOcrProcessingError
from app.core.ocr_engine import OcrExtractionError
from app.core.processing_queue import CeleryRedisProcessingDispatcher
from app.models import (
    AuditLog,
    ConsentStatus,
    DocumentProcessingJob,
    ExtractedLabCandidate,
    MedicalDocument,
    OcrDispatchOutboxEvent,
    OutboxEventStatus,
    PatientConsent,
    ProcessingJobStatus,
    TestResult,
)
from app.services import ocr_service
from app.tasks import ocr_tasks
from tests.test_ocr import _make_text_pdf, ocr_env  # noqa: F401


def _upload_pdf(
    client: TestClient,
    token: str,
    org_id: uuid.UUID,
    patient_id: uuid.UUID,
    pdf_bytes: bytes,
    *,
    filename: str = "celery-lab.pdf",
) -> str:
    resp = client.post(
        f"/api/v1/organizations/{org_id}/patients/{patient_id}/documents",
        headers={"Authorization": f"Bearer {token}"},
        data={"document_category": "laboratory_report"},
        files={"file": (filename, pdf_bytes, "application/pdf")},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _configure_eager_celery_env(monkeypatch: pytest.MonkeyPatch, env: dict) -> None:
    """Wire API & Celery task execution to share the isolated test SQLite session factory."""
    monkeypatch.setenv("OCR_PROCESSING_BACKEND", "celery_redis")
    monkeypatch.setenv("CELERY_TASK_ALWAYS_EAGER", "true")
    monkeypatch.setenv("CELERY_BROKER_URL", "memory://")
    monkeypatch.setenv("CELERY_TASK_RETRY_BACKOFF_SECONDS", "5")
    monkeypatch.setenv("CELERY_TASK_RETRY_BACKOFF_MAX_SECONDS", "60")
    monkeypatch.setenv("CELERY_TASK_MAX_RETRIES", "2")
    get_settings.cache_clear()

    SessionFactory = env["session_factory"]

    def _patched_execute_ocr(job_id: uuid.UUID, **kwargs):
        kwargs["session_factory"] = SessionFactory
        kwargs["settings"] = get_settings()
        return ocr_service.execute_ocr_processing_job(job_id, **kwargs)

    def _patched_mark_timeout(job_id: uuid.UUID, **kwargs):
        kwargs["session_factory"] = SessionFactory
        return ocr_service.mark_ocr_job_timed_out(job_id, **kwargs)

    def _patched_mark_max_retries(job_id: uuid.UUID, **kwargs):
        kwargs["session_factory"] = SessionFactory
        return ocr_service.mark_ocr_job_max_retries_exceeded(job_id, **kwargs)

    monkeypatch.setattr(ocr_tasks, "get_settings", get_settings)
    monkeypatch.setattr(ocr_tasks, "execute_ocr_processing_job", _patched_execute_ocr)
    monkeypatch.setattr(ocr_tasks, "mark_ocr_job_timed_out", _patched_mark_timeout)
    monkeypatch.setattr(ocr_tasks, "mark_ocr_job_max_retries_exceeded", _patched_mark_max_retries)


def test_celery_app_registration_and_zero_phi_settings() -> None:
    """Verify Celery task registration, acks_late, and result-backend PHI isolation."""
    assert "labsense.ocr.process_document" in celery_app.tasks
    assert celery_app.conf.task_ignore_result is True
    assert celery_app.conf.task_store_errors_even_if_ignored is False
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.task_reject_on_worker_lost is True
    assert celery_app.conf.worker_prefetch_multiplier == 1

    # Production must disallow local_thread_pool and non-redis brokers.
    with pytest.raises(ValidationError):
        Settings(
            environment="production",
            auth_jwt_secret="x" * 40,
            cors_origins=["https://app.example.org"],
            ocr_processing_backend="local_thread_pool",
        )

    with pytest.raises(ValidationError):
        Settings(
            environment="production",
            auth_jwt_secret="x" * 40,
            cors_origins=["https://app.example.org"],
            ocr_processing_backend="celery_redis",
            celery_broker_url="memory://",
        )

    staging_valid = Settings(
        environment="staging",
        auth_jwt_secret="x" * 40,
        cors_origins=["https://app.example.org"],
        ocr_processing_backend="celery_redis",
        celery_broker_url="redis://redis:6379/0",
    )
    assert staging_valid.effective_ocr_processing_backend == "celery_redis"


def test_celery_dispatcher_sends_only_job_id_and_zero_phi(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure Celery broker messages contain solely opaque `job_id` UUID strings."""
    settings = Settings(
        environment="test",
        ocr_processing_backend="celery_redis",
        celery_broker_url="memory://",
    )
    dispatcher = CeleryRedisProcessingDispatcher(settings=settings)
    fake_app = create_celery_app(settings)
    captured: dict[str, object] = {}

    def _fake_send_task(name, *, args, task_id, queue, ignore_result):
        captured["name"] = name
        captured["args"] = args
        captured["task_id"] = task_id
        captured["queue"] = queue
        captured["ignore_result"] = ignore_result
        res = MagicMock()
        res.id = task_id
        return res

    monkeypatch.setattr(fake_app, "send_task", _fake_send_task)
    monkeypatch.setattr(dispatcher, "_resolve_celery_app", lambda: fake_app)

    job_id = uuid.uuid4()
    task_id = str(uuid.uuid4())
    result = dispatcher.dispatch(
        job_id=job_id,
        worker_fn=lambda _id: None,
        task_id=task_id,
        queue_name="ocr_processing",
    )

    assert captured["name"] == "labsense.ocr.process_document"
    assert captured["args"] == [str(job_id)]
    assert len(captured["args"]) == 1  # type: ignore[arg-type]
    assert captured["task_id"] == task_id
    assert captured["ignore_result"] is True
    assert result.backend_name == "celery_redis"
    assert result.task_id == task_id


def test_celery_eager_ocr_end_to_end_without_auto_confirmation(
    ocr_env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Eager Celery execution runs full OCR + candidate parsing and never auto-confirms results."""
    _configure_eager_celery_env(monkeypatch, ocr_env)
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doctor_token = ocr_env["doctor_token"]

    pdf_bytes = _make_text_pdf(
        [
            "Patient Lab Report",
            "Hemoglobin: 14.1 g/dL Reference Range: 13.0 - 17.0",
            "Platelet Count: 245 K/uL Reference Range: 150 - 400",
        ]
    )
    doc_id = _upload_pdf(client, doctor_token, org_a.id, patient.id, pdf_bytes)

    proc_resp = client.post(
        f"/api/v1/documents/{doc_id}/process",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert proc_resp.status_code == 202
    job_payload = proc_resp.json()
    assert job_payload["dispatcher_backend"] == "celery_redis"
    assert job_payload["queue_name"] == "ocr_processing"
    assert job_payload["celery_task_id"]
    assert job_payload["status"] == "completed"
    assert job_payload["processing_duration_ms"] is not None
    assert job_payload["processing_duration_ms"] >= 0

    with SessionFactory() as db:
        candidates = list(
            db.scalars(
                select(ExtractedLabCandidate).where(
                    ExtractedLabCandidate.document_id == uuid.UUID(doc_id)
                )
            ).all()
        )
        assert len(candidates) >= 2
        confirmed = list(db.scalars(select(TestResult)).all())
        assert confirmed == []


def test_transactional_outbox_recovers_from_redis_outage_and_exhaustion(
    ocr_env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Outbox persists atomically on broker outage, auto-recovers via relay, or fails at cap."""
    _configure_eager_celery_env(monkeypatch, ocr_env)
    monkeypatch.setenv("CELERY_TASK_ALWAYS_EAGER", "false")
    monkeypatch.setenv("OCR_OUTBOX_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("OCR_OUTBOX_RETRY_BACKOFF_SECONDS", "1")
    get_settings.cache_clear()

    def _boom_send_task(*_args, **_kwargs):
        raise RedisConnectionError("Redis offline")

    orig_send_task = celery_app.send_task
    monkeypatch.setattr(celery_app, "send_task", _boom_send_task)

    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doctor_token = ocr_env["doctor_token"]

    doc_id = _upload_pdf(
        client,
        doctor_token,
        org_a.id,
        patient.id,
        _make_text_pdf(["Hemoglobin: 13.8 g/dL"]),
    )

    resp = client.post(
        f"/api/v1/documents/{doc_id}/process",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert resp.status_code == 202
    payload = resp.json()
    assert payload["status"] == "queued"
    assert payload["processing_stage"] == "awaiting_broker_relay"
    assert payload["last_error_category"] == "broker_unavailable"
    job_id = uuid.UUID(payload["id"])

    with SessionFactory() as db:
        outbox = db.scalar(
            select(OcrDispatchOutboxEvent).where(OcrDispatchOutboxEvent.job_id == job_id)
        )
        assert outbox is not None
        assert outbox.status == OutboxEventStatus.RETRY_PENDING
        assert outbox.attempt_count == 1
        assert outbox.next_attempt_at is not None
        assert set(outbox.payload_json.keys()) == {"job_id", "celery_task_id", "queue_name"}
        assert "Hemoglobin" not in json.dumps(outbox.payload_json)
        assert patient.full_name not in json.dumps(outbox.payload_json)

        # Simulate elapsed backoff before recovery attempt 2.
        outbox.next_attempt_at = datetime.now(UTC) - timedelta(seconds=5)
        db.commit()

    # Case A: Redis recovers before attempt #2 -> outbox relay endpoint publishes & completes!
    monkeypatch.setattr(celery_app, "send_task", orig_send_task)
    _configure_eager_celery_env(monkeypatch, ocr_env)
    relay_resp = client.post(
        "/api/v1/ocr/outbox/publish",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert relay_resp.status_code == 200
    assert relay_resp.json()["published_job_ids"] == [str(job_id)]

    with SessionFactory() as db:
        recovered_job = db.get(DocumentProcessingJob, job_id)
        recovered_ob = db.scalar(
            select(OcrDispatchOutboxEvent).where(OcrDispatchOutboxEvent.job_id == job_id)
        )
        assert recovered_job is not None and recovered_job.status == ProcessingJobStatus.COMPLETED
        assert recovered_ob is not None and recovered_ob.status == OutboxEventStatus.PUBLISHED
        assert recovered_ob.attempt_count == 2
        assert recovered_ob.published_at is not None

    # Case B: Broker stays dead past max_attempts=2 -> fails closed, then manual retry works!
    monkeypatch.setenv("CELERY_TASK_ALWAYS_EAGER", "false")
    get_settings.cache_clear()
    monkeypatch.setattr(celery_app, "send_task", _boom_send_task)
    doc_id_2 = _upload_pdf(
        client,
        doctor_token,
        org_a.id,
        patient.id,
        _make_text_pdf(["Platelet Count: 230 K/uL"]),
    )
    resp2 = client.post(
        f"/api/v1/documents/{doc_id_2}/process",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert resp2.status_code == 202
    failed_job_id = uuid.UUID(resp2.json()["id"])

    with SessionFactory() as db:
        ob2 = db.scalar(
            select(OcrDispatchOutboxEvent).where(
                OcrDispatchOutboxEvent.job_id == failed_job_id
            )
        )
        assert ob2 is not None
        ob2.next_attempt_at = datetime.now(UTC) - timedelta(seconds=5)
        db.commit()

    relay_resp2 = client.post(
        "/api/v1/ocr/outbox/publish",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert relay_resp2.status_code == 200
    assert relay_resp2.json()["failed_job_ids"] == [str(failed_job_id)]

    with SessionFactory() as db:
        job2 = db.get(DocumentProcessingJob, failed_job_id)
        ob2 = db.scalar(
            select(OcrDispatchOutboxEvent).where(
                OcrDispatchOutboxEvent.job_id == failed_job_id
            )
        )
        assert job2 is not None and job2.status == ProcessingJobStatus.FAILED
        assert job2.error_code == "broker_unavailable"
        assert ob2 is not None and ob2.status == OutboxEventStatus.FAILED

    monkeypatch.setattr(celery_app, "send_task", orig_send_task)
    _configure_eager_celery_env(monkeypatch, ocr_env)
    retry_resp = client.post(
        f"/api/v1/ocr/jobs/{failed_job_id}/retry",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert retry_resp.status_code == 202
    assert retry_resp.json()["status"] == "completed"


def test_worker_unavailable_durability_across_process_boundary(
    ocr_env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When workers are offline, job persists QUEUED in DB and completes once worker runs later."""
    _configure_eager_celery_env(monkeypatch, ocr_env)
    monkeypatch.setenv("CELERY_TASK_ALWAYS_EAGER", "false")
    get_settings.cache_clear()

    dispatched_task_ids: list[str] = []

    def _capture_send_task(name, *, args, task_id, queue, ignore_result):
        dispatched_task_ids.append(args[0])
        res = MagicMock()
        res.id = task_id
        return res

    orig_send_task = celery_app.send_task
    monkeypatch.setattr(celery_app, "send_task", _capture_send_task)

    client: TestClient = ocr_env["client"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doctor_token = ocr_env["doctor_token"]

    doc_id = _upload_pdf(
        client,
        doctor_token,
        org_a.id,
        patient.id,
        _make_text_pdf(["WBC Count: 6.4 K/uL"]),
    )
    resp = client.post(
        f"/api/v1/documents/{doc_id}/process",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "queued"
    queued_job_id = resp.json()["id"]
    assert dispatched_task_ids == [queued_job_id]

    # Duplicate request while queued must still fail cleanly with 409!
    dup_resp = client.post(
        f"/api/v1/documents/{doc_id}/process",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert dup_resp.status_code == 409

    # Worker later starts up and executes the queued job by ID.
    monkeypatch.setattr(celery_app, "send_task", orig_send_task)
    _configure_eager_celery_env(monkeypatch, ocr_env)
    ocr_tasks.process_document_ocr.apply(args=[queued_job_id]).get()

    status_resp = client.get(
        f"/api/v1/documents/{doc_id}/processing",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert status_resp.status_code == 200
    assert status_resp.json()["status"] == "completed"


def test_transient_retry_with_exponential_backoff_and_max_retries(
    ocr_env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transient errors trigger exponential backoff retries; exhausting max retries fails closed."""
    _configure_eager_celery_env(monkeypatch, ocr_env)
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doctor_token = ocr_env["doctor_token"]

    # Case 1: Fail twice transiently then succeed on attempt #3.
    doc_id = _upload_pdf(
        client,
        doctor_token,
        org_a.id,
        patient.id,
        _make_text_pdf(["Hemoglobin: 15.0 g/dL"]),
    )
    attempts = {"count": 0}
    orig_extract = ocr_service.extract_document_text

    def _flaky_extract(**kwargs):
        attempts["count"] += 1
        if attempts["count"] <= 2:
            raise TransientOcrProcessingError("Transient OCR I/O hiccup")
        return orig_extract(**kwargs)

    monkeypatch.setattr(ocr_service, "extract_document_text", _flaky_extract)

    resp = client.post(
        f"/api/v1/documents/{doc_id}/process",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert resp.status_code == 202
    assert attempts["count"] == 3
    assert resp.json()["status"] == "completed"
    assert resp.json()["retry_count"] == 2

    with SessionFactory() as db:
        retry_audits = list(
            db.scalars(
                select(AuditLog).where(AuditLog.action == "ocr_processing_retry_scheduled")
            ).all()
        )
        assert len(retry_audits) == 2
        countdowns = [a.metadata_json["countdown_seconds"] for a in retry_audits]
        assert countdowns == [5, 10]

    # Case 2: Always raise transient error -> exhausts CELERY_TASK_MAX_RETRIES=2 cleanly.
    doc_id_2 = _upload_pdf(
        client,
        doctor_token,
        org_a.id,
        patient.id,
        _make_text_pdf(["Platelet Count: 210 K/uL"]),
    )
    monkeypatch.setattr(
        ocr_service,
        "extract_document_text",
        lambda **_kw: (_ for _ in ()).throw(TransientOcrProcessingError("Persistent outage")),
    )
    resp_2 = client.post(
        f"/api/v1/documents/{doc_id_2}/process",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert resp_2.status_code == 202
    payload_2 = resp_2.json()
    assert payload_2["status"] == "failed"
    assert payload_2["error_code"] == "max_retries_exceeded"
    assert payload_2["last_error_category"] == "max_retries_exceeded"
    assert payload_2["retry_count"] == 2


def test_permanent_errors_never_retry_and_timeout_persists_cleanly(
    ocr_env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Corrupted files, revoked consent, and soft time limits fail closed without retrying."""
    _configure_eager_celery_env(monkeypatch, ocr_env)
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    consent = ocr_env["consent"]
    doctor_token = ocr_env["doctor_token"]

    # 1. Corrupted document extraction -> fails closed immediately (retry_count=0).
    doc_corrupt = _upload_pdf(
        client,
        doctor_token,
        org_a.id,
        patient.id,
        _make_text_pdf(["Hemoglobin: 12.1 g/dL"]),
    )
    calls = {"n": 0}

    def _corrupt_extract(**_kw):
        calls["n"] += 1
        raise OcrExtractionError("corrupted_file", "Corrupted PDF stream.")

    monkeypatch.setattr(ocr_service, "extract_document_text", _corrupt_extract)
    resp = client.post(
        f"/api/v1/documents/{doc_corrupt}/process",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert resp.status_code == 202
    assert calls["n"] == 1
    assert resp.json()["status"] == "failed"
    assert resp.json()["error_code"] == "corrupted_file"
    assert resp.json()["retry_count"] == 0

    # 2. SoftTimeLimitExceeded -> marks ocr_timeout immediately without leaking PHI.
    doc_timeout = _upload_pdf(
        client,
        doctor_token,
        org_a.id,
        patient.id,
        _make_text_pdf(["Hemoglobin: 14.0 g/dL"]),
    )
    monkeypatch.setattr(
        ocr_service,
        "extract_document_text",
        lambda **_kw: (_ for _ in ()).throw(SoftTimeLimitExceeded()),
    )
    resp_timeout = client.post(
        f"/api/v1/documents/{doc_timeout}/process",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert resp_timeout.status_code == 202
    t_payload = resp_timeout.json()
    assert t_payload["status"] == "failed"
    assert t_payload["processing_stage"] == "timed_out"
    assert t_payload["error_code"] == "ocr_timeout"
    assert t_payload["last_error_category"] == "timeout"

    # 3. Consent revocation mid-flight -> fails closed immediately before candidate persistence.
    doc_revoked = _upload_pdf(
        client,
        doctor_token,
        org_a.id,
        patient.id,
        _make_text_pdf(["Hemoglobin: 13.3 g/dL"]),
    )
    orig_parse = ocr_service.parse_lab_candidates_from_pages
    from app.core.ocr_engine import extract_document_text as real_extract_fn

    monkeypatch.setattr(ocr_service, "extract_document_text", real_extract_fn)

    def _revoke_during_parse(pages):
        with SessionFactory() as inner_db:
            c = inner_db.get(PatientConsent, consent.id)
            assert c is not None
            c.status = ConsentStatus.REVOKED
            c.revoked_at = datetime.now(UTC)
            inner_db.commit()
        return orig_parse(pages)

    monkeypatch.setattr(ocr_service, "parse_lab_candidates_from_pages", _revoke_during_parse)
    resp_revoked = client.post(
        f"/api/v1/documents/{doc_revoked}/process",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert resp_revoked.status_code == 202
    assert resp_revoked.json()["status"] == "failed"
    assert resp_revoked.json()["error_code"] == "consent_or_access_revoked"
    with SessionFactory() as db:
        cands = list(
            db.scalars(
                select(ExtractedLabCandidate).where(
                    ExtractedLabCandidate.document_id == uuid.UUID(doc_revoked)
                )
            ).all()
        )
        assert cands == []


def test_task_idempotency_guards_already_finalized_jobs(
    ocr_env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Re-delivering an already COMPLETED job_id must not re-run OCR or duplicate candidates."""
    _configure_eager_celery_env(monkeypatch, ocr_env)
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doctor_token = ocr_env["doctor_token"]

    doc_id = _upload_pdf(
        client,
        doctor_token,
        org_a.id,
        patient.id,
        _make_text_pdf(["Hemoglobin: 14.5 g/dL"]),
    )
    resp = client.post(
        f"/api/v1/documents/{doc_id}/process",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    job_id = resp.json()["id"]
    assert resp.json()["status"] == "completed"

    with SessionFactory() as db:
        before_count = len(
            list(
                db.scalars(
                    select(ExtractedLabCandidate).where(
                        ExtractedLabCandidate.document_id == uuid.UUID(doc_id)
                    )
                ).all()
            )
        )

    # Simulate duplicate Celery delivery for the completed job.
    monkeypatch.setattr(
        ocr_service,
        "extract_document_text",
        lambda **_kw: (_ for _ in ()).throw(AssertionError("Should not re-run OCR!")),
    )
    result = ocr_tasks.process_document_ocr.apply(args=[job_id]).get()
    assert result == "executed"

    with SessionFactory() as db:
        after_count = len(
            list(
                db.scalars(
                    select(ExtractedLabCandidate).where(
                        ExtractedLabCandidate.document_id == uuid.UUID(doc_id)
                    )
                ).all()
            )
        )
    assert after_count == before_count


def test_operations_endpoint_rbac_zero_phi_and_stalled_recovery(
    ocr_env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Operational telemetry & stalled recovery enforce org/role guards with zero PHI."""
    _configure_eager_celery_env(monkeypatch, ocr_env)
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    org_b = ocr_env["org_b"]
    patient = ocr_env["patient"]
    doctor_token = ocr_env["doctor_token"]
    viewer_token = ocr_env["viewer_token"]
    patient_token = ocr_env["patient_token"]
    org_b_token = ocr_env["other_doc_token"]

    doc_id = _upload_pdf(
        client,
        doctor_token,
        org_a.id,
        patient.id,
        _make_text_pdf(["Hemoglobin: 13.7 g/dL"]),
    )
    # Insert a stalled queued job older than cutoff cleanly into DB for Org A.
    stalled_doc_id = _upload_pdf(
        client,
        doctor_token,
        org_a.id,
        patient.id,
        _make_text_pdf(["Glucose Fasting: 92 mg/dL"]),
    )
    with SessionFactory() as db:
        doc_obj = db.get(MedicalDocument, uuid.UUID(stalled_doc_id))
        assert doc_obj is not None
        stalled_job = DocumentProcessingJob(
            document_id=doc_obj.id,
            organization_id=org_a.id,
            patient_id=patient.id,
            requested_by_user_id=ocr_env["doctor"].id,
            purpose="clinical_review",
            status=ProcessingJobStatus.RUNNING,
            processing_stage="running_ocr",
            dispatcher_backend="celery_redis",
            queue_name="ocr_processing",
            celery_task_id="stalled-task-123",
            created_at=datetime.now(UTC) - timedelta(hours=1),
            started_at=datetime.now(UTC) - timedelta(hours=1),
        )
        db.add(stalled_job)
        db.commit()
        stalled_job_id = stalled_job.id

    # Completed normal job too.
    client.post(
        f"/api/v1/documents/{doc_id}/process",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )

    # RBAC denials: VIEWER, PATIENT, and cross-tenant Org B blocked.
    for denied_token in (viewer_token, patient_token):
        r = client.get(
            "/api/v1/ocr/operations",
            headers={
                "Authorization": f"Bearer {denied_token}",
                "X-Organization-ID": str(org_a.id),
            },
        )
        assert r.status_code == 403

    r_cross = client.get(
        "/api/v1/ocr/operations",
        headers={"Authorization": f"Bearer {org_b_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert r_cross.status_code == 403

    # Authorized doctor gets operational telemetry with zero PHI.
    ops_resp = client.get(
        "/api/v1/ocr/operations",
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert ops_resp.status_code == 200
    ops = ops_resp.json()
    assert ops["completed_count"] == 1
    assert ops["running_count"] == 1
    assert ops["stalled_count"] == 1
    serialized_ops = json.dumps(ops)
    assert "Hemoglobin" not in serialized_ops
    assert "Glucose" not in serialized_ops
    assert patient.full_name not in serialized_ops

    # Cross-tenant Org B cannot recover or see Org A stalled jobs.
    org_b_rec = client.post(
        "/api/v1/ocr/jobs/recover-stalled",
        json={"stalled_after_seconds": 60, "requeue": False},
        headers={"Authorization": f"Bearer {org_b_token}", "X-Organization-ID": str(org_b.id)},
    )
    assert org_b_rec.status_code == 200
    assert org_b_rec.json()["recovered_job_ids"] == []

    # Org A recovers stalled job and re-queues cleanly via Celery eager execution.
    rec_resp = client.post(
        "/api/v1/ocr/jobs/recover-stalled",
        json={"stalled_after_seconds": 60, "requeue": True},
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert rec_resp.status_code == 200
    rec_data = rec_resp.json()
    assert rec_data["recovered_job_ids"] == [str(stalled_job_id)]
    assert len(rec_data["requeued_job_ids"]) == 1

    with SessionFactory() as db:
        recovered_row = db.get(DocumentProcessingJob, stalled_job_id)
        assert recovered_row is not None
        assert recovered_row.status == ProcessingJobStatus.FAILED
        assert recovered_row.error_code == "stalled_job_recovered"
        assert recovered_row.last_error_category == "stalled_worker_lost"
        new_job = db.get(DocumentProcessingJob, uuid.UUID(rec_data["requeued_job_ids"][0]))
        assert new_job is not None
        assert new_job.status == ProcessingJobStatus.COMPLETED


def test_crash_between_commit_and_publish_active_lease_and_expired_lease_recovery(
    ocr_env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify pending outbox recovery after post-commit crash, lease dedup, and outbox RBAC."""
    _configure_eager_celery_env(monkeypatch, ocr_env)
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doctor_token = ocr_env["doctor_token"]
    viewer_token = ocr_env["viewer_token"]
    patient_token = ocr_env["patient_token"]
    other_doc_token = ocr_env["other_doc_token"]

    doc_id = _upload_pdf(
        client,
        doctor_token,
        org_a.id,
        patient.id,
        _make_text_pdf(["Hemoglobin: 14.9 g/dL"]),
    )

    # Simulate backend crash immediately after committing job + PENDING outbox before Redis push.
    with SessionFactory() as db:
        doc_obj = db.get(MedicalDocument, uuid.UUID(doc_id))
        assert doc_obj is not None
        job = DocumentProcessingJob(
            id=uuid.uuid4(),
            document_id=doc_obj.id,
            organization_id=org_a.id,
            patient_id=patient.id,
            requested_by_user_id=ocr_env["doctor"].id,
            purpose="clinical_review",
            status=ProcessingJobStatus.QUEUED,
            processing_stage="queued",
            celery_task_id=str(uuid.uuid4()),
            dispatcher_backend="celery_redis",
            queue_name="ocr_processing",
            created_at=datetime.now(UTC) - timedelta(minutes=10),
        )
        outbox = OcrDispatchOutboxEvent(
            job_id=job.id,
            organization_id=org_a.id,
            event_type="ocr.dispatch_requested",
            destination_queue="ocr_processing",
            celery_task_id=job.celery_task_id or str(uuid.uuid4()),
            payload_json={
                "job_id": str(job.id),
                "celery_task_id": job.celery_task_id,
                "queue_name": "ocr_processing",
            },
            status=OutboxEventStatus.PENDING,
            attempt_count=0,
            max_attempts=5,
            next_attempt_at=datetime.now(UTC) - timedelta(minutes=10),
        )
        db.add_all([job, outbox])
        db.commit()
        crash_job_id = job.id

    # RBAC check on /ocr/outbox/publish: VIEWER, PATIENT, cross-tenant blocked!
    for denied in (viewer_token, patient_token, other_doc_token):
        r = client.post(
            "/api/v1/ocr/outbox/publish",
            headers={"Authorization": f"Bearer {denied}", "X-Organization-ID": str(org_a.id)},
        )
        assert r.status_code == 403

    # Stalled recovery with requeue=True republishes unpublished outbox without failing job!
    rec = client.post(
        "/api/v1/ocr/jobs/recover-stalled",
        json={"stalled_after_seconds": 60, "requeue": True},
        headers={"Authorization": f"Bearer {doctor_token}", "X-Organization-ID": str(org_a.id)},
    )
    assert rec.status_code == 200
    assert rec.json()["republished_outbox_job_ids"] == [str(crash_job_id)]
    assert rec.json()["recovered_job_ids"] == []

    # Active lease prevents duplicate concurrent delivery from running OCR a second time!
    with SessionFactory() as db:
        j_row = db.get(DocumentProcessingJob, crash_job_id)
        assert j_row is not None
        assert j_row.status == ProcessingJobStatus.COMPLETED
        j_row.status = ProcessingJobStatus.RUNNING
        j_row.execution_lease_expires_at = datetime.now(UTC) + timedelta(seconds=60)
        db.commit()

    monkeypatch.setattr(
        ocr_service,
        "extract_document_text",
        lambda **_kw: (_ for _ in ()).throw(AssertionError("Active lease must skip duplicate!")),
    )
    ocr_tasks.process_document_ocr.apply(args=[str(crash_job_id)]).get()
