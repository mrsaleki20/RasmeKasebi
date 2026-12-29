# -*- coding: utf-8 -*-
"""Local long-polling support bot runtime for ALMAS Service."""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

from .bale_api import BaleAPIError, BaleClient
from .support_store import SupportStore
from .almas_connect_credentials import AlmasConnectCredentialStore

MAIN_MENU = [
    ["📚 مرکز راهنمایی و پشتیبانی", "📝 ثبت درخواست پشتیبانی"],
    ["🔎 پیگیری درخواست", "ℹ️ درباره الماس سرویس"],
    ["❓ سؤال‌های پرتکرار"],
]
BACK_MENU = [["⬅️ بازگشت به منوی اصلی"]]


_INTERNAL_HELP_MARKERS = (
    "این متن با سورس یکپارچهٔ Stage",
    "این متن با سورس یکپارچه",
    "محتوای راهنما بر اساس سورس یکپارچه",
    "متن این راهنما با ساختار و منطق سورس",
    "متن این راهنما با سورس",
    "آزمون تصویری/عملی رابط نهایی",
    "آزمون تصویری/عملی همهٔ صفحه‌ها",
    "نیازمند تطبیق با نسخه نصب‌شده",
    "نیازمند تطبیق با نسخهٔ نصب‌شده",
)


def _clean_customer_help_text(value):
    """Hide authoring headers and internal QA notes from customer messages."""
    lines = []
    skip_note_paragraph = False
    for raw_line in str(value or "").splitlines():
        line = raw_line.strip()
        if not line:
            skip_note_paragraph = False
            lines.append("")
            continue
        if line.startswith(("📚 راهنمای", "نسخهٔ راهنما:", "نسخه مرجع:")):
            continue
        if any(marker in line for marker in _INTERNAL_HELP_MARKERS):
            skip_note_paragraph = True
            continue
        if skip_note_paragraph:
            continue
        lines.append(raw_line.rstrip())
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    cleaned = cleaned.replace("نسخه مرجع", "نسخه فعلی برنامه")
    cleaned = cleaned.replace("نسخهٔ مرجع", "نسخهٔ فعلی برنامه")
    return cleaned
STAFF_MENU = [
    ["🗂 درخواست‌های باز", "📋 راهنمای کارشناس"],
    ["👤 منوی مشتری", "🆔 شناسه من"],
]


class AlmasServiceBot:
    def __init__(self, data_dir=None, staff_ids=None, client=None, store=None, credentials=None, logger=None):
        if data_dir is None:
            import os
            root = os.environ.get("LOCALAPPDATA")
            if not root:
                root = str(Path.home() / "AppData" / "Local")
            data_dir = Path(root) / "ALMAS" / "ALMASService"
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.staff_file = self.data_dir / "staff_ids.json"
        selected_staff_ids = self._load_staff_ids() if staff_ids is None else staff_ids
        self.staff_ids = set(str(x) for x in selected_staff_ids)
        self.logger = logger or logging.getLogger("almas_service")
        self.store = store or SupportStore(self.data_dir / "support.sqlite3")
        self.credentials = credentials
        self.client = client
        self.bot_username = "almas_servicebot"
        self.bot_name = "الماس سرویس"
        self.categories = []
        self.articles_by_category = {}
        self.faq_categories = []
        self.faq_by_category = {}
        self._load_catalog()
        self._load_faq()
        self.running = False
        self.started = False

    def _load_staff_ids(self):
        if not self.staff_file.exists():
            return []
        try:
            payload = json.loads(self.staff_file.read_text(encoding="utf-8"))
            ids = payload.get("staff_chat_ids", []) if isinstance(payload, dict) else []
            return [str(x).strip() for x in ids if str(x).strip().isdigit()]
        except (OSError, ValueError):
            return []

    def _load_catalog(self):
        catalog = Path(__file__).resolve().parents[2] / "knowledge_base" / "menu_catalog.json"
        try:
            payload = json.loads(catalog.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = {"categories": []}
        for item in payload.get("categories", []):
            title = str(item.get("category") or "").strip()
            articles = item.get("articles") or []
            # Hide any topic explicitly withheld pending verification of a newer product version.
            articles = [a for a in articles if a.get("publication_status") != "exclude_pending_latest_check"]
            if not title or not articles:
                continue
            self.categories.append(title)
            self.articles_by_category[title] = articles

    def _load_faq(self):
        faq_path = Path(__file__).resolve().parents[2] / "knowledge_base" / "faq_catalog.json"
        try:
            payload = json.loads(faq_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = {"categories": []}
        for item in payload.get("categories", []):
            title = str(item.get("title") or "").strip()
            questions = item.get("questions") or []
            questions = [q for q in questions if q.get("q") and q.get("a")]
            if title and questions:
                self.faq_categories.append(title)
                self.faq_by_category[title] = questions

    @staticmethod
    def _keyboard(rows):
        return {"keyboard": rows}

    @staticmethod
    def _split_long_text(text, limit=3600):
        """Split long Persian help text at line boundaries before the Bale API limit."""
        value = str(text or "")
        if len(value) <= limit:
            return [value]
        chunks = []
        current = ""
        for line in value.splitlines(keepends=True):
            if len(line) > limit:
                words = line.split(" ")
                pieces = []
                piece = ""
                for word in words:
                    candidate = word if not piece else piece + " " + word
                    if len(candidate) > limit and piece:
                        pieces.append(piece)
                        piece = word
                    else:
                        piece = candidate
                if piece:
                    pieces.append(piece)
                for piece in pieces:
                    if current:
                        chunks.append(current.rstrip())
                        current = ""
                    chunks.append(piece)
                continue
            if len(current) + len(line) > limit and current:
                chunks.append(current.rstrip())
                current = line
            else:
                current += line
        if current.strip():
            chunks.append(current.rstrip())
        return chunks or [value[:limit]]

    def _send(self, chat_id, text, keyboard=None, reply_to=None):
        chunks = self._split_long_text(text)
        last_result = None
        multiple = len(chunks) > 1
        for index, chunk in enumerate(chunks):
            if multiple:
                persian_digits = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
                part = str(index + 1).translate(persian_digits)
                total = str(len(chunks)).translate(persian_digits)
                chunk = "📚 راهنما (بخش {} از {})\n\n{}".format(part, total, chunk)
            is_last = index == len(chunks) - 1
            markup = self._keyboard(keyboard) if keyboard and is_last else None
            last_result = self.client.send_message(
                chat_id, chunk, markup, reply_to if index == 0 else None
            )
        return last_result

    def startup(self):
        if self.client is None:
            if self.credentials is None:
                self.credentials = AlmasConnectCredentialStore()
            token = self.credentials.load_bale_bot_token()
            self.client = BaleClient(token, timeout=40)
        me = self.client.get_me()
        # Polling and webhook are mutually exclusive in Bale; switch this bot to polling mode.
        try:
            self.client.delete_webhook()
        except BaleAPIError as exc:
            self.logger.warning("غیرفعال‌سازی وب‌هوک قبلی انجام نشد: %s", str(exc))
        self.bot_username = str(me.get("username") or self.bot_username).lstrip("@")
        self.bot_name = str(me.get("first_name") or self.bot_name)
        self.started = True
        return me

    def notify_staff(self, text, source_chat_id=None, source_message_id=None):
        delivered = 0
        for staff_id in sorted(self.staff_ids):
            try:
                self._send(staff_id, text)
                delivered += 1
            except BaleAPIError as exc:
                self.logger.warning("ارسال اعلان به یکی از کارشناسان انجام نشد: %s", str(exc))
                continue
            if source_chat_id is not None and source_message_id is not None:
                try:
                    self.client.copy_message(staff_id, source_chat_id, source_message_id)
                except BaleAPIError as exc:
                    self.logger.warning("انتقال پیوست به یکی از کارشناسان انجام نشد: %s", str(exc))
        return delivered

    def _send_main_menu(self, chat_id, intro=None):
        message = intro or (
            "💎 به الماس سرویس خوش آمدید!\n"
            "گروه تجاری الماس؛ همراه هوشمند تجارت امروز\n\n"
            "راهنماها و پاسخ‌های این بخش برای رسم کاسبی نسخهٔ ۰٫۱۷٫۳۲۳ آماده شده‌اند. "
            "آموزش‌های داخل نرم‌افزار بدون اینترنت هم در دسترس‌اند؛ برای گفت‌وگوی زنده و ثبت یا پیگیری درخواست در این ربات، اینترنت لازم است.\n\n"
            "برای دریافت راهنما یا ثبت درخواست، یکی از گزینه‌های زیر را انتخاب کنید."
        )
        keyboard = STAFF_MENU if str(chat_id) in self.staff_ids else MAIN_MENU
        self._send(chat_id, message, keyboard)

    def _show_categories(self, chat_id, mode="guide"):
        buttons = [[x] for x in self.categories]
        buttons.append(["⬅️ بازگشت به منوی اصلی"])
        self.store.set_state(chat_id, "select_{}_category".format(mode), {})
        if mode == "guide":
            intro = (
                "مرکز راهنمایی و پشتیبانی | رسم کاسبی ۰٫۱۷٫۳۲۳\n\n"
                "آموزش‌ها به زبان ساده و مرحله‌به‌مرحله تنظیم شده‌اند. موضوع موردنظر را انتخاب کنید:"
            )
        elif mode == "ticket":
            intro = "برای ثبت درخواست، موضوع مناسب را انتخاب کنید:"
        else:
            intro = "موضوع موردنظر را انتخاب کنید:"
        self._send(chat_id, intro, buttons)

    def _show_articles(self, chat_id, category, mode, page=0):
        articles = self.articles_by_category.get(category, [])
        if not articles:
            self._send(chat_id, "برای این بخش هنوز موضوعی ثبت نشده است.", BACK_MENU)
            return
        page_size = 8
        page = max(0, min(int(page), max(0, (len(articles) - 1) // page_size)))
        start = page * page_size
        visible = articles[start:start + page_size]
        self.store.set_state(chat_id, "select_{}_article".format(mode), {"category": category, "page": page})
        rows = [[str(x.get("title") or "موضوع")[:60]] for x in visible]
        navigation = []
        if page > 0:
            navigation.append("◀️ صفحه قبل")
        if start + page_size < len(articles):
            navigation.append("صفحه بعد ▶️")
        if navigation:
            rows.append(navigation)
        rows.append(["⬅️ بازگشت به فهرست بخش‌ها"])
        rows.append(["⬅️ بازگشت به منوی اصلی"])
        self._send(chat_id, "در بخش «{}» کدام موضوع مدنظر شماست؟ (صفحه {} از {})".format(category, page + 1, (len(articles) + page_size - 1) // page_size), rows)

    def _show_faq_categories(self, chat_id):
        rows = [[x] for x in self.faq_categories]
        rows.append(["⬅️ بازگشت به منوی اصلی"])
        self.store.set_state(chat_id, "select_faq_category", {})
        self._send(chat_id, "❓ سؤال‌های پرتکرار\n\nموضوع سؤال خود را انتخاب کنید:", rows)

    def _show_faq_questions(self, chat_id, category):
        questions = self.faq_by_category.get(category, [])
        if not questions:
            self._send(chat_id, "برای این دسته هنوز سؤالی ثبت نشده است.", [["⬅️ بازگشت به دسته‌های سؤال‌ها"], ["⬅️ بازگشت به منوی اصلی"]])
            return
        rows = [[str(item.get("q") or "سؤال")[:60]] for item in questions]
        rows.append(["⬅️ بازگشت به دسته‌های سؤال‌ها"])
        rows.append(["⬅️ بازگشت به منوی اصلی"])
        self.store.set_state(chat_id, "select_faq_question", {"category": category})
        self._send(chat_id, "در دسته «{}» کدام سؤال را دارید؟".format(category), rows)

    def _show_faq_answer(self, chat_id, category, question):
        item = next((x for x in self.faq_by_category.get(category, []) if x.get("q") == question), None)
        if not item:
            self._show_faq_questions(chat_id, category)
            return
        self.store.set_state(chat_id, "faq_answer", {"category": category, "question": question})
        keyboard = [
            ["✅ پاسخ من را داد"],
            ["📝 هنوز پاسخ نگرفتم؛ ثبت درخواست"],
            ["⬅️ بازگشت به سؤال‌ها"],
            ["⬅️ بازگشت به منوی اصلی"],
        ]
        answer = _clean_customer_help_text(item.get("a", ""))
        self._send(chat_id, "❓ {}\n\n{}".format(question, answer), keyboard)

    def _read_article_content(self, article):
        """Read an authored guide only from the packaged knowledge_base/articles folder."""
        relative = str(article.get("content_file") or "").strip()
        if not relative:
            return ""
        root = Path(__file__).resolve().parents[2]
        articles_root = (root / "knowledge_base" / "articles").resolve()
        candidate = (root / "knowledge_base" / relative).resolve()
        try:
            candidate.relative_to(articles_root)
        except ValueError:
            self.logger.error("Rejected guide path outside article directory: %s", relative)
            return ""
        try:
            return _clean_customer_help_text(candidate.read_text(encoding="utf-8"))
        except OSError:
            self.logger.exception("Could not read guide article: %s", relative)
            return ""

    def _show_article_draft(self, chat_id, category, article):
        title = str(article.get("title") or "راهنما")
        content = self._read_article_content(article)
        if content:
            text = "📚 {}\n\n{}".format(title, content)
        else:
            desc = str(article.get("source_description") or "").strip()
            text = "📚 راهنمای «{}»\n\n".format(title)
            if desc:
                text += "کاربرد این بخش: {}\n\n".format(desc)
            text += (
                "برای این موضوع هنوز راهنمای کامل مرحله‌به‌مرحله در دسترس نیست. "
                "برای دریافت راهنمایی دقیق، می‌توانید موضوع دیگری را انتخاب کنید یا درخواست پشتیبانی ثبت کنید."
            )
        self.store.set_state(chat_id, "guide_feedback", {
            "category": category,
            "subject": title,
            "has_article": bool(content),
        })
        keyboard = [
            ["✅ مشکل حل شد"],
            ["📝 همین موضوع هنوز حل نشده"],
            ["⬅️ بازگشت به فهرست موضوعات"],
            ["⬅️ بازگشت به منوی اصلی"],
        ]
        # _send splits long help articles into sequential messages and attaches
        # the action keyboard only to the final segment; do not silently truncate.
        self._send(chat_id, text, keyboard)

    def _begin_ticket(self, chat_id):
        self.store.set_state(chat_id, "select_ticket_category", {})
        rows = [[x] for x in self.categories]
        rows.append(["لغو"])
        self._send(chat_id, "برای ثبت درخواست، ابتدا بخش مرتبط با مشکل را انتخاب کنید:", rows)

    def _begin_followup(self, chat_id):
        tickets = self.store.customer_tickets(chat_id, 10)
        if not tickets:
            self._send(chat_id, "هنوز درخواستی با این حساب ثبت نشده است.", MAIN_MENU)
            return
        lines = ["درخواست‌های اخیر شما:"]
        for t in tickets:
            state = "بسته‌شده" if t["status"] == "closed" else "در انتظار پیگیری"
            lines.append("{} — {} — {}".format(t["code"], t["subject"] or t["category"], state))
        self._send(chat_id, "\n".join(lines) + "\n\nبرای افزودن توضیح یا فایل، کد درخواست را ارسال کنید.", BACK_MENU)
        self.store.set_state(chat_id, "followup_code", {})

    def _handle_staff_text(self, chat_id, text):
        parts = text.strip().split(maxsplit=2)
        command = parts[0].lower() if parts else ""
        if command in ("/myid", "شناسه من"):
            self._send(chat_id, "شناسه گفت‌وگوی شما برای ثبت به‌عنوان کارشناس:\n{}".format(chat_id), STAFF_MENU)
            return True
        if command in ("/tickets", "درخواست‌ها"):
            tickets = self.store.list_open_tickets()
            if not tickets:
                self._send(chat_id, "درخواست باز و در انتظار بررسی وجود ندارد.", STAFF_MENU)
            else:
                lines = ["درخواست‌های باز:"]
                for t in tickets:
                    lines.append("{} | {} | {} | {}".format(t["code"], t["category"], t["subject"], t["created_at"]))
                self._send(chat_id, "\n".join(lines), STAFF_MENU)
            return True
        if command in ("/open", "بازکردن") and len(parts) >= 2:
            ticket = self.store.get_ticket(parts[1].upper())
            if not ticket:
                self._send(chat_id, "کد درخواست پیدا نشد.", STAFF_MENU)
            else:
                lines = ["{}\nمشتری: {} (@{})\nموضوع: {}\nوضعیت: {}\nشرح: {}".format(
                    ticket["code"], ticket["first_name"], ticket["username"], ticket["subject"], ticket["status"], ticket["description"])]
                lines.append(self._format_support_context(ticket.get("support_context") or {}))
                for item in ticket["messages"][-12:]:
                    role = "کارشناس" if item["sender_role"] == "staff" else "مشتری"
                    lines.append("{}: {}".format(role, item["text"] or item["message_type"]))
                self.store.set_assignee(ticket["code"], chat_id)
                self._send(chat_id, "\n\n".join(lines), [["⬅️ بازگشت به منوی اصلی"]])
            return True
        if command in ("/replyfile", "پاسخ_فایل") and len(parts) >= 2:
            code = parts[1].upper()
            ticket = self.store.get_ticket(code)
            if not ticket or ticket["status"] != "open":
                self._send(chat_id, "درخواست باز با این کد پیدا نشد.", STAFF_MENU)
            else:
                self.store.set_state(chat_id, "staff_reply_media", {"ticket_code": code})
                self._send(chat_id, "اکنون عکس، فیلم یا فایل موردنظر را ارسال کنید تا برای مشتری {} فرستاده شود.".format(code), [["لغو"], ["⬅️ بازگشت به منوی اصلی"]])
            return True
        if command in ("/reply", "پاسخ") and len(parts) == 3:
            code, reply_text = parts[1].upper(), parts[2]
            ticket = self.store.get_ticket(code)
            if not ticket or ticket["status"] != "open":
                self._send(chat_id, "درخواست باز با این کد پیدا نشد.", STAFF_MENU)
            else:
                try:
                    self.client.send_message(ticket["chat_id"], "💎 پاسخ پشتیبانی {}:\n\n{}".format(code, reply_text))
                except BaleAPIError as exc:
                    self._send(chat_id, "ارسال پاسخ به مشتری انجام نشد: {}".format(str(exc)), STAFF_MENU)
                    return True
                self.store.add_message(code, "staff", chat_id, "text", reply_text)
                self._send(chat_id, "پاسخ برای مشتری ارسال و در پرونده ثبت شد.", STAFF_MENU)
            return True
        if command in ("/close", "بستن") and len(parts) >= 2:
            code = parts[1].upper()
            ticket = self.store.get_ticket(code)
            if not ticket or ticket["status"] != "open":
                self._send(chat_id, "درخواست باز با این کد پیدا نشد.", STAFF_MENU)
            else:
                try:
                    self.client.send_message(ticket["chat_id"], "درخواست {} توسط پشتیبانی بسته شد. برای طرح موضوع جدید، از منوی اصلی درخواست تازه ثبت کنید.".format(code))
                except BaleAPIError as exc:
                    self._send(chat_id, "اطلاع‌رسانی به مشتری انجام نشد و درخواست بسته نشد: {}".format(str(exc)), STAFF_MENU)
                    return True
                self.store.close_ticket(code, chat_id)
                self.store.add_message(code, "staff", chat_id, "status", "درخواست توسط کارشناس بسته شد.")
                self._send(chat_id, "درخواست بسته شد.", STAFF_MENU)
            return True
        if command in ("/helpstaff", "راهنمای کارشناس"):
            self._send(chat_id, "دستورهای کارشناسی:\n/myid — نمایش شناسه خود\n/tickets — فهرست درخواست‌های باز\n/open ALM-000001 — مشاهده پرونده\n/reply ALM-000001 متن پاسخ — پاسخ متنی به مشتری\n/replyfile ALM-000001 — ارسال فایل به مشتری\n/close ALM-000001 — بستن درخواست", STAFF_MENU)
            return True
        return False

    @staticmethod
    def _message_kind(message):
        for field in ("photo", "document", "video", "audio", "voice", "animation"):
            if message.get(field):
                value = message[field]
                if field == "photo" and isinstance(value, list):
                    value = value[-1] if value else {}
                return field, str((value or {}).get("file_id") or "")
        return "text", ""

    def _handle_staff_media(self, chat_id, message):
        state, data = self.store.get_state(chat_id)
        code = data.get("ticket_code") if state == "staff_reply_media" else ""
        if not code:
            self._send(chat_id, "برای پاسخ همراه فایل، ابتدا دستور /replyfile کد درخواست را بفرستید.", STAFF_MENU)
            return
        ticket = self.store.get_ticket(code)
        if not ticket or ticket["status"] != "open":
            self._send(chat_id, "درخواست باز با این کد پیدا نشد.", STAFF_MENU)
            self.store.clear_state(chat_id)
            return
        kind, file_id = self._message_kind(message)
        caption = str(message.get("caption") or "")
        self.store.add_message(code, "staff", chat_id, kind, caption, file_id, message.get("message_id", ""))
        try:
            self.client.copy_message(ticket["chat_id"], chat_id, message.get("message_id"))
            self._send(chat_id, "فایل برای مشتری ارسال شد.", MAIN_MENU)
        except BaleAPIError as exc:
            self._send(chat_id, "فایل در پرونده ثبت شد اما ارسال آن به مشتری انجام نشد: {}".format(str(exc)), MAIN_MENU)
        self.store.clear_state(chat_id)

    def _handle_customer_media(self, chat_id, message):
        state, state_data = self.store.get_state(chat_id)
        ticket = None
        if state == "followup_message" and state_data.get("ticket_code"):
            ticket = self.store.get_ticket(state_data.get("ticket_code"))
            if ticket and (ticket["chat_id"] != chat_id or ticket["status"] != "open"):
                ticket = None
        if ticket is None:
            ticket = self.store.latest_open_ticket(chat_id)
        if not ticket:
            self._send(chat_id, "برای ارسال عکس یا فایل، ابتدا از منوی «ثبت درخواست پشتیبانی» یک درخواست ایجاد کنید.", MAIN_MENU)
            return
        kind, file_id = self._message_kind(message)
        caption = str(message.get("caption") or "")
        self.store.add_message(ticket["code"], "customer", chat_id, kind, caption, file_id, message.get("message_id", ""))
        summary = "پیوست جدید برای درخواست {} دریافت شد. نوع: {}\nتوضیح: {}".format(ticket["code"], kind, caption or "ندارد")
        delivered = self.notify_staff(summary, chat_id, message.get("message_id"))
        self._send(chat_id, "پیوست شما به درخواست {} اضافه شد.{}".format(ticket["code"], " کارشناس مطلع شد." if delivered else " درخواست ذخیره شد؛ اعلان کارشناس هنوز پیکربندی نشده است."), MAIN_MENU)

    @staticmethod
    def _parse_support_context(text):
        """Accept only the agreed, user-approved support context schema."""
        if "شناسه قالب: ALMAS-SUPPORT/1" not in text or "گزارش اطلاعات برای پشتیبانی گروه تجاری الماس" not in text:
            return None
        allowed = {
            "نام نرم‌افزار": "product",
            "نسخه نرم‌افزار": "software_version",
            "نام مشتری/بنگاه": "business_name",
            "نام کاربری درخواست‌دهنده": "login_username",
            "نام نمایشی کاربر": "login_display_name",
            "نوع مجوز": "license_type",
            "وضعیت مجوز": "license_status",
            "پایان اعتبار": "license_expiry_jalali",
            "امکانات مجاز": "modules_text",
        }
        result = {"schema": "ALMAS-SUPPORT/1", "user_approved": True}
        for line in text.splitlines():
            for label, key in allowed.items():
                prefix = label + ":"
                if line.startswith(prefix):
                    value = " ".join(line[len(prefix):].split())[:700]
                    result[key] = value
                    break
        return result if result.get("software_version") or result.get("business_name") else None

    @staticmethod
    def _format_support_context(context):
        if not context:
            return "اطلاعات نسخه و مجوز همراه درخواست ارسال نشده است."
        labels = [
            ("business_name", "نام بنگاه"),
            ("login_username", "کاربر درخواست‌دهنده"),
            ("login_display_name", "نام نمایشی کاربر"),
            ("software_version", "نسخه نرم‌افزار"),
            ("license_type", "نوع مجوز"),
            ("license_status", "وضعیت مجوز"),
            ("license_expiry_jalali", "پایان اعتبار"),
            ("modules_text", "امکانات مجاز"),
        ]
        lines = ["اطلاعات تأییدشدهٔ نرم‌افزار:"]
        for key, label in labels:
            if context.get(key):
                lines.append("{}: {}".format(label, str(context[key])[:180]))
        return "\n".join(lines)

    def handle_message(self, message):
        chat = message.get("chat") or {}
        if chat.get("type") != "private":
            return
        chat_id = str(chat.get("id"))
        user = message.get("from") or {}
        self.store.save_user(chat_id, user)
        kind, file_id = self._message_kind(message)
        if kind != "text":
            if chat_id in self.staff_ids:
                self._handle_staff_media(chat_id, message)
            else:
                self._handle_customer_media(chat_id, message)
            return
        text = str(message.get("text") or "").strip()
        received_context = self._parse_support_context(text)
        if received_context:
            self.store.save_customer_context(chat_id, received_context)
            self._send(chat_id, "✅ اطلاعات نرم‌افزار و مجوز شما دریافت شد.\n\nاین اطلاعات به‌تنهایی شامل دیتابیس، رمزها یا اطلاعات مالی نیست. اکنون از منوی اصلی «ثبت درخواست پشتیبانی» را انتخاب کنید تا اطلاعات به درخواست بعدی پیوست شود.", MAIN_MENU)
            return
        if chat_id in self.staff_ids:
            if text == "🗂 درخواست‌های باز":
                self._handle_staff_text(chat_id, "/tickets")
                return
            if text == "📋 راهنمای کارشناس":
                self._handle_staff_text(chat_id, "/helpstaff")
                return
            if text == "🆔 شناسه من":
                self._handle_staff_text(chat_id, "/myid")
                return
            if text == "👤 منوی مشتری":
                self._send(chat_id, "منوی خدمات مشتریان:", MAIN_MENU)
                return
            if self._handle_staff_text(chat_id, text):
                return
        if text in ("/start", "/menu", "شروع", "منوی اصلی", "⬅️ بازگشت به منوی اصلی"):
            self.store.clear_state(chat_id)
            self._send_main_menu(chat_id)
            return
        if text in ("/myid", "شناسه من"):
            self._send(chat_id, "شناسه گفت‌وگوی شما: {}".format(chat_id), MAIN_MENU)
            return
        if text == "ℹ️ درباره الماس سرویس":
            self._send(chat_id, "الماس سرویس، درگاه راهنمایی و پشتیبانی گروه تجاری الماس است.\nگروه تجاری الماس؛ همراه هوشمند تجارت امروز.", MAIN_MENU)
            return
        if text in ("📚 مرکز راهنمایی و پشتیبانی", "📚 مرکز راهنمای الماس", "📚 راهنمای نرم‌افزار"):
            self._show_categories(chat_id, "guide")
            return
        if text == "📝 ثبت درخواست پشتیبانی":
            self._begin_ticket(chat_id)
            return
        if text == "🔎 پیگیری درخواست":
            self._begin_followup(chat_id)
            return
        if text == "❓ سؤال‌های پرتکرار":
            self._show_faq_categories(chat_id)
            return
        if text == "⬅️ بازگشت به دسته‌های سؤال‌ها":
            self._show_faq_categories(chat_id)
            return
        if text == "⬅️ بازگشت به سؤال‌ها":
            state, data = self.store.get_state(chat_id)
            self._show_faq_questions(chat_id, data.get("category", ""))
            return
        if text == "⬅️ بازگشت به فهرست بخش‌ها":
            state, data = self.store.get_state(chat_id)
            mode = "ticket" if state.startswith("select_ticket") else "guide"
            self._show_categories(chat_id, mode)
            return
        if text == "⬅️ بازگشت به فهرست موضوعات":
            state, data = self.store.get_state(chat_id)
            mode = "ticket" if state.startswith("select_ticket") else "guide"
            category = data.get("category")
            if category:
                self._show_articles(chat_id, category, mode)
            else:
                self._show_categories(chat_id, mode)
            return
        if text == "لغو":
            self.store.clear_state(chat_id)
            self._send_main_menu(chat_id, "درخواست جدید لغو شد.")
            return

        state, data = self.store.get_state(chat_id)
        if state == "select_faq_category":
            if text in self.faq_by_category:
                self._show_faq_questions(chat_id, text)
            else:
                self._show_faq_categories(chat_id)
            return
        if state == "select_faq_question":
            category = data.get("category", "")
            if any(x.get("q") == text for x in self.faq_by_category.get(category, [])):
                self._show_faq_answer(chat_id, category, text)
            else:
                self._show_faq_questions(chat_id, category)
            return
        if state == "faq_answer":
            if text == "✅ پاسخ من را داد":
                self.store.clear_state(chat_id)
                self._send_main_menu(chat_id, "خوشحالیم که پاسخ موردنیازتان را پیدا کردید. 🌹")
                return
            if text == "📝 هنوز پاسخ نگرفتم؛ ثبت درخواست":
                category = data.get("category", "سؤال‌های پرتکرار")
                question = data.get("question", "سؤال عمومی")
                self.store.set_state(chat_id, "collect_ticket_description", {
                    "category": "سؤال‌های پرتکرار / " + category,
                    "subject": question,
                })
                self._send(chat_id, "درخواست شما درباره «{}» ثبت می‌شود.\n\nلطفاً جزئیات سؤال یا مشکلتان را بنویسید.".format(question), BACK_MENU)
                return
        if state == "guide_feedback":
            if text == "✅ مشکل حل شد":
                self.store.clear_state(chat_id)
                self._send_main_menu(chat_id, "خوشحالیم که راهنما مشکل شما را برطرف کرد. 🌹\nبرای موضوع دیگری می‌توانید از منوی اصلی استفاده کنید.")
                return
            if text == "📝 همین موضوع هنوز حل نشده":
                self.store.set_state(chat_id, "collect_ticket_description", {
                    "category": data.get("category", "سایر"),
                    "subject": data.get("subject", "سایر مشکلات"),
                })
                self._send(chat_id, "موضوع درخواست شما «{}» ثبت می‌شود.\n\nلطفاً مشکل را با جزئیات بنویسید؛ بگویید در کدام مرحله هستید، چه پیامی می‌بینید و انتظار داشتید چه اتفاقی بیفتد. بعد از ثبت درخواست می‌توانید عکس یا فایل خطا را هم ارسال کنید.".format(data.get("subject", "پشتیبانی")), BACK_MENU)
                return
        if text in ("صفحه بعد ▶️", "◀️ صفحه قبل") and state in ("select_guide_article", "select_ticket_article"):
            category = data.get("category", "")
            page = int(data.get("page", 0))
            page = page + 1 if text == "صفحه بعد ▶️" else page - 1
            self._show_articles(chat_id, category, "ticket" if state == "select_ticket_article" else "guide", page)
            return
        if state in ("select_guide_category", "select_ticket_category"):
            mode = "ticket" if state == "select_ticket_category" else "guide"
            if text not in self.categories:
                self._send(chat_id, "لطفاً یکی از گزینه‌های منو را انتخاب کنید.", [[x] for x in self.categories] + [["⬅️ بازگشت به منوی اصلی"]])
                return
            if mode == "guide":
                self._show_articles(chat_id, text, "guide")
            else:
                self.store.set_state(chat_id, "select_ticket_article", {"category": text})
                self._show_articles(chat_id, text, "ticket")
            return
        if state in ("select_guide_article", "select_ticket_article"):
            category = data.get("category", "")
            article = next((x for x in self.articles_by_category.get(category, []) if x.get("title") == text), None)
            if not article:
                self._send(chat_id, "لطفاً یکی از موضوعات فهرست را انتخاب کنید.", [[str(x.get("title") or "موضوع")] for x in self.articles_by_category.get(category, [])] + [["⬅️ بازگشت به فهرست بخش‌ها"]])
                return
            if state == "select_guide_article":
                self._show_article_draft(chat_id, category, article)
            else:
                self.store.set_state(chat_id, "collect_ticket_description", {"category": category, "subject": article.get("title", "")})
                self._send(chat_id, "موضوع انتخاب شد: {}\n\nلطفاً مشکل را با جزئیات بنویسید. اگر لازم است، بعد از ایجاد درخواست می‌توانید عکس یا فایل خطا هم بفرستید.".format(article.get("title")), BACK_MENU)
            return
        if state == "collect_ticket_description":
            category, subject = data.get("category", "سایر"), data.get("subject", "سایر مشکلات")
            customer_context = self.store.get_customer_context(chat_id)
            code = self.store.create_ticket(chat_id, user, category, subject, text, customer_context)
            self.store.clear_customer_context(chat_id)
            self.store.clear_state(chat_id)
            summary = "درخواست جدید {}\nبخش: {}\nموضوع: {}\nمشتری در بله: {} (@{})\nشرح: {}\n\n{}".format(
                code, category, subject, user.get("first_name") or "نامشخص", user.get("username") or "ندارد", text,
                self._format_support_context(customer_context))
            staff_count = self.notify_staff(summary)
            self._send(chat_id, "✅ درخواست شما با موفقیت ثبت شد.\n\nکد پیگیری: {}\nموضوع: {}\n\nبرای افزودن عکس، فیلم یا فایل، آن را همین‌جا ارسال کنید. برای پیگیری، از منوی اصلی گزینه «پیگیری درخواست» را بزنید.{}".format(
                code, subject, "\nکارشناس پشتیبانی مطلع شد." if staff_count else "\nدرخواست ذخیره شد؛ اعلان کارشناسان هنوز تنظیم نشده است."), MAIN_MENU)
            return
        if state == "followup_code":
            ticket = self.store.get_ticket(text.upper())
            if not ticket or ticket["chat_id"] != chat_id or ticket["status"] != "open":
                self._send(chat_id, "کد پیگیری پیدا نشد یا درخواست بسته شده است. برای مشکل جدید، درخواست تازه ثبت کنید.", BACK_MENU)
                return
            self.store.set_state(chat_id, "followup_message", {"ticket_code": ticket["code"]})
            self._send(chat_id, "درخواست {} انتخاب شد. پیام یا توضیح تکمیلی خود را بفرستید؛ برای فایل هم می‌توانید مستقیماً پیوست ارسال کنید.".format(ticket["code"]), BACK_MENU)
            return
        if state == "followup_message":
            code = data.get("ticket_code", "")
            ticket = self.store.get_ticket(code)
            if not ticket or ticket["chat_id"] != chat_id or ticket["status"] != "open":
                self.store.clear_state(chat_id)
                self._send_main_menu(chat_id, "درخواست پیدا نشد. لطفاً دوباره پیگیری کنید.")
                return
            self.store.add_message(code, "customer", chat_id, "text", text)
            delivered = self.notify_staff("پیام تکمیلی برای درخواست {} دریافت شد:\n{}".format(code, text))
            self.store.clear_state(chat_id)
            self._send(chat_id, "پیام شما به پرونده {} اضافه شد.{}".format(code, " کارشناس مطلع شد." if delivered else " پیام ذخیره شد؛ اعلان کارشناسان هنوز تنظیم نشده است."), MAIN_MENU)
            return

        # Any additional text while an open case exists is stored as a follow-up.
        ticket = self.store.latest_open_ticket(chat_id)
        if ticket:
            self.store.add_message(ticket["code"], "customer", chat_id, "text", text)
            delivered = self.notify_staff("پیام جدید برای درخواست {}:\n{}".format(ticket["code"], text))
            self._send(chat_id, "پیام شما به درخواست {} پیوست شد.{}".format(ticket["code"], " کارشناس مطلع شد." if delivered else " پیام ذخیره شد؛ اعلان کارشناسان هنوز تنظیم نشده است."), MAIN_MENU)
        else:
            self._send_main_menu(chat_id, "برای ادامه، لطفاً از دکمه‌های منوی اصلی استفاده کنید.")

    def handle_update(self, update):
        message = update.get("message")
        if message:
            self.handle_message(message)
            return
        callback = update.get("callback_query")
        if callback and self.client:
            self.client.answer_callback_query(callback.get("id"), "برای انتخاب از دکمه‌های منو استفاده کنید.")

    def run_forever(self):
        if not self.started:
            self.startup()
        self.logger.info("ALMAS Service started. Bot username: @%s", self.bot_username)
        self.running = True
        offset = self.store.get_update_offset()
        backoff = 2
        while self.running:
            try:
                updates = self.client.get_updates(offset=offset, timeout=30, limit=50)
                for update in updates:
                    update_id = update.get("update_id")
                    try:
                        self.handle_update(update)
                    except Exception as exc:
                        # The exception text is not logged because transport errors may contain secrets.
                        self.logger.exception("پردازش یک آپدیت با خطای داخلی روبه‌رو شد: %s", type(exc).__name__)
                    if update_id is not None:
                        offset = int(update_id) + 1
                        self.store.save_update_offset(update_id)
                backoff = 2
            except BaleAPIError as exc:
                self.logger.warning("ارتباط ربات با بله موقتاً قطع شد: %s", str(exc))
                time.sleep(backoff)
                backoff = min(backoff * 2, 30)
            except KeyboardInterrupt:
                self.running = False
                break
            except Exception as exc:
                self.logger.exception("خطای داخلی سرویس: %s", type(exc).__name__)
                time.sleep(backoff)
                backoff = min(backoff * 2, 30)
        self.logger.info("ALMAS Service stopped.")

    def stop(self):
        self.running = False
