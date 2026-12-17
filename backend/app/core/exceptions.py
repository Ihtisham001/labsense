"""Application exceptions and FastAPI error handlers."""

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import get_settings
from app.core.cookies import clear_auth_cookies
from app.core.logging import get_logger, request_id_ctx

logger = get_logger(__name__)


class AppError(Exception):
    """Base domain exception with structured HTTP error details."""

    def __init__(
        self,
        message: str,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        error_code: str = "application_error",
        headers: dict[str, str] | None = None,
        clear_cookies: bool = False,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_code = error_code
        self.headers = headers
        self.clear_cookies = clear_cookies


class TransientOcrProcessingError(Exception):
    """Retryable infrastructure error raised during durable OCR execution."""

    def __init__(
        self,
        message: str,
        *,
        retry_countdown: int = 5,
        max_retries: int = 3,
        error_category: str = "transient_error",
    ) -> None:
        super().__init__(message)
        self.retry_countdown = retry_countdown
        self.max_retries = max_retries
        self.error_category = error_category


class TransientIntegrationError(Exception):
    """Retryable infrastructure/5xx error during durable outbound FHIR transfer."""

    def __init__(
        self,
        message: str,
        *,
        retry_countdown: int = 5,
        max_retries: int = 3,
        error_category: str = "transient_integration_error",
    ) -> None:
        super().__init__(message)
        self.retry_countdown = retry_countdown
        self.max_retries = max_retries
        self.error_category = error_category


def _build_error_payload(
    error_code: str,
    message: str,
    details: list[dict[str, str]] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "error": {
            "code": error_code,
            "message": message,
            "request_id": request_id_ctx.get(),
        }
    }
    if details:
        payload["error"] = {
            **payload["error"],  # type: ignore[dict-item]
            "details": details,
        }
    return payload


def register_exception_handlers(app: FastAPI) -> None:
    """Attach consistent JSON exception handlers to the FastAPI app."""

    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        json_response = JSONResponse(
            status_code=exc.status_code,
            content=_build_error_payload(exc.error_code, exc.message),
            headers=exc.headers,
        )
        if exc.clear_cookies:
            clear_auth_cookies(json_response, settings=get_settings())
        return json_response

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        message = exc.detail if isinstance(exc.detail, str) else "Request failed"
        return JSONResponse(
            status_code=exc.status_code,
            content=_build_error_payload(f"http_{exc.status_code}", message),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = [
            {
                "field": ".".join(str(part) for part in err.get("loc", [])),
                "message": str(err.get("msg", "Invalid value")),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=_build_error_payload(
                "validation_error",
                "Request validation failed. Check field values and try again.",
                details=details,
            ),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "Unhandled server exception",
            exc_info=exc,
            extra={"extra_data": {"path": request.url.path, "method": request.method}},
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=_build_error_payload(
                "internal_server_error",
                "An unexpected internal error occurred.",
            ),
        )
