from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from app.db import get_session
from app.errors import not_found
from app.models import Notification, User
from app.security import current_user

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("")
def list_notifications(
    user: User = Depends(current_user), session: Session = Depends(get_session)
) -> list[dict]:
    rows = session.exec(
        select(Notification)
        .where(Notification.user_id == user.id)
        .order_by(Notification.created_at.desc())
    ).all()
    return [
        {
            "id": item.id,
            "title": item.title,
            "body": item.body,
            "read": item.read_at is not None,
            "created_at": item.created_at,
        }
        for item in rows
    ]


@router.post("/{notification_id}/read")
def mark_read(
    notification_id: int,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> dict[str, bool]:
    item = session.get(Notification, notification_id)
    if item is None or item.user_id != user.id:
        raise not_found("Notification")
    item.read_at = item.read_at or datetime.now(timezone.utc)
    session.add(item)
    session.commit()
    return {"read": True}


@router.post("/read-all")
def mark_all_read(
    user: User = Depends(current_user), session: Session = Depends(get_session)
) -> dict[str, int]:
    rows = session.exec(
        select(Notification).where(
            Notification.user_id == user.id,
            Notification.read_at == None,  # noqa: E711
        )
    ).all()
    now = datetime.now(timezone.utc)
    for item in rows:
        item.read_at = now
        session.add(item)
    session.commit()
    return {"updated": len(rows)}
