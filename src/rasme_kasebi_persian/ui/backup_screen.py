"""صفحهٔ پشتیبان‌گیری دستی: ساخت، بررسی سلامت و فهرست نسخه‌های پشتیبان."""
import os
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog

from rasme_kasebi_persian import __version__
from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_header, build_kodkhoda_section,
    configure_kodkhoda_treeview, configure_kodkhoda_tree_rows, insert_kodkhoda_row, theme_colors,
)
from rasme_shared_core import backup as backup_core
from rasme_shared_core import encrypted_backup as encrypted_backup_core  # legacy .rkbak restore only
from rasme_shared_core.backup_preferences import BackupPreferences, BackupPreferencesError, check_writable_directory
from rasme_shared_core.persian_text import to_persian_digits
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from rasme_kasebi_persian.ui.audit_helpers import record_ui_audit


def _size_text(size):
    if size >= 1024 * 1024:
        megabytes = round(size / (1024.0 * 1024.0), 1)
        return to_persian_digits(str(megabytes) + " مگابایت")
    return to_persian_digits("{} کیلوبایت".format(max(1, int(size / 1024))))


class BackupFrame(object):
    """پشتیبان‌گیری دستی از همهٔ پایگاه‌های داده با بررسی سلامت پس از ساخت."""

    def __init__(self, parent, data_directory, permissions, font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", is_main_owner=False):
        self.root = parent.winfo_toplevel()
        self.data_directory = data_directory
        self.permissions = set(permissions or ())
        self.is_main_owner = bool(is_main_owner)
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.preferences = BackupPreferences(self.data_directory)
        self.destination = self.preferences.load_destination()
        self.backup_settings = self.preferences.load_settings()
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._build()
        self.refresh()

    def _build_automatic_settings(self):
        section = build_kodkhoda_section(
            self.frame, "تنظیمات پشتیبان‌گیری خودکار", self.font_family, self.theme_name,
            padx=6, pady=2,
        )
        host = section.content
        self.auto_exit_var = tk.BooleanVar(master=self.frame, value=bool(self.backup_settings.get("backup_on_exit")))
        self.auto_schedule_var = tk.BooleanVar(master=self.frame, value=bool(self.backup_settings.get("scheduled_enabled")))
        self.schedule_time_var = tk.StringVar(master=self.frame, value=str(self.backup_settings.get("scheduled_time") or "23:00"))
        self.retention_var = tk.StringVar(master=self.frame, value=str(self.backup_settings.get("retention_days", 30)))
        row = tk.Frame(host, bg=self.colors["surface"])
        row.pack(fill="x", padx=8, pady=3)
        # Separate the indicator from its caption so the checkbox is visibly
        # before the Persian text (on its right in an RTL row), and the caption
        # remains clickable as well.
        self.auto_exit_check = tk.Checkbutton(
            row, text="", variable=self.auto_exit_var, indicatoron=True,
            font=(self.font_family, 9, "bold"), bg=self.colors["surface"],
            fg=self.colors["text"], activebackground=self.colors["surface"],
            activeforeground=self.colors["text"], selectcolor="#FFFFFF",
            relief="flat", bd=0, highlightthickness=0, padx=0,
        )
        self.auto_exit_check.pack(side="right", padx=(6, 0))
        self.auto_exit_label = tk.Label(
            row, text="پشتیبان‌گیری هنگام خروج از برنامه", font=(self.font_family, 9, "bold"),
            anchor="e", justify="right", bg=self.colors["surface"], fg=self.colors["text"],
        )
        self.auto_exit_label.pack(side="right", padx=(0, 10))
        self.auto_schedule_check = tk.Checkbutton(
            row, text="", variable=self.auto_schedule_var, indicatoron=True,
            font=(self.font_family, 9, "bold"), bg=self.colors["surface"],
            fg=self.colors["text"], activebackground=self.colors["surface"],
            activeforeground=self.colors["text"], selectcolor="#FFFFFF",
            relief="flat", bd=0, highlightthickness=0, padx=0,
        )
        self.auto_schedule_check.pack(side="right", padx=(6, 0))
        self.auto_schedule_label = tk.Label(
            row, text="پشتیبان‌گیری زمان‌بندی‌شدهٔ روزانه", font=(self.font_family, 9, "bold"),
            anchor="e", justify="right", bg=self.colors["surface"], fg=self.colors["text"],
        )
        self.auto_schedule_label.pack(side="right", padx=(0, 6))
        self.auto_exit_label.bind("<Button-1>", lambda _event: self._toggle_auto_setting(self.auto_exit_var))
        self.auto_schedule_label.bind("<Button-1>", lambda _event: self._toggle_auto_setting(self.auto_schedule_var))
        self.auto_exit_label.configure(cursor="hand2")
        self.auto_schedule_label.configure(cursor="hand2")
        options = tk.Frame(host, bg=self.colors["surface"])
        options.pack(fill="x", padx=8, pady=(0, 4))
        tk.Label(options, text="ساعت اجرا (ساعت:دقیقه)", bg=self.colors["surface"],
                 fg=self.colors["text"], font=(self.font_family, 8)).pack(side="right", padx=4)
        self.schedule_time_entry = ttk.Entry(options, textvariable=self.schedule_time_var, width=8, justify="center")
        self.schedule_time_entry.pack(side="right", padx=4)
        tk.Label(options, text="حذف خودکار نسخه‌های قدیمی پس از", bg=self.colors["surface"],
                 fg=self.colors["text"], font=(self.font_family, 8)).pack(side="right", padx=(12, 4))
        self.retention_combo = ttk.Combobox(
            options, textvariable=self.retention_var, values=("10", "20", "30", "50", "90"),
            state="readonly", width=5, justify="center",
        )
        self.retention_combo.pack(side="right", padx=4)
        tk.Label(options, text="روز", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 8)).pack(side="right", padx=2)
        self.save_auto_button = build_kodkhoda_button(
            host, "ذخیره تنظیمات خودکار", self.save_automatic_settings,
            self.font_family, self.theme_name, primary=True,
        )
        self.save_auto_button.pack(side="right", padx=8, pady=(0, 5))
        self.can_manage_auto_backup = self.is_main_owner or self._can_create()
        if not self.can_manage_auto_backup:
            for widget in (self.auto_exit_check, self.auto_schedule_check, self.schedule_time_entry,
                           self.retention_combo, self.save_auto_button):
                widget.configure(state="disabled")
            self.auto_exit_label.configure(state="disabled", fg=self.colors["muted"])
            self.auto_schedule_label.configure(state="disabled", fg=self.colors["muted"])
            tk.Label(host, text="برای تغییر این تنظیمات، دسترسی ایجاد نسخهٔ پشتیبان لازم است.",
                     bg=self.colors["surface"], fg=self.colors["muted"],
                     font=(self.font_family, 8), anchor="e").pack(fill="x", padx=8, pady=(0, 4))

    def _toggle_auto_setting(self, variable):
        if getattr(self, "can_manage_auto_backup", False):
            variable.set(not variable.get())

    def save_automatic_settings(self):
        if not (self.is_main_owner or self._can_create()):
            messagebox.showerror("دسترسی محدود", "برای تغییر تنظیمات پشتیبان‌گیری خودکار، دسترسی ایجاد نسخهٔ پشتیبان لازم است.", parent=self.root)
            return
        try:
            os.makedirs(self.destination, exist_ok=True)
            settings = self.preferences.save_settings({
                "backup_on_exit": self.auto_exit_var.get(),
                "scheduled_enabled": self.auto_schedule_var.get(),
                "scheduled_time": self.schedule_time_var.get().strip(),
                "retention_days": self.retention_var.get(),
                "destination": self.destination,
            })
            self.backup_settings = settings
            messagebox.showinfo("پشتیبان‌گیری", "تنظیمات پشتیبان‌گیری خودکار ذخیره شد.", parent=self.root)
        except Exception as exc:
            messagebox.showerror("پشتیبان‌گیری", str(exc), parent=self.root)

    def _can_create(self):
        return "backup.create" in self.permissions

    def _build(self):
        build_kodkhoda_header(
            self.frame, "پشتیبان‌گیری از اطلاعات", self.font_family, self.theme_name,
            height=UI_METRICS["form_header_height"],
        )
        self._build_automatic_settings()
        section = build_kodkhoda_section(
            self.frame, "ایجاد نسخهٔ پشتیبان", self.font_family, self.theme_name, padx=6, pady=2,
        )
        body = section.content
        self.path_var = tk.StringVar(value=self.destination)
        tk.Label(body, text="پوشهٔ ذخیرهٔ نسخه‌های پشتیبان", font=(self.font_family, 8, "bold"),
                 bg=self.colors["surface"], fg=self.colors["text"], anchor="e").pack(fill="x", padx=6, pady=(4, 0))
        tk.Label(body, textvariable=self.path_var, font=(self.font_family, 8),
                 bg=self.colors["surface"], fg=self.colors["muted"], anchor="w",
                 justify="left").pack(fill="x", padx=6, pady=(0, 4))
        buttons = tk.Frame(body, bg=self.colors["surface"])
        buttons.pack(fill="x", padx=4, pady=(0, 4))
        self.create_button = build_kodkhoda_button(
            buttons, "ایجاد نسخهٔ پشتیبان", self.create_backup, self.font_family,
            self.theme_name, primary=True,
        )
        self.create_button.pack(side="right", padx=3)
        self.choose_button = build_kodkhoda_button(
            buttons, "انتخاب پوشه", self.choose_folder, self.font_family, self.theme_name,
        )
        self.choose_button.pack(side="right", padx=3)
        self.verify_button = build_kodkhoda_button(
            buttons, "بررسی سلامت نسخهٔ انتخاب‌شده", self.verify_selected,
            self.font_family, self.theme_name,
        )
        self.verify_button.pack(side="right", padx=3)
        self.restore_button = build_kodkhoda_button(
            buttons, "بازیابی نسخهٔ انتخاب‌شده", self.restore_selected,
            self.font_family, self.theme_name,
        )
        self.restore_button.configure(bg=self.colors["danger"], fg="#FFFFFF", relief="flat", bd=0)
        self.restore_button.pack(side="right", padx=3)
        self.restore_file_button = build_kodkhoda_button(
            buttons, "بازیابی از فایل…", self.restore_from_file,
            self.font_family, self.theme_name,
        )
        self.restore_file_button.configure(bg=self.colors["danger"], fg="#FFFFFF", relief="flat", bd=0)
        self.restore_file_button.pack(side="right", padx=3)
        if "backup.restore" not in self.permissions:
            self.restore_button.configure(state="disabled")
            self.restore_file_button.configure(state="disabled")
        if not self._can_create():
            self.create_button.configure(state="disabled")

        table_section = build_kodkhoda_section(
            self.frame, "نسخه‌های پشتیبان موجود", self.font_family, self.theme_name, padx=6, pady=2,
        )
        host = table_section.content
        host.pack(fill="both", expand=True, padx=1, pady=1)
        style_name, _ = configure_kodkhoda_treeview(
            self.root, self.font_family, self.theme_name, style_prefix="BackupList",
        )
        self.columns = ("size", "modified", "name")
        self.tree = ttk.Treeview(host, columns=self.columns, displaycolumns=self.columns,
                                 show="headings", style=style_name, height=10)
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        for column, title, width in (("size", "حجم", 110), ("modified", "تاریخ ایجاد", 190), ("name", "نام فایل", 420)):
            self.tree.heading(column, text=title, anchor="e")
            self.tree.column(column, width=width, minwidth=60, anchor="e", stretch=True)
        scrollbar = ttk.Scrollbar(host, orient="vertical", command=self.tree.yview)
        scrollbar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.status_var = tk.StringVar(value="")
        tk.Label(self.frame, textvariable=self.status_var, font=(self.font_family, 8),
                 bg=self.colors["background"], fg=self.colors["muted"], anchor="e",
                 wraplength=900, justify="right").pack(fill="x", padx=8, pady=(1, 3))

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        self._items = {}
        for item in backup_core.list_backups(self.destination):
            iid = insert_kodkhoda_row(self.tree, "", "end", values=(
                _size_text(item["size"]),
                to_persian_digits(item["modified"].strftime("%Y-%m-%d %H:%M")),
                item["name"],
            ))
            self._items[iid] = item
        self.status_var.set(to_persian_digits("تعداد نسخه‌ها: {}".format(len(self._items))))

    def choose_folder(self):
        initial = self.destination if os.path.isdir(self.destination) else os.path.dirname(self.data_directory)
        chosen = filedialog.askdirectory(parent=self.root, initialdir=initial,
                                         title="انتخاب پوشهٔ پشتیبان")
        if chosen:
            try:
                check_writable_directory(chosen)
                self.destination = self.preferences.save_destination(chosen)
                record_ui_audit(self.root, "پشتیبان‌گیری", "تغییر مسیر ذخیرهٔ نسخه‌های پشتیبان",
                                "تنظیمات پشتیبان", "backup_destination",
                                {"path_name": os.path.basename(os.path.normpath(chosen))})
            except BackupPreferencesError as exc:
                messagebox.showerror("مسیر پشتیبان", str(exc), parent=self.root)
                return None
            self.path_var.set(self.destination)
            self.refresh()
            self.status_var.set("مسیر ذخیرهٔ نسخه‌های پشتیبان ذخیره شد.")
            return self.destination
        return None

    def create_backup(self):
        if not self._can_create():
            messagebox.showwarning("دسترسی نداشتن", "مجوز ایجاد نسخهٔ پشتیبان برای حساب شما فعال نیست.", parent=self.root)
            return None
        try:
            os.makedirs(self.destination, exist_ok=True)
            check_writable_directory(self.destination)
            path = backup_core.create_backup(self.data_directory, self.destination, app_version=__version__)
        except (backup_core.BackupError, BackupPreferencesError, OSError) as exc:
            record_ui_audit(self.root, "پشتیبان‌گیری", "ایجاد نسخهٔ پشتیبان", "نسخهٔ پشتیبان", "",
                            {"error_type": exc.__class__.__name__}, "ناموفق: " + exc.__class__.__name__)
            messagebox.showerror("پشتیبان‌گیری ناموفق", str(exc), parent=self.root)
            return None
        record_ui_audit(self.root, "پشتیبان‌گیری", "ایجاد نسخهٔ پشتیبان", "نسخهٔ پشتیبان",
                        os.path.basename(path), {"file_name": os.path.basename(path), "integrity_check": "ok"})
        self.refresh()
        self.status_var.set("نسخهٔ پشتیبان ساخته و سلامت آن تأیید شد: " + path)
        messagebox.showinfo("پشتیبان‌گیری انجام شد",
                            "نسخهٔ پشتیبان ساخته شد و بررسی سلامت آن موفق بود.\n\n" + path, parent=self.root)
        return path

    def _legacy_encrypted_access(self, path):
        """Restore only legacy encrypted backups; new ZIP backups use the simple original flow."""
        try:
            metadata = encrypted_backup_core.inspect_encrypted_backup(path)
        except Exception as exc:
            messagebox.showerror("نسخهٔ پشتیبان قدیمی", str(exc), parent=self.root)
            return None

        # First use the already-installed local key, without asking the user anything.
        if metadata.get("recovery_wrapped"):
            try:
                key = encrypted_backup_core.load_local_recovery_key(self.data_directory)
                verdict = encrypted_backup_core.verify_encrypted_backup(path, recovery_key=key)
                if verdict.get("ok"):
                    return {"verdict": verdict, "password": None, "recovery_key": key}
            except Exception:
                pass

        # Only legacy files can trigger an additional prompt. Ordinary .zip backups never do.
        if metadata.get("password_wrapped"):
            password = simpledialog.askstring(
                "نسخهٔ پشتیبان قدیمی", "این فایل با نسخهٔ قدیمی نرم‌افزار ساخته شده است. رمز آن را وارد کنید:",
                parent=self.root, show="*",
            )
            if password:
                verdict = encrypted_backup_core.verify_encrypted_backup(path, password=password)
                if verdict.get("ok"):
                    return {"verdict": verdict, "password": password, "recovery_key": None}

        if metadata.get("recovery_wrapped"):
            key_path = filedialog.askopenfilename(
                parent=self.root, title="انتخاب کلید بازیابی برای نسخهٔ قدیمی",
                filetypes=(("کلید بازیابی رسم کاسبی", "*.rkey"), ("همهٔ فایل‌ها", "*.*")),
            )
            if key_path:
                try:
                    with open(key_path, "r", encoding="utf-8") as stream:
                        key = encrypted_backup_core.parse_recovery_key(stream.read())
                    verdict = encrypted_backup_core.verify_encrypted_backup(path, recovery_key=key)
                    if verdict.get("ok"):
                        return {"verdict": verdict, "password": None, "recovery_key": key}
                    messagebox.showerror("بازیابی نسخهٔ قدیمی", "کلید انتخاب‌شده این فایل را باز نمی‌کند.", parent=self.root)
                except Exception as exc:
                    messagebox.showerror("کلید بازیابی", str(exc), parent=self.root)
        else:
            messagebox.showerror(
                "بازیابی نسخهٔ قدیمی",
                "این نسخهٔ پشتیبان باز نشد. اگر رمز آن را دارید، دوباره بازیابی را آغاز کنید؛ در غیر این صورت فایل سالم یا کلید بازیابی لازم است.",
                parent=self.root,
            )
        return None

    def _verify_backup_path(self, path):
        if str(path).lower().endswith(".rkbak"):
            access = self._legacy_encrypted_access(path)
            return (access.get("verdict"), access) if access else (None, None)
        return backup_core.verify_backup(path), None

    def _prepare_restore(self, path, safety_path, legacy_access=None):
        if legacy_access:
            return encrypted_backup_core.prepare_encrypted_restore(
                path, self.data_directory, password=legacy_access.get("password"),
                recovery_key=legacy_access.get("recovery_key"), safety_backup_path=safety_path,
            )
        return backup_core.prepare_restore(path, self.data_directory, safety_backup_path=safety_path)

    def restore_selected(self):
        if "backup.restore" not in self.permissions:
            messagebox.showwarning("دسترسی نداشتن", "مجوز بازیابی نسخهٔ پشتیبان برای حساب شما فعال نیست.", parent=self.root)
            return None
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("انتخاب نسخه", "ابتدا یک نسخهٔ پشتیبان را از فهرست انتخاب کنید.", parent=self.root)
            return None
        item = self._items.get(selected[0])
        verdict, legacy_access = self._verify_backup_path(item["path"])
        if not verdict:
            return None
        if not verdict.get("ok"):
            messagebox.showerror("بازیابی پشتیبان", "نسخهٔ انتخاب‌شده سالم نیست و قابل بازیابی نیست.\n" +
                                 "\n".join(verdict.get("problems", ())), parent=self.root)
            return None
        warning = (
            "اطلاعات فعلی برنامه با نسخهٔ پشتیبان جایگزین می‌شود.\n"
            "برای جلوگیری از تداخل با پایگاه‌های باز، بازیابی پس از بسته‌شدن برنامه و در اجرای بعدی انجام می‌شود.\n\n"
            "آیا این نسخه را برای بازیابی آماده می‌کنید؟"
        )
        if not ask_yes_no("تأیید بازیابی اطلاعات", warning, parent=self.root):
            return None
        try:
            safety_path = self._create_pre_restore_safety_backup()
            result = self._prepare_restore(item["path"], safety_path, legacy_access)
        except Exception as exc:
            record_ui_audit(self.root, "پشتیبان‌گیری", "آماده‌سازی بازیابی", "نسخهٔ پشتیبان",
                            os.path.basename(item["path"]), {"error_type": exc.__class__.__name__},
                            "ناموفق: " + exc.__class__.__name__)
            messagebox.showerror("آماده‌سازی بازیابی", str(exc), parent=self.root)
            return None
        record_ui_audit(self.root, "پشتیبان‌گیری", "آماده‌سازی بازیابی", "نسخهٔ پشتیبان",
                        os.path.basename(item["path"]), {"file_name": os.path.basename(item["path"]),
                                                           "safety_backup_created": True})
        messagebox.showinfo(
            "بازیابی آماده شد",
            "نسخهٔ پشتیبان با موفقیت بررسی و آماده شد. اکنون برنامه بسته می‌شود.\n"
            "پیش از بازیابی، از اطلاعات فعلی نیز نسخهٔ احتیاطی تهیه شد:\n{}\n\n"
            "با اجرای دوبارهٔ رسم کاسبی، اطلاعات و فایل‌های ضمیمه از نسخهٔ انتخاب‌شده بازیابی خواهند شد.".format(
                result.get("safety_backup", "")),
            parent=self.root,
        )
        try:
            self.root.destroy()
        except Exception:
            pass
        return result

    def _create_pre_restore_safety_backup(self):
        """Preserve the current live data before scheduling a destructive restore."""
        safety_directory = self.destination
        try:
            os.makedirs(safety_directory, exist_ok=True)
            check_writable_directory(safety_directory)
        except (OSError, BackupPreferencesError):
            safety_directory = os.path.join(self.data_directory, "recovery_before_restore")
            os.makedirs(safety_directory, exist_ok=True)
            check_writable_directory(safety_directory)
        return backup_core.create_backup(
            self.data_directory, safety_directory, app_version=__version__
        )

    def restore_from_file(self):
        if "backup.restore" not in self.permissions:
            messagebox.showwarning("دسترسی نداشتن", "مجوز بازیابی نسخهٔ پشتیبان برای حساب شما فعال نیست.", parent=self.root)
            return None
        path = filedialog.askopenfilename(
            parent=self.root, title="انتخاب فایل نسخهٔ پشتیبان",
            initialdir=self.destination if os.path.isdir(self.destination) else os.path.dirname(self.data_directory),
            filetypes=(("نسخه‌های پشتیبان رسم کاسبی", "*.zip *.rkbak"), ("همهٔ فایل‌ها", "*.*")),
        )
        if not path:
            return None
        verdict, legacy_access = self._verify_backup_path(path)
        if not verdict:
            return None
        if not verdict.get("ok"):
            messagebox.showerror("بررسی نسخهٔ پشتیبان", "این فایل سالم یا قابل بازیابی نیست.\n" +
                                 "\n".join(verdict.get("problems", ())), parent=self.root)
            return None
        details = "نسخه انتخاب‌شده سالم است.\nتعداد پایگاه‌ها: {}\nتعداد فایل‌های ضمیمه: {}\n\n".format(
            to_persian_digits(verdict.get("files", 0)),
            to_persian_digits(verdict.get("attachments", 0)),
        )
        if not ask_yes_no("تأیید بازیابی", details +
                "اطلاعات فعلی جایگزین می‌شود. پیش از آن نسخهٔ احتیاطی ساخته خواهد شد.\n\nادامه می‌دهید؟",
                parent=self.root):
            return None
        try:
            safety_path = self._create_pre_restore_safety_backup()
            result = self._prepare_restore(path, safety_path, legacy_access)
        except Exception as exc:
            record_ui_audit(self.root, "پشتیبان‌گیری", "آماده‌سازی بازیابی از فایل", "نسخهٔ پشتیبان",
                            os.path.basename(path), {"error_type": exc.__class__.__name__},
                            "ناموفق: " + exc.__class__.__name__)
            messagebox.showerror("آماده‌سازی بازیابی", str(exc), parent=self.root)
            return None
        record_ui_audit(self.root, "پشتیبان‌گیری", "آماده‌سازی بازیابی از فایل", "نسخهٔ پشتیبان",
                        os.path.basename(path), {"file_name": os.path.basename(path),
                                                  "safety_backup_created": True})
        messagebox.showinfo("بازیابی آماده شد",
            "نسخهٔ انتخاب‌شده برای بازیابی آماده شد. برنامه اکنون بسته می‌شود.\n\n"
            "نسخهٔ احتیاطی اطلاعات فعلی:\n{}\n\n"
            "برای اعمال بازیابی، برنامه را دوباره اجرا کنید.".format(safety_path), parent=self.root)
        try:
            self.root.destroy()
        except Exception:
            pass
        return result

    def verify_selected(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("انتخاب نسخه", "ابتدا یک نسخهٔ پشتیبان را از فهرست انتخاب کنید.", parent=self.root)
            return None
        item = self._items.get(selected[0])
        result, _legacy_access = self._verify_backup_path(item["path"])
        if not result:
            return None
        record_ui_audit(self.root, "پشتیبان‌گیری", "بررسی سلامت نسخهٔ پشتیبان", "نسخهٔ پشتیبان",
                        os.path.basename(item["path"]),
                        {"file_name": os.path.basename(item["path"]),
                         "database_count": result.get("files", 0),
                         "attachment_count": result.get("attachments", 0)},
                        "موفق" if result.get("ok") else "ناموفق: ناسازگاری در نسخهٔ پشتیبان")
        if result["ok"]:
            messagebox.showinfo("سلامت نسخهٔ پشتیبان",
                                to_persian_digits("نسخه سالم است. تعداد پایگاه‌های تأییدشده: {} | فایل‌های ضمیمه: {}".format(
                                    result["files"], result.get("attachments", 0))),
                                parent=self.root)
        else:
            messagebox.showerror("سلامت نسخهٔ پشتیبان", "\n".join(result["problems"]), parent=self.root)
        return result
