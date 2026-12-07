"""Offline license system for CreatorGap AI (owner-controlled, for students).

Design — asymmetric Ed25519 keys:
  * The OWNER holds the private key (license_private_key.pem, kept OUTSIDE
    the app and OUTSIDE the distributed ZIP — see LICENSE_GUIDE.md). The
    owner signs license payloads with tools/make_license.py.
  * The app embeds ONLY the matching PUBLIC key below. Validation needs no
    network and no server: any copy of the app can verify a license key.
  * Key format (one copy-paste string, shown grouped for readability):
        base64url(payload_json) . base64url(ed25519_signature)
    Payload JSON: {"name": "Student Name", "plan": "Standard",
                   "exp": "2027-03-07" | "never", "iat": "2026-12-07"}

HONEST LIMITS (also spelled out in LICENSE_GUIDE.md — read it before
promising students anything):
  * Offline keys CANNOT be remotely revoked. Once a key is issued it works
    until its expiry date. Revocation only happens by rotating the keypair
    (new public key in a new app release) — old keys then stop working.
  * A determined person with the source code could remove the license check
    entirely. This deters casual sharing; it is not bulletproof DRM.
  * The license key is stored server-side in the local SQLite settings
    table and is never logged, never shown in full, and never exported.
"""
import base64
import binascii
import json
import logging
import re
from datetime import date, timedelta

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

import db

log = logging.getLogger("creatorgap.license")

# Public key ONLY. The matching private key is NOT in this app and must
# never be added to it (see LICENSE_GUIDE.md). Rotating keys = replace this
# constant in a new release; keys signed by the old private key stop working.
LICENSE_PUBLIC_KEY = """-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAZomPsiGmAidNrzy8ipagaSnZ8paINl859Xv3S8wxSAk=
-----END PUBLIC KEY-----"""


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text.encode("ascii") + b"=" * (-len(text) % 4))


def make_key(private_key_pem: bytes, name: str, days=None, plan: str = "Standard",
             never: bool = False) -> str:
    """Sign a license payload with the OWNER's private key (used by
    tools/make_license.py). ``days`` counts from today; ``never`` makes a
    permanent key (use only for the owner). Returns the ungrouped key."""
    if never:
        exp = "never"
    else:
        if days is None:
            days = 90
        exp = (date.today() + timedelta(days=int(days))).isoformat()
    payload = {"name": name.strip(), "plan": plan, "exp": exp,
               "iat": date.today().isoformat()}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    private = serialization.load_pem_private_key(private_key_pem, password=None)
    sig = private.sign(raw)
    return _b64e(raw) + "." + _b64e(sig)


def group_key(key: str) -> str:
    """Display form: groups of 4 characters separated by a SPACE (readability
    only — spaces are stripped again before verification). NOTE: the separator
    must NOT be '-' — base64url itself uses '-' as a data character, so
    stripping dashes would corrupt the key."""
    flat = key.replace(" ", "").strip()
    return " ".join(flat[i:i + 4] for i in range(0, len(flat), 4))


# Characters that real-world copy-paste inserts but a plain strip() misses:
# non-breaking space (Word/WhatsApp), zero-width space/joiner (web pages,
# chat apps), byte-order mark, soft hyphen. A key pasted from any of those
# sources used to fail verification with a generic error; they are all
# removed here, along with every kind of whitespace.
_INVISIBLE_CHARS = ["\u00a0", "\u200b", "\u200c", "\u200d", "\ufeff",
                    "\u00ad", "\u2060", "\u180e", "\u2007", "\u202f"]


def ungroup_key(key: str) -> str:
    """Remove every space, tab, newline and invisible paste artefact from a
    pasted key, so the result is the bare base64url.payload.signature
    string. Never raises."""
    if not key:
        return ""
    for ch in _INVISIBLE_CHARS:
        key = key.replace(ch, "")
    return re.sub(r"\s+", "", key)


def expected_key_length() -> int:
    """Approximate length of a complete ungrouped key. The signature part is
    always 86 base64url chars; the payload part is ~90-110 chars depending
    on the name length. Used only for the 'incomplete copy' diagnosis and
    the License page hint — never as a validity check by itself."""
    return 183


def verify_key(key: str, public_key_pem: str = None):
    """Verify a license key. Returns (payload_dict, None) on success, or
    (payload_or_None, error_string) on failure. Error strings are specific
    and user-facing (no internals leaked) so the user knows WHAT went wrong:
    nothing pasted, an incomplete copy, a wrong format, an unreadable key,
    a bad signature, or an expired license. A key that fails only because
    of paste artefacts (spaces, tabs, NBSP, zero-width chars, CRLF) is
    cleaned by ungroup_key() first and verifies normally."""
    flat = ungroup_key(key)
    if not flat:
        return None, ("No license key was pasted. Please paste the whole "
                      "key and try again.")
    # Order matters: the dot sits around character 100 of a real key, so a
    # half-copied key has no dot yet — that is an incomplete copy, not a
    # format problem. Only a full-length key without a dot is a format
    # error; a very short dot-less string is not a key at all.
    if "." not in flat:
        if 30 <= len(flat) < 120:
            return None, (f"This key looks incomplete — only {len(flat)} "
                          f"of about {expected_key_length()} characters. "
                          f"You probably copied only part of it. Please "
                          f"copy the WHOLE key (one long line) and paste "
                          f"it again.")
        return None, ("This key is not in the right format — a valid key "
                      "has one dot (.) in the middle. Please copy the whole "
                      "key and try again.")
    if len(flat) < 120:
        return None, (f"This key looks incomplete — only {len(flat)} of "
                      f"about {expected_key_length()} characters. You "
                      f"probably copied only part of it. Please copy the "
                      f"WHOLE key (one long line) and paste it again.")
    payload_b64, sig_b64 = flat.split(".", 1)
    try:
        raw = _b64d(payload_b64)
        sig = _b64d(sig_b64)
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None, ("Invalid license key — the key could not be read. "
                      "Please check you pasted the complete key, with "
                      "nothing missing.")
    if not isinstance(payload, dict) or "name" not in payload or "exp" not in payload:
        return None, ("Invalid license key — the key could not be read. "
                      "Please check you pasted the complete key, with "
                      "nothing missing.")
    try:
        public = serialization.load_pem_public_key(
            (public_key_pem or LICENSE_PUBLIC_KEY).encode("utf-8"))
        public.verify(sig, raw)
    except (InvalidSignature, ValueError):
        return None, ("Invalid license key — the signature does not match. "
                      "The key may be incomplete or mistyped: even one "
                      "missing character breaks it. Please copy the WHOLE "
                      "key and try again.")
    exp = payload["exp"]
    if exp != "never":
        try:
            exp_date = date.fromisoformat(exp)
        except ValueError:
            return None, ("Invalid license key — the key could not be read. "
                          "Please check you pasted the complete key, with "
                          "nothing missing.")
        if exp_date < date.today():
            return payload, (f"License expired on {exp}. Please ask the "
                             f"owner for a new key.")
    return payload, None


def _stored_key():
    try:
        return db.get_setting("license_key")
    except Exception:
        return None


def license_status():
    """Current license state from the locally stored key. Returns a dict:
    status in {'Active','Expired','Invalid','Not activated'}, plus name,
    plan, expires ('never' or a date string), days_remaining (int or None)."""
    key = _stored_key()
    if not key:
        return {"status": "Not activated", "name": None, "plan": None,
                "expires": None, "days_remaining": None}
    payload, error = verify_key(key)
    if error and error.startswith("License expired"):
        return {"status": "Expired", "name": payload.get("name") if payload else None,
                "plan": payload.get("plan") if payload else None,
                "expires": payload.get("exp") if payload else None,
                "days_remaining": 0}
    if error:
        return {"status": "Invalid", "name": None, "plan": None,
                "expires": None, "days_remaining": None}
    exp = payload["exp"]
    if exp == "never":
        days = None
    else:
        days = (date.fromisoformat(exp) - date.today()).days
    return {"status": "Active", "name": payload.get("name"),
            "plan": payload.get("plan", "Standard"), "expires": exp,
            "days_remaining": days}


def is_licensed() -> bool:
    try:
        return license_status()["status"] == "Active"
    except Exception:
        log.warning("License check failed; treating as unlicensed.", exc_info=True)
        return False


def activate(key: str):
    """Validate and store a license key. Returns (ok, message)."""
    payload, error = verify_key(key)
    if error:
        return False, error
    db.set_setting("license_key", ungroup_key(key))
    return True, f"License activated for {payload.get('name')}."


def deactivate():
    db.set_setting("license_key", "")
