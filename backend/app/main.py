"""FastAPI application entry point for LabSense."""

import threading
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.deps import get_app_settings
from app.api.v1.router import api_v1_router
from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, get_logger, request_id_ctx
from app.schemas.health import HealthResponse, ReadinessResponse
from app.services.health_service import get_health_status, get_readiness_status

settings = get_settings()
configure_logging(settings.log_level)
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Manage application startup, background outbox relay, and shutdown events."""
    active_settings = get_settings()
    logger.info(
        "Starting LabSense API",
        extra={"extra_data": active_settings.safe_diagnostics_summary()},
    )
    stop_event = threading.Event()
    relay_thread: threading.Thread | None = None
    if (
        active_settings.ocr_outbox_relay_enabled
        and active_settings.effective_ocr_processing_backend == "celery_redis"
        and not active_settings.celery_task_always_eager
    ):
        from app.services.ocr_service import run_outbox_relay_loop

        relay_thread = threading.Thread(
            target=run_outbox_relay_loop,
            kwargs={"stop_event": stop_event},
            name="labsense-ocr-outbox-relay",
            daemon=True,
        )
        relay_thread.start()
        logger.info("Started PostgreSQL OCR transactional outbox relay thread")

    try:
        yield
    finally:
        stop_event.set()
        if relay_thread is not None:
            relay_thread.join(timeout=2.0)
        logger.info("Shutting down LabSense API")


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application instance."""
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "LabSense Intelligent Patient Records & Laboratory Analytics Platform API. "
            "Authentication and RBAC foundation are active; clinical record CRUD and "
            "consent enforcement are scheduled for subsequent milestones."
        ),
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Request-ID",
            "X-CSRF-Token",
            "X-Organization-ID",
        ],
    )

    @app.middleware("http")
    async def attach_request_id(request: Request, call_next) -> Response:
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        token = request_id_ctx.set(req_id)
        try:
            response: Response = await call_next(request)
            response.headers["X-Request-ID"] = req_id
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault("Referrer-Policy", "no-referrer")
            response.headers.setdefault(
                "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
            )
            response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
            if request.url.path.startswith(settings.api_v1_prefix):
                response.headers.setdefault("Cache-Control", "no-store")
            if settings.cookie_secure_effective:
                response.headers.setdefault(
                    "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
                )
            return response
        finally:
            request_id_ctx.reset(token)

    register_exception_handlers(app)

    @app.get("/health", response_model=HealthResponse, tags=["Health"])
    def health_check(app_settings: Settings = Depends(get_app_settings)) -> HealthResponse:
        """Top-level liveness and database connectivity check."""
        return get_health_status(app_settings)

    @app.get("/live", tags=["Health"])
    def liveness_check(app_settings: Settings = Depends(get_app_settings)) -> dict[str, str]:
        """Fast process liveness check returning 200 without external dependencies."""
        return {
            "status": "alive",
            "service": app_settings.app_name,
            "environment": app_settings.environment,
        }

    @app.get("/ready", response_model=ReadinessResponse, tags=["Health"])
    def readiness_check(app_settings: Settings = Depends(get_app_settings)) -> JSONResponse:
        """Top-level strict readiness check (200 when ready, 503 on dependency outage)."""
        payload, is_ready = get_readiness_status(app_settings)
        return JSONResponse(
            status_code=status.HTTP_200_OK if is_ready else status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload.model_dump(mode="json"),
        )

    app.include_router(api_v1_router, prefix=settings.api_v1_prefix)
    return app


app = create_app()
