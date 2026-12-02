"""Integration tests for Credit Wallet & Payments (Acceptance Criteria 11-18)."""

from __future__ import annotations

import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor

from backend.app.database import get_db
from backend.app.services.chat_service import UpgradeRequiredError, send_chat_message
from backend.app.services.wallet_service import credit_wallet
from tests.conftest_helpers import (
    IsolatedTestEnv,
    sign_razorpay_checkout,
    sign_razorpay_webhook,
)


class TestPaymentsAndWallet(unittest.TestCase):
    def test_razorpay_order_verify_deduction_idempotency_and_refund(self):
        with IsolatedTestEnv() as env:
            c = env.public_client
            key_secret = os.environ["RAZORPAY_KEY_SECRET"]
            wh_secret = os.environ["RAZORPAY_WEBHOOK_SECRET"]

            # Exhaust 5 free messages first
            for i in range(5):
                self.assertEqual(c.post("/api/v1/chat", json={"message": f"Free {i}"}).status_code, 200)
            self.assertEqual(c.post("/api/v1/chat", json={"message": "Blocked"}).status_code, 402)

            # Criterion 17: Browser cannot override server pricing (extra fields ignored, server charges ₹199)
            ord_resp = c.post(
                "/api/v1/payments/razorpay/order",
                json={"plan_code": "starter_10k", "country_code": "IN", "amount_minor": 100, "currency": "USD"},
            )
            self.assertEqual(ord_resp.status_code, 200)
            order = ord_resp.json()
            self.assertEqual(order["amount_minor"], 19900)
            self.assertEqual(order["currency"], "INR")
            self.assertEqual(order["credits"], 10000)

            # Criterion 16: Forged signature rejected
            bad_ver = c.post(
                "/api/v1/payments/razorpay/verify",
                json={
                    "razorpay_order_id": order["provider_order_id"],
                    "razorpay_payment_id": "pay_mock_001",
                    "razorpay_signature": "forged_invalid_signature",
                },
            )
            self.assertEqual(bad_ver.status_code, 400)
            self.assertEqual(c.get("/api/v1/wallet").json()["balance"], 0)

            # Criterion 11: Verified ₹199 payment adds exactly 10,000 credits
            valid_sig = sign_razorpay_checkout(order["provider_order_id"], "pay_mock_001", key_secret)
            ok_ver = c.post(
                "/api/v1/payments/razorpay/verify",
                json={
                    "razorpay_order_id": order["provider_order_id"],
                    "razorpay_payment_id": "pay_mock_001",
                    "razorpay_signature": valid_sig,
                },
            )
            self.assertEqual(ok_ver.status_code, 200)
            self.assertEqual(ok_ver.json()["credits_added"], 10000)
            self.assertEqual(ok_ver.json()["credit_balance"], 10000)

            # Criterion 15: Duplicate verification + duplicate webhook do NOT double-credit
            dup_ver = c.post(
                "/api/v1/payments/razorpay/verify",
                json={
                    "razorpay_order_id": order["provider_order_id"],
                    "razorpay_payment_id": "pay_mock_001",
                    "razorpay_signature": valid_sig,
                },
            )
            self.assertEqual(dup_ver.status_code, 200)
            self.assertTrue(dup_ver.json()["already_processed"])
            self.assertEqual(c.get("/api/v1/wallet").json()["balance"], 10000)

            wh_body = json.dumps(
                {
                    "id": "evt_capture_001",
                    "event": "payment.captured",
                    "payload": {
                        "payment": {
                            "entity": {
                                "id": "pay_mock_001",
                                "order_id": order["provider_order_id"],
                            }
                        }
                    },
                }
            ).encode("utf-8")
            wh_sig = sign_razorpay_webhook(wh_body, wh_secret)
            wh_r1 = c.post(
                "/api/v1/payments/razorpay/webhook",
                content=wh_body,
                headers={"x-razorpay-signature": wh_sig, "x-razorpay-event-id": "evt_capture_001"},
            )
            self.assertEqual(wh_r1.status_code, 200)
            self.assertEqual(c.get("/api/v1/wallet").json()["balance"], 10000)

            # Duplicate webhook delivery ignored
            wh_r2 = c.post(
                "/api/v1/payments/razorpay/webhook",
                content=wh_body,
                headers={"x-razorpay-signature": wh_sig, "x-razorpay-event-id": "evt_capture_001"},
            )
            self.assertEqual(wh_r2.status_code, 200)
            self.assertEqual(wh_r2.json()["status"], "ignored_duplicate")

            # Criterion 12: Successful paid AI response consumes exactly 10 credits
            paid_chat = c.post("/api/v1/chat", json={"message": "Paid question 1"})
            self.assertEqual(paid_chat.status_code, 200)
            self.assertEqual(paid_chat.json()["credits_charged"], 10)
            self.assertEqual(paid_chat.json()["credit_balance"], 9990)

            # Criterion 13: Failed AI response consumes 0 credits
            env.mock_ergo.should_fail = True
            fail_paid = c.post("/api/v1/chat", json={"message": "Paid fail"})
            self.assertEqual(fail_paid.status_code, 502)
            self.assertEqual(c.get("/api/v1/wallet").json()["balance"], 9990)
            env.mock_ergo.should_fail = False

            # Criterion 18: Refund webhook reverses unused credits (floored at 0) and retains history
            refund_body = json.dumps(
                {
                    "id": "evt_refund_001",
                    "event": "refund.processed",
                    "payload": {
                        "refund": {"entity": {"id": "rfnd_001", "payment_id": "pay_mock_001"}}
                    },
                }
            ).encode("utf-8")
            ref_sig = sign_razorpay_webhook(refund_body, wh_secret)
            ref_resp = c.post(
                "/api/v1/payments/razorpay/webhook",
                content=refund_body,
                headers={"x-razorpay-signature": ref_sig, "x-razorpay-event-id": "evt_refund_001"},
            )
            self.assertEqual(ref_resp.status_code, 200)
            wallet_after = c.get("/api/v1/wallet").json()
            self.assertEqual(wallet_after["balance"], 0)
            self.assertEqual(wallet_after["transactions"][0]["status"], "refunded")
            entry_types = [e["entry_type"] for e in wallet_after["ledger"]]
            self.assertIn("refund_reversal", entry_types)

    def test_concurrent_requests_cannot_overdraw_wallet(self):
        """Criterion 14: Concurrent chat requests against a 20-credit wallet allow at most 2 responses and never go negative."""
        with IsolatedTestEnv() as env:
            c = env.public_client
            # Exhaust 5 free messages
            for i in range(5):
                self.assertEqual(c.post("/api/v1/chat", json={"message": f"Free {i}"}).status_code, 200)

            db = get_db()
            with db.connection() as conn:
                guest_id = conn.fetchone("SELECT id FROM guest_sessions LIMIT 1")["id"]

            # Give exactly 20 credits (enough for exactly 2 responses at 10 credits each)
            credit_wallet(
                db,
                guest_session_id=guest_id,
                amount=20,
                entry_type="purchase",
                idempotency_key="concurrency_seed_20",
                reason="Test seed",
            )

            def _attempt(idx: int) -> str:
                try:
                    send_chat_message(
                        db,
                        guest_session_id=guest_id,
                        user_message=f"Concurrent msg {idx}",
                        idempotency_key=f"conc_{idx}",
                    )
                    return "ok"
                except UpgradeRequiredError:
                    return "blocked"

            with ThreadPoolExecutor(max_workers=6) as pool:
                outcomes = list(pool.map(_attempt, range(6)))

            self.assertEqual(outcomes.count("ok"), 2)
            self.assertEqual(outcomes.count("blocked"), 4)
            with db.connection() as conn:
                bal = conn.fetchone("SELECT balance FROM credit_wallets WHERE guest_session_id = ?", (guest_id,))["balance"]
            self.assertEqual(bal, 0)


if __name__ == "__main__":
    unittest.main()
