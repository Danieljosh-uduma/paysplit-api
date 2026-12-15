import json

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.config import settings
from app.db import get_session
from app.ingestion import process_hepaid_event
from app.models import WebhookEvent, utcnow
from app.providers.hepaid import verify_webhook

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/hepaid")
async def hepaid_webhook(
    request: Request,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
) -> dict:
    raw = await request.body()
    if not settings.hepaid_webhook_secret:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Webhook secret is not set.")
    header = request.headers.get("HePaid-Signature", "")
    if not verify_webhook(raw, header, settings.hepaid_webhook_secret):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid webhook signature.")

    try:
        payload = json.loads(raw)
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid JSON.")
    if not isinstance(payload, dict):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid event.")

    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    event_id = str(payload.get("event_id") or payload.get("id") or data.get("event_id") or "")
    if not event_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Missing event id.")

    existing = session.exec(
        select(WebhookEvent).where(WebhookEvent.event_id == event_id)
    ).first()
    if existing is not None:
        return {"ok": True, "duplicate": True}

    event = WebhookEvent(
        provider="hepaid",
        event_id=event_id,
        type=str(payload.get("type") or payload.get("event_type") or "")[:64],
        payload_json=raw.decode(errors="replace"),
    )
    session.add(event)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return {"ok": True, "duplicate": True}

    result = process_hepaid_event(session, payload, background)
    event.processed_at = utcnow()
    session.add(event)
    session.commit()
    return {"ok": True, **result}
