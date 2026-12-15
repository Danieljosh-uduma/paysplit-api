# PaySplit tool choices

| Tool | Why it is used | Limits and operational notes |
| --- | --- | --- |
| FastAPI | Typed Python API, dependency-based session/auth checks, and generated OpenAPI. | The API owns authorization and money logic; UI checks are only guidance. |
| Next.js | App Router web client with server-side API proxying and reusable React pages. | Deploy as its own web service and keep API credentials out of browser variables. |
| HePaid | Virtual salary accounts, bank lookup/account resolution, and beneficiary transfers. | Capabilities require provider access; use sandbox keys and signed webhook verification. |
| Paystack | Configured payment-provider integration for supported payment use cases. | Do not assume it provides salary-account liveness; only enable endpoints that have been verified with the account. |
| Aiven | Managed PostgreSQL for production persistence. | Require TLS with `sslmode=require`; use backups and migrations for schema changes. |
| Render | Hosts the FastAPI service and terminates public TLS. | Set proxy-header handling, HTTPS origins, health checks, and environment secrets in the service configuration. |
| Vercel | Hosts the Next.js client and provides managed HTTPS. | Configure the API origin and set the matching exact web origin in API CORS settings. |

The local demo seed only supports SQLite to prevent accidental demo data writes to a hosted database. Production deployment and provider verification are operator steps and are not performed by the seed command.
