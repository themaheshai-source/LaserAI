"""Optional Stripe Checkout Sessions API client and webhook verifier (disabled by default)."""

from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any, Dict, Optional

import httpx

from backend.app.config import Settings, get_settings


class StripeError(Exception):
    """Structured Stripe gateway error."""


class StripeClient:
    """Server-side Stripe REST client, active only when STRIPE_ENABLED=true and keys configured."""

    API_BASE = "https://api.stripe.com/v1"

    def __init__(self, settings: Optional[Settings] = None):
        self._settings = settings

    @property
    def settings(self) -> Settings:
        return self._settings or get_settings()

    def create_checkout_session(
        self,
        amount_minor: int,
        currency: str,
        product_name: str,
        success_url: str,
        cancel_url: str,
        metadata: Dict[str, str],
    ) -> Dict[str, Any]:
        s = self.settings
        if not s.is_stripe_configured:
            raise StripeError("Stripe is not enabled or configured.")

        form_data = {
            "mode": "payment",
            "success_url": success_url,
            "cancel_url": cancel_url,
            "line_items[0][price_data][currency]": currency.lower(),
            "line_items[0][price_data][unit_amount]": str(int(amount_minor)),
            "line_items[0][price_data][product_data][name]": product_name,
            "line_items[0][quantity]": "1",
        }
        for k, v in metadata.items():
            form_data[f"metadata[{k}]"] = str(v)

        try:
            with httpx.Client(timeout=20.0) as client:
                resp = client.post(
                    f"{self.API_BASE}/checkout/sessions",
                    headers={"Authorization": f"Bearer {s.stripe_secret_key}"},
                    data=form_data,
                )
        except httpx.HTTPError as exc:
            raise StripeError("Unable to reach Stripe API.") from exc

        if resp.status_code >= 400:
            raise StripeError(f"Stripe Checkout Session creation failed (HTTP {resp.status_code}).")
        return resp.json()

    def verify_webhook_signature(
        self, raw_body: bytes, stripe_signature_header: str, tolerance_seconds: int = 300
    ) -> bool:
        """Verify Stripe-Signature header (t=...,v1=...) against raw request body."""
        secret = self.settings.stripe_webhook_secret
        if not secret or not stripe_signature_header:
            return False

        parts: Dict[str, list] = {}
        for item in stripe_signature_header.split(","):
            if "=" in item:
                k, v = item.strip().split("=", 1)
                parts.setdefault(k, []).append(v)

        timestamps = parts.get("t") or []
        v1_sigs = parts.get("v1") or []
        if not timestamps or not v1_sigs:
            return False

        try:
            ts = int(timestamps[0])
        except ValueError:
            return False

        if abs(int(time.time()) - ts) > tolerance_seconds:
            return False

        signed_payload = f"{ts}.".encode("utf-8") + raw_body
        expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
        return any(hmac.compare_digest(expected, sig) for sig in v1_sigs)


_stripe_override: Optional[StripeClient] = None


def set_stripe_client(client: Optional[StripeClient]) -> None:
    global _stripe_override
    _stripe_override = client


def get_stripe_client() -> StripeClient:
    return _stripe_override if _stripe_override is not None else StripeClient()
