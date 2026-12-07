"""Shared test helper: give the test database a valid license.

The license gate blocks New Research / AI assistants / Exports when the
current database has no valid license. Test modules that exercise those
routes call activate_test_license() in setUpClass (after db.init_db()) so
their existing behaviour tests keep working.

The helper generates a fresh ephemeral Ed25519 keypair, patches the app's
embedded public key to the test public key, and activates a never-expiring
test license in the CURRENT test database. The real production keypair is
never used here.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

import db
from providers import license as lic


def activate_test_license(name="Test License"):
    priv = ed25519.Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption())
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    lic.LICENSE_PUBLIC_KEY = pub_pem.decode("utf-8")
    key = lic.make_key(priv_pem, name, never=True, plan="Test")
    ok, msg = lic.activate(key)
    assert ok, msg
    return key
