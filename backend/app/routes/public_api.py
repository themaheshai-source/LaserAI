"""Public User App REST API routes (/api/v1/*) — contains ZERO admin endpoints."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from backend.app.config import get_settings
from backend.app.database import get_db
from backend.app.payments.razorpay_client import RazorpayError
from backend.app.payments.stripe_client import StripeError
from backend.app.providers.base import ProviderError
from backend.app.schemas.public import (
    ChatRequest,
    ConversationCreateRequest,
    ConversationRenameRequest,
    CountrySelectRequest,
    RazorpayOrderRequest,
    RazorpayVerifyRequest,
    StripeCheckoutRequest,
)
from backend.app.security.auth import get_or_create_guest, require_existing_guest
from backend.app.security.middleware import extract_client_ip, rate_limiter
from backend.app.services.chat_service import (
    ConversationNotFoundError,
    MaintenanceModeError,
    UpgradeRequiredError,
    create_conversation,
    delete_conversation,
    get_conversation_with_messages,
    list_conversations,
    rename_conversation,
    send_chat_message,
)
from backend.app.services.guest_service import update_guest_country
from backend.app.services.payment_service import (
    PaymentValidationError,
    create_razorpay_order_for_guest,
    create_stripe_checkout_for_guest,
    get_guest_transactions,
    process_razorpay_webhook,
    process_stripe_webhook,
    verify_razorpay_checkout_payment,
)
from backend.app.services.pricing_service import get_public_plans_for_country
from backend.app.services.settings_service import get_bool_setting, get_int_setting, get_platform_settings_map
from backend.app.services.wallet_service import get_ledger_for_guest, get_wallet_for_guest

router = APIRouter()


@router.get("/health")
def public_health() -> Dict[str, Any]:
    db_ok = get_db().health_check()
    settings = get_settings()
    return {
        "status": "ok" if db_ok else "degraded",
        "service": "laserai-public",
        "database": "connected" if db_ok else "error",
        "db_backend": get_db().dialect,
        "observability_enabled": settings.observability_enabled,
    }


@router.post("/api/v1/guest/session")
def init_guest_session(guest: Dict[str, Any] = Depends(get_or_create_guest)) -> Dict[str, Any]:
    return _build_guest_me_payload(guest)


@router.get("/api/v1/guest/me")
def get_guest_me(guest: Dict[str, Any] = Depends(get_or_create_guest)) -> Dict[str, Any]:
    return _build_guest_me_payload(guest)


@router.post("/api/v1/guest/country")
def select_guest_country(
    body: CountrySelectRequest,
    guest: Dict[str, Any] = Depends(get_or_create_guest),
) -> Dict[str, Any]:
    code = update_guest_country(get_db(), guest["id"], body.country_code)
    plans = get_public_plans_for_country(get_db(), code)
    return {"selected_country": code, "pricing": plans}


@router.get("/api/v1/conversations")
def api_list_conversations(guest: Dict[str, Any] = Depends(get_or_create_guest)) -> Dict[str, Any]:
    items = list_conversations(get_db(), guest["id"])
    return {"conversations": items}


@router.post("/api/v1/conversations", status_code=201)
def api_create_conversation(
    body: ConversationCreateRequest,
    guest: Dict[str, Any] = Depends(get_or_create_guest),
) -> Dict[str, Any]:
    conv = create_conversation(
        get_db(),
        guest["id"],
        title=body.title or "New Chat",
        model_id=body.model_id,
    )
    return {"conversation": conv}


@router.get("/api/v1/conversations/{conversation_id}")
def api_get_conversation(
    conversation_id: str,
    guest: Dict[str, Any] = Depends(require_existing_guest),
) -> Dict[str, Any]:
    try:
        conv = get_conversation_with_messages(get_db(), guest["id"], conversation_id)
        return {"conversation": conv}
    except ConversationNotFoundError:
        raise HTTPException(status_code=404, detail="Conversation not found.")


@router.patch("/api/v1/conversations/{conversation_id}")
def api_rename_conversation(
    conversation_id: str,
    body: ConversationRenameRequest,
    guest: Dict[str, Any] = Depends(require_existing_guest),
) -> Dict[str, Any]:
    try:
        conv = rename_conversation(get_db(), guest["id"], conversation_id, body.title)
        return {"conversation": conv}
    except ConversationNotFoundError:
        raise HTTPException(status_code=404, detail="Conversation not found.")


@router.delete("/api/v1/conversations/{conversation_id}")
def api_delete_conversation(
    conversation_id: str,
    guest: Dict[str, Any] = Depends(require_existing_guest),
) -> Dict[str, Any]:
    try:
        delete_conversation(get_db(), guest["id"], conversation_id)
        return {"deleted": True, "conversation_id": conversation_id}
    except ConversationNotFoundError:
        raise HTTPException(status_code=404, detail="Conversation not found.")


@router.post("/api/v1/chat")
def api_chat(
    body: ChatRequest,
    request: Request,
    guest: Dict[str, Any] = Depends(get_or_create_guest),
):
    settings = get_settings()
    ip = extract_client_ip(request, settings.trusted_proxy_list)
    if not rate_limiter.check(f"chat:{guest['id']}", settings.rate_limit_chat_per_minute, 60) or not rate_limiter.check(
        f"chat_ip:{ip}", settings.rate_limit_chat_per_minute * 2, 60
    ):
        raise HTTPException(status_code=429, detail="Too many chat requests. Please wait a moment.")

    try:
        result = send_chat_message(
            get_db(),
            guest_session_id=guest["id"],
            user_message=body.message,
            conversation_id=body.conversation_id,
            model_id=body.model_id,
            idempotency_key=body.idempotency_key,
            regenerate=body.regenerate,
        )
        return result
    except UpgradeRequiredError as exc:
        return JSONResponse(
            status_code=402,
            content={
                "error": "upgrade_required",
                "message": exc.user_message,
                "free_responses_limit": exc.free_limit,
                "free_responses_used": exc.free_used,
                "credit_balance": exc.balance,
                "credits_per_response": exc.cost_per_response,
            },
        )
    except MaintenanceModeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ConversationNotFoundError:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    except ProviderError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


@router.get("/api/v1/wallet")
def api_wallet(guest: Dict[str, Any] = Depends(get_or_create_guest)) -> Dict[str, Any]:
    db_manager = get_db()
    wallet = get_wallet_for_guest(db_manager, guest["id"])
    ledger = get_ledger_for_guest(db_manager, guest["id"], limit=30)
    transactions = get_guest_transactions(db_manager, guest["id"])
    with db_manager.connection() as db:
        free_limit = get_int_setting(db, "free_successful_responses", 5)
        credits_per_resp = get_int_setting(db, "credits_per_successful_response", 10)
    return {
        "balance": int(wallet["balance"]),
        "total_purchased": int(wallet["total_purchased"]),
        "total_consumed": int(wallet["total_consumed"]),
        "free_responses_limit": free_limit,
        "free_responses_used": int(guest["free_responses_used"]),
        "free_responses_remaining": max(0, free_limit - int(guest["free_responses_used"])),
        "credits_per_response": credits_per_resp,
        "ledger": ledger,
        "transactions": transactions,
    }


@router.get("/api/v1/plans")
def api_plans(
    country: str = "",
    guest: Dict[str, Any] = Depends(get_or_create_guest),
) -> Dict[str, Any]:
    effective = (country or guest.get("selected_country") or guest.get("detected_country") or "IN").upper()
    return get_public_plans_for_country(get_db(), effective)


@router.post("/api/v1/payments/razorpay/order")
def api_razorpay_order(
    body: RazorpayOrderRequest,
    request: Request,
    guest: Dict[str, Any] = Depends(get_or_create_guest),
) -> Dict[str, Any]:
    settings = get_settings()
    ip = extract_client_ip(request, settings.trusted_proxy_list)
    if not rate_limiter.check(f"pay:{guest['id']}:{ip}", settings.rate_limit_payment_per_minute, 60):
        raise HTTPException(status_code=429, detail="Too many payment attempts. Please wait a moment.")

    country = (body.country_code or guest.get("selected_country") or guest.get("detected_country") or "IN").upper()
    try:
        return create_razorpay_order_for_guest(
            get_db(),
            guest_session_id=guest["id"],
            plan_code=body.plan_code,
            country_code=country,
        )
    except PaymentValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RazorpayError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/api/v1/payments/razorpay/verify")
def api_razorpay_verify(
    body: RazorpayVerifyRequest,
    guest: Dict[str, Any] = Depends(require_existing_guest),
) -> Dict[str, Any]:
    try:
        return verify_razorpay_checkout_payment(
            get_db(),
            guest_session_id=guest["id"],
            razorpay_order_id=body.razorpay_order_id,
            razorpay_payment_id=body.razorpay_payment_id,
            razorpay_signature=body.razorpay_signature,
        )
    except PaymentValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/payments/razorpay/webhook")
async def api_razorpay_webhook(request: Request) -> Dict[str, Any]:
    raw_body = await request.body()
    sig = request.headers.get("x-razorpay-signature", "")
    evt_id = request.headers.get("x-razorpay-event-id", "")
    try:
        return process_razorpay_webhook(
            get_db(),
            raw_body=raw_body,
            signature_header=sig,
            event_id_header=evt_id,
        )
    except PaymentValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/v1/payments/stripe/checkout")
def api_stripe_checkout(
    body: StripeCheckoutRequest,
    request: Request,
    guest: Dict[str, Any] = Depends(get_or_create_guest),
) -> Dict[str, Any]:
    settings = get_settings()
    if not settings.stripe_enabled:
        raise HTTPException(status_code=404, detail="Stripe checkout is not enabled.")
    country = (body.country_code or guest.get("selected_country") or guest.get("detected_country") or "US").upper()
    try:
        return create_stripe_checkout_for_guest(
            get_db(),
            guest_session_id=guest["id"],
            plan_code=body.plan_code,
            country_code=country,
        )
    except PaymentValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except StripeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/api/v1/payments/stripe/webhook")
async def api_stripe_webhook(request: Request) -> Dict[str, Any]:
    settings = get_settings()
    if not settings.stripe_enabled:
        raise HTTPException(status_code=404, detail="Stripe webhook is not enabled.")
    raw_body = await request.body()
    sig = request.headers.get("stripe-signature", "")
    try:
        return process_stripe_webhook(get_db(), raw_body=raw_body, signature_header=sig)
    except PaymentValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))



@router.post("/api/v1/uploads")
def api_upload_policy_check(guest: Dict[str, Any] = Depends(get_or_create_guest)):
    """Enforce server-side upload policy: Free-Plan uploads MUST stay in browser local storage."""
    wallet = get_wallet_for_guest(get_db(), guest["id"])
    is_paid = int(wallet["total_purchased"] or 0) > 0 or int(wallet["balance"] or 0) > 0
    if not is_paid:
        return JSONResponse(
            status_code=403,
            content={
                "error": "free_plan_browser_storage_only",
                "plan_tier": "free",
                "upload_storage_mode": "browser_local",
                "message": "Free plan uploads are stored only in your browser local storage (IndexedDB), not on LaserAI servers.",
            },
        )
    return {
        "plan_tier": "paid",
        "upload_storage_mode": "server_eligible",
        "accepted": True,
    }


def _build_guest_me_payload(guest: Dict[str, Any]) -> Dict[str, Any]:
    db_manager = get_db()
    wallet = get_wallet_for_guest(db_manager, guest["id"])
    with db_manager.connection() as db:
        pset = get_platform_settings_map(db)
        models = db.fetchall(
            "SELECT id, display_name, is_default, supports_streaming FROM model_configurations WHERE is_enabled = 1 ORDER BY is_default DESC"
        )
    free_limit = int(pset.get("free_successful_responses", 5))
    credits_per_resp = int(pset.get("credits_per_successful_response", 10))
    free_used = int(guest["free_responses_used"])
    country = (guest.get("selected_country") or guest.get("detected_country") or "IN").upper()
    is_paid = int(wallet["total_purchased"] or 0) > 0 or int(wallet["balance"] or 0) > 0
    return {
        "session_active": True,
        "site_name": pset.get("site_name", "LaserAI"),
        "maintenance_mode": pset.get("maintenance_mode", "false").lower() == "true",
        "plan_tier": "paid" if is_paid else "free",
        "upload_storage_mode": "server_eligible" if is_paid else "browser_local",
        "free_plan_inactivity_delete_days": int(pset.get("free_plan_inactivity_delete_days", 10)),
        "free_responses_limit": free_limit,
        "free_responses_used": free_used,
        "free_responses_remaining": max(0, free_limit - free_used),
        "credit_balance": int(wallet["balance"]),
        "credits_per_response": credits_per_resp,
        "country_code": country,
        "models": models,
    }
