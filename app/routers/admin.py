from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlmodel import Session, select

from app.audit import audit
from app.db import get_session
from app.eligibility import assert_disburse_eligible
from app.errors import not_found
from app.ingestion import process_hepaid_event
from app.models import (
    Beneficiary,
    KycCheck,
    SalaryAccount,
    SalaryCredit,
    SplitRule,
    SplitRun,
    User,
    Wallet,
)
from app.schemas import (
    PayInIn,
    SplitDetailOut,
    UserOut,
    beneficiary_out,
    kyc_check_out,
    rule_out,
    salary_account_out,
    user_out,
    wallet_out,
)
from app.security import require_admin
from app.split_views import run_detail, run_out

router = APIRouter(prefix="/admin", tags=["admin"])


def _as_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment


def _day(value: str | None, name: str) -> datetime | None:
    if not value:
        return None
    try:
        return _as_utc(datetime.fromisoformat(value))
    except ValueError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, f"Use YYYY-MM-DD for {name}."
        )


@router.get("/stats")
def read_stats(
    _: User = Depends(require_admin), session: Session = Depends(get_session)
) -> dict:
    users = session.exec(select(User)).all()
    verified = sum(1 for user in users if user.email_verified_at is not None)
    credits = session.exec(
        select(SalaryCredit).where(SalaryCredit.status == "confirmed")
    ).all()
    return {
        "users": len(users),
        "verified": verified,
        "unverified": len(users) - verified,
        "total_confirmed_salary": sum(item.amount for item in credits),
        "salary_credits": len(credits),
        "runs": len(session.exec(select(SplitRun)).all()),
    }


@router.get("/users")
def list_users(
    q: str | None = None,
    _: User = Depends(require_admin),
    session: Session = Depends(get_session),
) -> list[UserOut]:
    users = session.exec(select(User).order_by(User.created_at.desc())).all()
    if q and q.strip():
        needle = q.strip().lower()
        users = [
            user
            for user in users
            if needle in user.email.lower()
            or needle in f"{user.first_name} {user.last_name}".lower()
        ]
    return [user_out(session, user) for user in users]


@router.get("/users/{user_id}")
def read_user(
    user_id: int,
    _: User = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    user = session.get(User, user_id)
    if user is None:
        raise not_found("User")

    check = session.exec(
        select(KycCheck)
        .where(KycCheck.user_id == user.id)
        .order_by(KycCheck.created_at.desc())
    ).first()
    account = session.exec(
        select(SalaryAccount).where(SalaryAccount.user_id == user.id)
    ).first()
    wallets = session.exec(
        select(Wallet).where(Wallet.user_id == user.id, Wallet.archived_at == None)  # noqa: E711
    ).all()
    beneficiaries = session.exec(
        select(Beneficiary).where(
            Beneficiary.user_id == user.id, Beneficiary.archived_at == None  # noqa: E711
        )
    ).all()
    rules = session.exec(
        select(SplitRule).where(SplitRule.user_id == user.id).order_by(SplitRule.priority)
    ).all()
    runs = session.exec(
        select(SplitRun)
        .where(SplitRun.user_id == user.id)
        .order_by(SplitRun.created_at.desc())
    ).all()

    return {
        "user": user_out(session, user).model_dump(),
        "kyc": kyc_check_out(check).model_dump() if check else None,
        "salary_account": salary_account_out(account).model_dump(),
        "wallets": [wallet_out(session, item).model_dump() for item in wallets],
        "beneficiaries": [
            beneficiary_out(session, item).model_dump() for item in beneficiaries
        ],
        "rules": [rule_out(session, item).model_dump() for item in rules],
        "runs": [run_out(item).model_dump() for item in runs],
    }


@router.get("/salary-credits")
def list_salary_credits(
    q: str | None = None,
    status_filter: str | None = Query(None, alias="status"),
    from_day: str | None = Query(None, alias="from"),
    to_day: str | None = Query(None, alias="to"),
    _: User = Depends(require_admin),
    session: Session = Depends(get_session),
) -> list[dict]:
    start = _day(from_day, "from")
    end = _day(to_day, "to")
    credits = session.exec(
        select(SalaryCredit).order_by(SalaryCredit.received_at.desc())
    ).all()

    rows = []
    for credit in credits:
        user = session.get(User, credit.user_id)
        if status_filter and credit.status != status_filter:
            continue
        if start and _as_utc(credit.received_at) < start:
            continue
        if end and _as_utc(credit.received_at) > end:
            continue
        if q and q.strip():
            needle = q.strip().lower()
            haystack = f"{user.email if user else ''} {user.first_name if user else ''} {user.last_name if user else ''} {credit.provider_ref}"
            if needle not in haystack.lower():
                continue
        rows.append(
            {
                "id": credit.id,
                "user_id": credit.user_id,
                "user_email": user.email if user else None,
                "amount": credit.amount,
                "provider_ref": credit.provider_ref,
                "status": credit.status,
                "received_at": credit.received_at,
            }
        )
    return rows


@router.post("/pay-in")
def admin_pay_in(
    body: PayInIn,
    background: BackgroundTasks,
    admin: User = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    if body.amount <= 0:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Enter an amount above zero.")
    user = session.get(User, body.user_id)
    if user is None:
        raise not_found("User")
    assert_disburse_eligible(session, user)

    account = session.exec(
        select(SalaryAccount).where(SalaryAccount.user_id == user.id)
    ).first()
    ref = f"admin-{uuid4().hex[:10]}"
    fixture = {
        "event_id": f"evt-{ref}",
        "type": "virtual_account.credited",
        "mode": "Test",
        "data": {
            "amount": body.amount,
            "reference": ref,
            "accountNumber": account.account_number if account else None,
            "mode": "Test",
            "trigger": "admin",
            "admin_id": admin.id,
        },
    }
    result = process_hepaid_event(session, fixture, background)
    audit(session, admin.id, "admin.pay_in", target=f"user:{user.id}", meta=ref)
    session.commit()
    return {"status": "confirmed", **result}


@router.get("/runs")
def list_all_runs(
    user_id: int | None = None,
    _: User = Depends(require_admin),
    session: Session = Depends(get_session),
) -> list[dict]:
    query = select(SplitRun)
    if user_id is not None:
        query = query.where(SplitRun.user_id == user_id)
    runs = session.exec(query.order_by(SplitRun.created_at.desc()).limit(100)).all()
    return [
        {**run_out(run).model_dump(), "user_id": run.user_id} for run in runs
    ]


@router.get("/runs/{run_id}")
def read_any_run(
    run_id: int,
    _: User = Depends(require_admin),
    session: Session = Depends(get_session),
) -> SplitDetailOut:
    run = session.get(SplitRun, run_id)
    if run is None:
        raise not_found("Split run")
    return run_detail(session, run)
