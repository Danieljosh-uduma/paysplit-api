"""Create an isolated, verified demo account and an insufficient-funds split.

Run with ``uv run python -m app.seed_demo --apply`` against a local SQLite DB.
The command intentionally refuses PostgreSQL so demo rows cannot land in Aiven.
"""

import argparse
import secrets
import string
from datetime import datetime, timezone

from sqlmodel import Session, select

from app import ledger
from app.config import settings
from app.db import engine, init_db, url
from app.models import KycCheck, SalaryAccount, SalaryCredit, SplitRule, User, Wallet
from app.security import hash_password
from app.splitter import run_split

DEMO_EMAIL = "demo@paysplit.local"
SALARY_AMOUNT = 10_000_000  # ₦100,000


def _generated_password() -> str:
    alphabet = string.ascii_letters + string.digits + "!@#$%"
    return "Demo-" + "".join(secrets.choice(alphabet) for _ in range(20))


def seed(email: str, password: str) -> int:
    if not url.startswith("sqlite"):
        raise SystemExit("Refusing to seed a non-SQLite database. Use a local development DB.")

    init_db()
    with Session(engine) as session:
        existing = session.exec(select(User).where(User.email == email.lower())).first()
        if existing:
            raise SystemExit(f"{email} already exists; the demo seed does not overwrite accounts.")

        user = User(
            first_name="Demo",
            last_name="Member",
            email=email.lower(),
            password_hash=hash_password(password),
            email_verified_at=datetime.now(timezone.utc),
            country="NG",
            phone="+2348000000000",
            expected_salary_day=28,
            kyc_status="approved",
        )
        session.add(user)
        session.flush()
        session.add(
            KycCheck(
                user_id=user.id or 0,
                id_type="bvn",
                id_last4="1234",
                identity_name="Demo Member",
                status="approved",
            )
        )
        account = SalaryAccount(
            user_id=user.id or 0,
            provider_ref=f"demo-user-{user.id}",
            account_name="PaySplit Demo Member",
            account_number="0000000000",
            bank_name="Demo Bank",
            bank_code="000",
            status="active",
        )
        session.add(account)
        session.flush()

        destinations = [
            ("Rent & Housing", "Housing", 6_000_000, 1),
            ("School Fees", "Education", 5_000_000, 2),
            ("Emergency Buffer", "Emergency", 1_000_000, 3),
        ]
        for name, category, amount, priority in destinations:
            wallet = Wallet(
                user_id=user.id or 0,
                name=name,
                category=category,
                target_amount=None,
            )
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
            amount=SALARY_AMOUNT,
            provider_ref=f"demo-credit-{secrets.token_hex(8)}",
            status="confirmed",
        )
        session.add(credit)
        session.flush()
        salary_code = ledger.salary_code(user.id or 0)
        ledger.ensure_account(session, ledger.CLEARING, "Clearing", "asset")
        ledger.ensure_account(session, salary_code, "Demo salary", "liability", user.id)
        ledger.post_entry(
            session,
            transaction_id=None,
            entries=[
                (ledger.CLEARING, "debit", SALARY_AMOUNT),
                (salary_code, "credit", SALARY_AMOUNT),
            ],
        )
        session.flush()
        run = run_split(session, user_id=user.id or 0, trigger="demo")
        return run.id or 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Confirm creation of demo rows in local SQLite.")
    parser.add_argument("--email", default=DEMO_EMAIL, help="Demo account email (default: %(default)s).")
    args = parser.parse_args()
    if not args.apply:
        parser.error("Pass --apply to create demo rows. This command only writes to SQLite.")

    password = _generated_password()
    run_id = seed(args.email, password)
    print(f"Demo user: {args.email}")
    print(f"Demo password: {password}")
    print(f"Split run: {run_id} (partial; insufficient-funds rule skipped)")


if __name__ == "__main__":
    main()
