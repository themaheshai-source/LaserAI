# LaserAI — AI Chat SaaS Platform

**LaserAI** is a production-ready AI chat SaaS platform featuring the **Ergo** chat experience, anonymous cookie-backed guest sessions (5 free successful AI responses, no mandatory registration), a transactional credit wallet (₹199 for 10,000 credits, 10 credits per successful response), Razorpay + optional Stripe payment processing, server-owned country-aware pricing, and a **completely isolated Private Admin Portal**.

---

## Important URL & Access Separation Rule

LaserAI deploys as **two separate web services with two distinct permanent URLs**:

| Service | Render Service Name | Example URL | Audience |
| :--- | :--- | :--- | :--- |
| **Public User App** | `laserai-public` | `https://laserai.onrender.com` | **Public — share this URL with customers** |
| **Private Admin Portal** | `laserai-admin` | `https://laserai-admin.onrender.com` | **Owner & authorized admins ONLY — never share publicly** |

- The Public User App contains **zero** `/admin` routes, **zero** admin links, and **zero** admin JavaScript/HTML bundles.
- The Private Admin Portal enforces allowlisted identities, scrypt password hashing, RFC 6238 TOTP MFA, HttpOnly/Secure/SameSite=Strict cookies, CSRF tokens, login lockout/backoff, and full audit logging — and should additionally be placed behind Cloudflare Access (see `docs/CLOUDFLARE_ACCESS.md`).

---

## Architecture Overview

```text
                      +-----------------------------------+
                      |   Public Customer Browser         |
                      +----------------+------------------+
                                       | HTTPS (Shareable Public URL)
                                       v
                      +-----------------------------------+
                      |  laserai-public (FastAPI + UI)    |
                      |  / , /api/v1/* , /health          |
                      |  (NO admin routes or assets)      |
                      +----+------------+-------------+---+
                           |            |             |
          +----------------+            |             +------------------+
          v                             v                                v
+--------------------+       +---------------------+          +---------------------+
| Ergo AI Provider   |       | Render PostgreSQL   |          | Razorpay / Stripe   |
| (Configurable API) |       | (16 normalized tbl) |          | Orders & Webhooks   |
+--------------------+       +----------^----------+          +---------------------+
                                        |
                      +-----------------+-----------------+
                      |  laserai-admin (FastAPI + UI)     |
                      |  /login , / , /admin-api/v1/*     |
                      +-----------------^-----------------+
                                        | HTTPS + Cloudflare Access (Recommended)
                      +-----------------+-----------------+
                      |   Owner / Authorized Admin        |
                      +-----------------------------------+
```

---

## Technology Stack

- **Backend:** Python 3.11+, FastAPI, Pydantic, Uvicorn, `httpx`, `itsdangerous`
- **Database:** Dual-dialect parameterized SQL layer supporting **PostgreSQL** (`psycopg2-binary`) in production and **SQLite** for local development/tests, with transactional versioned migrations (`migrations/runner.py`) and 16 normalized tables with `FOREIGN KEY`, `UNIQUE`, and `CHECK (balance >= 0)` constraints.
  - *Implementation Note:* Built directly on parameterized DB-API (`sqlite3` / `psycopg2`) rather than SQLAlchemy/Alembic so the entire stack runs, migrates, and passes all automated tests cleanly without heavy external ORM dependencies while maintaining full PostgreSQL `FOR UPDATE` row-locking and transactional integrity.
- **Frontend:** Coherent server-rendered Jinja2 + modular vanilla JS/CSS split into two completely separate applications (`apps/public_app` and `apps/admin_portal`) with light/dark mode and responsive mobile drawer.
- **Security:** `hashlib.scrypt` password hashing, RFC 6238 TOTP MFA (Google Authenticator / Authy compatible), signed HttpOnly cookies, CSRF tokens, sliding-window rate limiting (in-memory; Redis optional for multi-instance horizontal scaling), strict CSP & security headers, log redaction.

---

## Local Installation & Development

```bash
cd laserai
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

### 1. Run Database Migrations
```bash
python3 scripts/run_migrations.py
```

### 2. Bootstrap the Initial Owner Admin Account (One-Time)
```bash
export ADMIN_ALLOWLIST_EMAILS="owner@example.com"
export ADMIN_BOOTSTRAP_EMAIL="owner@example.com"
export ADMIN_BOOTSTRAP_PASSWORD="YourStrongPassword123!"
python3 scripts/bootstrap_admin.py
```
Save the printed TOTP secret/URI in your authenticator app, then unset `ADMIN_BOOTSTRAP_PASSWORD`.

### 3. Run Both Services Locally (Two Terminals)
```bash
# Terminal 1 — Public User App (http://localhost:8000)
uvicorn apps.public_app.main:app --reload --port 8000

# Terminal 2 — Private Admin Portal (http://localhost:8001)
uvicorn apps.admin_portal.main:app --reload --port 8001
```

---

## Environment Variable Reference

See `.env.example` for the complete template. Never commit `.env` or real credentials.

| Variable | Service(s) | Purpose |
| :--- | :--- | :--- |
| `APP_ENV` | Both | `development`, `staging`, or `production` (production enforces strong secrets, HTTPS URLs, and PostgreSQL) |
| `PUBLIC_APP_URL` | Both | Public User App base URL (e.g. `https://laserai.onrender.com`) |
| `ADMIN_APP_URL` | Admin | Private Admin Portal base URL (e.g. `https://laserai-admin.onrender.com`) |
| `SECRET_KEY` | Public | >=32-char random signing key for guest session cookies |
| `ADMIN_SECRET_KEY` | Admin | Separate >=32-char random signing key for admin session cookies |
| `DATABASE_URL` | Both | PostgreSQL connection string in production (`sqlite:///./laserai_dev.db` locally) |
| `TRUSTED_PROXY_IPS` | Both | Comma-separated trusted proxy IPs/CIDRs for `X-Forwarded-For` and geo headers |
| `ERGO_API_KEY`, `ERGO_API_BASE_URL`, `ERGO_MODEL_NAME` | Public (+Admin status) | Configurable OpenAI-compatible AI provider endpoint and model |
| `ERGO_TIMEOUT_SECONDS`, `ERGO_SUPPORTS_STREAMING` | Public | Provider timeout and streaming flag |
| `RAZORPAY_ENABLED`, `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET` | Public (+Admin status) | Primary India (INR) payment gateway |
| `STRIPE_ENABLED`, `STRIPE_PUBLISHABLE_KEY`, `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` | Public (+Admin status) | Optional international gateway (disabled by default) |
| `ADMIN_ALLOWLIST_EMAILS` | Admin | Comma-separated authorized admin emails |
| `ADMIN_MFA_REQUIRED` | Admin | Require TOTP MFA (`true` in production) |

---

## Ergo Provider Configuration

LaserAI does **not** fabricate simulated AI replies in production. Configure any OpenAI-compatible chat completions provider in your environment variables:

```env
ERGO_API_KEY=your_provider_api_key
ERGO_API_BASE_URL=https://api.your-provider.com/v1
ERGO_MODEL_NAME=your-chosen-model-id
ERGO_TIMEOUT_SECONDS=60
ERGO_SUPPORTS_STREAMING=false
```

When asked who it is in any language (e.g. *"Who are you?"*, *"तुम कौन हो?"*), Ergo identifies itself as **Ergo, the AI model available on LaserAI** according to your configured `disclosure_policy`.

---

## Razorpay & Optional Stripe Setup

### Razorpay (India — Primary)
1. Create a Razorpay account and obtain `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET`.
2. In Razorpay Dashboard -> **Webhooks**, add endpoint:
   `https://<your-public-domain>/api/v1/payments/razorpay/webhook`
3. Subscribe to events: `payment.captured`, `order.paid`, `payment.failed`, `refund.processed`.
4. Copy the webhook signing secret into `RAZORPAY_WEBHOOK_SECRET`.

### Stripe (Optional International)
1. Disabled by default (`STRIPE_ENABLED=false`). US ($4.99) and UK (£3.99) prices are seeded as editable examples with `is_enabled=0`.
2. Only enable after verifying merchant eligibility, setting `STRIPE_ENABLED=true` and Stripe keys/webhook secret, and configuring webhook endpoint `https://<your-public-domain>/api/v1/payments/stripe/webhook` for `checkout.session.completed`.

*Note:* Tax compliance (e.g., GST/VAT), refund terms, and currency settlement are owner-configured business/payment-provider responsibilities.

---

## Running Automated Tests

All tests use mocked AI and payment providers and never spend real money or contact live APIs:

```bash
python3 -m unittest discover -s tests -p "test_*.py" -v
```

---

## GitHub Push Instructions

```bash
cd laserai
git status
# Add your private/public GitHub repository remote:
git remote add origin https://github.com/<your-username>/<your-repo>.git
git branch -M main
git push -u origin main
```

---

## Render Deployment Instructions

1. Push this repository to GitHub (verify `.env` and `*.db` are not committed).
2. In Render Dashboard, click **New -> Blueprint** and connect your GitHub repository.
3. Render reads `render.yaml` and provisions:
   - `laserai-db` (PostgreSQL)
   - `laserai-public` (Public User App)
   - `laserai-admin` (Private Admin Portal)
4. Populate the `sync: false` secret environment variables separately on each service (never add `ADMIN_SECRET_KEY` or `ADMIN_ALLOWLIST_EMAILS` to `laserai-public`).
5. Run `python3 scripts/bootstrap_admin.py` once from the `laserai-admin` Render Shell to create the owner account and TOTP MFA secret.
6. Attach custom domains (recommended): e.g. `https://laserai.yourdomain.com` for `laserai-public` and `https://admin.yourdomain.com` for `laserai-admin` (protected by Cloudflare Access per `docs/CLOUDFLARE_ACCESS.md`).

---

## Security Checklist & Threat Model

| Threat | Mitigation Implemented |
| :--- | :--- |
| **Guest Abuse / Free-Tier Farming** | Server-side signed opaque session cookies, atomic DB transactions for the 5-free-response counter, layered per-session + per-IP sliding-window rate limits, admin block/revoke controls. |
| **Session Theft / Tampering** | `HttpOnly`, `Secure` (prod), `SameSite=Lax` (public) / `SameSite=Strict` (admin) cookies signed with `itsdangerous`; only opaque token hash stored in DB; wallet balance never stored in cookie. |
| **IDOR (Cross-Guest Access)** | Every conversation, message, wallet, and payment query filters strictly by the server-verified `guest_session_id`. |
| **Payment Spoofing / Price Tampering** | Browser cannot submit amount/currency; orders are created server-side from `country_pricing`; HMAC-SHA256 checkout & raw-body webhook signatures verified before crediting. |
| **Duplicate Webhooks / Double Spending** | Unique `provider_event_id`, unique `provider_payment_id`, unique `idempotency_key` on `credit_ledger_entries`, `CHECK (balance >= 0)`, and transactional locks (`BEGIN IMMEDIATE` / `FOR UPDATE`). |
| **Admin Takeover** | Separate service/hostname, zero links from public app, email allowlist, scrypt password hashing, RFC 6238 TOTP MFA, login throttling & lockout, CSRF tokens, session revocation, audit logs, Cloudflare Access guide. |
| **API Key / Secret Exposure** | Secrets stay in server env vars only; admin diagnostics return boolean presence flags only; JSON log formatter redacts keys/tokens/cookies/auth headers. |
| **XSS / SQL Injection** | Parameterized DB queries everywhere; strict CSP headers; frontend escapes all HTML before Markdown formatting. |

---

## Troubleshooting

- **Production startup fails with `ValueError`:** Verify `SECRET_KEY` and `ADMIN_SECRET_KEY` are distinct random strings (>=32 chars without placeholder words), `DATABASE_URL` is PostgreSQL, and URLs start with `https://`.
- **Chat returns 503 `Ergo AI provider is not configured`:** Set `ERGO_API_KEY`, `ERGO_API_BASE_URL`, and `ERGO_MODEL_NAME` in environment variables.
- **Guest loses history after clearing browser cookies:** Expected behavior for anonymous guest sessions without account registration; documented in the UI notice.
