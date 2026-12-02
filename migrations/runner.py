"""Transactional schema migration runner for SQLite and PostgreSQL."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import List

from backend.app.database import DatabaseManager
from migrations.versions import m001_initial_schema


MIGRATIONS = [
    (m001_initial_schema.VERSION, m001_initial_schema.upgrade),
]


def run_migrations(db_manager: DatabaseManager) -> List[str]:
    """Apply all pending migrations inside transactions and return applied version IDs."""
    applied_now: List[str] = []
    with db_manager.transaction() as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            )
            """
        )
        rows = db.fetchall("SELECT version FROM schema_migrations")
        already_applied = {r["version"] for r in rows}

        for version, upgrade_fn in MIGRATIONS:
            if version not in already_applied:
                upgrade_fn(db)
                db.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, datetime.now(timezone.utc).isoformat()),
                )
                applied_now.append(version)
    return applied_now
