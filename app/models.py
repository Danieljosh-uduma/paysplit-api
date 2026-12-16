from datetime import datetime, timezone

from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(SQLModel, table=True):
    __tablename__ = "app_user"

    id: int | None = Field(default=None, primary_key=True)
    first_name: str = Field(max_length=80)
    last_name: str = Field(max_length=80)
    email: str = Field(index=True, unique=True, max_length=255)
    password_hash: str
    email_verified_at: datetime | None = None
    country: str | None = Field(default=None, max_length=2)
    phone: str | None = Field(default=None, max_length=32)
    expected_salary_day: int | None = None
    kyc_status: str = Field(default="not_started", max_length=24)
    is_admin: bool = Field(default=False)
    created_at: datetime = Field(default_factory=utcnow)


class PendingRegistration(SQLModel, table=True):
    """A sign-up that waits for email verification before the account is created."""

    __tablename__ = "pending_registration"

    id: int | None = Field(default=None, primary_key=True)
    email: str = Field(index=True, unique=True, max_length=255)
    first_name: str = Field(max_length=80)
    last_name: str = Field(max_length=80)
    password_hash: str
    code_hash: str | None = Field(default=None, index=True, max_length=64)
    expires_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class Token(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    kind: str = Field(max_length=24)
    token_hash: str = Field(index=True, unique=True, max_length=64)
    expires_at: datetime
    used_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class KycCheck(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    id_type: str = Field(max_length=8)
    id_last4: str = Field(max_length=4)
    identity_name: str | None = Field(default=None, max_length=160)
    # The ID is kept encrypted because HePaid needs it to open the salary account.
    # It is never sent to the browser and never logged.
    id_number_encrypted: str | None = Field(default=None)
    provider_ref: str | None = Field(default=None, max_length=120)
    status: str = Field(default="pending", max_length=24)
    # Legacy column from the Dojah liveness step. It is not exposed or used.
    liveness_status: str = Field(default="not_required", max_length=24)
    reason: str | None = Field(default=None, max_length=120)
    created_at: datetime = Field(default_factory=utcnow)


class SalaryAccount(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True, unique=True)
    provider_ref: str | None = Field(default=None, max_length=120)
    account_name: str | None = Field(default=None, max_length=160)
    account_number: str | None = Field(default=None, max_length=32)
    bank_name: str | None = Field(default=None, max_length=80)
    bank_code: str | None = Field(default=None, max_length=16)
    status: str = Field(default="pending", max_length=24)
    failure_reason: str | None = Field(default=None, max_length=200)
    created_at: datetime = Field(default_factory=utcnow)


class Wallet(SQLModel, table=True):
    __tablename__ = "wallet"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    name: str = Field(max_length=80)
    category: str = Field(max_length=40)
    target_amount: int | None = None
    description: str | None = Field(default=None, max_length=500)
    created_at: datetime = Field(default_factory=utcnow)
    archived_at: datetime | None = None


class Beneficiary(SQLModel, table=True):
    __tablename__ = "beneficiary"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    name: str = Field(max_length=80)
    category: str = Field(max_length=40)
    bank_code: str = Field(max_length=16)
    bank_name: str = Field(max_length=80)
    account_number: str = Field(max_length=10)
    account_name: str = Field(max_length=160)
    narration: str | None = Field(default=None, max_length=120)
    created_at: datetime = Field(default_factory=utcnow)
    archived_at: datetime | None = None


class SplitRule(SQLModel, table=True):
    __tablename__ = "split_rule"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    destination_type: str = Field(max_length=16)
    # One rule per destination. These unique columns hold that rule in the database.
    wallet_id: int | None = Field(default=None, foreign_key="wallet.id", unique=True)
    beneficiary_id: int | None = Field(
        default=None, foreign_key="beneficiary.id", unique=True
    )
    name: str = Field(max_length=80)
    method: str = Field(max_length=16)
    value: int
    priority: int
    status: str = Field(default="active", max_length=16)
    created_at: datetime = Field(default_factory=utcnow)


class SalaryCredit(SQLModel, table=True):
    __tablename__ = "salary_credit"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    salary_account_id: int = Field(foreign_key="salaryaccount.id")
    amount: int
    currency: str = Field(default="NGN", max_length=3)
    provider_ref: str = Field(unique=True, max_length=120)
    status: str = Field(default="pending", max_length=16)
    received_at: datetime = Field(default_factory=utcnow)


class SplitRun(SQLModel, table=True):
    __tablename__ = "split_run"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    salary_credit_id: int = Field(foreign_key="salary_credit.id", index=True)
    trigger: str = Field(default="manual", max_length=16)
    status: str = Field(default="pending", max_length=16)
    total_amount: int
    allocated_amount: int = Field(default=0)
    remaining_amount: int = Field(default=0)
    currency: str = Field(default="NGN", max_length=3)
    run_ref: str = Field(unique=True, max_length=24)
    created_by_admin_id: int | None = None
    failure_reason: str | None = Field(default=None, max_length=200)
    created_at: datetime = Field(default_factory=utcnow)


class SplitAllocation(SQLModel, table=True):
    __tablename__ = "split_allocation"

    id: int | None = Field(default=None, primary_key=True)
    split_run_id: int = Field(foreign_key="split_run.id", index=True)
    rule_id: int | None = Field(default=None, foreign_key="split_rule.id")
    destination_type: str = Field(max_length=16)
    destination_id: int
    requested_amount: int
    allocated_amount: int = Field(default=0)
    currency: str = Field(default="NGN", max_length=3)
    status: str = Field(default="pending", max_length=16)
    reason: str | None = Field(default=None, max_length=40)


class Transaction(SQLModel, table=True):
    __tablename__ = "transaction"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    split_run_id: int | None = Field(default=None, foreign_key="split_run.id")
    type: str = Field(max_length=24)
    status: str = Field(default="pending", max_length=16)
    amount: int
    fee: int = Field(default=0)
    currency: str = Field(default="NGN", max_length=3)
    ref: str = Field(unique=True, max_length=40)
    provider_ref: str | None = Field(default=None, max_length=120)
    source: str = Field(max_length=80)
    destination: str = Field(max_length=80)
    narration: str | None = Field(default=None, max_length=120)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class LedgerAccount(SQLModel, table=True):
    __tablename__ = "ledger_account"

    id: int | None = Field(default=None, primary_key=True)
    code: str = Field(unique=True, max_length=40)
    name: str = Field(max_length=80)
    kind: str = Field(max_length=16)
    owner_user_id: int | None = None


class LedgerEntry(SQLModel, table=True):
    __tablename__ = "ledger_entry"

    id: int | None = Field(default=None, primary_key=True)
    transaction_id: int | None = Field(default=None, foreign_key="transaction.id", index=True)
    account_code: str = Field(max_length=40, index=True)
    direction: str = Field(max_length=8)
    amount: int
    currency: str = Field(default="NGN", max_length=3)
    created_at: datetime = Field(default_factory=utcnow)


class Notification(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    title: str = Field(max_length=120)
    body: str
    read_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class WebhookEvent(SQLModel, table=True):
    __tablename__ = "webhook_event"

    id: int | None = Field(default=None, primary_key=True)
    provider: str = Field(default="hepaid", max_length=24)
    event_id: str = Field(unique=True, max_length=120)
    type: str = Field(default="", max_length=64)
    payload_json: str
    processed_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class AuditLog(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    actor_id: int | None = Field(default=None, foreign_key="app_user.id", index=True)
    action: str = Field(max_length=64)
    target: str | None = Field(default=None, max_length=120)
    meta_json: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
