"""Platform settings helper backed by database with 30s in-memory TTL cache for fast chat latency."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from backend.app.config import get_settings
from backend.app.database import DBConnection

_cache_lock = threading.Lock()
_settings_cache: Optional[Dict[str, str]] = None
_settings_cache_ts: float = 0.0
_settings_cache_key: str = ""
_CACHE_TTL_SECONDS = 30.0


def invalidate_settings_cache() -> None:
    global _settings_cache, _settings_cache_ts, _settings_cache_key
    with _cache_lock:
        _settings_cache = None
        _settings_cache_ts = 0.0
        _settings_cache_key = ""


def get_platform_settings_map(db: DBConnection) -> Dict[str, str]:
    global _settings_cache, _settings_cache_ts, _settings_cache_key
    s = get_settings()
    cache_key = f"{db.dialect}:{s.database_url}:{s.supabase_url}"
    now_mono = time.monotonic()

    # Bypass cache in automated tests so setting mutations are immediately visible across isolated DBs
    if s.app_env != "test":
        with _cache_lock:
            if (
                _settings_cache is not None
                and _settings_cache_key == cache_key
                and (now_mono - _settings_cache_ts) < _CACHE_TTL_SECONDS
            ):
                return dict(_settings_cache)

    defaults = {
        "site_name": "LaserAI",
        "logo_text": "LaserAI",
        "free_successful_responses": str(s.free_successful_responses),
        "credits_per_successful_response": str(s.credits_per_successful_response),
        "maintenance_mode": "false",
        "razorpay_enabled": "true" if s.razorpay_enabled else "false",
        "stripe_enabled": "true" if s.stripe_enabled else "false",
        "guest_session_ttl_days": str(s.guest_session_ttl_days),
        "data_retention_days": str(s.data_retention_days),
        "free_plan_inactivity_delete_days": str(s.free_plan_inactivity_delete_days),
    }
    rows = db.fetchall("SELECT key, value FROM platform_settings")
    for r in rows:
        defaults[r["key"]] = r["value"]

    if s.app_env != "test":
        with _cache_lock:
            _settings_cache = dict(defaults)
            _settings_cache_ts = now_mono
            _settings_cache_key = cache_key

    return defaults


def get_int_setting(db: DBConnection, key: str, fallback: int) -> int:
    vals = get_platform_settings_map(db)
    try:
        return int(vals.get(key, fallback))
    except (TypeError, ValueError):
        return fallback


def get_bool_setting(db: DBConnection, key: str, fallback: bool = False) -> bool:
    vals = get_platform_settings_map(db)
    raw = str(vals.get(key, "true" if fallback else "false")).strip().lower()
    return raw in {"1", "true", "yes", "on"}


def upsert_platform_settings(db: DBConnection, updates: Dict[str, str]) -> None:
    now = datetime.now(timezone.utc).isoformat()
    for k, v in updates.items():
        existing = db.fetchone("SELECT key FROM platform_settings WHERE key = ?", (k,))
        if existing:
            db.execute(
                "UPDATE platform_settings SET value = ?, updated_at = ? WHERE key = ?",
                (str(v), now, k),
            )
        else:
            db.execute(
                "INSERT INTO platform_settings (key, value, updated_at) VALUES (?, ?, ?)",
                (k, str(v), now),
            )
    invalidate_settings_cache()
