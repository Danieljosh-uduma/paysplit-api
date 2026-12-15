"""One path for money coming in and transfer results coming back.

The HePaid webhook, the reconcile job and the admin test pay-in all call
these functions, so the ledger and the splitter always run the same way.
"""

import logging

from fastapi import BackgroundTasks
from sqlmodel import Session, select

from app import ledger
from app.emails import transfer_failed_email
from app.models import (
    Beneficiary,
    SalaryAccount,
    SalaryCredit,
    SplitAllocation,
    SplitRun,
    Transaction,
    User,
    utcnow,
)
from app.money import format_kobo
from app.notifications import notify, notify_split_run, send_or_queue
from app.providers.common import field
from app.splitter import recompute_run, run_split

log = logging.getLogger("paysplit.ingest")


def _data(payload: dict) -> dict:
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


def _pick(data: dict, *names: str) -> str:
    value = field(data, *names)
    if value:
        return value
    account = data.get("account")
    return field(account, *names) if isinstance(account, dict) else ""


def _payouts_id(destination: str) -> int:
    try:
        return int(destination.split(":", 1)[1])
    except (IndexError, ValueError):
        return 0


def ingest_salary_credit(
    session: Session,
    *,
    user_id: int,
    amount: int,
    provider_ref: str,
    trigger: str = "auto",
    admin_id: int | None = None,
    background: BackgroundTasks | None = None,
) -> tuple[SalaryCredit, SplitRun | None]:
    """Confirm a salary credit once, post the ledger, then run the split."""
    existing = session.exec(
        select(SalaryCredit).where(SalaryCredit.provider_ref == provider_ref)
    ).first()
    if existing is not None:
        return existing, None

    account = session.exec(
        select(SalaryAccount).where(SalaryAccount.user_id == user_id)
    ).first()
    credit = SalaryCredit(
        user_id=user_id,
        salary_account_id=account.id if account else 0,
        amount=amount,
        provider_ref=provider_ref,
        status="confirmed",
    )
    session.add(credit)
    session.flush()

    ledger.ensure_account(
        session, ledger.salary_code(user_id), f"Salary {user_id}", "liability", user_id
    )
    ledger.ensure_account(session, ledger.CLEARING, "Clearing", "asset")
    ledger.post_entry(
        session,
        transaction_id=None,
        entries=[
            (ledger.CLEARING, "debit", amount),
            (ledger.salary_code(user_id), "credit", amount),
        ],
    )
    session.flush()

    # run_split commits, so credit, ledger and run land in one transaction.
    run = run_split(session, user_id=user_id, trigger=trigger, admin_id=admin_id)
    user = session.get(User, user_id)
    if user is not None and run.status in {"success", "partial"}:
        notify_split_run(session, user, run, background)
    return credit, run


def _set_allocation(
    session: Session, transaction: Transaction, status: str, reason: str | None
) -> None:
    if transaction.split_run_id is None:
        return
    allocation = session.exec(
        select(SplitAllocation).where(
            SplitAllocation.split_run_id == transaction.split_run_id,
            SplitAllocation.destination_type == "beneficiary",
            SplitAllocation.destination_id == _payouts_id(transaction.destination),
        )
    ).first()
    if allocation is None:
        return
    allocation.status = status
    allocation.reason = reason
    if status == "failed":
        allocation.allocated_amount = 0
    session.add(allocation)


def _recompute_run_for(session: Session, transaction: Transaction) -> None:
    if transaction.split_run_id is None:
        return
    run = session.get(SplitRun, transaction.split_run_id)
    if run is not None:
        recompute_run(session, run)


def _beneficiary_name(session: Session, transaction: Transaction) -> str:
    beneficiary = session.get(Beneficiary, _payouts_id(transaction.destination))
    return beneficiary.name if beneficiary else "your beneficiary"


def settle_transfer(
    session: Session,
    transaction: Transaction,
    status: str,
    *,
    reason: str | None = None,
    background: BackgroundTasks | None = None,
) -> None:
    """Apply a provider result to a beneficiary transfer. Safe to call twice."""
    if status not in {"success", "failed", "retrying"}:
        return
    if transaction.status == status:
        return
    if status == "retrying":
        transaction.status = "retrying"
        transaction.updated_at = utcnow()
        session.add(transaction)
        session.commit()
        return

    if status == "success":
        transaction.status = "success"
        transaction.updated_at = utcnow()
        session.add(transaction)
        _set_allocation(session, transaction, "success", None)
        _recompute_run_for(session, transaction)
        session.commit()
        return

    # failed: post reversing lines once, then notify and email the user.
    transaction.status = "failed"
    transaction.updated_at = utcnow()
    session.add(transaction)
    ledger.reverse_entry(
        session,
        transaction_id=transaction.id,
        entries=[
            (transaction.source, "debit", transaction.amount),
            (transaction.destination, "credit", transaction.amount),
        ],
    )
    _set_allocation(session, transaction, "failed", "provider_error")
    _recompute_run_for(session, transaction)

    user = session.get(User, transaction.user_id)
    if user is not None:
        beneficiary = _beneficiary_name(session, transaction)
        amount_text = format_kobo(transaction.amount)
        body = f"We could not send {amount_text} to {beneficiary}. The money stays in your salary account."
        notify(session, user.id or 0, "Transfer failed", body)
        subject, text = transfer_failed_email(
            user.first_name, beneficiary, amount_text, transaction.ref, reason
        )
        send_or_queue(background, user.email, subject, text)
    session.commit()


def _handle_credit(
    session: Session, data: dict, event_id: str, background: BackgroundTasks | None
) -> dict:
    number = _pick(data, "accountNumber", "account_number", "virtualAccountNumber")
    reference = _pick(data, "reference", "provider_ref", "paymentReference") or event_id

    account = None
    if number:
        account = session.exec(
            select(SalaryAccount).where(SalaryAccount.account_number == number)
        ).first()
    if account is None and reference:
        account = session.exec(
            select(SalaryAccount).where(SalaryAccount.provider_ref == reference)
        ).first()
    if account is None:
        log.warning("Webhook credit found no salary account for %s", reference)
        return {"type": "virtual_account.credited", "status": "ignored"}

    try:
        amount = int(data.get("amount") or 0)
    except (TypeError, ValueError):
        amount = 0
    if amount <= 0:
        log.warning("Webhook credit has a bad amount for %s", reference)
        return {"type": "virtual_account.credited", "status": "ignored"}

    trigger = "admin" if data.get("trigger") == "admin" else "auto"
    admin_id = None
    if trigger == "admin":
        try:
            admin_id = int(data.get("admin_id"))
        except (TypeError, ValueError):
            admin_id = None

    credit, run = ingest_salary_credit(
        session,
        user_id=account.user_id,
        amount=amount,
        provider_ref=reference,
        trigger=trigger,
        admin_id=admin_id,
        background=background,
    )
    return {
        "type": "virtual_account.credited",
        "status": "confirmed",
        "credit_id": credit.id,
        "run_id": run.id if run else None,
    }


def _handle_transfer(
    session: Session,
    payload: dict,
    data: dict,
    event_type: str,
    background: BackgroundTasks | None,
) -> dict:
    reference = _pick(data, "reference", "transactionRef") or str(payload.get("reference") or "")
    transaction = None
    if reference:
        transaction = session.exec(
            select(Transaction).where(Transaction.ref == reference)
        ).first()
    if transaction is None:
        provider_ref = _pick(data, "id", "provider_ref", "transferReference")
        if provider_ref:
            transaction = session.exec(
                select(Transaction).where(Transaction.provider_ref == provider_ref)
            ).first()
    if transaction is None:
        log.warning("Webhook %s found no transaction for %s", event_type, reference)
        return {"type": event_type, "status": "ignored"}

    if event_type == "transfer.succeeded":
        settle_transfer(session, transaction, "success", background=background)
        return {"type": event_type, "status": "success", "transaction_id": transaction.id}

    reason = _pick(data, "reason", "failureReason", "message") or None
    settle_transfer(session, transaction, "failed", reason=reason, background=background)
    return {"type": event_type, "status": "failed", "transaction_id": transaction.id}


def process_hepaid_event(
    session: Session, payload: dict, background: BackgroundTasks | None = None
) -> dict:
    """Apply one verified HePaid event. Unknown events are ignored with 200."""
    event_type = str(payload.get("type") or payload.get("event_type") or "")
    data = _data(payload)
    event_id = str(payload.get("event_id") or payload.get("id") or data.get("event_id") or "")

    if event_type == "virtual_account.credited":
        return _handle_credit(session, data, event_id, background)
    if event_type.startswith("transfer."):
        return _handle_transfer(session, payload, data, event_type, background)
    return {"type": event_type, "status": "ignored"}
