"""System Settings page for choosing a user's font family and text size."""
import tkinter as tk
from tkinter import ttk, messagebox

from rasme_shared_core.persian_text import to_persian_digits

from rasme_kasebi_persian.ui.font_preferences import (
    available_font_families, normalize_font_preferences, FontPreferencesStore,
    MIN_FONT_SIZE, MAX_FONT_SIZE,
)
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_header, build_kodkhoda_section,
    build_rtl_field_caption, configure_rtl_combobox, theme_colors,
)


class FontSettingsFrame(object):
    def __init__(self, parent, data_directory, user_id, font_family="Vazirmatn",
                 font_size=9, theme_name="ذغالی و طلایی", on_saved=None):
        self.parent = parent
        self.data_directory = data_directory
        self.user_id = user_id
        self.font_family = font_family
        self.font_size = int(font_size or 9)
        self.theme_name = theme_name
        self.on_saved = on_saved
        self.store = FontPreferencesStore(data_directory, user_id)
        self.colors = theme_colors(theme_name)
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._build()

    def _build(self):
        build_kodkhoda_header(
            self.frame, "تنظیم فونت و اندازه نوشته", self.font_family,
            self.theme_name, height=72,
        )
        intro = tk.Label(
            self.frame,
            text="فونت و اندازهٔ متن فقط برای حساب کاربری فعلی ذخیره می‌شود. تغییرها در همین اجرا اعمال می‌شوند و برای صفحه‌هایی که بعداً باز می‌کنید نیز استفاده خواهند شد.",
            bg=self.colors["background"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e", justify="right", wraplength=900,
        )
        intro.pack(fill="x", padx=14, pady=(8, 4))
        section = build_kodkhoda_section(
            self.frame, "انتخاب ظاهر نوشته‌ها", self.font_family,
            self.theme_name, padx=8, pady=6,
        )
        section.pack(fill="x", padx=10, pady=5)
        body = section.content
        body.grid_columnconfigure(0, weight=1)

        self.family_var = tk.StringVar(value=self.font_family)
        self.size_var = tk.StringVar(value=to_persian_digits(str(max(MIN_FONT_SIZE, min(MAX_FONT_SIZE, self.font_size)))))
        family_row = tk.Frame(body, bg=self.colors["surface"])
        family_row.pack(fill="x", padx=6, pady=5)
        self.family_combo = ttk.Combobox(
            family_row, textvariable=self.family_var,
            values=available_font_families(self.frame), state="readonly",
            justify="right", font=(self.font_family, 9),
        )
        self.family_combo.pack(side="left", fill="x", expand=True, padx=(4, 0), ipady=3)
        configure_rtl_combobox(self.family_combo, self.font_family, 9, self.theme_name, self.colors)
        build_rtl_field_caption(
            family_row, "نوع قلم", self.font_family, 9, self.colors["surface"],
            self.colors["text"], bold=True,
        ).pack(side="right", padx=(8, 4))

        size_row = tk.Frame(body, bg=self.colors["surface"])
        size_row.pack(fill="x", padx=6, pady=5)
        self.size_combo = ttk.Combobox(
            size_row, textvariable=self.size_var,
            values=tuple(to_persian_digits(str(value)) for value in range(MIN_FONT_SIZE, MAX_FONT_SIZE + 1)),
            state="readonly", justify="right", width=8,
            font=(self.font_family, 9),
        )
        self.size_combo.pack(side="left", padx=(4, 0), ipady=3)
        configure_rtl_combobox(self.size_combo, self.font_family, 9, self.theme_name, self.colors)
        build_rtl_field_caption(
            size_row, "اندازهٔ نوشته", self.font_family, 9, self.colors["surface"],
            self.colors["text"], bold=True,
        ).pack(side="right", padx=(8, 4))

        preview = build_kodkhoda_section(
            self.frame, "پیش‌نمایش", self.font_family, self.theme_name, padx=8, pady=4,
        )
        preview.pack(fill="x", padx=10, pady=5)
        self.preview_label = tk.Label(
            preview.content,
            text="نمونهٔ متن فارسی (اختیاری) — مبلغ: ۱۲۵٬۰۰۰ تومان",
            bg=self.colors["surface"], fg=self.colors["text"],
            font=(self.font_family, self.font_size), anchor="e", justify="right",
            padx=10, pady=14,
        )
        # The sample is supposed to show the user's candidate size exactly;
        # global page standardization must not scale it a second time.
        self.preview_label._rasme_preserve_ui_standard = True
        self.preview_label.pack(fill="x")
        self.status_var = tk.StringVar(value="")
        tk.Label(
            self.frame, textvariable=self.status_var, bg=self.colors["background"],
            fg=self.colors["muted"], font=(self.font_family, 8), anchor="e",
        ).pack(fill="x", padx=14, pady=2)

        actions = tk.Frame(self.frame, bg=self.colors["background"])
        actions.pack(fill="x", padx=10, pady=8)
        build_kodkhoda_button(
            actions, "پیش‌نمایش", self._preview, self.font_family, self.theme_name,
        ).pack(side="right", padx=3)
        build_kodkhoda_button(
            actions, "ذخیره و اعمال", self._save, self.font_family,
            self.theme_name, primary=True,
        ).pack(side="right", padx=3)
        self.family_combo.bind("<<ComboboxSelected>>", lambda _event: self._preview(), add="+")
        self.size_combo.bind("<<ComboboxSelected>>", lambda _event: self._preview(), add="+")
        self._preview()

    def _candidate(self):
        return normalize_font_preferences({
            "font_family": self.family_var.get(), "font_size": self.size_var.get(),
        }, fallback_family=self.font_family)

    def _preview(self):
        values = self._candidate()
        try:
            self.preview_label.configure(font=(values["font_family"], values["font_size"]))
            self.status_var.set("پیش‌نمایش: {}، اندازهٔ {}".format(
                values["font_family"], to_persian_digits(str(values["font_size"])),
            ))
        except tk.TclError:
            self.status_var.set("این فونت در محیط فعلی قابل نمایش نیست.")

    def _save(self):
        values = self._candidate()
        try:
            saved = self.store.save(values)
        except Exception as exc:
            messagebox.showerror("تنظیم فونت", "ذخیره تنظیمات انجام نشد: {}".format(exc), parent=self.frame)
            return
        self.font_family = saved["font_family"]
        self.font_size = saved["font_size"]
        if callable(self.on_saved):
            try:
                self.on_saved(saved["font_family"], saved["font_size"])
            except Exception as exc:
                messagebox.showwarning(
                    "تنظیم فونت", "تنظیمات ذخیره شد، اما اعمال کامل رابط با هشدار مواجه شد: {}".format(exc),
                    parent=self.frame,
                )
                return
        self.status_var.set("تنظیمات ذخیره و اعمال شد.")
        messagebox.showinfo("تنظیم فونت", "فونت و اندازه برای کاربر فعلی ذخیره شد.", parent=self.frame)
