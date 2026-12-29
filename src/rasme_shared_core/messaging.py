"""سرویس پیام‌رسان بله: تنظیمات ربات، اتصال شماره موبایل اشخاص و صف پیام‌های خروجی.

اصول این سرویس:
- کارکرد اصلی نرم‌افزار هرگز به اینترنت یا این سرویس وابسته نیست؛ ارسال کاملاً اختیاری است.
- ربات بله نمی‌تواند به یک شماره پیام بدهد مگر آن شخص یک‌بار ربات را شروع کرده و شمارهٔ خودش را
  با دکمهٔ «اشتراک‌گذاری شماره» داده باشد. این سرویس همان شماره را با شناسهٔ گفت‌وگوی او پیوند
  می‌زند؛ از آن پس هر پیام فقط با شمارهٔ ثبت‌شده در اطلاعات پایه ارسال می‌شود.
- هر پیام ابتدا در صف ثبت می‌شود و نتیجهٔ هر تلاش در همان ردیف نگه داشته می‌شود.
- توکن ربات هیچ‌جا در پیام خطا یا گزارش نمایش داده نمی‌شود.
"""
import json
import mimetypes
import os
import re
import sqlite3
import ssl
import sys
import threading
import urllib.error
import urllib.request
import uuid
import hashlib
import hmac
import secrets
from pathlib import Path
from datetime import datetime, timedelta

BALE_API_BASE = "https://tapi.bale.ai"
MAX_MESSAGE_LENGTH = 4096
REQUEST_TIMEOUT_SECONDS = 15
DOCUMENT_UPLOAD_TIMEOUT_SECONDS = 60

STATUS_PENDING = "pending"
STATUS_AWAITING = "awaiting"
STATUS_SENT = "sent"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
ALL_STATUSES = (STATUS_PENDING, STATUS_AWAITING, STATUS_SENT, STATUS_FAILED, STATUS_CANCELLED)

CONTACT_REQUEST_TEXT = ("به ربات رسم کاسبی خوش آمدید. برای اتصال امن به پروندهٔ یک کسب‌وکار، ابتدا باید کد دعوتی را "
                        "که همان کسب‌وکار برای شمارهٔ همراه تأییدشدهٔ شما صادر کرده است همین‌جا بفرستید؛ سپس شمارهٔ همراه خودتان را "
                        "با دکمهٔ زیر به اشتراک بگذارید. بدون کد دعوت معتبر، اتصال جدید ایجاد نمی‌شود.")
CONTACT_LINKED_TEXT = "🎉 اتصال قبلی شما برقرار است؛ به ربات خوش آمدید. پیام‌های مجاز نرم‌افزار را همین‌جا دریافت می‌کنید."
CONTACT_INVITE_REQUIRED_TEXT = ("برای اتصال به یک کسب‌وکار، ابتدا باید از همان کسب‌وکار دعوت‌نامه و کد دعوت معتبر دریافت کنید. "
                                "ارسال شماره به‌تنهایی اتصال جدیدی ایجاد نمی‌کند.")
INVITE_CODE_PROMPT_TEXT = (
    "کد دعوت شما تأیید شد. برای اثبات مالکیت شمارهٔ ثبت‌شده در پرونده، لطفاً فقط شمارهٔ همراه خودتان را "
    "با دکمهٔ «اشتراک‌گذاری شمارهٔ من» بفرستید. اتصال تا بررسی تطبیق شماره انجام نمی‌شود."
)
INVITE_PHONE_MISMATCH_TEXT = (
    "شمارهٔ اشتراک‌گذاری‌شده با شمارهٔ ثبت‌شده در پروندهٔ دعوت مطابقت ندارد؛ اتصال انجام نشد. "
    "برای امنیت، دسترسی‌ای فعال نشد. لطفاً با کسب‌وکار تماس بگیرید تا شمارهٔ ثبت‌شده بررسی و دعوت تازه صادر شود."
)
INVITE_LINKED_TEXT = (
    "🎉 تبریک می‌گوییم و به شما خوش‌آمد می‌گوییم!\n\n"
    "شمارهٔ همراه شما با شمارهٔ ثبت‌شده در دعوت‌نامه مطابقت داشت و اتصال به رسم کاسبی با موفقیت انجام شد.\n\n"
    "از این پس پیام‌های مربوط به فاکتور، محموله و اطلاع‌رسانی‌های مجاز کسب‌وکار را در همین ربات دریافت می‌کنید."
)

# Friendly copy used only by the independent customer-club bot. The existing
# notification bot keeps its original connection wording.
CUSTOMER_CLUB_CONTACT_REQUEST_TEXT = (
    "سلام! به ربات باشگاه مشتریان رسم کاسبی خوش اومدی. 🌹\n\n"
    "برای اتصال امن حساب باشگاهت به پروندهٔ فروشگاه، اول کد دعوتی رو که فروشگاه برات فرستاده همین‌جا وارد کن؛ "
    "بعد شمارهٔ همراه خودت رو با دکمهٔ زیر به اشتراک بذار. بدون کد معتبر، اتصال جدیدی انجام نمی‌شه."
)
CUSTOMER_CLUB_CONTACT_LINKED_TEXT = (
    "سلام! 👋 اتصال حساب باشگاهت از قبل برقرار است. پیام‌های مربوط به امتیازها، هدف‌های فروش، هدایا و اعتبارهای باشگاه رو همین‌جا دریافت می‌کنی."
)
CUSTOMER_CLUB_CONTACT_INVITE_REQUIRED_TEXT = (
    "برای اتصال به باشگاه مشتریان، باید اول از فروشگاه دعوت‌نامه و کد دعوت معتبر بگیری. "
    "فرستادن شماره به‌تنهایی حساب رو متصل نمی‌کنه."
)
CUSTOMER_CLUB_INVITE_CODE_PROMPT_TEXT = (
    "کد دعوتت تأیید شد. برای اطمینان از اینکه شماره متعلق به خودته، لطفاً شمارهٔ همراهت رو با دکمهٔ «اشتراک‌گذاری شمارهٔ من» بفرست. "
    "اتصال بعد از تطبیق شماره انجام می‌شه."
)
CUSTOMER_CLUB_INVITE_LINKED_TEXT = (
    "سلام {customer} عزیز! 🌹\n\n"
    "به باشگاه مشتریان رسم کاسبی خوش اومدی.\n\n"
    "اتصال شمارهٔ همراهت با موفقیت انجام شد و حساب باشگاهت به پروندهٔ خودت در فروشگاه وصل شد.\n\n"
    "از این به بعد پیام‌های مربوط به امتیازها، هدف‌های فروش، هدایا و اعتبارهای باشگاه رو همین‌جا دریافت می‌کنی.\n\n"
    "خوشحالیم که همراه مایی. ❤️\n"
    "باشگاه مشتریان؛ قدردان همراهی تو"
)

SSL_HELP_TEXT = ("گواهی HTTPS اتصال به بله تأیید نشد؛ این پیام به‌تنهایی به معنی اشتباه‌بودن توکن نیست. "
                 "برنامه گواهی‌های ویندوز، گواهی همراه برنامه و در صورت نصب، گواهی‌های certifi را بررسی می‌کند. "
                 "تاریخ و ساعت ویندوز را بررسی کنید و یک بار با اینترنت دیگری آزمایش کنید. اگر مشکل باقی ماند، "
                 "ممکن است آنتی‌ویروس، فیلترشکن یا پروکسی گواهی HTTPS را تغییر دهد. برای امنیت، اعتبارسنجی HTTPS "
                 "را خاموش نکنید.")


def _acquire_process_file_lock(path):
    """Try to acquire an OS-level exclusive lock shared by UI and background worker.

    Returns the open file handle when acquired, or None if another process owns it.
    The lock is advisory and deliberately non-blocking so UI operations never hang.
    """
    handle = None
    try:
        folder = os.path.dirname(os.path.abspath(path))
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
        handle = open(path, "a+b")
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except (OSError, IOError, ImportError):
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass
        return None


def _release_process_file_lock(handle):
    if handle is None:
        return
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except (OSError, IOError, ImportError):
        pass
    try:
        handle.close()
    except Exception:
        pass


class MessagingError(ValueError):
    """خطای قابل نمایش به کاربر؛ متن آن فارسی و بدون توکن است.

    ``retryable`` only describes whether an automatic queue retry may help. It
    never causes a message to switch to another delivery channel.
    """

    def __init__(self, message, retryable=False, retry_after=0):
        ValueError.__init__(self, message)
        self.retryable = bool(retryable)
        try:
            self.retry_after = max(0, min(int(retry_after or 0), 3600))
        except (TypeError, ValueError):
            self.retry_after = 0


class MessagingWebhookConflict(MessagingError):
    """Polling cannot consume updates while a webhook is configured."""


def _now():
    return datetime.now().astimezone()


def _stamp(moment=None):
    return (moment or _now()).isoformat(timespec="seconds")


def _parse_stamp(value):
    """Parse persisted timestamps into the machine-local aware timezone."""
    parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.astimezone()


def _new_id():
    return uuid.uuid4().hex


def _invitation_code_hash(code, salt):
    """Hash a short-lived invitation code; never persist its plaintext."""
    return hashlib.pbkdf2_hmac("sha256", str(code).encode("ascii"), bytes(salt), 80000).hex()


def _mask_phone(phone):
    phone = normalize_phone(phone)
    if not phone:
        return "نامعتبر"
    persian_digits = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
    return ("۰۹***" + phone[-4:]).translate(persian_digits)


def _scrub(text, token):
    text = str(text or "")
    if token:
        text = text.replace(token, "***")
    return text[:300]


_DIGIT_TABLE = {ord(c): str(i) for i, c in enumerate("۰۱۲۳۴۵۶۷۸۹")}
_DIGIT_TABLE.update({ord(c): str(i) for i, c in enumerate("٠١٢٣٤٥٦٧٨٩")})


def normalize_phone(value):
    """شمارهٔ موبایل ایران را به شکل یکتای ده‌رقمی ۹xxxxxxxxx برمی‌گرداند؛ نامعتبر یعنی رشتهٔ خالی."""
    digits = re.sub(r"\D", "", str(value or "").translate(_DIGIT_TABLE))
    if digits.startswith("0098"):
        digits = digits[4:]
    elif digits.startswith("98") and len(digits) == 12:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    return digits if len(digits) == 10 and digits.startswith("9") else ""


def _is_certificate_error(exc):
    reason = getattr(exc, "reason", exc)
    return isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(exc)


def _ssl_contexts(allow_insecure):
    """Try system trust, the app's bundled Mozilla CA roots, then certifi.

    Certificate checks and hostname validation remain enabled in every verified
    context. The bundled root file is also used by the Safir client and avoids
    depending only on the often-stale Windows 7 root store.
    """
    contexts = [ssl.create_default_context()]
    seen_paths = set()
    bundle_candidates = []
    try:
        bundle_candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "safir_ca_bundle.pem"))
    except Exception:
        pass
    frozen_root = getattr(sys, "_MEIPASS", "")
    if frozen_root:
        bundle_candidates.append(os.path.join(str(frozen_root), "rasme_shared_core", "safir_ca_bundle.pem"))
        bundle_candidates.append(os.path.join(str(frozen_root), "safir_ca_bundle.pem"))

    for candidate in bundle_candidates:
        if not candidate or not os.path.isfile(candidate):
            continue
        normalized = os.path.normcase(os.path.abspath(candidate))
        if normalized in seen_paths:
            continue
        try:
            context = ssl.create_default_context(cafile=candidate)
            if hasattr(ssl, "TLSVersion") and hasattr(context, "minimum_version"):
                context.minimum_version = ssl.TLSVersion.TLSv1_2
            contexts.append(context)
            seen_paths.add(normalized)
            # There is one bundled CA file; stop after the first valid location.
            break
        except (OSError, ssl.SSLError, ValueError):
            continue

    try:
        import certifi
        candidate = certifi.where()
        normalized = os.path.normcase(os.path.abspath(candidate))
        if normalized not in seen_paths:
            context = ssl.create_default_context(cafile=candidate)
            if hasattr(ssl, "TLSVersion") and hasattr(context, "minimum_version"):
                context.minimum_version = ssl.TLSVersion.TLSv1_2
            contexts.append(context)
            seen_paths.add(normalized)
    except Exception:
        pass

    if allow_insecure:
        # Only legacy callers that explicitly opt in can reach this context.
        insecure = ssl.create_default_context()
        insecure.check_hostname = False
        insecure.verify_mode = ssl.CERT_NONE
        contexts.append(insecure)
    return contexts


def _certificate_error_detail(exc, token):
    """Return a short certificate failure reason without exposing the token or URL."""
    reason = getattr(exc, "reason", None) or exc
    detail = _scrub(str(reason), token)
    detail = re.sub(r"https?://\S+", "[آدرس حذف شد]", detail)
    return detail[:220]


def _certificate_failure_message(details):
    message = SSL_HELP_TEXT
    detail = next((str(item).strip() for item in reversed(details) if str(item).strip()), "")
    if detail:
        message += "\nجزئیات تشخیص: {}".format(detail)
    return message


def default_bale_sender(token, method, payload=None, allow_insecure=False):
    """یک فراخوانی ساده به API ربات بله؛ نتیجهٔ JSON برمی‌گردد یا MessagingError."""
    url = "{}/bot{}/{}".format(BALE_API_BASE, token, method)
    data = json.dumps(payload or {}).encode("utf-8")
    certificate_failed = False
    certificate_details = []
    for context in _ssl_contexts(allow_insecure):
        request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS, context=context) as response:
                body = json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403, 404):
                raise MessagingError("توکن ربات پذیرفته نشد؛ آن را دوباره بررسی کنید.")
            retry_after = 0
            try:
                retry_after = int(exc.headers.get("Retry-After", "0"))
            except (AttributeError, TypeError, ValueError):
                retry_after = 0
            raise MessagingError(
                "پاسخ ناموفق از بله (کد {}).".format(exc.code),
                retryable=(exc.code == 429 or int(exc.code) >= 500),
                retry_after=retry_after,
            )
        except (urllib.error.URLError, ssl.SSLError, OSError, TimeoutError, ValueError) as exc:
            if _is_certificate_error(exc):
                certificate_failed = True
                certificate_details.append(_certificate_error_detail(exc, token))
                continue
            raise MessagingError(
                "اتصال به بله برقرار نشد؛ اینترنت را بررسی کنید. {}".format(_scrub(exc, token)),
                retryable=True,
            )
        if not body.get("ok", False):
            error_code = body.get("error_code")
            try:
                numeric_error = int(error_code or 0)
            except (TypeError, ValueError):
                numeric_error = 0
            description = str(body.get("description") or "")
            retryable = numeric_error == 429 or numeric_error >= 500
            lowered = description.lower()
            if any(word in lowered for word in ("too many requests", "temporarily unavailable", "try again", "timeout")):
                retryable = True
            raise MessagingError(
                "بله پیام را نپذیرفت: {}".format(_scrub(description, token)),
                retryable=retryable,
            )
        return body.get("result")
    if certificate_failed:
        raise MessagingError(_certificate_failure_message(certificate_details))
    raise MessagingError("اتصال به بله برقرار نشد.")



def default_bale_document_sender(token, chat_id, file_path, caption="", allow_insecure=False,
                                 timeout=DOCUMENT_UPLOAD_TIMEOUT_SECONDS):
    """Upload one local document with Bale's multipart sendDocument method."""
    path = Path(file_path)
    try:
        file_data = path.read_bytes()
    except OSError as exc:
        raise MessagingError("خواندن فایل گزارش برای ارسال ممکن نشد: {}".format(_scrub(exc, token)))
    if not file_data:
        raise MessagingError("فایل گزارش خالی است و ارسال نمی‌شود.")
    boundary = "----RasmeKasebi{}".format(uuid.uuid4().hex)
    mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    fields = [("chat_id", str(chat_id)), ("caption", str(caption or "")[:1024])]
    chunks = []
    for name, value in fields:
        chunks.extend((
            ("--" + boundary + "\r\n").encode("ascii"),
            ('Content-Disposition: form-data; name="{}"\r\n\r\n'.format(name)).encode("ascii"),
            str(value).encode("utf-8"), b"\r\n",
        ))
    chunks.extend((
        ("--" + boundary + "\r\n").encode("ascii"),
        ('Content-Disposition: form-data; name="document"; filename="{}"\r\n'.format(path.name.replace('"', "_")).encode("utf-8")),
        ("Content-Type: {}\r\n\r\n".format(mime_type)).encode("ascii"),
        file_data, b"\r\n", ("--" + boundary + "--\r\n").encode("ascii"),
    ))
    data = b"".join(chunks)
    url = "{}/bot{}/sendDocument".format(BALE_API_BASE, token)
    certificate_failed = False
    certificate_details = []
    for context in _ssl_contexts(allow_insecure):
        request = urllib.request.Request(
            url, data=data, headers={"Content-Type": "multipart/form-data; boundary={}".format(boundary)},
        )
        try:
            with urllib.request.urlopen(request, timeout=max(10, int(timeout)), context=context) as response:
                body = json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403, 404):
                raise MessagingError("توکن یا دسترسی ارسال فایل بله پذیرفته نشد.")
            raise MessagingError("ارسال فایل به بله ناموفق بود (کد {}).".format(exc.code))
        except (urllib.error.URLError, ssl.SSLError, OSError, TimeoutError, ValueError) as exc:
            if _is_certificate_error(exc):
                certificate_failed = True
                certificate_details.append(_certificate_error_detail(exc, token))
                continue
            raise MessagingError("اتصال برای ارسال فایل به بله برقرار نشد. {}".format(_scrub(exc, token)))
        if not body.get("ok", False):
            raise MessagingError("بله فایل را نپذیرفت: {}".format(_scrub(body.get("description"), token)))
        return body.get("result") or {}
    if certificate_failed:
        raise MessagingError(_certificate_failure_message(certificate_details))
    raise MessagingError("ارسال فایل به بله انجام نشد.")

def _split_message_chunks(text, max_chars=3600):
    """Split long Persian messages at line/word boundaries without dropping content."""
    value = str(text or "").strip()
    if not value:
        raise MessagingError("متن پیام خالی است.")
    chunks = []
    current = ""

    def add_piece(piece):
        nonlocal current
        piece = str(piece or "")
        if not piece:
            return
        if len(piece) > max_chars:
            words = piece.split(" ")
            carry = ""
            for word in words:
                if len(word) > max_chars:
                    if carry:
                        add_piece(carry)
                        carry = ""
                    for offset in range(0, len(word), max_chars):
                        add_piece(word[offset:offset + max_chars])
                    continue
                candidate = (carry + " " + word).strip()
                if carry and len(candidate) > max_chars:
                    add_piece(carry)
                    carry = word
                else:
                    carry = candidate
            if carry:
                add_piece(carry)
            return
        candidate = (current + "\n" + piece).strip() if current else piece
        if current and len(candidate) > max_chars:
            chunks.append(current)
            current = piece
        else:
            current = candidate

    for line in value.splitlines():
        add_piece(line)
    if current:
        chunks.append(current)
    if not chunks:
        chunks = [value[:max_chars]]
    return chunks


class BaleMessagingService(object):
    # OTP messages have a strict short lifetime. Ordinary business messages use
    # an automatic retry window instead of requiring a manager to press Retry.
    # These defaults apply to both the notification bot and the independent
    # customer-club bot because both use this same queue engine with separate DBs.
    OUTBOX_MAX_ATTEMPTS = 5  # Deliberately retained for OTP only.
    OUTBOX_RETRY_DELAYS_SECONDS = (10, 20, 40, 60)
    OUTBOX_AUTOMATIC_RETRY_DELAYS_SECONDS = (10, 30, 60, 120, 300, 600, 1800, 3600)
    OUTBOX_AUTOMATIC_MAX_ATTEMPTS = 100000
    OUTBOX_DEFAULT_RETRY_WINDOW_SECONDS = 72 * 60 * 60
    OTP_RETRY_WINDOW_SECONDS = 5 * 60

    def __init__(self, database_path, sender=None, allow_legacy_otp=False, external_token_provider=None,
                 customer_club_mode=False):
        raw_database_path = str(database_path or "").strip()
        # Pin the messaging store to an absolute profile path. Relative paths can
        # silently resolve to a different SQLite file when Windows launches the
        # same executable from a shortcut, a command window, or another folder.
        if raw_database_path in (":memory:", "") or raw_database_path.startswith("file:"):
            self.database_path = raw_database_path or ":memory:"
        else:
            self.database_path = str(Path(raw_database_path).expanduser().resolve())
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self._custom_sender = sender
        # Optional token provider keeps a second bot's DPAPI-protected token out
        # of its SQLite messaging database. The callback must return an active
        # token only while that bot is enabled and its module is licensed.
        self._external_token_provider = external_token_provider
        self.customer_club_mode = bool(customer_club_mode)
        self.contact_request_text = (CUSTOMER_CLUB_CONTACT_REQUEST_TEXT if self.customer_club_mode
                                     else CONTACT_REQUEST_TEXT)
        self.contact_linked_text = (CUSTOMER_CLUB_CONTACT_LINKED_TEXT if self.customer_club_mode
                                    else CONTACT_LINKED_TEXT)
        self.contact_invite_required_text = (CUSTOMER_CLUB_CONTACT_INVITE_REQUIRED_TEXT if self.customer_club_mode
                                             else CONTACT_INVITE_REQUIRED_TEXT)
        self.invite_code_prompt_text = (CUSTOMER_CLUB_INVITE_CODE_PROMPT_TEXT if self.customer_club_mode
                                        else INVITE_CODE_PROMPT_TEXT)
        self.invite_phone_mismatch_text = INVITE_PHONE_MISMATCH_TEXT
        self.invite_linked_text = (CUSTOMER_CLUB_INVITE_LINKED_TEXT if self.customer_club_mode
                                   else INVITE_LINKED_TEXT)
        # Production applications must never deliver OTPs through a business bot.
        # The opt-in exists solely for isolated regression tests of legacy outbox
        # migration/retry behavior; normal app construction leaves it disabled.
        self._allow_legacy_otp = bool(allow_legacy_otp)
        self._lock = threading.RLock()
        self._send_lock = threading.RLock()
        self._customer_report_handler = None
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS messaging_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS messaging_recipients(
                    id TEXT PRIMARY KEY, display_name TEXT NOT NULL, chat_id TEXT NOT NULL UNIQUE,
                    is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, created_by TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS messaging_outbox(
                    id TEXT PRIMARY KEY, recipient_id TEXT NOT NULL, recipient_name TEXT NOT NULL,
                    chat_id TEXT NOT NULL, message_text TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'manual',
                    status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, gregorian_date TEXT NOT NULL, sent_at TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL DEFAULT '', next_attempt_at TEXT NOT NULL DEFAULT '',
                    retry_until TEXT NOT NULL DEFAULT '', max_attempts INTEGER NOT NULL DEFAULT 5,
                    last_attempt_at TEXT NOT NULL DEFAULT '', related_ref TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_outbox_status ON messaging_outbox(status, created_at);
                CREATE TABLE IF NOT EXISTS messaging_event_log(
                    event TEXT NOT NULL, doc_id TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(event, doc_id)
                );
                CREATE TABLE IF NOT EXISTS messaging_contacts(
                    phone TEXT PRIMARY KEY, chat_id TEXT NOT NULL, display_name TEXT NOT NULL DEFAULT '',
                    linked_at TEXT NOT NULL, party_id TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS messaging_party_link_invites(
                    id TEXT PRIMARY KEY, party_id TEXT NOT NULL, party_name TEXT NOT NULL DEFAULT '',
                    expected_phone TEXT NOT NULL, code_salt BLOB NOT NULL, code_hash TEXT NOT NULL,
                    status TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
                    sent_at TEXT NOT NULL DEFAULT '', chat_id TEXT NOT NULL DEFAULT '',
                    mismatch_phone_masked TEXT NOT NULL DEFAULT '', last_error TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_party_link_invites_phone_time
                    ON messaging_party_link_invites(expected_phone, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_party_link_invites_status_expiry
                    ON messaging_party_link_invites(status, expires_at, created_at DESC);
                CREATE TABLE IF NOT EXISTS messaging_party_link_code_attempts(
                    chat_id TEXT PRIMARY KEY, window_start TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS messaging_document_log(
                    id TEXT PRIMARY KEY, party_id TEXT NOT NULL DEFAULT '', party_name TEXT NOT NULL DEFAULT '',
                    phone TEXT NOT NULL DEFAULT '', chat_id TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT '', file_name TEXT NOT NULL DEFAULT '',
                    caption TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, message_id TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, sent_at TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_messaging_document_log_created
                    ON messaging_document_log(created_at DESC);
                CREATE TABLE IF NOT EXISTS messaging_approvals(
                    id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    document_type TEXT NOT NULL,
                    document_id TEXT NOT NULL,
                    document_no TEXT NOT NULL DEFAULT '',
                    document_hash TEXT NOT NULL,
                    document_snapshot TEXT NOT NULL,
                    party_id TEXT NOT NULL,
                    party_name TEXT NOT NULL DEFAULT '',
                    phone TEXT NOT NULL DEFAULT '',
                    chat_id TEXT NOT NULL DEFAULT '',
                    request_text TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    sent_at TEXT NOT NULL DEFAULT '',
                    message_id TEXT NOT NULL DEFAULT '',
                    responded_at TEXT NOT NULL DEFAULT '',
                    response TEXT NOT NULL DEFAULT '',
                    response_note TEXT NOT NULL DEFAULT '',
                    callback_user_id TEXT NOT NULL DEFAULT '',
                    callback_user_name TEXT NOT NULL DEFAULT '',
                    callback_update_id TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL DEFAULT '',
                    parent_approval_id TEXT NOT NULL DEFAULT '',
                    request_kind TEXT NOT NULL DEFAULT 'initial'
                );
                CREATE INDEX IF NOT EXISTS idx_messaging_approvals_document
                    ON messaging_approvals(document_type, document_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_messaging_approvals_pending
                    ON messaging_approvals(status, expires_at, created_at);
                CREATE TABLE IF NOT EXISTS messaging_approval_followups(
                    id TEXT PRIMARY KEY,
                    approval_id TEXT NOT NULL,
                    document_type TEXT NOT NULL,
                    document_id TEXT NOT NULL,
                    document_no TEXT NOT NULL DEFAULT '',
                    document_hash TEXT NOT NULL,
                    party_id TEXT NOT NULL,
                    party_name TEXT NOT NULL DEFAULT '',
                    phone TEXT NOT NULL DEFAULT '',
                    chat_id TEXT NOT NULL DEFAULT '',
                    message_kind TEXT NOT NULL DEFAULT 'correction',
                    message_text TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    sent_at TEXT NOT NULL DEFAULT '',
                    message_id TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_messaging_approval_followups_parent
                    ON messaging_approval_followups(approval_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS messaging_approval_notifications(
                    id TEXT PRIMARY KEY,
                    approval_id TEXT NOT NULL,
                    notification_kind TEXT NOT NULL,
                    document_type TEXT NOT NULL DEFAULT '',
                    document_id TEXT NOT NULL DEFAULT '',
                    document_no TEXT NOT NULL DEFAULT '',
                    reference_document_no TEXT NOT NULL DEFAULT '',
                    phone TEXT NOT NULL DEFAULT '',
                    chat_id TEXT NOT NULL DEFAULT '',
                    message_text TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    sent_at TEXT NOT NULL DEFAULT '',
                    message_id TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    UNIQUE(approval_id, notification_kind)
                );
                CREATE INDEX IF NOT EXISTS idx_messaging_approval_notifications_parent
                    ON messaging_approval_notifications(approval_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS messaging_customer_report_requests(
                    id TEXT PRIMARY KEY, party_id TEXT NOT NULL DEFAULT '', chat_id TEXT NOT NULL DEFAULT '',
                    role_code TEXT NOT NULL DEFAULT '', report_code TEXT NOT NULL DEFAULT '',
                    start_date TEXT NOT NULL DEFAULT '', end_date TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL, result_note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_customer_report_requests_created
                    ON messaging_customer_report_requests(created_at DESC);
                CREATE TABLE IF NOT EXISTS messaging_customer_report_sessions(
                    chat_id TEXT PRIMARY KEY, party_id TEXT NOT NULL, role_code TEXT NOT NULL DEFAULT '',
                    report_code TEXT NOT NULL DEFAULT '', step TEXT NOT NULL, start_date TEXT NOT NULL DEFAULT '',
                    end_date TEXT NOT NULL DEFAULT '', period_label TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messaging_customer_report_subscriptions(
                    id TEXT PRIMARY KEY, party_id TEXT NOT NULL, chat_id TEXT NOT NULL,
                    role_code TEXT NOT NULL, period TEXT NOT NULL CHECK(period IN ('weekly','monthly')),
                    report_code TEXT NOT NULL DEFAULT 'statement', is_active INTEGER NOT NULL DEFAULT 1,
                    consent_at TEXT NOT NULL, last_sent_at TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
                    UNIQUE(party_id, role_code, period)
                );
                CREATE INDEX IF NOT EXISTS idx_customer_report_subscriptions_due
                    ON messaging_customer_report_subscriptions(is_active,period,last_sent_at);
                CREATE TABLE IF NOT EXISTS messaging_operator_inbox(
                    id TEXT PRIMARY KEY,
                    source_key TEXT NOT NULL UNIQUE,
                    source_update_id TEXT NOT NULL DEFAULT '',
                    party_id TEXT NOT NULL DEFAULT '',
                    party_name TEXT NOT NULL DEFAULT '',
                    phone TEXT NOT NULL DEFAULT '',
                    chat_id TEXT NOT NULL,
                    sender_name TEXT NOT NULL DEFAULT '',
                    message_text TEXT NOT NULL,
                    message_kind TEXT NOT NULL DEFAULT 'message',
                    related_approval_id TEXT NOT NULL DEFAULT '',
                    document_type TEXT NOT NULL DEFAULT '',
                    document_id TEXT NOT NULL DEFAULT '',
                    document_no TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'needs_reply',
                    received_at TEXT NOT NULL,
                    popup_notified_at TEXT NOT NULL DEFAULT '',
                    reply_text TEXT NOT NULL DEFAULT '',
                    replied_at TEXT NOT NULL DEFAULT '',
                    replied_by TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_operator_inbox_status_received
                    ON messaging_operator_inbox(status,received_at DESC);
                CREATE TABLE IF NOT EXISTS messaging_operator_inbox_replies(
                    id TEXT PRIMARY KEY,
                    inbox_id TEXT NOT NULL,
                    reply_text TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'sending',
                    created_at TEXT NOT NULL,
                    sent_at TEXT NOT NULL DEFAULT '',
                    sent_message_id TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_operator_inbox_replies_parent
                    ON messaging_operator_inbox_replies(inbox_id,created_at,id);
            """)
            # Preserve the reply that older versions stored only on the inbox
            # row. The deterministic legacy ID makes this migration idempotent
            # and allows later follow-up replies without overwriting history.
            legacy_replies = conn.execute(
                "SELECT id,reply_text,replied_at,replied_by FROM messaging_operator_inbox "
                "WHERE status='replied' AND TRIM(COALESCE(reply_text,''))<>''"
            ).fetchall()
            for legacy in legacy_replies:
                legacy_id = "legacy:" + str(legacy["id"])
                legacy_stamp = str(legacy["replied_at"] or _stamp())
                conn.execute(
                    "INSERT OR IGNORE INTO messaging_operator_inbox_replies(" 
                    "id,inbox_id,reply_text,status,created_at,sent_at,sent_message_id,last_error,created_by) "
                    "VALUES(?,?,?,'sent',?,?, '', '', ?)",
                    (legacy_id, str(legacy["id"]), str(legacy["reply_text"]),
                     legacy_stamp, legacy_stamp, str(legacy["replied_by"] or "")),
                )
            # Migration: Safir credentials are centrally managed only. Erase any
            # legacy per-business access key from the local desktop database.
            conn.execute("UPDATE messaging_settings SET value='' WHERE key='safir_api_access_key'")
            contact_columns = {row["name"] for row in conn.execute("PRAGMA table_info(messaging_contacts)").fetchall()}
            if "party_id" not in contact_columns:
                conn.execute("ALTER TABLE messaging_contacts ADD COLUMN party_id TEXT NOT NULL DEFAULT ''")
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(messaging_outbox)").fetchall()}
            if "phone" not in columns:
                conn.execute("ALTER TABLE messaging_outbox ADD COLUMN phone TEXT NOT NULL DEFAULT ''")
            if "party_id" not in columns:
                conn.execute("ALTER TABLE messaging_outbox ADD COLUMN party_id TEXT NOT NULL DEFAULT ''")
            # Durable retry scheduling was added after the initial outbox. Add
            # fields individually so existing installations keep all messages.
            outbox_additions = (
                ("next_attempt_at", "TEXT NOT NULL DEFAULT ''"),
                ("retry_until", "TEXT NOT NULL DEFAULT ''"),
                ("max_attempts", "INTEGER NOT NULL DEFAULT 5"),
                ("last_attempt_at", "TEXT NOT NULL DEFAULT ''"),
                ("related_ref", "TEXT NOT NULL DEFAULT ''"),
            )
            for column_name, declaration in outbox_additions:
                if column_name not in columns:
                    conn.execute("ALTER TABLE messaging_outbox ADD COLUMN {} {}".format(
                        column_name, declaration))
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_outbox_due ON messaging_outbox(status,next_attempt_at,created_at)"
            )
            approval_columns = {row["name"] for row in conn.execute(
                "PRAGMA table_info(messaging_approvals)").fetchall()}
            if "parent_approval_id" not in approval_columns:
                conn.execute("ALTER TABLE messaging_approvals ADD COLUMN parent_approval_id TEXT NOT NULL DEFAULT ''")
            if "request_kind" not in approval_columns:
                conn.execute("ALTER TABLE messaging_approvals ADD COLUMN request_kind TEXT NOT NULL DEFAULT 'initial'")
            # Migration: make pre-existing disputed approval replies visible to
            # the operator inbox once. A previously sent follow-up counts as an
            # operator response, so it is not shown as a new unanswered item.
            existing_disputes = conn.execute("""SELECT a.* FROM messaging_approvals a
                WHERE a.status='disputed' AND TRIM(COALESCE(a.response_note,''))<>''
                  AND NOT EXISTS (SELECT 1 FROM messaging_approval_followups f
                    WHERE f.approval_id=a.id AND f.status='sent')
                ORDER BY COALESCE(NULLIF(a.responded_at,''),a.created_at),a.id""").fetchall()
            for dispute in existing_disputes:
                conn.execute("""INSERT OR IGNORE INTO messaging_operator_inbox(
                    id,source_key,source_update_id,party_id,party_name,phone,chat_id,sender_name,
                    message_text,message_kind,related_approval_id,document_type,document_id,document_no,
                    status,received_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (_new_id(), "approval:" + str(dispute["id"]),
                     str(dispute["callback_update_id"] or ""), str(dispute["party_id"] or ""),
                     str(dispute["party_name"] or ""), str(dispute["phone"] or ""),
                     str(dispute["chat_id"] or ""), str(dispute["callback_user_name"] or ""),
                     str(dispute["response_note"] or ""), "approval_dispute", str(dispute["id"]),
                     str(dispute["document_type"] or ""), str(dispute["document_id"] or ""),
                     str(dispute["document_no"] or ""), "needs_reply",
                     str(dispute["responded_at"] or dispute["created_at"] or _stamp())))

    def _connect(self):
        conn = sqlite3.connect(self.database_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _call(self, token, method, payload=None):
        if self._custom_sender is not None:
            return self._custom_sender(token, method, payload)
        with self._lock, self._connect() as conn:
            insecure = self._get(conn, "allow_insecure_tls", "0") == "1"
        return default_bale_sender(token, method, payload, allow_insecure=insecure)

    # ----- تنظیمات -----
    def _get(self, conn, key, default=""):
        row = conn.execute("SELECT value FROM messaging_settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def _set(self, conn, key, value):
        conn.execute("INSERT INTO messaging_settings(key,value) VALUES(?,?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))

    def get_settings(self):
        """Return public settings only; never reveal an externally supplied bot token."""
        with self._lock, self._connect() as conn:
            if callable(self._external_token_provider):
                try:
                    token = str(self._external_token_provider() or "")
                except Exception:
                    token = ""
            else:
                token = self._get(conn, "bot_token")
            return {"enabled": self._get(conn, "enabled", "0") == "1", "has_token": bool(token),
                    "token_hint": ("****" + token[-4:]) if len(token) >= 8 else ("****" if token else ""),
                    "bot_username": self._get(conn, "bot_username"),
                    "bot_id": self._get(conn, "bot_id"),
                    "allow_insecure_tls": self._get(conn, "allow_insecure_tls", "0") == "1"}

    def configure_external_bot(self, enabled, bot_id="", bot_username=""):
        """Configure an externally token-managed bot without storing its token.

        Only a successfully validated, non-empty bot identity replaces the saved
        identity. When a different bot is selected, old contacts and pending
        invitations/outbox items are revoked so they cannot leak to unrelated chats.
        """
        if not callable(self._external_token_provider):
            raise MessagingError("این سرویس برای تنظیم ربات با توکن محافظت‌شده پیکربندی نشده است.")
        requested_id = str(bot_id or "").strip()
        requested_username = str(bot_username or "").strip().lstrip("@")
        ready = bool(enabled and requested_id and requested_username)
        with self._lock, self._connect() as conn:
            old_id = str(self._get(conn, "bot_id") or "").strip()
            if requested_id:
                if old_id and old_id != requested_id:
                    reason = "هویت ربات تغییر کرد؛ دعوت‌ها و اتصال‌های قبلی باطل شدند."
                    conn.execute("DELETE FROM messaging_contacts")
                    conn.execute("UPDATE messaging_recipients SET is_active=0")
                    conn.execute(
                        "UPDATE messaging_party_link_invites SET status='revoked',last_error=?,updated_at=? "
                        "WHERE status IN ('prepared','sent','awaiting_contact')",
                        (reason, _stamp()),
                    )
                    conn.execute(
                        "UPDATE messaging_outbox SET status=?,last_error=?,message_text=CASE "
                        "WHEN category='otp' THEN '' ELSE message_text END "
                        "WHERE status IN (?,?)",
                        (STATUS_CANCELLED, reason, STATUS_PENDING, STATUS_AWAITING),
                    )
                    conn.execute("UPDATE messaging_settings SET value='0' WHERE key='last_update_id'")
                    conn.execute("UPDATE messaging_customer_report_subscriptions SET is_active=0")
                self._set(conn, "bot_id", requested_id)
                self._set(conn, "bot_username", requested_username)
            elif not old_id:
                self._set(conn, "bot_id", "")
                self._set(conn, "bot_username", "")
            # No bot token is ever inserted into messaging_settings in this mode.
            self._set(conn, "bot_token", "")
            self._set(conn, "enabled", "1" if ready else "0")
        return {"enabled": ready, "bot_id": requested_id, "bot_username": requested_username}

    def _external_token_available(self):
        if callable(self._external_token_provider):
            try:
                return bool(str(self._external_token_provider() or "").strip())
            except Exception:
                return False
        return bool(self._get_from_database_token())

    def _get_from_database_token(self):
        with self._lock, self._connect() as conn:
            return self._get(conn, "bot_token")

    def save_safir_access_key(self, api_access_key, clear=False):
        """Compatibility shim: prevent per-install credentials and scrub legacy values."""
        with self._lock, self._connect() as conn:
            self._set(conn, "safir_api_access_key", "")
        if clear:
            return self.get_settings()
        raise MessagingError(
            "تنظیم کلید سفیر از نرم‌افزار حذف شده است؛ کلید فقط باید در تنظیمات محرمانهٔ سرور مرکزی قرار بگیرد."
        )

    def send_safir_message(self, phone, message_text, request_id=""):
        """Disabled legacy route; all direct-to-phone Safir delivery is server-side."""
        with self._lock, self._connect() as conn:
            self._set(conn, "safir_api_access_key", "")
        raise MessagingError(
            "ارسال مستقیم با کلید سفیر محلی غیرفعال است؛ برای ارسال امن از درگاه مرکزی استفاده کنید."
        )

    def create_party_link_invite(self, party, actor=""):
        """Create a single-use, ten-minute invitation code tied to one party and phone."""
        party = dict(party or {})
        party_id = str(party.get("id") or "").strip()
        phone = normalize_phone(party.get("mobile"))
        party_name = str(party.get("display_name") or "طرف حساب").strip()
        if not party_id:
            raise MessagingError("ابتدا اطلاعات طرف حساب را ذخیره کنید؛ دعوت بدون شناسهٔ پرونده مجاز نیست.")
        if not phone:
            raise MessagingError("برای این پرونده شمارهٔ همراه معتبر ثبت نشده است.")
        now = _now()
        now_text = _stamp(now)
        hour_ago = _stamp(now - timedelta(hours=1))
        code = "{:08d}".format(secrets.randbelow(100000000))
        salt = secrets.token_bytes(16)
        invite_id = _new_id()
        expires_at = _stamp(now + timedelta(minutes=10))
        with self._lock, self._connect() as conn:
            recent = conn.execute(
                "SELECT COUNT(*) FROM messaging_party_link_invites WHERE expected_phone=? AND created_at>=?",
                (phone, hour_ago),
            ).fetchone()[0]
            if int(recent or 0) >= 5:
                raise MessagingError("برای این شماره در یک ساعت بیش از حد دعوت صادر شده است؛ بعداً دوباره تلاش کنید.")
            conn.execute(
                "UPDATE messaging_party_link_invites SET status='revoked',last_error=?,updated_at=? "
                "WHERE (party_id=? OR expected_phone=?) AND status IN ('prepared','sent','awaiting_contact')",
                ("دعوت تازه صادر شد و کد قبلی باطل شد.", now_text, party_id, phone),
            )
            conn.execute(
                "INSERT INTO messaging_party_link_invites(id,party_id,party_name,expected_phone,code_salt,code_hash,status,created_at,expires_at,created_by,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (invite_id, party_id, party_name, phone, salt, _invitation_code_hash(code, salt),
                 "prepared", now_text, expires_at, str(actor or ""), now_text),
            )
        return {"id": invite_id, "code": code, "party_id": party_id, "party_name": party_name,
                "phone": phone, "expires_at": expires_at, "status": "prepared"}

    def update_party_link_invite(self, invite_id, status, error="", chat_id="", mismatch_phone=""):
        allowed = {"prepared", "sent", "awaiting_contact", "linked", "mismatch", "expired", "failed", "revoked"}
        status = str(status or "").strip().lower()
        if status not in allowed:
            raise MessagingError("وضعیت دعوت معتبر نیست.")
        now_text = _stamp()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT id FROM messaging_party_link_invites WHERE id=?", (str(invite_id),)).fetchone()
            if not row:
                return False
            conn.execute(
                "UPDATE messaging_party_link_invites SET status=?,last_error=?,chat_id=CASE WHEN ?<>'' THEN ? ELSE chat_id END,"
                "mismatch_phone_masked=CASE WHEN ?<>'' THEN ? ELSE mismatch_phone_masked END,"
                "sent_at=CASE WHEN ?='sent' THEN ? ELSE sent_at END,updated_at=? WHERE id=?",
                (status, str(error or "")[:300], str(chat_id or ""), str(chat_id or ""),
                 str(mismatch_phone or ""), str(mismatch_phone or ""), status, now_text, now_text, str(invite_id)),
            )
        return True

    def latest_party_link_invite(self, party_id):
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id,party_id,party_name,expected_phone,status,created_at,expires_at,sent_at,chat_id,"
                "mismatch_phone_masked,last_error,created_by,attempts,updated_at "
                "FROM messaging_party_link_invites WHERE party_id=? ORDER BY created_at DESC LIMIT 1",
                (str(party_id or ""),),
            ).fetchone()
        return dict(row) if row else None

    def get_approval_settings(self):
        """Return digital-acknowledgement options; all request types default to off."""
        keys = ("enabled", "consignment_owner", "sales_invoice_customer",
                "sales_delivery_customer", "sales_proforma_customer")
        with self._lock, self._connect() as conn:
            return {key: self._get(conn, "approval_" + key, "0") == "1" for key in keys}

    def save_approval_settings(self, settings):
        settings = dict(settings or {})
        keys = ("enabled", "consignment_owner", "sales_invoice_customer",
                "sales_delivery_customer", "sales_proforma_customer")
        with self._lock, self._connect() as conn:
            for key in keys:
                self._set(conn, "approval_" + key, "1" if settings.get(key) else "0")

    # ----- گزارش‌های خودخدمت مشتریان در بله -----
    CUSTOMER_REPORT_SETTING_DEFAULTS = {
        "enabled": False,
        "role_cargo_owner": False, "role_customer": False, "role_supplier": False,
        "scheduled_enabled": False, "weekly_enabled": False, "monthly_enabled": False,
    }

    def set_customer_report_handler(self, handler):
        self._customer_report_handler = handler

    def get_customer_report_settings(self):
        keys = dict(self.CUSTOMER_REPORT_SETTING_DEFAULTS)
        with self._lock, self._connect() as conn:
            result = {key: self._get(conn, "customer_reports_" + key,
                                     "1" if default else "0") == "1"
                      for key, default in keys.items()}
            for role, codes in {
                "cargo_owner": ("consignments", "inventory", "owner_sales", "settlement", "returns", "statement", "documents"),
                "customer": ("sales_invoices", "deliveries", "statement", "cash_activity", "sales_returns", "documents"),
                "supplier": ("purchase_invoices", "statement", "payments", "documents"),
            }.items():
                for code in codes:
                    setting_key = "report_{}_{}".format(role, code)
                    result[setting_key] = self._get(conn, "customer_reports_" + setting_key, "1") == "1"
        return result

    def save_customer_report_settings(self, settings):
        incoming = dict(settings or {})
        current = self.get_customer_report_settings()
        valid = set(current)
        with self._lock, self._connect() as conn:
            for key in valid:
                if key in incoming:
                    self._set(conn, "customer_reports_" + key,
                              "1" if bool(incoming.get(key)) else "0")

    def has_customer_reports_enabled(self):
        return bool(self.get_customer_report_settings().get("enabled"))

    def has_pending_customer_report_work(self):
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM messaging_customer_report_subscriptions WHERE is_active=1 LIMIT 1"
            ).fetchone()
            return bool(row)

    def log_customer_report_request(self, party_id, chat_id, role_code, report_code,
                                    start_date, end_date, status, result_note):
        import uuid
        request_id = str(uuid.uuid4())
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO messaging_customer_report_requests(id,party_id,chat_id,role_code,report_code,"
                "start_date,end_date,status,result_note,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (request_id, str(party_id or ""), str(chat_id or ""), str(role_code or ""),
                 str(report_code or ""), str(start_date or ""), str(end_date or ""),
                 str(status or "started"), str(result_note or "")[:500], _stamp()),
            )
        return request_id

    def update_customer_report_request(self, party_id, chat_id, role_code, report_code,
                                       start_date, end_date, status, result_note):
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM messaging_customer_report_requests WHERE party_id=? AND chat_id=? "
                "AND role_code=? AND report_code=? AND start_date=? AND end_date=? "
                "ORDER BY created_at DESC LIMIT 1",
                (str(party_id or ""), str(chat_id or ""), str(role_code or ""), str(report_code or ""),
                 str(start_date or ""), str(end_date or "")),
            ).fetchone()
            if row:
                conn.execute("UPDATE messaging_customer_report_requests SET status=?,result_note=? WHERE id=?",
                             (str(status or ""), str(result_note or "")[:500], row["id"]))
            else:
                self.log_customer_report_request(party_id, chat_id, role_code, report_code,
                    start_date, end_date, status, result_note)

    def list_customer_report_requests(self, limit=200):
        try:
            limit = max(1, min(int(limit), 1000))
        except (TypeError, ValueError):
            limit = 200
        with self._lock, self._connect() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM messaging_customer_report_requests ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()]

    def save_customer_report_session(self, chat_id, party_id, role_code, report_code, step,
                                     start_date="", end_date="", period_label=""):
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO messaging_customer_report_sessions(chat_id,party_id,role_code,report_code,step,"
                "start_date,end_date,period_label,updated_at) VALUES(?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(chat_id) DO UPDATE SET party_id=excluded.party_id,role_code=excluded.role_code,"
                "report_code=excluded.report_code,step=excluded.step,start_date=excluded.start_date,"
                "end_date=excluded.end_date,period_label=excluded.period_label,updated_at=excluded.updated_at",
                (str(chat_id), str(party_id), str(role_code or ""), str(report_code or ""), str(step),
                 str(start_date or ""), str(end_date or ""), str(period_label or ""), _stamp()),
            )

    def get_customer_report_session(self, chat_id):
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM messaging_customer_report_sessions WHERE chat_id=?",
                               (str(chat_id),)).fetchone()
            return dict(row) if row else None

    def save_customer_report_subscription(self, party_id, chat_id, role_code, period, report_code="statement"):
        import uuid
        now = _stamp()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO messaging_customer_report_subscriptions(id,party_id,chat_id,role_code,period,"
                "report_code,is_active,consent_at,last_sent_at,created_at) VALUES(?,?,?,?,?,?,1,?,?,?) "
                "ON CONFLICT(party_id,role_code,period) DO UPDATE SET chat_id=excluded.chat_id,"
                "report_code=excluded.report_code,is_active=1,consent_at=excluded.consent_at,last_sent_at=excluded.last_sent_at,created_at=excluded.created_at",
                (str(uuid.uuid4()), str(party_id), str(chat_id), str(role_code), str(period),
                 str(report_code), now, now, now),
            )

    def remove_customer_report_subscription(self, party_id, role_code=""):
        with self._lock, self._connect() as conn:
            if role_code:
                conn.execute("UPDATE messaging_customer_report_subscriptions SET is_active=0 WHERE party_id=? AND role_code=?",
                             (str(party_id), str(role_code)))
            else:
                conn.execute("UPDATE messaging_customer_report_subscriptions SET is_active=0 WHERE party_id=?",
                             (str(party_id),))

    def list_customer_report_subscriptions(self, active_only=False):
        sql = "SELECT * FROM messaging_customer_report_subscriptions"
        if active_only:
            sql += " WHERE is_active=1"
        with self._lock, self._connect() as conn:
            return [dict(row) for row in conn.execute(sql + " ORDER BY created_at DESC").fetchall()]

    def mark_customer_report_subscription_sent(self, subscription_id):
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE messaging_customer_report_subscriptions SET last_sent_at=? WHERE id=?",
                         (_stamp(), str(subscription_id)))

    def current_bot_token(self):
        with self._lock, self._connect() as conn:
            return self._token(conn)

    def customer_contact_for_chat(self, chat_id):
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM messaging_contacts WHERE chat_id=? ORDER BY linked_at DESC LIMIT 2",
                                (str(chat_id),)).fetchall()
            # Never guess which person owns a shared chat if legacy data is ambiguous.
            return dict(rows[0]) if len(rows) == 1 else None

    def _insert_operator_inbox_conn(self, conn, source_key, chat_id, message_text,
                                    party_id="", party_name="", phone="", sender_name="",
                                    message_kind="message", related_approval_id="",
                                    document_type="", document_id="", document_no="",
                                    source_update_id="", received_at=None):
        """Idempotently persist an incoming linked-customer message for an operator."""
        source_key = str(source_key or "").strip()
        if not source_key:
            source_key = "message:" + _new_id()
        text = str(message_text or "").strip()[:MAX_MESSAGE_LENGTH]
        if not text:
            return None
        item_id = _new_id()
        conn.execute("""INSERT OR IGNORE INTO messaging_operator_inbox(
            id,source_key,source_update_id,party_id,party_name,phone,chat_id,sender_name,
            message_text,message_kind,related_approval_id,document_type,document_id,document_no,
            status,received_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (item_id, source_key, str(source_update_id or ""), str(party_id or ""),
             str(party_name or ""), str(phone or ""), str(chat_id or ""),
             str(sender_name or ""), text, str(message_kind or "message"),
             str(related_approval_id or ""), str(document_type or ""),
             str(document_id or ""), str(document_no or ""), "needs_reply",
             str(received_at or _stamp())))
        row = conn.execute("SELECT id FROM messaging_operator_inbox WHERE source_key=?", (source_key,)).fetchone()
        return str(row["id"]) if row else None

    @staticmethod
    def _is_operator_inbox_candidate(text):
        """Filter bot commands/menu labels; only free-form linked-user messages need review."""
        value = str(text or "").strip()
        if not value or value.startswith("/"):
            return False
        normalized = value.replace("ي", "ی").replace("ك", "ک").replace("‌", " ")
        normalized = " ".join(normalized.split()).casefold()
        ignored = {
            # Navigation / connection commands and common keyboard labels.
            "گزارش های من", "گزارش‌های من", "گزارشهای من", "قطع ارتباط", "لغو اتصال",
            "بازگشت", "بازگشت به منو", "بازگشت به منوی اصلی", "منوی اصلی", "منو",
            "راهنما", "شروع", "اشتراک‌گذاری شمارهٔ من", "اشتراک گذاری شماره من",
            "گزارش pdf", "دریافت pdf", "ارسال pdf", "pdf", "خروج",
            # Report navigation controls; these are not free-form customer messages.
            "۷ روز اخیر", "7 روز اخیر", "ماه جاری", "ماه قبل", "بازه دلخواه",
            "بازه دلخواه زمانی", "تمام سوابق", "همه", "بدون محدودیت زمانی",
            "گزارش هفتگی", "فعال سازی گزارش هفتگی", "گزارش ماهانه",
            "فعال سازی گزارش ماهانه", "لغو گزارش دوره ای", "لغو اشتراک گزارش",
            "محموله های من", "مانده محموله های امانی من", "فروش بارهای من",
            "صورتحساب و وضعیت تسویه من", "عودت، کسری و خسارت", "گردش حساب من",
            "اسناد من", "فاکتورهای من", "وضعیت سفارش و تحویل", "صورتحساب من",
            "دریافت ها و پرداخت های من", "برگشت از فروش من", "فاکتورهای خرید من",
            "پرداخت های من", "اسناد خرید من", "نقش: صاحب بار", "نقش: خریدار",
            "نقش: تأمین کننده", "نقش صاحب بار", "نقش خریدار", "نقش تأمین کننده",
        }
        return normalized not in ignored

    def _capture_operator_inbox_message(self, update_id, chat_id, sender_id, sender_name, text, message=None):
        """Save free-form messages only from a single, exactly linked private chat."""
        if not chat_id or str(chat_id) != str(sender_id or "") or not self._is_operator_inbox_candidate(text):
            return None
        with self._lock, self._connect() as conn:
            contacts = conn.execute(
                "SELECT * FROM messaging_contacts WHERE chat_id=? AND TRIM(COALESCE(party_id,''))<>'' "
                "ORDER BY linked_at DESC LIMIT 2", (str(chat_id),)
            ).fetchall()
            if len(contacts) != 1:
                return None
            contact = dict(contacts[0])
            source_update = str(update_id or "")
            message_id = str((message or {}).get("message_id") or "")
            source_key = ("update:" + source_update) if source_update else (
                "message:{}:{}".format(chat_id, message_id or hashlib.sha256(str(text).encode('utf-8')).hexdigest()[:20]))
            item_id = self._insert_operator_inbox_conn(
                conn, source_key, chat_id, text,
                party_id=contact.get("party_id"), party_name=contact.get("display_name"),
                phone=contact.get("phone"), sender_name=sender_name or contact.get("display_name"),
                message_kind="customer_message", source_update_id=source_update,
            )
            row = conn.execute("SELECT id FROM messaging_operator_inbox WHERE source_key=?", (source_key,)).fetchone()
            return str(row["id"]) if row else item_id

    def list_operator_inbox(self, status="needs_reply", limit=200):
        """List incoming messages for the operator popup without exposing bot tokens."""
        try:
            limit = max(1, min(int(limit), 1000))
        except (TypeError, ValueError):
            limit = 200
        if status == "all":
            where, params = "", ()
        elif status == "open":
            where, params = " WHERE status IN ('needs_reply','sending')", ()
        else:
            where, params = " WHERE status=?", (str(status or "needs_reply"),)
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM messaging_operator_inbox" + where +
                                " ORDER BY received_at DESC,id DESC LIMIT ?", params + (limit,)).fetchall()
            result = [dict(row) for row in rows]
            if result:
                ids = [str(row.get("id") or "") for row in result]
                placeholders = ",".join("?" for _ in ids)
                history_rows = conn.execute(
                    "SELECT inbox_id,reply_text,status,created_at,sent_at,sent_message_id,last_error,created_by "
                    "FROM messaging_operator_inbox_replies WHERE inbox_id IN ({}) "
                    "ORDER BY created_at,id".format(placeholders), ids,
                ).fetchall()
                history = {}
                for history_row in history_rows:
                    item = dict(history_row)
                    parent_id = str(item.pop("inbox_id") or "")
                    history.setdefault(parent_id, []).append(item)
                for row in result:
                    existing_history = history.get(str(row.get("id") or ""), [])
                    # Rows created by an already-running pre-migration process
                    # may not have been present when the history table was
                    # first created. Expose their legacy single reply now;
                    # the deterministic migration will persist it on next
                    # initialization without duplicating this UI fallback.
                    if (not existing_history and row.get("status") == "replied"
                            and str(row.get("reply_text") or "").strip()):
                        legacy_stamp = str(row.get("replied_at") or row.get("received_at") or "")
                        legacy_id = "legacy:" + str(row.get("id") or "")
                        conn.execute(
                            "INSERT OR IGNORE INTO messaging_operator_inbox_replies(" 
                            "id,inbox_id,reply_text,status,created_at,sent_at,sent_message_id,last_error,created_by) "
                            "VALUES(?,?,?,'sent',?,?, '', '', ?)",
                            (legacy_id, str(row.get("id") or ""), str(row.get("reply_text") or ""),
                             legacy_stamp, legacy_stamp, str(row.get("replied_by") or "")),
                        )
                        existing_history = [{
                            "reply_text": str(row.get("reply_text") or ""),
                            "status": "sent",
                            "created_at": legacy_stamp,
                            "sent_at": legacy_stamp,
                            "sent_message_id": "",
                            "last_error": "",
                            "created_by": str(row.get("replied_by") or ""),
                        }]
                    row["reply_history"] = existing_history
        return result

    def mark_operator_inbox_notified(self, item_ids):
        ids = list(dict.fromkeys(str(item or "").strip() for item in (item_ids or ()) if str(item or "").strip()))
        if not ids:
            return 0
        now = _stamp()
        changed = 0
        with self._lock, self._connect() as conn:
            for item_id in ids:
                cursor = conn.execute("UPDATE messaging_operator_inbox SET popup_notified_at=? "
                                      "WHERE id=? AND status='needs_reply' AND popup_notified_at=''",
                                      (now, item_id))
                changed += max(0, cursor.rowcount)
        return changed

    def reply_operator_inbox(self, item_id, reply_text, actor=""):
        """Send and durably record one reply to a linked chat; never infer a chat destination."""
        message = self._clean_message(reply_text)
        if len(message) > 4000:
            raise MessagingError("پاسخ باید حداکثر ۴۰۰۰ نویسه باشد.")
        if not self._send_lock.acquire(timeout=20):
            raise MessagingError("سرویس بله مشغول است؛ چند لحظه بعد دوباره پاسخ را ارسال کنید.")
        process_lock = None
        token = ""
        try:
            # Keep replies serialized with the headless background sender as well
            # as the UI queue worker; this prevents competing Bot API calls.
            if self.database_path not in (":memory:", "") and not self.database_path.startswith("file:"):
                process_lock = _acquire_process_file_lock(self.database_path + ".outbox.lock")
                if process_lock is None:
                    raise MessagingError("سرویس ارسال بله در حال کار است؛ چند ثانیه بعد دوباره تلاش کنید.")
            with self._lock, self._connect() as conn:
                row = conn.execute("SELECT * FROM messaging_operator_inbox WHERE id=?", (str(item_id),)).fetchone()
                if not row:
                    raise MessagingError("پیام انتخاب‌شده در صندوق رسیدگی پیدا نشد.")
                item = dict(row)
                previous_status = str(item.get("status") or "")
                if previous_status not in ("needs_reply", "replied"):
                    raise MessagingError("این پیام در حال ارسال یا در وضعیت غیرقابل پاسخ است.")
                if self._get(conn, "enabled", "0") != "1":
                    raise MessagingError("ارسال بله غیرفعال است؛ پاسخ ثبت نشد.")
                token = self._token(conn)
                linked = conn.execute("SELECT party_id,phone,chat_id FROM messaging_contacts WHERE chat_id=? "
                                       "AND phone=? AND party_id=? LIMIT 2",
                                       (str(item.get("chat_id") or ""), str(item.get("phone") or ""),
                                        str(item.get("party_id") or ""))).fetchall()
                if len(linked) != 1 or not item.get("party_id") or not item.get("phone"):
                    raise MessagingError("اتصال شماره و پروندهٔ این مشتری دیگر معتبر یا یکتا نیست؛ پاسخ ارسال نشد.")
                reply_log_id = _new_id()
                created_at = _stamp()
                conn.execute(
                    "INSERT INTO messaging_operator_inbox_replies(" 
                    "id,inbox_id,reply_text,status,created_at,created_by) VALUES(?,?,?,'sending',?,?)",
                    (reply_log_id, str(item_id), message, created_at, str(actor or "")),
                )
                conn.execute("UPDATE messaging_operator_inbox SET status='sending',last_error='' "
                             "WHERE id=? AND status=?", (str(item_id), previous_status))
            try:
                result = self._call(token, "sendMessage", {"chat_id": str(item["chat_id"]), "text": message}) or {}
                message_id = str(result.get("message_id") or "") if isinstance(result, dict) else ""
                sent_at = _stamp()
            except Exception as exc:
                error = _scrub(exc, token)[:500]
                with self._lock, self._connect() as conn:
                    conn.execute("UPDATE messaging_operator_inbox SET status=?,last_error=? "
                                 "WHERE id=? AND status='sending'",
                                 (previous_status, error, str(item_id)))
                    conn.execute("UPDATE messaging_operator_inbox_replies SET status='failed',last_error=? "
                                 "WHERE id=? AND status='sending'", (error, reply_log_id))
                if isinstance(exc, MessagingError):
                    raise
                raise MessagingError("ارسال پاسخ به بله ناموفق بود: {}".format(error))
            with self._lock, self._connect() as conn:
                conn.execute("UPDATE messaging_operator_inbox_replies SET status='sent',sent_at=?,"
                             "sent_message_id=?,last_error='' WHERE id=? AND status='sending'",
                             (sent_at, message_id, reply_log_id))
                conn.execute("UPDATE messaging_operator_inbox SET status='replied',reply_text=?,replied_at=?,"
                             "replied_by=?,last_error='' WHERE id=? AND status='sending'",
                             (message, sent_at, str(actor or ""), str(item_id)))
                approval_id = str(item.get("related_approval_id") or "")
                if approval_id:
                    approval = conn.execute("SELECT * FROM messaging_approvals WHERE id=?", (approval_id,)).fetchone()
                    if approval:
                        conn.execute("""INSERT INTO messaging_approval_followups(
                            id,approval_id,document_type,document_id,document_no,document_hash,party_id,
                            party_name,phone,chat_id,message_kind,message_text,status,created_at,sent_at,
                            message_id,last_error,created_by)
                            VALUES(?,?,?,?,?,?,?,?,?,?, 'operator_reply', ?, 'sent', ?, ?, ?, '', ?)""",
                            (_new_id(), approval_id, approval["document_type"], approval["document_id"],
                             approval["document_no"], approval["document_hash"], approval["party_id"],
                             approval["party_name"], approval["phone"], approval["chat_id"], message,
                             sent_at, sent_at, message_id, str(actor or "")))
            return {"id": str(item_id), "status": "replied", "sent_at": sent_at, "message_id": message_id}
        finally:
            _release_process_file_lock(process_lock)
            try:
                self._send_lock.release()
            except RuntimeError:
                pass

    def set_contact_party(self, phone, party_id):
        normalized = normalize_phone(phone)
        with self._lock, self._connect() as conn:
            cursor = conn.execute("UPDATE messaging_contacts SET party_id=? WHERE phone=?",
                                  (str(party_id or ""), normalized))
            changed = cursor.rowcount > 0
        # A non-empty assignment is an explicit manager action from the Bale
        # settings screen; revalidate it and notify the exact linked chat.
        if changed and str(party_id or "") and self._customer_report_handler is not None:
            try:
                self._customer_report_handler.on_contact_admin_bound(normalized, str(party_id))
            except Exception:
                pass
        return changed

    def reply_customer_chat(self, token, chat_id, text, keyboard=None, remove_keyboard=False):
        payload = {"chat_id": str(chat_id), "text": str(text or "")}
        if keyboard:
            payload["reply_markup"] = {"keyboard": [[{"text": str(label)} for label in row]
                                                       for row in keyboard],
                                        "resize_keyboard": True, "one_time_keyboard": False}
        elif remove_keyboard:
            payload["reply_markup"] = {"remove_keyboard": True}
        self._call(token, "sendMessage", payload)
        return True

    def answer_customer_callback(self, token, callback_id, text=""):
        if not callback_id:
            return False
        self._call(token, "answerCallbackQuery", {"callback_query_id": str(callback_id), "text": str(text or "")})
        return True

    def has_pending_approvals(self):
        now_text = _stamp()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM messaging_approvals WHERE status IN ('pending','awaiting_contact','awaiting_note') "
                "AND expires_at>=? LIMIT 1", (now_text,),
            ).fetchone()
            return bool(row)

    def list_approvals(self, document_type=None, document_id=None, document_hash=None, limit=100):
        clauses, params = [], []
        if document_type:
            clauses.append("document_type=?")
            params.append(str(document_type))
        if document_id:
            clauses.append("document_id=?")
            params.append(str(document_id))
        if document_hash:
            clauses.append("document_hash=?")
            params.append(str(document_hash))
        try:
            limit = max(1, min(int(limit), 500))
        except (TypeError, ValueError):
            limit = 100
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM messaging_approvals" + where + " ORDER BY created_at DESC LIMIT ?",
                tuple(params) + (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_approval_followups(self, approval_id=None, limit=100):
        """Return the immutable history of correction/follow-up messages."""
        try:
            limit = max(1, min(int(limit), 500))
        except (TypeError, ValueError):
            limit = 100
        where = " WHERE approval_id=?" if approval_id else ""
        params = (str(approval_id),) if approval_id else ()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM messaging_approval_followups" + where +
                " ORDER BY created_at DESC LIMIT ?", params + (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_approval_notifications(self, approval_id=None, limit=100):
        """Return automatically delivered approval/closure notifications for audit."""
        try:
            limit = max(1, min(int(limit), 500))
        except (TypeError, ValueError):
            limit = 100
        where = " WHERE approval_id=?" if approval_id else ""
        params = (str(approval_id),) if approval_id else ()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM messaging_approval_notifications" + where +
                " ORDER BY created_at DESC LIMIT ?", params + (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def _approval_notification_text(self, approval, notification_kind, invoice=None):
        document_no = str(approval.get("document_no") or "—")
        document_type = str(approval.get("document_type") or "")
        if notification_kind == "accepted":
            if document_type == "sales_proforma":
                return ("رسم کاسبی | تأیید پیش‌فاکتور ثبت شد\n"
                        "پیش‌فاکتور شماره {} با موفقیت توسط شما تأیید شد. پرونده بررسی پیش‌فاکتور بسته شد.\n"
                        "پس از تبدیل پیش‌فاکتور به فاکتور فروش، پیام ثبت سفارش برای شما ارسال خواهد شد.").format(document_no)
            if document_type == "sales_invoice":
                return ("رسم کاسبی | تأیید سفارش ثبت شد\n"
                        "تأیید شما برای فاکتور فروش شماره {} با موفقیت ثبت شد. سفارش شما در سامانه رسم کاسبی ثبت شده "
                        "و پرونده تأیید این فاکتور بسته شد.\nاز اعتماد شما سپاسگزاریم.").format(document_no)
            if document_type == "sales_delivery":
                return ("رسم کاسبی | تأیید تحویل ثبت شد\n"
                        "تأیید شما برای رسید تحویل شماره {} ثبت شد و پرونده بررسی تحویل بسته شد.\nاز همکاری شما سپاسگزاریم.").format(document_no)
            if document_type == "consignment":
                return ("رسم کاسبی | ثبت تأیید صاحب بار\n"
                        "تأیید دیجیتال شما برای مشخصات محموله شماره {} با موفقیت در نرم‌افزار رسم کاسبی ثبت شد.\n"
                        "از همکاری شما سپاسگزاریم.").format(document_no)
            raise MessagingError("نوع سند برای پیام تأیید نهایی شناخته‌شده نیست.")

        if notification_kind == "proforma_converted":
            if document_type != "sales_proforma":
                raise MessagingError("پیام تبدیل فقط برای پیش‌فاکتور فروش مجاز است.")
            invoice = dict(invoice or {})
            invoice_no = str(invoice.get("document_no") or "—")
            return ("رسم کاسبی | ثبت سفارش\n"
                    "پیش‌فاکتور شماره {} به فاکتور فروش شماره {} تبدیل شد و سفارش شما در سامانه ثبت شد.\n"
                    "فاکتور فروش برای بررسی و قطعی‌سازی نهایی آماده شده است؛ آثار مالی و موجودی پس از قطعی‌شدن فاکتور اعمال می‌شود.").format(
                        document_no, invoice_no)
        raise MessagingError("نوع پیام خودکار تأیید معتبر نیست.")

    def send_approval_notification(self, approval_id, notification_kind, invoice=None):
        """Send one idempotent, same-chat completion message after a digital approval."""
        approval_id = str(approval_id or "").strip()
        if not approval_id or notification_kind not in ("accepted", "proforma_converted"):
            raise MessagingError("شناسه تأیید یا نوع پیام خودکار معتبر نیست.")
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM messaging_approvals WHERE id=?", (approval_id,)).fetchone()
            if not row:
                raise MessagingError("سابقه تأیید برای ارسال پیام پایانی پیدا نشد.")
            approval = dict(row)
            if approval.get("status") != "accepted":
                raise MessagingError("پیام پایان پرونده فقط پس از تأیید نهایی مخاطب ارسال می‌شود.")
            if notification_kind == "proforma_converted":
                latest = conn.execute(
                    "SELECT id,status FROM messaging_approvals WHERE document_type='sales_proforma' AND document_id=? "
                    "ORDER BY created_at DESC,rowid DESC LIMIT 1", (approval.get("document_id") or "",),
                ).fetchone()
                if not latest or latest["id"] != approval_id or latest["status"] != "accepted":
                    raise MessagingError("آخرین نسخه پیش‌فاکتور هنوز توسط مخاطب تأیید نشده است.")
            enabled = self._get(conn, "enabled", "0") == "1" and self._external_token_available()
            approvals_enabled = self._get(conn, "approval_enabled", "0") == "1"
            per_type_setting = {
                "consignment": "consignment_owner",
                "sales_invoice": "sales_invoice_customer",
                "sales_delivery": "sales_delivery_customer",
                "sales_proforma": "sales_proforma_customer",
            }.get(approval.get("document_type"))
            type_enabled = bool(per_type_setting and self._get(conn, "approval_" + per_type_setting, "0") == "1")
            if not enabled or not approvals_enabled or not type_enabled:
                raise MessagingError("ارسال پیام تأیید نهایی در تنظیمات بله غیرفعال است.")
            contact = conn.execute("SELECT chat_id FROM messaging_contacts WHERE phone=?", (approval.get("phone") or "",)).fetchone()
            if not contact or str(contact["chat_id"]) != str(approval.get("chat_id") or ""):
                raise MessagingError("اتصال امن همان مخاطب برای ارسال پیام نهایی در دسترس نیست.")
            chat_id = str(approval.get("chat_id") or "")
            token = self._token(conn)
            message_text = self._approval_notification_text(approval, notification_kind, invoice=invoice)
            reference_no = str((invoice or {}).get("document_no") or "") if notification_kind == "proforma_converted" else ""
            conn.execute(
                "INSERT OR IGNORE INTO messaging_approval_notifications(" 
                "id,approval_id,notification_kind,document_type,document_id,document_no,reference_document_no,"
                "phone,chat_id,message_text,status,attempts,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,0,?)",
                (_new_id(), approval_id, notification_kind, approval.get("document_type") or "",
                 approval.get("document_id") or "", approval.get("document_no") or "", reference_no,
                 approval.get("phone") or "", chat_id, message_text, "pending", _stamp()),
            )
            notice = conn.execute(
                "SELECT * FROM messaging_approval_notifications WHERE approval_id=? AND notification_kind=?",
                (approval_id, notification_kind),
            ).fetchone()
            if notice["status"] == "sent" or notice["status"] == "sending":
                return dict(notice)
            # A failed attempt can be retried by a repeated event without creating a duplicate log row.
            conn.execute(
                "UPDATE messaging_approval_notifications SET status='sending',attempts=attempts+1,last_error='' WHERE id=?",
                (notice["id"],),
            )
            notification_id = notice["id"]
            message_text = notice["message_text"]
        try:
            result = self._call(token, "sendMessage", {"chat_id": chat_id, "text": message_text}) or {}
            message_id = str(result.get("message_id") or "") if isinstance(result, dict) else ""
            with self._lock, self._connect() as conn:
                conn.execute(
                    "UPDATE messaging_approval_notifications SET status='sent',sent_at=?,message_id=?,last_error='' WHERE id=?",
                    (_stamp(), message_id, notification_id),
                )
        except Exception as exc:
            error = _scrub(exc, token)
            with self._lock, self._connect() as conn:
                conn.execute(
                    "UPDATE messaging_approval_notifications SET status='failed',last_error=? WHERE id=?",
                    (error, notification_id),
                )
            if isinstance(exc, MessagingError):
                raise
            raise MessagingError("ارسال پیام تأیید نهایی ناموفق بود: {}".format(error))
        rows = self.list_approval_notifications(approval_id=approval_id, limit=20)
        return next((item for item in rows if item.get("id") == notification_id),
                    {"id": notification_id, "status": "sent", "message_text": message_text})

    def notify_approved_proforma_converted(self, proforma_id, invoice):
        """Notify the customer that an approved proforma was converted to a sales draft."""
        proforma_id = str(proforma_id or "").strip()
        if not proforma_id:
            return None
        with self._lock, self._connect() as conn:
            latest = conn.execute(
                "SELECT id,status FROM messaging_approvals WHERE document_type='sales_proforma' AND document_id=? "
                "ORDER BY created_at DESC,rowid DESC LIMIT 1", (proforma_id,),
            ).fetchone()
        if not latest or latest["status"] != "accepted":
            return None
        return self.send_approval_notification(latest["id"], "proforma_converted", invoice=invoice)

    def list_approval_revisions(self, parent_approval_id, limit=100):
        """Return newer approval requests explicitly linked to an earlier response."""
        try:
            limit = max(1, min(int(limit), 500))
        except (TypeError, ValueError):
            limit = 100
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM messaging_approvals WHERE parent_approval_id=? "
                "ORDER BY created_at DESC LIMIT ?", (str(parent_approval_id), limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def send_approval_request(self, party, document_type, document_id, document_no,
                              document_hash, document_snapshot, request_text, actor="",
                              expires_minutes=10080, parent_approval_id=""):
        """Create a version-bound acknowledgement request and send Bale inline actions.

        Approval records are immutable by document version. Repeated calls with the
        same document, party and digest return the existing request instead of sending
        duplicate approval prompts.
        """
        party = dict(party or {})
        party_id = str(party.get("id") or "")
        phone = normalize_phone(party.get("mobile"))
        if not party_id or not phone:
            raise MessagingError("برای تأیید دیجیتال، شخص و شماره موبایل معتبر لازم است.")
        digest = str(document_hash or "").strip().lower()
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            raise MessagingError("اثر انگشت نسخه سند برای تأیید دیجیتال معتبر نیست.")
        message = str(request_text or "").strip()
        if not message:
            raise MessagingError("متن درخواست تأیید خالی است.")
        idempotency_key = "|".join((str(document_type), str(document_id), party_id, digest))
        try:
            expires_minutes = max(5, min(int(expires_minutes), 43200))
        except (TypeError, ValueError):
            expires_minutes = 10080
        now = _now()
        expires = _stamp(now + __import__("datetime").timedelta(minutes=expires_minutes))
        with self._lock, self._connect() as conn:
            enabled = self._get(conn, "enabled", "0") == "1"
            token = self._token(conn) if enabled else None
            contact = conn.execute("SELECT chat_id FROM messaging_contacts WHERE phone=?", (phone,)).fetchone()
            if not enabled:
                raise MessagingError("ارسال بله غیرفعال است؛ ابتدا اتصال ربات را فعال کنید.")
            if not self._get(conn, "approval_enabled", "0") == "1":
                raise MessagingError("تأیید دیجیتال در تنظیمات بله فعال نشده است.")
            type_setting = {
                "consignment": "consignment_owner",
                "sales_invoice": "sales_invoice_customer",
                "sales_delivery": "sales_delivery_customer",
                "sales_proforma": "sales_proforma_customer",
            }.get(str(document_type))
            if not type_setting or self._get(conn, "approval_" + type_setting, "0") != "1":
                raise MessagingError("این نوع تأییدیه در تنظیمات بله فعال نیست.")
            parent_id = str(parent_approval_id or "").strip()
            if parent_id:
                parent = conn.execute(
                    "SELECT * FROM messaging_approvals WHERE id=?", (parent_id,),
                ).fetchone()
                if not parent:
                    raise MessagingError("سابقه تأیید قبلی برای اتصال نسخه اصلاح‌شده پیدا نشد.")
                parent = dict(parent)
                if parent.get("status") not in ("accepted", "disputed"):
                    raise MessagingError("فقط پس از تأیید یا اعلام مغایرت می‌توان نسخه اصلاح‌شده فرستاد.")
                if (parent.get("document_type") != str(document_type) or
                        parent.get("document_id") != str(document_id) or
                        parent.get("party_id") != party_id or
                        normalize_phone(parent.get("phone")) != phone):
                    raise MessagingError("نسخه اصلاح‌شده باید به همان سند و همان مخاطب متصل باشد.")
                if (not contact or str(contact["chat_id"]) != str(parent.get("chat_id") or "")):
                    raise MessagingError("اتصال حساب بله نسبت به درخواست قبلی تغییر کرده است؛ نسخه اصلاح‌شده ارسال نشد.")
                if parent.get("document_hash") == digest:
                    raise MessagingError("محتوای سند نسبت به نسخه قبلی تغییر نکرده است؛ برای توضیح بدون تغییر سند، پیام تکمیلی بفرستید.")
            existing = conn.execute(
                "SELECT * FROM messaging_approvals WHERE idempotency_key=?", (idempotency_key,),
            ).fetchone()
            if existing and existing["status"] not in ("expired", "send_failed", "cancelled"):
                if parent_id and not str(existing["parent_approval_id"] or ""):
                    conn.execute(
                        "UPDATE messaging_approvals SET parent_approval_id=?,request_kind='revision' WHERE id=?",
                        (parent_id, existing["id"]),
                    )
                    existing = conn.execute(
                        "SELECT * FROM messaging_approvals WHERE id=?", (existing["id"],),
                    ).fetchone()
                return dict(existing)
            request_id = str(existing["id"]) if existing else _new_id()
            chat_id = str(contact["chat_id"]) if contact else ""
            status = "pending" if chat_id else "awaiting_contact"
            values = (idempotency_key, str(document_type), str(document_id), str(document_no or ""),
                      digest, json.dumps(document_snapshot or {}, ensure_ascii=False, sort_keys=True), party_id,
                      str(party.get("display_name") or "طرف حساب"), phone, chat_id, message, status, _stamp(now),
                      expires, str(actor or ""))
            if existing:
                conn.execute(
                    "UPDATE messaging_approvals SET idempotency_key=?,document_type=?,document_id=?,document_no=?,"
                    "document_hash=?,document_snapshot=?,party_id=?,party_name=?,phone=?,chat_id=?,request_text=?,"
                    "status=?,created_at=?,expires_at=?,created_by=?,sent_at='',message_id='',responded_at='',"
                    "response='',response_note='',callback_user_id='',callback_user_name='',callback_update_id='',last_error='',"
                    "parent_approval_id=?,request_kind=? "
                    "WHERE id=?", values + (parent_id, "revision" if parent_id else "initial", request_id),
                )
            else:
                conn.execute(
                    "INSERT INTO messaging_approvals(id,idempotency_key,document_type,document_id,document_no,"
                    "document_hash,document_snapshot,party_id,party_name,phone,chat_id,request_text,status,created_at,"
                    "expires_at,created_by,parent_approval_id,request_kind) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (request_id,) + values + (parent_id, "revision" if parent_id else "initial"),
                )
            row = conn.execute("SELECT * FROM messaging_approvals WHERE id=?", (request_id,)).fetchone()
            saved = dict(row)
        if chat_id:
            self._send_approval_record(request_id, token=token)
            with self._lock, self._connect() as conn:
                row = conn.execute("SELECT * FROM messaging_approvals WHERE id=?", (request_id,)).fetchone()
                return dict(row) if row else saved
        return saved

    def send_approval_followup(self, approval_id, message_text, actor="", message_kind="correction"):
        """Send and audit a correction/explanatory message without changing prior approval.

        Only a resolved request (accepted or disputed) can receive a follow-up. Delivery is
        restricted to the same linked phone/chat pair that answered the original request.
        """
        approval_id = str(approval_id or "").strip()
        message = str(message_text or "").strip()
        if not approval_id or not message:
            raise MessagingError("سابقه تأیید و متن پیام اصلاحی باید مشخص باشند.")
        if len(message) > 20000:
            raise MessagingError("متن پیام اصلاحی بیش از حد طولانی است.")
        if message_kind not in ("correction", "clarification"):
            raise MessagingError("نوع پیام تکمیلی معتبر نیست.")
        followup_id = _new_id()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM messaging_approvals WHERE id=?", (approval_id,)).fetchone()
            if not row:
                raise MessagingError("سابقه تأیید دیجیتال پیدا نشد.")
            item = dict(row)
            if item.get("status") not in ("accepted", "disputed"):
                raise MessagingError("پیام اصلاحی پس از تأیید یا ثبت مغایرت قابل ارسال است.")
            if self._get(conn, "enabled", "0") != "1" or not self._get(conn, "approval_enabled", "0") == "1":
                raise MessagingError("ارسال بله یا تأیید دیجیتال غیرفعال است.")
            token = self._token(conn)
            contact = conn.execute(
                "SELECT chat_id FROM messaging_contacts WHERE phone=?", (item.get("phone") or "",),
            ).fetchone()
            if (not contact or str(contact["chat_id"]) != str(item.get("chat_id") or "")):
                raise MessagingError("اتصال امن همان مخاطب در بله در دسترس نیست؛ پیام به شخص دیگری ارسال نشد.")
            chat_id = str(item["chat_id"])
            full_text = (
                "رسم کاسبی | پیام اصلاحی / تکمیلی\n"
                "شماره سند: {}\nشناسه درخواست قبلی: {}\n\n{}"
            ).format(item.get("document_no") or "—", approval_id[:12].upper(), message)
            conn.execute(
                "INSERT INTO messaging_approval_followups(id,approval_id,document_type,document_id,document_no,"
                "document_hash,party_id,party_name,phone,chat_id,message_kind,message_text,status,created_at,created_by) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (followup_id, approval_id, item.get("document_type") or "", item.get("document_id") or "",
                 item.get("document_no") or "", item.get("document_hash") or "", item.get("party_id") or "",
                 item.get("party_name") or "", item.get("phone") or "", chat_id, message_kind, message,
                 "sending", _stamp(), str(actor or "")),
            )
        try:
            chunks = _split_message_chunks(full_text)
            message_id = ""
            for index, chunk in enumerate(chunks):
                if len(chunks) > 1:
                    chunk = "[بخش {} از {}]\n{}".format(index + 1, len(chunks), chunk)
                result = self._call(token, "sendMessage", {"chat_id": chat_id, "text": chunk}) or {}
                if isinstance(result, dict) and result.get("message_id") is not None:
                    message_id = str(result.get("message_id"))
            with self._lock, self._connect() as conn:
                conn.execute(
                    "UPDATE messaging_approval_followups SET status='sent',sent_at=?,message_id=?,last_error='' WHERE id=?",
                    (_stamp(), message_id, followup_id),
                )
        except Exception as exc:
            error = _scrub(exc, token)
            with self._lock, self._connect() as conn:
                conn.execute(
                    "UPDATE messaging_approval_followups SET status='failed',last_error=? WHERE id=?",
                    (error, followup_id),
                )
            if isinstance(exc, MessagingError):
                raise
            raise MessagingError("ارسال پیام اصلاحی به بله ناموفق بود: {}".format(error))
        rows = self.list_approval_followups(approval_id=approval_id, limit=10)
        return next((row for row in rows if row.get("id") == followup_id), {"id": followup_id, "status": "sent"})

    def _send_approval_record(self, request_id, token=None):
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM messaging_approvals WHERE id=?", (str(request_id),)).fetchone()
            if not row:
                raise MessagingError("درخواست تأیید پیدا نشد.")
            item = dict(row)
            if item["status"] not in ("pending", "awaiting_contact"):
                return item
            try:
                if _now() > datetime.fromisoformat(item["expires_at"]):
                    conn.execute("UPDATE messaging_approvals SET status='expired' WHERE id=?", (item["id"],))
                    item["status"] = "expired"
                    return item
            except (TypeError, ValueError):
                conn.execute("UPDATE messaging_approvals SET status='expired' WHERE id=?", (item["id"],))
                item["status"] = "expired"
                return item
            if not item["chat_id"]:
                contact = conn.execute("SELECT chat_id FROM messaging_contacts WHERE phone=?", (item["phone"],)).fetchone()
                if not contact:
                    return item
                item["chat_id"] = str(contact["chat_id"])
                conn.execute("UPDATE messaging_approvals SET chat_id=?,status='pending' WHERE id=?",
                             (item["chat_id"], item["id"]))
            token = token or self._token(conn)
        buttons = {"inline_keyboard": [
            [{"text": "تأیید می‌کنم", "callback_data": "rkack|{}|yes".format(item["id"])}],
            [{"text": "ثبت مغایرت / عدم تأیید", "callback_data": "rkack|{}|no".format(item["id"])}],
        ]}
        chunks = _split_message_chunks(item["request_text"])
        try:
            message_id = ""
            for index, chunk in enumerate(chunks):
                if len(chunks) > 1:
                    chunk = "[بخش {} از {}]\n{}".format(index + 1, len(chunks), chunk)
                payload = {"chat_id": item["chat_id"], "text": chunk}
                if index == len(chunks) - 1:
                    payload["reply_markup"] = buttons
                result = self._call(token, "sendMessage", payload) or {}
                message_id = str(result.get("message_id") or "") if isinstance(result, dict) else message_id
            with self._lock, self._connect() as conn:
                conn.execute("UPDATE messaging_approvals SET status='pending',sent_at=?,message_id=?,last_error='' "
                             "WHERE id=? AND status IN ('pending','awaiting_contact')",
                             (_stamp(), message_id, item["id"]))
        except Exception as exc:
            error = _scrub(exc, token)
            with self._lock, self._connect() as conn:
                conn.execute("UPDATE messaging_approvals SET status='send_failed',last_error=? WHERE id=?",
                             (error, item["id"]))
            if isinstance(exc, MessagingError):
                raise
            raise MessagingError("ارسال درخواست تأیید به بله ناموفق بود: {}".format(error))
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM messaging_approvals WHERE id=?", (item["id"],)).fetchone()
            return dict(row) if row else item

    def _answer_approval_callback(self, token, callback_query, request_id, decision):
        callback_id = str(callback_query.get("id") or "")
        message = callback_query.get("message") or {}
        chat = message.get("chat") or {}
        chat_id = str(chat.get("id") or "")
        sender = callback_query.get("from") or {}
        sender_id = str(sender.get("id") or "")
        if not callback_id or not chat_id or not sender_id or chat_id != sender_id:
            return False
        callback_text = ""
        response_text = ""
        accepted_request_id = ""
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM messaging_approvals WHERE id=?", (request_id,)).fetchone()
            if not row:
                callback_text = "درخواست تأیید پیدا نشد."
            else:
                item = dict(row)
                enabled = self._get(conn, "enabled", "0") == "1"
                approvals_enabled = self._get(conn, "approval_enabled", "0") == "1"
                per_type_setting = {
                    "consignment": "consignment_owner",
                    "sales_invoice": "sales_invoice_customer",
                    "sales_delivery": "sales_delivery_customer",
                    "sales_proforma": "sales_proforma_customer",
                }.get(str(item.get("document_type") or ""))
                per_type_enabled = bool(per_type_setting and
                                        self._get(conn, "approval_" + per_type_setting, "0") == "1")
                contact = conn.execute("SELECT phone FROM messaging_contacts WHERE chat_id=?", (chat_id,)).fetchone()
                if not enabled or not approvals_enabled or not per_type_enabled:
                    callback_text = "این نوع تأیید دیجیتال در حال حاضر غیرفعال است."
                elif (str(item.get("chat_id") or "") != chat_id or not contact or
                        normalize_phone(contact["phone"]) != normalize_phone(item.get("phone"))):
                    callback_text = "این درخواست برای حساب بله شما صادر نشده است."
                elif item["status"] != "pending":
                    callback_text = "این درخواست قبلاً تعیین‌تکلیف شده است."
                else:
                    try:
                        expired = _now() > datetime.fromisoformat(item["expires_at"])
                    except (TypeError, ValueError):
                        expired = True
                    if expired:
                        conn.execute("UPDATE messaging_approvals SET status='expired' WHERE id=?", (request_id,))
                        callback_text = "مهلت این درخواست تمام شده است."
                    else:
                        user_name = " ".join(filter(None, (sender.get("first_name"), sender.get("last_name"),
                                                             ("@" + str(sender.get("username"))) if sender.get("username") else "")))
                        if decision == "yes":
                            conn.execute(
                                "UPDATE messaging_approvals SET status='accepted',response='accepted',responded_at=?,"
                                "callback_user_id=?,callback_user_name=?,callback_update_id=? WHERE id=? AND status='pending'",
                                (_stamp(), sender_id, user_name, callback_id, request_id),
                            )
                            accepted_request_id = request_id
                            callback_text = "تأیید شما ثبت شد؛ پیام جمع‌بندی برایتان ارسال می‌شود."
                        else:
                            open_note = conn.execute(
                                "SELECT id FROM messaging_approvals WHERE chat_id=? AND status='awaiting_note' LIMIT 1",
                                (chat_id,),
                            ).fetchone()
                            if open_note:
                                callback_text = "ابتدا توضیح مغایرت درخواست قبلی را ارسال کنید؛ سپس این درخواست را بررسی کنید."
                            else:
                                conn.execute(
                                    "UPDATE messaging_approvals SET status='awaiting_note',response='disputed',"
                                    "callback_user_id=?,callback_user_name=?,callback_update_id=? WHERE id=? AND status='pending'",
                                    (sender_id, user_name, callback_id, request_id),
                                )
                                response_text = "لطفاً مغایرت یا علت عدم تأیید را در پیام بعدی بنویسید. این توضیح به درخواست شماره {} متصل می‌شود.".format(request_id[:12].upper())
                                callback_text = "شرح مغایرت را ارسال کنید."
        try:
            self._call(token, "answerCallbackQuery", {"callback_query_id": callback_id, "text": callback_text})
        except Exception:
            # Callback toast is auxiliary; do not suppress the durable completion notice.
            pass
        if response_text:
            self._safe_reply(token, chat_id, response_text)
        if accepted_request_id:
            try:
                self.send_approval_notification(accepted_request_id, "accepted")
            except Exception:
                # Acceptance remains recorded; a failed closing message is audited separately.
                pass
        return bool(response_text or accepted_request_id)

    @staticmethod
    def _is_customer_report_navigation_text(text):
        """Keep Bale menu commands out of the digital-approval free-text handler.

        Approval requests can wait for a written dispute note. Without this guard,
        a linked person pressing "گزارش‌های من" while such a request is pending was
        incorrectly recorded as the dispute note, so the bot never showed the menu.
        """
        value = str(text or "").strip().translate(str.maketrans({
            "ي": "ی", "ى": "ی", "ك": "ک", "‌": "", "‍": "", "‎": "", "‏": "",
            "‪": "", "‫": "", "‬": "", "⁦": "", "⁧": "", "⁨": "", "⁩": "",
            " ": " ", " ": " ",
        })).casefold()
        value = " ".join(value.split())
        first = value.split(" ", 1)[0] if value else ""
        # Bale may append @bot_username to any slash command, not only /start.
        command = first.split("@", 1)[0] if first.startswith("/") else first
        if command in ("/start", "/menu", "/help", "/unlink"):
            return True
        return value in {
            "گزارشهای من", "گزارش های من", "گزارش من", "گزارش‌های من", "گزارش های من",
            "منو", "منوی اصلی", "منوی گزارش", "منوی گزارش ها", "منوی گزارشهای من",
            "بازگشت", "بازگشت به منو", "بازگشت به منوی اصلی", "بازگشت به گزارش ها",
            "بازگشت به گزارشهای من", "راهنما", "قطع ارتباط", "لغو اتصال", "لغو ارتباط",
        }

    def _handle_approval_note(self, token, chat_id, sender_id, text, source_update_id="", sender_name=""):
        if not chat_id or str(chat_id) != str(sender_id or "") or not text:
            return False
        note = str(text).strip()
        if not note:
            return True
        # Navigation and disconnect commands must reach the report/menu handler
        # even while a digital approval is waiting for a dispute explanation.
        if self._is_customer_report_navigation_text(note):
            return False
        if len(note) > 1000:
            note = note[:1000]
        with self._lock, self._connect() as conn:
            enabled = self._get(conn, "enabled", "0") == "1"
            approvals_enabled = self._get(conn, "approval_enabled", "0") == "1"
            row = conn.execute(
                "SELECT a.* FROM messaging_approvals a JOIN messaging_contacts c ON c.chat_id=a.chat_id "
                "WHERE a.chat_id=? AND c.phone=a.phone AND a.status='awaiting_note' "
                "ORDER BY a.created_at DESC LIMIT 1", (str(chat_id),),
            ).fetchone()
            if not row:
                return False
            item = dict(row)
            per_type_setting = {
                "consignment": "consignment_owner",
                "sales_invoice": "sales_invoice_customer",
                "sales_delivery": "sales_delivery_customer",
                "sales_proforma": "sales_proforma_customer",
            }.get(str(item.get("document_type") or ""))
            per_type_enabled = bool(per_type_setting and
                                    self._get(conn, "approval_" + per_type_setting, "0") == "1")
            try:
                expired = _now() > datetime.fromisoformat(item["expires_at"])
            except (TypeError, ValueError):
                expired = True
            if not enabled or not approvals_enabled or not per_type_enabled:
                conn.execute("UPDATE messaging_approvals SET status='cancelled',last_error=? WHERE id=?",
                             ("تأیید دیجیتال هنگام ثبت پاسخ غیرفعال بود.", item["id"]))
                return False
            if expired:
                conn.execute("UPDATE messaging_approvals SET status='expired' WHERE id=?", (item["id"],))
                self._safe_reply(token, chat_id, "مهلت ثبت مغایرت این درخواست به پایان رسیده است.")
                return True
            responded_at = _stamp()
            conn.execute("UPDATE messaging_approvals SET status='disputed',response_note=?,responded_at=? WHERE id=?",
                         (note, responded_at, item["id"]))
            # Persist the customer note in the operator inbox with the approval
            # ID as its idempotency key. This avoids duplicate popups when the
            # same historical dispute is migrated on the next launch.
            self._insert_operator_inbox_conn(
                conn, "approval:" + str(item["id"]), chat_id, note,
                party_id=item.get("party_id"), party_name=item.get("party_name"),
                phone=item.get("phone"), sender_name=sender_name or item.get("callback_user_name") or item.get("party_name"),
                message_kind="approval_dispute", related_approval_id=item.get("id"),
                document_type=item.get("document_type"), document_id=item.get("document_id"),
                document_no=item.get("document_no"), source_update_id=source_update_id,
                received_at=responded_at,
            )
            request_id = str(item["id"])
        self._safe_reply(token, chat_id, "مغایرت شما ثبت شد. شناسه پیگیری: {}".format(request_id[:12].upper()))
        return True

    def save_settings(self, enabled, token=None, allow_insecure_tls=None,
                      validated_bot_id=None, validated_bot_username=None):
        token = None if token is None else str(token).strip()
        if token is not None and token and (len(token) < 8 or any(char.isspace() for char in token)):
            raise MessagingError("توکن ربات معتبر نیست؛ آن را دقیقاً از بله کپی کنید.")
        with self._lock, self._connect() as conn:
            current = self._get(conn, "bot_token")
            if enabled and not (token or current):
                raise MessagingError("برای فعال‌سازی ارسال، ابتدا توکن ربات را وارد کنید.")
            if token is not None and token != "":
                self._set(conn, "bot_token", token)
                if token != current:
                    old_bot_id = str(self._get(conn, "bot_id") or "").strip()
                    new_bot_id = str(validated_bot_id or "").strip()
                    # A rotated token for the same bot is still the same bot:
                    # its chat IDs and users' consent remain valid. Only revoke
                    # bindings when the validated bot identity actually changed
                    # (or cannot be established safely).
                    same_bot = bool(old_bot_id and new_bot_id and old_bot_id == new_bot_id)
                    if same_bot:
                        if validated_bot_username is not None:
                            self._set(conn, "bot_username", str(validated_bot_username or ""))
                        self._set(conn, "bot_id", new_bot_id)
                    else:
                        self._set(conn, "bot_username", "")
                        self._set(conn, "bot_id", "")
                        self._set(conn, "last_update_id", "0")
                        # A genuinely different bot has different chat IDs and
                        # consent. Do not carry links to an unrelated bot.
                        conn.execute("DELETE FROM messaging_contacts")
                        conn.execute("UPDATE messaging_recipients SET is_active=0")
                        conn.execute(
                            "UPDATE messaging_party_link_invites SET status='revoked',last_error=?,updated_at=? "
                            "WHERE status IN ('prepared','sent','awaiting_contact')",
                            ("ربات تغییر کرد؛ دعوت قبلی باطل شد.", _stamp()),
                        )
                        conn.execute(
                            "UPDATE messaging_outbox SET status=?,last_error=?,message_text=CASE "
                            "WHEN category='otp' THEN '' ELSE message_text END "
                            "WHERE status IN (?,?)",
                            (STATUS_CANCELLED, "توکن ربات تغییر کرد؛ این پیام به ربات قبلی تعلق داشت.",
                             STATUS_PENDING, STATUS_AWAITING),
                        )
                        has_otp_table = conn.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='phone_verification_challenges'"
                        ).fetchone()
                        if has_otp_table:
                            conn.execute(
                                "UPDATE phone_verification_challenges SET status='expired' "
                                "WHERE provider='bale' AND status='pending'"
                            )
                        conn.execute("UPDATE messaging_customer_report_subscriptions SET is_active=0")
                        conn.execute(
                            "UPDATE messaging_approval_followups SET status='failed',last_error=? "
                            "WHERE status='pending'",
                            ("توکن ربات تغییر کرد؛ این پیام به ربات قبلی تعلق داشت.",),
                        )
                        conn.execute(
                            "UPDATE messaging_approval_notifications SET status='failed',last_error=? "
                            "WHERE status='pending'",
                            ("توکن ربات تغییر کرد؛ این پیام به ربات قبلی تعلق داشت.",),
                        )
                        # Old digital approval requests are bound to previous chat IDs.
                        conn.execute(
                            "UPDATE messaging_approvals SET status='send_failed',last_error=? "
                            "WHERE status IN ('pending','awaiting_note') AND chat_id<>''",
                            ("توکن ربات تغییر کرد؛ درخواست قبلی نیازمند ارسال مجدد از مسیر مجاز است.",),
                        )
            self._set(conn, "enabled", "1" if enabled else "0")
            if allow_insecure_tls is not None:
                self._set(conn, "allow_insecure_tls", "1" if allow_insecure_tls else "0")

    def clear_token(self):
        with self._lock, self._connect() as conn:
            self._set(conn, "bot_token", "")
            conn.execute(
                "UPDATE messaging_party_link_invites SET status='revoked',last_error=?,updated_at=? "
                "WHERE status IN ('prepared','sent','awaiting_contact')",
                ("توکن ربات حذف شد؛ دعوت قبلی باطل شد.", _stamp()),
            )
            self._set(conn, "bot_username", "")
            self._set(conn, "bot_id", "")
            self._set(conn, "enabled", "0")
            conn.execute("DELETE FROM messaging_contacts")
            conn.execute("UPDATE messaging_recipients SET is_active=0")
            conn.execute(
                "UPDATE messaging_outbox SET status=?,last_error=?,message_text=CASE "
                "WHEN category='otp' THEN '' ELSE message_text END WHERE status IN (?,?)",
                (STATUS_CANCELLED, "توکن ربات حذف شد؛ ارسال این پیام لغو شد.", STATUS_PENDING, STATUS_AWAITING),
            )
            has_otp_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='phone_verification_challenges'"
            ).fetchone()
            if has_otp_table:
                conn.execute(
                    "UPDATE phone_verification_challenges SET status='expired' "
                    "WHERE provider='bale' AND status='pending'"
                )
            conn.execute("UPDATE messaging_customer_report_subscriptions SET is_active=0")
            conn.execute(
                "UPDATE messaging_approval_followups SET status='failed',last_error=? WHERE status='pending'",
                ("توکن ربات حذف شد؛ این پیام به ربات قبلی تعلق داشت.",),
            )
            conn.execute(
                "UPDATE messaging_approval_notifications SET status='failed',last_error=? WHERE status='pending'",
                ("توکن ربات حذف شد؛ این پیام به ربات قبلی تعلق داشت.",),
            )

    def _token(self, conn):
        if callable(self._external_token_provider):
            try:
                token = str(self._external_token_provider() or "").strip()
            except Exception:
                token = ""
            if not token:
                raise MessagingError("ربات مشتریان فعال نیست یا توکن محافظت‌شدهٔ آن در دسترس نیست.")
            return token
        token = self._get(conn, "bot_token")
        if not token:
            raise MessagingError("توکن ربات بله ثبت نشده است.")
        return token

    def test_connection(self, token_override=None, enabled=None, allow_insecure_tls=None):
        """Verify the stored token, or validate-and-save a pasted replacement only on success."""
        candidate = str(token_override or "").strip()
        if candidate:
            token = candidate
        else:
            with self._lock, self._connect() as conn:
                token = self._token(conn)
        if candidate and allow_insecure_tls is not None and self._custom_sender is None:
            result = default_bale_sender(
                token, "getMe", {}, allow_insecure=bool(allow_insecure_tls),
            ) or {}
        else:
            result = self._call(token, "getMe", {}) or {}
        if not isinstance(result, dict) or not result.get("id"):
            raise MessagingError("پاسخ آزمایش اتصال ربات معتبر نیست؛ توکن ذخیره نشد.")
        if candidate:
            current_settings = self.get_settings()
            self.save_settings(
                current_settings["enabled"] if enabled is None else bool(enabled),
                candidate,
                allow_insecure_tls=(current_settings["allow_insecure_tls"] if allow_insecure_tls is None
                                     else bool(allow_insecure_tls)),
                validated_bot_id=str(result.get("id") or ""),
                validated_bot_username=str(result.get("username") or ""),
            )
        username = str(result.get("username") or "")
        with self._lock, self._connect() as conn:
            self._set(conn, "bot_username", username)
            self._set(conn, "bot_id", str(result.get("id") or ""))
        return ("@" + username) if username else str(result.get("first_name") or "ربات")

    # ----- گیرندگان با شناسهٔ گفت‌وگو (روش پیشرفته و اختیاری) -----
    @staticmethod
    def _clean_chat_id(chat_id):
        value = str(chat_id or "").strip()
        digits = value[1:] if value.startswith("-") else value
        if not digits.isdigit():
            raise MessagingError("شناسهٔ گفت‌وگو فقط باید عدد باشد.")
        return value

    def add_recipient(self, display_name, chat_id, actor=""):
        name = str(display_name or "").strip()
        if not name:
            raise MessagingError("نام گیرنده را وارد کنید.")
        chat = self._clean_chat_id(chat_id)
        with self._lock, self._connect() as conn:
            if conn.execute("SELECT 1 FROM messaging_recipients WHERE chat_id=?", (chat,)).fetchone():
                raise MessagingError("این شناسهٔ گفت‌وگو قبلاً ثبت شده است.")
            recipient_id = _new_id()
            conn.execute("INSERT INTO messaging_recipients(id,display_name,chat_id,is_active,created_at,created_by) "
                         "VALUES(?,?,?,?,?,?)", (recipient_id, name, chat, 1, _stamp(), str(actor or "")))
            return recipient_id

    def update_recipient(self, recipient_id, display_name, chat_id):
        name = str(display_name or "").strip()
        if not name:
            raise MessagingError("نام گیرنده را وارد کنید.")
        chat = self._clean_chat_id(chat_id)
        with self._lock, self._connect() as conn:
            clash = conn.execute("SELECT 1 FROM messaging_recipients WHERE chat_id=? AND id<>?",
                                 (chat, recipient_id)).fetchone()
            if clash:
                raise MessagingError("این شناسهٔ گفت‌وگو برای گیرندهٔ دیگری ثبت شده است.")
            conn.execute("UPDATE messaging_recipients SET display_name=?, chat_id=? WHERE id=?",
                         (name, chat, recipient_id))

    def set_recipient_active(self, recipient_id, active):
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE messaging_recipients SET is_active=? WHERE id=?",
                         (1 if active else 0, recipient_id))

    def delete_recipient(self, recipient_id):
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM messaging_recipients WHERE id=?", (recipient_id,))

    def list_recipients(self, active_only=False):
        sql = "SELECT * FROM messaging_recipients"
        if active_only:
            sql += " WHERE is_active=1"
        with self._lock, self._connect() as conn:
            return [dict(row) for row in conn.execute(sql + " ORDER BY display_name").fetchall()]

    # ----- اتصال شماره‌ها -----
    def list_contacts(self):
        with self._lock, self._connect() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM messaging_contacts ORDER BY linked_at DESC").fetchall()]

    def contact_chat_id(self, phone):
        key = normalize_phone(phone)
        if not key:
            return ""
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT chat_id FROM messaging_contacts WHERE phone=?", (key,)).fetchone()
            return row["chat_id"] if row else ""

    def is_phone_linked(self, phone):
        return bool(self.contact_chat_id(phone))

    def is_party_phone_linked(self, party_id, phone):
        """True only when this phone was explicitly bound to this exact party."""
        normalized = normalize_phone(phone)
        party_id = str(party_id or "").strip()
        if not normalized or not party_id:
            return False
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM messaging_contacts WHERE phone=? AND party_id=? AND chat_id<>''",
                (normalized, party_id),
            ).fetchone()
        return bool(row)

    def send_otp_to_phone(self, party_id, phone, code, challenge_id="", actor=""):
        """Legacy OTP route, disabled in production; use central Safir gateway.

        Kept behind an explicit opt-in only for historical outbox regression
        tests. Business-bot OTP delivery is not an available application path.
        """
        if not self._allow_legacy_otp:
            raise MessagingError(
                "ارسال رمز از ربات اختصاصی کسب‌وکار غیرفعال است؛ تأیید شماره فقط از درگاه مرکزی سفیر گروه تجاری الماس انجام می‌شود."
            )

        party_id = str(party_id or "").strip()
        challenge_id = str(challenge_id or "").strip()
        normalized = normalize_phone(phone)
        otp = str(code or "").strip()
        if not party_id or not challenge_id:
            raise MessagingError("شناسهٔ پرونده یا درخواست تأیید برای صف ارسال رمز مشخص نیست.")
        if not normalized:
            raise MessagingError("شماره موبایل برای ارسال رمز از بله معتبر نیست.")
        if len(otp) != 6 or not otp.isdigit():
            raise MessagingError("رمز یک‌بارمصرف معتبر نیست.")
        with self._lock, self._connect() as conn:
            challenge = conn.execute(
                "SELECT party_id,phone,provider,status,expires_at,sent_at "
                "FROM phone_verification_challenges WHERE id=?", (challenge_id,),
            ).fetchone()
            if (not challenge or str(challenge["party_id"]) != party_id
                    or normalize_phone(challenge["phone"]) != normalized
                    or str(challenge["provider"] or "") != "bale"
                    or str(challenge["status"] or "") != "pending"
                    or challenge["sent_at"]):
                raise MessagingError("درخواست رمز برای این شخص معتبر یا در انتظار ارسال نیست.")
            try:
                if _parse_stamp(challenge["expires_at"]) <= _now():
                    raise MessagingError("مهلت رمز به پایان رسیده است؛ درخواست جدید ایجاد کنید.")
            except (TypeError, ValueError):
                raise MessagingError("زمان اعتبار درخواست رمز معتبر نیست؛ درخواست جدید ایجاد کنید.")
            if self._get(conn, "enabled", "0") != "1":
                raise MessagingError("ارسال بله در تنظیمات نرم‌افزار فعال نیست.")
            token = self._token(conn)
            contact = conn.execute(
                "SELECT chat_id,party_id FROM messaging_contacts WHERE phone=?", (normalized,),
            ).fetchone()
            if not contact or not contact["chat_id"]:
                raise MessagingError(
                    "این شماره هنوز به ربات بله متصل نشده است. ابتدا شخص باید ربات را باز کند و شمارهٔ خودش را با دکمهٔ اشتراک‌گذاری شماره ارسال کند."
                )
            if str(contact["party_id"] or "") != party_id:
                raise MessagingError(
                    "اتصال این شماره به این پرونده توسط مدیر تأیید نشده است؛ برای حفظ محرمانگی، رمز ارسال نشد."
                )
            chat_id = str(contact["chat_id"])
            message = "رمز یک‌بارمصرف رسم کاسبی: {}\nاعتبار رمز ۵ دقیقه است. این رمز را در اختیار دیگران قرار ندهید.".format(otp)
            existing = conn.execute(
                "SELECT id,status FROM messaging_outbox WHERE related_ref=? AND category='otp' LIMIT 1",
                (challenge_id,),
            ).fetchone()
            if existing:
                item_id = str(existing["id"])
            else:
                item_id = self._insert_outbox(
                    conn, "party:" + party_id, "رمز یک‌بارمصرف", chat_id, message,
                    "otp", STATUS_PENDING, actor, phone=normalized, party_id=party_id,
                    retry_until=challenge["expires_at"], max_attempts=self.OUTBOX_MAX_ATTEMPTS,
                    related_ref=challenge_id,
                )
        # Try once immediately. If a retryable failure occurs, the durable row
        # remains queued and the periodic worker will retry it until expiry.
        self.process_outbox(limit=1, item_ids=[item_id], sync_updates=False)
        with self._lock, self._connect() as conn:
            result = conn.execute(
                "SELECT status,last_error,next_attempt_at,sent_at FROM messaging_outbox WHERE id=?",
                (item_id,),
            ).fetchone()
        if not result:
            raise MessagingError("ثبت درخواست ارسال رمز در صف ناموفق بود.")
        if result["status"] == STATUS_FAILED:
            raise MessagingError(result["last_error"] or "ارسال رمز از ربات بله ناموفق بود.")
        if result["status"] == STATUS_CANCELLED:
            raise MessagingError("ارسال رمز لغو شد؛ تنظیمات ربات تغییر کرده است.")
        status = STATUS_SENT if result["status"] == STATUS_SENT else "queued"
        return {
            "status": status,
            "provider": "bale",
            "phone": normalized,
            "chat_id": chat_id,
            "challenge_id": challenge_id,
            "next_attempt_at": result["next_attempt_at"] or "",
            "sent_at": result["sent_at"] or "",
        }

    def unlink_contact(self, phone):
        with self._lock, self._connect() as conn:
            normalized = normalize_phone(phone)
            row = conn.execute("SELECT chat_id FROM messaging_contacts WHERE phone=?", (normalized,)).fetchone()
            if row:
                conn.execute("DELETE FROM messaging_contacts WHERE phone=?", (normalized,))
                conn.execute("UPDATE messaging_customer_report_subscriptions SET is_active=0 WHERE chat_id=?",
                             (str(row["chat_id"]),))

    def _link_contact(self, phone, chat_id, name, party_id=""):
        """Link a voluntarily shared own-contact; non-empty party_id is only passed after invite verification."""
        with self._lock, self._connect() as conn:
            previous = conn.execute(
                "SELECT chat_id,display_name FROM messaging_contacts WHERE phone=?", (phone,),
            ).fetchone()
            conn.execute("DELETE FROM messaging_contacts WHERE chat_id=? AND phone<>?", (str(chat_id), phone))
            conn.execute("INSERT INTO messaging_contacts(phone,chat_id,display_name,linked_at,party_id) VALUES(?,?,?,?,?) "
                         "ON CONFLICT(phone) DO UPDATE SET "
                         "party_id=CASE WHEN excluded.party_id<>'' THEN excluded.party_id "
                         "WHEN messaging_contacts.chat_id=excluded.chat_id THEN messaging_contacts.party_id ELSE '' END, "
                         "chat_id=excluded.chat_id, display_name=excluded.display_name, linked_at=excluded.linked_at",
                         (phone, str(chat_id), str(name or ""), _stamp(), str(party_id or "")))
            conn.execute(
                "UPDATE messaging_outbox SET chat_id=?,status=?,"
                "retry_until=CASE WHEN category='otp' THEN retry_until ELSE ? END,"
                "max_attempts=CASE WHEN category='otp' THEN max_attempts ELSE ? END "
                "WHERE phone=? AND status=?",
                (str(chat_id), STATUS_PENDING,
                 _stamp(_now() + timedelta(seconds=self.OUTBOX_DEFAULT_RETRY_WINDOW_SECONDS)),
                 self.OUTBOX_AUTOMATIC_MAX_ATTEMPTS, phone, STATUS_AWAITING),
            )
            return previous is None or str(previous["chat_id"]) != str(chat_id)

    def _handle_party_link_invitation_code(self, token, chat_id, sender_id, text):
        """Consume an eight-digit invite code in a private chat and ask for the user's own phone."""
        if not chat_id or str(chat_id) != str(sender_id or "") or not text:
            return False
        raw = str(text or "").strip().translate(_DIGIT_TABLE)
        match = re.fullmatch(r"(?:کد(?:\s+دعوت)?\s*[:：\-]?\s*)?([0-9]{8})", raw)
        if not match:
            return False
        code = match.group(1)
        now = _now()
        now_text = _stamp(now)
        with self._lock, self._connect() as conn:
            attempt = conn.execute(
                "SELECT window_start,attempts FROM messaging_party_link_code_attempts WHERE chat_id=?",
                (str(chat_id),),
            ).fetchone()
            if attempt:
                try:
                    same_window = (now - _parse_stamp(attempt["window_start"])).total_seconds() < 3600
                except (TypeError, ValueError):
                    same_window = False
                if same_window and int(attempt["attempts"] or 0) >= 5:
                    too_many = True
                else:
                    too_many = False
                    conn.execute(
                        "INSERT INTO messaging_party_link_code_attempts(chat_id,window_start,attempts) VALUES(?,?,1) "
                        "ON CONFLICT(chat_id) DO UPDATE SET window_start=excluded.window_start,attempts="
                        "CASE WHEN ? THEN 1 ELSE messaging_party_link_code_attempts.attempts+1 END",
                        (str(chat_id), now_text, 1 if not same_window else 0),
                    )
            else:
                too_many = False
                conn.execute(
                    "INSERT INTO messaging_party_link_code_attempts(chat_id,window_start,attempts) VALUES(?,?,1)",
                    (str(chat_id), now_text),
                )
            if too_many:
                invite = None
            else:
                rows = conn.execute(
                    "SELECT * FROM messaging_party_link_invites WHERE status IN ('prepared','sent','awaiting_contact','expired') "
                    "ORDER BY created_at DESC LIMIT 500"
                ).fetchall()
                invite = None
                for row in rows:
                    try:
                        candidate = _invitation_code_hash(code, row["code_salt"])
                    except Exception:
                        continue
                    if hmac.compare_digest(str(row["code_hash"]), candidate):
                        invite = dict(row)
                        break
        if too_many:
            self._safe_reply(token, chat_id, "تعداد تلاش برای واردکردن کد دعوت بیش از حد مجاز است؛ بعداً دوباره تلاش کنید.")
            return True
        if not invite:
            self._safe_reply(token, chat_id, "کد دعوت معتبر نیست یا قبلاً استفاده شده است. کد را بررسی کنید یا از کسب‌وکار دعوت تازه بگیرید.")
            return True
        try:
            expired = _parse_stamp(invite["expires_at"]) <= now
        except (TypeError, ValueError):
            expired = True
        if expired or invite["status"] == "expired":
            self.update_party_link_invite(invite["id"], "expired", error="مهلت کد دعوت پایان یافته است.")
            self._safe_reply(token, chat_id, "مهلت این کد دعوت تمام شده است؛ لطفاً از کسب‌وکار دعوت تازه بگیرید.")
            return True
        if invite["status"] == "awaiting_contact":
            if str(invite.get("chat_id") or "") != str(chat_id):
                self._safe_reply(token, chat_id, "این کد دعوت قبلاً در گفت‌وگوی دیگری استفاده شده است؛ کد تازه بگیرید.")
                return True
        elif invite["status"] in ("prepared", "sent"):
            with self._lock, self._connect() as conn:
                conn.execute(
                    "UPDATE messaging_party_link_invites SET status='awaiting_contact',chat_id=?,updated_at=? WHERE id=? "
                    "AND status IN ('prepared','sent')", (str(chat_id), now_text, invite["id"]),
                )
        else:
            self._safe_reply(token, chat_id, "این کد دعوت دیگر فعال نیست؛ لطفاً از کسب‌وکار دعوت تازه بگیرید.")
            return True
        self._safe_reply(token, chat_id, self.invite_code_prompt_text, request_contact=True)
        return True

    def _pending_party_link_invite_for_chat(self, chat_id):
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM messaging_party_link_invites WHERE chat_id=? AND status='awaiting_contact' "
                "ORDER BY created_at DESC LIMIT 1", (str(chat_id),),
            ).fetchone()
        return dict(row) if row else None

    def sync_updates(self, remove_webhook=False):
        """Poll incoming messages and link only the sender's voluntarily shared phone.

        Bale's successful getMe response only verifies the token. It does not prove
        that getUpdates can read the bot's queue: an active webhook (or another
        polling client) can consume/hold updates independently.
        """
        if not self._send_lock.acquire(False):
            raise MessagingError("دریافت رویدادهای بله در حال انجام است؛ چند لحظه بعد دوباره امتحان کنید.")
        process_lock = _acquire_process_file_lock(self.database_path + ".updates.lock")
        if process_lock is None:
            self._send_lock.release()
            raise MessagingError("سرویس پس‌زمینه بله در حال دریافت پیام‌هاست؛ چند لحظه دیگر دوباره تلاش کنید.")
        try:
            with self._lock, self._connect() as conn:
                token = self._token(conn)
                offset = int(self._get(conn, "last_update_id", "0") or 0) + 1
            if remove_webhook:
                deleted = self._call(token, "deleteWebhook", {"drop_pending_updates": False})
                if deleted is False:
                    raise MessagingError("وب‌هوک قبلی بله حذف نشد؛ دریافت شماره‌ها انجام نشد.")
            else:
                webhook = self._call(token, "getWebhookInfo", {}) or {}
                if isinstance(webhook, dict) and str(webhook.get("url") or "").strip():
                    raise MessagingWebhookConflict(
                        "برای این ربات وب‌هوک فعال است و دریافت شماره‌ها با روش polling انجام نمی‌شود. "
                        "برای ادامه، با تأیید شما وب‌هوک حذف می‌شود؛ پیام‌های معوق حذف نخواهند شد."
                    )
            updates = self._call(token, "getUpdates", {"offset": offset, "timeout": 5, "limit": 100})
            if updates is None:
                updates = []
            if not isinstance(updates, list):
                raise MessagingError("پاسخ دریافت رویدادهای بله قابل پردازش نیست؛ هیچ شماره‌ای تغییر نکرد.")
            linked = prompted = prompt_failed = ignored = already_linked = link_mismatch = 0
            link_mismatch_details = []
            last_id = offset - 1
            for update in updates:
                if not isinstance(update, dict):
                    ignored += 1
                    continue
                try:
                    update_id = int(update.get("update_id") or 0)
                except (TypeError, ValueError):
                    update_id = 0
                last_id = max(last_id, update_id)
                callback = update.get("callback_query") or {}
                callback_data = str(callback.get("data") or "")
                if callback_data.startswith("rkclub|"):
                    handler = self._customer_report_handler
                    menu_handler = getattr(handler, "handle_menu_callback", None) if handler is not None else None
                    try:
                        if callable(menu_handler):
                            menu_handler(callback, token)
                        else:
                            self._call(token, "answerCallbackQuery", {
                                "callback_query_id": str(callback.get("id") or ""),
                                "text": "این منو در دسترس نیست.",
                            })
                    except Exception:
                        try:
                            self._call(token, "answerCallbackQuery", {
                                "callback_query_id": str(callback.get("id") or ""),
                                "text": "پردازش درخواست ناموفق بود.",
                            })
                        except Exception:
                            pass
                    continue
                if callback_data.startswith("rkack|"):
                    pieces = callback_data.split("|")
                    if len(pieces) == 3 and pieces[2] in ("yes", "no"):
                        try:
                            self._answer_approval_callback(token, callback, pieces[1], pieces[2])
                        except Exception:
                            ignored += 1
                    else:
                        ignored += 1
                    continue
                if callback_data.startswith("rkrpt|") and self._customer_report_handler is not None:
                    try:
                        self._customer_report_handler.handle_callback(callback, token)
                    except Exception:
                        try:
                            self._call(token, "answerCallbackQuery", {
                                "callback_query_id": str(callback.get("id") or ""),
                                "text": "پردازش درخواست ناموفق بود."})
                        except Exception:
                            pass
                    continue
                message = update.get("message") or update.get("edited_message") or {}
                chat = message.get("chat") or {}
                chat_id = chat.get("id")
                sender = message.get("from") or {}
                sender_id = sender.get("id")
                contact = message.get("contact")
                if message.get("text") and self._handle_party_link_invitation_code(
                        token, chat_id, sender_id, message.get("text")):
                    continue
                sender_display_name = " ".join(filter(None, (
                    str(sender.get("first_name") or "").strip(),
                    str(sender.get("last_name") or "").strip(),
                )))
                # Free-form approval notes are handled only by the internal
                # notification bot. The customer-club bot is button-driven and
                # must never accept customer text as a manager approval response.
                if (message.get("text") and not self.customer_club_mode
                        and self._handle_approval_note(
                            token, chat_id, sender_id, message.get("text"),
                            source_update_id=update_id, sender_name=sender_display_name)):
                    continue
                if not chat_id:
                    ignored += 1
                    continue
                # Contact-sharing is valid only in the sender's private chat.
                if contact:
                    phone = normalize_phone(contact.get("phone_number"))
                    contact_owner = contact.get("user_id")
                    private_sender = str(chat_id) == str(sender_id or "")
                    own_contact = bool(contact_owner) and str(contact_owner) == str(sender_id or "")
                    # A valid, already manager-approved link must not be trapped
                    # behind an old pending/expired invitation. When a user re-shares
                    # the same verified contact, repair any duplicate legacy rows and
                    # restore the authorized report menu first. Blank party bindings
                    # still follow the invitation flow below; re-sharing alone never
                    # grants a new business-party binding.
                    if phone and sender_id and private_sender:
                        with self._lock, self._connect() as conn:
                            existing_approved = conn.execute(
                                "SELECT party_id FROM messaging_contacts WHERE phone=? AND chat_id=?",
                                (phone, str(chat_id)),
                            ).fetchone()
                        if existing_approved and str(existing_approved["party_id"] or "").strip():
                            name = " ".join(filter(None, (contact.get("first_name"), contact.get("last_name"))))
                            self._link_contact(phone, chat_id, name or sender.get("first_name") or "")
                            already_linked += 1
                            handler = self._customer_report_handler
                            handled = False
                            if handler is not None:
                                try:
                                    callback = getattr(handler, "on_existing_contact_reaffirmed", None)
                                    if callable(callback):
                                        handled = bool(callback(phone, chat_id, token))
                                except Exception:
                                    handled = False
                            if not handled:
                                self._safe_reply(token, chat_id, self.contact_linked_text, remove_keyboard=True)
                            continue
                    invite = self._pending_party_link_invite_for_chat(chat_id) if private_sender else None
                    if invite:
                        try:
                            invite_expired = _parse_stamp(invite["expires_at"]) <= _now()
                        except (TypeError, ValueError):
                            invite_expired = True
                        if invite_expired:
                            self.update_party_link_invite(invite["id"], "expired", error="مهلت کد دعوت پیش از تأیید شماره پایان یافت.")
                            self._safe_reply(token, chat_id, "مهلت دعوت تمام شده است؛ لطفاً از کسب‌وکار دعوت تازه بگیرید.", remove_keyboard=True)
                            ignored += 1
                            continue
                        expected_phone = normalize_phone(invite.get("expected_phone"))
                        if not (phone and sender_id and own_contact and phone == expected_phone):
                            mismatch_error = "شمارهٔ اشتراک‌گذاری‌شده با شمارهٔ پرونده مطابقت نداشت یا مالکیت مخاطب تأیید نشد."
                            self.update_party_link_invite(
                                invite["id"], "mismatch", error=mismatch_error,
                                mismatch_phone=_mask_phone(phone),
                            )
                            link_mismatch_details.append({
                                "party_id": str(invite.get("party_id") or ""),
                                "party_name": str(invite.get("party_name") or "طرف حساب"),
                                "expected_phone_masked": _mask_phone(expected_phone),
                                "provided_phone_masked": _mask_phone(phone),
                                "error": mismatch_error,
                            })
                            self._safe_reply(token, chat_id, self.invite_phone_mismatch_text, remove_keyboard=True)
                            link_mismatch += 1
                            continue
                        name = " ".join(filter(None, (contact.get("first_name"), contact.get("last_name"))))
                        was_new = self._link_contact(
                            phone, chat_id, name or sender.get("first_name") or "", party_id=invite["party_id"],
                        )
                        self.update_party_link_invite(invite["id"], "linked", chat_id=str(chat_id))
                        if was_new:
                            linked += 1
                        else:
                            already_linked += 1
                        welcome_text = self._welcome_text_for_link(invite, name, sender)
                        self._safe_reply(token, chat_id, welcome_text, remove_keyboard=True)
                        if self._customer_report_handler is not None:
                            try:
                                self._customer_report_handler.on_contact_linked(phone, chat_id, token)
                            except Exception:
                                pass
                        with self._lock, self._connect() as conn:
                            pending_approvals = [row["id"] for row in conn.execute(
                                "SELECT id FROM messaging_approvals WHERE phone=? AND status='awaiting_contact' "
                                "AND expires_at>=? ORDER BY created_at", (phone, _stamp()),
                            ).fetchall()]
                        for approval_id in pending_approvals:
                            try:
                                self._send_approval_record(approval_id, token=token)
                            except MessagingError:
                                pass
                        continue
                    if phone and sender_id and private_sender:
                        # Some provider/client versions omit contact.user_id. Never
                        # treat that metadata gap as proof of ownership and never
                        # silently swallow it: request a fresh own-contact share with
                        # an explicit message. All existing-link repair below is only
                        # reached after ownership has been verified.
                        if not own_contact:
                            self._safe_reply(
                                token, chat_id,
                                "بله مالکیت شمارهٔ اشتراک‌گذاری‌شده را در این پیام تأیید نکرد. برای حفاظت از اطلاعات مالی، هیچ دسترسی تغییر نکرد. لطفاً از دکمهٔ «اشتراک‌گذاری شمارهٔ من» در گفتگوی خصوصی استفاده کنید؛ اگر این پیام تکرار شد، مدیر فروشگاه باید اتصال قبلی را بررسی کند.",
                                request_contact=True,
                            )
                            ignored += 1
                            continue
                        # Do not create or reassign a business connection just because
                        # someone shares a contact. New connections require a current,
                        # phone-bound invitation code. Preserve an existing exact link.
                        with self._lock, self._connect() as conn:
                            existing = conn.execute(
                                "SELECT phone,chat_id FROM messaging_contacts WHERE phone=? OR chat_id=?",
                                (phone, str(chat_id)),
                            ).fetchall()
                        same_existing_link = any(
                            str(row["phone"]) == phone and str(row["chat_id"]) == str(chat_id)
                            for row in existing
                        )
                        if same_existing_link:
                            already_linked += 1
                            # Repair duplicate legacy rows for this chat. The
                            # exact phone/chat binding is already established and
                            # the sender has re-shared their own contact, so this
                            # only removes stale sibling rows; it does not bind a
                            # new phone or a new chat to a business record.
                            name = " ".join(filter(None, (contact.get("first_name"), contact.get("last_name"))))
                            self._link_contact(phone, chat_id, name or sender.get("first_name") or "")
                            handler = self._customer_report_handler
                            handled = False
                            if handler is not None:
                                try:
                                    callback = getattr(handler, "on_existing_contact_reaffirmed", None)
                                    if callable(callback):
                                        handled = bool(callback(phone, chat_id, token))
                                except Exception:
                                    handled = False
                            if not handled:
                                self._safe_reply(token, chat_id, self.contact_linked_text, remove_keyboard=True)
                            continue
                        self._safe_reply(token, chat_id, self.contact_invite_required_text, remove_keyboard=True)
                        ignored += 1
                        continue
                    ignored += 1
                    continue
                if message.get("text") and sender_id and str(chat_id) == str(sender_id):
                    if self._customer_report_handler is not None:
                        try:
                            if self._customer_report_handler.handle_message(message, token):
                                continue
                        except Exception:
                            try:
                                self._safe_reply(token, chat_id,
                                    "پردازش درخواست گزارش ناموفق بود؛ لطفاً دوباره از منوی گزارش‌های من شروع کنید.")
                            except Exception:
                                pass
                            continue
                    captured_id = self._capture_operator_inbox_message(
                        update_id, chat_id, sender_id,
                        " ".join(filter(None, (str(sender.get("first_name") or "").strip(),
                                                str(sender.get("last_name") or "").strip()))),
                        message.get("text"), message=message,
                    )
                    if captured_id:
                        self._safe_reply(token, chat_id,
                            "پیام شما ثبت شد و برای پاسخ به مسئول فروشگاه ارسال شد. شناسه پیگیری: {}".format(
                                str(captured_id).replace("-", "")[:12].upper()))
                        continue
                    if self._safe_reply(token, chat_id, self.contact_request_text, request_contact=True):
                        prompted += 1
                    else:
                        prompt_failed += 1
                else:
                    ignored += 1
            if updates:
                with self._lock, self._connect() as conn:
                    self._set(conn, "last_update_id", str(last_id))
            return {"linked": linked, "prompted": prompted, "updates_seen": len(updates),
                    "prompt_failed": prompt_failed, "already_linked": already_linked,
                    "link_mismatch": link_mismatch, "link_mismatch_details": link_mismatch_details,
                    "ignored": ignored}
        finally:
            _release_process_file_lock(process_lock)
            self._send_lock.release()

    def _welcome_text_for_link(self, invite, contact_name="", sender=None):
        """Render the right welcome copy for the linked bot without changing auth data."""
        text = str(self.invite_linked_text or INVITE_LINKED_TEXT)
        if self.customer_club_mode:
            sender = sender if isinstance(sender, dict) else {}
            welcome_name = str(
                (invite or {}).get("party_name") or contact_name or sender.get("first_name") or "دوست عزیز"
            ).strip() or "دوست عزیز"
            text = text.replace("{customer}", welcome_name)
        return text

    def _safe_reply(self, token, chat_id, text, request_contact=False, remove_keyboard=False):
        payload = {"chat_id": chat_id, "text": text}
        if request_contact:
            payload["reply_markup"] = {"keyboard": [[{"text": "اشتراک‌گذاری شمارهٔ من", "request_contact": True}]],
                                       "resize_keyboard": True, "one_time_keyboard": True}
        elif remove_keyboard:
            payload["reply_markup"] = {"remove_keyboard": True}
        try:
            self._call(token, "sendMessage", payload)
            return True
        except MessagingError:
            return False  # خطای پاسخ راهنما در نتیجهٔ همگام‌سازی به UI گزارش می‌شود.

    # ----- صف خروجی -----
    def _insert_outbox(self, conn, recipient_id, name, chat_id, message, category, status, actor,
                       phone="", party_id="", retry_until="", max_attempts=None, related_ref=""):
        item_id = _new_id()
        category_text = str(category or "manual")
        is_otp = category_text == "otp"
        attempts_limit = (
            (self.OUTBOX_MAX_ATTEMPTS if is_otp else self.OUTBOX_AUTOMATIC_MAX_ATTEMPTS)
            if max_attempts is None else max(1, int(max_attempts))
        )
        created_at = _now()
        # Ordinary messages start their bounded automatic-retry window at enqueue
        # time. OTP expiry is provided by its challenge and must never be extended.
        deadline = str(retry_until or "")
        if not deadline and not is_otp and status == STATUS_PENDING:
            deadline = _stamp(created_at + timedelta(seconds=self.OUTBOX_DEFAULT_RETRY_WINDOW_SECONDS))
        conn.execute(
            "INSERT INTO messaging_outbox(id,recipient_id,recipient_name,chat_id,message_text,category,status,"
            "attempts,last_error,created_at,gregorian_date,sent_at,created_by,phone,party_id,next_attempt_at,"
            "retry_until,max_attempts,last_attempt_at,related_ref) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (item_id, recipient_id, name, chat_id, message, category_text, status, 0, "", _stamp(created_at),
             created_at.date().isoformat(), "", str(actor or ""), phone, party_id, "", deadline,
             attempts_limit, "", str(related_ref or "")))
        return item_id

    @staticmethod
    def _clean_message(text):
        message = str(text or "").strip()
        if not message:
            raise MessagingError("متن پیام خالی است.")
        if len(message) > MAX_MESSAGE_LENGTH:
            raise MessagingError("متن پیام از {} نویسه بلندتر است.".format(MAX_MESSAGE_LENGTH))
        return message

    def is_party_linked(self, party_id, expected_phone=""):
        """Check that this exact party has a verified private chat on this bot.

        An optional phone check prevents a stale phone/chat binding from being
        treated as current after the party's mobile number changes.
        """
        party_id = str(party_id or "").strip()
        if not party_id:
            return False
        wanted_phone = normalize_phone(expected_phone) if expected_phone else ""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT phone,chat_id,party_id FROM messaging_contacts WHERE party_id=? "
                "AND TRIM(COALESCE(phone,''))<>'' AND TRIM(COALESCE(chat_id,''))<>''",
                (party_id,),
            ).fetchall()
        return any(
            str(row["party_id"] or "") == party_id
            and (not wanted_phone or normalize_phone(row["phone"]) == wanted_phone)
            for row in rows
        )

    def enqueue_for_linked_party_once(self, party, event_key, text,
                                      category="customer_club_goal_reached", actor="سیستم"):
        """Queue an automatic notice only to the exact, verified party chat.

        ``event_key`` is atomically claimed in the same SQLite transaction as
        inserting the outbox row. A missing/stale contact is not claimed so the
        worker can try again after the customer completes the verified link.
        This method never falls back to a phone-only or name-based recipient.
        """
        party = dict(party or {})
        party_id = str(party.get("id") or "").strip()
        expected_phone = normalize_phone(party.get("mobile"))
        event_key = str(event_key or "").strip()
        message = self._clean_message(text)
        if not party_id or not expected_phone:
            return {"status": "not_linked", "queued": False, "already_queued": False}
        if not event_key or len(event_key) > 500:
            raise MessagingError("شناسهٔ رویداد پیام خودکار معتبر نیست.")
        if not self.is_sending_enabled():
            raise MessagingError("ربات ارسال‌کنندهٔ این اعلان فعال نیست یا مجوز ارسال ندارد.")

        category = str(category or "customer_club_goal_reached")
        recipient_id = "club-goal:{}:{}".format(event_key, party_id)
        recipient_name = str(party.get("display_name") or "عضو باشگاه").strip() or "عضو باشگاه"
        with self._lock, self._connect() as conn:
            # Serialize the event-key check and outbox insert across the desktop
            # app and the separate background worker.
            conn.execute("BEGIN IMMEDIATE")
            claimed = conn.execute(
                "SELECT 1 FROM messaging_event_log WHERE event=? AND doc_id=? LIMIT 1",
                (category, event_key),
            ).fetchone()
            existing = conn.execute(
                "SELECT id FROM messaging_outbox WHERE related_ref=? AND recipient_id=? AND category=? LIMIT 1",
                (event_key, recipient_id, category),
            ).fetchone()
            if claimed:
                if existing:
                    return {"status": "already_queued", "queued": False,
                            "already_queued": True, "outbox_id": str(existing["id"])}
                return {"status": "already_seen", "queued": False,
                        "already_queued": False, "outbox_id": ""}

            contact = conn.execute(
                "SELECT phone,chat_id,display_name,party_id FROM messaging_contacts "
                "WHERE party_id=? AND TRIM(COALESCE(phone,''))<>'' "
                "AND TRIM(COALESCE(chat_id,''))<>'' ORDER BY linked_at DESC LIMIT 1",
                (party_id,),
            ).fetchone()
            if (not contact or str(contact["party_id"] or "") != party_id
                    or normalize_phone(contact["phone"]) != expected_phone
                    or not str(contact["chat_id"] or "").strip()):
                return {"status": "not_linked", "queued": False,
                        "already_queued": False, "outbox_id": ""}

            outbox_id = self._insert_outbox(
                conn, recipient_id, recipient_name, str(contact["chat_id"]), message,
                category, STATUS_PENDING, actor, phone=expected_phone, party_id=party_id,
                related_ref=event_key,
            )
            conn.execute(
                "INSERT INTO messaging_event_log(event,doc_id,created_at) VALUES(?,?,?)",
                (category, event_key, _stamp()),
            )
            return {"status": "queued", "queued": True,
                    "already_queued": False, "outbox_id": outbox_id}

    def enqueue(self, recipient_ids, text, category="manual", actor=""):
        message = self._clean_message(text)
        ids = [item for item in dict.fromkeys(recipient_ids or ())]
        if not ids:
            raise MessagingError("حداقل یک گیرنده انتخاب کنید.")
        created = []
        with self._lock, self._connect() as conn:
            for recipient_id in ids:
                row = conn.execute("SELECT * FROM messaging_recipients WHERE id=?", (recipient_id,)).fetchone()
                if not row or not row["is_active"]:
                    raise MessagingError("گیرندهٔ انتخاب‌شده وجود ندارد یا غیرفعال است.")
                created.append(self._insert_outbox(conn, row["id"], row["display_name"], row["chat_id"],
                                                   message, category, STATUS_PENDING, actor))
        return created

    def enqueue_for_linked_contacts(self, text, campaign_id, category="club_campaign", actor=""):
        """Queue one campaign for each verified party contact linked to this bot.

        ``campaign_id`` and party id form the idempotency key, so retrying the same
        UI action never creates duplicate outbox rows. Only chats explicitly linked
        to a party by the invite/phone-verification flow are included.
        """
        message = self._clean_message(text)
        campaign = str(campaign_id or "").strip()
        if not campaign or len(campaign) > 160:
            raise MessagingError("شناسهٔ کمپین معتبر نیست؛ پیام در صف قرار نگرفت.")
        if not self.is_sending_enabled():
            raise MessagingError("ربات باشگاه مشتریان فعال نیست یا مجوز ارسال ندارد.")
        queued, already = 0, 0
        with self._lock, self._connect() as conn:
            contacts = conn.execute(
                "SELECT phone,chat_id,display_name,party_id FROM messaging_contacts "
                "WHERE TRIM(COALESCE(phone,''))<>'' AND TRIM(COALESCE(chat_id,''))<>'' "
                "AND TRIM(COALESCE(party_id,''))<>'' ORDER BY linked_at"
            ).fetchall()
            if not contacts:
                raise MessagingError("هنوز هیچ مشتریِ تأییدشده‌ای به ربات باشگاه متصل نیست.")
            for contact in contacts:
                party_id = str(contact["party_id"] or "").strip()
                phone = normalize_phone(contact["phone"])
                chat_id = str(contact["chat_id"] or "").strip()
                if not party_id or not phone or not chat_id:
                    continue
                recipient_id = "club-campaign:{}:{}".format(campaign, party_id)
                existing = conn.execute(
                    "SELECT id FROM messaging_outbox WHERE related_ref=? AND recipient_id=? AND category=? LIMIT 1",
                    (campaign, recipient_id, str(category or "club_campaign")),
                ).fetchone()
                if existing:
                    already += 1
                    continue
                self._insert_outbox(
                    conn, recipient_id, str(contact["display_name"] or "عضو باشگاه"), chat_id,
                    message, str(category or "club_campaign"), STATUS_PENDING, actor,
                    phone=phone, party_id=party_id, related_ref=campaign,
                )
                queued += 1
        return {"campaign_id": campaign, "queued": queued, "already_queued": already,
                "recipient_count": queued + already}

    def enqueue_for_parties(self, parties, text, category="manual", actor=""):
        """پیام را برای اشخاص بر اساس شمارهٔ موبایل ثبت‌شده در اطلاعات پایه در صف می‌گذارد.

        شخصی که هنوز شمارهٔ خود را به ربات نداده، با وضعیت «در انتظار اتصال شخص» می‌ماند و به‌محض
        اتصال خودکار ارسال می‌شود. خروجی: (شناسه‌های صف، فهرست اشخاص بدون شمارهٔ معتبر).
        """
        message = self._clean_message(text)
        created, skipped = [], []
        with self._lock, self._connect() as conn:
            for party in parties or ():
                name = str(party.get("display_name") or "").strip() or "بدون نام"
                phone = normalize_phone(party.get("mobile"))
                if not phone:
                    skipped.append(name)
                    continue
                row = conn.execute("SELECT chat_id FROM messaging_contacts WHERE phone=?", (phone,)).fetchone()
                chat_id = row["chat_id"] if row else ""
                created.append(self._insert_outbox(
                    conn, "party:" + str(party.get("id") or ""), name, chat_id, message, category,
                    STATUS_PENDING if chat_id else STATUS_AWAITING, actor, phone=phone,
                    party_id=str(party.get("id") or "")))
        if not created and not skipped:
            raise MessagingError("حداقل یک گیرنده انتخاب کنید.")
        return created, skipped

    def list_outbox(self, statuses=None, start_date=None, end_date=None, limit=500):
        clauses, params = [], []
        if statuses:
            clauses.append("status IN ({})".format(",".join("?" * len(statuses))))
            params.extend(statuses)
        if start_date:
            clauses.append("gregorian_date>=?")
            params.append(str(start_date))
        if end_date:
            clauses.append("gregorian_date<=?")
            params.append(str(end_date))
        sql = "SELECT * FROM messaging_outbox" + (" WHERE " + " AND ".join(clauses) if clauses else "")
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit))
        with self._lock, self._connect() as conn:
            rows = [dict(row) for row in conn.execute(sql, params).fetchall()]
        # OTP bodies are secrets. The queue retains the text only while a retry
        # is still possible, but the GUI and exports must never expose the code.
        for row in rows:
            if row.get("category") == "otp":
                row["message_text"] = "[رمز یک‌بارمصرف پنهان]"
                row["recipient_name"] = row.get("recipient_name") or "مخاطب رمز یک‌بارمصرف"
        return rows

    def cancel(self, item_ids):
        with self._lock, self._connect() as conn:
            for item_id in item_ids:
                row = conn.execute(
                    "SELECT category,related_ref FROM messaging_outbox WHERE id=? AND status IN (?,?,?)",
                    (item_id, STATUS_PENDING, STATUS_AWAITING, STATUS_FAILED),
                ).fetchone()
                if not row:
                    continue
                conn.execute(
                    "UPDATE messaging_outbox SET status=?,message_text=CASE WHEN category='otp' THEN '' "
                    "ELSE message_text END,last_error=? WHERE id=?",
                    (STATUS_CANCELLED, "ارسال توسط مدیر لغو شد.", item_id),
                )
                if row["category"] == "otp":
                    self._mark_otp_delivery(conn, row["related_ref"], STATUS_CANCELLED)

    def retry(self, item_ids):
        with self._lock, self._connect() as conn:
            for item_id in item_ids:
                row = conn.execute("SELECT chat_id,category,retry_until FROM messaging_outbox WHERE id=? AND status=?",
                                   (item_id, STATUS_FAILED)).fetchone()
                # OTP codes are short-lived and erased on terminal failure;
                # they cannot be manually retried after their security window.
                if row and row["category"] != "otp":
                    reset_status = STATUS_PENDING if row["chat_id"] else STATUS_AWAITING
                    retry_until = (_stamp(_now() + timedelta(seconds=self.OUTBOX_DEFAULT_RETRY_WINDOW_SECONDS))
                                   if reset_status == STATUS_PENDING else "")
                    conn.execute(
                        "UPDATE messaging_outbox SET status=?,last_error='',attempts=0,next_attempt_at='',"
                        "retry_until=?,max_attempts=?,last_attempt_at='' WHERE id=?",
                        (reset_status, retry_until, self.OUTBOX_AUTOMATIC_MAX_ATTEMPTS, item_id),
                    )


    def send_manual_message_to_party(self, party, message_text, actor=""):
        """Send a manually composed text/link only to the party's explicitly bound Bale chat.

        The phone must match a contact whose party_id is this exact party. Merely
        entering another person's phone number never grants access to that chat.
        Every attempt is recorded in the regular outgoing-message log.
        """
        party = dict(party or {})
        party_id = str(party.get("id") or "").strip()
        party_name = str(party.get("display_name") or "طرف حساب").strip()
        phone = normalize_phone(party.get("mobile"))
        message = self._clean_message(message_text)
        if not party_id:
            raise MessagingError("ابتدا اطلاعات طرف حساب را ذخیره کنید.")
        if not phone:
            raise MessagingError("شمارهٔ موبایل معتبر ثبت نشده است.")
        with self._lock, self._connect() as conn:
            if self._get(conn, "enabled", "0") != "1":
                raise MessagingError("ارسال پیام‌رسان بله غیرفعال است؛ ابتدا آن را در تنظیمات فعال کنید.")
            token = self._token(conn)
            contact = conn.execute(
                "SELECT chat_id,party_id FROM messaging_contacts WHERE phone=?", (phone,),
            ).fetchone()
            if not contact or not contact["chat_id"]:
                raise MessagingError("این شماره هنوز به ربات بله متصل نشده است؛ شخص باید ابتدا ربات را شروع کند و شمارهٔ خود را به اشتراک بگذارد.")
            if str(contact["party_id"] or "") != party_id:
                raise MessagingError("اتصال این شماره به این پرونده توسط مدیر تأیید نشده است؛ برای حفظ محرمانگی، پیام ارسال نشد.")
            chat_id = str(contact["chat_id"])
            log_id = self._insert_outbox(
                conn, "party:" + party_id, party_name, chat_id, message,
                "manual_party", STATUS_PENDING, actor, phone=phone, party_id=party_id,
                retry_until=_stamp(_now() + timedelta(seconds=self.OUTBOX_DEFAULT_RETRY_WINDOW_SECONDS)),
            )
        # Manual invitations and links use the same persistent queue as other
        # text messages. A transient failure leaves the row pending for the
        # periodic worker rather than losing the request or using another route.
        self.process_outbox(limit=1, item_ids=[log_id], sync_updates=False)
        with self._lock, self._connect() as conn:
            state = conn.execute(
                "SELECT status,last_error,next_attempt_at FROM messaging_outbox WHERE id=?", (log_id,),
            ).fetchone()
        if not state:
            raise MessagingError("ثبت پیام در صف ارسال ناموفق بود.")
        if state["status"] == STATUS_FAILED:
            raise MessagingError(state["last_error"] or "ارسال پیام به بله ناموفق بود.")
        return {
            "id": log_id,
            "status": STATUS_SENT if state["status"] == STATUS_SENT else "queued",
            "phone": phone, "party_id": party_id,
            "next_attempt_at": state["next_attempt_at"] or "",
        }

    def send_document_to_party(self, party, file_path, caption="", category="report", actor=""):
        """Send a generated report file to the party's voluntarily linked Bale chat.

        The document log stores the destination and result but never the bot token or
        the local filesystem path. ``file_path`` is read only for the duration of
        this call.
        """
        party = dict(party or {})
        party_id = str(party.get("id") or "")
        party_name = str(party.get("display_name") or "طرف حساب")
        phone = normalize_phone(party.get("mobile"))
        if not party_id:
            raise MessagingError("طرف حساب گزارش مشخص نشده است.")
        if not phone:
            raise MessagingError("برای این شخص شمارهٔ موبایل معتبر در اطلاعات پایه ثبت نشده است.")
        path = Path(file_path).expanduser()
        if not path.is_file():
            raise MessagingError("فایل گزارش برای ارسال پیدا نشد.")
        if path.stat().st_size <= 0:
            raise MessagingError("فایل گزارش خالی است و ارسال نمی‌شود.")
        with self._lock, self._connect() as conn:
            enabled = self._get(conn, "enabled", "0") == "1"
            token = self._token(conn) if enabled else None
            contact = conn.execute(
                "SELECT chat_id,party_id FROM messaging_contacts WHERE phone=?", (phone,),
            ).fetchone() if enabled else None
            if contact and contact["party_id"] and str(contact["party_id"]) != party_id:
                contact = None
        if not enabled:
            raise MessagingError("ارسال پیام‌رسان بله غیرفعال است؛ ابتدا آن را در تنظیمات فعال کنید.")
        if not contact:
            raise MessagingError("شمارهٔ این شخص هنوز به ربات بله متصل نشده است؛ ابتدا شخص باید شمارهٔ خود را با ربات به اشتراک بگذارد.")
        chat_id = str(contact["chat_id"])
        clean_caption = str(caption or "").strip()[:1024]
        file_name = path.name[:180]
        log_id = _new_id()
        created_at = _stamp()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO messaging_document_log(id,party_id,party_name,phone,chat_id,category,file_name,caption,status,created_at,created_by) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (log_id, party_id, party_name, phone, chat_id, str(category or "report"),
                 file_name, clean_caption, "pending", created_at, str(actor or "")),
            )
        lock_acquired = False
        try:
            # Serialize file delivery with polling/outbox delivery, but never
            # wait forever behind a stuck sender.  The previous `with` blocked
            # indefinitely if another worker retained this lock.
            lock_acquired = self._send_lock.acquire(timeout=75)
            if not lock_acquired:
                raise MessagingError(
                    "ارسال گزارش به‌دلیل مشغول‌بودن سرویس ارسال بله متوقف شد؛ "
                    "صف پیام‌ها را بررسی و دوباره تلاش کنید."
                )
            payload = {
                "chat_id": chat_id, "caption": clean_caption,
                "document_path": str(path), "document_name": file_name,
            }
            if self._custom_sender is not None:
                result = self._custom_sender(token, "sendDocument", payload)
            else:
                result = default_bale_document_sender(
                    token, chat_id, path, clean_caption, allow_insecure=self._allow_insecure_tls(),
                    timeout=DOCUMENT_UPLOAD_TIMEOUT_SECONDS,
                )
            message_id = str((result or {}).get("message_id") or "") if isinstance(result, dict) else ""
            sent_at = _stamp()
            with self._lock, self._connect() as conn:
                conn.execute(
                    "UPDATE messaging_document_log SET status='sent',message_id=?,sent_at=?,last_error='' WHERE id=?",
                    (message_id, sent_at, log_id),
                )
            return {"id": log_id, "status": "sent", "message_id": message_id,
                    "party_name": party_name, "file_name": file_name, "sent_at": sent_at}
        except Exception as exc:
            error = _scrub(exc, token)
            with self._lock, self._connect() as conn:
                conn.execute(
                    "UPDATE messaging_document_log SET status='failed',last_error=? WHERE id=?",
                    (error, log_id),
                )
            if isinstance(exc, MessagingError):
                raise
            raise MessagingError("ارسال فایل گزارش ناموفق بود: {}".format(error))
        finally:
            if lock_acquired:
                try:
                    self._send_lock.release()
                except RuntimeError:
                    pass

    def _allow_insecure_tls(self):
        with self._lock, self._connect() as conn:
            return self._get(conn, "allow_insecure_tls", "0") == "1"

    def list_document_log(self, limit=200):
        try:
            limit = max(1, min(int(limit), 1000))
        except (TypeError, ValueError):
            limit = 200
        with self._lock, self._connect() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM messaging_document_log ORDER BY created_at DESC LIMIT ?", (limit,),
            ).fetchall()]

    @staticmethod
    def _retryable_exception(exc):
        if isinstance(exc, MessagingError):
            return bool(exc.retryable), int(exc.retry_after or 0)
        if isinstance(exc, (urllib.error.URLError, ssl.SSLError, OSError, TimeoutError, ConnectionError)):
            return True, 0
        return False, 0

    def _mark_otp_delivery(self, conn, challenge_id, status, sent_at=""):
        """Keep the verification challenge lifecycle in sync with its queued Bale message."""
        challenge_id = str(challenge_id or "").strip()
        if not challenge_id:
            return
        if status == STATUS_SENT and sent_at:
            challenge = conn.execute(
                "SELECT expires_at FROM phone_verification_challenges WHERE id=? AND provider='bale' "
                "AND status='pending' AND sent_at=''", (challenge_id,),
            ).fetchone()
            if not challenge:
                return
            try:
                still_valid = _parse_stamp(challenge["expires_at"]) > _parse_stamp(sent_at)
            except (TypeError, ValueError):
                still_valid = False
            if still_valid:
                conn.execute(
                    "UPDATE phone_verification_challenges SET sent_at=? WHERE id=? AND provider='bale' "
                    "AND status='pending' AND sent_at=''", (sent_at, challenge_id),
                )
            else:
                conn.execute(
                    "UPDATE phone_verification_challenges SET status='expired' WHERE id=? AND provider='bale' "
                    "AND status='pending' AND sent_at=''", (challenge_id,),
                )
        elif status in (STATUS_FAILED, STATUS_CANCELLED):
            conn.execute(
                "UPDATE phone_verification_challenges SET status='failed' "
                "WHERE id=? AND provider='bale' AND status='pending' AND sent_at=''",
                (challenge_id,),
            )
        elif status == "expired":
            conn.execute(
                "UPDATE phone_verification_challenges SET status='expired' "
                "WHERE id=? AND provider='bale' AND status='pending' AND sent_at=''",
                (challenge_id,),
            )

    def _process_outbox(self, limit=20, item_ids=None, sync_updates=True):
        """Send due rows and retain transient failures for safe scheduled retries."""
        with self._lock, self._connect() as conn:
            if self._get(conn, "enabled", "0") != "1":
                raise MessagingError("ارسال پیام در تنظیمات پیام‌رسان بله فعال نیست.")
            token = self._token(conn)
        linked = 0
        link_mismatch = 0
        link_mismatch_details = []
        if sync_updates:
            try:
                sync_result = self.sync_updates()
                linked = int(sync_result.get("linked") or 0)
                link_mismatch = int(sync_result.get("link_mismatch") or 0)
                link_mismatch_details = list(sync_result.get("link_mismatch_details") or [])
            except MessagingError:
                # A webhook/network polling issue must not block already-linked
                # contacts from receiving their queued messages.
                pass
        now = _now()
        now_text = _stamp(now)
        expired_count = 0
        with self._lock, self._connect() as conn:
            # Upgrade already-pending ordinary messages from older builds to the
            # 72-hour automatic-retry policy, measured from their original enqueue
            # time. Never extend OTP expiry and never resurrect terminal failures.
            legacy_rows = conn.execute(
                "SELECT id,created_at,retry_until,max_attempts FROM messaging_outbox "
                "WHERE status=? AND category<>'otp'", (STATUS_PENDING,),
            ).fetchall()
            for legacy in legacy_rows:
                try:
                    created = _parse_stamp(legacy["created_at"])
                    desired_deadline = created + timedelta(seconds=self.OUTBOX_DEFAULT_RETRY_WINDOW_SECONDS)
                    current_deadline = _parse_stamp(legacy["retry_until"]) if legacy["retry_until"] else None
                    # Give legacy rows their enqueue-time deadline if it is missing,
                    # or extend older 24-hour deadlines to 72 hours. Never move a
                    # later deadline earlier and never grant a fresh window to a
                    # row that was already older than the policy window.
                    should_set_deadline = current_deadline is None
                    should_extend = (current_deadline is not None and current_deadline < desired_deadline
                                     and desired_deadline > now)
                except (TypeError, ValueError, OverflowError):
                    # If old timestamps are corrupt, do not invent a fresh window.
                    should_set_deadline = False
                    should_extend = False
                if should_set_deadline or should_extend:
                    conn.execute(
                        "UPDATE messaging_outbox SET retry_until=?,max_attempts=? "
                        "WHERE id=? AND status=? AND category<>'otp'",
                        (_stamp(desired_deadline), self.OUTBOX_AUTOMATIC_MAX_ATTEMPTS,
                         legacy["id"], STATUS_PENDING),
                    )
                elif int(legacy["max_attempts"] or 0) < self.OUTBOX_AUTOMATIC_MAX_ATTEMPTS:
                    conn.execute(
                        "UPDATE messaging_outbox SET max_attempts=? WHERE id=? AND status=? AND category<>'otp'",
                        (self.OUTBOX_AUTOMATIC_MAX_ATTEMPTS, legacy["id"], STATUS_PENDING),
                    )

            # Complete expired retry windows before selecting due messages. OTP
            # bodies are scrubbed as soon as the short validity window ends.
            expiry_candidates = conn.execute(
                "SELECT id,category,related_ref,retry_until FROM messaging_outbox "
                "WHERE status=? AND retry_until<>''", (STATUS_PENDING,),
            ).fetchall()
            for expiry_row in expiry_candidates:
                try:
                    is_expired = _parse_stamp(expiry_row["retry_until"]) <= now
                except (TypeError, ValueError):
                    is_expired = True
                if not is_expired:
                    continue
                conn.execute(
                    "UPDATE messaging_outbox SET status=?,last_error=?,message_text=CASE "
                    "WHEN category='otp' THEN '' ELSE message_text END WHERE id=? AND status=?",
                    (STATUS_FAILED, "مهلت ارسال پیام به پایان رسید؛ ارسال خودکار متوقف شد.",
                     expiry_row["id"], STATUS_PENDING),
                )
                if expiry_row["category"] == "otp":
                    self._mark_otp_delivery(conn, expiry_row["related_ref"], "expired")
                expired_count += 1

            if item_ids:
                ids = tuple(dict.fromkeys(str(item) for item in item_ids if str(item)))
                if ids:
                    marks = ",".join("?" * len(ids))
                    rows = conn.execute(
                        "SELECT * FROM messaging_outbox WHERE status=? AND id IN ({}) ORDER BY created_at".format(marks),
                        (STATUS_PENDING,) + ids,
                    ).fetchall()
                else:
                    rows = []
            else:
                rows = conn.execute(
                    "SELECT * FROM messaging_outbox WHERE status=? ORDER BY created_at",
                    (STATUS_PENDING,),
                ).fetchall()
            awaiting = int(conn.execute(
                "SELECT COUNT(*) FROM messaging_outbox WHERE status=?", (STATUS_AWAITING,),
            ).fetchone()[0])

        pending = []
        for row in rows:
            try:
                due = not row["next_attempt_at"] or _parse_stamp(row["next_attempt_at"]) <= now
            except (TypeError, ValueError):
                due = True
            try:
                still_valid = not row["retry_until"] or _parse_stamp(row["retry_until"]) > now
            except (TypeError, ValueError):
                still_valid = False
            if due and still_valid:
                pending.append(row)
        if not item_ids:
            pending = pending[:max(1, int(limit))]

        sent = failed = retried = attempted = 0
        for row in pending:
            current_attempt = int(row["attempts"] or 0) + 1
            is_otp = str(row["category"] or "") == "otp"
            max_attempts = max(1, int(row["max_attempts"] or self.OUTBOX_MAX_ATTEMPTS))
            # Only OTP is capped by a number of attempts. Other messages are
            # retried automatically on transient errors until their 72-hour
            # deadline, regardless of the old max_attempts value in the row.
            if is_otp and current_attempt > max_attempts:
                error = "حداکثر تعداد تلاش ارسال رمز یک‌بارمصرف انجام شده است."
                outcome = STATUS_FAILED
                exception_retryable = False
                retry_after = 0
            else:
                try:
                    self._call(token, "sendMessage", {
                        "chat_id": row["chat_id"], "text": row["message_text"],
                    })
                    outcome, error = STATUS_SENT, ""
                    exception_retryable, retry_after = False, 0
                except Exception as exc:
                    error = _scrub(exc, token)
                    exception_retryable, retry_after = self._retryable_exception(exc)
                    outcome = STATUS_FAILED
            attempted += 1
            attempted_at = _stamp(_now())
            if outcome == STATUS_SENT:
                with self._lock, self._connect() as conn:
                    conn.execute(
                        "UPDATE messaging_outbox SET status=?,attempts=?,last_error='',sent_at=?,"
                        "last_attempt_at=?,next_attempt_at='',message_text=CASE "
                        "WHEN category='otp' THEN '' ELSE message_text END WHERE id=? AND status=?",
                        (STATUS_SENT, current_attempt, attempted_at, attempted_at, row["id"], STATUS_PENDING),
                    )
                    if row["category"] == "otp":
                        self._mark_otp_delivery(conn, row["related_ref"], STATUS_SENT, attempted_at)
                sent += 1
                continue

            retry_until_text = row["retry_until"] or _stamp(
                now + timedelta(seconds=self.OUTBOX_DEFAULT_RETRY_WINDOW_SECONDS)
            )
            try:
                retry_window_open = _parse_stamp(retry_until_text) > _now()
            except (TypeError, ValueError):
                retry_window_open = False
            can_retry = exception_retryable and retry_window_open and (not is_otp or current_attempt < max_attempts)
            if can_retry:
                if retry_after:
                    delay_seconds = retry_after
                elif is_otp:
                    delays = self.OUTBOX_RETRY_DELAYS_SECONDS
                    delay_seconds = delays[min(max(0, current_attempt - 1), len(delays) - 1)]
                else:
                    delays = self.OUTBOX_AUTOMATIC_RETRY_DELAYS_SECONDS
                    delay_seconds = delays[min(max(0, current_attempt - 1), len(delays) - 1)]
                next_try = _now() + timedelta(seconds=max(1, delay_seconds))
                try:
                    can_retry = next_try < _parse_stamp(retry_until_text)
                except (TypeError, ValueError):
                    can_retry = False
            if can_retry:
                with self._lock, self._connect() as conn:
                    conn.execute(
                        "UPDATE messaging_outbox SET status=?,attempts=?,last_error=?,sent_at='',"
                        "last_attempt_at=?,next_attempt_at=?,retry_until=? WHERE id=? AND status=?",
                        (STATUS_PENDING, current_attempt, error, attempted_at, _stamp(next_try),
                         retry_until_text, row["id"], STATUS_PENDING),
                    )
                retried += 1
            else:
                with self._lock, self._connect() as conn:
                    conn.execute(
                        "UPDATE messaging_outbox SET status=?,attempts=?,last_error=?,sent_at='',"
                        "last_attempt_at=?,next_attempt_at='',retry_until=?,message_text=CASE "
                        "WHEN category='otp' THEN '' ELSE message_text END WHERE id=? AND status=?",
                        (STATUS_FAILED, current_attempt, error, attempted_at, retry_until_text,
                         row["id"], STATUS_PENDING),
                    )
                    if row["category"] == "otp":
                        self._mark_otp_delivery(conn, row["related_ref"], STATUS_FAILED)
                failed += 1
        return {
            "sent": sent, "failed": failed, "retried": retried,
            "attempted": attempted, "total": len(pending), "awaiting": awaiting,
            "linked": linked, "link_mismatch": link_mismatch,
            "link_mismatch_details": link_mismatch_details, "expired": expired_count,
        }

    def process_outbox(self, limit=20, item_ids=None, sync_updates=True):
        """Process due messages with thread- and process-wide duplicate-send protection."""
        if not self._send_lock.acquire(False):
            return {"sent": 0, "failed": 0, "retried": 0, "attempted": 0,
                    "total": 0, "awaiting": 0, "linked": 0, "link_mismatch": 0,
                    "link_mismatch_details": [], "expired": 0, "busy": True}
        process_lock = None
        try:
            # The desktop UI and headless worker can overlap during startup/shutdown.
            # A Python thread lock alone cannot stop two processes from selecting
            # and sending the same SQLite outbox row, so serialize queue drains too.
            if self.database_path not in (":memory:", "") and not self.database_path.startswith("file:"):
                process_lock = _acquire_process_file_lock(self.database_path + ".outbox.lock")
                if process_lock is None:
                    return {"sent": 0, "failed": 0, "retried": 0, "attempted": 0,
                            "total": 0, "awaiting": 0, "linked": 0, "link_mismatch": 0,
                            "link_mismatch_details": [], "expired": 0, "busy": True}
            return self._process_outbox(limit=limit, item_ids=item_ids, sync_updates=sync_updates)
        finally:
            _release_process_file_lock(process_lock)
            self._send_lock.release()

    # ----- رویدادهای خودکار -----
    def get_event_flags(self, events):
        with self._lock, self._connect() as conn:
            return {event: self._get(conn, "event_" + event, "0") == "1" for event in events}

    def set_event_flag(self, event, enabled):
        with self._lock, self._connect() as conn:
            self._set(conn, "event_" + event, "1" if enabled else "0")

    def is_sending_enabled(self):
        with self._lock, self._connect() as conn:
            return self._get(conn, "enabled", "0") == "1" and self._external_token_available()

    def claim_event(self, event, doc_id):
        """برای هر (رویداد، سند) فقط بار اول True برمی‌گرداند تا پیام تکراری ساخته نشود."""
        with self._lock, self._connect() as conn:
            cursor = conn.execute("INSERT OR IGNORE INTO messaging_event_log(event,doc_id,created_at) VALUES(?,?,?)",
                                  (str(event), str(doc_id), _stamp()))
            return cursor.rowcount == 1

    def has_claimed_event(self, event, doc_id):
        """Return whether an idempotency key was already claimed in this bot's store."""
        with self._lock, self._connect() as conn:
            return bool(conn.execute(
                "SELECT 1 FROM messaging_event_log WHERE event=? AND doc_id=? LIMIT 1",
                (str(event), str(doc_id)),
            ).fetchone())

    def send_test_message(self, recipient_id, actor=""):
        ids = self.enqueue([recipient_id], "پیام آزمایشی از نرم‌افزار رسم کاسبی", category="test", actor=actor)
        result = self.process_outbox(item_ids=ids)
        return ids, result
