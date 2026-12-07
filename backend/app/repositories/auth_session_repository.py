"""Repository for persistent authentication sessions enabling immediate revocation."""

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.auth_session import AuthSession
from app.repositories.base import BaseRepository


class AuthSessionRepository(BaseRepository[AuthSession]):
    """Data-access operations for AuthSession entities."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, AuthSession)

    def create_session(
        self,
        *,
        session_id: uuid.UUID,
        user_id: uuid.UUID,
        expires_at: datetime,
    ) -> AuthSession:
        """Create and flush a new AuthSession record."""
        record = AuthSession(
            id=session_id,
            user_id=user_id,
            expires_at=expires_at,
        )
        self.session.add(record)
        self.session.flush()
        return record

    def get_active_or_any(self, session_id: uuid.UUID) -> AuthSession | None:
        """Fetch a session by ID."""
        stmt = select(AuthSession).where(AuthSession.id == session_id)
        return self.session.scalar(stmt)

    def revoke_session(
        self,
        *,
        session_id: uuid.UUID,
        revoked_at: datetime,
        reason: str,
    ) -> None:
        """Revoke an auth session if not already revoked."""
        record = self.get_active_or_any(session_id)
        if record is not None and record.revoked_at is None:
            record.revoked_at = revoked_at
            record.revocation_reason = reason
            self.session.flush()
