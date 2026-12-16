import os
import tempfile
import hashlib
import hmac
import json
import time
from datetime import timedelta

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
from app.providers.base import ProviderError  # noqa: E402
from app.providers.dojah import DojahProvider  # noqa: E402
from app.providers.paystack import PaystackProvider  # noqa: E402
from app.routers import auth as auth_router  # noqa: E402
from app.routers import kyc as kyc_router  # noqa: E402
from app.security import COOKIE_NAME, _hash_token, create_session_token, hash_password  # noqa: E402
from app.models import (
    PendingRegistration,
    SalaryAccount,
    SalaryCredit,
    SplitRun,
    User,
    WebhookEvent,
    utcnow,
)  # noqa: E402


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

    # Accounts are created only after email verification. Plant a valid code on the
    # pending registration, then verify it so the account exists and the session starts.
    with Session(engine) as session:
        pending = session.exec(
            select(PendingRegistration).where(PendingRegistration.email == email)
        ).one()
        pending.code_hash = _hash_token("123456")
        pending.expires_at = utcnow() + timedelta(hours=24)
        session.add(pending)
        session.commit()

    assert client.post(
        "/api/auth/verify-email", json={"email": email, "code": "123456"}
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

        blocked_wallet = client.post(
            "/api/wallets", json={"name": "Rent", "category": "Savings"}
        )
        assert blocked_wallet.status_code == 403
        assert blocked_wallet.json()["error"]["code"] == "kyc_required"

        with Session(engine) as session:
            user = session.exec(select(User).where(User.email == "access.a@example.com")).one()
            user.kyc_status = "approved"
            session.add(user)
            session.commit()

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


def test_login_unverified_resends_verification_code():
    with Session(engine) as session:
        user = User(
            first_name="Unverified",
            last_name="User",
            email="unverified@example.com",
            password_hash=hash_password("Password123"),
            email_verified_at=None,
        )
        session.add(user)
        session.commit()

    with TestClient(app) as client:
        response = client.post(
            "/api/auth/login",
            json={"email": "unverified@example.com", "password": "Password123"},
        )
        assert response.status_code == 403, response.text
        assert response.json()["error"]["code"] == "email_unverified"
        assert response.json()["error"]["email"] == "unverified@example.com"

        # A pending registration with a code hash now exists for resend.
        with Session(engine) as session:
            pending = session.exec(
                select(PendingRegistration).where(
                    PendingRegistration.email == "unverified@example.com"
                )
            ).one()
            assert pending.code_hash is not None

        # Verifying the code verifies the existing account and signs the user in.
        with Session(engine) as session:
            pending = session.exec(
                select(PendingRegistration).where(
                    PendingRegistration.email == "unverified@example.com"
                )
            ).one()
            pending.code_hash = _hash_token("123456")
            pending.expires_at = utcnow() + timedelta(hours=24)
            session.add(pending)
            session.commit()

        assert client.post(
            "/api/auth/verify-email",
            json={"email": "unverified@example.com", "code": "123456"},
        ).status_code == 200

        with Session(engine) as session:
            user = session.exec(
                select(User).where(User.email == "unverified@example.com")
            ).one()
            assert user.email_verified_at is not None
            assert session.exec(select(PendingRegistration)).all() == []


def test_paystack_bvn_match_and_kyc_routes(monkeypatch):
    class FakeResponse:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload

        def json(self) -> dict:
            return self._payload

    calls: list[tuple[str, str, dict | None]] = []

    def fake_request(method: str, url: str, **kwargs):
        calls.append((method, url, kwargs.get("json")))
        if url.endswith("/bvn/match"):
            return FakeResponse(
                200,
                {
                    "status": True,
                    "message": "Verification successful",
                    "data": {
                        "is_blacklisted": False,
                        "account_number": True,
                        "first_name": True,
                        "last_name": True,
                    },
                },
            )
        if "/bank/resolve_bvn/" in url:
            return FakeResponse(
                451,
                {
                    "status": False,
                    "message": "BVN Service Unavailable",
                    "code": "feature_unavailable",
                },
            )
        return FakeResponse(
            200,
            {
                "status": True,
                "data": [
                    {"code": "058", "name": "Guaranty Trust Bank"},
                    {"code": "044", "name": "Access Bank"},
                ],
            },
        )

    monkeypatch.setattr("app.providers.paystack.httpx.request", fake_request)
    provider = PaystackProvider("https://api.paystack.co", "sk_live_testkey")

    matched = provider.start_kyc(
        id_type="bvn",
        id_number="22222222222",
        first_name="Test",
        last_name="User",
        bank_code="058",
        account_number="0123456789",
    )
    assert matched.ok is True
    assert matched.provider_ref == "paystack_bvn_match_2222"
    assert calls[-1][0] == "POST"
    assert calls[-1][1].endswith("/bvn/match")

    with pytest.raises(ProviderError) as unavailable:
        provider.start_kyc(
            id_type="bvn",
            id_number="22222222222",
            first_name="Test",
            last_name="User",
        )
    assert "BVN Match" in str(unavailable.value)

    monkeypatch.setattr(kyc_router, "paystack", provider)
    with TestClient(app) as client:
        register_and_login(client, "kyc.paystack@example.com")
        banks_res = client.get("/api/kyc/banks")
        assert banks_res.status_code == 200
        assert [item["code"] for item in banks_res.json()] == ["044", "058"]


def test_dojah_bvn_nin_and_vnin_kyc_flow(monkeypatch):
    class FakeResponse:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload

        def json(self) -> dict:
            return self._payload

    calls: list[tuple[str, dict | None, dict | None]] = []

    def fake_request(method: str, url: str, **kwargs):
        assert method == "GET"
        headers = kwargs.get("headers") or {}
        params = kwargs.get("params") or {}
        calls.append((url, params, headers))
        assert headers.get("AppId") == "app_test"
        assert headers.get("Authorization") == "sec_test"

        if url.endswith("/api/v1/kyc/bvn"):
            fn_match = params.get("first_name", "").lower() == "john"
            ln_match = params.get("last_name", "").lower() == "musa"
            return FakeResponse(
                200,
                {
                    "entity": {
                        "bvn": {"value": "2*****22222", "status": True},
                        "first_name": {"confidence_value": 100 if fn_match else 0, "status": fn_match},
                        "last_name": {"confidence_value": 100 if ln_match else 0, "status": ln_match},
                    }
                },
            )
        if url.endswith("/api/v1/kyc/nin"):
            if params.get("nin") != "70123456789":
                return FakeResponse(404, {"error": "NIN not found"})
            return FakeResponse(
                200,
                {
                    "entity": {
                        "first_name": "JOHN",
                        "last_name": "DOE",
                        "date_of_birth": "1990-01-01",
                    }
                },
            )
        if url.endswith("/api/v1/kyc/vnin"):
            return FakeResponse(
                200,
                {
                    "entity": {
                        "firstname": "JANE",
                        "surname": "SMITH",
                        "vnin": "AB012345678910YZ",
                    }
                },
            )
        return FakeResponse(404, {"error": "Not found"})

    monkeypatch.setattr("app.providers.dojah.httpx.request", fake_request)
    dojah_provider = DojahProvider("https://sandbox.dojah.io", "app_test", "sec_test")

    bvn_ok = dojah_provider.start_kyc(
        id_type="bvn",
        id_number="22222222222",
        first_name="John",
        last_name="Musa",
        dob="1997-05-16",
    )
    assert bvn_ok.ok is True
    assert bvn_ok.provider_ref == "dojah_bvn_2222"

    bvn_mismatch = dojah_provider.start_kyc(
        id_type="bvn",
        id_number="22222222222",
        first_name="Other",
        last_name="Musa",
    )
    assert bvn_mismatch.ok is False
    assert bvn_mismatch.reason == "identity_mismatch"

    nin_dob_mismatch = dojah_provider.start_kyc(
        id_type="nin",
        id_number="70123456789",
        first_name="John",
        last_name="Doe",
        dob="1995-01-01",
    )
    assert nin_dob_mismatch.ok is False
    assert nin_dob_mismatch.reason == "date_of_birth_mismatch"

    vnin_ok = dojah_provider.start_kyc(
        id_type="vnin",
        id_number="AB012345678910YZ",
        first_name="Jane",
        last_name="Smith",
    )
    assert vnin_ok.ok is True
    assert vnin_ok.provider_ref == "dojah_vnin_10YZ"
    assert vnin_ok.identity_name == "JANE SMITH"

    with pytest.raises(ProviderError) as missing_err:
        dojah_provider.start_kyc(
            id_type="nin",
            id_number="00000000000",
            first_name="John",
            last_name="Doe",
        )
    assert missing_err.value.status_code == 400

    monkeypatch.setattr(kyc_router, "dojah", dojah_provider)
    monkeypatch.setattr(kyc_router, "send_email", lambda *_args, **_kwargs: None)

    class FakeAccount:
        status = "failed"
        account_name = None
        account_number = None
        bank_name = None
        bank_code = None
        failure_reason = "sandbox"

    monkeypatch.setattr(kyc_router, "provision_salary_account", lambda *_args, **_kwargs: FakeAccount())

    with TestClient(app) as client:
        register_and_login(client, "kyc.dojah@example.com")

        bad_type = client.post(
            "/api/kyc/start",
            json={
                "id_type": "passport",
                "id_number": "12345678901",
                "first_name": "John",
                "last_name": "Doe",
            },
        )
        assert bad_type.status_code == 422

        nin_res = client.post(
            "/api/kyc/start",
            json={
                "id_type": "nin",
                "id_number": "70123456789",
                "first_name": "John",
                "last_name": "Doe",
                "dob": "1990-01-01",
            },
        )
        assert nin_res.status_code == 200, nin_res.text
        body = nin_res.json()
        assert body["kyc_status"] == "approved"
        assert body["identity_checked"] is True
        assert body["check"]["id_type"] == "nin"
        assert body["check"]["id_last4"] == "6789"


def test_dojah_liveness_endpoint_and_provider(monkeypatch):
    class FakeResponse:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload

        def json(self) -> dict:
            return self._payload

    def fake_request(method: str, url: str, **kwargs):
        assert method == "POST"
        assert url == "https://sandbox.dojah.io/api/v1/ml/liveness"
        assert kwargs["headers"]["AppId"] == "app_test"
        assert kwargs["headers"]["Authorization"] == "sec_test"
        image = (kwargs.get("json") or {}).get("image")
        assert not str(image).startswith("data:")

        if image == "NOFACE":
            return FakeResponse(
                200,
                {"entity": {"face": {"face_detected": False, "multiface_detected": False}}},
            )
        if image == "SUNGLASSES":
            return FakeResponse(
                200,
                {
                    "entity": {
                        "face": {
                            "face_detected": True,
                            "multiface_detected": False,
                            "details": {"sunglasses": {"value": True}},
                        }
                    }
                },
            )
        if image == "SPOOF":
            return FakeResponse(
                200,
                {
                    "entity": {
                        "face": {"confidence": 40.0},
                        "liveness": {"liveness_check": False, "liveness_probability": 22},
                    }
                },
            )
        return FakeResponse(
            200,
            {
                "entity": {
                    "face": {"confidence": 99.9},
                    "liveness": {"liveness_check": True, "liveness_probability": 98.4},
                }
            },
        )

    monkeypatch.setattr("app.providers.dojah.httpx.request", fake_request)
    dojah_provider = DojahProvider("https://sandbox.dojah.io", "app_test", "sec_test")

    passed = dojah_provider.check_liveness("data:image/jpeg;base64,VALIDSELFIE")
    assert passed.ok is True
    assert passed.probability == 98.4
    assert passed.face_detected is True

    no_face = dojah_provider.check_liveness("NOFACE")
    assert no_face.ok is False
    assert no_face.face_detected is False

    glasses = dojah_provider.check_liveness("SUNGLASSES")
    assert glasses.ok is False
    assert "sunglasses" in (glasses.reason or "").lower()

    spoof = dojah_provider.check_liveness("SPOOF")
    assert spoof.ok is False
    assert spoof.probability == 22.0

    monkeypatch.setattr(kyc_router, "dojah", dojah_provider)
    with Session(engine) as session:
        liveness_user = User(
            first_name="Live",
            last_name="Tester",
            email="liveness.dojah@example.com",
            password_hash=hash_password("Password123"),
            email_verified_at=utcnow(),
            kyc_status="not_started",
        )
        session.add(liveness_user)
        session.commit()
        session.refresh(liveness_user)
        liveness_user_id = liveness_user.id or 0

    with TestClient(app) as client:
        client.cookies.set(COOKIE_NAME, create_session_token(liveness_user_id))

        blocked = client.post("/api/kyc/liveness", json={"image": "VALIDSELFIE"})
        assert blocked.status_code == 403

        with Session(engine) as session:
            user = session.get(User, liveness_user_id)
            assert user is not None
            user.kyc_status = "approved"
            session.add(user)
            from app.models import KycCheck

            session.add(
                KycCheck(
                    user_id=user.id or 0,
                    id_type="bvn",
                    id_last4="2222",
                    identity_name="John Musa",
                    provider_ref="dojah_bvn_2222",
                    status="verified",
                )
            )
            session.commit()

        live_ok = client.post(
            "/api/kyc/liveness",
            json={"image": "data:image/jpeg;base64,VALIDSELFIE"},
        )
        assert live_ok.status_code == 200, live_ok.text
        data = live_ok.json()
        assert data["ok"] is True
        assert data["liveness_status"] == "verified"
        assert data["probability"] == 98.4
        assert data["status"]["liveness_verified"] is True
        assert data["status"]["check"]["liveness_status"] == "verified"
