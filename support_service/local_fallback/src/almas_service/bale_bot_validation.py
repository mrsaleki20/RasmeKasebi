# -*- coding: utf-8 -*-
"""Minimal secret-safe validation for the ALMAS support bot token."""
from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request

from .almas_connect_credentials import normalize_bale_bot_token


class BaleBotValidationError(RuntimeError):
    """Safe validation error; the token and request URL are never included."""


def validate_bale_bot_token(token: str, timeout: int = 12, opener=None) -> dict:
    """Call Bale getMe over verified HTTPS and return only public bot metadata."""
    normalized = normalize_bale_bot_token(token)
    url = "https://tapi.bale.ai/bot{}/getMe".format(normalized)
    # getMe has no parameters. Use GET for the lightest compatibility path;
    # Bale documents both GET and POST, but GET avoids empty-body/proxy quirks.
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json"},
        method="GET",
    )
    open_url = opener or urllib.request.urlopen
    try:
        # Default certificate validation remains enabled. No insecure TLS fallback.
        try:
            response_context = ssl.create_default_context()
            response = open_url(request, timeout=max(3, min(int(timeout), 30)), context=response_context)
        except TypeError:
            # Test doubles or custom openers may not accept the context keyword.
            response = open_url(request, timeout=max(3, min(int(timeout), 30)))
        with response as handle:
            body = json.loads(handle.read().decode("utf-8-sig") or "{}")
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise BaleBotValidationError(
                "بله توکن را نامعتبر تشخیص داد (خطای ۴۰۱). توکن تازه را مستقیماً از BotFather کپی کنید."
            )
        if exc.code == 403:
            raise BaleBotValidationError(
                "بله دسترسی این درخواست را رد کرد (خطای ۴۰۳). وضعیت بازو و محدودیت دسترسی را بررسی کنید."
            )
        if exc.code == 404:
            raise BaleBotValidationError(
                "نشانی API بله پیدا نشد (خطای ۴۰۴). آدرس سرویس یا قالب توکن را بررسی کنید."
            )
        raise BaleBotValidationError(
            "بله در بررسی ربات پاسخ موفق نداد (خطای HTTP {}). دوباره تلاش کنید.".format(exc.code)
        )
    except (urllib.error.URLError, ssl.SSLError, OSError, TimeoutError, ValueError):
        raise BaleBotValidationError(
            "اتصال امن به بله برقرار نشد. اینترنت، ساعت و تاریخ ویندوز، تنظیمات پراکسی و دسترسی HTTPS را بررسی کنید."
        )

    if not isinstance(body, dict) or body.get("ok") is not True:
        error_code = body.get("error_code") if isinstance(body, dict) else None
        if error_code == 401:
            raise BaleBotValidationError(
                "بله توکن را نامعتبر تشخیص داد (خطای ۴۰۱). توکن تازه را مستقیماً از BotFather کپی کنید."
            )
        if error_code == 403:
            raise BaleBotValidationError(
                "بله دسترسی این درخواست را رد کرد (خطای ۴۰۳). وضعیت بازو را بررسی کنید."
            )
        raise BaleBotValidationError(
            "بله توکن یا دسترسی ربات را تأیید نکرد (کد خطا: {}).".format(error_code or "نامشخص")
        )
    result = body.get("result")
    if not isinstance(result, dict):
        raise BaleBotValidationError("پاسخ بله برای مشخصات ربات قابل شناسایی نبود.")
    return {
        "bot_id": str(result.get("id") or ""),
        "bot_username": str(result.get("username") or "").lstrip("@")[:64],
        "bot_name": str(result.get("first_name") or result.get("name") or "")[:100],
    }
