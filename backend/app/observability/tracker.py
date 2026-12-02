"""Advanced End-to-End Observability Engine for LaserAI.

Tracks every layer of the platform (HTTP, Auth/Security, Business Services, Database/Supabase,
Ergo AI Provider, Payment Gateways) with shared trace IDs, redacts all secrets automatically,
and writes a self-contained diagnostic ZIP archive into `logs/` when each run stops.

Activate in .env:
    OBSERVABILITY_ENABLED=true
    OBSERVABILITY_LOGS_DIR=logs
"""

from __future__ import annotations

import atexit
import contextvars
import json
import os
import shutil
import threading
import time
import traceback
import uuid
import zipfile
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware

from backend.app.logging_config import redact_value

_trace_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("laserai_trace_id", default="")
_req_meta_var: contextvars.ContextVar[Dict[str, Any]] = contextvars.ContextVar("laserai_req_meta", default={})


def get_trace_id() -> str:
    return _trace_id_var.get() or "bg-system"


class ObservabilityManager:
    """Captures structured multi-layer traces and archives each run as a ZIP on shutdown."""

    def __init__(self, service_name: str, enabled: bool, logs_dir: str = "logs"):
        self.service_name = service_name
        self.enabled = bool(enabled)
        self.logs_dir = logs_dir or "logs"
        self.run_id = f"{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        self.started_at = datetime.now(timezone.utc).isoformat()
        self._lock = threading.Lock()
        self._finalized = False
        self._last_zip_path: Optional[str] = None

        # Live diagnostic counters
        self._total_events = 0
        self._total_requests = 0
        self._layer_counts: Counter = Counter()
        self._layer_errors: Counter = Counter()
        self._status_codes: Counter = Counter()
        self._slowest_http: List[Dict[str, Any]] = []
        self._slowest_db: List[Dict[str, Any]] = []
        self._recent_errors: List[Dict[str, Any]] = []

        self.run_dir: Optional[str] = None
        if self.enabled:
            os.makedirs(self.logs_dir, exist_ok=True)
            self.run_dir = os.path.join(self.logs_dir, f".active_{self.service_name}_{self.run_id}")
            os.makedirs(self.run_dir, exist_ok=True)
            atexit.register(self.finalize_and_zip)
            self.record_event(
                layer="system",
                component="observability",
                action="run.started",
                status="ok",
                details={"service": self.service_name, "run_id": self.run_id},
            )

    def record_event(
        self,
        *,
        layer: str,
        component: str,
        action: str,
        status: str = "ok",
        duration_ms: float = 0.0,
        details: Optional[Dict[str, Any]] = None,
        error: Optional[BaseException] = None,
    ) -> None:
        if not self.enabled or not self.run_dir:
            return

        now_iso = datetime.now(timezone.utc).isoformat()
        trace_id = get_trace_id()
        req_meta = _req_meta_var.get() or {}

        err_payload: Optional[Dict[str, Any]] = None
        if error is not None:
            tb_frames = traceback.extract_tb(error.__traceback__) if error.__traceback__ else []
            origin = f"{tb_frames[-1].filename}:{tb_frames[-1].lineno} ({tb_frames[-1].name})" if tb_frames else "unknown"
            err_payload = {
                "type": type(error).__name__,
                "message": redact_value(str(error)),
                "origin": origin,
                "traceback": redact_value("".join(traceback.format_exception(type(error), error, error.__traceback__))),
            }

        event: Dict[str, Any] = {
            "ts": now_iso,
            "run_id": self.run_id,
            "service": self.service_name,
            "trace_id": trace_id,
            "layer": layer,
            "component": component,
            "action": action,
            "status": status,
            "duration_ms": round(float(duration_ms), 2),
            "request": redact_value(req_meta) if req_meta else None,
            "details": redact_value(details or {}),
            "error": err_payload,
        }

        with self._lock:
            if self._finalized:
                return
            self._total_events += 1
            self._layer_counts[layer] += 1
            if status == "error" or error is not None:
                self._layer_errors[layer] += 1
                self._recent_errors.append(
                    {
                        "ts": now_iso,
                        "trace_id": trace_id,
                        "layer": layer,
                        "component": component,
                        "action": action,
                        "error_type": err_payload["type"] if err_payload else "LogicalError",
                        "message": err_payload["message"] if err_payload else str((details or {}).get("error") or action),
                        "origin": err_payload["origin"] if err_payload else f"{layer}.{component}",
                    }
                )
                self._recent_errors = self._recent_errors[-100:]

            if layer == "http" and action == "request.completed":
                self._total_requests += 1
                code = str((details or {}).get("status_code", "unknown"))
                self._status_codes[code] += 1
                self._slowest_http.append(
                    {
                        "trace_id": trace_id,
                        "method": (details or {}).get("method"),
                        "path": (details or {}).get("path"),
                        "status_code": (details or {}).get("status_code"),
                        "duration_ms": round(float(duration_ms), 2),
                    }
                )
                self._slowest_http.sort(key=lambda x: x["duration_ms"], reverse=True)
                self._slowest_http = self._slowest_http[:20]

            if layer == "database" and action in {"query.execute", "transaction.commit", "transaction.rollback"}:
                self._slowest_db.append(
                    {
                        "trace_id": trace_id,
                        "dialect": (details or {}).get("dialect"),
                        "op": (details or {}).get("op"),
                        "duration_ms": round(float(duration_ms), 2),
                        "status": status,
                    }
                )
                self._slowest_db.sort(key=lambda x: x["duration_ms"], reverse=True)
                self._slowest_db = self._slowest_db[:20]

            # Append JSONL event
            with open(os.path.join(self.run_dir, "events.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(event, default=str) + "\n")

            # Append human-readable timeline line
            err_suffix = f" | ERR={err_payload['type']}: {err_payload['message']}" if err_payload else ""
            line = (
                f"[{now_iso}] [{trace_id[:8]}] [{layer.upper():11}] "
                f"{component}.{action} -> {status.upper()} ({duration_ms:.1f}ms){err_suffix}\n"
            )
            with open(os.path.join(self.run_dir, "trace.log"), "a", encoding="utf-8") as f:
                f.write(line)

            # Append dedicated errors file for instant root-cause debugging
            if status == "error" or error is not None:
                with open(os.path.join(self.run_dir, "errors.jsonl"), "a", encoding="utf-8") as f:
                    f.write(json.dumps(event, default=str) + "\n")

    @contextmanager
    def span(
        self,
        *,
        layer: str,
        component: str,
        action: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> Iterator[Dict[str, Any]]:
        """Context manager measuring duration and capturing any exception in this layer."""
        meta = dict(details or {})
        if not self.enabled:
            yield meta
            return
        started = time.perf_counter()
        try:
            yield meta
            elapsed = (time.perf_counter() - started) * 1000.0
            self.record_event(
                layer=layer,
                component=component,
                action=action,
                status="ok",
                duration_ms=elapsed,
                details=meta,
            )
        except Exception as exc:
            elapsed = (time.perf_counter() - started) * 1000.0
            self.record_event(
                layer=layer,
                component=component,
                action=action,
                status="error",
                duration_ms=elapsed,
                details=meta,
                error=exc,
            )
            raise

    def build_summary(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "service": self.service_name,
                "run_id": self.run_id,
                "enabled": self.enabled,
                "started_at": self.started_at,
                "snapshot_at": datetime.now(timezone.utc).isoformat(),
                "total_events": self._total_events,
                "total_http_requests": self._total_requests,
                "events_by_layer": dict(self._layer_counts),
                "errors_by_layer": dict(self._layer_errors),
                "http_status_codes": dict(self._status_codes),
                "slowest_http_requests": list(self._slowest_http[:10]),
                "slowest_database_ops": list(self._slowest_db[:10]),
                "recent_errors": list(self._recent_errors[-25:]),
            }

    def _build_markdown_report(self, summary: Dict[str, Any]) -> str:
        lines = [
            f"# LaserAI Observability Diagnostic Report — {self.service_name}",
            "",
            f"- **Run ID:** `{self.run_id}`",
            f"- **Started (UTC):** `{self.started_at}`",
            f"- **Stopped (UTC):** `{summary['snapshot_at']}`",
            f"- **Total Tracked Events:** `{summary['total_events']}`",
            f"- **Total HTTP Requests:** `{summary['total_http_requests']}`",
            "",
            "## Layer Health Breakdown",
            "",
            "| Layer | Total Events | Errors | Status |",
            "| :--- | :---: | :---: | :--- |",
        ]
        all_layers = sorted(set(summary["events_by_layer"].keys()) | set(summary["errors_by_layer"].keys()))
        for layer in all_layers:
            cnt = summary["events_by_layer"].get(layer, 0)
            errs = summary["errors_by_layer"].get(layer, 0)
            health = "ISSUES DETECTED" if errs > 0 else "HEALTHY"
            lines.append(f"| `{layer}` | {cnt} | {errs} | {health} |")

        lines.append("")
        lines.append("## Errors & Root-Cause Pinpointing")
        if not summary["recent_errors"]:
            lines.append("No errors recorded during this run.")
        else:
            for idx, e in enumerate(summary["recent_errors"], start=1):
                lines.append(
                    f"{idx}. **[{e['layer'].upper()}]** `{e['component']}.{e['action']}` "
                    f"(Trace `{e['trace_id']}`) — `{e['error_type']}`: {e['message']} *(Origin: `{e['origin']}`)*"
                )

        lines.append("")
        lines.append("## Slowest HTTP Requests")
        if not summary["slowest_http_requests"]:
            lines.append("No HTTP requests recorded.")
        else:
            for r in summary["slowest_http_requests"]:
                lines.append(
                    f"- `{r['method']} {r['path']}` -> HTTP `{r['status_code']}` in **{r['duration_ms']} ms** (Trace `{r['trace_id']}`)"
                )

        lines.append("")
        lines.append("## Slowest Database Operations")
        if not summary["slowest_database_ops"]:
            lines.append("No database operations recorded.")
        else:
            for d in summary["slowest_database_ops"]:
                lines.append(
                    f"- `[{d['dialect']}] {d['op']}` -> `{d['status']}` in **{d['duration_ms']} ms** (Trace `{d['trace_id']}`)"
                )

        lines.append("")
        lines.append("## Files Included in This Archive")
        lines.append("- `DIAGNOSTIC_REPORT.md` — High-level bug-pinpointing summary (this file)")
        lines.append("- `summary.json` — Machine-readable layer metrics and top errors")
        lines.append("- `errors.jsonl` — Full stack traces and payloads for every error (if any)")
        lines.append("- `events.jsonl` — Complete structured end-to-end event stream across all layers")
        lines.append("- `trace.log` — Chronological human-readable timeline")
        return "\n".join(lines) + "\n"

    def finalize_and_zip(self) -> Optional[str]:
        """Write summary + diagnostic report, zip the entire run into logs/, and clean temp dir."""
        if not self.enabled or not self.run_dir:
            return None

        with self._lock:
            if self._finalized:
                return self._last_zip_path
            self._finalized = True

        if not os.path.isdir(self.run_dir):
            return None

        # Build summary outside lock (re-acquires briefly)
        summary = self.build_summary()
        summary_path = os.path.join(self.run_dir, "summary.json")
        report_path = os.path.join(self.run_dir, "DIAGNOSTIC_REPORT.md")

        with open(summary_path, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2, default=str)
        with open(report_path, "w", encoding="utf-8") as f:
            f.write(self._build_markdown_report(summary))

        # Ensure errors.jsonl exists even when 0 errors occurred
        errors_path = os.path.join(self.run_dir, "errors.jsonl")
        if not os.path.exists(errors_path):
            with open(errors_path, "w", encoding="utf-8") as f:
                f.write("")

        zip_filename = f"observability_{self.service_name}_{self.run_id}.zip"
        zip_path = os.path.join(self.logs_dir, zip_filename)

        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for fn in sorted(os.listdir(self.run_dir)):
                full = os.path.join(self.run_dir, fn)
                if os.path.isfile(full):
                    zf.write(full, arcname=fn)

        shutil.rmtree(self.run_dir, ignore_errors=True)
        self._last_zip_path = zip_path
        return zip_path


class ObservabilityMiddleware(BaseHTTPMiddleware):
    """HTTP-layer tracing middleware injecting X-Trace-ID and capturing every request end-to-end."""

    async def dispatch(self, request: Request, call_next):
        obs = get_observability()
        if not obs.enabled:
            return await call_next(request)

        trace_id = (request.headers.get("x-trace-id") or "").strip() or uuid.uuid4().hex[:16]
        tok_trace = _trace_id_var.set(trace_id)
        req_meta = {
            "method": request.method,
            "path": request.url.path,
            "query": str(request.url.query or ""),
            "client_ip": request.client.host if request.client else "unknown",
        }
        tok_meta = _req_meta_var.set(req_meta)
        started = time.perf_counter()

        try:
            response = await call_next(request)
            elapsed = (time.perf_counter() - started) * 1000.0
            response.headers["X-Trace-ID"] = trace_id
            status_label = "error" if response.status_code >= 500 else ("warning" if response.status_code >= 400 else "ok")
            obs.record_event(
                layer="http",
                component="router",
                action="request.completed",
                status=status_label,
                duration_ms=elapsed,
                details={
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                },
            )
            return response
        except Exception as exc:
            elapsed = (time.perf_counter() - started) * 1000.0
            obs.record_event(
                layer="http",
                component="router",
                action="request.unhandled_exception",
                status="error",
                duration_ms=elapsed,
                details={"method": request.method, "path": request.url.path},
                error=exc,
            )
            raise
        finally:
            _trace_id_var.reset(tok_trace)
            _req_meta_var.reset(tok_meta)


_active_obs: Optional[ObservabilityManager] = None


def init_observability(service_name: str, enabled: bool, logs_dir: str = "logs") -> ObservabilityManager:
    global _active_obs
    if _active_obs is not None and _active_obs.enabled and not _active_obs._finalized:
        # Cleanly close prior in-process tracker (e.g., during multi-app tests)
        if _active_obs.run_dir and os.path.isdir(_active_obs.run_dir):
            shutil.rmtree(_active_obs.run_dir, ignore_errors=True)
        _active_obs._finalized = True
    _active_obs = ObservabilityManager(service_name=service_name, enabled=enabled, logs_dir=logs_dir)
    return _active_obs


def get_observability() -> ObservabilityManager:
    global _active_obs
    if _active_obs is None:
        _active_obs = ObservabilityManager(service_name="laserai", enabled=False)
    return _active_obs


def record_event(
    *,
    layer: str,
    component: str,
    action: str,
    status: str = "ok",
    duration_ms: float = 0.0,
    details: Optional[Dict[str, Any]] = None,
    error: Optional[BaseException] = None,
) -> None:
    get_observability().record_event(
        layer=layer,
        component=component,
        action=action,
        status=status,
        duration_ms=duration_ms,
        details=details,
        error=error,
    )


@contextmanager
def trace_span(
    *,
    layer: str,
    component: str,
    action: str,
    details: Optional[Dict[str, Any]] = None,
) -> Iterator[Dict[str, Any]]:
    with get_observability().span(layer=layer, component=component, action=action, details=details) as meta:
        yield meta
