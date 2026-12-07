# CreatorGap AI — Testing Report

Tested: 2026-12-06, on Linux (Python 3.12, Flask 3.1.3) as a stand-in for the Windows runtime — the app is standard Python/Flask and `start.bat` was written for Windows; a Windows-machine run of start.bat itself was **not** performed and should be confirmed on first Windows use.

---

## UPDATE — 2026-12-07: v1.4.0 — Facebook "Connect with Access Token" + GitHub publishing pack

- **Version bump:** `APP_VERSION` 1.3.0 → **1.4.0** in `app.py` and the `version` default in `db.py`. Only other change in this build: the license-page test's version assertion (1.3.0 → 1.4.0). No app behaviour changed; `providers/facebook_engine.py` counts logic untouched.
- **Feature (delivered earlier the same day):** Integrations page offers both Facebook connection methods — OAuth "Continue with Facebook" (unchanged) and the new "Connect with Access Token" (user token + optional Page token, validated via Graph `GET /me` before storage, masked display, Test Connection / Disconnect / Reconnect, expiry detected live via Graph error 190). Token does NOT bypass Page Public Content Access approval.
- **Full suite: 158/158 tests passed** (`/tmp/cgvenv/bin/python -m unittest discover -s tests`, system Python lacks Flask/cryptography so the project venv is used). Live smoke (real server, `CREATORGAP_NO_BROWSER=1`): HTTP 200 on `/`, `/integrations`, `/license`, `/settings`, `/results`, `/history`, `/saved`, `/keywords`, `/verification-reports`, `/facebook/login`; no tracebacks.
- **Real Meta token test NOT run** — Graph calls mocked at the `http_util` boundary; a live check with a real Graph Explorer token is still needed by the user.
- **GitHub pack:** `~/workspace/CreatorGapAI-GitHub/` — source copy ready to push (student-safe exclusions), `.gitignore`, `creatorgap-manifest.json` template (real v1.4.0 + real SHA-256, download_url placeholder to replace with the real GitHub release URL), release ZIP `CreatorGapAI-1.4.0.zip`, `README.md`, and Roman-Urdu `GITHUB_SETUP_GUIDE.md`.

---

## FINAL UPDATE — 2026-12-06: Facebook Automatic Verification Engine (account-based, backend)

### What was built
- **New module `providers/facebook_engine.py`** — the Facebook Automatic Verification Engine. It hooks into the existing research pipeline at the existing **"Checking Facebook presence"** stage (stage list and progress UI unchanged apart from an added counts line). For every qualified channel it gathers the channel name, URL, latest video title, matched keywords and the session niche, then investigates via **official Meta Graph API only** (through the new Graph layer in `providers/facebook.py`): `GET /search?type=page` (entitled only with Meta-approved Page Public Content Access) and `GET /me/accounts` (pages the connected user manages). No AI models, no scraping, no invented endpoints.
- **Evidence rules:** FOUND requires an exact/near-exact page-name match (≥ 0.90) **plus** a corroborating signal (YouTube cross-link on the page, or page about/description matching the niche). A name match alone is inconclusive → UNABLE TO VERIFY. NOT FOUND only when a permitted lookup completed (HTTP 200, results examined) with no relevant page. Permission errors (Graph codes 10/200), expired tokens (190), rate limits (4/17/32/613, retried once), dropped connections and missing connection all → UNABLE TO VERIFY, never NOT FOUND.
- **Persistence/resume:** results are committed per channel into the existing verifications fields. A migration-safe `verifications.queue_state` column (pending/processing/done) tracks the queue; interrupted runs resume on app startup (only when a Facebook account is connected); already-verified channels are skipped (no duplicate API calls); manual verifications are never overwritten. Real DB counts (Total / Verified / Pending / Unable to Verify) are exposed as an additive `facebook_verification` field on the existing status JSON and shown on the progress page during the Facebook stage.
- **Connection lifecycle completed:** OAuth callback now stores the token expiry (`expires_in`); Test Connection calls `GET /me` and maps the real outcome to the brief's exact strings — **Facebook Not Connected / Facebook Connection Expired / Additional Permissions Required / Verification Service Unavailable / Connected**; Integrations shows the verification connection status and a **Reconnect Facebook** button. Tokens remain server-side only and masked; a test asserts the token string appears in no page, note or masked value.
- **Untouched, as required:** Research Results page and Verification Reports — same templates, layout, columns, filters, sorting, search and status names (a regression test asserts the existing column headers and that reports contain only NOT FOUND channels). Developer guide added: **META_SETUP.md** (Meta App creation, redirect URI, and the permissions/App Review approvals still required).

### Mocked tests — all ACTUALLY RUN ✅ (new file `tests/test_facebook_engine.py`, 25 tests)
OAuth login URL + state, successful callback (token/account/expiry stored), bad-state rejection, token never rendered (6 pages + masking helper), connection-status mapping (not connected / OK / 190-expired / stored-date expiry with zero network calls / code-10 permissions / dropped connection → unavailable), Test Connection route mapping to stored status "Expired", engine end-to-end with a mocked Graph API: FOUND via cross-link, FOUND via managed pages, NOT FOUND (empty search), NOT FOUND (only unrelated pages), permission error → UNABLE TO VERIFY (never NOT FOUND), no connection → UNABLE + "Facebook Not Connected" with zero API calls, name-only match → UNABLE (inconclusive), expired token → UNABLE + stored status Expired, duplicate prevention (2nd run makes no new search calls), rate-limit retry then FOUND, manual verification never overwritten, resume-after-restart from a crashed 'processing' row, status-endpoint FB counts, Results columns + Reports-only-NOT-FOUND regression.
- **Full suite: 80/80 tests passed** (`python -m unittest discover -s tests`) — the previous 55 plus these 25.
- `python -m py_compile` on all files: OK.
- **Live smoke test** (real server, `CREATORGAP_NO_BROWSER=1`): HTTP 200 on all 14 pages (`/`, `/research/new`, `/results`, `/verification-reports`, `/history`, `/saved`, `/keywords`, `/exports`, `/integrations`, `/settings`, 3 assistant pages, `/facebook/login`); unknown-session status returned JSON 404; no tracebacks in the server log.

### Real Meta API tests — NOT run ❌ (honest statement)
**Real Facebook verification has NOT been tested and is NOT claimed to work.** There is no authorized Meta app or Facebook account in this environment. Everything above is mock-verified at the exact HTTP boundary the production code uses. Real-world automatic verification additionally requires the Meta approvals listed in META_SETUP.md — most importantly **Page Public Content Access** for public Page search; without it, Meta returns permission errors and the engine will (correctly and by design) report UNABLE TO VERIFY for channels the connected user does not manage.

---

## UPDATE — 2026-12-06: Network Resilience Fix — "RemoteDisconnected / Remote end closed connection without response"

### Problem
On Windows the user hit `http.client.RemoteDisconnected` ("Remote end closed connection without response") — a remote server / proxy / antivirus dropping a connection mid-request. In places it could surface as a raw error or kill work.

### What changed
- **New shared helper `providers/http_util.py`**: one `requests.Session` with a urllib3 `Retry` adapter (total=3, backoff_factor=1, retries on HTTP 429/500/502/503/504), timeouts (connect 10s, read 30s default), browser-like User-Agent. Every connection-level failure — `requests.ConnectionError` (which wraps `RemoteDisconnected`), `Timeout`, raw `http.client.RemoteDisconnected`, `ConnectionResetError`, `ssl.SSLError` — is converted into `FriendlyNetworkError` with a clear user-safe message ("Connection to … was interrupted (the remote server closed the connection). Your work so far is saved — please check your internet connection and try again."). Tracebacks are logged server-side only.
- **YouTube (`providers/youtube.py`)**: all API calls go through the helper; a dropped connection becomes a friendly `YouTubeError`. Discovery is now partial-tolerant: if one search query or one channel-statistics batch dies after data was already gathered, discovery continues with partial results and reports the interruption via an `on_partial` callback instead of losing the whole run.
- **Trends (`providers/trends.py`)**: pytrends calls are explicitly wrapped for `RemoteDisconnected`/`ConnectionError`/timeout; any failure falls back to the honest "trend data unavailable" status with offline niche-expansion keywords. Keyword research always completes — never crashes, never fabricates trend data.
- **Facebook (`providers/facebook.py` + `app.py`)**: OAuth token exchange and `/me` profile fetch moved into the provider (`exchange_code_for_token`, `fetch_profile`, `check_token`) on top of the helper. A dropped connection during login shows a friendly message and records status **Connection Error**; a dropped profile fetch no longer fails an otherwise successful login.
- **AI assistants (`providers/ai_providers.py`)**: OpenAI/Anthropic/Gemini test + chat calls go through the helper. `test_key` returns a friendly `(False, message)` result on a dropped connection; chat raises `FriendlyNetworkError`, which the UI flashes as a friendly message while recording status **Connection Error** — never a 500 page. The user's message stays saved in the conversation.
- **Research background thread (`app.py`)**: each stage is tracked; any failure records `status` + failing `stage` + friendly `error` in the in-memory PROGRESS **and** on the session row (new migration-safe `sessions.error` column; status becomes `partial` when channels were already saved, else `error`). Channels are committed one-by-one during the save stage so partial results genuinely survive an interruption. For a network failure the progress page shows: "Connection to YouTube/Google was interrupted (the remote server closed the connection). Your research so far is saved — check your internet connection and press Retry." with **Retry** (re-runs the same session), **View Saved Results** and **Start New Research** buttons. The status endpoint also falls back to the persisted session state if the app was restarted mid-research.
- **Global error handling (`app.py` + new `templates/error.html`)**: a Flask error handler renders a friendly error page for unexpected exceptions (traceback logged server-side only) and a "Connection interrupted" page (HTTP 503) for `FriendlyNetworkError`. Normal HTTP errors (e.g. 404) are untouched.
- **`start.bat`**: pip is upgraded first with `--retries 5 --timeout 60` (non-fatal if that fails), then `pip install --retries 5 --timeout 60 -r requirements.txt`; on failure it now stops with a clear message — the download was interrupted, check internet/antivirus/firewall, run start.bat again (pip resumes from its cache) — instead of continuing with possibly-missing packages.
- Existing mock-YouTube test re-pointed to patch `providers.http_util.get` (the new HTTP layer); its assertions are unchanged.

### Tests — ACTUALLY RUN ✅
- `python -m py_compile` on all `.py` files: **OK**.
- Unit tests: **35 passed** (`python -m unittest discover -s tests`) — the previous 21, plus **14 new network-resilience tests** in `tests/test_network_resilience.py` that simulate the user's exact failure (a `requests.ConnectionError` caused by `http.client.RemoteDisconnected`, plus raw `RemoteDisconnected` and timeouts) via monkeypatching and assert:
  - `http_util` converts all of them to `FriendlyNetworkError` with a friendly message (no "RemoteDisconnected"/"Traceback" text in the user message);
  - YouTube `_get` raises a friendly `YouTubeError`, and `test_key` returns a friendly failure instead of raising;
  - AI `test_key` returns a friendly failure for all three providers, and AI `chat` raises `FriendlyNetworkError`;
  - trends research falls back to offline expansion with status `unavailable`, keywords present, all trend scores `None` (nothing fabricated);
  - Flask-level: the OpenAI **Test connection** button and the **AI chat send** flow, with the connection dropping, return HTTP 200 with the friendly "interrupted" message, no traceback, and the integration status recorded as **Connection Error**;
  - the research thread, with discovery raising a network `YouTubeError`, records a friendly error + failing stage in PROGRESS and on the session row (status `error`) without raising;
  - an unexpected exception renders the friendly error page (HTTP 500, "Something went wrong", no traceback/RuntimeError in the body).
- Live smoke test (server run in a venv with `CREATORGAP_NO_BROWSER=1`): HTTP **200** for Dashboard, New Research, Research Results, Verification Reports, Research History, Saved Channels, Keyword Manager, Export Center, API & Account Integration, Application Settings, ChatGPT, Claude, Gemini, and `/facebook/login`; a nonexistent URL still returns a normal **404**; no tracebacks in the server log during the smoke run.

### NOT tested (honestly) ❌
- A real dropped connection against the live YouTube/Google/Facebook/OpenAI servers — the failure was simulated by monkeypatching (as above), which exercises the exact exception types and handling paths, but no live network fault was induced.
- `start.bat` on a real Windows machine — still not run (Linux build environment); the new pip retry flags and messages are standard `pip`/batch behaviour.

---

## UPDATE — 2026-12-06: Country-Based Research (11 countries) + Facebook Direct Login

### What changed
- Country list replaced **everywhere** with exactly 11: Pakistan, India, United Arab Emirates (UAE), Saudi Arabia, Germany, France, Italy, United States (USA), United Kingdom (UK), Australia, New Zealand. New `providers/countries.py` is the single source (ISO code, YouTube regionCode, relevanceLanguage, local-language seed terms per country).
- Country is now a core engine input: pytrends geo = country ISO code; keyword expansion adds localized seeds; YouTube `search.list` receives `regionCode` + `relevanceLanguage` plus country-targeted/local-language queries; each channel's `snippet.country` is stored and classified as **Verified country / Likely target audience / Country relevance uncertain** (never invented), feeding the 20% country-relevance ranking weight (verified 1.0 > likely 0.7 > uncertain 0.15–0.4).
- Facebook: prominent **Continue with Facebook** button (Integrations, Research Results, channel detail, Verification Reports). New routes `/facebook/login`, `/facebook/callback`, `/facebook/disconnect` implement official Meta OAuth (v19.0, scope `public_profile,email`, CSRF state validated, token exchanged server-side, account name fetched from `/me`, token stored server-side only and masked in UI). **All user-facing App ID / App Secret / token input fields were removed.** Developer credentials are read only from `META_APP_ID`/`META_APP_SECRET` environment variables or the server-side `server_config.json`.
- Verification records gained `facebook_page_name`, `method`, `verified_date` columns (migration-safe ALTER TABLE, verified on the pre-existing database); Results, channel detail and Verification Reports now display channel name/URL, research country, status, page name/URL, method, date and notes; UNABLE TO VERIFY channels are flagged "Manual verification needed". Verification Reports still shows **only** NOT FOUND.
- DB migration also reset a stale stored default country ("United States", no longer supported) to "Pakistan".

### Tests — ACTUALLY RUN ✅
- `python -m py_compile` on all `.py` files: **OK**.
- Unit tests: **21 passed** (`python -m unittest discover -s tests`), including 9 new country tests: exactly-11 list, old countries absent, ISO codes for all 11, evidence classification (verified match = 1.0; API country differs → uncertain/low; strong regional signals → Likely 0.7; no evidence → uncertain; ranking order verified > likely > uncertain). Previous 12 tests (subscriber filter, format classification, ranking, mock-YouTube discovery) still pass — the mock discovery test now also exercises the country-evidence path with country "Pakistan".
- Live smoke test (server run with `CREATORGAP_NO_BROWSER=1`): HTTP **200** for Dashboard, New Research, Research Results, Verification Reports, API & Account Integration, Research History, Saved Channels, Keyword Manager, Export Center, Application Settings, and `/facebook/login`.
- Content assertions on rendered HTML: New Research and Settings contain **all 11** new country names and **none** of Canada/Spain/Netherlands/Sweden/Norway/Switzerland; Integrations contains "Continue with Facebook" and contains **no** `app_id`/`app_secret` input fields; Research Results contains the "Continue with Facebook" button.
- `/facebook/login` with **no** developer credentials: HTTP 200 with the honest "awaiting developer configuration" message, status shown as Not Connected, **no fake Connected status**, and text explaining the user never types credentials into the app.
- OAuth construction with dummy developer credentials (env vars): `/facebook/login` → **302** to `https://www.facebook.com/v19.0/dialog/oauth` with correct `client_id`, `redirect_uri=http://127.0.0.1:5000/facebook/callback`, `state`, and `scope=public_profile,email`. Callback with a **wrong state** was rejected and **no** Facebook config/token was stored (CSRF protection verified).
- End-to-end rendering test with a temporary test session/channel (created and deleted during the test): channel detail showed the country evidence classification, API country and research country; Verification Reports listed the NOT FOUND test channel with method + country; Research Results header showed the selected country and the evidence column.

### NOT tested (honestly) ❌
- A **real** Facebook login/token exchange — requires a real registered Meta App (developer credentials) and a real Facebook account; only the URL construction, state validation and no-credentials behaviour above were tested.
- Live YouTube discovery with a real API key against the new regionCode/relevanceLanguage parameters, and live pytrends fetches with the new geo codes — no credentials/network quota available in the test environment; the parameter passing is covered by code inspection and the mock-API test.
- `start.bat` on a real Windows machine — still not run (Linux build environment).

---

## Unit tests — ACTUALLY RUN ✅ (12 passed)
`python -m unittest discover -s tests` → **Ran 12 tests, OK**
- Subscriber filter: 1,000 and 50,000 qualify (inclusive); 999 and 50,001 excluded; hidden subscriber counts excluded.
- Content classification: ≥70% Shorts → Shorts; ≤30% → Long-form; between → Mixed; <3 classifiable videos → Needs Review; missing durations ignored.
- Ranking: full-data score = weighted result with incomplete flag off; missing metrics renormalised with incomplete flag on; all-missing → 0.0 + incomplete.

## Mock API tests — ACTUALLY RUN ✅
- `tests/test_mock_youtube.py`: mocked YouTube HTTP responses verify dedupe (3 candidates), strict filter (only the 5,000-sub channel qualified; 900-sub and hidden-sub channels excluded), and format classification (Long-form). This used **fake mocked responses by design** — it tests code logic, not real API data.

## Manual / smoke tests — ACTUALLY RUN ✅
- `python -m py_compile` on all `.py` files: OK.
- Server started; all 13 pages returned **HTTP 200**: Dashboard, New Research, Research Results, Verification Reports, Research History, Saved Channels, Keyword Manager, Export Center, ChatGPT, Claude, Gemini, API & Account Integration, Application Settings.
- Research flow: POST New Research → 302 to Keyword Review (session created, keywords generated, max-10, trend source honestly labelled, trend scores blank when no real data).
- Discovery without a YouTube key: progress API returned an honest error ("YouTube API key not configured…") — no fake results were produced.
- Exports: CSV and XLSX endpoints returned 200; DB backup download returned 200.
- Security check: after saving a test YouTube key, the Integrations page showed only the masked value (••••1234); the full key did **not** appear in page HTML.

## Real API tests — NOT RUN ❌ (no credentials provided)
The following were **not** tested with real credentials and are **not claimed as passed**:
- YouTube Data API v3 live discovery with a real key.
- OpenAI / Anthropic / Gemini live chat + connection tests.
- pytrends live Google Trends fetch.
- Meta OAuth live login / token exchange (requires a registered Meta app, and possibly App Review).

Each integration's configuration UI, test button, and honest status handling (Not Configured / Not Connected / Connected / Connection Error) are implemented; live verification requires the user's own keys.

## Installation tests
- Python venv creation + `pip install -r requirements.txt` (Flask, requests, openpyxl): verified working in a clean venv.
- `start.bat` on a real Windows machine: not run (build environment is Linux) — script includes Python detection, venv creation, dependency install, browser auto-open, and clear error messages.

---

## Update — Stage-transition crash fix + LIVE Results (2026-12-06, later)

### The stage-transition bug — ROOT CAUSE FOUND AND REPRODUCED ❌→✅
User report: during research, the moment "Applying subscriber filters" finished and
"Analyzing content formats" began, an error appeared and the research stopped.

Reproduction (mock YouTube data, `tests/test_live_and_hardening.py` + repro script):
driving `yt.discover()` through discovery → statistics → subscriber filter →
classification with realistic edge channels crashed with:

```
DISCOVER CRASHED: KeyError: 'statistics'
last stages seen: ['Discovering YouTube channels', 'Retrieving channel statistics',
                   'Applying subscriber filters', 'Analyzing content formats']
```

Cause: in `providers/youtube.py` the per-channel video analysis indexed
`v["statistics"]["viewCount"]` and `v["contentDetails"]["videoId"]` directly. The real
YouTube API **omits the `statistics` object entirely for some videos**, and playlist
entries for deleted/private videos can have **no `videoId`**. The resulting `KeyError`
is not a `YouTubeError`, so it escaped the per-channel `except YouTubeError` handler and
killed the entire research run at exactly that stage — matching the user's report.

Fix: all video/playlist parsing is now defensive (`.get()` chains, digit checks,
deleted entries skipped), and the per-channel handler catches any exception, logs it,
and continues with "Needs Review" for that channel instead of killing the run.
After the fix the same reproduction completes: UC_EDGE (video without statistics) →
Mixed, UC_NOVID (deleted entry) → Long-form, UC_EMPTY (0 videos) → Needs Review,
UC_TWO (2 videos) → Needs Review.

Also fixed while investigating: the `/research/<id>/status` endpoint could fall back
to in-memory state only; it now **always returns JSON** built primarily from the
persisted DB session row — including a per-stage state list, live counts
(discovered/qualified/displayed), friendly error or null, and session_id. An unknown
session returns a JSON `{"status": "unknown", ...}` with HTTP 404 — never an HTML page.
The progress-page JavaScript was rewritten defensively: non-JSON/transient responses
are retried silently with backoff and a raw status-code error is never shown; only a
real persisted session error shows the friendly error box with Retry. Backend stage
names and the frontend stage list now share one canonical `STAGES` list in `app.py`
(previously the two lists were maintained separately in Python and JS).

### LIVE Results in Research Results ✅
- The research pipeline now saves each qualified channel to the database **the moment
  it passes the subscriber filter and is classified** (new `on_qualified` callback in
  `yt.discover`), instead of only at the very end. Session stage and discovered/
  qualified counts are persisted to the DB as they change.
- Research Results shows an **"Active Research — LIVE"** panel (pulsing indicator,
  niche, country, current stage, live counts) whenever a session is running, polls the
  status endpoint + a new `/results/<id>/rows.json` endpoint every ~3 s, and inserts
  newly qualified channels into the table **without a page reload**. Only
  `qualified=1` channels are ever returned, so unqualified channels never appear as
  results. When the run finishes, the panel switches to a completed summary and
  polling stops. Opening plain `/results` now prefers the running session.
- Progress survives navigation and restarts: **Research History** and the **Dashboard**
  show a "Live Progress" link for running sessions (new view-only
  `/research/<id>/progress` route — it never starts a duplicate run), and the sidebar
  shows a pulsing **LIVE: <niche>** indicator while any research is running.

Evidence (deterministic mid-run test): with the last channel's video fetch blocked on
an event, the test polled the real endpoints and observed 3 qualified channels already
committed via `rows.json` while the session status was still `running`; after
releasing the block, the run completed with discovered=4, qualified=4 and correct
formats for all four edge channels. Status endpoint returned valid JSON with all
required fields at every polled moment.

---

## Update — DNS failure + API-key leak fix (2026-12-06, from the user's screenshot)

The user's screenshot showed the RAW exception on the progress page:
`HTTPSConnectionPool(host='www.googleapis.com'...): Max retries exceeded with url:
/youtube/v3/search?...&key=AIza... (Caused by NameResolutionError: Failed to resolve
'www.googleapis.com' ([Errno 11001] getaddrinfo failed))`.

Two distinct bugs:
1. **DNS failure class not handled.** His PC could not resolve Google's domain
   (Errno 11001). Note honestly: **this failure originates on the user's PC/network** —
   his machine could not resolve `www.googleapis.com`. The software cannot repair his
   DNS; what it now does is (a) detect DNS failures specifically
   (`socket.gaierror`, urllib3 `NameResolutionError`/`NewConnectionError`, and the
   textual markers), (b) retry them longer (extra app-level retries in
   `providers/http_util.py` on top of the urllib3 adapter's retries — roughly a
   20–30 s window — and one extra whole-search-phase retry in discovery with the
   honest stage label "Discovering YouTube channels — connection problem, retrying…"),
   (c) run a **pre-flight check** when research starts (`yt.preflight()` — no API key
   sent, no quota used) so a DNS failure is reported immediately with plain-words
   guidance ("check your Wi-Fi/internet, turn off any VPN, or restart your router,
   then press Retry Research") instead of burning through the stages, and (d) the
   YouTube "Test connection" button returns the same friendly DNS message.
2. **API key leaked into the UI (security bug).** Raw transport exceptions embed the
   full request URL — including `key=AIza...` — and one such string was rendered on
   the progress page. A central `http_util.sanitize()` now strips all URLs and
   redacts `key=`/`api_key`/`access_token`/`Bearer …` values and `AIza…`-shaped keys.
   It is applied in depth: inside the friendly-error conversion, in
   `app.friendly_error_message`, before any error is stored in PROGRESS /
   `sessions.error` or flashed (integrations test, AI chat, Facebook login), in
   `yt.test_key`, in AI provider errors (Gemini's `raise_for_status()` HTTPError —
   whose text embeds the `?key=` URL — was replaced with a sanitized
   `AIProviderError`), and even in server-side log lines.

Tests (in `tests/test_live_and_hardening.py::TestSanitizeAndDNS`): a simulated
requests exception whose message contains a fake `key=AIzaTESTSECRET1234567890` URL
asserts the converted/stored errors contain neither the key nor the googleapis URL;
a simulated NameResolutionError (Errno 11001) asserts the DNS-specific friendly
message, `kind="dns"`, and that the extra DNS retries actually happened.

README now has a Troubleshooting entry for DNS errors (check internet, disable VPN,
optionally set DNS to 8.8.8.8, check antivirus/firewall, then Retry).

---

## Full hardening pass (2026-12-06) — everything checked, fixed or verified

### Fixed ✅
1. **SQLite concurrency** — WAL mode + `busy_timeout=30000` on every connection
   (`db._connect()`), one connection per thread/caller. Verified live:
   `PRAGMA journal_mode` returns `wal` while the research thread writes and the
   user browses.
2. **Port 5000 already in use** — `app.py` probes the port first: if the app is
   already running it prints "CreatorGap AI is already running on this computer",
   opens the browser to it, and exits with code 0 — no traceback. Verified live by
   starting a second instance against a running server (friendly message, exit 0).
   An `OSError` from `app.run` is also caught with a friendly message.
3. **Double research start** — a `THREADS` registry guards `/research/<id>/run`:
   re-entering the run URL for a running session just shows its live progress;
   starting a *different* session while one runs redirects to the running session's
   progress page with an explanation. No duplicate threads, no corrupted counts.
   Covered by `test_double_start_guard`.
4. **Invalid/missing YouTube key mid-research** — unchanged behaviour, re-verified:
   friendly stage error, session marked error/partial, channels saved so far are
   preserved (live-save makes this strictly better than before).
5. **YouTube API edge cases** — channels with no videos, deleted/private videos,
   missing statistics/duration fields: all handled (see root-cause section).
   Non-English/RTL names and emoji: Jinja autoescaping renders them safely; the
   results table now truncates very long channel/video titles with CSS
   (`.truncate` + word-break) so layout cannot explode. Covered by the 200-channel
   Urdu/emoji seed test.
6. **Forms & validation** — New Research: empty niche rejected with a message,
   country must be one of the 11, invalid format/count fall back safely instead of
   a 500 (previously `int()` on a bad value crashed the POST). Keyword Manager:
   empty and duplicate manual keywords rejected. Settings: theme/format/count are
   validated against the allowed values before saving. All search boxes use
   parameterized SQL (verified by code audit — every query in `app.py`/`db.py`
   uses `?` placeholders). Covered by `test_form_validation`.
7. **Exports** — CSV is now written as **UTF-8-SIG (BOM)** so Excel opens
   Urdu/Arabic/emoji correctly; quoting handled by `csv.DictWriter`; 0-row exports
   still download; no secret columns exist in any dataset (asserted in tests:
   no `api_key` in export bytes).
8. **Session/data integrity** — deleting a session removes its channels,
   verifications and keywords (no orphans); **Saved Channels survive** session
   deletion by design (separate table keyed by YouTube channel id) — verified by
   `test_session_delete_cleans_orphans_saved_survive`. Backup download now uses
   SQLite's backup API (a raw file copy under WAL could miss recent commits);
   verified live download starts with `SQLite format 3` and works while a session
   is marked running.
9. **Flask secret key** — was regenerated on every start (invalidating sessions/
   flash/OAuth state on restart). Now persisted in `data/secret_key.txt` and
   reloaded; covered by `test_secret_key_is_stable_across_loads`.
10. **start.bat damaged venv** — if `venv` exists but `pip.exe` is missing (corrupt/
    partial venv), the script now deletes and recreates the venv instead of failing
    later. All paths in the .bat are relative after `cd /d "%~dp0"` or quoted, so a
    folder name with spaces (e.g. "CreatorGap AI" on the Desktop) works.
11. **Browser auto-open fallback** — the console now also prints
    "If your browser does not open by itself, type this address in your browser:
    http://127.0.0.1:5000", and a failed `webbrowser.open` prints the same guidance
    instead of a traceback.
12. **Silent excepts** — the one silent `except: pass` on a user-affecting path
    (unreadable `server_config.json` in `providers/facebook.py`) now logs a warning.
    Remaining broad excepts are in optional-dependency/config probes and all log.

### Checked and found OK (no change needed) ✅
- Trends unavailable → honest "unavailable" status + offline expansion (previous
  fix, re-verified by the existing test suite).
- AI assistants without keys → configuration screen, never a 500 (existing tests).
- Facebook verification statuses and manual workflow (unchanged this pass).
- Delete confirmations (`onsubmit confirm(...)`) present on History delete.
- Dark/light theme toggle persists via the settings table (existing behaviour).

### Test evidence for this pass (all ACTUALLY RUN) ✅
- `python -m py_compile` on all `.py` files: OK.
- **Full unit suite: 55 tests, all passed** (`python -m unittest discover -s tests`) —
  the previous 35 plus 20 new in `tests/test_live_and_hardening.py` (end-to-end mock
  research through all stages with edge channels, live mid-run commit, status-JSON
  contract, unknown-session JSON, DNS + sanitize, double-start guard, delete cleanup,
  unicode/BOM exports, backup, 200-channel large-DB rendering, form validation,
  secret-key stability, empty-database rendering of all 13 main pages).
- **Live smoke test** (real server, `CREATORGAP_NO_BROWSER=1`): HTTP 200 on
  `/`, `/research/new`, `/results`, `/verification-reports`, `/history`, `/saved`,
  `/keywords`, `/exports`, `/integrations`, `/settings`, `/assistant/openai`,
  `/assistant/anthropic`, `/assistant/gemini`, `/facebook/login`; unknown-session
  status returned JSON with HTTP 404; second instance on the busy port printed the
  friendly already-running message and exited 0.
- **Fresh-venv install** (exactly the commands start.bat runs, Python 3.12.3):
  `pip install --retries 5 --timeout 60 -r requirements.txt` succeeded —
  Flask 3.1.3, requests 2.34.2, openpyxl 3.1.5, pytrends 4.9.2 — and
  `import flask, requests, openpyxl` verified OK. The pytrends
  `python_version < "3.13"` marker is intact in requirements.txt.

### Still honestly NOT tested ❌
- `start.bat` on a real Windows machine (build environment is Linux) — the .bat
  changes are static-audited and use the same commands verified in the fresh venv.
- Real YouTube/Facebook/AI API calls with real credentials (none available here);
  all API behaviour above is mock-verified.
- A real DNS outage on the user's own PC — simulated with the exact exception
  types/chain from his screenshot (NameResolutionError, Errno 11001).

---

## Country-select + Facebook-login fixes (user-reported, this pass)

### Bug 1 — Country selection did not change
**Reproduction (BEFORE the fix, Flask test client against a throwaway DB):**
the Target Country control on `/research/new` was
`<input list="countries" name="country" required value="Pakistan">` — a
free-text box with a `<datalist>`, pre-filled with the settings default —
while Content Format was a proper `<select>`. The backend accepts only an
EXACT, case-sensitive full display name, so natural text-box entries were
rejected with a redirect back to the form (still showing the default) and
NO session was created:

| POST country | Result (before fix) |
|---|---|
| `Germany` (exact) | 302 → `/research/<id>/keywords`, session saved as Germany |
| `India` (exact) | 302 → `/research/<id>/keywords`, session saved as India |
| `United States` (no "(USA)") | 302 → `/research/new`, **no session** |
| `UAE` | 302 → `/research/new`, **no session** |
| `germany` (lowercase) | 302 → `/research/new`, **no session** |

That bounce-back is exactly the user's "the country does not change". The
backend itself was NOT ignoring the country — exact values saved and drove
discovery correctly; the free-text control was the bug.

**Fix:** native `<select name="country">` with exactly the 11 countries on
New Research, and the same replacement for Default Country on Settings
(it had the identical datalist pattern). The backend keeps using the
submitted country, validated against the 11-list: an invalid/missing value
gets a clear validation message — it is never silently replaced with the
default.

**Regression tests** (`tests/test_country_and_facebook_fixes.py`):
- Both pages render a native select whose option values equal the 11
  country list exactly; no `<datalist>` remains.
- POSTing Germany / India / Pakistan saves exactly that country on the
  session (3 subTests).
- POSTing `United States`, `UAE`, `germany`, `Atlantis`, empty → rejected,
  no session created, no substitution.
- Full chain with mocked YouTube (`_run_discovery` end-to-end): a Germany
  session completes with every search call carrying
  `regionCode=DE` + `relevanceLanguage=de` and `sessions.country="Germany"`;
  same for Pakistan with `PK` / `ur`.

### Bug 2 — "Continue with Facebook" did not open Facebook
**Cause (verified by reading the route):** with no developer Meta
credentials configured, `/facebook/login` rendered a plain status card
(heading + paragraph + a "Back to API & Account Integration" button) that
looked like the Integrations page — the user reasonably read it as being
bounced back. There are NO real Meta credentials in this project and none
were invented; without a registered Meta App, Facebook's OAuth dialog
cannot be opened by ANY app (Meta platform rule).

**Fix (honest UX, no fake connection):**
- `facebook_status.html` is now a dedicated, unmistakable page: large
  Facebook-blue "f" branding, heading "Facebook Login is not switched on
  yet", plain explanation that the developer must connect a Meta App
  (one-time setup, META_SETUP.md), the promise that the password is never
  entered inside CreatorGap AI, a Not Connected badge, and a clearly
  labelled **Open Facebook website** button
  (`https://www.facebook.com`, `target="_blank" rel="noopener"`) labelled
  as only opening Facebook's website — NOT connecting the account.
- Integrations → Facebook / Meta card now shows a persistent banner when
  unconfigured: "Status: Not Configured — developer setup required before
  Connect works" (new `.banner-warn` style).
- META_SETUP.md gained a "Why the button does not open Facebook yet"
  section with the symptom, the reason, and the one-time developer steps.
- Configured path RE-VERIFIED: a temporary `server_config.json` with dummy
  credentials made `GET /facebook/login` return 302 to
  `https://www.facebook.com/v19.0/dialog/oauth?...` with the dummy
  `client_id`, the exact `redirect_uri`, and a `state` value; a callback
  with a wrong state was rejected and stored nothing. The dummy config file
  was deleted after the test (verified absent).

### Test evidence for this pass (all ACTUALLY RUN)
- `python -m py_compile` on all `.py` files: OK.
- **Full unit suite: 89 tests, all passed** (`python -m unittest discover
  -s tests`) — the previous 80 plus 9 new in
  `tests/test_country_and_facebook_fixes.py`. (Note: the new module sorts
  first alphabetically, so it registers the shared `/__boom_test` route in
  its setUpClass, following the existing pattern of the other Flask test
  modules — without that, later modules' setUpClass route registration
  fails because Flask locks setup after the first request.)
- **Live smoke test** (real server, `CREATORGAP_NO_BROWSER=1`): HTTP 200 on
  `/`, `/research/new`, `/results`, `/verification-reports`, `/history`,
  `/saved`, `/keywords`, `/exports`, `/integrations`, `/settings`,
  `/assistant/openai`, `/assistant/anthropic`, `/assistant/gemini`,
  `/facebook/login`; `/research/new` serves `<select name="country"
  required>` and contains no `datalist`; `/facebook/login` serves the new
  dedicated page (heading + new-tab facebook.com link verified in the
  HTML); `/integrations` serves the Not Configured banner; `/settings`
  serves `<select name="default_country">`; no tracebacks in the server log.
- Research Results and Verification Reports templates were NOT modified
  (frozen), and `providers/facebook_engine.py` was NOT modified (the known
  verification-counts issue is pending the user's separate approval).

### Still honestly NOT tested
- Real Facebook OAuth against a live Meta App (no authorized Meta app or
  credentials exist here) — the configured flow is verified with dummy
  credentials up to the facebook.com redirect, which is as far as it can
  be tested without a real app.
- `start.bat` on a real Windows machine (build environment is Linux).

## License System + In-App Auto-Update (version 1.2.0) — 2026-12-07

### What was added
- **License system** (`providers/license.py`, `tools/make_license.py`, new
  sidebar page **SETTINGS → License**): offline Ed25519 license keys.
  Payload = name + plan + expiry (`YYYY-MM-DD` or `never`). Key format
  `base64url(payload).base64url(signature)`, shown grouped with spaces.
  Without a valid license, Dashboard/Results/History stay viewable, but
  New Research, AI Assistants and Exports show a friendly "License
  required" page (HTTP 403). The owner's permanent key is in the separate
  `LicenseAdmin/` pack (private key NEVER in the app ZIP).
- **Auto-update** (`providers/updater.py`, `updater.py`, `update.bat`,
  Settings → Software Updates): version 1.2.0. Manifest URL from
  `server_config.json` (`update_manifest_url`) or env `UPDATE_MANIFEST_URL`;
  "Check for Updates" button + silent once-a-day startup check; SHA-256
  verification before install; backup of the current install into
  `backups/`; install happens only after the app exits (update.bat +
  `updater.py --apply`); `data/`, `server_config.json`, `venv/` and
  `backups/` are never overwritten. If no manifest URL is configured the
  UI honestly says updates are not configured yet.
- A real bug found by the new tests and fixed during this pass: the license
  key grouping originally used `-` as separator, but base64url itself uses
  `-` as a data character, so ungrouping corrupted the key and every key
  failed verification. Grouping now uses spaces (not in the base64url
  alphabet) — verified by the round-trip tests below.

### Test evidence for this pass (all ACTUALLY RUN)
- `python -m py_compile` on all `.py` files (including `tools/make_license.py`
  and `updater.py`): OK.
- **Full unit suite: 112 tests, all passed** (`python -m unittest discover
  -s tests`) — the previous 89 plus 23 new in `tests/test_license_update.py`:
  license verify (valid, grouped, tampered payload, tampered signature,
  expired, wrong keypair, never-expiring owner key, garbage input), CLI
  keypair generation + round-trip through `tools/make_license.py`,
  enforcement (unlicensed research/exports/assistants = 403 "License
  required", viewing pages stay 200, invalid key rejected, valid key
  activates and unlocks research, deactivate re-locks), update version
  comparison (newer/equal/older), manifest handling (not-configured,
  newer, older), SHA-256 download verification, SHA-256 mismatch aborts,
  missing checksum aborts, simulated install preserving `data/` and
  `server_config.json` byte-for-byte, backup excluding preserved paths.
  Three older test modules (`test_country_and_facebook_fixes`,
  `test_live_and_hardening`, `test_network_resilience`) now activate a
  throwaway test license in their temp databases via the shared
  `tests/license_test_helper.py`, because the gate would otherwise lock
  the routes they exercise.
- **Fresh-venv install** (brand-new venv, `pip install --retries 5
  --timeout 60 -r requirements.txt`, including the new `cryptography`
  dependency): OK.
- **Live smoke test** (real server, `CREATORGAP_NO_BROWSER=1`):
  `/`, `/license`, `/settings`, `/results`, `/history`, `/integrations`,
  `/verification-reports`, `/saved`, `/keywords` all HTTP 200; gated
  routes `/research/new`, `/exports`, `/assistant/openai` correctly HTTP
  403 (the live test database has no license activated); License page
  shows "Activate a License Key" and version 1.2.0; Settings shows the
  "Software Updates" section and version 1.2.0; POST
  `/settings/update/check` with no manifest configured returns the honest
  "Automatic updates are not configured by the developer yet" message;
  no tracebacks in the server log.
- **ZIP verification**: `CreatorGapAI.zip` (117 KB → rebuilt, 51 files)
  integrity-tested with `unzip -t` (no errors); contains NO private key
  material, NO `server_config.json`, NO `.db`, NO `secret_key.txt`, NO
  `venv/`. The private key exists only in `~/workspace/LicenseAdmin/`.

### Still honestly NOT tested
- Real Facebook OAuth / real Meta API (unchanged — no authorized Meta app).
- `start.bat` / `update.bat` on a real Windows machine (build environment
  is Linux). The update flow's Python parts (download, checksum, staging,
  apply, preservation) are unit-tested; the Windows batch waiting/relaunch
  steps are standard commands verified by reading, not by execution.
- A real end-to-end update against a hosted manifest (no hosting was set
  up here) — the manifest/download/checksum code paths are tested with
  mocked HTTP responses.
- `providers/facebook_engine.py` was NOT touched (the known
  verification-counts issue is still pending the user's separate approval).

## Research-Quality Upgrade (version 1.3.0) — 2026-12-07

The user tested the real app and reported six concrete quality problems.
All six were fixed and verified with mocked tests (no real API data claimed).

### What changed, per problem
1. **Country filter too loose** — `providers/youtube.py`: when YouTube
   publishes `snippet.country` and it differs from the selected country, the
   channel is now EXCLUDED from qualified results (it still counts in the
   raw discovered total). Channels with no country metadata are kept only
   on genuine regional evidence and are labelled "Country relevance
   uncertain" (demoted 0.7x in ranking); their country is never invented.
   Local-language queries now lead the search (before the English queries).
   An honest country note was added to the Results page.
2. **Formulaic keywords** — `providers/trends.py` rebuilt: real sources
   first, in priority order — YouTube autocomplete suggestions
   (`suggestqueries.google.com`, country language), Google Trends related
   queries (pytrends, geo = country), one configured AI assistant
   (labelled "AI-suggested", only when a key exists), phrases mined from
   real top video titles (one YouTube search, 100 quota units). Template
   expansion is a last-resort filler only (max 3, labelled "Template
   fallback", never the majority); when NO live source is reachable at all,
   the full template list is the honest offline fallback (status
   "unavailable"). Near-duplicates collapse ("camping tips" vs "camping
   tip") and no pattern family exceeds 4 of the final 10. Every keyword
   keeps its source label on the Keyword Review page.
3. **Format filter ignored** — `providers/youtube.py`: Shorts research now
   requires a Shorts majority (shorts_ratio >= 0.5); Long-form excludes
   Shorts-heavy channels (>= 0.7); "Needs Review" channels are excluded
   whenever a specific format is chosen (Mixed keeps everything). New
   plain-words labels: Shorts Only / Mostly Shorts / More Shorts than Long
   / More Long than Shorts / Mostly Long-form / Long-form Only, shown with
   the Shorts percentage ("Shorts Only · 92% Shorts") in Results (same
   Format cell, no new column) and in channel detail.
4. **Same channels repeat** — new `channel_niche_history` table in
   `db.py`: every displayed channel is recorded per (channel, normalized
   niche). Shown within 30 days -> excluded from that niche's results;
   31–90 days -> eligible with a 0.9x freshness penalty; other niches
   unaffected. Results shows "X channels skipped — shown for this niche
   in the last 30 days" when any were skipped.
5. **Virality ranking** — new weights (documented in code and on Results):
   Niche 30% · Country 20% · Virality 20% · Recent 10% · Consistency 10% ·
   Engagement 10%. Virality = subs-per-video + avg views-per-video (+
   latest video views), log-normalised against the candidate pool. Channel
   detail shows "1,250 subs per video · 8,400 avg views/video".
6. **Keyword sources visible** — the Keyword Review page already had a
   Source column; it now shows the real source names (YouTube search
   suggestions / Google Trends / AI-suggested / YouTube video titles /
   Template fallback) instead of template-only labels.

### Test evidence for this pass (all ACTUALLY RUN)
- `py_compile` on all files: OK.
- **Full suite: 130/130 tests passed** (112 existing + 16 new in
  `tests/test_research_quality_v13.py` + 2 new ranking cases in
  `tests/test_core.py`): country-mismatch exclusion + uncertain labelling
  and demotion; keyword diversity with mocked suggestion/Trends/title/AI
  sources (non-template keywords, template capped and labelled),
  near-duplicate collapse, JSONP suggestion parsing, title-phrase mining,
  all-sources-down honest fallback; format enforcement (Shorts excludes a
  10%-Shorts channel and a Needs Review channel, includes a 92% channel
  labelled "Shorts Only"; Long-form excludes a 90%-Shorts channel);
  30-day rule (shown 10 days ago excluded, 40 days ago eligible with a
  lower score, different niche unaffected); virality (40k subs / 20 videos
  outranks 40k subs / 400 videos); end-to-end mocked research run through
  all stages with country exclusion + format enforcement + virality +
  history recording, and the Results page rendering the new labels/notes.
- Existing tests updated for the new behaviour (documented in the test
  files): `test_core.py` ranking cases now pass virality (6th argument);
  `test_license_update.py` expects version 1.3.0; `test_network_resilience.py`
  Trends-fallback tests now fail ALL live keyword sources (the v1.3.0
  engine tries several, so patching only pytrends is no longer enough).
  One real bug was caught by the suite during this pass: a local variable
  named `stats` in the video-parsing loop shadowed the `stats` parameter
  of `discover()` — renamed to `vstats`.
- **Live smoke test** (real server, `CREATORGAP_NO_BROWSER=1`): `/`,
  `/results`, `/settings`, `/license`, `/verification-reports`,
  `/history` all HTTP 200; `/research/new` HTTP 403 (correct — the live
  project database has no license activated, and the license gate locks
  New Research); version 1.3.0 shown on Settings and License pages; no
  tracebacks in the server log.
- **ZIP verification**: `CreatorGapAI.zip` (142 KB) integrity-tested with
  `unzip -t` (no errors); contains NO private key material, NO
  `server_config.json`, NO `.db`, NO `secret_key.txt`, NO `venv/`.

### Still honestly NOT tested
- Real YouTube API / real Trends / real AI calls (all mocked here) — the
  new keyword sources (suggestions endpoint, title mining) were verified
  against mocked HTTP responses, not live Google servers.
- Real Facebook OAuth / real Meta API (unchanged).
- `start.bat` / `update.bat` on a real Windows machine (Linux build env).
- `providers/facebook_engine.py` was NOT touched (the known
  verification-counts issue is still pending the user's separate approval),
  and Verification Reports were not changed. The Results table structure
  is unchanged — the format detail is shown inside the existing Format
  cell, and the new notes are text below the table.

### Honest limit (country)
YouTube does not publish a country for many channels. For those, the app
can only use observable content evidence (language, country terms,
country-targeted query match). Such channels are labelled "Country
relevance uncertain" and demoted in ranking — their country is never
invented, so a small number of uncertain channels may still appear in
results. The Results page now says this in plain words.

## License activation fix — paste robustness (2026-12-07)

User report: "the key is not being accepted" on Windows. The owner key
itself was verified valid all along (payload: name Sadiq (Owner), plan
Owner, exp never) — the failure was in the activation path's paste
handling, not the keypair.

### What actually failed before the fix (reproduced with the real key shape)
Feeding paste variants of a valid key to verify_key() before the fix:
- Non-breaking spaces (U+00A0, what Word/WhatsApp paste inserts): FAIL
- Tabs between groups: FAIL
- Zero-width space (U+200B) inserted: FAIL
- BOM (U+FEFF) prefix: FAIL
- CRLF-wrapped / trailing whitespace: passed even before the fix
- Partial copy (half the key, or missing the last 20 chars): FAIL with only
  the generic "Invalid license key" — no hint that the copy was incomplete.
The old ungroup_key() stripped only plain spaces, \n and \r.

### Fix
- providers/license.py: ungroup_key() now strips ALL whitespace plus
  U+00A0, U+200B/U+200C/U+200D, U+FEFF, U+00AD, U+2060, U+180E, U+2007,
  U+202F. verify_key() now returns specific errors: nothing pasted /
  wrong format (no dot) / incomplete copy (with the pasted character count
  vs ~183 expected) / unreadable key / signature mismatch (with a
  "copy the WHOLE key" hint) / expired (with the expiry date). Check order
  fixed so a half-copied key (whose dot sits past the cut) reports
  "incomplete", not "wrong format".
- templates/license.html: hint added ("about 180 characters… spaces, line
  breaks and tabs are fine") plus a live "Characters pasted" counter.
  Flash rendering was verified working (base.html renders flashes,
  .flash.error is styled) — no fix needed there.
- tools/make_license.py: prints the UNGROUPED key first on its own line
  under "COPY THIS WHOLE LINE:", grouped version below.
- LicenseAdmin/OWNER_LICENSE.txt: reformatted to the same layout; the key
  VALUE is unchanged (SHA-256 of the flat key matches before/after), and
  both the ungrouped and grouped lines in the new file verify.

### Tests
- Full suite: 143/143 passed (130 before + 13 new in
  tests/test_license_paste.py: NBSP, tabs, CRLF, wrapped lines, ZWSP, BOM,
  leading/trailing whitespace, mixed messy paste, partial-half, partial-20,
  no-dot, empty, NBSP activation + DB persistence across re-init).
- Existing license tests updated for the new specific error strings
  (tampered payload/signature, wrong keypair, expired, garbage, CLI output
  format) — same coverage, new wording.
- Live smoke (throwaway project copy, real owner key read from disk, never
  printed): fresh GET /license shows "Not activated" + hint + counter;
  truncated-key POST flashes the specific "looks incomplete" error and
  stays Not activated; NBSP-pasted grouped key POST activates (Active,
  "Sadiq (Owner)"); after a server restart GET /license still shows
  Active; /research/new returns 200 (unlocked). No key value appears in
  any test output or log.

## Update — "Connect with Access Token" option (2026-12-07)

User-approved: both Facebook connection methods are now present, so the
user can use whichever is easier — OAuth "Continue with Facebook" AND
pasting an access token. No change to status rules, evidence thresholds,
Results/Reports templates, or the facebook_engine counts logic (that
separate pending counts issue is untouched).

### What changed
- providers/facebook.py: new `connect_with_token(access_token,
  page_access_token=None)` — validates the token against Graph `/me`
  BEFORE anything is stored (190 → "Facebook Connection Expired", missing
  permission → "Additional Permissions Required", other failures →
  "Verification Service Unavailable"); a bad Page token rejects the whole
  connect so no half-connected state is saved. New `get_access_token()` —
  the single retrieval point for the token the engine/tests use (OAuth and
  token connections share the same stored row). New
  `connection_method_display()` ("Connected via Access Token" /
  "Connected via Facebook Login (OAuth)"). OAuth callback now stores
  `connection_method="oauth"`. OAUTH_NOTE updated (it used to say tokens
  are never typed into the app — the token path is now an explicit,
  user-approved alternative).
- providers/facebook_engine.py: the run cache now uses
  `fb.get_access_token()` (one line changed; no status/evidence logic touched).
- providers/http_util.py: sanitizer now also redacts bare Facebook tokens
  (`EAA…` shape) in addition to Google keys, `key=`/`token=` params and
  Bearer values.
- app.py: new POST route `/facebook/connect-token` (validates, flashes the
  result, re-queues/resumes pending verifications on success, exactly like
  the OAuth callback); integrations view passes `fb_method`; the
  not-connected test message now mentions both methods.
- templates/integrations.html: Facebook card now has BOTH methods — the
  OAuth button plus an "Or connect with an Access Token" section (password
  fields for the user token and optional Page token, a Show toggle, and
  help text: Graph API Explorer steps, token-is-like-a-password warning,
  expiry note, and the honest limit that a token does not bypass Page
  Public Content Access approval). The "Not Configured" banner now says
  the token option works right now even without developer configuration.
- templates/facebook_status.html: points at the token option as an
  alternative to waiting for developer setup.
- META_SETUP.md: new section 3b "Alternative: connect with an access
  token" (Explorer steps, expiry/revoke notes, the Page Public Content
  Access limit).
- Expiry handling for tokens: Graph `/me` does not report a pasted token's
  expiry, so none is stored — expiry is detected live (Graph error 190 →
  "Facebook Connection Expired") by Test Connection and the engine.

### Tests
- Full suite: **158/158 passed** (143 before + 15 new in
  tests/test_facebook_token.py), run 4 times in a row with the same result.
  New tests: token connect success (stored, method=token, account name,
  `get_access_token()`), valid Page token stored, expired/invalid/empty
  token rejected with nothing stored, bad Page token rejects everything
  (user token not saved), disconnect clears token and status, Test
  Connection with token (ok + expired), engine verifies FOUND with the
  pasted token (asserts the Graph calls carried that token), engine
  without a connection marks UNABLE TO VERIFY, token never rendered in
  full on the Integrations page (masked ••••last4 only), sanitizer
  redacts EAA tokens, form-route connect, OAuth login still shows the
  honest pending page without developer credentials.
- Two pre-existing full-suite failures surfaced while running the suite
  and were fixed in this pass (both verified failing with the new module
  removed, i.e. not caused by this feature): (1) the old banner test
  asserted the previous banner wording — updated to the new wording;
  (2) test_license_paste's activation test depended on whatever DB an
  earlier module left behind and failed against the project's empty
  data/creatorgap.db (no tables) — it now uses its own initialized temp
  DB, like its sibling class; (3) test_license_update's tampered-signature
  test was flaky (~1 run in 256: replacing the last two chars with "AA"
  is a no-op when they already are "AA") — it now guarantees a changed
  tail.
- Live smoke (real server, CREATORGAP_NO_BROWSER=1): `/`, `/integrations`,
  `/license`, `/settings`, `/results`, `/history`, `/saved`, `/keywords`,
  `/verification-reports`, `/facebook/login` all HTTP 200; `/exports`
  HTTP 403 (correct — license gate, no license activated in the live
  project DB). Integrations HTML contains "Continue with Facebook", the
  "Or connect with an Access Token" section, both token fields and the
  "Connect with Token" button. No tracebacks in the server log.
- Real Meta token test NOT run — no real credentials were used; all Graph
  calls were mocked at the http_util boundary. A real token from Graph API
  Explorer still needs a live check by the user.
