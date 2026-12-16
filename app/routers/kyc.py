from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlmodel import Session, select

from app.audit import audit
from app.crypto import encrypt_id
from app.db import get_session
from app.emails import kyc_result_email, send_email
from app.models import KycCheck, User
from app.notifications import notify
from app.providers.base import ProviderError
from app.providers.dojah import provider as dojah
from app.providers.paystack import provider as paystack
from app.salary_accounts import get_account, provision_salary_account
from app.schemas import (
    BankOut,
    KycCheckOut,
    KycLivenessIn,
    KycLivenessOut,
    KycStartIn,
    KycStatusOut,
    kyc_check_out,
    salary_account_out,
)
from app.security import current_user

router = APIRouter(prefix="/kyc", tags=["kyc"])

KYC_APPROVED = "approved"


def latest_check(session: Session, user_id: int) -> KycCheck | None:
    return session.exec(
        select(KycCheck).where(KycCheck.user_id == user_id).order_by(KycCheck.created_at.desc())
    ).first()


def status_out(session: Session, user: User) -> KycStatusOut:
    check = latest_check(session, user.id)
    account = get_account(session, user.id)
    return KycStatusOut(
        kyc_status=user.kyc_status,
        identity_checked=bool(check and check.status == "verified"),
        liveness_verified=bool(check and check.liveness_status == "verified"),
        check=kyc_check_out(check) if check else None,
        salary_account=salary_account_out(account),
    )


@router.get("/banks")
def list_kyc_banks(_: User = Depends(current_user)) -> list[BankOut]:
    try:
        return [BankOut(**bank) for bank in paystack.list_banks()]
    except ProviderError as error:
        raise HTTPException(error.status_code, str(error))


@router.post("/start")
def start_kyc(
    body: KycStartIn,
    background: BackgroundTasks,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> KycStatusOut:
    if user.email_verified_at is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Verify your email before you start KYC.")
    if user.kyc_status == KYC_APPROVED:
        raise HTTPException(status.HTTP_409_CONFLICT, "Your identity is already approved.")

    try:
        result = dojah.start_kyc(
            id_type=body.id_type,
            id_number=body.id_number,
            first_name=body.first_name,
            last_name=body.last_name,
            dob=body.dob,
            bank_code=body.bank_code,
            account_number=body.account_number,
        )
    except ProviderError as error:
        raise HTTPException(error.status_code, str(error))

    check = KycCheck(
        user_id=user.id,
        id_type=body.id_type,
        id_last4=body.id_number[-4:],
        identity_name=result.identity_name,
        id_number_encrypted=encrypt_id(body.id_number) if result.ok else None,
        provider_ref=result.provider_ref,
        status="verified" if result.ok else "rejected",
        reason=result.reason,
    )
    session.add(check)

    if not result.ok:
        user.kyc_status = "rejected"
        session.add(user)
        audit(
            session,
            user.id,
            "kyc.started",
            target=f"{body.id_type}:{check.id_last4}",
            meta=result.reason,
        )
        session.commit()
        return status_out(session, user)

    # Dojah verifies BVN/NIN/vNIN directly against NIBSS/NIMC and approves KYC to open the salary account.
    user.kyc_status = KYC_APPROVED
    session.add(user)
    audit(session, user.id, "kyc.started", target=f"{body.id_type}:{check.id_last4}")
    audit(session, user.id, "kyc.approved", target=user.email)

    account = provision_salary_account(session, user)
    if account.status == "active":
        notify(
            session,
            user.id,
            "Your salary account is ready",
            f"Send your salary to {account.account_number} ({account.bank_name}).",
        )
    else:
        notify(
            session,
            user.id,
            "Your identity is approved",
            "We could not open your salary account. Try again from the dashboard.",
        )

    subject, text = kyc_result_email(
        user.first_name,
        approved=True,
        account_number=account.account_number,
        bank_name=account.bank_name,
    )
    background.add_task(send_email, user.email, subject, text)
    session.commit()
    return status_out(session, user)


@router.post("/liveness")
def verify_liveness(
    body: KycLivenessIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> KycLivenessOut:
    if user.email_verified_at is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Verify your email before your liveness check.")
    check = latest_check(session, user.id)
    if user.kyc_status != KYC_APPROVED or check is None or check.status != "verified":
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Complete identity verification before your liveness check.",
        )

    try:
        result = dojah.check_liveness(body.image)
    except ProviderError as error:
        raise HTTPException(error.status_code, str(error))

    check.liveness_status = "verified" if result.ok else "failed"
    session.add(check)
    audit(
        session,
        user.id,
        "kyc.liveness_passed" if result.ok else "kyc.liveness_failed",
        target=f"{check.id_type}:{check.id_last4}",
        meta=result.reason,
    )
    session.commit()
    return KycLivenessOut(
        ok=result.ok,
        liveness_status=check.liveness_status,
        probability=result.probability,
        face_detected=result.face_detected,
        reason=result.reason,
        status=status_out(session, user),
    )


@router.get("/status")
def read_status(
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> KycStatusOut:
    return status_out(session, user)
