"""Per-user idle-session lock preferences."""
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog

from rasme_kasebi_persian.ui.kodkhoda_layout import theme_colors, build_kodkhoda_header, build_kodkhoda_button, build_rtl_field_caption
from rasme_shared_core.persian_text import to_persian_digits, to_standard_digits, rtl_isolated_text_run
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_kasebi_persian.ui.wait_dialog import run_background_task


class SessionSettingsFrame(object):
    """Let the currently signed-in user manage only their own idle-lock policy."""

    def __init__(self, parent, identity_service, user_id, font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", on_saved=None, on_cancel=None):
        self.parent = parent
        self.identity_service = identity_service
        self.user_id = str(user_id or "")
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_saved = on_saved
        self.on_cancel = on_cancel
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._load()
        self._build()

    def _load(self):
        self.preferences = self.identity_service.get_user_session_preferences(self.user_id)
        self.enabled_var = tk.BooleanVar(value=bool(self.preferences.get("idle_lock_enabled", True)))
        timeout = int(self.preferences.get("idle_timeout_minutes", 30))
        timeout = min(120, max(1, timeout))
        self.timeout_var = tk.StringVar(value=to_persian_digits(str(timeout)))

    def _build(self):
        c = self.colors
        build_kodkhoda_header(self.frame, "تنظیمات نشست", self.font_family, self.theme_name, height=54)
        host = tk.Frame(self.frame, bg=c["background"])
        host.pack(fill="both", expand=True, padx=18, pady=14)
        card = tk.Frame(host, bg=c["surface"], highlightbackground=c["border"], highlightthickness=1)
        card.pack(fill="x", anchor="n")

        tk.Label(
            card,
            text="این تنظیمات فقط برای حساب کاربری فعلی ذخیره می‌شود و تنظیمات سایر کاربران را تغییر نمی‌دهد.",
            font=(self.font_family, 9), bg=c["surface"], fg=c["muted"],
            anchor="e", justify="right", wraplength=900,
        ).pack(fill="x", padx=18, pady=(16, 10))

        option_row = tk.Frame(card, bg=c["surface"])
        option_row.pack(fill="x", padx=18, pady=6)
        option, self.enabled_check, _option_label = build_rtl_checkbox(
            option_row, "قفل خودکار نشست پس از عدم فعالیت فعال باشد", self.enabled_var,
            self.font_family, c["surface"], c["text"], selectcolor=c["accent_soft"],
            command=self._sync_enabled, font_size=10, bold=True,
        )
        option.pack(side="right", anchor="e")

        time_row = tk.Frame(card, bg=c["surface"])
        time_row.pack(fill="x", padx=18, pady=(10, 4))
        build_rtl_field_caption(
            time_row, "مدت عدم فعالیت پیش از قفل نشست (دقیقه)", self.font_family, 9,
            c["surface"], c["text"], bold=True,
        ).pack(side="right", padx=(0, 10))
        values = tuple(to_persian_digits(str(value)) for value in range(1, 121))
        self.timeout_combo = ttk.Combobox(
            time_row, textvariable=self.timeout_var, values=values,
            state="readonly", justify="center", width=9,
            font=(self.font_family, 10),
        )
        self.timeout_combo.pack(side="right")
        self.timeout_combo.set(to_persian_digits(str(min(120, max(1, int(self.preferences.get("idle_timeout_minutes", 30)))))))

        tk.Label(
            card,
            text=rtl_isolated_text_run("می‌توانید زمان را از ۱ دقیقه تا ۱۲۰ دقیقه، یعنی ۲ ساعت،") +
                 rtl_isolated_text_run(" انتخاب کنید. پس از پایان این مدت، نشست قفل می‌شود و برای ادامه کار باید رمز عبور همین حساب دوباره وارد شود. قفل نشست به معنی حذف یا تغییر اطلاعات نیست."),
            font=(self.font_family, 8), bg=c["surface"], fg=c["muted"],
            anchor="e", justify="right", wraplength=900,
        ).pack(fill="x", padx=18, pady=(8, 14))

        self.status_var = tk.StringVar(value="")
        tk.Label(
            card, textvariable=self.status_var, font=(self.font_family, 8),
            bg=c["surface"], fg=c["accent"], anchor="e", justify="right",
        ).pack(fill="x", padx=18, pady=(0, 6))

        biometric_separator = tk.Frame(card, bg=c["border"], height=1)
        biometric_separator.pack(fill="x", padx=18, pady=(8, 8))
        tk.Label(
            card, text="ورود بیومتریک",
            font=(self.font_family, 11, "bold"), bg=c["surface"], fg=c["text"], anchor="e",
        ).pack(fill="x", padx=18, pady=(0, 3))
        tk.Label(
            card,
            text="برای فعال‌سازی یا غیرفعال‌سازی اثر انگشت، ابتدا رمز فعلی حساب تأیید می‌شود. ثبت و تأیید اثر انگشت توسط سرویس امنیتی ویندوز انجام می‌شود؛ رسم کاسبی تصویر یا الگوی اثر انگشت را ذخیره نمی‌کند.",
            font=(self.font_family, 8), bg=c["surface"], fg=c["muted"],
            anchor="e", justify="right", wraplength=900,
        ).pack(fill="x", padx=18, pady=(0, 8))
        self.biometric_rows = {}
        for method, label_text in (
            ("fingerprint", "اثر انگشت ویندوز"),
        ):
            row = tk.Frame(card, bg=c["surface"])
            row.pack(fill="x", padx=18, pady=3)
            status_var = tk.StringVar(value="")
            tk.Label(
                row, textvariable=status_var, font=(self.font_family, 8),
                bg=c["surface"], fg=c["text"], anchor="e", justify="right",
            ).pack(side="right", fill="x", expand=True, padx=(0, 8))
            enable_button = build_kodkhoda_button(
                row, "فعال‌سازی", lambda selected=method: self._manage_biometric(selected, True),
                self.font_family, self.theme_name, primary=True,
            )
            enable_button.pack(side="left", padx=3)
            disable_button = build_kodkhoda_button(
                row, "غیرفعال‌سازی", lambda selected=method: self._manage_biometric(selected, False),
                self.font_family, self.theme_name,
            )
            disable_button.pack(side="left", padx=3)
            self.biometric_rows[method] = {
                "label": label_text, "status_var": status_var,
                "enable_button": enable_button, "disable_button": disable_button,
            }
        self._refresh_biometric_status()

        actions = tk.Frame(host, bg=c["background"])
        actions.pack(fill="x", pady=(10, 0))
        build_kodkhoda_button(
            actions, "ذخیره تنظیمات نشست", self.save, self.font_family,
            self.theme_name, primary=True,
        ).pack(side="right", padx=3)
        build_kodkhoda_button(
            actions, "بازگشت", self.cancel, self.font_family, self.theme_name,
        ).pack(side="right", padx=3)
        self._sync_enabled()

    def _sync_enabled(self):
        try:
            self.timeout_combo.configure(state="readonly" if self.enabled_var.get() else "disabled")
        except tk.TclError:
            pass

    def save(self):
        try:
            timeout = int(to_standard_digits(self.timeout_var.get()).strip())
            if timeout < 1 or timeout > 120:
                raise ValueError("زمان باید بین ۱ تا ۱۲۰ دقیقه باشد.")
            result = self.identity_service.update_user_session_preferences(
                self.user_id,
                idle_lock_enabled=bool(self.enabled_var.get()),
                idle_timeout_minutes=timeout,
            )
            self.preferences = result
            self.status_var.set("تنظیمات شخصی نشست ذخیره شد.")
            if callable(self.on_saved):
                self.on_saved(result)
            messagebox.showinfo("تنظیمات نشست", "تنظیمات نشست برای حساب کاربری فعلی ذخیره شد.", parent=self.frame)
            return True
        except Exception as exc:
            messagebox.showerror("ذخیره تنظیمات نشست", str(exc), parent=self.frame)
            return False

    def _refresh_biometric_status(self):
        """Read Windows biometric capabilities away from the Tk event loop."""
        if getattr(self, "_biometric_status_busy", False):
            return
        self._biometric_status_busy = True
        self.status_var.set("در حال بررسی وضعیت حسگرها...")
        for row in self.biometric_rows.values():
            row["enable_button"].configure(state="disabled")
            row["disable_button"].configure(state="disabled")

        def _success(status):
            self._biometric_status_busy = False
            self._apply_biometric_status(status or {})

        def _error(exc):
            self._biometric_status_busy = False
            self.status_var.set("بررسی وضعیت بیومتریک انجام نشد: {0}".format(exc))
            for row in self.biometric_rows.values():
                row["enable_button"].configure(state="disabled")
                row["disable_button"].configure(state="disabled")

        self._biometric_status_handle = run_background_task(
            self.frame,
            lambda: self.identity_service.get_biometric_status(self.user_id),
            on_success=_success,
            on_error=_error,
            title="بررسی وضعیت ورود بیومتریک",
            message="در حال بررسی حسگر و تنظیمات امن ویندوز؛ پنجرهٔ برنامه پاسخ‌گو می‌ماند.",
            delay_ms=1800,
            modal=False,
        )

    def _apply_biometric_status(self, status):
        # The current UI intentionally exposes only fingerprint enrollment.
        mapping = {
            "fingerprint": ("fingerprint_available", "fingerprint_enabled"),
        }
        for method, keys in mapping.items():
            available, enabled = bool(status.get(keys[0])), bool(status.get(keys[1]))
            row = self.biometric_rows[method]
            if method == "fingerprint" and available and not status.get("fingerprint_enrolled_in_windows"):
                if enabled:
                    value = "{0}: در برنامه فعال است؛ اثر انگشت این حساب در ویندوز ثبت نشده".format(row["label"])
                else:
                    value = "{0}: ابتدا در تنظیمات ویندوز اثر انگشت ثبت کنید".format(row["label"])
            elif enabled:
                value = "{0}: فعال روی این رایانه".format(row["label"])
            elif available:
                value = "{0}: هنوز فعال نشده".format(row["label"])
            else:
                value = "{0}: در دسترس نیست".format(row["label"])
            row["status_var"].set(value)
            can_reenable_missing_fingerprint = (
                method == "fingerprint" and enabled and available
                and not status.get("fingerprint_enrolled_in_windows")
            )
            allow_enable = available and (not enabled or can_reenable_missing_fingerprint)
            row["enable_button"].configure(state="normal" if allow_enable else "disabled")
            row["disable_button"].configure(state="normal" if enabled else "disabled")
        self.status_var.set(status.get("message") or "وضعیت ورود بیومتریک به‌روز شد.")

    def _manage_biometric(self, method, enable):
        # Reject removed legacy methods before asking the user for any credentials.
        if method != "fingerprint":
            self.status_var.set("در این نسخه فقط تنظیم ورود با اثر انگشت در دسترس است.")
            return False
        action = "فعال‌سازی" if enable else "غیرفعال‌سازی"
        method_label = "اثر انگشت ویندوز"
        prompt = "برای {0} اثر انگشت، رمز فعلی حساب رسم کاسبی را وارد کنید:".format(action)
        password = simpledialog.askstring(
            "تأیید هویت رسم کاسبی — {0}".format(method_label), prompt,
            show="●", parent=self.frame,
        )
        if password is None:
            return False
        if getattr(self, "_biometric_manage_busy", False):
            return False
        self._biometric_manage_busy = True
        for row in self.biometric_rows.values():
            row["enable_button"].configure(state="disabled")
            row["disable_button"].configure(state="disabled")
        status_message = (
            "در حال {0} اثر انگشت؛ ممکن است درخواست حسگر ویندوز ظاهر شود. برنامه پاسخ‌گو می‌ماند.".format(action)
        )
        self.status_var.set(status_message)
        hwnd = int(self.frame.winfo_id())
        if enable:
            task = lambda: self.identity_service.enroll_biometric(
                self.user_id, password, method, hwnd=hwnd,
            )
        else:
            task = lambda: self.identity_service.revoke_biometric(
                self.user_id, password, method,
            )

        def _success(_result):
            self._biometric_manage_busy = False
            message = (
                "روش ورود با موفقیت برای همین حساب ویندوز و همین رایانه فعال شد."
                if enable else "این روش ورود برای حساب فعلی غیرفعال شد."
            )
            messagebox.showinfo("ورود بیومتریک", message, parent=self.frame)
            self._refresh_biometric_status()

        def _error(exc):
            self._biometric_manage_busy = False
            messagebox.showerror("تنظیم ورود بیومتریک", str(exc), parent=self.frame)
            self._refresh_biometric_status()

        self._biometric_manage_handle = run_background_task(
            self.frame, task,
            on_success=_success,
            on_error=_error,
            title="تنظیم ورود بیومتریک",
            message="در حال ارتباط با سرویس امنیتی ویندوز. لطفاً حسگر یا پنجرهٔ تأیید را تکمیل کنید.",
            delay_ms=700,
            modal=False,
        )
        return True

    def cancel(self):
        if callable(self.on_cancel):
            self.on_cancel()
        return True
