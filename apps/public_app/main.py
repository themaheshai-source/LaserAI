"""LaserAI Public User App — Independent FastAPI entry point (Render service: laserai-public).

SECURITY BOUNDARY:
- Contains ONLY public customer chat UI and /api/v1/* guest endpoints.
- Contains ZERO admin routes, ZERO admin templates, ZERO admin JS bundles, and ZERO admin links.
"""

from __future__ import annotations

import os
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from backend.app.config import get_settings
from backend.app.database import init_db_manager_from_settings
from backend.app.logging_config import configure_logging
from backend.app.observability import ObservabilityMiddleware, get_observability, init_observability
from backend.app.routes.public_api import router as public_api_router
from backend.app.security.middleware import RequestBodyLimitMiddleware, SecurityHeadersMiddleware
from backend.app.services.retention_service import RetentionBackgroundWorker
from migrations.runner import run_migrations

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

PUBLIC_CSP = (
    "default-src 'self'; "
    "script-src 'self' https://checkout.razorpay.com; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: https:; "
    "connect-src 'self' https://api.razorpay.com https://lumberjack.razorpay.com; "
    "frame-src https://api.razorpay.com https://checkout.razorpay.com; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


def create_public_app() -> FastAPI:
    settings = get_settings()
    settings.validate_for_service("public")
    configure_logging("laserai-public")

    init_observability(
        service_name="laserai-public",
        enabled=settings.observability_enabled,
        logs_dir=settings.observability_logs_dir,
    )

    db_manager = init_db_manager_from_settings(settings)
    run_migrations(db_manager)

    app = FastAPI(
        title="LaserAI",
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
    )

    app.add_middleware(ObservabilityMiddleware)
    app.add_middleware(RequestBodyLimitMiddleware, max_bytes=settings.max_request_body_bytes)
    app.add_middleware(
        SecurityHeadersMiddleware,
        csp_policy=PUBLIC_CSP,
        is_production=settings.is_production,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.public_app_url],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type"],
    )

    app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="public_static")
    templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

    app.include_router(public_api_router)

    retention_worker = RetentionBackgroundWorker(
        db_manager, interval_minutes=settings.retention_cleanup_interval_minutes
    )

    @app.on_event("startup")
    def _start_retention_worker() -> None:
        if settings.app_env != "test":
            retention_worker.start()

    @app.on_event("shutdown")
    def _archive_observability_on_shutdown() -> None:
        retention_worker.stop()
        get_observability().finalize_and_zip()

    @app.get("/", response_class=HTMLResponse)
    def public_home(request: Request):
        return templates.TemplateResponse(
            "index.html",
            {
                "request": request,
                "site_name": "LaserAI",
                "razorpay_enabled": settings.razorpay_enabled,
            },
        )

    return app


app = create_public_app()
