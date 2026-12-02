#!/usr/bin/env python3
"""Safe one-time CLI bootstrap for the initial LaserAI Owner Administrator account."""

from __future__ import annotations

import getpass
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.app.config import get_settings
from backend.app.database import init_db_manager_from_settings
from backend.app.services.admin_service import AdminAuthError, bootstrap_owner_admin
from migrations.runner import run_migrations


def main() -> int:
    settings = get_settings()
    db_manager = init_db_manager_from_settings(settings)
    print(f"Database backend: {db_manager.dialect}")
    run_migrations(db_manager)

    email = settings.admin_bootstrap_email.strip() or input("Owner admin email: ").strip()
    password = settings.admin_bootstrap_password.strip() or getpass.getpass("Owner admin password (>=12 chars): ")

    try:
        res = bootstrap_owner_admin(
            db_manager,
            email=email,
            password=password,
            enable_mfa=settings.admin_mfa_required,
        )
    except (AdminAuthError, ValueError) as exc:
        print(f"Bootstrap failed: {exc}", file=sys.stderr)
        return 1

    print("\nOwner administrator account created successfully.")
    print(f"  Email: {res['email']}")
    print(f"  Role:  {res['role']}")
    if res.get("mfa_enabled"):
        print("\nTOTP MFA enabled. Add this provisioning URI to your authenticator app (save securely):")
        print(f"  Secret: {res['totp_secret']}")
        print(f"  URI:    {res['totp_uri']}")
    print("\nIMPORTANT: Remove ADMIN_BOOTSTRAP_PASSWORD from environment variables now.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
