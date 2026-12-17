"""Asynchronous background-processing dispatcher abstraction for OCR jobs.

Supports:
- `celery_redis`: Durable Redis-backed Celery queue (`labsense.ocr.process_document`), keeping
  PostgreSQL (`document_processing_jobs`) as the authoritative job state store and never
  storing PHI or file contents in Redis.
- `local_thread_pool`: Bounded in-process ThreadPoolExecutor for local development and unit
  testing when Redis/Celery workers are not running.
- `celery_unconfigured`: Fail-closed guard when staging/production omits Celery/Redis config.
"""

import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass

from fastapi import status
from kombu.exceptions import KombuError
from redis import Redis
from redis.exceptions import RedisError

from app.core.celery_app import celery_app
from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.schemas.ocr import OcrWorkerStatusResponse

logger = get_logger(__name__)

OCR_TASK_NAME = "labsense.ocr.process_document"


class BrokerDispatchError(Exception):
    """Raised when the Celery/Redis message broker is unreachable during task enqueue."""


@dataclass(frozen=True, slots=True)
class DispatchResult:
    """Metadata returned by a background job dispatcher."""

    backend_name: str
    task_id: str | None = None
    queue_name: str | None = None
    future: Future[None] | None = None


class DocumentProcessingDispatcher(ABC):
    """Queue abstraction decoupling API request threads from OCR job execution."""

    backend_name: str

    @abstractmethod
    def dispatch(
        self,
        *,
        job_id: uuid.UUID,
        worker_fn: Callable[[uuid.UUID], None],
    ) -> DispatchResult | Future[None] | None:
        """Schedule asynchronous OCR job execution and return dispatch metadata or Future."""


class LocalThreadPoolProcessingDispatcher(DocumentProcessingDispatcher):
    """Development/test thread-pool dispatcher bounded by configured worker count."""

    backend_name = "local_thread_pool"

    def __init__(self, *, max_workers: int = 2) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="labsense-ocr-worker",
        )

    def dispatch(
        self,
        *,
        job_id: uuid.UUID,
        worker_fn: Callable[[uuid.UUID], None],
        task_id: str | None = None,
        queue_name: str | None = None,
    ) -> DispatchResult:
        assigned_task_id = task_id or str(uuid.uuid4())
        future = self._executor.submit(worker_fn, job_id)
        return DispatchResult(
            backend_name=self.backend_name,
            task_id=assigned_task_id,
            queue_name=queue_name or "local_thread_pool",
            future=future,
        )

    def shutdown(self, wait: bool = True) -> None:
        self._executor.shutdown(wait=wait)


class CeleryRedisProcessingDispatcher(DocumentProcessingDispatcher):
    """Durable Celery + Redis dispatcher sending ONLY opaque `job_id` UUID strings."""

    backend_name = "celery_redis"

    def __init__(self, *, settings: Settings) -> None:
        self._settings = settings

    def _resolve_celery_app(self):
        return celery_app

    def dispatch(
        self,
        *,
        job_id: uuid.UUID,
        worker_fn: Callable[[uuid.UUID], None],
        task_id: str | None = None,
        queue_name: str | None = None,
    ) -> DispatchResult:
        # Ensure OCR task module is imported & registered before dispatch.
        from app.tasks.ocr_tasks import process_document_ocr

        assigned_task_id = task_id or str(uuid.uuid4())
        target_queue = queue_name or self._settings.celery_task_default_queue
        app = self._resolve_celery_app()

        try:
            if self._settings.celery_task_always_eager:
                # Honor eager mode explicitly with full Celery Task binding & retry semantics.
                process_document_ocr.apply(
                    args=[str(job_id)],
                    task_id=assigned_task_id,
                    throw=False,
                )
                return DispatchResult(
                    backend_name=self.backend_name,
                    task_id=assigned_task_id,
                    queue_name=target_queue,
                    future=None,
                )

            async_result = app.send_task(
                OCR_TASK_NAME,
                args=[str(job_id)],
                task_id=assigned_task_id,
                queue=target_queue,
                ignore_result=True,
            )
            return DispatchResult(
                backend_name=self.backend_name,
                task_id=str(getattr(async_result, "id", None) or assigned_task_id),
                queue_name=target_queue,
                future=None,
            )
        except (KombuError, RedisError, ConnectionError, TimeoutError, OSError) as exc:
            logger.error(
                "Celery broker dispatch failed",
                extra={
                    "extra_data": {
                        "job_id": str(job_id),
                        "queue_name": target_queue,
                        "error_type": type(exc).__name__,
                    }
                },
            )
            raise BrokerDispatchError(
                "Background OCR broker is currently unavailable."
            ) from exc


class CeleryUnconfiguredDispatcher(DocumentProcessingDispatcher):
    """Fail-closed placeholder until Redis + Celery OCR workers are deployed in production."""

    backend_name = "celery_unconfigured"

    def dispatch(
        self,
        *,
        job_id: uuid.UUID,
        worker_fn: Callable[[uuid.UUID], None],
        task_id: str | None = None,
        queue_name: str | None = None,
    ) -> DispatchResult:
        raise AppError(
            "Asynchronous OCR worker queue is not configured in this environment.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="ocr_worker_unconfigured",
        )


def inspect_celery_worker_status(settings: Settings) -> OcrWorkerStatusResponse:
    """Probe Redis broker reachability and Celery worker pool health (zero PHI)."""
    backend = settings.effective_ocr_processing_backend
    queue_name = settings.celery_task_default_queue

    if backend == "local_thread_pool":
        return OcrWorkerStatusResponse(
            backend=backend,
            queue_name="local_thread_pool",
            broker_reachable=None,
            worker_available=True,
            active_workers=1,
            active_worker_tasks=0,
            reserved_worker_tasks=0,
            redis_queue_depth=None,
            status_detail="In-process development thread pool active.",
        )

    if backend == "celery_unconfigured":
        return OcrWorkerStatusResponse(
            backend=backend,
            queue_name=queue_name,
            broker_reachable=False,
            worker_available=False,
            active_workers=0,
            active_worker_tasks=0,
            reserved_worker_tasks=0,
            redis_queue_depth=None,
            status_detail="Celery/Redis OCR backend is not configured.",
        )

    timeout = min(float(settings.celery_broker_connection_timeout), 2.0)
    broker_reachable = False
    queue_depth: int | None = None
    active_workers = 0
    active_tasks = 0
    reserved_tasks = 0
    status_detail = "ok"

    try:
        redis_client = Redis.from_url(
            settings.celery_broker_url,
            socket_connect_timeout=timeout,
            socket_timeout=timeout,
        )
        try:
            broker_reachable = bool(redis_client.ping())
            if broker_reachable:
                queue_depth = int(redis_client.llen(queue_name))
        finally:
            redis_client.close()
    except (RedisError, ConnectionError, TimeoutError, OSError, ValueError) as exc:
        status_detail = f"broker_probe_failed:{type(exc).__name__}"

    if broker_reachable:
        try:
            dispatcher = CeleryRedisProcessingDispatcher(settings=settings)
            app = dispatcher._resolve_celery_app()
            inspector = app.control.inspect(timeout=min(timeout, 1.0))
            ping_replies = inspector.ping() or {}
            active_workers = len(ping_replies)
            if active_workers > 0:
                active_map = inspector.active() or {}
                reserved_map = inspector.reserved() or {}
                active_tasks = sum(len(items or []) for items in active_map.values())
                reserved_tasks = sum(len(items or []) for items in reserved_map.values())
            else:
                status_detail = "no_workers_responding"
        except (KombuError, RedisError, ConnectionError, TimeoutError, OSError) as exc:
            status_detail = f"worker_inspect_failed:{type(exc).__name__}"

    return OcrWorkerStatusResponse(
        backend=backend,
        queue_name=queue_name,
        broker_reachable=broker_reachable,
        worker_available=active_workers > 0,
        active_workers=active_workers,
        active_worker_tasks=active_tasks,
        reserved_worker_tasks=reserved_tasks,
        redis_queue_depth=queue_depth,
        status_detail=status_detail,
    )


_local_dispatcher_singleton: LocalThreadPoolProcessingDispatcher | None = None


def get_processing_dispatcher(settings: Settings) -> DocumentProcessingDispatcher:
    """Return active background OCR job dispatcher according to configuration."""
    global _local_dispatcher_singleton
    backend = settings.effective_ocr_processing_backend
    if backend == "local_thread_pool":
        if _local_dispatcher_singleton is None:
            _local_dispatcher_singleton = LocalThreadPoolProcessingDispatcher(
                max_workers=settings.ocr_worker_threads
            )
        return _local_dispatcher_singleton
    if backend == "celery_redis":
        return CeleryRedisProcessingDispatcher(settings=settings)
    return CeleryUnconfiguredDispatcher()
