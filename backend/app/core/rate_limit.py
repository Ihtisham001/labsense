"""In-process sliding-window rate limiting for authentication and document upload endpoints.

Note: Multi-worker or multi-instance production deployments require a shared distributed
store (e.g., Redis) so rate limits are enforced globally across processes.
"""

import hashlib
import math
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass

from fastapi import Request, status

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class RateLimitCheck:
    """Computed rate-limit evaluation for an incoming request."""

    allowed: bool
    limit: int
    remaining: int
    reset_after_seconds: int


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window limiter keyed by (scope, client_key_hash)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def check(
        self,
        *,
        scope: str,
        key: str,
        max_requests: int,
        window_seconds: int,
    ) -> RateLimitCheck:
        """Record a request if under limit; otherwise return remaining retry delay."""
        now = time.monotonic()
        cutoff = now - window_seconds
        bucket_key = (scope, key)

        with self._lock:
            bucket = self._buckets[bucket_key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= max_requests:
                oldest = bucket[0]
                retry_after = max(int(math.ceil((oldest + window_seconds) - now)), 1)
                return RateLimitCheck(
                    allowed=False,
                    limit=max_requests,
                    remaining=0,
                    reset_after_seconds=retry_after,
                )

            bucket.append(now)
            remaining = max(max_requests - len(bucket), 0)
            reset_after = max(int(math.ceil((bucket[0] + window_seconds) - now)), 1)
            return RateLimitCheck(
                allowed=True,
                limit=max_requests,
                remaining=remaining,
                reset_after_seconds=reset_after,
            )

    def reset(self) -> None:
        """Clear all tracked buckets (used by automated test fixtures)."""
        with self._lock:
            self._buckets.clear()


_rate_limiter = SlidingWindowRateLimiter()


def reset_rate_limiter() -> None:
    """Reset the shared in-process rate limiter state."""
    _rate_limiter.reset()


def get_client_key_hash(request: Request, settings: Settings) -> str:
    """Derive a non-PII SHA-256 prefix key for rate-limiting from the client IP."""
    client_ip = request.client.host if request.client else "unknown"
    if settings.trust_proxy_headers:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            client_ip = forwarded.split(",")[0].strip() or client_ip
    return hashlib.sha256(client_ip.encode("utf-8")).hexdigest()[:16]


def enforce_rate_limit(
    *,
    scope: str,
    key: str,
    max_requests: int,
    window_seconds: int,
    error_message: str,
    log_message: str,
    settings: Settings,
) -> None:
    """Enforce a configured sliding-window limit for a sanitized key and raise HTTP 429."""
    if not settings.rate_limit_enabled:
        return

    result = _rate_limiter.check(
        scope=scope,
        key=key,
        max_requests=max_requests,
        window_seconds=window_seconds,
    )
    if not result.allowed:
        logger.warning(
            log_message,
            extra={
                "extra_data": {
                    "scope": scope,
                    "client_key_hash": key,
                    "limit": result.limit,
                }
            },
        )
        raise AppError(
            error_message,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            error_code="rate_limit_exceeded",
            headers={
                "Retry-After": str(result.reset_after_seconds),
                "X-RateLimit-Limit": str(result.limit),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(result.reset_after_seconds),
            },
        )


def enforce_auth_rate_limit(
    *,
    request: Request,
    settings: Settings,
    scope: str,
    max_requests: int,
    window_seconds: int,
) -> None:
    """Enforce configured sliding-window limits on auth routes and raise HTTP 429 when exceeded."""
    client_key = get_client_key_hash(request, settings)
    enforce_rate_limit(
        scope=scope,
        key=client_key,
        max_requests=max_requests,
        window_seconds=window_seconds,
        error_message="Too many authentication requests. Please wait and try again.",
        log_message="Authentication rate limit exceeded",
        settings=settings,
    )


def enforce_document_upload_rate_limit(
    *,
    request: Request,
    settings: Settings,
    actor_user_id: str,
) -> None:
    """Rate-limit medical document uploads per actor AND client IP to prevent retry abuse."""
    ip_hash = get_client_key_hash(request, settings)
    actor_hash = hashlib.sha256(actor_user_id.encode("utf-8")).hexdigest()[:16]
    enforce_rate_limit(
        scope="document_upload_actor",
        key=f"{actor_hash}:{ip_hash}",
        max_requests=settings.document_upload_rate_limit_max,
        window_seconds=settings.document_upload_rate_limit_window_seconds,
        error_message="Too many document upload attempts. Please wait and try again.",
        log_message="Document upload rate limit exceeded",
        settings=settings,
    )
