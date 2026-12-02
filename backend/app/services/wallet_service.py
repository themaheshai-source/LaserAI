"""Transactional credit wallet and immutable credit ledger service."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from backend.app.database import DBConnection, DatabaseIntegrityError, DatabaseManager


class InsufficientCreditsError(Exception):
    """Raised when a wallet does not have enough credits for an operation."""


class WalletNotFoundError(Exception):
    """Raised when a guest wallet cannot be located."""


def get_wallet_for_guest(db_manager: DatabaseManager, guest_session_id: str) -> Dict[str, Any]:
    with db_manager.connection() as db:
        row = db.fetchone(
            "SELECT * FROM credit_wallets WHERE guest_session_id = ?",
            (guest_session_id,),
        )
        if not row:
            raise WalletNotFoundError(f"Wallet not found for session {guest_session_id}")
        return row


def get_ledger_for_guest(
    db_manager: DatabaseManager, guest_session_id: str, limit: int = 50
) -> List[Dict[str, Any]]:
    with db_manager.connection() as db:
        return db.fetchall(
            """
            SELECT id, entry_type, delta, balance_after, reference_type, reference_id, reason, created_at
            FROM credit_ledger_entries
            WHERE guest_session_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (guest_session_id, limit),
        )


def apply_wallet_delta_in_tx(
    db: DBConnection,
    *,
    guest_session_id: str,
    delta: int,
    entry_type: str,
    idempotency_key: str,
    reference_type: Optional[str] = None,
    reference_id: Optional[str] = None,
    reason: Optional[str] = None,
    admin_user_id: Optional[str] = None,
    allow_floor_zero: bool = False,
) -> Dict[str, Any]:
    """Atomically mutate a guest wallet and append an immutable ledger entry.

    Must be called inside an active `db_manager.transaction()` block.
    Enforces:
    - Idempotency via unique `idempotency_key`
    - Row-level lock on PostgreSQL (`FOR UPDATE`) and write serialization on SQLite
    - Non-negative balance invariant
    """
    existing = db.fetchone(
        "SELECT * FROM credit_ledger_entries WHERE idempotency_key = ?",
        (idempotency_key,),
    )
    if existing:
        wallet = db.fetchone(
            "SELECT * FROM credit_wallets WHERE guest_session_id = ?",
            (guest_session_id,),
        )
        return {"ledger_entry": existing, "wallet": wallet, "idempotent_replay": True}

    wallet = db.fetchone(
        f"SELECT * FROM credit_wallets WHERE guest_session_id = ?{db.for_update_clause()}",
        (guest_session_id,),
    )
    if not wallet:
        raise WalletNotFoundError(f"Wallet not found for guest session {guest_session_id}")

    current_balance = int(wallet["balance"])
    new_balance = current_balance + int(delta)
    effective_delta = int(delta)

    if new_balance < 0:
        if allow_floor_zero:
            effective_delta = -current_balance
            new_balance = 0
        else:
            raise InsufficientCreditsError(
                f"Insufficient credits: balance={current_balance}, requested_delta={delta}"
            )

    now = datetime.now(timezone.utc).isoformat()
    total_purchased = int(wallet["total_purchased"])
    total_consumed = int(wallet["total_consumed"])
    total_adjusted = int(wallet["total_adjusted"])

    if entry_type == "purchase" and effective_delta > 0:
        total_purchased += effective_delta
    elif entry_type == "deduction" and effective_delta < 0:
        total_consumed += abs(effective_delta)
    elif entry_type in {"admin_adjustment", "refund_reversal"}:
        total_adjusted += effective_delta

    db.execute(
        """
        UPDATE credit_wallets
        SET balance = ?, total_purchased = ?, total_consumed = ?, total_adjusted = ?, updated_at = ?
        WHERE id = ?
        """,
        (new_balance, total_purchased, total_consumed, total_adjusted, now, wallet["id"]),
    )

    entry_id = f"led_{uuid.uuid4().hex[:20]}"
    db.execute(
        """
        INSERT INTO credit_ledger_entries
        (id, wallet_id, guest_session_id, entry_type, delta, balance_after,
         idempotency_key, reference_type, reference_id, reason, admin_user_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            entry_id,
            wallet["id"],
            guest_session_id,
            entry_type,
            effective_delta,
            new_balance,
            idempotency_key,
            reference_type,
            reference_id,
            reason,
            admin_user_id,
            now,
        ),
    )

    updated_wallet = db.fetchone("SELECT * FROM credit_wallets WHERE id = ?", (wallet["id"],))
    entry = db.fetchone("SELECT * FROM credit_ledger_entries WHERE id = ?", (entry_id,))
    return {"ledger_entry": entry, "wallet": updated_wallet, "idempotent_replay": False}


def credit_wallet(
    db_manager: DatabaseManager,
    *,
    guest_session_id: str,
    amount: int,
    entry_type: str,
    idempotency_key: str,
    reference_type: Optional[str] = None,
    reference_id: Optional[str] = None,
    reason: Optional[str] = None,
    admin_user_id: Optional[str] = None,
) -> Dict[str, Any]:
    with db_manager.transaction() as db:
        return apply_wallet_delta_in_tx(
            db,
            guest_session_id=guest_session_id,
            delta=amount,
            entry_type=entry_type,
            idempotency_key=idempotency_key,
            reference_type=reference_type,
            reference_id=reference_id,
            reason=reason,
            admin_user_id=admin_user_id,
        )
