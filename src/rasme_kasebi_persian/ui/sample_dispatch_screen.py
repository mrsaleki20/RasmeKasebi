"""فرم ارسال نمونه کالا و دفتر پیگیری غیرمالی آن."""
import os
import tempfile
import tkinter as tk
from tkinter import ttk, messagebox
from datetime import date
from decimal import Decimal, InvalidOperation

from rasme_kasebi_persian.core.jalali import (
    gregorian_to_jalali, jalali_to_gregorian, format_local_jalali_datetime,
    to_persian_digits,
)
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, configure_kodkhoda_treeview, configure_kodkhoda_tree_rows,
    build_kodkhoda_button, build_kodkhoda_header, configure_rtl_combobox,
)
from rasme_kasebi_persian.ui.date_field import build_jalali_date_input
from rasme_kasebi_persian.ui.searchable_record_picker import open_party_picker, open_product_quick_add
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen
from rasme_kasebi_persian.ui.responsive_treeview import make_treeview_responsive
from rasme_kasebi_persian.ui.persian_input import bind_persian_numeric_input
from rasme_kasebi_persian.ui.local_printing import open_local_html_file
from rasme_kasebi_persian.ui.keyboard_navigation import enable_rtl_keyboard_navigation
from rasme_kasebi_persian.ui.sales_printing import _base_html as build_shared_print_html
from rasme_shared_core.persian_text import (normalize_persian_display, to_standard_digits,
                                                      bind_persian_input, to_standard_decimal_text)
from rasme_shared_core.sales import format_public_cargo_mark_display
from rasme_shared_core.sample_dispatch import (
    SampleDispatchError, calculate_sample_base_quantity, list_sample_measure_options,
)


def _qty_text(value):
    try:
        number = Decimal(str(value))
        if number == number.to_integral_value():
            raw = "{:,.0f}".format(number)
        else:
            left, dot, right = format(number.normalize(), "f").partition(".")
            raw = "{:,.0f}".format(Decimal(left)) + (dot + right if dot else "")
        return to_persian_digits(raw.replace(",", "٬").replace(".", "٫"))
    except Exception:
        return to_persian_digits(str(value or "—"))


def _date_today_jalali():
    year, month, day = gregorian_to_jalali(date.today())
    return to_persian_digits("{:04d}/{:02d}/{:02d}".format(year, month, day))


def _product_picker_label(item):
    """Use the real product code when present; otherwise show the internal number.

    A missing optional product_code must never make a catalogue product
    unselectable or collide with another product in the picker.
    """
    item = dict(item or {})
    name = str(item.get("name") or "کالای بدون نام").strip()
    code = str(item.get("product_code") or "").strip()
    if code:
        return "{} | کد {}".format(name, to_persian_digits(code))
    number = item.get("product_number")
    if number not in (None, ""):
        return "{} | شماره داخلی {}".format(name, to_persian_digits(number))
    # Product number is mandatory in the normal schema, but a name-only
    # fallback keeps legacy/catalogue rows visible during recovery.
    return name


def _sample_source_label(row, product=None, include_warehouse=False):
    """Public source label: traceable, but never exposes owner or on-hand quantity."""
    row = dict(row or {})
    source_type = str(row.get("source_type") or "امانی")
    if source_type == "خرید":
        source_title = "موجودی خریداری‌شده فروشگاه"
        origin = row.get("source_document_no") or "سند خرید"
        mark = row.get("cargo_mark") or "بدون علامت بار"
    elif source_type in ("امانی", "محموله"):
        source_title = "موجودی امانی"
        origin = row.get("consignment_no") or row.get("source_document_no") or "محموله"
        mark = row.get("cargo_mark") or "بدون علامت بار"
    else:
        source_title = "منبع موجودی"
        origin = row.get("source_document_no") or row.get("consignment_no") or "سند ورود"
        mark = row.get("cargo_mark") or "بدون علامت بار"
    parts = [source_title, origin, mark]
    if include_warehouse:
        warehouse_name = row.get("warehouse_name") or row.get("balance_warehouse_name")
        if warehouse_name:
            parts.append("انبار {}".format(warehouse_name))
    # Owner/supplier identities and current stock quantities are intentionally
    # excluded from every public selector; balances are used only for validation.
    return " | ".join(str(value) for value in parts if value)


def build_sample_dispatch_html(record, theme_name="ذغالی و طلایی"):
    """Build sample-dispatch print output with the same branded layout as invoices.

    This is a non-financial document, but it deliberately uses the shared
    invoice/consignment print shell for typography, header, metadata cards,
    table rules, page size, print toolbar and footer consistency.
    """
    record = dict(record or {})
    headers = ("کالا", "وزن نمونه", "انبار مبدأ", "منبع / محموله", "علامت بار")
    rows = []
    for line in record.get("lines", ()):
        line = dict(line or {})
        quantity = _qty_text(line.get("entered_quantity") or line.get("base_quantity"))
        unit = line.get("entered_unit_name_snapshot") or line.get("base_unit_name_snapshot") or ""
        rows.append((
            line.get("product_name_snapshot") or "",
            "{} {}".format(quantity, unit).strip(),
            line.get("warehouse_name_snapshot") or record.get("warehouse_name_snapshot") or "—",
            to_persian_digits(line.get("consignment_no_snapshot") or line.get("source_document_no_snapshot") or "—"),
            format_public_cargo_mark_display(line.get("cargo_mark_snapshot") or ""),
        ))

    created = format_local_jalali_datetime(record.get("created_at"), include_seconds=True)
    summary_fields = (
        ("شماره سند", to_persian_digits(record.get("document_no") or "—"), "document-number"),
        ("تاریخ سند", to_persian_digits(record.get("jalali_date") or "—")),
        ("مشتری دریافت‌کننده", record.get("customer_name_snapshot") or "—"),
        ("انبار", record.get("warehouse_name_snapshot") or "—"),
        ("تاریخ و ساعت ثبت", to_persian_digits(created or "—")),
        ("کاربر ثبت‌کننده", record.get("created_by_name_snapshot") or "—"),
        ("ماهیت سند", "غیرمالی؛ بدون مبلغ و مالیات", "status-field"),
    )
    note_parts = ["وزن نمونه از موجودی وزنی منبع انتخاب‌شده کسر می‌شود."]
    notes = str(record.get("notes") or "").strip()
    if notes:
        note_parts.append("شرح: {}".format(notes))
    return build_shared_print_html(
        title="فرم ارسال نمونه کالا", subtitle="", headers=headers, rows=rows,
        theme_name=theme_name, landscape=True, summary_fields=summary_fields,
        document_type="sample_dispatch", note="\n".join(note_parts),
    )


class SampleDispatchFrame(object):
    """Register screen; sample documents are informational, never financial."""

    def __init__(self, parent, service, party_service, catalog_service, inventory_service,
                 actor_user_id, actor_user_name, permissions=(), font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی"):
        self.parent = parent
        self.service = service
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.inventory_service = inventory_service
        self.actor_user_id = str(actor_user_id or "")
        self.actor_user_name = normalize_persian_display(actor_user_name or "کاربر")
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.rows = []
        self.selected_id = None
        self._build()
        self.refresh()

    def _build(self):
        colors = self.colors
        title = tk.Frame(self.frame, bg=colors["surface"], highlightbackground=colors["border"], highlightthickness=1)
        title.pack(fill="x", padx=8, pady=(7, 4))
        tk.Label(title, text="فرم ارسال نمونه کالا", font=(self.font_family, 13, "bold"),
                 bg=colors["surface"], fg=colors["navy"], anchor="e").pack(side="right", padx=12, pady=9)
        tk.Label(title, text="ثبت نمونه ارسالی، کسر از منبع دقیق موجودی و پیگیری در ریز حساب‌وکتاب اشخاص",
                 font=(self.font_family, 8), bg=colors["surface"], fg=colors["muted"],
                 anchor="e").pack(side="right", padx=12, pady=9)

        toolbar = tk.Frame(self.frame, bg=colors["background"])
        toolbar.pack(fill="x", padx=8, pady=(2, 5))
        self.add_button = build_kodkhoda_button(
            toolbar, "ثبت ارسال نمونه کالا", self.new_dispatch, self.font_family, self.theme_name, primary=True)
        self.add_button.pack(side="right", padx=3)
        build_kodkhoda_button(toolbar, "مشاهده جزئیات", self.view_selected,
                              self.font_family, self.theme_name).pack(side="right", padx=3)
        build_kodkhoda_button(toolbar, "چاپ گزارش", self.print_selected,
                              self.font_family, self.theme_name).pack(side="right", padx=3)
        build_kodkhoda_button(toolbar, "بازخوانی", self.refresh,
                              self.font_family, self.theme_name).pack(side="right", padx=3)
        self.search_var = tk.StringVar(value="")
        search_holder = tk.Frame(toolbar, bg=colors["background"])
        search_holder.pack(side="left", padx=2)
        tk.Label(search_holder, text="جست‌وجو", font=(self.font_family, 8),
                 bg=colors["background"], fg=colors["text"]).pack(side="right", padx=4)
        self.search_entry = ttk.Entry(search_holder, textvariable=self.search_var, width=28,
                                      justify="right", font=(self.font_family, 9))
        self.search_entry.pack(side="right", ipady=3)
        bind_persian_input(self.search_entry)
        self.search_var.trace_add("write", lambda *_: self.refresh())

        table_host = tk.Frame(self.frame, bg=colors["background"])
        table_host.pack(fill="both", expand=True, padx=8, pady=(0, 5))
        table_host.grid_rowconfigure(0, weight=1)
        table_host.grid_columnconfigure(0, weight=1)
        # Timestamp and creator columns swap places to match the requested table order.
        columns = ("created_at", "user", "items", "warehouse", "customer", "date", "document_no")
        headings = {
            "user": "کاربر ثبت‌کننده", "created_at": "تاریخ و ساعت ثبت", "items": "اقلام و وزن نمونه",
            "warehouse": "انبار", "customer": "مشتری دریافت‌کننده", "date": "تاریخ سند", "document_no": "شماره ارسال نمونه",
        }
        widths = {"user": 125, "created_at": 150, "items": 260, "warehouse": 110,
                  "customer": 165, "date": 100, "document_no": 145}
        style, _ = configure_kodkhoda_treeview(self.frame, self.font_family, self.theme_name,
                                               style_prefix="SampleDispatch")
        self.tree = ttk.Treeview(table_host, columns=columns, show="headings", style=style,
                                 height=16, selectmode="browse")
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        for column in columns:
            self.tree.heading(column, text=headings[column], anchor="e")
            self.tree.column(column, width=widths[column], minwidth=65, anchor="e",
                             stretch=column in ("customer", "items"))
        yscroll = ttk.Scrollbar(table_host, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        make_treeview_responsive(self.tree, widths, min_width=55, fill_column="items")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", lambda _event: self.view_selected())
        self.summary_var = tk.StringVar(value="")
        tk.Label(self.frame, textvariable=self.summary_var, font=(self.font_family, 8, "bold"),
                 bg=colors["background"], fg=colors["muted"], anchor="e").pack(fill="x", padx=10, pady=(0, 4))
        self.frame.pack(fill="both", expand=True)
        enable_rtl_keyboard_navigation(self.frame)

    def refresh(self):
        if not self.frame.winfo_exists():
            return
        try:
            self.service.sync_pending_inventory(actor_user_id=self.actor_user_id)
        except Exception:
            # Keep the register available; pending inventory events stay visible for follow-up.
            pass
        self.rows = self.service.list_dispatches(self.search_var.get())
        self.tree.delete(*self.tree.get_children())
        for row in self.rows:
            created = format_local_jalali_datetime(row.get("created_at"), include_seconds=True)
            status = row.get("inventory_sync_status") or ""
            values = (
                to_persian_digits(created),
                row.get("created_by_name_snapshot") or "کاربر",
                row.get("quantity_summary") or "",
                row.get("warehouse_name_snapshot") or "",
                row.get("customer_name_snapshot") or "",
                to_persian_digits(row.get("jalali_date") or ""),
                to_persian_digits(row.get("document_no") or ""),
            )
            tag = "pending" if status != "ثبت‌شده" else "confirmed"
            self.tree.insert("", "end", iid=row["id"], values=values, tags=(tag,))
        self.tree.tag_configure("confirmed", background="#E2F3E9", foreground="#174A2B")
        self.tree.tag_configure("pending", background="#FFF0D5", foreground="#744400")
        self.summary_var.set("تعداد فرم‌ها {} | خروج موجودی ثبت‌شده {} | نیازمند پیگیری {}".format(
            to_persian_digits(len(self.rows)),
            to_persian_digits(sum(1 for row in self.rows if row.get("inventory_sync_status") == "ثبت‌شده")),
            to_persian_digits(sum(1 for row in self.rows if row.get("inventory_sync_status") != "ثبت‌شده")),
        ))
        self._on_select()

    def _on_select(self, _event=None):
        selected = self.tree.selection() if hasattr(self, "tree") else ()
        self.selected_id = selected[0] if selected else None

    def _selected_record(self):
        return self.service.get_dispatch(self.selected_id) if self.selected_id else None

    def new_dispatch(self):
        if not ("sales.create" in self.permissions and "inventory.view" in self.permissions):
            messagebox.showwarning("عدم دسترسی", "برای ثبت ارسال نمونه، مجوز ثبت فروش و مشاهده موجودی لازم است.", parent=self.frame)
            return
        SampleDispatchDialog(
            self.frame, self.service, self.party_service, self.catalog_service, self.inventory_service,
            self.actor_user_id, self.actor_user_name, self.font_family, self.theme_name,
            permissions=self.permissions, on_saved=self.refresh,
        )

    def view_selected(self):
        record = self._selected_record()
        if not record:
            messagebox.showinfo("ارسال نمونه کالا", "ابتدا یک فرم را انتخاب کنید.", parent=self.frame)
            return
        SampleDispatchDetailsWindow(self.frame, record, self.font_family, self.theme_name)

    def print_selected(self):
        record = self._selected_record()
        if not record:
            messagebox.showinfo("چاپ گزارش", "ابتدا فرم موردنظر را انتخاب کنید.", parent=self.frame)
            return
        content = build_sample_dispatch_html(record, self.theme_name)
        fd, report_path = tempfile.mkstemp(prefix="RasmeKasebi_Sample_Dispatch_", suffix=".html")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                output.write(content)
            open_local_html_file(report_path)
        except Exception as exc:
            messagebox.showerror("چاپ گزارش", str(exc), parent=self.frame)


class SampleDispatchDialog(object):
    def __init__(self, parent, service, party_service, catalog_service, inventory_service,
                 actor_user_id, actor_user_name, font_family, theme_name, permissions=(), on_saved=None):
        self.parent = parent
        self.service = service
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.inventory_service = inventory_service
        self.actor_user_id = str(actor_user_id or "")
        self.actor_user_name = actor_user_name
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_saved = on_saved
        self.lines = []
        self.party_options = []
        self.product_options = []
        self.warehouse_options = []
        self.source_options = []
        self.window = tk.Toplevel(parent.winfo_toplevel())
        self.window.title("فرم ارسال نمونه کالا")
        self.window.configure(bg=self.colors["background"])
        self.window.transient(parent.winfo_toplevel())
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.minsize(820, 600)
        self._load_options()
        self._build()
        self.window.update_idletasks()
        fit_toplevel_to_screen(self.window, max(900, self.window.winfo_reqwidth()),
                               max(640, self.window.winfo_reqheight()), min_width=820,
                               min_height=600, margin_x=24, margin_y=50, resizable=True)
        self.window.grab_set()
        self.window.focus_force()
        enable_rtl_keyboard_navigation(self.window)

    def _load_options(self):
        self.party_options = self.party_service.list_parties(role="customer", status="فعال")
        self.product_options = self.catalog_service.list_products(active_only=True)
        self.warehouse_options = self.catalog_service.list_warehouses(active_only=True)
        self.party_map = {"{} | {}".format(item.get("display_name") or "", item.get("party_number") or ""): item
                          for item in self.party_options}
        self.product_map = {_product_picker_label(item): item for item in self.product_options}
        self.warehouse_all_label = "همه"
        self.warehouse_map = {
            self.warehouse_all_label: {"id": "", "name": "همه انبارها", "_all": True}
        }
        for item in self.warehouse_options:
            label = str(item.get("name") or "")
            if label == self.warehouse_all_label:
                label = "{} | {}".format(label, item.get("code") or str(item.get("id") or "")[:6])
            self.warehouse_map[label] = item

    def _field(self, parent, caption, widget, width=1):
        colors = self.colors
        box = tk.Frame(parent, bg=colors["surface"], highlightbackground=colors["border"], highlightthickness=1)
        box.grid_columnconfigure(0, weight=1)
        tk.Label(box, text=caption, font=(self.font_family, 8, "bold"),
                 bg=colors["surface"], fg=colors["muted"], anchor="e").grid(row=0, column=0, sticky="ew", padx=7, pady=(4, 0))
        widget.grid(row=1, column=0, sticky="ew", padx=6, pady=(1, 5))
        return box

    def _build(self):
        colors = self.colors
        header = tk.Frame(self.window, bg=colors["navy"], height=42)
        header.pack(fill="x")
        tk.Label(header, text="فرم ارسال نمونه کالا", font=(self.font_family, 12, "bold"),
                 bg=colors["navy"], fg="#FFFFFF", anchor="e").pack(side="right", padx=14, pady=8)
        tk.Label(header, text="سند غیرمالی | کسر از محموله انتخاب‌شده", font=(self.font_family, 8),
                 bg=colors["navy"], fg="#E6EEF5", anchor="e").pack(side="right", padx=12, pady=8)

        body = tk.Frame(self.window, bg=colors["background"])
        body.pack(fill="both", expand=True, padx=8, pady=7)
        body.grid_columnconfigure(0, weight=1)
        self.date_var = tk.StringVar(value=_date_today_jalali())
        self.customer_var = tk.StringVar(value="")
        self.warehouse_var = tk.StringVar(value="")
        self.notes_var = tk.StringVar(value="")
        header_fields = tk.Frame(body, bg=colors["background"])
        header_fields.pack(fill="x", pady=(0, 6))
        self.customer_field = tk.Frame(header_fields, bg=colors["surface"], highlightbackground=colors["border"], highlightthickness=1)
        self.warehouse_field = tk.Frame(header_fields, bg=colors["surface"], highlightbackground=colors["border"], highlightthickness=1)
        self.date_field = tk.Frame(header_fields, bg=colors["surface"], highlightbackground=colors["border"], highlightthickness=1)
        for host, caption in ((self.customer_field, "مشتری دریافت‌کننده نمونه"),
                              (self.warehouse_field, "انبار مبدأ"), (self.date_field, "تاریخ ارسال")):
            tk.Label(host, text=caption, font=(self.font_family, 8, "bold"), bg=colors["surface"],
                     fg=colors["muted"], anchor="e").pack(fill="x", padx=7, pady=(4, 0))
        customer_controls = tk.Frame(self.customer_field, bg=colors["surface"])
        customer_controls.pack(fill="x", padx=6, pady=(1, 5))
        self.customer_combo = ttk.Combobox(customer_controls, textvariable=self.customer_var, values=list(self.party_map),
                                           state="readonly", justify="right", font=(self.font_family, 9))
        configure_rtl_combobox(self.customer_combo, self.font_family, 9, self.theme_name, colors)
        self.customer_combo.pack(side="right", fill="x", expand=True)
        build_kodkhoda_button(customer_controls, "جست‌وجو", self._choose_customer,
                              self.font_family, self.theme_name).pack(side="left", padx=(5, 0))
        self.warehouse_combo = ttk.Combobox(self.warehouse_field, textvariable=self.warehouse_var, values=list(self.warehouse_map),
                                            state="readonly", justify="right", font=(self.font_family, 9))
        configure_rtl_combobox(self.warehouse_combo, self.font_family, 9, self.theme_name, colors)
        self.warehouse_combo.pack(fill="x", padx=6, pady=(1, 5))
        date_holder = build_jalali_date_input(self.date_field, self.date_var, self.font_family, self.theme_name, width=13, bg=colors["surface"])
        date_holder.pack(fill="x", padx=5, pady=(1, 5))
        self.customer_field.pack(side="right", fill="x", expand=True, padx=3)
        self.warehouse_field.pack(side="right", fill="x", expand=True, padx=3)
        self.date_field.pack(side="right", fill="x", expand=True, padx=3)
        if self.warehouse_options:
            first_warehouse = self.warehouse_options[0]
            first_label = next((label for label, item in self.warehouse_map.items()
                                if str(item.get("id") or "") == str(first_warehouse.get("id") or "")),
                               self.warehouse_all_label)
            self.warehouse_var.set(first_label)
        else:
            self.warehouse_var.set(self.warehouse_all_label)

        notes_row = tk.Frame(body, bg=colors["background"])
        notes_row.pack(fill="x", pady=(0, 6))
        tk.Label(notes_row, text="شرح و توضیحات", font=(self.font_family, 8, "bold"),
                 bg=colors["background"], fg=colors["text"]).pack(side="right", padx=5)
        self.notes_entry = ttk.Entry(notes_row, textvariable=self.notes_var, justify="right",
                                     font=(self.font_family, 9))
        self.notes_entry.pack(side="right", fill="x", expand=True, ipady=4)
        bind_persian_input(self.notes_entry)

        section = tk.LabelFrame(body, text="اقلام نمونه ارسالی", font=(self.font_family, 9, "bold"),
                                bg=colors["background"], fg=colors["navy"], labelanchor="ne")
        section.pack(fill="both", expand=True, pady=(2, 3))
        section.grid_columnconfigure(0, weight=1)
        self.product_var = tk.StringVar(value="")
        self.source_var = tk.StringVar(value="")
        self.quantity_var = tk.StringVar(value="")
        self.measure_var = tk.StringVar(value="")
        self.selected_product = None
        self.measure_option_map = {}
        product_controls = tk.Frame(section, bg=colors["background"])
        product_controls.pack(fill="x", padx=5, pady=(5, 2))
        self.product_combo = ttk.Combobox(product_controls, textvariable=self.product_var, values=list(self.product_map),
                                          state="readonly", justify="right", font=(self.font_family, 9))
        configure_rtl_combobox(self.product_combo, self.font_family, 9, self.theme_name, colors)
        self.product_combo.pack(side="right", fill="x", expand=True, padx=3)
        self.product_add_button = None
        if "products.create" in self.permissions:
            self.product_add_button = build_kodkhoda_button(
                product_controls, "افزودن کالا", self._quick_add_product,
                self.font_family, self.theme_name,
            )
            self.product_add_button.pack(side="left", padx=3)

        # نمونه همیشه بر اساس وزن ثبت می‌شود؛ بسته‌بندی و تعداد برای این فرم اهمیتی ندارد.
        measure_row = tk.Frame(section, bg=colors["background"])
        measure_row.pack(fill="x", padx=5, pady=(2, 4))
        self.quantity_field = tk.Frame(measure_row, bg=colors["surface"],
                                       highlightbackground=colors["border"], highlightthickness=1)
        self.quantity_field.pack(side="right", fill="x", expand=True, padx=3)
        tk.Label(self.quantity_field, text="وزن نمونه", font=(self.font_family, 8, "bold"),
                 bg=colors["surface"], fg=colors["muted"], anchor="e").pack(fill="x", padx=7, pady=(4, 0))
        self.quantity_entry = ttk.Entry(self.quantity_field, textvariable=self.quantity_var, justify="right",
                                        font=(self.font_family, 9), width=15, state="disabled")
        bind_persian_input(self.quantity_entry, live=False)
        self.quantity_entry.pack(fill="x", padx=6, pady=(1, 5))

        self.measure_field = tk.Frame(measure_row, bg=colors["surface"],
                                      highlightbackground=colors["border"], highlightthickness=1)
        self.measure_field.pack(side="right", fill="x", expand=True, padx=3)
        self.measure_caption = tk.Label(
            self.measure_field, text="واحد وزن",
            font=(self.font_family, 8, "bold"), bg=colors["surface"],
            fg=colors["muted"], anchor="e",
        )
        self.measure_caption.pack(fill="x", padx=7, pady=(4, 0))
        self.measure_combo = ttk.Combobox(self.measure_field, textvariable=self.measure_var, values=(),
                                          state="disabled", justify="right", font=(self.font_family, 9))
        configure_rtl_combobox(self.measure_combo, self.font_family, 9, self.theme_name, colors)
        self.measure_combo.pack(fill="x", padx=6, pady=(1, 5))
        self.measure_combo.bind("<<ComboboxSelected>>", self._on_measure_changed, add="+")

        self.measure_hint_var = tk.StringVar(value="")
        self.measure_hint_label = tk.Label(
            section, textvariable=self.measure_hint_var, font=(self.font_family, 7),
            bg=colors["background"], fg=colors["muted"], anchor="e", justify="right",
            wraplength=900,
        )
        self.measure_hint_label.pack(fill="x", padx=9, pady=(0, 3))

        source_row = tk.Frame(section, bg=colors["background"])
        source_row.pack(fill="x", padx=5, pady=(1, 5))
        self.source_field = tk.Frame(source_row, bg=colors["surface"],
                                     highlightbackground=colors["border"], highlightthickness=1)
        self.source_field.pack(side="right", fill="x", expand=True, padx=3)
        tk.Label(self.source_field, text="منبع دقیق موجودی", font=(self.font_family, 8, "bold"),
                 bg=colors["surface"], fg=colors["muted"], anchor="e").pack(fill="x", padx=7, pady=(4, 0))
        self.source_combo = ttk.Combobox(self.source_field, textvariable=self.source_var, values=(),
                                         state="disabled", justify="right", font=(self.font_family, 8))
        configure_rtl_combobox(self.source_combo, self.font_family, 8, self.theme_name, colors)
        self.source_combo.pack(fill="x", padx=6, pady=(1, 5))
        build_kodkhoda_button(source_row, "افزودن ردیف", self.add_line,
                              self.font_family, self.theme_name, primary=True).pack(side="left", padx=4, pady=(3, 0))
        self.product_combo.bind("<<ComboboxSelected>>", self._on_product_changed)
        self.warehouse_combo.bind("<<ComboboxSelected>>", lambda _e: self._load_sources())

        table_host = tk.Frame(section, bg=colors["background"])
        table_host.pack(fill="both", expand=True, padx=5, pady=4)
        table_host.grid_rowconfigure(0, weight=1)
        table_host.grid_columnconfigure(0, weight=1)
        columns = ("source", "quantity", "unit", "product")
        style, _ = configure_kodkhoda_treeview(self.window, self.font_family, self.theme_name,
                                               style_prefix="SampleDispatchLines")
        self.lines_tree = ttk.Treeview(table_host, columns=columns, show="headings", style=style,
                                       height=8, selectmode="browse")
        configure_kodkhoda_tree_rows(self.lines_tree, self.theme_name)
        headings = {"source": "محموله / منبع برداشت", "quantity": "وزن نمونه", "unit": "واحد وزن", "product": "کالا"}
        widths = {"source": 330, "quantity": 105, "unit": 100, "product": 190}
        for column in columns:
            self.lines_tree.heading(column, text=headings[column], anchor="e")
            self.lines_tree.column(column, width=widths[column], minwidth=70, anchor="e",
                                   stretch=column == "source")
        yscroll = ttk.Scrollbar(table_host, orient="vertical", command=self.lines_tree.yview)
        self.lines_tree.configure(yscrollcommand=yscroll.set)
        self.lines_tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        make_treeview_responsive(self.lines_tree, widths, min_width=60, fill_column="source")
        actions = tk.Frame(section, bg=colors["background"])
        actions.pack(fill="x", padx=5, pady=(0, 5))
        build_kodkhoda_button(actions, "حذف ردیف انتخاب‌شده", self.remove_line,
                              self.font_family, self.theme_name).pack(side="right", padx=2)
        self.stock_note_var = tk.StringVar(value="وزن نمونه پس از ثبت، مستقیماً از موجودی وزنی همان منبع کسر می‌شود.")
        tk.Label(section, textvariable=self.stock_note_var, font=(self.font_family, 8),
                 bg=colors["background"], fg=colors["muted"], anchor="e", justify="right").pack(fill="x", padx=8, pady=(0, 5))

        footer = tk.Frame(self.window, bg=colors["surface"], highlightbackground=colors["border"], highlightthickness=1)
        # Pack the action bar before the expanding body in the geometry order.
        # Otherwise a tall form can consume the available cavity and push the
        # submit/close controls below the visible window on smaller displays.
        footer.pack(side="bottom", fill="x", padx=8, pady=(0, 8), before=body)
        self.footer = footer
        self.register_button = build_kodkhoda_button(
            footer, "ثبت ارسال نمونه", self.save, self.font_family,
            self.theme_name, primary=True,
        )
        self.register_button.pack(side="right", padx=5, pady=5)
        self.close_button = build_kodkhoda_button(
            footer, "بستن", self.close, self.font_family, self.theme_name,
        )
        self.close_button.pack(side="right", padx=5, pady=5)
        tk.Label(footer, text="بدون مبلغ و مالیات | سابقه توی ریز حساب‌وکتاب مشتری و صاحب جنس ثبت می‌شه",
                 font=(self.font_family, 8), bg=colors["surface"], fg=colors["muted"],
                 anchor="e").pack(side="left", padx=8)

    def _choose_customer(self):
        """Search the customer list by name, code or contact details."""
        open_party_picker(
            self.window, self.party_service, self._on_customer_chosen,
            role="customer", font_family=self.font_family, theme_name=self.theme_name,
            actor_user_id=self.actor_user_id, permissions=self.permissions,
        )

    def _on_customer_chosen(self, record):
        if not isinstance(record, dict) or not record.get("id"):
            return
        selected = next((row for row in self.party_options
                         if str(row.get("id")) == str(record.get("id"))), None)
        if selected is None:
            selected = dict(record)
            self.party_options.append(selected)
        label = "{} | {}".format(
            selected.get("display_name") or "",
            selected.get("party_number") or "",
        ).strip(" |")
        self.party_map = {key: value for key, value in self.party_map.items()
                          if str(value.get("id")) != str(selected.get("id"))}
        self.party_map[label] = selected
        self.customer_combo.configure(values=list(self.party_map))
        self.customer_var.set(label)

    def _quick_add_product(self):
        if "products.create" not in self.permissions:
            return
        open_product_quick_add(
            self.window, self.catalog_service, self.actor_user_id,
            self._on_product_created, self.font_family, self.theme_name,
        )

    def _on_product_created(self, record):
        """Add a newly-created catalog item to this form without reopening it."""
        if not isinstance(record, dict) or not record.get("id"):
            return
        selected = next((row for row in self.product_options
                         if str(row.get("id")) == str(record.get("id"))), None)
        if selected is None:
            selected = dict(record)
            self.product_options.append(selected)
        else:
            selected.update(record)
        label = _product_picker_label(selected)
        self.product_map = {key: value for key, value in self.product_map.items()
                            if str(value.get("id")) != str(selected.get("id"))}
        self.product_map[label] = selected
        self.product_combo.configure(values=list(self.product_map))
        self.product_var.set(label)
        self._on_product_changed()

    def _on_product_changed(self, _event=None):
        self.quantity_var.set("")
        self.measure_var.set("")
        product = self.product_map.get(self.product_var.get())
        if not product:
            self.selected_product = None
            self.measure_option_map = {}
            self.measure_caption.configure(text="واحد وزن")
            self.measure_hint_var.set("")
            self.measure_combo.configure(values=(), state="disabled")
            self.quantity_entry.configure(state="disabled")
            self.source_combo.configure(values=(), state="disabled")
            self.source_var.set("")
            return
        getter = getattr(self.catalog_service, "get_product", None)
        full_product = (getter(product.get("id")) if callable(getter) else None) or product
        self.selected_product = dict(full_product)
        # Keep the current row complete so later quantity conversion always
        # uses the live unit/package definitions, not the compact list record.
        self.product_map[self.product_var.get()] = self.selected_product
        self.measure_option_map = list_sample_measure_options(self.catalog_service, self.selected_product)
        labels = list(self.measure_option_map)
        self.measure_hint_var.set("وزن نمونه را به گرم، کیلوگرم یا واحد وزن معتبر وارد کنید؛ کارتن و گونی در محاسبه دخالت ندارند.")
        self.measure_caption.configure(text="واحد وزن")
        self.measure_combo.configure(values=labels, state="readonly" if labels else "disabled")
        self.quantity_entry.configure(state="normal" if labels else "disabled")
        self.measure_var.set(labels[0] if labels else "")
        self._on_measure_changed()
        if not labels:
            base_unit_id = str(self.selected_product.get("base_unit_id") or "")
            base_unit = self.catalog_service.get_unit(base_unit_id) if base_unit_id else None
            if base_unit and base_unit.get("dimension") != "وزن":
                unit_name = normalize_persian_display(base_unit.get("name") or "واحد نامشخص")
                self.stock_note_var.set(
                    "واحد پایه موجودی این کالا «{}» است، نه وزن؛ ارسال نمونه فقط وقتی فعال می‌شود "
                    "که موجودی انبار این کالا واقعاً با واحد وزنی ثبت شده باشد. کد کالا در این محدودیت نقشی ندارد."
                    .format(unit_name)
                )
            elif base_unit:
                self.stock_note_var.set("برای واحد پایه وزنی کالا، ضریب عمومی تبدیل به کیلوگرم را در مدیریت واحدها بررسی کنید.")
            else:
                self.stock_note_var.set("واحد وزن فعال و قابل تبدیل برای این کالا پیدا نشد؛ واحدهای وزن را در مدیریت واحدها بررسی کنید.")
        self._load_sources()

    def _on_measure_changed(self, _event=None):
        """Weight-only sample input; no package/base-quantity conversion field."""
        option = self.measure_option_map.get(self.measure_var.get()) or {}
        if option:
            self.measure_hint_var.set("وزن نمونه مستقیماً به واحد وزنی موجودی تبدیل می‌شود؛ تعداد کارتن یا گونی مهم نیست.")
        try:
            self.quantity_entry.focus_set() if option else None
        except Exception:
            pass

    def _load_sources(self):
        self.source_options = []
        self.source_map = {}
        product = self.product_map.get(self.product_var.get())
        warehouse = self.warehouse_map.get(self.warehouse_var.get())
        if not product or not warehouse:
            self.source_combo.configure(values=(), state="disabled")
            self.source_var.set("")
            return
        # When the product's inventory base is not a mass unit, no weight
        # sample can be posted safely. Preserve the explanatory warning rather
        # than replacing it with a generic empty-source message.
        if not self.measure_option_map:
            self.source_combo.configure(values=(), state="disabled")
            self.source_var.set("")
            return
        all_warehouses = bool(warehouse.get("_all"))
        rows = self.inventory_service.list_balances(
            warehouse_id="" if all_warehouses else str(warehouse.get("id") or ""),
            include_zero=False, stock_state="قابل برداشت",
        )
        # Sample dispatch accepts both store-owned purchase stock and consigned
        # stock; quarantined/reserved/non-withdrawable balances are excluded.
        rows = [row for row in rows
                if str(row.get("product_id") or "") == str(product.get("id"))
                and str(row.get("source_type") or "امانی") in ("خرید", "امانی")
                and Decimal(str(row.get("balance") or "0")) > 0]
        for row in rows:
            display = _sample_source_label(row, product, include_warehouse=all_warehouses)
            if display in self.source_map:
                display += " | {}".format(str(row.get("id"))[:8])
            self.source_map[display] = row
            self.source_options.append(display)
        self.source_combo.configure(values=self.source_options, state="readonly" if self.source_options else "disabled")
        self.source_var.set(self.source_options[0] if self.source_options else "")
        if not self.source_options:
            if all_warehouses:
                self.stock_note_var.set("برای این کالا در هیچ‌یک از انبارها موجودی خریداری‌شده فروشگاه یا امانیِ قابل برداشت پیدا نشد.")
            else:
                self.stock_note_var.set("برای این کالا در انبار انتخاب‌شده موجودی خریداری‌شده فروشگاه یا امانیِ قابل برداشت پیدا نشد.")
        else:
            self.stock_note_var.set("منبع دقیق خرید فروشگاه یا امانی را انتخاب کنید؛ وزن نمونه از همان منبع کم می‌شود.")

    def add_line(self):
        """Append one sample row after resolving its explicit measurement."""
        product = self.selected_product or self.product_map.get(self.product_var.get())
        source = self.source_map.get(self.source_var.get())
        warehouse = self.warehouse_map.get(self.warehouse_var.get())
        measure = self.measure_option_map.get(self.measure_var.get())
        if not product or not source or not warehouse or not measure:
            messagebox.showwarning(
                "افزودن ردیف کالا",
                "ابتدا کالا، وزن نمونه، واحد وزن، انبار و منبع دقیق موجودی را انتخاب کنید.",
                parent=self.window,
            )
            return

        try:
            base_quantity, entered_quantity, entered_unit_name = calculate_sample_base_quantity(
                self.catalog_service, product, "وزن", measure.get("id"), self.quantity_var.get(),
            )
        except (ValueError, SampleDispatchError) as exc:
            messagebox.showwarning("وزن نمونه", str(exc), parent=self.window)
            try:
                self.quantity_entry.focus_set()
                self.quantity_entry.selection_range(0, "end")
            except Exception:
                pass
            return

        product_id = str(product.get("id") or "")
        source_id = str(source.get("id") or "")
        if not product_id or not source_id or str(source.get("product_id") or "") != product_id:
            messagebox.showwarning(
                "منبع موجودی",
                "منبع انتخاب‌شده با کالای ردیف یکسان نیست؛ کالا و منبع را دوباره انتخاب کنید.",
                parent=self.window,
            )
            return

        all_warehouses = bool(warehouse.get("_all"))
        source_warehouse_id = str(
            source.get("warehouse_id") or source.get("balance_warehouse_id") or ""
        )
        source_warehouse_name = str(
            source.get("warehouse_name") or source.get("balance_warehouse_name") or ""
        )
        if not source_warehouse_id or not source_warehouse_name:
            messagebox.showwarning(
                "منبع موجودی",
                "انبار واقعی منبع انتخاب‌شده مشخص نیست؛ منبع را دوباره از فهرست انتخاب کنید.",
                parent=self.window,
            )
            return
        if not all_warehouses and source_warehouse_id != str(warehouse.get("id") or ""):
            messagebox.showwarning(
                "منبع موجودی",
                "انبار منبع با انبار انتخاب‌شده یکسان نیست؛ منبع را دوباره انتخاب کنید.",
                parent=self.window,
            )
            return

        try:
            balance = Decimal(str(source.get("balance") or "0"))
            already = sum((
                Decimal(str(line.get("base_quantity") or "0"))
                for line in self.lines
                if str(line.get("source_id") or "") == source_id
                and str(line.get("warehouse_id") or "") == source_warehouse_id
            ), Decimal("0"))
        except (InvalidOperation, TypeError, ValueError):
            messagebox.showwarning(
                "منبع موجودی",
                "اطلاعات مقدار موجودی این منبع معتبر نیست؛ فهرست منابع را بازخوانی کنید.",
                parent=self.window,
            )
            return

        if not balance.is_finite() or balance <= 0:
            messagebox.showwarning(
                "موجودی قابل برداشت",
                "برای منبع انتخاب‌شده موجودی قابل برداشت پیدا نشد.",
                parent=self.window,
            )
            return
        if base_quantity + already > balance:
            messagebox.showwarning(
                "وزن نمونه",
                "وزن نمونه با احتساب ردیف‌های قبلی از موجودی قابل برداشت این منبع بیشتر است.",
                parent=self.window,
            )
            return

        item = {
            "product_id": product_id,
            "source_id": source_id,
            "warehouse_id": source_warehouse_id,
            "warehouse_name": source_warehouse_name,
            "base_quantity": format(base_quantity.normalize(), "f"),
            "entered_quantity": format(entered_quantity.normalize(), "f"),
            "entered_unit_name_snapshot": entered_unit_name,
            "quantity_basis_type": measure.get("kind") or "",
            "quantity_basis_id": measure.get("id") or "",
            "notes": "",
            "product_name": product.get("name") or "",
            "unit_name": entered_unit_name,
            "source_label": self.source_var.get(),
        }
        self.lines.append(item)
        iid = str(len(self.lines) - 1)
        self.lines_tree.insert("", "end", iid=iid, values=(
            item["source_label"], _qty_text(item["entered_quantity"]), item["unit_name"], item["product_name"],
        ))
        self.quantity_var.set("")
        try:
            self.quantity_entry.focus_set()
        except Exception:
            pass

    def remove_line(self):
        selected = self.lines_tree.selection()
        if not selected:
            return
        index = int(selected[0])
        self.lines.pop(index)
        self.lines_tree.delete(selected[0])
        # Rebuild stable row identifiers after deletion.
        for child in self.lines_tree.get_children():
            self.lines_tree.delete(child)
        for index, line in enumerate(self.lines):
            self.lines_tree.insert("", "end", iid=str(index), values=(
                line["source_label"], _qty_text(line.get("entered_quantity") or line["base_quantity"]),
                line.get("entered_unit_name_snapshot") or line["unit_name"], line["product_name"],
            ))

    def save(self):
        customer = self.party_map.get(self.customer_var.get())
        warehouse = self.warehouse_map.get(self.warehouse_var.get())
        if not customer or not warehouse:
            messagebox.showwarning("ارسال نمونه", "مشتری و انبار را انتخاب کنید.", parent=self.window)
            return
        if not self.lines:
            messagebox.showwarning("ارسال نمونه", "دست‌کم یک ردیف کالا اضافه کنید.", parent=self.window)
            return
        try:
            parts = [int(item) for item in to_standard_digits(self.date_var.get().replace("-", "/")).split("/")]
            if len(parts) != 3:
                raise ValueError()
            gregorian_date = jalali_to_gregorian(*parts).isoformat()
        except Exception:
            messagebox.showwarning("تاریخ ارسال", "تاریخ شمسی معتبر را انتخاب کنید.", parent=self.window)
            return
        all_warehouses = bool(warehouse.get("_all"))
        payload = {
            "jalali_date": self.date_var.get(), "gregorian_date": gregorian_date,
            "customer_party_id": customer.get("id"),
            "warehouse_id": "" if all_warehouses else warehouse.get("id"),
            "warehouse_all": all_warehouses,
            "notes": self.notes_var.get(), "lines": self.lines,
        }
        try:
            record = self.service.create_dispatch(payload, self.actor_user_id, self.actor_user_name)
        except Exception as exc:
            messagebox.showerror("ثبت ارسال نمونه", str(exc), parent=self.window)
            return
        sync = record.get("inventory_sync_result") or {}
        if record.get("inventory_sync_status") != "ثبت‌شده":
            messagebox.showwarning(
                "ارسال نمونه ثبت شد؛ پیگیری موجودی لازم است",
                "فرم {} ثبت شد، اما خروج همه ردیف‌ها در دفتر موجودی تأیید نشد.\n"
                "از فهرست ارسال نمونه، وضعیت را پیگیری کنید.\n\n{}".format(
                    record.get("document_no"), "\n".join(item.get("error", "") for item in sync.get("failed", ()))
                ), parent=self.window,
            )
        else:
            messagebox.showinfo("ثبت ارسال نمونه", "فرم {} ثبت و وزن نمونه از منبع انتخاب‌شده کسر شد.".format(
                record.get("document_no")), parent=self.window)
        if callable(self.on_saved):
            self.on_saved()
        self.close()

    def close(self):
        try:
            self.window.grab_release()
        except Exception:
            pass
        try:
            self.window.destroy()
        except Exception:
            pass


class SampleDispatchDetailsWindow(object):
    def __init__(self, parent, record, font_family, theme_name):
        self.record = record
        colors = theme_colors(theme_name)
        self.window = tk.Toplevel(parent.winfo_toplevel())
        self.window.title("جزئیات ارسال نمونه کالا")
        self.window.configure(bg=colors["background"])
        self.window.transient(parent.winfo_toplevel())
        title = tk.Label(self.window, text="جزئیات فرم ارسال نمونه کالا",
                         font=(font_family, 12, "bold"), bg=colors["navy"], fg="#FFFFFF", anchor="e")
        title.pack(fill="x", padx=0, pady=0, ipady=8)
        created = format_local_jalali_datetime(record.get("created_at"), include_seconds=True)
        metadata = (
            ("شماره سند", record.get("document_no")), ("تاریخ سند", record.get("jalali_date")),
            ("مشتری", record.get("customer_name_snapshot")), ("انبار", record.get("warehouse_name_snapshot")),
            ("تاریخ و ساعت ثبت", created), ("کاربر ثبت‌کننده", record.get("created_by_name_snapshot")),
            ("وضعیت کسر از موجودی", record.get("inventory_sync_status")), ("شرح", record.get("notes") or "—"),
        )
        panel = tk.Frame(self.window, bg=colors["surface"])
        panel.pack(fill="x", padx=8, pady=8)
        for label, value in metadata:
            row = tk.Frame(panel, bg=colors["surface"])
            row.pack(fill="x", padx=8, pady=2)
            # In an RTL form, the field caption belongs at the far right and
            # its value sits immediately to its left.  Packing the value first
            # put every value at the far right and pushed captions to the far
            # left, which made this details panel look LTR despite right anchors.
            tk.Label(row, text=label, font=(font_family, 8, "bold"), bg=colors["surface"],
                     fg=colors["muted"], anchor="e", justify="right", width=22).pack(
                         side="right", padx=(8, 0))
            tk.Label(row, text=str(value or "—"), font=(font_family, 8), bg=colors["surface"],
                     fg=colors["text"], anchor="e", justify="right").pack(
                         side="right", fill="x", expand=True)
        style, _ = configure_kodkhoda_treeview(self.window, font_family, theme_name,
                                               style_prefix="SampleDispatchDetails")
        columns = ("warehouse", "mark", "source", "unit", "quantity", "product")
        tree = ttk.Treeview(self.window, columns=columns, show="headings", style=style, height=9)
        configure_kodkhoda_tree_rows(tree, theme_name)
        headings = {"warehouse": "انبار مبدأ", "mark": "علامت بار", "source": "محموله / سند ورود",
                    "unit": "واحد وزن", "quantity": "وزن نمونه", "product": "کالا"}
        for col in columns:
            tree.heading(col, text=headings[col], anchor="e")
            tree.column(col, width=130 if col not in ("source", "product") else 190,
                        minwidth=65, anchor="e", stretch=col in ("source", "product"))
        for line in record.get("lines", ()):
            tree.insert("", "end", values=(line.get("warehouse_name_snapshot") or record.get("warehouse_name_snapshot") or "—",
                format_public_cargo_mark_display(line.get("cargo_mark_snapshot") or ""),
                line.get("consignment_no_snapshot") or line.get("source_document_no_snapshot") or "—",
                line.get("entered_unit_name_snapshot") or line.get("base_unit_name_snapshot") or "",
                _qty_text(line.get("entered_quantity") or line.get("base_quantity")),
                line.get("product_name_snapshot") or ""))
        tree.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        build_kodkhoda_button(self.window, "بستن", self.window.destroy, font_family,
                              theme_name).pack(anchor="e", padx=10, pady=(0, 8))
        self.window.update_idletasks()
        fit_toplevel_to_screen(self.window, max(780, self.window.winfo_reqwidth()),
                               max(520, self.window.winfo_reqheight()), min_width=720,
                               min_height=450, margin_x=24, margin_y=50, resizable=True)
        enable_rtl_keyboard_navigation(self.window)
        self.window.grab_set()
