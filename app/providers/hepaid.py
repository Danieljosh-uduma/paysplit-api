import hashlib
import hmac
import logging
import time

import httpx

from app.config import settings
from app.providers.base import AccountResult, ProviderError
from app.providers.common import field, json_body, response_message

log = logging.getLogger("paysplit.hepaid")

KEYS_MESSAGE = "HePaid keys are not set. Add HEPAID_SECRET_KEY."
NO_ANSWER = "HePaid did not answer. Try again in a moment."


def verify_webhook(raw: bytes, header: str, secret: str, tol: int = 300) -> bool:
    """HePaid-Signature: HMAC-SHA256 of "{t}.{raw}", 5 minute window."""
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    t, v1 = parts.get("t", ""), parts.get("v1", "")
    if not t.isdigit():
        return False
    expected = hmac.new(secret.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(v1, expected) and abs(time.time() - int(t)) <= tol


def _rows(payload: dict) -> list:
    rows = payload.get("data")
    if isinstance(rows, dict):
        rows = rows.get("banks") or []
    return rows if isinstance(rows, list) else []


class HePaidProvider:
    def __init__(self, base_url: str, secret_key: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.secret_key = secret_key

    def _headers(self, idempotency_key: str | None = None) -> dict[str, str]:
        if not self.secret_key:
            raise ProviderError(KEYS_MESSAGE)
        headers = {"Authorization": f"Bearer {self.secret_key}"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    def _call(
        self,
        method: str,
        path: str,
        *,
        json: dict | None = None,
        params: dict | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[int, dict]:
        headers = self._headers(idempotency_key)
        try:
            response = httpx.request(
                method,
                f"{self.base_url}{path}",
                json=json,
                params=params,
                headers=headers,
                timeout=30,
            )
        except httpx.HTTPError as error:
            log.warning("HePaid %s failed: %s", path, error)
            raise ProviderError(NO_ANSWER)
        return response.status_code, json_body(response)

    def create_virtual_account(
        self,
        *,
        user_id: int,
        email: str,
        name: str,
        identity: dict | None = None,
    ) -> AccountResult:
        reference = f"user_{user_id}"
        body = {
            "reference": reference,
            "customer": {"email": email, "name": name, "externalId": reference},
            "accountName": f"PaySplit - {name}"[:60],
            "currency": "NGN",
            "metadata": {"userId": str(user_id)},
        }
        if identity:
            body["identity"] = identity

        status_code, payload = self._call(
            "POST",
            "/virtual-accounts",
            json=body,
            idempotency_key=f"{user_id}-salary-account",
        )

        if status_code >= 400:
            message = response_message(payload, status_code)
            log.warning("HePaid virtual account failed: %s", message)
            return AccountResult(status="failed", failure_reason=message[:200])

        data = payload.get("data") or {}
        accounts = data.get("accounts") or []
        account = accounts[0] if accounts else {}
        number = field(account, "accountNumber", "account_number")
        if not number:
            return AccountResult(status="failed", failure_reason="HePaid returned no account number.")

        return AccountResult(
            status="active",
            provider_ref=field(data, "reference") or reference,
            account_name=field(account, "accountName", "account_name") or body["accountName"],
            account_number=number,
            bank_name=field(account, "bankName", "bank_name") or None,
            bank_code=field(account, "bankCode", "bank_code") or None,
        )

    def transfer(
        self,
        *,
        reference: str,
        amount: int,
        bank_code: str,
        account_number: str,
        account_name: str,
        narration: str | None = None,
    ) -> dict[str, str]:
        """Pay a beneficiary. The key is the transaction ref, so a retry never pays twice."""
        status_code, payload = self._call(
            "POST",
            "/transfers",
            json={
                "reference": reference,
                "amount": amount,
                "currency": "NGN",
                "bankCode": bank_code,
                "accountNumber": account_number,
                "accountName": account_name,
                "narration": narration or "PaySplit transfer",
            },
            idempotency_key=reference,
        )

        if status_code >= 400:
            message = response_message(payload, status_code)
            log.warning("HePaid transfer failed: %s", message)
            raise ProviderError(message[:200])

        data = payload.get("data") or {}
        return {
            "provider_ref": field(data, "reference", "id", "transferReference"),
            "status": field(data, "status") or "pending",
        }

    def transfer_status(self, reference: str) -> str:
        """Map the provider status to success, failed or pending."""
        status_code, payload = self._call("GET", f"/transfers/{reference}")
        if status_code >= 400:
            raise ProviderError("HePaid could not check the transfer status.")
        data = payload.get("data") or {}
        raw = field(data, "status").lower()
        if raw in {"succeeded", "successful", "success", "completed"}:
            return "success"
        if raw in {"failed", "reversed", "error"}:
            return "failed"
        return "pending"

    def banks(self) -> list[dict[str, str]]:
        status_code, payload = self._call("GET", "/banks")
        if status_code >= 400:
            log.warning("HePaid banks returned %s", status_code)
            raise ProviderError("HePaid could not send the bank list.")

        banks = []
        for row in _rows(payload):
            if not isinstance(row, dict):
                continue
            code = field(row, "code", "bankCode", "bank_code")
            name = field(row, "name", "bankName", "bank_name")
            if code and name:
                banks.append({"code": code, "name": name})
        return banks

    def resolve_account(self, *, bank_code: str, account_number: str) -> dict[str, str]:
        status_code, payload = self._call(
            "GET",
            "/transfers/resolve-account",
            params={"bankCode": bank_code, "accountNumber": account_number},
        )

        if status_code == 404:
            raise ProviderError("HePaid could not find an account with that number.")
        if status_code >= 400:
            log.warning("HePaid resolve returned %s", status_code)
            raise ProviderError("HePaid could not check that account. Check the details.")

        data = payload.get("data") or {}
        account_name = field(data, "accountName", "account_name")
        if not account_name:
            raise ProviderError("HePaid returned no account name for that account.")
        return {
            "account_name": account_name,
            "account_number": field(data, "accountNumber", "account_number") or account_number,
            "bank_code": field(data, "bankCode", "bank_code") or bank_code,
        }


provider = HePaidProvider(settings.hepaid_base_url, settings.hepaid_secret_key)
