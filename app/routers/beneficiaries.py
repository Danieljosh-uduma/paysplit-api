import time

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlmodel import Session, select

from app.db import get_session
from app.errors import conflict
from app.models import Beneficiary, SplitRule, User, utcnow
from app.ownership import owned_or_404
from app.providers.base import ProviderError
from app.providers.hepaid import provider as hepaid
from app.schemas import (
    BankOut,
    BeneficiaryIn,
    BeneficiaryOut,
    BeneficiaryUpdateIn,
    ResolveIn,
    ResolveOut,
    beneficiary_out,
)
from app.security import current_user

router = APIRouter(prefix="/beneficiaries", tags=["beneficiaries"])

BANKS_TTL_SECONDS = 24 * 60 * 60
_banks_cache: dict[str, object] = {"at": 0.0, "banks": []}


@router.get("/banks")
def list_banks(_: User = Depends(current_user)) -> list[BankOut]:
    cached = _banks_cache["banks"]
    fresh = time.time() - float(_banks_cache["at"]) < BANKS_TTL_SECONDS
    if fresh and cached:
        return cached  # type: ignore[return-value]

    try:
        banks = hepaid.banks()
    except ProviderError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error))

    if not banks:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "HePaid sent an empty bank list.")

    _banks_cache["banks"] = [BankOut(**bank) for bank in banks]
    _banks_cache["at"] = time.time()
    return _banks_cache["banks"]  # type: ignore[return-value]


@router.post("/resolve")
def resolve_account(body: ResolveIn, _: User = Depends(current_user)) -> ResolveOut:
    try:
        data = hepaid.resolve_account(
            bank_code=body.bank_code, account_number=body.account_number
        )
    except ProviderError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error))
    return ResolveOut(**data)


@router.get("")
def list_beneficiaries(
    user: User = Depends(current_user), session: Session = Depends(get_session)
) -> list[BeneficiaryOut]:
    rows = session.exec(
        select(Beneficiary)
        .where(Beneficiary.user_id == user.id, Beneficiary.archived_at == None)  # noqa: E711
        .order_by(Beneficiary.created_at.asc())
    ).all()
    return [beneficiary_out(session, row) for row in rows]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_beneficiary(
    body: BeneficiaryIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> BeneficiaryOut:
    beneficiary = Beneficiary(user_id=user.id, **body.model_dump())
    session.add(beneficiary)
    session.commit()
    session.refresh(beneficiary)
    return beneficiary_out(session, beneficiary)


@router.get("/{beneficiary_id}")
def read_beneficiary(
    beneficiary_id: int,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> BeneficiaryOut:
    return beneficiary_out(
        session, owned_or_404(session, Beneficiary, beneficiary_id, user, "Beneficiary")
    )


@router.patch("/{beneficiary_id}")
def update_beneficiary(
    beneficiary_id: int,
    body: BeneficiaryUpdateIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> BeneficiaryOut:
    beneficiary = owned_or_404(session, Beneficiary, beneficiary_id, user, "Beneficiary")

    if body.name is not None:
        beneficiary.name = body.name.strip() or beneficiary.name
    if body.category is not None:
        beneficiary.category = body.category.strip() or beneficiary.category
    if body.narration is not None:
        beneficiary.narration = body.narration.strip() or None

    session.add(beneficiary)
    session.commit()
    session.refresh(beneficiary)
    return beneficiary_out(session, beneficiary)


@router.delete("/{beneficiary_id}", status_code=status.HTTP_204_NO_CONTENT)
def archive_beneficiary(
    beneficiary_id: int,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> Response:
    beneficiary = owned_or_404(session, Beneficiary, beneficiary_id, user, "Beneficiary")
    rule = session.exec(
        select(SplitRule).where(SplitRule.beneficiary_id == beneficiary.id)
    ).first()
    if rule is not None:
        raise conflict("Remove the split rule for this beneficiary first.")
    beneficiary.archived_at = utcnow()
    session.add(beneficiary)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
