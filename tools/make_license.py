"""Owner tool: make license keys for CreatorGap AI students.

Usage (run from the CreatorGap AI project root):

    # One-time: create a keypair (keep the private key SECRET, never put it
    # in the app or the distributed ZIP):
    python tools/make_license.py --generate-keypair --out-dir LicenseAdmin

    # Make a 90-day student key:
    python tools/make_license.py --private-key LicenseAdmin/license_private_key.pem --name "Ali Raza" --days 90

    # Make a 1-year key:
    python tools/make_license.py --private-key LicenseAdmin/license_private_key.pem --name "Fatima" --days 365

    # Permanent owner key (never expires — use only for the owner):
    python tools/make_license.py --private-key LicenseAdmin/license_private_key.pem --name "Sadiq (Owner)" --never

The printed key is what the student pastes into the app's License page.
See LICENSE_GUIDE.md for the full owner guide, including the honest limits
(offline keys cannot be remotely revoked).
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from providers.license import group_key, make_key


def generate_keypair(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    priv = ed25519.Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption())
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    priv_path = os.path.join(out_dir, "license_private_key.pem")
    pub_path = os.path.join(out_dir, "license_public_key.pem")
    with open(priv_path, "wb") as f:
        f.write(priv_pem)
    with open(pub_path, "wb") as f:
        f.write(pub_pem)
    try:
        os.chmod(priv_path, 0o600)
    except OSError:
        pass
    print("Keypair created.")
    print("  Private key (KEEP SECRET, never share, never put in the app ZIP):")
    print("    " + priv_path)
    print("  Public key (embed this in providers/license.py as LICENSE_PUBLIC_KEY):")
    print("    " + pub_path)
    print()
    print(pub_pem.decode())


def main():
    parser = argparse.ArgumentParser(description="Make CreatorGap AI license keys.")
    parser.add_argument("--generate-keypair", action="store_true",
                        help="Create a new Ed25519 keypair instead of a license key.")
    parser.add_argument("--out-dir", default="LicenseAdmin",
                        help="Output folder for --generate-keypair (default: LicenseAdmin).")
    parser.add_argument("--private-key", help="Path to the private key .pem file.")
    parser.add_argument("--name", help="Name to put on the license (e.g. student name).")
    parser.add_argument("--days", type=int, default=90,
                        help="Validity in days from today (default: 90).")
    parser.add_argument("--never", action="store_true",
                        help="Never-expiring key (owner only).")
    parser.add_argument("--plan", default="Standard", help="Plan name (default: Standard).")
    args = parser.parse_args()

    if args.generate_keypair:
        generate_keypair(args.out_dir)
        return 0
    if not args.private_key or not args.name:
        parser.error("--private-key and --name are required (unless --generate-keypair).")
    if not os.path.exists(args.private_key):
        parser.error(f"Private key file not found: {args.private_key}")
    with open(args.private_key, "rb") as f:
        private_pem = f.read()
    key = make_key(private_pem, args.name, days=args.days, plan=args.plan, never=args.never)
    print("License key for %s (%s, %s):" % (
        args.name, args.plan, "never expires" if args.never else f"{args.days} days"))
    print()
    print("COPY THIS WHOLE LINE (paste all of it, exactly as shown):")
    print(key)
    print()
    print("Grouped version (same key, easier to read — spaces are ignored):")
    print(group_key(key))
    print()
    print("Give this key to the student. They paste it into the License page in CreatorGap AI.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
