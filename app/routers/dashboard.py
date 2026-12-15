from calendar import monthrange
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import func
from sqlmodel import Session, select

from app import ledger
from app.db import get_session
from app.models import (
    Beneficiary,
    Notification,
    SalaryAccount,
    SalaryCredit,
    SplitRun,
    Transaction,
    User,
    Wallet,
)
from app.security import current_user

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


def _next_payday(day: int | None, today: datetime) -> str | None:
    if day is None:
        return None
    current = today.date()
    candidate_day = min(day, monthrange(current.year, current.month)[1])
    candidate = current.replace(day=candidate_day)
    if candidate < current:
        first_next_month = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
        candidate = first_next_month.replace(
            day=min(day, monthrange(first_next_month.year, first_next_month.month)[1])
        )
    return candidate.isoformat()


@router.get("")
def read_dashboard(
    user: User = Depends(current_user), session: Session = Depends(get_session)
) -> dict:
    """Return the signed-in user's real ledger and activity data for the dashboard."""
    now = datetime.now(timezone.utc)
    first_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    wallet_rows = session.exec(
        select(Wallet)
        .where(Wallet.user_id == user.id, Wallet.archived_at == None)  # noqa: E711
        .order_by(Wallet.created_at.asc())
    ).all()
    account = session.exec(
        select(SalaryAccount).where(SalaryAccount.user_id == user.id)
    ).first()
    balances = ledger.balances(session)
    wallet_data = [
        {
            "id": wallet.id,
            "name": wallet.name,
            "category": wallet.category,
            "balance": balances.get(ledger.wallet_code(wallet.id or 0), 0),
            "target_amount": wallet.target_amount,
        }
        for wallet in wallet_rows
    ]

    credits = session.exec(
        select(SalaryCredit)
        .where(
            SalaryCredit.user_id == user.id,
            SalaryCredit.status == "confirmed",
            SalaryCredit.received_at >= first_month - timedelta(days=275),
        )
        .order_by(SalaryCredit.received_at.asc())
    ).all()
    allocation_transactions = session.exec(
        select(Transaction).where(
            Transaction.user_id == user.id,
            Transaction.status == "success",
            Transaction.type.in_(["wallet_allocation", "beneficiary_transfer"]),
            Transaction.created_at >= first_month - timedelta(days=275),
        )
    ).all()
    transactions = session.exec(
        select(Transaction)
        .where(Transaction.user_id == user.id)
        .order_by(Transaction.created_at.desc())
        .limit(12)
    ).all()
    successful_allocations = session.exec(
        select(func.coalesce(func.sum(Transaction.amount), 0)).where(
            Transaction.user_id == user.id,
            Transaction.status == "success",
            Transaction.type.in_(["wallet_allocation", "beneficiary_transfer"]),
        )
    ).one()
    current_month_income = session.exec(
        select(func.coalesce(func.sum(SalaryCredit.amount), 0)).where(
            SalaryCredit.user_id == user.id,
            SalaryCredit.status == "confirmed",
            SalaryCredit.received_at >= first_month,
        )
    ).one()
    current_month_allocated = session.exec(
        select(func.coalesce(func.sum(Transaction.amount), 0)).where(
            Transaction.user_id == user.id,
            Transaction.status == "success",
            Transaction.type.in_(["wallet_allocation", "beneficiary_transfer"]),
            Transaction.created_at >= first_month,
        )
    ).one()
    current_month_wallet_allocated = session.exec(
        select(func.coalesce(func.sum(Transaction.amount), 0)).where(
            Transaction.user_id == user.id,
            Transaction.status == "success",
            Transaction.type == "wallet_allocation",
            Transaction.created_at >= first_month,
        )
    ).one()
    current_month_beneficiary_allocated = session.exec(
        select(func.coalesce(func.sum(Transaction.amount), 0)).where(
            Transaction.user_id == user.id,
            Transaction.status == "success",
            Transaction.type == "beneficiary_transfer",
            Transaction.created_at >= first_month,
        )
    ).one()
    runs = session.exec(
        select(SplitRun)
        .where(SplitRun.user_id == user.id)
        .order_by(SplitRun.created_at.desc())
        .limit(7)
    ).all()
    notification = session.exec(
        select(Notification)
        .where(Notification.user_id == user.id)
        .order_by(Notification.created_at.desc())
        .limit(1)
    ).first()

    month_keys: list[tuple[int, int]] = []
    year, month = now.year, now.month
    for _ in range(9):
        month_keys.append((year, month))
        month -= 1
        if month == 0:
            year -= 1
            month = 12
    month_keys.reverse()
    chart = []
    for year, month in month_keys:
        received = sum(
            credit.amount
            for credit in credits
            if credit.received_at.year == year and credit.received_at.month == month
        )
        wallet_amount = sum(
            tx.amount
            for tx in allocation_transactions
            if tx.type == "wallet_allocation"
            and tx.created_at.year == year
            and tx.created_at.month == month
        )
        beneficiary_amount = sum(
            tx.amount
            for tx in allocation_transactions
            if tx.type == "beneficiary_transfer"
            and tx.created_at.year == year
            and tx.created_at.month == month
        )
        chart.append(
            {
                "month": f"{year}-{month:02d}",
                "received": received,
                "wallet_allocated": wallet_amount,
                "beneficiary_paid": beneficiary_amount,
            }
        )

    return {
        "currency": "NGN",
        "user": {
            "id": user.id,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "email_verified": user.email_verified_at is not None,
            "kyc_status": user.kyc_status,
        },
        "salary_balance": balances.get(ledger.salary_code(user.id or 0), 0),
        "salary_account": {
            "status": account.status if account else "pending",
            "account_number": account.account_number if account else None,
            "account_number_last4": account.account_number[-4:]
            if account and account.account_number
            else None,
            "bank_name": account.bank_name if account else None,
        },
        "current_month_income": int(current_month_income or 0),
        "current_month_allocated": int(current_month_allocated or 0),
        "current_month_wallet_allocated": int(current_month_wallet_allocated or 0),
        "current_month_beneficiary_allocated": int(current_month_beneficiary_allocated or 0),
        "allocated_total": int(successful_allocations or 0),
        "wallet_total": sum(wallet["balance"] for wallet in wallet_data),
        "wallet_count": len(wallet_data),
        "recipient_count": session.exec(
            select(func.count()).select_from(Beneficiary).where(
                Beneficiary.user_id == user.id,
                Beneficiary.archived_at == None,  # noqa: E711
            )
        ).one(),
        "next_payday": _next_payday(user.expected_salary_day, now),
        "chart": chart,
        "wallets": wallet_data,
        "runs": [
            {
                "id": run.id,
                "run_ref": run.run_ref,
                "status": run.status,
                "total_amount": run.total_amount,
                "allocated_amount": run.allocated_amount,
                "remaining_amount": run.remaining_amount,
                "created_at": run.created_at,
            }
            for run in runs
        ],
        "transactions": [
            {
                "id": tx.id,
                "type": tx.type,
                "status": tx.status,
                "amount": tx.amount,
                "destination": tx.destination,
                "narration": tx.narration,
                "created_at": tx.created_at,
            }
            for tx in transactions
        ],
        "notification": {
            "title": notification.title,
            "body": notification.body,
            "created_at": notification.created_at,
            "read": notification.read_at is not None,
        }
        if notification
        else None,
    }
