import os
import tempfile
import hashlib
import hmac
import json
import time

import pytest

os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mktemp(suffix='.db')}"
os.environ["JWT_SECRET"] = "test-secret-test-secret-test-secret-32"
os.environ["KYC_ID_KEY"] = "test-kyc-key-test-kyc-key-32-chars"

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlmodel import Session, select  # noqa: E402

from app.db import engine, init_db  # noqa: E402
from app.eligibility import require_disburse_eligible  # noqa: E402
from app.main import app  # noqa: E402
from app.config import settings  # noqa: E402
from app.routers import auth as auth_router  # noqa: E402
from app.models import SalaryAccount, SalaryCredit, SplitRun, User, WebhookEvent, utcnow  # noqa: E402


@pytest.fixture(autouse=True)
def isolate_api_runtime(monkeypatch):
    monkeypatch.setattr(auth_router, "send_email", lambda *_args, **_kwargs: None)
    init_db()


def register_and_login(client: TestClient, email: str) -> None:
    response = client.post(
        "/api/auth/register",
        json={
            "first_name": "Test",
            "last_name": "User",
            "email": email,
            "password": "Password123",
            "confirm_password": "Password123",
        },
    )
    assert response.status_code == 201, response.text

    # Sign in needs a verified email. The test marks it verified, then removes it for user A.
    with Session(engine) as session:
        user = session.exec(select(User).where(User.email == email)).one()
        user.email_verified_at = utcnow()
        session.add(user)
        session.commit()

    assert client.post(
        "/api/auth/login", json={"email": email, "password": "Password123"}
    ).status_code == 200


def test_unverified_user_cannot_run_a_split_or_pass_the_disburse_gate():
    with TestClient(app) as client:
        register_and_login(client, "access.a@example.com")

        # Login itself needs a verified email, so drop the flag after the session exists.
        with Session(engine) as session:
            user = session.exec(select(User).where(User.email == "access.a@example.com")).one()
            user.email_verified_at = None
            session.add(user)
            session.commit()

        response = client.post("/api/splits/run", json={"confirm": True})
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "kyc_required"
        assert client.post("/api/splits/preview").status_code == 403

        with Session(engine) as session:
            user = session.exec(select(User).where(User.email == "access.a@example.com")).one()
            try:
                require_disburse_eligible(user=user, session=session)
                raise AssertionError("an unverified user passed the gate")
            except HTTPException as error:
                assert error.status_code == 403
                assert error.detail["error"]["code"] == "kyc_required"

            user.is_admin = True
            user.email_verified_at = utcnow()
            user.kyc_status = "pending"
            session.add(user)
            session.add(
                SalaryAccount(
                    user_id=user.id or 0,
                    account_number="1000000001",
                    status="active",
                )
            )
            session.commit()
            user_id = user.id

        assert client.post("/api/admin/pay-in", json={"user_id": user_id, "amount": 100000}).status_code == 403

        wallet = client.post(
            "/api/wallets", json={"name": "Rent", "category": "Savings"}
        )
        assert wallet.status_code == 201
        wallet_id = wallet.json()["id"]

        other = TestClient(app)
        register_and_login(other, "access.b@example.com")
        assert other.get(f"/api/wallets/{wallet_id}").status_code == 404


def test_replaying_a_signed_webhook_creates_only_one_credit_and_run(monkeypatch):
    monkeypatch.setattr(settings, "hepaid_webhook_secret", "webhook-test-secret")
    with TestClient(app) as client:
        register_and_login(client, "webhook.replay@example.com")
        with Session(engine) as session:
            user = session.exec(
                select(User).where(User.email == "webhook.replay@example.com")
            ).one()
            account = SalaryAccount(
                user_id=user.id or 0,
                account_number="1000000002",
                status="active",
            )
            session.add(account)
            session.commit()
            user_id = user.id

        payload = {
            "event_id": "evt-replay-once",
            "type": "virtual_account.credited",
            "data": {
                "amount": 250_000,
                "reference": "credit-replay-once",
                "accountNumber": "1000000002",
            },
        }
        body = json.dumps(payload, separators=(",", ":")).encode()
        timestamp = str(int(time.time()))
        digest = hmac.new(
            b"webhook-test-secret", timestamp.encode() + b"." + body, hashlib.sha256
        ).hexdigest()
        headers = {"HePaid-Signature": f"t={timestamp},v1={digest}"}

        first = client.post("/api/webhooks/hepaid", content=body, headers=headers)
        second = client.post("/api/webhooks/hepaid", content=body, headers=headers)

        assert first.status_code == 200, first.text
        assert second.status_code == 200, second.text
        assert second.json()["duplicate"] is True
        with Session(engine) as session:
            assert len(session.exec(select(SalaryCredit).where(SalaryCredit.user_id == user_id)).all()) == 1
            assert len(session.exec(select(SplitRun).where(SplitRun.user_id == user_id)).all()) == 1
            assert session.exec(select(WebhookEvent).where(WebhookEvent.event_id == "evt-replay-once")).one().processed_at is not None
