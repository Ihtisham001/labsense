"""Invitation delivery-provider abstraction with isolated development mailbox."""

import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from fastapi import status

from app.core.config import Settings
from app.core.exceptions import AppError
from app.models.patient_invitation import InvitationChannel


@dataclass(frozen=True)
class InvitationDeliveryMessage:
    """Outbound invitation notification payload dispatched to email or SMS."""

    invitation_id: uuid.UUID
    organization_id: uuid.UUID
    organization_name: str
    channel: InvitationChannel
    recipient: str
    invitation_token: str
    verification_code: str
    expires_at: datetime


class InvitationDeliveryProvider(Protocol):
    """Contract for production SMTP/SES/Twilio or isolated development mailbox providers."""

    def send_invitation(self, message: InvitationDeliveryMessage) -> None:
        """Deliver an invitation token and channel verification code."""


class LocalDevMailboxDeliveryProvider:
    """Development/test-only in-memory outbox (never enabled in staging/production)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._messages: list[InvitationDeliveryMessage] = []

    def send_invitation(self, message: InvitationDeliveryMessage) -> None:
        """Record dispatched invitation locally without writing tokens to logs."""
        with self._lock:
            self._messages.append(message)

    def list_messages(self) -> list[InvitationDeliveryMessage]:
        """Return messages stored in the local dev mailbox (newest first)."""
        with self._lock:
            return list(reversed(self._messages))

    def clear(self) -> None:
        """Reset stored mailbox messages (used by test fixtures)."""
        with self._lock:
            self._messages.clear()


class UnconfiguredDeliveryProvider:
    """Fail-closed provider used in staging/production until real email/SMS is configured."""

    def send_invitation(self, message: InvitationDeliveryMessage) -> None:
        _ = message
        raise AppError(
            "Patient invitation email/SMS delivery provider is not configured.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="delivery_provider_not_configured",
        )


_local_dev_mailbox = LocalDevMailboxDeliveryProvider()


def get_local_dev_mailbox() -> LocalDevMailboxDeliveryProvider:
    """Return the shared isolated development mailbox instance."""
    return _local_dev_mailbox


def get_invitation_delivery_provider(settings: Settings) -> InvitationDeliveryProvider:
    """Resolve the active invitation delivery provider based on environment and config."""
    if (
        settings.environment in ("development", "test")
        and settings.effective_invitation_delivery_provider == "local_dev_mailbox"
    ):
        return _local_dev_mailbox
    return UnconfiguredDeliveryProvider()
