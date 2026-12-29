"""Settings screen for owned-stock cost valuation policy."""
import tkinter as tk
from tkinter import messagebox

from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_header, build_kodkhoda_section, theme_colors,
)
from rasme_kasebi_persian.ui.rtl_layout import apply_rtl_widget_tree
from rasme_shared_core.inventory_valuation import FIFO, MOVING_AVERAGE


class InventoryValuationSettingsFrame(object):
    def __init__(self, parent, inventory_service, font_family="Vazirmatn", theme_name="ذغالی و طلایی", actor_user_id="system"):
        self.inventory_service = inventory_service
        self.actor_user_id = str(actor_user_id or "system")
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        build_kodkhoda_header(self.frame, "روش ارزش‌گذاری موجودی", font_family, theme_name, height=72)
        section = build_kodkhoda_section(self.frame, "روش محاسبه بهای تمام‌شده", font_family, theme_name, padx=8, pady=8)
        section.pack(fill="x", padx=12, pady=12)
        try:
            current = inventory_service.get_valuation_method()
        except Exception:
            current = MOVING_AVERAGE
        self.method = tk.StringVar(value=current)
        tk.Label(section.content,
                 text="این روش برای محاسبه بهای تمام‌شده کالای متعلق به فروشگاه استفاده می‌شود. کالای امانی از ارزش موجودی و بهای کالای فروش‌رفته فروشگاه جداست.",
                 bg=self.colors["surface"], fg=self.colors["muted"], font=(font_family, 10),
                 anchor="e", justify="right", wraplength=900).pack(fill="x", padx=12, pady=(8, 12))
        options = tk.Frame(section.content, bg=self.colors["surface"])
        options.pack(fill="x", padx=12, pady=4)
        tk.Radiobutton(options, text="میانگین موزون متحرک (پیشنهادی)", variable=self.method,
                       value=MOVING_AVERAGE, bg=self.colors["surface"], fg=self.colors["text"],
                       activebackground=self.colors["surface"], font=(font_family, 11),
                       anchor="e", justify="right").pack(fill="x", anchor="e", pady=5)
        tk.Label(options, text="پس از هر ورود خرید، میانگین بهای موجودی باقی‌مانده محاسبه می‌شود.",
                 bg=self.colors["surface"], fg=self.colors["muted"], font=(font_family, 9),
                 anchor="e", justify="right").pack(fill="x", padx=28)
        tk.Radiobutton(options, text="FIFO — اولین وارده، اولین صادره", variable=self.method,
                       value=FIFO, bg=self.colors["surface"], fg=self.colors["text"],
                       activebackground=self.colors["surface"], font=(font_family, 11),
                       anchor="e", justify="right").pack(fill="x", anchor="e", pady=(12, 5))
        tk.Label(options, text="بهای خریدهای قدیمی‌تر ابتدا به بهای تمام‌شده فروش تخصیص می‌یابد.",
                 bg=self.colors["surface"], fg=self.colors["muted"], font=(font_family, 9),
                 anchor="e", justify="right").pack(fill="x", padx=28)
        tk.Label(section.content,
                 text="تغییر این گزینه سوابق قطعی گذشته را بازنویسی نمی‌کند؛ روش جدید برای ثبت‌های بعدی اعمال می‌شود. هزینه‌های حمل‌ونقل خرید و ارزش‌گذاری مانده‌های قدیمیِ فاقد بهای خرید باید جداگانه تطبیق داده شوند.",
                 bg=self.colors["surface"], fg=self.colors["danger"], font=(font_family, 9),
                 anchor="e", justify="right", wraplength=900).pack(fill="x", padx=12, pady=12)
        build_kodkhoda_button(section.content, "ذخیره روش ارزش‌گذاری", self.save,
                              font_family, theme_name).pack(anchor="e", padx=12, pady=(4, 12))
        apply_rtl_widget_tree(self.frame)

    def save(self):
        try:
            self.inventory_service.set_valuation_method(self.method.get(), actor_user_id=self.actor_user_id,
                                                        reason="تغییر از صفحه تنظیمات روش ارزش‌گذاری")
        except Exception as exc:
            messagebox.showerror("خطا در ذخیره روش", str(exc), parent=self.frame)
            return False
        messagebox.showinfo("ذخیره شد", "روش ارزش‌گذاری برای ثبت‌های بعدی ذخیره شد.", parent=self.frame)
        return True
