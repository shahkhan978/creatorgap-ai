# CreatorGap AI — Auto-Update Guide (for the owner, Sadiq)

## What this is

From version **1.2.0**, CreatorGap AI can update itself inside the app —
students never need to download a ZIP again or reinstall anything.

How it works for the student:
1. They open **Settings → Software Updates** and press **Check for Updates**
   (the app also checks quietly once a day when it starts).
2. If a newer version exists, they see the version number and what's new.
3. They press **Download & Install Update**. The app downloads the new
   version, checks it is genuine (SHA-256 checksum), backs up the current
   version, closes, installs the update, and starts again by itself.
4. Their research, settings, saved channels, API keys and **license key**
   are preserved — an update never touches `data/` or `server_config.json`.

If anything fails (bad download, wrong checksum, damaged package), the old
version keeps running untouched and the user sees a friendly error.

## How YOU publish an update (owner only)

### Step 1 — Build the new release ZIP

1. Make your changes in the CreatorGap AI project folder.
2. Bump the version: change `APP_VERSION = "1.2.0"` in `app.py` to the new
   number (e.g. `"1.2.1"`), and the `("version", ...)` default in `db.py`
   to match.
3. Make a ZIP of the project folder (same as before — exclude `venv/`,
   `__pycache__`, `*.db`, `server_config.json` and any private keys).
   Name it e.g. `CreatorGapAI-1.2.1.zip`.

### Step 2 — Compute the SHA-256 checksum

On Windows (PowerShell):

```
Get-FileHash CreatorGapAI-1.2.1.zip -Algorithm SHA256
```

On Linux/Mac:

```
sha256sum CreatorGapAI-1.2.1.zip
```

### Step 3 — Write the manifest file

Create a file named `creatorgap-manifest.json` with this exact format:

```json
{
  "version": "1.2.1",
  "download_url": "https://example.com/downloads/CreatorGapAI-1.2.1.zip",
  "sha256": "<the hex checksum from Step 2>",
  "changelog": "Fixed ... / Added ...",
  "min_version": "1.0.0"
}
```

### Step 4 — Host the two files

Upload `CreatorGapAI-1.2.1.zip` and `creatorgap-manifest.json` somewhere
publicly reachable — for example a GitHub Release, or your own website
hosting. Copy the manifest's public URL.

### Step 5 — Point your own copy at the manifest

In **your own** `server_config.json` (the one in your CreatorGap AI folder,
next to `start.bat`), add:

```json
{
  "META_APP_ID": "...",
  "META_APP_SECRET": "...",
  "update_manifest_url": "https://example.com/downloads/creatorgap-manifest.json"
}
```

(Or set the environment variable `UPDATE_MANIFEST_URL` before starting the
app.) For student copies, ship a `server_config.json` that contains ONLY
the `update_manifest_url` (no Meta App secrets) — then every student's copy
checks your manifest automatically without ever seeing your secrets.

### Step 6 — Test before announcing

On a test copy, press **Check for Updates** — version 1.2.1 should appear.
Install it and confirm your data is still there. Only then tell students.

## Notes and limits

- The manifest URL is read from `server_config.json` (`update_manifest_url`)
  or the `UPDATE_MANIFEST_URL` environment variable. If neither is set, the
  Settings page honestly says "Automatic updates are not configured by the
  developer yet."
- The checksum protects against a **corrupted** download. It does not
  protect you if the hosting account itself is compromised — keep your
  hosting login safe, and only ever publish from your own computer.
- The updater cannot update `update.bat`/`updater.py` while they are
  running — that is handled by design: the new files are staged first and
  applied only after the app has fully exited.
- A backup of the previous version is written to `backups/` before every
  update, so a bad update can be undone by extracting the backup ZIP.
