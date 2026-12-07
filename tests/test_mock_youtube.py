"""Mock API test: YouTube discovery with fake HTTP responses (no real API, no real data claimed)."""
import os, sys, unittest
from unittest.mock import patch, MagicMock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from providers import youtube as yt

def fake_get(url, params=None, **kwargs):
    r = MagicMock(); r.status_code = 200
    if "search" in url:
        r.json.return_value = {"items": [{"snippet": {"channelId": "UC1"}}, {"snippet": {"channelId": "UC2"}}, {"snippet": {"channelId": "UC3"}}]}
    elif "channels" in url:
        def ch(cid, subs, hidden=False):
            st = {"viewCount": "50000", "videoCount": "40"}
            if hidden: st["hiddenSubscriberCount"] = True
            else: st["subscriberCount"] = str(subs)
            return {"id": cid, "snippet": {"title": f"Chan{cid}", "publishedAt": "2023-01-01T00:00:00Z", "description": "cooking recipes"}, "statistics": st, "contentDetails": {"relatedPlaylists": {"uploads": "PL"+cid}}}
        r.json.return_value = {"items": [ch("UC1", 5000), ch("UC2", 900), ch("UC3", 20000, hidden=True)]}
    elif "playlistItems" in url:
        r.json.return_value = {"items": [{"snippet": {"title": "cooking tips video", "publishedAt": "2026-01-01T00:00:00Z"}, "contentDetails": {"videoId": "v1"}} for _ in range(5)]}
    elif "videos" in url:
        r.json.return_value = {"items": [{"id": "v1", "contentDetails": {"duration": "PT10M"}, "statistics": {"viewCount": "1000"}}]}
    return r

class TestMockDiscovery(unittest.TestCase):
    # HTTP now goes through the shared resilient helper (providers.http_util),
    # so the mock patches that layer instead of requests directly.
    @patch("providers.http_util.get", side_effect=fake_get)
    def test_filter_and_dedupe(self, _m):
        candidates, qualified = yt.discover("FAKE_KEY", "cooking", "Pakistan", "Mixed", ["cooking"], 10)
        self.assertEqual(len(candidates), 3)
        # UC2 below 1000 excluded, UC3 hidden excluded -> only UC1 qualifies
        self.assertEqual([q["channel_id"] for q in qualified], ["UC1"])
        self.assertEqual(qualified[0]["content_format"], "Long-form")

if __name__ == "__main__":
    unittest.main()
