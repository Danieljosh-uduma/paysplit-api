import logging
from datetime import datetime

import httpx

from app.config import settings
from app.providers.base import IdentityResult, ProviderError
from app.providers.common import field, json_body, require_keys, response_message

log = logging.getLogger("paysplit.paystack")

KEYS_MESSAGE = "Paystack keys are not set. Add PAYSTACK_SECRET_KEY."
NO_ANSWER = "Paystack did not answer. Try again in a moment."
BAD_KEYS = "Paystack rejected the API key. Check PAYSTACK_SECRET_KEY."
CHECK_FAILED = "Paystack could not check that BVN. Check the number and try again."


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

    def _get(self, path: str) -> dict:
        require_keys(bool(self.secret_key), KEYS_MESSAGE)
        try:
            response = httpx.get(
                f"{self.base_url}{path}",
                headers={"Authorization": f"Bearer {self.secret_key}"},
                timeout=20,
            )
        except httpx.HTTPError as error:
            # The URL holds the BVN, so log only the error type, never the URL.
            log.warning("Paystack resolve BVN failed: %s", type(error).__name__)
            raise ProviderError(NO_ANSWER)

        payload = json_body(response)
        if response.status_code == 401:
            raise ProviderError(BAD_KEYS)
        if response.status_code != 200 or payload.get("status") is not True:
            message = response_message(payload, response.status_code)[:200]
            log.warning("Paystack resolve BVN returned %s: %s", response.status_code, message)
            if response.status_code in (400, 404, 200):
                raise ProviderError(CHECK_FAILED, 400)
            raise ProviderError(message)
        return payload

    def start_kyc(
        self,
        *,
        id_type: str,
        id_number: str,
        first_name: str,
        last_name: str,
        dob: str | None = None,
    ) -> IdentityResult:
        if id_type != "bvn":
            raise ProviderError("Paystack checks BVN only. Use your BVN to finish KYC.")

        payload = self._get(f"/bank/resolve_bvn/{id_number}")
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
