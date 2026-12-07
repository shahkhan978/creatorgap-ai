# CreatorGap AI — by Sadiq

Complete AI-Powered Creator Research & Discovery Software. Discover small and growing YouTube channels (1,000–50,000 subscribers) in any niche, research keywords & trends, verify Facebook presence, and use ChatGPT / Claude / Gemini assistants — all from your own computer.

## Installation (Windows — simple)

1. Install **Python 3.10 or newer** from https://www.python.org/downloads/ — during setup, tick **"Add Python to PATH"**.
2. Extract the `CreatorGapAI.zip` file (right-click → Extract All).
3. Open the extracted `CreatorGapAI` folder.
4. **Double-click `start.bat`.**
5. Wait while it creates its environment and installs packages (first run only, needs internet).
6. Your browser opens automatically at **http://127.0.0.1:5000**. Keep the black window open while using the app; close it to stop.

No source code editing is ever needed. All settings and API keys are configured inside the app.

## License (for students)

CreatorGap AI needs a license key to use New Research, AI Assistants and
Exports (viewing Dashboard, Results and History always works). The owner
gives each student a key; the student pastes it in at sidebar →
**SETTINGS → License** → **Activate License**. Owner guide (making keys,
limits): `LICENSE_GUIDE.md`. The owner's own permanent key is in the
separate LicenseAdmin pack — activate it once in your own copy.

## Software updates (no re-download needed)

From version 1.2.0, the app can update itself: **Settings → Software
Updates → Check for Updates**, then **Download & Install Update**. The app
downloads the new version, verifies it, backs up the old one, closes,
installs and restarts by itself — your research, settings and license are
preserved. Owner publishing guide: `UPDATE_GUIDE.md`. Until the owner
configures an update manifest URL, the page honestly says updates are not
configured yet.

## What is new in version 1.3.0 (research quality)

- **Strict country rule:** a channel whose YouTube country differs from the
  selected country is excluded from results. Channels with no country
  metadata are labelled "Country relevance uncertain" — their country is
  never invented (YouTube does not publish a country for every channel).
- **Better keywords:** keywords now come from real sources first — YouTube
  search suggestions, Google Trends, a configured AI assistant
  ("AI-suggested"), and phrases mined from real top video titles. Template
  keywords are only a labelled last resort. Each keyword shows its source
  on the Keyword Review page.
- **Format is enforced:** pick Shorts and you only get Shorts-majority
  channels; pick Long-form and Shorts-heavy channels are excluded. Every
  channel shows a plain label like "Shorts Only · 92% Shorts".
- **No repeats for 30 days:** channels already shown for the same niche
  are not picked again for a month (other niches are unaffected).
- **Viral ranking:** ranking now rewards virality — more subscribers with
  fewer videos ranks higher. Weights: Niche 30% · Country 20% · Virality
  20% · Recent 10% · Consistency 10% · Engagement 10% (explained on the
  Results page).

## What is new in version 1.4.0 (Facebook access-token connect)

- **Two ways to connect Facebook:** the existing **Continue with Facebook**
  (OAuth) plus a new **Connect with Access Token** option on the
  Integrations page. Paste a User Access Token (and optionally a Page
  Access Token) from Meta's Graph API Explorer — the app validates it
  against the Graph API before storing it, shows the connected account
  name, and offers Test Connection / Disconnect / Reconnect. Tokens are
  stored server-side only and shown masked. An expired token is reported
  live as "Facebook Connection Expired".
- A token does **not** bypass Meta's Page Public Content Access approval —
  full public Page search still needs that approval.

## How to use

1. **API & Account Integration** (sidebar → Settings): add your API keys (below).
2. **New Research**: enter a niche, pick one of the 11 supported countries (see below), choose Shorts / Long-form / Mixed, and how many final channels (5/10/15/20).
3. **Keyword Review**: check the up-to-10 keywords, edit/remove/add, then click **Continue to YouTube Discovery**.
4. **Research Results**: see only qualified channels, ranked. Open a channel for details and Facebook verification.
5. **Facebook Verification**: use the provided search links, then record FOUND / NOT FOUND / UNABLE TO VERIFY. Channels confirmed NOT FOUND appear in **Verification Reports**.
6. Save channels, manage keywords, view history, and export CSV/Excel from the **Export Center**.

## API setup instructions

| Integration | Where to get it | Notes |
|---|---|---|
| YouTube Data API v3 | Google Cloud Console → create project → Enable "YouTube Data API v3" → Credentials → API key | Free quota is limited; the app avoids duplicate calls. Required for channel discovery. |
| Google Trends | Built-in | Uses pytrends (an **unofficial alternative**; the official Trends API is limited-access). If unavailable, the app honestly says so and never invents trend scores. |
| OpenAI (ChatGPT) | platform.openai.com → API keys | API billing is **separate** from a ChatGPT subscription. |
| Anthropic (Claude) | console.anthropic.com → API keys | API billing is **separate** from a Claude subscription. |
| Google Gemini | aistudio.google.com → API key | API billing is **separate** from a Gemini subscription. |
| Facebook / Meta | **Developer-configured only** — see "Facebook Login (developer setup)" below | There is **no** App ID / App Secret / token field in the app. The user only clicks **Continue with Facebook** and signs in on facebook.com. |

Keys are stored only on your computer, shown masked (••••1234), and never included in exports or reports.

## Supported target countries (exactly 11)

Pakistan · India · United Arab Emirates (UAE) · Saudi Arabia · Germany · France · Italy · United States (USA) · United Kingdom (UK) · Australia · New Zealand

The selected country is a **core part of the research engine**, not just a dropdown:

- **Keyword research** uses the country's ISO code as the Google Trends (pytrends) geo parameter and adds local-language seed keywords (Urdu/Hindi for Pakistan & India, Arabic for UAE & Saudi Arabia, German, French, Italian; English for USA/UK/Australia/New Zealand).
- **YouTube discovery** passes the country's `regionCode` and `relevanceLanguage` to the YouTube API and runs country-targeted search queries.
- **Country evidence per channel** is classified honestly from YouTube API metadata (`snippet.country`) and observable content signals — never invented:
  - **Verified country** — the channel's API country matches the selected country.
  - **Likely target audience** — no API country, but strong regional content evidence.
  - **Country relevance uncertain** — evidence insufficient, or the API country is a different country.
  This classification feeds the country-relevance part (20%) of the channel ranking: verified > likely > uncertain.

## Facebook Login (developer setup)

> **Full developer guide:** see **[META_SETUP.md](META_SETUP.md)** — creating the Meta App, the OAuth redirect URI, the permissions/App Review approvals still required, and why automatic verification honestly returns UNABLE TO VERIFY until Meta approves Page Public Content Access.

Facebook Login is built in, but the Meta App credentials belong to the **developer** and are configured on the backend — the end user never sees or types them, and never enters a Facebook password into CreatorGap AI (sign-in happens only on facebook.com via official OAuth).

**Automatic verification:** once a Facebook account is connected, the backend **Facebook Automatic Verification Engine** automatically checks every qualified channel after discovery (official Meta Graph API only — no manual searching, no AI models, no scraping) and saves FOUND / NOT FOUND / UNABLE TO VERIFY into the same Results and Verification Reports pages. Queued verifications resume automatically when the app restarts.

**Developer configuration — choose ONE:**

1. **Environment variables** (recommended): set `META_APP_ID` and `META_APP_SECRET` in the environment before starting the app.
2. **Server-side config file**: copy `server_config.json.example` to `server_config.json` in the project root and fill in `META_APP_ID` / `META_APP_SECRET`. Treat `server_config.json` like a secrets file — never share it, publish it, or commit it to any repository (add it to `.gitignore`, exactly as you would a `.env` file).

**Meta App settings required:**

- In your Meta App (developers.facebook.com) add the **Facebook Login** product.
- Add this exact Valid OAuth Redirect URI: `http://127.0.0.1:5000/facebook/callback`
- Requested permissions: `public_profile`, `email`.

**If the developer credentials are not configured**, clicking **Continue with Facebook** shows an honest message that Facebook Login is awaiting developer configuration — it does **not** fake a "Connected" status and does **not** ask the user for any credentials.

**Important caveats:**

- Facebook Login does **not** grant unrestricted Facebook Page search. Page search is limited by Meta permissions and may require **Meta App Review** for your use case; until Meta permits automated search, CreatorGap AI uses the browser-assisted verification workflow (structured Facebook/Google search links on each channel), which works without any Meta app.
- A failed, blocked or incomplete Facebook search is always recorded as **UNABLE TO VERIFY** — never NOT FOUND. Only a completed verification with no relevant page found becomes NOT FOUND, and only NOT FOUND channels appear in **Verification Reports**.

## Backup & restore

- **Backup:** Application Settings → *Download Database Backup*, or copy `data\creatorgap.db` while the app is closed.
- **Restore:** Close the app, replace `data\creatorgap.db` with your backup (same name), start again with `start.bat`.
- Updating the app: replace the program files but **keep your `data` folder** — your research, saved channels and settings are preserved.

## Troubleshooting

**"DNS lookup failed / your computer could not reach Google's servers" during research**
This means your computer could not find Google's internet address — it is a problem with your internet connection or DNS settings, not with the app or your API key. The app already retries several times automatically. If it still fails:
1. Check that your internet is working (open any website in your browser).
2. Turn off any VPN or proxy and try again.
3. Restart your router and wait a minute.
4. Optionally set your DNS to Google DNS: Windows Settings → Network → your connection → DNS server assignment → Manual → Preferred DNS `8.8.8.8`, Alternate DNS `8.8.4.4`.
5. Temporarily check that your antivirus/firewall is not blocking Python.
6. Then press **Retry Research** — your research settings and any saved results are kept.

**"Remote disconnected / connection interrupted"** — the remote server closed the connection mid-request (flaky internet). The app retries automatically; if it persists, follow the same steps above and press Retry.

**"CreatorGap AI is already running"** — you started the app twice. Just use the copy that opened in your browser; close the extra black window.

**Live results:** while a research is running, the **Research Results** page shows a red **LIVE** panel and new channels appear in the table automatically. You can leave the page and come back any time — **Research History → Live Progress** brings you back to the progress screen.

## Data honesty

CreatorGap AI never fabricates YouTube statistics, trend scores or search volumes; hidden subscriber counts are excluded, never estimated; a failed Facebook search is UNABLE TO VERIFY, never NOT FOUND.

## Project structure

```
app.py            Main Flask application (routes, incl. /facebook/login + /facebook/callback)
db.py             SQLite database layer (with safe migrations)
providers/        countries.py (11-country engine config) · trends.py · youtube.py · facebook.py · facebook_engine.py (automatic verification) · ai_providers.py
META_SETUP.md     Developer guide: Meta App, OAuth setup, permissions/App Review still required
templates/        HTML pages
static/           style.css · app.js · logo.svg (favicon + branding)
tests/            unit + mock API tests
start.bat         Windows launcher
requirements.txt  Python dependencies
server_config.json.example  Developer-only Meta credentials template (copy to server_config.json; keep private)
TESTING.md        Testing report
```
