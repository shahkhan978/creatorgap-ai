"""Facebook Automatic Verification Engine.

Purpose: after YouTube discovery completes for a research session, this
engine automatically investigates — in the backend, with no manual searching
by the user — whether each qualified YouTube channel has an associated
Facebook Page, and saves the result into the EXISTING verifications table
(status / facebook_page_name / facebook_page_url / method / verified_date /
notes), so the existing Research Results and Verification Reports pages show
it completely unchanged.

How it works (official Meta capabilities only — no scraping, no CAPTCHA
bypass, no AI models, no invented endpoints):

  * The connected user's own access token (official Facebook Login OAuth,
    stored server-side only) is used with the Meta Graph API.
  * Lookups attempted per channel, through providers/facebook.graph_get:
      - GET /search?type=page&q=<channel name>  — public Page search. This is
        entitled ONLY when Meta has approved Page Public Content Access for
        the developer's app. Without that approval Meta returns a permission
        error, and every affected channel is honestly UNABLE TO VERIFY.
      - GET /me/accounts — Pages the connected user manages/admins. Always a
        legitimate lookup with the user's own token (needs pages_show_list;
        a permission error here is classified, not hidden).
  * Evidence matching uses ONLY data the API actually returned: page name
    similarity to the channel/brand name, the page's public URL, its
    about/description text vs the channel's niche/description, and
    cross-platform links (a page whose website/about links back to the
    YouTube channel is strong evidence).

Status decision rules (exactly the app's three statuses):
  * FOUND — strong evidence only: page name is an exact/near-exact match
    (>= 0.90 similarity) AND at least one corroborating signal (a YouTube
    cross-link on the page, or the page's about/description clearly matching
    the channel's niche/content). A name match alone is NEVER enough.
  * NOT FOUND — allowed ONLY when at least one permitted lookup actually
    completed successfully (HTTP 200, results examined) and no plausible
    matching page was in the results.
  * UNABLE TO VERIFY — everything else: no Facebook connection, expired
    token, insufficient Meta permissions, API blocked/rate-limited after
    retries, or a plausible page whose evidence is inconclusive.

Queueing / persistence: each verification row carries a queue_state
('pending' / 'processing' / 'done'). Results are committed per channel the
moment they are decided, so closing the app mid-run loses nothing. On app
startup, resume_pending() picks up pending/processing rows again (only when
a Facebook connection exists). Rows a user verified MANUALLY (method is one
of the manual workflow methods, set through the channel page) are never
queued and never overwritten by this engine.
"""
import difflib
import logging
import re
import threading
import time
import traceback
from datetime import datetime

import db
from providers import facebook as fb
from providers import http_util
from providers.http_util import FriendlyNetworkError

log = logging.getLogger("creatorgap.facebook_engine")

METHOD_AUTO = "Meta Graph API (automatic)"
NAME_FOUND_THRESHOLD = 0.90      # exact / near-exact name match required
NAME_PLAUSIBLE_THRESHOLD = 0.60  # below this a page is not even a candidate

_sleep = time.sleep  # module-level so tests can patch out retry delays
_ACTIVE = {}         # session_id -> threading.Thread
_ACTIVE_LOCK = threading.Lock()


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Evidence matching — pure functions over data the Graph API actually returned
# ---------------------------------------------------------------------------

def _norm(text):
    """Normalise a name for comparison: lowercase, keep letters/digits/spaces."""
    t = re.sub(r"[^a-z0-9 ]+", " ", str(text or "").lower())
    return re.sub(r"\s+", " ", t).strip()


def name_similarity(a, b):
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        return 0.93
    return difflib.SequenceMatcher(None, na, nb).ratio()


def evaluate_match(channel, page, niche_words):
    """Compare one Graph API page record with one YouTube channel.
    Returns (verdict, score, evidence_notes) where verdict is 'FOUND' or
    'INCONCLUSIVE'. Purely a function of the returned data — no guessing."""
    evidence = []
    score = name_similarity(channel.get("name"), page.get("name"))
    if score >= NAME_FOUND_THRESHOLD:
        evidence.append("page name is an exact/near-exact match for the YouTube channel name")
    elif score >= NAME_PLAUSIBLE_THRESHOLD:
        evidence.append("page name is similar to the YouTube channel name, but not an exact match")

    page_text = " ".join(str(page.get(k) or "") for k in ("about", "description", "website", "link"))
    page_text_l = page_text.lower()
    channel_id = str(channel.get("channel_id") or "")
    channel_url = str(channel.get("url") or "")
    cross_link = bool(
        (channel_id and channel_id in page_text) or
        (channel_url and channel_url in page_text) or
        ("youtube.com" in page_text_l and channel.get("name") and
         _norm(channel.get("name")) and _norm(channel.get("name")) in _norm(page_text)))
    if cross_link:
        evidence.append("the page links back to this YouTube channel (cross-platform link)")

    words = {w for w in (niche_words or set()) if len(w) > 2}
    hits = sorted(w for w in words if w in page_text_l)
    desc_signal = len(hits) >= 2
    if desc_signal:
        evidence.append("the page's about/description matches the channel's niche (" +
                        ", ".join(hits[:4]) + ")")

    if score >= NAME_FOUND_THRESHOLD and (cross_link or desc_signal):
        return "FOUND", score, evidence
    return "INCONCLUSIVE", score, evidence


# ---------------------------------------------------------------------------
# Graph call plumbing — one retry for rate limits, per-run caching, and a
# hard stop once the token turns out to be expired (it will not recover
# inside this run, so remaining channels are decided without more calls).
# ---------------------------------------------------------------------------

def _call(fn):
    """Run one Graph lookup; retry once on rate limiting. A dropped
    connection (FriendlyNetworkError) becomes kind='unavailable'."""
    res = None
    for attempt in range(2):
        try:
            res = fn()
        except FriendlyNetworkError:
            return fb.GraphResult(False, kind="unavailable")
        if res.ok or res.kind != "rate_limit" or attempt == 1:
            return res
        log.info("Graph API rate limit — retrying once after a short pause.")
        _sleep(2)
    return res


class _GraphCache:
    """Per-run cache: identical channel names are looked up once, and the
    managed-pages list is fetched once per run, not once per channel."""

    def __init__(self, token):
        self.token = token
        self.expired = False
        self._search = {}
        self._managed = None

    def search(self, query):
        if query not in self._search:
            self._search[query] = _call(lambda: fb.search_pages(self.token, query))
            if self._search[query].kind == "expired":
                self.expired = True
        return self._search[query]

    def managed(self):
        if self._managed is None:
            self._managed = _call(lambda: fb.list_managed_pages(self.token))
            if self._managed.kind == "expired":
                self.expired = True
        return self._managed


# ---------------------------------------------------------------------------
# Persistence — always into the existing verifications fields.
# ---------------------------------------------------------------------------

def _save(channel_row_id, status, page_name, page_url, notes, queue_state):
    notes = http_util.sanitize(notes or "")[:1000]
    with db.get_db() as c:
        c.execute("""INSERT INTO verifications(channel_row_id,status,facebook_url,facebook_page_name,method,verified_date,notes,updated_at,queue_state)
                     VALUES(?,?,?,?,?,?,?,?,?)
                     ON CONFLICT(channel_row_id) DO UPDATE SET status=excluded.status,
                       facebook_url=excluded.facebook_url, facebook_page_name=excluded.facebook_page_name,
                       method=excluded.method, verified_date=excluded.verified_date,
                       notes=excluded.notes, updated_at=excluded.updated_at,
                       queue_state=excluded.queue_state""",
                  (channel_row_id, status, page_url or "", page_name or "",
                   METHOD_AUTO, _now(), notes, _now(), queue_state))


def _set_queue(channel_row_id, queue_state):
    with db.get_db() as c:
        c.execute("UPDATE verifications SET queue_state=?, updated_at=? WHERE channel_row_id=?",
                  (queue_state, _now(), channel_row_id))


def ensure_pending(session_id):
    """Queue every qualified channel of a session for automatic verification.
    Only placeholder rows (created by the research pipeline with no method
    yet) and rows this engine itself owns are queued — manual verifications
    are never touched."""
    with db.get_db() as c:
        rows = c.execute("SELECT id FROM channels WHERE session_id=? AND qualified=1", (session_id,)).fetchall()
        for r in rows:
            c.execute("INSERT OR IGNORE INTO verifications(channel_row_id,status,updated_at,queue_state) "
                      "VALUES(?, 'UNABLE TO VERIFY', ?, 'pending')", (r["id"], _now()))
            # Only genuine placeholders are queued: rows the research pipeline
            # created but nobody has ever verified (no method, no verified
            # date). FOUND / NOT FOUND rows and engine-completed rows have a
            # verified_date and are NEVER re-queued here — that is what makes
            # a second run skip already-verified channels entirely.
            c.execute("""UPDATE verifications SET queue_state='pending'
                         WHERE channel_row_id=? AND queue_state='done'
                           AND (method IS NULL OR method=?) AND verified_date IS NULL""",
                      (r["id"], METHOD_AUTO))


def verification_counts(session_id):
    """Real DB counts for the progress/status JSON:
    total qualified channels, verified (queue done), pending (queued or
    processing), unable (final rows whose status is UNABLE TO VERIFY)."""
    with db.get_db() as c:
        total = c.execute("SELECT COUNT(*) FROM channels WHERE session_id=? AND qualified=1",
                          (session_id,)).fetchone()[0]
        done = c.execute("""SELECT COUNT(*) FROM verifications v JOIN channels ch ON ch.id=v.channel_row_id
                            WHERE ch.session_id=? AND ch.qualified=1 AND v.queue_state='done'""",
                         (session_id,)).fetchone()[0]
        unable = c.execute("""SELECT COUNT(*) FROM verifications v JOIN channels ch ON ch.id=v.channel_row_id
                              WHERE ch.session_id=? AND ch.qualified=1 AND v.queue_state='done'
                                AND v.status='UNABLE TO VERIFY'""",
                           (session_id,)).fetchone()[0]
    return {"total": total, "verified": done, "pending": max(0, total - done), "unable": unable}


def requeue_auto_unable():
    """After a (re)connection, give this engine's own UNABLE TO VERIFY rows
    another chance (permissions may have been granted, a token renewed...).
    Manual rows and FOUND / NOT FOUND rows are never re-queued."""
    with db.get_db() as c:
        c.execute("""UPDATE verifications SET queue_state='pending'
                     WHERE queue_state='done' AND method=? AND status='UNABLE TO VERIFY'""",
                  (METHOD_AUTO,))


# ---------------------------------------------------------------------------
# The engine itself
# ---------------------------------------------------------------------------

_UNABLE_NOTES = {
    "expired": fb.DISPLAY_EXPIRED + " — reconnect Facebook to resume automatic verification.",
    "permission": fb.DISPLAY_PERMISSIONS + " — Meta did not permit public Page search for this app "
                  "(Page Public Content Access and/or Meta App Review may be required).",
    "rate_limit": fb.DISPLAY_UNAVAILABLE + " — Meta rate-limited the lookups; this channel stays "
                  "queued and will be retried automatically.",
    "unavailable": fb.DISPLAY_UNAVAILABLE + " — the Meta Graph API could not be reached; this "
                   "channel stays queued and will be retried automatically.",
}


def _verify_channel(row, niche_words, conn, cache):
    """Decide and save the verification for ONE channel row (dict)."""
    rid = row["id"]
    _set_queue(rid, "processing")

    if cache.expired:
        _save(rid, "UNABLE TO VERIFY", "", "", _UNABLE_NOTES["expired"], "done")
        return

    candidates, seen_ids = [], set()
    completed_lookup = False
    problems = []

    def absorb(res):
        nonlocal completed_lookup
        if res.ok:
            completed_lookup = True
            for page in (res.data.get("data") or []):
                pid = str(page.get("id") or "")
                if pid and pid not in seen_ids:
                    seen_ids.add(pid)
                    candidates.append(page)
        elif res.kind:
            problems.append(res.kind)

    absorb(cache.search(str(row["name"] or "")))
    if not cache.expired:
        absorb(cache.managed())

    if cache.expired:
        db.set_api_status("facebook", "Expired")
        _save(rid, "UNABLE TO VERIFY", "", "", _UNABLE_NOTES["expired"], "done")
        return

    best = None  # (verdict, score, page, evidence)
    for page in candidates:
        verdict, score, evidence = evaluate_match(row, page, niche_words)
        if best is None or score > best[1]:
            best = (verdict, score, page, evidence)
        if verdict == "FOUND":
            best = (verdict, score, page, evidence)
            break

    if best and best[0] == "FOUND":
        page = best[2]
        notes = ("Automatic verification via the Meta Graph API: " + "; ".join(best[3]) + ".")
        _save(rid, "FOUND", page.get("name") or "", page.get("link") or "", notes, "done")
        return

    if completed_lookup:
        if best and best[1] >= NAME_PLAUSIBLE_THRESHOLD:
            notes = ("Automatic verification via the Meta Graph API completed, but the evidence is "
                     "inconclusive: a similar Facebook page exists, yet it could not be confirmed "
                     "as this creator's page (" + "; ".join(best[3]) + ").")
            _save(rid, "UNABLE TO VERIFY", "", "", notes, "done")
        else:
            notes = ("Automatic verification via the Meta Graph API completed using the permitted "
                     "lookups available to the connected account (public Page search where "
                     "entitled, plus Pages managed by the connected account); no relevant "
                     "Facebook page was identified for this channel.")
            _save(rid, "NOT FOUND", "", "", notes, "done")
        return

    # No permitted lookup completed — NEVER call this NOT FOUND.
    kind = "permission" if "permission" in problems else \
           ("rate_limit" if "rate_limit" in problems else "unavailable")
    queue = "pending" if kind in ("rate_limit", "unavailable") else "done"
    _save(rid, "UNABLE TO VERIFY", "", "", _UNABLE_NOTES[kind], queue)


def run_for_session(session_id):
    """Verify every queued qualified channel of one session. Safe to call
    again — channels already finally verified are skipped, so no duplicate
    API calls are made for them. Returns the real DB counts afterwards."""
    with db.get_db() as c:
        sess = c.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        if not sess:
            return verification_counts(session_id)
        kws = [r["keyword"] for r in c.execute(
            "SELECT keyword FROM keywords WHERE session_id=? AND selected=1", (session_id,)).fetchall()]
        rows = [dict(r) for r in c.execute(
            """SELECT ch.*, v.queue_state AS qstate FROM channels ch
               LEFT JOIN verifications v ON v.channel_row_id=ch.id
               WHERE ch.session_id=? AND ch.qualified=1 ORDER BY ch.overall_score DESC""",
            (session_id,)).fetchall()]
    niche_words = set()
    for text in [sess["niche"] or ""] + kws:
        niche_words |= set(re.findall(r"[a-z0-9]+", str(text).lower()))

    todo = [r for r in rows if r.get("qstate") in ("pending", "processing")]
    if not todo:
        return verification_counts(session_id)

    conn = fb.get_stored_connection()
    if not conn["connected"]:
        for r in todo:
            _save(r["id"], "UNABLE TO VERIFY", "", "",
                  fb.DISPLAY_NOT_CONNECTED + " — connect a Facebook account with the "
                  "'Continue with Facebook' button to enable automatic verification.", "done")
        return verification_counts(session_id)
    if fb._expiry_passed(conn):
        db.set_api_status("facebook", "Expired")
        for r in todo:
            _save(r["id"], "UNABLE TO VERIFY", "", "", _UNABLE_NOTES["expired"], "done")
        return verification_counts(session_id)

    # One retrieval point for the token (OAuth or pasted access token — the
    # stored connection is the same row either way).
    cache = _GraphCache(fb.get_access_token() or conn["token"])
    for r in todo:
        try:
            _verify_channel(r, niche_words, conn, cache)
        except Exception:
            # One channel must never kill the whole verification run. The
            # traceback is logged server-side only (sanitized — a transport
            # error can embed a URL); the channel stays queued for a retry.
            log.error("Automatic verification failed for channel row %s\n%s",
                      r["id"], http_util.sanitize(traceback.format_exc()))
            _set_queue(r["id"], "pending")
    return verification_counts(session_id)


def start_for_session(session_id):
    """Start the engine for a session in a background thread (no-op if a run
    for that session is already active). Returns True if a thread started."""
    with _ACTIVE_LOCK:
        t = _ACTIVE.get(session_id)
        if t and t.is_alive():
            return False
        t = threading.Thread(target=run_for_session, args=(session_id,), daemon=True,
                             name=f"fb-verify-{session_id}")
        _ACTIVE[session_id] = t
        t.start()
        return True


def resume_pending(wait=False):
    """Resume queued verifications left over from previous sessions — called
    when the application starts. Interrupted 'processing' rows are reset to
    'pending' first. Without a Facebook connection nothing is started (the
    rows stay queued, honestly). With wait=True the runs happen in this
    thread (used by tests); otherwise one background thread works through
    the sessions in order."""
    with db.get_db() as c:
        c.execute("UPDATE verifications SET queue_state='pending' WHERE queue_state='processing'")
        sids = [r["session_id"] for r in c.execute(
            """SELECT DISTINCT ch.session_id AS session_id FROM verifications v
               JOIN channels ch ON ch.id=v.channel_row_id
               WHERE v.queue_state='pending' AND ch.qualified=1""").fetchall()]
    if not sids:
        return []
    if not fb.get_stored_connection()["connected"]:
        log.info("Facebook verification resume skipped: no Facebook account connected.")
        return []

    def _work():
        for sid in sids:
            try:
                run_for_session(sid)
            except Exception:
                log.exception("Facebook verification resume failed for session %s", sid)

    if wait:
        _work()
    else:
        threading.Thread(target=_work, daemon=True, name="fb-verify-resume").start()
    return sids
