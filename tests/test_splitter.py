from datetime import datetime, timedelta, timezone

from sqlmodel import Session, SQLModel, create_engine
from sqlalchemy.pool import StaticPool

from app import splitter
from app import ledger
from app.models import SalaryAccount, SalaryCredit, SplitRule, User, Wallet


def rule(name: str, method: str, value: int, priority: int, minute: int) -> SplitRule:
    return SplitRule(
        user_id=1,
        destination_type="wallet",
        wallet_id=minute + 1,
        name=name,
        method=method,
        value=value,
        priority=priority,
        created_at=datetime(2026, 1, 1, 8, 0) + timedelta(minutes=minute),
    )


def test_full_split_takes_percentage_of_salary_then_fixed_amounts():
    rules = [
        rule("Tithe", "percentage", 1000, 1, 0),
        rule("Rent", "fixed", 10000000, 2, 1),
        rule("Bills", "fixed", 5000000, 3, 2),
        rule("School fees", "fixed", 20000000, 4, 3),
    ]

    plan = splitter.compute_allocations(60000000, 60000000, rules)

    assert [item.requested_amount for item in plan.allocations] == [
        6000000,
        10000000,
        5000000,
        20000000,
    ]
    assert [item.allocated_amount for item in plan.allocations] == [
        6000000,
        10000000,
        5000000,
        20000000,
    ]
    assert all(item.status == "success" for item in plan.allocations)
    assert plan.allocated_amount == 41000000
    assert plan.remaining_amount == 19000000
    assert plan.allocated_amount + plan.remaining_amount == plan.base_amount


def test_insufficient_funds_skips_a_rule_without_partial_payment():
    rules = [
        rule("First", "fixed", 6000000, 1, 0),
        rule("Second", "fixed", 6000000, 2, 1),
        rule("Third", "fixed", 1000000, 3, 2),
    ]

    plan = splitter.compute_allocations(10000000, 10000000, rules)

    assert [item.status for item in plan.allocations] == ["success", "skipped", "success"]
    skipped = plan.allocations[1]
    assert skipped.requested_amount == 6000000
    assert skipped.allocated_amount == 0
    assert skipped.reason == "insufficient_funds"
    assert plan.allocated_amount == 7000000
    assert plan.remaining_amount == 3000000
    assert splitter.run_status([item.status for item in plan.allocations]) == "partial"


def test_a_second_run_uses_only_the_unallocated_credit_remainder():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        user = User(
            first_name="Verified",
            last_name="Member",
            email="verified@example.com",
            password_hash="not-used",
            email_verified_at=datetime.now(timezone.utc),
            kyc_status="approved",
        )
        session.add(user)
        session.flush()
        account = SalaryAccount(user_id=user.id or 0, status="active")
        session.add(account)
        session.flush()

        for name, amount, priority in [
            ("Rent", 6_000_000, 1),
            ("School", 5_000_000, 2),
            ("Emergency", 1_000_000, 3),
        ]:
            wallet = Wallet(user_id=user.id or 0, name=name, category="Savings")
            session.add(wallet)
            session.flush()
            session.add(
                SplitRule(
                    user_id=user.id or 0,
                    destination_type="wallet",
                    wallet_id=wallet.id,
                    name=name,
                    method="fixed",
                    value=amount,
                    priority=priority,
                )
            )

        credit = SalaryCredit(
            user_id=user.id or 0,
            salary_account_id=account.id or 0,
            amount=10_000_000,
            provider_ref="split-remainder-check",
            status="confirmed",
        )
        session.add(credit)
        session.flush()
        salary_code = ledger.salary_code(user.id or 0)
        ledger.ensure_account(session, ledger.CLEARING, "Clearing", "asset")
        ledger.ensure_account(session, salary_code, "Salary", "liability", user.id)
        ledger.post_entry(
            session,
            transaction_id=None,
            entries=[
                (ledger.CLEARING, "debit", 10_000_000),
                (salary_code, "credit", 10_000_000),
            ],
        )
        session.commit()

        first = splitter.run_split(session, user_id=user.id or 0)
        second = splitter.run_split(session, user_id=user.id or 0)

        assert first.allocated_amount == 7_000_000
        assert first.remaining_amount == 3_000_000
        assert second.allocated_amount == 1_000_000
        assert second.remaining_amount == 2_000_000
        assert ledger.balance(session, salary_code) == 2_000_000
