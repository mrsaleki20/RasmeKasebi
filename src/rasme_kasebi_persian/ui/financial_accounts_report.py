"""Kodkhoda-style bank/cashbox report wired to the real financial database."""
import csv
import tempfile
import zipfile
from datetime import date
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter as tk

from rasme_kasebi_persian.core.jalali import format_jalali
from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.persian_input import bind_grouped_amount_entry
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_field,
    build_kodkhoda_header, build_kodkhoda_section,
    configure_kodkhoda_treeview, configure_kodkhoda_tree_rows, insert_kodkhoda_row,
    theme_colors, configure_rtl_combobox, bind_mousewheel_scrolling,
    build_rtl_field_caption,
)
from rasme_shared_core.financial_setup import CURRENCY_TITLES, format_decimal_persian
from rasme_kasebi_persian.ui.localized_excel import write_xlsx
from rasme_shared_core.print_footer import FOOTER_TEXT
from rasme_shared_core.persian_text import normalize_persian_display, rtl_money_text, rtl_text_run, rtl_plain_paren_text, to_standard_digits, to_persian_digits
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen
from rasme_kasebi_persian.ui.responsive_treeview import make_treeview_responsive
from rasme_kasebi_persian.ui.report_layout import record_audit_display


def _csv_rtl_text(value):
    """Add an RTL run marker only when the CSV field has visible content."""
    return rtl_text_run(value) if str(value or "").strip() else ""


class FinancialAccountsReportFrame(object):
    """A real, filterable report of cashboxes, bank accounts and opening balances."""

    VISUAL_COLUMNS = ("date", "balance", "number", "bank", "kind", "title", "rowno")
    HEADINGS = {
        "date": "تاریخ مانده افتتاحیه", "balance": "مانده افتتاحیه",
        "number": "شماره حساب / شبا / کد صندوق", "bank": "بانک",
        "kind": "نوع حساب", "title": "عنوان حساب", "rowno": "ردیف",
    }
    WIDTHS = {
        # Compact defaults fit common laptop widths; columns may stretch with the window.
        "date": 105, "balance": 120, "number": 175, "bank": 105,
        "kind": 85, "title": 165, "rowno": 46,
    }

    def __init__(self, parent, service, font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", on_close=None, accounting_service=None):
        self.parent = parent
        self.window = parent.winfo_toplevel()
        self.service = service
        self.accounting_service = accounting_service
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_close = on_close
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._rows = []
        self._filtered_rows = []
        self._photos = []
        self._build()
        self.refresh()

    def _build(self):
        colors = self.colors
        self.header = build_kodkhoda_header(
            self.frame, "فهرست صندوق‌ها و حساب‌های بانکی",
            self.font_family, self.theme_name, height=UI_METRICS["form_header_height"],
        )
        self._build_filters()
        self._build_table()
        self._build_summary()
        self._build_footer()

    def _build_filters(self):
        self.filter_section = build_kodkhoda_section(
            self.frame, "فیلترهای جست‌وجو", self.font_family, self.theme_name,
            padx=6, pady=2,
        )
        body = self.filter_section.content
        body.grid_columnconfigure(0, weight=2)
        body.grid_columnconfigure(1, weight=2)
        body.grid_columnconfigure(2, weight=2)
        body.grid_columnconfigure(3, weight=2)
        self.title_filter_var = tk.StringVar()
        self.kind_filter_var = tk.StringVar(value="همه")
        self.bank_filter_var = tk.StringVar(value="همه")

        self.title_filter = ttk.Entry(body, textvariable=self.title_filter_var,
                                      justify="right", font=(self.font_family, 9))
        self.title_filter.grid(row=0, column=0, sticky="ew", padx=3, pady=3, ipady=2)
        build_rtl_field_caption(
            body, "عنوان حساب", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=1, sticky="e", padx=3, pady=3)
        self.kind_filter = ttk.Combobox(body, textvariable=self.kind_filter_var,
                                        values=("همه", "صندوق", "حساب بانکی"),
                                        state="readonly", justify="right",
                                        font=(self.font_family, 8))
        self.kind_filter.grid(row=0, column=2, sticky="ew", padx=5, pady=6, ipady=3)
        configure_rtl_combobox(
            self.kind_filter, self.font_family, 8, self.theme_name, self.colors
        )
        build_rtl_field_caption(
            body, "نوع حساب", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=3, sticky="e", padx=3, pady=3)

        self.bank_filter = ttk.Combobox(body, textvariable=self.bank_filter_var,
                                        values=("همه",), state="readonly",
                                        justify="right", font=(self.font_family, 8))
        self.bank_filter.grid(row=1, column=0, sticky="ew", padx=3, pady=3, ipady=2)
        configure_rtl_combobox(
            self.bank_filter, self.font_family, 8, self.theme_name, self.colors
        )
        build_rtl_field_caption(
            body, "بانک", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=1, column=1, sticky="e", padx=3, pady=3)
        actions = tk.Frame(body, bg=self.colors["surface"])
        actions.grid(row=1, column=2, columnspan=2, sticky="e", padx=5, pady=4)
        self.search_button = build_kodkhoda_button(
            actions, "نمایش گزارش", self.apply_filters, self.font_family,
            self.theme_name, primary=True,
        )
        self.search_button.pack(side="right", padx=4)
        self.clear_button = build_kodkhoda_button(
            actions, "پاک کردن فیلترها", self.clear_filters, self.font_family,
            self.theme_name,
        )
        self.clear_button.pack(side="right", padx=4)

    def _build_table(self):
        self.table_section = build_kodkhoda_section(
            self.frame, "فهرست صندوق‌ها و حساب‌های بانکی", self.font_family,
            self.theme_name, padx=6, pady=2,
        )
        host = self.table_section.content
        host.pack(fill="both", expand=True, padx=2, pady=2)
        tree_style, self.colors = configure_kodkhoda_treeview(
            self.window, self.font_family, self.theme_name,
            style_prefix="FinancialReport",
        )
        self.tree = ttk.Treeview(
            host, columns=self.VISUAL_COLUMNS, displaycolumns=self.VISUAL_COLUMNS,
            show="headings", style=tree_style, height=10,
        )
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        for column in self.VISUAL_COLUMNS:
            self.tree.heading(column, text=self.HEADINGS[column], anchor="e")
            self.tree.column(column, width=self.WIDTHS[column], minwidth=55,
                             anchor="e", stretch=True)
        vertical = ttk.Scrollbar(host, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vertical.set)
        self.tree.bind("<Double-1>", self._open_account_turnover_from_list)
        bind_mousewheel_scrolling(self.tree, host, axis="y")
        vertical.pack(side="right", fill="y")
        self.tree.pack(side="top", fill="both", expand=True)
        self.empty_label = tk.Label(
            host, text="اطلاعاتی برای نمایش ثبت نشده است",
            font=(self.font_family, 9), bg=self.colors["surface"],
            fg=self.colors["muted"], anchor="center",
        )
        self.empty_label.place(relx=0.5, rely=0.55, anchor="center")

    def _build_summary(self):
        colors = self.colors
        summary = tk.Frame(self.frame, bg=colors["accent_soft"],
                           highlightbackground=colors["border"], highlightthickness=1)
        summary.pack(fill="x", padx=6, pady=(1, 3))
        self.count_var = tk.StringVar(value="۰")
        self.total_var = tk.StringVar(value="۰")
        settings = self.service.get_settings() or {}
        self.currency_title = CURRENCY_TITLES.get(settings.get("base_currency", ""), "")
        tk.Label(summary, text="تعداد حساب‌ها", font=(self.font_family, 8, "bold"),
                 bg=colors["accent_soft"], fg=colors["navy"], anchor="e").pack(side="right", padx=(12, 3), pady=7)
        tk.Label(summary, textvariable=self.count_var, font=(self.font_family, 9, "bold"),
                 bg=colors["surface"], fg=colors["text"], width=10, relief="solid", bd=1).pack(side="right", padx=3, pady=5)
        tk.Label(summary, text="جمع مانده‌های افتتاحیه", font=(self.font_family, 8, "bold"),
                 bg=colors["accent_soft"], fg=colors["navy"], anchor="e").pack(side="right", padx=(18, 3), pady=7)
        tk.Label(summary, textvariable=self.total_var, font=(self.font_family, 9, "bold"),
                 bg=colors["surface"], fg=colors["text"], width=20, relief="solid", bd=1).pack(side="right", padx=3, pady=5)
        self.summary_frame = summary

    def _build_footer(self):
        footer = tk.Frame(self.frame, bg=self.colors["background"], height=42)
        footer.pack(fill="x", padx=6, pady=(1, 5))
        footer.pack_propagate(False)
        self.status_var = tk.StringVar(value="اطلاعات گزارش از حساب‌های ثبت‌شده در نرم‌افزار خوانده می‌شود.")
        tk.Label(footer, textvariable=self.status_var, font=(self.font_family, 8),
                 bg=self.colors["background"], fg=self.colors["muted"], anchor="e").pack(
            side="left", fill="x", expand=True, padx=8
        )
        actions = tk.Frame(footer, bg=self.colors["background"])
        actions.pack(side="right")
        self.print_button = build_kodkhoda_button(
            actions, "چاپ / ذخیره PDF", self.print_report,
            self.font_family, self.theme_name,
        )
        self.print_button.pack(side="right", padx=3)
        self.export_excel_button = build_kodkhoda_button(
            actions, "Excel", self.export_excel,
            self.font_family, self.theme_name,
        )
        self.export_excel_button.pack(side="right", padx=3)
        self.export_button = build_kodkhoda_button(
            actions, "خروجی پروندهٔ جدولی", self.export_csv,
            self.font_family, self.theme_name,
        )
        self.export_button.pack(side="right", padx=3)
        self.close_button = build_kodkhoda_button(
            actions, "بستن", self.close, self.font_family,
            self.theme_name, primary=True,
        )
        self.close_button.pack(side="right", padx=3)

    @staticmethod
    def _format_date(value):
        if not value:
            return ""
        try:
            return format_jalali(date.fromisoformat(value), persian_digits=True)
        except Exception:
            return normalize_persian_display(value)

    def _source_rows(self):
        rows = self.service.get_accounts(active_only=True)
        result = []
        for item in rows:
            amount = item.get("opening_amount")
            result.append({
                "rowno": "",
                "account_id": str(item.get("id") or ""),
                "title": normalize_persian_display(item.get("title", "")),
                "kind": "صندوق" if item.get("account_kind") == "cashbox" else "حساب بانکی",
                "bank": normalize_persian_display(item.get("bank_name", "")),
                "number": to_persian_digits(normalize_persian_display(
                    item.get("account_number") or item.get("sheba") or item.get("cashbox_code") or ""
                )),
                "balance": rtl_money_text(format_decimal_persian(amount or 0), self.currency_title),
                "balance_numeric": int(amount or 0),
                "date": self._format_date(item.get("opening_date")),
            })
        return result

    def refresh(self):
        self._rows = self._source_rows()
        banks = ["همه"] + sorted({row["bank"] for row in self._rows if row["bank"]})
        self.bank_filter.configure(values=banks)
        if self.bank_filter_var.get() not in banks:
            self.bank_filter_var.set("همه")
        self.apply_filters()

    def apply_filters(self):
        title = normalize_persian_display(self.title_filter_var.get(), convert_digits=False).strip()
        kind = self.kind_filter_var.get()
        bank = self.bank_filter_var.get()
        selected = []
        for row in self._rows:
            if title and title not in row["title"]:
                continue
            if kind == "صندوق" and row["kind"] != "صندوق":
                continue
            if kind == "حساب بانکی" and row["kind"] != "حساب بانکی":
                continue
            if bank != "همه" and row["bank"] != bank:
                continue
            selected.append(row)
        self._filtered_rows = selected
        for index, row in enumerate(self._filtered_rows, start=1):
            row["rowno"] = format_decimal_persian(index)
        self._render_rows()

    def _render_rows(self):
        self.tree.delete(*self.tree.get_children())
        for index, row in enumerate(self._filtered_rows, start=1):
            values = (
                row["date"], row["balance"], row["number"], row["bank"],
                row["kind"], row["title"], format_decimal_persian(index),
            )
            insert_kodkhoda_row(self.tree, "", "end", iid=row.get("account_id") or None, values=values)
        if self._filtered_rows:
            self.empty_label.place_forget()
        else:
            self.empty_label.place(relx=0.5, rely=0.55, anchor="center")
        self.count_var.set(format_decimal_persian(len(self._filtered_rows)))
        total = sum(item["balance_numeric"] for item in self._filtered_rows)
        self.total_var.set(rtl_money_text(format_decimal_persian(total), self.currency_title))
        self.status_var.set("{} حساب بر اساس فیلترهای انتخاب‌شده نمایش داده شد.".format(
            format_decimal_persian(len(self._filtered_rows))
        ))

    def clear_filters(self):
        self.title_filter_var.set("")
        self.kind_filter_var.set("همه")
        self.bank_filter_var.set("همه")
        self.refresh()

    def _open_account_turnover_from_list(self, event=None):
        if event is not None:
            iid = self.tree.identify_row(event.y)
            if not iid:
                return "break"
            self.tree.selection_set(iid)
            self.tree.focus(iid)
        selection = self.tree.selection()
        if not selection:
            return "break"
        row = next((item for item in self._filtered_rows
                    if str(item.get("account_id") or "") == str(selection[0])), None)
        if row is None:
            return "break"
        if self.accounting_service is None:
            messagebox.showinfo("گردش حساب", "برای مشاهده گردش این حساب، سرویس دفترکل در دسترس نیست.",
                                parent=self.window)
            return "break"
        _open_cash_bank_turnover_dialog(
            self.window, self.service, self.accounting_service, row.get("account_id"),
            row.get("title") or row.get("kind") or "حساب",
            self.font_family, self.theme_name,
        )
        return "break"

    def export_csv(self):
        path = filedialog.asksaveasfilename(
            parent=self.window, title="ذخیره گزارش حساب‌ها",
            defaultextension="." + "".join(map(chr, (99, 115, 118))),
            initialfile="گزارش صندوق‌ها و حساب‌های بانکی",
            filetypes=(("پرونده جدولی", "*." + "".join(map(chr, (99, 115, 118)))),),
        )
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as stream:
                writer = csv.writer(stream)
                writer.writerow([self.HEADINGS[key] for key in reversed(self.VISUAL_COLUMNS)])
                for row in self._filtered_rows:
                    account_number = str(row.get("number") or "")
                    if account_number and not account_number.startswith("\u200e"):
                        account_number = "\u200e{}\u200e".format(account_number)
                    writer.writerow([
                        _csv_rtl_text(row["rowno"] if "rowno" in row else ""),
                        row["title"], row["kind"], row["bank"], account_number,
                        row["balance"], _csv_rtl_text(row["date"]),
                    ])
        except OSError as exc:
            messagebox.showerror("خطا در دریافت فایل", str(exc), parent=self.window)
            return
        self.status_var.set("گزارش با موفقیت در پرونده انتخاب‌شده ذخیره شد.")

    def export_excel(self):
        path = filedialog.asksaveasfilename(
            parent=self.window, title="ذخیره فهرست صندوق‌ها و حساب‌های بانکی در اکسل",
            defaultextension=".xlsx", initialfile="فهرست صندوق‌ها و حساب‌های بانکی.xlsx",
            filetypes=(("فایل اکسل", "*.xlsx"),),
        )
        if not path:
            return
        ordered_keys = tuple(reversed(self.VISUAL_COLUMNS))
        headers = tuple(self.HEADINGS[key] for key in ordered_keys)
        rows = []
        for index, row in enumerate(self._filtered_rows, 1):
            values = dict(row)
            values["rowno"] = format_decimal_persian(index)
            rows.append(tuple(values.get(key, "—") for key in ordered_keys))
        footer = "{} | تعداد حساب‌ها: {} | جمع مانده‌های افتتاحیه: {}".format(
            FOOTER_TEXT, self.count_var.get(), self.total_var.get(),
        )
        try:
            write_xlsx(path, "فهرست صندوق و بانک", headers, rows, self.colors, footer_text=footer)
            with zipfile.ZipFile(path, "r") as workbook:
                bad_member = workbook.testzip()
                if bad_member:
                    raise ValueError("ساختار فایل اکسل ناقص است: {}".format(bad_member))
                required = {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"}
                if not required.issubset(set(workbook.namelist())):
                    raise ValueError("ساختار استاندارد فایل اکسل کامل نیست.")
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            messagebox.showerror("خطا در خروجی اکسل", "ذخیره گزارش ناموفق بود.\n{}".format(exc), parent=self.window)
            return
        self.status_var.set("فهرست صندوق‌ها و حساب‌های بانکی در فایل اکسل ذخیره شد.")

    def print_report(self):
        """Create the standard branded A4 report and open it for print/PDF export."""
        from rasme_kasebi_persian.ui.operational_reports import build_operational_report_html
        from rasme_kasebi_persian.ui.local_printing import open_local_html_file

        ordered_keys = tuple(reversed(self.VISUAL_COLUMNS))
        # Account numbers and identifiers are isolated LTR in HTML without
        # modifying their stored value or changing the rest of the UI RTL.
        html_headers = []
        rows = []
        for key in ordered_keys:
            html_key = "document_no" if key == "number" else key
            html_headers.append((html_key, self.HEADINGS[key]))
        for index, row in enumerate(self._filtered_rows, 1):
            item = dict(row)
            item["rowno"] = format_decimal_persian(index)
            item["document_no"] = str(row.get("number") or "—")
            rows.append(item)
        filter_summary = [
            ("تعداد حساب‌ها", self.count_var.get()),
            ("جمع مانده‌های افتتاحیه", self.total_var.get()),
            ("نوع حساب", self.kind_filter_var.get()),
            ("بانک", self.bank_filter_var.get()),
            ("عنوان حساب", self.title_filter_var.get().strip() or "همه حساب‌ها"),
        ]
        html_report = build_operational_report_html(
            "فهرست صندوق‌ها و حساب‌های بانکی", html_headers, rows, self.theme_name,
            filter_summary=filter_summary,
        )
        try:
            report_dir = Path(tempfile.gettempdir()) / "RasmeKasebi" / "reports"
            report_dir.mkdir(parents=True, exist_ok=True)
            report_path = report_dir / "cash_bank_accounts_list.html"
            report_path.write_text(html_report, encoding="utf-8")
            open_local_html_file(report_path)
            self.status_var.set(
                "گزارش چاپی ساخته شد؛ برای چاپ کاغذی یا ذخیره PDF از پنجره مرورگر استفاده کنید."
            )
        except (OSError, ValueError) as exc:
            messagebox.showerror("چاپ گزارش", "ساخت گزارش چاپی ناموفق بود.\n{}".format(exc), parent=self.window)

    def open_print_preview(self):
        """Receipt-style print preview: boxed metadata and a fully ruled table."""
        preview = tk.Toplevel(self.window)
        preview.title("پیش‌نمایش چاپ گزارش")
        preview.configure(bg=self.colors["background"])
        preview.geometry("1080x640")
        preview.transient(self.window)
        build_kodkhoda_header(
            preview, "فهرست صندوق‌ها و حساب‌های بانکی",
            self.font_family, self.theme_name, height=108,
        )

        # Receipt-style metadata boxes, aligned RTL and kept close to their labels.
        meta = tk.Frame(preview, bg=self.colors["surface"],
                        highlightbackground=self.colors["border"], highlightthickness=1)
        meta.pack(fill="x", padx=18, pady=(8, 5))
        meta.grid_columnconfigure(0, weight=1)
        meta.grid_columnconfigure(1, weight=1)
        summary_values = (
            ("تعداد حساب‌ها", self.count_var.get()),
            ("جمع مانده‌های افتتاحیه", self.total_var.get()),
        )
        for column, (label_text, value_text) in zip((1, 0), summary_values):
            cell = tk.Frame(meta, bg=self.colors["surface"],
                            highlightbackground=self.colors["border"], highlightthickness=1)
            cell.grid(row=0, column=column, sticky="nsew", padx=3, pady=3)
            tk.Label(cell, text=label_text, font=(self.font_family, 8),
                     bg=self.colors["surface"], fg=self.colors["muted"], anchor="e").pack(
                fill="x", padx=8, pady=(5, 1))
            tk.Label(cell, text=value_text, font=(self.font_family, 10, "bold"),
                     bg=self.colors["surface"], fg=self.colors["navy"], anchor="e").pack(
                fill="x", padx=8, pady=(1, 6))

        table_host = tk.Frame(preview, bg=self.colors["surface"],
                              highlightbackground=self.colors["border"], highlightthickness=1)
        table_host.pack(fill="both", expand=True, padx=18, pady=7)
        tree_style, _ = configure_kodkhoda_treeview(
            preview, self.font_family, self.theme_name, style_prefix="FinancialPreview")
        preview_tree = ttk.Treeview(
            table_host, columns=self.VISUAL_COLUMNS,
            displaycolumns=self.VISUAL_COLUMNS, show="headings", style=tree_style,
        )
        configure_kodkhoda_tree_rows(preview_tree, self.theme_name)
        for column in self.VISUAL_COLUMNS:
            preview_tree.heading(column, text=self.HEADINGS[column], anchor="e")
            preview_tree.column(column, width=self.WIDTHS[column], minwidth=42,
                                anchor="e", stretch=True)
        for index, row in enumerate(self._filtered_rows, start=1):
            values = (
                row["date"], row["balance"], row["number"], row["bank"],
                row["kind"], row["title"], format_decimal_persian(index),
            )
            insert_kodkhoda_row(preview_tree, "", "end", values=values)
        vertical = ttk.Scrollbar(table_host, orient="vertical", command=preview_tree.yview)
        preview_tree.configure(yscrollcommand=vertical.set)
        vertical.pack(side="right", fill="y")
        preview_tree.pack(side="top", fill="both", expand=True)
        build_kodkhoda_button(preview, "بستن پیش‌نمایش", preview.destroy,
                              self.font_family, self.theme_name, primary=True).pack(
            anchor="e", padx=18, pady=(2, 10))
        fit_toplevel_to_screen(preview, 1080, 640, min_width=760, min_height=420)

    def close(self):
        try:
            self.frame.destroy()
        finally:
            if self.on_close:
                self.on_close()



def _financial_report_iso_date(value):
    """Convert a Persian Jalali/ISO date entry to Gregorian ISO text."""
    raw = to_standard_digits(str(value or "")).strip().replace("-", "/").replace(".", "/")
    if not raw:
        return ""
    parts = raw.split("/")
    if len(parts) != 3:
        raise ValueError("تاریخ را به‌شکل سال/ماه/روز وارد کنید.")
    try:
        year, month, day = (int(part) for part in parts)
        if year < 1700:
            from rasme_kasebi_persian.core.jalali import jalali_to_gregorian
            return jalali_to_gregorian(year, month, day).isoformat()
        return date(year, month, day).isoformat()
    except (ValueError, TypeError):
        raise ValueError("تاریخ واردشده معتبر نیست.")


class FinancialAccountTurnoverReportFrame(object):
    """Statement report for cashboxes and bank accounts, sourced from posted GL."""

    COLUMNS = ("date", "movement_type", "source_account", "destination_account", "reference", "amount",
               "registered_by", "registered_at", "account", "journal", "party", "source",
               "description", "details", "inflow", "outflow", "balance", "rowno")
    HEADINGS = {
        "date": "تاریخ عملیات", "movement_type": "نوع عملیات",
        "source_account": "حساب مبدأ", "destination_account": "حساب مقصد",
        "reference": "شماره پیگیری", "amount": "مبلغ عملیات",
        "registered_by": "ثبت‌کننده", "registered_at": "تاریخ و ساعت ثبت",
        "account": "صندوق / حساب بانکی", "journal": "شماره سند حسابداری",
        "party": "طرف حساب", "source": "سند مرتبط", "description": "شرح ثبت‌شده",
        "details": "بابت / جزئیات تکمیلی", "inflow": "ورودی", "outflow": "خروجی",
        "balance": "مانده پس از عملیات", "rowno": "ردیف",
    }
    # The compact list keeps operationally useful fields visible. The double-click
    # detail dialog exposes every remaining field; exports retain all COLUMNS.
    DISPLAY_COLUMNS = ("rowno", "date", "movement_type", "account", "reference",
                       "amount", "inflow", "outflow", "balance")
    WIDTHS = {
        "date": 86, "movement_type": 105, "source_account": 110, "destination_account": 110,
        "reference": 95, "amount": 105, "registered_by": 80, "registered_at": 105,
        "account": 115, "journal": 90, "party": 90, "source": 85,
        "description": 120, "details": 130, "inflow": 95, "outflow": 95,
        "balance": 105, "rowno": 42,
    }

    def __init__(self, parent, financial_setup_service, accounting_service,
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی", on_close=None,
                 selected_account_id=None, start_date="", end_date="",
                 cheque_service=None, initial_kind="", report_title="", include_cheque_events=False,
                 user_display_name_resolver=None, current_user_name="کاربر"):
        self.parent = parent
        self.window = parent.winfo_toplevel()
        try:
            screen_width = int(self.window.winfo_screenwidth())
            screen_height = int(self.window.winfo_screenheight())
            self.window.minsize(min(900, screen_width), min(620, screen_height))
            self.window.state("zoomed")
        except Exception:
            pass
        self.financial_setup_service = financial_setup_service
        self.accounting_service = accounting_service
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_close = on_close
        self.cheque_service = cheque_service
        self.user_display_name_resolver = user_display_name_resolver
        self.current_user_name = normalize_persian_display(current_user_name or "کاربر")
        self.include_cheque_events = bool(include_cheque_events and cheque_service is not None)
        self.initial_kind = initial_kind or "همه"
        self.report_title = report_title or "گزارش گردش صندوق و حساب‌های بانکی"
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self.all_financial_accounts = self.financial_setup_service.get_accounts(active_only=True)
        self.accounts = list(self.all_financial_accounts)
        if self.initial_kind == "حساب بانکی":
            self.accounts = [item for item in self.accounts if item.get("account_kind") == "bank"]
        self.links = {str(item.get("financial_account_id")): item
                      for item in self.accounting_service.list_financial_account_links()}
        settings = self.financial_setup_service.get_settings() or {}
        self.currency_code = str(settings.get("base_currency") or "IRT")
        self.currency_title = CURRENCY_TITLES.get(self.currency_code, self.currency_code)
        self.rows = []
        self.totals = {"opening": 0, "inflow": 0, "outflow": 0, "closing": 0}
        self.selected_account_id = str(selected_account_id or "")
        self.initial_start_date = start_date or ""
        self.initial_end_date = end_date or ""
        self.page_mode = "filters"
        self.tree = None
        self.back_button = None
        self.print_button = None
        self.pdf_button = None
        self.export_button = None
        self.truncated_entries = False
        self.kind_var = tk.StringVar(master=self.frame, value=self.initial_kind)
        self.account_var = tk.StringVar(master=self.frame, value="همه حساب‌ها")
        self.from_var = tk.StringVar(master=self.frame, value=self.initial_start_date)
        self.to_var = tk.StringVar(master=self.frame, value=self.initial_end_date)
        self.search_var = tk.StringVar(master=self.frame, value="")
        self.party_filter_var = tk.StringVar(master=self.frame, value="")
        self.movement_type_var = tk.StringVar(master=self.frame, value="همه عملیات")
        self.reference_filter_var = tk.StringVar(master=self.frame, value="")
        self.amount_filter_var = tk.StringVar(master=self.frame, value="")
        self.source_account_filter_var = tk.StringVar(master=self.frame, value="همه حساب‌ها")
        self.destination_account_filter_var = tk.StringVar(master=self.frame, value="همه حساب‌ها")
        self.type_summary_vars = {
            "انتقال داخلی": tk.StringVar(master=self.frame, value="۰"),
            "انتقال به شخص": tk.StringVar(master=self.frame, value="۰"),
            "واریز و برداشت": tk.StringVar(master=self.frame, value="۰"),
            "سایر گردش‌ها": tk.StringVar(master=self.frame, value="۰"),
        }
        self.summary_vars = {
            "مانده ابتدای دوره": tk.StringVar(master=self.frame, value="۰"),
            "جمع ورودی": tk.StringVar(master=self.frame, value="۰"),
            "جمع خروجی": tk.StringVar(master=self.frame, value="۰"),
            "مانده پایان دوره": tk.StringVar(master=self.frame, value="۰"),
        }
        self.status_var = tk.StringVar(
            master=self.frame,
            value="حساب و بازهٔ تاریخ شمسی را انتخاب کنید و دکمهٔ نمایش گزارش را بزنید.",
        )
        self._build_filters_page()
        self.account_labels = getattr(self, "account_labels", {"همه حساب‌ها": ""})
        if self.selected_account_id:
            selected_label = next((label for label, account_id in self.account_labels.items()
                                   if account_id == self.selected_account_id), None)
            if selected_label:
                self.account_var.set(selected_label)
        # Preload the data model for direct export/preview callers, but keep the
        # filter page visible until the user explicitly asks to display results.
        self.apply_filters(show_errors=False, navigate=False)
        if self.selected_account_id:
            self._show_results_page()

    def _create_scrollable_page(self):
        """Create a vertically scrollable report body with a fixed action-bar row."""
        for child in tuple(self.frame.winfo_children()):
            try:
                child.destroy()
            except tk.TclError:
                pass
        shell = tk.Frame(self.frame, bg=self.colors["background"])
        shell.pack(fill="both", expand=True)
        shell.grid_rowconfigure(0, weight=1)
        shell.grid_columnconfigure(0, weight=1)

        scroll_area = tk.Frame(shell, bg=self.colors["background"])
        scroll_area.grid(row=0, column=0, sticky="nsew")
        scroll_area.grid_rowconfigure(0, weight=1)
        # Column 0 is the fixed RTL scrollbar; column 1 is the expanding page.
        scroll_area.grid_columnconfigure(0, weight=0)
        scroll_area.grid_columnconfigure(1, weight=1)
        canvas = tk.Canvas(
            scroll_area, bg=self.colors["background"], highlightthickness=0,
            borderwidth=0, yscrollincrement=24,
        )
        scrollbar = ttk.Scrollbar(scroll_area, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        # RTL placement: the full-page scrollbar stays at the left edge.
        scrollbar.grid(row=0, column=0, sticky="ns")
        canvas.grid(row=0, column=1, sticky="nsew")
        body = tk.Frame(canvas, bg=self.colors["background"])
        window_id = canvas.create_window((0, 0), window=body, anchor="nw")

        def update_scroll_region(_event=None):
            try:
                canvas.configure(scrollregion=canvas.bbox("all"))
            except tk.TclError:
                pass

        def fit_body_width(event):
            try:
                canvas.itemconfigure(window_id, width=max(1, event.width))
                update_scroll_region()
            except tk.TclError:
                pass

        body.bind("<Configure>", update_scroll_region, add="+")
        canvas.bind("<Configure>", fit_body_width, add="+")
        bind_mousewheel_scrolling(canvas, body, axis="y")
        self.page_shell = shell
        self.page_scroll_area = scroll_area
        self.page_canvas = canvas
        self.page_body = body
        self.page_scrollbar = scrollbar
        return body

    def _build_filters_page(self):
        self.page_mode = "filters"
        self.tree = None
        self.back_button = None
        self.print_button = None
        self.pdf_button = None
        self.export_button = None
        self.page_footer = None
        body = self._create_scrollable_page()
        self.header = build_kodkhoda_header(
            body, self.report_title, self.font_family, self.theme_name,
            height=UI_METRICS["form_header_height"],
        )
        try:
            available_width = max(int(self.window.winfo_width()), int(self.window.winfo_screenwidth()))
        except Exception:
            available_width = 1024
        # Let the filter form determine its natural height. The outer page is
        # vertically scrollable; a fixed-height host clipped the lower filters
        # and hid the action controls on common Windows desktop resolutions.
        filter_width = max(620, min(1040, available_width - 72))
        self.filter_host = tk.Frame(body, bg=self.colors["background"], width=filter_width)
        self.filter_host.pack(anchor="center", pady=(6, 2))
        self._build_filters()
        note = tk.Label(
            body,
            text="پس از انتخاب فیلترها، گزارش در صفحهٔ جداگانه نمایش داده می‌شود. برای مشاهدهٔ جزئیات هر ردیف، دوبار کلیک کنید.",
            font=(self.font_family, 8), bg=self.colors["background"],
            fg=self.colors["muted"], anchor="e", justify="right", wraplength=900,
        )
        note.pack(fill="x", padx=12, pady=(1, 6))
        if self.initial_kind == "حساب بانکی":
            self._build_filter_footer()

    def _build_filter_footer(self):
        """Keep bank-report action/export buttons fixed and visible below filters."""
        footer = tk.Frame(
            self.page_shell, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
        )
        self.page_filter_footer = footer
        footer.grid(row=1, column=0, sticky="ew", padx=6, pady=(3, 5))
        tk.Label(
            footer, textvariable=self.status_var, font=(self.font_family, 8),
            bg=self.colors["surface"], fg=self.colors["muted"], anchor="e",
            justify="right", wraplength=1000,
        ).pack(fill="x", padx=6, pady=(3, 1))
        actions = tk.Frame(footer, bg=self.colors["surface"])
        actions.pack(fill="x", padx=4, pady=(1, 4))
        build_kodkhoda_button(
            actions, "نمایش گردش", self.apply_filters,
            self.font_family, self.theme_name, primary=True,
        ).pack(side="right", padx=2)
        build_kodkhoda_button(
            actions, "چاپ", self.print_report, self.font_family, self.theme_name,
        ).pack(side="right", padx=2)
        build_kodkhoda_button(
            actions, "ذخیره PDF", self.save_pdf, self.font_family, self.theme_name,
        ).pack(side="right", padx=2)
        build_kodkhoda_button(
            actions, "Excel", self.export_excel, self.font_family, self.theme_name,
        ).pack(side="right", padx=2)
        build_kodkhoda_button(
            actions, "پاک کردن فیلترها", self.clear_filters, self.font_family, self.theme_name,
        ).pack(side="right", padx=2)
        build_kodkhoda_button(
            actions, "بستن", self.close, self.font_family, self.theme_name,
        ).pack(side="left", padx=2)

    def _build_filters(self):
        section = build_kodkhoda_section(
            self.filter_host, "فیلترهای گزارش", self.font_family, self.theme_name,
            padx=3, pady=1,
        )
        body = section.content
        body.grid_columnconfigure(0, weight=1, uniform="bank_filter_columns")
        body.grid_columnconfigure(1, weight=1, uniform="bank_filter_columns")
        self.account_labels = {"همه حساب‌ها": ""}
        account_values = ["همه حساب‌ها"]
        for item in self.accounts:
            kind = "صندوق" if item.get("account_kind") == "cashbox" else "حساب بانکی"
            suffix = item.get("bank_name") or item.get("account_number") or item.get("cashbox_code") or ""
            suffix = to_persian_digits(normalize_persian_display(suffix))
            label = "{} - {}".format(kind, item.get("title") or "بدون عنوان")
            if suffix:
                label += " ({})".format(suffix)
            if label in self.account_labels:
                label += " [{}]".format(item.get("id", ""))
            self.account_labels[label] = str(item.get("id") or "")
            account_values.append(label)

        def field_box(row, column, label, columnspan=1):
            card = tk.Frame(
                body, bg=self.colors["surface"], highlightthickness=1,
                highlightbackground=self.colors["border"], bd=0,
            )
            card.grid(row=row, column=column, columnspan=columnspan, sticky="nsew",
                      padx=2, pady=1, ipadx=0, ipady=0)
            build_rtl_field_caption(
                card, label, self.font_family, 8, self.colors["surface"],
                self.colors["text"], bold=True,
            ).pack(fill="x", padx=6, pady=(3, 0))
            return card

        if self.initial_kind == "حساب بانکی":
            account_card = field_box(0, 0, "حساب بانکی", columnspan=2)
            date_row = 1
            search_row = 2
        else:
            kind_card = field_box(0, 1, "نوع حساب")
            self.kind_combo = ttk.Combobox(
                kind_card, textvariable=self.kind_var, values=("همه", "صندوق", "حساب بانکی"),
                state="readonly", justify="right", font=(self.font_family, 8),
            )
            self.kind_combo.pack(fill="x", padx=5, pady=(1, 4))
            configure_rtl_combobox(self.kind_combo, self.font_family, 8, self.theme_name, self.colors)
            account_card = field_box(0, 0, "حساب")
            date_row = 1
            search_row = 2

        self.account_combo = ttk.Combobox(
            account_card, textvariable=self.account_var, values=account_values,
            state="readonly", justify="right", font=(self.font_family, 8),
        )
        self.account_combo.pack(fill="x", padx=5, pady=(1, 4))
        configure_rtl_combobox(self.account_combo, self.font_family, 8, self.theme_name, self.colors)

        from_card = field_box(date_row, 1, "از تاریخ شمسی")
        from_controls = tk.Frame(from_card, bg=self.colors["surface"])
        from_controls.pack(fill="x", padx=5, pady=(1, 4))
        self.from_entry = ttk.Entry(from_controls, textvariable=self.from_var,
                                    justify="right", font=(self.font_family, 8), width=11)
        self.from_calendar_button = build_kodkhoda_button(
            from_controls, "انتخاب", lambda: self._pick_date(self.from_var),
            self.font_family, self.theme_name,
        )
        # Persian RTL date controls: date box on the right, «انتخاب» on the left.
        self.from_entry.pack(side="right", padx=(0, 3))
        self.from_calendar_button.pack(side="left", padx=(4, 0))

        to_card = field_box(date_row, 0, "تا تاریخ شمسی")
        to_controls = tk.Frame(to_card, bg=self.colors["surface"])
        to_controls.pack(fill="x", padx=5, pady=(1, 4))
        self.to_entry = ttk.Entry(to_controls, textvariable=self.to_var,
                                  justify="right", font=(self.font_family, 8), width=11)
        self.to_calendar_button = build_kodkhoda_button(
            to_controls, "انتخاب", lambda: self._pick_date(self.to_var),
            self.font_family, self.theme_name,
        )
        self.to_entry.pack(side="right", padx=(0, 3))
        self.to_calendar_button.pack(side="left", padx=(4, 0))

        search_card = field_box(search_row, 0, "جست‌وجو در شرح یا شماره سند")
        self.search_entry = ttk.Entry(
            search_card, textvariable=self.search_var, justify="right",
            font=(self.font_family, 8), width=26,
        )
        self.search_entry.pack(fill="x", padx=5, pady=(1, 4))

        party_card = field_box(search_row, 1, "طرف حساب")
        self.party_entry = ttk.Entry(
            party_card, textvariable=self.party_filter_var, justify="right",
            font=(self.font_family, 8), width=22,
        )
        self.party_entry.pack(fill="x", padx=5, pady=(1, 4))

        type_card = field_box(search_row + 1, 0, "نوع گردش بانکی")
        self.movement_type_combo = ttk.Combobox(
            type_card, textvariable=self.movement_type_var,
            values=("همه عملیات", "انتقال داخلی", "انتقال به شخص", "واریز و برداشت",
                    "دریافت و پرداخت", "رویدادهای چک", "سایر عملیات"),
            state="readonly", justify="right", font=(self.font_family, 8),
        )
        self.movement_type_combo.pack(fill="x", padx=5, pady=(1, 4))
        configure_rtl_combobox(self.movement_type_combo, self.font_family, 8, self.theme_name, self.colors)

        reference_card = field_box(search_row + 1, 1, "شماره پیگیری / شماره رسید")
        self.reference_entry = ttk.Entry(reference_card, textvariable=self.reference_filter_var,
                                         justify="right", font=(self.font_family, 8))
        self.reference_entry.pack(fill="x", padx=5, pady=(1, 4))
        amount_card = field_box(search_row + 2, 0, "مبلغ دقیق")
        self.amount_entry = ttk.Entry(amount_card, textvariable=self.amount_filter_var,
                                      justify="right", font=(self.font_family, 8))
        self.amount_entry.pack(fill="x", padx=5, pady=(1, 4))
        bind_grouped_amount_entry(self.amount_entry)
        account_names = ["همه حساب‌ها"] + sorted({normalize_persian_display(
            item.get("title") or item.get("bank_name") or "حساب") for item in self.all_financial_accounts})
        source_card = field_box(search_row + 2, 1, "حساب مبدأ")
        self.source_account_combo = ttk.Combobox(source_card, textvariable=self.source_account_filter_var,
            values=account_names, state="readonly", justify="right", font=(self.font_family, 8))
        self.source_account_combo.pack(fill="x", padx=5, pady=(1, 4))
        configure_rtl_combobox(self.source_account_combo, self.font_family, 8, self.theme_name, self.colors)
        destination_card = field_box(search_row + 3, 0, "حساب مقصد")
        self.destination_account_combo = ttk.Combobox(destination_card,
            textvariable=self.destination_account_filter_var, values=account_names,
            state="readonly", justify="right", font=(self.font_family, 8))
        self.destination_account_combo.pack(fill="x", padx=5, pady=(1, 4))
        configure_rtl_combobox(self.destination_account_combo, self.font_family, 8, self.theme_name, self.colors)
        if self.initial_kind != "حساب بانکی":
            actions = tk.Frame(body, bg=self.colors["surface"])
            actions.grid(row=search_row + 4, column=0, columnspan=2,
                         sticky="ew", padx=3, pady=(4, 2))
            build_kodkhoda_button(
                actions, "نمایش گردش", self.apply_filters,
                self.font_family, self.theme_name, primary=True,
            ).pack(side="right", padx=2)
            build_kodkhoda_button(
                actions, "پاک کردن فیلترها", self.clear_filters,
                self.font_family, self.theme_name,
            ).pack(side="right", padx=2)
            build_kodkhoda_button(
                actions, "بستن", self.close, self.font_family, self.theme_name,
            ).pack(side="left", padx=2)

        if self.initial_kind != "حساب بانکی":
            self.kind_combo.bind("<<ComboboxSelected>>", lambda _event: self.search_entry.focus_set())
        self.account_combo.bind("<<ComboboxSelected>>", lambda _event: self.from_entry.focus_set())
        self.search_entry.bind("<Return>", lambda _event: self.apply_filters())
        self.party_entry.bind("<Return>", lambda _event: self.apply_filters())
        self.reference_entry.bind("<Return>", lambda _event: self.apply_filters())
        self.amount_entry.bind("<Return>", lambda _event: self.apply_filters())
        self.from_entry.bind("<Return>", lambda _event: self.apply_filters())
        self.to_entry.bind("<Return>", lambda _event: self.apply_filters())

    def _pick_date(self, variable):
        from rasme_kasebi_persian.ui.jalali_date_picker import JalaliCalendarPopup

        def selected(value):
            # Keep date selection local to the filter page. The user explicitly
            # presses «نمایش گزارش» to navigate to the result page.
            variable.set(value)

        JalaliCalendarPopup(self.frame, variable.get(), on_select=selected,
                            font_family=self.font_family, theme_name=self.theme_name)

    def _show_results_page(self):
        self.page_mode = "results"
        body = self._create_scrollable_page()
        self.header = build_kodkhoda_header(
            body, self.report_title, self.font_family, self.theme_name,
            height=UI_METRICS["form_header_height"],
        )
        filter_caption = "نوع حساب: {}  |  حساب: {}  |  طرف حساب: {}  |  شماره پیگیری: {}  |  مبلغ: {}  |  از: {}  |  تا: {}".format(
            self.kind_var.get(), self.account_var.get(), self.party_filter_var.get().strip() or "همه",
            self.reference_filter_var.get().strip() or "همه", self.amount_filter_var.get().strip() or "همه",
            self.from_var.get() or "از ابتدا", self.to_var.get() or "تا امروز",
        )
        tk.Label(
            body, text=normalize_persian_display(filter_caption),
            font=(self.font_family, 8), bg=self.colors["background"],
            fg=self.colors["muted"], anchor="e", justify="right",
        ).pack(fill="x", padx=10, pady=(3, 2))
        self._build_summary()
        self._build_table()
        self._build_footer()
        self._render()

    def _build_summary(self):
        self.summary_frame = tk.Frame(
            self.page_body, bg=self.colors["accent_soft"],
            highlightbackground=self.colors["border"], highlightthickness=1,
        )
        self.summary_frame.pack(fill="x", padx=6, pady=(2, 3))
        summaries = (
            ("مانده ابتدای دوره", self.summary_vars["مانده ابتدای دوره"]),
            ("جمع ورودی", self.summary_vars["جمع ورودی"]),
            ("جمع خروجی", self.summary_vars["جمع خروجی"]),
            ("مانده پایان دوره", self.summary_vars["مانده پایان دوره"]),
        )
        for index in range(4):
            self.summary_frame.grid_columnconfigure(index, weight=1, uniform="bank_summary_tiles")
        self.summary_frame.grid_rowconfigure(0, weight=1)
        for index, (label, var) in enumerate(summaries):
            cell = tk.Frame(
                self.summary_frame, bg=self.colors["surface"],
                highlightbackground=self.colors["border"], highlightthickness=1,
            )
            cell.grid(row=0, column=3 - index, sticky="nsew", padx=3, pady=3)
            tk.Label(
                cell, text=label, font=(self.font_family, 8, "bold"),
                bg=self.colors["surface"], fg=self.colors["navy"], anchor="center",
            ).pack(fill="x", padx=3, pady=(3, 0))
            tk.Label(
                cell, textvariable=var, font=(self.font_family, 9, "bold"),
                bg=self.colors["surface"], fg=self.colors["text"], anchor="center",
            ).pack(fill="x", padx=3, pady=(1, 3))
        type_summary = tk.Frame(self.page_body, bg=self.colors["accent_soft"],
                                highlightbackground=self.colors["border"], highlightthickness=1)
        type_summary.pack(fill="x", padx=6, pady=(0, 3))
        for index, (label, var) in enumerate(self.type_summary_vars.items()):
            type_summary.grid_columnconfigure(index, weight=1, uniform="bank_type_summary")
            cell = tk.Frame(type_summary, bg=self.colors["surface"],
                            highlightbackground=self.colors["border"], highlightthickness=1)
            cell.grid(row=0, column=3-index, sticky="nsew", padx=3, pady=3)
            tk.Label(cell, text="جمع عملیات {}".format(label), font=(self.font_family, 8, "bold"),
                     bg=self.colors["surface"], fg=self.colors["navy"], anchor="center").pack(fill="x", padx=3, pady=(3, 0))
            tk.Label(cell, textvariable=var, font=(self.font_family, 9, "bold"),
                     bg=self.colors["surface"], fg=self.colors["text"], anchor="center").pack(fill="x", padx=3, pady=(1, 3))
        tk.Label(
            self.page_body, text="واحد پول: {}".format(self.currency_title),
            font=(self.font_family, 8), bg=self.colors["background"],
            fg=self.colors["muted"], anchor="e",
        ).pack(fill="x", padx=10, pady=(0, 3))

    def _build_table(self):
        section = build_kodkhoda_section(
            self.page_body, "ریز گردش حساب؛ برای مشاهدهٔ جزئیات روی هر ردیف دوبار کلیک کنید",
            self.font_family, self.theme_name, padx=5, pady=2,
        )
        host = section.content
        host.pack(fill="both", expand=True, padx=2, pady=2)
        style, _ = configure_kodkhoda_treeview(
            self.window, self.font_family, self.theme_name, style_prefix="CashBankTurnover",
        )
        self.tree = ttk.Treeview(
            host, columns=self.COLUMNS, displaycolumns=tuple(reversed(self.DISPLAY_COLUMNS)),
            show="headings", style=style, height=13,
        )
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        for col in self.COLUMNS:
            self.tree.heading(col, text=self.HEADINGS[col], anchor="e")
            self.tree.column(
                col, width=self.WIDTHS[col], minwidth=42,
                anchor="e", stretch=True,
            )
        ybar = ttk.Scrollbar(host, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ybar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        ybar.grid(row=0, column=1, sticky="ns")
        host.grid_rowconfigure(0, weight=1)
        host.grid_columnconfigure(0, weight=1)
        self.empty_label = tk.Label(
            host, text="برای این فیلتر گردش ثبت‌شده‌ای پیدا نشد.",
            font=(self.font_family, 9), bg=self.colors["surface"],
            fg=self.colors["muted"], anchor="center",
        )
        self.empty_label.place(relx=0.5, rely=0.5, anchor="center")
        self.tree.bind("<Double-1>", self._on_transaction_double_click)
        bind_mousewheel_scrolling(self.tree, host, axis="y")
        bind_mousewheel_scrolling(self.tree, host, axis="x")

    def _build_footer(self):
        # The toolbar is fixed below the scroll area so returning to filters,
        # printing and exporting never requires scrolling to the last row.
        footer = tk.Frame(
            self.page_shell, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
        )
        self.page_footer = footer
        footer.grid(row=1, column=0, sticky="ew", padx=6, pady=(3, 5))
        tk.Label(
            footer, textvariable=self.status_var, font=(self.font_family, 8),
            bg=self.colors["surface"], fg=self.colors["muted"], anchor="e",
            justify="right", wraplength=1000,
        ).pack(fill="x", padx=6, pady=(3, 1))
        actions = tk.Frame(footer, bg=self.colors["surface"])
        actions.pack(fill="x", padx=4, pady=(1, 4))
        self.back_button = build_kodkhoda_button(
            actions, "بازگشت به فیلترها", self._build_filters_page,
            self.font_family, self.theme_name,
        )
        self.back_button.pack(side="right", padx=2)
        self.print_button = build_kodkhoda_button(
            actions, "چاپ", self.print_report,
            self.font_family, self.theme_name,
        )
        self.print_button.pack(side="right", padx=2)
        self.pdf_button = build_kodkhoda_button(
            actions, "ذخیره PDF", self.save_pdf,
            self.font_family, self.theme_name,
        )
        self.pdf_button.pack(side="right", padx=2)
        self.export_button = build_kodkhoda_button(
            actions, "Excel", self.export_excel,
            self.font_family, self.theme_name,
        )
        self.export_button.pack(side="right", padx=2)
        build_kodkhoda_button(
            actions, "به‌روزرسانی", self.refresh,
            self.font_family, self.theme_name,
        ).pack(side="right", padx=2)
        build_kodkhoda_button(
            actions, "بستن", self.close, self.font_family,
            self.theme_name, primary=True,
        ).pack(side="left", padx=2)

    @staticmethod
    def _movement_type_title(source_type, transaction=None):
        source_type = str(source_type or "")
        transaction = transaction or {}
        if source_type == "bank_internal_transfer":
            return "انتقال داخلی"
        if source_type == "bank_cashbox_movement":
            return "واریز و برداشت"
        if str(transaction.get("cash_transaction_method_code") or "") == "bank_transfer":
            transaction_kind = str(transaction.get("cash_transaction_type") or "")
            if transaction_kind == "payment" and (
                    transaction.get("cash_transaction_party_id")
                    or transaction.get("cash_party_name_snapshot")):
                return "انتقال به شخص"
            if transaction_kind in ("receipt", "payment"):
                return "واریز و برداشت"
        if source_type in ("cash_receipt", "cash_payment", "financial_transaction"):
            return "دریافت و پرداخت"
        if source_type == "opening_balance":
            return "مانده افتتاحیه"
        if source_type == "cheque_event":
            return "رویدادهای چک"
        return "سایر عملیات"

    def _base_rows(self, start_date="", end_date=""):
        result = []
        self.truncated_entries = False
        totals = {"opening": 0, "inflow": 0, "outflow": 0, "closing": 0}
        for account in self.accounts:
            kind = str(account.get("account_kind") or "")
            if self.kind_var.get() == "صندوق" and kind != "cashbox":
                continue
            if self.kind_var.get() == "حساب بانکی" and kind != "bank":
                continue
            account_id = str(account.get("id") or "")
            selected_id = self.account_labels.get(self.account_var.get(), "")
            if selected_id and account_id != selected_id:
                continue
            link = self.links.get(account_id)
            if not link:
                continue
            statement = self.accounting_service.get_account_statement(
                link.get("ledger_account_id"), self.currency_code,
                start_date=start_date or None, end_date=end_date or None, limit=20000,
            )
            if statement.get("truncated"):
                self.truncated_entries = True
            normal_side = statement.get("normal_side", "debit")
            opening = int(statement.get("opening_balance_minor") or 0)
            # Opening-balance journals are shown as their own historical row,
            # but they are not receipts/payments during the report period.
            inflow_total = int(statement.get("movement_debit_minor") or 0) if normal_side == "debit" else int(statement.get("movement_credit_minor") or 0)
            outflow_total = int(statement.get("movement_credit_minor") or 0) if normal_side == "debit" else int(statement.get("movement_debit_minor") or 0)
            closing = int(statement.get("closing_balance_minor") or 0)
            totals["opening"] += opening
            totals["inflow"] += inflow_total
            totals["outflow"] += outflow_total
            totals["closing"] += closing
            account_title = normalize_persian_display(account.get("title") or "")
            for item in statement.get("rows", ()):
                debit = int(item.get("debit_minor") or 0)
                credit = int(item.get("credit_minor") or 0)
                is_opening = str(item.get("source_type") or "") == "opening_balance"
                inflow, outflow = (debit, credit) if normal_side == "debit" else (credit, debit)
                if is_opening:
                    inflow = outflow = 0
                source_value = item.get("source_document_no_snapshot") or item.get("source_type") or ""
                if is_opening:
                    source_value = "مانده افتتاحیه"
                description_value = (item.get("cash_transaction_description")
                                     or item.get("line_description") or item.get("journal_description") or "")
                if is_opening and not description_value:
                    description_value = "ثبت مانده افتتاحیه حساب"
                counterpart_lines = list(item.get("counterpart_lines") or ())
                counterpart_parties = []
                counterpart_accounts = []
                counterpart_descriptions = []
                for counterpart in counterpart_lines:
                    party_value = normalize_persian_display(counterpart.get("party_name_snapshot") or "").strip()
                    if party_value and party_value not in counterpart_parties:
                        counterpart_parties.append(party_value)
                    account_value = normalize_persian_display(counterpart.get("account_name_snapshot") or "").strip()
                    if account_value and account_value not in counterpart_accounts:
                        counterpart_accounts.append(account_value)
                    description_part = normalize_persian_display(counterpart.get("line_description") or "").strip()
                    if description_part and description_part not in counterpart_descriptions:
                        counterpart_descriptions.append(description_part)
                party_value = (item.get("cash_party_name_snapshot") or item.get("party_name_snapshot")
                               or ("، ".join(counterpart_parties) if counterpart_parties else ""))
                detail_parts = []
                if item.get("cash_transaction_description"):
                    detail_parts.append("شرح ثبت‌شده: {}".format(item.get("cash_transaction_description")))
                explicit_expense_title = normalize_persian_display(
                    item.get("cash_transaction_expense_account_title") or ""
                ).strip()
                if explicit_expense_title:
                    detail_parts.append("سرفصل هزینه: {}".format(explicit_expense_title))
                expense_accounts = [
                    line.get("account_name_snapshot") for line in counterpart_lines
                    if str(line.get("account_type") or "").lower() in ("expense", "other_expense", "cost")
                    and line.get("account_name_snapshot")
                ]
                if expense_accounts:
                    expense_titles = list(dict.fromkeys(normalize_persian_display(value) for value in expense_accounts))
                    if explicit_expense_title:
                        expense_titles = [value for value in expense_titles if value != explicit_expense_title]
                    if expense_titles:
                        detail_parts.append("حساب‌های هزینه مقابل: {}".format("، ".join(expense_titles)))
                elif counterpart_accounts and not party_value:
                    detail_parts.append("حساب مقابل: {}".format("، ".join(counterpart_accounts)))
                if counterpart_descriptions:
                    detail_parts.append("جزئیات سند: {}".format("؛ ".join(counterpart_descriptions)))
                if not detail_parts and description_value:
                    detail_parts.append(str(description_value))
                details_value = " | ".join(dict.fromkeys(str(part).strip() for part in detail_parts if str(part).strip()))
                actor_id = item.get("cash_transaction_created_by_user_id") or item.get("created_by_user_id")
                recorded_at = item.get("cash_transaction_created_at") or item.get("created_at")
                registered_by, registered_at = record_audit_display({
                    "created_by_user_id": actor_id, "created_at": recorded_at,
                }, self.user_display_name_resolver)
                asset_counterparts = [normalize_persian_display(line.get("account_name_snapshot") or "").strip()
                                      for line in counterpart_lines
                                      if str(line.get("account_type") or "").lower() in
                                      ("asset", "cash", "bank", "cashbox", "current_asset")
                                      and line.get("account_name_snapshot")]
                asset_counterparts = list(dict.fromkeys(value for value in asset_counterparts if value))
                counterpart_account = "، ".join(asset_counterparts)
                reference_value = (item.get("cash_transaction_reference_no")
                                   or item.get("reference_no") or item.get("source_document_no_snapshot") or "")
                movement_title = self._movement_type_title(str(item.get("source_type") or ""), item)
                result.append({
                    "date": normalize_persian_display(item.get("jalali_date") or self._format_date(item.get("gregorian_date"))),
                    "registered_by": normalize_persian_display(registered_by),
                    "registered_at": normalize_persian_display(registered_at),
                    "account_id": account_id,
                    "account": account_title,
                    "source_account": account_title if outflow > 0 else counterpart_account,
                    "destination_account": account_title if inflow > 0 else counterpart_account,
                    "reference": normalize_persian_display(reference_value),
                    "amount_numeric": max(inflow, outflow),
                    "amount": format_decimal_persian(max(inflow, outflow)),
                    "journal": str(item.get("journal_no") or ""),
                    "party": normalize_persian_display(party_value or ""),
                    "source": normalize_persian_display(source_value),
                    "source_type": str(item.get("source_type") or ""),
                    "movement_type": movement_title,
                    "description": normalize_persian_display(description_value),
                    "details": normalize_persian_display(details_value),
                    "inflow_numeric": inflow, "outflow_numeric": outflow,
                    "balance_numeric": int(item.get("running_balance_minor") or 0),
                    "inflow": format_decimal_persian(inflow),
                    "outflow": format_decimal_persian(outflow),
                    "balance": format_decimal_persian(item.get("running_balance_minor") or 0),
                    "journal_id": str(item.get("journal_id") or ""),
                    "sort_date": str(item.get("gregorian_date") or ""),
                    "is_cheque_event": False,
                    "search_blob": " ".join(str(item.get(key) or "") for key in (
                        "journal_no", "party_name_snapshot", "source_document_no_snapshot",
                        "source_type", "line_description", "journal_description",
                        "cash_transaction_reference_no", "cash_transaction_no")),
                })
            if self.include_cheque_events and kind == "bank":
                for event in self.cheque_service.list_bank_activity_events(account_id, start_date, end_date):
                    event_date = str(event.get("event_date") or "")
                    amount_minor = int(event.get("amount_minor") or 0)
                    currency = str(event.get("currency_code") or self.currency_code).upper()
                    status_titles = {
                        "received": "دریافت‌شده", "in_clearing": "در جریان وصول",
                        "collected": "وصول‌شده", "collected_cash": "وصول نقدی‌شده",
                        "returned": "برگشتی", "returned_delivered": "عودت داده‌شده",
                        "issued": "صادرشده", "paid": "پاس‌شده", "cancelled": "باطل‌شده",
                        "transferred": "منتقل‌شده",
                    }
                    status_title = status_titles.get(str(event.get("status") or ""), str(event.get("status") or "ثبت‌شده"))
                    cheque_no = str(event.get("cheque_number") or "")
                    event_title = str(event.get("event_title") or "رویداد چک")
                    party_name = normalize_persian_display(event.get("party_name_snapshot") or "")
                    description_parts = [event_title, "شماره چک {}".format(cheque_no),
                                         "مبلغ {}".format(rtl_money_text(format_decimal_persian(amount_minor), CURRENCY_TITLES.get(currency, currency))),
                                         "وضعیت {}".format(status_title)]
                    if event.get("bank_name"):
                        description_parts.append(str(event.get("bank_name")))
                    if event.get("reference_no"):
                        description_parts.append("پیگیری {}".format(event.get("reference_no")))
                    if event.get("note"):
                        description_parts.append(str(event.get("note")))
                    event_journal_id = str(event.get("journal_id") or "")
                    event_journal = self.accounting_service.get_journal(event_journal_id) if event_journal_id else None
                    event_journal_no = str((event_journal or {}).get("journal_no") or "")
                    try:
                        event_balance = int(self.accounting_service.get_account_balance(
                            link.get("ledger_account_id"), self.currency_code,
                            end_date=event_date,
                        ).get("normal_balance_minor") or 0)
                    except Exception:
                        event_balance = 0
                    event_actor, event_registered_at = record_audit_display({
                        "actor_user_id": event.get("actor_user_id") or event.get("created_by_user_id"),
                        "occurred_at": event.get("occurred_at") or event.get("created_at") or event_date,
                    }, self.user_display_name_resolver)
                    result.append({
                        "date": self._format_date(event_date),
                        "registered_by": event_actor,
                        "registered_at": event_registered_at,
                        "account_id": account_id,
                        "account": account_title,
                        "source_account": account_title if str(event.get("direction") or "") == "issued" else "",
                        "destination_account": account_title if str(event.get("direction") or "") != "issued" else "",
                        "reference": normalize_persian_display(event.get("reference_no") or ""),
                        "amount_numeric": 0,
                        "amount": "—",
                        "journal": event_journal_no,
                        "party": party_name,
                        "source": "سوابق چک", "source_type": "cheque_event",
                        "movement_type": "رویدادهای چک",
                        "description": normalize_persian_display(" | ".join(description_parts)),
                        "details": normalize_persian_display(event.get("note") or ""),
                        # Cheque lifecycle items are informative annotations, not cash movements.
                        # The linked journal, where present, is already represented above.
                        "inflow_numeric": 0, "outflow_numeric": 0,
                        "balance_numeric": event_balance,
                        "inflow": "—", "outflow": "—",
                        "balance": format_decimal_persian(event_balance),
                        "journal_id": event_journal_id,
                        "sort_date": event_date,
                        "is_cheque_event": True,
                        "search_blob": " ".join(str(value or "") for value in (
                            cheque_no, event_title, party_name, event.get("bank_name"),
                            status_title, event.get("reference_no"), event.get("note"),
                        )),
                    })
        result.sort(key=lambda row: (row.get("sort_date") or to_standard_digits(row["date"]),
                                     row.get("journal") or "", row.get("is_cheque_event", False)), reverse=True)
        return result, totals

    @staticmethod
    def _format_date(value):
        if not value:
            return ""
        try:
            return format_jalali(date.fromisoformat(str(value)[:10]), persian_digits=True)
        except Exception:
            return normalize_persian_display(value)

    def refresh(self):
        return self.apply_filters(show_errors=False, navigate=(self.page_mode == "results"))

    def apply_filters(self, show_errors=True, navigate=True):
        try:
            start_date = _financial_report_iso_date(self.from_var.get())
            end_date = _financial_report_iso_date(self.to_var.get())
            if start_date and end_date and start_date > end_date:
                raise ValueError("تاریخ شروع نباید بعد از تاریخ پایان باشد.")
            rows, totals = self._base_rows(start_date, end_date)
        except Exception as exc:
            if show_errors:
                messagebox.showwarning("بررسی گزارش", str(exc), parent=self.frame)
            rows = []
            self.rows = []
            totals = {"opening": 0, "inflow": 0, "outflow": 0, "closing": 0}
        query = normalize_persian_display(self.search_var.get(), convert_digits=False).casefold().strip()
        party_query = normalize_persian_display(
            self.party_filter_var.get(), convert_digits=False
        ).casefold().strip()
        if query:
            rows = [row for row in rows if query in row["search_blob"].casefold()]
        if party_query:
            rows = [row for row in rows if party_query in str(row.get("party") or "").casefold()]
        reference_query = to_standard_digits(normalize_persian_display(
            self.reference_filter_var.get(), convert_digits=False)).casefold().strip()
        if reference_query:
            rows = [row for row in rows if reference_query in to_standard_digits(
                str(row.get("reference") or "")).casefold()
                or reference_query in to_standard_digits(str(row.get("search_blob") or "")).casefold()]
        amount_query = to_standard_digits(self.amount_filter_var.get()).strip()
        if amount_query:
            amount_clean = amount_query.replace(",", "").replace("٬", "").replace(" ", "")
            if not amount_clean.isdigit():
                if show_errors:
                    messagebox.showwarning("بررسی مبلغ", "مبلغ را فقط با رقم وارد کنید.", parent=self.frame)
                return False
            amount_value = int(amount_clean)
            rows = [row for row in rows if int(row.get("amount_numeric") or 0) == amount_value]
        source_filter = self.source_account_filter_var.get()
        if source_filter and source_filter != "همه حساب‌ها":
            rows = [row for row in rows if source_filter.casefold() in str(row.get("source_account") or "").casefold()]
        destination_filter = self.destination_account_filter_var.get()
        if destination_filter and destination_filter != "همه حساب‌ها":
            rows = [row for row in rows if destination_filter.casefold() in str(row.get("destination_account") or "").casefold()]
        movement_type = self.movement_type_var.get()
        if movement_type and movement_type != "همه عملیات":
            rows = [row for row in rows if row.get("movement_type") == movement_type]
        self.rows = rows
        filtered_totals = {
            "opening": totals["opening"],
            "inflow": sum(row["inflow_numeric"] for row in self.rows),
            "outflow": sum(row["outflow_numeric"] for row in self.rows),
            # Closing balance is the ending GL balance per selected account,
            # not the sum of balances on rows surviving a text search.
            "closing": totals["closing"],
        }
        self.totals = filtered_totals
        type_totals = {key: 0 for key in self.type_summary_vars}
        # One journal can appear once for each bank involved in an internal
        # transfer. Count each operation once in the category summary.
        grouped = {}
        for row in self.rows:
            movement = row.get("movement_type") or "سایر عملیات"
            category = movement if movement in ("انتقال داخلی", "انتقال به شخص", "واریز و برداشت") else "سایر گردش‌ها"
            identity = str(row.get("journal_id") or "row:{}".format(id(row)))
            grouped.setdefault((category, identity), 0)
            grouped[(category, identity)] = max(grouped[(category, identity)], int(row.get("amount_numeric") or 0))
        for (category, _identity), amount_value in grouped.items():
            type_totals[category] += amount_value
        for key, variable in self.type_summary_vars.items():
            variable.set(format_decimal_persian(type_totals.get(key, 0)))
        self.type_totals = type_totals
        self.summary_vars["مانده ابتدای دوره"].set(format_decimal_persian(filtered_totals["opening"]))
        self.summary_vars["جمع ورودی"].set(format_decimal_persian(filtered_totals["inflow"]))
        self.summary_vars["جمع خروجی"].set(format_decimal_persian(filtered_totals["outflow"]))
        self.summary_vars["مانده پایان دوره"].set(format_decimal_persian(filtered_totals["closing"]))
        if navigate:
            self._show_results_page()
        if self.page_mode == "results":
            self._render()
        status_text = "{} ردیف نمایش داده شد؛ جمع‌های مالی فقط از دفترکل قطعی محاسبه می‌شوند.".format(
            format_decimal_persian(len(self.rows)))
        if self.include_cheque_events:
            status_text += " رویدادهای چک صرفاً اطلاع‌رسانی هستند و دوباره در جمع ورودی/خروجی محاسبه نمی‌شوند."
        status_text += " واحد پول: {}".format(self.currency_title)
        if getattr(self, "truncated_entries", False):
            status_text += " برای مشاهده سوابق بیشتر، بازه تاریخ را محدود کنید؛ فهرست هر حساب به سقف نمایش رسیده است."
        self.status_var.set(status_text)
        return True

    def clear_filters(self):
        self.kind_var.set(self.initial_kind)
        self.account_var.set("همه حساب‌ها")
        if self.selected_account_id:
            selected_label = next((label for label, account_id in self.account_labels.items()
                                   if account_id == self.selected_account_id), None)
            if selected_label:
                self.account_var.set(selected_label)
        self.from_var.set(self.initial_start_date)
        self.to_var.set(self.initial_end_date)
        self.search_var.set("")
        self.party_filter_var.set("")
        self.movement_type_var.set("همه عملیات")
        self.reference_filter_var.set("")
        self.amount_filter_var.set("")
        self.source_account_filter_var.set("همه حساب‌ها")
        self.destination_account_filter_var.set("همه حساب‌ها")
        self._build_filters_page()
        self.apply_filters(show_errors=False, navigate=False)

    def _render(self):
        if self.tree is None:
            return
        self.tree.delete(*self.tree.get_children())
        for index, row in enumerate(self.rows, 1):
            row["rowno"] = format_decimal_persian(index)
            values = (
                row["date"], row.get("movement_type", "—"), row.get("source_account", "—"),
                row.get("destination_account", "—"), row.get("reference", "—"), row.get("amount", "—"),
                row.get("registered_by", "—"), row.get("registered_at", "—"), row["account"],
                row["journal"], row["party"], row["source"], row["description"],
                row.get("details", ""), row["inflow"], row["outflow"], row["balance"],
                format_decimal_persian(index),
            )
            insert_kodkhoda_row(self.tree, "", "end", values=values)
        if self.rows:
            self.empty_label.place_forget()
        else:
            self.empty_label.place(relx=0.5, rely=0.5, anchor="center")

    def clear_filters(self):
        self.kind_var.set(self.initial_kind)
        self.account_var.set("همه حساب‌ها")
        self.from_var.set("")
        self.to_var.set("")
        self.search_var.set("")
        self.refresh()

    def _on_transaction_double_click(self, event=None):
        if event is not None:
            iid = self.tree.identify_row(event.y)
            if not iid:
                return "break"
            self.tree.selection_set(iid)
            self.tree.focus(iid)
        self._show_journal_detail()
        return "break"

    def _show_journal_detail(self, _event=None):
        selection = self.tree.selection()
        if not selection:
            return
        index = self.tree.index(selection[0])
        if index < 0 or index >= len(self.rows):
            return
        row = self.rows[index]
        journal = self.accounting_service.get_journal(row.get("journal_id")) if row.get("journal_id") else None
        detail = tk.Toplevel(self.window)
        detail.title("جزئیات سند حسابداری")
        detail.configure(bg=self.colors["background"])
        detail.transient(self.window)
        detail.geometry("760x500")
        build_kodkhoda_header(detail, "جزئیات سند حسابداری", self.font_family, self.theme_name)
        detail_body = tk.Frame(detail, bg=self.colors["background"])
        detail_body.pack(fill="both", expand=True, padx=10, pady=6)
        detail_canvas = tk.Canvas(detail_body, bg=self.colors["background"],
                                  highlightthickness=0, borderwidth=0)
        detail_scroll = ttk.Scrollbar(detail_body, orient="vertical", command=detail_canvas.yview)
        detail_canvas.configure(yscrollcommand=detail_scroll.set)
        detail_scroll.pack(side="right", fill="y")
        detail_canvas.pack(side="left", fill="both", expand=True)
        meta = tk.Frame(detail_canvas, bg=self.colors["surface"], padx=10, pady=8)
        meta_window = detail_canvas.create_window((0, 0), window=meta, anchor="nw")
        meta.bind("<Configure>", lambda _event: detail_canvas.configure(
            scrollregion=detail_canvas.bbox("all")))
        detail_canvas.bind("<Configure>", lambda event: detail_canvas.itemconfigure(
            meta_window, width=event.width))
        bind_mousewheel_scrolling(detail_canvas, detail_body, axis="y")
        details = (
            ("شماره سند", row["journal"]), ("تاریخ عملیات", row["date"]),
            ("نوع عملیات", row.get("movement_type", "—")),
            ("حساب مبدأ", row.get("source_account", "—")),
            ("حساب مقصد", row.get("destination_account", "—")),
            ("شماره پیگیری", row.get("reference", "—")),
            ("مبلغ عملیات", format_decimal_persian(row.get("amount_numeric") or 0)),
            ("ورودی", format_decimal_persian(row.get("inflow_numeric") or 0)),
            ("خروجی", format_decimal_persian(row.get("outflow_numeric") or 0)),
            ("مانده پس از عملیات", format_decimal_persian(row.get("balance_numeric") or 0)),
            ("صندوق / بانک", row["account"]), ("طرف حساب", row["party"]),
            ("سند مرتبط", row["source"]),
            ("ثبت‌کننده", row.get("registered_by", "—")),
            ("تاریخ و ساعت ثبت", row.get("registered_at", "—")),
            ("شرح ثبت‌شده", row.get("description", "—")),
            ("بابت / جزئیات تکمیلی", row.get("details", "—")),
        )
        for label, value in details:
            tk.Label(meta, text=label, font=(self.font_family, 8, "bold"),
                     bg=self.colors["surface"], fg=self.colors["muted"], anchor="e").pack(fill="x")
            tk.Label(meta, text=value or "—", font=(self.font_family, 9),
                     bg=self.colors["surface"], fg=self.colors["text"], anchor="e").pack(fill="x", pady=(0, 4))
        if journal:
            lines = tk.Text(detail, height=10, wrap="word", font=(self.font_family, 9),
                            bg=self.colors["surface"], fg=self.colors["text"], relief="solid", bd=1)
            lines.pack(fill="both", expand=True, padx=10, pady=6)
            lines.tag_configure("rtl", justify="right")
            for line in journal.get("lines", ()):
                lines.insert("end", rtl_plain_paren_text("{} | بدهکار {} | بستانکار {}\n".format(
                    normalize_persian_display(line.get("account_name_snapshot") or line.get("account_name") or ""),
                    format_decimal_persian(line.get("debit_minor") or 0),
                    format_decimal_persian(line.get("credit_minor") or 0),
                )), "rtl")
            lines.configure(state="disabled")
        action_row = tk.Frame(detail, bg=self.colors["background"])
        action_row.pack(fill="x", padx=10, pady=8)
        attachment_service = getattr(self.window, "_rasme_attachment_service", None)
        if attachment_service is not None and row.get("journal_id"):
            from rasme_kasebi_persian.ui.attachments_dialog import open_attachment_manager
            build_kodkhoda_button(
                action_row, "رسیدها و پیوست‌ها",
                lambda: open_attachment_manager(
                    detail, attachment_service, "accounting_journal", row.get("journal_id"),
                    actor_user_id="", font_family=self.font_family, theme_name=self.theme_name,
                    document_label="سند بانکی {}".format(row.get("journal") or ""),
                ), self.font_family, self.theme_name,
            ).pack(side="right", padx=3)
        build_kodkhoda_button(action_row, "بستن", detail.destroy, self.font_family,
                              self.theme_name, primary=True).pack(side="right", padx=3)
        fit_toplevel_to_screen(detail, 760, 500, min_width=600, min_height=360)

    def export_excel(self):
        path = filedialog.asksaveasfilename(
            parent=self.window, title="ذخیره {} در اکسل".format(self.report_title),
            defaultextension=".xlsx", initialfile="{}.xlsx".format(self.report_title),
            filetypes=(("فایل اکسل", "*.xlsx"),),
        )
        if not path:
            return
        ordered_keys = tuple(reversed(self.COLUMNS))
        headers = tuple(self.HEADINGS[key] for key in ordered_keys)
        rows = [tuple(row.get(key, "—") for key in ordered_keys) for row in self.rows]
        footer = "{} | واحد پول: {} | جمع‌های مالی از اسناد قطعی دفترکل محاسبه شده‌اند.".format(
            FOOTER_TEXT, self.currency_title)
        footer += " | جمع عملیات انتقال داخلی: {}".format(self.type_summary_vars["انتقال داخلی"].get())
        footer += " | جمع عملیات انتقال به شخص: {}".format(self.type_summary_vars["انتقال به شخص"].get())
        footer += " | جمع عملیات واریز و برداشت: {}".format(self.type_summary_vars["واریز و برداشت"].get())
        footer += " | جمع سایر گردش‌ها: {}".format(self.type_summary_vars["سایر گردش‌ها"].get())
        footer += " | فیلترها: {} / {} / {} / {}".format(
            self.movement_type_var.get(), self.source_account_filter_var.get(),
            self.destination_account_filter_var.get(), self.reference_filter_var.get() or "همه شماره‌ها")
        if self.include_cheque_events:
            footer += " | رویدادهای چک فقط اطلاع‌رسانی هستند و دوباره‌شماری نمی‌شوند."
        try:
            write_xlsx(path, self.report_title[:31], headers, rows, self.colors, footer_text=footer)
            with zipfile.ZipFile(path, "r") as workbook:
                bad_member = workbook.testzip()
                if bad_member:
                    raise ValueError("ساختار فایل اکسل ناقص است: {}".format(bad_member))
                required = {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"}
                if not required.issubset(set(workbook.namelist())):
                    raise ValueError("ساختار استاندارد فایل اکسل کامل نیست.")
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            messagebox.showerror("خطا در خروجی اکسل", "ذخیره گزارش ناموفق بود.\n{}".format(exc), parent=self.window)
            return
        self.status_var.set("فایل اکسل {} ذخیره شد.".format(self.report_title))

    def _open_printable_report(self, purpose="print"):
        """Build the branded A4 landscape report and hand it to the local print dialog."""
        from rasme_kasebi_persian.ui.operational_reports import build_operational_report_html
        from rasme_kasebi_persian.ui.local_printing import open_local_html_file
        from rasme_kasebi_persian.ui.report_output_utils import save_html_report_as_pdf
        ordered_keys = tuple(reversed(self.COLUMNS))
        headers = tuple((key, self.HEADINGS[key]) for key in ordered_keys)
        rows = []
        for index, row in enumerate(self.rows, 1):
            item = dict(row)
            item["rowno"] = format_decimal_persian(index)
            rows.append(item)
        filter_summary = [
            ("نوع حساب", self.kind_var.get()),
            ("حساب انتخاب‌شده", self.account_var.get()),
            ("طرف حساب", self.party_filter_var.get().strip() or "همه"),
            ("نوع گردش", self.movement_type_var.get() or "همه عملیات"),
            ("حساب مبدأ", self.source_account_filter_var.get() or "همه حساب‌ها"),
            ("حساب مقصد", self.destination_account_filter_var.get() or "همه حساب‌ها"),
            ("شماره پیگیری", self.reference_filter_var.get().strip() or "همه"),
            ("مبلغ", self.amount_filter_var.get().strip() or "همه"),
            ("جست‌وجو", self.search_var.get().strip() or "همه"),
            ("از تاریخ", self.from_var.get() or "از ابتدا"),
            ("تا تاریخ", self.to_var.get() or "تا امروز"),
            ("واحد پول", self.currency_title),
            ("مانده ابتدای دوره", self.summary_vars["مانده ابتدای دوره"].get()),
            ("جمع ورودی", self.summary_vars["جمع ورودی"].get()),
            ("جمع خروجی", self.summary_vars["جمع خروجی"].get()),
            ("انتقال داخلی", self.type_summary_vars["انتقال داخلی"].get()),
            ("انتقال به شخص", self.type_summary_vars["انتقال به شخص"].get()),
            ("واریز و برداشت", self.type_summary_vars["واریز و برداشت"].get()),
            ("سایر گردش‌ها", self.type_summary_vars["سایر گردش‌ها"].get()),
            ("مانده پایان دوره", self.summary_vars["مانده پایان دوره"].get()),
        ]
        try:
            html_report = build_operational_report_html(
                self.report_title, headers, rows, self.theme_name,
                filter_summary=filter_summary,
            )
            if purpose == "pdf":
                suggested_name = "{}.pdf".format(str(self.report_title or "گزارش مالی").replace("/", "-")[:80])
                saved = save_html_report_as_pdf(
                    self.window, self.report_title, html_report, suggested_filename=suggested_name,
                )
                if saved:
                    self.status_var.set("فایل PDF گزارش مالی ذخیره شد.")
                return saved
            report_dir = Path(tempfile.gettempdir()) / "RasmeKasebi" / "reports"
            report_dir.mkdir(parents=True, exist_ok=True)
            report_name = "bank_report.html" if self.report_title == "گزارش بانک" else "cash_bank_turnover.html"
            report_path = report_dir / report_name
            report_path.write_text(html_report, encoding="utf-8")
            opened = open_local_html_file(report_path)
            if opened is False:
                raise OSError("پنجره پیش‌نمایش چاپ باز نشد.")
            self.status_var.set("پیش‌نمایش چاپ باز شد؛ برای چاپ کاغذی ادامه دهید.")
            return True
        except Exception as exc:
            messagebox.showerror("چاپ گزارش", "ساخت گزارش چاپی ناموفق بود.\nجزئیات: {}".format(str(exc)[:500]), parent=self.window)
            return False

    def print_report(self):
        return self._open_printable_report("print")

    def save_pdf(self):
        """Open the print dialog with explicit guidance for the Save as PDF destination."""
        return self._open_printable_report("pdf")

    def open_print_preview(self):
        return self.print_report()

    def close(self):
        try:
            self.frame.destroy()
        finally:
            if self.on_close:
                self.on_close()


def _open_cash_bank_turnover_dialog(parent, financial_setup_service, accounting_service,
                                      account_id, account_title, font_family, theme_name,
                                      start_date="", end_date=""):
    """Open a focused, period-filterable statement for one selected cash/bank account."""
    if not account_id:
        return None
    dialog = tk.Toplevel(parent)
    dialog.title("گردش حساب - {}".format(normalize_persian_display(account_title or "")))
    dialog.configure(bg=theme_colors(theme_name)["background"])
    dialog.transient(parent)
    dialog.geometry("1420x780")
    report = FinancialAccountTurnoverReportFrame(
        dialog, financial_setup_service, accounting_service, font_family, theme_name,
        on_close=dialog.destroy, selected_account_id=account_id,
        start_date=start_date, end_date=end_date,
    )
    fit_toplevel_to_screen(dialog, 1420, 780, min_width=900, min_height=560)
    return report


class FinancialAccountsSummaryFrame(object):
    """Current cash/bank position, reconciled to each linked GL account."""

    COLUMNS = ("opening", "inflow", "outflow", "balance", "number", "bank", "kind", "title", "rowno")
    HEADINGS = {
        "opening": "مانده افتتاحیه", "inflow": "جمع دریافت‌ها / ورودی", "outflow": "جمع پرداخت‌ها / خروجی",
        "balance": "موجودی فعلی", "number": "شماره حساب / شبا / کد صندوق", "bank": "بانک",
        "kind": "نوع حساب", "title": "عنوان حساب", "rowno": "ردیف",
    }
    WIDTHS = {"opening": 100, "inflow": 110, "outflow": 110, "balance": 115,
              "number": 155, "bank": 100, "kind": 80, "title": 145, "rowno": 42}

    def __init__(self, parent, financial_setup_service, accounting_service,
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی", on_close=None):
        self.parent = parent
        self.window = parent.winfo_toplevel()
        self.financial_setup_service = financial_setup_service
        self.accounting_service = accounting_service
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_close = on_close
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self.accounts = self.financial_setup_service.get_accounts(active_only=True)
        self.links = {str(item.get("financial_account_id")): item
                      for item in self.accounting_service.list_financial_account_links()}
        settings = self.financial_setup_service.get_settings() or {}
        self.currency_code = str(settings.get("base_currency") or "IRT")
        self.currency_title = CURRENCY_TITLES.get(self.currency_code, self.currency_code)
        self.rows = []
        self._build()
        self.refresh()

    def _build(self):
        self.header = build_kodkhoda_header(
            self.frame, "خلاصه وضعیت صندوق‌ها و بانک‌ها", self.font_family, self.theme_name,
            height=UI_METRICS["form_header_height"],
        )
        self.cards = tk.Frame(self.frame, bg=self.colors["background"])
        self.cards.pack(fill="x", padx=6, pady=4)
        self.card_vars = {}
        for key, title in (("cash", "موجودی صندوق‌ها"), ("bank", "موجودی حساب‌های بانکی"),
                           ("total", "جمع کل وجوه ثبت‌شده")):
            card = tk.Frame(self.cards, bg=self.colors["surface"],
                            highlightbackground=self.colors["border"], highlightthickness=1)
            card.pack(side="right", fill="x", expand=True, padx=4)
            tk.Label(card, text=title, font=(self.font_family, 9, "bold"),
                     bg=self.colors["surface"], fg=self.colors["muted"], anchor="e").pack(fill="x", padx=8, pady=(6, 2))
            var = tk.StringVar(value="۰")
            self.card_vars[key] = var
            tk.Label(card, textvariable=var, font=(self.font_family, 12, "bold"),
                     bg=self.colors["surface"], fg=self.colors["navy"], anchor="e").pack(fill="x", padx=8, pady=(2, 7))
        tk.Label(self.frame, text="موجودی‌ها بر اساس مانده حساب‌های متصل به دفترکل و اسناد قطعی محاسبه می‌شوند.",
                 font=(self.font_family, 8), bg=self.colors["background"],
                 fg=self.colors["muted"], anchor="e").pack(fill="x", padx=10, pady=(0, 4))
        section = build_kodkhoda_section(
            self.frame, "وضعیت هر صندوق و حساب بانکی", self.font_family, self.theme_name, padx=6, pady=2,
        )
        host = section.content
        host.pack(fill="both", expand=True, padx=2, pady=2)
        style, _ = configure_kodkhoda_treeview(self.window, self.font_family,
                                               self.theme_name, style_prefix="CashBankSummary")
        self.tree = ttk.Treeview(host, columns=self.COLUMNS, displaycolumns=self.COLUMNS,
                                 show="headings", style=style, height=14)
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        for col in self.COLUMNS:
            self.tree.heading(col, text=self.HEADINGS[col], anchor="e")
            self.tree.column(col, width=self.WIDTHS[col], minwidth=55,
                             anchor="e", stretch=True)
        ybar = ttk.Scrollbar(host, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ybar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        ybar.grid(row=0, column=1, sticky="ns")
        make_treeview_responsive(
            self.tree, self.WIDTHS, min_width=48,
            anchors={"rowno": "center"},
        )
        host.grid_rowconfigure(0, weight=1)
        host.grid_columnconfigure(0, weight=1)
        self.tree.bind("<Double-1>", self._open_account_turnover_from_summary)
        self.empty_label = tk.Label(host, text="صندوق یا حساب بانکی فعالی برای نمایش پیدا نشد.",
                                    font=(self.font_family, 9), bg=self.colors["surface"],
                                    fg=self.colors["muted"], anchor="center")
        self.empty_label.place(relx=0.5, rely=0.5, anchor="center")
        footer = tk.Frame(self.frame, bg=self.colors["background"])
        footer.pack(fill="x", padx=6, pady=(2, 5))
        self.status_var = tk.StringVar(value="مبنای محاسبه: دفترکل قطعی")
        tk.Label(footer, textvariable=self.status_var, font=(self.font_family, 8),
                 bg=self.colors["background"], fg=self.colors["muted"], anchor="e").pack(side="left", fill="x", expand=True)
        actions = tk.Frame(footer, bg=self.colors["background"])
        actions.pack(side="right")
        build_kodkhoda_button(actions, "به‌روزرسانی", self.refresh,
                              self.font_family, self.theme_name).pack(side="right", padx=2)
        build_kodkhoda_button(actions, "چاپ / ذخیره PDF", self.print_report,
                              self.font_family, self.theme_name).pack(side="right", padx=2)
        build_kodkhoda_button(actions, "Excel", self.export_excel,
                              self.font_family, self.theme_name).pack(side="right", padx=2)
        build_kodkhoda_button(actions, "بستن", self.close, self.font_family,
                              self.theme_name, primary=True).pack(side="right", padx=2)

    def _open_account_turnover_from_summary(self, event=None):
        if event is not None:
            iid = self.tree.identify_row(event.y)
            if not iid:
                return "break"
            self.tree.selection_set(iid)
            self.tree.focus(iid)
        selection = self.tree.selection()
        if not selection:
            return "break"
        index = self.tree.index(selection[0])
        if index < 0 or index >= len(self.rows):
            return "break"
        row = self.rows[index]
        if not row.get("linked", True) or not row.get("account_id"):
            messagebox.showinfo("گردش حساب", "این حساب هنوز به دفترکل متصل نشده است.", parent=self.window)
            return "break"
        _open_cash_bank_turnover_dialog(
            self.window, self.financial_setup_service, self.accounting_service,
            row.get("account_id"), row.get("title") or "حساب",
            self.font_family, self.theme_name,
        )
        return "break"

    def refresh(self):
        self.rows = []
        cash_total = bank_total = 0
        for account in self.accounts:
            account_id = str(account.get("id") or "")
            link = self.links.get(account_id)
            if not link:
                kind_title = "صندوق" if account.get("account_kind") == "cashbox" else "حساب بانکی"
                self.rows.append({
                    "account_id": account_id,
                    "opening_numeric": int(account.get("opening_amount") or 0),
                    "inflow_numeric": 0, "outflow_numeric": 0, "balance_numeric": 0,
                    "opening": format_decimal_persian(account.get("opening_amount") or 0),
                    "inflow": "—", "outflow": "—", "balance": "اتصال دفترکل ندارد",
                    "number": to_persian_digits(normalize_persian_display(account.get("account_number") or account.get("sheba") or account.get("cashbox_code") or "")),
                    "bank": normalize_persian_display(account.get("bank_name") or ""),
                    "kind": kind_title, "title": normalize_persian_display(account.get("title") or ""),
                    "linked": False,
                })
                continue
            balance = self.accounting_service.get_account_balance(
                link.get("ledger_account_id"), self.currency_code,
            )
            statement = self.accounting_service.get_account_statement(
                link.get("ledger_account_id"), self.currency_code, limit=20000,
            )
            side = statement.get("normal_side", "debit")
            debit_movement = int(statement.get("movement_debit_minor") or 0)
            credit_movement = int(statement.get("movement_credit_minor") or 0)
            incoming = debit_movement if side == "debit" else credit_movement
            outgoing = credit_movement if side == "debit" else debit_movement
            current = int(balance.get("normal_balance_minor") or 0)
            if account.get("account_kind") == "cashbox":
                cash_total += current
                kind = "صندوق"
            else:
                bank_total += current
                kind = "حساب بانکی"
            self.rows.append({
                "account_id": account_id,
                "opening_numeric": int(account.get("opening_amount") or 0),
                "inflow_numeric": incoming, "outflow_numeric": outgoing, "balance_numeric": current,
                "opening": format_decimal_persian(account.get("opening_amount") or 0),
                "inflow": format_decimal_persian(incoming), "outflow": format_decimal_persian(outgoing),
                "balance": format_decimal_persian(current),
                "number": to_persian_digits(normalize_persian_display(account.get("account_number") or account.get("sheba") or account.get("cashbox_code") or "")),
                "bank": normalize_persian_display(account.get("bank_name") or ""),
                "kind": kind, "title": normalize_persian_display(account.get("title") or ""),
                "linked": True,
            })
        total = cash_total + bank_total
        self.card_vars["cash"].set(format_decimal_persian(cash_total))
        self.card_vars["bank"].set(format_decimal_persian(bank_total))
        self.card_vars["total"].set(format_decimal_persian(total))
        self.tree.delete(*self.tree.get_children())
        for index, row in enumerate(self.rows, 1):
            values = tuple(row[key] for key in ("opening", "inflow", "outflow", "balance", "number", "bank", "kind", "title")) + (format_decimal_persian(index),)
            insert_kodkhoda_row(self.tree, "", "end", values=values)
        if self.rows:
            self.empty_label.place_forget()
        else:
            self.empty_label.place(relx=0.5, rely=0.5, anchor="center")
        unlinked_count = sum(1 for row in self.rows if not row.get("linked", True))
        status_text = "{} حساب فعال بررسی شد. واحد پول: {}. اطلاعات بر اساس دفترکل قطعی است.".format(
            format_decimal_persian(len(self.rows)), self.currency_title)
        if unlinked_count:
            status_text += " {} حساب هنوز به دفترکل متصل نیست.".format(format_decimal_persian(unlinked_count))
        self.status_var.set(status_text)

    def export_excel(self):
        path = filedialog.asksaveasfilename(
            parent=self.window, title="ذخیره خلاصه وضعیت صندوق‌ها و بانک‌ها در اکسل",
            defaultextension=".xlsx", initialfile="خلاصه وضعیت صندوق‌ها و بانک‌ها.xlsx",
            filetypes=(("فایل اکسل", "*.xlsx"),),
        )
        if not path:
            return
        ordered_keys = tuple(reversed(self.COLUMNS))
        headers = tuple(self.HEADINGS[key] for key in ordered_keys)
        rows = []
        for index, row in enumerate(self.rows, 1):
            values = dict(row)
            values["rowno"] = format_decimal_persian(index)
            rows.append(tuple(values.get(key, "—") for key in ordered_keys))
        footer = "{} | واحد پول: {} | موجودی‌ها بر اساس دفترکل قطعی هستند.".format(
            FOOTER_TEXT, self.currency_title)
        try:
            write_xlsx(path, "خلاصه صندوق و بانک", headers, rows, self.colors, footer_text=footer)
            with zipfile.ZipFile(path, "r") as workbook:
                bad_member = workbook.testzip()
                if bad_member:
                    raise ValueError("ساختار فایل اکسل ناقص است: {}".format(bad_member))
                required = {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"}
                if not required.issubset(set(workbook.namelist())):
                    raise ValueError("ساختار استاندارد فایل اکسل کامل نیست.")
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            messagebox.showerror("خطا در خروجی اکسل", "ذخیره گزارش ناموفق بود.\n{}".format(exc), parent=self.window)
            return
        self.status_var.set("فایل اکسل خلاصه صندوق‌ها و بانک‌ها ذخیره شد.")

    def print_report(self):
        from rasme_kasebi_persian.ui.operational_reports import build_operational_report_html
        from rasme_kasebi_persian.ui.local_printing import open_local_html_file
        ordered_keys = tuple(reversed(self.COLUMNS))
        headers = tuple((key, self.HEADINGS[key]) for key in ordered_keys)
        rows = []
        for index, row in enumerate(self.rows, 1):
            item = dict(row)
            item["rowno"] = format_decimal_persian(index)
            rows.append(item)
        filter_summary = [
            ("واحد پول", self.currency_title),
            ("موجودی صندوق‌ها", self.card_vars["cash"].get()),
            ("موجودی حساب‌های بانکی", self.card_vars["bank"].get()),
            ("جمع کل وجوه", self.card_vars["total"].get()),
        ]
        html_report = build_operational_report_html(
            "خلاصه وضعیت صندوق‌ها و بانک‌ها", headers, rows, self.theme_name,
            filter_summary=filter_summary,
        )
        try:
            report_dir = Path(tempfile.gettempdir()) / "RasmeKasebi" / "reports"
            report_dir.mkdir(parents=True, exist_ok=True)
            report_path = report_dir / "cash_bank_summary.html"
            report_path.write_text(html_report, encoding="utf-8")
            open_local_html_file(report_path)
        except (OSError, ValueError) as exc:
            messagebox.showerror("چاپ گزارش", "ساخت گزارش چاپی ناموفق بود.\n{}".format(exc), parent=self.window)

    def open_print_preview(self):
        return self.print_report()

    def close(self):
        try:
            self.frame.destroy()
        finally:
            if self.on_close:
                self.on_close()
