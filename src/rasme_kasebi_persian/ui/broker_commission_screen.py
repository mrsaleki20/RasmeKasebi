# -*- coding: utf-8 -*-
"""مدیریت داخلی واسطه‌گر و پورسانت محرمانهٔ رسم کاسبی."""
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import os
import re
import sqlite3
import tempfile
import uuid
from pathlib import Path

from rasme_kasebi_persian.core.jalali import format_jalali, jalali_to_gregorian, gregorian_to_jalali, jalali_month_length
from rasme_shared_core.persian_text import (
    to_standard_digits, to_persian_digits, normalize_persian_display,
    bind_stable_persian_input, rtl_money_text,
)
from rasme_shared_core.financial_setup import CURRENCY_TITLES
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, configure_kodkhoda_treeview, _install_kodkhoda_tree_gridlines,
)
from rasme_kasebi_persian.ui.date_field import build_jalali_date_input
from rasme_kasebi_persian.ui.localized_excel import write_xlsx_multi
from rasme_kasebi_persian.application.customer_club_broker_notifications import (
    BrokerBaleNotificationSettingsStore, NotificationBotBrokerNotificationSettingsStore,
    EVENTS as BROKER_BALE_EVENTS,
)


class BrokerCommissionManagementFrame(object):
    """Internal broker profile, commission ledger and payment screen.

    Broker names and amounts are intentionally shown only in this internal page;
    this view is not reused by owner-facing invoice/report builders.
    """

    def __init__(self, parent, sales_service, party_service, accounting_service,
                 financial_setup_service, actor_user_id, permissions, font_family,
                 theme_name, on_close=None, customer_club_bot_runtime=None,
                 notification_bot_broker_service=None, notification_messaging_service=None,
                 data_directory="", actor_name="", bale_module_licensed=False,
                 bale_ui_preview_enabled=False):
        self.parent = parent
        self.sales_service = sales_service
        self.party_service = party_service
        self.accounting_service = accounting_service
        self.financial_setup_service = financial_setup_service
        self.actor_user_id = str(actor_user_id or "")
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.colors = theme_colors(theme_name)
        self.theme_name = theme_name
        # UI preview is separate from the real entitlement. Development builds may
        # inspect/save settings against the isolated DEV_TEST_DATA profile, while
        # all real messaging operations continue to require bale_module_licensed.
        self.bale_module_licensed = bool(bale_module_licensed)
        self.bale_ui_preview_enabled = bool(bale_module_licensed or bale_ui_preview_enabled)
        self.bale_settings_preview_only = bool(bale_ui_preview_enabled and not bale_module_licensed)
        self.on_close = on_close
        self.customer_club_bot_runtime = customer_club_bot_runtime
        self.notification_bot_broker_service = notification_bot_broker_service
        self.notification_messaging_service = notification_messaging_service
        self.data_directory = os.path.abspath(str(data_directory or "")) if data_directory else ""
        self.actor_name = str(actor_name or self.actor_user_id or "سیستم")
        self.bale_settings_store = BrokerBaleNotificationSettingsStore(self.data_directory)
        self.notification_bot_settings_store = NotificationBotBrokerNotificationSettingsStore(self.data_directory)
        self._profile_records = []
        self._party_by_label = {}
        self._profile_by_party_id = {}
        self._account_by_label = {}
        self._account_label_by_id = {}
        self._build()
        self._load_choices()
        self.refresh()

    def _label(self, parent, text, **kwargs):
        defaults = {"bg": self.colors.get("surface", "#FFFFFF"),
                    "fg": self.colors.get("text", "#222222"),
                    "font": (self.font_family, 9), "anchor": "e"}
        defaults.update(kwargs)
        return tk.Label(parent, text=text, **defaults)

    def _entry(self, parent, variable, width=16, justify="right"):
        entry = ttk.Entry(parent, textvariable=variable, width=width, justify="right",
                          font=(self.font_family, 9))
        # Stable live normalization preserves native caret/selection behavior.
        bind_stable_persian_input(entry, convert_digits=True, normalize_letters=True)
        return entry

    def _jalali_date_input(self, parent, variable, width=13, bg=None):
        holder = build_jalali_date_input(
            parent, variable, self.font_family, self.theme_name,
            width=width, clearable=False, bg=bg or self.colors.get("surface", "#FFFFFF"))
        try:
            bind_stable_persian_input(holder.entry, convert_digits=True, normalize_letters=True)
        except Exception:
            pass
        return holder

    def _button(self, parent, text, command, primary=False, danger=False, **kwargs):
        return tk.Button(parent, text=text, command=command, font=(self.font_family, 9, "bold"),
                         bg=(self.colors.get("danger", "#9B3030") if danger else
                             self.colors.get("accent", "#B58B36") if primary else
                             self.colors.get("surface", "#FFFFFF")),
                         fg="#FFFFFF" if primary or danger else self.colors.get("text", "#222222"),
                         activebackground=self.colors.get("navy", "#1F2C3B"),
                         activeforeground="#FFFFFF", relief="flat" if primary or danger else "solid",
                         bd=0 if primary or danger else 1, padx=8, pady=4, cursor="hand2", **kwargs)

    def _build(self):
        bg = self.colors.get("background", self.colors.get("bg", "#F4F4F4"))
        surface = self.colors.get("surface", "#FFFFFF")
        self.frame = tk.Frame(self.parent, bg=bg)
        self.frame.pack(fill="both", expand=True)

        # All broker-management sections sit in one vertically scrollable page.
        # The outer scrollbar is on the right, matching the Persian RTL layout.
        scroll_host = tk.Frame(self.frame, bg=bg)
        scroll_host.pack(fill="both", expand=True)
        self.page_canvas = tk.Canvas(scroll_host, bg=bg, highlightthickness=0, borderwidth=0)
        self.page_scrollbar = ttk.Scrollbar(scroll_host, orient="vertical", command=self.page_canvas.yview)
        self.page_scrollbar.pack(side="right", fill="y")
        self.page_canvas.pack(side="left", fill="both", expand=True)
        self.page_canvas.configure(yscrollcommand=self.page_scrollbar.set)
        self.content_frame = tk.Frame(self.page_canvas, bg=bg)
        self._content_window = self.page_canvas.create_window(
            (0, 0), window=self.content_frame, anchor="nw")
        self.content_frame.bind("<Configure>", self._on_page_content_configure, add="+")
        self.page_canvas.bind("<Configure>", self._on_page_canvas_configure, add="+")
        self.page_canvas.bind("<Enter>", self._focus_page_scroll, add="+")
        self.page_canvas.bind("<Leave>", self._blur_page_scroll, add="+")

        header = tk.Frame(self.content_frame, bg=bg)
        header.pack(fill="x", padx=12, pady=(8, 4))
        self._label(header, "مدیریت واسطه‌گر و پورسانت محرمانه",
                    bg=bg, fg=self.colors.get("navy", "#1F2C3B"),
                    font=(self.font_family, 13, "bold")).pack(side="right", padx=4)
        self._button(header, "بازگشت", self.on_close or (lambda: None)).pack(side="left", padx=4)
        self._label(self.content_frame,
            "مبنای محاسبه — خالص اقلام پس از تخفیف‌ها و قبل از مالیات و حمل. این اطلاعات فقط در بخش داخلی نمایش داده می‌شود.",
            bg=bg, fg=self.colors.get("muted", "#666666"), wraplength=1100, justify="right").pack(fill="x", padx=16, pady=(0, 5))

        profile = tk.LabelFrame(self.content_frame, text="پروندهٔ واسطه و نرخ پیش‌فرض", bg=surface,
                                fg=self.colors.get("navy", "#1F2C3B"), font=(self.font_family, 9, "bold"),
                                labelanchor="ne", padx=8, pady=6)
        profile.pack(fill="x", padx=10, pady=4)
        for col in range(6):
            profile.grid_columnconfigure(col, weight=1 if col in (0, 2, 4) else 0)
        self.party_var = tk.StringVar(value="")
        self.rate_var = tk.StringVar(value="")
        self.notes_var = tk.StringVar(value="")
        self.active_var = tk.BooleanVar(value=True)
        self.party_combo = ttk.Combobox(profile, textvariable=self.party_var, state="readonly",
                                        width=35, justify="right", font=(self.font_family, 9))
        self._label(profile, "واسطه‌گر", bg=surface, font=(self.font_family, 9, "bold")).grid(row=0, column=5, sticky="e", padx=3, pady=3)
        self.party_combo.grid(row=0, column=4, columnspan=1, sticky="ew", padx=3, pady=3)
        self.party_combo.bind("<<ComboboxSelected>>", self._on_party_selected, add="+")
        self._label(profile, "نرخ پیش‌فرض (٪)", bg=surface, font=(self.font_family, 9, "bold")).grid(row=0, column=3, sticky="e", padx=3, pady=3)
        self._entry(profile, self.rate_var, 12).grid(row=0, column=2, sticky="ew", padx=3, pady=3)
        self.active_check = ttk.Checkbutton(profile, text="فعال برای معاملات جدید", variable=self.active_var)
        self.active_check.grid(row=0, column=1, sticky="e", padx=6, pady=3)
        self._label(profile, "یادداشت داخلی", bg=surface, font=(self.font_family, 9, "bold")).grid(row=1, column=5, sticky="e", padx=3, pady=3)
        self._entry(profile, self.notes_var, 60).grid(row=1, column=0, columnspan=5, sticky="ew", padx=3, pady=3)
        profile_actions = tk.Frame(profile, bg=surface)
        profile_actions.grid(row=2, column=0, columnspan=6, sticky="ew", pady=(4, 0))
        self.save_profile_button = self._button(profile_actions, "ذخیرهٔ پرونده و نرخ", self.save_profile, primary=True)
        self.save_profile_button.pack(side="right", padx=3)
        self._button(profile_actions, "تازه‌سازی", self._load_choices).pack(side="right", padx=3)
        self._label(profile_actions, "تغییر نرخ پیش‌فرض روی فاکتورهای قطعی قبلی اثر نمی‌گذارد.",
                    bg=surface, fg=self.colors.get("muted", "#666666")).pack(side="left", padx=6)
        if not (self._can_profile_write()):
            self.save_profile_button.configure(state="disabled")
            self.active_check.configure(state="disabled")

        summary = tk.LabelFrame(self.content_frame, text="خلاصهٔ حساب واسطه", bg=surface,
                                fg=self.colors.get("navy", "#1F2C3B"), font=(self.font_family, 9, "bold"),
                                labelanchor="ne", padx=8, pady=5)
        summary.pack(fill="x", padx=10, pady=4)
        self.summary_var = tk.StringVar(value="برای دیدن گردش حساب، واسطه را انتخاب کنید.")
        self.summary_empty_label = self._label(
            summary, "", textvariable=self.summary_var, bg=surface,
            justify="right", anchor="e", padx=5, pady=4)
        self.summary_empty_label.pack(fill="x")
        self.summary_grid = tk.Frame(summary, bg=surface)
        self.summary_value_vars = {}
        summary_metrics = (
            ("accrued", "پورسانت ایجادشده"),
            ("reversed", "اصلاح یا برگشت"),
            ("paid", "پرداخت تخصیص‌یافته"),
            ("reserved", "در انتظار ثبت"),
            ("balance", "مانده حساب"),
            ("count", "تعداد فاکتور"),
            ("status", "وضعیت پرونده"),
        )
        for index, (metric_key, metric_title) in enumerate(summary_metrics):
            row_index = index // 4
            col_index = 3 - (index % 4)  # first metric appears at the right
            card = tk.Frame(self.summary_grid, bg=surface, relief="solid", bd=1, padx=7, pady=5)
            card.grid(row=row_index, column=col_index, sticky="nsew", padx=3, pady=3)
            title_label = self._label(card, metric_title, bg=surface,
                                      fg=self.colors.get("muted", "#666666"),
                                      font=(self.font_family, 8, "bold"), anchor="e", justify="right")
            title_label.pack(fill="x", anchor="e")
            value_var = tk.StringVar(value="—")
            self.summary_value_vars[metric_key] = value_var
            value_label = self._label(card, "", textvariable=value_var, bg=surface,
                                      font=(self.font_family, 10, "bold"), anchor="e", justify="right")
            value_label.pack(fill="x", anchor="e")
        for col_index in range(4):
            self.summary_grid.grid_columnconfigure(col_index, weight=1, uniform="broker_summary")
        sum_actions = tk.Frame(summary, bg=surface)
        sum_actions.pack(fill="x", pady=(4, 0))
        self.sync_button = self._button(sum_actions, "همگام‌سازی اسناد حسابداری", self.sync_accounting)
        self.sync_button.pack(side="right", padx=3)
        self.refresh_button = self._button(sum_actions, "به‌روزرسانی گزارش", self.refresh)
        self.refresh_button.pack(side="right", padx=3)
        if not ("accounting.create" in self.permissions or "settings.manage" in self.permissions):
            self.sync_button.configure(state="disabled")

        pay = tk.LabelFrame(self.content_frame, text="ثبت پرداخت پورسانت", bg=surface,
                            fg=self.colors.get("navy", "#1F2C3B"), font=(self.font_family, 9, "bold"),
                            labelanchor="ne", padx=8, pady=5)
        pay.pack(fill="x", padx=10, pady=4)
        for col in range(8):
            pay.grid_columnconfigure(col, weight=1 if col in (0, 2, 4, 6) else 0)
        self.pay_date_var = tk.StringVar(value=format_jalali(date.today(), persian_digits=True))
        self.pay_amount_var = tk.StringVar(value="")
        self.pay_account_var = tk.StringVar(value="")
        self.pay_reference_var = tk.StringVar(value="")
        self.pay_description_var = tk.StringVar(value="")
        self._label(pay, "تاریخ شمسی", bg=surface, font=(self.font_family, 9, "bold")).grid(row=0, column=7, sticky="e", padx=3, pady=3)
        self.pay_date_input = self._jalali_date_input(pay, self.pay_date_var, 13, bg=surface)
        self.pay_date_input.grid(row=0, column=6, sticky="ew", padx=3, pady=3)
        self._label(pay, "مبلغ پرداخت", bg=surface, font=(self.font_family, 9, "bold")).grid(row=0, column=5, sticky="e", padx=3, pady=3)
        self._entry(pay, self.pay_amount_var, 18).grid(row=0, column=4, sticky="ew", padx=3, pady=3)
        self._label(pay, "صندوق / بانک", bg=surface, font=(self.font_family, 9, "bold")).grid(row=0, column=3, sticky="e", padx=3, pady=3)
        self.account_combo = ttk.Combobox(pay, textvariable=self.pay_account_var, state="readonly",
                                          width=26, justify="right", font=(self.font_family, 9))
        self.account_combo.grid(row=0, column=0, columnspan=3, sticky="ew", padx=3, pady=3)
        self._label(pay, "شماره پیگیری", bg=surface, font=(self.font_family, 9, "bold")).grid(row=1, column=7, sticky="e", padx=3, pady=3)
        self._entry(pay, self.pay_reference_var, 18).grid(row=1, column=6, sticky="ew", padx=3, pady=3)
        self._label(pay, "شرح داخلی", bg=surface, font=(self.font_family, 9, "bold")).grid(row=1, column=5, sticky="e", padx=3, pady=3)
        self._entry(pay, self.pay_description_var, 54).grid(row=1, column=0, columnspan=5, sticky="ew", padx=3, pady=3)
        pay_actions = tk.Frame(pay, bg=surface)
        pay_actions.grid(row=2, column=0, columnspan=8, sticky="ew", pady=(4, 0))
        self.pay_button = self._button(pay_actions, "ثبت پرداخت و تسویه", self.record_payment, primary=True)
        self.pay_button.pack(side="right", padx=3)
        self._button(pay_actions, "تلاش دوبارهٔ پرداخت‌های خطادار", self.retry_failed_payments).pack(side="right", padx=3)
        if not ("cashbank.create" in self.permissions or "accounting.create" in self.permissions or "settings.manage" in self.permissions):
            self.pay_button.configure(state="disabled")
        self._label(pay_actions, "پرداخت ابتدا در دفتر مالی ثبت می‌شود؛ وضعیت خطا برای تلاش دوباره حفظ می‌ماند.",
                    bg=surface, fg=self.colors.get("muted", "#666666")).pack(side="left", padx=6)

        notice_labels = {
            "commission_created": "ایجاد پورسانت",
            "commission_adjusted": "اصلاح/مرجوعی",
            "payment_posted": "ثبت پرداخت",
            "statement_issued": "صدور صورت‌حساب",
        }
        self._build_notification_settings(surface, notice_labels)

        ledger_box = tk.LabelFrame(self.content_frame, text="ریز پورسانت‌ها و ماندهٔ هر فاکتور", bg=surface,
                                   fg=self.colors.get("navy", "#1F2C3B"), font=(self.font_family, 9, "bold"),
                                   labelanchor="ne", padx=5, pady=5)
        ledger_box.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        # گزارش‌گیری بر اساس بازهٔ شمسی؛ فیلترهای فاکتور و پرداخت جداگانه روی تاریخ مربوط اعمال می‌شوند.
        self.report_start_var = tk.StringVar(value="")
        self.report_end_var = tk.StringVar(value="")
        self.report_search_var = tk.StringVar(value="")
        self._active_report_start = None
        self._active_report_end = None
        filter_box = tk.Frame(ledger_box, bg=surface)
        filter_box.pack(fill="x", pady=(0, 5))
        self._label(filter_box, "از تاریخ شمسی", bg=surface, font=(self.font_family, 9, "bold")).grid(row=0, column=9, sticky="e", padx=3, pady=2)
        self.report_start_date_input = self._jalali_date_input(filter_box, self.report_start_var, 12, bg=surface)
        self.report_start_date_input.grid(row=0, column=8, sticky="ew", padx=3, pady=2)
        self._label(filter_box, "تا تاریخ شمسی", bg=surface, font=(self.font_family, 9, "bold")).grid(row=0, column=7, sticky="e", padx=3, pady=2)
        self.report_end_date_input = self._jalali_date_input(filter_box, self.report_end_var, 12, bg=surface)
        self.report_end_date_input.grid(row=0, column=6, sticky="ew", padx=3, pady=2)
        self._label(filter_box, "شماره فاکتور", bg=surface, font=(self.font_family, 9, "bold")).grid(row=0, column=5, sticky="e", padx=3, pady=2)
        self._entry(filter_box, self.report_search_var, 20).grid(row=0, column=3, columnspan=2, sticky="ew", padx=3, pady=2)
        self._button(filter_box, "اعمال فیلتر", self._apply_report_filter, primary=True).grid(
            row=0, column=2, padx=3, pady=2, sticky="ew")
        self._button(filter_box, "همه", self._clear_report_filter).grid(
            row=0, column=1, padx=3, pady=2, sticky="ew")
        self._label(filter_box, "خلاصه بر اساس تاریخ فاکتور؛ پرداخت‌ها بر اساس تاریخ پرداخت فیلتر می‌شوند.",
                    bg=surface, fg=self.colors.get("muted", "#666666")).grid(row=1, column=1, columnspan=9, sticky="e", padx=3, pady=2)
        for c in range(10):
            filter_box.grid_columnconfigure(c, weight=1 if c in (3, 4, 6, 8) else 0)
        columns = ("date", "invoice", "basis", "rate", "commission", "reversed", "paid", "balance", "accounting")
        # Treeview lays columns out from left to right. Reverse display order so
        # the logical first column (date) is physically flush with the right edge.
        self.ledger_tree = ttk.Treeview(
            ledger_box, columns=columns, displaycolumns=tuple(reversed(columns)),
            show="headings", height=7)
        # Never reserve the implicit tree column; it otherwise looks like a blank
        # leading column on some Windows Tk themes.
        self.ledger_tree.column("#0", width=0, minwidth=0, stretch=False)
        headings = {
            "date": "تاریخ", "invoice": "شماره فاکتور", "basis": "مبنای محاسبه",
            "rate": "نرخ", "commission": "پورسانت ایجادشده", "reversed": "اصلاح/برگشت",
            "paid": "پرداخت‌شده", "balance": "مانده", "accounting": "وضعیت دفترکل",
        }
        widths = {"date": 90, "invoice": 165, "basis": 145, "rate": 65, "commission": 130,
                  "reversed": 115, "paid": 115, "balance": 115, "accounting": 100}
        for col in columns:
            self.ledger_tree.heading(col, text=headings[col], anchor="e")
            self.ledger_tree.column(col, width=widths[col], minwidth=65, anchor="e", stretch=True)
        # Add visible cell boundaries without replacing native Treeview behavior.
        _install_kodkhoda_tree_gridlines(self.ledger_tree, self.colors)
        # Keep the right boundary for the date column; place the scrollbar on the left.
        bar = ttk.Scrollbar(ledger_box, orient="vertical", command=self.ledger_tree.yview)
        bar.pack(side="left", fill="y")
        self.ledger_tree.pack(side="right", fill="both", expand=True)
        self.ledger_tree.configure(yscrollcommand=bar.set)
        try:
            configure_kodkhoda_treeview(self.ledger_tree, self.font_family)
        except Exception:
            pass

        payment_box = tk.LabelFrame(self.content_frame, text="پرداخت‌های ثبت‌شده و در انتظار", bg=surface,
                                    fg=self.colors.get("navy", "#1F2C3B"), font=(self.font_family, 9, "bold"),
                                    labelanchor="ne", padx=5, pady=5)
        payment_box.pack(fill="x", padx=10, pady=(0, 8))
        pay_cols = ("date", "account", "amount", "reference", "status")
        self.payment_tree = ttk.Treeview(
            payment_box, columns=pay_cols, displaycolumns=tuple(reversed(pay_cols)),
            show="headings", height=3)
        self.payment_tree.column("#0", width=0, minwidth=0, stretch=False)
        for col, title, width in (("date", "تاریخ", 100), ("account", "صندوق/بانک", 220),
                                  ("amount", "مبلغ", 140), ("reference", "شماره پیگیری", 150),
                                  ("status", "وضعیت", 100)):
            self.payment_tree.heading(col, text=title, anchor="e")
            self.payment_tree.column(col, width=width, minwidth=70, anchor="e", stretch=True)
        # In RTL the first logical column (date) belongs at the far right.
        _install_kodkhoda_tree_gridlines(self.payment_tree, self.colors)
        pay_bar = ttk.Scrollbar(payment_box, orient="vertical", command=self.payment_tree.yview)
        pay_bar.pack(side="left", fill="y")
        self.payment_tree.pack(side="right", fill="x", expand=True)
        self.payment_tree.configure(yscrollcommand=pay_bar.set)
        try:
            configure_kodkhoda_treeview(self.payment_tree, self.font_family)
        except Exception:
            pass

        self._attach_page_scroll_handlers(self.content_frame)

    def _on_page_content_configure(self, _event=None):
        try:
            self.page_canvas.configure(scrollregion=self.page_canvas.bbox("all"))
        except (tk.TclError, AttributeError):
            pass

    def _on_page_canvas_configure(self, event=None):
        try:
            width = int(getattr(event, "width", 0) or self.page_canvas.winfo_width())
            self.page_canvas.itemconfigure(self._content_window, width=max(1, width))
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    def _focus_page_scroll(self, _event=None):
        self._page_scroll_active = True

    def _blur_page_scroll(self, _event=None):
        self._page_scroll_active = False

    def _on_page_mousewheel(self, event):
        """Scroll the complete page when the pointer is over a non-table control."""
        try:
            delta = int(getattr(event, "delta", 0) or 0)
            number = getattr(event, "num", None)
            if number == 4:
                units = -3
            elif number == 5:
                units = 3
            elif delta:
                units = -int(delta / 120)
                if units == 0:
                    units = -1 if delta > 0 else 1
            else:
                return None
            self.page_canvas.yview_scroll(units, "units")
            return "break"
        except (tk.TclError, AttributeError, TypeError, ValueError):
            return None

    def _attach_page_scroll_handlers(self, parent):
        """Attach outer-page scrolling without stealing Treeview's own wheel."""
        try:
            children = parent.winfo_children()
        except Exception:
            return
        for child in children:
            try:
                child.bind("<Enter>", self._focus_page_scroll, add="+")
                child.bind("<Leave>", self._blur_page_scroll, add="+")
                if child not in (self.ledger_tree, self.payment_tree, self.page_canvas):
                    child.bind("<MouseWheel>", self._on_page_mousewheel, add="+")
                    child.bind("<Button-4>", self._on_page_mousewheel, add="+")
                    child.bind("<Button-5>", self._on_page_mousewheel, add="+")
                self._attach_page_scroll_handlers(child)
            except Exception:
                pass

    def _can_profile_write(self):
        return bool({"sales.create", "accounting.create", "settings.manage"} & self.permissions)

    @staticmethod
    def _money(value, currency):
        amount = to_persian_digits(format(int(value or 0), ",d").replace(",", "٬"))
        currency_label = CURRENCY_TITLES.get(str(currency or "IRT"), "تومان")
        return rtl_money_text(amount, currency_label)

    @staticmethod
    def _money_ui(value, currency):
        """Keep the amount visually before the currency in classic Tk on Windows.

        The legacy Tk bidi engine reverses these two runs inside an RTL label.
        For UI widgets only, the logical run is therefore built in reverse order
        and the numeric token is bounded with LRM marks. Exports keep _money().
        """
        raw = str(format(int(value or 0), ",d").replace(",", "٬"))
        amount = to_persian_digits(raw)
        currency_label = CURRENCY_TITLES.get(str(currency or "IRT"), "تومان")
        return "\u200f{}\u00a0\u200e{}\u200e".format(
            normalize_persian_display(currency_label), amount)

    @staticmethod
    def _status_display(value):
        raw = str(value or "").strip()
        key = raw.lower().replace("-", "_").replace(" ", "_")
        labels = {
            "posted": "ثبت‌شده", "succeeded": "موفق", "success": "موفق",
            "pending": "در انتظار", "queued": "در صف", "failed": "ناموفق",
            "error": "خطا", "reversed": "برگشت‌خورده", "adjusted": "اصلاح‌شده",
            "active": "فعال", "inactive": "غیرفعال", "void": "باطل‌شده",
            "cancelled": "لغوشده", "canceled": "لغوشده", "retry": "نیازمند تلاش دوباره",
        }
        return labels.get(key, normalize_persian_display(raw))

    def _actor_display_name(self, user_id):
        user_id = str(user_id or "").strip()
        if not user_id:
            return "—"
        if user_id == str(getattr(self, "actor_user_id", "") or "") and getattr(self, "actor_name", ""):
            return str(self.actor_name)
        data_directory = str(getattr(self, "data_directory", "") or "")
        if not data_directory:
            return "کاربر ثبت‌کننده"
        db_path = os.path.join(data_directory, "identity.sqlite3")
        if not os.path.isfile(db_path):
            return "کاربر ثبت‌کننده"
        connection = None
        try:
            uri = Path(db_path).resolve().as_uri() + "?mode=ro"
            connection = sqlite3.connect(uri, uri=True, timeout=1)
            row = connection.execute("SELECT display_name,username FROM users WHERE id=?", (user_id,)).fetchone()
            if row:
                return str(row[0] or row[1] or user_id)
        except Exception:
            pass
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
        return "کاربر ثبت‌کننده"

    @staticmethod
    def _event_date_to_jalali(value):
        raw = to_standard_digits(str(value or "")).strip()
        if not raw:
            return "—"
        # Dates persisted by broker-payment records are already Jalali. Keep
        # those years and normalize the separator instead of reinterpreting
        # them as Gregorian years.
        date_part = raw[:10].replace(".", "/").replace("-", "/")
        bits = date_part.split("/")
        if len(bits) == 3 and all(part.isdigit() for part in bits):
            try:
                year, month, day = (int(part) for part in bits)
                if 1200 <= year <= 1600 and 1 <= month <= 12 and 1 <= day <= 31:
                    return to_persian_digits("{:04d}/{:02d}/{:02d}".format(year, month, day))
            except (TypeError, ValueError):
                pass
        try:
            normalized = raw.replace("Z", "+00:00")
            parsed = datetime.fromisoformat(normalized)
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone()
            return format_jalali(parsed.date(), persian_digits=True)
        except Exception:
            if len(bits) == 3 and all(part.isdigit() for part in bits):
                return to_persian_digits("/".join(bits))
            return to_persian_digits(raw[:10])

    def _load_choices(self):
        current_id = self._selected_party_id()
        self._profile_records = self.sales_service.list_broker_profiles(include_inactive=True)
        self._profile_by_party_id = {str(item.get("party_id")): item for item in self._profile_records}
        parties = self.party_service.list_parties(status="فعال") if self.party_service else []
        labels = []
        self._party_by_label = {}
        for party in parties:
            party_id = str(party.get("id") or "")
            profile = self._profile_by_party_id.get(party_id)
            # Broker profile history remains accessible, but new profiles can only
            # be created for persons whose explicit role includes broker.
            if "broker" not in tuple(party.get("roles") or ()) and not profile:
                continue
            code = to_persian_digits(str(party.get("custom_code") or "").strip())
            party_name = normalize_persian_display(party.get("display_name") or "")
            display = ("{} — {}".format(code, party_name) if code else party_name)
            if profile and not int(profile.get("is_active") or 0):
                display = "[غیرفعال] " + display
            if display in self._party_by_label:
                duplicate_index = sum(1 for existing in labels if existing.startswith(display)) + 1
                display = "{} (گزینهٔ {})".format(display, to_persian_digits(duplicate_index))
            labels.append(display)
            self._party_by_label[display] = party
        self.party_combo.configure(values=tuple(labels))
        chosen = next((label for label, item in self._party_by_label.items() if str(item.get("id")) == current_id), "")
        if chosen:
            self.party_var.set(chosen)
        elif labels and not self.party_var.get():
            self.party_var.set(labels[0])
        accounts = self.financial_setup_service.get_accounts(active_only=True) if self.financial_setup_service else []
        all_accounts = self.financial_setup_service.get_accounts(active_only=False) if self.financial_setup_service else accounts
        self._account_by_label = {}
        self._account_label_by_id = {
            str(item.get("id") or ""): self._account_display_label(item)
            for item in (all_accounts or []) if item.get("id")
        }
        account_labels = []
        for item in accounts:
            label = self._account_display_label(item)
            if label in self._account_by_label:
                duplicate_index = sum(1 for existing in account_labels if existing.startswith(label)) + 1
                label = "{} (گزینهٔ {})".format(label, to_persian_digits(duplicate_index))
            self._account_by_label[label] = item
            account_labels.append(label)
        self.account_combo.configure(values=tuple(account_labels))
        if self.pay_account_var.get() not in self._account_by_label and account_labels:
            self.pay_account_var.set(account_labels[0])
        self._on_party_selected()

    def _selected_party_id(self):
        party = self._party_by_label.get(self.party_var.get()) if hasattr(self, "_party_by_label") else None
        return str((party or {}).get("id") or "")

    @staticmethod
    def _account_display_label(item):
        item = item or {}
        title = normalize_persian_display(item.get("title") or "").strip()
        if str(item.get("account_kind") or "") != "bank":
            return "صندوق — {}".format(title or "بدون عنوان")
        bank_name = normalize_persian_display(item.get("bank_name") or "").strip()
        number = to_persian_digits(str(item.get("account_number") or "").strip())
        sheba = to_persian_digits(str(item.get("sheba") or "").strip())
        pieces = ["بانک", bank_name or title or "بدون عنوان"]
        if title and bank_name and title != bank_name:
            pieces.append(title)
        if number:
            pieces.append("شماره حساب {}".format(number))
        elif sheba:
            pieces.append("شماره شبا {}".format(sheba))
        return " — ".join(pieces)

    def _on_party_selected(self, _event=None):
        party = self._party_by_label.get(self.party_var.get())
        if not party:
            return
        party_id = str(party.get("id") or "")
        profile = self._profile_by_party_id.get(party_id)
        self.rate_var.set(to_persian_digits(str(profile.get("default_rate_percent") or "0")) if profile else "")
        self.notes_var.set(str(profile.get("notes") or "") if profile else "")
        self.active_var.set(bool(int(profile.get("is_active") or 0)) if profile else True)
        if not self._can_profile_write():
            self.rate_var.set(to_persian_digits(str(profile.get("default_rate_percent") or "0")) if profile else "")
        self.refresh()

    def save_profile(self):
        party = self._party_by_label.get(self.party_var.get())
        if not party:
            messagebox.showwarning("مدیریت واسطه‌گر", "ابتدا یک شخص فعال را انتخاب کنید.", parent=self.frame)
            return
        try:
            self.sales_service.save_broker_profile(
                str(party["id"]), to_standard_digits(self.rate_var.get()), self.actor_user_id,
                notes=self.notes_var.get(), is_active=bool(self.active_var.get()),
            )
            messagebox.showinfo("مدیریت واسطه‌گر", "پروندهٔ واسطه و نرخ پیش‌فرض ذخیره شد.", parent=self.frame)
            self._load_choices()
        except Exception as exc:
            messagebox.showerror("مدیریت واسطه‌گر", normalize_persian_display(str(exc)), parent=self.frame)

    def _selected_profile_id(self):
        party_id = self._selected_party_id()
        return party_id if party_id in self._profile_by_party_id else ""

    @staticmethod
    def _summarize_ledger_rows(rows):
        return {
            "accrued_minor": sum(int(r.get("commission_amount_minor") or 0) for r in rows),
            "reversed_minor": sum(int(r.get("reversed_minor") or 0) for r in rows),
            "paid_minor": sum(int(r.get("paid_minor") or 0) for r in rows),
            "reserved_minor": sum(int(r.get("reserved_minor") or 0) for r in rows),
            "balance_minor": sum(int(r.get("balance_minor") or 0) for r in rows),
            "count": len(rows),
        }

    def _parse_report_date(self, value):
        raw = to_standard_digits(str(value or "")).strip().replace("-", "/").replace(".", "/")
        if not raw:
            return None
        parts = raw.split("/")
        if len(parts) != 3 or not all(part.strip().isdigit() for part in parts):
            raise ValueError("تاریخ فیلتر باید به شکل سال/ماه/روز شمسی باشد؛ مانند ۱۴۰۵/۰۹/۱۳.")
        parsed = jalali_to_gregorian(*(int(part.strip()) for part in parts))
        return parsed.isoformat()

    def _apply_report_filter(self):
        try:
            start = self._parse_report_date(self.report_start_var.get())
            end = self._parse_report_date(self.report_end_var.get())
            if start and end and start > end:
                raise ValueError("تاریخ شروع نباید بعد از تاریخ پایان باشد.")
        except Exception as exc:
            messagebox.showwarning("فیلتر گزارش واسطه", normalize_persian_display(str(exc)), parent=self.frame)
            return
        self._active_report_start, self._active_report_end = start, end
        self.refresh()

    def _set_current_month_filter(self):
        jy, jm, _jd = gregorian_to_jalali(date.today())
        first = jalali_to_gregorian(jy, jm, 1)
        last = jalali_to_gregorian(jy, jm, jalali_month_length(jy, jm))
        self.report_start_var.set(to_persian_digits(format_jalali(first, persian_digits=False)))
        self.report_end_var.set(to_persian_digits(format_jalali(last, persian_digits=False)))
        self._active_report_start, self._active_report_end = first.isoformat(), last.isoformat()
        self.refresh()

    def _set_current_year_filter(self):
        jy, _jm, _jd = gregorian_to_jalali(date.today())
        first = jalali_to_gregorian(jy, 1, 1)
        last = jalali_to_gregorian(jy, 12, jalali_month_length(jy, 12))
        self.report_start_var.set(to_persian_digits(format_jalali(first, persian_digits=False)))
        self.report_end_var.set(to_persian_digits(format_jalali(last, persian_digits=False)))
        self._active_report_start, self._active_report_end = first.isoformat(), last.isoformat()
        self.refresh()

    def _clear_report_filter(self):
        self.report_start_var.set("")
        self.report_end_var.set("")
        self.report_search_var.set("")
        self._active_report_start = self._active_report_end = None
        self.refresh()

    def _refresh_summary(self, party_id, rows=None):
        if not party_id:
            self.summary_var.set("برای دیدن گردش حساب، واسطه را انتخاب کنید.")
            if self.summary_grid.winfo_manager():
                self.summary_grid.pack_forget()
            if not self.summary_empty_label.winfo_manager():
                self.summary_empty_label.pack(fill="x")
            return
        profile = self._profile_by_party_id.get(party_id) or {}
        if rows is None:
            rows = self.sales_service.get_broker_commission_ledger(
                party_id, self._active_report_start, self._active_report_end,
                search=self.report_search_var.get())
        summary = self._summarize_ledger_rows(rows)
        currency = (self.financial_setup_service.get_settings() or {}).get("base_currency", "IRT")
        if self.summary_empty_label.winfo_manager():
            self.summary_empty_label.pack_forget()
        if not self.summary_grid.winfo_manager():
            self.summary_grid.pack(fill="x", pady=(2, 2))
        values = {
            "accrued": self._money_ui(summary["accrued_minor"], currency),
            "reversed": self._money_ui(summary["reversed_minor"], currency),
            "paid": self._money_ui(summary["paid_minor"], currency),
            "reserved": self._money_ui(summary["reserved_minor"], currency),
            "balance": self._money_ui(summary["balance_minor"], currency),
            "count": to_persian_digits(summary["count"]),
            "status": "فعال" if int(profile.get("is_active") or 0) else "غیرفعال",
        }
        for key, value in values.items():
            self.summary_value_vars[key].set(normalize_persian_display(value))

    def refresh(self):
        party_id = self._selected_profile_id()
        for item in self.ledger_tree.get_children(""):
            self.ledger_tree.delete(item)
        rows = self.sales_service.get_broker_commission_ledger(
            party_id, self._active_report_start, self._active_report_end,
            search=self.report_search_var.get()) if party_id else self.sales_service.get_broker_commission_ledger(
                "", self._active_report_start, self._active_report_end, search=self.report_search_var.get())
        for row in rows:
            currency = row.get("currency_code") or "IRT"
            self.ledger_tree.insert("", "end", values=(
                self._event_date_to_jalali(row.get("invoice_date")),
                to_persian_digits(str(row.get("invoice_no_snapshot") or "")),
                self._money_ui(row.get("basis_minor"), currency),
                to_persian_digits(str(row.get("rate_percent") or "0") + "٪"),
                self._money_ui(row.get("commission_amount_minor"), currency),
                self._money_ui(row.get("reversed_minor"), currency),
                self._money_ui(row.get("paid_minor"), currency),
                self._money_ui(row.get("balance_minor"), currency),
                self._status_display(row.get("accounting_status")),
            ))
        for item in self.payment_tree.get_children(""):
            self.payment_tree.delete(item)
        payments = self.sales_service.list_broker_payments(
            party_id, self._active_report_start, self._active_report_end) if party_id else self.sales_service.list_broker_payments(
                "", self._active_report_start, self._active_report_end)
        accounts = self._account_by_label
        title_by_id = {str(v.get("id")): k for k, v in accounts.items()}
        for payment in payments:
            account_id = str(payment.get("financial_account_id") or "")
            account_label = self._account_label_by_id.get(account_id) or title_by_id.get(account_id, "حساب ثبت‌شده")
            self.payment_tree.insert("", "end", values=(
                self._event_date_to_jalali(payment.get("jalali_date") or payment.get("gregorian_date")),
                normalize_persian_display(account_label),
                self._money_ui(payment.get("amount_minor"), payment.get("currency_code")),
                to_persian_digits(payment.get("reference_no") or ""),
                self._status_display(payment.get("status")),
            ))
        self._refresh_summary(party_id, rows=rows)

    def sync_accounting(self):
        try:
            result = self.sales_service.sync_broker_accounting_outbox(self.actor_user_id)
            messagebox.showinfo("همگام‌سازی دفترکل", "سندهای ثبت‌شده {}\nموارد باقی‌مانده {}\nخطاها {}".format(
                to_persian_digits(result.get("posted", 0)), to_persian_digits(result.get("pending", 0)),
                to_persian_digits(len(result.get("failed") or []))), parent=self.frame)
        except Exception as exc:
            messagebox.showerror("همگام‌سازی دفترکل", normalize_persian_display(str(exc)), parent=self.frame)
        self.refresh()

    def _build_notification_settings(self, surface, notice_labels):
        self.bale_notice_vars = {}
        self.notification_bot_notice_vars = {}
        self.bale_notice_box = None
        self.notification_bot_notice_box = None
        self.bale_notice_save_button = None
        self.notification_bot_notice_save_button = None
        # A development-only preview may show the settings panel against the
        # isolated test profile. The real license flag remains unchanged and is
        # still required by every actual send/dispatch path.
        if not self.bale_ui_preview_enabled:
            return

        events = list(BROKER_BALE_EVENTS.items())
        notice_definitions = (
            ("bale", "اطلاع‌رسانی محرمانهٔ پورسانت در بله", self.bale_settings_store,
             self.bale_notice_vars, self.save_bale_notice_settings),
            ("invoice", "اطلاع‌رسانی محرمانهٔ پورسانت در ربات اطلاع‌رسانی فاکتورها",
             self.notification_bot_settings_store, self.notification_bot_notice_vars,
             self.save_notification_bot_notice_settings),
        )
        for key, title, store, variables, save_command in notice_definitions:
            box = tk.LabelFrame(self.content_frame, text=title, bg=surface,
                                fg=self.colors.get("navy", "#1F2C3B"),
                                font=(self.font_family, 9, "bold"), labelanchor="ne", padx=6, pady=3)
            box.pack(fill="x", padx=10, pady=(2, 4))
            if key == "bale":
                self.bale_notice_box = box
            else:
                self.notification_bot_notice_box = box
            if self.bale_settings_preview_only:
                tk.Label(
                    box,
                    text="پیش‌نمایش توسعه؛ ارسال واقعی پیام در این حالت غیرفعال است.",
                    bg=surface, fg=self.colors.get("muted", "#666666"),
                    font=(self.font_family, 8), anchor="e", justify="right",
                ).pack(fill="x", anchor="e", padx=4, pady=(2, 0))
            row = tk.Frame(box, bg=surface)
            row.pack(fill="x", anchor="e")
            try:
                saved = store.load() or {}
            except Exception:
                saved = {"events": {}}
            saved_events = saved.get("events", {}) if isinstance(saved, dict) else {}
            for event_key, event_info in events:
                variable = tk.BooleanVar(value=bool(saved_events.get(event_key, event_info.get("default", True))))
                variables[event_key] = variable
                holder = tk.Frame(row, bg=surface)
                holder.pack(side="right", padx=4, pady=2)
                check = ttk.Checkbutton(holder, variable=variable)
                check.pack(side="right")
                label = tk.Label(holder, text=notice_labels.get(event_key, event_info.get("label", event_key)),
                                 bg=surface, fg=self.colors.get("text", "#222222"),
                                 font=(self.font_family, 9), anchor="e", justify="right", cursor="hand2")
                label.pack(side="right", padx=(0, 3))
                if "settings.manage" not in self.permissions:
                    check.configure(state="disabled")
                    label.configure(cursor="arrow", fg=self.colors.get("muted", "#777777"))
                else:
                    label.bind("<Button-1>", lambda _event, v=variable: v.set(not bool(v.get())), add="+")
            save_button = self._button(row, "ذخیره تنظیمات بله" if key == "bale" else "ذخیره تنظیمات ربات اطلاع‌رسانی",
                                       save_command, primary=False)
            save_button.pack(side="right", padx=4, pady=2)
            if key == "bale":
                self.bale_notice_save_button = save_button
            else:
                self.notification_bot_notice_save_button = save_button
            if "settings.manage" not in self.permissions:
                save_button.configure(state="disabled")

    def save_bale_notice_settings(self):
        if not (self.bale_module_licensed or self.bale_settings_preview_only):
            return
        if "settings.manage" not in self.permissions:
            messagebox.showwarning("تنظیمات بله", "برای تغییر اطلاع‌رسانی‌ها مجوز مدیریت تنظیمات لازم است.", parent=self.frame)
            return
        try:
            payload = {"events": {key: bool(var.get()) for key, var in self.bale_notice_vars.items()}}
            self.bale_settings_store.save(payload)
            messagebox.showinfo("تنظیمات بله", "تنظیمات اطلاع‌رسانی پورسانت ذخیره شد.", parent=self.frame)
        except Exception as exc:
            messagebox.showerror("تنظیمات بله", normalize_persian_display(str(exc)), parent=self.frame)

    def save_notification_bot_notice_settings(self):
        if not (self.bale_module_licensed or self.bale_settings_preview_only):
            return
        if "settings.manage" not in self.permissions:
            messagebox.showwarning("تنظیمات بله", "برای تغییر اطلاع‌رسانی‌ها مجوز مدیریت تنظیمات لازم است.", parent=self.frame)
            return
        try:
            payload = {"events": {key: bool(var.get()) for key, var in self.notification_bot_notice_vars.items()}}
            self.notification_bot_settings_store.save(payload)
            messagebox.showinfo("تنظیمات بله", "تنظیمات ربات اطلاع‌رسانی فاکتورها ذخیره شد.", parent=self.frame)
        except Exception as exc:
            messagebox.showerror("تنظیمات بله", normalize_persian_display(str(exc)), parent=self.frame)

    def _statement_data(self):
        party = self._party_by_label.get(self.party_var.get())
        party_id = str((party or {}).get("id") or "")
        profile = self._profile_by_party_id.get(party_id)
        if not party_id or not profile:
            raise ValueError("ابتدا یک واسطه‌گر دارای پروندهٔ ثبت‌شده را انتخاب کنید.")
        if "broker" not in tuple(party.get("roles") or ()):
            raise ValueError("این شخص دیگر نقش واسطه‌گر ندارد؛ برای جلوگیری از افشای اطلاعات، صورت‌حساب صادر نمی‌شود.")
        ledger = self.sales_service.get_broker_commission_ledger(
            party_id, self._active_report_start, self._active_report_end,
            search=self.report_search_var.get())
        payments = self.sales_service.list_broker_payments(
            party_id, self._active_report_start, self._active_report_end)
        summary = self._summarize_ledger_rows(ledger)
        summary["period_start"] = self.report_start_var.get().strip()
        summary["period_end"] = self.report_end_var.get().strip()
        summary["search"] = self.report_search_var.get().strip()
        currency = str((self.financial_setup_service.get_settings() or {}).get("base_currency") or "IRT")
        return party, profile, ledger, payments, summary, currency

    def _statement_sheets(self, party, ledger, payments, summary, currency):
        def money(value, item_currency=None):
            return self._money(value, item_currency or currency)
        detail_rows = []
        for row in ledger:
            detail_rows.append((
                self._event_date_to_jalali(row.get("invoice_date")),
                to_persian_digits(row.get("invoice_no_snapshot") or ""),
                money(row.get("basis_minor"), row.get("currency_code")),
                to_persian_digits(str(row.get("rate_percent") or "0") + "٪"),
                money(row.get("commission_amount_minor"), row.get("currency_code")),
                money(row.get("reversed_minor"), row.get("currency_code")),
                money(row.get("paid_minor"), row.get("currency_code")),
                money(row.get("balance_minor"), row.get("currency_code")),
                self._status_display(row.get("accounting_status")),
                normalize_persian_display(self._actor_display_name(row.get("actor_user_id"))),
            ))
        payment_rows = []
        account_titles = {str(v.get("id")): k for k, v in self._account_by_label.items()}
        method_titles = {"cash": "نقدی", "bank_transfer": "انتقال بانکی", "card_terminal": "کارت‌خوان", "other": "سایر"}
        for payment in payments:
            payment_rows.append((
                self._event_date_to_jalali(payment.get("jalali_date") or payment.get("gregorian_date")),
                to_persian_digits(payment.get("reference_no") or "—"),
                money(payment.get("amount_minor"), payment.get("currency_code")),
                normalize_persian_display(account_titles.get(str(payment.get("financial_account_id")), "حساب ثبت‌شده")),
                method_titles.get(str(payment.get("method_code") or ""), "سایر"),
                self._status_display(payment.get("status")),
                normalize_persian_display(payment.get("description") or ""),
                normalize_persian_display(self._actor_display_name(payment.get("created_by_user_id"))),
            ))
        title = normalize_persian_display(party.get("display_name") or "واسطه‌گر")
        footer = "صورت‌حساب محرمانهٔ واسطه‌گر {} | فقط برای پروندهٔ داخلی واسطه".format(title)
        summary_row = ("جمع کل", "", "", "", money(summary.get("accrued_minor"), currency),
                       money(summary.get("reversed_minor"), currency), money(summary.get("paid_minor"), currency),
                       money(summary.get("balance_minor"), currency), "", "")
        adjustment_rows = []
        adjustment_labels = {"sales_return": "مرجوعی فروش", "invoice_revision": "اصلاح فاکتور", "invoice_deleted": "ابطال فاکتور"}
        for entry in ledger:
            for adjustment in (entry.get("adjustments") or []):
                adjustment_rows.append((
                    self._event_date_to_jalali(adjustment.get("created_at")),
                    to_persian_digits(entry.get("invoice_no_snapshot") or ""),
                    adjustment_labels.get(str(adjustment.get("adjustment_type") or ""), str(adjustment.get("adjustment_type") or "")),
                    to_persian_digits(adjustment.get("reference_doc_no_snapshot") or adjustment.get("reference_id") or ""),
                    money(adjustment.get("basis_minor"), entry.get("currency_code")),
                    money(adjustment.get("reversal_minor"), entry.get("currency_code")),
                    adjustment.get("reason") or "",
                    self._actor_display_name(adjustment.get("actor_user_id")),
                ))
        footer += " | ریز پورسانت بر اساس تاریخ فاکتور و ریز پرداخت‌ها بر اساس تاریخ پرداخت فیلتر شده است."
        if summary.get("period_start") or summary.get("period_end"):
            footer += " | بازهٔ فاکتور {} تا {}".format(summary.get("period_start") or "ابتدا", summary.get("period_end") or "انتهای بازه")
        if summary.get("search"):
            footer += " | جست‌وجو {}".format(normalize_persian_display(summary.get("search")))
        return [
            {"title": "ریز پورسانت", "headers": ("تاریخ", "شماره فاکتور", "مبلغ مبنا", "نرخ پورسانت", "پورسانت ایجادشده", "اصلاح/برگشت", "پرداخت‌شده", "مانده", "وضعیت دفترکل", "ثبت‌کننده"),
             "rows": detail_rows + ([summary_row] if detail_rows else []), "footer_text": footer},
            {"title": "پرداخت‌ها", "headers": ("تاریخ", "شماره پیگیری", "مبلغ پرداخت", "صندوق/بانک", "روش پرداخت", "وضعیت", "شرح داخلی", "ثبت‌کننده"),
             "rows": payment_rows, "footer_text": footer},
            {"title": "اصلاحیه‌ها و مرجوعی‌ها", "headers": ("تاریخ رویداد", "شماره فاکتور", "نوع رویداد", "سند مرجع", "مبنای برگشت", "مبلغ برگشت پورسانت", "شرح", "ثبت‌کننده"),
             "rows": adjustment_rows, "footer_text": footer},
        ]

    def _export_statement_to_path(self, path, party, ledger, payments, summary, currency):
        sheets = self._statement_sheets(party, ledger, payments, summary, currency)
        write_xlsx_multi(path, sheets, self.colors,
                         footer_text="صورت‌حساب محرمانهٔ واسطه‌گر — رسم کاسبی")
        # Validate ZIP container after writing without requiring Excel or a third-party package.
        import zipfile
        with zipfile.ZipFile(path, "r") as archive:
            if archive.testzip():
                raise ValueError("فایل صورت‌حساب اکسل معتبر نیست.")
        return path

    def export_statement(self):
        try:
            party, profile, ledger, payments, summary, currency = self._statement_data()
        except Exception as exc:
            messagebox.showwarning("صورت‌حساب واسطه", normalize_persian_display(str(exc)), parent=self.frame)
            return
        safe_code = str(party.get("custom_code") or party.get("party_number") or "broker").strip()
        default_name = "صورت_حساب_واسطه_{}_{}.xlsx".format(safe_code, datetime.now().strftime("%Y%m%d"))
        path = filedialog.asksaveasfilename(parent=self.frame, title="ذخیره صورت‌حساب محرمانهٔ واسطه",
                                            defaultextension=".xlsx", initialfile=default_name,
                                            filetypes=(("فایل Excel", "*.xlsx"),))
        if not path:
            return
        try:
            self._export_statement_to_path(path, party, ledger, payments, summary, currency)
            messagebox.showinfo("صورت‌حساب واسطه", "صورت‌حساب محرمانه ذخیره شد.\n{}".format(path), parent=self.frame)
        except Exception as exc:
            messagebox.showerror("صورت‌حساب واسطه", normalize_persian_display(str(exc)), parent=self.frame)

    def _statement_html(self, party, ledger, payments, summary, currency):
        import html
        sheets = self._statement_sheets(party, ledger, payments, summary, currency)
        title = html.escape(normalize_persian_display(party.get("display_name") or "واسطه‌گر"))
        parts = ["""<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
@page { size: A4 landscape; margin: 10mm; }
body { direction: rtl; font-family: Tahoma, Arial, sans-serif; color: #202630; font-size: 9pt; }
h1 { font-size: 16pt; color: #173B5E; margin: 0 0 5mm; }
h2 { font-size: 11pt; color: #0F766E; margin: 7mm 0 2mm; }
.meta { border-bottom: 2px solid #B58B36; padding-bottom: 3mm; margin-bottom: 4mm; }
table { width: 100%; border-collapse: collapse; table-layout: auto; margin: 0 0 4mm; }
th { background: #173B5E; color: white; font-weight: bold; }
th, td { border: 1px solid #CBD5E1; padding: 3px 4px; text-align: right; vertical-align: top; }
tr:nth-child(even) td { background: #F3F6FA; }
.footer { margin-top: 6mm; padding-top: 2mm; border-top: 1px solid #CBD5E1; font-size: 8pt; color: #7F1D1D; }
</style></head><body>"""]
        parts.append("<h1>صورت‌حساب محرمانهٔ پورسانت واسطه‌گر</h1>")
        parts.append("<div class='meta'>نام واسطه {}<br>تاریخ صدور {}<br>مبنای محاسبه — مبلغ خالص اقلام پس از تخفیف‌ها و قبل از مالیات و حمل</div>".format(
            title, html.escape(to_persian_digits(format_jalali(date.today(), persian_digits=True)))))
        for sheet in sheets:
            parts.append("<h2>{}</h2><table><thead><tr>".format(html.escape(sheet["title"])))
            parts.extend("<th>{}</th>".format(html.escape(str(header))) for header in sheet["headers"])
            parts.append("</tr></thead><tbody>")
            for row in sheet["rows"]:
                parts.append("<tr>{}</tr>".format("".join("<td>{}</td>".format(html.escape(str(cell or ""))) for cell in row)))
            if not sheet["rows"]:
                parts.append("<tr><td colspan='{}'>رکوردی برای نمایش وجود ندارد.</td></tr>".format(len(sheet["headers"])))
            parts.append("</tbody></table>")
        parts.append("<div class='footer'>این صورت‌حساب محرمانه است و فقط برای استفادهٔ داخلی واسطه تهیه شده است. اطلاعات آن برای صاحب بار یا اشخاص غیرمجاز قابل انتشار نیست.</div>")
        parts.append("</body></html>")
        return "".join(parts)

    def _export_statement_pdf_to_path(self, path, party, ledger, payments, summary, currency):
        import tempfile
        from pathlib import Path
        from rasme_kasebi_persian.ui.local_printing import render_html_to_pdf
        parent = os.path.dirname(os.path.abspath(path)) or os.getcwd()
        os.makedirs(parent, exist_ok=True)
        html_text = self._statement_html(party, ledger, payments, summary, currency)
        fd, html_path = tempfile.mkstemp(prefix="rasme_broker_statement_", suffix=".html", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(html_text)
            render_html_to_pdf(html_path, path, timeout=60)
            with open(path, "rb") as handle:
                if handle.read(5) != b"%PDF-" or os.path.getsize(path) < 500:
                    raise ValueError("فایل PDF صورت‌حساب معتبر نیست.")
        finally:
            try:
                os.remove(html_path)
            except OSError:
                pass
        return path

    def export_statement_pdf(self):
        try:
            party, profile, ledger, payments, summary, currency = self._statement_data()
        except Exception as exc:
            messagebox.showwarning("صورت‌حساب واسطه", normalize_persian_display(str(exc)), parent=self.frame)
            return
        safe_code = str(party.get("custom_code") or party.get("party_number") or "broker").strip()
        default_name = "صورت_حساب_واسطه_{}_{}.pdf".format(safe_code, datetime.now().strftime("%Y%m%d"))
        path = filedialog.asksaveasfilename(parent=self.frame, title="ذخیره صورت‌حساب محرمانه PDF",
                                            defaultextension=".pdf", initialfile=default_name,
                                            filetypes=(("فایل PDF", "*.pdf"),))
        if not path:
            return
        try:
            self._export_statement_pdf_to_path(path, party, ledger, payments, summary, currency)
            messagebox.showinfo("صورت‌حساب واسطه", "صورت‌حساب محرمانه PDF ذخیره شد.\n{}".format(path), parent=self.frame)
        except Exception as exc:
            messagebox.showerror("صورت‌حساب واسطه", normalize_persian_display(str(exc)), parent=self.frame)

    def send_statement_to_bale(self):
        if not self.bale_module_licensed:
            messagebox.showwarning("ارسال صورت‌حساب بله", "برای این عملیات، مجوز ماژول بله لازم است.", parent=self.frame)
            return
        try:
            party, profile, ledger, payments, summary, currency = self._statement_data()
        except Exception as exc:
            messagebox.showwarning("ارسال صورت‌حساب بله", normalize_persian_display(str(exc)), parent=self.frame)
            return

        targets = []
        club_runtime = self.customer_club_bot_runtime
        club_messaging = getattr(club_runtime, "messaging_service", None) if club_runtime is not None else None
        if club_messaging is not None:
            targets.append(("باشگاه مشتریان", club_messaging))
        if self.notification_messaging_service is not None:
            targets.append(("ربات اطلاع‌رسانی فاکتورها", self.notification_messaging_service))
        enabled_targets = []
        unlinked_targets = []
        for name, service in targets:
            try:
                if not service.is_sending_enabled():
                    continue
                # Broker statements are more sensitive than ordinary notices:
                # require an exact verified party binding on that bot, not only
                # a phone-number contact that might not yet be bound to this party.
                checker = getattr(service, "is_party_linked", None)
                if not callable(checker) or not checker(str(party.get("id") or ""), str(party.get("mobile") or "")):
                    unlinked_targets.append(name)
                    continue
                enabled_targets.append((name, service))
            except Exception:
                unlinked_targets.append(name)
        if not enabled_targets:
            suffix = (" اتصال تأییدشده برای همین پرونده پیدا نشد؛ ابتدا واسطه باید ربات را با شمارهٔ ثبت‌شدهٔ خودش متصل کند."
                      if unlinked_targets else " هیچ‌کدام از دو ربات بله برای ارسال فعال نیستند.")
            messagebox.showwarning(
                "ارسال صورت‌حساب بله",
                "هیچ فایل محرمانه‌ای ارسال نشد." + suffix,
                parent=self.frame)
            return
        target_names = "، ".join(name for name, _service in enabled_targets)
        if not messagebox.askyesno(
                "ارسال صورت‌حساب محرمانه",
                "صورت‌حساب شامل مبنای فاکتور، نرخ پورسانت، پرداخت‌ها و ماندهٔ این واسطه است.\n"
                "ارسال فقط به پروندهٔ واسطه و از مسیرهای فعال زیر انجام می‌شود:\n{}\n\nادامه می‌دهید؟".format(target_names),
                parent=self.frame):
            return

        temp_dir = tempfile.mkdtemp(prefix="rasme_broker_statement_")
        safe_code = re.sub(r"[^A-Za-z0-9_-]+", "_", str(party.get("custom_code") or party.get("party_number") or "broker"))[:36]
        path = os.path.join(temp_dir, "broker_statement_{}_{}.pdf".format(safe_code, datetime.now().strftime("%Y%m%d_%H%M%S")))
        results = []
        try:
            self._export_statement_pdf_to_path(path, party, ledger, payments, summary, currency)
            caption = "صورت‌حساب محرمانهٔ پورسانت واسطه‌گر {} | مانده {}".format(
                normalize_persian_display(party.get("display_name") or ""), self._money(summary.get("balance_minor"), currency))
            for name, service in enabled_targets:
                try:
                    result = service.send_document_to_party(
                        party, path, caption=caption, category="broker_commission_statement", actor=self.actor_name)
                    results.append((name, True, self._status_display((result or {}).get("status") or "ارسال ثبت شد")))
                except Exception as exc:
                    # Do not stop a second, independent bot if the first bot fails.
                    results.append((name, False, str(exc) or type(exc).__name__))

            # Queue the corresponding private text event into both durable bot outboxes.
            # Idempotency is scoped per issuance and per channel; processing one bot
            # never marks the other bot's event as delivered.
            statement_key = "statement:" + uuid.uuid4().hex
            try:
                self.sales_service.queue_broker_statement_notice(
                    str(party.get("id") or ""), statement_key,
                    int(summary.get("balance_minor") or 0), currency,
                    format_jalali(date.today(), persian_digits=False), self.actor_user_id)
            except Exception:
                pass
            if club_runtime is not None:
                try:
                    club_runtime.process_broker_notifications(limit=20)
                except Exception:
                    pass
            if self.notification_bot_broker_service is not None:
                try:
                    self.notification_bot_broker_service.process_pending(limit=20)
                except Exception:
                    pass

            for skipped_name in unlinked_targets:
                results.append((skipped_name, False,
                                "ارسال انجام نشد؛ اتصال تأییدشدهٔ همین پرونده در این ربات پیدا نشد."))
            lines = []
            for name, success, status in results:
                lines.append("{} — {}{}".format(normalize_persian_display(name), "موفق — " if success else "ناموفق — ",
                                                normalize_persian_display(status)[:220]))
            sent_count = sum(1 for _name, success, _status in results if success)
            title = "ارسال صورت‌حساب بله"
            body = "\n".join(lines) or "هیچ رباتی برای ارسال انتخاب/فعال نبود."
            if sent_count == 0:
                messagebox.showerror(title, "ارسال از هیچ‌کدام از ربات‌ها موفق نشد.\n\n" + body, parent=self.frame)
            elif sent_count < len(results):
                messagebox.showwarning(title, "صورت‌حساب فقط از بعضی مسیرها ارسال شد.\n\n" + body, parent=self.frame)
            else:
                messagebox.showinfo(title, "صورت‌حساب برای مسیرهای فعال ارسال شد.\n\n" + body, parent=self.frame)
        except Exception as exc:
            messagebox.showerror("ارسال صورت‌حساب بله", normalize_persian_display(str(exc)), parent=self.frame)
        finally:
            try:
                if os.path.exists(path):
                    os.remove(path)
                if os.path.isdir(temp_dir):
                    os.rmdir(temp_dir)
            except OSError:
                pass

    def record_payment(self):
        party = self._party_by_label.get(self.party_var.get())
        profile_id = str((party or {}).get("id") or "")
        if not profile_id or profile_id not in self._profile_by_party_id:
            messagebox.showwarning("پرداخت پورسانت", "ابتدا واسطه‌ای را انتخاب کنید که پرونده‌اش ثبت شده باشد.", parent=self.frame)
            return
        account = self._account_by_label.get(self.pay_account_var.get())
        if not account:
            messagebox.showwarning("پرداخت پورسانت", "صندوق یا حساب بانکی فعال انتخاب کنید.", parent=self.frame)
            return
        try:
            jalali_text = to_standard_digits(self.pay_date_var.get()).replace("-", "/").replace(".", "/").strip()
            parts = [int(x) for x in jalali_text.split("/")]
            if len(parts) != 3:
                raise ValueError("قالب تاریخ شمسی باید سال/ماه/روز باشد.")
            gdate = jalali_to_gregorian(parts[0], parts[1], parts[2]).isoformat()
            amount_text = to_standard_digits(self.pay_amount_var.get()).replace("٬", "").replace(",", "").replace(" ", "")
            if not amount_text.isdigit():
                raise ValueError("مبلغ پرداخت را به شکل عدد صحیح وارد کنید.")
            amount = int(amount_text)
            currency = str((self.financial_setup_service.get_settings() or {}).get("base_currency") or "IRT")
            result = self.sales_service.record_broker_payment({
                "party_id": profile_id, "amount_minor": amount, "currency_code": currency,
                "jalali_date": "{}/{}/{}".format(*parts), "gregorian_date": gdate,
                "financial_account_id": str(account.get("id") or ""),
                "reference_no": self.pay_reference_var.get(), "description": self.pay_description_var.get(),
            }, self.actor_user_id)
            messagebox.showinfo("پرداخت پورسانت", "پرداخت {} با وضعیت «{}» ثبت شد.".format(
                self._money(result.get("amount_minor"), currency), self._status_display(result.get("status"))), parent=self.frame)
            self.pay_amount_var.set("")
            self.pay_reference_var.set("")
            self.pay_description_var.set("")
            self.refresh()
        except Exception as exc:
            messagebox.showerror("پرداخت پورسانت", normalize_persian_display(str(exc)), parent=self.frame)
            self.refresh()

    def retry_failed_payments(self):
        party_id = self._selected_profile_id()
        failed = [p for p in self.sales_service.list_broker_payments(party_id)
                  if p.get("status") in ("خطا", "در انتظار ثبت")]
        if not failed:
            messagebox.showinfo("پرداخت پورسانت", "پرداخت خطادار یا در انتظار ثبت وجود ندارد.", parent=self.frame)
            return
        successes, errors = 0, []
        for item in failed:
            try:
                self.sales_service.retry_broker_payment(item["id"], self.actor_user_id)
                successes += 1
            except Exception as exc:
                errors.append(str(exc))
        messagebox.showinfo("پرداخت پورسانت", "تلاش دوباره انجام شد. موفق {}، باقی‌مانده یا خطا {}".format(
            to_persian_digits(successes), to_persian_digits(len(errors))), parent=self.frame)
        self.refresh()
