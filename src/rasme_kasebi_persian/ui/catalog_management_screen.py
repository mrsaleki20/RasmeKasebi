"""فرم‌های فشرده و راست‌چین مدیریت واحدها، گروه کالا، کالاها و انبارها."""
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog

from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_header, build_kodkhoda_section,
    configure_kodkhoda_treeview, configure_kodkhoda_tree_rows, insert_kodkhoda_row,
    configure_rtl_combobox, theme_colors, bind_mousewheel_scrolling,
    build_readonly_code_field, build_rtl_field_caption,
)
from rasme_shared_core.catalogs import (
    UNIT_DIMENSIONS, CONVERSION_MODES, CatalogValidationError,
)
from rasme_kasebi_persian.ui.search_trace_ui import attach_entry_trace
from rasme_kasebi_persian.ui.keyboard_focus import keep_keyboard_focus_on_click
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from rasme_shared_core.search_trace import trace
from rasme_shared_core.persian_text import (
    bind_persian_input, fold_search_text, normalize_persian_display, search_matches,
)
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen
from rasme_kasebi_persian.ui.persian_input import bind_persian_numeric_input


PAGE_CONFIG = {
    "واحدهای اندازه‌گیری": {
        "kind": "unit", "title": "مدیریت واحدهای اندازه‌گیری",
        "add": "افزودن واحد", "permission": "products.create",
    },
    "گروه کالاها": {
        "kind": "category", "title": "مدیریت گروه کالاها",
        "add": "افزودن گروه", "permission": "products.create",
    },
    "مدیریت کالاها": {
        "kind": "product", "title": "مدیریت کالاها",
        "add": "افزودن کالا", "permission": "products.create",
    },
    "انبارها": {
        "kind": "warehouse", "title": "مدیریت انبارها",
        "add": "افزودن انبار", "permission": "warehouses.manage",
    },
}


class CatalogManagementFrame(object):
    """فهرست و عملیات افزودن، ویرایش و غیرفعال‌سازی برای یک گروه اطلاعاتی."""

    def __init__(self, parent, service, page_name, actor_user_id, permissions,
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی"):
        if page_name not in PAGE_CONFIG:
            raise ValueError("صفحهٔ اطلاعات پایه شناخته‌شده نیست.")
        self.parent = parent
        self.root = parent.winfo_toplevel()
        self.service = service
        self.page_name = page_name
        self.config = PAGE_CONFIG[page_name]
        self.kind = self.config["kind"]
        self.actor_user_id = str(actor_user_id or "")
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.rows = []
        self._rows_cache = None
        self.selected_id = None
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._build()
        self.refresh()

    def _can_create(self):
        if self.kind == "warehouse":
            return "warehouses.manage" in self.permissions
        return "products.create" in self.permissions or "products.edit" in self.permissions

    def _can_edit(self):
        if self.kind == "warehouse":
            return "warehouses.manage" in self.permissions
        return "products.edit" in self.permissions or "products.create" in self.permissions

    def _title_columns(self):
        if self.kind == "unit":
            return ("status", "decimals", "dimension", "symbol", "name", "number"), {
                "status": "وضعیت", "decimals": "دقت اعشار", "dimension": "گروه",
                "symbol": "نماد", "name": "نام واحد", "number": "شماره",
            }, {"status": 80, "decimals": 85, "dimension": 110, "symbol": 90, "name": 280, "number": 65}
        if self.kind == "category":
            return ("status", "parent", "description", "name", "number"), {
                "status": "وضعیت", "parent": "گروه بالادستی", "description": "توضیحات",
                "name": "نام گروه", "number": "شماره",
            }, {"status": 80, "parent": 180, "description": 300, "name": 300, "number": 65}
        if self.kind == "product":
            return ("status", "base_unit", "category", "code", "name", "number"), {
                "status": "وضعیت", "base_unit": "واحد پایه", "category": "گروه کالا",
                "code": "کد کالا", "name": "نام کالا", "number": "شماره",
            }, {"status": 80, "base_unit": 120, "category": 160, "code": 100, "name": 320, "number": 65}
        return ("status", "address", "code", "name", "number"), {
            "status": "وضعیت", "address": "نشانی", "code": "کد انبار",
            "name": "نام انبار", "number": "شماره",
        }, {"status": 80, "address": 380, "code": 120, "name": 300, "number": 65}

    def _build(self):
        self.header = build_kodkhoda_header(
            self.frame, self.config["title"], self.font_family, self.theme_name,
            height=UI_METRICS["form_header_height"],
        )
        self._build_toolbar()
        self._build_filter()
        self._build_table()
        self._build_status()

    def _build_toolbar(self):
        section = build_kodkhoda_section(
            self.frame, "عملیات", self.font_family, self.theme_name, padx=6, pady=2,
        )
        body = section.content
        self.add_button = build_kodkhoda_button(
            body, self.config["add"], self.add_new, self.font_family,
            self.theme_name, primary=True,
        )
        self.add_button.pack(side="right", padx=3, pady=1)
        self.edit_button = build_kodkhoda_button(
            body, "ویرایش اطلاعات", self.edit_selected, self.font_family,
            self.theme_name,
        )
        self.edit_button.pack(side="right", padx=3, pady=1)
        self.deactivate_button = build_kodkhoda_button(
            body, "غیرفعال‌سازی", self.toggle_selected, self.font_family,
            self.theme_name,
        )
        self.deactivate_button.pack(side="right", padx=3, pady=1)
        self.history_button = build_kodkhoda_button(
            body, "سوابق تغییرات", self.show_history, self.font_family,
            self.theme_name,
        )
        self.history_button.pack(side="right", padx=3, pady=1)
        if not self._can_create():
            self.add_button.configure(state="disabled")
            self.edit_button.configure(state="disabled")
            self.deactivate_button.configure(state="disabled")

    def _build_filter(self):
        section = build_kodkhoda_section(
            self.frame, "جست‌وجو و پالایش", self.font_family,
            self.theme_name, padx=6, pady=2,
        )
        body = section.content
        body.grid_columnconfigure(0, weight=1)
        self.search_var = tk.StringVar(master=body, value="")
        self._search_trace_id = self.search_var.trace_add("write", self._schedule_search_refresh)
        self._search_refresh_job = None
        self.frame.bind("<Destroy>", self._on_frame_destroy, add="+")
        self.status_var = tk.StringVar(master=body, value="فعال")
        self.search_entry = ttk.Entry(
            body, textvariable=self.search_var, justify="right",
            font=(self.font_family, 9),
        )
        self.search_entry.grid(row=0, column=0, sticky="ew", padx=3, pady=2, ipady=2)
        keep_keyboard_focus_on_click(self.search_entry)
        # Search compares through fold_search_text, so the text is never
        # rewritten while the person types (normalized only on focus-out).
        bind_persian_input(self.search_entry, live=False)
        self.search_entry.bind("<KeyRelease>", self._on_search_key, add="+")
        attach_entry_trace(self.search_entry, "catalog", self.search_var,
                           lambda: len(self.tree.get_children()))
        self.search_entry.bind("<<Paste>>", self._on_search_edit_later, add="+")
        self.search_entry.bind("<<Cut>>", self._on_search_edit_later, add="+")
        self.search_entry.bind("<Down>", self._focus_table, add="+")
        self.search_entry.bind("<Escape>", self._clear_search, add="+")
        self.search_entry.bind("<Control-f>", self._focus_search, add="+")
        tk.Label(body, text="نام، کد یا نشانی", font=(self.font_family, 8, "bold"),
                 bg=self.colors["surface"], fg=self.colors["text"], anchor="e").grid(
            row=0, column=1, sticky="e", padx=3, pady=2
        )
        self.status_combo = ttk.Combobox(
            body, textvariable=self.status_var, values=("فعال", "غیرفعال", "همه"),
            state="readonly", justify="right", font=(self.font_family, 8), width=11,
        )
        self.status_combo.grid(row=0, column=2, sticky="ew", padx=3, pady=2, ipady=1)
        configure_rtl_combobox(self.status_combo, self.font_family, 8, self.theme_name, self.colors)
        tk.Label(body, text="وضعیت", font=(self.font_family, 8, "bold"),
                 bg=self.colors["surface"], fg=self.colors["text"], anchor="e").grid(
            row=0, column=3, sticky="e", padx=3, pady=2
        )
        self.search_entry.bind("<Return>", lambda _event: self.refresh())
        self.status_combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh(reload=False))
        self.search_button = build_kodkhoda_button(
            body, "جست‌وجو", self.refresh, self.font_family, self.theme_name, primary=True,
        )
        self.search_button.grid(row=0, column=4, padx=3, pady=1)
        self.clear_search_button = build_kodkhoda_button(
            body, "پاک‌کردن", self._clear_search, self.font_family, self.theme_name,
        )
        self.clear_search_button.grid(row=0, column=5, padx=3, pady=1)

    def _build_table(self):
        section = build_kodkhoda_section(
            self.frame, "فهرست اطلاعات ثبت‌شده", self.font_family,
            self.theme_name, padx=6, pady=2,
        )
        host = section.content
        host.pack(fill="both", expand=True, padx=1, pady=1)
        self.columns, self.headings, self.widths = self._title_columns()
        style_name, _ = configure_kodkhoda_treeview(
            self.root, self.font_family, self.theme_name,
            style_prefix="Catalog{}".format(self.kind.title()),
        )
        self.tree = ttk.Treeview(
            host, columns=self.columns, displaycolumns=self.columns,
            show="headings", style=style_name, height=13,
        )
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        for column in self.columns:
            self.tree.heading(column, text=self.headings[column], anchor="e")
            self.tree.column(column, width=self.widths[column], minwidth=50, anchor="e", stretch=True)
        scrollbar = ttk.Scrollbar(host, orient="vertical", command=self.tree.yview)
        scrollbar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.configure(yscrollcommand=scrollbar.set)
        bind_mousewheel_scrolling(self.tree, host, axis="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", lambda _event: self.edit_selected())
        self.tree.bind("<F2>", lambda _event: self.edit_selected())
        self.tree.bind("<Return>", lambda _event: self.edit_selected())
        self.tree.bind("<Control-f>", self._focus_search)
        self.empty_label = tk.Label(
            host, text="اطلاعاتی برای نمایش ثبت نشده است",
            font=(self.font_family, 8), bg=self.colors["surface"],
            fg=self.colors["muted"], anchor="center",
        )
        self.empty_label.place(relx=0.5, rely=0.5, anchor="center")

    def _build_status(self):
        self.status_var_label = tk.StringVar(value="")
        tk.Label(
            self.frame, textvariable=self.status_var_label, font=(self.font_family, 8),
            bg=self.colors["background"], fg=self.colors["muted"], anchor="e",
        ).pack(fill="x", padx=8, pady=(1, 3))

    def _on_select(self, _event=None):
        selected = self.tree.selection()
        self.selected_id = selected[0] if selected else None
        row = next((item for item in self.rows if item["id"] == self.selected_id), None)
        enabled = bool(row and self._can_edit())
        self.edit_button.configure(state="normal" if enabled else "disabled")
        self.deactivate_button.configure(state="normal" if enabled else "disabled")

    def _load_rows(self):
        """Load every record for the active master-data submenu."""
        if self.kind == "unit":
            return self.service.list_units(active_only=False)
        if self.kind == "category":
            return self.service.list_categories(active_only=False)
        if self.kind == "product":
            # Search consistently in Python so Persian/Arabic letter variants
            # and Persian/Arabic/Latin digits behave the same in every module.
            return self.service.list_products(active_only=False)
        return self.service.list_warehouses(active_only=False)

    @staticmethod
    def _fold_search_text(value):
        return fold_search_text(value)

    def _item_matches_search(self, item, needle):
        if not needle:
            return True
        return search_matches(
            needle,
            *[item.get(key) for key in (
                "name", "symbol", "code", "product_code", "description",
                "address", "parent_name", "dimension", "base_unit_name",
                "category_name", "unit_number", "category_number",
                "product_number", "warehouse_number",
            )]
        )

    # ---- keyboard-driven search (direct, no dependency on variable traces) ----
    _IGNORED_KEYS = frozenset((
        "Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next", "Tab",
        "ISO_Left_Tab", "Return", "KP_Enter", "Escape", "Shift_L", "Shift_R",
        "Control_L", "Control_R", "Alt_L", "Alt_R", "Caps_Lock", "Num_Lock",
        "F1", "F2", "F3", "F4", "F5",
    ))

    def _cancel_pending_search(self):
        if self._search_refresh_job is not None:
            try:
                self.root.after_cancel(self._search_refresh_job)
            except tk.TclError:
                pass
            self._search_refresh_job = None

    def _on_search_key(self, event=None):
        if getattr(event, "keysym", "") in self._IGNORED_KEYS:
            return None
        self._cancel_pending_search()
        self.refresh(reload=False)
        return None

    def _on_search_edit_later(self, _event=None):
        try:
            self.root.after_idle(self._on_search_key)
        except tk.TclError:
            pass

    def _clear_search(self, _event=None):
        self.search_var.set("")
        self._cancel_pending_search()
        self.refresh(reload=False)
        self.search_entry.focus_set()
        return "break"

    def _focus_search(self, _event=None):
        self.search_entry.focus_set()
        self.search_entry.selection_range(0, "end")
        return "break"

    def _focus_table(self, _event=None):
        children = self.tree.get_children()
        if children:
            self.tree.focus_set()
            self.tree.selection_set(children[0])
            self.tree.focus(children[0])
        return "break"

    def _schedule_search_refresh(self, *_args):
        """Debounce a live filter refresh after typing or pasting text."""
        if self._search_refresh_job is not None:
            try:
                self.root.after_cancel(self._search_refresh_job)
            except tk.TclError:
                pass
        try:
            self._search_refresh_job = self.root.after(150, self._run_scheduled_search_refresh)
        except tk.TclError:
            self._search_refresh_job = None

    def _run_scheduled_search_refresh(self):
        self._search_refresh_job = None
        try:
            if self.frame.winfo_exists():
                self.refresh(reload=False)
        except tk.TclError:
            pass

    def _on_frame_destroy(self, event=None):
        if event is not None and getattr(event, "widget", None) is not self.frame:
            return
        self.dispose()

    def dispose(self):
        """Release pending callbacks and the StringVar trace on page exit."""
        if self._search_refresh_job is not None:
            try:
                self.root.after_cancel(self._search_refresh_job)
            except tk.TclError:
                pass
            self._search_refresh_job = None
        trace_id = getattr(self, "_search_trace_id", None)
        if trace_id:
            try:
                self.search_var.trace_remove("write", trace_id)
            except (tk.TclError, AttributeError):
                pass
            self._search_trace_id = None

    def _row_values(self, item, index):
        status = "فعال" if item.get("is_active", 1) else "غیرفعال"
        number = _fa(item.get({"unit": "unit_number", "category": "category_number", "product": "product_number", "warehouse": "warehouse_number"}[self.kind], index))
        if self.kind == "unit":
            return (status, _fa(item.get("decimal_places", "")), item.get("dimension", ""), item.get("symbol", ""), item.get("name", ""), number)
        if self.kind == "category":
            return (status, item.get("parent_name") or "", item.get("description", ""), item.get("name", ""), number)
        if self.kind == "product":
            return (status, item.get("base_unit_name", ""), item.get("category_name") or "", _fa(item.get("product_code", "")), item.get("name", ""), number)
        return (status, item.get("address", ""), _fa(item.get("code", "")), item.get("name", ""), number)

    def refresh(self, reload=True):
        """Re-apply search/status filters. ``reload`` re-reads the database;
        typing uses the cached rows so each keystroke stays instant."""
        try:
            if reload or self._rows_cache is None:
                self._rows_cache = self._load_rows()
            all_items = self._rows_cache
            needle = self._fold_search_text(self.search_var.get())
            status_filter = self.status_var.get()
            filtered = []
            for item in all_items:
                is_active = bool(item.get("is_active", 1))
                if status_filter == "فعال" and not is_active:
                    continue
                if status_filter == "غیرفعال" and is_active:
                    continue
                if not self._item_matches_search(item, needle):
                    continue
                filtered.append(item)
            self.rows = filtered
            trace("[catalog] refresh reload={} needle={!r} status={!r} all={} shown={}".format(
                reload, needle, status_filter, len(all_items), len(filtered)))
            self.tree.delete(*self.tree.get_children())
            for index, item in enumerate(filtered, start=1):
                insert_kodkhoda_row(self.tree, "", "end", iid=item["id"], values=self._row_values(item, index))
            if filtered:
                self.empty_label.place_forget()
            else:
                self.empty_label.configure(
                    text="موردی با این عبارت جست‌وجو پیدا نشد." if needle else "اطلاعاتی برای نمایش ثبت نشده است"
                )
                self.empty_label.place(relx=0.5, rely=0.5, anchor="center")
            self.status_var_label.set("تعداد موارد: {}".format(_fa(len(filtered))))
            self.selected_id = None
            self.edit_button.configure(state="disabled")
            self.deactivate_button.configure(state="disabled")
            return filtered
        except Exception as exc:
            import traceback
            trace("[catalog] refresh ERROR " + traceback.format_exc())
            messagebox.showerror("خطا", str(exc), parent=self.root)
            return []

    def add_new(self):
        if not self._can_create():
            messagebox.showwarning("دسترسی نداشتن", "مجوز افزودن اطلاعات برای حساب شما فعال نیست.", parent=self.root)
            return
        CatalogEditorDialog(self, None)

    def edit_selected(self):
        if not self.selected_id:
            messagebox.showinfo("انتخاب اطلاعات", "ابتدا یک ردیف از فهرست را انتخاب کنید.", parent=self.root)
            return
        if not self._can_edit():
            return
        row = next((item for item in self.rows if item["id"] == self.selected_id), None)
        if row:
            if self.kind == "product":
                full = self.service.get_product(self.selected_id) or row
                full.update({key: row.get(key) for key in ("category_name", "base_unit_name")})
                row = full
            CatalogEditorDialog(self, row)

    def toggle_selected(self):
        if not self.selected_id:
            return
        item = next((item for item in self.rows if item["id"] == self.selected_id), None)
        if not item:
            return
        active = not bool(item.get("is_active", 1))
        title = "فعال‌سازی" if active else "غیرفعال‌سازی"
        if not ask_yes_no(title, "از انجام این تغییر مطمئن هستید؟", parent=self.root):
            return
        try:
            fn = {
                "unit": self.service.set_unit_active,
                "category": self.service.set_category_active,
                "product": self.service.set_product_active,
                "warehouse": self.service.set_warehouse_active,
            }[self.kind]
            fn(self.selected_id, active, self.actor_user_id)
            self.refresh()
        except CatalogValidationError as exc:
            messagebox.showwarning("امکان انجام عملیات نیست", str(exc), parent=self.root)

    def show_history(self):
        if not self.selected_id:
            messagebox.showinfo("سوابق تغییرات", "ابتدا یک مورد را انتخاب کنید.", parent=self.root)
            return
        entity = {"unit": "unit", "category": "category", "product": "product", "warehouse": "warehouse"}[self.kind]
        records = self.service.audit_for(entity, self.selected_id)
        lines = []
        for record in records:
            details = record.get("details_json") or "{}"
            lines.append("{}  |  {}".format(record.get("occurred_at", ""), record.get("event_type", "")))
        messagebox.showinfo("سوابق تغییرات", "\n".join(lines) if lines else "سابقه‌ای ثبت نشده است.", parent=self.root)


class CatalogEditorDialog(object):
    """فرم کوچک و وسط‌چین افزودن یا ویرایش رکورد."""
    def __init__(self, owner, current):
        self.owner = owner
        self.service = owner.service
        self.kind = owner.kind
        self.current = current or {}
        self.is_edit = bool(current)
        self.parent = owner.root
        self.colors = owner.colors
        self.font_family = owner.font_family
        self.window = tk.Toplevel(owner.root)
        self.window.catalog_editor = self
        title = ("ویرایش " if self.is_edit else "افزودن ") + {
            "unit": "واحد اندازه‌گیری", "category": "گروه کالا",
            "product": "کالا", "warehouse": "انبار",
        }[self.kind]
        self.window.title(title)
        self.window.configure(bg=self.colors["background"])
        self.window.transient(owner.root)
        self.window.grab_set()
        width, height = (640, 470)
        if self.kind == "product":
            width, height = 900, 650
        elif self.kind == "category":
            width, height = 660, 460
        elif self.kind == "warehouse":
            width, height = 680, 500
        self._center(width, height)
        self.window.resizable(self.kind in ("product", "warehouse"), self.kind in ("product", "warehouse"))
        self.vars = {}
        self.reserved_code = ""
        if not self.is_edit and self.kind in ("product", "warehouse"):
            number_type = "product" if self.kind == "product" else "warehouse"
            self.reserved_code = self.service.numbering.next_number(number_type)
        self._build(title)
        fit_toplevel_to_screen(self.window, width, height, min_width=560, min_height=420)

    def _center(self, width, height):
        min_width = 600 if self.kind == "warehouse" else 760 if self.kind == "product" else 480
        min_height = 430 if self.kind == "warehouse" else 560 if self.kind == "product" else 320
        fit_toplevel_to_screen(
            self.window, width, height, min_width=min_width,
            min_height=min_height, margin_x=48, margin_y=100,
        )

    def _field(self, parent, key, label, row, column=0, colspan=1, width=36):
        block = tk.Frame(parent, bg=self.colors["surface"])
        block.grid(row=row, column=column, columnspan=colspan, sticky="ew", padx=5, pady=3)
        block.grid_columnconfigure(0, weight=1)
        build_rtl_field_caption(block, label, self.font_family, 8,
                                self.colors["surface"], self.colors["text"]).pack(anchor="e", pady=(0, 1))
        var = tk.StringVar(value=str(self.current.get(key, "۳" if key == "decimal_places" else "")))
        entry = tk.Entry(block, textvariable=var, font=(self.font_family, 9), justify="right",
                         relief="solid", bd=1, bg=self.colors["input"], fg=self.colors["text"], width=width)
        entry.pack(fill="x", ipady=2)
        bind_persian_input(entry)
        if key in ("decimal_places", "weight_to_kg_factor"):
            bind_persian_numeric_input(entry)
        self.vars[key] = var
        self._field_widgets = getattr(self, "_field_widgets", {})
        self._field_widgets[key] = entry
        return block

    def _combo(self, parent, key, label, options, row, column=0, colspan=1, selected_value=None):
        block = tk.Frame(parent, bg=self.colors["surface"])
        block.grid(row=row, column=column, columnspan=colspan, sticky="ew", padx=5, pady=3)
        block.grid_columnconfigure(0, weight=1)
        build_rtl_field_caption(block, label, self.font_family, 8,
                                self.colors["surface"], self.colors["text"]).pack(anchor="e", pady=(0, 1))
        labels = [item[0] for item in options]
        val = selected_value
        if val is None:
            val = self.current.get(key, "")
        var = tk.StringVar(value=val or "")
        combo = ttk.Combobox(block, textvariable=var, values=labels, state="readonly",
                             justify="right", font=(self.font_family, 8))
        combo.pack(fill="x", ipady=1)
        configure_rtl_combobox(combo, self.font_family, 8, self.owner.theme_name, self.colors)
        self.vars[key] = var
        self._combo_maps = getattr(self, "_combo_maps", {})
        self._combo_maps[key] = {label: item[1] for label, item in zip(labels, options)}
        return block

    def _build(self, title):
        self.window.grid_columnconfigure(0, weight=1)
        header = build_kodkhoda_header(self.window, title, self.font_family, self.owner.theme_name, height=72)
        # نوار عملیات زیر عنوان قرار می‌گیرد؛ فرم طولانی زیر آن اسکرول می‌شود.
        self.action_bar = tk.Frame(self.window, bg=self.colors["background"], height=44)
        self.action_bar.pack(fill="x", padx=8, pady=(1, 2))
        self.action_bar.pack_propagate(False)
        self.save_button = build_kodkhoda_button(
            self.action_bar, "ذخیره", self._save, self.font_family, self.owner.theme_name, primary=True)
        self.save_button.pack(side="right", padx=3, pady=2)
        self.back_button = build_kodkhoda_button(
            self.action_bar, "بازگشت", self.window.destroy, self.font_family, self.owner.theme_name)
        self.back_button.pack(side="right", padx=3, pady=2)
        # محتوای فرم در فضای اسکرول‌پذیر قرار می‌گیرد.
        body_shell = tk.Frame(
            self.window, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
        )
        body_shell.pack(fill="both", expand=True, padx=8, pady=4)
        self.body_shell = body_shell
        body_shell.grid_rowconfigure(0, weight=1)
        body_shell.grid_columnconfigure(0, weight=1)
        body_canvas = tk.Canvas(
            body_shell, bg=self.colors["surface"], highlightthickness=0,
            bd=0, yscrollincrement=24,
        )
        body_scrollbar = ttk.Scrollbar(
            body_shell, orient="vertical", command=body_canvas.yview,
        )
        self.body_canvas = body_canvas
        self.body_scrollbar = body_scrollbar
        body_canvas.configure(yscrollcommand=body_scrollbar.set)
        body_canvas.grid(row=0, column=0, sticky="nsew")
        body_scrollbar.grid(row=0, column=1, sticky="ns")
        body = tk.Frame(body_canvas, bg=self.colors["surface"])
        body_window_id = body_canvas.create_window((0, 0), window=body, anchor="nw")
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=1)

        def _update_body_scrollregion(_event=None):
            body_canvas.configure(scrollregion=body_canvas.bbox("all"))

        def _fit_body_width(event):
            body_canvas.itemconfigure(body_window_id, width=event.width)

        body.bind("<Configure>", _update_body_scrollregion)
        body_canvas.bind("<Configure>", _fit_body_width)
        row = 0
        if self.kind == "unit":
            self._field(body, "name", "نام واحد *", row, 0)
            self._field(body, "symbol", "نماد اختیاری", row, 1); row += 1
            dimension_block = self._combo(body, "dimension", "گروه واحد *", [(x, x) for x in UNIT_DIMENSIONS], row, 0)
            self._field(body, "decimal_places", "تعداد رقم اعشار (۰ تا ۶)", row, 1); row += 1
            factor_block = self._field(body, "weight_to_kg_factor", "ضریب این واحد به کیلوگرم (برای واحد وزن)", row, 0, 2)
            factor_entry = self._field_widgets.get("weight_to_kg_factor")
            dimension_var = self.vars.get("dimension")

            def update_weight_factor_state(*_args):
                is_weight = bool(dimension_var and dimension_var.get() == "وزن")
                if factor_entry:
                    factor_entry.configure(state="normal" if is_weight else "disabled")
                if not is_weight and "weight_to_kg_factor" in self.vars:
                    self.vars["weight_to_kg_factor"].set("")

            if dimension_var:
                dimension_var.trace_add("write", update_weight_factor_state)
            update_weight_factor_state()
            tk.Label(factor_block, text="برای گرم، کیلوگرم و تن خودکار است؛ برای واحد سفارشی مقدار معادل هر واحد به کیلوگرم را وارد کنید.",
                     font=(self.font_family, 7), bg=self.colors["surface"], fg=self.colors["muted"],
                     anchor="e", justify="right").pack(fill="x", pady=(1, 0))
        elif self.kind == "category":
            categories = [("بدون گروه بالادستی", "")] + [(x["name"], x["id"]) for x in self.service.list_categories() if x["id"] != self.current.get("id")]
            self._field(body, "name", "نام گروه *", row, 0)
            self._combo(body, "parent_name", "گروه بالادستی", categories, row, 1,
                        selected_value=self.current.get("parent_name", "بدون گروه بالادستی")); row += 1
            self._text_field(body, "description", "توضیحات", row, 0, 2); row += 1
        elif self.kind == "warehouse":
            self._field(body, "name", "نام انبار *", row, 0)
            code_value = self.current.get("code") or self.reserved_code
            build_readonly_code_field(
                body, "کد انبار (تولید خودکار)", code_value,
                self.font_family, self.owner.theme_name,
            ).grid(row=row, column=1, sticky="ew", padx=5, pady=3)
            row += 1
            self._text_field(body, "address", "نشانی", row, 0, 2); row += 1
            self._text_field(body, "description", "توضیحات", row, 0, 2); row += 1
        else:
            categories = [(x["name"], x["id"]) for x in self.service.list_categories()]
            units = [(x["name"], x["id"]) for x in self.service.list_units()]
            self._field(body, "name", "نام کالا *", row, 0)
            code_value = self.current.get("product_code") or self.reserved_code
            build_readonly_code_field(
                body, "کد کالا (تولید خودکار)", code_value,
                self.font_family, self.owner.theme_name,
            ).grid(row=row, column=1, sticky="ew", padx=5, pady=3)
            row += 1
            self._combo(body, "category_name", "گروه کالا", [("بدون گروه", "")] + categories, row, 0,
                        selected_value=self.current.get("category_name", "بدون گروه"))
            self._combo(body, "base_unit_name", "واحد پایه موجودی *", units, row, 1,
                        selected_value=self.current.get("base_unit_name", ""))
            self.vars["base_unit_name"].trace_add("write", self._refresh_product_base_dimension)
            row += 1
            base_unit_id = str(self.current.get("base_unit_id") or "")
            if not base_unit_id:
                base_unit_id = next((unit_id for unit_name, unit_id in units
                                     if unit_name == self.current.get("base_unit_name")), "")
            base_unit_record = self.service.get_unit(base_unit_id) if base_unit_id else None
            self._product_base_dimension = (base_unit_record or {}).get("dimension", "")
            self._text_field(body, "description", "توضیحات", row, 0, 2); row += 1
            self._build_product_units(body, row, units); row += 1
            self._build_product_packages(body, row, units); row += 1

    def _build_product_packages(self, parent, row, units):
        shell = tk.Frame(parent, bg=self.colors["surface"],
                         highlightbackground=self.colors["border"], highlightthickness=1)
        shell.grid(row=row, column=0, columnspan=2, sticky="ew", padx=4, pady=3)
        tk.Label(shell, text="بسته‌بندی‌های آمادهٔ خرید و فروش این کالا",
                 font=(self.font_family, 8, "bold"), bg=self.colors["accent_soft"],
                 fg=self.colors["navy"], anchor="e").pack(fill="x", padx=1, pady=1, ipady=2)
        tk.Label(shell, text="نوع ظرف، مقدار محتویات و واحد آن را یک‌بار تعریف کنید؛ در فاکتور فقط بسته‌بندی و تعداد انتخاب می‌شود.",
                 font=(self.font_family, 7), bg=self.colors["surface"], fg=self.colors["muted"],
                 anchor="e", justify="right").pack(fill="x", padx=6, pady=(3, 4))
        self.package_options = {"خرید": [], "فروش": []}
        self.package_type_records = list(self.service.list_packaging_types(active_only=True))
        self.package_type_labels = [item["name"] for item in self.package_type_records]
        self.package_type_map = {item["name"]: item["id"] for item in self.package_type_records}
        self.package_unit_names = [item[0] for item in units]
        self.package_unit_map = {item[0]: item[1] for item in units}
        self.package_units = list(units)
        row_host = tk.Frame(shell, bg=self.colors["surface"])
        row_host.pack(fill="x", padx=4, pady=3)
        row_host.grid_columnconfigure(0, weight=1)
        row_host.grid_columnconfigure(1, weight=1)
        for col, flow in ((1, "خرید"), (0, "فروش")):
            panel = tk.LabelFrame(row_host, text="بسته‌بندی‌های {}".format(flow),
                                  bg=self.colors["surface"], fg=self.colors["text"],
                                  font=(self.font_family, 8, "bold"), bd=1, relief="solid", labelanchor="ne")
            panel.grid(row=0, column=col, sticky="nsew", padx=3, pady=2)
            host = tk.Frame(panel, bg=self.colors["surface"])
            host.pack(fill="x", padx=3, pady=3)
            setattr(self, "{}_packages_host".format(flow), host)
            for item in self.current.get("packages", []):
                if item.get("flow_type") == flow and item.get("is_active", 1) and item.get("type_is_active", 1):
                    self._add_package_option(flow, item)
            button = build_kodkhoda_button(
                panel, "افزودن بسته‌بندی", lambda selected_flow=flow: self._add_package_option(selected_flow),
                self.font_family, self.owner.theme_name,
            )
            button.pack(anchor="e", padx=3, pady=(0, 3))
        type_actions = tk.Frame(shell, bg=self.colors["surface"])
        type_actions.pack(fill="x", padx=4, pady=(0, 4))
        build_kodkhoda_button(
            type_actions, "افزودن نوع ظرف جدید", self._add_packaging_type,
            self.font_family, self.owner.theme_name,
        ).pack(side="right", padx=3)

    def _add_packaging_type(self):
        name = simpledialog.askstring("نوع بسته‌بندی جدید", "نام نوع بسته‌بندی را وارد کنید", parent=self.window)
        if name is None:
            return
        try:
            created = self.service.create_packaging_type(name, self.owner.actor_user_id)
            self.package_type_records = list(self.service.list_packaging_types(active_only=True))
            self.package_type_labels = [item["name"] for item in self.package_type_records]
            self.package_type_map = {item["name"]: item["id"] for item in self.package_type_records}
            # Refresh choices without changing existing package rows. A new
            # type is globally available but must not silently rewrite any
            # package definition the user has already configured.
            for options in self.package_options.values():
                for option in options:
                    current_value = option["type_var"].get()
                    option["type_combo"].configure(values=self.package_type_labels)
                    if current_value:
                        option["type_var"].set(current_value)
        except Exception as exc:
            messagebox.showwarning("نوع بسته‌بندی", str(exc), parent=self.window)

    def _add_package_option(self, flow, current=None):
        parent = getattr(self, "{}_packages_host".format(flow), None)
        if parent is None:
            return
        row = tk.Frame(parent, bg=self.colors["surface"])
        row.pack(fill="x", pady=2)
        type_name = next((item["name"] for item in self.package_type_records
                          if item["id"] == (current or {}).get("packaging_type_id")), "")
        type_var = tk.StringVar(value=type_name)
        type_combo = ttk.Combobox(row, textvariable=type_var, values=self.package_type_labels,
                                  state="readonly", justify="right", width=11, font=(self.font_family, 8))
        type_combo.pack(side="right", padx=2)
        configure_rtl_combobox(type_combo, self.font_family, 8, self.owner.theme_name, self.colors)
        quantity_var = tk.StringVar(value=str((current or {}).get("content_quantity") or ""))
        quantity_entry = tk.Entry(row, textvariable=quantity_var, justify="right", width=8,
                                  font=(self.font_family, 8), relief="solid", bd=1,
                                  bg=self.colors["input"], fg=self.colors["text"])
        quantity_entry.pack(side="right", padx=2, ipady=1)
        bind_persian_input(quantity_entry)
        bind_persian_numeric_input(quantity_entry)
        unit_name = next((name for name, uid in self.package_units
                          if uid == (current or {}).get("content_unit_id")), "")
        unit_var = tk.StringVar(value=unit_name)
        unit_combo = ttk.Combobox(row, textvariable=unit_var, values=self.package_unit_names,
                                  state="readonly", justify="right", width=9, font=(self.font_family, 8))
        unit_combo.pack(side="right", padx=2)
        configure_rtl_combobox(unit_combo, self.font_family, 8, self.owner.theme_name, self.colors)
        preview_var = tk.StringVar(value=(current or {}).get("package_name", ""))
        tk.Label(row, textvariable=preview_var, bg=self.colors["surface"], fg=self.colors["muted"],
                 font=(self.font_family, 7), anchor="e", width=16).pack(side="right", padx=2)
        def update_preview(*_args):
            type_label = type_var.get().strip()
            qty = normalize_persian_display(quantity_var.get().strip())
            unit_label = unit_var.get().strip()
            if type_label and qty and unit_label:
                preview_var.set("{} {} {}".format(type_label, qty, unit_label))
            elif type_label:
                preview_var.set(type_label)
            else:
                preview_var.set("")
        type_var.trace_add("write", update_preview)
        quantity_var.trace_add("write", update_preview)
        unit_var.trace_add("write", update_preview)
        remove = build_kodkhoda_button(row, "حذف", lambda: self._remove_package_option(flow, row),
                                       self.font_family, self.owner.theme_name)
        remove.pack(side="left", padx=2)
        self.package_options[flow].append({
            "row": row, "id": (current or {}).get("id", ""), "type_var": type_var,
            "type_combo": type_combo, "quantity_var": quantity_var, "unit_var": unit_var,
            "preview_var": preview_var, "flow_type": flow,
        })
        update_preview()

    def _remove_package_option(self, flow, row):
        row.destroy()
        self.package_options[flow] = [item for item in self.package_options[flow] if item["row"] is not row]

    def _collect_package_options(self):
        result = []
        for flow in ("خرید", "فروش"):
            for item in self.package_options.get(flow, []):
                type_id = self.package_type_map.get(item["type_var"].get())
                unit_id = self.package_unit_map.get(item["unit_var"].get())
                if not type_id or not unit_id or not item["quantity_var"].get().strip():
                    raise CatalogValidationError("در هر ردیف بسته‌بندی، نوع ظرف، مقدار محتویات و واحد را کامل کنید.")
                result.append({
                    "id": item.get("id") or "", "flow_type": flow,
                    "packaging_type_id": type_id, "content_quantity": item["quantity_var"].get(),
                    "content_unit_id": unit_id, "package_name": item["preview_var"].get(),
                })
        return result

    def _refresh_product_base_dimension(self, *_args):
        if self.kind != "product":
            return
        base_name = self.vars.get("base_unit_name").get() if self.vars.get("base_unit_name") else ""
        base_id = getattr(self, "_combo_maps", {}).get("base_unit_name", {}).get(base_name)
        base_unit = self.service.get_unit(base_id) if base_id else None
        self._product_base_dimension = (base_unit or {}).get("dimension", "")
        # Package quantity and the actual measured weight are independent in
        # every purchase/sales document. Product packaging settings do not
        # enable or disable the weight input.

    def _text_field(self, parent, key, label, row, column=0, colspan=1):
        block = tk.Frame(parent, bg=self.colors["surface"])
        block.grid(row=row, column=column, columnspan=colspan, sticky="ew", padx=5, pady=3)
        block.grid_columnconfigure(0, weight=1)
        build_rtl_field_caption(block, label, self.font_family, 8,
                                self.colors["surface"], self.colors["text"]).pack(anchor="e", pady=(0, 1))
        text = tk.Text(block, height=2, wrap="word", font=(self.font_family, 8),
                       bg=self.colors["input"], fg=self.colors["text"], relief="solid", bd=1)
        text.pack(fill="x", ipady=1)
        text.insert("1.0", self.current.get(key, ""))
        self.vars[key] = text
        return block

    def _build_product_units(self, parent, row, units):
        shell = tk.Frame(parent, bg=self.colors["surface"],
                         highlightbackground=self.colors["border"], highlightthickness=1)
        shell.grid(row=row, column=0, columnspan=2, sticky="ew", padx=4, pady=2)
        tk.Label(shell, text="واحدهای ورود و فروش این کالا", font=(self.font_family, 8, "bold"),
                 bg=self.colors["accent_soft"], fg=self.colors["navy"], anchor="e").pack(fill="x", padx=1, pady=1, ipady=2)
        self.unit_options = []
        self.unit_options_host = tk.Frame(shell, bg=self.colors["surface"])
        self.unit_options_host.pack(fill="x", padx=5, pady=3)
        tk.Label(self.unit_options_host,
                 text=("ضریب ثابت: هر واحد همیشه همین مقدار از واحد پایه است. "
                       "ضریب متغیر: مقدار واقعی واحد پایه باید در هر فاکتور خرید یا فروش ثبت شود. "
                       "وزن واقعی نیز ورودی جداگانه‌ای برای قیمت‌گذاری و حمل است. "
                       "برای ارسال نمونهٔ وزنی کالای غیر وزنی، نسبت ثابت گرم یا کیلوگرم به واحد پایه را تعریف کنید."),
                 font=(self.font_family, 7), bg=self.colors["surface"], fg=self.colors["muted"],
                 anchor="e", justify="right", wraplength=760).pack(fill="x", pady=(0, 3))

        list_host = tk.Frame(self.unit_options_host, bg=self.colors["surface"])
        list_host.pack(fill="x")
        self.unit_options_canvas = tk.Canvas(
            list_host, height=104, bg=self.colors["surface"],
            highlightthickness=0, bd=0,
        )
        self.unit_options_scrollbar = ttk.Scrollbar(
            list_host, orient="vertical", command=self.unit_options_canvas.yview,
        )
        self.unit_options_canvas.configure(yscrollcommand=self.unit_options_scrollbar.set)
        self.unit_options_canvas.pack(side="left", fill="x", expand=True)
        self.unit_options_inner = tk.Frame(self.unit_options_canvas, bg=self.colors["surface"])
        self._unit_options_window = self.unit_options_canvas.create_window(
            (0, 0), window=self.unit_options_inner, anchor="nw",
        )
        self.unit_options_inner.bind(
            "<Configure>", lambda _event: self.unit_options_canvas.configure(
                scrollregion=self.unit_options_canvas.bbox("all")
            ),
        )
        self.unit_options_canvas.bind(
            "<Configure>", lambda event: self.unit_options_canvas.itemconfigure(
                self._unit_options_window, width=event.width
            ),
        )
        bind_mousewheel_scrolling(self.unit_options_canvas, list_host, axis="y")
        for item in self.current.get("units", []):
            if item.get("unit_id") != self.current.get("base_unit_id"):
                self._add_unit_option(units, item)
        self.add_unit_option_button = build_kodkhoda_button(
            self.unit_options_host, "افزودن واحد دیگر", lambda: self._add_unit_option(units),
            self.font_family, self.owner.theme_name,
        )
        self.add_unit_option_button.pack(anchor="e", padx=2, pady=2)
        self._available_units = units
        self._refresh_unit_scrollbar()

    def _add_unit_option(self, units, current=None):
        row = tk.Frame(self.unit_options_inner, bg=self.colors["surface"])
        row.pack(fill="x", pady=2)
        unit_names = [x[0] for x in units]
        unit_map = {x[0]: x[1] for x in units}
        unit_name = next((name for name, uid in units if uid == (current or {}).get("unit_id")), "")
        unit_var = tk.StringVar(value=unit_name)
        unit_combo = ttk.Combobox(row, textvariable=unit_var, values=unit_names,
                                  state="readonly", justify="right", width=16,
                                  font=(self.font_family, 8))
        unit_combo.pack(side="right", padx=3)
        configure_rtl_combobox(unit_combo, self.font_family, 8, self.owner.theme_name, self.colors)
        mode_var = tk.StringVar(value=(current or {}).get("conversion_mode", "متغیر"))
        mode_combo = ttk.Combobox(row, textvariable=mode_var, values=CONVERSION_MODES,
                                  state="readonly", justify="right", width=10,
                                  font=(self.font_family, 8))
        mode_combo.pack(side="right", padx=3)
        configure_rtl_combobox(mode_combo, self.font_family, 8, self.owner.theme_name, self.colors)
        factor_var = tk.StringVar(value=str((current or {}).get("factor_to_base") or ""))
        factor = tk.Entry(row, textvariable=factor_var, justify="right", width=12,
                          font=(self.font_family, 8), relief="solid", bd=1)
        factor.pack(side="right", padx=3, ipady=1)
        bind_persian_input(factor)
        bind_persian_numeric_input(factor)
        purchase_var = tk.BooleanVar(value=bool((current or {}).get("is_purchase_unit", 0)))
        sale_var = tk.BooleanVar(value=bool((current or {}).get("is_sales_unit", 0)))
        purchase_check_row, _purchase_check, _purchase_label = build_rtl_checkbox(
            row, "واحد ورود", purchase_var, self.font_family, bg=self.colors["surface"],
            fg=self.colors["text"], selectcolor=self.colors["accent_soft"], font_size=8, padx=2,
        )
        purchase_check_row.pack(side="right", padx=3)
        sale_check_row, _sale_check, _sale_label = build_rtl_checkbox(
            row, "واحد فروش", sale_var, self.font_family, bg=self.colors["surface"],
            fg=self.colors["text"], selectcolor=self.colors["accent_soft"], font_size=8, padx=2,
        )
        sale_check_row.pack(side="right", padx=3)
        def update_factor(*_args):
            factor.configure(state="normal" if mode_var.get() == "ثابت" else "disabled")
        mode_var.trace_add("write", update_factor)
        update_factor()
        remove = build_kodkhoda_button(row, "حذف", lambda: self._remove_unit_option(row), self.font_family, self.owner.theme_name)
        remove.pack(side="left", padx=3)
        self.unit_options.append({"row": row, "unit_var": unit_var, "unit_map": unit_map,
                                  "mode_var": mode_var, "factor_var": factor_var,
                                  "purchase_var": purchase_var, "sale_var": sale_var})
        self._refresh_unit_scrollbar()

    def _refresh_unit_scrollbar(self):
        if not hasattr(self, "unit_options_scrollbar"):
            return
        self.window.update_idletasks()
        self.unit_options_canvas.configure(scrollregion=self.unit_options_canvas.bbox("all"))
        # Keep two rows visible without scrolling; show the scrollbar once the
        # user adds a third or more conversion rows.
        if len(self.unit_options) > 2:
            if not self.unit_options_scrollbar.winfo_ismapped():
                self.unit_options_scrollbar.pack(side="right", fill="y")
        else:
            self.unit_options_scrollbar.pack_forget()
        self.unit_options_canvas.yview_moveto(1.0)

    def _remove_unit_option(self, row):
        row.destroy()
        self.unit_options = [item for item in self.unit_options if item["row"] is not row]
        self._refresh_unit_scrollbar()

    def _save(self):
        created_record = None
        try:
            data = {}
            for key, var in self.vars.items():
                data[key] = var.get("1.0", "end-1c") if isinstance(var, tk.Text) else var.get()
            if self.kind == "unit":
                payload = data
                if self.is_edit:
                    self.service.update_unit(self.current["id"], payload, self.owner.actor_user_id)
                else:
                    created_record = self.service.create_unit(payload, self.owner.actor_user_id)
            elif self.kind == "category":
                parent_name = data.pop("parent_name", "بدون گروه بالادستی")
                data["parent_id"] = getattr(self, "_combo_maps", {}).get("parent_name", {}).get(parent_name) or None
                if self.is_edit:
                    self.service.update_category(self.current["id"], data, self.owner.actor_user_id)
                else:
                    created_record = self.service.create_category(data, self.owner.actor_user_id)
            elif self.kind == "warehouse":
                if self.is_edit:
                    self.service.update_warehouse(self.current["id"], data, self.owner.actor_user_id)
                else:
                    created_record = self.service.create_warehouse(data, self.owner.actor_user_id, reserved_code=self.reserved_code)
            else:
                category_name = data.pop("category_name", "بدون گروه")
                base_name = data.pop("base_unit_name", "")
                maps = getattr(self, "_combo_maps", {})
                data["category_id"] = maps.get("category_name", {}).get(category_name) or None
                data["base_unit_id"] = maps.get("base_unit_name", {}).get(base_name)
                options = []
                if data["base_unit_id"]:
                    options.append({"unit_id": data["base_unit_id"], "conversion_mode": "ثابت", "factor_to_base": "1", "is_purchase_unit": 1, "is_sales_unit": 1})
                for option in self.unit_options:
                    unit_id = option["unit_map"].get(option["unit_var"].get())
                    if not unit_id:
                        continue
                    options.append({"unit_id": unit_id, "conversion_mode": option["mode_var"].get(),
                                    "factor_to_base": option["factor_var"].get(),
                                    "is_purchase_unit": option["purchase_var"].get(),
                                    "is_sales_unit": option["sale_var"].get()})
                data["units"] = options
                data["packages"] = self._collect_package_options()
                if self.is_edit:
                    self.service.update_product(self.current["id"], data, self.owner.actor_user_id)
                else:
                    created_record = self.service.create_product(data, self.owner.actor_user_id, reserved_code=self.reserved_code)
            self.owner.refresh()
            self.window.destroy()
            on_created = getattr(self.owner, "on_created", None)
            if created_record and on_created:
                on_created(created_record)
        except CatalogValidationError as exc:
            messagebox.showwarning("بررسی اطلاعات", str(exc), parent=self.window)
        except Exception as exc:
            messagebox.showerror("خطا", str(exc), parent=self.window)


def _fa(value):
    from rasme_kasebi_persian.core.jalali import to_persian_digits
    return to_persian_digits(str(value or ""))
