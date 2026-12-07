"""Live-results, stage-transition, DNS/key-leak and hardening tests.

Covers:
 (a) a full MOCK end-to-end research run through EVERY stage — keyword ->
     discovery -> stats -> subscriber filter -> ANALYZING CONTENT FORMAT ->
     ranking -> facebook check -> done — with edge channels (0 videos,
     2 videos, a video with NO statistics object, a deleted playlist entry
     with NO videoId). Before the fix this crashed with KeyError: 'statistics'
     exactly at the filter -> classification transition.
 (b) the status endpoint returns JSON (never HTML) for unknown sessions.
 (c) a running session shows the LIVE panel on Research Results and
     rows.json returns channels committed SO FAR, mid-run.
 (d) DNS failures (NameResolutionError / Errno 11001 — the user's real
     Windows error) produce the DNS-specific friendly message, and NO error
     string anywhere contains an API key or a request URL.
 (e) hardening: double-start guard, session-delete cleanup, unicode exports,
     empty/large database rendering, backup, form validation, stable secret.
Run: python -m unittest discover -s tests
"""
import http.client
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests
import urllib3.exceptions

from providers import http_util
from providers.http_util import FriendlyNetworkError
from providers import youtube as yt


# --------------------------------------------------------------------------
# Mock YouTube data with the edge cases that used to crash classification.
# --------------------------------------------------------------------------
def _ch(cid, subs):
    return {"id": cid,
            "snippet": {"title": f"Chan{cid}", "publishedAt": "2023-01-01T00:00:00Z",
                        "description": "cooking recipes", "country": "PK"},
            "statistics": {"subscriberCount": str(subs), "viewCount": "50000", "videoCount": "40"},
            "contentDetails": {"relatedPlaylists": {"uploads": "PL" + cid}}}

_PLAYLISTS = {
    "PLUC_EDGE": [{"snippet": {"title": "cooking a", "publishedAt": "2026-01-01T00:00:00Z"}, "contentDetails": {"videoId": "e1"}},
                  {"snippet": {"title": "cooking b", "publishedAt": "2026-01-02T00:00:00Z"}, "contentDetails": {"videoId": "e2"}},
                  {"snippet": {"title": "cooking c", "publishedAt": "2026-01-03T00:00:00Z"}, "contentDetails": {"videoId": "e3"}}],
    "PLUC_NOVID": [{"snippet": {"title": "cooking x", "publishedAt": "2026-01-01T00:00:00Z"}, "contentDetails": {"videoId": "n1"}},
                   {"snippet": {"title": "Deleted video", "publishedAt": "2026-01-02T00:00:00Z"}, "contentDetails": {}},
                   {"snippet": {"title": "cooking y", "publishedAt": "2026-01-03T00:00:00Z"}, "contentDetails": {"videoId": "n2"}},
                   {"snippet": {"title": "cooking z", "publishedAt": "2026-01-04T00:00:00Z"}, "contentDetails": {"videoId": "n3"}}],
    "PLUC_EMPTY": [],
    "PLUC_TWO": [{"snippet": {"title": "cooking p", "publishedAt": "2026-01-01T00:00:00Z"}, "contentDetails": {"videoId": "t1"}},
                 {"snippet": {"title": "cooking q", "publishedAt": "2026-01-02T00:00:00Z"}, "contentDetails": {"videoId": "t2"}}],
}
_VIDEOS = {
    # e2 deliberately has NO 'statistics' key — the API omits it for some videos.
    "e1": {"id": "e1", "contentDetails": {"duration": "PT10M"}, "statistics": {"viewCount": "100"}},
    "e2": {"id": "e2", "contentDetails": {"duration": "PT30S"}},
    "e3": {"id": "e3", "contentDetails": {"duration": "PT12M"}, "statistics": {"viewCount": "200"}},
    "n1": {"id": "n1", "contentDetails": {"duration": "PT5M"}, "statistics": {"viewCount": "50"}},
    "n2": {"id": "n2", "contentDetails": {"duration": "PT5M"}, "statistics": {"viewCount": "60"}},
    "n3": {"id": "n3", "contentDetails": {"duration": "PT5M"}, "statistics": {"viewCount": "70"}},
    "t1": {"id": "t1", "contentDetails": {"duration": "PT45S"}, "statistics": {"viewCount": "10"}},
    "t2": {"id": "t2", "contentDetails": {"duration": "PT45S"}, "statistics": {"viewCount": "20"}},
}
_BLOCK_EVENT = None  # when set, the UC_TWO videos call waits on it (mid-run probe)

def fake_get(url, params=None, **kwargs):
    from unittest.mock import MagicMock
    r = MagicMock(); r.status_code = 200
    params = params or {}
    if "search" in url:
        if not params.get("q"):  # preflight probe (no query, no key)
            r.json.return_value = {"items": []}
        else:
            r.json.return_value = {"items": [{"snippet": {"channelId": c}} for c in ("UC_EDGE", "UC_NOVID", "UC_EMPTY", "UC_TWO")]}
    elif "channels" in url:
        r.json.return_value = {"items": [_ch("UC_EDGE", 5000), _ch("UC_NOVID", 8000), _ch("UC_EMPTY", 9000), _ch("UC_TWO", 7000)]}
    elif "playlistItems" in url:
        r.json.return_value = {"items": _PLAYLISTS[params["playlistId"]]}
    elif "videos" in url:
        ids = params["id"].split(",")
        if _BLOCK_EVENT is not None and "t1" in ids:
            _BLOCK_EVENT.wait(timeout=20)
        r.json.return_value = {"items": [_VIDEOS[i] for i in ids if i in _VIDEOS]}
    return r


def dns_error_with_key():
    """The user's exact Windows failure, with a fake API key in the URL —
    exactly what must never reach the screen."""
    import socket as _socket
    cause = urllib3.exceptions.NameResolutionError(
        "www.googleapis.com", None, _socket.gaierror(11001, "getaddrinfo failed"))
    err = requests.exceptions.ConnectionError(
        "HTTPSConnectionPool(host='www.googleapis.com', port=443): Max retries exceeded "
        "with url: /youtube/v3/search?part=snippet&q=camping&type=video&maxResults=25"
        "&order=relevance&key=AIzaTESTSECRET1234567890 "
        "(Caused by NameResolutionError: Failed to resolve 'www.googleapis.com' "
        "([Errno 11001] getaddrinfo failed))")
    err.__cause__ = cause
    return err


class TestSanitizeAndDNS(unittest.TestCase):
    def test_sanitize_strips_urls_and_keys(self):
        raw = ("HTTPSConnectionPool: Max retries exceeded with url: "
               "https://www.googleapis.com/youtube/v3/search?q=x&key=AIzaTESTSECRET1234567890 "
               "Bearer abcdefghijklmnopqrstuvwxyz api_key=sk-1234567890abcdef")
        out = http_util.sanitize(raw)
        self.assertNotIn("AIzaTESTSECRET", out)
        self.assertNotIn("googleapis.com", out)
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", out)
        self.assertNotIn("sk-1234567890abcdef", out)

    def test_dns_failure_becomes_dns_friendly_error_without_key(self):
        sleeps = []
        with mock.patch.object(http_util.SESSION, "request", side_effect=dns_error_with_key()), \
             mock.patch.object(http_util, "_sleep", side_effect=lambda s: sleeps.append(s)):
            with self.assertRaises(FriendlyNetworkError) as ctx:
                http_util.get("https://www.googleapis.com/youtube/v3/search",
                              params={"q": "camping", "key": "AIzaTESTSECRET1234567890"},
                              service="YouTube (Google)")
        e = ctx.exception
        self.assertEqual(e.kind, "dns")
        msg = str(e)
        self.assertIn("DNS lookup failed", msg)
        self.assertIn("could not reach", msg)
        self.assertIn("VPN", msg)
        self.assertNotIn("AIzaTESTSECRET", msg)
        self.assertNotIn("googleapis.com/youtube", msg)
        self.assertNotIn("key=", msg)
        self.assertEqual(len(sleeps), len(http_util.DNS_RETRY_DELAYS))  # extra DNS retries happened

    def test_dns_detection_via_gaierror(self):
        err = requests.exceptions.ConnectionError("boom")
        err.__cause__ = http.client.RemoteDisconnected("x")  # not DNS
        self.assertFalse(http_util.is_dns_failure(err))
        err2 = requests.exceptions.ConnectionError("boom")
        import socket as _s
        err2.__cause__ = _s.gaierror(11001, "getaddrinfo failed")
        self.assertTrue(http_util.is_dns_failure(err2))

    def test_youtube_get_dns_error_is_sanitized(self):
        with mock.patch.object(http_util.SESSION, "request", side_effect=dns_error_with_key()), \
             mock.patch.object(http_util, "_sleep", lambda s: None):
            with self.assertRaises(yt.YouTubeError) as ctx:
                yt._get("search", {"part": "snippet", "q": "camping"}, "AIzaTESTSECRET1234567890")
        self.assertEqual(ctx.exception.kind, "dns")
        self.assertIn("DNS lookup failed", str(ctx.exception))
        self.assertNotIn("AIzaTESTSECRET", str(ctx.exception))
        self.assertNotIn("googleapis.com/youtube/v3", str(ctx.exception))

    def test_youtube_get_connection_error_with_key_url_is_sanitized(self):
        err = requests.exceptions.ConnectionError(
            "HTTPSConnectionPool(host='www.googleapis.com', port=443): Max retries exceeded "
            "with url: /youtube/v3/search?part=snippet&q=x&key=AIzaTESTSECRET1234567890")
        err.__cause__ = http.client.RemoteDisconnected("Remote end closed connection without response")
        with mock.patch.object(http_util.SESSION, "request", side_effect=err):
            with self.assertRaises(yt.YouTubeError) as ctx:
                yt._get("search", {"part": "snippet", "q": "x"}, "AIzaTESTSECRET1234567890")
        self.assertNotIn("AIzaTESTSECRET", str(ctx.exception))
        self.assertNotIn("googleapis.com/youtube", str(ctx.exception))
        self.assertNotIn("key=", str(ctx.exception))


class FlaskBase(unittest.TestCase):
    """Base: isolated temp DB + imported Flask app (same pattern as the
    network-resilience tests)."""

    @classmethod
    def setUpClass(cls):
        import db
        cls._tmp = tempfile.mkdtemp()
        cls._orig_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(cls._tmp, "test.db")
        db.init_db()
        # Activate a throwaway test license in this temp DB (the license gate
        # locks New Research / AI / Exports without one).
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from license_test_helper import activate_test_license
        activate_test_license()
        import app as app_module
        cls.am = app_module
        app_module.app.config["TESTING"] = False
        app_module.app.config["PROPAGATE_EXCEPTIONS"] = False
        # Register the shared "boom" test route NOW, before any test in the
        # suite handles a request: Flask forbids adding routes after the app
        # has served its first request, and test_network_resilience (which
        # owns the boom test) runs after this module.
        if not any(r.rule == "/__boom_test" for r in app_module.app.url_map.iter_rules()):
            @app_module.app.route("/__boom_test")
            def __boom_test_route():
                raise RuntimeError("simulated unexpected failure")

    @classmethod
    def tearDownClass(cls):
        import db
        db.DB_PATH = cls._orig_db_path


class TestLiveResearchFlow(FlaskBase):
    def _make_session(self):
        import db
        with db.get_db() as c:
            cur = c.execute("INSERT INTO sessions(niche,country,content_format,requested_count,status,created_at,updated_at) "
                            "VALUES('Cooking','Pakistan','Mixed',10,'keywords_ready','2026-01-01','2026-01-01')")
            sid = cur.lastrowid
            c.execute("INSERT INTO keywords(session_id,keyword,country,niche,relevance_score,source,research_date,selected) "
                      "VALUES(?,?,?,?,0.9,'test','2026-01-01',1)", (sid, "cooking", "Pakistan", "Cooking"))
        return sid

    def test_end_to_end_all_stages_edge_channels_and_live_commit(self):
        global _BLOCK_EVENT
        import db
        db.save_api_config("youtube", {"api_key": "FAKE_KEY"}, status="Not Connected")
        sid = self._make_session()
        client = self.am.app.test_client()
        _BLOCK_EVENT = threading.Event()
        stages_seen, statuses = [], []
        try:
            with mock.patch("providers.http_util.get", side_effect=fake_get):
                t = threading.Thread(target=self.am._run_discovery, args=(sid,), daemon=True)
                t.start()
                # Poll the status endpoint while the run is in flight: it must
                # be valid JSON at EVERY moment, with the required fields.
                deadline = time.time() + 30
                saw_live_rows = False
                while time.time() < deadline:
                    r = client.get(f"/research/{sid}/status")
                    self.assertTrue(r.content_type.startswith("application/json"), r.content_type)
                    d = r.get_json()
                    for field in ("status", "stage", "stages", "discovered", "qualified", "displayed", "error", "session_id"):
                        self.assertIn(field, d)
                    statuses.append(d["status"])
                    if d["stage"]:
                        stages_seen.append(d["stage"])
                    rows = client.get(f"/results/{sid}/rows.json").get_json()
                    if d["status"] == "running" and len(rows["rows"]) >= 3:
                        saw_live_rows = True
                        break
                    time.sleep(0.05)
                # UC_EDGE/UC_NOVID/UC_EMPTY were committed LIVE while UC_TWO
                # was still being analyzed (its videos call is blocked).
                self.assertTrue(saw_live_rows, f"never saw live rows mid-run; statuses={statuses}")
                _BLOCK_EVENT.set()
                t.join(timeout=30)
        finally:
            _BLOCK_EVENT = None
        self.assertIn("Analyzing content formats", stages_seen)
        d = client.get(f"/research/{sid}/status").get_json()
        self.assertEqual(d["status"], "complete")
        self.assertEqual(d["discovered"], 4)
        self.assertEqual(d["qualified"], 4)
        with db.get_db() as c:
            s = c.execute("SELECT status, discovered_count, qualified_count FROM sessions WHERE id=?", (sid,)).fetchone()
            chans = {r["channel_id"]: r["content_format"] for r in
                     c.execute("SELECT channel_id, content_format FROM channels WHERE session_id=? AND qualified=1", (sid,)).fetchall()}
        self.assertEqual(s["status"], "complete")
        self.assertEqual((s["discovered_count"], s["qualified_count"]), (4, 4))
        # The edge channels classified honestly instead of crashing the run:
        self.assertEqual(chans["UC_EDGE"], "Mixed")        # video w/o statistics still counted via duration
        self.assertEqual(chans["UC_NOVID"], "Long-form")   # deleted entry (no videoId) skipped safely
        self.assertEqual(chans["UC_EMPTY"], "Needs Review")  # 0 videos
        self.assertEqual(chans["UC_TWO"], "Needs Review")    # only 2 videos

    def test_status_unknown_session_is_json_not_html(self):
        client = self.am.app.test_client()
        r = client.get("/research/999999/status")
        self.assertTrue(r.content_type.startswith("application/json"), r.content_type)
        d = r.get_json()
        self.assertEqual(d["status"], "unknown")
        self.assertNotIn("<html", r.get_data(as_text=True).lower())

    def test_dns_failure_recorded_friendly_in_session(self):
        import db
        db.save_api_config("youtube", {"api_key": "FAKE_KEY"}, status="Not Connected")
        sid = self._make_session()
        dns_err = yt.YouTubeError(http_util.dns_message("YouTube (Google)"), kind="dns")
        with mock.patch.object(self.am.yt, "preflight", side_effect=dns_err):
            self.am._run_discovery(sid)  # must NOT raise
        p = self.am.PROGRESS[sid]
        self.assertEqual(p["status"], "error")
        self.assertIn("DNS lookup failed", p["error"])
        self.assertNotIn("AIza", p["error"])
        with db.get_db() as c:
            s = c.execute("SELECT status, error FROM sessions WHERE id=?", (sid,)).fetchone()
        self.assertEqual(s["status"], "error")
        self.assertIn("DNS lookup failed", s["error"])


class TestLivePanelAndRows(FlaskBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import db
        with db.get_db() as c:
            cur = c.execute("INSERT INTO sessions(niche,country,content_format,requested_count,status,stage,discovered_count,qualified_count,created_at,updated_at) "
                            "VALUES('Live Niche','Pakistan','Mixed',10,'running','Analyzing content formats',12,2,'2026-01-01','2026-01-01')")
            cls.sid = cur.lastrowid
            for i, (cid, q) in enumerate((("UCLIVE1", 1), ("UCLIVE2", 1), ("UCNOTQ", 0))):
                cur = c.execute("INSERT INTO channels(session_id,channel_id,name,url,subscriber_count,content_format,overall_score,qualified) "
                                "VALUES(?,?,?,?,?,?,?,?)", (cls.sid, cid, f"Live Chan {cid}", f"https://www.youtube.com/channel/{cid}", 5000, "Mixed", 0.9, q))
                if q:
                    c.execute("INSERT INTO verifications(channel_row_id,status,updated_at) VALUES(?, 'UNABLE TO VERIFY', '2026-01-01')", (cur.lastrowid,))

    def test_results_page_shows_live_panel(self):
        client = self.am.app.test_client()
        body = client.get(f"/results?session={self.sid}").get_data(as_text=True)
        self.assertIn("Active Research — LIVE", body)
        self.assertIn('id="live-panel"', body)
        self.assertIn(f'data-session-id="{self.sid}"', body)
        self.assertIn("Analyzing content formats", body)

    def test_results_no_param_prefers_running_session(self):
        client = self.am.app.test_client()
        body = client.get("/results").get_data(as_text=True)
        self.assertIn("Active Research — LIVE", body)
        self.assertIn("Live Niche", body)

    def test_rows_json_returns_only_qualified_committed_so_far(self):
        client = self.am.app.test_client()
        r = client.get(f"/results/{self.sid}/rows.json")
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual(d["status"], "running")
        names = sorted(row["name"] for row in d["rows"])
        self.assertEqual(names, ["Live Chan UCLIVE1", "Live Chan UCLIVE2"])  # UCNOTQ excluded
        self.assertEqual(d["summary"]["qualified"], 2)

    def test_history_and_dashboard_link_to_live_progress(self):
        client = self.am.app.test_client()
        self.assertIn(f"/research/{self.sid}/progress", client.get("/history").get_data(as_text=True))
        self.assertIn("Live Progress", client.get("/").get_data(as_text=True))
        r = client.get(f"/research/{self.sid}/progress")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Research in Progress", r.get_data(as_text=True))


class TestHardening(FlaskBase):
    def test_double_start_guard(self):
        import db
        with db.get_db() as c:
            cur = c.execute("INSERT INTO sessions(niche,country,content_format,requested_count,status,created_at,updated_at) "
                            "VALUES('Guard','Pakistan','Mixed',5,'running','2026-01-01','2026-01-01')")
            sid = cur.lastrowid
            cur = c.execute("INSERT INTO sessions(niche,country,content_format,requested_count,status,created_at,updated_at) "
                            "VALUES('Other','Pakistan','Mixed',5,'keywords_ready','2026-01-01','2026-01-01')")
            sid2 = cur.lastrowid
        dummy = threading.Thread(target=time.sleep, args=(3,), daemon=True)
        dummy.start()
        self.am.THREADS[sid] = dummy
        try:
            client = self.am.app.test_client()
            r = client.get(f"/research/{sid}/run")  # same session: no new thread
            self.assertEqual(r.status_code, 200)
            self.assertIs(self.am.THREADS[sid], dummy)
            r2 = client.get(f"/research/{sid2}/run")  # other session: redirected to the running one
            self.assertEqual(r2.status_code, 302)
            self.assertIn(f"/research/{sid}/progress", r2.headers["Location"])
        finally:
            self.am.THREADS.pop(sid, None)
            dummy.join(timeout=5)

    def test_session_delete_cleans_orphans_saved_survive(self):
        import db
        with db.get_db() as c:
            cur = c.execute("INSERT INTO sessions(niche,country,content_format,requested_count,status,created_at,updated_at) "
                            "VALUES('Del','Pakistan','Mixed',5,'complete','2026-01-01','2026-01-01')")
            sid = cur.lastrowid
            cur = c.execute("INSERT INTO channels(session_id,channel_id,name,url,subscriber_count,qualified) VALUES(?,?,?,?,?,1)",
                            (sid, "UCDEL", "Del Chan", "https://www.youtube.com/channel/UCDEL", 5000))
            rid = cur.lastrowid
            c.execute("INSERT INTO verifications(channel_row_id,status,updated_at) VALUES(?, 'FOUND', '2026-01-01')", (rid,))
            c.execute("INSERT INTO saved_channels(channel_id,name,url,subscriber_count,niche,country,content_format,saved_at) "
                      "VALUES('UCDEL','Del Chan','https://www.youtube.com/channel/UCDEL',5000,'Del','Pakistan','Mixed','2026-01-01')")
        client = self.am.app.test_client()
        r = client.post(f"/history/{sid}/delete")
        self.assertEqual(r.status_code, 302)
        with db.get_db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM sessions WHERE id=?", (sid,)).fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM channels WHERE session_id=?", (sid,)).fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM verifications WHERE channel_row_id=?", (rid,)).fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM saved_channels WHERE channel_id='UCDEL'").fetchone()[0], 1)

    def test_exports_unicode_bom_and_empty(self):
        import db
        with db.get_db() as c:
            c.execute("INSERT OR REPLACE INTO saved_channels(channel_id,name,url,subscriber_count,niche,country,content_format,notes,saved_at) "
                      "VALUES('UCUNI',?, 'https://www.youtube.com/channel/UCUNI', 5000, 'Niche', 'Pakistan', 'Mixed', '', '2026-01-01')",
                      ("اردو چینل 😀, \"quoted\"",))
        client = self.am.app.test_client()
        r = client.get("/export/saved.csv")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data.startswith(b"\xef\xbb\xbf"))  # UTF-8 BOM for Excel
        self.assertIn("اردو چینل 😀".encode("utf-8"), r.data)
        self.assertNotIn(b"api_key", r.data)
        r2 = client.get("/export/saved.xlsx")
        self.assertEqual(r2.status_code, 200)
        self.assertIn(b"PK", r2.data[:4])

    def test_backup_download_works(self):
        client = self.am.app.test_client()
        r = client.get("/settings/backup")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data.startswith(b"SQLite format 3"))

    def test_large_database_results_render(self):
        import db
        with db.get_db() as c:
            cur = c.execute("INSERT INTO sessions(niche,country,content_format,requested_count,status,discovered_count,qualified_count,created_at,updated_at) "
                            "VALUES('Big','Pakistan','Mixed',20,'complete',200,200,'2026-01-01','2026-01-01')")
            sid = cur.lastrowid
            c.executemany("INSERT INTO channels(session_id,channel_id,name,url,subscriber_count,content_format,overall_score,qualified) VALUES(?,?,?,?,?,?,?,1)",
                          [(sid, f"UC{i}", f"بڑا چینل {i} 😀 " + "x" * 120, f"https://www.youtube.com/channel/UC{i}", 1000 + i, "Mixed", 0.5) for i in range(200)])
        client = self.am.app.test_client()
        self.assertEqual(client.get(f"/results?session={sid}").status_code, 200)
        self.assertEqual(client.get(f"/results?session={sid}&q=UC1&sort=subs").status_code, 200)
        self.assertEqual(client.get(f"/results?session={sid}&sort=banana").status_code, 200)

    def test_form_validation(self):
        import db
        client = self.am.app.test_client()
        with db.get_db() as c:
            before = c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        r = client.post("/research/new", data={"niche": "  ", "country": "Pakistan", "content_format": "Mixed", "requested_count": "10"})
        self.assertEqual(r.status_code, 302)
        r = client.post("/research/new", data={"niche": "Cooking", "country": "Canada", "content_format": "Mixed", "requested_count": "10"})
        self.assertEqual(r.status_code, 302)
        with db.get_db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], before)
        # Invalid requested_count falls back to 10 instead of crashing (trends mocked).
        stub = types.SimpleNamespace(keywords=[], source="test", status="unavailable", note="")
        with mock.patch.object(self.am.trends_mod, "research_keywords", return_value=stub):
            r = client.post("/research/new", data={"niche": "Cooking", "country": "Pakistan", "content_format": "Mixed", "requested_count": "abc"})
        self.assertEqual(r.status_code, 302)
        with db.get_db() as c:
            row = c.execute("SELECT requested_count FROM sessions WHERE niche='Cooking' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(row["requested_count"], 10)
        # Invalid theme is rejected, not saved.
        db.set_setting("theme", "dark")
        client.post("/settings", data={"theme": "banana"})
        self.assertEqual(db.get_setting("theme"), "dark")
        # Keyword add: empty rejected, duplicate rejected.
        with db.get_db() as c:
            k0 = c.execute("SELECT COUNT(*) FROM keywords WHERE session_id IS NULL").fetchone()[0]
        client.post("/keywords/add", data={"keyword": "   "})
        client.post("/keywords/add", data={"keyword": "unique kw"})
        client.post("/keywords/add", data={"keyword": "unique kw"})
        with db.get_db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM keywords WHERE session_id IS NULL").fetchone()[0], k0 + 1)

    def test_secret_key_is_stable_across_loads(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "secret_key.txt")
        self.assertTrue(os.path.exists(path))
        with open(path, encoding="utf-8") as f:
            on_disk = f.read().strip()
        self.assertEqual(self.am.app.secret_key, on_disk)
        self.assertEqual(self.am._load_secret_key(), on_disk)


class TestEmptyDatabase(FlaskBase):
    def test_all_main_pages_render_on_empty_db(self):
        client = self.am.app.test_client()
        for path in ("/", "/research/new", "/results", "/verification-reports", "/history",
                     "/saved", "/keywords", "/exports", "/integrations", "/settings",
                     "/assistant/openai", "/assistant/anthropic", "/assistant/gemini"):
            r = client.get(path)
            self.assertEqual(r.status_code, 200, f"{path} -> {r.status_code}")


if __name__ == "__main__":
    unittest.main()
