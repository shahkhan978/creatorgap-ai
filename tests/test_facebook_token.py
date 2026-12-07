"""Facebook 'Connect with Access Token' tests — ALL MOCKED.

No real Meta credentials exist in this environment, so every Graph API call
is mocked at the providers.http_util.get boundary (the same boundary the
real code uses). These tests prove the token connection lifecycle, the
engine using the token, and the token-security properties. They do NOT prove
a real token works against live Meta — that needs a real token from Meta's
Graph API Explorer (see META_SETUP.md).
Run: python -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest
from unittest import mock
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from providers import facebook as fb
from providers import facebook_engine as fbe
from providers import http_util

TOKEN = "EAA" + "T" * 40
PAGE_TOKEN = "EAA" + "P" * 40
OTHER_TOKEN = "EAA" + "X" * 40


def make_resp(status, payload):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload
    return r


class TokenFake:
    """Routes http_util.get calls the way the real Graph API would answer
    for a token connection. Records every access_token it was given."""

    def __init__(self, me_status=200, me_payload=None, page_me_status=200,
                 page_me_payload=None, search_payload=None):
        self.calls = []
        self.me_status = me_status
        self.me_payload = me_payload if me_payload is not None else {"id": "111", "name": "Test User"}
        self.page_me_status = page_me_status
        self.page_me_payload = page_me_payload if page_me_payload is not None else {"id": "P9", "name": "Test Page"}
        self.search_payload = search_payload if search_payload is not None else {"data": []}

    def __call__(self, url, params=None, **kw):
        params = params or {}
        self.calls.append((url, dict(params)))
        if "/search" in url:
            return make_resp(200, self.search_payload)
        if url.rstrip("/").endswith("/me/accounts"):
            return make_resp(200, {"data": []})
        if url.rstrip("/").endswith("/me"):
            tok = params.get("access_token", "")
            if tok == PAGE_TOKEN:
                return make_resp(self.page_me_status, self.page_me_payload)
            return make_resp(self.me_status, self.me_payload)
        raise AssertionError("unexpected Graph URL: " + url)

    def tokens_seen(self):
        return [p.get("access_token") for _, p in self.calls]


class FlaskBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import db
        cls._tmp = tempfile.mkdtemp()
        cls._orig_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(cls._tmp, "test.db")
        db.init_db()
        import app as app_module
        cls.am = app_module
        app_module.app.config["TESTING"] = False
        app_module.app.config["PROPAGATE_EXCEPTIONS"] = False

    @classmethod
    def tearDownClass(cls):
        import db
        db.DB_PATH = cls._orig_db_path

    def setUp(self):
        import db
        db.delete_api_config("facebook")


def seed_session_and_channel():
    import db
    with db.get_db() as c:
        cur = c.execute("INSERT INTO sessions(niche,country,content_format,requested_count,status,stage,discovered_count,qualified_count,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)",
                        ("Cooking", "Pakistan", "Mixed", 10, "complete", "Preparing final results", 1, 1, "2026-01-01", "2026-01-01"))
        sid = cur.lastrowid
        c.execute("INSERT INTO keywords(session_id,keyword,country,niche,relevance_score,source,research_date,selected) "
                  "VALUES(?,?,?,?,0.9,'test','2026-01-01',1)", (sid, "cooking recipes", "Pakistan", "Cooking"))
        cur = c.execute("INSERT INTO channels(session_id,channel_id,name,url,subscriber_count,content_format,overall_score,qualified,matched_keywords) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        (sid, "UC123", "Cooking With Sadiq", "https://www.youtube.com/channel/UC123", 5000, "Mixed", 0.8, 1, "cooking"))
        return sid, cur.lastrowid


class TestTokenConnect(FlaskBase):
    def test_connect_success_stores_token_and_method(self):
        fake = TokenFake()
        with mock.patch("providers.http_util.get", side_effect=fake):
            ok, msg = fb.connect_with_token(TOKEN)
        self.assertTrue(ok, msg)
        conn = fb.get_stored_connection()
        self.assertTrue(conn["connected"])
        self.assertEqual(conn["token"], TOKEN)
        self.assertEqual(conn["account_name"], "Test User")
        self.assertEqual(conn["connection_method"], "token")
        self.assertEqual(fb.get_access_token(), TOKEN)
        self.assertEqual(fb.connection_method_display(), "Connected via Access Token")
        self.assertEqual(fb.connection_display(), "Connected")

    def test_connect_with_valid_page_token(self):
        fake = TokenFake()
        with mock.patch("providers.http_util.get", side_effect=fake):
            ok, msg = fb.connect_with_token(TOKEN, PAGE_TOKEN)
        self.assertTrue(ok, msg)
        conn = fb.get_stored_connection()
        self.assertEqual(conn["page_access_token"], PAGE_TOKEN)
        self.assertEqual(conn["page_account_name"], "Test Page")

    def test_connect_expired_token_rejected_nothing_stored(self):
        fake = TokenFake(me_status=400, me_payload={"error": {"code": 190, "message": "Error validating access token: Session has expired."}})
        with mock.patch("providers.http_util.get", side_effect=fake):
            ok, msg = fb.connect_with_token(TOKEN)
        self.assertFalse(ok)
        self.assertIn("Facebook Connection Expired", msg)
        self.assertFalse(fb.get_stored_connection()["connected"])
        self.assertIsNone(fb.get_access_token())

    def test_connect_invalid_token_rejected_nothing_stored(self):
        fake = TokenFake(me_status=400, me_payload={"error": {"code": 100, "message": "Invalid OAuth access token."}})
        with mock.patch("providers.http_util.get", side_effect=fake):
            ok, msg = fb.connect_with_token(OTHER_TOKEN)
        self.assertFalse(ok)
        self.assertFalse(fb.get_stored_connection()["connected"])

    def test_connect_empty_token_rejected(self):
        ok, msg = fb.connect_with_token("   ")
        self.assertFalse(ok)
        self.assertIn("paste an access token", msg)

    def test_connect_bad_page_token_rejects_everything(self):
        fake = TokenFake(page_me_status=400, page_me_payload={"error": {"code": 190, "message": "Session expired."}})
        with mock.patch("providers.http_util.get", side_effect=fake):
            ok, msg = fb.connect_with_token(TOKEN, PAGE_TOKEN)
        self.assertFalse(ok)
        self.assertIn("Page access token", msg)
        # The user token must NOT be saved when the page token fails.
        self.assertFalse(fb.get_stored_connection()["connected"])

    def test_disconnect_clears_token(self):
        fake = TokenFake()
        with mock.patch("providers.http_util.get", side_effect=fake):
            ok, _ = fb.connect_with_token(TOKEN)
        self.assertTrue(ok)
        client = self.am.app.test_client()
        resp = client.post("/facebook/disconnect", follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(fb.get_stored_connection()["connected"])
        self.assertIsNone(fb.get_access_token())
        self.assertEqual(fb.connection_display(), "Facebook Not Connected")

    def test_test_connection_uses_token(self):
        fake = TokenFake()
        with mock.patch("providers.http_util.get", side_effect=fake):
            ok, _ = fb.connect_with_token(TOKEN)
        self.assertTrue(ok)
        with mock.patch("providers.http_util.get", side_effect=fake):
            display, good = fb.test_connection()
        self.assertTrue(good)
        self.assertEqual(display, "Connected")

    def test_test_connection_expired_token(self):
        fake = TokenFake()
        with mock.patch("providers.http_util.get", side_effect=fake):
            ok, _ = fb.connect_with_token(TOKEN)
        self.assertTrue(ok)
        expired_fake = TokenFake(me_status=400, me_payload={"error": {"code": 190, "message": "Session has expired."}})
        with mock.patch("providers.http_util.get", side_effect=expired_fake):
            display, good = fb.test_connection()
        self.assertFalse(good)
        self.assertEqual(display, "Facebook Connection Expired")


class TestTokenInEngine(FlaskBase):
    def test_engine_verifies_with_pasted_token(self):
        found_page = {"id": "P1", "name": "Cooking With Sadiq",
                      "link": "https://www.facebook.com/cookingwithsadiq",
                      "website": "https://www.youtube.com/channel/UC123",
                      "about": "Cooking recipes and food videos",
                      "description": "Cooking recipes"}
        fake = TokenFake(search_payload={"data": [found_page]})
        with mock.patch("providers.http_util.get", side_effect=fake):
            ok, _ = fb.connect_with_token(TOKEN)
        self.assertTrue(ok)
        sid, rid = seed_session_and_channel()
        fbe.ensure_pending(sid)
        with mock.patch("providers.http_util.get", side_effect=fake):
            counts = fbe.run_for_session(sid)
        # The engine's Graph calls must have carried the pasted token.
        self.assertIn(TOKEN, fake.tokens_seen())
        import db
        with db.get_db() as c:
            row = c.execute("SELECT * FROM verifications WHERE channel_row_id=?", (rid,)).fetchone()
        self.assertEqual(dict(row)["status"], "FOUND")
        self.assertGreaterEqual(counts["total"], 1)

    def test_engine_without_connection_marks_unable(self):
        sid, rid = seed_session_and_channel()
        fbe.ensure_pending(sid)
        counts = fbe.run_for_session(sid)
        import db
        with db.get_db() as c:
            row = c.execute("SELECT * FROM verifications WHERE channel_row_id=?", (rid,)).fetchone()
        self.assertEqual(dict(row)["status"], "UNABLE TO VERIFY")
        self.assertIn("Facebook Not Connected", dict(row)["notes"])


class TestTokenSecurity(FlaskBase):
    def test_token_never_rendered_in_full(self):
        fake = TokenFake()
        with mock.patch("providers.http_util.get", side_effect=fake):
            ok, _ = fb.connect_with_token(TOKEN, PAGE_TOKEN)
        self.assertTrue(ok)
        client = self.am.app.test_client()
        html = client.get("/integrations").data.decode("utf-8")
        self.assertNotIn(TOKEN, html)
        self.assertNotIn(PAGE_TOKEN, html)
        # Masked form only: last 4 chars shown.
        self.assertIn("••••" + TOKEN[-4:], html)
        self.assertIn("Connected via Access Token", html)

    def test_sanitize_redacts_eaa_tokens(self):
        self.assertNotIn(TOKEN, http_util.sanitize("token was " + TOKEN + " here"))
        self.assertIn("[redacted]", http_util.sanitize("token was " + TOKEN + " here"))

    def test_connect_route_via_form(self):
        fake = TokenFake()
        client = self.am.app.test_client()
        with mock.patch("providers.http_util.get", side_effect=fake):
            resp = client.post("/facebook/connect-token",
                               data={"access_token": TOKEN}, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(fb.get_stored_connection()["connected"])
        # The flash + page must not contain the full token either.
        self.assertNotIn(TOKEN, resp.data.decode("utf-8"))

    def test_oauth_login_still_unconfigured_without_dev_creds(self):
        # The OAuth flow is untouched: with no developer Meta App configured
        # it still shows the honest pending page instead of Facebook.
        client = self.am.app.test_client()
        resp = client.get("/facebook/login")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Facebook Login is not switched on yet", resp.data.decode("utf-8"))
        self.assertIn("Access Token", resp.data.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
