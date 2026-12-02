"""Security headers, request body size limits, trusted proxy IP extraction, and in-memory rate limiting."""

from __future__ import annotations

import ipaddress
import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, List, Optional

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware


def extract_client_ip(request: Request, trusted_proxies: List[str]) -> str:
    """Extract client IP, honoring X-Forwarded-For ONLY when peer is an explicitly trusted proxy."""
    peer_ip = request.client.host if request.client else "127.0.0.1"
    if not trusted_proxies:
        return peer_ip

    peer_trusted = False
    try:
        peer_addr = ipaddress.ip_address(peer_ip)
        for entry in trusted_proxies:
            if "/" in entry:
                if peer_addr in ipaddress.ip_network(entry, strict=False):
                    peer_trusted = True
                    break
            elif peer_ip == entry:
                peer_trusted = True
                break
    except ValueError:
        peer_trusted = peer_ip in trusted_proxies

    if not peer_trusted:
        return peer_ip

    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        first_hop = xff.split(",")[0].strip()
        if first_hop:
            return first_hop
    return peer_ip


class SlidingWindowRateLimiter:
    """Thread-safe sliding window rate limiter (in-memory; Redis optional for multi-instance scale)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: Dict[str, Deque[float]] = defaultdict(deque)

    def check(self, key: str, limit: int, window_seconds: int = 60) -> bool:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            dq = self._buckets[key]
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                return False
            dq.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


rate_limiter = SlidingWindowRateLimiter()


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach strict CSP and defensive HTTP headers to every response."""

    def __init__(self, app, csp_policy: str, is_production: bool = False):
        super().__init__(app)
        self.csp_policy = csp_policy
        self.is_production = is_production

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = self.csp_policy
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if self.is_production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response


class RequestBodyLimitMiddleware(BaseHTTPMiddleware):
    """Reject oversized payloads before body parsing to mitigate DoS."""

    def __init__(self, app, max_bytes: int = 65536):
        super().__init__(app)
        self.max_bytes = max_bytes

    async def dispatch(self, request: Request, call_next):
        content_length = request.headers.get("content-length")
        if content_length and content_length.isdigit():
            if int(content_length) > self.max_bytes:
                return JSONResponse(
                    status_code=413,
                    content={"detail": "Request body exceeds maximum allowed size."},
                )
        return await call_next(request)
