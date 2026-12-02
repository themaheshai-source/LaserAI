"""Integration tests for Private Admin Portal (Acceptance Criteria 19-26)."""

from __future__ import annotations

import os
import unittest

from backend.app.database import get_db
from backend.app.security.crypto import generate_totp_code
from backend.app.services.admin_service import AdminAuthError, bootstrap_owner_admin
from tests.conftest_helpers import IsolatedTestEnv


class TestAdminPortalSecurity(unittest.TestCase):
    def test_admin_auth_mfa_csrf_audit_no_secrets_and_revocation(self):
        with IsolatedTestEnv() as env:
            db = get_db()

            # Criterion 22: Non-allowlisted email cannot bootstrap
            with self.assertRaises(AdminAuthError):
                bootstrap_owner_admin(
                    db,
                    email="intruder@evil.test",
                    password="StrongPassword123!",
                    enable_mfa=True,
                )

            # Bootstrap allowlisted owner with MFA
            boot = bootstrap_owner_admin(
                db,
                email="owner@laserai.test",
                password="OwnerStrongPassword!2026",
                enable_mfa=True,
            )
            totp_secret = boot["totp_secret"]

            # Repeated bootstrap blocked
            with self.assertRaises(AdminAuthError):
                bootstrap_owner_admin(
                    db,
                    email="owner@laserai.test",
                    password="OwnerStrongPassword!2026",
                    enable_mfa=True,
                )

            # Criterion 21: Unauthenticated admin requests rejected
            self.assertEqual(env.admin_client.get("/admin-api/v1/overview").status_code, 401)
            self.assertEqual(env.admin_client.get("/", follow_redirects=False).status_code, 302)

            # Criterion 23: Public guest session cookie rejected on Admin API
            guest_me = env.public_client.get("/api/v1/guest/me")
            guest_cookie = guest_me.cookies.get("laserai_guest_session")
            self.assertEqual(
                env.admin_client.get(
                    "/admin-api/v1/overview",
                    cookies={"laserai_guest_session": guest_cookie},
                ).status_code,
                401,
            )

            # Criterion 26: MFA required & wrong code rejected
            missing_mfa = env.admin_client.post(
                "/admin-api/v1/auth/login",
                json={"email": "owner@laserai.test", "password": "OwnerStrongPassword!2026"},
            )
            self.assertEqual(missing_mfa.status_code, 401)

            # Valid login with TOTP MFA succeeds
            code = generate_totp_code(totp_secret)
            login_resp = env.admin_client.post(
                "/admin-api/v1/auth/login",
                json={
                    "email": "owner@laserai.test",
                    "password": "OwnerStrongPassword!2026",
                    "totp_code": code,
                },
            )
            self.assertEqual(login_resp.status_code, 200)
            csrf = login_resp.json()["csrf_token"]

            # Criterion 25: Secrets are NEVER returned to the browser
            models_resp = env.admin_client.get("/admin-api/v1/models")
            self.assertEqual(models_resp.status_code, 200)
            body_text = models_resp.text
            self.assertNotIn(os.environ["ERGO_API_KEY"], body_text)
            self.assertNotIn(os.environ["RAZORPAY_KEY_SECRET"], body_text)
            self.assertTrue(models_resp.json()["env_configuration_status"]["ergo_api_key_configured"])

            # CSRF required for state-changing actions
            no_csrf = env.admin_client.patch(
                "/admin-api/v1/settings",
                json={"credits_per_successful_response": 12, "reason": "Testing CSRF"},
            )
            self.assertEqual(no_csrf.status_code, 403)

            # Criterion 24: Admin changes succeed with CSRF and are audited
            with_csrf = env.admin_client.patch(
                "/admin-api/v1/settings",
                headers={"X-CSRF-Token": csrf},
                json={"credits_per_successful_response": 12, "reason": "Adjust rate for test"},
            )
            self.assertEqual(with_csrf.status_code, 200)

            audit = env.admin_client.get("/admin-api/v1/audit").json()
            actions = [a["action"] for a in audit["audit_logs"]]
            self.assertIn("platform_settings.updated", actions)
            self.assertIn("admin.login_success", actions)

            # Criterion 26: Session revocation on logout invalidates cookie immediately
            saved_cookie = env.admin_client.cookies.get("laserai_admin_session")
            logout = env.admin_client.post("/admin-api/v1/auth/logout", headers={"X-CSRF-Token": csrf})
            self.assertEqual(logout.status_code, 200)
            self.assertEqual(
                env.admin_client.get(
                    "/admin-api/v1/overview",
                    cookies={"laserai_admin_session": saved_cookie},
                ).status_code,
                401,
            )

    def test_admin_login_lockout_after_failed_attempts(self):
        """Criterion 26: Repeated wrong passwords trigger account lockout (429)."""
        with IsolatedTestEnv() as env:
            bootstrap_owner_admin(
                get_db(),
                email="owner@laserai.test",
                password="OwnerStrongPassword!2026",
                enable_mfa=False,
            )
            for _ in range(3):
                r = env.admin_client.post(
                    "/admin-api/v1/auth/login",
                    json={"email": "owner@laserai.test", "password": "WrongPassword!"},
                )
                self.assertEqual(r.status_code, 401)

            locked = env.admin_client.post(
                "/admin-api/v1/auth/login",
                json={"email": "owner@laserai.test", "password": "OwnerStrongPassword!2026"},
            )
            self.assertEqual(locked.status_code, 429)


if __name__ == "__main__":
    unittest.main()
