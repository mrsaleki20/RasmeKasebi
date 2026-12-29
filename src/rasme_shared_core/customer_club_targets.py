# -*- coding: utf-8 -*-
"""Local settings stores for customer-club sales targets and notifications.

These preferences deliberately live outside the sales/accounting SQLite files.
They contain UI policy and message drafts only; they never modify invoices,
returns, point ledgers, customer records, or accounting journals.
"""
import json
import os
import tempfile
import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation

from .persian_text import normalize_persian_input_text, strip_bidi_format_controls, to_standard_decimal_text

TARGET_TYPES = ("net_sales", "invoice_count", "product_quantity")
TARGET_PERIODS = (
    "jalali_month_current", "jalali_month_previous", "jalali_quarter_current",
    "jalali_year_current", "all_time",
)
def list_customer_club_product_target_rows(sales_service):
    """Use the sales service's gated, read-only API for product-target rows.

    SalesService is normally wrapped by ModuleGatedServiceProxy. Accessing its
    ``database`` attribute is deliberately denied, so this helper must never
    reach through the service proxy to a raw SQLite connection.
    """
    reader = getattr(sales_service, "list_customer_club_product_target_rows", None)
    if not callable(reader):
        raise ValueError(
            "سرویس فروش این نسخه اطلاعات هدف کالایی را ارائه نمی‌کند؛ سورس برنامه را به‌روز کن."
        )
    return list(reader() or [])


DEFAULT_GOAL_ANNOUNCEMENT_TEMPLATE = (
    "📣 خبر خوب از باشگاه مشتریان رسم کاسبی!\n"
    "هدف تازه‌ای تعریف شده: «{target}»\n"
    "مقدار هدف: {target_value}\n"
    "بازهٔ هدف: {period}\n"
    "{reward}\n"
    "برای پیگیری امتیازها و پیشرفت خودت، منوی باشگاه مشتریان را باز کن."
)

DEFAULT_NOTIFICATION_TEMPLATE = (
    "سلام {customer} عزیز!\n"
    "تبریک! هدف «{target}» را در باشگاه مشتریان رسم کاسبی کامل کردی.\n"
    "میزان پیشرفت: {progress}\n"
    "پاداش: {reward}\n"
    "بازهٔ هدف: {period}"
)


def clean_persian_text(value, convert_digits=True):
    """Normalize an individual value before it enters a saved settings file."""
    return strip_bidi_format_controls(normalize_persian_input_text(value, convert_digits=convert_digits)).strip()


def _atomic_json_save(path, payload, prefix):
    folder = os.path.dirname(path)
    if not folder:
        raise ValueError("مسیر ذخیره‌سازی تنظیمات باشگاه مشخص نیست.")
    os.makedirs(folder, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


class CustomerClubTargetsStore(object):
    """Store target definitions separately from business and accounting data."""
    DEFAULTS = {"version": 1, "targets": []}

    def __init__(self, data_directory=None):
        base = os.path.abspath(str(data_directory)) if data_directory else ""
        self.path = os.path.join(base, "ui_preferences", "customer_club_targets.json") if base else ""

    def load(self):
        if not self.path or not os.path.isfile(self.path):
            return {"version": 1, "targets": []}
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError) as exc:
            raise ValueError("فایل هدف‌های باشگاه خوانده نشد؛ برای حفظ اطلاعات، فایل جایگزین نشد.") from exc
        if not isinstance(payload, dict) or int(payload.get("version", 0)) != 1:
            raise ValueError("ساختار فایل هدف‌های باشگاه معتبر نیست؛ هیچ تنظیمی بازنویسی نشد.")
        values = payload.get("targets", [])
        if not isinstance(values, list):
            raise ValueError("فهرست هدف‌های ذخیره‌شده معتبر نیست؛ فایل تغییر نکرد.")
        result, seen_ids = [], set()
        for entry in values:
            if not isinstance(entry, dict):
                raise ValueError("یکی از هدف‌های ذخیره‌شده معتبر نیست؛ فایل تغییر نکرد.")
            target_id = str(entry.get("target_id") or "").strip()
            name = clean_persian_text(entry.get("name") or "")
            target_type = str(entry.get("target_type") or "")
            period = str(entry.get("period") or "")
            value_text = to_standard_decimal_text(entry.get("target_value") or "")
            try:
                value = Decimal(value_text)
            except (InvalidOperation, TypeError, ValueError):
                raise ValueError("مقدار یکی از هدف‌های ذخیره‌شده معتبر نیست؛ فایل تغییر نکرد.")
            if (not target_id or target_id in seen_ids or not name or target_type not in TARGET_TYPES
                    or period not in TARGET_PERIODS or not value.is_finite() or value <= 0):
                raise ValueError("مشخصات یکی از هدف‌ها ناقص یا تکراری است؛ فایل تغییر نکرد.")
            if target_type in ("net_sales", "invoice_count") and value != value.to_integral_value():
                raise ValueError("مقدار هدف مبلغ/تعداد فاکتور باید عدد صحیح باشد؛ فایل تغییر نکرد.")
            currency = str(entry.get("currency") or "IRT")
            if currency not in ("IRR", "IRT"):
                raise ValueError("واحد پول یکی از هدف‌ها معتبر نیست؛ فایل تغییر نکرد.")
            product_id = str(entry.get("product_id") or "").strip()
            if target_type == "product_quantity" and not product_id:
                raise ValueError("کالای هدف ذخیره‌شده مشخص نیست؛ فایل تغییر نکرد.")
            seen_ids.add(target_id)
            result.append({
                "target_id": target_id, "name": name, "target_type": target_type,
                "target_value": format(value, "f"), "currency": currency,
                "period": period, "product_id": product_id,
                "product_name": clean_persian_text(entry.get("product_name") or ""),
                "unit_name": clean_persian_text(entry.get("unit_name") or ""),
                "reward_text": clean_persian_text(entry.get("reward_text") or ""),
                "announcement_campaign_id": str(entry.get("announcement_campaign_id") or ""),
                "enabled": bool(entry.get("enabled", True)),
            })
        return {"version": 1, "targets": result}

    def save_targets(self, targets):
        if not self.path:
            raise ValueError("مسیر داده‌های برنامه مشخص نیست؛ هدف‌ها ذخیره نشدند.")
        clean, seen_ids, seen_names = [], set(), set()
        for raw in list(targets or []):
            if not isinstance(raw, dict):
                raise ValueError("اطلاعات یکی از هدف‌ها معتبر نیست.")
            target_id = str(raw.get("target_id") or uuid.uuid4().hex).strip()
            name = clean_persian_text(raw.get("name") or "")
            target_type = str(raw.get("target_type") or "")
            period = str(raw.get("period") or "")
            value_text = to_standard_decimal_text(raw.get("target_value") or "")
            try:
                value = Decimal(value_text)
            except (InvalidOperation, TypeError, ValueError):
                raise ValueError("مقدار هدف را به‌صورت عدد معتبر وارد کن.")
            if not name:
                raise ValueError("نام هدف را وارد کن.")
            if target_type not in TARGET_TYPES:
                raise ValueError("نوع هدف معتبر نیست.")
            if period not in TARGET_PERIODS:
                raise ValueError("بازهٔ هدف را انتخاب کن.")
            if not value.is_finite() or value <= 0:
                raise ValueError("مقدار هدف باید بیشتر از صفر باشد.")
            if target_type in ("net_sales", "invoice_count") and value != value.to_integral_value():
                raise ValueError("مبلغ هدف و تعداد فاکتور باید عدد صحیح باشند.")
            currency = str(raw.get("currency") or "IRT")
            if currency not in ("IRR", "IRT"):
                raise ValueError("واحد پول را درست انتخاب کن.")
            product_id = str(raw.get("product_id") or "").strip()
            if target_type == "product_quantity" and not product_id:
                raise ValueError("برای هدف کالایی، یک کالا را انتخاب کن.")
            if target_id in seen_ids:
                raise ValueError("شناسهٔ هدف تکراری است؛ فهرست ذخیره نشد.")
            normalized_name = name.casefold()
            if normalized_name in seen_names:
                raise ValueError("نام هدف تکراری است؛ برای هر هدف نام جدا انتخاب کن.")
            seen_ids.add(target_id)
            seen_names.add(normalized_name)
            clean.append({
                "target_id": target_id, "name": name, "target_type": target_type,
                "target_value": format(value, "f"), "currency": currency,
                "period": period, "product_id": product_id,
                "product_name": clean_persian_text(raw.get("product_name") or ""),
                "unit_name": clean_persian_text(raw.get("unit_name") or ""),
                "reward_text": clean_persian_text(raw.get("reward_text") or ""),
                "announcement_campaign_id": str(raw.get("announcement_campaign_id") or ""),
                "enabled": bool(raw.get("enabled", True)),
            })
        payload = {"version": 1, "targets": clean}
        _atomic_json_save(self.path, payload, ".customer-club-targets-")
        return payload


class CustomerClubNotificationsStore(object):
    """Store manager-controlled target-notification settings and local history."""
    DEFAULTS = {
        "version": 1, "enabled": False, "notify_once": True, "auto_send": False,
        "auto_generation": 0, "message_template": DEFAULT_NOTIFICATION_TEMPLATE, "history": [],
    }

    def __init__(self, data_directory=None):
        base = os.path.abspath(str(data_directory)) if data_directory else ""
        self.path = os.path.join(base, "ui_preferences", "customer_club_notifications.json") if base else ""

    def load(self):
        if not self.path or not os.path.isfile(self.path):
            return dict(self.DEFAULTS, history=[])
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError) as exc:
            raise ValueError("فایل تنظیمات اعلان‌های باشگاه خوانده نشد؛ برای حفظ سوابق، فایل جایگزین نشد.") from exc
        if not isinstance(payload, dict) or int(payload.get("version", 0)) != 1:
            raise ValueError("ساختار تنظیمات اعلان‌های باشگاه معتبر نیست؛ فایل تغییر نکرد.")
        history = payload.get("history", [])
        if not isinstance(history, list) or any(not isinstance(item, dict) for item in history):
            raise ValueError("سوابق اعلان‌های ذخیره‌شده معتبر نیست؛ فایل تغییر نکرد.")
        template = clean_persian_text(payload.get("message_template") or DEFAULT_NOTIFICATION_TEMPLATE, convert_digits=True)
        if not template:
            template = DEFAULT_NOTIFICATION_TEMPLATE
        try:
            generation = max(0, int(payload.get("auto_generation", 0) or 0))
        except (TypeError, ValueError):
            generation = 0
        return {"version": 1, "enabled": bool(payload.get("enabled", False)),
                "notify_once": bool(payload.get("notify_once", True)),
                "auto_send": bool(payload.get("auto_send", False)),
                "auto_generation": generation,
                "message_template": template, "history": history[-500:]}

    def save_settings(self, enabled, notify_once, message_template, auto_send=None):
        if not self.path:
            raise ValueError("مسیر داده‌های برنامه مشخص نیست؛ تنظیمات اعلان‌ها ذخیره نشدند.")
        current = self.load()
        template = clean_persian_text(message_template, convert_digits=True)
        if not template:
            raise ValueError("متن پیام را وارد کن.")
        if len(template) > 3500:
            raise ValueError("متن پیام طولانی است؛ حداکثر ۳۵۰۰ نویسه وارد کن.")
        auto_send = current.get("auto_send", False) if auto_send is None else bool(auto_send)
        was_active = bool(current.get("enabled") and current.get("auto_send"))
        now_active = bool(enabled and auto_send)
        generation = int(current.get("auto_generation", 0) or 0)
        # A newly enabled automatic delivery starts a fresh baseline. Existing
        # completed targets are not unexpectedly sent retroactively; only new
        # achievements after this baseline can trigger a message.
        if now_active and not was_active:
            generation += 1
        payload = {"version": 1, "enabled": bool(enabled), "notify_once": bool(notify_once),
                   "auto_send": bool(auto_send), "auto_generation": generation,
                   "message_template": template, "history": current.get("history", [])[-500:]}
        _atomic_json_save(self.path, payload, ".customer-club-notifications-")
        return payload

    def add_prepared_events(self, events):
        """Append notification drafts idempotently; transport/sending is a separate step."""
        current = self.load()
        history = list(current.get("history", []))
        known = {str(item.get("event_key") or "") for item in history}
        added = 0
        for raw in list(events or []):
            if not isinstance(raw, dict):
                continue
            event_key = str(raw.get("event_key") or "").strip()
            message = clean_persian_text(raw.get("message") or "")
            if not event_key or not message or event_key in known:
                continue
            known.add(event_key)
            history.append({
                "event_id": uuid.uuid4().hex, "event_key": event_key,
                "customer_id": str(raw.get("customer_id") or ""),
                "customer": clean_persian_text(raw.get("customer") or ""),
                "target_id": str(raw.get("target_id") or ""),
                "target": clean_persian_text(raw.get("target") or ""),
                "period": clean_persian_text(raw.get("period") or ""),
                "message": message,
                "status": str(raw.get("status") or "پیش‌نویس؛ ارسال نشده"),
                "created_at": str(raw.get("created_at") or ""),
            })
            added += 1
        current["history"] = history[-500:]
        _atomic_json_save(self.path, current, ".customer-club-notifications-")
        return added, current

    def record_auto_event(self, event):
        """Upsert local display history after a goal notification enters the club outbox."""
        if not isinstance(event, dict):
            return self.load()
        current = self.load()
        history = list(current.get("history", []))
        event_key = str(event.get("event_key") or "").strip()
        message = clean_persian_text(event.get("message") or "")
        if not event_key or not message:
            return current
        existing = next((item for item in history if str(item.get("event_key") or "") == event_key), None)
        if existing is not None:
            existing.update({
                "customer_id": str(event.get("customer_id") or existing.get("customer_id") or ""),
                "customer": clean_persian_text(event.get("customer") or existing.get("customer") or ""),
                "target_id": str(event.get("target_id") or existing.get("target_id") or ""),
                "target": clean_persian_text(event.get("target") or existing.get("target") or ""),
                "period": clean_persian_text(event.get("period") or existing.get("period") or ""),
                "message": message,
                "status": str(event.get("status") or "در صف ارسال خودکار ربات باشگاه"),
                "created_at": str(event.get("created_at") or existing.get("created_at") or ""),
            })
        else:
            history.append({
                "event_id": uuid.uuid4().hex, "event_key": event_key,
                "customer_id": str(event.get("customer_id") or ""),
                "customer": clean_persian_text(event.get("customer") or ""),
                "target_id": str(event.get("target_id") or ""),
                "target": clean_persian_text(event.get("target") or ""),
                "period": clean_persian_text(event.get("period") or ""),
                "message": message,
                "status": str(event.get("status") or "در صف ارسال خودکار ربات باشگاه"),
                "created_at": str(event.get("created_at") or datetime.now().astimezone().isoformat(timespec="seconds")),
            })
        current["history"] = history[-500:]
        _atomic_json_save(self.path, current, ".customer-club-notifications-")
        return current


class CustomerClubCampaignStore(object):
    """Durable, data-only storage for club campaign drafts and shopping baskets."""
    DEFAULTS = {"version": 1, "goal_announcement_template": DEFAULT_GOAL_ANNOUNCEMENT_TEMPLATE,
                "baskets": [], "campaigns": []}

    def __init__(self, data_directory=None):
        base = os.path.abspath(str(data_directory)) if data_directory else ""
        self.path = os.path.join(base, "ui_preferences", "customer_club_campaigns.json") if base else ""

    def load(self):
        if not self.path or not os.path.isfile(self.path):
            return dict(self.DEFAULTS, baskets=[], campaigns=[])
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError) as exc:
            raise ValueError("فایل کمپین‌ها و سبدهای باشگاه خوانده نشد؛ برای حفظ اطلاعات، فایل جایگزین نشد.") from exc
        if not isinstance(payload, dict) or int(payload.get("version", 0)) != 1:
            raise ValueError("ساختار فایل کمپین‌های باشگاه معتبر نیست؛ فایل تغییر نکرد.")
        baskets = payload.get("baskets", [])
        campaigns = payload.get("campaigns", [])
        if (not isinstance(baskets, list) or any(not isinstance(item, dict) for item in baskets)
                or not isinstance(campaigns, list) or any(not isinstance(item, dict) for item in campaigns)):
            raise ValueError("فهرست سبدها یا کمپین‌های ذخیره‌شده معتبر نیست؛ فایل تغییر نکرد.")
        template = clean_persian_text(payload.get("goal_announcement_template") or DEFAULT_GOAL_ANNOUNCEMENT_TEMPLATE)
        if not template:
            template = DEFAULT_GOAL_ANNOUNCEMENT_TEMPLATE
        # Keep records bounded, but never silently overwrite malformed entries.
        clean_baskets = []
        basket_ids = set()
        for raw in baskets[-300:]:
            basket_id = str(raw.get("basket_id") or "").strip()
            name = clean_persian_text(raw.get("name") or "")
            items = raw.get("items", [])
            if not basket_id or basket_id in basket_ids or not name or not isinstance(items, list):
                raise ValueError("مشخصات یکی از سبدهای ذخیره‌شده معتبر یا یکتا نیست؛ فایل تغییر نکرد.")
            basket_items = []
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError("یکی از اقلام سبد خرید معتبر نیست؛ فایل تغییر نکرد.")
                product_id = str(item.get("product_id") or "").strip()
                product_name = clean_persian_text(item.get("product_name") or "")
                unit_name = clean_persian_text(item.get("unit_name") or "")
                quantity_text = to_standard_decimal_text(item.get("quantity") or "")
                try:
                    quantity = Decimal(quantity_text)
                except (InvalidOperation, TypeError, ValueError):
                    raise ValueError("مقدار یکی از اقلام سبد خرید معتبر نیست؛ فایل تغییر نکرد.")
                if not product_id or not product_name or not quantity.is_finite() or quantity <= 0:
                    raise ValueError("یکی از اقلام سبد خرید اطلاعات ناقص دارد؛ فایل تغییر نکرد.")
                price_text = to_standard_decimal_text(item.get("unit_price") or "")
                if price_text:
                    try:
                        price = Decimal(price_text)
                    except (InvalidOperation, TypeError, ValueError):
                        raise ValueError("قیمت یکی از اقلام سبد خرید معتبر نیست؛ فایل تغییر نکرد.")
                    if not price.is_finite() or price < 0:
                        raise ValueError("قیمت یکی از اقلام سبد خرید نمی‌تواند منفی باشد؛ فایل تغییر نکرد.")
                    price_text = format(price, "f")
                basket_items.append({"product_id": product_id, "product_name": product_name,
                                     "unit_name": unit_name, "quantity": format(quantity, "f"),
                                     "unit_price": price_text})
            basket_ids.add(basket_id)
            clean_baskets.append({"basket_id": basket_id, "name": name,
                                  "description": clean_persian_text(raw.get("description") or ""),
                                  "items": basket_items, "updated_at": str(raw.get("updated_at") or ""),
                                  "campaign_id": str(raw.get("campaign_id") or "")})
        clean_campaigns = []
        campaign_ids = set()
        for raw in campaigns[-500:]:
            campaign_id = str(raw.get("campaign_id") or "").strip()
            message = clean_persian_text(raw.get("message") or "")
            if not campaign_id or campaign_id in campaign_ids or not message:
                raise ValueError("یکی از کمپین‌های ذخیره‌شده شناسهٔ یکتا یا متن معتبر ندارد؛ فایل تغییر نکرد.")
            campaign_ids.add(campaign_id)
            clean_campaigns.append({
                "campaign_id": campaign_id, "kind": str(raw.get("kind") or "message"),
                "title": clean_persian_text(raw.get("title") or "کمپین باشگاه"),
                "object_id": str(raw.get("object_id") or ""),
                "basket_id": str(raw.get("basket_id") or ""),
                "target_id": str(raw.get("target_id") or ""), "message": message,
                "status": clean_persian_text(raw.get("status") or "پیش‌نویس؛ ارسال نشده"),
                "created_at": str(raw.get("created_at") or ""),
                "queued_at": str(raw.get("queued_at") or ""),
                "queued_count": max(0, int(raw.get("queued_count") or 0)),
                "already_queued_count": max(0, int(raw.get("already_queued_count") or 0)),
                "error": clean_persian_text(raw.get("error") or ""),
            })
        return {"version": 1, "goal_announcement_template": template,
                "baskets": clean_baskets, "campaigns": clean_campaigns}

    def _save(self, payload):
        if not self.path:
            raise ValueError("مسیر داده‌های برنامه مشخص نیست؛ کمپین ذخیره نشد.")
        normalized = {"version": 1,
                      "goal_announcement_template": clean_persian_text(
                          payload.get("goal_announcement_template") or DEFAULT_GOAL_ANNOUNCEMENT_TEMPLATE),
                      "baskets": list(payload.get("baskets") or [])[-300:],
                      "campaigns": list(payload.get("campaigns") or [])[-500:]}
        _atomic_json_save(self.path, normalized, ".customer-club-campaigns-")
        return normalized

    def save_goal_announcement_template(self, template):
        clean = clean_persian_text(template, convert_digits=True)
        if not clean or len(clean) > 3500:
            raise ValueError("متن معرفی هدف باید بین ۱ تا ۳۵۰۰ نویسه باشد.")
        current = self.load()
        current["goal_announcement_template"] = clean
        self._save(current)
        return clean

    def save_basket(self, basket):
        if not isinstance(basket, dict):
            raise ValueError("اطلاعات سبد خرید معتبر نیست.")
        current = self.load()
        basket_id = str(basket.get("basket_id") or uuid.uuid4().hex).strip()
        name = clean_persian_text(basket.get("name") or "")
        description = clean_persian_text(basket.get("description") or "")
        raw_items = list(basket.get("items") or [])
        if not name:
            raise ValueError("نام سبد خرید را وارد کن.")
        if not raw_items:
            raise ValueError("برای سبد خرید حداقل یک کالا اضافه کن.")
        if len(raw_items) > 100:
            raise ValueError("در هر سبد حداکثر ۱۰۰ قلم کالا می‌توان ثبت کرد.")
        items = []
        for raw in raw_items:
            if not isinstance(raw, dict):
                raise ValueError("یکی از اقلام سبد خرید معتبر نیست.")
            product_id = str(raw.get("product_id") or "").strip()
            product_name = clean_persian_text(raw.get("product_name") or "")
            unit_name = clean_persian_text(raw.get("unit_name") or "")
            try:
                quantity = Decimal(to_standard_decimal_text(raw.get("quantity") or ""))
            except (InvalidOperation, TypeError, ValueError):
                raise ValueError("مقدار کالا را به‌صورت عدد معتبر وارد کن.")
            if not product_id or not product_name or not quantity.is_finite() or quantity <= 0:
                raise ValueError("برای هر قلم، کالا و مقدار مثبت لازم است.")
            price_text = to_standard_decimal_text(raw.get("unit_price") or "")
            if price_text:
                try:
                    price = Decimal(price_text)
                except (InvalidOperation, TypeError, ValueError):
                    raise ValueError("قیمت واحد باید عدد معتبر باشد.")
                if not price.is_finite() or price < 0:
                    raise ValueError("قیمت واحد نمی‌تواند منفی باشد.")
                price_text = format(price, "f")
            items.append({"product_id": product_id, "product_name": product_name,
                          "unit_name": unit_name, "quantity": format(quantity, "f"),
                          "unit_price": price_text})
        old = next((item for item in current["baskets"] if item.get("basket_id") == basket_id), None)
        # A changed basket gets a fresh idempotency key. Identical saves keep the previous one.
        content = {"name": name, "description": description, "items": items}
        old_content = ({"name": old.get("name"), "description": old.get("description"), "items": old.get("items")}
                       if old else None)
        campaign_id = (str(old.get("campaign_id") or "") if old and old_content == content else "")
        saved = {"basket_id": basket_id, **content, "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                 "campaign_id": campaign_id}
        next_baskets = [item for item in current["baskets"] if item.get("basket_id") != basket_id]
        next_baskets.append(saved)
        current["baskets"] = next_baskets
        self._save(current)
        return saved

    def set_basket_campaign_id(self, basket_id, campaign_id):
        current = self.load()
        found = False
        for item in current["baskets"]:
            if item.get("basket_id") == str(basket_id):
                item["campaign_id"] = str(campaign_id or "")
                found = True
                break
        if not found:
            raise ValueError("سبد خرید برای ثبت شناسهٔ ارسال پیدا نشد.")
        self._save(current)
        return next(item for item in self.load()["baskets"] if item["basket_id"] == str(basket_id))

    def delete_basket(self, basket_id):
        current = self.load()
        current["baskets"] = [item for item in current["baskets"] if item.get("basket_id") != str(basket_id)]
        self._save(current)
        return current["baskets"]

    def create_campaign(self, campaign):
        if not isinstance(campaign, dict):
            raise ValueError("اطلاعات کمپین معتبر نیست.")
        current = self.load()
        campaign_id = str(campaign.get("campaign_id") or uuid.uuid4().hex).strip()
        existing = next((item for item in current["campaigns"] if item.get("campaign_id") == campaign_id), None)
        if existing:
            return existing, False
        message = clean_persian_text(campaign.get("message") or "")
        if not message or len(message) > 3500:
            raise ValueError("متن پیام گروهی باید بین ۱ تا ۳۵۰۰ نویسه باشد.")
        entry = {"campaign_id": campaign_id, "kind": str(campaign.get("kind") or "message"),
                 "title": clean_persian_text(campaign.get("title") or "کمپین باشگاه"),
                 "object_id": str(campaign.get("object_id") or ""),
                 "basket_id": str(campaign.get("basket_id") or ""),
                 "target_id": str(campaign.get("target_id") or ""), "message": message,
                 "status": "پیش‌نویس؛ ارسال نشده",
                 "created_at": str(campaign.get("created_at") or datetime.now().astimezone().isoformat(timespec="seconds")),
                 "queued_at": "", "queued_count": 0, "already_queued_count": 0, "error": ""}
        current["campaigns"].append(entry)
        current["campaigns"] = current["campaigns"][-500:]
        self._save(current)
        return entry, True

    def update_campaign(self, campaign_id, **changes):
        current = self.load()
        found = False
        for item in current["campaigns"]:
            if item.get("campaign_id") == str(campaign_id):
                for key in ("status", "queued_at", "queued_count", "already_queued_count", "error",
                            "message", "title", "object_id", "basket_id", "target_id"):
                    if key in changes:
                        if key == "message":
                            clean_message = clean_persian_text(changes[key])
                            if not clean_message or len(clean_message) > 3500:
                                raise ValueError("متن پیام گروهی معتبر نیست.")
                            item[key] = clean_message
                        elif key in ("title", "error", "status"):
                            item[key] = clean_persian_text(changes[key])
                        else:
                            item[key] = str(changes[key] or "")
                found = True
                break
        if not found:
            raise ValueError("پیش‌نویس کمپین پیدا نشد.")
        self._save(current)
        return next(item for item in self.load()["campaigns"] if item["campaign_id"] == str(campaign_id))

    def get_campaign(self, campaign_id):
        return next((item for item in self.load()["campaigns"] if item.get("campaign_id") == str(campaign_id)), None)
