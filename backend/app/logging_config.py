"""Structured JSON logging with automatic redaction of secrets, cookies, and sensitive headers."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict


SENSITIVE_KEY_PATTERN = re.compile(
    r"(secret|password|passwd|token|api_key|apikey|authorization|cookie|set-cookie|"
    r"signature|card|cvv|pan|private_key|webhook_secret|totp)",
    re.IGNORECASE,
)

BEARER_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
KEY_VALUE_SECRET_PATTERN = re.compile(
    r"((?:api[_-]?key|secret|password|token|authorization|cookie)\s*[:=]\s*)([^\s,;\"']+)",
    re.IGNORECASE,
)


def redact_value(value: Any) -> Any:
    """Recursively redact sensitive keys and token patterns."""
    if isinstance(value, dict):
        sanitized: Dict[str, Any] = {}
        for k, v in value.items():
            if SENSITIVE_KEY_PATTERN.search(str(k)):
                sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = redact_value(v)
        return sanitized
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, str):
        text = BEARER_PATTERN.sub(r"\1[REDACTED]", value)
        text = KEY_VALUE_SECRET_PATTERN.sub(r"\1[REDACTED]", text)
        return text
    return value


class RedactingJSONFormatter(logging.Formatter):
    """Formats log records as single-line JSON with sensitive data redacted."""

    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_value(record.getMessage()),
        }
        extra_data = getattr(record, "extra_data", None)
        if isinstance(extra_data, dict):
            payload["data"] = redact_value(extra_data)
        if record.exc_info:
            payload["exception"] = redact_value(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


def configure_logging(service_name: str = "laserai") -> logging.Logger:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(RedactingJSONFormatter())
        root.addHandler(handler)
    else:
        for h in root.handlers:
            h.setFormatter(RedactingJSONFormatter())
    return logging.getLogger(service_name)
