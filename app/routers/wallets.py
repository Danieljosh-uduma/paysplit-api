from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlmodel import Session, select

from app import ledger
from app.db import get_session
from app.eligibility import require_kyc_verified
from app.errors import conflict
from app.models import SplitRule, User, Wallet, utcnow
from app.ownership import owned_or_404
from app.schemas import WalletIn, WalletOut, WalletUpdateIn, wallet_out
from app.security import current_user

router = APIRouter(prefix="/wallets", tags=["wallets"])


def rule_for(session: Session, wallet_id: int) -> SplitRule | None:
    return session.exec(select(SplitRule).where(SplitRule.wallet_id == wallet_id)).first()


@router.get("")
def list_wallets(
    user: User = Depends(current_user), session: Session = Depends(get_session)
) -> list[WalletOut]:
    wallets = session.exec(
        select(Wallet)
        .where(Wallet.user_id == user.id, Wallet.archived_at == None)  # noqa: E711
        .order_by(Wallet.created_at.asc())
    ).all()
    return [wallet_out(session, wallet) for wallet in wallets]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_wallet(
    body: WalletIn,
    user: User = Depends(require_kyc_verified),
    session: Session = Depends(get_session),
) -> WalletOut:
    wallet = Wallet(
        user_id=user.id,
        name=body.name,
        category=body.category,
        target_amount=body.target_amount,
        description=body.description,
    )
    session.add(wallet)
    session.commit()
    session.refresh(wallet)
    return wallet_out(session, wallet)


@router.get("/{wallet_id}")
def read_wallet(
    wallet_id: int,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> WalletOut:
    return wallet_out(session, owned_or_404(session, Wallet, wallet_id, user, "Wallet"))


@router.patch("/{wallet_id}")
def update_wallet(
    wallet_id: int,
    body: WalletUpdateIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> WalletOut:
    wallet = owned_or_404(session, Wallet, wallet_id, user, "Wallet")

    if body.name is not None:
        wallet.name = body.name.strip() or wallet.name
    if body.category is not None:
        wallet.category = body.category.strip() or wallet.category
    if body.target_amount is not None:
        if body.target_amount <= 0:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Enter a target above zero.")
        wallet.target_amount = body.target_amount
    if body.description is not None:
        wallet.description = body.description.strip() or None

    session.add(wallet)
    session.commit()
    session.refresh(wallet)
    return wallet_out(session, wallet)


@router.delete("/{wallet_id}", status_code=status.HTTP_204_NO_CONTENT)
def archive_wallet(
    wallet_id: int,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> Response:
    wallet = owned_or_404(session, Wallet, wallet_id, user, "Wallet")
    if ledger.balance(session, ledger.wallet_code(wallet.id or 0)) > 0:
        raise conflict("Move the money out of this wallet before you remove it.")
    if rule_for(session, wallet.id) is not None:
        raise conflict("Remove the split rule for this wallet first.")
    wallet.archived_at = utcnow()
    session.add(wallet)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
