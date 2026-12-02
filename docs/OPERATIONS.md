# LaserAI Owner Operations Runbook

## 1. Creating the First Owner Admin Account (One-Time Bootstrap)
LaserAI has **no public admin registration page**. Create the initial owner account via the Render Shell (or locally) once migrations have run:

```bash
export ADMIN_ALLOWLIST_EMAILS="owner@yourdomain.com"
export ADMIN_BOOTSTRAP_EMAIL="owner@yourdomain.com"
export ADMIN_BOOTSTRAP_PASSWORD="UseAStrongRandomPassword123!"
python3 scripts/bootstrap_admin.py
```

1. Copy the printed `otpauth://totp/...` URI or base32 secret into Google Authenticator, Authy, or 1Password.
2. Immediately remove `ADMIN_BOOTSTRAP_PASSWORD` from your shell/environment.
3. Attempting to run `bootstrap_admin.py` a second time is rejected automatically (`409`).

## 2. Adding or Removing Authorized Admin Identities
- Add the new admin's email to `ADMIN_ALLOWLIST_EMAILS` in `laserai-admin` environment variables and redeploy.
- To immediately revoke an admin's access: remove their email from `ADMIN_ALLOWLIST_EMAILS` (takes effect on the very next request) and set `is_active = 0` in `admin_users` / `is_revoked = 1` in `admin_sessions`.

## 3. Recovering Lost Access / MFA Reset
- Run a direct PostgreSQL update via Render Shell only after verifying owner identity out-of-band:
  - Generate a new scrypt hash with `python3 -c "from backend.app.security.crypto import hash_password; print(hash_password('...'))"`
  - Generate a new TOTP secret with `python3 -c "from backend.app.security.crypto import generate_totp_secret; print(generate_totp_secret())"`
  - Update `admin_users` and revoke all old rows in `admin_sessions`.

## 4. Rotating Secrets
- **Application signing keys (`SECRET_KEY`, `ADMIN_SECRET_KEY`)**: Replace in Render environment variables and redeploy. Active guest or admin cookies signed with the old key are immediately invalidated.
- **Ergo API key (`ERGO_API_KEY`)**: Rotate at your AI provider, update in Render, redeploy.
- **Razorpay / Stripe keys & webhook secrets**: Rotate in gateway dashboard, update in Render, redeploy, and test with a sandbox webhook event.

## 5. Enabling / Disabling Gateways & Configuring Regional Prices
- Toggle `razorpay_enabled` / `stripe_enabled` in **Admin Portal -> G. Platform Settings** (requires an audit reason).
- Edit regional prices via **Admin Portal -> F. Pricing & Plans** or `PUT /admin-api/v1/country-pricing`.
- Never enable US/GB Stripe pricing until `STRIPE_ENABLED=true` and live Stripe credentials + webhooks are configured and verified.
- Past transactions store their own `amount_minor` and `currency` and remain immutable when prices change.

## 6. Refund & Credit Reversal Policy
- When a `refund.processed` webhook arrives from Razorpay, LaserAI marks the `payment_orders` and `payment_transactions` records as `refunded` (never deleting transaction history), appends an immutable `refund_reversal` entry to `credit_ledger_entries`, reverses remaining unused credits floored at `0`, and writes an `audit_logs` entry.

## 7. Data Retention & Backups
- Enable automated daily backups on Render PostgreSQL.
- Guest session expiry defaults to `GUEST_SESSION_TTL_DAYS=30`; retention defaults to `DATA_RETENTION_DAYS=90`.
- Guests do not register with email/name, so clearing cookies or switching devices cannot recover local guest history or credits.
