"""Offline ALMAS product licensing and module-entitlement foundation.

Runtime dependencies are Python standard-library only. The client verifies
RSA/SHA-256 signatures with an embedded public key; private signing keys must
remain in a separate ALMAS-controlled issuer tool and must never ship here.
"""
import base64
import hashlib
import hmac
import json
import os
import platform
import re
import tempfile
from datetime import datetime, timedelta, timezone

import math


TOKEN_PREFIX = "ALMAS-LICENSE-1"
ISSUER_TOKEN_PREFIX = "ALMAS1"
TOKEN_MAX_LENGTH = 32768
LICENSE_SCHEMA_VERSION = 1
INDEPENDENT_COMMUNICATION_MODULES = frozenset(("almas_connect", "bale", "identity_verification", "cheque_inquiry"))
# Explicit add-ons must never become enabled just because a development build
# unlocks the ordinary commercial modules. Keep the historical communication
# set available while applying the stricter policy to the customer-club add-on.
INDEPENDENT_LICENSED_MODULES = INDEPENDENT_COMMUNICATION_MODULES | frozenset((
    "customer_club", "bale_management_reports",
))


class LicenseError(Exception):
    """Base class for license and entitlement failures."""


class LicenseFormatError(LicenseError):
    pass


class LicenseSignatureError(LicenseError):
    pass


class LicenseDeviceError(LicenseError):
    pass


class LicenseProductError(LicenseError):
    pass


class LicenseStateError(LicenseError):
    pass


class ModuleAccessError(LicenseError):
    pass


# Modules are product capabilities, separate from employee/user permissions.
# Dependencies are technical prerequisites and are granted only as part of a
# signed entitlement; they do not make their own menu pages visible by default.
MODULE_CATALOG = {
    "core": {"title": "هسته اصلی و مدیریت کاربران", "dependencies": ()},
    "catalog": {"title": "اطلاعات پایه و کالاها", "dependencies": ("core",)},
    "warehouse": {"title": "انبارها", "dependencies": ("core", "catalog")},
    "inventory": {"title": "موجودی و گردش انبار", "dependencies": ("core", "catalog", "warehouse")},
    "consignment": {"title": "محموله‌های امانی", "dependencies": ("core", "catalog", "inventory")},
    "purchases": {"title": "خرید", "dependencies": ("core", "catalog", "inventory")},
    "sales": {"title": "فروش", "dependencies": ("core", "catalog", "inventory")},
    "customer_club": {"title": "باشگاه مشتریان", "dependencies": ("core", "sales")},
    "commission": {"title": "حق‌العمل و عملکرد صاحبان بار", "dependencies": ("core", "consignment", "sales")},
    "finance": {"title": "امور مالی و حسابداری", "dependencies": ("core", "catalog")},
    # Bank reconciliation is a separately sellable add-on. It technically
    # depends on finance but is visible only when explicitly granted in a
    # signed license, not merely because finance is licensed.
    "bank_reconciliation": {"title": "تطبیق بانکی هوشمند", "dependencies": ("core", "finance")},
    "tax": {"title": "مالیات", "dependencies": ("core", "purchases", "sales", "finance")},
    "communications": {"title": "ارتباطات و پیام‌رسانی", "dependencies": ("core",)},
    # ALMAS Connect and each provider capability are separately licensed.
    # Neither grant implicitly activates the other.
    "almas_connect": {"title": "زیرساخت ارتباطی ALMAS Connect", "dependencies": ("core",)},
    "bale": {"title": "قابلیت پیام‌رسان بله", "dependencies": ("core",)},
    # Management broadcasts are separately licensed from the ordinary Bale
    # messaging service; both grants must be present before reports can run.
    "bale_management_reports": {
        "title": "گزارش مدیریتی بله", "dependencies": ("core", "bale"),
    },
    "identity_verification": {"title": "خدمات تأیید شماره و احراز هویت", "dependencies": ("core",)},
    "cheque_inquiry": {"title": "استعلام‌های چک صیادی", "dependencies": ("core",)},
    "advanced_reports": {"title": "گزارش‌های پیشرفته", "dependencies": ("core",)},
    "almas_ai": {"title": "ALMAS AI", "dependencies": ("core", "inventory", "consignment", "sales")},
}

# Page -> commercial module. A page is hidden unless its module is licensed;
# the existing RBAC layer then independently checks the employee's permission.
PAGE_MODULE_REQUIREMENTS = {
    "داشبورد": "core",
    "مدیریت داشبورد": "core",
    "گزارش ردپای عملیات": "core",
    "تنظیم فونت و اندازه نوشته": "core",
    "مشخصات بنگاه": "core",
    "پوسته ظاهری": "core",
    "تنظیمات چاپ": "core",
    "درباره برنامه": "core",
    "تنظیمات نشست": "core",
    "تنظیمات سیستم": "core",
    "کاربران و سطح دسترسی": "core",
    "مجوز و فعال‌سازی": "core",
    "مدیریت مجوزها": "core",
    "خدمات تأیید شماره و احراز هویت": "identity_verification",
    "پشتیبان‌گیری": "core",
    "اشخاص و طرف‌حساب‌ها": "catalog",
    "گروه کالاها": "catalog",
    "مدیریت کالاها": "catalog",
    "واحدهای اندازه‌گیری": "catalog",
    "انبارها": "warehouse",
    "انبارها و حساب‌های بانکی": "finance",
    "موجودی کلی انبار": "inventory",
    "ثبت محموله امانی": "consignment",
    "فهرست محموله‌ها": "consignment",
    "عودت بار": "consignment",
    "فاکتور خرید": "purchases",
    "برگشت از خرید": "purchases",
    "فهرست خریدها": "purchases",
    "فاکتور فروش": "sales",
    "ارسال نمونه کالا": "sales",
    "پیش‌فاکتور فروش": "sales",
    "برگشت از فروش": "sales",
    "حواله تحویل": "sales",
    "پیگیری وضعیت تحویل کالا": "sales",
    "فهرست فروش‌ها": "sales",
    "رتبه‌بندی و عملکرد مشتریان": "customer_club",
    "باشگاه مشتریان": "customer_club",
    "ربات مشتریان بله": "customer_club",
    "دفتر حق‌العمل و عملکرد صاحبان بار": "commission",
    "مدیریت واسطه‌گر و پورسانت": "commission",
    "حساب صاحبان بار": "commission",
    "حساب تأمین‌کنندگان": "finance",
    "دفتر حساب خریدار": "finance",
    "صندوق‌ها و حساب‌های بانکی": "finance",
    # Distinct operational routes inside the same licensed finance module.
    # Missing entries fail closed in enforced installations and hide menus.
    "عملیات بانک": "finance",
    "تطبیق حساب بانکی": "bank_reconciliation",
    "عملیات چک": "finance",
    "استعلام‌های چک صیادی": "cheque_inquiry",
    "استعلامات آنلاین": "cheque_inquiry",
    "دریافت": "finance",
    "پرداخت": "finance",
    "سایر هزینه‌ها": "finance",
    "دریافت وجه": "finance",
    "پرداخت وجه": "finance",
    "اسناد حسابداری": "finance",
    "گردش مالی فاکتورها": "finance",
    "چک‌ها": "finance",
    "گزارش صندوق‌ها و حساب‌های بانکی": "finance",
    "فهرست صندوق‌ها و حساب‌های بانکی": "finance",
    "گزارش گردش صندوق و حساب‌های بانکی": "finance",
    "خلاصه وضعیت صندوق‌ها و بانک‌ها": "finance",
    "گزارش مالی": "finance",
    "تنظیمات مالیاتی": "tax",
    "گزارش فصلی مالیات بر ارزش افزوده": "tax",
    "تنظیمات پیام‌رسان بله": "bale",
    "صف پیام‌های خروجی": "bale",
    "گزارش ارسال‌ها": "bale",
    "گزارش فروش": "sales",
    "گزارش خرید": "purchases",
    "گزارش موجودی": "inventory",
    "گزارش محموله‌ها": "consignment",
    "گزارش محموله‌ها و صاحبان بار": "consignment",
    "گزارش موجودی انبار": "inventory",
    "گزارش ورود و خروج کالا": "inventory",
    "گزارش خرید و فروش": "advanced_reports",
    "گزارش عودت‌ها": "advanced_reports",
    "گزارش حواله‌های تحویل": "sales",
    "گزارش گردش کالا": "inventory",
    "گزارش صورتحساب اشخاص": "finance",
    "گزارش اسناد دریافتی": "finance",
    "گزارش اسناد پرداختی": "finance",
    "گزارش اسناد در جریان وصول": "finance",
    "گزارش اسناد دریافتی و پرداختی": "finance",
    "گزارش بانک": "finance",
    "گزارش تراز سود و زیان": "finance",
    "گزارش تراز کل": "finance",
    "گزارش تراز کالاها": "inventory",
    "ورود گروهی اطلاعات": "core",
}

# Bale's settings and messaging workflow require the Bale grant itself.
# ALMAS Connect is a separate optional connector module, not a prerequisite for
# sending/receiving messages through a licensed business Bale bot.
PAGE_REQUIRED_MODULES = {
    "تنظیمات پیام‌رسان بله": ("bale",),
    "صف پیام‌های خروجی": ("bale",),
    "گزارش ارسال‌ها": ("bale",),
    "گزارش مدیریتی بله": ("bale", "bale_management_reports"),
}

READ_METHOD_PREFIXES = (
    "get_", "list_", "find_", "search_", "read_", "load_", "fetch_",
    "preview_", "calculate_", "validate_", "is_", "has_", "can_",
    "resolve_", "snapshot_", "history_", "available_", "export_",
    "build_report", "report_", "lookup_",
)


def _utc_now():
    return datetime.now(timezone.utc)


def _parse_utc(value, field_name):
    if not isinstance(value, str) or not value.strip():
        raise LicenseFormatError("فیلد زمان {} معتبر نیست.".format(field_name))
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise LicenseFormatError("قالب زمان {} معتبر نیست.".format(field_name))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise LicenseFormatError("زمان {} باید منطقه زمانی داشته باشد.".format(field_name))
    return parsed.astimezone(timezone.utc)


def canonical_json(payload):
    """Stable UTF-8 representation shared by the offline issuer and client."""
    try:
        return json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise LicenseFormatError("محتوای مجوز قابل تبدیل به قالب استاندارد نیست.")


def _b64url_encode(value):
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _b64url_decode(value):
    if not isinstance(value, str) or not re.match(r"^[A-Za-z0-9_-]+$", value):
        raise LicenseFormatError("کد مجوز قالب معتبر ندارد.")
    try:
        return base64.urlsafe_b64decode(value + ("=" * ((4 - len(value) % 4) % 4)))
    except Exception:
        raise LicenseFormatError("کد مجوز قابل خواندن نیست.")


def encode_signed_token(payload, signature):
    """Encode a pre-signed payload. Signing itself belongs only to ALMAS issuer."""
    return "{}.{}.{}".format(TOKEN_PREFIX, _b64url_encode(canonical_json(payload)), _b64url_encode(signature))


def _verify_rsa_sha256_pkcs1v15(message, signature, public_key):
    if not isinstance(public_key, dict):
        raise LicenseSignatureError("کلید عمومی اعتبارسنجی تنظیم نشده است.")
    try:
        modulus = int(str(public_key["modulus_hex"]), 16)
        exponent = int(public_key.get("exponent", 65537))
    except (KeyError, TypeError, ValueError):
        raise LicenseSignatureError("کلید عمومی اعتبارسنجی معتبر نیست.")
    if modulus.bit_length() < 2048 or exponent < 3 or exponent % 2 == 0:
        raise LicenseSignatureError("اندازه یا ساختار کلید عمومی امن نیست.")
    key_size = (modulus.bit_length() + 7) // 8
    if len(signature) != key_size:
        raise LicenseSignatureError("امضای دیجیتال طول معتبر ندارد.")
    signature_int = int.from_bytes(signature, "big")
    if signature_int >= modulus:
        raise LicenseSignatureError("امضای دیجیتال معتبر نیست.")
    encoded = pow(signature_int, exponent, modulus).to_bytes(key_size, "big")
    digest_info_prefix = bytes.fromhex("3031300d060960864801650304020105000420")
    digest_info = digest_info_prefix + hashlib.sha256(message).digest()
    padding_length = key_size - len(digest_info) - 3
    if padding_length < 8:
        raise LicenseSignatureError("کلید عمومی برای الگوریتم امضا کوچک است.")
    expected = b"\x00\x01" + (b"\xff" * padding_length) + b"\x00" + digest_info
    if not hmac.compare_digest(encoded, expected):
        raise LicenseSignatureError("امضای دیجیتال مجوز صحیح نیست.")
    return True


def _mgf1_sha256(seed, length):
    """MGF1 using SHA-256, used by RSA-PSS issuer-token verification."""
    output = bytearray()
    counter = 0
    while len(output) < length:
        output.extend(hashlib.sha256(seed + counter.to_bytes(4, "big")).digest())
        counter += 1
    return bytes(output[:length])


def _verify_rsa_pss_sha256(message, signature, public_key):
    """Verify RSA-PSS/SHA-256 (32-byte salt) without adding a runtime dependency."""
    if not isinstance(public_key, dict):
        raise LicenseSignatureError("کلید عمومی اعتبارسنجی تنظیم نشده است.")
    try:
        modulus = int(str(public_key["modulus_hex"]), 16)
        exponent = int(public_key.get("exponent", 65537))
    except (KeyError, TypeError, ValueError):
        raise LicenseSignatureError("کلید عمومی اعتبارسنجی معتبر نیست.")
    if modulus.bit_length() < 2048 or exponent < 3 or exponent % 2 == 0:
        raise LicenseSignatureError("اندازه یا ساختار کلید عمومی امن نیست.")
    key_size = (modulus.bit_length() + 7) // 8
    if len(signature) != key_size:
        raise LicenseSignatureError("امضای دیجیتال طول معتبر ندارد.")
    signature_int = int.from_bytes(signature, "big")
    if signature_int >= modulus:
        raise LicenseSignatureError("امضای دیجیتال معتبر نیست.")
    em_bits = modulus.bit_length() - 1
    em_len = (em_bits + 7) // 8
    if em_len != key_size:
        raise LicenseSignatureError("اندازهٔ پیام امضاشده با RSA-PSS پشتیبانی نمی‌شود.")
    encoded = pow(signature_int, exponent, modulus).to_bytes(em_len, "big")
    hash_len = 32
    if em_len < hash_len + hash_len + 2 or encoded[-1] != 0xBC:
        raise LicenseSignatureError("امضای دیجیتال مجوز معتبر نیست.")
    masked_db = encoded[:em_len - hash_len - 1]
    h_value = encoded[em_len - hash_len - 1:-1]
    unused_bits = 8 * em_len - em_bits
    if unused_bits and (masked_db[0] >> (8 - unused_bits)) != 0:
        raise LicenseSignatureError("امضای دیجیتال مجوز معتبر نیست.")
    db_mask = _mgf1_sha256(h_value, len(masked_db))
    database = bytearray(a ^ b for a, b in zip(masked_db, db_mask))
    if unused_bits:
        database[0] &= (0xFF >> unused_bits)
    salt_len = hash_len
    ps_len = em_len - hash_len - salt_len - 2
    if ps_len < 0 or database[:ps_len] != (b"\x00" * ps_len) or database[ps_len:ps_len + 1] != b"\x01":
        raise LicenseSignatureError("امضای دیجیتال مجوز معتبر نیست.")
    salt = bytes(database[-salt_len:])
    message_hash = hashlib.sha256(message).digest()
    expected_hash = hashlib.sha256((b"\x00" * 8) + message_hash + salt).digest()
    if not hmac.compare_digest(h_value, expected_hash):
        raise LicenseSignatureError("امضای دیجیتال مجوز صحیح نیست.")
    return True


def _select_license_public_key(public_key, key_id, token_prefix):
    """Select a previously loaded/pinned issuer key by signed key ID."""
    if isinstance(public_key, dict) and isinstance(public_key.get("keys"), list):
        candidates = [entry for entry in public_key["keys"]
                      if isinstance(entry, dict) and entry.get("key_id") == key_id
                      and entry.get("status") in ("active", "verify_only")]
        if len(candidates) == 1:
            return candidates[0]
        if token_prefix == TOKEN_PREFIX and isinstance(public_key.get("legacy_public_key"), dict):
            return public_key["legacy_public_key"]
        raise LicenseSignatureError(
            "کلید صادرکنندهٔ این مجوز در حلقهٔ کلیدهای معتبر پیدا نشد. "
            "در نسخهٔ آزمایشی، لایسنس منیجر را روی همین رایانه باز و کلید امضا را بررسی کن."
        )
    if isinstance(public_key, dict):
        expected = public_key.get("key_id")
        if expected and key_id and expected != key_id:
            details = (
                "شناسهٔ کلید تثبیت‌شده در برنامه: {}؛ شناسهٔ کلید داخل مجوز: {}."
            ).format(expected, key_id)
            if (token_prefix == ISSUER_TOKEN_PREFIX and
                    str(os.environ.get("ALMAS_LICENSE_ISSUER_DEVELOPMENT_LINK") or "").strip() == "1"):
                raise LicenseSignatureError(
                    "کلید صادرکنندهٔ فایل مجوز در این نسخهٔ آزمایشی بارگذاری نشده یا با آن مطابقت ندارد. "
                    + details + " برای آزمون توسعه‌ای، از مدیر مجوز گزینهٔ «خروجی حلقه خام (داخلی)» را بگیر، "
                    "فایل عمومی را روی همین رایانه با INSTALL_ISSUER_PUBLIC_KEYRING_FOR_TEST.bat نصب کن "
                    "و برنامه را با RUN_RASME.bat اجرا کن. این روش فقط برای نسخهٔ توسعه‌ای است؛ "
                    "بررسی امضا را غیرفعال نکن و کلید خصوصی را منتقل نکن."
                )
            raise LicenseSignatureError(
                "کلید عمومی تثبیت‌شده در این نسخه با کلید صادرکنندهٔ فایل مجوز یکسان نیست. "
                + details + " باید نسخهٔ مشتری با کلید عمومی صادرکنندهٔ مورداعتماد ساخته شود؛ "
                "افزودن یک حلقهٔ کلید خام به نسخهٔ تجاری راه‌حل امنی نیست."
            )
    return public_key


def _module_closure(module_codes):
    result = set()
    pending = list(module_codes)
    while pending:
        code = pending.pop()
        if code not in MODULE_CATALOG:
            raise LicenseFormatError("شناسه ماژول در مجوز شناخته‌شده نیست: {}".format(code))
        if code in result:
            continue
        result.add(code)
        pending.extend(MODULE_CATALOG[code]["dependencies"])
    result.add("core")
    return result


class LicenseVerifier(object):
    """Verifies signed licenses without network access or third-party packages."""

    def __init__(self, public_key, product_id, device_id, clock=None):
        self.public_key = public_key
        self.product_id = str(product_id)
        self.device_id = str(device_id)
        self.clock = clock or _utc_now

    def verify_token(self, token):
        if not isinstance(token, str) or len(token) > TOKEN_MAX_LENGTH:
            raise LicenseFormatError("طول کد مجوز معتبر نیست.")
        parts = token.split(".")
        if len(parts) != 3 or parts[0] not in (TOKEN_PREFIX, ISSUER_TOKEN_PREFIX):
            raise LicenseFormatError(
                "نسخه یا قالب کد مجوز شناخته‌شده نیست. فایل خروجی لایسنس منیجر باید با این نسخه سازگار باشد."
            )
        token_prefix = parts[0]
        raw_payload = _b64url_decode(parts[1])
        signature = _b64url_decode(parts[2])
        if len(raw_payload) > 16384:
            raise LicenseFormatError("اطلاعات مجوز بیش از حد مجاز است.")
        # The unverified key ID is used only to select among keys already loaded
        # from a validated development issuer ring or an embedded release key.
        try:
            candidate = json.loads(raw_payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise LicenseFormatError("اطلاعات امضاشده مجوز قابل خواندن نیست.")
        if not isinstance(candidate, dict):
            raise LicenseFormatError("ساختار اطلاعات امضاشده مجوز نامعتبر است.")
        key = _select_license_public_key(self.public_key, candidate.get("key_id"), token_prefix)
        if token_prefix == ISSUER_TOKEN_PREFIX:
            _verify_rsa_pss_sha256(raw_payload, signature, key)
        else:
            _verify_rsa_sha256_pkcs1v15(raw_payload, signature, key)
        payload = candidate
        if canonical_json(payload) != raw_payload:
            raise LicenseFormatError("قالب اطلاعات مجوز استاندارد یا یکتا نیست.")
        self._validate_payload(payload)
        return payload

    def _validate_payload(self, payload):
        required = (
            "schema_version", "product_id", "license_id", "organization_id",
            "device_id", "license_type", "issued_at", "not_before",
            "expires_at", "modules", "base_license_id",
        )
        for field in required:
            if field not in payload:
                raise LicenseFormatError("اطلاعات مجوز ناقص است: {}".format(field))
        if payload["schema_version"] != LICENSE_SCHEMA_VERSION:
            raise LicenseFormatError("نسخه ساختار مجوز پشتیبانی نمی‌شود.")
        if payload["product_id"] != self.product_id:
            raise LicenseProductError("این کد برای محصول دیگری صادر شده است.")
        if payload["device_id"] != self.device_id:
            raise LicenseDeviceError("این کد برای دستگاه دیگری صادر شده است.")
        for field in ("license_id", "organization_id"):
            if not isinstance(payload[field], str) or not payload[field].strip():
                raise LicenseFormatError("شناسه مجوز یا کسب‌وکار معتبر نیست.")
        # Multi-computer licenses still deliver one device-bound token per PC.
        # The signed group/seat fields are backward-compatible and optional for
        # old issued licenses; when present they must appear as a valid pair.
        has_group = "license_group_id" in payload
        has_device_limit = "device_limit" in payload
        if has_group != has_device_limit:
            raise LicenseFormatError("اطلاعات گروه مجوز و تعداد رایانه‌های مجاز ناقص است.")
        if has_group:
            group_id = payload.get("license_group_id")
            if not isinstance(group_id, str) or not re.fullmatch(r"[0-9a-f]{32}", group_id):
                raise LicenseFormatError("شناسه گروه مجوز نامعتبر است.")
            device_limit = payload.get("device_limit")
            if isinstance(device_limit, bool) or not isinstance(device_limit, int) or not 1 <= device_limit <= 64:
                raise LicenseFormatError("تعداد رایانه‌های مجاز باید بین ۱ تا ۶۴ باشد.")
        kind = payload["license_type"]
        if kind not in ("perpetual", "subscription", "trial", "addon"):
            raise LicenseFormatError("نوع مجوز شناخته‌شده نیست.")
        if (not isinstance(payload["modules"], list) or not payload["modules"]
                or not all(isinstance(item, str) for item in payload["modules"])):
            raise LicenseFormatError("فهرست ماژول‌های مجاز خالی یا نامعتبر است.")
        if len(payload["modules"]) != len(set(payload["modules"])):
            raise LicenseFormatError("یک ماژول در مجوز تکرار شده است.")
        # Standard perpetual/subscription/trial licenses grant exactly the modules
        # listed in the signed payload. Older signed add-on tokens remain readable
        # for backward compatibility, but new selected modules no longer require a
        # separate add-on license. Signature, product, device, and time checks above
        # and below remain mandatory. Restrict only legacy add-on tokens to one
        # independently licensed communication module.
        independent = {"almas_connect", "bale", "identity_verification", "cheque_inquiry"}
        granted = set(payload["modules"])
        if kind == "addon" and len(granted.intersection(independent)) > 1:
            raise LicenseFormatError("مجوز افزایشی قدیمی نمی‌تواند چند قابلیت ارتباطی مستقل را هم‌زمان فعال کند.")
        _module_closure(payload["modules"])
        issued = _parse_utc(payload["issued_at"], "صدور")
        not_before = _parse_utc(payload["not_before"], "شروع اعتبار")
        if not_before < issued:
            raise LicenseFormatError("تاریخ شروع اعتبار نمی‌تواند قبل از تاریخ صدور باشد.")
        expires = payload["expires_at"]
        if kind == "perpetual" and expires is not None:
            raise LicenseFormatError("مجوز دائمی نباید تاریخ انقضا داشته باشد.")
        if kind in ("subscription", "trial") and expires is None:
            raise LicenseFormatError("مجوز اشتراکی یا آزمایشی باید تاریخ انقضا داشته باشد.")
        if expires is not None:
            expires_at = _parse_utc(expires, "انقضا")
            if expires_at <= not_before:
                raise LicenseFormatError("تاریخ انقضا باید بعد از شروع اعتبار باشد.")
        base_id = payload["base_license_id"]
        if kind == "addon" and (not isinstance(base_id, str) or not base_id.strip()):
            raise LicenseFormatError("مجوز افزایشی باید به مجوز پایه متصل باشد.")
        if kind != "addon" and base_id is not None:
            raise LicenseFormatError("مجوز پایه نباید شناسه مجوز مادر داشته باشد.")
        now = self.clock().astimezone(timezone.utc)
        if now < not_before:
            raise LicenseStateError("زمان شروع اعتبار این مجوز هنوز فرا نرسیده است.")


class LicenseEvaluation(object):
    def __init__(self, status, module_states=None, organization_id="", license_type="", expires_at=None, errors=(), menu_module_states=None, next_expiry_at=None, days_remaining=None):
        self.status = status
        # module_states includes dependency capabilities needed internally by
        # an explicitly licensed product module.
        self.module_states = dict(module_states or {})
        # menu_module_states contains only modules granted by a signed token.
        # Technical dependencies never reveal their own menu by implication.
        self.menu_module_states = dict(menu_module_states if menu_module_states is not None else (module_states or {}))
        self.organization_id = organization_id
        self.license_type = license_type
        self.expires_at = expires_at
        # Earliest future expiry across the signed bundle. This lets the cache
        # expire exactly at a grant boundary rather than retaining stale access.
        self.next_expiry_at = next_expiry_at

        self.days_remaining = days_remaining
        self.errors = tuple(errors)

    def module_state(self, module_code):
        if self.status in ("transfer_locked", "transfer_state_error"):
            if module_code == "core":
                return "readonly"
            return "disabled"
        if module_code == "core":
            return "active"
        return self.module_states.get(module_code, "disabled")

    def allows(self, module_code, action="view"):
        return self._allows_state(self.module_state(module_code), action)

    def allows_menu_module(self, module_code, action="view"):
        if self.status in ("transfer_locked", "transfer_state_error"):
            return module_code == "core" and self._allows_state("readonly", action)
        if module_code == "core":
            return True
        return self._allows_state(self.menu_module_states.get(module_code, "disabled"), action)

    @staticmethod
    def _allows_state(state, action):
        if state == "active":
            return True
        if state == "readonly":
            return action in ("view", "read", "report", "print", "export", "backup_export")
        return False


class LicenseBundleEvaluator(object):
    """Combines one base license and signed additive module grants."""

    def __init__(self, verifier):
        self.verifier = verifier

    def evaluate(self, tokens):
        if not tokens:
            return LicenseEvaluation("unlicensed", {"core": "active"}, errors=("مجوز پایه نصب نشده است.",))
        payloads = [self.verifier.verify_token(token) for token in tokens]
        license_ids = [item["license_id"] for item in payloads]
        if len(license_ids) != len(set(license_ids)):
            raise LicenseFormatError("یک مجوز بیش از یک بار در بسته ثبت شده است.")
        bases = [item for item in payloads if item["license_type"] != "addon"]
        addons = [item for item in payloads if item["license_type"] == "addon"]
        if len(bases) != 1:
            raise LicenseFormatError("بسته مجوز باید دقیقاً یک مجوز پایه داشته باشد.")
        base = bases[0]
        for addon in addons:
            if addon["base_license_id"] != base["license_id"]:
                raise LicenseFormatError("مجوز افزایشی به مجوز پایه همین مشتری متصل نیست.")
            if addon["organization_id"] != base["organization_id"] or addon["device_id"] != base["device_id"]:
                raise LicenseFormatError("شناسه کسب‌وکار یا دستگاه در مجوز افزایشی متفاوت است.")
            if base["license_type"] != "perpetual":
                base_expiry = _parse_utc(base["expires_at"], "انقضا")
                if addon["expires_at"] is None or _parse_utc(addon["expires_at"], "انقضا") > base_expiry:
                    raise LicenseFormatError("اعتبار ماژول افزایشی نمی‌تواند از مجوز پایه بیشتر باشد.")
        now = self.verifier.clock().astimezone(timezone.utc)

        base_expiry = (_parse_utc(base["expires_at"], "انقضا")
                       if base.get("expires_at") is not None else None)
        days_remaining = None
        if base_expiry is not None:
            seconds_remaining = (base_expiry - now).total_seconds()
            days_remaining = max(0, int(math.ceil(seconds_remaining / 86400.0)))
        grant_list = [base] + addons
        parsed_expiries = [
            _parse_utc(grant["expires_at"], "انقضا")
            for grant in grant_list if grant.get("expires_at") is not None
        ]
        future_expiries = [value for value in parsed_expiries if value > now]
        next_expiry_at = min(future_expiries) if future_expiries else None
        base_active = base["expires_at"] is None or now < _parse_utc(base["expires_at"], "انقضا")
        any_expired = any(value <= now for value in parsed_expiries)
        states = {"core": "active"}
        menu_states = {"core": "active"}
        for grant in grant_list:
            grant_active = grant["expires_at"] is None or now < _parse_utc(grant["expires_at"], "انقضا")
            # Hard cutoff: an expired base or add-on cannot retain even read-only
            # access to the grant's modules. Core remains available for renewal,
            # license diagnostics, and safe data/backup administration.
            grant_state = "active" if base_active and grant_active else "disabled"
            for module in _module_closure(grant["modules"]):
                if module == "core":
                    continue
                current = states.get(module, "disabled")
                if current != "active":
                    states[module] = grant_state
            for module in grant["modules"]:
                if module == "core":
                    continue
                current = menu_states.get(module, "disabled")
                if current != "active":
                    menu_states[module] = grant_state
        if not base_active:
            status = "expired_locked"
        elif any_expired:
            status = "partially_expired_locked"
        else:
            status = "active"
        return LicenseEvaluation(
            status, states, organization_id=base["organization_id"],
            license_type=base["license_type"], expires_at=base["expires_at"],
            menu_module_states=menu_states, next_expiry_at=next_expiry_at, days_remaining=days_remaining
        )


class LicenseStore(object):
    """Atomic local storage for signed tokens; contents are not secret keys."""

    def __init__(self, path):
        self.path = os.path.abspath(str(path))

    def read_tokens(self):
        if not os.path.exists(self.path):
            return []
        try:
            with open(self.path, "r", encoding="utf-8") as stream:
                document = json.load(stream)
        except (IOError, ValueError):
            raise LicenseFormatError("فایل مجوز قابل خواندن نیست یا آسیب دیده است.")
        if not isinstance(document, dict) or document.get("format") != 1:
            raise LicenseFormatError("ساختار فایل مجوز معتبر نیست.")
        tokens = document.get("tokens")
        if not isinstance(tokens, list) or not all(isinstance(item, str) for item in tokens):
            raise LicenseFormatError("فهرست کدهای فعال‌سازی معتبر نیست.")
        return tokens

    def write_tokens(self, tokens):
        folder = os.path.dirname(self.path)
        if not os.path.isdir(folder):
            os.makedirs(folder)
        document = {"format": 1, "tokens": list(tokens)}
        data = json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
        descriptor, temporary = tempfile.mkstemp(prefix=".license-", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.chmod(temporary, 0o600)
            except OSError:
                pass
            os.replace(temporary, self.path)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise


class DeviceIdentity(object):
    """Returns a product-scoped hash of a stable local machine identifier."""

    @staticmethod
    def _machine_material():
        if os.name == "nt":
            try:
                import winreg
                key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography")
                try:
                    value, _kind = winreg.QueryValueEx(key, "MachineGuid")
                finally:
                    winreg.CloseKey(key)
                if value:
                    return "windows-machine-guid:" + str(value)
            except Exception:
                pass
        for path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            try:
                with open(path, "r", encoding="ascii") as stream:
                    value = stream.read().strip()
                if value:
                    return "machine-id:" + value
            except (IOError, OSError):
                pass
        # Weak fallback is explicit so production builds may reject it.
        return "hostname-fallback:" + platform.node() + ":" + platform.machine()

    @classmethod
    def fingerprint(cls, product_id):
        material = cls._machine_material().encode("utf-8", "replace")
        digest = hashlib.sha256(b"ALMAS-DEVICE-ID-v1\x00" + str(product_id).encode("utf-8") + b"\x00" + material).hexdigest()
        return digest


class LicenseService(object):
    """Load, validate and install base/add-on signed licenses."""

    def __init__(self, product_id, device_id, store, public_key=None, enforcement_enabled=False, clock=None,
                 development_independent_modules_open=False):
        self.product_id = str(product_id)
        self.device_id = str(device_id)
        self.store = store
        self.public_key = public_key
        self.enforcement_enabled = bool(enforcement_enabled)
        self.development_independent_modules_open = bool(development_independent_modules_open)
        self.clock = clock or _utc_now
        self._evaluation = None
        self._evaluation_at = None

    def _clock_guard_evaluation(self, now=None):
        """Persist a monotonic wall-clock watermark for commercial license checks.

        Fake stores and in-memory test doubles without a writable path remain
        supported. A rollback or damaged watermark fails closed for licensed
        modules while keeping the core available to inspect/export data.
        """
        store_path = getattr(self.store, "path", None)
        if not store_path:
            return None
        now = (now or self.clock()).astimezone(timezone.utc)
        state_path = os.path.join(os.path.dirname(os.path.abspath(store_path)), "license_clock_state.json")
        last_seen = None
        try:
            with open(state_path, "r", encoding="utf-8") as handle:
                state = json.load(handle)
            if not isinstance(state, dict):
                raise ValueError("bad clock state")
            value = state.get("last_seen_utc")
            if value:
                last_seen = _parse_utc(value, "آخرین زمان ثبت‌شده")
        except FileNotFoundError:
            last_seen = None
        except (OSError, ValueError, TypeError, LicenseError):
            return LicenseEvaluation(
                "clock_state_error", {"core": "active"},
                errors=("پروندهٔ کنترل ساعت مجوز قابل اعتماد نیست؛ ماژول‌های تجاری تا بازیابی وضعیت فقط‌خواندنی هستند.",),
            )

        # Permit a small clock synchronization correction, but not a meaningful
        # rollback. Never overwrite the high-water mark with an older timestamp.
        if last_seen is not None and now < last_seen - timedelta(seconds=30):
            return LicenseEvaluation(
                "clock_rollback_locked", {"core": "active"},
                errors=("ساعت رایانه نسبت به آخرین زمان ثبت‌شده عقب رفته است؛ برای جلوگیری از فعال‌شدن دوبارهٔ مجوز منقضی، ماژول‌های تجاری قفل شدند. ساعت را اصلاح کنید و با پشتیبانی تماس بگیرید.",),
            )
        should_write = last_seen is None or now > last_seen + timedelta(seconds=60)
        if should_write:
            try:
                folder = os.path.dirname(state_path)
                if not os.path.isdir(folder):
                    os.makedirs(folder)
                descriptor, temporary = tempfile.mkstemp(prefix=".license-clock-", suffix=".tmp", dir=folder)
                try:
                    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                        json.dump({"format": 1, "last_seen_utc": now.isoformat()}, handle,
                                  ensure_ascii=False, sort_keys=True)
                        handle.flush()
                        os.fsync(handle.fileno())
                    try:
                        os.chmod(temporary, 0o600)
                    except OSError:
                        pass
                    os.replace(temporary, state_path)
                except Exception:
                    try:
                        os.unlink(temporary)
                    except OSError:
                        pass
                    raise
            except OSError:
                return LicenseEvaluation(
                    "clock_state_error", {"core": "active"},
                    errors=("ذخیرهٔ آخرین زمان مجوز ممکن نیست؛ ماژول‌های تجاری تا اصلاح دسترسی فایل قفل می‌مانند.",),
                )
        return None

    def _transfer_lock_evaluation(self):
        """Transfer lock must win over ordinary/dev license shortcuts."""
        try:
            from rasme_shared_core.license_transfer import read_transfer_state, transfer_state_to_evaluation
            store_path = getattr(self.store, "path", None)
            if not store_path:
                return None
            folder = os.path.dirname(os.path.abspath(store_path))
            state = read_transfer_state(folder)
            if state:
                return transfer_state_to_evaluation(state)
            return None
        except Exception as exc:
            return LicenseEvaluation(
                "transfer_state_error", {"core": "readonly"},
                errors=("پروندهٔ وضعیت انتقال مجوز قابل اعتماد نیست؛ عملیات تغییردهنده متوقف شد. "
                        "با پشتیبانی تماس بگیرید. ({})".format(type(exc).__name__),),
            )

    def evaluate(self, refresh=False):
        transfer_evaluation = self._transfer_lock_evaluation()
        if transfer_evaluation is not None:
            self._evaluation = transfer_evaluation
            self._evaluation_at = self.clock().astimezone(timezone.utc)
            return transfer_evaluation
        if not self.enforcement_enabled:
            # Development builds may explicitly open every paid module for
            # full feature testing. Commercial builds enable enforcement and
            # return to the independent signed add-on checks below.
            open_modules = {key: "active" for key in MODULE_CATALOG}
            menu_modules = dict(open_modules)
            if not self.development_independent_modules_open:
                for code in INDEPENDENT_LICENSED_MODULES:
                    open_modules[code] = "disabled"
                    menu_modules[code] = "disabled"
            self._evaluation = LicenseEvaluation(
                "development_unlocked", open_modules, menu_module_states=menu_modules,
            )
            return self._evaluation
        if not self.public_key:
            self._evaluation = LicenseEvaluation("configuration_error", {"core": "active"}, errors=("کلید عمومی مجوز در نسخه محصول تنظیم نشده است.",))
            return self._evaluation
        now = self.clock().astimezone(timezone.utc)
        clock_block = self._clock_guard_evaluation(now)
        if clock_block is not None:
            self._evaluation = clock_block
            self._evaluation_at = now
            return clock_block
        if self._evaluation is not None and self._evaluation_at is not None and not refresh:
            age = (now - self._evaluation_at).total_seconds()
            boundary = getattr(self._evaluation, "next_expiry_at", None)
            before_expiry_boundary = boundary is None or now < boundary
            if age < 10 and before_expiry_boundary:
                return self._evaluation
        try:
            tokens = self.store.read_tokens()
            verifier = LicenseVerifier(self.public_key, self.product_id, self.device_id, self.clock)
            self._evaluation = LicenseBundleEvaluator(verifier).evaluate(tokens)
        except LicenseError as exc:
            self._evaluation = LicenseEvaluation("invalid", {"core": "active"}, errors=(str(exc),))
        self._evaluation_at = now
        return self._evaluation

    def installed_base_payload(self):
        """Return the verified installed base payload, or None when unconfigured/unlicensed."""
        if not self.public_key:
            return None
        tokens = self.store.read_tokens()
        if not tokens:
            return None
        verifier = LicenseVerifier(self.public_key, self.product_id, self.device_id, self.clock)
        payloads = [verifier.verify_token(item) for item in tokens]
        bases = [item for item in payloads if item["license_type"] != "addon"]
        if len(bases) != 1:
            raise LicenseFormatError("مجوز پایه نصب‌شده قابل تشخیص نیست.")
        return dict(bases[0])

    def installed_license_payloads(self):
        """Return verified payloads of every installed token (base first, then add-ons)."""
        if not self.public_key:
            return []
        tokens = self.store.read_tokens()
        verifier = LicenseVerifier(self.public_key, self.product_id, self.device_id, self.clock)
        payloads = [dict(verifier.verify_token(item)) for item in tokens]
        payloads.sort(key=lambda item: 1 if item.get("license_type") == "addon" else 0)
        return payloads

    def evaluate_signed_bundle(self):
        """Evaluate installed signed entitlements even when ordinary paid modules are in dev preview.

        This is used for communication add-ons that must never inherit the broad
        development preview switch. It validates signatures, product/device,
        validity dates, bundle relationships, and explicit menu grants.
        """
        if not self.public_key:
            return LicenseEvaluation(
                "configuration_error", {"core": "active"},
                errors=("کلید عمومی مجوز در این نسخه پیکربندی نشده است.",),
            )
        clock_block = self._clock_guard_evaluation(self.clock().astimezone(timezone.utc))
        if clock_block is not None:
            return clock_block
        try:
            tokens = self.store.read_tokens()
            verifier = LicenseVerifier(self.public_key, self.product_id, self.device_id, self.clock)
            return LicenseBundleEvaluator(verifier).evaluate(tokens)
        except LicenseError as exc:
            return LicenseEvaluation("invalid", {"core": "active"}, errors=(str(exc),))

    def install_token(self, token):
        if not self.public_key:
            raise LicenseSignatureError("ابزار اعتبارسنجی لایسنس هنوز در این نسخه پیکربندی نشده است.")
        clock_block = self._clock_guard_evaluation(self.clock().astimezone(timezone.utc))
        if clock_block is not None:
            raise LicenseStateError((clock_block.errors or ("کنترل زمان مجوز متوقف شده است.",))[0])
        verifier = LicenseVerifier(self.public_key, self.product_id, self.device_id, self.clock)
        payload = verifier.verify_token(token)
        # Do not let an already-expired token be installed as if activation
        # succeeded. Existing expired tokens are still parsed safely at startup,
        # but their entitlements are disabled by LicenseBundleEvaluator.
        if payload.get("expires_at") is not None:
            expiry = _parse_utc(payload["expires_at"], "انقضا")
            if self.clock().astimezone(timezone.utc) >= expiry:
                raise LicenseStateError("این کد مجوز منقضی شده است و قابل نصب نیست.")
        tokens = self.store.read_tokens()
        if payload["license_type"] == "addon":
            if not tokens:
                raise LicenseFormatError("ابتدا باید مجوز پایه نصب شود.")
            current = LicenseBundleEvaluator(verifier).evaluate(tokens)
            if current.status in ("invalid", "unlicensed", "configuration_error"):
                raise LicenseFormatError("مجوز پایه معتبر نیست.")
            existing = [verifier.verify_token(item) for item in tokens]
            bases = [item for item in existing if item["license_type"] != "addon"]
            if len(bases) != 1 or payload["base_license_id"] != bases[0]["license_id"]:
                raise LicenseFormatError("این کد افزایشی متعلق به مجوز پایه نصب‌شده نیست.")
            if payload["license_id"] in [item["license_id"] for item in existing]:
                return self.evaluate(refresh=True)
            tokens.append(token)
        else:
            if tokens:
                existing_payloads = [verifier.verify_token(item) for item in tokens]
                bases = [item for item in existing_payloads if item["license_type"] != "addon"]
                if len(bases) != 1:
                    raise LicenseFormatError("وضعیت مجوز پایه برای تمدید یا جایگزینی معتبر نیست.")
                old_base = bases[0]
                if token in tokens:
                    raise LicenseFormatError("این کد مجوز قبلاً نصب شده است.")
                # Allow trial->subscription/perpetual upgrades on the same
                # business/device/product; the signed identity must still match.
                if (payload["organization_id"] != old_base["organization_id"]
                        or payload["device_id"] != old_base["device_id"]
                        or payload["product_id"] != old_base["product_id"]
                        or payload["license_type"] == "addon"):
                    raise LicenseFormatError("مجوز جدید باید برای همان کسب‌وکار، محصول و رایانه صادر شده باشد؛ انتقال دستگاه مسیر جداگانه دارد.")
                addons = [item for item in tokens
                          if verifier.verify_token(item)["license_type"] == "addon"]
                if payload["license_id"] != old_base["license_id"] and addons:
                    raise LicenseFormatError("برای ارتقای شناسهٔ مجوز پایه، مجوزهای افزایشی فعلی باید با شناسهٔ جدید دوباره صادر شوند؛ هیچ مجوزی تغییر نکرد.")
                candidate = [token] + addons
                # Validate the entire replacement bundle before writing anything.
                LicenseBundleEvaluator(verifier).evaluate(candidate)
                tokens = candidate
            else:
                tokens = [token]
        LicenseBundleEvaluator(verifier).evaluate(tokens)
        self.store.write_tokens(tokens)
        return self.evaluate(refresh=True)


class ModuleAccessPolicy(object):
    """Combines product entitlements with existing employee RBAC checks."""

    def __init__(self, license_service=None, enforcement_enabled=False,
                 development_independent_modules_open=False, strict_signed_modules=(),
                 development_test_modules=(), development_ui_preview_all_modules=False,
                 development_live_bale_test=False):
        self.license_service = license_service
        self.enforcement_enabled = bool(enforcement_enabled)
        self.development_independent_modules_open = bool(development_independent_modules_open)
        self.strict_signed_modules = frozenset(strict_signed_modules or ())
        self.development_ui_preview_all_modules = bool(development_ui_preview_all_modules)
        # Never infer this grant from license data. Callers must pass the
        # build-policy flag that is true only for the explicit isolated dev
        # profile; commercial builds do not define that grant.
        self.development_live_bale_test = bool(development_live_bale_test)
        # A narrowly scoped test grant is injected only by an explicitly started
        # development build. It is never inferred from database settings and must
        # be omitted by commercial builds. Signed external-service add-ons are not
        # included in this local-module list.
        self.development_test_modules = frozenset(
            code for code in (development_test_modules or ())
            if code in MODULE_CATALOG and code != "core"
            and code not in self.strict_signed_modules
        )

    @staticmethod
    def _is_bale_development_target(module_code):
        return module_code in ("bale", "customer_club")

    def _development_bale_granted(self, module_code):
        return bool(self.development_live_bale_test and self._is_bale_development_target(module_code))

    def _license_state_blocks_development_overrides(self):
        """Fail closed for transfer locks even when developer preview is enabled."""
        if self.license_service is None:
            return False
        try:
            status = self.license_service.evaluate().status
        except Exception:
            return True
        if status in ("transfer_locked", "transfer_state_error"):
            return True
        if not self.enforcement_enabled:
            return False
        return status in (
            "expired_locked", "partially_expired_locked",
            "expired_read_only", "partially_expired_read_only",
            "clock_rollback_locked", "clock_state_error",
            "invalid", "configuration_error",
        )

    def _transfer_lock_allows(self, module_code, action):
        """Return None when normal policy applies; otherwise the transfer lock verdict."""
        if self.license_service is None:
            return None
        try:
            status = self.license_service.evaluate().status
        except Exception:
            return False
        if status not in ("transfer_locked", "transfer_state_error"):
            return None
        return module_code == "core" and action in ("view", "read", "report", "print", "export", "backup_export")

    def _signed_evaluation(self):
        evaluator = getattr(self.license_service, "evaluate_signed_bundle", None)
        if not callable(evaluator):
            return None
        try:
            return evaluator()
        except Exception:
            return None

    @classmethod
    def development_open(cls, independent_modules_open=False):
        return cls(None, enforcement_enabled=False,
                   development_independent_modules_open=independent_modules_open)

    def module_state(self, module_code):
        if module_code not in MODULE_CATALOG:
            return "disabled"
        if module_code != "core" and self._license_state_blocks_development_overrides():
            return "disabled"
        if self._development_bale_granted(module_code):
            return "active"
        if module_code in self.development_test_modules:
            return "active"
        if module_code in self.strict_signed_modules:
            evaluation = self._signed_evaluation()
            return evaluation.module_state(module_code) if evaluation is not None else "disabled"
        if not self.enforcement_enabled:
            if module_code in INDEPENDENT_LICENSED_MODULES and not self.development_independent_modules_open:
                return "disabled"
            return "active"
        if self.license_service is None:
            return "disabled"
        return self.license_service.evaluate().module_state(module_code)

    def allows_module(self, module_code, action="view"):
        if module_code not in MODULE_CATALOG:
            return False
        transfer_verdict = self._transfer_lock_allows(module_code, action)
        if transfer_verdict is not None:
            return transfer_verdict
        if module_code != "core" and self._license_state_blocks_development_overrides():
            return False
        if self._development_bale_granted(module_code):
            return True
        if module_code in self.development_test_modules:
            return True
        if module_code in self.strict_signed_modules:
            evaluation = self._signed_evaluation()
            return bool(evaluation and evaluation.allows(module_code, action))
        if not self.enforcement_enabled:
            return module_code not in INDEPENDENT_LICENSED_MODULES or self.development_independent_modules_open
        if self.license_service is None:
            return module_code == "core"
        # Revalidate the signed clock-bound grant before writes; view navigation
        # may use the last verified snapshot for responsiveness.
        evaluation = self.license_service.evaluate(refresh=(action not in ("view", "read", "report", "print", "export", "backup_export")))
        return evaluation.allows(module_code, action)

    def allows_page(self, page_name, action="view"):
        # The all-menu preview is for visual QA, never an escape hatch around expiry.
        modules = PAGE_REQUIRED_MODULES.get(page_name)
        if modules is None:
            module = PAGE_MODULE_REQUIREMENTS.get(page_name)
            if module is None:
                # Fail closed for new or unmapped pages in enforced builds.
                return not self.enforcement_enabled
            modules = (module,)
        # In a development build only, allow navigation to every mapped page for
        # visual/behavioral review. This grants no service method permission:
        # ModuleGatedServiceProxy uses require_module/allows_module, not this path.
        if (action == "view" and self.development_ui_preview_all_modules
                and not self._license_state_blocks_development_overrides()
                and page_name in (set(PAGE_MODULE_REQUIREMENTS) | set(PAGE_REQUIRED_MODULES))):
            return True
        return self.allows_purchased_modules(modules, action)

    def allows_purchased_modules(self, module_codes, action="view"):
        codes = (module_codes,) if isinstance(module_codes, str) else tuple(module_codes or ())
        if not codes:
            return False
        return all(self.allows_purchased_module(code, action) for code in codes)

    def allows_purchased_module(self, module_code, action="view"):
        if module_code not in MODULE_CATALOG:
            return False
        transfer_verdict = self._transfer_lock_allows(module_code, action)
        if transfer_verdict is not None:
            return transfer_verdict
        if module_code != "core" and self._license_state_blocks_development_overrides():
            return False
        if self._development_bale_granted(module_code):
            return True
        if module_code in self.development_test_modules:
            return True
        if module_code in self.strict_signed_modules:
            evaluation = self._signed_evaluation()
            return bool(evaluation and evaluation.allows_menu_module(module_code, action))
        if not self.enforcement_enabled:
            return module_code not in INDEPENDENT_LICENSED_MODULES or self.development_independent_modules_open
        if self.license_service is None:
            return module_code == "core"
        return self.license_service.evaluate(refresh=(action not in ("view", "read", "report", "print", "export", "backup_export"))).allows_menu_module(module_code, action)

    def require_module(self, module_code, action="write"):
        # A service dependency may be enabled by the signed dependency closure,
        # while its stand-alone page remains hidden unless directly purchased.
        if not self.allows_module(module_code, action):
            raise ModuleAccessError("مجوز استفاده از این بخش یا انجام این عملیات فعال نیست.")
        return True

    def require_modules(self, module_codes, action="write"):
        codes = (module_codes,) if isinstance(module_codes, str) else tuple(module_codes or ())
        if not self.allows_purchased_modules(codes, action):
            raise ModuleAccessError("مجوز مستقل زیرساخت ارتباطی و قابلیت پیام‌رسان فعال نیست.")
        return True


class ModuleGatedServiceProxy(object):
    """Guards every public service method with the commercial module license.

    Unknown method names are treated as writes (deny by default). Private
    attributes are intentionally inaccessible through the proxy.
    """

    def __init__(self, service, module_code, access_policy):
        object.__setattr__(self, "_service", service)
        object.__setattr__(self, "_module_code", module_code)
        object.__setattr__(self, "_access_policy", access_policy)

    def __getattr__(self, name):
        if name.startswith("_") or name in {"database", "connection", "_connection", "_database"}:
            raise AttributeError(name)
        service = object.__getattribute__(self, "_service")
        value = getattr(service, name)
        policy = object.__getattribute__(self, "_access_policy")
        module_code = object.__getattribute__(self, "_module_code")
        if not callable(value):
            # Nested service objects (for example, numbering helpers) inherit
            # the same module gate instead of leaking an unguarded service.
            if value.__class__.__name__.endswith("Service"):
                return ModuleGatedServiceProxy(value, module_code, policy)
            return value
        action = "read" if name.startswith(READ_METHOD_PREFIXES) else "write"

        def guarded(*args, **kwargs):
            if isinstance(module_code, (tuple, list, set)):
                policy.require_modules(module_code, action)
            else:
                policy.require_module(module_code, action)
            return value(*args, **kwargs)
        guarded.__name__ = name
        guarded.__doc__ = getattr(value, "__doc__", None)
        return guarded
