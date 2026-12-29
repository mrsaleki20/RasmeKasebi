"""Per-user dashboard customization screen (visibility only; no business data)."""
import tkinter as tk
from tkinter import ttk, messagebox

from rasme_kasebi_persian.ui.kodkhoda_layout import theme_colors, build_kodkhoda_header
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_kasebi_persian.ui.dashboard_preferences import (
    DASHBOARD_DEFAULTS, normalize_dashboard_preferences,
)
from rasme_shared_core.cheque_alerts import normalize_cheque_alert_preferences
from rasme_shared_core.persian_text import to_standard_digits


OPTION_GROUPS = (
    ("کارت‌های شاخص و خلاصه", (
        ("metric_today_sales", "فروش امروز"),
        ("metric_consignor_payables", "استحقاق ثبت‌شده صاحبان بار"),
        ("metric_customer_receivables", "مطالبات خریداران"),
        ("metric_commission_income", "درآمد حق‌العمل"),
        ("metric_supplier_payables", "بدهی تأمین‌کنندگان"),
    )),
    ("بخش‌های اصلی داشبورد", (
        ("widget_quick_actions", "عملیات پرکاربرد"),
        ("widget_alerts", "هشدارها و اطلاعیه‌ها"),
        ("widget_stock_chart", "نمودار وضعیت موجودی کالاها"),
        ("widget_sales_chart", "نمودار روند فروش"),
        ("widget_activities", "آخرین فعالیت‌ها"),
        ("widget_recent_consignments", "وضعیت محموله‌های اخیر"),
    )),
    ("میانبرهای عملیات پرکاربرد", (
        ("action_consignment", "میانبر ثبت محموله جدید"),
        ("action_purchase", "میانبر ثبت خرید"),
        ("action_sales", "میانبر ثبت فروش"),
        ("action_cash", "میانبر دریافت و پرداخت وجه"),
    )),
    ("نوع هشدارهای قابل نمایش", (
        ("alert_consignment_drafts", "محموله‌های پیش‌نویس و تأییدنشده"),
        ("alert_sales_drafts", "فاکتورهای فروش پیش‌نویس"),
        ("alert_purchase_drafts", "فاکتورهای خرید پیش‌نویس"),
        ("alert_inventory_quarantine", "موجودی‌های قرنطینه"),
        ("alert_inventory_waste", "موجودی‌های ثبت‌شده به‌عنوان ضایعات"),
    )),
    ("هشدارها و پیگیری چک‌ها", (
        ("alert_cheque_received_due_soon", "چک دریافتی نزدیک سررسید"),
        ("alert_cheque_received_due_today", "چک دریافتی سررسید امروز"),
        ("alert_cheque_received_overdue", "چک دریافتی سررسیدگذشته"),
        ("alert_cheque_received_in_clearing", "چک دریافتی در جریان وصول"),
        ("alert_cheque_received_returned", "چک دریافتی برگشتی"),
        ("alert_cheque_issued_due_soon", "چک پرداختی نزدیک سررسید"),
        ("alert_cheque_issued_due_today", "چک پرداختی سررسید امروز"),
        ("alert_cheque_issued_overdue", "چک پرداختی سررسیدگذشته"),
        ("alert_cheque_issued_returned", "چک پرداختی برگشتی"),
        ("alert_cheque_event_in_clearing", "اعلان تحویل چک دریافتی به بانک"),
        ("alert_cheque_event_collected", "اعلان وصول واقعی چک دریافتی"),
        ("alert_cheque_event_returned", "اعلان ثبت برگشت چک"),
        ("alert_cheque_event_paid", "اعلان پرداخت واقعی چک پرداختی"),
    )),
    ("نوع فعالیت‌های قابل نمایش", (
        ("activity_consignments", "ثبت، تأیید و لغو محموله‌ها"),
        ("activity_sales", "فاکتورهای فروش"),
        ("activity_sales_returns", "برگشت از فروش"),
        ("activity_purchases", "فاکتورهای خرید"),
        ("activity_purchase_returns", "برگشت از خرید"),
        ("activity_inventory", "رویدادهای ورود و خروج انبار"),
        ("activity_cash", "دریافت‌ها و پرداخت‌ها"),
    )),
    ("گروه‌های نمودار وضعیت موجودی", (
        ("stock_seg_consigned_available", "کالای امانی و قابل برداشت"),
        ("stock_seg_store_available", "کالای خریداری‌شده فروشگاه و قابل برداشت"),
        ("stock_seg_quarantine", "موجودی قرنطینه"),
        ("stock_seg_waste", "موجودی ضایعات"),
    )),
    ("ستون‌های جدول محموله‌های اخیر", (
        ("recent_col_number", "شماره محموله"),
        ("recent_col_date", "تاریخ ورود"),
        ("recent_col_product", "نام کالا"),
        ("recent_col_owner", "صاحب بار"),
        ("recent_col_weight", "وزن خالص"),
        ("recent_col_status", "وضعیت محموله"),
    )),
)


class DashboardSettingsFrame(object):
    def __init__(self, parent, font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", preferences=None,
                 on_save=None, on_cancel=None, cheque_alert_preferences=None):
        self.parent = parent
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.preferences = normalize_dashboard_preferences(preferences)
        self.cheque_alert_preferences = normalize_cheque_alert_preferences(cheque_alert_preferences)
        self.on_save = on_save
        self.on_cancel = on_cancel
        self.variables = {}
        self.alert_day_vars = {}
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._build()

    def _build(self):
        c = self.colors
        build_kodkhoda_header(self.frame, "مدیریت داشبورد", self.font_family,
                              self.theme_name, height=54)
        host = tk.Frame(self.frame, bg=c["background"])
        host.pack(fill="both", expand=True, padx=14, pady=(8, 4))
        self.canvas = tk.Canvas(host, bg=c["background"], highlightthickness=0, borderwidth=0)
        scrollbar = ttk.Scrollbar(host, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="left", fill="y")
        self.canvas.pack(side="right", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=c["surface"],
                             highlightbackground=c["border"], highlightthickness=1)
        # Canvas coordinates begin at the physical left edge.  The body itself
        # right-aligns its Persian controls; anchoring the full-width window at NE
        # with x=0 moves almost the entire settings panel outside the viewport.
        self.canvas_window = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self.canvas_window, width=max(320, e.width - 3)))
        self.canvas.bind("<MouseWheel>", self._on_mousewheel, add="+")
        self.canvas.bind("<Button-4>", self._on_mousewheel, add="+")
        self.canvas.bind("<Button-5>", self._on_mousewheel, add="+")

        tk.Label(
            self.body,
            text="نمایش صفحهٔ اصلی را مطابق سلیقهٔ خودتان تنظیم کنید. این انتخاب‌ها فقط برای حساب کاربری فعلی ذخیره می‌شوند و اطلاعات یا دسترسی‌های نرم‌افزار را تغییر نمی‌دهند.",
            font=(self.font_family, 9), bg=c["surface"], fg=c["muted"],
            anchor="e", justify="right", wraplength=1000,
        ).pack(fill="x", padx=18, pady=(15, 8))

        for index, (group_title, options) in enumerate(OPTION_GROUPS, start=1):
            section = tk.Frame(self.body, bg=c["surface"])
            section.pack(fill="x", padx=18, pady=(7, 5))
            title_row = tk.Frame(section, bg=c["surface"])
            title_row.pack(fill="x", pady=(0, 4))
            tk.Label(title_row, text=str(index), font=(self.font_family, 9, "bold"),
                     bg=c["accent_soft"], fg=c["navy"], width=3, anchor="center").pack(side="right", padx=(0, 7))
            tk.Label(title_row, text=group_title, font=(self.font_family, 10, "bold"),
                     bg=c["surface"], fg=c["navy"], anchor="e").pack(side="right", fill="x", expand=True)
            grid = tk.Frame(section, bg=c["surface"])
            grid.pack(fill="x", padx=(8, 0))
            for col in range(2):
                grid.grid_columnconfigure(col, weight=1, uniform="dashboard-options")
            for option_index, (key, label) in enumerate(options):
                row, col = divmod(option_index, 2)
                variable = tk.BooleanVar(value=self.preferences.get(key, True))
                self.variables[key] = variable
                item, _check, _label = build_rtl_checkbox(
                    grid, label, variable, self.font_family, bg=c["surface"], fg=c["text"],
                    selectcolor=c["accent_soft"], font_size=9, padx=5, pady=1,
                )
                item.grid(row=row, column=1-col, sticky="e", padx=8, pady=3)
            tk.Frame(section, bg=c["border"], height=1).pack(fill="x", pady=(5, 1))

        day_section = tk.Frame(self.body, bg=c["surface"])
        day_section.pack(fill="x", padx=18, pady=(7, 5))
        tk.Label(day_section, text="بازهٔ یادآوری پیش از سررسید",
                 font=(self.font_family, 10, "bold"), bg=c["surface"],
                 fg=c["navy"], anchor="e").pack(fill="x", pady=(2, 5))
        day_grid = tk.Frame(day_section, bg=c["surface"])
        day_grid.pack(fill="x", padx=8)
        for column in (0, 1):
            day_grid.grid_columnconfigure(column, weight=1, uniform="cheque-alert-days")
        for key, label, column in (
            ("received_days_before", "چند روز پیش از سررسید چک دریافتی", 1),
            ("issued_days_before", "چند روز پیش از سررسید چک پرداختی", 0),
        ):
            item = tk.Frame(day_grid, bg=c["surface"])
            item.grid(row=0, column=column, sticky="e", padx=8, pady=3)
            variable = tk.StringVar(value=str(self.cheque_alert_preferences[key]))
            self.alert_day_vars[key] = variable
            tk.Label(item, text=label, font=(self.font_family, 9),
                     bg=c["surface"], fg=c["text"], anchor="e", justify="right").pack(side="right", padx=(0, 6))
            tk.Spinbox(item, from_=1, to=60, width=4, textvariable=variable,
                       justify="center", font=(self.font_family, 9)).pack(side="right")
        tk.Label(day_section, text="مقدار مجاز از ۱ تا ۶۰ روز است؛ تنظیم هر گروه فقط برای حساب کاربری فعلی ذخیره می‌شود.",
                 font=(self.font_family, 8), bg=c["surface"], fg=c["muted"],
                 anchor="e", justify="right").pack(fill="x", padx=8, pady=(3, 5))
        tk.Frame(day_section, bg=c["border"], height=1).pack(fill="x", pady=(5, 1))

        tools = tk.Frame(self.body, bg=c["surface"])
        tools.pack(fill="x", padx=18, pady=(7, 12))
        tk.Button(tools, text="نمایش همه", command=lambda: self._set_all(True),
                  font=(self.font_family, 8), bg=c["accent_soft"], fg=c["text"],
                  relief="solid", bd=1, padx=10, pady=4).pack(side="right", padx=4)
        tk.Button(tools, text="پنهان‌سازی همه", command=lambda: self._set_all(False),
                  font=(self.font_family, 8), bg=c["surface"], fg=c["text"],
                  relief="solid", bd=1, padx=10, pady=4).pack(side="right", padx=4)
        tk.Button(tools, text="بازگشت به تنظیمات پیش‌فرض", command=self._restore_defaults,
                  font=(self.font_family, 8), bg=c["surface"], fg=c["text"],
                  relief="solid", bd=1, padx=10, pady=4).pack(side="right", padx=4)

        self.action_bar = tk.Frame(self.frame, bg=c["surface"],
                                   highlightbackground=c["border"], highlightthickness=1)
        self.action_bar.pack(side="bottom", fill="x", padx=14, pady=(3, 9))
        tk.Button(self.action_bar, text="ثبت و اعمال تنظیمات", command=self.save,
                  font=(self.font_family, 9, "bold"), bg=c["accent"], fg="#FFFFFF",
                  activebackground=c["navy"], activeforeground="#FFFFFF",
                  relief="flat", padx=22, pady=7).pack(side="right", padx=(10, 8), pady=7)
        tk.Button(self.action_bar, text="انصراف", command=self.cancel,
                  font=(self.font_family, 8), bg=c["surface"], fg=c["text"],
                  relief="solid", bd=1, padx=16, pady=7).pack(side="right", padx=4, pady=7)

    def _set_all(self, value):
        for variable in self.variables.values():
            variable.set(bool(value))

    def _restore_defaults(self):
        for key, variable in self.variables.items():
            variable.set(DASHBOARD_DEFAULTS[key])
        for variable in self.alert_day_vars.values():
            variable.set("5")

    def _values(self):
        return normalize_dashboard_preferences({key: variable.get() for key, variable in self.variables.items()})

    def _alert_days_values(self):
        values = {}
        for key, variable in self.alert_day_vars.items():
            raw = to_standard_digits(str(variable.get() or "").strip())
            try:
                values[key] = max(1, min(60, int(raw)))
            except (TypeError, ValueError):
                values[key] = 5
        merged = dict(self.cheque_alert_preferences)
        merged.update(values)
        return normalize_cheque_alert_preferences(merged)

    def save(self):
        values = self._values()
        cheque_alert_values = self._alert_days_values()
        try:
            if callable(self.on_save):
                try:
                    self.on_save(values, cheque_alert_values)
                except TypeError:
                    self.on_save(values)
            messagebox.showinfo("مدیریت داشبورد", "تنظیمات اختصاصی داشبورد ذخیره شد.", parent=self.frame)
            if callable(self.on_cancel):
                self.on_cancel()
        except Exception as exc:
            try:
                messagebox.showerror("ذخیره تنظیمات داشبورد", "ذخیره انجام نشد.\n{}".format(exc), parent=self.frame)
            except tk.TclError:
                pass

    def cancel(self):
        if callable(self.on_cancel):
            self.on_cancel()

    def _on_mousewheel(self, event):
        if not self.frame.winfo_exists():
            return
        num = getattr(event, "num", None)
        if num == 4:
            delta = -1
        elif num == 5:
            delta = 1
        else:
            delta = -1 if getattr(event, "delta", 0) > 0 else 1
        self.canvas.yview_scroll(delta * 3, "units")
        return "break"
