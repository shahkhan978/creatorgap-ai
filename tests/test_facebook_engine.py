"""Facebook Automatic Verification Engine tests — ALL MOCKED.

No real Meta credentials exist in this environment, so every Graph API call
is mocked at the providers.http_util.get boundary (the same boundary the
real code uses). These tests prove the engine's logic, the OAuth lifecycle,
the status decision rules and the security properties. They do NOT prove
that real Facebook verification works against a live Meta app — that needs
an authorized Meta application with approved permissions (see META_SETUP.md).

Covered (brief testing list): OAuth login URL + state validation, callback,
connection status mapping, token security (never rendered / never in notes),
token expiration, Graph API access classification, automatic background
verification, FOUND / NOT FOUND / UNABLE TO VERIFY, duplicate prevention,
database persistence + resume after restart, retry handling, and that the
existing Research Results + Verification Reports pages are unchanged.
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
from providers.http_util import FriendlyNetworkError

TOKEN = "TESTTOKEN-SECRET-1234567890"


def make_resp(status, payload):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload
    return r


class GraphFake:
    """Routes http_util.get calls the way the real Graph API would answer."""

    def __init__(self):
        self.calls = []
        self.search_handler = lambda q: make_resp(200, {"data": []})
        self.managed_handler = lambda: make_resp(200, {"data": []})
        self.me_handler = lambda: make_resp(200, {"id": "111", "name": "Test User"})
        self.token_handler = lambda: make_resp(200, {"access_token": TOKEN, "expires_in": 5184000})

    def __call__(self, url, params=None, **kw):
        params = params or {}
        if "oauth/access_token" in url:
            self.calls.append(("token", None))
            return self.token_handler()
        if url.rstrip("/").endswith("/me/accounts"):
            self.calls.append(("managed", None))
            return self.managed_handler()
        if "/search" in url:
            self.calls.append(("search", params.get("q")))
            return self.search_handler(params.get("q"))
        if url.rstrip("/").endswith("/me"):
            self.calls.append(("me", None))
            return self.me_handler()
        raise AssertionError("unexpected Graph URL: " + url)

    def count(self, kind):
        return sum(1 for c in self.calls if c[0] == kind)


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
        # This module sorts before test_live_and_hardening and serves the
        # app's first requests, so register the shared "/__boom_test" route
        # NOW (same pattern as that module): Flask forbids adding routes
        # after the first request, and test_network_resilience relies on it.
        if not any(r.rule == "/__boom_test" for r in app_module.app.url_map.iter_rules()):
            @app_module.app.route("/__boom_test")
            def __boom_test_route():
                raise RuntimeError("simulated unexpected failure")

    @classmethod
    def tearDownClass(cls):
        import db
        db.DB_PATH = cls._orig_db_path


def seed_session(niche="Cooking"):
    import db
    with db.get_db() as c:
        cur = c.execute("INSERT INTO sessions(niche,country,content_format,requested_count,status,stage,discovered_count,qualified_count,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (niche, "Pakistan", "Mixed", 10, "complete", "Preparing final results", 1, 1, "2026-01-01", "2026-01-01"))
        sid = cur.lastrowid
        c.execute("INSERT INTO keywords(session_id,keyword,country,niche,relevance_score,source,research_date,selected) "
                  "VALUES(?,?,?,?,0.9,'test','2026-01-01',1)", (sid, "cooking recipes", "Pakistan", niche))
        return sid


def seed_channel(sid, cid="UC123", name="Cooking With Sadiq", qualified=1):
    import db
    with db.get_db() as c:
        cur = c.execute("INSERT INTO channels(session_id,channel_id,name,url,subscriber_count,content_format,overall_score,qualified,matched_keywords) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        (sid, cid, name, f"https://www.youtube.com/channel/{cid}", 5000, "Mixed", 0.8, qualified, "cooking"))
        return cur.lastrowid


def connect_fb(expires_at=None):
    import db
    cfg = {"access_token": TOKEN, "account_name": "Test User", "account_id": "111"}
    if expires_at:
        cfg["expires_at"] = expires_at
    db.save_api_config("facebook", cfg, status="Connected")


def get_ver(rid):
    import db
    with db.get_db() as c:
        r = c.execute("SELECT * FROM verifications WHERE channel_row_id=?", (rid,)).fetchone()
        return dict(r) if r else None


def run_engine(sid, fake):
    fbe.ensure_pending(sid)
    with mock.patch("providers.http_util.get", side_effect=fake):
        return fbe.run_for_session(sid)


FOUND_PAGE = {"id": "P1", "name": "Cooking With Sadiq",
              "link": "https://www.facebook.com/cookingwithsadiq",
              "website": "https://www.youtube.com/channel/UC123",
              "about": "cooking recipes daily from my kitchen"}


# ---------------------------------------------------------------------------
class TestOAuthLifecycle(FlaskBase):
    def test_login_redirects_to_facebook_with_state(self):
        client = self.am.app.test_client()
        with mock.patch.dict(os.environ, {"META_APP_ID": "123456", "META_APP_SECRET": "devsecret"}):
            r = client.get("/facebook/login")
        self.assertEqual(r.status_code, 302)
        loc = r.headers["Location"]
        self.assertIn("https://www.facebook.com/v19.0/dialog/oauth", loc)
        self.assertIn("client_id=123456", loc)
        self.assertIn("state=", loc)
        self.assertIn("redirect_uri=http%3A%2F%2F127.0.0.1%3A5000%2Ffacebook%2Fcallback", loc)
        self.assertNotIn("devsecret", loc)

    def test_callback_success_stores_token_account_and_expiry(self):
        import db
        db.delete_api_config("facebook")
        client = self.am.app.test_client()
        fake = GraphFake()
        with mock.patch.dict(os.environ, {"META_APP_ID": "123456", "META_APP_SECRET": "devsecret"}):
            with client.session_transaction() as s:
                s["fb_oauth_state"] = "state-abc"
            with mock.patch("providers.http_util.get", side_effect=fake):
                r = client.get("/facebook/callback?code=CODE123&state=state-abc")
        self.assertEqual(r.status_code, 302)
        conn = fb.get_stored_connection()
        self.assertTrue(conn["connected"])
        self.assertEqual(conn["account_name"], "Test User")
        self.assertTrue(conn["expires_at"])  # expires_in was honoured
        self.assertEqual(db.get_api_config("facebook")["status"], "Connected")

    def test_callback_bad_state_rejected(self):
        import db
        db.delete_api_config("facebook")
        client = self.am.app.test_client()
        with mock.patch.dict(os.environ, {"META_APP_ID": "123456", "META_APP_SECRET": "devsecret"}):
            with client.session_transaction() as s:
                s["fb_oauth_state"] = "state-abc"
            r = client.get("/facebook/callback?code=CODE123&state=WRONG")
        self.assertEqual(r.status_code, 302)
        self.assertFalse(fb.get_stored_connection()["connected"])

    def test_token_never_rendered_anywhere(self):
        connect_fb()
        sid = seed_session()
        rid = seed_channel(sid)
        client = self.am.app.test_client()
        for url in ("/integrations", "/results?session=%d" % sid, "/verification-reports",
                    "/channel/%d" % rid, "/history", "/"):
            body = client.get(url).get_data(as_text=True)
            self.assertNotIn(TOKEN, body, url)
        # The masked form (last 4 only) is the most that may ever be shown:
        # the UI masking helper itself must never hand back the full token.
        import db
        masked = db.masked_config("facebook")["config"]["access_token"]
        self.assertEqual(masked, "••••" + TOKEN[-4:])
        self.assertNotIn(TOKEN, masked)


# ---------------------------------------------------------------------------
class TestConnectionStatusMapping(FlaskBase):
    def setUp(self):
        import db
        db.delete_api_config("facebook")

    def test_not_connected(self):
        self.assertEqual(fb.test_connection(), (fb.DISPLAY_NOT_CONNECTED, False))
        self.assertEqual(fb.connection_display(), fb.DISPLAY_NOT_CONNECTED)

    def test_connected_ok(self):
        connect_fb()
        fake = GraphFake()
        with mock.patch("providers.http_util.get", side_effect=fake):
            self.assertEqual(fb.test_connection(), (fb.DISPLAY_CONNECTED, True))

    def test_expired_via_graph_error_190(self):
        connect_fb()
        fake = GraphFake()
        fake.me_handler = lambda: make_resp(400, {"error": {"code": 190, "message": "Session expired"}})
        with mock.patch("providers.http_util.get", side_effect=fake):
            self.assertEqual(fb.test_connection(), (fb.DISPLAY_EXPIRED, False))

    def test_expired_via_stored_date_makes_no_network_call(self):
        connect_fb(expires_at="2000-01-01 00:00:00")
        fake = GraphFake()
        with mock.patch("providers.http_util.get", side_effect=fake):
            self.assertEqual(fb.test_connection(), (fb.DISPLAY_EXPIRED, False))
        self.assertEqual(fake.count("me"), 0)

    def test_permissions_via_graph_error_10(self):
        connect_fb()
        fake = GraphFake()
        fake.me_handler = lambda: make_resp(403, {"error": {"code": 10, "message": "Permission denied"}})
        with mock.patch("providers.http_util.get", side_effect=fake):
            self.assertEqual(fb.test_connection(), (fb.DISPLAY_PERMISSIONS, False))

    def test_unavailable_via_dropped_connection(self):
        connect_fb()
        with mock.patch("providers.http_util.get",
                        side_effect=FriendlyNetworkError("Facebook (Meta)")):
            self.assertEqual(fb.test_connection(), (fb.DISPLAY_UNAVAILABLE, False))

    def test_test_connection_route_maps_expired_status(self):
        import db
        connect_fb()
        fake = GraphFake()
        fake.me_handler = lambda: make_resp(400, {"error": {"code": 190, "message": "Session expired"}})
        client = self.am.app.test_client()
        with mock.patch("providers.http_util.get", side_effect=fake):
            r = client.post("/integrations/facebook/test", follow_redirects=True)
        body = r.get_data(as_text=True)
        self.assertIn("Facebook Connection Expired", body)
        self.assertEqual(db.get_api_config("facebook")["status"], "Expired")
        self.assertNotIn(TOKEN, body)


# ---------------------------------------------------------------------------
class TestEngineDecisions(FlaskBase):
    def setUp(self):
        import db
        db.delete_api_config("facebook")

    def test_found_with_crosslink(self):
        connect_fb()
        sid = seed_session()
        rid = seed_channel(sid)
        fake = GraphFake()
        fake.search_handler = lambda q: make_resp(200, {"data": [FOUND_PAGE]})
        counts = run_engine(sid, fake)
        v = get_ver(rid)
        self.assertEqual(v["status"], "FOUND")
        self.assertEqual(v["facebook_page_name"], "Cooking With Sadiq")
        self.assertEqual(v["facebook_url"], "https://www.facebook.com/cookingwithsadiq")
        self.assertEqual(v["method"], fbe.METHOD_AUTO)
        self.assertEqual(v["queue_state"], "done")
        self.assertIn("cross-platform link", v["notes"])
        self.assertNotIn(TOKEN, v["notes"])
        self.assertEqual(counts, {"total": 1, "verified": 1, "pending": 0, "unable": 0})

    def test_found_via_managed_pages_only(self):
        connect_fb()
        sid = seed_session()
        rid = seed_channel(sid)
        fake = GraphFake()  # search returns nothing…
        fake.managed_handler = lambda: make_resp(200, {"data": [FOUND_PAGE]})  # …but the user manages the page
        run_engine(sid, fake)
        self.assertEqual(get_ver(rid)["status"], "FOUND")

    def test_not_found_when_search_completes_empty(self):
        connect_fb()
        sid = seed_session()
        rid = seed_channel(sid)
        run_engine(sid, GraphFake())
        v = get_ver(rid)
        self.assertEqual(v["status"], "NOT FOUND")
        self.assertEqual(v["queue_state"], "done")

    def test_not_found_when_only_unrelated_pages(self):
        connect_fb()
        sid = seed_session()
        rid = seed_channel(sid)
        fake = GraphFake()
        fake.search_handler = lambda q: make_resp(200, {"data": [
            {"id": "P9", "name": "Totally Different Motors", "link": "https://www.facebook.com/tdm",
             "about": "cars and engines"}]})
        run_engine(sid, fake)
        self.assertEqual(get_ver(rid)["status"], "NOT FOUND")

    def test_permission_error_is_unable_never_not_found(self):
        connect_fb()
        sid = seed_session()
        rid = seed_channel(sid)
        fake = GraphFake()
        fake.search_handler = lambda q: make_resp(403, {"error": {"code": 10,
            "message": "(#10) This endpoint requires Page Public Content Access"}})
        fake.managed_handler = lambda: make_resp(403, {"error": {"code": 200,
            "message": "Permissions error"}})
        counts = run_engine(sid, fake)
        v = get_ver(rid)
        self.assertEqual(v["status"], "UNABLE TO VERIFY")
        self.assertIn("Additional Permissions Required", v["notes"])
        self.assertEqual(v["queue_state"], "done")
        self.assertEqual(counts["unable"], 1)

    def test_no_connection_is_unable_with_display_string(self):
        sid = seed_session()
        rid = seed_channel(sid)
        fake = GraphFake()
        counts = run_engine(sid, fake)
        v = get_ver(rid)
        self.assertEqual(v["status"], "UNABLE TO VERIFY")
        self.assertIn("Facebook Not Connected", v["notes"])
        self.assertEqual(fake.calls, [])  # no Graph call was even attempted
        self.assertEqual(counts["unable"], 1)

    def test_name_only_match_is_inconclusive_unable(self):
        connect_fb()
        sid = seed_session()
        rid = seed_channel(sid)
        fake = GraphFake()
        fake.search_handler = lambda q: make_resp(200, {"data": [
            {"id": "P2", "name": "Cooking With Sadiq", "link": "https://www.facebook.com/cws",
             "about": "we sell shoes online", "website": ""}]})
        run_engine(sid, fake)
        v = get_ver(rid)
        self.assertEqual(v["status"], "UNABLE TO VERIFY")  # never FOUND on a guess
        self.assertIn("inconclusive", v["notes"])

    def test_expired_token_marks_unable_and_status_expired(self):
        import db
        connect_fb()
        sid = seed_session()
        rid = seed_channel(sid)
        fake = GraphFake()
        fake.search_handler = lambda q: make_resp(400, {"error": {"code": 190, "message": "Session expired"}})
        run_engine(sid, fake)
        v = get_ver(rid)
        self.assertEqual(v["status"], "UNABLE TO VERIFY")
        self.assertIn("Facebook Connection Expired", v["notes"])
        self.assertEqual(db.get_api_config("facebook")["status"], "Expired")

    def test_duplicate_prevention_second_run_makes_no_calls(self):
        connect_fb()
        sid = seed_session()
        seed_channel(sid)
        fake = GraphFake()
        fake.search_handler = lambda q: make_resp(200, {"data": [FOUND_PAGE]})
        run_engine(sid, fake)
        first = fake.count("search")
        self.assertGreaterEqual(first, 1)
        run_engine(sid, fake)  # second run: channel already finally verified
        self.assertEqual(fake.count("search"), first)

    def test_retry_on_rate_limit_then_found(self):
        connect_fb()
        sid = seed_session()
        rid = seed_channel(sid)
        fbe.ensure_pending(sid)
        seq = [fb.GraphResult(False, kind="rate_limit"),
               fb.GraphResult(True, data={"data": [FOUND_PAGE]})]
        with mock.patch.object(fb, "search_pages", side_effect=seq) as sp, \
             mock.patch.object(fb, "list_managed_pages",
                               return_value=fb.GraphResult(True, data={"data": []})), \
             mock.patch.object(fbe, "_sleep", lambda s: None):
            fbe.run_for_session(sid)
        self.assertEqual(sp.call_count, 2)
        self.assertEqual(get_ver(rid)["status"], "FOUND")

    def test_manual_verification_never_overwritten(self):
        import db
        connect_fb()
        sid = seed_session()
        rid = seed_channel(sid)
        with db.get_db() as c:
            c.execute("INSERT INTO verifications(channel_row_id,status,facebook_url,facebook_page_name,method,verified_date,notes,updated_at,queue_state) "
                      "VALUES(?, 'NOT FOUND', '', '', ?, '2026-01-01', 'checked by hand', '2026-01-01', 'done')",
                      (rid, fb.METHODS[0]))
        fake = GraphFake()
        fake.search_handler = lambda q: make_resp(200, {"data": [FOUND_PAGE]})
        run_engine(sid, fake)
        v = get_ver(rid)
        self.assertEqual(v["status"], "NOT FOUND")
        self.assertEqual(v["method"], fb.METHODS[0])
        self.assertEqual(fake.count("search"), 0)

    def test_resume_pending_after_simulated_restart(self):
        import db
        connect_fb()
        sid = seed_session()
        rid = seed_channel(sid)
        fbe.ensure_pending(sid)
        with db.get_db() as c:  # app closed mid-verification
            c.execute("UPDATE verifications SET queue_state='processing' WHERE channel_row_id=?", (rid,))
        fake = GraphFake()
        fake.search_handler = lambda q: make_resp(200, {"data": [FOUND_PAGE]})
        with mock.patch("providers.http_util.get", side_effect=fake):
            resumed = fbe.resume_pending(wait=True)
        self.assertIn(sid, resumed)
        v = get_ver(rid)
        self.assertEqual(v["status"], "FOUND")
        self.assertEqual(v["queue_state"], "done")

    def test_status_endpoint_exposes_fb_counts(self):
        connect_fb()
        sid = seed_session()
        seed_channel(sid)
        fake = GraphFake()
        fake.search_handler = lambda q: make_resp(200, {"data": [FOUND_PAGE]})
        run_engine(sid, fake)
        client = self.am.app.test_client()
        d = client.get(f"/research/{sid}/status").get_json()
        self.assertEqual(d["facebook_verification"],
                         {"total": 1, "verified": 1, "pending": 0, "unable": 0})


# ---------------------------------------------------------------------------
class TestResultsPagesUnchanged(FlaskBase):
    def test_results_columns_and_reports_only_not_found(self):
        import db
        sid = seed_session()
        r1 = seed_channel(sid, "UCNF1", "Zebra Missing Channel")
        r2 = seed_channel(sid, "UCF22", "Yak Present Channel")
        with db.get_db() as c:
            c.execute("INSERT INTO verifications(channel_row_id,status,method,verified_date,notes,updated_at,queue_state) "
                      "VALUES(?, 'NOT FOUND', ?, '2026-01-01', '', '2026-01-01', 'done')", (r1, fb.METHODS[0]))
            c.execute("INSERT INTO verifications(channel_row_id,status,facebook_url,facebook_page_name,method,verified_date,notes,updated_at,queue_state) "
                      "VALUES(?, 'FOUND', 'https://www.facebook.com/foundchannel', 'Found Channel', ?, '2026-01-01', '', '2026-01-01', 'done')",
                      (r2, fbe.METHOD_AUTO))
        client = self.am.app.test_client()
        body = client.get(f"/results?session={sid}").get_data(as_text=True)
        for header in ("Channel", "Subs", "Format", "Country Evidence", "Score",
                       "Latest Video", "Facebook", "Actions"):
            self.assertIn(f"<th>{header}", body)
        self.assertIn("Zebra Missing Channel", body)
        self.assertIn("Yak Present Channel", body)
        rep = client.get("/verification-reports").get_data(as_text=True)
        self.assertIn("Zebra Missing Channel", rep)
        self.assertNotIn("Yak Present Channel", rep)
        self.assertNotIn("UCF22", rep)


if __name__ == "__main__":
    unittest.main()
