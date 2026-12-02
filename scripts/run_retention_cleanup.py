#!/usr/bin/env python3
"""Run 10-day inactivity cleanup for Free-Plan guest sessions (safe for cron/Render Cron Job).

Paid users (any credits purchased or positive balance) are NEVER deleted.
"""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.app.config import get_settings
from backend.app.database import init_db_manager_from_settings
from backend.app.services.retention_service import purge_inactive_free_plan_guests


def main() -> int:
    settings = get_settings()
    db_manager = init_db_manager_from_settings(settings)
    res = purge_inactive_free_plan_guests(db_manager)
    print(
        f"Free-Plan Retention Cleanup complete ({db_manager.dialect}): "
        f"deleted={res['deleted_sessions']}, protected_paid={res['protected_paid_sessions']}, "
        f"inactive_days={res['inactive_days']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
