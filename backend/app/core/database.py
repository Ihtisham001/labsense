"""SQLAlchemy database engine, session factory, and connectivity helpers."""

from collections.abc import Generator

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)
settings = get_settings()

engine = create_engine(
    settings.database_url,
    echo=settings.db_echo,
    pool_pre_ping=True,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
)

SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


def get_db() -> Generator[Session, None, None]:
    """Provide a transactional SQLAlchemy session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def check_database_connection() -> bool:
    """Verify PostgreSQL connectivity using a lightweight SELECT 1 probe."""
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except SQLAlchemyError as exc:
        logger.warning(
            "Database readiness check failed",
            extra={"extra_data": {"error_type": type(exc).__name__}},
        )
        return False


def probe_migration_status() -> tuple[bool, str | None, str | None, str]:
    """Compare applied `alembic_version` against local Alembic script head."""
    from pathlib import Path

    head_revision: str | None = None
    try:
        alembic_ini = Path(__file__).resolve().parents[2] / "alembic.ini"
        if alembic_ini.is_file():
            from alembic.config import Config
            from alembic.script import ScriptDirectory

            cfg = Config(str(alembic_ini))
            cfg.set_main_option("script_location", str(alembic_ini.parent / "alembic"))
            heads = ScriptDirectory.from_config(cfg).get_heads()
            head_revision = heads[0] if heads else None
    except Exception:
        head_revision = None

    try:
        with engine.connect() as connection:
            current_revision = connection.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            ).scalar_one_or_none()
    except SQLAlchemyError as exc:
        logger.warning(
            "Migration revision probe failed",
            extra={"extra_data": {"error_type": type(exc).__name__}},
        )
        return False, None, head_revision, "unavailable"

    if current_revision is None:
        return False, None, head_revision, "uninitialized"
    if head_revision is not None and current_revision != head_revision:
        return False, str(current_revision), head_revision, "behind_head"
    return True, str(current_revision), head_revision, "up_to_date"
