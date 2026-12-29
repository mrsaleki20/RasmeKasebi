"""Manager-controlled global VAT settings."""
import tkinter as tk
from decimal import Decimal
from tkinter import ttk, messagebox

from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, build_kodkhoda_header, build_rtl_field_caption,
)
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_shared_core.persian_text import bind_persian_input
from rasme_shared_core.financial_setup import format_decimal_persian


class VatSettingsFrame(object):
    def __init__(self, parent, financial_setup_service, actor_user_id, permissions,
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی", on_saved=None):
        self.service = financial_setup_service
        self.actor_user_id = str(actor_user_id or "")
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.theme_name = theme_name
        self.on_saved = on_saved
        self.colors = theme_colors(theme_name)
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        build_kodkhoda_header(self.frame, "تنظیمات مالیات بر ارزش افزوده", font_family, theme_name, height=72)
        card = tk.Frame(self.frame, bg=self.colors["surface"],
                        highlightbackground=self.colors["border"], highlightthickness=1)
        card.pack(fill="x", padx=18, pady=16)

        self.can_edit = "settings.manage" in self.permissions
        self.enabled_var = tk.BooleanVar(value=self._get_enabled())
        self.enabled_row, self.enabled_check, _enabled_label = build_rtl_checkbox(
            card, "فعال‌سازی مالیات بر ارزش افزوده", self.enabled_var,
            font_family=font_family, bg=self.colors["surface"], fg=self.colors["text"],
            selectcolor=self.colors["surface"], font_size=10, bold=True,
            command=self._sync_rate_state, padx=10, pady=5,
        )
        self.enabled_row.pack(fill="x", padx=10, pady=(10, 4), anchor="e")

        build_rtl_field_caption(
            card, "نرخ مالیات بر ارزش افزوده", font_family, 10,
            self.colors["surface"], self.colors["text"], bold=True,
        ).pack(fill="x", padx=14, pady=(8, 5), anchor="e")
        self.rate_var = tk.StringVar(value=format_decimal_persian(Decimal(str(self.service.get_vat_rate()))) + "٪")
        self.entry = ttk.Entry(card, textvariable=self.rate_var, justify="right",
                               font=(font_family, 12, "bold"), width=16)
        self.entry.pack(anchor="e", padx=14, pady=4)
        tk.Label(
            card,
            text="با غیرفعال‌کردن این گزینه، مالیات در اسناد جدید خرید و فروش محاسبه نمی‌شود و فیلدها و ستون‌های عمومی آن پنهان می‌مانند. اطلاعات مالیاتی اسناد قطعی قبلی و مانده‌های تاریخی حذف یا بازنویسی نمی‌شوند.",
            bg=self.colors["surface"], fg=self.colors["muted"], font=(font_family, 8),
            justify="right", anchor="e", wraplength=850,
        ).pack(fill="x", padx=14, pady=8)

        if self.can_edit:
            bind_persian_input(self.entry, live=False)
            buttons = tk.Frame(card, bg=self.colors["surface"])
            buttons.pack(fill="x", padx=14, pady=(4, 14))
            tk.Button(buttons, text="ذخیره تنظیمات", command=self.save, bg=self.colors["accent"], fg="#FFFFFF",
                      font=(font_family, 9, "bold"), relief="flat", padx=14, pady=5).pack(side="right")
        else:
            self.enabled_check.configure(state="disabled")
            self.entry.configure(state="readonly")
            tk.Label(card, text="برای تغییر این مقادیر، مجوز مدیریت تنظیمات لازم است.",
                     bg=self.colors["surface"], fg=self.colors["danger"], font=(font_family, 8),
                     anchor="e").pack(fill="x", padx=14, pady=(3, 14))
        self._sync_rate_state()

    def _get_enabled(self):
        getter = getattr(self.service, "get_vat_enabled", None)
        return bool(getter()) if callable(getter) else True

    def _sync_rate_state(self):
        if not self.can_edit:
            return
        self.entry.configure(state="normal" if self.enabled_var.get() else "disabled")

    def save(self):
        try:
            value = self.rate_var.get().replace("٪", "").strip()
            # Validate and store the rate first; the switch is changed only after
            # the rate is known to be valid, avoiding partial preference updates.
            atomic_setter = getattr(self.service, "set_vat_settings", None)
            if callable(atomic_setter):
                result = atomic_setter(value, self.enabled_var.get(), self.actor_user_id)
                stored, enabled = result["rate_percent"], result["enabled"]
            else:
                # Compatibility fallback for older service adapters.
                stored = self.service.set_vat_rate(value, self.actor_user_id)
                setter = getattr(self.service, "set_vat_enabled", None)
                if not callable(setter):
                    raise RuntimeError("نسخه پایگاه داده از تنظیم سراسری مالیات پشتیبانی نمی‌کند.")
                enabled = setter(self.enabled_var.get(), self.actor_user_id)
            self.enabled_var.set(bool(enabled))
            self.rate_var.set(format_decimal_persian(Decimal(str(stored))) + "٪")
            self._sync_rate_state()
            messagebox.showinfo("تنظیمات مالیات", "تنظیمات مالیات بر ارزش افزوده ذخیره شد.", parent=self.frame)
            if callable(self.on_saved):
                self.on_saved()
        except Exception as exc:
            messagebox.showerror("تنظیمات مالیات", str(exc), parent=self.frame)
