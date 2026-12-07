"""Append-only audit log repository (no updates or deletes permitted)."""

import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog


class AuditRepository:
    """Write-only persistence helper for immutable security, consent, and access audit logs."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def record(
        self,
        *,
        actor_user_id: uuid.UUID | None,
        organization_id: uuid.UUID | None = None,
        actor_role: str,
        action: str,
        resource_type: str,
        resource_id: str | None = None,
        outcome: str = "success",
        ip_address_hash: str | None = None,
        metadata_json: dict[str, Any] | None = None,
    ) -> AuditLog:
        """Append a sanitized AuditLog entry without PHI/credentials."""
        entry = AuditLog(
            actor_user_id=actor_user_id,
            organization_id=organization_id,
            actor_role=actor_role,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=outcome,
            ip_address_hash=ip_address_hash,
            metadata_json=metadata_json,
        )
        self.session.add(entry)
        return entry
