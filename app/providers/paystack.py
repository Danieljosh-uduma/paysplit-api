import logging
import time
from datetime import datetime

import httpx

from app.config import settings
from app.providers.base import IdentityResult, ProviderError
from app.providers.common import field, json_body, require_keys, response_message

log = logging.getLogger("paysplit.paystack")

KEYS_MESSAGE = "Paystack keys are not set. Add PAYSTACK_SECRET_KEY."
NO_ANSWER = "Paystack did not answer. Try again in a moment."
BAD_KEYS = "Paystack rejected the API key. Check PAYSTACK_SECRET_KEY."
CHECK_FAILED = "Paystack could not check that BVN. Check the details and try again."
TEST_KEY_BVN_MSG = (
    "Paystack BVN verification requires a live PAYSTACK_SECRET_KEY (sk_live_...); "
    "test keys cannot verify real BVNs."
)
RESOLVE_UNAVAILABLE_LIVE = (
    "Paystack standalone BVN lookup is not enabled for this merchant. "
    "Select your bank and enter your 10-digit account number to verify via BVN Match."
)
BANKS_TTL_SECONDS = 24 * 60 * 60


def _matches(provided: str, record: str) -> bool:
    wanted = {part for part in provided.lower().split() if part}
    found = {part for part in record.lower().split() if part}
    return bool(wanted) and wanted <= found


def _date_matches(dob: str, record: str) -> bool:
    """Compare a YYYY-MM-DD date with the date string in the Paystack record."""
    if not record:
        return True
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(record[:10], fmt).date().isoformat() == dob
        except ValueError:
            continue
    return False


class PaystackProvider:
    def __init__(self, base_url: str, secret_key: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.secret_key = secret_key
        self._banks_cache: dict[str, object] = {"at": 0.0, "banks": []}

    @property
    def is_test_key(self) -> bool:
        return self.secret_key.startswith("sk_test_")

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict | None = None,
        params: dict | None = None,
        operation: str = "request",
    ) -> dict:
        require_keys(bool(self.secret_key), KEYS_MESSAGE)
        try:
            response = httpx.request(
                method,
                f"{self.base_url}{path}",
                headers={"Authorization": f"Bearer {self.secret_key}"},
                json=json,
                params=params,
                timeout=20,
            )
        except httpx.HTTPError as error:
            # The URL may hold a BVN, so log only the operation and error type, never the URL.
            log.warning("Paystack %s failed: %s", operation, type(error).__name__)
            raise ProviderError(NO_ANSWER)

        payload = json_body(response)
        if response.status_code == 401:
            raise ProviderError(BAD_KEYS)
        if response.status_code == 451 or payload.get("code") == "feature_unavailable":
            log.warning("Paystack %s unavailable (status %s)", operation, response.status_code)
            raise ProviderError(TEST_KEY_BVN_MSG if self.is_test_key else RESOLVE_UNAVAILABLE_LIVE)
        if response.status_code != 200 or payload.get("status") is not True:
            message = response_message(payload, response.status_code)[:200]
            log.warning("Paystack %s returned %s: %s", operation, response.status_code, message)
            if response.status_code in (400, 404, 422, 200):
                if self.is_test_key and operation == "bvn_match" and payload.get("code") == "not_found":
                    raise ProviderError(TEST_KEY_BVN_MSG, 400)
                raise ProviderError(CHECK_FAILED, 400)
            raise ProviderError(message)
        return payload

    def list_banks(self) -> list[dict[str, str]]:
        cached = self._banks_cache["banks"]
        fresh = time.time() - float(self._banks_cache["at"]) < BANKS_TTL_SECONDS
        if fresh and cached:
            return cached  # type: ignore[return-value]

        payload = self._request(
            "GET",
            "/bank",
            params={"country": "nigeria", "perPage": 200},
            operation="list_banks",
        )
        rows = payload.get("data") or []
        seen: set[str] = set()
        banks: list[dict[str, str]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            code = str(row.get("code") or "").strip()
            name = str(row.get("name") or "").strip()
            if not code or not name or code in seen:
                continue
            seen.add(code)
            banks.append({"code": code, "name": name})
        banks.sort(key=lambda item: item["name"].lower())
        self._banks_cache = {"at": time.time(), "banks": banks}
        return banks

    def _match_bvn(
        self,
        *,
        id_number: str,
        bank_code: str,
        account_number: str,
        first_name: str,
        last_name: str,
    ) -> IdentityResult:
        payload = self._request(
            "POST",
            "/bvn/match",
            json={
                "bvn": id_number,
                "account_number": account_number,
                "bank_code": bank_code,
                "first_name": first_name,
                "last_name": last_name,
            },
            operation="bvn_match",
        )
        data = payload.get("data") or {}
        identity_name = " ".join(part for part in (first_name, last_name) if part) or None

        if data.get("is_blacklisted") is True:
            return IdentityResult(ok=False, reason="bvn_blacklisted", identity_name=identity_name)
        if data.get("account_number") is False:
            return IdentityResult(ok=False, reason="account_mismatch", identity_name=identity_name)
        if data.get("first_name") is False or data.get("last_name") is False:
            return IdentityResult(ok=False, reason="identity_mismatch", identity_name=identity_name)

        return IdentityResult(
            ok=True,
            provider_ref=f"paystack_bvn_match_{id_number[-4:]}",
            identity_name=identity_name,
        )

    def start_kyc(
        self,
        *,
        id_type: str,
        id_number: str,
        first_name: str,
        last_name: str,
        dob: str | None = None,
        bank_code: str | None = None,
        account_number: str | None = None,
    ) -> IdentityResult:
        if id_type != "bvn":
            raise ProviderError(
                "Paystack checks BVN only (NIN verification is not supported by Paystack).",
                400,
            )

        if bank_code and account_number:
            return self._match_bvn(
                id_number=id_number,
                bank_code=bank_code,
                account_number=account_number,
                first_name=first_name,
                last_name=last_name,
            )

        payload = self._request("GET", f"/bank/resolve_bvn/{id_number}", operation="resolve_bvn")
        data = payload.get("data") or {}
        record_first = field(data, "first_name", "firstname")
        record_last = field(data, "last_name", "lastname", "surname")
        record_dob = field(data, "dob", "date_of_birth", "birthdate")
        identity_name = " ".join(part for part in (record_first, record_last) if part) or None
        if not (record_first or record_last):
            raise ProviderError("Paystack returned no record for that BVN.")

        if not (_matches(first_name, record_first) and _matches(last_name, record_last)):
            return IdentityResult(ok=False, reason="identity_mismatch", identity_name=identity_name)
        if dob and not _date_matches(dob, record_dob):
            return IdentityResult(
                ok=False, reason="date_of_birth_mismatch", identity_name=identity_name
            )

        return IdentityResult(
            ok=True,
            provider_ref=f"paystack_bvn_{id_number[-4:]}",
            identity_name=identity_name,
        )


provider = PaystackProvider(settings.paystack_base_url, settings.paystack_secret_key)
