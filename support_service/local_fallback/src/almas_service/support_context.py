# -*- coding: utf-8 -*-
"""Build a minimal, user-approved support context for ALMAS Service.

This module deliberately accepts a whitelist of fields. It never accepts or
serializes a database path, hardware fingerprint, license file, token, key,
password, financial record, or other application data.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Mapping, Optional
from urllib.parse import urlencode

CONTEXT_SCHEMA = "ALMAS-SUPPORT/1"
DEFAULT_BOT_USERNAME = "almas_servicebot"

_ALLOWED_LICENSE_TYPES = {
    "perpetual": "دائمی",
    "trial": "آزمایشی",
    "monthly": "ماهانه",
    "annual": "سالانه",
    "subscription": "اشتراکی",
    "addon": "افزونه",
}
_ALLOWED_LICENSE_STATUSES = {
    "active": "فعال",
    "valid": "فعال",
    "licensed": "فعال",
    "expired": "منقضی‌شده",
    "expired_read_only": "منقضی‌شده؛ فقط‌خواندنی",
    "partially_expired_read_only": "بخشی منقضی؛ برخی امکانات فقط‌خواندنی",
    "invalid": "نامعتبر",
    "unlicensed": "مجوز نصب نشده",
    "configuration_error": "خطای تنظیم مجوز",
    "readonly": "فقط‌خواندنی",
    "development_unlocked": "حالت توسعه",
}


def _clean(value: Any, limit: int = 180) -> str:
    """Normalize a text field and remove control characters."""
    if value is None:
        return ""
    text = " ".join(str(value).replace("\x00", " ").split())
    return text[:limit]


def _localize_license_type(value: Any) -> str:
    raw = _clean(value, 40)
    return _ALLOWED_LICENSE_TYPES.get(raw, raw or "نامشخص")


def _localize_license_status(value: Any) -> str:
    raw = _clean(value, 50)
    return _ALLOWED_LICENSE_STATUSES.get(raw, raw or "نامشخص")


def _clean_modules(items: Optional[Iterable[Mapping[str, Any]]]) -> list:
    results = []
    for item in items or []:
        if not isinstance(item, Mapping):
            continue
        title = _clean(item.get("title"), 80)
        state = _clean(item.get("state"), 30)
        if not title:
            continue
        # Mirror the application About screen: disclose only explicitly
        # granted active/read-only menu modules, never the disabled catalog.
        if state not in ("active", "readonly"):
            continue
        state_title = {"active": "فعال", "readonly": "فقط‌خواندنی"}[state]
        results.append({"title": title, "state": state, "state_title": state_title})
        if len(results) >= 40:
            break
    return results


def build_support_context(
    *,
    software_version: str,
    business_name: str,
    login_username: str,
    login_display_name: str = "",
    license_type: str = "",
    license_status: str = "",
    license_expiry_jalali: str = "بدون انقضا",
    modules: Optional[Iterable[Mapping[str, Any]]] = None,
    created_at: Optional[str] = None,
    user_approved: bool = False,
) -> Dict[str, Any]:
    """Return only explicitly approved diagnostic fields.

    Call this only after the user previews and confirms sending the support data.
    The default is fail-closed: callers must explicitly pass user_approved=True.
    No hidden identifiers or local paths are accepted by this function.
    """
    if user_approved is not True:
        raise ValueError("ارسال اطلاعات پشتیبانی بدون تأیید صریح کاربر مجاز نیست.")
    stamp = created_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    return {
        "schema": CONTEXT_SCHEMA,
        "product": "رسم کاسبی",
        "software_version": _clean(software_version, 40),
        "business_name": _clean(business_name, 120),
        "login_username": _clean(login_username, 80),
        "login_display_name": _clean(login_display_name, 80),
        "license_type": _localize_license_type(license_type),
        "license_status": _localize_license_status(license_status),
        "license_expiry_jalali": _clean(license_expiry_jalali or "بدون انقضا", 40),
        "modules": _clean_modules(modules),
        "created_at": _clean(stamp, 50),
        "user_approved": True,
    }


def render_support_context(context: Mapping[str, Any]) -> str:
    """Render a readable Persian support block; do not dump arbitrary input."""
    if context.get("schema") != CONTEXT_SCHEMA or context.get("user_approved") is not True:
        raise ValueError("بستهٔ اطلاعات پشتیبانی معتبر نیست یا تأیید کاربر ثبت نشده است.")

    lines = [
        "گزارش اطلاعات برای پشتیبانی گروه تجاری الماس",
        "شناسه قالب: {}".format(CONTEXT_SCHEMA),
        "نام نرم‌افزار: رسم کاسبی",
        "نسخه نرم‌افزار: {}".format(_clean(context.get("software_version"), 40) or "نامشخص"),
        "نام مشتری/بنگاه: {}".format(_clean(context.get("business_name"), 120) or "ثبت نشده"),
        "نام کاربری درخواست‌دهنده: {}".format(_clean(context.get("login_username"), 80) or "نامشخص"),
    ]
    display_name = _clean(context.get("login_display_name"), 80)
    if display_name:
        lines.append("نام نمایشی کاربر: {}".format(display_name))
    lines.extend([
        "نوع مجوز: {}".format(_clean(context.get("license_type"), 40) or "نامشخص"),
        "وضعیت مجوز: {}".format(_clean(context.get("license_status"), 60) or "نامشخص"),
        "پایان اعتبار: {}".format(_clean(context.get("license_expiry_jalali"), 40) or "بدون انقضا"),
    ])
    modules = context.get("modules") or []
    if modules:
        module_text = "، ".join(
            "{} ({})".format(_clean(x.get("title"), 80), _clean(x.get("state_title"), 30))
            for x in modules if isinstance(x, Mapping)
        )
        if module_text:
            lines.append("امکانات مجاز: {}".format(module_text[:700]))
    lines.append("این اطلاعات با تأیید کاربر برای راهنمایی و پشتیبانی ارسال شده است.")
    return "\n".join(lines)


def build_bale_share_link(context: Mapping[str, Any], bot_username: str = DEFAULT_BOT_USERNAME) -> str:
    """Create a Bale share chooser link with the approved context prefilled.

    The user still chooses the target conversation and presses Send in Bale.
    """
    username = _clean(bot_username, 64).lstrip("@").strip()
    if not username or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for ch in username):
        raise ValueError("نام کاربری بازوی بله معتبر نیست.")
    share_url = "https://ble.ir/{}".format(username)
    query = urlencode({"url": share_url, "text": render_support_context(context)})
    return "https://ble.ir/share?{}".format(query)
