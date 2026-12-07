# CreatorGap AI — License Guide (for the owner, Sadiq)

## What the license system is

CreatorGap AI uses **offline license keys** so only people you give a key to
can use the main features. It works without any internet connection and
without a license server.

- **Students** get a key from you (one line of text). They paste it into the
  app: sidebar → **SETTINGS → License** → paste the key → **Activate**.
- Without a valid license, a student can still **view** the Dashboard,
  Research Results and Research History, but **New Research, AI Assistants
  and Exports are locked** with a friendly "License required" page.
- A key contains: the student's name, the plan, and an expiry date. It is
  signed with your private key, so nobody can forge or edit a key (changing
  even one letter makes it invalid).

## Your key files (KEEP SECRET)

| File | Where | What it is |
|---|---|---|
| `license_private_key.pem` | In your separate **LicenseAdmin** folder (NOT in the app ZIP) | The private key. **Never share it, never email it, never put it in the app or a ZIP you send to students.** Anyone with it can make unlimited keys. |
| `OWNER_LICENSE.txt` | Same LicenseAdmin folder | Your own permanent license key. Activate it once in your own copy (License page). It never expires. |
| `license_public_key.pem` | Same folder (backup copy) | The public key — this one is safe to keep anywhere; the same key is already embedded in the app. |

## How to make a key for a student

On your computer, open a command window in the CreatorGap AI folder and run:

```
python tools/make_license.py --private-key LicenseAdmin/license_private_key.pem --name "Ali Raza" --days 90
```

- `--name` — the student's name (shown on their License page).
- `--days 90` — the key works for 90 days. Use `--days 365` for one year.
- The command prints the key. Copy the whole key (including the spaces)
  and send it to the student, e.g. by WhatsApp or email.

For your own copy, use the permanent key (already made for you):

```
python tools/make_license.py --private-key LicenseAdmin/license_private_key.pem --name "Sadiq (Owner)" --never --plan Owner
```

## How a student activates

1. Student opens CreatorGap AI.
2. Sidebar → **SETTINGS → License**.
3. Pastes the key you sent → **Activate License**.
4. The page shows "Active", their name, plan and expiry date.

If the key is wrong or mistyped, the page says "Invalid license key".
If it is past its expiry date, it says "License expired" — make them a new
key with a fresh `--days` value.

## Revoking a key — HONEST LIMITS (please read)

- **Offline keys cannot be remotely revoked.** Once you give a student a
  key, it keeps working until its expiry date, even if you change your mind.
  The only way to stop old keys is to **rotate the keypair**: make a new
  keypair (see below) and release a new version of the app with the new
  public key — keys signed by the old private key then stop working.
  That is why student keys should have a short expiry (e.g. 90 days).
- **This is not bulletproof.** A determined person with the source code
  could remove the license check from their own copy. The system deters
  casual sharing; it does not stop a skilled person who has the code.
- For real remote control (revoke a single student instantly, see who is
  using the app), a **server-based license check** would be needed — that
  is a bigger feature for later, if you ever want it.

## Rotating keys (if a key leaks or you want a fresh start)

1. Make a new keypair:
   ```
   python tools/make_license.py --generate-keypair --out-dir LicenseAdmin-New
   ```
2. Replace the `LICENSE_PUBLIC_KEY` text in `providers/license.py` with the
   new public key from `LicenseAdmin-New/license_public_key.pem`.
3. Make new keys with the NEW private key and give them to your students.
4. Release the updated app (see UPDATE_GUIDE.md). Old keys stop working
   in the new version.
