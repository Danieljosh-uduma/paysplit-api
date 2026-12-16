from dataclasses import dataclass
from typing import Protocol


class ProviderError(Exception):
    """A provider call failed. Routers use its status code (502 by default) and message."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class IdentityResult:
    ok: bool
    provider_ref: str | None = None
    identity_name: str | None = None
    reason: str | None = None


@dataclass
class LivenessResult:
    ok: bool
    probability: float | None = None
    face_detected: bool = False
    reason: str | None = None


@dataclass
class AccountResult:
    status: str
    provider_ref: str | None = None
    account_name: str | None = None
    account_number: str | None = None
    bank_name: str | None = None
    bank_code: str | None = None
    failure_reason: str | None = None


class VerificationProvider(Protocol):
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
        """Look the ID up. Raise ProviderError when the call itself fails."""
        ...


class PaymentProvider(Protocol):
    def create_virtual_account(
        self,
        *,
        user_id: int,
        email: str,
        name: str,
    ) -> AccountResult:
        """Create the salary account. Raise ProviderError when the call fails."""
        ...
