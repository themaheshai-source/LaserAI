"""Pydantic schemas for Private Admin Portal API endpoints."""

from __future__ import annotations

from typing import Optional
from pydantic import BaseModel, Field


class AdminLoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=256)
    totp_code: Optional[str] = Field(default=None, max_length=12)


class AdminMfaVerifyRequest(BaseModel):
    totp_code: str = Field(..., min_length=6, max_length=12)


class AdminGuestBlockRequest(BaseModel):
    blocked: bool
    reason: str = Field(..., min_length=3, max_length=300)


class AdminCreditAdjustRequest(BaseModel):
    guest_session_id: str = Field(..., min_length=1, max_length=128)
    delta: int = Field(..., ne=0, ge=-10_000_000, le=10_000_000)
    reason: str = Field(..., min_length=5, max_length=400)
    idempotency_key: Optional[str] = Field(default=None, max_length=128)


class AdminPlanUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=120)
    description: Optional[str] = Field(default=None, max_length=500)
    credits: Optional[int] = Field(default=None, gt=0, le=10_000_000)
    is_active: Optional[bool] = None
    reason: str = Field(..., min_length=3, max_length=300)


class AdminCountryPricingRequest(BaseModel):
    plan_id: str = Field(..., min_length=1, max_length=64)
    country_code: str = Field(..., min_length=2, max_length=2)
    currency: str = Field(..., min_length=3, max_length=3)
    amount_minor: int = Field(..., gt=0, le=100_000_000)
    gateway: str = Field(..., regex="^(razorpay|stripe)$")
    is_enabled: bool = False
    is_example: bool = False
    reason: str = Field(..., min_length=3, max_length=300)


class AdminModelUpdateRequest(BaseModel):
    is_enabled: Optional[bool] = None
    supports_streaming: Optional[bool] = None
    disclosure_policy: Optional[str] = Field(
        default=None, regex="^(product_only|disclose_underlying)$"
    )
    estimated_input_cost_per_1k_usd: Optional[float] = Field(default=None, ge=0.0, le=10.0)
    estimated_output_cost_per_1k_usd: Optional[float] = Field(default=None, ge=0.0, le=10.0)
    reason: str = Field(..., min_length=3, max_length=300)


class AdminPlatformSettingsRequest(BaseModel):
    site_name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    logo_text: Optional[str] = Field(default=None, min_length=1, max_length=40)
    free_successful_responses: Optional[int] = Field(default=None, ge=0, le=1000)
    credits_per_successful_response: Optional[int] = Field(default=None, ge=1, le=10000)
    maintenance_mode: Optional[bool] = None
    razorpay_enabled: Optional[bool] = None
    stripe_enabled: Optional[bool] = None
    guest_session_ttl_days: Optional[int] = Field(default=None, ge=1, le=365)
    data_retention_days: Optional[int] = Field(default=None, ge=1, le=3650)
    reason: str = Field(..., min_length=3, max_length=300)
