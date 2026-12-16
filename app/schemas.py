import re
from datetime import date, datetime

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator
from sqlmodel import Session, select

from app import ledger
from app.models import Beneficiary, KycCheck, SalaryAccount, SplitRule, User, Wallet

PASSWORD_RULES = "At least 8 characters, with one letter and one number."

PHONE_PATTERN = re.compile(r"^\+?\d{7,15}$")


def required_text(value: str, message: str = "This field is required.") -> str:
    value = value.strip()
    if not value:
        raise ValueError(message)
    return value


def check_password(value: str) -> str:
    if len(value) < 8 or not re.search(r"[A-Za-z]", value) or not re.search(r"\d", value):
        raise ValueError(PASSWORD_RULES)
    return value


class RegisterIn(BaseModel):
    first_name: str
    last_name: str
    email: EmailStr
    password: str
    confirm_password: str

    @field_validator("first_name", "last_name")
    @classmethod
    def not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("This field is required.")
        return value

    @field_validator("password")
    @classmethod
    def password_rules(cls, value: str) -> str:
        return check_password(value)

    @model_validator(mode="after")
    def passwords_match(self) -> "RegisterIn":
        if self.password != self.confirm_password:
            raise ValueError("Passwords do not match.")
        return self


class LoginIn(BaseModel):
    email: EmailStr
    password: str
    remember_me: bool = False


class VerifyEmailIn(BaseModel):
    token: str | None = None
    email: EmailStr | None = None
    code: str | None = None


class TokenIn(BaseModel):
    token: str


class EmailIn(BaseModel):
    email: EmailStr


class ResetPasswordIn(BaseModel):
    token: str
    password: str
    confirm_password: str

    @field_validator("password")
    @classmethod
    def password_rules(cls, value: str) -> str:
        return check_password(value)

    @model_validator(mode="after")
    def passwords_match(self) -> "ResetPasswordIn":
        if self.password != self.confirm_password:
            raise ValueError("Passwords do not match.")
        return self


class ChangePasswordIn(BaseModel):
    current_password: str
    password: str
    confirm_password: str

    @field_validator("password")
    @classmethod
    def password_rules(cls, value: str) -> str:
        return check_password(value)

    @model_validator(mode="after")
    def passwords_match(self) -> "ChangePasswordIn":
        if self.password != self.confirm_password:
            raise ValueError("Passwords do not match.")
        return self


class ProfileIn(BaseModel):
    country: str
    phone: str
    expected_salary_day: int | None = None

    @field_validator("country")
    @classmethod
    def country_code(cls, value: str) -> str:
        value = value.strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", value):
            raise ValueError("Use a two-letter country code, for example NG.")
        return value

    @field_validator("phone")
    @classmethod
    def phone_number(cls, value: str) -> str:
        cleaned = re.sub(r"[\s\-().]", "", value)
        if not PHONE_PATTERN.fullmatch(cleaned):
            raise ValueError("Enter a phone number, for example +2348012345678.")
        return cleaned

    @field_validator("expected_salary_day")
    @classmethod
    def salary_day(cls, value: int | None) -> int | None:
        if value is not None and not 1 <= value <= 31:
            raise ValueError("Pick a day from 1 to 31.")
        return value


class KycStartIn(BaseModel):
    id_type: str
    id_number: str
    first_name: str
    last_name: str
    dob: str | None = None
    bank_code: str | None = None
    account_number: str | None = None

    @field_validator("id_type")
    @classmethod
    def known_id_type(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in {"bvn", "nin", "vnin"}:
            raise ValueError("Choose BVN, Virtual NIN, or NIN.")
        return value

    @field_validator("id_number")
    @classmethod
    def clean_id_number(cls, value: str) -> str:
        cleaned = re.sub(r"[\s\-]", "", value).upper()
        if not re.fullmatch(r"(?:\d{11}|[A-Z0-9]{16})", cleaned):
            raise ValueError("Enter an 11-digit BVN/NIN or 16-character Virtual NIN.")
        return cleaned

    @field_validator("first_name", "last_name")
    @classmethod
    def name_not_blank(cls, value: str) -> str:
        return required_text(value)

    @field_validator("dob")
    @classmethod
    def valid_dob(cls, value: str | None) -> str | None:
        if not value:
            return None
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValueError("Use the date of birth as YYYY-MM-DD.")
        return value

    @field_validator("bank_code")
    @classmethod
    def clean_bank_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("account_number")
    @classmethod
    def ten_digits_or_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = re.sub(r"\s", "", value)
        if not cleaned:
            return None
        if not re.fullmatch(r"\d{10}", cleaned):
            raise ValueError("Enter the 10 digits of your bank account number.")
        return cleaned

    @model_validator(mode="after")
    def id_matches_type(self) -> "KycStartIn":
        if bool(self.bank_code) != bool(self.account_number):
            raise ValueError("Select your bank and enter your 10-digit account number.")
        if self.id_type == "vnin" and not re.fullmatch(r"[A-Z0-9]{16}", self.id_number):
            raise ValueError("Enter the 16 characters of your Virtual NIN.")
        if self.id_type in {"bvn", "nin"} and not re.fullmatch(r"\d{11}", self.id_number):
            raise ValueError(f"Enter the 11 digits of your {self.id_type.upper()}.")
        return self


class KycLivenessIn(BaseModel):
    image: str

    @field_validator("image")
    @classmethod
    def non_empty_image(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Capture or upload a selfie image.")
        if len(cleaned) > 8_000_000:
            raise ValueError("Selfie image is too large. Keep it under 6 MB.")
        return cleaned


class KycCheckOut(BaseModel):
    id_type: str
    id_last4: str
    identity_name: str | None
    status: str
    liveness_status: str = "not_required"
    reason: str | None
    created_at: datetime


class SalaryAccountOut(BaseModel):
    status: str
    account_name: str | None = None
    account_number: str | None = None
    bank_name: str | None = None
    bank_code: str | None = None
    failure_reason: str | None = None
    next_step: str | None = None


class KycStatusOut(BaseModel):
    kyc_status: str
    identity_checked: bool
    liveness_verified: bool = False
    check: KycCheckOut | None = None
    salary_account: SalaryAccountOut | None = None


class KycLivenessOut(BaseModel):
    ok: bool
    liveness_status: str
    probability: float | None = None
    face_detected: bool = False
    reason: str | None = None
    status: KycStatusOut


class RuleSummaryOut(BaseModel):
    id: int
    name: str
    method: str
    value: int
    priority: int
    status: str


class WalletIn(BaseModel):
    name: str
    category: str
    target_amount: int | None = None
    description: str | None = None

    @field_validator("name", "category")
    @classmethod
    def not_blank(cls, value: str) -> str:
        return required_text(value)

    @field_validator("target_amount")
    @classmethod
    def positive_target(cls, value: int | None) -> int | None:
        if value is not None and value <= 0:
            raise ValueError("Enter a target above zero.")
        return value


class WalletUpdateIn(BaseModel):
    name: str | None = None
    category: str | None = None
    target_amount: int | None = None
    description: str | None = None


class WalletOut(BaseModel):
    id: int
    name: str
    category: str
    target_amount: int | None
    description: str | None
    balance: int
    created_at: datetime
    rule: RuleSummaryOut | None = None


class BankOut(BaseModel):
    code: str
    name: str


class ResolveIn(BaseModel):
    bank_code: str
    account_number: str

    @field_validator("bank_code")
    @classmethod
    def code_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Choose a bank.")
        return value

    @field_validator("account_number")
    @classmethod
    def ten_digits(cls, value: str) -> str:
        cleaned = re.sub(r"\s", "", value)
        if not re.fullmatch(r"\d{10}", cleaned):
            raise ValueError("Enter the 10 digits of the account number.")
        return cleaned


class ResolveOut(BaseModel):
    account_name: str
    account_number: str
    bank_code: str


class BeneficiaryIn(BaseModel):
    name: str
    category: str
    bank_code: str
    bank_name: str
    account_number: str
    account_name: str
    narration: str | None = None

    @field_validator("name", "category", "bank_code", "bank_name", "account_name")
    @classmethod
    def not_blank(cls, value: str) -> str:
        return required_text(value)

    @field_validator("account_number")
    @classmethod
    def ten_digits(cls, value: str) -> str:
        cleaned = re.sub(r"\s", "", value)
        if not re.fullmatch(r"\d{10}", cleaned):
            raise ValueError("Enter the 10 digits of the account number.")
        return cleaned


class BeneficiaryUpdateIn(BaseModel):
    name: str | None = None
    category: str | None = None
    narration: str | None = None


class BeneficiaryOut(BaseModel):
    id: int
    name: str
    category: str
    bank_code: str
    bank_name: str
    account_number: str
    account_name: str
    narration: str | None
    created_at: datetime
    rule: RuleSummaryOut | None = None


class RuleIn(BaseModel):
    name: str
    destination_type: str
    wallet_id: int | None = None
    beneficiary_id: int | None = None
    method: str
    value: int
    priority: int

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, value: str) -> str:
        return required_text(value, "Give the rule a name.")

    @field_validator("destination_type")
    @classmethod
    def known_destination(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in {"wallet", "beneficiary"}:
            raise ValueError("Choose a wallet or a beneficiary.")
        return value

    @field_validator("method")
    @classmethod
    def known_method(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in {"fixed", "percentage"}:
            raise ValueError("Choose a fixed amount or a percentage.")
        return value

    @field_validator("priority")
    @classmethod
    def priority_range(cls, value: int) -> int:
        if not 1 <= value <= 10:
            raise ValueError("Pick a priority from 1 to 10.")
        return value

    @model_validator(mode="after")
    def destination_set(self) -> "RuleIn":
        if self.destination_type == "wallet" and not self.wallet_id:
            raise ValueError("Choose a wallet.")
        if self.destination_type == "beneficiary" and not self.beneficiary_id:
            raise ValueError("Choose a beneficiary.")
        if self.value <= 0:
            raise ValueError("Enter an amount above zero.")
        if self.method == "percentage" and self.value > 10000:
            raise ValueError("A percentage cannot be above 100%.")
        return self


class RuleUpdateIn(BaseModel):
    name: str | None = None
    method: str | None = None
    value: int | None = None
    priority: int | None = None


class RuleValidateOut(BaseModel):
    valid: bool
    warnings: list[str]
    total_fixed: int
    total_percent_bps: int
    sample_salary: int
    allocated: int
    remaining: int


class RuleOut(BaseModel):
    id: int
    name: str
    destination_type: str
    destination_id: int
    destination_name: str
    method: str
    value: int
    priority: int
    status: str
    created_at: datetime


class SplitAllocationOut(BaseModel):
    rule_id: int | None
    rule_name: str
    destination_type: str
    destination_id: int
    destination_name: str
    method: str
    requested_amount: int
    allocated_amount: int
    status: str
    reason: str | None


class SplitPreviewOut(BaseModel):
    salary_credit_id: int
    base_amount: int
    available_amount: int
    allocations: list[SplitAllocationOut]
    allocated_amount: int
    remaining_amount: int
    currency: str = "NGN"


class SplitRunIn(BaseModel):
    confirm: bool = False


class SplitRunOut(BaseModel):
    id: int
    run_ref: str
    trigger: str
    status: str
    total_amount: int
    allocated_amount: int
    remaining_amount: int
    currency: str
    failure_reason: str | None
    created_at: datetime


class TransactionOut(BaseModel):
    id: int
    type: str
    status: str
    amount: int
    ref: str
    provider_ref: str | None
    destination: str
    narration: str | None
    created_at: datetime


class SplitDetailOut(SplitRunOut):
    allocations: list[SplitAllocationOut]
    transactions: list[TransactionOut]


class PayInIn(BaseModel):
    user_id: int
    amount: int


class UserOut(BaseModel):
    id: int
    first_name: str
    last_name: str
    email: str
    email_verified: bool
    kyc_status: str
    profile_complete: bool
    is_admin: bool
    country: str | None = None
    phone: str | None = None
    expected_salary_day: int | None = None
    salary_account_status: str | None = None


def salary_account_out(account: SalaryAccount | None) -> SalaryAccountOut:
    if account is None:
        return SalaryAccountOut(status="pending", next_step="Finish KYC to get your salary account.")
    return SalaryAccountOut(
        status=account.status,
        account_name=account.account_name,
        account_number=account.account_number,
        bank_name=account.bank_name,
        bank_code=account.bank_code,
        failure_reason=account.failure_reason,
        next_step=(
            "Provisioning failed. You can try again."
            if account.status == "failed"
            else "Transfer your salary to this account number."
        ),
    )


def kyc_check_out(check: KycCheck) -> KycCheckOut:
    return KycCheckOut(
        id_type=check.id_type,
        id_last4=check.id_last4,
        identity_name=check.identity_name,
        status=check.status,
        liveness_status=check.liveness_status,
        reason=check.reason,
        created_at=check.created_at,
    )


def user_out(session: Session, user: User) -> UserOut:
    account = session.exec(select(SalaryAccount).where(SalaryAccount.user_id == user.id)).first()
    return UserOut(
        id=user.id,
        first_name=user.first_name,
        last_name=user.last_name,
        email=user.email,
        email_verified=user.email_verified_at is not None,
        kyc_status=user.kyc_status,
        profile_complete=bool(user.country and user.phone),
        is_admin=user.is_admin,
        country=user.country,
        phone=user.phone,
        expected_salary_day=user.expected_salary_day,
        salary_account_status=account.status if account else None,
    )


def mask_account(number: str) -> str:
    return f"******{number[-4:]}"


def rule_summary(rule: SplitRule | None) -> RuleSummaryOut | None:
    if rule is None:
        return None
    return RuleSummaryOut(
        id=rule.id,
        name=rule.name,
        method=rule.method,
        value=rule.value,
        priority=rule.priority,
        status=rule.status,
    )


def wallet_out(session: Session, wallet: Wallet) -> WalletOut:
    rule = session.exec(select(SplitRule).where(SplitRule.wallet_id == wallet.id)).first()
    return WalletOut(
        id=wallet.id,
        name=wallet.name,
        category=wallet.category,
        target_amount=wallet.target_amount,
        description=wallet.description,
        balance=ledger.balance(session, ledger.wallet_code(wallet.id or 0)),
        created_at=wallet.created_at,
        rule=rule_summary(rule),
    )


def beneficiary_out(session: Session, beneficiary: Beneficiary) -> BeneficiaryOut:
    rule = session.exec(
        select(SplitRule).where(SplitRule.beneficiary_id == beneficiary.id)
    ).first()
    return BeneficiaryOut(
        id=beneficiary.id,
        name=beneficiary.name,
        category=beneficiary.category,
        bank_code=beneficiary.bank_code,
        bank_name=beneficiary.bank_name,
        account_number=mask_account(beneficiary.account_number),
        account_name=beneficiary.account_name,
        narration=beneficiary.narration,
        created_at=beneficiary.created_at,
        rule=rule_summary(rule),
    )


def rule_out(session: Session, rule: SplitRule) -> RuleOut:
    if rule.destination_type == "wallet":
        destination = session.get(Wallet, rule.wallet_id)
        destination_id = rule.wallet_id or 0
    else:
        destination = session.get(Beneficiary, rule.beneficiary_id)
        destination_id = rule.beneficiary_id or 0
    return RuleOut(
        id=rule.id,
        name=rule.name,
        destination_type=rule.destination_type,
        destination_id=destination_id,
        destination_name=destination.name if destination else "Removed",
        method=rule.method,
        value=rule.value,
        priority=rule.priority,
        status=rule.status,
        created_at=rule.created_at,
    )
