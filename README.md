# PaySplit API

FastAPI service for PaySplit auth, identity checks, salary accounts, double-entry ledger, split rules, transfers, transaction history, and admin operations. The companion Next.js app lives in [`../web`](../web) in this workspace.

**GitHub:** [paysplit-api](https://github.com/Danieljosh-uduma/paysplit-api) · [paysplit-web](https://github.com/Danieljosh-uduma/paysplit-web)

**App guide video:** [Watch how to use PaySplit](https://drive.google.com/file/d/1FbJjkxcfERZeCCJkVryPBZV8OdhCohHU/view?usp=sharing)

## Local setup

Requirements: Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
cd api
uv sync
cp .env.example .env
# Set DATABASE_URL to a local SQLite URL for development, then add provider/mail keys as needed.
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

`DATABASE_URL` accepts SQLite or PostgreSQL. PostgreSQL URLs must use `postgresql+psycopg://`; Aiven requires `?sslmode=require`. The service creates missing tables on startup; use a migration process before changing existing production schemas.

## Configuration

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | SQLite development database or PostgreSQL connection string. |
| `JWT_SECRET` | Session signing secret; use a unique random value of at least 32 characters in production. |
| `KYC_ID_KEY` | Encryption key for identity numbers; set a separate random value in production. |
| `APP_BASE_URL` | Public API origin. Set to the Render HTTPS URL in production. |
| `WEB_BASE_URL` | Exact web origin allowed by CORS and used for secure session cookies/reset links. |
| `HEPAID_BASE_URL`, `HEPAID_SECRET_KEY`, `HEPAID_WEBHOOK_SECRET` | HePaid provider and signed webhook settings. |
| `PAYSTACK_BASE_URL`, `PAYSTACK_SECRET_KEY` | Paystack provider configuration where enabled. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM` | Email delivery for verification and account messages. |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | Optional first-admin bootstrap. Set a unique email and password of at least 12 characters; the admin is created on startup only if no account with that email exists. |

The API allows credentials only from the exact `WEB_BASE_URL`. When `APP_BASE_URL` is HTTPS, the app requires an HTTPS `WEB_BASE_URL`, redirects HTTP requests to HTTPS, and sets `Secure`, `HttpOnly`, `SameSite=Lax` session cookies. Keep Render's HTTPS proxy headers enabled. Never commit `.env` or real keys.

## Main endpoints

- `/api/auth/*` — `POST /auth/register` stores a pending registration and sends a verification code; the account is created only when the code is verified with `POST /auth/verify-email`. `/api/profile`, `/api/kyc/*`, `/api/salary/account`
- `/api/wallets`, `/api/beneficiaries`, `/api/rules`
- `/api/dashboard`, `/api/splits`, `/api/transactions` (including CSV/PDF statements and receipt PDFs), `/api/notifications`
- `/api/admin/*` (admin-only), `/api/webhooks/hepaid`
- `/health`

Money amounts are integer kobo. The ledger is the source of truth for balances and requires every posting to balance. Split rules run in priority order; percentage rules apply to the salary credit, fixed rules use their configured amount, and a rule that exceeds the remaining balance is skipped without partial payment. Each run only uses the unallocated portion of its latest confirmed credit.

## Demo data

`make seed-demo` creates one already-verified demo user, three wallets, three fixed rules, and a ₦100,000 salary credit. One rule is skipped for insufficient funds. It only writes to SQLite, refuses PostgreSQL, and refuses to overwrite an existing user. It prints a generated password once; keep it private.

```bash
cd api
DATABASE_URL=sqlite:///./paysplit-demo.db make seed-demo
```

`make credit EMAIL=you@example.com` credits an existing eligible account (verified email, approved KYC, active salary account) with ₦50,000 through the same ingestion and split path as admin pay-in. Pass `AMOUNT=75000` to change the naira amount. It uses the configured `DATABASE_URL`.

## Checks

```bash
cd api
uv run pytest -q
uv run python -m compileall -q app
```

## Deployment: Render + Aiven

Deploy this repository as a Render web service with root directory `.`. [`render.yaml`](render.yaml) provides the service blueprint; set the `sync: false` variables in Render, including an Aiven PostgreSQL URL with SSL required. Set `APP_BASE_URL` to the Render HTTPS origin and `WEB_BASE_URL` to the Vercel HTTPS origin. Configure HePaid's webhook URL as `https://<render-origin>/api/webhooks/hepaid` and its signing secret in `HEPAID_WEBHOOK_SECRET`.

Do not use the local demo seed against Aiven. Before public release, provision provider sandbox credentials and verify the complete KYC and webhook flow against those sandboxes. The web client is maintained in the separate [paysplit-web repository](https://github.com/Danieljosh-uduma/paysplit-web).

## Known limits

- Database startup uses `SQLModel.metadata.create_all`; it is not a schema migration system.
- Provider availability and capabilities depend on HePaid/Paystack account access and sandbox configuration.
- Liveness capture is not implemented because the configured provider has no liveness endpoint.
- Automated payouts depend on HePaid transfer and webhook/reconciliation behavior; inspect failures and retries in the admin run view.
