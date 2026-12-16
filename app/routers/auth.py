from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Request,
    Response,
    status,
)
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.audit import audit
from app.db import get_session
from app.emails import (
    reset_link,
    reset_password_email,
    send_email,
    verification_email,
)
from app.limiter import limiter
from app.models import PendingRegistration, User, utcnow
from app.schemas import (
    ChangePasswordIn,
    EmailIn,
    LoginIn,
    RegisterIn,
    ResetPasswordIn,
    UserOut,
    VerifyEmailIn,
    user_out,
)
from app.security import (
    EMAIL_VERIFY_HOURS,
    PASSWORD_RESET_MINUTES,
    REMEMBER_DAYS,
    SESSION_MINUTES,
    clear_session_cookie,
    consume_pending_code,
    consume_token,
    create_session_token,
    current_user,
    hash_password,
    issue_pending_code,
    issue_token,
    set_session_cookie,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def find_user(session: Session, email: str) -> User | None:
    return session.exec(select(User).where(User.email == email.lower())).first()


@router.post("/register", status_code=status.HTTP_201_CREATED)
@limiter.limit("5/minute")
def register(
    request: Request,
    body: RegisterIn,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
) -> dict[str, str]:
    if find_user(session, body.email) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists.")

    pending = session.exec(
        select(PendingRegistration).where(PendingRegistration.email == body.email.lower())
    ).first()
    if pending is None:
        pending = PendingRegistration(
            first_name=body.first_name,
            last_name=body.last_name,
            email=body.email.lower(),
            password_hash=hash_password(body.password),
        )
        session.add(pending)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            pending = session.exec(
                select(PendingRegistration).where(PendingRegistration.email == body.email.lower())
            ).first()
            if pending is None:
                raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists.")
        session.refresh(pending)

    code = issue_pending_code(session, pending, EMAIL_VERIFY_HOURS * 60)
    subject, text = verification_email(pending.first_name, code)
    background.add_task(send_email, pending.email, subject, text)
    audit(session, None, "user.register", target=pending.email)
    session.commit()
    return {"message": "Check your email to verify it."}


@router.post("/verify-email")
def verify_email(
    body: VerifyEmailIn,
    response: Response,
    session: Session = Depends(get_session),
) -> dict[str, str | bool]:
    user = None

    if body.token:
        # Legacy verification link.
        token = consume_token(session, body.token, "email_verify")
        user = session.get(User, token.user_id) if token is not None else None
    elif body.email and body.code:
        pending = consume_pending_code(session, body.email, body.code)
        if pending is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "This code is invalid or has expired."
            )
        # Create the account only now, once the email is verified. If an account
        # already exists for this email (legacy unverified user), verify it instead
        # of creating a duplicate.
        user = find_user(session, pending.email)
        if user is None:
            user = User(
                first_name=pending.first_name,
                last_name=pending.last_name,
                email=pending.email,
                password_hash=pending.password_hash,
                email_verified_at=utcnow(),
            )
            session.add(user)
            session.flush()
        user.email_verified_at = user.email_verified_at or utcnow()
        session.delete(pending)

    if user is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "This code is invalid or has expired."
        )

    user.email_verified_at = user.email_verified_at or utcnow()
    session.add(user)
    audit(session, user.id, "auth.email_verified")
    session.commit()
    # The user just proved the inbox, so sign them in and skip one more login step.
    set_session_cookie(response, create_session_token(user.id))
    return {"message": "Email verified.", "email_verified": True}


@router.post("/resend-verification")
@limiter.limit("1/minute")
def resend_verification(
    request: Request,
    body: EmailIn,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
) -> dict[str, str]:
    pending = session.exec(
        select(PendingRegistration).where(PendingRegistration.email == body.email.lower())
    ).first()
    if pending is not None:
        code = issue_pending_code(session, pending, EMAIL_VERIFY_HOURS * 60)
        subject, text = verification_email(pending.first_name, code)
        background.add_task(send_email, pending.email, subject, text)
        audit(session, None, "auth.verification_resent", target=pending.email)
        session.commit()
    return {"message": "If the account needs verification, a new email is on its way."}


@router.post("/login")
@limiter.limit("5/minute")
def login(
    request: Request,
    body: LoginIn,
    response: Response,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
) -> UserOut:
    user = find_user(session, body.email)
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Email or password is not correct.")
    if user.email_verified_at is None:
        # The account exists but the email was never verified. Send a fresh
        # verification code and tell the client to continue at the verify page.
        pending = session.exec(
            select(PendingRegistration).where(PendingRegistration.email == user.email)
        ).first()
        if pending is None:
            pending = PendingRegistration(
                first_name=user.first_name,
                last_name=user.last_name,
                email=user.email,
                password_hash=user.password_hash,
            )
            session.add(pending)
            session.commit()
            session.refresh(pending)
        code = issue_pending_code(session, pending, EMAIL_VERIFY_HOURS * 60)
        subject, text = verification_email(pending.first_name, code)
        background.add_task(send_email, pending.email, subject, text)
        audit(session, user.id, "auth.verification_resent", target=user.email)
        session.commit()
        # Return a response (not an exception) so the background email task runs.
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={
                "error": {
                    "code": "email_unverified",
                    "message": "A new verification code has been sent to your email.",
                    "email": user.email,
                }
            },
        )

    minutes = REMEMBER_DAYS * 24 * 60 if body.remember_me else SESSION_MINUTES
    token = create_session_token(user.id, minutes)
    set_session_cookie(response, token, max_age=minutes * 60)
    audit(session, user.id, "auth.login")
    session.commit()
    return user_out(session, user)


@router.post("/logout")
def logout(response: Response, user: User = Depends(current_user)) -> dict[str, str]:
    clear_session_cookie(response)
    return {"message": "Signed out."}


@router.get("/me")
def me(user: User = Depends(current_user), session: Session = Depends(get_session)) -> UserOut:
    return user_out(session, user)


@router.post("/change-password")
@limiter.limit("5/minute")
def change_password(
    request: Request,
    body: ChangePasswordIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is not correct.")
    user.password_hash = hash_password(body.password)
    session.add(user)
    audit(session, user.id, "auth.password_changed")
    session.commit()
    return {"message": "Password updated."}


@router.post("/forgot-password")
@limiter.limit("3/minute")
def forgot_password(
    request: Request,
    body: EmailIn,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
) -> dict[str, str]:
    user = find_user(session, body.email)
    if user is not None:
        raw = issue_token(session, user, "password_reset", PASSWORD_RESET_MINUTES)
        subject, text = reset_password_email(user.first_name, reset_link(raw))
        background.add_task(send_email, user.email, subject, text)
        audit(session, user.id, "auth.password_reset_requested")
        session.commit()
    return {"message": "If that email has an account, a reset link is on its way."}


@router.post("/reset-password")
@limiter.limit("5/minute")
def reset_password(
    request: Request,
    body: ResetPasswordIn,
    session: Session = Depends(get_session),
) -> dict[str, str]:
    token = consume_token(session, body.token, "password_reset")
    if token is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This link is invalid or has expired.")

    user = session.get(User, token.user_id)
    if user is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This link is invalid or has expired.")

    user.password_hash = hash_password(body.password)
    session.add(user)
    audit(session, user.id, "auth.password_reset")
    session.commit()
    return {"message": "Password updated. Sign in with the new password."}
