from collections.abc import Iterator

from sqlmodel import Session, SQLModel, create_engine

from app.config import settings


def _database_url() -> str:
    configured_url = settings.database_url or "sqlite:///./paysplit.db"
    # Several hosting providers still supply the legacy `postgres://` URL.
    # SQLAlchemy needs the PostgreSQL dialect name and this project uses psycopg 3.
    if configured_url.startswith("postgres://"):
        return configured_url.replace("postgres://", "postgresql+psycopg://", 1)
    if configured_url.startswith("postgresql://"):
        return configured_url.replace("postgresql://", "postgresql+psycopg://", 1)
    return configured_url


url = _database_url()

if url.startswith("sqlite"):
    engine = create_engine(url, connect_args={"check_same_thread": False})
else:
    engine = create_engine(url, pool_size=5, max_overflow=5, pool_pre_ping=True)


def init_db() -> None:
    from app import models  # noqa: F401  (register tables before create_all)

    SQLModel.metadata.create_all(engine)
    _patch_sqlite()
    _chart_of_accounts()
    _bootstrap_admin()


def _bootstrap_admin() -> None:
    """Create a configured first admin, but never promote or rotate an existing account."""
    from app.models import User, utcnow
    from app.security import hash_password
    from sqlmodel import select

    from app.config import settings

    if not settings.admin_password:
        return
    if len(settings.admin_password) < 12:
        raise RuntimeError("ADMIN_PASSWORD must contain at least 12 characters.")

    with Session(engine) as session:
        existing = session.exec(
            select(User).where(User.email == settings.admin_email.strip().lower())
        ).first()
        if existing is not None:
            if not existing.is_admin:
                raise RuntimeError(
                    "ADMIN_EMAIL already belongs to a member account; choose a separate admin email."
                )
            return
        session.add(
            User(
                first_name="PaySplit",
                last_name="Admin",
                email=settings.admin_email.strip().lower(),
                password_hash=hash_password(settings.admin_password),
                email_verified_at=utcnow(),
                is_admin=True,
            )
        )
        session.commit()


def _chart_of_accounts() -> None:
    from app import ledger

    with Session(engine) as session:
        ledger.ensure_account(session, ledger.CLEARING, "Clearing", "asset")
        ledger.ensure_account(session, ledger.FEES, "Fees", "revenue")
        session.commit()


def _patch_sqlite() -> None:
    """Add columns that create_all cannot add to an existing local SQLite file."""
    if not url.startswith("sqlite"):
        return
    from app.models import KycCheck

    table = KycCheck.__tablename__
    with engine.begin() as connection:
        rows = connection.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
        columns = {row[1] for row in rows}
        if columns and "id_number_encrypted" not in columns:
            connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN id_number_encrypted TEXT")


def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session
