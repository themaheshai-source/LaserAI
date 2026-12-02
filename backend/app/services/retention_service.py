"""10-Day Inactivity Auto-Deletion Layer for Free-Plan Users ONLY.

Policy:
- Applies STRICTLY to Free-Plan guest sessions (total_purchased == 0 AND balance == 0
  AND no captured payment_transactions).
- Paid users (anyone who has purchased credits or holds a positive credit balance) are
  NEVER deleted by this job.
- If a Free-Plan user sends no requests for `free_plan_inactivity_delete_days` (default: 10),
  all of their server/Supabase data (conversations, messages, wallet, ledger, usage records,
  and guest session) is permanently deleted and audited.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from backend.app.config import get_settings
from backend.app.database import DBConnection, DatabaseManager
from backend.app.observability import record_event
from backend.app.services.admin_service import write_audit_log
from backend.app.services.settings_service import get_int_setting


def is_free_plan_guest(db: DBConnection, guest_session_id: str) -> bool:
    """Return True only if the guest session is strictly on the Free Plan (never paid, 0 balance)."""
    wallet = db.fetchone(
        "SELECT balance, total_purchased FROM credit_wallets WHERE guest_session_id = ?",
        (guest_session_id,),
    )
    if wallet and (int(wallet["total_purchased"] or 0) > 0 or int(wallet["balance"] or 0) > 0):
        return False

    paid_tx = db.fetchone(
        "SELECT id FROM payment_transactions WHERE guest_session_id = ? AND status = 'captured' LIMIT 1",
        (guest_session_id,),
    )
    if paid_tx:
        return False
    return True


def purge_inactive_free_plan_guests(
    db_manager: DatabaseManager,
    *,
    inactive_days: Optional[int] = None,
    actor_type: str = "system",
    actor_id: str = "retention_worker",
    actor_email: Optional[str] = None,
    ip_address: str = "",
) -> Dict[str, Any]:
    """Delete all data for Free-Plan guest sessions inactive for >= `inactive_days` (default 10).

    Paid-plan guest sessions are explicitly excluded and counted in `protected_paid_sessions`.
    """
    started = time.perf_counter()
    now = datetime.now(timezone.utc)

    with db_manager.transaction() as db:
        days = (
            int(inactive_days)
            if inactive_days is not None
            else get_int_setting(
                db,
                "free_plan_inactivity_delete_days",
                get_settings().free_plan_inactivity_delete_days,
            )
        )
        days = max(1, days)
        cutoff_iso = (now - timedelta(days=days)).isoformat()

        stale_guests = db.fetchall(
            "SELECT id, last_active_at FROM guest_sessions WHERE last_active_at < ?",
            (cutoff_iso,),
        )

        deleted_ids = []
        protected_paid = 0

        for g in stale_guests:
            gid = g["id"]
            if not is_free_plan_guest(db, gid):
                protected_paid += 1
                continue

            # Explicit child-table deletes ensure clean removal on SQLite, PostgreSQL, and Supabase
            db.execute("DELETE FROM usage_records WHERE guest_session_id = ?", (gid,))
            db.execute("DELETE FROM messages WHERE guest_session_id = ?", (gid,))
            db.execute("DELETE FROM conversations WHERE guest_session_id = ?", (gid,))
            db.execute("DELETE FROM credit_ledger_entries WHERE guest_session_id = ?", (gid,))
            db.execute("DELETE FROM credit_wallets WHERE guest_session_id = ?", (gid,))
            db.execute("DELETE FROM payment_transactions WHERE guest_session_id = ?", (gid,))
            db.execute("DELETE FROM payment_orders WHERE guest_session_id = ?", (gid,))
            db.execute("DELETE FROM guest_sessions WHERE id = ?", (gid,))
            deleted_ids.append(gid)

        if deleted_ids or actor_type == "admin":
            write_audit_log(
                db,
                actor_type=actor_type,
                actor_id=actor_id,
                actor_email=actor_email,
                action="retention.free_inactive_purged",
                target_type="guest_sessions",
                target_id=f"count:{len(deleted_ids)}",
                reason=f"Auto-delete Free-Plan guest sessions inactive for >= {days} days",
                details={
                    "inactive_days": days,
                    "cutoff_iso": cutoff_iso,
                    "deleted_count": len(deleted_ids),
                    "protected_paid_count": protected_paid,
                },
                ip_address=ip_address,
            )

    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
    result = {
        "inactive_days": days,
        "cutoff_iso": cutoff_iso,
        "deleted_sessions": len(deleted_ids),
        "protected_paid_sessions": protected_paid,
        "duration_ms": elapsed_ms,
    }
    record_event(
        layer="retention",
        component="free_plan_cleanup",
        action="purge.completed",
        status="ok",
        duration_ms=elapsed_ms,
        details=result,
    )
    return result


class RetentionBackgroundWorker:
    """Lightweight daemon thread running the 10-day Free-Plan cleanup periodically."""

    def __init__(self, db_manager: DatabaseManager, interval_minutes: int = 360):
        self._db_manager = db_manager
        self._interval_seconds = max(60, int(interval_minutes) * 60)
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="laserai-retention-worker", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                purge_inactive_free_plan_guests(self._db_manager)
            except Exception as exc:
                record_event(
                    layer="retention",
                    component="free_plan_cleanup",
                    action="purge.failed",
                    status="error",
                    error=exc,
                )
            self._stop_event.wait(self._interval_seconds)
