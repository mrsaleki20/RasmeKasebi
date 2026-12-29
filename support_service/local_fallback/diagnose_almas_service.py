# -*- coding: utf-8 -*-
from __future__ import print_function
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))


def main():
    print("\nبررسی سلامت الماس سرویس و اتصال بله")
    print("====================================")
    print("نسخه پایتون: {}".format(sys.version.split()[0]))
    print("سیستم عامل: {}".format(os.name))

    if sys.version_info < (3, 8):
        print("نتیجه: نسخه پایتون باید 3.8 یا بالاتر باشد.")
        return 2
    if os.name != "nt":
        print("نتیجه: مخزن امن توکن این بسته برای ویندوز طراحی شده است.")
        return 2

    try:
        from almas_service.almas_connect_credentials import (
            AlmasConnectCredentialStore,
            CredentialStoreError,
        )
        from almas_service.bale_api import BaleClient, BaleAPIError
    except Exception as exc:
        print("نتیجه: بارگذاری کدهای برنامه ناموفق بود: {}".format(type(exc).__name__))
        return 3

    try:
        store = AlmasConnectCredentialStore()
        print("مسیر تنظیمات امن: {}".format(store.path))
        print("وجود فایل تنظیمات: {}".format("بله" if store.path.is_file() else "خیر"))
        if not store.is_configured():
            print("نتیجه: توکن در این حساب ویندوز پیدا نشد.")
            print("احتمالاً توکن با حساب ویندوز دیگری ثبت شده یا فایل تنظیمات در دسترس نیست.")
            return 4
        hint = store.token_hint()
        if hint:
            print("نشانه امن توکن: {}".format(hint))
        token = store.load_bale_bot_token()
    except CredentialStoreError as exc:
        print("نتیجه: خواندن توکن رمزگذاری شده ناموفق بود: {}".format(str(exc)))
        return 4
    except Exception as exc:
        print("نتیجه: خطا در خواندن مخزن امن: {}".format(type(exc).__name__))
        return 4

    print("بازیابی توکن از مخزن امن: موفق (خود توکن نمایش داده نمی‌شود)")
    try:
        me = BaleClient(token, timeout=20).get_me()
    except BaleAPIError as exc:
        print("نتیجه: دسترسی به API بله ناموفق بود: {}".format(str(exc)))
        print("این خطا می‌تواند به اینترنت، محدودیت شبکه، توکن نامعتبر یا اختلال سرویس بله مربوط باشد.")
        return 5
    except Exception as exc:
        print("نتیجه: خطای غیرمنتظره در آزمون اتصال: {}".format(type(exc).__name__))
        return 5
    finally:
        token = None

    username = str((me or {}).get("username") or "").lstrip("@")
    bot_name = str((me or {}).get("first_name") or "ربات")
    print("آزمون getMe: موفق")
    print("نام ربات: {}".format(bot_name))
    print("شناسه عمومی: @{}".format(username or "نامشخص"))
    print("\nنتیجه نهایی: توکن قابل بازیابی است و ارتباط اولیه با بله برقرار شد.")
    print("اگر خود سرویس هنوز اجرا نمی‌شود، متن خطای اجرای RUN_ALMAS_SERVICE.bat را بررسی کنید.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
