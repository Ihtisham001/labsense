"""Celery application configuration, durability controls, and worker lifecycle hooks."""

from celery import Celery
from celery.signals import worker_process_init, worker_shutdown, worker_shutting_down

from app.core.config import Settings, get_settings
from app.core.database import engine
from app.core.logging import configure_logging, get_logger

logger = get_logger(__name__)


def create_celery_app(settings: Settings | None = None) -> Celery:
    """Create and configure the LabSense Celery application with zero PHI in Redis."""
    active_settings = settings or get_settings()

    app = Celery(
        "labsense",
        broker=active_settings.celery_broker_url,
        backend=active_settings.celery_result_backend,
        include=[
            "app.tasks.ocr_tasks",
            "app.tasks.maintenance_tasks",
            "app.tasks.integration_tasks",
            "app.tasks.inbound_fhir_tasks",
        ],
    )

    visibility_timeout = max(active_settings.celery_task_time_limit_seconds * 4, 300)
    app.conf.update(
        task_default_queue=active_settings.celery_task_default_queue,
        task_routes={
            "labsense.ocr.process_document": {
                "queue": active_settings.celery_task_default_queue
            },
            "labsense.maintenance.run_retention_cleanup": {
                "queue": active_settings.celery_task_default_queue
            },
            "labsense.integration.execute_outbound_transfer": {
                "queue": active_settings.celery_task_default_queue
            },
            "labsense.integration.process_inbound_fhir": {
                "queue": active_settings.celery_task_default_queue
            },
        },
        beat_schedule={
            "retention-cleanup-periodic": {
                "task": "labsense.maintenance.run_retention_cleanup",
                "schedule": float(active_settings.maintenance_cleanup_interval_seconds),
            }
        },
        # PostgreSQL (`document_processing_jobs`) is the authoritative job state store;
        # keep Redis purely for lightweight job-ID queue dispatch with zero PHI payloads.
        task_ignore_result=True,
        task_store_errors_even_if_ignored=False,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_cancel_long_running_tasks_on_connection_loss=True,
        worker_prefetch_multiplier=1,
        worker_concurrency=active_settings.celery_worker_concurrency,
        worker_send_task_events=True,
        task_send_sent_event=True,
        task_always_eager=active_settings.celery_task_always_eager,
        task_eager_propagates=False,
        task_soft_time_limit=active_settings.celery_task_soft_time_limit_seconds,
        task_time_limit=active_settings.celery_task_time_limit_seconds,
        broker_connection_retry_on_startup=True,
        broker_heartbeat=10,
        broker_connection_timeout=active_settings.celery_broker_connection_timeout,
        broker_transport_options={
            "visibility_timeout": visibility_timeout,
            "socket_connect_timeout": active_settings.celery_broker_connection_timeout,
            "socket_timeout": active_settings.celery_broker_connection_timeout,
        },
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        timezone="UTC",
        enable_utc=True,
        worker_hijack_root_logger=False,
    )
    return app


celery_app = create_celery_app()


@worker_process_init.connect
def _on_worker_process_init(**_kwargs: object) -> None:
    """Initialize structured JSON logging and reset DB connection pools after fork."""
    settings = get_settings()
    configure_logging(settings.log_level)
    engine.dispose()
    logger.info(
        "Celery OCR worker process initialized",
        extra={"extra_data": {"environment": settings.environment}},
    )


@worker_shutting_down.connect
def _on_worker_shutting_down(
    sig: str | None = None, how: str | None = None, **_kwargs: object
) -> None:
    """Log graceful worker shutdown initiation without emitting PHI."""
    logger.info(
        "Celery OCR worker initiating graceful shutdown",
        extra={"extra_data": {"signal": sig, "shutdown_mode": how}},
    )


@worker_shutdown.connect
def _on_worker_shutdown(**_kwargs: object) -> None:
    """Dispose SQLAlchemy pooled connections cleanly when worker exits."""
    engine.dispose()
    logger.info("Celery OCR worker shutdown complete")
