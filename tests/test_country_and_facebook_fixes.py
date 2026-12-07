"""Regression tests for the two user-reported bugs fixed in this pass.

BUG 1 — "Country selection box still shows only one country selected by
default and the country does not change."
Root cause (reproduced before the fix): the Target Country control on
/research/new (and Default Country on /settings) was a free-text
<input list="countries"> + <datalist>, pre-filled with the settings default,
while the backend only accepts an EXACT case-sensitive match of a full
display name. Anything a real user naturally types into a text box —
"United States" (without "(USA)"), "UAE", lowercase "germany" — was rejected,
the form reloaded still showing the default country, and NO session was
created: to the user, "the country does not change". Exact names did save,
and the backend did use the submitted country — the control was the bug.
Fix: a native <select name="country"> with exactly the 11 countries (same
pattern as the Content Format select, which always worked), and the backend
keeps using the submitted value, validated against the 11-list — an invalid
value is a clear validation error, never a silent substitution.

BUG 2 — "Continue with Facebook does not open Facebook; the API &
Integration page comes back."
Root cause: with no developer Meta credentials configured, /facebook/login
rendered a plain status card that looked like the Integrations page, so the
user thought they had been bounced back. Fix: a dedicated, unmistakable
"Facebook Login is not switched on yet" page (big Facebook branding, plain
explanation, an honestly-labelled "Open Facebook website" new-tab button),
plus a persistent "Not Configured — developer setup required" banner on the
Integrations Facebook card. The configured OAuth path is re-verified with
dummy developer credentials: /facebook/login must 302 to
facebook.com/dialog/oauth, and a bad-state callback must be rejected.

All YouTube/Facebook HTTP is mocked at providers.http_util.get — no real
API calls, no real data. Run: python -m unittest discover -s tests
"""
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from providers.countries import COUNTRIES
from providers import facebook as fb
from providers import trends as trends_mod


class _FakeTrendsResult:
    keywords = [{"keyword": "cooking tips", "trend_direction": None, "trend_score": None,
                 "relevance_score": 0.7, "source": "test"}]
    source = "test"
    status = "unavailable"
    note = ""


def _select_options(html, name):
    m = re.search(r'<select[^>]*name="%s"[^>]*>(.*?)</select>' % name, html, re.S)
    if not m:
        return None
    return re.findall(r'<option[^>]*value="([^"]*)"', m.group(1))


class FlaskBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import db
        cls._tmp = tempfile.mkdtemp()
        cls._orig_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(cls._tmp, "test.db")
        db.init_db()
        # The license gate locks New Research / AI / Exports without a valid
        # license; activate a throwaway test license in this temp DB so the
        # behaviour tests below keep exercising the real routes.
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from license_test_helper import activate_test_license
        activate_test_license()
        import app as app_module
        cls.am = app_module
        app_module.app.config["TESTING"] = False
        app_module.app.config["PROPAGATE_EXCEPTIONS"] = False
        # This module sorts FIRST alphabetically and serves the app's first
        # requests, so register the shared "/__boom_test" route NOW (same
        # pattern as test_facebook_engine / test_live_and_hardening): Flask
        # forbids adding routes after the first request, and
        # test_network_resilience relies on this route existing.
        if not any(r.rule == "/__boom_test" for r in app_module.app.url_map.iter_rules()):
            @app_module.app.route("/__boom_test")
            def __boom_test_route():
                raise RuntimeError("simulated unexpected failure")

    @classmethod
    def tearDownClass(cls):
        import db
        db.DB_PATH = cls._orig_db_path


class TestCountrySelectControl(FlaskBase):
    def test_new_research_country_is_native_select_with_exactly_11(self):
        html = self.am.app.test_client().get("/research/new").get_data(as_text=True)
        self.assertIn('<select name="country"', html)
        self.assertNotIn('list="countries"', html)
        self.assertNotIn("<datalist", html)
        self.assertEqual(_select_options(html, "country"), COUNTRIES)
        self.assertEqual(len(COUNTRIES), 11)
        # The settings default is pre-selected, but every option is present.
        self.assertRegex(html, r'<option value="Germany"[^>]*>')

    def test_settings_country_is_native_select_with_exactly_11(self):
        html = self.am.app.test_client().get("/settings").get_data(as_text=True)
        self.assertIn('<select name="default_country"', html)
        self.assertNotIn("<datalist", html)
        self.assertEqual(_select_options(html, "default_country"), COUNTRIES)


class TestCountrySubmission(FlaskBase):
    def _post_research(self, country):
        import db
        with mock.patch.object(trends_mod, "research_keywords", return_value=_FakeTrendsResult()):
            r = self.am.app.test_client().post(
                "/research/new",
                data={"niche": "cooking", "country": country,
                      "content_format": "Mixed", "requested_count": "10"})
        with db.get_db() as c:
            row = c.execute("SELECT id, country FROM sessions ORDER BY id DESC LIMIT 1").fetchone()
        return r, (dict(row) if row else None)

    def _session_count(self):
        import db
        with db.get_db() as c:
            return c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]

    def test_post_saves_exactly_the_selected_country(self):
        for country in ("Germany", "India", "Pakistan"):
            with self.subTest(country=country):
                before = self._session_count()
                r, row = self._post_research(country)
                self.assertEqual(self._session_count(), before + 1)
                self.assertEqual(row["country"], country)
                self.assertIn(f"/research/{row['id']}/keywords", r.headers.get("Location", ""))

    def test_invalid_country_rejected_never_silently_substituted(self):
        for bad in ("United States", "UAE", "germany", "Atlantis", ""):
            with self.subTest(country=bad):
                before = self._session_count()
                r, _row = self._post_research(bad)
                self.assertEqual(self._session_count(), before)  # no session created
                self.assertTrue(r.headers.get("Location", "").endswith("/research/new"))


def _capturing_fake_get(captured):
    """Fake YouTube API at the http_util boundary; records search params."""
    def fake_get(url, params=None, **kwargs):
        params = params or {}
        r = MagicMock()
        r.status_code = 200
        if "search" in url:
            captured.append(dict(params))
            r.json.return_value = {"items": [{"snippet": {"channelId": "UC1"}}]}
        elif "channels" in url:
            st = {"subscriberCount": "5000", "viewCount": "50000", "videoCount": "40"}
            r.json.return_value = {"items": [{"id": "UC1",
                                              "snippet": {"title": "Chan UC1", "publishedAt": "2023-01-01T00:00:00Z",
                                                          "description": "cooking recipes"},
                                              "statistics": st,
                                              "contentDetails": {"relatedPlaylists": {"uploads": "PLUC1"}}}]}
        elif "playlistItems" in url:
            r.json.return_value = {"items": [{"snippet": {"title": "cooking tips video",
                                                          "publishedAt": "2026-01-01T00:00:00Z"},
                                              "contentDetails": {"videoId": "v1"}} for _ in range(5)]}
        elif "videos" in url:
            r.json.return_value = {"items": [{"id": "v1", "contentDetails": {"duration": "PT10M"},
                                              "statistics": {"viewCount": "1000"}}]}
        else:
            r.json.return_value = {}
        return r
    return fake_get


class TestCountryDrivesDiscovery(FlaskBase):
    def _run_for_country(self, country):
        import db
        db.save_api_config("youtube", {"api_key": "FAKE_KEY"}, status="Not Connected")
        _r, row = TestCountrySubmission._post_research(self, country)
        sid = row["id"]
        captured = []
        with mock.patch("providers.http_util.get", side_effect=_capturing_fake_get(captured)):
            self.am._run_discovery(sid)
        with db.get_db() as c:
            s = dict(c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone())
        return s, captured

    def test_germany_uses_de_region_and_language(self):
        s, captured = self._run_for_country("Germany")
        self.assertEqual(s["country"], "Germany")
        self.assertEqual(s["status"], "complete")
        self.assertTrue(captured, "no YouTube search calls were captured")
        for p in captured:
            if "q" in p:  # actual search.list calls (preflight has no q)
                self.assertEqual(p.get("regionCode"), "DE")
                self.assertEqual(p.get("relevanceLanguage"), "de")

    def test_pakistan_uses_pk_region_and_language(self):
        s, captured = self._run_for_country("Pakistan")
        self.assertEqual(s["country"], "Pakistan")
        self.assertEqual(s["status"], "complete")
        self.assertTrue(captured, "no YouTube search calls were captured")
        for p in captured:
            if "q" in p:
                self.assertEqual(p.get("regionCode"), "PK")
                self.assertEqual(p.get("relevanceLanguage"), "ur")


class TestFacebookLoginExperience(FlaskBase):
    def setUp(self):
        # Force the UNCONFIGURED state: no env credentials, no server_config.json.
        self._env = mock.patch.dict(os.environ)
        self._env.start()
        os.environ.pop("META_APP_ID", None)
        os.environ.pop("META_APP_SECRET", None)
        self._cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(fb.__file__))),
                                      "server_config.json")
        self._cfg_backup = None
        if os.path.exists(self._cfg_path):
            with open(self._cfg_path, encoding="utf-8") as f:
                self._cfg_backup = f.read()
            os.remove(self._cfg_path)
        self.assertFalse(fb.developer_configured())

    def tearDown(self):
        if os.path.exists(self._cfg_path):
            os.remove(self._cfg_path)
        if self._cfg_backup is not None:
            with open(self._cfg_path, "w", encoding="utf-8") as f:
                f.write(self._cfg_backup)
        self._env.stop()

    def test_unconfigured_login_shows_dedicated_page(self):
        r = self.am.app.test_client().get("/facebook/login")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("Facebook Login is not switched on yet", html)
        self.assertIn("developer must connect a Meta App", html)
        self.assertIn("one-time setup", html)
        self.assertIn("Your Facebook password is never entered inside CreatorGap AI", html)
        # The honestly-labelled new-tab button to Facebook's real website.
        self.assertIn('href="https://www.facebook.com"', html)
        self.assertIn('target="_blank"', html)
        self.assertIn('rel="noopener"', html)
        self.assertIn("Open Facebook website", html)
        self.assertIn("does <b>not</b> connect", html)
        # It must NOT be the Integrations page in disguise.
        self.assertNotIn("API &amp; Account Integration</h2>", html)

    def test_integrations_shows_not_configured_banner(self):
        html = self.am.app.test_client().get("/integrations").get_data(as_text=True)
        self.assertIn("Status: Not Configured — developer setup required before the \"Continue with Facebook\" button can open the Facebook sign-in page", html)
        self.assertIn("You can still connect right now with an access token below instead", html)

    def test_configured_login_redirects_to_facebook_oauth(self):
        import db
        with open(self._cfg_path, "w", encoding="utf-8") as f:
            json.dump({"META_APP_ID": "DUMMY_APP_ID_123", "META_APP_SECRET": "DUMMY_SECRET_456"}, f)
        self.assertTrue(fb.developer_configured())
        client = self.am.app.test_client()
        r = client.get("/facebook/login")
        self.assertEqual(r.status_code, 302)
        loc = r.headers.get("Location", "")
        self.assertTrue(loc.startswith("https://www.facebook.com/v19.0/dialog/oauth?"), loc)
        self.assertIn("client_id=DUMMY_APP_ID_123", loc)
        self.assertIn("redirect_uri=http%3A%2F%2F127.0.0.1%3A5000%2Ffacebook%2Fcallback", loc)
        self.assertIn("state=", loc)
        # A callback with a WRONG state must be rejected and store nothing.
        r2 = client.get("/facebook/callback?code=FAKECODE&state=wrong-state")
        self.assertEqual(r2.status_code, 302)
        self.assertTrue(r2.headers.get("Location", "").endswith("/integrations"))
        cfg = db.get_api_config("facebook") or {}
        self.assertNotIn("access_token", (cfg.get("config") or {}))


if __name__ == "__main__":
    unittest.main()
