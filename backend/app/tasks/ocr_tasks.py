"""Celery tasks for durable, PHI-free OCR document processing."""

import uuid

from celery import Task, shared_task
from celery.exceptions import SoftTimeLimitExceeded

import app.core.celery_app  # noqa: F401 - ensure Celery app & signals initialize on import
from app.core.config import get_settings
from app.core.exceptions import TransientOcrProcessingError
from app.core.logging import get_logger
from app.services.ocr_service import (
    execute_ocr_processing_job,
    mark_ocr_job_max_retries_exceeded,
    mark_ocr_job_timed_out,
)

logger = get_logger(__name__)


@shared_task(
    bind=True,
    name="labsense.ocr.process_document",
    acks_late=True,
    reject_on_worker_lost=True,
    ignore_result=True,
)
def process_document_ocr(self: Task, job_id: str) -> str:
    """Execute a queued OCR job by ID using PostgreSQL as authoritative state.

    Celery payloads contain only the opaque `job_id` UUID string — never patient
    identifiers, medical file contents, storage paths, or authentication tokens.
    """
    try:
        parsed_job_id = uuid.UUID(str(job_id))
    except ValueError:
        logger.error(
            "Invalid OCR job UUID passed to Celery task",
            extra={"extra_data": {"celery_task_id": getattr(self.request, "id", None)}},
        )
        return "invalid_job_id"

    settings = get_settings()
    task_id = getattr(self.request, "id", None)
    worker_hostname = getattr(self.request, "hostname", None)

    logger.info(
        "Celery OCR task starting execution",
        extra={
            "extra_data": {
                "job_id": str(parsed_job_id),
                "celery_task_id": task_id,
                "worker_hostname": worker_hostname,
                "attempt": int(getattr(self.request, "retries", 0) or 0) + 1,
            }
        },
    )

    try:
        execute_ocr_processing_job(
            parsed_job_id,
            settings=settings,
            celery_task_id=str(task_id) if task_id else None,
            worker_hostname=str(worker_hostname) if worker_hostname else None,
            allow_retry=True,
        )
        return "executed"
    except SoftTimeLimitExceeded:
        logger.warning(
            "Celery OCR task hit soft time limit",
            extra={
                "extra_data": {
                    "job_id": str(parsed_job_id),
                    "celery_task_id": task_id,
                    "worker_hostname": worker_hostname,
                }
            },
        )
        mark_ocr_job_timed_out(
            parsed_job_id,
            worker_hostname=str(worker_hostname) if worker_hostname else None,
        )
        return "timed_out"
    except TransientOcrProcessingError as exc:
        current_retries = int(getattr(self.request, "retries", 0) or 0)
        if current_retries < exc.max_retries:
            logger.warning(
                "Transient OCR processing error; scheduling Celery retry",
                extra={
                    "extra_data": {
                        "job_id": str(parsed_job_id),
                        "celery_task_id": task_id,
                        "worker_hostname": worker_hostname,
                        "retry_attempt": current_retries + 1,
                        "max_retries": exc.max_retries,
                        "countdown_seconds": exc.retry_countdown,
                        "error_category": exc.error_category,
                    }
                },
            )
            raise self.retry(
                exc=exc,
                countdown=exc.retry_countdown,
                max_retries=exc.max_retries,
            ) from exc

        logger.error(
            "OCR task exhausted maximum Celery retries",
            extra={
                "extra_data": {
                    "job_id": str(parsed_job_id),
                    "celery_task_id": task_id,
                    "worker_hostname": worker_hostname,
                    "max_retries": exc.max_retries,
                }
            },
        )
        mark_ocr_job_max_retries_exceeded(
            parsed_job_id,
            worker_hostname=str(worker_hostname) if worker_hostname else None,
        )
        return "max_retries_exceeded"
