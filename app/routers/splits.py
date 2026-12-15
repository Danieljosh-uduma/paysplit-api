from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlmodel import Session, select

from app.db import get_session
from app.eligibility import require_disburse_eligible
from app.errors import api_error, not_found
from app.models import SplitRun, User
from app.notifications import notify_split_run
from app.schemas import SplitAllocationOut, SplitPreviewOut, SplitRunIn, SplitRunOut
from app.split_views import run_detail, run_out
from app.splitter import Plan, SplitError, plan_split, run_split

router = APIRouter(prefix="/splits", tags=["splits"])


def split_error(error: SplitError) -> HTTPException:
    return api_error(status.HTTP_400_BAD_REQUEST, error.code, error.message)


def preview_out(plan: Plan) -> SplitPreviewOut:
    return SplitPreviewOut(
        salary_credit_id=plan.salary_credit_id,
        base_amount=plan.base_amount,
        available_amount=plan.available_amount,
        allocations=[
            SplitAllocationOut(
                rule_id=item.rule.id,
                rule_name=item.rule.name,
                destination_type=item.rule.destination_type,
                destination_id=(
                    item.rule.wallet_id
                    if item.rule.destination_type == "wallet"
                    else item.rule.beneficiary_id
                )
                or 0,
                destination_name=item.destination_name,
                method=item.rule.method,
                requested_amount=item.requested_amount,
                allocated_amount=item.allocated_amount,
                status=item.status,
                reason=item.reason,
            )
            for item in plan.allocations
        ],
        allocated_amount=plan.allocated_amount,
        remaining_amount=plan.remaining_amount,
    )


@router.post("/preview")
def preview_split(
    user: User = Depends(require_disburse_eligible),
    session: Session = Depends(get_session),
) -> SplitPreviewOut:
    try:
        plan = plan_split(session, user.id or 0)
    except SplitError as error:
        raise split_error(error)
    return preview_out(plan)


@router.post("/run")
def start_split(
    body: SplitRunIn,
    background: BackgroundTasks,
    user: User = Depends(require_disburse_eligible),
    session: Session = Depends(get_session),
) -> SplitRunOut:
    if not body.confirm:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Send confirm: true to run the split.",
        )
    try:
        run = run_split(session, user_id=user.id or 0, trigger="manual")
    except SplitError as error:
        raise split_error(error)
    if run.status in {"success", "partial"}:
        notify_split_run(session, user, run, background)
    return run_out(run)


@router.get("")
def list_runs(
    user: User = Depends(require_disburse_eligible),
    session: Session = Depends(get_session),
) -> list[SplitRunOut]:
    runs = session.exec(
        select(SplitRun)
        .where(SplitRun.user_id == user.id)
        .order_by(SplitRun.created_at.desc())
    ).all()
    return [run_out(run) for run in runs]


@router.get("/{run_id}")
def read_run(
    run_id: int,
    user: User = Depends(require_disburse_eligible),
    session: Session = Depends(get_session),
):
    run = session.get(SplitRun, run_id)
    if run is None or run.user_id != user.id:
        raise not_found("Split run")
    return run_detail(session, run)
