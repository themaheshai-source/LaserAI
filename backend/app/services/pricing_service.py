"""Server-owned country-to-currency and regional pricing service."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from backend.app.config import get_settings
from backend.app.database import DatabaseManager
from backend.app.services.settings_service import get_bool_setting, get_int_setting

CURRENCY_SYMBOLS = {
    "INR": "₹",
    "USD": "$",
    "GBP": "£",
    "EUR": "€",
}

SUPPORTED_COUNTRIES = [
    {"code": "IN", "name": "India", "currency": "INR"},
    {"code": "US", "name": "United States", "currency": "USD"},
    {"code": "GB", "name": "United Kingdom", "currency": "GBP"},
]


def format_currency(amount_minor: int, currency: str) -> str:
    cur = currency.upper()
    sym = CURRENCY_SYMBOLS.get(cur, f"{cur} ")
    major = amount_minor / 100.0
    if cur == "INR" and amount_minor % 100 == 0:
        return f"{sym}{int(major):,}"
    return f"{sym}{major:,.2f}"


def get_public_plans_for_country(
    db_manager: DatabaseManager, country_code: str
) -> Dict[str, Any]:
    """Return active plans with server-configured regional pricing for the requested country.

    Falls back safely to IN / INR when the requested country has no enabled pricing.
    """
    code = (country_code or "IN").strip().upper()
    settings = get_settings()

    with db_manager.connection() as db:
        credits_per_resp = get_int_setting(db, "credits_per_successful_response", 10)
        razorpay_on = get_bool_setting(db, "razorpay_enabled", settings.razorpay_enabled)
        stripe_on = get_bool_setting(db, "stripe_enabled", settings.stripe_enabled)

        rows = db.fetchall(
            """
            SELECT p.id AS plan_id, p.code, p.name, p.description, p.credits,
                   cp.id AS country_pricing_id, cp.country_code, cp.currency,
                   cp.amount_minor, cp.gateway, cp.is_enabled, cp.is_example
            FROM pricing_plans p
            JOIN country_pricing cp ON cp.plan_id = p.id
            WHERE p.is_active = 1 AND cp.country_code = ?
            ORDER BY p.credits ASC
            """,
            (code,),
        )

        effective_country = code
        fallback_used = False
        enabled_rows = [r for r in rows if r["is_enabled"] and _gateway_allowed(r["gateway"], razorpay_on, stripe_on)]

        if not enabled_rows and code != "IN":
            effective_country = "IN"
            fallback_used = True
            rows = db.fetchall(
                """
                SELECT p.id AS plan_id, p.code, p.name, p.description, p.credits,
                       cp.id AS country_pricing_id, cp.country_code, cp.currency,
                       cp.amount_minor, cp.gateway, cp.is_enabled, cp.is_example
                FROM pricing_plans p
                JOIN country_pricing cp ON cp.plan_id = p.id
                WHERE p.is_active = 1 AND cp.country_code = 'IN'
                ORDER BY p.credits ASC
                """,
            )
            enabled_rows = [r for r in rows if r["is_enabled"] and _gateway_allowed(r["gateway"], razorpay_on, stripe_on)]

        plans = []
        for r in enabled_rows:
            approx_responses = int(r["credits"]) // max(1, credits_per_resp)
            plans.append(
                {
                    "plan_id": r["plan_id"],
                    "code": r["code"],
                    "name": r["name"],
                    "description": r["description"],
                    "credits": int(r["credits"]),
                    "credits_per_response": credits_per_resp,
                    "approx_responses": approx_responses,
                    "country_code": r["country_code"],
                    "currency": r["currency"],
                    "amount_minor": int(r["amount_minor"]),
                    "formatted_price": format_currency(int(r["amount_minor"]), r["currency"]),
                    "gateway": r["gateway"],
                    "is_example": bool(r["is_example"]),
                    "billing_type": "one_time_credit_pack",
                }
            )

    return {
        "requested_country": code,
        "effective_country": effective_country,
        "fallback_to_inr": fallback_used,
        "supported_countries": SUPPORTED_COUNTRIES,
        "plans": plans,
    }


def resolve_server_plan_price(
    db_manager: DatabaseManager, plan_code: str, country_code: str, gateway: str
) -> Optional[Dict[str, Any]]:
    """Authoritative server-side price lookup; ignores any browser-supplied price/currency."""
    code = (country_code or "IN").strip().upper()
    with db_manager.connection() as db:
        row = db.fetchone(
            """
            SELECT p.id AS plan_id, p.code, p.name, p.credits,
                   cp.country_code, cp.currency, cp.amount_minor, cp.gateway, cp.is_enabled
            FROM pricing_plans p
            JOIN country_pricing cp ON cp.plan_id = p.id
            WHERE p.code = ? AND p.is_active = 1
              AND cp.country_code = ? AND cp.gateway = ? AND cp.is_enabled = 1
            """,
            (plan_code, code, gateway),
        )
        if not row and code != "IN" and gateway == "razorpay":
            row = db.fetchone(
                """
                SELECT p.id AS plan_id, p.code, p.name, p.credits,
                       cp.country_code, cp.currency, cp.amount_minor, cp.gateway, cp.is_enabled
                FROM pricing_plans p
                JOIN country_pricing cp ON cp.plan_id = p.id
                WHERE p.code = ? AND p.is_active = 1
                  AND cp.country_code = 'IN' AND cp.gateway = 'razorpay' AND cp.is_enabled = 1
                """,
                (plan_code,),
            )
        return row


def _gateway_allowed(gateway: str, razorpay_on: bool, stripe_on: bool) -> bool:
    if gateway == "razorpay":
        return razorpay_on
    if gateway == "stripe":
        return stripe_on
    return False
