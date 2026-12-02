"""LaserAI Private Admin Portal — Independent FastAPI entry point (Render service: laserai-admin).

SECURITY BOUNDARY:
- Deployed on its own separate hostname (e.g. https://laserai-admin.onrender.com).
- Never linked from the Public User App.
- Enforces server-side admin authentication, allowlisting, TOTP MFA, CSRF protection, and audit logging.
- Adds X-Robots-Tag: noindex, nofollow (defense in depth; NOT a security control).
"""

from __future__ import annotations

import os
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.base import BaseHTTPMiddleware

from backend.app.config import get_settings
from backend.app.database import get_db, init_db_manager_from_settings
from backend.app.logging_config import configure_logging
from backend.app.observability import ObservabilityMiddleware, get_observability, init_observability
from backend.app.routes.admin_api import router as admin_api_router
from backend.app.security.middleware import RequestBodyLimitMiddleware, SecurityHeadersMiddleware
from backend.app.services.admin_service import ADMIN_COOKIE_NAME, resolve_admin_session
from migrations.runner import run_migrations

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

ADMIN_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


class NoIndexMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
        response.headers["Cache-Control"] = "no-store"
        return response


def create_admin_app() -> FastAPI:
    settings = get_settings()
    settings.validate_for_service("admin")
    configure_logging("laserai-admin")

    init_observability(
        service_name="laserai-admin",
        enabled=settings.observability_enabled,
        logs_dir=settings.observability_logs_dir,
    )

    db_manager = init_db_manager_from_settings(settings)
    run_migrations(db_manager)

    app = FastAPI(
        title="LaserAI Private Admin Portal",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    app.add_middleware(ObservabilityMiddleware)
    app.add_middleware(NoIndexMiddleware)
    app.add_middleware(RequestBodyLimitMiddleware, max_bytes=settings.max_request_body_bytes)
    app.add_middleware(
        SecurityHeadersMiddleware,
        csp_policy=ADMIN_CSP,
        is_production=settings.is_production,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.admin_app_url],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["Content-Type", "X-CSRF-Token"],
    )

    app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="admin_static")
    templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

    app.include_router(admin_api_router)

    @app.on_event("shutdown")
    def _archive_observability_on_shutdown() -> None:
        get_observability().finalize_and_zip()

    @app.get("/login", response_class=HTMLResponse)
    def admin_login_page(request: Request):
        return templates.TemplateResponse("login.html", {"request": request})

    @app.get("/", response_class=HTMLResponse)
    def admin_dashboard_page(request: Request):
        cookie_val = request.cookies.get(ADMIN_COOKIE_NAME)
        session = resolve_admin_session(get_db(), cookie_val)
        if not session:
            return RedirectResponse(url="/login", status_code=302)
        return templates.TemplateResponse(
            "dashboard.html",
            {
                "request": request,
                "admin_email": session["email"],
                "admin_role": session["role"],
                "csrf_token": session["csrf_token"],
            },
        )

    return app


app = create_admin_app()
