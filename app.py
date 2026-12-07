"""CreatorGap AI — by Sadiq. Local Flask application. Run: python app.py -> http://127.0.0.1:5000"""
import os, io, csv, json, logging, re, subprocess, threading, traceback, secrets, urllib.parse
from datetime import datetime, date
from flask import Flask, render_template, request, redirect, url_for, flash, jsonify, send_file, abort
from werkzeug.exceptions import HTTPException
import db
from providers import trends as trends_mod
from providers import youtube as yt
from providers import facebook as fb
from providers import facebook_engine as fb_engine
from providers import ai_providers as ai
from providers import license as lic
from providers import updater as upd
from providers.countries import COUNTRIES
from providers import http_util
from providers.http_util import FriendlyNetworkError

APP_VERSION = "1.4.0"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s: %(message)s")
log = logging.getLogger("creatorgap.app")

app = Flask(__name__)

def _load_secret_key():
    """Stable Flask secret key, persisted in a local file. Regenerating it on
    every restart (the old behaviour) invalidated the user's session/flash
    state and OAuth state tokens whenever the app restarted."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "secret_key.txt")
    try:
        with open(path, encoding="utf-8") as f:
            key = f.read().strip()
        if key:
            return key
    except OSError:
        pass
    key = secrets.token_hex(32)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(key)
    except OSError:
        log.warning("Could not persist the Flask secret key; sessions will not survive restarts.")
    return key

app.secret_key = _load_secret_key()
PROGRESS = {}  # session_id -> {status, stage, error, error_stage, warning}
THREADS = {}   # session_id -> threading.Thread (the background research run)

# Canonical research stage list — the single source of truth shared by the
# backend progress reporting, the status JSON endpoint and the progress page.
STAGES = ["Validating research settings", "Researching niche keywords", "Reviewing keyword relevance",
          "Discovering YouTube channels", "Retrieving channel statistics", "Applying subscriber filters",
          "Analyzing content formats", "Ranking qualified channels", "Checking Facebook presence",
          "Preparing final results"]

def _stage_states(current_stage, status):
    """Per-stage state list for the status endpoint / progress page."""
    if status == "complete":
        return [{"name": s, "state": "done"} for s in STAGES]
    try:
        idx = STAGES.index(current_stage)
    except ValueError:
        idx = -1
    out = []
    for i, s in enumerate(STAGES):
        if i < idx:
            state = "done"
        elif i == idx:
            state = "error" if status in ("error", "partial") else "current"
        else:
            state = "pending"
        out.append({"name": s, "state": state})
    return out

def _is_running(sid):
    t = THREADS.get(sid)
    return bool(t and t.is_alive())

# The exact friendly wording for an interrupted connection during research.
RESEARCH_NETWORK_MESSAGE = ("Connection to YouTube/Google was interrupted (the remote server "
                            "closed the connection). Your research so far is saved — check "
                            "your internet connection and press Retry.")

def friendly_error_message(e, fallback="Something went wrong. Your saved data is safe — please try again."):
    """Convert any exception into a user-safe message. Network failures get the
    friendly connection wording; known app errors keep their (already safe)
    message; anything else gets the generic fallback. Tracebacks are NEVER
    included — they are logged server-side only."""
    if isinstance(e, FriendlyNetworkError):
        return http_util.sanitize(str(e))
    if isinstance(e, yt.YouTubeError):
        # Already sanitized at construction; sanitize again as defence in depth.
        return http_util.sanitize(str(e))
    if http_util.is_connection_failure(e):
        return RESEARCH_NETWORK_MESSAGE
    return fallback

# ---------------- Global error handling ----------------
@app.errorhandler(FriendlyNetworkError)
def handle_network_error(e):
    log.warning("Network error shown to user: %s (cause: %r)", e, e.original)
    return render_template("error.html", title="Connection interrupted", page="",
                           heading="Connection interrupted",
                           message=str(e)), 503

@app.errorhandler(Exception)
def handle_unexpected_error(e):
    if isinstance(e, HTTPException):
        return e  # normal 404/400/etc. handling stays untouched
    log.error("Unexpected error on %s %s\n%s", request.method, request.path,
              "".join(traceback.format_exception(type(e), e, e.__traceback__)))
    return render_template("error.html", title="Something went wrong", page="",
                           heading="Something went wrong",
                           message=("An unexpected problem occurred, but your saved data is safe. "
                                    "Please go back and try again. If it keeps happening, restart "
                                    "CreatorGap AI with start.bat.")), 500

@app.context_processor
def ctx():
    active = None
    try:
        with db.get_db() as c:
            r = c.execute("SELECT id, niche FROM sessions WHERE status='running' ORDER BY id DESC LIMIT 1").fetchone()
        if r:
            active = {"id": r["id"], "niche": r["niche"]}
    except Exception:
        active = None  # the sidebar indicator must never break a page
    return {"theme": db.get_setting("theme", "dark"), "active_research": active,
            "app_version": APP_VERSION, "is_licensed": lic.is_licensed()}

def _license_gate():
    """License enforcement (friendly, not brutal): without a valid license
    the user can still view Dashboard/Results/History, but New Research,
    AI assistants and Exports show a clear 'License required' page instead
    of working. Returns a (response, status) tuple or None when licensed."""
    if lic.is_licensed():
        return None
    return render_template("license_required.html", title="License required",
                           page="license"), 403

def now(): return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def _ai_keyword_source(niche, country):
    """AI keyword source for the keyword engine (v1.3.0): uses the FIRST
    configured AI assistant (OpenAI/Claude/Gemini) to suggest real search
    phrases for the niche + country. Returns None when no AI key is
    configured — the engine then simply skips the AI source (never fakes it).
    The prompt asks for phrases only: no volumes, no scores, no explanations."""
    for provider in ("openai", "anthropic", "gemini"):
        cfg = db.get_api_config(provider)
        key = (cfg or {}).get("config", {}).get("api_key", "")
        if not key:
            continue
        model = ai.MODELS[provider][0]
        prompt = (f"List 10 diverse search phrases that real YouTube viewers would "
                  f"actually type when looking for videos about '{niche}' for an "
                  f"audience in {country}. Mix: questions (how/why/what), comparisons "
                  f"(best/vs), how-to phrases, and long-tail phrases. One phrase per "
                  f"line, no numbering, no explanations, no search volumes, no scores.")
        try:
            reply = ai.chat(provider, key, model,
                            [{"role": "user", "content": prompt}])
        except Exception as e:
            log.warning("AI keyword suggestion (%s) failed (%s: %s) — skipping AI source.",
                        provider, type(e).__name__, e)
            return None
        phrases = []
        for line in (reply or "").splitlines():
            line = line.strip().strip("-•*").strip()
            line = re.sub(r"^\d+[\.\)]\s*", "", line).strip().strip('"').strip()
            if line and 2 < len(line) <= 80:
                phrases.append(line)
        return phrases[:10]
    return None

# ---------------- Dashboard ----------------
@app.route("/")
def dashboard():
    with db.get_db() as c:
        q = lambda sql, a=(): c.execute(sql, a).fetchone()[0]
        stats = [("Total Research Sessions", q("SELECT COUNT(*) FROM sessions")),
                 ("Total Discovered Channels", q("SELECT COUNT(*) FROM channels")),
                 ("Total Qualified Channels", q("SELECT COUNT(*) FROM channels WHERE qualified=1")),
                 ("Total Saved Channels", q("SELECT COUNT(*) FROM saved_channels")),
                 ("Not Found on Facebook", q("SELECT COUNT(*) FROM verifications WHERE status='NOT FOUND'")),
                 ("Connected Integrations", q("SELECT COUNT(*) FROM api_configs WHERE status='Connected'")),
                 ("Connected AI Assistants", q("SELECT COUNT(*) FROM api_configs WHERE provider IN ('openai','anthropic','gemini') AND status='Connected'"))]
        recent = c.execute("SELECT * FROM sessions ORDER BY id DESC LIMIT 5").fetchall()
        saved = c.execute("SELECT * FROM saved_channels ORDER BY id DESC LIMIT 5").fetchall()
        rows = c.execute("SELECT id, qualified_count FROM sessions WHERE status='complete' ORDER BY id DESC LIMIT 8").fetchall()
        maxv = max([r["qualified_count"] for r in rows], default=0) or 1
        chart = [(f"S{r['id']}", round(r["qualified_count"]/maxv*120)) for r in rows]
    return render_template("dashboard.html", title="Dashboard", page="dashboard", stats=stats, recent=recent, saved=saved, chart=chart)

# ---------------- Research ----------------
@app.route("/research/new", methods=["GET","POST"])
def research_new():
    gate = _license_gate()
    if gate:
        return gate
    if request.method == "POST":
        niche = (request.form.get("niche") or "").strip()[:200]
        country = (request.form.get("country") or "").strip()
        if not niche:
            flash("Please enter a niche or topic first.", "error"); return redirect(url_for("research_new"))
        if country not in COUNTRIES:
            # The submitted country is used exactly as selected. An invalid or
            # missing value is a clear validation error — the app NEVER silently
            # substitutes the settings default (that was the old datalist bug:
            # free-text entries that were not an exact country name bounced the
            # user back to a form still showing the default country).
            flash("Please select one of the supported countries from the list.", "error"); return redirect(url_for("research_new"))
        fmt = request.form.get("content_format", "Mixed")
        if fmt not in ("Shorts", "Long-form", "Mixed"):
            fmt = "Mixed"
        try:
            count = int(request.form.get("requested_count", 10))
        except (TypeError, ValueError):
            count = 10
        if count not in (5, 10, 15, 20):
            count = 10
        try:
            yt_cfg = db.get_api_config("youtube")
            yt_key = (yt_cfg or {}).get("config", {}).get("api_key", "") or None
            result = trends_mod.research_keywords(niche, country, youtube_key=yt_key,
                                                  ai_source=_ai_keyword_source)
        except Exception as e:
            # Keyword research must never crash the app (e.g. Google Trends
            # dropping the connection). Fall back to offline expansion, which
            # honestly reports live trend data as unavailable.
            log.warning("Keyword research fell back to offline expansion (%s: %s)", type(e).__name__, e)
            result = trends_mod.ExpansionProvider().get_keywords(niche, country)
        with db.get_db() as c:
            cur = c.execute("INSERT INTO sessions(niche,country,content_format,requested_count,status,trend_source,trend_status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                            (niche, country, fmt, count, "keywords_ready", result.source, result.status, now(), now()))
            sid = cur.lastrowid
            for k in result.keywords:
                c.execute("INSERT OR IGNORE INTO keywords(session_id,keyword,country,niche,trend_direction,trend_score,relevance_score,source,research_date,selected) VALUES(?,?,?,?,?,?,?,?,?,1)",
                          (sid, k["keyword"], country, niche, k["trend_direction"], k["trend_score"], k["relevance_score"], k["source"], now()))
        PROGRESS[sid] = {"note": result.note}
        return redirect(url_for("keyword_review", sid=sid))
    return render_template("research_new.html", title="New Research", page="research", countries=COUNTRIES,
                           default_country=db.get_setting("default_country"), default_format=db.get_setting("default_format"), default_count=db.get_setting("default_count"))

@app.route("/research/<int:sid>/keywords", methods=["GET","POST"])
def keyword_review(sid):
    with db.get_db() as c:
        s = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        if not s: abort(404)
        if request.method == "POST":
            if request.form.get("delete"):
                c.execute("DELETE FROM keywords WHERE id=? AND session_id=?", (int(request.form["delete"]), sid))
                return redirect(url_for("keyword_review", sid=sid))
            for k in c.execute("SELECT * FROM keywords WHERE session_id=?", (sid,)).fetchall():
                sel = 1 if f"selected_{k['id']}" in request.form else 0
                val = request.form.get(f"kw_{k['id']}", k["keyword"]).strip() or k["keyword"]
                c.execute("UPDATE keywords SET selected=?, keyword=? WHERE id=?", (sel, val, k["id"]))
            nk = request.form.get("new_keyword","").strip()
            if nk:
                cnt = c.execute("SELECT COUNT(*) FROM keywords WHERE session_id=?", (sid,)).fetchone()[0]
                if cnt >= 10: flash("Maximum 10 keywords — remove one first.", "error")
                else: c.execute("INSERT OR IGNORE INTO keywords(session_id,keyword,country,niche,relevance_score,source,research_date,selected) VALUES(?,?,?,?,0.7,'Added manually',?,1)", (sid, nk, s["country"], s["niche"], now()))
            if request.form.get("action") == "continue":
                return redirect(url_for("run_discovery", sid=sid))
            return redirect(url_for("keyword_review", sid=sid))
        kws = c.execute("SELECT * FROM keywords WHERE session_id=? ORDER BY relevance_score DESC", (sid,)).fetchall()
    note = PROGRESS.get(sid, {}).get("note", "")
    return render_template("keyword_review.html", title="Keyword Review", page="research", session=s, keywords=kws, trend_note=note)

_CHANNEL_SQL = """INSERT INTO channels(session_id,channel_id,name,url,subscriber_count,hidden_subs,created_date,total_views,total_videos,latest_video_title,latest_video_url,latest_video_date,latest_video_views,content_format,matched_keywords,country_relevance,niche_relevance,recent_relevance,consistency,engagement,overall_score,score_incomplete,qualified,channel_country,country_evidence_type,shorts_ratio,format_detail,subs_per_video,avg_views_per_video,virality_score)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                  ON CONFLICT(session_id, channel_id) DO UPDATE SET
                    name=excluded.name, url=excluded.url, subscriber_count=excluded.subscriber_count,
                    hidden_subs=excluded.hidden_subs, created_date=excluded.created_date,
                    total_views=excluded.total_views, total_videos=excluded.total_videos,
                    latest_video_title=excluded.latest_video_title, latest_video_url=excluded.latest_video_url,
                    latest_video_date=excluded.latest_video_date, latest_video_views=excluded.latest_video_views,
                    content_format=excluded.content_format, matched_keywords=excluded.matched_keywords,
                    country_relevance=excluded.country_relevance, niche_relevance=excluded.niche_relevance,
                    recent_relevance=excluded.recent_relevance, consistency=excluded.consistency,
                    engagement=excluded.engagement, overall_score=excluded.overall_score,
                    score_incomplete=excluded.score_incomplete, qualified=excluded.qualified,
                    channel_country=excluded.channel_country, country_evidence_type=excluded.country_evidence_type,
                    shorts_ratio=excluded.shorts_ratio, format_detail=excluded.format_detail,
                    subs_per_video=excluded.subs_per_video, avg_views_per_video=excluded.avg_views_per_video,
                    virality_score=excluded.virality_score"""

def _persist_channel(c, sid, ch, src, is_q):
    """Insert/update one channel row (upsert keeps the row id stable, so any
    verification row already linked to it stays valid) and, for qualified
    channels, make sure a default verification record exists."""
    c.execute(_CHANNEL_SQL,
              (sid, ch["channel_id"], ch["name"], ch["url"], ch["subscriber_count"], ch["hidden_subs"], ch["created_date"], ch["total_views"], ch["total_videos"],
               src.get("latest_video_title"), src.get("latest_video_url"), src.get("latest_video_date"), src.get("latest_video_views"),
               src.get("content_format", "Needs Review"), ", ".join(ch.get("matched", [])), src.get("country_relevance"), src.get("niche_relevance"),
               src.get("recent_relevance"), src.get("consistency"), src.get("engagement"), src.get("overall_score"), src.get("score_incomplete", 0), is_q,
               ch.get("channel_country"), src.get("country_evidence_type"),
               src.get("shorts_ratio"), src.get("format_detail"),
               src.get("subs_per_video"), src.get("avg_views_per_video"), src.get("virality_score")))
    if is_q:
        row = c.execute("SELECT id FROM channels WHERE session_id=? AND channel_id=?", (sid, ch["channel_id"])).fetchone()
        if row:
            c.execute("INSERT OR IGNORE INTO verifications(channel_row_id,status,updated_at) VALUES(?, 'UNABLE TO VERIFY', ?)", (row["id"], now()))

def _run_discovery(sid):
    """Background research run. Every stage is protected: a network failure
    (e.g. RemoteDisconnected — the remote server closing the connection) or any
    other error is recorded as a clear stage error in PROGRESS and on the
    session row, with a friendly user message. A raw traceback NEVER reaches
    the UI; it is logged server-side only.

    LIVE RESULTS: stage and counts are persisted to the session row as they
    change, and every qualified channel is committed to the database the moment
    it has passed the subscriber filter and been classified — so the Research
    Results page shows channels appearing live while research continues, and
    progress survives the user navigating away (or even an app restart)."""
    state = {"stage": "Validating research settings", "saved": 0, "warning": "", "live_saved": set()}
    PROGRESS[sid] = {"status": "running", "stage": state["stage"], "error": "", "error_stage": "", "warning": ""}
    def stage(st):
        changed = st != state["stage"]
        state["stage"] = st
        PROGRESS[sid].update({"stage": st})
        if changed:
            try:
                with db.get_db() as c:
                    c.execute("UPDATE sessions SET stage=?, updated_at=? WHERE id=?", (st, now(), sid))
            except Exception:
                log.exception("Could not persist stage for research session %s", sid)
    def on_partial(msg):
        state["warning"] = msg
        PROGRESS[sid].update({"warning": msg})
    def on_candidates(count):
        try:
            with db.get_db() as c:
                c.execute("UPDATE sessions SET discovered_count=?, updated_at=? WHERE id=?", (count, now(), sid))
        except Exception:
            log.exception("Could not persist discovered count for research session %s", sid)
    def on_qualified(ch):
        # Called by the discovery engine the moment a channel is qualified +
        # classified. Its own short-lived connection keeps the write fast and
        # independent of the main run's transactions.
        with db.get_db() as c:
            _persist_channel(c, sid, ch, ch, 1)
            state["live_saved"].add(ch["channel_id"])
            state["saved"] += 1
            n = c.execute("SELECT COUNT(*) FROM channels WHERE session_id=? AND qualified=1", (sid,)).fetchone()[0]
            c.execute("UPDATE sessions SET qualified_count=?, updated_at=? WHERE id=?", (n, now(), sid))
    try:
        with db.get_db() as c:
            s = dict(c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone())
            kws = [r["keyword"] for r in c.execute("SELECT keyword FROM keywords WHERE session_id=? AND selected=1", (sid,)).fetchall()]
            c.execute("UPDATE sessions SET status='running', stage=?, error=NULL, discovered_count=0, qualified_count=0, updated_at=? WHERE id=?", (state["stage"], now(), sid))
            # Clear any rows from a previous (re)tried run of this session so
            # live results never mix two runs together.
            old_ids = [r["id"] for r in c.execute("SELECT id FROM channels WHERE session_id=?", (sid,)).fetchall()]
            for oid in old_ids:
                c.execute("DELETE FROM verifications WHERE channel_row_id=?", (oid,))
            c.execute("DELETE FROM channels WHERE session_id=?", (sid,))
        cfg = db.get_api_config("youtube")
        key = (cfg or {}).get("config", {}).get("api_key", "")
        if not key:
            raise yt.YouTubeError("YouTube API key not configured. Add it in API & Account Integration, then retry.")
        # Pre-flight: prove the computer can resolve + reach googleapis.com
        # BEFORE burning through the research stages. A DNS failure here
        # raises immediately with the plain-words DNS guidance.
        yt.preflight()
        # 30-day repeat rule (v1.3.0): the discovery engine asks this
        # callback for every candidate — shown for this niche within 30 days
        # -> excluded; shown 31–90 days ago -> eligible with a penalty.
        def _history_check(channel_id, niche):
            days, _times = db.history_status(channel_id, niche)
            if days is None:
                return None
            if days <= 30:
                return ("recent", days)
            if days <= 90:
                return ("aged", days)
            return None
        stats = {}
        candidates, qualified = yt.discover(key, s["niche"], s["country"], s["content_format"], kws, s["requested_count"],
                                            progress=stage, on_partial=on_partial,
                                            on_candidates=on_candidates, on_qualified=on_qualified,
                                            history_check=_history_check, stats=stats)
        qualified_ids = {q["channel_id"] for q in qualified}
        with db.get_db() as c:
            for ch in candidates:
                if ch["channel_id"] in state["live_saved"]:
                    continue  # already saved live during discovery
                is_q = 1 if ch["channel_id"] in qualified_ids else 0
                src = next((q for q in qualified if q["channel_id"] == ch["channel_id"]), ch)
                _persist_channel(c, sid, ch, src, is_q)
                c.commit()  # preserve partial progress channel-by-channel
                state["saved"] += 1
            # Re-persist the qualified list with FINAL scores: live-saved rows
            # were written with preliminary scores (virality is normalised
            # against the whole pool only after every channel is collected).
            for q in qualified:
                _persist_channel(c, sid, q, q, 1)
            c.execute("UPDATE sessions SET skipped_repeat_count=? WHERE id=?",
                      (stats.get("skipped_repeat", 0), sid))
        # Record the displayed channels for the 30-day repeat rule: the next
        # research for this same niche will not pick them again for 30 days.
        for q in qualified:
            try:
                db.record_shown(q["channel_id"], s["niche"])
            except Exception:
                log.exception("Could not record display history for channel %s", q["channel_id"])
        # Automatic Facebook verification (backend engine, official Meta
        # Graph API only). It writes into the same verifications fields the
        # Results/Reports pages already display. A verification problem must
        # never fail the research itself — results are already saved.
        stage("Checking Facebook presence")
        try:
            fb_engine.ensure_pending(sid)
            fb_engine.run_for_session(sid)
        except Exception:
            log.exception("Automatic Facebook verification failed for session %s; "
                          "research results are unaffected.", sid)
        with db.get_db() as c:
            c.execute("UPDATE sessions SET status='complete', stage='Preparing final results', discovered_count=?, qualified_count=?, updated_at=? WHERE id=?",
                      (len(candidates), len(qualified), now(), sid))
        stage("Preparing final results")
        PROGRESS[sid].update({"status": "complete", "stage": "Preparing final results"})
    except Exception as e:
        # The traceback is sanitized before logging too: a raw transport
        # exception embeds the request URL, which can contain the API key.
        log.error("Research session %s failed at stage '%s'\n%s", sid, state["stage"],
                  http_util.sanitize("".join(traceback.format_exception(type(e), e, e.__traceback__))))
        if getattr(e, "kind", "") == "dns":
            # DNS failure on the user's own network — show the specific
            # plain-words guidance (check internet / VPN / router), not the
            # generic interruption message.
            msg = str(e)
        elif http_util.is_connection_failure(e) or isinstance(e, FriendlyNetworkError):
            msg = RESEARCH_NETWORK_MESSAGE
        else:
            msg = friendly_error_message(e, fallback=("Research stopped because of an unexpected problem. "
                                                      "Your research so far is saved — please press Retry."))
        msg = http_util.sanitize(msg)
        if state["warning"]:
            msg += " Note: " + http_util.sanitize(state["warning"])
        partial_state = state["saved"] > 0
        if partial_state:
            msg += f" Partial results were saved ({state['saved']} channels) — you can view them under Research Results."
            # Channels that appeared live were displayed, so the 30-day
            # repeat rule applies to them too.
            try:
                for _cid in list(state["live_saved"]):
                    db.record_shown(_cid, s["niche"])
            except Exception:
                log.exception("Could not record display history for partial results of session %s", sid)
        PROGRESS[sid].update({"status": "error", "error": msg, "error_stage": state["stage"]})
        try:
            with db.get_db() as c:
                c.execute("UPDATE sessions SET status=?, stage=?, error=?, updated_at=? WHERE id=?",
                          ("partial" if partial_state else "error", state["stage"], msg[:500], now(), sid))
        except Exception:
            log.exception("Could not record the error state for research session %s", sid)

@app.route("/research/<int:sid>/run")
def run_discovery(sid):
    gate = _license_gate()
    if gate:
        return gate
    # Double-start guard: double-clicking "Continue"/Start, refreshing the run
    # URL, or pressing Retry while a run is alive must never spawn a second
    # thread for the same session (that would corrupt counts and waste quota).
    if _is_running(sid):
        flash("This research is already running — here is its live progress.")
        return render_template("progress.html", title="Research Progress", page="research", session_id=sid, stages=STAGES)
    with db.get_db() as c:
        s = c.execute("SELECT id FROM sessions WHERE id=?", (sid,)).fetchone()
    if not s:
        abort(404)
    # One research at a time: if a DIFFERENT session is running, send the user
    # to watch that one live instead of starting a competing run.
    for other_id, t in list(THREADS.items()):
        if other_id != sid and t.is_alive():
            flash("Another research is already running — you can watch it live here. Wait for it to finish, then start a new one.")
            return redirect(url_for("research_progress", sid=other_id))
    t = threading.Thread(target=_run_discovery, args=(sid,), daemon=True)
    THREADS[sid] = t
    t.start()
    return render_template("progress.html", title="Research Progress", page="research", session_id=sid, stages=STAGES)

@app.route("/research/<int:sid>/progress")
def research_progress(sid):
    """View-only progress page (never starts a run) — used by the 'Live
    Progress / Resume Watching' links in History, Dashboard and Results, so
    the user can leave during a research and come back to it any time."""
    with db.get_db() as c:
        s = c.execute("SELECT id FROM sessions WHERE id=?", (sid,)).fetchone()
    if not s:
        abort(404)
    return render_template("progress.html", title="Research Progress", page="research", session_id=sid, stages=STAGES)

@app.route("/research/<int:sid>/status")
def research_status(sid):
    """Research status as JSON — ALWAYS JSON, never an HTML error page, so the
    polling JavaScript can rely on it. State comes primarily from the database
    (it survives navigation and app restarts); the in-memory PROGRESS dict
    only fills in the transient warning text."""
    with db.get_db() as c:
        s = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        qualified_rows = displayed = 0
        if s:
            qualified_rows = c.execute("SELECT COUNT(*) FROM channels WHERE session_id=? AND qualified=1", (sid,)).fetchone()[0]
            displayed = min(qualified_rows, s["requested_count"] or qualified_rows)
    p = PROGRESS.get(sid) or {}
    if not s:
        if sid not in PROGRESS:
            return jsonify({"session_id": sid, "status": "unknown", "stage": "", "stages": _stage_states("", "unknown"),
                            "discovered": 0, "qualified": 0, "displayed": 0, "error": None,
                            "error_stage": "", "warning": "",
                            "facebook_verification": {"total": 0, "verified": 0, "pending": 0, "unable": 0}}), 404
        status = p.get("status", "running")
        return jsonify({"session_id": sid, "status": status, "stage": p.get("stage", ""),
                        "stages": _stage_states(p.get("stage", ""), status),
                        "discovered": 0, "qualified": 0, "displayed": 0,
                        "error": p.get("error") or None, "error_stage": p.get("error_stage", ""),
                        "warning": p.get("warning", ""),
                        "facebook_verification": {"total": 0, "verified": 0, "pending": 0, "unable": 0}})
    db_status = s["status"]
    if _is_running(sid) or db_status == "running":
        status = "running"
    elif db_status == "complete":
        status = "complete"
    elif db_status == "partial":
        status = "partial"
    elif db_status == "error":
        status = "error"
    elif db_status == "keywords_ready":
        status = "pending"  # keywords approved-pending: discovery not started yet
    else:
        status = db_status or "pending"
    stage_name = (p.get("stage") if status == "running" and p.get("stage") else None) or s["stage"] or ""
    error = None
    if status in ("error", "partial"):
        error = (p.get("error") if p.get("status") == "error" else None) or s["error"] or "Research stopped. Your research so far is saved — please press Retry."
    return jsonify({"session_id": sid, "status": status, "stage": stage_name,
                    "stages": _stage_states(stage_name, status),
                    "discovered": s["discovered_count"] or 0, "qualified": qualified_rows,
                    "displayed": displayed, "error": error,
                    "error_stage": stage_name if status in ("error", "partial") else "",
                    "warning": p.get("warning", "") if status == "running" else "",
                    # Additive field: real DB counts from the automatic
                    # Facebook verification engine (Total / Verified /
                    # Pending / Unable to Verify for this session).
                    "facebook_verification": fb_engine.verification_counts(sid)})

# ---------------- Results ----------------
def _channel_rows(session_id=None, q="", fmt="", sort="score", qualified_only=True):
    sql = """SELECT ch.*, COALESCE(v.status,'UNABLE TO VERIFY') AS fb_status, v.facebook_url AS fb_url,
             v.facebook_page_name AS fb_page_name, v.method AS fb_method, v.verified_date AS fb_date,
             v.notes AS fb_notes, s.niche AS niche, s.country AS country
             FROM channels ch JOIN sessions s ON s.id=ch.session_id LEFT JOIN verifications v ON v.channel_row_id=ch.id WHERE 1=1"""
    args = []
    if qualified_only: sql += " AND ch.qualified=1"
    if session_id: sql += " AND ch.session_id=?"; args.append(session_id)
    if q: sql += " AND ch.name LIKE ?"; args.append(f"%{q}%")
    if fmt: sql += " AND ch.content_format=?"; args.append(fmt)
    sql += {"score": " ORDER BY ch.overall_score DESC", "subs": " ORDER BY ch.subscriber_count DESC", "views": " ORDER BY ch.total_views DESC"}.get(sort, " ORDER BY ch.overall_score DESC")
    with db.get_db() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]

@app.route("/results")
def results():
    sid = request.args.get("session", type=int)
    q = request.args.get("q",""); fmt = request.args.get("format",""); sort = request.args.get("sort","score")
    session = None
    live_session = None
    with db.get_db() as c:
        running = c.execute("SELECT * FROM sessions WHERE status='running' ORDER BY id DESC LIMIT 1").fetchone()
        if running:
            live_session = running
        if sid:
            session = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        elif running:
            # No session chosen: show the LIVE running research first, so a
            # user who navigated away and comes back immediately sees it.
            session = running; sid = running["id"]
        elif c.execute("SELECT COUNT(*) FROM sessions WHERE status='complete'").fetchone()[0]:
            session = c.execute("SELECT * FROM sessions WHERE status='complete' ORDER BY id DESC LIMIT 1").fetchone(); sid = session["id"]
    rows = _channel_rows(sid, q, fmt, sort) if sid else []
    if session: rows = rows[:session["requested_count"]]
    summary = {"discovered": 0, "qualified": 0, "displayed": len(rows), "not_found": sum(1 for r in rows if r["fb_status"]=="NOT FOUND"),
               "skipped_repeat": 0}
    if session:
        summary["discovered"] = session["discovered_count"]; summary["qualified"] = session["qualified_count"]
        summary["skipped_repeat"] = session["skipped_repeat_count"] or 0
    is_live = bool(session and live_session and session["id"] == live_session["id"])
    return render_template("results.html", title="Research Results", page="results", channels=rows, session=session,
                           summary=summary, q=q, fmt=fmt, sort=sort,
                           live_session=live_session, is_live=is_live)

@app.route("/results/<int:sid>/rows.json")
def results_rows_json(sid):
    """Qualified channels saved SO FAR for a session, as JSON — the Results
    page polls this while research is running so new channels appear live
    without a page reload. Only channels that passed the strict subscriber
    filter are ever returned (qualified=1), exactly like the HTML page."""
    with db.get_db() as c:
        s = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    if not s:
        return jsonify({"session_id": sid, "status": "unknown", "rows": []}), 404
    rows = _channel_rows(sid, "", "", "score")[:s["requested_count"]]
    out = [{k: r.get(k) for k in ("id", "name", "url", "subscriber_count", "content_format", "country_evidence_type",
                                   "channel_country", "overall_score", "score_incomplete", "latest_video_title",
                                   "latest_video_url", "latest_video_date", "total_views", "total_videos",
                                   "created_date", "fb_status", "fb_page_name",
                                   "format_detail", "shorts_ratio", "subs_per_video", "avg_views_per_video")} for r in rows]
    summary = {"discovered": s["discovered_count"] or 0,
               "qualified": s["qualified_count"] or 0,
               "displayed": len(out),
               "skipped_repeat": s["skipped_repeat_count"] or 0,
               "not_found": sum(1 for r in rows if r["fb_status"] == "NOT FOUND")}
    return jsonify({"session_id": sid, "status": s["status"], "stage": s["stage"] or "", "rows": out, "summary": summary})

@app.route("/channel/<int:cid>")
def channel_detail(cid):
    with db.get_db() as c:
        ch = c.execute("SELECT ch.*, s.niche, s.country FROM channels ch JOIN sessions s ON s.id=ch.session_id WHERE ch.id=?", (cid,)).fetchone()
        if not ch: abort(404)
        ver = c.execute("SELECT * FROM verifications WHERE channel_row_id=?", (cid,)).fetchone()
        if not ver:
            c.execute("INSERT INTO verifications(channel_row_id,status,updated_at) VALUES(?, 'UNABLE TO VERIFY', ?)", (cid, now()))
            ver = c.execute("SELECT * FROM verifications WHERE channel_row_id=?", (cid,)).fetchone()
    fbcfg = db.get_api_config("facebook")
    fb_account = (fbcfg or {}).get("config", {}).get("account_name", "")
    return render_template("channel_detail.html", title=ch["name"], page="results", ch=ch, ver=ver,
                           links=fb.search_links(ch["name"], ch["niche"]), methods=fb.METHODS,
                           fb_account=fb_account)

@app.route("/channel/<int:cid>/verify", methods=["POST"])
def channel_verify(cid):
    status = request.form["status"]
    if status not in fb.STATUSES: abort(400)
    method = request.form.get("method", fb.METHODS[0])
    if method not in fb.METHODS: method = fb.METHODS[0]
    with db.get_db() as c:
        c.execute("""INSERT INTO verifications(channel_row_id,status,facebook_url,facebook_page_name,method,verified_date,notes,updated_at)
                     VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(channel_row_id) DO UPDATE SET status=excluded.status,
                     facebook_url=excluded.facebook_url, facebook_page_name=excluded.facebook_page_name,
                     method=excluded.method, verified_date=excluded.verified_date, notes=excluded.notes,
                     updated_at=excluded.updated_at""",
                  (cid, status, request.form.get("facebook_url","").strip(),
                   request.form.get("facebook_page_name","").strip(), method, now(),
                   request.form.get("notes","").strip(), now()))
    flash(f"Verification saved as {status}.")
    return redirect(url_for("channel_detail", cid=cid))

@app.route("/channel/<int:cid>/save", methods=["POST"])
def channel_save(cid):
    with db.get_db() as c:
        ch = c.execute("SELECT ch.*, s.niche, s.country FROM channels ch JOIN sessions s ON s.id=ch.session_id WHERE ch.id=?", (cid,)).fetchone()
        if not ch: abort(404)
        c.execute("INSERT OR REPLACE INTO saved_channels(channel_id,name,url,subscriber_count,niche,country,content_format,notes,saved_at) VALUES(?,?,?,?,?,?,?,?,?)",
                  (ch["channel_id"], ch["name"], ch["url"], ch["subscriber_count"], ch["niche"], ch["country"], ch["content_format"], "", now()))
    flash("Channel saved.")
    return redirect(request.referrer or url_for("results"))

@app.route("/verification-reports")
def verification_reports():
    with db.get_db() as c:
        rows = c.execute("""SELECT ch.*, v.status AS fb_status, v.facebook_url, v.facebook_page_name,
                            v.method, v.verified_date, v.notes, s.niche, s.country
                            FROM channels ch JOIN verifications v ON v.channel_row_id=ch.id
                            JOIN sessions s ON s.id=ch.session_id WHERE v.status='NOT FOUND' ORDER BY ch.overall_score DESC""").fetchall()
    return render_template("verification.html", title="Verification Reports", page="verification", rows=rows)

# ---------------- History / Saved / Keywords ----------------
@app.route("/history")
def history():
    q = request.args.get("q",""); status = request.args.get("status","")
    sql, args = "SELECT * FROM sessions WHERE 1=1", []
    if q: sql += " AND niche LIKE ?"; args.append(f"%{q}%")
    if status: sql += " AND status=?"; args.append(status)
    sql += " ORDER BY id DESC"
    with db.get_db() as c: rows = c.execute(sql, args).fetchall()
    return render_template("history.html", title="Research History", page="history", rows=rows, q=q, status=status)

@app.route("/history/<int:sid>/delete", methods=["POST"])
def history_delete(sid):
    with db.get_db() as c:
        ids = [r["id"] for r in c.execute("SELECT id FROM channels WHERE session_id=?", (sid,)).fetchall()]
        for i in ids: c.execute("DELETE FROM verifications WHERE channel_row_id=?", (i,))
        c.execute("DELETE FROM channels WHERE session_id=?", (sid,))
        c.execute("DELETE FROM keywords WHERE session_id=?", (sid,))
        c.execute("DELETE FROM sessions WHERE id=?", (sid,))
    flash("Research session deleted.")
    return redirect(url_for("history"))

@app.route("/saved")
def saved():
    q, niche, country, fmt = (request.args.get(k,"") for k in ("q","niche","country","format"))
    sql, args = "SELECT * FROM saved_channels WHERE 1=1", []
    if q: sql += " AND name LIKE ?"; args.append(f"%{q}%")
    if niche: sql += " AND niche LIKE ?"; args.append(f"%{niche}%")
    if country: sql += " AND country LIKE ?"; args.append(f"%{country}%")
    if fmt: sql += " AND content_format=?"; args.append(fmt)
    sql += " ORDER BY id DESC"
    with db.get_db() as c: rows = c.execute(sql, args).fetchall()
    return render_template("saved.html", title="Saved Channels", page="saved", rows=rows, q=q, niche=niche, country=country, fmt=fmt)

@app.route("/saved/<int:i>/notes", methods=["POST"])
def saved_notes(i):
    with db.get_db() as c: c.execute("UPDATE saved_channels SET notes=? WHERE id=?", (request.form.get("notes",""), i))
    return redirect(url_for("saved"))

@app.route("/saved/<int:i>/remove", methods=["POST"])
def saved_remove(i):
    with db.get_db() as c: c.execute("DELETE FROM saved_channels WHERE id=?", (i,))
    return redirect(url_for("saved"))

@app.route("/keywords")
def keywords_page():
    q = request.args.get("q","")
    sql, args = "SELECT * FROM keywords WHERE 1=1", []
    if q: sql += " AND keyword LIKE ?"; args.append(f"%{q}%")
    sql += " ORDER BY id DESC LIMIT 300"
    with db.get_db() as c: rows = c.execute(sql, args).fetchall()
    return render_template("keywords.html", title="Keyword Manager", page="keywords", rows=rows, q=q)

@app.route("/keywords/add", methods=["POST"])
def keywords_add():
    kw = (request.form.get("keyword") or "").strip()[:200]
    if not kw:
        flash("Please type a keyword first.", "error")
        return redirect(url_for("keywords_page"))
    with db.get_db() as c:
        dupe = c.execute("SELECT COUNT(*) FROM keywords WHERE session_id IS NULL AND keyword=?", (kw,)).fetchone()[0]
        if dupe:
            flash("That keyword is already in your saved list.", "error")
            return redirect(url_for("keywords_page"))
        c.execute("INSERT INTO keywords(session_id,keyword,country,niche,source,research_date,selected,saved) VALUES(NULL,?,?,?,'Added manually',?,1,1)",
                  (kw, request.form.get("country",""), request.form.get("niche",""), now()))
    return redirect(url_for("keywords_page"))

@app.route("/keywords/<int:i>/edit", methods=["POST"])
def keywords_edit(i):
    with db.get_db() as c: c.execute("UPDATE keywords SET keyword=? WHERE id=?", (request.form["keyword"].strip(), i))
    return redirect(url_for("keywords_page"))

@app.route("/keywords/<int:i>/delete", methods=["POST"])
def keywords_delete(i):
    with db.get_db() as c: c.execute("DELETE FROM keywords WHERE id=?", (i,))
    return redirect(url_for("keywords_page"))

# ---------------- Integrations ----------------
PROVIDERS_UI = ["youtube","trends","openai","anthropic","gemini","facebook"]

@app.route("/integrations")
def integrations():
    configs = {p: db.masked_config(p) for p in PROVIDERS_UI}
    fbcfg = db.get_api_config("facebook") or {}
    fb_account = fbcfg.get("config", {}).get("account_name", "")
    return render_template("integrations.html", title="API & Account Integration", page="integrations",
                           configs=configs, oauth_note=fb.OAUTH_NOTE,
                           fb_account=fb_account, fb_developer_configured=fb.developer_configured(),
                           fb_display=fb.connection_display(), fb_method=fb.connection_method_display())

@app.route("/integrations/<provider>/save", methods=["POST"])
def integration_save(provider):
    if provider not in PROVIDERS_UI: abort(404)
    if provider == "facebook":
        flash("Facebook credentials are configured by the developer on the backend (environment variables or server_config.json) — there is nothing for you to enter here. Use the 'Continue with Facebook' button to sign in.", "error")
        return redirect(url_for("integrations"))
    existing = (db.get_api_config(provider) or {}).get("config", {})
    cfg = dict(existing)
    for k, v in request.form.items():
        if v.strip(): cfg[k] = v.strip()
    db.save_api_config(provider, cfg, status="Not Connected" if cfg else "Not Configured")
    flash("Configuration saved (stored on this computer only, shown masked).")
    return redirect(url_for("integrations"))

@app.route("/integrations/<provider>/delete", methods=["POST"])
def integration_delete(provider):
    db.delete_api_config(provider); flash("Configuration deleted / disconnected.")
    return redirect(url_for("integrations"))

@app.route("/integrations/<provider>/test", methods=["POST"])
def integration_test(provider):
    cfg = db.get_api_config(provider)
    if provider == "facebook" and not (cfg and cfg["config"].get("access_token")):
        flash("ℹ️ " + fb.DISPLAY_NOT_CONNECTED + " — use 'Continue with Facebook' or 'Connect with an Access Token' below to connect "
              "(OAuth signs you in only on facebook.com).", "error")
        return redirect(url_for("integrations"))
    if not cfg or not cfg["config"]:
        flash("Not Configured — add your credentials first.", "error"); return redirect(url_for("integrations"))
    ok, msg = False, ""
    fb_display = None
    try:
        if provider == "youtube": ok, msg = yt.test_key(cfg["config"].get("api_key",""))
        elif provider in ai.MODELS: ok, msg = ai.test_key(provider, cfg["config"].get("api_key",""))
        elif provider == "facebook":
            # Maps the real Graph /me outcome to the brief's exact display
            # strings: Connected / Facebook Connection Expired /
            # Additional Permissions Required / Verification Service Unavailable.
            fb_display, ok = fb.test_connection()
            msg = fb_display
        elif provider == "trends":
            from providers.trends import PyTrendsProvider
            ok = PyTrendsProvider().get_keywords("test", "United States (USA)") is not None
            msg = "pytrends reachable" if ok else "pytrends unavailable (not installed or blocked) — trend data will be reported as unavailable, never fabricated."
    except FriendlyNetworkError as e:
        # RemoteDisconnected etc. — a friendly Connection Error, never a 500 page.
        ok, msg = False, str(e)
        if provider == "facebook":
            fb_display, msg = fb.DISPLAY_UNAVAILABLE, fb.DISPLAY_UNAVAILABLE
    except Exception as e:
        log.warning("Integration test for %s failed (%s: %s)", provider, type(e).__name__, e)
        msg = friendly_error_message(e, fallback=f"Could not test the {provider} connection. Please try again.")[:300]
        if provider == "facebook":
            fb_display, msg = fb.DISPLAY_UNAVAILABLE, fb.DISPLAY_UNAVAILABLE
    if provider == "facebook":
        # Persist the mapped lifecycle status (the user's display strings are
        # what gets flashed; the stored status keeps the app's vocabulary).
        if ok:
            db.set_api_status(provider, "Connected")
        elif fb_display == fb.DISPLAY_EXPIRED:
            db.set_api_status(provider, "Expired")
        elif fb_display in (fb.DISPLAY_PERMISSIONS, fb.DISPLAY_UNAVAILABLE):
            db.set_api_status(provider, "Connection Error")
    else:
        db.set_api_status(provider, "Connected" if ok else "Connection Error")
    flash(("✅ " if ok else "ℹ️ ") + http_util.sanitize(msg), None if ok else "error")
    return redirect(url_for("integrations"))

# ---------------- Facebook Login (developer-configured Meta app, official OAuth) ----------------
from flask import session as flask_session

@app.route("/facebook/login")
def facebook_login():
    if not fb.developer_configured():
        # Honest pending state: the feature is built, but the developer has not
        # configured a Meta App on the backend yet. Never fake a Connected status,
        # and never ask the user to type credentials into CreatorGap AI.
        # The dedicated facebook_status.html page explains this in plain words
        # (it deliberately does NOT look like the Integrations page, which made
        # users think they had simply been bounced back there).
        return render_template("facebook_status.html", title="Facebook Login", page="integrations")
    state = secrets.token_urlsafe(24)
    flask_session["fb_oauth_state"] = state
    return redirect(fb.oauth_dialog_url(state))

@app.route("/facebook/callback")
def facebook_callback():
    expected = flask_session.pop("fb_oauth_state", None)
    if not expected or request.args.get("state") != expected:
        flash("OAuth state validation failed — connection aborted for security.", "error")
        return redirect(url_for("integrations"))
    code = request.args.get("code")
    if not code:
        flash("Facebook did not return an authorization code (login cancelled or app not approved).", "error")
        return redirect(url_for("integrations"))
    expires_in = None
    try:
        token, expires_in = fb.exchange_code_for_token_full(code)
    except FriendlyNetworkError as e:
        # Facebook dropped the connection mid-login — friendly message, no crash.
        db.set_api_status("facebook", "Connection Error")
        flash(http_util.sanitize(str(e)) + " Facebook login was not completed — please try again.", "error")
        return redirect(url_for("integrations"))
    if not token:
        db.set_api_status("facebook", "Connection Error")
        flash("Token exchange failed. The developer should check the Meta App configuration and Meta App Review status.", "error")
        return redirect(url_for("integrations"))
    account_name, account_id = "", ""
    try:
        account_name, account_id = fb.fetch_profile(token)
    except FriendlyNetworkError:
        # Connected, but the profile lookup was interrupted — keep the honest
        # Connected status without a name rather than failing the whole login.
        log.warning("Facebook profile fetch interrupted after successful token exchange.")
    # Token stored server-side only (DB); it is masked in every UI and never rendered in full.
    fb_config = {"access_token": token, "account_name": account_name,
                 "account_id": account_id, "connection_method": "oauth",
                 "connected_at": now()}
    if expires_in:
        from datetime import timedelta
        fb_config["expires_at"] = (datetime.now() + timedelta(seconds=int(expires_in))).strftime("%Y-%m-%d %H:%M:%S")
    db.save_api_config("facebook", fb_config, status="Connected")
    flash(f"Facebook connected{f' as {account_name}' if account_name else ''} via official OAuth.")
    # A fresh connection may unlock queued automatic verifications (rows the
    # engine previously had to mark UNABLE TO VERIFY for connection reasons
    # get another chance; manual rows are never touched).
    try:
        fb_engine.requeue_auto_unable()
        fb_engine.resume_pending()
    except Exception:
        log.exception("Could not resume queued Facebook verifications after connect.")
    return redirect(url_for("integrations"))

@app.route("/facebook/connect-token", methods=["POST"])
def facebook_connect_token():
    """Alternative connection method the user asked for: paste an access
    token (e.g. from Meta's Graph API Explorer) instead of using OAuth.
    The token is validated against Graph /me before anything is stored."""
    ok, msg = fb.connect_with_token(request.form.get("access_token", ""),
                                    request.form.get("page_access_token", ""))
    flash(http_util.sanitize(msg), "success" if ok else "error")
    if ok:
        # A fresh connection may unlock queued automatic verifications.
        try:
            fb_engine.requeue_auto_unable()
            fb_engine.resume_pending()
        except Exception:
            log.exception("Could not resume queued Facebook verifications after token connect.")
    return redirect(url_for("integrations"))

@app.route("/facebook/disconnect", methods=["POST"])
def facebook_disconnect():
    db.delete_api_config("facebook")
    flash("Facebook disconnected. The stored access token was removed from this computer.")
    return redirect(url_for("integrations"))

# Backwards-compatible redirects for the old integration URLs.
@app.route("/integrations/facebook/connect")
def facebook_connect():
    return redirect(url_for("facebook_login"))

@app.route("/integrations/facebook/callback")
def facebook_callback_legacy():
    qs = urllib.parse.urlencode(request.args)
    return redirect(url_for("facebook_callback") + (f"?{qs}" if qs else ""))

# ---------------- AI Assistants ----------------
@app.route("/assistant/<provider>")
def assistant(provider):
    if provider not in ai.MODELS: abort(404)
    gate = _license_gate()
    if gate:
        return gate
    cfg = db.get_api_config(provider)
    configured = bool(cfg and cfg["config"].get("api_key"))
    convs, current, messages = [], None, []
    with db.get_db() as c:
        convs = c.execute("SELECT * FROM conversations WHERE provider=? ORDER BY updated_at DESC", (provider,)).fetchall()
        cid = request.args.get("conv", type=int)
        if cid: current = c.execute("SELECT * FROM conversations WHERE id=? AND provider=?", (cid, provider)).fetchone()
        elif convs and not request.args.get("new"): current = convs[0]
        if current: messages = c.execute("SELECT * FROM messages WHERE conversation_id=? ORDER BY id", (current["id"],)).fetchall()
    return render_template("assistant.html", title=ai.NAMES[provider], page=f"ai-{provider}", provider=provider,
                           name=ai.NAMES[provider], configured=configured, status=(cfg or {}).get("status","Not Configured"),
                           models=ai.MODELS[provider], conversations=convs, current=current, messages=messages)

@app.route("/assistant/<provider>/send", methods=["POST"])
def assistant_send(provider):
    if provider not in ai.MODELS: abort(404)
    gate = _license_gate()
    if gate:
        return gate
    cfg = db.get_api_config(provider)
    key = (cfg or {}).get("config", {}).get("api_key", "")
    if not key:
        flash("API key missing — configure it in the Integration Center.", "error"); return redirect(url_for("assistant", provider=provider))
    model = request.form.get("model", ai.MODELS[provider][0])
    text = request.form["message"].strip()
    cid = request.form.get("conv", type=int)
    with db.get_db() as c:
        if not cid:
            cur = c.execute("INSERT INTO conversations(provider,title,model,created_at,updated_at) VALUES(?,?,?,?,?)",
                            (provider, text[:40] or "New conversation", model, now(), now()))
            cid = cur.lastrowid
        c.execute("INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?, 'user', ?, ?)", (cid, text, now()))
        history = [dict(r) for r in c.execute("SELECT role,content FROM messages WHERE conversation_id=? ORDER BY id", (cid,)).fetchall()]
    if request.form.get("share_context"):
        with db.get_db() as c:
            s = c.execute("SELECT * FROM sessions WHERE status='complete' ORDER BY id DESC LIMIT 1").fetchone()
        if s:
            history.insert(0, {"role": "system", "content": f"CreatorGap AI research context (shared by the user for this message only): niche={s['niche']}, country={s['country']}, format={s['content_format']}, discovered={s['discovered_count']}, qualified={s['qualified_count']}."})
    try:
        reply = ai.chat(provider, key, model, history)
        db.set_api_status(provider, "Connected")
    except FriendlyNetworkError as e:
        # RemoteDisconnected etc. — friendly connection error, status recorded
        # as Connection Error, user's message stays saved in the conversation.
        reply = None
        flash(http_util.sanitize(str(e)), "error")
        db.set_api_status(provider, "Connection Error")
    except Exception as e:
        reply = None
        log.warning("AI chat (%s) failed (%s: %s)", provider, type(e).__name__, e)
        flash(f"AI provider error: {http_util.sanitize(str(e)[:250])}", "error")
        db.set_api_status(provider, "Connection Error")
    if reply:
        with db.get_db() as c:
            c.execute("INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?, 'assistant', ?, ?)", (cid, reply, now()))
            c.execute("UPDATE conversations SET updated_at=?, model=? WHERE id=?", (now(), model, cid))
    return redirect(url_for("assistant", provider=provider, conv=cid))

@app.route("/assistant/conv/<int:cid>/rename", methods=["POST"])
def conv_rename(cid):
    with db.get_db() as c:
        r = c.execute("SELECT provider FROM conversations WHERE id=?", (cid,)).fetchone()
        c.execute("UPDATE conversations SET title=? WHERE id=?", (request.form["title"].strip() or "Conversation", cid))
    return redirect(url_for("assistant", provider=r["provider"], conv=cid))

@app.route("/assistant/conv/<int:cid>/delete", methods=["POST"])
def conv_delete(cid):
    with db.get_db() as c:
        r = c.execute("SELECT provider FROM conversations WHERE id=?", (cid,)).fetchone()
        c.execute("DELETE FROM messages WHERE conversation_id=?", (cid,))
        c.execute("DELETE FROM conversations WHERE id=?", (cid,))
    return redirect(url_for("assistant", provider=r["provider"]))

# ---------------- Exports ----------------
def _dataset(key):
    with db.get_db() as c:
        if key == "results":
            rows = c.execute("""SELECT ch.name,ch.url,ch.subscriber_count,ch.created_date,ch.total_views,ch.total_videos,ch.content_format,ch.format_detail,ch.shorts_ratio,ch.subs_per_video,ch.avg_views_per_video,ch.overall_score,ch.latest_video_title,ch.latest_video_url,ch.channel_country,ch.country_evidence_type,COALESCE(v.status,'UNABLE TO VERIFY') fb_status,v.facebook_page_name,v.facebook_url AS facebook_url,v.method AS verification_method,v.verified_date,s.niche,s.country FROM channels ch JOIN sessions s ON s.id=ch.session_id LEFT JOIN verifications v ON v.channel_row_id=ch.id WHERE ch.qualified=1 ORDER BY ch.overall_score DESC""").fetchall()
        elif key == "saved":
            rows = c.execute("SELECT name,url,subscriber_count,niche,country,content_format,notes,saved_at FROM saved_channels").fetchall()
        elif key == "verification":
            rows = c.execute("""SELECT ch.name,ch.url,ch.subscriber_count,s.country,v.status,v.facebook_page_name,v.facebook_url,v.method,v.verified_date,v.notes FROM channels ch JOIN verifications v ON v.channel_row_id=ch.id JOIN sessions s ON s.id=ch.session_id WHERE v.status='NOT FOUND'""").fetchall()
        elif key == "keywords":
            rows = c.execute("SELECT keyword,niche,country,trend_direction,trend_score,relevance_score,source,research_date FROM keywords").fetchall()
        else:
            rows = c.execute("SELECT id,niche,country,content_format,requested_count,discovered_count,qualified_count,status,created_at FROM sessions").fetchall()
        return [dict(r) for r in rows]

@app.route("/exports")
def exports_page():
    gate = _license_gate()
    if gate:
        return gate
    return render_template("exports.html", title="Export Center", page="exports")

@app.route("/export/<key>.<ext>")
def export(key, ext):
    gate = _license_gate()
    if gate:
        return gate
    if key not in ("results","saved","verification","keywords","history"): abort(404)
    rows = _dataset(key)
    headers = list(rows[0].keys()) if rows else ["no_data"]
    if ext == "csv":
        buf = io.StringIO(); w = csv.DictWriter(buf, fieldnames=headers); w.writeheader()
        for r in rows: w.writerow(r)
        # utf-8-sig (BOM) so Excel opens Urdu/Arabic/emoji text correctly
        # instead of showing mojibake; quoting is handled by DictWriter.
        return send_file(io.BytesIO(buf.getvalue().encode("utf-8-sig")), as_attachment=True, download_name=f"creatorgap_{key}.csv", mimetype="text/csv")
    if ext == "xlsx":
        from openpyxl import Workbook
        wb = Workbook(); ws = wb.active; ws.title = key.title()
        ws.append(headers)
        for r in rows: ws.append([r.get(h) for h in headers])
        buf = io.BytesIO(); wb.save(buf); buf.seek(0)
        return send_file(buf, as_attachment=True, download_name=f"creatorgap_{key}.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    abort(404)

# ---------------- License ----------------
@app.route("/license", methods=["GET","POST"])
def license_page():
    if request.method == "POST":
        action = request.form.get("action", "activate")
        if action == "deactivate":
            lic.deactivate()
            flash("License deactivated.")
            return redirect(url_for("license_page"))
        ok, msg = lic.activate(request.form.get("license_key", ""))
        flash(msg, "success" if ok else "error")
        return redirect(url_for("license_page"))
    return render_template("license.html", title="License", page="license",
                           status=lic.license_status(), version=APP_VERSION)


# ---------------- Updates ----------------
@app.route("/settings/update/check", methods=["POST"])
def update_check():
    result = upd.check_for_updates(APP_VERSION)
    db.set_setting("update_check", json.dumps(result))
    db.set_setting("update_last_check", date.today().isoformat())
    if result.get("update_available"):
        flash(f"Update available: version {result['latest']} — see the Updates section below.")
    elif result.get("error"):
        flash(result["error"], "error")
    else:
        flash(f"You are on the latest version ({APP_VERSION}).")
    return redirect(url_for("settings_page"))


@app.route("/settings/update/install", methods=["POST"])
def update_install():
    # Re-check first so we install exactly what the manifest offers now.
    result = upd.check_for_updates(APP_VERSION)
    if not result.get("update_available"):
        flash(result.get("error") or "No update is available.", "error")
        return redirect(url_for("settings_page"))
    try:
        backups_dir = os.path.join(upd.PROJECT_ROOT, "backups")
        zip_path = upd.download_update(result, dest_dir=backups_dir)
        upd.verify_zip(zip_path)
        upd.backup_current(upd.PROJECT_ROOT, APP_VERSION)
        upd.write_pending(upd.PROJECT_ROOT, zip_path, result["latest"], result["sha256"])
    except upd.UpdateError as e:
        flash(str(e), "error")
        return redirect(url_for("settings_page"))
    if os.name == "nt":
        try:
            subprocess.Popen(["cmd", "/c", "start", "", "update.bat"],
                             cwd=upd.PROJECT_ROOT,
                             creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
        except Exception:
            log.exception("Could not launch update.bat")
            flash("The update was downloaded, but the installer could not be started. Please close the app and run update.bat manually.", "error")
            return redirect(url_for("settings_page"))
        # Give the browser time to receive this page, then exit so the
        # updater can replace the app files.
        threading.Timer(2.0, lambda: os._exit(0)).start()
        return render_template("update_restarting.html", title="Installing update",
                               page="settings", version=result["latest"])
    flash("Update downloaded and staged. On Windows, close the app and run update.bat to install it.")
    return redirect(url_for("settings_page"))


# ---------------- Settings ----------------
@app.route("/settings", methods=["GET","POST"])
def settings_page():
    if request.method == "POST":
        dc = (request.form.get("default_country") or "").strip() or None
        if dc and dc not in COUNTRIES:
            flash("Default country must be one of the 11 supported countries.", "error")
            return redirect(url_for("settings_page"))
        # Validate every value before saving — an invalid theme/format/count
        # must never be persisted and surprise the user later.
        valid = {"theme": ("dark", "light"), "default_format": ("Shorts", "Long-form", "Mixed"),
                 "default_count": ("5", "10", "15", "20")}
        for k, allowed in valid.items():
            v = request.form.get(k)
            if v and v not in allowed:
                flash(f"Invalid value for {k.replace('_', ' ')} — settings were not saved.", "error")
                return redirect(url_for("settings_page"))
        for k in ("theme","default_country","default_format","default_count"):
            if request.form.get(k): db.set_setting(k, request.form[k])
        flash("Settings saved."); return redirect(url_for("settings_page"))
    s = {k: db.get_setting(k) for k in ("theme","default_country","default_format","default_count","version")}
    update_info = None
    try:
        raw = db.get_setting("update_check")
        if raw:
            update_info = json.loads(raw)
    except Exception:
        update_info = None
    return render_template("settings.html", title="Application Settings", page="settings", s=s, theme=s["theme"], countries=COUNTRIES, db_path=db.DB_PATH,
                           update=update_info, last_check=db.get_setting("update_last_check"))

@app.route("/settings/theme", methods=["POST"])
def theme_toggle():
    db.set_setting("theme", "light" if db.get_setting("theme") == "dark" else "dark")
    return jsonify({"ok": True})

@app.route("/settings/backup")
def backup():
    # Use SQLite's backup API into a temp file instead of copying the live DB
    # file: with WAL mode a raw file copy taken while research is running can
    # miss the newest committed data (it sits in the -wal file). The backup
    # API always produces a complete, consistent snapshot.
    import sqlite3, tempfile
    tmp = tempfile.NamedTemporaryFile(prefix="creatorgap_backup_", suffix=".db", delete=False)
    tmp.close()
    src = db._connect()
    try:
        dst = sqlite3.connect(tmp.name)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return send_file(tmp.name, as_attachment=True, download_name="creatorgap_backup.db")

if __name__ == "__main__":
    db.init_db()
    db.set_setting("version", APP_VERSION)
    # Silent once-a-day update check (never blocks startup, never shows
    # errors here — the result appears in Settings when the user looks).
    def _daily_update_check():
        try:
            if db.get_setting("update_last_check", "") == date.today().isoformat():
                return
            result = upd.check_for_updates(APP_VERSION)
            db.set_setting("update_check", json.dumps(result))
            db.set_setting("update_last_check", date.today().isoformat())
        except Exception:
            pass
    threading.Thread(target=_daily_update_check, daemon=True).start()
    # Resume any automatic Facebook verifications that were still queued when
    # the app was last closed (completed results are already saved; only
    # pending rows are picked up, and only if a Facebook account is connected).
    try:
        fb_engine.resume_pending()
    except Exception:
        log.exception("Could not resume queued Facebook verifications at startup.")
    # Port already in use = the app is almost certainly already running (the
    # user double-clicked start.bat twice). Show a friendly message and open
    # the browser to the running app instead of dying with a raw traceback.
    import socket
    _probe = socket.socket()
    _probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        _probe.bind(("127.0.0.1", 5000))
    except OSError:
        print("CreatorGap AI is already running on this computer.")
        print("Opening it in your browser now: http://127.0.0.1:5000")
        if not os.environ.get("CREATORGAP_NO_BROWSER"):
            import webbrowser
            try:
                webbrowser.open("http://127.0.0.1:5000")
            except Exception:
                pass
        raise SystemExit(0)
    finally:
        _probe.close()
    print("CreatorGap AI by Sadiq is starting... your browser will open automatically.")
    print("If your browser does not open by itself, type this address in your browser: http://127.0.0.1:5000")
    # Auto-open the browser only AFTER the server is actually responding,
    # so the user never has to type the address or refresh a dead page.
    if not os.environ.get("CREATORGAP_NO_BROWSER"):
        def _open_browser_when_ready():
            import time, urllib.request, webbrowser
            for _ in range(120):
                try:
                    urllib.request.urlopen("http://127.0.0.1:5000", timeout=1)
                    break
                except Exception:
                    time.sleep(0.5)
            try:
                webbrowser.open("http://127.0.0.1:5000")
            except Exception:
                print("Could not open your browser automatically. Please open it yourself and go to: http://127.0.0.1:5000")
        threading.Thread(target=_open_browser_when_ready, daemon=True).start()
    try:
        app.run(host="127.0.0.1", port=5000, debug=False)
    except OSError:
        print("CreatorGap AI could not start because something else is using port 5000.")
        print("If CreatorGap AI is already open in your browser, you can keep using it there.")
        raise SystemExit(1)
else:
    db.init_db()
    try:
        db.set_setting("version", APP_VERSION)
    except Exception:
        pass
