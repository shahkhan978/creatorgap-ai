"""YouTube Data API v3 discovery. Uses the user's own API key. Never invents statistics.
The selected country drives discovery: search.list receives regionCode + relevanceLanguage
from the country config, country-targeted and local-language queries are included, and each
channel's country evidence (snippet.country + observable content signals) is classified as
Verified country / Likely target audience / Country relevance uncertain — never invented."""
import logging
import re
import time
from providers.countries import get_config, classify_country_evidence

log = logging.getLogger("creatorgap.youtube")
from providers import http_util
from providers.http_util import FriendlyNetworkError
API = "https://www.googleapis.com/youtube/v3"

class YouTubeError(Exception):
    """User-safe YouTube failure. ``kind`` mirrors the network failure class
    ("dns" / "connection") when the cause was a network problem, so callers
    can give the right guidance. The message is always sanitized — it never
    contains the API key or a request URL."""

    def __init__(self, message, kind="connection"):
        super().__init__(http_util.sanitize(message))
        self.kind = kind

def _get(path, params, key):
    params = dict(params); params["key"] = key
    try:
        r = http_util.get(f"{API}/{path}", params=params, service="YouTube (Google)",
                          timeout=(http_util.CONNECT_TIMEOUT, http_util.READ_TIMEOUT))
    except FriendlyNetworkError as e:
        # Dropped connection / DNS failure — surface the clear, friendly
        # message (never the raw exception, which embeds the URL + API key).
        raise YouTubeError(str(e), kind=getattr(e, "kind", "connection")) from e
    if r.status_code == 403:
        try: msg = r.json()["error"]["message"]
        except Exception: msg = "Forbidden / quota error"
        raise YouTubeError(f"YouTube API 403: {msg}")
    if r.status_code != 200:
        raise YouTubeError(f"YouTube API error {r.status_code}")
    return r.json()

def preflight():
    """Cheap connectivity pre-check run before discovery starts: any HTTP
    response from googleapis.com — even an error status — proves DNS and the
    connection work, and it costs no API quota (no key is sent). If the user's
    computer cannot resolve/reach Google (DNS failure), this raises a
    YouTubeError carrying the DNS-specific friendly message immediately,
    instead of the research burning through its stages first."""
    try:
        http_util.get(f"{API}/search", params={"part": "snippet"}, service="YouTube (Google)",
                      timeout=(5, 10))
        return True
    except FriendlyNetworkError as e:
        raise YouTubeError(str(e), kind=getattr(e, "kind", "connection")) from e

def test_key(key):
    try:
        _get("search", {"part": "snippet", "q": "test", "maxResults": 1, "type": "video"}, key)
        return True, "Connected"
    except Exception as e:
        return False, http_util.sanitize(str(e))

def is_short(video):
    """Shorts heuristic: duration <= 60s when duration data available."""
    d = video.get("duration_seconds")
    if d is None: return None
    return d <= 60

def classify_format(videos):
    """videos: list of bool/None is_short flags. Thresholds per spec."""
    flags = [v for v in videos if v is not None]
    if len(flags) < 3: return "Needs Review"
    pct = sum(1 for f in flags if f) / len(flags) * 100
    if pct >= 70: return "Shorts"
    if pct <= 30: return "Long-form"
    return "Mixed"

def shorts_ratio(videos):
    """Share of classifiable videos that are Shorts (0..1), or None when there
    is not enough evidence (<3 classifiable videos)."""
    flags = [v for v in videos if v is not None]
    if len(flags) < 3: return None
    return sum(1 for f in flags if f) / len(flags)

def format_detail(ratio):
    """Plain-words format label from the Shorts share, so the user can see
    WHY a channel qualified (e.g. 'Shorts Only · 92% Shorts')."""
    if ratio is None: return "Needs Review"
    if ratio >= 0.9: return "Shorts Only"
    if ratio >= 0.7: return "Mostly Shorts"
    if ratio >= 0.5: return "More Shorts than Long"
    if ratio >= 0.31: return "More Long than Shorts"
    if ratio >= 0.11: return "Mostly Long-form"
    return "Long-form Only"

def format_matches_selection(ratio, fmt):
    """STRICT format enforcement (v1.3.0): a Shorts research returns only
    channels whose Shorts share is a majority (>= 0.5); a Long-form research
    excludes Shorts-heavy channels (>= 0.7 Shorts). 'Needs Review' channels
    (ratio None) are excluded whenever a specific format was chosen and are
    only included for Mixed."""
    if fmt == "Mixed":
        return True
    if ratio is None:
        return False
    if fmt == "Shorts":
        return ratio >= 0.5
    if fmt == "Long-form":
        return ratio < 0.7
    return True

def qualifies(subs, hidden):
    """STRICT filter: 1000-50000 inclusive; hidden excluded."""
    if hidden or subs is None: return False
    return 1000 <= subs <= 50000

def rank_score(niche_rel, country_rel, recent_rel, consistency, engagement, virality=None):
    """Ranking weights (v1.3.0, documented on the Results page):
    Niche relevance 30% · Country relevance 20% · Virality 20% ·
    Recent content relevance 10% · Content consistency 10% · Engagement 10%.
    Virality = subscribers and views per video (a channel with many
    subscribers and few videos ranks higher). Returns (score, incomplete_flag).
    None metrics are excluded and weights renormalised transparently."""
    parts = [(niche_rel, .30), (country_rel, .20), (virality, .20),
             (recent_rel, .10), (consistency, .10), (engagement, .10)]
    avail = [(v, w) for v, w in parts if v is not None]
    if not avail: return 0.0, 1
    total_w = sum(w for _, w in avail)
    score = sum(v * w for v, w in avail) / total_w
    return round(score, 2), (1 if len(avail) < len(parts) else 0)

def virality_score(subs_per_video, avg_views_per_video, latest_views,
                   pool_spv, pool_avv, pool_latest):
    """Virality component (0..1) for one channel, normalised against the
    candidate pool with log scaling (subscriber/view counts span orders of
    magnitude). Sub-metrics: subs-per-video 50%, avg views-per-video 30%,
    latest video views 20% (only when available — weights renormalise).
    A pool of one channel scores a neutral 0.5."""
    import math
    def _norm(value, pool):
        if value is None or not pool:
            return None
        vals = [math.log10(1 + v) for v in pool if v is not None]
        if not vals:
            return None
        lo, hi = min(vals), max(vals)
        if hi <= lo:
            return 0.5
        return (math.log10(1 + value) - lo) / (hi - lo)
    parts = [(_norm(subs_per_video, pool_spv), 0.5),
             (_norm(avg_views_per_video, pool_avv), 0.3),
             (_norm(latest_views, pool_latest), 0.2)]
    avail = [(v, w) for v, w in parts if v is not None]
    if not avail:
        return None
    total_w = sum(w for _, w in avail)
    return round(sum(v * w for v, w in avail) / total_w, 2)

def _parse_duration(iso):
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m: return None
    h, mi, s = (int(x) if x else 0 for x in m.groups())
    return h*3600 + mi*60 + s

def discover(key, niche, country, fmt, keywords, requested, progress=None, on_partial=None,
             on_candidates=None, on_qualified=None, history_check=None, stats=None):
    """Returns (candidates, qualified_sorted). progress(stage) callback optional.
    on_partial(message) is called when a network failure loses part of the work
    but enough data exists to continue with partial results.
    on_candidates(count) is called once the candidate pool is known, and
    on_qualified(channel) is called the moment each channel has passed the
    subscriber filter AND been classified + scored — so the caller can save it
    to the database immediately and the user sees live results while the rest
    of the research is still running.
    history_check(channel_id, niche) -> ("recent"|"aged", days) or None:
    the 30-day repeat rule (see db.history_status). stats, when given, is a
    dict the caller reads for counts (skipped_repeat, skipped_country)."""
    if stats is None:
        stats = {}
    stats.setdefault("skipped_repeat", 0)
    stats.setdefault("skipped_country", 0)
    def stage(s):
        if progress: progress(s)
    def partial(msg):
        if on_partial: on_partial(msg)
    cfg = get_config(country) or {}
    # Queries: LOCAL-LANGUAGE / country-targeted queries FIRST (v1.3.0 — the
    # user saw too many off-country channels, so the country's own language
    # leads the search), then the niche + approved keywords.
    country_queries = set()
    base_queries = list(dict.fromkeys([niche] + keywords))
    extra = []
    if cfg:
        cq = f"{niche} {country}"
        extra.append(cq); country_queries.add(cq)
        for term in cfg.get("local_terms", [])[:4]:
            lq = f"{niche} {term}"
            extra.append(lq); country_queries.add(lq)
    queries = list(dict.fromkeys(extra + base_queries))[:12]
    search_params = {"part": "snippet", "type": "video", "maxResults": 25, "order": "relevance"}
    if cfg:
        search_params["regionCode"] = cfg["code"]
        search_params["relevanceLanguage"] = cfg["language"]
    channel_ids = {}
    stage("Discovering YouTube channels")
    def _search_phase():
        for q in queries:
            try:
                data = _get("search", dict(search_params, q=q), key)
            except YouTubeError:
                if channel_ids:
                    # One search died mid-run — keep going with what we have.
                    partial("Some YouTube searches were interrupted by a dropped connection; continuing with the channels found so far.")
                    continue
                raise
            for item in data.get("items", []) or []:
                cid = (item.get("snippet") or {}).get("channelId")
                if cid:
                    channel_ids.setdefault(cid, set()).add(q)
    # DNS failures get one extra whole-phase retry with an honest stage label:
    # http_util already retried the single request several times, and a short
    # pause here lets a transient DNS hiccup on the user's network clear.
    for _attempt in range(2):
        try:
            _search_phase()
            break
        except YouTubeError as e:
            if getattr(e, "kind", "") == "dns" and _attempt == 0 and not channel_ids:
                stage("Discovering YouTube channels — connection problem, retrying…")
                time.sleep(5)
                continue
            raise
    stage("Retrieving channel statistics")
    candidates = []
    ids = list(channel_ids.keys())
    for i in range(0, len(ids), 50):
        batch = ids[i:i+50]
        try:
            data = _get("channels", {"part": "snippet,statistics,contentDetails", "id": ",".join(batch)}, key)
        except YouTubeError:
            if candidates:
                partial("Channel statistics retrieval was interrupted by a dropped connection; continuing with the channels retrieved so far.")
                break
            raise
        for ch in data.get("items", []) or []:
            st = ch.get("statistics") or {}
            hidden = bool(st.get("hiddenSubscriberCount"))
            raw_subs = st.get("subscriberCount")
            subs = None if hidden else (int(raw_subs) if raw_subs is not None and str(raw_subs).isdigit() else None)
            snippet = ch.get("snippet") or {}
            candidates.append({
                "channel_id": ch["id"], "name": snippet.get("title") or "",
                "url": f"https://www.youtube.com/channel/{ch['id']}",
                "subscriber_count": subs, "hidden_subs": 1 if hidden else 0,
                "created_date": snippet.get("publishedAt"),
                "total_views": int(st["viewCount"]) if str(st.get("viewCount") or "").isdigit() else None,
                "total_videos": int(st["videoCount"]) if str(st.get("videoCount") or "").isdigit() else None,
                "uploads_playlist": (ch.get("contentDetails") or {}).get("relatedPlaylists", {}).get("uploads"),
                "description": (snippet.get("description") or ""),
                # Creator's own declared country from YouTube API metadata (may be absent — never invented).
                "channel_country": snippet.get("country"),
                "matched": sorted(channel_ids[ch["id"]]),
                "matched_country_query": bool(channel_ids[ch["id"]] & country_queries),
            })
    if on_candidates:
        on_candidates(len(candidates))
    stage("Applying subscriber filters")
    qualified = []
    niche_words = set(re.findall(r"[a-z0-9]+", niche.lower()))
    selected_code = (cfg or {}).get("code")
    for c in candidates:
        if not qualifies(c["subscriber_count"], bool(c["hidden_subs"])):
            continue
        # STRICT country rule (v1.3.0): when YouTube publishes a country for
        # the channel and it differs from the selected country, the channel is
        # EXCLUDED from qualified results (it still counts as discovered).
        # Channels with no country metadata are judged on content evidence
        # below instead — their country is never invented.
        if selected_code and c.get("channel_country") and str(c["channel_country"]).upper() != selected_code:
            stats["skipped_country"] += 1
            continue
        stage("Analyzing content formats")
        videos = []
        if c["uploads_playlist"]:
            try:
                pl = _get("playlistItems", {"part": "snippet,contentDetails", "playlistId": c["uploads_playlist"], "maxResults": 10}, key)
                vids = pl.get("items", []) or []
                # Defensive parsing throughout: the real API omits fields on
                # some items — a videos.list item may have NO "statistics"
                # object at all, and a playlist item for a deleted/private
                # video may have NO contentDetails.videoId. The old code
                # indexed v["statistics"] / v["contentDetails"]["videoId"]
                # directly and raised KeyError, which is NOT a YouTubeError,
                # so it escaped this handler and killed the whole research run
                # at exactly this stage. Missing fields now simply mean
                # "less evidence" for that video/channel.
                vid_ids = [(v.get("contentDetails") or {}).get("videoId") for v in vids]
                vid_ids = [vid for vid in vid_ids if vid]
                durations = {}
                if vid_ids:
                    vd = _get("videos", {"part": "contentDetails,statistics", "id": ",".join(vid_ids)}, key)
                    for v in vd.get("items", []) or []:
                        vstats = v.get("statistics") or {}
                        vc = vstats.get("viewCount")
                        durations[v.get("id")] = (
                            _parse_duration((v.get("contentDetails") or {}).get("duration")),
                            int(vc) if vc is not None and str(vc).isdigit() else None)
                for v in vids:
                    vid = (v.get("contentDetails") or {}).get("videoId")
                    if not vid:
                        continue  # deleted/private entry — no usable evidence
                    snippet = v.get("snippet") or {}
                    dur, views = durations.get(vid, (None, None))
                    videos.append({"title": snippet.get("title") or "", "url": f"https://www.youtube.com/watch?v={vid}",
                                   "date": snippet.get("publishedAt"), "views": views,
                                   "duration_seconds": dur})
            except Exception as e:
                # One channel's video data must never kill the whole run:
                # continue with no video evidence -> format "Needs Review".
                log.warning("Video analysis failed for channel %s (%s: %s); continuing without video evidence.",
                            c.get("channel_id"), type(e).__name__, e)
                videos = []
        flags = [is_short(v) for v in videos]
        c["content_format"] = classify_format(flags)
        c["shorts_ratio"] = shorts_ratio(flags)
        c["format_detail"] = format_detail(c["shorts_ratio"])
        # STRICT format enforcement (v1.3.0): a Shorts research must not
        # return Long-form channels (and vice versa); "Needs Review" channels
        # are excluded when a specific format was chosen.
        if not format_matches_selection(c["shorts_ratio"], fmt):
            continue
        if videos:
            latest = videos[0]
            c["latest_video_title"] = latest["title"]; c["latest_video_url"] = latest["url"]
            c["latest_video_date"] = latest["date"]; c["latest_video_views"] = latest["views"]
        else:
            c["latest_video_title"] = c["latest_video_url"] = c["latest_video_date"] = None; c["latest_video_views"] = None
        # Relevance from real evidence only: matched queries + niche words in titles/description
        text = (c["name"] + " " + c["description"] + " " + " ".join(v["title"] for v in videos)).lower()
        word_hits = sum(1 for w in niche_words if w in text)
        niche_rel = min(1.0, 0.4 + 0.15*len(c["matched"]) + 0.1*word_hits) if niche_words else 0.5
        recent_rel = None
        if videos:
            recent_hits = sum(1 for v in videos if any(w in v["title"].lower() for w in niche_words))
            recent_rel = recent_hits / len(videos)
        consistency = None
        if len(videos) >= 3:
            consistency = 1.0 if c["content_format"] != "Needs Review" else 0.4
        engagement = None
        vws = [v["views"] for v in videos if v["views"] is not None]
        if vws and c["subscriber_count"]:
            engagement = min(1.0, (sum(vws)/len(vws)) / c["subscriber_count"])
        # Country evidence: API snippet.country + observable content signals only.
        # Verified match (1.0) > Likely target audience (0.7) > Uncertain (0.15–0.4).
        evidence_type, country_rel = classify_country_evidence(
            c.get("channel_country"), country, text=text,
            matched_country_query=c.get("matched_country_query", False))
        c["country_evidence_type"] = evidence_type
        # Virality raw figures (normalised against the pool AFTER all
        # channels are collected — see the second pass below).
        subs = c["subscriber_count"] or 0
        total_vids = c["total_videos"] or 0
        c["subs_per_video"] = round(subs / max(total_vids, 1), 1) if subs else 0.0
        c["avg_views_per_video"] = round((c["total_views"] or 0) / max(total_vids, 1), 1) if c["total_views"] else None
        # 30-day repeat rule (v1.3.0): shown for this niche within 30 days ->
        # excluded; shown 31–90 days ago -> eligible with a freshness penalty.
        freshness = 1.0
        if history_check is not None:
            try:
                hist = history_check(c["channel_id"], niche)
            except Exception:
                hist = None
            if hist:
                kind, _days = hist
                if kind == "recent":
                    stats["skipped_repeat"] += 1
                    continue
                if kind == "aged":
                    freshness = 0.9
        c["freshness_penalty"] = freshness
        # Preliminary score (virality is filled in by the second pass; the
        # live-saved row is updated with the final score at the end of the
        # run by the caller re-persisting the qualified list).
        score, incomplete = rank_score(niche_rel, country_rel, recent_rel, consistency, engagement)
        if evidence_type == "Country relevance uncertain" and not c.get("channel_country"):
            # No country metadata and weak evidence: demote hard in ranking
            # (the channel is still shown, honestly labelled as uncertain).
            score = round(score * 0.7, 2)
        c.update({"niche_relevance": round(niche_rel,2), "country_relevance": country_rel,
                  "recent_relevance": (round(recent_rel,2) if recent_rel is not None else None),
                  "consistency": consistency, "engagement": (round(engagement,2) if engagement is not None else None),
                  "overall_score": score, "score_incomplete": incomplete, "qualified": 1})
        qualified.append(c)
        if on_qualified:
            # Save immediately so the channel appears in live results while
            # the remaining channels are still being analyzed. A failure to
            # save one channel must not kill the run either.
            try:
                on_qualified(c)
            except Exception as e:
                log.warning("Live-save failed for channel %s (%s: %s); it will be saved at the end of the run instead.",
                            c.get("channel_id"), type(e).__name__, e)
    stage("Ranking qualified channels")
    # Second pass — virality (v1.3.0): normalise subs-per-video, avg
    # views-per-video and latest-video views against THIS candidate pool,
    # then recompute the final score with the new weights
    # (Niche 30% · Country 20% · Virality 20% · Recent 10% · Consistency 10%
    # · Engagement 10%) and the freshness penalty, and re-sort.
    pool_spv = [q["subs_per_video"] for q in qualified]
    pool_avv = [q["avg_views_per_video"] for q in qualified if q["avg_views_per_video"] is not None]
    pool_latest = [q["latest_video_views"] for q in qualified if q.get("latest_video_views") is not None]
    for q in qualified:
        q["virality_score"] = virality_score(q["subs_per_video"], q["avg_views_per_video"],
                                             q.get("latest_video_views"), pool_spv, pool_avv, pool_latest)
        final, incomplete = rank_score(q["niche_relevance"], q["country_relevance"],
                                       q["recent_relevance"], q["consistency"], q["engagement"],
                                       q["virality_score"])
        if q["country_evidence_type"] == "Country relevance uncertain" and not q.get("channel_country"):
            final = round(final * 0.7, 2)
        final = round(final * q.get("freshness_penalty", 1.0), 2)
        q["overall_score"] = final
        q["score_incomplete"] = incomplete
    qualified.sort(key=lambda x: x["overall_score"], reverse=True)
    return candidates, qualified[:requested]
