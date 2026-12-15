from sqlmodel import Session

from app.models import AuditLog


def audit(
    session: Session,
    actor_id: int | None,
    action: str,
    target: str | None = None,
    meta: str | None = None,
) -> None:
    """Add one audit row. The caller commits."""
    session.add(AuditLog(actor_id=actor_id, action=action, target=target, meta_json=meta))
