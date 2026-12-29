"""Manager settings for the optional, separately licensed identity add-on."""
import tkinter as tk
from tkinter import ttk, messagebox

from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, build_kodkhoda_header, build_kodkhoda_section,
    build_kodkhoda_button, build_rtl_field_caption,
)
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_kasebi_persian.ui.ui_standard import apply_ui_standard_tree
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen
from rasme_shared_core.persian_text import (
    bind_persian_input, bind_stable_persian_input, rtl_isolated_text_run,
    to_persian_digits, to_standard_digits,
)
from rasme_kasebi_persian.ui.caption_punctuation import (
    normalize_persian_field_caption_text, split_trailing_parenthetical,
)


class IdentityVerificationSettingsDialog(object):
    """Independent switches; no method is active by default."""

    def __init__(self, parent, identity_service, phone_service, font_family,
                 theme_name, actor_user_id="", on_saved=None, bale_module_licensed=False):
        self.identity_service = identity_service
        self.phone_service = phone_service
        self.font_family = font_family
        self.theme_name = theme_name
        self.actor_user_id = str(actor_user_id or "")
        self.on_saved = on_saved
        self.bale_module_licensed = bool(bale_module_licensed)
        self.colors = theme_colors(theme_name)
        current = identity_service.get_settings()

        self.window = tk.Toplevel(parent)
        self.window.title("خدمات تأیید شماره و احراز هویت")
        self.window.transient(parent)
        self.window.configure(bg=self.colors["background"])
        self.window.resizable(True, True)
        self.window.grab_set()

        build_kodkhoda_header(
            self.window, "تنظیم خدمات تأیید شماره و احراز هویت",
            font_family, theme_name, height=78,
        )
        host = tk.Frame(self.window, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=10, pady=4)
        canvas = tk.Canvas(host, bg=self.colors["background"], highlightthickness=0)
        scroll = ttk.Scrollbar(host, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        content = tk.Frame(canvas, bg=self.colors["background"])
        window_id = canvas.create_window((0, 0), window=content, anchor="nw")
        content.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window_id, width=e.width))

        self.module_enabled = tk.BooleanVar(value=bool(current.get("module_enabled")))
        self.shahkar_enabled = tk.BooleanVar(value=bool(current.get("shahkar_enabled")))
        self.person_enabled = tk.BooleanVar(value=bool(current.get("person_info_enabled")))
        # The OTP sender is fixed by product policy and intentionally has no editable controls.

        section = build_kodkhoda_section(
            content, "۱. فعال‌سازی افزونهٔ تأیید شماره و احراز هویت", font_family, theme_name, padx=4, pady=3,
        )
        body = section.content
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=0)
        self._checkbox(body, "فعال‌سازی افزونهٔ تأیید شماره و احراز هویت", self.module_enabled, 0, bold=True)
        tk.Label(
            body,
            text=rtl_isolated_text_run("این افزونه مجوز افزایشی مستقل دارد. با خاموش‌بودن آن، روند عادی ثبت و استفاده از طرف‌حساب‌ها بدون الزام به احراز هویت ادامه می‌یابد."),
            font=(font_family, 8), bg=self.colors["surface"], fg=self.colors["muted"],
            anchor="e", justify="right", wraplength=680,
        ).grid(row=1, column=0, columnspan=2, sticky="ew", padx=10, pady=(0, 8))

        # Show only the single fixed OTP policy line; do not display separate
        # explanations, provider choices or credential fields in this screen.
        otp_section = tk.Frame(
            content, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
        )
        otp_section.pack(fill="x", padx=4, pady=3)
        self.otp_section = otp_section
        if not self.bale_module_licensed:
            # No OTP-related control or status is exposed before Bale is licensed.
            otp_section.pack_forget()
        tk.Label(
            otp_section,
            text=rtl_isolated_text_run("تأیید شماره با رمز یک‌بارمصرف: فعال و غیرقابل تغییر توسط کسب‌وکار"),
            font=(font_family, 9, "bold"), bg=self.colors["surface"], fg=self.colors["text"],
            anchor="e", justify="right",
        ).pack(fill="x", padx=10, pady=6)


        for index, title, variable in (
            (0, "۳. تطبیق کد ملی و شماره موبایل", self.shahkar_enabled),
            (0, "۴. استعلام اطلاعات هویتی — دریافت مشخصات ثبت‌شده", self.person_enabled),
        ):
            sec = build_kodkhoda_section(
                content, title, font_family, theme_name, padx=4, pady=3,
            )
            # Keep the checkbox row stretched to the full section width. Without
            # a weighted column, Tk places the composite RTL row at the left edge.
            sec.content.grid_columnconfigure(0, weight=1)
            self._checkbox(sec.content, "فعال‌سازی این روش استعلام", variable, 0, bold=True)
            tk.Label(
                sec.content,
                text=rtl_isolated_text_run(
                    "این روش فقط پس از فعال‌سازی افزونه و تنظیم دسترسی معتبر سامانهٔ استعلام قابل اجرا است."
                ),
                font=(font_family, 8), bg=self.colors["surface"], fg=self.colors["muted"],
                anchor="e", justify="right", wraplength=680,
            ).grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 7))

        zohal_section = build_kodkhoda_section(
            content, "۵. اتصال امن به سامانهٔ استعلام", font_family, theme_name, padx=4, pady=3,
        )
        zohal_body = zohal_section.content
        zohal_body.grid_columnconfigure(0, weight=1)
        zohal_body.grid_columnconfigure(1, weight=0)
        self.zohal_api_token = tk.StringVar(value="")
        self.zohal_token_status = "توکن ذخیره نشده" if not current.get("zohal_configured") else "توکن قبلاً به‌صورت امن ذخیره شده است؛ برای نگه‌داشتن آن این کادر را خالی بگذارید."
        self._field_caption(
            zohal_body, "کلید دسترسی سامانه", font_family, 8, self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=1, sticky="e", padx=6, pady=4)
        tk.Entry(
            zohal_body, textvariable=self.zohal_api_token, show="*",
            justify="left", font=(font_family, 9), width=46,
        ).grid(row=0, column=0, sticky="ew", padx=6, pady=4, ipady=3)
        tk.Label(
            zohal_body,
            text=rtl_isolated_text_run(
                "کلید دسترسی را از مسیر رسمی خدمات استعلام دریافت کنید. برنامه آن را در فایل جداگانه و با محافظت حساب ویندوز ذخیره می‌کند؛ "
                "کلید در پایگاه داده یا گزارش خطا نوشته نمی‌شود. دسترسی شبکه باید مطابق سیاست امنیتی سرویس‌دهنده مجاز شده باشد."
            ),
            font=(font_family, 8), bg=self.colors["surface"], fg=self.colors["muted"],
            anchor="e", justify="right", wraplength=680,
        ).grid(row=1, column=0, columnspan=2, sticky="ew", padx=10, pady=7)
        tk.Label(
            zohal_body, text=rtl_isolated_text_run(self.zohal_token_status),
            font=(font_family, 8, "bold"), bg=self.colors["surface"],
            fg=self.colors["success"] if current.get("zohal_configured") else self.colors["muted"],
            anchor="e", justify="right", wraplength=680,
        ).grid(row=2, column=0, columnspan=2, sticky="ew", padx=10, pady=(0, 7))

        buttons = tk.Frame(self.window, bg=self.colors["background"])
        buttons.pack(fill="x", padx=12, pady=(3, 10))
        build_kodkhoda_button(
            buttons, "ذخیره تنظیمات", self.save, font_family, theme_name, primary=True,
        ).pack(side="right", padx=4)
        build_kodkhoda_button(
            buttons, "انصراف", self.window.destroy, font_family, theme_name,
        ).pack(side="right", padx=4)
        fit_toplevel_to_screen(self.window, 820, 760, min_width=680, min_height=600)
        self._sync_controls()
        apply_ui_standard_tree(self.window, self.font_family, self.theme_name)
        self.module_enabled.trace_add("write", lambda *_: self._sync_controls())

    def _field_caption(self, parent, text, font_family=None, font_size=8, bg=None, fg=None, bold=True):
        """Build a colon-free RTL caption and isolate embedded Latin identifiers.

        Parenthetical Latin identifiers are rendered in their own LTR run so
        strings such as Client ID / Bot ID cannot reverse inside Persian text.
        The logical caption remains unchanged for accessibility and tests.
        """
        caption = build_rtl_field_caption(
            parent, text, font_family or self.font_family, font_size,
            bg or self.colors["surface"], fg or self.colors["text"], bold=bold,
            remove_colon=True, ensure_colon=False,
        )
        logical = normalize_persian_field_caption_text(text)
        title, suffix = split_trailing_parenthetical(logical)
        if title:
            caption.label_widget.configure(text=rtl_isolated_text_run(title))
        else:
            caption.label_widget.configure(text=rtl_isolated_text_run(logical))
        if suffix is not None and caption.parenthetical_widget.winfo_manager():
            caption.parenthetical_widget.configure(
                text=rtl_isolated_text_run(suffix), anchor="w", justify="left",
            )
        return caption

    def _bind_persian_digits(self, widget):
        """Display digits in Persian without resetting the active insertion cursor."""
        bind_persian_input(widget, convert_digits=True)
        return bind_stable_persian_input(
            widget, convert_digits=True, normalize_letters=False,
        )

    def _checkbox(self, parent, text, variable, row, bold=False):
        checkbox_row, _check, _label = build_rtl_checkbox(
            parent, text, variable, self.font_family, bg=self.colors["surface"],
            fg=self.colors["text"], selectcolor=self.colors["accent_soft"],
            font_size=9, bold=bold, padx=7, pady=4,
        )
        checkbox_row.grid(row=row, column=0, columnspan=2, sticky="ew", padx=5, pady=3)
        return checkbox_row

    def _sync_controls(self):
        # OTP routing is fixed in code and has no business-editable setting.
        return None

    def save(self):
        try:
            settings = {
                "module_enabled": self.module_enabled.get(),
                "otp_enabled": True,
                "otp_provider": "safir_gateway",
                "shahkar_enabled": self.shahkar_enabled.get(),
                "person_info_enabled": self.person_enabled.get(),
                "zohal_api_token": self.zohal_api_token.get(),
            }
            self.identity_service.save_settings(settings, actor_user_id=self.actor_user_id)
            if self.phone_service is not None:
                # Scrub legacy local SMS credentials so an old route cannot be reused.
                # Fixed-provider app instances dispatch only through the central gateway.
                self.phone_service.save_settings("", "", enabled=False)
        except Exception as exc:
            messagebox.showwarning("تنظیم خدمات تأیید", str(exc), parent=self.window)
            return
        if callable(self.on_saved):
            self.on_saved()
        messagebox.showinfo("تنظیمات ذخیره شد", "تنظیمات خدمات تأیید شماره و احراز هویت ذخیره شد.", parent=self.window)
        self.window.destroy()
