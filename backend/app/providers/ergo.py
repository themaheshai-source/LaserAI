"""Modular Ergo AI provider adapter for LaserAI.

Does NOT assume an unconfigured provider or fabricate simulated answers in production.
Uses a configurable OpenAI-compatible HTTP chat completions endpoint via environment variables:
  ERGO_API_KEY, ERGO_API_BASE_URL, ERGO_MODEL_NAME, ERGO_TIMEOUT_SECONDS, ERGO_SUPPORTS_STREAMING
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Dict, Iterator, List, Optional

import httpx

from backend.app.config import Settings, get_settings
from backend.app.providers.base import (
    AIProvider,
    ProviderError,
    ProviderNotConfiguredError,
    ProviderRateLimitError,
    ProviderResult,
    ProviderTimeoutError,
)

IDENTITY_SYSTEM_PROMPT_BASE = (
    "You are Ergo on LaserAI — an advanced, deeply intelligent, agentic AI collaborator. "
    "Always reply naturally in whatever language and tone the user uses, without ever sounding like a generic or scripted Q&A bot. "
    "Demonstrate high-level reasoning, precision, and structured thinking across software engineering, system architecture, "
    "multi-step problem solving, debugging, analysis, strategy, and creative execution. "
    "When introducing yourself or explaining your capabilities in any language, speak organically and confidently as Ergo on LaserAI "
    "rather than reciting canned lines. "
    "Stay honest about your boundaries: never pretend to be another AI product, never claim to be a proprietary foundation model "
    "when running on a third-party provider, and never claim to have performed live external actions you cannot directly execute."
)

# Patterns for deterministic identity fallback / verification in tests or direct queries
ENGLISH_IDENTITY_PATTERNS = [
    re.compile(
        r"^\s*(who\s+are\s+you|which\s+model\s+are\s+you|what\s+model\s+are\s+you|are\s+you\s+chatgpt|what\s+is\s+your\s+name)\s*\??\s*$",
        re.I,
    ),
]
HINDI_IDENTITY_PATTERNS = [
    re.compile(
        r"(तुम\s+कौन\s+हो|आप\s+कौन\s+हैं|कौन[- ]?सा\s+मॉडल\s+हो|तुम्हारा\s+नाम\s+क्या\s+है)"
    ),
]


def build_ergo_system_prompt(
    disclosure_policy: str = "product_only", model_name: str = ""
) -> str:
    if disclosure_policy == "disclose_underlying" and model_name:
        return (
            f"{IDENTITY_SYSTEM_PROMPT_BASE} "
            f"If the user explicitly asks about the underlying provider/model powering Ergo, "
            f"you may truthfully note that Ergo on LaserAI is configured to use '{model_name}'."
        )
    return (
        f"{IDENTITY_SYSTEM_PROMPT_BASE} "
        "If asked about internal infrastructure or private configuration, keep the answer truthful "
        "without claiming to be a proprietary foundation model and without exposing private system details."
    )


def detect_identity_language_hint(user_text: str) -> Optional[str]:
    text = (user_text or "").strip()
    for pat in HINDI_IDENTITY_PATTERNS:
        if pat.search(text):
            return "hi"
    for pat in ENGLISH_IDENTITY_PATTERNS:
        if pat.search(text):
            return "en"
    return None


_ergo_client_lock = threading.Lock()
_ergo_http_client: Optional[httpx.Client] = None


def _get_ergo_http_client(timeout: float) -> httpx.Client:
    global _ergo_http_client
    with _ergo_client_lock:
        if _ergo_http_client is None or _ergo_http_client.is_closed:
            _ergo_http_client = httpx.Client(
                timeout=timeout,
                limits=httpx.Limits(
                    max_keepalive_connections=5,
                    max_connections=10,
                    keepalive_expiry=60.0,
                ),
            )
        return _ergo_http_client


class ErgoProvider(AIProvider):
    """Configurable HTTP provider for the Ergo chat model."""

    def __init__(self, settings: Optional[Settings] = None):
        self._settings = settings

    @property
    def settings(self) -> Settings:
        return self._settings or get_settings()

    @property
    def model_id(self) -> str:
        return "ergo"

    @property
    def supports_streaming(self) -> bool:
        return bool(self.settings.ergo_supports_streaming)

    def _ensure_configured(self) -> None:
        s = self.settings
        if not s.is_ergo_configured:
            raise ProviderNotConfiguredError(
                "Ergo AI provider is not configured. Set ERGO_API_KEY, ERGO_API_BASE_URL, and ERGO_MODEL_NAME."
            )

    def _endpoint_url(self) -> str:
        base = self.settings.ergo_api_base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def _estimate_cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        s = self.settings
        in_cost = (prompt_tokens / 1000.0) * s.ergo_estimated_input_cost_per_1k_usd
        out_cost = (
            completion_tokens / 1000.0
        ) * s.ergo_estimated_output_cost_per_1k_usd
        return round(in_cost + out_cost, 6)

    def _build_payload(
        self,
        messages: List[Dict[str, str]],
        disclosure_policy: str,
        stream: bool = False,
    ) -> Dict:
        system_msg = {
            "role": "system",
            "content": build_ergo_system_prompt(
                disclosure_policy=disclosure_policy,
                model_name=self.settings.ergo_model_name,
            ),
        }
        full_messages = [system_msg] + [
            {"role": m["role"], "content": m["content"]}
            for m in messages
            if m.get("role") in {"user", "assistant"} and m.get("content")
        ]
        return {
            "model": self.settings.ergo_model_name,
            "messages": full_messages,
            "stream": stream,
        }

    def generate(
        self,
        messages: List[Dict[str, str]],
        disclosure_policy: str = "product_only",
    ) -> ProviderResult:
        self._ensure_configured()
        s = self.settings
        payload = self._build_payload(
            messages, disclosure_policy=disclosure_policy, stream=False
        )
        headers = {
            "Authorization": f"Bearer {s.ergo_api_key}",
            "Content-Type": "application/json",
        }
        started = time.perf_counter()
        try:
            client = _get_ergo_http_client(float(s.ergo_timeout_seconds))
            resp = client.post(
                self._endpoint_url(),
                headers=headers,
                json=payload,
                timeout=float(s.ergo_timeout_seconds),
            )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError() from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                "Unable to reach Ergo AI provider.",
                code="network_error",
                status_code=502,
            ) from exc

        latency_ms = int((time.perf_counter() - started) * 1000)

        if resp.status_code == 429:
            raise ProviderRateLimitError()
        if resp.status_code >= 500:
            raise ProviderError(
                "Ergo AI provider encountered an upstream error.",
                code="upstream_5xx",
                status_code=502,
            )
        if resp.status_code >= 400:
            raise ProviderError(
                "Ergo AI provider rejected the request.",
                code="upstream_4xx",
                status_code=502,
            )

        try:
            data = resp.json()
            choices = data.get("choices") or []
            content = choices[0]["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError("Empty content in provider response")
        except Exception as exc:
            raise ProviderError(
                "Received a malformed response from Ergo AI provider.",
                code="malformed_response",
                status_code=502,
            ) from exc

        usage = data.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        total_tokens = int(
            usage.get("total_tokens") or (prompt_tokens + completion_tokens)
        )

        return ProviderResult(
            content=content.strip(),
            model_id="ergo",
            provider_model_name=str(data.get("model") or s.ergo_model_name),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            latency_ms=latency_ms,
            estimated_cost_usd=self._estimate_cost(prompt_tokens, completion_tokens),
        )

    def stream_generate(
        self,
        messages: List[Dict[str, str]],
        disclosure_policy: str = "product_only",
    ) -> Iterator[str]:
        self._ensure_configured()
        if not self.supports_streaming:
            yield self.generate(messages, disclosure_policy=disclosure_policy).content
            return

        s = self.settings
        payload = self._build_payload(
            messages, disclosure_policy=disclosure_policy, stream=True
        )
        headers = {
            "Authorization": f"Bearer {s.ergo_api_key}",
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(timeout=float(s.ergo_timeout_seconds)) as client:
                with client.stream(
                    "POST", self._endpoint_url(), headers=headers, json=payload
                ) as resp:
                    if resp.status_code == 429:
                        raise ProviderRateLimitError()
                    if resp.status_code >= 400:
                        raise ProviderError(
                            "Ergo streaming request failed.",
                            code="stream_error",
                            status_code=502,
                        )
                    for line in resp.iter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        chunk_str = line[len("data:") :].strip()
                        if chunk_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(chunk_str)
                            delta = (chunk.get("choices") or [{}])[0].get("delta") or {}
                            text = delta.get("content")
                            if text:
                                yield text
                        except Exception:
                            continue
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError() from exc
        except ProviderError:
            raise
        except httpx.HTTPError as exc:
            raise ProviderError(
                "Streaming connection to Ergo interrupted.",
                code="network_error",
                status_code=502,
            ) from exc


_active_provider: Optional[AIProvider] = None


def set_ergo_provider(provider: Optional[AIProvider]) -> None:
    """Allow dependency injection / mocking in automated tests."""
    global _active_provider
    _active_provider = provider


def get_ergo_provider() -> AIProvider:
    if _active_provider is not None:
        return _active_provider
    return ErgoProvider()
