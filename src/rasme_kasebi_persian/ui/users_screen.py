"""کاربران و سطح دسترسی: مدیریت کاربران، نقش‌ها و سوابق امنیتی.

این صفحه فقط رابط کاربری است؛ همهٔ قوانین مجوز، ثبت سابقه و اعتبارسنجی رمز
در IdentityService اعمال می‌شود و این صفحه هیچ مجوزی را دور نمی‌زند.
"""
import tkinter as tk
from datetime import datetime
from tkinter import ttk, messagebox

from rasme_kasebi_persian.core.jalali import format_jalali, to_persian_digits
from rasme_kasebi_persian.ui.activity_feed import build_activity_feed
from rasme_kasebi_persian.ui.wait_dialog import run_background_task
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, build_kodkhoda_header, build_kodkhoda_section,
    build_rtl_field_caption, build_rtl_caption_button,
    configure_kodkhoda_treeview, configure_kodkhoda_tree_rows, insert_kodkhoda_row,
)
from rasme_shared_core.identity.permissions import PERMISSIONS

MODULE_TITLES = {
    "dashboard": "داشبورد", "users": "کاربران", "roles": "نقش‌ها",
    "business_profile": "اطلاعات کسب‌وکار", "parties": "اشخاص", "products": "کالاها",
    "warehouses": "انبارها", "consignments": "محموله‌های امانی", "inventory": "موجودی",
    "purchases": "خرید", "sales": "فروش", "cashbank": "صندوق و بانک",
    "accounting": "حسابداری", "vat": "مالیات بر ارزش افزوده", "reports": "گزارش‌ها",
    "settings": "تنظیمات", "backup": "پشتیبان‌گیری", "audit": "سوابق امنیتی",
}

# عملیات حساس با انتخاب «ویرایش و ثبت» به‌صورت خودکار واگذار نمی‌شوند.
# این دسترسی‌ها از نقش فعلی کاربر پیروی می‌کنند تا اختیارات مدیریتی ناخواسته منتقل نشود.
SENSITIVE_PERMISSION_CODES = {
    "users.disable", "users.assign_roles", "users.manage_permissions", "users.reset_password",
    "roles.create", "roles.edit", "roles.delete",
    "consignments.cancel", "consignments.contracts.manage",
    "sales.override_below_contract_price", "settings.manage", "backup.restore",
}

ACCESS_MODE_LABELS = {
    "inherit": "مطابق نقش کاربر",
    "none": "بدون دسترسی",
    "view": "فقط مشاهده",
    "edit": "مشاهده، ثبت و ویرایش",
    "custom": "ترکیب سفارشی فعلی – بدون تغییر",
}


def _permission_module_groups():
    groups = {}
    for code, (module, action, title) in PERMISSIONS.items():
        groups.setdefault(module, []).append((code, action, title))
    return groups


def _permission_effects_for_mode(entries, mode):
    """Expand a simple module access level into explicit RBAC overrides."""
    if mode == "inherit":
        return {code: None for code, _action, _title in entries}
    if mode == "none":
        return {code: "deny" for code, _action, _title in entries}
    if mode == "view":
        return {code: ("allow" if action == "view" else "deny")
                for code, action, _title in entries}
    if mode == "edit":
        return {
            code: ("allow" if action == "view" or code not in SENSITIVE_PERMISSION_CODES else None)
            for code, action, _title in entries
        }
    raise ValueError("سطح دسترسی انتخاب‌شده معتبر نیست.")


def _permission_mode_from_overrides(entries, overrides):
    """Recognize common presets; preserve any custom per-permission setup."""
    codes = {code for code, _action, _title in entries}
    current = {code: effect for code, effect in overrides.items() if code in codes and effect is not None}
    if not current:
        return "inherit"
    for mode in ("none", "view", "edit"):
        expected = {code: effect for code, effect in _permission_effects_for_mode(entries, mode).items()
                    if effect is not None}
        if current == expected:
            return mode
    return "custom"


def _rtl_checkbox(parent, text, variable, font_family, colors, command=None):
    """Use the shared Persian checkbox layout: indicator at the right, label to its left."""
    row, _check, _label = build_rtl_checkbox(
        parent, text, variable, font_family, bg=colors["surface"], fg=colors["text"],
        selectcolor=colors["surface"], command=command, font_size=9, padx=4,
    )
    return row

EVENT_TITLES = {
    "login_succeeded": "ورود موفق", "login_failed": "ورود ناموفق", "login_blocked": "ورود مسدود شد",
    "logout": "خروج از حساب", "password_changed": "تغییر رمز عبور",
    "password_admin_reset": "بازنشانی رمز توسط مدیر",
    "password_recovered_with_code": "بازیابی رمز با کد", "recovery_code_failed": "کد بازیابی نادرست",
    "recovery_codes_regenerated": "تولید دوبارهٔ کدهای بازیابی",
    "role_created": "ایجاد نقش", "role_deleted": "حذف نقش",
    "role_permissions_changed": "تغییر مجوزهای نقش",
    "security_settings_updated": "تغییر تنظیمات امنیتی",
    "session_expired_or_invalidated": "پایان نشست", "session_unlock_failed": "رمز قفل صفحه نادرست",
    "session_unlocked": "بازشدن قفل صفحه", "user_disabled": "غیرفعال‌سازی کاربر",
    "user_enabled": "فعال‌سازی کاربر",
    "user_permission_override_changed": "تغییر دسترسی اختصاصی کاربر",
    "initial_owner_created": "ایجاد مدیر اصلی", "user_profile_updated": "ویرایش مشخصات کاربر", "user_role_assigned": "تخصیص نقش",
    "user_role_removed": "حذف نقش از کاربر", "user_created": "ایجاد کاربر",
}


def _persian_datetime(value):
    text = str(value or "").strip()
    if not text:
        return "-"
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
        # Persisted audit timestamps are UTC/offset ISO values. Display them
        # in the computer's local timezone before deriving either date or time.
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone()
        return format_jalali(stamp.date()) + "  " + to_persian_digits(stamp.strftime("%H:%M"))
    except Exception:
        return to_persian_digits(text)


class _Dialog(object):
    """پنجرهٔ مودال راست‌چین با ظاهر هماهنگ با بقیهٔ برنامه."""

    def __init__(self, owner, title, font_family, theme_name, width=460):
        self.font_family = font_family
        self.colors = theme_colors(theme_name)
        self.window = tk.Toplevel(owner)
        self.window.title(title)
        self.window.configure(bg=self.colors["surface"])
        self.window.transient(owner.winfo_toplevel())
        self.window.resizable(False, False)
        self.body = tk.Frame(self.window, bg=self.colors["surface"])
        self.body.pack(fill="both", expand=True, padx=16, pady=(14, 6))
        self.width = width
        self.result = False

    def caption(self, text):
        build_rtl_field_caption(
            self.body, text, self.font_family, 9, self.colors["surface"], self.colors["text"], bold=True,
        ).pack(fill="x", anchor="e", pady=(8, 2))

    def entry(self, variable, show=None, ltr=False):
        widget = ttk.Entry(self.body, textvariable=variable, justify="left" if ltr else "right",
                           font=(self.font_family, 10), show=show or "")
        widget.pack(fill="x", ipady=3)
        return widget

    def buttons(self, confirm_text, command):
        row = tk.Frame(self.window, bg=self.colors["surface"])
        row.pack(fill="x", padx=16, pady=(6, 14))
        build_rtl_caption_button(row, confirm_text, command, self.font_family, 9,
                                 bg=self.colors["accent"]).pack(side="right")
        build_rtl_caption_button(row, "انصراف", self.close, self.font_family, 9,
                                 bg="#6B7280", hover_bg="#7B8492", active_bg="#4B5563").pack(side="right", padx=8)

    def show(self):
        self.window.update_idletasks()
        owner = self.window.master.winfo_toplevel()
        width = max(self.width, self.window.winfo_reqwidth())
        height = self.window.winfo_reqheight()
        x = owner.winfo_rootx() + max(0, (owner.winfo_width() - width) // 2)
        y = owner.winfo_rooty() + max(0, (owner.winfo_height() - height) // 3)
        self.window.geometry("{}x{}+{}+{}".format(width, height, x, y))
        self.window.grab_set()
        self.window.wait_window()
        return self.result

    def close(self):
        self.window.destroy()


class UsersManagementFrame(object):
    VIEWS = (("users", "کاربران"), ("roles", "نقش‌ها"), ("audit", "سوابق امنیتی"))

    def __init__(self, parent, identity_service, actor_user_id, permissions,
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی"):
        self.service = identity_service
        self.actor_user_id = str(actor_user_id or "")
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.root = parent.winfo_toplevel()
        self.users = []
        self.roles = []
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        build_kodkhoda_header(self.frame, "کاربران و سطح دسترسی", font_family, theme_name, height=72)

        switch = tk.Frame(self.frame, bg=self.colors["background"])
        switch.pack(fill="x", padx=8, pady=(4, 0))
        self.view_buttons = {}
        for key, title in self.VIEWS:
            if key == "audit" and "audit.view" not in self.permissions:
                continue
            if key == "roles" and "roles.view" not in self.permissions:
                continue
            button = build_rtl_caption_button(
                switch, title, lambda value=key: self.show_view(value), font_family, 9,
                bg=self.colors["accent"],
            )
            button.pack(side="right", padx=(0, 6))
            self.view_buttons[key] = button

        self.container = tk.Frame(self.frame, bg=self.colors["background"])
        self.container.pack(fill="both", expand=True)
        self.status_var = tk.StringVar(value="")
        tk.Label(self.frame, textvariable=self.status_var, font=(font_family, 8),
                 bg=self.colors["background"], fg=self.colors["muted"], anchor="e").pack(fill="x", padx=10, pady=2)
        self.panes = {}
        self.audit_offset = 0
        self.audit_page_size = 50
        self.audit_has_next = False
        self._audit_request_generation = 0
        self._audit_task_handle = None
        self._build_users_pane()
        self._build_roles_pane()
        self._build_audit_pane()
        self.current_view = None
        self.show_view("users" if "users.view" in self.permissions else next(iter(self.view_buttons), "users"))

    # ----- سازوکار مشترک -----
    def _can(self, code):
        return code in self.permissions

    def _table(self, parent, columns, prefix):
        style_name, _ = configure_kodkhoda_treeview(self.root, self.font_family, self.theme_name,
                                                    style_prefix=prefix)
        host = tk.Frame(parent, bg=self.colors["surface"])
        host.pack(fill="both", expand=True, padx=1, pady=1)
        keys = tuple(key for key, _title, _width in columns)
        tree = ttk.Treeview(host, columns=keys, displaycolumns=keys, show="headings",
                            style=style_name, height=12)
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        for key, title, width in columns:
            tree.heading(key, text=title, anchor="e")
            tree.column(key, width=width, minwidth=60, anchor="e", stretch=True)
        scrollbar = ttk.Scrollbar(host, orient="vertical", command=tree.yview)
        scrollbar.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        tree.configure(yscrollcommand=scrollbar.set)
        return tree

    def _toolbar(self, pane, actions):
        bar = tk.Frame(pane, bg=self.colors["background"])
        bar.pack(fill="x", padx=6, pady=(6, 2))
        created = {}
        for key, title, command, permission in actions:
            button = build_rtl_caption_button(bar, title, command, self.font_family, 9,
                                              bg=self.colors["accent"])
            button.pack(side="right", padx=(0, 6))
            if permission and not self._can(permission):
                self._disable_button(button)
            created[key] = button
        return created

    @staticmethod
    def _disable_button(button):
        try:
            button.configure(state="disabled")
        except tk.TclError:
            pass
        for child in button.winfo_children():
            try:
                child.configure(state="disabled")
            except tk.TclError:
                pass
        button.unbind("<Button-1>")
        for child in button.winfo_children():
            child.unbind("<Button-1>")

    def show_view(self, key):
        for pane in self.panes.values():
            pane.pack_forget()
        pane = self.panes.get(key)
        if pane is not None:
            pane.pack(fill="both", expand=True, padx=6, pady=2)
        self.current_view = key
        # Load only the selected pane. In particular, never build hundreds of
        # audit-feed widgets while the normal users list is being opened.
        self.reload()

    def _error(self, title, exc):
        messagebox.showerror(title, str(exc), parent=self.frame)

    def reload(self):
        """Refresh only the active view and its immediate dependencies."""
        view = getattr(self, "current_view", "users")
        if view == "audit":
            self.audit_offset = 0
            self._load_audit_async()
            return
        try:
            if view == "users" and self._can("users.view"):
                self.users = self.service.list_users(self.actor_user_id)
            if view == "users" and self._can("roles.view"):
                # Role titles are shown beside users, but the roles pane itself
                # is not rendered until the user opens that pane.
                self.roles = self.service.list_roles(self.actor_user_id)
            elif view == "roles" and self._can("roles.view"):
                self.roles = self.service.list_roles(self.actor_user_id)
        except Exception as exc:
            self._error("کاربران و سطح دسترسی", exc)
            return

        if view == "users":
            self._fill_users()
            if self._can("roles.view"):
                self._fill_roles()
        elif view == "roles":
            self._fill_roles()
        elif view == "audit":
            self.audit_offset = 0
            self._fill_audit()

    # ----- کاربران -----
    def _build_users_pane(self):
        pane = tk.Frame(self.container, bg=self.colors["background"])
        self.panes["users"] = pane
        actions = [
            ("new", "کاربر جدید", self.add_user, "users.create"),
            ("edit", "ویرایش مشخصات", self.edit_user, "users.edit"),
            ("roles", "تخصیص نقش", self.assign_roles, "users.assign_roles"),
            ("toggle", "فعال یا غیرفعال‌سازی", self.toggle_user, "users.disable"),
            ("reset", "بازنشانی رمز", self.reset_password, "users.reset_password"),
        ]
        if self._can("users.manage_permissions"):
            actions.insert(3, ("access", "سطح دسترسی", self.manage_user_permissions, "users.manage_permissions"))
        self.user_action_buttons = self._toolbar(pane, tuple(actions))
        section = build_kodkhoda_section(pane, "فهرست کاربران", self.font_family, self.theme_name, padx=1, pady=2)
        section.content.pack(fill="both", expand=True)
        self.users_tree = self._table(section.content, (
            ("last_login", "آخرین ورود", 150), ("roles", "نقش‌ها", 220), ("status", "وضعیت", 90),
            ("phone", "تلفن", 120), ("display", "نام نمایشی", 200), ("username", "نام کاربری", 140),
        ), "UsersList")

    def _role_title(self, code):
        for role in self.roles:
            if role["code"] == code:
                return role["name"]
        return code

    def _fill_users(self):
        self.users_tree.delete(*self.users_tree.get_children())
        for user in self.users:
            status = "فعال" if user["status"] == "active" else "غیرفعال"
            titles = "، ".join(self._role_title(code) for code in user["roles"]) or "-"
            if user.get("is_system_owner"):
                titles = "مدیر اصلی سیستم" + ("، " + titles if titles != "-" else "")
            insert_kodkhoda_row(self.users_tree, "", "end", iid=user["id"], values=(
                _persian_datetime(user.get("last_login_at")), titles, status,
                to_persian_digits(user.get("phone") or "-"), user["display_name"], user["username"],
            ))
        self.status_var.set("تعداد کاربران {}".format(to_persian_digits(str(len(self.users)))))

    def _selected_user(self):
        selection = self.users_tree.selection()
        if not selection:
            messagebox.showinfo("کاربران و سطح دسترسی", "ابتدا یک کاربر را انتخاب کنید.", parent=self.frame)
            return None
        for user in self.users:
            if user["id"] == selection[0]:
                return user
        return None

    def _user_form(self, title, user=None):
        dialog = _Dialog(self.frame, title, self.font_family, self.theme_name)
        username = tk.StringVar(value=user["username"] if user else "")
        display = tk.StringVar(value=user["display_name"] if user else "")
        email = tk.StringVar(value=(user or {}).get("email") or "")
        phone = tk.StringVar(value=(user or {}).get("phone") or "")
        password = tk.StringVar()
        dialog.caption("نام کاربری")
        user_entry = dialog.entry(username, ltr=True)
        if user:
            user_entry.configure(state="readonly")
        dialog.caption("نام نمایشی")
        dialog.entry(display)
        dialog.caption("ایمیل (اختیاری)")
        dialog.entry(email, ltr=True)
        dialog.caption("تلفن (اختیاری)")
        dialog.entry(phone, ltr=True)
        if not user:
            dialog.caption("رمز عبور موقت")
            dialog.entry(password, show="•", ltr=True)
            tk.Label(dialog.body, text="کاربر در اولین ورود باید رمز خود را تغییر دهد.",
                     bg=dialog.colors["surface"], fg=dialog.colors["muted"],
                     font=(self.font_family, 8), anchor="e").pack(fill="x", pady=(4, 0))

        def submit():
            try:
                if user:
                    self.service.update_user(self.actor_user_id, user["id"], display.get(),
                                             email=email.get(), phone=phone.get())
                else:
                    self.service.create_user(self.actor_user_id, username.get(), display.get(),
                                             password.get(), email=email.get(), phone=phone.get())
            except Exception as exc:
                self._error(title, exc)
                return
            dialog.result = True
            dialog.close()

        dialog.buttons("ذخیره", submit)
        return dialog.show()

    def add_user(self):
        if self._user_form("کاربر جدید"):
            self.reload()

    def edit_user(self):
        user = self._selected_user()
        if user and self._user_form("ویرایش مشخصات کاربر", user):
            self.reload()

    def assign_roles(self):
        user = self._selected_user()
        if not user:
            return
        if not self.roles:
            messagebox.showinfo("تخصیص نقش", "فهرست نقش‌ها در دسترس نیست.", parent=self.frame)
            return
        dialog = _Dialog(self.frame, "تخصیص نقش به کاربر", self.font_family, self.theme_name, width=420)
        dialog.caption("نقش‌های {}".format(user["display_name"]))
        variables = {}
        for role in self.roles:
            variable = tk.BooleanVar(value=role["code"] in user["roles"])
            variables[role["code"]] = variable
            _rtl_checkbox(dialog.body, role["name"], variable, self.font_family, dialog.colors).pack(
                fill="x", anchor="e", pady=1
            )

        def submit():
            try:
                for code, variable in variables.items():
                    if variable.get() and code not in user["roles"]:
                        self.service.assign_role(self.actor_user_id, user["id"], code)
                    elif not variable.get() and code in user["roles"]:
                        self.service.remove_role(self.actor_user_id, user["id"], code)
            except Exception as exc:
                self._error("تخصیص نقش", exc)
                self.reload()
                return
            dialog.result = True
            dialog.close()

        dialog.buttons("ذخیره", submit)
        if dialog.show():
            self.reload()

    def manage_user_permissions(self):
        user = self._selected_user()
        if not user:
            return
        if user.get("is_system_owner"):
            messagebox.showinfo(
                "سطح دسترسی", "دسترسی مدیر اصلی ثابت است و از این بخش قابل تغییر نیست.", parent=self.frame
            )
            return
        try:
            settings = self.service.get_user_permission_settings(self.actor_user_id, user["id"])
        except Exception as exc:
            self._error("سطح دسترسی", exc)
            return

        dialog = _Dialog(self.frame, "سطح دسترسی کاربر", self.font_family, self.theme_name, width=680)
        dialog.window.resizable(True, True)
        dialog.caption("تنظیم دسترسی‌های {}".format(user["display_name"]))
        note = (
            "برای هر بخش، سطح موردنظر را انتخاب کنید. در حالت فقط مشاهده، همهٔ عملیات ثبت و ویرایش همان بخش مسدود می‌شوند. "
            "عملیات حساس مانند مدیریت کاربران و نقش‌ها، تغییر تنظیمات حساس و بازیابی پشتیبان از نقش فعلی کاربر پیروی می‌کنند."
        )
        tk.Label(
            dialog.body, text=note, bg=dialog.colors["surface"], fg=dialog.colors["muted"],
            font=(self.font_family, 8), anchor="e", justify="right", wraplength=620,
        ).pack(fill="x", pady=(0, 8))

        holder = tk.Frame(
            dialog.body, bg=dialog.colors["surface"], highlightthickness=1,
            highlightbackground=dialog.colors["border"],
        )
        holder.pack(fill="both", expand=True)
        canvas = tk.Canvas(holder, height=390, bg=dialog.colors["surface"], highlightthickness=0)
        scrollbar = ttk.Scrollbar(holder, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=dialog.colors["surface"])
        # Anchor the content at the canvas origin and keep it within the visible width.
        window_id = canvas.create_window((0, 0), window=inner, anchor="nw")

        def refresh_access_scroll_region(_event=None):
            try:
                canvas.itemconfigure(window_id, width=max(1, canvas.winfo_width()))
                canvas.configure(scrollregion=(0, 0, max(1, canvas.winfo_width()),
                                               max(1, inner.winfo_reqheight())))
            except tk.TclError:
                pass

        inner.bind("<Configure>", refresh_access_scroll_region)
        canvas.bind("<Configure>", refresh_access_scroll_region)
        canvas.configure(yscrollcommand=scrollbar.set)

        def scroll_access_list(event):
            if getattr(event, "num", None) == 4:
                canvas.yview_scroll(-1, "units")
            elif getattr(event, "num", None) == 5:
                canvas.yview_scroll(1, "units")
            elif getattr(event, "delta", 0):
                direction = -1 if event.delta > 0 else 1
                canvas.yview_scroll(direction, "units")
            return "break"

        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            canvas.bind(sequence, scroll_access_list)
            inner.bind(sequence, scroll_access_list)
        # RTL scrollbar placement: scrollbar on the left, content aligned to the right.
        scrollbar.pack(side="left", fill="y")
        canvas.pack(side="right", fill="both", expand=True)

        module_groups = _permission_module_groups()
        original_overrides = dict(settings.get("overrides") or {})
        mode_vars = {}
        for module, entries in module_groups.items():
            if not entries:
                continue
            mode = _permission_mode_from_overrides(entries, original_overrides)
            options = [ACCESS_MODE_LABELS["inherit"]]
            has_view = any(action == "view" for _code, action, _title in entries)
            if has_view:
                options.append(ACCESS_MODE_LABELS["view"])
            has_regular_edit = any(
                action != "view" and code not in SENSITIVE_PERMISSION_CODES
                for code, action, _title in entries
            )
            if has_regular_edit:
                options.append(ACCESS_MODE_LABELS["edit"])
            options.append(ACCESS_MODE_LABELS["none"])
            if mode == "custom":
                options.append(ACCESS_MODE_LABELS["custom"])
            row = tk.Frame(
                inner, bg=dialog.colors["surface"], highlightthickness=1,
                highlightbackground=dialog.colors["border"],
            )
            row.pack(fill="x", padx=7, pady=3)
            title = tk.Label(
                row, text=MODULE_TITLES.get(module, module), bg=dialog.colors["surface"],
                fg=dialog.colors["text"], font=(self.font_family, 9, "bold"),
                anchor="e", justify="right", width=22,
            )
            title.pack(side="right", padx=(8, 4), pady=7)
            variable = tk.StringVar(value=ACCESS_MODE_LABELS[mode])
            selector = ttk.Combobox(
                row, textvariable=variable, values=options, state="readonly",
                justify="right", width=28, font=(self.font_family, 9),
            )
            selector.pack(side="left", padx=(4, 8), pady=5)
            for widget in (row, title, selector):
                for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                    widget.bind(sequence, scroll_access_list)
            mode_vars[module] = variable

        def submit():
            changes = {}
            for module, entries in module_groups.items():
                selected_label = mode_vars[module].get()
                selected_mode = next(
                    (key for key, label in ACCESS_MODE_LABELS.items() if label == selected_label), None
                )
                if selected_mode == "custom":
                    # Do not destroy granular overrides that were set by an earlier release.
                    continue
                if selected_mode is None:
                    self._error("سطح دسترسی", ValueError("برای همهٔ بخش‌ها سطح دسترسی معتبر انتخاب کنید."))
                    return
                changes.update(_permission_effects_for_mode(entries, selected_mode))
            try:
                self.service.set_user_permission_overrides(self.actor_user_id, user["id"], changes)
            except Exception as exc:
                self._error("ذخیرهٔ سطح دسترسی", exc)
                return
            dialog.result = True
            dialog.close()

        dialog.buttons("ذخیرهٔ دسترسی‌ها", submit)
        if dialog.show():
            self.reload()
            messagebox.showinfo(
                "سطح دسترسی", "دسترسی‌های اختصاصی ذخیره شد. پس از خروج و ورود مجدد کاربر، منوها و دکمه‌ها با سطح جدید هماهنگ می‌شوند.",
                parent=self.frame,
            )

    def toggle_user(self):
        user = self._selected_user()
        if not user:
            return
        disabling = user["status"] == "active"
        question = ("کاربر «{}» غیرفعال شود؟" if disabling else "کاربر «{}» دوباره فعال شود؟").format(user["display_name"])
        if not ask_yes_no("وضعیت کاربر", question, parent=self.frame):
            return
        try:
            if disabling:
                self.service.disable_user(self.actor_user_id, user["id"])
            else:
                self.service.enable_user(self.actor_user_id, user["id"])
        except Exception as exc:
            self._error("وضعیت کاربر", exc)
            return
        self.reload()

    def reset_password(self):
        user = self._selected_user()
        if not user:
            return
        dialog = _Dialog(self.frame, "بازنشانی رمز عبور", self.font_family, self.theme_name)
        password = tk.StringVar()
        dialog.caption("رمز عبور موقت جدید برای {}".format(user["display_name"]))
        dialog.entry(password, show="•", ltr=True)

        def submit():
            try:
                self.service.admin_reset_password(self.actor_user_id, user["id"], password.get())
            except Exception as exc:
                self._error("بازنشانی رمز عبور", exc)
                return
            dialog.result = True
            dialog.close()

        dialog.buttons("بازنشانی", submit)
        if dialog.show():
            messagebox.showinfo("بازنشانی رمز عبور",
                                "رمز موقت ثبت شد. کاربر در ورود بعدی باید آن را تغییر دهد.", parent=self.frame)
            self.reload()

    # ----- نقش‌ها -----
    def _build_roles_pane(self):
        pane = tk.Frame(self.container, bg=self.colors["background"])
        self.panes["roles"] = pane
        self._toolbar(pane, (
            ("new", "نقش جدید", self.add_role, "roles.create"),
            ("edit", "ویرایش مجوزها", self.edit_role, "roles.edit"),
            ("delete", "حذف نقش سفارشی", self.delete_role, "roles.delete"),
        ))
        section = build_kodkhoda_section(pane, "فهرست نقش‌ها", self.font_family, self.theme_name, padx=1, pady=2)
        section.content.pack(fill="both", expand=True)
        self.roles_tree = self._table(section.content, (
            ("count", "تعداد مجوز", 100), ("kind", "نوع", 100),
            ("description", "توضیح", 380), ("name", "عنوان نقش", 200),
        ), "RolesList")

    def _role_permission_codes(self, role_code):
        with self.service.database.read() as conn:
            rows = conn.execute(
                "SELECT rp.permission_code FROM role_permissions rp JOIN roles r ON r.id = rp.role_id "
                "WHERE r.code = ? AND rp.allowed = 1", (role_code,)).fetchall()
        return {row[0] for row in rows}

    def _fill_roles(self):
        self.roles_tree.delete(*self.roles_tree.get_children())
        # One aggregate query replaces a per-role query loop. This keeps the
        # roles pane responsive when an installation has many custom roles.
        try:
            with self.service.database.read() as conn:
                rows = conn.execute(
                    "SELECT r.code, COUNT(CASE WHEN rp.allowed=1 THEN rp.permission_code END) AS permission_count "
                    "FROM roles r LEFT JOIN role_permissions rp ON rp.role_id=r.id "
                    "GROUP BY r.id, r.code"
                ).fetchall()
            counts = {row["code"]: int(row["permission_count"] or 0) for row in rows}
        except Exception:
            counts = {}
        for role in self.roles:
            count = counts.get(role["code"], 0)
            insert_kodkhoda_row(self.roles_tree, "", "end", iid=role["code"], values=(
                to_persian_digits(str(count)), "پیش‌فرض" if role["is_builtin"] else "سفارشی",
                role.get("description") or "-", role["name"],
            ))

    def _selected_role(self):
        selection = self.roles_tree.selection()
        if not selection:
            messagebox.showinfo("نقش‌ها", "ابتدا یک نقش را انتخاب کنید.", parent=self.frame)
            return None
        for role in self.roles:
            if role["code"] == selection[0]:
                return role
        return None

    def _role_form(self, title, role=None):
        dialog = _Dialog(self.frame, title, self.font_family, self.theme_name, width=560)
        code = tk.StringVar(value=role["code"] if role else "")
        name = tk.StringVar(value=role["name"] if role else "")
        description = tk.StringVar(value=(role or {}).get("description") or "")
        if not role:
            dialog.caption("شناسهٔ داخلی نقش")
            dialog.entry(code, ltr=True)
            dialog.caption("عنوان نقش")
            dialog.entry(name)
            dialog.caption("توضیح (اختیاری)")
            dialog.entry(description)
        else:
            dialog.caption("عنوان نقش")
            title_entry = dialog.entry(name)
            title_entry.configure(state="readonly")
        dialog.caption("مجوزهای نقش")
        holder = tk.Frame(dialog.body, bg=dialog.colors["surface"], highlightthickness=1,
                          highlightbackground=dialog.colors["border"])
        holder.pack(fill="both", expand=True)
        canvas = tk.Canvas(holder, height=280, bg=dialog.colors["surface"], highlightthickness=0)
        scrollbar = ttk.Scrollbar(holder, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=dialog.colors["surface"])
        inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        # The previous "ne" anchor placed the frame's right edge at x=0,
        # pushing all permission widgets into negative canvas coordinates.
        # Anchor the content at the visible top-left and keep its width synced
        # to the viewport; the children themselves remain RTL/right-aligned.
        permission_window = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.bind(
            "<Configure>",
            lambda event: canvas.itemconfigure(permission_window, width=max(1, event.width)),
        )
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        current = self._role_permission_codes(role["code"]) if role else set()
        variables = {}
        last_module = None
        for permission_code, (module, _action, title_text) in PERMISSIONS.items():
            if module != last_module:
                tk.Label(inner, text=MODULE_TITLES.get(module, module), anchor="e", justify="right",
                         bg=dialog.colors["surface"], fg=dialog.colors["accent"],
                         font=(self.font_family, 9, "bold")).pack(fill="x", anchor="e", pady=(6, 0))
                last_module = module
            variable = tk.BooleanVar(value=permission_code in current)
            variables[permission_code] = variable
            _rtl_checkbox(inner, title_text, variable, self.font_family, dialog.colors).pack(
                fill="x", anchor="e", pady=1
            )

        def submit():
            chosen = [code_ for code_, variable in variables.items() if variable.get()]
            try:
                if role:
                    self.service.set_role_permissions(self.actor_user_id, role["code"], chosen)
                else:
                    self.service.create_role(self.actor_user_id, code.get(), name.get(),
                                             description.get(), chosen)
            except Exception as exc:
                self._error(title, exc)
                return
            dialog.result = True
            dialog.close()

        dialog.buttons("ذخیره", submit)
        return dialog.show()

    def add_role(self):
        if self._role_form("نقش جدید"):
            self.reload()

    def edit_role(self):
        role = self._selected_role()
        if role and self._role_form("ویرایش مجوزهای نقش", role):
            self.reload()

    def delete_role(self):
        role = self._selected_role()
        if not role:
            return
        if role["is_builtin"]:
            messagebox.showinfo("نقش‌ها", "نقش‌های پیش‌فرض قابل حذف نیستند.", parent=self.frame)
            return
        if not ask_yes_no("حذف نقش", "نقش «{}» حذف شود؟".format(role["name"]), parent=self.frame):
            return
        try:
            self.service.delete_role(self.actor_user_id, role["code"])
        except Exception as exc:
            self._error("حذف نقش", exc)
            return
        self.reload()

    # ----- سوابق امنیتی -----
    def _build_audit_pane(self):
        pane = tk.Frame(self.container, bg=self.colors["background"])
        self.panes["audit"] = pane
        self.audit_buttons = self._toolbar(pane, (
            ("refresh", "به‌روزرسانی", self.reload, None),
            ("next", "۵۰ رویداد قدیمی‌تر", self.load_older_audit, None),
            ("prev", "۵۰ رویداد جدیدتر", self.load_newer_audit, None),
        ))
        self.audit_buttons["prev"].set_enabled(False)
        self.audit_status_var = tk.StringVar(value="")
        tk.Label(pane, textvariable=self.audit_status_var, bg=self.colors["background"],
                 fg=self.colors["muted"], font=(self.font_family, 8), anchor="e", justify="right").pack(
                     fill="x", padx=10, pady=(0, 3))
        section = build_kodkhoda_section(pane, "رویدادهای امنیتی (نمایش ۵۰ مورد در هر صفحه)", self.font_family, self.theme_name,
                                         padx=1, pady=2)
        section.content.pack(fill="both", expand=True)
        self.audit_host = section.content
        self.audit_items = []

    def _user_label(self, user_id):
        if not user_id:
            return "-"
        for user in self.users:
            if user["id"] == user_id:
                return user["display_name"]
        return "نامشخص"

    DANGER_EVENTS = ("login_failed", "login_blocked", "recovery_code_failed", "session_unlock_failed")
    WARNING_EVENTS = ("user_disabled", "role_deleted", "password_admin_reset", "role_permissions_changed",
                      "user_permission_override_changed")
    SUCCESS_EVENTS = ("login_succeeded", "user_created", "user_enabled", "initial_owner_created", "role_created")

    def _event_tone(self, event_type):
        if event_type in self.DANGER_EVENTS:
            return "danger"
        if event_type in self.WARNING_EVENTS:
            return "warning"
        if event_type in self.SUCCESS_EVENTS:
            return "success"
        return "info"

    @staticmethod
    def _safe_audit_details(details):
        """Render useful event context while excluding credentials and device identifiers."""
        if not isinstance(details, dict):
            return ""
        blocked = ("password", "token", "secret", "recovery", "credential", "device_id", "hash", "code")
        parts = []
        for key, value in details.items():
            normalized_key = str(key or "").casefold()
            if any(part in normalized_key for part in blocked):
                continue
            if isinstance(value, (dict, list, tuple)):
                # Avoid expanding arbitrary nested audit payloads in the UI.
                rendered = "جزئیات ثبت شد" if value else ""
            elif value is None:
                rendered = ""
            elif isinstance(value, bool):
                rendered = "بله" if value else "خیر"
            else:
                rendered = str(value)
            if rendered:
                parts.append("{}: {}".format(str(key).replace("_", " "), to_persian_digits(rendered)))
        return "؛ ".join(parts)[:260]

    def _load_audit_async(self):
        """Load security history off the UI thread and always show a useful state."""
        previous_task = getattr(self, "_audit_task_handle", None)
        if previous_task is not None and not previous_task.done:
            previous_task.cancel()
        self._audit_request_generation += 1
        generation = self._audit_request_generation
        for child in self.audit_host.winfo_children():
            child.destroy()
        tk.Label(self.audit_host, text="در حال بارگذاری سوابق امنیتی…",
                 bg=self.colors["surface"], fg=self.colors["muted"],
                 font=(self.font_family, 9), anchor="e", justify="right").pack(
                     fill="x", padx=10, pady=12)
        self.audit_status_var.set("در حال دریافت رویدادهای امنیتی…")
        self.audit_buttons["prev"].set_enabled(self.audit_offset > 0)
        self.audit_buttons["next"].set_enabled(False)

        offset = int(self.audit_offset)

        def fetch_rows():
            if not self._can("audit.view"):
                raise PermissionError("حساب فعلی مجوز مشاهدهٔ سوابق امنیتی را ندارد.")
            rows = self.service.get_security_audit(
                self.actor_user_id, limit=self.audit_page_size, offset=offset
            )
            # Resolving human-readable names is helpful, but must never prevent
            # the audit events themselves from being displayed.
            users = None
            if self._can("users.view"):
                try:
                    users = self.service.list_users(self.actor_user_id)
                except Exception:
                    users = None
            return rows, users

        def render_result(result):
            if generation != self._audit_request_generation:
                return
            try:
                if not self.frame.winfo_exists():
                    return
            except tk.TclError:
                return
            rows, users = result
            if users is not None:
                self.users = users
            self._render_audit_rows(rows)

        def render_error(exc):
            if generation != self._audit_request_generation:
                return
            try:
                if not self.frame.winfo_exists():
                    return
            except tk.TclError:
                return
            for child in self.audit_host.winfo_children():
                child.destroy()
            tk.Label(
                self.audit_host,
                text="بارگذاری سوابق امنیتی انجام نشد. دسترسی و اتصال پایگاه داده را بررسی کنید.\n{}".format(str(exc)),
                bg=self.colors["surface"], fg=self.colors["danger"],
                font=(self.font_family, 9), anchor="e", justify="right", wraplength=900,
            ).pack(fill="x", padx=12, pady=12)
            self.audit_status_var.set("خطا در بارگذاری سوابق امنیتی")
            self.audit_buttons["prev"].set_enabled(self.audit_offset > 0)
            self.audit_buttons["next"].set_enabled(False)

        self._audit_task_handle = run_background_task(
            self.root, fetch_rows, render_result, render_error,
            title="سوابق امنیتی",
            message="در حال دریافت و آماده‌سازی سوابق امنیتی هستیم.",
            delay_ms=2000, modal=False,
        )

    def _render_audit_rows(self, rows):
        for child in self.audit_host.winfo_children():
            child.destroy()
        self.audit_items = []
        rows = list(rows or ())
        for row in rows:
            event_type = row.get("event_type") or ""
            fields = [
                ("کاربر مقصد", self._user_label(row.get("subject_user_id")), "normal"),
                ("انجام‌دهنده", self._user_label(row.get("actor_user_id")), "normal"),
            ]
            details_text = self._safe_audit_details(row.get("details"))
            if details_text:
                fields.append(("جزئیات", details_text, "normal"))
            self.audit_items.append({
                "title": EVENT_TITLES.get(event_type, "رویداد امنیتی"),
                "time": _persian_datetime(row.get("occurred_at")),
                "tone": self._event_tone(event_type),
                "fields": fields,
            })
        empty = "هیچ رویداد امنیتی ثبت نشده است. پس از ورود یا انجام عملیات امنیتی، سوابق در این بخش نمایش داده می‌شوند."
        feed = build_activity_feed(self.audit_host, self.audit_items, self.font_family, self.theme_name,
                                   empty_text=empty, max_rows=self.audit_page_size)
        feed.pack(fill="both", expand=True)
        self.audit_has_next = len(rows) == self.audit_page_size
        self.audit_buttons["prev"].set_enabled(self.audit_offset > 0)
        self.audit_buttons["next"].set_enabled(self.audit_has_next)
        self.audit_status_var.set(
            "تعداد رویدادهای این صفحه: {}".format(to_persian_digits(len(rows))) if rows
            else "سوابق امنیتی بارگذاری شد؛ رویدادی برای نمایش پیدا نشد."
        )

    def load_older_audit(self):
        if self.audit_has_next:
            self.audit_offset += self.audit_page_size
            self._load_audit_async()

    def load_newer_audit(self):
        if self.audit_offset > 0:
            self.audit_offset = max(0, self.audit_offset - self.audit_page_size)
            self._load_audit_async()

    def dispose(self):
        """Invalidate late audit-load callbacks after this view is replaced."""
        self._audit_request_generation += 1
        task = getattr(self, "_audit_task_handle", None)
        if task is not None and not task.done:
            task.cancel()

