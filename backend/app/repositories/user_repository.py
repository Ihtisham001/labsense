"""User repository for authentication and RBAC lookups."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.user import User, UserRole
from app.repositories.base import BaseRepository


class UserRepository(BaseRepository[User]):
    """Data-access operations for User entities."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, User)

    def get_by_id(self, id_val: object, *, for_update: bool = False) -> User | None:
        """Fetch a user by primary key with optional row lock for concurrency safety."""
        stmt = select(User).where(User.id == id_val)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(stmt)

    def get_by_email(self, email: str) -> User | None:
        """Fetch a user by normalized email address."""
        stmt = select(User).where(User.email == email.strip().lower())
        return self.session.scalar(stmt)

    def create_user(
        self,
        *,
        email: str,
        full_name: str,
        password_hash: str,
        role: UserRole = UserRole.PATIENT,
    ) -> User:
        """Persist a new User record."""
        user = User(
            email=email.strip().lower(),
            full_name=full_name.strip(),
            password_hash=password_hash,
            role=role,
            is_active=True,
        )
        self.session.add(user)
        self.session.flush()
        return user
