"""Shared test helpers, mocks, and isolated database setup for LaserAI test suite."""

from __future__ import annotations

import hashlib
import hmac
import os
import tempfile
import uuid
from typing import Any, Dict, List, Optional

from fastapi.testclient import TestClient

from apps.admin_portal.main import create_admin_app
from apps.public_app.main import create_public_app
from backend.app.config import reset_settings_cache
from backend.app.payments.razorpay_client import RazorpayClient, set_razorpay_client
from backend.app.providers.base import AIProvider, ProviderError, ProviderResult
from backend.app.providers.ergo import detect_identity_language_hint, set_ergo_provider
from backend.app.security.middleware import rate_limiter


class MockErgoProvider(AIProvider):
    """Deterministic mock Ergo provider for automated tests (never calls live APIs)."""

    def __init__(self, should_fail: bool = False):
        self.should_fail = should_fail
        self.call_count = 0

    @property
    def model_id(self) -> str:
        return "ergo"

    @property
    def supports_streaming(self) -> bool:
        return False

    def generate(
        self,
        messages: List[Dict[str, str]],
        disclosure_policy: str = "product_only",
    ) -> ProviderResult:
        self.call_count += 1
        if self.should_fail:
            raise ProviderError("Simulated upstream failure", code="upstream_5xx", status_code=502)

        last_user = messages[-1]["content"] if messages else ""
        lang = detect_identity_language_hint(last_user)
        if lang == "hi":
            reply = "मैं Ergo हूँ, LaserAI पर उपलब्ध AI मॉडल।"
        elif lang == "en":
            reply = "I'm Ergo, the AI model available on LaserAI."
        else:
            reply = f"Ergo response #{self.call_count}: {last_user[:80]}"

        return ProviderResult(
            content=reply,
            model_id="ergo",
            provider_model_name="ergo-test-model",
            prompt_tokens=20,
            completion_tokens=30,
            total_tokens=50,
            latency_ms=42,
            estimated_cost_usd=0.000055,
        )


class MockRazorpayClient(RazorpayClient):
    """Mocks only Razorpay order creation HTTP call; uses REAL HMAC-SHA256 verification."""

    def create_order(
        self,
        amount_minor: int,
        currency: str,
        receipt: str,
        notes: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        return {
            "id": f"order_mock_{uuid.uuid4().hex[:12]}",
            "amount": int(amount_minor),
            "currency": currency.upper(),
            "receipt": receipt,
            "status": "created",
        }


def sign_razorpay_checkout(order_id: str, payment_id: str, key_secret: str) -> str:
    msg = f"{order_id}|{payment_id}".encode("utf-8")
    return hmac.new(key_secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def sign_razorpay_webhook(raw_body: bytes, webhook_secret: str) -> str:
    return hmac.new(webhook_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


class IsolatedTestEnv:
    """Context manager setting up isolated temp SQLite DB, env vars, and mocks."""

    def __init__(self, extra_env: Optional[Dict[str, str]] = None):
        self.extra_env = extra_env or {}
        self.tmpdir = None
        self.saved_env: Dict[str, Optional[str]] = {}
        self.mock_ergo = MockErgoProvider()
        self.mock_rzp = MockRazorpayClient()

    def __enter__(self) -> "IsolatedTestEnv":
        self.tmpdir = tempfile.TemporaryDirectory()
        db_path = os.path.join(self.tmpdir.name, "test_laserai.db")
        defaults = {
            "APP_ENV": "test",
            "DB_BACKEND": "sqlite",
            "SUPABASE_URL": "",
            "SUPABASE_SERVICE_ROLE_KEY": "",
            "DATABASE_URL": f"sqlite:///{db_path}",
            "SECRET_KEY": "test_public_secret_key_for_unit_and_integration_tests_12345",
            "ADMIN_SECRET_KEY": "test_admin_secret_key_different_from_public_tests_67890",
            "PUBLIC_APP_URL": "http://localhost:8000",
            "ADMIN_APP_URL": "http://localhost:8001",
            "RAZORPAY_ENABLED": "true",
            "RAZORPAY_KEY_ID": "rzp_test_mock_key_id",
            "RAZORPAY_KEY_SECRET": "rzp_test_mock_key_secret_987654321",
            "RAZORPAY_WEBHOOK_SECRET": "rzp_test_mock_webhook_secret_123456",
            "STRIPE_ENABLED": "false",
            "ADMIN_ALLOWLIST_EMAILS": "owner@laserai.test,support@laserai.test",
            "ADMIN_MFA_REQUIRED": "true",
            "ADMIN_MAX_LOGIN_ATTEMPTS": "3",
            "ADMIN_LOCKOUT_MINUTES": "15",
            "ERGO_API_KEY": "test_super_secret_ergo_api_key_do_not_leak",
            "ERGO_API_BASE_URL": "https://mock-ergo.invalid/v1",
            "ERGO_MODEL_NAME": "ergo-mock-v1",
            "RATE_LIMIT_CHAT_PER_MINUTE": "100",
            "RATE_LIMIT_PAYMENT_PER_MINUTE": "50",
            "RATE_LIMIT_ADMIN_LOGIN_PER_MINUTE": "50",
        }
        defaults.update(self.extra_env)
        for k, v in defaults.items():
            self.saved_env[k] = os.environ.get(k)
            os.environ[k] = v

        reset_settings_cache()
        rate_limiter.reset()
        set_ergo_provider(self.mock_ergo)
        set_razorpay_client(self.mock_rzp)

        self.public_app = create_public_app()
        self.admin_app = create_admin_app()
        self.public_client = TestClient(self.public_app)
        self.admin_client = TestClient(self.admin_app)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        set_ergo_provider(None)
        set_razorpay_client(None)
        rate_limiter.reset()
        for k, old in self.saved_env.items():
            if old is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = old
        reset_settings_cache()
        if self.tmpdir:
            self.tmpdir.cleanup()
