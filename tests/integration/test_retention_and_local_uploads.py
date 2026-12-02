"""Integration tests for 10-Day Free-Plan Inactivity Auto-Deletion & Browser-Local Upload Policy."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app.database import get_db
from backend.app.security.crypto import generate_totp_code
from backend.app.services.admin_service import bootstrap_owner_admin
from backend.app.services.retention_service import purge_inactive_free_plan_guests
from backend.app.services.wallet_service import credit_wallet
from tests.conftest_helpers import IsolatedTestEnv


class TestRetentionAndLocalUploads(unittest.TestCase):
    def test_10_day_inactivity_deletes_only_free_plan_users_and_protects_paid_users(self):
        with IsolatedTestEnv() as env:
            # Create 3 distinct guest sessions:
            # 1. Free user inactive for 11 days -> MUST BE DELETED
            # 2. Free user active 3 days ago    -> MUST SURVIVE
            # 3. Paid user inactive for 30 days -> MUST BE PROTECTED (NEVER DELETED)
            g_free_old = TestClient(env.public_app)
            g_free_active = TestClient(env.public_app)
            g_paid_old = TestClient(env.public_app)

            r1 = g_free_old.post("/api/v1/chat", json={"message": "Old free user chat"})
            r2 = g_free_active.post("/api/v1/chat", json={"message": "Active free user chat"})
            r3 = g_paid_old.post("/api/v1/chat", json={"message": "Old paid user chat"})
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r3.status_code, 200)

            db = get_db()
            with db.connection() as conn:
                rows = conn.fetchall("SELECT id FROM guest_sessions ORDER BY created_at ASC")
            self.assertEqual(len(rows), 3)
            id_free_old, id_free_active, id_paid_old = rows[0]["id"], rows[1]["id"], rows[2]["id"]

            # Make #3 a Paid-Plan user (purchased 10,000 credits)
            credit_wallet(
                db,
                guest_session_id=id_paid_old,
                amount=10000,
                entry_type="purchase",
                idempotency_key="retention_test_paid_10k",
                reason="Paid starter pack",
            )

            # Backdate last_active_at timestamps
            now = datetime.now(timezone.utc)
            with db.transaction() as conn:
                conn.execute(
                    "UPDATE guest_sessions SET last_active_at = ? WHERE id = ?",
                    ((now - timedelta(days=11)).isoformat(), id_free_old),
                )
                conn.execute(
                    "UPDATE guest_sessions SET last_active_at = ? WHERE id = ?",
                    ((now - timedelta(days=3)).isoformat(), id_free_active),
                )
                conn.execute(
                    "UPDATE guest_sessions SET last_active_at = ? WHERE id = ?",
                    ((now - timedelta(days=30)).isoformat(), id_paid_old),
                )

            # Run 10-day Free-Plan retention cleanup
            summary = purge_inactive_free_plan_guests(db, inactive_days=10)
            self.assertEqual(summary["deleted_sessions"], 1)
            self.assertEqual(summary["protected_paid_sessions"], 1)

            with db.connection() as conn:
                remaining_ids = {r["id"] for r in conn.fetchall("SELECT id FROM guest_sessions")}
                old_msgs = conn.fetchall("SELECT id FROM messages WHERE guest_session_id = ?", (id_free_old,))
                old_convs = conn.fetchall("SELECT id FROM conversations WHERE guest_session_id = ?", (id_free_old,))
                old_wallets = conn.fetchall("SELECT id FROM credit_wallets WHERE guest_session_id = ?", (id_free_old,))

            self.assertNotIn(id_free_old, remaining_ids)
            self.assertIn(id_free_active, remaining_ids)
            self.assertIn(id_paid_old, remaining_ids)
            self.assertEqual(old_msgs, [])
            self.assertEqual(old_convs, [])
            self.assertEqual(old_wallets, [])

    def test_free_plan_browser_local_upload_policy_and_paid_upgrade(self):
        with IsolatedTestEnv() as env:
            c = env.public_client

            # Free-plan guest sees browser_local upload mode and 10-day retention policy
            me = c.get("/api/v1/guest/me").json()
            self.assertEqual(me["plan_tier"], "free")
            self.assertEqual(me["upload_storage_mode"], "browser_local")
            self.assertEqual(me["free_plan_inactivity_delete_days"], 10)

            # Server rejects server-side uploads for Free-Plan users (enforces browser local storage)
            up_free = c.post("/api/v1/uploads")
            self.assertEqual(up_free.status_code, 403)
            self.assertEqual(up_free.json()["error"], "free_plan_browser_storage_only")

            # Public HTML includes browser local storage attachment UI
            html = c.get("/").text
            self.assertIn("attach-file-btn", html)
            self.assertIn("10 days", html)

            # Once upgraded to Paid Plan, plan_tier flips to paid and upload_storage_mode to server_eligible
            db = get_db()
            with db.connection() as conn:
                gid = conn.fetchone("SELECT id FROM guest_sessions LIMIT 1")["id"]
            credit_wallet(
                db,
                guest_session_id=gid,
                amount=10000,
                entry_type="purchase",
                idempotency_key="upgrade_upload_policy_test",
                reason="Paid upgrade",
            )
            me_paid = c.get("/api/v1/guest/me").json()
            self.assertEqual(me_paid["plan_tier"], "paid")
            self.assertEqual(me_paid["upload_storage_mode"], "server_eligible")
            up_paid = c.post("/api/v1/uploads")
            self.assertEqual(up_paid.status_code, 200)
            self.assertTrue(up_paid.json()["accepted"])

    def test_admin_manual_retention_cleanup_endpoint_audited(self):
        with IsolatedTestEnv() as env:
            boot = bootstrap_owner_admin(
                get_db(),
                email="owner@laserai.test",
                password="OwnerStrongPassword!2026",
                enable_mfa=True,
            )
            code = generate_totp_code(boot["totp_secret"])
            login = env.admin_client.post(
                "/admin-api/v1/auth/login",
                json={
                    "email": "owner@laserai.test",
                    "password": "OwnerStrongPassword!2026",
                    "totp_code": code,
                },
            )
            csrf = login.json()["csrf_token"]
            res = env.admin_client.post(
                "/admin-api/v1/retention/cleanup",
                headers={"X-CSRF-Token": csrf},
            )
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["inactive_days"], 10)


if __name__ == "__main__":
    unittest.main()
