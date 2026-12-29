# -*- coding: utf-8 -*-
"""Embed the issuer's validated public key ring into an isolated release copy.

No private key material is read. The output is a Python module containing only
RSA public modulus/exponent, key IDs, active/verify-only statuses.
"""
from __future__ import print_function

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from rasme_shared_core.issuer_key_bridge import load_development_issuer_keys  # noqa: E402


def default_ring_path():
    root = os.environ.get("APPDATA") or os.environ.get("PROGRAMDATA") or os.path.expanduser("~")
    return os.path.join(root, "ALMAS", "LicenseManager", "public_keyring.json")


def build_module(ring_path):
    validated = load_development_issuer_keys(ring_path)
    if not validated or not validated.get("keys"):
        raise ValueError("حلقهٔ عمومی صادرکننده خالی یا نامعتبر است.")
    public_keys = []
    for item in validated["keys"]:
        if set(item) - {"key_id", "status", "algorithm", "modulus_hex", "exponent"}:
            raise ValueError("ساختار کلید عمومی شامل فیلد پیش‌بینی‌نشده است.")
        if item.get("algorithm") != "RSA-PSS-SHA256":
            raise ValueError("الگوریتم کلید عمومی صادرکننده پشتیبانی نمی‌شود.")
        public_keys.append({
            "key_id": item["key_id"],
            "status": item["status"],
            "algorithm": item["algorithm"],
            "modulus_hex": item["modulus_hex"],
            "exponent": int(item["exponent"]),
        })
    return {
        "algorithm": "RSA-PSS-SHA256",
        "active_key_id": validated["active_key_id"],
        "keys": public_keys,
    }


def write_module(ring_path, output_path):
    ring = build_module(ring_path)
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    content = (
        "# -*- coding: utf-8 -*-\n"
        '"""Generated from the issuer public-key ring; public material only."""\n'
        "LICENSE_PUBLIC_KEYRING = " + repr(ring) + "\n"
    )
    temporary = output_path + ".tmp"
    with open(temporary, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, output_path)
    # Verify the generated module parses before accepting it.
    with open(output_path, "r", encoding="utf-8") as stream:
        compile(stream.read(), output_path, "exec")
    return ring


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default=default_ring_path(), help="issuer public_keyring.json")
    parser.add_argument("--output", required=True, help="destination issuer_trust.py in release copy")
    args = parser.parse_args(argv)
    ring = write_module(args.input, args.output)
    print("Embedded {} public keys; active key ID: {}".format(len(ring["keys"]), ring["active_key_id"]))
    print("Output contains public verification material only: {}".format(os.path.abspath(args.output)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
