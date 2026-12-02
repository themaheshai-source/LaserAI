"""Initial LaserAI database schema migration (compatible with SQLite and PostgreSQL)."""

from __future__ import annotations

from datetime import datetime, timezone
from backend.app.database import DBConnection

VERSION = "001_initial_schema"


DDL_STATEMENTS = [
    # 1. GuestSession
    """
    CREATE TABLE IF NOT EXISTS guest_sessions (
        id TEXT PRIMARY KEY,
        token_hash TEXT NOT NULL UNIQUE,
        free_responses_used INTEGER NOT NULL DEFAULT 0 CHECK (free_responses_used >= 0),
        is_blocked INTEGER NOT NULL DEFAULT 0,
        block_reason TEXT,
        is_revoked INTEGER NOT NULL DEFAULT 0,
        detected_country TEXT NOT NULL DEFAULT 'IN',
        selected_country TEXT,
        created_at TEXT NOT NULL,
        last_active_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_guest_sessions_last_active ON guest_sessions(last_active_at)",
    "CREATE INDEX IF NOT EXISTS idx_guest_sessions_expires ON guest_sessions(expires_at)",

    # 2. Conversation
    """
    CREATE TABLE IF NOT EXISTS conversations (
        id TEXT PRIMARY KEY,
        guest_session_id TEXT NOT NULL REFERENCES guest_sessions(id) ON DELETE CASCADE,
        title TEXT NOT NULL DEFAULT 'New Chat',
        model_id TEXT NOT NULL DEFAULT 'ergo',
        is_deleted INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_conversations_guest ON conversations(guest_session_id, updated_at)",

    # 3. Message
    """
    CREATE TABLE IF NOT EXISTS messages (
        id TEXT PRIMARY KEY,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        guest_session_id TEXT NOT NULL REFERENCES guest_sessions(id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
        content TEXT NOT NULL,
        model_id TEXT,
        status TEXT NOT NULL DEFAULT 'completed' CHECK (status IN ('completed', 'failed')),
        credits_charged INTEGER NOT NULL DEFAULT 0 CHECK (credits_charged >= 0),
        was_free INTEGER NOT NULL DEFAULT 0,
        idempotency_key TEXT UNIQUE,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, created_at)",

    # 4. CreditWallet
    """
    CREATE TABLE IF NOT EXISTS credit_wallets (
        id TEXT PRIMARY KEY,
        guest_session_id TEXT NOT NULL UNIQUE REFERENCES guest_sessions(id) ON DELETE CASCADE,
        balance INTEGER NOT NULL DEFAULT 0 CHECK (balance >= 0),
        total_purchased INTEGER NOT NULL DEFAULT 0 CHECK (total_purchased >= 0),
        total_consumed INTEGER NOT NULL DEFAULT 0 CHECK (total_consumed >= 0),
        total_adjusted INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL
    )
    """,

    # 5. CreditLedgerEntry (immutable ledger)
    """
    CREATE TABLE IF NOT EXISTS credit_ledger_entries (
        id TEXT PRIMARY KEY,
        wallet_id TEXT NOT NULL REFERENCES credit_wallets(id) ON DELETE CASCADE,
        guest_session_id TEXT NOT NULL REFERENCES guest_sessions(id) ON DELETE CASCADE,
        entry_type TEXT NOT NULL CHECK (entry_type IN ('purchase', 'deduction', 'refund_reversal', 'admin_adjustment')),
        delta INTEGER NOT NULL,
        balance_after INTEGER NOT NULL CHECK (balance_after >= 0),
        idempotency_key TEXT NOT NULL UNIQUE,
        reference_type TEXT,
        reference_id TEXT,
        reason TEXT,
        admin_user_id TEXT,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_ledger_guest ON credit_ledger_entries(guest_session_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_ledger_type ON credit_ledger_entries(entry_type, created_at)",

    # 6. PricingPlan
    """
    CREATE TABLE IF NOT EXISTS pricing_plans (
        id TEXT PRIMARY KEY,
        code TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        credits INTEGER NOT NULL CHECK (credits > 0),
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,

    # 7. CountryPricing
    """
    CREATE TABLE IF NOT EXISTS country_pricing (
        id TEXT PRIMARY KEY,
        plan_id TEXT NOT NULL REFERENCES pricing_plans(id) ON DELETE CASCADE,
        country_code TEXT NOT NULL,
        currency TEXT NOT NULL,
        amount_minor INTEGER NOT NULL CHECK (amount_minor > 0),
        gateway TEXT NOT NULL CHECK (gateway IN ('razorpay', 'stripe')),
        is_enabled INTEGER NOT NULL DEFAULT 0,
        is_example INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL,
        UNIQUE(plan_id, country_code)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_country_pricing_lookup ON country_pricing(country_code, is_enabled)",

    # 8. PaymentOrder
    """
    CREATE TABLE IF NOT EXISTS payment_orders (
        id TEXT PRIMARY KEY,
        guest_session_id TEXT NOT NULL REFERENCES guest_sessions(id) ON DELETE CASCADE,
        plan_id TEXT NOT NULL REFERENCES pricing_plans(id),
        country_code TEXT NOT NULL,
        currency TEXT NOT NULL,
        amount_minor INTEGER NOT NULL CHECK (amount_minor > 0),
        credits_to_grant INTEGER NOT NULL CHECK (credits_to_grant > 0),
        gateway TEXT NOT NULL CHECK (gateway IN ('razorpay', 'stripe')),
        provider_order_id TEXT NOT NULL UNIQUE,
        status TEXT NOT NULL DEFAULT 'created' CHECK (status IN ('created', 'pending', 'authorized', 'captured', 'failed', 'cancelled', 'refunded', 'disputed')),
        credits_allocated INTEGER NOT NULL DEFAULT 0,
        metadata_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_payment_orders_guest ON payment_orders(guest_session_id, created_at)",

    # 9. PaymentTransaction
    """
    CREATE TABLE IF NOT EXISTS payment_transactions (
        id TEXT PRIMARY KEY,
        order_id TEXT NOT NULL REFERENCES payment_orders(id) ON DELETE CASCADE,
        guest_session_id TEXT NOT NULL REFERENCES guest_sessions(id) ON DELETE CASCADE,
        gateway TEXT NOT NULL CHECK (gateway IN ('razorpay', 'stripe')),
        provider_order_id TEXT NOT NULL,
        provider_payment_id TEXT UNIQUE,
        amount_minor INTEGER NOT NULL CHECK (amount_minor > 0),
        currency TEXT NOT NULL,
        credits_allocated INTEGER NOT NULL DEFAULT 0 CHECK (credits_allocated >= 0),
        status TEXT NOT NULL CHECK (status IN ('pending', 'authorized', 'captured', 'failed', 'cancelled', 'refunded', 'disputed')),
        safe_error_message TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_payment_tx_guest ON payment_transactions(guest_session_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_payment_tx_status ON payment_transactions(status, created_at)",

    # 10. PaymentWebhookEvent
    """
    CREATE TABLE IF NOT EXISTS payment_webhook_events (
        id TEXT PRIMARY KEY,
        gateway TEXT NOT NULL CHECK (gateway IN ('razorpay', 'stripe')),
        provider_event_id TEXT NOT NULL UNIQUE,
        event_type TEXT NOT NULL,
        signature_valid INTEGER NOT NULL DEFAULT 0,
        processing_status TEXT NOT NULL DEFAULT 'received' CHECK (processing_status IN ('received', 'processed', 'ignored_duplicate', 'failed')),
        safe_summary TEXT,
        created_at TEXT NOT NULL,
        processed_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_webhook_created ON payment_webhook_events(created_at)",

    # 11. AdminUser
    """
    CREATE TABLE IF NOT EXISTS admin_users (
        id TEXT PRIMARY KEY,
        email TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'owner' CHECK (role IN ('owner', 'support_admin')),
        is_active INTEGER NOT NULL DEFAULT 1,
        mfa_enabled INTEGER NOT NULL DEFAULT 0,
        mfa_secret TEXT,
        failed_login_attempts INTEGER NOT NULL DEFAULT 0,
        locked_until TEXT,
        last_login_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,

    # 12. AdminSession
    """
    CREATE TABLE IF NOT EXISTS admin_sessions (
        id TEXT PRIMARY KEY,
        admin_user_id TEXT NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
        token_hash TEXT NOT NULL UNIQUE,
        csrf_token TEXT NOT NULL,
        mfa_verified INTEGER NOT NULL DEFAULT 0,
        ip_address TEXT,
        user_agent TEXT,
        is_revoked INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_admin_sessions_user ON admin_sessions(admin_user_id, is_revoked)",

    # 13. ModelConfiguration (non-secret values only)
    """
    CREATE TABLE IF NOT EXISTS model_configurations (
        id TEXT PRIMARY KEY,
        display_name TEXT NOT NULL,
        provider_key TEXT NOT NULL,
        is_enabled INTEGER NOT NULL DEFAULT 1,
        is_default INTEGER NOT NULL DEFAULT 0,
        supports_streaming INTEGER NOT NULL DEFAULT 0,
        disclosure_policy TEXT NOT NULL DEFAULT 'product_only',
        estimated_input_cost_per_1k_usd REAL NOT NULL DEFAULT 0.0005,
        estimated_output_cost_per_1k_usd REAL NOT NULL DEFAULT 0.0015,
        updated_at TEXT NOT NULL
    )
    """,

    # 14. PlatformSettings
    """
    CREATE TABLE IF NOT EXISTS platform_settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,

    # 15. UsageRecord
    """
    CREATE TABLE IF NOT EXISTS usage_records (
        id TEXT PRIMARY KEY,
        guest_session_id TEXT NOT NULL REFERENCES guest_sessions(id) ON DELETE CASCADE,
        conversation_id TEXT,
        message_id TEXT,
        model_id TEXT NOT NULL,
        provider_model_name TEXT,
        prompt_tokens INTEGER NOT NULL DEFAULT 0,
        completion_tokens INTEGER NOT NULL DEFAULT 0,
        total_tokens INTEGER NOT NULL DEFAULT 0,
        latency_ms INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL CHECK (status IN ('success', 'error', 'timeout', 'rate_limited')),
        error_code TEXT,
        estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
        credits_charged INTEGER NOT NULL DEFAULT 0,
        was_free INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_usage_created ON usage_records(created_at, status)",

    # 16. AuditLog
    """
    CREATE TABLE IF NOT EXISTS audit_logs (
        id TEXT PRIMARY KEY,
        actor_type TEXT NOT NULL CHECK (actor_type IN ('admin', 'system')),
        actor_id TEXT,
        actor_email TEXT,
        action TEXT NOT NULL,
        target_type TEXT,
        target_id TEXT,
        reason TEXT,
        details_json TEXT NOT NULL DEFAULT '{}',
        ip_address TEXT,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at)",
    "CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_logs(action, created_at)",
]


def upgrade(db: DBConnection) -> None:
    for stmt in DDL_STATEMENTS:
        db.execute(stmt)

    now = datetime.now(timezone.utc).isoformat()

    # Seed default Starter 10,000-credit plan
    existing_plan = db.fetchone("SELECT id FROM pricing_plans WHERE code = ?", ("starter_10k",))
    if not existing_plan:
        plan_id = "plan_starter_10k"
        db.execute(
            """
            INSERT INTO pricing_plans (id, code, name, description, credits, is_active, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                plan_id,
                "starter_10k",
                "Starter Credit Pack",
                "One-time credit pack of 10,000 credits (~1,000 successful Ergo responses at 10 credits/response).",
                10000,
                now,
                now,
            ),
        )
        # Regional prices: India enabled by default; US/GB are editable examples disabled until Stripe is configured
        regional_rows = [
            ("cp_in_starter", plan_id, "IN", "INR", 19900, "razorpay", 1, 0, now),
            ("cp_us_starter", plan_id, "US", "USD", 499, "stripe", 0, 1, now),
            ("cp_gb_starter", plan_id, "GB", "GBP", 399, "stripe", 0, 1, now),
        ]
        for row in regional_rows:
            db.execute(
                """
                INSERT INTO country_pricing
                (id, plan_id, country_code, currency, amount_minor, gateway, is_enabled, is_example, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                row,
            )

    # Seed default Ergo model configuration (non-secret fields only)
    existing_model = db.fetchone("SELECT id FROM model_configurations WHERE id = ?", ("ergo",))
    if not existing_model:
        db.execute(
            """
            INSERT INTO model_configurations
            (id, display_name, provider_key, is_enabled, is_default, supports_streaming, disclosure_policy,
             estimated_input_cost_per_1k_usd, estimated_output_cost_per_1k_usd, updated_at)
            VALUES (?, ?, ?, 1, 1, 0, 'product_only', 0.0005, 0.0015, ?)
            """,
            ("ergo", "Ergo", "ergo_http", now),
        )

    # Seed default platform settings
    defaults = {
        "site_name": "LaserAI",
        "logo_text": "LaserAI",
        "free_successful_responses": "5",
        "credits_per_successful_response": "10",
        "maintenance_mode": "false",
        "razorpay_enabled": "true",
        "stripe_enabled": "false",
        "guest_session_ttl_days": "30",
        "data_retention_days": "90",
    }
    for k, v in defaults.items():
        row = db.fetchone("SELECT key FROM platform_settings WHERE key = ?", (k,))
        if not row:
            db.execute(
                "INSERT INTO platform_settings (key, value, updated_at) VALUES (?, ?, ?)",
                (k, v, now),
            )
