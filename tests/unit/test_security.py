"""Unit tests for cryptography, TOTP MFA, log redaction, and production secret validation."""

from __future__ import annotations

import time
import unittest

from backend.app.config import Settings
from backend.app.logging_config import redact_value
from backend.app.security.crypto import (
    build_totp_provisioning_uri,
    generate_totp_code,
    generate_totp_secret,
    hash_password,
    sign_session_cookie,
    unsign_session_cookie,
    verify_password,
    verify_totp_code,
)


class TestSecurityPrimitives(unittest.TestCase):
    def test_scrypt_password_hash_and_verify(self):
        pw = "VeryStrongOwnerPass!2026"
        hashed = hash_password(pw)
        self.assertTrue(hashed.startswith("scrypt$"))
        self.assertNotIn(pw, hashed)
        self.assertTrue(verify_password(pw, hashed))
        self.assertFalse(verify_password("WrongPassword123!", hashed))

    def test_short_password_rejected(self):
        with self.assertRaises(ValueError):
            hash_password("short")

    def test_totp_mfa_generation_and_verification(self):
        secret = generate_totp_secret()
        now = time.time()
        code = generate_totp_code(secret, timestamp=now)
        self.assertEqual(len(code), 6)
        self.assertTrue(verify_totp_code(secret, code, timestamp=now))
        self.assertFalse(verify_totp_code(secret, "000000", timestamp=now + 1000))
        uri = build_totp_provisioning_uri(secret, "owner@example.com")
        self.assertIn("otpauth://totp/", uri)
        self.assertIn(secret, uri)

    def test_signed_cookie_tamper_rejected(self):
        secret = "a" * 40
        signed = sign_session_cookie("opaque_tok_123", secret, "salt-test")
        self.assertEqual(unsign_session_cookie(signed, secret, "salt-test", 3600), "opaque_tok_123")
        self.assertIsNone(unsign_session_cookie(signed + "tamper", secret, "salt-test", 3600))
        self.assertIsNone(unsign_session_cookie(signed, "b" * 40, "salt-test", 3600))

    def test_log_redaction(self):
        data = {
            "authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.abc.def",
            "api_key": "sk-live-secret-999",
            "safe": "hello",
            "nested": {"cookie": "laserai_admin_session=abc123"},
        }
        redacted = redact_value(data)
        self.assertEqual(redacted["authorization"], "[REDACTED]")
        self.assertEqual(redacted["api_key"], "[REDACTED]")
        self.assertEqual(redacted["nested"]["cookie"], "[REDACTED]")
        self.assertEqual(redacted["safe"], "hello")

    def test_production_rejects_weak_secrets_and_sqlite(self):
        weak_prod = Settings(
            app_env="production",
            secret_key="replace_with_a_long_random_secret",
            admin_secret_key="x" * 40,
            database_url="postgresql://u:p@host:5432/db",
            public_app_url="https://laserai.onrender.com",
            admin_app_url="https://laserai-admin.onrender.com",
            admin_allowlist_emails="owner@example.com",
        )
        with self.assertRaises(ValueError):
            weak_prod.validate_for_service("public")

        sqlite_prod = Settings(
            app_env="production",
            secret_key="k9m2p5q8r1t4v7w0x3y6z9a2b5c8d1e4f7g0h3j6",
            admin_secret_key="m1n4p7q0r3s6t9u2v5w8x1y4z7a0b3c6d9e2f5g8",
            database_url="sqlite:///./laserai.db",
            db_backend="sqlite",
            supabase_url="",
            supabase_service_role_key="",
            public_app_url="https://laserai.onrender.com",
            admin_app_url="https://laserai-admin.onrender.com",
            admin_allowlist_emails="owner@example.com",
        )
        with self.assertRaises(ValueError):
            sqlite_prod.validate_for_service("public")


if __name__ == "__main__":
    unittest.main()
