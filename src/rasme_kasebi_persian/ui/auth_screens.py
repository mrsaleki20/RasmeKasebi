"""Centered Persian authentication and first-run owner setup screens."""
import os
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog
from pathlib import Path

from rasme_kasebi_persian.ui.brand_assets import (
    get_brand_asset_paths, PRODUCT_LOGO_SIDE, COMPANY_LOGO_SIDE, DEFAULT_THEME,
)
from rasme_kasebi_persian.ui.kodkhoda_layout import build_rtl_field_caption
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_kasebi_persian.ui.wait_dialog import run_background_task
from rasme_shared_core.identity import AuthenticationError
from rasme_shared_core.persian_text import bind_persian_input, normalize_persian_input_text


PALETTE = {
    "background": "#F2F2F0",
    "card": "#FFFFFF",
    "navy": "#292D32",
    "navy_2": "#3B4148",
    "accent": "#D8B64C",
    "accent_soft": "#F6F0D9",
    "text": "#262B30",
    "muted": "#747A80",
    "border": "#A99A68",
    "danger": "#B42332",
    "success": "#20845C",
    "input": "#FBFCFE",
}


class AuthScreen(object):
    """Base class for a centered, branded screen inside the maximized root."""

    def __init__(self, root, font_family="Vazirmatn"):
        self.root = root
        self.font_family = font_family
        self.colors = PALETTE
        self.photos = []
        self.frame = tk.Frame(root, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self.card = tk.Frame(
            self.frame, bg=self.colors["card"],
            highlightbackground=self.colors["border"], highlightthickness=1,
        )
        # Keep centered setup/auth cards slightly above geometric center so
        # the lower action buttons and helper text remain visible on shorter
        # Windows 7 screens and with display scaling enabled.
        self.card.place(relx=0.5, rely=0.45, anchor="center")
        self._place_card_default()
        self._add_brand_header()

    def _place_card_default(self):
        self.card.configure(width=440, height=480)
        self.card.pack_propagate(False)

    def _add_brand_header(self):
        brand_paths = get_brand_asset_paths(DEFAULT_THEME)
        header = tk.Frame(self.card, bg=self.colors["card"])
        header.pack(fill="x", padx=22, pady=(18, 3))
        logo_row = tk.Frame(header, bg=self.colors["card"], height=62)
        logo_row.pack(fill="x")
        logo_row.pack_propagate(False)
        company = self._load_image(brand_paths["company_theme"], 58)
        product = self._load_image(brand_paths["rasme_charcoal_gold"], 64)
        self.product_logo_label = tk.Label(logo_row, image=product, bg=self.colors["card"], bd=0)
        self.company_logo_label = tk.Label(logo_row, image=company, bg=self.colors["card"], bd=0)
        self.company_logo_label.pack(side="left", padx=(4, 8), pady=1)
        self.product_logo_label.pack(side="right", padx=(8, 4), pady=1)
        tk.Frame(header, bg=self.colors["accent"], height=2).pack(fill="x", pady=(10, 0))

    def _load_image(self, path, target_size):
        image = tk.PhotoImage(master=self.root, file=str(Path(path)))
        largest = max(image.width(), image.height())
        factor = max(1, (largest + target_size - 1) // target_size)
        if factor > 1:
            image = image.subsample(factor, factor)
        self.photos.append(image)
        return image

    def _title(self, text, subtitle=""):
        tk.Label(
            self.card, text=text, font=(self.font_family, 15, "bold"),
            bg=self.colors["card"], fg=self.colors["navy"], anchor="center",
        ).pack(fill="x", padx=24, pady=(8, 2))
        if subtitle:
            tk.Label(
                self.card, text=subtitle, font=(self.font_family, 8),
                bg=self.colors["card"], fg=self.colors["muted"],
                anchor="center", justify="center", wraplength=440,
            ).pack(fill="x", padx=24, pady=(0, 8))

    def _field(self, parent, label, show=None, width=42, pady=(5, 0)):
        block = tk.Frame(parent, bg=self.colors["card"])
        block.pack(fill="x", padx=30, pady=pady)
        build_rtl_field_caption(
            block, label, self.font_family, 8,
            self.colors["card"], self.colors["text"], bold=True,
        ).pack(fill="x", pady=(0, 3), anchor="e")
        entry = tk.Entry(
            block, font=(self.font_family, 10), width=width, justify="right",
            relief="flat", bd=0, bg=self.colors["input"], fg=self.colors["text"],
            insertbackground=self.colors["navy"], highlightthickness=1,
            highlightbackground=self.colors["border"], highlightcolor=self.colors["accent"],
            show=show or "",
        )
        entry.pack(fill="x", ipady=5)
        return entry

    def _button(self, parent, text, command, primary=True, state="normal"):
        bg = self.colors["accent"] if primary else self.colors["accent_soft"]
        fg = "#FFFFFF" if primary else self.colors["navy"]
        return tk.Button(
            parent, text=text, command=command, state=state,
            font=(self.font_family, 9, "bold"), bg=bg, fg=fg,
            activebackground=self.colors["navy_2"], activeforeground="#FFFFFF",
            disabledforeground="#94A3B8", relief="flat", bd=0,
            padx=8, pady=3, cursor="hand2",
        )

    def _emphasize_primary_action(self, button):
        """Apply the shared prominent style to primary workflow actions."""
        button.configure(
            font=(self.font_family, 9, "bold"),
            padx=10, pady=4, height=1,
            highlightthickness=2,
            highlightbackground=self.colors["navy_2"],
            highlightcolor=self.colors["navy_2"],
        )
        return button

    def _error_label(self, parent):
        self.error_var = tk.StringVar(value="")
        label = tk.Label(
            parent, textvariable=self.error_var, font=(self.font_family, 8),
            bg=self.colors["card"], fg=self.colors["danger"],
            anchor="center", justify="center", wraplength=440,
        )
        label.pack(fill="x", padx=24, pady=(5, 0))
        return label

    def set_error(self, message):
        self.error_var.set(str(message or ""))

    def destroy(self):
        try:
            self.frame.destroy()
        except tk.TclError:
            pass


class InitialOwnerSetupScreen(AuthScreen):
    """First installation screen: create the single system owner account."""

    def __init__(self, root, identity_service, on_created, font_family="Vazirmatn"):
        self.identity_service = identity_service
        self.on_created = on_created
        super(InitialOwnerSetupScreen, self).__init__(root, font_family)
        self.card.configure(width=480, height=520)
        self._title(
            "راه‌اندازی اولیه و ایجاد مدیر اصلی",
            "این حساب مالک اصلی نرم‌افزار است و مدیریت کاربران، نقش‌ها و تنظیمات امنیتی را بر عهده دارد.",
        )
        form = tk.Frame(self.card, bg=self.colors["card"])
        form.pack(fill="x", pady=(0, 2))
        self.display_name_entry = self._field(form, "نام و نام خانوادگی مدیر اصلی")
        self.username_entry = self._field(form, "نام کاربری (حداقل ۳ نویسه)")
        bind_persian_input(self.display_name_entry, convert_digits=True)
        bind_persian_input(self.username_entry, convert_digits=True)
        self.password_entry = self._field(form, "رمز عبور (حداقل ۶ نویسه)", show="●")
        self.confirm_entry = self._field(form, "تکرار رمز عبور", show="●")
        self.show_password_var = tk.BooleanVar(value=False)
        show_row, _show_check, _show_label = build_rtl_checkbox(
            form, "نمایش رمز عبور", self.show_password_var, self.font_family,
            bg=self.colors["card"], fg=self.colors["muted"], selectcolor=self.colors["card"],
            command=self._toggle_passwords, font_size=8, padx=2,
        )
        show_row.pack(anchor="e", padx=32, pady=(4, 0))
        self._error_label(self.card)
        # Keep the first-run submission action anchored to the bottom of the
        # fixed-height card. Packing it before the note reserves its visible
        # footer area even when Windows DPI scaling increases the form height.
        self.create_button = self._button(self.card, "ثبت اطلاعات", self._submit)
        self._emphasize_primary_action(self.create_button)
        self.create_button.pack(
            side="bottom", fill="x", padx=32, pady=(6, 14)
        )
        self.recovery_notice = tk.Label(
            self.card, text="پس از ایجاد حساب، ۱۰ کد بازیابی یک‌بارمصرف نمایش داده می‌شود. آن‌ها را در محل امن نگهداری کنید.",
            font=(self.font_family, 8), bg=self.colors["accent_soft"],
            fg=self.colors["navy"], wraplength=470, justify="center",
        )
        self.recovery_notice.pack(
            side="bottom", fill="x", padx=32, pady=(0, 8), ipady=5
        )
        self.display_name_entry.focus_set()
        self.root.bind("<Return>", self._submit_event)

    def _toggle_passwords(self):
        mask = "" if self.show_password_var.get() else "●"
        self.password_entry.configure(show=mask)
        self.confirm_entry.configure(show=mask)

    def _submit_event(self, _event=None):
        self._submit()
        return "break"

    def _submit(self):
        display_name = self.display_name_entry.get().strip()
        username = self.username_entry.get().strip()
        password = self.password_entry.get()
        confirm = self.confirm_entry.get()
        if password != confirm:
            self.set_error("رمز عبور و تکرار آن یکسان نیستند.")
            return
        if not display_name or not username or not password:
            self.set_error("نام مدیر، نام کاربری و رمز عبور الزامی است.")
            return
        self.create_button.configure(state="disabled", text="در حال ایجاد حساب...")
        self.root.update_idletasks()
        try:
            result = self.identity_service.create_initial_owner(
                username=username,
                display_name=display_name,
                password=password,
            )
        except Exception as exc:
            self.create_button.configure(state="normal", text="ثبت اطلاعات")
            self.set_error(str(exc))
            return
        self.root.unbind("<Return>")
        self.on_created(result)


class LoginScreen(AuthScreen):
    def __init__(self, root, identity_service, on_authenticated, on_forgot_password,
                 font_family="Vazirmatn", notice="", login_preferences=None,
                 on_restore_backup=None):
        self.identity_service = identity_service
        self.on_authenticated = on_authenticated
        self.on_forgot_password = on_forgot_password
        self.on_restore_backup = on_restore_backup
        self.login_preferences = login_preferences
        remembered_username = (
            self.login_preferences.load_username() if self.login_preferences is not None else ""
        )
        super(LoginScreen, self).__init__(root, font_family)
        self.card.configure(width=440, height=620)
        self._title(
            "ورود به رسم کاسبی",
            "برای ورود از رمز رسم کاسبی استفاده کنید؛ اگر اثر انگشت فعال باشد، از نشان داخل کادر رمز استفاده کنید.",
        )
        self.username_entry = self._username_field_with_shell()
        # Usernames/passwords are credential identifiers, not prose fields.
        # Keep their edit direction LTR so ASCII credentials are entered in
        # logical order even when the surrounding application is Persian/RTL.
        self.username_entry.configure(justify="left")
        self.username_entry._rasme_skip_global_persian_normalization = True
        if remembered_username:
            self.username_entry.insert(0, remembered_username)
        self.remember_username_var = tk.BooleanVar(value=bool(remembered_username))
        self.password_entry = self._password_field_with_fingerprint()
        self.show_password_var = tk.BooleanVar(value=False)
        # The password visibility and remembered-username options share one
        # visual style so neither looks secondary or inconsistent.
        show_password_row, self.show_password_checkbox, _show_password_label = build_rtl_checkbox(
            self.card, "نمایش رمز عبور", self.show_password_var, self.font_family,
            bg=self.colors["card"], fg=self.colors["navy_2"], selectcolor=self.colors["card"],
            command=self._toggle_password, font_size=9, bold=True, padx=2,
        )
        show_password_row.pack(anchor="e", padx=32, pady=(5, 0))
        # Keep the username preference directly under the password visibility option.
        self.remember_username_var = tk.BooleanVar(value=bool(remembered_username))
        remember_row, self.remember_username_checkbox, _remember_label = build_rtl_checkbox(
            self.card, "مرا به خاطر بسپار", self.remember_username_var, self.font_family,
            bg=self.colors["card"], fg=self.colors["navy_2"], selectcolor=self.colors["card"],
            command=self._remember_username_changed, font_size=9, bold=True, padx=2,
        )
        remember_row.pack(anchor="e", padx=32, pady=(2, 0))
        # Keep password recovery immediately below the password controls so
        # users can find it without having to look near the bottom of the card.
        self.forgot_password_button = tk.Button(
            self.card, text="رمز عبور را فراموش کرده‌اید؟  بازیابی رمز",
            command=self.on_forgot_password,
            font=(self.font_family, 8, "bold", "underline"),
            bg=self.colors["card"], fg=self.colors["navy_2"],
            activebackground=self.colors["card"],
            activeforeground=self.colors["accent"],
            relief="flat", bd=0, padx=0, pady=0, cursor="hand2",
        )
        # Keep recovery easy to find, but visually subordinate to the main
        # login action so the primary button receives the available emphasis.
        self.forgot_password_button._rasme_compact_link_action = True
        self.forgot_password_button.pack(anchor="e", padx=32, pady=(1, 2))
        self._error_label(self.card)
        # The password/PIN route is a distinct action from the fingerprint icon.
        # Keep the login action at the same compact size as the original login UI.
        self.login_button = self._button(self.card, "ورود با رمز / PIN", self._submit)
        self.login_button.pack(fill="x", padx=28, pady=(4, 4))
        self.restore_backup_button = self._button(
            self.card, "بازیابی اطلاعات از نسخهٔ پشتیبان",
            self.on_restore_backup or (lambda: None), primary=False,
            state="normal" if callable(self.on_restore_backup) else "disabled",
        )
        self.restore_backup_button.pack(fill="x", padx=28, pady=(2, 6))
        # Only the fingerprint route is exposed in the login UI.
        self.biometric_buttons = {"fingerprint": self.fingerprint_icon}
        self.notice_label = tk.Label(
            self.card, text=notice, font=(self.font_family, 8),
            bg=self.colors["card"], fg=self.colors["success" if notice else "muted"],
            anchor="center", justify="center", wraplength=400,
        )
        self._base_notice_text = str(notice or "")
        self.notice_label.pack(fill="x", padx=25, pady=(0, 10))
        self._biometric_refresh_generation = 0
        self._biometric_refresh_after_id = None
        self._biometric_lookup_busy = False
        self._biometric_lookup_handle = None
        self._biometric_auth_handle = None
        self._auth_action_busy = False
        self._fingerprint_ready = False
        self.username_entry.bind("<KeyRelease>", self._refresh_biometric_buttons, add="+")
        self.username_entry.bind("<<Paste>>", self._refresh_biometric_buttons, add="+")
        self._refresh_biometric_buttons()
        self.username_entry.focus_set()
        # Tk Entry.insert(0, remembered_username) leaves the insertion cursor
        # at index 0. Put it at the logical end once the widget is mapped.
        self.root.after_idle(self._place_username_caret_at_end)
        self.root.bind("<Return>", self._submit_event)

    def _username_field_with_shell(self):
        """Build a username field matching the password shell's outer size."""
        block = tk.Frame(self.card, bg=self.colors["card"])
        block.pack(fill="x", padx=30, pady=(6, 0))
        build_rtl_field_caption(
            block, "نام کاربری", self.font_family, 8,
            self.colors["card"], self.colors["text"], bold=True,
        ).pack(fill="x", pady=(0, 3), anchor="e")

        self.username_field_shell = tk.Frame(
            block, bg=self.colors["input"], relief="flat", bd=0,
            height=36, highlightthickness=1,
            highlightbackground=self.colors["border"],
            highlightcolor=self.colors["accent"],
        )
        self.username_field_shell.pack(fill="x")
        self.username_field_shell.pack_propagate(False)
        entry = tk.Entry(
            self.username_field_shell, font=(self.font_family, 10), width=34,
            justify="left", relief="flat", bd=0, bg=self.colors["input"],
            fg=self.colors["text"], insertbackground=self.colors["navy"],
            highlightthickness=0,
        )
        entry.pack(fill="both", expand=True, padx=8, pady=2)
        return entry

    def _password_field_with_fingerprint(self):
        """Build a password entry with an independent, in-field fingerprint action."""
        block = tk.Frame(self.card, bg=self.colors["card"])
        block.pack(fill="x", padx=30, pady=(6, 0))
        build_rtl_field_caption(
            block, "رمز عبور / PIN", self.font_family, 8,
            self.colors["card"], self.colors["text"], bold=True,
        ).pack(fill="x", pady=(0, 3), anchor="e")

        self.password_field_shell = tk.Frame(
            block, bg=self.colors["input"], relief="flat", bd=0,
            height=36, highlightthickness=1,
            highlightbackground=self.colors["border"],
            highlightcolor=self.colors["accent"],
        )
        self.password_field_shell.pack(fill="x")
        self.password_field_shell.pack_propagate(False)
        self.password_entry = tk.Entry(
            self.password_field_shell, font=(self.font_family, 10), width=34,
            justify="left", relief="flat", bd=0, bg=self.colors["input"],
            fg=self.colors["text"], insertbackground=self.colors["navy"],
            highlightthickness=0, show="●",
        )
        self.password_entry.pack(side="left", fill="both", expand=True, padx=(8, 2), pady=2)
        self.password_entry._rasme_skip_global_persian_normalization = True

        # A drawn icon avoids depending on emoji/font support on Windows 7.
        self.fingerprint_icon = tk.Canvas(
            self.password_field_shell, width=34, height=32,
            bg=self.colors["input"], highlightthickness=0, bd=0,
            cursor="arrow", takefocus=1,
        )
        self.fingerprint_icon.pack(side="right", padx=(2, 5), pady=1)
        self.fingerprint_icon.bind("<Button-1>", self._on_fingerprint_icon_click)
        self.fingerprint_icon.bind("<Return>", self._on_fingerprint_icon_click)
        self.fingerprint_icon.bind("<space>", self._on_fingerprint_icon_click)
        self.fingerprint_icon.bind("<Enter>", self._on_fingerprint_icon_enter)
        self.fingerprint_icon.bind("<Leave>", self._on_fingerprint_icon_leave)
        self._fingerprint_icon_hover = False
        self._draw_fingerprint_icon()
        return self.password_entry

    def _draw_fingerprint_icon(self):
        """Draw a compact fingerprint glyph using Tk primitives for old Windows fonts."""
        canvas = getattr(self, "fingerprint_icon", None)
        if canvas is None:
            return
        try:
            if not canvas.winfo_exists():
                return
            canvas.delete("all")
            enabled = self._fingerprint_ready if hasattr(self, "_fingerprint_ready") else False
            if canvas.cget("state") == "disabled" or not enabled:
                color = self.colors["muted"]
            elif getattr(self, "_fingerprint_icon_hover", False):
                color = self.colors["accent"]
            else:
                color = self.colors["navy_2"]
            # Nested interrupted arcs evoke the Windows fingerprint symbol.
            canvas.create_arc(4, 2, 30, 28, start=205, extent=310, style="arc",
                              outline=color, width=2, tags=("fingerprint",))
            canvas.create_arc(7, 5, 27, 25, start=210, extent=300, style="arc",
                              outline=color, width=2, tags=("fingerprint",))
            canvas.create_arc(10, 8, 24, 22, start=215, extent=290, style="arc",
                              outline=color, width=2, tags=("fingerprint",))
            canvas.create_arc(12, 10, 22, 20, start=220, extent=280, style="arc",
                              outline=color, width=2, tags=("fingerprint",))
            canvas.create_line(17, 12, 17, 18, fill=color, width=2,
                               capstyle=tk.ROUND, tags=("fingerprint",))
            canvas.create_line(10, 15, 12, 22, fill=color, width=2,
                               capstyle=tk.ROUND, tags=("fingerprint",))
            canvas.create_line(24, 15, 22, 22, fill=color, width=2,
                               capstyle=tk.ROUND, tags=("fingerprint",))
        except tk.TclError:
            pass

    def _on_fingerprint_icon_enter(self, _event=None):
        self._fingerprint_icon_hover = True
        if self._fingerprint_ready:
            self.fingerprint_icon.configure(cursor="hand2", bg=self.colors["accent_soft"])
            self._draw_fingerprint_icon()

    def _on_fingerprint_icon_leave(self, _event=None):
        self._fingerprint_icon_hover = False
        try:
            self.fingerprint_icon.configure(
                cursor="hand2" if self._fingerprint_ready else "arrow",
                bg=self.colors["input"],
            )
        except tk.TclError:
            return
        self._draw_fingerprint_icon()

    def _on_fingerprint_icon_click(self, _event=None):
        """Start only the fingerprint path exposed in the login window."""
        if not self._fingerprint_ready:
            self.set_error(
                "ورود با اثر انگشت برای این حساب روی این رایانه فعال نیست؛ از رمز عبور استفاده کنید."
            )
            return "break"
        self._submit_biometric("fingerprint")
        return "break"

    def _place_username_caret_at_end(self):
        try:
            if self.username_entry.winfo_exists():
                self.username_entry.icursor(tk.END)
        except tk.TclError:
            pass

    def _apply_biometric_methods(self, methods):
        """Apply biometric availability to widgets on the Tk/UI thread."""
        methods = methods or {}
        self._fingerprint_ready = bool(methods.get("fingerprint"))
        if self.fingerprint_icon.winfo_exists() and not self._auth_action_busy:
            self.fingerprint_icon.configure(
                state="normal" if self._fingerprint_ready else "disabled",
                cursor="hand2" if self._fingerprint_ready else "arrow",
                bg=self.colors["input"],
            )
            self._draw_fingerprint_icon()

    def _refresh_biometric_buttons(self, _event=None):
        """Discover enrolled methods in a worker; never call WBF on Tk's thread."""
        self._biometric_refresh_generation += 1
        generation = self._biometric_refresh_generation
        username = normalize_persian_input_text(
            self.username_entry.get().strip(), convert_digits=True
        )
        if self._biometric_refresh_after_id is not None:
            try:
                self.root.after_cancel(self._biometric_refresh_after_id)
            except tk.TclError:
                pass
            self._biometric_refresh_after_id = None
        if not username:
            self._apply_biometric_methods({})
            return
        self._biometric_refresh_after_id = self.root.after(
            300, lambda: self._start_biometric_methods_lookup(username, generation)
        )

    def _start_biometric_methods_lookup(self, username, generation):
        self._biometric_refresh_after_id = None
        if generation != self._biometric_refresh_generation:
            return
        if self._biometric_lookup_busy:
            self._biometric_refresh_after_id = self.root.after(
                120, lambda: self._start_biometric_methods_lookup(username, generation)
            )
            return
        self._biometric_lookup_busy = True

        def _success(methods):
            self._biometric_lookup_busy = False
            self._biometric_lookup_handle = None
            if generation == self._biometric_refresh_generation:
                self._apply_biometric_methods(methods)
            else:
                self._refresh_biometric_buttons()

        def _error(_exc):
            self._biometric_lookup_busy = False
            self._biometric_lookup_handle = None
            if generation == self._biometric_refresh_generation:
                self._apply_biometric_methods({})

        self._biometric_lookup_handle = run_background_task(
            self.frame,
            lambda: self.identity_service.get_biometric_methods_for_login(username),
            on_success=_success,
            on_error=_error,
            title="بررسی روش‌های ورود",
            message="وضعیت حسگرها و روش‌های بیومتریک در حال بررسی است؛ برنامه پاسخ‌گو می‌ماند.",
            delay_ms=2200,
            modal=False,
        )

    def _submit_biometric(self, method):
        # Shared guard prevents double-clicks and cross-triggering with the password route.
        if self._auth_action_busy:
            return
        # Keep legacy non-fingerprint calls inaccessible after removing the related UI.
        if method != "fingerprint":
            self.set_error("این روش ورود در نسخهٔ فعلی فعال نیست؛ از اثر انگشت یا رمز عبور استفاده کنید.")
            return
        username = normalize_persian_input_text(
            self.username_entry.get().strip(), convert_digits=True
        )
        if not username:
            self.set_error("ابتدا نام کاربری خود را وارد کنید.")
            self.username_entry.focus_set()
            return
        if self._biometric_auth_handle is not None and not self._biometric_auth_handle.done:
            return
        if method == "fingerprint" and not self._fingerprint_ready:
            self.set_error("ورود با اثر انگشت برای این حساب روی این رایانه فعال نیست.")
            return
        self.set_error("")
        self._auth_action_busy = True
        for button in self.biometric_buttons.values():
            button.configure(state="disabled")
        self.username_entry.configure(state="disabled")
        self.login_button.configure(state="disabled")
        self.password_entry.configure(state="disabled")
        self.notice_label.configure(text="در انتظار تأیید اثر انگشت…", fg=self.colors["muted"])
        self._draw_fingerprint_icon()
        # Tk APIs are read on the UI thread; native WBF/WebAuthn calls run in worker.
        hwnd = int(self.root.winfo_id())
        device_id = self._device_id()

        def _success(session):
            self._biometric_auth_handle = None
            self._persist_login_preference(username)
            self.root.unbind("<Return>")
            self.on_authenticated(session)

        def _error(exc):
            self._biometric_auth_handle = None
            self._auth_action_busy = False
            self.login_button.configure(state="normal", text="ورود با رمز / PIN")
            self.username_entry.configure(state="normal")
            self.password_entry.configure(state="normal")
            self.notice_label.configure(
                text=self._base_notice_text,
                fg=self.colors["success"] if self._base_notice_text else self.colors["muted"],
            )
            self._refresh_biometric_buttons()
            detail = (str(exc) if isinstance(exc, AuthenticationError)
                      else str(exc))
            self.set_error("ورود با اثر انگشت انجام نشد: {0}".format(detail))

        self._biometric_auth_handle = run_background_task(
            self.frame,
            lambda: self.identity_service.authenticate_biometric(
                username, method, device_id=device_id, hwnd=hwnd,
            ),
            on_success=_success,
            on_error=_error,
            title="تأیید ورود بیومتریک",
            message="پنجرهٔ امنیتی ویندوز یا درخواست حسگر ممکن است ظاهر شود. برنامه در این مدت قفل نمی‌شود.",
            delay_ms=700,
            modal=False,
        )

    def _toggle_password(self):
        self.password_entry.configure(show="" if self.show_password_var.get() else "●")

    def _remember_username_changed(self):
        """Unchecking immediately removes the locally remembered account name."""
        if not self.remember_username_var.get() and self.login_preferences is not None:
            if not self.login_preferences.clear():
                self.set_error("نام کاربری ذخیره‌شده پاک نشد؛ دسترسی پوشه اطلاعات را بررسی کنید.")

    def _persist_login_preference(self, username):
        if self.login_preferences is None:
            return
        if self.remember_username_var.get():
            success = self.login_preferences.save_username(username)
            if not success:
                messagebox.showwarning(
                    "ذخیره نام کاربری",
                    "ورود انجام شد، اما ذخیره نام کاربری روی این رایانه ممکن نشد.",
                    parent=self.root,
                )
        else:
            self.login_preferences.clear()

    def _submit_event(self, _event=None):
        self._submit()
        return "break"

    def _submit(self):
        if self._auth_action_busy:
            return
        # Normalize the username at the submit boundary instead of rewriting
        # its text buffer on focus-out. This keeps login independent from caret
        # and bidirectional rendering quirks while preserving Persian digits.
        username = normalize_persian_input_text(
            self.username_entry.get().strip(), convert_digits=True
        )
        password = self.password_entry.get()
        if not username or not password:
            self.set_error("نام کاربری و رمز عبور را وارد کنید.")
            return
        self._auth_action_busy = True
        self.login_button.configure(state="disabled", text="در حال بررسی رمز / PIN…")
        self.username_entry.configure(state="disabled")
        self.fingerprint_icon.configure(state="disabled", cursor="arrow")
        self.password_entry.configure(state="disabled")
        self._draw_fingerprint_icon()
        self.root.update_idletasks()
        try:
            session = self.identity_service.authenticate(username, password, device_id=self._device_id())
        except Exception as exc:
            self._auth_action_busy = False
            self.login_button.configure(state="normal", text="ورود با رمز / PIN")
            self.username_entry.configure(state="normal")
            self.password_entry.configure(state="normal")
            self._refresh_biometric_buttons()
            if isinstance(exc, AuthenticationError):
                self.set_error(str(exc))
            else:
                self.set_error("ورود انجام نشد: {0}".format(exc))
            return
        self._persist_login_preference(username)
        self.root.unbind("<Return>")
        self.on_authenticated(session)

    @staticmethod
    def _device_id():
        import platform
        return platform.node()[:120]


class LoginBackupRestoreScreen(AuthScreen):
    """Restore a verified business backup from the login screen, before login."""

    def __init__(self, root, data_directory, on_back, font_family="Vazirmatn"):
        self.data_directory = str(data_directory or "")
        self.on_back = on_back
        self.selected_path = ""
        self.legacy_access = None
        self.verdict = None
        super(LoginBackupRestoreScreen, self).__init__(root, font_family)
        self.card.configure(width=570, height=520)
        self._title(
            "بازیابی اطلاعات از نسخهٔ پشتیبان",
            "فایل پشتیبان رسم کاسبی را انتخاب کنید. پس از بررسی سلامت، اطلاعات بنگاه بازیابی می‌شود و برنامه دوباره راه‌اندازی خواهد شد.",
        )
        tk.Label(
            self.card,
            text=("این فرایند برای زمانی است که اطلاعات قبلی را به رایانهٔ جدید منتقل کرده‌اید. "
                  "نام کاربری و رمز عبور پس از بازیابی، همان اطلاعات موجود در نسخهٔ پشتیبان خواهد بود."),
            font=(self.font_family, 8), bg=self.colors["accent_soft"], fg=self.colors["navy"],
            wraplength=500, justify="right", anchor="e", padx=12, pady=10,
        ).pack(fill="x", padx=26, pady=(8, 10))
        self.path_label = tk.Label(
            self.card, text="هنوز فایلی انتخاب نشده است.", font=(self.font_family, 8),
            bg=self.colors["card"], fg=self.colors["muted"], wraplength=500,
            justify="center", anchor="center",
        )
        self.path_label.pack(fill="x", padx=28, pady=(10, 4))
        self.select_button = self._button(self.card, "انتخاب فایل نسخهٔ پشتیبان", self._select_file, primary=False)
        self.select_button.pack(fill="x", padx=28, pady=(4, 5))
        self.details_label = tk.Label(
            self.card, text="فایل‌های ZIP و نسخه‌های رمزگذاری‌شدهٔ قدیمی RKBak پشتیبانی می‌شوند.",
            font=(self.font_family, 8), bg=self.colors["card"], fg=self.colors["muted"],
            justify="center", wraplength=500,
        )
        self.details_label.pack(fill="x", padx=24, pady=(2, 6))
        self._error_label(self.card)
        self.restore_button = self._button(self.card, "بررسی و آماده‌سازی بازیابی", self._prepare_restore)
        self.restore_button.configure(state="disabled")
        self._emphasize_primary_action(self.restore_button)
        self.restore_button.pack(fill="x", padx=28, pady=(5, 6))
        self.back_button = tk.Button(
            self.card, text="بازگشت به صفحهٔ ورود", command=self._back,
            font=(self.font_family, 8), bg=self.colors["card"], fg=self.colors["navy_2"],
            activebackground=self.colors["card"], relief="flat", bd=0, cursor="hand2",
        )
        self.back_button.pack(pady=(2, 8))

    def _back(self):
        self.root.unbind("<Return>")
        self.on_back()

    def _verify_legacy_encrypted(self, path):
        from rasme_shared_core import encrypted_backup as encrypted_backup_core
        metadata = encrypted_backup_core.inspect_encrypted_backup(path)
        if metadata.get("recovery_wrapped"):
            try:
                key = encrypted_backup_core.load_local_recovery_key(self.data_directory)
                verdict = encrypted_backup_core.verify_encrypted_backup(path, recovery_key=key)
                if verdict.get("ok"):
                    return verdict, {"password": None, "recovery_key": key}
            except Exception:
                pass
        if metadata.get("password_wrapped"):
            password = simpledialog.askstring(
                "نسخهٔ پشتیبان رمزگذاری‌شده",
                "رمز این نسخهٔ پشتیبان قدیمی را وارد کنید:", parent=self.root, show="*",
            )
            if password:
                verdict = encrypted_backup_core.verify_encrypted_backup(path, password=password)
                if verdict.get("ok"):
                    return verdict, {"password": password, "recovery_key": None}
        if metadata.get("recovery_wrapped"):
            key_path = filedialog.askopenfilename(
                parent=self.root, title="انتخاب کلید بازیابی",
                filetypes=(("کلید بازیابی رسم کاسبی", "*.rkey"), ("همهٔ فایل‌ها", "*.*")),
            )
            if key_path:
                with open(key_path, "r", encoding="utf-8") as stream:
                    key = encrypted_backup_core.parse_recovery_key(stream.read())
                verdict = encrypted_backup_core.verify_encrypted_backup(path, recovery_key=key)
                if verdict.get("ok"):
                    return verdict, {"password": None, "recovery_key": key}
        raise ValueError("نسخهٔ پشتیبان رمزگذاری‌شده با رمز یا کلید بازیابی موجود باز نشد.")

    def _select_file(self):
        path = filedialog.askopenfilename(
            parent=self.root, title="انتخاب نسخهٔ پشتیبان رسم کاسبی",
            initialdir=self.data_directory if os.path.isdir(self.data_directory) else None,
            filetypes=(("نسخه‌های پشتیبان رسم کاسبی", "*.zip *.rkbak"), ("همهٔ فایل‌ها", "*.*")),
        )
        if not path:
            return
        self.selected_path = ""
        self.legacy_access = None
        self.verdict = None
        try:
            if path.lower().endswith(".rkbak"):
                verdict, access = self._verify_legacy_encrypted(path)
                self.legacy_access = access
            else:
                from rasme_shared_core import backup as backup_core
                verdict = backup_core.verify_backup(path)
            if not verdict or not verdict.get("ok"):
                problems = (verdict or {}).get("problems") or ["ساختار یا سلامت نسخهٔ پشتیبان تأیید نشد."]
                raise ValueError("این نسخهٔ پشتیبان قابل بازیابی نیست:\n" + "\n".join(problems))
            self.selected_path = path
            self.verdict = verdict
            self.path_label.configure(text=path, fg=self.colors["text"])
            database_count = verdict.get("files", verdict.get("databases", 0))
            attachment_count = verdict.get("attachments", 0)
            self.details_label.configure(
                text="سلامت فایل تأیید شد. تعداد پایگاه‌ها: {} | فایل‌های ضمیمه: {}".format(
                    database_count, attachment_count
                ), fg=self.colors["success"],
            )
            self.restore_button.configure(state="normal")
            self.set_error("")
        except Exception as exc:
            self.path_label.configure(text=os.path.basename(path), fg=self.colors["danger"])
            self.details_label.configure(text=str(exc), fg=self.colors["danger"])
            self.restore_button.configure(state="disabled")
            self.set_error("فایل انتخاب‌شده تأیید نشد.")

    def _prepare_restore(self):
        if not self.selected_path or not self.verdict or not self.verdict.get("ok"):
            self.set_error("ابتدا یک نسخهٔ پشتیبان سالم انتخاب کنید.")
            return
        details = (
            "اطلاعات فعلی این رایانه با اطلاعات نسخهٔ انتخاب‌شده جایگزین می‌شود.\n"
            "حساب‌های کاربری، اطلاعات پایه، اسناد، پایگاه‌های داده و فایل‌های ضمیمهٔ موجود در نسخهٔ پشتیبان بازیابی می‌شوند.\n\n"
            "مجوز نصب، هویت رمزنگاری‌شدهٔ دستگاه و قفل انتقال در این نسخهٔ پشتیبان نیستند و تغییر نمی‌کنند.\n"
            "پس از بازیابی باید با نام کاربری و رمز موجود در همان نسخهٔ پشتیبان وارد شوید.\n\n"
            "پیش از جایگزینی، از اطلاعات فعلی این رایانه نیز نسخهٔ احتیاطی تهیه می‌شود. ادامه می‌دهید؟"
        )
        if not messagebox.askyesno("تأیید نهایی بازیابی اطلاعات", details, parent=self.root):
            return
        try:
            from rasme_kasebi_persian import __version__
            from rasme_shared_core import backup as backup_core
            database_files = backup_core.database_files(self.data_directory)
            safety_path = ""
            if database_files:
                safety_dir = os.path.join(self.data_directory, "recovery_before_restore")
                os.makedirs(safety_dir, exist_ok=True)
                safety_path = backup_core.create_backup(
                    self.data_directory, safety_dir, app_version=__version__
                )
            if self.selected_path.lower().endswith(".rkbak"):
                from rasme_shared_core import encrypted_backup as encrypted_backup_core
                result = encrypted_backup_core.prepare_encrypted_restore(
                    self.selected_path, self.data_directory,
                    password=self.legacy_access.get("password") if self.legacy_access else None,
                    recovery_key=self.legacy_access.get("recovery_key") if self.legacy_access else None,
                    safety_backup_path=safety_path or None,
                )
            else:
                result = backup_core.prepare_restore(
                    self.selected_path, self.data_directory, safety_backup_path=safety_path or None
                )
        except Exception as exc:
            messagebox.showerror(
                "آماده‌سازی بازیابی ناموفق بود",
                "اطلاعات فعلی تغییر نکرده‌اند.\n\n{}".format(exc), parent=self.root,
            )
            return
        messagebox.showinfo(
            "بازیابی آماده شد",
            "نسخهٔ پشتیبان بررسی و برای بازیابی آماده شد. برنامه اکنون بسته می‌شود.\n\n"
            "با اجرای دوبارهٔ رسم کاسبی، اطلاعات بازیابی می‌شود. سپس با نام کاربری و رمز همان نسخهٔ پشتیبان وارد شوید.\n\n"
            "نسخهٔ احتیاطی اطلاعات فعلی: {}".format(safety_path or "اطلاعات فعلی پایگاه داده‌ای نداشت"),
            parent=self.root,
        )
        try:
            self.root.destroy()
        except Exception:
            pass


class RecoveryScreen(AuthScreen):
    def __init__(self, root, identity_service, on_recovered, on_back, font_family="Vazirmatn"):
        self.identity_service = identity_service
        self.on_recovered = on_recovered
        self.on_back = on_back
        super(RecoveryScreen, self).__init__(root, font_family)
        self.card.configure(width=500, height=600)
        self._title(
            "بازیابی رمز عبور",
            "با یکی از کدهای بازیابی یک‌بارمصرف که هنگام راه‌اندازی یا صدور مجدد دریافت کرده‌اید، رمز تازه تعیین کنید.",
        )
        self.username_entry = self._field(self.card, "نام کاربری", pady=(8, 0))
        self.code_entry = self._field(self.card, "کد بازیابی (۱۶ نویسه؛ خط تیره قابل قبول است)", pady=(9, 0))
        self.password_entry = self._field(self.card, "رمز عبور جدید (حداقل ۶ نویسه)", show="●", pady=(9, 0))
        self.confirm_entry = self._field(self.card, "تکرار رمز عبور جدید", show="●", pady=(9, 0))
        self.show_password_var = tk.BooleanVar(value=False)
        show_row, _show_check, _show_label = build_rtl_checkbox(
            self.card, "نمایش رمزها", self.show_password_var, self.font_family,
            bg=self.colors["card"], fg=self.colors["muted"], selectcolor=self.colors["card"],
            command=self._toggle_passwords, font_size=8, padx=2,
        )
        show_row.pack(anchor="e", padx=32, pady=(5, 0))
        self._error_label(self.card)
        self.recover_button = self._button(
            self.card, "ثبت رمز جدید و صدور کدهای تازه", self._submit
        )
        # Make the primary recovery action easier to notice and click while
        # keeping a balanced margin around it on compact Windows displays.
        # Match the prominent confirmation button shown after recovery-code
        # issuance, so the main action has the same visual weight throughout.
        self._emphasize_primary_action(self.recover_button)
        self.recover_button.pack(
            fill="x", padx=28, pady=(5, 7)
        )
        self.back_button = tk.Button(
            self.card, text="بازگشت به صفحه ورود", command=self._back,
            font=(self.font_family, 8), bg=self.colors["card"], fg=self.colors["navy_2"],
            activebackground=self.colors["card"], relief="flat", bd=0, cursor="hand2",
        )
        self.back_button.pack(pady=(2, 10))
        self.username_entry.focus_set()
        self.root.bind("<Return>", self._submit_event)

    def _toggle_passwords(self):
        mask = "" if self.show_password_var.get() else "●"
        self.password_entry.configure(show=mask)
        self.confirm_entry.configure(show=mask)

    def _back(self):
        self.root.unbind("<Return>")
        self.on_back()

    def _submit_event(self, _event=None):
        self._submit()
        return "break"

    def _submit(self):
        if self.password_entry.get() != self.confirm_entry.get():
            self.set_error("رمز جدید و تکرار آن یکسان نیستند.")
            return
        if not self.username_entry.get().strip() or not self.code_entry.get().strip():
            self.set_error("نام کاربری و کد بازیابی را وارد کنید.")
            return
        try:
            result = self.identity_service.recover_with_code(
                self.username_entry.get().strip(), self.code_entry.get().strip(), self.password_entry.get()
            )
        except Exception as exc:
            self.set_error(str(exc))
            return
        self.root.unbind("<Return>")
        self.on_recovered(result)


class RecoveryCodesScreen(AuthScreen):
    """Display one-time recovery codes with a compact, screen-aware layout."""

    def __init__(self, root, codes, on_continue, font_family="Vazirmatn",
                 heading="کدهای بازیابی مدیر اصلی", notice=""):
        self.codes = list(codes or [])
        self.on_continue = on_continue
        self.acknowledged = False
        super(RecoveryCodesScreen, self).__init__(root, font_family)

        # Keep the complete recovery-code workflow visible on short Windows 7
        # desktop work areas (often 720-730 px high after the taskbar).
        try:
            root.update_idletasks()
            available_height = root.winfo_height()
            if available_height <= 1:
                available_height = root.winfo_screenheight()
        except tk.TclError:
            available_height = 768
        card_height = min(660, max(540, int(available_height) - 48))
        self.card.configure(width=540, height=card_height)
        # Center the now-compact card vertically; the recovery warning itself
        # is explicitly placed near the top of the card, not below the codes.
        self.card.place_configure(relx=0.5, rely=0.5, anchor="center")
        card_children = self.card.winfo_children()
        if card_children:
            card_children[0].pack_configure(padx=18, pady=(8, 2))

        self._title(
            heading,
            "این کدها یک‌بارمصرف‌اند؛ آن‌ها را خارج از رایانه و در محل امن نگهداری کنید.",
        )
        card_children = self.card.winfo_children()
        if len(card_children) >= 3:
            card_children[1].pack_configure(pady=(5, 1))
            card_children[2].pack_configure(pady=(0, 4))

        # The essential consequence of losing the password is deliberately
        # moved near the top, immediately under the title, so it is not hidden
        # below the fold on a short display.
        self.forgot_note = tk.Label(
            self.card,
            text="اگه رمز عبورت رو فراموش کردی، حساب رو فقط با یکی از کدهای زیر می‌تونی آفلاین بازیابی کنی.",
            font=(self.font_family, 8, "bold"),
            bg="#FFF1D6", fg="#754A00",
            wraplength=460, justify="center", anchor="center",
            padx=8, pady=5,
        )
        self.forgot_note.pack(fill="x", padx=28, pady=(0, 7))

        if notice:
            self.notice_label = tk.Label(
                self.card, text=notice, font=(self.font_family, 7),
                bg=self.colors["card"], fg=self.colors["success"],
                anchor="center", justify="center", wraplength=450,
            )
            self.notice_label.pack(fill="x", padx=26, pady=(0, 2))
        else:
            self.notice_label = None

        self.warning_label = tk.Label(
            self.card,
            text="هر کد فقط یک‌بار قابل استفاده است؛ پس از بازیابی فقط کدهای تازه معتبرند.",
            font=(self.font_family, 7), bg=self.colors["accent_soft"],
            fg=self.colors["navy"], wraplength=450,
            justify="center", anchor="center", padx=8, pady=4,
        )
        self.warning_label.pack(fill="x", padx=30, pady=(0, 7))

        codes_text = "\n".join(self.codes)
        self.codes_box = tk.Text(
            self.card, height=10, width=28, font=(self.font_family, 9, "bold"),
            bg=self.colors["input"], fg=self.colors["navy"], relief="flat",
            borderwidth=0, wrap="none", padx=10, pady=4,
            highlightthickness=1, highlightbackground=self.colors["border"],
        )
        self.codes_box.insert("1.0", codes_text)
        self.codes_box.configure(state="disabled")
        self.codes_box.pack(fill="x", padx=50, pady=(0, 5))

        # Smaller than the primary action, but still a clearly recognizable
        # secondary button with a visible outline and high-contrast label.
        self.copy_button = tk.Button(
            self.card, text="کپی همه کدها", command=self._copy,
            font=(self.font_family, 8, "bold"),
            bg=self.colors["accent_soft"], fg=self.colors["navy"],
            activebackground=self.colors["accent"], activeforeground="#FFFFFF",
            relief="solid", bd=1, highlightthickness=1,
            highlightbackground=self.colors["border"],
            padx=12, pady=4, cursor="hand2",
        )
        self.copy_button.pack(pady=(0, 2))

        self.copy_feedback_var = tk.StringVar(value="")
        self.copy_feedback_label = tk.Label(
            self.card, textvariable=self.copy_feedback_var,
            font=(self.font_family, 7), bg=self.colors["card"],
            fg=self.colors["success"], anchor="center",
        )
        self.copy_feedback_label.pack(fill="x", padx=20, pady=(0, 2))

        self.saved_var = tk.BooleanVar(value=False)
        saved_row, self.saved_checkbox, _saved_label = build_rtl_checkbox(
            self.card, "کدهای بازیابی را در محل امن ذخیره کرده‌ام", self.saved_var,
            self.font_family, bg=self.colors["card"], fg=self.colors["text"],
            selectcolor=self.colors["card"], command=self._toggle_continue,
            font_size=8, bold=True, padx=2,
        )
        saved_row.pack(pady=(3, 0))

        self.continue_button = self._button(
            self.card, "همه چیز را ذخیره کردم؛ ادامه بده",
            self._continue, state="disabled"
        )
        # Preserve a large, unmistakable primary action while keeping the
        # overall card short enough for lower-resolution screens.
        self._emphasize_primary_action(self.continue_button)
        self.continue_button.pack(fill="x", padx=28, pady=(5, 7))

    def _copy(self):
        """Copy recovery codes to the operating-system clipboard and verify them.

        Calling ``update`` (not only ``update_idletasks``) lets Tk complete the
        clipboard transfer before the user leaves this screen.  The clipboard
        is deliberately not cleared when Continue is pressed: doing so erased
        the copied codes immediately before the user could paste them elsewhere.
        """
        payload = "\n".join(self.codes)
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(payload)
            self.root.update()
            copied = self.root.clipboard_get()
            if copied != payload:
                raise tk.TclError("clipboard verification failed")
            self.copy_feedback_var.set("کدها با موفقیت کپی شدند؛ اکنون آن‌ها را در محل امن بچسبانید.")
        except tk.TclError:
            self.copy_feedback_var.set("کپی انجام نشد؛ کدها را دستی یادداشت کنید.")

    def _toggle_continue(self):
        self.continue_button.configure(state="normal" if self.saved_var.get() else "disabled")

    def _continue(self):
        if not self.saved_var.get():
            return
        self.acknowledged = True
        # Keep the operating-system clipboard intact so copied recovery codes
        # remain available after this screen is replaced by the login screen.
        self.codes = []
        self.on_continue()


class ChangePasswordScreen(AuthScreen):
    def __init__(self, root, identity_service, session, on_changed, font_family="Vazirmatn"):
        self.identity_service = identity_service
        self.session = session
        self.on_changed = on_changed
        super(ChangePasswordScreen, self).__init__(root, font_family)
        self.card.configure(width=480, height=520)
        self._title(
            "تغییر رمز عبور",
            "برای این حساب تغییر رمز الزامی است. پس از ثبت رمز جدید، دوباره وارد نرم‌افزار شوید.",
        )
        self.current_entry = self._field(self.card, "رمز عبور فعلی", show="●", pady=(12, 0))
        self.new_entry = self._field(self.card, "رمز عبور جدید (حداقل ۶ نویسه)", show="●", pady=(10, 0))
        self.confirm_entry = self._field(self.card, "تکرار رمز عبور جدید", show="●", pady=(10, 0))
        self.show_var = tk.BooleanVar(value=False)
        show_row, _show_check, _show_label = build_rtl_checkbox(
            self.card, "نمایش رمزها", self.show_var, self.font_family,
            bg=self.colors["card"], fg=self.colors["muted"], selectcolor=self.colors["card"],
            command=self._toggle, font_size=8, padx=2,
        )
        show_row.pack(anchor="e", padx=32, pady=(5, 0))
        self._error_label(self.card)
        self._button(self.card, "ثبت رمز جدید", self._submit).pack(fill="x", padx=32, pady=(14, 12))
        self.current_entry.focus_set()

    def _toggle(self):
        mask = "" if self.show_var.get() else "●"
        for entry in (self.current_entry, self.new_entry, self.confirm_entry):
            entry.configure(show=mask)

    def _submit(self):
        if self.new_entry.get() != self.confirm_entry.get():
            self.set_error("رمز جدید و تکرار آن یکسان نیستند.")
            return
        try:
            self.identity_service.change_password(
                self.session["user_id"], self.current_entry.get(), self.new_entry.get()
            )
        except Exception as exc:
            self.set_error(str(exc))
            return
        self.on_changed()
