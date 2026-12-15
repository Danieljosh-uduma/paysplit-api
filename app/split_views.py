from sqlmodel import Session, select

from app.models import SplitAllocation, SplitRule, SplitRun, Transaction
from app.schemas import SplitAllocationOut, SplitDetailOut, SplitRunOut, TransactionOut


def run_out(run: SplitRun) -> SplitRunOut:
    return SplitRunOut(
        id=run.id or 0,
        run_ref=run.run_ref,
        trigger=run.trigger,
        status=run.status,
        total_amount=run.total_amount,
        allocated_amount=run.allocated_amount,
        remaining_amount=run.remaining_amount,
        currency=run.currency,
        failure_reason=run.failure_reason,
        created_at=run.created_at,
    )


def allocation_out(session: Session, allocation: SplitAllocation) -> SplitAllocationOut:
    rule = session.get(SplitRule, allocation.rule_id) if allocation.rule_id else None
    return SplitAllocationOut(
        rule_id=allocation.rule_id,
        rule_name=rule.name if rule else "Removed rule",
        destination_type=allocation.destination_type,
        destination_id=allocation.destination_id,
        destination_name=rule.name if rule else "Removed",
        method=rule.method if rule else "fixed",
        requested_amount=allocation.requested_amount,
        allocated_amount=allocation.allocated_amount,
        status=allocation.status,
        reason=allocation.reason,
    )


def transaction_out(transaction: Transaction) -> TransactionOut:
    return TransactionOut(
        id=transaction.id or 0,
        type=transaction.type,
        status=transaction.status,
        amount=transaction.amount,
        ref=transaction.ref,
        provider_ref=transaction.provider_ref,
        destination=transaction.destination,
        narration=transaction.narration,
        created_at=transaction.created_at,
    )


def run_detail(session: Session, run: SplitRun) -> SplitDetailOut:
    allocations = session.exec(
        select(SplitAllocation).where(SplitAllocation.split_run_id == run.id)
    ).all()
    transactions = session.exec(
        select(Transaction).where(Transaction.split_run_id == run.id)
    ).all()
    return SplitDetailOut(
        **run_out(run).model_dump(),
        allocations=[allocation_out(session, item) for item in allocations],
        transactions=[transaction_out(item) for item in transactions],
    )
