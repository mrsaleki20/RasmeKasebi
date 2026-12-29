# -*- coding: utf-8 -*-
"""مرکز راهنمایی و پشتیبانی آفلاین رسم کاسبی."""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import sys
import webbrowser
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from rasme_kasebi_persian import __version__
from rasme_kasebi_persian.ui.kodkhoda_layout import theme_colors, build_kodkhoda_button
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from rasme_kasebi_persian.ui.about_content import SUPPORT_BALE_URL, SUPPORT_BALE_USERNAME
from rasme_shared_core.persian_text import to_persian_digits, normalize_persian_display, fold_search_text


_PAGE_TITLE_MAP = {
    "داشبورد": "صفحه اصلی و داشبورد",
    "صفحه اصلی": "صفحه اصلی و داشبورد",
    "مشخصات بنگاه": "مشخصات بنگاه",
    "صندوق‌ها و حساب‌های بانکی": "صندوق‌ها و حساب‌های بانکی",
    "اشخاص و طرف‌حساب‌ها": "اشخاص و طرف‌حساب‌ها",
    "گروه کالاها": "گروه کالاها",
    "مدیریت کالاها": "مدیریت کالاها",
    "واحدهای اندازه‌گیری": "واحدهای اندازه‌گیری",
    "انبارها": "انبارها",
    "استعلامات آنلاین": "استعلامات آنلاین",
    "ثبت محموله امانی": "ثبت محموله جدید",
    "ثبت محموله جدید": "ثبت محموله جدید",
    "فهرست محموله‌ها": "فهرست محموله‌ها",
    "عودت بار": "ثبت و فهرست عودت بار",
    "ثبت و فهرست عودت بار": "ثبت و فهرست عودت بار",
    "فاکتور خرید": "فاکتور خرید",
    "برگشت از خرید": "برگشت از خرید",
    "فهرست خریدها": "فهرست خریدها",
    "فاکتور فروش": "فاکتور فروش",
    "ارسال نمونه کالا": "ارسال نمونه کالا",
    "پیش‌فاکتور فروش": "پیش‌فاکتور فروش",
    "برگشت از فروش": "برگشت از فروش",
    "فهرست فروش‌ها": "فهرست فاکتورهای فروش",
    "فهرست فاکتورهای فروش": "فهرست فاکتورهای فروش",
    "حواله تحویل": "حواله‌های تحویل",
    "حواله‌های تحویل": "حواله‌های تحویل",
    "پیگیری وضعیت تحویل کالا": "پیگیری وضعیت تحویل کالا",
    "دریافت": "دریافت",
    "پرداخت": "پرداخت",
    "سایر هزینه‌ها": "سایر هزینه‌ها",
    "عملیات چک": "عملیات چک",
    "عملیات بانک": "عملیات بانک",
    "گردش مالی فاکتورها": "گردش مالی فاکتورها",
    "اسناد حسابداری": "اسناد حسابداری",
    "دفتر حساب خریدار": "دفتر حساب خریدار",
    "حساب صاحبان بار": "حساب صاحبان بار",
    "حساب تأمین‌کنندگان": "حساب تأمین‌کنندگان",
    "مدیریت واسطه‌گر و پورسانت": "مدیریت واسطه‌گر و پورسانت",
    "گزارش فصلی مالیات بر ارزش افزوده": "گزارش فصلی مالیات بر ارزش افزوده",
    "تنظیمات مالیاتی": "تنظیمات مالیاتی",
    "تنظیمات پیام‌رسان بله": "تنظیمات پیام‌رسان بله",
    "صف پیام‌های خروجی": "صف پیام‌های خروجی",
    "گزارش ارسال‌ها": "گزارش ارسال‌ها",
    "باشگاه مشتریان": "نمای کلی باشگاه مشتریان",
    "نمای کلی باشگاه مشتریان": "نمای کلی باشگاه مشتریان",
    "رتبه‌بندی و عملکرد مشتریان": "رتبه‌بندی و عملکرد مشتریان",
    "گزارش محموله‌ها و صاحبان بار": "گزارش محموله‌ها و صاحبان بار",
    "گزارش موجودی انبار": "گزارش موجودی انبار",
    "موجودی کلی انبار": "گزارش موجودی انبار",
    "گزارش ورود و خروج کالا": "گزارش ورود و خروج کالا",
    "گزارش خرید و فروش": "گزارش خرید و فروش",
    "گزارش عودت‌ها": "گزارش عودت‌ها",
    "گزارش حواله‌های تحویل": "گزارش حواله‌های تحویل",
    "گزارش گردش کالا": "گزارش گردش کالا",
    "گزارش صورتحساب اشخاص": "گزارش صورتحساب اشخاص",
    "گزارش اسناد دریافتی و پرداختی": "گزارش اسناد دریافتی و پرداختی",
    "گزارش تراز سود و زیان": "گزارش تراز سود و زیان",
    "گزارش تراز کل": "گزارش تراز کل",
    "گزارش گردش صندوق و حساب‌های بانکی": "گزارش گردش صندوق و حساب‌های بانکی",
    "دفتر حق‌العمل و عملکرد صاحبان بار": "دفتر حق‌العمل و عملکرد صاحبان بار",
    "مدیریت مجوزها": "مدیریت مجوزها",
    "مجوز و فعال‌سازی": "مدیریت مجوزها",
    "درباره برنامه": "درباره نرم‌افزار",
    "درباره نرم‌افزار": "درباره نرم‌افزار",
    "کاربران و سطح دسترسی": "کاربران و سطح دسترسی",
    "خدمات تأیید شماره و احراز هویت": "خدمات تأیید شماره و احراز هویت",
    "تنظیمات نشست": "تنظیمات نشست",
    "پشتیبان‌گیری": "پشتیبان‌گیری",
    "ورود گروهی اطلاعات": "ورود گروهی اطلاعات",
    "تنظیمات چاپ": "تنظیمات چاپ",
    "مدیریت داشبورد": "مدیریت داشبورد",
    "پوسته ظاهری": "پوسته ظاهری",
    "تنظیم فونت و اندازه نوشته": "تنظیم فونت و اندازه نوشته",
    "مرکز راهنمای الماس": "مرکز راهنمایی و پشتیبانی",
}


_INTERNAL_PUBLICATION_NOTES = (
    "این متن با سورس یکپارچهٔ Stage",
    "این متن با سورس یکپارچه",
    "محتوای راهنما بر اساس سورس یکپارچه",
    "متن این راهنما با ساختار و منطق سورس",
    "متن این راهنما با سورس",
    "متن راهنما با سورس نسخهٔ فعلی بازبینی محتوایی شده است",
    "آزمون تصویری/عملی رابط نهایی",
    "آزمون تصویری/عملی همهٔ صفحه‌ها",
    "نیازمند تطبیق با نسخه نصب‌شده",
    "نیازمند تطبیق با نسخهٔ نصب‌شده",
)


def _parse_numbered_help_line(value):
    """Split a numbered Persian help step into a separate marker and body."""
    match = re.match(r"^\s*([0-9۰-۹٠-٩]+)\s*[.)\-٫]\s*(.+)$", str(value or "").strip())
    if not match:
        return None
    return to_persian_digits(match.group(1)), match.group(2).strip()


def _clean_public_help_text(value):
    """Remove internal editorial/QA notes and normalize customer-facing copy."""
    lines = []
    skip_note_paragraph = False
    for raw_line in str(value or "").splitlines():
        line = raw_line.strip()
        if not line:
            skip_note_paragraph = False
            lines.append("")
            continue
        if any(marker in line for marker in _INTERNAL_PUBLICATION_NOTES):
            skip_note_paragraph = True
            continue
        if skip_note_paragraph:
            continue
        lines.append(raw_line.rstrip())
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    text = text.replace("نسخه مرجع", "نسخه فعلی برنامه")
    text = text.replace("نسخهٔ مرجع", "نسخهٔ فعلی برنامه")
    return text


class HelpCenterRepository:
    """Loads the shared local help/FAQ catalog without network access."""

    def __init__(self, base_dir=None):
        if base_dir is None:
            package_root = Path(__file__).resolve().parents[1]
            base_dir = package_root / "assets" / "help_center" / "knowledge_base"
        self.base_dir = Path(base_dir).resolve()
        self.article_root = (self.base_dir / "articles").resolve()
        self.categories = []
        self.articles = []
        self.article_by_id = {}
        self.faq_categories = []
        self.faqs = []
        self.version = str(__version__)
        self.load_error = ""
        self._load()

    def _json(self, name):
        path = self.base_dir / name
        return json.loads(path.read_text(encoding="utf-8"))

    def _load(self):
        try:
            menu = self._json("menu_catalog.json")
            faqs = self._json("faq_catalog.json")
        except (OSError, ValueError, TypeError) as exc:
            self.load_error = "خواندن پرونده‌های راهنما ناموفق بود: {}".format(exc)
            return
        self.version = str((menu.get("reference_application") or {}).get("version") or __version__)
        for category_data in menu.get("categories", []):
            category_name = str(category_data.get("category") or "").strip()
            category_articles = []
            if not category_name:
                continue
            for raw in category_data.get("articles", []):
                article = dict(raw)
                article["category"] = category_name
                rel = str(article.get("content_file") or "").strip()
                article["content"] = self._read_article(rel)
                if not article.get("title"):
                    continue
                if article.get("publication_status") == "exclude_pending_latest_check":
                    # Only exclude a topic when no user guide is available.
                    if not article["content"]:
                        continue
                category_articles.append(article)
                self.articles.append(article)
                if article.get("id"):
                    self.article_by_id[str(article["id"])] = article
            if category_articles:
                self.categories.append({"title": category_name, "articles": category_articles})
        for category_data in faqs.get("categories", []):
            category_name = str(category_data.get("title") or "").strip()
            questions = []
            for faq in category_data.get("questions", []):
                q = str(faq.get("q") or "").strip()
                a = str(faq.get("a") or "").strip()
                if q and a:
                    item = {"q": q, "a": a, "category": category_name, "kind": "faq"}
                    questions.append(item)
                    self.faqs.append(item)
            if category_name and questions:
                self.faq_categories.append({"title": category_name, "questions": questions})

    def _read_article(self, relative):
        if not relative:
            return ""
        candidate = (self.base_dir / relative).resolve()
        try:
            candidate.relative_to(self.article_root)
        except ValueError:
            return ""
        try:
            return _clean_public_help_text(candidate.read_text(encoding="utf-8").strip())
        except OSError:
            return ""

    def guide_categories(self):
        return [x["title"] for x in self.categories]

    def faq_category_names(self):
        return [x["title"] for x in self.faq_categories]

    def guides_for_category(self, name):
        for item in self.categories:
            if item["title"] == name:
                return item["articles"]
        return []

    def faqs_for_category(self, name):
        for item in self.faq_categories:
            if item["title"] == name:
                return item["questions"]
        return []

    def find_guide(self, topic):
        query = str(topic or "").strip()
        if not query:
            return None
        query = _PAGE_TITLE_MAP.get(query, query)
        for article in self.articles:
            if article.get("title") == query:
                return article
        folded = fold_search_text(query)
        for article in self.articles:
            title = fold_search_text(article.get("title") or "")
            if folded and (folded in title or title in folded):
                return article
        for article in self.articles:
            if folded and folded in fold_search_text(article.get("source_description") or ""):
                return article
        return None

    def search_guides(self, query):
        q = fold_search_text(query)
        items = self.articles
        if not q:
            return items
        return [a for a in items if all(
            part in fold_search_text(" ".join((str(a.get("title") or ""), str(a.get("category") or ""), str(a.get("source_description") or ""), str(a.get("content") or ""))))
            for part in q.split()
        )]

    def search_faqs(self, query):
        q = fold_search_text(query)
        if not q:
            return self.faqs
        return [f for f in self.faqs if all(
            part in fold_search_text(" ".join((f["q"], f["a"], f["category"])))
            for part in q.split()
        )]


class HelpCenterFrame:
    """Offline search, detailed guidance, FAQs, and a consent-based support draft."""

    def __init__(self, parent, font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                 initial_topic=None, on_open_page=None, on_open_about=None,
                 data_directory="", current_page="داشبورد"):
        self.colors = theme_colors(theme_name)
        self.theme_name = theme_name
        self.font_family = font_family
        self.root = parent.winfo_toplevel()
        self.on_open_page = on_open_page
        self.on_open_about = on_open_about
        self.data_directory = str(data_directory or "")
        self.current_page = str(current_page or "داشبورد")
        self.repository = HelpCenterRepository()
        self.mode = "guide"
        self.current_category = ""
        self.current_item = None
        self._loading_lists = False
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._build()
        self._populate_categories()
        if initial_topic:
            self.open_topic(initial_topic)
        elif self.repository.articles:
            self._select_first_item()
        elif self.repository.faqs:
            self.set_mode("faq")
        else:
            self._show_text("راهنما در دسترس نیست", self.repository.load_error or "پرونده‌های محتوای راهنما در بسته برنامه پیدا نشدند.")

    def _build(self):
        """Build a readable, three-pane RTL help and support workspace."""
        colors = self.colors

        # Brand header: a clear product area instead of an unlabelled tool panel.
        hero = tk.Frame(self.frame, bg=colors["navy"], padx=14, pady=9)
        hero.pack(fill="x", padx=6, pady=(5, 7))
        tk.Label(
            hero, text="مرکز راهنمایی و پشتیبانی", font=(self.font_family, 14, "bold"),
            bg=colors["navy"], fg="#FFFFFF", anchor="e", justify="right",
        ).pack(fill="x")
        self.hero_subtitle = self._new_directional_text_block(
            hero,
            "آموزش روشن و مرحله‌به‌مرحلهٔ رسم کاسبی، پاسخ پرسش‌ها و راه ارتباط با پشتیبانی گروه تجاری الماس",
            (self.font_family, 9), "#F3E9C4", colors["navy"], 1100, padx=0, pady=0,
        )
        self.hero_subtitle.pack(fill="x", pady=(2, 0))
        hero.bind("<Configure>", lambda event: self._resize_directional_text_block(
            self.hero_subtitle, max(260, event.width - 30)), add="+")

        search_panel = tk.Frame(self.frame, bg=colors["surface"], highlightbackground=colors["border"], highlightthickness=1)
        search_panel.pack(fill="x", padx=6, pady=(0, 6))
        search_row = tk.Frame(search_panel, bg=colors["surface"], padx=8, pady=7)
        search_row.pack(fill="x")
        tk.Label(
            search_row, text="جست‌وجو", font=(self.font_family, 10, "bold"),
            bg=colors["surface"], fg=colors["text"], anchor="e",
        ).pack(side="right", padx=(4, 8))
        self.search_var = tk.StringVar(value="")
        self.search_entry = tk.Entry(
            search_row, textvariable=self.search_var, font=(self.font_family, 10),
            justify="right", relief="solid", bd=1, bg=colors["input"],
            fg=colors["text"], insertbackground=colors["text"],
        )
        self.search_entry.pack(side="right", fill="x", expand=True, padx=4, ipady=6)
        self.search_entry.bind("<KeyRelease>", self._on_search, add="+")
        self._make_button(search_row, "پاک‌کردن جست‌وجو", self._clear_search, style="plain").pack(side="left", padx=3)

        modes = tk.Frame(self.frame, bg=colors["background"])
        modes.pack(fill="x", padx=8, pady=(0, 6))
        self.guide_mode_button = self._make_button(
            modes, "آموزش‌های نرم‌افزار", lambda: self.set_mode("guide"), style="primary")
        self.guide_mode_button.pack(side="right", padx=(0, 5))
        self.faq_mode_button = self._make_button(
            modes, "پرسش‌های پرتکرار", lambda: self.set_mode("faq"), style="plain")
        self.faq_mode_button.pack(side="right", padx=5)
        self.support_mode_button = self._make_button(
            modes, "ثبت درخواست پشتیبانی", self.open_support_draft, style="plain")
        self.support_mode_button.pack(side="right", padx=5)
        self.mode_note = self._new_directional_text_block(
            modes,
            "آموزش و جست‌وجو بدون اینترنت در دسترس است؛ برای گفت‌وگوی زنده و ارسال درخواست، اتصال اینترنت لازم است.",
            (self.font_family, 8), colors["muted"], colors["background"], 650,
        )
        self.mode_note.pack(side="left", padx=5, fill="x", expand=True)
        modes.bind("<Configure>", lambda event: self._resize_directional_text_block(
            self.mode_note, max(220, event.width - 330)), add="+")

        body = tk.Frame(self.frame, bg=colors["background"])
        body.pack(fill="both", expand=True, padx=6, pady=2)
        body.grid_columnconfigure(0, weight=1, minsize=460)
        body.grid_columnconfigure(1, weight=0, minsize=310)
        body.grid_columnconfigure(2, weight=0, minsize=185)
        body.grid_rowconfigure(0, weight=1)

        # Right pane: categories.
        self.category_panel = tk.Frame(
            body, bg=colors["surface"], highlightbackground=colors["border"], highlightthickness=1)
        self.category_panel.configure(width=185)
        self.category_panel.grid_propagate(False)
        self.category_panel.grid(row=0, column=2, sticky="nsew", padx=(4, 0))
        tk.Label(
            self.category_panel, text="موضوعات اصلی", font=(self.font_family, 10, "bold"),
            bg=colors["navy"], fg="#FFFFFF", anchor="e", padx=9, pady=7,
        ).pack(fill="x")
        self.category_summary = self._new_directional_text_block(
            self.category_panel, "بخش‌های راهنما", (self.font_family, 8),
            colors["muted"], colors["surface"], 160, padx=8, pady=4,
        )
        self.category_summary.pack(fill="x")
        cat_holder = tk.Frame(self.category_panel, bg=colors["surface"])
        cat_holder.pack(fill="both", expand=True, padx=4, pady=4)
        self.category_list = tk.Listbox(
            cat_holder, font=(self.font_family, 9), justify="right", activestyle="none",
            bg=colors["surface"], fg=colors["text"], selectbackground=colors["accent_soft"],
            selectforeground=colors["text"], highlightthickness=0, relief="flat",
            exportselection=False, borderwidth=0,
        )
        cat_scroll = ttk.Scrollbar(cat_holder, orient="vertical", command=self.category_list.yview)
        self.category_list.configure(yscrollcommand=cat_scroll.set)
        cat_scroll.pack(side="left", fill="y")
        self.category_list.pack(side="right", fill="both", expand=True)
        self.category_list.bind("<<ListboxSelect>>", self._on_category_select, add="+")

        # Middle pane: cards with title and explanation, not a narrow single-line list.
        self.topic_panel = tk.Frame(
            body, bg=colors["surface"], highlightbackground=colors["border"], highlightthickness=1)
        self.topic_panel.configure(width=310)
        self.topic_panel.grid_propagate(False)
        self.topic_panel.grid(row=0, column=1, sticky="nsew", padx=4)
        self.topic_header = self._new_directional_text_block(
            self.topic_panel, "آموزش‌های این موضوع", (self.font_family, 10, "bold"),
            "#FFFFFF", colors["navy"], 275, padx=9, pady=7,
        )
        self.topic_header.pack(fill="x")
        topic_holder = tk.Frame(self.topic_panel, bg=colors["surface"])
        topic_holder.pack(fill="both", expand=True, padx=3, pady=3)
        self.topic_canvas = tk.Canvas(
            topic_holder, bg=colors["surface"], highlightthickness=0, borderwidth=0,
            yscrollincrement=24,
        )
        topic_scroll = ttk.Scrollbar(topic_holder, orient="vertical", command=self.topic_canvas.yview)
        self.topic_canvas.configure(yscrollcommand=topic_scroll.set)
        topic_scroll.pack(side="left", fill="y")
        self.topic_canvas.pack(side="right", fill="both", expand=True)
        self.topic_cards_inner = tk.Frame(self.topic_canvas, bg=colors["surface"])
        self.topic_cards_window = self.topic_canvas.create_window(
            (0, 0), window=self.topic_cards_inner, anchor="nw")
        self.topic_cards_inner.bind(
            "<Configure>", lambda _event: self.topic_canvas.configure(scrollregion=self.topic_canvas.bbox("all")))
        self.topic_canvas.bind("<Configure>", self._resize_topic_cards, add="+")
        self.topic_canvas.bind("<MouseWheel>", self._scroll_topic_cards, add="+")
        self._topic_card_frames = []
        self._topic_card_labels = []

        # Left pane: large reading area with individually rendered step numbers.
        self.content_panel = tk.Frame(
            body, bg=colors["surface"], highlightbackground=colors["border"], highlightthickness=1,
            width=700,
        )
        self.content_panel.grid_propagate(False)
        self.content_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        self.content_title = self._new_directional_text_block(
            self.content_panel, "راهنمای انتخاب‌شده", (self.font_family, 12, "bold"),
            "#FFFFFF", colors["navy"], 620, padx=12, pady=8,
        )
        self.content_title.pack(fill="x")
        self.content_meta = self._new_directional_text_block(
            self.content_panel, "", (self.font_family, 8),
            colors["muted"], colors["surface"], 620, padx=12, pady=2,
        )
        self.content_meta.pack(fill="x", padx=12, pady=(6, 2))
        self.content_panel.bind("<Configure>", self._resize_content_header_blocks, add="+")
        text_holder = tk.Frame(self.content_panel, bg=colors["surface"])
        text_holder.pack(fill="both", expand=True, padx=8, pady=(3, 7))
        self.content_canvas = tk.Canvas(
            text_holder, bg=colors["surface"], highlightthickness=0, borderwidth=0,
            yscrollincrement=24,
        )
        content_scroll = ttk.Scrollbar(text_holder, orient="vertical", command=self.content_canvas.yview)
        self.content_canvas.configure(yscrollcommand=content_scroll.set)
        content_scroll.pack(side="left", fill="y")
        self.content_canvas.pack(side="right", fill="both", expand=True)
        self.content_inner = tk.Frame(self.content_canvas, bg=colors["surface"])
        self.content_window = self.content_canvas.create_window(
            (0, 0), window=self.content_inner, anchor="nw")
        self.content_inner.bind(
            "<Configure>", lambda _event: self.content_canvas.configure(scrollregion=self.content_canvas.bbox("all")))
        self.content_canvas.bind("<Configure>", self._resize_content_body, add="+")
        self.content_canvas.bind("<MouseWheel>", self._scroll_content_body, add="+")
        self._content_wrap_labels = []
        self._current_body_text = ""

        bottom = tk.Frame(self.frame, bg=colors["background"])
        bottom.pack(fill="x", padx=8, pady=(5, 7))
        self._make_button(bottom, "رفتن به بخش برنامه", self.open_related_page, style="primary").pack(side="right", padx=(0, 4))
        self._make_button(bottom, "کپی متن آموزش", self.copy_current_content, style="plain").pack(side="right", padx=4)
        self._make_button(bottom, "ساخت درخواست پشتیبانی", self.open_support_draft, style="plain").pack(side="right", padx=4)
        self._make_button(bottom, "کپی اطلاعات تشخیصی", self.copy_diagnostics, style="plain").pack(side="left", padx=4)
        self._make_button(bottom, "ورود به ربات پشتیبانی بله", self.open_support_bot, style="plain").pack(side="left", padx=4)
        self._make_button(bottom, "ارسال امن اطلاعات برنامه", self.open_about_for_secure_send, style="plain").pack(side="left", padx=4)

    def _resize_topic_cards(self, event):
        try:
            self.topic_canvas.itemconfigure(self.topic_cards_window, width=max(150, event.width))
        except tk.TclError:
            pass
        width = max(145, event.width - 22)
        for block in getattr(self, "_topic_card_labels", []):
            self._resize_directional_text_block(block, width)

    def _scroll_topic_cards(self, event):
        try:
            self.topic_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except (tk.TclError, AttributeError, TypeError):
            pass
        return "break"

    def _resize_content_body(self, event):
        try:
            self.content_canvas.itemconfigure(self.content_window, width=max(250, event.width))
        except tk.TclError:
            pass
        width = max(240, event.width - 78)
        for block in getattr(self, "_content_wrap_labels", []):
            self._resize_directional_text_block(block, width - 18)

    def _scroll_content_body(self, event):
        try:
            self.content_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except (tk.TclError, AttributeError, TypeError):
            pass
        return "break"

    def _make_button(self, parent, title, command, style="plain"):
        primary = style == "primary"
        return build_kodkhoda_button(
            parent, title, command, self.font_family, self.theme_name,
            primary=primary, variant="primary" if primary else "secondary",
            font=(self.font_family, 8, "bold"), relief="flat", bd=0,
            padx=8, pady=5, cursor="hand2", takefocus=1,
        )

    def _populate_categories(self, preserve=None):
        self._loading_lists = True
        try:
            self.category_list.delete(0, "end")
            names = self.repository.guide_categories() if self.mode == "guide" else self.repository.faq_category_names()
            query = self.search_var.get().strip()
            if query:
                hits = self.repository.search_guides(query) if self.mode == "guide" else self.repository.search_faqs(query)
                allowed = {x.get("category", "") for x in hits}
                names = [name for name in names if name in allowed]
                self._search_hits = hits
                visible_count = len(hits)
            else:
                self._search_hits = None
                visible_count = (sum(len(x.get("articles", [])) for x in self.repository.categories)
                                 if self.mode == "guide" else
                                 sum(len(x.get("questions", [])) for x in self.repository.faq_categories))
            for name in names:
                self.category_list.insert("end", name)
            noun = "آموزش" if self.mode == "guide" else "پرسش"
            self._set_directional_block_text(
                self.category_summary,
                "{} دسته  •  {} {}{} در این فهرست".format(
                    to_persian_digits(len(names)), to_persian_digits(visible_count), noun,
                    " پیدا شد" if query else ""),
            )
            if names:
                target = preserve if preserve in names else names[0]
                index = names.index(target)
                self.category_list.selection_set(index)
                self.category_list.activate(index)
                self.current_category = target
            else:
                self.current_category = ""
            self._populate_topics()
        finally:
            self._loading_lists = False

    def _item_summary(self, item):
        """Return a short, plain-language explanation for a topic card."""
        if item.get("kind") == "faq":
            raw = _clean_public_help_text(str(item.get("a") or ""))
        else:
            raw = _clean_public_help_text(str(item.get("source_description") or "").strip())
            if not raw:
                content = _clean_public_help_text(str(item.get("content") or ""))
                lines = [line.strip() for line in content.splitlines() if line.strip()]
                for line in lines:
                    if line.startswith(("📚", "نسخهٔ راهنما", "مسیر ورود", "مرحله ")):
                        continue
                    if re.match(r"^[0-9۰-۹٠-٩]+\s*[.)\-]\s*", line):
                        continue
                    raw = line
                    break
        raw = normalize_persian_display(raw).strip()
        raw = re.sub(r"\s+", " ", raw)
        # Keep enough context for the user to distinguish similar screens.
        # Cards wrap to the available panel width; truncate only very long copy.
        if len(raw) > 230:
            cut = raw[:220]
            sentence_end = max(cut.rfind(". "), cut.rfind("؛ "), cut.rfind("؟ "))
            if sentence_end >= 110:
                raw = cut[:sentence_end + 1]
            else:
                raw = cut.rsplit(" ", 1)[0].rstrip("،؛: ") + "…"
        return raw or "برای مشاهدهٔ شرح کامل و مراحل انجام کار، این موضوع را انتخاب کنید."

    def _populate_topics(self, preserve_title=None):
        if not hasattr(self, "topic_cards_inner"):
            return
        self._loading_lists = True
        try:
            for widget in self.topic_cards_inner.winfo_children():
                widget.destroy()
            self._topic_card_frames = []
            self._topic_card_labels = []
            query = self.search_var.get().strip()
            if self.mode == "guide":
                items = self.repository.search_guides(query) if query else self.repository.guides_for_category(self.current_category)
                if query:
                    items = [x for x in items if x.get("category") == self.current_category]
                title_key = "title"
                self._set_directional_block_text(
                    self.topic_header, "آموزش‌های این موضوع  ({})".format(to_persian_digits(len(items))))
            else:
                items = self.repository.search_faqs(query) if query else self.repository.faqs_for_category(self.current_category)
                if query:
                    items = [x for x in items if x.get("category") == self.current_category]
                title_key = "q"
                self._set_directional_block_text(
                    self.topic_header, "پرسش‌های این موضوع  ({})".format(to_persian_digits(len(items))))
            self._visible_items = items
            selected_index = 0
            if preserve_title:
                for index, item in enumerate(items):
                    if item.get(title_key) == preserve_title:
                        selected_index = index
                        break
            if not items:
                empty = self._new_directional_text_block(
                    self.topic_cards_inner,
                    "موردی در این دسته پیدا نشد.\nعبارت جست‌وجو را کوتاه‌تر کنید یا دستهٔ دیگری را انتخاب کنید.",
                    (self.font_family, 9), self.colors["muted"], self.colors["surface"],
                    260, padx=10, pady=12,
                )
                empty.pack(fill="x", padx=4, pady=4)
                self._topic_card_labels.append(empty)
                self.current_item = None
                self._show_text("موردی پیدا نشد", "عبارت جست‌وجو را کوتاه‌تر کنید یا دستهٔ دیگری را انتخاب کنید.")
                return
            for index, item in enumerate(items):
                bg = self.colors["accent_soft"] if index == selected_index else self.colors["surface"]
                card = tk.Frame(
                    self.topic_cards_inner, bg=bg, highlightbackground=self.colors["border"],
                    highlightthickness=1, cursor="hand2", padx=8, pady=6,
                )
                card.pack(fill="x", padx=4, pady=3)
                title = self._new_directional_text_block(
                    card, normalize_persian_display(item.get(title_key, "موضوع")),
                    (self.font_family, 9, "bold"), self.colors["text"], bg, 205,
                )
                title.pack(fill="x")
                summary = self._new_directional_text_block(
                    card, self._item_summary(item), (self.font_family, 8),
                    self.colors["muted"], bg, 205, pady=3,
                )
                summary.pack(fill="x", pady=(3, 0))
                self._topic_card_frames.append(card)
                self._topic_card_labels.extend([title, summary])
                def bind_card_clicks(widget, topic_index=index):
                    widget.bind("<Button-1>", lambda _event, i=topic_index: self._select_topic_index(i), add="+")
                    for child in widget.winfo_children():
                        bind_card_clicks(child, topic_index)
                bind_card_clicks(card)
            self.topic_cards_inner.update_idletasks()
            self.topic_canvas.configure(scrollregion=self.topic_canvas.bbox("all"))
            self.topic_canvas.yview_moveto(0)
            self._select_topic_index(selected_index)
        finally:
            self._loading_lists = False

    def _select_topic_index(self, index):
        if not (0 <= int(index) < len(getattr(self, "_visible_items", []))):
            return
        index = int(index)
        self.current_item = self._visible_items[index]
        for card_index, card in enumerate(self._topic_card_frames):
            bg = self.colors["accent_soft"] if card_index == index else self.colors["surface"]
            try:
                card.configure(bg=bg)
                stack = list(card.winfo_children())
                while stack:
                    child = stack.pop()
                    stack.extend(child.winfo_children())
                    try:
                        if "bg" in child.keys():
                            child.configure(bg=bg)
                    except (tk.TclError, AttributeError):
                        pass
            except tk.TclError:
                pass
        self._show_item(self.current_item)

    def _on_category_select(self, _event=None):
        if self._loading_lists:
            return
        selection = self.category_list.curselection()
        if not selection:
            return
        self.current_category = self.category_list.get(selection[0])
        self._populate_topics()

    def _on_topic_select(self, _event=None):
        # Topic selection is handled by the wrapped, descriptive topic cards.
        return None

    def _on_search(self, _event=None):
        old_category = self.current_category
        self._populate_categories(preserve=old_category)

    def _clear_search(self):
        self.search_var.set("")
        self._populate_categories()
        self.search_entry.focus_set()

    def set_mode(self, mode):
        self.mode = "faq" if mode == "faq" else "guide"
        self.guide_mode_button.configure(bg=self.colors["accent"] if self.mode == "guide" else self.colors["button"])
        self.faq_mode_button.configure(bg=self.colors["accent"] if self.mode == "faq" else self.colors["button"])
        self._populate_categories()

    def _select_first_item(self):
        if not self.repository.categories:
            self.set_mode("faq")
            return
        self.category_list.selection_set(0)
        self.current_category = self.category_list.get(0)
        self._populate_topics()

    def open_topic(self, topic):
        article = self.repository.find_guide(topic)
        if article is None:
            self.search_var.set(str(topic or ""))
            self.set_mode("guide")
            self._populate_categories()
            return
        self.mode = "guide"
        self.guide_mode_button.configure(bg=self.colors["accent"])
        self.faq_mode_button.configure(bg=self.colors["button"])
        self.search_var.set("")
        self.current_category = article.get("category", "")
        self._populate_categories(preserve=self.current_category)
        self._populate_topics(preserve_title=article.get("title"))

    def _show_item(self, item):
        self.current_item = item
        if item.get("kind") == "faq":
            title = item.get("q", "پرسش پرتکرار")
            body = "پاسخ\n{}".format(item.get("a", ""))
            self._set_directional_block_text(
                self.content_meta,
                "{}  |  پرسش پرتکرار".format(normalize_persian_display(item.get("category", ""))))
            self._show_text(title, body)
            return
        title = item.get("title", "راهنما")
        body = item.get("content", "") or item.get("source_description", "شرح این آموزش در دسترس نیست.")
        # Do not expose internal editorial status, source stage, or development QA notes.
        self._set_directional_block_text(
            self.content_meta,
            "{}  |  راهنمای رسم کاسبی نسخهٔ {}".format(
                normalize_persian_display(item.get("category", "")),
                to_persian_digits(self.repository.version),
            ))
        self._show_text(title, body)

    def _set_directional_block_text(self, block, text):
        from rasme_kasebi_persian.ui.rtl_text_runs import render_directional_text_block
        width = max(180, int(getattr(block, "_rasme_directional_max_width", 620) or 620))
        render_directional_text_block(block, text=normalize_persian_display(str(text or "")), max_width=width)

    def _resize_content_header_blocks(self, event):
        width = max(240, int(event.width) - 28)
        self._resize_directional_text_block(self.content_title, width)
        self._resize_directional_text_block(self.content_meta, width)

    def _new_directional_text_block(self, parent, text, font, foreground, background,
                                    max_width, padx=0, pady=0):
        """Render long support prose using warning-dialog directional runs."""
        from rasme_kasebi_persian.ui.rtl_text_runs import create_directional_text_block
        return create_directional_text_block(
            parent, text, font, foreground, background, max_width, padx=padx, pady=pady,
        )

    def _resize_directional_text_block(self, block, width):
        try:
            from rasme_kasebi_persian.ui.rtl_text_runs import render_directional_text_block
            current_width = max(180, int(width))
            previous = int(getattr(block, "_rasme_directional_max_width", 620) or 620)
            if abs(current_width - previous) < 20:
                return
            render_directional_text_block(block, max_width=current_width)
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    def _is_section_heading(self, line):
        value = str(line or "").strip()
        if not value:
            return False
        known = {
            "مسیر ورود", "مسیر ورود و ثبت شخص", "اطلاعات تماس", "ذخیره", "ذخیره اطلاعات",
            "ویرایش و مدیریت", "جست‌وجو و پالایش", "ثبت واحد جدید", "جست‌وجو و ویرایش",
            "نکات مهم", "نکته‌های مهم", "نکته‌های بسیار مهم", "مراحل کار",
            "خروجی مورد انتظار", "خطاهای رایج", "اگر مشکل حل نشد", "پرسش", "پاسخ",
            "گروه‌های قابل مشاهده", "نحوه استفاده در نسخه فعلی", "تنظیمات مالی",
            "مراحل استفاده", "مراحل انجام کار", "پیش‌نیازها", "قبل از شروع",
            "کاربرد این بخش", "نتیجه مورد انتظار", "توجه", "یادآوری",
            "کنترل پیش از ذخیره", "کنترل پس از ثبت", "روش بررسی نتیجه",
            "مرحله اول: هویت تجاری و قانونی", "مرحله دوم: اطلاعات تماس", "مرحله سوم: نشانی",
            "مرحله چهارم: لوگوی اختصاصی", "کنترل پروندهٔ طرف حساب", "کنترل انبار مقصد",
            "کنترل افتتاحیه و گردش", "کنترل ضریب تبدیل", "کنترل نتیجه",
        }
        starts_as_heading = value.startswith((
            "مرحله اول:", "مرحله دوم:", "مرحله سوم:", "مرحله چهارم:",
            "مرحله پنجم:", "جزئیات تکمیلی", "کنترل ", "تعریف ", "ثبت ", "مدیریت ",
            "وضعیت ", "نحوه ", "روش ", "مراحل ", "نکته ", "خطای ",
            "پیش‌نیاز ", "خروجی ", "کاربرد ",
        ))
        return value in known or value.endswith(":") or (starts_as_heading and len(value) <= 90)

    def _show_text(self, title, body):
        # Title/meta are short single captions. Full article text is rendered
        # as explicit direction-aware runs, matching the warning-dialog layout.
        self._set_directional_block_text(self.content_title, normalize_persian_display(str(title)))
        raw_body = _clean_public_help_text(str(body or ""))
        self._current_body_text = raw_body
        self._content_wrap_labels = []
        for widget in self.content_inner.winfo_children():
            widget.destroy()
        width = max(240, self.content_canvas.winfo_width() - 78)
        lines = raw_body.splitlines()
        visible_lines = []
        for line in lines:
            value = normalize_persian_display(line).strip()
            if value.startswith("📚 راهنمای") or value.startswith("نسخهٔ راهنما:"):
                continue
            visible_lines.append(value)
        row_index = 0
        for line in visible_lines:
            if not line:
                spacer = tk.Frame(self.content_inner, bg=self.colors["surface"], height=5)
                spacer._rasme_rtl_text_locked = True
                spacer.grid(row=row_index, column=0, sticky="ew")
                spacer.grid_propagate(False)
                row_index += 1
                continue

            parsed_step = _parse_numbered_help_line(line)
            bullet_match = re.match(r"^\s*[•●▪]\s*(.+)$", line)
            row = tk.Frame(self.content_inner, bg=self.colors["surface"], padx=3, pady=3)
            row._rasme_rtl_text_locked = True
            row.grid(row=row_index, column=0, sticky="ew")
            row.grid_columnconfigure(0, weight=1)
            if parsed_step:
                number, text_value = parsed_step
                block = self._new_directional_text_block(
                    row, text_value, (self.font_family, 9), self.colors["text"],
                    self.colors["surface"], width - 18, padx=7, pady=3,
                )
                block.grid(row=0, column=0, sticky="ew")
                badge = tk.Label(
                    row, text=to_persian_digits(number), font=(self.font_family, 9, "bold"),
                    bg=self.colors["accent_soft"], fg=self.colors["text"],
                    anchor="center", width=3, padx=3, pady=3,
                )
                badge._rasme_rtl_text_locked = True
                badge.grid(row=0, column=1, sticky="ne", padx=(5, 1))
                self._content_wrap_labels.append(block)
            elif bullet_match:
                text_value = bullet_match.group(1).strip()
                block = self._new_directional_text_block(
                    row, text_value, (self.font_family, 9), self.colors["text"],
                    self.colors["surface"], width - 18, padx=7, pady=3,
                )
                block.grid(row=0, column=0, sticky="ew")
                marker = tk.Label(
                    row, text="•", font=(self.font_family, 11, "bold"),
                    bg=self.colors["surface"], fg=self.colors["accent"],
                    anchor="ne", padx=5, pady=3,
                )
                marker._rasme_rtl_text_locked = True
                marker.grid(row=0, column=1, sticky="ne")
                self._content_wrap_labels.append(block)
            elif self._is_section_heading(line):
                separator = tk.Frame(row, bg=self.colors["border"], height=1)
                separator._rasme_rtl_text_locked = True
                separator.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(5, 4))
                block = self._new_directional_text_block(
                    row, line.rstrip(":"), (self.font_family, 10, "bold"), self.colors["navy"],
                    self.colors["surface"], width - 18, padx=7, pady=4,
                )
                block.grid(row=1, column=0, columnspan=2, sticky="ew")
                self._content_wrap_labels.append(block)
            else:
                block = self._new_directional_text_block(
                    row, line, (self.font_family, 9), self.colors["text"],
                    self.colors["surface"], width - 18, padx=7, pady=3,
                )
                block.grid(row=0, column=0, columnspan=2, sticky="ew")
                self._content_wrap_labels.append(block)
            row_index += 1
        self.content_inner.grid_columnconfigure(0, weight=1)
        self.content_inner.update_idletasks()
        self.content_canvas.configure(scrollregion=self.content_canvas.bbox("all"))
        self.content_canvas.yview_moveto(0)
        self._resize_content_body(type("ResizeEvent", (), {"width": self.content_canvas.winfo_width()})())

    def copy_current_content(self):
        text = self._current_body_text.strip()
        if not text:
            messagebox.showinfo("کپی آموزش", "متنی برای کپی‌کردن وجود ندارد.", parent=self.frame)
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(normalize_persian_display(text))
            self.root.update_idletasks()
            messagebox.showinfo("کپی آموزش", "متن آموزش کپی شد.", parent=self.frame)
        except tk.TclError as exc:
            messagebox.showerror("کپی آموزش", "کپی متن انجام نشد: {}".format(exc), parent=self.frame)

    def _selected_help_title(self):
        item = self.current_item or {}
        return str(item.get("title") or item.get("q") or self.current_page)

    def open_related_page(self):
        """Navigate only to a screen explicitly declared for the selected guide."""
        if not callable(self.on_open_page):
            messagebox.showinfo("بازکردن بخش", "مسیر رفتن به بخش مرتبط در دسترس نیست.", parent=self.frame)
            return
        item = self.current_item or {}
        if item.get("kind") == "faq":
            guide = self.repository.find_guide(item.get("q", ""))
            if guide is None:
                messagebox.showinfo(
                    "بخش مرتبط",
                    "برای این پاسخ، صفحهٔ مستقلی در نسخهٔ جاری مشخص نشده است. متن پاسخ را دنبال کنید یا از «ساخت درخواست آفلاین» برای ثبت سؤال کمک بگیرید.",
                    parent=self.frame,
                )
                return
            item = guide
        target = str(item.get("target_page") or "").strip()
        if not target:
            messagebox.showinfo(
                "بخش مرتبط آماده نیست",
                "برای این آموزش میانبر مستقیمی به صفحهٔ برنامه در نظر گرفته نشده است. مراحل همین راهنما را دنبال کنید؛ اگر پاسخ‌تان را پیدا نکردید، درخواست پشتیبانی بسازید.",
                parent=self.frame,
            )
            return
        self.on_open_page(target)

    def open_support_bot(self):
        try:
            opened = webbrowser.open(SUPPORT_BALE_URL, new=2)
        except Exception:
            opened = False
        if not opened:
            messagebox.showwarning("ربات پشتیبانی بله", "بازکردن بله انجام نشد. در برنامه بله شناسهٔ {} را جست‌وجو کنید. برای ارتباط زنده، اینترنت لازم است.".format(SUPPORT_BALE_USERNAME), parent=self.frame)

    def open_about_for_secure_send(self):
        if callable(self.on_open_about):
            self.on_open_about()
        else:
            messagebox.showinfo("ارسال اطلاعات", "از منوی تنظیمات، صفحهٔ «درباره نرم‌افزار» را باز کنید و برای ارسال اطلاعات از دکمهٔ رسمی همان صفحه استفاده کنید.", parent=self.frame)

    def _diagnostic_text(self):
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        lines = [
            "گزارش تشخیصی کم‌خطر برای پشتیبانی رسم کاسبی",
            "شناسه قالب: ALMAS-LOCAL-DIAGNOSTIC/1",
            "نام نرم‌افزار: رسم کاسبی",
            "نسخه نرم‌افزار: {}".format(__version__),
            "صفحه هنگام تهیه گزارش: {}".format(self.current_page),
            "سیستم عامل: {}".format(platform.platform()),
            "نسخه Python: {}.{}.{}".format(sys.version_info.major, sys.version_info.minor, sys.version_info.micro),
            "زمان تهیه گزارش (محلی): {}".format(now),
            "یادآوری: این متن شامل دیتابیس، رمزها، توکن‌ها، کلید مجوز، مسیر پرونده‌های داده یا اطلاعات مالی نیست.",
        ]
        return "\n".join(lines)

    def copy_diagnostics(self):
        diagnostic = self._diagnostic_text()
        accepted = ask_yes_no(
            "تأیید کپی اطلاعات تشخیصی",
            "اطلاعات زیر فقط در حافظهٔ کپی ویندوز قرار می‌گیرد و به اینترنت یا ربات ارسال نمی‌شود.\n\n{}\n\nآیا کپی شود؟".format(diagnostic),
            parent=self.frame,
        )
        if not accepted:
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(diagnostic)
            self.root.update_idletasks()
            messagebox.showinfo("اطلاعات تشخیصی", "متن تشخیصی کپی شد. برای ارسال، آن را خودتان در گفت‌وگوی ربات پشتیبانی جای‌گذاری کنید.", parent=self.frame)
        except tk.TclError as exc:
            messagebox.showerror("اطلاعات تشخیصی", "کپی متن انجام نشد: {}".format(exc), parent=self.frame)

    def _draft_root(self):
        if self.data_directory:
            return Path(self.data_directory).expanduser() / "support_drafts"
        if os.name == "nt":
            base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Local")
            return Path(base) / "ALMAS GROUP" / "Rasme Kasebi" / "support_drafts"
        return Path.home() / ".local" / "share" / "rasme-kasebi" / "support_drafts"

    def open_support_draft(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("پیش‌نویس آفلاین درخواست پشتیبانی")
        dialog.configure(bg=self.colors["background"])
        dialog.transient(self.root)
        dialog.geometry("760x570")
        dialog.minsize(580, 420)
        try:
            dialog.grab_set()
        except tk.TclError:
            pass
        outer = tk.Frame(dialog, bg=self.colors["background"], padx=12, pady=10)
        outer.pack(fill="both", expand=True)
        self._new_directional_text_block(
            outer,
            "این فرم بدون اینترنت کار می‌کند. تا وقتی خودتان متن یا فایل را در بله ارسال نکنید، چیزی برای پشتیبانی فرستاده نمی‌شود.",
            (self.font_family, 9, "bold"), self.colors["text"], self.colors["background"],
            700, padx=0, pady=0,
        ).pack(fill="x", pady=(0, 8))
        self._new_directional_text_block(
            outer, "موضوع درخواست", (self.font_family, 9, "bold"),
            self.colors["text"], self.colors["background"], 700,
        ).pack(fill="x", pady=(0, 2))
        subject_var = tk.StringVar(value=self._selected_help_title())
        subject_entry = tk.Entry(outer, textvariable=subject_var, font=(self.font_family, 10), justify="right", relief="solid", bd=1, bg=self.colors["input"], fg=self.colors["text"])
        subject_entry.pack(fill="x", pady=(2, 8), ipady=4)
        self._new_directional_text_block(
            outer, "شرح مشکل (چه کاری انجام دادید، چه پیامی دیدید و چه نتیجه‌ای انتظار داشتید؟)",
            (self.font_family, 9, "bold"), self.colors["text"], self.colors["background"], 700,
        ).pack(fill="x", pady=(0, 2))
        detail = tk.Text(outer, wrap="word", font=(self.font_family, 10), height=10, relief="solid", bd=1, bg=self.colors["input"], fg=self.colors["text"])
        detail.pack(fill="both", expand=True, pady=(2, 6))
        detail.tag_configure("rtl", justify="right")
        detail.tag_add("rtl", "1.0", "end")
        selected_files = []
        file_label_holder = tk.Frame(outer, bg=self.colors["background"])
        file_label_holder.pack(fill="x", pady=(0, 4))
        file_label_block = self._new_directional_text_block(
            file_label_holder, "فایلی انتخاب نشده است.", (self.font_family, 8),
            self.colors["muted"], self.colors["background"], 700,
        )
        file_label_block.pack(fill="x")

        def update_file_label(text_value):
            nonlocal file_label_block
            try:
                file_label_block.destroy()
            except tk.TclError:
                pass
            file_label_block = self._new_directional_text_block(
                file_label_holder, text_value, (self.font_family, 8),
                self.colors["muted"], self.colors["background"],
                max(300, file_label_holder.winfo_width() - 20),
            )
            file_label_block.pack(fill="x")

        def choose_files():
            nonlocal selected_files
            selected = filedialog.askopenfilenames(
                parent=dialog,
                title="انتخاب تصویر صفحه یا گزارش خطا",
                filetypes=[("تصویر و گزارش خطا", "*.png *.jpg *.jpeg *.webp *.txt *.log *.pdf"), ("همه فایل‌ها", "*.*")],
            )
            if not selected:
                return
            allowed = {".png", ".jpg", ".jpeg", ".webp", ".txt", ".log", ".pdf"}
            rejected = []
            valid = []
            for filename in selected:
                path = Path(filename)
                if path.suffix.lower() not in allowed:
                    rejected.append(path.name)
                    continue
                try:
                    if path.stat().st_size > 20 * 1024 * 1024:
                        rejected.append(path.name + " (بزرگ‌تر از ۲۰ مگابایت)")
                        continue
                except OSError:
                    rejected.append(path.name)
                    continue
                valid.append(str(path))
            selected_files = valid
            shown = [Path(p).name for p in valid]
            update_file_label(("فایل‌های انتخاب‌شده: " + "، ".join(shown)) if shown else "فایلی انتخاب نشده است.")
            if rejected:
                messagebox.showwarning("برخی فایل‌ها انتخاب نشدند", "فقط تصویر/گزارش خطا با قالب PNG، JPG، WEBP، TXT، LOG یا PDF و حداکثر ۲۰ مگابایت برای هر فایل پذیرفته می‌شود.\n\n" + "\n".join(rejected), parent=dialog)

        def compose():
            subject = subject_var.get().strip() or "پشتیبانی رسم کاسبی"
            body = detail.get("1.0", "end-1c").strip()
            if not body:
                messagebox.showwarning("شرح درخواست", "لطفاً شرح کوتاه اما دقیق مشکل را بنویسید.", parent=dialog)
                return None
            lines = [
                "درخواست پشتیبانی رسم کاسبی",
                "شناسه قالب: ALMAS-OFFLINE-TICKET/1",
                "نسخه نرم‌افزار: {}".format(__version__),
                "موضوع: {}".format(subject),
                "بخش هنگام ثبت: {}".format(self.current_page),
                "زمان تهیه متن (محلی): {}".format(datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                "",
                "شرح مشکل:", body,
                "",
                "نتیجه مورد انتظار: [اینجا بنویسید]",
                "مراحل بازتولید مشکل: [اینجا بنویسید]",
                "",
                "یادآوری امنیتی: رمزها، توکن‌ها، کلید مجوز و دیتابیس کامل را ارسال نکنید.",
            ]
            return "\n".join(lines)

        def save_draft():
            text = compose()
            if text is None:
                return
            try:
                root = self._draft_root()
                root.mkdir(parents=True, exist_ok=True)
                folder_name = "draft_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                folder = root / folder_name
                folder.mkdir()
                attachment_names = []
                if selected_files:
                    attach_root = folder / "attachments"
                    attach_root.mkdir()
                    for index, filename in enumerate(selected_files, 1):
                        source = Path(filename)
                        target = attach_root / ("{:02d}_{}".format(index, source.name))
                        shutil.copy2(str(source), str(target))
                        attachment_names.append(target.name)
                if attachment_names:
                    text += "\n\nفایل‌های ضمیمهٔ محلی (خودکار ارسال نشده‌اند):\n" + "\n".join(attachment_names)
                (folder / "request.txt").write_text(text, encoding="utf-8")
                messagebox.showinfo("پیش‌نویس ذخیره شد", "درخواست فقط روی همین رایانه ذخیره شد و ارسال نشده است.\n\nمسیر:\n{}".format(folder), parent=dialog)
            except OSError as exc:
                messagebox.showerror("ذخیره پیش‌نویس", "ذخیره محلی انجام نشد: {}".format(exc), parent=dialog)

        def copy_draft():
            text = compose()
            if text is None:
                return
            if selected_files:
                text += "\n\nفایل‌های انتخاب‌شده که باید جداگانه در بله فرستاده شوند:\n" + "\n".join(Path(p).name for p in selected_files)
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(text)
                self.root.update_idletasks()
                messagebox.showinfo("درخواست آماده شد", "متن درخواست کپی شد؛ هیچ پیامی ارسال نشده است. پس از دسترسی به اینترنت آن را در گفت‌وگوی ربات پشتیبانی جای‌گذاری کنید و فایل‌ها را جداگانه بفرستید.", parent=dialog)
            except tk.TclError as exc:
                messagebox.showerror("درخواست پشتیبانی", "کپی متن انجام نشد: {}".format(exc), parent=dialog)

        actions = tk.Frame(outer, bg=self.colors["background"])
        actions.pack(fill="x", pady=(3, 0))
        self._make_button(actions, "افزودن تصویر/گزارش خطا", choose_files, style="plain").pack(side="right", padx=(0, 4))
        self._make_button(actions, "ذخیره محلی پیش‌نویس", save_draft, style="plain").pack(side="right", padx=4)
        self._make_button(actions, "کپی متن برای بله", copy_draft, style="primary").pack(side="right", padx=4)
        self._make_button(actions, "بستن", dialog.destroy, style="plain").pack(side="left", padx=4)

    def dispose(self):
        try:
            self.frame.destroy()
        except tk.TclError:
            pass
