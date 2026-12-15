from typing import TypeVar

from sqlmodel import Session

from app.errors import not_found
from app.models import User

Owned = TypeVar("Owned")


def owned_or_404(
    session: Session,
    model: type[Owned],
    object_id: int,
    user: User,
    name: str,
) -> Owned:
    """Load a row the user owns. Missing, foreign or archived rows all answer 404."""
    row = session.get(model, object_id)
    if row is None or getattr(row, "user_id", None) != user.id:
        raise not_found(name)
    if getattr(row, "archived_at", None) is not None:
        raise not_found(name)
    return row
