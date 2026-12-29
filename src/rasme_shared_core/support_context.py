# -*- coding: utf-8 -*-
"""Explicitly approved, minimal support context hand-off to ALMAS Service.

Only whitelisted business/application/license metadata is sent. No database
paths, hardware identifiers, financial records, credentials, tokens or keys are
accepted by this module.
"""
from __future__ import annotations

import json
import ssl
import socket
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Mapping, Optional
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

from rasme_kasebi_persian import __version__ as APP_VERSION

CONTEXT_SCHEMA = "ALMAS-SUPPORT/1"
# Current documented endpoint plus the previously used project endpoint.
# The secondary is attempted ONLY when the preferred endpoint cannot be reached
# at the transport/DNS/TLS layer. HTTP/application errors are never hidden by a
# second POST.
SUPPORT_CONTEXT_API_URL = "https://quiet-butterfly-d922.almas-service.workers.dev/api/support/context-link"
SUPPORT_CONTEXT_FALLBACK_API_URL = "https://quiet-butterfly-d922.fxmohammada.workers.dev/api/support/context-link"
SUPPORT_CONTEXT_API_URLS = (SUPPORT_CONTEXT_API_URL, SUPPORT_CONTEXT_FALLBACK_API_URL)
SUPPORT_BOT_USERNAME = "almas_servicebot"

_ALLOWED_LICENSE_TYPES = {
    "perpetual": "دائمی", "trial": "آزمایشی", "monthly": "ماهانه",
    "annual": "سالانه", "subscription": "اشتراکی", "addon": "افزونه",
}
_ALLOWED_LICENSE_STATUSES = {
    "active": "فعال", "valid": "فعال", "licensed": "فعال",
    "expired": "منقضی‌شده", "expired_read_only": "منقضی‌شده؛ فقط‌خواندنی",
    "partially_expired_read_only": "بخشی منقضی؛ برخی امکانات فقط‌خواندنی",
    "invalid": "نامعتبر", "unlicensed": "مجوز نصب نشده",
    "configuration_error": "خطای تنظیم مجوز", "readonly": "فقط‌خواندنی",
    "development_unlocked": "حالت توسعه",
}


def _clean(value: Any, limit: int = 180) -> str:
    if value is None:
        return ""
    text = str(value).replace("\x00", " ").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return " ".join(text.split())[:limit]


def _license_type(value: Any) -> str:
    raw = _clean(value, 40)
    return _ALLOWED_LICENSE_TYPES.get(raw, raw or "نامشخص")


def _license_status(value: Any) -> str:
    raw = _clean(value, 60)
    return _ALLOWED_LICENSE_STATUSES.get(raw, raw or "نامشخص")


def _modules(items: Optional[Iterable[Mapping[str, Any]]]) -> list:
    result = []
    for item in items or []:
        if not isinstance(item, Mapping):
            continue
        title = _clean(item.get("title"), 80)
        state = _clean(item.get("state"), 20).lower()
        if not title or state not in ("active", "readonly"):
            continue
        result.append({"title": title, "state": state})
        if len(result) >= 40:
            break
    return result


def build_support_context(
    *, software_version: str, business_name: str, login_username: str,
    login_display_name: str = "", license_type: str = "",
    license_status: str = "", license_expiry_jalali: str = "بدون انقضا",
    license_days_remaining: str = "نامشخص",
    modules: Optional[Iterable[Mapping[str, Any]]] = None,
    user_approved: bool = False,
) -> Dict[str, Any]:
    """Build the approved field allowlist. Fails closed unless user approves."""
    if user_approved is not True:
        raise ValueError("ارسال اطلاعات پشتیبانی بدون تأیید صریح کاربر مجاز نیست.")
    return {
        "schema": CONTEXT_SCHEMA,
        "product": "رسم کاسبی",
        "software_version": _clean(software_version, 40),
        "business_name": _clean(business_name, 120),
        "login_username": _clean(login_username, 80),
        "login_display_name": _clean(login_display_name, 80),
        "license_type": _license_type(license_type),
        "license_status": _license_status(license_status),
        "license_expiry_jalali": _clean(license_expiry_jalali or "بدون انقضا", 40),
        "license_days_remaining": _clean(license_days_remaining or "نامشخص", 40),
        "modules": _modules(modules),
        "user_approved": True,
        "consented_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def render_support_context_preview(context: Mapping[str, Any]) -> str:
    """Return a readable preview for the explicit-consent confirmation dialog."""
    if context.get("schema") != CONTEXT_SCHEMA or context.get("user_approved") is not True:
        raise ValueError("اطلاعات پشتیبانی معتبر نیست یا تأیید کاربر ثبت نشده است.")
    lines = [
        "اطلاعاتی که برای پشتیبانی ارسال می‌شود:",
        "نام بنگاه: {}".format(_clean(context.get("business_name"), 120) or "ثبت نشده"),
        "نام کاربر برنامه: {}".format(_clean(context.get("login_display_name"), 80) or "ثبت نشده"),
        "نام کاربری برنامه: {}".format(_clean(context.get("login_username"), 80) or "ثبت نشده"),
        "نسخه رسم کاسبی: {}".format(_clean(context.get("software_version"), 40) or "نامشخص"),
        "نوع مجوز: {}".format(_clean(context.get("license_type"), 40) or "نامشخص"),
        "وضعیت مجوز: {}".format(_clean(context.get("license_status"), 60) or "نامشخص"),
        "پایان اعتبار: {}".format(_clean(context.get("license_expiry_jalali"), 40) or "نامشخص"),
        "روزهای باقی‌مانده: {}".format(_clean(context.get("license_days_remaining"), 40) or "نامشخص"),
    ]
    modules = context.get("modules") or []
    if modules:
        lines.append("امکانات فعال/فقط‌خواندنی: {}".format(
            "، ".join("{} ({})".format(_clean(x.get("title"), 80),
                                     "فعال" if x.get("state") == "active" else "فقط‌خواندنی")
                      for x in modules if isinstance(x, Mapping))[:700]
        ))
    lines.extend([
        "",
        "پس از تأیید، یک کد یک‌بارمصرف و کوتاه‌مدت به سرویس پشتیبانی ارسال می‌شود.",
        "سپس بله باز می‌شود و با زدن دکمه شروع، اطلاعات به حساب بله شما متصل خواهد شد.",
        "پیوند یک‌بارمصرف را برای کسی نفرستید؛ هر حسابی که پیوند را باز کند و شروع را بزند، به این اطلاعات متصل می‌شود.",
        "پروفایل اتصال برای درخواست‌های جدید حداکثر ۳۰ روز نگهداری می‌شود و پس از آن خودکار حذف خواهد شد.",
        "اگر اطلاعات به یک درخواست ثبت‌شده پیوست شود، همان نسخه در تاریخچه آن درخواست باقی می‌ماند تا سوابق پشتیبانی ناقص نشود.",
        "با دستور /delete_support_info می‌توانید پروفایل ذخیره‌شده را زودتر حذف کنید؛ اطلاعات پیوست‌شده به درخواست‌های قبلی حذف نمی‌شود.",
        "رمز عبور، توکن، کلید خصوصی، شناسه دستگاه، مسیر یا فایل دیتابیس و اطلاعات مالی ارسال نمی‌شوند.",
    ])
    return "\n".join(lines)


def _network_failure_category(exc: BaseException) -> str:
    """Return a safe network failure category without exposing local details."""
    reason = getattr(exc, "reason", None) or exc
    text = str(reason or "").lower()
    if isinstance(reason, socket.gaierror) or any(part in text for part in (
            "name or service not known", "temporary failure in name resolution",
            "getaddrinfo failed", "nodename nor servname", "name resolution")):
        return "DNS"
    if isinstance(reason, ssl.SSLError) or any(part in text for part in (
            "certificate verify failed", "ssl", "tls", "certificate has expired")):
        return "TLS/گواهی HTTPS"
    if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in text or "timeout" in text:
        return "مهلت اتصال"
    if isinstance(reason, ConnectionRefusedError) or "connection refused" in text:
        return "رد اتصال"
    if isinstance(reason, ConnectionResetError) or "connection reset" in text:
        return "قطع اتصال"
    return "خطای شبکه"


def _http_error_message(exc: BaseException, endpoint_url: str) -> str:
    status = getattr(exc, "code", None)
    host = urlparse(endpoint_url).hostname or "سرور پشتیبانی"
    if status == 403:
        headers = getattr(exc, "headers", None) or getattr(exc, "hdrs", None)
        cf_ray = ""
        try:
            if headers:
                cf_ray_value = next((value for key, value in headers.items()
                                     if str(key).lower() == "cf-ray"), "")
                cf_ray = _clean(cf_ray_value, 80)
        except Exception:
            cf_ray = ""
        trace = " شناسه پیگیری Cloudflare: {}.".format(cf_ray) if cf_ray else ""
        return (
            "درخواست به سرویس پشتیبانی با خطای HTTP 403 رد شد؛ اطلاعات ارسال نشده است. "
            "باید مسیر عمومی POST /api/support/context-link در Cloudflare از قانون Access/WAF مسدودکنندهٔ کاربران عادی مستثنا باشد، "
            "در حالی که محدودیت نرخ Worker حفظ شود. میزبان: {}.{}".format(host, trace)
        )
    if status:
        return "سرور پشتیبانی پاسخ HTTP {} برگرداند؛ اطلاعات اتصال نشده است. میزبان: {}.".format(status, host)
    return "پاسخ سرور پشتیبانی نامعتبر بود؛ اطلاعات اتصال نشده است. میزبان: {}.".format(host)


def request_support_context_link(context: Mapping[str, Any], timeout: int = 15) -> str:
    """Send approved metadata and return a one-time Bale start URL.

    If DNS/TLS/connection setup fails on the current configured endpoint, try
    the one known legacy endpoint. Never retry a request after receiving an HTTP
    response, because the service may already have processed it.
    """
    if context.get("schema") != CONTEXT_SCHEMA or context.get("user_approved") is not True:
        raise ValueError("ارسال اطلاعات پشتیبانی بدون تأیید کاربر مجاز نیست.")
    payload = {
        "schema": CONTEXT_SCHEMA,
        "product": "رسم کاسبی",
        "user_approved": True,
        "software_version": _clean(context.get("software_version"), 40),
        "business_name": _clean(context.get("business_name"), 120),
        "login_username": _clean(context.get("login_username"), 80),
        "login_display_name": _clean(context.get("login_display_name"), 80),
        "license_type": _clean(context.get("license_type"), 40),
        "license_status": _clean(context.get("license_status"), 60),
        "license_expiry_jalali": _clean(context.get("license_expiry_jalali"), 40),
        "modules": _modules(context.get("modules")),
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    try:
        try:
            import certifi
            tls_context = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            tls_context = ssl.create_default_context()
    except Exception:
        raise RuntimeError("ساخت اتصال HTTPS امن برای سرویس پشتیبانی ممکن نشد.")

    network_failures = []
    raw = None
    chosen_url = ""
    for endpoint_url in SUPPORT_CONTEXT_API_URLS:
        request = Request(
            endpoint_url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "RasmeKasebi/{} ALMAS-Service-Support".format(APP_VERSION),
                "Cache-Control": "no-store",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=max(5, min(int(timeout), 30)), context=tls_context) as response:
                raw = response.read(16000).decode("utf-8", "replace")
                chosen_url = endpoint_url
            break
        except Exception as exc:
            status = getattr(exc, "code", None)
            if status:
                # An HTTP response means the host was reachable. Do not retry on
                # another hostname or risk creating a second pending connection.
                raise RuntimeError(_http_error_message(exc, endpoint_url))
            network_failures.append((endpoint_url, _network_failure_category(exc)))
            continue

    if raw is None:
        diagnostics = "؛ ".join(
            "{}: {}".format(urlparse(url).hostname or "سرور", category)
            for url, category in network_failures
        ) or "خطای شبکهٔ نامشخص"
        raise RuntimeError(
            "اتصال امن به سرور پشتیبانی برقرار نشد؛ اطلاعات ارسال نشده است. "
            "نشانی اصلی و نشانی سازگاری قبلی هر دو آزمایش شدند ({}). "
            "اینترنت، DNS، VPN/پراکسی، فایروال و دسترسی HTTPS را بررسی کنید.".format(diagnostics)
        )

    try:
        result = json.loads(raw)
    except ValueError:
        raise RuntimeError("پاسخ سرویس پشتیبانی قابل خواندن نبود.")
    if not isinstance(result, dict) or result.get("ok") is not True:
        code = result.get("error") if isinstance(result, dict) else None
        raise RuntimeError("آماده‌سازی اطلاعات پشتیبانی موفق نشد{}؛ دوباره تلاش کنید.".format(
            " ({})".format(_clean(code, 40)) if code else ""
        ))
    start_url = str(result.get("start_url") or "")
    parsed = urlparse(start_url)
    start_values = parse_qs(parsed.query).get("start", [])
    if (parsed.scheme != "https" or parsed.hostname != "ble.ir" or parsed.port is not None
            or parsed.username or parsed.password or parsed.path != "/almas_servicebot"
            or len(start_values) != 1 or not __import__("re").fullmatch(r"ac_[0-9a-f]{32}", start_values[0])):
        raise RuntimeError("نشانی اتصال امن بله از سرویس معتبر دریافت نشد.")
    return start_url


def support_context_connect_command(start_url: str) -> str:
    """Return the one-time fallback command for existing Bale conversations.

    Bale may open an already-started bot chat without delivering the deep-link
    payload as a /start update. In that case the user can paste this command.
    It contains only the short-lived pairing token, never the support metadata.
    """
    parsed = urlparse(str(start_url or ""))
    values = parse_qs(parsed.query).get("start", [])
    if (parsed.scheme != "https" or parsed.hostname != "ble.ir" or parsed.port is not None
            or parsed.username or parsed.password or parsed.path != "/almas_servicebot"
            or len(values) != 1 or not __import__("re").fullmatch(r"ac_[0-9a-f]{32}", values[0])):
        raise ValueError("پیوند اتصال بله معتبر نیست؛ امکان ساخت فرمان جایگزین وجود ندارد.")
    return "/connect {}".format(values[0])


__all__ = [
    "CONTEXT_SCHEMA", "SUPPORT_CONTEXT_API_URL", "SUPPORT_BOT_USERNAME",
    "build_support_context", "render_support_context_preview",
    "request_support_context_link", "support_context_connect_command",
]
