from fastapi import APIRouter, Depends
from sqlmodel import Session

from app.audit import audit
from app.db import get_session
from app.models import User
from app.schemas import ProfileIn, UserOut, user_out
from app.security import current_user

router = APIRouter(prefix="/profile", tags=["profile"])


@router.patch("")
def update_profile(
    body: ProfileIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> UserOut:
    user.country = body.country
    user.phone = body.phone
    user.expected_salary_day = body.expected_salary_day
    session.add(user)
    audit(session, user.id, "profile.updated", target=user.email)
    session.commit()
    session.refresh(user)
    return user_out(session, user)
