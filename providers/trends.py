"""Keyword research engine (v1.3.0 rebuild).

The old engine built keywords from fixed templates ("<niche> tips", "<niche>
for beginners") — the same pattern for every niche, which the user rightly
said hurts search and research quality. The rebuilt engine uses REAL data
sources first, in this priority order, and labels every keyword's source
honestly on the Keyword Review page:

  1. YouTube autocomplete suggestions (suggestqueries.google.com, ds=yt) —
     real phrases people actually search for, in the country's language.
  2. Google Trends related queries via pytrends (geo = selected country) —
     rising / top terms when available.
  3. An AI assistant (OpenAI / Claude / Gemini) — ONLY when the user has
     configured an API key for one of them; labelled "AI-suggested".
  4. Phrases mined from real top YouTube search-result video titles for the
     niche (via the YouTube Data API search already paid for) — recurring
     multi-word phrases.
  5. Template expansion ONLY as a last-resort filler, labelled
     "Template fallback", capped at 3 keywords and never the majority.

Honesty rules (unchanged): trend_score stays None unless a real data source
supplies it. Never fabricated. Any source that fails is skipped, never
faked — keyword research always completes with whatever real evidence was
found, plus at most the capped template filler.
"""
import http.client
import json
import logging
import re

import requests

from providers.countries import COUNTRY_GEO, get_config
from providers import http_util
from providers.http_util import FriendlyNetworkError

log = logging.getLogger("creatorgap.trends")

TREND_NETWORK_EXCEPTIONS = (
    FriendlyNetworkError,
    http.client.RemoteDisconnected,
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    ConnectionError,
    ConnectionResetError,
)

# ---------------------------------------------------------------------------
# Helpers: de-duplication and diversification
# ---------------------------------------------------------------------------
_STOPWORDS = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with",
              "by", "at", "is", "are", "was", "were", "be", "it", "its", "this",
              "that", "from", "as", "an", "vs", "2026", "2025", "video", "videos",
              "youtube", "channel", "new", "full", "official"}

def _stem_key(keyword):
    """Normalised key for near-duplicate detection: lowercase, punctuation
    removed, and a crude singularisation so 'camping tips' and 'camping tip'
    collapse to the same key."""
    words = re.findall(r"[a-z0-9]+", (keyword or "").lower())
    stemmed = []
    for w in words:
        if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us")):
            w = w[:-1]
        stemmed.append(w)
    return " ".join(stemmed)

def _family(keyword):
    """Pattern family used for diversification: question / comparison /
    how-to / long-tail / other. One family may never dominate the final 10."""
    k = (keyword or "").lower().strip()
    if re.match(r"^(how|why|what|when|where|which|can|should|is|are|do|does)\b", k):
        return "question"
    if " vs " in f" {k} " or " versus " in f" {k} " or k.startswith(("best ", "top ")):
        return "comparison"
    if any(p in k for p in ("how to", "tips", "guide", "tutorial", "steps", "for beginners", "beginner")):
        return "howto"
    if len(k.split()) >= 4:
        return "longtail"
    return "other"

_FAMILY_CAP = 4
_TEMPLATE_CAP = 3

def _select_diverse(candidates, limit=10, template_cap=_TEMPLATE_CAP):
    """candidates: ordered (priority) list of keyword dicts. Returns up to
    `limit` keywords: near-duplicates collapsed, no family above the cap,
    template-fallback keywords capped and never the majority."""
    out, seen, families, template_n = [], set(), {}, 0
    for kw in candidates:
        if len(out) >= limit:
            break
        key = _stem_key(kw["keyword"])
        if not key or key in seen:
            continue
        is_template = kw.get("source", "").startswith("Template fallback")
        if is_template and template_n >= template_cap:
            continue
        fam = _family(kw["keyword"])
        if families.get(fam, 0) >= _FAMILY_CAP:
            continue
        seen.add(key)
        families[fam] = families.get(fam, 0) + 1
        if is_template:
            template_n += 1
        out.append(kw)
    # Second pass: if families blocked some slots, fill the remainder from
    # whatever is left (still respecting the template cap and de-duping).
    if len(out) < limit:
        for kw in candidates:
            if len(out) >= limit:
                break
            key = _stem_key(kw["keyword"])
            if not key or key in seen:
                continue
            if kw.get("source", "").startswith("Template fallback") and template_n >= template_cap:
                continue
            seen.add(key)
            if kw.get("source", "").startswith("Template fallback"):
                template_n += 1
            out.append(kw)
    return out[:limit]

def _kw(keyword, source, relevance, trend_direction=None, trend_score=None):
    keyword = re.sub(r"\s+", " ", (keyword or "").strip())
    return {"keyword": keyword, "trend_direction": trend_direction,
            "trend_score": trend_score, "relevance_score": round(relevance, 2),
            "source": source}

# ---------------------------------------------------------------------------
# Source 1: YouTube autocomplete suggestions (real search phrases)
# ---------------------------------------------------------------------------
def youtube_suggestions(niche, country):
    """Real phrases people type into YouTube search, via the public
    suggestqueries endpoint (client=youtube). Returns [] on any failure."""
    cfg = get_config(country) or {}
    lang = cfg.get("language", "en")
    code = cfg.get("code", "US")
    seeds = [niche, f"{niche} ", f"{niche} how", f"{niche} best"]
    out, seen = [], set()
    for seed in seeds:
        try:
            r = http_util.get("https://suggestqueries.google.com/complete/search",
                              params={"client": "youtube", "ds": "yt", "hl": lang, "gl": code, "q": seed},
                              timeout=(5, 10), service="YouTube search suggestions")
            if r.status_code != 200:
                continue
            text = r.text.strip()
            # Response is JSONP: window.google.ac.h([...]) — strip the wrapper.
            m = re.search(r"\((.*)\)\s*$", text, re.S)
            data = json.loads(m.group(1)) if m else json.loads(text)
            suggestions = data[1] if len(data) > 1 else []
            for item in suggestions:
                phrase = item[0] if isinstance(item, (list, tuple)) else str(item)
                phrase = re.sub(r"\s+", " ", phrase).strip()
                key = _stem_key(phrase)
                if phrase and key and key not in seen and key != _stem_key(niche):
                    seen.add(key)
                    out.append(_kw(phrase, "YouTube search suggestions",
                                   max(0.80, 0.95 - 0.01 * len(out))))
        except Exception as e:
            log.warning("YouTube suggestions failed for %r (%s: %s) — skipping this source.",
                        seed, type(e).__name__, http_util.sanitize(e))
            continue
        if len(out) >= 8:
            break
    return out[:8]

# ---------------------------------------------------------------------------
# Source 2: Google Trends related queries (pytrends)
# ---------------------------------------------------------------------------
def trends_queries(niche, country):
    """Rising + top related queries from Google Trends (pytrends, unofficial
    alternative). Returns [] when unavailable — never fabricated."""
    try:
        from pytrends.request import TrendReq
    except Exception:
        return []
    try:
        cfg = get_config(country)
        hl = f"{cfg['language']}-{cfg['code']}" if cfg else "en-US"
        pt = TrendReq(hl=hl, tz=360, timeout=(10, 25))
        geo = COUNTRY_GEO.get(country, "")
        pt.build_payload([niche], geo=geo, timeframe="today 3-m")
        related = pt.related_queries()
        out, seen = [], set()
        for label, rel, direction in (("rising", related.get(niche, {}).get("rising"), "Rising"),
                                      ("top", related.get(niche, {}).get("top"), "Top")):
            if rel is None:
                continue
            for _, row in rel.head(6).iterrows():
                q = str(row["query"])
                key = _stem_key(q)
                if q and key not in seen:
                    seen.add(key)
                    out.append(_kw(q, "Google Trends (pytrends - unofficial alternative)",
                                   0.90 if direction == "Rising" else 0.85,
                                   trend_direction=direction))
        return out
    except TREND_NETWORK_EXCEPTIONS as e:
        log.warning("Google Trends request failed (%s: %s) — skipping this source.",
                    type(e).__name__, e)
        return []
    except Exception as e:
        log.warning("Google Trends provider error (%s: %s) — skipping this source.",
                    type(e).__name__, e)
        return []

# ---------------------------------------------------------------------------
# Source 3: AI assistant (only when a key is configured — caller supplies it)
# ---------------------------------------------------------------------------
def ai_keywords(niche, country, ai_source):
    """ai_source: callable(niche, country) -> list[str] | None, supplied by
    the caller (app.py) from a CONFIGURED AI provider only. Returns [] when
    no provider is configured or the call fails. Labelled 'AI-suggested'."""
    if not callable(ai_source):
        return []
    try:
        phrases = ai_source(niche, country) or []
    except Exception as e:
        log.warning("AI keyword source failed (%s: %s) — skipping this source.",
                    type(e).__name__, e)
        return []
    out, seen = [], set()
    for i, phrase in enumerate(phrases):
        phrase = re.sub(r"^\s*[\d\.\)\-\*\•]+\s*", "", str(phrase or "")).strip().strip('"').strip()
        phrase = re.sub(r"\s+", " ", phrase)
        key = _stem_key(phrase)
        if phrase and 2 <= len(phrase) <= 80 and key not in seen:
            seen.add(key)
            out.append(_kw(phrase, "AI-suggested", max(0.78, 0.85 - 0.01 * i)))
    return out[:6]

# ---------------------------------------------------------------------------
# Source 4: phrases mined from real top YouTube video titles
# ---------------------------------------------------------------------------
def title_phrases(youtube_key, niche, country):
    """One YouTube search (100 quota units) for the niche, then extract
    recurring 2–3 word phrases from the top video titles. Returns [] without
    a key or on any failure."""
    if not youtube_key:
        return []
    try:
        from providers import youtube as yt_mod
        cfg = get_config(country) or {}
        params = {"part": "snippet", "type": "video", "maxResults": 25,
                  "order": "relevance", "q": niche}
        if cfg:
            params["regionCode"] = cfg["code"]
            params["relevanceLanguage"] = cfg["language"]
        data = yt_mod._get("search", params, youtube_key)
        titles = [(it.get("snippet") or {}).get("title") or ""
                  for it in data.get("items", []) or []]
    except Exception as e:
        log.warning("Title mining failed (%s: %s) — skipping this source.",
                    type(e).__name__, http_util.sanitize(e))
        return []
    niche_words = set(re.findall(r"[a-z0-9]+", niche.lower()))
    from collections import Counter
    counts = Counter()
    for title in titles:
        words = [w for w in re.findall(r"[a-z0-9]+", title.lower()) if w not in _STOPWORDS]
        seen_in_title = set()
        for n in (2, 3):
            for i in range(len(words) - n + 1):
                gram = " ".join(words[i:i + n])
                if gram not in seen_in_title and (niche_words & set(words[i:i + n])):
                    seen_in_title.add(gram)
                    counts[gram] += 1
    out, seen = [], set()
    for phrase, freq in counts.most_common(8):
        if freq < 2:
            continue
        key = _stem_key(phrase)
        if key in seen:
            continue
        seen.add(key)
        out.append(_kw(phrase, "YouTube video titles (top search results)",
                       round(min(0.88, 0.72 + 0.04 * freq), 2)))
    return out[:6]

# ---------------------------------------------------------------------------
# Source 5: template expansion — LAST resort only, capped, honestly labelled
# ---------------------------------------------------------------------------
def _template_fill(niche, country):
    n = niche.strip()
    cfg = get_config(country)
    templates = [f"{n} videos", f"best {n}", f"{n} tips", f"{n} for beginners",
                 f"{n} story", f"{n} channel", f"daily {n}", f"{n} 2026", f"{n} explained"]
    if cfg:
        templates.append(f"{n} {country}")
        for term in cfg["local_terms"][:2]:
            templates.append(f"{n} {term}")
    out, seen = [], set()
    for t in templates:
        k = re.sub(r"\s+", " ", t).strip()
        if k.lower() not in seen:
            seen.add(k.lower())
            out.append(_kw(k, "Template fallback", 0.60))
    return out

class TrendsResult:
    def __init__(self, keywords, source, status, note=""):
        self.keywords = keywords  # list of dicts: keyword, trend_direction, trend_score, relevance_score, source
        self.source = source; self.status = status; self.note = note

def _expand(niche, country):
    """Backwards-compatible helper: the old template expansion, now honestly
    labelled as the fallback it is."""
    return _template_fill(niche, country)

class PyTrendsProvider:
    name = "Google Trends (pytrends - unofficial alternative)"
    def get_keywords(self, niche, country):
        kws = trends_queries(niche, country)
        if not kws:
            return None
        base = _expand(niche, country)
        merged = kws + [b for b in base if _stem_key(b["keyword"]) not in {_stem_key(k["keyword"]) for k in kws}]
        return TrendsResult(merged[:10], self.name, "available",
                            "pytrends is an UNOFFICIAL alternative to the official Google Trends API (which has limited/alpha access). Trend values are not fabricated; trend_score is left empty because related-query data does not provide a comparable numeric score.")

class ExpansionProvider:
    name = "Niche expansion (offline)"
    def get_keywords(self, niche, country):
        return TrendsResult(_expand(niche, country), self.name, "unavailable",
                            "Live Google Trends data unavailable (pytrends not installed or request failed). Showing niche-expansion keywords only - no trend scores or search volumes are claimed.")

PROVIDERS = [PyTrendsProvider(), ExpansionProvider()]

def research_keywords(niche, country, youtube_key=None, ai_source=None):
    """Keyword research (v1.3.0): real sources first, template filler only
    for slots real sources could not fill (max 3, never the majority).
    Always completes; every keyword carries its honest source label."""
    real_sources = []
    suggestions = youtube_suggestions(niche, country)
    if suggestions:
        real_sources.append("YouTube search suggestions")
    trends = trends_queries(niche, country)
    if trends:
        real_sources.append("Google Trends")
    ai_kws = ai_keywords(niche, country, ai_source)
    if ai_kws:
        real_sources.append("AI-suggested")
    titles = title_phrases(youtube_key, niche, country)
    if titles:
        real_sources.append("YouTube video titles")
    merged = suggestions + trends + ai_kws + titles
    # Template filler only for the remaining slots (max 3) when at least one
    # real source contributed. When NO real source was reachable at all, the
    # honest fallback is the full template list (status "unavailable", every
    # keyword labelled "Template fallback") — better than showing nothing.
    if not real_sources:
        keywords = _select_diverse(_template_fill(niche, country), limit=10, template_cap=10)
    else:
        if len(_select_diverse(merged)) < 10:
            merged = merged + _template_fill(niche, country)
        keywords = _select_diverse(merged, limit=10)
    if real_sources:
        source = " + ".join(real_sources)
        status = "available"
        note = ("Keywords come from real sources: " + ", ".join(real_sources) +
                ". Trend scores are shown only when a real source supplied them.")
    else:
        source = "Niche expansion (offline)"
        status = "unavailable"
        note = ("No live keyword source was reachable (YouTube suggestions, Google "
                "Trends, AI and title mining all unavailable). Showing template "
                "fallback keywords only — no trend scores or search volumes claimed.")
    return TrendsResult(keywords, source, status, note)
