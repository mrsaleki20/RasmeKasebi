"""رابط خرید و برگشت خرید مرحله نهم با استاندارد راست‌چین رسم کاسبی."""
import os
import tempfile
import uuid
import zipfile
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
import tkinter as tk
from tkinter import ttk
from tkinter import filedialog, messagebox, simpledialog
from rasme_kasebi_persian.ui.keyboard_navigation import enable_rtl_keyboard_navigation

from rasme_kasebi_persian.core.jalali import format_jalali, jalali_to_gregorian, to_persian_digits, format_local_jalali_datetime
from rasme_kasebi_persian.ui.responsive_treeview import make_treeview_responsive
from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, configure_kodkhoda_treeview, configure_kodkhoda_tree_rows,
    insert_kodkhoda_row, configure_rtl_combobox, build_kodkhoda_header,
    build_kodkhoda_button, bind_mousewheel_scrolling, build_rtl_field_caption,
    build_rtl_caption_button,
)
from rasme_kasebi_persian.ui.local_printing import open_local_html_file, append_attachment_count_note
from rasme_kasebi_persian.ui.report_layout import record_audit_display, record_audit_list_values
from rasme_kasebi_persian.ui.persian_input import bind_grouped_amount_entry
from rasme_kasebi_persian.ui.purchase_printing import (
    FOOTER_TEXT, FOOTER_EXCEL_TEXT, build_purchase_invoice_html, build_purchase_delivery_receipt_html, build_purchase_return_html,
    build_purchase_register_html, build_purchase_return_register_html,
)
from rasme_shared_core.financial_setup import CURRENCY_TITLES, format_decimal_persian
from rasme_shared_core.persian_text import bind_persian_input, normalize_persian_display, search_matches, to_standard_digits, to_standard_decimal_text, rtl_quantity_text, rtl_money_text
from rasme_kasebi_persian.ui.localized_excel import write_xlsx
from rasme_shared_core.purchases import PurchaseValidationError
from rasme_shared_core.sales import format_cargo_mark_display, format_public_cargo_mark_display
from rasme_shared_core.persian_text import rtl_widget_text
from rasme_shared_core.numbering import (jalali_date_key, normalize_party_code,
    document_number_matches, next_number_for_party)
from rasme_kasebi_persian.ui.record_labels import record_display_name
from rasme_kasebi_persian.ui.jalali_date_picker import JalaliCalendarPopup
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from rasme_kasebi_persian.ui.financial_transactions_screen import open_document_settlement_dialog
from rasme_kasebi_persian.ui.confirmed_edit_guard import (
    accounting_revision_service, inventory_database_connection, source_ids_used_by_sales,
)
from rasme_kasebi_persian.ui.attachments_dialog import (
    open_attachment_manager, attachment_counts_for_rows, attachment_indicator,
)
from rasme_kasebi_persian.ui.searchable_record_picker import (
    open_party_picker, open_purchase_product_picker, purchase_product_candidates,
    open_warehouse_picker, open_unit_picker,
    open_party_quick_add, open_product_quick_add, open_warehouse_quick_add,
)
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen
from rasme_kasebi_persian.ui.excel_menu import post_excel_export_menu
from rasme_kasebi_persian.ui.status_highlights import (
    lifecycle_status_tag, configure_lifecycle_status_tags,
    lifecycle_document_row_tags, inventory_sync_display,
    build_lifecycle_status_legend,
)


def _number_text(value):
    try:
        number = Decimal(str(value if value is not None else "0"))
        if number == number.to_integral_value():
            text = "{:,.0f}".format(number).replace(",", "٬")
        else:
            left, dot, right = format(number.normalize(), "f").partition(".")
            left = "{: ,}".format(int(left)).replace(" ", "").replace(",", "٬")
            text = left + (dot + right if dot else "")
        return to_persian_digits(text)
    except (InvalidOperation, ValueError, TypeError):
        return to_persian_digits(str(value if value is not None else "—"))


def _amount_text(value, currency):
    return rtl_money_text(format_decimal_persian(int(value or 0)), CURRENCY_TITLES.get(currency, ""))


def _number_then_unit(value, unit):
    return rtl_quantity_text(_number_text(value), unit)

def _weight_display(line):
    if line.get("base_unit_dimension_snapshot") == "وزن" or line.get("purchase_weight_unit_name_snapshot"):
        value = line.get("purchase_weight_value_snapshot", line.get("returned_weight_value_snapshot", ""))
        unit = line.get("purchase_weight_unit_name_snapshot") or line.get("weight_unit_name_snapshot", "")
        if value not in (None, "") and unit:
            return _number_then_unit(value, unit)
    if line.get("returned_weight_value_snapshot") and line.get("weight_unit_name_snapshot"):
        return _number_then_unit(line.get("returned_weight_value_snapshot"), line.get("weight_unit_name_snapshot"))
    return "—"


def _price_per_weight_display(value, currency, unit):
    """Show the rate as amount/currency followed by the weight denominator."""
    amount = _amount_text(value, currency)
    unit = normalize_persian_display(str(unit or "واحد وزن")).strip()
    return "\u200f{} / هر {}".format(amount, unit)


def _parse_display_amount(value, label):
    raw = to_standard_digits(str(value or ""))
    for sep in ("٬", ",", "،", " ", "\u00a0"):
        raw = raw.replace(sep, "")
    if raw == "":
        return 0
    if not raw.isdigit():
        raise ValueError("{} باید عدد صحیح باشد.".format(label))
    return int(raw)


def _jalali_to_gregorian_text(value):
    raw = to_standard_digits(str(value or "")).replace("-", "/").replace(".", "/")
    parts = raw.split("/")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError("تاریخ باید به شکل سال/ماه/روز شمسی وارد شود.")
    parsed = jalali_to_gregorian(*(int(part) for part in parts))
    return parsed.isoformat()


def _gregorian_date_to_jalali(value):
    """Use local calendar date when the fallback source is an audit timestamp."""
    return format_local_jalali_datetime(value, date_only=True) or "—"


class PurchaseManagementFrame(object):
    """Purchase register. Drafts, confirmed invoices and returns are separate views."""

    def __init__(self, parent, purchase_service, party_service, catalog_service,
                 financial_setup_service, actor_user_id, permissions,
                 page_name="فهرست خریدها", font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", on_close=None, accounting_service=None,
                 sales_service=None, data_directory=None, is_main_owner=False):
        self.parent = parent
        self.service = purchase_service
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.financial_setup_service = financial_setup_service
        self.actor_user_id = actor_user_id or ""
        self.permissions = set(permissions or ())
        self.page_name = page_name
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_close = on_close
        self.accounting_service = accounting_service
        self.sales_service = sales_service
        self.data_directory = str(data_directory or "")
        self.is_main_owner_ui = bool(is_main_owner)
        self.attachments_service = getattr(parent.winfo_toplevel(), "_rasme_attachment_service", None)
        self.show_returns = page_name == "برگشت از خرید"
        self.rows = []
        self.row_map = {}
        self.page_size = 200
        self.loaded_invoice_count = 0
        self.has_more_invoices = False
        self._search_refresh_job = None
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._build()
        enable_rtl_keyboard_navigation(self.frame)
        self.refresh()

    def _button(self, parent, title, callback, primary=False, danger=False):
        c = self.colors
        return tk.Button(
            parent, text=title, command=callback, font=(self.font_family, 8, "bold"),
            bg=c["danger"] if danger else (c["accent"] if primary else c["surface"]),
            fg="#FFFFFF" if primary or danger else c["text"],
            activebackground=c["navy"], activeforeground="#FFFFFF",
            relief="flat" if primary or danger else "solid", bd=0 if primary or danger else 1,
            padx=8, pady=3, cursor="hand2",
        )

    def _open_excel_menu(self):
        if self.show_returns:
            options = (("برگشت انتخاب‌شده", self.export_selected_excel, bool(self.tree.selection())),
                       ("کل فهرست برگشت‌ها", self.export_register, True))
        else:
            options = (("فاکتور خرید انتخاب‌شده", self.export_selected_excel, bool(self.tree.selection())),
                       ("کل فهرست خرید", self.export_register, True))
        return post_excel_export_menu(self.frame, self.excel_button, self.font_family, options)

    def _build(self):
        self.header = build_kodkhoda_header(
            self.frame,
            "مدیریت برگشت از خرید" if self.show_returns else "دفتر فاکتورهای خرید",
            self.font_family, self.theme_name, height=UI_METRICS["form_header_height"],
        )
        toolbar = tk.Frame(self.frame, bg=self.colors["background"])
        toolbar.pack(fill="x", padx=7, pady=(2, 5))
        self.toolbar = toolbar
        if self.show_returns:
            self._button(toolbar, "ثبت برگشت جدید", self.open_return_dialog, primary=True).pack(side="right", padx=2)
            self._button(toolbar, "چاپ سند برگشت", self.print_selected).pack(side="right", padx=2)
            self.excel_button = self._button(toolbar, "Excel", self._open_excel_menu)
            self.excel_button.pack(side="right", padx=2)
            self._button(toolbar, "چاپ فهرست برگشت‌ها", self.print_register).pack(side="right", padx=2)
        else:
            if "purchases.create" in self.permissions:
                self._button(toolbar, "ثبت فاکتور خرید", self.open_invoice_dialog, primary=True).pack(side="right", padx=2)
            if "purchases.edit" in self.permissions:
                self._button(toolbar, "ویرایش", self.edit_selected_invoice).pack(side="right", padx=2)
            if "purchases.return" in self.permissions:
                self._button(toolbar, "ثبت برگشت از خرید", self.open_return_dialog).pack(side="right", padx=2)
            if "purchases.post" in self.permissions:
                self._button(toolbar, "قطعی‌سازی پیش‌نویس", self.confirm_selected).pack(side="right", padx=2)
            if "purchases.edit" in self.permissions:
                self._button(toolbar, "حذف فاکتور بدون پرداخت", self.delete_selected, danger=True).pack(side="right", padx=2)
            if self.is_main_owner_ui:
                self._button(toolbar, "حذف فاکتور / زنجیره (مدیر اصلی)", self.purge_selected_chain, danger=True).pack(side="right", padx=2)
            self._button(toolbar, "چاپ فاکتور", self.print_selected).pack(side="left", padx=2)
            self._button(toolbar, "چاپ فهرست", self.print_register).pack(side="left", padx=2)
            self.excel_button = self._button(toolbar, "Excel", self._open_excel_menu)
            self.excel_button.pack(side="left", padx=2)
        self._button(toolbar, "فایل‌های ضمیمه", self.attach_selected).pack(side="left", padx=2)
        self._button(toolbar, "به‌روزرسانی", lambda: self.refresh(retry_sync=True)).pack(side="left", padx=2)

        filters = tk.Frame(self.frame, bg=self.colors["background"])
        filters.pack(fill="x", padx=9, pady=(0, 5))
        tk.Label(filters, text="جست‌وجو", font=(self.font_family, 8, "bold"),
                 bg=self.colors["background"], fg=self.colors["text"]).pack(side="right", padx=(2, 4))
        self.search_var = tk.StringVar(value="")
        search = ttk.Entry(filters, textvariable=self.search_var, justify="right", font=(self.font_family, 9), width=30)
        search.pack(side="right", padx=3, ipady=2)
        bind_persian_input(search, live=False)
        self.search_var.trace_add("write", lambda *_: self._schedule_search_refresh())
        if not self.show_returns:
            self.more_button = self._button(filters, "نمایش اسناد بیشتر", self.load_more_invoices)
            self.more_button.pack(side="left", padx=4)
            self.more_button.configure(state="disabled")
            tk.Label(filters, text="وضعیت", font=(self.font_family, 8, "bold"),
                     bg=self.colors["background"], fg=self.colors["text"]).pack(side="right", padx=(10, 3))
            self.status_var = tk.StringVar(value="همه")
            status = ttk.Combobox(filters, textvariable=self.status_var, state="readonly", justify="right",
                                  values=("همه", "پیش‌نویس", "تأییدشده", "لغوشده", "حذف‌شده"), width=14,
                                  font=(self.font_family, 8))
            status.pack(side="right", padx=2)
            configure_rtl_combobox(status, self.font_family, 8, self.theme_name, self.colors)
            status.bind("<<ComboboxSelected>>", lambda _e: self.refresh(retry_sync=False))

        build_lifecycle_status_legend(
            self.frame, self.font_family, self.colors["background"]
        ).pack(fill="x", padx=10, pady=(0, 2), anchor="e")
        table_host = tk.Frame(self.frame, bg=self.colors["background"])
        table_host.pack(fill="both", expand=True, padx=7, pady=3)
        table_host.grid_rowconfigure(0, weight=1)
        table_host.grid_columnconfigure(0, weight=1)
        if self.show_returns:
            columns = ("reason", "sync", "status", "credit", "supplier", "original", "date", "number", "attachments")
            headers = {"reason": "علت برگشت", "sync": "وضعیت موجودی", "status": "وضعیت سند",
                       "credit": "اعتبار تأمین‌کننده", "supplier": "تأمین‌کننده", "original": "فاکتور اصلی",
                       "date": "تاریخ ثبت", "number": "شماره برگشت", "attachments": "مدارک مستند"}
            widths = {"reason": 190, "sync": 150, "status": 88, "credit": 135,
                      "supplier": 155, "original": 130, "date": 100, "number": 130, "attachments": 105}
        else:
            columns = ("sync", "amount", "status", "warehouse", "supplier", "date", "number", "creator", "created_time", "attachments")
            headers = {"sync": "وضعیت ثبت موجودی", "amount": "مبلغ نهایی", "status": "وضعیت سند",
                       "warehouse": "انبار مقصد", "supplier": "تأمین‌کننده", "date": "تاریخ فاکتور",
                       "number": "شماره فاکتور", "creator": "نام ثبت‌کننده", "created_time": "تاریخ و ساعت ثبت", "attachments": "مدارک مستند"}
            widths = {"sync": 170, "amount": 135, "status": 88, "warehouse": 120,
                      "supplier": 175, "date": 100, "number": 130, "creator": 125,
                      "created_time": 155, "attachments": 95}
        style, _ = configure_kodkhoda_treeview(self.frame, self.font_family, self.theme_name, style_prefix="PurchaseStage9")
        # displaycolumns is left-to-right in Tk; reverse of the requested RTL reading order.
        # برگشت خرید schema جداگانه‌ای دارد و ستون‌های creator/created_time ندارد.
        # displaycolumns باید فقط ستون‌هایی را نام ببرد که در همان جدول تعریف شده‌اند.
        displaycolumns = (
            ("attachments", "reason", "sync", "status", "credit", "supplier", "original", "date", "number")
            if self.show_returns else
            ("attachments", "created_time", "creator", "status", "sync", "amount", "warehouse", "supplier", "date", "number")
        )
        self.tree = ttk.Treeview(table_host, columns=columns, displaycolumns=displaycolumns, show="headings", style=style, height=15, selectmode="browse")
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        configure_lifecycle_status_tags(self.tree)
        for col in columns:
            self.tree.heading(col, text=headers[col], anchor="e")
            self.tree.column(col, width=widths[col], minwidth=65, anchor="e",
                             stretch=col in ("supplier", "reason"))
        if not self.show_returns:
            # Keep the invoice number right-aligned and consume spare viewport
            # width in a real data column instead of leaving a blank white strip.
            self.tree.column("number", anchor="e", stretch=False)
        yscroll = ttk.Scrollbar(table_host, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        make_treeview_responsive(
            self.tree, widths, min_width=48,
            fill_column=("number" if self.show_returns else "supplier"),
            anchors={"number": "e"},
        )
        self.tree.bind("<Double-1>", self._on_invoice_double_click)

        self.status_var_text = tk.StringVar(value="")
        self.status_label = tk.Label(self.frame, textvariable=self.status_var_text,
                                     font=(self.font_family, 8, "bold"), bg=self.colors["background"],
                                     fg=self.colors["muted"], anchor="e")
        self.status_label.pack(fill="x", padx=10, pady=(3, 1))
        self.footer_note = tk.Label(
            self.frame,
            text="خرید قطعی متعلق به فروشگاه است و در دفتر موجودی به‌صورت منبع خرید مستقل ثبت می‌شود؛ این مسیر با بار امانی و حساب صاحبان بار مخلوط نمی‌شود.",
            font=(self.font_family, 8), bg=self.colors["background"], fg=self.colors["muted"], anchor="e", justify="right",
        )
        self.footer_note.pack(fill="x", padx=10, pady=(0, 4))

    def _schedule_search_refresh(self):
        """Debounce live search to avoid querying for every typed character."""
        if self._search_refresh_job is not None:
            try:
                self.frame.after_cancel(self._search_refresh_job)
            except Exception:
                pass
        self._search_refresh_job = self.frame.after(
            250, lambda: self._run_scheduled_search_refresh()
        )

    def _run_scheduled_search_refresh(self):
        self._search_refresh_job = None
        self.refresh(retry_sync=False)

    def load_more_invoices(self):
        if not self.show_returns and self.has_more_invoices:
            self.refresh(append=True, retry_sync=False)

    def _load_invoice_page(self, search, status, offset):
        """Use bounded service paging, with compatibility for older service adapters."""
        requested_limit = self.page_size + 1
        try:
            return self.service.list_invoices(
                search, status=status, limit=requested_limit, offset=offset,
            )
        except TypeError as exc:
            # External/fake service adapters from earlier integrations may not
            # expose limit/offset yet. Keep them functional; the native Stage118
            # services always take the bounded SQL path above.
            if "unexpected keyword argument" not in str(exc):
                raise
            legacy_rows = self.service.list_invoices(search, status=status)
            return list(legacy_rows[offset:offset + requested_limit])

    def refresh(self, append=False, retry_sync=False):
        if not append:
            self.loaded_invoice_count = 0
            self.has_more_invoices = False
        try:
            # Return registers are read-only views. Avoid blocking their opening
            # on inventory/valuation retries belonging to unrelated documents.
            if self.show_returns:
                result = {"failed": [], "valuation": {"pending": 0}}
                page_rows = self.service.list_returns(self.search_var.get())
                # Retry only the returns visible in this register; do not block
                # opening the screen on unrelated purchase events.
                retry_return = getattr(self.service, "retry_return_inventory_sync", None) if retry_sync else None
                if callable(retry_return):
                    for return_row in page_rows:
                        if str(return_row.get("inventory_sync_status") or "") not in ("ثبت‌شده", "بدون نیاز"):
                            try:
                                detail = retry_return(str(return_row.get("id") or ""), self.actor_user_id)
                                if isinstance(detail, dict):
                                    result["failed"].extend(detail.get("failed", ()) or ())
                            except Exception as sync_exc:
                                result["failed"].append({"error": str(sync_exc)[:300]})
                    page_rows = self.service.list_returns(self.search_var.get())
                self.rows = list(page_rows)
                append = False
            else:
                # Painting a register is a read operation. Inventory retries can
                # require write entitlement and must never prevent invoice rows
                # from being displayed. Retry only after an explicit user action.
                result = {"failed": [], "valuation": {"pending": 0}}
                if retry_sync:
                    try:
                        sync_result = self.service.retry_inventory_sync(self.actor_user_id)
                        if isinstance(sync_result, dict):
                            result = sync_result
                    except Exception as sync_exc:
                        result["retry_error"] = str(sync_exc)[:300]
                status = self.status_var.get() if hasattr(self, "status_var") else "همه"
                offset = self.loaded_invoice_count if append else 0
                fetched = self._load_invoice_page(self.search_var.get(), status, offset)
                self.has_more_invoices = len(fetched) > self.page_size
                page_rows = fetched[:self.page_size]
                if append:
                    self.rows.extend(page_rows)
                else:
                    self.rows = list(page_rows)
                self.loaded_invoice_count = offset + len(page_rows)
        except Exception as exc:
            messagebox.showerror("به‌روزرسانی دفتر خرید", str(exc), parent=self.frame)
            return
        if not append:
            self.row_map = {}
        attachment_kind = "purchase_return" if self.show_returns else "purchase_invoice"
        attachment_counts = attachment_counts_for_rows(self.attachments_service, attachment_kind, page_rows)
        if not append:
            for iid in self.tree.get_children(""):
                self.tree.delete(iid)
        for index, row in enumerate(page_rows):
            iid = str(row["id"])
            self.row_map[iid] = row
            if self.show_returns:
                values = (
                    row.get("reason", ""), row.get("inventory_sync_status", ""), row.get("status", ""),
                    _amount_text(row.get("supplier_credit_minor"), row.get("base_currency")),
                    row.get("supplier_name_snapshot", ""), to_persian_digits(row.get("purchase_document_no_snapshot", "")),
                    to_persian_digits(row.get("jalali_date") or _gregorian_date_to_jalali(row.get("created_at", ""))),
                    to_persian_digits(row.get("document_no", "")),
                    attachment_indicator(attachment_counts.get(iid, 0)),
                )
            else:
                creator_name, created_time = record_audit_list_values(
                    row, getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
                )
                values = (
                    row.get("inventory_sync_status", ""), _amount_text(row.get("final_amount_minor"), row.get("base_currency")),
                    row.get("status", ""), row.get("warehouse_name_snapshot", ""),
                    row.get("supplier_name_snapshot", ""), to_persian_digits(row.get("jalali_date", "")),
                    to_persian_digits(row.get("document_no", "")), creator_name, created_time,
                    attachment_indicator(attachment_counts.get(iid, 0)),
                )
            tags = lifecycle_document_row_tags(
                row.get("status"), row.get("inventory_sync_status", "")
            )
            # Keep lifecycle status as the primary full-row color. The pending
            # inventory sync remains explicitly visible in its own column and
            # must not mask the confirmed/cancelled/draft document tint.
            if values:
                values = list(values)
                sync_index = 1 if self.show_returns else 0
                if sync_index < len(values):
                    values[sync_index] = inventory_sync_display(
                        values[sync_index], row.get("inventory_sync_error", "")
                    )
                values = tuple(values)
            insert_kodkhoda_row(self.tree, "", "end", iid=iid, values=values, tags=tags)
        self.tree.tag_configure("pending", background="#FFF0DF", foreground="#8A4B08")
        failed_count = len(result.get("failed", ())) if isinstance(result, dict) else 0
        shown_count = len(self.rows)
        if self.show_returns:
            message = "{} سند برگشت در فهرست".format(to_persian_digits(shown_count))
        else:
            message = "{} فاکتور نمایش داده شده".format(to_persian_digits(shown_count))
            if self.has_more_invoices:
                message += " | برای مشاهده موارد بعدی، دکمهٔ نمایش اسناد بیشتر را بزنید"
            elif shown_count:
                message += " | پایان فهرست"
            if hasattr(self, "more_button"):
                self.more_button.configure(state="normal" if self.has_more_invoices else "disabled")
        if failed_count:
            message += " | {} رویداد موجودی در انتظار بررسی".format(to_persian_digits(failed_count))
        if result.get("retry_error"):
            message += " | تلاش همگام‌سازی مجاز/موفق نبود؛ فهرست نمایش داده شد"
        self.status_var_text.set(message)

    def _on_invoice_double_click(self, _event=None):
        callback = self.print_selected if self.show_returns else self.edit_selected_invoice
        self.frame.after_idle(callback)

    def _selected(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("انتخاب سند", "ابتدا سند موردنظر را از فهرست انتخاب کنید.", parent=self.frame)
            return None
        return self.row_map.get(selected[0])

    def purge_selected_chain(self):
        if self.show_returns:
            messagebox.showwarning("حذف کامل زنجیره", "حذف از فهرست برگشت به‌صورت مستقیم پشتیبانی نمی‌شود؛ فاکتور اصلی را از فهرست خرید انتخاب کنید.", parent=self.frame)
            return
        row = self._selected()
        if not row:
            return
        from rasme_kasebi_persian.ui.owner_chain_purge_dialog import open_owner_chain_purge_dialog
        return open_owner_chain_purge_dialog(
            self.frame, document_type="purchase_invoice", invoice_id=str(row.get("id") or ""),
            accounting_service=self.accounting_service, sales_service=self.sales_service,
            purchase_service=self.service, data_directory=self.data_directory,
            actor_user_id=self.actor_user_id, is_main_owner=self.is_main_owner_ui,
            font_family=self.font_family, theme_name=self.theme_name,
            on_success=lambda: self.refresh(retry_sync=False),
        )

    def attach_selected(self):
        row = self._selected()
        if not row:
            return
        entity_type = "purchase_return" if self.show_returns else "purchase_invoice"
        service = getattr(self.frame.winfo_toplevel(), "_rasme_attachment_service", None)
        return open_attachment_manager(self.frame, service, entity_type, row.get("id"),
            self.actor_user_id, self.font_family, self.theme_name,
            to_persian_digits(row.get("document_no", "")), on_change=self.refresh)

    def open_invoice_dialog(self):
        if "purchases.create" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز ثبت فاکتور خرید را ندارید.", parent=self.frame)
            return
        PurchaseInvoiceDialog(self.frame, self.service, self.party_service, self.catalog_service,
                              self.financial_setup_service, self.actor_user_id, self.font_family, self.theme_name,
                              self._on_invoice_saved, can_post=("purchases.post" in self.permissions),
                              permissions=self.permissions,
                              on_confirmed=self._after_purchase_invoice_confirmed)

    def _after_purchase_invoice_confirmed(self, invoice):
        # Purchase confirmation offers payment only; delivery prompts belong to sales.
        self._prompt_settlement_after_confirmation(invoice)

    def _prompt_delivery_receipt_after_confirmation(self, invoice):
        if not invoice or "purchases.post" not in self.permissions or invoice.get("status") != "تأییدشده":
            return
        invoice_id = str(invoice.get("id") or "")
        if not invoice_id:
            return
        if not ask_yes_no(
            "چاپ رسید تحویل خرید",
            "فاکتور خرید {} قطعی شد. اکنون تسویه انجام شده یا از این مرحله عبور کرده‌اید.\nآیا رسید تحویل کالا چاپ شود؟".format(
                to_persian_digits(invoice.get("document_no") or "")),
            parent=self.frame,
        ):
            return
        try:
            document = self.service.get_invoice(invoice_id) or invoice
            resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
            html = build_purchase_delivery_receipt_html(document, self.theme_name, resolver, show_vat=self._vat_enabled())
            filename = "purchase_delivery_receipt_{}.html".format(uuid.uuid4().hex[:10])
            self._open_html(filename, html, "purchase_invoice", invoice_id, "رسید تحویل کالا")
        except Exception as exc:
            messagebox.showerror("چاپ رسید تحویل خرید", str(exc), parent=self.frame)

    def _prompt_settlement_after_confirmation(self, invoice):
        """Open the supplier payment workflow linked to this confirmed purchase invoice."""
        if not invoice or "purchases.post" not in self.permissions or "cashbank.create" not in self.permissions:
            return
        invoice_id = str(invoice.get("id") or "")
        supplier_id = str(invoice.get("supplier_party_id") or "")
        if not invoice_id or not supplier_id or invoice.get("status") != "تأییدشده":
            return
        context = getattr(self.frame.winfo_toplevel(), "_rasme_financial_context", {}) or {}
        accounting = context.get("accounting_service")
        try:
            if accounting is None:
                raise RuntimeError("سرویس حسابداری در دسترس نیست.")
            sync_service = context.get("accounting_sync_service")
            sync_documents = getattr(sync_service, "sync_operational_documents", None)
            if callable(sync_documents):
                sync_documents(
                    context.get("sales_service"),
                    context.get("purchase_service") or self.service,
                    context.get("current_user_id") or self.actor_user_id or "system",
                    consignment_service=context.get("consignment_service"),
                    base_currency=invoice.get("base_currency") or "IRT",
                )
            position = accounting.get_document_position("purchase_invoice", invoice_id, invoice.get("base_currency") or "IRT")
            open_amount = int(position.get("open_balance_minor") or 0)
        except Exception as exc:
            messagebox.showwarning("تسویه فاکتور خرید", "فاکتور قطعی شد، اما ماندهٔ قابل پرداخت بررسی نشد. می‌توانید بعداً از بخش دریافت و پرداخت تسویه کنید.\n\n{}".format(exc), parent=self.frame)
            return
        if open_amount <= 0:
            return
        if not ask_yes_no(
            "پرداخت فاکتور خرید",
            "فاکتور خرید {} قطعی شد. ماندهٔ قابل پرداخت {} است.\nآیا اکنون پرداخت را با ترکیب نقد، چک و/یا واریز بانکی ثبت می‌کنید؟".format(
                to_persian_digits(invoice.get("document_no") or ""), _amount_text(open_amount, invoice.get("base_currency") or "IRT")),
            parent=self.frame,
        ):
            return
        open_document_settlement_dialog(
            self.frame, "payment", supplier_id, document_type="purchase_invoice",
            document_id=invoice_id, target="تأمین‌کننده",
            description="تسویه فاکتور خرید {}".format(invoice.get("document_no") or ""),
            reference_no=invoice.get("document_no") or "",
            title="پرداخت فاکتور خرید {}".format(to_persian_digits(invoice.get("document_no") or "")),
            navigate_home_on_success=True,
        )

    def _on_invoice_saved(self, invoice, accounting_revision=False, revision_reason=""):
        if accounting_revision and invoice and invoice.get("status") == "تأییدشده":
            root = self.frame.winfo_toplevel()
            ledger = accounting_revision_service(root)
            try:
                if ledger is None:
                    raise RuntimeError("سرویس دفترکل پس از ذخیره در دسترس نیست؛ فاکتور ذخیره شده اما اصلاح دفترکل نیازمند بررسی است.")
                result = ledger.revise_operational_invoice(
                    "purchase_invoice", invoice, self.actor_user_id, revision_reason,
                )
                if result.get("updated"):
                    messagebox.showinfo(
                        "اصلاح دفترکل خرید",
                        "ثبت حسابداری نسخهٔ قبلی اصلاح شد و مبلغ نسخهٔ جدید در دفترکل ثبت شد.",
                        parent=self.frame,
                    )
            except Exception as exc:
                messagebox.showerror(
                    "نیازمند بررسی دفترکل",
                    "فاکتور خرید ذخیره و قطعی شده است، اما اصلاح هم‌زمان دفترکل کامل نشد. پیش از دریافت/پرداخت جدید، وضعیت حسابداری این فاکتور را بررسی کنید.\n\nجزئیات: {}".format(exc),
                    parent=self.frame,
                )
        self.refresh()

    def edit_selected_invoice(self):
        """Open one editor for draft and safely revisable confirmed purchase invoices."""
        row = self._selected()
        if not row:
            return
        if self.show_returns:
            messagebox.showinfo("ویرایش فاکتور خرید", "برای ویرایش فاکتور، از فهرست فاکتورهای خرید استفاده کنید.", parent=self.frame)
            return
        invoice = self.service.get_invoice(row["id"])
        if not invoice:
            messagebox.showwarning("ویرایش فاکتور خرید", "فاکتور پیدا نشد؛ فهرست را تازه‌سازی کنید.", parent=self.frame)
            self.refresh()
            return
        actual_status = invoice.get("status")
        pending_checker = getattr(self.service, "get_pending_confirmed_revision", None)
        pending_revision = pending_checker(row["id"]) if callable(pending_checker) else None
        confirmed_edit = (actual_status == "تأییدشده" or
                          (actual_status == "پیش‌نویس" and bool(pending_revision)))
        if actual_status not in ("پیش‌نویس", "تأییدشده"):
            messagebox.showwarning("ویرایش فاکتور خرید", "این وضعیت سند قابل ویرایش نیست.", parent=self.frame)
            return
        if "purchases.edit" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز ویرایش فاکتور خرید را ندارید.", parent=self.frame)
            return
        reason = ""
        accounting_revision = False
        if confirmed_edit:
            if "purchases.post" not in self.permissions:
                messagebox.showwarning("عدم دسترسی", "برای ثبت نسخهٔ اصلاحی فاکتور قطعی، مجوز قطعی‌سازی خرید نیز لازم است.", parent=self.frame)
                return
            root = self.frame.winfo_toplevel()
            ledger = accounting_revision_service(root)
            if ledger is None or not callable(getattr(ledger, "can_revise_operational_invoice", None)):
                messagebox.showwarning("بررسی حسابداری", "سرویس دفترکل برای بررسی وابستگی‌های مالی در دسترس نیست؛ برای جلوگیری از مغایرت، ویرایش متوقف شد.", parent=self.frame)
                return
            accounting_check = ledger.can_revise_operational_invoice("purchase_invoice", row["id"])
            if not accounting_check.get("allowed"):
                messagebox.showwarning("وابستگی حسابداری", accounting_check.get("reason") or "این فاکتور وابستگی مالی دارد و فعلاً قابل ویرایش نیست.", parent=self.frame)
                return
            accounting_revision = bool(accounting_check.get("registered"))
            settled_minor = int(accounting_check.get("settled_amount_minor") or 0)
            if settled_minor:
                messagebox.showinfo(
                    "تخصیص‌های مالی فاکتور خرید",
                    "برای این فاکتور {} از دریافت/پرداخت یا پیش‌پرداخت قبلی تخصیص یافته است. این تخصیص‌ها هنگام اصلاح حفظ می‌شوند؛ مبلغ نسخهٔ جدید نباید کمتر از این مقدار باشد.".format(
                        _amount_text(settled_minor, invoice.get("base_currency", "IRT"))),
                    parent=self.frame,
                )
            connection = inventory_database_connection(root)
            if connection is None:
                messagebox.showwarning("بررسی وابستگی‌ها", "دفتر موجودی در دسترس نیست؛ امکان اطمینان از وابستگی‌های این فاکتور پیدا نشد.", parent=self.frame)
                return
            source_ids = [str(line.get("inventory_source_id") or "") for line in invoice.get("lines", ()) if line.get("inventory_source_id")]
            if not source_ids:
                source_ids = [str(r[0]) for r in connection.execute(
                    "SELECT id FROM inventory_sources WHERE source_type='خرید' AND source_document_id=? AND source_status='فعال'",
                    (str(row["id"]),)).fetchall()]
            referenced = source_ids_used_by_sales(root, source_ids)
            if referenced is None:
                messagebox.showwarning("بررسی وابستگی‌ها", "بررسی تخصیص منابع این خرید به فاکتورهای فروش ممکن نشد؛ ویرایش متوقف شد.", parent=self.frame)
                return
            if referenced:
                messagebox.showwarning("فاکتور وابسته به فروش", "منبع موجودی این فاکتور در یک فاکتور فروش پیش‌نویس یا قطعی استفاده شده است؛ ابتدا سند فروش وابسته را تعیین تکلیف کنید.", parent=self.frame)
                return
            reason = simpledialog.askstring("ویرایش فاکتور خرید قطعی", "علت اصلاح نسخهٔ قطعی فاکتور خرید را وارد کنید", parent=self.frame)
            if reason is None:
                return
            reason = normalize_persian_display(reason).strip()
            if len(reason) < 5:
                messagebox.showwarning("علت اصلاح", "علت اصلاح باید حداقل پنج نویسه باشد.", parent=self.frame)
                return
        PurchaseInvoiceDialog(self.frame, self.service, self.party_service, self.catalog_service,
                              self.financial_setup_service, self.actor_user_id, self.font_family, self.theme_name,
                              lambda updated: self._on_invoice_saved(updated, accounting_revision, reason),
                              existing_invoice=invoice,
                              can_post=("purchases.post" in self.permissions),
                              permissions=self.permissions, confirmed_edit=confirmed_edit,
                              revision_reason=reason,
                              on_confirmed=(self._after_purchase_invoice_confirmed
                                            if actual_status == "پیش‌نویس" and not confirmed_edit else None))

    # Backward-compatible name used by earlier UI tests/integrations.
    def edit_selected_draft(self):
        return self.edit_selected_invoice()

    def confirm_selected(self):
        row = self._selected()
        if not row or self.show_returns:
            return
        if "purchases.post" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز قطعی‌سازی فاکتور خرید را ندارید.", parent=self.frame)
            return
        if row.get("status") != "پیش‌نویس":
            messagebox.showinfo("قطعی‌سازی خرید", "فقط فاکتور پیش‌نویس قابل قطعی‌سازی است.", parent=self.frame)
            return
        if not ask_yes_no("قطعی‌سازی فاکتور خرید",
                          "پس از قطعی‌سازی، ردیف‌های خرید وارد موجودی فروشگاه می‌شوند. اصلاح نسخهٔ قطعی از مسیر ویرایش نسخه‌دار، با ثبت علت و کنترل اسناد وابسته امکان‌پذیر است. ادامه می‌دهید؟",
                          parent=self.frame):
            return
        result = None
        try:
            result = self.service.confirm_invoice(row["id"], self.actor_user_id)
            if result.get("inventory_sync_status") != "ثبت‌شده":
                messagebox.showwarning("فاکتور قطعی شد؛ ثبت موجودی در انتظار است",
                                       "فاکتور قطعی شده است، اما ثبت موجودی هنوز کامل نشده. با گزینه به‌روزرسانی دوباره تلاش کنید.", parent=self.frame)
            else:
                messagebox.showinfo("ثبت خرید", "فاکتور {} قطعی و موجودی آن ثبت شد.".format(
                    to_persian_digits(result["document_no"])), parent=self.frame)
        except Exception as exc:
            messagebox.showerror("قطعی‌سازی فاکتور", str(exc), parent=self.frame)
        self.refresh()
        if result and result.get("status") == "تأییدشده":
            self._after_purchase_invoice_confirmed(result)

    def delete_selected(self):
        row = self._selected()
        if not row or self.show_returns:
            return
        status = str(row.get("status") or "")
        document_no = to_persian_digits(row.get("document_no") or "")
        if status == "پیش‌نویس":
            if not ask_yes_no("حذف پیش‌نویس", "پیش‌نویس فاکتور خرید {} از فهرست فعال خارج شود؟\nسوابق ممیزی حفظ می‌شود.".format(document_no), parent=self.frame):
                return
            try:
                self.service.delete_draft(row["id"], self.actor_user_id)
                self.refresh()
            except Exception as exc:
                messagebox.showerror("حذف پیش‌نویس", str(exc), parent=self.frame)
            return
        if status != "تأییدشده":
            messagebox.showwarning("حذف فاکتور", "فقط پیش‌نویس یا فاکتور قطعیِ بدون پرداخت قابل حذف است.", parent=self.frame)
            return
        reason = simpledialog.askstring(
            "علت حذف فاکتور خرید", "علت حذف فاکتور {} را وارد کنید:".format(document_no),
            initialvalue="ثبت اشتباه فاکتور؛ بدون پرداخت", parent=self.frame)
        if reason is None:
            return
        reason = normalize_persian_display(reason).strip()
        if len(reason) < 5:
            messagebox.showwarning("علت حذف", "علت حذف باید حداقل پنج نویسه داشته باشد.", parent=self.frame)
            return
        if not ask_yes_no(
                "تأیید حذف فاکتور خرید",
                "فاکتور {} از فهرست فعال خارج و سوابق آن حفظ می‌شود.\n"
                "فاکتور دارای پرداخت، برگشت یا استفادهٔ بعدی از موجودی حذف نخواهد شد.\n"
                "آیا ادامه می‌دهید؟".format(document_no), parent=self.frame):
            return
        try:
            result = self.service.delete_unpaid_invoice(row["id"], self.actor_user_id, reason=reason)
            self.refresh()
            if isinstance(result, dict) and result.get("removal_warning"):
                messagebox.showwarning("فاکتور از فهرست فعال خارج شد", result["removal_warning"], parent=self.frame)
            else:
                messagebox.showinfo("حذف فاکتور خرید", "فاکتور {} با حفظ سوابق و بدون پرداخت از فهرست فعال خارج شد.".format(document_no), parent=self.frame)
        except Exception as exc:
            messagebox.showerror("حذف فاکتور خرید", str(exc), parent=self.frame)
            self.refresh()

    def cancel_selected(self):
        # Backward-compatible callback name for older integrations.
        return self.delete_selected()

    def open_return_dialog(self):
        if "purchases.return" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز ثبت برگشت از خرید را ندارید.", parent=self.frame)
            return
        ReturnPurchaseDialog(self.frame, self.service, self.actor_user_id,
                             self.font_family, self.theme_name, self._on_return_saved)

    def _on_return_saved(self, _return_doc):
        self.refresh()

    def _open_html(self, filename, content, attachment_type=None, attachment_id=None, document_label="سند"):
        path = Path(tempfile.gettempdir()) / "RasmeKasebi" / "print" / filename
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            append_attachment_count_note(path, self.attachments_service, attachment_type, attachment_id, document_label)
            open_local_html_file(path)
        except (OSError, ValueError) as exc:
            messagebox.showerror("ساخت یا بازکردن گزارش", "گزارش چاپی آماده نشد.\n{}".format(exc), parent=self.frame)
            return None
        return str(path)

    def _vat_enabled(self):
        getter = getattr(self.financial_setup_service, "get_vat_enabled", None)
        return bool(getter()) if callable(getter) else True

    def _hide_vat_export_columns(self, headers, rows):
        if self._vat_enabled():
            return tuple(headers), [tuple(row) for row in rows]
        hidden = {index for index, label in enumerate(headers)
                  if label in ("مبنای مالیات", "مالیات", "اصلاح مالیات")}
        return (tuple(label for index, label in enumerate(headers) if index not in hidden),
                [tuple(value for index, value in enumerate(row) if index not in hidden)
                 for row in rows])

    def print_selected(self):
        row = self._selected()
        if not row:
            return
        try:
            if self.show_returns:
                doc = self.service.get_return(row["id"])
                resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
                html = build_purchase_return_html(doc, self.theme_name, resolver, show_vat=self._vat_enabled())
                filename = "purchase_return_{}.html".format(uuid.uuid4().hex[:10])
            else:
                doc = self.service.get_invoice(row["id"])
                resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
                html = build_purchase_invoice_html(doc, self.theme_name, resolver, show_vat=self._vat_enabled())
                filename = "purchase_invoice_{}.html".format(uuid.uuid4().hex[:10])
            entity_type = "purchase_return" if self.show_returns else "purchase_invoice"
            label = "برگشت از خرید" if self.show_returns else "فاکتور خرید"
            self._open_html(filename, html, entity_type, row.get("id"), label)
        except Exception as exc:
            messagebox.showerror("چاپ سند", str(exc), parent=self.frame)

    def print_register(self):
        resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
        html = (build_purchase_return_register_html(self.rows, self.theme_name, resolver) if self.show_returns
                else build_purchase_register_html(self.rows, self.theme_name,
                                                  user_display_name_resolver=resolver))
        filename = "purchase_register_{}.html".format(uuid.uuid4().hex[:10])
        self._open_html(filename, html)

    def export_selected_excel(self):
        row = self._selected()
        if not row:
            return
        try:
            if self.show_returns:
                doc = self.service.get_return(row["id"])
                headers = ("شماره برگشت", "تاریخ برگشت", "شماره فاکتور اصلی", "تأمین‌کننده", "کالا", "مقدار برگشتی",
                           "واحد خرید", "وزن برگشتی", "مبلغ خالص", "اصلاح مالیات",
                           "اعتبار تأمین‌کننده", "واحد پول")
                rows = [(to_persian_digits(doc.get("document_no", "")), to_persian_digits(doc.get("jalali_date", "")),
                         to_persian_digits(doc.get("purchase_document_no_snapshot", "")),
                         doc.get("supplier_name_snapshot", ""), line.get("product_name_snapshot", ""),
                         _number_text(line.get("returned_quantity")), line.get("purchase_unit_name_snapshot", ""),
                         _weight_display(line),
                         _number_text(line.get("net_credit_minor")), _number_text(line.get("vat_credit_minor")),
                         _number_text(line.get("supplier_credit_minor")), CURRENCY_TITLES.get(doc.get("base_currency"), ""))
                        for line in doc.get("lines", ())]
                title = "سند برگشت {}".format(to_persian_digits(doc.get("document_no", "")))
            else:
                doc = self.service.get_invoice(row["id"])
                headers = ("نوع ردیف", "شماره فاکتور", "تاریخ شمسی", "تأمین‌کننده", "انبار", "شرح", "علامت بار",
                           "مقدار خرید/مسیر", "واحد", "وزن خریداری‌شده", "روش تبدیل", "قیمت واحد", "واحد مبنای قیمت", "مبلغ ناخالص ردیف", "تخفیف",
                           "مبنای مالیات", "مالیات", "پرداخت‌کننده واقعی", "مسئول نهایی هزینه", "تقسیم سهم", "واحد پول")
                rows = []
                for line in doc.get("lines", ()):
                    price_basis_unit = (
                        line.get("purchase_weight_unit_name_snapshot")
                        if line.get("price_basis_mode", "بسته‌بندی") == "وزن" else
                        line.get("purchase_unit_name_snapshot", "")
                    )
                    rows.append(("کالا", to_persian_digits(doc.get("document_no", "")),
                        to_persian_digits(doc.get("jalali_date", "")), doc.get("supplier_name_snapshot", ""),
                        doc.get("warehouse_name_snapshot", ""), line.get("product_name_snapshot", ""), format_public_cargo_mark_display(line.get("cargo_mark", "")),
                        _number_text(line.get("purchase_quantity")), line.get("purchase_unit_name_snapshot", ""),
                        _weight_display(line), line.get("conversion_mode", ""),
                        _number_text(line.get("unit_price_minor")), price_basis_unit,
                        _number_text(line.get("gross_minor")), _number_text(line.get("line_discount_minor")),
                        _number_text(line.get("net_tax_basis_minor")), _number_text(line.get("vat_amount_minor")),
                        "—", "—", "—", CURRENCY_TITLES.get(doc.get("base_currency"), "")))
                route_labels = {"to_depot": "مسیر اول: محل خرید تا باربری", "depot_to_warehouse": "مسیر دوم: باربری تا انبار"}
                for cost in doc.get("transport_costs", ()):
                    share = ("تأمین‌کننده {}٪ / فروشگاه {}٪".format(
                                to_persian_digits(cost.get("supplier_share_percent", "0")),
                                to_persian_digits(cost.get("shop_share_percent", "0")))
                             if cost.get("bearer_mode") == "مشترک" else cost.get("bearer_mode", ""))
                    rows.append(("هزینه حمل", to_persian_digits(doc.get("document_no", "")),
                        to_persian_digits(doc.get("jalali_date", "")), doc.get("supplier_name_snapshot", ""),
                        doc.get("warehouse_name_snapshot", ""), route_labels.get(cost.get("leg_code"), "هزینه حمل"), "—",
                        to_persian_digits(cost.get("input_value", "0")),
                        "درصد" if cost.get("calculation_mode") == "درصد" else "مبلغ ثابت", "—", "—",
                        _number_text(cost.get("calculation_basis", 0)), "—", _number_text(cost.get("total_amount", 0)),
                        "—", "—", "—", cost.get("actual_payer_type", ""), cost.get("bearer_mode", ""),
                        share, CURRENCY_TITLES.get(doc.get("base_currency"), "")))
                title = "فاکتور خرید {}".format(to_persian_digits(doc.get("document_no", "")))
            resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
            actor_name, registered_at = record_audit_display(doc, resolver)
            headers, rows = self._hide_vat_export_columns(headers, rows)
            headers += ("ثبت‌کننده", "تاریخ و ساعت ثبت")
            rows = [tuple(item) + (actor_name, registered_at) for item in rows]
            path = filedialog.asksaveasfilename(parent=self.frame, title="ذخیره سند خرید در اکسل",
                defaultextension=".xlsx", filetypes=(("فایل صفحه‌گسترده", "*.xlsx"),), initialfile=title + ".xlsx")
            if not path:
                return
            write_xlsx(path, title, headers, rows, self.colors, footer_text=FOOTER_EXCEL_TEXT)
            with zipfile.ZipFile(path) as workbook:
                if workbook.testzip() or not {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"}.issubset(workbook.namelist()):
                    raise ValueError("فایل صفحه‌گسترده ساختار کامل ندارد.")
            messagebox.showinfo("خروجی اکسل", "فایل سند ذخیره شد.\n{}".format(path), parent=self.frame)
        except Exception as exc:
            messagebox.showerror("خروجی اکسل", str(exc), parent=self.frame)

    def export_register(self):
        if self.show_returns:
            headers = ("شماره برگشت", "تاریخ برگشت", "شماره فاکتور اصلی", "تأمین‌کننده", "اعتبار تأمین‌کننده",
                       "واحد پول", "وضعیت", "علت")
            rows = [(to_persian_digits(r.get("document_no", "")), to_persian_digits(r.get("jalali_date", "")),
                     to_persian_digits(r.get("purchase_document_no_snapshot", "")),
                     r.get("supplier_name_snapshot", ""), _number_text(r.get("supplier_credit_minor")),
                     CURRENCY_TITLES.get(r.get("base_currency"), ""), r.get("status", ""), r.get("reason", "")) for r in self.rows]
            title = "برگشت از خرید"
        else:
            headers = ("شماره فاکتور", "تاریخ شمسی", "تأمین‌کننده", "انبار", "جمع ناخالص",
                       "تخفیف ردیف‌ها", "تخفیف کل", "هزینه حمل", "مالیات", "مبلغ نهایی", "واحد پول", "وضعیت")
            rows = [(to_persian_digits(r.get("document_no", "")), to_persian_digits(r.get("jalali_date", "")),
                     r.get("supplier_name_snapshot", ""), r.get("warehouse_name_snapshot", ""),
                     _number_text(r.get("gross_minor")), _number_text(r.get("line_discount_minor")),
                     _number_text(r.get("document_discount_minor")), _number_text(r.get("freight_minor")),
                     _number_text(r.get("vat_amount_minor")), _number_text(r.get("final_amount_minor")),
                     CURRENCY_TITLES.get(r.get("base_currency"), ""), r.get("status", "")) for r in self.rows]
            title = "فهرست خریدها"
        resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
        headers, rows = self._hide_vat_export_columns(headers, rows)
        headers += ("ثبت‌کننده", "تاریخ و ساعت ثبت")
        rows = [tuple(item) + record_audit_display(record, resolver)
                for item, record in zip(rows, self.rows)]
        path = filedialog.asksaveasfilename(parent=self.frame, title="ذخیره گزارش خرید در اکسل",
                                            defaultextension=".xlsx", filetypes=(("فایل صفحه‌گسترده", "*.xlsx"),),
                                            initialfile=title + ".xlsx")
        if not path:
            return
        try:
            write_xlsx(path, title, headers, rows, self.colors, footer_text=FOOTER_EXCEL_TEXT)
            with zipfile.ZipFile(path) as workbook:
                if workbook.testzip() or not {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"}.issubset(workbook.namelist()):
                    raise ValueError("فایل صفحه‌گسترده ساختار کامل ندارد.")
            messagebox.showinfo("خروجی اکسل", "فایل گزارش ذخیره شد.\n{}".format(path), parent=self.frame)
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            messagebox.showerror("خروجی اکسل", str(exc), parent=self.frame)


    def dispose(self):
        """Cancel page-scoped delayed search before its frame is replaced."""
        job = getattr(self, "_search_refresh_job", None)
        self._search_refresh_job = None
        if job is not None:
            try:
                self.frame.after_cancel(job)
            except tk.TclError:
                pass


class PurchaseInvoiceDialog(object):
    """Compact multi-line purchase invoice dialog."""

    def __init__(self, parent, service, party_service, catalog_service, financial_setup_service,
                 actor_user_id, font_family, theme_name, on_saved, existing_invoice=None, can_post=True,
                 proforma_mode=False, permissions=None, confirmed_edit=False, revision_reason="", on_confirmed=None):
        if proforma_mode:
            raise PurchaseValidationError("قابلیت پیش‌فاکتور خرید حذف شده است؛ برای خرید از فاکتور خرید استفاده کنید.")
        self.parent = parent
        self.service = service
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.financial_setup_service = financial_setup_service
        vat_enabled_getter = getattr(financial_setup_service, "get_vat_enabled", None)
        self.vat_enabled = bool(vat_enabled_getter()) if callable(vat_enabled_getter) else True
        effective_rate_getter = getattr(financial_setup_service, "get_effective_vat_rate", None)
        self.effective_vat_rate = str(effective_rate_getter()) if callable(effective_rate_getter) else (
            str(financial_setup_service.get_vat_rate()) if financial_setup_service else "10")
        if not self.vat_enabled:
            self.effective_vat_rate = "0"
        self.actor_user_id = actor_user_id
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_saved = on_saved
        self.on_confirmed = on_confirmed
        self.existing_invoice = existing_invoice
        self.can_post = bool(can_post)
        self.permissions = set(permissions or ())
        self.proforma_mode = bool(proforma_mode)
        self.confirmed_edit = bool(confirmed_edit)
        self.revision_reason = normalize_persian_display(revision_reason or "").strip()
        self.document_type = "purchase_proforma" if self.proforma_mode else "purchase_invoice"
        self.document_prefix = "PFK" if self.proforma_mode else "FKH"
        self.currency = (self.financial_setup_service.get_settings() or {}).get("base_currency", "IRT")
        # Reserve only after the selected party is known, so a custom party code
        # can be embedded in the official document number from the first display.
        self.reserved_document_no = str((self.existing_invoice or {}).get("document_no") or "")
        self.lines = []
        self.editing_line_index = None
        self.valid_until_var = tk.StringVar(value=(self.existing_invoice or {}).get("valid_until", ""))
        # Purchasing selects from the product master only. Unlike sales, it
        # must not require existing warehouse stock or a sellable source lot.
        self.products = purchase_product_candidates(self.catalog_service)
        self.product_map = {record_display_name(p): p for p in self.products}
        self.product_labels = list(self.product_map)
        self.suppliers = self.party_service.list_parties(role="supplier", status="فعال")
        self.supplier_map = {p["display_name"]: p for p in self.suppliers}
        self.warehouses = self.catalog_service.list_warehouses(active_only=True)
        self.warehouse_map = {w["name"]: w for w in self.warehouses}
        self.top = tk.Toplevel(parent)
        self.attachments_service = getattr(parent.winfo_toplevel(), "_rasme_attachment_service", None)
        self.pending_attachment_paths = []
        document_title = "پیش‌فاکتور خرید" if self.proforma_mode else "فاکتور خرید"
        self.top.title(("ویرایش فاکتور (نسخه قطعی)" if self.confirmed_edit else
                        (("ویرایش " if self.existing_invoice else "ثبت ") + document_title)))
        self.top.configure(bg=self.colors["background"])
        self.top.geometry("1120x710")
        self.top.minsize(900, 640)
        self.top.transient(parent.winfo_toplevel())
        # Clamp before creating/focusing form controls; doing it afterward can
        # steal key focus from grouped numeric entries on older Tk/Windows.
        try:
            if (self.top.winfo_screenwidth() < 1160 or self.top.winfo_screenheight() < 800):
                fit_toplevel_to_screen(self.top, 1120, 710, min_width=820, min_height=500)
        except tk.TclError:
            pass
        self.top.grab_set()
        self._build()
        enable_rtl_keyboard_navigation(self.top)
        if self.existing_invoice:
            self._load_existing_invoice()

    def _button(self, parent, title, callback, primary=False, danger=False):
        colors = self.colors
        return tk.Button(
            parent, text=title, command=callback, font=(self.font_family, 8, "bold"),
            bg=colors["danger"] if danger else (colors["accent"] if primary else colors["surface"]),
            fg="#FFFFFF" if primary or danger else colors["text"],
            activebackground=colors["navy"], activeforeground="#FFFFFF",
            relief="flat" if primary or danger else "solid", bd=0 if primary or danger else 1,
            padx=8, pady=3, cursor="hand2",
        )

    def _label(self, parent, text, row, col, span=1):
        caption = build_rtl_field_caption(parent, text, self.font_family, 8,
                                          self.colors["surface"], self.colors["text"])
        caption.grid(row=row, column=col, columnspan=span, sticky="e", padx=4, pady=3)
        return caption

    def _entry(self, parent, variable, width=15):
        entry = ttk.Entry(parent, textvariable=variable, width=width, justify="right", font=(self.font_family, 9))
        bind_persian_input(entry, live=False)
        return entry

    def _field_cell(self, parent, label, widget, row, column, span=1):
        # Label is placed immediately to the right of its own field. Widgets
        # keep their Tk parent so the container never mixes pack and grid.
        label_widget = build_rtl_field_caption(
            parent, label, self.font_family, 8, self.colors["surface"], self.colors["text"],
            bold=True, ensure_colon=False,
        )
        label_column = column + max(1, span) - 1
        # Label columns keep their natural requested width; value columns take
        # the remaining space.  This prevents the old equal-width grid from
        # pushing captions far away from their own inputs.
        parent.grid_columnconfigure(label_column, weight=0)
        for value_column in range(column, label_column):
            parent.grid_columnconfigure(value_column, weight=1)
        label_widget.grid(row=row, column=label_column, sticky="e", padx=(2, 1), pady=2)
        widget.grid(row=row, column=column, columnspan=max(1, span - 1), sticky="ew",
                    padx=(1, 2), pady=2, ipady=1)
        return label_widget

    def _picker_field(self, parent, variable, callback, button_text="جست‌وجو", width=18):
        """Build a readonly value field plus a picker button, matching the cargo-owner selector."""
        host = tk.Frame(parent, bg=self.colors["surface"])
        entry = ttk.Entry(host, textvariable=variable, width=width, state="readonly",
                          justify="right", font=(self.font_family, 8))
        entry.pack(side="right", fill="x", expand=True, padx=(2, 0))
        button = self._button(host, button_text, callback)
        button.pack(side="left", padx=(4, 0), fill="y")
        return host, entry, button

    def _set_picker_enabled(self, button, enabled):
        try:
            button.configure(state="normal" if enabled else "disabled")
        except Exception:
            pass

    def _quick_add_supplier(self):
        if "parties.create" not in self.permissions:
            return
        open_party_quick_add(
            self.top, self.party_service, "supplier", self.actor_user_id,
            self._on_supplier_chosen, self.font_family, self.theme_name,
        )

    def _choose_supplier(self):
        open_party_picker(
            self.top, self.party_service, self._on_supplier_chosen,
            role="supplier", font_family=self.font_family, theme_name=self.theme_name,
            actor_user_id=self.actor_user_id, permissions=self.permissions,
        )

    def _on_supplier_chosen(self, record):
        selected = next((party for party in self.suppliers if str(party.get("id")) == str(record.get("id"))), None)
        if selected is None and record:
            selected = dict(record)
            self.suppliers.append(selected)
        if selected:
            self.supplier_map = {name: party for name, party in self.supplier_map.items()
                                 if str(party.get("id")) != str(selected.get("id"))}
            self.supplier_map[selected["display_name"]] = selected
            self.supplier_var.set(selected["display_name"])
            self._refresh_reserved_number_for_date()

    def _quick_add_warehouse(self):
        if "warehouses.manage" not in self.permissions:
            return
        open_warehouse_quick_add(
            self.top, self.catalog_service, self.actor_user_id,
            self._on_warehouse_chosen, self.font_family, self.theme_name,
        )

    def _choose_warehouse(self):
        open_warehouse_picker(
            self.top, self.catalog_service, self._on_warehouse_chosen,
            font_family=self.font_family, theme_name=self.theme_name,
            actor_user_id=self.actor_user_id, permissions=self.permissions,
        )

    def _on_warehouse_chosen(self, record):
        selected = next((item for item in self.warehouses if str(item.get("id")) == str(record.get("id"))), None)
        if selected is None and record:
            selected = dict(record)
            self.warehouses.append(selected)
        if selected:
            self.warehouse_map = {name: item for name, item in self.warehouse_map.items()
                                  if str(item.get("id")) != str(selected.get("id"))}
            self.warehouse_map[selected["name"]] = selected
            self.warehouse_var.set(selected["name"])

    def _quick_add_product(self):
        if "products.create" not in self.permissions:
            return
        open_product_quick_add(
            self.top, self.catalog_service, self.actor_user_id,
            self._on_product_chosen, self.font_family, self.theme_name,
        )

    def _choose_product(self):
        open_purchase_product_picker(
            self.top, self.catalog_service, self._on_product_chosen,
            font_family=self.font_family, theme_name=self.theme_name,
            actor_user_id=self.actor_user_id, permissions=self.permissions,
        )

    def _on_product_chosen(self, record):
        selected = next((product for product in self.products
                         if str(product.get("id")) == str(record.get("id"))), None)
        if selected is None and record:
            selected = dict(record)
            self.products.append(selected)
        if not selected:
            return
        label = next((name for name, product in self.product_map.items()
                      if str(product.get("id")) == str(selected.get("id"))), None)
        if label is None:
            label = record_display_name(selected) or "کالا"
            self.product_map[label] = selected
            self.product_labels.append(label)
        self.product_var.set(label)
        self._on_product_changed()

    def _unit_picker_records(self):
        records = []
        for label, option in getattr(self, "unit_options", {}).items():
            record = dict(option)
            record["id"] = str(option.get("unit_id") or option.get("id") or label)
            record["picker_id"] = record["id"]
            record["label"] = label
            record["name"] = option.get("unit_name") or option.get("name") or label
            record["symbol"] = option.get("unit_symbol") or option.get("symbol") or ""
            record["dimension"] = option.get("dimension") or "—"
            records.append(record)
        return records

    def _choose_purchase_unit(self):
        records = self._unit_picker_records()
        if not records:
            messagebox.showinfo("انتخاب واحد خرید", "ابتدا کالا را انتخاب کنید تا واحدهای مجاز آن نمایش داده شوند.", parent=self.top)
            return
        open_unit_picker(self.top, records, self._on_purchase_unit_chosen,
                         title="انتخاب واحد خرید کالا", font_family=self.font_family,
                         theme_name=self.theme_name)

    def _on_purchase_unit_chosen(self, record):
        label = str(record.get("label") or record.get("name") or "")
        if label in getattr(self, "unit_options", {}):
            self.unit_var.set(label)
            self.unit_value_entry.configure(state="normal")
            self.unit_value_entry.delete(0, "end")
            self.unit_value_entry.insert(0, label)
            self.unit_value_entry.configure(state="readonly")
            self._refresh_weight_controls()

    def _choose_weight_unit(self):
        records = [dict(item) for item in getattr(self, "weight_units", {}).values()]
        if not records:
            return
        open_unit_picker(self.top, records, self._on_weight_unit_chosen,
                         title="انتخاب واحد وزن خریداری‌شده", font_family=self.font_family,
                         theme_name=self.theme_name)

    def _price_basis_caption(self):
        weight_unit = normalize_persian_display(
            self.weight_unit_var.get() if hasattr(self, "weight_unit_var") else ""
        ).strip()
        package = getattr(self, "selected_package", None)
        base_unit = getattr(self, "current_base_unit", {}) or {}
        if package:
            return "قیمت هر بسته ({})".format(CURRENCY_TITLES.get(self.currency, ""))
        basis = weight_unit or "واحد وزن"
        return "قیمت هر {} ({})".format(basis, CURRENCY_TITLES.get(self.currency, ""))

    def _update_price_basis_caption(self):
        caption = getattr(self, "price_cell", None)
        if caption is not None:
            caption.set_text(self._price_basis_caption())

    def _on_weight_unit_chosen(self, record):
        selected = next((item for item in self.weight_units.values()
                         if str(item.get("id")) == str(record.get("id"))), None)
        if selected:
            self.weight_unit_var.set(selected.get("name", ""))
            self.weight_unit_value_entry.configure(state="normal")
            self.weight_unit_value_entry.delete(0, "end")
            self.weight_unit_value_entry.insert(0, selected.get("name", ""))
            self.weight_unit_value_entry.configure(state="readonly")
            self._refresh_weight_controls()
            self._update_price_basis_caption()

    def _choose_valid_until(self):
        JalaliCalendarPopup(
            self.top, self.valid_until_var.get(),
            on_select=lambda value: self.valid_until_var.set(value),
            font_family=self.font_family, theme_name=self.theme_name,
        )

    def _bind_search_combo(self, combo, variable, original_values, search_index=None):
        """Bind a real live filter to a combobox, including writes/pastes.

        A trace is the primary trigger (rather than KeyRelease alone), so
        keyboard entry, paste, programmatic value changes and Persian-digit
        normalization all run the exact same search path.  Zero matches stay
        empty instead of silently restoring every option.
        """
        values = list(original_values or ())
        index = dict(search_index or {})
        state = getattr(combo, "_rasme_search_state", None)
        if state is None:
            state = {"values": [], "index": {}, "updating": False, "trace_id": None,
                     "last_selected": ""}
            combo._rasme_search_state = state

            def apply_filter(*_args):
                if state["updating"]:
                    return
                query = variable.get()
                current = list(state["values"])
                if not str(query or "").strip():
                    matches = current
                else:
                    matches = [
                        value for value in current
                        if search_matches(query, value, *state["index"].get(value, ()))
                    ]
                state["updating"] = True
                try:
                    combo.configure(values=tuple(matches))
                finally:
                    state["updating"] = False
                state["last_matches"] = tuple(matches)

            def restore_options():
                query = str(variable.get() or "").strip()
                if not query or query == state.get("last_selected"):
                    combo.configure(values=tuple(state["values"]))
                else:
                    apply_filter()

            def mark_selection(_event=None):
                selected = str(variable.get() or "")
                if selected in state["values"]:
                    state["last_selected"] = selected
                combo.after_idle(restore_options)

            state["apply_filter"] = apply_filter
            state["restore_options"] = restore_options
            state["mark_selection"] = mark_selection
            state["trace_id"] = variable.trace_add("write", apply_filter)
            combo.bind("<KeyRelease>", apply_filter, add="+")
            combo.configure(postcommand=restore_options)
            combo.bind("<FocusIn>", lambda _event: restore_options(), add="+")
            combo.bind("<Return>", mark_selection, add="+")
            combo.bind("<<ComboboxSelected>>", mark_selection, add="+")
            bind_persian_input(combo, live=False)
            try:
                from rasme_kasebi_persian.ui.keyboard_focus import keep_keyboard_focus_on_click
                keep_keyboard_focus_on_click(combo)
            except Exception:
                pass

        state["values"] = values
        state["index"] = index
        current_selection = str(variable.get() or "")
        state["last_selected"] = current_selection if current_selection in values else ""
        combo.configure(state="normal", values=tuple(values))
        state["apply_filter"]()
        return state

    def _build(self):
        # Keep save/post/close actions at the top; the long form scrolls below.
        actions = tk.Frame(self.top, bg=self.colors["background"],
                           highlightbackground=self.colors["border"], highlightthickness=1)
        self.actions_frame = actions
        actions.pack(side="top", fill="x", padx=8, pady=(5, 2))
        if self.confirmed_edit:
            self._button(actions, "ذخیره و قطعی‌سازی اصلاحات", lambda: self.submit(True), primary=True).pack(side="right", padx=4, pady=4)
        else:
            self._button(actions, ("ذخیره پیش‌نویس" if not self.proforma_mode else "ذخیره پیش‌نویس پیش‌فاکتور"),
                         lambda: self.submit(False)).pack(side="right", padx=4, pady=4)
            if self.can_post:
                action_label = "صدور پیش‌فاکتور" if self.proforma_mode else "ثبت و قطعی‌سازی"
                self._button(actions, action_label, lambda: self.submit(True), primary=True).pack(side="right", padx=4, pady=4)
        self.attachments_button = build_rtl_caption_button(
            actions, "مدارک مستند (اختیاری)", self.choose_pending_attachments,
            self.font_family, 8, self.colors["accent"], "#FFFFFF",
            self.colors.get("navy_2", self.colors["accent"]),
            self.colors.get("navy", self.colors["accent"]),
            border=self.colors.get("border"), padx=9, pady=4,
        )
        self.attachments_button.pack(side="right", padx=4, pady=4)
        self.attachments_count_var = tk.StringVar(master=actions, value="")
        tk.Label(actions, textvariable=self.attachments_count_var, bg=self.colors["background"],
                 fg=self.colors["muted"], font=(self.font_family, 8), anchor="e").pack(
            side="right", padx=(2, 5), pady=4)
        self._button(actions, "بستن", self.top.destroy).pack(side="left", padx=4, pady=4)

        scroll_host = tk.Frame(self.top, bg=self.colors["background"])
        scroll_host.pack(side="top", fill="both", expand=True)
        self.form_canvas = tk.Canvas(scroll_host, bg=self.colors["background"], highlightthickness=0, bd=0)
        self.form_scrollbar = ttk.Scrollbar(scroll_host, orient="vertical", command=self.form_canvas.yview)
        self.form_canvas.configure(yscrollcommand=self.form_scrollbar.set)
        self.form_scrollbar.pack(side="right", fill="y")
        self.form_canvas.pack(side="left", fill="both", expand=True)
        self.form_body = tk.Frame(self.form_canvas, bg=self.colors["background"])
        self._form_window = self.form_canvas.create_window((0, 0), window=self.form_body, anchor="nw")
        self.form_body.bind("<Configure>", lambda _e: self.form_canvas.configure(scrollregion=self.form_canvas.bbox("all")), add="+")
        self.form_canvas.bind("<Configure>", lambda e: self.form_canvas.itemconfigure(self._form_window, width=max(1, e.width)), add="+")

        head = tk.Frame(self.form_body, bg=self.colors["background"])
        head.pack(fill="x", padx=10, pady=7)
        document_title = "پیش‌فاکتور خرید" if self.proforma_mode else "فاکتور خرید"
        tk.Label(head, text=("ویرایش نسخه قطعی " if self.confirmed_edit else (("ویرایش " if self.existing_invoice else "ثبت ") + document_title)),
                 bg=self.colors["background"], fg=self.colors["navy"], font=(self.font_family, 13, "bold"), anchor="e").pack(side="right")
        tk.Label(head, text="شماره سند به‌صورت خودکار رزرو شده و قابل تغییر نیست.",
                 bg=self.colors["background"], fg=self.colors["muted"], font=(self.font_family, 8), anchor="e", justify="right").pack(side="left")

        header = tk.LabelFrame(self.form_body, text=("مشخصات پیش‌فاکتور" if self.proforma_mode else "مشخصات فاکتور"), bg=self.colors["surface"], fg=self.colors["navy"],
                               font=(self.font_family, 9, "bold"), bd=1, relief="solid", labelanchor="ne")
        header.pack(fill="x", padx=8, pady=3)
        for col in range(6):
            # RTL field pair: value expands, caption stays compact.
            header.grid_columnconfigure(col, weight=1 if col % 2 == 0 else 0)
        existing = self.existing_invoice or {}
        supplier_label = next((name for name, party in self.supplier_map.items()
                               if str(party["id"]) == str(existing.get("supplier_party_id"))),
                              self.suppliers[0]["display_name"] if self.suppliers else "")
        warehouse_label = next((name for name, item in self.warehouse_map.items()
                                if str(item["id"]) == str(existing.get("warehouse_id"))),
                               self.warehouses[0]["name"] if self.warehouses else "")
        self.supplier_var = tk.StringVar(value=supplier_label)
        self.warehouse_var = tk.StringVar(value=warehouse_label)
        self.date_var = tk.StringVar(value=to_persian_digits(existing.get("jalali_date") or format_jalali(date.today(), persian_digits=True)))
        self.valid_until_var.set(to_persian_digits(existing.get("valid_until", "")))
        self.notes_var = tk.StringVar(value=existing.get("notes", ""))
        self.supplier_host, self.supplier_combo, self.supplier_pick_button = self._picker_field(
            header, self.supplier_var, self._choose_supplier, width=24)
        if "parties.create" in self.permissions:
            self.supplier_add_button = self._button(
                self.supplier_host, "افزودن تأمین‌کننده", self._quick_add_supplier, primary=True,
            )
            self.supplier_add_button.pack(side="left", padx=(4, 0), fill="y")
        self._field_cell(header, "تأمین‌کننده", self.supplier_host, 0, 4, 2)
        self.warehouse_host, self.warehouse_combo, self.warehouse_pick_button = self._picker_field(
            header, self.warehouse_var, self._choose_warehouse, width=20)
        if "warehouses.manage" in self.permissions:
            self.warehouse_add_button = self._button(
                self.warehouse_host, "افزودن انبار", self._quick_add_warehouse, primary=True,
            )
            self.warehouse_add_button.pack(side="left", padx=(4, 0), fill="y")
        self._field_cell(header, "انبار مقصد", self.warehouse_host, 0, 2, 2)
        date_entry = self._entry(header, self.date_var, 14)
        date_entry.bind("<FocusOut>", self._refresh_reserved_number_for_date, add="+")
        self._field_cell(header, "تاریخ شمسی", date_entry, 0, 0, 2)
        number_value = to_persian_digits(existing.get("document_no") or self.reserved_document_no)
        self.document_no_var = tk.StringVar(value=number_value)
        document_no_entry = ttk.Entry(header, textvariable=self.document_no_var, width=28, state="readonly",
                                      justify="right", font=(self.font_family, 9, "bold"))
        self._field_cell(header, "شماره فاکتور (تولید خودکار)", document_no_entry, 1, 4, 2)
        self.document_no_entry = document_no_entry
        try:
            self.supplier_combo.bind("<<ComboboxSelected>>", self._refresh_reserved_number_for_date, add="+")
        except Exception:
            pass
        notes = self._entry(header, self.notes_var, 60)
        self._field_cell(header, "توضیحات", notes, 1, 0, 4)
        if self.proforma_mode:
            valid_until_host = tk.Frame(header, bg=self.colors["surface"])
            valid_until_entry = ttk.Entry(valid_until_host, textvariable=self.valid_until_var,
                                          width=14, state="readonly", justify="right",
                                          font=(self.font_family, 9))
            valid_until_entry.pack(side="right", fill="x", expand=True, padx=(2, 0))
            self._button(valid_until_host, "انتخاب تاریخ", self._choose_valid_until).pack(side="left", padx=(4, 0))
            self._field_cell(header, "تاریخ اعتبار تا", valid_until_host, 2, 4, 2)

        linebox = tk.LabelFrame(self.form_body, text="افزودن ردیف کالا", bg=self.colors["surface"], fg=self.colors["navy"],
                                font=(self.font_family, 9, "bold"), bd=1, relief="solid", labelanchor="ne")
        self.linebox = linebox  # Stable reference for layout diagnostics and UI regression tests.
        linebox.pack(fill="x", padx=8, pady=3)
        for col in range(4):
            # Do not force label and value columns into equal widths.
            linebox.grid_columnconfigure(col, weight=1 if col % 2 == 0 else 0)
        self.product_var = tk.StringVar(value=self.product_labels[0] if self.product_labels else "")
        self.unit_var = tk.StringVar(value="")
        self.quantity_var = tk.StringVar(value="")
        self.base_quantity_var = tk.StringVar(value="")
        self.weight_unit_var = tk.StringVar(value="")
        self.price_var = tk.StringVar(value="")
        self.line_discount_var = tk.StringVar(value="0")
        self.cargo_mark_var = tk.StringVar(value="")
        self.package_var = tk.StringVar(value="")
        self.package_map = {}
        self.selected_package = None
        configured_rate = self.effective_vat_rate
        self.vat_rate_var = tk.StringVar(value=format_decimal_persian(Decimal(str(configured_rate))) + "٪")
        self.tax_var = tk.StringVar(value="مشمول")

        self.product_host = tk.Frame(linebox, bg=self.colors["surface"])
        product_control_row = tk.Frame(self.product_host, bg=self.colors["surface"])
        product_control_row.pack(fill="x", expand=True)
        self.product_combo = ttk.Entry(
            product_control_row, textvariable=self.product_var, width=24, state="readonly",
            justify="right", font=(self.font_family, 8),
        )
        self.product_combo.pack(side="right", fill="x", expand=True, padx=(2, 0))
        self.product_pick_button = self._button(
            product_control_row, "انتخاب کالا", self._choose_product,
        )
        self.product_pick_button.pack(side="left", padx=(4, 0), fill="y")
        if "products.create" in self.permissions:
            self.product_add_button = self._button(
                self.product_host, "افزودن کالا", self._quick_add_product, primary=True,
            )
            # A dedicated full-width action row prevents the button from being
            # compressed by the product entry, picker and narrow form columns.
            self.product_add_button.configure(width=14, padx=8, pady=4, wraplength=180,
                                              justify="center", anchor="center")
            self.product_add_button.pack(side="bottom", fill="x", padx=2, pady=(3, 1))
        self._field_cell(linebox, "کالا", self.product_host, 0, 2, 2)

        self.unit_host, self.unit_combo, self.unit_pick_button = self._picker_field(
            linebox, self.unit_var, self._choose_purchase_unit, button_text="انتخاب واحد", width=15)
        self.unit_value_entry = self.unit_combo  # compatibility alias for form tests
        self._set_picker_enabled(self.unit_pick_button, False)
        self._field_cell(linebox, "واحد خرید", self.unit_host, 0, 0, 2)

        self.quantity_entry = self._entry(linebox, self.quantity_var, 12)
        self.quantity_entry.bind("<KeyRelease>", lambda _e: self._refresh_weight_controls(), add="+")
        self._field_cell(linebox, "تعداد / مقدار خرید", self.quantity_entry, 1, 2, 2)

        weight_host = tk.Frame(linebox, bg=self.colors["surface"])
        self.weight_entry = self._entry(weight_host, self.base_quantity_var, 12)
        bind_persian_input(self.weight_entry, live=False)
        list_units = getattr(self.catalog_service, "list_units", None)
        available_units = list_units(active_only=True) if callable(list_units) else []
        # The measurement selector is intentionally not limited to the "weight"
        # dimension.  The operator may choose any active unit registered in the
        # catalog; conversion is validated against the product's unit mapping
        # before a variable-measure purchase is posted.
        self.weight_units = {
            normalize_persian_display(u.get("name", "")): dict(u)
            for u in available_units if u.get("is_active", 1)
            and normalize_persian_display(u.get("name", "")).strip()
        }
        base_weight_name = ""
        if self.product_labels:
            initial_product = self.product_map.get(self.product_var.get())
            base_unit = self.catalog_service.get_unit(initial_product.get("base_unit_id")) if initial_product else None
            if base_unit:
                base_weight_name = normalize_persian_display(base_unit.get("name", ""))
                if base_weight_name:
                    self.weight_units.setdefault(base_weight_name, base_unit)
        if base_weight_name not in self.weight_units and self.weight_units:
            base_weight_name = next(iter(self.weight_units))
        self.weight_unit_var.set(base_weight_name)
        self.weight_unit_host, self.weight_unit_value_entry, self.weight_unit_pick_button = self._picker_field(
            weight_host, self.weight_unit_var, self._choose_weight_unit, button_text="انتخاب واحد وزن", width=10)
        self.weight_unit_combo = self.weight_unit_value_entry  # compatibility alias for form tests
        self.weight_unit_host.pack(side="left", fill="x", expand=True)
        self.weight_entry.pack(side="right", fill="x", expand=True)
        self.weight_hint_var = tk.StringVar(value="")
        self.weight_hint_label = tk.Label(
            weight_host, textvariable=self.weight_hint_var,
            font=(self.font_family, 7), bg=self.colors["surface"],
            fg=self.colors["muted"], anchor="e", justify="right",
        )
        self.weight_hint_label.pack(side="bottom", fill="x", padx=2, pady=(2, 0))
        self.weight_cell = self._field_cell(linebox, "وزن خریداری‌شده", weight_host, 1, 0, 2)
        self.weight_entry.configure(state="disabled")
        self._set_picker_enabled(self.weight_unit_pick_button, False)

        self.package_combo = ttk.Combobox(linebox, textvariable=self.package_var, values=(),
                                          state="disabled", justify="right", font=(self.font_family, 8))
        configure_rtl_combobox(self.package_combo, self.font_family, 8, self.theme_name, self.colors)
        self.package_combo.bind("<<ComboboxSelected>>", self._on_package_selected, add="+")
        self._field_cell(linebox, "بسته‌بندی آماده (اختیاری)", self.package_combo, 2, 0, 4)

        self.price_entry = self._entry(linebox, self.price_var, 12)
        bind_grouped_amount_entry(self.price_entry)
        self.price_cell = self._field_cell(
            linebox, self._price_basis_caption(), self.price_entry, 3, 2, 2)
        self.discount_entry = self._entry(linebox, self.line_discount_var, 12)
        bind_grouped_amount_entry(self.discount_entry)
        self._field_cell(linebox, "تخفیف ردیف ({})".format(CURRENCY_TITLES.get(self.currency, "")), self.discount_entry, 3, 0, 2)
        self.vat_entry = ttk.Entry(linebox, textvariable=self.vat_rate_var, width=8, state="readonly",
                                   justify="right", font=(self.font_family, 9, "bold"))
        self.vat_caption = self._field_cell(linebox, "مالیات بر ارزش افزوده", self.vat_entry, 4, 2, 2)
        self.tax_combo = ttk.Combobox(linebox, textvariable=self.tax_var, values=("مشمول", "معاف", "خارج از شمول"),
                                      state="readonly", justify="right", font=(self.font_family, 8), width=13)
        configure_rtl_combobox(self.tax_combo, self.font_family, 8, self.theme_name, self.colors)
        self.tax_caption = self._field_cell(linebox, "طبقه مالیاتی", self.tax_combo, 4, 0, 2)
        if not self.vat_enabled:
            self.vat_entry.grid_remove()
            self.vat_caption.grid_remove()
            self.tax_combo.grid_remove()
            self.tax_caption.grid_remove()

        self.cargo_mark_entry = self._entry(linebox, self.cargo_mark_var, 20)
        self._field_cell(linebox, "علامت بار (اختیاری)", self.cargo_mark_entry, 5, 2, 2)

        self.actual_base_quantity_var = tk.StringVar(value="")
        self.actual_base_quantity_entry = self._entry(linebox, self.actual_base_quantity_var, 13)
        self.actual_base_quantity_cell = self._field_cell(
            linebox, "مقدار واقعی به واحد پایه", self.actual_base_quantity_entry, 5, 0, 2)
        self.actual_base_quantity_entry.grid_remove()
        self.actual_base_quantity_cell.grid_remove()

        # Stable action rows matching the sales form: Add/Edit first,
        # Remove below.  The grid remains fixed after package selection.
        self.add_line_button = self._button(linebox, "افزودن ردیف کالا", self.add_line, primary=True)
        self.add_line_button.grid(row=6, column=2, columnspan=2, sticky="nsew", padx=4, pady=(4, 3), ipady=3)
        self.edit_line_button = self._button(linebox, "ویرایش ردیف انتخابی", self.edit_selected_line)
        self.edit_line_button.grid(row=6, column=0, columnspan=2, sticky="nsew", padx=4, pady=(4, 3), ipady=3)
        self.remove_line_button = self._button(linebox, "حذف ردیف انتخابی", self.remove_selected_line, danger=True)
        self.remove_line_button.grid(row=7, column=0, columnspan=4, sticky="nsew", padx=4, pady=(3, 6), ipady=3)
        linebox.grid_rowconfigure(6, minsize=34, weight=0)
        linebox.grid_rowconfigure(7, minsize=34, weight=0)

        self._build_transport_costs()

        line_table_host = tk.Frame(self.form_body, bg=self.colors["background"])
        line_table_host.pack(fill="both", expand=True, padx=10, pady=4)
        columns = ("vat", "discount", "price", "weight", "quantity", "unit", "mark", "product", "row")
        if not self.vat_enabled:
            columns = tuple(column for column in columns if column != "vat")
        style, _ = configure_kodkhoda_treeview(self.form_body, self.font_family, self.theme_name, "PurchaseLines")
        self.line_tree = ttk.Treeview(line_table_host, columns=columns, show="headings", style=style, height=5)
        labels = {"vat": "مالیات بر ارزش افزوده", "discount": "تخفیف", "price": "قیمت هر واحد وزن",
                  "weight": "وزن خریداری‌شده", "quantity": "مقدار خرید", "unit": "واحد خرید",
                  "mark": "علامت بار", "product": "کالا", "row": "ردیف"}
        # Keep enough width for a complete weight price such as
        # «۱۰۰٬۰۰۰ تومان / هر کیلوگرم» without forcing horizontal scrolling.
        widths = {"vat": 105, "discount": 95, "price": 165, "weight": 120, "quantity": 85,
                  "unit": 85, "mark": 105, "product": 155, "row": 45}
        for col in columns:
            self.line_tree.heading(col, text=labels[col], anchor="e")
            self.line_tree.column(col, width=widths[col], minwidth=55, anchor="e", stretch=col == "product")
        configure_kodkhoda_tree_rows(self.line_tree, self.theme_name)
        self.line_tree.pack(fill="both", expand=True)
        self.line_tree.bind("<Double-1>", lambda _event: self.edit_selected_line(), add="+")
        bottom = tk.Frame(self.form_body, bg=self.colors["background"])
        bottom.pack(fill="x", padx=10, pady=4)
        self.document_discount_var = tk.StringVar(value=str(existing.get("document_discount_minor", 0)))
        document_discount_entry = self._entry(bottom, self.document_discount_var, 15)
        bind_grouped_amount_entry(document_discount_entry)
        document_discount_entry.pack(side="right", padx=3, ipady=2)
        build_rtl_field_caption(
            bottom, "تخفیف کل فاکتور ({})".format(CURRENCY_TITLES.get(self.currency, "")),
            self.font_family, 8, self.colors["background"], self.colors["text"], bold=True,
        ).pack(side="right", padx=(9, 2))
        tk.Label(bottom, text="تمام مبالغ به {} و با ارقام فارسی نمایش داده می‌شوند.".format(CURRENCY_TITLES.get(self.currency, "")),
                 bg=self.colors["background"], fg=self.colors["muted"], font=(self.font_family, 8), anchor="e", justify="right").pack(side="left", padx=4)

        if self.product_labels:
            self._on_product_changed()
        bind_mousewheel_scrolling(self.line_tree, self.form_body)
        bind_mousewheel_scrolling(self.form_canvas, self.form_body)
        if not self.existing_invoice:
            self._refresh_reserved_number_for_date()

    def _build_transport_costs(self):
        self.transport_vars = {}
        section = tk.LabelFrame(self.form_body, text="هزینه‌های حمل دو مسیر", bg=self.colors["surface"],
                                fg=self.colors["navy"], font=(self.font_family, 8, "bold"),
                                bd=1, relief="solid", labelanchor="ne")
        section.pack(fill="x", padx=10, pady=3)
        section.grid_columnconfigure(0, weight=1)
        section.grid_columnconfigure(1, weight=1)
        # In RTL layout, route one is placed in the right panel and route two
        # in the left panel. Keep the logical leg codes unchanged in storage.
        routes = (("to_depot", "مسیر اول: محل خرید تا باربری"),
                  ("depot_to_warehouse", "مسیر دوم: باربری تا انبار"))
        for route_index, (code, title) in enumerate(routes):
            column = 1 - route_index
            box = tk.LabelFrame(section, text=title, bg=self.colors["surface"], fg=self.colors["text"],
                                font=(self.font_family, 8, "bold"), bd=1, relief="groove", labelanchor="ne")
            box.grid(row=0, column=column, sticky="nsew", padx=3, pady=3)
            box.grid_columnconfigure(0, weight=1)
            box.grid_columnconfigure(2, weight=1)
            fields = {
                "mode": tk.StringVar(master=box, value="مبلغ ثابت"),
                "value": tk.StringVar(master=box, value="۰"),
                "basis": tk.StringVar(master=box, value="۰"),
                "payer": tk.StringVar(master=box, value="فروشگاه"),
                "bearer": tk.StringVar(master=box, value="فروشگاه"),
                "allocation": tk.StringVar(master=box, value="درصد"),
                "supplier_share": tk.StringVar(master=box, value="۰"),
                "shop_share": tk.StringVar(master=box, value="۱۰۰"),
                "share_touched": False,
            }
            build_rtl_field_caption(box, "روش محاسبه", self.font_family, 7,
                                    self.colors["surface"], self.colors["text"]).grid(
                row=0, column=3, sticky="e", padx=3, pady=2)
            mode = ttk.Combobox(box, textvariable=fields["mode"], values=("مبلغ ثابت", "درصد"), state="readonly",
                                justify="right", width=10, font=(self.font_family, 8))
            mode.grid(row=0, column=2, sticky="ew", padx=2, pady=2)
            configure_rtl_combobox(mode, self.font_family, 8, self.theme_name, self.colors)
            value_label = build_rtl_field_caption(box, "مبلغ حمل", self.font_family, 7,
                                                  self.colors["surface"], self.colors["text"])
            value_label.grid(row=0, column=1, sticky="e", padx=3, pady=2)
            value = self._entry(box, fields["value"], 12)
            value.grid(row=0, column=0, sticky="ew", padx=2, pady=2)
            bind_grouped_amount_entry(value, should_format=lambda f=fields: f["mode"].get() == "مبلغ ثابت")
            basis_label = build_rtl_field_caption(box, "مبلغ مبنا", self.font_family, 7,
                                                  self.colors["surface"], self.colors["text"], bold=False)
            basis_label.grid(row=1, column=3, sticky="e", padx=3, pady=2)
            basis = self._entry(box, fields["basis"], 12)
            basis.grid(row=1, column=2, sticky="ew", padx=2, pady=2)
            bind_grouped_amount_entry(basis)
            build_rtl_field_caption(box, "پرداخت اولیه", self.font_family, 7,
                                    self.colors["surface"], self.colors["text"], bold=False).grid(
                row=1, column=1, sticky="e", padx=3, pady=2)
            payer = ttk.Combobox(box, textvariable=fields["payer"], values=("فروشگاه", "تأمین‌کننده"), state="readonly",
                                 justify="right", width=12, font=(self.font_family, 8))
            payer.grid(row=1, column=0, sticky="ew", padx=2, pady=2)
            configure_rtl_combobox(payer, self.font_family, 8, self.theme_name, self.colors)
            build_rtl_field_caption(box, "مسئول نهایی هزینه", self.font_family, 7,
                                    self.colors["surface"], self.colors["text"]).grid(
                row=2, column=3, sticky="e", padx=3, pady=2)
            bearer = ttk.Combobox(box, textvariable=fields["bearer"], values=("فروشگاه", "تأمین‌کننده", "مشترک"),
                                  state="readonly", justify="right", width=12, font=(self.font_family, 8))
            bearer.grid(row=2, column=2, sticky="ew", padx=2, pady=2)
            configure_rtl_combobox(bearer, self.font_family, 8, self.theme_name, self.colors)
            build_rtl_field_caption(box, "روش تقسیم", self.font_family, 7,
                                    self.colors["surface"], self.colors["text"], bold=False).grid(
                row=2, column=1, sticky="e", padx=3, pady=2)
            allocation = ttk.Combobox(box, textvariable=fields["allocation"], values=("درصد", "مبلغ ثابت"),
                                      state="readonly", justify="right", width=10, font=(self.font_family, 8))
            allocation.grid(row=2, column=0, sticky="ew", padx=2, pady=2)
            configure_rtl_combobox(allocation, self.font_family, 8, self.theme_name, self.colors)
            shared = tk.Frame(box, bg=self.colors["accent_soft"], highlightbackground=self.colors["border"], highlightthickness=1)
            shared.grid(row=3, column=0, columnspan=4, sticky="ew", padx=2, pady=2)
            shared.grid_columnconfigure(0, weight=1); shared.grid_columnconfigure(2, weight=1)
            supplier_label = build_rtl_field_caption(shared, "سهم تأمین‌کننده (٪)", self.font_family, 7,
                                                      self.colors["accent_soft"], self.colors["text"], bold=False)
            supplier_label.grid(row=0, column=3, padx=2, pady=2)
            supplier_entry = self._entry(shared, fields["supplier_share"], 8)
            supplier_entry.grid(row=0, column=2, sticky="ew", padx=2, pady=2)
            bind_grouped_amount_entry(supplier_entry, should_format=lambda f=fields: f["allocation"].get() == "مبلغ ثابت")
            shop_label = build_rtl_field_caption(shared, "سهم فروشگاه (٪)", self.font_family, 7,
                                                  self.colors["accent_soft"], self.colors["text"], bold=False)
            shop_label.grid(row=0, column=1, padx=2, pady=2)
            shop_entry = self._entry(shared, fields["shop_share"], 8)
            shop_entry.grid(row=0, column=0, sticky="ew", padx=2, pady=2)
            bind_grouped_amount_entry(shop_entry, should_format=lambda f=fields: f["allocation"].get() == "مبلغ ثابت")
            fields.update({"box": box, "value_label": value_label, "basis": fields["basis"],
                           "basis_widget": basis, "basis_label": basis_label, "shared": shared,
                           "supplier_label": supplier_label, "shop_label": shop_label,
                           "mode_widget": mode, "bearer_widget": bearer, "allocation_widget": allocation})
            mode.bind("<<ComboboxSelected>>", lambda _e, c=code: self._refresh_transport_leg(c), add="+")
            bearer.bind("<<ComboboxSelected>>", lambda _e, c=code: self._on_transport_bearer_changed(c), add="+")
            allocation.bind("<<ComboboxSelected>>", lambda _e, c=code: self._refresh_transport_leg(c), add="+")
            self.transport_vars[code] = fields
            self._refresh_transport_leg(code)

    def _refresh_transport_leg(self, code):
        fields = self.transport_vars.get(code)
        if not fields:
            return
        if fields["mode"].get() == "درصد":
            fields["value_label"].set_text("نرخ هزینه (٪)")
            fields["basis_widget"].grid()
            fields["basis_label"].grid()
        else:
            fields["value_label"].set_text("مبلغ حمل")
            fields["basis_widget"].grid_remove()
            fields["basis_label"].grid_remove()
        if fields["bearer"].get() == "مشترک":
            fields["shared"].grid()
        else:
            fields["shared"].grid_remove()
        suffix = "مبلغ" if fields["allocation"].get() == "مبلغ ثابت" else "(٪)"
        fields["supplier_label"].set_text("سهم تأمین‌کننده {}".format(suffix))
        fields["shop_label"].set_text("سهم فروشگاه {}".format(suffix))

    def _on_transport_bearer_changed(self, code):
        fields = self.transport_vars.get(code)
        if fields and fields["bearer"].get() == "مشترک" and not fields.get("share_touched"):
            fields["supplier_share"].set("")
            fields["shop_share"].set("")
            fields["share_touched"] = True
        self._refresh_transport_leg(code)

    def _transport_payload(self):
        result = {}
        for code, fields in self.transport_vars.items():
            result[code] = {
                "calculation_mode": fields["mode"].get(), "input_value": fields["value"].get(),
                "calculation_basis": fields["basis"].get(), "actual_payer_type": fields["payer"].get(),
                "bearer_mode": fields["bearer"].get(), "allocation_mode": fields["allocation"].get(),
                "supplier_share_percent": fields["supplier_share"].get(),
                "shop_share_percent": fields["shop_share"].get(),
                "supplier_share_amount": fields["supplier_share"].get(),
                "shop_share_amount": fields["shop_share"].get(),
            }
        return result

    def _refresh_package_choices(self, product):
        packages = [dict(item) for item in (product or {}).get("packages", ())
                    if item.get("flow_type") == "خرید" and item.get("is_active", 1)]
        self.package_map = {str(item.get("package_name") or ""): item for item in packages
                            if str(item.get("package_name") or "").strip()}
        labels = list(self.package_map.keys())
        self.package_combo.configure(values=labels, state="readonly" if labels else "disabled")
        self.package_var.set("")
        self.selected_package = None
        self._set_picker_enabled(self.unit_pick_button, bool(getattr(self, "unit_options", {})))

    def _on_package_selected(self, _event=None):
        package = self.package_map.get(self.package_var.get())
        self.selected_package = dict(package) if package else None
        if self.selected_package:
            count_unit = self.catalog_service.get_unit(self.selected_package.get("count_unit_id")) or {}
            label = normalize_persian_display(count_unit.get("name", "بسته"))
            # The package count unit belongs to the packaging definition; it
            # does not have to be configured as a separate product unit. Always
            # display it, while the package-aware line builder resolves stock
            # quantity from the package snapshot rather than this selector.
            self.unit_var.set(label)
            self.unit_value_entry.configure(state="normal")
            self.unit_value_entry.delete(0, "end")
            self.unit_value_entry.insert(0, label)
            self.unit_value_entry.configure(state="readonly")
            self._set_picker_enabled(self.unit_pick_button, False)
        else:
            self._set_picker_enabled(self.unit_pick_button, bool(getattr(self, "unit_options", {})))
        self._refresh_weight_controls()
        self._update_price_basis_caption()

    def _refresh_product_base_weight_from_package(self):
        package = getattr(self, "selected_package", None)
        if not package:
            return False
        base_unit = getattr(self, "current_base_unit", {}) or {}
        content_unit = self.catalog_service.get_unit(package.get("content_unit_id")) or {}
        if base_unit.get("dimension") == "وزن" and content_unit.get("dimension") == "وزن":
            self.weight_cell.set_text("وزن کل بسته‌ها (محاسبه خودکار)")
            qty_text = to_standard_decimal_text(self.quantity_var.get())
            try:
                total = Decimal(qty_text or "0") * Decimal(str(package.get("content_quantity") or "0"))
            except (InvalidOperation, TypeError, ValueError):
                total = Decimal("0")
            name = normalize_persian_display(content_unit.get("name", ""))
            self.weight_unit_var.set(name)
            self.weight_unit_value_entry.configure(state="normal")
            self.weight_unit_value_entry.delete(0, "end")
            self.weight_unit_value_entry.insert(0, name)
            self.weight_unit_value_entry.configure(state="readonly")
            self.base_quantity_var.set(to_persian_digits(format(total.normalize(), "f")) if total > 0 else "")
            self.weight_entry.configure(state="disabled")
            self._set_picker_enabled(self.weight_unit_pick_button, False)
            self.weight_hint_var.set("وزن از تعداد بسته و وزن تعریف‌شدهٔ هر بسته محاسبه می‌شود.")
        else:
            self.weight_cell.set_text("وزن خریداری‌شده (برای این بسته لازم نیست)")
            self.base_quantity_var.set("")
            self.weight_entry.configure(state="disabled")
            self.weight_unit_value_entry.configure(state="disabled")
            self._set_picker_enabled(self.weight_unit_pick_button, False)
            self.weight_hint_var.set("مقدار موجودی از تعداد بسته و محتوای تعریف‌شده محاسبه می‌شود.")
        return True

    def _on_product_changed(self, _event=None):
        product = self.product_map.get(self.product_var.get())
        if not product:
            self.unit_options = {}
            self.unit_var.set("")
            self.unit_combo.configure(state="normal")
            self.unit_combo.delete(0, "end")
            self.unit_combo.configure(state="readonly")
            self._set_picker_enabled(self.unit_pick_button, False)
            self.current_base_unit = {}
            self._refresh_package_choices({})
            self._refresh_weight_controls()
            return
        # Load the full product record so purchase-unit flags and conversion
        # metadata are current, rather than relying on a partial list row.
        get_product = getattr(self.catalog_service, "get_product", None)
        full_product = (get_product(product.get("id")) if callable(get_product) else None) or product
        self.product_unit_conversion_map = {
            str(option.get("unit_id") or option.get("id") or ""): dict(option)
            for option in full_product.get("units", ())
            if option.get("is_active", 1)
        }
        # Any active packaging/quantity unit may be used on a document. The
        # package quantity does not determine the measured weight.
        all_units = getattr(self.catalog_service, "list_units", lambda **_kw: [])(active_only=True)
        configured = {str(u.get("unit_id")): dict(u) for u in full_product.get("units", ())
                      if u.get("is_active", 1)}
        options = []
        for unit_record in all_units:
            unit_id = str(unit_record.get("id") or "")
            option = dict(configured.get(unit_id) or {})
            option.update({
                "unit_id": unit_id, "unit_name": unit_record.get("name", "واحد"),
                "unit_symbol": unit_record.get("symbol", ""),
                "dimension": unit_record.get("dimension", ""), "is_active": 1,
            })
            if unit_id == str(full_product.get("base_unit_id")):
                option.update({"conversion_mode": "ثابت", "factor_to_base": "1"})
            elif not option.get("conversion_mode"):
                option.update({"conversion_mode": "متغیر", "factor_to_base": None})
            options.append(option)
        self.unit_options = {u.get("unit_name", "واحد"): u for u in options}
        base_unit = self.catalog_service.get_unit(full_product.get("base_unit_id")) or {}
        selected_unit = base_unit.get("name") if base_unit.get("name") in self.unit_options else next(iter(self.unit_options), "")
        self.unit_var.set(selected_unit)
        self.unit_combo.configure(state="normal")
        self.unit_combo.delete(0, "end")
        self.unit_combo.insert(0, selected_unit)
        self.unit_combo.configure(state="readonly")
        self._set_picker_enabled(self.unit_pick_button, bool(self.unit_options))
        self.current_base_unit = base_unit
        # Keep the selected product record complete for subsequent stock/price logic.
        self.product_map[self.product_var.get()] = full_product
        self._refresh_package_choices(full_product)
        self._refresh_weight_controls()

    def _filter_unit_values(self, _event=None):
        """Compatibility hook: units are selected from the shared searchable dialog."""
        return None

    @staticmethod
    def _weight_factor_to_kg(unit):
        if not unit:
            return None
        configured = unit.get("weight_to_kg_factor")
        if configured not in (None, ""):
            try:
                factor = Decimal(to_standard_decimal_text(configured))
                return factor if factor > 0 else None
            except (InvalidOperation, TypeError, ValueError):
                return None
        name = normalize_persian_display(unit.get("name", "")).replace(" ", "")
        symbol = normalize_persian_display(unit.get("symbol", "")).replace(" ", "")
        if name in ("گرم",) or symbol in ("گرم", "g"):
            return Decimal("0.001")
        if name in ("کیلوگرم", "کیلو") or symbol in ("کیلو", "kg"):
            return Decimal("1")
        if name in ("تن",) or symbol in ("تن", "t"):
            return Decimal("1000")
        return None

    def _measure_unit_factor_to_base(self, measure_unit):
        """Return the selected measurement unit's factor to this product base.

        Known mass units can be converted through kilograms.  Other dimensions
        are accepted only when the selected unit has an explicit fixed
        conversion in this product's own unit table.  This prevents guessing
        that, for example, one carton or one liter equals an arbitrary weight.
        """
        if not measure_unit:
            return None
        base_unit = getattr(self, "current_base_unit", {}) or {}
        unit_id = str(measure_unit.get("id") or measure_unit.get("unit_id") or "")
        base_id = str(base_unit.get("id") or base_unit.get("unit_id") or "")
        if unit_id and base_id and unit_id == base_id:
            return Decimal("1")

        if measure_unit.get("dimension") == "وزن" and base_unit.get("dimension") == "وزن":
            measure_factor = self._weight_factor_to_kg(measure_unit)
            base_factor = self._weight_factor_to_kg(base_unit)
            if measure_factor is not None and base_factor is not None and base_factor > 0:
                return measure_factor / base_factor

        option = getattr(self, "product_unit_conversion_map", {}).get(unit_id)
        if option and option.get("conversion_mode") == "ثابت":
            try:
                factor = Decimal(str(option.get("factor_to_base") or ""))
            except (InvalidOperation, TypeError, ValueError):
                return None
            return factor if factor > 0 else None
        return None

    def _refresh_weight_controls(self):
        unit = self.unit_options.get(self.unit_var.get()) if hasattr(self, "unit_options") else None
        base_unit = getattr(self, "current_base_unit", {}) or {}
        actual_cell = getattr(self, "actual_base_quantity_cell", None)
        actual_entry = getattr(self, "actual_base_quantity_entry", None)
        if not self.product_var.get():
            self.weight_entry.configure(state="disabled")
            self.weight_unit_value_entry.configure(state="disabled")
            self._set_picker_enabled(self.weight_unit_pick_button, False)
            self.weight_cell.set_text("وزن خریداری‌شده")
            self.weight_hint_var.set("")
            self.base_quantity_var.set("")
            self.variable_non_weight_base = False
            if actual_cell is not None and actual_entry is not None:
                actual_cell.grid_remove()
                actual_entry.grid_remove()
                self.actual_base_quantity_var.set("")
            self._update_price_basis_caption()
            return

        variable_non_weight_base = bool(
            not getattr(self, "selected_package", None)
            and unit
            and str(unit.get("unit_id") or "") != str(getattr(self, "product_map", {}).get(self.product_var.get(), {}).get("base_unit_id") or "")
            and unit.get("conversion_mode") == "متغیر"
            and base_unit.get("dimension") != "وزن"
        )
        self.variable_non_weight_base = variable_non_weight_base
        if variable_non_weight_base and actual_cell is not None and actual_entry is not None:
            base_name = normalize_persian_display(base_unit.get("name", "واحد پایه"))
            actual_cell.set_text("مقدار واقعی به {}".format(base_name))
            actual_cell.grid()
            actual_entry.grid()
        elif actual_cell is not None and actual_entry is not None:
            actual_cell.grid_remove()
            actual_entry.grid_remove()
            self.actual_base_quantity_var.set("")

        self.weight_cell.set_text("وزن خریداری‌شده")
        # Actual weight remains an independent measurement used by price and
        # shipping calculations, even when stock quantity uses another base unit.
        list_units = getattr(self.catalog_service, "list_units", None)
        choices = [dict(item) for item in (list_units(active_only=True) if callable(list_units) else [])
                   if item.get("is_active", 1) and item.get("name") and item.get("dimension") == "وزن"]
        if base_unit and base_unit.get("dimension") == "وزن" and all(
                str(item.get("id")) != str(base_unit.get("id")) for item in choices):
            choices.append(dict(base_unit))
        self.weight_units = {
            normalize_persian_display(item.get("name", "")): item
            for item in choices if normalize_persian_display(item.get("name", "")).strip()
        }
        if self._refresh_product_base_weight_from_package():
            self._update_price_basis_caption()
            return
        selected_name = normalize_persian_display(self.weight_unit_var.get()).strip()
        if selected_name not in self.weight_units:
            base_name = normalize_persian_display(base_unit.get("name", "")).strip()
            selected_name = base_name if base_name in self.weight_units else next(iter(self.weight_units), "")
        self.weight_unit_var.set(selected_name)
        self.weight_unit_value_entry.configure(state="normal")
        self.weight_unit_value_entry.delete(0, "end")
        self.weight_unit_value_entry.insert(0, selected_name)
        self.weight_unit_value_entry.configure(state="readonly" if self.weight_units else "disabled")
        self._set_picker_enabled(self.weight_unit_pick_button, bool(self.weight_units))
        self.weight_entry.configure(state="normal")
        self.weight_hint_var.set("وزن واقعی را مستقل از تعداد و نوع بسته‌بندی وارد کنید.")
        self._update_price_basis_caption()

    def _refresh_reserved_number_for_date(self, _event=None):
        """Refresh new-document number after the date or party changes."""
        if self.existing_invoice:
            return
        try:
            gregorian_date = date.fromisoformat(_jalali_to_gregorian_text(self.date_var.get()))
            party = self.supplier_map.get(self.supplier_var.get()) or {}
            if party and not str(party.get("custom_code") or "").strip():
                ensure_code = getattr(self.party_service, "ensure_custom_code", None)
                if callable(ensure_code):
                    party["custom_code"] = ensure_code(party.get("id"), actor_user_id=self.actor_user_id)
            party_code = normalize_party_code(party.get("custom_code") or "")
            if not document_number_matches(
                    self.reserved_document_no, self.document_type,
                    on_date=gregorian_date, party_code=party_code):
                self.reserved_document_no = next_number_for_party(
                    self.service.numbering_service, self.document_type,
                    party_code=party_code, on_date=gregorian_date,
                )
                self.document_no_var.set(to_persian_digits(self.reserved_document_no))
        except Exception:
            # Keep the current number visible while the date is being edited;
            # submit() validates the date and retries before persistence.
            return

    def add_line(self):
        try:
            product = self.product_map.get(self.product_var.get())
            if not product:
                raise ValueError("کالا را انتخاب کنید.")
            package = getattr(self, "selected_package", None)
            unit = self.unit_options.get(self.unit_var.get()) if hasattr(self, "unit_options") else None
            if package:
                count_unit = self.catalog_service.get_unit(package.get("count_unit_id")) or {}
                unit = {"unit_id": package.get("count_unit_id"), "unit_name": count_unit.get("name", "بسته"),
                        "conversion_mode": "ثابت", "factor_to_base": package.get("content_base_quantity")}
            if not unit:
                raise ValueError("واحد خرید یا بسته‌بندی را انتخاب کنید.")
            quantity = Decimal(to_standard_digits(self.quantity_var.get()).replace("٬", "").replace(",", ""))
            if quantity <= 0:
                raise ValueError("مقدار خرید باید بیشتر از صفر باشد.")
            base_unit = getattr(self, "current_base_unit", {}) or {}
            if package:
                content_unit = self.catalog_service.get_unit(package.get("content_unit_id")) or {}
                package_base_qty = Decimal(str(package.get("content_base_quantity") or "0"))
                if package_base_qty <= 0:
                    raise ValueError("ضریب تبدیل بسته‌بندی به واحد پایه معتبر نیست.")
                base_qty = quantity * package_base_qty
                if base_unit.get("dimension") == "وزن" and content_unit.get("dimension") == "وزن":
                    weight_value = quantity * Decimal(str(package.get("content_quantity") or "0"))
                    selected_weight_unit = content_unit
                    # The operator prices a fixed, pre-defined package.
                    # Real weight is retained as a stock snapshot, but is not
                    # required to be typed or used as the invoice price basis.
                    price_basis_mode = "بسته‌بندی"
                    pricing_quantity = str(quantity)
                    pricing_unit_code = package.get("package_name", "بسته")
                else:
                    weight_value = None
                    selected_weight_unit = None
                    price_basis_mode = "بسته‌بندی"
                    pricing_quantity = str(quantity)
                    pricing_unit_code = package.get("package_name", "بسته")
            else:
                weight_raw = to_standard_decimal_text(self.base_quantity_var.get())
                if not weight_raw:
                    raise ValueError("وزن واقعی کالا را وارد کنید.")
                weight_value = Decimal(weight_raw)
                if weight_value <= 0:
                    raise ValueError("وزن واقعی کالا باید بیشتر از صفر باشد.")
                selected_weight_unit = self.weight_units.get(self.weight_unit_var.get())
                if not selected_weight_unit or selected_weight_unit.get("dimension") != "وزن":
                    raise ValueError("واحد وزن را از واحدهای گروه وزن انتخاب کنید.")
                if base_unit.get("dimension") == "وزن":
                    weight_factor = self._weight_factor_to_kg(selected_weight_unit)
                    base_factor = self._weight_factor_to_kg(base_unit)
                    if weight_factor is None or base_factor is None or base_factor <= 0:
                        raise ValueError("برای این واحد سفارشی، ضریب تبدیل به کیلوگرم را در مدیریت واحدها تعریف کنید.")
                    base_qty = weight_value * weight_factor / base_factor
                elif str(unit.get("unit_id")) == str(product.get("base_unit_id")):
                    base_qty = quantity
                elif unit.get("conversion_mode") == "ثابت" and unit.get("factor_to_base") not in (None, ""):
                    base_qty = quantity * Decimal(str(unit.get("factor_to_base")))
                elif (unit.get("conversion_mode") == "متغیر"
                      and base_unit.get("dimension") != "وزن"):
                    actual_base_raw = to_standard_decimal_text(self.actual_base_quantity_var.get())
                    if not actual_base_raw:
                        raise ValueError("مقدار واقعی را به واحد پایهٔ کالا وارد کنید.")
                    actual_base = Decimal(actual_base_raw)
                    if actual_base <= 0:
                        raise ValueError("مقدار واقعی به واحد پایه باید بیشتر از صفر باشد.")
                    base_qty = actual_base
                else:
                    base_qty = Decimal("0")
                price_basis_mode = "وزن"
                pricing_quantity = str(weight_value)
                pricing_unit_code = self.weight_unit_var.get()
            price = _parse_display_amount(self.price_var.get(), "قیمت واحد")
            discount = _parse_display_amount(self.line_discount_var.get(), "تخفیف ردیف")
            vat = to_standard_digits(self.vat_rate_var.get()).replace("٪", "").replace("٬", "").strip() or "0"
            if Decimal(vat) < 0:
                raise ValueError("نرخ مالیات نمی‌تواند منفی باشد.")
            tax_map = {"مشمول": "taxable", "معاف": "exempt", "خارج از شمول": "out_of_scope"}
            line = {
                "product_id": product["id"], "purchase_unit_id": unit["unit_id"],
                "purchase_unit_name_snapshot": (package.get("package_name") if package else (unit.get("unit_name") or unit.get("name") or self.unit_var.get())),
                "purchase_quantity": str(quantity), "base_quantity": str(base_qty),
                "actual_base_quantity": (str(base_qty) if getattr(self, "variable_non_weight_base", False) else ""),
                "purchase_weight_value_snapshot": str(weight_value) if weight_value is not None else "",
                "purchase_weight_unit_id": str(selected_weight_unit.get("id") or "") if selected_weight_unit else "",
                "purchase_weight_unit_name_snapshot": selected_weight_unit.get("name", "") if selected_weight_unit else "",
                "package_id_snapshot": str(package.get("id") or "") if package else "",
                "package_name_snapshot": str(package.get("package_name") or "") if package else "",
                "package_type_name_snapshot": str(package.get("packaging_type_name") or "") if package else "",
                "package_content_quantity_snapshot": str(package.get("content_quantity") or "") if package else "",
                "package_content_unit_name_snapshot": str(package.get("content_unit_name") or "") if package else "",
                "package_base_quantity_per_package_snapshot": str(package.get("content_base_quantity") or "") if package else "",
                "cargo_mark": normalize_persian_display(self.cargo_mark_var.get()).strip(),
                "price_basis_mode": price_basis_mode, "pricing_quantity": pricing_quantity,
                "pricing_unit_code": pricing_unit_code, "unit_price_minor": price, "line_discount_minor": discount,
                "vat_rate_snapshot": vat, "tax_category": tax_map[self.tax_var.get()],
                "input_credit_eligible": True,
            }
            if self.editing_line_index is not None and 0 <= self.editing_line_index < len(self.lines):
                self.lines[self.editing_line_index] = line
                self.line_tree.selection_set(str(self.editing_line_index))
                self.line_tree.focus(str(self.editing_line_index))
            else:
                self.lines.append(line)
            self.editing_line_index = None
            self.add_line_button.configure(text="افزودن ردیف کالا")
            self._refresh_line_tree()
            self.quantity_var.set(""); self.base_quantity_var.set(""); self.actual_base_quantity_var.set(""); self.price_var.set(""); self.line_discount_var.set("0")
            self.cargo_mark_var.set("")
            self.package_var.set(""); self.selected_package = None
            self._on_package_selected()
        except (ValueError, InvalidOperation, PurchaseValidationError) as exc:
            messagebox.showwarning("بررسی ردیف خرید", str(exc), parent=self.top)

    def _refresh_line_tree(self):
        for item in self.line_tree.get_children(""):
            self.line_tree.delete(item)
        product_by_id = {str(item["id"]): item for item in self.products}
        for index, line in enumerate(self.lines):
            product = product_by_id.get(str(line.get("product_id")), {})
            unit = {"unit_name": line.get("purchase_unit_name_snapshot", "")}
            if not unit["unit_name"]:
                unit = next((item for item in product.get("units", ())
                             if str(item.get("unit_id")) == str(line.get("purchase_unit_id"))), {})
            if not unit.get("unit_name") and product:
                catalog_unit = self.catalog_service.get_unit(line.get("purchase_unit_id")) or {}
                if not catalog_unit:
                    catalog_unit = self.catalog_service.get_unit(product.get("base_unit_id")) or {}
                unit = {"unit_name": catalog_unit.get("name", "")}
            category_label = {"taxable": "مشمول", "exempt": "معاف", "out_of_scope": "خارج از شمول"}.get(line.get("tax_category"), "")
            base_unit = self.catalog_service.get_unit(product.get("base_unit_id")) if product else None
            weight_display = _weight_display({
                "purchase_weight_value_snapshot": line.get("purchase_weight_value_snapshot", ""),
                "purchase_weight_unit_name_snapshot": line.get("purchase_weight_unit_name_snapshot", ""),
            })
            price_unit_name = (
                line.get("purchase_weight_unit_name_snapshot")
                if line.get("price_basis_mode", "وزن") == "وزن" else
                (line.get("purchase_unit_name_snapshot") or unit.get("unit_name", ""))
            )
            price_display = _price_per_weight_display(
                line.get("unit_price_minor", 0), self.currency, price_unit_name)
            values = (
                to_persian_digits(str(line.get("vat_rate_snapshot", "0")) + "٪"),
                _number_text(line.get("line_discount_minor", 0)), price_display,
                weight_display,
                _number_text(line.get("purchase_quantity", "0")), unit.get("unit_name", line.get("purchase_unit_name_snapshot", "")),
                (format_cargo_mark_display(line.get("cargo_mark", ""))).lstrip("\u200f"),
                product.get("name", line.get("product_name_snapshot", "")), to_persian_digits(index + 1))
            if not self.vat_enabled:
                values = values[1:]
            self.line_tree.insert("", "end", iid=str(index), values=values)

    def _load_existing_invoice(self):
        invoice = self.existing_invoice
        tax_labels = {"taxable": "مشمول", "exempt": "معاف", "out_of_scope": "خارج از شمول"}
        self.lines = []
        for line in invoice.get("lines", ()):
            self.lines.append({
                "product_id": line["product_id"], "purchase_unit_id": line["purchase_unit_id"],
                "purchase_unit_name_snapshot": line.get("purchase_unit_name_snapshot", ""),
                "purchase_quantity": line["purchase_quantity"], "base_quantity": line["base_quantity"],
                "purchase_weight_value_snapshot": line.get("purchase_weight_value_snapshot", ""),
                "purchase_weight_unit_id": line.get("purchase_weight_unit_id", ""),
                "purchase_weight_unit_name_snapshot": line.get("purchase_weight_unit_name_snapshot", ""),
                "package_id_snapshot": line.get("package_id_snapshot", ""),
                "package_name_snapshot": line.get("package_name_snapshot", ""),
                "package_type_name_snapshot": line.get("package_type_name_snapshot", ""),
                "package_content_quantity_snapshot": line.get("package_content_quantity_snapshot", ""),
                "package_content_unit_name_snapshot": line.get("package_content_unit_name_snapshot", ""),
                "package_base_quantity_per_package_snapshot": line.get("package_base_quantity_per_package_snapshot", ""),
                "cargo_mark": line.get("cargo_mark", ""),
                "price_basis_mode": line.get("price_basis_mode", "بسته‌بندی"),
                "pricing_quantity": line.get("purchase_weight_value_snapshot", line.get("purchase_quantity", "")),
                "pricing_unit_code": line.get("purchase_weight_unit_name_snapshot") or line.get("purchase_unit_name_snapshot", ""),
                "unit_price_minor": line["unit_price_minor"], "line_discount_minor": line["line_discount_minor"],
                "vat_rate_snapshot": line.get("vat_rate_snapshot", "0"),
                "tax_category": line.get("tax_category", "taxable"),
                "input_credit_eligible": bool(line.get("input_credit_eligible", 1)),
            })
        self._refresh_line_tree()
        self.document_discount_var.set(str(invoice.get("document_discount_minor", 0)))
        self.valid_until_var.set(invoice.get("valid_until", ""))
        for cost in invoice.get("transport_costs", ()):
            fields = self.transport_vars.get(cost.get("leg_code"))
            if not fields:
                continue
            fields["mode"].set(cost.get("calculation_mode", "مبلغ ثابت"))
            fields["value"].set(to_persian_digits(cost.get("input_value", "0")))
            fields["basis"].set(_number_text(cost.get("calculation_basis", 0)))
            fields["payer"].set(cost.get("actual_payer_type", "فروشگاه"))
            fields["bearer"].set(cost.get("bearer_mode", "فروشگاه"))
            fields["allocation"].set(cost.get("allocation_mode", "درصد"))
            fields["supplier_share"].set(to_persian_digits(cost.get("supplier_share_amount") if cost.get("allocation_mode") == "مبلغ ثابت" else cost.get("supplier_share_percent", "0")))
            fields["shop_share"].set(to_persian_digits(cost.get("shop_share_amount") if cost.get("allocation_mode") == "مبلغ ثابت" else cost.get("shop_share_percent", "100")))
            fields["share_touched"] = True
            self._refresh_transport_leg(cost.get("leg_code"))

    def edit_selected_line(self):
        """Load one line into the editor so its values can be corrected in place."""
        selected = self.line_tree.selection()
        if not selected:
            messagebox.showinfo("ویرایش ردیف کالا", "ابتدا ردیف موردنظر را از جدول انتخاب کنید یا روی آن دوبار کلیک کنید.", parent=self.top)
            return
        try:
            index = int(selected[0])
            if index < 0 or index >= len(self.lines):
                raise IndexError(index)
        except (TypeError, ValueError, IndexError):
            messagebox.showwarning("ویرایش ردیف کالا", "ردیف انتخاب‌شده معتبر نیست.", parent=self.top)
            return

        line = dict(self.lines[index])
        product = next((item for item in self.products
                        if str(item.get("id")) == str(line.get("product_id"))), None)
        if product is None:
            messagebox.showwarning("ویرایش ردیف کالا", "کالای این ردیف دیگر در فهرست کالاهای فعال موجود نیست.", parent=self.top)
            return
        product_label = next((label for label, item in self.product_map.items()
                              if str(item.get("id")) == str(product.get("id"))), None)
        if product_label is None:
            product_label = record_display_name(product) or product.get("name", "کالا")
            self.product_map[product_label] = product
            self.product_labels.append(product_label)
        self.product_var.set(product_label)
        self._on_product_changed()
        package_id = str(line.get("package_id_snapshot") or "")
        if package_id:
            selected_label = next((label for label, item in self.package_map.items() if str(item.get("id")) == package_id), "")
            if selected_label:
                self.package_var.set(selected_label)
                self._on_package_selected()

        unit_label = line.get("purchase_unit_name_snapshot", "")
        if unit_label not in self.unit_options:
            unit = next((item for item in self.catalog_service.list_units(active_only=True)
                         if str(item.get("id")) == str(line.get("purchase_unit_id"))), None)
            if unit:
                option = dict(unit)
                option.update({"unit_id": unit.get("id"), "unit_name": unit.get("name", "واحد"),
                               "conversion_mode": "متغیر", "factor_to_base": None})
                self.unit_options[option["unit_name"]] = option
                unit_label = option["unit_name"]
        if unit_label in self.unit_options:
            self.unit_var.set(unit_label)
            self.unit_value_entry.configure(state="normal")
            self.unit_value_entry.delete(0, "end")
            self.unit_value_entry.insert(0, unit_label)
            self.unit_value_entry.configure(state="readonly")

        self.quantity_var.set(to_persian_digits(str(line.get("purchase_quantity", ""))))
        self._refresh_weight_controls()
        if self.variable_non_weight_base:
            self.actual_base_quantity_var.set(to_persian_digits(str(line.get("base_quantity", ""))))
        if self.selected_package:
            self._refresh_product_base_weight_from_package()
        self.cargo_mark_var.set(format_cargo_mark_display(line.get("cargo_mark", "")).lstrip("\u200f") if line.get("cargo_mark") else "")
        weight_value = line.get("purchase_weight_value_snapshot", "")
        self.base_quantity_var.set(to_persian_digits(str(weight_value)))
        weight_unit_label = line.get("purchase_weight_unit_name_snapshot", "")
        if weight_unit_label in self.weight_units:
            selected_weight = self.weight_units[weight_unit_label]
            self.weight_unit_var.set(weight_unit_label)
            self.weight_unit_value_entry.configure(state="normal")
            self.weight_unit_value_entry.delete(0, "end")
            self.weight_unit_value_entry.insert(0, weight_unit_label)
            self.weight_unit_value_entry.configure(state="readonly")
        self.price_var.set(_number_text(line.get("unit_price_minor", 0)))
        self.line_discount_var.set(_number_text(line.get("line_discount_minor", 0)))
        self.vat_rate_var.set(format_decimal_persian(Decimal(str(line.get("vat_rate_snapshot", "0")))) + "٪")
        tax_labels = {"taxable": "مشمول", "exempt": "معاف", "out_of_scope": "خارج از شمول"}
        self.tax_var.set(tax_labels.get(line.get("tax_category"), "مشمول"))
        self.editing_line_index = index
        self.add_line_button.configure(text="ذخیره تغییرات ردیف")
        self.form_canvas.yview_moveto(0)
        self.quantity_entry.focus_set()

    def cancel_line_edit(self):
        self.editing_line_index = None
        self.add_line_button.configure(text="افزودن ردیف کالا")
        self.quantity_var.set("")
        self.base_quantity_var.set("")
        if hasattr(self, "actual_base_quantity_var"):
            self.actual_base_quantity_var.set("")
        self.cargo_mark_var.set("")
        self.price_var.set("")
        self.line_discount_var.set("0")

    def remove_selected_line(self):
        selected = self.line_tree.selection()
        if not selected:
            messagebox.showinfo("حذف ردیف", "ابتدا ردیف موردنظر را از جدول انتخاب کنید.", parent=self.top)
            return
        try:
            index = int(selected[0])
            if 0 <= index < len(self.lines):
                self.lines.pop(index)
                if self.editing_line_index == index:
                    self.cancel_line_edit()
                elif self.editing_line_index is not None and self.editing_line_index > index:
                    self.editing_line_index -= 1
                self._refresh_line_tree()
        except (ValueError, TypeError):
            self._refresh_line_tree()

    def choose_pending_attachments(self):
        if self.attachments_service is None:
            messagebox.showwarning("مدارک مستند", "سرویس مدارک مستند در دسترس نیست.", parent=self.top)
            return
        chosen = filedialog.askopenfilenames(
            parent=self.top, title="انتخاب مدارک مستند (اختیاری)",
            filetypes=(("همهٔ فایل‌ها", "*.*"),),
        )
        if not chosen:
            return
        existing = set(self.pending_attachment_paths)
        for path in chosen:
            if path not in existing:
                self.pending_attachment_paths.append(path)
                existing.add(path)
        self.attachments_count_var.set(
            "{} فایل انتخاب شده".format(to_persian_digits(len(self.pending_attachment_paths)))
            if self.pending_attachment_paths else "")

    def _attach_pending_files(self, document):
        if not self.pending_attachment_paths:
            return []
        if self.attachments_service is None:
            return list(self.pending_attachment_paths)
        failed = []
        for path in list(self.pending_attachment_paths):
            try:
                self.attachments_service.add_file(
                    self.document_type, document["id"], path, self.actor_user_id,
                )
                self.pending_attachment_paths.remove(path)
            except Exception:
                failed.append(path)
        self.attachments_count_var.set(
            "{} فایل انتخاب شده".format(to_persian_digits(len(self.pending_attachment_paths)))
            if self.pending_attachment_paths else "")
        return failed

    def submit(self, confirm):
        try:
            if confirm and not self.can_post:
                raise ValueError("مجوز صدور/قطعی‌سازی این سند را ندارید.")
            supplier = self.supplier_map.get(self.supplier_var.get())
            warehouse = self.warehouse_map.get(self.warehouse_var.get())
            if not supplier or not warehouse:
                raise ValueError("تأمین‌کننده و انبار مقصد را از فهرست انتخاب کنید.")
            if not self.lines:
                raise ValueError("حداقل یک ردیف کالا اضافه کنید.")
            gregorian_date = _jalali_to_gregorian_text(self.date_var.get())
            if not self.existing_invoice:
                self._refresh_reserved_number_for_date()
            payload = {
                "supplier_party_id": supplier["id"], "warehouse_id": warehouse["id"],
                "jalali_date": self.date_var.get(), "gregorian_date": gregorian_date,
                "notes": self.notes_var.get(), "lines": list(self.lines),
                "valid_until": self.valid_until_var.get() if self.proforma_mode else "",
                "document_discount_minor": _parse_display_amount(self.document_discount_var.get(), "تخفیف کل"),
                "transport_costs": self._transport_payload(),
            }
            if self.proforma_mode:
                if self.existing_invoice:
                    result = self.service.update_proforma_draft(self.existing_invoice["id"], payload, self.actor_user_id)
                else:
                    result = self.service.create_proforma(payload, self.actor_user_id,
                                                          reserved_document_no=self.reserved_document_no)
                if confirm:
                    result = self.service.issue_proforma(result["id"], self.actor_user_id)
                    messagebox.showinfo("صدور پیش‌فاکتور", "پیش‌فاکتور {} صادر شد؛ هنوز هیچ اثری بر موجودی و حسابداری ندارد.".format(
                        to_persian_digits(result["document_no"])), parent=self.top)
                else:
                    messagebox.showinfo("پیش‌فاکتور خرید", "پیش‌نویس پیش‌فاکتور {} ذخیره شد و اثری بر موجودی ندارد.".format(
                        to_persian_digits(result["document_no"])), parent=self.top)
            else:
                if self.confirmed_edit:
                    if not confirm:
                        raise ValueError("اصلاح فاکتور قطعی باید با ثبت نسخهٔ جدید قطعی شود.")
                    ledger = accounting_revision_service(self.top.winfo_toplevel())
                    if ledger is None:
                        raise ValueError("سرویس دفترکل برای کنترل تخصیص‌های مالی در دسترس نیست؛ اصلاح انجام نشد.")
                    proposed_amount = self.service.preview_final_amount(payload)
                    settlement_check = ledger.can_revise_operational_invoice(
                        "purchase_invoice", self.existing_invoice["id"],
                        proposed_amount_minor=proposed_amount,
                    )
                    if not settlement_check.get("allowed"):
                        raise ValueError(settlement_check.get("reason") or "مبلغ نسخهٔ جدید با تخصیص‌های مالی سازگار نیست.")
                    result = self.service.revise_confirmed_invoice(
                        self.existing_invoice["id"], payload, self.actor_user_id, self.revision_reason,
                    )
                    if result.get("status") == "تأییدشده":
                        if result.get("inventory_sync_status") == "ثبت‌شده":
                            messagebox.showinfo("اصلاح فاکتور خرید", "نسخه جدید فاکتور قطعی شد و به موجودی فروشگاه اضافه شد.", parent=self.top)
                        else:
                            messagebox.showwarning("نسخه جدید قطعی شد", "نسخه جدید قطعی شده اما همگام‌سازی ورود موجودی در انتظار است.", parent=self.top)
                else:
                    if self.existing_invoice:
                        result = self.service.update_draft(self.existing_invoice["id"], payload, self.actor_user_id)
                    else:
                        result = self.service.create_draft(payload, self.actor_user_id,
                                                           reserved_document_no=self.reserved_document_no)
                    if confirm:
                        result = self.service.confirm_invoice(result["id"], self.actor_user_id)
                        if result.get("inventory_sync_status") == "ثبت‌شده":
                            messagebox.showinfo("ثبت فاکتور خرید", "فاکتور {} قطعی شد و به موجودی فروشگاه اضافه شد.".format(
                                to_persian_digits(result["document_no"])), parent=self.top)
                        else:
                            messagebox.showwarning("فاکتور قطعی شد", "ثبت موجودی در صف همگام‌سازی باقی مانده است. از به‌روزرسانی دفتر خرید دوباره تلاش کنید.", parent=self.top)
                    else:
                        messagebox.showinfo("پیش‌نویس خرید", "پیش‌نویس فاکتور {} {} شد؛ هنوز اثری بر موجودی ندارد.".format(
                            to_persian_digits(result["document_no"]), "به‌روزرسانی" if self.existing_invoice else "ذخیره"), parent=self.top)
            if self.confirmed_edit and result.get("status") == "پیش‌نویس":
                detail = str(result.get("revision_warning") or "")
                message = "نسخه جدید ذخیره شده اما قطعی‌سازی کامل نشد؛ فاکتور در وضعیت پیش‌نویس باقی مانده است. آن را بررسی و از دفتر خرید قطعی کنید."
                if detail:
                    message += "\n\nجزئیات: " + detail
                messagebox.showwarning("نسخه اصلاحی ذخیره شد", message, parent=self.top)
            failed_attachments = self._attach_pending_files(result)
            if failed_attachments:
                messagebox.showwarning(
                    "ثبت سند و مدارک",
                    "سند ذخیره شد، اما افزودن {} فایل کامل نشد. می‌توانید پس از ثبت، از فهرست اسناد دوباره ضمیمه کنید.".format(
                        to_persian_digits(len(failed_attachments))), parent=self.top,
                )
            self.on_saved(result)
            confirmed_now = bool(
                confirm and not self.proforma_mode and not self.confirmed_edit
                and result.get("status") == "تأییدشده" and callable(self.on_confirmed)
            )
            self.top.destroy()
            if confirmed_now:
                try:
                    self.parent.after_idle(lambda confirmed=result: self.on_confirmed(confirmed))
                except Exception:
                    self.on_confirmed(result)
        except Exception as exc:
            messagebox.showerror("ثبت سند خرید", str(exc), parent=self.top)


class ReturnPurchaseDialog(object):
    def __init__(self, parent, service, actor_user_id, font_family, theme_name, on_saved):
        self.parent = parent
        self.service = service
        self.actor_user_id = actor_user_id
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_saved = on_saved
        self.invoices = [r for r in service.list_invoices(status="تأییدشده") if r.get("inventory_sync_status") == "ثبت‌شده"]
        self.invoice_map = {"{} | {}".format(to_persian_digits(r["document_no"]), r["supplier_name_snapshot"]): r
                            for r in self.invoices}
        self.top = tk.Toplevel(parent)
        self.top.title("ثبت برگشت از خرید")
        self.top.configure(bg=self.colors["background"])
        self.top.geometry("900x560")
        self.top.minsize(760, 450)
        self.top.transient(parent.winfo_toplevel())
        self.top.grab_set()
        self._build()
        enable_rtl_keyboard_navigation(self.top)
        fit_toplevel_to_screen(self.top, 900, 560, min_width=700, min_height=420)

    def _build(self):
        tk.Label(self.top, text="ثبت برگشت کالا به تأمین‌کننده", bg=self.colors["background"],
                 fg=self.colors["navy"], font=(self.font_family, 12, "bold"), anchor="e").pack(fill="x", padx=10, pady=8)
        select = tk.Frame(self.top, bg=self.colors["background"])
        select.pack(fill="x", padx=10, pady=3)
        build_rtl_field_caption(
            select, "فاکتور خرید قطعی", self.font_family, 8,
            self.colors["background"], self.colors["text"], bold=True,
        ).pack(side="right", padx=4)
        self.invoice_var = tk.StringVar(value=next(iter(self.invoice_map), ""))
        self.invoice_combo = ttk.Combobox(select, textvariable=self.invoice_var, values=list(self.invoice_map),
                                          state="readonly", justify="right", font=(self.font_family, 8), width=50)
        self.invoice_combo.pack(side="right", padx=4)
        configure_rtl_combobox(self.invoice_combo, self.font_family, 8, self.theme_name, self.colors)
        self.invoice_combo.bind("<<ComboboxSelected>>", lambda _e: self._fill_lines())
        self.return_date_var = tk.StringVar(value=format_jalali(date.today(), persian_digits=True))
        build_rtl_field_caption(
            select, "تاریخ برگشت", self.font_family, 8,
            self.colors["background"], self.colors["text"], bold=True,
        ).pack(side="left", padx=(10, 3))
        self.return_date_entry = ttk.Entry(select, textvariable=self.return_date_var, width=13,
                                           state="readonly", justify="right", font=(self.font_family, 8))
        self.return_date_entry.pack(side="left", padx=3)
        self.host = tk.Frame(self.top, bg=self.colors["surface"], highlightbackground=self.colors["border"], highlightthickness=1)
        self.host.pack(fill="both", expand=True, padx=10, pady=7)
        self.reason_var = tk.StringVar(value="")
        reason_row = tk.Frame(self.top, bg=self.colors["background"])
        reason_row.pack(fill="x", padx=10, pady=4)
        build_rtl_field_caption(
            reason_row, "علت برگشت", self.font_family, 8,
            self.colors["background"], self.colors["text"], bold=True,
        ).pack(side="right", padx=3)
        self.reason_entry = ttk.Entry(reason_row, textvariable=self.reason_var, justify="right", font=(self.font_family, 9))
        self.reason_entry.pack(side="right", fill="x", expand=True, padx=4)
        bind_persian_input(self.reason_entry, live=False)
        actions = tk.Frame(self.top, bg=self.colors["background"])
        actions.pack(fill="x", padx=10, pady=7)
        tk.Button(actions, text="ثبت برگشت قطعی", command=self.submit, bg=self.colors["accent"], fg="#FFFFFF",
                  font=(self.font_family, 8, "bold"), relief="flat", padx=10, pady=4).pack(side="right", padx=3)
        tk.Button(actions, text="انصراف", command=self.top.destroy, font=(self.font_family, 8), padx=9, pady=4).pack(side="left", padx=3)
        if not self.invoice_map:
            tk.Label(self.host, text="فاکتور خرید قطعی و همگام‌شده‌ای برای برگشت پیدا نشد.",
                     bg=self.colors["surface"], fg=self.colors["muted"], font=(self.font_family, 9),
                     anchor="center").pack(fill="both", expand=True, padx=12, pady=20)
        else:
            self._fill_lines()

    def _fill_lines(self):
        for child in self.host.winfo_children():
            child.destroy()
        self.line_inputs = {}
        invoice = self.invoice_map.get(self.invoice_var.get())
        if not invoice:
            return
        lines = self.service.get_returnable_lines(invoice["id"])
        headings = ("مقدار برگشتی", "وضعیت", "مقدار قابل برگشت", "مقدار در فاکتور", "واحد خرید", "کالا")
        for col, heading in enumerate(headings):
            tk.Label(self.host, text=heading, bg=self.colors["accent_soft"], fg=self.colors["navy"],
                     font=(self.font_family, 8, "bold"), anchor="e", relief="solid", bd=1).grid(
                row=0, column=col, sticky="nsew", padx=1, pady=1, ipadx=4, ipady=4)
            self.host.grid_columnconfigure(col, weight=1 if col in (3, 4) else 0)
        for index, line in enumerate(lines, 1):
            allowed = Decimal(line["remaining_returnable_quantity"])
            qty_var = tk.StringVar(value="")
            entry = ttk.Entry(self.host, textvariable=qty_var, width=13, justify="right", font=(self.font_family, 8))
            bind_persian_input(entry, live=False)
            entry.grid(row=index, column=0, sticky="ew", padx=3, pady=3)
            self.line_inputs[line["id"]] = (line, qty_var)
            vals = [
                "قابل برگشت" if allowed > 0 else "بدون مانده قابل برگشت",
                rtl_quantity_text(_number_text(allowed), line["purchase_unit_name_snapshot"]),
                _number_text(line["purchase_quantity"]), line["purchase_unit_name_snapshot"], line["product_name_snapshot"],
            ]
            for col, val in enumerate(vals, 1):
                tk.Label(self.host, text=val, bg=self.colors["surface"], fg=self.colors["text"],
                         font=(self.font_family, 8), anchor="e", relief="solid", bd=1).grid(
                    row=index, column=col, sticky="nsew", padx=1, pady=1, ipadx=4, ipady=5)

    def submit(self):
        invoice = self.invoice_map.get(self.invoice_var.get())
        if not invoice:
            messagebox.showwarning("برگشت خرید", "فاکتور اصلی را انتخاب کنید.", parent=self.top)
            return
        lines = []
        try:
            for line_id, (line, variable) in self.line_inputs.items():
                raw = to_standard_digits(variable.get()).replace("٬", "").replace(",", "").strip()
                if raw:
                    if Decimal(raw) > Decimal(line["remaining_returnable_quantity"]):
                        raise ValueError("مقدار برگشت برای کالای {} از مانده مجاز بیشتر است.".format(line["product_name_snapshot"]))
                    lines.append({"purchase_line_id": line_id, "returned_quantity": raw})
            if not lines:
                raise ValueError("حداقل مقدار برگشتی یک کالا را وارد کنید.")
            result = self.service.create_return(invoice["id"], {"reason": self.reason_var.get(), "lines": lines}, self.actor_user_id)
            if result.get("inventory_sync_status") == "ثبت‌شده":
                messagebox.showinfo("ثبت برگشت خرید", "سند برگشت {} قطعی شد و موجودی اصلاح شد.".format(
                    to_persian_digits(result["document_no"])), parent=self.top)
            else:
                messagebox.showwarning("برگشت ثبت شد", "سند برگشت قطعی است؛ اما اصلاح موجودی در انتظار همگام‌سازی قرار دارد.", parent=self.top)
            self.on_saved(result)
            self.top.destroy()
        except Exception as exc:
            messagebox.showerror("ثبت برگشت از خرید", str(exc), parent=self.top)


class _ReasonDialog(object):
    @staticmethod
    def ask(parent, font_family, theme_name, title):
        colors = theme_colors(theme_name)
        top = tk.Toplevel(parent)
        top.title(title)
        top.configure(bg=colors["background"])
        top.geometry("480x160")
        top.transient(parent.winfo_toplevel())
        top.grab_set()
        result = {"value": None}
        variable = tk.StringVar(value="")
        tk.Label(top, text=title, bg=colors["background"], fg=colors["navy"],
                 font=(font_family, 10, "bold"), anchor="e").pack(fill="x", padx=10, pady=10)
        entry = ttk.Entry(top, textvariable=variable, justify="right", font=(font_family, 9))
        entry.pack(fill="x", padx=10, pady=5, ipady=4)
        bind_persian_input(entry, live=False)
        def accept():
            value = variable.get().strip()
            if len(value) < 5:
                messagebox.showwarning("علت لغو", "علت را با حداقل پنج نویسه وارد کنید.", parent=top)
                return
            result["value"] = value
            top.destroy()
        actions = tk.Frame(top, bg=colors["background"])
        actions.pack(fill="x", padx=10, pady=8)
        tk.Button(actions, text="تأیید", command=accept, bg=colors["accent"], fg="#FFFFFF",
                  font=(font_family, 8, "bold"), relief="flat", padx=10, pady=3).pack(side="right")
        tk.Button(actions, text="انصراف", command=top.destroy, font=(font_family, 8), padx=8, pady=3).pack(side="left")
        fit_toplevel_to_screen(top, 480, 160, min_width=360, min_height=140, margin_y=60)
        entry.focus_set()
        top.wait_window()
        return result["value"]
