"""Reusable searchable selectors for parties and products in transaction forms.

Purchase, sales and consignment forms can use the same dialog so users search
by a human-readable name (or code/identifier) instead of typing internal IDs.
"""
import tkinter as tk
from tkinter import ttk

from rasme_kasebi_persian.ui.kodkhoda_layout import (
    bind_mousewheel_scrolling, build_kodkhoda_button,
    configure_kodkhoda_treeview, configure_kodkhoda_tree_rows,
    insert_kodkhoda_row, theme_colors,
)
from rasme_shared_core.persian_text import bind_persian_input, normalize_persian_display, search_matches
from rasme_kasebi_persian.ui.record_labels import record_display_name
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen


class SearchableRecordPicker(object):
    """A compact Persian RTL picker for an already-filtered record collection."""

    def __init__(self, parent, records, record_kind, on_select,
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                 title=None, on_add=None):
        if record_kind not in ("party", "broker", "product", "warehouse", "unit"):
            raise ValueError("record_kind must be party, broker, product, warehouse or unit")
        self.parent = parent
        self.root = parent.winfo_toplevel()
        self.records = list(records or [])
        self.record_kind = record_kind
        self.on_select = on_select
        # on_add receives a completion callback. A successful quick-create calls
        # that callback with the created record so the picker can select it.
        self.on_add = on_add
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.filtered = []
        self._by_id = {}
        self.window = tk.Toplevel(self.root)
        self.window.title(title or ("انتخاب شخص / طرف‌حساب" if record_kind == "party" else "انتخاب کالا"))
        self.window.configure(bg=self.colors["background"])
        self.window.transient(self.root)
        # Broker lists need more room than the compact generic party picker:
        # a readable name, broker code and contact number are shown together.
        if self.record_kind == "broker":
            dialog_size = (900, 580)
            dialog_minimum = (740, 460)
        else:
            dialog_size = (780, 540)
            dialog_minimum = (600, 400)
        self.window.geometry("{}x{}".format(*dialog_size))
        self.window.minsize(*dialog_minimum)
        self._build()
        self.refresh()
        fit_toplevel_to_screen(
            self.window, dialog_size[0], dialog_size[1],
            min_width=dialog_minimum[0], min_height=dialog_minimum[1],
        )
        self.window.grab_set()
        self.search_entry.focus_set()

    def _build(self):
        tk.Label(
            self.window, text=self.window.title(),
            font=(self.font_family, 12, "bold"), bg=self.colors["background"],
            fg=self.colors["navy"], anchor="center",
        ).pack(fill="x", padx=10, pady=(10, 6))
        filter_bar = tk.Frame(self.window, bg=self.colors["surface"],
                              highlightbackground=self.colors["border"], highlightthickness=1)
        filter_bar.pack(fill="x", padx=10, pady=4)
        tk.Label(
            filter_bar,
            text=self._search_hint(),
            font=(self.font_family, 9 if self.record_kind == "broker" else 8, "bold"),
            bg=self.colors["surface"], fg=self.colors["text"], anchor="e",
        ).pack(fill="x", padx=8, pady=(5, 1))
        self.search_var = tk.StringVar()
        search_controls = tk.Frame(filter_bar, bg=self.colors["surface"])
        search_controls.pack(fill="x", padx=8, pady=(1, 7))
        self.search_entry = ttk.Entry(
            search_controls, textvariable=self.search_var, justify="right",
            font=(self.font_family, 11 if self.record_kind == "broker" else 10),
        )
        self.search_entry.pack(side="right", fill="x", expand=True, ipady=3)
        self.add_button = None
        if self.on_add is not None:
            add_label = {
                "party": "افزودن شخص",
                "product": "افزودن کالا",
                "warehouse": "افزودن انبار",
                "unit": "افزودن واحد",
            }[self.record_kind]
            self.add_button = build_kodkhoda_button(
                search_controls, add_label, self._add_record,
                self.font_family, self.theme_name, primary=True,
            )
            self.add_button.pack(side="left", padx=(6, 0))
        bind_persian_input(self.search_entry, live=False)
        self.search_entry.bind("<KeyRelease>", lambda _event: self.refresh(), add="+")
        self.search_var.trace_add("write", lambda *_a: self.refresh())
        self.search_entry.bind("<Down>", self._focus_table, add="+")
        self.search_entry.bind("<Return>", lambda _event: self._select())

        table_host = tk.Frame(self.window, bg=self.colors["surface"],
                              highlightbackground=self.colors["border"], highlightthickness=1)
        table_host.pack(fill="both", expand=True, padx=10, pady=4)
        if self.record_kind == "party":
            self.columns = ("mobile", "roles", "display_name")
            headings = {"mobile": "شماره تماس", "roles": "نقش‌ها", "display_name": "نام شخص / شرکت"}
            widths = {"mobile": 150, "roles": 160, "display_name": 360}
        elif self.record_kind == "broker":
            # Treeview lays columns out physically left-to-right. Keeping
            # display_name last makes the person's name the rightmost column
            # in the Persian reading order.
            self.columns = ("mobile", "broker_code", "display_name")
            headings = {
                "mobile": "شماره تماس",
                "broker_code": "کد واسطه‌گر",
                "display_name": "نام واسطه‌گر",
            }
            widths = {"mobile": 175, "broker_code": 150, "display_name": 430}
        elif self.record_kind == "product":
            self.columns = ("base_unit_name", "product_code", "name")
            headings = {"base_unit_name": "واحد پایه", "product_code": "کد کالا", "name": "نام کالا"}
            widths = {"base_unit_name": 130, "product_code": 150, "name": 400}
        elif self.record_kind == "warehouse":
            self.columns = ("code", "address", "name")
            headings = {"code": "کد انبار", "address": "نشانی", "name": "نام انبار"}
            widths = {"code": 145, "address": 260, "name": 300}
        else:
            self.columns = ("conversion_mode", "symbol", "dimension", "name")
            headings = {"conversion_mode": "روش تبدیل", "symbol": "نماد", "dimension": "گروه", "name": "نام واحد"}
            widths = {"conversion_mode": 120, "symbol": 100, "dimension": 110, "name": 260}
        style, _ = configure_kodkhoda_treeview(
            self.root, self.font_family, self.theme_name,
            style_prefix="SearchPicker{}".format(self.record_kind.title()),
        )
        if self.record_kind == "broker":
            broker_tree_style = ttk.Style(self.root)
            broker_tree_style.configure(style, font=(self.font_family, 10), rowheight=34)
            broker_tree_style.configure(
                style + ".Heading", font=(self.font_family, 9, "bold"), padding=(8, 6),
            )
        self.tree = ttk.Treeview(
            table_host, columns=self.columns, displaycolumns=self.columns,
            show="headings", style=style, height=12,
        )
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        for column in self.columns:
            self.tree.heading(column, text=headings[column], anchor="e")
            self.tree.column(column, width=widths[column], minwidth=70, anchor="e", stretch=True)
        scrollbar = ttk.Scrollbar(table_host, orient="vertical", command=self.tree.yview)
        scrollbar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.configure(yscrollcommand=scrollbar.set)
        bind_mousewheel_scrolling(self.tree, table_host, axis="y")
        self.tree.bind("<Double-1>", lambda _event: self._select())
        empty_text = ("واسطه‌گری با این مشخصات پیدا نشد." if self.record_kind == "broker"
                      else "موردی با این عبارت پیدا نشد.")
        self.empty_label = tk.Label(
            table_host, text=empty_text,
            font=(self.font_family, 9), bg=self.colors["surface"],
            fg=self.colors["muted"], anchor="center",
        )
        self.empty_label.place(relx=0.5, rely=0.5, anchor="center")
        footer = tk.Frame(self.window, bg=self.colors["background"])
        footer.pack(fill="x", padx=10, pady=(4, 10))
        self.select_button = build_kodkhoda_button(
            footer, "انتخاب", self._select, self.font_family,
            self.theme_name, primary=True,
        )
        self.select_button.pack(side="right", padx=3)
        self.cancel_button = build_kodkhoda_button(
            footer, "انصراف", self.close, self.font_family, self.theme_name,
        )
        self.cancel_button.pack(side="left", padx=3)

    def _add_record(self):
        if self.on_add is not None:
            self.on_add(self._accept_created_record)

    def _accept_created_record(self, record):
        """Refresh the current choices and immediately return the new record."""
        if not isinstance(record, dict) or not record.get("id"):
            return
        record_id = str(record["id"])
        existing = next((row for row in self.records if str(row.get("id")) == record_id), None)
        if existing is None:
            self.records.append(dict(record))
        else:
            existing.update(record)
        self.refresh()
        self._select_record(record_id)

    def _select_record(self, record_id):
        wanted = str(record_id)
        item_id = next((key for key, row in self._by_id.items()
                        if str(row.get("id") or row.get("unit_id") or row.get("picker_id") or "") == wanted), None)
        if item_id is None:
            # For role-filtered pickers, refuse to pass a record that does not
            # satisfy the requested role filter.
            return False
        self.tree.selection_set(item_id)
        self.tree.focus(item_id)
        self._select()
        return True

    def _search_hint(self):
        return {
            "party": "جست‌وجو بر اساس نام، شناسه یا شماره تماس",
            "broker": "جست‌وجو بر اساس نام واسطه‌گر، کد واسطه یا شماره تماس",
            "product": "جست‌وجو بر اساس نام، کد کالا یا گروه کالا",
            "warehouse": "جست‌وجو بر اساس نام، کد یا نشانی انبار",
            "unit": "جست‌وجو بر اساس نام، نماد، گروه یا روش تبدیل واحد",
        }[self.record_kind]

    def _search_text(self, record):
        if self.record_kind in ("party", "broker"):
            roles = record.get("role_titles") or record.get("roles") or ()
            values = (
                record.get("display_name"), record.get("national_or_company_id"),
                record.get("mobile"), record.get("phone_primary"),
                record.get("phone_secondary"), record.get("party_number"),
                record.get("party_code"), record.get("custom_code"), record.get("broker_code"),
                " ".join(str(x) for x in roles),
            )
        elif self.record_kind == "product":
            values = (
                record.get("name"), record.get("product_code"),
                record.get("category_name"), record.get("base_unit_name"),
                record.get("product_number"),
            )
        elif self.record_kind == "warehouse":
            values = (record.get("name"), record.get("code"), record.get("address"), record.get("description"))
        else:
            values = (record.get("name"), record.get("symbol"), record.get("dimension"),
                      record.get("conversion_mode"), record.get("factor_to_base"), record.get("label"))
        return " ".join(str(x or "") for x in values)

    def _focus_table(self, _event=None):
        children = self.tree.get_children()
        if children:
            self.tree.focus_set()
            self.tree.selection_set(children[0])
        return "break"

    def refresh(self):
        query = self.search_var.get()
        self.filtered = [row for row in self.records if search_matches(query, self._search_text(row))]
        self.tree.delete(*self.tree.get_children())
        self._by_id = {}
        for row in self.filtered:
            item_id = str(row.get("id") or row.get("unit_id") or row.get("picker_id") or "")
            if not item_id:
                continue
            if item_id in self._by_id:
                item_id = item_id + "-{}".format(len(self._by_id) + 1)
            self._by_id[item_id] = row
            if self.record_kind == "party":
                roles = row.get("role_titles") or row.get("roles") or ()
                values = (row.get("mobile") or row.get("phone_primary") or "",
                          "، ".join(str(x) for x in roles), row.get("display_name", ""))
            elif self.record_kind == "broker":
                values = (
                    row.get("mobile") or row.get("phone_primary") or row.get("phone_secondary") or "",
                    row.get("broker_code") or row.get("custom_code") or row.get("party_code") or row.get("party_number") or "",
                    row.get("display_name") or row.get("name") or "",
                )
            elif self.record_kind == "product":
                values = (row.get("base_unit_name", ""), row.get("product_code", ""), record_display_name(row))
            elif self.record_kind == "warehouse":
                values = (row.get("code", ""), row.get("address", ""), record_display_name(row))
            else:
                values = (row.get("conversion_mode", "—"), row.get("symbol", ""),
                          row.get("dimension", ""), row.get("name") or row.get("unit_name", ""))
            insert_kodkhoda_row(self.tree, "", "end", iid=item_id, values=values)
        if self.filtered:
            self.empty_label.place_forget()
        else:
            self.empty_label.place(relx=0.5, rely=0.5, anchor="center")
        self.select_button.configure(state="normal" if self.filtered else "disabled")
        return self.filtered

    def close(self):
        """Release the modal grab before closing so the parent regains focus."""
        try:
            self.window.grab_release()
        except tk.TclError:
            pass
        try:
            self.window.destroy()
        except tk.TclError:
            return
        try:
            self.root.focus_set()
        except tk.TclError:
            pass

    def _select(self):
        selected = self.tree.selection()
        if not selected:
            children = self.tree.get_children()
            if len(children) == 1:
                selected = (children[0],)
            else:
                return
        record = self._by_id.get(selected[0])
        if record is None:
            return
        if self.on_select:
            self.on_select(dict(record))
        self.close()


def open_party_quick_add(parent, party_service, role, actor_user_id, on_created,
                          font_family="Vazirmatn", theme_name="ذغالی و طلایی"):
    """Open the role-specific party editor directly from a transaction form."""
    from types import SimpleNamespace
    from rasme_kasebi_persian.ui.party_management_screen import PartyEditorDialog
    host = SimpleNamespace(root=parent.winfo_toplevel())
    return PartyEditorDialog(
        host, party_service, actor_user_id, font_family, theme_name,
        party=None, on_saved_record=on_created, initial_role=role,
    )


def open_product_quick_add(parent, catalog_service, actor_user_id, on_created,
                           font_family="Vazirmatn", theme_name="ذغالی و طلایی"):
    """Open the product editor directly from a transaction form."""
    return _open_catalog_quick_add(parent.winfo_toplevel(), catalog_service, on_created,
                                   "product", actor_user_id, font_family, theme_name)


def open_warehouse_quick_add(parent, catalog_service, actor_user_id, on_created,
                             font_family="Vazirmatn", theme_name="ذغالی و طلایی"):
    """Open the warehouse editor directly from a transaction form."""
    return _open_catalog_quick_add(parent.winfo_toplevel(), catalog_service, on_created,
                                   "warehouse", actor_user_id, font_family, theme_name)


def open_party_picker(parent, party_service, on_select, role=None,
                      font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                      actor_user_id="", permissions=()):
    """Open a party picker with an in-place quick-add action when authorized."""
    records = party_service.list_parties(status="فعال", role=role or "")
    title_by_role = {
        "customer": "انتخاب خریدار", "supplier": "انتخاب تأمین‌کننده",
        "cargo_owner": "انتخاب صاحب بار",
    }
    picker_box = {}
    def quick_add(done):
        open_party_quick_add(picker_box["picker"].window, party_service, role,
                             actor_user_id, done, font_family, theme_name)
    picker = SearchableRecordPicker(
        parent, records, "party", on_select, font_family, theme_name,
        title=title_by_role.get(role, "انتخاب شخص / طرف‌حساب"),
        on_add=quick_add if "parties.create" in set(permissions or ()) else None,
    )
    picker_box["picker"] = picker
    return picker


def _open_catalog_quick_add(parent, catalog_service, on_created, kind, actor_user_id,
                            font_family, theme_name):
    """Use the existing catalog editor in a modal owned by the picker."""
    from types import SimpleNamespace
    from rasme_kasebi_persian.ui.catalog_management_screen import CatalogEditorDialog
    from rasme_kasebi_persian.ui.kodkhoda_layout import theme_colors
    picker = parent
    owner = SimpleNamespace(
        root=picker, service=catalog_service, kind=kind,
        actor_user_id=actor_user_id, colors=theme_colors(theme_name),
        font_family=font_family, theme_name=theme_name,
        refresh=lambda: None, on_created=on_created,
    )
    CatalogEditorDialog(owner, None)


def open_product_picker(parent, catalog_service, on_select,
                        font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                        actor_user_id="", permissions=()):
    """Open product search with quick-add, preserving the transaction form."""
    records = catalog_service.list_products(active_only=True)
    picker_box = {}
    def quick_add(done):
        open_product_quick_add(picker_box["picker"].window, catalog_service, actor_user_id,
                               done, font_family, theme_name)
    picker = SearchableRecordPicker(
        parent, records, "product", on_select, font_family, theme_name,
        title="انتخاب کالا",
        on_add=quick_add if "products.create" in set(permissions or ()) else None,
    )
    picker_box["picker"] = picker
    return picker


def purchase_product_candidates(catalog_service):
    """Return active catalog products for purchasing, never stock-source rows.

    Procurement creates incoming inventory, so its chooser must not depend on
    the selected warehouse, positive balances, or sellable-stock states. The
    only source is the product master/catalog.
    """
    list_products = getattr(catalog_service, "list_products", None)
    if not callable(list_products):
        raise ValueError("فهرست کالاهای تعریف‌شده در دسترس نیست.")
    return [dict(row) for row in (list_products(active_only=True) or ())
            if isinstance(row, dict) and row.get("is_active", 1)]


def open_purchase_product_picker(parent, catalog_service, on_select,
                                 font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                                 actor_user_id="", permissions=()):
    """Purchase-only picker: searches the product master, not warehouse stock."""
    records = purchase_product_candidates(catalog_service)
    picker_box = {}
    def quick_add(done):
        open_product_quick_add(picker_box["picker"].window, catalog_service, actor_user_id,
                               done, font_family, theme_name)
    picker = SearchableRecordPicker(
        parent, records, "product", on_select, font_family, theme_name,
        title="انتخاب کالا برای خرید",
        on_add=quick_add if "products.create" in set(permissions or ()) else None,
    )
    picker_box["picker"] = picker
    return picker


def open_warehouse_picker(parent, catalog_service, on_select,
                          font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                          actor_user_id="", permissions=()):
    """Open warehouse search with in-place quick-add for authorized operators."""
    records = catalog_service.list_warehouses(active_only=True)
    picker_box = {}
    def quick_add(done):
        open_warehouse_quick_add(picker_box["picker"].window, catalog_service, actor_user_id,
                                 done, font_family, theme_name)
    picker = SearchableRecordPicker(
        parent, records, "warehouse", on_select, font_family, theme_name,
        title="انتخاب انبار مقصد",
        on_add=quick_add if "warehouses.manage" in set(permissions or ()) else None,
    )
    picker_box["picker"] = picker
    return picker


def open_unit_picker(parent, records, on_select, title="انتخاب واحد اندازه‌گیری",
                     font_family="Vazirmatn", theme_name="ذغالی و طلایی"):
    """Open a searchable unit dialog for purchase or measured-weight units."""
    return SearchableRecordPicker(parent, records, "unit", on_select, font_family, theme_name,
                                  title=title)
