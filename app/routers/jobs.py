import hmac

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlmodel import Session

from app.config import settings
from app.db import get_session
from app.reconcile import reconcile_transfers

router = APIRouter(prefix="/internal", tags=["internal"])


@router.post("/reconcile")
def run_reconcile(
    request: Request, session: Session = Depends(get_session)
) -> dict[str, int]:
    given = request.headers.get("X-Reconcile-Secret", "")
    if not given or not hmac.compare_digest(given, settings.jwt_secret):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid secret.")
    return reconcile_transfers(session)
