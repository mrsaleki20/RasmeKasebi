# -*- coding: utf-8 -*-
"""Private, idempotent Bale notifications for broker commission events.

Messages go only to a currently verified private chat bound to the exact broker
party record. Owner-facing reports and customer-club point calculations are not used by this service.
The two independent bot runtimes each use their own outbox and settings file.
"""
import json
import os
import tempfile
from datetime import datetime, timezone

from rasme_shared_core.persian_text import to_persian_digits

EVENTS = {
    "commission_created": {"label": "ایجاد پورسانت برای واسطه", "default": True,
                            "category": "broker_commission_created"},
    "commission_adjusted": {"label": "اصلاح یا برگشت پورسانت واسطه", "default": True,
                             "category": "broker_commission_adjusted"},
    "payment_posted": {"label": "ثبت پرداخت پورسانت واسطه", "default": True,
                        "category": "broker_commission_payment"},
    "statement_issued": {"label": "صدور صورت‌حساب واسطه", "default": True,
                          "category": "broker_commission_statement"},
}


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _fa_int(value):
    try:
        return to_persian_digits("{:,}".format(int(value or 0)).replace(",", "٬"))
    except (TypeError, ValueError, OverflowError):
        return "۰"


def _money(amount_minor, currency):
    units = {"IRT": "تومان", "IRR": "ریال"}
    return "{} {}".format(_fa_int(amount_minor), units.get(str(currency or "IRT"), str(currency or "IRT")))


class BrokerBaleNotificationSettingsStore(object):
    """Atomic settings file with no secrets and backward-compatible defaults."""

    def __init__(self, data_directory):
        base = os.path.abspath(str(data_directory or "")) if data_directory else ""
        self.path = os.path.join(base, "ui_preferences", "broker_bale_notifications.json") if base else ""

    @staticmethod
    def defaults():
        return {"version": 1, "events": {key: bool(item["default"]) for key, item in EVENTS.items()}}

    def load(self):
        defaults = self.defaults()
        if not self.path or not os.path.isfile(self.path):
            return defaults
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                value = json.load(handle)
        except (OSError, ValueError) as exc:
            raise ValueError("تنظیمات اطلاع‌رسانی واسطه در بله خوانده نشد؛ فایل جایگزین نشد.") from exc
        if not isinstance(value, dict) or int(value.get("version", 0) or 0) != 1:
            raise ValueError("ساختار تنظیمات اطلاع‌رسانی واسطه معتبر نیست؛ فایل تغییر نکرد.")
        raw = value.get("events", {})
        if not isinstance(raw, dict):
            raise ValueError("تنظیم رویدادهای اطلاع‌رسانی معتبر نیست؛ فایل تغییر نکرد.")
        for key in EVENTS:
            defaults["events"][key] = bool(raw.get(key, defaults["events"][key]))
        return defaults

    def save(self, payload):
        if not self.path:
            raise ValueError("مسیر تنظیمات محلی برای ذخیره در دسترس نیست.")
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        events = dict((payload or {}).get("events", {}) or {})
        normalized = {"version": 1, "events": {key: bool(events.get(key, EVENTS[key]["default"])) for key in EVENTS}}
        fd, temp_path = tempfile.mkstemp(prefix=".broker-bale-", suffix=".tmp", dir=os.path.dirname(self.path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(normalized, handle, ensure_ascii=False, sort_keys=True, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
        finally:
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except OSError:
                pass
        return normalized


class CustomerClubBrokerNotificationService(object):
    """Dispatch the dedicated sales-side broker event queue into the club-bot outbox."""

    outbox_table = "sales_broker_bale_notification_outbox"
    settings_store_class = BrokerBaleNotificationSettingsStore

    def __init__(self, data_directory, sales_service, party_service, messaging_core):
        self.data_directory = os.path.abspath(str(data_directory or "")) if data_directory else ""
        self.sales_service = sales_service
        self.party_service = party_service
        self.messaging = messaging_core
        self.settings_store = self.settings_store_class(self.data_directory)

    @staticmethod
    def _render(row, payload):
        event_type = str(row.get("event_type") or "")
        invoice_no = str(row.get("invoice_no_snapshot") or payload.get("invoice_no") or "—")
        amount = _money(row.get("amount_minor", 0), row.get("currency_code") or "IRT")
        date_text = to_persian_digits(str(row.get("jalali_date") or "—"))
        head = "سلام {} عزیز؛\nاطلاع‌رسانی محرمانهٔ پورسانت واسطه‌گر از رسم کاسبی".format(
            str(row.get("party_name_snapshot") or "واسطه‌گر"))
        if event_type == "commission_created":
            rate = to_persian_digits(str(payload.get("rate_percent") or "۰")) + "٪"
            basis = _money(payload.get("basis_minor", 0), row.get("currency_code") or "IRT")
            body = ("پورسانت معامله ثبت شد.\nشماره فاکتور: {}\nمبنای محاسبه: {}\nنرخ پورسانت: {}\n"
                    "پورسانت ایجادشده: {}\nتاریخ: {}".format(invoice_no, basis, rate, amount, date_text))
        elif event_type == "commission_adjusted":
            kind = str(payload.get("adjustment_type") or "اصلاح")
            sign_text = "کاهش/برگشت پورسانت" if int(row.get("amount_minor") or 0) < 0 else "اصلاح پورسانت"
            body = ("پورسانت معامله اصلاح یا برگشت شد.\nشماره فاکتور: {}\nنوع رویداد: {}\n{}: {}\n"
                    "تاریخ: {}".format(invoice_no, kind, sign_text, amount, date_text))
        elif event_type == "payment_posted":
            reference = str(payload.get("reference_no") or payload.get("transaction_no") or "—")
            body = ("پرداخت پورسانت با موفقیت در دفتر مالی ثبت شد.\nمبلغ پرداخت: {}\nشماره پیگیری: {}\n"
                    "تاریخ: {}".format(amount, to_persian_digits(reference), date_text))
        else:
            body = ("صورت‌حساب داخلی پورسانت شما تهیه شد.\nمبلغ مانده در زمان صدور: {}\nتاریخ: {}\n"
                    "این پیام فقط اطلاع‌رسانی است؛ فایل صورت‌حساب باید جداگانه توسط بنگاه در اختیارت قرار بگیرد."
                    .format(amount, date_text))
        return (head + "\n\n" + body + "\n\nاین پیام فقط برای پروندهٔ واسطهٔ متصل به همین حساب ارسال شده است؛ "
                "برای جزئیات بیشتر با بنگاه تماس بگیر.")[:3500]

    def process_pending(self, limit=50):
        """Queue enabled events into the separate Bale outbox; never sends to owners."""
        settings = self.settings_store.load()
        events = settings.get("events", {})
        if not self.sales_service or not self.party_service or not self.messaging:
            return {"queued": 0, "pending": 0, "skipped": 0, "errors": 0}
        rows = self.sales_service.database.connection.execute(
            "SELECT * FROM {} WHERE status IN ('در انتظار ارسال','خطا') ORDER BY created_at,id LIMIT ?".format(self.outbox_table),
            (max(1, min(500, int(limit or 50))),)
        ).fetchall()
        queued = skipped = errors = 0
        for raw in rows:
            row = dict(raw)
            event_type = str(row.get("event_type") or "")
            if not events.get(event_type, False):
                with self.sales_service.database.transaction() as conn:
                    conn.execute("UPDATE {} SET status='خاموش شده',last_error='',updated_at=? WHERE id=? AND status IN ('در انتظار ارسال','خطا')".format(self.outbox_table),
                                 (_now(), row["id"]))
                skipped += 1
                continue
            try:
                if not self.messaging.is_sending_enabled():
                    # Bot token / entitlement is not currently active. Keep the durable row pending.
                    continue
                party = self.party_service.get_party(str(row.get("party_id") or ""))
                if (not party or not party.get("is_active")
                        or "broker" not in tuple(party.get("roles") or ())):
                    with self.sales_service.database.transaction() as conn:
                        conn.execute("UPDATE {} SET status='نیازمند بررسی',last_error=?,updated_at=? WHERE id=?".format(self.outbox_table),
                                     ("پروندهٔ واسطه غیرفعال است یا نقش واسطه‌گر ندارد.", _now(), row["id"]))
                    skipped += 1
                    continue
                payload = json.loads(row.get("payload_json") or "{}")
                text = self._render(row, payload)
                result = self.messaging.enqueue_for_linked_party_once(
                    party, str(row.get("idempotency_key") or row["id"]), text,
                    category=EVENTS[event_type]["category"], actor="سیستم: پورسانت واسطه")
                if result.get("status") in ("queued", "already_queued", "already_seen"):
                    with self.sales_service.database.transaction() as conn:
                        conn.execute("UPDATE {} SET status='در صف بله',attempts=attempts+1,last_error='',updated_at=? WHERE id=?".format(self.outbox_table),
                                     (_now(), row["id"]))
                    queued += int(bool(result.get("queued")))
                # Missing or outdated link remains pending so the next scan can retry after linking.
            except Exception as exc:
                # Do not persist provider responses, phone numbers, tokens, or message
                # bodies in the sales database; keep only an exception class marker.
                error = "خطای صف‌گذاری ({})؛ جزئیات محرمانه ثبت نشد.".format(type(exc).__name__)
                with self.sales_service.database.transaction() as conn:
                    conn.execute("UPDATE {} SET status='خطا',attempts=attempts+1,last_error=?,updated_at=? WHERE id=?".format(self.outbox_table),
                                 (error[:200], _now(), row["id"]))
                errors += 1
        pending = int(self.sales_service.database.connection.execute(
            "SELECT COUNT(*) FROM {} WHERE status IN ('در انتظار ارسال','خطا')".format(self.outbox_table)
        ).fetchone()[0])
        return {"queued": queued, "pending": pending, "skipped": skipped, "errors": errors}


class NotificationBotBrokerNotificationSettingsStore(BrokerBaleNotificationSettingsStore):
    """Independent event preferences for the invoice/operations notification bot."""

    def __init__(self, data_directory):
        base = os.path.abspath(str(data_directory or "")) if data_directory else ""
        self.path = os.path.join(base, "ui_preferences", "broker_notification_bot_notifications.json") if base else ""


class NotificationBotBrokerNotificationService(CustomerClubBrokerNotificationService):
    """Deliver broker events through the separately licensed invoice notification bot."""

    outbox_table = "sales_broker_notification_bot_outbox"
    settings_store_class = NotificationBotBrokerNotificationSettingsStore

