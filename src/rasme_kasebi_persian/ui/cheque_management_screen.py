"""نمای دفتر چک و گزارش‌های فقط‌خواندنی.

این صفحه سوابق چک و گردش ممیزی‌شدهٔ آن را نشان می‌دهد. ثبت سند دریافت یا پرداخت
و اثر حسابداری چک فقط از فرم‌های «دریافت» و «پرداخت» انجام می‌شود.
"""
import tkinter as tk
from rasme_kasebi_persian.ui.responsive_treeview import make_treeview_responsive
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
import re
import json
import html
import tempfile
import zipfile
from pathlib import Path
from tkinter import ttk, messagebox, filedialog
from datetime import date, datetime, timedelta

from rasme_kasebi_persian.core.jalali import format_jalali, jalali_to_gregorian
from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.searchable_record_picker import open_party_picker
from rasme_kasebi_persian.ui.jalali_date_picker import JalaliCalendarPopup
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button as _base_build_kodkhoda_button,
    build_kodkhoda_header, build_kodkhoda_section,
    configure_kodkhoda_treeview, configure_kodkhoda_tree_rows,
    configure_rtl_combobox, theme_colors, bind_mousewheel_scrolling,
    build_rtl_field_caption,
)
from rasme_shared_core.cheques import (
    ChequeValidationError, STATUS_TITLES, DIRECTION_TITLES,
    STATUSES,
)
from rasme_shared_core.persian_text import (
    rtl_isolated_text_run, normalize_persian_display, rtl_money_text, rtl_widget_text,
    bind_persian_input,
)
from rasme_shared_core.persian_text import to_standard_digits, to_persian_digits
from rasme_shared_core.persian_text import search_matches
from rasme_shared_core.cheque_alerts import normalize_cheque_alert_preferences
from rasme_shared_core.financial_setup import CURRENCY_TITLES, format_decimal_persian
from rasme_shared_core.iran_banks import IRANIAN_BANKS
from rasme_kasebi_persian.ui.local_printing import open_local_html_file
from rasme_kasebi_persian.ui.financial_transactions_screen import open_document_settlement_dialog
from rasme_kasebi_persian.ui.purchase_printing import _base_html as _shared_report_base_html
from rasme_kasebi_persian.ui.report_layout import record_audit_fields, record_audit_display
from rasme_kasebi_persian.ui.localized_excel import write_xlsx
from rasme_kasebi_persian.ui.status_highlights import cheque_row_tag, configure_cheque_status_tags
from rasme_kasebi_persian.ui.persian_input import bind_grouped_amount_entry


def build_kodkhoda_button(parent, text, command, font_family="Vazirmatn",
                           theme_name="ذغالی و طلایی", primary=False,
                           width=None):
    """Cheque-screen button using the application's RTL alignment contract."""
    button = _base_build_kodkhoda_button(
        parent, text, command, font_family, theme_name, primary=primary, width=width,
    )
    button.configure(anchor="e", justify="right")
    return button


def _parse_jalali_date(value, title):
    raw = to_standard_digits(str(value or "")).replace("-", "/").replace(".", "/")
    parts = raw.split("/")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError("{} را به شکل سال/ماه/روز شمسی وارد کنید.".format(title))
    try:
        year, month, day = [int(part) for part in parts]
        return jalali_to_gregorian(year, month, day).isoformat()
    except Exception:
        raise ValueError("{} معتبر نیست.".format(title))


def _parse_amount(value):
    raw = to_standard_digits(str(value or ""))
    for char in (",", "٬", "،", " ", "\u00a0"):
        raw = raw.replace(char, "")
    if not raw.isdigit() or int(raw) <= 0:
        raise ValueError("مبلغ چک باید عدد صحیح و بیشتر از صفر باشد.")
    return int(raw)


def _money(amount, currency):
    text = to_persian_digits("{:,.0f}".format(int(amount or 0)).replace(",", "٬"))
    return rtl_money_text(text, CURRENCY_TITLES.get(currency, currency))


def build_returned_cheque_receipt_html(cheque, delivery_event, theme_name="ذغالی و طلایی",
                                       user_display_name_resolver=None):
    """Build the returned-cheque handover receipt with the shared report template."""
    cheque = dict(cheque or {})
    delivery_event = dict(delivery_event or {})

    def shown_date(value):
        try:
            return format_jalali(date.fromisoformat(str(value)), persian_digits=True)
        except (TypeError, ValueError):
            return normalize_persian_display(value or "—")

    receipt_no = delivery_event.get("receipt_no") or "—"
    recipient = delivery_event.get("recipient_name_snapshot") or cheque.get("party_name_snapshot") or "—"
    cheque_number = cheque.get("cheque_number") or "—"
    amount = _money(cheque.get("amount_minor"), cheque.get("currency_code", "IRT"))
    fields = (
        ("شماره رسید", receipt_no),
        ("نام تحویل‌گیرنده", recipient),
        ("شماره چک", cheque_number),
        ("بانک", cheque.get("bank_name") or "—"),
        ("مبلغ", amount),
        ("تاریخ سررسید", shown_date(cheque.get("due_date"))),
        ("تاریخ برگشت بانکی", shown_date(delivery_event.get("bank_return_date"))),
        ("تاریخ عودت فیزیکی", shown_date(delivery_event.get("handover_date"))),
        ("علت برگشت", delivery_event.get("bank_return_reason") or "—"),
        ("توضیحات", delivery_event.get("note") or "—"),
    )
    summary_fields = (
        ("شماره رسید", receipt_no, "document-number"),
        ("طرف حساب", recipient, ""),
        ("شماره چک", cheque_number, ""),
        ("تاریخ عودت", shown_date(delivery_event.get("handover_date")), ""),
    ) + record_audit_fields(delivery_event, user_display_name_resolver)
    rows = [(label, value) for label, value in fields]
    document = _shared_report_base_html(
        "رسید عودت چک برگشتی",
        "تحویل فیزیکی چک برگشتی به صادرکنندهٔ اصلی",
        ("عنوان", "مقدار"), rows, theme_name, landscape=False,
        summary_fields=summary_fields, document_type="cheque_return_receipt",
    )
    colors = theme_colors(theme_name)
    print_control = (
        '<button class="no-print-action" type="button" onclick="window.print()">چاپ رسید</button>'
    )
    print_css = (
        '<style>.no-print-action{display:block;margin:0 auto 10px;padding:7px 22px;border:0;'
        'border-radius:4px;background:%s;color:#fff;font-family:Vazirmatn,Tahoma,sans-serif;'
        'font-size:10pt;cursor:pointer}.no-print-action:focus{outline:2px solid %s;outline-offset:2px}'
        '@media print{.no-print-action{display:none}}</style>'
    ) % (colors.get("navy", "#102B40"), colors.get("accent", "#0C9D96"))
    document = document.replace("</head>", print_css + "</head>")
    document = document.replace("><header class=\"header\">", ">" + print_control + "<header class=\"header\">", 1)
    notice = (
        '<section class="note" style="margin-top:12px">'
        '<strong>تأیید تحویل</strong><p>اینجانب دریافت فیزیکی چک فوق را پس از برگشت بانکی تأیید می‌کنم.</p>'
        '<div style="display:grid;grid-template-columns:1fr 1fr;gap:28px;margin-top:42px">'
        '<div style="border-top:1px solid #8795a1;padding-top:8px;text-align:center">نام و امضای تحویل‌دهنده</div>'
        '<div style="border-top:1px solid #8795a1;padding-top:8px;text-align:center">نام و امضای تحویل‌گیرنده</div>'
        '</div></section>'
    )
    return document.replace("</table>", "</table>" + notice, 1)


def _persian_display_text(value):
    """Normalize Persian glyphs and localize visible digits without mutating stored data."""
    return to_persian_digits(normalize_persian_display(str(value if value not in (None, "") else "—"), convert_digits=True))


def _persian_event_lines(lines):
    """Localize all visible numerals in cheque-history descriptions."""
    return [_persian_display_text(line) for line in lines]


def _jalali_datetime_display(value):
    """Show stored UTC/offset ISO timestamps in the computer's local Jalali date/time."""
    raw = str(value or "").strip()
    if not raw:
        return "—"
    try:
        normalized = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
        stamp = datetime.fromisoformat(normalized)
        # Naive legacy values are interpreted as local wall-clock times. Aware
        # UTC/offset timestamps are converted before extracting either date or time.
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone()
        shown = format_jalali(stamp.date(), persian_digits=True)
        if "T" in raw or " " in raw:
            shown += "  {}".format(to_persian_digits(stamp.strftime("%H:%M")))
        return shown
    except (TypeError, ValueError, OverflowError):
        try:
            return format_jalali(date.fromisoformat(raw[:10]), persian_digits=True)
        except (TypeError, ValueError):
            return normalize_persian_display(raw)


FOLLOW_UP_FILTER_OPTIONS = (
    "همه", "نزدیک سررسید", "سررسید امروز", "سررسیدگذشته",
    "در جریان وصول", "برگشتی", "وصول‌شده / پاس‌شده",
)


def _follow_up_query_filters(filter_title, as_of=None, preferences=None):
    """Translate follow-up buckets to SQL filters before rows are loaded."""
    title = str(filter_title or "همه")
    if title == "همه":
        return {}
    today = as_of or date.today()
    settings = normalize_cheque_alert_preferences(preferences)
    active_statuses = ("received", "transferred", "issued")
    if title == "در جریان وصول":
        return {"statuses": ("in_clearing",)}
    if title == "برگشتی":
        return {"statuses": ("returned",)}
    if title == "وصول‌شده / پاس‌شده":
        return {"statuses": ("collected", "collected_cash", "paid")}
    if title == "نزدیک سررسید":
        horizon = max(
            int(settings.get("received_days_before") or 0),
            int(settings.get("issued_days_before") or 0),
        )
        if horizon <= 0:
            return {"statuses": tuple(), "due_from": (today + timedelta(days=1)).isoformat(),
                    "due_to": (today + timedelta(days=0)).isoformat()}
        return {
            "statuses": active_statuses,
            "due_from": (today + timedelta(days=1)).isoformat(),
            "due_to": (today + timedelta(days=horizon)).isoformat(),
        }
    if title == "سررسید امروز":
        return {"statuses": active_statuses, "due_from": today.isoformat(), "due_to": today.isoformat()}
    if title == "سررسیدگذشته":
        return {"statuses": active_statuses, "due_to": (today - timedelta(days=1)).isoformat()}
    return {}


def _filter_follow_up_rows(rows, filter_title, as_of=None, preferences=None):
    """Apply management follow-up report buckets to real cheque rows."""
    title = str(filter_title or "همه")
    if title == "همه":
        return list(rows or ())
    today = as_of or date.today()
    settings = normalize_cheque_alert_preferences(preferences)
    result = []
    settled_statuses = ("collected", "collected_cash", "paid")
    for row in rows or ():
        status = str(row.get("status") or "")
        if title == "در جریان وصول":
            include = status == "in_clearing"
        elif title == "برگشتی":
            include = status == "returned"
        elif title == "وصول‌شده / پاس‌شده":
            include = status in settled_statuses
        else:
            active_statuses = ("received", "transferred") if row.get("direction") == "received" else ("issued",)
            if status not in active_statuses:
                continue
            try:
                due = date.fromisoformat(str(row.get("due_date") or ""))
            except (TypeError, ValueError):
                continue
            delta = (due - today).days
            horizon = settings["received_days_before"] if row.get("direction") == "received" else settings["issued_days_before"]
            if title == "نزدیک سررسید":
                include = 1 <= delta <= horizon
            elif title == "سررسید امروز":
                include = delta == 0
            elif title == "سررسیدگذشته":
                include = delta < 0
            else:
                include = True
        if include:
            result.append(row)
    return result


def _cheque_cell_text(column, value):
    """Return Treeview-safe cell text without bidi control characters.

    Classic Tk/Treeview builds on Windows 7 can fail to paint a row when its
    cell text contains directional marks (even when the record is present).
    Column anchors already establish the visual alignment, so the cheque
    register uses clean Unicode text at this widget boundary. Numeric cheque
    identifiers remain LTR; Persian labels and amounts retain Persian digits.
    """
    text = str(value or "")
    for marker in ("\u200e", "\u200f", "\u202a", "\u202b", "\u202c",
                   "\u202d", "\u202e", "\u2066", "\u2067", "\u2068", "\u2069"):
        text = text.replace(marker, "")
    if column in ("number", "sayadi"):
        # Cheque numbers and Sayadi IDs remain logically unchanged in storage,
        # but their visible digits follow the Persian UI standard.
        return normalize_persian_display(text, convert_digits=True)
    # Digits in all user-facing cheque tables follow the Persian numeral
    # standard. Technical IDs keep their Latin letters, but their numerals are
    # localized and their widgets remain aligned by column anchors.
    return (normalize_persian_display(text, convert_digits=True))


class ChequeSearchPicker:
    """Searchable modal selector for the cheque register.

    The main operations page deliberately avoids an always-visible Treeview:
    classic Tk versions on older Windows builds can fail to paint its rows.
    This dialog presents each cheque as a clickable, status-tinted card and
    supports searching by party, bank, cheque number, Sayadi ID and amount.
    """

    def __init__(self, parent, rows, on_select, font_family, theme_name,
                 selected_id="", selected_ids=(), initial_direction="", initial_status="", initial_search="",
                 detail_loader=None, category_title="", operation_callback=None,
                 service=None, page_size=150, base_filters=None):
        self.parent = parent
        self.root = parent.winfo_toplevel()
        self.rows = [dict(row) for row in (rows or ())]
        self.all_rows_by_id = {str(row.get("id") or ""): dict(row)
                               for row in self.rows if row.get("id")}
        self.service = service
        self.base_filters = dict(base_filters or {})
        self.page_size = max(50, min(300, int(page_size or 150)))
        self.page_offset = 0
        self.page_has_more = False
        self._search_refresh_job = None
        self.filtered = []
        self.on_select = on_select
        self.detail_loader = detail_loader
        self.category_title = str(category_title or "")
        self.operation_callback = operation_callback
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.selected_id = str(selected_id or "")
        self.selected_ids = {str(item) for item in (selected_ids or ()) if str(item)}
        if self.selected_id:
            self.selected_ids.add(self.selected_id)
        self._selection_vars = {}
        self.initial_direction = str(initial_direction or "")
        self.initial_status = str(initial_status or "")
        self.initial_search = str(initial_search or "")
        self.window = tk.Toplevel(self.root)
        self.window.title("جست‌وجو و انتخاب چک")
        self.window.configure(bg=self.colors["background"])
        self.window.transient(self.root)
        screen_w = int(self.window.winfo_screenwidth() or 1366)
        screen_h = int(self.window.winfo_screenheight() or 768)
        width = min(1080, max(820, screen_w - 80))
        height = min(650, max(520, screen_h - 90))
        self.window.geometry("{}x{}+{}+{}".format(
            width, height, max(0, (screen_w - width) // 2),
            max(0, (screen_h - height) // 2),
        ))
        self.window.minsize(min(780, width), min(480, height))
        self._build()
        self.refresh()
        self.window.grab_set()
        self.search_entry.focus_set()

    def _build(self):
        title = tk.Label(
            self.window, text=("{} | فهرست کامل چک‌ها".format(self.category_title)
                               if self.category_title else "جست‌وجو و انتخاب چک"),
            bg=self.colors["background"], fg=self.colors["navy"],
            font=(self.font_family, 12, "bold"), anchor="center",
        )
        title.pack(fill="x", padx=12, pady=(10, 5))

        filters = tk.Frame(
            self.window, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
        )
        filters.pack(fill="x", padx=12, pady=5)
        tk.Label(
            filters, text="جست‌وجو بر اساس نام شخص، بانک، شماره چک یا شناسه صیادی",
            bg=self.colors["surface"], fg=self.colors["text"],
            font=(self.font_family, 8, "bold"), anchor="e", justify="right",
        ).pack(fill="x", padx=8, pady=(6, 2))
        controls = tk.Frame(filters, bg=self.colors["surface"])
        controls.pack(fill="x", padx=8, pady=(1, 7))
        self.search_var = tk.StringVar(
            value=_persian_display_text(self.initial_search) if self.initial_search else ""
        )
        self.search_entry = ttk.Entry(
            controls, textvariable=self.search_var, justify="right",
            font=(self.font_family, 10),
        )
        self.search_entry.pack(side="right", fill="x", expand=True, ipady=4, padx=(0, 6))
        bind_persian_input(self.search_entry, convert_digits=True, live=False)
        base_direction = str(self.base_filters.get("direction") or self.initial_direction or "")
        base_status = str(self.base_filters.get("status") or self.initial_status or "")
        self.direction_var = tk.StringVar(value={"received": "چک دریافتی", "issued": "چک پرداختی"}.get(base_direction, "همه"))
        self.direction_filter = ttk.Combobox(
            controls, textvariable=self.direction_var,
            values=("همه", "چک دریافتی", "چک پرداختی"),
            state="readonly", width=14, justify="right",
            font=(self.font_family, 9),
        )
        self.direction_filter.pack(side="right", padx=4)
        configure_rtl_combobox(
            self.direction_filter, self.font_family, 9,
            self.theme_name, self.colors,
        )
        self.status_var = tk.StringVar(value=STATUS_TITLES.get(base_status, "همه"))
        self.status_filter = ttk.Combobox(
            controls, textvariable=self.status_var,
            values=("همه",) + tuple(STATUS_TITLES.values()),
            state="readonly", width=18, justify="right",
            font=(self.font_family, 9),
        )
        self.status_filter.pack(side="right", padx=4)
        configure_rtl_combobox(
            self.status_filter, self.font_family, 9,
            self.theme_name, self.colors,
        )
        if self.base_filters.get("direction"):
            self.direction_filter.configure(state="disabled")
        if self.base_filters.get("status"):
            self.status_filter.configure(state="disabled")
        self.search_var.trace_add(
            "write", lambda *_args: self._schedule_refresh() if self.service else self.refresh()
        )
        self.direction_filter.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        self.status_filter.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        self.search_entry.bind("<Return>", lambda _event: self._select_first_or_selected())

        legend_shell = tk.Frame(
            self.window, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
        )
        legend_shell.pack(fill="x", padx=12, pady=(1, 5), anchor="e")
        tk.Label(
            legend_shell, text="راهنمای وضعیت چک‌ها", bg=self.colors["surface"],
            fg=self.colors["navy"], font=(self.font_family, 8, "bold"),
            anchor="e", justify="right", padx=8, pady=3,
        ).pack(fill="x")
        legend = tk.Frame(legend_shell, bg=self.colors["surface"])
        self.status_legend = legend
        legend.pack(fill="x", padx=6, pady=(0, 5), anchor="e")
        legend_items = (
            ("چک صادرشده", "#BFD5FA", "#173E78"),
            ("وصول بانکی", "#8DDDD4", "#07564F"),
            ("وصول نقدی", "#BFE8CB", "#14532D"),
            ("چک پاس‌شده", "#DCCBFA", "#4C2782"),
            ("در جریان وصول", "#FFD47A", "#694100"),
            ("منتقل‌شده به شخص دیگر", "#E8DDF7", "#503878"),
            ("برگشتی", "#F2BAC5", "#821D32"),
        )
        for caption, tint, ink in legend_items:
            chip = tk.Label(
                legend, text=caption, bg=tint, fg=ink,
                font=(self.font_family, 8, "bold"), relief="solid", bd=1,
                padx=7, pady=3, anchor="e", justify="right",
            )
            chip.pack(side="right", padx=3)

        list_host = tk.Frame(
            self.window, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
        )
        list_host.pack(fill="both", expand=True, padx=12, pady=5)
        self.canvas = tk.Canvas(
            list_host, bg=self.colors["surface"], highlightthickness=0,
            borderwidth=0,
        )
        self.scrollbar = ttk.Scrollbar(list_host, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.cards_host = tk.Frame(self.canvas, bg=self.colors["surface"])
        self.canvas_window = self.canvas.create_window(
            (0, 0), window=self.cards_host, anchor="nw",
        )
        self.cards_host.bind(
            "<Configure>",
            lambda _event: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.canvas.bind(
            "<Configure>",
            lambda event: self.canvas.itemconfigure(self.canvas_window, width=event.width),
        )
        self.empty_label = tk.Label(
            list_host, text="چکی با این مشخصات پیدا نشد.",
            bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 10), anchor="center",
        )
        self.empty_label.place(relx=0.5, rely=0.5, anchor="center")
        self.count_var = tk.StringVar(value="تعداد نتایج ۰")
        footer = tk.Frame(self.window, bg=self.colors["background"])
        footer.pack(fill="x", padx=12, pady=(4, 10))
        tk.Label(
            footer, textvariable=self.count_var, bg=self.colors["background"],
            fg=self.colors["muted"], font=(self.font_family, 8), anchor="e", justify="right",
        ).pack(side="right", padx=5)
        self.select_all_button = build_kodkhoda_button(
            footer, "علامت همهٔ نتایج", self._toggle_all_filtered,
            self.font_family, self.theme_name,
        )
        self.select_all_button.pack(side="right", padx=4)
        self.select_button = build_kodkhoda_button(
            footer, "انتخاب چک‌ها", self._choose_checked,
            self.font_family, self.theme_name, primary=True,
        )
        self.select_button.pack(side="right", padx=4)
        self.cancel_button = build_kodkhoda_button(
            footer, "انصراف", self.close, self.font_family, self.theme_name,
        )
        self.cancel_button.pack(side="right", padx=4)
        self.previous_page_button = build_kodkhoda_button(
            footer, "صفحه قبل", self._previous_page, self.font_family, self.theme_name,
        )
        self.previous_page_button.pack(side="left", padx=3)
        self.page_label = tk.Label(
            footer, text="صفحه ۱", bg=self.colors["background"],
            fg=self.colors["muted"], font=(self.font_family, 8),
        )
        self.page_label.pack(side="left", padx=4)
        self.next_page_button = build_kodkhoda_button(
            footer, "صفحه بعد", self._next_page, self.font_family, self.theme_name,
        )
        self.next_page_button.pack(side="left", padx=3)
        if not self.service:
            self.previous_page_button.configure(state="disabled")
            self.next_page_button.configure(state="disabled")
            self.page_label.configure(text="همه نتایج")

    @staticmethod
    def _status_palette(row):
        status = str(row.get("status") or "")
        direction = str(row.get("direction") or "")
        if status == "returned_delivered":
            return "#E7D7C3", "#62431F"
        if status == "returned":
            return "#F5CDD2", "#851D2C"
        if status == "in_clearing":
            return "#FFE2A6", "#704500"
        if status == "collected":
            return "#A9E6E0", "#075E57"
        if status == "paid":
            return "#DCCBFA", "#4C2782"
        if status == "transferred":
            return "#E8DDF7", "#503878"
        if status == "collected_cash":
            return "#D7EFD7", "#1E6534"
        if direction == "issued" and status == "issued":
            return "#CFE0FF", "#173E78"
        return "#F1F5F8", "#243447"

    def _card_text(self, row):
        party = row.get("party_name_snapshot") or "بدون نام شخص"
        bank = row.get("bank_name") or "بدون بانک"
        number = to_persian_digits(str(row.get("cheque_number") or "—"))
        amount = _money(row.get("amount_minor"), row.get("currency_code", "IRT"))
        try:
            due = format_jalali(date.fromisoformat(row["due_date"]))
        except (KeyError, TypeError, ValueError):
            due = "—"
        status = STATUS_TITLES.get(row.get("status"), row.get("status") or "—")
        direction = DIRECTION_TITLES.get(row.get("direction"), row.get("direction") or "—")
        sayadi = to_persian_digits(str(row.get("sayadi_id") or "—"))
        party = normalize_persian_display(party)
        bank = normalize_persian_display(bank)
        return rtl_isolated_text_run((
            "{}    |    {}    |    شماره چک {}\n"
            "مبلغ {}    |    سررسید {}    |    {}    |    {}    |    صیادی {}"
        ).format(party, bank, number, amount, due, status, direction, sayadi))

    def _schedule_refresh(self):
        if self._search_refresh_job is not None:
            try:
                self.root.after_cancel(self._search_refresh_job)
            except tk.TclError:
                pass
        self.page_offset = 0
        try:
            self._search_refresh_job = self.root.after(250, self.refresh)
        except tk.TclError:
            self._search_refresh_job = None

    def _previous_page(self):
        if not self.service or self.page_offset <= 0:
            return
        self.page_offset = max(0, self.page_offset - self.page_size)
        self.refresh(reset_page=False)

    def _next_page(self):
        if not self.service or not self.page_has_more:
            return
        self.page_offset += self.page_size
        self.refresh(reset_page=False)

    def refresh(self, reset_page=True):
        if self.service:
            if reset_page:
                self.page_offset = 0
            query = self.search_var.get().strip()
            direction = {"همه": "", "چک دریافتی": "received", "چک پرداختی": "issued"}.get(
                self.direction_var.get(), ""
            )
            status_title = self.status_var.get()
            status = "" if status_title == "همه" else next(
                (code for code, title in STATUS_TITLES.items() if title == status_title), ""
            )
            query_filters = dict(self.base_filters)
            if "direction" not in query_filters:
                query_filters["direction"] = direction
            if "status" not in query_filters:
                query_filters["status"] = status
            query_filters.update({
                "search": query, "limit": self.page_size + 1, "offset": self.page_offset,
            })
            fetched = self.service.list_cheques(**query_filters)
            self.page_has_more = len(fetched) > self.page_size
            self.rows = [dict(row) for row in fetched[:self.page_size]]
            for row in self.rows:
                cheque_id = str(row.get("id") or "")
                if cheque_id:
                    self.all_rows_by_id[cheque_id] = dict(row)
            if hasattr(self, "page_label"):
                page_number = (self.page_offset // self.page_size) + 1
                self.page_label.configure(text="صفحه {}".format(to_persian_digits(page_number)))
                self.previous_page_button.configure(state=("normal" if self.page_offset else "disabled"))
                self.next_page_button.configure(state=("normal" if self.page_has_more else "disabled"))
            rows = list(self.rows)
        else:
            query = self.search_var.get().strip()
            direction = {"همه": "", "چک دریافتی": "received", "چک پرداختی": "issued"}.get(
                self.direction_var.get(), ""
            )
            status_title = self.status_var.get()
            status = "" if status_title == "همه" else next(
                (code for code, title in STATUS_TITLES.items() if title == status_title), ""
            )
            rows = []
            for row in self.rows:
                if direction and row.get("direction") != direction:
                    continue
                if status and row.get("status") != status:
                    continue
                if not search_matches(
                    query, row.get("party_name_snapshot"), row.get("bank_name"),
                    row.get("cheque_number"), row.get("sayadi_id"),
                    row.get("amount_minor"), row.get("branch_name"),
                ):
                    continue
                rows.append(row)
        for child in self.cards_host.winfo_children():
            child.destroy()
        self.filtered = rows
        self._selection_vars = {}
        for index, row in enumerate(rows):
            cheque_id = str(row.get("id") or "")
            background, foreground = self._status_palette(row)
            selected = cheque_id in self.selected_ids
            row_host = tk.Frame(
                self.cards_host, bg=background, relief="solid", bd=1,
                highlightthickness=2 if selected else 1,
                highlightbackground=self.colors.get("accent", "#109E98") if selected else foreground,
            )
            row_host.pack(fill="x", padx=8, pady=4)
            check_var = tk.BooleanVar(value=selected)
            self._selection_vars[cheque_id] = check_var
            card_line = tk.Frame(row_host, bg=background)
            card_line.pack(fill="x")
            check_row, check, _check_label = build_rtl_checkbox(
                card_line, "انتخاب", check_var, self.font_family, bg=background,
                fg=foreground, selectcolor=self.colors["surface"],
                command=lambda item=dict(row), var=check_var: self._toggle_checked(item, var),
                font_size=8, bold=True, padx=4, pady=2, wraplength=120,
            )
            check_row.pack(side="right", padx=(4, 2), pady=2)
            card = tk.Button(
                card_line, text=self._card_text(row),
                command=lambda item=dict(row): self._open_details(item),
                bg=background, fg=foreground,
                activebackground=background, activeforeground=foreground,
                relief="flat", bd=0,
                anchor="e", justify="right", wraplength=930,
                font=(self.font_family, 9, "bold" if selected else "normal"),
                padx=10, pady=7, cursor="hand2",
            )
            card.pack(side="right", fill="x", expand=True, padx=(2, 5), pady=2)
            if self.operation_callback:
                action_strip = tk.Frame(row_host, bg=background)
                action_strip.pack(fill="x", padx=7, pady=(0, 5))
                for action_key, action_title in self._row_actions(row):
                    action_button = build_kodkhoda_button(
                        action_strip, action_title,
                        lambda item=dict(row), key=action_key: self._run_row_action(item, key),
                        self.font_family, self.theme_name,
                        primary=(action_key in ("pass", "confirm")),
                    )
                    action_button.configure(font=(self.font_family, 8, "bold"), height=1)
                    action_button.pack(side="right", padx=3, pady=1)
        if rows:
            self.empty_label.place_forget()
            self.select_button.configure(state="normal")
            self.select_all_button.configure(state="normal")
        else:
            self.empty_label.place(relx=0.5, rely=0.5, anchor="center")
            self.select_button.configure(state="disabled")
            self.select_all_button.configure(state="disabled")
        self._sync_selection_buttons()
        self.canvas.yview_moveto(0.0)

    @staticmethod
    def _row_actions(row):
        direction = str(row.get("direction") or "")
        status = str(row.get("status") or "")
        if direction == "issued" and status == "issued":
            return (("pass", "ثبت پاس شدن"), ("return", "ثبت برگشت"), ("edit", "اصلاح اطلاعات"))
        if direction == "received" and status == "received":
            return (("deposit", "واگذاری به بانک"), ("cash", "وصول نقدی"),
                    ("return", "ثبت برگشت"), ("edit", "اصلاح اطلاعات"))
        if direction == "received" and status == "in_clearing":
            return (("confirm", "تأیید وصول بانکی"), ("return", "ثبت برگشت"))
        if direction == "received" and status == "returned":
            return (("return_delivery", "عودت به صادرکننده و چاپ رسید"),)
        if status == "transferred":
            return (("return", "ثبت برگشت"), ("edit", "اصلاح اطلاعات"))
        return ()

    def _run_row_action(self, row, action_key):
        if self.operation_callback:
            self.operation_callback(dict(row), action_key)
            self.close()

    def _toggle_checked(self, row, variable):
        cheque_id = str(row.get("id") or "")
        if variable.get():
            self.selected_ids.add(cheque_id)
        else:
            self.selected_ids.discard(cheque_id)
        self._sync_selection_buttons()

    def _sync_selection_buttons(self):
        count = len(self.selected_ids)
        self.select_button.configure(
            text="انتخاب {} چک".format(to_persian_digits(count)),
            state="normal" if count else "disabled",
        )
        self.count_var.set("تعداد نتایج {} | انتخاب‌شده {}".format(
            to_persian_digits(len(self.filtered)), to_persian_digits(count)))
        all_visible_selected = bool(self.filtered) and all(
            str(row.get("id") or "") in self.selected_ids for row in self.filtered
        )
        self.select_all_button.configure(
            text="لغو علامت این صفحه" if all_visible_selected else
            ("علامت همهٔ این صفحه" if self.service else "علامت همهٔ نتایج")
        )

    def _toggle_all_filtered(self):
        visible = {str(row.get("id") or "") for row in self.filtered}
        if visible and visible.issubset(self.selected_ids):
            self.selected_ids.difference_update(visible)
        else:
            self.selected_ids.update(visible)
        self.refresh(reset_page=False)

    def _choose_checked(self):
        rows = [dict(self.all_rows_by_id[cheque_id]) for cheque_id in sorted(self.selected_ids)
                if cheque_id in self.all_rows_by_id]
        if self.service:
            missing = self.selected_ids.difference(self.all_rows_by_id)
            for cheque_id in sorted(missing):
                try:
                    found = self.service.list_cheques(cheque_id=cheque_id)
                except Exception:
                    found = ()
                if found:
                    self.all_rows_by_id[cheque_id] = dict(found[0])
                    rows.append(dict(found[0]))
        if not rows:
            return
        if self.on_select:
            self.on_select(rows)
        self.close()

    def _choose_from_details(self, row):
        cheque_id = str((row or {}).get("id") or "")
        if cheque_id:
            self.selected_ids.add(cheque_id)
        self._choose_checked()

    def _select_first_or_selected(self):
        wanted = next((row for row in self.filtered
                       if str(row.get("id") or "") == self.selected_id), None)
        row = wanted or (self.filtered[0] if self.filtered else None)
        if row:
            self._open_details(row)

    def _open_details(self, row):
        """Open a readable report for the clicked cheque before selecting it."""
        bundle = None
        if self.detail_loader:
            try:
                bundle = self.detail_loader(str(row.get("id") or ""))
            except Exception as exc:
                messagebox.showerror(
                    "جزئیات چک", "خواندن جزئیات چک انجام نشد.\n{}".format(exc),
                    parent=self.window,
                )
                return None
        dialog = ChequeDetailsDialog(
            self.window, row, bundle or {"record": dict(row)},
            self.font_family, self.theme_name,
            on_choose=lambda item: self._choose_from_details(item),
        )
        self._active_details = dialog
        return dialog

    def _select(self, row):
        if self.on_select:
            self.on_select([dict(row)])
        self.close()

    def close(self):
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


class ChequeDetailsDialog:
    """Scrollable, read-only cheque profile and lifecycle report."""

    def __init__(self, parent, row, bundle, font_family, theme_name, on_choose=None):
        self.parent = parent
        self.row = dict((bundle or {}).get("record") or row or {})
        self.bundle = bundle or {}
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_choose = on_choose
        self.window = tk.Toplevel(parent)
        self.window.title("جزئیات کامل چک")
        self.window.configure(bg=self.colors["background"])
        self.window.transient(parent)
        screen_w = int(self.window.winfo_screenwidth() or 1366)
        screen_h = int(self.window.winfo_screenheight() or 768)
        width = min(1120, max(820, screen_w - 70))
        height = min(700, max(540, screen_h - 80))
        self.window.geometry("{}x{}+{}+{}".format(
            width, height, max(0, (screen_w-width)//2), max(0, (screen_h-height)//2)
        ))
        self.window.minsize(min(780, width), min(500, height))
        self._build()

    @staticmethod
    def _clean(value):
        text = str(value if value not in (None, "") else "—")
        for marker in ("\u200e", "\u200f", "\u202a", "\u202b", "\u202c",
                       "\u202d", "\u202e", "\u2066", "\u2067", "\u2068", "\u2069"):
            text = text.replace(marker, "")
        return _persian_display_text(text)

    def _status_palette(self):
        return ChequeSearchPicker._status_palette(self.row)

    def _field_value(self, key, value):
        if key in ("issue_date", "due_date") and value:
            try:
                return format_jalali(date.fromisoformat(str(value)))
            except (TypeError, ValueError):
                return normalize_persian_display(self._clean(value))
        if key in ("created_at", "updated_at"):
            return _jalali_datetime_display(value)
        if key in ("cheque_number", "sayadi_id"):
            return to_persian_digits(self._clean(value))
        if key == "amount_minor":
            return _money(value, self.row.get("currency_code", "IRT"))
        if key == "direction":
            return DIRECTION_TITLES.get(value, self._clean(value))
        if key == "status":
            return STATUS_TITLES.get(value, self._clean(value))
        if key == "currency_code":
            return CURRENCY_TITLES.get(value, self._clean(value))
        return self._clean(value)

    def _build(self):
        status_bg, status_fg = self._status_palette()
        header = tk.Frame(self.window, bg=self.colors["background"])
        header.pack(fill="x", padx=14, pady=(10, 7))
        tk.Label(
            header, text="جزئیات کامل چک", bg=self.colors["background"],
            fg=self.colors["navy"], font=(self.font_family, 13, "bold"), anchor="e", justify="right",
        ).pack(side="right", fill="x", expand=True)
        tk.Label(
            header, text=STATUS_TITLES.get(self.row.get("status"), self._clean(self.row.get("status"))),
            bg=status_bg, fg=status_fg, font=(self.font_family, 9, "bold"),
            relief="solid", bd=1, padx=12, pady=5, anchor="center",
        ).pack(side="right", padx=4)

        body = tk.Frame(self.window, bg=self.colors["surface"],
                        highlightbackground=self.colors["border"], highlightthickness=1)
        body.pack(fill="both", expand=True, padx=14, pady=4)
        canvas = tk.Canvas(body, bg=self.colors["surface"], highlightthickness=0, borderwidth=0)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        content = tk.Frame(canvas, bg=self.colors["surface"])
        win_id = canvas.create_window((0, 0), window=content, anchor="nw")
        content.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))
        section = tk.Frame(content, bg=self.colors["surface"])
        section.pack(fill="x", padx=10, pady=(8, 4))
        tk.Label(section, text="اطلاعات اصلی چک", bg=self.colors["surface"],
                 fg=self.colors["navy"], font=(self.font_family, 10, "bold"), anchor="e", justify="right").pack(fill="x", pady=(0, 5))
        fields = [
            ("نام شخص", "party_name_snapshot"), ("نوع چک", "direction"),
            ("شماره چک", "cheque_number"), ("بانک", "bank_name"),
            ("شعبه", "branch_name"), ("مبلغ", "amount_minor"),
            ("واحد پول", "currency_code"), ("تاریخ صدور", "issue_date"),
            ("تاریخ سررسید", "due_date"), ("وضعیت", "status"),
            ("شناسه صیادی", "sayadi_id"), ("دارنده فعلی", "current_holder_name_snapshot"),
            ("شناسه حساب بانکی", "financial_account_id"), ("شناسه پرونده چک", "id"),
            ("توضیحات", "description"), ("تاریخ ثبت", "created_at"),
            ("ثبت‌کننده", "created_by_user_id"), ("آخرین ویرایش", "updated_at"),
            ("آخرین ویرایشگر", "updated_by_user_id"),
        ]
        grid = tk.Frame(section, bg=self.colors["surface"])
        grid.pack(fill="x")
        for col in range(4):
            grid.grid_columnconfigure(col, weight=1 if col in (0, 2) else 0)
        for index in range(0, len(fields), 2):
            row_no = index // 2
            for pair_no, (label, key) in enumerate(fields[index:index+2]):
                label_col = 3 - pair_no * 2
                value_col = label_col - 1
                value = self._field_value(key, self.row.get(key))
                tk.Label(grid, text=label, bg=self.colors.get("header_soft", "#EAF0F6"),
                         fg=self.colors["text"], font=(self.font_family, 8, "bold"),
                         anchor="e", justify="right", padx=7, pady=6).grid(
                    row=row_no, column=label_col, sticky="nsew", padx=1, pady=1)
                tk.Label(grid, text=value, bg=self.colors["surface"], fg=self.colors["text"],
                         font=(self.font_family, 9), anchor="e", justify="right",
                         padx=8, pady=6, wraplength=380).grid(
                    row=row_no, column=value_col, sticky="nsew", padx=1, pady=1)

        self._add_event_section(content, "تاریخچه وضعیت‌ها", self._status_events())
        self._add_event_section(content, "سوابق واگذاری و دارنده چک", self._holder_events())
        self._add_event_section(content, "اتصال به اسناد مالی", self._financial_events())
        self._add_event_section(content, "سوابق وصول و تسویه", self._settlement_events())
        self._add_event_section(content, "سوابق پاس شدن چک صادرشده", self._issued_pass_events())
        self._add_event_section(content, "سوابق واگذاری به بانک", self._deposit_events())
        self._add_event_section(content, "سوابق برگشت چک", self._return_events())
        self._add_event_section(content, "سوابق اصلاح اطلاعات", self._edit_events())

        footer = tk.Frame(self.window, bg=self.colors["background"])
        footer.pack(fill="x", padx=14, pady=(5, 10))
        if self.on_choose:
            choose = build_kodkhoda_button(
                footer, "انتخاب این چک برای عملیات", self._choose,
                self.font_family, self.theme_name, primary=True,
            )
            choose.pack(side="right", padx=4)
        close = build_kodkhoda_button(
            footer, "بستن", self.window.destroy, self.font_family, self.theme_name,
        )
        close.pack(side="right", padx=4)

    def _add_event_section(self, parent, title, events):
        if not events:
            return
        section = tk.Frame(parent, bg=self.colors["surface"],
                           highlightbackground=self.colors["border"], highlightthickness=1)
        section.pack(fill="x", padx=10, pady=5)
        tk.Label(section, text=title, bg=self.colors["surface"], fg=self.colors["navy"],
                 font=(self.font_family, 9, "bold"), anchor="e", justify="right").pack(fill="x", padx=8, pady=(5, 2))
        for index, event in enumerate(events):
            tint = self.colors.get("header_soft", "#EEF3F7") if index % 2 == 0 else self.colors["surface"]
            tk.Label(section, text=rtl_isolated_text_run(event), bg=tint, fg=self.colors["text"],
                     font=(self.font_family, 8), anchor="e", justify="right",
                     wraplength=980, padx=8, pady=5).pack(fill="x", padx=5, pady=1)

    def _status_events(self):
        result = []
        for item in self.bundle.get("status_history", ()):
            before = STATUS_TITLES.get(item.get("from_status"), item.get("from_status") or "—")
            after = STATUS_TITLES.get(item.get("to_status"), item.get("to_status") or "—")
            result.append("{} | {} ← {} | {}".format(
                _jalali_datetime_display(item.get("event_at", "—")), after, before, item.get("note") or "بدون توضیح"))
        return _persian_event_lines(result)

    def _holder_events(self):
        result = []
        for item in self.bundle.get("holder_history", ()):
            result.append("{} | از {} به {} | {}".format(
                _jalali_datetime_display(item.get("event_at", "—")), item.get("from_holder_name_snapshot") or "—",
                item.get("to_holder_name_snapshot") or "—", item.get("note") or "بدون توضیح"))
        return _persian_event_lines(result)

    def _financial_events(self):
        result = []
        component_titles = {
            "cheque_received": "اتصال چک دریافتی به سند مالی",
            "cheque_issued": "اتصال چک پرداختی به سند مالی",
            "cheque_transfer": "انتقال چک در سند مالی",
            "cheque_return": "برگشت چک در سند مالی",
        }
        for item in self.bundle.get("financial_history", ()):
            result.append("{} | {} | شناسه سند دریافت/پرداخت {} | ثبت‌کننده {} | {}".format(
                _jalali_datetime_display(item.get("event_at", "—")),
                component_titles.get(item.get("component_type"), item.get("component_type") or "رویداد مالی"),
                item.get("cash_transaction_id") or "—", item.get("actor_user_id") or "—",
                item.get("note") or "بدون توضیح"))
        return _persian_event_lines(result)

    def _settlement_events(self):
        result = []
        for item in self.bundle.get("settlement_history", ()):
            kind = "وصول بانکی" if item.get("settlement_type") == "bank" else "وصول نقدی"
            amount = _money(item.get("amount_minor"), item.get("currency_code", "IRT"))
            result.append("{} | {} | {} | حساب {} | {} | {}".format(
                _jalali_datetime_display(item.get("settlement_date", "—")), kind, amount,
                item.get("financial_account_id") or "—",
                "سند حسابداری {}".format(item.get("accounting_journal_id") or "—"),
                item.get("note") or "بدون توضیح"))
        return _persian_event_lines(result)

    def _issued_pass_events(self):
        result = []
        for item in self.bundle.get("issued_pass_history", ()):
            result.append("{} | حساب بانکی {} | مبلغ {} | شماره پیگیری {} | سند حسابداری {} | ثبت‌کننده {} | {}".format(
                _jalali_datetime_display(item.get("pass_date", "—")), item.get("financial_account_id") or "—",
                _money(item.get("amount_minor"), item.get("currency_code", "IRT")),
                item.get("bank_reference") or "—", item.get("accounting_journal_id") or "—",
                item.get("actor_user_id") or "—", item.get("note") or "بدون توضیح"))
        return _persian_event_lines(result)

    def _deposit_events(self):
        result = []
        for item in self.bundle.get("deposits", ()):
            state = {"in_clearing": "در جریان وصول", "collected": "وصول‌شده", "returned": "برگشتی"}.get(item.get("status"), item.get("status"))
            result.append("{} | وضعیت {} | تاریخ تأیید {} | حساب بانکی {} | {} | {}".format(
                _jalali_datetime_display(item.get("deposit_date", "—")), state or "—", _jalali_datetime_display(item.get("confirmed_date")),
                item.get("bank_account_id") or "—",
                "سند حسابداری {}".format(item.get("accounting_journal_id") or "—"),
                item.get("note") or "بدون توضیح"))
        return _persian_event_lines(result)

    def _return_events(self):
        return _persian_event_lines(["{} | علت برگشت: {}".format(
            _jalali_datetime_display(item.get("return_date", "—")), item.get("reason") or "—")
            for item in self.bundle.get("return_history", ())])

    def _edit_events(self):
        return _persian_event_lines(["{} | علت اصلاح: {}".format(
            _jalali_datetime_display(item.get("edited_at", "—")), item.get("reason") or "—")
            for item in self.bundle.get("edit_history", ())])

    def _choose(self):
        try:
            self.window.destroy()
        except tk.TclError:
            pass
        if self.on_choose:
            self.on_choose(dict(self.row))


class ChequeManagementFrame:
    """Filterable check register with controlled lifecycle transitions."""

    # ترتیب ستون‌ها مطابق درخواست کاربر؛ از راست به چپ
    COLUMNS = ("party", "bank", "number", "sayadi", "amount", "due", "status", "direction")
    HEADINGS = {
        "party": "نام شخص", "bank": "بانک", "number": "شماره چک",
        "sayadi": "شناسه صیادی", "amount": "مبلغ", "due": "تاریخ سررسید",
        "status": "وضعیت", "direction": "نوع چک",
    }
    WIDTHS = {"party": 150, "bank": 120, "number": 125, "sayadi": 145,
              "amount": 115, "due": 110, "status": 180, "direction": 100}

    def __init__(self, parent, cheque_service, party_service=None,
                 financial_setup_service=None, current_user_id="", permissions=(),
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                 initial_direction="", initial_status="", screen_title="دفتر چک‌های دریافتی و پرداختی",
                 read_only=False, operations_mode=False, accounting_service=None,
                 initial_cheque_id="", cheque_alert_preferences=None):
        self.parent = parent
        self.window = parent.winfo_toplevel()
        self.service = cheque_service
        self.party_service = party_service
        self.financial_setup_service = financial_setup_service
        self.accounting_service = accounting_service
        self.operations_mode = bool(operations_mode)
        self.current_user_id = str(current_user_id or "")
        self.permissions = set(permissions or ())
        self.can_create = "cashbank.create" in self.permissions
        self.read_only = bool(read_only)
        # The reports page gets two truthful audit columns; keep the internal
        # operational/model columns unchanged so actions still use the same schema.
        self.table_columns = (tuple(self.COLUMNS) + ("registered_by", "registered_at")
                              if self.read_only and not self.operations_mode else tuple(self.COLUMNS))
        self.table_headings = dict(self.HEADINGS)
        self.table_headings.update({"registered_by": "ثبت‌کننده", "registered_at": "تاریخ و ساعت ثبت"})
        self.table_widths = dict(self.WIDTHS)
        self.table_widths.update({"registered_by": 135, "registered_at": 190})
        self.initial_direction = initial_direction if initial_direction in ("", "received", "issued") else ""
        self.initial_status = initial_status if initial_status in STATUS_TITLES else ""
        self.initial_cheque_id = str(initial_cheque_id or "").strip()
        self.cheque_alert_preferences = normalize_cheque_alert_preferences(cheque_alert_preferences)
        self.screen_title = str(screen_title or "دفتر چک‌های دریافتی و پرداختی")
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.rows_by_id = {}
        self.selected_id = ""
        self.selected_ids = []
        self._pending_action_jobs = set()
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._build()
        self._apply_initial_filters()
        self.refresh()

    def _label(self, parent, title, bg=None, fg=None, bold=True):
        """Create every small cheque-screen caption with the shared RTL rules."""
        return build_rtl_field_caption(
            parent, title, self.font_family, 8,
            bg or self.colors["surface"], fg or self.colors["text"], bold=bold,
            remove_colon=True,
        )

    def _combo(self, parent, values, width=20):
        widget = ttk.Combobox(
            parent, values=list(values), width=width, state="readonly",
            justify="right", font=(self.font_family, 9),
        )
        configure_rtl_combobox(widget, self.font_family, 9, self.theme_name, self.colors)
        return widget

    def _build_operations_workspace(self):
        """Dedicated, materially redesigned RTL operations workspace.

        Unlike the former three-equal-column toolbar, this layout uses a
        command rail on the right, a working area on the left, live summary
        tiles, and a visible review table containing only the selected cheques.
        """
        # The operations workspace is taller than the compact Windows 7
        # viewport. Put the complete page (including header and footer) in a
        # vertical Canvas so every section remains reachable by scrollbar or
        # mouse wheel.
        self.page_scroll_host = tk.Frame(self.frame, bg=self.colors["background"])
        self.page_scroll_host.pack(fill="both", expand=True)
        self.page_canvas = tk.Canvas(
            self.page_scroll_host, bg=self.colors["background"],
            highlightthickness=0, borderwidth=0,
        )
        self.page_scrollbar = ttk.Scrollbar(
            self.page_scroll_host, orient="vertical", command=self.page_canvas.yview,
        )
        self.page_canvas.configure(yscrollcommand=self.page_scrollbar.set)
        self.page_scrollbar.pack(side="right", fill="y")
        self.page_canvas.pack(side="left", fill="both", expand=True)
        self.content_frame = tk.Frame(self.page_canvas, bg=self.colors["background"])
        self._page_canvas_window = self.page_canvas.create_window(
            (0, 0), window=self.content_frame, anchor="nw",
        )
        self.content_frame.bind(
            "<Configure>",
            lambda _event: self.page_canvas.configure(
                scrollregion=self.page_canvas.bbox("all")
            ),
            add="+",
        )
        self.page_canvas.bind(
            "<Configure>",
            lambda event: self.page_canvas.itemconfigure(
                self._page_canvas_window, width=event.width
            ),
            add="+",
        )
        bind_mousewheel_scrolling(
            self.page_canvas, scope_widget=self.content_frame, axis="y",
        )
        self.header = build_kodkhoda_header(
            self.content_frame, self.screen_title, self.font_family,
            self.theme_name, height=UI_METRICS["form_header_height"],
        )
        palette = {
            "navy": "#173B56", "navy_soft": "#E8F0F6", "teal": "#079B96",
            "teal_dark": "#087E7A", "border": "#B7C9D5", "surface": "#FFFFFF",
            "background": self.colors["background"], "muted": "#647887",
            "ink": "#213746", "panel": "#F4F8FB", "green": "#E2F3E8",
            "blue": "#E4EEFC", "amber": "#FFF2D7", "red": "#FBE8EB",
        }
        info = tk.Frame(
            self.content_frame, bg="#FFF6E5", highlightbackground="#D5A34D",
            highlightthickness=1,
        )
        info.pack(fill="x", padx=12, pady=(4, 7))
        tk.Label(
            info,
            text=rtl_isolated_text_run(
                "مرکز مدیریت چک‌ها | انتخاب یک یا چند چک، مشاهدهٔ وضعیت و اجرای عملیات از پنل سمت راست"
            ),
            bg="#FFF6E5", fg="#684A17", font=(self.font_family, 8, "bold"),
            anchor="e", justify="right", padx=10, pady=5,
        ).pack(fill="x", anchor="e")

        # Four live summary tiles make the current work context immediately visible.
        metrics_host = tk.Frame(self.content_frame, bg=palette["background"])
        metrics_host.pack(fill="x", padx=12, pady=(0, 8))
        self.operation_metric_labels = {}
        self.operation_metric_tiles = {}
        # The eight dashboard buckets follow the exact lifecycle order requested.
        # The selection basket remains below; the former selection counter is
        # replaced by a dedicated list of bounced cheques physically returned.
        metric_rows = (
            (
                ("received", "چک‌های دریافتی", "۰", "#E2F3E8", "#23613B"),
                ("issued", "چک‌های پرداختی", "۰", "#E4EEFC", "#244C82"),
                ("transferred", "چک‌های منتقل‌شده به اشخاص دیگر", "۰", "#E8DDF7", "#503878"),
                ("clearing", "چک‌های در جریان وصول", "۰", "#FFF2D7", "#80510A"),
            ),
            (
                ("settled", "چک‌های وصول‌شده بانکی / نقدی", "۰", "#D6F0E9", "#075E57"),
                ("paid", "چک‌های پاس‌شده", "۰", "#E9DDFB", "#4C2782"),
                ("returned", "چک‌های برگشتی", "۰", "#FBE0E5", "#821D32"),
                ("returned_delivered", "چک‌های عودت داده‌شده", "۰", "#E7D7C3", "#62431F"),
            ),
        )
        for row_index, metric_specs in enumerate(metric_rows):
            metric_row = tk.Frame(metrics_host, bg=palette["background"])
            metric_row.pack(fill="x", pady=(0, 4 if row_index == 0 else 0))
            for key, title, initial, tile_bg, tile_fg in metric_specs:
                tile = tk.Frame(
                    metric_row, bg=tile_bg, height=58,
                    highlightbackground=palette["border"], highlightthickness=1,
                    bd=0, cursor="hand2",
                )
                # Fixed, shared tile height prevents long captions or platform
                # font metrics from making one KPI block taller than another.
                tile.pack(side="right", fill="x", expand=True, padx=4, pady=1)
                tile.pack_propagate(False)
                title_label = tk.Label(
                    tile, text=title, bg=tile_bg, fg=tile_fg,
                    font=(self.font_family, 8, "bold"), anchor="e", justify="right",
                    padx=10, pady=4, cursor="hand2",
                )
                title_label.pack(side="right", fill="x", expand=True)
                value = tk.Label(
                    tile, text=initial, bg=tile_bg, fg=tile_fg,
                    font=(self.font_family, 14, "bold"), anchor="center", justify="center",
                    padx=10, pady=4, cursor="hand2",
                )
                value.pack(side="left", padx=6)
                callback = lambda _event=None, k=key, t=title: self.open_metric_category(k, t)
                for widget in (tile, title_label, value):
                    widget.bind("<Button-1>", callback, add="+")
                self.operation_metric_labels[key] = value
                self.operation_metric_tiles[key] = tile

        footer = tk.Frame(self.content_frame, bg=palette["background"])
        self.footer = footer
        footer.pack(side="bottom", fill="x", padx=12, pady=(5, 7))
        self.result_count_var = tk.StringVar(master=footer, value="تعداد نتایج ۰")
        self.result_count_label = self._label(footer, "")
        self.result_count_label.bind_textvariable(self.result_count_var)
        self.result_count_label.pack(side="right", padx=(4, 10), anchor="e")
        self.history_button = build_kodkhoda_button(
            footer, "سابقه تغییرات", self._show_history,
            self.font_family, self.theme_name,
        )
        self.history_button.pack(side="left", padx=3)
        footer_note = tk.Label(
            footer, text="برای تغییر وضعیت یا ثبت عملیات، ابتدا چک را از جست‌وجو انتخاب کنید.",
            bg=palette["background"], fg=palette["muted"],
            font=(self.font_family, 8), anchor="e", justify="right",
        )
        footer_note.pack(side="right", padx=8)

        work_area = tk.Frame(self.content_frame, bg=palette["background"])
        work_area.pack(fill="both", expand=True, padx=12, pady=(0, 4))

        # RTL structure: the command rail is on the physical right; the
        # wider work area and selected-cheque review surface occupy the left.
        self.actions_rail_shell = tk.Frame(
            work_area, bg=palette["panel"], width=370,
            highlightbackground=palette["border"], highlightthickness=1,
        )
        self.actions_rail_shell.pack(side="right", fill="y", padx=(8, 0))
        self.actions_rail_shell.pack_propagate(False)
        self.actions_rail_canvas = tk.Canvas(
            self.actions_rail_shell, bg=palette["panel"],
            highlightthickness=0, borderwidth=0,
        )
        self.actions_rail_scrollbar = ttk.Scrollbar(
            self.actions_rail_shell, orient="vertical",
            command=self.actions_rail_canvas.yview,
        )
        self.actions_rail_canvas.configure(yscrollcommand=self.actions_rail_scrollbar.set)
        self.actions_rail_scrollbar.pack(side="right", fill="y")
        self.actions_rail_canvas.pack(side="left", fill="both", expand=True)
        self.actions_rail = tk.Frame(self.actions_rail_canvas, bg=palette["panel"])
        self._actions_rail_canvas_window = self.actions_rail_canvas.create_window(
            (0, 0), window=self.actions_rail, anchor="nw",
        )
        self.actions_rail.bind(
            "<Configure>",
            lambda _event: self.actions_rail_canvas.configure(
                scrollregion=self.actions_rail_canvas.bbox("all")
            ),
            add="+",
        )
        self.actions_rail_canvas.bind(
            "<Configure>",
            lambda event: self.actions_rail_canvas.itemconfigure(
                self._actions_rail_canvas_window, width=event.width
            ),
            add="+",
        )
        bind_mousewheel_scrolling(
            self.actions_rail_canvas, scope_widget=self.actions_rail, axis="y",
        )
        self.workspace = tk.Frame(work_area, bg=palette["background"])
        self.workspace.pack(side="left", fill="both", expand=True)

        # RIGHT: action command center.
        rail_header = tk.Frame(self.actions_rail, bg=palette["navy"])
        rail_header.pack(fill="x")
        tk.Label(
            rail_header, text="مرکز عملیات چک", bg=palette["navy"], fg="#FFFFFF",
            font=(self.font_family, 11, "bold"), anchor="e", justify="right",
            padx=12, pady=9,
        ).pack(fill="x")
        self.open_picker_button = build_kodkhoda_button(
            self.actions_rail, "جست‌وجو و انتخاب چک", self.open_cheque_picker,
            self.font_family, self.theme_name, primary=True,
        )
        self.open_picker_button.configure(anchor="e", justify="right", height=2,
                                          font=(self.font_family, 10, "bold"))
        self.open_picker_button.pack(fill="x", padx=9, pady=(9, 4))
        if self.can_create:
            self.add_button = build_kodkhoda_button(
                self.actions_rail, "ثبت چک جدید", self.open_create_dialog,
                self.font_family, self.theme_name, primary=False,
            )
            self.add_button.configure(anchor="e", justify="right", height=1,
                                      font=(self.font_family, 9, "bold"))
            self.add_button.pack(fill="x", padx=9, pady=(0, 4))

        self.selected_cheque_card = tk.Frame(
            self.actions_rail, bg="#EAF2F8", highlightbackground="#7DA5BA",
            highlightthickness=1,
        )
        self.selected_cheque_card.pack(fill="x", padx=8, pady=(3, 7))
        selected_title_bar = tk.Frame(self.selected_cheque_card, bg="#D4E6F0")
        selected_title_bar.pack(fill="x")
        tk.Label(
            selected_title_bar, text="سبد انتخاب عملیات", bg="#D4E6F0",
            fg=palette["navy"], font=(self.font_family, 9, "bold"),
            anchor="e", justify="right", padx=10, pady=4,
        ).pack(side="right", fill="x", expand=True)
        self.clear_selection_button = build_kodkhoda_button(
            selected_title_bar, "پاک‌کردن", self.clear_cheque_selection,
            self.font_family, self.theme_name,
        )
        self.clear_selection_button.configure(state="disabled", anchor="e", justify="right")
        self.clear_selection_button.pack(side="left", padx=5, pady=2)
        self.selected_summary = self._label(
            self.selected_cheque_card,
            "هنوز چکی انتخاب نشده است؛ از جست‌وجو انتخاب کنید.",
            bg="#EAF2F8", fg="#536B7B", bold=True,
        )
        self.selected_summary.pack(fill="x", padx=9, pady=5, anchor="e")

        def action_group(title, accent, body_bg):
            shell = tk.Frame(
                self.actions_rail, bg=body_bg,
                highlightbackground=palette["border"], highlightthickness=1,
            )
            shell.pack(fill="x", padx=8, pady=2)
            tk.Label(
                shell, text=title, bg=accent, fg="#FFFFFF",
                font=(self.font_family, 9, "bold"), anchor="e", justify="right",
                padx=10, pady=3,
            ).pack(fill="x")
            buttons = tk.Frame(shell, bg=body_bg)
            buttons.pack(fill="x", padx=4, pady=3)
            return shell, buttons

        self.collection_group, collection_buttons = action_group(
            "وصول و تسویه", "#078A83", "#EFF8F7",
        )
        self.transfer_group, transfer_buttons = action_group(
            "واگذاری و برگشت", "#356B91", "#F0F5F9",
        )
        self.tracking_group, tracking_buttons = action_group(
            "اطلاعات و پیگیری", "#526A7C", "#F3F6F8",
        )

        for buttons_host in (collection_buttons, transfer_buttons, tracking_buttons):
            buttons_host.grid_columnconfigure(0, weight=1, uniform="cheque_action_buttons")
            buttons_host.grid_columnconfigure(1, weight=1, uniform="cheque_action_buttons")

        def operation_button(parent, title, command, primary=False, row=0, column=0,
                             columnspan=1):
            button = build_kodkhoda_button(
                parent, title, command, self.font_family, self.theme_name, primary=primary,
            )
            button.configure(anchor="e", justify="right", height=2,
                             font=(self.font_family, 8, "bold"), wraplength=145)
            button.grid(row=row, column=column, columnspan=columnspan,
                        sticky="nsew", padx=2, pady=1)
            return button

        self.confirm_bank_button = operation_button(
            collection_buttons, "تأیید وصول بانکی", self.confirm_bank_selected,
            primary=True, row=0, column=1,
        )
        self.cash_collect_button = operation_button(
            collection_buttons, "وصول نقدی چک", self.cash_collect_selected,
            row=0, column=0,
        )
        self.pass_issued_button = operation_button(
            collection_buttons, "ثبت پاس شدن چک‌های انتخاب‌شده", self.pass_issued_selected,
            primary=True, row=1, column=0, columnspan=2,
        )
        self.pass_issued_button.configure(state="disabled")
        self.deposit_button = operation_button(
            transfer_buttons, "گذاشتن چک به حساب بانکی", self.deposit_selected,
            row=0, column=1,
        )
        self.return_button = operation_button(
            transfer_buttons, "ثبت برگشت چک", self.return_selected,
            row=0, column=0,
        )
        self.edit_button = operation_button(
            tracking_buttons, "اصلاح اطلاعات چک", self.edit_selected,
            primary=True, row=0, column=1,
        )
        # Only the edit button's palette is aligned to the turquoise new-cheque action.
        if getattr(self, "add_button", None) is not None:
            for option in ("bg", "fg", "activebackground", "activeforeground", "font"):
                self.edit_button.configure(**{option: self.add_button.cget(option)})
        self.returned_button = operation_button(
            tracking_buttons, "مشاهده چک‌های برگشتی", self.show_returned,
            row=0, column=0,
        )
        self.return_delivery_button = operation_button(
            tracking_buttons, "عودت چک برگشتی به صادرکننده و چاپ رسید",
            self.deliver_returned_selected, row=1, column=0, columnspan=2,
        )
        self.return_delivery_button.configure(state="disabled")

        if not self.can_create:
            for button_name in (
                "return_button", "cash_collect_button", "pass_issued_button",
                "deposit_button", "confirm_bank_button", "edit_button", "return_delivery_button",
            ):
                getattr(self, button_name).configure(state="disabled")

        # LEFT: search/filter workspace.
        search_panel = tk.Frame(
            self.workspace, bg=palette["surface"],
            highlightbackground=palette["border"], highlightthickness=1,
        )
        search_panel.pack(fill="x", pady=(0, 7))
        tk.Label(
            search_panel, text="جست‌وجو و پالایش چک‌ها", bg=palette["navy_soft"],
            fg=palette["navy"], font=(self.font_family, 10, "bold"),
            anchor="e", justify="right", padx=10, pady=7,
        ).pack(fill="x")
        filter_fields = tk.Frame(search_panel, bg=palette["surface"])
        filter_fields.pack(fill="x", padx=8, pady=(8, 4))
        self.status_filter = self._combo(
            filter_fields, ("همه",) + tuple(STATUS_TITLES.values()), 15,
        )
        self.status_filter.set(STATUS_TITLES.get(self.initial_status, "همه"))
        self.status_caption = self._label(filter_fields, "وضعیت", bg=palette["surface"])
        self.status_caption.pack(side="right", padx=(5, 2), pady=3)
        self.status_filter.pack(side="right", padx=(2, 10), pady=4, ipady=2)
        self.direction_filter = self._combo(
            filter_fields, ("همه", "چک دریافتی", "چک پرداختی"), 14,
        )
        self.direction_filter.set({"": "همه", "received": "چک دریافتی", "issued": "چک پرداختی"}[self.initial_direction])
        self.direction_caption = self._label(filter_fields, "نوع چک", bg=palette["surface"])
        self.direction_caption.pack(side="right", padx=(10, 2), pady=3)
        self.direction_filter.pack(side="right", padx=(2, 10), pady=4, ipady=2)
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(
            filter_fields, textvariable=self.search_var, justify="right",
            font=(self.font_family, 10),
        )
        bind_persian_input(self.search_entry, convert_digits=True, live=False)
        self.search_caption = self._label(
            filter_fields, "شماره، بانک یا طرف حساب", bg=palette["surface"],
        )
        self.search_caption.pack(side="right", padx=(10, 2), pady=3)
        self.search_entry.pack(side="right", fill="x", expand=True, padx=(2, 4), pady=4, ipady=5)
        self._sync_status_filter_values()
        self.direction_filter.bind("<<ComboboxSelected>>", self._on_direction_filter_changed)
        self.status_filter.bind("<<ComboboxSelected>>", lambda _e: self.refresh())
        self.search_entry.bind("<Return>", lambda _e: self.refresh())

        second_row = tk.Frame(search_panel, bg=palette["surface"])
        second_row.pack(fill="x", padx=8, pady=(2, 8))
        self.follow_up_filter = self._combo(second_row, FOLLOW_UP_FILTER_OPTIONS, 22)
        self.follow_up_filter.set("همه")
        self.follow_up_caption = self._label(
            second_row, "گزارش پیگیری", bg=palette["surface"],
        )
        self.follow_up_caption.pack(side="right", padx=(0, 3), pady=3)
        self.follow_up_filter.pack(side="right", padx=(4, 10), pady=3)
        self.follow_up_filter.bind("<<ComboboxSelected>>", lambda _e: self.refresh())
        self.refresh_button = build_kodkhoda_button(
            second_row, "به‌روزرسانی", self.refresh, self.font_family, self.theme_name,
        )
        self.export_excel_button = build_kodkhoda_button(
            second_row, "Excel", self.export_excel, self.font_family, self.theme_name,
        )
        self.print_button = build_kodkhoda_button(
            second_row, "چاپ / ذخیره PDF", self.print_report, self.font_family, self.theme_name,
        )
        self.print_button.pack(side="left", padx=3)
        self.export_excel_button.pack(side="left", padx=3)
        self.refresh_button.pack(side="left", padx=3)

        # A compact status legend lives inside the search workspace.
        legend_panel = tk.Frame(
            self.workspace, bg=palette["surface"],
            highlightbackground=palette["border"], highlightthickness=1,
        )
        legend_panel.pack(fill="x", pady=(0, 7))
        tk.Label(
            legend_panel, text="راهنمای رنگ وضعیت", bg=palette["surface"],
            fg=palette["navy"], font=(self.font_family, 9, "bold"),
            anchor="e", justify="right", padx=10, pady=5,
        ).pack(fill="x")
        legend = tk.Frame(legend_panel, bg=palette["surface"])
        legend.pack(fill="x", padx=6, pady=(0, 6), anchor="e")
        legend_items = (
            ("صادرشده", "#BFD5FA", "#173E78"),
            ("وصول بانکی", "#8DDDD4", "#07564F"),
            ("وصول نقدی", "#BFE8CB", "#14532D"),
            ("پاس‌شده", "#DCCBFA", "#4C2782"),
            ("در جریان وصول", "#FFD47A", "#694100"),
            ("برگشتی", "#F2BAC5", "#821D32"),
        )
        for title, tint, ink in legend_items:
            chip = tk.Label(
                legend, text=title, bg=tint, fg=ink,
                font=(self.font_family, 8, "bold"), relief="solid", bd=1,
                padx=8, pady=5, anchor="center", justify="center",
            )
            chip.pack(side="right", padx=3)

        # The table below is not the full cheque register. It is a visible
        # review basket for the records the operator explicitly selected.
        selection_panel = tk.Frame(
            self.workspace, bg=palette["surface"],
            highlightbackground=palette["border"], highlightthickness=1,
        )
        selection_panel.pack(fill="both", expand=True)
        selection_heading = tk.Frame(selection_panel, bg=palette["navy_soft"])
        selection_heading.pack(fill="x")
        tk.Label(
            selection_heading, text="مرور چک‌های انتخاب‌شده برای عملیات",
            bg=palette["navy_soft"], fg=palette["navy"],
            font=(self.font_family, 10, "bold"), anchor="e", justify="right",
            padx=10, pady=7,
        ).pack(fill="x")
        self.selection_empty_label = tk.Label(
            selection_panel,
            text="هنوز موردی انتخاب نشده است\nاز پنل سمت راست، جست‌وجو و انتخاب چک را باز کنید.",
            bg=palette["surface"], fg=palette["muted"],
            font=(self.font_family, 10), anchor="center", justify="center",
            padx=12, pady=18,
        )
        self.selection_empty_label.pack(fill="both", expand=True)
        tree_host = tk.Frame(selection_panel, bg=palette["surface"])
        tree_host.pack(fill="both", expand=True, padx=8, pady=8)
        self.selection_tree_host = tree_host
        selection_columns = ("party", "number", "amount", "status")
        style, _tree_colors = configure_kodkhoda_treeview(
            self.window, self.font_family, self.theme_name,
            style_prefix="ChequeSelectionBasket",
        )
        self.selection_tree = ttk.Treeview(
            tree_host, columns=selection_columns,
            displaycolumns=tuple(reversed(selection_columns)),
            show="headings", style=style, height=7, selectmode="browse",
        )
        self.selection_tree.heading("party", text="طرف حساب", anchor="e")
        self.selection_tree.heading("number", text="شماره چک", anchor="e")
        self.selection_tree.heading("amount", text="مبلغ", anchor="e")
        self.selection_tree.heading("status", text="وضعیت", anchor="e")
        self.selection_tree.column("party", width=220, minwidth=130, anchor="e", stretch=True)
        self.selection_tree.column("number", width=150, minwidth=100, anchor="e", stretch=True)
        self.selection_tree.column("amount", width=160, minwidth=120, anchor="e", stretch=True)
        self.selection_tree.column("status", width=180, minwidth=150, anchor="e", stretch=True)
        configure_cheque_status_tags(self.selection_tree, self.colors)
        self.selection_tree.pack(fill="both", expand=True)
        self.selection_tree.bind("<Double-1>", self._open_reviewed_cheque_details, add="+")
        # The selected-record table starts hidden until a selection is made.
        tree_host.pack_forget()

        # Model adapter remains hidden and continues to drive all legacy actions.
        self._model_tree_host = tk.Frame(self.frame, width=900, height=360)
        self._model_tree_host.place(x=-12000, y=-12000, width=900, height=360)
        style, self.colors = configure_kodkhoda_treeview(
            self.window, self.font_family, self.theme_name, style_prefix="ChequeRegister",
        )
        screen_height = max(600, int(self.window.winfo_screenheight() or 768))
        visible_rows = max(13, min(22, int((screen_height - 400) / 27)))
        self.tree = ttk.Treeview(
            self._model_tree_host, columns=self.COLUMNS,
            displaycolumns=tuple(reversed(self.COLUMNS)), show="headings",
            style=style, height=visible_rows, selectmode="extended",
        )
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        for column in self.COLUMNS:
            self.tree.heading(column, text=self.HEADINGS[column], anchor="e")
            column_anchor = "e"
            self.tree.column(
                column, width=self.WIDTHS[column], minwidth=70,
                anchor=column_anchor, stretch=True,
            )
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._on_select, add="+")

    def _update_operations_metrics(self, rows=None):
        """Update seven clickable status counters from the complete cheque register."""
        if not hasattr(self, "operation_metric_labels"):
            return
        try:
            if hasattr(self.service, "get_status_counts"):
                counts = self.service.get_status_counts()
            else:
                all_rows = self.service.list_cheques(direction="", status="", search="")
                counts = {
                    "received": sum(1 for row in all_rows
                                     if row.get("direction") == "received" and row.get("status") != "transferred"),
                    "issued": sum(1 for row in all_rows if row.get("direction") == "issued"),
                    "transferred": sum(1 for row in all_rows if row.get("status") == "transferred"),
                    "clearing": sum(1 for row in all_rows if row.get("status") == "in_clearing"),
                    "settled": sum(1 for row in all_rows if row.get("status") in ("collected", "collected_cash")),
                    "paid": sum(1 for row in all_rows if row.get("status") == "paid"),
                    "returned": sum(1 for row in all_rows if row.get("status") == "returned"),
                    "returned_delivered": sum(1 for row in all_rows if row.get("status") == "returned_delivered"),
                }
        except Exception:
            all_rows = list(rows if rows is not None else getattr(self, "rows_by_id", {}).values())
            counts = {
                "received": sum(1 for row in all_rows if row.get("direction") == "received" and row.get("status") != "transferred"),
                "issued": sum(1 for row in all_rows if row.get("direction") == "issued"),
                "transferred": sum(1 for row in all_rows if row.get("status") == "transferred"),
                "clearing": sum(1 for row in all_rows if row.get("status") == "in_clearing"),
                "settled": sum(1 for row in all_rows if row.get("status") in ("collected", "collected_cash")),
                "paid": sum(1 for row in all_rows if row.get("status") == "paid"),
                "returned": sum(1 for row in all_rows if row.get("status") == "returned"),
                "returned_delivered": sum(1 for row in all_rows if row.get("status") == "returned_delivered"),
            }
        for key, value in counts.items():
            label = self.operation_metric_labels.get(key)
            if label is not None:
                label.configure(text=to_persian_digits(value))

    def open_metric_category(self, category, title):
        """Open one dashboard bucket through SQL filters and the paged picker."""
        base_filters = {
            "received": {"direction": "received", "exclude_statuses": ("transferred",)},
            "issued": {"direction": "issued"},
            "transferred": {"status": "transferred"},
            "clearing": {"status": "in_clearing"},
            "settled": {"statuses": ("collected", "collected_cash")},
            "paid": {"status": "paid"},
            "returned": {"status": "returned"},
            "returned_delivered": {"status": "returned_delivered"},
        }.get(category)
        if base_filters is None:
            return None
        picker = ChequeSearchPicker(
            self.frame, [], self._on_picker_select,
            self.font_family, self.theme_name,
            selected_id=self.selected_id, selected_ids=self.selected_ids,
            detail_loader=self._load_cheque_detail_bundle,
            category_title=title, operation_callback=self._run_category_row_operation,
            service=self.service, base_filters=base_filters,
            initial_direction=base_filters.get("direction", ""),
            initial_status=base_filters.get("status", ""),
        )
        self._active_picker = picker
        return picker

    def _run_category_row_operation(self, row, action_key):
        """Select one row and invoke the same audited action used by the main page."""
        self._on_picker_select([dict(row)])
        methods = {
            "pass": self.pass_issued_selected,
            "confirm": self.confirm_bank_selected,
            "cash": self.cash_collect_selected,
            "deposit": self.deposit_selected,
            "return": self.return_selected,
            "return_delivery": self.deliver_returned_selected,
            "edit": self.edit_selected,
        }
        method = methods.get(action_key)
        if method:
            holder = {}

            def run_action():
                job = holder.get("job")
                if job is not None:
                    self._pending_action_jobs.discard(job)
                try:
                    if self.frame.winfo_exists():
                        method()
                except tk.TclError:
                    return

            try:
                job = self.frame.after(120, run_action)
                holder["job"] = job
                self._pending_action_jobs.add(job)
            except tk.TclError:
                pass

    def _open_reviewed_cheque_details(self, event=None):
        """Open the full cheque profile when a row in the lower review table is double-clicked."""
        try:
            item_id = self.selection_tree.identify_row(event.y) if event is not None else ""
        except (tk.TclError, AttributeError):
            item_id = ""
        if not item_id:
            current = self.selection_tree.selection()
            item_id = current[0] if current else ""
        if not item_id:
            return "break"
        row = self.rows_by_id.get(str(item_id))
        if row is None:
            row = self.service.get(str(item_id))
        if not row:
            messagebox.showwarning("جزئیات چک", "اطلاعات این چک در دفتر پیدا نشد.", parent=self.frame)
            return "break"
        try:
            bundle = self._load_cheque_detail_bundle(str(item_id))
            dialog = ChequeDetailsDialog(
                self.window, row, bundle, self.font_family, self.theme_name,
            )
            self._active_details_dialog = dialog
            return "break"
        except Exception as exc:
            messagebox.showerror("جزئیات چک", "نمایش اطلاعات چک انجام نشد.\n{}".format(exc), parent=self.frame)
            return "break"

    def _sync_operations_selection_view(self):
        if not hasattr(self, "selection_tree"):
            return
        for item in self.selection_tree.get_children(""):
            self.selection_tree.delete(item)
        selected_rows = [
            self.rows_by_id[item] for item in getattr(self, "selected_ids", ())
            if item in self.rows_by_id
        ]
        if not selected_rows:
            self.selection_tree_host.pack_forget()
            if not self.selection_empty_label.winfo_manager():
                self.selection_empty_label.pack(fill="both", expand=True)
            return
        self.selection_empty_label.pack_forget()
        if not self.selection_tree_host.winfo_manager():
            self.selection_tree_host.pack(fill="both", expand=True, padx=8, pady=8)
        for index, row in enumerate(selected_rows):
            values = (
                _cheque_cell_text("party", row.get("party_name_snapshot", "—")),
                _cheque_cell_text("number", row.get("cheque_number", "—")),
                _cheque_cell_text("amount", _money(row.get("amount_minor"), row.get("currency_code", "IRT"))),
                _cheque_cell_text("status", STATUS_TITLES.get(row.get("status"), row.get("status", "—"))),
            )
            self.selection_tree.insert(
                "", "end", iid=str(row.get("id")), values=values,
                tags=(cheque_row_tag(row, index),),
            )
        configure_cheque_status_tags(self.selection_tree, self.colors)

    def _build(self):
        if self.operations_mode:
            self._build_operations_workspace()
            return
        self.header = build_kodkhoda_header(
            self.frame, self.screen_title, self.font_family,
            self.theme_name, height=UI_METRICS["form_header_height"],
        )
        warning_color = self.colors.get("warning", "#B7791F")
        info = tk.Frame(
            self.frame, bg=self.colors.get("warning_soft", "#FFF6E5"),
            highlightbackground=warning_color, highlightthickness=1,
        )
        info.pack(fill="x", padx=10, pady=(2, 7))
        info_text = (
            "ثبت مستقل چک به‌تنهایی به معنی وصول وجه نیست؛ اثر مالی آن فقط در کنار سند دریافت یا پرداخت "
            "و بر اساس وضعیت واقعی چک ثبت می‌شود."
        )
        tk.Label(
            info, text=rtl_isolated_text_run(info_text),
            bg=info.cget("bg"), fg=self.colors["text"],
            font=(self.font_family, 8, "bold"), anchor="e", justify="right",
            wraplength=1000, padx=8, pady=4,
        ).pack(fill="x", padx=8, pady=3, anchor="e")

        legend = tk.Frame(self.frame, bg=self.colors["background"])
        legend.pack(fill="x", padx=10, pady=(0, 3), anchor="e")
        legend_items = (
            ("چک صادرشده", "#CFE0FF", "#173E78"),
            ("وصول‌شده به حساب بانکی", "#A9E6E0", "#075E57"),
            ("وصول نقدی", "#D7EFD7", "#1E6534"),
            ("چک پاس‌شده", "#DCCBFA", "#4C2782"),
            ("در جریان وصول", "#FFE2A6", "#704500"),
            ("منتقل‌شده به شخص دیگر", "#E8DDF7", "#503878"),
            ("برگشتی", "#F5CDD2", "#851D2C"),
        )
        for caption, tint, foreground in legend_items:
            chip = tk.Frame(
                legend, bg=tint, relief="solid", bd=1,
                highlightthickness=1, highlightbackground=foreground,
            )
            chip.pack(side="right", padx=2, pady=1)
            # The caption uses the shared Persian RTL field-label renderer so
            # neutral punctuation and mixed-direction text stay predictable.
            self._label(chip, caption, bg=tint, fg=foreground).pack(side="right", padx=(7, 2), pady=3, anchor="e")

        filter_box = build_kodkhoda_section(
            self.frame, "جست‌وجو و فیلتر چک‌ها", self.font_family,
            self.theme_name, padx=6, pady=2,
        )
        filters = filter_box.content
        filter_fields = tk.Frame(filters, bg=self.colors["surface"])
        filter_fields.grid(row=0, column=0, columnspan=6, sticky="ew", padx=3, pady=3)
        filter_fields.grid_columnconfigure(2, weight=1)

        # Explicit pack(side="right") ordering avoids Tk grid's LTR column
        # assumptions. «وضعیت» is the first field at the far right, and its
        # caption is physically to the right of its combobox.
        self.status_filter = self._combo(filter_fields, ("همه",) + tuple(STATUS_TITLES.values()), 16)
        self.status_filter.set(STATUS_TITLES.get(self.initial_status, "همه"))
        self.status_caption = self._label(filter_fields, "وضعیت")
        self.status_caption.pack(side="right", padx=(5, 2), pady=3)
        self.status_filter.pack(side="right", padx=(2, 12), pady=4, ipady=2)

        self.direction_var = tk.StringVar(value="همه")
        self.direction_filter = self._combo(filter_fields, ("همه", "چک دریافتی", "چک پرداختی"), 15)
        self.direction_filter.set({"": "همه", "received": "چک دریافتی", "issued": "چک پرداختی"}[self.initial_direction])
        self.direction_caption = self._label(filter_fields, "نوع چک")
        self.direction_caption.pack(side="right", padx=(12, 2), pady=3)
        self.direction_filter.pack(side="right", padx=(2, 12), pady=4, ipady=2)

        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(filter_fields, textvariable=self.search_var,
                                      justify="right", font=(self.font_family, 9))
        bind_persian_input(self.search_entry, convert_digits=True, live=False)
        self.search_caption = self._label(filter_fields, "شماره، بانک یا طرف حساب")
        self.search_caption.pack(side="right", padx=(12, 2), pady=3)
        self.search_entry.pack(side="right", fill="x", expand=True, padx=(2, 5), pady=4, ipady=3)
        self._sync_status_filter_values()
        self.direction_filter.bind("<<ComboboxSelected>>", self._on_direction_filter_changed)
        self.status_filter.bind("<<ComboboxSelected>>", lambda _e: self.refresh())
        self.search_entry.bind("<Return>", lambda _e: self.refresh())

        # Keep the previous, more legible stacked action layout.  The follow-up
        # selector and primary utility actions share one compact RTL row so the
        # cheque register receives more vertical room on the user's Windows 7
        # display instead of being squeezed below a tall toolbar.
        filter_action_row = tk.Frame(filters, bg=self.colors["surface"])
        filter_action_row.grid(row=1, column=0, columnspan=6, sticky="ew", padx=3, pady=(1, 2))
        follow_up_box = tk.Frame(filter_action_row, bg=self.colors["surface"])
        follow_up_box.pack(side="left", anchor="w", padx=(5, 0), pady=1)
        self.follow_up_filter = self._combo(follow_up_box, FOLLOW_UP_FILTER_OPTIONS, 25)
        self.follow_up_filter.set("همه")
        self.follow_up_caption = self._label(follow_up_box, "گزارش پیگیری")
        self.follow_up_caption.pack(side="right", padx=(0, 3), pady=2, anchor="e")
        self.follow_up_filter.pack(side="right", padx=(5, 2), pady=2)
        self.follow_up_filter.bind("<<ComboboxSelected>>", lambda _e: self.refresh())

        primary_actions = tk.Frame(filter_action_row, bg=self.colors["surface"])
        primary_actions.pack(side="right", anchor="e", padx=(0, 2), pady=1)
        self.refresh_button = build_kodkhoda_button(
            primary_actions, "به‌روزرسانی فهرست", self.refresh, self.font_family, self.theme_name,
        )
        self.print_button = build_kodkhoda_button(
            primary_actions, "چاپ / ذخیره PDF", self.print_report, self.font_family, self.theme_name,
        )
        self.export_excel_button = build_kodkhoda_button(
            primary_actions, "Excel", self.export_excel, self.font_family, self.theme_name,
        )
        self.clear_selection_button = build_kodkhoda_button(
            primary_actions, "لغو انتخاب", self.clear_cheque_selection,
            self.font_family, self.theme_name,
        )
        self.clear_selection_button.configure(state="disabled")
        if self.can_create:
            self.add_button = build_kodkhoda_button(
                primary_actions, "ثبت چک جدید", self.open_create_dialog, self.font_family,
                self.theme_name, primary=True,
            )
        self.open_picker_button = build_kodkhoda_button(
            primary_actions, "جست‌وجو و انتخاب چک", self.open_cheque_picker,
            self.font_family, self.theme_name, primary=True,
        )
        # Pack the search action first on the right edge, as requested.
        self.open_picker_button.pack(side="right", padx=3)
        if self.can_create:
            self.add_button.pack(side="right", padx=3)
        self.clear_selection_button.pack(side="right", padx=3)
        self.export_excel_button.pack(side="right", padx=3)
        self.print_button.pack(side="right", padx=3)
        self.refresh_button.pack(side="right", padx=3)

        if self.operations_mode:
            # A dedicated selected-cheque card separates context from actions.
            # Operators can always see which cheque the buttons will affect.
            self.selected_cheque_card = tk.Frame(
                filters, bg="#EAF2F8", highlightbackground="#6F9FB9", highlightthickness=1,
            )
            self.selected_cheque_card.grid(row=2, column=0, columnspan=6,
                                            sticky="ew", padx=3, pady=(4, 5))
            selected_title = tk.Label(
                self.selected_cheque_card, text="سبد چک‌های انتخاب‌شده",
                bg="#D5E7F1", fg="#183B53", font=(self.font_family, 9, "bold"),
                anchor="e", justify="right", padx=10, pady=4,
            )
            selected_title.pack(fill="x", anchor="e")
            self.selected_summary = self._label(
                self.selected_cheque_card, "برای عملیات تک‌چکی یک چک و برای پاس گروهی، چند چک را از پنجرهٔ جست‌وجو علامت بزنید.",
                bg="#EAF2F8", fg="#536B7B", bold=True,
            )
            self.selected_summary.pack(fill="x", padx=9, pady=7, anchor="e")

            operation_heading = tk.Frame(filters, bg=self.colors["surface"])
            operation_heading.grid(row=3, column=0, columnspan=6, sticky="ew", padx=3, pady=(3, 1))
            self._label(operation_heading, "عملیات چک انتخاب‌شده", bg=self.colors["surface"],
                        fg=self.colors["text"], bold=True).pack(side="right", padx=5, pady=2)

            operation_actions = tk.Frame(filters, bg=self.colors["surface"])
            operation_actions.grid(row=4, column=0, columnspan=6, sticky="ew", padx=3, pady=(1, 6))
            for column in range(3):
                operation_actions.grid_columnconfigure(column, weight=1, uniform="cheque_operation_group")

            def operation_group(column, title):
                panel = tk.Frame(
                    operation_actions, bg="#F7FAFC",
                    highlightbackground="#A9BECC", highlightthickness=1,
                )
                panel.grid(row=0, column=column, sticky="nsew", padx=4, pady=3)
                title_bar = tk.Frame(panel, bg="#DCEAF2")
                title_bar.pack(fill="x", padx=1, pady=1)
                tk.Label(
                    title_bar, text=title, bg="#DCEAF2", fg="#173B52",
                    font=(self.font_family, 9, "bold"), anchor="e", justify="right",
                    padx=9, pady=5,
                ).pack(fill="x", anchor="e")
                return panel

            collection_group = operation_group(2, "وصول و تسویه")
            transfer_group = operation_group(1, "واگذاری و برگشت")
            tracking_group = operation_group(0, "اطلاعات و پیگیری")
            self.collection_group = collection_group
            self.transfer_group = transfer_group
            self.tracking_group = tracking_group

            def operation_button(parent, title, command, primary=False):
                button = build_kodkhoda_button(
                    parent, title, command, self.font_family, self.theme_name, primary=primary,
                )
                button.configure(anchor="e", justify="right", height=2,
                                 font=(self.font_family, 9, "bold"))
                return button

            self.confirm_bank_button = operation_button(
                collection_group, "تأیید وصول بانکی", self.confirm_bank_selected,
                primary=True,
            )
            self.confirm_bank_button.pack(fill="x", padx=6, pady=2)
            self.cash_collect_button = operation_button(
                collection_group, "وصول نقدی چک", self.cash_collect_selected,
                
            )
            self.cash_collect_button.pack(fill="x", padx=6, pady=2)
            self.pass_issued_button = operation_button(
                collection_group, "ثبت پاس شدن چک‌های انتخاب‌شده", self.pass_issued_selected,
                primary=True,
            )
            self.pass_issued_button.pack(fill="x", padx=6, pady=(2, 5))
            self.pass_issued_button.configure(state="disabled")

            self.deposit_button = operation_button(
                transfer_group, "گذاشتن چک به حساب بانکی", self.deposit_selected,
                
            )
            self.deposit_button.pack(fill="x", padx=6, pady=2)
            self.return_button = operation_button(
                transfer_group, "ثبت برگشت چک", self.return_selected,
                
            )
            self.return_button.pack(fill="x", padx=6, pady=(2, 5))

            self.edit_button = build_kodkhoda_button(
                tracking_group, "اصلاح اطلاعات چک", self.edit_selected,
                self.font_family, self.theme_name, primary=True,
            )
            # Change only the color palette. Keep the button's existing size,
            # relief, padding, placement and operation-menu structure intact.
            primary_palette = getattr(self, "add_button", None)
            if primary_palette is not None:
                for option in ("bg", "fg", "activebackground", "activeforeground"):
                    self.edit_button.configure(**{option: primary_palette.cget(option)})
            self.edit_button.configure(disabledforeground="#EAFDFC")
            self.edit_button.pack(fill="x", padx=6, pady=2)
            self.returned_button = operation_button(
                tracking_group, "مشاهده چک‌های برگشتی", self.show_returned,
                
            )
            self.returned_button.pack(fill="x", padx=6, pady=(2, 5))

        if self.operations_mode and not self.can_create:
            for button_name in ("return_button", "cash_collect_button", "pass_issued_button", "deposit_button", "confirm_bank_button", "edit_button"):
                button = getattr(self, button_name, None)
                if button is not None:
                    button.configure(state="disabled")

        footer = tk.Frame(self.frame, bg=self.colors["background"])
        self.footer = footer
        footer.pack(side="bottom", fill="x", padx=10, pady=(4, 7))
        if not self.operations_mode:
            self.selected_summary = self._label(
                footer, "برای مشاهدهٔ جزئیات، یک چک را انتخاب کنید.",
                bg=self.colors["background"], fg=self.colors["muted"], bold=False,
            )
            self.selected_summary.pack(side="right", fill="x", expand=True)
        self.result_count_var = tk.StringVar(master=footer, value="تعداد نتایج ۰")
        self.result_count_label = self._label(footer, "")
        self.result_count_label.bind_textvariable(self.result_count_var)
        self.result_count_label.pack(side="right", padx=(4, 10), anchor="e")
        if not self.read_only and not self.operations_mode:
            self.note_var = tk.StringVar()
            self.note_entry = ttk.Entry(footer, textvariable=self.note_var, justify="right", width=28,
                                        font=(self.font_family, 8))
            bind_persian_input(self.note_entry, convert_digits=True, live=False)
            self.note_entry.pack(side="right", padx=5)
            self.status_var = tk.StringVar(value="وضعیت بعدی")
            self.status_combo = self._combo(footer, ("وضعیت بعدی",), 16)
            self.status_combo.pack(side="right", padx=4)
            self.change_status_button = build_kodkhoda_button(
                footer, "ثبت تغییر وضعیت", self.change_status, self.font_family,
                self.theme_name, primary=True,
            )
            self.change_status_button.pack(side="right", padx=3)
            if not self.can_create:
                self.note_entry.configure(state="disabled")
                self.status_combo.configure(state="disabled")
                self.change_status_button.configure(state="disabled")
        self.history_button = build_kodkhoda_button(
            footer, "سابقه تغییرات", self._show_history, self.font_family, self.theme_name,
        )
        self.history_button.pack(side="right", padx=3)


        # The operations workspace uses a modal card picker, but the read-only
        # report needs an actual visible table. Keep the hidden Treeview only for
        # the legacy non-report selector path.
        if self.read_only and not self.operations_mode:
            self._model_tree_host = tk.Frame(self.frame, bg=self.colors["surface"])
            self._model_tree_host.pack(fill="both", expand=True, padx=10, pady=(0, 6))
        else:
            self._model_tree_host = tk.Frame(self.frame, width=900, height=360)
            self._model_tree_host.place(x=-12000, y=-12000, width=900, height=360)
        style, self.colors = configure_kodkhoda_treeview(
            self.window, self.font_family, self.theme_name, style_prefix="ChequeRegister",
        )
        screen_height = max(600, int(self.window.winfo_screenheight() or 768))
        visible_rows = max(13, min(22, int((screen_height - 400) / 27)))
        self.tree = ttk.Treeview(
            self._model_tree_host, columns=self.table_columns,
            displaycolumns=tuple(reversed(self.table_columns)),
            show="headings", style=style,
            height=visible_rows, selectmode="extended",
        )
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        for column in self.table_columns:
            self.tree.heading(column, text=self.table_headings[column], anchor="e")
            # Tk Treeview displays columns left-to-right even in Persian apps.
            # displaycolumns is reversed so the first logical field starts at right.
            column_anchor = "e"
            min_width = 150 if column == "status" else (105 if column == "registered_by" else (155 if column == "registered_at" else 70))
            self.tree.column(column, width=self.table_widths[column], minwidth=min_width,
                             anchor=column_anchor, stretch=True)
        if self.read_only and not self.operations_mode:
            self.table_scrollbar = ttk.Scrollbar(self._model_tree_host, orient="vertical", command=self.tree.yview)
            self.table_scrollbar.pack(side="right", fill="y")
            self.table_xscrollbar = ttk.Scrollbar(self._model_tree_host, orient="horizontal", command=self.tree.xview)
            self.table_xscrollbar.pack(side="bottom", fill="x")
            self.tree.configure(yscrollcommand=self.table_scrollbar.set, xscrollcommand=self.table_xscrollbar.set)
            self.tree.pack(side="left", fill="both", expand=True)
        else:
            # This off-canvas Treeview remains a selection/model adapter for the
            # card picker path and is deliberately not presented as an empty list.
            self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._on_select, add="+")


    def open_cheque_picker(self):
        """Open the searchable card-based cheque selector."""
        try:
            follow_up_title = self.follow_up_filter.get() if getattr(self, "follow_up_filter", None) is not None else "همه"
            if follow_up_title == "همه":
                # The picker loads only one server-filtered page at a time.
                rows = []
                picker_service = self.service
            else:
                # Keep the legacy date-relative follow-up semantics unchanged;
                # these specialized subsets remain pre-filtered in this phase.
                rows = self.service.list_cheques(direction="", status="", search="")
                rows = _filter_follow_up_rows(
                    rows, follow_up_title,
                    preferences=getattr(self, "cheque_alert_preferences", None),
                )
                picker_service = None
        except Exception as exc:
            messagebox.showerror(
                "جست‌وجو و انتخاب چک",
                "خواندن فهرست چک‌ها انجام نشد.\n{}".format(exc),
                parent=self.frame,
            )
            return None
        picker = ChequeSearchPicker(
            self.frame, rows, self._on_picker_select,
            self.font_family, self.theme_name, selected_id=self.selected_id,
            selected_ids=self.selected_ids,
            initial_direction=self._filter_direction(),
            initial_status=self._filter_status(),
            initial_search=self.search_var.get().strip(),
            detail_loader=self._load_cheque_detail_bundle,
            service=picker_service,
        )
        self._active_picker = picker
        return picker

    def _load_cheque_detail_bundle(self, cheque_id):
        """Load the complete cheque profile plus its audited lifecycle histories."""
        record = self.service.get(cheque_id)
        if not record:
            raise ValueError("چک موردنظر دیگر در دفتر چک پیدا نشد.")
        return {
            "record": record,
            "status_history": self.service.get_history(cheque_id),
            "holder_history": self.service.get_holder_history(cheque_id),
            "return_history": self.service.get_return_history(cheque_id),
            "return_delivery_history": self.service.get_return_delivery_history(cheque_id),
            "edit_history": self.service.get_edit_history(cheque_id),
            "financial_history": self.service.get_financial_history(cheque_id),
            "settlement_history": self.service.get_settlement_history(cheque_id),
            "issued_pass_history": self.service.get_issued_pass_history(cheque_id),
            "deposits": [item for item in self.service.list_deposits(status="")
                         if str(item.get("cheque_id") or "") == str(cheque_id)],
        }

    def _on_picker_select(self, selected_rows):
        """Transfer a set of checked picker rows into the action selection model."""
        if isinstance(selected_rows, dict):
            selected_rows = [selected_rows]
        rows = [dict(row) for row in (selected_rows or ()) if row and row.get("id")]
        if not rows:
            return
        selected_ids = []
        for row in rows:
            cheque_id = str(row.get("id") or "")
            selected_ids.append(cheque_id)
            if cheque_id not in self.rows_by_id:
                self.rows_by_id[cheque_id] = row
                try:
                    due_text = format_jalali(date.fromisoformat(row["due_date"]))
                except (KeyError, TypeError, ValueError):
                    due_text = "—"
                values = (
                    row.get("party_name_snapshot", "—"), row.get("bank_name", "—"),
                    row.get("cheque_number", "—"), row.get("sayadi_id") or "—",
                    _money(row.get("amount_minor"), row.get("currency_code", "IRT")),
                    due_text, STATUS_TITLES.get(row.get("status"), row.get("status", "—")),
                    DIRECTION_TITLES.get(row.get("direction"), row.get("direction", "—")),
                )
                row_columns = tuple(self.COLUMNS)
                if self.table_columns != tuple(self.COLUMNS):
                    actor_name, registered_at = self._audit_display_for_row(row)
                    values += (_persian_display_text(actor_name), _persian_display_text(registered_at))
                    row_columns = self.table_columns
                raw_insert = getattr(self.tree, "_kodkhoda_original_insert", self.tree.insert)
                raw_insert(
                    "", "end", iid=cheque_id,
                    values=tuple(_cheque_cell_text(column, value)
                                 for column, value in zip(row_columns, values)),
                    tags=(cheque_row_tag(row),),
                )
        self.selected_ids = list(dict.fromkeys(selected_ids))
        self.selected_id = self.selected_ids[0] if self.selected_ids else ""
        try:
            self.tree.selection_set(*self.selected_ids)
            self.tree.focus(self.selected_id)
        except tk.TclError:
            return
        self._on_select()

    def clear_cheque_selection(self):
        """Clear the current cheque selection without changing the register."""
        try:
            self.tree.selection_remove(*self.tree.selection())
        except tk.TclError:
            pass
        self.selected_id = ""
        self.selected_ids = []
        self.selected_summary.configure(
            text="هنوز چکی انتخاب نشده است؛ از جست‌وجو انتخاب کنید."
        )
        self.selected_summary.label_widget.configure(
            bg=self.colors["background"], fg=self.colors["muted"]
        )
        if hasattr(self, "clear_selection_button"):
            self.clear_selection_button.configure(state="disabled")
        for button_name in ("pass_issued_button", "confirm_bank_button", "cash_collect_button",
                            "deposit_button", "return_button", "edit_button", "return_delivery_button"):
            button = getattr(self, button_name, None)
            if button is not None:
                button.configure(state="disabled")
        if hasattr(self, "pass_issued_button"):
            self.pass_issued_button.configure(text="ثبت پاس شدن چک‌های انتخاب‌شده")
        if not self.read_only and not self.operations_mode:
            self.status_combo.configure(values=("وضعیت بعدی",))
            self.status_combo.set("وضعیت بعدی")
        self._sync_operations_selection_view()
        self._update_operations_metrics()

    def _filter_direction(self):
        return {"همه": "", "چک دریافتی": "received", "چک پرداختی": "issued"}.get(self.direction_filter.get(), "")

    def _sync_status_filter_values(self):
        direction = self._filter_direction()
        status_codes = STATUSES.get(direction, tuple(dict.fromkeys(
            status for values in STATUSES.values() for status in values
        ))) if direction else tuple(dict.fromkeys(status for values in STATUSES.values() for status in values))
        allowed_titles = ("همه",) + tuple(STATUS_TITLES[code] for code in status_codes)
        current = self.status_filter.get()
        self.status_filter.configure(values=allowed_titles)
        if current not in allowed_titles:
            self.status_filter.set("همه")

    def _apply_initial_filters(self):
        self._sync_status_filter_values()

    def _on_direction_filter_changed(self, _event=None):
        self._sync_status_filter_values()
        self.refresh()

    def _filter_status(self):
        title = self.status_filter.get()
        if title == "همه" or not title:
            return ""
        return next((code for code, label in STATUS_TITLES.items() if label == title), "")

    def _query_current_rows(self, include_initial_id=True):
        requested_cheque_id = self.initial_cheque_id if include_initial_id else ""
        if requested_cheque_id:
            try:
                rows = self.service.list_cheques(
                    direction="", status="", search="", cheque_id=requested_cheque_id,
                )
            except TypeError:
                rows = self.service.list_cheques(direction="", status="", search="")
                rows = [row for row in rows if str(row.get("id")) == requested_cheque_id]
        else:
            follow_up_control = getattr(self, "follow_up_filter", None)
            follow_up_title = follow_up_control.get() if follow_up_control is not None else "همه"
            query_filters = _follow_up_query_filters(
                follow_up_title, preferences=getattr(self, "cheque_alert_preferences", None),
            )
            query_args = {
                "direction": self._filter_direction(), "status": self._filter_status(),
                "search": self.search_var.get().strip(),
            }
            query_args.update(query_filters)
            try:
                rows = self.service.list_cheques(**query_args)
            except TypeError:
                # Preserve compatibility with older injected services used by
                # third-party integrations and test doubles.
                rows = self.service.list_cheques(
                    direction=self._filter_direction(), status=self._filter_status(),
                    search=self.search_var.get().strip(),
                )
            rows = _filter_follow_up_rows(
                rows, follow_up_title,
                preferences=getattr(self, "cheque_alert_preferences", None),
            )
        return requested_cheque_id, rows

    def refresh(self):
        requested_cheque_id = self.initial_cheque_id
        try:
            requested_cheque_id, rows = self._query_current_rows(include_initial_id=True)
        except Exception as exc:
            messagebox.showerror("دفتر چک", "خواندن فهرست چک‌ها انجام نشد.\n{}".format(exc), parent=self.frame)
            return
        self.rows_by_id = {row["id"]: row for row in rows}
        if requested_cheque_id:
            self.initial_cheque_id = ""
        for item in self.tree.get_children(""):
            self.tree.delete(item)
        for index, row in enumerate(rows):
            values = (
                row["party_name_snapshot"], row["bank_name"], row["cheque_number"],
                row.get("sayadi_id") or "—", _money(row["amount_minor"], row["currency_code"]),
                format_jalali(date.fromisoformat(row["due_date"])), STATUS_TITLES[row["status"]],
                DIRECTION_TITLES[row["direction"]],
            )
            row_columns = tuple(self.COLUMNS)
            if self.table_columns != tuple(self.COLUMNS):
                actor_name, registered_at = self._audit_display_for_row(row)
                values += (_persian_display_text(actor_name), _persian_display_text(registered_at))
                row_columns = self.table_columns
            row_tag = cheque_row_tag(row, index)
            # Use the original Tk insert method rather than the shared generic
            # table adapter: the latter adds directional marks to amount/date
            # cells, which classic Windows 7 Treeview can render as blank rows.
            raw_insert = getattr(self.tree, "_kodkhoda_original_insert", self.tree.insert)
            raw_insert("", "end", iid=row["id"],
                       values=tuple(_cheque_cell_text(column, value)
                                    for column, value in zip(row_columns, values)),
                       tags=(row_tag,))
        self.result_count_var.set("تعداد نتایج {}".format(to_persian_digits(len(rows))))
        self._update_operations_metrics()
        configure_cheque_status_tags(self.tree, self.colors)
        # Always display current filtered records from the first row.  Without
        # this reset, a shortened result set could remain scrolled past all rows.
        try:
            self.tree.yview_moveto(0.0)
        except tk.TclError:
            pass
        if requested_cheque_id and requested_cheque_id in self.rows_by_id:
            self.tree.selection_set(requested_cheque_id)
            self.tree.focus(requested_cheque_id)
            self.tree.see(requested_cheque_id)
            self._on_select()
        else:
            visible_selected = [item for item in self.selected_ids if item in self.rows_by_id]
            if not visible_selected and self.selected_id in self.rows_by_id:
                visible_selected = [self.selected_id]
            if visible_selected:
                try:
                    self.tree.selection_set(*visible_selected)
                    self.tree.focus(visible_selected[0])
                except tk.TclError:
                    pass
                self._on_select()
            else:
                self.clear_cheque_selection()

    def _audit_display_for_row(self, row, resolver=None):
        """Return creator and Jalali registration timestamp without seconds."""
        actor_name, _timestamp = record_audit_display(
            row, resolver if resolver is not None else getattr(self.window, "_rasme_user_display_name_resolver", None)
        )
        raw_timestamp = str(row.get("created_at") or row.get("occurred_at") or row.get("registered_at") or "").strip()
        shown_timestamp = " ".join(_jalali_datetime_display(raw_timestamp).split()) if raw_timestamp else "در سوابق قدیمی ثبت نشده"
        return actor_name, shown_timestamp

    def print_report(self):
        """Print the cheque report through the shared, theme-aware report layout."""
        try:
            _requested_id, rows = self._query_current_rows(include_initial_id=False)
        except Exception as exc:
            messagebox.showerror("چاپ گزارش", "دریافت اطلاعات گزارش انجام نشد.\n{}".format(exc), parent=self.frame)
            return
        from rasme_kasebi_persian.ui.operational_reports import build_operational_report_html
        report_columns = tuple(self.COLUMNS) + ("registered_by", "registered_at")
        report_headings = dict(self.HEADINGS)
        report_headings.update({"registered_by": "ثبت‌کننده", "registered_at": "تاریخ و ساعت ثبت"})
        headers = tuple((key, report_headings[key]) for key in report_columns)
        resolver = getattr(self.window, "_rasme_user_display_name_resolver", None)
        report_rows = []
        for row in rows:
            actor_name, registered_at = self._audit_display_for_row(row, resolver)
            report_rows.append({
                "party": _persian_display_text(row.get("party_name_snapshot", "—")),
                "bank": _persian_display_text(row.get("bank_name", "—")),
                "number": to_persian_digits(str(row.get("cheque_number") or "—")),
                "sayadi": to_persian_digits(str(row.get("sayadi_id") or "—")),
                "amount": _money(row.get("amount_minor"), row.get("currency_code", "IRT")),
                "due": format_jalali(date.fromisoformat(row["due_date"])),
                "status": STATUS_TITLES.get(row.get("status"), row.get("status", "—")),
                "direction": DIRECTION_TITLES.get(row.get("direction"), row.get("direction", "—")),
                "registered_by": _persian_display_text(actor_name),
                "registered_at": _persian_display_text(registered_at),
            })
        direction_title = {"": "همه", "received": "چک دریافتی", "issued": "چک پرداختی"}.get(
            self._filter_direction(), "همه")
        status_title = STATUS_TITLES.get(self._filter_status(), "همه")
        query = self.search_var.get().strip() or "بدون محدودیت"
        follow_up = self.follow_up_filter.get() if getattr(self, "follow_up_filter", None) is not None else "همه"
        filter_summary = " | ".join((
            "نوع چک: {}".format(direction_title), "وضعیت: {}".format(status_title),
            "گزارش پیگیری: {}".format(follow_up), "عبارت جست‌وجو: {}".format(query),
            "تعداد اسناد: {}".format(to_persian_digits(len(rows))),
        ))
        document = build_operational_report_html(
            "گزارش اسناد دریافتی و پرداختی", headers, report_rows, self.theme_name,
            filter_summary=filter_summary,
        )
        path = Path(tempfile.gettempdir()) / "RasmeKasebi" / "reports" / (
            "cheque_report_{}.html".format(__import__("uuid").uuid4().hex[:10]))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(document, encoding="utf-8")
            opened = open_local_html_file(path)
            if opened is False:
                raise OSError("پنجرهٔ چاپ باز نشد.")
        except (OSError, ValueError, RuntimeError) as exc:
            messagebox.showerror("چاپ گزارش", "ساخت یا بازکردن گزارش ناموفق بود.\n{}".format(exc), parent=self.frame)
            return False
        return str(path)

    def export_excel(self):
        """Export the currently filtered cheque register without changing cheque state."""
        try:
            _requested_id, rows = self._query_current_rows(include_initial_id=False)
        except Exception as exc:
            messagebox.showerror("دفتر چک", "دریافت اطلاعات برای خروجی اکسل ناموفق بود.\n{}".format(exc), parent=self.frame)
            return
        ordered_columns = tuple(reversed(self.COLUMNS)) + ("registered_by", "registered_at")
        export_headings = dict(self.HEADINGS)
        export_headings.update({"registered_by": "ثبت‌کننده", "registered_at": "تاریخ و ساعت ثبت"})
        headers = tuple(export_headings[key] for key in ordered_columns)
        resolver = getattr(self.window, "_rasme_user_display_name_resolver", None)
        export_rows = []
        for row in rows:
            actor_name, registered_at = self._audit_display_for_row(row, resolver)
            values = {
                "party": _persian_display_text(row.get("party_name_snapshot", "—")),
                "bank": _persian_display_text(row.get("bank_name", "—")),
                "number": to_persian_digits(str(row.get("cheque_number") or "—")),
                "sayadi": to_persian_digits(str(row.get("sayadi_id") or "—")),
                "amount": _money(row.get("amount_minor"), row.get("currency_code", "IRT")),
                "due": format_jalali(date.fromisoformat(row["due_date"])),
                "status": STATUS_TITLES.get(row.get("status"), row.get("status", "—")),
                "direction": DIRECTION_TITLES.get(row.get("direction"), row.get("direction", "—")),
                "registered_by": _persian_display_text(actor_name),
                "registered_at": _persian_display_text(registered_at),
            }
            export_rows.append(tuple(values[key] for key in ordered_columns))
        path = filedialog.asksaveasfilename(
            parent=self.frame, title="ذخیره گزارش چک‌ها", defaultextension=".xlsx",
            filetypes=(("فایل اکسل", "*.xlsx"),), initialfile="گزارش_چک‌ها.xlsx",
        )
        if not path:
            return
        filter_text = "نوع چک {} | وضعیت {} | گزارش پیگیری {} | تعداد {}".format(
            {"": "همه", "received": "دریافتی", "issued": "پرداختی"}.get(self._filter_direction(), "همه"),
            STATUS_TITLES.get(self._filter_status(), "همه"),
            self.follow_up_filter.get() if getattr(self, "follow_up_filter", None) is not None else "همه",
            to_persian_digits(len(rows)),
        )
        try:
            write_xlsx(path, "گزارش چک‌ها", headers, export_rows, self.colors,
                       footer_text="رسم کاسبی | {}".format(filter_text))
            with zipfile.ZipFile(path, "r") as workbook:
                bad = workbook.testzip()
                if bad:
                    raise ValueError("ساختار فایل اکسل ناقص است: {}".format(bad))
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            messagebox.showerror("خروجی اکسل چک‌ها", "ذخیره فایل ناموفق بود.\n{}".format(exc), parent=self.frame)
            return
        messagebox.showinfo("خروجی اکسل چک‌ها", "گزارش چک‌ها ذخیره شد.", parent=self.frame)

    def _on_select(self, _event=None):
        selection = tuple(self.tree.selection())
        if not selection:
            self.selected_ids = []
            self.selected_id = ""
            for button_name in ("pass_issued_button", "confirm_bank_button", "cash_collect_button",
                                "deposit_button", "return_button", "edit_button", "return_delivery_button"):
                button = getattr(self, button_name, None)
                if button is not None:
                    button.configure(state="disabled")
            if not self.read_only and not self.operations_mode:
                self.status_combo.configure(values=("وضعیت بعدی",))
                self.status_combo.set("وضعیت بعدی")
            return
        self.selected_ids = list(selection)
        self.selected_id = self.selected_ids[0]
        selected_rows = [self.rows_by_id[item] for item in self.selected_ids if item in self.rows_by_id]
        if not selected_rows:
            return
        if len(selected_rows) == 1:
            row = selected_rows[0]
            summary_text = rtl_isolated_text_run("{} | شماره {} | {}".format(
                DIRECTION_TITLES[row["direction"]],
                to_persian_digits(str(row["cheque_number"])),
                STATUS_TITLES[row["status"]],
            ))
            background, foreground = ChequeSearchPicker._status_palette(row)
        else:
            totals = {}
            for item in selected_rows:
                currency = item.get("currency_code", "IRT")
                totals[currency] = totals.get(currency, 0) + int(item.get("amount_minor") or 0)
            total_text = "، ".join(
                _money(value, currency) for currency, value in sorted(totals.items())
            )
            summary_text = "{} چک انتخاب شده | جمع مبالغ {}".format(
                to_persian_digits(len(selected_rows)), total_text,
            )
            background, foreground = "#DCEAF2", "#173B52"
        self.selected_summary.configure(text=summary_text)
        self.selected_summary.label_widget.configure(bg=background, fg=foreground)
        self._sync_operations_selection_view()
        self._update_operations_metrics()
        if hasattr(self, "clear_selection_button"):
            self.clear_selection_button.configure(state="normal")
        multi = len(selected_rows) > 1
        today = date.today().isoformat()
        due_rows = [str(item.get("due_date") or "9999-12-31") <= today for item in selected_rows]
        all_due = bool(selected_rows) and all(due_rows)
        single = selected_rows[0] if not multi else {}
        # Bulk pass is supported when every selected cheque is issued and due;
        # multi-selection must not bypass the same maturity guard as a single cheque.
        can_pass = (bool(selected_rows) and all_due and all(
            item.get("direction") == "issued" and item.get("status") == "issued"
            for item in selected_rows
        ))
        if hasattr(self, "pass_issued_button"):
            pass_label = (
                "ثبت پاس شدن {} چک انتخابی".format(to_persian_digits(len(selected_rows)))
                if multi else "ثبت پاس شدن چک پرداختی"
            )
            self.pass_issued_button.configure(
                text=pass_label,
                state="normal" if self.can_create and can_pass else "disabled",
            )
        action_states = {
            "confirm_bank_button": (not multi and all_due and single.get("direction") == "received"
                                    and single.get("status") == "in_clearing"),
            "cash_collect_button": (not multi and all_due and single.get("direction") == "received"
                                    and single.get("status") == "received"),
            "deposit_button": (not multi and all_due and single.get("direction") == "received"
                               and single.get("status") == "received"),
            "return_button": (not multi and all_due and single.get("status") not in
                              ("paid", "collected", "collected_cash", "cancelled", "returned")),
            # Editing descriptive cheque fields is not a status/lifecycle action.
            "edit_button": not multi,
            "return_delivery_button": (not multi and single.get("direction") == "received"
                                        and single.get("status") == "returned"),
        }
        for button_name, allowed in action_states.items():
            button = getattr(self, button_name, None)
            if button is not None:
                button.configure(state="normal" if self.can_create and allowed else "disabled")
        if not self.read_only and not self.operations_mode and not multi:
            choices = tuple(STATUS_TITLES[item] for item in self.service.allowed_transitions(self.selected_id)
                            if item not in ("collected", "collected_cash"))
            self.status_combo.configure(values=("وضعیت بعدی",) + choices)
            self.status_combo.set("وضعیت بعدی")
        elif not self.read_only and not self.operations_mode:
            self.status_combo.configure(values=("وضعیت بعدی",))
            self.status_combo.set("وضعیت بعدی")

    def change_status(self):
        if not self.can_create:
            return
        if not self.selected_id:
            messagebox.showinfo("تغییر وضعیت", "ابتدا یک چک را انتخاب کنید.", parent=self.frame)
            return
        label = self.status_combo.get()
        new_status = next((code for code, title in STATUS_TITLES.items() if title == label), "")
        if not new_status:
            messagebox.showinfo("تغییر وضعیت", "وضعیت بعدی را انتخاب کنید.", parent=self.frame)
            return
        try:
            self.service.change_status(
                self.current_user_id, self.selected_id, new_status, self.note_var.get().strip(),
            )
            self.note_var.set("")
            self.refresh()
            self.tree.selection_set(self.selected_id)
            self._on_select()
        except ChequeValidationError as exc:
            messagebox.showwarning("تغییر وضعیت", str(exc), parent=self.frame)

    def _financial_account_title(self, account_id):
        account_id = str(account_id or "")
        if not account_id or not self.financial_setup_service:
            return account_id or "—"
        for item in self.financial_setup_service.get_accounts(active_only=False):
            if str(item.get("id") or "") == account_id:
                return str(item.get("title") or account_id)
        return account_id

    def _show_history_event_details(self, tree):
        """Show every audit-history field without widening the main table."""
        selection = tree.selection()
        if not selection:
            return
        values = tree.item(selection[0], "values")
        columns = ("date", "kind", "from", "to", "actor", "document", "note")
        labels = {
            "date": "تاریخ و ساعت", "kind": "رویداد", "from": "مبدأ عملیات",
            "to": "مقصد عملیات", "actor": "کاربر ثبت‌کننده",
            "document": "شماره سند مالی", "note": "توضیحات کامل",
        }
        top = tk.Toplevel(self.window)
        top.title("جزئیات رویداد تاریخچه چک")
        screen_w, screen_h = top.winfo_screenwidth(), top.winfo_screenheight()
        dialog_w = min(760, max(420, screen_w - 40))
        dialog_h = min(500, max(320, screen_h - 60))
        top.geometry("{}x{}+{}+{}".format(
            dialog_w, dialog_h, max(0, (screen_w - dialog_w) // 2),
            max(0, (screen_h - dialog_h) // 2),
        ))
        top.minsize(min(420, dialog_w), min(300, dialog_h))
        top.transient(self.window)
        top.configure(bg=self.colors["background"])
        build_kodkhoda_header(
            top, "جزئیات کامل رویداد چک", self.font_family, self.theme_name, height=48,
        )
        body = tk.Frame(top, bg=self.colors["background"])
        body.pack(fill="both", expand=True, padx=12, pady=(10, 4))
        text_host = tk.Frame(body, bg=self.colors["surface"])
        text_host.pack(fill="both", expand=True)
        detail_text = tk.Text(
            text_host, wrap="word", height=16, width=82,
            font=(self.font_family, 10), bg=self.colors["surface"],
            fg=self.colors["text"], relief="flat", padx=12, pady=10,
            state="normal",
        )
        detail_scroll = ttk.Scrollbar(
            text_host, orient="vertical", command=detail_text.yview,
        )
        detail_text.configure(yscrollcommand=detail_scroll.set)
        detail_text.tag_configure("rtl", justify="right")
        detail_text.pack(side="left", fill="both", expand=True)
        detail_scroll.pack(side="right", fill="y")
        for column, value in zip(columns, values):
            detail_text.insert(
                "end", "{}\n{}\n\n".format(labels[column], str(value or "—")),
                "rtl",
            )
        detail_text.configure(state="disabled")
        footer = tk.Frame(top, bg=self.colors["background"])
        footer.pack(side="bottom", fill="x", padx=12, pady=(4, 10))
        build_kodkhoda_button(
            footer, "بستن", top.destroy, self.font_family, self.theme_name,
        ).pack(side="right")

    def _show_history(self, _event=None):
        if not self.selected_id:
            selection = self.tree.selection()
            if selection:
                self.selected_id = selection[0]
        if not self.selected_id:
            return
        status_history = self.service.get_history(self.selected_id)
        try:
            holder_history = self.service.get_holder_history(self.selected_id)
        except (AttributeError, ChequeValidationError):
            holder_history = []
        events = []
        for event in status_history:
            events.append({
                "event_at": event.get("event_at", ""),
                "kind": "تغییر وضعیت",
                "from": STATUS_TITLES.get(event.get("from_status"), event.get("from_status") or "—"),
                "to": STATUS_TITLES.get(event.get("to_status"), event.get("to_status") or "—"),
                "actor": event.get("actor_user_id", "—"),
                "document": "",
                "note": event.get("note", ""),
                "sort_id": event.get("id", ""),
            })
        for event in holder_history:
            source = event.get("from_holder_name_snapshot") or "—"
            destination = event.get("to_holder_name_snapshot") or "—"
            action = "انتقال چک به شخص دیگر" if event.get("to_holder_party_id") else "دریافت مجدد چک توسط فروشگاه"
            events.append({
                "event_at": event.get("event_at", ""),
                "kind": action,
                "from": source,
                "to": destination,
                "actor": event.get("actor_user_id", "—"),
                "document": event.get("cash_transaction_id", ""),
                "note": event.get("note", ""),
                "sort_id": event.get("id", ""),
            })
        try:
            settlement_history = self.service.get_settlement_history(self.selected_id)
        except (AttributeError, ChequeValidationError):
            settlement_history = []
        for event in settlement_history:
            events.append({
                "event_at": event.get("settled_at", ""),
                "kind": "وصول نقدی" if event.get("settlement_type") == "cash" else "وصول بانکی با تأیید کاربر",
                "from": "چک دریافتنی",
                "to": "صندوق / بانک: {}".format(self._financial_account_title(event.get("financial_account_id"))),
                "actor": event.get("actor_user_id", "—"),
                "document": event.get("accounting_journal_id", ""),
                "note": event.get("note", "") or "مبلغ {}".format(_money(event.get("amount_minor", 0), event.get("currency_code", "IRT"))),
                "sort_id": event.get("id", ""),
            })
        try:
            edit_history = self.service.get_edit_history(self.selected_id)
        except (AttributeError, ChequeValidationError):
            edit_history = []
        edit_field_titles = {
            "direction": "نوع چک", "cheque_number": "شماره چک", "bank_name": "بانک",
            "branch_name": "شعبه", "party_id": "شناسه طرف حساب", "party_name_snapshot": "طرف حساب",
            "financial_account_id": "حساب مرتبط", "amount_minor": "مبلغ", "currency_code": "واحد پول",
            "issue_date": "تاریخ صدور", "due_date": "تاریخ سررسید", "description": "شرح",
            "sayadi_id": "شناسه صیادی",
        }
        for event in edit_history:
            try:
                before = json.loads(event.get("before_json") or "{}")
                after = json.loads(event.get("after_json") or "{}")
                changes = []
                for key, title in edit_field_titles.items():
                    if before.get(key) != after.get(key):
                        old_value = before.get(key) or "—"
                        new_value = after.get(key) or "—"
                        changes.append("{}: از {} به {}".format(title, old_value, new_value))
                detail_text = "؛ ".join(changes) if changes else "تغییری در اطلاعات ثبت‌شده شناسایی نشد."
            except (TypeError, ValueError):
                detail_text = "جزئیات تغییر در سوابق خام ثبت شده است."
            events.append({
                "event_at": event.get("edited_at", ""),
                "kind": "اصلاح اطلاعات چک",
                "from": "اطلاعات قبلی",
                "to": "اطلاعات جدید",
                "actor": event.get("actor_user_id", "—"),
                "document": "",
                "note": "{} | {}".format(event.get("reason", ""), detail_text),
                "sort_id": event.get("id", ""),
            })
        try:
            return_history = self.service.get_return_history(self.selected_id)
        except (AttributeError, ChequeValidationError):
            return_history = []
        for event in return_history:
            events.append({
                "event_at": event.get("returned_at", ""),
                "kind": "برگشت چک و ثبت علت",
                "from": "طرف حساب / بانک",
                "to": "چک برگشتی",
                "actor": event.get("actor_user_id", "—"),
                "document": event.get("accounting_journal_id", ""),
                "note": event.get("reason", ""),
                "sort_id": event.get("id", ""),
            })
        try:
            delivery_history = self.service.get_return_delivery_history(self.selected_id)
        except (AttributeError, ChequeValidationError):
            delivery_history = []
        for event in delivery_history:
            events.append({
                "event_at": event.get("handed_over_at", ""),
                "kind": "عودت فیزیکی چک برگشتی",
                "from": "فروشگاه",
                "to": event.get("recipient_name_snapshot") or "صادرکنندهٔ چک",
                "actor": event.get("actor_user_id", "—"),
                "document": event.get("receipt_no", ""),
                "note": event.get("note", "") or "رسید تحویل صادر شده است.",
                "sort_id": event.get("id", ""),
            })
        try:
            deposits = [item for item in self.service.list_deposits(status="") if item.get("cheque_id") == self.selected_id]
        except (AttributeError, ChequeValidationError):
            deposits = []
        for event in deposits:
            events.append({
                "event_at": event.get("deposited_at", ""),
                "kind": "تحویل چک به بانک برای وصول",
                "from": "فروشگاه",
                "to": "حساب بانکی {}".format(self._financial_account_title(event.get("bank_account_id"))),
                "actor": event.get("deposited_by_user_id", "—"),
                "document": event.get("id", ""),
                "note": "در زمان خواباندن چک، موجودی بانک افزایش نیافت.",
                "sort_id": event.get("id", ""),
            })
        # Show the actual financial document and its source invoices/consignment bills.
        # This links the cheque register back to the accounting voucher instead of
        # displaying an uninformative cheque-only history.
        try:
            conn = self.service.database.connection
            linked_rows = conn.execute(
                "SELECT cash_transaction_id,component_type,event_at FROM cheque_financial_events WHERE cheque_id=? ORDER BY event_at,id",
                (self.selected_id,),
            ).fetchall()
        except Exception:
            linked_rows = []
        for linked in linked_rows:
            transaction_id = linked["cash_transaction_id"]
            transaction = None
            if self.accounting_service is not None:
                try:
                    transaction = self.accounting_service.get_cash_transaction(transaction_id)
                except Exception:
                    transaction = None
            if transaction:
                allocations = transaction.get("allocations") or []
                if allocations:
                    for allocation in allocations:
                        doc_type = {
                            "sales_invoice": "فاکتور فروش",
                            "purchase_invoice": "فاکتور خرید",
                            "cargo_owner_balance": "طلب / بارنامه صاحب بار",
                        }.get(allocation.get("allocation_type"), allocation.get("allocation_type") or "سند مرتبط")
                        events.append({
                            "event_at": linked["event_at"], "kind": "منشأ سند مالی",
                            "from": DIRECTION_TITLES.get(self.rows_by_id.get(self.selected_id, {}).get("direction"), "چک"),
                            "to": doc_type, "actor": transaction.get("created_by_user_id", "—"),
                            "document": transaction.get("transaction_no", transaction_id),
                            "note": "{} | مبلغ تخصیص {}".format(
                                allocation.get("document_no_snapshot") or "سند مرتبط",
                                _money(allocation.get("amount_minor", 0), allocation.get("currency_code", "IRT"))),
                            "sort_id": transaction_id,
                        })
                else:
                    events.append({
                        "event_at": linked["event_at"], "kind": "سند مالی مرتبط",
                        "from": "چک", "to": "دریافت" if transaction.get("transaction_type") == "receipt" else "پرداخت",
                        "actor": transaction.get("created_by_user_id", "—"),
                        "document": transaction.get("transaction_no", transaction_id),
                        "note": transaction.get("description", "بدون تخصیص فاکتوری"),
                        "sort_id": transaction_id,
                    })
            else:
                events.append({
                    "event_at": linked["event_at"], "kind": "سند مالی مرتبط",
                    "from": "چک", "to": "سند دریافت / پرداخت",
                    "actor": "—", "document": transaction_id,
                    "note": "برای نمایش منشأ فاکتور یا بارنامه، اطلاعات سند مالی در دسترس نیست.",
                    "sort_id": transaction_id,
                })
        events.sort(key=lambda item: (item.get("event_at", ""), item.get("sort_id", "")))
        top = tk.Toplevel(self.window)
        top.title("تاریخچه کامل عملیات چک")
        screen_w, screen_h = top.winfo_screenwidth(), top.winfo_screenheight()
        dialog_w = min(1120, max(520, screen_w - 40))
        dialog_h = min(440, max(300, screen_h - 60))
        top.geometry("{}x{}+{}+{}".format(
            dialog_w, dialog_h, max(0, (screen_w - dialog_w) // 2),
            max(0, (screen_h - dialog_h) // 2),
        ))
        top.minsize(min(520, dialog_w), min(280, dialog_h))
        top.transient(self.window)
        host = tk.Frame(top, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=12, pady=12)
        tk.Label(host, text="تاریخچه کامل وضعیت، برگشت، وصول، انتقال و اصلاح چک", bg=self.colors["background"],
                 fg=self.colors["text"], font=(self.font_family, 11, "bold"), anchor="e", justify="right").pack(fill="x", pady=(0, 8))
        columns = ("date", "kind", "from", "to", "actor", "document", "note")
        headings = {
            "date": "تاریخ و ساعت", "kind": "رویداد", "from": "از", "to": "به",
            "actor": "کاربر ثبت‌کننده", "document": "شماره سند مالی", "note": "توضیحات",
        }
        widths = {"date": 145, "kind": 175, "from": 140, "to": 140,
                  "actor": 105, "document": 135, "note": 230}
        style, _ = configure_kodkhoda_treeview(
            top, self.font_family, self.theme_name, style_prefix="ChequeHistoryEvents",
        )
        visible_columns = ("date", "kind", "to", "document")
        tree = ttk.Treeview(
            host, columns=columns, displaycolumns=tuple(reversed(visible_columns)),
            show="headings", style=style, height=12,
        )
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        for column in columns:
            tree.heading(column, text=headings[column], anchor="e")
            tree.column(column, width=widths[column], minwidth=75,
                        anchor="e",
                        stretch=True)
        vertical = ttk.Scrollbar(host, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vertical.set)
        vertical.pack(side="right", fill="y")
        tree.pack(side="top", fill="both", expand=True)
        make_treeview_responsive(tree, widths, min_width=58)
        tree.bind(
            "<Double-1>", lambda _event: self._show_history_event_details(tree), add="+",
        )
        for index, event in enumerate(events):
            raw_date = str(event.get("event_at") or "")
            shown_date = _jalali_datetime_display(raw_date)
            history_values = (
                shown_date, event.get("kind", "—"), event.get("from", "—"),
                event.get("to", "—"), event.get("actor", "—"),
                event.get("document", "—") or "—", event.get("note", "—") or "—",
            )
            history_columns = ("date", "kind", "from", "to", "actor", "document", "note")
            tree.insert("", "end", iid=str(index + 1),
                        values=tuple(_cheque_cell_text(column, value)
                                     for column, value in zip(history_columns, history_values)))
        if not events:
            tk.Label(host, text="برای این چک سابقه‌ای ثبت نشده است.",
                     bg=self.colors["surface"], fg=self.colors["muted"],
                     font=(self.font_family, 9), anchor="e", justify="right").pack(fill="x", padx=10, pady=12)

    def _selected_cheque(self):
        if len(getattr(self, "selected_ids", ())) > 1:
            messagebox.showinfo(
                "عملیات چک", "این عملیات برای یک چک در هر نوبت طراحی شده است. لطفاً فقط یک چک را انتخاب کنید.",
                parent=self.frame,
            )
            return None
        if not self.selected_id:
            selection = self.tree.selection()
            if selection:
                self.selected_id = selection[0]
        row = self.service.get(self.selected_id) if self.selected_id else None
        if not row:
            messagebox.showinfo("عملیات چک", "ابتدا یک چک را از فهرست انتخاب کنید.", parent=self.frame)
            return None
        return row

    def _require_due_date(self, cheque, operation_date=None, parent=None):
        """UI preflight: prevent opening/posting a lifecycle action before due date."""
        if not cheque:
            return False
        try:
            validator = getattr(self.service, "validate_status_operation", None)
            if callable(validator):
                validator(cheque.get("id"), operation_date)
            else:
                due = date.fromisoformat(str(cheque.get("due_date") or ""))
                due_jalali = format_jalali(due, persian_digits=True)
                if date.today() < due:
                    raise ValueError("تا تاریخ سررسید {} امکان انجام عملیات این چک پیدا نشد.".format(due_jalali))
                if operation_date and date.fromisoformat(str(operation_date)) < due:
                    raise ValueError("تاریخ عملیات نمی‌تواند پیش از تاریخ سررسید {} باشد.".format(due_jalali))
            return True
        except (ValueError, ChequeValidationError) as exc:
            # Shared business services keep ISO dates internally. Translate every
            # ISO date at the UI boundary so warnings are always Jalali for users.
            warning_text = str(exc)
            for raw_date in set(re.findall(r"\b\d{4}-\d{2}-\d{2}\b", warning_text)):
                try:
                    jalali_text = format_jalali(date.fromisoformat(raw_date), persian_digits=True)
                    warning_text = warning_text.replace(raw_date, jalali_text)
                except Exception:
                    continue
            messagebox.showwarning("محدودیت تاریخ سررسید", warning_text, parent=parent or self.frame)
            return False

    def _accounts_of_kind(self, kind):
        if not self.financial_setup_service:
            return []
        return [item for item in self.financial_setup_service.get_accounts(active_only=True)
                if item.get("account_kind") == kind]

    def _open_action_dialog(self, title, account_kind, account_caption, on_submit, account_override=None):
        accounts = [account_override] if account_override else self._accounts_of_kind(account_kind)
        if not accounts:
            messagebox.showwarning("حساب مالی", "هیچ {} فعالی تعریف نشده است. ابتدا از بخش صندوق‌ها و حساب‌های بانکی آن را تعریف کنید.".format(account_caption), parent=self.frame)
            return
        top = tk.Toplevel(self.window)
        top.title(title)
        top.transient(self.window)
        top.grab_set()
        top.resizable(False, False)
        top.configure(bg=self.colors["background"])
        body = tk.Frame(top, bg=self.colors["surface"], highlightbackground=self.colors["border"], highlightthickness=1)
        body.pack(fill="both", expand=True, padx=12, pady=12)
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=0)
        labels = {}
        for item in accounts:
            title_text = str(item.get("title") or account_caption)
            if item.get("bank_name"):
                title_text += " — " + str(item["bank_name"])
            if account_kind == "bank":
                account_number = str(item.get("account_number") or "").strip()
                title_text += " — شماره حساب {}".format(to_persian_digits(account_number or "ثبت نشده"))
            labels[title_text] = item
        account_var = tk.StringVar(value=next(iter(labels)))
        account_combo = self._combo(body, tuple(labels), 34)
        account_combo.set(account_var.get())
        self._label(body, account_caption).grid(row=0, column=1, sticky="e", padx=6, pady=8)
        account_combo.grid(row=0, column=0, sticky="ew", padx=6, pady=8, ipady=3)
        date_var = tk.StringVar(value=format_jalali(date.today()))
        date_holder = tk.Frame(body, bg=self.colors["surface"])
        date_entry = ttk.Entry(date_holder, textvariable=date_var, justify="center", font=(self.font_family, 9), width=18)
        bind_persian_input(date_entry, convert_digits=True, live=False)
        date_entry.pack(side="right", fill="x", expand=True)
        def choose_date():
            JalaliCalendarPopup(top, date_var.get(), lambda value: date_var.set(value), self.font_family, self.theme_name)
        build_kodkhoda_button(date_holder, "انتخاب", choose_date, self.font_family, self.theme_name).pack(side="right", padx=4)
        self._label(body, "تاریخ عملیات شمسی").grid(row=1, column=1, sticky="e", padx=6, pady=8)
        date_holder.grid(row=1, column=0, sticky="ew", padx=6, pady=8)
        note_var = tk.StringVar()
        note_entry = ttk.Entry(body, textvariable=note_var, justify="right", font=(self.font_family, 9), width=40)
        bind_persian_input(note_entry, convert_digits=True, live=False)
        self._label(body, "توضیحات").grid(row=2, column=1, sticky="e", padx=6, pady=8)
        note_entry.grid(row=2, column=0, sticky="ew", padx=6, pady=8, ipady=3)
        footer = tk.Frame(top, bg=self.colors["background"])
        footer.pack(fill="x", padx=12, pady=(0, 12))
        def submit():
            try:
                iso_date = _parse_jalali_date(date_var.get(), "تاریخ عملیات")
                on_submit(labels[account_combo.get()], iso_date, note_var.get().strip())
                top.destroy()
            except (ValueError, ChequeValidationError) as exc:
                messagebox.showwarning(title, str(exc), parent=top)
            except Exception as exc:
                messagebox.showerror(title, "عملیات ثبت نشد.\n{}".format(exc), parent=top)
        build_kodkhoda_button(footer, "انصراف", top.destroy, self.font_family, self.theme_name).pack(side="right", padx=4)
        build_kodkhoda_button(footer, "ثبت عملیات", submit, self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        top.update_idletasks()
        top.geometry("{}x{}".format(max(520, top.winfo_reqwidth()), max(240, top.winfo_reqheight())))

    def _post_cheque_settlement_journal(self, cheque, account, settlement_date, kind):
        if not self.accounting_service or not self.financial_setup_service:
            raise ChequeValidationError("سرویس حسابداری یا تنظیمات مالی در دسترس نیست.")
        accounts = self.financial_setup_service.get_accounts(active_only=True)
        self.accounting_service.sync_financial_setup_accounts(accounts, self.current_user_id)
        links = {item["financial_account_id"]: item for item in self.accounting_service.list_financial_account_links()}
        link = links.get(str(account.get("id") or ""))
        if not link:
            raise ChequeValidationError("حساب انتخاب‌شده به کدینگ حسابداری متصل نیست.")
        settlement = date.fromisoformat(settlement_date)
        key_suffix = "cash" if kind == "cash" else "bank"
        source_type = "cheque_cash_collection" if kind == "cash" else "cheque_bank_collection"
        description = "وصول نقدی چک {}".format(cheque["cheque_number"]) if kind == "cash" else "وصول بانکی چک {} پس از تأیید کاربر".format(cheque["cheque_number"])
        journal = self.accounting_service.create_draft_journal({
            "jalali_date": format_jalali(settlement, persian_digits=True),
            "gregorian_date": settlement.isoformat(),
            "description": description,
            "source_module": "cheques",
            "source_type": source_type,
            "source_id": cheque["id"],
            "source_document_no_snapshot": cheque["cheque_number"],
            "currency_code": cheque["currency_code"],
            "idempotency_key": "cheque-{}-collection:{}".format(key_suffix, cheque["id"]),
            "lines": [
                {"account_id": link["ledger_account_id"], "debit_minor": int(cheque["amount_minor"]),
                 "description": "ورود وجه به {}".format(account.get("title") or "حساب مالی")},
                {"account_id": "system-account-1180", "credit_minor": int(cheque["amount_minor"]),
                 "description": "تسویه چک‌های دریافتنی"},
            ],
        }, self.current_user_id)
        if journal.get("status") == "draft":
            journal = self.accounting_service.post_journal(journal["id"], self.current_user_id)
        if journal.get("status") != "posted":
            raise ChequeValidationError("سند حسابداری وصول قطعی نشده است؛ مانده حساب مالی تغییر نکرد.")
        return journal

    @staticmethod
    def _allocate_reversal_parts(source_lines, target_minor, denominator_minor, side):
        """Split one cheque amount over the original counterpart lines exactly."""
        source_lines = [dict(line) for line in source_lines if int(line.get(side) or 0) > 0]
        denominator_minor = int(denominator_minor or 0)
        target_minor = int(target_minor or 0)
        source_total = sum(int(line.get(side) or 0) for line in source_lines)
        if denominator_minor <= 0 or source_total <= 0:
            raise ChequeValidationError(
                "سطرهای مقابل سند اولیه برای محاسبه برگشت چک معتبر نیستند؛ "
                "برای جلوگیری از اصلاح اشتباه، برگشت چک متوقف شد."
            )
        if target_minor <= 0 or target_minor > denominator_minor:
            raise ChequeValidationError("مبلغ چک برگشتی با مبلغ ثبت‌شده در سند اولیه سازگار نیست.")
        # Some payment journals contain balanced ancillary lines (for example,
        # owner-borne expense offsets). Reverse the same proportional share of
        # those lines as well; their side totals may therefore exceed the tender.
        expected_total = (source_total * target_minor + denominator_minor // 2) // denominator_minor
        shares = []
        assigned = 0
        for index, line in enumerate(source_lines):
            product = int(line.get(side) or 0) * target_minor
            base, remainder = divmod(product, denominator_minor)
            shares.append([line, base, remainder, index])
            assigned += base
        left = expected_total - assigned
        # Largest remainder, stable by original journal line order.
        for entry in sorted(shares, key=lambda item: (-item[2], item[3]))[:left]:
            entry[1] += 1
        output = []
        for line, amount, _remainder, _index in shares:
            if not amount:
                continue
            reversed_line = {
                "account_id": line["account_id"],
                "debit_minor": amount if side == "credit_minor" else 0,
                "credit_minor": amount if side == "debit_minor" else 0,
                "description": "اصلاح متناسب برگشت چک بر اساس سند اولیه: {}".format(
                    line.get("description") or line.get("account_name") or "حساب مقابل"
                ),
            }
            for field in ("party_id", "party_name_snapshot", "consignment_id", "source_line_id"):
                if line.get(field) not in (None, ""):
                    reversed_line[field] = line.get(field)
            output.append(reversed_line)
        return output

    def _post_cheque_return_journal(self, cheque, return_date, return_sequence):
        if not self.accounting_service:
            raise ChequeValidationError("سرویس حسابداری برای برگشت چک در دسترس نیست.")
        direction = str(cheque.get("direction") or "")
        expected_component = "cheque_received" if direction == "received" else "cheque_issued"
        history = self.service.get_financial_history(cheque["id"])
        linked_events = [item for item in history
                         if item.get("component_type") == expected_component
                         and item.get("cash_transaction_id")]
        transaction_ids = sorted({str(item.get("cash_transaction_id")) for item in linked_events})
        if len(transaction_ids) != 1:
            raise ChequeValidationError(
                "سند دریافت/پرداخت اولیهٔ متصل به این چک به‌صورت یکتا پیدا نشد؛ "
                "برگشت مالی خودکار انجام نشد. ابتدا سوابق چک را بررسی کنید."
            )
        transaction = self.accounting_service.get_cash_transaction(transaction_ids[0])
        if not transaction or transaction.get("status") != "posted":
            raise ChequeValidationError("سند مالی اولیه موجود نیست یا وضعیت قطعی ندارد؛ برگشت چک متوقف شد.")
        expected_type = "receipt" if direction == "received" else "payment"
        if transaction.get("transaction_type") != expected_type:
            raise ChequeValidationError("نوع سند مالی اولیه با جهت چک سازگار نیست.")
        if str(transaction.get("currency_code") or "") != str(cheque.get("currency_code") or ""):
            raise ChequeValidationError("واحد پول چک با سند مالی اولیه یکسان نیست.")
        cheque_components = [item for item in (transaction.get("components") or ())
                             if str(item.get("cheque_id") or "") == str(cheque.get("id") or "")
                             and str(item.get("component_type") or "") == expected_component]
        if len(cheque_components) != 1:
            raise ChequeValidationError("جزء چک در سند مالی اولیه به‌صورت یکتا پیدا نشد.")
        cheque_component = cheque_components[0]
        amount = int(cheque.get("amount_minor") or 0)
        if int(cheque_component.get("amount_minor") or 0) != amount:
            raise ChequeValidationError("مبلغ چک با جزء متناظر در سند مالی اولیه برابر نیست.")
        original_journal = transaction.get("journal") or {}
        if original_journal.get("status") != "posted":
            raise ChequeValidationError("سند حسابداری اولیه قطعی نیست؛ برگشت چک متوقف شد.")
        original_lines = list(original_journal.get("lines") or ())
        transaction_amount = int(transaction.get("amount_minor") or 0)
        if transaction_amount <= 0 or amount > transaction_amount:
            raise ChequeValidationError("مبلغ چک از مبلغ عملیات مالی اولیه بیشتر است.")

        # Exclude every original tender-side line (cash, bank, and all cheques).
        # The returned cheque is then reversed alone; the proportional share of
        # the document's counterpart and ancillary lines is restored exactly.
        component_account_ids = {
            str(item.get("ledger_account_id") or "")
            for item in (transaction.get("components") or ())
            if str(item.get("ledger_account_id") or "")
        }
        cheque_account_id = str(cheque_component.get("ledger_account_id") or "")
        expected_cheque_account = (
            "system-account-1180" if direction == "received" else "system-account-2120"
        )
        if cheque_account_id and cheque_account_id != expected_cheque_account:
            raise ChequeValidationError("حساب جزء چک در سند مالی اولیه با نوع چک سازگار نیست.")
        if expected_cheque_account not in component_account_ids:
            raise ChequeValidationError("حساب چک در اجزای سند مالی اولیه پیدا نشد.")
        counterpart_lines = [
            line for line in original_lines
            if str(line.get("account_id") or "") not in component_account_ids
        ]
        lines = []
        for side in ("debit_minor", "credit_minor"):
            side_lines = [line for line in counterpart_lines if int(line.get(side) or 0) > 0]
            if side_lines:
                lines.extend(self._allocate_reversal_parts(
                    side_lines, amount, transaction_amount, side,
                ))

        if direction == "received":
            lines.append({
                "account_id": "system-account-1180", "debit_minor": 0,
                "credit_minor": amount,
                "description": "خروج چک برگشتی از چک‌های دریافتنی",
            })
            source_type = "cheque_return_received"
        elif direction == "issued":
            lines.append({
                "account_id": "system-account-2120", "debit_minor": amount,
                "credit_minor": 0,
                "description": "ثبت مجدد تعهد چک پرداختنی برگشتی",
            })
            source_type = "cheque_return_issued"
        else:
            raise ChequeValidationError("جهت چک برای برگشت مالی معتبر نیست.")

        if not lines or sum(int(line.get("debit_minor") or 0) for line in lines) != sum(
                int(line.get("credit_minor") or 0) for line in lines):
            raise ChequeValidationError(
                "سند اصلاحی برگشت چک با سهم جزء برگشتی تراز نشد؛ برای جلوگیری از مغایرت ثبت متوقف شد."
            )

        date_value = date.fromisoformat(return_date)
        journal = self.accounting_service.create_draft_journal({
            "jalali_date": format_jalali(date_value, persian_digits=True),
            "gregorian_date": return_date,
            "description": "ثبت برگشت چک {} بر اساس سند مالی اولیه {}".format(
                cheque["cheque_number"], transaction.get("transaction_no") or ""),
            "source_module": "cheques", "source_type": source_type,
            "source_id": cheque["id"], "source_document_no_snapshot": cheque["cheque_number"],
            "currency_code": cheque["currency_code"],
            "idempotency_key": "cheque-return:{}:{}".format(cheque["id"], return_sequence),
            "lines": lines,
        }, self.current_user_id)
        if journal.get("status") == "draft":
            journal = self.accounting_service.post_journal(journal["id"], self.current_user_id)
        if journal.get("status") != "posted":
            raise ChequeValidationError("سند اصلاحی برگشت چک قطعی نشد.")
        return journal

    def return_selected(self):
        if not self.can_create:
            return
        cheque = self._selected_cheque()
        if not cheque or not self._require_due_date(cheque):
            return
        if cheque["status"] in ("collected", "collected_cash", "paid", "cancelled", "returned"):
            messagebox.showwarning("برگشت چک", "وضعیت فعلی چک برای ثبت برگشت جدید مجاز نیست.", parent=self.frame)
            return
        top = tk.Toplevel(self.window)
        top.title("ثبت برگشت چک")
        top.transient(self.window)
        top.grab_set()
        top.configure(bg=self.colors["background"])
        body = tk.Frame(top, bg=self.colors["surface"], highlightbackground=self.colors["border"], highlightthickness=1)
        body.pack(fill="both", expand=True, padx=12, pady=12)
        body.grid_columnconfigure(0, weight=1)
        date_var = tk.StringVar(value=format_jalali(date.today()))
        date_holder = tk.Frame(body, bg=self.colors["surface"])
        date_entry = ttk.Entry(date_holder, textvariable=date_var, justify="center", font=(self.font_family, 9), width=18)
        bind_persian_input(date_entry, convert_digits=True, live=False)
        date_entry.pack(side="right", fill="x", expand=True)
        def choose_return_date():
            JalaliCalendarPopup(top, date_var.get(), lambda value: date_var.set(value), self.font_family, self.theme_name)
        build_kodkhoda_button(date_holder, "انتخاب", choose_return_date, self.font_family, self.theme_name).pack(side="right", padx=4)
        self._label(body, "تاریخ برگشت شمسی").grid(row=0, column=1, sticky="e", padx=6, pady=8)
        date_holder.grid(row=0, column=0, sticky="e", padx=6, pady=8)
        reason = ttk.Entry(body, justify="right", font=(self.font_family, 9), width=45)
        bind_persian_input(reason, convert_digits=True, live=False)
        self._label(body, "علت برگشت").grid(row=1, column=1, sticky="e", padx=6, pady=8)
        reason.grid(row=1, column=0, sticky="ew", padx=6, pady=8, ipady=3)
        hint = "اگه این چک قبلاً به سند دریافت یا پرداخت وصل شده باشه، سند اصلاحی حسابداری هم خودکار ثبت می‌شه."
        tk.Label(body, text=hint, bg=self.colors["surface"], fg=self.colors["muted"],
                 font=(self.font_family, 8), anchor="e", justify="right", wraplength=520).grid(
                     row=2, column=0, columnspan=2, sticky="ew", padx=6, pady=8)
        footer = tk.Frame(top, bg=self.colors["background"])
        footer.pack(fill="x", padx=12, pady=(0, 12))
        def submit_return():
            try:
                reason_text = reason.get().strip()
                if not reason_text:
                    raise ValueError("علت برگشت چک را وارد کنید.")
                iso_date = _parse_jalali_date(date_var.get(), "تاریخ برگشت")
                if not self._require_due_date(cheque, iso_date, top):
                    return
                return_history = self.service.get_return_history(cheque["id"])
                journal_id = ""
                if self.service.cheque_return_requires_journal(cheque["id"]):
                    journal = self._post_cheque_return_journal(cheque, iso_date, len(return_history) + 1)
                    journal_id = journal["id"]
                self.service.record_return(self.current_user_id, cheque["id"], iso_date, reason_text, journal_id)
                top.destroy()
                self.refresh()
                messagebox.showinfo("ثبت برگشت چک", "برگشت چک و سوابق مربوط ثبت شد." +
                                    (" سند اصلاحی حسابداری نیز قطعی شد." if journal_id else ""), parent=self.frame)
            except (ValueError, ChequeValidationError) as exc:
                messagebox.showwarning("ثبت برگشت چک", str(exc), parent=top)
            except Exception as exc:
                messagebox.showerror("ثبت برگشت چک", "عملیات کامل نشد.\n{}".format(exc), parent=top)
        build_kodkhoda_button(footer, "انصراف", top.destroy, self.font_family, self.theme_name).pack(side="right", padx=4)
        build_kodkhoda_button(footer, "ثبت برگشت چک", submit_return, self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        top.update_idletasks()
        top.geometry("{}x{}".format(max(550, top.winfo_reqwidth()), max(250, top.winfo_reqheight())))

    def deliver_returned_selected(self):
        """Hand a bank-returned incoming cheque back to its issuer and issue a receipt."""
        if not self.can_create:
            return
        cheque = self._selected_cheque()
        if not cheque:
            return
        if cheque.get("direction") != "received" or cheque.get("status") != "returned":
            messagebox.showwarning(
                "عودت چک برگشتی",
                "فقط چک دریافتیِ برگشت‌خورده و هنوز عودت‌داده‌نشده قابل تحویل به صادرکننده است.",
                parent=self.frame,
            )
            return
        try:
            return_history = self.service.get_return_history(cheque["id"])
        except Exception as exc:
            messagebox.showerror("عودت چک برگشتی", "خواندن سابقهٔ برگشت انجام نشد.\n{}".format(exc), parent=self.frame)
            return
        if not return_history:
            messagebox.showwarning("عودت چک برگشتی", "سابقهٔ برگشت بانکی این چک پیدا نشد.", parent=self.frame)
            return

        top = tk.Toplevel(self.window)
        top.title("عودت چک برگشتی به صادرکننده")
        top.transient(self.window)
        top.grab_set()
        top.configure(bg=self.colors["background"])
        body = tk.Frame(
            top, bg=self.colors["surface"], highlightbackground=self.colors["border"], highlightthickness=1,
        )
        body.pack(fill="both", expand=True, padx=12, pady=12)
        body.grid_columnconfigure(0, weight=1)
        recipient = cheque.get("party_name_snapshot") or "صادرکنندهٔ چک"
        self._label(body, "تحویل‌گیرندهٔ چک").grid(row=0, column=1, sticky="e", padx=6, pady=7)
        tk.Label(
            body, text=rtl_isolated_text_run(recipient), bg=self.colors["surface"],
            fg=self.colors["text"], font=(self.font_family, 10, "bold"), anchor="e", justify="right",
        ).grid(row=0, column=0, sticky="ew", padx=6, pady=7)
        self._label(body, "شماره چک و بانک").grid(row=1, column=1, sticky="e", padx=6, pady=7)
        tk.Label(
            body, text=rtl_isolated_text_run("{} | {}".format(
                cheque.get("cheque_number") or "—", cheque.get("bank_name") or "—",
            )), bg=self.colors["surface"], fg=self.colors["text"],
            font=(self.font_family, 9), anchor="e", justify="right",
        ).grid(row=1, column=0, sticky="ew", padx=6, pady=7)

        date_var = tk.StringVar(value=format_jalali(date.today(), persian_digits=True))
        date_holder = tk.Frame(body, bg=self.colors["surface"])
        date_entry = ttk.Entry(date_holder, textvariable=date_var, justify="center",
                               font=(self.font_family, 9), width=18)
        bind_persian_input(date_entry, convert_digits=True, live=False)
        date_entry.pack(side="right", fill="x", expand=True)
        def choose_handover_date():
            JalaliCalendarPopup(
                top, date_var.get(), lambda value: date_var.set(value),
                self.font_family, self.theme_name,
            )
        build_kodkhoda_button(
            date_holder, "انتخاب", choose_handover_date, self.font_family, self.theme_name,
        ).pack(side="right", padx=4)
        self._label(body, "تاریخ عودت شمسی").grid(row=2, column=1, sticky="e", padx=6, pady=7)
        date_holder.grid(row=2, column=0, sticky="e", padx=6, pady=7)
        note = ttk.Entry(body, justify="right", font=(self.font_family, 9), width=48)
        bind_persian_input(note, convert_digits=True, live=False)
        self._label(body, "توضیحات رسید").grid(row=3, column=1, sticky="e", padx=6, pady=7)
        note.grid(row=3, column=0, sticky="ew", padx=6, pady=7, ipady=3)
        hint = "با ثبت این مرحله، وضعیت چک از «برگشتی» به «عودت داده‌شده» تغییر می‌کند و رسید قابل چاپ صادر می‌شود. اثر مالی برگشت بانکی دوباره ثبت نخواهد شد."
        tk.Label(
            body, text=hint, bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 8), anchor="e", justify="right", wraplength=560,
        ).grid(row=4, column=0, columnspan=2, sticky="ew", padx=6, pady=8)
        footer = tk.Frame(top, bg=self.colors["background"])
        footer.pack(fill="x", padx=12, pady=(0, 12))

        def submit_handover():
            try:
                handover_date = _parse_jalali_date(date_var.get(), "تاریخ عودت")
                event = self.service.record_return_delivery(
                    self.current_user_id, cheque["id"], handover_date, note.get().strip(),
                )
                latest_return = return_history[-1]
                receipt_data = dict(event)
                receipt_data.update({
                    "bank_return_date": latest_return.get("return_date", ""),
                    "bank_return_reason": latest_return.get("reason", ""),
                })
                output_dir = Path(tempfile.gettempdir()) / "RasmeKasebi" / "print"
                output_dir.mkdir(parents=True, exist_ok=True)
                receipt_path = output_dir / "cheque_return_receipt_{}.html".format(
                    __import__("uuid").uuid4().hex[:12],
                )
                receipt_path.write_text(
                    build_returned_cheque_receipt_html(
                        cheque, receipt_data, self.theme_name,
                        getattr(self.window, "_rasme_user_display_name_resolver", None)),
                    encoding="utf-8",
                )
                top.destroy()
                self.refresh()
                try:
                    opened = open_local_html_file(str(receipt_path))
                except Exception as exc:
                    opened = False
                    open_error = str(exc)
                else:
                    open_error = ""
                if opened:
                    messagebox.showinfo(
                        "عودت چک برگشتی",
                        "عودت فیزیکی چک ثبت شد و رسید شمارهٔ {} برای چاپ باز شد.".format(
                            event.get("receipt_no") or "—",
                        ), parent=self.frame,
                    )
                else:
                    messagebox.showwarning(
                        "عودت چک برگشتی",
                        "عودت چک و شماره رسید {} ثبت شد، اما بازکردن صفحهٔ چاپ خودکار انجام نشد.\nفایل رسید در این مسیر ذخیره شده است:\n{}{}".format(
                            event.get("receipt_no") or "—", receipt_path,
                            ("\n" + open_error) if open_error else "",
                        ), parent=self.frame,
                    )
            except (ValueError, ChequeValidationError) as exc:
                messagebox.showwarning("عودت چک برگشتی", str(exc), parent=top)
            except Exception as exc:
                messagebox.showerror("عودت چک برگشتی", "ثبت عودت کامل نشد.\n{}".format(exc), parent=top)

        build_kodkhoda_button(
            footer, "انصراف", top.destroy, self.font_family, self.theme_name,
        ).pack(side="right", padx=4)
        build_kodkhoda_button(
            footer, "ثبت عودت و صدور رسید", submit_handover,
            self.font_family, self.theme_name, primary=True,
        ).pack(side="right", padx=4)
        top.update_idletasks()
        top.geometry("{}x{}".format(max(590, top.winfo_reqwidth()), max(360, top.winfo_reqheight())))

    def cash_collect_selected(self):
        if not self.can_create:
            return
        cheque = self._selected_cheque()
        if not cheque:
            return
        if cheque["direction"] != "received" or cheque["status"] != "received":
            messagebox.showwarning("وصول نقدی چک", "فقط چک دریافتیِ هنوز برگشت‌نخورده و در اختیار فروشگاه قابل وصول نقدی است.", parent=self.frame)
            return
        if not self._require_due_date(cheque):
            return
        if not self.service.cheque_return_requires_journal(cheque["id"]):
            messagebox.showwarning("وصول نقدی چک", "این چک به سند دریافت مالی متصل نیست؛ ابتدا آن را در فرم دریافت ثبت کنید.", parent=self.frame)
            return
        def submit(account, iso_date, note):
            if not self._require_due_date(cheque, iso_date):
                return
            journal = self._post_cheque_settlement_journal(cheque, account, iso_date, "cash")
            self.service.record_cash_collection(self.current_user_id, cheque["id"], account["id"], iso_date, journal["id"], note)
            self.refresh()
            messagebox.showinfo("وصول نقدی چک", "وجه چک به صندوق «{}» وارد شد.".format(account.get("title") or "صندوق"), parent=self.frame)
        self._open_action_dialog("وصول نقدی چک", "cashbox", "صندوق مقصد", submit)

    def _post_issued_pass_journal(self, cheque, account, pass_date, bank_reference="", note=""):
        """Post an issued-cheque pass only when its linked active bank can fund it."""
        if not self.accounting_service or not self.financial_setup_service:
            raise ChequeValidationError("سرویس حسابداری یا تنظیمات مالی در دسترس نیست.")
        amount = int(cheque.get("amount_minor") or 0)
        if amount <= 0:
            raise ChequeValidationError("مبلغ چک برای ثبت پاس شدن معتبر نیست.")
        if str(cheque.get("direction") or "") != "issued":
            raise ChequeValidationError("این عملیات فقط برای چک صادرشده قابل انجام است.")

        account_id = str(cheque.get("financial_account_id") or "").strip()
        if not account_id:
            raise ChequeValidationError(
                "این چک به حساب بانکی صادرکننده متصل نیست. از «اصلاح چک» یک حساب بانکی فعال تعریف‌شده را انتخاب و ذخیره کنید."
            )
        accounts = self.financial_setup_service.get_accounts(active_only=True)
        active_bank_accounts = {
            str(item.get("id") or ""): item for item in accounts
            if str(item.get("account_kind") or "") == "bank" and str(item.get("id") or "")
        }
        current_account = active_bank_accounts.get(account_id)
        if not current_account:
            raise ChequeValidationError(
                "حساب بانکی متصل به این چک فعال نیست یا از نوع حساب بانکی نیست. از «اصلاح چک» یک حساب بانکی فعال انتخاب کنید."
            )
        if account and str(account.get("id") or "") != account_id:
            raise ChequeValidationError("حساب انتخاب‌شده با حساب بانکی ثبت‌شده روی چک یکسان نیست.")
        account = current_account

        currency = str(cheque.get("currency_code") or "IRT").upper()
        get_settings = getattr(self.financial_setup_service, "get_settings", None)
        settings = (get_settings() if callable(get_settings) else {}) or {}
        base_currency = str(settings.get("base_currency") or "").upper()
        if base_currency and currency != base_currency:
            raise ChequeValidationError(
                "واحد پول چک با واحد پول پایهٔ حساب‌های بانکی یکسان نیست؛ امکان پاس کردن از این حساب پیدا نشد."
            )

        # Synchronize opening balances before reading the posted ledger balance.
        self.accounting_service.sync_financial_setup_accounts(accounts, self.current_user_id)
        links = {str(item["financial_account_id"]): item
                 for item in self.accounting_service.list_financial_account_links()}
        link = links.get(account_id)
        if not link:
            # Repair a missing mapping from the authoritative active bank
            # account definition; do not fall back to the cheque's free-text
            # bank name because that could charge the wrong bank account.
            link = self.accounting_service.link_financial_account(
                account_id, "bank", str(current_account.get("title") or current_account.get("bank_name") or "حساب بانکی"),
                self.current_user_id,
            )
            links = {str(item["financial_account_id"]): item
                     for item in self.accounting_service.list_financial_account_links()}
            link = links.get(account_id) or link
        if not link or str(link.get("financial_account_kind") or "") != "bank":
            raise ChequeValidationError(
                "پیوند حساب بانکی این چک معتبر نیست؛ حساب را از بخش حساب‌های بانکی بررسی و دوباره انتخاب کنید."
            )
        ledger_account_id = str(link.get("ledger_account_id") or "")
        ledger_account = self.accounting_service.get_account(ledger_account_id) if ledger_account_id else None
        if (not ledger_account or not ledger_account.get("is_active")
                or not ledger_account.get("is_postable")
                or str(ledger_account.get("normal_side") or "") != "debit"
                or not str(ledger_account.get("account_code") or "").startswith("112")):
            raise ChequeValidationError(
                "حساب بانکی انتخاب‌شده به حساب بانکی معتبر در دفترکل متصل نیست؛ از تنظیمات حساب‌های بانکی، پیوند حساب را بررسی کنید."
            )

        date_value = date.fromisoformat(pass_date)
        reference = str(bank_reference or "").strip()
        description = "پاس شدن چک صادرشده {}".format(cheque.get("cheque_number") or "")
        if reference:
            description += " | پیگیری بانک {}".format(reference)
        idempotency_key = "cheque-issued-pass:{}".format(cheque["id"])
        payload = {
            "jalali_date": format_jalali(date_value, persian_digits=True),
            "gregorian_date": date_value.isoformat(),
            "description": description,
            "source_module": "cheques",
            "source_type": "cheque_issued_pass",
            "source_id": cheque["id"],
            "source_document_no_snapshot": cheque.get("cheque_number", ""),
            "currency_code": currency,
            "idempotency_key": idempotency_key,
            "lines": [
                {"account_id": "system-account-2120", "debit_minor": amount,
                 "description": "تسویه بدهی چک پرداختنی {}".format(cheque.get("cheque_number") or "")},
                {"account_id": ledger_account_id, "credit_minor": amount,
                 "description": "کسر وجه بابت پاس شدن چک از {}".format(account.get("title") or "حساب بانکی")},
            ],
        }

        # Recovery path: a previously posted journal is not charged twice if
        # finalizing the cheque-register event had failed after posting.
        existing_row = self.accounting_service.find_journal_by_idempotency_key(idempotency_key)
        already_posted = bool(existing_row and str(existing_row.get("status") or "") == "posted")
        if not already_posted:
            balance = self.accounting_service.get_account_balance(ledger_account_id, currency)
            available = int(balance.get("normal_balance_minor") or 0)
            if available < amount:
                usable = max(0, available)
                shortage = amount - usable
                raise ChequeValidationError(
                    "موجودی حساب بانکی «{}» برای پاس شدن چک کافی نیست.\n\n"
                    "موجودی قابل استفاده: {}\nمبلغ چک: {}\nکسری موجودی: {}\n\n"
                    "لطفاً ابتدا وجه لازم را به همین حساب واریز یا از حساب دیگری به آن منتقل کنید؛ "
                    "پس از تأمین موجودی، دوباره پاس شدن چک را ثبت کنید. موجودی حساب منفی نخواهد شد.".format(
                        account.get("title") or account.get("bank_name") or "بانک",
                        _money(usable, currency), _money(amount, currency), _money(shortage, currency),
                    )
                )

        journal = self.accounting_service.create_draft_journal(payload, self.current_user_id)
        expected_lines = {
            ("system-account-2120", amount, 0),
            (ledger_account_id, 0, amount),
        }
        actual_lines = {
            (str(line.get("account_id") or ""),
             int(line.get("debit_minor") or 0),
             int(line.get("credit_minor") or 0))
            for line in (journal or {}).get("lines", ())
        }
        journal_matches = bool(journal) and (
            str(journal.get("source_module") or "") == "cheques"
            and str(journal.get("source_type") or "") == "cheque_issued_pass"
            and str(journal.get("source_id") or "") == str(cheque["id"])
            and str(journal.get("currency_code") or "").upper() == currency
            and str(journal.get("gregorian_date") or "") == date_value.isoformat()
            and str(journal.get("description") or "") == description
            and actual_lines == expected_lines
        )
        if not journal_matches:
            raise ChequeValidationError(
                "برای این چک سند حسابداری پاس‌شدن با مشخصات متفاوتی از قبل وجود دارد. "
                "وضعیت چک تغییر نکرد؛ لطفاً سوابق حسابداری را بررسی کنید."
            )
        if journal.get("status") == "draft":
            # Recheck the balance under the ledger write lock to prevent
            # concurrent withdrawals from creating a negative bank balance.
            journal = self.accounting_service.post_journal(
                journal["id"], self.current_user_id,
                nonnegative_account_ids=(ledger_account_id,),
            )
        if journal.get("status") != "posted":
            raise ChequeValidationError("سند حسابداری پاس شدن چک قطعی نشد؛ وضعیت چک تغییر نکرد.")
        return journal

    def pass_issued_selected(self):
        """Record the passing of one or several issued cheques."""
        if not self.can_create:
            return
        if len(getattr(self, "selected_ids", ())) > 1:
            return self._pass_issued_batch()
        cheque = self._selected_cheque()
        if not cheque:
            return
        if not self._require_due_date(cheque):
            return
        if cheque.get("direction") != "issued" or cheque.get("status") != "issued":
            messagebox.showwarning(
                "ثبت پاس شدن چک", "فقط چک صادرشده‌ای که هنوز پاس نشده باشد قابل انتخاب است.",
                parent=self.frame,
            )
            return
        financial_events = self.service.get_financial_history(cheque["id"])
        if not any(item.get("component_type") == "cheque_issued" for item in financial_events):
            party_id = str(cheque.get("party_id") or "")
            party = self.party_service.get_party(party_id) if self.party_service and party_id else None
            if not party:
                messagebox.showwarning(
                    "ثبت پاس شدن چک",
                    "این چک در دفتر چک ثبت شده اما طرف حساب آن پیدا نشد؛ ابتدا اطلاعات شخص را اصلاح کنید.",
                    parent=self.frame,
                )
                return
            roles = set(party.get("roles") or ())
            if "cargo_owner" in roles and "supplier" not in roles:
                target = "صاحب بار"
            elif "supplier" in roles:
                target = "تأمین‌کننده"
            else:
                target = "پیش‌پرداخت به شخص"
            approved = ask_yes_no(
                "ثبت سند مالی چک",
                "این چک فقط در دفتر چک ثبت شده و هنوز سند پرداخت حسابداری ندارد.\n\n"
                "برای اینکه شماره چک، بانک، مبلغ و نام شخص در دفتر مالی و صورتحساب او نیز ثبت شود، فرم پرداخت مرتبط باز شود؟",
                parent=self.frame,
            )
            if not approved:
                return
            open_document_settlement_dialog(
                self.frame, "payment", party_id,
                target=target,
                description="ثبت پرداخت چک شماره {} به {}".format(
                    to_persian_digits(cheque.get("cheque_number") or ""),
                    party.get("display_name") or cheque.get("party_name_snapshot") or "طرف حساب",
                ),
                reference_no=str(cheque.get("cheque_number") or ""),
                title="ثبت سند مالی چک صادرشده",
                initial_cheque_id=str(cheque.get("id") or ""),
            )
            self.refresh()
            cheque = self.service.get(cheque["id"]) or cheque
            financial_events = self.service.get_financial_history(cheque["id"])
            if not any(item.get("component_type") == "cheque_issued" for item in financial_events):
                return
        account_id = str(cheque.get("financial_account_id") or "")
        account = next((item for item in self.financial_setup_service.get_accounts(active_only=True)
                        if str(item.get("id") or "") == account_id), None) if self.financial_setup_service else None
        if not account or str(account.get("account_kind") or "") != "bank":
            messagebox.showwarning(
                "ثبت پاس شدن چک",
                "این چک به یک حساب بانکی فعال متصل نیست. نام بانک درج‌شده روی چک به‌تنهایی کافی نیست.\n\n"
                "از گزینهٔ «اصلاح چک» استفاده کنید و حساب بانکی تعریف‌شدهٔ خودتان را در قسمت "
                "«حساب بانکی صادرکننده» انتخاب و ذخیره کنید؛ سپس دوباره عملیات پاس شدن را انجام دهید.",
                parent=self.frame,
            )
            return
        top = tk.Toplevel(self.window)
        top.title("ثبت پاس شدن چک صادرشده")
        top.transient(self.window)
        top.grab_set()
        top.configure(bg=self.colors["background"])
        body = tk.Frame(top, bg=self.colors["surface"],
                        highlightbackground=self.colors["border"], highlightthickness=1)
        body.pack(fill="both", expand=True, padx=12, pady=12)
        body.grid_columnconfigure(0, weight=1)
        account_text = "{} — {}".format(account.get("title") or "حساب بانکی",
                                       account.get("bank_name") or "")
        summary = "چک {} | مبلغ {} | ذی‌نفع {}".format(
            cheque.get("cheque_number") or "—",
            _money(cheque.get("amount_minor"), cheque.get("currency_code", "IRT")),
            cheque.get("party_name_snapshot") or "—",
        )
        tk.Label(body, text=rtl_isolated_text_run(summary), bg=self.colors["surface"],
                 fg=self.colors["navy"], font=(self.font_family, 9, "bold"),
                 anchor="e", justify="right", wraplength=650).grid(
                     row=0, column=0, columnspan=2, sticky="ew", padx=7, pady=(8, 4))
        self._label(body, "حساب بانکی صادرکننده").grid(
            row=1, column=1, sticky="e", padx=7, pady=6)
        tk.Label(body, text=rtl_isolated_text_run(account_text), bg=self.colors["surface"],
                 fg=self.colors["text"], font=(self.font_family, 9), anchor="e",
                 justify="right").grid(row=1, column=0, sticky="ew", padx=7, pady=6)
        pass_date_var = tk.StringVar(value=format_jalali(date.today()))
        date_holder = tk.Frame(body, bg=self.colors["surface"])
        date_entry = ttk.Entry(date_holder, textvariable=pass_date_var, justify="center",
                               font=(self.font_family, 9), width=18)
        bind_persian_input(date_entry, convert_digits=True, live=False)
        date_entry.pack(side="right", fill="x", expand=True)
        def choose_pass_date():
            JalaliCalendarPopup(
                top, pass_date_var.get(), lambda value: pass_date_var.set(value),
                self.font_family, self.theme_name,
            )
        build_kodkhoda_button(date_holder, "انتخاب", choose_pass_date,
                              self.font_family, self.theme_name).pack(side="right", padx=4)
        self._label(body, "تاریخ پاس شدن شمسی").grid(
            row=2, column=1, sticky="e", padx=7, pady=6)
        date_holder.grid(row=2, column=0, sticky="ew", padx=7, pady=6)
        bank_reference = ttk.Entry(body, justify="right", font=(self.font_family, 9))
        bind_persian_input(bank_reference, convert_digits=True, live=False)
        self._label(body, "شماره پیگیری بانک").grid(
            row=3, column=1, sticky="e", padx=7, pady=6)
        bank_reference.grid(row=3, column=0, sticky="ew", padx=7, pady=6, ipady=3)
        note = ttk.Entry(body, justify="right", font=(self.font_family, 9))
        bind_persian_input(note, convert_digits=True, live=False)
        self._label(body, "توضیحات").grid(row=4, column=1, sticky="e", padx=7, pady=6)
        note.grid(row=4, column=0, sticky="ew", padx=7, pady=6, ipady=3)
        hint_text = (
            "با ثبت پاس شدن، سند حسابداری به‌صورت خودکار صادر می‌شود: "
            "بدهی چک پرداختنی بسته و مبلغ از حساب بانکی کسر می‌شود."
        )
        tk.Label(body, text=rtl_isolated_text_run(hint_text), bg=self.colors["surface"],
                 fg=self.colors["muted"], font=(self.font_family, 8), anchor="e",
                 justify="right", wraplength=650).grid(
                     row=5, column=0, columnspan=2, sticky="ew", padx=7, pady=(6, 9))
        footer = tk.Frame(top, bg=self.colors["background"])
        footer.pack(fill="x", padx=12, pady=(0, 12))
        def submit_pass():
            try:
                iso_date = _parse_jalali_date(pass_date_var.get(), "تاریخ پاس شدن چک")
                if not self._require_due_date(cheque, iso_date, top):
                    return
                journal = self._post_issued_pass_journal(
                    cheque, account, iso_date, bank_reference.get().strip(), note.get().strip(),
                )
                self.service.record_issued_pass(
                    self.current_user_id, cheque["id"], iso_date, journal["id"],
                    bank_reference.get().strip(), note.get().strip(),
                )
                top.destroy()
                self.refresh()
                self.tree.selection_set(cheque["id"])
                self._on_select()
                messagebox.showinfo(
                    "ثبت پاس شدن چک", "پاس شدن چک ثبت شد و مبلغ از حساب بانکی «{}» کسر شد.".format(
                        account.get("title") or "بانک"), parent=self.frame,
                )
            except (ValueError, ChequeValidationError) as exc:
                messagebox.showwarning("ثبت پاس شدن چک", str(exc), parent=top)
            except Exception as exc:
                messagebox.showerror("ثبت پاس شدن چک", "عملیات کامل نشد.\n{}".format(exc), parent=top)
        build_kodkhoda_button(footer, "انصراف", top.destroy,
                              self.font_family, self.theme_name).pack(side="right", padx=4)
        build_kodkhoda_button(footer, "تأیید و ثبت پاس شدن چک", submit_pass,
                              self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        top.update_idletasks()
        width, height = max(620, top.winfo_reqwidth()), max(300, top.winfo_reqheight())
        screen_w, screen_h = top.winfo_screenwidth(), top.winfo_screenheight()
        top.geometry("{}x{}+{}+{}".format(
            width, height, max(0, (screen_w-width)//2), max(0, (screen_h-height)//2)))

    def _pass_issued_batch(self):
        """Pass a checked set of issued cheques, one auditable journal per cheque."""
        selected = [self.service.get(item) for item in getattr(self, "selected_ids", ())]
        selected = [item for item in selected if item]
        if not selected:
            messagebox.showinfo("ثبت گروهی پاس شدن", "چکی انتخاب نشده است.", parent=self.frame)
            return
        if any(not self._require_due_date(item) for item in selected):
            return
        invalid = []
        account_map = {}
        bank_accounts = self._accounts_of_kind("bank")
        for cheque in selected:
            if cheque.get("direction") != "issued" or cheque.get("status") != "issued":
                invalid.append("چک {}: وضعیت آن صادرشده و پاس‌نشده نیست".format(cheque.get("cheque_number") or "—"))
                continue
            events = self.service.get_financial_history(cheque["id"])
            if not any(event.get("component_type") == "cheque_issued" for event in events):
                invalid.append("چک {}: به سند پرداخت متصل نیست".format(cheque.get("cheque_number") or "—"))
                continue
            account_id = str(cheque.get("financial_account_id") or "")
            account = next((item for item in bank_accounts
                            if str(item.get("id") or "") == account_id), None)
            if not account:
                invalid.append("چک {}: حساب بانکی فعال و معتبر ندارد".format(cheque.get("cheque_number") or "—"))
                continue
            account_map[str(cheque["id"])] = account
        if invalid:
            messagebox.showwarning(
                "ثبت گروهی پاس شدن",
                "برای جلوگیری از ثبت ناقص، عملیات گروهی انجام نشد. موارد زیر باید اصلاح شوند:\n\n" + "\n".join(invalid),
                parent=self.frame,
            )
            return
        # Before any confirmation or posting, check the combined required funds
        # for each bank account. Separate per-cheque checks are not sufficient
        # when several selected cheques draw on the same account.
        if not self.accounting_service or not self.financial_setup_service:
            messagebox.showwarning("ثبت گروهی پاس شدن", "سرویس حسابداری یا تنظیمات مالی در دسترس نیست.", parent=self.frame)
            return
        try:
            self.accounting_service.sync_financial_setup_accounts(bank_accounts, self.current_user_id)
            links = {str(item["financial_account_id"]): item
                     for item in self.accounting_service.list_financial_account_links()}
            requirements = {}
            for cheque in selected:
                cheque_id = str(cheque.get("id") or "")
                idem = "cheque-issued-pass:{}".format(cheque_id)
                existing_journal = self.accounting_service.find_journal_by_idempotency_key(idem)
                if existing_journal and str(existing_journal.get("status") or "") == "posted":
                    continue
                key = (str(cheque.get("financial_account_id") or ""),
                       str(cheque.get("currency_code") or "IRT").upper())
                requirements[key] = requirements.get(key, 0) + int(cheque.get("amount_minor") or 0)
            insufficient = []
            settings = self.financial_setup_service.get_settings() or {}
            base_currency = str(settings.get("base_currency") or "").upper()
            for (account_id, currency_code), required in requirements.items():
                account = next((item for item in bank_accounts
                                if str(item.get("id") or "") == account_id), None)
                link = links.get(account_id)
                if (not account or not link
                        or str(link.get("financial_account_kind") or "") != "bank"):
                    insufficient.append("حساب بانکی چک به دفترکل بانکی معتبر متصل نیست.")
                    continue
                ledger_account = self.accounting_service.get_account(link.get("ledger_account_id"))
                if (not ledger_account or not ledger_account.get("is_active")
                        or not ledger_account.get("is_postable")
                        or str(ledger_account.get("normal_side") or "") != "debit"
                        or not str(ledger_account.get("account_code") or "").startswith("112")):
                    insufficient.append("پیوند حساب بانکی «{}» در دفترکل معتبر نیست.".format(
                        account.get("title") or account.get("bank_name") or "بانک"))
                    continue
                if base_currency and currency_code != base_currency:
                    insufficient.append("واحد پول چک‌های حساب «{}» با واحد پول پایه یکسان نیست.".format(
                        account.get("title") or "بانک"))
                    continue
                balance = self.accounting_service.get_account_balance(link["ledger_account_id"], currency_code)
                available = int(balance.get("normal_balance_minor") or 0)
                if available < required:
                    usable = max(0, available)
                    insufficient.append(
                        "حساب «{}»: موجودی قابل استفاده {}، جمع مبلغ چک‌ها {}، کسری {}".format(
                            account.get("title") or account.get("bank_name") or "بانک",
                            _money(usable, currency_code), _money(required, currency_code),
                            _money(required - usable, currency_code),
                        )
                    )
            if insufficient:
                messagebox.showwarning(
                    "موجودی حساب برای پاس گروهی کافی نیست",
                    "هیچ‌یک از چک‌ها پاس نشدند. ابتدا موجودی حساب یا حساب‌های زیر را تأمین کنید و سپس دوباره اقدام کنید:\n\n"
                    + "\n".join(insufficient), parent=self.frame,
                )
                return
        except Exception as exc:
            messagebox.showerror(
                "کنترل موجودی حساب‌ها",
                "بررسی موجودی حساب‌ها انجام نشد؛ هیچ چکی پاس نشد.\n{}".format(exc),
                parent=self.frame,
            )
            return

        currencies = {}
        for item in selected:
            code = item.get("currency_code", "IRT")
            currencies[code] = currencies.get(code, 0) + int(item.get("amount_minor") or 0)
        total_summary = "، ".join(_money(amount, code) for code, amount in sorted(currencies.items()))
        if not ask_yes_no(
            "تأیید ثبت گروهی پاس شدن",
            "تعداد {} چک پرداختی با جمع مبلغ {} پاس‌شده ثبت می‌شوند.\nبرای هر چک یک سند حسابداری مستقل صادر و از حساب بانکی همان چک کسر می‌شود.\nادامه می‌دهید؟".format(
                to_persian_digits(len(selected)), total_summary,
            ), parent=self.frame,
        ):
            return
        top = tk.Toplevel(self.window)
        top.title("ثبت گروهی پاس شدن چک‌ها")
        top.transient(self.window)
        top.grab_set()
        top.configure(bg=self.colors["background"])
        body = tk.Frame(top, bg=self.colors["surface"],
                        highlightbackground=self.colors["border"], highlightthickness=1)
        body.pack(fill="both", expand=True, padx=12, pady=12)
        body.grid_columnconfigure(0, weight=1)
        tk.Label(
            body,
            text="{} چک انتخاب شده | جمع مبالغ {}".format(to_persian_digits(len(selected)), total_summary),
            bg=self.colors["surface"], fg=self.colors["navy"],
            font=(self.font_family, 9, "bold"), anchor="e", justify="right",
        ).grid(row=0, column=0, columnspan=2, sticky="ew", padx=7, pady=(8, 5))
        pass_date_var = tk.StringVar(value=format_jalali(date.today()))
        date_holder = tk.Frame(body, bg=self.colors["surface"])
        batch_pass_date_entry = ttk.Entry(date_holder, textvariable=pass_date_var, justify="right",
                                           font=(self.font_family, 9), width=18)
        bind_persian_input(batch_pass_date_entry, convert_digits=True, live=False)
        batch_pass_date_entry.pack(side="right", fill="x", expand=True)
        def choose_pass_date():
            JalaliCalendarPopup(top, pass_date_var.get(), lambda value: pass_date_var.set(value),
                                self.font_family, self.theme_name)
        build_kodkhoda_button(date_holder, "انتخاب تاریخ", choose_pass_date,
                              self.font_family, self.theme_name).pack(side="right", padx=4)
        self._label(body, "تاریخ پاس شدن شمسی").grid(row=1, column=1, sticky="e", padx=7, pady=6)
        date_holder.grid(row=1, column=0, sticky="ew", padx=7, pady=6)
        reference = ttk.Entry(body, justify="right", font=(self.font_family, 9))
        bind_persian_input(reference, convert_digits=True, live=False)
        self._label(body, "شماره پیگیری مشترک (اختیاری)").grid(row=2, column=1, sticky="e", padx=7, pady=6)
        reference.grid(row=2, column=0, sticky="ew", padx=7, pady=6, ipady=3)
        note = ttk.Entry(body, justify="right", font=(self.font_family, 9))
        bind_persian_input(note, convert_digits=True, live=False)
        self._label(body, "توضیحات مشترک").grid(row=3, column=1, sticky="e", padx=7, pady=6)
        note.grid(row=3, column=0, sticky="ew", padx=7, pady=6, ipady=3)
        tk.Label(
            body,
            text="هر چک با حساب بانکی صادرکنندهٔ خودش ثبت می‌شود؛ برای هر چک سند حسابداری جداگانه ایجاد می‌شود.",
            bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 8), anchor="e", justify="right", wraplength=640,
        ).grid(row=4, column=0, columnspan=2, sticky="ew", padx=7, pady=(6, 9))
        footer = tk.Frame(top, bg=self.colors["background"])
        footer.pack(fill="x", padx=12, pady=(0, 12))
        def submit_batch():
            try:
                iso_date = _parse_jalali_date(pass_date_var.get(), "تاریخ پاس شدن چک")
            except ValueError as exc:
                messagebox.showwarning("ثبت گروهی پاس شدن", str(exc), parent=top)
                return
            invalid_dates = []
            for cheque in selected:
                try:
                    issue_date = date.fromisoformat(str(cheque.get("issue_date") or ""))
                    if date.fromisoformat(iso_date) <= issue_date:
                        invalid_dates.append(str(cheque.get("cheque_number") or "—"))
                except ValueError:
                    invalid_dates.append(str(cheque.get("cheque_number") or "—"))
            invalid_due = []
            for cheque in selected:
                try:
                    due = date.fromisoformat(str(cheque.get("due_date") or ""))
                    if date.fromisoformat(iso_date) < due:
                        invalid_due.append(str(cheque.get("cheque_number") or "—"))
                    if date.today() < due:
                        invalid_due.append(str(cheque.get("cheque_number") or "—"))
                except ValueError:
                    invalid_due.append(str(cheque.get("cheque_number") or "—"))
            if invalid_due:
                messagebox.showwarning(
                    "ثبت گروهی پاس شدن",
                    "تاریخ عملیات برای چک‌های زیر به سررسید نرسیده یا قبل از سررسید است: {}".format(
                        "، ".join(invalid_due)), parent=top,
                )
                return
            if invalid_dates:
                messagebox.showwarning(
                    "ثبت گروهی پاس شدن",
                    "تاریخ پاس باید بعد از تاریخ صدور همهٔ چک‌ها باشد. موارد نامعتبر: {}".format(
                        "، ".join(invalid_dates)), parent=top,
                )
                return
            successes, failures = [], []
            for cheque in selected:
                try:
                    account = account_map[str(cheque["id"])]
                    journal = self._post_issued_pass_journal(
                        cheque, account, iso_date, reference.get().strip(), note.get().strip(),
                    )
                    self.service.record_issued_pass(
                        self.current_user_id, cheque["id"], iso_date, journal["id"],
                        reference.get().strip(), note.get().strip(),
                    )
                    successes.append(cheque.get("cheque_number") or str(cheque["id"]))
                except Exception as exc:
                    failures.append("{}: {}".format(cheque.get("cheque_number") or "—", exc))
            top.destroy()
            self.refresh()
            if failures:
                message = "پاس شدن {} چک با موفقیت ثبت شد.\nموارد ناموفق: {}\n\n{}".format(
                    to_persian_digits(len(successes)), to_persian_digits(len(failures)), "\n".join(failures),
                )
                messagebox.showwarning("نتیجه ثبت گروهی", message, parent=self.frame)
            else:
                messagebox.showinfo(
                    "نتیجه ثبت گروهی", "پاس شدن هر {} چک با سند حسابداری مستقل ثبت شد.".format(
                        to_persian_digits(len(successes))), parent=self.frame,
                )
        build_kodkhoda_button(footer, "انصراف", top.destroy,
                              self.font_family, self.theme_name).pack(side="right", padx=4)
        build_kodkhoda_button(footer, "تأیید و ثبت همه", submit_batch,
                              self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        top.update_idletasks()
        width, height = max(640, top.winfo_reqwidth()), max(330, top.winfo_reqheight())
        screen_w, screen_h = top.winfo_screenwidth(), top.winfo_screenheight()
        top.geometry("{}x{}+{}+{}".format(
            width, height, max(0, (screen_w-width)//2), max(0, (screen_h-height)//2)))

    def deposit_selected(self):
        if not self.can_create:
            return
        cheque = self._selected_cheque()
        if not cheque:
            return
        if cheque["direction"] != "received" or cheque["status"] != "received":
            messagebox.showwarning("گذاشتن چک به حساب بانکی", "فقط چک دریافتیِ هنوز برگشت‌نخورده و در اختیار فروشگاه قابل ارائه به بانک است.", parent=self.frame)
            return
        if not self._require_due_date(cheque):
            return
        def submit(account, iso_date, note):
            if not self._require_due_date(cheque, iso_date):
                return
            self.service.start_bank_deposit(self.current_user_id, cheque["id"], account["id"], iso_date, note)
            self.refresh()
            messagebox.showinfo("گذاشتن چک به حساب بانکی", "چک در وضعیت «در جریان وصول» ثبت شد. تا زمان تأیید دستی وصول، موجودی حساب بانکی افزایش نمی‌یابد.", parent=self.frame)
        self._open_action_dialog("گذاشتن چک به حساب بانکی", "bank", "حساب بانکی مقصد", submit)

    def confirm_bank_selected(self):
        if not self.can_create:
            return
        cheque = self._selected_cheque()
        if not cheque or cheque["status"] != "in_clearing":
            messagebox.showwarning("تأیید وصول بانکی", "ابتدا چکی را انتخاب کنید که در جریان وصول بانکی باشد.", parent=self.frame)
            return
        if not self._require_due_date(cheque):
            return
        deposit = self.service.get_active_deposit_for_cheque(cheque["id"])
        if not deposit:
            messagebox.showwarning("تأیید وصول بانکی", "سابقه فعال خواباندن این چک به بانک پیدا نشد.", parent=self.frame)
            return
        account = next((a for a in self.financial_setup_service.get_accounts(active_only=True)
                        if str(a.get("id")) == str(deposit["bank_account_id"])), None)
        if not account:
            messagebox.showwarning("تأیید وصول بانکی", "حساب بانکی مقصد غیرفعال یا حذف شده است.", parent=self.frame)
            return
        if not ask_yes_no("تأیید وصول بانکی", "آیا از پاس‌شدن واقعی این چک مطمئنید؟\n\nفقط با تأیید شما، مبلغ به حساب «{}» افزوده می‌شود.".format(account.get("title") or "بانک"), parent=self.frame):
            return
        def submit(_account, iso_date, note):
            if not self._require_due_date(cheque, iso_date):
                return
            # The stable idempotency key means a retry after a partial failure cannot post twice.
            journal = self._post_cheque_settlement_journal(cheque, account, iso_date, "bank")
            self.service.confirm_bank_collection(self.current_user_id, deposit["id"], iso_date, journal["id"], note)
            self.refresh()
            messagebox.showinfo("تأیید وصول بانکی", "وصول چک تأیید شد و مبلغ به حساب «{}» افزوده شد.".format(account.get("title") or "بانک"), parent=self.frame)
        self._open_action_dialog("تأیید وصول بانکی", "bank", "حساب بانکی مقصد (حساب ثبت‌شده هنگام خواباندن چک)", submit, account_override=account)

    def edit_selected(self):
        if not self.can_create:
            return
        cheque = self._selected_cheque()
        if cheque:
            self.open_create_dialog(cheque["id"])

    def show_returned(self):
        self.direction_filter.set("همه")
        self.status_filter.set(STATUS_TITLES["returned"])
        self._sync_status_filter_values()
        self.status_filter.set(STATUS_TITLES["returned"])
        self.refresh()

    def open_create_dialog(self, cheque_id=None):
        if not self.can_create:
            return
        existing = self.service.get(cheque_id) if cheque_id else None
        if cheque_id and not existing:
            messagebox.showwarning("اصلاح چک", "چک موردنظر پیدا نشد.", parent=self.frame)
            return
        editing = bool(existing)
        top = tk.Toplevel(self.window)
        top.title("اصلاح اطلاعات چک" if editing else "ثبت چک جدید")
        top.transient(self.window)
        top.grab_set()
        # Keep the action footer visible on compact/legacy displays while
        # retaining enough width for the two-column RTL form on normal screens.
        screen_w, screen_h = top.winfo_screenwidth(), top.winfo_screenheight()
        dialog_w = min(980, max(680, screen_w - 40))
        dialog_h = min(680, max(400, screen_h - 60))
        pos_x = max(0, (screen_w - dialog_w) // 2)
        pos_y = max(0, (screen_h - dialog_h) // 2)
        top.geometry("{}x{}+{}+{}".format(dialog_w, dialog_h, pos_x, pos_y))
        top.minsize(min(680, dialog_w), min(400, dialog_h))
        top.resizable(True, True)
        bg = self.colors["background"]
        surface = self.colors["surface"]
        tk.Label(top, text="اصلاح اطلاعات چک" if editing else "ثبت چک دریافتی یا پرداختی", bg=bg, fg=self.colors["text"],
                 font=(self.font_family, 12, "bold"), anchor="e", justify="right").pack(fill="x", padx=14, pady=(12, 5))
        tk.Label(top, text="چک تا زمان ثبت وصول واقعی، وجه نقد محسوب نمی‌شود.", bg=bg,
                 fg=self.colors.get("warning", "#B7791F"), font=(self.font_family, 8, "bold"), anchor="e", justify="right").pack(fill="x", padx=14, pady=(0, 7))
        form = tk.Frame(top, bg=surface, highlightbackground=self.colors["border"], highlightthickness=1)
        form.pack(fill="both", expand=True, padx=12, pady=6)
        for col in range(4):
            form.grid_columnconfigure(col, weight=1 if col in (0, 2) else 0)

        direction = self._combo(form, ("چک دریافتی", "چک پرداختی"), 18)
        direction.set("چک دریافتی" if not existing or existing["direction"] == "received" else "چک پرداختی")
        number = ttk.Entry(form, justify="center", font=(self.font_family, 9))
        bind_persian_input(number, convert_digits=True, live=False)
        bank = self._combo(form, IRANIAN_BANKS, 34)
        branch = ttk.Entry(form, justify="right", font=(self.font_family, 9))
        bind_persian_input(branch, convert_digits=True, live=False)
        selected_party = {"record": ({"id": existing.get("party_id", ""),
                                       "display_name": existing.get("party_name_snapshot", "")}
                                      if existing else None)}
        party_var = tk.StringVar(value=(_persian_display_text(existing.get("party_name_snapshot", "")) if existing else ""))
        party_holder = tk.Frame(form, bg=surface)
        party = ttk.Entry(party_holder, textvariable=party_var, justify="right", font=(self.font_family, 9))
        bind_persian_input(party, convert_digits=True, live=False)
        if self.party_service is not None:
            party.configure(state="readonly")
            def choose_party():
                def on_party_selected(record):
                    selected_party["record"] = dict(record)
                    party_var.set(str(record.get("display_name") or "طرف حساب"))
                open_party_picker(
                    top, self.party_service, on_party_selected, role=None,
                    font_family=self.font_family, theme_name=self.theme_name,
                    actor_user_id=self.current_user_id, permissions=self.permissions,
                )
            build_kodkhoda_button(
                party_holder, "انتخاب طرف حساب", choose_party, self.font_family, self.theme_name, width=16,
            ).pack(side="right", padx=(4, 0))
        party.pack(side="right", fill="x", expand=True, padx=3)
        amount = ttk.Entry(form, justify="right", font=(self.font_family, 9))
        # Keep the cheque amount readable while typing, matching other monetary forms.
        bind_grouped_amount_entry(amount)
        self.cheque_amount_entry = amount
        sayadi = ttk.Entry(form, justify="center", font=(self.font_family, 9))
        bind_persian_input(sayadi, convert_digits=True, live=False)
        issue_holder = tk.Frame(form, bg=surface)
        issue = ttk.Entry(issue_holder, justify="center", font=(self.font_family, 9), width=14)
        bind_persian_input(issue, convert_digits=True, live=False)
        issue.pack(side="right", fill="x", expand=True)
        due_holder = tk.Frame(form, bg=surface)
        due = ttk.Entry(due_holder, justify="center", font=(self.font_family, 9), width=14)
        bind_persian_input(due, convert_digits=True, live=False)
        due.pack(side="right", fill="x", expand=True)
        def add_calendar(holder, entry):
            def choose():
                JalaliCalendarPopup(top, entry.get(), lambda value: (entry.delete(0, "end"), entry.insert(0, value)),
                                    self.font_family, self.theme_name)
            build_kodkhoda_button(holder, "انتخاب", choose, self.font_family, self.theme_name).pack(side="right", padx=3)
        add_calendar(issue_holder, issue)
        add_calendar(due_holder, due)
        description = ttk.Entry(form, justify="right", font=(self.font_family, 9))
        edit_reason = ttk.Entry(form, justify="right", font=(self.font_family, 9))
        bind_persian_input(description, convert_digits=True, live=False)
        bind_persian_input(edit_reason, convert_digits=True, live=False)
        currency = self._combo(form, ("تومان", "ریال"), 12)
        currency.set("تومان")

        active_accounts = []
        if self.financial_setup_service:
            active_accounts = self.financial_setup_service.get_accounts(active_only=True)
        # The account attached to an issued cheque must be one of the user's
        # active BANK accounts. A text value in the cheque's "bank name" field
        # is not an accounting account and must never satisfy this requirement.
        issuer_bank_accounts = [item for item in active_accounts
                                if str(item.get("account_kind") or "") == "bank"]
        account_by_id = {str(item.get("id") or ""): item for item in issuer_bank_accounts
                         if str(item.get("id") or "")}
        account_labels = {"— انتخاب حساب بانکی —": ""}
        account_label_by_id = {}
        for account_record in issuer_bank_accounts:
            label = str(account_record.get("title") or "حساب بانکی")
            if account_record.get("bank_name"):
                label = "{} — {}".format(label, account_record["bank_name"])
            if account_record.get("account_number"):
                label = "{} — شماره حساب {}".format(label, to_persian_digits(account_record.get("account_number")))
            label = to_persian_digits(normalize_persian_display(label))
            account_id = str(account_record.get("id") or "")
            # Different accounts can share a title and bank (for example two
            # National Bank accounts). Never let a display-label collision map
            # the cheque to the wrong financial account.
            if label in account_labels:
                suffix = account_id[-6:] if account_id else "حساب دوم"
                label = "{} — {}".format(label, to_persian_digits(suffix))
                duplicate_index = 2
                while label in account_labels:
                    label = "{} — {}".format(
                        to_persian_digits(normalize_persian_display(account_record.get("title") or "حساب بانکی")),
                        to_persian_digits(str(duplicate_index)),
                    )
                    duplicate_index += 1
            account_labels[label] = account_id
            account_label_by_id[account_id] = label
        account = self._combo(form, tuple(account_labels), 30)
        selected_account_label = account_label_by_id.get(
            str((existing or {}).get("financial_account_id") or ""), "— انتخاب حساب بانکی —"
        )
        account.set(selected_account_label)
        account_caption = self._label(
            form, "حساب بانکی صادرکننده *" if direction.get() == "چک پرداختی"
            else "حساب بانکی مرتبط (اختیاری)"
        )
        account_caption.grid(row=4, column=1, sticky="e", padx=5, pady=6)
        account.grid(row=4, column=0, sticky="ew", padx=5, pady=6, ipady=3)

        def sync_issuer_bank_from_account(*_args):
            if direction.get() != "چک پرداختی":
                return
            selected_id = account_labels.get(account.get(), "")
            selected_record = account_by_id.get(str(selected_id))
            if not selected_record:
                return
            bank_name = str(selected_record.get("bank_name") or "").strip()
            if bank_name and bank_name in IRANIAN_BANKS:
                bank.set(bank_name)
            branch_name = str(selected_record.get("branch_name") or "").strip()
            if branch_name:
                branch.delete(0, "end")
                branch.insert(0, to_persian_digits(normalize_persian_display(branch_name)))

        account.bind("<<ComboboxSelected>>", sync_issuer_bank_from_account, add="+")

        def update_account_caption(*_args):
            if direction.get() == "چک پرداختی":
                account_caption.configure(text="حساب بانکی صادرکننده *")
            else:
                account_caption.configure(text="حساب بانکی مرتبط (اختیاری)")
        direction.bind("<<ComboboxSelected>>", update_account_caption, add="+")

        def place_pair(row, pair, title, widget):
            label_col = 3 - pair * 2
            entry_col = label_col - 1
            self._label(form, title).grid(row=row, column=label_col, sticky="e", padx=5, pady=6)
            widget.grid(row=row, column=entry_col, sticky="ew", padx=5, pady=6, ipady=3)

        place_pair(0, 0, "نوع چک", direction)
        place_pair(0, 1, "شماره چک", number)
        place_pair(1, 0, "نام بانک", bank)
        place_pair(1, 1, "شعبه", branch)
        # Separate full-width party selector: its action button cannot be clipped.
        self._label(form, "طرف حساب").grid(row=2, column=3, sticky="e", padx=5, pady=6)
        party_holder.grid(row=2, column=0, columnspan=3, sticky="ew", padx=5, pady=6, ipady=3)
        place_pair(3, 0, "مبلغ", amount)
        place_pair(3, 1, "واحد پول", currency)
        place_pair(4, 0, "شناسه صیادی (اختیاری)", sayadi)
        place_pair(5, 0, "تاریخ صدور شمسی", issue_holder)
        place_pair(5, 1, "تاریخ سررسید شمسی", due_holder)
        self._label(form, "شرح").grid(row=6, column=3, sticky="e", padx=5, pady=6)
        description.grid(row=6, column=0, columnspan=3, sticky="ew", padx=5, pady=6, ipady=3)
        if editing:
            self._label(form, "علت اصلاح").grid(row=7, column=3, sticky="e", padx=5, pady=6)
            edit_reason.grid(row=7, column=0, columnspan=3, sticky="ew", padx=5, pady=6, ipady=3)
        if existing:
            number.insert(0, to_persian_digits(normalize_persian_display(existing["cheque_number"])))
            bank.set(_persian_display_text(existing["bank_name"]))
            branch.insert(0, to_persian_digits(normalize_persian_display(existing.get("branch_name", ""))))
            amount.insert(0, format_decimal_persian(existing["amount_minor"]))
            sayadi.insert(0, to_persian_digits(normalize_persian_display(existing.get("sayadi_id", ""))))
            issue.insert(0, format_jalali(date.fromisoformat(existing["issue_date"])))
            due.insert(0, format_jalali(date.fromisoformat(existing["due_date"])))
            description.insert(0, _persian_display_text(existing.get("description", "")))
            currency.set("تومان" if existing["currency_code"] == "IRT" else "ریال")
        else:
            issue.insert(0, format_jalali(date.today()))
            due.insert(0, format_jalali(date.today()))
        footer = tk.Frame(top, bg=bg)
        footer.pack(fill="x", padx=12, pady=(2, 12))

        def save():
            try:
                amount_minor = _parse_amount(amount.get())
                issue_iso = _parse_jalali_date(issue.get(), "تاریخ صدور")
                due_iso = _parse_jalali_date(due.get(), "تاریخ سررسید")
                direction_code = "received" if direction.get() == "چک دریافتی" else "issued"
                selected_account_id = str(account_labels.get(account.get(), "") or "")
                selected_account_record = account_by_id.get(selected_account_id)
                if direction_code == "issued":
                    if not selected_account_record or selected_account_record.get("account_kind") != "bank":
                        raise ValueError(
                            "برای صدور چک، ابتدا یک حساب بانکی فعال را از فهرست «حساب بانکی صادرکننده» انتخاب کنید. "
                            "انتخاب نام بانک روی برگه به‌تنهایی کافی نیست."
                        )
                    bank_name_for_cheque = str(selected_account_record.get("bank_name") or "").strip()
                    if not bank_name_for_cheque:
                        raise ValueError("بانک حساب انتخاب‌شده مشخص نیست؛ اطلاعات حساب بانکی را تکمیل کنید.")
                    branch_name_for_cheque = str(selected_account_record.get("branch_name") or branch.get()).strip()
                else:
                    bank_name_for_cheque = bank.get().strip()
                    branch_name_for_cheque = branch.get().strip()
                data = {
                    "direction": direction_code,
                    "cheque_number": number.get().strip(), "bank_name": bank_name_for_cheque,
                    "branch_name": branch_name_for_cheque, "sayadi_id": sayadi.get().strip(),
                    "party_id": str((selected_party["record"] or {}).get("id") or ""),
                    "party_name": (str((selected_party["record"] or {}).get("display_name") or "")
                                   if self.party_service is not None else party.get().strip()),
                    "financial_account_id": selected_account_id,
                    "amount_minor": amount_minor, "currency_code": "IRT" if currency.get() == "تومان" else "IRR",
                    "issue_date": issue_iso, "due_date": due_iso, "description": description.get().strip(),
                }
                if self.party_service is not None and not selected_party["record"]:
                    raise ValueError("طرف حساب را از فهرست اشخاص انتخاب کنید.")
                if editing:
                    self.service.update_cheque(self.current_user_id, existing["id"], data, edit_reason.get().strip())
                else:
                    self.service.create(self.current_user_id, data)
                self.refresh()
                top.destroy()
                messagebox.showinfo(
                    "اصلاح چک" if editing else "ثبت چک",
                    "اطلاعات چک اصلاح شد و سابقهٔ تغییر هم ثبت شد." if editing else
                    "چک در دفتر چک ثبت شد. هیچ مبلغی به صندوق یا دفترکل اضافه نشده است.", parent=self.frame,
                )
            except (ValueError, ChequeValidationError) as exc:
                messagebox.showwarning("بررسی اطلاعات چک", str(exc), parent=top)
            except Exception as exc:
                messagebox.showerror("ثبت چک", "ثبت چک انجام نشد.\n{}".format(exc), parent=top)

        build_kodkhoda_button(footer, "انصراف", top.destroy, self.font_family, self.theme_name).pack(side="right", padx=4)
        build_kodkhoda_button(footer, "ذخیره اصلاحات" if editing else "ثبت چک", save, self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)


    def dispose(self):
        """Cancel short delayed actions owned by this cheque page on navigation."""
        jobs = tuple(getattr(self, "_pending_action_jobs", ()))
        self._pending_action_jobs = set()
        for job in jobs:
            try:
                self.frame.after_cancel(job)
            except tk.TclError:
                pass
