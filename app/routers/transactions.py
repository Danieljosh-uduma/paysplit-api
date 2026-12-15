import csv
from datetime import date, datetime, time, timezone
from io import BytesIO, StringIO

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from sqlmodel import Session, select

from app.db import get_session
from app.errors import not_found
from app.models import LedgerEntry, Transaction, User
from app.money import format_kobo
from app.security import current_user

router = APIRouter(prefix="/transactions", tags=["transactions"])


def _bounds(start: date | None, end: date | None) -> tuple[datetime | None, datetime | None]:
    if start and end and start > end:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "The start date must be before the end date.")
    lower = datetime.combine(start, time.min, tzinfo=timezone.utc) if start else None
    upper = datetime.combine(end, time.max, tzinfo=timezone.utc) if end else None
    return lower, upper


def _transactions(
    session: Session,
    user: User,
    start: date | None,
    end: date | None,
    type_filter: str | None,
    status_filter: str | None,
    search: str | None,
) -> list[Transaction]:
    lower, upper = _bounds(start, end)
    query = select(Transaction).where(Transaction.user_id == user.id)
    if lower:
        query = query.where(Transaction.created_at >= lower)
    if upper:
        query = query.where(Transaction.created_at <= upper)
    if type_filter:
        query = query.where(Transaction.type == type_filter)
    if status_filter:
        query = query.where(Transaction.status == status_filter)
    rows = session.exec(query.order_by(Transaction.created_at.desc())).all()
    needle = (search or "").strip().lower()
    if needle:
        rows = [
            item for item in rows
            if needle in " ".join((item.ref, item.type, item.status, item.source, item.destination, item.narration or "")).lower()
        ]
    return rows


def _row(item: Transaction) -> dict:
    return {
        "id": item.id,
        "type": item.type,
        "status": item.status,
        "amount": item.amount,
        "fee": item.fee,
        "currency": item.currency,
        "ref": item.ref,
        "provider_ref": item.provider_ref,
        "source": item.source,
        "destination": item.destination,
        "narration": item.narration,
        "split_run_id": item.split_run_id,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


@router.get("")
def list_transactions(
    start: date | None = Query(None, alias="from"),
    end: date | None = Query(None, alias="to"),
    type_filter: str | None = Query(None, alias="type"),
    status_filter: str | None = Query(None, alias="status"),
    search: str | None = None,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> list[dict]:
    return [_row(item) for item in _transactions(session, user, start, end, type_filter, status_filter, search)]


@router.get("/export.csv")
def export_csv(
    start: date | None = Query(None, alias="from"),
    end: date | None = Query(None, alias="to"),
    type_filter: str | None = Query(None, alias="type"),
    status_filter: str | None = Query(None, alias="status"),
    search: str | None = None,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> Response:
    rows = _transactions(session, user, start, end, type_filter, status_filter, search)
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["Date", "Type", "Status", "Reference", "Source", "Destination", "Narration", "Amount (kobo)", "Fee (kobo)", "Currency"])
    for item in rows:
        writer.writerow([item.created_at.isoformat(), item.type, item.status, item.ref, item.source, item.destination, item.narration or "", item.amount, item.fee, item.currency])
    return Response(
        output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="paysplit-statement.csv"'},
    )


@router.get("/export.pdf")
def export_pdf(
    start: date | None = Query(None, alias="from"),
    end: date | None = Query(None, alias="to"),
    type_filter: str | None = Query(None, alias="type"),
    status_filter: str | None = Query(None, alias="status"),
    search: str | None = None,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> Response:
    rows = _transactions(session, user, start, end, type_filter, status_filter, search)
    output = BytesIO()
    pdf = canvas.Canvas(output, pagesize=A4)
    width, height = A4
    y = height - 48
    pdf.setTitle("PaySplit transaction statement")
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(42, y, "PaySplit statement")
    y -= 22
    pdf.setFont("Helvetica", 10)
    pdf.drawString(42, y, f"Account: {user.first_name} {user.last_name}  ·  {user.email}")
    y -= 16
    pdf.drawString(42, y, f"Period: {start.isoformat() if start else 'All time'} to {end.isoformat() if end else 'Today'}")
    y -= 28
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawString(42, y, "DATE / REFERENCE")
    pdf.drawString(205, y, "TYPE / STATUS")
    pdf.drawRightString(width - 42, y, "AMOUNT (NGN)")
    y -= 10
    pdf.line(42, y, width - 42, y)
    for item in rows:
        if y < 58:
            pdf.showPage()
            y = height - 48
        y -= 17
        pdf.setFont("Helvetica", 8)
        pdf.drawString(42, y, item.created_at.strftime("%Y-%m-%d"))
        pdf.drawString(42, y - 10, item.ref[:24])
        pdf.drawString(205, y, item.type.replace("_", " "))
        pdf.drawString(205, y - 10, item.status.capitalize())
        pdf.drawRightString(width - 42, y, format_kobo(item.amount))
        y -= 12
        pdf.setStrokeColorRGB(0.9, 0.91, 0.92)
        pdf.line(42, y, width - 42, y)
        pdf.setStrokeColorRGB(0, 0, 0)
    pdf.save()
    return Response(
        output.getvalue(),
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="paysplit-statement.pdf"'},
    )


@router.get("/{transaction_id}")
def get_transaction(
    transaction_id: int,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> dict:
    item = session.get(Transaction, transaction_id)
    if item is None or item.user_id != user.id:
        raise not_found("Transaction")
    entries = session.exec(select(LedgerEntry).where(LedgerEntry.transaction_id == item.id).order_by(LedgerEntry.id)).all()
    return {
        **_row(item),
        "ledger_entries": [
            {"account_code": entry.account_code, "direction": entry.direction, "amount": entry.amount, "currency": entry.currency}
            for entry in entries
        ],
    }


@router.get("/{transaction_id}/receipt.pdf")
def transaction_receipt(
    transaction_id: int,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> Response:
    item = session.get(Transaction, transaction_id)
    if item is None or item.user_id != user.id:
        raise not_found("Transaction")
    output = BytesIO()
    pdf = canvas.Canvas(output, pagesize=A4)
    _, height = A4
    y = height - 70
    pdf.setTitle(f"Receipt {item.ref}")
    pdf.setFont("Helvetica-Bold", 20)
    pdf.drawString(52, y, "PaySplit receipt")
    y -= 34
    pdf.setFont("Helvetica", 11)
    fields = [
        ("Account holder", f"{user.first_name} {user.last_name}"),
        ("Reference", item.ref),
        ("Transaction type", item.type.replace("_", " ").title()),
        ("Status", item.status.title()),
        ("Amount", format_kobo(item.amount)),
        ("Fee", format_kobo(item.fee)),
        ("Source", item.source),
        ("Destination", item.destination),
        ("Narration", item.narration or "—"),
        ("Date", item.created_at.strftime("%d %b %Y, %H:%M UTC")),
    ]
    for label, value in fields:
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(52, y, label)
        pdf.setFont("Helvetica", 10)
        pdf.drawString(190, y, str(value)[:70])
        y -= 26
    pdf.save()
    return Response(
        output.getvalue(),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="paysplit-receipt-{item.ref}.pdf"'},
    )
