"""Secure payment order creation, signature verification, idempotent webhook processing, and refunds."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from backend.app.config import get_settings
from backend.app.database import DatabaseManager
from backend.app.observability import record_event
from backend.app.payments.razorpay_client import RazorpayError, get_razorpay_client
from backend.app.payments.stripe_client import StripeError, get_stripe_client
from backend.app.services.pricing_service import format_currency, resolve_server_plan_price
from backend.app.services.settings_service import get_bool_setting
from backend.app.services.wallet_service import apply_wallet_delta_in_tx


class PaymentValidationError(Exception):
    """Raised on invalid plan, disabled gateway, ownership mismatch, or invalid signature."""


def create_razorpay_order_for_guest(
    db_manager: DatabaseManager,
    *,
    guest_session_id: str,
    plan_code: str,
    country_code: str,
) -> Dict[str, Any]:
    """Create a Razorpay order strictly using server-configured pricing."""
    settings = get_settings()
    with db_manager.connection() as db:
        if not get_bool_setting(db, "razorpay_enabled", settings.razorpay_enabled):
            raise PaymentValidationError("Razorpay payments are currently disabled.")

    price = resolve_server_plan_price(db_manager, plan_code, country_code, gateway="razorpay")
    if not price:
        raise PaymentValidationError("Selected plan is not available for Razorpay in this region.")

    order_id = f"ord_{uuid.uuid4().hex[:20]}"
    rz_client = get_razorpay_client()
    rz_order = rz_client.create_order(
        amount_minor=int(price["amount_minor"]),
        currency=price["currency"],
        receipt=order_id,
        notes={
            "laserai_order_id": order_id,
            "plan_code": price["code"],
            "credits": str(price["credits"]),
        },
    )
    provider_order_id = rz_order.get("id")
    if not provider_order_id:
        raise RazorpayError("Razorpay did not return an order ID.")

    now = datetime.now(timezone.utc).isoformat()
    with db_manager.transaction() as db:
        db.execute(
            """
            INSERT INTO payment_orders
            (id, guest_session_id, plan_id, country_code, currency, amount_minor, credits_to_grant,
             gateway, provider_order_id, status, credits_allocated, metadata_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'razorpay', ?, 'created', 0, ?, ?, ?)
            """,
            (
                order_id,
                guest_session_id,
                price["plan_id"],
                price["country_code"],
                price["currency"],
                int(price["amount_minor"]),
                int(price["credits"]),
                provider_order_id,
                json.dumps({"plan_code": price["code"], "plan_name": price["name"]}),
                now,
                now,
            ),
        )

    return {
        "order_id": order_id,
        "provider_order_id": provider_order_id,
        "gateway": "razorpay",
        "razorpay_key_id": settings.razorpay_key_id,
        "amount_minor": int(price["amount_minor"]),
        "currency": price["currency"],
        "formatted_price": format_currency(int(price["amount_minor"]), price["currency"]),
        "credits": int(price["credits"]),
        "plan_name": price["name"],
    }


def verify_razorpay_checkout_payment(
    db_manager: DatabaseManager,
    *,
    guest_session_id: str,
    razorpay_order_id: str,
    razorpay_payment_id: str,
    razorpay_signature: str,
) -> Dict[str, Any]:
    """Verify Razorpay Checkout HMAC signature and allocate credits idempotently."""
    rz_client = get_razorpay_client()
    if not rz_client.verify_checkout_signature(
        razorpay_order_id, razorpay_payment_id, razorpay_signature
    ):
        record_event(layer="payment", component="razorpay", action="verify.invalid_signature", status="error", details={"order_id": razorpay_order_id})
        raise PaymentValidationError("Invalid Razorpay payment signature.")

    return _finalize_captured_payment(
        db_manager,
        gateway="razorpay",
        provider_order_id=razorpay_order_id,
        provider_payment_id=razorpay_payment_id,
        expected_guest_session_id=guest_session_id,
    )


def process_razorpay_webhook(
    db_manager: DatabaseManager,
    *,
    raw_body: bytes,
    signature_header: str,
    event_id_header: Optional[str] = None,
) -> Dict[str, Any]:
    """Verify raw-body Razorpay webhook signature and process payment/refund events idempotently."""
    rz_client = get_razorpay_client()
    sig_valid = rz_client.verify_webhook_signature(raw_body, signature_header)

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception as exc:
        raise PaymentValidationError("Malformed webhook JSON payload.") from exc

    event_type = str(payload.get("event") or "unknown")
    provider_event_id = (
        (event_id_header or "").strip()
        or str(payload.get("id") or "")
        or f"rz_evt_{uuid.uuid4().hex[:16]}"
    )

    if not sig_valid:
        _record_webhook_event(
            db_manager,
            gateway="razorpay",
            provider_event_id=f"invalid_{uuid.uuid4().hex[:16]}",
            event_type=event_type,
            signature_valid=False,
            processing_status="failed",
            safe_summary="Webhook signature verification failed.",
        )
        raise PaymentValidationError("Invalid Razorpay webhook signature.")

    # Check duplicate webhook delivery
    with db_manager.transaction() as db:
        existing = db.fetchone(
            "SELECT id, processing_status FROM payment_webhook_events WHERE provider_event_id = ?",
            (provider_event_id,),
        )
        if existing:
            return {"status": "ignored_duplicate", "event_id": provider_event_id}

        now = datetime.now(timezone.utc).isoformat()
        db.execute(
            """
            INSERT INTO payment_webhook_events
            (id, gateway, provider_event_id, event_type, signature_valid, processing_status, safe_summary, created_at)
            VALUES (?, 'razorpay', ?, ?, 1, 'received', ?, ?)
            """,
            (f"whk_{uuid.uuid4().hex[:20]}", provider_event_id, event_type, f"Received {event_type}", now),
        )

    payment_entity = (payload.get("payload") or {}).get("payment", {}).get("entity") or {}
    refund_entity = (payload.get("payload") or {}).get("refund", {}).get("entity") or {}

    try:
        if event_type in {"payment.captured", "order.paid"}:
            provider_order_id = str(payment_entity.get("order_id") or "")
            provider_payment_id = str(payment_entity.get("id") or "")
            if not provider_order_id or not provider_payment_id:
                raise PaymentValidationError("Webhook missing order_id or payment_id.")
            result = _finalize_captured_payment(
                db_manager,
                gateway="razorpay",
                provider_order_id=provider_order_id,
                provider_payment_id=provider_payment_id,
                expected_guest_session_id=None,
            )
            summary = f"Captured order {provider_order_id}, credits_allocated={result.get('credits_added', 0)}"
        elif event_type == "payment.failed":
            provider_order_id = str(payment_entity.get("order_id") or "")
            provider_payment_id = str(payment_entity.get("id") or "")
            err_desc = str(payment_entity.get("error_description") or "Payment failed")[:200]
            _mark_payment_failed(db_manager, "razorpay", provider_order_id, provider_payment_id, err_desc)
            summary = f"Marked order {provider_order_id} failed"
        elif event_type in {"refund.processed", "refund.created"}:
            provider_payment_id = str(refund_entity.get("payment_id") or payment_entity.get("id") or "")
            refund_id = str(refund_entity.get("id") or provider_event_id)
            _process_refund_reversal(db_manager, provider_payment_id=provider_payment_id, refund_id=refund_id)
            summary = f"Processed refund reversal for payment {provider_payment_id}"
        else:
            summary = f"Unhandled event type {event_type} recorded safely"

        with db_manager.transaction() as db:
            db.execute(
                """
                UPDATE payment_webhook_events
                SET processing_status = 'processed', safe_summary = ?, processed_at = ?
                WHERE provider_event_id = ?
                """,
                (summary, datetime.now(timezone.utc).isoformat(), provider_event_id),
            )
        return {"status": "processed", "event_id": provider_event_id, "summary": summary}
    except Exception as exc:
        with db_manager.transaction() as db:
            db.execute(
                """
                UPDATE payment_webhook_events
                SET processing_status = 'failed', safe_summary = ?, processed_at = ?
                WHERE provider_event_id = ?
                """,
                (str(exc)[:250], datetime.now(timezone.utc).isoformat(), provider_event_id),
            )
        raise


def create_stripe_checkout_for_guest(
    db_manager: DatabaseManager,
    *,
    guest_session_id: str,
    plan_code: str,
    country_code: str,
) -> Dict[str, Any]:
    """Optional Stripe Checkout Session creation (only when STRIPE_ENABLED=true and configured)."""
    settings = get_settings()
    with db_manager.connection() as db:
        if not get_bool_setting(db, "stripe_enabled", settings.stripe_enabled) or not settings.is_stripe_configured:
            raise PaymentValidationError("Stripe is not enabled or configured.")

    price = resolve_server_plan_price(db_manager, plan_code, country_code, gateway="stripe")
    if not price:
        raise PaymentValidationError("Selected plan is not enabled for Stripe in this country.")

    order_id = f"ord_{uuid.uuid4().hex[:20]}"
    stripe_client = get_stripe_client()
    session = stripe_client.create_checkout_session(
        amount_minor=int(price["amount_minor"]),
        currency=price["currency"],
        product_name=f"LaserAI — {price['name']} ({price['credits']:,} credits)",
        success_url=f"{settings.public_app_url.rstrip('/')}/?payment=success",
        cancel_url=f"{settings.public_app_url.rstrip('/')}/?payment=cancelled",
        metadata={"laserai_order_id": order_id, "plan_code": price["code"]},
    )
    provider_order_id = session.get("id")
    if not provider_order_id:
        raise StripeError("Stripe did not return a Checkout Session ID.")

    now = datetime.now(timezone.utc).isoformat()
    with db_manager.transaction() as db:
        db.execute(
            """
            INSERT INTO payment_orders
            (id, guest_session_id, plan_id, country_code, currency, amount_minor, credits_to_grant,
             gateway, provider_order_id, status, credits_allocated, metadata_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'stripe', ?, 'pending', 0, ?, ?, ?)
            """,
            (
                order_id,
                guest_session_id,
                price["plan_id"],
                price["country_code"],
                price["currency"],
                int(price["amount_minor"]),
                int(price["credits"]),
                provider_order_id,
                json.dumps({"plan_code": price["code"], "plan_name": price["name"]}),
                now,
                now,
            ),
        )

    return {
        "order_id": order_id,
        "provider_order_id": provider_order_id,
        "checkout_url": session.get("url"),
        "gateway": "stripe",
        "amount_minor": int(price["amount_minor"]),
        "currency": price["currency"],
        "credits": int(price["credits"]),
    }


def process_stripe_webhook(
    db_manager: DatabaseManager, *, raw_body: bytes, signature_header: str
) -> Dict[str, Any]:
    settings = get_settings()
    if not settings.stripe_enabled:
        raise PaymentValidationError("Stripe is disabled.")

    stripe_client = get_stripe_client()
    if not stripe_client.verify_webhook_signature(raw_body, signature_header):
        raise PaymentValidationError("Invalid Stripe webhook signature.")

    payload = json.loads(raw_body.decode("utf-8"))
    event_id = str(payload.get("id") or f"st_evt_{uuid.uuid4().hex[:16]}")
    event_type = str(payload.get("type") or "unknown")

    with db_manager.transaction() as db:
        if db.fetchone("SELECT id FROM payment_webhook_events WHERE provider_event_id = ?", (event_id,)):
            return {"status": "ignored_duplicate", "event_id": event_id}
        db.execute(
            """
            INSERT INTO payment_webhook_events
            (id, gateway, provider_event_id, event_type, signature_valid, processing_status, safe_summary, created_at)
            VALUES (?, 'stripe', ?, ?, 1, 'received', ?, ?)
            """,
            (f"whk_{uuid.uuid4().hex[:20]}", event_id, event_type, f"Received {event_type}", datetime.now(timezone.utc).isoformat()),
        )

    obj = (payload.get("data") or {}).get("object") or {}
    if event_type == "checkout.session.completed":
        provider_order_id = str(obj.get("id") or "")
        provider_payment_id = str(obj.get("payment_intent") or obj.get("id") or "")
        _finalize_captured_payment(
            db_manager,
            gateway="stripe",
            provider_order_id=provider_order_id,
            provider_payment_id=provider_payment_id,
            expected_guest_session_id=None,
        )

    with db_manager.transaction() as db:
        db.execute(
            "UPDATE payment_webhook_events SET processing_status = 'processed', processed_at = ? WHERE provider_event_id = ?",
            (datetime.now(timezone.utc).isoformat(), event_id),
        )
    return {"status": "processed", "event_id": event_id}


def _finalize_captured_payment(
    db_manager: DatabaseManager,
    *,
    gateway: str,
    provider_order_id: str,
    provider_payment_id: str,
    expected_guest_session_id: Optional[str],
) -> Dict[str, Any]:
    """Atomically record payment transaction and allocate credits exactly once per order."""
    with db_manager.transaction() as db:
        order = db.fetchone(
            f"SELECT * FROM payment_orders WHERE provider_order_id = ? AND gateway = ?{db.for_update_clause()}",
            (provider_order_id, gateway),
        )
        if not order:
            raise PaymentValidationError("Payment order not found.")
        if expected_guest_session_id and order["guest_session_id"] != expected_guest_session_id:
            raise PaymentValidationError("Payment order does not belong to this session.")

        now = datetime.now(timezone.utc).isoformat()
        if order["credits_allocated"]:
            wallet = db.fetchone(
                "SELECT balance FROM credit_wallets WHERE guest_session_id = ?",
                (order["guest_session_id"],),
            )
            return {
                "status": "captured",
                "already_processed": True,
                "credits_added": 0,
                "credit_balance": int(wallet["balance"]),
                "order_id": order["id"],
            }

        # Prevent same provider_payment_id from crediting twice across orders
        existing_tx = db.fetchone(
            "SELECT * FROM payment_transactions WHERE provider_payment_id = ?",
            (provider_payment_id,),
        )
        if existing_tx and existing_tx["status"] == "captured":
            wallet = db.fetchone(
                "SELECT balance FROM credit_wallets WHERE guest_session_id = ?",
                (order["guest_session_id"],),
            )
            return {
                "status": "captured",
                "already_processed": True,
                "credits_added": 0,
                "credit_balance": int(wallet["balance"]),
                "order_id": order["id"],
            }

        credits_to_grant = int(order["credits_to_grant"])
        wallet_res = apply_wallet_delta_in_tx(
            db,
            guest_session_id=order["guest_session_id"],
            delta=credits_to_grant,
            entry_type="purchase",
            idempotency_key=f"payment:{gateway}:{order['id']}",
            reference_type="payment_order",
            reference_id=order["id"],
            reason=f"Verified {gateway} payment ({provider_payment_id})",
        )

        db.execute(
            "UPDATE payment_orders SET status = 'captured', credits_allocated = 1, updated_at = ? WHERE id = ?",
            (now, order["id"]),
        )
        tx_id = f"tx_{uuid.uuid4().hex[:20]}"
        db.execute(
            """
            INSERT INTO payment_transactions
            (id, order_id, guest_session_id, gateway, provider_order_id, provider_payment_id,
             amount_minor, currency, credits_allocated, status, safe_error_message, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'captured', NULL, ?, ?)
            """,
            (
                tx_id,
                order["id"],
                order["guest_session_id"],
                gateway,
                provider_order_id,
                provider_payment_id,
                int(order["amount_minor"]),
                order["currency"],
                credits_to_grant,
                now,
                now,
            ),
        )
        record_event(layer="payment", component=gateway, action="payment.captured", status="ok", details={"order_id": order["id"], "credits_added": credits_to_grant, "currency": order["currency"]})
        return {
            "status": "captured",
            "already_processed": False,
            "credits_added": credits_to_grant,
            "credit_balance": int(wallet_res["wallet"]["balance"]),
            "order_id": order["id"],
            "transaction_id": tx_id,
        }


def _mark_payment_failed(
    db_manager: DatabaseManager,
    gateway: str,
    provider_order_id: str,
    provider_payment_id: str,
    error_message: str,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with db_manager.transaction() as db:
        order = db.fetchone(
            "SELECT * FROM payment_orders WHERE provider_order_id = ? AND gateway = ?",
            (provider_order_id, gateway),
        )
        if not order or order["status"] == "captured":
            return
        db.execute(
            "UPDATE payment_orders SET status = 'failed', updated_at = ? WHERE id = ?",
            (now, order["id"]),
        )
        existing_tx = db.fetchone(
            "SELECT id FROM payment_transactions WHERE provider_payment_id = ?",
            (provider_payment_id,),
        )
        if not existing_tx:
            db.execute(
                """
                INSERT INTO payment_transactions
                (id, order_id, guest_session_id, gateway, provider_order_id, provider_payment_id,
                 amount_minor, currency, credits_allocated, status, safe_error_message, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 'failed', ?, ?, ?)
                """,
                (
                    f"tx_{uuid.uuid4().hex[:20]}",
                    order["id"],
                    order["guest_session_id"],
                    gateway,
                    provider_order_id,
                    provider_payment_id or f"fail_{uuid.uuid4().hex[:12]}",
                    int(order["amount_minor"]),
                    order["currency"],
                    error_message,
                    now,
                    now,
                ),
            )


def _process_refund_reversal(
    db_manager: DatabaseManager, *, provider_payment_id: str, refund_id: str
) -> Dict[str, Any]:
    """Documented refund policy: mark order/tx refunded without deleting history, and reverse remaining unused credits (floored at 0)."""
    now = datetime.now(timezone.utc).isoformat()
    with db_manager.transaction() as db:
        tx = db.fetchone(
            f"SELECT * FROM payment_transactions WHERE provider_payment_id = ?{db.for_update_clause()}",
            (provider_payment_id,),
        )
        if not tx:
            raise PaymentValidationError("Original payment transaction not found for refund.")

        credits_to_reverse = int(tx["credits_allocated"])
        wallet_res = apply_wallet_delta_in_tx(
            db,
            guest_session_id=tx["guest_session_id"],
            delta=-credits_to_reverse,
            entry_type="refund_reversal",
            idempotency_key=f"refund:{refund_id}:{provider_payment_id}",
            reference_type="payment_transaction",
            reference_id=tx["id"],
            reason=f"Refund {refund_id} credit reversal (unused credits floored at 0)",
            allow_floor_zero=True,
        )
        db.execute(
            "UPDATE payment_transactions SET status = 'refunded', updated_at = ? WHERE id = ?",
            (now, tx["id"]),
        )
        db.execute(
            "UPDATE payment_orders SET status = 'refunded', updated_at = ? WHERE id = ?",
            (now, tx["order_id"]),
        )
        db.execute(
            """
            INSERT INTO audit_logs
            (id, actor_type, actor_id, actor_email, action, target_type, target_id, reason, details_json, created_at)
            VALUES (?, 'system', 'webhook', NULL, 'payment.refund_reversed', 'payment_transaction', ?, ?, ?, ?)
            """,
            (
                f"aud_{uuid.uuid4().hex[:20]}",
                tx["id"],
                f"Refund {refund_id} processed",
                json.dumps(
                    {
                        "provider_payment_id": provider_payment_id,
                        "refund_id": refund_id,
                        "credits_reversed": abs(int(wallet_res["ledger_entry"]["delta"])),
                        "balance_after": int(wallet_res["wallet"]["balance"]),
                    }
                ),
                now,
            ),
        )
        return wallet_res


def get_guest_transactions(db_manager: DatabaseManager, guest_session_id: str) -> List[Dict[str, Any]]:
    with db_manager.connection() as db:
        rows = db.fetchall(
            """
            SELECT id, gateway, provider_order_id, provider_payment_id, amount_minor, currency,
                   credits_allocated, status, created_at
            FROM payment_transactions
            WHERE guest_session_id = ?
            ORDER BY created_at DESC
            LIMIT 50
            """,
            (guest_session_id,),
        )
        for r in rows:
            r["formatted_amount"] = format_currency(int(r["amount_minor"]), r["currency"])
        return rows


def _record_webhook_event(
    db_manager: DatabaseManager,
    *,
    gateway: str,
    provider_event_id: str,
    event_type: str,
    signature_valid: bool,
    processing_status: str,
    safe_summary: str,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with db_manager.transaction() as db:
        db.execute(
            """
            INSERT INTO payment_webhook_events
            (id, gateway, provider_event_id, event_type, signature_valid, processing_status, safe_summary, created_at, processed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"whk_{uuid.uuid4().hex[:20]}",
                gateway,
                provider_event_id,
                event_type,
                1 if signature_valid else 0,
                processing_status,
                safe_summary,
                now,
                now,
            ),
        )
