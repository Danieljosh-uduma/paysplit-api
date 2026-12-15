import logging

from sqlmodel import Session, select

from app.crypto import decrypt_id
from app.models import KycCheck, SalaryAccount, User
from app.providers.base import ProviderError
from app.providers.hepaid import provider as hepaid

log = logging.getLogger("paysplit.salary")


def get_account(session: Session, user_id: int) -> SalaryAccount | None:
    return session.exec(select(SalaryAccount).where(SalaryAccount.user_id == user_id)).first()


def identity_block(session: Session, user_id: int) -> dict | None:
    """The ID HePaid needs. Decrypted only for this call and never returned or logged."""
    check = session.exec(
        select(KycCheck)
        .where(KycCheck.user_id == user_id, KycCheck.status == "verified")
        .order_by(KycCheck.created_at.desc())
    ).first()
    number = decrypt_id(check.id_number_encrypted) if check else None
    if not number:
        return None
    return {"type": "Bvn" if check.id_type == "bvn" else "Nin", "number": number}


def provision_salary_account(session: Session, user: User) -> SalaryAccount:
    """Create one HePaid virtual account for the user. Safe to call again."""
    account = get_account(session, user.id)
    if account is not None and account.status == "active":
        return account

    name = f"{user.first_name} {user.last_name}".strip()
    result = None
    failure = None
    try:
        result = hepaid.create_virtual_account(
            user_id=user.id,
            email=user.email,
            name=name,
            identity=identity_block(session, user.id),
        )
        if result.status != "active":
            failure = result.failure_reason or "HePaid did not create the account."
    except ProviderError as error:
        failure = str(error)
        log.warning("Salary account for user %s failed: %s", user.id, failure)

    if account is None:
        account = SalaryAccount(user_id=user.id)

    if failure is None and result is not None:
        account.provider_ref = result.provider_ref
        account.account_name = result.account_name
        account.account_number = result.account_number
        account.bank_name = result.bank_name
        account.bank_code = result.bank_code
        account.status = "active"
        account.failure_reason = None
    else:
        account.status = "failed"
        account.failure_reason = (failure or "Provisioning failed.")[:200]

    session.add(account)
    session.commit()
    session.refresh(account)
    return account
