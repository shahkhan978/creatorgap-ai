"""Facebook verification helpers + Meta OAuth (developer-configured).

Statuses: FOUND / NOT FOUND / UNABLE TO VERIFY. Default is UNABLE TO VERIFY.
A failed/incomplete search NEVER becomes NOT FOUND automatically.

Facebook Login: the DEVELOPER configures the Meta App credentials on the backend —
via environment variables META_APP_ID / META_APP_SECRET, or a server-side
server_config.json file in the project root ({"META_APP_ID": "...", "META_APP_SECRET": "..."}).
The user NEVER types a Facebook password, App ID, App Secret or access token into
CreatorGap AI. The user only signs in on facebook.com itself (official OAuth).

Network rule: the OAuth token exchange and /me profile fetch go through the
shared resilient HTTP helper (providers/http_util). A dropped connection
(RemoteDisconnected / ConnectionError) raises FriendlyNetworkError with a
user-safe message — it never crashes the login flow with a raw traceback."""
import os, json, logging, urllib.parse
from datetime import datetime

import db
from providers import http_util
from providers.http_util import FriendlyNetworkError

log = logging.getLogger("creatorgap.facebook")

STATUSES = ["FOUND", "NOT FOUND", "UNABLE TO VERIFY"]

OAUTH_VERSION = "v19.0"
REDIRECT_URI = "http://127.0.0.1:5000/facebook/callback"
OAUTH_SCOPE = "public_profile,email"
METHODS = ["Browser-assisted Facebook search (manual)", "Google site:facebook.com search (manual)",
           "Channel's own published links (manual)", "Meta Graph API (when permitted)"]

def search_links(channel_name, niche=""):
    q = urllib.parse.quote(channel_name)
    qn = urllib.parse.quote(f"{channel_name} {niche}".strip())
    return [
        {"label": "Facebook Pages search (channel name)", "url": f"https://www.facebook.com/search/pages/?q={q}"},
        {"label": "Facebook search (name + niche)", "url": f"https://www.facebook.com/search/top/?q={qn}"},
        {"label": "Google: site:facebook.com channel name", "url": f"https://www.google.com/search?q={urllib.parse.quote('site:facebook.com ' + channel_name)}"},
    ]

def developer_credentials():
    """Return (app_id, app_secret) from server-side developer configuration only.
    Sources, in order: environment variables, then server_config.json in the project
    root. Returns (None, None) when the developer has not configured a Meta app."""
    app_id = os.environ.get("META_APP_ID")
    app_secret = os.environ.get("META_APP_SECRET")
    if app_id and app_secret:
        return app_id, app_secret
    cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server_config.json")
    try:
        with open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
        app_id = app_id or cfg.get("META_APP_ID")
        app_secret = app_secret or cfg.get("META_APP_SECRET")
    except Exception as e:
        # A missing file is normal (credentials not configured yet); a file
        # that exists but cannot be parsed is a developer mistake worth logging.
        if os.path.exists(cfg_path):
            log.warning("server_config.json exists but could not be read (%s: %s) — Facebook Login stays unconfigured.", type(e).__name__, e)
    if app_id and app_secret:
        return app_id, app_secret
    return None, None

def developer_configured():
    app_id, app_secret = developer_credentials()
    return bool(app_id and app_secret)

def oauth_dialog_url(state):
    app_id, _ = developer_credentials()
    params = {"client_id": app_id, "redirect_uri": REDIRECT_URI, "state": state, "scope": OAUTH_SCOPE}
    return f"https://www.facebook.com/{OAUTH_VERSION}/dialog/oauth?" + urllib.parse.urlencode(params)

def exchange_code_for_token_full(code):
    """Exchange an OAuth authorization code for an access token.
    Returns (token, expires_in_seconds) — expires_in is None when Meta does not
    report it. Returns (None, None) if Meta rejected the exchange.
    Raises FriendlyNetworkError if the connection to Facebook is interrupted.
    The token is returned to the caller for server-side storage only; it is
    never logged here (the request parameters are not logged anywhere)."""
    app_id, app_secret = developer_credentials()
    r = http_util.get(f"https://graph.facebook.com/{OAUTH_VERSION}/oauth/access_token",
                      params={"client_id": app_id, "client_secret": app_secret,
                              "redirect_uri": REDIRECT_URI, "code": code},
                      service="Facebook (Meta)")
    if r.status_code != 200:
        log.warning("Facebook token exchange returned HTTP %s", r.status_code)
        return None, None
    data = r.json()
    return data.get("access_token"), data.get("expires_in")

def exchange_code_for_token(code):
    """Backwards-compatible wrapper: just the token string (or None)."""
    token, _expires = exchange_code_for_token_full(code)
    return token

def fetch_profile(token):
    """Fetch (account_name, account_id) for a token via /me.
    Returns ("", "") if Meta does not return a profile.
    Raises FriendlyNetworkError if the connection to Facebook is interrupted."""
    r = http_util.get(f"https://graph.facebook.com/{OAUTH_VERSION}/me",
                      params={"access_token": token, "fields": "id,name"},
                      service="Facebook (Meta)")
    if r.status_code != 200:
        return "", ""
    data = r.json()
    return data.get("name", ""), data.get("id", "")

def check_token(token):
    """Lightweight token check for the 'Test connection' button.
    Returns True/False. Raises FriendlyNetworkError on an interrupted connection."""
    r = http_util.get("https://graph.facebook.com/me", params={"access_token": token},
                      service="Facebook (Meta)")
    return r.status_code == 200

# ---------------------------------------------------------------------------
# Meta Graph API layer — used by the Facebook Automatic Verification Engine
# (providers/facebook_engine.py) and by the connection lifecycle in app.py.
#
# Only endpoints a standard Facebook Login app can actually call are used:
#   GET /me                 — the connected account itself (public_profile)
#   GET /me/accounts        — Pages the connected user manages/admins
#                             (requires pages_show_list; without it Meta
#                             returns a permission error, which we classify)
#   GET /search?type=page   — public Page search. This is ONLY available when
#                             Meta has approved Page Public Content Access for
#                             the app; without that approval Meta returns a
#                             permission error, which we classify — we never
#                             pretend the search succeeded.
#   GET /{page-id}          — public fields of a Page already identified.
#
# Every call goes through providers/http_util (retries, sanitized errors).
# The access token is passed as a request parameter only — it is never put
# into a URL string that gets logged, never stored in notes, never rendered.
# ---------------------------------------------------------------------------

GRAPH_BASE = f"https://graph.facebook.com/{OAUTH_VERSION}"
PAGE_FIELDS = "id,name,link,about,description,website,category"

# The user's exact connection display strings (brief section 9).
DISPLAY_CONNECTED = "Connected"
DISPLAY_NOT_CONNECTED = "Facebook Not Connected"
DISPLAY_EXPIRED = "Facebook Connection Expired"
DISPLAY_PERMISSIONS = "Additional Permissions Required"
DISPLAY_UNAVAILABLE = "Verification Service Unavailable"

class GraphResult:
    """Outcome of one Graph API call. ``kind`` is None on success, otherwise
    one of: 'expired' (OAuth code 190), 'permission' (codes 10/200/294 or a
    permissions message), 'rate_limit' (codes 4/17/32/613), 'unavailable'
    (any other API-side failure). HTTP error statuses are data here, never
    exceptions — the engine decides what they mean for a verification."""

    def __init__(self, ok, data=None, kind=None, http_status=None, message=""):
        self.ok = ok
        self.data = data or {}
        self.kind = kind
        self.http_status = http_status
        self.message = message

    def __repr__(self):
        return f"<GraphResult ok={self.ok} kind={self.kind} http={self.http_status}>"

def _classify_graph_error(err):
    err = err or {}
    code = err.get("code")
    msg = str(err.get("message") or "").lower()
    if code == 190:  # OAuthException: access token expired / invalidated
        return "expired"
    if code in (4, 17, 32, 613):  # rate limiting / too many calls
        return "rate_limit"
    if code in (10, 200, 294) or "permission" in msg or "pages public content access" in msg \
            or "page public content access" in msg:
        return "permission"
    return "unavailable"

def graph_get(path, token, params=None):
    """GET a Graph API path with the user's access token.
    Returns a GraphResult. Raises FriendlyNetworkError only when the
    connection itself was interrupted (http_util already retried it)."""
    p = dict(params or {})
    p["access_token"] = token
    r = http_util.get(f"{GRAPH_BASE}/{path.lstrip('/')}", params=p, service="Facebook (Meta)")
    try:
        data = r.json()
    except Exception:
        data = {}
    if r.status_code == 200 and "error" not in data:
        return GraphResult(True, data=data, http_status=200)
    err = (data or {}).get("error") or {}
    kind = _classify_graph_error(err)
    # Meta's error message never contains our token; sanitize anyway.
    log.warning("Graph API %s failed: HTTP %s, kind=%s, code=%s",
                path, r.status_code, kind, err.get("code"))
    return GraphResult(False, data=data, kind=kind, http_status=r.status_code,
                       message=http_util.sanitize(err.get("message") or ""))

def get_stored_connection():
    """The stored Facebook connection (server-side only). The token is part
    of this dict for backend use — callers must never render it."""
    cfg = db.get_api_config("facebook") or {}
    conf = cfg.get("config", {}) if isinstance(cfg.get("config"), dict) else {}
    token = conf.get("access_token")
    return {"connected": bool(token), "token": token,
            "account_name": conf.get("account_name", ""), "account_id": conf.get("account_id", ""),
            "page_access_token": conf.get("page_access_token", ""),
            "page_account_name": conf.get("page_account_name", ""),
            "connection_method": conf.get("connection_method", "oauth"),
            "expires_at": conf.get("expires_at"), "status": cfg.get("status", "Not Configured")}

def get_access_token():
    """The single retrieval point for the token the verification engine and
    connection tests use. OAuth and access-token connections are stored in
    the same server-side row, so whichever method the user connected with,
    this returns that connection's token (or None when not connected)."""
    return get_stored_connection()["token"]

def connection_method_display():
    """Plain-words description of HOW the account is connected (or the
    not-connected string). Rendered on the Integrations page only."""
    conn = get_stored_connection()
    if not conn["connected"]:
        return DISPLAY_NOT_CONNECTED
    if conn["connection_method"] == "token":
        return "Connected via Access Token"
    return "Connected via Facebook Login (OAuth)"

def connect_with_token(access_token, page_access_token=None):
    """Connect with a user-supplied Facebook access token (the alternative
    to OAuth the user asked for — e.g. a token from Meta's Graph API
    Explorer). Validates the token server-side with GET /me before anything
    is stored, so a wrong/expired token is never saved as "connected".
    Returns (ok, message). The token is stored server-side only, masked
    everywhere, and never logged. A Page token is optional; when given it is
    validated the same way (GET /me with the page token returns the Page)
    and stored alongside, but the engine verifies with the user token.
    Expiry: Graph /me does not report a token's expiry, so none is stored —
    a token that later turns out expired is reported as 'Facebook Connection
    Expired' by test_connection() / the engine (Graph error 190)."""
    token = (access_token or "").strip()
    if not token:
        return False, "Please paste an access token first."
    page_token = (page_access_token or "").strip()
    try:
        res = graph_get("me", token, {"fields": "id,name"})
    except FriendlyNetworkError:
        return False, DISPLAY_UNAVAILABLE + " — Facebook could not be reached. Check your internet connection and try again."
    if not res.ok:
        if res.kind == "expired":
            return False, DISPLAY_EXPIRED + " — this token is expired or invalid. Generate a fresh token and try again."
        if res.kind == "permission":
            return False, DISPLAY_PERMISSIONS + " — this token does not carry the permissions needed. Generate it with the public_profile permission."
        return False, DISPLAY_UNAVAILABLE + " — Facebook did not accept this token. Check the token and try again."
    account_name = res.data.get("name", "")
    account_id = res.data.get("id", "")
    page_name = ""
    if page_token:
        try:
            page_res = graph_get("me", page_token, {"fields": "id,name"})
        except FriendlyNetworkError:
            return False, DISPLAY_UNAVAILABLE + " — Facebook could not be reached while checking the Page token. Check your internet connection and try again."
        if not page_res.ok:
            return False, "The Page access token was not accepted by Facebook (" + (
                DISPLAY_EXPIRED if page_res.kind == "expired" else DISPLAY_PERMISSIONS
                if page_res.kind == "permission" else DISPLAY_UNAVAILABLE) + \
                "). Check the Page token — your user token was not saved."
        page_name = page_res.data.get("name", "")
    cfg = {"access_token": token, "account_name": account_name,
           "account_id": account_id, "connection_method": "token",
           "connected_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    if page_token:
        cfg["page_access_token"] = page_token
        cfg["page_account_name"] = page_name
    # No expiry is known for a pasted token (Graph /me does not report one):
    # expires_at stays absent, and expiry is detected live (error 190).
    db.save_api_config("facebook", cfg, status="Connected")
    return True, ("Facebook connected via Access Token" +
                  (f" as {account_name}" if account_name else "") +
                  (f" (Page: {page_name})" if page_name else "") + ".")

def _expiry_passed(conn):
    exp = conn.get("expires_at")
    if not exp:
        return False
    return str(exp) <= datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def connection_display():
    """Connection status for display, WITHOUT any network call: one of the
    brief's exact strings, or 'Connected' when a token is stored and its
    known expiry has not passed."""
    conn = get_stored_connection()
    if not conn["connected"]:
        return DISPLAY_NOT_CONNECTED
    if _expiry_passed(conn):
        return DISPLAY_EXPIRED
    return DISPLAY_CONNECTED

def test_connection():
    """Test the stored connection by calling GET /me.
    Returns (display_string, ok) using the brief's exact display strings."""
    conn = get_stored_connection()
    if not conn["connected"]:
        return DISPLAY_NOT_CONNECTED, False
    if _expiry_passed(conn):
        return DISPLAY_EXPIRED, False
    try:
        res = graph_get("me", conn["token"], {"fields": "id,name"})
    except FriendlyNetworkError:
        return DISPLAY_UNAVAILABLE, False
    if res.ok:
        return DISPLAY_CONNECTED, True
    if res.kind == "expired":
        return DISPLAY_EXPIRED, False
    if res.kind == "permission":
        return DISPLAY_PERMISSIONS, False
    return DISPLAY_UNAVAILABLE, False

def search_pages(token, query):
    """Public Page search (GET /search?type=page). Only entitled when Meta
    has approved Page Public Content Access for the app; otherwise this
    returns a GraphResult with kind='permission' — never a fake success."""
    return graph_get("search", token, {"type": "page", "q": query,
                                       "fields": PAGE_FIELDS, "limit": 10})

def list_managed_pages(token):
    """Pages the connected user manages/admins (GET /me/accounts)."""
    return graph_get("me/accounts", token, {"fields": PAGE_FIELDS, "limit": 100})

def fetch_page(token, page_id):
    """Public fields of one already-identified Page (GET /{page-id})."""
    return graph_get(str(page_id), token, {"fields": PAGE_FIELDS})

OAUTH_NOTE = ("Facebook Login uses official Meta OAuth - you sign in only on facebook.com; "
              "CreatorGap AI never sees or stores your Facebook password. The Meta App credentials are "
              "configured by the developer on the backend. As an alternative, you can also connect "
              "with an access token (from Meta's Graph API Explorer) in the 'Connect with an Access "
              "Token' section below — a token is like a password: never share it, and you can revoke "
              "it anytime from Facebook Settings → Apps and Websites. Facebook Login (either way) does "
              "NOT grant unrestricted Facebook Page search. Page search is limited by Meta permissions "
              "and may require Meta App Review. Until automated search is permitted for your "
              "use case, use the browser-assisted verification workflow with the structured "
              "search links provided on each channel.")
