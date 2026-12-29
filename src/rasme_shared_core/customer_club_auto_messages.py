# -*- coding: utf-8 -*-
"""Manager-controlled automatic customer-club message settings.

This store contains preferences only. It never writes to customer/accounting
ledgers. Each event type has its own opt-in, template and activation baseline.
"""
import json
import os
import re
import tempfile

from .persian_text import normalize_persian_input_text, strip_bidi_format_controls

EVENT_DEFINITIONS = {
    "points_available": {
        "label": "اعلان امتیاز جدیدِ قابل استفاده",
        "description": "بعد از ثبت امتیاز قابل استفادهٔ تازه برای مشتری.",
        "allowed_fields": {"customer", "points", "balance"},
        "message_template": (
            "سلام {customer} عزیز! 🎉\n"
            "{points} امتیاز تازه برات قابل استفاده شد.\n"
            "موجودی قابل استفاده‌ات: {balance} امتیاز.\n"
            "برای دیدن جزئیات، منوی باشگاه مشتریان رو باز کن."
        ),
    },
    "goal_near": {
        "label": "اعلان نزدیک‌شدن به هدف فروش",
        "description": "وقتی پیشرفت مشتری به درصد تعیین‌شده برسد و هنوز هدف کامل نشده باشد.",
        "allowed_fields": {"customer", "target", "progress", "remaining", "reward", "period"},
        "threshold_percent": 80,
        "message_template": (
            "سلام {customer} عزیز! 🌟\n"
            "به هدف «{target}» خیلی نزدیک شدی.\n"
            "پیشرفت فعلی: {progress}\n"
            "مانده تا هدف: {remaining}\n"
            "{reward}\n"
            "ادامه بده، چیزی نمونده!"
        ),
    },
    "reward_available": {
        "label": "اعلان آماده‌شدن هدیه",
        "description": "وقتی امتیاز قابل استفادهٔ مشتری برای دریافت یک هدیهٔ فعال کافی شود.",
        "allowed_fields": {"customer", "reward", "required_points", "balance"},
        "message_template": (
            "خبر خوب {customer} عزیز! 🎁\n"
            "امتیازت برای دریافت هدیهٔ «{reward}» کافیه.\n"
            "امتیاز لازم: {required_points}\n"
            "امتیاز قابل استفادهٔ فعلی: {balance}\n"
            "برای دیدن هدیه‌ها، منوی باشگاه مشتریان رو باز کن."
        ),
    },
    "points_expiry": {
        "label": "یادآوری نزدیک‌شدن انقضای امتیاز",
        "description": "برای امتیازهای باقی‌مانده که طبق قانون باشگاه به‌زودی منقضی می‌شوند.",
        "allowed_fields": {"customer", "points", "expiry_date", "days_left"},
        "days_before": 30,
        "message_template": (
            "سلام {customer} عزیز، این یک یادآوری از باشگاه مشتریان است.\n"
            "{points} امتیاز در تاریخ {expiry_date} منقضی می‌شود.\n"
            "زمان باقی‌مانده: {days_left} روز.\n"
            "اگر می‌خواهی از امتیازت استفاده کنی، قبل از انقضا اقدام کن."
        ),
    },
}

# The first-link welcome is a separate system message from earning/reward
# notifications. It remains enabled by default to preserve the established
# connection-confirmation experience, but the manager may edit it or turn off
# the extended welcome copy. When disabled, the runtime sends a short mandatory
# confirmation that the secure link succeeded.
SYSTEM_MESSAGE_DEFINITIONS = {
    "welcome_after_link": {
        "label": "پیام خوش‌آمد پس از اتصال موفق",
        "description": "بعد از تأیید شماره و پیوند پرونده، این پیام برای مشتری ارسال می‌شود.",
        "allowed_fields": {"customer"},
        "enabled": True,
        "message_template": (
            "سلام {customer} عزیز! 🌹\n\n"
            "به باشگاه مشتریان رسم کاسبی خوش اومدی.\n\n"
            "اتصال شمارهٔ همراهت با موفقیت انجام شد و حساب باشگاهت به پروندهٔ خودت در فروشگاه وصل شد.\n\n"
            "از این به بعد پیام‌های مربوط به امتیازها، هدف‌های فروش، هدایا و اعتبارهای باشگاه رو همین‌جا دریافت می‌کنی.\n\n"
            "خوشحالیم که همراه مایی. ❤️\n"
            "باشگاه مشتریان؛ قدردان همراهی تو"
        ),
    },
}


def _clean_text(value):
    return strip_bidi_format_controls(normalize_persian_input_text(value, convert_digits=True)).strip()


def _default_events():
    result = {}
    for key, definition in EVENT_DEFINITIONS.items():
        item = {"enabled": False, "message_template": definition["message_template"]}
        if "threshold_percent" in definition:
            item["threshold_percent"] = definition["threshold_percent"]
        if "days_before" in definition:
            item["days_before"] = definition["days_before"]
        result[key] = item
    return result


def _default_system_messages():
    return {
        key: {
            "enabled": bool(definition.get("enabled", False)),
            "message_template": definition["message_template"],
        }
        for key, definition in SYSTEM_MESSAGE_DEFINITIONS.items()
    }


def _validate_template(event_key, value):
    definition = EVENT_DEFINITIONS[event_key]
    template = _clean_text(value or definition["message_template"])
    if not template:
        raise ValueError("متن پیام «{}» را وارد کن.".format(definition["label"]))
    if len(template) > 3500:
        raise ValueError("متن پیام «{}» بیش از ۳۵۰۰ نویسه است.".format(definition["label"]))
    fields = re.findall(r"\{([^{}]+)\}", template)
    unknown = sorted(set(fields) - set(definition["allowed_fields"]))
    if unknown:
        raise ValueError("متغیر نامعتبر در پیام «{}»: {}".format(definition["label"], "، ".join(unknown)))
    residue = re.sub(r"\{[^{}]+\}", "", template)
    if "{" in residue or "}" in residue:
        raise ValueError("آکولاد یکی از متغیرهای پیام «{}» ناقص است.".format(definition["label"]))
    return template


def _validate_system_template(message_key, value):
    definition = SYSTEM_MESSAGE_DEFINITIONS[message_key]
    template = _clean_text(value or definition["message_template"])
    if not template:
        raise ValueError("متن پیام «{}» را وارد کن.".format(definition["label"]))
    if len(template) > 3500:
        raise ValueError("متن پیام «{}» بیش از ۳۵۰۰ نویسه است.".format(definition["label"]))
    fields = re.findall(r"\{([^{}]+)\}", template)
    unknown = sorted(set(fields) - set(definition["allowed_fields"]))
    if unknown:
        raise ValueError("متغیر نامعتبر در پیام «{}»: {}".format(definition["label"], "، ".join(unknown)))
    residue = re.sub(r"\{[^{}]+\}", "", template)
    if "{" in residue or "}" in residue:
        raise ValueError("آکولاد متغیر پیام «{}» ناقص است.".format(definition["label"]))
    return template


def read_auto_notification_status(data_directory):
    """Read non-sensitive auto-notification runtime diagnostics, if available."""
    base = os.path.abspath(str(data_directory or "")) if data_directory else ""
    path = os.path.join(base, "ui_preferences", "customer_club_auto_notification_status.json") if base else ""
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        if not isinstance(payload, dict) or int(payload.get("version", 0)) != 1:
            return {}
        return payload
    except (OSError, ValueError, TypeError):
        return {}


class CustomerClubAutoMessagesStore(object):
    """Atomic JSON settings for independently selectable automatic message types."""

    DEFAULTS = {"version": 1, "events": None, "generation": None}

    def __init__(self, data_directory=None):
        base = os.path.abspath(str(data_directory)) if data_directory else ""
        self.path = os.path.join(base, "ui_preferences", "customer_club_auto_messages.json") if base else ""

    @staticmethod
    def _defaults():
        return {
            "version": 1,
            "events": _default_events(),
            "generation": {key: 0 for key in EVENT_DEFINITIONS},
            "system_messages": _default_system_messages(),
        }

    def load(self):
        defaults = self._defaults()
        if not self.path or not os.path.isfile(self.path):
            return defaults
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError) as exc:
            raise ValueError("تنظیمات پیام‌های خودکار باشگاه خوانده نشد؛ برای حفظ اطلاعات، فایل جایگزین نشد.") from exc
        if not isinstance(payload, dict) or int(payload.get("version", 0)) != 1:
            raise ValueError("ساختار تنظیمات پیام‌های خودکار معتبر نیست؛ فایل تغییر نکرد.")
        raw_events = payload.get("events", {})
        raw_generation = payload.get("generation", {})
        raw_system_messages = payload.get("system_messages", {})
        if (not isinstance(raw_events, dict) or not isinstance(raw_generation, dict)
                or not isinstance(raw_system_messages, dict)):
            raise ValueError("تنظیمات رویدادهای خودکار معتبر نیست؛ فایل تغییر نکرد.")
        events = {}
        generation = {}
        system_messages = {}
        for key, definition in EVENT_DEFINITIONS.items():
            raw = raw_events.get(key, {})
            if not isinstance(raw, dict):
                raise ValueError("تنظیم رویداد «{}» معتبر نیست؛ فایل تغییر نکرد.".format(definition["label"]))
            item = {
                "enabled": bool(raw.get("enabled", False)),
                "message_template": _validate_template(key, raw.get("message_template") or definition["message_template"]),
            }
            if "threshold_percent" in definition:
                try:
                    threshold = int(raw.get("threshold_percent", definition["threshold_percent"]))
                except (TypeError, ValueError):
                    raise ValueError("درصد نزدیک‌شدن به هدف باید عددی بین ۵۰ تا ۹۹ باشد.")
                if threshold < 50 or threshold > 99:
                    raise ValueError("درصد نزدیک‌شدن به هدف باید بین ۵۰ تا ۹۹ باشد.")
                item["threshold_percent"] = threshold
            if "days_before" in definition:
                try:
                    days = int(raw.get("days_before", definition["days_before"]))
                except (TypeError, ValueError):
                    raise ValueError("روزهای یادآوری انقضا باید بین ۱ تا ۱۲۰ باشد.")
                if days < 1 or days > 120:
                    raise ValueError("روزهای یادآوری انقضا باید بین ۱ تا ۱۲۰ باشد.")
                item["days_before"] = days
            events[key] = item
            try:
                generation[key] = max(0, int(raw_generation.get(key, 0) or 0))
            except (TypeError, ValueError):
                generation[key] = 0
        for key, definition in SYSTEM_MESSAGE_DEFINITIONS.items():
            raw = raw_system_messages.get(key, {})
            if not isinstance(raw, dict):
                raise ValueError("تنظیم پیام «{}» معتبر نیست؛ فایل تغییر نکرد.".format(definition["label"]))
            system_messages[key] = {
                "enabled": bool(raw.get("enabled", definition.get("enabled", False))),
                "message_template": _validate_system_template(
                    key, raw.get("message_template") or definition["message_template"],
                ),
            }
        return {"version": 1, "events": events, "generation": generation,
                "system_messages": system_messages}

    def save(self, events, system_messages=None):
        if not self.path:
            raise ValueError("مسیر داده‌های برنامه مشخص نیست؛ پیام‌های خودکار ذخیره نشدند.")
        current = self.load()
        raw_events = events if isinstance(events, dict) else {}
        raw_system_messages = (system_messages if isinstance(system_messages, dict)
                               else current.get("system_messages", {}))
        clean_events = {}
        clean_system_messages = {}
        generation = dict(current.get("generation") or {})
        for key, definition in EVENT_DEFINITIONS.items():
            raw = raw_events.get(key, {})
            if not isinstance(raw, dict):
                raise ValueError("تنظیم رویداد «{}» معتبر نیست.".format(definition["label"]))
            enabled = bool(raw.get("enabled", False))
            template = _validate_template(key, raw.get("message_template") or definition["message_template"])
            item = {"enabled": enabled, "message_template": template}
            if "threshold_percent" in definition:
                try:
                    threshold = int(raw.get("threshold_percent", definition["threshold_percent"]))
                except (TypeError, ValueError):
                    raise ValueError("درصد نزدیک‌شدن به هدف باید عددی بین ۵۰ تا ۹۹ باشد.")
                if threshold < 50 or threshold > 99:
                    raise ValueError("درصد نزدیک‌شدن به هدف باید بین ۵۰ تا ۹۹ باشد.")
                item["threshold_percent"] = threshold
            if "days_before" in definition:
                try:
                    days = int(raw.get("days_before", definition["days_before"]))
                except (TypeError, ValueError):
                    raise ValueError("روزهای یادآوری انقضا باید بین ۱ تا ۱۲۰ باشد.")
                if days < 1 or days > 120:
                    raise ValueError("روزهای یادآوری انقضا باید بین ۱ تا ۱۲۰ باشد.")
                item["days_before"] = days

            old = current["events"].get(key, {})
            trigger_changed = False
            for trigger_key in ("threshold_percent", "days_before"):
                if trigger_key in item and item.get(trigger_key) != old.get(trigger_key):
                    trigger_changed = True
            if enabled and (not bool(old.get("enabled")) or trigger_changed):
                generation[key] = int(generation.get(key, 0) or 0) + 1
            clean_events[key] = item

        for key, definition in SYSTEM_MESSAGE_DEFINITIONS.items():
            raw = raw_system_messages.get(key, current.get("system_messages", {}).get(key, {}))
            if not isinstance(raw, dict):
                raise ValueError("تنظیم پیام «{}» معتبر نیست.".format(definition["label"]))
            clean_system_messages[key] = {
                "enabled": bool(raw.get("enabled", definition.get("enabled", False))),
                "message_template": _validate_system_template(
                    key, raw.get("message_template") or definition["message_template"],
                ),
            }

        payload = {"version": 1, "events": clean_events, "generation": generation,
                   "system_messages": clean_system_messages}
        folder = os.path.dirname(self.path)
        os.makedirs(folder, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".customer-club-auto-messages-", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        return payload
