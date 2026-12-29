"""Offline ALMAS license issuer. Keep this module and encrypted private key out of customer builds."""
import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone

from .licensing import (
    LICENSE_SCHEMA_VERSION, MODULE_CATALOG, TOKEN_PREFIX, canonical_json,
    _b64url_encode, _parse_utc,
)


class IssuerError(Exception):
    pass


def _crypto():
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
        return hashes, serialization, padding, rsa
    except ImportError:
        raise IssuerError("برای ابزار صدور، بسته cryptography را نصب کنید.")


def generate_keypair(private_path, public_path, passphrase):
    if not isinstance(passphrase, str) or len(passphrase) < 12:
        raise IssuerError("گذرواژه کلید خصوصی باید حداقل ۱۲ نویسه باشد.")
    hashes, serialization, _padding, rsa = _crypto()
    private_path, public_path = os.path.abspath(private_path), os.path.abspath(public_path)
    if os.path.normcase(private_path) == os.path.normcase(public_path):
        raise IssuerError("مسیر کلید خصوصی و عمومی باید متفاوت باشد.")
    if os.path.exists(private_path) or os.path.exists(public_path):
        raise IssuerError("فایل کلید از قبل وجود دارد؛ برای جلوگیری از بازنویسی متوقف شد.")
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    private_bytes = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(passphrase.encode("utf-8")),
    )
    numbers = key.public_key().public_numbers()
    public_doc = {
        "algorithm": "RSA-3072-SHA256-PKCS1v15",
        "modulus_hex": format(numbers.n, "x"),
        "exponent": numbers.e,
        "key_id": uuid.uuid4().hex,
    }
    for path in (private_path, public_path):
        folder = os.path.dirname(path)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
    with open(private_path, "xb") as stream:
        stream.write(private_bytes)
    try:
        os.chmod(private_path, 0o600)
    except OSError:
        pass
    with open(public_path, "x", encoding="utf-8") as stream:
        json.dump(public_doc, stream, ensure_ascii=False, indent=2, sort_keys=True)
    return public_doc


def load_private_key(private_path, passphrase):
    _hashes, serialization, _padding, _rsa = _crypto()
    try:
        with open(private_path, "rb") as stream:
            key = serialization.load_pem_private_key(stream.read(), password=passphrase.encode("utf-8"))
    except (OSError, ValueError, TypeError):
        raise IssuerError("کلید خصوصی قابل بازکردن نیست؛ مسیر یا گذرواژه را بررسی کنید.")
    if key.key_size < 3072:
        raise IssuerError("کلید خصوصی باید حداقل RSA-3072 باشد.")
    return key


def issue_license(private_key, product_id, organization_id, device_id, modules,
                  license_type="perpetual", license_id=None, base_license_id=None,
                  days=None, issued_at=None, base_payload=None):
    hashes, _serialization, padding, _rsa = _crypto()
    product_id = str(product_id).strip()
    organization_id = str(organization_id).strip()
    device_id = str(device_id).strip().lower()
    modules = sorted(set(str(item).strip() for item in modules if str(item).strip()))
    if product_id not in ("rasme_kasebi", "almas_retail"):
        raise IssuerError("شناسه محصول در فهرست محصولات الماس تعریف نشده است.")
    if not organization_id or not re.match(r"^[0-9a-f]{64}$", device_id):
        raise IssuerError("شناسه کسب‌وکار و شناسه دستگاه ۶۴ رقمی هگزادسیمال الزامی است.")
    if not modules or any(code not in MODULE_CATALOG for code in modules):
        raise IssuerError("حداقل یک ماژول معتبر باید انتخاب شود.")
    # Standard licenses may include any selected modules supported by this
    # product. Keep the historical add-on type readable/issuable only for a
    # single module so older workflows are not silently reinterpreted.
    independent = {"almas_connect", "bale", "identity_verification", "cheque_inquiry"}
    granted = set(modules)
    if license_type == "addon" and len(granted) != 1:
        raise IssuerError("مجوز افزایشی قدیمی باید فقط یک ماژول را فعال کند.")
    if license_type not in ("perpetual", "subscription", "trial", "addon"):
        raise IssuerError("نوع مجوز معتبر نیست.")
    if license_type == "addon" and not base_license_id:
        raise IssuerError("مجوز افزایشی به شناسه مجوز پایه نیاز دارد.")
    if license_type in ("subscription", "trial"):
        if not isinstance(days, int) or days < 1 or days > (3660 if license_type == "subscription" else 90):
            raise IssuerError("مدت اعتبار باید برای اشتراک ۱ تا ۳۶۶۰ و آزمایشی ۱ تا ۹۰ روز باشد.")
    if license_type == "addon" and days is not None and (not isinstance(days, int) or days < 1 or days > 3660):
        raise IssuerError("مدت اعتبار افزایشی باید بین ۱ تا ۳۶۶۰ روز باشد یا خالی بماند.")
    now = issued_at or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise IssuerError("زمان صدور باید منطقه زمانی داشته باشد.")
    now = now.astimezone(timezone.utc).replace(microsecond=0)
    expires = None if days is None else (now + timedelta(days=days)).isoformat().replace("+00:00", "Z")
    if license_type == "addon":
        if not isinstance(base_payload, dict):
            raise IssuerError("برای صدور ماژول افزایشی، اطلاعات مجوز پایه باید از دفتر ثبت مجوزها بارگذاری شود.")
        if (base_payload.get("license_type") == "addon"
                or base_payload.get("license_id") != str(base_license_id)
                or base_payload.get("product_id") != product_id
                or base_payload.get("organization_id") != organization_id
                or base_payload.get("device_id") != device_id):
            raise IssuerError("مجوز پایه با محصول، مشتری یا دستگاه انتخاب‌شده مطابقت ندارد.")
        base_expiry_text = base_payload.get("expires_at")
        if base_expiry_text:
            try:
                base_expiry = _parse_utc(base_expiry_text, "انقضای مجوز پایه")
            except Exception as exc:
                raise IssuerError(str(exc))
            if now > base_expiry:
                raise IssuerError("مجوز پایه منقضی شده است؛ صدور ماژول افزایشی مجاز نیست.")
            if expires is None or _parse_utc(expires, "انقضای ماژول") > base_expiry:
                raise IssuerError("اعتبار ماژول افزایشی نباید از تاریخ انقضای مجوز پایه بیشتر باشد.")
    payload = {
        "schema_version": LICENSE_SCHEMA_VERSION,
        "product_id": product_id,
        "license_id": str(license_id or uuid.uuid4().hex),
        "organization_id": organization_id,
        "device_id": device_id,
        "license_type": license_type,
        "issued_at": now.isoformat().replace("+00:00", "Z"),
        "not_before": now.isoformat().replace("+00:00", "Z"),
        "expires_at": expires,
        "modules": modules,
        "base_license_id": str(base_license_id) if license_type == "addon" else None,
    }
    raw = canonical_json(payload)
    signature = private_key.sign(raw, padding.PKCS1v15(), hashes.SHA256())
    return "{}.{}.{}".format(TOKEN_PREFIX, _b64url_encode(raw), _b64url_encode(signature)), payload


def load_public_key(path):
    with open(path, "r", encoding="utf-8") as stream:
        doc = json.load(stream)
    if doc.get("algorithm") != "RSA-3072-SHA256-PKCS1v15":
        raise IssuerError("الگوریتم کلید عمومی پشتیبانی نمی‌شود.")
    return doc
