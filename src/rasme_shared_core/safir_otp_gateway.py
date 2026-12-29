"""HTTPS client for the ALMAS server-side OTP gateway.

Safir credentials and OTP generation/verification live only on the Cloudflare Worker.
The desktop application never contains the Safir API key and never sends OTP codes
through a provider credential stored on the customer's computer.
Compatible with Python 3.8 and Windows 7.
"""
import json
import socket
import ssl
import sys
import os
import re
import urllib.error
import urllib.request

from .messaging import normalize_phone

HTTP_TIMEOUT_SECONDS = 15
SAFIR_CA_BUNDLE_NAME = "safir_ca_bundle.pem"

OTP_MESSAGE_TEMPLATE = (
    "به رسم کاسبی خوش آمدید! 🌹\n\n"
    "از پیوستن شما به خانواده بزرگ رسم کاسبی خوشحالیم.\n\n"
    "🔐 رمز یک‌بارمصرف ورود شما: {کد تأیید}\n\n"
    "این پیام از طرف گروه تجاری الماس، ارائه‌دهنده نرم‌افزار رسم کاسبی، برای شما ارسال شده است.\n\n"
    "رسم کاسبی؛ همراه مطمئن کسب‌وکار شما"
)



class SafirOtpGatewayError(ValueError):
    """Persian, user-displayable Safir/OTP errors."""


class SafirOtpGatewayClient(object):
    def __init__(self, base_url=None, opener=None, timeout=15, direct_mode=None):
        # Direct mode is intentionally removed: the Safir credential must never be
        # shipped to customer machines. The argument remains for old callers, but
        # requesting it fails closed instead of silently using a bundled secret.
        if direct_mode:
            raise SafirOtpGatewayError("ارسال مستقیم از رایانه مشتری غیرفعال است؛ درگاه امن HTTPS الماس باید پیکربندی شود.")
        self.direct_mode = False
        self.base_url = str(base_url or "").strip().rstrip("/")
        if not self.direct_mode and not self.base_url:
            try:
                from rasme_kasebi_persian.build_policy import OTP_GATEWAY_BASE_URL
                self.base_url = str(OTP_GATEWAY_BASE_URL or "").strip().rstrip("/")
            except Exception:
                self.base_url = ""
        # A custom opener is reserved for tests/integration injection. The real
        # runtime builds a verified SSL context using the CA bundle shipped with
        # this application, which avoids relying only on outdated Windows 7 root
        # certificates. Certificate validation is never disabled.
        self.opener = opener
        self.timeout = max(3, min(int(timeout or 15), 30))

    @staticmethod
    def _create_verified_ssl_context():
        """Use bundled Mozilla CA roots first; keep hostname/certificate checks on."""
        candidates = []
        try:
            candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), SAFIR_CA_BUNDLE_NAME))
        except Exception:
            pass
        frozen_root = getattr(sys, "_MEIPASS", "")
        if frozen_root:
            candidates.append(os.path.join(str(frozen_root), "rasme_shared_core", SAFIR_CA_BUNDLE_NAME))
            candidates.append(os.path.join(str(frozen_root), SAFIR_CA_BUNDLE_NAME))
        # If run from a source checkout, allow the normal OS/OpenSSL trust store
        # only when the bundled bundle is unavailable or unreadable.
        for candidate in candidates:
            if not candidate or not os.path.isfile(candidate):
                continue
            try:
                context = ssl.create_default_context(cafile=candidate)
                if hasattr(ssl, "TLSVersion") and hasattr(context, "minimum_version"):
                    context.minimum_version = ssl.TLSVersion.TLSv1_2
                return context
            except (OSError, ssl.SSLError, ValueError):
                continue
        context = ssl.create_default_context()
        if hasattr(ssl, "TLSVersion") and hasattr(context, "minimum_version"):
            context.minimum_version = ssl.TLSVersion.TLSv1_2
        return context

    def _open_request(self, request):
        if self.opener is not None:
            # Injected openers are used by tests and controlled integrations.
            return self.opener(request, timeout=self.timeout)
        context = self._create_verified_ssl_context()
        return urllib.request.urlopen(request, timeout=self.timeout, context=context)

    def is_direct_mode(self):
        return self.direct_mode

    def is_configured(self):
        return self.base_url.startswith("https://")

    @staticmethod
    def _normalized_safir_phone(phone):
        normalized = normalize_phone(phone)
        if not normalized:
            raise SafirOtpGatewayError("شمارهٔ همراه برای ارسال پیام معتبر نیست.")
        return "98" + normalized

    @staticmethod
    def _safir_network_error(reason):
        """Translate transport exceptions into actionable Persian diagnostics.

        Deliberately return only a category, not raw exception strings which may
        contain URLs, proxy details, or other local/network information.
        """
        candidate = reason
        text = str(reason or "").lower()
        if isinstance(reason, urllib.error.URLError):
            candidate = getattr(reason, "reason", reason)
            text = str(candidate or "").lower()
        if isinstance(candidate, ssl.SSLError) or any(token in text for token in (
                "certificate verify failed", "ssl:", "tls", "certificate has expired")):
            return ("خطای TLS/گواهی HTTPS سفیر بله: برنامه اکنون از بستهٔ گواهی همراه خود و TLS 1.2 استفاده می‌کند. "
                    "تاریخ و ساعت ویندوز، نسخهٔ Python/OpenSSL و زنجیرهٔ گواهی سرویس بررسی شود؛ اعتبارسنجی گواهی را غیرفعال نکنید.")
        if isinstance(candidate, socket.gaierror) or any(token in text for token in (
                "name or service not known", "temporary failure in name resolution", "getaddrinfo failed", "nodename nor servname")):
            return ("نام دامنهٔ safir.bale.ai از این شبکه پیدا نشد (خطای DNS). "
                    "اتصال اینترنت یا دسترسی DNS به سرویس را بررسی کنید.")
        if isinstance(candidate, (socket.timeout, TimeoutError)) or "timed out" in text or "timeout" in text:
            return "درخواست به سفیر بله به پایان مهلت زمانی رسید؛ ممکن است سرویس یا مسیر شبکه پاسخ‌گو نباشد. کمی بعد دوباره تلاش کنید."
        if isinstance(candidate, ConnectionRefusedError):
            return "اتصال شبکه به سفیر بله رد شد؛ سرویس مقصد یا مسیر شبکه در دسترس نیست."
        if isinstance(candidate, ConnectionResetError) or "connection reset" in text:
            return "ارتباط با سفیر بله هنگام ارسال قطع شد؛ شبکه یا سرویس میانی ارتباط را بست."
        return "برقراری ارتباط HTTPS با سفیر بله ناموفق شد (خطای شبکه). دسترسی به safir.bale.ai، تنظیمات پراکسی و فایروال را بررسی کنید."

    @staticmethod
    def _safir_response_error(raw_body):
        """Return a safe, actionable error for known Safir business responses."""
        try:
            body = json.loads(raw_body.decode("utf-8-sig") if isinstance(raw_body, bytes) else str(raw_body or "{}"))
        except (ValueError, TypeError, UnicodeDecodeError):
            return ""
        if not isinstance(body, dict):
            return ""
        errors = body.get("error_data")
        if errors in (None, [], {}):
            errors = body.get("error") or body.get("detail") or body.get("description") or body.get("message")
        if isinstance(errors, list):
            parts = errors[:3]
        elif errors in (None, ""):
            parts = []
        else:
            parts = [errors]
        values = []
        for part in parts:
            if isinstance(part, dict):
                values.append(" ".join(str(part.get(key) or "") for key in (
                    "code", "error_code", "name", "description", "message"
                )).lower())
            else:
                values.append(str(part).lower())
        haystack = " ".join(values)
        if not haystack:
            return ""
        if any(token in haystack for token in ("invalid_api_key", "invalid_access_key", "unauthorized", "forbidden", "access_key", "authentication", "api key")):
            return "سفیر بله کلید دسترسی یا مجوز این درخواست را نپذیرفت؛ اعتبار کلید و مجوز سرویس را در پنل سفیر بررسی کنید."
        if any(token in haystack for token in ("rate_limit", "too many", "throttl", "rate limit")):
            return "سفیر بله تعداد درخواست‌ها را بیش از حد مجاز تشخیص داد؛ کمی بعد دوباره تلاش کنید."
        if any(token in haystack for token in ("payment", "quota", "limit_reached", "max_contact", "insufficient_balance")):
            return "سفیر بله ارسال را به‌دلیل محدودیت حساب یا سقف مجاز رد کرد؛ وضعیت حساب و محدودیت ارسال را بررسی کنید."
        if any(token in haystack for token in ("invalid_phone", "phone_number", "not_bale_user", "recipient", "invalid input", "invalid_request")):
            return "سفیر بله شمارهٔ مقصد یا اطلاعات درخواست را نپذیرفت؛ شماره را با قالب 98 و شناسهٔ ربات را بررسی کنید."
        if any(token in haystack for token in ("internal_error", "server_error", "temporarily unavailable")):
            return "سفیر بله خطای داخلی گزارش کرده است؛ بعداً دوباره تلاش کنید."
        return "سفیر بله پاسخ خطا برگرداند؛ وضعیت کلید، مجوز ربات و شمارهٔ مقصد را در پنل سفیر بررسی کنید."

    def _post_json(self, path, payload):
        if not self.base_url.startswith("https://"):
            raise SafirOtpGatewayError("نشانی HTTPS درگاه مرکزی معتبر نیست.")
        request = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with self._open_request(request) as response:
                result = json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            status_code = int(getattr(exc, "code", 0) or 0)
            body = {}
            try:
                body = json.loads(exc.read().decode("utf-8") or "{}")
            except Exception:
                pass
            status = str(body.get("status") or "") if isinstance(body, dict) else ""
            if status == "verification_required":
                raise SafirOtpGatewayError("ارسال دعوت‌نامه نیازمند تأیید موفق شماره از همین مسیر ارسال رمز است.")
            if status == "invite_rate_limited":
                raise SafirOtpGatewayError("تعداد دعوت‌نامه‌ها برای این شماره به سقف مجاز رسیده است.")
            if status_code in (401, 403) or status == "license_invalid":
                raise SafirOtpGatewayError("درگاه مرکزی درخواست این نصب را نپذیرفت؛ وضعیت مجوز را بررسی کنید.")
            if status_code == 429 or status in ("rate_limited", "locked"):
                raise SafirOtpGatewayError("محدودیت امنیتی ارسال یا بررسی رمز فعال شده است؛ کمی بعد دوباره تلاش کنید.")
            if status_code == 503 or status == "global_guard":
                raise SafirOtpGatewayError("سامانهٔ مرکزی ارسال را موقتاً متوقف کرده است؛ بعداً دوباره تلاش کنید.")
            if status in ("invalid_code", "invalid_challenge"):
                raise SafirOtpGatewayError("رمز واردشده صحیح نیست یا به این شماره و درخواست تعلق ندارد.")
            if status == "expired":
                raise SafirOtpGatewayError("اعتبار رمز تمام شده است؛ رمز تازه درخواست کنید.")
            if status == "not_sent":
                raise SafirOtpGatewayError("درخواست ارسال رمز در مرکز تأیید نشده است؛ رمز تازه درخواست کنید.")
            raise SafirOtpGatewayError("درخواست امن به درگاه مرکزی ناموفق بود (کد HTTP {}).".format(status_code))
        except (urllib.error.URLError, OSError, TimeoutError, ValueError):
            raise SafirOtpGatewayError("ارتباط امن با درگاه مرکزی ارسال رمز برقرار نشد؛ اینترنت را بررسی کنید.")
        if not isinstance(result, dict) or result.get("ok") is not True:
            status = str(result.get("status") or "") if isinstance(result, dict) else ""
            messages = {
                "rate_limited": "سقف ارسال رمز برای این شماره پر شده است؛ بعداً دوباره تلاش کنید.",
                "global_guard": "سامانهٔ مرکزی ارسال را موقتاً متوقف کرده است.",
                "license_invalid": "مجوز این نصب برای ارسال رمز معتبر نیست.",
                "invalid_code": "رمز واردشده صحیح نیست.", "expired": "اعتبار رمز پایان یافته است.",
                "locked": "تعداد تلاش‌های واردکردن رمز بیش از حد مجاز است.",
                "verification_required": "ارسال دعوت‌نامه نیازمند تأیید شماره است.",
                "invite_rate_limited": "تعداد دعوت‌نامه‌ها به سقف مجاز رسیده است.",
                "invalid_challenge": "درخواست رمز برای این شماره معتبر نیست.",
            }
            raise SafirOtpGatewayError(messages.get(status, "سرویس مرکزی درخواست را تأیید نکرد؛ وضعیت سفیر بررسی شود."))
        return result

    @staticmethod
    def _request_payload(phone, request_id, license_tokens):
        normalized = normalize_phone(phone)
        request_id = str(request_id or "").strip()
        tokens = [str(token).strip() for token in (license_tokens or ()) if str(token).strip()]
        if not normalized:
            raise SafirOtpGatewayError("شمارهٔ همراه برای ارسال رمز معتبر نیست.")
        if not request_id or len(request_id) > 100:
            raise SafirOtpGatewayError("شناسهٔ درخواست ارسال رمز معتبر نیست.")
        if not tokens:
            raise SafirOtpGatewayError("مجوز معتبر این نصب برای استفاده از درگاه مرکزی پیدا نشد.")
        return {"request_id": request_id, "phone_number": "98" + normalized, "license_tokens": tokens}

    @staticmethod
    def build_otp_message(code, bot_username="", customer_club_bot_username=""):
        """Build the central Almas OTP text without any customer-specific bot links.

        The optional legacy arguments remain accepted for source compatibility,
        but are deliberately ignored: OTP is independent of every customer's
        notification and customer-club bot.
        """
        from .persian_text import to_standard_digits
        otp = to_standard_digits(str(code or "").strip())
        if len(otp) != 6 or not otp.isascii() or not otp.isdigit():
            raise SafirOtpGatewayError("رمز یک‌بارمصرف برای ارسال معتبر نیست.")
        return OTP_MESSAGE_TEMPLATE.replace("{کد تأیید}", otp)

    def request_otp(self, phone, request_id, license_tokens=None, code=None,
                    bot_username="", customer_club_bot_username=""):
        """Send the fixed central Almas/Safir OTP, unrelated to optional user bots.

        Legacy bot-username arguments are accepted for compatibility but ignored.
        Invitation codes for optional bots belong to their separate post-verification
        invitation workflow and are never mixed into the central OTP message.
        """
        if self.direct_mode:
            raise SafirOtpGatewayError("ارسال مستقیم حذف شده است؛ درخواست از درگاه HTTPS امن انجام شود.")
        if not self.is_configured():
            raise SafirOtpGatewayError("درگاه مرکزی رمز یک‌بارمصرف هنوز پیکربندی نشده است.")
        payload = self._request_payload(phone, request_id, license_tokens)
        result = self._post_json("/v1/otp/send", payload)
        if result.get("status") != "sent":
            raise SafirOtpGatewayError("درگاه مرکزی تأیید نکرد که رمز ارسال شده است.")
        return {"status": "sent", "request_id": payload["request_id"],
                "expires_in": int(result.get("expires_in") or 300)}

    @staticmethod
    def build_invitation_message(party_name, bot_username, invitation_code,
                                 bot_title="ربات اطلاع‌رسانی", customer_club_bot_username="",
                                 customer_club_invitation_code=""):
        """Build the post-OTP invite text; every bot uses its own single-use code."""
        party_name = " ".join(str(party_name or "مشتری").split())[:100] or "مشتری"
        username = str(bot_username or "").strip().lstrip("@")
        code = str(invitation_code or "").strip()
        title = str(bot_title or "ربات اطلاع‌رسانی").strip() or "ربات اطلاع‌رسانی"
        lines = [
            "سلام {} گرامی، به رسم کاسبی خوش آمدید!".format(party_name),
            "برای اتصال امن، لینک ربات را باز کنید، «شروع» را بزنید و کد همان ربات را در گفت‌وگوی آن بفرستید؛ "
            "سپس با دکمهٔ «اشتراک‌گذاری شمارهٔ من» شمارهٔ همراه خودتان را تأیید کنید.",
            "{}: https://ble.ir/{}".format(title, username),
            "کد اتصال این ربات: {}".format(code),
        ]
        club_username = str(customer_club_bot_username or "").strip().lstrip("@")
        club_code = str(customer_club_invitation_code or "").strip()
        if club_username and club_code:
            lines.extend([
                "",
                "برای استفاده از امکانات باشگاه مشتریان، این ربات جداگانه است و اتصال مستقلی دارد:",
                "ربات باشگاه مشتریان: https://ble.ir/{}".format(club_username),
                "کد اتصال ربات باشگاه مشتریان: {}".format(club_code),
                "هر کد فقط در همان ربات معتبر است؛ برای اتصال به هر دو ربات، مراحل هر دو لینک را جداگانه انجام دهید.",
            ])
        lines.extend([
            "",
            "هر کد یک‌بارمصرف است و فقط ۱۰ دقیقه اعتبار دارد. اگر شمارهٔ اشتراک‌گذاری‌شده با شمارهٔ تأییدشده "
            "در رسم کاسبی مطابقت نداشته باشد، اتصال انجام نمی‌شود.",
        ])
        return "\n\n".join(lines)

    def send_invitation(self, phone, request_id, verification_request_id, invitation_code,
                        bot_username, party_name, license_tokens=None, bot_title="ربات اطلاع‌رسانی",
                        customer_club_bot_username="", customer_club_invitation_code=""):
        """Send invitation(s) via the fixed Almas Safir sender after local OTP verification.

        The six-digit OTP remains a separate verification message. This invitation is
        sent only after that phone has been verified, and has independent 8-digit codes
        for the information bot and customer-club bot.
        """
        verification_request_id = str(verification_request_id or "").strip()
        code = str(invitation_code or "").strip()
        username = str(bot_username or "").strip().lstrip("@")
        club_username = str(customer_club_bot_username or "").strip().lstrip("@")
        club_code = str(customer_club_invitation_code or "").strip()
        party_name = " ".join(str(party_name or "مشتری").split())[:100] or "مشتری"
        if not verification_request_id or len(verification_request_id) > 100:
            raise SafirOtpGatewayError("شماره باید ابتدا با رمز تأیید شود؛ دوباره رمز دریافت کنید.")
        if len(code) != 8 or not code.isascii() or not code.isdigit():
            raise SafirOtpGatewayError("کد دعوت معتبر نیست؛ دعوت‌نامهٔ جدید صادر کنید.")
        if not username or len(username) > 64 or not username.replace("_", "").isalnum():
            raise SafirOtpGatewayError("نام کاربری ربات معتبر نیست.")
        if bool(club_username) != bool(club_code):
            raise SafirOtpGatewayError("برای دعوت ربات باشگاه مشتریان، نام کاربری و کد مستقل هر دو لازم‌اند.")
        if club_username and (not re.fullmatch(r"[A-Za-z0-9_]{3,64}", club_username)
                              or len(club_code) != 8 or not club_code.isascii() or not club_code.isdigit()):
            raise SafirOtpGatewayError("نام کاربری یا کد دعوت ربات باشگاه مشتریان معتبر نیست.")
        message = self.build_invitation_message(
            party_name, username, code, bot_title=bot_title,
            customer_club_bot_username=club_username,
            customer_club_invitation_code=club_code,
        )
        if self.direct_mode:
            raise SafirOtpGatewayError("ارسال مستقیم حذف شده است؛ دعوت‌نامه باید از درگاه HTTPS امن ارسال شود.")
        if not self.is_configured():
            raise SafirOtpGatewayError("درگاه مرکزی سفیر هنوز پیکربندی نشده است؛ دعوت‌نامه برای ارسال دستی آماده می‌شود.")
        if club_username and club_code:
            # The deployed central endpoint currently accepts a single bot code.
            # Never silently drop the second invite; copy the full dual-bot invite
            # locally until the gateway contract is upgraded to accept both codes.
            raise SafirOtpGatewayError(
                "درگاه مرکزی فعلی هنوز از دعوت‌نامهٔ دو ربات پشتیبانی نمی‌کند؛ متن کامل هر دو دعوت برای ارسال دستی آماده می‌شود."
            )
        payload = self._request_payload(phone, request_id, license_tokens)
        payload.update({"verification_request_id": verification_request_id, "invitation_code": code,
                        "bot_username": username, "party_name": party_name,
                        "bot_title": str(bot_title or "ربات اطلاع‌رسانی")})
        result = self._post_json("/v1/invite/send", payload)
        if result.get("status") != "sent":
            raise SafirOtpGatewayError("درگاه مرکزی ارسال دعوت‌نامه را تأیید نکرد.")
        return {"status": "sent", "request_id": payload["request_id"],
                "message_id": str(result.get("message_id") or ""), "customer_club_included": False}

    def verify_otp(self, phone, code, request_id, license_tokens):
        """Verify the server-generated OTP through the central HTTPS gateway."""
        if self.direct_mode:
            raise SafirOtpGatewayError("اعتبارسنجی محلی رمز حذف شده است؛ تأیید باید از درگاه HTTPS امن انجام شود.")
        if not self.is_configured():
            raise SafirOtpGatewayError("درگاه مرکزی برای اعتبارسنجی رمز پیکربندی نشده است.")
        payload = self._request_payload(phone, request_id, license_tokens)
        from .persian_text import to_standard_digits
        otp = to_standard_digits(str(code or "").strip())
        if len(otp) != 6 or not otp.isascii() or not otp.isdigit():
            raise SafirOtpGatewayError("رمز یک‌بارمصرف باید ۶ رقم باشد.")
        payload["otp"] = otp
        result = self._post_json("/v1/otp/verify", payload)
        if result.get("status") != "verified":
            raise SafirOtpGatewayError("سرویس مرکزی تأیید شماره را نپذیرفت.")
        return {"status": "verified", "verified_at": str(result.get("verified_at") or "")}
