"""One server-side gate for everything that moves money."""

from fastapi import Depends, HTTPException, status
from sqlmodel import Session

from app.db import get_session
from app.errors import api_error
from app.models import User
from app.salary_accounts import get_account
from app.security import current_user


def kyc_required(message: str) -> HTTPException:
    return api_error(status.HTTP_403_FORBIDDEN, "kyc_required", message)


def assert_kyc_verified(
    user: User, message: str = "Finish your identity check before you create a wallet."
) -> User:
    """Email verified and KYC approved. Required before creating wallets."""
    if user.email_verified_at is None:
        raise kyc_required("Verify your email before you create a wallet.")
    if user.kyc_status != "approved":
        raise kyc_required(message)
    return user


def require_kyc_verified(user: User = Depends(current_user)) -> User:
    return assert_kyc_verified(user)


def assert_disburse_eligible(session: Session, user: User) -> User:
    """Email verified, KYC approved and an active salary account. Used by run and pay-in."""
    if user.email_verified_at is None:
        raise kyc_required("Verify your email before you move money.")
    if user.kyc_status != "approved":
        raise kyc_required("Finish your identity check before you move money.")
    account = get_account(session, user.id or 0)
    if account is None or account.status != "active":
        raise kyc_required("Your salary account must be active before you move money.")
    return user


def require_disburse_eligible(
    user: User = Depends(current_user), session: Session = Depends(get_session)
) -> User:
    return assert_disburse_eligible(session, user)
