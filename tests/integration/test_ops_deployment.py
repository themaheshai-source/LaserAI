"""Deployment, operations, migration, health, and config checks (Acceptance Criteria 19, 27-31)."""

from __future__ import annotations

import os
import unittest
import yaml

from backend.app.database import get_db
from migrations.runner import run_migrations
from tests.conftest_helpers import IsolatedTestEnv

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class TestOpsAndDeployment(unittest.TestCase):
    def test_migrations_and_health_checks(self):
        with IsolatedTestEnv() as env:
            # Criterion 27: Migrations run cleanly and idempotently
            reapplied = run_migrations(get_db())
            self.assertEqual(reapplied, [])

            # Criterion 28: Health checks work on both separate apps
            pub_h = env.public_client.get("/health")
            adm_h = env.admin_client.get("/health")
            self.assertEqual(pub_h.status_code, 200)
            self.assertEqual(pub_h.json()["status"], "ok")
            self.assertEqual(pub_h.json()["service"], "laserai-public")
            self.assertEqual(adm_h.status_code, 200)
            self.assertEqual(adm_h.json()["status"], "ok")
            self.assertEqual(adm_h.json()["service"], "laserai-admin")

    def test_render_yaml_defines_separate_services_and_postgres(self):
        """Criteria 19 & 30: render.yaml defines separate public and admin services plus PostgreSQL."""
        render_path = os.path.join(REPO_ROOT, "render.yaml")
        with open(render_path, "r", encoding="utf-8") as f:
            spec = yaml.safe_load(f)

        services = {s["name"]: s for s in spec.get("services", [])}
        self.assertIn("laserai-public", services)
        self.assertIn("laserai-admin", services)
        self.assertIn("apps.public_app.main:app", services["laserai-public"]["startCommand"])
        self.assertIn("apps.admin_portal.main:app", services["laserai-admin"]["startCommand"])
        # Admin secrets must NOT be configured on laserai-public
        pub_keys = {e["key"] for e in services["laserai-public"].get("envVars", [])}
        self.assertNotIn("ADMIN_SECRET_KEY", pub_keys)
        self.assertNotIn("ADMIN_ALLOWLIST_EMAILS", pub_keys)

        dbs = [d["name"] for d in spec.get("databases", [])]
        self.assertIn("laserai-db", dbs)

    def test_readme_and_env_example_complete(self):
        """Criterion 31: README deployment and secret instructions are present and .env.example has no real secrets."""
        with open(os.path.join(REPO_ROOT, "README.md"), "r", encoding="utf-8") as f:
            readme = f.read()
        for required_section in (
            "laserai-public",
            "laserai-admin",
            "Razorpay",
            "ERGO_API_KEY",
            "bootstrap_admin.py",
            "Threat Model",
            "Render Deployment",
        ):
            self.assertIn(required_section, readme)

        with open(os.path.join(REPO_ROOT, ".env.example"), "r", encoding="utf-8") as f:
            env_ex = f.read()
        self.assertIn("ERGO_API_KEY=", env_ex)
        self.assertIn("RAZORPAY_KEY_SECRET=", env_ex)
        self.assertNotIn("rzp_live_", env_ex)


if __name__ == "__main__":
    unittest.main()
