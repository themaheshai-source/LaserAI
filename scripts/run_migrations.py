#!/usr/bin/env python3
"""Run LaserAI database migrations (supports Supabase, SQLite, and PostgreSQL)."""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.app.config import get_settings
from backend.app.database import init_db_manager_from_settings
from migrations.runner import run_migrations


def main() -> int:
    settings = get_settings()
    db_manager = init_db_manager_from_settings(settings)
    print(f"Database backend: {db_manager.dialect}")
    applied = run_migrations(db_manager)
    if applied:
        print(f"Applied migrations: {', '.join(applied)}")
    else:
        print("Database schema is already up to date.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
