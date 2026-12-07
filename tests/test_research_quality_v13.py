"""Research-quality upgrade tests (v1.3.0) — the user's six reported problems.

 1. Country filter too loose: a channel whose YouTube country differs from
    the selected country is EXCLUDED from qualified results; a channel with
    no country metadata is kept only on genuine regional evidence and is
    labelled "Country relevance uncertain" (never invented).
 2. Keywords were formulaic templates: the rebuilt engine uses real sources
    (YouTube suggestions, Trends, AI, title mining) and caps template
    fallback keywords, which are honestly labelled.
 3. Format filter ignored: Shorts/Long-form selections now ENFORCE the
    format (Shorts needs a Shorts majority; Needs Review excluded), with
    plain-words labels like "Shorts Only · 92% Shorts".
 4. Same channels repeat: channels shown for the same niche within 30 days
    are excluded; 31–90 days get a freshness penalty; other niches unaffected.
 5. Virality ranking: more subscribers with fewer videos outranks the same
    subscribers spread over many videos.
 6. Keyword sources are visible on the review page (source column).

All YouTube/Trends calls are mocked — no real API, no real data claimed.
Run: python -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from providers import youtube as yt
from providers import trends as trends_mod


# ---------------------------------------------------------------------------
# Mock YouTube API
# ---------------------------------------------------------------------------
def _video_entry(vid, title, duration, views):
    return {"vid": vid, "title": title, "duration": duration, "views": views}

def make_fake(channels, playlists):
    """channels: {cid: dict(subs, country, views, videos, desc, playlist)}
    playlists: {playlist_id: [video_entry, ...]}"""
    def fake_get(url, params=None, **kwargs):
        r = MagicMock(); r.status_code = 200
        params = params or {}
        if "search" in url:
            r.json.return_value = {"items": [{"snippet": {"channelId": cid}} for cid in channels]}
        elif "channels" in url:
            items = []
            for cid in params["id"].split(","):
                c = channels[cid]
                snip = {"title": f"Chan {cid}", "publishedAt": "2023-01-01T00:00:00Z",
                        "description": c.get("desc", "camping")}
                if c.get("country"):
                    snip["country"] = c["country"]
                items.append({"id": cid, "snippet": snip,
                              "statistics": {"subscriberCount": str(c["subs"]),
                                             "viewCount": str(c.get("views", 50000)),
                                             "videoCount": str(c.get("videos", 40))},
                              "contentDetails": {"relatedPlaylists": {"uploads": c.get("playlist", "PL" + cid)}}})
            r.json.return_value = {"items": items}
        elif "playlistItems" in url:
            vids = playlists.get(params["playlistId"], [])
            r.json.return_value = {"items": [
                {"snippet": {"title": v["title"], "publishedAt": "2026-01-01T00:00:00Z"},
                 "contentDetails": {"videoId": v["vid"]}} for v in vids]}
        elif "videos" in url:
            by_id = {v["vid"]: v for vs in playlists.values() for v in vs}
            r.json.return_value = {"items": [
                {"id": vid, "contentDetails": {"duration": by_id[vid]["duration"]},
                 "statistics": {"viewCount": str(by_id[vid]["views"])}}
                for vid in params["id"].split(",") if vid in by_id]}
        return r
    return fake_get

SHORT = _video_entry("s1", "camping short", "PT30S", 100)
LONG = _video_entry("l1", "camping long video", "PT10M", 1000)

def _mixed_playlist(prefix, shorts_n, longs_n):
    out = []
    for i in range(shorts_n):
        out.append(_video_entry(f"{prefix}s{i}", "camping short clip", "PT30S", 100))
    for i in range(longs_n):
        out.append(_video_entry(f"{prefix}l{i}", "camping long video", "PT10M", 1000))
    return out


class TestCountryStrict(unittest.TestCase):
    def test_mismatched_api_country_excluded(self):
        channels = {
            "UC_DE": {"subs": 5000, "country": "DE", "desc": "camping in germany"},
            "UC_PK": {"subs": 5000, "country": "PK", "desc": "camping pakistan"},
            "UC_NONE": {"subs": 5000, "country": None, "desc": "camping pakistan videos urdu"},
        }
        playlists = {f"PL{cid}": _mixed_playlist(cid, 5, 5) for cid in channels}
        with mock.patch("providers.http_util.get", side_effect=make_fake(channels, playlists)):
            _c, qualified = yt.discover("KEY", "camping", "Pakistan", "Mixed", ["camping"], 10)
        ids = [q["channel_id"] for q in qualified]
        self.assertNotIn("UC_DE", ids, "a channel whose YouTube country is DE must not appear in a Pakistan research")
        self.assertIn("UC_PK", ids)
        self.assertIn("UC_NONE", ids)
        pk = next(q for q in qualified if q["channel_id"] == "UC_PK")
        self.assertEqual(pk["country_evidence_type"], "Verified country")
        none_ch = next(q for q in qualified if q["channel_id"] == "UC_NONE")
        # No API country metadata: kept on genuine regional evidence, labelled honestly.
        self.assertIn(none_ch["country_evidence_type"],
                      ("Likely target audience", "Country relevance uncertain"))
        self.assertIsNone(none_ch["channel_country"])

    def test_uncertain_channel_demoted_not_invented(self):
        # No country metadata and no regional signals at all: kept, but with
        # a low country score and the uncertain label (country never invented).
        channels = {"UC_X": {"subs": 5000, "country": None, "desc": "random cooking channel"}}
        playlists = {"PLUC_X": _mixed_playlist("UC_X", 5, 5)}
        with mock.patch("providers.http_util.get", side_effect=make_fake(channels, playlists)):
            _c, qualified = yt.discover("KEY", "camping", "Pakistan", "Mixed", ["camping"], 10)
        self.assertEqual(len(qualified), 1)
        self.assertEqual(qualified[0]["country_evidence_type"], "Country relevance uncertain")
        self.assertLessEqual(qualified[0]["country_relevance"], 0.4)
        self.assertIsNone(qualified[0]["channel_country"])


class TestFormatEnforcement(unittest.TestCase):
    def _run(self, fmt):
        channels = {
            "UC_SHORTS": {"subs": 5000, "country": "PK", "desc": "camping"},
            "UC_LONG": {"subs": 5000, "country": "PK", "desc": "camping"},
            "UC_FEW": {"subs": 5000, "country": "PK", "desc": "camping"},
        }
        playlists = {
            "PLUC_SHORTS": _mixed_playlist("UC_SHORTS", 9, 1),   # 90% Shorts
            "PLUC_LONG": _mixed_playlist("UC_LONG", 1, 9),       # 10% Shorts
            "PLUC_FEW": _mixed_playlist("UC_FEW", 2, 0),         # only 2 videos -> Needs Review
        }
        with mock.patch("providers.http_util.get", side_effect=make_fake(channels, playlists)):
            _c, qualified = yt.discover("KEY", "camping", "Pakistan", fmt, ["camping"], 10)
        return {q["channel_id"]: q for q in qualified}

    def test_shorts_selection_enforced(self):
        q = self._run("Shorts")
        self.assertIn("UC_SHORTS", q)
        self.assertNotIn("UC_LONG", q, "a 10%-Shorts channel must not appear in a Shorts research")
        self.assertNotIn("UC_FEW", q, "a Needs Review channel must not appear in a Shorts research")
        self.assertEqual(q["UC_SHORTS"]["format_detail"], "Shorts Only")
        self.assertAlmostEqual(q["UC_SHORTS"]["shorts_ratio"], 0.9, places=2)

    def test_longform_selection_enforced(self):
        q = self._run("Long-form")
        self.assertIn("UC_LONG", q)
        self.assertEqual(q["UC_LONG"]["format_detail"], "Long-form Only")
        self.assertNotIn("UC_SHORTS", q, "a 90%-Shorts channel must not appear in a Long-form research")
        self.assertNotIn("UC_FEW", q)

    def test_mixed_keeps_everything(self):
        q = self._run("Mixed")
        self.assertEqual(set(q), {"UC_SHORTS", "UC_LONG", "UC_FEW"})
        self.assertEqual(q["UC_FEW"]["content_format"], "Needs Review")

    def test_format_detail_labels(self):
        self.assertEqual(yt.format_detail(0.95), "Shorts Only")
        self.assertEqual(yt.format_detail(0.75), "Mostly Shorts")
        self.assertEqual(yt.format_detail(0.6), "More Shorts than Long")
        self.assertEqual(yt.format_detail(0.4), "More Long than Shorts")
        self.assertEqual(yt.format_detail(0.2), "Mostly Long-form")
        self.assertEqual(yt.format_detail(0.05), "Long-form Only")
        self.assertEqual(yt.format_detail(None), "Needs Review")


class TestRepeatRule(unittest.TestCase):
    def setUp(self):
        import db
        self._tmp = tempfile.mkdtemp()
        self._orig = db.DB_PATH
        db.DB_PATH = os.path.join(self._tmp, "test.db")
        db.init_db()

    def tearDown(self):
        import db
        db.DB_PATH = self._orig

    def _run(self, history_check):
        channels = {"UC_A": {"subs": 5000, "country": "PK", "desc": "camping pakistan"}}
        playlists = {"PLUC_A": _mixed_playlist("UC_A", 5, 5)}
        with mock.patch("providers.http_util.get", side_effect=make_fake(channels, playlists)):
            _c, qualified = yt.discover("KEY", "camping", "Pakistan", "Mixed", ["camping"], 10,
                                        history_check=history_check)
        return qualified

    def test_shown_10_days_ago_excluded(self):
        import db
        shown = (datetime.now() - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S")
        db.record_shown("UC_A", "camping", shown_at=shown)
        q = self._run(lambda cid, niche: (lambda d, _t: ("recent", d) if d is not None and d <= 30 else (("aged", d) if d is not None and d <= 90 else None))(*db.history_status(cid, niche)))
        self.assertEqual(q, [], "channel shown 10 days ago for the same niche must be excluded")

    def test_shown_40_days_ago_eligible_with_penalty(self):
        import db
        shown = (datetime.now() - timedelta(days=40)).strftime("%Y-%m-%d %H:%M:%S")
        db.record_shown("UC_A", "camping", shown_at=shown)
        hc = lambda cid, niche: (lambda d, _t: ("recent", d) if d is not None and d <= 30 else (("aged", d) if d is not None and d <= 90 else None))(*db.history_status(cid, niche))
        penalised = self._run(hc)
        self.assertEqual(len(penalised), 1)
        fresh = self._run(None)
        self.assertEqual(len(fresh), 1)
        self.assertLess(penalised[0]["overall_score"], fresh[0]["overall_score"],
                        "a channel shown 31–90 days ago must rank lower than the same channel never shown")

    def test_different_niche_unaffected(self):
        import db
        shown = (datetime.now() - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S")
        db.record_shown("UC_A", "fishing", shown_at=shown)  # different niche
        hc = lambda cid, niche: (lambda d, _t: ("recent", d) if d is not None and d <= 30 else (("aged", d) if d is not None and d <= 90 else None))(*db.history_status(cid, niche))
        q = self._run(hc)
        self.assertEqual(len(q), 1, "history for another niche must not exclude the channel")


class TestViralityRanking(unittest.TestCase):
    def test_fewer_videos_outranks_many_videos(self):
        channels = {
            "UC_VIRAL": {"subs": 40000, "country": "PK", "views": 400000, "videos": 20, "desc": "camping pakistan"},
            "UC_SPREAD": {"subs": 40000, "country": "PK", "views": 400000, "videos": 400, "desc": "camping pakistan"},
        }
        playlists = {f"PL{cid}": _mixed_playlist(cid, 5, 5) for cid in channels}
        with mock.patch("providers.http_util.get", side_effect=make_fake(channels, playlists)):
            _c, qualified = yt.discover("KEY", "camping", "Pakistan", "Mixed", ["camping"], 10)
        self.assertEqual([q["channel_id"] for q in qualified], ["UC_VIRAL", "UC_SPREAD"])
        viral = qualified[0]
        self.assertEqual(viral["subs_per_video"], 2000.0)
        self.assertEqual(viral["avg_views_per_video"], 20000.0)
        self.assertGreater(viral["virality_score"], qualified[1]["virality_score"])
        self.assertGreater(viral["overall_score"], qualified[1]["overall_score"])


class TestKeywordEngine(unittest.TestCase):
    def test_real_sources_diverse_not_template(self):
        with mock.patch.object(trends_mod, "youtube_suggestions", return_value=[
                    trends_mod._kw("camping near rivers in pakistan", "YouTube search suggestions", 0.95),
                    trends_mod._kw("why is camping gear so expensive", "YouTube search suggestions", 0.94),
                    trends_mod._kw("camping vs glamping which is better", "YouTube search suggestions", 0.93)]), \
             mock.patch.object(trends_mod, "trends_queries", return_value=[
                    trends_mod._kw("camping world cup 2026", "Google Trends (pytrends - unofficial alternative)", 0.9, trend_direction="Rising")]), \
             mock.patch.object(trends_mod, "title_phrases", return_value=[
                    trends_mod._kw("wild camping in the mountains", "YouTube video titles (top search results)", 0.8)]), \
             mock.patch.object(trends_mod, "ai_keywords", return_value=[
                    trends_mod._kw("how to stay warm while camping", "AI-suggested", 0.85)]):
            result = trends_mod.research_keywords("camping", "Pakistan")
        kws = [k["keyword"] for k in result.keywords]
        self.assertEqual(result.status, "available")
        # Real, diverse phrases — not the old "<niche> tips / <niche> for beginners" pattern.
        self.assertIn("camping near rivers in pakistan", kws)
        self.assertIn("why is camping gear so expensive", kws)
        self.assertIn("camping vs glamping which is better", kws)
        sources = {k["source"] for k in result.keywords}
        self.assertIn("YouTube search suggestions", sources)
        self.assertIn("Google Trends (pytrends - unofficial alternative)", sources)
        self.assertIn("AI-suggested", sources)
        templates = [k for k in result.keywords if k["source"].startswith("Template fallback")]
        self.assertLessEqual(len(templates), 3, "template fallback must never be the majority")
        self.assertTrue(all(k["trend_score"] is None for k in result.keywords))

    def test_near_duplicates_collapse(self):
        self.assertEqual(trends_mod._stem_key("camping tips"), trends_mod._stem_key("camping tip"))
        with mock.patch.object(trends_mod, "youtube_suggestions", return_value=[
                    trends_mod._kw("camping tips", "YouTube search suggestions", 0.95),
                    trends_mod._kw("camping tip", "YouTube search suggestions", 0.94),
                    trends_mod._kw("camping tricks", "YouTube search suggestions", 0.93)]), \
             mock.patch.object(trends_mod, "trends_queries", return_value=[]), \
             mock.patch.object(trends_mod, "title_phrases", return_value=[]), \
             mock.patch.object(trends_mod, "ai_keywords", return_value=[]):
            result = trends_mod.research_keywords("camping", "Pakistan")
        kws = [k["keyword"] for k in result.keywords]
        self.assertEqual(kws.count("camping tips") + kws.count("camping tip"), 1)

    def test_all_sources_down_still_honest_fallback(self):
        with mock.patch.object(trends_mod, "youtube_suggestions", return_value=[]), \
             mock.patch.object(trends_mod, "trends_queries", return_value=[]), \
             mock.patch.object(trends_mod, "title_phrases", return_value=[]), \
             mock.patch.object(trends_mod, "ai_keywords", return_value=[]):
            result = trends_mod.research_keywords("camping", "Pakistan")
        self.assertEqual(result.status, "unavailable")
        self.assertGreater(len(result.keywords), 0)
        self.assertTrue(all(k["source"].startswith("Template fallback") for k in result.keywords))
        self.assertTrue(all(k["trend_score"] is None for k in result.keywords))

    def test_title_phrases_mined_from_real_titles(self):
        def fake_yt_get(path, params, key):
            return {"items": [
                {"snippet": {"title": "Best camping tent for beginners"}},
                {"snippet": {"title": "Best camping tent for winter"}},
                {"snippet": {"title": "Camping tent setup guide"}},
                {"snippet": {"title": "Solo camping in the rain"}},
            ]}
        with mock.patch("providers.youtube._get", side_effect=fake_yt_get):
            phrases = trends_mod.title_phrases("KEY", "camping tent", "Pakistan")
        texts = [p["keyword"] for p in phrases]
        self.assertIn("camping tent", texts)
        self.assertTrue(all(p["source"] == "YouTube video titles (top search results)" for p in phrases))

    def test_suggestions_parsed_from_jsonp(self):
        body = ('window.google.ac.h(["camping",[["camping tips",0],["camping near me",0],'
                '["camping gear list",0]],{"q":"abc"}])')
        r = MagicMock(); r.status_code = 200; r.text = body
        with mock.patch.object(trends_mod.http_util, "get", return_value=r):
            out = trends_mod.youtube_suggestions("camping", "Pakistan")
        texts = [k["keyword"] for k in out]
        self.assertIn("camping tips", texts)
        self.assertIn("camping gear list", texts)
        self.assertTrue(all(k["source"] == "YouTube search suggestions" for k in out))


class TestEndToEndV13(unittest.TestCase):
    """Full mocked research run exercising every stage with the new rules:
    country exclusion, format enforcement, virality, repeat rule, live commit."""
    def test_full_run(self):
        import db
        tmp = tempfile.mkdtemp()
        orig = db.DB_PATH
        db.DB_PATH = os.path.join(tmp, "test.db")
        try:
            db.init_db()
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            from license_test_helper import activate_test_license
            activate_test_license()
            import app as app_module
            db.save_api_config("youtube", {"api_key": "FAKE_KEY"}, status="Not Connected")
            with db.get_db() as c:
                cur = c.execute("INSERT INTO sessions(niche,country,content_format,requested_count,status,created_at,updated_at) "
                                "VALUES('camping','Pakistan','Shorts',10,'keywords_ready','2026-01-01','2026-01-01')")
                sid = cur.lastrowid
                c.execute("INSERT INTO keywords(session_id,keyword,country,niche,relevance_score,source,research_date,selected) "
                          "VALUES(?,?,?,?,0.9,'test','2026-01-01',1)", (sid, "camping", "Pakistan", "camping"))
            channels = {
                "UC_OK": {"subs": 20000, "country": "PK", "views": 200000, "videos": 25, "desc": "camping pakistan"},
                "UC_DE": {"subs": 20000, "country": "DE", "views": 200000, "videos": 25, "desc": "camping germany"},
                "UC_LONG": {"subs": 20000, "country": "PK", "views": 200000, "videos": 25, "desc": "camping pakistan"},
            }
            playlists = {
                "PLUC_OK": _mixed_playlist("UC_OK", 9, 1),
                "PLUC_DE": _mixed_playlist("UC_DE", 9, 1),
                "PLUC_LONG": _mixed_playlist("UC_LONG", 1, 9),
            }
            with mock.patch("providers.http_util.get", side_effect=make_fake(channels, playlists)):
                app_module._run_discovery(sid)
            with db.get_db() as c:
                s = c.execute("SELECT status, qualified_count, skipped_repeat_count FROM sessions WHERE id=?", (sid,)).fetchone()
                rows = c.execute("SELECT channel_id, content_format, format_detail, shorts_ratio, subs_per_video FROM channels WHERE session_id=? AND qualified=1", (sid,)).fetchall()
            self.assertEqual(s["status"], "complete")
            self.assertEqual([r["channel_id"] for r in rows], ["UC_OK"])
            self.assertEqual(rows[0]["format_detail"], "Shorts Only")
            self.assertAlmostEqual(rows[0]["shorts_ratio"], 0.9, places=2)
            self.assertEqual(rows[0]["subs_per_video"], 800.0)
            # The displayed channel is now in the 30-day history.
            days, times = db.history_status("UC_OK", "camping")
            self.assertEqual(days, 0)
            self.assertEqual(times, 1)
            # Results page shows the format label + ranking note.
            body = app_module.app.test_client().get(f"/results?session={sid}").get_data(as_text=True)
            self.assertIn("Shorts Only", body)
            self.assertIn("How ranking works", body)
            self.assertIn("Country note", body)
        finally:
            db.DB_PATH = orig


if __name__ == "__main__":
    unittest.main()
