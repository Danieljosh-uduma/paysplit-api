"""Split engine: compute allocations, then run them once."""

import uuid
from dataclasses import dataclass

from sqlmodel import Session, select

from app import ledger
from app.audit import audit
from app.models import (
    Beneficiary,
    SalaryCredit,
    SplitAllocation,
    SplitRule,
    SplitRun,
    Transaction,
    Wallet,
)
from app.providers.base import ProviderError
from app.providers.hepaid import provider as hepaid
from app.salary_accounts import get_account


class SplitError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class PlannedAllocation:
    rule: SplitRule
    destination_name: str
    requested_amount: int
    allocated_amount: int
    status: str
    reason: str | None


@dataclass
class Plan:
    salary_credit_id: int
    base_amount: int
    available_amount: int
    allocations: list[PlannedAllocation]
    allocated_amount: int
    remaining_amount: int


def run_status(allocation_statuses: list[str]) -> str:
    """success, partial or failed, from the allocation statuses."""
    if not allocation_statuses:
        return "failed"
    paid = [status for status in allocation_statuses if status in {"success", "pending"}]
    if not paid:
        return "failed"
    if len(paid) == len(allocation_statuses):
        return "success"
    return "partial"


def compute_allocations(
    base_amount: int,
    available_amount: int,
    rules: list[SplitRule],
    names: dict[int, str] | None = None,
) -> Plan:
    """Rules in (priority, created_at) order. Percentage uses the base, never the remainder."""
    names = names or {}
    remaining = available_amount
    allocations: list[PlannedAllocation] = []

    for rule in sorted(rules, key=lambda item: (item.priority, item.created_at)):
        if rule.method == "fixed":
            requested = rule.value
        else:
            requested = (base_amount * rule.value + 5000) // 10000

        name = names.get(rule.id or 0, rule.name)

        if requested <= 0:
            allocations.append(
                PlannedAllocation(rule, name, 0, 0, "skipped", "invalid_amount")
            )
            continue
        if requested > remaining:
            allocations.append(
                PlannedAllocation(rule, name, requested, 0, "skipped", "insufficient_funds")
            )
            continue

        remaining -= requested
        allocations.append(PlannedAllocation(rule, name, requested, requested, "success", None))

    allocated = sum(item.allocated_amount for item in allocations)
    return Plan(
        salary_credit_id=0,
        base_amount=base_amount,
        available_amount=available_amount,
        allocations=allocations,
        allocated_amount=allocated,
        remaining_amount=available_amount - allocated,
    )


def latest_credit(session: Session, user_id: int) -> SalaryCredit | None:
    return session.exec(
        select(SalaryCredit)
        .where(SalaryCredit.user_id == user_id, SalaryCredit.status == "confirmed")
        .order_by(SalaryCredit.received_at.desc())
    ).first()


def allocated_for_credit(session: Session, salary_credit_id: int) -> int:
    runs = session.exec(
        select(SplitRun).where(SplitRun.salary_credit_id == salary_credit_id)
    ).all()
    run_ids = [run.id for run in runs]
    if not run_ids:
        return 0
    allocations = session.exec(
        select(SplitAllocation).where(
            SplitAllocation.split_run_id.in_(run_ids),
            SplitAllocation.status.in_(["success", "pending"]),
        )
    ).all()
    return sum(item.allocated_amount for item in allocations)


def destination_names(session: Session, rules: list[SplitRule]) -> dict[int, str]:
    names: dict[int, str] = {}
    for rule in rules:
        if rule.destination_type == "wallet":
            wallet = session.get(Wallet, rule.wallet_id)
            names[rule.id or 0] = wallet.name if wallet else "Removed wallet"
        else:
            beneficiary = session.get(Beneficiary, rule.beneficiary_id)
            names[rule.id or 0] = beneficiary.name if beneficiary else "Removed beneficiary"
    return names


def active_rules(session: Session, user_id: int) -> list[SplitRule]:
    return list(
        session.exec(
            select(SplitRule).where(
                SplitRule.user_id == user_id, SplitRule.status == "active"
            )
        ).all()
    )


def confirmed_credit(session: Session, user_id: int) -> SalaryCredit:
    credit = latest_credit(session, user_id)
    if credit is None:
        raise SplitError("no_salary_credit", "There is no confirmed salary yet.")
    return credit


def plan_split(session: Session, user_id: int) -> Plan:
    credit = confirmed_credit(session, user_id)
    available = credit.amount - allocated_for_credit(session, credit.id or 0)
    rules = active_rules(session, user_id)
    plan = compute_allocations(
        credit.amount, max(available, 0), rules, destination_names(session, rules)
    )
    plan.salary_credit_id = credit.id or 0
    return plan


def _movement(
    session: Session,
    *,
    user_id: int,
    run: SplitRun,
    kind: str,
    amount: int,
    destination: str,
    destination_name: str,
    narration: str | None,
    status: str,
) -> Transaction:
    """Move money out of the salary account into one destination, with its transaction."""
    transaction = Transaction(
        user_id=user_id,
        split_run_id=run.id,
        type=kind,
        status=status,
        amount=amount,
        ref=f"TX-{uuid.uuid4().hex[:10].upper()}",
        source=ledger.salary_code(user_id),
        destination=destination,
        narration=narration,
    )
    session.add(transaction)
    session.flush()

    ledger.ensure_account(
        session, ledger.salary_code(user_id), f"Salary {user_id}", "liability", user_id
    )
    ledger.ensure_account(session, destination, destination_name, "liability")
    ledger.post_entry(
        session,
        transaction_id=transaction.id,
        entries=[
            (ledger.salary_code(user_id), "debit", amount),
            (destination, "credit", amount),
        ],
    )
    return transaction


def _wallet_allocation(
    session: Session, *, user_id: int, run: SplitRun, wallet: Wallet, amount: int, narration: str | None
) -> Transaction:
    return _movement(
        session,
        user_id=user_id,
        run=run,
        kind="wallet_allocation",
        amount=amount,
        destination=ledger.wallet_code(wallet.id or 0),
        destination_name=f"Wallet {wallet.name}",
        narration=narration,
        status="success",
    )


def _transfer(
    session: Session,
    *,
    user_id: int,
    run: SplitRun,
    beneficiary: Beneficiary,
    amount: int,
    narration: str | None,
) -> Transaction:
    transaction = _movement(
        session,
        user_id=user_id,
        run=run,
        kind="beneficiary_transfer",
        amount=amount,
        destination=ledger.payouts_code(beneficiary.id or 0),
        destination_name=f"Payouts {beneficiary.name}",
        narration=narration,
        status="pending",
    )
    try:
        result = hepaid.transfer(
            reference=transaction.ref,
            amount=amount,
            bank_code=beneficiary.bank_code,
            account_number=beneficiary.account_number,
            account_name=beneficiary.account_name,
            narration=narration,
        )
        transaction.provider_ref = result.get("provider_ref")
    except ProviderError:
        # The transfer did not go out: post reversing lines. Old rows stay.
        transaction.status = "failed"
        ledger.reverse_entry(
            session,
            transaction_id=transaction.id,
            entries=[
                (transaction.source, "debit", amount),
                (transaction.destination, "credit", amount),
            ],
        )
        raise
    return transaction


def recompute_run(session: Session, run: SplitRun) -> SplitRun:
    """Recalculate totals and status from the allocations. Never edited by hand."""
    allocations = session.exec(
        select(SplitAllocation).where(SplitAllocation.split_run_id == run.id)
    ).all()
    run.allocated_amount = sum(item.allocated_amount for item in allocations)
    run.remaining_amount = run.total_amount - allocated_for_credit(session, run.salary_credit_id)
    run.status = run_status([item.status for item in allocations])
    if run.status == "failed" and run.failure_reason is None:
        run.failure_reason = "nothing_to_allocate"
    session.add(run)
    return run


def run_split(
    session: Session,
    *,
    user_id: int,
    trigger: str = "manual",
    admin_id: int | None = None,
) -> SplitRun:
    """One run over the unallocated part of the latest salary credit."""
    credit = confirmed_credit(session, user_id)

    if trigger == "auto":
        existing = session.exec(
            select(SplitRun).where(SplitRun.salary_credit_id == credit.id)
        ).first()
        if existing is not None:
            return existing

    plan = plan_split(session, user_id)
    remaining_after = credit.amount - allocated_for_credit(session, credit.id or 0)

    run = SplitRun(
        user_id=user_id,
        salary_credit_id=credit.id or 0,
        trigger=trigger,
        status="pending",
        total_amount=credit.amount,
        allocated_amount=0,
        remaining_amount=remaining_after,
        run_ref=f"SPL-{uuid.uuid4().hex[:8].upper()}",
        created_by_admin_id=admin_id,
    )

    if not plan.allocations:
        run.status = "failed"
        run.failure_reason = "no_active_rules"
        session.add(run)
        audit(session, admin_id or user_id, "split.run", target=run.run_ref, meta=trigger)
        session.commit()
        session.refresh(run)
        return run

    session.add(run)
    session.flush()

    for planned in plan.allocations:
        allocation = SplitAllocation(
            split_run_id=run.id,
            rule_id=planned.rule.id,
            destination_type=planned.rule.destination_type,
            destination_id=(
                planned.rule.wallet_id
                if planned.rule.destination_type == "wallet"
                else planned.rule.beneficiary_id
            )
            or 0,
            requested_amount=planned.requested_amount,
            allocated_amount=planned.allocated_amount,
            status=planned.status,
            reason=planned.reason,
        )

        if planned.status != "success":
            session.add(allocation)
            continue

        if planned.rule.destination_type == "wallet":
            wallet = session.get(Wallet, planned.rule.wallet_id)
            if wallet is None:
                allocation.status = "skipped"
                allocation.reason = "destination_missing"
                allocation.allocated_amount = 0
                session.add(allocation)
                continue
            _wallet_allocation(
                session,
                user_id=user_id,
                run=run,
                wallet=wallet,
                amount=planned.allocated_amount,
                narration=planned.rule.name,
            )
            session.add(allocation)
        else:
            beneficiary = session.get(Beneficiary, planned.rule.beneficiary_id)
            if beneficiary is None:
                allocation.status = "skipped"
                allocation.reason = "destination_missing"
                allocation.allocated_amount = 0
                session.add(allocation)
                continue
            try:
                _transfer(
                    session,
                    user_id=user_id,
                    run=run,
                    beneficiary=beneficiary,
                    amount=planned.allocated_amount,
                    narration=beneficiary.narration or planned.rule.name,
                )
                allocation.status = "pending"
                allocation.reason = None
                session.add(allocation)
            except ProviderError:
                allocation.status = "failed"
                allocation.reason = "provider_error"
                allocation.allocated_amount = 0
                session.add(allocation)

    session.flush()
    recompute_run(session, run)
    audit(session, admin_id or user_id, "split.run", target=run.run_ref, meta=trigger)
    session.commit()
    session.refresh(run)
    return run
