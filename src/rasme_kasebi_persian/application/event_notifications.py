"""اتصال رویدادهای نرم‌افزار به صف پیام بله.

هر رویداد (تأیید محموله، فاکتور فروش، دریافت وجه و...) پس از ثبت موفق، یک پیام فارسی با جزئیات سند
برای شخص مربوط در صف می‌گذارد. اصول ایمنی:
- اگر پیام‌رسان یا آن رویداد در تنظیمات فعال نباشد هیچ اتفاقی نمی‌افتد.
- هر خطا در این لایه بلعیده می‌شود؛ ثبت سند اصلی هرگز به‌خاطر پیام خراب نمی‌شود.
- برای هر سند و رویداد فقط یک پیام ساخته می‌شود (حتی اگر عملیات تکرار شود).
- ارسال واقعی در رشتهٔ پس‌زمینه انجام می‌شود تا ثبت سند منتظر اینترنت نماند.
"""
import threading
import hashlib
import json
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from rasme_kasebi_persian.core.jalali import format_jalali

from rasme_shared_core.financial_setup import CURRENCY_TITLES, format_decimal_persian
from rasme_shared_core.persian_text import to_persian_digits, rtl_money_text

EVENTS = {
    "consignment_confirmed": ("تأیید محموله", "صاحب بار"),
    "consignment_return_confirmed": ("عودت محموله", "صاحب بار"),
    "sales_invoice_confirmed": ("تأیید فاکتور فروش", "خریدار"),
    "sales_return_created": ("ثبت برگشت از فروش", "خریدار"),
    "sample_dispatch_created": ("ارسال نمونه کالا", "مشتری دریافت‌کننده"),
    "purchase_invoice_confirmed": ("تأیید فاکتور خرید", "تأمین‌کننده"),
    "cash_receipt_posted": ("ثبت دریافت وجه", "پرداخت‌کننده"),
    "cash_payment_posted": ("ثبت پرداخت وجه", "دریافت‌کننده"),
    "cheque_issued_paid": ("پاس شدن چک پرداختی", "دریافت‌کنندهٔ چک"),
    "cheque_returned": ("برگشت چک", "صاحب چک"),
    "cheque_received_collected": ("وصول چک دریافتی", "پرداخت‌کنندهٔ چک"),
    "cheque_due_digest": ("خلاصهٔ روزانهٔ سررسید چک‌ها", "گیرندگان داخلی با شناسه"),
    "cheque_due_reminder": ("یادآوری سررسید چک دریافتی", "صادرکنندهٔ چک / صاحب حساب"),
}
DUE_DIGEST_DAYS = 3
MAX_LINES_IN_MESSAGE = 15


def _norm_status(value):
    return str(value or "").replace("\u200c", "").replace(" ", "")


# وضعیت‌های سند در نرم‌افزار فارسی است (مثل «تأییدشده»)؛ سندِ غیرنهایی یا لغوشده پیام نمی‌سازد.
NOT_FINAL_STATUSES = {_norm_status(item) for item in
                      ("پیش\u200cنویس", "لغوشده", "draft", "cancelled", "reversed", "ابطال\u200cشده")}


def is_final_document(doc):
    status = _norm_status((doc or {}).get("status"))
    return bool(status) and status not in NOT_FINAL_STATUSES


def _fa(value):
    return to_persian_digits(str(value if value is not None else ""))


def _number(value):
    """عدد اعشاری را بدون صفرهای بیهوده و با ارقام فارسی برمی‌گرداند."""
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return _fa(value)
    text = format(number.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return _fa(text).replace(".", "٫")


def _money(minor, currency_code):
    try:
        amount = format_decimal_persian(int(minor or 0))
    except (TypeError, ValueError):
        amount = _fa(minor)
    return rtl_money_text(amount, CURRENCY_TITLES.get(currency_code or "IRT", currency_code or "تومان"))


def _first(source, *keys):
    for key in keys:
        value = source.get(key)
        if value not in (None, ""):
            return value
    return ""


def _line_rows(lines, formatter):
    rows = [formatter(index, line) for index, line in enumerate(lines[:MAX_LINES_IN_MESSAGE], 1)]
    if len(lines) > MAX_LINES_IN_MESSAGE:
        rows.append("... و {} قلم دیگر".format(_fa(len(lines) - MAX_LINES_IN_MESSAGE)))
    return rows


def _header(title, name, document_no, jalali_date):
    parts = ["رسم کاسبی | {}".format(title)]
    if name:
        parts.append("مخاطب: {}".format(name))
    if document_no:
        parts.append("شماره: {}".format(document_no))
    if jalali_date:
        parts.append("تاریخ: {}".format(_fa(jalali_date)))
    return parts


def compose_consignment_message(doc):
    """Compose the exact consignment details the owner is asked to acknowledge."""
    lines = list(doc.get("lines") or ())
    parts = _header("تأیید محموله و مشخصات بار", doc.get("owner_name_snapshot"),
                    doc.get("document_no"), doc.get("jalali_date"))
    if doc.get("warehouse_name_snapshot"):
        parts.append("محل تحویل / انبار: {}".format(doc["warehouse_name_snapshot"]))

    gross_total = Decimal("0")
    tare_total = Decimal("0")
    net_total = Decimal("0")
    has_gross = False
    has_tare = False
    has_net = False

    def row(index, line):
        nonlocal gross_total, tare_total, net_total, has_gross, has_tare, has_net
        pieces = [_fa(index) + " -", str(_first(line, "product_name_snapshot")) or "کالا"]
        cargo_mark = _first(line, "cargo_mark", "cargo_mark_snapshot")
        if cargo_mark:
            pieces.append("علامت بار {}".format(cargo_mark))
        grade = str(line.get("grade") or "").strip()
        if grade:
            pieces.append("درجه / کیفیت {}".format(grade))
        quantity = _first(line, "delivered_quantity")
        delivery_unit = _first(line, "delivery_unit_name_snapshot")
        if quantity != "":
            pieces.append("مقدار تحویلی {} {}".format(_number(quantity), delivery_unit).strip())

        gross = line.get("gross_weight_kg")
        tare_per_unit = line.get("container_weight_kg")
        net = line.get("net_weight_kg")
        if gross not in (None, ""):
            try:
                gross_value = Decimal(str(gross))
                gross_total += gross_value
                has_gross = True
                pieces.append("وزن ناخالص {} کیلوگرم".format(_number(gross_value)))
            except (InvalidOperation, ValueError):
                pieces.append("وزن ناخالص {} کیلوگرم".format(_number(gross)))
        if tare_per_unit not in (None, ""):
            try:
                tare_value = Decimal(str(tare_per_unit))
                delivered_value = Decimal(str(quantity or "0"))
                line_tare = tare_value * delivered_value
                tare_total += line_tare
                has_tare = True
                pieces.append("وزن هر ظرف {} کیلوگرم".format(_number(tare_value)))
                pieces.append("جمع وزن ظرف‌ها {} کیلوگرم".format(_number(line_tare)))
            except (InvalidOperation, ValueError):
                pieces.append("وزن هر ظرف {} کیلوگرم".format(_number(tare_per_unit)))
        if net not in (None, ""):
            try:
                net_value = Decimal(str(net))
                net_total += net_value
                has_net = True
                pieces.append("وزن خالص {} کیلوگرم".format(_number(net_value)))
            except (InvalidOperation, ValueError):
                pieces.append("وزن خالص {} کیلوگرم".format(_number(net)))
        if line.get("notes"):
            pieces.append("توضیح ردیف {}".format(line["notes"]))
        return " | ".join(pieces)

    if lines:
        parts.append("مشخصات اقلام و وزن هر ردیف:")
        parts.extend(_line_rows(lines, row))
        totals = []
        if has_gross:
            totals.append("جمع وزن ناخالص {} کیلوگرم".format(_number(gross_total)))
        if has_tare:
            totals.append("جمع وزن ظرف‌ها {} کیلوگرم".format(_number(tare_total)))
        if has_net:
            totals.append("جمع وزن خالص {} کیلوگرم".format(_number(net_total)))
        if totals:
            parts.append("جمع محموله: " + " | ".join(totals))
    if doc.get("notes"):
        parts.append("توضیحات و شرایط ثبت‌شده محموله: {}".format(doc["notes"]))
    parts.append("لطفاً مقدار، وزن، درجه/کیفیت، علامت بار و توضیحات ثبت‌شده را بررسی کنید.")
    return "\n".join(parts)


def compose_consignment_return_message(doc):
    def row(index, line):
        quantity = _first(line, "returned_quantity", "return_quantity", "quantity", "delivered_quantity",
                          "returned_delivery_quantity")
        pieces = [_fa(index) + " -", str(_first(line, "product_name_snapshot")) or "کالا"]
        if _first(line, "cargo_mark_snapshot", "cargo_mark"):
            pieces.append("علامت {}".format(_first(line, "cargo_mark_snapshot", "cargo_mark")))
        if quantity != "":
            pieces.append("{} {}".format(_number(quantity), _first(line, "delivery_unit_name_snapshot")).strip())
        return pieces[0] + " " + " | ".join(pieces[1:])
    parts = _header("عودت محموله", doc.get("owner_name_snapshot"), doc.get("document_no"), doc.get("jalali_date"))
    if doc.get("consignment_document_no"):
        parts.append("محموله مبدأ: {}".format(doc["consignment_document_no"]))
    lines = list(doc.get("lines") or ())
    if lines:
        parts.append("اقلام عودت‌شده:")
        parts.extend(_line_rows(lines, row))
    return "\n".join(parts)


def _invoice_lines(lines, quantity_key, unit_key, currency="IRT"):
    def row(index, line):
        pieces = [_fa(index) + " -", str(line.get("product_name_snapshot") or "کالا")]
        if line.get(quantity_key) not in (None, ""):
            pieces.append("{} {}".format(_number(line[quantity_key]), line.get(unit_key) or "").strip())
        package_name = _first(line, "package_name_snapshot", "package_type_name_snapshot")
        if package_name:
            pieces.append("بسته‌بندی {}".format(package_name))
        package_content = _first(line, "package_content_quantity_snapshot")
        package_unit = _first(line, "package_content_unit_name_snapshot")
        if package_content:
            pieces.append("محتوای هر بسته {} {}".format(_number(package_content), package_unit).strip())
        weight_value = _first(line, "sale_weight_value_snapshot")
        weight_unit = _first(line, "sale_weight_unit_name_snapshot")
        if weight_value:
            pieces.append("وزن مبنای قیمت {} {}".format(_number(weight_value), weight_unit).strip())
        cargo_mark = _first(line, "cargo_mark", "cargo_mark_snapshot")
        if not cargo_mark:
            marks = []
            for allocation in line.get("allocations") or ():
                mark = str(allocation.get("cargo_mark_snapshot") or "").strip()
                if mark and mark not in marks:
                    marks.append(mark)
            cargo_mark = "، ".join(marks)
        if cargo_mark:
            pieces.append("علامت بار {}".format(cargo_mark))
        if line.get("unit_price_minor") not in (None, ""):
            pieces.append("فی {}".format(_money(line.get("unit_price_minor"), currency)))
        if line.get("gross_minor") not in (None, ""):
            pieces.append("مبلغ ردیف {}".format(_money(line.get("gross_minor"), currency)))
        if line.get("line_discount_minor"):
            pieces.append("تخفیف ردیف {}".format(_money(line.get("line_discount_minor"), currency)))
        if line.get("notes"):
            pieces.append("توضیح {}".format(line.get("notes")))
        return pieces[0] + " " + " | ".join(pieces[1:])
    return _line_rows(lines, row)


def _append_sales_amounts(parts, doc, currency, final_label):
    labels = (
        ("gross_minor", "مبلغ ناخالص کالاها"),
        ("line_discount_minor", "جمع تخفیف ردیف‌ها"),
        ("document_discount_minor", "تخفیف سند"),
        ("freight_minor", "هزینه حمل درج‌شده"),
        ("vat_amount_minor", "مالیات بر ارزش افزوده"),
    )
    for key, label in labels:
        value = doc.get(key)
        if value not in (None, "", 0, "0"):
            parts.append("{}: {}".format(label, _money(value, currency)))
    if doc.get("notes"):
        parts.append("شرایط و توضیحات سند: {}".format(doc["notes"]))
    parts.append("{}: {}".format(final_label, _money(doc.get("final_amount_minor"), currency)))


def compose_sales_invoice_message(doc):
    currency = doc.get("base_currency") or "IRT"
    parts = _header("تأیید فاکتور فروش", doc.get("customer_name_snapshot"),
                    _first(doc, "document_no", "document_no_snapshot"), doc.get("jalali_date"))
    lines = list(doc.get("lines") or ())
    if lines:
        parts.append("اقلام و مشخصات فاکتور:")
        parts.extend(_invoice_lines(lines, "sale_quantity", "sale_unit_name_snapshot", currency))
    _append_sales_amounts(parts, doc, currency, "مبلغ نهایی فاکتور")
    parts.append("لطفاً نام کالا، مقدار، علامت بار، بسته‌بندی، قیمت، تخفیف و شرایط درج‌شده را بررسی کنید.")
    return "\n".join(parts)

def compose_purchase_invoice_message(doc):
    currency = doc.get("base_currency") or "IRT"
    parts = _header("تأیید فاکتور خرید", doc.get("supplier_name_snapshot"),
                    _first(doc, "document_no", "document_no_snapshot"), doc.get("jalali_date"))
    lines = list(doc.get("lines") or ())
    if lines:
        parts.append("اقلام:")
        parts.extend(_invoice_lines(lines, "purchase_quantity", "purchase_unit_name_snapshot", currency))
    parts.append("مبلغ نهایی: {}".format(_money(doc.get("final_amount_minor"), currency)))
    return "\n".join(parts)


def compose_sales_delivery_message(doc):
    parts = _header("رسید تحویل کالا", doc.get("customer_name_snapshot"),
                    doc.get("document_no"), doc.get("jalali_date"))
    if doc.get("sales_document_no_snapshot"):
        parts.append("فاکتور فروش مبدأ: {}".format(_fa(doc["sales_document_no_snapshot"])))
    if doc.get("warehouse_name_snapshot"):
        parts.append("محل تحویل: {}".format(doc["warehouse_name_snapshot"]))
    if doc.get("receiver_name"):
        parts.append("تحویل‌گیرنده ثبت‌شده: {}".format(doc["receiver_name"]))
    rows = list(doc.get("lines") or ())
    if rows:
        parts.append("اقلام تحویل‌شده:")
        parts.extend(_line_rows(rows, lambda i, line: "{} | {} | {} {} | علامت بار {}".format(
            _fa(i), line.get("product_name_snapshot") or "کالا",
            _number(line.get("delivered_sale_quantity")), line.get("sale_unit_name_snapshot") or "",
            line.get("cargo_mark_snapshot") or "—")))
    if doc.get("notes"):
        parts.append("توضیحات: {}".format(doc["notes"]))
    return "\n".join(parts)


def compose_sales_proforma_message(doc):
    currency = doc.get("base_currency") or "IRT"
    parts = _header("پیش‌فاکتور فروش", doc.get("customer_name_snapshot"),
                    _first(doc, "document_no", "document_no_snapshot"), doc.get("jalali_date"))
    if doc.get("valid_until"):
        parts.append("اعتبار پیشنهاد تا: {}".format(_fa(doc.get("valid_until"))))
    lines = list(doc.get("lines") or ())
    if lines:
        parts.append("اقلام پیشنهادی و مشخصات:")
        parts.extend(_invoice_lines(lines, "sale_quantity", "sale_unit_name_snapshot", currency))
    _append_sales_amounts(parts, doc, currency, "مبلغ پیشنهادی نهایی")
    parts.append("این پذیرش مربوط به پیشنهاد و شرایط همین نسخه از پیش‌فاکتور است و به‌تنهایی رسید تحویل یا سند فروش قطعی محسوب نمی‌شود.")
    return "\n".join(parts)

def _approval_snapshot(document_type, doc):
    """Canonical, content-only snapshot; volatile audit fields are excluded."""
    common = ("id", "document_no", "jalali_date", "gregorian_date")
    fields = {
        "consignment": common + ("owner_party_id", "owner_name_snapshot", "warehouse_id", "warehouse_name_snapshot",
                                  "lines", "transport_costs", "notes", "gross_weight", "net_weight"),
        "sales_invoice": common + ("customer_party_id", "customer_name_snapshot", "warehouse_id",
                                    "warehouse_name_snapshot", "base_currency", "gross_minor", "line_discount_minor",
                                    "document_discount_minor", "vat_amount_minor", "final_amount_minor", "lines",
                                    "transport_costs", "notes"),
        "sales_delivery": common + ("customer_party_id", "customer_name_snapshot", "sales_invoice_id",
                                     "sales_document_no_snapshot", "warehouse_name_snapshot", "receiver_name", "notes", "lines"),
        "sales_proforma": common + ("customer_party_id", "customer_name_snapshot", "warehouse_name_snapshot",
                                    "base_currency", "gross_minor", "line_discount_minor", "document_discount_minor",
                                    "vat_amount_minor", "final_amount_minor", "valid_until", "lines", "transport_costs", "notes"),
    }
    selected = fields.get(str(document_type), common)
    snapshot = {key: doc.get(key) for key in selected if key in doc}
    # JSON serialization normalizes Decimal/date-like scalar values deterministically.
    raw = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return snapshot, hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _approval_prompt(body, subject):
    return ("\n\nلطفاً اطلاعات سند بالا را با نسخه دریافتی خود تطبیق دهید. "
            "با انتخاب «تأیید می‌کنم»، پذیرش همین اقلام و مشخصات در همین نسخه ثبت می‌شود. "
            "اگه با اطلاعات ثبت‌شده مغایرتی هست، گزینهٔ «ثبت مغایرت» رو انتخاب کن و توضیحت رو بفرست.\n"
            "موضوع تأیید: {}".format(subject) + "\n\n" + body)


def compose_sales_return_message(doc):
    currency = doc.get("base_currency") or "IRT"
    parts = _header("ثبت برگشت از فروش", "", _first(doc, "document_no", "return_no", "document_no_snapshot"),
                    doc.get("jalali_date"))
    lines = list(doc.get("lines") or ())
    if lines:
        parts.append("اقلام برگشتی:")
        parts.extend(_line_rows(lines, lambda i, line: "{} - {} | {}".format(
            _fa(i), line.get("product_name_snapshot") or "کالا",
            _number(line.get("returned_quantity", line.get("returned_sale_quantity", ""))))))
    if doc.get("customer_credit_minor"):
        parts.append("اعتبار ثبت‌شده برای شما: {}".format(_money(doc["customer_credit_minor"], currency)))
    return "\n".join(parts)


def _cheque_lines(doc):
    parts = []
    if doc.get("cheque_number"):
        parts.append("شمارهٔ چک: {}".format(doc["cheque_number"]))
    if doc.get("bank_name"):
        parts.append("بانک: {}".format(doc["bank_name"]))
    parts.append("مبلغ: {}".format(_money(doc.get("amount_minor"), doc.get("currency_code"))))
    if doc.get("due_date"):
        parts.append("سررسید: {}".format(_fa(format_jalali(date.fromisoformat(str(doc["due_date"])[:10])))))
    return parts


def compose_cheque_message(doc, title, extra=""):
    parts = _header(title, doc.get("party_name_snapshot"), "", format_jalali(date.today()))
    parts.extend(_cheque_lines(doc))
    if extra:
        parts.append(extra)
    return "\n".join(parts)


def compose_cheque_due_reminder(doc, days_remaining, party_name=None, is_test=False):
    """Build a private reminder for the issuer of an incoming cheque.

    This is deliberately separate from the internal daily cheque digest. It is
    addressed only to the exact party who issued the cheque received by the
    business, and it asks them to fund the account before the due date.
    """
    doc = dict(doc or {})
    try:
        days = max(0, int(days_remaining))
    except (TypeError, ValueError):
        raise ValueError("تعداد روزهای مانده تا سررسید معتبر نیست.")
    name = str(party_name or doc.get("party_name_snapshot") or "دوست عزیز").strip()
    cheque_number = str(doc.get("cheque_number") or "—").strip()
    bank_name = str(doc.get("bank_name") or "—").strip()
    try:
        due = date.fromisoformat(str(doc.get("due_date") or "")[:10])
        due_text = _fa(format_jalali(due))
    except (TypeError, ValueError):
        due_text = _fa(doc.get("due_date") or "—")
    days_text = "امروز" if days == 0 else "{} روز دیگر".format(_fa(days))
    parts = [
        "رسم کاسبی | یادآوری موعد چک",
        "سلام {} عزیز،".format(name),
        "یادآوری می‌کنیم چک شمارهٔ {} به مبلغ {} از بانک {}، با تاریخ سررسید {}، {} سررسید می‌شود.".format(
            _fa(cheque_number), _money(doc.get("amount_minor"), doc.get("currency_code")),
            bank_name, due_text, days_text,
        ),
        "لطفاً برای جلوگیری از برگشت چک، موجودی حساب مربوط به این چک را پیش از موعد تأمین کنید.",
    ]
    if is_test:
        parts.extend(("", "این پیام آزمایشی است و به چک واقعی یا عملیات مالی متصل نیست."))
    else:
        parts.append("این یادآوری به‌صورت خودکار و فقط برای اطلاع‌رسانی سررسید ارسال شده است.")
    return "\n".join(parts)


class ChequeDueReminderService(object):
    """Queue 5/3/1-day reminders for received cheques from the notification bot.

    The scan is designed for the headless background worker. It uses local
    system time, starts sending at 08:00, skips settled/cancelled cheques, and
    delegates atomic idempotency plus exact party/chat verification to the
    notification bot's messaging store.
    """

    REMINDER_OFFSETS = (5, 3, 1)
    SEND_AFTER_HOUR = 8
    OPEN_RECEIVED_STATUSES = ("received", "in_clearing", "transferred")

    def __init__(self, messaging_service, party_service, cheque_service):
        self.messaging = messaging_service
        self.party_service = party_service
        self.cheque_service = cheque_service

    def process_due(self, now=None):
        result = {"scanned": 0, "queued": 0, "already_queued": 0,
                  "not_linked": 0, "skipped": 0, "errors": 0, "status": "idle"}
        try:
            if self.cheque_service is None or self.party_service is None:
                result["status"] = "unavailable"
                return result
            if not self.messaging.is_sending_enabled():
                result["status"] = "sender_disabled"
                return result
            flags = self.messaging.get_event_flags(["cheque_due_reminder"])
            if not flags.get("cheque_due_reminder", False):
                result["status"] = "event_disabled"
                return result
            local_now = now or datetime.now().astimezone()
            if not isinstance(local_now, datetime):
                raise TypeError("زمان اجرای یادآوری معتبر نیست.")
            if local_now.tzinfo is None:
                local_now = local_now.astimezone()
            else:
                local_now = local_now.astimezone()
            if local_now.hour < self.SEND_AFTER_HOUR:
                result["status"] = "before_send_time"
                return result

            today = local_now.date()
            for days_remaining in self.REMINDER_OFFSETS:
                due_date = today + timedelta(days=days_remaining)
                rows = self.cheque_service.list_cheques(
                    direction="received", due_from=due_date.isoformat(), due_to=due_date.isoformat(),
                    statuses=self.OPEN_RECEIVED_STATUSES,
                )
                for cheque in rows:
                    result["scanned"] += 1
                    # Explicit guards protect this path even if a future query
                    # implementation changes its filtering semantics.
                    if (cheque.get("direction") != "received"
                            or cheque.get("status") not in self.OPEN_RECEIVED_STATUSES
                            or str(cheque.get("due_date") or "")[:10] != due_date.isoformat()):
                        result["skipped"] += 1
                        continue
                    party_id = str(cheque.get("party_id") or "").strip()
                    if not party_id:
                        result["skipped"] += 1
                        continue
                    try:
                        party = self.party_service.get_party(party_id) or {}
                    except Exception:
                        party = {}
                        result["errors"] += 1
                    mobile = str(party.get("mobile") or "").strip()
                    if not mobile:
                        result["not_linked"] += 1
                        continue
                    payload = {
                        "id": party_id,
                        "mobile": mobile,
                        "display_name": party.get("display_name") or cheque.get("party_name_snapshot") or "طرف حساب",
                    }
                    event_key = "cheque:{}:due:{}:days:{}".format(
                        str(cheque.get("id") or ""), due_date.isoformat(), days_remaining,
                    )
                    try:
                        queued = self.messaging.enqueue_for_linked_party_once(
                            payload, event_key,
                            compose_cheque_due_reminder(cheque, days_remaining, payload["display_name"]),
                            category="cheque_due_reminder", actor="سیستم",
                        )
                    except Exception:
                        result["skipped"] += 1
                        result["errors"] += 1
                        continue
                    state = str(queued.get("status") or "")
                    if state == "queued":
                        result["queued"] += 1
                    elif state in ("already_queued", "already_seen"):
                        result["already_queued"] += 1
                    elif state == "not_linked":
                        result["not_linked"] += 1
                    else:
                        result["skipped"] += 1
            result["status"] = "processed"
            return result
        except Exception as exc:
            # Optional messaging must never affect cheque/accounting operations.
            # Return only the exception class; private cheque/party details are
            # intentionally excluded from worker diagnostics.
            result["status"] = "error"
            result["error_kind"] = type(exc).__name__
            result["errors"] += 1
            return result


def compose_cheque_digest(overdue, due_rows, today):
    """متن خلاصهٔ روزانه برای مدیر: چک‌های سررسیدگذشته و چک‌های سررسید تا چند روز آینده."""
    def row_text(index, row):
        days = (date.fromisoformat(row["due_date"]) - today).days
        when = "{} روز گذشته".format(_fa(-days)) if days < 0 else ("امروز" if days == 0 else "{} روز دیگر".format(_fa(days)))
        return "{} - {} | {} | {} | {} | {}".format(
            _fa(index), row.get("party_name_snapshot") or "-", row.get("bank_name") or "-",
            row.get("cheque_number") or "-", _money(row.get("amount_minor"), row.get("currency_code")), when)
    parts = ["رسم کاسبی | خلاصهٔ سررسید چک‌ها", "تاریخ: {}".format(_fa(format_jalali(today)))]
    sections = (
        ("چک‌های پرداختی", [r for r in due_rows if r["direction"] == "issued"]),
        ("چک‌های دریافتی", [r for r in due_rows if r["direction"] == "received"]),
        ("سررسید گذشته و هنوز تعیین‌تکلیف‌نشده", list(overdue)),
    )
    for title, rows in sections:
        if rows:
            parts.append("{} ({}):".format(title, _fa(len(rows))))
            parts.extend(_line_rows(rows, row_text))
    return "\n".join(parts)


def compose_cash_message(doc):
    receipt = doc.get("transaction_type") == "receipt"
    title = "ثبت دریافت وجه" if receipt else "ثبت پرداخت وجه"
    parts = _header(title, doc.get("party_name_snapshot"), doc.get("transaction_no"), doc.get("jalali_date"))
    parts.append("مبلغ: {}".format(_money(doc.get("amount_minor"), doc.get("currency_code"))))
    if doc.get("description"):
        parts.append("شرح: {}".format(doc["description"]))
    return "\n".join(parts)


def compose_sample_dispatch_message(doc):
    """Compose a strictly non-financial notice for a completed sample dispatch."""
    doc = dict(doc or {})
    customer_name = doc.get("customer_name_snapshot") or doc.get("customer_name") or "مشتری"
    parts = _header("ارسال نمونه کالا", customer_name, doc.get("document_no"), doc.get("jalali_date"))
    if doc.get("warehouse_name_snapshot"):
        parts.append("انبار: {}".format(doc["warehouse_name_snapshot"]))
    created_at = str(doc.get("created_at") or "").strip()
    if created_at:
        try:
            normalized = created_at[:-1] + "+00:00" if created_at.endswith("Z") else created_at
            local_time = datetime.fromisoformat(normalized).astimezone().strftime("%H:%M:%S")
            parts.append("زمان ثبت: {}".format(_fa(local_time)))
        except Exception:
            pass
    if doc.get("created_by_name_snapshot"):
        parts.append("کاربر ثبت‌کننده: {}".format(doc["created_by_name_snapshot"]))
    lines = list(doc.get("lines") or ())
    if lines:
        parts.append("اقلام نمونه:")
        def row(index, line):
            pieces = ["{} -".format(_fa(index)), str(_first(line, "product_name_snapshot", "product_name") or "کالا")]
            quantity = _first(line, "base_quantity", "quantity")
            unit = _first(line, "base_unit_name_snapshot", "unit_name", "base_unit_name")
            if quantity != "":
                pieces.append("وزن نمونه {} {}".format(_number(quantity), unit).strip())
            consignment = _first(line, "consignment_no_snapshot", "consignment_no")
            source_doc = _first(line, "source_document_no_snapshot", "source_document_no")
            source = consignment or source_doc
            if source:
                pieces.append("منبع {}".format(source))
            source_type = str(line.get("source_type_snapshot") or "")
            if source_type == "خرید":
                pieces.append("نوع منبع موجودی خریداری‌شده فروشگاه")
            elif source_type == "امانی":
                pieces.append("نوع منبع موجودی امانی")
            warehouse_name = str(line.get("warehouse_name_snapshot") or "").strip()
            if warehouse_name:
                pieces.append("انبار مبدأ {}".format(warehouse_name))
            mark = _first(line, "cargo_mark_snapshot", "cargo_mark")
            if mark:
                pieces.append("علامت بار {}".format(mark))
            return " | ".join(pieces)
        parts.extend(_line_rows(lines, row))
    if doc.get("notes"):
        parts.append("توضیحات: {}".format(doc["notes"]))
    parts.append("این رویداد فقط اطلاع‌رسانی کالای نمونه است و هیچ اثر مالی ایجاد نمی‌کند.")
    return "\n".join(parts)


class EventNotifier(object):
    def __init__(self, messaging_service, party_service, flush_async=True, is_enabled=None,
                 customer_report_service=None):
        self.messaging = messaging_service
        self.party_service = party_service
        self.flush_async = flush_async
        self.is_enabled = is_enabled or (lambda: True)
        self.customer_report_service = customer_report_service
        self._approval_poll_stop = threading.Event()
        self._approval_poll_thread = None

    def start_approval_polling(self, interval_seconds=20):
        """Poll Bale for approval replies and consented customer-report requests."""
        if self._approval_poll_thread and self._approval_poll_thread.is_alive():
            return False
        self._approval_poll_stop.clear()

        def loop():
            while not self._approval_poll_stop.wait(max(8, int(interval_seconds))):
                try:
                    if self._feature_enabled() and self.messaging.is_sending_enabled():
                        reports_pending = False
                        if self.customer_report_service is not None:
                            reports_pending = bool(self.customer_report_service.should_poll())
                        if self.messaging.has_pending_approvals() or reports_pending:
                            self.messaging.sync_updates()
                        if self.customer_report_service is not None and reports_pending:
                            self.customer_report_service.process_due_schedules()
                except Exception:
                    # No network or bot error may affect core accounting operations.
                    pass

        self._approval_poll_thread = threading.Thread(target=loop, name="RasmeBaleApprovalPoll", daemon=True)
        self._approval_poll_thread.start()
        return True

    def stop_approval_polling(self):
        self._approval_poll_stop.set()
        return True

    def _feature_enabled(self):
        try:
            return bool(self.is_enabled())
        except Exception:
            return False

    # ----- نصب روی سرویس‌های اصلی -----
    @staticmethod
    def _wrap(service, method_name, handler, with_arguments=False):
        original = getattr(service, method_name, None)
        if not callable(original):
            return False  # این نسخهٔ سرویس چنین متدی ندارد؛ فقط همان اعلان غیرفعال می‌ماند.

        def wrapper(*args, **kwargs):
            result = original(*args, **kwargs)
            try:
                handler(result, args, kwargs) if with_arguments else handler(result)
            except Exception:  # پیام اختیاری است و نباید ثبت سند را خراب کند.
                pass
            return result
        wrapper.__name__ = method_name
        wrapper.__doc__ = getattr(original, "__doc__", None)
        setattr(service, method_name, wrapper)
        return True

    def install(self, consignment_service, sales_service, purchase_service, accounting_service,
                cheque_service=None, sample_dispatch_service=None):
        self._wrap(consignment_service, "confirm", self.on_consignment_confirmed)
        if sample_dispatch_service is not None:
            self._wrap(sample_dispatch_service, "create_dispatch", self.on_sample_dispatch)
        self._wrap(consignment_service, "confirm_return", self.on_consignment_return)
        self._wrap(consignment_service, "create_return", self.on_consignment_return)
        self._wrap(sales_service, "confirm_invoice", self.on_sales_invoice)
        self._wrap(sales_service, "create_delivery_note", self.on_sales_delivery_note)
        self._wrap(sales_service, "issue_proforma", self.on_sales_proforma_issued)
        self._wrap(sales_service, "convert_proforma", self.on_sales_proforma_converted, with_arguments=True)
        self._wrap(sales_service, "create_return", self.on_sales_return)
        self._wrap(purchase_service, "confirm_invoice", self.on_purchase_invoice)
        self._wrap(accounting_service, "record_cash_transaction", self.on_cash_transaction)
        if cheque_service is not None:
            # نام متد پاس‌شدن چک پرداختی در نسخه‌های مختلف سرویس چک فرق دارد.
            for pass_method in ("record_issued_pass", "record_issued_payment"):
                if self._wrap(cheque_service, pass_method, self.on_cheque_issued_paid):
                    break
            self._wrap(cheque_service, "record_return", self.on_cheque_returned, with_arguments=True)
            self._wrap(cheque_service, "confirm_bank_collection", self.on_cheque_received_collected)
            self._wrap(cheque_service, "record_cash_collection", self.on_cheque_received_collected)

    # ----- رویدادها -----
    def on_consignment_confirmed(self, doc):
        if not is_final_document(doc):
            return
        if self._request_digital_ack("consignment_owner", "consignment", doc,
                                    doc.get("owner_party_id"), compose_consignment_message,
                                    "تأیید مشخصات محموله توسط صاحب بار"):
            return
        self._notify("consignment_confirmed", doc, doc.get("owner_party_id"), compose_consignment_message)

    def on_consignment_return(self, doc):
        if is_final_document(doc):
            self._notify("consignment_return_confirmed", doc, doc.get("owner_party_id"),
                         compose_consignment_return_message)

    def on_sales_invoice(self, doc):
        if not is_final_document(doc):
            return
        if self._request_digital_ack("sales_invoice_customer", "sales_invoice", doc,
                                    doc.get("customer_party_id"), compose_sales_invoice_message,
                                    "تأیید اقلام و شرایط فاکتور فروش"):
            return
        self._notify("sales_invoice_confirmed", doc, doc.get("customer_party_id"), compose_sales_invoice_message)

    def on_sales_delivery_note(self, doc):
        if not doc or doc.get("status") != "قطعی":
            return
        if self._request_digital_ack("sales_delivery_customer", "sales_delivery", doc,
                                    doc.get("customer_party_id"), compose_sales_delivery_message,
                                    "تأیید دریافت اقلام و مقدار تحویل‌شده"):
            return
        self._notify("sales_delivery_note_created", doc, doc.get("customer_party_id"), compose_sales_delivery_message)

    def on_sales_proforma_issued(self, doc):
        if not doc or doc.get("status") != "صادرشده":
            return
        if self._request_digital_ack("sales_proforma_customer", "sales_proforma", doc,
                                    doc.get("customer_party_id"), compose_sales_proforma_message,
                                    "پذیرش اقلام، قیمت و شرایط پیش‌فاکتور"):
            return
        self._notify("sales_proforma_issued", doc, doc.get("customer_party_id"), compose_sales_proforma_message)

    def on_sales_proforma_converted(self, invoice, args=(), kwargs=None):
        """Send the post-conversion status only for the latest accepted proforma version.

        Conversion creates a sales-invoice draft in this application. The customer message
        therefore confirms order registration in the system while explicitly stating that
        financial/inventory effects await final invoice confirmation.
        """
        if not self._feature_enabled() or not invoice or not args:
            return False
        proforma_id = str(args[0] or "").strip()
        if not proforma_id or not self.messaging.is_sending_enabled():
            return False

        def deliver():
            try:
                if self._feature_enabled():
                    self.messaging.notify_approved_proforma_converted(proforma_id, invoice)
            except Exception:
                # The conversion has already succeeded; optional messaging cannot roll it back.
                pass

        if self.flush_async:
            threading.Thread(target=deliver, name="RasmeBaleProformaConverted", daemon=True).start()
        else:
            deliver()
        return True

    def _request_digital_ack(self, setting_key, document_type, doc, party_id, composer, subject):
        """Create a version-bound acknowledgement request; return True when enabled."""
        if not self._feature_enabled() or not party_id or not doc.get("id"):
            return False
        try:
            settings = self.messaging.get_approval_settings()
            if not settings.get("enabled") or not settings.get(setting_key):
                return False
            if not self.messaging.is_sending_enabled():
                return False
            party = self.party_service.get_party(party_id) or {}
            snapshot, digest = _approval_snapshot(document_type, doc)
            message = _approval_prompt(composer(doc), subject)
            self.messaging.send_approval_request(
                {"id": party_id, "display_name": party.get("display_name") or doc.get("party_name_snapshot")
                 or doc.get("customer_name_snapshot") or "طرف حساب", "mobile": party.get("mobile") or ""},
                document_type=document_type, document_id=doc.get("id"), document_no=doc.get("document_no") or "",
                document_hash=digest, document_snapshot=snapshot, request_text=message, actor="سیستم",
            )
            return True
        except Exception:
            # Keep document creation atomic and independent from optional Bale service.
            return False

    def on_sample_dispatch(self, doc):
        # Do not notify the recipient until every requested stock movement has
        # reached the immutable inventory ledger. A pending/failed outbox entry
        # remains an internal follow-up and must not be presented as dispatched.
        if not doc or doc.get("inventory_sync_status") != "ثبت‌شده":
            return
        self._notify("sample_dispatch_created", doc, doc.get("customer_party_id"),
                     compose_sample_dispatch_message)

    def on_sales_return(self, doc):
        if is_final_document(doc):
            self._notify("sales_return_created", doc, doc.get("customer_party_id"), compose_sales_return_message)

    def on_purchase_invoice(self, doc):
        if is_final_document(doc):
            self._notify("purchase_invoice_confirmed", doc, doc.get("supplier_party_id"),
                         compose_purchase_invoice_message)

    def on_cash_transaction(self, doc):
        if not is_final_document(doc):
            return
        kind = doc.get("transaction_type")
        if kind not in ("receipt", "payment"):
            return
        event = "cash_receipt_posted" if kind == "receipt" else "cash_payment_posted"
        self._notify(event, doc, doc.get("party_id"), compose_cash_message)

    def on_cheque_issued_paid(self, doc):
        if doc and doc.get("status") == "paid":
            self._notify_cheque("cheque_issued_paid", doc, "پاس شدن چک پرداختی",
                                "این چک در بانک پاس و تسویه شد.")

    def on_cheque_returned(self, doc, args=(), kwargs=None):
        if doc and doc.get("status") == "returned":
            reason = (kwargs or {}).get("reason") or (args[3] if len(args) > 3 else "")
            self._notify_cheque("cheque_returned", doc, "برگشت چک",
                                "علت برگشت: {}".format(reason) if reason else "")

    def on_cheque_received_collected(self, doc):
        if doc and doc.get("status") in ("collected", "collected_cash"):
            self._notify_cheque("cheque_received_collected", doc, "وصول چک", "چک شما وصول شد.")

    def _notify_cheque(self, event, doc, title, extra):
        key = "{}:{}".format(doc.get("id"), doc.get("updated_at") if event == "cheque_returned" else "once")
        self._notify(event, dict(doc, id=key), doc.get("party_id"),
                     lambda _doc: compose_cheque_message(doc, title, extra), real_id=doc.get("id"))

    def run_due_digest(self, cheque_service, today=None):
        """روزی یک‌بار خلاصهٔ چک‌های سررسید را برای گیرندگان داخلی (با شناسه) در صف می‌گذارد."""
        today = today or date.today()
        try:
            if (not self._feature_enabled() or cheque_service is None or not self.messaging.is_sending_enabled()
                    or not self.messaging.get_event_flags(["cheque_due_digest"])["cheque_due_digest"]):
                return False
            recipients = [item["id"] for item in self.messaging.list_recipients(active_only=True)]
            if not recipients or not self.messaging.claim_event("cheque_due_digest", today.isoformat()):
                return False
            due_rows = cheque_service.list_due(as_of=today.isoformat(),
                                               through=(today + timedelta(days=DUE_DIGEST_DAYS)).isoformat())
            overdue = [row for row in cheque_service.list_cheques(due_to=(today - timedelta(days=1)).isoformat())
                       if row["status"] in ("received", "in_clearing", "issued")]
            if not due_rows and not overdue:
                return False
            self.messaging.enqueue(recipients, compose_cheque_digest(overdue, due_rows, today),
                                   category="cheque_due_digest", actor="سیستم")
            self.flush()
            return True
        except Exception:
            # Failures must stay visible in the diagnostics log; a silent
            # return here would hide a missed cheque reminder from the user.
            try:
                import sys
                from rasme_shared_core.diagnostics import log_exception
                log_exception("notifications", "cheque_due_digest", *sys.exc_info())
            except Exception:
                pass
            return False

    # ----- هسته -----
    def _notify(self, event, doc, party_id, composer, real_id=None):
        if not self._feature_enabled() or not party_id or not doc.get("id"):
            return
        if not self.messaging.is_sending_enabled() or not self.messaging.get_event_flags([event])[event]:
            return
        if not self.messaging.claim_event(event, doc["id"]):
            return
        party = self.party_service.get_party(party_id) or {}
        target = {"id": party_id, "display_name": party.get("display_name") or doc.get("party_name_snapshot") or "",
                  "mobile": party.get("mobile") or ""}
        self.messaging.enqueue_for_parties([target], composer(doc), category=event, actor="سیستم")
        self.flush()

    def flush(self):
        """ارسال صف در پس‌زمینه؛ خطای ارسال فقط در گزارش ارسال‌ها دیده می‌شود."""
        if not self._feature_enabled():
            return False
        def work():
            try:
                if self._feature_enabled():
                    self.messaging.process_outbox()
            except Exception:
                pass
        if self.flush_async:
            threading.Thread(target=work, daemon=True).start()
        else:
            work()
