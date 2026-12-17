"""FHIR CapabilityStatement discovery, parsing, and compatibility verification."""

from __future__ import annotations

from typing import Any

import httpx
from fastapi import status

from app.core.config import Settings
from app.core.exceptions import AppError
from app.fhir.constants import FHIR_MIME_TYPE
from app.integrations.ssrf import (
    DnsResolverFn,
    build_ssrf_safe_httpx_client,
    validate_and_pin_integration_url,
)

_SMART_OAUTH_URIS_EXT = (
    "http://fhir-registry.smarthealthit.org/StructureDefinition/oauth-uris"
)


def parse_capability_statement(payload: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized non-PHI capabilities from a FHIR R4 CapabilityStatement."""
    if not isinstance(payload, dict) or payload.get("resourceType") != "CapabilityStatement":
        raise AppError(
            "External server /metadata response is not a valid FHIR CapabilityStatement.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="invalid_capability_statement",
        )

    fhir_version = str(payload.get("fhirVersion") or "unknown")
    software = payload.get("software") if isinstance(payload.get("software"), dict) else {}
    instantiates = [
        str(item) for item in (payload.get("instantiates") or []) if isinstance(item, str)
    ]
    formats = [str(item) for item in (payload.get("format") or []) if isinstance(item, str)]

    rest_entries = payload.get("rest") if isinstance(payload.get("rest"), list) else []
    server_rest: dict[str, Any] = {}
    for entry in rest_entries:
        if isinstance(entry, dict) and entry.get("mode") == "server":
            server_rest = entry
            break
    if not server_rest and rest_entries and isinstance(rest_entries[0], dict):
        server_rest = rest_entries[0]

    resources_raw = (
        server_rest.get("resource") if isinstance(server_rest.get("resource"), list) else []
    )
    supported_resources: list[dict[str, Any]] = []
    for res in resources_raw:
        if not isinstance(res, dict) or not res.get("type"):
            continue
        interactions = [
            str(it.get("code"))
            for it in (res.get("interaction") or [])
            if isinstance(it, dict) and it.get("code")
        ]
        search_params = [
            str(sp.get("name"))
            for sp in (res.get("searchParam") or [])
            if isinstance(sp, dict) and sp.get("name")
        ]
        operations = [
            str(op.get("name"))
            for op in (res.get("operation") or [])
            if isinstance(op, dict) and op.get("name")
        ]
        supported_resources.append(
            {
                "type": str(res["type"]),
                "interactions": sorted(set(interactions)),
                "search_params": sorted(set(search_params)),
                "operations": sorted(set(operations)),
            }
        )

    system_interactions = sorted(
        {
            str(it.get("code"))
            for it in (server_rest.get("interaction") or [])
            if isinstance(it, dict) and it.get("code")
        }
    )
    system_operations = sorted(
        {
            str(op.get("name"))
            for op in (server_rest.get("operation") or [])
            if isinstance(op, dict) and op.get("name")
        }
    )

    smart_oauth_uris: dict[str, str] = {}
    security_obj = (
        server_rest.get("security") if isinstance(server_rest.get("security"), dict) else {}
    )
    for ext in security_obj.get("extension") or []:
        if isinstance(ext, dict) and ext.get("url") == _SMART_OAUTH_URIS_EXT:
            for sub in ext.get("extension") or []:
                if (
                    isinstance(sub, dict)
                    and isinstance(sub.get("url"), str)
                    and isinstance(sub.get("valueUri"), str)
                ):
                    smart_oauth_uris[sub["url"]] = sub["valueUri"]

    return {
        "fhir_version": fhir_version,
        "status": str(payload.get("status") or "unknown"),
        "software_name": software.get("name"),
        "software_version": software.get("version"),
        "formats": formats,
        "instantiates": instantiates,
        "system_interactions": system_interactions,
        "system_operations": system_operations,
        "smart_oauth_uris": smart_oauth_uris,
        "resources": supported_resources,
    }


def fetch_capability_statement(
    *,
    fhir_base_url: str,
    settings: Settings,
    is_local_sandbox: bool,
    http_client: httpx.Client | None = None,
    resolver: DnsResolverFn | None = None,
) -> dict[str, Any]:
    """Safely retrieve and parse external FHIR server CapabilityStatement via SSRF guard."""
    target = validate_and_pin_integration_url(
        fhir_base_url,
        settings=settings,
        is_local_sandbox=is_local_sandbox,
        resolver=resolver,
        field_name="fhir_base_url",
    )
    metadata_url = f"{target.normalized_url}/metadata"

    try:
        if http_client is not None:
            response = http_client.get(
                metadata_url,
                headers={"Accept": f"{FHIR_MIME_TYPE}, application/json"},
                follow_redirects=False,
                timeout=settings.integration_request_timeout_seconds,
            )
        else:
            with build_ssrf_safe_httpx_client(
                target=target,
                timeout_seconds=settings.integration_request_timeout_seconds,
            ) as client:
                response = client.get(
                    metadata_url,
                    headers={"Accept": f"{FHIR_MIME_TYPE}, application/json"},
                )
    except httpx.TimeoutException as exc:
        raise AppError(
            "Timed out waiting for external FHIR server CapabilityStatement.",
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            error_code="integration_timeout",
        ) from exc
    except httpx.HTTPError as exc:
        raise AppError(
            "Unable to reach external FHIR server /metadata endpoint.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="integration_unreachable",
        ) from exc

    if 300 <= response.status_code < 400:
        raise AppError(
            "External FHIR /metadata attempted an HTTP redirect, blocked by SSRF policy.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="ssrf_redirect_blocked",
        )
    if response.status_code >= 300:
        raise AppError(
            f"External FHIR /metadata returned unexpected HTTP {response.status_code}.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="integration_metadata_error",
        )

    try:
        raw_json = response.json()
    except ValueError as exc:
        raise AppError(
            "External FHIR /metadata response was not valid JSON.",
            status_code=status.HTTP_502_BAD_GATEWAY,
            error_code="invalid_capability_statement",
        ) from exc

    return parse_capability_statement(raw_json)


def verify_capability_support(
    capability_summary: dict[str, Any] | None,
    *,
    resource_type: str,
    bundle_type: str | None = None,
) -> str:
    """Confirm external CapabilityStatement supports the target resource/Bundle operation.

    Returns the preferred HTTP method/interaction (``"transaction"``, ``"update"``, or
    ``"create"``).
    """
    if not capability_summary:
        raise AppError(
            "External FHIR CapabilityStatement must be discovered before outbound transfer.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="capability_discovery_required",
        )

    fhir_version = str(capability_summary.get("fhir_version") or "")
    if fhir_version and not fhir_version.startswith("4.0"):
        raise AppError(
            f"External FHIR server advertises FHIR {fhir_version}, "
            "but LabSense exports R4 (4.0.1).",
            status_code=status.HTTP_409_CONFLICT,
            error_code="capability_fhir_version_mismatch",
        )

    if resource_type == "Bundle":
        sys_interactions = set(capability_summary.get("system_interactions") or [])
        if bundle_type == "transaction" and "transaction" not in sys_interactions:
            raise AppError(
                "External FHIR server does not advertise system-level 'transaction' interaction.",
                status_code=status.HTTP_409_CONFLICT,
                error_code="capability_transaction_unsupported",
            )
        if bundle_type != "transaction":
            resources_map = {
                r.get("type"): set(r.get("interactions") or [])
                for r in (capability_summary.get("resources") or [])
                if isinstance(r, dict)
            }
            bundle_interactions = resources_map.get("Bundle", set())
            if not (bundle_interactions & {"create", "update"}):
                raise AppError(
                    "External FHIR server does not support storing collection/document Bundles; "
                    "use transaction Bundle if supported.",
                    status_code=status.HTTP_409_CONFLICT,
                    error_code="capability_bundle_unsupported",
                )
            return "update" if "update" in bundle_interactions else "create"
        return "transaction"

    resources_map = {
        r.get("type"): set(r.get("interactions") or [])
        for r in (capability_summary.get("resources") or [])
        if isinstance(r, dict)
    }
    if resource_type not in resources_map:
        raise AppError(
            f"External FHIR server CapabilityStatement does not support '{resource_type}'.",
            status_code=status.HTTP_409_CONFLICT,
            error_code="capability_resource_unsupported",
        )
    interactions = resources_map[resource_type]
    if "update" in interactions:
        return "update"
    if "create" in interactions:
        return "create"
    raise AppError(
        f"External FHIR server supports '{resource_type}' read-only (no create/update).",
        status_code=status.HTTP_409_CONFLICT,
        error_code="capability_write_unsupported",
    )
