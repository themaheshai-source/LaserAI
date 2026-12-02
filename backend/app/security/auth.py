"""FastAPI authentication and CSRF dependencies for Public Guest and Private Admin surfaces."""

from __future__ import annotations

import hmac
from typing import Any, Dict

from fastapi import HTTPException, Request, Response

from backend.app.config import get_settings
from backend.app.database import get_db
from backend.app.observability import record_event
from backend.app.services.admin_service import ADMIN_COOKIE_NAME, resolve_admin_session
from backend.app.services.guest_service import (
    GUEST_COOKIE_NAME,
    create_guest_session,
    detect_country_from_request,
    resolve_guest_session,
    set_guest_cookie,
)


def get_or_create_guest(request: Request, response: Response) -> Dict[str, Any]:
    """Resolve valid signed guest session cookie or create a new anonymous guest session."""
    db_manager = get_db()
    cookie_val = request.cookies.get(GUEST_COOKIE_NAME)
    session = resolve_guest_session(db_manager, cookie_val)
    if session is None:
        country = detect_country_from_request(request)
        session, signed_cookie = create_guest_session(db_manager, detected_country=country)
        set_guest_cookie(response, signed_cookie, ttl_days=get_settings().guest_session_ttl_days)
        record_event(layer="auth", component="guest_auth", action="session.created", details={"country": country})

    if session["is_blocked"]:
        raise HTTPException(
            status_code=403,
            detail="This session has been restricted due to policy violations.",
        )
    return session


def require_existing_guest(request: Request) -> Dict[str, Any]:
    """Require an existing valid guest session cookie (does not silently create a new one)."""
    db_manager = get_db()
    cookie_val = request.cookies.get(GUEST_COOKIE_NAME)
    session = resolve_guest_session(db_manager, cookie_val)
    if session is None:
        raise HTTPException(status_code=401, detail="Valid guest session required.")
    if session["is_blocked"]:
        raise HTTPException(
            status_code=403,
            detail="This session has been restricted due to policy violations.",
        )
    return session


def require_admin_session(request: Request) -> Dict[str, Any]:
    """Verify server-side admin session cookie, active user, and allowlist membership.

    Explicitly ignores/rejects guest session cookies.
    """
    db_manager = get_db()
    cookie_val = request.cookies.get(ADMIN_COOKIE_NAME)
    admin_session = resolve_admin_session(db_manager, cookie_val)
    if admin_session is None:
        record_event(layer="auth", component="admin_auth", action="session.rejected", status="warning", details={"reason": "unauthenticated"})
        raise HTTPException(status_code=401, detail="Administrator authentication required.")
    return admin_session


def require_admin_csrf(request: Request) -> Dict[str, Any]:
    """Require valid admin session PLUS matching X-CSRF-Token header for state-changing requests."""
    admin_session = require_admin_session(request)
    header_token = (request.headers.get("x-csrf-token") or "").strip()
    expected = admin_session.get("csrf_token") or ""
    if not header_token or not expected or not hmac.compare_digest(header_token, expected):
        record_event(layer="auth", component="admin_csrf", action="csrf.rejected", status="error", details={"reason": "csrf_mismatch"})
        raise HTTPException(status_code=403, detail="Invalid or missing CSRF token.")
    return admin_session


def require_owner_csrf(request: Request) -> Dict[str, Any]:
    """Require owner role + valid CSRF token for high-impact administrative operations."""
    admin_session = require_admin_csrf(request)
    if admin_session.get("role") != "owner":
        raise HTTPException(status_code=403, detail="Owner privileges required for this action.")
    return admin_session
