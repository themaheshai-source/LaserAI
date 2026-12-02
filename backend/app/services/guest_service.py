"""Anonymous guest session lifecycle, signed cookie verification, and country detection."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

from fastapi import Request, Response

from backend.app.config import get_settings
from backend.app.database import DatabaseManager
from backend.app.security.crypto import (
    generate_opaque_token,
    sha256_hex,
    sign_session_cookie,
    unsign_session_cookie,
)
from backend.app.services.settings_service import get_int_setting

GUEST_COOKIE_NAME = "laserai_guest_session"
GUEST_COOKIE_SALT = "laserai-guest-session-v1"

# Locale-to-country supplementary hints when no geolocation header is present
LOCALE_COUNTRY_MAP = {
    "en-in": "IN",
    "hi-in": "IN",
    "hi": "IN",
    "en-us": "US",
    "en-gb": "GB",
}


def detect_country_from_request(request: Request) -> str:
    """Best-effort country detection: trusted proxy geo header -> Accept-Language -> default IN."""
    settings = get_settings()
    peer_ip = request.client.host if request.client else ""
    if settings.trusted_proxy_list and peer_ip in settings.trusted_proxy_list:
        for hdr in ("cf-ipcountry", "x-vercel-ip-country", "x-geo-country"):
            val = (request.headers.get(hdr) or "").strip().upper()
            if len(val) == 2 and val.isalpha() and val != "XX":
                return val

    accept_lang = (request.headers.get("accept-language") or "").lower()
    if accept_lang:
        first_tag = accept_lang.split(",")[0].split(";")[0].strip()
        if first_tag in LOCALE_COUNTRY_MAP:
            return LOCALE_COUNTRY_MAP[first_tag]
        if "-" in first_tag:
            region = first_tag.split("-")[-1].upper()
            if region in {"IN", "US", "GB"}:
                return region

    return "IN"


def create_guest_session(
    db_manager: DatabaseManager, detected_country: str = "IN"
) -> Tuple[Dict[str, Any], str]:
    """Create a new anonymous guest session + zero-balance wallet atomically."""
    now = datetime.now(timezone.utc)
    raw_token = generate_opaque_token(32)
    token_hash = sha256_hex(raw_token)
    session_id = f"gs_{uuid.uuid4().hex[:20]}"
    wallet_id = f"wl_{uuid.uuid4().hex[:20]}"

    with db_manager.transaction() as db:
        ttl_days = get_int_setting(db, "guest_session_ttl_days", get_settings().guest_session_ttl_days)
        expires_at = (now + timedelta(days=ttl_days)).isoformat()
        now_iso = now.isoformat()

        db.execute(
            """
            INSERT INTO guest_sessions
            (id, token_hash, free_responses_used, is_blocked, is_revoked,
             detected_country, selected_country, created_at, last_active_at, expires_at)
            VALUES (?, ?, 0, 0, 0, ?, NULL, ?, ?, ?)
            """,
            (session_id, token_hash, detected_country.upper(), now_iso, now_iso, expires_at),
        )
        db.execute(
            """
            INSERT INTO credit_wallets
            (id, guest_session_id, balance, total_purchased, total_consumed, total_adjusted, updated_at)
            VALUES (?, ?, 0, 0, 0, 0, ?)
            """,
            (wallet_id, session_id, now_iso),
        )
        session_row = db.fetchone("SELECT * FROM guest_sessions WHERE id = ?", (session_id,))

    settings = get_settings()
    signed_cookie = sign_session_cookie(raw_token, settings.secret_key, GUEST_COOKIE_SALT)
    return session_row, signed_cookie


def set_guest_cookie(response: Response, signed_cookie: str, ttl_days: int = 30) -> None:
    settings = get_settings()
    response.set_cookie(
        key=GUEST_COOKIE_NAME,
        value=signed_cookie,
        max_age=ttl_days * 86400,
        httponly=True,
        secure=settings.is_production,
        samesite="lax",
        path="/",
    )


def resolve_guest_session(
    db_manager: DatabaseManager, cookie_value: Optional[str]
) -> Optional[Dict[str, Any]]:
    """Validate signed guest cookie against PostgreSQL/SQLite; returns None if invalid/expired/revoked."""
    if not cookie_value:
        return None
    settings = get_settings()
    max_age = settings.guest_session_ttl_days * 86400
    raw_token = unsign_session_cookie(cookie_value, settings.secret_key, GUEST_COOKIE_SALT, max_age)
    if not raw_token:
        return None

    token_hash = sha256_hex(raw_token)
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()

    with db_manager.connection() as db:
        row = db.fetchone(
            "SELECT * FROM guest_sessions WHERE token_hash = ?",
            (token_hash,),
        )
        if not row:
            return None
        if row["is_revoked"]:
            return None
        if row["expires_at"] < now_iso:
            return None

    # Touch last_active_at at most once every 5 minutes (saves a full DB write on every request)
    should_touch = True
    try:
        prev = datetime.fromisoformat(row["last_active_at"])
        if prev.tzinfo is None:
            prev = prev.replace(tzinfo=timezone.utc)
        if (now - prev) < timedelta(minutes=5):
            should_touch = False
    except Exception:
        should_touch = True

    if should_touch:
        with db_manager.transaction() as db:
            db.execute(
                "UPDATE guest_sessions SET last_active_at = ? WHERE id = ?",
                (now_iso, row["id"]),
            )
        row["last_active_at"] = now_iso
    return row


def update_guest_country(db_manager: DatabaseManager, guest_session_id: str, country_code: str) -> str:
    code = country_code.strip().upper()
    with db_manager.transaction() as db:
        db.execute(
            "UPDATE guest_sessions SET selected_country = ?, last_active_at = ? WHERE id = ?",
            (code, datetime.now(timezone.utc).isoformat(), guest_session_id),
        )
    return code
