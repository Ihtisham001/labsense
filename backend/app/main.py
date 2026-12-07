"""FastAPI application entry point for LabSense."""

import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app.api.deps import get_app_settings
from app.api.v1.router import api_v1_router
from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, get_logger, request_id_ctx
from app.schemas.health import HealthResponse
from app.services.health_service import get_health_status

settings = get_settings()
configure_logging(settings.log_level)
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Manage application startup and shutdown lifecycle events."""
    logger.info(
        "Starting LabSense API",
        extra={
            "extra_data": {
                "environment": settings.environment,
                "version": settings.app_version,
                "api_v1_prefix": settings.api_v1_prefix,
            }
        },
    )
    yield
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
            return response
        finally:
            request_id_ctx.reset(token)

    register_exception_handlers(app)

    @app.get("/health", response_model=HealthResponse, tags=["Health"])
    def health_check(app_settings: Settings = Depends(get_app_settings)) -> HealthResponse:
        """Top-level liveness and database connectivity check."""
        return get_health_status(app_settings)

    app.include_router(api_v1_router, prefix=settings.api_v1_prefix)
    return app


app = create_app()
