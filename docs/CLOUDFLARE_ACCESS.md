# Protecting the Private Admin Portal with Cloudflare Access

The LaserAI Private Admin Portal (`laserai-admin`) already enforces application-level security (allowlisted admin emails, scrypt password hashing, RFC 6238 TOTP MFA, HttpOnly/Secure/SameSite=Strict cookies, CSRF tokens, login lockout, and audit logs).

As an **extra defense-in-depth layer**, place the Private Admin Portal behind **Cloudflare Access** (Zero Trust identity-aware proxy) on a custom admin subdomain (e.g., `admin.yourdomain.com`).

## Setup Steps

1. **Attach a Custom Subdomain on Render**
   - In Render Dashboard -> `laserai-admin` -> **Settings** -> **Custom Domains**, add `admin.yourdomain.com`.
   - In Cloudflare DNS, add a **Proxied (Orange Cloud)** `CNAME` record pointing `admin` to your `laserai-admin.onrender.com` hostname.

2. **Create a Cloudflare Access Application**
   - Open Cloudflare Zero Trust -> **Access** -> **Applications** -> **Add an application** -> **Self-hosted**.
   - Set Application domain to `admin.yourdomain.com`.
   - Set Session Duration (recommended: `12 hours`).

3. **Configure an Explicit Allow Policy**
   - Policy Action: **Allow**.
   - Include Rule: **Emails** -> list only the exact owner/admin email addresses (matching `ADMIN_ALLOWLIST_EMAILS`).
   - Require identity provider MFA (Google Workspace, GitHub, or One-Time PIN).

4. **Verify**
   - Visit `https://admin.yourdomain.com` in a private browser window.
   - Confirm Cloudflare Access prompts for identity verification **before** the LaserAI Admin sign-in page is reachable.
   - Confirm application-level email + password + TOTP MFA is still required after passing Cloudflare Access.
