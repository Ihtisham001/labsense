"""Celery task for durable, PHI-free inbound FHIR quarantine staging."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from celery import Task, shared_task
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy.exc import OperationalError

import app.core.celery_app  # noqa: F401
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.exceptions import TransientIntegrationError
from app.core.logging import get_logger
from app.models.inbound_fhir import InboundIngestionStatus
from app.repositories.inbound_fhir_repository import InboundFhirRepository
from app.services.inbound_fhir_service import process_inbound_fhir_job

logger = get_logger(__name__)


@shared_task(
    bind=True,
    name="labsense.integration.process_inbound_fhir",
    acks_late=True,
    reject_on_worker_lost=True,
    ignore_result=True,
)
def process_inbound_fhir_task(self: Task, job_id: str) -> str:
    """Process a quarantined inbound FHIR job using opaque ``job_id`` only (zero PHI)."""
    try:
        parsed_id = uuid.UUID(str(job_id))
    except ValueError:
        logger.error(
            "Invalid inbound FHIR job UUID passed to Celery task",
            extra={"extra_data": {"celery_task_id": getattr(self.request, "id", None)}},
        )
        return "invalid_inbound_job_id"

    settings = get_settings()
    task_id = getattr(self.request, "id", None)
    try:
        process_inbound_fhir_job(
            parsed_id,
            settings=settings,
            celery_task_id=str(task_id) if task_id else None,
            allow_retry=True,
        )
        return "processed"
    except SoftTimeLimitExceeded:
        with SessionLocal() as db:
            job = InboundFhirRepository(db).get_job_for_update(parsed_id)
            if job is not None and job.status not in {
                InboundIngestionStatus.QUARANTINED,
                InboundIngestionStatus.AWAITING_REVIEW,
                InboundIngestionStatus.APPROVED,
            }:
                job.status = InboundIngestionStatus.FAILED
                job.last_error_category = "worker_timeout"
                job.last_error_message_safe = (
                    "Inbound quarantine processing exceeded soft time limit."
                )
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
            job = InboundFhirRepository(db).get_job_for_update(parsed_id)
            if job is not None:
                job.status = InboundIngestionStatus.FAILED
                job.last_error_category = exc.error_category
                job.last_error_message_safe = str(exc)[:500]
                job.completed_at = datetime.now(UTC)
                db.commit()
        return "max_retries_exceeded"
    except OperationalError as exc:
        retries = int(getattr(self.request, "retries", 0) or 0)
        max_retries = settings.inbound_fhir_max_retries
        logger.warning(
            "Database unavailable during inbound FHIR task; scheduling retry",
            extra={
                "extra_data": {
                    "job_id": str(parsed_id),
                    "retry": retries,
                    "max_retries": max_retries,
                    "error_type": type(exc).__name__,
                }
            },
        )
        if retries < max_retries:
            raise self.retry(
                exc=exc,
                countdown=min(30, 2**retries),
                max_retries=max_retries,
            ) from exc
        with SessionLocal() as db:
            job = InboundFhirRepository(db).get_job_for_update(parsed_id)
            if job is not None and job.status not in {
                InboundIngestionStatus.QUARANTINED,
                InboundIngestionStatus.AWAITING_REVIEW,
                InboundIngestionStatus.APPROVED,
                InboundIngestionStatus.REJECTED,
            }:
                job.status = InboundIngestionStatus.FAILED
                job.last_error_category = "database_unavailable"
                job.last_error_message_safe = (
                    "Inbound FHIR task exceeded database availability retries."
                )
                job.completed_at = datetime.now(UTC)
                db.commit()
        raise
    except Exception as exc:
        with SessionLocal() as db:
            job = InboundFhirRepository(db).get_job_for_update(parsed_id)
            if job is not None and job.status not in {
                InboundIngestionStatus.QUARANTINED,
                InboundIngestionStatus.AWAITING_REVIEW,
                InboundIngestionStatus.APPROVED,
                InboundIngestionStatus.REJECTED,
            }:
                job.status = InboundIngestionStatus.FAILED
                job.last_error_category = type(exc).__name__[:64]
                job.last_error_message_safe = (
                    "Unexpected error interrupted inbound FHIR staging task."
                )
                job.completed_at = datetime.now(UTC)
                db.commit()
        raise
