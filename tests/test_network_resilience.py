"""Network-resilience tests: a dropped connection (http.client.RemoteDisconnected,
wrapped by requests as ConnectionError — the Windows user's exact error) must
NEVER crash the app or a research run. Every provider must convert it into a
friendly, handled error. Run: python -m unittest discover -s tests"""
import http.client
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests

from providers import http_util
from providers.http_util import FriendlyNetworkError
from providers import youtube as yt
from providers import ai_providers as ai
from providers import trends as trends_mod


def remote_disconnected_error():
    """Build the exact failure the user saw: requests ConnectionError whose
    cause is http.client.RemoteDisconnected."""
    err = requests.exceptions.ConnectionError(
        "HTTPSConnectionPool(host='www.googleapis.com', port=443): Max retries exceeded")
    err.__cause__ = http.client.RemoteDisconnected("Remote end closed connection without response")
    return err


class TestHttpUtil(unittest.TestCase):
    def test_connection_error_becomes_friendly(self):
        with mock.patch.object(http_util.SESSION, "request", side_effect=remote_disconnected_error()):
            with self.assertRaises(FriendlyNetworkError) as ctx:
                http_util.get("https://www.googleapis.com/youtube/v3/search", service="YouTube (Google)")
        msg = str(ctx.exception)
        self.assertIn("interrupted", msg)
        self.assertIn("check your internet connection", msg)
        self.assertNotIn("Traceback", msg)
        self.assertNotIn("RemoteDisconnected", msg)

    def test_raw_remote_disconnected_becomes_friendly(self):
        raw = http.client.RemoteDisconnected("Remote end closed connection without response")
        with mock.patch.object(http_util.SESSION, "request", side_effect=raw):
            with self.assertRaises(FriendlyNetworkError):
                http_util.get("https://example.com", service="Example")

    def test_timeout_becomes_friendly(self):
        with mock.patch.object(http_util.SESSION, "request", side_effect=requests.exceptions.ConnectTimeout("timed out")):
            with self.assertRaises(FriendlyNetworkError):
                http_util.get("https://example.com", service="Example")

    def test_is_connection_failure_detects_wrapped(self):
        wrapped = yt.YouTubeError("boom")
        wrapped.__cause__ = FriendlyNetworkError("YouTube (Google)", http.client.RemoteDisconnected("x"))
        self.assertTrue(http_util.is_connection_failure(wrapped))
        self.assertTrue(http_util.is_connection_failure(remote_disconnected_error()))
        self.assertFalse(http_util.is_connection_failure(ValueError("nope")))


class TestYouTubeProvider(unittest.TestCase):
    def test_get_raises_friendly_youtube_error(self):
        with mock.patch.object(http_util.SESSION, "request", side_effect=remote_disconnected_error()):
            with self.assertRaises(yt.YouTubeError) as ctx:
                yt._get("search", {"part": "snippet", "q": "x"}, "fake-key")
        msg = str(ctx.exception)
        self.assertIn("interrupted", msg)
        self.assertNotIn("RemoteDisconnected", msg)
        self.assertNotIn("Traceback", msg)

    def test_test_key_returns_friendly_failure_not_exception(self):
        with mock.patch.object(http_util.SESSION, "request", side_effect=remote_disconnected_error()):
            ok, msg = yt.test_key("fake-key")
        self.assertFalse(ok)
        self.assertIn("interrupted", msg)


class TestAIProviders(unittest.TestCase):
    def test_test_key_connection_drop_is_friendly_result(self):
        for provider in ("openai", "anthropic", "gemini"):
            with mock.patch.object(http_util.SESSION, "request", side_effect=remote_disconnected_error()):
                ok, msg = ai.test_key(provider, "fake-key")
            self.assertFalse(ok, provider)
            self.assertIn("interrupted", msg, provider)
            self.assertNotIn("RemoteDisconnected", msg, provider)

    def test_chat_connection_drop_raises_friendly(self):
        with mock.patch.object(http_util.SESSION, "request", side_effect=remote_disconnected_error()):
            with self.assertRaises(FriendlyNetworkError) as ctx:
                ai.chat("openai", "fake-key", "gpt-4o-mini", [{"role": "user", "content": "hi"}])
        self.assertIn("interrupted", str(ctx.exception))


class TestTrendsFallback(unittest.TestCase):
    def test_remote_disconnected_falls_back_to_offline_expansion(self):
        # v1.3.0: keyword research now tries several live sources (YouTube
        # suggestions, Trends, title mining). The fallback test must make ALL
        # of them fail — patching only the Trends provider is no longer
        # enough, because the suggestions source would still answer.
        with mock.patch.object(trends_mod, "youtube_suggestions", return_value=[]), \
             mock.patch.object(trends_mod, "trends_queries", return_value=[]), \
             mock.patch.object(trends_mod, "title_phrases", return_value=[]), \
             mock.patch.object(trends_mod.PyTrendsProvider, "get_keywords",
                               side_effect=http.client.RemoteDisconnected("Remote end closed connection without response")):
            result = trends_mod.research_keywords("Cooking", "Pakistan")
        # Keyword research still completes, honestly labelled unavailable.
        self.assertEqual(result.status, "unavailable")
        self.assertGreater(len(result.keywords), 0)
        self.assertTrue(all(k["trend_score"] is None for k in result.keywords))
        self.assertTrue(all(k["source"].startswith("Template fallback") for k in result.keywords))

    def test_connection_error_falls_back_to_offline_expansion(self):
        with mock.patch.object(trends_mod, "youtube_suggestions", return_value=[]), \
             mock.patch.object(trends_mod, "trends_queries", return_value=[]), \
             mock.patch.object(trends_mod, "title_phrases", return_value=[]), \
             mock.patch.object(trends_mod.PyTrendsProvider, "get_keywords",
                               side_effect=requests.exceptions.ConnectionError("dropped")):
            result = trends_mod.research_keywords("Cooking", "Pakistan")
        self.assertEqual(result.status, "unavailable")
        self.assertGreater(len(result.keywords), 0)


class TestAppLevelHandling(unittest.TestCase):
    """Flask-level: Test-connection buttons, AI chat and the research thread
    must return friendly handled results — never a 500 traceback page."""

    @classmethod
    def setUpClass(cls):
        import db
        cls._tmp = tempfile.mkdtemp()
        cls._orig_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(cls._tmp, "test.db")
        db.init_db()
        # Activate a throwaway test license in this temp DB (the license gate
        # locks AI assistants without one).
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from license_test_helper import activate_test_license
        activate_test_license()
        import app as app_module
        cls.app_module = app_module
        app_module.app.config["TESTING"] = False
        app_module.app.config["PROPAGATE_EXCEPTIONS"] = False
        db.save_api_config("openai", {"api_key": "sk-test"}, status="Not Connected")
        db.save_api_config("youtube", {"api_key": "yt-test"}, status="Not Connected")

        try:
            @app_module.app.route("/__boom_test")
            def __boom():
                raise RuntimeError("simulated unexpected failure")
        except AssertionError:
            # Another test module (test_live_and_hardening) already registered
            # the identical route before the app served its first request —
            # Flask forbids late registration, and the shared route is enough.
            pass

    @classmethod
    def tearDownClass(cls):
        import db
        db.DB_PATH = cls._orig_db_path

    def test_integration_test_button_connection_drop(self):
        import db
        client = self.app_module.app.test_client()
        with mock.patch.object(http_util.SESSION, "request", side_effect=remote_disconnected_error()):
            r = client.post("/integrations/openai/test", follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        body = r.get_data(as_text=True)
        self.assertIn("interrupted", body)
        self.assertNotIn("Traceback", body)
        self.assertEqual(db.get_api_config("openai")["status"], "Connection Error")

    def test_assistant_send_connection_drop(self):
        import db
        client = self.app_module.app.test_client()
        with mock.patch.object(http_util.SESSION, "request", side_effect=remote_disconnected_error()):
            r = client.post("/assistant/openai/send",
                            data={"message": "hello", "model": "gpt-4o-mini"},
                            follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        body = r.get_data(as_text=True)
        self.assertIn("interrupted", body)
        self.assertNotIn("Traceback", body)
        self.assertEqual(db.get_api_config("openai")["status"], "Connection Error")

    def test_research_thread_network_failure_is_friendly_and_recorded(self):
        import db
        am = self.app_module
        with db.get_db() as c:
            cur = c.execute(
                "INSERT INTO sessions(niche,country,content_format,requested_count,status,created_at,updated_at) "
                "VALUES('Cooking','Pakistan','Mixed',5,'keywords_ready','2026-01-01','2026-01-01')")
            sid = cur.lastrowid
        net_err = yt.YouTubeError(http_util.friendly_message("YouTube (Google)"))
        net_err.__cause__ = FriendlyNetworkError("YouTube (Google)", http.client.RemoteDisconnected("x"))
        with mock.patch.object(am.yt, "discover", side_effect=net_err):
            am._run_discovery(sid)  # must NOT raise
        p = am.PROGRESS[sid]
        self.assertEqual(p["status"], "error")
        self.assertIn("interrupted", p["error"])
        self.assertIn("saved", p["error"])
        self.assertNotIn("Traceback", p["error"])
        self.assertTrue(p["error_stage"])
        with db.get_db() as c:
            s = c.execute("SELECT status, error FROM sessions WHERE id=?", (sid,)).fetchone()
        self.assertEqual(s["status"], "error")
        self.assertIn("interrupted", s["error"])

    def test_unexpected_exception_renders_friendly_error_page(self):
        client = self.app_module.app.test_client()
        r = client.get("/__boom_test")
        self.assertEqual(r.status_code, 500)
        body = r.get_data(as_text=True)
        self.assertIn("Something went wrong", body)
        self.assertNotIn("Traceback", body)
        self.assertNotIn("RuntimeError", body)


if __name__ == "__main__":
    unittest.main()
