# -*- coding: utf-8 -*-
"""Persistent device signing identity for ALMAS request/transfer files.

Windows stores the private key protected by DPAPI for the current Windows user.
Non-Windows source/test environments use restrictive file permissions only; this
fallback is not intended as a production secret-storage strategy.
"""
from __future__ import print_function

import base64
import hashlib
import json
import os
import re
import tempfile
import uuid
from datetime import datetime, timezone

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

BOUND_REQUEST_FORMAT = "ALMAS-ACTIVATION-REQUEST-2"
TRANSFER_FORMAT = "ALMAS-LICENSE-TRANSFER-1"
_KEY_FILE = "almas_device_signing_key.dat"
_KEY_DPAPI_MAGIC = b"ALMAS-DPAPI-KEY-1\n"
_KEY_PLAINTEXT_MAGIC = b"ALMAS-PEM-KEY-1\n"
_ENTROPY = b"ALMAS-RASME-DEVICE-SIGNING-KEY-v1"
_DEVICE_RE = re.compile(r"^[0-9a-f]{64}$")


class DeviceBindingError(Exception):
    pass


def utc_text(clock=None):
    value = (clock or (lambda: datetime.now(timezone.utc)))()
    if value.tzinfo is None:
        raise DeviceBindingError("زمان درخواست باید دارای منطقهٔ زمانی باشد.")
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def canonical_json_bytes(payload, signature_field="request_signature"):
    unsigned = dict(payload)
    unsigned.pop(signature_field, None)
    return json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def public_key_details(private_key):
    public_key = private_key.public_key()
    der = public_key.public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    pem = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    return hashlib.sha256(der).hexdigest(), pem


def sign_mapping(private_key, payload, signature_field="request_signature"):
    result = dict(payload)
    result.pop(signature_field, None)
    signature = private_key.sign(
        canonical_json_bytes(result, signature_field),
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=hashes.SHA256().digest_size),
        hashes.SHA256(),
    )
    result[signature_field] = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    return result


def _dpapi_transform(data, protect):
    if os.name != "nt":
        raise DeviceBindingError("DPAPI فقط در ویندوز در دسترس است.")
    try:
        from rasme_shared_core.windows_dpapi import protect_data, unprotect_data
        if protect:
            return protect_data(data, "ALMAS device identity", entropy=_ENTROPY)
        return unprotect_data(data, entropy=_ENTROPY)
    except Exception as exc:
        raise DeviceBindingError(
            "ویندوز نتوانست کلید دستگاه را با DPAPI محافظت/بازیابی کند: {}".format(exc)
        )


def _atomic_write(path, data):
    folder = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(folder):
        os.makedirs(folder)
    fd, temporary = tempfile.mkstemp(prefix=".almas-device-key-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def load_or_create_device_private_key(data_directory):
    if not data_directory:
        raise DeviceBindingError("پوشهٔ داده برای نگهداری هویت امن دستگاه مشخص نشده است.")
    os.makedirs(data_directory, exist_ok=True)
    path = os.path.join(os.path.abspath(data_directory), _KEY_FILE)
    if os.path.isfile(path):
        with open(path, "rb") as stream:
            stored = stream.read(1024 * 1024)
        if stored.startswith(_KEY_DPAPI_MAGIC):
            pem = _dpapi_transform(stored[len(_KEY_DPAPI_MAGIC):], False)
        elif stored.startswith(_KEY_PLAINTEXT_MAGIC) and os.name != "nt":
            pem = stored[len(_KEY_PLAINTEXT_MAGIC):]
        else:
            raise DeviceBindingError(
                "فایل هویت دستگاه قابل‌بازیابی نیست یا با این سیستم‌عامل سازگار نیست؛ "
                "برای جلوگیری از تغییر شناسه، آن را حذف نکنید و با پشتیبانی تماس بگیرید."
            )
        try:
            key = serialization.load_pem_private_key(pem, password=None)
        except Exception as exc:
            raise DeviceBindingError("کلید خصوصی دستگاه آسیب دیده یا معتبر نیست: {}".format(exc))
        if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
            raise DeviceBindingError("کلید دستگاه باید RSA با اندازهٔ دست‌کم ۲۰۴۸ بیت باشد.")
        return key

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    if os.name == "nt":
        stored = _KEY_DPAPI_MAGIC + _dpapi_transform(pem, True)
    else:
        stored = _KEY_PLAINTEXT_MAGIC + pem
    _atomic_write(path, stored)
    return key


def build_bound_activation_request(product_id, device_id, data_directory, business_name="",
                                   organization_id=None, app_version="", clock=None,
                                   device_label=None):
    product_id = str(product_id or "").strip()
    device_id = str(device_id or "").strip().lower()
    if product_id not in ("rasme_kasebi", "almas_retail"):
        raise DeviceBindingError("شناسه محصول معتبر نیست.")
    if not _DEVICE_RE.match(device_id):
        raise DeviceBindingError("شناسه دستگاه باید ۶۴ رقم هگزادسیمال باشد.")
    key = load_or_create_device_private_key(data_directory)
    key_id, public_pem = public_key_details(key)
    if device_label is None:
        try:
            import platform
            device_label = platform.node()
        except Exception:
            device_label = ""
    device_label = " ".join(str(device_label or "").split())[:120]
    request = {
        "format": BOUND_REQUEST_FORMAT,
        "device_binding_version": 1,
        "request_id": uuid.uuid4().hex,
        "product_id": product_id,
        "business_name": str(business_name or "").strip()[:150],
        "device_label": device_label,
        "organization_id": str(organization_id or "").strip()[:128] or None,
        "device_id": device_id,
        "hardware_fingerprint": device_id,
        "device_key_id": key_id,
        "device_public_key_pem": public_pem,
        "app_version": str(app_version or "").strip()[:40],
        "requested_at": utc_text(clock),
    }
    return sign_mapping(key, request, "request_signature")
