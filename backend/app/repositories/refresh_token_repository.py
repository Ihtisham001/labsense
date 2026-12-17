"""Refresh-token repository for hashed token storage, rotation, and revocation."""

import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.refresh_token import RefreshToken
from app.repositories.base import BaseRepository


class RefreshTokenRepository(BaseRepository[RefreshToken]):
    """Data-access operations for RefreshToken records."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, RefreshToken)

    def get_by_token_hash(
        self, token_hash: str, *, for_update: bool = False
    ) -> RefreshToken | None:
        """Fetch a refresh-token record by its SHA-256 hash."""
        stmt = select(RefreshToken).where(RefreshToken.token_hash == token_hash)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(stmt)

    def create_token(
        self,
        *,
        user_id: uuid.UUID,
        token_hash: str,
        token_family_id: uuid.UUID,
        expires_at: datetime,
    ) -> RefreshToken:
        """Create and flush a hashed refresh-token record."""
        record = RefreshToken(
            user_id=user_id,
            token_hash=token_hash,
            token_family_id=token_family_id,
            expires_at=expires_at,
        )
        self.session.add(record)
        self.session.flush()
        return record

    def revoke_family(
        self,
        *,
        token_family_id: uuid.UUID,
        revoked_at: datetime,
        reason: str,
    ) -> None:
        """Revoke all active tokens within a refresh-token family (e.g., on reuse)."""
        stmt = (
            update(RefreshToken)
            .where(
                RefreshToken.token_family_id == token_family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at, revocation_reason=reason)
        )
        self.session.execute(stmt)

    def revoke_all_for_user(
        self,
        *,
        user_id: uuid.UUID,
        revoked_at: datetime,
        reason: str,
    ) -> int:
        """Revoke all active refresh tokens belonging to a user."""
        stmt = (
            update(RefreshToken)
            .where(
                RefreshToken.user_id == user_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at, revocation_reason=reason)
        )
        result = self.session.execute(stmt)
        return int(getattr(result, "rowcount", 0) or 0)
