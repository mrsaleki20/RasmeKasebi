"""مرکز یکپارچهٔ تنظیمات سیستم با پیمایش عمودی و مسیر بازگشت از زیرصفحه‌ها."""
import tkinter as tk
from tkinter import ttk, messagebox

from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_header, build_kodkhoda_section,
    configure_rtl_combobox, theme_colors,
)
from rasme_kasebi_persian.ui.rtl_layout import apply_rtl_widget_tree
from rasme_kasebi_persian.ui.language_style import (
    LANGUAGE_STYLES, LanguageStyleStore, normalize_language_style, set_language_style,
)


# این گزینه‌ها فقط از صفحهٔ مرکزی تنظیمات سیستم در دسترس هستند، نه از منوی
# بالایی «تنظیمات». خود مجوز نرم‌افزار و صفحهٔ «درباره نرم‌افزار» در منوی جدا
# و بالایی «تنظیمات» باقی می‌مانند.
SYSTEM_SETTINGS_GROUPS = (
    ("کاربران و دسترسی", (
        ("کاربران و سطح دسترسی", "مدیریت کاربران، نقش‌ها و مجوزهای عملیاتی."),
        ("تنظیمات نشست", "تنظیم قفل خودکار و رفتار نشست کاربر فعلی."),
        ("خدمات تأیید شماره و احراز هویت", "تنظیم سرویس‌های اختیاری تأیید شماره و احراز هویت."),
    )),
    ("مدیریت اطلاعات", (
        ("روش ارزش‌گذاری موجودی", "انتخاب روش محاسبه بهای تمام‌شده کالای متعلق به فروشگاه: میانگین موزون متحرک یا FIFO."),
        ("پشتیبان‌گیری", "تهیه، بررسی و بازیابی نسخه‌های پشتیبان اطلاعات."),
        ("ورود گروهی اطلاعات", "ورود دسته‌ای اشخاص، طرف‌حساب‌ها و کالاها از فایل اکسل."),
    )),
    ("ظاهر و چاپ", (
        ("تنظیمات چاپ", "تنظیم کاغذ، حاشیه، سربرگ و اجزای چاپ اسناد."),
        ("مدیریت داشبورد", "انتخاب کارت‌ها، نمودارها و میانبرهای صفحهٔ اصلی."),
        ("پوسته ظاهری", "انتخاب رنگ و ظاهر محیط برنامه."),
        ("تنظیم فونت و اندازه نوشته", "انتخاب فونت نصب‌شده و اندازه نوشته برای حساب کاربری فعلی."),
    )),
)


class SystemSettingsFrame(object):
    def __init__(self, parent, open_page, can_open_page=None,
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                 on_close_fiscal_year=None, data_directory=None, user_id=None,
                 on_language_style_changed=None):
        self.open_page = open_page
        self.can_open_page = can_open_page or (lambda _page: True)
        self.font_family = font_family
        self.theme_name = theme_name
        self.on_close_fiscal_year = on_close_fiscal_year
        self.data_directory = data_directory
        self.user_id = user_id
        self.on_language_style_changed = on_language_style_changed
        self.language_style_store = LanguageStyleStore(data_directory, user_id)
        self.colors = theme_colors(theme_name)
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self.buttons = {}

        # کل مرکز، نه فقط یک زیرکادر، در یک بوم قابل پیمایش قرار دارد.
        viewport = tk.Frame(self.frame, bg=self.colors["background"])
        viewport.pack(fill="both", expand=True)
        viewport.grid_rowconfigure(0, weight=1)
        viewport.grid_columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(
            viewport, bg=self.colors["background"], highlightthickness=0,
            bd=0, yscrollincrement=24,
        )
        self.scrollbar = tk.Scrollbar(
            viewport, orient="vertical", command=self.canvas.yview,
        )
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        # ستون اول فضای اصلی و ستون دوم نوار پیمایشِ سمت راست است.
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbar.grid(row=0, column=1, sticky="ns")
        self.content = tk.Frame(self.canvas, bg=self.colors["background"])
        self._canvas_window = self.canvas.create_window(
            (0, 0), window=self.content, anchor="nw", tags=("system-settings-content",),
        )
        self.content.bind("<Configure>", self._on_content_configure, add="+")
        self.canvas.bind("<Configure>", self._on_canvas_configure, add="+")
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.canvas.bind(sequence, self._on_mousewheel, add="+")

        build_kodkhoda_header(
            self.content, "تنظیمات سیستم", font_family, theme_name, height=72,
        )
        intro = tk.Label(
            self.content,
            text="تنظیمات مدیریتی را از بخش‌های زیر باز کنید. این صفحه از زیرمنوی «تنظیمات» در نوار بالایی باز می‌شود؛ مدیریت مجوزها و دربارهٔ نرم‌افزار نیز در همان منو در دسترس هستند.",
            bg=self.colors["background"], fg=self.colors["muted"],
            font=(font_family, 10), anchor="e", justify="right", wraplength=950,
        )
        intro.pack(fill="x", padx=18, pady=(12, 8))

        language_section = build_kodkhoda_section(
            self.content, "سبک زبان برنامه", font_family, theme_name, padx=8, pady=8,
        )
        language_section.pack(fill="x", padx=10, pady=5)
        language_row = tk.Frame(language_section.content, bg=self.colors["surface"])
        language_row.pack(fill="x", padx=6, pady=5)
        tk.Label(
            language_row, text="سبک نوشته‌های نمایشی برنامه:",
            bg=self.colors["surface"], fg=self.colors["text"], font=(font_family, 10),
            anchor="e", justify="right",
        ).pack(side="right", padx=(8, 6), pady=4)
        self.language_style_var = tk.StringVar(value=self.language_style_store.load())
        self.language_style_combo = ttk.Combobox(
            language_row, textvariable=self.language_style_var,
            values=LANGUAGE_STYLES, state="readonly", width=22,
        )
        self.language_style_combo.pack(side="right", padx=6, pady=4)
        configure_rtl_combobox(self.language_style_combo, font_family, 9, theme_name, self.colors)
        language_button = build_kodkhoda_button(
            language_row, "ذخیره و اعمال", self._save_language_style,
            font_family, theme_name, width=16,
        )
        language_button.pack(side="right", padx=6, pady=4)
        self.language_style_status = tk.Label(
            language_section.content,
            text="رسمی و اداری: متن رسمی‌تر؛ خودمونی و عامیانه: متن ساده‌تر و محاوره‌ای‌تر.",
            bg=self.colors["surface"], fg=self.colors["muted"], font=(font_family, 9),
            anchor="e", justify="right", wraplength=850,
        )
        self.language_style_status.pack(fill="x", padx=10, pady=(0, 7))

        for group_title, page_items in SYSTEM_SETTINGS_GROUPS:
            section = build_kodkhoda_section(
                self.content, group_title, font_family, theme_name, padx=8, pady=8,
            )
            section.pack(fill="x", padx=10, pady=5)
            for page, description in page_items:
                row = tk.Frame(section.content, bg=self.colors["surface"])
                row.pack(fill="x", padx=6, pady=4)
                button = build_kodkhoda_button(
                    row, page, lambda target=page: self.open_page(target),
                    font_family, theme_name, width=29,
                )
                button.pack(side="right", padx=(0, 8), pady=2)
                permitted = bool(self.can_open_page(page))
                if not permitted:
                    button.configure(state="disabled")
                self.buttons[page] = button
                tk.Label(
                    row,
                    text=(description if permitted else description + "  (دسترسی لازم فعال نیست)"),
                    bg=self.colors["surface"], fg=self.colors["muted"],
                    font=(font_family, 9), anchor="e", justify="right", wraplength=560,
                ).pack(side="right", fill="x", expand=True, padx=8, pady=5)

        fiscal = build_kodkhoda_section(
            self.content, "سال مالی", font_family, theme_name, padx=8, pady=8,
        )
        fiscal.pack(fill="x", padx=10, pady=5)
        row = tk.Frame(fiscal.content, bg=self.colors["surface"])
        row.pack(fill="x", padx=6, pady=4)
        button = build_kodkhoda_button(
            row, "بستن سال مالی و انتقال به سال بعد",
            self.on_close_fiscal_year or (lambda: None), font_family, theme_name, width=32,
        )
        button.pack(side="right", padx=(0, 8), pady=2)
        self.buttons["بستن سال مالی و انتقال به سال بعد"] = button
        if not callable(self.on_close_fiscal_year):
            button.configure(state="disabled")
        tk.Label(
            row,
            text="این عملیات خودکار نیست؛ فقط پس از تکمیل حساب‌وکتاب، سال مالی را دستی ببندید.",
            bg=self.colors["surface"], fg=self.colors["muted"],
            font=(font_family, 9), anchor="e", justify="right", wraplength=560,
        ).pack(side="right", fill="x", expand=True, padx=8, pady=5)

        # بازسازی RTL بعد از اضافه‌شدن همهٔ کنترل‌ها.
        apply_rtl_widget_tree(self.content)
        self._bind_mousewheel_recursively(self.content)
        self._on_content_configure()

    def _save_language_style(self):
        style = normalize_language_style(self.language_style_var.get())
        try:
            self.language_style_store.save(style)
            set_language_style(style)
            if callable(self.on_language_style_changed):
                self.on_language_style_changed(style)
            else:
                apply_rtl_widget_tree(self.frame.winfo_toplevel())
            self.language_style_status.configure(text="سبک زبان ذخیره شد و روی نوشته‌های پشتیبانی‌شدهٔ رابط اعمال شد.")
        except Exception as exc:
            self.language_style_status.configure(text="ذخیرهٔ سبک زبان انجام نشد. مسیر داده‌های برنامه را بررسی کن.")
            try:
                messagebox.showerror("تنظیم سبک زبان", "تنظیم زبان ذخیره نشد. جزئیات فنی در گزارش خطا موجود است.", parent=self.frame.winfo_toplevel())
            except Exception:
                pass

    def _on_content_configure(self, _event=None):
        try:
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        except tk.TclError:
            pass

    def _on_canvas_configure(self, event):
        try:
            self.canvas.itemconfigure(self._canvas_window, width=max(1, event.width))
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        except tk.TclError:
            pass

    def _bind_mousewheel_recursively(self, widget):
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            widget.bind(sequence, self._on_mousewheel, add="+")
        try:
            children = widget.winfo_children()
        except tk.TclError:
            children = ()
        for child in children:
            self._bind_mousewheel_recursively(child)

    def _on_mousewheel(self, event):
        try:
            if getattr(event, "num", None) == 4:
                delta = -1
            elif getattr(event, "num", None) == 5:
                delta = 1
            else:
                raw = int(getattr(event, "delta", 0) or 0)
                delta = -int(raw / 120) if raw else 0
                if raw and delta == 0:
                    delta = -1 if raw > 0 else 1
            if delta:
                self.canvas.yview_scroll(delta * 3, "units")
        except (tk.TclError, TypeError, ValueError):
            pass
