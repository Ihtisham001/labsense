"""Strict SSRF prevention & DNS-pinned transport for external FHIR & SMART URLs.

Blocks loopback, RFC 1918 private networks, link-local / cloud metadata endpoints
(e.g., 169.254.169.254, fd00:ec2::254, metadata.google.internal), alternate IP
encodings (integer, hex, octal, shorthand IPv4, IPv4-mapped IPv6), non-HTTPS
schemes, userinfo embedding, percent-encoded hostnames, mixed DNS answers containing
private IPs, DNS rebinding via TOCTOU IP pinning, proxy bypasses, and redirects.

Isolated development/test sandboxes are permitted ONLY when:
1. ``settings.effective_integration_allow_sandbox_urls`` is True (prohibited in staging/prod),
2. ``is_local_sandbox=True`` is explicitly declared on the integration, AND
3. The URL's normalized scheme+host+port matches ``INTEGRATION_SANDBOX_ALLOWED_ORIGINS``.
"""

from __future__ import annotations

import ipaddress
import socket
import ssl
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpcore
import httpx
from fastapi import status

from app.core.config import Settings
from app.core.exceptions import AppError

_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "metadata",
    "169.254.169.254",
    "100.100.100.200",
    "fd00:ec2::254",
}

_CARRIER_GRADE_NAT = ipaddress.ip_network("100.64.0.0/10")

DnsResolverFn = Callable[[str, int], list[tuple[object, ...]]]


@dataclass(frozen=True)
class ValidatedIntegrationTarget:
    """Normalized URL plus DNS-validated IP pinning metadata."""

    normalized_url: str
    hostname: str
    port: int
    pinned_ip: str | None
    is_sandbox_exempt: bool


class _PinnedSyncNetworkBackend(httpcore.SyncBackend):
    """Connect TCP exclusively to the pre-validated IP while preserving TLS SNI & Host."""

    def __init__(self, *, expected_host: str, pinned_ip: str) -> None:
        self._expected_host = expected_host.lower()
        self._pinned_ip = pinned_ip

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        if host.lower().rstrip(".") != self._expected_host:
            raise AppError(
                "Outbound request host mismatched validated target.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="ssrf_host_mismatch",
            )
        return super().connect_tcp(
            self._pinned_ip,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )


class _PinnedSSRFTransport(httpx.HTTPTransport):
    """httpx transport disabling env proxies and pinning socket dial to validated IP."""

    def __init__(
        self,
        *,
        expected_host: str,
        pinned_ip: str,
        verify: ssl.SSLContext | str | bool = True,
    ) -> None:
        super().__init__(verify=verify, trust_env=False)
        ssl_context = getattr(self._pool, "_ssl_context", ssl.create_default_context())
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl_context,
            network_backend=_PinnedSyncNetworkBackend(
                expected_host=expected_host,
                pinned_ip=pinned_ip,
            ),
        )


def build_ssrf_safe_httpx_client(
    *,
    target: ValidatedIntegrationTarget,
    timeout_seconds: float,
) -> httpx.Client:
    """Create an ``httpx.Client`` with redirects/env-proxies off and optional IP pinning."""
    if target.pinned_ip and not target.is_sandbox_exempt:
        transport = _PinnedSSRFTransport(
            expected_host=target.hostname,
            pinned_ip=target.pinned_ip,
        )
        return httpx.Client(
            timeout=timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
    return httpx.Client(
        timeout=timeout_seconds,
        follow_redirects=False,
        trust_env=False,
    )


def _parse_sandbox_origins(raw: str) -> set[tuple[str, str, int]]:
    origins: set[tuple[str, str, int]] = set()
    for token in raw.split(","):
        cleaned = token.strip()
        if not cleaned:
            continue
        parsed = urlparse(cleaned)
        if not parsed.scheme or not parsed.hostname:
            continue
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        origins.add((parsed.scheme.lower(), parsed.hostname.lower().rstrip("."), port))
    return origins


def _is_prohibited_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CARRIER_GRADE_NAT:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_prohibited_ip(ip.ipv4_mapped)
    return False


def _default_dns_resolver(hostname: str, port: int) -> list[tuple[object, ...]]:
    return socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)


def _detect_alternate_ip_literal(hostname: str) -> ipaddress.IPv4Address | None:
    """Detect obfuscated integer, hex, octal, or shorthand IPv4 literals."""
    try:
        packed = socket.inet_aton(hostname)
        return ipaddress.IPv4Address(packed)
    except OSError:
        return None


def validate_and_pin_integration_url(
    url: str,
    *,
    settings: Settings,
    is_local_sandbox: bool = False,
    resolver: DnsResolverFn | None = None,
    field_name: str = "url",
) -> ValidatedIntegrationTarget:
    """Validate an external FHIR or SMART URL and pin resolved IP against SSRF/rebinding."""
    cleaned = url.strip().rstrip("/")
    if not cleaned:
        raise AppError(
            f"External integration {field_name} cannot be empty.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_integration_url",
        )

    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    raw_hostname = (parsed.hostname or "").lower()
    hostname = raw_hostname.rstrip(".")
    if not scheme or not hostname or parsed.username or parsed.password:
        raise AppError(
            f"External integration {field_name} must be a valid URL without credentials.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_integration_url",
        )
    if any(ch.isspace() or ch in {"%", "\\", "@"} for ch in raw_hostname):
        raise AppError(
            f"External integration {field_name} contains disallowed hostname encoding.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="ssrf_blocked_destination",
        )
    if parsed.fragment:
        raise AppError(
            f"External integration {field_name} must not contain URI fragments.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_integration_url",
        )

    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise AppError(
            f"External integration {field_name} specifies an invalid TCP port.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_integration_url",
        ) from exc

    # Explicitly allowlisted local dev/test sandbox origin bypasses ONLY private/HTTP checks
    # when `is_local_sandbox=True` and environment allows it (never staging/production).
    sandbox_origins = _parse_sandbox_origins(settings.integration_sandbox_allowed_origins)
    if (
        is_local_sandbox
        and settings.effective_integration_allow_sandbox_urls
        and scheme in {"http", "https"}
        and (scheme, hostname, port) in sandbox_origins
    ):
        return ValidatedIntegrationTarget(
            normalized_url=cleaned,
            hostname=hostname,
            port=port,
            pinned_ip=None,
            is_sandbox_exempt=True,
        )

    if scheme != "https":
        raise AppError(
            f"External integration {field_name} must use HTTPS unless explicitly "
            "allowlisted for an isolated local sandbox.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="ssrf_insecure_scheme_blocked",
        )

    if (
        hostname in _BLOCKED_HOSTNAMES
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
    ):
        raise AppError(
            f"Destination host for {field_name} is blocked by SSRF security policy.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="ssrf_blocked_destination",
        )

    # Reject literal standard IPv4/IPv6 AND alternate hex/octal/integer IPv4 notations.
    stripped_host = hostname.strip("[]")
    try:
        literal_ip = ipaddress.ip_address(stripped_host)
        if _is_prohibited_ip(literal_ip):
            raise AppError(
                f"Destination IP for {field_name} resolves to a prohibited network.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="ssrf_blocked_destination",
            )
        return ValidatedIntegrationTarget(
            normalized_url=cleaned,
            hostname=hostname,
            port=port,
            pinned_ip=str(literal_ip),
            is_sandbox_exempt=False,
        )
    except ValueError:
        alt_ip = _detect_alternate_ip_literal(stripped_host)
        if alt_ip is not None:
            if _is_prohibited_ip(alt_ip):
                raise AppError(
                    f"Alternate IP encoding for {field_name} resolves to a prohibited network.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                    error_code="ssrf_blocked_destination",
                ) from None
            return ValidatedIntegrationTarget(
                normalized_url=cleaned,
                hostname=hostname,
                port=port,
                pinned_ip=str(alt_ip),
                is_sandbox_exempt=False,
            )

    resolve_fn = resolver or _default_dns_resolver
    try:
        addr_info = resolve_fn(hostname, port)
    except OSError as exc:
        raise AppError(
            f"Unable to safely resolve destination host for {field_name}.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="ssrf_dns_resolution_failed",
        ) from exc

    if not addr_info:
        raise AppError(
            f"Destination host for {field_name} returned no resolvable IP addresses.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="ssrf_dns_resolution_failed",
        )

    pinned_ip: str | None = None
    for entry in addr_info:
        sockaddr = entry[4]
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        resolved_ip = ipaddress.ip_address(raw_ip)
        if _is_prohibited_ip(resolved_ip):
            raise AppError(
                f"Destination host for {field_name} resolves to a restricted private/metadata IP.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="ssrf_blocked_destination",
            )
        if pinned_ip is None:
            pinned_ip = str(resolved_ip)

    return ValidatedIntegrationTarget(
        normalized_url=cleaned,
        hostname=hostname,
        port=port,
        pinned_ip=pinned_ip,
        is_sandbox_exempt=False,
    )


def validate_outbound_integration_url(
    url: str,
    *,
    settings: Settings,
    is_local_sandbox: bool = False,
    resolver: DnsResolverFn | None = None,
    field_name: str = "url",
) -> str:
    """Validate an external FHIR or SMART endpoint URL and return normalized string."""
    return validate_and_pin_integration_url(
        url,
        settings=settings,
        is_local_sandbox=is_local_sandbox,
        resolver=resolver,
        field_name=field_name,
    ).normalized_url
