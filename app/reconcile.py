import logging
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from app.ingestion import settle_transfer
from app.models import Transaction, utcnow
from app.providers.base import ProviderError
from app.providers.hepaid import provider as hepaid

log = logging.getLogger("paysplit.reconcile")

MIN_AGE_MINUTES = 2


def _older_than(moment: datetime, cutoff: datetime) -> bool:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment < cutoff


def reconcile_transfers(session: Session) -> dict[str, int]:
    """Ask HePaid about old pending transfers and apply the result."""
    cutoff = utcnow() - timedelta(minutes=MIN_AGE_MINUTES)
    transfers = session.exec(
        select(Transaction).where(
            Transaction.type == "beneficiary_transfer",
            Transaction.status.in_(["pending", "retrying"]),
        )
    ).all()
    transfers = [item for item in transfers if _older_than(item.updated_at, cutoff)]

    checked = 0
    updated = 0
    for transaction in transfers:
        if not transaction.provider_ref:
            continue
        checked += 1
        try:
            status = hepaid.transfer_status(transaction.provider_ref)
        except ProviderError as error:
            log.warning("Reconcile %s failed: %s", transaction.ref, error)
            continue
        if status == "pending":
            settle_transfer(session, transaction, "retrying")
            continue
        settle_transfer(session, transaction, status)
        updated += 1
    session.commit()
    return {"checked": checked, "updated": updated}
