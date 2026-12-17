"""SMART on FHIR OAuth 2.0 Authorization Code + PKCE (S256) + OIDC client using Authlib."""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
from authlib.integrations.httpx_client import OAuth2Client
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from fastapi import status

from app.core.config import Settings
from app.core.exceptions import AppError
from app.integrations.ssrf import (
    DnsResolverFn,
    build_ssrf_safe_httpx_client,
    validate_and_pin_integration_url,
    validate_outbound_integration_url,
)

_MIN_PKCE_VERIFIER_LEN = 43
_SMART_FIXED_SCOPES = {
    "openid",
    "fhirUser",
    "profile",
    "email",
    "offline_access",
    "online_access",
    "launch",
    "launch/patient",
    "launch/encounter",
}
_SMART_RESOURCE_SCOPE_RE = re.compile(
    r"^(patient|user|system)/(\*|[A-Z][A-Za-z]+)\.(read|write|[cruds]{1,5})$"
)


@dataclass(frozen=True)
class SmartLaunchParameters:
    """Generated OAuth 2.0 authorization URL plus ephemeral secret verification material."""

    authorization_url: str
    raw_state: str
    state_hash: str
    code_verifier: str
    raw_nonce: str
    nonce_hash: str
    redirect_uri: str
    scope: str


@dataclass(frozen=True)
class SmartTokenExchangeResult:
    """Validated OAuth2/OIDC token bundle from SMART authorization/refresh exchange."""

    access_token: str
    refresh_token: str | None
    token_type: str
    expires_in: int
    scope: str
    subject_hash: str | None
    id_token_verified: bool


def validate_smart_redirect_uri(
    redirect_uri: str,
    *,
    configured_redirect_uri: str | None,
    settings: Settings,
) -> str:
    """Enforce exact redirect URI match against configured integration + server allowlist."""
    cleaned = redirect_uri.strip()
    if not cleaned:
        raise AppError(
            "SMART redirect_uri is required.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_smart_redirect_uri",
        )
    allowed = {
        item.strip()
        for item in settings.integration_allowed_redirect_uris.split(",")
        if item.strip()
    }
    if cleaned not in allowed:
        raise AppError(
            "Redirect URI does not match configured SMART on FHIR allowlist.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_smart_redirect_uri",
        )
    if configured_redirect_uri and configured_redirect_uri.strip() not in allowed:
        raise AppError(
            "Registered integration redirect_uri is outside the allowed server allowlist.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_smart_redirect_uri",
        )
    if configured_redirect_uri and cleaned != configured_redirect_uri.strip():
        raise AppError(
            "Redirect URI must match this integration's registered redirect_uri.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_smart_redirect_uri",
        )
    return cleaned


def validate_smart_scopes(raw_scopes: str | None) -> str:
    """Validate requested SMART on FHIR scopes against least-privilege SMART v1/v2 syntax."""
    raw = raw_scopes or ""
    if any(ch in "\r\n\t\v\f" for ch in raw):
        raise AppError(
            "SMART OAuth scopes must not contain control characters.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_smart_scope",
        )
    tokens = raw.strip().split(" ")
    tokens = [t for t in tokens if t]
    if not tokens:
        raise AppError(
            "At least one SMART on FHIR OAuth scope is required.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="invalid_smart_scope",
        )
    normalized: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        if token not in _SMART_FIXED_SCOPES and not _SMART_RESOURCE_SCOPE_RE.match(token):
            raise AppError(
                f"Unsupported or malformed SMART OAuth scope '{token}'.",
                status_code=status.HTTP_400_BAD_REQUEST,
                error_code="invalid_smart_scope",
            )
        if token not in seen:
            seen.add(token)
            normalized.append(token)
    return " ".join(normalized)


def create_smart_authorization_launch(
    *,
    authorize_url: str,
    client_id: str,
    redirect_uri: str,
    configured_redirect_uri: str | None,
    scopes: str,
    fhir_base_url: str,
    settings: Settings,
    is_local_sandbox: bool,
    resolver: DnsResolverFn | None = None,
) -> SmartLaunchParameters:
    """Construct a SMART App Launch Authorization Code + PKCE (S256) request URL."""
    validated_auth_url = validate_outbound_integration_url(
        authorize_url,
        settings=settings,
        is_local_sandbox=is_local_sandbox,
        resolver=resolver,
        field_name="smart_authorize_url",
    )
    validated_aud = validate_outbound_integration_url(
        fhir_base_url,
        settings=settings,
        is_local_sandbox=is_local_sandbox,
        resolver=resolver,
        field_name="fhir_base_url",
    )
    validated_redirect = validate_smart_redirect_uri(
        redirect_uri,
        configured_redirect_uri=configured_redirect_uri,
        settings=settings,
    )
    validated_scopes = validate_smart_scopes(scopes)

    raw_state = secrets.token_urlsafe(32)
    raw_nonce = secrets.token_urlsafe(24)
    code_verifier = secrets.token_urlsafe(64)
    assert len(code_verifier) >= _MIN_PKCE_VERIFIER_LEN
    code_challenge = create_s256_code_challenge(code_verifier)

    oauth_client = OAuth2Client(
        client_id=client_id,
        redirect_uri=validated_redirect,
        scope=validated_scopes,
        code_challenge_method="S256",
    )
    auth_url, _ = oauth_client.create_authorization_url(
        validated_auth_url,
        state=raw_state,
        code_challenge=code_challenge,
        code_challenge_method="S256",
        nonce=raw_nonce,
        aud=validated_aud,
        response_type="code",
    )
    return SmartLaunchParameters(
        authorization_url=auth_url,
        raw_state=raw_state,
        state_hash=hashlib.sha256(raw_state.encode("utf-8")).hexdigest(),
        code_verifier=code_verifier,
        raw_nonce=raw_nonce,
        nonce_hash=hashlib.sha256(raw_nonce.encode("utf-8")).hexdigest(),
        redirect_uri=validated_redirect,
        scope=validated_scopes,
    )


def _fetch_jwks(
    jwks_url: str,
    *,
    settings: Settings,
    is_local_sandbox: bool,
    http_client: httpx.Client | None = None,
    resolver: DnsResolverFn | None = None,
) -> dict[str, Any]:
    target = validate_and_pin_integration_url(
        jwks_url,
        settings=settings,
        is_local_sandbox=is_local_sandbox,
        resolver=resolver,
        field_name="smart_jwks_url",
    )
    try:
        if http_client is not None:
            resp = http_client.get(
                target.normalized_url,
                follow_redirects=False,
                timeout=settings.integration_request_timeout_seconds,
            )
        else:
            with build_ssrf_safe_httpx_client(
                target=target,
                timeout_seconds=settings.integration_request_timeout_seconds,
            ) as client:
                resp = client.get(target.normalized_url)
    except httpx.HTTPError as exc:
        raise AppError(
            "Unable to retrieve SMART OIDC JWKS keys.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="oidc_jwks_unreachable",
        ) from exc

    if 300 <= resp.status_code < 400:
        raise AppError(
            "SMART JWKS endpoint attempted an HTTP redirect, blocked by SSRF policy.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="ssrf_redirect_blocked",
        )
    if resp.status_code != 200:
        raise AppError(
            f"SMART OIDC JWKS endpoint returned HTTP {resp.status_code}.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="oidc_jwks_error",
        )
    data = resp.json()
    if not isinstance(data, dict) or not isinstance(data.get("keys"), list):
        raise AppError(
            "Malformed OIDC JWKS keyset payload.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="oidc_jwks_invalid",
        )
    return data


def _verify_oidc_id_token(
    *,
    id_token: str,
    issuer: str | None,
    expected_audience: str,
    expected_nonce_hash: str | None,
    jwks_url: str | None,
    settings: Settings,
    is_local_sandbox: bool,
    http_client: httpx.Client | None = None,
    resolver: DnsResolverFn | None = None,
) -> str | None:
    """Strictly validate OIDC id_token signature (via JWKS), iss, aud, exp, and nonce."""
    if not issuer:
        raise AppError(
            "OIDC issuer (smart_issuer) is required to validate SMART id_token.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="oidc_issuer_not_configured",
        )
    if not jwks_url:
        raise AppError(
            "OIDC JWKS URL (smart_jwks_url) is required to verify SMART id_token signature.",
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="oidc_jwks_not_configured",
        )

    jwks_payload = _fetch_jwks(
        jwks_url,
        settings=settings,
        is_local_sandbox=is_local_sandbox,
        http_client=http_client,
        resolver=resolver,
    )
    try:
        unverified_header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as exc:
        raise AppError(
            "Malformed SMART OIDC id_token header.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="oidc_invalid_id_token",
        ) from exc

    alg = unverified_header.get("alg")
    if alg not in {"RS256", "RS384", "RS512", "ES256", "ES384", "ES512"}:
        raise AppError(
            f"Unsupported SMART OIDC id_token algorithm {alg!r}.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="oidc_invalid_id_token",
        )

    kid = unverified_header.get("kid")
    valid_keys = [
        c
        for c in jwks_payload["keys"]
        if isinstance(c, dict) and (c.get("use") in {None, "sig"})
    ]
    if kid is None and len(valid_keys) > 1:
        raise AppError(
            "SMART OIDC id_token omitted 'kid' while multiple JWKS signing keys exist.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="oidc_key_mismatch",
        )
    matched_jwk: dict[str, Any] | None = None
    for candidate in valid_keys:
        if kid is None or candidate.get("kid") == kid:
            matched_jwk = candidate
            break
    if matched_jwk is None:
        raise AppError(
            "No matching JWK key found for SMART OIDC id_token signature.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="oidc_key_mismatch",
        )

    try:
        signing_key = jwt.PyJWK.from_dict(matched_jwk).key
        claims = jwt.decode(
            id_token,
            key=signing_key,
            algorithms=[alg],
            issuer=issuer.strip().rstrip("/"),
            audience=expected_audience,
            leeway=30,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise AppError(
            "SMART OIDC id_token failed signature, issuer, audience, or expiration check.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="oidc_invalid_id_token",
        ) from exc

    if expected_nonce_hash is not None:
        token_nonce = claims.get("nonce")
        if (
            not isinstance(token_nonce, str)
            or hashlib.sha256(token_nonce.encode("utf-8")).hexdigest() != expected_nonce_hash
        ):
            raise AppError(
                "SMART OIDC id_token nonce mismatch.",
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="oidc_nonce_mismatch",
            )

    sub = str(claims.get("sub") or "")
    return hashlib.sha256(sub.encode("utf-8")).hexdigest() if sub else None


def exchange_smart_authorization_code(
    *,
    token_url: str,
    client_id: str,
    client_secret: str | None,
    code: str,
    redirect_uri: str,
    code_verifier: str,
    expected_issuer: str | None,
    expected_audience: str,
    expected_nonce_hash: str | None,
    jwks_url: str | None,
    requested_scopes: str,
    settings: Settings,
    is_local_sandbox: bool,
    http_client: httpx.Client | None = None,
    resolver: DnsResolverFn | None = None,
) -> SmartTokenExchangeResult:
    """Exchange single-use authorization code + PKCE verifier at SMART token endpoint."""
    token_target = validate_and_pin_integration_url(
        token_url,
        settings=settings,
        is_local_sandbox=is_local_sandbox,
        resolver=resolver,
        field_name="smart_token_url",
    )

    form_data: dict[str, str] = {
        "grant_type": "authorization_code",
        "code": code.strip(),
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": code_verifier,
    }
    if client_secret:
        form_data["client_secret"] = client_secret

    try:
        if http_client is not None:
            resp = http_client.post(
                token_target.normalized_url,
                data=form_data,
                follow_redirects=False,
                timeout=settings.integration_request_timeout_seconds,
            )
        else:
            with build_ssrf_safe_httpx_client(
                target=token_target,
                timeout_seconds=settings.integration_request_timeout_seconds,
            ) as client:
                resp = client.post(token_target.normalized_url, data=form_data)
    except httpx.TimeoutException as exc:
        raise AppError(
            "Timed out waiting for SMART token endpoint.",
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            error_code="smart_token_timeout",
        ) from exc
    except httpx.HTTPError as exc:
        raise AppError(
            "Unable to reach SMART authorization token endpoint.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="smart_token_unreachable",
        ) from exc

    if 300 <= resp.status_code < 400:
        raise AppError(
            "SMART token endpoint attempted an HTTP redirect, blocked by SSRF policy.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="ssrf_redirect_blocked",
        )
    if resp.status_code != 200:
        raise AppError(
            f"SMART token endpoint rejected authorization exchange (HTTP {resp.status_code}).",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="smart_token_exchange_failed",
        )

    payload = resp.json()
    if not isinstance(payload, dict) or not payload.get("access_token"):
        raise AppError(
            "SMART token endpoint returned an invalid token payload.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="smart_invalid_token_response",
        )

    granted_scope = str(payload.get("scope") or requested_scopes).strip()
    if not granted_scope:
        raise AppError(
            "SMART token response omitted granted scopes.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="smart_missing_scope",
        )

    requested_tokens = set(requested_scopes.split())
    id_token = payload.get("id_token")
    subject_hash: str | None = None
    id_token_verified = False
    if "openid" in requested_tokens or id_token is not None:
        if not isinstance(id_token, str) or not id_token.strip():
            raise AppError(
                "SMART OIDC launch requested 'openid' scope but server omitted id_token.",
                status_code=status.HTTP_401_UNAUTHORIZED,
                error_code="oidc_id_token_missing",
            )
        subject_hash = _verify_oidc_id_token(
            id_token=id_token.strip(),
            issuer=expected_issuer,
            expected_audience=expected_audience,
            expected_nonce_hash=expected_nonce_hash,
            jwks_url=jwks_url,
            settings=settings,
            is_local_sandbox=is_local_sandbox,
            http_client=http_client,
            resolver=resolver,
        )
        id_token_verified = True

    expires_in = int(payload.get("expires_in") or 300)
    return SmartTokenExchangeResult(
        access_token=str(payload["access_token"]),
        refresh_token=(
            str(payload["refresh_token"]) if payload.get("refresh_token") else None
        ),
        token_type=str(payload.get("token_type") or "Bearer"),
        expires_in=max(expires_in, 1),
        scope=granted_scope,
        subject_hash=subject_hash,
        id_token_verified=id_token_verified,
    )


def exchange_smart_refresh_token(
    *,
    token_url: str,
    client_id: str,
    client_secret: str | None,
    refresh_token: str,
    scope: str | None,
    settings: Settings,
    is_local_sandbox: bool,
    http_client: httpx.Client | None = None,
    resolver: DnsResolverFn | None = None,
) -> SmartTokenExchangeResult:
    """Refresh an expired/expiring SMART access token using an encrypted refresh token."""
    token_target = validate_and_pin_integration_url(
        token_url,
        settings=settings,
        is_local_sandbox=is_local_sandbox,
        resolver=resolver,
        field_name="smart_token_url",
    )
    form_data: dict[str, str] = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
    }
    if client_secret:
        form_data["client_secret"] = client_secret
    if scope:
        form_data["scope"] = scope

    try:
        if http_client is not None:
            resp = http_client.post(
                token_target.normalized_url,
                data=form_data,
                follow_redirects=False,
                timeout=settings.integration_request_timeout_seconds,
            )
        else:
            with build_ssrf_safe_httpx_client(
                target=token_target,
                timeout_seconds=settings.integration_request_timeout_seconds,
            ) as client:
                resp = client.post(token_target.normalized_url, data=form_data)
    except httpx.HTTPError as exc:
        raise AppError(
            "Unable to refresh SMART OAuth2 access token.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="smart_refresh_failed",
        ) from exc

    if 300 <= resp.status_code < 400:
        raise AppError(
            "SMART token endpoint attempted an HTTP redirect, blocked by SSRF policy.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="ssrf_redirect_blocked",
        )
    if resp.status_code != 200:
        raise AppError(
            f"SMART token refresh rejected (HTTP {resp.status_code}). Re-authorization required.",
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_code="smart_refresh_rejected",
        )

    payload = resp.json()
    if not isinstance(payload, dict) or not payload.get("access_token"):
        raise AppError(
            "SMART token refresh returned an invalid payload.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="smart_invalid_token_response",
        )

    expires_in = int(payload.get("expires_in") or 300)
    return SmartTokenExchangeResult(
        access_token=str(payload["access_token"]),
        refresh_token=(
            str(payload["refresh_token"]) if payload.get("refresh_token") else refresh_token
        ),
        token_type=str(payload.get("token_type") or "Bearer"),
        expires_in=max(expires_in, 1),
        scope=str(payload.get("scope") or scope or ""),
        subject_hash=None,
        id_token_verified=False,
    )
