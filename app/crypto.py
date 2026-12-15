import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings


def _fernet() -> Fernet:
    # One key for ID numbers. Set KYC_ID_KEY in production; JWT_SECRET is the fallback.
    secret = settings.kyc_id_key or settings.jwt_secret
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
    return Fernet(key)


def encrypt_id(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt_id(token: str | None) -> str | None:
    if not token:
        return None
    try:
        return _fernet().decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        return None
