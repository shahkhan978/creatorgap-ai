"""CreatorGap AI - SQLite database layer. Parameterized SQL only."""
import sqlite3, os, json, threading
from contextlib import contextmanager

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "data", "creatorgap.db")
_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS api_configs(provider TEXT PRIMARY KEY, config TEXT, status TEXT DEFAULT 'Not Configured', updated_at TEXT);
CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY AUTOINCREMENT, niche TEXT, country TEXT, content_format TEXT, requested_count INTEGER, status TEXT DEFAULT 'draft', stage TEXT DEFAULT '', discovered_count INTEGER DEFAULT 0, qualified_count INTEGER DEFAULT 0, trend_source TEXT, trend_status TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS keywords(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER, keyword TEXT, country TEXT, niche TEXT, trend_direction TEXT, trend_score REAL, relevance_score REAL, source TEXT, research_date TEXT, selected INTEGER DEFAULT 1, saved INTEGER DEFAULT 0, UNIQUE(session_id, keyword));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER, channel_id TEXT, name TEXT, url TEXT, subscriber_count INTEGER, hidden_subs INTEGER DEFAULT 0, created_date TEXT, total_views INTEGER, total_videos INTEGER, latest_video_title TEXT, latest_video_url TEXT, latest_video_date TEXT, latest_video_views INTEGER, content_format TEXT DEFAULT 'Needs Review', matched_keywords TEXT, country_relevance REAL, niche_relevance REAL, recent_relevance REAL, consistency REAL, engagement REAL, overall_score REAL, score_incomplete INTEGER DEFAULT 0, qualified INTEGER DEFAULT 0, UNIQUE(session_id, channel_id));
CREATE TABLE IF NOT EXISTS verifications(id INTEGER PRIMARY KEY AUTOINCREMENT, channel_row_id INTEGER UNIQUE, status TEXT DEFAULT 'UNABLE TO VERIFY', facebook_url TEXT, notes TEXT, updated_at TEXT, queue_state TEXT DEFAULT 'done');
CREATE TABLE IF NOT EXISTS saved_channels(id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id TEXT UNIQUE, name TEXT, url TEXT, subscriber_count INTEGER, niche TEXT, country TEXT, content_format TEXT, notes TEXT, saved_at TEXT);
CREATE TABLE IF NOT EXISTS conversations(id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT, title TEXT DEFAULT 'New conversation', model TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id INTEGER, role TEXT, content TEXT, created_at TEXT);
-- 30-day repeat rule (v1.3.0): every channel actually DISPLAYED for a niche is
-- recorded here, so the next research for the SAME niche does not pick the
-- same channels again for 30 days. Niche is stored normalized (lowercase,
-- single spaces) and matching is per (channel_id, niche).
CREATE TABLE IF NOT EXISTS channel_niche_history(channel_id TEXT NOT NULL, niche TEXT NOT NULL, last_shown_at TEXT NOT NULL, times_shown INTEGER DEFAULT 1, PRIMARY KEY(channel_id, niche));
"""

def _add_column_if_missing(c, table, column, ddl):
    cols = [r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()]
    if column not in cols:
        c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

def _connect():
    """One connection per caller/thread (sqlite3 connections are not shared
    across threads). WAL mode lets the background research thread write while
    the user keeps browsing, and busy_timeout makes a writer wait for a lock
    instead of surfacing 'database is locked' to the user."""
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn

def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with _lock, _connect() as c:
        c.executescript(SCHEMA)
        # Migration-safe column additions (existing databases are upgraded in place).
        _add_column_if_missing(c, "channels", "channel_country", "TEXT")
        _add_column_if_missing(c, "channels", "country_evidence_type", "TEXT")
        # v1.3.0: format detail (Shorts Only / Mostly Shorts / ...), Shorts share,
        # and virality figures (subs per video, avg views per video).
        _add_column_if_missing(c, "channels", "shorts_ratio", "REAL")
        _add_column_if_missing(c, "channels", "format_detail", "TEXT")
        _add_column_if_missing(c, "channels", "subs_per_video", "REAL")
        _add_column_if_missing(c, "channels", "avg_views_per_video", "REAL")
        _add_column_if_missing(c, "channels", "virality_score", "REAL")
        _add_column_if_missing(c, "sessions", "skipped_repeat_count", "INTEGER DEFAULT 0")
        _add_column_if_missing(c, "sessions", "error", "TEXT")
        _add_column_if_missing(c, "verifications", "facebook_page_name", "TEXT")
        _add_column_if_missing(c, "verifications", "method", "TEXT")
        _add_column_if_missing(c, "verifications", "verified_date", "TEXT")
        # Automatic-verification queue state: 'pending' (waiting for the engine),
        # 'processing' (engine is working on it), 'done' (final — includes all
        # manual verifications, which are never queued). Rows created before
        # this column existed default to 'done', so nothing already verified
        # by hand is ever re-queued automatically.
        _add_column_if_missing(c, "verifications", "queue_state", "TEXT DEFAULT 'done'")
        for k, v in [("theme","dark"),("default_country","Pakistan"),("default_format","Mixed"),("default_count","10"),("version","1.4.0")]:
            c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        # If a previous version stored a now-unsupported default country, reset it
        # to a supported one (the 11-country list is the only valid set).
        from providers.countries import COUNTRIES
        r = c.execute("SELECT value FROM settings WHERE key='default_country'").fetchone()
        if r and r[0] not in COUNTRIES:
            c.execute("UPDATE settings SET value='Pakistan' WHERE key='default_country'")
        c.commit()

@contextmanager
def get_db():
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()

def normalize_niche(niche):
    """Canonical niche key for the 30-day repeat rule: lowercase, single spaces."""
    import re as _re
    return _re.sub(r"\s+", " ", (niche or "").strip().lower())

def record_shown(channel_id, niche, shown_at=None):
    """Record that a channel was DISPLAYED for a niche (called when final
    results are produced). Upserts: bumps times_shown and refreshes the date."""
    from datetime import datetime as _dt
    shown_at = shown_at or _dt.now().strftime("%Y-%m-%d %H:%M:%S")
    n = normalize_niche(niche)
    with get_db() as c:
        c.execute("""INSERT INTO channel_niche_history(channel_id, niche, last_shown_at, times_shown)
                     VALUES(?,?,?,1) ON CONFLICT(channel_id, niche) DO UPDATE SET
                     last_shown_at=excluded.last_shown_at, times_shown=times_shown+1""",
                  (channel_id, n, shown_at))

def history_status(channel_id, niche):
    """Returns (days_since_last_shown or None, times_shown) for a channel+niche.
    None means the channel was never shown for this niche."""
    from datetime import datetime as _dt
    n = normalize_niche(niche)
    with get_db() as c:
        r = c.execute("SELECT last_shown_at, times_shown FROM channel_niche_history WHERE channel_id=? AND niche=?",
                      (channel_id, n)).fetchone()
    if not r:
        return None, 0
    try:
        last = _dt.strptime(r["last_shown_at"][:10], "%Y-%m-%d").date()
        days = (_dt.now().date() - last).days
    except Exception:
        days = 0
    return days, r["times_shown"]

def get_setting(key, default=None):
    with get_db() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

def set_setting(key, value):
    with get_db() as c:
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))

# ---- API config: stored server-side only; values never returned in full ----
def save_api_config(provider, config: dict, status="Not Connected"):
    with get_db() as c:
        c.execute("INSERT INTO api_configs(provider,config,status,updated_at) VALUES(?,?,?,datetime('now')) ON CONFLICT(provider) DO UPDATE SET config=excluded.config,status=excluded.status,updated_at=excluded.updated_at",
                  (provider, json.dumps(config), status))

def get_api_config(provider):
    with get_db() as c:
        r = c.execute("SELECT * FROM api_configs WHERE provider=?", (provider,)).fetchone()
        if not r: return None
        d = dict(r); d["config"] = json.loads(d["config"] or "{}")
        return d

def set_api_status(provider, status):
    with get_db() as c:
        c.execute("UPDATE api_configs SET status=?, updated_at=datetime('now') WHERE provider=?", (status, provider))

def delete_api_config(provider):
    with get_db() as c:
        c.execute("DELETE FROM api_configs WHERE provider=?", (provider,))

def masked_config(provider):
    """Return config with secret fields masked (e.g. ••••1234) for UI display."""
    cfg = get_api_config(provider)
    if not cfg: return {"status": "Not Configured", "config": {}}
    out = {}
    for k, v in cfg["config"].items():
        if any(s in k.lower() for s in ("key","secret","token")) and v:
            out[k] = "••••" + str(v)[-4:]
        else:
            out[k] = v
    return {"status": cfg["status"], "config": out}
