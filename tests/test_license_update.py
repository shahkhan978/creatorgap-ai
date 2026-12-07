"""License system + in-app auto-update tests.

License: Ed25519 keys verified against an ephemeral test keypair (never the
real production keypair); enforcement through the real Flask routes.
Update: version comparison, manifest handling, SHA-256 verification, and a
simulated install proving data/ + server_config.json are preserved.
Run: python -m unittest discover -s tests
"""
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

import db
from providers import license as lic
from providers import updater as upd


def _test_keypair():
    priv = ed25519.Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption())
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return priv_pem, pub_pem.decode("utf-8")


class TestLicenseCrypto(unittest.TestCase):
    def setUp(self):
        self._orig_key = lic.LICENSE_PUBLIC_KEY
        self.priv_pem, pub = _test_keypair()
        lic.LICENSE_PUBLIC_KEY = pub

    def tearDown(self):
        lic.LICENSE_PUBLIC_KEY = self._orig_key

    def test_valid_key_accepted(self):
        key = lic.make_key(self.priv_pem, "Ali Raza", days=90)
        payload, error = lic.verify_key(key)
        self.assertIsNone(error)
        self.assertEqual(payload["name"], "Ali Raza")
        self.assertEqual(payload["plan"], "Standard")

    def test_grouped_key_accepted(self):
        key = lic.make_key(self.priv_pem, "Ali Raza", days=90)
        payload, error = lic.verify_key(lic.group_key(key))
        self.assertIsNone(error)
        self.assertEqual(payload["name"], "Ali Raza")

    def test_tampered_payload_rejected(self):
        key = lic.make_key(self.priv_pem, "Ali Raza", days=90)
        payload_b64, sig_b64 = key.split(".", 1)
        tampered = payload_b64[:-2] + "AA" + "." + sig_b64
        payload, error = lic.verify_key(tampered)
        self.assertIsNone(payload)
        # Tampering the payload breaks either the JSON or the signature.
        self.assertTrue("could not be read" in error or
                        "signature does not match" in error, error)

    def test_tampered_signature_rejected(self):
        key = lic.make_key(self.priv_pem, "Ali Raza", days=90)
        # Replace the last two chars with a pair GUARANTEED to differ from
        # the original: a no-op "tamper" (last chars already "AA") used to
        # pass verification and made this test flaky (~1 run in 256).
        tail = "AA" if key[-2:] != "AA" else "BB"
        payload, error = lic.verify_key(key[:-2] + tail)
        self.assertIsNone(payload)
        self.assertIn("signature does not match", error)

    def test_expired_key_rejected(self):
        key = lic.make_key(self.priv_pem, "Old Student", days=-1)
        payload, error = lic.verify_key(key)
        self.assertTrue(error.startswith("License expired"), error)
        self.assertEqual(payload["name"], "Old Student")

    def test_wrong_keypair_rejected(self):
        other_priv, _other_pub = _test_keypair()
        key = lic.make_key(other_priv, "Ali Raza", days=90)
        payload, error = lic.verify_key(key)
        self.assertIsNone(payload)
        self.assertIn("signature does not match", error)

    def test_never_expiring_owner_key_accepted(self):
        key = lic.make_key(self.priv_pem, "Sadiq (Owner)", never=True, plan="Owner")
        payload, error = lic.verify_key(key)
        self.assertIsNone(error)
        self.assertEqual(payload["exp"], "never")

    def test_garbage_rejected(self):
        # Each garbage input gets the specific error for its failure mode.
        cases = [
            ("", "No license key was pasted"),
            ("not-a-key", "not in the right format"),
            ("abc.def", "looks incomplete"),
            ("....", "looks incomplete"),
        ]
        for bad, fragment in cases:
            payload, error = lic.verify_key(bad)
            self.assertIsNone(payload)
            self.assertIn(fragment, error, bad)


class TestMakeLicenseCLI(unittest.TestCase):
    def test_keypair_generation_and_round_trip(self):
        tmp = tempfile.mkdtemp()
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        r = subprocess.run(
            [sys.executable, os.path.join(root, "tools", "make_license.py"),
             "--generate-keypair", "--out-dir", tmp],
            capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        priv_path = os.path.join(tmp, "license_private_key.pem")
        pub_path = os.path.join(tmp, "license_public_key.pem")
        self.assertTrue(os.path.exists(priv_path))
        self.assertTrue(os.path.exists(pub_path))
        r = subprocess.run(
            [sys.executable, os.path.join(root, "tools", "make_license.py"),
             "--private-key", priv_path, "--name", "CLI Student", "--days", "30"],
            capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        # The ungrouped key is the line after "COPY THIS WHOLE LINE:", and
        # the grouped key follows the "Grouped version" label.
        out_lines = r.stdout.splitlines()
        copy_idx = out_lines.index("COPY THIS WHOLE LINE (paste all of it, exactly as shown):")
        key = out_lines[copy_idx + 1].strip()
        self.assertNotIn(" ", key)
        grouped_idx = out_lines.index("Grouped version (same key, easier to read — spaces are ignored):")
        grouped = out_lines[grouped_idx + 1].strip()
        self.assertIn(" ", grouped)
        orig = lic.LICENSE_PUBLIC_KEY
        try:
            lic.LICENSE_PUBLIC_KEY = open(pub_path, encoding="utf-8").read()
            for candidate in (key, grouped):
                payload, error = lic.verify_key(candidate)
                self.assertIsNone(error, candidate)
                self.assertEqual(payload["name"], "CLI Student")
        finally:
            lic.LICENSE_PUBLIC_KEY = orig


class _FakeTrendsResult:
    source = "Offline keyword expansion"
    status = "Trend data unavailable"
    note = "test note"
    keywords = [{"keyword": "cooking", "trend_direction": None, "trend_score": None,
                 "relevance_score": 0.9, "source": "Offline keyword expansion"}]


class TestLicenseEnforcement(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp()
        cls._orig_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(cls._tmp, "test.db")
        db.init_db()
        cls._orig_key = lic.LICENSE_PUBLIC_KEY
        cls.priv_pem, pub = _test_keypair()
        lic.LICENSE_PUBLIC_KEY = pub
        cls.key = lic.make_key(cls.priv_pem, "Enforcement Student", days=30)
        import app as app_module
        cls.am = app_module
        app_module.app.config["TESTING"] = False
        app_module.app.config["PROPAGATE_EXCEPTIONS"] = False

    @classmethod
    def tearDownClass(cls):
        lic.LICENSE_PUBLIC_KEY = cls._orig_key
        db.DB_PATH = cls._orig_db_path

    def setUp(self):
        db.set_setting("license_key", "")

    def _client(self):
        return self.am.app.test_client()

    def test_unlicensed_research_locked(self):
        r = self._client().get("/research/new")
        self.assertEqual(r.status_code, 403)
        self.assertIn("License required", r.get_data(as_text=True))
        r = self._client().post("/research/new", data={
            "niche": "cooking", "country": "Pakistan",
            "content_format": "Mixed", "requested_count": "10"})
        self.assertEqual(r.status_code, 403)

    def test_unlicensed_exports_and_assistants_locked(self):
        for path in ("/exports", "/export/saved.csv",
                     "/assistant/openai", "/assistant/gemini"):
            r = self._client().get(path)
            self.assertEqual(r.status_code, 403, path)
            self.assertIn("License required", r.get_data(as_text=True))

    def test_viewing_pages_stay_open_without_license(self):
        for path in ("/", "/results", "/history", "/license", "/settings"):
            r = self._client().get(path)
            self.assertEqual(r.status_code, 200, path)

    def test_license_page_shows_not_activated(self):
        html = self._client().get("/license").get_data(as_text=True)
        self.assertIn("Not activated", html)
        self.assertIn("1.4.0", html)

    def test_activate_invalid_key_rejected(self):
        r = self._client().post("/license", data={
            "action": "activate", "license_key": "garbage-key"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(lic.license_status()["status"], "Not activated")

    def test_activate_valid_key_unlocks_research(self):
        r = self._client().post("/license", data={
            "action": "activate", "license_key": self.key}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        status = lic.license_status()
        self.assertEqual(status["status"], "Active")
        self.assertEqual(status["name"], "Enforcement Student")
        self.assertEqual(status["days_remaining"], 30)
        from providers import trends as trends_mod
        with mock.patch.object(trends_mod, "research_keywords",
                               return_value=_FakeTrendsResult()):
            r = self._client().post("/research/new", data={
                "niche": "cooking", "country": "Pakistan",
                "content_format": "Mixed", "requested_count": "10"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("/keywords", r.headers.get("Location", ""))
        # Deactivate locks it again.
        self._client().post("/license", data={"action": "deactivate"})
        self.assertEqual(lic.license_status()["status"], "Not activated")
        r = self._client().get("/research/new")
        self.assertEqual(r.status_code, 403)


class TestUpdateVersions(unittest.TestCase):
    def test_compare(self):
        self.assertEqual(upd.compare_versions("1.2.0", "1.2.0"), 0)
        self.assertEqual(upd.compare_versions("1.2.1", "1.2.0"), 1)
        self.assertEqual(upd.compare_versions("1.1.9", "1.2.0"), -1)
        self.assertEqual(upd.compare_versions("2.0", "1.9.9"), 1)
        self.assertEqual(upd.compare_versions("1.2", "1.2.0"), 0)

    def test_check_not_configured_is_honest(self):
        with mock.patch.object(upd, "get_manifest_url", return_value=None):
            result = upd.check_for_updates("1.2.0")
        self.assertFalse(result["configured"])
        self.assertFalse(result["update_available"])
        self.assertIn("not configured", result["error"])

    def test_check_newer_and_older(self):
        manifest = {"version": "1.3.0", "download_url": "https://example.com/x.zip",
                    "sha256": "abc", "changelog": "New stuff"}
        fake = MagicMock()
        fake.status_code = 200
        fake.json.return_value = manifest
        with mock.patch.object(upd, "get_manifest_url", return_value="https://example.com/m.json"), \
             mock.patch.object(upd.http_util, "request", return_value=fake):
            result = upd.check_for_updates("1.2.0")
        self.assertTrue(result["update_available"])
        self.assertEqual(result["latest"], "1.3.0")
        self.assertEqual(result["changelog"], "New stuff")
        manifest["version"] = "1.1.0"
        with mock.patch.object(upd, "get_manifest_url", return_value="https://example.com/m.json"), \
             mock.patch.object(upd.http_util, "request", return_value=fake):
            result = upd.check_for_updates("1.2.0")
        self.assertFalse(result["update_available"])


def _make_release_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


class TestUpdateDownload(unittest.TestCase):
    def test_download_verifies_sha256(self):
        zip_bytes = _make_release_zip({"CreatorGapAI/app.py": "print('new')\n"})
        digest = hashlib.sha256(zip_bytes).hexdigest()
        fake = MagicMock()
        fake.status_code = 200
        fake.iter_content.return_value = [zip_bytes]
        with mock.patch.object(upd.http_util, "request", return_value=fake):
            path = upd.download_update(
                {"download_url": "https://example.com/x.zip", "sha256": digest},
                dest_dir=tempfile.mkdtemp())
        self.assertTrue(os.path.exists(path))
        self.assertEqual(upd.sha256_file(path), digest)

    def test_sha256_mismatch_aborts(self):
        zip_bytes = _make_release_zip({"CreatorGapAI/app.py": "print('new')\n"})
        fake = MagicMock()
        fake.status_code = 200
        fake.iter_content.return_value = [zip_bytes]
        with mock.patch.object(upd.http_util, "request", return_value=fake):
            with self.assertRaises(upd.UpdateError) as ctx:
                upd.download_update(
                    {"download_url": "https://example.com/x.zip", "sha256": "0" * 64},
                    dest_dir=tempfile.mkdtemp())
        self.assertIn("checksum", str(ctx.exception))

    def test_missing_checksum_aborts(self):
        with self.assertRaises(upd.UpdateError):
            upd.download_update({"download_url": "https://example.com/x.zip", "sha256": ""},
                                dest_dir=tempfile.mkdtemp())


class TestUpdatePreservesData(unittest.TestCase):
    def test_apply_preserves_data_and_config(self):
        install = tempfile.mkdtemp()
        os.makedirs(os.path.join(install, "data"))
        os.makedirs(os.path.join(install, "venv"))
        with open(os.path.join(install, "data", "creatorgap.db"), "w") as f:
            f.write("SENTINEL-DATABASE")
        with open(os.path.join(install, "server_config.json"), "w") as f:
            f.write("SENTINEL-CONFIG")
        with open(os.path.join(install, "app.py"), "w") as f:
            f.write("OLD APP")
        with open(os.path.join(install, "venv", "keep.txt"), "w") as f:
            f.write("venv stays")
        zip_bytes = _make_release_zip({
            "CreatorGapAI/app.py": "NEW APP\n",
            "CreatorGapAI/new_feature.py": "x = 1\n",
            "CreatorGapAI/data/creatorgap.db": "EVIL-OVERWRITE",
            "CreatorGapAI/server_config.json": "EVIL-CONFIG",
        })
        zip_path = os.path.join(tempfile.mkdtemp(), "update.zip")
        with open(zip_path, "wb") as f:
            f.write(zip_bytes)
        self.assertTrue(upd.apply_update(install, zip_path))
        self.assertEqual(open(os.path.join(install, "app.py")).read(), "NEW APP\n")
        self.assertTrue(os.path.exists(os.path.join(install, "new_feature.py")))
        # Preserved files are byte-identical to before the update.
        self.assertEqual(open(os.path.join(install, "data", "creatorgap.db")).read(), "SENTINEL-DATABASE")
        self.assertEqual(open(os.path.join(install, "server_config.json")).read(), "SENTINEL-CONFIG")
        self.assertEqual(open(os.path.join(install, "venv", "keep.txt")).read(), "venv stays")

    def test_backup_excludes_preserved_paths(self):
        install = tempfile.mkdtemp()
        os.makedirs(os.path.join(install, "data"))
        with open(os.path.join(install, "data", "creatorgap.db"), "w") as f:
            f.write("DB")
        with open(os.path.join(install, "app.py"), "w") as f:
            f.write("APP")
        backup = upd.backup_current(install, "1.2.0")
        with zipfile.ZipFile(backup) as zf:
            names = zf.namelist()
        self.assertIn("app.py", names)
        self.assertNotIn("data/creatorgap.db", names)


if __name__ == "__main__":
    unittest.main()
