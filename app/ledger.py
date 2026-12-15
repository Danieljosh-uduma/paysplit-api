"""Double-entry ledger. Balances come from SUM over entries, never from a column.

USER SALARY, WALLET AND PAYOUTS ACCOUNTS ARE LIABILITIES: THE MONEY IS OWED TO THE USER.
CLEARING IS THE ASSET THAT HOLDS THE CASH AT THE PROVIDER, SO IT RISES ON A DEBIT.
"""

from sqlalchemy import func
from sqlmodel import Session, select

from app.models import LedgerAccount, LedgerEntry

CLEARING = "CLEARING"
FEES = "FEES"

DIRECTIONS = {"debit", "credit"}
KINDS = {"asset", "liability", "equity", "revenue"}


class LedgerError(ValueError):
    """An entry does not balance, or a line is invalid. Nothing is written."""


def salary_code(user_id: int) -> str:
    return f"SALARY:{user_id}"


def wallet_code(wallet_id: int) -> str:
    return f"WALLET:{wallet_id}"


def payouts_code(beneficiary_id: int) -> str:
    return f"PAYOUTS:{beneficiary_id}"


def ensure_account(
    session: Session,
    code: str,
    name: str,
    kind: str,
    owner_user_id: int | None = None,
) -> LedgerAccount:
    if kind not in KINDS:
        raise LedgerError(f"Unknown account kind: {kind}.")
    account = session.exec(select(LedgerAccount).where(LedgerAccount.code == code)).first()
    if account is None:
        account = LedgerAccount(code=code, name=name, kind=kind, owner_user_id=owner_user_id)
        session.add(account)
        session.flush()
    return account


def post_entry(
    session: Session,
    *,
    transaction_id: int | None,
    entries: list[tuple[str, str, int]],
    currency: str = "NGN",
) -> None:
    """Write one balanced entry. Raise LedgerError on a mismatch; add nothing then."""
    if not entries:
        raise LedgerError("An entry needs at least one line.")

    for _, direction, amount in entries:
        if direction not in DIRECTIONS:
            raise LedgerError(f"Unknown direction: {direction}.")
        if amount <= 0:
            raise LedgerError("Every line needs an amount above zero.")

    debits = sum(amount for _, direction, amount in entries if direction == "debit")
    credits = sum(amount for _, direction, amount in entries if direction == "credit")
    if debits != credits:
        raise LedgerError(f"Unbalanced entry: debits {debits}, credits {credits}.")

    for code, direction, amount in entries:
        session.add(
            LedgerEntry(
                transaction_id=transaction_id,
                account_code=code,
                direction=direction,
                amount=amount,
                currency=currency,
            )
        )


def reverse_entry(
    session: Session,
    *,
    transaction_id: int | None,
    entries: list[tuple[str, str, int]],
    currency: str = "NGN",
) -> None:
    """Post the opposite lines. Old rows are never edited."""
    flipped = [
        (code, "credit" if direction == "debit" else "debit", amount)
        for code, direction, amount in entries
    ]
    post_entry(session, transaction_id=transaction_id, entries=flipped, currency=currency)


def balances(session: Session) -> dict[str, int]:
    """Every account balance, in kobo, from SQL SUM over the entries."""
    rows = session.exec(
        select(LedgerEntry.account_code, LedgerEntry.direction, func.sum(LedgerEntry.amount))
        .group_by(LedgerEntry.account_code, LedgerEntry.direction)
    ).all()

    totals: dict[str, dict[str, int]] = {}
    for code, direction, total in rows:
        totals.setdefault(code, {"debit": 0, "credit": 0})[direction] = int(total or 0)

    kinds = {account.code: account.kind for account in session.exec(select(LedgerAccount)).all()}
    result: dict[str, int] = {}
    for code, sums in totals.items():
        kind = kinds.get(code, "liability")
        if kind == "asset":
            result[code] = sums["debit"] - sums["credit"]
        else:
            result[code] = sums["credit"] - sums["debit"]
    return result


def balance(session: Session, code: str) -> int:
    return balances(session).get(code, 0)
