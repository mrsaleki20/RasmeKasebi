# -*- coding: utf-8 -*-
"""UI mixin for customer-club sales targets and notification drafts.

All editable prose fields use bind_stable_persian_input: digits are converted
one key at a time, regular text is not rewritten while typing, and pasted text
is normalized at the insertion point. Numeric target values accept localized
input and are parsed separately from display formatting.
"""
from datetime import date, datetime, timedelta
import time
from decimal import Decimal, InvalidOperation
import re
import uuid
import tkinter as tk
from tkinter import ttk, messagebox

from rasme_kasebi_persian.core.jalali import (
    format_local_jalali_datetime, gregorian_to_jalali, jalali_to_gregorian,
)
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_section, configure_rtl_combobox,
    _install_kodkhoda_tree_gridlines,
)
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_kasebi_persian.ui.persian_input import bind_grouped_amount_entry
from rasme_shared_core.customer_club_targets import (
    CustomerClubTargetsStore, CustomerClubNotificationsStore, CustomerClubCampaignStore,
    TARGET_TYPES, TARGET_PERIODS, DEFAULT_NOTIFICATION_TEMPLATE, DEFAULT_GOAL_ANNOUNCEMENT_TEMPLATE,
    list_customer_club_product_target_rows,
)
from rasme_shared_core.customer_club_auto_messages import (
    CustomerClubAutoMessagesStore, EVENT_DEFINITIONS, SYSTEM_MESSAGE_DEFINITIONS,
    read_auto_notification_status,
)
from rasme_shared_core.persian_text import (
    bind_stable_persian_input, normalize_persian_input_text,
    rtl_text_run, rtl_widget_text, strip_bidi_format_controls,
    to_persian_digits, to_standard_decimal_text,
)

TARGET_TYPE_LABELS = {
    "net_sales": "مبلغ فروش خالص",
    "invoice_count": "تعداد فاکتورهای قطعیِ دارای فروش خالص",
    "product_quantity": "مقدار کالای مشخص",
}
TARGET_TYPE_KEYS = {value: key for key, value in TARGET_TYPE_LABELS.items()}
TARGET_PERIOD_LABELS = {
    "jalali_month_current": "ماه شمسی جاری",
    "jalali_month_previous": "ماه شمسی قبل",
    "jalali_quarter_current": "سه‌ماههٔ شمسی جاری",
    "jalali_year_current": "سال شمسی جاری",
    "all_time": "تمام سوابق",
}
TARGET_PERIOD_KEYS = {value: key for key, value in TARGET_PERIOD_LABELS.items()}
CURRENCY_KEYS = {"تومان": "IRT", "ریال": "IRR"}
CURRENCY_LABELS = {value: key for key, value in CURRENCY_KEYS.items()}
ALLOWED_TEMPLATE_FIELDS = {"customer", "target", "progress", "remaining", "reward", "period"}
ALLOWED_GOAL_ANNOUNCEMENT_FIELDS = {"target", "target_value", "period", "reward", "basket"}


def _rtl_dropdown_option(value):
    """Render dropdown choices with the project's established RTL rules.

    Never inject RLI/PDI or other isolate controls into native ttk Combobox
    values: some classic Windows/Tk builds display these controls as visible
    symbols.  A leading RLM from ``rtl_text_run`` establishes the RTL base run,
    while ``rtl_widget_text`` applies the project's existing parenthesis rule
    only when a catalog name itself contains parentheses.  The human-facing
    choice labels below avoid explanatory parentheses altogether.

    Display labels are presentation-only. Mapping tables keep the original
    product, unit, and basket records, so these labels are never persisted as
    catalog values.
    """
    text = strip_bidi_format_controls(str(value or ""))
    text = text.replace("（", "(").replace("）", ")")
    # Use the same Windows/Tk punctuation convention already used by the
    # shared RTL renderer; no isolate controls are added to the option.
    text = rtl_widget_text(text) if "(" in text or ")" in text else text
    return rtl_text_run(text)


def _dropdown_mapping_value(mapping, value, default=None):
    """Find a combo choice by its displayed value, tolerating stripped bidi marks."""
    if not isinstance(mapping, dict):
        return default
    key = str(value or "")
    if key in mapping:
        return mapping[key]
    clean_key = strip_bidi_format_controls(key)
    for label, item in mapping.items():
        if strip_bidi_format_controls(str(label or "")) == clean_key:
            return item
    return default


def _decimal_input(value, label, integer_only=False):
    normalized = to_standard_decimal_text(value)
    try:
        parsed = Decimal(normalized)
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("{} را به‌صورت عدد معتبر وارد کن.".format(label))
    if not parsed.is_finite() or parsed <= 0:
        raise ValueError("{} باید بیشتر از صفر باشد.".format(label))
    if integer_only and parsed != parsed.to_integral_value():
        raise ValueError("{} باید عدد صحیح باشد.".format(label))
    return parsed


def _format_decimal(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        number = Decimal("0")
    canonical = format(number, "f")
    if "." in canonical:
        canonical = canonical.rstrip("0").rstrip(".")
    return to_persian_digits(canonical.replace(".", "٫"))


def _period_bounds(period_key, today=None):
    """Return ISO start and exclusive-end strings for a Solar Hijri period."""
    today = today or date.today()
    jalali_year, jalali_month, _jalali_day = gregorian_to_jalali(today)
    if period_key == "all_time":
        return None, None, TARGET_PERIOD_LABELS[period_key]

    if period_key == "jalali_month_current":
        start_year, start_month = jalali_year, jalali_month
        end_year, end_month = (jalali_year + 1, 1) if jalali_month == 12 else (jalali_year, jalali_month + 1)
    elif period_key == "jalali_month_previous":
        start_year, start_month = (jalali_year - 1, 12) if jalali_month == 1 else (jalali_year, jalali_month - 1)
        end_year, end_month = jalali_year, jalali_month
    elif period_key == "jalali_quarter_current":
        start_month = ((jalali_month - 1) // 3) * 3 + 1
        start_year = jalali_year
        end_year, end_month = (jalali_year + 1, 1) if start_month == 10 else (jalali_year, start_month + 3)
    elif period_key == "jalali_year_current":
        start_year, start_month = jalali_year, 1
        end_year, end_month = jalali_year + 1, 1
    else:
        raise ValueError("بازهٔ هدف معتبر نیست.")

    start = jalali_to_gregorian(start_year, start_month, 1).isoformat()
    end = jalali_to_gregorian(end_year, end_month, 1).isoformat()
    label = TARGET_PERIOD_LABELS[period_key]
    return start, end, label


def _date_in_period(value, start, end):
    day = str(value or "")[:10]
    if not day:
        return False
    return (not start or day >= start) and (not end or day < end)


class CustomerClubTargetsMixin(object):
    """Methods mixed into CustomerClubFrame; services/stores live on the owner."""

    def _build_targets_section(self):
        self.target_store = getattr(self, "target_store", None) or CustomerClubTargetsStore(self.data_directory)
        self.campaign_store = getattr(self, "campaign_store", None) or CustomerClubCampaignStore(self.data_directory)
        self._target_error = ""
        self._target_editing_id = ""
        section = build_kodkhoda_section(
            self.frame, "تعریف هدف فروش", self.font_family, self.theme_name, padx=8, pady=7,
        )
        section.pack(fill="x", padx=10, pady=6)
        tk.Label(
            section.content,
            text="هر هدف برای هر مشتری جداگانه بررسی می‌شود. فقط فاکتورهای قطعی و فعال و برگشت‌های تأییدشده در محاسبه اثر دارند.",
            bg=self.colors["surface"], fg=self.colors["muted"], font=(self.font_family, 9),
            anchor="e", justify="right", wraplength=1000,
        ).pack(fill="x", padx=8, pady=(4, 8))

        form = tk.Frame(section.content, bg=self.colors["surface"])
        form.pack(fill="x", padx=8, pady=(0, 8))
        form.grid_columnconfigure(0, weight=1)

        def label_row(row, text, widget):
            tk.Label(
                form, text=text, bg=self.colors["surface"], fg=self.colors["text"],
                font=(self.font_family, 9, "bold"), anchor="e", justify="right",
            ).grid(row=row, column=1, sticky="e", padx=(10, 4), pady=4)
            widget.grid(row=row, column=0, sticky="ew", padx=(4, 2), pady=4)

        self.target_name_var = tk.StringVar(value="")
        self.target_name_entry = ttk.Entry(form, textvariable=self.target_name_var, justify="right")
        bind_stable_persian_input(self.target_name_entry)
        label_row(0, "نام هدف", self.target_name_entry)

        self.target_type_var = tk.StringVar(value=TARGET_TYPE_LABELS["net_sales"])
        self.target_type_combo = ttk.Combobox(
            form, textvariable=self.target_type_var, values=list(TARGET_TYPE_KEYS),
            state="readonly", justify="right",
        )
        self.target_type_combo.bind("<<ComboboxSelected>>", self._on_target_type_changed, add="+")
        label_row(1, "نوع هدف", self.target_type_combo)

        self.target_value_var = tk.StringVar(value="۱۰۰۰۰۰۰۰")
        self.target_value_entry = ttk.Entry(form, textvariable=self.target_value_var, justify="right")
        bind_stable_persian_input(self.target_value_entry)
        label_row(2, "مقدار هدف (عدد)", self.target_value_entry)

        self.target_currency_var = tk.StringVar(value="تومان")
        self.target_currency_combo = ttk.Combobox(
            form, textvariable=self.target_currency_var, values=["تومان", "ریال"],
            state="readonly", justify="right",
        )
        label_row(3, "واحد پول (برای هدف مبلغی)", self.target_currency_combo)

        self.target_period_var = tk.StringVar(value=TARGET_PERIOD_LABELS["jalali_month_current"])
        self.target_period_combo = ttk.Combobox(
            form, textvariable=self.target_period_var, values=list(TARGET_PERIOD_KEYS),
            state="readonly", justify="right",
        )
        label_row(4, "بازهٔ هدف", self.target_period_combo)

        self.target_product_var = tk.StringVar(value="")
        self.target_product_combo = ttk.Combobox(
            form, textvariable=self.target_product_var, values=[], state="readonly", justify="right",
        )
        self.target_product_combo.bind("<<ComboboxSelected>>", self._on_target_product_changed, add="+")
        label_row(5, "کالا (برای هدف کالایی)", self.target_product_combo)

        self.target_unit_hint = tk.Label(
            form, text="برای هدف کالایی، مقدار بر اساس واحد پایهٔ کالا سنجیده می‌شود.",
            bg=self.colors["surface"], fg=self.colors["muted"], font=(self.font_family, 8),
            anchor="e", justify="right",
        )
        self.target_unit_hint.grid(row=6, column=0, columnspan=2, sticky="ew", padx=4, pady=(0, 3))

        self.target_reward_var = tk.StringVar(value="")
        self.target_reward_entry = ttk.Entry(form, textvariable=self.target_reward_var, justify="right")
        bind_stable_persian_input(self.target_reward_entry)
        label_row(7, "پاداش یا توضیح (اختیاری)", self.target_reward_entry)

        # Optional campaign sent together with the target. It is never sent silently:
        # the manager previews the recipient count and explicitly confirms enqueueing.
        self.target_announce_var = tk.BooleanVar(value=False)
        announce_row, self.target_announce_check, _announce_label = build_rtl_checkbox(
            form, "بعد از ثبت هدف، پیام معرفی برای اعضای ربات باشگاه آماده و قابل ارسال باشد",
            self.target_announce_var, self.font_family, bg=self.colors["surface"],
            fg=self.colors["text"], selectcolor=self.colors["background"], font_size=9,
            bold=True, padx=4, pady=3,
        )
        announce_row.grid(row=8, column=0, columnspan=2, sticky="e", padx=4, pady=(6, 2))
        tk.Label(
            form, text=rtl_text_run("متن معرفی هدف (متغیرهای مجاز: {target}، {target_value}، {period}، {reward}، {basket})"),
            bg=self.colors["surface"], fg=self.colors["text"], font=(self.font_family, 9, "bold"),
            anchor="e", justify="right",
        ).grid(row=9, column=0, columnspan=2, sticky="ew", padx=4, pady=(3, 2))
        self.target_announcement_text = tk.Text(
            form, height=4, wrap="word", undo=True, font=(self.font_family, 9),
            bg=self.colors.get("input", "#ffffff"), fg=self.colors["text"],
            insertbackground=self.colors["text"], relief="solid", bd=1,
        )
        self.target_announcement_text.grid(row=10, column=0, columnspan=2, sticky="ew", padx=4, pady=(0, 5))
        try:
            announcement_template = self.campaign_store.load().get(
                "goal_announcement_template", DEFAULT_GOAL_ANNOUNCEMENT_TEMPLATE,
            )
        except Exception:
            announcement_template = DEFAULT_GOAL_ANNOUNCEMENT_TEMPLATE
        self.target_announcement_text.insert("1.0", announcement_template)
        bind_stable_persian_input(self.target_announcement_text, convert_digits=True, normalize_letters=True)
        self.target_announcement_text.tag_configure("rasme_goal_announcement_rtl", justify="right")
        self.target_announcement_text.tag_add("rasme_goal_announcement_rtl", "1.0", "end")
        self.target_announcement_text.edit_modified(False)
        self.target_announcement_text.bind("<<Modified>>", self._apply_target_announcement_rtl, add="+")

        basket_row = tk.Frame(form, bg=self.colors["surface"])
        basket_row.grid(row=11, column=0, columnspan=2, sticky="ew", padx=4, pady=4)
        basket_row.grid_columnconfigure(0, weight=1)
        tk.Label(
            basket_row, text=rtl_text_run("سبد خرید همراه پیام (اختیاری)"),
            bg=self.colors["surface"], fg=self.colors["text"], font=(self.font_family, 9, "bold"),
            anchor="e", justify="right",
        ).grid(row=0, column=2, sticky="e", padx=(8, 3))
        self.target_basket_var = tk.StringVar(value="")
        self.target_basket_combo = ttk.Combobox(
            basket_row, textvariable=self.target_basket_var, values=[], state="readonly", justify="right",
        )
        self.target_basket_combo.grid(row=0, column=0, sticky="ew", padx=3)
        configure_rtl_combobox(self.target_basket_combo, self.font_family, 9, self.theme_name, self.colors)
        self.target_basket_by_label = {}
        self.target_basket_manage_button = build_kodkhoda_button(
            basket_row, "تعریف / مدیریت سبد", self._open_basket_manager,
            self.font_family, self.theme_name, width=17,
        )
        self.target_basket_manage_button.grid(row=0, column=1, padx=3)
        self.target_basket_send_button = build_kodkhoda_button(
            basket_row, "ارسال سبد انتخاب‌شده", self._send_selected_basket_from_targets,
            self.font_family, self.theme_name, width=19,
        )
        self.target_basket_send_button.grid(row=0, column=3, padx=3)
        self._refresh_campaign_basket_choices()

        actions = tk.Frame(section.content, bg=self.colors["surface"])
        actions.pack(fill="x", padx=8, pady=(0, 6))
        self.target_save_button = build_kodkhoda_button(
            actions, "ثبت هدف", self._save_target_form, self.font_family, self.theme_name, width=18,
        )
        self.target_save_button.pack(side="right", padx=3)
        self.target_clear_button = build_kodkhoda_button(
            actions, "هدف جدید / پاک‌کردن فرم", self._clear_target_form,
            self.font_family, self.theme_name, width=24,
        )
        self.target_clear_button.pack(side="right", padx=3)
        self.target_status = tk.Label(
            section.content, text="", bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e", justify="right", wraplength=1000,
        )
        self.target_status.pack(fill="x", padx=10, pady=(0, 6))

        list_section = build_kodkhoda_section(
            self.frame, "هدف‌های تعریف‌شده", self.font_family, self.theme_name, padx=8, pady=7,
        )
        list_section.pack(fill="x", padx=10, pady=6)
        columns = ("status", "period", "goal", "kind", "name")
        self.targets_tree = ttk.Treeview(list_section.content, columns=columns, show="headings", height=7)
        headings = {
            "status": ("وضعیت", 90), "period": ("بازه", 140), "goal": ("مقدار هدف", 160),
            "kind": ("نوع", 160), "name": ("نام هدف", 240),
        }
        for col in columns:
            title, width = headings[col]
            self.targets_tree.heading(col, text=title, anchor="e")
            self.targets_tree.column(col, width=width, minwidth=70, anchor="e", stretch=(col == "name"))
        self.targets_tree.pack(fill="x", padx=8, pady=6)
        _install_kodkhoda_tree_gridlines(self.targets_tree, self.colors)
        self.targets_tree.bind("<<TreeviewSelect>>", self._on_target_selected, add="+")
        target_actions = tk.Frame(list_section.content, bg=self.colors["surface"])
        target_actions.pack(fill="x", padx=8, pady=(0, 7))
        self.target_toggle_button = build_kodkhoda_button(
            target_actions, "فعال / غیرفعال‌کردن", self._toggle_selected_target,
            self.font_family, self.theme_name, width=19,
        )
        self.target_toggle_button.pack(side="right", padx=3)
        self.target_delete_button = build_kodkhoda_button(
            target_actions, "حذف هدف انتخاب‌شده", self._delete_selected_target,
            self.font_family, self.theme_name, width=20,
        )
        self.target_delete_button.pack(side="right", padx=3)
        self.target_refresh_button = build_kodkhoda_button(
            target_actions, "به‌روزرسانی پیشرفت مشتریان", self._refresh_selected_target_progress,
            self.font_family, self.theme_name, width=24,
        )
        self.target_refresh_button.pack(side="right", padx=3)

        progress_section = build_kodkhoda_section(
            self.frame, "پیشرفت مشتریان در هدف انتخاب‌شده", self.font_family, self.theme_name, padx=8, pady=7,
        )
        progress_section.pack(fill="x", padx=10, pady=6)
        # Keep the status line in a stable container. A single mixed-direction
        # Tk Label can reorder Persian words around multiple numeric runs on
        # older Windows/Tk builds, even with a leading RLM. The successful
        # progress sentence is therefore assembled from independent RTL labels.
        self.target_progress_status_container = tk.Frame(
            progress_section.content, bg=self.colors["surface"],
        )
        self.target_progress_status_container.pack(fill="x", padx=8, pady=(4, 5))
        self.target_progress_status = tk.Label(
            self.target_progress_status_container,
            text=rtl_text_run("برای دیدن پیشرفت، یک هدف را انتخاب کن."),
            bg=self.colors["surface"], fg=self.colors["muted"], font=(self.font_family, 9),
            anchor="e", justify="right", wraplength=1000,
        )
        self.target_progress_status.pack(fill="x", anchor="e")
        self.target_progress_summary_frame = tk.Frame(
            self.target_progress_status_container, bg=self.colors["surface"],
        )
        pcols = ("status", "remaining", "progress", "actual", "customer")
        self.target_progress_tree = ttk.Treeview(progress_section.content, columns=pcols, show="headings", height=9)
        pheads = {
            "status": ("وضعیت", 115), "remaining": ("مانده تا هدف", 150),
            "progress": ("پیشرفت", 100), "actual": ("عملکرد ثبت‌شده", 175),
            "customer": ("مشتری", 260),
        }
        for col in pcols:
            title, width = pheads[col]
            self.target_progress_tree.heading(col, text=title, anchor="e")
            self.target_progress_tree.column(col, width=width, minwidth=70, anchor="e", stretch=(col == "customer"))
        self.target_progress_tree.pack(fill="x", padx=8, pady=(0, 8))
        _install_kodkhoda_tree_gridlines(self.target_progress_tree, self.colors)

        try:
            self._reload_target_products()
        except Exception as exc:
            self.target_status.configure(text="فهرست کالاها خوانده نشد: {}".format(str(exc)[:240]),
                                         fg=self.colors.get("danger", "#b91c1c"))
        if not self.can_configure_points:
            for widget in (self.target_name_entry, self.target_value_entry, self.target_reward_entry,
                           self.target_type_combo, self.target_currency_combo, self.target_period_combo,
                           self.target_product_combo, self.target_save_button, self.target_clear_button,
                           self.target_toggle_button, self.target_delete_button, self.target_announce_check,
                           self.target_announcement_text, self.target_basket_combo,
                           self.target_basket_manage_button, self.target_basket_send_button):
                try:
                    widget.configure(state="disabled")
                except tk.TclError:
                    pass
            self.target_status.configure(text="برای تعریف یا تغییر هدف، دسترسی تنظیمات سیستم لازم است.",
                                         fg=self.colors["muted"])

    def _apply_target_announcement_rtl(self, _event=None):
        widget = getattr(self, "target_announcement_text", None)
        if widget is None:
            return None
        try:
            widget.tag_configure("rasme_goal_announcement_rtl", justify="right")
            widget.tag_add("rasme_goal_announcement_rtl", "1.0", "end")
            if widget.edit_modified():
                widget.edit_modified(False)
        except tk.TclError:
            return None
        return None

    def _refresh_campaign_basket_choices(self, selected_id=""):
        combo = getattr(self, "target_basket_combo", None)
        if combo is None:
            return
        self.target_basket_by_label = {}
        values = []
        try:
            baskets = self.campaign_store.load().get("baskets", [])
        except Exception as exc:
            try:
                self.target_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))
            except Exception:
                pass
            baskets = []
        for basket in baskets:
            label = "{}، {} قلم".format(
                basket.get("name") or "سبد بدون نام",
                to_persian_digits(len(basket.get("items") or [])),
            )
            display_label = _rtl_dropdown_option(label)
            if display_label in self.target_basket_by_label:
                label = "{} — کد {}".format(label, str(basket.get("basket_id") or "")[:6])
                display_label = _rtl_dropdown_option(label)
            self.target_basket_by_label[display_label] = basket
            values.append(display_label)
        combo.configure(values=values)
        selected = next((label for label, item in self.target_basket_by_label.items()
                         if selected_id and str(item.get("basket_id")) == str(selected_id)), "")
        if selected:
            self.target_basket_var.set(selected)
        elif _dropdown_mapping_value(self.target_basket_by_label, self.target_basket_var.get()) is None:
            self.target_basket_var.set("")

    def _selected_basket(self):
        basket_var = getattr(self, "target_basket_var", None)
        label = str(basket_var.get() if basket_var is not None else "")
        return _dropdown_mapping_value(getattr(self, "target_basket_by_label", {}), label)

    def _format_basket_for_message(self, basket):
        if not basket:
            return ""
        name = str(basket.get("name") or "سبد خرید پیشنهادی")
        lines = ["🛍️ سبد خرید پیشنهادی: {}".format(name)]
        description = str(basket.get("description") or "").strip()
        if description:
            lines.append(description)
        items = list(basket.get("items") or [])
        priced_total = Decimal("0")
        all_priced = bool(items)
        for item in items:
            try:
                quantity = Decimal(str(item.get("quantity") or "0"))
            except (InvalidOperation, TypeError, ValueError):
                quantity = Decimal("0")
            label = "• {}: {} {}".format(
                str(item.get("product_name") or "کالا"), _format_decimal(quantity),
                str(item.get("unit_name") or "واحد"),
            )
            price_text = str(item.get("unit_price") or "").strip()
            if price_text:
                try:
                    price = Decimal(price_text)
                    line_total = price * quantity
                    priced_total += line_total
                    label += "؛ قیمت پیشنهادی واحد: {} تومان".format(
                        to_persian_digits("{:,}".format(int(price)).replace(",", "٬"))
                        if price == price.to_integral_value() else _format_decimal(price)
                    )
                except (InvalidOperation, TypeError, ValueError):
                    all_priced = False
            else:
                all_priced = False
            lines.append(label)
        if all_priced:
            total_text = (to_persian_digits("{:,}".format(int(priced_total)).replace(",", "٬"))
                          if priced_total == priced_total.to_integral_value() else _format_decimal(priced_total))
            lines.append("جمع قیمت‌های پیشنهادی: {} تومان".format(total_text))
        lines.append("برای بررسی شرایط خرید، با فروشگاه تماس بگیر.")
        return "\n".join(lines)

    def _validate_goal_announcement_template(self, template):
        if not template:
            raise ValueError("متن معرفی هدف را وارد کن.")
        if len(template) > 3000:
            raise ValueError("متن معرفی هدف حداکثر می‌تواند ۳۰۰۰ نویسه باشد.")
        fields = re.findall(r"\{([^{}]+)\}", template)
        unknown = sorted(set(fields) - ALLOWED_GOAL_ANNOUNCEMENT_FIELDS)
        if unknown:
            raise ValueError("متغیر نامعتبر در متن معرفی هدف: {}".format("، ".join(unknown)))
        leftover = re.sub(r"\{[^{}]+\}", "", template)
        if "{" in leftover or "}" in leftover:
            raise ValueError("یکی از متغیرهای متن معرفی هدف ناقص است.")

    def _render_goal_announcement(self, template, target, basket=None):
        period = TARGET_PERIOD_LABELS.get(target.get("period"), str(target.get("period") or "بازهٔ انتخاب‌شده"))
        reward = str(target.get("reward_text") or "پاداش جداگانه‌ای برای این هدف تعریف نشده است.")
        basket_text = self._format_basket_for_message(basket) if basket else ""
        values = {
            "target": str(target.get("name") or "هدف فروش"),
            "target_value": self._format_target_measure(target, Decimal(str(target.get("target_value") or "0"))),
            "period": period, "reward": reward, "basket": basket_text,
        }
        self._validate_goal_announcement_template(template)
        try:
            message = normalize_persian_input_text(template.format(**values), convert_digits=True)
        except (KeyError, ValueError, IndexError) as exc:
            raise ValueError("متن معرفی هدف با متغیرها هماهنگ نیست: {}".format(str(exc)))
        if basket and "{basket}" not in template:
            message = message.rstrip() + "\n\n" + basket_text
        message = strip_bidi_format_controls(message).strip()
        if not message or len(message) > 3500:
            raise ValueError("متن نهایی پیام باید بین ۱ تا ۳۵۰۰ نویسه باشد.")
        return message

    def _set_campaign_status(self, text, fg=None, external_label=None):
        label = external_label
        if label is None:
            if getattr(self, "_page_mode", "") == "notifications" and hasattr(self, "notification_status"):
                self._set_notification_status(text=text, fg=fg or self.colors["muted"])
                return
            label = getattr(self, "target_status", None)
        if label is not None:
            try:
                label.configure(text=rtl_text_run(strip_bidi_format_controls(str(text or ""))),
                                fg=fg or self.colors["muted"])
            except tk.TclError:
                pass

    def _club_campaign_contacts(self):
        runtime = getattr(self, "customer_club_bot_runtime", None)
        service = getattr(runtime, "messaging_service", None) if runtime is not None else None
        if runtime is None or service is None:
            raise ValueError("اتصال ربات باشگاه در دسترس نیست؛ پیام به‌صورت پیش‌نویس نگه داشته شد.")
        settings = runtime.public_settings()
        if not settings.get("active") or not settings.get("write_allowed"):
            raise ValueError("ربات باشگاه فعال و آمادهٔ ارسال نیست؛ تنظیمات ربات و مجوز ماژول را بررسی کن.")
        contacts = service.list_contacts()
        linked = [item for item in contacts or () if str(item.get("party_id") or "").strip()
                  and str(item.get("chat_id") or "").strip() and str(item.get("phone") or "").strip()]
        if not linked:
            raise ValueError("هنوز هیچ مشتریِ تأییدشده‌ای به ربات باشگاه متصل نیست؛ پیام در پیش‌نویس می‌ماند.")
        return service, linked

    def _queue_club_campaign(self, campaign_id, parent=None, confirm=True, status_label=None):
        if not self.can_configure_points:
            raise ValueError("برای ارسال پیام گروهی، دسترسی تنظیمات سیستم لازم است.")
        campaign = self.campaign_store.get_campaign(campaign_id)
        if not campaign:
            raise ValueError("پیش‌نویس پیام گروهی پیدا نشد.")
        if str(campaign.get("status") or "").startswith(("در صف ارسال", "قبلاً در صف")):
            self._set_campaign_status("این پیام قبلاً در صف ارسال قرار گرفته است؛ ارسال دوباره ساخته نشد.",
                                      self.colors.get("success", "#287c58"), status_label)
            return {"queued": 0, "already_queued": 1, "recipient_count": 1}
        try:
            service, linked = self._club_campaign_contacts()
        except Exception as exc:
            self.campaign_store.update_campaign(campaign_id, status="پیش‌نویس؛ ارسال نشده", error=str(exc))
            self._set_campaign_status(str(exc), self.colors.get("danger", "#b91c1c"), status_label)
            if hasattr(self, "campaign_history_tree"):
                self._refresh_campaign_history()
            return None
        if confirm:
            question = (
                "این پیام برای {} مشتریِ متصل و تأییدشده به ربات باشگاه در صف ارسال قرار بگیرد؟\n\n"
                "ارسال از ربات باشگاه انجام می‌شود، نه ربات اطلاع‌رسانی.\n"
                "این پیام ممکن است جنبهٔ تبلیغاتی داشته باشد؛ متن نهایی را قبل از تأیید بررسی کن.\n\n"
                "متن پیام:\n--------------------\n{}"
            ).format(to_persian_digits(len(linked)), campaign.get("message") or "")
            if not messagebox.askyesno("تأیید ارسال پیام باشگاه", question,
                                       parent=parent or self.frame.winfo_toplevel()):
                self._set_campaign_status("پیام به‌صورت پیش‌نویس باقی ماند؛ ارسال انجام نشد.",
                                          self.colors["muted"], status_label)
                return None
        try:
            result = service.enqueue_for_linked_contacts(
                campaign.get("message"), campaign_id,
                category="club_campaign", actor=self.actor_name,
            )
            queued = int(result.get("queued") or 0)
            already = int(result.get("already_queued") or 0)
            status = "در صف ارسال: {} مشتری".format(to_persian_digits(queued)) if queued else "قبلاً در صف ارسال قرار گرفته است"
            self.campaign_store.update_campaign(
                campaign_id, status=status, queued_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                queued_count=queued, already_queued_count=already, error="",
            )
            self._set_campaign_status(
                "پیام در صف ربات باشگاه قرار گرفت؛ {} مورد تازه و {} مورد قبلاً ثبت‌شده بود. ارسال شبکه‌ای در صف پس‌زمینه انجام می‌شود.".format(
                    to_persian_digits(queued), to_persian_digits(already)),
                self.colors.get("success", "#287c58"), status_label,
            )
            if hasattr(self, "campaign_history_tree"):
                self._refresh_campaign_history()
            return result
        except Exception as exc:
            self.campaign_store.update_campaign(campaign_id, status="پیش‌نویس؛ ارسال نشده", error=str(exc))
            self._set_campaign_status(str(exc), self.colors.get("danger", "#b91c1c"), status_label)
            if hasattr(self, "campaign_history_tree"):
                self._refresh_campaign_history()
            return None

    def _send_selected_basket_from_targets(self):
        basket = self._selected_basket()
        if not basket:
            self._set_campaign_status("اول یک سبد خرید تعریف‌شده را انتخاب کن.", self.colors["muted"])
            return
        self._create_and_send_basket_campaign(basket, parent=self.frame.winfo_toplevel())

    def _create_and_send_basket_campaign(self, basket, parent=None, status_label=None):
        try:
            campaign_id = str(basket.get("campaign_id") or uuid.uuid4().hex)
            message = self._format_basket_for_message(basket)
            campaign, created = self.campaign_store.create_campaign({
                "campaign_id": campaign_id, "kind": "basket", "title": "سبد خرید: {}".format(basket.get("name") or "بدون نام"),
                "object_id": str(basket.get("basket_id") or ""), "basket_id": str(basket.get("basket_id") or ""),
                "message": message,
            })
            if not basket.get("campaign_id"):
                self.campaign_store.set_basket_campaign_id(basket["basket_id"], campaign_id)
                self._refresh_campaign_basket_choices(selected_id=basket["basket_id"])
            if not created and str(campaign.get("status") or "").startswith(("در صف ارسال", "قبلاً در صف")):
                self._set_campaign_status("این سبد قبلاً برای ارسال ثبت شده است. برای ارسال دوباره، سبد را ویرایش و ذخیره کن.",
                                          self.colors.get("success", "#287c58"), status_label)
                return campaign
            return self._queue_club_campaign(campaign_id, parent=parent, confirm=True, status_label=status_label)
        except Exception as exc:
            self._set_campaign_status(str(exc), self.colors.get("danger", "#b91c1c"), status_label)
            return None

    def _open_basket_manager(self):
        if not self.can_configure_points:
            self._set_campaign_status("برای تعریف سبد خرید، دسترسی تنظیمات سیستم لازم است.", self.colors.get("danger", "#b91c1c"))
            return
        dialog = tk.Toplevel(self.frame.winfo_toplevel())
        dialog.title("تعریف سبد خرید پیشنهادی")
        dialog.transient(self.frame.winfo_toplevel())
        # Fit the dialog inside the usable screen area, including title bar and taskbar.
        try:
            screen_width = int(dialog.winfo_screenwidth())
            screen_height = int(dialog.winfo_screenheight())
            width = max(640, min(900, screen_width - 80))
            height = max(430, min(650, screen_height - 125))
            dialog.update_idletasks()
            x = max(0, (screen_width - width) // 2)
            y = max(0, (screen_height - height) // 2 - 12)
            dialog.geometry("{}x{}+{}+{}".format(width, height, x, y))
            dialog.minsize(min(680, width), min(450, height))
        except (tk.TclError, TypeError, ValueError):
            pass
        dialog.configure(bg=self.colors["background"])
        try:
            dialog.grab_set()
        except tk.TclError:
            pass
        tk.Label(dialog, text=rtl_text_run("سبد خرید پیشنهادی برای اعضای باشگاه"),
                 bg=self.colors["background"], fg=self.colors["text"],
                 font=(self.font_family, 12, "bold"), anchor="e").pack(fill="x", padx=14, pady=(12, 8))
        body = tk.Frame(dialog, bg=self.colors["background"])
        body.pack(fill="both", expand=True, padx=12, pady=4)
        body.grid_columnconfigure(0, weight=1)

        saved_baskets = self.campaign_store.load().get("baskets", [])
        basket_var = getattr(self, "target_basket_var", None)
        selected_label = basket_var.get() if basket_var is not None else ""
        selected_basket = _dropdown_mapping_value(getattr(self, "target_basket_by_label", {}), selected_label, {}) or {}
        wanted_id = str(selected_basket.get("basket_id") or "")
        basket_holder = {"id": wanted_id if any(x.get("basket_id") == wanted_id for x in saved_baskets) else ""}
        current_items = []
        products_by_label = {}
        product_labels = []
        if self.catalog_service is not None:
            try:
                for product in self.catalog_service.list_products(active_only=True) or []:
                    product_id = str(product.get("id") or "").strip()
                    product_name = strip_bidi_format_controls(str(product.get("name") or "").strip())
                    unit_name = strip_bidi_format_controls(str(product.get("base_unit_name") or "").strip())
                    if not product_id or not product_name:
                        continue
                    label = "{}، واحد: {}".format(product_name, unit_name or "مشخص نیست")
                    display_label = _rtl_dropdown_option(label)
                    products_by_label[display_label] = {"product_id": product_id, "product_name": product_name,
                                                        "unit_name": unit_name or "واحد"}
                    product_labels.append(display_label)
            except Exception as exc:
                messagebox.showwarning("فهرست کالاها", "فهرست کالاها خوانده نشد: {}".format(str(exc)[:240]), parent=dialog)
        elif not saved_baskets:
            messagebox.showwarning("فهرست کالاها", "سرویس کالا در دسترس نیست؛ برای ساخت سبد جدید، فهرست کالا لازم است.", parent=dialog)

        # Basket units are presentation choices, independent of each product's base/packaging unit.
        unit_label_to_name = {}
        unit_name_to_label = {}
        try:
            list_units = getattr(self.catalog_service, "list_units", None)
            available_units = list_units(active_only=True) if callable(list_units) else []
        except Exception:
            available_units = []
        for unit in available_units or []:
            unit_name = strip_bidi_format_controls(str(unit.get("name") or "").strip())
            if not unit_name:
                continue
            unit_label = unit_name
            symbol = strip_bidi_format_controls(str(unit.get("symbol") or "").strip())
            if symbol and symbol != unit_name:
                unit_label = "{}، نماد: {}".format(unit_name, symbol)
            unit_label_to_name[unit_label] = unit_name
            unit_name_to_label.setdefault(unit_name, unit_label)
        # Preserve a product's saved base unit as a valid default even if it is
        # no longer in the active unit list; the manager still allows any active unit.
        for product in products_by_label.values():
            unit_name = strip_bidi_format_controls(str(product.get("unit_name") or "").strip())
            if unit_name and unit_name not in unit_name_to_label:
                unit_label_to_name[unit_name] = unit_name
                unit_name_to_label[unit_name] = unit_name
        if not unit_label_to_name:
            unit_label_to_name["واحد"] = "واحد"
            unit_name_to_label["واحد"] = "واحد"
        unit_display_to_name = {}
        for logical_label, canonical_name in unit_label_to_name.items():
            display_label = _rtl_dropdown_option(logical_label)
            unit_display_to_name[display_label] = canonical_name
            unit_display_to_name[strip_bidi_format_controls(display_label)] = canonical_name

        fields = tk.Frame(body, bg=self.colors["surface"], highlightbackground=self.colors.get("border", "#cbd5e1"), highlightthickness=1)
        fields.pack(fill="x", pady=(0, 7))
        name_var = tk.StringVar(value="")
        desc_var = tk.StringVar(value="")
        product_var = tk.StringVar(value=product_labels[0] if product_labels else "")
        default_product = _dropdown_mapping_value(products_by_label, product_var.get(), {}) or {}
        default_unit_name = str(default_product.get("unit_name") or "واحد")
        unit_var = tk.StringVar(value=_rtl_dropdown_option(unit_name_to_label.get(default_unit_name, default_unit_name)))
        quantity_var = tk.StringVar(value="۱")
        price_var = tk.StringVar(value="")
        tk.Label(fields, text="نام سبد", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9, "bold"), anchor="e").grid(row=0, column=1, sticky="e", padx=7, pady=4)
        name_entry = ttk.Entry(fields, textvariable=name_var, justify="right")
        name_entry.grid(row=0, column=0, sticky="ew", padx=7, pady=4)
        tk.Label(fields, text="توضیح کوتاه (اختیاری)", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9, "bold"), anchor="e").grid(row=1, column=1, sticky="e", padx=7, pady=4)
        desc_entry = ttk.Entry(fields, textvariable=desc_var, justify="right")
        desc_entry.grid(row=1, column=0, sticky="ew", padx=7, pady=4)
        fields.grid_columnconfigure(0, weight=1)
        bind_stable_persian_input(name_entry)
        bind_stable_persian_input(desc_entry)

        add_frame = tk.Frame(fields, bg=self.colors["surface"])
        add_frame.grid(row=2, column=0, columnspan=2, sticky="ew", padx=7, pady=(4, 7))
        add_frame.grid_columnconfigure(0, weight=1)

        # Keep the product picker, quantity label, and quantity entry in one
        # compact RTL row.  The nested frame prevents the product combobox width
        # from expanding the unit and price controls on the rows below.
        product_row = tk.Frame(add_frame, bg=self.colors["surface"])
        product_row.grid(row=0, column=0, columnspan=5, sticky="ew", padx=0, pady=3)
        product_row.grid_columnconfigure(0, weight=1)
        tk.Label(product_row, text="نام کالا", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9), anchor="e").grid(row=0, column=4, sticky="e", padx=3)
        product_combo = ttk.Combobox(product_row, textvariable=product_var, values=product_labels,
                                     state="readonly" if product_labels else "disabled", justify="right", width=32)
        product_combo.grid(row=0, column=3, sticky="ew", padx=3, pady=3)
        configure_rtl_combobox(product_combo, self.font_family, 9, self.theme_name, self.colors)
        tk.Label(product_row, text="مقدار", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9), anchor="e").grid(row=0, column=2, padx=3)
        quantity_entry = ttk.Entry(product_row, textvariable=quantity_var, width=9, justify="right")
        quantity_entry.grid(row=0, column=1, padx=3)
        tk.Label(add_frame, text="واحد اندازه‌گیری", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9), anchor="e").grid(row=1, column=4, sticky="e", padx=3, pady=3)
        unit_combo = ttk.Combobox(add_frame, textvariable=unit_var,
                                  values=[_rtl_dropdown_option(label) for label in unit_label_to_name],
                                  state="normal", justify="right", width=18)
        unit_combo.grid(row=1, column=3, sticky="ew", padx=3, pady=3)
        configure_rtl_combobox(unit_combo, self.font_family, 9, self.theme_name, self.colors)
        bind_stable_persian_input(unit_combo)

        tk.Label(add_frame, text="قیمت پیشنهادی", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 8), anchor="e").grid(row=2, column=4, sticky="e", padx=3, pady=3)
        price_entry = ttk.Entry(add_frame, textvariable=price_var, width=14, justify="right")
        price_entry.grid(row=2, column=3, sticky="ew", padx=3, pady=3)
        tk.Label(add_frame, text="تومان", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9), anchor="e").grid(row=2, column=2, sticky="e", padx=3, pady=3)
        add_frame.grid_columnconfigure(3, weight=0)
        bind_stable_persian_input(quantity_entry)
        # This is a numeric-only money field: group thousands live while keeping
        # the logical caret position, and keep Persian digits in the input.
        bind_grouped_amount_entry(price_entry)

        def _default_unit_for_selected_product(_event=None):
            selected_product = _dropdown_mapping_value(products_by_label, product_var.get()) or {}
            base_unit = str(selected_product.get("unit_name") or "").strip()
            if base_unit:
                unit_var.set(_rtl_dropdown_option(unit_name_to_label.get(base_unit, base_unit)))
            return None

        product_combo.bind("<<ComboboxSelected>>", _default_unit_for_selected_product, add="+")

        columns = ("price", "quantity", "unit", "product")
        tree = ttk.Treeview(body, columns=columns, show="headings", height=6)
        headers = {"price": ("قیمت پیشنهادی واحد", 150), "quantity": ("مقدار", 100),
                   "unit": ("واحد", 100), "product": ("کالا", 360)}
        for col in columns:
            title, width = headers[col]
            tree.heading(col, text=rtl_text_run(title), anchor="e")
            tree.column(col, width=width, minwidth=60, anchor="e", stretch=(col == "product"))
        tree.pack(fill="both", expand=True, pady=4)
        _install_kodkhoda_tree_gridlines(tree, self.colors)
        status = tk.Label(body, text="", bg=self.colors["background"], fg=self.colors["muted"],
                          font=(self.font_family, 9), anchor="e", justify="right", wraplength=760)
        status.pack(fill="x", pady=3)

        def refresh_items():
            tree.delete(*tree.get_children())
            for index, item in enumerate(current_items):
                price = item.get("unit_price")
                price_label = (to_persian_digits("{:,}".format(int(Decimal(price))).replace(",", "٬"))
                               if price and Decimal(price) == Decimal(price).to_integral_value()
                               else (_format_decimal(price) if price else "—"))
                tree.insert("", "end", iid=str(index), values=tuple(rtl_text_run(v) for v in (
                    price_label, _format_decimal(item["quantity"]), item.get("unit_name") or "واحد",
                    item.get("product_name") or "کالا")))
            refresh = getattr(tree, "_kodkhoda_gridlines_refresh", None)
            if callable(refresh):
                refresh()

        def add_item():
            product = _dropdown_mapping_value(products_by_label, product_var.get())
            if not product:
                status.configure(text=rtl_text_run("یک کالای معتبر انتخاب کن."), fg=self.colors.get("danger", "#b91c1c"))
                return
            raw_unit_label = strip_bidi_format_controls(str(unit_var.get() or "")).strip()
            selected_unit_label = strip_bidi_format_controls(
                normalize_persian_input_text(raw_unit_label, convert_digits=True)
            ).strip()
            selected_unit_name = str(
                unit_display_to_name.get(str(unit_var.get() or "").strip())
                or unit_display_to_name.get(raw_unit_label)
                or unit_label_to_name.get(raw_unit_label)
                or unit_label_to_name.get(selected_unit_label)
                or selected_unit_label
            ).strip()
            if not selected_unit_name:
                status.configure(text=rtl_text_run("واحد اندازه‌گیری را انتخاب کن یا بنویس."), fg=self.colors.get("danger", "#b91c1c"))
                return
            try:
                quantity = _decimal_input(quantity_var.get(), "مقدار کالا")
                price_text = to_standard_decimal_text(price_var.get())
                if price_text:
                    price = Decimal(price_text)
                    if not price.is_finite() or price < 0:
                        raise ValueError("قیمت پیشنهادی نمی‌تواند منفی باشد.")
                    price_text = format(price, "f")
                current_items.append({"product_id": product["product_id"], "product_name": product["product_name"],
                                      "unit_name": selected_unit_name, "quantity": format(quantity, "f"),
                                      "unit_price": price_text})
                refresh_items()
                quantity_var.set("۱")
                price_var.set("")
                status.configure(text=rtl_text_run("کالا به سبد اضافه شد."), fg=self.colors.get("success", "#287c58"))
            except Exception as exc:
                status.configure(text=rtl_text_run(str(exc)), fg=self.colors.get("danger", "#b91c1c"))

        def remove_item():
            selected = tree.selection()
            if not selected:
                return
            try:
                current_items.pop(int(selected[0]))
            except (ValueError, IndexError):
                return
            refresh_items()

        def load_selected_basket():
            basket = next((item for item in self.campaign_store.load().get("baskets", [])
                           if item.get("basket_id") == basket_holder["id"]), None)
            if not basket:
                name_var.set("")
                desc_var.set("")
                current_items[:] = []
                refresh_items()
                return
            name_var.set(basket.get("name") or "")
            desc_var.set(basket.get("description") or "")
            current_items[:] = [dict(item) for item in basket.get("items", [])]
            refresh_items()

        def save_current(show_message=True):
            try:
                saved = self.campaign_store.save_basket({
                    "basket_id": basket_holder["id"], "name": name_var.get(), "description": desc_var.get(),
                    "items": current_items,
                })
                basket_holder["id"] = saved["basket_id"]
                self._refresh_campaign_basket_choices(selected_id=saved["basket_id"])
                status.configure(text=rtl_text_run("سبد خرید ذخیره شد؛ هنوز برای اعضای باشگاه ارسال نشده است."),
                                 fg=self.colors.get("success", "#287c58"))
                if show_message:
                    messagebox.showinfo("سبد خرید", "سبد خرید ذخیره شد.", parent=dialog)
                return saved
            except Exception as exc:
                status.configure(text=rtl_text_run(str(exc)), fg=self.colors.get("danger", "#b91c1c"))
                return None

        def delete_current():
            if not basket_holder["id"]:
                status.configure(text=rtl_text_run("اول یک سبد ذخیره‌شده را بارگذاری کن."), fg=self.colors["muted"])
                return
            if not messagebox.askyesno("حذف سبد خرید", "سبد انتخاب‌شده حذف شود؟", parent=dialog):
                return
            try:
                self.campaign_store.delete_basket(basket_holder["id"])
                basket_holder["id"] = ""
                name_var.set("")
                desc_var.set("")
                current_items[:] = []
                refresh_items()
                self._refresh_campaign_basket_choices()
                status.configure(text=rtl_text_run("سبد خرید حذف شد."), fg=self.colors.get("success", "#287c58"))
            except Exception as exc:
                status.configure(text=rtl_text_run(str(exc)), fg=self.colors.get("danger", "#b91c1c"))

        def new_basket():
            basket_holder["id"] = ""
            name_var.set("")
            desc_var.set("")
            current_items[:] = []
            refresh_items()
            status.configure(text=rtl_text_run("سبد جدید آمادهٔ تعریف است."), fg=self.colors["muted"])

        # Keep every action on one fixed footer row. Short, clear labels and
        # compact button widths let the row fit both the normal and minimum dialog.
        toolbar = tk.Frame(dialog, bg=self.colors["background"])
        toolbar.pack(side="bottom", fill="x", padx=8, pady=(4, 10), before=body)
        build_kodkhoda_button(toolbar, "افزودن کالا", add_item, self.font_family, self.theme_name, width=11).pack(side="right", padx=2)
        build_kodkhoda_button(toolbar, "حذف قلم", remove_item, self.font_family, self.theme_name, width=9).pack(side="right", padx=2)
        build_kodkhoda_button(toolbar, "سبد جدید", new_basket, self.font_family, self.theme_name, width=9).pack(side="right", padx=2)
        build_kodkhoda_button(toolbar, "ذخیرهٔ سبد", save_current, self.font_family, self.theme_name, width=10).pack(side="right", padx=2)
        build_kodkhoda_button(toolbar, "حذف سبد", delete_current, self.font_family, self.theme_name, width=8).pack(side="right", padx=2)
        build_kodkhoda_button(toolbar, "ارسال برای اعضا", lambda: self._send_basket_from_dialog(save_current(show_message=False), dialog, status),
                              self.font_family, self.theme_name, width=15).pack(side="right", padx=2)
        build_kodkhoda_button(toolbar, "بستن", dialog.destroy, self.font_family, self.theme_name, width=5).pack(side="right", padx=2)
        load_selected_basket()
        try:
            dialog.update_idletasks()
            screen_width = int(dialog.winfo_screenwidth())
            screen_height = int(dialog.winfo_screenheight())
            actual_width = min(900, max(640, screen_width - 80))
            actual_height = min(650, max(430, screen_height - 125))
            x = max(0, (screen_width - actual_width) // 2)
            y = max(0, (screen_height - actual_height) // 2 - 12)
            dialog.geometry("{}x{}+{}+{}".format(actual_width, actual_height, x, y))
            dialog.minsize(min(680, actual_width), min(450, actual_height))
            dialog.grab_set()
        except (tk.TclError, TypeError, ValueError):
            pass

    def _send_basket_from_dialog(self, basket, parent, status_label):
        if not basket:
            return
        self._create_and_send_basket_campaign(basket, parent=parent, status_label=status_label)

    def _refresh_campaign_history(self):
        tree = getattr(self, "campaign_history_tree", None)
        if tree is None:
            return
        try:
            campaigns = self.campaign_store.load().get("campaigns", [])
        except Exception as exc:
            self._set_notification_status(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))
            return
        tree.delete(*tree.get_children())
        for item in reversed(campaigns):
            kind = {"target": "معرفی هدف", "basket": "سبد خرید", "message": "پیام گروهی"}.get(item.get("kind"), "پیام گروهی")
            created = format_local_jalali_datetime(item.get("created_at"), date_only=False) if item.get("created_at") else "—"
            count = to_persian_digits(item.get("queued_count") or 0)
            tree.insert("", "end", iid=item["campaign_id"], values=tuple(rtl_text_run(v) for v in (
                item.get("status") or "پیش‌نویس؛ ارسال نشده", count, kind, created, item.get("title") or "کمپین باشگاه")))
        refresh = getattr(tree, "_kodkhoda_gridlines_refresh", None)
        if callable(refresh):
            refresh()

    def _send_selected_club_campaign(self):
        if not self.can_configure_points:
            return
        tree = getattr(self, "campaign_history_tree", None)
        selected = tree.selection() if tree is not None else ()
        if not selected:
            self._set_notification_status(text="یک پیام گروهی یا پیش‌نویس سبد خرید را انتخاب کن.", fg=self.colors["muted"])
            return
        self._queue_club_campaign(str(selected[0]), confirm=True)

    def _reload_target_products(self):
        self.target_product_by_label = {}
        logical_labels = set()
        values = []
        if self.catalog_service is not None:
            reader = getattr(self.catalog_service, "list_products", None)
            if callable(reader):
                for item in reader(active_only=True) or []:
                    product_id = str(item.get("id") or "").strip()
                    name = strip_bidi_format_controls(str(item.get("name") or "").strip())
                    unit = strip_bidi_format_controls(str(item.get("base_unit_name") or "").strip())
                    if not product_id or not name:
                        continue
                    label = "{}، واحد پایه: {}".format(name, unit or "مشخص نیست")
                    if label in logical_labels:
                        label = "{} — کد کالا: {}".format(label, product_id[:8])
                    logical_labels.add(label)
                    display_label = _rtl_dropdown_option(label)
                    self.target_product_by_label[display_label] = {
                        "product_id": product_id, "product_name": name,
                        "unit_name": unit,
                    }
                    values.append(display_label)
        self.target_product_combo.configure(values=values)
        if _dropdown_mapping_value(self.target_product_by_label, self.target_product_var.get()) is None:
            self.target_product_var.set(values[0] if values else "")
        if not values:
            self.target_unit_hint.configure(text="فهرست کالا در دسترس نیست؛ هدف کالایی قابل ثبت نیست.")
        self._on_target_type_changed()

    def _on_target_type_changed(self, _event=None):
        target_type = TARGET_TYPE_KEYS.get(self.target_type_var.get(), "net_sales")
        product_state = "readonly" if target_type == "product_quantity" and self.target_product_by_label else "disabled"
        try:
            self.target_product_combo.configure(state=product_state)
            self.target_currency_combo.configure(state="readonly" if target_type == "net_sales" else "disabled")
        except (AttributeError, tk.TclError):
            pass
        if target_type == "product_quantity":
            self._on_target_product_changed()
        elif target_type == "invoice_count":
            self.target_unit_hint.configure(text="تعداد فاکتورهای قطعیِ فعال که پس از کسر برگشت‌ها فروش خالص مثبت دارند، در بازهٔ انتخاب‌شده سنجیده می‌شود.")
        else:
            self.target_unit_hint.configure(text="مبلغ فروش خالص پس از کسر برگشت‌های تأییدشده سنجیده می‌شود.")

    def _on_target_product_changed(self, _event=None):
        product = _dropdown_mapping_value(self.target_product_by_label, self.target_product_var.get(), {}) or {}
        unit = str(product.get("unit_name") or "واحد پایه")
        self.target_unit_hint.configure(
            text="مقدار فروش خالص کالا بر اساس واحد پایهٔ «{}» سنجیده می‌شود.".format(unit)
            if product else "برای هدف کالایی، یک کالا را انتخاب کن."
        )

    def _load_target_definitions(self):
        payload = self.target_store.load()
        return list(payload.get("targets", []))

    def _refresh_defined_targets_gridlines(self):
        refresh = getattr(getattr(self, "targets_tree", None), "_kodkhoda_gridlines_refresh", None)
        if callable(refresh):
            try:
                refresh()
            except tk.TclError:
                pass

    def _refresh_targets(self, select_id=""):
        if not hasattr(self, "targets_tree"):
            return
        self.targets_tree.delete(*self.targets_tree.get_children())
        self._refresh_defined_targets_gridlines()
        try:
            targets = self._load_target_definitions()
            self._target_error = ""
        except Exception as exc:
            self._target_error = str(exc)
            self.target_status.configure(text=self._target_error, fg=self.colors.get("danger", "#b91c1c"))
            return
        selected = select_id or self._target_editing_id
        for target in targets:
            value = Decimal(str(target["target_value"]))
            kind = TARGET_TYPE_LABELS.get(target["target_type"], target["target_type"])
            if target["target_type"] == "net_sales":
                goal = "{} {}".format(to_persian_digits("{:,}".format(int(value)).replace(",", "٬")),
                                      self._current_currency_title(target.get("currency")))
            elif target["target_type"] == "invoice_count":
                goal = "{} فاکتور".format(to_persian_digits("{:,}".format(int(value)).replace(",", "٬")))
            else:
                goal = "{} {}".format(_format_decimal(value), target.get("unit_name") or "واحد")
            iid = target["target_id"]
            self.targets_tree.insert(
                "", "end", iid=iid,
                values=tuple(rtl_text_run(value) for value in (
                    "فعال" if target.get("enabled", True) else "غیرفعال",
                    TARGET_PERIOD_LABELS.get(target["period"], target["period"]), goal, kind,
                    target["name"],
                )),
            )
        self._refresh_defined_targets_gridlines()
        if selected and self.targets_tree.exists(selected):
            self.targets_tree.selection_set(selected)
            self.targets_tree.focus(selected)
            self.targets_tree.see(selected)
            self._refresh_selected_target_progress()
        elif self.targets_tree.get_children():
            first = self.targets_tree.get_children()[0]
            self.targets_tree.selection_set(first)
            self.targets_tree.focus(first)
            self._on_target_selected()
        else:
            self.target_progress_tree.delete(*self.target_progress_tree.get_children())
            self._set_target_progress_status("هنوز هدفی تعریف نشده است.")
            if not self._target_error:
                self.target_status.configure(text="", fg=self.colors["muted"])

    def _selected_target(self):
        try:
            selected = self.targets_tree.selection() if getattr(self, "_page_mode", "") == "targets" else ()
        except tk.TclError:
            selected = ()
        target_id = str(selected[0]) if selected else ""
        if not target_id:
            return None
        return next((row for row in self._load_target_definitions()
                     if str(row.get("target_id")) == target_id), None)

    def _on_target_selected(self, _event=None):
        target = self._selected_target()
        if not target:
            return
        self._load_target_form(target)
        self._refresh_selected_target_progress()

    def _load_target_form(self, target):
        self._target_editing_id = str(target.get("target_id") or "")
        self.target_name_var.set(target.get("name") or "")
        self.target_type_var.set(TARGET_TYPE_LABELS.get(target.get("target_type"), TARGET_TYPE_LABELS["net_sales"]))
        self.target_value_var.set(to_persian_digits(str(target.get("target_value") or "")))
        self.target_currency_var.set(CURRENCY_LABELS.get(target.get("currency"), "تومان"))
        self.target_period_var.set(TARGET_PERIOD_LABELS.get(target.get("period"), TARGET_PERIOD_LABELS["jalali_month_current"]))
        selected_label = ""
        for label, item in self.target_product_by_label.items():
            if str(item.get("product_id")) == str(target.get("product_id")):
                selected_label = label
                break
        self.target_product_var.set(selected_label)
        self.target_reward_var.set(target.get("reward_text") or "")
        # Loading an existing target must never carry over a previous target's
        # broadcast checkbox; sending a campaign always requires a fresh choice.
        if hasattr(self, "target_announce_var"):
            self.target_announce_var.set(False)
        self.target_save_button.configure(text="ذخیرهٔ تغییرات هدف")
        self._on_target_type_changed()

    def _clear_target_form(self):
        self._target_editing_id = ""
        self.target_name_var.set("")
        self.target_type_var.set(TARGET_TYPE_LABELS["net_sales"])
        self.target_value_var.set("۱۰۰۰۰۰۰۰")
        self.target_currency_var.set("تومان")
        self.target_period_var.set(TARGET_PERIOD_LABELS["jalali_month_current"])
        self.target_reward_var.set("")
        if hasattr(self, "target_announce_var"):
            self.target_announce_var.set(False)
        self.target_save_button.configure(text="ثبت هدف")
        try:
            self.targets_tree.selection_remove(self.targets_tree.selection())
        except tk.TclError:
            pass
        self.target_progress_tree.delete(*self.target_progress_tree.get_children())
        self._set_target_progress_status("برای دیدن پیشرفت، یک هدف را انتخاب کن.")
        self.target_name_entry.focus_set()
        self._on_target_type_changed()

    def _save_target_form(self):
        if not self.can_configure_points:
            self.target_status.configure(text="برای تغییر هدف، دسترسی تنظیمات سیستم لازم است.",
                                         fg=self.colors.get("danger", "#b91c1c"))
            return
        try:
            name = strip_bidi_format_controls(normalize_persian_input_text(self.target_name_var.get(), True)).strip()
            reward_text = strip_bidi_format_controls(normalize_persian_input_text(self.target_reward_var.get(), True)).strip()
            target_type = TARGET_TYPE_KEYS.get(self.target_type_var.get(), "")
            period = TARGET_PERIOD_KEYS.get(self.target_period_var.get(), "")
            value = _decimal_input(
                self.target_value_var.get(), "مقدار هدف",
                integer_only=target_type in ("net_sales", "invoice_count"),
            )
            product = _dropdown_mapping_value(self.target_product_by_label, self.target_product_var.get(), {}) or {}
            if not name:
                raise ValueError("نام هدف را وارد کن.")
            if target_type == "product_quantity" and (not product or not self.catalog_service):
                raise ValueError("برای هدف کالایی، یک کالای فعال از فهرست انتخاب کن.")

            announce = bool(getattr(self, "target_announce_var", None) and self.target_announce_var.get())
            campaign_template = ""
            selected_basket = self._selected_basket() if announce else None
            if announce:
                campaign_template = normalize_persian_input_text(
                    self.target_announcement_text.get("1.0", "end-1c"), convert_digits=True,
                )
                campaign_template = strip_bidi_format_controls(campaign_template).strip()
                self._validate_goal_announcement_template(campaign_template)
                self.campaign_store.save_goal_announcement_template(campaign_template)

            current = self._load_target_definitions()
            target_id = self._target_editing_id or uuid.uuid4().hex
            existing_index = next((index for index, row in enumerate(current)
                                   if str(row.get("target_id")) == target_id), None)
            existing_target = current[existing_index] if existing_index is not None else {}
            selected_product = product if target_type == "product_quantity" else {}
            campaign_id = str(existing_target.get("announcement_campaign_id") or "")
            if announce and not campaign_id:
                campaign_id = uuid.uuid4().hex
            new_target = {
                "target_id": target_id, "name": name, "target_type": target_type,
                "target_value": format(value, "f"),
                "currency": CURRENCY_KEYS.get(self.target_currency_var.get(), "IRT"),
                "period": period, "product_id": str(selected_product.get("product_id") or ""),
                "product_name": str(selected_product.get("product_name") or ""),
                "unit_name": str(selected_product.get("unit_name") or ""),
                "reward_text": reward_text, "announcement_campaign_id": campaign_id,
                "enabled": bool(existing_target.get("enabled", True)) if existing_index is not None else True,
            }
            if existing_index is None:
                current.append(new_target)
            else:
                current[existing_index] = new_target
            self.target_store.save_targets(current)
            self._refresh_targets(select_id=target_id)
            self.target_status.configure(text="هدف ذخیره شد؛ محاسبهٔ پیشرفت از سوابق قطعی فروش انجام می‌شود.",
                                         fg=self.colors.get("success", "#287c58"))

            if not announce:
                return
            message = self._render_goal_announcement(campaign_template, new_target, selected_basket)
            campaign_title = "معرفی هدف: {}".format(name)
            campaign, created = self.campaign_store.create_campaign({
                "campaign_id": campaign_id, "kind": "target", "title": campaign_title,
                "object_id": target_id, "target_id": target_id,
                "basket_id": str((selected_basket or {}).get("basket_id") or ""),
                "message": message,
            })
            if not created and str(campaign.get("status") or "").startswith(("در صف ارسال", "قبلاً در صف")):
                self.target_status.configure(
                    text="هدف ذخیره شد؛ پیام معرفی این هدف قبلاً در صف قرار گرفته و دوباره ارسال نمی‌شود.",
                    fg=self.colors.get("success", "#287c58"),
                )
                return
            if not created:
                # A prepared, unsent campaign can be edited before delivery; sent
                # campaigns are immutable and stay idempotent in the outbox.
                self.campaign_store.update_campaign(campaign_id, message=message, title=campaign_title,
                                                    basket_id=str((selected_basket or {}).get("basket_id") or ""))
            self._refresh_campaign_history()
            self.target_status.configure(
                text="هدف ذخیره شد و پیام معرفی به‌صورت پیش‌نویس آماده است؛ برای ارسال به اعضای متصل تأیید جداگانه لازم است.",
                fg=self.colors.get("success", "#287c58"),
            )
            self._queue_club_campaign(campaign_id, confirm=True)
        except Exception as exc:
            self.target_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _toggle_selected_target(self):
        if not self.can_configure_points:
            return
        target = self._selected_target()
        if not target:
            self.target_status.configure(text="اول یک هدف را انتخاب کن.", fg=self.colors["muted"])
            return
        try:
            targets = self._load_target_definitions()
            for item in targets:
                if item["target_id"] == target["target_id"]:
                    item["enabled"] = not bool(item.get("enabled", True))
                    break
            self.target_store.save_targets(targets)
            self._refresh_targets(select_id=target["target_id"])
            self.target_status.configure(text="وضعیت هدف تغییر کرد.", fg=self.colors.get("success", "#287c58"))
        except Exception as exc:
            self.target_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _delete_selected_target(self):
        if not self.can_configure_points:
            return
        target = self._selected_target()
        if not target:
            self.target_status.configure(text="اول یک هدف را انتخاب کن.", fg=self.colors["muted"])
            return
        if not messagebox.askyesno("حذف هدف", "هدف «{}» حذف شود؟".format(target.get("name") or ""), parent=self.frame.winfo_toplevel()):
            return
        try:
            targets = [row for row in self._load_target_definitions()
                       if row.get("target_id") != target.get("target_id")]
            self.target_store.save_targets(targets)
            self._clear_target_form()
            self._refresh_targets()
            self.target_status.configure(text="هدف حذف شد.", fg=self.colors.get("success", "#287c58"))
        except Exception as exc:
            self.target_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _target_progress_rows(self, target):
        if self.sales_service is None:
            raise ValueError("سرویس فروش در دسترس نیست؛ پیشرفت هدف محاسبه نشد.")
        start, end, _period_label = _period_bounds(str(target.get("period") or ""))
        aggregates = {}
        target_type = str(target.get("target_type") or "")
        if target_type == "product_quantity":
            source_rows = list_customer_club_product_target_rows(self.sales_service) or []
            for row in source_rows:
                if str(row.get("product_id") or "") != str(target.get("product_id") or ""):
                    continue
                if not _date_in_period(row.get("date"), start, end):
                    continue
                customer_id = str(row.get("customer_id") or "").strip()
                if not customer_id:
                    raise ValueError("شناسهٔ مشتری در یکی از فاکتورها مشخص نیست؛ پیشرفت کالایی محاسبه نشد.")
                try:
                    quantity = Decimal(str(row.get("quantity") or "0"))
                except (InvalidOperation, TypeError, ValueError):
                    raise ValueError("مقدار یکی از فروش‌های کالا معتبر نیست؛ پیشرفت محاسبه نشد.")
                entry = aggregates.setdefault(customer_id, {
                    "customer_id": customer_id, "customer": str(row.get("customer") or "—"),
                    "actual": Decimal("0"),
                })
                entry["customer"] = str(row.get("customer") or entry["customer"] or "—")
                entry["actual"] += quantity
            goal = Decimal(str(target.get("target_value") or "0"))
        else:
            reader = getattr(self.sales_service, "list_customer_club_point_rows", None)
            if not callable(reader):
                raise ValueError("سرویس فروش سوابق فاکتورهای قطعی را ارائه نمی‌کند؛ پیشرفت محاسبه نشد.")
            source_rows = reader() or []
            for row in source_rows:
                if not _date_in_period(row.get("date"), start, end):
                    continue
                if target_type == "net_sales" and str(row.get("currency") or "") != str(target.get("currency") or "IRT"):
                    continue
                try:
                    net_amount = max(0, int(row.get("net") or 0))
                except (TypeError, ValueError):
                    raise ValueError("مبلغ خالص یکی از فاکتورها معتبر نیست؛ پیشرفت محاسبه نشد.")
                if target_type == "invoice_count" and net_amount <= 0:
                    continue
                customer_id = str(row.get("customer_id") or "").strip()
                if not customer_id:
                    raise ValueError("شناسهٔ مشتری در یکی از فاکتورها مشخص نیست؛ پیشرفت محاسبه نشد.")
                entry = aggregates.setdefault(customer_id, {
                    "customer_id": customer_id, "customer": str(row.get("customer") or "—"),
                    "actual": 0,
                })
                entry["customer"] = str(row.get("customer") or entry["customer"] or "—")
                entry["actual"] += net_amount if target_type == "net_sales" else 1
            goal = Decimal(str(target.get("target_value") or "0"))

        results = []
        for entry in aggregates.values():
            actual = entry["actual"]
            if actual <= 0:
                continue
            numeric_actual = Decimal(actual)
            remaining = max(Decimal("0"), goal - numeric_actual)
            percentage = (numeric_actual / goal * Decimal("100")) if goal > 0 else Decimal("0")
            results.append({
                "customer_id": entry["customer_id"], "customer": entry["customer"],
                "actual": numeric_actual, "remaining": remaining,
                "percentage": min(Decimal("100"), percentage), "achieved": numeric_actual >= goal,
            })
        results.sort(key=lambda row: (not row["achieved"], -row["percentage"], -row["actual"], row["customer"].casefold()))
        return results

    def _format_target_measure(self, target, value):
        target_type = str(target.get("target_type") or "")
        if target_type == "net_sales":
            integer = int(Decimal(value))
            grouped = to_persian_digits("{:,}".format(integer).replace(",", "٬"))
            return "{} {}".format(grouped, self._current_currency_title(target.get("currency")))
        if target_type == "invoice_count":
            return "{} فاکتور".format(to_persian_digits("{:,}".format(int(Decimal(value))).replace(",", "٬")))
        return "{} {}".format(_format_decimal(value), target.get("unit_name") or "واحد")

    def _set_target_progress_status(self, text, color=None):
        """Display a plain status message in a single stable RTL label."""
        summary_frame = getattr(self, "target_progress_summary_frame", None)
        if summary_frame is not None:
            summary_frame.pack_forget()
            for child in summary_frame.winfo_children():
                child.destroy()
        if not self.target_progress_status.winfo_manager():
            self.target_progress_status.pack(fill="x", anchor="e")
        display_text = rtl_text_run(str(text or ""))
        self.target_progress_status.configure(
            text=display_text, fg=color or self.colors["muted"],
        )

    def _set_target_progress_summary(self, customer_count, period_label, achieved_count):
        """Render summary fragments as separate widgets so legacy Tk cannot reorder them."""
        self.target_progress_status.pack_forget()
        frame = self.target_progress_summary_frame
        frame.pack_forget()
        for child in frame.winfo_children():
            child.destroy()

        # Packing side=right in logical sentence order makes each fragment's
        # visual position explicit: "تعداد" remains rightmost, followed to its
        # left by the customer count, period and achieved count. Numeric runs
        # are isolated in their own widgets so bidi punctuation cannot displace them.
        fragments = (
            "تعداد",
            to_persian_digits(customer_count),
            "نفر مشتری در بازه",
            str(period_label or "بازهٔ انتخاب‌شده"),
            "بررسی شد؛",
            to_persian_digits(achieved_count),
            "مشتری به هدف رسیده‌اند.",
        )
        for fragment in fragments:
            label = tk.Label(
                frame, text=rtl_text_run(fragment), bg=self.colors["surface"],
                fg=self.colors["muted"], font=(self.font_family, 9),
                anchor="e", justify="right", padx=2, pady=0,
            )
            label.pack(side="right", anchor="e")
        frame.pack(fill="x", anchor="e")

    def _refresh_target_progress_gridlines(self):
        refresh = getattr(getattr(self, "target_progress_tree", None), "_kodkhoda_gridlines_refresh", None)
        if callable(refresh):
            try:
                refresh()
            except tk.TclError:
                pass

    def _refresh_selected_target_progress(self):
        if not hasattr(self, "target_progress_tree"):
            return
        self.target_progress_tree.delete(*self.target_progress_tree.get_children())
        try:
            target = self._selected_target()
            if not target:
                self._set_target_progress_status("برای دیدن پیشرفت، یک هدف را انتخاب کن.")
                return
            if not target.get("enabled", True):
                self._set_target_progress_status("این هدف غیرفعال است؛ برای فعال‌شدن دوباره آن را روشن کن.")
                return
            rows = self._target_progress_rows(target)
            achieved_count = sum(1 for row in rows if row["achieved"])
            period_label = TARGET_PERIOD_LABELS.get(
                target.get("period"), str(target.get("period") or "بازهٔ انتخاب‌شده"),
            )
            # Use separate right-to-left fragments; a single Tk Label still
            # scatters words and numeric tokens on classic Windows/Tk.
            self._set_target_progress_summary(len(rows), period_label, achieved_count)
            for row in rows[:500]:
                self.target_progress_tree.insert(
                    "", "end", values=(
                        rtl_text_run("رسیده به هدف" if row["achieved"] else "در حال پیشرفت"),
                        rtl_text_run(self._format_target_measure(target, row["remaining"])),
                        rtl_text_run("{}٪".format(_format_decimal(row["percentage"]))),
                        rtl_text_run(self._format_target_measure(target, row["actual"])),
                        rtl_text_run(row["customer"]),
                    ),
                )
        except Exception as exc:
            self._set_target_progress_status(str(exc), self.colors.get("danger", "#b91c1c"))
        finally:
            self._refresh_target_progress_gridlines()

    def _build_notifications_section(self):
        self.notifications_store = getattr(self, "notifications_store", None) or CustomerClubNotificationsStore(self.data_directory)
        self.campaign_store = getattr(self, "campaign_store", None) or CustomerClubCampaignStore(self.data_directory)
        section = build_kodkhoda_section(
            self.frame, "تنظیم اعلان‌های رسیدن به هدف", self.font_family, self.theme_name, padx=8, pady=7,
        )
        section.pack(fill="x", padx=10, pady=6)
        note_text = (
            "اینجا پیام شخصیِ رسیدن مشتری به هدف و متن آن را تنظیم می‌کنی. اگر ارسال خودکار را روشن کنی، فقط تکمیل‌های جدیدِ "
            "بعد از شروع تنظیم فعال، برای مشتری فعال با شمارهٔ یکتا و اتصال تأییدشده به همین ربات به صف می‌روند؛ "
            "هدف‌هایی که از قبل کامل شده‌اند خودکار ارسال نمی‌شوند. پیام معرفی گروهی هدف و سبد خرید همچنان با پیش‌نمایش و تأیید مدیر ارسال می‌شود. "
            "این تنظیمات فقط روی ربات مستقل باشگاه اثر می‌گذارد و ربات اطلاع‌رسانی را تغییر نمی‌دهد."
        )
        self.notification_note = tk.Label(
            section.content, text=rtl_text_run(note_text), bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e", justify="right", wraplength=1000,
        )
        self.notification_note.pack(fill="x", padx=8, pady=(4, 8))
        self.notification_enabled_var = tk.BooleanVar(value=False)
        self.notification_once_var = tk.BooleanVar(value=True)
        enabled_row, self.notification_enabled_check, enabled_label = build_rtl_checkbox(
            section.content, "فعال‌بودن تهیهٔ اعلان‌های رسیدن به هدف", self.notification_enabled_var,
            self.font_family, bg=self.colors["surface"], fg=self.colors["text"],
            selectcolor=self.colors["background"], font_size=9, bold=True, padx=6, pady=4,
        )
        enabled_row.pack(fill="x", padx=8, pady=2, anchor="e")
        self.notification_auto_send_var = tk.BooleanVar(value=False)
        auto_row, self.notification_auto_send_check, auto_label = build_rtl_checkbox(
            section.content,
            "ارسال خودکار پیام رسیدن به هدف از ربات باشگاه (فقط مشتریان متصل و تأییدشده)",
            self.notification_auto_send_var, self.font_family, bg=self.colors["surface"],
            fg=self.colors["text"], selectcolor=self.colors["background"],
            font_size=9, bold=True, padx=6, pady=4,
        )
        auto_row.pack(fill="x", padx=8, pady=2, anchor="e")
        once_row, self.notification_once_check, once_label = build_rtl_checkbox(
            section.content, "برای هر هدف و مشتری در هر بازه فقط یک پیام؛ با برداشتن تیک، در صورت تداوم رسیدن به هدف روزی یک‌بار", self.notification_once_var,
            self.font_family, bg=self.colors["surface"], fg=self.colors["text"],
            selectcolor=self.colors["background"], font_size=9, bold=False, padx=6, pady=4,
        )
        once_row.pack(fill="x", padx=8, pady=2, anchor="e")

        tk.Label(
            section.content, text=rtl_text_run("قالب آمادهٔ پیام"),
            bg=self.colors["surface"], fg=self.colors["text"], font=(self.font_family, 9, "bold"),
            anchor="e", justify="right",
        ).pack(fill="x", padx=8, pady=(8, 3))
        self.notification_preset_var = tk.StringVar(value="تبریک با جزئیات")
        self.notification_preset_templates = {
            "تبریک با جزئیات": DEFAULT_NOTIFICATION_TEMPLATE,
            "تبریک کوتاه": (
                "سلام {customer} عزیز! 🌹\n"
                "آفرین! هدف «{target}» را با موفقیت کامل کردی.\n"
                "پاداش: {reward}\n"
                "باشگاه مشتریان رسم کاسبی"
            ),
            "تبریک همراه با بازه": (
                "آفرین {customer} عزیز! 🎉\n"
                "هدف «{target}» در بازهٔ {period} کامل شد.\n"
                "پیشرفت: {progress}\n"
                "پاداش: {reward}\n"
                "ممنون که همراه مایی."
            ),
        }
        preset_row = tk.Frame(section.content, bg=self.colors["surface"])
        preset_row.pack(fill="x", padx=8, pady=(0, 6))
        self.notification_preset_combo = ttk.Combobox(
            preset_row, textvariable=self.notification_preset_var,
            values=list(self.notification_preset_templates), state="readonly", justify="right",
        )
        self.notification_preset_combo.pack(side="right", fill="x", expand=True, padx=(0, 5))
        configure_rtl_combobox(self.notification_preset_combo, self.font_family, 9, self.theme_name, self.colors)
        self.notification_apply_preset_button = build_kodkhoda_button(
            preset_row, "قرار دادن متن آماده", self._apply_notification_preset,
            self.font_family, self.theme_name, width=19,
        )
        self.notification_apply_preset_button.pack(side="right", padx=3)
        self.notification_reset_preset_button = build_kodkhoda_button(
            preset_row, "بازگردانی پیش‌فرض", self._reset_notification_template,
            self.font_family, self.theme_name, width=18,
        )
        self.notification_reset_preset_button.pack(side="right", padx=3)
        tk.Label(
            section.content, text=rtl_text_run("متن پیام (متغیرها را دقیقاً با همین نام بنویس)"),
            bg=self.colors["surface"], fg=self.colors["text"], font=(self.font_family, 9, "bold"),
            anchor="e", justify="right",
        ).pack(fill="x", padx=8, pady=(5, 3))
        self.notification_template_text = tk.Text(
            section.content, height=7, wrap="word", undo=True, font=(self.font_family, 10),
            bg=self.colors.get("input", "#ffffff"), fg=self.colors["text"],
            insertbackground=self.colors["text"], relief="solid", bd=1,
        )
        self.notification_template_text.pack(fill="x", padx=8, pady=(0, 4))
        # استاندارد تایپ پایدار فارسی: رقم‌ها و نویسه‌های عربیِ رایج هنگام ورود/چسباندن اصلاح می‌شوند،
        # اما کل متن در هر ضربه بازنویسی نمی‌شود. راست‌چین بودن فقط با tag اعمال می‌شود تا مکان‌نما جابه‌جا نشود.
        bind_stable_persian_input(self.notification_template_text, convert_digits=True, normalize_letters=True)
        self.notification_template_text.tag_configure("rasme_notification_rtl", justify="right")
        self.notification_template_text.tag_add("rasme_notification_rtl", "1.0", "end")
        self.notification_template_text.edit_modified(False)
        self.notification_template_text.bind("<<Modified>>", self._apply_notification_template_rtl, add="+")
        self.notification_fields_hint = tk.Label(
            section.content,
            text=rtl_text_run("متغیرهای مجاز: {customer} نام مشتری، {target} نام هدف، {progress} پیشرفت، {remaining} مانده، {reward} پاداش، {period} بازهٔ هدف."),
            bg=self.colors["surface"], fg=self.colors["muted"], font=(self.font_family, 8),
            anchor="e", justify="right", wraplength=1000,
        )
        self.notification_fields_hint.pack(fill="x", padx=8, pady=(0, 8))

        buttons = tk.Frame(section.content, bg=self.colors["surface"])
        buttons.pack(fill="x", padx=8, pady=(0, 7))
        self.notification_save_button = build_kodkhoda_button(
            buttons, "ذخیرهٔ تنظیمات پیام", self._save_notification_settings,
            self.font_family, self.theme_name, width=20,
        )
        self.notification_save_button.pack(side="right", padx=3)
        self.notification_preview_button = build_kodkhoda_button(
            buttons, "پیش‌نمایش پیام", self._preview_notification_template,
            self.font_family, self.theme_name, width=17,
        )
        self.notification_preview_button.pack(side="right", padx=3)
        self.notification_prepare_button = build_kodkhoda_button(
            buttons, "بررسی هدف‌ها و ساخت پیش‌نویس‌ها", self._prepare_target_notifications,
            self.font_family, self.theme_name, width=29,
        )
        self.notification_prepare_button.pack(side="right", padx=3)
        self.notification_status = tk.Label(
            section.content, text="", bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e", justify="right", wraplength=1000,
        )
        self.notification_status.pack(fill="x", padx=8, pady=(0, 6))

        preview_section = build_kodkhoda_section(
            self.frame, "پیش‌نمایش پیام", self.font_family, self.theme_name, padx=8, pady=7,
        )
        preview_section.pack(fill="x", padx=10, pady=6)
        self.notification_preview = tk.Label(
            preview_section.content, text=rtl_text_run("بعد از انتخاب «پیش‌نمایش پیام»، متن نمونه اینجا نمایش داده می‌شود."),
            bg=self.colors["surface"], fg=self.colors["text"], font=(self.font_family, 10),
            anchor="e", justify="right", wraplength=1000, height=6,
            relief="solid", bd=1, padx=10, pady=8,
        )
        self.notification_preview.pack(fill="x", padx=8, pady=7)

        history_section = build_kodkhoda_section(
            self.frame, "پیش‌نویس‌های آماده‌شده", self.font_family, self.theme_name, padx=8, pady=7,
        )
        history_section.pack(fill="x", padx=10, pady=6)
        cols = ("status", "created", "target", "customer")
        self.notification_history_tree = ttk.Treeview(history_section.content, columns=cols, show="headings", height=8)
        history_heads = {
            "status": ("وضعیت", 190), "created": ("زمان ایجاد", 150),
            "target": ("هدف", 220), "customer": ("مشتری", 250),
        }
        for col in cols:
            title, width = history_heads[col]
            self.notification_history_tree.heading(col, text=rtl_text_run(title), anchor="e")
            self.notification_history_tree.column(col, width=width, minwidth=75, anchor="e", stretch=(col == "customer"))
        self.notification_history_tree.pack(fill="x", padx=8, pady=6)
        # Apply the same explicit horizontal/vertical gridlines used by the target tables.
        _install_kodkhoda_tree_gridlines(self.notification_history_tree, self.colors)
        self.notification_history_tree.bind("<<TreeviewSelect>>", self._show_selected_notification, add="+")
        self._load_notification_settings()
        if not self.can_configure_points:
            for widget in (self.notification_enabled_check, self.notification_auto_send_check, self.notification_once_check,
                           self.notification_template_text, self.notification_preset_combo,
                           self.notification_apply_preset_button, self.notification_reset_preset_button,
                           self.notification_save_button, self.notification_prepare_button):
                try:
                    widget.configure(state="disabled")
                except tk.TclError:
                    pass
            self._set_notification_status(
                text="برای تغییر تنظیمات اعلان‌ها، دسترسی تنظیمات سیستم لازم است.", fg=self.colors["muted"],
            )
        self._build_auto_messages_section()
        self._build_campaigns_section()

    def _build_auto_messages_section(self):
        """Manager-selectable, independent templates for other club-bot events."""
        self.auto_message_store = getattr(self, "auto_message_store", None) or CustomerClubAutoMessagesStore(self.data_directory)
        try:
            initial_settings = self.auto_message_store.load()
        except Exception as exc:
            initial_settings = CustomerClubAutoMessagesStore._defaults()
            load_error = str(exc)
        else:
            load_error = ""
        section = build_kodkhoda_section(
            self.frame, "تنظیم پیام‌های خودکار باشگاه", self.font_family, self.theme_name, padx=8, pady=7,
        )
        section.pack(fill="x", padx=10, pady=6)
        note = tk.Label(
            section.content,
            text=rtl_text_run(
                "هر پیام رویدادی را جداگانه روشن یا خاموش کن و متن دلخواهش را بنویس؛ این اعلان‌ها پیش‌فرض خاموش‌اند. "
                "پیام خوش‌آمد پس از اتصال به‌صورت پیش‌فرض روشن است تا تأیید موفقیت اتصال حفظ شود. "
                "رویدادهای موجود در لحظهٔ فعال‌سازی فقط مبنا می‌شوند تا پیام قدیمی به‌صورت عقب‌گرد ارسال نشود. "
                "ارسال فقط از ربات مستقل باشگاه و برای مشتری متصل و تأییدشده انجام می‌شود."
            ),
            bg=self.colors["surface"], fg=self.colors["muted"], font=(self.font_family, 9),
            anchor="e", justify="right", wraplength=1000,
        )
        note.pack(fill="x", padx=8, pady=(4, 8))
        self.auto_message_vars = {}
        self.auto_message_template_texts = {}
        self.auto_message_trigger_vars = {}
        self.auto_message_checkboxes = []
        self.auto_message_trigger_entries = []
        self.auto_message_reset_button = None
        for event_key, definition in EVENT_DEFINITIONS.items():
            config = initial_settings.get("events", {}).get(event_key, {})
            card = tk.Frame(
                section.content, bg=self.colors["surface"], bd=1, relief="solid",
                highlightthickness=1, highlightbackground=self.colors.get("border", "#d8c99a"),
            )
            card.pack(fill="x", padx=8, pady=5)
            enabled_var = tk.BooleanVar(value=bool(config.get("enabled", False)))
            self.auto_message_vars[event_key] = enabled_var
            check_row, check_widget, check_label = build_rtl_checkbox(
                card, definition["label"], enabled_var, self.font_family,
                bg=self.colors["surface"], fg=self.colors["text"],
                selectcolor=self.colors["background"], font_size=9, bold=True, padx=6, pady=3,
            )
            check_row.pack(fill="x", padx=6, pady=(3, 0), anchor="e")
            self.auto_message_checkboxes.extend([check_widget, check_label])
            desc = tk.Label(
                card, text=rtl_text_run(definition.get("description") or ""),
                bg=self.colors["surface"], fg=self.colors["muted"],
                font=(self.font_family, 8), anchor="e", justify="right", wraplength=980,
            )
            desc.pack(fill="x", padx=10, pady=(0, 3))
            if "threshold_percent" in definition or "days_before" in definition:
                trigger_row = tk.Frame(card, bg=self.colors["surface"])
                trigger_row.pack(fill="x", padx=8, pady=(0, 4), anchor="e")
                if "threshold_percent" in definition:
                    trigger_var = tk.StringVar(value=to_persian_digits(str(config.get("threshold_percent", definition["threshold_percent"]))))
                    tk.Label(
                        trigger_row, text=rtl_text_run("درصد نزدیک‌شدن به هدف:"),
                        bg=self.colors["surface"], fg=self.colors["text"], font=(self.font_family, 9),
                    ).pack(side="right", padx=(6, 3))
                    trigger_entry = ttk.Entry(trigger_row, textvariable=trigger_var, width=6, justify="right")
                    trigger_entry.pack(side="right", padx=3)
                    bind_stable_persian_input(trigger_entry, convert_digits=True)
                    self.auto_message_trigger_entries.append(trigger_entry)
                    self.auto_message_trigger_vars[event_key] = trigger_var
                elif "days_before" in definition:
                    trigger_var = tk.StringVar(value=to_persian_digits(str(config.get("days_before", definition["days_before"]))))
                    tk.Label(
                        trigger_row, text=rtl_text_run("چند روز مانده به انقضا یادآوری شود:"),
                        bg=self.colors["surface"], fg=self.colors["text"], font=(self.font_family, 9),
                    ).pack(side="right", padx=(6, 3))
                    trigger_entry = ttk.Entry(trigger_row, textvariable=trigger_var, width=6, justify="right")
                    trigger_entry.pack(side="right", padx=3)
                    bind_stable_persian_input(trigger_entry, convert_digits=True)
                    self.auto_message_trigger_entries.append(trigger_entry)
                    self.auto_message_trigger_vars[event_key] = trigger_var
            template_label = tk.Label(
                card, text=rtl_text_run("متن پیام:"), bg=self.colors["surface"],
                fg=self.colors["text"], font=(self.font_family, 9, "bold"),
                anchor="e", justify="right",
            )
            template_label.pack(fill="x", padx=8, pady=(2, 1))
            template_widget = tk.Text(
                card, height=3, wrap="word", undo=True, font=(self.font_family, 9),
                bg=self.colors.get("input", "#ffffff"), fg=self.colors["text"],
                insertbackground=self.colors["text"], relief="solid", bd=1,
            )
            template_widget.pack(fill="x", padx=8, pady=(0, 3))
            bind_stable_persian_input(template_widget, convert_digits=True, normalize_letters=True)
            template_widget.tag_configure("rasme_auto_message_rtl", justify="right")
            template_widget.tag_add("rasme_auto_message_rtl", "1.0", "end")
            template_widget.edit_modified(False)
            template_widget.bind(
                "<<Modified>>",
                lambda _event, widget=template_widget: self._apply_auto_message_template_rtl(widget),
                add="+",
            )
            self.auto_message_template_texts[event_key] = template_widget
            hint_text = "متغیرهای مجاز: " + "، ".join("{" + field + "}" for field in sorted(definition["allowed_fields"]))
            tk.Label(
                card, text=rtl_text_run(hint_text), bg=self.colors["surface"],
                fg=self.colors["muted"], font=(self.font_family, 8), anchor="e", justify="right",
                wraplength=980,
            ).pack(fill="x", padx=8, pady=(0, 5))

        # First-link welcome is a system message rather than an earned-points
        # event. Keep it editable here, but leave the security/verification
        # prompts fixed so a customized copy cannot weaken the linking flow.
        welcome_definition = SYSTEM_MESSAGE_DEFINITIONS["welcome_after_link"]
        welcome_config = initial_settings.get("system_messages", {}).get("welcome_after_link", {})
        welcome_card = tk.Frame(
            section.content, bg=self.colors["surface"], bd=1, relief="solid",
            highlightthickness=1, highlightbackground=self.colors.get("border", "#d8c99a"),
        )
        welcome_card.pack(fill="x", padx=8, pady=5)
        self.auto_message_welcome_var = tk.BooleanVar(
            value=bool(welcome_config.get("enabled", welcome_definition.get("enabled", True)))
        )
        welcome_row, welcome_check, welcome_label = build_rtl_checkbox(
            welcome_card, welcome_definition["label"], self.auto_message_welcome_var,
            self.font_family, bg=self.colors["surface"], fg=self.colors["text"],
            selectcolor=self.colors["background"], font_size=9, bold=True, padx=6, pady=3,
        )
        welcome_row.pack(fill="x", padx=6, pady=(3, 0), anchor="e")
        self.auto_message_checkboxes.extend([welcome_check, welcome_label])
        tk.Label(
            welcome_card, text=rtl_text_run(welcome_definition["description"]),
            bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 8), anchor="e", justify="right", wraplength=980,
        ).pack(fill="x", padx=10, pady=(0, 3))
        tk.Label(
            welcome_card, text=rtl_text_run("متن پیام خوش‌آمد:"),
            bg=self.colors["surface"], fg=self.colors["text"],
            font=(self.font_family, 9, "bold"), anchor="e", justify="right",
        ).pack(fill="x", padx=8, pady=(2, 1))
        self.auto_message_welcome_text = tk.Text(
            welcome_card, height=4, wrap="word", undo=True, font=(self.font_family, 9),
            bg=self.colors.get("input", "#ffffff"), fg=self.colors["text"],
            insertbackground=self.colors["text"], relief="solid", bd=1,
        )
        self.auto_message_welcome_text.pack(fill="x", padx=8, pady=(0, 3))
        bind_stable_persian_input(self.auto_message_welcome_text, convert_digits=True, normalize_letters=True)
        self.auto_message_welcome_text.tag_configure("rasme_auto_message_rtl", justify="right")
        self.auto_message_welcome_text.tag_add("rasme_auto_message_rtl", "1.0", "end")
        self.auto_message_welcome_text.insert(
            "1.0", str(welcome_config.get("message_template") or welcome_definition["message_template"]),
        )
        self.auto_message_welcome_text.edit_modified(False)
        self.auto_message_welcome_text.bind(
            "<<Modified>>",
            lambda _event, widget=self.auto_message_welcome_text: self._apply_auto_message_template_rtl(widget),
            add="+",
        )
        tk.Label(
            welcome_card, text=rtl_text_run("متغیر مجاز: {customer}"),
            bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 8), anchor="e", justify="right",
        ).pack(fill="x", padx=8, pady=(0, 5))

        buttons = tk.Frame(section.content, bg=self.colors["surface"])
        buttons.pack(fill="x", padx=8, pady=(4, 5))
        self.auto_message_save_button = build_kodkhoda_button(
            buttons, "ذخیرهٔ پیام‌های خودکار", self._save_auto_message_settings,
            self.font_family, self.theme_name, width=23,
        )
        self.auto_message_save_button.pack(side="right", padx=3)
        self.auto_message_reset_button = build_kodkhoda_button(
            buttons, "بازگردانی متن‌های پیش‌فرض", self._reset_auto_message_templates,
            self.font_family, self.theme_name, width=24,
        )
        self.auto_message_reset_button.pack(side="right", padx=3)
        self.auto_message_runtime_refresh_button = build_kodkhoda_button(
            buttons, "بازخوانی وضعیت", self._refresh_auto_message_runtime_status,
            self.font_family, self.theme_name, width=21,
        )
        self.auto_message_runtime_refresh_button.pack(side="right", padx=3)
        self.auto_message_status = tk.Label(
            section.content, text=rtl_text_run(load_error), bg=self.colors["surface"],
            fg=self.colors.get("danger", "#b91c1c") if load_error else self.colors["muted"],
            font=(self.font_family, 9), anchor="e", justify="right", wraplength=1000,
        )
        self.auto_message_status.pack(fill="x", padx=8, pady=(0, 2))
        self.auto_message_runtime_status = tk.Label(
            section.content, text="", bg=self.colors["surface"],
            fg=self.colors.get("muted", "#777777"), font=(self.font_family, 9),
            anchor="e", justify="right", wraplength=1000,
        )
        self.auto_message_runtime_status.pack(fill="x", padx=8, pady=(0, 1))
        self.auto_message_runtime_note = tk.Label(
            section.content,
            text=rtl_text_run("این گزارش فقط وضعیت محلی تنظیمات و صف را نشان می‌دهد؛ تحویل واقعی پیام به بله را تأیید نمی‌کند."),
            bg=self.colors["surface"], fg=self.colors.get("muted", "#777777"),
            font=(self.font_family, 8), anchor="e", justify="right", wraplength=1000,
        )
        self.auto_message_runtime_note.pack(fill="x", padx=8, pady=(0, 7))
        self._load_auto_message_settings(initial_settings)
        self._refresh_auto_message_runtime_status()
        if not self.can_configure_points:
            for widget in (self.auto_message_save_button, self.auto_message_reset_button,
                           *self.auto_message_checkboxes, *self.auto_message_trigger_entries,
                           *self.auto_message_template_texts.values(), self.auto_message_welcome_text):
                try:
                    widget.configure(state="disabled")
                except tk.TclError:
                    pass
            self._set_auto_message_status(
                "برای تغییر پیام‌های خودکار، دسترسی تنظیمات سیستم لازم است.",
                self.colors.get("muted", "#777777"),
            )

    def _refresh_auto_message_runtime_status(self):
        """Show a safe, read-only snapshot of the last automatic-message scan."""
        widget = getattr(self, "auto_message_runtime_status", None)
        if widget is None:
            return
        try:
            status = read_auto_notification_status(self.data_directory)
        except Exception:
            status = {}
        if not status:
            text = (
                "هنوز گزارشی از بررسی سرویس ثبت نشده است. برای دیدن وضعیت، برنامه یا worker پس‌زمینه "
                "باید حداقل یک بار بررسی پیام‌های خودکار را اجرا کرده باشد."
            )
            color = self.colors.get("muted", "#777777")
        else:
            stamp = "نامشخص"
            raw_stamp = str(status.get("last_scan_at") or "")
            try:
                parsed = datetime.fromisoformat(raw_stamp)
                stamp = format_local_jalali_datetime(parsed)
            except (TypeError, ValueError, OverflowError):
                if raw_stamp:
                    stamp = raw_stamp
            enabled = status.get("events_enabled") or []
            counts = status.get("candidate_counts") or {}
            candidates = sum(int(value or 0) for value in counts.values())
            status_key = str(status.get("status") or "unknown")
            if status_key == "processed":
                state_text = "ارسال از نظر تنظیمات فعال بود" if status.get("sender_enabled") else "ارسال از نظر تنظیمات فعال نبود"
                color = self.colors.get("success", "#287c58") if status.get("sender_enabled") else self.colors.get("danger", "#b91c1c")
            elif status_key == "sending_disabled":
                state_text = "ارسال خاموش یا غیرمجاز است"
                color = self.colors.get("danger", "#b91c1c")
            elif status_key == "no_events_enabled":
                state_text = "هیچ پیام خودکاری فعال نیست"
                color = self.colors.get("muted", "#777777")
            elif status_key == "settings_error":
                state_text = "خواندن تنظیمات خطا داشت"
                color = self.colors.get("danger", "#b91c1c")
            elif status_key == "scan_error":
                state_text = "بررسی داده‌های باشگاه خطا داشت"
                color = self.colors.get("danger", "#b91c1c")
            else:
                state_text = "وضعیت: {}".format(status_key)
                color = self.colors.get("muted", "#777777")
            details = (
                "آخرین بررسی: {stamp} | {state} | نوع‌های فعال: {active} | "
                "رویدادهای واجدشرایط: {candidates} | صف جدید: {queued} | "
                "تکراری: {already} | رد/منتظر اتصال: {skipped} | مبناگذاری: {baseline}"
            ).format(
                stamp=stamp, state=state_text, active=to_persian_digits(str(len(enabled))),
                candidates=to_persian_digits(str(candidates)),
                queued=to_persian_digits(str(int(status.get("queued", 0) or 0))),
                already=to_persian_digits(str(int(status.get("already_queued", 0) or 0))),
                skipped=to_persian_digits(str(int(status.get("skipped", 0) or 0))),
                baseline=to_persian_digits(str(int(status.get("baseline", 0) or 0))),
            )
            try:
                age = max(0, time.time() - float(status.get("last_scan_epoch") or 0))
            except (TypeError, ValueError):
                age = 0
            if age > 300:
                details += " | هشدار: بررسی بیش از ۵ دقیقه قبل بوده؛ وضعیت اجرای worker را کنترل کن."
                color = self.colors.get("danger", "#b91c1c")
            delivery_stamp = ""
            raw_delivery_stamp = str(status.get("last_delivery_at") or "")
            if raw_delivery_stamp:
                try:
                    delivery_stamp = format_local_jalali_datetime(datetime.fromisoformat(raw_delivery_stamp))
                except (TypeError, ValueError, OverflowError):
                    delivery_stamp = raw_delivery_stamp
                delivery_status = str(status.get("delivery_status") or "unknown")
                delivery_labels = {
                    "worker_error": "خطای پردازش صف",
                    "busy": "صف در پردازش دیگری مشغول بود",
                    "mixed": "نتیجه ترکیبی: موفق و ناموفق/تلاش مجدد",
                    "failed": "ارسال ناموفق ثبت شد",
                    "retrying": "پیام‌هایی برای تلاش مجدد زمان‌بندی شدند",
                    "sent": "پاسخ موفق بله برای ارسال ثبت شد",
                    "awaiting_link": "منتظر اتصال مشتری",
                    "idle": "پیام آمادهٔ ارسال وجود نداشت",
                }
                delivery_details = (
                    "آخرین فعالیت ارسال: {stamp} | وضعیت: {state} | "
                    "موفق طبق پاسخ بله: {sent} | ناموفق: {failed} | "
                    "تلاش مجدد: {retried} | منتظر اتصال: {awaiting}"
                ).format(
                    stamp=delivery_stamp,
                    state=delivery_labels.get(delivery_status, delivery_status),
                    sent=to_persian_digits(str(int(status.get("delivery_sent", 0) or 0))),
                    failed=to_persian_digits(str(int(status.get("delivery_failed", 0) or 0))),
                    retried=to_persian_digits(str(int(status.get("delivery_retried", 0) or 0))),
                    awaiting=to_persian_digits(str(int(status.get("delivery_awaiting", 0) or 0))),
                )
                if delivery_status in ("worker_error", "failed", "mixed") or int(status.get("delivery_failed", 0) or 0) > 0:
                    color = self.colors.get("danger", "#b91c1c")
                elif delivery_status in ("retrying", "busy"):
                    color = self.colors.get("warning", "#a16207")
                details += "\n" + delivery_details
            text = details
        try:
            widget.configure(text=rtl_text_run(strip_bidi_format_controls(text)), fg=color)
        except tk.TclError:
            pass
        return status if status else None

    def _apply_auto_message_template_rtl(self, widget):
        try:
            widget.tag_configure("rasme_auto_message_rtl", justify="right")
            widget.tag_add("rasme_auto_message_rtl", "1.0", "end")
            if widget.edit_modified():
                widget.edit_modified(False)
        except tk.TclError:
            pass
        return None

    def _set_auto_message_status(self, text, color=None):
        try:
            self.auto_message_status.configure(
                text=rtl_text_run(strip_bidi_format_controls(str(text or ""))),
                fg=color or self.colors.get("muted", "#777777"),
            )
        except (tk.TclError, AttributeError):
            pass

    def _load_auto_message_settings(self, settings=None):
        try:
            settings = settings or self.auto_message_store.load()
            for event_key, definition in EVENT_DEFINITIONS.items():
                config = settings.get("events", {}).get(event_key, {})
                self.auto_message_vars[event_key].set(bool(config.get("enabled", False)))
                widget = self.auto_message_template_texts[event_key]
                widget.delete("1.0", "end")
                widget.insert("1.0", str(config.get("message_template") or definition["message_template"]))
                self._apply_auto_message_template_rtl(widget)
                trigger_var = self.auto_message_trigger_vars.get(event_key)
                if trigger_var is not None:
                    key = "threshold_percent" if "threshold_percent" in definition else "days_before"
                    trigger_var.set(to_persian_digits(str(config.get(key, definition[key]))))
            welcome_definition = SYSTEM_MESSAGE_DEFINITIONS["welcome_after_link"]
            welcome = settings.get("system_messages", {}).get("welcome_after_link", {})
            self.auto_message_welcome_var.set(
                bool(welcome.get("enabled", welcome_definition.get("enabled", True)))
            )
            self.auto_message_welcome_text.delete("1.0", "end")
            self.auto_message_welcome_text.insert(
                "1.0", str(welcome.get("message_template") or welcome_definition["message_template"]),
            )
            self._apply_auto_message_template_rtl(self.auto_message_welcome_text)
            return True
        except Exception as exc:
            self._set_auto_message_status(str(exc), self.colors.get("danger", "#b91c1c"))
            return False

    def _reset_auto_message_templates(self):
        for event_key, definition in EVENT_DEFINITIONS.items():
            widget = self.auto_message_template_texts.get(event_key)
            if widget is None:
                continue
            widget.delete("1.0", "end")
            widget.insert("1.0", definition["message_template"])
            self._apply_auto_message_template_rtl(widget)
        welcome_definition = SYSTEM_MESSAGE_DEFINITIONS["welcome_after_link"]
        self.auto_message_welcome_text.delete("1.0", "end")
        self.auto_message_welcome_text.insert("1.0", welcome_definition["message_template"])
        self._apply_auto_message_template_rtl(self.auto_message_welcome_text)
        self._set_auto_message_status(
            "متن‌های پیش‌فرض اعلان‌ها و خوش‌آمد در کادرها قرار گرفتند؛ برای ثبت، «ذخیرهٔ پیام‌های خودکار» را بزن.",
            self.colors.get("muted", "#777777"),
        )

    def _save_auto_message_settings(self):
        if not self.can_configure_points:
            self._set_auto_message_status("برای تغییر پیام‌های خودکار، دسترسی تنظیمات سیستم لازم است.", self.colors.get("danger", "#b91c1c"))
            return
        try:
            events = {}
            for event_key, definition in EVENT_DEFINITIONS.items():
                event = {
                    "enabled": bool(self.auto_message_vars[event_key].get()),
                    "message_template": strip_bidi_format_controls(
                        normalize_persian_input_text(
                            self.auto_message_template_texts[event_key].get("1.0", "end-1c"),
                            convert_digits=True,
                        )
                    ).strip(),
                }
                trigger_var = self.auto_message_trigger_vars.get(event_key)
                if trigger_var is not None:
                    raw_value = to_standard_decimal_text(trigger_var.get() or "")
                    if not raw_value or not raw_value.isdigit():
                        raise ValueError("مقدار شرط پیام «{}» باید عدد صحیح باشد.".format(definition["label"]))
                    event_key_name = "threshold_percent" if "threshold_percent" in definition else "days_before"
                    event[event_key_name] = int(raw_value)
                events[event_key] = event
            welcome_template = strip_bidi_format_controls(
                normalize_persian_input_text(
                    self.auto_message_welcome_text.get("1.0", "end-1c"), convert_digits=True,
                )
            ).strip()
            system_messages = {
                "welcome_after_link": {
                    "enabled": bool(self.auto_message_welcome_var.get()),
                    "message_template": welcome_template,
                },
            }
            settings = self.auto_message_store.save(events, system_messages=system_messages)
            baseline = {}
            runtime = getattr(self, "customer_club_bot_runtime", None)
            notifier = getattr(runtime, "auto_messages_service", None) if runtime is not None else None
            if notifier is not None:
                baseline = notifier.initialize_baselines()
            welcome_refreshed = False
            if runtime is not None:
                refresh_message_settings = getattr(runtime, "refresh_message_settings", None)
                if callable(refresh_message_settings):
                    welcome_refreshed = bool(refresh_message_settings())
            enabled_count = sum(1 for item in settings["events"].values() if item.get("enabled"))
            status = "تنظیمات ذخیره شد؛ {} نوع پیام خودکار فعال است. رویدادهای موجود فقط مبنا شدند و پیام عقب‌گردی ارسال نشد.".format(to_persian_digits(enabled_count))
            if settings.get("system_messages", {}).get("welcome_after_link", {}).get("enabled"):
                status += " پیام خوش‌آمد پس از اتصال فعال است."
            else:
                status += " پس از اتصال فقط تأیید کوتاه اتصال ارسال می‌شود."
            if runtime is not None and not welcome_refreshed:
                status += " تنظیم پیام خوش‌آمد ذخیره شد؛ برای اعمال قطعی، ربات باشگاه را یک بار راه‌اندازی مجدد کن."
            if baseline.get("baseline_events"):
                status += " {} وضعیت فعلی برای جلوگیری از ارسال تکراری ثبت شد.".format(to_persian_digits(baseline["baseline_events"]))
            self._set_auto_message_status(status, self.colors.get("success", "#287c58"))
        except Exception as exc:
            self._set_auto_message_status(str(exc), self.colors.get("danger", "#b91c1c"))

    def _build_campaigns_section(self):
        section = build_kodkhoda_section(
            self.frame, "پیام‌های گروهی و سبدهای خرید", self.font_family, self.theme_name, padx=8, pady=7,
        )
        section.pack(fill="x", padx=10, pady=6)
        tk.Label(
            section.content,
            text=rtl_text_run("پیام معرفی هدف یا سبد خرید پس از تأیید مدیر فقط برای مشتریانی صف می‌شود که به همین ربات باشگاه متصل و به یک پرونده پیوند داده شده‌اند. ارسال در صف پس‌زمینه انجام می‌شود."),
            bg=self.colors["surface"], fg=self.colors["muted"], font=(self.font_family, 9),
            anchor="e", justify="right", wraplength=1000,
        ).pack(fill="x", padx=8, pady=(4, 7))
        columns = ("status", "count", "kind", "created", "title")
        self.campaign_history_tree = ttk.Treeview(section.content, columns=columns, show="headings", height=7)
        headings = {
            "status": ("وضعیت", 210), "count": ("تعداد در صف", 100),
            "kind": ("نوع پیام", 120), "created": ("زمان ایجاد", 160), "title": ("عنوان", 260),
        }
        for col in columns:
            title, width = headings[col]
            self.campaign_history_tree.heading(col, text=rtl_text_run(title), anchor="e")
            self.campaign_history_tree.column(col, width=width, minwidth=70, anchor="e", stretch=(col == "title"))
        self.campaign_history_tree.pack(fill="x", padx=8, pady=6)
        _install_kodkhoda_tree_gridlines(self.campaign_history_tree, self.colors)
        self.campaign_history_tree.bind("<<TreeviewSelect>>", self._show_selected_club_campaign, add="+")
        buttons = tk.Frame(section.content, bg=self.colors["surface"])
        buttons.pack(fill="x", padx=8, pady=(0, 7))
        self.campaign_send_button = build_kodkhoda_button(
            buttons, "ارسال پیش‌نویس انتخاب‌شده", self._send_selected_club_campaign,
            self.font_family, self.theme_name, width=24,
        )
        self.campaign_send_button.pack(side="right", padx=3)
        self.campaign_refresh_button = build_kodkhoda_button(
            buttons, "به‌روزرسانی فهرست", self._refresh_campaign_history,
            self.font_family, self.theme_name, width=17,
        )
        self.campaign_refresh_button.pack(side="right", padx=3)
        if not self.can_configure_points:
            self.campaign_send_button.configure(state="disabled")
        self._refresh_campaign_history()

    def _show_selected_club_campaign(self, _event=None):
        selected = getattr(self, "campaign_history_tree", None)
        selection = selected.selection() if selected is not None else ()
        if not selection:
            return
        try:
            campaign = self.campaign_store.get_campaign(str(selection[0]))
            if campaign and hasattr(self, "notification_preview"):
                self.notification_preview.configure(text=rtl_text_run(strip_bidi_format_controls(campaign.get("message") or "")))
                self._set_notification_status(text="پیش‌نمایش پیام گروهی انتخاب‌شده؛ برای ارسال دکمهٔ «ارسال پیش‌نویس انتخاب‌شده» را بزن.", fg=self.colors["muted"])
        except Exception as exc:
            self._set_notification_status(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _apply_notification_template_rtl(self, _event=None):
        """Right-align the editable message without replacing text or moving the caret."""
        widget = getattr(self, "notification_template_text", None)
        if widget is None:
            return None
        try:
            widget.tag_configure("rasme_notification_rtl", justify="right")
            widget.tag_add("rasme_notification_rtl", "1.0", "end")
            # Reset Tk's modified flag after applying a formatting-only update.
            # This does not alter text content, insertion position, or selection.
            if widget.edit_modified():
                widget.edit_modified(False)
        except tk.TclError:
            return None
        return None

    def _set_notification_status(self, text="", fg=None):
        """Render status and validation text with RTL layout and Persian digits/letters."""
        clean_text = strip_bidi_format_controls(str(text or ""))
        options = {"text": rtl_text_run(clean_text)}
        if fg is not None:
            options["fg"] = fg
        try:
            self.notification_status.configure(**options)
        except (tk.TclError, AttributeError):
            return None
        return None

    def _load_notification_settings(self):
        try:
            settings = self.notifications_store.load()
            self.notification_enabled_var.set(bool(settings.get("enabled")))
            self.notification_auto_send_var.set(bool(settings.get("auto_send", False)))
            self.notification_once_var.set(bool(settings.get("notify_once", True)))
            stored_template = settings.get("message_template") or DEFAULT_NOTIFICATION_TEMPLATE
            self.notification_template_text.delete("1.0", "end")
            self.notification_template_text.insert("1.0", stored_template)
            self._apply_notification_template_rtl()
            matching_preset = next(
                (name for name, value in self.notification_preset_templates.items() if value == stored_template),
                None,
            )
            self.notification_preset_var.set(matching_preset or "تبریک با جزئیات")
            self._refresh_notification_history(settings.get("history", []))
        except Exception as exc:
            self._set_notification_status(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _apply_notification_preset(self):
        preset = self.notification_preset_templates.get(self.notification_preset_var.get())
        if not preset:
            self._set_notification_status(
                text=rtl_text_run("یک قالب آماده از فهرست انتخاب کن."), fg=self.colors["muted"],
            )
            return
        self.notification_template_text.delete("1.0", "end")
        self.notification_template_text.insert("1.0", preset)
        self._apply_notification_template_rtl()
        self._set_notification_status(
            text=rtl_text_run("متن آماده در کادر قرار گرفت؛ برای نگه‌داشتنش «ذخیرهٔ تنظیمات پیام» را بزن."),
            fg=self.colors["muted"],
        )

    def _reset_notification_template(self):
        self.notification_preset_var.set("تبریک با جزئیات")
        self.notification_template_text.delete("1.0", "end")
        self.notification_template_text.insert("1.0", DEFAULT_NOTIFICATION_TEMPLATE)
        self._apply_notification_template_rtl()
        self._set_notification_status(
            text=rtl_text_run("متن پیش‌فرض برگردانده شد؛ برای ذخیره، دکمهٔ «ذخیرهٔ تنظیمات پیام» را بزن."),
            fg=self.colors["muted"],
        )

    def _template_text(self):
        value = self.notification_template_text.get("1.0", "end-1c")
        return strip_bidi_format_controls(normalize_persian_input_text(value, convert_digits=True)).strip()

    def _validate_notification_template(self, template):
        if not template:
            raise ValueError("متن پیام را وارد کن.")
        if len(template) > 3500:
            raise ValueError("متن پیام طولانی است؛ حداکثر ۳۵۰۰ نویسه وارد کن.")
        fields = re.findall(r"\{([^{}]+)\}", template)
        unknown = sorted(set(fields) - ALLOWED_TEMPLATE_FIELDS)
        if unknown:
            raise ValueError("نام متغیر پیام معتبر نیست: {}. از متغیرهای راهنما استفاده کن.".format("، ".join(unknown)))
        if "{" in re.sub(r"\{[^{}]+\}", "", template) or "}" in re.sub(r"\{[^{}]+\}", "", template):
            raise ValueError("یکی از آکولادهای متغیر پیام ناقص است.")

    def _save_notification_settings(self):
        if not self.can_configure_points:
            return
        try:
            template = self._template_text()
            self._validate_notification_template(template)
            notifications_enabled = bool(self.notification_enabled_var.get())
            auto_send_requested = bool(self.notification_auto_send_var.get())
            if auto_send_requested and not notifications_enabled:
                raise ValueError(
                    "برای فعال‌شدن ارسال خودکار، اول «فعال‌بودن تهیهٔ اعلان‌های رسیدن به هدف» را هم روشن کن."
                )
            settings = self.notifications_store.save_settings(
                notifications_enabled, bool(self.notification_once_var.get()), template,
                auto_send=auto_send_requested,
            )
            runtime = getattr(self, "customer_club_bot_runtime", None)
            goal_notifier = getattr(runtime, "goal_notification_service", None)
            if settings.get("enabled") and settings.get("auto_send") and goal_notifier is not None:
                baseline = goal_notifier.initialize_baseline()
            else:
                baseline = {}
            if settings.get("enabled") and settings.get("auto_send"):
                status_text = (
                    "تنظیمات ذخیره شد و ارسال خودکار روشن است. از این به بعد، تکمیل‌های جدید هدف برای مشتریان متصل به ربات باشگاه در صف ارسال قرار می‌گیرند؛ "
                    "هدف‌هایی که قبل از فعال‌سازی کامل شده‌اند پیام خودکار نمی‌گیرند."
                )
            else:
                status_text = (
                    "تنظیمات اعلان ذخیره شد؛ ارسال خودکار خاموش است و دکمهٔ بررسی هدف‌ها فقط پیش‌نویس می‌سازد. "
                    "پیام گروهی هدف یا سبد خرید همچنان جداگانه با تأیید مدیر ارسال می‌شود."
                )
            self._set_notification_status(
                text=status_text,
                fg=self.colors.get("success", "#287c58"),
            )
            self._refresh_notification_history()
        except Exception as exc:
            self._set_notification_status(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _render_notification_message(self, template, customer, target, progress, remaining, reward, period):
        values = {
            "customer": str(customer or "مشتری عزیز"), "target": str(target or "هدف باشگاه"),
            "progress": str(progress or "۰٪"), "remaining": str(remaining or "۰"),
            "reward": str(reward or "طبق تنظیم هدف"), "period": str(period or "بازهٔ تعریف‌شده"),
        }
        try:
            rendered = normalize_persian_input_text(template.format(**values), convert_digits=True)
            return strip_bidi_format_controls(rendered).strip()
        except (KeyError, ValueError, IndexError) as exc:
            raise ValueError("متن پیام با متغیرهای تعریف‌شده هماهنگ نیست: {}".format(str(exc)))

    def _preview_notification_template(self):
        try:
            template = self._template_text()
            self._validate_notification_template(template)
            selected_target = self._selected_target() if getattr(self, "_page_mode", "") == "targets" else None
            target_name = str(selected_target.get("name")) if selected_target else "هدف فروش ماه جاری"
            period = TARGET_PERIOD_LABELS.get(selected_target.get("period"), "ماه شمسی جاری") if selected_target else "ماه شمسی جاری"
            reward = (selected_target.get("reward_text") or "طبق تنظیم هدف") if selected_target else "طبق تنظیم هدف"
            output = self._render_notification_message(
                template, "نمونه مشتری", target_name, "۱۰۰٪", "۰", reward, period,
            )
            self.notification_preview.configure(text=rtl_text_run(output))
            self._set_notification_status(text="این فقط پیش‌نمایش است و پیام واقعی ارسال نمی‌شود.", fg=self.colors["muted"])
        except Exception as exc:
            self._set_notification_status(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _prepare_target_notifications(self):
        if not self.can_configure_points:
            return
        try:
            template = self._template_text()
            self._validate_notification_template(template)
            notifications_enabled = bool(self.notification_enabled_var.get())
            auto_send_requested = bool(self.notification_auto_send_var.get())
            if auto_send_requested and not notifications_enabled:
                raise ValueError(
                    "برای فعال‌شدن ارسال خودکار، اول «فعال‌بودن تهیهٔ اعلان‌های رسیدن به هدف» را هم روشن کن."
                )
            settings = self.notifications_store.save_settings(
                notifications_enabled, bool(self.notification_once_var.get()), template,
                auto_send=auto_send_requested,
            )
            if not settings.get("enabled"):
                self._set_notification_status(
                    text="تهیهٔ اعلان‌ها خاموش است؛ برای ساخت پیش‌نویس، گزینهٔ بالای صفحه را روشن و ذخیره کن.",
                    fg=self.colors["muted"],
                )
                return
            targets = [row for row in self.target_store.load().get("targets", []) if row.get("enabled", True)]
            events = []
            stamp = datetime.now().astimezone().isoformat(timespec="seconds")
            for target in targets:
                start, end, period_label = _period_bounds(target.get("period"))
                period_key = "{}..{}".format(start or "ابتدا", end or "اکنون")
                for row in self._target_progress_rows(target):
                    if not row.get("achieved"):
                        continue
                    daily_suffix = "|{}".format(stamp[:10]) if not settings.get("notify_once", True) else ""
                    event_key = "{}|{}|{}{}".format(
                        target["target_id"], row["customer_id"], period_key, daily_suffix,
                    )
                    progress = "۱۰۰٪"
                    remaining_text = self._format_target_measure(target, row["remaining"])
                    message = self._render_notification_message(
                        template, row["customer"], target["name"], progress,
                        remaining_text, target.get("reward_text") or "طبق تنظیم هدف", period_label,
                    )
                    events.append({
                        "event_key": event_key, "customer_id": row["customer_id"],
                        "customer": row["customer"], "target_id": target["target_id"],
                        "target": target["name"], "period": period_label,
                        "message": message, "created_at": stamp,
                    })
            added, updated = self.notifications_store.add_prepared_events(events)
            self._refresh_notification_history(updated.get("history", []))
            self._set_notification_status(
                text="{} پیش‌نویس تازه آماده شد؛ {} موردِ واجد هدف پیدا شد. هیچ پیام شبکه‌ای ارسال نشد.".format(
                    to_persian_digits(added), to_persian_digits(len(events)),
                ), fg=self.colors.get("success", "#287c58"),
            )
        except Exception as exc:
            self._set_notification_status(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _refresh_notification_history(self, history=None):
        if not hasattr(self, "notification_history_tree"):
            return
        self.notification_history_tree.delete(*self.notification_history_tree.get_children())
        if history is None:
            history = self.notifications_store.load().get("history", [])
        for item in reversed(list(history or [])):
            event_id = str(item.get("event_id") or "")
            created = format_local_jalali_datetime(item.get("created_at"), date_only=False) if item.get("created_at") else "—"
            self.notification_history_tree.insert(
                "", "end", iid=event_id or None,
                values=tuple(rtl_text_run(value) for value in (
                    item.get("status") or "پیش‌نویس؛ ارسال نشده", created,
                    item.get("target") or "—", item.get("customer") or "—",
                )),
            )
        refresh = getattr(self.notification_history_tree, "_kodkhoda_gridlines_refresh", None)
        if callable(refresh):
            refresh()

    def _show_selected_notification(self, _event=None):
        selected = self.notification_history_tree.selection()
        if not selected:
            return
        event_id = str(selected[0])
        try:
            history = self.notifications_store.load().get("history", [])
            item = next((entry for entry in history if str(entry.get("event_id") or "") == event_id), None)
            if item:
                saved_message = normalize_persian_input_text(item.get("message") or "", convert_digits=True)
                self.notification_preview.configure(text=rtl_text_run(strip_bidi_format_controls(saved_message)))
        except Exception as exc:
            self._set_notification_status(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))
