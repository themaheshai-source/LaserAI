"""Integration & unit tests for Supabase REST RPC backend and End-to-End Observability Layer."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile
from unittest.mock import MagicMock, patch

from backend.app.config import Settings
from backend.app.database import (
    DatabaseIntegrityError,
    DatabaseManager,
    SupabaseConnection,
    _bind_pg_sql,
)
from backend.app.observability import get_observability
from tests.conftest_helpers import IsolatedTestEnv


class TestSupabaseBackend(unittest.TestCase):
    def test_bind_pg_sql_safely_escapes_injection_strings(self):
        bound = _bind_pg_sql(
            "SELECT * FROM guest_sessions WHERE id = ? AND free_responses_used = ? AND block_reason IS NOT ?",
            ["gs_1'; DROP TABLE guest_sessions; --", 5, None],
        )
        self.assertIn("'gs_1''; DROP TABLE guest_sessions; --'", bound)
        self.assertIn("5", bound)
        self.assertIn("NULL", bound)

    def test_auto_selects_supabase_when_url_and_role_key_set(self):
        mgr = DatabaseManager(
            "sqlite:///./ignored.db",
            db_backend="auto",
            supabase_url="https://demo-proj.supabase.co",
            supabase_service_role_key="eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.mock_service_role",
        )
        self.assertEqual(mgr.dialect, "supabase")

    def test_production_config_accepts_supabase(self):
        prod_sb = Settings(
            app_env="production",
            secret_key="k9m2p5q8r1t4v7w0x3y6z9a2b5c8d1e4f7g0h3j6",
            admin_secret_key="m1n4p7q0r3s6t9u2v5w8x1y4z7a0b3c6d9e2f5g8",
            db_backend="auto",
            supabase_url="https://demo-proj.supabase.co",
            supabase_service_role_key="eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.mock_service_role",
            public_app_url="https://laserai.onrender.com",
            admin_app_url="https://laserai-admin.onrender.com",
            admin_allowlist_emails="owner@example.com",
        )
        # Should NOT raise ValueError even though database_url defaults to sqlite
        prod_sb.validate_for_service("public")
        prod_sb.validate_for_service("admin")

    def test_supabase_rpc_request_headers_and_integrity_error_mapping(self):
        conn = SupabaseConnection(
            "https://demo-proj.supabase.co",
            "sb_secret_service_role_key_test",
        )
        mock_ok = MagicMock()
        mock_ok.status_code = 200
        mock_ok.json.return_value = [{"ok": 1}]

        with patch("httpx.Client.post", return_value=mock_ok) as post_mock:
            row = conn.fetchone("SELECT 1 AS ok")
            self.assertEqual(row, {"ok": 1})
            _, kwargs = post_mock.call_args
            self.assertEqual(kwargs["headers"]["apikey"], "sb_secret_service_role_key_test")
            self.assertEqual(kwargs["headers"]["Authorization"], "Bearer sb_secret_service_role_key_test")
            self.assertTrue(kwargs["json"]["p_returns_rows"])

        mock_dup = MagicMock()
        mock_dup.status_code = 409
        mock_dup.text = "duplicate key value violates unique constraint"
        with patch("httpx.Client.post", return_value=mock_dup):
            with self.assertRaises(DatabaseIntegrityError):
                conn.execute("INSERT INTO guest_sessions (id) VALUES (?)", ["gs_dup"])


class TestObservabilityLayer(unittest.TestCase):
    def test_observability_tracks_all_layers_and_zips_on_shutdown(self):
        with tempfile.TemporaryDirectory() as logs_dir:
            with IsolatedTestEnv(
                extra_env={
                    "OBSERVABILITY_ENABLED": "true",
                    "OBSERVABILITY_LOGS_DIR": logs_dir,
                }
            ) as env:
                # Hit public health + chat (success) + chat (simulated AI failure)
                h = env.public_client.get("/health")
                self.assertEqual(h.status_code, 200)
                self.assertIn("x-trace-id", h.headers)
                self.assertTrue(h.json()["observability_enabled"])

                ok_chat = env.public_client.post("/api/v1/chat", json={"message": "Hello Ergo"})
                self.assertEqual(ok_chat.status_code, 200)

                env.mock_ergo.should_fail = True
                fail_chat = env.public_client.post("/api/v1/chat", json={"message": "Trigger error"})
                self.assertEqual(fail_chat.status_code, 502)
                env.mock_ergo.should_fail = False

                # Trigger shutdown archival
                zip_path = get_observability().finalize_and_zip()
                self.assertIsNotNone(zip_path)
                self.assertTrue(os.path.isfile(zip_path))

                with zipfile.ZipFile(zip_path, "r") as zf:
                    names = set(zf.namelist())
                    self.assertTrue(
                        {"DIAGNOSTIC_REPORT.md", "summary.json", "events.jsonl", "errors.jsonl", "trace.log"}.issubset(names)
                    )
                    summary = json.loads(zf.read("summary.json").decode("utf-8"))
                    report = zf.read("DIAGNOSTIC_REPORT.md").decode("utf-8")

                # Verify multi-layer tracking & exact root-cause attribution
                self.assertGreater(summary["total_events"], 0)
                self.assertIn("http", summary["events_by_layer"])
                self.assertIn("database", summary["events_by_layer"])
                self.assertIn("ai_provider", summary["events_by_layer"])
                self.assertGreaterEqual(summary["errors_by_layer"].get("ai_provider", 0), 1)
                self.assertIn("ISSUES DETECTED", report)
                self.assertIn("AI_PROVIDER", report)

                # Confirm temp active directory was cleaned up, leaving only the zip
                remaining = os.listdir(logs_dir)
                self.assertEqual(len(remaining), 1)
                self.assertTrue(remaining[0].endswith(".zip"))

    def test_observability_disabled_writes_no_files(self):
        with tempfile.TemporaryDirectory() as logs_dir:
            with IsolatedTestEnv(
                extra_env={
                    "OBSERVABILITY_ENABLED": "false",
                    "OBSERVABILITY_LOGS_DIR": logs_dir,
                }
            ) as env:
                r = env.public_client.get("/health")
                self.assertEqual(r.status_code, 200)
                self.assertFalse(r.json()["observability_enabled"])
                self.assertIsNone(get_observability().finalize_and_zip())
                self.assertEqual(os.listdir(logs_dir), [])


if __name__ == "__main__":
    unittest.main()
