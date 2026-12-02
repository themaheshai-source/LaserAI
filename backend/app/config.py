"""Centralized configuration and strict production validation for LaserAI."""

from __future__ import annotations

from functools import lru_cache
from typing import List

from pydantic import BaseSettings, Field, validator


WEAK_SECRET_MARKERS = (
    "replace_with",
    "changeme",
    "secret",
    "password",
    "default",
    "example",
    "test",
    "dev",
)


class Settings(BaseSettings):
    """Application settings loaded from environment variables / .env file."""

    app_env: str = Field("development", env="APP_ENV")

    public_app_url: str = Field("http://localhost:8000", env="PUBLIC_APP_URL")
    admin_app_url: str = Field("http://localhost:8001", env="ADMIN_APP_URL")
    api_base_url: str = Field("http://localhost:8000", env="API_BASE_URL")

    secret_key: str = Field("dev-only-insecure-public-secret-key-change-me", env="SECRET_KEY")
    admin_secret_key: str = Field(
        "dev-only-insecure-admin-secret-key-change-me", env="ADMIN_SECRET_KEY"
    )

    # Database: auto | supabase | sqlite | postgresql
    db_backend: str = Field("auto", env="DB_BACKEND")
    supabase_url: str = Field("", env="SUPABASE_URL")
    supabase_service_role_key: str = Field("", env="SUPABASE_SERVICE_ROLE_KEY")
    supabase_timeout_seconds: int = Field(20, env="SUPABASE_TIMEOUT_SECONDS")
    database_url: str = Field("sqlite:///./laserai_dev.db", env="DATABASE_URL")

    # End-to-End Observability Layer
    observability_enabled: bool = Field(False, env="OBSERVABILITY_ENABLED")
    observability_logs_dir: str = Field("logs", env="OBSERVABILITY_LOGS_DIR")

    trusted_proxy_ips: str = Field("", env="TRUSTED_PROXY_IPS")

    # Ergo AI Provider
    ergo_api_key: str = Field("", env="ERGO_API_KEY")
    ergo_api_base_url: str = Field("", env="ERGO_API_BASE_URL")
    ergo_model_name: str = Field("", env="ERGO_MODEL_NAME")
    ergo_timeout_seconds: int = Field(60, env="ERGO_TIMEOUT_SECONDS")
    ergo_supports_streaming: bool = Field(False, env="ERGO_SUPPORTS_STREAMING")
    ergo_estimated_input_cost_per_1k_usd: float = Field(
        0.0005, env="ERGO_ESTIMATED_INPUT_COST_PER_1K_USD"
    )
    ergo_estimated_output_cost_per_1k_usd: float = Field(
        0.0015, env="ERGO_ESTIMATED_OUTPUT_COST_PER_1K_USD"
    )
    ergo_disclosure_policy: str = Field("product_only", env="ERGO_DISCLOSURE_POLICY")

    # Razorpay
    razorpay_enabled: bool = Field(True, env="RAZORPAY_ENABLED")
    razorpay_key_id: str = Field("", env="RAZORPAY_KEY_ID")
    razorpay_key_secret: str = Field("", env="RAZORPAY_KEY_SECRET")
    razorpay_webhook_secret: str = Field("", env="RAZORPAY_WEBHOOK_SECRET")

    # Stripe (optional, disabled by default)
    stripe_enabled: bool = Field(False, env="STRIPE_ENABLED")
    stripe_publishable_key: str = Field("", env="STRIPE_PUBLISHABLE_KEY")
    stripe_secret_key: str = Field("", env="STRIPE_SECRET_KEY")
    stripe_webhook_secret: str = Field("", env="STRIPE_WEBHOOK_SECRET")

    # Admin Portal Security
    admin_allowlist_emails: str = Field("", env="ADMIN_ALLOWLIST_EMAILS")
    admin_bootstrap_email: str = Field("", env="ADMIN_BOOTSTRAP_EMAIL")
    admin_bootstrap_password: str = Field("", env="ADMIN_BOOTSTRAP_PASSWORD")
    admin_mfa_required: bool = Field(True, env="ADMIN_MFA_REQUIRED")
    admin_session_ttl_hours: int = Field(12, env="ADMIN_SESSION_TTL_HOURS")
    admin_max_login_attempts: int = Field(5, env="ADMIN_MAX_LOGIN_ATTEMPTS")
    admin_lockout_minutes: int = Field(15, env="ADMIN_LOCKOUT_MINUTES")

    # Guest & Product Defaults
    guest_session_ttl_days: int = Field(30, env="GUEST_SESSION_TTL_DAYS")
    data_retention_days: int = Field(90, env="DATA_RETENTION_DAYS")
    free_plan_inactivity_delete_days: int = Field(10, env="FREE_PLAN_INACTIVITY_DELETE_DAYS")
    retention_cleanup_interval_minutes: int = Field(360, env="RETENTION_CLEANUP_INTERVAL_MINUTES")
    free_successful_responses: int = Field(5, env="FREE_SUCCESSFUL_RESPONSES")
    credits_per_successful_response: int = Field(10, env="CREDITS_PER_SUCCESSFUL_RESPONSE")
    default_currency: str = Field("INR", env="DEFAULT_CURRENCY")

    # Rate Limiting & Caps
    rate_limit_chat_per_minute: int = Field(20, env="RATE_LIMIT_CHAT_PER_MINUTE")
    rate_limit_payment_per_minute: int = Field(10, env="RATE_LIMIT_PAYMENT_PER_MINUTE")
    rate_limit_admin_login_per_minute: int = Field(10, env="RATE_LIMIT_ADMIN_LOGIN_PER_MINUTE")
    max_request_body_bytes: int = Field(65536, env="MAX_REQUEST_BODY_BYTES")

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = False

    @validator("app_env")
    def normalize_env(cls, value: str) -> str:
        val = (value or "development").strip().lower()
        if val not in {"development", "staging", "production", "test"}:
            raise ValueError(f"Unsupported APP_ENV: {value}")
        return val

    @validator("db_backend")
    def normalize_db_backend(cls, value: str) -> str:
        val = (value or "auto").strip().lower()
        if val not in {"auto", "supabase", "sqlite", "postgresql"}:
            raise ValueError(f"Unsupported DB_BACKEND: {value}")
        return val

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def is_supabase_configured(self) -> bool:
        return bool(self.supabase_url.strip() and self.supabase_service_role_key.strip())

    @property
    def effective_db_backend(self) -> str:
        if self.db_backend == "supabase":
            return "supabase"
        if self.db_backend == "auto" and self.is_supabase_configured:
            return "supabase"
        if self.db_backend == "postgresql" or self.database_url.startswith(("postgres://", "postgresql://")):
            return "postgresql"
        return "sqlite"

    @property
    def allowlisted_admin_emails(self) -> List[str]:
        return [
            email.strip().lower()
            for email in self.admin_allowlist_emails.split(",")
            if email.strip()
        ]

    @property
    def trusted_proxy_list(self) -> List[str]:
        return [ip.strip() for ip in self.trusted_proxy_ips.split(",") if ip.strip()]

    @property
    def is_ergo_configured(self) -> bool:
        return bool(
            self.ergo_api_key.strip()
            and self.ergo_api_base_url.strip()
            and self.ergo_model_name.strip()
        )

    @property
    def is_razorpay_configured(self) -> bool:
        return bool(
            self.razorpay_enabled
            and self.razorpay_key_id.strip()
            and self.razorpay_key_secret.strip()
        )

    @property
    def is_stripe_configured(self) -> bool:
        return bool(
            self.stripe_enabled
            and self.stripe_secret_key.strip()
            and self.stripe_publishable_key.strip()
        )

    def validate_for_service(self, service_role: str = "public") -> None:
        """Enforce strict production configuration rules at startup."""
        if not self.is_production:
            return

        def _is_weak_secret(val: str) -> bool:
            v = (val or "").strip()
            if len(v) < 32:
                return True
            low = v.lower()
            return any(marker in low for marker in WEAK_SECRET_MARKERS)

        if service_role == "public":
            if _is_weak_secret(self.secret_key):
                raise ValueError(
                    "Production startup blocked: SECRET_KEY must be a strong random value (>=32 chars)."
                )
        elif service_role == "admin":
            if _is_weak_secret(self.admin_secret_key):
                raise ValueError(
                    "Production startup blocked: ADMIN_SECRET_KEY must be a strong random value (>=32 chars)."
                )
            if self.admin_secret_key == self.secret_key:
                raise ValueError(
                    "Production startup blocked: ADMIN_SECRET_KEY must differ from SECRET_KEY."
                )
            if not self.allowlisted_admin_emails:
                raise ValueError(
                    "Production startup blocked: ADMIN_ALLOWLIST_EMAILS must specify at least one authorized admin email."
                )

        if self.effective_db_backend == "sqlite":
            raise ValueError(
                "Production startup blocked: Supabase (SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY) "
                "or PostgreSQL DATABASE_URL is required in production (SQLite is for local dev only)."
            )

        if not self.public_app_url.startswith("https://"):
            raise ValueError("Production startup blocked: PUBLIC_APP_URL must use https://.")
        if service_role == "admin" and not self.admin_app_url.startswith("https://"):
            raise ValueError("Production startup blocked: ADMIN_APP_URL must use https://.")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
