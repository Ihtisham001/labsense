"""Pytest fixtures for LabSense backend API and SQLAlchemy model tests."""

from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_db_session
from app.core.config import get_settings
from app.core.delivery import get_local_dev_mailbox
from app.core.email_delivery import get_local_dev_email_outbox
from app.core.rate_limit import reset_rate_limiter
from app.main import create_app
from app.models import Base


@pytest.fixture(autouse=True)
def clear_rate_limiter_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Generator[None, None, None]:
    """Isolate rate-limiter, dev mailbox, and private document storage per test."""
    storage_dir = tmp_path / "private_documents"
    monkeypatch.setenv("DOCUMENT_STORAGE_DIR", str(storage_dir))
    get_settings.cache_clear()
    reset_rate_limiter()
    get_local_dev_mailbox().clear()
    get_local_dev_email_outbox().clear()
    yield
    reset_rate_limiter()
    get_local_dev_mailbox().clear()
    get_local_dev_email_outbox().clear()
    get_settings.cache_clear()


@pytest.fixture()
def client() -> Generator[TestClient, None, None]:
    """Return a FastAPI TestClient instance."""
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def db_session() -> Generator[Session, None, None]:
    """Provide an isolated in-memory SQLite session for ORM and API tests."""
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def auth_client(db_session: Session) -> Generator[TestClient, None, None]:
    """Return a TestClient wired to the isolated in-memory database session."""
    app = create_app()

    def _override_db() -> Generator[Session, None, None]:
        yield db_session

    app.dependency_overrides[get_db_session] = _override_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
