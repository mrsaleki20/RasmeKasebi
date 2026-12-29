# -*- coding: utf-8 -*-
"""Strict verification helpers for signed ALMAS device activation requests.

This module verifies the original request payload without modifying any
signed field. The verification marker is added only by the file loader, after
successful cryptographic verification, and is intended for the enclosing
source-signed transfer manifest only.
"""
from __future__ import print_function

import base64
import hashlib
import json
import os
import re
from datetime import datetime

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

BOUND_REQUEST_FORMAT = "ALMAS-ACTIVATION-REQUEST-2"
MAX_ACTIVATION_REQUEST_BYTES = 1024 * 1024
_DEVICE_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_SIGNATURE_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class ActivationRequestError(ValueError):
    """Raised when an activation request is malformed or its signature fails."""


def _canonical_request_bytes(request):
    """Match device_binding.canonical_json_bytes exactly."""
    unsigned = dict(request)
    unsigned.pop("request_signature", None)
    try:
        return json.dumps(
            unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ActivationRequestError("ساختار درخواست برای بررسی امضا معتبر نیست: {}".format(exc))


def _required_text(request, field, max_length=None):
    value = request.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ActivationRequestError("فیلد الزامی درخواست معتبر نیست: {}".format(field))
    if max_length is not None and len(value) > max_length:
        raise ActivationRequestError("طول فیلد درخواست بیش از حد مجاز است: {}".format(field))
    return value


def normalize_activation_request(request):
    """Validate schema, device binding and RSA-PSS signature; return unchanged copy.

    Despite the historical name, this function deliberately does not normalize
    or rewrite any signed value. It preserves the exact request fields used by
    the public-key signature and rejects a caller-supplied verification marker.
    """
    if not isinstance(request, dict):
        raise ActivationRequestError("ساختار درخواست فعال‌سازی معتبر نیست.")
    if request.get("format") != BOUND_REQUEST_FORMAT:
        raise ActivationRequestError("قالب درخواست امضاشدهٔ دستگاه پشتیبانی نمی‌شود.")
    if "request_signature_verified" in request:
        raise ActivationRequestError("فیلد داخلی تأیید امضا نباید در فایل درخواست وجود داشته باشد.")

    request_id = _required_text(request, "request_id", 128)
    product_id = _required_text(request, "product_id", 64)
    if product_id not in ("rasme_kasebi", "almas_retail"):
        raise ActivationRequestError("محصول درخواست در فهرست ALMAS تعریف نشده است.")

    device_id = _required_text(request, "device_id", 64)
    fingerprint = _required_text(request, "hardware_fingerprint", 64)
    if not _DEVICE_ID_RE.match(device_id) or not _DEVICE_ID_RE.match(fingerprint):
        raise ActivationRequestError("شناسهٔ دستگاه و اثرانگشت سخت‌افزاری باید ۶۴ رقم هگزادسیمال کوچک باشند.")
    if device_id != fingerprint:
        raise ActivationRequestError("شناسهٔ دستگاه با اثرانگشت سخت‌افزاری یکسان نیست.")

    binding_version = request.get("device_binding_version")
    if isinstance(binding_version, bool) or binding_version != 1:
        raise ActivationRequestError("نسخهٔ اتصال هویت دستگاه پشتیبانی نمی‌شود.")

    key_id = _required_text(request, "device_key_id", 64)
    if not _DEVICE_ID_RE.match(key_id):
        raise ActivationRequestError("شناسهٔ کلید دستگاه معتبر نیست.")

    public_pem = _required_text(request, "device_public_key_pem", 16384)
    try:
        public_key = serialization.load_pem_public_key(public_pem.encode("ascii"))
    except Exception as exc:
        raise ActivationRequestError("کلید عمومی دستگاه قابل خواندن نیست: {}".format(exc))
    if not isinstance(public_key, rsa.RSAPublicKey) or public_key.key_size < 2048:
        raise ActivationRequestError("کلید عمومی دستگاه باید RSA با طول حداقل ۲۰۴۸ بیت باشد.")

    der = public_key.public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    actual_key_id = hashlib.sha256(der).hexdigest()
    if actual_key_id != key_id:
        raise ActivationRequestError("شناسهٔ کلید با کلید عمومی درخواست مطابقت ندارد.")

    signature_text = _required_text(request, "request_signature", 4096)
    if not _SIGNATURE_RE.match(signature_text):
        raise ActivationRequestError("قالب امضای درخواست معتبر نیست.")
    padded_signature = signature_text + ("=" * ((4 - len(signature_text) % 4) % 4))
    try:
        signature = base64.urlsafe_b64decode(padded_signature.encode("ascii"))
    except Exception as exc:
        raise ActivationRequestError("امضای درخواست قابل رمزگشایی نیست: {}".format(exc))

    # Verify exactly the object as authored and signed by device_binding.
    try:
        public_key.verify(
            signature,
            _canonical_request_bytes(request),
            padding.PSS(
                mgf=padding.MGF1(hashes.SHA256()),
                salt_length=hashes.SHA256().digest_size,
            ),
            hashes.SHA256(),
        )
    except Exception as exc:
        raise ActivationRequestError("امضای دیجیتال درخواست معتبر نیست: {}".format(exc))

    requested_at = _required_text(request, "requested_at", 64)
    try:
        parsed = datetime.fromisoformat(requested_at.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timezone is missing")
    except (TypeError, ValueError) as exc:
        raise ActivationRequestError("زمان ثبت درخواست معتبر نیست: {}".format(exc))

    # Optional fields are type/length checked, but never rewritten because they
    # are included in the original digital signature.
    business_name = request.get("business_name", "")
    if not isinstance(business_name, str) or len(business_name) > 150:
        raise ActivationRequestError("نام بنگاه در درخواست معتبر نیست.")
    device_label = request.get("device_label", "")
    if not isinstance(device_label, str) or len(device_label) > 120:
        raise ActivationRequestError("عنوان رایانه در درخواست معتبر نیست.")
    organization_id = request.get("organization_id")
    if organization_id is not None and (not isinstance(organization_id, str) or len(organization_id) > 128):
        raise ActivationRequestError("شناسهٔ سازمان در درخواست معتبر نیست.")
    app_version = request.get("app_version", "")
    if not isinstance(app_version, str) or len(app_version) > 40:
        raise ActivationRequestError("نسخهٔ برنامه در درخواست معتبر نیست.")

    # Keep local variables referenced to make the required identity checks explicit.
    del request_id
    return dict(request)


def load_activation_request_file(path):
    """Load a v2 request and append a trusted marker only after verification."""
    try:
        absolute_path = os.path.abspath(str(path))
        size = os.path.getsize(absolute_path)
        if size <= 0 or size > MAX_ACTIVATION_REQUEST_BYTES:
            raise ActivationRequestError("اندازهٔ فایل درخواست خارج از محدودهٔ مجاز است.")
        with open(absolute_path, "rb") as stream:
            raw = stream.read(MAX_ACTIVATION_REQUEST_BYTES + 1)
        if len(raw) > MAX_ACTIVATION_REQUEST_BYTES:
            raise ActivationRequestError("اندازهٔ فایل درخواست خارج از محدودهٔ مجاز است.")
        text = raw.decode("utf-8-sig")
        payload = json.loads(text)
    except ActivationRequestError:
        raise
    except (IOError, OSError, UnicodeError, ValueError, TypeError) as exc:
        raise ActivationRequestError("فایل درخواست فعال‌سازی قابل خواندن نیست: {}".format(exc))

    verified = normalize_activation_request(payload)
    # This metadata is not inserted into the input .almasreq and therefore
    # cannot invalidate or alter the device's original signature.
    verified["request_signature_verified"] = True
    return verified
