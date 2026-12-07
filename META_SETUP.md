# Meta Developer Setup — Automatic Facebook Verification

This document is for the **developer** who deploys CreatorGap AI. The end
user never sees any of this: they only use the **Continue with Facebook**
button and see the connection status. The user never types a Facebook
password, App ID, App Secret or access token into CreatorGap AI.

---

## 1. What the automatic engine does (and does not do)

After YouTube discovery finishes, the **Facebook Automatic Verification
Engine** (`providers/facebook_engine.py`) runs in the backend for every
qualified channel and saves a result into the same verification fields the
Research Results and Verification Reports pages already display.

It uses **only** official Meta Graph API endpoints, with the connected
user's own access token:

| Endpoint | What for | Permission reality |
|---|---|---|
| `GET /me` | Connected account + Test Connection | `public_profile` — basic |
| `GET /me/accounts` | Pages the connected user manages/admins | needs `pages_show_list` |
| `GET /search?type=page` | Public Page search by channel name | needs **Page Public Content Access** (Meta feature approval) |
| `GET /{page-id}` | Public fields of an identified Page | same access as the lookup that found it |

There is **no scraping, no CAPTCHA bypass, no AI-model searching** and no
invented endpoint. A page is marked **FOUND** only on strong evidence
(exact/near-exact name match **plus** a YouTube cross-link on the page or a
clear niche/description match). **NOT FOUND** is recorded only when a
permitted lookup actually completed and found nothing relevant. Everything
else is **UNABLE TO VERIFY** — a failed search is never called NOT FOUND.

## Why the button does not open Facebook yet

**Symptom:** the user clicks **Continue with Facebook** and no Facebook
sign-in page opens — instead they see a page explaining that Facebook Login
is not switched on, and it can feel like they were simply sent back to the
API & Account Integration page.

**Reason:** Facebook only accepts sign-ins from a **registered Meta App**.
Until a developer completes the one-time setup in this document (create the
Meta App in section 2, then configure its credentials on the backend in
section 3), there is no App ID for CreatorGap AI to send to Facebook, so
the OAuth dialog cannot be opened. This is a Meta platform rule, not a bug
in the button: the same click **does** redirect to the real
`facebook.com/dialog/oauth` page as soon as developer credentials exist
(this is covered by an automated test using dummy credentials).

**To make the button open the real Facebook login, the developer must:**

1. Create the Meta App and add the Facebook Login product (section 2),
   including the exact redirect URI
   `http://127.0.0.1:5000/facebook/callback`.
2. Configure `META_APP_ID` / `META_APP_SECRET` on the backend only —
   environment variables or `server_config.json` (section 3). The end user
   never types these anywhere.
3. Restart CreatorGap AI. The "Status: Not Configured — developer setup
   required" banner on the Integrations page disappears, and Continue with
   Facebook then opens facebook.com for the user to sign in.

Note: the setup page also offers an **Open Facebook website** button. That
button only opens <https://www.facebook.com> in a new tab (handy for
checking the account) — it does **not** connect Facebook to CreatorGap AI.
Only the OAuth flow above connects an account.

## 2. Create the Meta App

1. Go to <https://developers.facebook.com> → **My Apps** → **Create App**.
2. Choose a consumer/other app type (do **not** pick "None" if you plan to
   request advanced permissions later — a Business-type app may be needed
   for Page Public Content Access).
3. Add the **Facebook Login** product to the app.
4. In **Facebook Login → Settings**, add this exact **Valid OAuth Redirect
   URI**:
   `http://127.0.0.1:5000/facebook/callback`
   (Meta permits `http://` for localhost redirect URIs.)
5. Note the **App ID** and **App Secret** (Settings → Basic).

## 3. Configure the credentials on the backend (choose ONE)

**Option A — environment variables** (recommended):

```
META_APP_ID=your-app-id
META_APP_SECRET=your-app-secret
```

**Option B — server-side config file:** copy `server_config.json.example`
to `server_config.json` in the project root and fill in the two values.
Treat `server_config.json` as a secrets file: never share it, never send it
to the user, never commit it to a repository, and never include it in a ZIP
you distribute.

Then (re)start CreatorGap AI with `start.bat`. The user clicks
**Continue with Facebook**, signs in on facebook.com, and is redirected back
to CreatorGap AI. The token is stored **server-side only** (in the local
database), is shown only masked, and is never written to logs, notes,
exports or page source.

## 3b. Alternative: connect with an access token

If the OAuth button is not convenient (for example the backend Meta App
credentials are not configured yet), the user can connect with an access
token instead — both methods do the same job, use whichever is easier.

1. Go to <https://developers.facebook.com> → **Tools → Graph API Explorer**.
2. Select your Meta App (top right), then click **Generate Access Token**
   and sign in / allow the requested permissions. The token starts with
   `EAA…`.
3. For a **Page** token instead, select your Facebook Page in the Explorer
   (not your user account) — Page tokens last much longer.
4. In CreatorGap AI, go to **API & Account Integration → Facebook / Meta →
   "Or connect with an Access Token"**, paste the token (and the Page token
   if you have one), and click **Connect with Token**. The app checks the
   token against Graph `/me` before saving it, and shows the connected
   account name + "Connected via Access Token".

Notes — read before promising anything:

- A token is like a password: **never share it**, and revoke it anytime
  from Facebook Settings → Apps and Websites.
- A user token **expires** (a short-lived token in hours, a long-lived one
  in about 60 days). Graph `/me` does not report a pasted token's expiry,
  so the app shows no expiry date for token connections; when a token
  expires the status becomes **Facebook Connection Expired** and you
  generate a fresh token and paste it again (that is the "Reconnect").
- A token does **NOT** bypass Meta's permissions: full public Page search
  still needs **Page Public Content Access** approval (section 4). Without
  it, automatic verification will honestly return UNABLE TO VERIFY for most
  channels — the same as with OAuth.

## 4. Permissions and approvals — what is still required

Be realistic about Meta's rules. **Facebook Login alone does NOT grant
public Page search.** With only a basic app you should expect most
automatic verifications to end as **UNABLE TO VERIFY** — that is the honest,
designed behaviour, not a bug.

| Permission / approval | Needed for | How it is granted |
|---|---|---|
| `public_profile`, `email` | Login, `/me`, connected account display | Available by default (Standard Access) |
| `pages_show_list` | `GET /me/accounts` — pages the user manages | **Advanced Access requires Meta App Review** for users without a role in the app |
| **Page Public Content Access** (feature) | `GET /search?type=page` — searching public Pages the user does *not* manage | **Meta feature approval**: App Review with a detailed use case, screencast, and possibly **Business Verification** |
| `pages_read_engagement` | Reading content/engagement of Pages the user manages | Advanced Access via App Review |

App Review notes:

- People with a role in the app (Admin/Developer/Tester) can use
  permissions in Development Mode immediately — good for your own testing.
- For the app to work for other Facebook users, switch it to **Live** mode
  only after the required permissions/features above are approved.
- Meta may additionally require a **privacy policy URL**, data-deletion
  instructions and Business Verification for advanced access. Meta's
  requirements change over time — check the App Review console for the
  current list.
- Respect Meta rate limits: the engine already retries rate-limited calls
  once and then leaves the channel queued for a later automatic retry
  instead of forcing a wrong answer.

## 5. Connection statuses the user will see

| Situation | Displayed status |
|---|---|
| No account connected | **Facebook Not Connected** |
| Token rejected by Meta (Graph error 190) or past its expiry | **Facebook Connection Expired** |
| Meta refuses a lookup for missing permissions | **Additional Permissions Required** |
| Graph API unreachable / rate-limited | **Verification Service Unavailable** |
| Everything fine | **Connected** (+ the account name) |

**Test Connection** (API & Account Integration page) calls `GET /me` and
maps the real result to these strings. **Reconnect Facebook** simply runs
the OAuth flow again; **Disconnect** deletes the stored token from this
computer.

## 6. Honest testing statement

The engine, OAuth flow and status rules are covered by **mocked** tests
(see TESTING.md, "Facebook Automatic Verification Engine" section).
**Real Meta API verification has NOT been tested** — that requires an
authorized Meta app with the approvals in section 4 and a real Facebook
account. Do not tell users real-world automatic verification works until it
has been run end-to-end against such an app.
