"""In-app auto-update for CreatorGap AI.

How it works (see UPDATE_GUIDE.md for the owner-side publishing steps):
  1. The owner publishes a new release ZIP + a manifest JSON file at a URL
     he controls (e.g. GitHub Releases). The manifest is configured in
     server_config.json as "update_manifest_url" (or env UPDATE_MANIFEST_URL).
  2. The app checks the manifest (Settings -> "Check for Updates", plus a
     silent once-a-day check at startup). If a newer version exists, the
     user sees the version + changelog and can press "Download & Install".
  3. Install: the ZIP is downloaded to backups/, its SHA-256 is verified
     against the manifest (abort on mismatch — never install unverified
     bytes), a backup of the current install is written to backups/, and
     the swap happens AFTER the Flask process exits, performed by
     update.bat + updater.py --apply — so a half-updated install cannot
     happen: the staged ZIP is fully verified before anything is touched.
  4. Preserved on update (never overwritten): data/ (the SQLite database,
     settings, the activated license key), server_config.json (Meta App
     credentials + update manifest URL), venv/, backups/.

Security note: the manifest + ZIP come from a URL the OWNER configured.
Only set update_manifest_url to a URL you control. The SHA-256 check
protects against a corrupted download, not against a compromised host —
if the host is compromised, the attacker controls both files.
"""
import hashlib
import json
import logging
import os
import shutil
import tempfile
import zipfile
from datetime import datetime

from providers import http_util

log = logging.getLogger("creatorgap.updater")

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Paths that an update must NEVER overwrite (user data, credentials, venv).
PRESERVE = {"data", "venv", "backups", "server_config.json", "__pycache__", ".git"}


class UpdateError(Exception):
    """User-safe update failure (message is shown to the user as-is)."""


def read_server_config():
    path = os.path.join(PROJECT_ROOT, "server_config.json")
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        log.warning("server_config.json could not be read (%s: %s)", type(e).__name__, e)
        return {}


def get_manifest_url():
    return os.environ.get("UPDATE_MANIFEST_URL") or read_server_config().get("update_manifest_url") or None


def compare_versions(a, b):
    """Compare dotted versions: -1 if a<b, 0 if equal, 1 if a>b. Handles
    unequal lengths ('1.2' == '1.2.0') and non-numeric parts defensively."""
    def parts(v):
        out = []
        for p in str(v).split("."):
            try:
                out.append(int(p))
            except ValueError:
                out.append(0)
        return out
    pa, pb = parts(a), parts(b)
    n = max(len(pa), len(pb))
    pa += [0] * (n - len(pa))
    pb += [0] * (n - len(pb))
    return (pa > pb) - (pa < pb)


def check_for_updates(current_version):
    """Fetch the manifest and compare. Returns a dict with keys:
    configured, current, latest, update_available, changelog, download_url,
    sha256, error. Never raises — failures become a friendly 'error'."""
    url = get_manifest_url()
    if not url:
        return {"configured": False, "current": current_version, "latest": None,
                "update_available": False, "changelog": "", "download_url": None,
                "sha256": None, "error": "Automatic updates are not configured by the developer yet."}
    try:
        resp = http_util.request("GET", url, service="the update server", timeout=(10, 10))
    except Exception as e:
        return {"configured": True, "current": current_version, "latest": None,
                "update_available": False, "changelog": "", "download_url": None,
                "sha256": None, "error": http_util.sanitize(str(e))}
    if resp.status_code != 200:
        return {"configured": True, "current": current_version, "latest": None,
                "update_available": False, "changelog": "", "download_url": None,
                "sha256": None, "error": f"The update server answered with HTTP {resp.status_code}."}
    try:
        manifest = resp.json()
        latest = str(manifest["version"])
        download_url = str(manifest["download_url"])
        sha256 = str(manifest.get("sha256", "")).lower()
        changelog = str(manifest.get("changelog", ""))
    except (ValueError, KeyError, TypeError):
        return {"configured": True, "current": current_version, "latest": None,
                "update_available": False, "changelog": "", "download_url": None,
                "sha256": None, "error": "The update information from the server was not in the expected format."}
    return {"configured": True, "current": current_version, "latest": latest,
            "update_available": compare_versions(latest, current_version) > 0,
            "changelog": changelog, "download_url": download_url, "sha256": sha256,
            "error": None}


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def download_update(manifest, dest_dir=None):
    """Download the release ZIP and verify its SHA-256. Returns the path of
    the verified ZIP. Raises UpdateError (friendly) on any failure — the old
    version keeps running untouched."""
    url = manifest.get("download_url")
    expected = (manifest.get("sha256") or "").lower()
    if not url:
        raise UpdateError("The update information did not include a download link.")
    if not expected:
        raise UpdateError("The update information did not include a checksum, so it cannot be verified safely.")
    dest_dir = dest_dir or tempfile.mkdtemp(prefix="creatorgap_update_")
    os.makedirs(dest_dir, exist_ok=True)
    zip_path = os.path.join(dest_dir, "CreatorGapAI-update.zip")
    try:
        resp = http_util.request("GET", url, service="the update server",
                                 timeout=(10, 120), stream=True)
        if resp.status_code != 200:
            raise UpdateError(f"The update download failed (HTTP {resp.status_code}). Your current version is untouched.")
        with open(zip_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    f.write(chunk)
    except UpdateError:
        raise
    except Exception as e:
        raise UpdateError(http_util.sanitize(str(e)))
    actual = sha256_file(zip_path)
    if actual != expected:
        try:
            os.remove(zip_path)
        except OSError:
            pass
        raise UpdateError("The downloaded update did not match its checksum, so it was NOT installed. Your current version is untouched. Please try again later.")
    return zip_path


def _is_preserved(rel_path):
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p not in ("", ".")]
    return bool(parts) and parts[0] in PRESERVE


def backup_current(install_root, current_version):
    """Zip the current install (excluding preserved paths) into backups/.
    Returns the backup path."""
    backups_dir = os.path.join(install_root, "backups")
    os.makedirs(backups_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = os.path.join(backups_dir, f"creatorgap-backup-{current_version}-{stamp}.zip")
    with zipfile.ZipFile(backup_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(install_root):
            rel_dir = os.path.relpath(root, install_root)
            if rel_dir != "." and _is_preserved(rel_dir):
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if not _is_preserved(os.path.join(rel_dir, d) if rel_dir != "." else d)]
            for fn in files:
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, install_root)
                if _is_preserved(rel):
                    continue
                zf.write(full, rel)
    return backup_path


def verify_zip(zip_path):
    """Sanity-check a release ZIP before anything is touched. Raises
    UpdateError if it is damaged or does not look like CreatorGap AI."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            bad = zf.testzip()
            if bad is not None:
                raise UpdateError(f"The downloaded update package is damaged (bad file: {bad}). It was NOT installed.")
            names = zf.namelist()
            if not any(n.endswith("app.py") for n in names):
                raise UpdateError("The downloaded update package does not look like CreatorGap AI. It was NOT installed.")
    except zipfile.BadZipFile:
        raise UpdateError("The downloaded update package is not a valid ZIP file. It was NOT installed.")


def apply_update(install_root, staging_zip):
    """Apply a staged update ZIP over install_root (used by updater.py
    --apply, which runs AFTER the Flask process has exited). Extracts to a
    temp folder first, then copies files over, skipping preserved paths.
    Returns True. Raises on failure — the caller keeps the backup."""
    staging_dir = tempfile.mkdtemp(prefix="creatorgap_apply_")
    try:
        with zipfile.ZipFile(staging_zip) as zf:
            if zf.testzip() is not None:
                raise UpdateError("The staged update package is damaged.")
            zf.extractall(staging_dir)
        # The release ZIP is rooted at CreatorGapAI/ — find the app root.
        root = staging_dir
        entries = os.listdir(staging_dir)
        if len(entries) == 1 and os.path.isdir(os.path.join(staging_dir, entries[0])):
            root = os.path.join(staging_dir, entries[0])
        if not os.path.exists(os.path.join(root, "app.py")):
            raise UpdateError("The staged update package does not contain the app.")
        for item in os.listdir(root):
            if item in PRESERVE:
                continue
            src = os.path.join(root, item)
            dst = os.path.join(install_root, item)
            if os.path.isdir(src):
                if os.path.isdir(dst):
                    shutil.rmtree(dst)
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
        return True
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


def write_pending(install_root, staging_zip, new_version, sha256):
    pending_path = os.path.join(install_root, "data", "update_pending.json")
    os.makedirs(os.path.dirname(pending_path), exist_ok=True)
    with open(pending_path, "w", encoding="utf-8") as f:
        json.dump({"staging_zip": staging_zip, "version": new_version,
                   "sha256": sha256}, f)
    return pending_path


def read_pending(install_root):
    pending_path = os.path.join(install_root, "data", "update_pending.json")
    try:
        with open(pending_path, encoding="utf-8") as f:
            return json.load(f), pending_path
    except (FileNotFoundError, ValueError, OSError):
        return None, pending_path
