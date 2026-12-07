"""License key paste-robustness tests.

Real-world failure (user report, 2026-12-07): the owner key is valid, but
activation failed when the key was pasted from a chat app / Word / a wrapped
file line. Reproduction showed the old ungroup_key() only stripped plain
spaces, \n and \r — so non-breaking spaces (U+00A0), tabs, zero-width
spaces (U+200B) and BOM (U+FEFF) all broke verification, and partial copies
failed with one generic "Invalid license key".

These tests use an ephemeral test keypair (never the production keypair)
and assert on payload fields / error wording only — no real key is ever
printed or logged.
Run: python -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

import db
from providers import license as lic


def _test_keypair():
    priv = ed25519.Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption())
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return priv_pem, pub_pem.decode("utf-8")


class TestPasteVariants(unittest.TestCase):
    def setUp(self):
        self._orig_key = lic.LICENSE_PUBLIC_KEY
        self.priv_pem, pub = _test_keypair()
        lic.LICENSE_PUBLIC_KEY = pub
        self.key = lic.make_key(self.priv_pem, "Paste Student", days=90)
        self.flat = lic.ungroup_key(self.key)
        # Activation writes to the settings table, so this class needs its
        # own initialized DB — relying on whatever DB_PATH an earlier test
        # module left behind made this test fail whenever the real project
        # DB file was empty (no tables).
        self.tmpdir = tempfile.mkdtemp()
        self._orig_db = db.DB_PATH
        db.DB_PATH = os.path.join(self.tmpdir, "paste.db")
        db.init_db()

    def tearDown(self):
        lic.LICENSE_PUBLIC_KEY = self._orig_key
        db.DB_PATH = self._orig_db

    def _assert_ok(self, pasted):
        payload, error = lic.verify_key(pasted)
        self.assertIsNone(error, pasted)
        self.assertEqual(payload["name"], "Paste Student")

    def test_plain_and_grouped(self):
        self._assert_ok(self.flat)
        self._assert_ok(lic.group_key(self.flat))

    def test_non_breaking_spaces(self):
        # Word / WhatsApp paste: separators become U+00A0.
        self._assert_ok(lic.group_key(self.flat).replace(" ", "\u00a0"))
        self._assert_ok(self.flat.replace(" ", "\u00a0"))

    def test_tabs(self):
        pasted = "\t".join(self.flat[i:i + 20] for i in range(0, len(self.flat), 20))
        self._assert_ok(pasted)

    def test_crlf_and_wrapped_lines(self):
        pasted = "\r\n".join(self.flat[i:i + 40] for i in range(0, len(self.flat), 40))
        self._assert_ok(pasted)
        pasted = "\n".join(self.flat[i:i + 30] for i in range(0, len(self.flat), 30))
        self._assert_ok(pasted)

    def test_zero_width_space_and_bom(self):
        self._assert_ok(self.flat[:50] + "\u200b" + self.flat[50:])
        self._assert_ok("\ufeff" + self.flat)
        self._assert_ok(self.flat[:10] + "\u200c\u200d" + self.flat[10:])

    def test_leading_trailing_whitespace(self):
        self._assert_ok("   \n\t" + self.flat + "  \n")

    def test_mixed_messy_paste(self):
        # Everything at once: NBSP separators, tabs, CRLF, ZWSP, BOM.
        messy = "\ufeff" + lic.group_key(self.flat).replace(" ", "\u00a0")
        messy = messy[:60] + "\t\r\n\u200b" + messy[60:]
        self._assert_ok(messy)

    def test_partial_key_half(self):
        payload, error = lic.verify_key(self.flat[: len(self.flat) // 2])
        self.assertIsNone(payload)
        self.assertIn("looks incomplete", error)

    def test_partial_key_missing_last_20(self):
        # Long enough to parse but the signature no longer matches: the
        # error must still point at an incomplete copy, not a bare "invalid".
        payload, error = lic.verify_key(self.flat[:-20])
        self.assertIsNone(payload)
        self.assertIn("WHOLE key", error)

    def test_no_dot_format_error(self):
        payload, error = lic.verify_key(self.flat.replace(".", ""))
        self.assertIsNone(payload)
        self.assertIn("not in the right format", error)

    def test_empty_error(self):
        for bad in ("", "   ", "\n\t"):
            payload, error = lic.verify_key(bad)
            self.assertIsNone(payload)
            self.assertIn("No license key was pasted", error)

    def test_activate_with_nbsp_paste(self):
        pasted = lic.group_key(self.flat).replace(" ", "\u00a0")
        ok, msg = lic.activate(pasted)
        self.assertTrue(ok, msg)
        self.assertEqual(lic.license_status()["status"], "Active")
        # Stored key is the clean flat key, and re-reading it (as after an
        # app restart) still verifies.
        self.assertEqual(db.get_setting("license_key"), self.flat)
        self.assertEqual(lic.license_status()["name"], "Paste Student")


class TestPasteDBPersistence(unittest.TestCase):
    """Activation survives an app restart: the key lives in the SQLite
    settings table, not in memory."""

    def setUp(self):
        self._orig_key = lic.LICENSE_PUBLIC_KEY
        self.priv_pem, pub = _test_keypair()
        lic.LICENSE_PUBLIC_KEY = pub
        self.tmpdir = tempfile.mkdtemp()
        self._orig_db = db.DB_PATH
        db.DB_PATH = os.path.join(self.tmpdir, "persist.db")
        db.init_db()

    def tearDown(self):
        lic.LICENSE_PUBLIC_KEY = self._orig_key
        db.DB_PATH = self._orig_db

    def test_activated_key_survives_reinit(self):
        key = lic.make_key(self.priv_pem, "Restart Student", days=30)
        ok, msg = lic.activate(key)
        self.assertTrue(ok, msg)
        # Simulate an app restart: re-initialise the DB layer from disk.
        db.init_db()
        status = lic.license_status()
        self.assertEqual(status["status"], "Active")
        self.assertEqual(status["name"], "Restart Student")


if __name__ == "__main__":
    unittest.main()
