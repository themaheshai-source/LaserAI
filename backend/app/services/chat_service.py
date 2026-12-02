"""Conversation persistence, 5-free-message enforcement, and 10-credit atomic Ergo chat execution.

Optimized for low-latency Supabase RPC & PostgreSQL:
- Uses cached platform settings (eliminates 6 redundant queries/turn)
- Joins guest_sessions + credit_wallets in 1 query
- Batches post-generation writes via execute_statements (1 round-trip on Supabase)
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from backend.app.database import DatabaseManager
from backend.app.observability import record_event, trace_span
from backend.app.providers.base import ProviderError
from backend.app.providers.ergo import get_ergo_provider
from backend.app.services.settings_service import get_platform_settings_map
from backend.app.services.wallet_service import apply_wallet_delta_in_tx


class UpgradeRequiredError(Exception):
    """Raised when guest has exhausted free messages and has insufficient credits."""

    def __init__(self, free_limit: int, free_used: int, balance: int, cost_per_response: int):
        self.free_limit = free_limit
        self.free_used = free_used
        self.balance = balance
        self.cost_per_response = cost_per_response
        if free_used >= free_limit and balance < cost_per_response:
            msg = (
                f"You've used all {free_limit} free messages. "
                "Upgrade to LaserAI to continue chatting with Ergo."
                if balance == 0
                else f"You need at least {cost_per_response} credits to continue chatting with Ergo."
            )
        else:
            msg = "Upgrade to LaserAI to continue chatting with Ergo."
        super().__init__(msg)
        self.user_message = msg


class MaintenanceModeError(Exception):
    """Raised when public chat is temporarily paused by platform settings."""


class ConversationNotFoundError(Exception):
    """Raised when conversation does not exist or does not belong to this guest."""


def list_conversations(db_manager: DatabaseManager, guest_session_id: str) -> List[Dict[str, Any]]:
    with db_manager.connection() as db:
        return db.fetchall(
            """
            SELECT id, title, model_id, created_at, updated_at
            FROM conversations
            WHERE guest_session_id = ? AND is_deleted = 0
            ORDER BY updated_at DESC
            LIMIT 100
            """,
            (guest_session_id,),
        )


def create_conversation(
    db_manager: DatabaseManager,
    guest_session_id: str,
    title: str = "New Chat",
    model_id: str = "ergo",
) -> Dict[str, Any]:
    conv_id = f"conv_{uuid.uuid4().hex[:20]}"
    now = datetime.now(timezone.utc).isoformat()
    clean_title = (title or "New Chat").strip()[:120] or "New Chat"
    with db_manager.transaction() as db:
        db.execute(
            """
            INSERT INTO conversations (id, guest_session_id, title, model_id, is_deleted, created_at, updated_at)
            VALUES (?, ?, ?, ?, 0, ?, ?)
            """,
            (conv_id, guest_session_id, clean_title, model_id, now, now),
        )
    return {
        "id": conv_id,
        "title": clean_title,
        "model_id": model_id,
        "created_at": now,
        "updated_at": now,
    }


def get_conversation_with_messages(
    db_manager: DatabaseManager, guest_session_id: str, conversation_id: str
) -> Dict[str, Any]:
    with db_manager.connection() as db:
        conv = db.fetchone(
            """
            SELECT id, title, model_id, created_at, updated_at
            FROM conversations
            WHERE id = ? AND guest_session_id = ? AND is_deleted = 0
            """,
            (conversation_id, guest_session_id),
        )
        if not conv:
            raise ConversationNotFoundError("Conversation not found.")
        msgs = db.fetchall(
            """
            SELECT id, role, content, model_id, status, credits_charged, was_free, created_at
            FROM messages
            WHERE conversation_id = ? AND guest_session_id = ?
            ORDER BY created_at ASC
            """,
            (conversation_id, guest_session_id),
        )
        conv["messages"] = msgs
        return conv


def rename_conversation(
    db_manager: DatabaseManager, guest_session_id: str, conversation_id: str, title: str
) -> Dict[str, Any]:
    clean_title = title.strip()[:120]
    now = datetime.now(timezone.utc).isoformat()
    with db_manager.transaction() as db:
        conv = db.fetchone(
            "SELECT id, model_id, created_at FROM conversations WHERE id = ? AND guest_session_id = ? AND is_deleted = 0",
            (conversation_id, guest_session_id),
        )
        if not conv:
            raise ConversationNotFoundError("Conversation not found.")
        db.execute(
            "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
            (clean_title, now, conversation_id),
        )
    return {
        "id": conversation_id,
        "title": clean_title,
        "model_id": conv["model_id"],
        "created_at": conv["created_at"],
        "updated_at": now,
    }


def delete_conversation(
    db_manager: DatabaseManager, guest_session_id: str, conversation_id: str
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with db_manager.transaction() as db:
        conv = db.fetchone(
            "SELECT id FROM conversations WHERE id = ? AND guest_session_id = ? AND is_deleted = 0",
            (conversation_id, guest_session_id),
        )
        if not conv:
            raise ConversationNotFoundError("Conversation not found.")
        db.execute(
            "UPDATE conversations SET is_deleted = 1, updated_at = ? WHERE id = ?",
            (now, conversation_id),
        )


def send_chat_message(
    db_manager: DatabaseManager,
    *,
    guest_session_id: str,
    user_message: str,
    conversation_id: Optional[str] = None,
    model_id: str = "ergo",
    idempotency_key: Optional[str] = None,
    regenerate: bool = False,
) -> Dict[str, Any]:
    """Execute a full chat turn with strict allowance/credit enforcement and minimal DB round-trips."""
    caller_supplied_idem = bool((idempotency_key or "").strip())
    req_idem = (idempotency_key or "").strip() or f"chat_{uuid.uuid4().hex}"
    clean_text = user_message.strip()

    # Phase 1: Validation, allowance check, and user-message persistence
    with db_manager.transaction() as db:
        pset = get_platform_settings_map(db)
        if pset.get("maintenance_mode", "false").lower() == "true":
            raise MaintenanceModeError(
                "LaserAI is currently undergoing scheduled maintenance. Please check back shortly."
            )

        free_limit = int(pset.get("free_successful_responses", 5))
        credit_cost = int(pset.get("credits_per_successful_response", 10))

        # Single JOIN query for guest + wallet
        gw = db.fetchone(
            f"""
            SELECT g.id, g.free_responses_used, w.balance
            FROM guest_sessions g
            JOIN credit_wallets w ON w.guest_session_id = g.id
            WHERE g.id = ?{db.for_update_clause()}
            """,
            (guest_session_id,),
        )
        free_used = int(gw["free_responses_used"])
        balance = int(gw["balance"])

        # Only check idempotency replay if caller actually supplied a key
        if caller_supplied_idem:
            existing_msg = db.fetchone(
                "SELECT * FROM messages WHERE idempotency_key = ? AND guest_session_id = ?",
                (req_idem, guest_session_id),
            )
            if existing_msg:
                return {
                    "conversation_id": existing_msg["conversation_id"],
                    "assistant_message": existing_msg,
                    "free_responses_used": free_used,
                    "free_responses_remaining": max(0, free_limit - free_used),
                    "credit_balance": balance,
                    "idempotent_replay": True,
                }

        if free_used >= free_limit and balance < credit_cost:
            record_event(
                layer="service",
                component="chat_service",
                action="allowance.upgrade_required",
                status="warning",
                details={"free_used": free_used, "balance": balance},
            )
            raise UpgradeRequiredError(free_limit, free_used, balance, credit_cost)

        model_cfg = db.fetchone(
            "SELECT id, disclosure_policy FROM model_configurations WHERE id = ? AND is_enabled = 1",
            (model_id,),
        )
        if not model_cfg:
            raise ProviderError(
                f"Model '{model_id}' is not available.", code="model_unavailable", status_code=400
            )
        disclosure_policy = model_cfg["disclosure_policy"]

        now = datetime.now(timezone.utc).isoformat()
        phase1_writes = []
        history_rows: List[Dict[str, Any]] = []

        if conversation_id:
            conv = db.fetchone(
                "SELECT id, title FROM conversations WHERE id = ? AND guest_session_id = ? AND is_deleted = 0",
                (conversation_id, guest_session_id),
            )
            if not conv:
                raise ConversationNotFoundError("Conversation not found.")
            active_conv_id = conv["id"]
            history_rows = db.fetchall(
                """
                SELECT role, content FROM messages
                WHERE conversation_id = ? AND guest_session_id = ? AND status = 'completed'
                ORDER BY created_at ASC
                LIMIT 30
                """,
                (active_conv_id, guest_session_id),
            )
            if not regenerate and conv["title"] == "New Chat":
                auto_title = clean_text[:60] + ("..." if len(clean_text) > 60 else "")
                phase1_writes.append(
                    ("UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?", (auto_title, now, active_conv_id))
                )
        else:
            active_conv_id = f"conv_{uuid.uuid4().hex[:20]}"
            auto_title = clean_text[:60] + ("..." if len(clean_text) > 60 else "")
            phase1_writes.append(
                (
                    """
                    INSERT INTO conversations (id, guest_session_id, title, model_id, is_deleted, created_at, updated_at)
                    VALUES (?, ?, ?, ?, 0, ?, ?)
                    """,
                    (active_conv_id, guest_session_id, auto_title or "New Chat", model_id, now, now),
                )
            )

        if not regenerate:
            user_msg_id = f"msg_{uuid.uuid4().hex[:20]}"
            phase1_writes.append(
                (
                    """
                    INSERT INTO messages
                    (id, conversation_id, guest_session_id, role, content, model_id, status, credits_charged, was_free, created_at)
                    VALUES (?, ?, ?, 'user', ?, ?, 'completed', 0, 0, ?)
                    """,
                    (user_msg_id, active_conv_id, guest_session_id, clean_text, model_id, now),
                )
            )
            prompt_messages = history_rows + [{"role": "user", "content": clean_text}]
        else:
            prompt_messages = history_rows if history_rows else [{"role": "user", "content": clean_text}]

        if phase1_writes:
            db.execute_statements(phase1_writes)

    # Phase 2: Invoke Ergo AI provider outside DB lock
    provider = get_ergo_provider()
    try:
        with trace_span(
            layer="ai_provider",
            component="ergo",
            action="generate",
            details={"model_id": model_id, "message_count": len(prompt_messages)},
        ):
            result = provider.generate(prompt_messages, disclosure_policy=disclosure_policy)
    except ProviderError as exc:
        with db_manager.transaction() as db:
            db.execute(
                """
                INSERT INTO usage_records
                (id, guest_session_id, conversation_id, message_id, model_id, provider_model_name,
                 prompt_tokens, completion_tokens, total_tokens, latency_ms, status, error_code,
                 estimated_cost_usd, credits_charged, was_free, created_at)
                VALUES (?, ?, ?, NULL, ?, NULL, 0, 0, 0, 0, ?, ?, 0.0, 0, 0, ?)
                """,
                (
                    f"usg_{uuid.uuid4().hex[:20]}",
                    guest_session_id,
                    active_conv_id,
                    model_id,
                    "timeout" if exc.code == "timeout" else ("rate_limited" if exc.code == "rate_limited" else "error"),
                    exc.code,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
        raise

    # Phase 3: Atomic commit of assistant response + free counter OR credit deduction
    with db_manager.transaction() as db:
        gw = db.fetchone(
            f"""
            SELECT g.id, g.free_responses_used, w.balance
            FROM guest_sessions g
            JOIN credit_wallets w ON w.guest_session_id = g.id
            WHERE g.id = ?{db.for_update_clause()}
            """,
            (guest_session_id,),
        )
        free_used = int(gw["free_responses_used"])
        balance = int(gw["balance"])

        if caller_supplied_idem:
            existing_msg = db.fetchone(
                "SELECT * FROM messages WHERE idempotency_key = ? AND guest_session_id = ?",
                (req_idem, guest_session_id),
            )
            if existing_msg:
                return {
                    "conversation_id": existing_msg["conversation_id"],
                    "assistant_message": existing_msg,
                    "free_responses_used": free_used,
                    "free_responses_remaining": max(0, free_limit - free_used),
                    "credit_balance": balance,
                    "idempotent_replay": True,
                }

        now_commit = datetime.now(timezone.utc).isoformat()
        assistant_msg_id = f"msg_{uuid.uuid4().hex[:20]}"
        phase3_writes = []

        if free_used < free_limit:
            was_free = 1
            credits_charged = 0
            new_free_used = free_used + 1
            new_balance = balance
            phase3_writes.append(
                (
                    "UPDATE guest_sessions SET free_responses_used = ?, last_active_at = ? WHERE id = ?",
                    (new_free_used, now_commit, guest_session_id),
                )
            )
        elif balance >= credit_cost:
            was_free = 0
            credits_charged = credit_cost
            new_free_used = free_used
            res = apply_wallet_delta_in_tx(
                db,
                guest_session_id=guest_session_id,
                delta=-credit_cost,
                entry_type="deduction",
                idempotency_key=f"deduct:{req_idem}",
                reference_type="message",
                reference_id=assistant_msg_id,
                reason=f"Ergo AI response ({credit_cost} credits)",
            )
            new_balance = int(res["wallet"]["balance"])
        else:
            raise UpgradeRequiredError(free_limit, free_used, balance, credit_cost)

        phase3_writes.append(
            (
                """
                INSERT INTO messages
                (id, conversation_id, guest_session_id, role, content, model_id, status,
                 credits_charged, was_free, idempotency_key, created_at)
                VALUES (?, ?, ?, 'assistant', ?, ?, 'completed', ?, ?, ?, ?)
                """,
                (
                    assistant_msg_id,
                    active_conv_id,
                    guest_session_id,
                    result.content,
                    model_id,
                    credits_charged,
                    was_free,
                    req_idem,
                    now_commit,
                ),
            )
        )
        phase3_writes.append(
            ("UPDATE conversations SET updated_at = ? WHERE id = ?", (now_commit, active_conv_id))
        )
        phase3_writes.append(
            (
                """
                INSERT INTO usage_records
                (id, guest_session_id, conversation_id, message_id, model_id, provider_model_name,
                 prompt_tokens, completion_tokens, total_tokens, latency_ms, status, error_code,
                 estimated_cost_usd, credits_charged, was_free, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'success', NULL, ?, ?, ?, ?)
                """,
                (
                    f"usg_{uuid.uuid4().hex[:20]}",
                    guest_session_id,
                    active_conv_id,
                    assistant_msg_id,
                    model_id,
                    result.provider_model_name,
                    result.prompt_tokens,
                    result.completion_tokens,
                    result.total_tokens,
                    result.latency_ms,
                    result.estimated_cost_usd,
                    credits_charged,
                    was_free,
                    now_commit,
                ),
            )
        )
        db.execute_statements(phase3_writes)

    assistant_msg = {
        "id": assistant_msg_id,
        "conversation_id": active_conv_id,
        "guest_session_id": guest_session_id,
        "role": "assistant",
        "content": result.content,
        "model_id": model_id,
        "status": "completed",
        "credits_charged": credits_charged,
        "was_free": was_free,
        "idempotency_key": req_idem,
        "created_at": now_commit,
    }

    return {
        "conversation_id": active_conv_id,
        "assistant_message": assistant_msg,
        "free_responses_used": new_free_used,
        "free_responses_remaining": max(0, free_limit - new_free_used),
        "credit_balance": new_balance,
        "credits_charged": credits_charged,
        "was_free": bool(was_free),
        "idempotent_replay": False,
    }
