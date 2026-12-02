"""Private Admin Portal API routes (/admin-api/v1/*) — mounted ONLY on the separate Admin service."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse

from backend.app.config import get_settings
from backend.app.database import get_db
from backend.app.observability import get_observability
from backend.app.schemas.admin import (
    AdminCountryPricingRequest,
    AdminCreditAdjustRequest,
    AdminGuestBlockRequest,
    AdminLoginRequest,
    AdminModelUpdateRequest,
    AdminPlanUpdateRequest,
    AdminPlatformSettingsRequest,
)
from backend.app.security.auth import require_admin_csrf, require_admin_session, require_owner_csrf
from backend.app.security.middleware import extract_client_ip, rate_limiter
from backend.app.services.admin_service import (
    ADMIN_COOKIE_NAME,
    AdminAuthError,
    adjust_guest_credits_admin,
    admin_login,
    export_payments_csv,
    get_ai_status_admin,
    get_overview_analytics,
    list_guest_sessions_admin,
    list_payments_admin,
    revoke_admin_session,
    revoke_guest_session_admin,
    set_guest_blocked,
    write_audit_log,
)
from backend.app.services.retention_service import purge_inactive_free_plan_guests
from backend.app.services.settings_service import get_platform_settings_map, upsert_platform_settings
from backend.app.services.wallet_service import InsufficientCreditsError, WalletNotFoundError

router = APIRouter()


@router.get("/health")
def admin_health() -> Dict[str, Any]:
    db_ok = get_db().health_check()
    settings = get_settings()
    return {
        "status": "ok" if db_ok else "degraded",
        "service": "laserai-admin",
        "database": "connected" if db_ok else "error",
        "db_backend": get_db().dialect,
        "observability_enabled": settings.observability_enabled,
    }


@router.post("/admin-api/v1/auth/login")
def api_admin_login(body: AdminLoginRequest, request: Request, response: Response) -> Dict[str, Any]:
    settings = get_settings()
    ip = extract_client_ip(request, settings.trusted_proxy_list)
    if not rate_limiter.check(f"admin_login:{ip}", settings.rate_limit_admin_login_per_minute, 60):
        raise HTTPException(status_code=429, detail="Too many login attempts. Please wait before retrying.")

    try:
        session_info, signed_cookie = admin_login(
            get_db(),
            email=body.email,
            password=body.password,
            totp_code=body.totp_code,
            ip_address=ip,
            user_agent=request.headers.get("user-agent", ""),
        )
    except AdminAuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)

    response.set_cookie(
        key=ADMIN_COOKIE_NAME,
        value=signed_cookie,
        max_age=settings.admin_session_ttl_hours * 3600,
        httponly=True,
        secure=settings.is_production,
        samesite="strict",
        path="/",
    )
    return session_info


@router.post("/admin-api/v1/auth/logout")
def api_admin_logout(
    request: Request,
    response: Response,
    admin: Dict[str, Any] = Depends(require_admin_csrf),
) -> Dict[str, Any]:
    ip = extract_client_ip(request, get_settings().trusted_proxy_list)
    revoke_admin_session(get_db(), admin["session_id"], admin, ip_address=ip)
    response.delete_cookie(ADMIN_COOKIE_NAME, path="/")
    return {"logged_out": True}


@router.get("/admin-api/v1/auth/me")
def api_admin_me(admin: Dict[str, Any] = Depends(require_admin_session)) -> Dict[str, Any]:
    return {
        "email": admin["email"],
        "role": admin["role"],
        "mfa_enabled": bool(admin["mfa_enabled"]),
        "csrf_token": admin["csrf_token"],
        "expires_at": admin["expires_at"],
    }


@router.get("/admin-api/v1/overview")
def api_admin_overview(
    days: int = 30,
    admin: Dict[str, Any] = Depends(require_admin_session),
) -> Dict[str, Any]:
    clamped = max(1, min(365, days))
    return get_overview_analytics(get_db(), days=clamped)


@router.get("/admin-api/v1/guests")
def api_admin_guests(
    search: Optional[str] = None,
    limit: int = 100,
    admin: Dict[str, Any] = Depends(require_admin_session),
) -> Dict[str, Any]:
    items = list_guest_sessions_admin(get_db(), search=search, limit=max(1, min(500, limit)))
    return {"guests": items}


@router.post("/admin-api/v1/guests/{guest_session_id}/block")
def api_admin_block_guest(
    guest_session_id: str,
    body: AdminGuestBlockRequest,
    request: Request,
    admin: Dict[str, Any] = Depends(require_admin_csrf),
) -> Dict[str, Any]:
    ip = extract_client_ip(request, get_settings().trusted_proxy_list)
    try:
        res = set_guest_blocked(
            get_db(),
            guest_session_id=guest_session_id,
            blocked=body.blocked,
            reason=body.reason,
            actor=admin,
            ip_address=ip,
        )
        return {"guest": res}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/admin-api/v1/guests/{guest_session_id}/revoke")
def api_admin_revoke_guest(
    guest_session_id: str,
    request: Request,
    reason: str = "Administrative session revocation",
    admin: Dict[str, Any] = Depends(require_admin_csrf),
) -> Dict[str, Any]:
    ip = extract_client_ip(request, get_settings().trusted_proxy_list)
    try:
        return revoke_guest_session_admin(
            get_db(),
            guest_session_id=guest_session_id,
            reason=reason,
            actor=admin,
            ip_address=ip,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/admin-api/v1/payments")
def api_admin_payments(
    status: Optional[str] = None,
    gateway: Optional[str] = None,
    currency: Optional[str] = None,
    limit: int = 200,
    admin: Dict[str, Any] = Depends(require_admin_session),
) -> Dict[str, Any]:
    return list_payments_admin(
        get_db(), status=status, gateway=gateway, currency=currency, limit=max(1, min(500, limit))
    )


@router.get("/admin-api/v1/payments/export.csv")
def api_admin_payments_csv(
    request: Request,
    admin: Dict[str, Any] = Depends(require_admin_session),
):
    csv_text = export_payments_csv(get_db(), limit=500)
    with get_db().transaction() as db:
        write_audit_log(
            db,
            actor_type="admin",
            actor_id=admin["admin_id"],
            actor_email=admin["email"],
            action="payments.csv_exported",
            ip_address=extract_client_ip(request, get_settings().trusted_proxy_list),
        )
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=laserai-payments.csv"},
    )


@router.get("/admin-api/v1/credits/ledger")
def api_admin_credit_ledger(
    guest_session_id: Optional[str] = None,
    limit: int = 100,
    admin: Dict[str, Any] = Depends(require_admin_session),
) -> Dict[str, Any]:
    with get_db().connection() as db:
        if guest_session_id:
            rows = db.fetchall(
                """
                SELECT * FROM credit_ledger_entries
                WHERE guest_session_id = ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (guest_session_id, max(1, min(500, limit))),
            )
        else:
            rows = db.fetchall(
                "SELECT * FROM credit_ledger_entries ORDER BY created_at DESC LIMIT ?",
                (max(1, min(500, limit)),),
            )
    return {"entries": rows}


@router.post("/admin-api/v1/credits/adjust")
def api_admin_credit_adjust(
    body: AdminCreditAdjustRequest,
    request: Request,
    admin: Dict[str, Any] = Depends(require_admin_csrf),
) -> Dict[str, Any]:
    ip = extract_client_ip(request, get_settings().trusted_proxy_list)
    try:
        res = adjust_guest_credits_admin(
            get_db(),
            guest_session_id=body.guest_session_id,
            delta=body.delta,
            reason=body.reason,
            idempotency_key=body.idempotency_key,
            actor=admin,
            ip_address=ip,
        )
        return {
            "ledger_entry": res["ledger_entry"],
            "new_balance": int(res["wallet"]["balance"]),
            "idempotent_replay": res["idempotent_replay"],
        }
    except WalletNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except InsufficientCreditsError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/admin-api/v1/models")
def api_admin_models(admin: Dict[str, Any] = Depends(require_admin_session)) -> Dict[str, Any]:
    return get_ai_status_admin(get_db())


@router.patch("/admin-api/v1/models/{model_id}")
def api_admin_update_model(
    model_id: str,
    body: AdminModelUpdateRequest,
    request: Request,
    admin: Dict[str, Any] = Depends(require_owner_csrf),
) -> Dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    updates = {}
    if body.is_enabled is not None:
        updates["is_enabled"] = 1 if body.is_enabled else 0
    if body.supports_streaming is not None:
        updates["supports_streaming"] = 1 if body.supports_streaming else 0
    if body.disclosure_policy is not None:
        updates["disclosure_policy"] = body.disclosure_policy
    if body.estimated_input_cost_per_1k_usd is not None:
        updates["estimated_input_cost_per_1k_usd"] = body.estimated_input_cost_per_1k_usd
    if body.estimated_output_cost_per_1k_usd is not None:
        updates["estimated_output_cost_per_1k_usd"] = body.estimated_output_cost_per_1k_usd

    with get_db().transaction() as db:
        row = db.fetchone("SELECT * FROM model_configurations WHERE id = ?", (model_id,))
        if not row:
            raise HTTPException(status_code=404, detail="Model configuration not found.")
        if updates:
            set_clauses = ", ".join(f"{k} = ?" for k in updates.keys()) + ", updated_at = ?"
            db.execute(
                f"UPDATE model_configurations SET {set_clauses} WHERE id = ?",
                list(updates.values()) + [now, model_id],
            )
            write_audit_log(
                db,
                actor_type="admin",
                actor_id=admin["admin_id"],
                actor_email=admin["email"],
                action="model.updated",
                target_type="model_configuration",
                target_id=model_id,
                reason=body.reason,
                details=updates,
                ip_address=extract_client_ip(request, get_settings().trusted_proxy_list),
            )
        updated = db.fetchone("SELECT * FROM model_configurations WHERE id = ?", (model_id,))
    return {"model": updated}


@router.get("/admin-api/v1/plans")
def api_admin_plans(admin: Dict[str, Any] = Depends(require_admin_session)) -> Dict[str, Any]:
    with get_db().connection() as db:
        plans = db.fetchall("SELECT * FROM pricing_plans ORDER BY credits ASC")
        regional = db.fetchall("SELECT * FROM country_pricing ORDER BY plan_id, country_code")
    return {"plans": plans, "country_pricing": regional}


@router.patch("/admin-api/v1/plans/{plan_id}")
def api_admin_update_plan(
    plan_id: str,
    body: AdminPlanUpdateRequest,
    request: Request,
    admin: Dict[str, Any] = Depends(require_owner_csrf),
) -> Dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    updates: Dict[str, Any] = {}
    if body.name is not None:
        updates["name"] = body.name.strip()
    if body.description is not None:
        updates["description"] = body.description.strip()
    if body.credits is not None:
        updates["credits"] = int(body.credits)
    if body.is_active is not None:
        updates["is_active"] = 1 if body.is_active else 0

    with get_db().transaction() as db:
        row = db.fetchone("SELECT * FROM pricing_plans WHERE id = ?", (plan_id,))
        if not row:
            raise HTTPException(status_code=404, detail="Plan not found.")
        if updates:
            set_clauses = ", ".join(f"{k} = ?" for k in updates.keys()) + ", updated_at = ?"
            db.execute(
                f"UPDATE pricing_plans SET {set_clauses} WHERE id = ?",
                list(updates.values()) + [now, plan_id],
            )
            write_audit_log(
                db,
                actor_type="admin",
                actor_id=admin["admin_id"],
                actor_email=admin["email"],
                action="plan.updated",
                target_type="pricing_plan",
                target_id=plan_id,
                reason=body.reason,
                details=updates,
                ip_address=extract_client_ip(request, get_settings().trusted_proxy_list),
            )
        updated = db.fetchone("SELECT * FROM pricing_plans WHERE id = ?", (plan_id,))
    return {"plan": updated}


@router.put("/admin-api/v1/country-pricing")
def api_admin_upsert_country_pricing(
    body: AdminCountryPricingRequest,
    request: Request,
    admin: Dict[str, Any] = Depends(require_owner_csrf),
) -> Dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    country = body.country_code.strip().upper()
    currency = body.currency.strip().upper()

    with get_db().transaction() as db:
        plan = db.fetchone("SELECT id FROM pricing_plans WHERE id = ?", (body.plan_id,))
        if not plan:
            raise HTTPException(status_code=404, detail="Pricing plan not found.")

        existing = db.fetchone(
            "SELECT id FROM country_pricing WHERE plan_id = ? AND country_code = ?",
            (body.plan_id, country),
        )
        if existing:
            cp_id = existing["id"]
            db.execute(
                """
                UPDATE country_pricing
                SET currency = ?, amount_minor = ?, gateway = ?, is_enabled = ?, is_example = ?, updated_at = ?
                WHERE id = ?
                """,
                (currency, body.amount_minor, body.gateway, 1 if body.is_enabled else 0, 1 if body.is_example else 0, now, cp_id),
            )
        else:
            cp_id = f"cp_{uuid.uuid4().hex[:16]}"
            db.execute(
                """
                INSERT INTO country_pricing
                (id, plan_id, country_code, currency, amount_minor, gateway, is_enabled, is_example, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cp_id, body.plan_id, country, currency, body.amount_minor, body.gateway, 1 if body.is_enabled else 0, 1 if body.is_example else 0, now),
            )

        write_audit_log(
            db,
            actor_type="admin",
            actor_id=admin["admin_id"],
            actor_email=admin["email"],
            action="country_pricing.upserted",
            target_type="country_pricing",
            target_id=cp_id,
            reason=body.reason,
            details={
                "plan_id": body.plan_id,
                "country_code": country,
                "currency": currency,
                "amount_minor": body.amount_minor,
                "gateway": body.gateway,
                "is_enabled": body.is_enabled,
            },
            ip_address=extract_client_ip(request, get_settings().trusted_proxy_list),
        )
        saved = db.fetchone("SELECT * FROM country_pricing WHERE id = ?", (cp_id,))
    return {"country_pricing": saved}


@router.get("/admin-api/v1/settings")
def api_admin_get_settings(admin: Dict[str, Any] = Depends(require_admin_session)) -> Dict[str, Any]:
    with get_db().connection() as db:
        return {"settings": get_platform_settings_map(db)}


@router.patch("/admin-api/v1/settings")
def api_admin_update_settings(
    body: AdminPlatformSettingsRequest,
    request: Request,
    admin: Dict[str, Any] = Depends(require_owner_csrf),
) -> Dict[str, Any]:
    updates: Dict[str, str] = {}
    if body.site_name is not None:
        updates["site_name"] = body.site_name.strip()
    if body.logo_text is not None:
        updates["logo_text"] = body.logo_text.strip()
    if body.free_successful_responses is not None:
        updates["free_successful_responses"] = str(body.free_successful_responses)
    if body.credits_per_successful_response is not None:
        updates["credits_per_successful_response"] = str(body.credits_per_successful_response)
    if body.maintenance_mode is not None:
        updates["maintenance_mode"] = "true" if body.maintenance_mode else "false"
    if body.razorpay_enabled is not None:
        updates["razorpay_enabled"] = "true" if body.razorpay_enabled else "false"
    if body.stripe_enabled is not None:
        updates["stripe_enabled"] = "true" if body.stripe_enabled else "false"
    if body.guest_session_ttl_days is not None:
        updates["guest_session_ttl_days"] = str(body.guest_session_ttl_days)
    if body.data_retention_days is not None:
        updates["data_retention_days"] = str(body.data_retention_days)

    with get_db().transaction() as db:
        if updates:
            upsert_platform_settings(db, updates)
            write_audit_log(
                db,
                actor_type="admin",
                actor_id=admin["admin_id"],
                actor_email=admin["email"],
                action="platform_settings.updated",
                target_type="platform_settings",
                target_id="global",
                reason=body.reason,
                details=updates,
                ip_address=extract_client_ip(request, get_settings().trusted_proxy_list),
            )
        current = get_platform_settings_map(db)
    return {"settings": current}


@router.get("/admin-api/v1/audit")
def api_admin_audit(
    limit: int = 100,
    admin: Dict[str, Any] = Depends(require_admin_session),
) -> Dict[str, Any]:
    db_manager = get_db()
    with db_manager.connection() as db:
        logs = db.fetchall(
            "SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT ?",
            (max(1, min(500, limit)),),
        )
        webhooks = db.fetchall(
            "SELECT * FROM payment_webhook_events ORDER BY created_at DESC LIMIT 50"
        )
    return {
        "database_healthy": db_manager.health_check(),
        "audit_logs": logs,
        "recent_webhooks": webhooks,
    }


@router.get("/admin-api/v1/observability/summary")
def api_admin_observability_summary(admin: Dict[str, Any] = Depends(require_admin_session)) -> Dict[str, Any]:
    return get_observability().build_summary()


@router.post("/admin-api/v1/retention/cleanup")
def api_admin_run_retention_cleanup(
    request: Request,
    inactive_days: Optional[int] = None,
    admin: Dict[str, Any] = Depends(require_owner_csrf),
) -> Dict[str, Any]:
    ip = extract_client_ip(request, get_settings().trusted_proxy_list)
    return purge_inactive_free_plan_guests(
        get_db(),
        inactive_days=inactive_days,
        actor_type="admin",
        actor_id=admin["admin_id"],
        actor_email=admin["email"],
        ip_address=ip,
    )
