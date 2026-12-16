import logging
from contextlib import asynccontextmanager

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.httpsredirect import HTTPSRedirectMiddleware
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from sqlmodel import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import settings
from app.db import engine, init_db
from app.limiter import limiter
from app.reconcile import reconcile_transfers
from app.routers import (
    admin,
    auth,
    beneficiaries,
    dashboard,
    jobs,
    kyc,
    profile,
    rules,
    salary,
    splits,
    transactions,
    notifications,
    wallets,
    webhooks,
)

logging.basicConfig(level=logging.INFO)

API_PREFIX = "/api"
RECONCILE_MINUTES = 5

scheduler = BackgroundScheduler()


def _reconcile_job() -> None:
    with Session(engine) as session:
        reconcile_transfers(session)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    if not scheduler.running:
        scheduler.add_job(
            _reconcile_job,
            "interval",
            minutes=RECONCILE_MINUTES,
            id="reconcile",
            replace_existing=True,
        )
        scheduler.start()
    yield
    if scheduler.running:
        scheduler.shutdown(wait=False)


app = FastAPI(
    title="PaySplit API",
    version="0.1.0",
    description=(
        "PaySplit API. Code: [paysplit-api](https://github.com/Danieljosh-uduma/paysplit-api) "
        "· [paysplit-web](https://github.com/Danieljosh-uduma/paysplit-web) "
        "· [App guide video](https://drive.google.com/file/d/1FbJjkxcfERZeCCJkVryPBZV8OdhCohHU/view?usp=sharing)"
    ),
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.web_base_url],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "HePaid-Signature", "Idempotency-Key", "X-Reconcile-Secret"],
)
if settings.app_base_url.startswith("https://"):
    app.add_middleware(HTTPSRedirectMiddleware)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


@app.exception_handler(StarletteHTTPException)
async def http_error(_: Request, error: StarletteHTTPException) -> JSONResponse:
    """Money routes answer with {"error": {code, message}}; the rest keep {"detail"}."""
    if isinstance(error.detail, dict) and "error" in error.detail:
        return JSONResponse(status_code=error.status_code, content=error.detail)
    return JSONResponse(status_code=error.status_code, content={"detail": error.detail})


app.include_router(auth.router, prefix=API_PREFIX)
app.include_router(profile.router, prefix=API_PREFIX)
app.include_router(kyc.router, prefix=API_PREFIX)
app.include_router(salary.router, prefix=API_PREFIX)
app.include_router(wallets.router, prefix=API_PREFIX)
app.include_router(beneficiaries.router, prefix=API_PREFIX)
app.include_router(dashboard.router, prefix=API_PREFIX)
app.include_router(rules.router, prefix=API_PREFIX)
app.include_router(splits.router, prefix=API_PREFIX)
app.include_router(transactions.router, prefix=API_PREFIX)
app.include_router(notifications.router, prefix=API_PREFIX)
app.include_router(admin.router, prefix=API_PREFIX)
app.include_router(webhooks.router, prefix=API_PREFIX)
app.include_router(jobs.router, prefix=API_PREFIX)


@app.get("/")
def root() -> dict[str, str]:
    return {
        "name": "PaySplit API",
        "api_github": "https://github.com/Danieljosh-uduma/paysplit-api",
        "web_github": "https://github.com/Danieljosh-uduma/paysplit-web",
        "guide_video": "https://drive.google.com/file/d/1FbJjkxcfERZeCCJkVryPBZV8OdhCohHU/view?usp=sharing",
    }


@app.get("/health")
def health() -> dict[str, bool]:
    return {"ok": True}
