# -*- coding: utf-8 -*-
"""Self-service menu for authenticated customer-club Bale contacts.

The handler exposes only the current linked customer's own points ledger,
enabled targets, rewards, and benefit-wallet balances. After explicit inline
confirmation it may redeem an active reward in the append-only club points
ledger; it never writes to accounting or sales databases.
"""
from __future__ import print_function

from datetime import date
from decimal import Decimal, InvalidOperation

from rasme_shared_core.messaging import normalize_phone
from rasme_shared_core.customer_club_targets import CustomerClubTargetsStore, TARGET_PERIODS
from rasme_shared_core.persian_text import rtl_money_text, to_persian_digits
from rasme_kasebi_persian.core.jalali import gregorian_to_jalali, jalali_to_gregorian
from rasme_kasebi_persian.ui.customer_club_screen import (
    CustomerClubPointsLedgerStore, CustomerClubPolicyStore,
)


MAIN_MENU = (
    ("💎 امتیاز من", "🎯 هدف‌های من"),
    ("🎁 هدایا", "💳 اعتبار من"),
    ("📜 گردش امتیاز", "🏠 منوی اصلی"),
)

# These six decorated labels are the only built-in menu actions. Legacy inline
# callbacks remain supported, while the visible menu now uses a reply keyboard.
BUTTON_ACTIONS = {
    "💎 امتیاز من": "points",
    "🎯 هدف‌های من": "targets",
    "🎁 هدایا": "gifts",
    "💳 اعتبار من": "wallets",
    "📜 گردش امتیاز": "history",
    "🏠 منوی اصلی": "menu",
}
CALLBACK_ACTIONS = {value: key for key, value in BUTTON_ACTIONS.items()}

# Aliases support older Bale clients and users typing the same menu label
# without its decorative emoji. Arbitrary messages are handled separately.
TEXT_ACTION_ALIASES = {
    "امتیاز من": "points",
    "هدف های من": "targets",
    "هدیه ها": "gifts",
    "هدایا": "gifts",
    "اعتبار من": "wallets",
    "گردش امتیاز": "history",
    "منوی اصلی": "menu",
    "گزارشهای من": "reports",
    "گزارش های من": "reports",
    "گزارش من": "reports",
    "منوی گزارش": "reports",
    "منوی گزارش ها": "reports",
}

PERIOD_TITLES = {
    "jalali_month_current": "ماه شمسی جاری",
    "jalali_month_previous": "ماه شمسی قبل",
    "jalali_quarter_current": "سه‌ماههٔ شمسی جاری",
    "jalali_year_current": "سال شمسی جاری",
    "all_time": "تمام سوابق",
}

TYPE_TITLES = {
    "sales_reconciliation": "امتیاز فروش",
    "settlement_reconciliation": "تأیید امتیازهای تسویه‌شده",
    "points_redemption": "تبدیل امتیاز",
    "points_redeemed": "مصرف امتیاز",
    "points_redemption_reversal": "برگشت تبدیل امتیاز",
    "points_expired": "انقضای امتیاز",
    "reward_redemption": "دریافت هدیه",
    "manual_adjustment": "اصلاح امتیاز",
    "benefit_spent": "مصرف اعتبار",
    "benefit_reversal": "برگشت اعتبار",
    "benefit_spend_reversal": "بازگشت اعتبار مصرف‌شده",
}

DIGIT_TABLE = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
ARABIC_LETTER_TABLE = str.maketrans({
    "ي": "ی", "ى": "ی", "ك": "ک", "ة": "ه", "ۀ": "ه",
    "ـ": "", "‌": " ", "\u00a0": " ", "\u202f": " ",
    "\u200e": "", "\u200f": "", "\u202a": "", "\u202b": "",
    "\u202c": "", "\u2066": "", "\u2067": "", "\u2068": "", "\u2069": "",
})


def _normalize_menu_text(value):
    text = str(value or "").translate(ARABIC_LETTER_TABLE).translate(DIGIT_TABLE).casefold()
    return " ".join(text.split())


def _fa_int(value):
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        number = 0
    return to_persian_digits("{:,}".format(number).replace(",", "٬"))


def _currency_name(currency):
    return {"IRR": "ریال", "IRT": "تومان"}.get(str(currency or "").upper(), str(currency or "تومان"))


def _money(amount, currency="IRT"):
    try:
        amount = int(Decimal(str(amount or 0)))
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        amount = 0
    return rtl_money_text(_fa_int(amount), _currency_name(currency))


def _format_decimal(value):
    try:
        number = Decimal(str(value or "0"))
    except (InvalidOperation, TypeError, ValueError):
        number = Decimal("0")
    rendered = format(number, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return to_persian_digits(rendered.replace(".", "٫"))


def _period_bounds(period_key, today=None):
    """Use the same Jalali month/quarter/year boundaries as the target screen."""
    today = today or date.today()
    if period_key not in TARGET_PERIODS:
        raise ValueError("بازهٔ هدف معتبر نیست.")
    jy, jm, _jd = gregorian_to_jalali(today)
    if period_key == "all_time":
        return None, None
    if period_key == "jalali_month_current":
        sy, sm = jy, jm
        ey, em = (jy + 1, 1) if jm == 12 else (jy, jm + 1)
    elif period_key == "jalali_month_previous":
        sy, sm = (jy - 1, 12) if jm == 1 else (jy, jm - 1)
        ey, em = jy, jm
    elif period_key == "jalali_quarter_current":
        sy, sm = jy, ((jm - 1) // 3) * 3 + 1
        ey, em = (jy + 1, 1) if sm == 10 else (jy, sm + 3)
    else:
        sy, sm, ey, em = jy, 1, jy + 1, 1
    return jalali_to_gregorian(sy, sm, 1).isoformat(), jalali_to_gregorian(ey, em, 1).isoformat()


def _date_in_period(value, start, end):
    text = str(value or "")[:10]
    return bool(text) and (not start or text >= start) and (not end or text < end)


def _jalali_date(value):
    text = str(value or "")[:10]
    try:
        parsed = date.fromisoformat(text)
        jy, jm, jd = gregorian_to_jalali(parsed)
        return to_persian_digits("{:04d}/{:02d}/{:02d}".format(jy, jm, jd))
    except (TypeError, ValueError):
        return to_persian_digits(text or "—")


class CustomerClubSelfService(object):
    """Authorized self-service and reward-redemption handler for the club bot."""

    def __init__(self, data_directory, messaging_service, party_service, sales_service,
                 report_handler=None, accounting_service=None, actor_user_id="system"):
        self.data_directory = str(data_directory or "")
        self.messaging = messaging_service
        self.party_service = party_service
        self.sales_service = sales_service
        self.report_handler = report_handler
        self.accounting_service = accounting_service
        self.actor_user_id = str(actor_user_id or "system")
        self.points_store = CustomerClubPointsLedgerStore(self.data_directory)
        self.policy_store = CustomerClubPolicyStore(self.data_directory)
        self.targets_store = CustomerClubTargetsStore(self.data_directory)

    def _contact_for_chat(self, chat_id):
        wanted = str(chat_id or "").strip()
        if not wanted:
            return None
        try:
            contacts = self.messaging.list_contacts()
        except Exception:
            return None
        matches = [dict(item) for item in (contacts or ())
                   if str((item or {}).get("chat_id") or "").strip() == wanted]
        if len(matches) != 1:
            return None
        return matches[0]

    def _authorized_party(self, chat_id):
        """Require exact private-chat binding, active party, customer role, and current phone."""
        contact = self._contact_for_chat(chat_id)
        if not contact:
            return None
        party_id = str(contact.get("party_id") or "").strip()
        phone = normalize_phone(contact.get("phone"))
        if not party_id or not phone:
            return None
        try:
            party = self.party_service.get_party(party_id)
            if not party or not int(party.get("is_active", 1) or 0):
                return None
            roles = tuple(party.get("roles") or ())
            if "customer" not in roles or normalize_phone(party.get("mobile")) != phone:
                return None
            # Match the main customer-report security policy: a phone must be
            # unique across all active party roles, not only among customers.
            same_phone = self.party_service.list_parties(role="", status="فعال")
            same_phone_rows = [item for item in (same_phone or ())
                               if normalize_phone((item or {}).get("mobile")) == phone]
            if len(same_phone_rows) != 1 or str(same_phone_rows[0].get("id") or "") != party_id:
                return None
            # A contact's chat ID is the authenticated identity; never fall back to
            # a display name, Telegram/Bale username, or phone-only lookup.
            return dict(party)
        except Exception:
            return None

    @staticmethod
    def _inline_menu_markup():
        """Return the legacy inline menu for messages already sent to users."""
        return {"inline_keyboard": [
            [{"text": label, "callback_data": "rkclub|{}".format(BUTTON_ACTIONS[label])
              } for label in row]
            for row in MAIN_MENU
        ]}

    @staticmethod
    def _main_menu_markup():
        """Persistent reply keyboard, matching the notification bot's menu style."""
        return {
            "keyboard": [[{"text": label} for label in row] for row in MAIN_MENU],
            "resize_keyboard": True,
            "one_time_keyboard": False,
        }

    @staticmethod
    def _text_menu_action(text):
        normalized = _normalize_menu_text(text)
        for label, action in BUTTON_ACTIONS.items():
            if _normalize_menu_text(label) == normalized:
                return action
        return TEXT_ACTION_ALIASES.get(normalized, "")

    @staticmethod
    def _return_to_menu_markup():
        """Return a single, clear navigation button for informational replies."""
        return {"inline_keyboard": [[{
            "text": "🏠 بازگشت به منوی اصلی",
            "callback_data": "rkclub|menu",
        }]]}

    def _reply(self, token, chat_id, text, menu=True, reply_markup=None):
        """Send the persistent main menu or explicit inline reward actions.

        Free-form linked-customer messages are routed by ``handle_message`` to
        the separately stored operator inbox.
        """
        payload = {"chat_id": str(chat_id), "text": str(text or "")}
        callback_context = getattr(self, "_callback_context", None)
        if menu:
            # Keep the notification-bot-style reply keyboard visible by default;
            # reward selection/confirmation may explicitly supply inline buttons.
            menu_markup = reply_markup or self._main_menu_markup()
            if isinstance(menu_markup, dict) and "keyboard" in menu_markup:
                # Reply keyboards are only supported on sendMessage, not as the
                # inline markup of an edited callback message. Clear stale legacy
                # inline buttons if possible, then send a new keyboard message.
                if callback_context and str(callback_context.get("chat_id") or "") == str(chat_id):
                    message_id = callback_context.get("message_id")
                    if message_id not in (None, ""):
                        try:
                            self.messaging._call(token, "editMessageReplyMarkup", {
                                "chat_id": str(chat_id), "message_id": message_id,
                                "reply_markup": {"inline_keyboard": []},
                            })
                        except Exception:
                            pass
                payload["reply_markup"] = menu_markup
                self.messaging._call(token, "sendMessage", payload)
                return True
            if callback_context and str(callback_context.get("chat_id") or "") == str(chat_id):
                message_id = callback_context.get("message_id")
                if message_id not in (None, ""):
                    payload["message_id"] = message_id
                    payload["reply_markup"] = menu_markup
                    try:
                        self.messaging._call(token, "editMessageText", payload)
                        return True
                    except Exception as exc:
                        # Bale may reject a no-op edit when the user presses the
                        # currently displayed menu button. The current menu still works.
                        if "not modified" in str(exc).casefold():
                            return True
                    payload.pop("message_id", None)
                    # If editing an older reply-keyboard message fails, send a new
                    # message with the same actionable inline buttons. Stripping
                    # reply_markup here made reward selection look visible in text
                    # but left customers with no selectable button.
                payload["reply_markup"] = menu_markup
                self.messaging._call(token, "sendMessage", payload)
                return True

            # Send selectable rewards/confirmation as a complete inline-keyboard
            # message. Do not rely on an editMessageReplyMarkup call after first
            # removing the persistent keyboard; some Bale clients reject that edit.
            payload["reply_markup"] = menu_markup
            self.messaging._call(token, "sendMessage", payload)
            return True
        self.messaging._call(token, "sendMessage", payload)
        return True

    def show_main_menu(self, chat_id, token, party=None):
        party = party or self._authorized_party(chat_id)
        if not party:
            self.messaging.reply_customer_chat(
                token, chat_id,
                "اتصال باشگاه برای این گفتگو فعال نیست یا نیاز به بررسی فروشگاه دارد. لطفاً از فروشگاه بخواه اتصال ربات را بررسی کند.",
            )
            return False
        name = str(party.get("display_name") or "دوست عزیز").strip() or "دوست عزیز"
        text = (
            "سلام {} عزیز!\n"
            "به باشگاه مشتریان رسم کاسبی خوش اومدی. از منوی زیر یکی از بخش‌ها رو انتخاب کن.\n"
            "این منو فقط اطلاعات مربوط به پروندهٔ متصل‌شدهٔ خودت رو نشون می‌ده."
        ).format(name)
        self._reply(token, chat_id, text, menu=True, reply_markup=self._main_menu_markup())
        return True

    def on_contact_linked(self, phone, chat_id, token):
        return self.show_main_menu(chat_id, token)

    def on_existing_contact_reaffirmed(self, phone, chat_id, token):
        return self.show_main_menu(chat_id, token)

    def on_contact_admin_bound(self, phone, party_id):
        try:
            wanted = normalize_phone(phone)
            for item in self.messaging.list_contacts():
                if normalize_phone((item or {}).get("phone")) == wanted and str(item.get("party_id") or "") == str(party_id or ""):
                    chat_id = str(item.get("chat_id") or "")
                    if chat_id and self._authorized_party(chat_id):
                        with self.messaging._lock, self.messaging._connect() as conn:
                            token = self.messaging._token(conn)
                        if token:
                            self.show_main_menu(chat_id, token)
        except Exception:
            return False
        return True

    def _dispatch_text_menu_action(self, action, chat_id, token, party):
        """Dispatch one exact reply-keyboard label for the linked customer."""
        if action == "menu":
            self.show_main_menu(chat_id, token, party)
        elif action == "points":
            self._send_points(chat_id, token, party)
        elif action == "targets":
            self._send_targets(chat_id, token, party)
        elif action == "gifts":
            self._send_gifts(chat_id, token, party)
        elif action == "wallets":
            self._send_wallets(chat_id, token, party)
        elif action == "history":
            self._send_history(chat_id, token, party)
        elif action == "reports":
            if self.report_handler is None:
                self._reply(token, chat_id, "خدمت گزارش‌های مشتری در این ربات پیکربندی نشده است؛ از ربات اطلاع‌رسانی بله استفاده کن.", menu=True)
            else:
                self.report_handler.handle_message({
                    "chat": {"id": chat_id, "type": "private"},
                    "from": {"id": chat_id}, "text": "گزارش‌های من",
                }, token)
        else:
            return False
        return True

    def handle_message(self, message, token):
        """Handle menu labels and capture linked customer's free-form messages.

        Only a private chat whose phone and party binding still validate can
        create an operator-inbox item. Unlinked chats cannot send messages into
        the business inbox; menu labels are navigation, not customer messages.
        """
        message = dict(message or {})
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        chat_id = str(chat.get("id") or "")
        sender_id = str(sender.get("id") or "")
        if not chat_id or chat_id != sender_id or str(chat.get("type") or "private") != "private":
            return False

        raw_text = str(message.get("text") or "").strip()
        normalized = _normalize_menu_text(raw_text)
        party = self._authorized_party(chat_id)
        if normalized == "/start" or normalized.startswith("/start "):
            if not party:
                # Preserve the existing invitation/contact onboarding path.
                return False
            self.show_main_menu(chat_id, token, party)
            return True

        if party:
            action = self._text_menu_action(raw_text)
            if action:
                self._dispatch_text_menu_action(action, chat_id, token, party)
                return True

            if self.report_handler is not None and self._report_session_active(chat_id):
                return bool(self.report_handler.handle_message(message, token))

            sender_name = " ".join(filter(None, (
                str(sender.get("first_name") or "").strip(),
                str(sender.get("last_name") or "").strip(),
            )))
            try:
                captured_id = self.messaging._capture_operator_inbox_message(
                    "", chat_id, sender_id, sender_name, raw_text, message=message,
                )
            except Exception:
                captured_id = None
            if captured_id:
                tracking_id = str(captured_id).replace("-", "")[:12].upper()
                reply_text = "پیامت ثبت شد و برای پاسخ به مسئول فروشگاه فرستاده شد. کد پیگیری: {}".format(tracking_id)
            else:
                reply_text = (
                    "پیامت ثبت نشد؛ برای حفظ امنیت، باید حساب باشگاهت به پروندهٔ خودت متصل و تأیید شده باشد. "
                    "لطفاً از فروشگاه بخواه اتصال را بررسی کند."
                )
            self._reply(token, chat_id, reply_text, menu=True)
            return True

        # Consume free text from unlinked chats as well; the core must not put
        # customer-club input into the general operator inbox.
        return True

    @staticmethod
    def _valid_reward_callback_id(reward_id):
        value = str(reward_id or "")
        return bool(value and len(value) <= 48 and value.isascii()
                    and all(char.isalnum() or char in "_-" for char in value))

    def handle_menu_callback(self, callback, token):
        """Handle only authenticated inline actions from this customer-club bot."""
        callback = dict(callback or {})
        callback_id = str(callback.get("id") or "")
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        sender = callback.get("from") or {}
        chat_id = str(chat.get("id") or "")
        sender_id = str(sender.get("id") or "")
        message_id = message.get("message_id")
        data = str(callback.get("data") or "")
        parts = data.split("|")

        def answer(text=""):
            try:
                self.messaging.answer_customer_callback(token, callback_id, text)
            except Exception:
                pass

        action = ""
        reward_id = ""
        if len(parts) == 2 and parts[0] == "rkclub" and parts[1] in CALLBACK_ACTIONS:
            action = parts[1]
        elif (len(parts) == 3 and parts[0] == "rkclub"
              and parts[1] in ("gift", "redeem")
              and self._valid_reward_callback_id(parts[2])):
            action, reward_id = parts[1], parts[2]

        if (not callback_id or not chat_id or chat_id != sender_id
                or str(chat.get("type") or "private") != "private" or not action):
            answer("این دکمه معتبر نیست.")
            return True

        party = self._authorized_party(chat_id)
        if not party:
            answer("اتصال باشگاه برای این حساب فعال نیست.")
            return True

        answer()
        self._callback_context = {"chat_id": chat_id, "message_id": message_id}
        try:
            if action == "menu":
                self.show_main_menu(chat_id, token, party)
            elif action == "points":
                self._send_points(chat_id, token, party)
            elif action == "targets":
                self._send_targets(chat_id, token, party)
            elif action == "gifts":
                self._send_gifts(chat_id, token, party)
            elif action == "wallets":
                self._send_wallets(chat_id, token, party)
            elif action == "history":
                self._send_history(chat_id, token, party)
            elif action == "gift":
                self._send_gift_confirmation(chat_id, token, party, reward_id)
            elif action == "redeem":
                self._redeem_selected_gift(chat_id, token, party, reward_id, callback_id)
        finally:
            self._callback_context = None
        return True

    def _report_session_active(self, chat_id):
        if self.report_handler is None:
            return False
        try:
            session = self.messaging.get_customer_report_session(chat_id) or {}
            step = str(session.get("step") or "")
            return (step in ("menu", "menu_page", "awaiting_period", "awaiting_pdf")
                    or step.startswith("awaiting_schedule_report_"))
        except Exception:
            return False

    def handle_callback(self, callback, token):
        """Route customer-report callbacks to the independent report service."""
        callback = dict(callback or {})
        data = str(callback.get("data") or "")
        if data.startswith("rkrpt|"):
            if self.report_handler is not None:
                return bool(self.report_handler.handle_callback(callback, token))
            try:
                self.messaging.answer_customer_callback(
                    token, str(callback.get("id") or ""),
                    "خدمت گزارش‌های مشتری در این ربات فعال نیست؛ از ربات اطلاع‌رسانی استفاده کن.",
                )
            except Exception:
                pass
            return True
        return self.handle_menu_callback(callback, token)

    def _ledger(self):
        payload = self.points_store.load()
        return list(payload.get("entries") or [])

    def _send_points(self, chat_id, token, party):
        try:
            entries = self._ledger()
            _earned, _balance, _settled, available = self.points_store._totals(entries)
            customer_id = str(party.get("id") or "")
            amount = max(0, int(available.get(customer_id, 0) or 0))
            text = "امتیاز قابل استفادهٔ شما: {} امتیاز".format(_fa_int(amount))
            text += "\nبرای دیدن ثبت‌های اخیر، «گردش امتیاز» رو بزن."
        except Exception:
            text = "فعلاً دفتر امتیازها در دسترس نیست؛ لطفاً کمی بعد دوباره امتحان کن."
        self._reply(token, chat_id, text, menu=True)

    def _send_history(self, chat_id, token, party):
        try:
            customer_id = str(party.get("id") or "")
            rows = [item for item in self._ledger()
                    if str((item or {}).get("customer_id") or "") == customer_id]
            rows = rows[-8:][::-1]
            if not rows:
                text = "هنوز گردش امتیازی برای پروندهٔ شما ثبت نشده."
            else:
                lines = ["گردش اخیر امتیازهای شما:"]
                for item in rows:
                    delta = int(item.get("delta_points") or 0)
                    sign = "+" if delta > 0 else ("−" if delta < 0 else "")
                    label = TYPE_TITLES.get(str(item.get("entry_type") or ""), "ثبت امتیاز")
                    when = _jalali_date(item.get("created_at"))
                    amount = _fa_int(abs(delta))
                    # Use classic LRM marks (not newer isolate controls) to keep the
                    # digits and trailing sign in a single left-to-right run in RTL chats.
                    # This makes the visual order stable: ۲٬۵۰۰+ and ۱۵−.
                    signed_amount = "\u200e{}{}\u200e".format(amount, sign) if sign else amount
                    lines.append("• {}: {} امتیاز، {}".format(label, signed_amount, when))
                text = "\n".join(lines)
        except Exception:
            text = "فعلاً گردش امتیازها در دسترس نیست؛ لطفاً کمی بعد دوباره امتحان کن."
        self._reply(token, chat_id, text[:3500], menu=True)

    def _reward_context(self, party):
        """Reload current reward rules and available points for this linked customer."""
        policy = self.policy_store.load()
        gifts = [dict(item) for item in policy.get("rewards", ())
                 if isinstance(item, dict) and item.get("enabled")]
        entries = self._ledger()
        customer_id = str(party.get("id") or "")
        _earned, _balance, _settled, available = self.points_store._totals(entries)
        balance = max(0, int(available.get(customer_id, 0) or 0))
        redeemed = {
            str(item.get("reward_id") or "")
            for item in entries
            if str(item.get("entry_type") or "") == "reward_redemption"
            and str(item.get("customer_id") or "") == customer_id
        }
        return gifts, entries, balance, redeemed

    @staticmethod
    def _reward_by_id(gifts, reward_id):
        wanted = str(reward_id or "")
        return next((dict(item) for item in gifts
                     if str(item.get("reward_id") or "") == wanted
                     and bool(item.get("enabled", True))), None)

    @staticmethod
    def _reward_button_label(gift):
        name = to_persian_digits(str(gift.get("name") or "هدیه").strip())
        if len(name) > 34:
            name = name[:33].rstrip() + "…"
        return "🎁 انتخاب: {}".format(name or "هدیه")

    def _send_gifts(self, chat_id, token, party):
        reply_markup = None
        try:
            gifts, _entries, balance, redeemed = self._reward_context(party)
            if not gifts:
                text = "در حال حاضر هدیهٔ فعالی برای باشگاه تعریف نشده."
            else:
                lines = [
                    "هدیه‌های فعال باشگاه:",
                    "امتیاز قابل استفادهٔ شما: {}".format(_fa_int(balance)),
                    "برای هدیه‌هایی که امتیاز کافی داری، دکمهٔ انتخاب را بزن.",
                ]
                buttons = []
                for gift in gifts[:15]:
                    required = int(gift.get("required_points") or 0)
                    gift_id = str(gift.get("reward_id") or "")
                    remaining = max(0, required - balance)
                    already_received = (not bool(gift.get("repeatable", False)) and gift_id in redeemed)
                    if already_received:
                        status = "قبلاً دریافت شده"
                    elif remaining == 0:
                        status = "امتیاز کافی داری"
                    else:
                        status = "{} امتیاز دیگه لازمه".format(_fa_int(remaining))
                    line = "• {} — {} امتیاز؛ {}".format(
                        str(gift.get("name") or "هدیه"), _fa_int(required), status)
                    benefit_type = str(gift.get("redemption_type") or "none")
                    benefit_amount = int(gift.get("benefit_amount_minor") or 0)
                    benefit_currency = str(gift.get("benefit_currency") or "IRT")
                    if benefit_type in ("credit", "discount") and benefit_amount > 0:
                        benefit_label = "اعتبار خرید" if benefit_type == "credit" else "اعتبار تخفیف فاکتور"
                        line += "\n  اثر جایزه: {} به مبلغ {}".format(benefit_label, _money(benefit_amount, benefit_currency))
                    if gift.get("description"):
                        line += "\n  " + str(gift.get("description"))[:160]
                    lines.append(line)
                    if (not already_received and remaining == 0
                            and self._valid_reward_callback_id(gift_id)):
                        buttons.append([{
                            "text": self._reward_button_label(gift),
                            "callback_data": "rkclub|gift|{}".format(gift_id),
                        }])
                lines.append("با تأیید نهایی، امتیاز لازم از موجودی قابل استفاده کم و دریافت در دفتر باشگاه ثبت می‌شود. برای تحویل فیزیکی با فروشگاه هماهنگ کن.")
                buttons.append([{"text": "🏠 بازگشت به منوی اصلی", "callback_data": "rkclub|menu"}])
                reply_markup = {"inline_keyboard": buttons}
                text = "\n".join(lines)
        except Exception:
            text = "فهرست هدیه‌ها فعلاً در دسترس نیست؛ لطفاً کمی بعد دوباره امتحان کن."
        self._reply(token, chat_id, text[:3500], menu=True, reply_markup=reply_markup)

    def _send_gift_confirmation(self, chat_id, token, party, reward_id):
        try:
            gifts, _entries, balance, redeemed = self._reward_context(party)
            gift = self._reward_by_id(gifts, reward_id)
            if gift is None:
                raise ValueError("این هدیه دیگر فعال نیست؛ فهرست هدایا را دوباره بررسی کن.")
            required = int(gift.get("required_points") or 0)
            if not bool(gift.get("repeatable", False)) and reward_id in redeemed:
                raise ValueError("این هدیه را قبلاً دریافت کرده‌ای و امکان دریافت دوباره نداره.")
            if required <= 0 or balance < required:
                raise ValueError("امتیاز قابل استفاده‌ات برای این هدیه کافی نیست؛ فهرست هدایا را دوباره بررسی کن.")
            name = str(gift.get("name") or "هدیه").strip()
            text = (
                "تأیید دریافت هدیه\n"
                "انتخاب شما: «{}»\n"
                "امتیاز لازم: {}\n"
                "امتیاز قابل استفادهٔ فعلی: {}\n\n"
                "اگر تأیید کنی، {} امتیاز کسر و دریافت هدیه در دفتر باشگاه ثبت می‌شود. این کار بعد از تأیید قابل برگشت خودکار نیست."
            ).format(name, _fa_int(required), _fa_int(balance), _fa_int(required))
            benefit_type = str(gift.get("redemption_type") or "none")
            benefit_amount = int(gift.get("benefit_amount_minor") or 0)
            benefit_currency = str(gift.get("benefit_currency") or "IRT")
            if benefit_type in ("credit", "discount") and benefit_amount > 0:
                benefit_label = "اعتبار خرید قابل استفاده در فاکتورهای بعدی" if benefit_type == "credit" else "اعتبار تخفیف قابل اعمال روی فاکتور فروش"
                text += "\nاثر مالی جایزه: {} به مبلغ {}".format(benefit_label, _money(benefit_amount, benefit_currency))
            if gift.get("description"):
                text += "\nتوضیحات: {}".format(str(gift.get("description"))[:180])
            reply_markup = {"inline_keyboard": [
                [{"text": "✅ تأیید دریافت و کسر امتیاز", "callback_data": "rkclub|redeem|{}".format(reward_id)}],
                [{"text": "↩️ انصراف و برگشت به هدایا", "callback_data": "rkclub|gifts"}],
                [{"text": "🏠 بازگشت به منوی اصلی", "callback_data": "rkclub|menu"}],
            ]}
            self._reply(token, chat_id, text, menu=True, reply_markup=reply_markup)
        except ValueError as exc:
            self._reply(token, chat_id, str(exc), menu=True)
        except Exception:
            self._reply(token, chat_id, "فعلاً امکان بررسی این هدیه نیست؛ لطفاً کمی بعد دوباره امتحان کن.", menu=True)

    def _redeem_selected_gift(self, chat_id, token, party, reward_id, callback_id):
        """Revalidate and redeem only an eligible reward for the currently linked party."""
        try:
            gifts, _entries, balance, redeemed = self._reward_context(party)
            gift = self._reward_by_id(gifts, reward_id)
            if gift is None:
                raise ValueError("این هدیه دیگر فعال نیست؛ امتیازی کسر نشد.")
            required = int(gift.get("required_points") or 0)
            if not bool(gift.get("repeatable", False)) and reward_id in redeemed:
                raise ValueError("این هدیه قبلاً دریافت شده؛ امتیازی دوباره کسر نشد.")
            if required <= 0 or balance < required:
                raise ValueError("امتیاز قابل استفاده‌ات کافی نیست؛ هیچ امتیازی کسر نشد.")
            entry = self.points_store.redeem_reward(
                str(party.get("id") or ""),
                str(party.get("display_name") or "مشتری باشگاه"),
                gift,
                actor_name="مشتری از ربات باشگاه",
                request_id=callback_id,
            )
            benefit_type = str(entry.get("redemption_type") or "none")
            benefit_amount = int(entry.get("benefit_amount_minor") or 0)
            benefit_currency = str(entry.get("benefit_currency") or "IRT")
            if entry.get("_duplicate_request") and benefit_type == "credit":
                # A previous attempt may already have restored points after the
                # GL journal failed. Do not retry issuance for a compensated row.
                if any(
                    str(item.get("entry_type") or "") == "benefit_reversal"
                    and str(item.get("source_redemption_entry_id") or "") == str(entry.get("entry_id") or "")
                    for item in self._ledger()
                ):
                    raise ValueError(
                        "درخواست قبلی اعتبار خرید به‌دلیل ثبت‌نشدن سند حسابداری برگشت داده شده است؛ "
                        "امتیازها دوباره کسر نمی‌شوند. لطفاً وضعیت را با فروشگاه بررسی کن."
                    )
            if benefit_type == "credit":
                if self.accounting_service is None:
                    # No spendable purchase-credit liability may be created without
                    # a corresponding accounting journal.
                    if not entry.get("_duplicate_request"):
                        self.points_store.compensate_failed_credit_redemption(
                            entry, actor_name="سیستم باشگاه - جبران ثبت اعتبار",
                        )
                    raise ValueError("سرویس حسابداری برای ثبت اعتبار خرید در دسترس نبود؛ امتیازها به دفتر بازگردانده شد و اعتبار صادر نشد.")
                try:
                    self.accounting_service.issue_customer_club_credit(
                        customer_id=party.get("id"), customer_name=party.get("display_name"),
                        amount_minor=benefit_amount, currency=benefit_currency,
                        source_entry_id=entry.get("entry_id"), actor_user_id=self.actor_user_id,
                    )
                except Exception as exc:
                    if not entry.get("_duplicate_request"):
                        self.points_store.compensate_failed_credit_redemption(
                            entry, actor_name="سیستم باشگاه - جبران ثبت اعتبار",
                        )
                    raise ValueError("صدور سند اعتبار خرید کامل نشد؛ اعتبار قابل استفاده صادر نشد. وضعیت دفتر امتیاز را بررسی کن. علت: {}".format(str(exc)[:180]))
            if entry.get("_duplicate_request"):
                text = "این درخواست قبلاً ثبت شده بود؛ امتیازی دوباره کسر نشد."
            else:
                remaining = max(0, int(entry.get("available_points_after") or 0))
                text = (
                    "دریافت هدیه با موفقیت ثبت شد 🎉\n"
                    "هدیه: «{}»\n"
                    "امتیاز کسرشده: {}\n"
                    "امتیاز قابل استفادهٔ باقی‌مانده: {}"
                ).format(str(gift.get("name") or "هدیه"), _fa_int(required), _fa_int(remaining))
                if benefit_type == "credit":
                    text += "\nاعتبار خرید ثبت‌شده: {}\nاین اعتبار در حساب مشتری ثبت شد و هنگام فروش می‌تواند روی صورتحساب اعمال شود.".format(_money(benefit_amount, benefit_currency))
                elif benefit_type == "discount":
                    text += "\nاعتبار تخفیف ثبت‌شده: {}\nاین اعتبار در کیف تخفیف شما ثبت شد و هنگام صدور فاکتور فروش قابل اعمال است.".format(_money(benefit_amount, benefit_currency))
                else:
                    text += "\nبرای هماهنگی تحویل فیزیکی هدیه، با فروشگاه تماس بگیر."
        except ValueError as exc:
            text = str(exc)
        except Exception:
            text = "ثبت دریافت هدیه انجام نشد و امتیازی کسر نشد؛ لطفاً کمی بعد دوباره امتحان کن."
        self._reply(token, chat_id, text, menu=True)

    def _send_wallets(self, chat_id, token, party):
        try:
            entries = self._ledger()
            balances = self.points_store._benefit_balances(entries)
            customer_id = str(party.get("id") or "")
            titles = {"discount": "اعتبار تخفیف", "credit": "اعتبار خرید"}
            lines = ["اعتبارهای ثبت‌شده برای شما:"]
            found = False
            for key, amount in sorted(balances.items(), key=lambda item: (item[0][1], item[0][2])):
                owner, kind, currency = key
                if owner != customer_id or int(amount or 0) <= 0:
                    continue
                found = True
                lines.append("• {}: {}".format(titles.get(kind, "اعتبار"), _money(amount, currency)))
            if not found:
                lines.append("در حال حاضر اعتبار خرید یا تخفیفِ قابل استفاده‌ای برای شما ثبت نشده.")
            text = "\n".join(lines)
        except Exception:
            text = "فعلاً اطلاعات اعتبار در دسترس نیست؛ لطفاً کمی بعد دوباره امتحان کن."
        self._reply(token, chat_id, text, menu=True)

    def _send_targets(self, chat_id, token, party):
        try:
            payload = self.targets_store.load()
            targets = [item for item in payload.get("targets", ()) if item.get("enabled")]
            if not targets:
                text = "در حال حاضر هدف فروش فعالی برای باشگاه تعریف نشده."
            else:
                customer_id = str(party.get("id") or "")
                lines = ["پیشرفت شما در هدف‌های فعال:"]
                sales_rows = None
                product_rows = None
                for target in targets[:12]:
                    start, end = _period_bounds(str(target.get("period") or "all_time"))
                    kind = str(target.get("target_type") or "")
                    goal = Decimal(str(target.get("target_value") or "0"))
                    actual = Decimal("0")
                    if kind == "product_quantity":
                        if product_rows is None:
                            product_rows = self.sales_service.list_customer_club_product_target_rows()
                        for row in product_rows or ():
                            if str(row.get("customer_id") or "") != customer_id:
                                continue
                            if str(row.get("product_id") or "") != str(target.get("product_id") or ""):
                                continue
                            if _date_in_period(row.get("date"), start, end):
                                actual += Decimal(str(row.get("quantity") or "0"))
                    else:
                        if sales_rows is None:
                            sales_rows = self.sales_service.list_customer_club_point_rows()
                        for row in sales_rows or ():
                            if str(row.get("customer_id") or "") != customer_id:
                                continue
                            if not _date_in_period(row.get("date"), start, end):
                                continue
                            net = max(0, int(row.get("net") or 0))
                            if kind == "net_sales":
                                if str(row.get("currency") or "") == str(target.get("currency") or "IRT"):
                                    actual += Decimal(net)
                            elif kind == "invoice_count" and net > 0:
                                actual += Decimal("1")
                    if kind == "net_sales":
                        actual_text = _money(actual, target.get("currency") or "IRT")
                        goal_text = _money(goal, target.get("currency") or "IRT")
                    elif kind == "invoice_count":
                        actual_text = "{} فاکتور".format(_fa_int(actual))
                        goal_text = "{} فاکتور".format(_fa_int(goal))
                    else:
                        unit = str(target.get("unit_name") or "واحد")
                        actual_text = "{} {}".format(_format_decimal(actual), unit)
                        goal_text = "{} {}".format(_format_decimal(goal), unit)
                    pct = min(100, int((actual / goal * Decimal("100")) if goal > 0 else 0))
                    pct_text = "۱۰۰٪؛ هدف کامل شده" if actual >= goal else "{}٪ پیشرفت".format(_fa_int(pct))
                    period = PERIOD_TITLES.get(str(target.get("period") or ""), "بازهٔ هدف")
                    lines.append("• {}\n  مقدار: {} از {}\n  {}؛ {}".format(
                        str(target.get("name") or "هدف فروش"), actual_text, goal_text, pct_text, period))
                    if target.get("reward_text"):
                        lines.append("  پاداش: {}".format(str(target.get("reward_text"))[:180]))
                text = "\n".join(lines)
        except Exception:
            text = "فعلاً پیشرفت هدف‌ها در دسترس نیست؛ لطفاً کمی بعد دوباره امتحان کن."
        self._reply(token, chat_id, text[:3500], menu=True)
