from fastapi import APIRouter, Depends, HTTPException, status
from sqlmodel import Session

from app.db import get_session
from app.models import User
from app.salary_accounts import get_account, provision_salary_account
from app.schemas import SalaryAccountOut, salary_account_out
from app.security import current_user

router = APIRouter(prefix="/salary", tags=["salary"])


@router.get("/account")
def read_account(
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> SalaryAccountOut:
    return salary_account_out(get_account(session, user.id))


@router.post("/account/retry")
def retry_account(
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> SalaryAccountOut:
    if user.kyc_status != "approved":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Finish KYC before you get a salary account.")
    return salary_account_out(provision_salary_account(session, user))
