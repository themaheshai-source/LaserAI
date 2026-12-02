"""Integration tests for Public User App (Acceptance Criteria 1-10)."""

from __future__ import annotations

import unittest

from fastapi.testclient import TestClient

from tests.conftest_helpers import IsolatedTestEnv


class TestPublicAppFlow(unittest.TestCase):
    def test_public_homepage_no_admin_links_and_ergo_selector(self):
        with IsolatedTestEnv() as env:
            resp = env.public_client.get("/")
            self.assertEqual(resp.status_code, 200)
            html = resp.text
            self.assertIn("LaserAI", html)
            self.assertIn('value="ergo"', html)
            # Criterion 10 & 20: zero admin routes, links, or bundles in public app
            self.assertNotIn("/admin", html.lower())
            self.assertNotIn("admin.js", html.lower())
            self.assertEqual(env.public_client.get("/admin").status_code, 404)
            self.assertEqual(env.public_client.get("/admin-api/v1/overview").status_code, 404)

    def test_five_free_responses_and_upgrade_required_and_failed_request_safe(self):
        with IsolatedTestEnv() as env:
            c = env.public_client
            # Criterion 2 & 3: guest session created securely without registration
            me = c.get("/api/v1/guest/me")
            self.assertEqual(me.status_code, 200)
            self.assertEqual(me.json()["free_responses_remaining"], 5)
            self.assertIn("laserai_guest_session", me.cookies)

            # Criterion 6: Failed AI provider request does NOT consume a free response
            env.mock_ergo.should_fail = True
            fail_resp = c.post("/api/v1/chat", json={"message": "Will fail"})
            self.assertEqual(fail_resp.status_code, 502)
            self.assertEqual(c.get("/api/v1/guest/me").json()["free_responses_used"], 0)

            # Criterion 4: Exactly 5 successful free responses allowed
            env.mock_ergo.should_fail = False
            conv_id = None
            for i in range(1, 6):
                r = c.post(
                    "/api/v1/chat",
                    json={"conversation_id": conv_id, "message": f"Question {i}"},
                )
                self.assertEqual(r.status_code, 200)
                body = r.json()
                conv_id = body["conversation_id"]
                self.assertEqual(body["free_responses_used"], i)
                self.assertTrue(body["was_free"])

            # Criterion 5: 6th request blocked with upgrade_required (402)
            r6 = c.post("/api/v1/chat", json={"conversation_id": conv_id, "message": "Question 6"})
            self.assertEqual(r6.status_code, 402)
            self.assertEqual(r6.json()["error"], "upgrade_required")
            self.assertIn("5 free messages", r6.json()["message"])

            # Criterion 7: Conversation survives refresh with same guest cookie
            conv = c.get(f"/api/v1/conversations/{conv_id}")
            self.assertEqual(conv.status_code, 200)
            self.assertEqual(len(conv.json()["conversation"]["messages"]), 10)  # 5 user + 5 assistant

    def test_guest_idor_isolation(self):
        """Criterion 8: One guest cannot read, rename, or delete another guest's conversations."""
        with IsolatedTestEnv() as env:
            guest_a = TestClient(env.public_app)
            guest_b = TestClient(env.public_app)

            r_a = guest_a.post("/api/v1/chat", json={"message": "Guest A private secret"})
            self.assertEqual(r_a.status_code, 200)
            conv_id_a = r_a.json()["conversation_id"]

            # Initialize Guest B session
            guest_b.get("/api/v1/guest/me")
            self.assertEqual(guest_b.get(f"/api/v1/conversations/{conv_id_a}").status_code, 404)
            self.assertEqual(
                guest_b.patch(f"/api/v1/conversations/{conv_id_a}", json={"title": "Hacked"}).status_code,
                404,
            )
            self.assertEqual(guest_b.delete(f"/api/v1/conversations/{conv_id_a}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
