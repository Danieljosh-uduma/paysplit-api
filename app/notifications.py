from fastapi import BackgroundTasks
from sqlmodel import Session, select

from app.emails import send_email, split_summary_email
from app.models import Beneficiary, Notification, SplitAllocation, SplitRun, User, Wallet
from app.money import format_kobo


def notify(session: Session, user_id: int, title: str, body: str) -> None:
    """Add an in-app notification. The caller commits."""
    session.add(Notification(user_id=user_id, title=title[:120], body=body))


def send_or_queue(
    background: BackgroundTasks | None, to: str, subject: str, text: str
) -> None:
    """Queue on the request when possible, else send now (scheduler jobs)."""
    if background is not None:
        background.add_task(send_email, to, subject, text)
    else:
        send_email(to, subject, text)


def _destination_name(session: Session, item: SplitAllocation) -> str:
    if item.destination_type == "wallet":
        wallet = session.get(Wallet, item.destination_id)
        return wallet.name if wallet else ""
    beneficiary = session.get(Beneficiary, item.destination_id)
    return beneficiary.name if beneficiary else ""


def split_summary_text(session: Session, run: SplitRun) -> str:
    allocations = session.exec(
        select(SplitAllocation).where(SplitAllocation.split_run_id == run.id)
    ).all()
    parts = [
        f"{_destination_name(session, item) or item.destination_type}: "
        f"{format_kobo(item.allocated_amount)}"
        for item in allocations
        if item.allocated_amount > 0
    ]
    moved = "; ".join(parts) if parts else "nothing"
    return (
        f"Your salary of {format_kobo(run.total_amount)} arrived. "
        f"PaySplit moved {moved}. "
        f"Left in your salary account: {format_kobo(run.remaining_amount)}."
    )


def notify_split_run(
    session: Session,
    user: User,
    run: SplitRun,
    background: BackgroundTasks | None = None,
) -> None:
    summary = split_summary_text(session, run)
    notify(session, user.id or 0, "Salary received and split", summary)
    subject, text = split_summary_email(user.first_name, summary)
    send_or_queue(background, user.email, subject, text)
    session.commit()
