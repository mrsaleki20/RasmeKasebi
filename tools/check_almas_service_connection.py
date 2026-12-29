# -*- coding: utf-8 -*-
"""Check known ALMAS service endpoints using GET /api/health only.
This tool sends no business/profile/license data and never uses bot secrets.
Compatible with Python 3.8+.
"""
from __future__ import print_function
import json
import ssl
import socket
import urllib.error
import urllib.request

BASES = (
    "https://quiet-butterfly-d922.almas-service.workers.dev",
    "https://quiet-butterfly-d922.fxmohammada.workers.dev",
)


def category(exc):
    reason = getattr(exc, "reason", None) or exc
    text = str(reason or "").lower()
    if isinstance(reason, socket.gaierror) or any(x in text for x in ("getaddrinfo failed", "name resolution", "nodename nor servname")):
        return "DNS: نام دامنه از این شبکه پیدا نشد"
    if isinstance(reason, ssl.SSLError) or any(x in text for x in ("certificate verify failed", "ssl", "tls")):
        return "TLS: خطای گواهی HTTPS"
    if "timed out" in text or isinstance(reason, (socket.timeout, TimeoutError)):
        return "Timeout: اتصال در مهلت مقرر پاسخ نداد"
    if isinstance(exc, urllib.error.HTTPError):
        return "HTTP {}: سرور پاسخ داد، اما وضعیت خطاست".format(exc.code)
    return "Network: خطای اتصال شبکه"


def main():
    try:
        import certifi
        context = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        context = ssl.create_default_context()
    print("بررسی اتصال به سرویس الماس — فقط GET /api/health؛ هیچ مشخصات مشتری ارسال نمی‌شود.\n")
    reachable = False
    for base in BASES:
        req = urllib.request.Request(base + "/api/health", headers={
            "Accept": "application/json", "User-Agent": "RasmeKasebi-ConnectionCheck/1"
        })
        try:
            with urllib.request.urlopen(req, timeout=8, context=context) as response:
                body = json.loads(response.read(12000).decode("utf-8", "replace"))
                healthy = response.status == 200 and isinstance(body, dict) and body.get("ok") is True
                print("نشانی: {}".format(base))
                print("وضعیت HTTP: {}".format(response.status))
                print("دیتابیس مرکزی: {}".format(body.get("database", "نامشخص")))
                print("پیکربندی ربات: {}".format("آماده" if body.get("tokenConfigured") else "نیازمند بررسی"))
                print("نتیجه: {}\n".format("قابل دسترس" if healthy else "سرور پاسخ داد، اما آماده نیست"))
                reachable = reachable or healthy
        except Exception as exc:
            print("نشانی: {}".format(base))
            print("نتیجه: {}\n".format(category(exc)))
    if reachable:
        print("حداقل یک نشانی سالم و قابل دسترس است.")
        return 0
    print("هیچ نشانی سالمی پاسخ نداد. خروجی این ابزار را به پشتیبانی بدهید؛ توکن یا فایل خصوصی ارسال نکنید.")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
