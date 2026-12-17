"""Isolated development-only SMART on FHIR R4 OAuth 2.0 + PKCE + OIDC sandbox.

Synthetically generates ephemeral RS256 keys at startup, accepts only test sandbox
clients configured via SMART_SANDBOX_* env vars, validates PKCE (S256) strictly,
and mints single-use authorization codes, refresh tokens, and OIDC id_tokens.

NEVER deploy this container in production or connect real healthcare credentials.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Form, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, RedirectResponse

app = FastAPI(
    title="LabSense Isolated SMART on FHIR Sandbox",
    version="0.1.0",
    docs_url=None,
    redoc_url=None,
)

_CLIENT_ID = os.getenv("SMART_SANDBOX_CLIENT_ID", "labsense-sandbox-client")
_CLIENT_SECRET = os.getenv("SMART_SANDBOX_CLIENT_SECRET", "labsense-sandbox-secret-change-in-env")
_PUBLIC_ISSUER = os.getenv("SMART_SANDBOX_ISSUER", "http://smart-sandbox:8095")
_KEY_ID = "labsense-smart-sandbox-rs256-v1"

# Ephemeral RS256 signing keypair generated at container start (zero committed private keys)
_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PUBLIC_KEY = _PRIVATE_KEY.public_key()
_JWK_PUBLIC = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(_PUBLIC_KEY))
_JWK_PUBLIC.update({"kid": _KEY_ID, "use": "sig", "alg": "RS256"})

_AUTH_CODES: dict[str, dict[str, Any]] = {}
_REFRESH_TOKENS: dict[str, dict[str, Any]] = {}


def _pkce_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "sandbox": True, "profile": "smart-on-fhir-dev-only"}


@app.get("/.well-known/smart-configuration")
def smart_configuration(request: Request) -> JSONResponse:
    base = _PUBLIC_ISSUER.rstrip("/")
    req_base = str(request.base_url).rstrip("/")
    return JSONResponse(
        {
            "issuer": base,
            "jwks_uri": f"{base}/jwks",
            "authorization_endpoint": f"{req_base}/authorize",
            "token_endpoint": f"{base}/token",
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "response_types_supported": ["code"],
            "code_challenge_methods_supported": ["S256"],
            "scopes_supported": [
                "openid",
                "fhirUser",
                "offline_access",
                "patient/*.read",
                "user/*.read",
                "user/*.write",
            ],
            "capabilities": [
                "launch-standalone",
                "client-confidential-symmetric",
                "client-public",
                "sso-openid-connect",
                "context-standalone-patient",
                "permission-offline",
            ],
            "synthetic_sandbox_only": True,
        }
    )


@app.get("/jwks")
def jwks() -> dict[str, Any]:
    return {"keys": [_JWK_PUBLIC]}


@app.get("/authorize")
def authorize(
    response_type: str = Query(...),
    client_id: str = Query(...),
    redirect_uri: str = Query(...),
    scope: str = Query(default="openid fhirUser"),
    state: str = Query(...),
    code_challenge: str = Query(...),
    code_challenge_method: str = Query(...),
    aud: str | None = Query(default=None),
    nonce: str | None = Query(default=None),
) -> RedirectResponse:
    if response_type != "code":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="unsupported_response_type"
        )
    if not hmac.compare_digest(client_id, _CLIENT_ID):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="unauthorized_client")
    if code_challenge_method != "S256" or len(code_challenge) < 32:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid_pkce_challenge"
        )
    if not redirect_uri.startswith(("http://localhost:", "http://127.0.0.1:")):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid_redirect_uri")

    code = f"smartcode-{secrets.token_urlsafe(24)}"
    _AUTH_CODES[code] = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "code_challenge": code_challenge,
        "aud": aud,
        "nonce": nonce,
        "expires_at": time.time() + 180,
    }
    sep = "&" if "?" in redirect_uri else "?"
    target = f"{redirect_uri}{sep}{urlencode({'code': code, 'state': state})}"
    return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)


def _issue_tokens(*, client_id: str, scope: str, nonce: str | None) -> dict[str, Any]:
    now = int(time.time())
    access_token = f"sandbox-at-{secrets.token_urlsafe(24)}"
    refresh_token = f"sandbox-rt-{secrets.token_urlsafe(24)}"
    _REFRESH_TOKENS[refresh_token] = {
        "client_id": client_id,
        "scope": scope,
        "expires_at": now + 3600,
    }

    id_claims: dict[str, Any] = {
        "iss": _PUBLIC_ISSUER,
        "sub": "synthetic-sandbox-practitioner-01",
        "aud": client_id,
        "iat": now,
        "exp": now + 900,
        "fhirUser": "Practitioner/synthetic-sandbox-01",
    }
    if nonce:
        id_claims["nonce"] = nonce

    id_token = jwt.encode(id_claims, _PRIVATE_KEY, algorithm="RS256", headers={"kid": _KEY_ID})
    return {
        "access_token": access_token,
        "token_type": "Bearer",
        "expires_in": 900,
        "scope": scope,
        "refresh_token": refresh_token,
        "id_token": id_token,
        "patient": "synthetic-sandbox-patient",
    }


@app.post("/token")
def token(
    grant_type: str = Form(...),
    client_id: str = Form(...),
    client_secret: str | None = Form(default=None),
    code: str | None = Form(default=None),
    redirect_uri: str | None = Form(default=None),
    code_verifier: str | None = Form(default=None),
    refresh_token: str | None = Form(default=None),
) -> JSONResponse:
    if not hmac.compare_digest(client_id, _CLIENT_ID):
        return JSONResponse({"error": "invalid_client"}, status_code=status.HTTP_401_UNAUTHORIZED)
    if client_secret is not None and not hmac.compare_digest(client_secret, _CLIENT_SECRET):
        return JSONResponse({"error": "invalid_client"}, status_code=status.HTTP_401_UNAUTHORIZED)

    if grant_type == "authorization_code":
        if not code or code not in _AUTH_CODES:
            return JSONResponse({"error": "invalid_grant"}, status_code=status.HTTP_400_BAD_REQUEST)
        entry = _AUTH_CODES.pop(code)
        if time.time() > float(entry["expires_at"]):
            return JSONResponse({"error": "invalid_grant"}, status_code=status.HTTP_400_BAD_REQUEST)
        if entry["redirect_uri"] != redirect_uri:
            return JSONResponse({"error": "invalid_grant"}, status_code=status.HTTP_400_BAD_REQUEST)
        if not code_verifier or not hmac.compare_digest(
            _pkce_s256(code_verifier), entry["code_challenge"]
        ):
            return JSONResponse({"error": "invalid_grant"}, status_code=status.HTTP_400_BAD_REQUEST)
        return JSONResponse(
            _issue_tokens(client_id=client_id, scope=entry["scope"], nonce=entry.get("nonce"))
        )

    if grant_type == "refresh_token":
        if not refresh_token or refresh_token not in _REFRESH_TOKENS:
            return JSONResponse({"error": "invalid_grant"}, status_code=status.HTTP_400_BAD_REQUEST)
        entry = _REFRESH_TOKENS.pop(refresh_token)
        if time.time() > float(entry["expires_at"]) or entry["client_id"] != client_id:
            return JSONResponse({"error": "invalid_grant"}, status_code=status.HTTP_400_BAD_REQUEST)
        return JSONResponse(
            _issue_tokens(client_id=client_id, scope=entry["scope"], nonce=None)
        )

    return JSONResponse(
        {"error": "unsupported_grant_type"}, status_code=status.HTTP_400_BAD_REQUEST
    )
