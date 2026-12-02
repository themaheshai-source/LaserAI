"""Abstract AI provider interface so LaserAI can add future models cleanly."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional


class ProviderError(Exception):
    """Structured AI provider failure (never consumes guest free responses or credits)."""

    def __init__(self, message: str, code: str = "provider_error", status_code: int = 502):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code


class ProviderNotConfiguredError(ProviderError):
    def __init__(self, message: str = "Ergo AI provider is not configured."):
        super().__init__(message, code="provider_not_configured", status_code=503)


class ProviderTimeoutError(ProviderError):
    def __init__(self, message: str = "Ergo AI provider timed out. Please try again."):
        super().__init__(message, code="timeout", status_code=504)


class ProviderRateLimitError(ProviderError):
    def __init__(self, message: str = "Ergo is currently busy. Please wait a moment and try again."):
        super().__init__(message, code="rate_limited", status_code=429)


@dataclass
class ProviderResult:
    content: str
    model_id: str
    provider_model_name: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    latency_ms: int = 0
    estimated_cost_usd: float = 0.0


class AIProvider(ABC):
    """Base interface for all chat model providers."""

    @property
    @abstractmethod
    def model_id(self) -> str:
        """Public LaserAI model identifier (e.g. 'ergo')."""

    @property
    @abstractmethod
    def supports_streaming(self) -> bool:
        """Whether this provider is configured to support streaming."""

    @abstractmethod
    def generate(
        self,
        messages: List[Dict[str, str]],
        disclosure_policy: str = "product_only",
    ) -> ProviderResult:
        """Execute a synchronous chat completion."""

    def stream_generate(
        self,
        messages: List[Dict[str, str]],
        disclosure_policy: str = "product_only",
    ) -> Iterator[str]:
        """Yield text chunks when streaming is enabled."""
        result = self.generate(messages, disclosure_policy=disclosure_policy)
        yield result.content
