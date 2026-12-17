"""Celery maintenance tasks for scheduled, idempotent retention cleanup."""

from datetime import UTC, datetime
from typing import Any

from redis import Redis
from redis.exceptions import RedisError

from app.core.celery_app import celery_app
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.logging import get_logger
from app.models.audit_log import AuditLog
from app.services.retention_service import run_scheduled_retention_cleanup

logger = get_logger(__name__)
_BEAT_HEARTBEAT_REDIS_KEY = "labsense:beat:last_execution"


def _record_beat_heartbeat(settings: Any) -> None:
    """Store non-PHI timestamp in Redis proving scheduled Beat execution completed."""
    try:
        client = Redis.from_url(
            settings.celery_broker_url,
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
        )
        try:
            ttl = max(int(settings.maintenance_cleanup_interval_seconds) * 3, 300)
            client.setex(_BEAT_HEARTBEAT_REDIS_KEY, ttl, datetime.now(UTC).isoformat())
        finally:
            client.close()
    except (RedisError, OSError, ValueError):
        pass


@celery_app.task(
    bind=True,
    name="labsense.maintenance.run_retention_cleanup",
    ignore_result=True,
    acks_late=True,
    max_retries=3,
)
def run_retention_cleanup_task(self: Any) -> None:
    """Run periodic retention maintenance safely with rollback and bounded retries."""
    settings = get_settings()
    if not settings.maintenance_cleanup_enabled:
        return
    with SessionLocal() as db:
        try:
            run_scheduled_retention_cleanup(
                db,
                settings=settings,
                actor_role="celery_maintenance",
            )
            _record_beat_heartbeat(settings)
        except Exception as exc:
            db.rollback()
            logger.error(
                "Scheduled retention cleanup failed; scheduling retry",
                extra={"extra_data": {"error_type": type(exc).__name__}},
            )
            try:
                db.add(
                    AuditLog(
                        actor_user_id=None,
                        actor_role="celery_maintenance",
                        action="retention.cleanup_failed",
                        resource_type="retention_maintenance",
                        outcome="failure",
                        metadata_json={"error_type": type(exc).__name__},
                    )
                )
                db.commit()
            except Exception:
                db.rollback()
            raise self.retry(exc=exc, countdown=60) from exc
