"""گزارش تراز کل و تراز سود و زیان بر پایهٔ اسناد قطعی دفترکل."""
import tkinter as tk
import zipfile
import tempfile
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from rasme_kasebi_persian.ui.date_field import build_jalali_date_input
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, build_kodkhoda_header, build_kodkhoda_section,
    build_rtl_field_caption, build_rtl_caption_button,
    configure_kodkhoda_treeview, configure_kodkhoda_tree_rows, insert_kodkhoda_row,
)
from rasme_kasebi_persian.ui.party_ledger_screen import parse_jalali_date, side_label
from rasme_shared_core.financial_setup import CURRENCY_TITLES, format_decimal_persian
from rasme_shared_core.persian_text import normalize_persian_display, rtl_money_text
from rasme_shared_core.print_footer import FOOTER_TEXT
from rasme_kasebi_persian.ui.localized_excel import write_xlsx

ACCOUNT_TYPE_TITLES = {
    "asset": "دارایی", "liability": "بدهی", "equity": "سرمایه", "revenue": "درآمد", "expense": "هزینه",
}

REPORT_KINDS = {
    "trial": {
        "page": "گزارش تراز کل", "section": "تراز آزمایشی حساب‌ها",
        "columns": (
            ("balance", "مانده", 260), ("credit", "گردش بستانکار", 140), ("debit", "گردش بدهکار", 140),
            ("type", "نوع حساب", 90), ("name", "نام حساب", 260), ("code", "کد حساب", 80),
        ),
    },
    "pnl": {
        "page": "گزارش تراز سود و زیان", "section": "صورت سود و زیان",
        "columns": (("amount", "مبلغ", 235), ("name", "شرح", 320), ("code", "کد حساب", 90)),
    },
}


def build_trial_rows(accounts):
    """ردیف‌های تراز کل و جمع‌ها را از خروجی trial_balance می‌سازد."""
    rows, debit_total, credit_total = [], 0, 0
    for item in accounts:
        debit, credit = int(item["debit_minor"]), int(item["credit_minor"])
        debit_total += debit
        credit_total += credit
        net = debit - credit
        rows.append({
            "code": str(item["account_code"]), "name": item["account_name"],
            "type": ACCOUNT_TYPE_TITLES.get(item["account_type"], "-"),
            "debit": debit, "credit": credit, "net": net,
        })
    return rows, debit_total, credit_total


def build_pnl_rows(accounts):
    """درآمدها و هزینه‌ها را جدا می‌کند و سود یا زیان خالص را برمی‌گرداند."""
    revenues, expenses = [], []
    for item in accounts:
        debit, credit = int(item["debit_minor"]), int(item["credit_minor"])
        if item["account_type"] == "revenue":
            revenues.append((str(item["account_code"]), item["account_name"], credit - debit))
        elif item["account_type"] == "expense":
            expenses.append((str(item["account_code"]), item["account_name"], debit - credit))
    revenue_total = sum(amount for _c, _n, amount in revenues)
    expense_total = sum(amount for _c, _n, amount in expenses)
    return revenues, expenses, revenue_total, expense_total, revenue_total - expense_total


def ledger_report_print_payload(columns, exported_rows):
    """Map displayed row values back to semantic keys before RTL print ordering.

    The tree/export values are stored in the declared logical source order. The
    print header order is reversed for the HTML RTL table, so every value must
    remain attached to its original key instead of reversing the values tuple.
    """
    source_columns = tuple(columns)
    print_columns = tuple(reversed(source_columns))
    headers = tuple((key, title) for key, title, _width in print_columns)
    rows = [
        {key: value for (key, _title, _width), value in zip(source_columns, values)}
        for values in (exported_rows or ())
    ]
    return headers, rows


class LedgerReportFrame(object):
    def __init__(self, parent, kind, accounting_service, financial_setup_service,
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی", on_close=None):
        self.kind_key = kind
        self.kind = REPORT_KINDS[kind]
        self.accounting_service = accounting_service
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_close = on_close
        self.root = parent.winfo_toplevel()
        settings = financial_setup_service.get_settings() or {}
        self.currency_code = str(settings.get("base_currency") or "IRT")
        self.currency_title = CURRENCY_TITLES.get(self.currency_code, self.currency_code)
        self.export_rows = []
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        build_kodkhoda_header(self.frame, self.kind["page"], font_family, theme_name, height=72)
        self._build_filters()
        section = build_kodkhoda_section(self.frame, self.kind["section"], font_family, theme_name, padx=8, pady=4)
        section.pack_configure(fill="both", expand=True)
        self.tree = self._table(section.content)
        self.summary_var = tk.StringVar(value="")
        tk.Label(self.frame, textvariable=self.summary_var, font=(font_family, 10, "bold"), anchor="e",
                 bg=self.colors["background"], fg=self.colors["navy"]).pack(fill="x", padx=12, pady=(2, 0))
        tk.Label(self.frame, text=FOOTER_TEXT + " | فقط اسناد قطعی دفترکل در این گزارش حساب می‌شود.",
                 font=(font_family, 8), anchor="e", bg=self.colors["background"],
                 fg=self.colors["muted"]).pack(fill="x", padx=12, pady=(0, 4))
        self.reload()

    def _build_filters(self):
        bar = tk.Frame(self.frame, bg=self.colors["background"])
        bar.pack(fill="x", padx=8, pady=(6, 2))
        self.from_var = tk.StringVar()
        self.to_var = tk.StringVar()
        self.zero_var = tk.BooleanVar(value=False)
        for caption, variable in (("از تاریخ (اختیاری)", self.from_var), ("تا تاریخ (اختیاری)", self.to_var)):
            holder = tk.Frame(bar, bg=self.colors["background"])
            holder.pack(side="right", padx=(0, 10))
            build_rtl_field_caption(holder, caption, self.font_family, 9, self.colors["background"],
                                    self.colors["text"], bold=True).pack(anchor="e")
            build_jalali_date_input(holder, variable, self.font_family, self.theme_name,
                                    width=12, clearable=True).pack(anchor="e")
        if self.kind_key == "trial":
            zero_row, _zero_check, _zero_label = build_rtl_checkbox(
                bar, "نمایش حساب‌های بدون گردش", self.zero_var, self.font_family,
                bg=self.colors["background"], fg=self.colors["text"],
                selectcolor=self.colors["surface"], command=self.reload, font_size=9,
            )
            zero_row.pack(side="right", padx=(0, 10), pady=(14, 0))
        actions = tk.Frame(bar, bg=self.colors["background"])
        actions.pack(side="left", pady=(14, 0))
        build_rtl_caption_button(actions, "اعمال", self.reload, self.font_family, 9,
                                 bg=self.colors["accent"]).pack(side="left", padx=(0, 6))
        build_rtl_caption_button(actions, "چاپ / ذخیره PDF", self.print_report, self.font_family, 9,
                                 bg=self.colors["accent"]).pack(side="left", padx=(0, 6))
        build_rtl_caption_button(actions, "Excel", self.export_excel, self.font_family, 9,
                                 bg=self.colors["accent"]).pack(side="left", padx=(0, 6))
        if self.on_close is not None:
            build_rtl_caption_button(actions, "بازگشت", self.on_close, self.font_family, 9,
                                     bg="#6B7280", hover_bg="#7B8492", active_bg="#4B5563").pack(side="left")

    def _table(self, parent):
        columns = self.kind["columns"]
        style_name, _ = configure_kodkhoda_treeview(self.root, self.font_family, self.theme_name,
                                                    style_prefix="LedgerReport" + self.kind_key)
        host = tk.Frame(parent, bg=self.colors["surface"])
        host.pack(fill="both", expand=True, padx=1, pady=1)
        keys = tuple(key for key, _t, _w in columns)
        tree = ttk.Treeview(host, columns=keys, displaycolumns=keys, show="headings", style=style_name, height=14)
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        tree.tag_configure("heading", font=(self.font_family, 9, "bold"), background=self.colors["accent_soft"])
        tree.tag_configure("total", font=(self.font_family, 9, "bold"))
        for key, title, width in columns:
            tree.heading(key, text=title, anchor="e")
            minimum = (220 if self.kind_key == "trial" and key == "balance" else
                       210 if self.kind_key == "pnl" and key == "amount" else 60)
            tree.column(key, width=width, minwidth=minimum, anchor="e", stretch=True)
        scrollbar = ttk.Scrollbar(host, orient="vertical", command=tree.yview)
        scrollbar.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        tree.configure(yscrollcommand=scrollbar.set)
        return tree

    def _money(self, value):
        return format_decimal_persian(int(value or 0))

    def _read_dates(self):
        try:
            start, end = parse_jalali_date(self.from_var.get()), parse_jalali_date(self.to_var.get())
        except ValueError as exc:
            messagebox.showwarning(self.kind["page"], str(exc), parent=self.frame)
            return None
        if start and end and start > end:
            messagebox.showwarning(self.kind["page"], "تاریخ شروع نباید بعد از تاریخ پایان باشد.", parent=self.frame)
            return None
        return (start.isoformat() if start else None, end.isoformat() if end else None)

    def reload(self):
        dates = self._read_dates()
        if dates is None:
            return
        try:
            accounts = self.accounting_service.trial_balance(
                self.currency_code, start_date=dates[0], end_date=dates[1],
                include_zero=bool(self.zero_var.get()) and self.kind_key == "trial")
        except Exception as exc:
            messagebox.showerror(self.kind["page"], str(exc), parent=self.frame)
            return
        self.tree.delete(*self.tree.get_children())
        self.export_rows = []
        if self.kind_key == "trial":
            self._fill_trial(accounts)
        else:
            self._fill_pnl(accounts)

    def _add(self, values, tag=""):
        insert_kodkhoda_row(self.tree, "", "end", values=values, tags=(tag,) if tag else ())
        self.export_rows.append(tuple(values))

    def _fill_trial(self, accounts):
        rows, debit_total, credit_total = build_trial_rows(accounts)
        for row in rows:
            self._add(("{} {}".format(self._money(abs(row["net"])), side_label(row["net"])),
                       self._money(row["credit"]), self._money(row["debit"]), row["type"],
                       normalize_persian_display(row["name"]), normalize_persian_display(row["code"])))
        self._add(("", self._money(credit_total), self._money(debit_total), "", "جمع کل", ""), "total")
        difference = debit_total - credit_total
        verdict = "تراز است" if difference == 0 else "اختلاف تراز {}".format(
            rtl_money_text(self._money(abs(difference)), self.currency_title))
        self.summary_var.set("{} | تعداد حساب‌ها {}".format(verdict, format_decimal_persian(len(rows))))

    def _fill_pnl(self, accounts):
        revenues, expenses, revenue_total, expense_total, net = build_pnl_rows(accounts)
        self._add(("", "درآمدها", ""), "heading")
        for code, name, amount in revenues:
            self._add((self._money(amount), normalize_persian_display(name), normalize_persian_display(code)))
        self._add((self._money(revenue_total), "جمع درآمدها", ""), "total")
        self._add(("", "هزینه‌ها", ""), "heading")
        for code, name, amount in expenses:
            self._add((self._money(amount), normalize_persian_display(name), normalize_persian_display(code)))
        self._add((self._money(expense_total), "جمع هزینه‌ها", ""), "total")
        title = "سود خالص" if net >= 0 else "زیان خالص"
        self._add((self._money(abs(net)), title, ""), "total")
        self.summary_var.set("{} {}".format(title, rtl_money_text(self._money(abs(net)), self.currency_title)))

    def print_report(self):
        """Save the currently displayed financial report as an actual PDF."""
        from rasme_kasebi_persian.ui.operational_reports import build_operational_report_html
        from rasme_kasebi_persian.ui.report_output_utils import save_html_report_as_pdf
        headers, rows = ledger_report_print_payload(self.kind["columns"], self.export_rows)
        filter_summary = "از تاریخ {} | تا تاریخ {} | واحد پول {}".format(
            self.from_var.get() or "از ابتدا", self.to_var.get() or "تا امروز", self.currency_title,
        )
        if self.kind_key == "trial":
            filter_summary += " | نمایش حساب‌های بدون گردش: {}".format("بله" if self.zero_var.get() else "خیر")
        document = build_operational_report_html(
            self.kind["page"], headers, rows, self.theme_name,
            filter_summary=filter_summary,
        )
        suggested_name = "{}_{}.pdf".format(self.kind["page"], self.kind_key)
        try:
            return save_html_report_as_pdf(
                self.frame, self.kind["page"], document, suggested_filename=suggested_name,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            messagebox.showerror(
                self.kind["page"], "ساخت فایل PDF ناموفق بود.\n\nجزئیات: {}".format(str(exc)[:500]),
                parent=self.frame,
            )
            return False

    def export_excel(self):
        if not self.export_rows:
            messagebox.showinfo(self.kind["page"], "ردیفی برای خروجی پیدا نشد.", parent=self.frame)
            return
        path = filedialog.asksaveasfilename(parent=self.frame, defaultextension=".xlsx",
                                            filetypes=(("فایل اکسل", "*.xlsx"),), initialfile=self.kind["page"] + ".xlsx")
        if not path:
            return
        headers = tuple(title for _k, title, _w in reversed(self.kind["columns"]))
        export_rows = [tuple(reversed(row)) for row in self.export_rows]
        footer = "{} | واحد پول: {} | {}".format(FOOTER_TEXT, self.currency_title, self.summary_var.get())
        try:
            write_xlsx(path, self.kind["page"], headers, export_rows, self.colors, footer_text=footer)
            with zipfile.ZipFile(path, "r") as workbook:
                bad = workbook.testzip()
                if bad:
                    raise ValueError("ساختار فایل اکسل ناقص است: {}".format(bad))
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            messagebox.showerror(self.kind["page"], "فایل اکسل ساخته نشد.\n{}".format(exc), parent=self.frame)
            return
        messagebox.showinfo(self.kind["page"], "فایل اکسل ذخیره شد.", parent=self.frame)
