"""Base repository abstraction for SQLAlchemy data access."""

from typing import TypeVar

from sqlalchemy.orm import Session

from app.models.base import Base

ModelT = TypeVar("ModelT", bound=Base)


class BaseRepository[ModelT: Base]:
    """Minimal generic repository pattern to keep SQL queries isolated from routes."""

    def __init__(self, session: Session, model: type[ModelT]) -> None:
        self.session = session
        self.model = model

    def get_by_id(self, record_id: object) -> ModelT | None:
        """Fetch a single entity by primary key."""
        return self.session.get(self.model, record_id)
