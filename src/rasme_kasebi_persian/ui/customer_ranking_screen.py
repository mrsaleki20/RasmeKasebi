# -*- coding: utf-8 -*-
"""گزارش رتبه‌بندی و عملکرد مشتریان؛ فقط‌خواندنی و متکی به اسناد قطعی."""
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from datetime import date
from pathlib import Path
import tempfile

from rasme_kasebi_persian.core.jalali import jalali_to_gregorian, gregorian_to_jalali, to_persian_digits
from rasme_kasebi_persian.ui.date_field import build_jalali_date_input
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_header, build_kodkhoda_section, configure_kodkhoda_treeview,
    configure_kodkhoda_tree_rows, theme_colors,
)
from rasme_kasebi_persian.ui.localized_excel import write_xlsx
from rasme_shared_core.persian_text import bind_persian_input

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")

def _ascii_digits(value):
    return str(value or "").translate(_DIGITS).strip()

def _jalali_to_iso(value, field_title):
    value = _ascii_digits(value).replace('-', '/').strip()
    if not value:
        return ''
    pieces = value.split('/')
    if len(pieces) != 3:
        raise ValueError("تاریخ {} را به شکل سال/ماه/روز وارد کنید.".format(field_title))
    try:
        return jalali_to_gregorian(*(int(p) for p in pieces)).isoformat()
    except Exception:
        raise ValueError("تاریخ {} معتبر نیست.".format(field_title))

def _fa_int(value):
    try:
        value = int(value or 0)
    except (TypeError, ValueError):
        value = 0
    return to_persian_digits("{:,}".format(value).replace(',', '٬'))

class CustomerRankingFrame(tk.Frame):
    """رتبه‌بندی فروش مشتریان با محاسبهٔ فروش خالص پس از برگشت از فروش."""
    def __init__(self, master, sales_service, font_family="Vazirmatn", theme_name="آبی سرمه‌ای و فیروزه‌ای", on_back=None):
        super().__init__(master, bg=theme_colors(theme_name).get('bg', '#f4f6f9'))
        self.on_back = on_back
        # The main-window router creates this frame but does not pack it for us.
        # Without this, its correctly built child widgets remain inside an
        # unmanaged frame and the destination page appears completely blank.
        self.pack(fill="both", expand=True)
        self.sales_service = sales_service
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.rows = []
        self._build()
        self.refresh()

    def _build(self):
        build_kodkhoda_header(self, "رتبه‌بندی و عملکرد مشتریان", self.font_family, self.theme_name)
        if callable(self.on_back):
            self.club_back_footer = tk.Frame(self, bg=self.colors.get('bg', '#f4f6f9'))
            self.club_back_footer.pack(side="bottom", fill="x", padx=12, pady=(3, 7))
            build_kodkhoda_button(
                self.club_back_footer, "بازگشت به باشگاه مشتریان", self.on_back,
                self.font_family, self.theme_name, width=28,
            ).pack(side="right", padx=4, pady=2)
        filters = build_kodkhoda_section(self, "فیلترهای گزارش", self.font_family, self.theme_name, padx=8, pady=5)
        grid = tk.Frame(filters.content, bg=self.colors.get('card', '#ffffff'))
        grid.pack(fill='x', padx=8, pady=5)
        self.start_var = tk.StringVar(value='')
        self.end_var = tk.StringVar(value='')
        self.search_var = tk.StringVar(value='')
        # RTL reading order: customer name occupies the former currency-filter
        # position. Currency is configured once for the whole application, so
        # a redundant selector is not shown here.
        fields = [
            ("نام مشتری", self.search_var, 2, "text"),
            ("از تاریخ شمسی", self.start_var, 1, "date"),
            ("تا تاریخ شمسی", self.end_var, 0, "date"),
        ]
        for title, var, col, field_type in fields:
            cell = tk.Frame(grid, bg=self.colors.get('card', '#ffffff'))
            # A small left margin separates the customer field from the date pair;
            # the dates themselves stay tightly grouped.
            cell_padx = (8, 0) if field_type == "text" else 0
            cell.grid(row=0, column=col, sticky='ew', padx=cell_padx, pady=3)
            tk.Label(cell, text=title, anchor='e', justify='right',
                     font=(self.font_family, 9, 'bold'),
                     bg=self.colors.get('card', '#ffffff'), fg=self.colors.get('text', '#222222')).pack(fill='x')
            if field_type == "date":
                date_input = build_jalali_date_input(
                    cell, var, self.font_family, self.theme_name, width=13,
                    clearable=True, bg=self.colors.get('card', '#ffffff'),
                )
                date_input.pack(fill='x', pady=(3, 0))
            else:
                # Keep the customer filter near one quarter of its old stretched
                # width and apply the common Persian keyboard/text normalization.
                entry = ttk.Entry(cell, textvariable=var, width=28, justify='right',
                                  font=(self.font_family, 9))
                entry.pack(fill='x', pady=(3, 0))
                bind_persian_input(entry, convert_digits=True, live=True)
        # Anchor the compact RTL filter group at the right. Date fields retain
        # their natural width; the name field no longer absorbs all free space.
        grid.grid_anchor('e')
        grid.grid_columnconfigure(0, weight=0)
        grid.grid_columnconfigure(1, weight=0)
        grid.grid_columnconfigure(2, weight=0)
        actions = tk.Frame(filters.content, bg=self.colors.get('card', '#ffffff'))
        actions.pack(fill='x', padx=10, pady=(0, 7))
        tk.Button(actions, text="اعمال فیلتر", command=self.refresh, font=(self.font_family, 9, 'bold'),
                  relief='flat', padx=12, pady=5).pack(side='right', padx=3)
        tk.Button(actions, text="پاک‌کردن فیلترها", command=self.clear_filters,
                  font=(self.font_family, 9), relief='flat', padx=10, pady=5).pack(side='right', padx=3)
        tk.Button(actions, text="خروجی اکسل", command=self.export_excel,
                  font=(self.font_family, 9), relief='flat', padx=10, pady=5).pack(side='left', padx=3)
        tk.Button(actions, text="چاپ / ذخیره PDF", command=self.print_report,
                  font=(self.font_family, 9, 'bold'), relief='flat', padx=10, pady=5).pack(side='left', padx=3)
        table_box = build_kodkhoda_section(self, "رتبه‌بندی مشتریان", self.font_family, self.theme_name, padx=8, pady=5)
        # Treeview lays columns left-to-right. Reverse the logical Persian
        # order so rank is the rightmost column in the RTL reading direction.
        logical_columns = ('rank', 'customer', 'invoices', 'gross', 'returns', 'net', 'last_date')
        columns = tuple(reversed(logical_columns))
        self.tree = ttk.Treeview(table_box.content, columns=columns, show='headings', height=16)
        labels = {'rank':'رتبه', 'customer':'نام مشتری', 'invoices':'تعداد فاکتور',
                  'gross':'مبلغ فروش', 'returns':'برگشت از فروش', 'net':'فروش خالص', 'last_date':'آخرین خرید'}
        widths = {'rank':55, 'customer':210, 'invoices':95, 'gross':140,
                  'returns':140, 'net':150, 'last_date':110}
        for col in columns:
            self.tree.heading(col, text=labels[col], anchor='e')
            self.tree.column(col, width=widths[col], minwidth=55, anchor='e', stretch=True)
        configure_kodkhoda_treeview(self.tree, self.theme_name)
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        yscroll = ttk.Scrollbar(table_box.content, orient='vertical', command=self.tree.yview)
        xscroll = ttk.Scrollbar(table_box.content, orient='horizontal', command=self.tree.xview)
        self.tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.tree.pack(fill='both', expand=True, padx=6, pady=(5, 0))
        xscroll.pack(fill='x', padx=6)
        yscroll.pack(side='right', fill='y')
        self.summary = tk.Label(self, text='', anchor='e', justify='right', font=(self.font_family, 9, 'bold'),
                                bg=self.colors.get('bg', '#f4f6f9'), fg=self.colors.get('text', '#222222'))
        self.summary.pack(fill='x', padx=12, pady=6)

    def clear_filters(self):
        self.start_var.set(''); self.end_var.set(''); self.search_var.set('')
        self.refresh()

    def refresh(self):
        try:
            start = _jalali_to_iso(self.start_var.get(), 'شروع')
            end = _jalali_to_iso(self.end_var.get(), 'پایان')
            if start and end and start > end:
                raise ValueError('تاریخ شروع نباید پس از تاریخ پایان باشد.')
            needle = self.search_var.get().strip().casefold()
            # Raw DB connections are intentionally hidden by ModuleGatedServiceProxy.
            # Ask the service layer for an authorized, read-only aggregate instead.
            result_rows = self.sales_service.list_customer_ranking_rows(
                start_date=start, end_date=end,
            )
            # The application has one configured currency. Refuse to rank
            # unlike legacy currency codes together if old data is mixed;
            # silently adding rials and tomans would produce false rankings.
            currencies = {str(item.get('currency') or '').strip() for item in result_rows}
            currencies.discard('')
            if len(currencies) > 1:
                raise ValueError(
                    'سوابق فروش بیش از یک واحد پول دارند. برای رتبه‌بندی درست، '
                    'ابتدا واحد پول اسناد قدیمی را یکسان‌سازی کنید.'
                )
            result = {
                str(item.get('customer_id') or ''): item
                for item in result_rows
            }
            # Apply the name filter only after invoice and return amounts have
            # both been aggregated, so a filter cannot split a customer's totals.
            if needle:
                result = {key: item for key, item in result.items()
                          if needle in str(item.get('customer') or '').casefold()}
            self.rows = sorted(result.values(), key=lambda r: (-int(r['net'] or 0), str(r['customer'])))
            for index, item in enumerate(self.rows, start=1):
                item['rank'] = index
            self.tree.delete(*self.tree.get_children())
            for item in self.rows:
                display_values = {
                    'rank': to_persian_digits(item['rank']),
                    'customer': item.get('customer') or '—',
                    'invoices': _fa_int(item.get('invoices')),
                    'gross': _fa_int(item.get('gross')),
                    'returns': _fa_int(item.get('returns')),
                    'net': _fa_int(item.get('net')),
                    'last_date': self._display_jalali(item.get('last')),
                }
                self.tree.insert('', 'end', values=tuple(display_values[col] for col in self.tree['columns']))
            totals = len(self.rows)
            self.summary.configure(text='تعداد ردیف‌های رتبه‌بندی: {}  |  فروش خالص پس از برگشت‌ها محاسبه شده است.'.format(to_persian_digits(totals)))
        except Exception as exc:
            messagebox.showerror('گزارش رتبه‌بندی مشتریان', str(exc), parent=self)

    @staticmethod
    def _display_jalali(iso_value):
        if not iso_value:
            return '—'
        try:
            y, m, d = gregorian_to_jalali(date.fromisoformat(str(iso_value)[:10]))
            return to_persian_digits('{:04d}/{:02d}/{:02d}'.format(y, m, d))
        except Exception:
            return to_persian_digits(str(iso_value)[:10].replace('-', '/'))

    def export_excel(self):
        if not self.rows:
            messagebox.showinfo('خروجی اکسل', 'داده‌ای برای خروجی پیدا نشد.', parent=self); return
        path = filedialog.asksaveasfilename(parent=self, title='ذخیره رتبه‌بندی مشتریان',
            defaultextension='.xlsx', filetypes=[('فایل اکسل', '*.xlsx')], initialfile='رتبه_بندی_مشتریان.xlsx')
        if not path: return
        headers = ['رتبه', 'نام مشتری', 'تعداد فاکتور', 'مبلغ فروش', 'برگشت از فروش', 'فروش خالص', 'آخرین خرید']
        rows = [[item['rank'], item['customer'], item['invoices'], item['gross'],
                 item['returns'], item['net'], self._display_jalali(item['last'])] for item in self.rows]
        try:
            write_xlsx(path, 'رتبه‌بندی مشتریان', headers, rows, self.colors,
                       footer_text='فقط فاکتورهای قطعی و فعال؛ فروش خالص پس از کسر برگشت‌های تأییدشده.')
            messagebox.showinfo('خروجی اکسل', 'فایل اکسل با موفقیت ذخیره شد.', parent=self)
        except Exception as exc:
            messagebox.showerror('خروجی اکسل', str(exc), parent=self)


    def print_report(self):
        """ساخت گزارش چاپی با قالب استاندارد، کادرهای خلاصه و جدول راست‌چین."""
        if not self.rows:
            messagebox.showinfo('چاپ گزارش', 'داده‌ای برای چاپ پیدا نشد.', parent=self)
            return
        from rasme_kasebi_persian.ui.operational_reports import build_operational_report_html
        from rasme_kasebi_persian.ui.local_printing import open_local_html_file

        headers = [
            ('rank', 'رتبه'), ('customer', 'نام مشتری'), ('invoices', 'تعداد فاکتور'),
            ('gross', 'مبلغ فروش'),
            ('returns', 'برگشت از فروش'), ('net', 'فروش خالص'), ('last_date', 'آخرین خرید'),
        ]
        rows = []
        for item in self.rows:
            rows.append({
                'rank': to_persian_digits(item.get('rank', '')),
                'customer': item.get('customer') or '—',
                'invoices': _fa_int(item.get('invoices')),
                'gross': _fa_int(item.get('gross')),
                'returns': _fa_int(item.get('returns')),
                'net': _fa_int(item.get('net')),
                'last_date': self._display_jalali(item.get('last')),
            })
        filter_summary = 'نام مشتری: {} | از تاریخ: {} | تا تاریخ: {}'.format(
            self.search_var.get().strip() or 'همه مشتریان',
            self.start_var.get().strip() or 'ابتدای دوره',
            self.end_var.get().strip() or 'امروز / انتهای داده‌های موجود',
        )
        html_report = build_operational_report_html(
            'رتبه‌بندی و عملکرد مشتریان', headers, rows, self.theme_name,
            filter_summary=filter_summary,
        )
        try:
            report_dir = Path(tempfile.gettempdir()) / 'RasmeKasebi' / 'reports'
            report_dir.mkdir(parents=True, exist_ok=True)
            report_path = report_dir / 'customer_ranking_report.html'
            report_path.write_text(html_report, encoding='utf-8')
            # Open the report silently; keep genuine failures visible below.
            open_local_html_file(report_path)
        except Exception as exc:
            messagebox.showerror('چاپ گزارش', 'ساخت گزارش چاپی ناموفق بود.\\n{}'.format(exc), parent=self)
