"""Pydantic schemas for Public User App API endpoints."""

from __future__ import annotations

from typing import List, Optional
from pydantic import BaseModel, Field


class ConversationCreateRequest(BaseModel):
    title: Optional[str] = Field(default="New Chat", max_length=120)
    model_id: str = Field(default="ergo", max_length=50)


class ConversationRenameRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)


class ChatRequest(BaseModel):
    conversation_id: Optional[str] = None
    message: str = Field(..., min_length=1, max_length=12000)
    model_id: str = Field(default="ergo", max_length=50)
    idempotency_key: Optional[str] = Field(default=None, max_length=128)
    regenerate: bool = False


class CountrySelectRequest(BaseModel):
    country_code: str = Field(..., min_length=2, max_length=2)


class RazorpayOrderRequest(BaseModel):
    plan_code: str = Field(..., min_length=1, max_length=64)
    country_code: Optional[str] = Field(default=None, min_length=2, max_length=2)
    # Note: client-supplied amount/currency are deliberately NOT accepted.


class RazorpayVerifyRequest(BaseModel):
    razorpay_order_id: str = Field(..., min_length=1, max_length=128)
    razorpay_payment_id: str = Field(..., min_length=1, max_length=128)
    razorpay_signature: str = Field(..., min_length=1, max_length=256)


class StripeCheckoutRequest(BaseModel):
    plan_code: str = Field(..., min_length=1, max_length=64)
    country_code: Optional[str] = Field(default=None, min_length=2, max_length=2)
