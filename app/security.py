import hashlib
import secrets
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Request, Response, status
from sqlmodel import Session, select

from app.config import settings
from app.db import get_session
from app.models import Token, User, utcnow

COOKIE_NAME = "ps_session"
SESSION_MINUTES = 30
REMEMBER_DAYS = 30

EMAIL_VERIFY_HOURS = 24
PASSWORD_RESET_MINUTES = 30


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except ValueError:
        return False


def create_session_token(user_id: int, minutes: int = SESSION_MINUTES) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=minutes)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def set_session_cookie(
    response: Response, token: str, max_age: int = SESSION_MINUTES * 60
) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=max_age,
        httponly=True,
        secure=settings.web_base_url.startswith("https://"),
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def issue_token(session: Session, user: User, kind: str, minutes: int) -> str:
    raw = secrets.token_urlsafe(32)
    session.add(
        Token(
            user_id=user.id,
            kind=kind,
            token_hash=_hash_token(raw),
            expires_at=utcnow() + timedelta(minutes=minutes),
        )
    )
    session.commit()
    return raw


def issue_code(session: Session, user: User, kind: str, minutes: int) -> str:
    """Make a 6-digit code for email verification. Only its hash is stored."""
    code = f"{secrets.randbelow(1_000_000):06d}"
    session.add(
        Token(
            user_id=user.id,
            kind=kind,
            token_hash=_hash_token(code),
            expires_at=utcnow() + timedelta(minutes=minutes),
        )
    )
    session.commit()
    return code


def consume_code(session: Session, email: str, code: str, kind: str) -> Token | None:
    user = session.exec(select(User).where(User.email == email.lower())).first()
    if user is None:
        return None
    token = session.exec(
        select(Token).where(Token.token_hash == _hash_token(code.strip()))
    ).first()
    if token is None or token.kind != kind or token.user_id != user.id:
        return None
    if token.used_at is not None or token.expires_at < utcnow():
        return None
    token.used_at = utcnow()
    session.add(token)
    return token


def consume_token(session: Session, raw: str, kind: str) -> Token | None:
    token = session.exec(select(Token).where(Token.token_hash == _hash_token(raw))).first()
    if token is None or token.kind != kind:
        return None
    if token.used_at is not None or token.expires_at < utcnow():
        return None
    token.used_at = utcnow()
    session.add(token)
    return token


def current_user(
    request: Request, session: Session = Depends(get_session)
) -> User:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in to continue.")
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.InvalidTokenError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session expired. Sign in again.")
    user = session.get(User, int(payload["sub"]))
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session expired. Sign in again.")
    return user


def require_admin(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admins only.")
    return user
