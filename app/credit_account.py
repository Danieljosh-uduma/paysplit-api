"""Credit an existing eligible account with a test salary.

Run with ``make credit EMAIL=you@example.com [AMOUNT=75000]`` from the api/ folder.
The amount is in naira and defaults to 50,000. It writes to the configured
DATABASE_URL through the same ingestion and split path as the admin test pay-in.
"""

import argparse
import asyncio
from uuid import uuid4

from fastapi import BackgroundTasks, HTTPException
from sqlmodel import Session, select

from app.db import engine, init_db
from app.eligibility import assert_disburse_eligible
from app.ingestion import ingest_salary_credit
from app.models import User
from app.money import MoneyError, format_kobo, parse_naira
from app.split_views import run_out


def credit(email: str, amount: int) -> None:
    email = email.strip().lower()
    init_db()
    with Session(engine) as session:
        user = session.exec(select(User).where(User.email == email)).first()
        if user is None:
            raise SystemExit(f"No account found for {email}.")

        try:
            assert_disburse_eligible(session, user)
        except HTTPException as error:
            message = error.detail
            if isinstance(message, dict):
                message = message["error"]["message"]
            raise SystemExit(f"Cannot credit {email}: {message}")

        background = BackgroundTasks()
        record, split_run = ingest_salary_credit(
            session,
            user_id=user.id or 0,
            amount=amount,
            provider_ref=f"credit-{uuid4().hex[:10]}",
            trigger="admin",
            background=background,
        )
        ref = record.provider_ref
        summary = run_out(split_run) if split_run else None

    print(f"Credited {email}: {format_kobo(amount)} (ref {ref})")
    if summary:
        print(f"Split run: #{summary.id} ({summary.status})")
        print(
            f"Allocated: {format_kobo(summary.allocated_amount)} · "
            f"Left in salary account: {format_kobo(summary.remaining_amount)}"
        )
    else:
        print("No split run was created.")
    try:
        asyncio.run(background())
    except Exception as error:
        print(f"Summary email was not sent: {error}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True, help="Email of the account to credit.")
    parser.add_argument(
        "--amount",
        default="50000",
        help="Amount in naira, e.g. 50000 or 75,000.50 (default: %(default)s).",
    )
    parser.add_argument("--apply", action="store_true", help="Confirm the test credit.")
    args = parser.parse_args()
    if not args.apply:
        parser.error("Pass --apply to credit the account.")
    try:
        amount = parse_naira(args.amount)
    except MoneyError as error:
        parser.error(str(error))
    credit(args.email, amount)


if __name__ == "__main__":
    main()
