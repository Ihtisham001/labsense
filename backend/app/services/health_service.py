"""Health, liveness, readiness, and system status service logic."""

from datetime import UTC, datetime

from redis import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.database import check_database_connection, probe_migration_status
from app.core.malware_scan import probe_malware_scanner_status
from app.core.processing_queue import inspect_celery_worker_status
from app.core.storage import get_document_storage
from app.schemas.health import HealthResponse, ReadinessResponse, SystemInfoResponse

_BEAT_HEARTBEAT_REDIS_KEY = "labsense:beat:last_execution"


def _probe_redis_and_beat(settings: Settings) -> tuple[str, int, str]:
    """Probe Redis broker reachability, active Celery workers, and Beat status cleanly."""
    requires_celery = settings.effective_ocr_processing_backend == "celery_redis"
    requires_redis = requires_celery or settings.effective_rate_limit_backend == "redis"

    redis_status = "not_configured"
    workers_online = 0
    if requires_celery:
        worker_probe = inspect_celery_worker_status(settings)
        redis_status = "connected" if worker_probe.broker_reachable else "unavailable"
        workers_online = worker_probe.active_workers
    elif requires_redis:
        try:
            r = Redis.from_url(
                settings.effective_rate_limit_redis_url,
                socket_connect_timeout=1.5,
                socket_timeout=1.5,
            )
            try:
                redis_status = "connected" if r.ping() else "unavailable"
            finally:
                r.close()
        except (RedisError, OSError, ValueError):
            redis_status = "unavailable"

    if not settings.maintenance_cleanup_enabled:
        beat_status = "disabled"
    elif not requires_celery:
        beat_status = "in_process_disabled"
    elif redis_status != "connected":
        beat_status = "unavailable"
    else:
        beat_status = "scheduled_pending"
        try:
            r = Redis.from_url(
                settings.celery_broker_url,
                socket_connect_timeout=1.5,
                socket_timeout=1.5,
            )
            try:
                if r.get(_BEAT_HEARTBEAT_REDIS_KEY):
                    beat_status = "active"
            finally:
                r.close()
        except (RedisError, OSError, ValueError):
            beat_status = "unavailable"

    return redis_status, workers_online, beat_status


def get_health_status(settings: Settings) -> HealthResponse:
    """Build current liveness status including non-fatal PostgreSQL probe."""
    db_connected = check_database_connection()
    return HealthResponse(
        status="ok" if db_connected else "degraded",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.environment,
        database="connected" if db_connected else "unavailable",
        timestamp=datetime.now(UTC),
    )


def get_readiness_status(settings: Settings) -> tuple[ReadinessResponse, bool]:
    """Evaluate strict dependency readiness across DB, migrations, storage, broker, scanner."""
    db_connected = check_database_connection()
    migrations_ok, current_rev, head_rev, migration_detail = probe_migration_status()
    storage_ok, storage_detail = get_document_storage(settings).probe_health()
    scanner_active, scanner_status = probe_malware_scanner_status(settings)
    redis_status, workers_online, beat_status = _probe_redis_and_beat(settings)

    requires_celery = settings.effective_ocr_processing_backend == "celery_redis"
    requires_redis = requires_celery or settings.effective_rate_limit_backend == "redis"

    redis_readiness = (
        redis_status if requires_redis else "not_required"
    )
    if not requires_celery:
        worker_readiness = "not_required"
    elif workers_online >= 1:
        worker_readiness = f"online:{workers_online}"
    else:
        worker_readiness = "unavailable"

    scanner_ok = (
        scanner_active
        if settings.effective_malware_scanner_backend == "clamav"
        else scanner_status == "disabled_dev"
    )
    redis_ok = (not requires_redis) or (redis_status == "connected")
    workers_ok = (not requires_celery) or (workers_online >= 1)
    beat_ok = (
        (not settings.maintenance_cleanup_enabled)
        or (not requires_celery)
        or (beat_status in {"active", "scheduled_pending"})
    )

    all_ready = (
        db_connected
        and migrations_ok
        and storage_ok
        and scanner_ok
        and redis_ok
        and workers_ok
        and beat_ok
    )

    payload = ReadinessResponse(
        status="ready" if all_ready else "not_ready",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.environment,
        database="connected" if db_connected else "unavailable",
        migrations=migration_detail,  # type: ignore[arg-type]
        alembic_revision=current_rev,
        alembic_head=head_rev,
        object_storage=storage_detail,
        redis_broker=redis_readiness,  # type: ignore[arg-type]
        celery_workers=worker_readiness,
        celery_beat=beat_status,
        malware_scanner=scanner_status,
        timestamp=datetime.now(UTC),
    )
    return payload, all_ready


def get_system_info(settings: Settings) -> SystemInfoResponse:
    """Return API v1 metadata and honest component readiness status."""
    db_connected = check_database_connection()
    migrations_ok, current_rev, _, _ = probe_migration_status()
    _, storage_detail = get_document_storage(settings).probe_health()
    scanner_active, scanner_status = probe_malware_scanner_status(settings)
    redis_status, workers_online, beat_status = _probe_redis_and_beat(settings)
    return SystemInfoResponse(
        service=settings.app_name,
        environment=settings.environment,
        database="connected" if db_connected else "unavailable",
        migrations_up_to_date=migrations_ok,
        alembic_revision=current_rev,
        object_storage_status=storage_detail,
        malware_scanner_active=scanner_active,
        malware_scanner_status=scanner_status,
        redis_broker_status=redis_status,  # type: ignore[arg-type]
        celery_workers_online=workers_online,
        celery_beat_status=beat_status,
        retention_scheduler_enabled=settings.maintenance_cleanup_enabled,
    )
