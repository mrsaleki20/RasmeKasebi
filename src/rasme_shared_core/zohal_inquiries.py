"""Zohal API adapter for identity and bank inquiry services.

Uses the documented Zohal Bearer-token flow. Token storage is protected with
Windows DPAPI, billable requests are never retried automatically, and secrets
are excluded from logs/results.
Compatible with Python 3.8 and the legacy Windows build.
"""
import json
import os
import ssl
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

API_BASE = "https://service.zohal.io/api/v0/services"
TOKEN_FILE = "zohal_api_token.dpapi"
TIMEOUT_SECONDS = 30
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class ZohalInquiryError(ValueError):
    """Safe user-displayable API error without token contents."""


def _digits(value):
    table = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return str(value or "").translate(table).strip()


def _extract(value, keys):
    if isinstance(value, dict):
        for key in keys:
            if key in value and value[key] not in (None, ""):
                return value[key]
        for child in value.values():
            found = _extract(child, keys)
            if found not in (None, ""):
                return found
    elif isinstance(value, list):
        for child in value:
            found = _extract(child, keys)
            if found not in (None, ""):
                return found
    return None


def _dpapi(data, protect):
    from rasme_shared_core.encrypted_backup import _dpapi as protect_data
    return protect_data(data, protect)


def load_local_token(data_dir):
    """Return the configured API token without writing it to a database."""
    if not data_dir:
        return ""
    path = os.path.join(str(data_dir), TOKEN_FILE)
    if os.path.isfile(path):
        try:
            with open(path, "rb") as stream:
                raw = _dpapi(stream.read(), False)
            token = raw.decode("utf-8").strip()
            if not token:
                raise ZohalInquiryError("کلید دسترسی ذخیره‌شده خالی یا خراب است.")
            return token
        except ZohalInquiryError:
            raise
        except Exception:
            raise ZohalInquiryError("بازکردن کلید دسترسی امن ناموفق بود؛ از همان حساب ویندوز استفاده کنید.")
    # Environment configuration is useful for developer diagnostics only; never
    # write it to the database or include it in output.
    return str(os.environ.get("ZOHAL_TOKEN") or "").strip()


def token_is_configured(data_dir):
    try:
        return bool(load_local_token(data_dir))
    except ZohalInquiryError:
        return False


def save_local_token(data_dir, token):
    """Protect token for the current Windows user. Blank means keep existing."""
    token = str(token or "").strip()
    if not token:
        return token_is_configured(data_dir)
    if len(token) > 4096 or "\r" in token or "\n" in token:
        raise ZohalInquiryError("کلید دسترسی قالب معتبری ندارد.")
    if not data_dir:
        raise ZohalInquiryError("مسیر پوشهٔ داده‌های برنامه مشخص نیست.")
    os.makedirs(str(data_dir), exist_ok=True)
    protected = _dpapi(token.encode("utf-8"), True)
    path = os.path.join(str(data_dir), TOKEN_FILE)
    temporary = path + ".tmp"
    try:
        with open(temporary, "wb") as stream:
            stream.write(protected)
            stream.flush()
            try:
                os.fsync(stream.fileno())
            except OSError:
                pass
        os.replace(temporary, path)
    finally:
        try:
            if os.path.exists(temporary):
                os.remove(temporary)
        except OSError:
            pass
    return True


def _response_data(payload, operation):
    if not isinstance(payload, dict):
        raise ZohalInquiryError("پاسخ سامانهٔ استعلام برای «{}» قالب معتبری ندارد.".format(operation))
    response_body = payload.get("response_body")
    if not isinstance(response_body, dict):
        response_body = {}
    result = payload.get("result")
    code = response_body.get("error_code") or payload.get("error_code")
    if str(result) != "1" or code not in (None, "", 0, "0", False):
        message = response_body.get("message") or payload.get("message") or code or "درخواست پذیرفته نشد"
        raise ZohalInquiryError("استعلام «{}» ناموفق بود: {}".format(operation, str(message)[:260]))
    data = response_body.get("data")
    if data is not None:
        return data
    # Some Zohal services return the business fields directly inside response_body.
    return response_body or payload


class ZohalInquiryService(object):
    """Small request wrapper. No automatic retries for billable inquiries."""

    def __init__(self, token, opener=None, timeout=TIMEOUT_SECONDS):
        self.token = str(token or "").strip()
        self.opener = opener
        self.timeout = int(timeout or TIMEOUT_SECONDS)
        if not self.token:
            raise ZohalInquiryError("ابتدا کلید دسترسی خدمات استعلام را دریافت و در تنظیمات ذخیره کنید.")

    def _post(self, service, function, body, title):
        url = "{}/{}/{}".format(API_BASE, service, function)
        request = Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/json",
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": "RasmeKasebi-Zohal/0.17.224",
            },
            method="POST",
        )
        open_url = self.opener or urlopen
        try:
            if self.opener is None:
                ca_bundle = os.path.join(os.path.dirname(__file__), "safir_ca_bundle.pem")
                context = ssl.create_default_context(cafile=ca_bundle if os.path.isfile(ca_bundle) else None)
                try:
                    if hasattr(ssl, "TLSVersion"):
                        context.minimum_version = ssl.TLSVersion.TLSv1_2
                except (AttributeError, ValueError):
                    pass
                response_context = open_url(request, timeout=self.timeout, context=context)
            else:
                response_context = open_url(request, timeout=self.timeout)
            with response_context as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise ZohalInquiryError("پاسخ سامانهٔ استعلام از اندازهٔ مجاز بزرگ‌تر است.")
                try:
                    payload = json.loads(raw.decode("utf-8-sig"))
                except (ValueError, UnicodeDecodeError):
                    raise ZohalInquiryError("پاسخ سامانهٔ استعلام قابل خواندن نیست؛ نوع سرویس و قالب پاسخ را بررسی کنید.")
                return _response_data(payload, title)
        except HTTPError as exc:
            detail = None
            try:
                err = json.loads(exc.read(8192).decode("utf-8", "replace"))
                detail = _extract(err, ("message", "description", "error_code", "errorCode"))
            except Exception:
                pass
            if exc.code in (401, 403):
                message = "کلید دسترسی معتبر نیست یا مجوز اتصال شبکه برای این دستگاه تأیید نشده است."
            elif exc.code == 404:
                message = "مسیر این استعلام پیدا نشد؛ قرارداد رسمی سرویس باید بررسی شود."
            elif exc.code == 429:
                message = "محدودیت تعداد درخواست فعال شده است؛ درخواست را خودکار تکرار نکردیم."
            elif exc.code >= 500:
                message = "سامانهٔ استعلام موقتاً خطا داده است (HTTP {}).".format(exc.code)
            else:
                message = "سامانهٔ استعلام درخواست را نپذیرفت (HTTP {}).".format(exc.code)
            if detail:
                message += " جزئیات: " + str(detail)[:180]
            raise ZohalInquiryError(message)
        except URLError as exc:
            reason = str(getattr(exc, "reason", "") or "").lower()
            if "ssl" in reason or "certificate" in reason or "tls" in reason:
                raise ZohalInquiryError("ارتباط امن TLS با سامانهٔ استعلام برقرار نشد؛ ساعت ویندوز و گواهی‌های امن را بررسی کنید.")
            if "timed out" in reason or "timeout" in reason:
                raise ZohalInquiryError("مهلت پاسخ سامانهٔ استعلام تمام شد؛ برای جلوگیری از هزینهٔ تکراری، درخواست دوباره ارسال نشد.")
            raise ZohalInquiryError("ارتباط شبکه با سامانهٔ استعلام برقرار نشد؛ اینترنت، DNS و مجازبودن اتصال را بررسی کنید.")
        except ZohalInquiryError:
            raise
        except Exception as exc:
            raise ZohalInquiryError("درخواست سامانهٔ استعلام ناموفق بود ({}).".format(exc.__class__.__name__))

    def shahkar(self, national_code, mobile):
        national_code = _digits(national_code)
        mobile = _digits(mobile).replace("+98", "0").replace(" ", "").replace("-", "")
        if mobile.startswith("98") and len(mobile) == 12:
            mobile = "0" + mobile[2:]
        if len(national_code) not in (10, 11) or not national_code.isdigit():
            raise ZohalInquiryError("کد ملی باید ۱۰ رقم یا شناسه ملی حقوقی ۱۱ رقم باشد.")
        if len(mobile) != 11 or not mobile.startswith("09") or not mobile.isdigit():
            raise ZohalInquiryError("شماره موبایل باید ۱۱ رقم و با ۰۹ شروع شود.")
        return self._post("inquiry", "shahkar", {"national_code": national_code, "mobile": mobile}, "تطبیق کد ملی و شماره موبایل")

    def check_card_with_national_code(self, national_code, birth_date, card_number):
        national_code = _digits(national_code)
        birth_date = _digits(birth_date).strip()
        card_number = _digits(card_number)
        if len(national_code) != 10 or not national_code.isdigit():
            raise ZohalInquiryError("برای تطبیق کارت، کد ملی باید ۱۰ رقم باشد.")
        if not __import__("re").match(r"^\d{4}/\d{1,2}/\d{1,2}$", birth_date):
            raise ZohalInquiryError("تاریخ تولد شمسی را به شکل سال/ماه/روز وارد کنید؛ نمونه: ۱۳۷۷/۰۷/۱۹.")
        if len(card_number) != 16 or not card_number.isdigit():
            raise ZohalInquiryError("شماره کارت بانکی باید ۱۶ رقم باشد.")
        return self._post("inquiry", "check_card_with_national_code", {
            "national_code": national_code, "birth_date": birth_date, "card_number": card_number,
        }, "تطبیق کد ملی و شماره کارت بانکی")

    def national_identity(self, national_code, birth_date, gender=False):
        national_code = _digits(national_code)
        birth_date = _digits(birth_date).strip()
        if len(national_code) != 10 or not national_code.isdigit():
            raise ZohalInquiryError("کد ملی باید ۱۰ رقم باشد.")
        if not __import__("re").match(r"^\d{4}/\d{1,2}/\d{1,2}$", birth_date):
            raise ZohalInquiryError("تاریخ تولد شمسی را به شکل سال/ماه/روز وارد کنید.")
        return self._post("inquiry", "national_identity_inquiry", {
            "national_code": national_code, "birth_date": birth_date, "gender": bool(gender),
        }, "استعلام اطلاعات هویتی")

    def _unconfirmed_cheque_route(self, title):
        # Do not call guessed, potentially billable routes. The exact Zohal
        # schema must be confirmed from its official docs before enabling.
        raise ZohalInquiryError(
            "استعلام «{}» هنوز مسیر و فیلدهای رسمی آن تأیید نشده است؛ "
            "هیچ درخواستی ارسال نشد. تصویر یا متن مستندات رسمی همین سرویس لازم است.".format(title)
        )

    def sayad_cheque(self, sayad_id):
        return self._unconfirmed_cheque_route("استعلام چک صیادی")

    def bounced_cheques(self, national_code):
        return self._unconfirmed_cheque_route("استعلام چک برگشتی")

    def sayad_chain(self, sayad_id):
        return self._unconfirmed_cheque_route("زنجیره انتقال چک صیادی")

    def cheque_submitted(self, sayad_id):
        return self._unconfirmed_cheque_route("وضعیت ثبت چک صیادی")

    def credit_send_otp(self, national_code, mobile):
        raise ZohalInquiryError(
            "مسیر دقیق API اعتبارسنجی بانکی هنوز تأیید نشده است؛ پیش از ارسال رمز، مسیر و فیلدهای رسمی لازم است."
        )

    def credit_verify_otp(self, reference_id, otp):
        raise ZohalInquiryError(
            "مسیر دقیق API تأیید رمز اعتبارسنجی بانکی هنوز تأیید نشده است؛ درخواست ارسال نشد."
        )

    def credit_result(self, reference_id):
        raise ZohalInquiryError(
            "مسیر دقیق API دریافت نتیجهٔ اعتبارسنجی بانکی هنوز تأیید نشده است؛ درخواست ارسال نشد."
        )
