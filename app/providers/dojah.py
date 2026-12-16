import logging
from datetime import datetime

import httpx

from app.config import settings
from app.providers.base import IdentityResult, LivenessResult, ProviderError
from app.providers.common import field, json_body, require_keys, response_message

log = logging.getLogger("paysplit.dojah")

KEYS_MESSAGE = "Dojah credentials are not set. Add DOJAH_APP_ID and DOJAH_SECRET_KEY."
NO_ANSWER = "Dojah did not answer. Try again in a moment."
BAD_KEYS = "Dojah rejected the API credentials. Check DOJAH_APP_ID and DOJAH_SECRET_KEY."
INSUFFICIENT_FUNDS = "Dojah wallet balance is insufficient to run this verification."
CHECK_FAILED = "Dojah could not verify that ID. Check the number and details and try again."


def _matches(provided: str, record: str) -> bool:
    wanted = {part for part in provided.lower().split() if part}
    found = {part for part in record.lower().split() if part}
    return bool(wanted) and wanted <= found


def _date_matches(dob: str, record: str) -> bool:
    """Compare a YYYY-MM-DD date with the date string returned by Dojah."""
    if not record:
        return True
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y"):
        try:
            if datetime.strptime(record[:11].strip(), fmt).date().isoformat() == dob:
                return True
        except ValueError:
            continue
    return False


class DojahProvider:
    def __init__(self, base_url: str, app_id: str, secret_key: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.app_id = app_id
        self.secret_key = secret_key

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: dict[str, str] | None = None,
        operation: str,
    ) -> dict:
        require_keys(bool(self.app_id and self.secret_key), KEYS_MESSAGE)
        try:
            response = httpx.request(
                method,
                f"{self.base_url}{path}",
                params=params,
                json=json,
                headers={
                    "Authorization": self.secret_key,
                    "AppId": self.app_id,
                    "Accept": "application/json",
                },
                timeout=25,
            )
        except httpx.HTTPError as error:
            log.warning("Dojah %s failed: %s", operation, type(error).__name__)
            raise ProviderError(NO_ANSWER)
        payload = json_body(response)
        if response.status_code in (401, 403):
            raise ProviderError(BAD_KEYS)
        if response.status_code == 402:
            raise ProviderError(INSUFFICIENT_FUNDS)
        if response.status_code in (400, 404, 422):
            message = response_message(payload, response.status_code)[:200]
            log.warning("Dojah %s returned %s: %s", operation, response.status_code, message)
            raise ProviderError(
                message if operation == "liveness" and message else CHECK_FAILED,
                400,
            )
        if response.status_code >= 400:
            message = response_message(payload, response.status_code)[:200]
            log.warning("Dojah %s returned %s: %s", operation, response.status_code, message)
            raise ProviderError(message)
        return payload

    def _get(
        self,
        path: str,
        params: dict[str, str],
        id_type: str,
    ) -> dict:
        return self._request("GET", path, params=params, operation=id_type)

    def check_liveness(self, image: str) -> LivenessResult:
        raw = image.strip()
        if raw.startswith("data:") and "," in raw:
            raw = raw.split(",", 1)[1].strip()
        if not raw:
            raise ProviderError("Capture or upload a clear selfie image first.", 400)

        payload = self._request(
            "POST", "/api/v1/ml/liveness", json={"image": raw}, operation="liveness"
        )
        entity = payload.get("entity")
        if not isinstance(entity, dict) or not entity:
            raise ProviderError("Dojah returned no liveness analysis for that image.")

        liveness = entity.get("liveness") if isinstance(entity.get("liveness"), dict) else {}
        face = entity.get("face") if isinstance(entity.get("face"), dict) else {}
        details = face.get("details") if isinstance(face.get("details"), dict) else {}

        raw_prob = liveness.get("liveness_probability")
        if raw_prob is None:
            raw_prob = face.get("confidence")
        probability = None
        if isinstance(raw_prob, (int, float)):
            probability = round(float(raw_prob), 1)

        if face.get("face_detected") is False:
            return LivenessResult(
                ok=False,
                probability=probability,
                face_detected=False,
                reason="No face was detected. Center your face in good lighting and try again.",
            )
        if face.get("multiface_detected") is True:
            return LivenessResult(
                ok=False,
                probability=probability,
                face_detected=True,
                reason="Multiple faces detected. Make sure only you are in the frame.",
            )

        sunglasses = details.get("sunglasses")
        if isinstance(sunglasses, dict) and sunglasses.get("value") is True:
            return LivenessResult(
                ok=False,
                probability=probability,
                face_detected=True,
                reason="Remove sunglasses and try again.",
            )

        eyes_open = details.get("eyes_open")
        if isinstance(eyes_open, dict) and eyes_open.get("value") is False:
            return LivenessResult(
                ok=False,
                probability=probability,
                face_detected=True,
                reason="Keep both eyes open and look straight into the camera.",
            )

        if liveness.get("liveness_check") is False:
            return LivenessResult(
                ok=False,
                probability=probability,
                face_detected=True,
                reason="Liveness could not be confirmed. Try again in brighter front lighting.",
            )

        if not liveness and face.get("face_detected") is None and face.get("confidence") is None:
            raise ProviderError("Dojah returned an unexpected liveness response.")
        return LivenessResult(ok=True, probability=probability, face_detected=True)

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
        kind = id_type.strip().lower()
        if kind not in {"bvn", "nin", "vnin"}:
            raise ProviderError("Choose BVN, NIN, or Virtual NIN to finish KYC.", 400)

        if kind == "bvn":
            params = {"bvn": id_number, "first_name": first_name, "last_name": last_name}
            if dob:
                params["dob"] = dob
            payload = self._get("/api/v1/kyc/bvn", params, kind)
        elif kind == "vnin":
            payload = self._get("/api/v1/kyc/vnin", {"vnin": id_number}, kind)
        else:
            payload = self._get("/api/v1/kyc/nin", {"nin": id_number}, kind)

        entity = payload.get("entity")
        if not isinstance(entity, dict) or not entity:
            raise ProviderError(f"Dojah returned no record for that {kind.upper()}.")

        # Dojah's /api/v1/kyc/bvn validation endpoint returns {status, confidence_value} objects,
        # while NIN returns plain strings. Handle both shapes.
        fn_raw = entity.get("first_name")
        ln_raw = entity.get("last_name")
        dob_raw = entity.get("date_of_birth")
        bvn_raw = entity.get("bvn")

        if isinstance(bvn_raw, dict) and bvn_raw.get("status") is False:
            raise ProviderError(CHECK_FAILED, 400)

        if isinstance(fn_raw, dict) or isinstance(ln_raw, dict):
            fn_ok = fn_raw.get("status") is True if isinstance(fn_raw, dict) else True
            ln_ok = ln_raw.get("status") is True if isinstance(ln_raw, dict) else True
            submitted_name = " ".join(part for part in (first_name, last_name) if part) or None
            if not fn_ok or not ln_ok:
                return IdentityResult(
                    ok=False, reason="identity_mismatch", identity_name=submitted_name
                )
            if dob and isinstance(dob_raw, dict) and dob_raw.get("status") is False:
                return IdentityResult(
                    ok=False, reason="date_of_birth_mismatch", identity_name=submitted_name
                )
            return IdentityResult(
                ok=True,
                provider_ref=f"dojah_{kind}_{id_number[-4:]}",
                identity_name=submitted_name,
            )

        record_first = field(entity, "first_name", "firstname")
        record_last = field(entity, "last_name", "lastname", "surname")
        record_dob = field(entity, "date_of_birth", "dob", "birthdate")
        identity_name = " ".join(part for part in (record_first, record_last) if part) or None

        if not record_first and not record_last:
            raise ProviderError(f"Dojah returned no name for that {kind.upper()}.")

        if not _matches(first_name, record_first) or not _matches(last_name, record_last):
            return IdentityResult(
                ok=False, reason="identity_mismatch", identity_name=identity_name
            )

        if dob and not _date_matches(dob, record_dob):
            return IdentityResult(
                ok=False, reason="date_of_birth_mismatch", identity_name=identity_name
            )

        return IdentityResult(
            ok=True,
            provider_ref=f"dojah_{kind}_{id_number[-4:]}",
            identity_name=identity_name,
        )


provider = DojahProvider(
    settings.dojah_base_url,
    settings.dojah_app_id,
    settings.dojah_secret_key,
)
