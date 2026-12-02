"""Private Admin Portal authentication, MFA, analytics, operational controls, and audit logging."""

from __future__ import annotations

import csv
import io
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from backend.app.config import get_settings
from backend.app.database import DatabaseManager
from backend.app.security.crypto import (
    build_totp_provisioning_uri,
    generate_opaque_token,
    generate_totp_secret,
    hash_password,
    sha256_hex,
    sign_session_cookie,
    unsign_session_cookie,
    verify_password,
    verify_totp_code,
)
from backend.app.services.pricing_service import format_currency
from backend.app.services.settings_service import get_platform_settings_map, upsert_platform_settings
from backend.app.services.wallet_service import apply_wallet_delta_in_tx

ADMIN_COOKIE_NAME = "laserai_admin_session"
ADMIN_COOKIE_SALT = "laserai-admin-session-v1"


class AdminAuthError(Exception):
    def __init__(self, message: str, status_code: int = 401):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def write_audit_log(
    db,
    *,
    actor_type: str,
    actor_id: Optional[str],
    actor_email: Optional[str],
    action: str,
    target_type: Optional[str] = None,
    target_id: Optional[str] = None,
    reason: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
    ip_address: Optional[str] = None,
) -> None:
    db.execute(
        """
        INSERT INTO audit_logs
        (id, actor_type, actor_id, actor_email, action, target_type, target_id,
         reason, details_json, ip_address, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            f"aud_{uuid.uuid4().hex[:20]}",
            actor_type,
            actor_id,
            actor_email,
            action,
            target_type,
            target_id,
            reason,
            json.dumps(details or {}, default=str),
            ip_address,
            datetime.now(timezone.utc).isoformat(),
        ),
    )


def bootstrap_owner_admin(
    db_manager: DatabaseManager,
    *,
    email: str,
    password: str,
    enable_mfa: bool = True,
) -> Dict[str, Any]:
    """Safe one-time owner admin bootstrap. Rejects non-allowlisted emails or repeated bootstrap."""
    clean_email = email.strip().lower()
    settings = get_settings()
    allowlist = settings.allowlisted_admin_emails
    if allowlist and clean_email not in allowlist:
        raise AdminAuthError(
            "Email is not in ADMIN_ALLOWLIST_EMAILS. Add it to the allowlist before bootstrapping.",
            status_code=403,
        )

    pw_hash = hash_password(password)
    totp_secret = generate_totp_secret() if enable_mfa else None
    now = datetime.now(timezone.utc).isoformat()
    admin_id = f"adm_{uuid.uuid4().hex[:20]}"

    with db_manager.transaction() as db:
        existing_any = db.fetchone("SELECT id, email FROM admin_users LIMIT 1")
        if existing_any:
            raise AdminAuthError(
                "An administrator account already exists. One-time bootstrap cannot be run again.",
                status_code=409,
            )

        db.execute(
            """
            INSERT INTO admin_users
            (id, email, password_hash, role, is_active, mfa_enabled, mfa_secret,
             failed_login_attempts, locked_until, created_at, updated_at)
            VALUES (?, ?, ?, 'owner', 1, ?, ?, 0, NULL, ?, ?)
            """,
            (admin_id, clean_email, pw_hash, 1 if enable_mfa else 0, totp_secret, now, now),
        )
        write_audit_log(
            db,
            actor_type="system",
            actor_id="bootstrap",
            actor_email=clean_email,
            action="admin.bootstrap_created",
            target_type="admin_user",
            target_id=admin_id,
            reason="Initial owner account created via CLI bootstrap",
            details={"role": "owner", "mfa_enabled": enable_mfa},
        )

    result: Dict[str, Any] = {
        "admin_id": admin_id,
        "email": clean_email,
        "role": "owner",
        "mfa_enabled": enable_mfa,
    }
    if totp_secret:
        result["totp_secret"] = totp_secret
        result["totp_uri"] = build_totp_provisioning_uri(totp_secret, clean_email)
    return result


def admin_login(
    db_manager: DatabaseManager,
    *,
    email: str,
    password: str,
    totp_code: Optional[str] = None,
    ip_address: str = "",
    user_agent: str = "",
) -> Tuple[Dict[str, Any], str]:
    """Authenticate an allowlisted admin with lockout/backoff and TOTP MFA verification."""
    clean_email = email.strip().lower()
    settings = get_settings()
    allowlist = settings.allowlisted_admin_emails

    if allowlist and clean_email not in allowlist:
        with db_manager.transaction() as db:
            write_audit_log(
                db,
                actor_type="system",
                actor_id=None,
                actor_email=clean_email,
                action="admin.login_rejected_allowlist",
                ip_address=ip_address,
            )
        raise AdminAuthError("Access denied. Administrator identity is not allowlisted.", status_code=403)

    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    auth_error: Optional[AdminAuthError] = None

    with db_manager.transaction() as db:
        admin = db.fetchone("SELECT * FROM admin_users WHERE email = ?", (clean_email,))
        if not admin or not admin["is_active"]:
            write_audit_log(
                db,
                actor_type="system",
                actor_id=None,
                actor_email=clean_email,
                action="admin.login_failed",
                details={"reason": "unknown_or_inactive"},
                ip_address=ip_address,
            )
            auth_error = AdminAuthError("Invalid credentials.", status_code=401)
        elif admin["locked_until"] and admin["locked_until"] > now_iso:
            write_audit_log(
                db,
                actor_type="admin",
                actor_id=admin["id"],
                actor_email=clean_email,
                action="admin.login_blocked_lockout",
                ip_address=ip_address,
            )
            auth_error = AdminAuthError(
                "Account temporarily locked due to failed attempts. Try again later.", status_code=429
            )
        elif not verify_password(password, admin["password_hash"]):
            attempts = int(admin["failed_login_attempts"]) + 1
            locked_until = None
            if attempts >= settings.admin_max_login_attempts:
                locked_until = (now + timedelta(minutes=settings.admin_lockout_minutes)).isoformat()
            db.execute(
                "UPDATE admin_users SET failed_login_attempts = ?, locked_until = ?, updated_at = ? WHERE id = ?",
                (attempts, locked_until, now_iso, admin["id"]),
            )
            write_audit_log(
                db,
                actor_type="admin",
                actor_id=admin["id"],
                actor_email=clean_email,
                action="admin.login_failed",
                details={"attempts": attempts, "locked": bool(locked_until)},
                ip_address=ip_address,
            )
            auth_error = AdminAuthError("Invalid credentials.", status_code=401)
        elif admin["mfa_enabled"]:
            if not totp_code:
                auth_error = AdminAuthError("MFA code required.", status_code=401)
            elif not admin["mfa_secret"] or not verify_totp_code(admin["mfa_secret"], totp_code):
                write_audit_log(
                    db,
                    actor_type="admin",
                    actor_id=admin["id"],
                    actor_email=clean_email,
                    action="admin.mfa_failed",
                    ip_address=ip_address,
                )
                auth_error = AdminAuthError("Invalid MFA verification code.", status_code=401)
        elif settings.admin_mfa_required and settings.is_production:
            auth_error = AdminAuthError("MFA is required for administrator accounts in production.", status_code=403)

        if auth_error is None:
            mfa_verified = 1

            # Reset failed attempts and create session
            raw_token = generate_opaque_token(32)
            token_hash = sha256_hex(raw_token)
            csrf_token = generate_opaque_token(24)
            session_id = f"asess_{uuid.uuid4().hex[:20]}"
            expires_at = (now + timedelta(hours=settings.admin_session_ttl_hours)).isoformat()

            db.execute(
                "UPDATE admin_users SET failed_login_attempts = 0, locked_until = NULL, last_login_at = ?, updated_at = ? WHERE id = ?",
                (now_iso, now_iso, admin["id"]),
            )
            db.execute(
                """
                INSERT INTO admin_sessions
                (id, admin_user_id, token_hash, csrf_token, mfa_verified, ip_address, user_agent, is_revoked, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (session_id, admin["id"], token_hash, csrf_token, mfa_verified, ip_address, user_agent[:200], now_iso, expires_at),
            )
            write_audit_log(
                db,
                actor_type="admin",
                actor_id=admin["id"],
                actor_email=clean_email,
                action="admin.login_success",
                target_type="admin_session",
                target_id=session_id,
                ip_address=ip_address,
            )

    if auth_error is not None:
        raise auth_error

    signed_cookie = sign_session_cookie(raw_token, settings.admin_secret_key, ADMIN_COOKIE_SALT)
    return {
        "session_id": session_id,
        "admin_id": admin["id"],
        "email": admin["email"],
        "role": admin["role"],
        "csrf_token": csrf_token,
        "mfa_enabled": bool(admin["mfa_enabled"]),
        "expires_at": expires_at,
    }, signed_cookie


def resolve_admin_session(db_manager: DatabaseManager, cookie_value: Optional[str]) -> Optional[Dict[str, Any]]:
    if not cookie_value:
        return None
    settings = get_settings()
    max_age = settings.admin_session_ttl_hours * 3600
    raw_token = unsign_session_cookie(cookie_value, settings.admin_secret_key, ADMIN_COOKIE_SALT, max_age)
    if not raw_token:
        return None
    token_hash = sha256_hex(raw_token)
    now_iso = datetime.now(timezone.utc).isoformat()

    with db_manager.connection() as db:
        row = db.fetchone(
            """
            SELECT s.id AS session_id, s.csrf_token, s.mfa_verified, s.expires_at, s.is_revoked,
                   u.id AS admin_id, u.email, u.role, u.is_active, u.mfa_enabled
            FROM admin_sessions s
            JOIN admin_users u ON u.id = s.admin_user_id
            WHERE s.token_hash = ?
            """,
            (token_hash,),
        )
        if not row:
            return None
        if row["is_revoked"] or not row["is_active"] or row["expires_at"] < now_iso:
            return None
        allowlist = settings.allowlisted_admin_emails
        if allowlist and row["email"].lower() not in allowlist:
            return None
        return row


def revoke_admin_session(
    db_manager: DatabaseManager, session_id: str, actor: Dict[str, Any], ip_address: str = ""
) -> None:
    with db_manager.transaction() as db:
        db.execute("UPDATE admin_sessions SET is_revoked = 1 WHERE id = ?", (session_id,))
        write_audit_log(
            db,
            actor_type="admin",
            actor_id=actor["admin_id"],
            actor_email=actor["email"],
            action="admin.session_revoked",
            target_type="admin_session",
            target_id=session_id,
            ip_address=ip_address,
        )


def get_overview_analytics(db_manager: DatabaseManager, days: int = 30) -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    since_iso = (now - timedelta(days=days)).isoformat()
    active_24h_iso = (now - timedelta(hours=24)).isoformat()

    with db_manager.connection() as db:
        total_guests = int(db.fetchone("SELECT COUNT(*) AS c FROM guest_sessions")["c"])
        active_guests_24h = int(
            db.fetchone("SELECT COUNT(*) AS c FROM guest_sessions WHERE last_active_at >= ?", (active_24h_iso,))["c"]
        )
        total_conversations = int(db.fetchone("SELECT COUNT(*) AS c FROM conversations WHERE is_deleted = 0")["c"])
        total_messages = int(db.fetchone("SELECT COUNT(*) AS c FROM messages")["c"])

        paid_guests = int(
            db.fetchone("SELECT COUNT(DISTINCT guest_session_id) AS c FROM payment_transactions WHERE status = 'captured'")["c"]
        )
        conversion_rate = round((paid_guests / total_guests * 100.0), 2) if total_guests > 0 else 0.0

        # Gross revenue & refunds by currency
        rev_rows = db.fetchall(
            """
            SELECT currency,
                   SUM(CASE WHEN status = 'captured' THEN amount_minor ELSE 0 END) AS gross_minor,
                   SUM(CASE WHEN status = 'refunded' THEN amount_minor ELSE 0 END) AS refunded_minor,
                   SUM(CASE WHEN status = 'captured' THEN 1 ELSE 0 END) AS captured_count,
                   SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending_count,
                   SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_count,
                   SUM(CASE WHEN status = 'refunded' THEN 1 ELSE 0 END) AS refunded_count
            FROM payment_transactions
            WHERE created_at >= ?
            GROUP BY currency
            """,
            (since_iso,),
        )
        revenue_by_currency = [
            {
                "currency": r["currency"],
                "gross_minor": int(r["gross_minor"] or 0),
                "gross_formatted": format_currency(int(r["gross_minor"] or 0), r["currency"]),
                "refunded_minor": int(r["refunded_minor"] or 0),
                "refunded_formatted": format_currency(int(r["refunded_minor"] or 0), r["currency"]),
                "captured_count": int(r["captured_count"] or 0),
                "pending_count": int(r["pending_count"] or 0),
                "failed_count": int(r["failed_count"] or 0),
                "refunded_count": int(r["refunded_count"] or 0),
            }
            for r in rev_rows
        ]

        wallet_totals = db.fetchone(
            """
            SELECT COALESCE(SUM(total_purchased), 0) AS sold,
                   COALESCE(SUM(total_consumed), 0) AS consumed,
                   COALESCE(SUM(balance), 0) AS outstanding,
                   COALESCE(SUM(total_adjusted), 0) AS adjusted
            FROM credit_wallets
            """
        )

        usage_totals = db.fetchone(
            """
            SELECT COUNT(*) AS total_requests,
                   SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS success_requests,
                   SUM(CASE WHEN status != 'success' THEN 1 ELSE 0 END) AS error_requests,
                   COALESCE(SUM(total_tokens), 0) AS total_tokens,
                   COALESCE(AVG(CASE WHEN status = 'success' THEN latency_ms END), 0) AS avg_latency_ms,
                   COALESCE(SUM(estimated_cost_usd), 0.0) AS estimated_provider_cost_usd
            FROM usage_records
            WHERE created_at >= ?
            """,
            (since_iso,),
        )

        daily_usage = db.fetchall(
            """
            SELECT SUBSTR(created_at, 1, 10) AS day,
                   COUNT(*) AS requests,
                   COALESCE(SUM(credits_charged), 0) AS credits_consumed,
                   COALESCE(SUM(estimated_cost_usd), 0.0) AS est_cost_usd
            FROM usage_records
            WHERE created_at >= ?
            GROUP BY SUBSTR(created_at, 1, 10)
            ORDER BY day ASC
            """,
            (since_iso,),
        )

    return {
        "window_days": days,
        "active_window_definition": "Guest sessions active within the last 24 hours (UTC)",
        "sessions": {
            "total_guest_sessions": total_guests,
            "active_guest_sessions_24h": active_guests_24h,
            "total_conversations": total_conversations,
            "total_messages": total_messages,
            "paid_guest_sessions": paid_guests,
            "free_to_paid_conversion_pct": conversion_rate,
        },
        "payments": {
            "by_currency": revenue_by_currency,
            "note": "Gross verified payments and refunds are separated by currency; provider cost is an estimate in USD.",
        },
        "credits": {
            "sold": int(wallet_totals["sold"]),
            "consumed": int(wallet_totals["consumed"]),
            "outstanding": int(wallet_totals["outstanding"]),
            "adjusted": int(wallet_totals["adjusted"]),
        },
        "ai_provider": {
            "total_requests": int(usage_totals["total_requests"] or 0),
            "success_requests": int(usage_totals["success_requests"] or 0),
            "error_requests": int(usage_totals["error_requests"] or 0),
            "total_tokens": int(usage_totals["total_tokens"] or 0),
            "avg_latency_ms": round(float(usage_totals["avg_latency_ms"] or 0), 1),
            "estimated_provider_cost_usd": round(float(usage_totals["estimated_provider_cost_usd"] or 0.0), 6),
        },
        "daily_series": daily_usage,
    }


def list_guest_sessions_admin(
    db_manager: DatabaseManager, search: Optional[str] = None, limit: int = 100
) -> List[Dict[str, Any]]:
    with db_manager.connection() as db:
        if search and search.strip():
            like = f"%{search.strip()}%"
            return db.fetchall(
                """
                SELECT g.id, g.free_responses_used, g.is_blocked, g.block_reason, g.is_revoked,
                       g.detected_country, g.selected_country, g.created_at, g.last_active_at, g.expires_at,
                       w.balance AS credit_balance, w.total_purchased, w.total_consumed,
                       (SELECT COUNT(*) FROM conversations c WHERE c.guest_session_id = g.id AND c.is_deleted = 0) AS conversation_count
                FROM guest_sessions g
                LEFT JOIN credit_wallets w ON w.guest_session_id = g.id
                WHERE g.id LIKE ? OR g.detected_country LIKE ?
                ORDER BY g.last_active_at DESC
                LIMIT ?
                """,
                (like, like, limit),
            )
        return db.fetchall(
            """
            SELECT g.id, g.free_responses_used, g.is_blocked, g.block_reason, g.is_revoked,
                   g.detected_country, g.selected_country, g.created_at, g.last_active_at, g.expires_at,
                   w.balance AS credit_balance, w.total_purchased, w.total_consumed,
                   (SELECT COUNT(*) FROM conversations c WHERE c.guest_session_id = g.id AND c.is_deleted = 0) AS conversation_count
            FROM guest_sessions g
            LEFT JOIN credit_wallets w ON w.guest_session_id = g.id
            ORDER BY g.last_active_at DESC
            LIMIT ?
            """,
            (limit,),
        )


def set_guest_blocked(
    db_manager: DatabaseManager,
    *,
    guest_session_id: str,
    blocked: bool,
    reason: str,
    actor: Dict[str, Any],
    ip_address: str = "",
) -> Dict[str, Any]:
    with db_manager.transaction() as db:
        row = db.fetchone("SELECT id FROM guest_sessions WHERE id = ?", (guest_session_id,))
        if not row:
            raise ValueError("Guest session not found.")
        db.execute(
            "UPDATE guest_sessions SET is_blocked = ?, block_reason = ? WHERE id = ?",
            (1 if blocked else 0, reason if blocked else None, guest_session_id),
        )
        write_audit_log(
            db,
            actor_type="admin",
            actor_id=actor["admin_id"],
            actor_email=actor["email"],
            action="guest.blocked" if blocked else "guest.unblocked",
            target_type="guest_session",
            target_id=guest_session_id,
            reason=reason,
            ip_address=ip_address,
        )
        return db.fetchone("SELECT id, is_blocked, block_reason, is_revoked FROM guest_sessions WHERE id = ?", (guest_session_id,))


def revoke_guest_session_admin(
    db_manager: DatabaseManager,
    *,
    guest_session_id: str,
    reason: str,
    actor: Dict[str, Any],
    ip_address: str = "",
) -> Dict[str, Any]:
    with db_manager.transaction() as db:
        row = db.fetchone("SELECT id FROM guest_sessions WHERE id = ?", (guest_session_id,))
        if not row:
            raise ValueError("Guest session not found.")
        db.execute("UPDATE guest_sessions SET is_revoked = 1 WHERE id = ?", (guest_session_id,))
        write_audit_log(
            db,
            actor_type="admin",
            actor_id=actor["admin_id"],
            actor_email=actor["email"],
            action="guest.revoked",
            target_type="guest_session",
            target_id=guest_session_id,
            reason=reason,
            ip_address=ip_address,
        )
        return {"id": guest_session_id, "is_revoked": True}


def list_payments_admin(
    db_manager: DatabaseManager,
    *,
    status: Optional[str] = None,
    gateway: Optional[str] = None,
    currency: Optional[str] = None,
    limit: int = 200,
) -> Dict[str, Any]:
    clauses = ["1=1"]
    params: List[Any] = []
    if status:
        clauses.append("t.status = ?")
        params.append(status)
    if gateway:
        clauses.append("t.gateway = ?")
        params.append(gateway)
    if currency:
        clauses.append("t.currency = ?")
        params.append(currency.upper())
    params.append(limit)

    with db_manager.connection() as db:
        txs = db.fetchall(
            f"""
            SELECT t.id, t.order_id, t.guest_session_id, t.gateway, t.provider_order_id,
                   t.provider_payment_id, t.amount_minor, t.currency, t.credits_allocated,
                   t.status, t.safe_error_message, t.created_at, p.name AS plan_name
            FROM payment_transactions t
            LEFT JOIN payment_orders o ON o.id = t.order_id
            LEFT JOIN pricing_plans p ON p.id = o.plan_id
            WHERE {' AND '.join(clauses)}
            ORDER BY t.created_at DESC
            LIMIT ?
            """,
            params,
        )
        for tx in txs:
            tx["formatted_amount"] = format_currency(int(tx["amount_minor"]), tx["currency"])
        webhooks = db.fetchall(
            """
            SELECT id, gateway, provider_event_id, event_type, signature_valid,
                   processing_status, safe_summary, created_at, processed_at
            FROM payment_webhook_events
            ORDER BY created_at DESC
            LIMIT 100
            """
        )
    return {"transactions": txs, "webhooks": webhooks}


def export_payments_csv(db_manager: DatabaseManager, limit: int = 500) -> str:
    data = list_payments_admin(db_manager, limit=limit)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "transaction_id",
            "created_at",
            "gateway",
            "provider_order_id",
            "provider_payment_id",
            "guest_session_id",
            "plan_name",
            "currency",
            "amount_minor",
            "credits_allocated",
            "status",
        ]
    )
    for tx in data["transactions"]:
        writer.writerow(
            [
                tx["id"],
                tx["created_at"],
                tx["gateway"],
                tx["provider_order_id"],
                tx["provider_payment_id"] or "",
                tx["guest_session_id"],
                tx.get("plan_name") or "",
                tx["currency"],
                tx["amount_minor"],
                tx["credits_allocated"],
                tx["status"],
            ]
        )
    return buf.getvalue()


def adjust_guest_credits_admin(
    db_manager: DatabaseManager,
    *,
    guest_session_id: str,
    delta: int,
    reason: str,
    idempotency_key: Optional[str],
    actor: Dict[str, Any],
    ip_address: str = "",
) -> Dict[str, Any]:
    idem = (idempotency_key or "").strip() or f"adj_{uuid.uuid4().hex[:20]}"
    with db_manager.transaction() as db:
        res = apply_wallet_delta_in_tx(
            db,
            guest_session_id=guest_session_id,
            delta=delta,
            entry_type="admin_adjustment",
            idempotency_key=idem,
            reference_type="admin_adjustment",
            reference_id=actor["admin_id"],
            reason=reason,
            admin_user_id=actor["admin_id"],
        )
        write_audit_log(
            db,
            actor_type="admin",
            actor_id=actor["admin_id"],
            actor_email=actor["email"],
            action="credits.adjusted",
            target_type="guest_session",
            target_id=guest_session_id,
            reason=reason,
            details={
                "delta": delta,
                "balance_after": int(res["wallet"]["balance"]),
                "idempotency_key": idem,
            },
            ip_address=ip_address,
        )
        return res


def get_ai_status_admin(db_manager: DatabaseManager) -> Dict[str, Any]:
    """Return non-secret model config and boolean presence indicators ONLY (never returns API keys/secrets)."""
    s = get_settings()
    with db_manager.connection() as db:
        models = db.fetchall("SELECT * FROM model_configurations ORDER BY is_default DESC, id ASC")
        stats = db.fetchall(
            """
            SELECT model_id,
                   COUNT(*) AS requests,
                   SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS successes,
                   SUM(CASE WHEN status != 'success' THEN 1 ELSE 0 END) AS errors,
                   COALESCE(SUM(total_tokens), 0) AS total_tokens,
                   COALESCE(AVG(CASE WHEN status = 'success' THEN latency_ms END), 0) AS avg_latency_ms,
                   COALESCE(SUM(estimated_cost_usd), 0.0) AS estimated_cost_usd
            FROM usage_records
            GROUP BY model_id
            """
        )
    return {
        "env_configuration_status": {
            "ergo_api_key_configured": bool(s.ergo_api_key.strip()),
            "ergo_api_base_url_configured": bool(s.ergo_api_base_url.strip()),
            "ergo_model_name_configured": bool(s.ergo_model_name.strip()),
            "ergo_timeout_seconds": s.ergo_timeout_seconds,
            "ergo_supports_streaming": s.ergo_supports_streaming,
            "razorpay_keys_configured": s.is_razorpay_configured,
            "razorpay_webhook_secret_configured": bool(s.razorpay_webhook_secret.strip()),
            "stripe_enabled": s.stripe_enabled,
            "stripe_keys_configured": s.is_stripe_configured,
        },
        "models": models,
        "usage_by_model": stats,
    }
