"""Centered Persian setup screen for base currency, cashboxes and bank accounts."""
import tkinter as tk
from tkinter import messagebox, ttk
from datetime import date
from decimal import Decimal

from rasme_kasebi_persian.core.jalali import format_jalali
from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.date_field import attach_jalali_calendar
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_header, build_kodkhoda_section, theme_colors,
    configure_rtl_combobox, bind_mousewheel_scrolling,
    configure_kodkhoda_treeview, configure_kodkhoda_tree_rows, insert_kodkhoda_row,
    build_rtl_field_caption,
)
from rasme_shared_core.financial_setup import (
    ACCOUNT_TYPE_TITLES, BASE_CURRENCIES, CURRENCY_TITLES,
    FinancialSetupValidationError, convert_amount, format_decimal_persian,
)
from rasme_shared_core.iran_banks import IRANIAN_BANKS, search_iranian_banks
from rasme_shared_core.persian_text import rtl_money_text, bind_persian_input, normalize_persian_display, to_standard_digits, to_persian_digits
from rasme_kasebi_persian.ui.persian_input import bind_grouped_amount_entry


COLORS = {
    "background": "#F2F6FA", "card": "#FFFFFF", "navy": "#17364F",
    "navy_2": "#214A66", "accent": "#20A6A0", "accent_soft": "#DDF4F1",
    "text": "#1D2B38", "muted": "#718096", "border": "#DCE5EC",
    "input": "#FBFCFE", "danger": "#B42332", "success": "#20845C",
    "gold_soft": "#FBF5E4",
}


class FinancialSetupScreen(object):
    """First-run and later account-addition screen for financial foundations."""

    def __init__(self, root, service, actor_user_id, on_saved,
                 font_family="Vazirmatn", initial_configuration=None,
                 edit_mode=False, view_only=False, on_cancel=None,
                 theme_name="ذغالی و طلایی"):
        self.root = root
        from rasme_kasebi_persian.ui.density import UI_METRICS
        self.service = service
        self.actor_user_id = actor_user_id
        self.on_saved = on_saved
        self.font_family = font_family
        self.initial_configuration = dict(initial_configuration or {})
        self.edit_mode = bool(edit_mode)
        self.view_only = bool(view_only)
        self.on_cancel = on_cancel
        self.theme_name = theme_name
        palette = theme_colors(theme_name)
        self.colors = {
            "background": palette["background"], "card": palette["surface"],
            "navy": palette["navy"], "navy_2": palette["navy_2"],
            "accent": palette["accent"], "accent_soft": palette["accent_soft"],
            "text": palette["text"], "muted": palette["muted"],
            "border": palette["border"], "input": palette["input"],
            "danger": palette["danger"], "success": "#20845C",
            "gold_soft": "#FBF5E4",
        }
        settings = self.initial_configuration.get("settings") or {}
        self.base_currency_var = tk.StringVar(value=settings.get("base_currency", ""))
        self.currency_locked = bool(settings.get("currency_locked_at"))
        self.cashbox_rows = []
        self.bank_rows = []
        self._brand_photos = []
        self._build()

    def _build(self):
        self.frame = tk.Frame(self.root, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        try:
            self.root.update_idletasks()
            available_height = self.root.winfo_height()
            available_width = self.root.winfo_width()
            if available_height <= 1:
                available_height = self.root.winfo_screenheight()
            if available_width <= 1:
                available_width = self.root.winfo_screenwidth()
        except tk.TclError:
            available_height, available_width = 720, 1280
        card_width = min(UI_METRICS["form_max_width"], max(UI_METRICS["form_min_width"], available_width - UI_METRICS["form_horizontal_margin"]))
        # The inner form is scrollable, so its card can shrink on short displays
        # rather than clipping the permanently reserved Save/Back footer.
        card_height = min(
            UI_METRICS["form_max_height"],
            max(320, available_height - UI_METRICS["form_vertical_margin"]),
        )
        self.card = tk.Frame(
            self.frame, bg=self.colors["card"],
            highlightbackground=self.colors["border"], highlightthickness=1,
            width=card_width, height=card_height,
        )
        self.card.place(relx=0.5, rely=0.49, anchor="center")
        self.card.pack_propagate(False)
        self._build_header()
        self._build_title()
        # Reserve the bottom action strip before packing the expanding body.
        # This keeps Save/Back visible with Vazirmatn and Windows display scaling.
        self._build_footer()
        self._build_scroll_body()

    def _build_header(self):
        title = "تنظیمات مالی اولیه" if not self.edit_mode else "مدیریت صندوق‌ها و حساب‌های بانکی"
        self.header = build_kodkhoda_header(
            self.card, title, self.font_family, self.theme_name, height=UI_METRICS["form_header_height"],
        )
        self._brand_photos = list(self.header._kodkhoda_images)

    def _build_title(self):
        if self.view_only:
            subtitle = "واحد پول پایه و مانده‌های افتتاحیه بر اساس اطلاعات ثبت‌شده نمایش داده می‌شوند."
        elif self.edit_mode:
            subtitle = "حساب‌های قبلی حفظ می‌شوند؛ حساب‌های تازه به فهرست اضافه خواهند شد."
        else:
            subtitle = "واحد پول دفاتر را انتخاب کنید و صندوق‌ها و حساب‌های بانکی اولیه را تعریف کنید."
        tk.Label(
            self.card, text=subtitle, font=(self.font_family, 8),
            bg=self.colors["card"], fg=self.colors["muted"],
            anchor="center", justify="center",
        ).pack(fill="x", padx=18, pady=(0, 3))

    def _build_scroll_body(self):
        body = tk.Frame(self.card, bg=self.colors["card"])
        body.pack(fill="both", expand=True, padx=12, pady=(0, 1))
        self.canvas = tk.Canvas(body, bg=self.colors["card"], bd=0, highlightthickness=0)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.form_body = tk.Frame(self.canvas, bg=self.colors["card"])
        self.body_window = self.canvas.create_window((0, 0), window=self.form_body, anchor="nw")
        self.form_body.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda event: self.canvas.itemconfigure(self.body_window, width=event.width))
        self._build_currency_section()
        self._build_existing_accounts()
        self._build_expense_accounts_section()
        if not self.view_only:
            self._build_cashbox_section()
            self._build_bank_section()
        bind_mousewheel_scrolling(self.canvas, body, axis="y")

    def _section(self, title):
        return build_kodkhoda_section(
            self.form_body, title, self.font_family, self.theme_name,
            padx=5, pady=4,
        )

    def _build_currency_section(self):
        section = self._section("۱. واحد پول پایه دفاتر")
        content = section.content
        content.pack_configure(fill="x", padx=8, pady=(2, 6))
        tk.Label(
            content, text="واحدی را انتخاب کنید که تمام مانده‌ها و دفاتر مالی بر مبنای آن نگهداری شوند",
            font=(self.font_family, 8), bg=self.colors["card"], fg=self.colors["text"], anchor="e",
        ).pack(fill="x", pady=(0, 5))
        choices = tk.Frame(content, bg=self.colors["card"])
        choices.pack(anchor="e")
        self.currency_buttons = []
        for code in BASE_CURRENCIES:
            button = tk.Button(
                choices, text=CURRENCY_TITLES[code],
                command=lambda value=code: self._select_base_currency(value),
                font=(self.font_family, 8, "bold"), padx=12, pady=3,
                relief="solid", bd=1, cursor="hand2", takefocus=0,
                highlightthickness=1,
            )
            button.pack(side="right", padx=(0, 8))
            self.currency_buttons.append((code, button))
        self.currency_hint = tk.Label(
            content, text="هر ۱ تومان برابر با ۱۰ ریال است؛ مبلغ‌ها در دفاتر با واحد پایه ذخیره می‌شوند.",
            font=(self.font_family, 7), bg=self.colors["card"], fg=self.colors["muted"], anchor="e",
        )
        self.currency_hint.pack(fill="x", pady=(5, 0))
        if self.currency_locked:
            self.currency_hint.configure(
                text="واحد پول پایه به‌دلیل ثبت مانده افتتاحیه یا سند مالی قفل شده و قابل تغییر نیست.",
                fg=self.colors["danger"],
            )
        if self.view_only or self.currency_locked:
            for _code, button in self.currency_buttons:
                button.configure(state="disabled")
        self._update_currency_buttons()

    def _select_base_currency(self, currency_code):
        if self.view_only or self.currency_locked:
            return
        if currency_code not in BASE_CURRENCIES:
            return
        self.base_currency_var.set(currency_code)
        self._update_currency_buttons()

    def _update_currency_buttons(self):
        """Show selection only on the chosen currency; keep the other option neutral."""
        selected = self.base_currency_var.get()
        for code, button in self.currency_buttons:
            unavailable = self.view_only or self.currency_locked
            button.configure(state="disabled" if unavailable else "normal")
            if code == selected:
                button.configure(
                    bg=self.colors["accent"], fg="#FFFFFF",
                    activebackground=self.colors["accent"], activeforeground="#FFFFFF",
                    disabledforeground="#FFFFFF", highlightbackground=self.colors["accent"],
                    highlightcolor=self.colors["accent"], relief="solid", bd=1,
                )
            else:
                button.configure(
                    bg=self.colors["card"], fg=self.colors["navy"],
                    activebackground=self.colors["card"], activeforeground=self.colors["navy"],
                    disabledforeground=self.colors["muted"], highlightbackground=self.colors["border"],
                    highlightcolor=self.colors["border"], relief="solid", bd=1,
                )
        self._refresh_amount_field_labels()
        self._refresh_equivalents()

    def _refresh_amount_field_labels(self):
        currency_title = CURRENCY_TITLES.get(self.base_currency_var.get(), "واحد پایه")
        label_text = "مانده افتتاحیه ({})".format(currency_title)
        for row in self.cashbox_rows + self.bank_rows:
            label = row.get("opening_amount_label")
            if label is not None:
                label.configure(text=label_text)

    def _make_equivalent_strip(self, parent):
        """Keep the conversion hint outside the amount entry to avoid field overlap."""
        host = tk.Frame(
            parent, bg=self.colors["accent_soft"],
            highlightbackground=self.colors["border"], highlightthickness=1,
        )
        label = tk.Label(
            host, text="", font=(self.font_family, 8, "bold"),
            bg=self.colors["accent_soft"], fg=self.colors["navy"],
            anchor="e", justify="right",
        )
        label.pack(fill="x", padx=9, pady=4)
        return host, label

    def _refresh_equivalents(self):
        for row in self.cashbox_rows + self.bank_rows:
            entry = row.get("opening_amount")
            label = row.get("equivalent")
            if entry is not None and label is not None:
                self._refresh_equivalent(entry, label)

    def _build_existing_accounts(self):
        existing = self.initial_configuration.get("accounts", [])
        if not existing:
            return
        section = self._section("حساب‌های ثبت‌شده")
        tree_style, _ = configure_kodkhoda_treeview(
            self.root, self.font_family, self.theme_name, style_prefix="FinanceSetup",
        )
        columns = ("date", "balance", "number", "bank", "kind", "title")
        tree = ttk.Treeview(section.content, columns=columns, displaycolumns=columns, show="headings", style=tree_style, height=min(5, max(2, len(existing))))
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        labels = {
            "kind": "نوع حساب", "title": "عنوان حساب", "bank": "بانک",
            "number": "شماره حساب / شبا", "balance": "مانده افتتاحیه", "date": "تاریخ مانده",
        }
        widths = {"kind": 105, "title": 190, "bank": 150, "number": 190, "balance": 150, "date": 125}
        for column in columns:
            tree.heading(column, text=labels[column], anchor="e")
            tree.column(column, width=widths[column], anchor="e", stretch=True)
        settings = self.initial_configuration.get("settings") or {}
        currency = settings.get("base_currency", "IRT")
        for item in existing:
            kind = "صندوق" if item["account_kind"] == "cashbox" else "بانک"
            number = to_persian_digits(normalize_persian_display(item.get("account_number") or item.get("sheba") or item.get("cashbox_code") or ""))
            opening = item.get("opening_amount")
            amount_text = "—" if opening is None else self._format_money(opening, currency)
            date_text = "—"
            if item.get("opening_date"):
                try:
                    date_text = format_jalali(date.fromisoformat(item["opening_date"]))
                except Exception:
                    date_text = ""
            values = (date_text, amount_text, number,
                      item.get("bank_name", ""), kind, item.get("title", ""))
            insert_kodkhoda_row(tree, "", "end", values=values)
        tree.pack(fill="x", padx=10, pady=(2, 8))
        if self.view_only:
            tk.Label(
                section.content, text="برای افزودن حساب جدید، دسترسی مدیریت تنظیمات لازم است.",
                font=(self.font_family, 7), bg=self.colors["card"], fg=self.colors["muted"], anchor="e",
            ).pack(fill="x", padx=12, pady=(0, 8))

    def _field(self, parent, label_text, value="", width=22, convert_digits=False):
        """Classic Kodkhoda field: label on the visual right, entry on its left."""
        block = tk.Frame(parent, bg=self.colors["input"])
        block.grid_columnconfigure(0, weight=1)
        value_host = tk.Frame(block, bg=self.colors["input"])
        value_host.grid(row=0, column=0, sticky="ew", padx=(2, 4), pady=2)
        entry = tk.Entry(
            value_host, font=(self.font_family, 9), justify="right", relief="solid", bd=1,
            bg=self.colors["input"], fg=self.colors["text"], insertbackground=self.colors["navy"],
            highlightthickness=1, highlightbackground=self.colors["border"],
            highlightcolor=self.colors["accent"], width=width,
        )
        entry.pack(fill="x", ipady=2)
        label = build_rtl_field_caption(
            block, label_text, self.font_family, 7,
            self.colors["input"], self.colors["text"], bold=True, wraplength=145,
        )
        label.grid(row=0, column=1, sticky="e", padx=(5, 7), pady=2)
        if value:
            display_value = to_persian_digits(value) if convert_digits else value
            entry.insert(0, display_value)
        bind_persian_input(entry, convert_digits=convert_digits)
        if label_text.startswith("مانده افتتاحیه"):
            bind_grouped_amount_entry(entry)
        block.value_host = value_host
        block.label = label
        return block, entry

    def _choice_field(self, parent, label_text, values, value="", state="readonly"):
        """A dropdown matching the same right-label / left-control convention."""
        block = tk.Frame(parent, bg=self.colors["input"])
        block.grid_columnconfigure(0, weight=1)
        value_host = tk.Frame(block, bg=self.colors["input"])
        value_host.grid(row=0, column=0, sticky="ew", padx=(2, 4), pady=2)
        combo = ttk.Combobox(
            value_host, values=values, state=state, justify="right",
            font=(self.font_family, 8),
        )
        combo.pack(fill="x", ipady=3)
        configure_rtl_combobox(
            combo, self.font_family, 8, self.theme_name, theme_colors(self.theme_name)
        )
        if value:
            combo.set(value)
        label = build_rtl_field_caption(
            block, label_text, self.font_family, 7,
            self.colors["input"], self.colors["text"], bold=True, wraplength=125,
        )
        label.grid(row=0, column=1, sticky="e", padx=(5, 7), pady=2)
        block.value_host = value_host
        block.label = label
        return block, combo

    def _add_action_button(self, parent, text, command, small=False):
        button = tk.Button(
            parent, text=text, command=command,
            font=(self.font_family, 7 if small else 8, "bold"),
            bg=self.colors["accent_soft"], fg=self.colors["navy"],
            activebackground=self.colors["accent"], activeforeground="#FFFFFF",
            relief="flat", bd=0, padx=7 if small else 9, pady=2 if small else 3,
            cursor="hand2",
        )
        return button

    def _build_expense_accounts_section(self):
        """Explain the default expense chart seeded with the accounting database."""
        section = self._section("سرفصل‌های پیش‌فرض هزینه")
        content = section.content
        content.pack_configure(fill="x", padx=8, pady=(2, 6))
        tk.Label(
            content,
            text="این سرفصل‌ها به‌صورت خودکار در کدینگ حسابداری ایجاد شده‌اند و آماده استفاده هستند:",
            font=(self.font_family, 8), bg=self.colors["card"], fg=self.colors["text"],
            anchor="e", justify="right", wraplength=860,
        ).pack(fill="x", padx=8, pady=(2, 4))
        defaults = (
            "هزینه حمل و جابه‌جایی فروشگاه",
            "هزینه‌های عملیاتی",
            "سایر هزینه‌ها",
        )
        tk.Label(
            content, text="  •  ".join(defaults), font=(self.font_family, 8, "bold"),
            bg=self.colors["card"], fg=self.colors["navy"], anchor="e", justify="right",
            wraplength=860,
        ).pack(fill="x", padx=8, pady=(0, 3))
        tk.Label(
            content,
            text="پس از راه‌اندازی، از بخش «سایر هزینه‌ها» می‌توانید عنوان‌های جدید هزینه را به این فهرست اضافه کنید.",
            font=(self.font_family, 7), bg=self.colors["card"], fg=self.colors["muted"],
            anchor="e", justify="right", wraplength=860,
        ).pack(fill="x", padx=8, pady=(0, 6))

    def _build_cashbox_section(self):
        section = self._section("۲. صندوق‌ها")
        self.cashbox_host = tk.Frame(section.content, bg=self.colors["card"])
        self.cashbox_host.pack(fill="x", padx=8, pady=3)
        if not self.edit_mode:
            self._add_cashbox_row({"title": "صندوق نقدی فروشگاه", "opening_amount": "۰", "opening_date": format_jalali(date.today())})
        self._add_action_button(section.content, "افزودن صندوق دیگر", self._add_cashbox_row, small=True).pack(anchor="e", padx=12, pady=(2, 8))

    def _build_bank_section(self):
        section = self._section("۳. حساب‌های بانکی")
        self.bank_host = tk.Frame(section.content, bg=self.colors["card"])
        self.bank_host.pack(fill="x", padx=8, pady=3)
        self._add_action_button(section.content, "افزودن حساب بانکی", self._add_bank_row, small=True).pack(anchor="e", padx=12, pady=(2, 8))

    def _remove_row(self, collection, row):
        if row in collection:
            collection.remove(row)
        try:
            row["frame"].destroy()
        except Exception:
            pass

    def _add_cashbox_row(self, initial=None):
        if self.view_only:
            return
        initial = dict(initial or {})
        frame = tk.Frame(self.cashbox_host, bg=self.colors["input"], highlightbackground=self.colors["border"], highlightthickness=1)
        frame.pack(fill="x", pady=3)
        row = {"frame": frame, "kind": "cashbox"}
        fields_row = tk.Frame(frame, bg=self.colors["input"])
        fields_row.pack(fill="x", padx=8, pady=6)
        specs = [
            ("title", "نام صندوق *", initial.get("title", ""), 22, False, 3),
            ("cashbox_code", "کد صندوق (اختیاری)", initial.get("cashbox_code", ""), 10, True, 1),
            ("opening_amount", "مانده افتتاحیه ({})".format(CURRENCY_TITLES.get(self.base_currency_var.get(), "واحد پایه")), initial.get("opening_amount", "۰"), 15, True, 2),
            ("opening_date", "تاریخ مانده شمسی *", initial.get("opening_date", format_jalali(date.today())), 13, True, 2),
        ]
        fields_host = tk.Frame(fields_row, bg=self.colors["input"])
        fields_host.pack(side="right", fill="x", expand=True)
        for column, (key, label, value, width, digits, weight) in enumerate(specs):
            block, entry = self._field(fields_host, label, value, width, digits)
            if key == "opening_date":
                attach_jalali_calendar(entry, self.font_family, self.theme_name)
            block.grid(row=0, column=column, sticky="ew", padx=4)
            fields_host.grid_columnconfigure(column, weight=weight)
            row[key] = entry
            if key == "opening_amount":
                row["opening_amount_label"] = block.label
        remove = tk.Button(
            fields_row, text="حذف", command=lambda r=row: self._remove_row(self.cashbox_rows, r),
            font=(self.font_family, 7, "bold"), bg="#FBE9E9", fg=self.colors["danger"],
            relief="flat", bd=0, padx=6, pady=2, cursor="hand2",
        )
        remove.pack(side="left", padx=8, pady=2)
        row["remove"] = remove
        equivalent_host, row["equivalent"] = self._make_equivalent_strip(frame)
        row["equivalent_host"] = equivalent_host
        equivalent_host.pack(fill="x", padx=12, pady=(0, 6))
        self._bind_equivalent(row["opening_amount"], row["equivalent"])
        self.cashbox_rows.append(row)
        return row

    def _add_bank_row(self, initial=None):
        if self.view_only:
            return
        initial = dict(initial or {})
        frame = tk.Frame(self.bank_host, bg=self.colors["input"], highlightbackground=self.colors["border"], highlightthickness=1)
        frame.pack(fill="x", pady=4)
        row = {"frame": frame, "kind": "bank"}
        header = tk.Frame(frame, bg=self.colors["input"])
        header.pack(fill="x", padx=9, pady=(5, 0))
        tk.Label(header, text="حساب بانکی", font=(self.font_family, 8, "bold"), bg=self.colors["input"], fg=self.colors["navy"], anchor="e").pack(side="right")
        remove = tk.Button(
            header, text="حذف این ردیف", command=lambda r=row: self._remove_row(self.bank_rows, r),
            font=(self.font_family, 7, "bold"), bg="#FBE9E9", fg=self.colors["danger"],
            relief="flat", bd=0, padx=6, pady=2, cursor="hand2",
        )
        remove.pack(side="left")
        row["remove"] = remove
        fields = tk.Frame(frame, bg=self.colors["input"])
        fields.pack(fill="x", padx=8, pady=5)
        for column in range(4):
            fields.grid_columnconfigure(column, weight=1)

        title_block, row["title"] = self._field(
            fields, "عنوان حساب *", initial.get("title", ""), 18, False
        )
        title_block.grid(row=0, column=0, sticky="ew", padx=4, pady=3)

        bank_block = tk.Frame(fields, bg=self.colors["input"])
        bank_block.grid_columnconfigure(0, weight=1)
        bank_value_host = tk.Frame(bank_block, bg=self.colors["input"])
        bank_value_host.grid(row=0, column=0, sticky="ew", padx=(2, 4), pady=2)
        bank_combo = ttk.Combobox(
            bank_value_host, values=IRANIAN_BANKS, state="normal", justify="right",
            font=(self.font_family, 8),
        )
        bank_combo.pack(fill="x", ipady=3)
        configure_rtl_combobox(
            bank_combo, self.font_family, 8, self.theme_name, theme_colors(self.theme_name)
        )
        if initial.get("bank_name"):
            bank_combo.set(initial["bank_name"])
        bank_combo.bind("<KeyRelease>", lambda event, combo=bank_combo: self._filter_banks(combo), add="+")
        bind_persian_input(bank_combo, convert_digits=False)
        bank_label = build_rtl_field_caption(
            bank_block, "نام بانک *", self.font_family, 7,
            self.colors["input"], self.colors["text"], bold=True,
        )
        bank_label.grid(row=0, column=1, sticky="e", padx=(5, 7), pady=2)
        bank_block.grid(row=0, column=1, sticky="ew", padx=4, pady=3)
        row["bank_name"] = bank_combo

        type_block, type_combo = self._choice_field(
            fields, "نوع حساب *", ACCOUNT_TYPE_TITLES,
            initial.get("account_type", ACCOUNT_TYPE_TITLES[0]),
        )
        type_block.grid(row=0, column=2, sticky="ew", padx=4, pady=3)
        row["account_type"] = type_combo

        branch_block, row["branch_name"] = self._field(
            fields, "نام شعبه", initial.get("branch_name", ""), 14, False
        )
        branch_block.grid(row=0, column=3, sticky="ew", padx=4, pady=3)

        number_block, row["account_number"] = self._field(
            fields, "شماره حساب", initial.get("account_number", ""), 16, True
        )
        number_block.grid(row=1, column=0, sticky="ew", padx=4, pady=3)
        sheba_block, row["sheba"] = self._field(
            fields, "شماره شبا", initial.get("sheba", ""), 20, True
        )
        sheba_block.grid(row=1, column=1, sticky="ew", padx=4, pady=3)
        amount_block, row["opening_amount"] = self._field(
            fields, "مانده افتتاحیه ({})".format(CURRENCY_TITLES.get(self.base_currency_var.get(), "واحد پایه")),
            initial.get("opening_amount", "۰"), 14, True
        )
        row["opening_amount_label"] = amount_block.label
        amount_block.grid(row=1, column=2, sticky="ew", padx=4, pady=3)
        date_block, row["opening_date"] = self._field(
            fields, "تاریخ مانده شمسی", initial.get("opening_date", format_jalali(date.today())), 13, True
        )
        attach_jalali_calendar(row["opening_date"], self.font_family, self.theme_name)
        date_block.grid(row=1, column=3, sticky="ew", padx=4, pady=3)
        equivalent_host, row["equivalent"] = self._make_equivalent_strip(frame)
        row["equivalent_host"] = equivalent_host
        equivalent_host.pack(fill="x", padx=12, pady=(0, 6))
        self._bind_equivalent(row["opening_amount"], row["equivalent"])

        tk.Label(
            fields, text="مبالغ به واحد پول پایه ثبت می‌شوند.",
            font=(self.font_family, 7), bg=self.colors["input"],
            fg=self.colors["muted"], anchor="e", justify="right",
        ).grid(row=2, column=0, columnspan=4, sticky="ew", padx=4, pady=(2, 3))
        self.bank_rows.append(row)
        return row

    def _filter_banks(self, combo):
        try:
            query = combo.get()
            combo.configure(values=search_iranian_banks(query))
        except Exception:
            combo.configure(values=IRANIAN_BANKS)

    def _bind_equivalent(self, entry, label):
        def refresh(_event=None):
            self._refresh_equivalent(entry, label)
        entry.bind("<KeyRelease>", refresh, add="+")
        entry.bind("<<Paste>>", refresh, add="+")
        entry.bind("<FocusOut>", refresh, add="+")
        refresh()
        return refresh

    def _refresh_equivalent(self, entry, label):
        try:
            raw = to_standard_digits(entry.get()).replace(",", "").replace("٬", "").replace("،", "").replace(" ", "")
            amount = int(raw) if raw else 0
            currency = self.base_currency_var.get()
            if currency == "IRR":
                other = format_decimal_persian(convert_amount(amount, "IRR", "IRT"))
                label.configure(text="معادل {}".format(rtl_money_text(other, "تومان")))
            elif currency == "IRT":
                other = format_decimal_persian(convert_amount(amount, "IRT", "IRR"))
                label.configure(text="معادل {}".format(rtl_money_text(other, "ریال")))
            else:
                label.configure(text="")
        except Exception:
            label.configure(text="")

    def _collect_accounts(self):
        accounts = []
        for row in self.cashbox_rows:
            title = row["title"].get().strip()
            code = row["cashbox_code"].get().strip()
            amount = row["opening_amount"].get().strip()
            day = row["opening_date"].get().strip()
            if not title and not code and amount in ("", "۰", "0"):
                continue
            accounts.append({
                "account_kind": "cashbox", "title": title, "cashbox_code": code,
                "opening_amount": amount, "opening_date": day,
            })
        for row in self.bank_rows:
            values = [row[key].get().strip() for key in (
                "title", "bank_name", "account_number", "sheba", "branch_name", "opening_amount", "opening_date"
            )]
            if not any(values[:5]) and values[5] in ("", "۰", "0"):
                continue
            accounts.append({
                "account_kind": "bank", "title": values[0], "bank_name": values[1],
                "account_number": values[2], "sheba": values[3], "branch_name": values[4],
                "opening_amount": values[5], "opening_date": values[6],
                "account_type": row["account_type"].get().strip(),
            })
        return accounts

    def _build_footer(self):
        footer = tk.Frame(self.card, bg=self.colors["card"], height=44)
        # Reserve a permanent bottom action area; the scrollable body cannot
        # consume its space and push Save/Back outside the fixed card.
        footer.pack(side="bottom", fill="x", padx=22, pady=(1, 8))
        footer.pack_propagate(False)
        self.status_var = tk.StringVar(value="")
        # Keep primary actions visible at every Windows display scale: reserve
        # their width first, then let the status label use only the remaining
        # space. An expanding label packed first can push the action off-screen.
        if self.view_only:
            self.back_button = tk.Button(
                footer, text="بازگشت", command=self.on_cancel,
                font=(self.font_family, 8, "bold"), bg=self.colors["accent"], fg="#FFFFFF",
                activebackground=self.colors["navy_2"], activeforeground="#FFFFFF",
                relief="flat", bd=0, padx=9, pady=3, cursor="hand2",
            )
            self.back_button.pack(side="left", padx=4, pady=3)
        else:
            action_text = "ذخیره تنظیمات مالی و ورود به برنامه" if not self.edit_mode else "ثبت حساب‌های جدید و ذخیره تنظیمات"
            self.save_button = tk.Button(
                footer, text=action_text, command=self._submit,
                font=(self.font_family, 8, "bold"), bg=self.colors["accent"], fg="#FFFFFF",
                activebackground=self.colors["navy_2"], activeforeground="#FFFFFF",
                relief="flat", bd=0, padx=9, pady=3, cursor="hand2",
            )
            self.save_button.pack(side="left", padx=4, pady=3)
            if self.edit_mode and self.on_cancel:
                self.cancel_button = tk.Button(
                    footer, text="بازگشت", command=self.on_cancel,
                    font=(self.font_family, 8), bg=self.colors["accent_soft"], fg=self.colors["navy"],
                    relief="flat", bd=0, padx=7, pady=2, cursor="hand2",
                )
                self.cancel_button.pack(side="left", padx=4, pady=3)
        self.status_label = tk.Label(
            footer, textvariable=self.status_var, font=(self.font_family, 8),
            bg=self.colors["card"], fg=self.colors["danger"], anchor="e",
        )
        self.status_label.pack(side="right", fill="x", expand=True, padx=(6, 10))

    def _format_money(self, amount, currency):
        return rtl_money_text(format_decimal_persian(amount or 0), CURRENCY_TITLES.get(currency, ""))

    def _submit(self):
        base_currency = self.base_currency_var.get()
        if not base_currency:
            self.status_var.set("واحد پول پایه را انتخاب کنید.")
            return
        accounts = self._collect_accounts()
        try:
            self.service.save_configuration(base_currency, accounts, self.actor_user_id)
        except FinancialSetupValidationError as exc:
            self.status_var.set(str(exc))
            try:
                self.canvas.yview_moveto(0.7)
            except Exception:
                pass
            return
        except Exception:
            self.status_var.set("ذخیره تنظیمات مالی انجام نشد؛ اطلاعات را بررسی و دوباره تلاش کنید.")
            return
        messagebox.showinfo("ذخیره موفق", "تنظیمات مالی و حساب‌های واردشده با موفقیت ذخیره شدند.", parent=self.root)
        self.on_saved(self.service.get_configuration())
    def destroy(self):
        """Destroy the financial setup view without closing the app root."""
        try:
            self.frame.destroy()
        except tk.TclError:
            pass


