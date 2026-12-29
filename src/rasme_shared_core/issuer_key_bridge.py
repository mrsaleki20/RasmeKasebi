# -*- coding: utf-8 -*-
"""Development-only bridge to the ALMAS License Manager public key ring.

This bridge is intentionally disabled for commercial builds. A released customer
application must pin its issuer trust key during the product build; it must not
trust a public-key file from a user-writable directory.
"""
from __future__ import print_function

import base64
import hashlib
import json
import os
from pathlib import Path


MAX_KEYRING_BYTES = 4 * 1024 * 1024


def _read_tlv(data, offset, expected_tag):
    if offset >= len(data) or data[offset] != expected_tag:
        raise ValueError("ساختار DER کلید عمومی معتبر نیست.")
    offset += 1
    if offset >= len(data):
        raise ValueError("طول بخش DER کلید عمومی ناقص است.")
    length = data[offset]
    offset += 1
    if length & 0x80:
        count = length & 0x7f
        if count == 0 or count > 4 or offset + count > len(data):
            raise ValueError("طول DER کلید عمومی معتبر نیست.")
        length = int.from_bytes(data[offset:offset + count], "big")
        offset += count
    end = offset + length
    if end > len(data):
        raise ValueError("بخش DER کلید عمومی ناقص است.")
    return data[offset:end], end


def _pem_public_numbers(pem_text):
    if not isinstance(pem_text, str) or "BEGIN PUBLIC KEY" not in pem_text:
        raise ValueError("کلید عمومی صادرکننده قابل خواندن نیست.")
    encoded = "".join(
        line.strip() for line in pem_text.splitlines()
        if line.strip() and not line.startswith("-----")
    )
    der = base64.b64decode(encoded.encode("ascii"), validate=True)
    outer, outer_end = _read_tlv(der, 0, 0x30)
    if outer_end != len(der):
        raise ValueError("فایل کلید عمومی دادهٔ اضافی دارد.")
    _algorithm, pos = _read_tlv(outer, 0, 0x30)
    bit_string, pos = _read_tlv(outer, pos, 0x03)
    if pos != len(outer) or not bit_string or bit_string[0] != 0:
        raise ValueError("بخش اصلی کلید عمومی معتبر نیست.")
    rsa_sequence = bit_string[1:]
    rsa_body, rsa_end = _read_tlv(rsa_sequence, 0, 0x30)
    if rsa_end != len(rsa_sequence):
        raise ValueError("ساختار RSA کلید عمومی معتبر نیست.")
    modulus_bytes, pos = _read_tlv(rsa_body, 0, 0x02)
    exponent_bytes, pos = _read_tlv(rsa_body, pos, 0x02)
    if pos != len(rsa_body) or not modulus_bytes or not exponent_bytes:
        raise ValueError("مقادیر کلید عمومی ناقص است.")
    modulus = int.from_bytes(modulus_bytes, "big")
    exponent = int.from_bytes(exponent_bytes, "big")
    if modulus.bit_length() < 3072 or exponent < 3 or exponent % 2 == 0:
        raise ValueError("کلید صدور باید RSA حداقل ۳۰۷۲ بیت باشد.")
    return modulus, exponent, der


def default_issuer_keyring_path():
    if os.name == "nt":
        root = os.environ.get("APPDATA") or os.environ.get("PROGRAMDATA")
        if not root:
            root = str(Path.home() / "AppData" / "Roaming")
    else:
        root = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return os.path.join(root, "ALMAS", "LicenseManager", "public_keyring.json")


def load_development_issuer_keys(path=None):
    """Return the active and prior public keys from the local issuer ring.

    This is permitted only for an explicitly development-channel build. The
    key ring is public material, but is not a trusted source in a commercial
    client unless its trust root is pinned and its signature verified.
    """
    path = path or default_issuer_keyring_path()
    if not os.path.isfile(path):
        return None
    if os.path.getsize(path) > MAX_KEYRING_BYTES:
        raise ValueError("حجم حلقهٔ کلید صادرکننده بیش از حد مجاز است.")
    with open(path, "r", encoding="utf-8-sig") as stream:
        document = json.load(stream)
    if not isinstance(document, dict) or document.get("format_version") != 1:
        raise ValueError("نسخهٔ حلقهٔ کلید صادرکننده پشتیبانی نمی‌شود.")
    if document.get("algorithm") != "RSA-PSS-SHA256":
        raise ValueError("الگوریتم حلقهٔ کلید صادرکننده معتبر نیست.")
    entries = document.get("keys")
    if not isinstance(entries, list) or not entries:
        raise ValueError("حلقهٔ کلید صادرکننده خالی است.")
    converted = []
    ids = set()
    active = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("رکورد کلید صادرکننده نامعتبر است.")
        key_id = entry.get("key_id")
        status = entry.get("status")
        if not isinstance(key_id, str) or not key_id or key_id in ids:
            raise ValueError("شناسهٔ کلید صادرکننده خالی یا تکراری است.")
        if status not in ("active", "verify_only"):
            raise ValueError("وضعیت کلید صادرکننده نامعتبر است.")
        modulus, exponent, der = _pem_public_numbers(entry.get("public_key_pem"))
        computed_id = hashlib.sha256(der).hexdigest()[:24]
        if computed_id != key_id:
            raise ValueError("شناسهٔ یکی از کلیدهای عمومی با محتوای آن مطابقت ندارد.")
        if status == "active":
            active.append(key_id)
        ids.add(key_id)
        converted.append({
            "key_id": key_id,
            "status": status,
            "algorithm": "RSA-PSS-SHA256",
            "modulus_hex": format(modulus, "x"),
            "exponent": exponent,
        })
    if len(active) != 1 or document.get("active_key_id") != active[0]:
        raise ValueError("حلقهٔ کلید باید دقیقاً یک کلید فعال داشته باشد.")
    return {
        "algorithm": "RSA-PSS-SHA256",
        "active_key_id": active[0],
        "keys": converted,
        "source": os.path.abspath(path),
    }


def resolve_license_public_key(embedded_public_key, build_channel, diagnostic=None):
    """Resolve public key for a local development run; release builds stay pinned."""
    if str(build_channel or "").lower() != "development":
        return embedded_public_key
    if str(os.environ.get("ALMAS_LICENSE_ISSUER_DEVELOPMENT_LINK") or "").strip() != "1":
        return embedded_public_key
    path = default_issuer_keyring_path()
    if not os.path.isfile(path):
        return embedded_public_key
    try:
        result = load_development_issuer_keys(path)
        if result:
            result["legacy_public_key"] = embedded_public_key
            return result
    except Exception as exc:
        if callable(diagnostic):
            try:
                diagnostic("خواندن حلقهٔ کلید توسعه‌ای ALMAS ناموفق بود: {}".format(exc))
            except Exception:
                pass
    return embedded_public_key
