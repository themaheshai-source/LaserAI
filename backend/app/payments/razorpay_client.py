"""Official Razorpay REST API integration and HMAC-SHA256 signature verification."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any, Dict, Optional

import httpx

from backend.app.config import Settings, get_settings


class RazorpayError(Exception):
    """Structured Razorpay gateway error."""


class RazorpayClient:
    """Server-side Razorpay client using official REST Orders API and HMAC-SHA256 verification."""

    API_BASE = "https://api.razorpay.com/v1"

    def __init__(self, settings: Optional[Settings] = None):
        self._settings = settings

    @property
    def settings(self) -> Settings:
        return self._settings or get_settings()

    def create_order(
        self,
        amount_minor: int,
        currency: str,
        receipt: str,
        notes: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        s = self.settings
        if not s.is_razorpay_configured:
            raise RazorpayError(
                "Razorpay is not configured. Set RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET."
            )
        payload: Dict[str, Any] = {
            "amount": int(amount_minor),
            "currency": currency.upper(),
            "receipt": receipt[:40],
            "payment_capture": 1,
        }
        if notes:
            payload["notes"] = notes

        try:
            with httpx.Client(timeout=20.0) as client:
                resp = client.post(
                    f"{self.API_BASE}/orders",
                    auth=(s.razorpay_key_id, s.razorpay_key_secret),
                    json=payload,
                )
        except httpx.HTTPError as exc:
            raise RazorpayError("Unable to reach Razorpay API.") from exc

        if resp.status_code >= 400:
            raise RazorpayError(f"Razorpay order creation failed (HTTP {resp.status_code}).")
        return resp.json()

    def verify_checkout_signature(
        self, razorpay_order_id: str, razorpay_payment_id: str, razorpay_signature: str
    ) -> bool:
        """Verify Razorpay Checkout HMAC-SHA256 signature: HMAC(order_id + '|' + payment_id, key_secret)."""
        secret = self.settings.razorpay_key_secret
        if not secret or not razorpay_order_id or not razorpay_payment_id or not razorpay_signature:
            return False
        message = f"{razorpay_order_id}|{razorpay_payment_id}".encode("utf-8")
        expected = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, razorpay_signature.strip())

    def verify_webhook_signature(self, raw_body: bytes, signature_header: str) -> bool:
        """Verify Razorpay Webhook HMAC-SHA256 signature using the raw request body."""
        secret = self.settings.razorpay_webhook_secret
        if not secret or not signature_header:
            return False
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature_header.strip())


_razorpay_override: Optional[RazorpayClient] = None


def set_razorpay_client(client: Optional[RazorpayClient]) -> None:
    global _razorpay_override
    _razorpay_override = client


def get_razorpay_client() -> RazorpayClient:
    return _razorpay_override if _razorpay_override is not None else RazorpayClient()
