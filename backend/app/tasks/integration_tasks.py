"""Celery task for durable, PHI-free outbound FHIR integration transfers."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from celery import Task, shared_task
from celery.exceptions import SoftTimeLimitExceeded

import app.core.celery_app  # noqa: F401
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.exceptions import TransientIntegrationError
from app.core.logging import get_logger
from app.models.integration import OutboundTransferStatus
from app.repositories.integration_repository import IntegrationRepository
from app.services.integration_service import execute_outbound_transfer_job

logger = get_logger(__name__)


@shared_task(
    bind=True,
    name="labsense.integration.execute_outbound_transfer",
    acks_late=True,
    reject_on_worker_lost=True,
    ignore_result=True,
)
def execute_outbound_fhir_transfer_task(self: Task, transfer_job_id: str) -> str:
    """Execute one outbound FHIR transfer using PostgreSQL as authoritative state.

    Celery payloads contain ONLY the opaque ``transfer_job_id`` UUID — zero PHI,
    FHIR JSON payloads, or OAuth tokens are ever written to Redis queues.
    """
    try:
        parsed_id = uuid.UUID(str(transfer_job_id))
    except ValueError:
        logger.error(
            "Invalid outbound transfer UUID passed to Celery task",
            extra={"extra_data": {"celery_task_id": getattr(self.request, "id", None)}},
        )
        return "invalid_transfer_job_id"

    settings = get_settings()
    task_id = getattr(self.request, "id", None)
    try:
        execute_outbound_transfer_job(
            parsed_id,
            settings=settings,
            celery_task_id=str(task_id) if task_id else None,
            allow_retry=True,
        )
        return "executed"
    except SoftTimeLimitExceeded:
        with SessionLocal() as db:
            job = IntegrationRepository(db).get_transfer_job_for_update(parsed_id)
            if job is not None and job.status != OutboundTransferStatus.COMPLETED:
                job.status = OutboundTransferStatus.FAILED
                job.last_error_category = "worker_timeout"
                job.last_error_message_safe = "Outbound transfer task exceeded soft time limit."
                job.completed_at = datetime.now(UTC)
                db.commit()
        return "timed_out"
    except TransientIntegrationError as exc:
        retries = int(getattr(self.request, "retries", 0) or 0)
        if retries < exc.max_retries:
            raise self.retry(
                exc=exc,
                countdown=exc.retry_countdown,
                max_retries=exc.max_retries,
            ) from exc
        with SessionLocal() as db:
            job = IntegrationRepository(db).get_transfer_job_for_update(parsed_id)
            if job is not None:
                job.status = OutboundTransferStatus.FAILED
                job.last_error_category = exc.error_category
                job.last_error_message_safe = str(exc)[:500]
                job.completed_at = datetime.now(UTC)
                db.commit()
        return "max_retries_exceeded"
    except Exception as exc:
        with SessionLocal() as db:
            job = IntegrationRepository(db).get_transfer_job_for_update(parsed_id)
            if job is not None and job.status not in {
                OutboundTransferStatus.COMPLETED,
                OutboundTransferStatus.CANCELLED,
            }:
                job.status = OutboundTransferStatus.FAILED
                job.last_error_category = type(exc).__name__[:64]
                job.last_error_message_safe = (
                    "Unexpected error interrupted outbound FHIR transfer task."
                )
                job.completed_at = datetime.now(UTC)
                db.commit()
        raise
