"""Bank-only transfer operations for Rasme Kasebi.

The screen records verified bank transfers in the accounting ledger. It does not
initiate a payment through a bank's private/mobile banking API.
"""
import os
import posixpath
import sqlite3
import tempfile
import zipfile
import xml.etree.ElementTree as ET
import uuid
import queue
import threading
from pathlib import Path
from types import SimpleNamespace
import tkinter as tk
from rasme_kasebi_persian.ui.responsive_treeview import make_treeview_responsive
from tkinter import ttk, messagebox, filedialog
from datetime import date

from rasme_kasebi_persian.core.jalali import format_jalali, jalali_to_gregorian
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_header, build_kodkhoda_section,
    build_rtl_field_caption, configure_rtl_combobox, configure_kodkhoda_treeview,
    configure_kodkhoda_tree_rows, insert_kodkhoda_row, theme_colors,
)
from rasme_kasebi_persian.ui.status_highlights import (
    cheque_row_tag, configure_cheque_status_tags,
)
from rasme_kasebi_persian.ui.jalali_date_picker import JalaliCalendarPopup
from rasme_shared_core.financial_setup import CURRENCY_TITLES, format_decimal_persian
from rasme_kasebi_persian.ui.localized_excel import write_xlsx
from rasme_kasebi_persian.ui.kodkhoda_layout import tree_logical_values
from rasme_shared_core.persian_text import (
    normalize_persian_display, to_standard_digits, to_persian_digits,
    rtl_isolated_text_run, rtl_money_text, search_matches,
)
from rasme_shared_core.cheques import ChequeService

from rasme_kasebi_persian.ui.persian_input import bind_grouped_amount_entry
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen
from rasme_kasebi_persian.ui.wait_dialog import center_toplevel

def _matching_transfer_party_labels(query, party_choice_labels, party_labels, party_records):
    """Return recipient suggestions without modifying the user's typed query."""
    query = str(query or "").strip()
    choices = list(party_choice_labels or ())
    if not query:
        return choices
    if query in (party_labels or {}):
        return [query]
    matches = []
    for label in choices:
        record = (party_records or {}).get(label) or {}
        if search_matches(
            query, label, record.get("display_name", ""),
            record.get("party_number", ""), record.get("national_code", ""),
            record.get("mobile", ""), record.get("phone", ""),
        ):
            matches.append(label)
    return matches


def _parse_amount(value):
    raw = to_standard_digits(str(value or ""))
    for char in (",", "٬", "،", " ", "\u00a0"):
        raw = raw.replace(char, "")
    if not raw or not raw.isdigit():
        raise ValueError("مبلغ انتقال را با ارقام صحیح وارد کنید.")
    amount = int(raw)
    if amount <= 0:
        raise ValueError("مبلغ انتقال باید بیشتر از صفر باشد.")
    return amount


def _parse_jalali(value):
    raw = to_standard_digits(str(value or "")).strip().replace("-", "/").replace(".", "/")
    parts = raw.split("/")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError("تاریخ باید به شکل سال/ماه/روز شمسی وارد شود.")
    try:
        year, month, day_value = [int(part) for part in parts]
        return jalali_to_gregorian(year, month, day_value).isoformat()
    except Exception:
        raise ValueError("تاریخ شمسی واردشده معتبر نیست.")


def _format_reconciliation_date(value):
    """Display imported Gregorian ledger dates as Persian Jalali dates."""
    raw = str(value or "").strip()
    if not raw:
        return "—"
    try:
        return format_jalali(date.fromisoformat(raw[:10]), persian_digits=True)
    except (TypeError, ValueError):
        pass
    try:
        return format_jalali(date.fromisoformat(_parse_jalali(raw)), persian_digits=True)
    except (TypeError, ValueError):
        return normalize_persian_display(raw)


class BankOperationsFrame(object):
    """Record internal bank transfers and bank payments to registered people."""

    MODES = ("انتقال بین حساب‌های بانکی خودمان", "انتقال بانکی / کارت‌به‌کارت به شخص")

    def __init__(self, parent, accounting_service, financial_setup_service, party_service,
                 actor_user_id, permissions=(), font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", on_close=None, on_success=None,
                 cheque_service=None, on_open_receipt=None, on_open_bank_expense=None,
                 data_directory=None, module_access_policy=None):
        self.parent = parent
        self.window = parent.winfo_toplevel()
        self.accounting_service = accounting_service
        self.financial_setup_service = financial_setup_service
        self.party_service = party_service
        self.actor_user_id = str(actor_user_id or "")
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_close = on_close
        self.on_success = on_success
        self.cheque_service = cheque_service
        self.on_open_receipt = on_open_receipt
        self.on_open_bank_expense = on_open_bank_expense
        self.data_directory = str(data_directory or "")
        self.module_access_policy = module_access_policy
        self.bank_reconciliation_enabled = self._bank_reconciliation_module_allowed("view")
        self.can_create = bool(self.permissions.intersection({"cashbank.create", "cashbank.manage"}))
        self.currency_code = str((self.financial_setup_service.get_settings() or {}).get("base_currency") or "IRT")
        self.currency_title = CURRENCY_TITLES.get(self.currency_code, self.currency_code)
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._idempotency_key = str(uuid.uuid4())
        self._cashbank_idempotency_key = str(uuid.uuid4())
        self.bank_accounts = [item for item in self.financial_setup_service.get_accounts(active_only=True)
                              if str(item.get("account_kind") or "") == "bank"]
        self.account_labels = {}
        self.recon_statement_metadata = {}
        self.recon_file_paths = []
        self.recon_preview_window = None
        self.recon_preview_tree = None
        self.recon_preview_detail = None
        self.recon_row_detail_window = None
        self.recon_row_detail_body = None
        self.recon_row_detail_decision = None
        self.recon_row_detail_index = None
        self.recon_user_decisions = {}
        self.recon_active_account_id = ""
        self._recon_main_tree = None
        self.recon_multi_sources = []
        self.recon_multi_results = []
        self.recon_multi_preview_window = None
        self.recon_multi_preview_tree = None
        self.recon_multi_preview_detail = None
        self._multi_search_queue = None
        self._multi_search_poll_job = None
        self._multi_search_cancel_event = threading.Event()
        self._disposed = False
        # Bank cheque history can contain many events. Keep rendering in small
        # Tk batches so opening the bank workspace remains responsive, and use
        # generation tokens to discard obsolete batches after a filter change.
        self._cheque_render_job = None
        self._cheque_render_generation = 0
        self._cheque_render_rows = []
        self._cheque_render_index = 0
        self._cheque_layout_job = None
        self._cheque_activity_load_queue = queue.Queue()
        self._cheque_activity_load_thread = None
        self._cheque_activity_load_poll_job = None
        self._cheque_activity_load_cancel_event = threading.Event()
        self._multi_wait_window = None
        self._single_wait_window = None
        self._single_wait_progress = None
        self.party_labels = {}
        self.party_records = {}
        self.party_choice_labels = ()
        self._build_options()
        self._build()
        if self.can_create:
            self._on_mode_changed()

    def _bank_reconciliation_module_allowed(self, action="view"):
        policy = getattr(self, "module_access_policy", None)
        if policy is None:
            # Standalone tests and unlicensed development builds stay open;
            # enforced production builds always inject a real policy.
            return True
        try:
            return bool(policy.allows_purchased_module("bank_reconciliation", action))
        except Exception:
            return False

    def _require_bank_reconciliation_module(self, action="view", notify=True):
        if self._bank_reconciliation_module_allowed(action):
            return True
        if notify:
            try:
                messagebox.showwarning(
                    "مغایرت/تطبیق حساب بانکی",
                    "مجوز دسترسی به این بخش فعال نیست.",
                    parent=getattr(self, "reconciliation_tab", self.frame),
                )
            except Exception:
                pass
        return False

    @staticmethod
    def _bank_account_display_label(account):
        """Use bank identity and its account number, never internal office titles."""
        account = dict(account or {})
        bank = normalize_persian_display(account.get("bank_name") or "بانک نامشخص").strip()
        # Account identifiers remain canonical in storage and lookup maps;
        # only their visible digits are localized for Persian UI consistency.
        account_number = to_persian_digits(str(account.get("account_number") or "").strip())
        sheba = to_persian_digits(str(account.get("sheba") or "").strip().upper())
        if account_number:
            return "{} | شماره حساب {}".format(bank, account_number)
        if sheba:
            return "{} | شبا {}".format(bank, sheba)
        return bank

    def _build_options(self):
        for item in self.bank_accounts:
            label = self._bank_account_display_label(item)
            if label in self.account_labels:
                label = "{} [{}]".format(label, str(item.get("id") or "")[-6:])
            self.account_labels[label] = str(item.get("id") or "")

        try:
            parties = self.party_service.list_parties(status="فعال") if self.party_service else []
        except Exception:
            parties = []
        for item in parties:
            party_id = str(item.get("id") or "")
            title = normalize_persian_display(item.get("display_name") or "")
            if not party_id or not title:
                continue
            number = str(item.get("party_number") or "")
            label = "{}{}".format(title, " | " + number if number else "")
            if label in self.party_records:
                label += " [{}]".format(party_id[-6:])
            self.party_labels[label] = party_id
            self.party_records[label] = item
        self.party_choice_labels = tuple(self.party_labels.keys())

    def _build(self):
        self.header = build_kodkhoda_header(
            self.frame, "عملیات بانک", self.font_family, self.theme_name,
        )
        notebook_style = ttk.Style(self.window)
        self.notebook_style_name = "BankOpsRTL.TNotebook"
        notebook_style.configure(
            self.notebook_style_name, tabposition="ne", padding=(2, 2),
            background=self.colors["background"],
        )
        notebook_style.configure(
            "BankOpsRTL.TNotebook.Tab", anchor="e", justify="right",
            padding=(14, 8), font=(self.font_family, 9, "bold"),
            background=self.colors["surface"], foreground=self.colors["text"],
        )
        notebook_style.map(
            "BankOpsRTL.TNotebook.Tab",
            background=[("selected", "#CFE8E6"), ("active", "#DCEAF2"),
                        ("!selected", self.colors["surface"])],
            foreground=[("selected", "#073B44"), ("active", "#17324D"),
                        ("!selected", self.colors["text"])],
            relief=[("selected", "flat"), ("!selected", "raised")],
        )
        self.notebook = ttk.Notebook(self.frame, style=self.notebook_style_name)
        self.notebook.pack(fill="both", expand=True, padx=8, pady=(2, 8))
        # The cheque follow-up tab is intentionally first in the bank workspace.
        self.cheques_tab = tk.Frame(self.notebook, bg=self.colors["background"])
        self.notebook.add(self.cheques_tab, text="پیگیری چک‌های بانکی")
        self._build_cheque_activity_tab()
        if self.can_create:
            self.transfer_tab = tk.Frame(self.notebook, bg=self.colors["background"])
            self.notebook.add(self.transfer_tab, text="ثبت انتقال بانکی")
            self._build_transfer_tab()
            self.bank_cashbox_tab = tk.Frame(self.notebook, bg=self.colors["background"])
            self.notebook.add(self.bank_cashbox_tab, text="واریز و برداشت بانکی")
            self._build_bank_cashbox_tab()
        # Reconciliation is a separately sellable module. The tab and every
        # direct operation remain unavailable unless its signed entitlement
        # is active; a finance license alone does not unlock this add-on.
        if self.bank_reconciliation_enabled:
            self.reconciliation_tab = tk.Frame(self.notebook, bg=self.colors["background"])
            self.notebook.add(self.reconciliation_tab, text="مغایرت/تطبیق حساب بانکی")
            self._build_reconciliation_tab()
        self.notebook.select(self.cheques_tab)
        self.notebook.bind("<<NotebookTabChanged>>", self._schedule_cheque_tree_layout, add="+")
        self.frame.after_idle(self._schedule_cheque_tree_layout)
        self.frame.after(120, self._schedule_cheque_tree_layout)

    def _schedule_cheque_tree_layout(self, _event=None):
        """Debounce and safely repair cheque-table geometry after tab mapping."""
        tree = getattr(self, "cheque_activity_tree", None)
        notebook = getattr(self, "notebook", None)
        if tree is None or notebook is None or getattr(self, "_disposed", False):
            return
        # update_idletasks() can synchronously emit Configure events. Do not
        # start a second layout pass while a pass is measuring the widgets.
        if getattr(self, "_cheque_layout_running", False):
            self._cheque_layout_reschedule = True
            return
        try:
            old_job = getattr(self, "_cheque_layout_job", None)
            if old_job is not None:
                try:
                    # This job was registered via tree.after/after_idle, so
                    # cancel it through the same widget that owns the Tcl command.
                    tree.after_cancel(old_job)
                except tk.TclError:
                    pass
                self._cheque_layout_job = None

            def apply_layout(attempt=0, settled=False):
                self._cheque_layout_job = None
                if getattr(self, "_disposed", False):
                    return
                if getattr(self, "_cheque_layout_running", False):
                    self._cheque_layout_reschedule = True
                    return
                self._cheque_layout_running = True
                next_plan = None
                try:
                    if not tree.winfo_exists() or notebook.select() != str(self.cheques_tab):
                        return
                    table_frame = getattr(self, "cheque_activity_table_frame", None)
                    if table_frame is not None and table_frame.winfo_exists():
                        table_frame.update_idletasks()
                    self.cheques_tab.update_idletasks()
                    tree.update_idletasks()
                    tab_width = max(1, int(self.cheques_tab.winfo_width()))
                    tree_width = max(1, int(tree.winfo_width()))
                    minimum_expected = max(420, int((tab_width - 24) * 0.78))
                    if tree_width < minimum_expected and attempt < 20:
                        next_plan = (75, attempt + 1, False)
                    else:
                        resize = getattr(tree, "_rasme_responsive_width_handler", None)
                        if callable(resize):
                            resize()
                        # The person column absorbs extra horizontal space.
                        try:
                            tree.column("party", stretch=True)
                        except (tk.TclError, RuntimeError):
                            pass
                        tree.xview_moveto(0.0)
                        if not settled:
                            next_plan = (120, attempt, True)
                except (tk.TclError, RuntimeError, TypeError, ValueError):
                    next_plan = None
                finally:
                    self._cheque_layout_running = False

                # Configure events during measuring are coalesced into at most
                # one follow-up, instead of recursively queuing many callbacks.
                reschedule = bool(getattr(self, "_cheque_layout_reschedule", False))
                self._cheque_layout_reschedule = False
                if next_plan is not None:
                    delay, next_attempt, next_settled = next_plan
                    self._cheque_layout_job = tree.after(
                        delay, lambda a=next_attempt, st=next_settled: apply_layout(a, st)
                    )
                elif reschedule and not getattr(self, "_disposed", False):
                    self._cheque_layout_job = tree.after_idle(
                        lambda callback=apply_layout: callback(0, False)
                    )

            # Use a unique wrapper; repeated direct registration of the nested
            # callback may leave stale Tk command names when geometry events
            # arrive quickly on older Windows/Tk builds.
            self._cheque_layout_job = tree.after_idle(lambda callback=apply_layout: callback())
        except (tk.TclError, RuntimeError):
            self._cheque_layout_job = None

    def _build_transfer_tab(self):
        hint = tk.Label(
            self.transfer_tab,
            text=("ثبت گردش بانکی و انتقال بین حساب‌ها؛ اجرای واقعی کارت‌به‌کارت باید از مسیر رسمی بانک انجام شده باشد."),
            font=(self.font_family, 8), bg=self.colors["background"],
            fg=self.colors["muted"], anchor="e", justify="right", wraplength=1100,
        )
        hint.pack(fill="x", padx=10, pady=(4, 6))
        section = build_kodkhoda_section(
            self.transfer_tab, "مشخصات انتقال", self.font_family, self.theme_name, padx=8, pady=4,
        )
        self.body = section.content
        for column in range(8):
            self.body.grid_columnconfigure(column, weight=1 if column in (0, 2, 4, 6) else 0)

        self.mode_var = tk.StringVar(value=self.MODES[0])
        self.mode_combo = ttk.Combobox(
            self.body, textvariable=self.mode_var, values=self.MODES,
            state="readonly", justify="right", font=(self.font_family, 9),
        )
        self.mode_combo.grid(row=0, column=4, columnspan=3, sticky="ew", padx=4, pady=5, ipady=3)
        configure_rtl_combobox(self.mode_combo, self.font_family, 9, self.theme_name, self.colors)
        build_rtl_field_caption(
            self.body, "نوع عملیات", self.font_family, 9, self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=7, sticky="e", padx=4, pady=5)

        account_values = tuple(self.account_labels.keys())
        self.source_var = tk.StringVar(value="")
        self.source_balance_var = tk.StringVar(value="پس از انتخاب حساب بانکی، موجودی دفترکل نمایش داده می‌شود.")
        source_host = tk.Frame(self.body, bg=self.colors["surface"])
        source_host.grid(row=1, column=4, columnspan=3, sticky="ew", padx=4, pady=3)
        source_host.grid_columnconfigure(0, weight=1)
        self.source_combo = ttk.Combobox(
            source_host, textvariable=self.source_var, values=account_values,
            state="readonly", justify="right", font=(self.font_family, 9),
        )
        self.source_combo.pack(fill="x", ipady=2)
        configure_rtl_combobox(self.source_combo, self.font_family, 9, self.theme_name, self.colors)
        # Keep each RTL fragment in its own widget. Classic Tk on Windows may
        # reorder mixed Persian/number/currency runs inside one Label; separate
        # fields make the visible order deterministic: caption, amount, unit.
        self.source_balance_panel = tk.Frame(
            source_host, bg=self.colors["accent_soft"], relief="solid", bd=1,
            highlightthickness=1, highlightbackground=self.colors["border"],
        )
        self.source_balance_panel.pack(side="right", fill="x", expand=True, anchor="e", pady=(3, 0))
        self.source_balance_panel.grid_columnconfigure(0, weight=1)

        self.source_balance_message_label = tk.Label(
            self.source_balance_panel, textvariable=self.source_balance_var,
            font=(self.font_family, 9, "bold"), bg=self.colors["accent_soft"],
            fg=self.colors["muted"], anchor="e", justify="right", padx=8, pady=4,
        )
        self.source_balance_message_label.grid(row=0, column=0, columnspan=8, sticky="ew")

        self.source_balance_label = tk.Label(
            self.source_balance_panel, text="موجودی فعلی:",
            font=(self.font_family, 9, "bold"), bg=self.colors["accent_soft"],
            fg=self.colors["navy"], anchor="e", justify="right", padx=5, pady=4,
        )
        self.source_balance_amount_label = tk.Label(
            self.source_balance_panel, text="", font=(self.font_family, 9, "bold"),
            bg=self.colors["accent_soft"], fg=self.colors["navy"], anchor="e", justify="right",
            padx=2, pady=4,
        )
        self.source_balance_currency_label = tk.Label(
            self.source_balance_panel, text=self.currency_title,
            font=(self.font_family, 9, "bold"), bg=self.colors["accent_soft"],
            fg=self.colors["navy"], anchor="e", justify="right", padx=5, pady=4,
        )
        self.source_balance_separator_label = tk.Label(
            self.source_balance_panel, text="|", font=(self.font_family, 9, "bold"),
            bg=self.colors["accent_soft"], fg=self.colors["muted"], anchor="center", padx=6, pady=4,
        )
        self.source_projected_caption_label = tk.Label(
            self.source_balance_panel, text="پس از انتقال:", font=(self.font_family, 9, "bold"),
            bg=self.colors["accent_soft"], fg=self.colors["navy"], anchor="e", justify="right",
            padx=5, pady=4,
        )
        self.source_projected_amount_label = tk.Label(
            self.source_balance_panel, text="", font=(self.font_family, 9, "bold"),
            bg=self.colors["accent_soft"], fg=self.colors["navy"], anchor="e", justify="right",
            padx=2, pady=4,
        )
        self.source_projected_currency_label = tk.Label(
            self.source_balance_panel, text=self.currency_title,
            font=(self.font_family, 9, "bold"), bg=self.colors["accent_soft"],
            fg=self.colors["navy"], anchor="e", justify="right", padx=5, pady=4,
        )
        self._source_balance_value_widgets = (
            self.source_balance_label, self.source_balance_amount_label,
            self.source_balance_currency_label, self.source_balance_separator_label,
            self.source_projected_caption_label, self.source_projected_amount_label,
            self.source_projected_currency_label,
        )
        self._source_balance_value_visible = False
        build_rtl_field_caption(
            self.body, "حساب بانکی مبدأ", self.font_family, 9, self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=1, column=7, sticky="ne", padx=4, pady=5)
        self.source_combo.bind("<<ComboboxSelected>>", self._refresh_source_bank_balance, add="+")

        self.destination_var = tk.StringVar(value="")
        self.destination_combo = ttk.Combobox(
            self.body, textvariable=self.destination_var, values=account_values,
            state="readonly", justify="right", font=(self.font_family, 9),
        )
        self.destination_combo.grid(row=1, column=0, columnspan=3, sticky="ew", padx=4, pady=5, ipady=3)
        configure_rtl_combobox(self.destination_combo, self.font_family, 9, self.theme_name, self.colors)
        self.destination_caption = build_rtl_field_caption(
            self.body, "حساب بانکی مقصد", self.font_family, 9,
            self.colors["surface"], self.colors["text"], bold=True,
        )
        self.destination_caption.grid(row=1, column=3, sticky="e", padx=4, pady=5)

        self.party_var = tk.StringVar(value="")
        self.party_search_hint_var = tk.StringVar(
            value="برای یافتن دریافت‌کننده، نام یا شماره شخص را تایپ کنید."
        )
        self.party_host = tk.Frame(self.body, bg=self.colors["surface"])
        self.party_host.grid(row=2, column=0, columnspan=3, sticky="ew", padx=4, pady=5)
        self.party_host.grid_columnconfigure(0, weight=1)
        self.party_combo = ttk.Combobox(
            self.party_host, textvariable=self.party_var, values=self.party_choice_labels,
            state="normal", justify="right", font=(self.font_family, 9),
        )
        self.party_combo.grid(row=0, column=0, sticky="ew", ipady=3)
        configure_rtl_combobox(self.party_combo, self.font_family, 9, self.theme_name, self.colors)
        self.party_search_hint = tk.Label(
            self.party_host, textvariable=self.party_search_hint_var,
            font=(self.font_family, 7), bg=self.colors["surface"],
            fg=self.colors["muted"], anchor="e", justify="right",
        )
        self.party_search_hint.grid(row=1, column=0, sticky="ew", padx=2, pady=(1, 0))
        self.party_combo.bind("<KeyRelease>", self._filter_transfer_party_choices, add="+")
        self.party_combo.bind("<<ComboboxSelected>>", self._accept_transfer_party_choice, add="+")
        self.party_caption = build_rtl_field_caption(
            self.body, "شخص دریافت‌کننده", self.font_family, 9,
            self.colors["surface"], self.colors["text"], bold=True,
        )
        self.party_caption.grid(row=2, column=3, sticky="e", padx=4, pady=5)

        self.card_last4_var = tk.StringVar(value="")
        self.card_last4_entry = ttk.Entry(
            self.body, textvariable=self.card_last4_var, justify="right",
            font=(self.font_family, 9),
        )
        self.card_last4_entry.grid(row=2, column=4, columnspan=3, sticky="ew", padx=4, pady=5, ipady=3)
        self.card_last4_caption = build_rtl_field_caption(
            self.body, "چهار رقم پایانی کارت مقصد", self.font_family, 9,
            self.colors["surface"], self.colors["text"], bold=True,
        )
        self.card_last4_caption.grid(row=2, column=7, sticky="e", padx=4, pady=5)

        self.amount_var = tk.StringVar(value="")
        self.amount_entry = ttk.Entry(
            self.body, textvariable=self.amount_var, justify="right",
            font=(self.font_family, 10),
        )
        self.amount_entry.grid(row=3, column=4, columnspan=3, sticky="ew", padx=4, pady=5, ipady=4)
        self.amount_var.trace_add("write", self._refresh_source_bank_balance)
        build_rtl_field_caption(
            self.body, "مبلغ انتقال ({})".format(self.currency_title), self.font_family, 9,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=3, column=7, sticky="e", padx=4, pady=5)

        self.date_var = tk.StringVar(value=format_jalali(date.today(), persian_digits=True))
        date_controls = tk.Frame(self.body, bg=self.colors["surface"])
        date_controls.grid(row=3, column=0, columnspan=3, sticky="ew", padx=4, pady=5)
        self.date_entry = ttk.Entry(
            date_controls, textvariable=self.date_var, justify="right",
            font=(self.font_family, 9),
        )
        self.date_entry.pack(side="right", fill="x", expand=True, padx=(0, 3), ipady=3)
        self.date_button = build_kodkhoda_button(
            date_controls, "انتخاب", lambda: JalaliCalendarPopup(
                self.frame, self.date_var.get(), on_select=self.date_var.set,
                font_family=self.font_family, theme_name=self.theme_name,
            ), self.font_family, self.theme_name,
        )
        self.date_button.pack(side="left", padx=(3, 0))
        build_rtl_field_caption(
            self.body, "تاریخ انتقال", self.font_family, 9,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=3, column=3, sticky="e", padx=4, pady=5)

        self.reference_var = tk.StringVar(value="")
        self.reference_entry = ttk.Entry(
            self.body, textvariable=self.reference_var, justify="right",
            font=(self.font_family, 9),
        )
        self.reference_entry.grid(row=4, column=4, columnspan=3, sticky="ew", padx=4, pady=5, ipady=3)
        build_rtl_field_caption(
            self.body, "شماره پیگیری بانک", self.font_family, 9,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=4, column=7, sticky="e", padx=4, pady=5)

        self.description_var = tk.StringVar(value="")
        self.description_entry = ttk.Entry(
            self.body, textvariable=self.description_var, justify="right",
            font=(self.font_family, 9),
        )
        self.description_entry.grid(row=4, column=0, columnspan=3, sticky="ew", padx=4, pady=5, ipady=3)
        build_rtl_field_caption(
            self.body, "شرح انتقال", self.font_family, 9,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=4, column=3, sticky="e", padx=4, pady=5)

        self.note_var = tk.StringVar(value="")
        self.note_label = tk.Label(
            self.body, textvariable=self.note_var, font=(self.font_family, 8),
            bg=self.colors["surface"], fg=self.colors["muted"], anchor="e", justify="right",
        )
        self.note_label.grid(row=5, column=0, columnspan=8, sticky="ew", padx=5, pady=(6, 2))
        self.transfer_attachment_path = ""
        self.transfer_attachment_var = tk.StringVar(value="بدون پیوست")
        attachment_row = tk.Frame(self.body, bg=self.colors["surface"])
        attachment_row.grid(row=6, column=0, columnspan=8, sticky="ew", padx=5, pady=4)
        build_kodkhoda_button(attachment_row, "انتخاب رسید", self._choose_transfer_attachment,
                              self.font_family, self.theme_name).pack(side="right", padx=3)
        tk.Label(attachment_row, textvariable=self.transfer_attachment_var,
                 font=(self.font_family, 8), bg=self.colors["surface"],
                 fg=self.colors["muted"], anchor="e", justify="right").pack(side="right", fill="x", expand=True, padx=5)

        actions = tk.Frame(self.transfer_tab, bg=self.colors["background"])
        self.transfer_action_row = actions
        actions.pack(fill="x", padx=10, pady=8)
        self.save_button = self._pack_action_button(actions, "ثبت انتقال بانکی", self.save, primary=True)
        self._pack_action_button(actions, "پاک کردن فرم", self.clear_form)
        self._pack_action_button(actions, "بستن", self.close)
        self._build_tab_output_toolbar(actions, "transfer")
        self.mode_combo.bind("<<ComboboxSelected>>", lambda _event: self._on_mode_changed())

    def _pack_action_button(self, parent, text, command, primary=False):
        """Compact action button; all tab actions remain on one horizontal row."""
        button = build_kodkhoda_button(
            parent, text, command, self.font_family, self.theme_name, primary=primary,
        )
        button.configure(font=(self.font_family, 7, "bold" if primary else "normal"), padx=4, pady=2)
        button.pack(side="right", padx=1, pady=2)
        return button

    def _build_tab_output_toolbar(self, parent, tab_key):
        """Add standard outputs to the tab's existing action row (never a second row)."""
        self._pack_action_button(parent, "چاپ",
            lambda key=tab_key: self._export_tab_output(key, "print"))
        self._pack_action_button(parent, "ذخیره PDF",
            lambda key=tab_key: self._export_tab_output(key, "pdf"))
        self._pack_action_button(parent, "اکسل",
            lambda key=tab_key: self._export_tab_output(key, "excel"))
        return parent

    @staticmethod
    def _attachment_name(path):
        return os.path.basename(str(path or "").replace("\\", "/")) or "بدون پیوست"

    def _tab_output_data(self, tab_key):
        """Return the visible/form data for the selected bank-operation tab."""
        if tab_key == "transfer":
            internal = self.mode_var.get() == self.MODES[0]
            fields = (
                ("date", "تاریخ انتقال", self.date_var.get()),
                ("mode", "نوع عملیات", self.mode_var.get()),
                ("source", "حساب بانکی مبدأ", self.source_var.get()),
                ("destination", "حساب بانکی مقصد" if internal else "شخص دریافت‌کننده",
                 self.destination_var.get() if internal else self.party_var.get()),
                ("card_last4", "چهار رقم پایانی کارت مقصد", "—" if internal else self.card_last4_var.get()),
                ("amount", "مبلغ انتقال ({})".format(self.currency_title), self.amount_var.get()),
                ("reference", "شماره پیگیری بانک", self.reference_var.get()),
                ("description", "شرح انتقال", self.description_var.get()),
                ("attachment", "پیوست رسید", self._attachment_name(self.transfer_attachment_path)),
            )
            headers = tuple((key, label) for key, label, _value in fields)
            if not str(self.amount_var.get() or "").strip():
                return "پیش‌نمایش ثبت انتقال بانکی", headers, [], "فرم هنوز مبلغ ندارد. ابتدا اطلاعات عملیات را وارد کنید."
            row = dict((key, value) for key, _label, value in fields)
            return "پیش‌نمایش ثبت انتقال بانکی", headers, [row], "اطلاعات فرم جاری؛ هنوز به معنی ثبت سند نیست."

        if tab_key == "cashbank":
            fields = (
                ("date", "تاریخ عملیات", self.cashbank_date_var.get()),
                ("direction", "نوع عملیات", self.cashbank_direction_var.get()),
                ("source", "حساب مبدأ", self.cashbank_source_var.get()),
                ("destination", "حساب مقصد", self.cashbank_destination_var.get()),
                ("amount", "مبلغ ({})".format(self.currency_title), self.cashbank_amount_var.get()),
                ("reference", "شماره پیگیری / رسید", self.cashbank_reference_var.get()),
                ("description", "شرح عملیات", self.cashbank_description_var.get()),
                ("attachment", "پیوست رسید", self._attachment_name(self.cashbank_attachment_path)),
            )
            headers = tuple((key, label) for key, label, _value in fields)
            if not str(self.cashbank_amount_var.get() or "").strip():
                return "پیش‌نمایش واریز و برداشت بانکی", headers, [], "فرم هنوز مبلغ ندارد. ابتدا اطلاعات عملیات را وارد کنید."
            row = dict((key, value) for key, _label, value in fields)
            return "پیش‌نمایش واریز و برداشت بانکی", headers, [row], "اطلاعات فرم جاری؛ هنوز به معنی ثبت سند نیست."

        if tab_key == "reconciliation":
            labels = {"matched": "تطبیق خودکار", "matched_manual": "تطبیق تأییدشده",
                      "suggested": "پیشنهاد تطبیق هوشمند", "group_suggested": "پیشنهاد تطبیق تجمیعی",
                      "reversal_suggested": "پیشنهاد بررسی برگشت", "reversal_link_confirmed": "ارتباط برگشت تأییدشده",
            "duplicate_review": "تراکنش تکراری احتمالی",
                      "review": "نیازمند بررسی دستی", "bank_only": "فقط در بانک",
                      "ledger_only": "فقط در نرم‌افزار"}
            headers = (
                ("date", "تاریخ"), ("status", "نتیجه بررسی"), ("amount", "مبلغ"),
                ("direction", "جهت گردش"), ("reference", "شماره پیگیری / سند"),
                ("description", "شرح"),
            )
            metadata = dict(getattr(self, "recon_statement_metadata", {}) or {})
            application_currency_code = str(metadata.get("application_currency_code") or self.currency_code)
            application_currency_title = CURRENCY_TITLES.get(
                application_currency_code, self.currency_title)
            rows = []
            for item in self.recon_results:
                source = self._reconciliation_result_display(item)
                description = source.get("description") or ""
                if item.get("status") in ("review", "duplicate_review") and item.get("candidate_count"):
                    description = "{} | {} مورد مشابه".format(
                        description, format_decimal_persian(item.get("candidate_count") or 0))
                elif item.get("status") in ("review", "duplicate_review"):
                    description = "{} | بررسی دستی لازم است".format(description)
                if source.get("operation_title"):
                    description = "{} | نوع عملیات: {}".format(description, source.get("operation_title"))
                if source.get("operation_phrase"):
                    description = "{} | عبارت بانک: {}".format(description, source.get("operation_phrase"))
                if item.get("match_score") is not None:
                    description = "{} | امتیاز تطبیق: {} از ۱۰۰".format(
                        description, format_decimal_persian(item.get("match_score")))
                if item.get("match_reason"):
                    description = "{} | دلیل: {}".format(description, "؛ ".join(item.get("match_reason") or ()))
                for cross_candidate in item.get("cross_account_candidates") or ():
                    cross_row = dict(cross_candidate.get("ledger") or {})
                    cross_description = cross_row.get("reconciliation_description") or cross_row.get("description") or ""
                    description += " | سابقه مشابه در حساب دیگر: {}، تاریخ {}، مبلغ {}، مرجع {}، قدرت شواهد {} از ۱۰۰، {}".format(
                        cross_candidate.get("account_title") or "حساب دیگر",
                        _format_reconciliation_date(cross_row.get("date")),
                        format_decimal_persian(cross_row.get("amount_minor") or 0),
                        cross_row.get("reference") or cross_row.get("journal_no") or "—",
                        format_decimal_persian(cross_candidate.get("evidence_score") or cross_candidate.get("match_score") or 0),
                        cross_description)
                rows.append({
                    "status": labels.get(item.get("status"), str(item.get("status") or "")),
                    "date": _format_reconciliation_date(source.get("date")),
                    "amount": (
                        rtl_money_text(
                            format_decimal_persian(source.get("amount_minor") or 0),
                            source.get("amount_unit_label") or "ریال",
                        ) + " — تبدیل‌ناپذیر"
                        if source.get("amount_conversion_error")
                        else rtl_money_text(
                            format_decimal_persian(source.get("amount_minor") or 0),
                            application_currency_title,
                        )
                    ),
                    "direction": "واریز" if source.get("direction") == "inflow" else "برداشت",
                    "reference": source.get("reference") or "—",
                    "description": description or "—",
                })
            if not rows:
                return "گزارش مغایرت/تطبیق حساب بانکی", headers, [], "هنوز نتیجهٔ بررسی برای خروجی پیدا نشد."
            currency_code = str(metadata.get("amount_currency_code") or self.currency_code)
            currency_title = CURRENCY_TITLES.get(currency_code, currency_code)
            scope_start = metadata.get("scope_start_date") or metadata.get("statement_period_start") or ""
            scope_end = metadata.get("scope_end_date") or metadata.get("statement_period_end") or ""
            scope_source = metadata.get("scope_source") or "بازهٔ ثبت‌شده در فایل بانک"
            period_text = "{} تا {} | {}".format(
                _format_reconciliation_date(scope_start) if scope_start else "نامشخص",
                _format_reconciliation_date(scope_end) if scope_end else "نامشخص",
                scope_source,
            )
            direction_title = {"inflow": "فقط واریزها", "outflow": "فقط برداشت‌ها"}.get(
                metadata.get("transaction_direction_filter"), "همهٔ جهت‌ها")
            if metadata.get("direction_filter_warning"):
                direction_title += "؛ فیلتر جهت به علت تعارض سربرگ و ردیف‌ها اعمال نشد"
            imported_count = int(metadata.get("imported_row_count") or 0)
            inflow_count = int(metadata.get("imported_inflow_count") or 0)
            outflow_count = int(metadata.get("imported_outflow_count") or 0)
            inflow_total = format_decimal_persian(metadata.get("imported_inflow_total") or 0)
            outflow_total = format_decimal_persian(metadata.get("imported_outflow_total") or 0)
            converted_inflow_total = format_decimal_persian(metadata.get("converted_inflow_total") or 0)
            converted_outflow_total = format_decimal_persian(metadata.get("converted_outflow_total") or 0)
            unconvertible_count = format_decimal_persian(metadata.get("unconvertible_amount_count") or 0)
            column_map = metadata.get("amount_column_map") or {}
            column_text = "واریز: {} | برداشت: {}".format(
                column_map.get("credit") or column_map.get("amount") or "نامشخص",
                column_map.get("debit") or "نامشخص",
            )
            filter_fields = [
                ("حساب بانکی", "{} | {}".format(metadata.get("account_title") or "—",
                                                    metadata.get("bank_name") or "بانک")),
                ("فایل گردش بانک", metadata.get("file_name") or self._attachment_name(self.recon_file_path)),
                ("بازه صورت‌حساب", period_text),
                ("نوع تراکنش انتخاب‌شده در بانک", metadata.get("transaction_filter_text") or "فیلتر مشخصی در سربرگ نبود"),
                ("محدودهٔ تطبیق دفترکل", direction_title),
                ("تعداد گردش‌های خوانده‌شده", format_decimal_persian(imported_count)),
                ("واریزهای فایل", "{} مورد | {}".format(
                    format_decimal_persian(inflow_count), rtl_money_text(inflow_total, currency_title))),
                ("برداشت‌های فایل", "{} مورد | {}".format(
                    format_decimal_persian(outflow_count), rtl_money_text(outflow_total, currency_title))),
                ("مبالغ قابل مقایسه به واحد نرم‌افزار", "واریز: {} | برداشت: {}".format(
                    rtl_money_text(converted_inflow_total, application_currency_title),
                    rtl_money_text(converted_outflow_total, application_currency_title))),
                ("واحد مبلغ و ردیف‌های نیازمند بررسی", "{} به {} | {} ردیف".format(
                    currency_title, application_currency_title, unconvertible_count)),
                ("ستون‌های مبلغ در فایل", column_text),
                ("تعداد ردیف‌های نتیجه", format_decimal_persian(len(self.recon_results))),
            ]
            return "گزارش مغایرت/تطبیق حساب بانکی", headers, rows, filter_fields

        if tab_key == "cheques":
            headers = (
                ("date", "تاریخ رویداد"), ("account", "حساب بانکی"), ("direction", "نوع چک"),
                ("cheque_no", "شماره چک"), ("party", "نام شخص پرداخت‌کننده / دریافت‌کننده"),
                ("issue_date", "تاریخ صدور"), ("due_date", "تاریخ سررسید"),
                ("status", "وضعیت"), ("amount", "مبلغ"),
                ("reference", "شماره پیگیری"), ("description", "شرح رویداد"),
            )
            rows = []
            for item_id in self.cheque_activity_tree.get_children():
                values = tree_logical_values(self.cheque_activity_tree, item_id)
                rows.append(dict((headers[index][0], values[index] if index < len(values) else "")
                                 for index in range(len(headers))))
            filter_summary = "حساب: {} | وضعیت: {} | نوع چک: {} | جست‌وجو: {} | از: {} | تا: {}".format(
                self.cheque_account_var.get(), self.cheque_status_var.get(), self.cheque_direction_var.get(),
                self.cheque_search_var.get() or "همه", self.cheque_start_var.get() or "از ابتدا",
                self.cheque_end_var.get() or "تا امروز")
            if not rows:
                return "پیگیری چک‌های بانکی", headers, [], "برای فیلترهای فعلی ردیفی پیدا نشد. " + filter_summary
            return "پیگیری چک‌های بانکی", headers, rows, filter_summary
        raise ValueError("بخش عملیات بانک برای خروجی شناخته نشد.")

    def _export_tab_output(self, tab_key, output_kind):
        """Print, save PDF or export the active tab without changing accounting data."""
        temporary_path = None
        try:
            if output_kind not in ("print", "pdf", "excel"):
                raise ValueError("نوع خروجی عملیات بانک شناخته نشد.")
            title, headers, rows, filter_summary = self._tab_output_data(tab_key)
            if not rows:
                messagebox.showinfo("خروجی عملیات بانک", filter_summary, parent=self.frame)
                return False
            if output_kind == "excel":
                path = filedialog.asksaveasfilename(
                    parent=self.frame, title="ذخیره {} در اکسل".format(title),
                    defaultextension=".xlsx", initialfile="{}.xlsx".format(title),
                    filetypes=(("فایل اکسل", "*.xlsx"),),
                )
                if not path:
                    return False
                keys = tuple(item[0] for item in headers)
                labels = tuple(item[1] for item in headers)
                values = [tuple(row.get(key, "—") for key in keys) for row in rows]
                if isinstance(filter_summary, (list, tuple)):
                    footer_summary = " | ".join(
                        "{}: {}".format(item[0], item[1]) for item in filter_summary
                        if len(item) >= 2 and str(item[1] or "").strip()
                    )
                else:
                    footer_summary = str(filter_summary or "")

                # Write to a temporary file beside the requested destination. A failed
                # writer/validator must never destroy an existing workbook or leave a
                # partial file pretending to be the requested output.
                target_dir = os.path.dirname(os.path.abspath(path)) or os.getcwd()
                temp_fd, temporary_path = tempfile.mkstemp(
                    prefix=".rasme_bank_export_", suffix=".xlsx", dir=target_dir,
                )
                os.close(temp_fd)
                write_xlsx(temporary_path, title[:31], labels, values, self.colors,
                           footer_text="{} | {}".format(title, footer_summary))

                with zipfile.ZipFile(temporary_path, "r") as workbook:
                    bad_member = workbook.testzip()
                    if bad_member:
                        raise ValueError("ساختار فایل اکسل ناقص است: {}".format(bad_member))
                    workbook_members = set(workbook.namelist())
                    required_members = (
                        "[Content_Types].xml", "_rels/.rels", "xl/workbook.xml",
                        "xl/_rels/workbook.xml.rels",
                    )
                    missing_members = [name for name in required_members if name not in workbook_members]
                    worksheet_members = sorted(
                        name for name in workbook_members
                        if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
                    )
                    if missing_members or not worksheet_members:
                        missing_text = ", ".join(missing_members)
                        if not worksheet_members:
                            missing_text = (missing_text + ", " if missing_text else "") + "xl/worksheets/sheet*.xml"
                        raise ValueError("فایل ZIP ساخته شد، اما ساختار ضروری اکسل کامل نیست: {}".format(missing_text))

                    def _xml_root(member_name, expected_local_name):
                        try:
                            root = ET.fromstring(workbook.read(member_name))
                        except (ET.ParseError, UnicodeDecodeError) as xml_error:
                            raise ValueError("بخش XML فایل اکسل معتبر نیست: {}".format(member_name)) from xml_error
                        local_name = root.tag.rsplit("}", 1)[-1]
                        if local_name != expected_local_name:
                            raise ValueError("نوع XML فایل اکسل معتبر نیست: {}".format(member_name))
                        return root

                    content_types_root = _xml_root("[Content_Types].xml", "Types")
                    package_relationships_root = _xml_root("_rels/.rels", "Relationships")
                    workbook_root = _xml_root("xl/workbook.xml", "workbook")
                    relationships_root = _xml_root("xl/_rels/workbook.xml.rels", "Relationships")
                    for worksheet_member in worksheet_members:
                        _xml_root(worksheet_member, "worksheet")

                    def _xml_children(root, local_name):
                        return [element for element in list(root)
                                if element.tag.rsplit("}", 1)[-1] == local_name]

                    content_overrides = {
                        str(element.attrib.get("PartName", "")).lstrip("/"): str(element.attrib.get("ContentType", ""))
                        for element in _xml_children(content_types_root, "Override")
                    }
                    workbook_content_type = content_overrides.get("xl/workbook.xml", "")
                    if workbook_content_type != "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml":
                        raise ValueError("نوع محتوای کارپوشه در فایل اکسل معتبر نیست.")

                    root_office_document_found = False
                    for relationship in _xml_children(package_relationships_root, "Relationship"):
                        if str(relationship.attrib.get("Type", "")).endswith("/officeDocument"):
                            target = str(relationship.attrib.get("Target") or "").replace("\\", "/")
                            resolved = posixpath.normpath(target.lstrip("/") if target.startswith("/") else target)
                            if resolved == "xl/workbook.xml":
                                root_office_document_found = True
                                break
                    if not root_office_document_found:
                        raise ValueError("ارتباط ریشهٔ فایل اکسل با کارپوشه معتبر نیست.")

                    sheets_elements = _xml_children(workbook_root, "sheets")
                    sheets_element = sheets_elements[0] if sheets_elements else None
                    sheet_elements = _xml_children(sheets_element, "sheet") if sheets_element is not None else []
                    if not sheet_elements:
                        raise ValueError("فایل اکسل هیچ برگهٔ کاری معتبری ندارد.")

                    relationship_by_id = {}
                    relationship_namespace = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
                    for relationship in _xml_children(relationships_root, "Relationship"):
                        relationship_by_id[relationship.attrib.get("Id", "")] = relationship.attrib

                    referenced_worksheets = []
                    for sheet_element in sheet_elements:
                        relationship_id = sheet_element.attrib.get(relationship_namespace + "id", "")
                        relationship = relationship_by_id.get(relationship_id, {})
                        if not str(relationship.get("Type", "")).endswith("/worksheet"):
                            raise ValueError("ارجاع برگهٔ کاری در فایل اکسل معتبر نیست.")
                        target = str(relationship.get("Target") or "").replace("\\", "/")
                        if target.startswith("/"):
                            resolved_target = posixpath.normpath(target).lstrip("/")
                        else:
                            resolved_target = posixpath.normpath(posixpath.join("xl", target))
                        if (not resolved_target.startswith("xl/worksheets/")
                                or resolved_target not in workbook_members):
                            raise ValueError("فایل برگهٔ کاریِ معرفی‌شده در اکسل پیدا نشد.")
                        worksheet_content_type = content_overrides.get(resolved_target, "")
                        if worksheet_content_type != "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml":
                            raise ValueError("نوع محتوای برگهٔ کاری در فایل اکسل معتبر نیست.")
                        referenced_worksheets.append(resolved_target)
                    if not referenced_worksheets:
                        raise ValueError("فایل اکسل برگهٔ کاری قابل استفاده ندارد.")

                # Only replace the user's chosen destination after every check passes.
                os.replace(temporary_path, path)
                temporary_path = None
                # The destination has been atomically replaced and validated.
                # A destroyed Tk parent can make the informational dialog fail;
                # that must not report a successfully saved workbook as failed.
                try:
                    messagebox.showinfo("خروجی اکسل", "فایل اکسل ذخیره شد.\n{}".format(path), parent=self.frame)
                except Exception:
                    pass
                return True

            from rasme_kasebi_persian.ui.operational_reports import build_operational_report_html
            from rasme_kasebi_persian.ui.local_printing import open_local_html_file
            html_report = build_operational_report_html(
                title, headers, rows, self.theme_name, filter_summary=filter_summary,
            )
            output_dir = os.path.join(tempfile.gettempdir(), "RasmeKasebi", "reports")
            if not os.path.isdir(output_dir):
                os.makedirs(output_dir)
            file_stem = "bank_ops_{}".format(tab_key)
            report_path = os.path.join(output_dir, file_stem + ".html")
            with open(report_path, "w", encoding="utf-8") as handle:
                handle.write(html_report)
            open_local_html_file(report_path)
            if output_kind == "pdf":
                # The report HTML has been written and opened already. If the
                # page is being destroyed, failure of this follow-up notice
                # does not undo that completed output workflow.
                try:
                    messagebox.showinfo(
                        "ذخیره PDF", "پنجره چاپ باز شد. برای ساخت فایل PDF، مقصد «ذخیره به‌صورت PDF» را انتخاب کنید.",
                        parent=self.frame,
                    )
                except Exception:
                    pass
            return True
        except Exception as exc:
            # Reporting an export failure must not itself leak a second Tk error
            # when the parent window has already been destroyed. Preserve the
            # operation result (False) even if the notification cannot be shown.
            try:
                messagebox.showerror(
                    "خروجی عملیات بانک", "ساخت خروجی ناموفق بود.\n{}".format(exc),
                    parent=self.frame,
                )
            except Exception:
                pass
            return False
        finally:
            if temporary_path and os.path.exists(temporary_path):
                try:
                    os.remove(temporary_path)
                except OSError:
                    pass

    def _choose_transfer_attachment(self):
        path = filedialog.askopenfilename(parent=self.frame, title="انتخاب رسید بانکی")
        if path:
            self.transfer_attachment_path = path
            self.transfer_attachment_var.set(path.split("/")[-1].split("\\")[-1])

    def _attach_bank_document(self, journal_id, source_id=None):
        path = str(source_id or "").strip()
        if not path or not journal_id:
            return
        service = getattr(self.window, "_rasme_attachment_service", None)
        if service is None:
            messagebox.showwarning("ذخیره پیوست", "عملیات مالی ثبت شد، اما سرویس پیوست اسناد در دسترس نیست و رسید ذخیره نشد.", parent=self.frame)
            return False
        try:
            service.add_file("accounting_journal", str(journal_id), path, self.actor_user_id)
            return True
        except Exception as exc:
            messagebox.showwarning("ذخیره پیوست", "عملیات مالی ثبت شد، اما ذخیره رسید ناموفق بود. از جزئیات سند دوباره پیوست کنید.\n{}".format(exc), parent=self.frame)
            return False

    def _build_bank_cashbox_tab(self):
        hint = tk.Label(
            self.bank_cashbox_tab,
            text="واریز به بانک یعنی انتقال از صندوق به حساب بانکی؛ برداشت از بانک یعنی انتقال از حساب بانکی به صندوق. واریز مستقیم از شخص و هزینه/کارمزد بانکی از مسیر دریافت یا هزینه ثبت می‌شود تا سند حسابداری صحیح داشته باشد.",
            font=(self.font_family, 8), bg=self.colors["background"],
            fg=self.colors["muted"], anchor="e", justify="right", wraplength=1100,
        )
        hint.pack(fill="x", padx=10, pady=(5, 6))
        section = build_kodkhoda_section(
            self.bank_cashbox_tab, "مشخصات واریز یا برداشت", self.font_family,
            self.theme_name, padx=8, pady=4,
        )
        body = section.content
        for column in range(8):
            body.grid_columnconfigure(column, weight=1 if column in (0, 2, 4, 6) else 0)
        all_accounts = self.financial_setup_service.get_accounts(active_only=True)
        self.cashbank_account_labels = {}
        values = []
        for item in all_accounts:
            kind = "حساب بانکی" if item.get("account_kind") == "bank" else "صندوق"
            suffix = item.get("bank_name") or item.get("cashbox_code") or item.get("account_number") or ""
            suffix = to_persian_digits(normalize_persian_display(suffix))
            label = "{} | {}{}".format(kind, item.get("title") or "بدون عنوان", " | " + suffix if suffix else "")
            if label in self.cashbank_account_labels:
                label += " [{}]".format(str(item.get("id") or "")[-6:])
            self.cashbank_account_labels[label] = str(item.get("id") or "")
            values.append(label)
        self.cashbank_direction_var = tk.StringVar(value="واریز به بانک")
        direction = ttk.Combobox(body, textvariable=self.cashbank_direction_var,
                                 values=("واریز به بانک", "برداشت از بانک"),
                                 state="readonly", justify="right", font=(self.font_family, 9))
        direction.grid(row=0, column=4, columnspan=3, sticky="ew", padx=4, pady=5, ipady=3)
        configure_rtl_combobox(direction, self.font_family, 9, self.theme_name, self.colors)
        build_rtl_field_caption(body, "نوع عملیات", self.font_family, 9,
                                self.colors["surface"], self.colors["text"], bold=True).grid(
            row=0, column=7, sticky="e", padx=4, pady=5)
        self.cashbank_source_var = tk.StringVar(value="")
        self.cashbank_destination_var = tk.StringVar(value="")
        self.cashbank_source_combo = ttk.Combobox(body, textvariable=self.cashbank_source_var,
            values=tuple(values), state="readonly", justify="right", font=(self.font_family, 9))
        self.cashbank_source_combo.grid(row=1, column=4, columnspan=3, sticky="ew", padx=4, pady=5, ipady=3)
        configure_rtl_combobox(self.cashbank_source_combo, self.font_family, 9, self.theme_name, self.colors)
        build_rtl_field_caption(body, "حساب مبدأ", self.font_family, 9,
                                self.colors["surface"], self.colors["text"], bold=True).grid(
            row=1, column=7, sticky="e", padx=4, pady=5)
        self.cashbank_destination_combo = ttk.Combobox(body, textvariable=self.cashbank_destination_var,
            values=tuple(values), state="readonly", justify="right", font=(self.font_family, 9))
        self.cashbank_destination_combo.grid(row=1, column=0, columnspan=3, sticky="ew", padx=4, pady=5, ipady=3)
        configure_rtl_combobox(self.cashbank_destination_combo, self.font_family, 9, self.theme_name, self.colors)
        build_rtl_field_caption(body, "حساب مقصد", self.font_family, 9,
                                self.colors["surface"], self.colors["text"], bold=True).grid(
            row=1, column=3, sticky="e", padx=4, pady=5)
        self.cashbank_amount_var = tk.StringVar(value="")
        amount = ttk.Entry(body, textvariable=self.cashbank_amount_var, justify="right", font=(self.font_family, 10))
        amount.grid(row=2, column=4, columnspan=3, sticky="ew", padx=4, pady=5, ipady=4)
        bind_grouped_amount_entry(amount)
        build_rtl_field_caption(body, "مبلغ ({})".format(self.currency_title), self.font_family, 9,
                                self.colors["surface"], self.colors["text"], bold=True).grid(
            row=2, column=7, sticky="e", padx=4, pady=5)
        self.cashbank_date_var = tk.StringVar(value=format_jalali(date.today(), persian_digits=True))
        cashbank_date_controls = tk.Frame(body, bg=self.colors["surface"])
        cashbank_date_controls.grid(row=2, column=0, columnspan=3, sticky="ew", padx=4, pady=5)
        self.cashbank_date_entry = ttk.Entry(
            cashbank_date_controls, textvariable=self.cashbank_date_var,
            justify="right", font=(self.font_family, 9),
        )
        self.cashbank_date_entry.pack(side="right", fill="x", expand=True, padx=(0, 3), ipady=3)
        self.cashbank_date_button = build_kodkhoda_button(
            cashbank_date_controls, "انتخاب", lambda: JalaliCalendarPopup(
                self.frame, self.cashbank_date_var.get(), on_select=self.cashbank_date_var.set,
                font_family=self.font_family, theme_name=self.theme_name), self.font_family, self.theme_name,
        )
        self.cashbank_date_button.pack(side="left", padx=(3, 0))
        build_rtl_field_caption(body, "تاریخ عملیات", self.font_family, 9,
                                self.colors["surface"], self.colors["text"], bold=True).grid(
            row=2, column=3, sticky="e", padx=4, pady=5)
        self.cashbank_reference_var = tk.StringVar(value="")
        ref = ttk.Entry(body, textvariable=self.cashbank_reference_var, justify="right", font=(self.font_family, 9))
        ref.grid(row=3, column=4, columnspan=3, sticky="ew", padx=4, pady=5, ipady=3)
        build_rtl_field_caption(body, "شماره پیگیری / رسید", self.font_family, 9,
                                self.colors["surface"], self.colors["text"], bold=True).grid(
            row=3, column=7, sticky="e", padx=4, pady=5)
        self.cashbank_description_var = tk.StringVar(value="")
        desc = ttk.Entry(body, textvariable=self.cashbank_description_var, justify="right", font=(self.font_family, 9))
        desc.grid(row=3, column=0, columnspan=3, sticky="ew", padx=4, pady=5, ipady=3)
        build_rtl_field_caption(body, "شرح عملیات", self.font_family, 9,
                                self.colors["surface"], self.colors["text"], bold=True).grid(
            row=3, column=3, sticky="e", padx=4, pady=5)
        self.cashbank_attachment_path = ""
        self.cashbank_attachment_var = tk.StringVar(value="بدون پیوست")
        attach_row = tk.Frame(body, bg=self.colors["surface"])
        attach_row.grid(row=4, column=0, columnspan=8, sticky="ew", padx=5, pady=4)
        build_kodkhoda_button(attach_row, "انتخاب رسید", self._choose_cashbank_attachment,
                              self.font_family, self.theme_name).pack(side="right", padx=3)
        tk.Label(attach_row, textvariable=self.cashbank_attachment_var, font=(self.font_family, 8),
                 bg=self.colors["surface"], fg=self.colors["muted"], anchor="e").pack(
            side="right", fill="x", expand=True, padx=5)
        actions = tk.Frame(self.bank_cashbox_tab, bg=self.colors["background"])
        self.cashbank_action_row = actions
        actions.pack(fill="x", padx=10, pady=8)
        self.cashbank_save_button = self._pack_action_button(
            actions, "ثبت واریز / برداشت", self.save_bank_cashbox_movement, primary=True)
        self._pack_action_button(actions, "پاک کردن فرم", self.clear_cashbank_form)
        if self.can_create and callable(self.on_open_receipt):
            self._pack_action_button(actions, "ثبت واریز از شخص", self.on_open_receipt)
        if self.can_create and callable(self.on_open_bank_expense):
            self._pack_action_button(actions, "ثبت هزینه / کارمزد", self.on_open_bank_expense)
        self._pack_action_button(actions, "بستن", self.close)
        self._build_tab_output_toolbar(actions, "cashbank")
        direction.bind("<<ComboboxSelected>>", lambda _event: self._sync_cashbank_direction())
        self._sync_cashbank_direction()

    def _choose_cashbank_attachment(self):
        path = filedialog.askopenfilename(parent=self.frame, title="انتخاب رسید بانکی")
        if path:
            self.cashbank_attachment_path = path
            self.cashbank_attachment_var.set(path.split("/")[-1].split("\\")[-1])

    def _sync_cashbank_direction(self):
        source_bank = self.cashbank_direction_var.get() == "برداشت از بانک"
        accounts = self.financial_setup_service.get_accounts(active_only=True)
        allowed_source = {str(x.get("id")) for x in accounts if x.get("account_kind") == ("bank" if source_bank else "cashbox")}
        allowed_dest = {str(x.get("id")) for x in accounts if x.get("account_kind") == ("cashbox" if source_bank else "bank")}
        source_values = [label for label, account_id in self.cashbank_account_labels.items() if account_id in allowed_source]
        dest_values = [label for label, account_id in self.cashbank_account_labels.items() if account_id in allowed_dest]
        self.cashbank_source_combo.configure(values=tuple(source_values))
        self.cashbank_destination_combo.configure(values=tuple(dest_values))
        if self.cashbank_source_var.get() not in source_values:
            self.cashbank_source_var.set("")
        if self.cashbank_destination_var.get() not in dest_values:
            self.cashbank_destination_var.set("")

    def save_bank_cashbox_movement(self):
        if not self.permissions.intersection({"cashbank.create", "cashbank.manage"}):
            messagebox.showerror("عدم دسترسی", "مجوز ثبت عملیات بانکی برای این کاربر فعال نیست.", parent=self.frame)
            return
        self.cashbank_save_button.configure(state="disabled")
        try:
            source_id = self.cashbank_account_labels.get(self.cashbank_source_var.get(), "")
            destination_id = self.cashbank_account_labels.get(self.cashbank_destination_var.get(), "")
            if not source_id or not destination_id:
                raise ValueError("حساب مبدأ و مقصد را انتخاب کنید.")
            amount = _parse_amount(self.cashbank_amount_var.get())
            gregorian_date = _parse_jalali(self.cashbank_date_var.get())
            jalali_date = normalize_persian_display(self.cashbank_date_var.get())
            description = normalize_persian_display(self.cashbank_description_var.get(), convert_digits=False).strip()
            if not description:
                description = "واریز به بانک" if self.cashbank_direction_var.get() == "واریز به بانک" else "برداشت از بانک"
            result = self.accounting_service.record_bank_cashbox_movement({
                "source_account_id": source_id, "destination_account_id": destination_id,
                "amount_minor": amount, "currency_code": self.currency_code,
                "gregorian_date": gregorian_date, "jalali_date": jalali_date,
                "reference_no": to_standard_digits(self.cashbank_reference_var.get()).strip(),
                "description": description, "idempotency_key": self._cashbank_idempotency_key,
            }, self.actor_user_id)
            self._attach_bank_document(result.get("journal_id"), self.cashbank_attachment_path)
            self.cashbank_attachment_path = ""
            self.cashbank_attachment_var.set("بدون پیوست")
            messagebox.showinfo("ثبت عملیات بانک", "عملیات با شماره {} ثبت شد.".format(result.get("movement_no")), parent=self.frame)
            self.clear_cashbank_form()
            if self.on_success:
                self.on_success(result)
        except Exception as exc:
            messagebox.showerror("ثبت عملیات بانک", str(exc), parent=self.frame)
        finally:
            try:
                self.cashbank_save_button.configure(state="normal")
            except tk.TclError:
                pass

    def clear_cashbank_form(self):
        self.cashbank_amount_var.set("")
        self.cashbank_reference_var.set("")
        self.cashbank_description_var.set("")
        self.cashbank_attachment_path = ""
        self.cashbank_attachment_var.set("بدون پیوست")
        self._cashbank_idempotency_key = str(uuid.uuid4())

    def _format_multi_reconciliation_amount(self, _event=None):
        """Format the amount while typing and keep the caret near its digit."""
        variable = getattr(self, "recon_multi_amount_var", None)
        entry = getattr(self, "recon_multi_amount_entry", None)
        if variable is None:
            return
        raw = str(variable.get() or "")
        if not raw:
            return
        try:
            cursor = entry.index(tk.INSERT) if entry is not None else len(raw)
        except (tk.TclError, AttributeError):
            cursor = len(raw)
        digits_before = sum(1 for char in to_standard_digits(raw[:cursor]) if char.isdigit())
        digits = "".join(char for char in to_standard_digits(raw) if char.isdigit())
        if not digits:
            return
        try:
            formatted = format_decimal_persian(int(digits))
        except (ValueError, TypeError):
            # Keep partial/invalid editing input intact; validation occurs on run.
            return
        if formatted == raw:
            return
        variable.set(formatted)
        if entry is not None:
            new_cursor = 0
            seen = 0
            for index, char in enumerate(formatted):
                if char.isdigit():
                    seen += 1
                if seen >= digits_before and digits_before > 0:
                    new_cursor = index + 1
                    break
            if digits_before <= 0:
                new_cursor = 0
            elif seen < digits_before:
                new_cursor = len(formatted)
            try:
                entry.icursor(new_cursor)
            except tk.TclError:
                pass

    def _fit_reconciliation_tree_columns(self, tree, _event=None):
        """Fit all reconciliation columns into the current width without x-scroll."""
        if tree is None:
            return
        try:
            tree.update_idletasks()
            available = max(420, int(tree.winfo_width()) - 22)
            columns = tuple(tree.cget("columns") or ())
            weights = {"date": 0.11, "status": 0.15, "amount": 0.13,
                       "direction": 0.11, "reference": 0.20, "description": 0.30}
            minimums = {"date": 46, "status": 66, "amount": 66,
                        "direction": 46, "reference": 88, "description": 100}
            widths = {}
            for column in columns:
                widths[column] = max(minimums.get(column, 60),
                                     int(available * weights.get(column, 1.0 / max(1, len(columns)))))
            total = sum(widths.values())
            if total > available:
                extra = total - available
                shrinkable = [column for column in reversed(columns)
                              if widths[column] > minimums.get(column, 60)]
                for column in shrinkable:
                    room = widths[column] - minimums.get(column, 60)
                    shrink = min(room, extra)
                    widths[column] -= shrink
                    extra -= shrink
                    if extra <= 0:
                        break
            elif columns:
                widths[columns[-1]] += available - total
            for column in columns:
                tree.column(column, width=widths[column], minwidth=minimums.get(column, 60),
                            stretch=True, anchor="e")
        except (tk.TclError, TypeError, ValueError):
            return

    def _bind_reconciliation_tree_fit(self, tree):
        try:
            tree.bind("<Configure>", lambda event, target=tree:
                      self._fit_reconciliation_tree_columns(target, event), add="+")
            tree.after_idle(lambda target=tree: self._fit_reconciliation_tree_columns(target))
        except tk.TclError:
            pass

    def _build_reconciliation_page_scroll(self):
        """Place the reconciliation tab content in a page-level vertical scroller.

        Each Treeview keeps its own scrollbar; the outer scrollbar moves the full
        tab so the input controls, action row, and enlarged result list remain
        reachable on shorter displays.
        """
        self.reconciliation_page_canvas = tk.Canvas(
            self.reconciliation_tab, bg=self.colors["background"],
            highlightthickness=0, borderwidth=0,
        )
        self.reconciliation_page_scrollbar = ttk.Scrollbar(
            self.reconciliation_tab, orient="vertical",
            command=self.reconciliation_page_canvas.yview,
        )
        self.reconciliation_page_canvas.configure(
            yscrollcommand=self.reconciliation_page_scrollbar.set,
        )
        # In a Persian workspace, keep the page scrollbar on the right edge.
        self.reconciliation_page_scrollbar.pack(side="right", fill="y")
        self.reconciliation_page_canvas.pack(side="left", fill="both", expand=True)
        self.reconciliation_content = tk.Frame(
            self.reconciliation_page_canvas, bg=self.colors["background"],
        )
        self._reconciliation_page_window = self.reconciliation_page_canvas.create_window(
            (0, 0), window=self.reconciliation_content, anchor="nw",
        )
        self.reconciliation_content.bind(
            "<Configure>", self._refresh_reconciliation_page_scrollregion, add="+",
        )
        self.reconciliation_page_canvas.bind(
            "<Configure>", self._resize_reconciliation_page_content, add="+",
        )

    def _refresh_reconciliation_page_scrollregion(self, _event=None):
        canvas = getattr(self, "reconciliation_page_canvas", None)
        if canvas is None:
            return
        try:
            if canvas.winfo_exists():
                bounds = canvas.bbox("all")
                if bounds:
                    canvas.configure(scrollregion=bounds)
        except tk.TclError:
            pass

    def _resize_reconciliation_page_content(self, event=None):
        canvas = getattr(self, "reconciliation_page_canvas", None)
        window_id = getattr(self, "_reconciliation_page_window", None)
        if canvas is None or window_id is None:
            return
        try:
            width = max(1, int(getattr(event, "width", 1) or 1))
            canvas.itemconfigure(window_id, width=width)
            self._refresh_reconciliation_page_scrollregion()
        except (tk.TclError, TypeError, ValueError):
            pass

    def _scroll_reconciliation_page(self, event=None):
        """Scroll the page on wheel events without stealing Treeview scrolling."""
        canvas = getattr(self, "reconciliation_page_canvas", None)
        if canvas is None or event is None:
            return None
        try:
            number = getattr(event, "num", None)
            if number == 4:
                units = -1
            elif number == 5:
                units = 1
            else:
                delta = int(getattr(event, "delta", 0) or 0)
                units = -int(delta / 120) if abs(delta) >= 120 else (-1 if delta > 0 else (1 if delta < 0 else 0))
            if units:
                canvas.yview_scroll(units, "units")
                return "break"
        except (tk.TclError, TypeError, ValueError):
            pass
        return None

    def _bind_reconciliation_page_mousewheel(self, widget=None):
        """Bind page scrolling to content controls but leave table wheel intact."""
        widget = widget or getattr(self, "reconciliation_content", None)
        if widget is None:
            return
        try:
            if isinstance(widget, (ttk.Treeview, ttk.Scrollbar)):
                return
            widget.bind("<MouseWheel>", self._scroll_reconciliation_page, add="+")
            widget.bind("<Button-4>", self._scroll_reconciliation_page, add="+")
            widget.bind("<Button-5>", self._scroll_reconciliation_page, add="+")
            children = tuple(widget.winfo_children())
        except tk.TclError:
            return
        for child in children:
            self._bind_reconciliation_page_mousewheel(child)

    def _build_reconciliation_tab(self):
        self._build_reconciliation_page_scroll()
        from rasme_kasebi_persian.ui.kodkhoda_layout import configure_kodkhoda_treeview
        hint = tk.Label(
            self.reconciliation_content,
            text="یک حساب را برای تطبیق کامل انتخاب کنید؛ یا چند حساب را برای جست‌وجوی هم‌زمان یک مبلغ بررسی کنید.",
            font=(self.font_family, 8), bg=self.colors["background"],
            fg=self.colors["muted"], anchor="e", justify="right", wraplength=1100,
        )
        hint.pack(fill="x", padx=10, pady=(5, 4))

        mode_row = tk.Frame(self.reconciliation_content, bg=self.colors["background"])
        mode_row.pack(fill="x", padx=10, pady=(0, 3))
        build_rtl_field_caption(mode_row, "حالت بررسی", self.font_family, 8,
                                self.colors["background"], self.colors["text"], bold=True).pack(
            side="right", padx=(4, 8))
        self.recon_mode_var = tk.StringVar(value="single")
        ttk.Radiobutton(mode_row, text="تطبیق کامل یک حساب", value="single",
                        variable=self.recon_mode_var, command=self._on_reconciliation_mode_changed).pack(side="right", padx=5)
        ttk.Radiobutton(mode_row, text="جست‌وجوی چند حساب", value="multi",
                        variable=self.recon_mode_var, command=self._on_reconciliation_mode_changed).pack(side="right", padx=5)

        section = build_kodkhoda_section(self.reconciliation_content, "مشخصات حساب و صورت‌حساب",
                                         self.font_family, self.theme_name, padx=8, pady=4)
        self.recon_single_section = section
        body = section.content
        body.grid_columnconfigure(0, weight=1)
        self.recon_account_var = tk.StringVar(value="")
        self.recon_account_labels = dict(self.account_labels)
        self.recon_account_combo = ttk.Combobox(
            body, textvariable=self.recon_account_var,
            values=tuple(self.recon_account_labels.keys()), state="readonly",
            justify="right", font=(self.font_family, 9),
        )
        self.recon_account_combo.grid(row=0, column=1, sticky="ew", padx=4, pady=5, ipady=3)
        configure_rtl_combobox(self.recon_account_combo, self.font_family, 9, self.theme_name, self.colors)
        build_rtl_field_caption(body, "حساب بانکی", self.font_family, 9,
                                self.colors["surface"], self.colors["text"], bold=True).grid(
            row=0, column=2, sticky="e", padx=4, pady=5)
        self.recon_file_path = ""
        self.recon_file_var = tk.StringVar(value="فایلی انتخاب نشده است")
        build_kodkhoda_button(body, "انتخاب فایل گردش بانک", self._choose_reconciliation_file,
                              self.font_family, self.theme_name).grid(row=1, column=2, sticky="e", padx=4, pady=5)
        tk.Label(body, textvariable=self.recon_file_var, font=(self.font_family, 8),
                 bg=self.colors["surface"], fg=self.colors["muted"], anchor="e").grid(
            row=1, column=0, columnspan=2, sticky="ew", padx=4, pady=5)

        # Optional user-selected Jalali date range; blank values preserve the
        # statement's own date scope. Dates affect matching only, not stored data.
        self.recon_start_date_var = tk.StringVar(value="")
        self.recon_end_date_var = tk.StringVar(value="")
        date_row = tk.Frame(body, bg=self.colors["surface"])
        date_row.grid(row=2, column=0, columnspan=3, sticky="e", padx=4, pady=(0, 5))
        for side, label, variable in (("right", "از تاریخ شمسی", self.recon_start_date_var),
                                      ("left", "تا تاریخ شمسی", self.recon_end_date_var)):
            holder = tk.Frame(date_row, bg=self.colors["surface"])
            holder.pack(side=side, padx=3)
            build_rtl_field_caption(holder, label, self.font_family, 8,
                                    self.colors["surface"], self.colors["text"], bold=True).pack(side="right", padx=3)
            entry = ttk.Entry(holder, textvariable=variable, justify="right", width=9,
                              font=(self.font_family, 9))
            entry.pack(side="right", padx=3, ipady=1)
            build_kodkhoda_button(
                holder, "انتخاب", lambda v=variable: JalaliCalendarPopup(
                    self.frame, v.get(), on_select=v.set,
                    font_family=self.font_family, theme_name=self.theme_name),
                self.font_family, self.theme_name).pack(side="left", padx=1)

        multi_section = build_kodkhoda_section(
            self.reconciliation_content, "جست‌وجوی مبلغ در چند حساب بانکی",
            self.font_family, self.theme_name, padx=8, pady=4,
        )
        self.recon_multi_section = multi_section
        multi = multi_section.content
        multi.grid_columnconfigure(0, weight=1)
        self.recon_multi_account_var = tk.StringVar(value="")
        self.recon_multi_account_combo = ttk.Combobox(
            multi, textvariable=self.recon_multi_account_var,
            values=tuple(self.recon_account_labels.keys()), state="readonly",
            justify="right", font=(self.font_family, 9),
        )
        self.recon_multi_account_combo.grid(row=0, column=1, sticky="ew", padx=4, pady=4, ipady=2)
        configure_rtl_combobox(self.recon_multi_account_combo, self.font_family, 9, self.theme_name, self.colors)
        build_rtl_field_caption(multi, "حساب فایل بعدی", self.font_family, 9,
                                self.colors["surface"], self.colors["text"], bold=True).grid(
            row=0, column=2, sticky="e", padx=4, pady=4)
        build_kodkhoda_button(multi, "افزودن فایل(ها)", self._add_multi_reconciliation_files,
                              self.font_family, self.theme_name).grid(row=0, column=3, sticky="e", padx=4, pady=4)
        build_kodkhoda_button(multi, "حذف انتخاب‌شده", self._remove_multi_reconciliation_files,
                              self.font_family, self.theme_name).grid(row=0, column=4, sticky="e", padx=4, pady=4)

        self.recon_multi_file_host = tk.Frame(multi, bg=self.colors["surface"])
        self.recon_multi_file_host.grid(row=1, column=0, columnspan=5, sticky="nsew", padx=4, pady=4)
        self.recon_multi_file_host.grid_rowconfigure(0, weight=1)
        self.recon_multi_file_host.grid_columnconfigure(0, weight=1)
        self.recon_multi_file_tree = ttk.Treeview(
            self.recon_multi_file_host, columns=("account", "file"),
            displaycolumns=("file", "account"), show="headings", height=11,
            selectmode="extended",
        )
        configure_kodkhoda_tree_rows(self.recon_multi_file_tree, self.theme_name)
        self.recon_multi_file_tree.heading("account", text="حساب بانکی", anchor="e")
        self.recon_multi_file_tree.heading("file", text="فایل صورت‌حساب", anchor="e")
        self.recon_multi_file_tree.column("account", width=300, minwidth=170, anchor="e")
        self.recon_multi_file_tree.column("file", width=420, minwidth=220, anchor="e", stretch=True)
        self.recon_multi_file_scrollbar = ttk.Scrollbar(
            self.recon_multi_file_host, orient="vertical", command=self.recon_multi_file_tree.yview,
        )
        self.recon_multi_file_tree.configure(yscrollcommand=self.recon_multi_file_scrollbar.set)
        self.recon_multi_file_tree.grid(row=0, column=0, sticky="nsew")
        self.recon_multi_file_scrollbar.grid(row=0, column=1, sticky="ns")
        multi.grid_rowconfigure(1, weight=1, minsize=280)

        amount_row = tk.Frame(multi, bg=self.colors["surface"])
        amount_row.grid(row=2, column=0, columnspan=5, sticky="ew", padx=4, pady=(3, 5))
        self.recon_multi_amount_var = tk.StringVar(value="")
        self.recon_multi_amount_entry = ttk.Entry(
            amount_row, textvariable=self.recon_multi_amount_var,
            justify="right", font=(self.font_family, 9), width=20,
        )
        self.recon_multi_amount_entry.pack(side="right", padx=4, pady=3)
        build_rtl_field_caption(
            amount_row, "مبلغ مورد جست‌وجو ({})".format(self.currency_title),
            self.font_family, 8, self.colors["surface"], self.colors["text"], bold=True,
        ).pack(side="right", padx=4)
        self.recon_multi_amount_entry.bind("<KeyRelease>", self._format_multi_reconciliation_amount)
        self.recon_multi_amount_entry.bind("<FocusOut>", self._format_multi_reconciliation_amount)
        self.recon_multi_amount_entry.bind("<Return>", self._format_multi_reconciliation_amount)

        from rasme_kasebi_persian.core.bank_reconciliation_intelligence import BANK_OPERATION_TITLES
        self.recon_multi_operation_map = {
            "همه عملیات": {"kind": "all"},
            "همه واریزها": {"kind": "direction", "direction": "inflow"},
            "همه برداشت‌ها": {"kind": "direction", "direction": "outflow"},
        }
        for code, title in sorted(BANK_OPERATION_TITLES.items(), key=lambda item: item[1]):
            if code == "unknown":
                continue
            if title not in self.recon_multi_operation_map:
                self.recon_multi_operation_map[title] = {"kind": "code", "code": code}
        self.recon_multi_operation_var = tk.StringVar(value="همه عملیات")
        self.recon_multi_operation_combo = ttk.Combobox(
            amount_row, textvariable=self.recon_multi_operation_var,
            values=tuple(self.recon_multi_operation_map.keys()), state="readonly",
            justify="right", font=(self.font_family, 9), width=25,
        )
        self.recon_multi_operation_combo.pack(side="right", padx=4, pady=3)
        configure_rtl_combobox(self.recon_multi_operation_combo, self.font_family, 9,
                               self.theme_name, self.colors)
        build_rtl_field_caption(amount_row, "نوع عملیات", self.font_family, 8,
                                self.colors["surface"], self.colors["text"], bold=True).pack(
            side="right", padx=4)
        self.recon_multi_tolerance_map = {
            "بدون اختلاف": 0.0, "۱٪": 1.0, "۲٪": 2.0, "۵٪": 5.0, "۱۰٪": 10.0,
        }
        self.recon_multi_tolerance_var = tk.StringVar(value="۵٪")
        self.recon_multi_tolerance_combo = ttk.Combobox(
            amount_row, textvariable=self.recon_multi_tolerance_var,
            values=tuple(self.recon_multi_tolerance_map.keys()), state="readonly",
            justify="right", font=(self.font_family, 9), width=9,
        )
        self.recon_multi_tolerance_combo.pack(side="right", padx=4, pady=3)
        configure_rtl_combobox(self.recon_multi_tolerance_combo, self.font_family, 9,
                               self.theme_name, self.colors)
        build_rtl_field_caption(amount_row, "حد اختلاف", self.font_family, 8,
                                self.colors["surface"], self.colors["text"], bold=True).pack(
            side="right", padx=4)

        # Optional Jalali date range for multi-account amount matching.
        self.recon_multi_start_date_var = tk.StringVar(value="")
        self.recon_multi_end_date_var = tk.StringVar(value="")
        multi_date_row = tk.Frame(multi, bg=self.colors["surface"])
        multi_date_row.grid(row=3, column=0, columnspan=5, sticky="e", padx=4, pady=(0, 4))
        for side, label, variable in (("right", "از تاریخ شمسی", self.recon_multi_start_date_var),
                                      ("left", "تا تاریخ شمسی", self.recon_multi_end_date_var)):
            holder = tk.Frame(multi_date_row, bg=self.colors["surface"])
            holder.pack(side=side, padx=3)
            build_rtl_field_caption(holder, label, self.font_family, 8,
                                    self.colors["surface"], self.colors["text"], bold=True).pack(side="right", padx=2)
            entry = ttk.Entry(holder, textvariable=variable, justify="right", width=9,
                              font=(self.font_family, 9))
            entry.pack(side="right", padx=2, ipady=1)
            build_kodkhoda_button(
                holder, "انتخاب", lambda v=variable: JalaliCalendarPopup(
                    self.frame, v.get(), on_select=v.set,
                    font_family=self.font_family, theme_name=self.theme_name),
                self.font_family, self.theme_name).pack(side="left", padx=1)
        self.recon_multi_account_combo.bind("<<ComboboxSelected>>", lambda _event: None)
        multi_section.pack_forget()

        actions = tk.Frame(self.reconciliation_content, bg=self.colors["background"])
        self.reconciliation_action_row = actions
        actions.pack(fill="x", padx=10, pady=5)
        self.recon_results = []
        self.recon_summary_var = tk.StringVar(value="یک حساب را برای بررسی مغایرت/تطبیق انتخاب کنید.")
        tk.Label(self.reconciliation_content, textvariable=self.recon_summary_var,
                 font=(self.font_family, 8), bg=self.colors["background"],
                 fg=self.colors["muted"], anchor="e", justify="right").pack(
            fill="x", padx=10, pady=(2, 0))
        self.recon_run_button = self._pack_action_button(
            actions, "بررسی مغایرت/تطبیق", self.run_bank_reconciliation, primary=True)
        self.recon_last_result_button = self._pack_action_button(
            actions, "مشاهده آخرین بررسی", self.show_latest_reconciliation_results)
        self.recon_confirm_button = self._pack_action_button(
            actions, "تأیید پیشنهاد", self.confirm_reconciliation_suggestion, primary=True)
        self.recon_manual_button = self._pack_action_button(actions, "تطبیق دستی", self.manual_match_reconciliation_rows)
        self.recon_rules_button = self._pack_action_button(actions, "مدیریت الگوها", self.manage_bank_matching_rules)
        self.recon_close_button = self._pack_action_button(actions, "بستن", self.close)
        export_before = set(actions.winfo_children())
        self._build_tab_output_toolbar(actions, "reconciliation")
        self.recon_export_buttons = [child for child in actions.winfo_children() if child not in export_before]
        self.recon_single_action_buttons = [
            self.recon_last_result_button, self.recon_confirm_button,
            self.recon_manual_button, self.recon_rules_button,
        ] + self.recon_export_buttons

        table_section = build_kodkhoda_section(self.reconciliation_content, "نتیجهٔ مغایرت/تطبیق",
                                               self.font_family, self.theme_name, padx=8, pady=3)
        host = table_section.content
        columns = ("date", "status", "amount", "direction", "reference", "description")
        style, _ = configure_kodkhoda_treeview(self.window, self.font_family, self.theme_name,
                                               style_prefix="BankReconciliation")
        self.recon_tree = ttk.Treeview(
            host, columns=columns, displaycolumns=tuple(reversed(columns)),
            show="headings", style=style, height=24, selectmode="extended",
        )
        configure_kodkhoda_tree_rows(self.recon_tree, self.theme_name)
        headings = {"date": "تاریخ", "status": "نتیجه", "amount": "مبلغ", "direction": "جهت گردش",
                    "reference": "شماره پیگیری / سند", "description": "خلاصه"}
        widths = {"status": 120, "date": 100, "amount": 130, "direction": 90,
                  "reference": 140, "description": 230}
        for col in columns:
            self.recon_tree.heading(col, text=headings[col], anchor="e")
            self.recon_tree.column(col, width=widths[col], minwidth=70, anchor="e", stretch=col == "description")
        ybar = ttk.Scrollbar(host, orient="vertical", command=self.recon_tree.yview)
        self.recon_tree.configure(yscrollcommand=ybar.set)
        self.recon_tree.grid(row=0, column=0, sticky="nsew")
        self._recon_main_tree = self.recon_tree
        ybar.grid(row=0, column=1, sticky="ns")
        self._bind_reconciliation_tree_fit(self.recon_tree)
        host.grid_rowconfigure(0, weight=1)
        host.grid_columnconfigure(0, weight=1)
        self.recon_tree.tag_configure("matched", foreground="#16805D")
        self.recon_tree.tag_configure("matched_manual", foreground="#16805D")
        self.recon_tree.tag_configure("reversal_link_confirmed", foreground="#16805D")
        self.recon_tree.tag_configure("suggested", foreground="#1769AA")
        self.recon_tree.tag_configure("group_suggested", foreground="#1769AA")
        self.recon_tree.tag_configure("reversal_suggested", foreground="#986300")
        self.recon_tree.tag_configure("bank_only", foreground="#B42318")
        self.recon_tree.tag_configure("duplicate_review", foreground="#B42318")
        self.recon_tree.tag_configure("ledger_only", foreground="#986300")
        self.recon_tree.tag_configure("review", foreground="#986300")
        self._on_reconciliation_mode_changed()
        self._bind_reconciliation_page_mousewheel()
        self._refresh_reconciliation_page_scrollregion()

    def _on_reconciliation_mode_changed(self):
        mode = str(self.recon_mode_var.get() or "single")
        if mode == "multi":
            if self.recon_single_section.winfo_manager():
                self.recon_single_section.pack_forget()
            if not self.recon_multi_section.winfo_manager():
                self.recon_multi_section.pack(fill="x", padx=8, pady=4, before=self.reconciliation_action_row)
            for button in getattr(self, "recon_single_action_buttons", ()):
                button.pack_forget()
            self.recon_summary_var.set("حساب و فایل‌ها را اضافه کنید؛ سپس مبلغ و نوع عملیات را انتخاب کنید.")
        else:
            if self.recon_multi_section.winfo_manager():
                self.recon_multi_section.pack_forget()
            if not self.recon_single_section.winfo_manager():
                self.recon_single_section.pack(fill="x", padx=8, pady=4, before=self.reconciliation_action_row)
            for button in getattr(self, "recon_single_action_buttons", ()):
                button.pack(side="right", padx=1, pady=2)
            self.recon_summary_var.set("تطبیق کامل یک حساب بانکی؛ نتیجه و پیشنهادها در پیش‌نمایش نمایش داده می‌شوند.")

    def _add_multi_reconciliation_files(self):
        account_label = self.recon_multi_account_var.get()
        account_id = self.recon_account_labels.get(account_label, "")
        if not account_id:
            messagebox.showwarning("جست‌وجوی چندحسابی", "ابتدا حساب بانکی این فایل‌ها را انتخاب کنید.", parent=self.frame)
            return
        paths = filedialog.askopenfilenames(
            parent=self.frame, title="انتخاب صورت‌حساب برای حساب انتخاب‌شده",
            filetypes=(("صورت‌حساب بانکی", "*.xlsx *.xls *.csv *.pdf"),
                       ("اکسل", "*.xlsx *.xls"), ("فایل متنی", "*.csv"), ("PDF متنی", "*.pdf")),
        )
        if not paths:
            return
        existing = {(os.path.normcase(os.path.abspath(item.get("path") or "")), str(item.get("account_id") or ""))
                    for item in self.recon_multi_sources}
        added = 0
        for path in paths:
            key = (os.path.normcase(os.path.abspath(path)), account_id)
            if key in existing:
                continue
            source = {"path": str(path), "account_id": account_id,
                      "account_title": account_label}
            self.recon_multi_sources.append(source)
            iid = str(len(self.recon_multi_sources) - 1)
            self.recon_multi_file_tree.insert("", "end", iid=iid,
                                              values=(account_label, os.path.basename(path)))
            existing.add(key)
            added += 1
        self.recon_summary_var.set("{} فایل برای {} حساب/حساب‌ها انتخاب شده است.".format(
            format_decimal_persian(len(self.recon_multi_sources)),
            format_decimal_persian(len(set(item.get("account_id") for item in self.recon_multi_sources)))))

    def _remove_multi_reconciliation_files(self):
        selected = self.recon_multi_file_tree.selection()
        if not selected:
            return
        remove_indices = sorted((int(iid) for iid in selected), reverse=True)
        for index in remove_indices:
            if 0 <= index < len(self.recon_multi_sources):
                self.recon_multi_sources[index] = None
            try:
                self.recon_multi_file_tree.delete(str(index))
            except tk.TclError:
                pass
        self.recon_multi_sources = [item for item in self.recon_multi_sources if item]
        self.recon_multi_file_tree.delete(*self.recon_multi_file_tree.get_children())
        for index, item in enumerate(self.recon_multi_sources):
            self.recon_multi_file_tree.insert("", "end", iid=str(index),
                                              values=(item.get("account_title"), os.path.basename(item.get("path") or "")))
        self.recon_summary_var.set("{} فایل برای بررسی باقی مانده است.".format(
            format_decimal_persian(len(self.recon_multi_sources))))

    def _choose_reconciliation_file(self):
        paths = filedialog.askopenfilenames(
            parent=self.frame, title="انتخاب یک یا چند صورت‌حساب بانکی",
            filetypes=(("صورت‌حساب بانکی", "*.xlsx *.xls *.csv *.pdf"),
                       ("اکسل", "*.xlsx *.xls"), ("فایل متنی", "*.csv"),
                       ("PDF متنی", "*.pdf")),
        )
        if paths:
            self.recon_file_paths = [str(path) for path in paths]
            self.recon_file_path = self.recon_file_paths[0]
            self.recon_statement_metadata = {}
            self.recon_results = []
            if hasattr(self, "recon_tree"):
                self.recon_tree.delete(*self.recon_tree.get_children())
            if hasattr(self, "recon_preview_window") and self.recon_preview_window is not None:
                try:
                    self.recon_preview_window.destroy()
                except tk.TclError:
                    pass
                self.recon_preview_window = None
                self.recon_preview_tree = None
                self.recon_preview_detail = None
                if self._recon_main_tree is not None:
                    self.recon_tree = self._recon_main_tree
            first_name = os.path.basename(self.recon_file_paths[0])
            suffix = " و {} فایل دیگر".format(format_decimal_persian(len(self.recon_file_paths) - 1)) if len(self.recon_file_paths) > 1 else ""
            self.recon_file_var.set(first_name + suffix)
            self.recon_summary_var.set("{} صورت‌حساب انتخاب شد؛ برای بررسی مغایرت/تطبیق اقدام کنید.".format(
                format_decimal_persian(len(self.recon_file_paths))))

    def _show_single_reconciliation_wait(self):
        """Show a compact wait window before synchronous single-account analysis."""
        self._close_single_reconciliation_wait()
        dialog = tk.Toplevel(self.window)
        self._single_wait_window = dialog
        dialog.title("بررسی مغایرت/تطبیق حساب بانکی")
        dialog.transient(self.window)
        dialog.resizable(False, False)
        dialog.configure(bg=self.colors["surface"])
        tk.Label(
            dialog, text="چند لحظه صبر کنید",
            font=(self.font_family, 11, "bold"), bg=self.colors["surface"],
            fg=self.colors["text"], anchor="center",
        ).pack(fill="x", padx=24, pady=(15, 5))
        tk.Label(
            dialog, text="در حال بررسی مغایرت/تطبیق صورت‌حساب بانکی...",
            font=(self.font_family, 9), bg=self.colors["surface"],
            fg=self.colors["muted"], anchor="center",
        ).pack(fill="x", padx=24, pady=(0, 10))
        progress = ttk.Progressbar(dialog, mode="indeterminate", length=260)
        progress.pack(padx=24, pady=(0, 16))
        progress.start(10)
        self._single_wait_progress = progress
        dialog.protocol("WM_DELETE_WINDOW", lambda: None)
        try:
            center_toplevel(dialog, self.window)
            dialog.lift()
            # Process one paint cycle so the user sees the wait message before
            # the single-account analysis starts. No grab is used because the
            # import flow may ask the user to confirm an unspecified currency.
            dialog.update()
        except tk.TclError:
            pass
        return dialog

    def _close_single_reconciliation_wait(self):
        dialog = getattr(self, "_single_wait_window", None)
        self._single_wait_window = None
        progress = getattr(self, "_single_wait_progress", None)
        self._single_wait_progress = None
        if progress is not None:
            try:
                progress.stop()
            except tk.TclError:
                pass
        if dialog is not None:
            try:
                dialog.destroy()
            except tk.TclError:
                pass

    @staticmethod
    def _dedupe_cross_account_candidates(candidates, limit=8):
        """Deduplicate repeated references to ledger lines without collapsing distinct lines.

        Journal number/date/amount are display attributes, not a unique ledger-line
        identity. Prefer the stable detail key captured during cross-account lookup;
        use a richer composite only for older adapters that provide no line key.
        """
        unique = {}
        try:
            candidate_limit = max(0, int(limit))
        except (TypeError, ValueError):
            candidate_limit = 8
        for candidate in candidates or ():
            if not isinstance(candidate, dict):
                continue
            row = candidate.get("ledger")
            if not isinstance(row, dict):
                continue
            financial_account_id = str(row.get("financial_account_id") or "")
            detail_key = str(
                row.get("_cross_account_detail_key")
                or row.get("journal_line_id")
                or row.get("line_id")
                or ""
            ).strip()
            if detail_key:
                identity = (financial_account_id, "detail", detail_key)
            else:
                amount_value = row.get("amount_minor") or 0
                try:
                    amount_identity = int(amount_value)
                except (TypeError, ValueError, OverflowError):
                    amount_identity = str(amount_value)
                identity = (
                    financial_account_id,
                    "fallback",
                    str(row.get("journal_no") or row.get("reference") or ""),
                    str(row.get("date") or ""),
                    amount_identity,
                    str(row.get("direction") or ""),
                    str(row.get("source_module") or ""),
                    str(row.get("source_type") or ""),
                    str(row.get("source_id") or ""),
                    str(row.get("line_no") or ""),
                )
            unique.setdefault(identity, candidate)
        return list(unique.values())[:candidate_limit]

    def run_bank_reconciliation(self):
        if not self._require_bank_reconciliation_module("view"):
            return False
        if getattr(self, "recon_mode_var", None) is not None and self.recon_mode_var.get() == "multi":
            return self._run_multi_account_transaction_search()
        from rasme_kasebi_persian.core.bank_reconciliation import (
            read_bank_statement_with_metadata, validate_statement_account,
            normalize_statement_amount_currency, statement_reconciliation_scope,
            filter_ledger_rows_for_statement_scopes, ensure_complete_account_statement,
        )
        from rasme_kasebi_persian.core.bank_reconciliation_intelligence import (
            reconcile_statement_smart, load_bank_reconciliation_rules,
            find_cross_account_candidates,
        )
        account_id = self.recon_account_labels.get(self.recon_account_var.get(), "")
        if not account_id:
            messagebox.showwarning("مغایرت/تطبیق حساب بانکی", "حساب بانکی را انتخاب کنید.", parent=self.frame)
            return
        if not self.recon_file_path:
            messagebox.showwarning("مغایرت/تطبیق حساب بانکی", "فایل گردش بانک را انتخاب کنید.", parent=self.frame)
            return
        # Clear the previous result before processing a new account/file pair;
        # a rejected statement must never leave stale results visible.
        self.recon_results = []
        self.recon_statement_metadata = {}
        self.recon_user_decisions = {}
        self.recon_active_account_id = str(account_id)
        if hasattr(self, "recon_tree"):
            self.recon_tree.delete(*self.recon_tree.get_children())
        self.recon_summary_var.set("در حال بررسی مغایرت/تطبیق حساب بانکی...")
        self._show_single_reconciliation_wait()
        try:
            selected_account = next((item for item in self.bank_accounts
                                     if str(item.get("id") or "") == account_id), None)
            if selected_account is None:
                raise ValueError("مشخصات حساب بانکی انتخاب‌شده پیدا نشد.")
            file_paths = list(getattr(self, "recon_file_paths", ()) or ())
            if not file_paths:
                file_paths = [self.recon_file_path]
            statement_parts = []
            matched_identifiers = []
            for file_path in file_paths:
                part = read_bank_statement_with_metadata(file_path)
                identifiers = validate_statement_account(part, selected_account)
                for identifier in identifiers:
                    if identifier not in matched_identifiers:
                        matched_identifiers.append(identifier)
                if not part.get("amount_currency_code"):
                    from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
                    file_is_rial = ask_yes_no(
                        "واحد مبلغ فایل بانک",
                        "واحد مبلغ در فایل «{}» مشخص نیست.\nآیا مبالغ این فایل به ریال هستند؟".format(
                            os.path.basename(file_path)),
                        parent=self.recon_preview_window or self.frame,
                    )
                    part["amount_currency_code"] = "IRR" if file_is_rial else "IRT"
                part = normalize_statement_amount_currency(part, self.currency_code)
                for imported_row in part.get("rows") or ():
                    imported_row["source_file"] = os.path.basename(file_path)
                statement_parts.append(part)

            if not statement_parts:
                raise ValueError("هیچ صورت‌حساب معتبری انتخاب نشده است.")
            bank_rows = []
            for part in statement_parts:
                bank_rows.extend(dict(row) for row in part.get("rows") or ())
            all_dates = sorted(str(row.get("date") or "")[:10] for row in bank_rows if row.get("date"))
            statement_data = dict(statement_parts[0])
            statement_data["rows"] = bank_rows
            statement_data["amount_currency_code"] = self.currency_code
            statement_data["statement_period_start"] = min(
                [str(part.get("statement_period_start") or "") for part in statement_parts if part.get("statement_period_start")] or all_dates[:1] or [""])
            statement_data["statement_period_end"] = max(
                [str(part.get("statement_period_end") or "") for part in statement_parts if part.get("statement_period_end")] or all_dates[-1:] or [""])
            statement_data["transaction_direction_filter"] = ""
            statement_scope = statement_reconciliation_scope(statement_data)
            selected_start = _parse_jalali(self.recon_start_date_var.get()) if self.recon_start_date_var.get().strip() else ""
            selected_end = _parse_jalali(self.recon_end_date_var.get()) if self.recon_end_date_var.get().strip() else ""
            if selected_start and selected_end and selected_start > selected_end:
                raise ValueError("تاریخ شروع بازه نباید بعد از تاریخ پایان باشد.")
            if selected_start or selected_end:
                bank_rows = [row for row in bank_rows
                             if (not selected_start or str(row.get("date") or "")[:10] >= selected_start)
                             and (not selected_end or str(row.get("date") or "")[:10] <= selected_end)]
                statement_data["rows"] = bank_rows
                statement_scope = dict(statement_scope)
                statement_scope["start_date"] = selected_start or statement_scope.get("start_date") or ""
                statement_scope["end_date"] = selected_end or statement_scope.get("end_date") or ""
                statement_scope["source"] = "بازه انتخابی کاربر"
            statement_data["imported_row_count"] = len(bank_rows)
            statement_data["imported_inflow_count"] = sum(1 for row in bank_rows if row.get("direction") == "inflow")
            statement_data["imported_outflow_count"] = sum(1 for row in bank_rows if row.get("direction") == "outflow")
            statement_data["imported_inflow_total"] = sum(int(row.get("amount_minor") or 0)
                                                            for row in bank_rows if row.get("direction") == "inflow")
            statement_data["imported_outflow_total"] = sum(int(row.get("amount_minor") or 0)
                                                             for row in bank_rows if row.get("direction") == "outflow")
            statement_data["source_files"] = [os.path.basename(path) for path in file_paths]

            links = list(self.accounting_service.list_financial_account_links())
            link = next((item for item in links
                         if str(item.get("financial_account_id")) == account_id), None)
            if not link:
                raise ValueError("اتصال حساب بانکی به دفترکل پیدا نشد.")
            statement = ensure_complete_account_statement(
                self.accounting_service.get_account_statement(
                    str(link.get("ledger_account_id")), self.currency_code,
                    start_date=statement_scope.get("start_date") or None,
                    end_date=statement_scope.get("end_date") or None,
                    limit=20000)
            )
            ledger_rows = []
            for item in statement.get("rows", ()):
                debit, credit = int(item.get("debit_minor") or 0), int(item.get("credit_minor") or 0)
                if debit == credit or (debit <= 0 and credit <= 0):
                    continue
                ledger_rows.append(self._build_reconciliation_ledger_row(
                    item, ledger_account_id=str(link.get("ledger_account_id") or "")))
            ledger_rows = filter_ledger_rows_for_statement_scopes(statement_parts, ledger_rows)

            # Search the full posted history of other configured bank accounts
            # for the exact amount/direction keys present in the bank statement.
            # Date, reference and narration strengthen evidence but do not hide
            # a same-amount record.  These candidates are review-only.
            bank_account_map = {str(row.get("id") or ""): row for row in self.bank_accounts}
            cross_account_rows = []
            cross_account_raw_rows = {}
            cross_account_context = {}
            movement_keys = sorted({
                (str(row.get("direction") or ""), int(row.get("amount_minor") or 0))
                for row in bank_rows
                if not row.get("amount_unit_conversion_error")
                and str(row.get("direction") or "") in ("inflow", "outflow")
                and int(row.get("amount_minor") or 0) > 0
            })
            for other_link in links:
                other_financial_id = str(other_link.get("financial_account_id") or "")
                if not other_financial_id or other_financial_id == account_id or other_financial_id not in bank_account_map:
                    continue
                other_account = bank_account_map[other_financial_id]
                try:
                    finder = getattr(self.accounting_service,
                                     "find_account_statement_rows_by_movements", None)
                    if callable(finder):
                        other_rows = finder(
                            str(other_link.get("ledger_account_id")), self.currency_code,
                            movement_keys, limit=20000)
                    else:
                        # Compatibility path for accounting-service adapters
                        # that have not yet implemented the indexed lookup.
                        other_statement = self.accounting_service.get_account_statement(
                            str(other_link.get("ledger_account_id")), self.currency_code,
                            limit=20000)
                        movement_set = set(movement_keys)
                        other_rows = [item for item in other_statement.get("rows", ())
                                      if ("inflow" if int(item.get("debit_minor") or 0) >
                                          int(item.get("credit_minor") or 0) else "outflow",
                                          max(int(item.get("debit_minor") or 0),
                                              int(item.get("credit_minor") or 0))) in movement_set]
                except Exception:
                    continue
                for other_item in other_rows:
                    debit = int(other_item.get("debit_minor") or 0)
                    credit = int(other_item.get("credit_minor") or 0)
                    if debit == credit or (debit <= 0 and credit <= 0):
                        continue
                    ledger_account_id = str(other_link.get("ledger_account_id") or "")
                    account_title = self._bank_account_display_label(other_account)
                    line_id = str(other_item.get("journal_line_id") or "")
                    detail_key = line_id or "{}:{}:{}".format(
                        other_financial_id, other_item.get("journal_id") or "",
                        other_item.get("line_no") or "")
                    # Rank using the compact context already returned by SQL.
                    # Expensive source-document enrichment (cash allocations,
                    # cheque history and counterpart details) is deferred until
                    # a row survives the top-candidate ranking.
                    candidate = {
                        "_cross_account_detail_key": detail_key,
                        "date": str(other_item.get("gregorian_date") or ""),
                        "amount_minor": max(debit, credit),
                        "direction": "inflow" if debit > credit else "outflow",
                        "reference": str(other_item.get("cash_transaction_reference_no") or
                                          other_item.get("source_document_no_snapshot") or
                                          other_item.get("journal_no") or ""),
                        "description": str(other_item.get("cash_transaction_description") or
                                            other_item.get("line_description") or
                                            other_item.get("journal_description") or ""),
                        "line_description": str(other_item.get("line_description") or ""),
                        "journal_description": str(other_item.get("journal_description") or ""),
                        "journal_no": str(other_item.get("journal_no") or ""),
                        "source_document_no_snapshot": str(other_item.get("source_document_no_snapshot") or ""),
                        "source_module": str(other_item.get("source_module") or ""),
                        "source_type": str(other_item.get("source_type") or ""),
                        "source_id": str(other_item.get("source_id") or ""),
                        "financial_account_id": other_financial_id,
                        "financial_account_title": account_title,
                        "ledger_account_id": ledger_account_id,
                    }
                    cross_account_raw_rows[detail_key] = dict(other_item)
                    cross_account_context[detail_key] = {
                        "financial_account_id": other_financial_id,
                        "financial_account_title": account_title,
                        "ledger_account_id": ledger_account_id,
                    }
                    cross_account_rows.append(candidate)
            cross_account_index = find_cross_account_candidates(
                bank_rows, cross_account_rows, selected_account_id=account_id)
            # Hydrate only the few best candidates per bank row, rather than
            # querying cash/cheque detail for every same-value historical row.
            enriched_cross_account_rows = {}
            for candidate_list in cross_account_index.values():
                for candidate_item in candidate_list:
                    compact_row = dict(candidate_item.get("ledger") or {})
                    detail_key = str(compact_row.get("_cross_account_detail_key") or "")
                    if not detail_key:
                        continue
                    if detail_key not in enriched_cross_account_rows:
                        raw_row = cross_account_raw_rows.get(detail_key)
                        if raw_row is None:
                            continue
                        context = cross_account_context.get(detail_key) or {}
                        detailed_row = self._build_reconciliation_ledger_row(
                            raw_row, ledger_account_id=context.get("ledger_account_id") or "")
                        detailed_row.update(context)
                        # Preserve the exact ledger-line identity through enrichment.
                        # Display fields such as journal number/date/amount can repeat
                        # for separate lines and are not a safe deduplication key.
                        detailed_row["_cross_account_detail_key"] = detail_key
                        enriched_cross_account_rows[detail_key] = detailed_row
                    candidate_item["ledger"] = dict(enriched_cross_account_rows[detail_key])

            database_path = getattr(getattr(self.accounting_service, "database", None), "path", "")
            learned_rules = load_bank_reconciliation_rules(
                database_path, selected_account.get("bank_name") or "",
                selected_account.get("account_number") or selected_account.get("sheba") or "",
                data_directory=getattr(self, "data_directory", ""),
            )
            converted_totals = {"inflow": 0, "outflow": 0}
            unconvertible_count = 0
            for imported in bank_rows:
                if imported.get("amount_unit_conversion_error"):
                    unconvertible_count += 1
                    continue
                converted_totals[imported.get("direction") or "inflow"] += int(imported.get("amount_minor") or 0)
            self.recon_statement_metadata = {
                "account_title": self._bank_account_display_label(selected_account),
                "bank_name": str(selected_account.get("bank_name") or ""),
                "file_name": "؛ ".join(os.path.basename(path) for path in file_paths),
                "file_names": [os.path.basename(path) for path in file_paths],
                "imported_file_count": len(file_paths),
                "file_scopes": [{
                    "file_name": os.path.basename(file_path),
                    "start_date": scope.get("start_date") or "",
                    "end_date": scope.get("end_date") or "",
                    "direction": scope.get("direction") or "",
                    "warning": scope.get("warning") or "",
                } for file_path, part in zip(file_paths, statement_parts)
                  for scope in (statement_reconciliation_scope(part),)],
                "statement_period_start": statement_data.get("statement_period_start") or "",
                "statement_period_end": statement_data.get("statement_period_end") or "",
                "transaction_filter_text": statement_data.get("transaction_filter_text") or "",
                "transaction_direction_filter": statement_scope.get("direction") or "",
                "amount_currency_code": statement_data.get("amount_currency_code") or "",
                "application_currency_code": self.currency_code,
                "amount_column_map": dict(statement_data.get("amount_column_map") or {}),
                "header_row": int(statement_data.get("header_row") or 0),
                "imported_row_count": int(statement_data.get("imported_row_count") or len(bank_rows)),
                "imported_inflow_count": int(statement_data.get("imported_inflow_count") or 0),
                "imported_outflow_count": int(statement_data.get("imported_outflow_count") or 0),
                "imported_inflow_total": int(statement_data.get("imported_inflow_total") or 0),
                "imported_outflow_total": int(statement_data.get("imported_outflow_total") or 0),
                "converted_inflow_total": converted_totals["inflow"],
                "converted_outflow_total": converted_totals["outflow"],
                "unconvertible_amount_count": unconvertible_count,
                "scope_start_date": statement_scope.get("start_date") or "",
                "scope_end_date": statement_scope.get("end_date") or "",
                "user_selected_start_date": selected_start,
                "user_selected_end_date": selected_end,
                "user_selected_start_date_jalali": self.recon_start_date_var.get().strip(),
                "user_selected_end_date_jalali": self.recon_end_date_var.get().strip(),
                "scope_source": statement_scope.get("source") or "",
                "direction_filter_warning": statement_scope.get("warning") or "",
            }
            results = reconcile_statement_smart(bank_rows, ledger_rows, custom_rules=learned_rules)
            bank_keys = {}
            for bank_index, bank_row in enumerate(bank_rows):
                key = (str(bank_row.get("source_file") or ""), str(bank_row.get("source_row") or ""),
                       str(bank_row.get("date") or ""), int(bank_row.get("amount_minor") or 0),
                       str(bank_row.get("direction") or ""), str(bank_row.get("reference") or ""))
                bank_keys[key] = bank_index
            for result_item in results:
                if result_item.get("status") not in ("bank_only", "review"):
                    continue
                if result_item.get("ledger") or result_item.get("ledger_rows"):
                    continue
                result_bank_rows = list(result_item.get("bank_rows") or ())
                if not result_bank_rows and result_item.get("bank"):
                    result_bank_rows = [result_item.get("bank")]
                other_candidates = []
                for result_bank in result_bank_rows:
                    key = (str(result_bank.get("source_file") or ""), str(result_bank.get("source_row") or ""),
                           str(result_bank.get("date") or ""), int(result_bank.get("amount_minor") or 0),
                           str(result_bank.get("direction") or ""), str(result_bank.get("reference") or ""))
                    bank_index = bank_keys.get(key)
                    other_candidates.extend(cross_account_index.get(bank_index, ()) if bank_index is not None else ())
                unique_candidates = self._dedupe_cross_account_candidates(other_candidates, limit=8)
                if unique_candidates:
                    result_item["cross_account_candidates"] = unique_candidates
                    result_item.setdefault("match_reason", []).append(
                        "تراکنش مشابه در حساب بانکی دیگری ثبت شده؛ احتمال ثبت در حساب اشتباه بررسی شود")
                    if result_item.get("status") == "bank_only":
                        result_item["status"] = "review"
            # Put unresolved discrepancies before successful matches so the
            # operator sees the work requiring attention first. Stable ordering
            # within each group keeps same-session selection predictable.
            discrepancy_statuses = {"bank_only", "ledger_only", "review", "duplicate_review",
                                    "reversal_suggested", "suggested", "group_suggested"}
            results = sorted(enumerate(results), key=lambda pair: (
                0 if str(pair[1].get("status") or "review") in discrepancy_statuses else 1,
                str((pair[1].get("bank") or pair[1].get("ledger") or {}).get("date") or ""),
                pair[0]))
            self.recon_results = [item for _original_index, item in results]
            self._render_reconciliation_results()
            try:
                from rasme_kasebi_persian.ui.audit_helpers import record_ui_audit
                record_ui_audit(
                    self.frame, "مغایرت بانکی", "اجرای تطبیق", "bank_reconciliation", account_id,
                    summary={"file_count": len(file_paths), "matched_rows": len(bank_rows),
                             "start_date": statement_scope.get("start_date") or "",
                             "end_date": statement_scope.get("end_date") or "",
                             "user_selected_start_date": selected_start,
                             "user_selected_end_date": selected_end,
                             "result_count": len(self.recon_results)})
            except Exception:
                pass
            try:
                database_path = self._reconciliation_database_path()
                from rasme_kasebi_persian.core.bank_reconciliation import save_latest_reconciliation_result
                save_latest_reconciliation_result(
                    database_path, account_id,
                    "؛ ".join(os.path.basename(path) for path in file_paths),
                    self.recon_results, self.recon_statement_metadata,
                    user_decisions=self.recon_user_decisions)
                saved_note = " | آخرین نتیجه برای مشاهده مجدد آماده است"
            except Exception:
                saved_note = " | ذخیره خودکار آخرین نتیجه انجام نشد"
            summary_parts = [
                "بررسی کامل شد",
                "فایل‌ها {}".format(format_decimal_persian(len(file_paths))),
                "گردش‌ها {}".format(format_decimal_persian(len(bank_rows))),
                "واریز {}".format(format_decimal_persian(statement_data.get("imported_inflow_count") or 0)),
                "برداشت {}".format(format_decimal_persian(statement_data.get("imported_outflow_count") or 0)),
            ]
            if unconvertible_count:
                summary_parts.append("{} مبلغ نیازمند بررسی واحد است".format(
                    format_decimal_persian(unconvertible_count)))
            if saved_note:
                summary_parts.append(
                    "آخرین نتیجه برای مشاهده مجدد آماده است"
                    if "آماده است" in saved_note else "ذخیره خودکار آخرین نتیجه انجام نشد")
            self.recon_summary_var.set(" | ".join(summary_parts))
            self._close_single_reconciliation_wait()
            self._open_reconciliation_preview()
        except Exception as exc:
            return self._handle_single_reconciliation_failure(exc)

    def _handle_single_reconciliation_failure(self, error):
        """Clear a failed single-account run without trusting a live Tk window."""
        try:
            self._close_single_reconciliation_wait()
        except Exception:
            pass
        self.recon_results = []
        self.recon_statement_metadata = {}
        self.recon_user_decisions = {}
        try:
            tree = getattr(self, "recon_tree", None)
            if tree is not None:
                tree.delete(*tree.get_children())
        except Exception:
            pass
        try:
            self.recon_summary_var.set(
                "تطبیق انجام نشد؛ فایل یا حساب انتخاب‌شده نیازمند بررسی است."
            )
        except Exception:
            pass
        try:
            messagebox.showerror(
                "خطا در تطبیق حساب", str(error), parent=getattr(self, "frame", None)
            )
        except Exception:
            # The dialog may fail when the parent window has already closed.
            pass
        return False

    def _run_multi_account_transaction_search(self):
        if getattr(self, "_disposed", False):
            return False
        if not self._require_bank_reconciliation_module("view"):
            return False
        # Do not allow overlapping searches. A prior search must have drained
        # its queue (or explicitly aborted) before a new request can own the UI.
        active_event = getattr(self, "_multi_search_cancel_event", None)
        if (getattr(self, "_multi_search_queue", None) is not None and
                active_event is not None and not active_event.is_set()):
            messagebox.showwarning(
                "جست‌وجوی چندحسابی",
                "بررسی قبلی هنوز در حال اجراست؛ ابتدا پایان آن را صبر کنید.",
                parent=self.frame,
            )
            return False
        request_cancel_event = None
        try:
            amount = _parse_amount(self.recon_multi_amount_var.get())
        except Exception:
            messagebox.showwarning("جست‌وجوی چندحسابی", "مبلغ معتبر وارد کنید.", parent=self.frame)
            return
        sources = [dict(item) for item in getattr(self, "recon_multi_sources", ()) if item]
        if not sources:
            messagebox.showwarning("جست‌وجوی چندحسابی", "حداقل یک فایل و حساب بانکی اضافه کنید.", parent=self.frame)
            return
        operation = dict(self.recon_multi_operation_map.get(self.recon_multi_operation_var.get()) or {"kind": "all"})
        try:
            selected_start = _parse_jalali(self.recon_multi_start_date_var.get()) if self.recon_multi_start_date_var.get().strip() else ""
            selected_end = _parse_jalali(self.recon_multi_end_date_var.get()) if self.recon_multi_end_date_var.get().strip() else ""
            if selected_start and selected_end and selected_start > selected_end:
                raise ValueError("تاریخ شروع بازه نباید بعد از تاریخ پایان باشد.")
        except Exception as exc:
            messagebox.showwarning("جست‌وجوی چندحسابی", str(exc), parent=self.frame)
            return
        account_lookup = {str(item.get("id") or ""): dict(item) for item in self.bank_accounts}
        for source in sources:
            if str(source.get("account_id") or "") not in account_lookup:
                messagebox.showwarning("جست‌وجوی چندحسابی", "یکی از حساب‌های انتخاب‌شده دیگر فعال یا موجود نیست.", parent=self.frame)
                return
        request_cancel_event = threading.Event()
        self._multi_search_cancel_event = request_cancel_event
        self.recon_multi_results = []
        self.recon_summary_var.set("چند لحظه صبر کنید؛ صورت‌حساب‌ها در حال بررسی هستند...")
        try:
            self.window.update_idletasks()
        except Exception:
            pass
        try:
            self._show_multi_search_wait()
            if self._disposed or request_cancel_event.is_set():
                self._multi_search_queue = None
                return False
            self._multi_search_queue = queue.Queue()
            thread = threading.Thread(
                target=self._multi_search_parse_worker,
                args=(sources, account_lookup, self._multi_search_queue,
                      selected_start, selected_end, request_cancel_event),
                name="RasmeKasebiBankStatementRead", daemon=True,
            )
            thread.start()
        except Exception as exc:
            request_cancel_event.set()
            self._multi_search_queue = None
            if not self._disposed:
                self._close_multi_search_wait()
                self.recon_summary_var.set("جست‌وجوی چندحسابی آغاز نشد.")
                try:
                    messagebox.showerror("جست‌وجوی چندحسابی", str(exc), parent=self.frame)
                except Exception:
                    pass
            return False
        try:
            poll_job = self._schedule_multi_search_poll(100, request_cancel_event)
        except Exception as exc:
            poll_job = None
            poll_error = exc
        else:
            poll_error = None
        if poll_job is None and not self._disposed:
            request_cancel_event.set()
            self._multi_search_queue = None
            self._close_multi_search_wait()
            self.recon_summary_var.set("جست‌وجوی چندحسابی آغاز نشد.")
            try:
                messagebox.showerror(
                    "جست‌وجوی چندحسابی",
                    str(poll_error or "زمان‌بندی بررسی نتیجهٔ جست‌وجو امکان‌پذیر نشد."),
                    parent=self.frame,
                )
            except Exception:
                pass
            return False
        return not self._disposed

    def _show_multi_search_wait(self):
        if self._multi_wait_window is not None:
            try:
                self._multi_wait_window.destroy()
            except tk.TclError:
                pass
        dialog = tk.Toplevel(self.window)
        self._multi_wait_window = dialog
        dialog.title("بررسی صورت‌حساب‌ها")
        dialog.transient(self.window)
        dialog.resizable(False, False)
        dialog.configure(bg=self.colors["surface"])
        tk.Label(dialog, text="چند لحظه صبر کنید",
                 font=(self.font_family, 11, "bold"), bg=self.colors["surface"],
                 fg=self.colors["text"]).pack(fill="x", padx=24, pady=(16, 5))
        tk.Label(dialog, text="در حال بررسی فایل‌ها و جست‌وجوی مبلغ...",
                 font=(self.font_family, 9), bg=self.colors["surface"],
                 fg=self.colors["muted"]).pack(fill="x", padx=24, pady=(0, 10))
        progress = ttk.Progressbar(dialog, mode="indeterminate", length=300)
        progress.pack(padx=24, pady=(0, 18))
        progress.start(10)
        dialog.protocol("WM_DELETE_WINDOW", lambda: None)
        try:
            center_toplevel(dialog, self.window)
            dialog.grab_set()
        except tk.TclError:
            pass
        self._multi_wait_progress = progress

    def _close_multi_search_wait(self):
        dialog = getattr(self, "_multi_wait_window", None)
        self._multi_wait_window = None
        if dialog is not None:
            try:
                if getattr(self, "_multi_wait_progress", None) is not None:
                    self._multi_wait_progress.stop()
                dialog.grab_release()
                dialog.destroy()
            except tk.TclError:
                pass
        self._multi_wait_progress = None

    def _multi_search_parse_worker(self, sources, account_lookup, result_queue,
                                   selected_start="", selected_end="", cancel_event=None):
        # Capture the token before imports or parsing can raise. A later retry
        # replaces the screen attribute, but must not change this request's token.
        if cancel_event is None:
            cancel_event = getattr(self, "_multi_search_cancel_event", None)
        try:
            from rasme_kasebi_persian.core.bank_reconciliation import (
                read_bank_statement_with_metadata, validate_statement_account,
            )
            prepared = []
            for source in sources:
                if cancel_event is not None and cancel_event.is_set():
                    return
                account = account_lookup[str(source.get("account_id") or "")]
                part = read_bank_statement_with_metadata(source["path"])
                if cancel_event is not None and cancel_event.is_set():
                    return
                validate_statement_account(part, account)
                # Cancellation may arrive while validation is running. Stop before
                # annotating rows or publishing a partially prepared statement.
                if cancel_event is not None and cancel_event.is_set():
                    return
                account_title = self._bank_account_display_label(account)
                filtered_rows = []
                for row in part.get("rows") or ():
                    if cancel_event is not None and cancel_event.is_set():
                        return
                    row_date = str(row.get("date") or "")[:10]
                    if cancel_event is not None and cancel_event.is_set():
                        return
                    if selected_start and row_date < selected_start:
                        continue
                    if selected_end and row_date > selected_end:
                        continue
                    row["source_file"] = os.path.basename(source["path"])
                    row["account_id"] = str(account.get("id") or "")
                    row["account_title"] = account_title
                    row["bank_name"] = str(account.get("bank_name") or "")
                    filtered_rows.append(row)
                part["rows"] = filtered_rows
                part["user_selected_start_date"] = selected_start
                part["user_selected_end_date"] = selected_end
                part["source_path"] = source["path"]
                part["source_file"] = os.path.basename(source["path"])
                part["account_id"] = str(account.get("id") or "")
                part["account_title"] = account_title
                part["bank_name"] = str(account.get("bank_name") or "")
                if cancel_event is not None and cancel_event.is_set():
                    return
                prepared.append(part)
            # Close/dispose can race with the final source; never publish after
            # cancellation, even when the last parse completed successfully.
            if cancel_event is not None and cancel_event.is_set():
                return
            result_queue.put(("parsed", prepared))
        except Exception as exc:
            # Suppress late errors using this request's captured token, not the
            # shared screen attribute that may now belong to a newer retry.
            if cancel_event is not None and cancel_event.is_set():
                return
            result_queue.put(("error", str(exc)))

    def _schedule_multi_search_poll(self, delay=100, cancel_event=None):
        """Schedule one poll bound to the exact request that owns it."""
        active_event = getattr(self, "_multi_search_cancel_event", None)
        if cancel_event is None:
            cancel_event = active_event
        if (self._disposed or self._multi_search_queue is None or
                cancel_event is None or cancel_event.is_set() or
                cancel_event is not active_event):
            return None
        if self._multi_search_poll_job is not None:
            try:
                self.window.after_cancel(self._multi_search_poll_job)
            except tk.TclError:
                pass
            self._multi_search_poll_job = None
        try:
            # The closure retains this request's token even if a nested Tk event
            # loop causes the screen to start or assign a different request.
            self._multi_search_poll_job = self.window.after(
                max(25, int(delay)),
                lambda request_event=cancel_event: self._poll_multi_search_worker(request_event),
            )
        except tk.TclError:
            self._multi_search_poll_job = None
        return self._multi_search_poll_job

    def _abort_multi_search_poll(self, reason=None, cancel_event=None):
        """Abort only the request whose poll failed; never cancel a newer request."""
        active_event = getattr(self, "_multi_search_cancel_event", None)
        if cancel_event is None:
            cancel_event = active_event
        if cancel_event is not active_event:
            return False
        if cancel_event is not None:
            cancel_event.set()
        job = getattr(self, "_multi_search_poll_job", None)
        self._multi_search_poll_job = None
        if job is not None:
            try:
                self.window.after_cancel(job)
            except tk.TclError:
                pass
        self._multi_search_queue = None
        if getattr(self, "_disposed", False):
            return False
        try:
            self._close_multi_search_wait()
        except Exception:
            pass
        try:
            self.recon_summary_var.set(
                "جست‌وجوی چندحسابی متوقف شد؛ بررسی نتیجه زمان‌بندی نشد.")
        except Exception:
            pass
        try:
            messagebox.showerror(
                "جست‌وجوی چندحسابی",
                str(reason or "زمان‌بندی بررسی نتیجهٔ جست‌وجو امکان‌پذیر نشد."),
                parent=self.frame,
            )
        except Exception:
            pass
        return False

    def _poll_multi_search_worker(self, request_cancel_event=None):
        # Bind every poll callback to one request. A modal dialog below can run
        # a nested event loop, so re-read of the shared screen token is unsafe.
        if request_cancel_event is None:
            request_cancel_event = getattr(self, "_multi_search_cancel_event", None)
        if self._disposed or request_cancel_event is None:
            return
        if request_cancel_event is not getattr(self, "_multi_search_cancel_event", None):
            return
        if request_cancel_event.is_set():
            self._multi_search_poll_job = None
            return
        self._multi_search_poll_job = None
        result_queue = getattr(self, "_multi_search_queue", None)
        if result_queue is None:
            return
        try:
            kind, payload = result_queue.get_nowait()
        except queue.Empty:
            try:
                poll_job = self._schedule_multi_search_poll(100, request_cancel_event)
            except Exception as exc:
                self._abort_multi_search_poll(exc, request_cancel_event)
                return
            if poll_job is None:
                self._abort_multi_search_poll(cancel_event=request_cancel_event)
            return
        # Another request can only become active through a nested event loop or
        # other re-entrant callback. Do not let this poll consume its queue/state.
        if (self._disposed or request_cancel_event.is_set() or
                request_cancel_event is not getattr(self, "_multi_search_cancel_event", None)):
            return
        if kind == "error":
            self._multi_search_queue = None
            self._close_multi_search_wait()
            self.recon_summary_var.set("بررسی فایل‌ها انجام نشد.")
            messagebox.showerror("جست‌وجوی چندحسابی", payload, parent=self.frame)
            return
        if kind == "parsed":
            prepared = payload
            try:
                from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
                for part in prepared:
                    if not part.get("amount_currency_code"):
                        is_rial = ask_yes_no(
                            "واحد مبلغ فایل بانک",
                            "واحد مبلغ در فایل «{}» مشخص نیست.\nآیا مبالغ این فایل به ریال هستند؟".format(
                                part.get("source_file") or "صورت‌حساب"),
                            parent=self._multi_wait_window or self.frame,
                        )
                        # ask_yes_no runs a nested Tk event loop. Ensure this
                        # callback still owns the screen before touching widgets.
                        if (self._disposed or request_cancel_event.is_set() or
                                request_cancel_event is not getattr(self, "_multi_search_cancel_event", None)):
                            return
                        part["amount_currency_code"] = "IRR" if is_rial else "IRT"
            except Exception as exc:
                if (self._disposed or request_cancel_event.is_set() or
                        request_cancel_event is not getattr(self, "_multi_search_cancel_event", None)):
                    return
                self._multi_search_queue = None
                self._close_multi_search_wait()
                messagebox.showerror("جست‌وجوی چندحسابی", str(exc), parent=self.frame)
                return
            if (self._disposed or request_cancel_event.is_set() or
                    request_cancel_event is not getattr(self, "_multi_search_cancel_event", None)):
                return
            try:
                amount = _parse_amount(self.recon_multi_amount_var.get())
                operation_filter = dict(self.recon_multi_operation_map.get(
                    self.recon_multi_operation_var.get()) or {"kind": "all"})
                tolerance_percent = self.recon_multi_tolerance_map.get(
                    self.recon_multi_tolerance_var.get(), 5.0)
            except Exception as exc:
                if (self._disposed or request_cancel_event.is_set() or
                        request_cancel_event is not getattr(self, "_multi_search_cancel_event", None)):
                    return
                self._multi_search_queue = None
                self._close_multi_search_wait()
                self.recon_summary_var.set("جست‌وجوی چندحسابی آغاز نشد.")
                messagebox.showerror("جست‌وجوی چندحسابی", str(exc), parent=self.frame)
                return
            if (self._disposed or request_cancel_event.is_set() or
                    request_cancel_event is not getattr(self, "_multi_search_cancel_event", None)):
                return
            self._multi_search_queue = queue.Queue()
            try:
                thread = threading.Thread(
                    target=self._multi_search_compute_worker,
                    args=(prepared, amount, operation_filter, self._multi_search_queue,
                          tolerance_percent, request_cancel_event),
                    name="RasmeKasebiBankAmountSearch", daemon=True,
                )
                thread.start()
            except Exception as exc:
                request_cancel_event.set()
                self._multi_search_queue = None
                if self._disposed:
                    return
                self._close_multi_search_wait()
                self.recon_summary_var.set("جست‌وجوی چندحسابی آغاز نشد.")
                messagebox.showerror("جست‌وجوی چندحسابی", str(exc), parent=self.frame)
                return
            try:
                poll_job = self._schedule_multi_search_poll(100, request_cancel_event)
            except Exception as exc:
                self._abort_multi_search_poll(exc, request_cancel_event)
                return
            if poll_job is None:
                self._abort_multi_search_poll(cancel_event=request_cancel_event)
            return
        if kind == "results":
            self._multi_search_queue = None
            self._close_multi_search_wait()
            self.recon_multi_results = list(payload or ())
            exact_count = sum(1 for item in self.recon_multi_results
                             if item.get("amount_match_kind") == "exact")
            near_count = sum(1 for item in self.recon_multi_results
                            if item.get("amount_match_kind") == "near")
            self.recon_summary_var.set("دقیق {} | مشابه {}".format(
                format_decimal_persian(exact_count), format_decimal_persian(near_count)))
            self._open_multi_account_search_preview()
            return
        # Unexpected worker payloads are contained as an error instead of
        # leaving a modal waiting window with no remaining poll.
        self._multi_search_queue = None
        self._close_multi_search_wait()
        self.recon_summary_var.set("پاسخ نامعتبر از پردازش جست‌وجو دریافت شد.")

    def _multi_search_compute_worker(self, prepared, amount, operation_filter, result_queue,
                                     tolerance_percent=0.0, cancel_event=None):
        # Capture the token before imports or normalization can raise. A later
        # retry may replace the screen attribute with a different token.
        if cancel_event is None:
            cancel_event = getattr(self, "_multi_search_cancel_event", None)
        try:
            from rasme_kasebi_persian.core.bank_reconciliation import normalize_statement_amount_currency
            from rasme_kasebi_persian.core.bank_reconciliation_intelligence import find_statement_transactions_by_amount
            found = []
            for part in prepared:
                if cancel_event is not None and cancel_event.is_set():
                    return
                normalized = normalize_statement_amount_currency(part, self.currency_code)
                # Normalization can be expensive for large statements. Do not start
                # the matching pass if the owning window was closed meanwhile.
                if cancel_event is not None and cancel_event.is_set():
                    return
                matches = find_statement_transactions_by_amount(
                    normalized.get("rows") or (), amount, operation_filter,
                    tolerance_percent=tolerance_percent)
                # The matching engine is a synchronous core call; it cannot be
                # interrupted here, but its result must be discarded on cancel.
                if cancel_event is not None and cancel_event.is_set():
                    return
                for row in matches:
                    if cancel_event is not None and cancel_event.is_set():
                        return
                    item = dict(row)
                    item.update({
                        "account_id": normalized.get("account_id") or part.get("account_id"),
                        "account_title": part.get("account_title") or "حساب بانکی",
                        "bank_name": part.get("bank_name") or "",
                        "source_file": part.get("source_file") or "",
                        "currency_code": self.currency_code,
                    })
                    found.append(item)
            if cancel_event is not None and cancel_event.is_set():
                return
            exact_matches = [item for item in found if item.get("amount_match_kind") == "exact"]
            near_matches = [item for item in found if item.get("amount_match_kind") == "near"]
            if cancel_event is not None and cancel_event.is_set():
                return
            near_matches.sort(key=lambda item: (
                abs(int(item.get("amount_difference_minor") or 0)),
                float(item.get("amount_difference_percent") or 0),
                str(item.get("date") or ""),
                str(item.get("account_title") or ""),
            ))
            # Keep the list concise while retaining the closest candidates from
            # all accounts, not an arbitrary number per file.
            found = exact_matches + near_matches[:20]
            if cancel_event is not None and cancel_event.is_set():
                return
            duplicates = {}
            for item in found:
                if cancel_event is not None and cancel_event.is_set():
                    return
                key = (str(item.get("account_id") or ""), str(item.get("date") or ""),
                       int(item.get("amount_minor") or 0), str(item.get("direction") or ""),
                       str(item.get("reference") or ""),
                       str(item.get("description") or "").strip().casefold())
                duplicates[key] = duplicates.get(key, 0) + 1
            for item in found:
                if cancel_event is not None and cancel_event.is_set():
                    return
                key = (str(item.get("account_id") or ""), str(item.get("date") or ""),
                       int(item.get("amount_minor") or 0), str(item.get("direction") or ""),
                       str(item.get("reference") or ""),
                       str(item.get("description") or "").strip().casefold())
                item["possible_duplicate"] = duplicates.get(key, 0) > 1
            if cancel_event is not None and cancel_event.is_set():
                return
            found.sort(key=lambda item: (
                0 if item.get("amount_match_kind") == "exact" else 1,
                abs(int(item.get("amount_difference_minor") or 0)),
                str(item.get("date") or ""), str(item.get("account_title") or ""),
            ))
            if cancel_event is not None and cancel_event.is_set():
                return
            result_queue.put(("results", found))
        except Exception as exc:
            # Only the token belonging to this worker determines whether a late
            # exception should be suppressed; never read the screen's newer token.
            if cancel_event is not None and cancel_event.is_set():
                return
            result_queue.put(("error", str(exc)))

    def _open_multi_account_search_preview(self):
        if self.recon_multi_preview_window is not None:
            try:
                self.recon_multi_preview_window.destroy()
            except tk.TclError:
                pass
        window = tk.Toplevel(self.window)
        self.recon_multi_preview_window = window
        window.title("نتیجه جست‌وجوی چندحسابی")
        width, height, x, y = self._reconciliation_preview_geometry(window)
        window.geometry("{}x{}+{}+{}".format(width, height, x, y))
        window.minsize(min(660, width), min(420, height))
        window.resizable(True, True)
        window.configure(bg=self.colors["background"])
        window.transient(self.window)
        window.protocol("WM_DELETE_WINDOW", self._close_multi_account_search_preview)
        header = tk.Frame(window, bg=self.colors["surface"], padx=10, pady=6)
        header.pack(fill="x", padx=7, pady=(6, 3))
        tk.Label(header, text="نتیجه جست‌وجوی مبلغ در حساب‌های بانکی",
                 font=(self.font_family, 12, "bold"), bg=self.colors["surface"],
                 fg=self.colors["text"], anchor="e").pack(fill="x")
        amount = format_decimal_persian(_parse_amount(self.recon_multi_amount_var.get()))
        op_label = self.recon_multi_operation_var.get()
        account_count = len(set(item.get("account_id") for item in self.recon_multi_sources if item))
        tolerance_label = self.recon_multi_tolerance_var.get()
        date_start_label = self.recon_multi_start_date_var.get().strip() or "ابتدا"
        date_end_label = self.recon_multi_end_date_var.get().strip() or "انتها"
        tk.Label(header, text="مبلغ {} {} | {} | حد اختلاف {} | {} حساب | بازه {} تا {}".format(
            amount, self.currency_title, op_label, tolerance_label,
            format_decimal_persian(account_count), to_persian_digits(date_start_label),
            to_persian_digits(date_end_label)),
            font=(self.font_family, 8), bg=self.colors["surface"],
            fg=self.colors["muted"], anchor="e").pack(fill="x", pady=(3, 0))

        summary = tk.Frame(window, bg=self.colors["background"])
        summary.pack(fill="x", padx=7, pady=3)
        exact_count = sum(1 for item in self.recon_multi_results
                          if item.get("amount_match_kind") == "exact")
        near_count = sum(1 for item in self.recon_multi_results
                         if item.get("amount_match_kind") == "near")
        tk.Label(summary, text="دقیق {}  |  مشابه {}".format(
            format_decimal_persian(exact_count), format_decimal_persian(near_count)),
            font=(self.font_family, 10, "bold"), bg=self.colors["background"],
            fg=self.colors["text"], anchor="e").pack(side="right", padx=5)

        content = tk.Frame(window, bg=self.colors["background"])
        content.pack(fill="both", expand=True, padx=7, pady=3)
        content.grid_columnconfigure(0, weight=1)
        content.grid_rowconfigure(1, weight=1, minsize=220)
        hint = tk.Label(
            content,
            text="برای مشاهدهٔ جزئیات هر تراکنش، روی ردیف آن دوبار کلیک کنید.",
            font=(self.font_family, 8), bg=self.colors["background"],
            fg=self.colors["muted"], anchor="e", justify="right",
        )
        hint.grid(row=0, column=0, sticky="ew", pady=(0, 3))
        list_frame = tk.LabelFrame(content, text="تراکنش‌های پیدا‌شده", font=(self.font_family, 9, "bold"),
                                   bg=self.colors["background"], fg=self.colors["text"], labelanchor="ne")
        list_frame.grid(row=1, column=0, sticky="nsew")
        list_frame.grid_rowconfigure(0, weight=1); list_frame.grid_columnconfigure(0, weight=1)
        style, _ = configure_kodkhoda_treeview(self.window, self.font_family, self.theme_name,
                                               style_prefix="BankMultiSearch")
        columns = ("account", "operation", "direction", "date", "amount", "difference", "reference")
        tree = ttk.Treeview(list_frame, columns=columns, displaycolumns=tuple(reversed(columns)),
                            show="headings", style=style, height=16, selectmode="browse")
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        headings = {"account": "حساب بانکی", "operation": "نوع عملیات", "direction": "جهت",
                    "date": "تاریخ", "amount": "مبلغ", "difference": "اختلاف",
                    "reference": "شماره پیگیری"}
        widths = {"account": 165, "operation": 125, "direction": 58, "date": 90,
                  "amount": 115, "difference": 125, "reference": 115}
        for col in columns:
            tree.heading(col, text=headings[col], anchor="e")
            tree.column(col, width=widths[col], minwidth=60, anchor="e", stretch=col in ("account", "reference"))
        ybar = ttk.Scrollbar(list_frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=ybar.set)
        tree.grid(row=0, column=0, sticky="nsew"); ybar.grid(row=0, column=1, sticky="ns")
        tree.tag_configure("duplicate", foreground="#B42318")
        tree.tag_configure("near", foreground="#986300")
        for index, item in enumerate(self.recon_multi_results):
            direction = "واریز" if item.get("direction") == "inflow" else "برداشت"
            tags = []
            if item.get("possible_duplicate"):
                tags.append("duplicate")
            if item.get("amount_match_kind") == "near":
                tags.append("near")
            difference = int(item.get("amount_difference_minor") or 0)
            if difference == 0:
                difference_text = "دقیق"
            else:
                direction_text = "بیشتر" if difference > 0 else "کمتر"
                difference_text = "{} {} ({}٪)".format(
                    format_decimal_persian(abs(difference)), direction_text,
                    format_decimal_persian(item.get("amount_difference_percent") or 0))
            tree.insert("", "end", iid=str(index), values=(
                item.get("account_title") or "حساب بانکی", item.get("operation_title") or "نامشخص",
                direction, _format_reconciliation_date(item.get("date")),
                format_decimal_persian(item.get("amount_minor") or 0), difference_text,
                normalize_persian_display(item.get("reference") or "—"),
            ), tags=tuple(tags))
        self.recon_multi_preview_tree = tree
        # Details are intentionally not embedded below the result list.  A
        # double-click opens a dedicated window and preserves the full height
        # of the results table, including on smaller screens.
        self.recon_multi_preview_detail = None
        self.recon_multi_detail_window = None
        tree.bind("<Double-1>", self._show_multi_account_search_detail)
        if not self.recon_multi_results:
            hint.configure(text="تراکنشی مطابق مبلغ و نوع عملیات انتخاب‌شده پیدا نشد.")
        actions = tk.Frame(window, bg=self.colors["background"])
        actions.pack(fill="x", padx=7, pady=(3, 6))
        self._pack_action_button(actions, "بستن", self._close_multi_account_search_preview)
        self._pack_action_button(actions, "چاپ", self._print_multi_account_search_preview, primary=True)
        try:
            window.grab_set(); window.lift()
        except tk.TclError:
            pass
        return window

    def _show_multi_account_search_detail(self, event=None):
        """Open transaction details in a separate window on row double-click."""
        tree = getattr(self, "recon_multi_preview_tree", None)
        if tree is None:
            return "break"
        if event is not None:
            row_id = tree.identify_row(event.y)
            if not row_id:
                return "break"
            tree.selection_set(row_id)
            tree.focus(row_id)
        selected = tree.selection()
        if len(selected) != 1:
            return "break"
        try:
            index = int(selected[0])
            item = self.recon_multi_results[index]
        except (IndexError, ValueError, TypeError):
            return "break"

        existing = getattr(self, "recon_multi_detail_window", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.destroy()
            except tk.TclError:
                pass
        from tkinter.scrolledtext import ScrolledText
        parent = self.recon_multi_preview_window or self.window
        detail_window = tk.Toplevel(parent)
        self.recon_multi_detail_window = detail_window
        self.recon_multi_preview_detail = None
        detail_window.title("جزئیات تراکنش بانکی")
        screen_width = int(detail_window.winfo_screenwidth())
        screen_height = int(detail_window.winfo_screenheight())
        width = min(700, max(460, screen_width - 40))
        height = min(500, max(320, screen_height - 60))
        x = max(0, (screen_width - width) // 2)
        y = max(0, (screen_height - height) // 2)
        detail_window.geometry("{}x{}+{}+{}".format(width, height, x, y))
        detail_window.minsize(min(460, width), min(320, height))
        detail_window.resizable(True, True)
        detail_window.configure(bg=self.colors["background"])
        detail_window.transient(parent)
        account_title = normalize_persian_display(item.get("account_title") or "حساب بانکی")
        amount = rtl_money_text(
            format_decimal_persian(item.get("amount_minor") or 0), self.currency_title)
        header = tk.Label(
            detail_window,
            text="{}  |  {}".format(account_title, amount),
            font=(self.font_family, 10, "bold"), bg=self.colors["surface"],
            fg=self.colors["text"], anchor="e", justify="right", padx=10, pady=9,
        )
        header.pack(fill="x", padx=8, pady=(8, 5))
        body = ScrolledText(
            detail_window, wrap="word", font=(self.font_family, 10),
            bg=self.colors["surface"], fg=self.colors["text"],
            relief="flat", padx=12, pady=10,
        )
        body.tag_configure("rtl", justify="right", lmargin1=8, lmargin2=8, rmargin=8)
        body.pack(fill="both", expand=True, padx=8, pady=4)
        self.recon_multi_preview_detail = body
        body.insert("1.0", self._multi_account_search_detail_text(item), "rtl")
        body.configure(state="disabled")
        actions = tk.Frame(detail_window, bg=self.colors["background"])
        actions.pack(fill="x", padx=8, pady=(3, 8))

        def close_detail():
            self._close_multi_account_search_detail()

        self._pack_action_button(actions, "بستن", close_detail, primary=True)
        detail_window.protocol("WM_DELETE_WINDOW", close_detail)
        try:
            detail_window.grab_set()
            detail_window.lift()
        except tk.TclError:
            pass
        return "break"

    def _multi_account_search_detail_text(self, item):
        """Build the complete, printable-quality text for one multi-account hit."""
        direction = "واریز" if item.get("direction") == "inflow" else "برداشت"
        amount = rtl_money_text(
            format_decimal_persian(item.get("amount_minor") or 0), self.currency_title)
        requested_amount = int(item.get("requested_amount_minor") or
                                _parse_amount(self.recon_multi_amount_var.get()))
        difference = int(item.get("amount_difference_minor") or 0)
        lines = [
            "حساب بانکی  {}".format(item.get("account_title") or "—"),
            "عملیات  {} | {}".format(item.get("operation_title") or "نامشخص", direction),
            "مبلغ درخواستی  {}".format(rtl_money_text(
                format_decimal_persian(requested_amount), self.currency_title)),
            "مبلغ پیدا‌شده  {}".format(amount),
            "نوع نتیجه  {}".format("مبلغ دقیق" if difference == 0 else "مبلغ مشابه؛ تطبیق قطعی نیست"),
            "تاریخ  {}".format(_format_reconciliation_date(item.get("date"))),
        ]
        if difference:
            direction_text = "بیشتر" if difference > 0 else "کمتر"
            lines.append("اختلاف  {} {} ({}٪)".format(
                format_decimal_persian(abs(difference)), direction_text,
                format_decimal_persian(item.get("amount_difference_percent") or 0)))
        if item.get("reference"):
            lines.append("شماره پیگیری  {}".format(item.get("reference")))
        source = item.get("source_file") or "—"
        source_row = format_decimal_persian(item.get("source_row") or 0)
        lines.append("منبع  {} | ردیف {}".format(os.path.basename(source), source_row))
        if item.get("description"):
            lines.append("شرح  {}".format(normalize_persian_display(item.get("description"))))
        if item.get("possible_duplicate"):
            lines.append("هشدار  احتمال تکرار تراکنش در فایل‌های انتخاب‌شده")
        return rtl_isolated_text_run("\n".join(lines))

    def _close_multi_account_search_detail(self):
        detail_window = getattr(self, "recon_multi_detail_window", None)
        self.recon_multi_detail_window = None
        self.recon_multi_preview_detail = None
        if detail_window is not None:
            try:
                detail_window.grab_release()
                detail_window.destroy()
            except tk.TclError:
                pass
        parent = getattr(self, "recon_multi_preview_window", None)
        if parent is not None:
            try:
                if parent.winfo_exists():
                    parent.grab_set()
                    parent.lift()
            except tk.TclError:
                pass

    def _print_multi_account_search_preview(self):
        if not self._require_bank_reconciliation_module("print"):
            return False
        if not self.recon_multi_results:
            messagebox.showinfo("چاپ نتیجه", "تراکنشی برای چاپ پیدا نشد.", parent=self.recon_multi_preview_window or self.frame)
            return False
        try:
            from rasme_kasebi_persian.ui.operational_reports import build_operational_report_html
            from rasme_kasebi_persian.ui.local_printing import open_local_html_file
            headers = (("account", "حساب بانکی"), ("bank", "بانک"), ("operation", "نوع عملیات"),
                       ("direction", "جهت"), ("date", "تاریخ"), ("amount", "مبلغ"),
                       ("match", "نوع نتیجه"), ("difference", "اختلاف"),
                       ("reference", "شماره پیگیری"), ("file", "فایل"))
            rows = []
            for item in self.recon_multi_results:
                difference = int(item.get("amount_difference_minor") or 0)
                diff_text = "—" if difference == 0 else "{} {} ({}٪)".format(
                    format_decimal_persian(abs(difference)), "بیشتر" if difference > 0 else "کمتر",
                    format_decimal_persian(item.get("amount_difference_percent") or 0))
                rows.append({
                    "account": item.get("account_title") or "—", "bank": item.get("bank_name") or "—",
                    "operation": item.get("operation_title") or "نامشخص",
                    "direction": "واریز" if item.get("direction") == "inflow" else "برداشت",
                    "date": _format_reconciliation_date(item.get("date")),
                    "amount": rtl_money_text(format_decimal_persian(item.get("amount_minor") or 0), self.currency_title),
                    "match": "دقیق" if difference == 0 else "مشابه؛ غیرقطعی",
                    "difference": diff_text,
                    "reference": item.get("reference") or "—", "file": item.get("source_file") or "—",
                })
            report = build_operational_report_html(
                "جست‌وجوی مبلغ در حساب‌های بانکی", headers, rows, self.theme_name,
                filter_summary="مبلغ {} {} | نوع عملیات {} | حد اختلاف {}".format(
                    format_decimal_persian(_parse_amount(self.recon_multi_amount_var.get())),
                    self.currency_title, self.recon_multi_operation_var.get(),
                    self.recon_multi_tolerance_var.get()),
            )
            output_dir = os.path.join(tempfile.gettempdir(), "RasmeKasebi", "reports")
            if not os.path.isdir(output_dir):
                os.makedirs(output_dir)
            path = os.path.join(output_dir, "bank_multi_account_search.html")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(report)
            open_local_html_file(path)
            return True
        except Exception as exc:
            messagebox.showerror("چاپ نتیجه", str(exc), parent=self.recon_multi_preview_window or self.frame)
            return False

    def _close_multi_account_search_preview(self):
        self._close_multi_account_search_detail()
        window = getattr(self, "recon_multi_preview_window", None)
        self.recon_multi_preview_window = None
        self.recon_multi_preview_tree = None
        self.recon_multi_preview_detail = None
        if window is not None:
            try:
                window.grab_release(); window.destroy()
            except tk.TclError:
                pass

    def _build_reconciliation_ledger_row(self, item, ledger_account_id=""):
        """Attach source-voucher context to a ledger row for reconciliation history."""
        from rasme_kasebi_persian.core.bank_reconciliation import build_reconciliation_description

        source_module = str(item.get("source_module") or "")
        source_type = str(item.get("source_type") or "")
        source_id = str(item.get("source_id") or "")
        ledger_row = {
            "date": str(item.get("gregorian_date") or ""),
            "amount_minor": max(int(item.get("debit_minor") or 0), int(item.get("credit_minor") or 0)),
            "direction": "inflow" if int(item.get("debit_minor") or 0) > int(item.get("credit_minor") or 0) else "outflow",
            "reference": str(item.get("source_document_no_snapshot") or item.get("journal_no") or ""),
            "description": str(item.get("line_description") or item.get("journal_description") or ""),
            "line_description": str(item.get("line_description") or ""),
            "journal_description": str(item.get("journal_description") or ""),
            "journal_no": str(item.get("journal_no") or ""),
            "source_document_no_snapshot": str(item.get("source_document_no_snapshot") or ""),
            "source_module": source_module,
            "source_type": source_type,
            "source_id": source_id,
            # Keep the exact ledger account for component-scoped classification
            # of composite cash/cheque/bank vouchers during statement matching.
            "ledger_account_id": str(ledger_account_id or item.get("account_id") or ""),
            "counterpart_lines": list(item.get("counterpart_lines") or ()),
        }

        cash_transaction = None
        cheque = None
        linked_transaction = None
        if source_module == "cashbank" and source_id and source_type in (
                "cash_receipt", "cash_payment", "financial_transaction"):
            try:
                cash_transaction = self.accounting_service.get_cash_transaction(source_id)
            except Exception:
                cash_transaction = None

        if source_module == "cheques" and source_id and self.cheque_service is not None:
            try:
                cheque = self.cheque_service.get(source_id) or {}
            except Exception:
                cheque = {}
            try:
                financial_history = self.cheque_service.get_financial_history(source_id) or ()
            except Exception:
                financial_history = ()
            expected_component = "cheque_received" if str((cheque or {}).get("direction") or "") == "received" else "cheque_issued"
            linked_event = next((event for event in financial_history
                                 if str(event.get("component_type") or "") == expected_component
                                 and event.get("cash_transaction_id")), None)
            if linked_event:
                try:
                    linked_transaction = self.accounting_service.get_cash_transaction(
                        linked_event.get("cash_transaction_id"))
                except Exception:
                    linked_transaction = None
            # Capture the bank's own reference/note for issued cheques when the
            # cheque register has a finalized pass event.
            if source_type == "cheque_issued_pass":
                try:
                    events = self.cheque_service.get_issued_pass_history(source_id) or ()
                except Exception:
                    events = ()
                if events:
                    latest = events[-1]
                    cheque = dict(cheque or {})
                    cheque["bank_reference_snapshot"] = latest.get("bank_reference") or ""
                    cheque["settlement_note_snapshot"] = latest.get("note") or ""
            elif source_type in ("cheque_bank_collection", "cheque_cash_collection"):
                try:
                    events = self.cheque_service.get_settlement_history(source_id) or ()
                except Exception:
                    events = ()
                if events:
                    cheque = dict(cheque or {})
                    cheque["settlement_note_snapshot"] = events[-1].get("note") or ""

        reference = ""
        if source_module != "cheques":
            if cash_transaction:
                reference = str(cash_transaction.get("reference_no") or "")
            elif linked_transaction:
                reference = str(linked_transaction.get("reference_no") or "")
        if reference:
            ledger_row["reference"] = reference

        if cash_transaction:
            ledger_row["party_name_snapshot"] = cash_transaction.get("party_name_snapshot") or ""
            ledger_row["method_code"] = cash_transaction.get("method_code") or ""
            ledger_row["transaction_type"] = cash_transaction.get("transaction_type") or ""
            ledger_row["components"] = list(cash_transaction.get("components") or ())
            ledger_row["component_types"] = [str(part.get("component_type") or "")
                                              for part in cash_transaction.get("components") or ()]
            ledger_row["allocations"] = list(cash_transaction.get("allocations") or ())
            ledger_row["owner_allocations"] = list(cash_transaction.get("owner_allocations") or ())
            ledger_row["known_party_names"] = [cash_transaction.get("party_name_snapshot") or ""]
        elif cheque:
            ledger_row["party_name_snapshot"] = cheque.get("party_name_snapshot") or ""
            ledger_row["cheque_number"] = cheque.get("cheque_number") or ""
            ledger_row["bank_name"] = cheque.get("bank_name") or ""
            ledger_row["known_party_names"] = [cheque.get("party_name_snapshot") or ""]
        try:
            ledger_row["reconciliation_description"] = build_reconciliation_description(
                ledger_row, cash_transaction=cash_transaction, cheque=cheque,
                linked_transaction=linked_transaction, currency_title=self.currency_title,
            )
        except Exception:
            ledger_row["reconciliation_description"] = ledger_row["description"]
        return ledger_row

    @staticmethod
    def _reconciliation_result_display(item):
        """Compose a user-facing row for simple and grouped intelligent suggestions."""
        status = str(item.get("status") or "review")
        bank_rows = list(item.get("bank_rows") or ())
        ledger_rows = list(item.get("ledger_rows") or ())
        bank = dict(item.get("bank") or {})
        ledger = dict(item.get("ledger") or {})
        if not bank_rows and bank:
            bank_rows = [bank]
        if not ledger_rows and ledger:
            ledger_rows = [ledger]

        primary = dict(bank or ledger)
        if bank_rows:
            primary["date"] = bank_rows[0].get("date") or primary.get("date")
            primary["direction"] = bank_rows[0].get("direction") or primary.get("direction")
            primary["reference"] = bank_rows[0].get("reference") or primary.get("reference")
        if primary.get("amount_unit_conversion_error"):
            primary["amount_minor"] = int(primary.get("original_amount_minor") or 0)
            primary["amount_conversion_error"] = True
            primary["amount_unit_label"] = "ریال"
        elif item.get("amount_minor"):
            primary["amount_minor"] = item.get("amount_minor")
        elif len(bank_rows) > 1:
            primary["amount_minor"] = sum(int(row.get("amount_minor") or 0) for row in bank_rows)
        elif bank_rows:
            primary["amount_minor"] = bank_rows[0].get("amount_minor") or primary.get("amount_minor")
        elif len(ledger_rows) > 1:
            primary["amount_minor"] = sum(int(row.get("amount_minor") or 0) for row in ledger_rows)

        descriptions = []
        for source in ledger_rows:
            value = (source.get("reconciliation_description") or source.get("description") or
                     source.get("line_description") or source.get("journal_description") or "")
            value = normalize_persian_display(value).strip()
            if value and value not in descriptions:
                descriptions.append(value)
        bank_descriptions = []
        for source in bank_rows:
            operation_text = normalize_persian_display(source.get("bank_operation") or source.get("operation_text") or "").strip()
            narration = normalize_persian_display(source.get("description") or "").strip()
            if operation_text and narration:
                value = "عملیات بانک: {} / شرح بانک: {}".format(operation_text, narration)
            else:
                value = operation_text or narration
            if value and value not in bank_descriptions:
                bank_descriptions.append(value)
        if descriptions:
            primary["description"] = " ؛ ".join(descriptions)
        elif bank_descriptions:
            primary["description"] = " ؛ ".join(bank_descriptions)

        # When exact anchors find more than one possible voucher, surface the
        # enriched source descriptions (party, cheque, bank, invoice/cargo) in
        # the same Description column so the reviewer can distinguish options.
        candidate_notes = []
        for candidate in list(item.get("candidates") or ())[:8]:
            candidate_ledger = dict(candidate.get("ledger") or {})
            candidate_description = (candidate_ledger.get("reconciliation_description") or
                                     candidate_ledger.get("description") or
                                     candidate_ledger.get("line_description") or
                                     candidate_ledger.get("journal_description") or "")
            candidate_description = normalize_persian_display(candidate_description).strip()
            if candidate_description and candidate_description not in candidate_notes:
                candidate_notes.append(candidate_description)
        if candidate_notes:
            candidate_text = "گزینه‌های نرم‌افزار: " + " || ".join(candidate_notes)
            if candidate_text not in str(primary.get("description") or ""):
                primary["description"] = (str(primary.get("description") or "").strip(" ؛") +
                                          (" ؛ " if primary.get("description") else "") + candidate_text)
        if primary.get("amount_conversion_error"):
            primary["description"] = (str(primary.get("description") or "") +
                                      " ؛ مبلغ اصلی به ریال است و تبدیل دقیق به تومان ممکن نبود؛ تطبیق عددی انجام نشد.").strip(" ؛")

        operation = dict(item.get("operation") or primary.get("operation") or {})
        primary["operation_title"] = operation.get("title") or "نوع عملیات نامشخص"
        primary["operation_phrase"] = operation.get("matched_phrase") or ""
        primary["operation_source"] = operation.get("source") or ""
        if operation.get("candidate_operations"):
            possible_titles = []
            for candidate in operation.get("candidate_operations") or ():
                title = normalize_persian_display(candidate.get("title") or "").strip()
                if title and title not in possible_titles:
                    possible_titles.append(title)
            if possible_titles:
                operation_label = "الگوهای بانکی محتمل: {}".format("، ".join(possible_titles))
            else:
                operation_label = "نوع عملیات بانکی نیازمند بررسی است"
        elif primary["operation_title"] != "نوع عملیات نامشخص":
            operation_label = "نوع عملیات بانکی: {}".format(primary["operation_title"])
            if primary["operation_phrase"]:
                operation_label += " / عبارت شناسایی‌شده: {}".format(primary["operation_phrase"])
        else:
            operation_label = "نوع عملیات بانکی هنوز به‌طور قطعی شناسایی نشده است"
        current_description = str(primary.get("description") or "").strip()
        if operation_label and operation_label not in current_description:
            primary["description"] = (operation_label + (" ؛ " + current_description if current_description else ""))
        primary["match_score"] = item.get("match_score")
        primary["match_reason"] = "؛ ".join(item.get("match_reason") or ())
        primary["group_bank_count"] = len(bank_rows)
        primary["group_ledger_count"] = len(ledger_rows)
        if bank_descriptions and descriptions:
            bank_text = " ؛ شرح بانک: " + " ؛ ".join(bank_descriptions)
            if bank_text not in primary["description"]:
                primary["description"] = (primary["description"] + bank_text).strip()
        related_bank = dict(item.get("related_bank") or {})
        if related_bank:
            related_date = _format_reconciliation_date(related_bank.get("date"))
            related_description = normalize_persian_display(related_bank.get("description") or "")
            primary["description"] = "{} ؛ گردش مرتبط قبلی: {} / {}".format(
                primary.get("description") or "", related_date, related_description).strip(" ؛/")
        return primary

    @staticmethod
    def _reconciliation_status_title(status):
        return {
            "matched": "تطبیق خودکار", "matched_manual": "تطبیق تأییدشده",
            "suggested": "پیشنهاد تطبیق", "group_suggested": "تطبیق تجمیعی",
            "reversal_suggested": "بررسی برگشت", "reversal_link_confirmed": "ارتباط برگشت تأییدشده",
            "duplicate_review": "تراکنش تکراری احتمالی", "review": "نیازمند بررسی",
            "bank_only": "فقط در بانک", "ledger_only": "فقط در نرم‌افزار",
        }.get(str(status or ""), "نیازمند بررسی")

    def _reconciliation_counts(self):
        counts = {}
        for item in self.recon_results or ():
            status = str(item.get("status") or "review")
            counts[status] = counts.get(status, 0) + 1
        return counts

    def _reconciliation_detail_text(self, index):
        try:
            item = self.recon_results[int(index)]
        except (IndexError, TypeError, ValueError):
            return "یک ردیف را انتخاب کنید."
        from rasme_shared_core.financial_setup import CURRENCY_TITLES, format_decimal_persian
        metadata = dict(getattr(self, "recon_statement_metadata", {}) or {})
        currency_code = str(metadata.get("application_currency_code") or self.currency_code)
        currency = CURRENCY_TITLES.get(currency_code, self.currency_title)
        status = str(item.get("status") or "review")
        operation = dict(item.get("operation") or {})
        row = self._reconciliation_result_display(item)
        operation_title = operation.get("title") or row.get("operation_title") or "نامشخص"
        if operation_title == "نوع عملیات نامشخص":
            operation_title = "نامشخص"
        lines = [
            "نتیجه  {}".format(self._reconciliation_status_title(status)),
            "نوع عملیات  {}".format(operation_title),
        ]
        if row.get("date"):
            lines.append("تاریخ  {}".format(_format_reconciliation_date(row.get("date"))))
        if row.get("amount_minor"):
            lines.append("مبلغ  {}".format(rtl_money_text(
                format_decimal_persian(row.get("amount_minor")), currency)))
        if row.get("reference"):
            lines.append("شماره پیگیری  {}".format(row.get("reference")))
        if item.get("match_score") is not None:
            lines.append("امتیاز  {} از ۱۰۰".format(format_decimal_persian(item.get("match_score"))))

        cross_candidates = list(item.get("cross_account_candidates") or ())
        if cross_candidates:
            lines.append("نتیجه  سابقه با مبلغ و جهت برابر در حساب بانکی دیگر پیدا شد")
            lines.append("هشدار  احتمال ثبت در حساب اشتباه؛ حساب دیگر را بررسی کنید")
            for candidate in cross_candidates[:3]:
                source = dict(candidate.get("ledger") or {})
                parts = [candidate.get("account_title") or "حساب دیگر"]
                if source.get("date"):
                    parts.append(_format_reconciliation_date(source.get("date")))
                if source.get("amount_minor"):
                    parts.append(rtl_money_text(
                        format_decimal_persian(source.get("amount_minor")), currency))
                reference = source.get("reference") or source.get("journal_no")
                if reference:
                    parts.append("مرجع {}".format(reference))
                lines.append("حساب دیگر  {}".format(" | ".join(parts)))
                level = str(candidate.get("evidence_level") or "amount_direction")
                level_title = {
                    "strong": "شواهد تکمیلی قوی",
                    "supporting": "شواهد تکمیلی شرح",
                    "supporting_weak": "یک نشانه ضعیف در شرح",
                    "amount_direction": "صرفاً مبلغ و جهت برابر",
                }.get(level, "صرفاً مبلغ و جهت برابر")
                lines.append("امتیاز شواهد  {} از ۱۰۰ | {}".format(
                    format_decimal_persian(candidate.get("evidence_score") or candidate.get("match_score") or 0),
                    level_title))
                description = (source.get("reconciliation_description") or source.get("description") or
                               source.get("line_description") or source.get("journal_description") or "")
                if description:
                    lines.append("شرح سند حساب دیگر  {}".format(normalize_persian_display(description)))
            lines.append("اقدام  حساب ثبت سند را بررسی کنید؛ تطبیق خودکار انجام نشده است")
        elif status in ("review", "duplicate_review"):
            if item.get("candidates"):
                lines.append("نتیجه  چند سند مشابه پیدا شد؛ انتخاب دستی لازم است")
            else:
                reasons = [normalize_persian_display(str(reason)).strip(" ؛،.")
                           for reason in (item.get("match_reason") or ())]
                short_reason = next((value for value in reasons if value), "سند سازگار پیدا نشد")
                operation_text = normalize_persian_display(operation_title)
                if operation_text and operation_text in short_reason:
                    short_reason = "برای این عملیات سند متناسب پیدا نشد"
                lines.append("دلیل  {}".format(short_reason))
        else:
            reasons = [normalize_persian_display(str(reason)).strip(" ؛،.")
                       for reason in (item.get("match_reason") or ())]
            short_reason = next((value for value in reasons if value), "")
            if short_reason:
                operation_text = normalize_persian_display(operation_title)
                if operation_text not in short_reason:
                    lines.append("دلیل  {}".format(short_reason))

        bank_rows = list(item.get("bank_rows") or ())
        if not bank_rows and item.get("bank"):
            bank_rows = [item.get("bank")]
        ledger_rows = list(item.get("ledger_rows") or ())
        if not ledger_rows and item.get("ledger"):
            ledger_rows = [item.get("ledger")]
        if bank_rows:
            source = bank_rows[0]
            source_parts = []
            if source.get("source_file"):
                source_parts.append(os.path.basename(source.get("source_file")))
            if source.get("source_row"):
                source_parts.append("ردیف {}".format(format_decimal_persian(source.get("source_row"))))
            if source_parts:
                lines.append("منبع بانک  {}".format(" | ".join(source_parts)))
        if ledger_rows and not cross_candidates:
            source = ledger_rows[0]
            document_ref = source.get("reference") or source.get("journal_no")
            if document_ref:
                lines.append("سند نرم‌افزار  {}".format(document_ref))
            description = source.get("description") or source.get("line_description")
            if description:
                lines.append("شرح سند  {}".format(normalize_persian_display(str(description))))
        if status in ("review", "duplicate_review", "bank_only", "ledger_only"):
            lines.append("وضعیت  بدون تأیید شما هیچ سند مالی تغییر نمی‌کند")
        return rtl_isolated_text_run("\n".join(lines))

    @staticmethod
    def _reconciliation_detail_line_is_emphasized(line):
        """Match exactly the three evidence lines highlighted in the review message."""
        value = str(line or "").lstrip("\u200e\u200f\u202a\u202b\u202c\u2066\u2067\u2068\u2069")
        return (
            value.startswith("نتیجه  سابقه با مبلغ و جهت برابر در حساب بانکی دیگر پیدا شد")
            or value.startswith("هشدار  احتمال ثبت در حساب اشتباه؛ حساب دیگر را بررسی کنید")
            or value.startswith("حساب دیگر  ")
        )

    def _refresh_reconciliation_row_detail(self, index):
        """Refresh the contents of the reusable row-detail window without recreating it."""
        body = getattr(self, "recon_row_detail_body", None)
        decision = getattr(self, "recon_row_detail_decision", None)
        if body is None:
            return
        self.recon_row_detail_index = int(index)
        full_text = self._reconciliation_detail_text(index)
        try:
            body.configure(state="normal")
            body.delete("1.0", "end")
            for line in full_text.splitlines():
                tags = ("rtl", "important") if self._reconciliation_detail_line_is_emphasized(line) else ("rtl",)
                body.insert("end", rtl_isolated_text_run(line), tags)
                body.insert("end", "\n", ("rtl",))
            body.configure(state="disabled")
            body.yview_moveto(0)
        except tk.TclError:
            return
        if decision is not None:
            stored = (getattr(self, "recon_user_decisions", {}) or {}).get(int(index), "نیازمند پیگیری")
            try:
                decision.set(stored)
            except tk.TclError:
                pass

    def _hide_reconciliation_row_detail(self):
        window = getattr(self, "recon_row_detail_window", None)
        if window is not None:
            try:
                if window.winfo_exists():
                    window.withdraw()
            except tk.TclError:
                pass

    def _destroy_reconciliation_row_detail(self):
        window = getattr(self, "recon_row_detail_window", None)
        self.recon_row_detail_window = None
        self.recon_row_detail_body = None
        self.recon_row_detail_decision = None
        self.recon_row_detail_index = None
        if window is not None:
            try:
                window.destroy()
            except tk.TclError:
                pass

    def _open_reconciliation_row_detail(self, event=None):
        """Open one stable detail window; subsequent row double-clicks only refresh it."""
        tree = getattr(self, "recon_preview_tree", None)
        if tree is None:
            return
        row_id = tree.identify_row(event.y) if event is not None else ""
        if row_id:
            tree.selection_set(row_id)
            tree.focus(row_id)
        selected = tree.selection()
        if len(selected) != 1:
            return
        try:
            index = int(selected[0])
        except (TypeError, ValueError):
            return

        parent = getattr(self, "recon_preview_window", None) or self.window
        detail_window = getattr(self, "recon_row_detail_window", None)
        try:
            if detail_window is not None and not detail_window.winfo_exists():
                detail_window = None
        except tk.TclError:
            detail_window = None

        if detail_window is None:
            from tkinter.scrolledtext import ScrolledText
            detail_window = tk.Toplevel(parent)
            self.recon_row_detail_window = detail_window
            detail_window.title("جزئیات کامل مغایرت/تطبیق")
            sw, sh = detail_window.winfo_screenwidth(), detail_window.winfo_screenheight()
            width, height = min(760, sw - 40), min(560, sh - 60)
            detail_window.geometry("{}x{}+{}+{}".format(
                width, height, max(0, (sw - width) // 2), max(0, (sh - height) // 2)))
            detail_window.minsize(min(520, width), min(360, height))
            detail_window.resizable(True, True)
            detail_window.configure(bg=self.colors["background"])
            body = ScrolledText(
                detail_window, wrap="word", font=(self.font_family, 10),
                bg=self.colors["surface"], fg=self.colors["text"], padx=12, pady=10,
            )
            body.pack(fill="both", expand=True, padx=10, pady=10)
            body.tag_configure("rtl", justify="right")
            body.tag_configure("important", font=(self.font_family, 10, "bold"), justify="right")
            self.recon_row_detail_body = body

            decision = tk.StringVar(value="نیازمند پیگیری")
            self.recon_row_detail_decision = decision
            decision_row = tk.Frame(detail_window, bg=self.colors["background"])
            decision_row.pack(fill="x", padx=10, pady=(0, 10))
            tk.Label(
                decision_row, text="نتیجه بررسی کاربر", bg=self.colors["background"],
                fg=self.colors["text"], font=(self.font_family, 9, "bold"),
            ).pack(side="right", padx=6)
            for label in ("مرتبط", "نامرتبط", "نیازمند پیگیری"):
                tk.Radiobutton(
                    decision_row, text=label, value=label, variable=decision,
                    bg=self.colors["background"], fg=self.colors["text"],
                    activebackground=self.colors["background"],
                ).pack(side="right", padx=5)

            def save_decision():
                current_index = getattr(self, "recon_row_detail_index", None)
                if current_index is None:
                    return
                if not hasattr(self, "recon_user_decisions"):
                    self.recon_user_decisions = {}
                self.recon_user_decisions[int(current_index)] = decision.get()
                try:
                    saved_path = self._persist_latest_reconciliation_result()
                    if not saved_path:
                        raise ValueError("مسیر پایگاه داده یا حساب بررسی‌شده برای ذخیره در دسترس نیست.")
                    if getattr(self, "recon_summary_var", None) is not None:
                        self.recon_summary_var.set("تصمیم بررسی ردیف {} ذخیره شد".format(
                            format_decimal_persian(current_index + 1)))
                except Exception as exc:
                    messagebox.showwarning(
                        "ذخیره تصمیم بررسی",
                        "تصمیم در پنجره ثبت شد، اما ذخیره دائمی آن انجام نشد.\n{}".format(exc),
                        parent=detail_window,
                    )

            self._pack_action_button(decision_row, "ثبت تصمیم", save_decision, primary=True)
            self._pack_action_button(decision_row, "بستن", self._hide_reconciliation_row_detail)
            detail_window.protocol("WM_DELETE_WINDOW", self._hide_reconciliation_row_detail)
            detail_window.bind("<Escape>", lambda _event: self._hide_reconciliation_row_detail())
        else:
            try:
                detail_window.transient(parent)
            except tk.TclError:
                pass

        self._refresh_reconciliation_row_detail(index)
        try:
            if str(detail_window.state()) == "withdrawn":
                detail_window.deiconify()
            detail_window.lift()
            detail_window.focus_force()
        except tk.TclError:
            pass
        # No nested grab_set: the preview and detail windows remain stable and
        # the user can inspect rows without Tk transferring/releasing modal grabs.
        return "break"

    def _show_reconciliation_preview_detail(self, _event=None):
        tree = getattr(self, "recon_preview_tree", None)
        widget = getattr(self, "recon_preview_detail", None)
        if tree is None or widget is None:
            return
        selected = tree.selection()
        if not selected:
            text = "یک ردیف را از فهرست انتخاب کنید تا جزئیات و دلایل آن نمایش داده شود."
        else:
            text = self._reconciliation_detail_text(int(selected[0]))
        try:
            widget.configure(state="normal")
            widget.delete("1.0", "end")
            widget.insert("1.0", rtl_isolated_text_run(text), "rtl")
            widget.configure(state="disabled")
        except tk.TclError:
            pass

    def _close_reconciliation_preview(self, restore=True):
        # The detail window is transient to this preview, so close both together.
        self._destroy_reconciliation_row_detail()
        window = getattr(self, "recon_preview_window", None)
        self.recon_preview_window = None
        self.recon_preview_tree = None
        self.recon_preview_detail = None
        if getattr(self, "_recon_main_tree", None) is not None:
            self.recon_tree = self._recon_main_tree
            if restore:
                try:
                    self._render_reconciliation_results()
                except Exception:
                    pass
        if window is not None:
            try:
                window.grab_release()
            except tk.TclError:
                pass
            try:
                window.destroy()
            except tk.TclError:
                pass

    @staticmethod
    def _reconciliation_preview_geometry(window):
        """Return a compact, screen-bounded preview geometry for small displays."""
        screen_width = int(window.winfo_screenwidth())
        screen_height = int(window.winfo_screenheight())
        width = min(max(660, int(screen_width * 0.88)), max(420, screen_width - 24))
        height = min(max(430, int(screen_height * 0.76)), max(360, screen_height - 50))
        x = max(0, (screen_width - width) // 2)
        y = max(0, (screen_height - height) // 2)
        return width, height, x, y

    def _open_reconciliation_preview(self):
        if not self._require_bank_reconciliation_module("view"):
            return None
        if not getattr(self, "recon_results", None):
            return None
        existing = getattr(self, "recon_preview_window", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    existing.focus_force()
                    self.recon_tree = self.recon_preview_tree
                    self._render_reconciliation_results()
                    return existing
            except tk.TclError:
                pass
        from tkinter.scrolledtext import ScrolledText
        window = tk.Toplevel(self.window)
        self.recon_preview_window = window
        window.title("پیش‌نمایش مغایرت/تطبیق حساب بانکی")
        width, height, x, y = self._reconciliation_preview_geometry(window)
        window.geometry("{}x{}+{}+{}".format(width, height, x, y))
        window.minsize(min(660, width), min(420, height))
        window.resizable(True, True)
        window.configure(bg=self.colors["background"])
        window.transient(self.window)
        window.protocol("WM_DELETE_WINDOW", self._close_reconciliation_preview)

        header = tk.Frame(window, bg=self.colors["surface"], padx=10, pady=6)
        header.pack(fill="x", padx=7, pady=(6, 3))
        title = tk.Label(header, text="نتیجه مغایرت/تطبیق حساب بانکی",
                         font=(self.font_family, 13, "bold"), bg=self.colors["surface"],
                         fg=self.colors["text"], anchor="e", justify="right")
        title.pack(fill="x")
        metadata = dict(getattr(self, "recon_statement_metadata", {}) or {})
        files = metadata.get("file_names") or ([metadata.get("file_name")] if metadata.get("file_name") else [])
        account_info = "حساب: {}".format(metadata.get("account_title") or self.recon_account_var.get() or "—")
        file_info = "فایل: {}".format("، ".join(files) if files else "—")
        period_start = metadata.get("scope_start_date") or metadata.get("statement_period_start") or ""
        period_end = metadata.get("scope_end_date") or metadata.get("statement_period_end") or ""
        file_scopes = list(metadata.get("file_scopes") or ())
        distinct_scopes = {(str(scope.get("start_date") or ""), str(scope.get("end_date") or ""),
                            str(scope.get("direction") or "")) for scope in file_scopes}
        if len(distinct_scopes) > 1:
            period_info = "بازه: چند محدوده مستقل از فایل‌ها"
        else:
            period_info = "بازه: {} تا {}".format(
                _format_reconciliation_date(period_start) if period_start else "نامشخص",
                _format_reconciliation_date(period_end) if period_end else "نامشخص")
        tk.Label(header, text="{}  |  {}  |  {}".format(account_info, file_info, period_info),
                 font=(self.font_family, 8), bg=self.colors["surface"],
                 fg=self.colors["muted"], anchor="e", justify="right", wraplength=width - 50).pack(fill="x", pady=(3, 0))

        counts = self._reconciliation_counts()
        summary = tk.Frame(window, bg=self.colors["background"])
        summary.pack(fill="x", padx=7, pady=3)
        summary_items = (
            ("تأییدشده", counts.get("matched", 0) + counts.get("matched_manual", 0) + counts.get("reversal_link_confirmed", 0)),
            ("پیشنهاد", counts.get("suggested", 0) + counts.get("group_suggested", 0) + counts.get("reversal_suggested", 0)),
            ("نیازمند بررسی", counts.get("review", 0) + counts.get("duplicate_review", 0)),
            ("فقط بانک", counts.get("bank_only", 0)),
            ("فقط نرم‌افزار", counts.get("ledger_only", 0)),
        )
        for label, value in summary_items:
            card = tk.Frame(summary, bg=self.colors["surface"], padx=7, pady=4,
                            highlightthickness=1, highlightbackground=self.colors["border"])
            card.pack(side="right", padx=3, fill="x", expand=True)
            tk.Label(card, text=format_decimal_persian(value), font=(self.font_family, 10, "bold"),
                     bg=self.colors["surface"], fg=self.colors["text"], anchor="e").pack(fill="x")
            tk.Label(card, text=label, font=(self.font_family, 8), bg=self.colors["surface"],
                     fg=self.colors["muted"], anchor="e").pack(fill="x")

        content = tk.Frame(window, bg=self.colors["background"])
        content.pack(fill="both", expand=True, padx=7, pady=3)
        content.grid_columnconfigure(0, weight=1)
        content.grid_rowconfigure(0, weight=3, minsize=105)
        content.grid_rowconfigure(1, weight=2, minsize=85)
        table_frame = tk.LabelFrame(content, text="فهرست تراکنش‌ها و نتیجه بررسی",
                                    font=(self.font_family, 9, "bold"),
                                    bg=self.colors["background"], fg=self.colors["text"],
                                    labelanchor="ne", padx=6, pady=4)
        table_frame.grid(row=0, column=0, sticky="nsew", pady=(0, 5))
        table_host = table_frame
        table_host.grid_rowconfigure(0, weight=1)
        table_host.grid_columnconfigure(0, weight=1)
        preview_style, _ = configure_kodkhoda_treeview(
            self.window, self.font_family, self.theme_name, style_prefix="BankReconciliationPreview")
        columns = ("date", "status", "amount", "direction", "reference", "description")
        tree = ttk.Treeview(table_host, columns=columns, displaycolumns=tuple(reversed(columns)),
                            show="headings", style=preview_style, height=16, selectmode="extended")
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        headings = {"date": "تاریخ", "status": "نتیجه", "amount": "مبلغ",
                    "direction": "جهت", "reference": "شماره پیگیری / سند", "description": "شرح کوتاه"}
        widths = {"date": 100, "status": 150, "amount": 140, "direction": 80,
                  "reference": 150, "description": max(250, width - 720)}
        for column in columns:
            tree.heading(column, text=headings[column], anchor="e")
            tree.column(column, width=widths[column], minwidth=75, anchor="e",
                        stretch=column == "description")
        ybar = ttk.Scrollbar(table_host, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=ybar.set)
        tree.grid(row=0, column=0, sticky="nsew")
        ybar.grid(row=0, column=1, sticky="ns")
        self._bind_reconciliation_tree_fit(tree)
        for tag, color in (("matched", "#16805D"), ("matched_manual", "#16805D"),
                           ("suggested", "#1769AA"), ("group_suggested", "#1769AA"),
                           ("review", "#986300"), ("duplicate_review", "#B42318"),
                           ("bank_only", "#B42318"), ("ledger_only", "#986300"),
                           ("reversal_suggested", "#986300")):
            tree.tag_configure(tag, foreground=color)
        self.recon_preview_tree = tree
        self.recon_tree = tree

        # Details are opened on demand by double-clicking a row; keep the result
        # page focused on the transaction list and preserve vertical space.
        self.recon_preview_detail = None
        tree.bind("<Double-1>", self._open_reconciliation_row_detail)

        actions = tk.Frame(window, bg=self.colors["background"])
        actions.pack(fill="x", padx=7, pady=(3, 6))
        self._pack_action_button(actions, "بستن", self._close_reconciliation_preview)
        self._pack_action_button(actions, "چاپ", lambda: self._export_tab_output("reconciliation", "print"))
        self._pack_action_button(actions, "ذخیره PDF", lambda: self._export_tab_output("reconciliation", "pdf"))
        self._pack_action_button(actions, "تطبیق دستی", self.manual_match_reconciliation_rows)
        self._pack_action_button(actions, "تأیید پیشنهاد", self.confirm_reconciliation_suggestion, primary=True)

        self._render_reconciliation_results()
        # Keep the preview non-modal. A row-detail window is opened as a
        # transient child and must not compete with a parent grab.
        window.lift()
        return window

    def _render_reconciliation_results(self):
        self.recon_tree.delete(*self.recon_tree.get_children())
        counts = {"matched": 0, "matched_manual": 0, "suggested": 0, "group_suggested": 0,
                  "reversal_suggested": 0, "reversal_link_confirmed": 0,
                  "review": 0, "duplicate_review": 0,
                  "bank_only": 0, "ledger_only": 0}
        status_titles = {
            "matched": "تطبیق خودکار", "matched_manual": "تطبیق تأییدشده",
            "suggested": "پیشنهاد تطبیق هوشمند", "group_suggested": "پیشنهاد تطبیق تجمیعی",
            "reversal_suggested": "پیشنهاد بررسی برگشت", "reversal_link_confirmed": "ارتباط برگشت تأییدشده",
            "duplicate_review": "تراکنش تکراری احتمالی",
            "review": "نیازمند بررسی دستی", "bank_only": "فقط در بانک",
            "ledger_only": "فقط در نرم‌افزار",
        }
        for index, item in enumerate(self.recon_results):
            status = item.get("status") or "review"
            counts[status] = counts.get(status, 0) + 1
            row = self._reconciliation_result_display(item)
            direction = "واریز" if row.get("direction") == "inflow" else "برداشت"
            operation_title = row.get("operation_title") or "عملیات نامشخص"
            if status == "review" and item.get("cross_account_candidates"):
                short_reason = "مبلغ مشابه در حساب دیگر یافت شد"
            elif status == "review" and item.get("candidate_count"):
                short_reason = "{} مورد مشابه".format(format_decimal_persian(item.get("candidate_count") or 0))
            elif status == "review":
                short_reason = "سند سازگار پیدا نشد"
            elif status == "duplicate_review":
                short_reason = "تکراری احتمالی"
            elif status == "group_suggested":
                short_reason = "تطبیق گروهی: {} به {} ردیف".format(
                    format_decimal_persian(row.get("group_bank_count") or 0),
                    format_decimal_persian(row.get("group_ledger_count") or 0))
            else:
                short_reason = self._reconciliation_status_title(status)
            description = "{} | {}".format(operation_title, short_reason)
            if item.get("match_score") is not None:
                description += " | {}٪".format(format_decimal_persian(item.get("match_score")))
            amount_display = format_decimal_persian(row.get("amount_minor") or 0)
            if row.get("amount_conversion_error"):
                amount_display = rtl_money_text(amount_display, "ریال") + " — تبدیل‌ناپذیر"
            compact_description = description if len(description) <= 155 else description[:152].rstrip() + "…"
            self.recon_tree.insert("", "end", iid=str(index), values=(
                _format_reconciliation_date(row.get("date")),
                status_titles.get(status, status),
                amount_display, direction,
                normalize_persian_display(row.get("reference") or ""), compact_description,
            ), tags=(status,))
        self.recon_summary_var.set(
            "پیشنهاد هوشمند {} | تجمیعی {} | برگشت {} | تأییدشده {} | نیازمند بررسی {} | تکراری {} | فقط بانک {} | فقط نرم‌افزار {}".format(
                format_decimal_persian(counts["suggested"]), format_decimal_persian(counts["group_suggested"]),
                format_decimal_persian(counts["reversal_suggested"]),
                format_decimal_persian(counts["matched"] + counts["matched_manual"] + counts["reversal_link_confirmed"]),
                format_decimal_persian(counts["review"]), format_decimal_persian(counts["duplicate_review"]),
                format_decimal_persian(counts["bank_only"]), format_decimal_persian(counts["ledger_only"])))
        if getattr(self, "recon_preview_tree", None) is not None:
            try:
                children = self.recon_preview_tree.get_children()
                if children:
                    selected = self.recon_preview_tree.selection()
                    if not selected:
                        self.recon_preview_tree.selection_set(children[0])
                    self._show_reconciliation_preview_detail()
            except tk.TclError:
                pass

    def _reconciliation_database_path(self):
        """Resolve accounting DB path without crossing the module-gated proxy.

        ModuleGatedServiceProxy intentionally hides database/connection
        attributes.  The application shell already passes the real per-user
        data directory, whose accounting database is accounting.sqlite3.
        """
        database = getattr(self.accounting_service, "database", None)
        database_path = str(getattr(database, "path", "") or "")
        if database_path and database_path != ":memory:":
            return database_path
        data_directory = str(getattr(self, "data_directory", "") or "")
        if data_directory:
            return os.path.join(data_directory, "accounting.sqlite3")
        return ""

    def _persist_latest_reconciliation_result(self):
        """Silently preserve the single latest result and user row decisions."""
        from rasme_kasebi_persian.core.bank_reconciliation import save_latest_reconciliation_result
        account_id = str(getattr(self, "recon_active_account_id", "") or
                         self.recon_account_labels.get(self.recon_account_var.get(), ""))
        if not account_id or not getattr(self, "recon_results", None):
            return None
        database_path = self._reconciliation_database_path()
        metadata = dict(getattr(self, "recon_statement_metadata", {}) or {})
        file_names = metadata.get("file_names") or metadata.get("source_files") or ()
        file_label = "؛ ".join(os.path.basename(str(path)) for path in file_names)
        if not file_label:
            file_label = str(metadata.get("file_name") or getattr(self, "recon_file_path", ""))
        return save_latest_reconciliation_result(
            database_path, account_id, file_label, self.recon_results, metadata,
            user_decisions=getattr(self, "recon_user_decisions", {}) or {},
        )

    def _apply_latest_reconciliation_result(self, result):
        """Restore the last check directly into the normal results page."""
        account_id = str(result.get("account_id") or "")
        self.recon_active_account_id = account_id
        account_label = next((label for label, value in self.recon_account_labels.items()
                              if str(value) == account_id), "")
        if account_label:
            self.recon_account_var.set(account_label)
        self.recon_results = list(result.get("results") or ())
        self.recon_statement_metadata = dict(result.get("statement_metadata") or {})
        self.recon_user_decisions = {
            int(key): value for key, value in (result.get("user_decisions") or {}).items()
            if str(key).isdigit() and value in ("مرتبط", "نامرتبط", "نیازمند پیگیری")
        }
        self.recon_file_path = result.get("file_name") or ""
        self.recon_file_paths = []
        if getattr(self, "recon_file_var", None) is not None:
            file_name = result.get("file_name") or ""
            self.recon_file_var.set(file_name or "آخرین بررسی")
        metadata = self.recon_statement_metadata
        if getattr(self, "recon_start_date_var", None) is not None:
            self.recon_start_date_var.set(metadata.get("user_selected_start_date_jalali") or "")
        if getattr(self, "recon_end_date_var", None) is not None:
            self.recon_end_date_var.set(metadata.get("user_selected_end_date_jalali") or "")
        self._render_reconciliation_results()
        if getattr(self, "recon_summary_var", None) is not None:
            self.recon_summary_var.set("نمایش آخرین بررسی انجام‌شده")
        # This is the same result-preview page used immediately after a new check.
        return self._open_reconciliation_preview()

    def show_latest_reconciliation_results(self):
        """Show the last check's result page directly, without a session workflow."""
        if not self._require_bank_reconciliation_module("view"):
            return False
        try:
            from rasme_kasebi_persian.core.bank_reconciliation import load_latest_reconciliation_result
            database_path = self._reconciliation_database_path()
            if not database_path:
                raise ValueError("مسیر پوشه اطلاعات برنامه برای بازیابی آخرین بررسی در دسترس نیست.")
            result = load_latest_reconciliation_result(database_path)
            if not result:
                messagebox.showinfo(
                    "مشاهده آخرین بررسی", "هنوز نتیجه‌ای برای مشاهده پیدا نشد.", parent=self.frame)
                return None
            return self._apply_latest_reconciliation_result(result)
        except Exception as exc:
            messagebox.showerror("مشاهده آخرین بررسی", str(exc), parent=self.frame)

    def confirm_reconciliation_suggestion(self):
        if not self._require_bank_reconciliation_module("write"):
            return False
        selected = self.recon_tree.selection()
        if len(selected) != 1:
            messagebox.showinfo("تأیید پیشنهاد هوشمند", "برای تأیید، دقیقاً یک پیشنهاد را انتخاب کنید.", parent=self.recon_preview_window or self.frame)
            return
        index = int(selected[0])
        try:
            from rasme_kasebi_persian.core.bank_reconciliation_intelligence import (
                approve_reconciliation_suggestion, save_bank_reconciliation_rule,
            )
            from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
            item = self.recon_results[index]
            operation = dict(item.get("operation") or {})
            self.recon_results = approve_reconciliation_suggestion(
                self.recon_results, index, reviewer_id=self.actor_user_id)
            try:
                from rasme_kasebi_persian.ui.audit_helpers import record_ui_audit
                record_ui_audit(self.frame, "مغایرت بانکی", "تأیید پیشنهاد تطبیق", "bank_reconciliation",
                                str(self.recon_active_account_id or ""),
                                summary={"result_index": index, "operation_code": operation.get("code") or ""})
            except Exception:
                pass
            self._render_reconciliation_results()
            self.recon_summary_var.set(self.recon_summary_var.get() + " | پیشنهاد تأیید شد")
            phrase = str(operation.get("matched_phrase") or "").strip()
            code = str(operation.get("code") or "")
            if phrase and code != "unknown" and ask_yes_no(
                    "یادگیری الگوی بانکی",
                    "آیا عبارت «{}» از این بانک به‌عنوان الگوی تأییدشده برای «{}» ذخیره شود؟".format(
                        phrase, operation.get("title") or "نوع عملیات"), parent=self.recon_preview_window or self.frame):
                account_id = self.recon_account_labels.get(self.recon_account_var.get(), "")
                account = next((row for row in self.bank_accounts if str(row.get("id") or "") == account_id), {})
                database_path = getattr(getattr(self.accounting_service, "database", None), "path", "")
                save_bank_reconciliation_rule(
                    database_path, account.get("bank_name") or "",
                    account.get("account_number") or account.get("sheba") or "",
                    phrase, code, data_directory=getattr(self, "data_directory", ""),
                )
                self.recon_summary_var.set(self.recon_summary_var.get() + " | الگوی اختصاصی بانک ذخیره شد")
            try:
                self._persist_latest_reconciliation_result()
            except Exception:
                pass
        except Exception as exc:
            messagebox.showwarning("تأیید پیشنهاد هوشمند", str(exc), parent=self.recon_preview_window or self.frame)

    def manage_bank_matching_rules(self):
        if not self._require_bank_reconciliation_module("write"):
            return False
        from rasme_kasebi_persian.core.bank_reconciliation_intelligence import (
            BANK_OPERATION_TITLES, load_bank_reconciliation_rules,
            save_bank_reconciliation_rule, delete_bank_reconciliation_rule,
            get_default_bank_reconciliation_rules,
        )
        from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
        account_id = self.recon_account_labels.get(self.recon_account_var.get(), "")
        account = next((row for row in self.bank_accounts if str(row.get("id") or "") == account_id), None)
        if not account:
            messagebox.showwarning("الگوهای بانکی", "ابتدا حساب بانکی موردنظر را انتخاب کنید.", parent=self.frame)
            return
        database_path = getattr(getattr(self.accounting_service, "database", None), "path", "")
        bank_name = account.get("bank_name") or ""
        account_number = account.get("account_number") or account.get("sheba") or ""
        if not bank_name:
            messagebox.showwarning("الگوهای بانکی", "نام بانک برای حساب انتخاب‌شده ثبت نشده است.", parent=self.frame)
            return
        data_directory = getattr(self, "data_directory", "")
        rules = load_bank_reconciliation_rules(database_path, bank_name, account_number,
                                              data_directory=data_directory)
        default_rules = get_default_bank_reconciliation_rules(include_identifiers=True)

        top = tk.Toplevel(self.window)
        top.title("مدیریت الگوهای بانکی — {}".format(bank_name))
        top.transient(self.window)
        top.geometry("980x650")
        top.minsize(820, 540)
        fit_toplevel_to_screen(top, 980, 650, min_width=700, min_height=420)
        top.configure(bg=self.colors["background"])
        top.grab_set()
        tk.Label(
            top,
            text=("الگوهای پیش‌فرض نرم‌افزار برای همه بانک‌ها و حساب‌ها فعال‌اند. "
                  "الگوهای اختصاصی در پوشه دائمی اطلاعات برنامه ذخیره می‌شوند و همراه پشتیبان باقی می‌مانند."),
            font=(self.font_family, 9), bg=self.colors["background"], fg=self.colors["muted"],
            anchor="e", justify="right", wraplength=940,
        ).pack(fill="x", padx=12, pady=(10, 5))

        patterns_style = ttk.Style(top)
        patterns_style_name = "BankPatternsRTL.TNotebook"
        patterns_style.configure(patterns_style_name, tabposition="ne", padding=(2, 2),
                                 background=self.colors["background"])
        patterns_style.configure("BankPatternsRTL.TNotebook.Tab", anchor="e", justify="right",
                                 padding=(14, 8), font=(self.font_family, 9, "bold"),
                                 background=self.colors["surface"], foreground=self.colors["text"])
        patterns_style.map("BankPatternsRTL.TNotebook.Tab",
                           background=[("selected", "#CFE8E6"), ("active", "#DCEAF2"),
                                       ("!selected", self.colors["surface"])],
                           foreground=[("selected", "#073B44"), ("!selected", self.colors["text"])])
        notebook = ttk.Notebook(top, style=patterns_style_name)
        notebook.pack(fill="both", expand=True, padx=10, pady=6)
        defaults_tab = tk.Frame(notebook, bg=self.colors["background"])
        custom_tab = tk.Frame(notebook, bg=self.colors["background"])
        # Put the bank-specific tab first and open it by default.
        notebook.add(custom_tab, text="الگوهای اختصاصی این بانک")
        notebook.add(defaults_tab, text="الگوهای پیش‌فرض نرم‌افزار")
        notebook.select(custom_tab)

        # Built-in catalog: read-only, global defaults. Ambiguous phrases and
        # identifier labels are explicitly shown as such rather than classified.
        default_search_var = tk.StringVar(value="")
        default_toolbar = tk.Frame(defaults_tab, bg=self.colors["background"])
        default_toolbar.pack(fill="x", padx=8, pady=(8, 4))
        tk.Label(default_toolbar, text="جست‌وجو در الگوها", font=(self.font_family, 9),
                 bg=self.colors["background"], fg=self.colors["text"]).pack(side="right", padx=4)
        default_search_entry = ttk.Entry(default_toolbar, textvariable=default_search_var,
                                         justify="right", font=(self.font_family, 9))
        default_search_entry.pack(side="right", fill="x", expand=True, padx=4, ipady=3)
        default_count_var = tk.StringVar(value="")
        tk.Label(default_toolbar, textvariable=default_count_var, font=(self.font_family, 8),
                 bg=self.colors["background"], fg=self.colors["muted"]).pack(side="left", padx=4)

        default_columns = ("phrase", "group", "operation")
        default_tree = ttk.Treeview(defaults_tab, columns=default_columns,
                                    displaycolumns=("operation", "group", "phrase"),
                                    show="headings", height=22, selectmode="browse")
        configure_kodkhoda_tree_rows(default_tree, self.theme_name)
        default_tree.heading("phrase", text="عبارت یا کلیدواژه بانکی", anchor="e")
        default_tree.heading("group", text="گروه الگو", anchor="e")
        default_tree.heading("operation", text="تفسیر در نرم‌افزار", anchor="e")
        default_tree.column("phrase", width=360, anchor="e")
        default_tree.column("group", width=280, anchor="e")
        default_tree.column("operation", width=250, anchor="e")
        default_y = ttk.Scrollbar(defaults_tab, orient="vertical", command=default_tree.yview)
        default_tree.configure(yscrollcommand=default_y.set)
        default_tree.pack(side="top", fill="both", expand=True, padx=(8, 0), pady=(2, 0))
        default_y.pack(side="right", fill="y", padx=(0, 8))
        make_treeview_responsive(default_tree, {"phrase": 360, "group": 280, "operation": 250}, min_width=64)

        form = tk.Frame(custom_tab, bg=self.colors["background"])
        form.pack(fill="x", padx=10, pady=8)
        phrase_var = tk.StringVar(value="")
        operation_title_to_code = {title: code for code, title in BANK_OPERATION_TITLES.items()
                                   if code not in ("unknown", "other_deposit", "other_withdrawal")}
        operation_titles = list(operation_title_to_code.keys())
        operation_var = tk.StringVar(value=operation_titles[0] if operation_titles else "")
        rule_id_var = tk.StringVar(value="")
        tk.Label(form, text="عبارت بانکی", font=(self.font_family, 9), bg=self.colors["background"],
                 fg=self.colors["text"]).grid(row=0, column=3, padx=4, sticky="e")
        phrase_entry = ttk.Entry(form, textvariable=phrase_var, justify="right", font=(self.font_family, 9))
        phrase_entry.grid(row=0, column=1, columnspan=2, sticky="ew", padx=4, ipady=3)
        tk.Label(form, text="نوع عملیات", font=(self.font_family, 9), bg=self.colors["background"],
                 fg=self.colors["text"]).grid(row=1, column=3, padx=4, sticky="e")
        operation_combo = ttk.Combobox(form, textvariable=operation_var, values=operation_titles,
                                       state="readonly", justify="right", font=(self.font_family, 9))
        operation_combo.grid(row=1, column=1, columnspan=2, sticky="ew", padx=4, pady=4)
        form.grid_columnconfigure(1, weight=1); form.grid_columnconfigure(2, weight=1)

        columns = ("phrase", "operation")
        tree = ttk.Treeview(custom_tab, columns=columns, displaycolumns=("operation", "phrase"),
                            show="headings", height=18, selectmode="browse")
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        tree.heading("phrase", text="عبارت در شرح بانک", anchor="e")
        tree.heading("operation", text="عنوان استاندارد", anchor="e")
        tree.column("phrase", width=470, anchor="e")
        tree.column("operation", width=330, anchor="e")
        tree.pack(fill="both", expand=True, padx=10, pady=6)

        def refresh(selected_id=""):
            for node in tree.get_children():
                tree.delete(node)
            for rule in rules:
                title = BANK_OPERATION_TITLES.get(rule.get("operation_code"), rule.get("operation_code"))
                scope = "اختصاصی حساب" if rule.get("account_number") else "مشترک بانک"
                tree.insert("", "end", iid=str(rule.get("id") or ""),
                            values=(rule.get("phrase") or "", "{} — {}".format(title, scope)))
            if selected_id and tree.exists(selected_id):
                tree.selection_set(selected_id); tree.focus(selected_id)

        def refresh_defaults(*_args):
            query = str(default_search_var.get() or "").strip().casefold()
            for node in default_tree.get_children():
                default_tree.delete(node)
            visible = 0
            for rule in default_rules:
                haystack = " ".join((str(rule.get("phrase") or ""),
                                     str(rule.get("group_title") or ""),
                                     str(rule.get("operation_title") or ""))).casefold()
                if query and query not in haystack:
                    continue
                if rule.get("identifier_pattern"):
                    operation = "کلیدواژه استخراج شناسه"
                elif rule.get("ambiguous"):
                    operation = "نامشخص — بررسی دستی"
                else:
                    operation = str(rule.get("operation_title") or "")
                default_tree.insert("", "end", iid=str(rule.get("id") or ""),
                                    values=(rule.get("phrase") or "", rule.get("group_title") or "", operation))
                visible += 1
            default_count_var.set("{} از {} الگو".format(visible, len(default_rules)))

        def use_selected_default():
            selected = default_tree.selection()
            if not selected:
                messagebox.showinfo("الگوهای پیش‌فرض", "ابتدا یک الگو را انتخاب کنید.", parent=top)
                return
            item = next((row for row in default_rules if str(row.get("id") or "") == selected[0]), None)
            if not item:
                return
            if item.get("ambiguous") or item.get("identifier_pattern") or item.get("operation_code") == "unknown":
                messagebox.showinfo("الگوهای پیش‌فرض",
                                    "این عبارت برای تعیین نوع عملیات به‌تنهایی کافی نیست و نباید به قاعده قطعی تبدیل شود.",
                                    parent=top)
                return
            phrase_var.set(str(item.get("phrase") or ""))
            operation_var.set(str(item.get("operation_title") or ""))
            rule_id_var.set("")
            notebook.select(custom_tab)
            phrase_entry.focus_set()

        def select_rule(_event=None):
            selected = tree.selection()
            if not selected:
                return
            rule = next((row for row in rules if str(row.get("id") or "") == selected[0]), None)
            if not rule:
                return
            rule_id_var.set(str(rule.get("id") or ""))
            phrase_var.set(str(rule.get("phrase") or ""))
            operation_var.set(BANK_OPERATION_TITLES.get(rule.get("operation_code"), ""))

        def save_rule():
            try:
                code = operation_title_to_code.get(operation_var.get(), "")
                saved = save_bank_reconciliation_rule(database_path, bank_name, account_number,
                                                      phrase_var.get(), code, rule_id=rule_id_var.get(),
                                                      data_directory=data_directory)
                current = next((i for i, row in enumerate(rules) if row.get("id") == saved["id"]), None)
                if current is None:
                    rules.append(saved)
                else:
                    rules[current] = saved
                rule_id_var.set(saved["id"]); refresh(saved["id"])
                messagebox.showinfo("الگوهای بانکی", "الگوی بانکی در پوشه دائمی اطلاعات برنامه ذخیره شد.", parent=top)
            except Exception as exc:
                messagebox.showwarning("الگوهای بانکی", str(exc), parent=top)

        def delete_rule():
            selected = tree.selection()
            if not selected:
                messagebox.showinfo("الگوهای بانکی", "ابتدا یک الگوی اختصاصی را انتخاب کنید.", parent=top)
                return
            if not ask_yes_no("حذف الگو", "الگوی انتخاب‌شده حذف شود؟", parent=top):
                return
            identifier = selected[0]
            if delete_bank_reconciliation_rule(database_path, identifier, data_directory=data_directory):
                rules[:] = [row for row in rules if str(row.get("id") or "") != identifier]
                phrase_var.set(""); rule_id_var.set(""); refresh()

        tree.bind("<<TreeviewSelect>>", select_rule)
        default_search_var.trace_add("write", refresh_defaults)
        default_buttons = tk.Frame(defaults_tab, bg=self.colors["background"])
        default_buttons.pack(fill="x", padx=8, pady=(2, 8))
        build_kodkhoda_button(default_buttons, "استفاده برای این بانک", use_selected_default,
                              self.font_family, self.theme_name).pack(side="right", padx=3)
        tk.Label(default_buttons, text="الگوهای پیش‌فرض برای همه حساب‌ها فعال‌اند؛ این دکمه فقط نسخه اختصاصی برای این بانک می‌سازد.",
                 font=(self.font_family, 8), bg=self.colors["background"],
                 fg=self.colors["muted"], anchor="e").pack(side="right", padx=8)

        buttons = tk.Frame(top, bg=self.colors["background"])
        buttons.pack(fill="x", padx=12, pady=(4, 12))
        build_kodkhoda_button(buttons, "ذخیره / ویرایش الگو", save_rule,
                              self.font_family, self.theme_name, primary=True).pack(side="right", padx=3)
        build_kodkhoda_button(buttons, "حذف الگو", delete_rule,
                              self.font_family, self.theme_name).pack(side="right", padx=3)
        build_kodkhoda_button(buttons, "الگوی جدید", lambda: (phrase_var.set(""), rule_id_var.set(""), tree.selection_remove(tree.selection())),
                              self.font_family, self.theme_name).pack(side="right", padx=3)
        build_kodkhoda_button(buttons, "بستن", top.destroy,
                              self.font_family, self.theme_name).pack(side="left", padx=3)
        refresh(); refresh_defaults()

    @staticmethod
    def _remap_reconciliation_decisions_after_manual_match(decisions, first_index, second_index):
        """Keep saved row decisions attached to their rows after a manual match.

        ``manually_match`` merges two result rows and removes the lower index,
        shifting every later result one place to the left. Decisions keyed by
        numeric row index must undergo the same mapping or a later save could
        attach an old decision to the wrong bank movement.
        """
        low, high = sorted((int(first_index), int(second_index)))
        remapped = {}
        for raw_index, value in dict(decisions or {}).items():
            try:
                index = int(raw_index)
            except (TypeError, ValueError):
                continue
            if index < 0 or index in (low, high):
                continue
            new_index = index if index < low else index - 1
            remapped[new_index] = value
        # A manual match is an explicit user decision that the pair is related.
        remapped[high - 1] = "مرتبط"
        return remapped

    def manual_match_reconciliation_rows(self):
        if not self._require_bank_reconciliation_module("write"):
            return False
        selected = self.recon_tree.selection()
        parent = getattr(self, "recon_preview_window", None) or self.frame
        if len(selected) != 2:
            messagebox.showinfo("تطبیق دستی", "برای تطبیق دستی دقیقاً دو ردیف انتخاب کنید: یکی از بانک و دیگری از نرم‌افزار.", parent=parent)
            return
        try:
            from rasme_kasebi_persian.core.bank_reconciliation import manually_match
            first_index, second_index = int(selected[0]), int(selected[1])
            updated_decisions = self._remap_reconciliation_decisions_after_manual_match(
                getattr(self, "recon_user_decisions", {}) or {}, first_index, second_index,
            )
            self.recon_results = manually_match(self.recon_results, first_index, second_index)
            self.recon_user_decisions = updated_decisions
            self._render_reconciliation_results()
            try:
                from rasme_kasebi_persian.ui.audit_helpers import record_ui_audit
                record_ui_audit(self.frame, "مغایرت بانکی", "تطبیق دستی", "bank_reconciliation",
                                str(self.recon_active_account_id or ""),
                                summary={"selected_rows": [str(selected[0]), str(selected[1])]})
            except Exception:
                pass
            self._persist_latest_reconciliation_result()
            self.recon_summary_var.set(self.recon_summary_var.get() + " | تطبیق دستی ثبت شد")
        except Exception as exc:
            messagebox.showwarning("تطبیق دستی", str(exc), parent=parent)

    def _build_cheque_activity_tab(self):
        hint = tk.Label(
            self.cheques_tab,
            text="وضعیت چک‌های مرتبط با هر حساب بانکی؛ رویدادها از دفتر چک خوانده می‌شوند و جمع موجودی بانک را دوباره تغییر نمی‌دهند.",
            font=(self.font_family, 8), bg=self.colors["background"],
            fg=self.colors["muted"], anchor="e", justify="right", wraplength=1100,
        )
        hint.pack(fill="x", padx=10, pady=(5, 6))
        filters = build_kodkhoda_section(
            self.cheques_tab, "فیلترهای پیگیری چک", self.font_family, self.theme_name, padx=8, pady=4,
        )
        body = filters.content
        for column in range(8):
            body.grid_columnconfigure(column, weight=1 if column in (0, 2, 4, 6) else 0)

        self.cheque_account_var = tk.StringVar(value="همه حساب‌های بانکی")
        account_choices = ("همه حساب‌های بانکی",) + tuple(self.account_labels.keys())
        self.cheque_account_combo = ttk.Combobox(
            body, textvariable=self.cheque_account_var, values=account_choices,
            state="readonly", justify="right", font=(self.font_family, 9),
        )
        self.cheque_account_combo.grid(row=0, column=4, columnspan=3, sticky="ew", padx=4, pady=4, ipady=3)
        configure_rtl_combobox(self.cheque_account_combo, self.font_family, 9, self.theme_name, self.colors)
        build_rtl_field_caption(
            body, "حساب بانکی", self.font_family, 9, self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=7, sticky="e", padx=4, pady=4)

        self.cheque_status_var = tk.StringVar(value="همه وضعیت‌ها")
        self.cheque_status_options = {
            "همه وضعیت‌ها": "all",
            "در جریان وصول": "in_clearing",
            "وصول‌شده بانکی": "collected_bank",
            "وصول نقدی‌شده": "collected_cash",
            "برگشت‌خورده": "returned",
            "چک صادرشده": "issued",
            "چک پاس‌شده": "issued_pass",
            "چک‌های تحویل‌شده به بانک": "deposited",
        }
        self.cheque_status_combo = ttk.Combobox(
            body, textvariable=self.cheque_status_var,
            values=tuple(self.cheque_status_options.keys()), state="readonly",
            justify="right", font=(self.font_family, 9),
        )
        self.cheque_status_combo.grid(row=0, column=0, columnspan=3, sticky="ew", padx=4, pady=4, ipady=3)
        configure_rtl_combobox(self.cheque_status_combo, self.font_family, 9, self.theme_name, self.colors)
        build_rtl_field_caption(
            body, "وضعیت چک", self.font_family, 9, self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=3, sticky="e", padx=4, pady=4)

        self.cheque_direction_var = tk.StringVar(value="همه انواع")
        self.cheque_direction_options = {"همه انواع": "all", "چک دریافتی": "received", "چک پرداختی": "issued"}
        self.cheque_direction_combo = ttk.Combobox(
            body, textvariable=self.cheque_direction_var,
            values=tuple(self.cheque_direction_options.keys()), state="readonly",
            justify="right", font=(self.font_family, 9),
        )
        self.cheque_direction_combo.grid(row=1, column=4, columnspan=3, sticky="ew", padx=4, pady=4, ipady=3)
        configure_rtl_combobox(self.cheque_direction_combo, self.font_family, 9, self.theme_name, self.colors)
        build_rtl_field_caption(
            body, "نوع چک", self.font_family, 9, self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=1, column=7, sticky="e", padx=4, pady=4)

        self.cheque_search_var = tk.StringVar(value="")
        self.cheque_search_entry = ttk.Entry(
            body, textvariable=self.cheque_search_var, justify="right", font=(self.font_family, 9),
        )
        self.cheque_search_entry.grid(row=1, column=0, columnspan=3, sticky="ew", padx=4, pady=4, ipady=3)
        build_rtl_field_caption(
            body, "جست‌وجو در شماره چک، شخص و پیگیری", self.font_family, 9,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=1, column=3, sticky="e", padx=4, pady=4)

        self.cheque_start_var = tk.StringVar(value="")
        self.cheque_end_var = tk.StringVar(value="")
        self.cheque_start_controls = tk.Frame(body, bg=self.colors["surface"])
        self.cheque_start_controls.grid(row=2, column=4, columnspan=3, sticky="ew", padx=4, pady=4)
        self.cheque_start_entry = ttk.Entry(
            self.cheque_start_controls, textvariable=self.cheque_start_var,
            justify="right", font=(self.font_family, 9),
        )
        self.cheque_start_entry.pack(side="right", fill="x", expand=True, padx=(0, 3), ipady=3)
        self.cheque_start_button = build_kodkhoda_button(
            self.cheque_start_controls, "انتخاب", lambda: JalaliCalendarPopup(
                self.frame, self.cheque_start_var.get(), on_select=self.cheque_start_var.set,
                font_family=self.font_family, theme_name=self.theme_name,
            ), self.font_family, self.theme_name,
        )
        self.cheque_start_button.pack(side="left", padx=(3, 0))
        build_rtl_field_caption(
            body, "از تاریخ شمسی", self.font_family, 9, self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=2, column=7, sticky="e", padx=4, pady=4)

        self.cheque_end_controls = tk.Frame(body, bg=self.colors["surface"])
        self.cheque_end_controls.grid(row=2, column=0, columnspan=3, sticky="ew", padx=4, pady=4)
        self.cheque_end_entry = ttk.Entry(
            self.cheque_end_controls, textvariable=self.cheque_end_var,
            justify="right", font=(self.font_family, 9),
        )
        self.cheque_end_entry.pack(side="right", fill="x", expand=True, padx=(0, 3), ipady=3)
        self.cheque_end_button = build_kodkhoda_button(
            self.cheque_end_controls, "انتخاب", lambda: JalaliCalendarPopup(
                self.frame, self.cheque_end_var.get(), on_select=self.cheque_end_var.set,
                font_family=self.font_family, theme_name=self.theme_name,
            ), self.font_family, self.theme_name,
        )
        self.cheque_end_button.pack(side="left", padx=(3, 0))
        build_rtl_field_caption(
            body, "تا تاریخ شمسی", self.font_family, 9, self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=2, column=3, sticky="e", padx=4, pady=4)

        self.cheque_count_var = tk.StringVar(value="")
        tk.Label(
            self.cheques_tab, textvariable=self.cheque_count_var, font=(self.font_family, 8),
            bg=self.colors["background"], fg=self.colors["muted"], anchor="e",
        ).pack(fill="x", padx=10, pady=(1, 0))
        actions = tk.Frame(self.cheques_tab, bg=self.colors["background"])
        self.cheque_action_row = actions
        actions.pack(fill="x", padx=10, pady=(2, 5))
        self._pack_action_button(actions, "اعمال فیلتر", self.refresh_cheque_activity, primary=True)
        self._pack_action_button(actions, "پاک کردن فیلترها", self.clear_cheque_filters)
        self._pack_action_button(actions, "بستن", self.close)
        self._build_tab_output_toolbar(actions, "cheques")

        table_frame = tk.Frame(self.cheques_tab, bg=self.colors["background"])
        self.cheque_activity_table_frame = table_frame
        table_frame.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        tree_style, _tree_colors = configure_kodkhoda_treeview(
            self.cheques_tab, self.font_family, self.theme_name, style_prefix="BankChequeActivity",
        )
        columns = (
            "date", "account", "direction", "cheque_no", "party",
            "issue_date", "due_date", "status", "amount", "reference", "description",
        )
        # Logical order is Persian RTL: date/account first, then the person and
        # cheque dates, followed by cheque number, status and amount.
        visible_columns = (
            "date", "account", "party", "issue_date", "due_date",
            "cheque_no", "status", "amount",
        )
        display_columns = tuple(reversed(visible_columns))
        self.cheque_activity_tree = ttk.Treeview(
            table_frame, columns=columns, displaycolumns=display_columns,
            show="headings", style=tree_style, height=12,
        )
        headings = {
            "date": "تاریخ رویداد", "account": "حساب بانکی", "direction": "نوع چک",
            "cheque_no": "شماره چک", "party": "پرداخت‌کننده / دریافت‌کننده",
            "issue_date": "تاریخ صدور", "due_date": "تاریخ سررسید",
            "status": "وضعیت", "amount": "مبلغ",
            "reference": "شماره پیگیری", "description": "شرح رویداد",
        }
        widths = {
            "date": 105, "account": 160, "direction": 90, "cheque_no": 110,
            "party": 190, "issue_date": 105, "due_date": 105,
            "status": 150, "amount": 120, "reference": 115, "description": 230,
        }
        for column in columns:
            self.cheque_activity_tree.heading(column, text=headings[column], anchor="e")
            self.cheque_activity_tree.column(
                column, width=widths[column], minwidth=70, anchor="e",
                stretch=column == "description",
            )
        yscroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.cheque_activity_tree.yview)
        self.cheque_activity_tree.configure(yscrollcommand=yscroll.set)
        # Use explicit relative placement for the table viewport. On some
        # older Tk/Windows builds, both pack and grid may retain a stale
        # requested width after the notebook tab is remapped: the scrollbar
        # then appears around the middle while the visible cells stay at the
        # far edge. place() binds both widgets to the entire current viewport.
        yscroll.place(relx=1.0, x=-15, y=0, relheight=1.0, width=15)
        self.cheque_activity_tree.place(x=0, y=0, relwidth=1.0, width=-15, relheight=1.0)
        # Size only the eight visible columns. The person column absorbs any
        # remaining space; the first logical field (event date) stays at the
        # far right and every heading/cell remains right-aligned for Persian RTL.
        make_treeview_responsive(
            self.cheque_activity_tree,
            {key: widths[key] for key in display_columns},
            min_width=72, fill_column="party", visible_columns=display_columns,
            # Keep all intended columns even when Tk first reports a near-zero
            # width while a notebook page is being created or switched.
            hide_overflow=False,
        )
        # Reuse the same cheque lifecycle palette as the cheque operations
        # picker/register, and install the shared full horizontal/vertical grid.
        configure_kodkhoda_tree_rows(self.cheque_activity_tree, self.theme_name)
        configure_cheque_status_tags(self.cheque_activity_tree, _tree_colors)
        self.cheque_activity_tree.bind("<Double-1>", self._open_cheque_activity_detail)
        self.cheque_activity_tree.bind("<Map>", self._schedule_cheque_tree_layout, add="+")
        self.cheque_activity_tree.bind("<Configure>", self._schedule_cheque_tree_layout, add="+")
        table_frame.bind("<Map>", self._schedule_cheque_tree_layout, add="+")
        table_frame.bind("<Configure>", self._schedule_cheque_tree_layout, add="+")
        self.cheque_account_combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh_cheque_activity())
        self.cheque_status_combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh_cheque_activity())
        self.cheque_direction_combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh_cheque_activity())
        self.cheque_search_entry.bind("<Return>", lambda _event: self.refresh_cheque_activity())
        if self.cheque_service is None:
            self.cheque_count_var.set("دفتر چک در این اجرا در دسترس نیست؛ گزارش بانک فقط گردش دفترکل را نمایش می‌دهد.")
            for widget in (self.cheque_account_combo, self.cheque_status_combo, self.cheque_direction_combo,
                           self.cheque_search_entry, self.cheque_start_entry, self.cheque_end_entry):
                widget.configure(state="disabled")
        else:
            self.refresh_cheque_activity()

    def _selected_cheque_account_ids(self):
        selected = self.cheque_account_var.get()
        if selected == "همه حساب‌های بانکی":
            return [str(item.get("id") or "") for item in self.bank_accounts if item.get("id")]
        account_id = self.account_labels.get(selected, "")
        return [account_id] if account_id else []

    @staticmethod
    def _cheque_event_matches_status(event, status_filter):
        kind = str(event.get("event_kind") or "")
        title = str(event.get("event_title") or "")
        status = str(event.get("status") or "")
        if status_filter == "all":
            return True
        if status_filter == "in_clearing":
            return kind == "deposit" and status == "in_clearing"
        if status_filter == "collected_bank":
            return kind == "settlement" and ("بانکی" in title or "در بانک" in title)
        if status_filter == "collected_cash":
            return kind == "settlement" and "نقدی" in title
        if status_filter == "returned":
            return kind == "return"
        if status_filter == "issued":
            return kind == "issued"
        if status_filter == "issued_pass":
            return kind == "issued_pass"
        if status_filter == "deposited":
            return kind == "deposit"
        return True

    def _open_cheque_activity_detail(self, event=None):
        """Show all cheque activity fields while keeping the main list compact."""
        tree = getattr(self, "cheque_activity_tree", None)
        if tree is None:
            return "break"
        row_id = tree.identify_row(event.y) if event is not None else ""
        if row_id:
            tree.selection_set(row_id)
            tree.focus(row_id)
        selected = tree.selection()
        if len(selected) != 1:
            return "break"
        values = tree.item(selected[0], "values")
        labels = (
            "تاریخ رویداد", "حساب بانکی", "نوع چک", "شماره چک",
            "نام شخص پرداخت‌کننده / دریافت‌کننده", "تاریخ صدور",
            "تاریخ سررسید", "وضعیت", "مبلغ", "شماره پیگیری", "شرح رویداد",
        )
        lines = ["{}  {}".format(label, normalize_persian_display(str(values[index] if index < len(values) else "—") or "—"))
                 for index, label in enumerate(labels)]
        detail = tk.Toplevel(self.window)
        detail.title("جزئیات کامل رویداد چک")
        sw, sh = detail.winfo_screenwidth(), detail.winfo_screenheight()
        width, height = min(680, max(420, sw - 40)), min(520, max(320, sh - 60))
        detail.geometry("{}x{}+{}+{}".format(width, height, max(0, (sw-width)//2), max(0, (sh-height)//2)))
        detail.minsize(min(420, width), min(300, height))
        detail.transient(self.window)
        detail.configure(bg=self.colors["background"])
        from tkinter.scrolledtext import ScrolledText
        body = ScrolledText(detail, wrap="word", font=(self.font_family, 10),
                            bg=self.colors["surface"], fg=self.colors["text"], padx=12, pady=10)
        body.pack(fill="both", expand=True, padx=10, pady=10)
        body.insert("1.0", rtl_isolated_text_run("\n\n".join(lines)))
        body.configure(state="disabled")
        actions = tk.Frame(detail, bg=self.colors["background"])
        actions.pack(fill="x", padx=10, pady=(0, 10))
        self._pack_action_button(actions, "بستن", detail.destroy)
        detail.grab_set()
        detail.lift()
        return "break"

    def refresh_cheque_activity(self):
        """Reload bank-linked cheque history without blocking Tk on file databases."""
        if self.cheque_service is None or not hasattr(self, "cheque_activity_tree"):
            return
        try:
            start_iso = _parse_jalali(self.cheque_start_var.get()) if self.cheque_start_var.get().strip() else ""
            end_iso = _parse_jalali(self.cheque_end_var.get()) if self.cheque_end_var.get().strip() else ""
            if start_iso and end_iso and start_iso > end_iso:
                raise ValueError("ابتدای بازه نباید بعد از انتهای آن باشد.")
            account_ids = tuple(dict.fromkeys(self._selected_cheque_account_ids()))
            accounts = {str(item.get("id") or ""): dict(item) for item in self.bank_accounts}
            status_filter = self.cheque_status_options.get(self.cheque_status_var.get(), "all")
            direction_filter = self.cheque_direction_options.get(self.cheque_direction_var.get(), "all")
            search = to_standard_digits(self.cheque_search_var.get()).strip().casefold()

            # Supersede both any pending UI rendering and any background read.
            self._cheque_render_generation += 1
            generation = self._cheque_render_generation
            old_render_job = getattr(self, "_cheque_render_job", None)
            if old_render_job is not None:
                try:
                    self.cheque_activity_tree.after_cancel(old_render_job)
                except tk.TclError:
                    pass
            self._cheque_render_job = None
            old_cancel = getattr(self, "_cheque_activity_load_cancel_event", None)
            if old_cancel is not None:
                old_cancel.set()
            cancel_event = threading.Event()
            self._cheque_activity_load_cancel_event = cancel_event
            old_poll = getattr(self, "_cheque_activity_load_poll_job", None)
            if old_poll is not None:
                try:
                    self.window.after_cancel(old_poll)
                except tk.TclError:
                    pass
            self._cheque_activity_load_poll_job = None

            self.cheque_activity_tree.delete(*self.cheque_activity_tree.get_children())
            logical_cache = getattr(self.cheque_activity_tree, "_kodkhoda_logical_values", None)
            if isinstance(logical_cache, dict):
                logical_cache.clear()
            self._cheque_render_rows = []
            self._cheque_render_index = 0

            if not account_ids:
                self.cheque_count_var.set("تعداد رویدادهای منطبق: ۰")
                return

            self.cheque_count_var.set("در حال بارگذاری سوابق چک؛ لطفاً چند لحظه صبر کنید…")
            database_path = str(getattr(getattr(self.cheque_service, "database", None), "path", "") or "")
            worker_args = (
                generation, database_path, account_ids, accounts, start_iso, end_iso,
                status_filter, direction_filter, search, self.currency_code,
                self.currency_title, cancel_event,
            )
            # The deployed application uses a file-backed database. A separate
            # read-only SQLite connection lets the Tk thread continue to process
            # input while years of cheque history are fetched, filtered and sorted.
            if database_path and database_path != ":memory:" and os.path.isfile(database_path):
                thread = threading.Thread(
                    target=self._load_cheque_activity_worker,
                    args=worker_args, name="rasme-cheque-activity-reader", daemon=True,
                )
                self._cheque_activity_load_thread = thread
                thread.start()
                try:
                    poll_job = self.window.after(
                        50, lambda current_generation=generation, current_cancel=cancel_event:
                        self._poll_cheque_activity_load(current_generation, current_cancel),
                    )
                    if poll_job is None:
                        raise RuntimeError("زمان‌بندی بررسی سابقهٔ چک نتیجه‌ای برنگرداند.")
                    self._cheque_activity_load_poll_job = poll_job
                except Exception as exc:
                    self._abort_cheque_activity_load_poll(generation, cancel_event, exc)
                return

            # In-memory/test services do not have a second independently
            # addressable SQLite file, so keep their deterministic fallback.
            rendered_rows = self._build_cheque_activity_rows(
                self.cheque_service, account_ids, accounts, start_iso, end_iso,
                status_filter, direction_filter, search, self.currency_code,
                self.currency_title, cancel_event,
            )
            self._accept_cheque_activity_rows(generation, rendered_rows)
        except Exception as exc:
            # If setup failed after creating a request token (for example the
            # worker started but Tk could not schedule its first poll), cancel
            # that exact load so it does not continue without a result consumer.
            cancel_event = locals().get("cancel_event")
            generation = locals().get("generation")
            if cancel_event is not None and generation is not None:
                self._abort_cheque_activity_load_poll(generation, cancel_event, exc)
            elif not getattr(self, "_disposed", False):
                try:
                    messagebox.showerror("فیلتر پیگیری چک", str(exc), parent=self.frame)
                except Exception:
                    pass

    def _load_cheque_activity_worker(
            self, generation, database_path, account_ids, accounts, start_iso, end_iso,
            status_filter, direction_filter, search, currency_code, currency_title, cancel_event):
        """Read cheque history without publishing results for cancelled/stale requests."""
        connection = None

        def request_is_current():
            return (
                not getattr(self, "_disposed", False)
                and cancel_event is not None
                and not cancel_event.is_set()
                and generation == getattr(self, "_cheque_render_generation", -1)
                and cancel_event is getattr(self, "_cheque_activity_load_cancel_event", None)
            )

        try:
            # Avoid opening a database connection if the user already replaced
            # this request while its worker was waiting to run.
            if not request_is_current():
                return
            uri = Path(database_path).resolve().as_uri() + "?mode=ro"
            connection = sqlite3.connect(uri, uri=True, timeout=20)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            if not request_is_current():
                return
            service = ChequeService(SimpleNamespace(connection=connection))
            rows = self._build_cheque_activity_rows(
                service, account_ids, accounts, start_iso, end_iso,
                status_filter, direction_filter, search, currency_code,
                currency_title, cancel_event,
            )
            # A request can be cancelled during the database read. Do not leave
            # stale success payloads in the queue when no poll remains active.
            if request_is_current():
                self._cheque_activity_load_queue.put((generation, rows, ""))
        except Exception as exc:
            # Suppress late exceptions from cancelled requests as well as late
            # successes; the active request owns the visible status and queue.
            if request_is_current():
                self._cheque_activity_load_queue.put((generation, None, str(exc)))
        finally:
            if connection is not None:
                try:
                    connection.close()
                except sqlite3.Error:
                    pass

    def _abort_cheque_activity_load_poll(self, generation, cancel_event, reason=None):
        """Cancel a cheque-history read if Tk can no longer poll its result."""
        if (getattr(self, "_disposed", False)
                or generation != getattr(self, "_cheque_render_generation", -1)
                or cancel_event is not getattr(self, "_cheque_activity_load_cancel_event", None)):
            return False
        if cancel_event is not None:
            cancel_event.set()
        job = getattr(self, "_cheque_activity_load_poll_job", None)
        self._cheque_activity_load_poll_job = None
        if job is not None:
            try:
                self.window.after_cancel(job)
            except Exception:
                pass
        try:
            self.cheque_count_var.set("بارگذاری سابقهٔ چک متوقف شد؛ دوباره به‌روزرسانی کنید.")
        except Exception:
            pass
        if reason is not None:
            try:
                messagebox.showerror("فیلتر پیگیری چک", str(reason), parent=self.frame)
            except Exception:
                pass
        return False

    def _poll_cheque_activity_load(self, generation, cancel_event=None):
        if cancel_event is None:
            cancel_event = getattr(self, "_cheque_activity_load_cancel_event", None)
        # A stale callback must not consume a newer request's queue or clear
        # its pending Tk job, even when a nested event loop re-enters the page.
        if (getattr(self, "_disposed", False)
                or generation != getattr(self, "_cheque_render_generation", -1)
                or cancel_event is None
                or cancel_event is not getattr(self, "_cheque_activity_load_cancel_event", None)
                or cancel_event.is_set()):
            return
        self._cheque_activity_load_poll_job = None
        result = None
        try:
            while True:
                candidate = self._cheque_activity_load_queue.get_nowait()
                if candidate[0] == generation:
                    result = candidate
        except queue.Empty:
            pass
        if result is not None:
            _result_generation, rows, error = result
            if error:
                # The page/window may be destroyed between polling and showing
                # the database error. Do not let a secondary Tk exception escape
                # the callback and obscure the original load failure.
                try:
                    self.cheque_count_var.set("بارگذاری سابقهٔ چک انجام نشد.")
                except Exception:
                    return
                try:
                    messagebox.showerror("فیلتر پیگیری چک", error, parent=self.frame)
                except Exception:
                    pass
                return
            self._accept_cheque_activity_rows(generation, rows or [])
            return
        thread = getattr(self, "_cheque_activity_load_thread", None)
        if thread is not None and thread.is_alive():
            try:
                poll_job = self.window.after(
                    50, lambda current_generation=generation, current_cancel=cancel_event:
                    self._poll_cheque_activity_load(current_generation, current_cancel),
                )
                if poll_job is None:
                    raise RuntimeError("زمان‌بندی بررسی سابقهٔ چک نتیجه‌ای برنگرداند.")
                self._cheque_activity_load_poll_job = poll_job
            except Exception as exc:
                self._abort_cheque_activity_load_poll(generation, cancel_event, exc)
            return
        else:
            # A worker should always publish a result; keep the UI usable if a
            # shutdown or an unexpected thread failure prevents that handoff.
            # During application shutdown even the Tk variable may be gone.
            try:
                self.cheque_count_var.set("بارگذاری سابقهٔ چک کامل نشد؛ دوباره به‌روزرسانی کنید.")
            except Exception:
                pass

    @staticmethod
    def _build_cheque_activity_rows(
            service, account_ids, accounts, start_iso, end_iso, status_filter,
            direction_filter, search, currency_code, currency_title, cancel_event=None):
        """Build the display rows using a worker-safe, read-only service interface."""
        rendered_rows = []
        # A single persisted event can be encountered more than once if the
        # selected account list or upstream query result repeats it. Keep one
        # visible row per real operation ID, without collapsing distinct
        # operations on the same cheque (deposit, settlement, return, etc.).
        seen_operation_keys = set()
        for account_id in account_ids:
            if cancel_event is not None and cancel_event.is_set():
                return []
            account = accounts.get(account_id) or {}
            account_title = BankOperationsFrame._bank_account_display_label(account)
            events = service.list_bank_activity_events(account_id, start_iso, end_iso)
            for event in events:
                if cancel_event is not None and cancel_event.is_set():
                    return []
                event_kind = str(event.get("event_kind") or "")
                event_id = str(event.get("event_id") or "").strip()
                if event_id:
                    operation_key = (event_kind, event_id)
                else:
                    # Compatibility path for older/mock service records that
                    # have no event identifier. Prefer a stable event signature
                    # over cheque ID alone, because one cheque can have several
                    # genuine lifecycle operations of the same general type.
                    operation_key = (
                        event_kind, str(event.get("cheque_id") or ""),
                        str(event.get("event_date") or ""),
                        str(event.get("amount_minor") or ""),
                        str(event.get("journal_id") or ""),
                        str(event.get("reference_no") or ""),
                        str(event.get("event_title") or ""),
                        str(event.get("note") or ""),
                    )
                if operation_key in seen_operation_keys:
                    continue
                seen_operation_keys.add(operation_key)
                if not BankOperationsFrame._cheque_event_matches_status(event, status_filter):
                    continue
                direction = str(event.get("direction") or (
                    "issued" if event.get("event_kind") in ("issued", "issued_pass") else "received"))
                if direction_filter != "all" and direction != direction_filter:
                    continue
                search_blob = " ".join(str(event.get(key) or "") for key in (
                    "cheque_number", "party_name_snapshot", "bank_name", "reference_no", "note", "event_title",
                )).casefold()
                if search and search not in to_standard_digits(search_blob).casefold():
                    continue
                event_date = str(event.get("event_date") or "")
                try:
                    display_date = format_jalali(date.fromisoformat(event_date), persian_digits=True) if event_date else "—"
                except Exception:
                    display_date = normalize_persian_display(event_date)
                status_titles = {
                    "in_clearing": "در جریان وصول", "collected": "وصول‌شده بانکی",
                    "collected_cash": "وصول نقدی‌شده", "returned": "برگشت‌خورده",
                    "issued": "صادرشده", "paid": "پاس‌شده", "transferred": "منتقل‌شده",
                    "cancelled": "باطل‌شده",
                }
                if event.get("event_kind") == "issued_pass":
                    status_title = "پاس‌شده"
                elif event.get("event_kind") == "return":
                    status_title = "برگشت‌خورده"
                elif event.get("event_kind") == "settlement" and (
                        "بانکی" in str(event.get("event_title") or "")
                        or "در بانک" in str(event.get("event_title") or "")):
                    status_title = "وصول‌شده بانکی"
                elif event.get("event_kind") == "deposit" and event.get("status") == "in_clearing":
                    status_title = "در جریان وصول"
                else:
                    status_title = status_titles.get(
                        str(event.get("status") or ""), str(event.get("status") or "ثبت‌شده"))
                issue_date = _format_reconciliation_date(event.get("issue_date"))
                due_date = _format_reconciliation_date(event.get("due_date"))
                amount = format_decimal_persian(event.get("amount_minor") or 0)
                currency = CURRENCY_TITLES.get(
                    str(event.get("currency_code") or currency_code).upper(), currency_title)
                party = normalize_persian_display(event.get("party_name_snapshot") or "")
                cheque_no = normalize_persian_display(event.get("cheque_number") or "")
                reference = normalize_persian_display(event.get("reference_no") or "")
                description = normalize_persian_display(event.get("event_title") or "رویداد چک")
                note = normalize_persian_display(event.get("note") or "")
                if note:
                    description = "{} | {}".format(description, note)
                status_for_color = {
                    "در جریان وصول": "in_clearing", "وصول‌شده بانکی": "collected",
                    "وصول نقدی‌شده": "collected_cash", "برگشت‌خورده": "returned",
                    "صادرشده": "issued", "پاس‌شده": "paid", "منتقل‌شده": "transferred",
                }.get(status_title, str(event.get("status") or ""))
                tag = cheque_row_tag({"status": status_for_color, "direction": direction}, len(rendered_rows))
                values = (
                    display_date, account_title,
                    "پرداختی" if direction == "issued" else "دریافتی",
                    cheque_no, party, issue_date, due_date, status_title,
                    rtl_money_text(amount, currency), reference, description,
                )
                stable_key = "{}:{}".format(event_kind, event_id) if event_id else repr(operation_key)
                rendered_rows.append((event_date, stable_key, values, tag))
        rendered_rows.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [(stable_key, values, tag) for _event_date, stable_key, values, tag in rendered_rows]

    def _accept_cheque_activity_rows(self, generation, rows):
        if (getattr(self, "_disposed", False)
                or generation != getattr(self, "_cheque_render_generation", -1)):
            return
        self.cheque_count_var.set(
            "تعداد رویدادهای منطبق: {}".format(format_decimal_persian(len(rows)))
        )
        self._cheque_render_rows = list(rows)
        self._cheque_render_index = 0
        self._cheque_render_job = self.cheque_activity_tree.after_idle(
            lambda current_generation=generation:
            self._insert_cheque_activity_rows_chunk(current_generation)
        )

    def _insert_cheque_activity_rows_chunk(self, generation):
        """Insert a bounded number of cheque rows per Tk event-loop turn."""
        tree = getattr(self, "cheque_activity_tree", None)
        if (tree is None or getattr(self, "_disposed", False)
                or generation != getattr(self, "_cheque_render_generation", -1)):
            self._cheque_render_job = None
            return
        try:
            rows = getattr(self, "_cheque_render_rows", ())
            start = int(getattr(self, "_cheque_render_index", 0))
            stop = min(start + 160, len(rows))
            for row in rows[start:stop]:
                # Accept legacy two-item rows from older call sites/tests, while
                # the current loader supplies a stable event key as item 0.
                if len(row) == 3:
                    row_key, values, tag = row
                else:
                    values, tag = row
                    row_key = repr(tuple(values))
                row_iid = "cheque_event_" + uuid.uuid5(uuid.NAMESPACE_URL, str(row_key)).hex
                # Tk uses the item ID as a final idempotency guard: if a repeated
                # callback tries to add the same event again, leave the row once.
                if tree.exists(row_iid):
                    continue
                insert_kodkhoda_row(
                    tree, "", "end", iid=row_iid, values=values, tags=(tag,) if tag else ()
                )
            self._cheque_render_index = stop
            if stop < len(rows):
                self._cheque_render_job = tree.after(
                    1, lambda current_generation=generation:
                    self._insert_cheque_activity_rows_chunk(current_generation)
                )
            else:
                self._cheque_render_job = None
                # The Treeview and its logical-value cache now own the visible
                # data; release the temporary batch list to avoid keeping a
                # second in-memory copy of the complete history.
                self._cheque_render_rows = []
                self._schedule_cheque_tree_layout()
        except (tk.TclError, RuntimeError):
            self._cheque_render_job = None

    def clear_cheque_filters(self):
        self.cheque_account_var.set("همه حساب‌های بانکی")
        self.cheque_status_var.set("همه وضعیت‌ها")
        self.cheque_direction_var.set("همه انواع")
        self.cheque_search_var.set("")
        self.cheque_start_var.set("")
        self.cheque_end_var.set("")
        self.refresh_cheque_activity()

    def _set_source_balance_style(self, fg, bg):
        """Apply one status palette to the structured bank-balance strip."""
        try:
            self.source_balance_panel.configure(bg=bg, highlightbackground=self.colors.get("border", bg))
            self.source_balance_message_label.configure(fg=fg, bg=bg)
            for widget in getattr(self, "_source_balance_value_widgets", ()):
                widget.configure(fg=fg, bg=bg)
        except Exception:
            pass

    def _hide_source_balance_values(self):
        for widget in getattr(self, "_source_balance_value_widgets", ()):
            try:
                widget.grid_forget()
            except Exception:
                pass
        self._source_balance_value_visible = False
        try:
            self.source_balance_message_label.grid(
                row=0, column=0, columnspan=8, sticky="ew",
            )
        except Exception:
            pass

    def _show_source_balance_values(self, current, projected=None, warning=""):
        """Render balance caption/value as separate physical RTL columns."""
        self.source_balance_message_label.grid_forget()
        for widget in self._source_balance_value_widgets:
            widget.grid_forget()

        # Tk grid columns increase from left to right. Higher column numbers
        # are therefore the visual reading start on the right edge.
        self.source_balance_label.grid(row=0, column=7, sticky="e")
        self.source_balance_amount_label.configure(text=format_decimal_persian(current))
        self.source_balance_amount_label.grid(row=0, column=6, sticky="e")
        self.source_balance_currency_label.grid(row=0, column=5, sticky="e")

        if projected is not None:
            self.source_balance_separator_label.grid(row=0, column=4, sticky="e")
            self.source_projected_caption_label.grid(row=0, column=3, sticky="e")
            self.source_projected_amount_label.configure(text=format_decimal_persian(projected))
            self.source_projected_amount_label.grid(row=0, column=2, sticky="e")
            self.source_projected_currency_label.grid(row=0, column=1, sticky="e")
        elif warning:
            self.source_balance_message_label.configure(text=warning, anchor="e", justify="right")
            self.source_balance_message_label.grid(row=0, column=0, columnspan=5, sticky="ew")
        self._source_balance_value_visible = True

    def _refresh_source_bank_balance(self, *_event_args):
        """Show posted source-bank balance and the projected balance after transfer."""
        variable = getattr(self, "source_balance_var", None)
        if variable is None:
            return
        source_var = getattr(self, "source_var", None)
        account_id = self._selected_account_id(source_var) if source_var is not None else ""
        account = next((item for item in self.bank_accounts
                        if str(item.get("id") or "") == account_id), None)
        if not account_id or account is None:
            message = "پس از انتخاب حساب بانکی، موجودی دفترکل نمایش داده می‌شود."
            variable.set(message)
            self._hide_source_balance_values()
            self.source_balance_message_label.configure(text=message)
            self._set_source_balance_style(self.colors["muted"], self.colors["surface"])
            return
        try:
            links = self.accounting_service.list_financial_account_links()
            link = next((item for item in links
                         if str(item.get("financial_account_id") or "") == account_id), None)
            if not link or not link.get("ledger_account_id"):
                message = "پیوند حساب به دفترکل پیدا نشد؛ موجودی قابل نمایش نیست."
                variable.set(message)
                self._hide_source_balance_values()
                self.source_balance_message_label.configure(text=message)
                self._set_source_balance_style(self.colors["muted"], self.colors["surface"])
                return
            balance = self.accounting_service.get_account_balance(
                str(link.get("ledger_account_id")), self.currency_code,
            )
            current = int(balance.get("normal_balance_minor") or 0)
        except Exception:
            message = "خواندن موجودی دفترکل این حساب ممکن نشد."
            variable.set(message)
            self._hide_source_balance_values()
            self.source_balance_message_label.configure(text=message)
            self._set_source_balance_style(self.colors.get("danger", "#B42318"), self.colors.get("danger_soft", "#FCE8E6"))
            return

        amount_var = getattr(self, "amount_var", None)
        raw_amount = to_standard_digits(str(amount_var.get() if amount_var is not None else ""))
        raw_amount = raw_amount.replace(",", "").replace("٬", "").replace("،", "").replace(" ", "")
        amount = 0
        amount_valid = True
        if raw_amount:
            if raw_amount.isdigit():
                amount = int(raw_amount)
            else:
                amount_valid = False
        projected = current - amount if amount_valid else None
        current_text = rtl_money_text(format_decimal_persian(current), self.currency_title)
        if projected is None:
            message = "مبلغ انتقال را کامل و معتبر وارد کنید."
            variable.set("موجودی فعلی: {}  |  {}".format(current_text, message))
            self._show_source_balance_values(current, warning=message)
            self._set_source_balance_style(self.colors["navy"], self.colors["accent_soft"])
            return
        projected_text = rtl_money_text(format_decimal_persian(projected), self.currency_title)
        variable.set("موجودی فعلی: {}  |  پس از انتقال: {}".format(current_text, projected_text))
        self._show_source_balance_values(current, projected=projected)
        if projected < 0:
            self._set_source_balance_style(self.colors.get("danger", "#B42318"), self.colors.get("danger_soft", "#FCE8E6"))
        else:
            self._set_source_balance_style(self.colors["navy"], self.colors["accent_soft"])

    def _on_mode_changed(self):
        internal = self.mode_var.get() == self.MODES[0]
        if internal:
            self.destination_combo.grid()
            self.destination_caption.grid()
            self.party_combo.grid_remove()
            self.party_host.grid_remove()
            self.party_caption.grid_remove()
            self.card_last4_entry.grid_remove()
            self.card_last4_caption.grid_remove()
            self.note_var.set("انتقال داخلی با دو ردیف بدهکار و بستانکار در دفترکل ثبت می‌شود و موجودی حساب مبدأ منفی نمی‌شود.")
        else:
            self.destination_combo.grid_remove()
            self.destination_caption.grid_remove()
            self.party_combo.grid()
            self.party_host.grid()
            self.party_caption.grid()
            self._restore_transfer_party_choices()
            self.card_last4_entry.grid()
            self.card_last4_caption.grid()
            self.note_var.set("انتقال به شخص به‌عنوان پیش‌پرداخت/طلب از شخص ثبت می‌شود. اجرای واقعی کارت‌به‌کارت باید در بانک انجام شده باشد؛ شماره کامل کارت ذخیره نمی‌شود.")
        self._refresh_source_bank_balance()

    def _filter_transfer_party_choices(self, event=None):
        """Filter suggestions while allowing the recipient name to be typed in full.

        The dropdown is deliberately not opened on every key release: doing so
        can make ttk.Combobox accept the first one-character match and interrupt
        typing. The user can open suggestions with the normal arrow/dropdown
        controls after typing a complete or partial query.
        """
        if event is not None and getattr(event, "keysym", "") in {
                "Up", "Down", "Left", "Right", "Return", "KP_Enter", "Escape",
                "Tab", "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
                "Home", "End", "Prior", "Next"}:
            return
        query = self.party_var.get().strip()
        matches = _matching_transfer_party_labels(
            query, self.party_choice_labels, self.party_labels, self.party_records,
        )
        if not query:
            hint = "برای یافتن دریافت‌کننده، نام یا شماره شخص را تایپ کنید."
        elif query in self.party_labels:
            hint = "دریافت‌کننده انتخاب شده است."
        else:
            hint = ("{} شخص پیدا شد؛ برای انتخاب از فهرست بازشونده استفاده کنید.".format(
                        to_persian_digits(len(matches)))
                    if matches else "شخصی با این نام یا شماره پیدا نشد.")
        try:
            self.party_combo.configure(values=tuple(matches))
            self.party_search_hint_var.set(hint)
        except tk.TclError:
            pass

    def _open_transfer_party_suggestions(self):
        try:
            if self.party_combo.winfo_viewable() and self.party_combo.cget("values"):
                self.party_combo.event_generate("<Down>")
        except tk.TclError:
            pass

    def _restore_transfer_party_choices(self):
        try:
            if self.party_combo.winfo_exists():
                self.party_combo.configure(values=self.party_choice_labels)
        except tk.TclError:
            pass

    def _accept_transfer_party_choice(self, _event=None):
        label = self.party_var.get()
        if label in self.party_labels:
            self.party_search_hint_var.set("دریافت‌کننده انتخاب شد.")
            self._restore_transfer_party_choices()
        else:
            self.party_search_hint_var.set("لطفاً یک شخص را از فهرست نتایج انتخاب کنید.")

    def _selected_account_id(self, variable):
        return str(self.account_labels.get(variable.get()) or "")

    def save(self):
        if not self.permissions.intersection({"cashbank.create", "cashbank.manage"}):
            messagebox.showerror("عدم دسترسی", "مجوز ثبت عملیات بانکی برای این کاربر فعال نیست.", parent=self.frame)
            return
        self.save_button.configure(state="disabled")
        try:
            source_id = self._selected_account_id(self.source_var)
            if not source_id:
                raise ValueError("حساب بانکی مبدأ را انتخاب کنید.")
            amount = _parse_amount(self.amount_var.get())
            gregorian_date = _parse_jalali(self.date_var.get())
            jalali_date = normalize_persian_display(self.date_var.get())
            description = normalize_persian_display(self.description_var.get(), convert_digits=False).strip()
            if not description:
                description = "انتقال بانکی"
            reference_no = to_standard_digits(self.reference_var.get()).strip()
            mode = self.mode_var.get()
            if mode == self.MODES[0]:
                destination_id = self._selected_account_id(self.destination_var)
                if not destination_id:
                    raise ValueError("حساب بانکی مقصد را انتخاب کنید.")
                if source_id == destination_id:
                    raise ValueError("حساب مبدأ و مقصد باید متفاوت باشند.")
                result = self.accounting_service.record_internal_bank_transfer({
                    "source_bank_account_id": source_id,
                    "destination_bank_account_id": destination_id,
                    "amount_minor": amount,
                    "currency_code": self.currency_code,
                    "gregorian_date": gregorian_date,
                    "jalali_date": jalali_date,
                    "reference_no": reference_no,
                    "description": description,
                    "idempotency_key": self._idempotency_key,
                }, self.actor_user_id)
                transfer_no = result.get("transfer_no") or ""
                message = "انتقال داخلی با شماره {} در دفتر بانک ثبت شد.".format(transfer_no)
            else:
                party_label = self.party_var.get()
                party_id = self.party_labels.get(party_label, "")
                party = self.party_records.get(party_label) or {}
                if not party_id or not party.get("is_active"):
                    raise ValueError("شخص فعال دریافت‌کننده را انتخاب کنید.")
                roles = list(party.get("roles") or ())
                if not roles:
                    raise ValueError("برای شخص انتخاب‌شده نقش معتبر تعریف نشده است.")
                role = next((value for value in ("supplier", "cargo_owner", "customer") if value in roles), roles[0])
                card_last4 = to_standard_digits(self.card_last4_var.get()).strip()
                if card_last4 and (len(card_last4) != 4 or not card_last4.isdigit()):
                    raise ValueError("چهار رقم پایانی کارت مقصد باید دقیقاً چهار رقم باشد.")
                party_name = str(party.get("display_name") or party_label)
                detail = "انتقال بانکی به {}".format(party_name)
                if card_last4:
                    detail += " | کارت مقصد ****{}".format(card_last4)
                if description:
                    detail += " | " + description
                result = self.accounting_service.record_cash_transaction({
                    "transaction_type": "payment",
                    "payment_target": "party_advance",
                    "party_id": party_id,
                    "party_role": role,
                    "amount_minor": amount,
                    "currency_code": self.currency_code,
                    "jalali_date": jalali_date,
                    "gregorian_date": gregorian_date,
                    "method_code": "bank_transfer",
                    "financial_account_id": source_id,
                    "components": [{
                        "component_type": "bank_transfer",
                        "financial_account_id": source_id,
                        "amount_minor": amount,
                    }],
                    "nonnegative_bank_account_ids": [source_id],
                    "reference_no": reference_no,
                    "description": detail,
                    "idempotency_key": self._idempotency_key,
                }, self.actor_user_id)
                message = "انتقال بانکی به {} به‌عنوان پیش‌پرداخت در دفتر شخص و گردش حساب بانک ثبت شد.".format(party_name)
            journal_id = result.get("journal_id") or (result.get("journal") or {}).get("id")
            self._attach_bank_document(journal_id, self.transfer_attachment_path)
            self.transfer_attachment_path = ""
            self.transfer_attachment_var.set("بدون پیوست")
            messagebox.showinfo("ثبت عملیات بانک", message, parent=self.frame)
            self.clear_form(new_idempotency=True)
            if self.on_success:
                self.on_success(result if mode == self.MODES[0] else None)
        except Exception as exc:
            messagebox.showerror("ثبت انتقال بانکی", str(exc), parent=self.frame)
        finally:
            try:
                self.save_button.configure(state="normal")
            except tk.TclError:
                pass

    def clear_form(self, new_idempotency=True):
        self.amount_var.set("")
        self.reference_var.set("")
        self.description_var.set("")
        self.card_last4_var.set("")
        if hasattr(self, "party_var"):
            self.party_var.set("")
            self._restore_transfer_party_choices()
            self.party_search_hint_var.set("برای یافتن دریافت‌کننده، نام یا شماره شخص را تایپ کنید.")
        self.transfer_attachment_path = ""
        if hasattr(self, "transfer_attachment_var"):
            self.transfer_attachment_var.set("بدون پیوست")
        if new_idempotency:
            self._idempotency_key = str(uuid.uuid4())

    def dispose(self):
        """Stop UI polling and close page-owned previews during navigation."""
        if self._disposed:
            return
        self._disposed = True
        self._cheque_render_generation = getattr(self, "_cheque_render_generation", 0) + 1
        for job_attribute in (
                "_cheque_render_job", "_cheque_layout_job", "_cheque_activity_load_poll_job"):
            job = getattr(self, job_attribute, None)
            setattr(self, job_attribute, None)
            if job is not None:
                try:
                    if job_attribute in ("_cheque_render_job", "_cheque_layout_job"):
                        # These callbacks are registered on the Treeview.
                        self.cheque_activity_tree.after_cancel(job)
                    else:
                        # The load-result poll belongs to the top-level Tk window.
                        self.window.after_cancel(job)
                except (tk.TclError, AttributeError):
                    pass
        # Stop any still-running, read-only cheque-history worker and its Tk poll.
        cheque_cancel_event = getattr(self, "_cheque_activity_load_cancel_event", None)
        if cheque_cancel_event is not None:
            cheque_cancel_event.set()
        self._cheque_render_rows = []
        cheque_poll_job = getattr(self, "_cheque_activity_load_poll_job", None)
        self._cheque_activity_load_poll_job = None
        if cheque_poll_job is not None:
            try:
                self.window.after_cancel(cheque_poll_job)
            except tk.TclError:
                pass
        cancel_event = getattr(self, "_multi_search_cancel_event", None)
        if cancel_event is not None:
            cancel_event.set()
        job = getattr(self, "_multi_search_poll_job", None)
        self._multi_search_poll_job = None
        if job is not None:
            try:
                self.window.after_cancel(job)
            except tk.TclError:
                pass
        self._multi_search_queue = None
        self._close_multi_search_wait()
        self._close_single_reconciliation_wait()
        self._close_multi_account_search_preview()
        self._close_reconciliation_preview(restore=False)
        self._destroy_reconciliation_row_detail()

    def close(self):
        self.dispose()
        try:
            self.frame.destroy()
        finally:
            if self.on_close:
                self.on_close()
