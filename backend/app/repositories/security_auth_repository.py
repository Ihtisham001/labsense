"""Repositories for TOTP MFA recovery codes, login challenges, and security tokens."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.models.security_auth import (
    AccountSecurityToken,
    MfaChallenge,
    MfaRecoveryCode,
    SecurityTokenPurpose,
)


class MfaRepository:
    """Data access helpers for MFA login challenges and hashed backup recovery codes."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def create_challenge(
        self,
        *,
        user_id: uuid.UUID,
        token_hash: str,
        expires_at: datetime,
        max_attempts: int,
        ip_address_hash: str | None = None,
    ) -> MfaChallenge:
        record = MfaChallenge(
            user_id=user_id,
            token_hash=token_hash,
            expires_at=expires_at,
            max_attempts=max_attempts,
            ip_address_hash=ip_address_hash,
        )
        self.session.add(record)
        self.session.flush()
        return record

    def get_challenge_by_hash(
        self, token_hash: str, *, for_update: bool = False
    ) -> MfaChallenge | None:
        stmt = select(MfaChallenge).where(MfaChallenge.token_hash == token_hash)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(stmt)

    def replace_recovery_codes(self, *, user_id: uuid.UUID, code_hashes: list[str]) -> None:
        self.session.execute(
            delete(MfaRecoveryCode).where(MfaRecoveryCode.user_id == user_id)
        )
        for code_hash in code_hashes:
            self.session.add(MfaRecoveryCode(user_id=user_id, code_hash=code_hash))
        self.session.flush()

    def delete_recovery_codes(self, *, user_id: uuid.UUID) -> None:
        self.session.execute(
            delete(MfaRecoveryCode).where(MfaRecoveryCode.user_id == user_id)
        )
        self.session.flush()

    def find_unused_recovery_code(
        self, *, user_id: uuid.UUID, code_hash: str, for_update: bool = False
    ) -> MfaRecoveryCode | None:
        stmt = select(MfaRecoveryCode).where(
            MfaRecoveryCode.user_id == user_id,
            MfaRecoveryCode.code_hash == code_hash,
            MfaRecoveryCode.used_at.is_(None),
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(stmt)

    def invalidate_pending_challenges(
        self, *, user_id: uuid.UUID, now: datetime
    ) -> int:
        """Invalidate unconsumed MFA login challenges (e.g. after password reset)."""
        stmt = (
            update(MfaChallenge)
            .where(
                MfaChallenge.user_id == user_id,
                MfaChallenge.consumed_at.is_(None),
            )
            .values(consumed_at=now)
        )
        result = self.session.execute(stmt)
        return int(getattr(result, "rowcount", 0) or 0)

    def count_unused_recovery_codes(self, *, user_id: uuid.UUID) -> int:
        stmt = select(func.count(MfaRecoveryCode.id)).where(
            MfaRecoveryCode.user_id == user_id,
            MfaRecoveryCode.used_at.is_(None),
        )
        return int(self.session.scalar(stmt) or 0)


class SecurityTokenRepository:
    """Persistence helpers for hashed single-use email verification and password reset tokens."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def invalidate_pending_tokens(
        self,
        *,
        user_id: uuid.UUID,
        purpose: SecurityTokenPurpose,
        invalidated_at: datetime,
    ) -> None:
        stmt = (
            update(AccountSecurityToken)
            .where(
                AccountSecurityToken.user_id == user_id,
                AccountSecurityToken.purpose == purpose,
                AccountSecurityToken.consumed_at.is_(None),
                AccountSecurityToken.invalidated_at.is_(None),
            )
            .values(invalidated_at=invalidated_at)
        )
        self.session.execute(stmt)

    def create_token(
        self,
        *,
        user_id: uuid.UUID,
        purpose: SecurityTokenPurpose,
        token_hash: str,
        expires_at: datetime,
        max_attempts: int,
    ) -> AccountSecurityToken:
        record = AccountSecurityToken(
            user_id=user_id,
            purpose=purpose,
            token_hash=token_hash,
            expires_at=expires_at,
            max_attempts=max_attempts,
        )
        self.session.add(record)
        self.session.flush()
        return record

    def get_by_hash(
        self,
        *,
        token_hash: str,
        purpose: SecurityTokenPurpose,
        for_update: bool = False,
    ) -> AccountSecurityToken | None:
        stmt = select(AccountSecurityToken).where(
            AccountSecurityToken.token_hash == token_hash,
            AccountSecurityToken.purpose == purpose,
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(stmt)
