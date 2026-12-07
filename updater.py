"""CreatorGap AI updater script — runs AFTER the Flask app has exited.

Invoked by update.bat as:  python updater.py --apply

It reads data/update_pending.json (written by the web UI when the user
pressed "Download & Install Update"), verifies the staged ZIP again, applies
it over the install (preserving data/, server_config.json, venv/, backups/),
cleans up, and writes a short log line to backups/update.log.

Run it only when the app is NOT running — applying over a running app can
leave half-replaced files. update.bat waits for port 5000 to go free first.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from providers import updater as upd


def _log(install_root, message):
    try:
        os.makedirs(os.path.join(install_root, "backups"), exist_ok=True)
        with open(os.path.join(install_root, "backups", "update.log"), "a", encoding="utf-8") as f:
            from datetime import datetime
            f.write(f"{datetime.now().isoformat()} {message}\n")
    except OSError:
        pass


def main():
    if len(sys.argv) < 2 or sys.argv[1] != "--apply":
        print("Usage: python updater.py --apply")
        print("This script is run automatically by update.bat after the app exits.")
        return 2
    install_root = os.path.dirname(os.path.abspath(__file__))
    pending, pending_path = upd.read_pending(install_root)
    if not pending:
        print("No update is waiting to be installed.")
        return 0
    staging_zip = pending.get("staging_zip", "")
    version = pending.get("version", "?")
    if not staging_zip or not os.path.exists(staging_zip):
        print("The staged update file is missing — nothing was changed.")
        _log(install_root, f"FAILED: staged update file missing for version {version}.")
        return 1
    try:
        upd.verify_zip(staging_zip)
        upd.apply_update(install_root, staging_zip)
    except Exception as e:
        print(f"Update failed: {e}")
        print("Your previous version is untouched — start CreatorGap AI again with start.bat.")
        _log(install_root, f"FAILED to apply version {version}: {e}")
        return 1
    try:
        os.remove(staging_zip)
    except OSError:
        pass
    try:
        os.remove(pending_path)
    except OSError:
        pass
    print(f"CreatorGap AI updated to version {version}.")
    _log(install_root, f"Updated to version {version}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
