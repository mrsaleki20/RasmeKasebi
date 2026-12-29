# -*- coding: utf-8 -*-
"""Read-only, role-scoped customer self-service reports for Bale.

The service deliberately runs over the existing core services and the isolated
messaging database.  It never mutates accounting, inventory or business documents.
"""
from __future__ import print_function

import html
import os
import re
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from rasme_kasebi_persian.core.jalali import jalali_to_gregorian, gregorian_to_jalali
from rasme_shared_core.accounting import CURRENCIES
from rasme_shared_core.messaging import (MessagingError, normalize_phone,
    _acquire_process_file_lock, _release_process_file_lock)
from rasme_shared_core.persian_text import to_persian_digits, rtl_money_text


ROLE_TITLES = {
    "cargo_owner": "صاحب بار",
    "customer": "خریدار",
    "supplier": "تأمین‌کننده",
}

REPORTS = {
    "cargo_owner": (
        ("consignments", "محموله‌های من"),
        ("inventory", "مانده محموله‌های امانی من"),
        ("owner_sales", "فروش بارهای من"),
        ("settlement", "صورتحساب و وضعیت تسویه من"),
        ("returns", "عودت، کسری و خسارت"),
        ("statement", "گردش حساب من"),
        ("documents", "اسناد من"),
    ),
    "customer": (
        ("sales_invoices", "فاکتورهای من"),
        ("deliveries", "وضعیت سفارش و تحویل"),
        ("statement", "صورتحساب من"),
        ("cash_activity", "دریافت‌ها و پرداخت‌های من"),
        ("sales_returns", "برگشت از فروش من"),
        ("documents", "اسناد من"),
    ),
    "supplier": (
        ("purchase_invoices", "فاکتورهای خرید من"),
        ("statement", "صورتحساب من"),
        ("payments", "پرداخت‌های من"),
        ("documents", "اسناد خرید من"),
    ),
}

DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _digits(value):
    return str(value or "").translate(DIGITS)


def _normalize_menu_text(value):
    """Normalize Bale keyboard text across Persian/Arabic keyboard variants."""
    text = str(value or "")
    table = str.maketrans({
        "ي": "ی", "ى": "ی", "ك": "ک", "ة": "ه", "ۀ": "ه",
        "ـ": "", "‌": "", "‍": "", "‎": "", "‏": "",
        "‪": "", "‫": "", "‬": "", "⁦": "", "⁧": "", "⁨": "", "⁩": "",
        " ": " ", " ": " ",
    })
    text = _digits(text.translate(table)).casefold()
    return " ".join(text.split())


def _date_text(value):
    if not value:
        return ""
    return str(value)[:10]


def _jalali_text(value):
    if not value:
        return ""
    try:
        parsed = date.fromisoformat(str(value)[:10])
        jy, jm, jd = gregorian_to_jalali(parsed)
        return "{:04d}/{:02d}/{:02d}".format(jy, jm, jd)
    except Exception:
        return str(value)[:10]


def _currency_title(currency):
    """Return a Persian display name for currency codes used in Bale reports."""
    code = str(currency or "").strip().upper()
    return {"IRR": "ریال", "IRT": "تومان"}.get(code, str(currency or ""))


def _localize_currency_codes(value):
    """Defensively localize currency codes in every customer-facing report line."""
    text = str(value or "")
    text = re.sub(r"(?<![A-Za-z])IRR(?![A-Za-z])", "ریال", text, flags=re.IGNORECASE)
    text = re.sub(r"(?<![A-Za-z])IRT(?![A-Za-z])", "تومان", text, flags=re.IGNORECASE)
    return text


def _money(amount, currency="IRR"):
    try:
        number = int(amount or 0)
    except (TypeError, ValueError):
        number = 0
    amount = to_persian_digits("{:,}".format(number).replace(",", "٬"))
    return rtl_money_text(amount, _currency_title(currency))


def _amount(row, *keys):
    for key in keys:
        try:
            if row.get(key) is not None:
                return int(row.get(key) or 0)
        except (TypeError, ValueError):
            pass
    return 0


def _period_for_choice(choice, today=None):
    today = today or date.today()
    if choice == "۷ روز اخیر":
        start = today - timedelta(days=6)
        return start.isoformat(), today.isoformat(), "۷ روز اخیر"
    if choice == "ماه جاری":
        start = today.replace(day=1)
        return start.isoformat(), today.isoformat(), "ماه جاری"
    if choice == "ماه قبل":
        first_this_month = today.replace(day=1)
        last_previous = first_this_month - timedelta(days=1)
        first_previous = last_previous.replace(day=1)
        return first_previous.isoformat(), last_previous.isoformat(), "ماه قبل"
    return None


def _parse_custom_period(text):
    raw = _digits(text).strip()
    match = re.search(r"(?:از\s*)?(\d{4})[/-](\d{1,2})[/-](\d{1,2})\s*(?:تا|الی|-)\s*(\d{4})[/-](\d{1,2})[/-](\d{1,2})", raw)
    if not match:
        return None
    a = tuple(int(match.group(i)) for i in range(1, 4))
    b = tuple(int(match.group(i)) for i in range(4, 7))
    start = jalali_to_gregorian(*a)
    end = jalali_to_gregorian(*b)
    if start > end:
        raise ValueError("تاریخ شروع نباید پس از تاریخ پایان باشد.")
    return start.isoformat(), end.isoformat(), "{} تا {}".format(
        "{:04d}/{:02d}/{:02d}".format(*a), "{:04d}/{:02d}/{:02d}".format(*b))


class BaleCustomerReportsService(object):
    """Role-aware read-only reporting and opt-in recurring delivery."""

    def __init__(self, messaging_service, party_service, accounting_service,
                 inventory_service=None, consignment_service=None,
                 sales_service=None, purchase_service=None, storage_directory=None):
        self.messaging = messaging_service
        self.party_service = party_service
        self.accounting = accounting_service
        self.inventory = inventory_service
        self.consignment = consignment_service
        self.sales = sales_service
        self.purchases = purchase_service
        self.storage_directory = Path(storage_directory) if storage_directory else (
            Path(messaging_service.database_path).parent / "exports" / "bale_reports")
        # Install the callback only after contact reconciliation succeeds. If a
        # stale/ambiguous contact raises during startup, the messaging service
        # must not retain a partially initialized report handler (which caused
        # linked users to intermittently lose the report menu).
        self.messaging.set_customer_report_handler(None)
        self.reconcile_existing_contacts()
        self.messaging.set_customer_report_handler(self)

    def reconcile_existing_contacts(self):
        # Never grant report access solely because a shared phone matches a
        # person record. Preserve only prior explicit bindings that still match.
        # A transient DB/service error for one contact must not disable the
        # report handler for every linked customer at application startup.
        for contact in self.messaging.list_contacts():
            party_id = str((contact or {}).get("party_id") or "")
            if not party_id:
                continue
            try:
                current = self._contact_is_current(contact)
            except Exception:
                # Do not grant new access or erase the existing binding on an
                # inconclusive check. handle_message revalidates before serving
                # any report, and the next poll can retry reconciliation.
                continue
            if not current:
                try:
                    self.messaging.set_contact_party(contact.get("phone"), "")
                    self.messaging.remove_customer_report_subscription(party_id, "")
                except Exception:
                    # Keep service initialization available; a later request
                    # still performs the strict current-party check.
                    continue

    def should_poll(self):
        return bool(self.messaging.has_customer_reports_enabled() or self.messaging.has_pending_customer_report_work())

    def _active_party_by_phone(self, phone):
        wanted = normalize_phone(phone)
        if not wanted:
            return None, "شمارهٔ اشتراک‌گذاری‌شده معتبر نیست."
        candidates = self.party_service.list_parties(role="", status="فعال")
        matches = [item for item in candidates if normalize_phone(item.get("mobile")) == wanted]
        if len(matches) == 1:
            party = self.party_service.get_party(matches[0].get("id"))
            if party:
                return party, ""
        if len(matches) > 1:
            return None, "این شماره در اطلاعات پایه برای بیش از یک شخص ثبت شده است؛ مدیر باید ابتدا شماره‌ها را یکتا کند."
        return None, "این شماره در اطلاعات پایهٔ اشخاص ثبت نشده است؛ لطفاً با مدیر فروشگاه هماهنگ کنید."

    def _contact_is_current(self, contact):
        party_id = str((contact or {}).get("party_id") or "")
        if not party_id:
            return False
        party = self.party_service.get_party(party_id)
        if not party or not int(party.get("is_active", 1) or 0):
            return False
        if normalize_phone(party.get("mobile")) != normalize_phone(contact.get("phone")):
            return False
        matches = self.party_service.list_parties(role="", status="فعال")
        count = sum(1 for item in matches
                    if normalize_phone(item.get("mobile")) == normalize_phone(contact.get("phone")))
        return count == 1

    def on_contact_linked(self, phone, chat_id, token):
        party, error = self._active_party_by_phone(phone)
        if party is None:
            self.messaging.set_contact_party(phone, "")
            self.messaging.reply_customer_chat(
                token, chat_id,
                "شماره به ربات متصل شد، اما برای آن پروندهٔ یکتای قابل تطبیق پیدا نشد.\n" + error +
                "\nتا اصلاح اطلاعات پایه، دسترسی گزارش فعال نمی‌شود.",
                remove_keyboard=True,
            )
            return False
        self.messaging.reply_customer_chat(
            token, chat_id,
            "شمارهٔ شما با موفقیت به ربات متصل شد. برای حفاظت از اطلاعات مالی، این اتصال هنوز مجوز مشاهده گزارش نیست. "
            "مدیر فروشگاه باید شماره را با پروندهٔ شخص در رسم کاسبی تطبیق دهد و اتصال را تأیید کند؛ "
            "پس از تأیید، گزینهٔ گزارش‌های مجاز در همین گفتگو فعال می‌شود.",
            remove_keyboard=True,
        )
        return True

    def on_existing_contact_reaffirmed(self, phone, chat_id, token):
        """Recover an existing verified Bale link and re-deliver the current report menu.

        Re-sharing is not an approval step: a missing/invalid party binding is
        never recreated from a phone match alone. A still-valid, manager-approved
        binding gets the menu immediately; stale or unapproved bindings receive a
        specific next action rather than an endless start/share-number loop.
        """
        normalized_phone = normalize_phone(phone)
        contact = self.messaging.customer_contact_for_chat(chat_id)
        if not contact or normalize_phone(contact.get("phone")) != normalized_phone:
            self.messaging.reply_customer_chat(
                token, chat_id,
                "اشتراک‌گذاری شماره دریافت شد، اما اتصال قبلی این گفتگو یکتا نیست. لطفاً از مدیر فروشگاه بخواهید اتصال شماره به پرونده را بررسی و تأیید کند.",
                keyboard=[["راهنما"], ["اشتراک‌گذاری شمارهٔ من"]],
            )
            return True

        party_id = str(contact.get("party_id") or "")
        if not party_id:
            try:
                party, error = self._active_party_by_phone(normalized_phone)
            except Exception:
                party, error = None, "بررسی اطلاعات پایه موقتاً انجام نشد."
            if party is None:
                detail = ("\n" + error) if error else ""
                self.messaging.reply_customer_chat(
                    token, chat_id,
                    "شمارهٔ شما به ربات بله متصل است، اما هنوز به یک پروندهٔ یکتای فعال و تأییدشده در رسم کاسبی متصل نیست." + detail +
                    "\nبرای امنیت اطلاعات مالی، اشتراک‌گذاری مجدد شماره به‌تنهایی دسترسی گزارش نمی‌دهد. مدیر فروشگاه باید شمارهٔ ثبت‌شده و اتصال به پرونده را بررسی و تأیید کند.",
                    keyboard=[["راهنما"], ["گزارش‌های من"]],
                )
            else:
                self.messaging.reply_customer_chat(
                    token, chat_id,
                    "شمارهٔ شما قبلاً به ربات متصل شده و نیازی به ارسال دوباره نیست؛ اما تأیید پروندهٔ «{}» از طرف مدیر ثبت نشده است. از مدیر فروشگاه بخواهید اتصال بله را از بخش اشخاص/طرف‌حساب‌ها تأیید کند. پس از تأیید، منوی گزارش‌ها فعال می‌شود.".format(
                        party.get("display_name") or "طرف حساب"),
                    keyboard=[["گزارش‌های من"], ["راهنما", "قطع ارتباط"]],
                )
            return True

        try:
            link_is_current = self._contact_is_current(contact)
        except Exception:
            # Keep the binding intact on a transient validation/database failure.
            # The next explicit menu request will retry this check.
            self.messaging.reply_customer_chat(
                token, chat_id,
                "شمارهٔ تأییدشدهٔ قبلی پیدا شد، اما بررسی پرونده موقتاً انجام نشد. اتصال شما حذف نشده است؛ چند لحظه بعد «گزارش‌های من» را انتخاب کنید یا با مدیر فروشگاه تماس بگیرید.",
                keyboard=[["گزارش‌های من"], ["راهنما", "قطع ارتباط"]],
            )
            return True
        if not link_is_current:
            self.messaging.set_contact_party(normalized_phone, "")
            try:
                self.messaging.remove_customer_report_subscription(party_id, "")
            except Exception:
                pass
            self.messaging.reply_customer_chat(
                token, chat_id,
                "شماره دوباره دریافت شد، اما ارتباط قبلی با پرونده دیگر با اطلاعات فعلی تطبیق ندارد؛ دسترسی قبلی برای حفاظت از اطلاعات مالی متوقف شد. لازم است مدیر فروشگاه شمارهٔ ثبت‌شده را بررسی و اتصال را دوباره تأیید کند.",
                keyboard=[["راهنما"], ["گزارش‌های من"]],
            )
            return True

        # This is an existing, manager-approved, current link: no extra OTP,
        # invite, or contact-sharing loop. Re-evaluate current permissions.
        try:
            self._show_menu(token, chat_id, contact)
        except Exception:
            self.messaging.reply_customer_chat(
                token, chat_id,
                "اتصال قبلی شما معتبر است، اما ساخت منوی گزارش در این لحظه کامل نشد. شماره را دوباره نفرستید؛ چند لحظه بعد «گزارش‌های من» را انتخاب کنید.",
                keyboard=[["گزارش‌های من"], ["راهنما", "قطع ارتباط"]],
            )
        return True

    def on_contact_admin_bound(self, phone, party_id):
        """Revalidate an explicit manager-approved phone-to-party assignment."""
        contact = next((row for row in self.messaging.list_contacts()
                        if normalize_phone(row.get("phone")) == normalize_phone(phone)), None)
        party, error = self._active_party_by_phone(phone)
        if (not contact or not party or str(party.get("id") or "") != str(party_id)
                or normalize_phone(party.get("mobile")) != normalize_phone(phone)):
            self.messaging.set_contact_party(phone, "")
            self.messaging.remove_customer_report_subscription(party_id, "")
            return False
        chat_id = str(contact.get("chat_id") or "")
        token = self.messaging.current_bot_token()
        if not token or not chat_id:
            return False
        if not self._settings().get("enabled"):
            self.messaging.reply_customer_chat(token, chat_id,
                "اتصال شماره به پروندهٔ شما توسط مدیر تأیید شد. منوی گزارش‌ها پس از فعال‌سازی این خدمت در تنظیمات فروشگاه در دسترس خواهد بود.",
                remove_keyboard=True)
            return True
        if not self._permitted_roles(party):
            self.messaging.reply_customer_chat(token, chat_id,
                "اتصال شماره به پرونده تأیید شد، اما هنوز نقشی برای دریافت گزارش در بله مجاز نشده است.",
                remove_keyboard=True)
            return False
        self.messaging.reply_customer_chat(token, chat_id,
            "اتصال شماره به پروندهٔ «{}» توسط مدیر تأیید شد. برای مشاهده گزارش‌های مجاز، «گزارش‌های من» را انتخاب کنید.".format(
                party.get("display_name") or "طرف حساب"),
            keyboard=[["گزارش‌های من"], ["راهنما", "قطع ارتباط"]])
        return True

    def _settings(self):
        return self.messaging.get_customer_report_settings()

    def _permitted_roles(self, party):
        settings = self._settings()
        if not settings.get("enabled"):
            return []
        party_roles = set(party.get("roles") or ())
        return [role for role in ROLE_TITLES if role in party_roles and settings.get("role_" + role)]

    def _permitted_reports(self, role):
        settings = self._settings()
        if role not in REPORTS or not settings.get("enabled") or not settings.get("role_" + role):
            return []
        return [(code, title) for code, title in REPORTS[role]
                if settings.get("report_{}_{}".format(role, code), False)]

    def handle_callback(self, callback, token):
        callback_id = str((callback or {}).get("id") or "")
        message = (callback or {}).get("message") or {}
        chat = message.get("chat") or {}
        chat_id = str(chat.get("id") or "")
        data = str((callback or {}).get("data") or "")
        if not data.startswith("rkrpt|") or not chat_id:
            return False
        self.messaging.answer_customer_callback(token, callback_id, "درخواست دریافت شد.")
        pieces = data.split("|")
        if len(pieces) >= 3 and pieces[1] == "pdf":
            session = self.messaging.get_customer_report_session(chat_id)
            if not session or session.get("step") != "awaiting_pdf":
                self.messaging.reply_customer_chat(token, chat_id, "درخواست قبلی منقضی شده است؛ دوباره از منوی گزارش‌های من شروع کنید.")
                return True
            self._send_pdf(token, chat_id, session)
            return True
        if len(pieces) >= 3 and pieces[1] == "menu":
            contact = self.messaging.customer_contact_for_chat(chat_id)
            if contact:
                self._show_menu(token, chat_id, contact)
            return True
        return True

    def handle_message(self, message, token):
        message = message or {}
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        chat_id = str(chat.get("id") or "")
        sender_id = str(sender.get("id") or "")
        if not chat_id or chat_id != sender_id or str(chat.get("type") or "private") != "private":
            return False
        contact = self.messaging.customer_contact_for_chat(chat_id)
        if not contact:
            return False
        if contact.get("party_id") and not self._contact_is_current(contact):
            self.messaging.set_contact_party(contact.get("phone"), "")
            self.messaging.remove_customer_report_subscription(contact.get("party_id"), "")
            self.messaging.reply_customer_chat(token, chat_id,
                "اطلاعات هویتی یا شمارهٔ ثبت‌شده تغییر کرده است؛ دسترسی قبلی برای امنیت متوقف شد. برای اتصال مجدد، شمارهٔ فعلی خود را با دکمهٔ اشتراک‌گذاری شمارهٔ من ارسال کنید.",
                keyboard=[["اشتراک‌گذاری شمارهٔ من"]])
            return True
        text = str(message.get("text") or "").strip()
        normalized = _normalize_menu_text(text)
        if not text:
            return False
        first_token = normalized.split(" ", 1)[0] if normalized else ""
        # Bale clients sometimes decorate slash commands as /command@bot_name.
        command_token = first_token.split("@", 1)[0] if first_token.startswith("/") else first_token
        if command_token == "/unlink" or normalized in ("قطع ارتباط", "لغو اتصال", "لغو ارتباط"):
            self.messaging.unlink_contact(contact.get("phone"))
            self.messaging.reply_customer_chat(token, chat_id,
                "اتصال حساب بله قطع شد و دیگه به گزارش‌ها دسترسی ندارید. برای اتصال دوباره، /start رو بفرستید.",
                remove_keyboard=True)
            return True
        # Navigation must work even when a report/session flow is active, and
        # Bale clients may return Arabic Yeh/Kaf, ZWNJ or slash commands with @bot_name.
        is_start = command_token == "/start"
        is_menu = command_token == "/menu" or normalized in (
            "گزارشهای من", "گزارش های من", "گزارش من", "منوی گزارش", "منوی گزارش ها",
            "منوی گزارشهای من", "منو", "بازگشت", "بازگشت به منو",
            "بازگشت به منوی اصلی", "بازگشت به گزارش ها", "بازگشت به گزارشهای من",
        )
        if is_start or is_menu:
            self._show_menu(token, chat_id, contact)
            return True
        if normalized in ("راهنما", "/help") or command_token == "/help":
            self.messaging.reply_customer_chat(token, chat_id,
                "راهنما:\n۱) گزارش‌های من را انتخاب کنید.\n۲) نقش و گزارش مجاز را انتخاب کنید.\n۳) بازهٔ زمانی را مشخص کنید.\n۴) ابتدا خلاصه نمایش داده می‌شود و PDF فقط با درخواست شما ارسال می‌شود.\nبرای لغو دسترسی، «قطع ارتباط» را بفرستید.",
                keyboard=[["گزارش‌های من"], ["قطع ارتباط"]])
            return True
        session = self.messaging.get_customer_report_session(chat_id)
        next_menu_page = normalized in (
            "گزارش بعدی", "صفحه بعد", "بعدی", "گزارش های بعدی", "گزارشهای بعدی")
        previous_menu_page = normalized in (
            "گزارش قبلی", "صفحه قبل", "قبلی", "گزارش های قبلی", "گزارشهای قبلی")
        if (session and str(session.get("step") or "") in ("menu", "menu_page")
                and (next_menu_page or previous_menu_page)):
            role = str(session.get("role_code") or "")
            roles = self._permitted_roles(self.party_service.get_party(contact.get("party_id")) or {})
            if role in roles:
                try:
                    current_page = max(0, int(str(session.get("period_label") or "0")))
                except (TypeError, ValueError):
                    current_page = 0
                page_delta = -1 if previous_menu_page else 1
                self._show_role_menu(token, chat_id, contact, role, page=current_page + page_delta)
            else:
                self._show_menu(token, chat_id, contact)
            return True
        if session and str(session.get("step") or "").startswith("awaiting_schedule_report_"):
            schedule_period = str(session.get("step")).rsplit("_", 1)[-1]
            role = str(session.get("role_code") or "")
            permitted = dict(self._permitted_reports(role))
            selected_code = next((code for code, title in permitted.items()
                                  if normalized in (_normalize_menu_text(title), _normalize_menu_text(code))), None)
            if selected_code and schedule_period in ("weekly", "monthly"):
                self._subscribe(token, chat_id, contact, schedule_period, selected_code)
            else:
                # During schedule setup, do not swallow an actual customer question
                # by repeatedly showing the report keyboard. Recognized navigation
                # labels remain in the menu flow; free-form text is sent to the
                # operator inbox and remains open until the operator replies.
                sender_name = " ".join(filter(None, (
                    str(sender.get("first_name") or "").strip(),
                    str(sender.get("last_name") or "").strip(),
                )))
                inbox_id = None
                if self.messaging._is_operator_inbox_candidate(text):
                    inbox_id = self.messaging._capture_operator_inbox_message(
                        "", chat_id, sender_id, sender_name, text, message=message,
                    )
                if inbox_id:
                    self.messaging.reply_customer_chat(
                        token, chat_id,
                        "پیام شما ثبت شد و برای پاسخ به مسئول فروشگاه ارسال شد. شناسه پیگیری: {}".format(
                            str(inbox_id).replace("-", "")[:12].upper()),
                    )
                else:
                    titles = [title for _code, title in self._permitted_reports(role)]
                    rows = [titles[index:index + 2] for index in range(0, len(titles), 2)]
                    rows.append(["گزارش‌های من", "بازگشت به منو"])
                    self.messaging.reply_customer_chat(token, chat_id,
                        "نوع گزارشی را که می‌خواهید به‌صورت دوره‌ای دریافت کنید انتخاب کنید:",
                        keyboard=rows)
            return True
        if session and session.get("step") == "awaiting_period":
            if normalized in ("بازه دلخواه", "بازه دلخواه زمانی"):
                self.messaging.reply_customer_chat(token, chat_id,
                    "تاریخ شروع و پایان را به شمسی و با این قالب بفرستید:\nاز ۱۴۰۵/۰۹/۰۱ تا ۱۴۰۵/۰۹/۱۰",
                    keyboard=[["گزارش‌های من"], ["بازگشت به منو", "قطع ارتباط"]])
                return True
            period = _period_for_choice(text)
            if period is None:
                try:
                    period = _parse_custom_period(text)
                except ValueError as exc:
                    self.messaging.reply_customer_chat(token, chat_id, str(exc),
                        keyboard=[["گزارش‌های من"], ["بازگشت به منو", "قطع ارتباط"]])
                    return True
            if period is None:
                if normalized in ("همه", "تمام سوابق", "بدون محدودیت زمانی"):
                    period = (None, None, "تمام سوابق")
                else:
                    sender_name = " ".join(filter(None, (
                        str(sender.get("first_name") or "").strip(),
                        str(sender.get("last_name") or "").strip(),
                    )))
                    inbox_id = None
                    if self.messaging._is_operator_inbox_candidate(text):
                        inbox_id = self.messaging._capture_operator_inbox_message(
                            "", chat_id, sender_id, sender_name, text, message=message,
                        )
                    if inbox_id:
                        self.messaging.reply_customer_chat(token, chat_id,
                            "پیام شما ثبت شد و برای پاسخ به مسئول فروشگاه ارسال شد. شناسه پیگیری: {}".format(
                                str(inbox_id).replace("-", "")[:12].upper()),
                            keyboard=[["گزارش‌های من"], ["بازگشت به منو", "قطع ارتباط"]])
                    else:
                        self.messaging.reply_customer_chat(token, chat_id,
                            "بازهٔ گزارش معتبر نیست. یکی از گزینه‌های صفحه یا «گزارش‌های من» را انتخاب کنید.",
                            keyboard=[["۷ روز اخیر", "ماه جاری"], ["ماه قبل", "بازه دلخواه"], ["تمام سوابق"],
                                      ["گزارش‌های من", "بازگشت به منو"], ["قطع ارتباط"]])
                    return True
            self._produce_summary(token, chat_id, contact, session, period)
            return True
        if session and session.get("step") == "awaiting_pdf" and normalized in ("دریافت pdf", "pdf", "ارسال pdf"):
            self._send_pdf(token, chat_id, session)
            return True
        if normalized in ("گزارش هفتگی", "فعال‌سازی گزارش هفتگی"):
            self._subscribe(token, chat_id, contact, "weekly")
            return True
        if normalized in ("گزارش ماهانه", "فعال‌سازی گزارش ماهانه"):
            self._subscribe(token, chat_id, contact, "monthly")
            return True
        if normalized in ("لغو گزارش دوره‌ای", "لغو گزارش دوره اي", "لغو اشتراک گزارش"):
            self.messaging.remove_customer_report_subscription(contact.get("party_id"), "")
            self.messaging.reply_customer_chat(token, chat_id, "ارسال دوره‌ای گزارش‌ها برای حساب شما لغو شد.",
                keyboard=[["گزارش‌های من"], ["قطع ارتباط"]])
            return True

        roles = self._permitted_roles(self.party_service.get_party(contact.get("party_id")) or {})
        selected_role = str(session.get("role_code") or "") if session else ""
        selected_report = None
        for role in roles:
            for code, title in self._permitted_reports(role):
                if normalized == _normalize_menu_text(title) or normalized == _normalize_menu_text(code):
                    selected_role, selected_report = role, code
                    break
            if selected_report:
                break
        if normalized.startswith("نقش ") or normalized.startswith("نقش:"):
            role_text = text.split(":", 1)[-1].strip() if ":" in text else text[4:].strip()
            for role, title in ROLE_TITLES.items():
                if _normalize_menu_text(role_text) == _normalize_menu_text(title) and role in roles:
                    self._show_role_menu(token, chat_id, contact, role)
                    return True
        if selected_report:
            self.messaging.save_customer_report_session(chat_id, contact.get("party_id"),
                selected_role, selected_report, "awaiting_period")
            self.messaging.reply_customer_chat(token, chat_id,
                "بازهٔ گزارش «{}» را انتخاب کنید. برای بازهٔ دلخواه، تاریخ شمسی را به شکل «از ۱۴۰۵/۰۹/۰۱ تا ۱۴۰۵/۰۹/۱۰» بفرستید.".format(
                    next((title for code, title in self._permitted_reports(selected_role) if code == selected_report), selected_report)),
                keyboard=[["۷ روز اخیر", "ماه جاری"], ["ماه قبل", "بازه دلخواه"], ["تمام سوابق"], ["گزارش‌های من", "بازگشت به منو"], ["قطع ارتباط"]])
            return True
        # When report feature is disabled, leave the original contact/approval flow intact;
        # the messaging layer will capture free-form text for the operator inbox.
        if not self._settings().get("enabled"):
            return False

        # An authorized linked customer can still send a free-form question or
        # complaint while the report menu is enabled. Previously the fallback
        # always re-opened the report menu and swallowed that message, so the
        # desktop operator never saw it. Keep recognized menu/report buttons in
        # the report flow, but put other messages in the durable operator inbox.
        if self.messaging._is_operator_inbox_candidate(text):
            sender_name = " ".join(filter(None, (
                str(sender.get("first_name") or "").strip(),
                str(sender.get("last_name") or "").strip(),
            )))
            inbox_id = self.messaging._capture_operator_inbox_message(
                "", chat_id, sender_id, sender_name, text, message=message,
            )
            if inbox_id:
                self.messaging.reply_customer_chat(
                    token, chat_id,
                    "پیام شما ثبت شد و برای پاسخ به مسئول فروشگاه ارسال شد. شناسه پیگیری: {}".format(
                        str(inbox_id).replace("-", "")[:12].upper()),
                )
                return True

        self._show_menu(token, chat_id, contact)
        return True

    def _show_menu(self, token, chat_id, contact):
        party = self.party_service.get_party(contact.get("party_id")) or {}
        roles = self._permitted_roles(party)
        if not self._settings().get("enabled"):
            self.messaging.reply_customer_chat(token, chat_id,
                "خدمت گزارش‌های مشتری در حال حاضر غیرفعال است. برای راهنمایی با مدیر فروشگاه تماس بگیرید.",
                keyboard=[["گزارش‌های من"], ["راهنما", "قطع ارتباط"]])
            return
        if not roles:
            self.messaging.reply_customer_chat(token, chat_id,
                "برای این حساب هیچ نقش یا گزارشی مجاز نشده است. با مدیر فروشگاه تماس بگیرید.",
                keyboard=[["گزارش‌های من"], ["راهنما", "قطع ارتباط"]])
            return
        if len(roles) == 1:
            self._show_role_menu(token, chat_id, contact, roles[0])
            return
        keyboard = [["نقش: " + ROLE_TITLES[role]] for role in roles]
        keyboard.extend([["گزارش‌های من"], ["راهنما", "قطع ارتباط"]])
        self.messaging.reply_customer_chat(token, chat_id,
            "سلام {}. چند نقش فعال برای حساب شما ثبت شده است؛ بخش موردنظر را انتخاب کنید:".format(
                party.get("display_name") or "مشتری گرامی"), keyboard=keyboard)

    def _show_role_menu(self, token, chat_id, contact, role, page=0):
        permitted = self._permitted_reports(role)
        if not permitted:
            self.messaging.reply_customer_chat(token, chat_id,
                "در حال حاضر گزارشی برای این نقش فعال نشده است.",
                keyboard=[["گزارش‌های من"], ["بازگشت به منو", "قطع ارتباط"]])
            return
        # Reply keyboards are rendered differently by Bale clients and may not
        # expose the bottom of a tall keyboard. Put navigation at the top and
        # present four enabled reports per page; no enabled option is silently
        # omitted, and the session retains the current page index.
        page_size = 4
        total_pages = max(1, (len(permitted) + page_size - 1) // page_size)
        try:
            page = int(page)
        except (TypeError, ValueError):
            page = 0
        page = max(0, min(page, total_pages - 1))
        first = page * page_size
        visible = permitted[first:first + page_size]
        keyboard = []
        if total_pages > 1:
            if page < total_pages - 1:
                keyboard.append(["گزارش‌های بعدی"])
            else:
                keyboard.append(["گزارش‌های قبلی"])
        for index in range(0, len(visible), 2):
            keyboard.append([item[1] for item in visible[index:index + 2]])
        settings = self._settings()
        schedule_buttons = []
        if permitted and settings.get("scheduled_enabled") and settings.get("weekly_enabled"):
            schedule_buttons.append("گزارش هفتگی")
        if permitted and settings.get("scheduled_enabled") and settings.get("monthly_enabled"):
            schedule_buttons.append("گزارش ماهانه")
        if schedule_buttons:
            keyboard.append(schedule_buttons)
            keyboard.append(["لغو گزارش دوره‌ای"])
        keyboard.append(["بازگشت به منو", "قطع ارتباط"])
        keyboard.append(["گزارش‌های من"])
        self.messaging.save_customer_report_session(
            chat_id, contact.get("party_id"), role, "", "menu_page" if total_pages > 1 else "menu",
            period_label=str(page),
        )
        message = "گزارش‌های مجاز شما در بخش «{}»:".format(ROLE_TITLES[role])
        if total_pages > 1:
            message += " صفحهٔ {} از {}؛ برای مشاهدهٔ سایر گزینه‌ها «گزارش‌های بعدی» یا «گزارش‌های قبلی» را بزنید.".format(
                to_persian_digits(str(page + 1)), to_persian_digits(str(total_pages)))
        self.messaging.reply_customer_chat(token, chat_id, message, keyboard=keyboard)

    def _produce_summary(self, token, chat_id, contact, session, period):
        role = session.get("role_code")
        report_code = session.get("report_code")
        party = self.party_service.get_party(contact.get("party_id")) or {}
        if role not in self._permitted_roles(party) or report_code not in dict(self._permitted_reports(role)):
            self.messaging.reply_customer_chat(token, chat_id,
                "دسترسی این گزارش تغییر کرده است. از منوی گزارش‌های من دوباره انتخاب کنید.",
                keyboard=[["گزارش‌های من"], ["قطع ارتباط"]])
            return
        start, end, label = period
        self.messaging.log_customer_report_request(contact.get("party_id"), chat_id, role, report_code,
            start or "", end or "", "started", "")
        try:
            summary = self._build_report(party, role, report_code, start, end, label)
            self.messaging.save_customer_report_session(chat_id, party.get("id"), role, report_code,
                "awaiting_pdf", start or "", end or "", label)
            self.messaging.update_customer_report_request(contact.get("party_id"), chat_id, role, report_code,
                start or "", end or "", "summary_sent", summary.get("title", ""))
            message_text = summary["text"]
            if len(message_text) > 3500:
                head = message_text.splitlines()[:5]
                kept = []
                used = sum(len(line) + 1 for line in head)
                for line in message_text.splitlines()[5:]:
                    if used + len(line) + 1 > 3200:
                        break
                    kept.append(line)
                    used += len(line) + 1
                message_text = "\n".join(head + kept + [
                    "", "خلاصهٔ پیام برای خوانایی محدود شده است؛ نسخهٔ کامل و جزئیات بیشتر در فایل PDF قابل دریافت است."
                ])
            self.messaging.reply_customer_chat(token, chat_id, message_text,
                keyboard=[["دریافت PDF"], ["گزارش‌های من", "قطع ارتباط"]])
        except Exception as exc:
            self.messaging.update_customer_report_request(contact.get("party_id"), chat_id, role, report_code,
                start or "", end or "", "failed", str(exc)[:500])
            self.messaging.reply_customer_chat(token, chat_id, "تولید گزارش انجام نشد. خطا ثبت شد؛ لطفاً بعداً دوباره تلاش کنید.",
                keyboard=[["گزارش‌های من"], ["قطع ارتباط"]])

    def _liquid_transaction(self, transaction):
        """Return cash/bank/card amount only; unpaid cheque components are excluded."""
        full = self.accounting.get_cash_transaction(transaction.get("id")) or transaction
        components = full.get("components") or ()
        liquid_types = ("cash", "bank_transfer", "card_terminal")
        if components:
            liquid_amount = sum(int(item.get("amount_minor") or 0) for item in components
                                if item.get("component_type") in liquid_types
                                and item.get("currency_code") == transaction.get("currency_code"))
            has_cheque = any(str(item.get("component_type") or "").startswith("cheque_")
                             for item in components)
            return liquid_amount, full, has_cheque
        if transaction.get("method_code") in liquid_types:
            return _amount(transaction, "amount_minor"), full, False
        return 0, full, False

    def _owner_payments_liquid(self, party_id, start, end):
        totals = dict((currency, 0) for currency in CURRENCIES)
        transactions = self.accounting.list_cash_transactions(
            transaction_type="payment", party_id=party_id, start_date=start, end_date=end, limit=5000)
        for item in transactions:
            if item.get("status") != "posted":
                continue
            liquid, full, has_cheque = self._liquid_transaction(item)
            if liquid <= 0 or has_cheque:
                # A mixed/cheque transaction is not counted as paid until its cheque lifecycle is resolved.
                continue
            for allocation in full.get("owner_allocations") or ():
                currency = allocation.get("currency_code") or item.get("currency_code") or "IRR"
                if currency in totals:
                    totals[currency] += int(allocation.get("amount_minor") or 0)
            if not (full.get("owner_allocations") or ()):
                for allocation in full.get("allocations") or ():
                    if allocation.get("allocation_type") == "cargo_owner_balance":
                        currency = allocation.get("currency_code") or item.get("currency_code") or "IRR"
                        if currency in totals:
                            totals[currency] += int(allocation.get("amount_minor") or 0)
        return totals

    def _owner_commission_entries_for_party(self, owner_party_id):
        """Return only that owner's consignment rows, with buyer identity removed."""
        owner_id = str(owner_party_id or "")
        try:
            source_rows = self.sales.list_owner_commission_entries(owner_party_id=owner_id)
        except Exception:
            return []
        safe_rows = []
        for raw in source_rows or ():
            item = dict(raw or {})
            if str(item.get("owner_party_id") or "") != owner_id:
                continue
            # The cargo-owner role is only entitled to its own consigned lots.
            if str(item.get("source_type_snapshot") or "") != "امانی":
                continue
            # Remove buyer linkage/name before the report renderer ever sees it.
            item.pop("customer_name_snapshot", None)
            item.pop("customer_party_id", None)
            safe_rows.append(item)
        return safe_rows

    def _build_report(self, party, role, code, start, end, period_label):
        lines = []
        note = "این گزارش فقط‌خواندنی است و هیچ تغییری در اسناد، موجودی یا ماندهٔ حساب ایجاد نمی‌کند."
        title_map = dict(REPORTS[role])
        title = title_map.get(code, "گزارش")
        add = lines.append
        if code == "statement":
            total_entries = 0
            for currency in CURRENCIES:
                # Load the ledger through the requested closing date so a selected
                # date range never resets the customer's actual opening balance.
                all_rows = self.accounting.get_party_statement(
                    party["id"], currency, start_date=None, end_date=end)
                period_rows = [row for row in all_rows
                               if (not start or _date_text(row.get("gregorian_date")) >= start)
                               and (not end or _date_text(row.get("gregorian_date")) <= end)]
                opening_rows = [row for row in all_rows
                                if start and _date_text(row.get("gregorian_date")) < start]
                opening = (_amount(opening_rows[-1], "running_net_debit_minor", "balance_after_minor")
                           if opening_rows else 0)
                closing = (_amount(all_rows[-1], "running_net_debit_minor", "balance_after_minor")
                           if all_rows else 0)
                debit = sum(_amount(row, "debit_minor") for row in period_rows)
                credit = sum(_amount(row, "credit_minor") for row in period_rows)
                total_entries += len(period_rows)
                currency_title = _currency_title(currency)
                add("{} | گردش بازه: {} ردیف | بدهکار: {} | بستانکار: {} | تغییر خالص: {}".format(
                    currency_title, len(period_rows), _money(debit, currency), _money(credit, currency),
                    _money(debit - credit, currency)))
                add("{} | مانده ابتدای بازه: {} | مانده پایان بازه: {}".format(
                    currency_title, _money(opening, currency), _money(closing, currency)))
            if not total_entries:
                add("در بازهٔ انتخاب‌شده گردش مالی قطعی ثبت نشده است؛ ماندهٔ پایان بازه همچنان از دفترکل محاسبه شده است.")
        elif code in ("sales_invoices", "purchase_invoices"):
            if code == "sales_invoices":
                docs = self.sales.list_invoices(status="تأییدشده", customer_party_id=party["id"])
                service, party_field = self.sales, "customer_party_id"
            else:
                docs = self.purchases.list_invoices(status="تأییدشده", supplier_party_id=party["id"])
                service, party_field = self.purchases, "supplier_party_id"
            docs = self._filter_period(docs, start, end)
            amount_total = {}
            for item in docs:
                currency = item.get("base_currency") or "IRR"
                amount_total[currency] = amount_total.get(currency, 0) + _amount(item, "final_amount_minor")
                add("فاکتور {} | {} | {}".format(item.get("document_no") or "—",
                    item.get("jalali_date") or "", _money(_amount(item, "final_amount_minor"), currency)))
                detail = service.get_invoice(item.get("id")) if hasattr(service, "get_invoice") else None
                for line in (detail or {}).get("lines") or ():
                    if code == "sales_invoices":
                        quantity = line.get("sale_quantity") or line.get("base_quantity") or "0"
                        unit = line.get("sale_unit_name_snapshot") or line.get("base_unit_name_snapshot") or ""
                    else:
                        quantity = line.get("purchase_quantity") or line.get("base_quantity") or "0"
                        unit = line.get("purchase_unit_name_snapshot") or line.get("base_unit_name_snapshot") or ""
                    add("  • {} | مقدار {} {} | مبلغ خالص {}".format(
                        line.get("product_name_snapshot") or "کالا", quantity, unit,
                        _money(_amount(line, "net_tax_basis_minor", "gross_minor"), currency)))
            add("تعداد فاکتورهای قطعی: {}".format(len(docs)))
            for currency, amount in sorted(amount_total.items()):
                add("جمع فاکتورها: {}".format(_money(amount, currency)))
            if not docs:
                add("فاکتور قطعی در این بازه ثبت نشده است.")
        elif code == "deliveries":
            invoices = self.sales.list_invoices(status="تأییدشده", customer_party_id=party["id"])
            invoices = self._filter_period(invoices, start, end)
            note_rows = self.sales.list_delivery_notes()
            notes_by_invoice = {}
            for note in note_rows:
                if str(note.get("customer_party_id") or "") == str(party["id"]):
                    notes_by_invoice.setdefault(str(note.get("sales_invoice_id") or ""), []).append(note)
            from decimal import Decimal
            for invoice in invoices:
                full_invoice = self.sales.get_invoice(invoice.get("id")) or invoice
                ordered = sum((Decimal(str(line.get("sale_quantity") or "0"))
                               for line in (full_invoice.get("lines") or ())), Decimal("0"))
                delivered = Decimal("0")
                for note in notes_by_invoice.get(str(invoice.get("id")), ()):
                    full_note = self.sales.get_delivery_note(note.get("id")) or note
                    delivered += sum((Decimal(str(line.get("delivered_sale_quantity") or "0"))
                                      for line in (full_note.get("lines") or ())), Decimal("0"))
                if delivered <= 0:
                    status = "تحویل ثبت نشده"
                elif ordered > 0 and delivered >= ordered:
                    status = "تحویل کامل"
                else:
                    status = "تحویل جزئی؛ مانده {}".format(ordered - delivered)
                add("فاکتور {} | {} | سفارش {} | تحویل {} | {}".format(
                    invoice.get("document_no") or "—", invoice.get("jalali_date") or "",
                    ordered, delivered, status))
            if not invoices:
                add("فاکتور فروش قطعی در این بازه ثبت نشده است.")
            note = "وضعیت بر اساس رسیدهای تحویل قطعی ثبت‌شده نمایش داده می‌شود؛ تحویل جزئی در جزئیات رسید مشخص است."
        elif code in ("cash_activity", "payments"):
            kind = "payment" if code == "payments" else None
            transactions = self.accounting.list_cash_transactions(transaction_type=kind, party_id=party["id"],
                start_date=start, end_date=end, limit=5000)
            transactions = [item for item in transactions if item.get("status") == "posted"]
            if code == "payments":
                transactions = [item for item in transactions if item.get("transaction_type") == "payment"]
            totals = {}
            for item in transactions:
                currency = item.get("currency_code") or "IRR"
                liquid_amount, full, has_cheque = self._liquid_transaction(item)
                if liquid_amount <= 0:
                    continue
                sign = "دریافت نقدی/بانکی قطعی" if item.get("transaction_type") == "receipt" else "پرداخت نقدی/بانکی قطعی"
                totals[(sign, currency)] = totals.get((sign, currency), 0) + liquid_amount
                line = "{} {} | {} | {}".format(sign, item.get("transaction_no") or "—",
                    item.get("jalali_date") or "", _money(liquid_amount, currency))
                if not has_cheque:
                    allocations = full.get("allocations") or ()
                    if allocations:
                        refs = ["{}: {}".format(row.get("document_no_snapshot") or "سند مرتبط",
                                _money(row.get("amount_minor"), row.get("currency_code") or currency))
                                for row in allocations]
                        line += " | تخصیص: " + "؛ ".join(refs)
                    unallocated = max(0, _amount(item, "amount_minor") - sum(
                        int(row.get("amount_minor") or 0) for row in allocations))
                    if unallocated:
                        line += " | تخصیص‌نیافته: {}".format(_money(unallocated, currency))
                elif has_cheque:
                    line += " | بخش تخصیص مختلط با چک، نیازمند تطبیق است"
                add(line)
            if not transactions:
                add("دریافت یا پرداخت قطعی در این بازه ثبت نشده است.")
            for (sign, currency), amount in sorted(totals.items()):
                add("جمع {}: {}".format(sign, _money(amount, currency)))
            note = "فقط اجزای نقدی، انتقال بانکی و کارت‌خوان از عملیات مالی قطعی نمایش داده شده‌اند؛ چک دریافت‌شده یا صادرشده تا زمان وصول/پاس‌شدن، وجه نقدی یا بانکی قطعی محسوب نشده است."
        elif code == "consignments":
            docs = self.consignment.list(status="تأییدشده", owner_party_id=party["id"])
            docs = self._filter_period(docs, start, end)
            for item in docs:
                full = self.consignment.get(item["id"]) or item
                line_count = len(full.get("lines") or ())
                add("محموله {} | {} | {} قلم".format(item.get("document_no") or "—",
                    item.get("jalali_date") or "", line_count))
            if not docs:
                add("محمولهٔ قطعی در این بازه ثبت نشده است.")
        elif code == "inventory":
            # Defense in depth for owner-facing reports: only the exact owner's
            # consignment sources may appear. Purchased/store-owned stock is
            # never rendered for a cargo-owner role, even if an old row has bad
            # ownership metadata in an unrelated field.
            owner_id = str(party.get("id") or "")
            rows = self.inventory.list_balances(
                owner_party_id=owner_id, source_type="امانی", include_zero=True)
            rows = [item for item in rows
                    if str(item.get("owner_party_id") or "") == owner_id
                    and str(item.get("source_type") or "") == "امانی"]
            sold_by_source = {}
            for entry in self._owner_commission_entries_for_party(party["id"]):
                source_id = str(entry.get("source_id") or "")
                if not source_id:
                    continue
                from decimal import Decimal
                totals = sold_by_source.setdefault(source_id, {
                    "sold_qty": Decimal("0"), "returned_qty": Decimal("0"), "net_sold_qty": Decimal("0"),
                })
                try:
                    totals["sold_qty"] += Decimal(str(entry.get("sold_base_quantity") or "0"))
                    totals["returned_qty"] = totals.get("returned_qty", Decimal("0")) + Decimal(str(entry.get("returned_base_quantity") or "0"))
                    totals["net_sold_qty"] = totals.get("net_sold_qty", Decimal("0")) + Decimal(str(entry.get("net_sold_base_quantity") or entry.get("sold_base_quantity") or "0"))
                except Exception:
                    pass
            by_source = {}
            for item in rows:
                source_id = str(item.get("id") or "")
                grouped = by_source.setdefault(source_id, {
                    "item": item, "balance": 0, "locations": [],
                })
                try:
                    from decimal import Decimal
                    grouped["balance"] += Decimal(str(item.get("balance") or "0"))
                except Exception:
                    pass
                place = "{} ({})".format(item.get("warehouse_name") or "انبار نامشخص",
                                        item.get("stock_state") or "قابل برداشت")
                if place not in grouped["locations"]:
                    grouped["locations"].append(place)
            for source_id, grouped in by_source.items():
                item = grouped["item"]
                sales_totals = sold_by_source.get(source_id, {})
                opening = item.get("opening_quantity") or "0"
                cargo_mark = str(item.get("cargo_mark") or "—").strip()
                if "موجودی فروشگاه" in cargo_mark:
                    cargo_mark = "—"
                add("{} | علامت بار {} | درجه {}".format(
                    item.get("product_name") or "کالا", cargo_mark,
                    item.get("grade") or "—"))
                add("  مقدار اولیه {} {} | فروش {} {} | عودت از فروش {} {} | فروش خالص {} {} | مانده فعلی {} {}".format(
                    opening, item.get("base_unit_name") or "",
                    sales_totals.get("sold_qty", 0), item.get("base_unit_name") or "",
                    sales_totals.get("returned_qty", 0), item.get("base_unit_name") or "",
                    sales_totals.get("net_sold_qty", 0), item.get("base_unit_name") or "",
                    grouped["balance"], item.get("base_unit_name") or ""))
                add("  محل نگهداری: {}".format("؛ ".join(grouped["locations"])))
            if not rows:
                add("موجودی یا منبع موجودی ثبت‌شده‌ای برای این صاحب بار پیدا نشد.")
            note = ("این گزارش فقط منابع امانی ثبت‌شده به نام همین صاحب بار را نشان می‌دهد. "
                    "ماندهٔ فعلی از دفتر موجودی خوانده می‌شود و ممکن است به‌دلیل انتقال، اصلاح یا عودت محموله با تفاضل ساده برابر نباشد.")
        elif code in ("owner_sales", "settlement"):
            entries = self._owner_commission_entries_for_party(party["id"])
            entries = self._filter_period(entries, start, end, date_key="invoice_gregorian_date")
            earned = {}
            for item in entries:
                currency = item.get("currency") or item.get("currency_code") or "IRR"
                earned[currency] = earned.get(currency, 0) + _amount(item, "net_owner_payable_minor", "owner_payable_minor")
                add("فاکتور {} | {} | کالای {} | مقدار فروش خالص {} | برگشتی {} | فروش خالص {} | سهم محاسبه‌شده {}".format(
                    item.get("invoice_no_snapshot") or "—", item.get("invoice_jalali_date") or "",
                    item.get("product_name_snapshot") or "کالا",
                    item.get("net_sold_base_quantity") or item.get("sold_base_quantity") or "0",
                    item.get("returned_base_quantity") or "0",
                    _money(_amount(item, "net_allocated_net_sale_minor", "allocated_net_sale_minor"), currency),
                    _money(_amount(item, "net_owner_payable_minor", "owner_payable_minor"), currency)))
            costs_by_currency = dict((currency, 0) for currency in CURRENCIES)
            for currency in CURRENCIES:
                cost_data = self.accounting.get_owner_cost_deduction_totals(party["id"], currency, end)
                for detail in cost_data.get("details") or ():
                    cost_date = _date_text(detail.get("posting_date"))
                    if start and cost_date and cost_date < start:
                        continue
                    costs_by_currency[currency] += int(detail.get("amount_minor") or 0)
            paid_by_currency = self._owner_payments_liquid(party["id"], start, end)
            # Do not fetch or disclose full invoice/customer receipt totals to a
            # cargo owner. Such receipts can include amounts unrelated to the
            # owner's cargo (including store-owned items). Only this owner's
            # calculated share, attributable costs and payments remain visible.
            for currency in sorted(set(earned) | set(costs_by_currency) | set(paid_by_currency)):
                net_after_costs = earned.get(currency, 0) - costs_by_currency.get(currency, 0)
                currency_title = _currency_title(currency)
                add("{} — سهم محاسبه‌شده: {} | هزینه‌های قابل انتساب: {} | پس از کسر هزینه: {}".format(
                    currency_title, _money(earned.get(currency, 0), currency),
                    _money(costs_by_currency.get(currency, 0), currency), _money(net_after_costs, currency)))
                add("{} — پرداخت تخصیص‌یافته و قطعی به صاحب بار: {}".format(
                    currency_title, _money(paid_by_currency.get(currency, 0), currency)))
            if not entries:
                add("فروش مرتبط با سهم صاحب بار در این بازه ثبت نشده است.")
            if code in ("owner_sales", "settlement"):
                note = ("این گزارش فقط سهم و پرداخت‌های مربوط به همین صاحب بار را نشان می‌دهد؛ "
                        "جمع کل دریافتی فاکتورهای فروش و اطلاعات سایر طرف‌حساب‌ها در گزارش صاحب بار نمایش داده نمی‌شود. "
                        "چک وصول‌نشده و دریافت تخصیص‌نیافته وجه قطعی محسوب نمی‌شود.")
                if code == "settlement":
                    note += (" سهم محاسبه‌شده، هزینه‌های قابل انتساب و پرداخت‌های قطعی تخصیص‌یافته به همین صاحب بار جداگانه نمایش داده شده‌اند. "
                             "ماندهٔ حاصل به‌تنهایی مبلغ قابل پرداخت نیست؛ برگشت‌ها و هزینه‌های مالک باید نیز تطبیق شوند. "
                             "تا تکمیل تطبیق اسناد، سامانه مبلغ قطعی قابل پرداخت اعلام نمی‌کند.")
        elif code in ("returns", "sales_returns"):
            if code == "returns":
                rows = [item for item in self.consignment.list_returns(owner_party_id=party["id"])
                        if item.get("status") == "تأییدشده"]
                rows = self._filter_period(rows, start, end)
                for item in rows:
                    # Free-form notes/reasons can accidentally include a buyer's
                    # name or shop-internal information. Owner-facing Bale reports
                    # show the formal return facts only, not internal descriptions.
                    add("عودت محموله {} | {} | وضعیت: قطعی".format(
                        item.get("document_no") or "—", item.get("jalali_date") or ""))
                    for line in item.get("lines") or ():
                        cargo_mark = str(line.get("cargo_mark_snapshot") or "—").strip()
                        if "موجودی فروشگاه" in cargo_mark:
                            cargo_mark = "—"
                        add("  • {} | علامت بار {} | مقدار عودت {} {}".format(
                            line.get("product_name_snapshot") or "کالا",
                            cargo_mark,
                            line.get("returned_delivery_quantity") or line.get("returned_base_quantity") or "0",
                            line.get("delivery_unit_name_snapshot") or line.get("base_unit_name_snapshot") or ""))
            else:
                rows = [item for item in self.sales.list_returns() if
                        str(item.get("customer_party_id") or "") == str(party["id"])
                        and item.get("status") == "تأییدشده"]
                rows = self._filter_period(rows, start, end)
                for item in rows:
                    add("برگشت از فروش {} | {} | {}".format(item.get("document_no") or "—",
                        item.get("jalali_date") or "", item.get("reason") or "بدون توضیح"))
                    detail = self.sales.get_return(item.get("id")) if hasattr(self.sales, "get_return") else None
                    for line in (detail or {}).get("lines") or ():
                        add("  • {} | مقدار برگشت {} {}".format(
                            line.get("product_name_snapshot") or "کالا",
                            line.get("returned_sale_quantity") or line.get("returned_base_quantity") or "0",
                            line.get("sale_unit_name_snapshot") or line.get("base_unit_name_snapshot") or ""))
            if not rows:
                add("سند عودت قطعی در این بازه ثبت نشده است.")
        elif code == "documents":
            if role == "cargo_owner":
                docs = self.consignment.list(status="تأییدشده", owner_party_id=party["id"])
            elif role == "customer":
                docs = self.sales.list_invoices(status="تأییدشده", customer_party_id=party["id"])
            else:
                docs = self.purchases.list_invoices(status="تأییدشده", supplier_party_id=party["id"])
            docs = self._filter_period(docs, start, end)
            for item in docs:
                add("{} | {} | {}".format(item.get("document_no") or "—",
                    item.get("jalali_date") or "", item.get("status") or "قطعی"))
            add("تعداد اسناد قطعی مجاز: {}".format(len(docs)))
            if not docs:
                add("سند قطعی مجازی در این بازه ثبت نشده است.")
        else:
            add("گزارش در این نسخه پشتیبانی نمی‌شود.")
        if not lines:
            lines = ["موردی برای نمایش پیدا نشد."]
        # Last-pass guard: no Bale customer-facing summary/PDF should expose the
        # internal IRR/IRT codes, including values inherited from legacy records.
        lines = [_localize_currency_codes(line) for line in lines]
        note = _localize_currency_codes(note)
        title = _localize_currency_codes(title)
        period_label = _localize_currency_codes(period_label)
        text = "گروه تجاری الماس | رسم کاسبی\n{}\nشخص: {}\nنقش: {}\nبازه: {}\n\n{}\n\n{}".format(
            title, party.get("display_name") or "طرف حساب", ROLE_TITLES[role], period_label,
            "\n".join(lines), note)
        text = _localize_currency_codes(text)
        return {"title": title, "lines": lines, "note": note, "text": text,
                "period_label": period_label, "start": start, "end": end}

    @staticmethod
    def _filter_period(rows, start, end, date_key="gregorian_date"):
        result = []
        for row in rows or ():
            value = _date_text(row.get(date_key) or row.get("document_date"))
            if start and value and value < start:
                continue
            if end and value and value > end:
                continue
            result.append(row)
        return result

    def _send_pdf(self, token, chat_id, session):
        contact = self.messaging.customer_contact_for_chat(chat_id)
        if not contact or str(contact.get("party_id") or "") != str(session.get("party_id") or ""):
            self.messaging.reply_customer_chat(token, chat_id, "اتصال حساب تغییر کرده است؛ برای امنیت، دوباره شمارهٔ خود را متصل کنید.",
                keyboard=[["گزارش‌های من"], ["قطع ارتباط"]])
            return
        party = self.party_service.get_party(session.get("party_id")) or {}
        if not party or not self._contact_is_current(contact):
            self.messaging.reply_customer_chat(token, chat_id, "اعتبار اتصال حساب تغییر کرده است؛ گزارش ارسال نشد.",
                keyboard=[["گزارش‌های من"], ["قطع ارتباط"]])
            return
        role = session.get("role_code")
        code = session.get("report_code")
        if role not in self._permitted_roles(party) or code not in dict(self._permitted_reports(role)):
            self.messaging.reply_customer_chat(token, chat_id, "مجوز این گزارش دیگر فعال نیست.",
                keyboard=[["گزارش‌های من"], ["قطع ارتباط"]])
            return
        try:
            start, end = session.get("start_date") or None, session.get("end_date") or None
            summary = self._build_report(party, role, code, start, end, session.get("period_label") or "تمام سوابق")
            path = self._render_pdf(summary, party, role)
            try:
                result = self.messaging.send_document_to_party(party, path,
                    caption="گزارش «{}» — {}".format(summary["title"], session.get("period_label") or "تمام سوابق"),
                    category="customer_self_service", actor="bale_customer")
            finally:
                try:
                    path.unlink()
                except OSError:
                    pass
            self.messaging.update_customer_report_request(party["id"], chat_id, role, code,
                start or "", end or "", "pdf_sent", str(result.get("id") or ""))
            self.messaging.reply_customer_chat(token, chat_id, "فایل PDF گزارش برای حساب متصل شما ارسال شد.",
                keyboard=[["گزارش‌های من"], ["قطع ارتباط"]])
        except Exception as exc:
            self.messaging.update_customer_report_request(party.get("id"), chat_id, role, code,
                session.get("start_date") or "", session.get("end_date") or "", "pdf_failed", str(exc)[:500])
            self.messaging.reply_customer_chat(token, chat_id,
                "ساخت یا ارسال PDF انجام نشد؛ نتیجه در سوابق ثبت شد. می‌توانید خلاصه را همین‌جا مشاهده کنید.",
                keyboard=[["گزارش‌های من"], ["قطع ارتباط"]])

    def _render_pdf(self, summary, party, role):
        self.storage_directory.mkdir(parents=True, exist_ok=True)
        base = "bale_report_{}".format(uuid.uuid4().hex)
        html_path = self.storage_directory / (base + ".html")
        pdf_path = self.storage_directory / (base + ".pdf")
        body_rows = "".join("<tr><td>{}</td></tr>".format(html.escape(str(line))) for line in summary["lines"])
        # Escape CSS braces because this template is formatted with str.format.
        # The previous single braces made Python interpret @page{size:A4...}
        # as a replacement field and raise KeyError('size') for every PDF export.
        document = """<!doctype html><html lang="fa"><head><meta charset="utf-8"><style>
        @page{{size:A4;margin:18mm}}body{{font-family:Vazirmatn,Tahoma,sans-serif;direction:rtl;text-align:right;color:#1f2937}}
        h1{{font-size:20px;color:#0f2747;border-bottom:2px solid #14a89a;padding-bottom:10px}}
        .meta{{background:#f2f6fa;padding:12px;border-radius:8px;line-height:2}}
        table{{width:100%;border-collapse:collapse;margin-top:16px}}td{{border-bottom:1px solid #d9e2ec;padding:9px;line-height:1.8}}
        footer{{margin-top:22px;color:#64748b;font-size:10px;line-height:1.8}}
        </style></head><body><h1>{}</h1><div class='meta'>شخص: {}<br>نقش: {}<br>بازه: {}</div>
        <table>{}</table><footer>{}</footer></body></html>""".format(
            html.escape(summary["title"]), html.escape(str(party.get("display_name") or "")),
            html.escape(ROLE_TITLES.get(role, role)), html.escape(summary.get("period_label") or ""),
            body_rows, html.escape(summary.get("note") or ""))
        html_path.write_text(document, encoding="utf-8")
        succeeded = False
        try:
            from rasme_kasebi_persian.ui.local_printing import render_html_to_pdf
            render_html_to_pdf(str(html_path), str(pdf_path), timeout=90)
            if not pdf_path.is_file() or pdf_path.stat().st_size < 500:
                raise RuntimeError("فایل PDF معتبر تولید نشد.")
            succeeded = True
            return pdf_path
        finally:
            try:
                html_path.unlink()
            except OSError:
                pass
            if not succeeded:
                try:
                    pdf_path.unlink()
                except OSError:
                    pass

    def _subscribe(self, token, chat_id, contact, period, report_code=None):
        settings = self._settings()
        enabled_key = "weekly_enabled" if period == "weekly" else "monthly_enabled"
        if not settings.get("enabled") or not settings.get("scheduled_enabled") or not settings.get(enabled_key):
            self.messaging.reply_customer_chat(token, chat_id, "ارسال دوره‌ای گزارش در حال حاضر توسط مدیر فروشگاه فعال نشده است.",
                keyboard=[["گزارش‌های من"], ["بازگشت به منو", "قطع ارتباط"]])
            return
        party = self.party_service.get_party(contact.get("party_id")) or {}
        roles = self._permitted_roles(party)
        session = self.messaging.get_customer_report_session(chat_id)
        role = (session or {}).get("role_code")
        if role not in roles:
            if len(roles) == 1:
                role = roles[0]
            else:
                self._show_menu(token, chat_id, contact)
                return
        permitted = dict(self._permitted_reports(role))
        if not report_code:
            if not permitted:
                self.messaging.reply_customer_chat(token, chat_id, "برای این نقش گزارشی جهت ارسال دوره‌ای مجاز نشده است.",
                    keyboard=[["گزارش‌های من"], ["بازگشت به منو", "قطع ارتباط"]])
                return
            self.messaging.save_customer_report_session(
                chat_id, party.get("id"), role, "", "awaiting_schedule_report_" + period)
            titles = list(permitted.values())
            rows = [titles[index:index + 2] for index in range(0, len(titles), 2)]
            rows.extend([["گزارش‌های من", "بازگشت به منو"], ["قطع ارتباط"]])
            self.messaging.reply_customer_chat(token, chat_id,
                "کدام گزارش را می‌خواهید به‌صورت {} دریافت کنید؟".format("هفتگی" if period == "weekly" else "ماهانه"),
                keyboard=rows)
            return
        if report_code not in permitted:
            self.messaging.reply_customer_chat(token, chat_id, "مجوز این گزارش برای ارسال دوره‌ای فعال نیست.",
                keyboard=[["گزارش‌های من"], ["بازگشت به منو", "قطع ارتباط"]])
            return
        self.messaging.save_customer_report_subscription(party.get("id"), chat_id, role, period, report_code)
        title = "هفتگی" if period == "weekly" else "ماهانه"
        self.messaging.reply_customer_chat(token, chat_id,
            "درخواست ارسال {} گزارش «{}» ثبت شد. با انتخاب «لغو گزارش دوره‌ای» هر زمان می‌توانید رضایت خود را پس بگیرید.".format(
                title, permitted[report_code]),
            keyboard=[["گزارش‌های من"], ["لغو گزارش دوره‌ای", "قطع ارتباط"]])

    def process_due_schedules(self):
        """Deliver scheduled reports once across all UI/background processes."""
        lock_path = str(self.messaging.database_path) + ".scheduled_reports.lock"
        process_lock = _acquire_process_file_lock(lock_path)
        if process_lock is None:
            return 0
        try:
            return self._process_due_schedules_locked()
        finally:
            _release_process_file_lock(process_lock)

    def _process_due_schedules_locked(self):
        settings = self._settings()
        if not settings.get("enabled") or not settings.get("scheduled_enabled"):
            return 0
        delivered = 0
        now = datetime.now()
        for sub in self.messaging.list_customer_report_subscriptions(active_only=True):
            enabled_key = "weekly_enabled" if sub.get("period") == "weekly" else "monthly_enabled"
            if not settings.get(enabled_key):
                continue
            if not sub.get("last_sent_at"):
                continue
            try:
                last = datetime.fromisoformat(str(sub["last_sent_at"]).replace("Z", "+00:00")).replace(tzinfo=None)
            except Exception:
                continue
            interval_days = 7 if sub.get("period") == "weekly" else 30
            if now - last < timedelta(days=interval_days):
                continue
            contact = self.messaging.customer_contact_for_chat(sub.get("chat_id"))
            if not contact or str(contact.get("party_id") or "") != str(sub.get("party_id") or ""):
                self.messaging.remove_customer_report_subscription(sub.get("party_id"), sub.get("role_code"))
                continue
            party = self.party_service.get_party(sub.get("party_id")) or {}
            report_code = str(sub.get("report_code") or "statement")
            if (not self._contact_is_current(contact)
                    or sub.get("role_code") not in self._permitted_roles(party)
                    or report_code not in dict(self._permitted_reports(sub.get("role_code")))):
                # A changed phone or deactivated/ambiguous party must revoke
                # scheduled delivery before any text or PDF is sent.
                self.messaging.remove_customer_report_subscription(sub.get("party_id"), sub.get("role_code"))
                continue
            end = date.today()
            start = end - timedelta(days=6 if sub.get("period") == "weekly" else 29)
            try:
                summary = self._build_report(party, sub.get("role_code"), report_code,
                    start.isoformat(), end.isoformat(), "{} روز اخیر".format(interval_days))
                token = self.messaging.current_bot_token()
                self.messaging.reply_customer_chat(token, sub["chat_id"],
                    "گزارش دوره‌ای شما:\n" + summary["text"])
                pdf_path = self._render_pdf(summary, party, sub.get("role_code"))
                try:
                    self.messaging.send_document_to_party(party, pdf_path,
                        caption="گزارش دوره‌ای «{}» — {}".format(
                            summary.get("title") or "گزارش", summary.get("period_label") or ""),
                        category="customer_scheduled_report", actor="bale_customer")
                finally:
                    try:
                        pdf_path.unlink()
                    except OSError:
                        pass
                self.messaging.log_customer_report_request(party.get("id"), sub.get("chat_id"),
                    sub.get("role_code"), report_code, start.isoformat(), end.isoformat(), "scheduled_sent", "")
                self.messaging.mark_customer_report_subscription_sent(sub["id"])
                delivered += 1
            except Exception:
                self.messaging.log_customer_report_request(party.get("id"), sub.get("chat_id"),
                    sub.get("role_code"), report_code, start.isoformat(), end.isoformat(), "scheduled_failed", "")
        return delivered
