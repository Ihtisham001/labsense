"""Transactional email delivery abstraction for account verification and password reset."""

from __future__ import annotations

import smtplib
import threading
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from typing import Protocol

from fastapi import status

from app.core.config import Settings
from app.core.exceptions import AppError


@dataclass(frozen=True)
class TransactionalEmailMessage:
    """Outbound account security email payload (tokens stay out of structured logs)."""

    category: str
    recipient_email: str
    subject: str
    body_text: str
    action_url: str
    raw_token: str
    expires_at: datetime


class TransactionalEmailProvider(Protocol):
    """Contract for SMTP/external email providers or isolated development mailbox."""

    def send_email(self, message: TransactionalEmailMessage) -> None:
        """Deliver a transactional account security message."""


class LocalDevEmailProvider:
    """Development/test-only in-memory outbox (never enabled in staging/production)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._messages: list[TransactionalEmailMessage] = []

    def send_email(self, message: TransactionalEmailMessage) -> None:
        """Store message in memory cleanly without writing raw tokens to logs."""
        with self._lock:
            self._messages.append(message)

    def list_messages(self) -> list[TransactionalEmailMessage]:
        """Return newest-first outbound messages captured during dev/testing."""
        with self._lock:
            return list(reversed(self._messages))

    def clear(self) -> None:
        """Clear captured messages between automated test cases."""
        with self._lock:
            self._messages.clear()


class SmtpEmailProvider:
    """Real SMTP transactional email sender over TLS/STARTTLS."""

    def __init__(self, settings: Settings) -> None:
        self.host = (settings.smtp_host or "").strip()
        self.port = settings.smtp_port
        self.username = settings.smtp_username
        self.password = settings.smtp_password
        self.use_tls = settings.smtp_use_tls
        self.from_address = settings.email_from_address

    def send_email(self, message: TransactionalEmailMessage) -> None:
        email_msg = EmailMessage()
        email_msg["Subject"] = message.subject
        email_msg["From"] = self.from_address
        email_msg["To"] = message.recipient_email
        email_msg.set_content(message.body_text)

        try:
            with smtplib.SMTP(self.host, self.port, timeout=10.0) as smtp:
                if self.use_tls:
                    smtp.starttls()
                if self.username and self.password:
                    smtp.login(self.username, self.password)
                smtp.send_message(email_msg)
        except OSError as exc:
            raise AppError(
                "Transactional email service is temporarily unavailable.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_code="email_delivery_failed",
            ) from exc


class UnconfiguredFailClosedEmailProvider:
    """Fail-closed provider preventing silent false email-sent claims in staging/production."""

    def send_email(self, message: TransactionalEmailMessage) -> None:
        _ = message
        raise AppError(
            "Transactional email delivery provider is not configured.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="email_provider_not_configured",
        )


_local_dev_email_outbox = LocalDevEmailProvider()


def get_local_dev_email_outbox() -> LocalDevEmailProvider:
    """Return shared isolated local development email outbox."""
    return _local_dev_email_outbox


def get_transactional_email_provider(settings: Settings) -> TransactionalEmailProvider:
    """Resolve active transactional email provider with strict staging/prod fail-closed guard."""
    provider = settings.effective_email_provider
    if provider == "smtp":
        return SmtpEmailProvider(settings)
    if provider == "local_dev_mailbox" and settings.environment in ("development", "test"):
        return _local_dev_email_outbox
    return UnconfiguredFailClosedEmailProvider()
