import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app import ledger
from app.models import LedgerEntry, Transaction


def make_session() -> Session:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    return Session(engine)


def test_postings_balance_and_wallet_balance_is_the_sum_of_entries():
    session = make_session()
    try:
        salary = ledger.salary_code(1)
        wallet = ledger.wallet_code(7)
        ledger.ensure_account(session, ledger.CLEARING, "Clearing", "asset")
        ledger.ensure_account(session, salary, "Salary 1", "liability")
        ledger.ensure_account(session, wallet, "Wallet 7", "liability")

        credit_tx = Transaction(
            user_id=1,
            type="salary_credit",
            status="success",
            amount=60000000,
            ref="TX-1",
            source=ledger.CLEARING,
            destination=salary,
        )
        session.add(credit_tx)
        session.flush()
        ledger.post_entry(
            session,
            transaction_id=credit_tx.id,
            entries=[(ledger.CLEARING, "debit", 60000000), (salary, "credit", 60000000)],
        )

        wallet_tx = Transaction(
            user_id=1,
            type="wallet_allocation",
            status="success",
            amount=6000000,
            ref="TX-2",
            source=salary,
            destination=wallet,
        )
        session.add(wallet_tx)
        session.flush()
        ledger.post_entry(
            session,
            transaction_id=wallet_tx.id,
            entries=[(salary, "debit", 6000000), (wallet, "credit", 6000000)],
        )
        session.commit()

        assert ledger.balance(session, salary) == 54000000
        assert ledger.balance(session, wallet) == 6000000
        assert ledger.balance(session, ledger.CLEARING) == 60000000

        entries = session.exec(select(LedgerEntry)).all()
        debits = sum(item.amount for item in entries if item.direction == "debit")
        credits = sum(item.amount for item in entries if item.direction == "credit")
        assert debits == credits

        with pytest.raises(ledger.LedgerError):
            ledger.post_entry(
                session,
                transaction_id=None,
                entries=[(ledger.CLEARING, "debit", 100), (salary, "credit", 90)],
            )

        reversal = Transaction(
            user_id=1,
            type="wallet_to_salary",
            status="success",
            amount=6000000,
            ref="TX-3",
            source=wallet,
            destination=salary,
        )
        session.add(reversal)
        session.flush()
        ledger.post_entry(
            session,
            transaction_id=reversal.id,
            entries=[(wallet, "debit", 6000000), (salary, "credit", 6000000)],
        )
        session.commit()

        assert ledger.balance(session, wallet) == 0
        assert ledger.balance(session, salary) == 60000000
    finally:
        session.close()
