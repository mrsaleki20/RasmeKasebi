"""رابط ثبت، بازبینی و تأیید رسید محموله امانی."""
import tkinter as tk
import zipfile
from tkinter import ttk
from tkinter import filedialog, messagebox, simpledialog
from rasme_kasebi_persian.ui.keyboard_navigation import enable_rtl_keyboard_navigation
from datetime import datetime
from datetime import date
from decimal import Decimal, InvalidOperation

from rasme_kasebi_persian.core.jalali import format_jalali
from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.responsive_treeview import make_treeview_responsive
from rasme_kasebi_persian.ui.attachments_dialog import (
    open_attachment_manager, attachment_counts_for_rows, attachment_indicator,
)
from rasme_kasebi_persian.ui.date_field import attach_jalali_calendar
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_header, build_kodkhoda_section,
    configure_kodkhoda_treeview, configure_kodkhoda_tree_rows, insert_kodkhoda_row,
    configure_rtl_combobox, theme_colors, bind_mousewheel_scrolling, build_readonly_code_field,
    build_rtl_field_caption, build_rtl_caption_button,
)
from rasme_shared_core.consignments import ConsignmentValidationError, TRANSPORT_LABELS
from rasme_shared_core.sales import format_cargo_mark_display
from rasme_kasebi_persian.ui.report_layout import record_audit_display, record_audit_list_values
from rasme_kasebi_persian.ui.searchable_record_picker import (
    open_party_picker, open_product_picker, open_party_quick_add, open_product_quick_add,
)
from rasme_shared_core.persian_text import rtl_logical_text
from rasme_shared_core.persian_text import to_persian_digits, to_standard_digits, normalize_persian_display, rtl_quantity_text, rtl_money_text, bind_persian_input
from rasme_shared_core.financial_setup import CURRENCY_TITLES, format_decimal_persian
from rasme_kasebi_persian.ui.localized_excel import write_xlsx
from rasme_kasebi_persian.ui.persian_input import (
    bind_persian_numeric_input, bind_grouped_amount_entry,
)
from rasme_kasebi_persian.ui.consignment_printing import open_receipt_print_dialog
from rasme_kasebi_persian.ui.cargo_label_printing import open_cargo_label_dialog
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from rasme_kasebi_persian.ui.confirmed_edit_guard import active_source_ids_for_consignment, source_ids_used_by_sales
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen
from rasme_kasebi_persian.ui.status_highlights import (
    lifecycle_status_tag, configure_lifecycle_status_tags,
    build_lifecycle_status_legend,
)


class ConsignmentManagementFrame(object):
    """فهرست محموله‌ها، ثبت رسید، تأیید و لغو مستند."""

    def __init__(self, parent, service, party_service, catalog_service, actor_user_id,
                 permissions, page_name="فهرست محموله‌ها", font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", financial_setup_service=None):
        self.parent = parent
        self.root = parent.winfo_toplevel()
        self.service = service
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.actor_user_id = str(actor_user_id or "")
        self.permissions = set(permissions or ())
        self.page_name = page_name
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.financial_setup_service = financial_setup_service
        vat_enabled_getter = getattr(financial_setup_service, "get_vat_enabled", None)
        self.vat_enabled = bool(vat_enabled_getter()) if callable(vat_enabled_getter) else True
        settings = financial_setup_service.get_settings() if financial_setup_service is not None else None
        self.base_currency = (settings or {}).get("base_currency", "")
        self.currency_title = CURRENCY_TITLES.get(self.base_currency, "")
        self.rows = []
        self.selected_id = None
        self._search_job = None
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self.is_draft_page = page_name == "ثبت محموله امانی"
        self._build()
        enable_rtl_keyboard_navigation(self.frame)
        self.refresh()

    def _can_create(self):
        return "consignments.create" in self.permissions

    def _can_edit(self):
        return bool({"consignments.edit", "consignments.create"} & self.permissions)

    def _can_confirm(self):
        return "consignments.post" in self.permissions

    def _can_cancel(self):
        return "consignments.cancel" in self.permissions

    def _build(self):
        header_title = ("پیش‌نویس‌های رسید تحویل امانی" if self.is_draft_page
                        else "مدیریت محموله‌های امانی")
        self.header = build_kodkhoda_header(
            self.frame, header_title, self.font_family, self.theme_name,
            height=UI_METRICS["form_header_height"],
        )
        self._build_toolbar()
        self._build_filter()
        self._build_table()
        self._build_footer()

    def _build_toolbar(self):
        section = build_kodkhoda_section(self.frame, "عملیات محموله", self.font_family,
                                         self.theme_name, padx=6, pady=2)
        body = section.content
        self.add_button = build_kodkhoda_button(
            body, "ثبت رسید جدید" if self.is_draft_page else "ثبت محموله جدید",
            self.new_consignment, self.font_family, self.theme_name, primary=True,
        )
        self.add_button.pack(side="right", padx=3, pady=1)
        self.edit_button = build_kodkhoda_button(
            body, "ویرایش", self.edit_selected, self.font_family, self.theme_name,
        )
        self.edit_button.pack(side="right", padx=3, pady=1)
        self.confirm_button = build_kodkhoda_button(
            body, "تأیید و صدور رسید", self.confirm_selected, self.font_family,
            self.theme_name, primary=True,
        )
        self.confirm_button.pack(side="right", padx=3, pady=1)
        self.cancel_button = build_kodkhoda_button(
            body, "لغو سند تأییدشده", self.cancel_selected, self.font_family, self.theme_name,
        )
        self.cancel_button.pack(side="right", padx=3, pady=1)
        self.view_button = build_kodkhoda_button(
            body, "مشاهده رسید", self.view_selected, self.font_family, self.theme_name,
        )
        self.view_button.pack(side="right", padx=3, pady=1)
        self.attach_button = build_kodkhoda_button(
            body, "فایل‌های ضمیمه", self.attach_selected, self.font_family, self.theme_name,
        )
        self.attach_button.pack(side="right", padx=3, pady=1)
        self.label_button = build_kodkhoda_button(
            body, "چاپ لیبل بارنامه", self.print_selected_labels, self.font_family, self.theme_name,
        )
        self.label_button.pack(side="right", padx=3, pady=1)
        self.label_button.configure(state="disabled")
        if not self._can_create():
            self.add_button.configure(state="disabled")
        if not self._can_edit():
            self.edit_button.configure(state="disabled")
        if not self._can_confirm():
            self.confirm_button.configure(state="disabled")
        if not self._can_cancel():
            self.cancel_button.configure(state="disabled")

    def _build_filter(self):
        section = build_kodkhoda_section(self.frame, "جست‌وجو و پالایش", self.font_family,
                                         self.theme_name, padx=6, pady=2)
        body = section.content
        body.grid_columnconfigure(0, weight=1)
        self.search_var = tk.StringVar(master=body, value="")
        self.search_var.trace_add("write", lambda *_: self._schedule_refresh())
        self.search_entry = ttk.Entry(body, textvariable=self.search_var, justify="right",
                                      font=(self.font_family, 9))
        self.search_entry.grid(row=0, column=0, sticky="ew", padx=3, pady=2, ipady=2)
        self.search_entry.bind("<Return>", lambda _e: self.refresh(), add="+")
        self.status_var = tk.StringVar(master=body, value=("پیش‌نویس" if self.is_draft_page else "همه"))
        self.status_combo = ttk.Combobox(
            body, textvariable=self.status_var, values=("همه", "پیش‌نویس", "تأییدشده", "لغوشده"),
            state="readonly", justify="right", width=12, font=(self.font_family, 8),
        )
        self.status_combo.grid(row=0, column=1, padx=3, pady=2)
        self.status_combo.bind("<<ComboboxSelected>>", lambda _e: self.refresh(), add="+")
        configure_rtl_combobox(self.status_combo, self.font_family, 8, self.theme_name, self.colors)
        tk.Label(body, text="وضعیت", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 8, "bold")).grid(row=0, column=2, padx=3, pady=2)
        tk.Label(body, text="شماره، صاحب جنس، کالا یا علامت بار", bg=self.colors["surface"],
                 fg=self.colors["text"], font=(self.font_family, 8, "bold")).grid(
            row=0, column=3, padx=3, pady=2
        )
        self.search_entry.focus_set()
        build_lifecycle_status_legend(
            self.frame, self.font_family, self.colors["background"]
        ).pack(fill="x", padx=10, pady=(0, 2), anchor="e")

    def _build_table(self):
        section = build_kodkhoda_section(self.frame, "فهرست رسیدهای محموله", self.font_family,
                                         self.theme_name, padx=6, pady=2)
        host = tk.Frame(section.content, bg=self.colors["surface"])
        host.pack(fill="both", expand=True)
        columns = ("status", "warehouse", "owner", "date", "document", "creator", "created_time", "attachments")
        display_columns = ("attachments", "created_time", "creator", "status", "warehouse", "owner", "date", "document")  # visual order RTL: document, date, owner, warehouse, status, creator, created_time, attachments
        self.tree = ttk.Treeview(host, columns=columns, displaycolumns=display_columns, show="headings", height=12)
        style_name, _ = configure_kodkhoda_treeview(
            self.root, self.font_family, self.theme_name, style_prefix="ConsignmentList",
        )
        self.tree.configure(style=style_name)
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        configure_lifecycle_status_tags(self.tree)
        headings = {
            "status": ("وضعیت", 95), "warehouse": ("انبار مقصد", 160),
            "owner": ("صاحب بار", 230), "date": ("تاریخ شمسی", 110),
            "document": ("شماره محموله", 170),
            "creator": ("نام ثبت‌کننده", 125), "created_time": ("تاریخ و ساعت ثبت", 155),
            "attachments": ("مدارک مستند", 95),
        }
        for col in columns:
            self.tree.heading(col, text=headings[col][0], anchor="e")
            self.tree.column(col, width=headings[col][1], minwidth=55, anchor="e", stretch=(col in ("owner", "warehouse")))
        try:
            style_name, _ = configure_kodkhoda_treeview(
                self.root, self.font_family, self.theme_name, style_prefix="ConsignmentList",
            )
            self.tree.configure(style=style_name)
        except Exception:
            pass
        ybar = ttk.Scrollbar(host, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ybar.set)
        ybar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        widths = {key: value[1] for key, value in headings.items()}
        make_treeview_responsive(self.tree, widths, min_width=55, fill_column="owner",
                                 anchors={"document": "e", "created_time": "e"})
        bind_mousewheel_scrolling(self.tree, scope_widget=host)
        self.tree.bind(
            "<Double-1>",
            lambda _e: self.edit_selected() if self.is_draft_page else self.view_selected(),
            add="+",
        )
        self.tree.bind("<<TreeviewSelect>>", self._on_select, add="+")

    def _build_footer(self):
        footer = tk.Frame(self.frame, bg=self.colors["background"], height=29)
        footer.pack(fill="x", padx=8, pady=(2, 4))
        footer.pack_propagate(False)
        self.summary_vars = {}
        self.summary_var = tk.StringVar(master=footer, value="")
        summary_items = (
            ("total", "کل محموله‌ها", self.colors["navy"]),
            ("draft", "پیش‌نویس", self.colors["accent"]),
            ("confirmed", "تأییدشده", "#20845C"),
            ("cancelled", "لغوشده", self.colors["danger"]),
        )
        summary_tints = {
            "total": "#E8EFF7", "draft": "#FFF0CC",
            "confirmed": "#DDF0E4", "cancelled": "#F8DEDE",
        }
        for key, label, tone in summary_items:
            cell = tk.Frame(footer, bg=summary_tints[key],
                            highlightbackground=self.colors["border"], highlightthickness=1)
            cell.pack(side="right", fill="y", padx=2)
            tk.Label(cell, text=label, bg=summary_tints[key],
                     fg=self.colors["text"], font=(self.font_family, 8, "bold"),
                     anchor="e").pack(side="right", padx=(6, 2), pady=2)
            value = tk.StringVar(master=footer, value="۰")
            self.summary_vars[key] = value
            tk.Label(cell, textvariable=value, bg=summary_tints[key],
                     fg=tone, font=(self.font_family, 10, "bold"),
                     anchor="e", width=4).pack(side="right", padx=(2, 6), pady=2)

    def _schedule_refresh(self):
        if self._search_job is not None:
            try:
                self.root.after_cancel(self._search_job)
            except tk.TclError:
                pass
        self._search_job = self.root.after(180, self.refresh)

    def _on_select(self, _event=None):
        selection = self.tree.selection()
        self.selected_id = selection[0] if selection else None
        item = next((row for row in self.rows if row["id"] == self.selected_id), None)
        self.edit_button.configure(state=("normal" if item and item["status"] in ("پیش‌نویس", "تأییدشده") and self._can_edit() else "disabled"))
        self.confirm_button.configure(state=("normal" if item and item["status"] == "پیش‌نویس" and self._can_confirm() else "disabled"))
        self.cancel_button.configure(state=("normal" if item and item["status"] == "تأییدشده" and self._can_cancel() else "disabled"))
        self.view_button.configure(state=("normal" if item else "disabled"))
        self.attach_button.configure(state=("normal" if item else "disabled"))
        self.label_button.configure(state=("normal" if item else "disabled"))

    def refresh(self):
        self._search_job = None
        if not self.frame.winfo_exists():
            return
        self.rows = self.service.list(self.search_var.get(), self.status_var.get())
        attachment_service = getattr(self.root, "_rasme_attachment_service", None)
        attachment_counts = attachment_counts_for_rows(attachment_service, "consignment", self.rows)
        self.tree.delete(*self.tree.get_children())
        resolver = getattr(self.root, "_rasme_user_display_name_resolver", None)
        for row in self.rows:
            status_tag = lifecycle_status_tag(row.get("status"))
            creator_name, created_time = record_audit_list_values(row, resolver)
            insert_kodkhoda_row(self.tree, "", "end", iid=row["id"], values=(
                row["status"], row["warehouse_name_snapshot"], row["owner_name_snapshot"],
                to_persian_digits(row["jalali_date"]), (
                    (str(row.get("waybill_reference_no") or "") + " | " + str(row["document_no"]))
                    if row.get("waybill_reference_no") else str(row["document_no"])),
                creator_name, created_time, attachment_indicator(attachment_counts.get(str(row["id"]), 0)),
            ), tags=((status_tag,) if status_tag else ()))
        counts = {
            "total": len(self.rows),
            "draft": sum(1 for row in self.rows if row["status"] == "پیش‌نویس"),
            "confirmed": sum(1 for row in self.rows if row["status"] == "تأییدشده"),
            "cancelled": sum(1 for row in self.rows if row["status"] == "لغوشده"),
        }
        for key, count in counts.items():
            self.summary_vars[key].set(to_persian_digits(count))
        self.summary_var.set(" | ".join("{}: {}".format(label, to_persian_digits(count))
                                         for label, count in (("کل محموله‌ها", counts["total"]),
                                                              ("پیش‌نویس", counts["draft"]),
                                                              ("تأییدشده", counts["confirmed"]),
                                                              ("لغوشده", counts["cancelled"]))))
        self.selected_id = None
        self._on_select()

    def _selected(self):
        return self.service.get(self.selected_id) if self.selected_id else None

    def attach_selected(self):
        item = self._selected()
        if not item:
            messagebox.showinfo("فایل‌های ضمیمه", "ابتدا محموله موردنظر را انتخاب کنید.", parent=self.frame)
            return
        service = getattr(self.root, "_rasme_attachment_service", None)
        return open_attachment_manager(self.frame, service, "consignment", item.get("id"),
            self.actor_user_id, self.font_family, self.theme_name,
            to_persian_digits(item.get("document_no", "")), on_change=self.refresh)

    def print_selected_labels(self):
        item = self._selected()
        if not item:
            messagebox.showinfo("چاپ لیبل بارنامه", "ابتدا محمولهٔ موردنظر را انتخاب کنید.", parent=self.frame)
            return
        return open_cargo_label_dialog(self.frame, item, self.font_family, self.theme_name)

    def new_consignment(self):
        if not self._can_create():
            return
        ConsignmentEditorDialog(self.root, self.service, self.party_service, self.catalog_service,
                                self.actor_user_id, self.permissions, self.font_family,
                                self.theme_name, on_saved=self._after_saved,
                                # Settlement is no longer part of consignment registration.
                                # The editor itself asks only whether to print the receipt.
                                on_confirmed=None,
                                base_currency_title=self.currency_title,
                                base_currency_code=self.base_currency,
                                vat_enabled=self.vat_enabled)

    def edit_selected(self):
        item = self._selected()
        if not item or item.get("status") not in ("پیش‌نویس", "تأییدشده") or not self._can_edit():
            return
        confirmed_edit = item.get("status") == "تأییدشده"
        reason = ""
        if confirmed_edit:
            if not self._can_confirm():
                messagebox.showwarning("عدم دسترسی", "برای اصلاح محموله قطعی، مجوز ثبت نسخهٔ جدید نیز لازم است.", parent=self.root)
                return
            source_ids = active_source_ids_for_consignment(self.root, item["id"])
            if source_ids is None:
                messagebox.showwarning("بررسی وابستگی‌ها", "بررسی منابع موجودی این محموله ممکن نشد؛ برای جلوگیری از مغایرت، ویرایش قطعی انجام نشد.", parent=self.root)
                return
            referenced = source_ids_used_by_sales(self.root, source_ids)
            if referenced is None:
                messagebox.showwarning("بررسی وابستگی‌ها", "بررسی تخصیص‌های فروش به منابع این محموله ممکن نشد؛ ویرایش قطعی انجام نشد.", parent=self.root)
                return
            if referenced:
                messagebox.showwarning("محموله وابسته به فروش", "حداقل یکی از منابع این محموله در فاکتور فروش دیگری تخصیص داده شده است؛ ابتدا آن فاکتور را تعیین تکلیف کنید.", parent=self.root)
                return
            reason = simpledialog.askstring("ویرایش محموله قطعی", "علت اصلاح نسخهٔ قطعی محموله را وارد کنید", parent=self.root)
            if reason is None:
                return
            if len(normalize_persian_display(reason).strip()) < 5:
                messagebox.showwarning("علت اصلاح", "علت اصلاح باید حداقل پنج نویسه داشته باشد.", parent=self.root)
                return
        ConsignmentEditorDialog(self.root, self.service, self.party_service, self.catalog_service,
                                self.actor_user_id, self.permissions, self.font_family,
                                self.theme_name, existing=item, on_saved=self._after_saved,
                                on_confirmed=None,
                                base_currency_title=self.currency_title,
                                base_currency_code=self.base_currency,
                                confirmed_edit=confirmed_edit, revision_reason=reason,
                                vat_enabled=self.vat_enabled)

    def _after_saved(self, _item):
        self.refresh()

    def confirm_selected(self):
        item = self._selected()
        if not item or not self._can_confirm():
            return
        if not ask_yes_no("تأیید محموله", "آیا اطلاعات این محموله بررسی شده و رسید آن تأیید شود؟\nپس از تأیید، اصلاح فقط از مسیر نسخه‌دار، با ثبت علت و کنترل اسناد وابسته امکان‌پذیر است.", parent=self.root):
            return
        try:
            confirmed_item = self.service.confirm(item["id"], self.actor_user_id)
        except ConsignmentValidationError as exc:
            messagebox.showerror("خطا", str(exc), parent=self.root)
            return
        self.refresh()
        if ask_yes_no(
            "چاپ رسید محموله",
            "محموله با موفقیت تأیید شد.\nآیا می‌خواهید صفحه چاپ رسید باز شود؟",
            parent=self.root,
        ):
            ConsignmentReceiptView(
                self.root, confirmed_item, self.font_family, self.theme_name,
                base_currency_title=self.currency_title, base_currency_code=self.base_currency,
            )

    def cancel_selected(self):
        item = self._selected()
        if not item or not self._can_cancel():
            return
        reason = simpledialog.askstring("لغو محموله", "علت لغو سند تأییدشده را وارد کنید", parent=self.root)
        if reason is None:
            return
        try:
            self.service.cancel(item["id"], reason, self.actor_user_id)
        except ConsignmentValidationError as exc:
            messagebox.showerror("خطا", str(exc), parent=self.root)
            return
        self.refresh()

    def view_selected(self):
        item = self._selected()
        if not item:
            return
        ConsignmentReceiptView(
            self.root, item, self.font_family, self.theme_name,
            base_currency_title=self.currency_title, base_currency_code=self.base_currency,
        )

    def dispose(self):
        if self._search_job is not None:
            try:
                self.root.after_cancel(self._search_job)
            except tk.TclError:
                pass
            self._search_job = None


class ConsignmentEditorDialog(object):
    def __init__(self, parent, service, party_service, catalog_service, actor_user_id,
                 permissions, font_family, theme_name, existing=None, on_saved=None,
                 base_currency_title="", base_currency_code="", confirmed_edit=False, revision_reason="",
                 on_confirmed=None, vat_enabled=True):

        self.parent = parent
        self.service = service
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.actor_user_id = actor_user_id
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.existing = existing
        self._closing = False
        self.on_saved = on_saved
        self.on_confirmed = on_confirmed
        self.vat_enabled = bool(vat_enabled)
        self.confirmed_edit = bool(confirmed_edit)
        self.revision_reason = normalize_persian_display(revision_reason or "").strip()
        self.reserved_document_no = ""
        self._reserved_number_key = None
        self.base_currency_code = str(base_currency_code or "")
        self.base_currency_title = base_currency_title or CURRENCY_TITLES.get(self.base_currency_code, "")
        self.attachments_service = getattr(parent.winfo_toplevel(), "_rasme_attachment_service", None)
        self.lines = []
        self.transport_vars = {}
        self.transport_boxes = {}
        self.owner_rows = self.party_service.list_parties(role="cargo_owner", status="فعال")
        self.warehouse_rows = self.catalog_service.list_warehouses(active_only=True)
        self.owner_labels = [self._owner_label(row) for row in self.owner_rows]
        self.owner_map = dict(zip(self.owner_labels, self.owner_rows))
        self.selected_owner = next((row for row in self.owner_rows
                                    if self.existing and row.get("id") == self.existing.get("owner_party_id")),
                                   self.owner_rows[0] if self.owner_rows else None)
        if self.existing is None and self.selected_owner:
            self._reserve_number_for_owner(self.selected_owner, on_date=date.today(), force=True)
        self.warehouse_labels = [row["name"] for row in self.warehouse_rows]
        self.warehouse_map = dict(zip(self.warehouse_labels, self.warehouse_rows))
        self.top = tk.Toplevel(parent)
        self.attachments_service = getattr(parent.winfo_toplevel(), "_rasme_attachment_service", None)
        self.pending_attachment_paths = []
        self.top.consignment_editor = self
        self.top.title("ثبت رسید محموله امانی" if existing is None else
                       ("ویرایش محموله (نسخه قطعی)" if self.confirmed_edit else "ویرایش محموله"))
        self.top.configure(bg=self.colors["background"])
        self.top.geometry("1040x680")
        self.top.minsize(800, 500)
        self.top.transient(parent)
        self.top.grab_set()
        self._build()
        enable_rtl_keyboard_navigation(self.top)
        if existing:
            self._load_existing(existing)
        else:
            self._set_default_transport()
        fit_toplevel_to_screen(self.top, 1040, 680, min_width=800, min_height=500)
        self.top.protocol("WM_DELETE_WINDOW", self.close)

    def _field(self, parent, label, value="", width=18):
        host = tk.Frame(parent, bg=self.colors["surface"])
        build_rtl_field_caption(
            host, label, self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).pack(anchor="e", fill="x")
        entry = ttk.Entry(host, justify="right", font=(self.font_family, 9), width=width)
        entry.insert(0, str(value or ""))
        entry.pack(fill="x", pady=(2, 0))
        host.entry = entry
        return host

    def _build(self):
        # Put draft/confirm/close actions directly at the top of the window.
        # The long receipt form scrolls below this always-visible action bar.
        buttons = tk.Frame(self.top, bg=self.colors["background"], height=44,
                           highlightbackground=self.colors["border"], highlightthickness=1)
        self.action_bar = buttons
        buttons.pack(side="top", fill="x", padx=8, pady=(5, 2))
        buttons.pack_propagate(False)
        build_kodkhoda_button(buttons, "بستن", self.close, self.font_family, self.theme_name).pack(side="left", padx=3, pady=3)
        if self.confirmed_edit:
            build_kodkhoda_button(buttons, "ذخیره و ثبت نسخه جدید", lambda: self.save_draft(confirm_after=True),
                                  self.font_family, self.theme_name, primary=True).pack(side="right", padx=3, pady=3)
        else:
            build_kodkhoda_button(buttons, "ذخیره پیش‌نویس", self.save_draft,
                                  self.font_family, self.theme_name).pack(side="right", padx=3, pady=3)
            if "consignments.post" in self.permissions:
                build_kodkhoda_button(buttons, "ذخیره و تأیید رسید", lambda: self.save_draft(confirm_after=True),
                                      self.font_family, self.theme_name, primary=True).pack(side="right", padx=3, pady=3)
        self.attachments_button = build_rtl_caption_button(
            buttons, "مدارک مستند (اختیاری)", self.choose_pending_attachments,
            self.font_family, 8, self.colors["accent"], "#FFFFFF",
            self.colors.get("navy_2", self.colors["accent"]),
            self.colors.get("navy", self.colors["accent"]),
            border=self.colors.get("border"), padx=9, pady=4,
        )
        self.attachments_button.pack(side="right", padx=3, pady=3)
        self.attachments_count_var = tk.StringVar(master=buttons, value="")
        self.attachments_count_label = tk.Label(
            buttons, textvariable=self.attachments_count_var, bg=self.colors["background"],
            fg=self.colors["muted"], font=(self.font_family, 8), anchor="e",
        )
        self.attachments_count_label.pack(side="right", padx=(2, 5), pady=3)

        self.scroll_area = tk.Frame(self.top, bg=self.colors["background"])
        self.scroll_area.pack(side="top", fill="both", expand=True)
        self.form_canvas = tk.Canvas(
            self.scroll_area, bg=self.colors["background"], highlightthickness=0,
            borderwidth=0,
        )
        self.form_scrollbar = ttk.Scrollbar(
            self.scroll_area, orient="vertical", command=self.form_canvas.yview,
        )
        self.form_canvas.configure(yscrollcommand=self.form_scrollbar.set)
        self.form_scrollbar.pack(side="right", fill="y")
        self.form_canvas.pack(side="left", fill="both", expand=True)
        self.form_content = tk.Frame(self.form_canvas, bg=self.colors["background"])
        self._form_window = self.form_canvas.create_window(
            (0, 0), window=self.form_content, anchor="nw",
        )

        def update_scroll_region(_event=None):
            try:
                self.form_canvas.configure(scrollregion=self.form_canvas.bbox("all"))
            except tk.TclError:
                pass

        def fit_form_width(event):
            try:
                self.form_canvas.itemconfigure(self._form_window, width=max(1, event.width))
            except tk.TclError:
                pass

        self.form_content.bind("<Configure>", update_scroll_region, add="+")
        self.form_canvas.bind("<Configure>", fit_form_width, add="+")

        build_kodkhoda_header(self.form_content, "ثبت رسید تحویل محموله امانی",
                              self.font_family, self.theme_name, height=64)

        head = build_kodkhoda_section(self.form_content, "مشخصات محموله", self.font_family,
                                      self.theme_name, padx=6, pady=1)
        body = head.content
        body.grid_columnconfigure(0, weight=1, uniform="consignment_head")
        body.grid_columnconfigure(1, weight=1, uniform="consignment_head")

        self.date_host = self._field(body, "تاریخ محموله (شمسی)", format_jalali(date.today()), 18)
        bind_persian_input(self.date_host.entry, convert_digits=True)
        attach_jalali_calendar(self.date_host.entry, self.font_family, self.theme_name)
        self.date_host.entry.bind("<FocusOut>", self._date_for_number_changed, add="+")
        self.date_host.entry.bind("<Return>", self._date_for_number_changed, add="+")
        self.date_host.grid(row=0, column=0, sticky="ew", padx=4, pady=2)
        document_number = (self.existing or {}).get("document_no") or self.reserved_document_no
        self.document_number_host = build_readonly_code_field(
            body, "شماره محموله (تولید خودکار)", document_number,
            self.font_family, self.theme_name, width=28,
        )
        self.document_number_host.grid(row=0, column=1, sticky="ew", padx=4, pady=2)

        warehouse_host = tk.Frame(body, bg=self.colors["surface"])
        tk.Label(warehouse_host, text="انبار مقصد", bg=self.colors["surface"],
                 fg=self.colors["text"], font=(self.font_family, 8, "bold"),
                 anchor="e", justify="right").pack(anchor="e", fill="x")
        self.warehouse_var = tk.StringVar(master=body)
        self.warehouse_combo = ttk.Combobox(body, textvariable=self.warehouse_var,
                                            values=self.warehouse_labels, state="readonly",
                                            justify="right", font=(self.font_family, 9))
        self.warehouse_combo.pack(in_=warehouse_host, fill="x", pady=(2, 0), ipady=2)
        warehouse_host.grid(row=1, column=0, sticky="ew", padx=4, pady=2)
        if self.warehouse_labels:
            self.warehouse_combo.set(self.warehouse_labels[0])

        owner_host = tk.Frame(body, bg=self.colors["surface"])
        tk.Label(owner_host, text="صاحب جنس", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 8, "bold"), anchor="e", justify="right").pack(anchor="e", fill="x")
        owner_controls = tk.Frame(owner_host, bg=self.colors["surface"])
        owner_controls.pack(fill="x", pady=(2, 0))
        self.owner_var = tk.StringVar(master=body)
        self.owner_combo = ttk.Combobox(owner_controls, textvariable=self.owner_var,
                                        values=self.owner_labels, state="readonly",
                                        justify="right", font=(self.font_family, 9))
        self.owner_combo.pack(side="right", fill="x", expand=True, ipady=2)
        self.owner_combo.bind("<<ComboboxSelected>>", self._owner_combo_changed, add="+")
        build_kodkhoda_button(owner_controls, "جست‌وجو", self._choose_owner,
                              self.font_family, self.theme_name).pack(side="left", padx=(4, 0))
        self.owner_add_button = None
        if "parties.create" in self.permissions:
            self.owner_add_button = build_kodkhoda_button(
                owner_controls, "افزودن صاحب بار", self._quick_add_owner,
                self.font_family, self.theme_name, primary=True,
            )
            self.owner_add_button.pack(side="left", padx=(4, 0))
        owner_host.grid(row=1, column=1, sticky="ew", padx=4, pady=2)
        if self.owner_labels:
            self.owner_combo.set(self.owner_labels[0])
            self.selected_owner = self.owner_map[self.owner_labels[0]]
        self.waybill_reference_host = self._field(
            body, "شماره بارنامه مرجع (قابل تکرار)",
            (self.existing or {}).get("waybill_reference_no", ""), 24,
        )
        bind_persian_input(self.waybill_reference_host.entry, convert_digits=True)
        self.waybill_reference_host.grid(row=2, column=0, sticky="ew", padx=4, pady=2)
        self.notes_host = self._field(body, "توضیحات محموله", (self.existing or {}).get("notes", ""), 24)
        self.notes_host.grid(row=2, column=1, sticky="ew", padx=4, pady=2)
        self.vat_amount_host = self._field(
            body, "مالیات بر ارزش افزوده محموله", to_persian_digits((self.existing or {}).get("vat_amount_minor", 0)), 18,
        )
        bind_persian_input(self.vat_amount_host.entry, convert_digits=True)
        if self.vat_enabled:
            self.vat_amount_host.grid(row=3, column=0, sticky="ew", padx=4, pady=2)
        for combo in (self.owner_combo, self.warehouse_combo):
            configure_rtl_combobox(combo, self.font_family, 9, self.theme_name, self.colors)

        lines_section = build_kodkhoda_section(self.form_content, "اقلام و ردیف‌های بار", self.font_family,
                                               self.theme_name, padx=6, pady=1)
        line_toolbar = tk.Frame(lines_section.content, bg=self.colors["surface"])
        line_toolbar.pack(fill="x")
        build_kodkhoda_button(line_toolbar, "افزودن ردیف کالا", self.add_line,
                              self.font_family, self.theme_name, primary=True).pack(side="right", padx=3, pady=2)
        build_kodkhoda_button(line_toolbar, "ویرایش ردیف انتخاب‌شده", self.edit_selected_line,
                              self.font_family, self.theme_name).pack(side="right", padx=3, pady=2)
        build_kodkhoda_button(line_toolbar, "حذف ردیف انتخاب‌شده", self.remove_line,
                              self.font_family, self.theme_name).pack(side="right", padx=3, pady=2)
        # Treeview columns are declared left-to-right; code therefore sits just
        # to the left of the rightmost row number in the Persian visual order.
        columns = ("net", "gross", "qty", "unit", "grade", "mark", "product", "code", "number")
        line_host = tk.Frame(lines_section.content, bg=self.colors["surface"])
        line_host.pack(fill="both", expand=True, padx=2, pady=1)
        line_host.grid_rowconfigure(0, weight=1)
        line_host.grid_columnconfigure(0, weight=1)
        self.line_tree = ttk.Treeview(line_host, columns=columns, show="headings", height=5)
        header_map = {
            "net": "خالص اظهار صاحب بار",
            "gross": "ناخالص اظهار صاحب بار",
            "qty": "مقدار تحویلی", "unit": "واحد تحویل", "grade": "درجه", "mark": "علامت بار",
            "product": "نام کالا", "code": "کد کالا", "number": "ردیف",
        }
        widths = {"net": 96, "gross": 104, "qty": 78, "unit": 82,
                  "grade": 72, "mark": 92, "product": 155, "code": 105, "number": 48}
        line_style, _ = configure_kodkhoda_treeview(
            self.top, self.font_family, self.theme_name, style_prefix="ConsignmentEditorLines",
        )
        self.line_tree.configure(style=line_style)
        configure_kodkhoda_tree_rows(self.line_tree, self.theme_name)
        for column in columns:
            self.line_tree.heading(column, text=header_map[column], anchor="e")
            self.line_tree.column(column, width=widths[column], minwidth=42,
                                  anchor="e", stretch=(column == "product"))
        line_scrollbar = ttk.Scrollbar(line_host, orient="vertical", command=self.line_tree.yview)
        self.line_tree.configure(yscrollcommand=line_scrollbar.set)
        self.line_tree.grid(row=0, column=0, sticky="nsew")
        line_scrollbar.grid(row=0, column=1, sticky="ns")
        self.line_tree.bind("<Double-1>", lambda _event: self.edit_selected_line(), add="+")

        transport_section = build_kodkhoda_section(self.form_content, "هزینه‌های حمل دو مسیر", self.font_family,
                                                   self.theme_name, padx=6, pady=1)
        self.transport_vars = {}
        self.transport_boxes = {}
        transport_grid = tk.Frame(transport_section.content, bg=self.colors["surface"])
        transport_grid.pack(fill="x")
        for col in range(2):
            transport_grid.grid_columnconfigure(col, weight=1)
        for index, code in enumerate(TRANSPORT_LABELS):
            # First route belongs on the right in the Persian RTL layout.
            col = 1 - index
            self._build_transport_leg(transport_grid, code, TRANSPORT_LABELS[code], col)

        self.error_var = tk.StringVar(master=self.top, value="")
        tk.Label(self.form_content, textvariable=self.error_var, bg=self.colors["background"],
                 fg=self.colors["danger"], font=(self.font_family, 8), anchor="e",
                 justify="right").pack(fill="x", padx=12, pady=(0, 5))
        self._form_scroll_cleanup = bind_mousewheel_scrolling(
            self.form_canvas, scope_widget=self.scroll_area,
        )
        # form_content and form_canvas already maintain the scroll region and
        # viewport width. Binding the same work to every Toplevel Configure
        # event caused a high-frequency callback storm while laying out dialogs.

    def _build_transport_leg(self, parent, code, title, column):
        # Each route has a simple first layer; percentage basis and shared
        # allocations appear only when the selected calculation requires them.
        box = tk.LabelFrame(parent, text=title, bg=self.colors["surface"], fg=self.colors["text"],
                            font=(self.font_family, 8, "bold"), padx=5, pady=4,
                            labelanchor="ne", bd=1, relief="groove")
        box.grid(row=0, column=column, sticky="nsew", padx=3, pady=2)
        for col in range(4):
            box.grid_columnconfigure(col, weight=1 if col in (0, 2) else 0)

        def add_label(text, row, col, **kwargs):
            # All captions beside editable controls use the shared field-caption
            # renderer so decorative colons and RTL parentheses are normalized.
            label = build_rtl_field_caption(
                box, text, self.font_family, 8, self.colors["surface"],
                self.colors["text"], bold=False,
            )
            label.grid(row=row, column=col, sticky="e", padx=3, pady=2)
            return label

        fields = {}
        fields["mode"] = tk.StringVar(master=box, value="مبلغ ثابت")
        mode_widget = ttk.Combobox(
            box, textvariable=fields["mode"], values=("مبلغ ثابت", "درصد"),
            state="readonly", width=11, justify="right", font=(self.font_family, 8),
        )
        mode_widget.grid(row=0, column=2, sticky="ew", padx=2, pady=2)
        add_label("روش محاسبه", 0, 3)

        fields["value"] = tk.StringVar(master=box, value="۰")
        value_entry = ttk.Entry(box, textvariable=fields["value"], width=12, justify="right",
                                font=(self.font_family, 9))
        value_entry.grid(row=0, column=0, sticky="ew", padx=2, pady=2)
        bind_grouped_amount_entry(
            value_entry, should_format=lambda f=fields: f["mode"].get() == "مبلغ ثابت",
        )
        bind_persian_numeric_input(value_entry)
        fields["value_label_var"] = tk.StringVar(master=box, value="مبلغ هزینه")
        value_label = add_label("", 0, 1)
        value_label.configure(textvariable=fields["value_label_var"])

        fields["basis"] = tk.StringVar(master=box, value="۰")
        basis_entry = ttk.Entry(box, textvariable=fields["basis"], width=12, justify="right",
                                font=(self.font_family, 9))
        basis_entry.grid(row=1, column=2, sticky="ew", padx=2, pady=2)
        bind_grouped_amount_entry(basis_entry)
        bind_persian_numeric_input(basis_entry)
        basis_label = add_label("مبلغ مبنا برای درصد", 1, 3)

        fields["payer"] = tk.StringVar(master=box, value="فروشگاه")
        payer_widget = ttk.Combobox(
            box, textvariable=fields["payer"], values=("فروشگاه", "صاحب بار"),
            state="readonly", width=11, justify="right", font=(self.font_family, 8),
        )
        payer_widget.grid(row=1, column=0, sticky="ew", padx=2, pady=2)
        add_label("پرداخت اولیه", 1, 1)

        fields["bearer"] = tk.StringVar(master=box, value="فروشگاه")
        bearer_widget = ttk.Combobox(
            box, textvariable=fields["bearer"], values=("فروشگاه", "صاحب بار", "مشترک"),
            state="readonly", width=11, justify="right", font=(self.font_family, 8),
        )
        bearer_widget.grid(row=2, column=2, sticky="ew", padx=2, pady=2)
        add_label("هزینه نهایی با", 2, 3)
        tk.Label(
            box, text="اول پرداخت‌کننده کرایه را مشخص کنید؛ سپس تعیین کنید هزینه در نهایت با چه کسی است.",
            bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 7), anchor="e", justify="right", wraplength=360,
        ).grid(row=2, column=0, columnspan=2, sticky="e", padx=3, pady=2)

        shared = tk.Frame(box, bg=self.colors["accent_soft"],
                          highlightbackground=self.colors["border"], highlightthickness=1)
        shared.grid(row=3, column=0, columnspan=4, sticky="ew", padx=2, pady=(3, 1))
        for col in range(6):
            shared.grid_columnconfigure(col, weight=1 if col in (0, 2, 4) else 0)
        fields["allocation_mode"] = tk.StringVar(master=shared, value="درصد")
        allocation_widget = ttk.Combobox(
            shared, textvariable=fields["allocation_mode"], values=("درصد", "مبلغ ثابت"),
            state="readonly", width=9, justify="right", font=(self.font_family, 8),
        )
        allocation_widget.grid(row=0, column=4, sticky="ew", padx=2, pady=3)
        tk.Label(shared, text="روش تقسیم", bg=self.colors["accent_soft"], fg=self.colors["text"],
                 font=(self.font_family, 8, "bold"), anchor="e").grid(row=0, column=5, padx=3, pady=3)
        fields["owner_pct"] = tk.StringVar(master=shared, value="۰")
        owner_entry = ttk.Entry(shared, textvariable=fields["owner_pct"], width=8, justify="right",
                                font=(self.font_family, 9))
        owner_entry.grid(row=0, column=2, sticky="ew", padx=2, pady=3)
        bind_grouped_amount_entry(
            owner_entry, should_format=lambda f=fields: f["allocation_mode"].get() == "مبلغ ثابت",
        )
        bind_persian_numeric_input(owner_entry)
        fields["owner_share_label"] = tk.StringVar(master=shared, value="سهم صاحب بار (٪)")
        owner_label = build_rtl_field_caption(
            shared, "", self.font_family, 8, self.colors["accent_soft"],
            self.colors["text"], bold=False, textvariable=fields["owner_share_label"],
        )
        owner_label.grid(row=0, column=3, padx=3, pady=3, sticky="e")
        fields["shop_pct"] = tk.StringVar(master=shared, value="۱۰۰")
        shop_entry = ttk.Entry(shared, textvariable=fields["shop_pct"], width=8, justify="right",
                               font=(self.font_family, 9))
        shop_entry.grid(row=0, column=0, sticky="ew", padx=2, pady=3)
        bind_grouped_amount_entry(
            shop_entry, should_format=lambda f=fields: f["allocation_mode"].get() == "مبلغ ثابت",
        )
        bind_persian_numeric_input(shop_entry)
        fields["shop_share_label"] = tk.StringVar(master=shared, value="سهم فروشگاه (٪)")
        shop_label = build_rtl_field_caption(
            shared, "", self.font_family, 8, self.colors["accent_soft"],
            self.colors["text"], bold=False, textvariable=fields["shop_share_label"],
        )
        shop_label.grid(row=0, column=1, padx=3, pady=3, sticky="e")

        fields["widgets"] = {
            "mode": mode_widget, "value": value_entry, "value_label": value_label,
            "basis": basis_entry, "basis_label": basis_label, "payer": payer_widget,
            "bearer": bearer_widget, "shared": shared, "allocation": allocation_widget,
            "owner_entry": owner_entry, "shop_entry": shop_entry,
        }
        fields["share_touched"] = False
        mode_widget.bind("<<ComboboxSelected>>", lambda _e, c=code: self._refresh_transport_leg(c), add="+")
        bearer_widget.bind("<<ComboboxSelected>>", lambda _e, c=code: self._on_transport_bearer_changed(c), add="+")
        allocation_widget.bind("<<ComboboxSelected>>", lambda _e, c=code: self._refresh_transport_leg(c), add="+")
        self.transport_vars[code] = fields
        self.transport_boxes[code] = box
        for combo in (mode_widget, payer_widget, bearer_widget, allocation_widget):
            configure_rtl_combobox(combo, self.font_family, 8, self.theme_name, self.colors)
        self._refresh_transport_leg(code)

    def _refresh_transport_leg(self, code):
        fields = self.transport_vars.get(code)
        if not fields:
            return
        widgets = fields["widgets"]
        if fields["mode"].get() == "درصد":
            fields["value_label_var"].set("نرخ هزینه (٪)")
            widgets["basis"].grid()
            widgets["basis_label"].grid()
        else:
            fields["value_label_var"].set("مبلغ هزینه")
            widgets["basis"].grid_remove()
            widgets["basis_label"].grid_remove()
        if fields["bearer"].get() == "مشترک":
            widgets["shared"].grid()
        else:
            widgets["shared"].grid_remove()
        suffix = "مبلغ" if fields["allocation_mode"].get() == "مبلغ ثابت" else "(٪)"
        fields["owner_share_label"].set("سهم صاحب بار {}".format(suffix))
        fields["shop_share_label"].set("سهم فروشگاه {}".format(suffix))

    def _on_transport_bearer_changed(self, code):
        fields = self.transport_vars.get(code)
        if not fields:
            return
        if fields["bearer"].get() == "مشترک" and not fields.get("share_touched"):
            # Shared costs require an explicit allocation rather than a hidden assumption.
            fields["owner_pct"].set("")
            fields["shop_pct"].set("")
            fields["share_touched"] = True
        self._refresh_transport_leg(code)

    def _quick_add_owner(self):
        if "parties.create" not in self.permissions:
            return
        open_party_quick_add(
            self.top, self.party_service, "cargo_owner", self.actor_user_id,
            self._on_owner_chosen, self.font_family, self.theme_name,
        )

    def _choose_owner(self):
        open_party_picker(
            self.top, self.party_service, self._on_owner_chosen,
            role="cargo_owner", font_family=self.font_family,
            theme_name=self.theme_name, actor_user_id=self.actor_user_id,
            permissions=self.permissions,
        )

    @staticmethod
    def _owner_label(record):
        name = normalize_persian_display(record.get("display_name", "صاحب بار"))
        custom_code = to_persian_digits(str(record.get("custom_code") or "").strip())
        code_part = " — کد اختصاصی {}".format(custom_code) if custom_code else ""
        # The owner picker shows the human-readable name and exclusive business
        # code only; internal case/file numbers are intentionally omitted.
        return "{}{}".format(name, code_part)

    def _selected_owner_record(self):
        return self.owner_map.get(self.owner_var.get()) or self.selected_owner

    def _date_for_number_changed(self, _event=None):
        self._refresh_reserved_number()
        return None

    def _refresh_reserved_number(self, force=False):
        if self.existing is not None:
            return self.reserved_document_no
        owner = self._selected_owner_record()
        if not owner:
            return self.reserved_document_no
        try:
            _jalali, gregorian_text = _jalali_parts(self.date_host.entry.get())
            on_date = datetime.strptime(gregorian_text, "%Y-%m-%d").date()
        except Exception:
            return self.reserved_document_no
        return self._reserve_number_for_owner(owner, on_date=on_date, force=force)

    def _reserve_number_for_owner(self, owner, on_date=None, force=False):
        if self.existing is not None or not owner:
            return self.reserved_document_no
        on_date = on_date or date.today()
        reservation_key = (str(owner.get("id") or ""), on_date.isoformat())
        if not force and reservation_key == self._reserved_number_key and self.reserved_document_no:
            return self.reserved_document_no
        self.reserved_document_no = self.service.reserve_document_no(owner.get("id"), on_date=on_date, actor_user_id=self.actor_user_id)
        self._reserved_number_key = reservation_key
        host = getattr(self, "document_number_host", None)
        if host is not None:
            host.variable.set(self.reserved_document_no)
        return self.reserved_document_no

    def _owner_combo_changed(self, _event=None):
        owner = self.owner_map.get(self.owner_var.get())
        if owner:
            self.selected_owner = owner
            self._refresh_reserved_number()

    def _on_owner_chosen(self, record):
        self.selected_owner = dict(record)
        label = next((name for name, row in self.owner_map.items() if row["id"] == record["id"]), None)
        if label is None:
            label = self._owner_label(record)
            self.owner_map[label] = dict(record)
            self.owner_combo.configure(values=list(self.owner_map))
        self.owner_var.set(label)
        self.owner_combo.set(label)
        self._refresh_reserved_number(force=True)

    def _set_default_transport(self):
        for fields in self.transport_vars.values():
            fields["mode"].set("مبلغ ثابت")
            fields["value"].set("۰")
            fields["basis"].set("۰")
            fields["payer"].set("فروشگاه")
            fields["bearer"].set("فروشگاه")
            fields["allocation_mode"].set("درصد")
            fields["owner_pct"].set("۰")
            fields["shop_pct"].set("۱۰۰")
            fields["share_touched"] = False
        for code in self.transport_vars:
            self._refresh_transport_leg(code)

    def _load_existing(self, item):
        self.date_host.entry.delete(0, "end")
        self.date_host.entry.insert(0, to_persian_digits(item["jalali_date"]))
        owner_label = next((label for label, row in self.owner_map.items() if row["id"] == item["owner_party_id"]), "")
        self.owner_var.set(owner_label)
        self.owner_combo.set(owner_label)
        self.selected_owner = self.owner_map.get(owner_label)
        self.warehouse_combo.set(item["warehouse_name_snapshot"])
        self.notes_host.entry.delete(0, "end")
        self.notes_host.entry.insert(0, item.get("notes", ""))
        self.waybill_reference_host.entry.delete(0, "end")
        self.waybill_reference_host.entry.insert(0, to_persian_digits(item.get("waybill_reference_no", "")))
        self.vat_amount_host.entry.delete(0, "end")
        self.vat_amount_host.entry.insert(0, to_persian_digits(item.get("vat_amount_minor", 0)))
        self.lines = []
        for row in item["lines"]:
            self.lines.append({
                "product_id": row["product_id"], "cargo_mark": row["cargo_mark"], "grade": row["grade"],
                "delivery_unit_id": row["delivery_unit_id"], "delivered_quantity": row["delivered_quantity"],
                "gross_weight_kg": row["gross_weight_kg"] or "", "container_weight_kg": row["container_weight_kg"] or "",
                "actual_base_quantity": row["base_quantity"], "notes": row["notes"],
                "_product_name": row["product_name_snapshot"],
                "_product_code": row.get("product_code_snapshot", ""),
                "_unit_name": row["delivery_unit_name_snapshot"],
                "_base_name": row["base_unit_name_snapshot"], "_net": row["net_weight_kg"] or "",
                "_gross": row["gross_weight_kg"] or "",
            })
        self._render_lines()
        costs = {row["leg_code"]: row for row in item.get("transport_costs", [])}
        for code, fields in self.transport_vars.items():
            row = costs.get(code)
            if not row:
                continue
            fields["mode"].set(row["calculation_mode"])
            fields["value"].set(to_persian_digits(row["input_value"]))
            fields["basis"].set(to_persian_digits(row["calculation_basis"]))
            fields["payer"].set(row["actual_payer_type"])
            fields["bearer"].set(row["bearer_mode"])
            fields["allocation_mode"].set(row.get("allocation_mode", "درصد"))
            if row.get("allocation_mode") == "مبلغ ثابت":
                fields["owner_pct"].set(to_persian_digits(row.get("owner_share_amount", 0)))
                fields["shop_pct"].set(to_persian_digits(row.get("shop_share_amount", 0)))
            else:
                fields["owner_pct"].set(to_persian_digits(row["owner_share_percent"]))
                fields["shop_pct"].set(to_persian_digits(row["shop_share_percent"]))
            fields["share_touched"] = True
            self._refresh_transport_leg(code)

    def add_line(self):
        ConsignmentLineDialog(
            self.top, self.catalog_service, self.font_family, self.theme_name,
            on_add=lambda record: self._append_line(record),
            actor_user_id=self.actor_user_id, permissions=self.permissions,
        )

    def edit_selected_line(self):
        """Open the selected draft line in-place; never remove/re-add the row."""
        selection = self.line_tree.selection()
        if not selection:
            messagebox.showinfo(
                "ویرایش ردیف کالا",
                "ابتدا ردیف کالای موردنظر را انتخاب کنید یا روی آن دوبار کلیک کنید.",
                parent=self.top,
            )
            return
        try:
            index = int(selection[0])
            if index < 0 or index >= len(self.lines):
                raise IndexError(index)
        except (TypeError, ValueError, IndexError):
            messagebox.showwarning("ویرایش ردیف کالا", "ردیف انتخاب‌شده معتبر نیست.", parent=self.top)
            return

        ConsignmentLineDialog(
            self.top, self.catalog_service, self.font_family, self.theme_name,
            on_add=lambda record, line_index=index: self._replace_line(line_index, record),
            actor_user_id=self.actor_user_id, permissions=self.permissions,
            existing_record=dict(self.lines[index]),
        )

    def _replace_line(self, index, record):
        if not (0 <= index < len(self.lines)):
            return
        self.lines[index] = record
        self._render_lines()
        iid = str(index)
        if self.line_tree.exists(iid):
            self.line_tree.selection_set(iid)
            self.line_tree.focus(iid)
            self.line_tree.see(iid)

    def _append_line(self, record):
        self.lines.append(record)
        self._render_lines()

    def _render_lines(self):
        self.line_tree.delete(*self.line_tree.get_children())
        for index, row in enumerate(self.lines, start=1):
            product_code = row.get("_product_code", "")
            if not product_code and row.get("product_id"):
                try:
                    product = self.catalog_service.get_product(row["product_id"])
                    product_code = product.get("product_code", "")
                    row["_product_code"] = product_code
                except Exception:
                    product_code = ""
            insert_kodkhoda_row(self.line_tree, "", "end", iid=str(index - 1), values=(
                to_persian_digits(row.get("_net", "")),
                to_persian_digits(row.get("_gross", "")),
                to_persian_digits(row.get("delivered_quantity", "")),
                row.get("_unit_name", ""), row.get("grade", ""), format_cargo_mark_display(row.get("cargo_mark", "")),
                row.get("_product_name", ""), to_persian_digits(product_code), to_persian_digits(index),
            ))

    def remove_line(self):
        selection = self.line_tree.selection()
        if not selection:
            return
        index = int(selection[0])
        if 0 <= index < len(self.lines):
            self.lines.pop(index)
            self._render_lines()

    def _payload(self):
        owner = self.owner_map.get(self.owner_var.get()) or self.selected_owner
        warehouse = self.warehouse_map.get(self.warehouse_var.get())
        if not owner:
            raise ConsignmentValidationError("صاحب بار را انتخاب کنید.")
        if not warehouse:
            raise ConsignmentValidationError("انبار مقصد را انتخاب کنید.")
        costs = {}
        for code, fields in self.transport_vars.items():
            costs[code] = {
                "calculation_mode": fields["mode"].get(),
                "input_value": fields["value"].get(),
                "calculation_basis": fields["basis"].get(),
                "actual_payer_type": fields["payer"].get(),
                "bearer_mode": fields["bearer"].get(),
                "allocation_mode": fields["allocation_mode"].get(),
                "owner_share_percent": fields["owner_pct"].get(),
                "shop_share_percent": fields["shop_pct"].get(),
                "owner_share_amount": fields["owner_pct"].get(),
                "shop_share_amount": fields["shop_pct"].get(),
            }
        clean_lines = []
        for row in self.lines:
            clean_lines.append({key: row.get(key, "") for key in (
                "product_id", "cargo_mark", "grade", "delivery_unit_id", "delivered_quantity",
                "gross_weight_kg", "container_weight_kg", "actual_base_quantity", "notes",
                "commission_mode", "commission_value", "commission_unit_id",
            )})
        return {
            "owner_party_id": owner["id"], "warehouse_id": warehouse["id"],
            "jalali_date": self.date_host.entry.get(), "notes": self.notes_host.entry.get(),
            "waybill_reference_no": self.waybill_reference_host.entry.get(),
            "vat_amount_minor": (self.vat_amount_host.entry.get() if self.vat_enabled else
                                 str((self.existing or {}).get("vat_amount_minor", 0))),
            "lines": clean_lines, "transport_costs": costs,
        }

    def choose_pending_attachments(self):
        if self.attachments_service is None:
            messagebox.showwarning("مدارک مستند", "سرویس مدارک مستند در دسترس نیست.", parent=self.top)
            return
        chosen = filedialog.askopenfilenames(parent=self.top, title="انتخاب مدارک مستند (اختیاری)",
                                             filetypes=(("همهٔ فایل‌ها", "*.*"),))
        if not chosen:
            return
        existing = set(self.pending_attachment_paths)
        for path in chosen:
            if path not in existing:
                self.pending_attachment_paths.append(path)
                existing.add(path)
        self.attachments_button.configure(text="مدارک مستند (اختیاری)")
        self.attachments_count_var.set(
            "{} فایل انتخاب شده".format(to_persian_digits(len(self.pending_attachment_paths)))
            if self.pending_attachment_paths else ""
        )

    def _attach_pending_files(self, document):
        failed = []
        if self.pending_attachment_paths and self.attachments_service is not None:
            for path in list(self.pending_attachment_paths):
                try:
                    self.attachments_service.add_file("consignment", document["id"], path, self.actor_user_id)
                    self.pending_attachment_paths.remove(path)
                except Exception:
                    failed.append(path)
        elif self.pending_attachment_paths:
            failed = list(self.pending_attachment_paths)
        self.attachments_button.configure(text="مدارک مستند (اختیاری)")
        self.attachments_count_var.set(
            "{} فایل انتخاب شده".format(to_persian_digits(len(self.pending_attachment_paths)))
            if self.pending_attachment_paths else ""
        )
        return failed

    def save_draft(self, confirm_after=False):
        confirmed_item = None
        try:
            payload = self._payload()
            if self.existing and self.confirmed_edit:
                item = self.service.revise_confirmed(
                    self.existing["id"], payload, self.actor_user_id, self.revision_reason,
                )
                confirmed_item = item if item.get("status") == "تأییدشده" else None
            elif self.existing:
                item = self.service.update_draft(self.existing["id"], payload, self.actor_user_id)
                self.reserved_document_no = item.get("document_no", self.reserved_document_no)
                self.document_number_host.variable.set(self.reserved_document_no)
            else:
                item = self.service.create_draft(
                    payload, self.actor_user_id,
                    reserved_document_no=self.reserved_document_no,
                )
                self.reserved_document_no = item.get("document_no", self.reserved_document_no)
                self.document_number_host.variable.set(self.reserved_document_no)
            if confirm_after and not self.confirmed_edit:
                confirmed_item = self.service.confirm(item["id"], self.actor_user_id)
                item = confirmed_item
        except Exception as exc:
            messagebox.showerror("ثبت محموله", str(exc), parent=self.top)
            return
        if self.confirmed_edit and item.get("status") == "پیش‌نویس":
            messagebox.showwarning("نسخه اصلاحی ذخیره شد", "نسخه جدید محموله ذخیره شده اما قطعی‌سازی کامل نشد؛ سند در وضعیت پیش‌نویس باقی مانده است. پس از بررسی می‌توانید آن را از فهرست قطعی کنید.", parent=self.top)
        failed_attachments = self._attach_pending_files(item)
        if failed_attachments:
            messagebox.showwarning(
                "ثبت محموله و مدارک",
                "محموله ذخیره شد، اما افزودن {} فایل کامل نشد؛ از فهرست محموله‌ها دوباره ضمیمه کنید.".format(
                    to_persian_digits(len(failed_attachments))), parent=self.top,
            )
        if self.on_saved:
            self.on_saved(item)
        self.close()
        if confirmed_item and callable(self.on_confirmed) and not self.confirmed_edit:
            self.on_confirmed(confirmed_item)
        if confirmed_item and ask_yes_no(
            "چاپ رسید محموله",
            "محموله با موفقیت تأیید شد.\nآیا می‌خواهید صفحه چاپ رسید باز شود؟",
            parent=self.parent,
        ):
            ConsignmentReceiptView(
                self.parent, confirmed_item, self.font_family, self.theme_name,
                base_currency_title=self.base_currency_title,
                base_currency_code=self.base_currency_code,
            )

    def close(self):
        if getattr(self, "_closing", False):
            return
        self._closing = True
        # Remove the scoped wheel route before destroying a large widget tree.
        cleanup = getattr(self, "_form_scroll_cleanup", None)
        if callable(cleanup):
            try:
                cleanup()
            except (tk.TclError, RuntimeError):
                pass
        try:
            if self.top.winfo_exists():
                self.top.grab_release()
        except tk.TclError:
            pass
        try:
            if self.top.winfo_exists():
                self.top.destroy()
        except tk.TclError:
            pass


class ConsignmentLineDialog(object):
    def __init__(self, parent, catalog_service, font_family, theme_name, on_add,
                 actor_user_id="", permissions=(), existing_record=None):
        self.catalog_service = catalog_service
        self.actor_user_id = str(actor_user_id or "")
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_add = on_add
        self.existing_record = dict(existing_record or {})
        self.is_edit = bool(existing_record)
        self.products = self.catalog_service.list_products(active_only=True)
        self.product_labels = ["{} — {}".format(item["name"], to_persian_digits(item.get("product_code") or item["product_number"])) for item in self.products]
        self.product_map = dict(zip(self.product_labels, self.products))
        self.units = []
        self.top = tk.Toplevel(parent)
        self.top.line_editor = self
        self.top.title("ویرایش ردیف محموله" if self.is_edit else "افزودن ردیف محموله")
        self.top.configure(bg=self.colors["background"])
        self.top.geometry("720x620")
        self.top.minsize(620, 520)
        self.top.transient(parent)
        self.top.grab_set()
        self._build()
        enable_rtl_keyboard_navigation(self.top)
        if self.is_edit:
            self._load_existing_record()
        fit_toplevel_to_screen(self.top, 720, 620, min_width=600, min_height=420)

    def _build(self):
        # Scrollable body keeps every input reachable on 600px/low-resolution
        # displays; the Save/Cancel bar stays fixed at the bottom.
        scroll_host = tk.Frame(self.top, bg=self.colors["background"])
        scroll_host.pack(side="top", fill="both", expand=True)
        self.form_canvas = tk.Canvas(scroll_host, bg=self.colors["background"],
                                     highlightthickness=0, borderwidth=0)
        form_scrollbar = ttk.Scrollbar(scroll_host, orient="vertical", command=self.form_canvas.yview)
        self.form_canvas.configure(yscrollcommand=form_scrollbar.set)
        form_scrollbar.pack(side="right", fill="y")
        self.form_canvas.pack(side="left", fill="both", expand=True)
        self.form_content = tk.Frame(self.form_canvas, bg=self.colors["background"])
        form_window = self.form_canvas.create_window((0, 0), window=self.form_content, anchor="nw")
        self.form_content.bind(
            "<Configure>", lambda _event: self.form_canvas.configure(
                scrollregion=self.form_canvas.bbox("all")), add="+",
        )
        self.form_canvas.bind(
            "<Configure>", lambda event: self.form_canvas.itemconfigure(
                form_window, width=max(1, event.width)), add="+",
        )
        bind_mousewheel_scrolling(self.form_canvas, scope_widget=scroll_host)

        panel = build_kodkhoda_section(self.form_content, "مشخصات قلم تحویلی", self.font_family,
                                       self.theme_name, padx=10, pady=6)
        body = panel.content
        body.grid_columnconfigure(0, weight=1, uniform="consignment_line")
        body.grid_columnconfigure(1, weight=1, uniform="consignment_line")

        product_host = tk.Frame(body, bg=self.colors["surface"])
        tk.Label(product_host, text="کالا", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 8, "bold"), anchor="e", justify="right").pack(anchor="e", fill="x")
        product_controls = tk.Frame(product_host, bg=self.colors["surface"])
        product_controls.pack(fill="x", pady=(2, 0))
        self.product_var = tk.StringVar(master=product_controls)
        self.product_combo = ttk.Combobox(product_controls, textvariable=self.product_var,
                                          values=self.product_labels, state="readonly",
                                          justify="right", font=(self.font_family, 9))
        self.product_combo.pack(side="right", fill="x", expand=True, ipady=2)
        self.product_combo.bind("<<ComboboxSelected>>", self._on_product_changed)
        build_kodkhoda_button(product_controls, "جست‌وجو", self._choose_product,
                              self.font_family, self.theme_name).pack(side="left", padx=(4, 0))
        self.product_add_button = None
        if "products.create" in self.permissions:
            self.product_add_button = build_kodkhoda_button(
                product_controls, "افزودن کالا", self._quick_add_product,
                self.font_family, self.theme_name, primary=True,
            )
            self.product_add_button.pack(side="left", padx=(4, 0))
        product_host.grid(row=0, column=1, sticky="ew", padx=4, pady=4)

        unit_host = tk.Frame(body, bg=self.colors["surface"])
        tk.Label(unit_host, text="واحد تحویل", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 8, "bold"), anchor="e", justify="right").pack(anchor="e", fill="x")
        self.unit_var = tk.StringVar(master=unit_host)
        self.unit_combo = ttk.Combobox(unit_host, textvariable=self.unit_var, state="readonly",
                                       justify="right", font=(self.font_family, 9))
        self.unit_combo.pack(fill="x", pady=(2, 0), ipady=2)
        self.unit_combo.bind("<<ComboboxSelected>>", self._update_base_summary, add="+")
        unit_host.grid(row=0, column=0, sticky="ew", padx=4, pady=4)

        self.mark_host = self._field(body, "علامت بار", 18)
        self.mark_host.grid(row=1, column=1, sticky="ew", padx=4, pady=3)
        self.grade_host = self._field(body, "درجه / کیفیت", 18)
        self.grade_host.grid(row=1, column=0, sticky="ew", padx=4, pady=3)
        self.qty_host = self._field(body, "تعداد / مقدار تحویلی", 18, numeric=True)
        self.qty_host.grid(row=2, column=1, sticky="ew", padx=4, pady=3)
        self.gross_host = self._field(
            body, "وزن ناخالص اظهار شده توسط صاحب بار (کیلوگرم)", 18, numeric=True,
        )
        self.gross_host.grid(row=2, column=0, sticky="ew", padx=4, pady=3)
        self.tare_host = self._field(body, "وزن خالی هر گونی / بسته (کیلوگرم)", 18, numeric=True)
        self.tare_host.grid(row=3, column=1, sticky="ew", padx=4, pady=3)
        self.net_summary_var = tk.StringVar(
            master=body,
            value="وزن خالص اظهار شده توسط صاحب بار — پس از ورود وزن ناخالص و ظرف محاسبه می‌شود.",
        )
        tk.Label(body, textvariable=self.net_summary_var, bg=self.colors["surface"],
                 fg=self.colors["muted"], font=(self.font_family, 8),
                 anchor="e", justify="right").grid(row=3, column=0, sticky="ew", padx=4, pady=3)
        commission_host = tk.Frame(body, bg=self.colors["surface"],
                                   highlightbackground=self.colors["grid"], highlightthickness=1)
        commission_host.grid(row=4, column=0, columnspan=2, sticky="ew", padx=4, pady=(5, 3))
        commission_host.grid_columnconfigure(0, weight=1)
        commission_host.grid_columnconfigure(1, weight=1)
        tk.Label(commission_host, text="قرارداد حق‌العمل این قلم بار", bg=self.colors["surface"],
                 fg=self.colors["text"], font=(self.font_family, 8, "bold"), anchor="e").grid(
            row=0, column=1, sticky="e", padx=6, pady=(4, 1))
        self.commission_mode_var = tk.StringVar(master=commission_host, value="بدون قرارداد")
        self.commission_mode_combo = ttk.Combobox(
            commission_host, textvariable=self.commission_mode_var, state="readonly", justify="right",
            values=("بدون قرارداد", "درصد از فروش خالص", "مبلغ ثابت به‌ازای واحد", "قیمت توافقی صاحب بار"),
            font=(self.font_family, 8), width=26,
        )
        self.commission_mode_combo.grid(row=1, column=1, sticky="ew", padx=6, pady=(1, 5))
        self.commission_mode_combo.bind("<<ComboboxSelected>>", self._commission_mode_changed, add="+")
        value_host = tk.Frame(commission_host, bg=self.colors["surface"])
        value_host.grid(row=0, column=0, rowspan=2, sticky="nsew", padx=6, pady=3)
        self.commission_value_host = value_host
        self.commission_value_label_var = tk.StringVar(master=value_host, value="نرخ / مبلغ قرارداد")
        self.commission_value_caption = build_rtl_field_caption(
            value_host, "", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
            textvariable=self.commission_value_label_var,
        )
        self.commission_value_caption.pack(fill="x", anchor="e")
        self.commission_value_var = tk.StringVar(master=value_host, value="")
        self.commission_value_entry = ttk.Entry(value_host, textvariable=self.commission_value_var,
                                                justify="right", font=(self.font_family, 9), width=18)
        self.commission_value_entry.pack(fill="x", pady=(2, 0))
        bind_persian_numeric_input(self.commission_value_entry)
        self.commission_unit_var = tk.StringVar(master=value_host, value="")
        self.commission_unit_map = {}
        self.commission_unit_caption = tk.Label(
            value_host, text="واحد محاسبه قرارداد", bg=self.colors["surface"],
            fg=self.colors["muted"], font=(self.font_family, 7), anchor="e",
        )
        self.commission_unit_caption.pack(fill="x", pady=(2, 0))
        self.commission_unit_combo = ttk.Combobox(value_host, textvariable=self.commission_unit_var,
                                                  state="readonly", justify="right", font=(self.font_family, 8))
        self.commission_unit_combo.pack(fill="x", pady=(1, 0))
        self._commission_mode_changed()

        self.base_summary_var = tk.StringVar(
            master=body, value="مقدار قابل ثبت در موجودی: با توجه به واحد و اطلاعات وزن، به‌صورت خودکار محاسبه می‌شود."
        )
        tk.Label(body, textvariable=self.base_summary_var, bg=self.colors["surface"],
                 fg=self.colors["text"], wraplength=650, justify="right", anchor="e",
                 font=(self.font_family, 8, "bold")).grid(
            row=5, column=0, columnspan=2, sticky="e", padx=4, pady=(2, 4)
        )
        tk.Label(
            body,
            text="وزن خالص اظهار شده توسط صاحب بار از کسر وزن خالی هر گونی یا بسته، ضرب‌در تعداد تحویلی، از وزن ناخالص اظهار شده توسط صاحب بار محاسبه می‌شود. وزن بسته‌بندی وارد موجودی نمی‌شود.",
                 bg=self.colors["surface"], fg=self.colors["muted"], wraplength=650,
                 justify="right", anchor="e", font=(self.font_family, 8)).grid(
            row=6, column=0, columnspan=2, sticky="e", padx=4, pady=4
        )
        buttons = tk.Frame(self.top, bg=self.colors["background"])
        buttons.pack(fill="x", padx=10, pady=8)
        build_kodkhoda_button(buttons, "ذخیره تغییرات ردیف" if self.is_edit else "افزودن ردیف",
                              self._submit, self.font_family,
                              self.theme_name, primary=True).pack(side="right", padx=3)
        build_kodkhoda_button(buttons, "انصراف", self.top.destroy, self.font_family,
                              self.theme_name).pack(side="left", padx=3)
        configure_rtl_combobox(self.product_combo, self.font_family, 9, self.theme_name, self.colors)
        configure_rtl_combobox(self.unit_combo, self.font_family, 9, self.theme_name, self.colors)
        for entry_host in (self.qty_host, self.gross_host, self.tare_host):
            entry_host.entry.bind("<KeyRelease>", self._update_base_summary, add="+")
        if self.product_labels:
            self.product_combo.set(self.product_labels[0])
            self._on_product_changed()

    def _commission_mode_changed(self, _event=None):
        mode = self.commission_mode_var.get() if hasattr(self, "commission_mode_var") else "بدون قرارداد"
        labels = {
            "بدون قرارداد": "نرخ / مبلغ قرارداد",
            "درصد از فروش خالص": "درصد حق‌العمل (٪)",
            "مبلغ ثابت به‌ازای واحد": "مبلغ ثابت برای هر واحد قرارداد",
            "قیمت توافقی صاحب بار": "قیمت تضمینی برای هر واحد قرارداد",
        }
        self.commission_value_label_var.set(labels.get(mode, "نرخ / مبلغ قرارداد"))
        has_contract = mode != "بدون قرارداد"
        uses_contract_unit = mode in ("مبلغ ثابت به‌ازای واحد", "قیمت توافقی صاحب بار")
        try:
            if has_contract:
                self.commission_value_host.grid()
                self.commission_mode_combo.grid_configure(columnspan=1)
            else:
                self.commission_value_host.grid_remove()
                self.commission_mode_combo.grid_configure(columnspan=2)
            self.commission_value_entry.configure(state="normal" if has_contract else "disabled")
            if uses_contract_unit:
                self.commission_unit_caption.pack(fill="x", pady=(2, 0))
                self.commission_unit_combo.pack(fill="x", pady=(1, 0))
                self.commission_unit_combo.configure(state="readonly")
            else:
                self.commission_unit_caption.pack_forget()
                self.commission_unit_combo.pack_forget()
                self.commission_unit_combo.configure(state="disabled")
        except (AttributeError, tk.TclError):
            pass
        if not has_contract:
            self.commission_value_var.set("")

    def _load_existing_record(self):
        """Populate every editable field from the selected in-memory draft row."""
        row = self.existing_record
        product = next((item for item in self.products
                        if str(item.get("id")) == str(row.get("product_id"))), None)
        if product is None:
            try:
                product = self.catalog_service.get_product(row.get("product_id"))
            except Exception:
                product = None
        if product is None:
            messagebox.showwarning(
                "ویرایش ردیف کالا", "اطلاعات کالای این ردیف در فهرست کالاها پیدا نشد.", parent=self.top,
            )
            self.top.destroy()
            return

        label = next((name for name, item in self.product_map.items()
                      if str(item.get("id")) == str(product.get("id"))), None)
        if label is None:
            label = "{} — {}".format(
                product.get("name", "کالا"),
                to_persian_digits(product.get("product_code") or product.get("product_number", "")),
            )
            self.product_map[label] = product
            self.product_combo.configure(values=list(self.product_map))
        self.product_combo.set(label)
        self._on_product_changed()

        unit_label = next((name for name, unit in self.unit_map.items()
                           if str(unit.get("id")) == str(row.get("delivery_unit_id"))), None)
        if unit_label is None:
            # Preserve a legacy unit snapshot when its current catalogue entry
            # is not offered as a normal purchase unit anymore.
            try:
                legacy_unit = self.catalog_service.get_unit(row.get("delivery_unit_id"))
            except Exception:
                legacy_unit = None
            if legacy_unit:
                unit_label = legacy_unit.get("name", "واحد تحویل")
                self.unit_map[unit_label] = {
                    "id": legacy_unit["id"], "name": unit_label,
                    "mode": "ثابت", "factor": "1", "base": False,
                }
                self.unit_combo.configure(values=list(self.unit_map))
        if unit_label:
            self.unit_combo.set(unit_label)

        self.mark_host.entry.insert(0, format_cargo_mark_display(row.get("cargo_mark", "")).lstrip("\u200f") if row.get("cargo_mark") else "")
        self.grade_host.entry.insert(0, str(row.get("grade", "")))
        self.qty_host.entry.insert(0, to_persian_digits(str(row.get("delivered_quantity", ""))))
        self.gross_host.entry.insert(0, to_persian_digits(str(row.get("gross_weight_kg", "") or "")))
        self.tare_host.entry.insert(0, to_persian_digits(str(row.get("container_weight_kg", "") or "")))
        self.commission_mode_var.set(row.get("commission_mode") or "بدون قرارداد")
        self.commission_value_var.set(to_persian_digits(str(row.get("commission_value") or "")))
        saved_commission_unit = str(row.get("commission_unit_id") or "")
        selected_contract_unit = next((label for label, unit in self.commission_unit_map.items()
                                       if str(unit.get("id")) == saved_commission_unit), None)
        if selected_contract_unit:
            self.commission_unit_var.set(selected_contract_unit)
        self._commission_mode_changed()
        self._original_base_quantity = row.get("actual_base_quantity", "")
        self._original_delivery_unit_id = str(row.get("delivery_unit_id") or "")
        self._original_delivered_quantity = str(row.get("delivered_quantity") or "")
        self._update_base_summary()

    def _field(self, parent, label, width, numeric=False):
        host = tk.Frame(parent, bg=self.colors["surface"])
        build_rtl_field_caption(
            host, label, self.font_family, 8, self.colors["surface"],
            self.colors["text"], bold=True,
        ).pack(anchor="e", fill="x")
        entry = ttk.Entry(host, width=width, justify="right", font=(self.font_family, 9))
        entry.pack(fill="x", pady=(2, 0))
        if numeric:
            bind_persian_numeric_input(entry)
        else:
            bind_persian_input(entry, convert_digits=True)
        host.entry = entry
        return host

    def _quick_add_product(self):
        if "products.create" not in self.permissions:
            return
        open_product_quick_add(
            self.top, self.catalog_service, self.actor_user_id,
            self._on_product_chosen, self.font_family, self.theme_name,
        )

    def _choose_product(self):
        open_product_picker(
            self.top, self.catalog_service, self._on_product_chosen,
            font_family=self.font_family, theme_name=self.theme_name,
            actor_user_id=self.actor_user_id, permissions=self.permissions,
        )

    def _on_product_chosen(self, product):
        label = next((name for name, row in self.product_map.items() if row["id"] == product["id"]), None)
        if label is None:
            label = "{} — {}".format(product["name"], to_persian_digits(product.get("product_code") or product["product_number"]))
            self.product_map[label] = product
            values = list(self.product_combo.cget("values")) + [label]
            self.product_combo.configure(values=values)
        self.product_combo.set(label)
        self._on_product_changed()

    def _on_product_changed(self, _event=None):
        product = self.product_map.get(self.product_var.get())
        if not product:
            return
        full = self.catalog_service.get_product(product["id"])
        base = self.catalog_service.get_unit(full["base_unit_id"])
        self.current_product = full
        self.base_unit = base
        self.commission_unit_map = {}
        base_label = "{} (واحد پایه)".format(base.get("name", "واحد پایه"))
        self.commission_unit_map[base_label] = {"id": base["id"], "factor": "1", "name": base.get("name", "")}
        for commission_option in full.get("units", ()):
            if not commission_option.get("is_active") or not (commission_option.get("is_purchase_unit") or commission_option.get("is_sales_unit")):
                continue
            if commission_option.get("conversion_mode") != "ثابت" or not commission_option.get("factor_to_base"):
                continue
            option_id = str(commission_option.get("unit_id") or "")
            if not option_id or option_id == str(base["id"]):
                continue
            option_name = str(commission_option.get("unit_name") or commission_option.get("unit_symbol") or "واحد")
            self.commission_unit_map[option_name] = {"id": option_id, "factor": str(commission_option["factor_to_base"]), "name": option_name}
        self.commission_unit_combo.configure(values=list(self.commission_unit_map))
        self.commission_unit_var.set(base_label)
        self.units = [{"id": base["id"], "name": base["name"], "mode": "ثابت", "factor": "1", "base": True}]
        for option in full.get("units", ()):
            if option.get("is_active") and option.get("is_purchase_unit"):
                mode = option["conversion_mode"]
                # A variable conversion can be inferred from net weight only
                # when the inventory base is a recognized mass unit. Other
                # variable units cannot be calculated after removing the
                # confusing manual base-quantity field.
                known_mass_base = (
                    base.get("dimension") == "وزن"
                    and (base.get("name") in ("گرم", "کیلوگرم", "تن")
                         or base.get("symbol") in ("گرم", "g", "کیلو", "kg", "تن", "t"))
                )
                if mode == "ثابت" or (mode == "متغیر" and known_mass_base):
                    self.units.append({"id": option["unit_id"], "name": option["unit_name"],
                                       "mode": mode, "factor": option.get("factor_to_base"), "base": False})
        self.unit_map = {"{}{}".format(row["name"], " (واحد پایه)" if row["base"] else ""): row for row in self.units}
        labels = list(self.unit_map.keys())
        self.unit_combo.configure(values=labels)
        self.unit_combo.set(labels[0] if labels else "")
        self._update_base_summary()

    def _update_base_summary(self, _event=None):
        product = getattr(self, "current_product", None)
        unit = getattr(self, "unit_map", {}).get(self.unit_var.get()) if hasattr(self, "unit_var") else None
        if not product or not unit:
            return
        try:
            delivered_text = to_standard_digits(self.qty_host.entry.get()).replace("٫", ".").strip()
            delivered = Decimal(delivered_text) if delivered_text else None
            gross_text = to_standard_digits(self.gross_host.entry.get()).replace("٫", ".").strip()
            tare_text = to_standard_digits(self.tare_host.entry.get()).replace("٫", ".").strip()
            net = None
            if gross_text and tare_text and delivered is not None:
                net = Decimal(gross_text) - (Decimal(tare_text) * delivered)
                self.net_summary_var.set(
                    "وزن خالص اظهار شده توسط صاحب بار — {} کیلوگرم".format(
                        to_persian_digits(format(net.normalize(), "f")))
                )
            elif gross_text and tare_text:
                self.net_summary_var.set(
                    "وزن خالص اظهار شده توسط صاحب بار — تعداد تحویلی را برای محاسبه وزن ظرف‌ها وارد کنید."
                )
            else:
                self.net_summary_var.set(
                    "وزن خالص اظهار شده توسط صاحب بار — پس از ورود وزن ناخالص و وزن هر ظرف محاسبه می‌شود."
                )

            base_name = self.base_unit["name"]
            if (self.base_unit.get("dimension") == "وزن" and net is not None and net > 0
                    and (self.base_unit.get("name") in ("گرم", "کیلوگرم", "تن")
                         or self.base_unit.get("symbol") in ("گرم", "g", "کیلو", "kg", "تن", "t"))):
                name, symbol = self.base_unit.get("name"), self.base_unit.get("symbol")
                if name == "گرم" or symbol in ("گرم", "g"):
                    amount = net * Decimal("1000")
                elif name == "کیلوگرم" or symbol in ("کیلو", "kg"):
                    amount = net
                elif name == "تن" or symbol in ("تن", "t"):
                    amount = net / Decimal("1000")
            elif unit.get("id") == self.base_unit["id"]:
                amount = delivered
            elif unit.get("mode") == "ثابت" and delivered is not None and unit.get("factor"):
                amount = delivered * Decimal(str(unit["factor"]))
            else:
                amount = None

            if amount is not None and amount > 0:
                self.base_summary_var.set("مقدار قابل ثبت در موجودی: {}".format(
                    rtl_quantity_text(format(amount.normalize(), "f"), base_name),
                ))
            elif unit.get("mode") == "متغیر":
                self.base_summary_var.set(
                    "مقدار قابل ثبت در موجودی: با وزن خالص محاسبه می‌شود؛ وزن ناخالص و وزن هر ظرف را وارد کنید."
                )
            else:
                self.base_summary_var.set(
                    "مقدار قابل ثبت در موجودی: پس از تکمیل مقدار تحویلی محاسبه می‌شود."
                )
        except (InvalidOperation, ValueError, TypeError):
            self.net_summary_var.set("وزن خالص اظهار شده توسط صاحب بار — مقادیر وزن را بررسی کنید.")
            self.base_summary_var.set("مقدار قابل ثبت در موجودی: برای محاسبه خودکار، مقادیر را بررسی کنید.")

    def _submit(self):
        product = self.product_map.get(self.product_var.get())
        unit = self.unit_map.get(self.unit_var.get())
        if not product or not unit:
            messagebox.showwarning("ردیف محموله", "کالا و واحد تحویل را انتخاب کنید.", parent=self.top)
            return
        record = {
            "product_id": product["id"], "cargo_mark": self.mark_host.entry.get(),
            "grade": self.grade_host.entry.get(), "delivery_unit_id": unit["id"],
            "delivered_quantity": to_persian_digits(self.qty_host.entry.get()),
            "gross_weight_kg": to_persian_digits(self.gross_host.entry.get()),
            "container_weight_kg": to_persian_digits(self.tare_host.entry.get()),
            "commission_mode": self.commission_mode_var.get(),
            "commission_value": to_persian_digits(self.commission_value_var.get()),
            "commission_unit_id": (self.commission_unit_map.get(self.commission_unit_var.get()) or {}).get("id", (self.base_unit or {}).get("id", "")),
            "notes": self.existing_record.get("notes", ""),
            "_product_name": product["name"],
            "_product_code": product.get("product_code", ""),
            "_unit_name": unit["name"], "_base_name": product["base_unit_name"],
            "_gross": self.gross_host.entry.get(),
            "_net": "",
        }
        if record["commission_mode"] != "بدون قرارداد" and not str(record["commission_value"] or "").strip():
            messagebox.showwarning("قرارداد حق‌العمل", "نرخ یا مبلغ قرارداد حق‌العمل را وارد کنید.", parent=self.top)
            self.commission_value_entry.focus_set()
            return
        unit_id = str(unit.get("id") or "")
        delivered_value = str(to_standard_digits(record["delivered_quantity"]).replace("٫", ".").strip())
        if self.is_edit:
            if (unit_id == getattr(self, "_original_delivery_unit_id", "")
                    and delivered_value == getattr(self, "_original_delivered_quantity", "")):
                record["actual_base_quantity"] = getattr(self, "_original_base_quantity", "")
            else:
                record["actual_base_quantity"] = ""
        # Show the calculated net weight in the editor list without duplicating logic.
        try:
            gross = Decimal(to_standard_digits(record["gross_weight_kg"]).replace("٫", "."))
            tare = Decimal(to_standard_digits(record["container_weight_kg"]).replace("٫", "."))
            delivered = Decimal(to_standard_digits(record["delivered_quantity"]).replace("٫", "."))
            record["_net"] = format((gross - (tare * delivered)).normalize(), "f")
        except Exception:
            pass
        self.on_add(record)
        self.top.grab_release()
        self.top.destroy()


class ConsignmentReceiptView(object):
    """Complete themed receipt review with print / PDF handoff."""

    def __init__(self, parent, item, font_family, theme_name,
                 base_currency_title="", base_currency_code=""):
        self.item = item
        self.font_family = font_family
        self.theme_name = theme_name
        self.base_currency_code = str(base_currency_code or "")
        self.base_currency_title = base_currency_title or CURRENCY_TITLES.get(self.base_currency_code, "")
        self.main_root = parent.winfo_toplevel()
        self.attachments_service = getattr(self.main_root, "_rasme_attachment_service", None)
        self.user_display_name_resolver = getattr(self.main_root, "_rasme_user_display_name_resolver", None)
        self.colors = theme_colors(theme_name)
        self.top = tk.Toplevel(parent)
        self.top.title("رسید محموله {}".format(str(item.get("document_no", ""))))
        self.top.geometry("1120x720")
        self.top.minsize(860, 560)
        self.top.configure(bg=self.colors["background"])
        self.top.transient(parent)
        self._build()
        enable_rtl_keyboard_navigation(self.top)
        fit_toplevel_to_screen(self.top, 1120, 720, min_width=820, min_height=500)

    @staticmethod
    def _display(value):
        return to_persian_digits(value if value not in (None, "") else "—")

    def _money_display(self, value):
        try:
            amount = format_decimal_persian(Decimal(str(value or 0)))
        except Exception:
            amount = self._display(value)
        return rtl_money_text(amount, self.base_currency_title)

    @staticmethod
    def _time_display(value):
        if not value:
            return ""
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone()
            return to_persian_digits(parsed.strftime("%H:%M:%S"))
        except ValueError:
            return to_persian_digits(str(value).replace("T", " ")[:19])

    def _info_field(self, parent, label, value, accent=False):
        cell = tk.Frame(parent, bg=self.colors["surface"],
                        highlightbackground=self.colors["grid"], highlightthickness=1)
        tk.Label(cell, text=label, bg=self.colors["surface"], fg=self.colors["muted"],
                 font=(self.font_family, 8), anchor="e").pack(fill="x", padx=6, pady=(3, 0))
        tk.Label(cell, text=self._display(value), bg=self.colors["surface"],
                 fg=self.colors["accent"] if accent else self.colors["text"],
                 font=(self.font_family, 9, "bold"), anchor="e", justify="right",
                 wraplength=300).pack(fill="x", padx=6, pady=(1, 4))
        return cell

    def _build(self):
        scroll_area = tk.Frame(self.top, bg=self.colors["background"])
        scroll_area.pack(side="top", fill="both", expand=True)
        canvas = tk.Canvas(scroll_area, bg=self.colors["background"], highlightthickness=0, bd=0)
        scrollbar = ttk.Scrollbar(scroll_area, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        content = tk.Frame(canvas, bg=self.colors["background"])
        window_id = canvas.create_window((0, 0), window=content, anchor="nw")
        content.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")), add="+")
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window_id, width=event.width), add="+")

        build_kodkhoda_header(content, "رسید تحویل محموله امانی",
                              self.font_family, self.theme_name, height=66)

        # Put all receipt metadata in one balanced grid. This removes the
        # detached number card that made the top of the draft/report too busy.
        key_info = tk.Frame(content, bg=self.colors["background"])
        key_info.pack(fill="x", padx=7, pady=(2, 3))
        other_info = tk.Frame(key_info, bg=self.colors["background"])
        other_info.pack(fill="both", expand=True)
        self._info_field(other_info, "شماره محموله", self.item.get("document_no", ""), accent=True).pack(
            side="right", fill="both", expand=True, padx=2)
        self._info_field(other_info, "تاریخ محموله", self.item.get("jalali_date", "")).pack(
            side="right", fill="both", expand=True, padx=2)
        created = self._time_display(self.item.get("created_at"))
        if created:
            self._info_field(other_info, "ساعت ثبت", created).pack(
                side="right", fill="both", expand=True, padx=2)
        status_field = self._info_field(other_info, "وضعیت رسید", self.item.get("status", ""), accent=True)
        status_field.pack(side="right", fill="both", expand=True, padx=2)
        if self.item.get("confirmed_at"):
            confirmed = self._time_display(self.item.get("confirmed_at"))
            self._info_field(other_info, "ساعت تأیید", confirmed).pack(
                side="right", fill="both", expand=True, padx=2)
        if self.item.get("cancelled_at"):
            cancelled = self._time_display(self.item.get("cancelled_at"))
            self._info_field(other_info, "ساعت لغو", cancelled, accent=True).pack(
                side="right", fill="both", expand=True, padx=2)

        info_section = build_kodkhoda_section(
            content, "مشخصات صاحب بار و محل تحویل", self.font_family, self.theme_name, padx=7, pady=2,
        )
        info_grid = info_section.content
        for col in range(3):
            info_grid.grid_columnconfigure(col, weight=1, uniform="receipt_info")
        details = [
            ("صاحب بار", self.item.get("owner_name_snapshot", "")),
            ("شناسه صاحب بار", self.item.get("owner_identity_snapshot", "")),
            ("انبار مقصد", self.item.get("warehouse_name_snapshot", "")),
        ]
        for index, (label, value) in enumerate(details):
            self._info_field(info_grid, label, value).grid(
                row=0, column=2-index, sticky="ew", padx=3, pady=2)

        line_section = build_kodkhoda_section(
            content, "جزئیات کامل اقلام تحویل‌شده", self.font_family, self.theme_name, padx=7, pady=2,
        )
        line_host = tk.Frame(line_section.content, bg=self.colors["surface"])
        line_host.pack(fill="both", expand=True)
        line_columns = ("base", "net", "tare", "gross", "unit", "qty", "grade", "mark", "product", "code", "number", "commission")
        self.line_tree = ttk.Treeview(line_host, columns=line_columns, show="headings", height=7)
        line_titles = {
            "commission": "قرارداد حق‌العمل", "base": "مقدار قابل ثبت در موجودی",
            "net": "وزن خالص اظهار شده توسط صاحب بار (کیلوگرم)",
            "tare": "وزن هر ظرف (کیلوگرم)",
            "gross": "وزن ناخالص اظهار شده توسط صاحب بار (کیلوگرم)", "unit": "واحد تحویل",
            "qty": "مقدار تحویلی", "grade": "درجه / کیفیت", "mark": "علامت بار",
            "product": "نام کالا", "code": "کد کالا", "number": "ردیف",
        }
        self.line_columns = tuple(line_columns)
        self.line_titles = dict(line_titles)
        line_widths = {"commission": 165, "base": 148, "net": 96, "tare": 78, "gross": 104,
                       "unit": 80, "qty": 78, "grade": 76, "mark": 92,
                       "product": 158, "code": 112, "number": 48}
        line_style, _ = configure_kodkhoda_treeview(
            self.top, self.font_family, self.theme_name, style_prefix="ConsignmentReceiptLines",
        )
        self.line_tree.configure(style=line_style)
        configure_kodkhoda_tree_rows(self.line_tree, self.theme_name)
        numeric_columns = {"base", "net", "tare", "gross", "qty"}
        line_display_titles = dict(line_titles)
        line_display_titles["net"] = "خالص اظهار صاحب بار"
        line_display_titles["gross"] = "ناخالص اظهار صاحب بار"
        for col in line_columns:
            self.line_tree.heading(col, text=line_display_titles[col], anchor="e")
            self.line_tree.column(
                col, width=line_widths[col], minwidth=42,
                anchor=("e" if col in numeric_columns else "center"),
                stretch=(col in ("base", "product")),
            )
        line_ybar = ttk.Scrollbar(line_host, orient="vertical", command=self.line_tree.yview)
        self.line_tree.configure(yscrollcommand=line_ybar.set)
        self.line_tree.grid(row=0, column=0, sticky="nsew")
        line_ybar.grid(row=0, column=1, sticky="ns")
        line_host.grid_rowconfigure(0, weight=1)
        line_host.grid_columnconfigure(0, weight=1)

        net_values = []
        for line_index, line in enumerate(self.item.get("lines", [])):
            net = line.get("net_weight_kg")
            if net not in (None, ""):
                try:
                    net_values.append(Decimal(to_standard_digits(str(net)).replace("٫", ".")))
                except Exception:
                    pass
            base_value = rtl_quantity_text(
                self._display(line.get("base_quantity")),
                line.get("base_unit_name_snapshot", ""),
            ).strip()
            mode = line.get("commission_mode") or "بدون قرارداد"
            rate = line.get("commission_value") or ""
            contract_display = mode if mode == "بدون قرارداد" else "{} — {}".format(mode, self._display(rate))
            values = (
                base_value, self._display(net),
                self._display(line.get("container_weight_kg")), self._display(line.get("gross_weight_kg")),
                line.get("delivery_unit_name_snapshot", ""), self._display(line.get("delivered_quantity")),
                line.get("grade", ""), format_cargo_mark_display(line.get("cargo_mark", "")),
                line.get("product_name_snapshot", ""), self._display(line.get("product_code_snapshot", "")),
                self._display(line.get("line_no", "")), contract_display,
            )
            # Pass the zebra tag explicitly.  Without it, insert_kodkhoda_row()
            # calls Treeview.get_children() for every row to discover the next
            # stripe.  Opening a receipt with many detail rows then becomes
            # quadratic (N full child-list reads for N inserted rows).
            zebra_tag = "kodkhoda_even" if line_index % 2 == 0 else "kodkhoda_odd"
            insert_kodkhoda_row(self.line_tree, "", "end", values=values, tags=(zebra_tag,))
        bind_mousewheel_scrolling(self.line_tree, scope_widget=line_host)

        net_total = sum(net_values, Decimal("0")) if net_values else None
        summary_strip = tk.Frame(line_section.content, bg=self.colors["accent_soft"],
                                 highlightbackground=self.colors["border"], highlightthickness=1)
        summary_strip.pack(fill="x", pady=(4, 1))
        summary_text = "تعداد ردیف کالا {}".format(to_persian_digits(len(self.item.get("lines", []))))
        if net_total is not None:
            summary_text += "     |     جمع وزن خالص: {}".format(
                rtl_quantity_text(format(net_total.normalize(), "f"), "کیلوگرم"))
        tk.Label(summary_strip, text=summary_text, bg=self.colors["accent_soft"],
                 fg=self.colors["navy"], font=(self.font_family, 8, "bold"),
                 anchor="e").pack(fill="x", padx=8, pady=4)

        cost_section = build_kodkhoda_section(
            content, "جزئیات هزینه حمل و نحوه تقسیم", self.font_family, self.theme_name, padx=7, pady=2,
        )
        cost_host = tk.Frame(cost_section.content, bg=self.colors["surface"])
        cost_host.pack(fill="x")
        cost_columns = ("notes", "split", "bearer", "payer", "total", "basis", "calc", "route")
        cost_tree = ttk.Treeview(cost_host, columns=cost_columns, show="headings", height=2)
        cost_titles = {
            "notes": "توضیحات", "split": "تقسیم سهم", "bearer": "هزینه نهایی با",
            "payer": "پرداخت‌کننده", "total": "مبلغ نهایی", "basis": "مبلغ مبنا",
            "calc": "روش محاسبه", "route": "مسیر حمل",
        }
        cost_style, _ = configure_kodkhoda_treeview(
            self.top, self.font_family, self.theme_name, style_prefix="ConsignmentReceiptCosts",
        )
        cost_tree.configure(style=cost_style)
        configure_kodkhoda_tree_rows(cost_tree, self.theme_name)
        cost_widths = {"notes": 95, "split": 125, "bearer": 92, "payer": 92,
                       "total": 105, "basis": 105, "calc": 130, "route": 185}
        for col in cost_columns:
            cost_tree.heading(col, text=cost_titles[col], anchor="e")
            cost_tree.column(col, width=cost_widths[col], minwidth=70, anchor="e", stretch=(col == "route"))
        cost_tree.pack(fill="x")
        costs_total = 0
        route_order = {code: index for index, code in enumerate(("to_depot", "depot_to_warehouse"))}
        sorted_costs = sorted(self.item.get("transport_costs", []),
                              key=lambda cost: route_order.get(cost.get("leg_code"), 99))
        for cost in sorted_costs:
            total = int(cost.get("total_amount") or 0)
            costs_total += total
            if cost.get("calculation_mode") == "درصد":
                calc = "{}٪ از مبنای {}".format(
                    self._display(cost.get("input_value")),
                    self._money_display(cost.get("calculation_basis")))
                basis = self._money_display(cost.get("calculation_basis"))
            else:
                calc = "مبلغ ثابت: {}".format(
                    self._money_display(cost.get("input_value")))
                basis = "—"
            if cost.get("bearer_mode") == "مشترک":
                if cost.get("allocation_mode") == "مبلغ ثابت":
                    split = "صاحب بار {} | فروشگاه: {}".format(
                        self._money_display(cost.get("owner_share_amount")),
                        self._money_display(cost.get("shop_share_amount")))
                else:
                    split = "صاحب بار {}٪ | فروشگاه: {}٪".format(
                        self._display(cost.get("owner_share_percent")), self._display(cost.get("shop_share_percent")))
            else:
                split = "تماماً بر عهده {}".format(cost.get("bearer_mode", "—"))
            insert_kodkhoda_row(cost_tree, "", "end", values=(
                cost.get("notes", ""), split, cost.get("bearer_mode", "—"),
                cost.get("actual_payer_type", "—"), self._money_display(total), basis, calc,
                TRANSPORT_LABELS.get(cost.get("leg_code"), cost.get("leg_code", "")),
            ))
        cost_summary = tk.Label(
            cost_section.content,
            text="جمع هزینه حمل دو مسیر: {}".format(self._money_display(costs_total)),
            bg=self.colors["accent_soft"], fg=self.colors["navy"],
            font=(self.font_family, 8, "bold"), anchor="e",
        )
        cost_summary.pack(fill="x", pady=(4, 1), ipady=3, padx=1)

        if self.item.get("notes"):
            notes_section = build_kodkhoda_section(
                content, "توضیحات محموله", self.font_family, self.theme_name, padx=7, pady=2,
            )
            tk.Label(notes_section.content, text=self.item.get("notes", ""),
                     bg=self.colors["surface"], fg=self.colors["text"],
                     font=(self.font_family, 8), anchor="e", justify="right",
                     wraplength=1000).pack(fill="x", padx=4, pady=3)
        if self.item.get("cancellation_reason"):
            cancel_section = build_kodkhoda_section(
                content, "علت لغو سند", self.font_family, self.theme_name, padx=7, pady=2,
            )
            tk.Label(cancel_section.content, text=self.item.get("cancellation_reason", ""),
                     bg=self.colors["surface"], fg=self.colors["danger"],
                     font=(self.font_family, 8, "bold"), anchor="e", justify="right",
                     wraplength=1000).pack(fill="x", padx=4, pady=3)

        actions = tk.Frame(self.top, bg=self.colors["background"], height=42)
        actions.pack(side="bottom", fill="x", padx=8, pady=(2, 6))
        actions.pack_propagate(False)
        self.print_status_var = tk.StringVar(master=actions, value="")
        tk.Label(actions, textvariable=self.print_status_var, bg=self.colors["background"],
                 fg=self.colors["muted"], font=(self.font_family, 7), anchor="e").pack(
            side="right", fill="x", expand=True, padx=6)
        build_kodkhoda_button(
            actions, "چاپ / ذخیره PDF", self.print_or_save_pdf, self.font_family,
            self.theme_name, primary=True,
        ).pack(side="right", padx=3, pady=3)
        build_kodkhoda_button(
            actions, "Excel", self.export_excel, self.font_family, self.theme_name,
        ).pack(side="right", padx=3, pady=3)
        build_kodkhoda_button(
            actions, "چاپ لیبل بارنامه", self.print_cargo_labels, self.font_family, self.theme_name,
        ).pack(side="right", padx=3, pady=3)
        build_kodkhoda_button(
            actions, "بستن", self.top.destroy, self.font_family, self.theme_name,
        ).pack(side="left", padx=3, pady=3)
        self._receipt_mousewheel_cleanup = bind_mousewheel_scrolling(
            canvas, scope_widget=scroll_area,
        )

    def export_excel(self):
        actor_name, registered_at = record_audit_display(self.item, self.user_display_name_resolver)
        headers = tuple(self.line_titles[key] for key in self.line_columns) + ("ثبت‌کننده", "تاریخ و ساعت ثبت")
        rows = [tuple(rtl_logical_text(cell) for cell in self.line_tree.item(iid,"values")) + (actor_name, registered_at)
                for iid in self.line_tree.get_children("")]
        path = filedialog.asksaveasfilename(
            parent=self.top, title="ذخیره جزئیات رسید محموله در قالب فایل اکسل",
            defaultextension=".xlsx", filetypes=(("فایل اکسل","*.xlsx"),),
            initialfile="رسید_محموله_{}.xlsx".format(to_persian_digits(self.item.get("document_no",""))),
        )
        if not path:
            return
        owner = self.item.get("owner_name_snapshot", "")
        transport_cost_total = sum(int(cost.get("total_amount") or 0)
                                   for cost in (self.item.get("transport_costs") or ()))
        footer = "رسم کاسبی | شماره محموله: {} | تاریخ: {} | صاحب بار: {} | وضعیت: {} | جمع هزینه حمل: {}".format(
            to_persian_digits(self.item.get("document_no","")),
            to_persian_digits(self.item.get("jalali_date","")), owner,
            self.item.get("status",""),
            to_persian_digits(transport_cost_total) if transport_cost_total else "—",
        )
        try:
            write_xlsx(path,"رسید محموله",headers,rows,self.colors,footer_text=footer)
            with zipfile.ZipFile(path,"r") as workbook:
                bad=workbook.testzip()
                if bad:raise ValueError("ساختار فایل اکسل ناقص است: {}".format(bad))
            messagebox.showinfo("خروجی اکسل رسید محموله","فایل جزئیات رسید ذخیره شد.\n{}".format(path),parent=self.top)
        except Exception as exc:
            messagebox.showerror("خروجی اکسل رسید محموله",str(exc),parent=self.top)

    def print_cargo_labels(self):
        open_cargo_label_dialog(self.top, self.item, self.font_family, self.theme_name)

    def print_or_save_pdf(self):
        try:
            path, opened = open_receipt_print_dialog(
                self.item, self.theme_name, base_currency=self.base_currency_code,
                attachment_service=self.attachments_service,
                user_display_name_resolver=self.user_display_name_resolver,
                # Root owns the current digital-approval lookup and resolver.
                parent=self.main_root,
            )
        except Exception as exc:
            messagebox.showerror("چاپ رسید", "ساخت صفحه چاپ با خطا روبه‌رو شد: {}".format(exc), parent=self.top)
            return
        if opened:
            self.print_status_var.set("پنجره چاپ در مرورگر باز شد؛ برای دریافت فایل، گزینه «ذخیره به‌صورت PDF» را انتخاب کنید.")
        else:
            messagebox.showwarning(
                "باز کردن صفحه چاپ",
                "صفحه آماده چاپ ساخته شد، اما مرورگر به‌صورت خودکار باز نشد.\nمسیر فایل: {}".format(path),
                parent=self.top,
            )

