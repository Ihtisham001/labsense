"""Configurable local and Redis-backed sliding-window rate limiters for API endpoints."""

from __future__ import annotations

import hashlib
import math
import threading
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass

from fastapi import Request, status
from redis import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import get_logger

logger = get_logger(__name__)

# Atomic Redis sliding-window sorted-set check (millisecond precision, TTL-bounded).
# KEYS[1] = sanitized key (`labsense:rl:<scope>:<key_hash>`)
# ARGV[1] = now_ms, ARGV[2] = window_ms, ARGV[3] = max_requests, ARGV[4] = unique_member
_REDIS_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local max_requests = tonumber(ARGV[3])
local member = ARGV[4]
local cutoff_ms = now_ms - window_ms

redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff_ms)
local count = redis.call('ZCARD', key)

if count >= max_requests then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_ms = window_ms
    if oldest[2] ~= nil then
        retry_ms = math.max(1000, window_ms - (now_ms - tonumber(oldest[2])))
    end
    redis.call('PEXPIRE', key, window_ms)
    return {0, 0, math.ceil(retry_ms / 1000), count}
end

redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms)
local remaining = math.max(0, max_requests - (count + 1))
return {1, remaining, 0, count + 1}
"""


@dataclass(frozen=True)
class RateLimitCheck:
    """Result of evaluating a sliding-window rate limit bucket."""

    allowed: bool
    remaining: int
    retry_after_seconds: int


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter for local single-process/test runs."""

    def __init__(self) -> None:
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, max_requests: int, window_seconds: int) -> RateLimitCheck:
        """Record request if under threshold; return remaining budget and Retry-After."""
        now = time.monotonic()
        cutoff = now - window_seconds

        with self._lock:
            bucket = self._buckets[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= max_requests:
                oldest = bucket[0]
                retry_after = max(1, math.ceil(window_seconds - (now - oldest)))
                return RateLimitCheck(allowed=False, remaining=0, retry_after_seconds=retry_after)

            bucket.append(now)
            remaining = max(0, max_requests - len(bucket))
            return RateLimitCheck(allowed=True, remaining=remaining, retry_after_seconds=0)

    def reset(self) -> None:
        """Clear all tracked buckets (used between automated test cases)."""
        with self._lock:
            self._buckets.clear()


class RedisSlidingWindowRateLimiter:
    """Atomic Redis sorted-set sliding-window rate limiter safe across workers/replicas."""

    def __init__(self) -> None:
        self._clients: dict[str, Redis] = {}
        self._lock = threading.Lock()

    def _get_client(self, redis_url: str) -> Redis:
        with self._lock:
            client = self._clients.get(redis_url)
            if client is None:
                client = Redis.from_url(
                    redis_url,
                    decode_responses=True,
                    socket_connect_timeout=1.5,
                    socket_timeout=1.5,
                )
                self._clients[redis_url] = client
            return client

    def check(
        self,
        *,
        redis_url: str,
        key: str,
        max_requests: int,
        window_seconds: int,
    ) -> RateLimitCheck:
        """Execute atomic Lua sliding-window counter check against Redis."""
        client = self._get_client(redis_url)
        now_ms = int(time.time() * 1000)
        window_ms = max(1, int(window_seconds)) * 1000
        member = f"{now_ms}:{uuid.uuid4().hex}"
        raw_result = client.eval(
            _REDIS_SLIDING_WINDOW_LUA,
            1,
            f"labsense:rl:{key}",
            str(now_ms),
            str(window_ms),
            str(max_requests),
            member,
        )
        allowed_int, remaining_int, retry_after_int, _count = raw_result
        return RateLimitCheck(
            allowed=bool(int(allowed_int)),
            remaining=max(0, int(remaining_int)),
            retry_after_seconds=max(0, int(retry_after_int)),
        )

    def reset(self) -> None:
        """Close cached Redis clients (test keys expire via PEXPIRE or explicit flush)."""
        with self._lock:
            for client in self._clients.values():
                try:
                    client.close()
                except Exception:
                    pass
            self._clients.clear()


_rate_limiter = SlidingWindowRateLimiter()
_redis_rate_limiter = RedisSlidingWindowRateLimiter()


def reset_rate_limiter() -> None:
    """Clear rate-limiter state in test fixtures."""
    _rate_limiter.reset()
    _redis_rate_limiter.reset()


def hash_rate_limit_identifier(raw_value: str) -> str:
    """Return a truncated SHA-256 hash so Redis keys and logs never retain raw PII/IPs."""
    return hashlib.sha256(raw_value.encode("utf-8")).hexdigest()[:24]


def get_client_key_hash(request: Request, settings: Settings) -> str:
    """Derive a non-PII client key hash from socket address (or right-indexed proxy hops)."""
    client_host = request.client.host if request.client else "unknown"
    if settings.trust_proxy_headers:
        forwarded_for = request.headers.get("X-Forwarded-For")
        if forwarded_for:
            parts = [part.strip() for part in forwarded_for.split(",") if part.strip()]
            if parts:
                hop_index = min(len(parts), max(1, settings.trust_proxy_count))
                client_host = parts[-hop_index]
    return hashlib.sha256(client_host.encode("utf-8")).hexdigest()[:16]


def _evaluate_rate_limit(
    *,
    bucket_key: str,
    scope: str,
    key: str,
    max_requests: int,
    window_seconds: int,
    settings: Settings,
) -> RateLimitCheck:
    backend = settings.effective_rate_limit_backend
    if backend == "local_memory":
        return _rate_limiter.check(
            key=bucket_key,
            max_requests=max_requests,
            window_seconds=window_seconds,
        )

    redis_url = settings.effective_rate_limit_redis_url
    try:
        return _redis_rate_limiter.check(
            redis_url=redis_url,
            key=bucket_key,
            max_requests=max_requests,
            window_seconds=window_seconds,
        )
    except RedisError as exc:
        logger.error(
            "Redis rate limiter check failed",
            extra={
                "extra_data": {
                    "scope": scope,
                    "client_key_hash": key,
                    "fail_open": settings.effective_rate_limit_fail_open,
                    "error_type": type(exc).__name__,
                }
            },
        )
        if settings.effective_rate_limit_fail_open:
            return _rate_limiter.check(
                key=bucket_key,
                max_requests=max_requests,
                window_seconds=window_seconds,
            )
        raise AppError(
            "Rate limiting protection is temporarily unavailable.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="rate_limiter_unavailable",
        ) from exc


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

    result = _evaluate_rate_limit(
        bucket_key=f"{scope}:{key}",
        scope=scope,
        key=key,
        max_requests=max_requests,
        window_seconds=window_seconds,
        settings=settings,
    )
    if not result.allowed:
        logger.warning(
            log_message,
            extra={
                "extra_data": {
                    "scope": scope,
                    "client_key_hash": key,
                    "backend": settings.effective_rate_limit_backend,
                }
            },
        )
        raise AppError(
            error_message,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            error_code="rate_limit_exceeded",
            headers={
                "Retry-After": str(result.retry_after_seconds),
                "X-RateLimit-Limit": str(max_requests),
                "X-RateLimit-Remaining": "0",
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
    """Enforce rate limiting on cookie/JWT authentication endpoints."""
    key_hash = get_client_key_hash(request, settings)
    enforce_rate_limit(
        scope=scope,
        key=key_hash,
        max_requests=max_requests,
        window_seconds=window_seconds,
        error_message="Too many authentication requests. Please wait and try again.",
        log_message="Authentication rate limit exceeded",
        settings=settings,
    )


def enforce_login_account_rate_limit(
    *,
    normalized_email: str,
    settings: Settings,
) -> None:
    """Enforce per-account login throttling keyed strictly by hashed email (zero PII in Redis)."""
    account_hash = hash_rate_limit_identifier(normalized_email.strip().lower())
    enforce_rate_limit(
        scope="login_account",
        key=account_hash,
        max_requests=settings.auth_rate_limit_login_account_max,
        window_seconds=settings.auth_rate_limit_login_account_window_seconds,
        error_message="Too many authentication requests. Please wait and try again.",
        log_message="Account login rate limit exceeded",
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


def enforce_ai_summary_rate_limit(
    *,
    request: Request,
    settings: Settings,
    actor_user_id: str,
) -> None:
    """Rate-limit AI laboratory summary generation per actor AND IP hash."""
    ip_hash = get_client_key_hash(request, settings)
    actor_hash = hashlib.sha256(actor_user_id.encode("utf-8")).hexdigest()[:16]
    enforce_rate_limit(
        scope="ai_summary_generate",
        key=f"{actor_hash}:{ip_hash}",
        max_requests=settings.ai_summary_rate_limit_max,
        window_seconds=settings.ai_summary_rate_limit_window_seconds,
        error_message="Too many AI summary generation requests. Please wait and try again.",
        log_message="AI summary generation rate limit exceeded",
        settings=settings,
    )


def enforce_report_generate_rate_limit(
    *,
    request: Request,
    settings: Settings,
    actor_user_id: str,
) -> None:
    """Rate-limit longitudinal PDF report generation per actor AND IP hash."""
    ip_hash = get_client_key_hash(request, settings)
    actor_hash = hashlib.sha256(actor_user_id.encode("utf-8")).hexdigest()[:16]
    enforce_rate_limit(
        scope="report_generate",
        key=f"{actor_hash}:{ip_hash}",
        max_requests=settings.report_generate_rate_limit_max,
        window_seconds=settings.report_generate_rate_limit_window_seconds,
        error_message="Too many report generation requests. Please wait and try again.",
        log_message="Longitudinal report generation rate limit exceeded",
        settings=settings,
    )


def enforce_fhir_export_rate_limit(
    *,
    request: Request,
    settings: Settings,
    actor_user_id: str,
) -> None:
    """Rate-limit HL7 FHIR R4 interoperability export and validation endpoints."""
    ip_hash = get_client_key_hash(request, settings)
    actor_hash = hashlib.sha256(actor_user_id.encode("utf-8")).hexdigest()[:16]
    enforce_rate_limit(
        scope="fhir_export",
        key=f"{actor_hash}:{ip_hash}",
        max_requests=settings.fhir_export_rate_limit_max,
        window_seconds=settings.fhir_export_rate_limit_window_seconds,
        error_message="Too many FHIR interoperability requests. Please wait and try again.",
        log_message="FHIR interoperability export rate limit exceeded",
        settings=settings,
    )


def enforce_integration_rate_limit(
    *,
    request: Request,
    settings: Settings,
    actor_user_id: str,
    scope: str = "external_integration",
) -> None:
    """Rate-limit external FHIR integration management, OAuth, and transfer triggers."""
    ip_hash = get_client_key_hash(request, settings)
    actor_hash = hashlib.sha256(actor_user_id.encode("utf-8")).hexdigest()[:16]
    enforce_rate_limit(
        scope=scope,
        key=f"{actor_hash}:{ip_hash}",
        max_requests=settings.integration_rate_limit_max,
        window_seconds=settings.integration_rate_limit_window_seconds,
        error_message="Too many integration requests. Please wait and try again.",
        log_message="External integration rate limit exceeded",
        settings=settings,
    )


def enforce_inbound_fhir_rate_limit(
    *,
    request: Request,
    settings: Settings,
    integration_id: str,
    scope: str = "inbound_ingest",
) -> None:
    """Rate-limit inbound FHIR quarantine submissions per integration & client IP hash."""
    ip_hash = get_client_key_hash(request, settings)
    int_hash = hashlib.sha256(integration_id.encode("utf-8")).hexdigest()[:16]
    enforce_rate_limit(
        scope=scope,
        key=f"{int_hash}:{ip_hash}",
        max_requests=settings.inbound_fhir_rate_limit_max,
        window_seconds=settings.inbound_fhir_rate_limit_window_seconds,
        error_message="Too many inbound FHIR requests. Please slow down and try again.",
        log_message="Inbound FHIR rate limit exceeded",
        settings=settings,
    )


def enforce_mfa_rate_limit(
    *,
    request: Request,
    settings: Settings,
    subject_identifier: str,
    scope: str = "mfa_verify",
) -> None:
    """Rate-limit MFA attempts per subject+IP AND globally per subject to block IP rotation."""
    ip_hash = get_client_key_hash(request, settings)
    subj_hash = hash_rate_limit_identifier(subject_identifier)
    enforce_rate_limit(
        scope=scope,
        key=f"{subj_hash}:{ip_hash}",
        max_requests=settings.auth_rate_limit_mfa_max,
        window_seconds=settings.auth_rate_limit_mfa_window_seconds,
        error_message="Too many MFA verification attempts. Please wait and try again.",
        log_message="MFA verification rate limit exceeded",
        settings=settings,
    )
    enforce_rate_limit(
        scope=f"{scope}_subject",
        key=subj_hash,
        max_requests=max(
            settings.auth_rate_limit_mfa_max * 2,
            settings.auth_rate_limit_mfa_max + 2,
        ),
        window_seconds=settings.auth_rate_limit_mfa_window_seconds,
        error_message=(
            "Too many MFA verification attempts for this account. Please wait and try again."
        ),
        log_message="MFA per-subject rate limit exceeded",
        settings=settings,
    )


def enforce_recovery_rate_limit(
    *,
    request: Request,
    settings: Settings,
    scope: str,
    target_identifier: str | None = None,
) -> None:
    """Rate-limit email verification and password reset requests/confirmations."""
    ip_hash = get_client_key_hash(request, settings)
    key = ip_hash
    if target_identifier:
        target_hash = hash_rate_limit_identifier(target_identifier.strip().lower())
        key = f"{target_hash}:{ip_hash}"
    enforce_rate_limit(
        scope=scope,
        key=key,
        max_requests=settings.auth_rate_limit_recovery_max,
        window_seconds=settings.auth_rate_limit_recovery_window_seconds,
        error_message="Too many verification or recovery attempts. Please wait and try again.",
        log_message="Account verification/recovery rate limit exceeded",
        settings=settings,
    )
