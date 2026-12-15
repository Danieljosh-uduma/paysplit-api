from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.audit import audit
from app.db import get_session
from app.errors import conflict
from app.models import Beneficiary, SplitRule, User, Wallet
from app.ownership import owned_or_404
from app.schemas import RuleIn, RuleOut, RuleUpdateIn, RuleValidateOut, rule_out
from app.security import current_user

router = APIRouter(prefix="/rules", tags=["rules"])

SAMPLE_SALARY = 60_000_000  # ₦600,000 in kobo
DUPLICATE_DESTINATION = "A rule already exists for this destination."


def owned_rule(session: Session, user: User, rule_id: int) -> SplitRule:
    return owned_or_404(session, SplitRule, rule_id, user, "Rule")


def check_destination(session: Session, user: User, body: RuleIn, rule_id: int | None) -> None:
    if body.destination_type == "wallet":
        wallet = owned_or_404(session, Wallet, body.wallet_id or 0, user, "Wallet")
        taken = session.exec(
            select(SplitRule).where(SplitRule.wallet_id == wallet.id)
        ).first()
    else:
        beneficiary = owned_or_404(
            session, Beneficiary, body.beneficiary_id or 0, user, "Beneficiary"
        )
        taken = session.exec(
            select(SplitRule).where(SplitRule.beneficiary_id == beneficiary.id)
        ).first()

    if taken is not None and taken.id != rule_id:
        raise conflict(DUPLICATE_DESTINATION)


def amounts(session: Session, user: User, ignore_rule_id: int | None = None) -> tuple[int, int]:
    rules = session.exec(select(SplitRule).where(SplitRule.user_id == user.id)).all()
    total_fixed = 0
    total_percent = 0
    for rule in rules:
        if rule.id == ignore_rule_id:
            continue
        if rule.method == "fixed":
            total_fixed += rule.value
        else:
            total_percent += rule.value
    return total_fixed, total_percent


@router.get("")
def list_rules(
    status_filter: str | None = None,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> list[RuleOut]:
    query = select(SplitRule).where(SplitRule.user_id == user.id)
    if status_filter in {"active", "paused"}:
        query = query.where(SplitRule.status == status_filter)
    rules = session.exec(query.order_by(SplitRule.priority.asc(), SplitRule.created_at.asc())).all()
    return [rule_out(session, rule) for rule in rules]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_rule(
    body: RuleIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> RuleOut:
    check_destination(session, user, body, None)
    rule = SplitRule(
        user_id=user.id,
        destination_type=body.destination_type,
        wallet_id=body.wallet_id if body.destination_type == "wallet" else None,
        beneficiary_id=body.beneficiary_id if body.destination_type == "beneficiary" else None,
        name=body.name,
        method=body.method,
        value=body.value,
        priority=body.priority,
    )
    session.add(rule)
    audit(session, user.id, "rule.created", target=rule.name)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise conflict(DUPLICATE_DESTINATION)
    session.refresh(rule)
    return rule_out(session, rule)


@router.post("/validate")
def validate_rule(body: RuleIn, user: User = Depends(current_user), session: Session = Depends(get_session)) -> RuleValidateOut:
    check_destination(session, user, body, None)

    total_fixed, total_percent = amounts(session, user)
    if body.method == "fixed":
        total_fixed += body.value
    else:
        total_percent += body.value

    allocated = total_fixed + (SAMPLE_SALARY * total_percent + 5000) // 10000
    remaining = SAMPLE_SALARY - allocated
    warnings = []
    if remaining < 0:
        warnings.append("These rules take more than a salary of ₦600,000.00.")
    if total_percent > 10000:
        warnings.append("The percentages add up to more than 100%.")

    return RuleValidateOut(
        valid=remaining >= 0,
        warnings=warnings,
        total_fixed=total_fixed,
        total_percent_bps=total_percent,
        sample_salary=SAMPLE_SALARY,
        allocated=allocated,
        remaining=remaining,
    )


@router.get("/{rule_id}")
def read_rule(
    rule_id: int,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> RuleOut:
    return rule_out(session, owned_rule(session, user, rule_id))


@router.patch("/{rule_id}")
def update_rule(
    rule_id: int,
    body: RuleUpdateIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> RuleOut:
    rule = owned_rule(session, user, rule_id)

    if body.name is not None:
        rule.name = body.name.strip() or rule.name
    if body.method is not None:
        method = body.method.strip().lower()
        if method not in {"fixed", "percentage"}:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose a valid method.")
        rule.method = method
    if body.value is not None:
        if body.value <= 0:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Enter an amount above zero.")
        if rule.method == "percentage" and body.value > 10000:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "A percentage cannot be above 100%."
            )
        rule.value = body.value
    if body.priority is not None:
        if not 1 <= body.priority <= 10:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Pick a priority from 1 to 10.")
        rule.priority = body.priority

    session.add(rule)
    audit(session, user.id, "rule.updated", target=rule.name)
    session.commit()
    session.refresh(rule)
    return rule_out(session, rule)


@router.post("/{rule_id}/pause")
def pause_rule(
    rule_id: int,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> RuleOut:
    rule = owned_rule(session, user, rule_id)
    rule.status = "paused"
    session.add(rule)
    audit(session, user.id, "rule.paused", target=rule.name)
    session.commit()
    session.refresh(rule)
    return rule_out(session, rule)


@router.post("/{rule_id}/resume")
def resume_rule(
    rule_id: int,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> RuleOut:
    rule = owned_rule(session, user, rule_id)
    rule.status = "active"
    session.add(rule)
    audit(session, user.id, "rule.resumed", target=rule.name)
    session.commit()
    session.refresh(rule)
    return rule_out(session, rule)


@router.delete("/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_rule(
    rule_id: int,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> Response:
    rule = owned_rule(session, user, rule_id)
    audit(session, user.id, "rule.deleted", target=rule.name)
    session.delete(rule)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
