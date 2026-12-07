"""Asynchronous background-processing dispatcher abstraction for OCR jobs.

Note: In development and single-node deployments without Redis/Celery, LabSense uses
a bounded in-process ThreadPoolExecutor (`LocalThreadPoolProcessingDispatcher`).
Multi-worker or distributed production deployments must configure a persistent Celery + Redis
worker queue so queued jobs survive process restarts and scale horizontally.
"""

import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor

from fastapi import status

from app.core.config import Settings
from app.core.exceptions import AppError


class DocumentProcessingDispatcher(ABC):
    """Queue abstraction decoupling API request threads from OCR job execution."""

    backend_name: str

    @abstractmethod
    def dispatch(
        self,
        *,
        job_id: uuid.UUID,
        worker_fn: Callable[[uuid.UUID], None],
    ) -> Future[None] | None:
        """Schedule asynchronous OCR job execution and return handle if locally tracked."""


class LocalThreadPoolProcessingDispatcher(DocumentProcessingDispatcher):
    """Temporary development/single-node thread-pool dispatcher bounded by worker count."""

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
    ) -> Future[None]:
        return self._executor.submit(worker_fn, job_id)

    def shutdown(self, wait: bool = True) -> None:
        self._executor.shutdown(wait=wait)


class CeleryUnconfiguredDispatcher(DocumentProcessingDispatcher):
    """Fail-closed placeholder until Redis + Celery OCR workers are deployed in production."""

    backend_name = "celery_unconfigured"

    def dispatch(
        self,
        *,
        job_id: uuid.UUID,
        worker_fn: Callable[[uuid.UUID], None],
    ) -> Future[None] | None:
        raise AppError(
            "Asynchronous OCR worker queue is not configured in this environment.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="ocr_worker_unconfigured",
        )


_local_dispatcher_singleton: LocalThreadPoolProcessingDispatcher | None = None


def get_processing_dispatcher(settings: Settings) -> DocumentProcessingDispatcher:
    """Return active background OCR job dispatcher according to configuration."""
    global _local_dispatcher_singleton
    if settings.effective_ocr_processing_backend == "local_thread_pool":
        if _local_dispatcher_singleton is None:
            _local_dispatcher_singleton = LocalThreadPoolProcessingDispatcher(
                max_workers=settings.ocr_worker_threads
            )
        return _local_dispatcher_singleton
    return CeleryUnconfiguredDispatcher()
