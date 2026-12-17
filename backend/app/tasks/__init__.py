"""Asynchronous Celery task definitions package."""

from app.tasks.ocr_tasks import process_document_ocr

__all__ = ["process_document_ocr"]
