#!/usr/bin/env python3
"""Verify Supabase URL + Service Role Key connection and LaserAI schema."""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.app.config import get_settings
from backend.app.database import init_db_manager


def main() -> int:
    settings = get_settings()
    if not settings.is_supabase_configured:
        print("ERROR: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must both be set in .env", file=sys.stderr)
        return 1

    print(f"Testing Supabase connection to: {settings.supabase_url}")
    db_manager = init_db_manager(
        settings.database_url,
        db_backend="supabase",
        supabase_url=settings.supabase_url,
        supabase_service_role_key=settings.supabase_service_role_key,
        supabase_timeout_seconds=settings.supabase_timeout_seconds,
    )
    if not db_manager.health_check():
        print(
            "FAILED: Could not reach Supabase RPC `laserai_exec_sql`.\n"
            "Make sure you pasted `supabase/schema_and_rpc.sql` into Supabase SQL Editor and clicked Run.",
            file=sys.stderr,
        )
        return 1

    with db_manager.connection() as db:
        plans = db.fetchall("SELECT code, name, credits FROM pricing_plans")
        models = db.fetchall("SELECT id, display_name, is_enabled FROM model_configurations")
        guests = db.fetchone("SELECT COUNT(*) AS c FROM guest_sessions")

    print("SUCCESS: Connected to Supabase!")
    print(f"  Pricing Plans: {len(plans)} ({[p['code'] for p in plans]})")
    print(f"  Models:        {len(models)} ({[m['id'] for m in models]})")
    print(f"  Guest Sessions:{guests['c'] if guests else 0}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
