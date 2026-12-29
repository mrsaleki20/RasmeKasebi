# -*- coding: utf-8 -*-
"""ماژول مستقل ربات بله برای ارتباط با مشتریان؛ تنظیمات جدا از ربات داخلی اپراتورها."""
import base64
import json
import os
import re
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_header, build_kodkhoda_section, theme_colors,
)
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_shared_core.messaging import default_bale_sender

CONFIG_FILE = "customer_bale_bot.json"


def _dpapi_transform(data, protect=True):
    """Use the application's shared Windows DPAPI binding for the bot token."""
    if os.name != "nt":
        return None
    try:
        from rasme_shared_core.windows_dpapi import protect_data, unprotect_data
        if protect:
            return protect_data(data, "RasmeKasebi customer Bale bot token")
        return unprotect_data(data)
    except Exception as exc:
        raise OSError("Windows could not protect/unprotect the bot token (DPAPI): {}".format(exc))


class CustomerBaleBotConfigStore(object):
    """Per-installation configuration; token is DPAPI-protected on Windows."""
    def __init__(self, data_directory):
        self.data_directory = os.path.abspath(str(data_directory or "")) if data_directory else ""
        self.path = os.path.join(self.data_directory, CONFIG_FILE) if self.data_directory else ""

    def load(self):
        if not self.path or not os.path.isfile(self.path):
            return {"enabled": False, "bot_token": "", "bot_username": "", "bot_name": "", "bot_id": ""}
        with open(self.path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        token = ""
        encoded = str(data.get("bot_token_protected") or "")
        if encoded:
            encrypted = base64.b64decode(encoded.encode("ascii"))
            clear = _dpapi_transform(encrypted, protect=False)
            if clear is not None:
                token = clear.decode("utf-8")
        # Plain token is accepted only for non-Windows development/test runs.
        elif os.name != "nt":
            token = str(data.get("bot_token_dev_only") or "")
        return {"enabled": bool(data.get("enabled", False)), "bot_token": token,
                "bot_username": str(data.get("bot_username") or ""),
                "bot_name": str(data.get("bot_name") or ""),
                "bot_id": str(data.get("bot_id") or "")}

    def save(self, settings):
        if not self.path:
            raise ValueError("مسیر داده‌های نرم‌افزار مشخص نیست؛ تنظیمات ربات ذخیره نشد.")
        if not os.path.isdir(self.data_directory):
            os.makedirs(self.data_directory)
        token = str(settings.get("bot_token") or "").strip()
        payload = {"schema_version": 1, "enabled": bool(settings.get("enabled")),
                   "bot_username": str(settings.get("bot_username") or ""),
                   "bot_name": str(settings.get("bot_name") or ""),
                   "bot_id": str(settings.get("bot_id") or "")}
        if token:
            protected = _dpapi_transform(token.encode("utf-8"), protect=True)
            if protected is not None:
                payload["bot_token_protected"] = base64.b64encode(protected).decode("ascii")
            elif os.name != "nt":
                # Non-Windows is used for development checks only, not production.
                payload["bot_token_dev_only"] = token
            else:
                raise OSError("رمز ربات به‌صورت امن ذخیره نشد؛ عملیات لغو شد.")
        temporary = self.path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        try:
            os.replace(temporary, self.path)
        except AttributeError:  # Python 3.5 compatibility
            if os.path.exists(self.path):
                os.remove(self.path)
            os.rename(temporary, self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass


def normalize_bale_bot_token(value):
    """Normalize common clipboard artifacts without exposing the secret."""
    token = str(value or "").replace("\ufeff", "").replace("\u200b", "").replace("\u200c", "").replace("\u200d", "")
    token = token.strip().strip("\"'`“”‘’")
    # Some users copy the token together with the Bot API URL. Accept that
    # exact form, but never forward a pasted URL or arbitrary text to the API.
    match = re.match(r"(?i)^https://tapi\.bale\.ai/bot([^/?#\s]+)(?:/[^?#]*)?(?:[?#].*)?$", token)
    if match:
        token = match.group(1)
    # Tokens are opaque ASCII strings; whitespace may only be clipboard wrapping.
    token = re.sub(r"\s+", "", token)
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise ValueError(
            "متن واردشده قالب توکن ربات بله را ندارد. فقط خود توکن دریافتی از سازندهٔ ربات را کپی کنید؛ نه نام ربات و نه متن توضیحی را."
        )
    return token


def get_bale_bot_info(token, timeout=12):
    """Validate token through the shared, TLS-aware Bale API transport."""
    token = normalize_bale_bot_token(token)
    try:
        # Use the same HTTPS/certificate fallback and secret-safe error handling
        # as the rest of Rasme Kasebi's Bale integration.
        result = default_bale_sender(token, "getMe", {})
    except Exception as exc:
        # Shared transport scrubs tokens from errors. Do not echo URLs here.
        message = str(exc).strip()
        if ("گواهی امنیتی اتصال به بله" in message or "گواهی HTTPS اتصال به بله" in message) and ("تأیید" in message or "تایید" in message):
            detail_match = re.search(r"(?:^|\n)جزئیات تشخیص:\s*(.+)", message)
            technical_detail = detail_match.group(1).strip() if detail_match else ""
            message = ("گواهی HTTPS بله با گواهی‌های ویندوز، گواهی همراه برنامه و در صورت نصب certifi تأیید نشد؛ "
                       "این خطا به‌تنهایی به معنی اشتباه‌بودن توکن نیست. ساعت و تاریخ ویندوز را بررسی کنید و یک بار با اینترنت دیگری آزمایش کنید. "
                       "اگر مشکل باقی ماند، احتمال دارد آنتی‌ویروس، فیلترشکن یا پروکسی گواهی HTTPS را تغییر دهد. "
                       "برای امنیت، اعتبارسنجی HTTPS را خاموش نکنید.")
            if technical_detail:
                message += "\nجزئیات تشخیص: {}".format(technical_detail)
        elif not message or token in message:
            message = "ارتباط امن با بله برقرار نشد. اینترنت و گواهی‌های امنیتی را بررسی کنید؛ توکن در گزارش خطا نمایش داده نمی‌شود."
        raise ValueError(message)
    if not isinstance(result, dict) or not result.get("id"):
        raise ValueError("پاسخ بله معتبر نبود؛ توکن ذخیره نشد. توکن ربات را بررسی کنید.")
    return {"id": str(result.get("id") or ""), "username": str(result.get("username") or ""),
            "first_name": str(result.get("first_name") or ""), "is_bot": bool(result.get("is_bot", True))}


class CustomerBaleModuleFrame(tk.Frame):
    """Standalone customer-facing bot setup, separate from internal Bale messaging."""
    def __init__(self, parent, data_directory, font_family="Vazirmatn", theme_name="ذغالی و طلایی", on_back=None, runtime=None):
        self.colors = theme_colors(theme_name)
        self.on_back = on_back
        self.runtime = runtime
        super().__init__(parent, bg=self.colors.get("bg", "#f4f6f9"))
        # This frame is instantiated directly by the main-window router.
        # Pack the outer frame so its already-packed form sections are visible.
        self.pack(fill="both", expand=True)
        self.font_family = font_family
        self.theme_name = theme_name
        self.store = CustomerBaleBotConfigStore(data_directory)
        try:
            settings = self.store.load()
        except Exception as exc:
            settings = {"enabled": False, "bot_token": "", "bot_username": "", "bot_name": "", "bot_id": ""}
            self._load_error = str(exc)
        else:
            self._load_error = ""
        self.enabled_var = tk.BooleanVar(value=settings["enabled"])
        # Never populate an input widget with a previously saved secret. After
        # saving, the editor is hidden completely; only an explicit replace
        # action opens an empty field for a new token.
        self._has_saved_token = bool(settings.get("bot_token"))
        self._token_editing = not self._has_saved_token
        self.token_var = tk.StringVar(value="")
        self.bot_label_var = tk.StringVar(value=self._bot_display(settings))
        if self._load_error:
            initial_status = "خطا در خواندن تنظیمات"
        elif self._has_saved_token:
            initial_status = "توکن ذخیره شده است؛ برای حفظ امنیت، مقدار آن نمایش داده نمی‌شود."
        else:
            initial_status = "آمادهٔ تنظیم ربات"
        self.status_var = tk.StringVar(value=initial_status)
        self._build()
        if self._load_error:
            self.after(150, lambda: messagebox.showwarning("تنظیمات ربات مشتریان", self._load_error, parent=self))

    def _refresh_runtime(self):
        runtime = getattr(self, "runtime", None)
        refresh = getattr(runtime, "refresh_config", None) if runtime is not None else None
        if callable(refresh):
            try:
                refresh()
            except Exception as exc:
                # Local UI settings may still be saved; the runtime remains fail-closed.
                self.status_var.set("تنظیمات ذخیره شد، اما ربات باشگاه فعلاً فعال نشد: {}".format(str(exc)[:160]))
                return False
        return True

    @staticmethod
    def _bot_display(settings):
        username = str(settings.get("bot_username") or "").strip()
        name = str(settings.get("bot_name") or "").strip()
        if username:
            return "{} (@{})".format(name or "ربات متصل", username.lstrip("@"))
        return name or "هنوز رباتی متصل نشده است"

    def _build(self):
        # Keep the club return action pinned at the bottom, outside the scrollable
        # content, so it remains available even on short displays.
        self.back_footer = tk.Frame(self, bg=self.colors.get("bg", "#f4f6f9"))
        self.back_footer.pack(side="bottom", fill="x", padx=12, pady=(3, 7))
        if callable(self.on_back):
            build_kodkhoda_button(
                self.back_footer, "بازگشت به باشگاه مشتریان", self.on_back,
                self.font_family, self.theme_name, width=28,
            ).pack(side="right", padx=4, pady=2)

        # Put the complete page inside one scrollable canvas. Previously the
        # status section was packed last directly into this frame, so it could
        # be below the visible window with no way to reach it on short screens.
        self.scroll_canvas = tk.Canvas(
            self, bg=self.colors.get("bg", "#f4f6f9"),
            highlightthickness=0, borderwidth=0,
        )
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.scroll_canvas.yview)
        self.scroll_canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side="right", fill="y")
        self.scroll_canvas.pack(side="left", fill="both", expand=True)
        self.scroll_content = tk.Frame(self.scroll_canvas, bg=self.colors.get("bg", "#f4f6f9"))
        self._scroll_window_id = self.scroll_canvas.create_window(
            (0, 0), window=self.scroll_content, anchor="nw"
        )
        self.scroll_content.bind("<Configure>", self._update_scroll_region, add="+")
        self.scroll_canvas.bind("<Configure>", self._resize_scroll_content, add="+")
        self.scroll_canvas.bind("<MouseWheel>", self._on_mousewheel, add="+")
        self.scroll_canvas.bind("<Button-4>", self._on_mousewheel_linux, add="+")
        self.scroll_canvas.bind("<Button-5>", self._on_mousewheel_linux, add="+")

        build_kodkhoda_header(self.scroll_content, "ربات اختصاصی مشتریان در بله", self.font_family, self.theme_name)
        intro = build_kodkhoda_section(self.scroll_content, "اتصال ربات متعلق به همین کسب‌وکار", self.font_family, self.theme_name, padx=8, pady=5)
        self.intro_label = tk.Label(
            intro.content,
            text="ربات را در بله با BotFather بسازید و توکن همان ربات را در این بخش وارد کنید. این تنظیمات از ربات داخلی کارکنان و صف پیام‌های فعلی جداست.",
            font=(self.font_family, 10), anchor="e", justify="right", wraplength=950,
            bg=self.colors.get("card", "#ffffff"), fg=self.colors.get("text", "#222222"),
        )
        self.intro_label.pack(fill="x", padx=12, pady=10)
        intro.content.bind("<Configure>", self._resize_intro_wrap, add="+")
        form = build_kodkhoda_section(self.scroll_content, "تنظیمات اتصال", self.font_family, self.theme_name, padx=8, pady=5)
        body = tk.Frame(form.content, bg=self.colors.get("card", "#ffffff"))
        body.pack(fill="x", padx=12, pady=8)
        self.token_area = tk.Frame(body, bg=self.colors.get("card", "#ffffff"))
        self.token_area.pack(fill="x", pady=(0, 4))
        self.token_entry_frame = tk.Frame(self.token_area, bg=self.colors.get("card", "#ffffff"))
        tk.Label(self.token_entry_frame, text="توکن ربات بله", anchor="e",
                 font=(self.font_family, 10, "bold"), bg=self.colors.get("card", "#ffffff"),
                 fg=self.colors.get("text", "#222222")).pack(fill="x")
        self.token_entry = ttk.Entry(
            self.token_entry_frame, textvariable=self.token_var, justify="right", show="•", takefocus=True,
        )
        self.token_entry.pack(fill="x", pady=(4, 8))
        # Provide an explicit paste menu as well as native keyboard shortcuts.
        # The token is always masked while editing and is never revealable from the UI.
        self.token_context_menu = tk.Menu(self.token_entry, tearoff=False)
        self.token_context_menu.add_command(label="چسباندن از حافظه", command=self._paste_token)
        self.token_context_menu.add_command(label="انتخاب همه", command=self._select_all_token)
        self.token_context_menu.add_command(label="پاک‌کردن کادر", command=self._clear_token)
        self.token_entry.bind("<Button-3>", self._show_token_context_menu, add="+")
        self.token_entry.bind("<Control-v>", self._paste_token_event, add="+")
        self.token_entry.bind("<Control-V>", self._paste_token_event, add="+")
        self.token_entry.bind("<Shift-Insert>", self._paste_token_event, add="+")
        self.token_editor_actions = tk.Frame(self.token_entry_frame, bg=self.colors.get("card", "#ffffff"))
        self.token_cancel_button = tk.Button(
            self.token_editor_actions, text="انصراف از تعویض توکن", command=self._cancel_token_edit,
            font=(self.font_family, 9), relief="flat", padx=8, pady=3,
        )
        # The cancel button is shown only when replacing an already saved token.
        self.saved_token_frame = tk.Frame(
            self.token_area, bg=self.colors.get("card", "#ffffff"),
            highlightbackground=self.colors.get("border", "#cbd5e1"), highlightthickness=1,
        )
        tk.Label(
            self.saved_token_frame,
            text="توکن ذخیره شده است و برای امنیت، مقدار آن نمایش داده نمی‌شود.",
            anchor="e", justify="right", wraplength=950, font=(self.font_family, 10, "bold"),
            bg=self.colors.get("card", "#ffffff"), fg=self.colors.get("text", "#222222"),
        ).pack(fill="x", padx=10, pady=(8, 4))
        tk.Button(
            self.saved_token_frame, text="جایگزینی توکن", command=self._show_token_editor,
            font=(self.font_family, 9, "bold"), relief="flat", padx=10, pady=5,
        ).pack(side="right", padx=8, pady=(0, 7))
        self._sync_token_editor()
        bot_identity = tk.Frame(
            body, bg=self.colors.get("card", "#ffffff"),
            highlightbackground=self.colors.get("border", "#cbd5e1"), highlightthickness=1,
        )
        bot_identity.pack(fill="x", pady=(8, 5), ipady=2)
        tk.Label(bot_identity, text="نام ربات متصل", anchor="e", justify="right",
                 font=(self.font_family, 9, "bold"), bg=self.colors.get("card", "#ffffff"),
                 fg=self.colors.get("text", "#222222")).pack(fill="x", padx=10, pady=(5, 1))
        self.bot_identity_value = tk.Label(
            bot_identity, textvariable=self.bot_label_var, anchor="e", justify="right",
            font=(self.font_family, 10, "bold"), wraplength=950, height=2,
            bg=self.colors.get("card", "#ffffff"), fg=self.colors.get("text", "#222222"),
        )
        self.bot_identity_value.pack(fill="x", padx=10, pady=(1, 5))
        bot_identity.bind("<Configure>", self._resize_bot_identity_wrap, add="+")
        self.enabled_row, self.enabled_check, self.enabled_label = build_rtl_checkbox(
            body, "فعال‌بودن ماژول ربات مشتریان", self.enabled_var, self.font_family,
            bg=self.colors.get("card", "#ffffff"), fg=self.colors.get("text", "#222222"),
            selectcolor=self.colors.get("background", "#ffffff"), font_size=10,
            bold=True, padx=6, pady=4,
        )
        self.enabled_row.pack(fill="x", anchor="e", pady=(4, 6))
        actions = tk.Frame(form.content, bg=self.colors.get("card", "#ffffff"))
        actions.pack(fill="x", padx=12, pady=(0, 10))
        tk.Button(actions, text="بررسی اتصال و مشخصات ربات", command=self.test_connection,
                  font=(self.font_family, 9, "bold"), relief="flat", padx=10, pady=6).pack(side="right", padx=3)
        tk.Button(actions, text="ذخیره تنظیمات", command=self.save_settings,
                  font=(self.font_family, 9, "bold"), relief="flat", padx=10, pady=6).pack(side="right", padx=3)
        status = build_kodkhoda_section(self.scroll_content, "وضعیت ماژول", self.font_family, self.theme_name, padx=8, pady=8)
        status.configure(height=132)
        status.pack_propagate(False)
        self.status_label = tk.Label(
            status.content, textvariable=self.status_var, anchor="e", justify="right",
            wraplength=950, height=3, font=(self.font_family, 11, "bold"),
            relief="solid", bd=1, padx=12, pady=10,
            bg=self.colors.get("card", "#ffffff"), fg=self.colors.get("text", "#222222"),
        )
        self.status_label.pack(fill="both", expand=True, padx=12, pady=10)
        status.content.bind("<Configure>", self._resize_status_wrap, add="+")
        note = ("این ربات، مستقل از ربات اطلاع‌رسانی کسب‌وکار است. پس از فعال‌سازی مجوز باشگاه مشتریان و ذخیرهٔ تنظیمات، "
                "مشتری از پروندهٔ خودش دعوت‌نامهٔ جدا دریافت می‌کند؛ کد این ربات فقط در همین ربات پذیرفته می‌شود. "
                "توکن در ویندوز با سازوکار DPAPI محافظت می‌شود و در پایگاه دادهٔ ارتباطات ذخیرهٔ آشکار نمی‌شود.")
        self.note_label = tk.Label(
            self.scroll_content, text=note, anchor="e", justify="right", wraplength=950,
            font=(self.font_family, 9), bg=self.colors.get("bg", "#f4f6f9"),
            fg=self.colors.get("muted", "#536c7f"),
        )
        self.note_label.pack(fill="x", padx=14, pady=8)
        self.scroll_content.bind("<Configure>", self._resize_page_text_wraps, add="+")
        # Attach wheel handling to descendants too, so scrolling works while
        # the pointer is over labels, checkboxes, buttons, and the token field.
        self._bind_scroll_events(self.scroll_content)

    def _resize_scroll_content(self, event=None):
        try:
            width = max(1, int(getattr(event, "width", 0) or self.scroll_canvas.winfo_width()))
            self.scroll_canvas.itemconfigure(self._scroll_window_id, width=width)
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    def _update_scroll_region(self, event=None):
        try:
            bounds = self.scroll_canvas.bbox("all")
            if bounds:
                self.scroll_canvas.configure(scrollregion=bounds)
        except (tk.TclError, AttributeError):
            pass

    def _on_mousewheel(self, event=None):
        try:
            delta = int(getattr(event, "delta", 0) or 0)
            if not delta:
                return "break"
            units = int(-delta / 120)
            if units == 0:
                units = -1 if delta > 0 else 1
            self.scroll_canvas.yview_scroll(units, "units")
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass
        return "break"

    def _on_mousewheel_linux(self, event=None):
        try:
            number = int(getattr(event, "num", 0) or 0)
            if number == 4:
                self.scroll_canvas.yview_scroll(-1, "units")
            elif number == 5:
                self.scroll_canvas.yview_scroll(1, "units")
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass
        return "break"

    def _bind_scroll_events(self, widget):
        try:
            widget.bind("<MouseWheel>", self._on_mousewheel, add="+")
            widget.bind("<Button-4>", self._on_mousewheel_linux, add="+")
            widget.bind("<Button-5>", self._on_mousewheel_linux, add="+")
            children = widget.winfo_children()
        except (tk.TclError, AttributeError):
            return
        for child in children:
            self._bind_scroll_events(child)

    def _resize_page_text_wraps(self, event=None):
        # The event belongs to the whole scroll-content frame, not the intro
        # section. Resolve each label against its own parent to avoid a resize
        # feedback loop where wraplength repeatedly triggers Configure events.
        self._resize_intro_wrap()
        self._resize_note_wrap(event)

    @staticmethod
    def _set_wraplength_if_changed(label, target):
        try:
            current = int(label.cget("wraplength") or 0)
            if current != int(target):
                label.configure(wraplength=int(target))
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    def _resize_intro_wrap(self, event=None):
        try:
            parent = self.intro_label.master
            width = (int(event.width) if event is not None and getattr(event, "widget", None) is parent
                     else int(parent.winfo_width()))
            if width > 1:
                self._set_wraplength_if_changed(self.intro_label, max(180, width - 44))
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    def _resize_note_wrap(self, event=None):
        try:
            parent = self.note_label.master
            width = (int(event.width) if event is not None and getattr(event, "widget", None) is parent
                     else int(parent.winfo_width()))
            if width > 1:
                self._set_wraplength_if_changed(self.note_label, max(180, width - 36))
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    def _resize_status_wrap(self, event=None):
        try:
            parent = self.status_label.master
            width = (int(event.width) if event is not None and getattr(event, "widget", None) is parent
                     else int(parent.winfo_width()))
            if width > 1:
                self._set_wraplength_if_changed(self.status_label, max(160, width - 44))
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    def _resize_bot_identity_wrap(self, event=None):
        try:
            parent = self.bot_identity_value.master
            width = (int(event.width) if event is not None and getattr(event, "widget", None) is parent
                     else int(parent.winfo_width()))
            if width > 1:
                self._set_wraplength_if_changed(self.bot_identity_value, max(160, width - 36))
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    def _sync_token_editor(self):
        """Hide the complete token entry once a secret has been persisted."""
        if self._has_saved_token and not self._token_editing:
            self.token_entry_frame.pack_forget()
            self.saved_token_frame.pack(fill="x", pady=(4, 6))
        else:
            self.saved_token_frame.pack_forget()
            self.token_entry_frame.pack(fill="x")
            if self._has_saved_token:
                self.token_editor_actions.pack(fill="x", pady=(0, 3))
                self.token_cancel_button.pack(side="right")
            else:
                self.token_editor_actions.pack_forget()
                self.token_cancel_button.pack_forget()

    def _show_token_editor(self):
        """Open an empty, masked editor for replacing a saved token."""
        self._token_editing = True
        self.token_var.set("")
        self._sync_token_editor()
        try:
            self.token_entry.focus_set()
        except tk.TclError:
            pass

    def _cancel_token_edit(self):
        self.token_var.set("")
        if self._has_saved_token:
            self._token_editing = False
            self._sync_token_editor()
        else:
            self._token_editing = True
            self._sync_token_editor()

    def _hide_token_after_save(self, has_saved_token=True):
        self._has_saved_token = bool(has_saved_token)
        self._token_editing = not self._has_saved_token
        self.token_var.set("")
        self._sync_token_editor()

    def _show_token_context_menu(self, event):
        try:
            self.token_entry.focus_set()
            if not self.token_entry.selection_present():
                self.token_entry.icursor(self.token_entry.index("@{}".format(event.x)))
            self.token_context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            try:
                self.token_context_menu.grab_release()
            except tk.TclError:
                pass
        return "break"

    def _paste_token(self):
        """Paste the user's clipboard contents into the secret token field."""
        before = self.token_var.get()
        try:
            self.token_entry.focus_set()
            self.token_entry.event_generate("<<Paste>>")
            self.update_idletasks()
        except tk.TclError:
            pass
        # Some Windows/Tk combinations do not deliver the virtual paste event
        # from a context-menu callback. Fall back to the clipboard API only if
        # the entry did not change; the token itself is never logged or echoed.
        if self.token_var.get() == before:
            try:
                value = self.clipboard_get()
            except tk.TclError:
                return "break"
            try:
                if self.token_entry.selection_present():
                    self.token_entry.delete("sel.first", "sel.last")
                self.token_entry.insert(tk.INSERT, value)
            except tk.TclError:
                pass
        return "break"

    def _paste_token_event(self, _event=None):
        self._paste_token()
        return "break"

    def _select_all_token(self):
        try:
            self.token_entry.focus_set()
            self.token_entry.selection_range(0, tk.END)
            self.token_entry.icursor(tk.END)
        except tk.TclError:
            pass
        return "break"

    def _clear_token(self):
        try:
            self.token_var.set("")
            self.token_entry.focus_set()
        except tk.TclError:
            pass
        return "break"

    def save_settings(self):
        raw_token = str(self.token_var.get() or "").strip()
        new_token = ""
        if raw_token:
            try:
                new_token = normalize_bale_bot_token(raw_token)
            except ValueError as exc:
                self.status_var.set("توکن قابل ذخیره نیست؛ قالب آن را بررسی کنید.")
                messagebox.showwarning("تنظیمات ربات مشتریان", str(exc), parent=self)
                return
        try:
            current = self.store.load()
            # Empty input means "keep the token already saved", not "erase it".
            token_to_save = new_token or str(current.get("bot_token") or "")
            if self.enabled_var.get() and not token_to_save:
                messagebox.showwarning("تنظیمات ربات مشتریان", "برای فعال‌کردن ماژول، ابتدا توکن ربات را وارد کنید.", parent=self)
                return
            token_changed = bool(new_token and new_token != str(current.get("bot_token") or ""))
            if token_changed:
                # A replacement token is not trusted until getMe validates its bot identity.
                # Keep the user's requested checkbox state in the UI, but disable the saved
                # runtime and clear the old identity so the new token cannot inherit it.
                saved_settings = {"enabled": False, "bot_token": token_to_save,
                                  "bot_username": "", "bot_name": "", "bot_id": ""}
            else:
                saved_settings = {"enabled": self.enabled_var.get(), "bot_token": token_to_save,
                                  "bot_username": current.get("bot_username", ""),
                                  "bot_name": current.get("bot_name", ""),
                                  "bot_id": current.get("bot_id", "")}
            self.store.save(saved_settings)
            saved = self.store.load()
            if token_to_save and saved.get("bot_token") != token_to_save:
                raise OSError("توکن ذخیره شد اما دوباره خوانده نشد؛ تنظیمات ویندوز را بررسی کنید.")
            self._refresh_runtime()
            self._hide_token_after_save(bool(token_to_save))
            if token_changed:
                self.status_var.set("توکن جدید ذخیره شد اما تا بررسی موفق اتصال غیرفعال می‌ماند.")
                messagebox.showinfo(
                    "توکن ذخیره شد",
                    "توکن جدید به‌صورت محافظت‌شده ذخیره شد. برای جلوگیری از اتصال به ربات اشتباه، تا زدن «بررسی اتصال» و تأیید هویت ربات، ربات باشگاه غیرفعال می‌ماند.",
                    parent=self,
                )
            else:
                self.status_var.set("تنظیمات ذخیره شد؛ توکن برای امنیت پنهان شد.")
                messagebox.showinfo("تنظیمات ربات مشتریان", "تنظیمات ربات ذخیره شد. توکن ذخیره‌شده دیگر در صفحه نمایش داده نمی‌شود.", parent=self)
        except Exception as exc:
            self.status_var.set("ذخیره تنظیمات ناموفق بود.")
            messagebox.showerror("تنظیمات ربات مشتریان", str(exc), parent=self)

    def test_connection(self):
        raw_token = str(self.token_var.get() or "").strip()
        try:
            if raw_token:
                token = normalize_bale_bot_token(raw_token)
            else:
                token = str(self.store.load().get("bot_token") or "")
                if not token:
                    messagebox.showwarning("بررسی اتصال", "ابتدا توکن ربات را وارد کنید.", parent=self)
                    return
        except ValueError as exc:
            self.status_var.set("توکن قابل بررسی نیست؛ قالب آن را بررسی کنید.")
            messagebox.showwarning("بررسی اتصال", str(exc), parent=self)
            return
        try:
            saved = self.store.load()
            if saved.get("bot_token") != token:
                self.bot_label_var.set("توکن جدید هنوز تأیید نشده است")
        except Exception:
            pass
        self.status_var.set("در حال بررسی اتصال امن به بله؛ لطفاً کمی صبر کنید…")
        def worker():
            try:
                info = get_bale_bot_info(token)
                result = (True, info)
            except Exception as exc:
                result = (False, str(exc))
            try:
                self.after(0, lambda: self._finish_test(token, result))
            except tk.TclError:
                pass
        threading.Thread(target=worker, name="customer-bale-test", daemon=True).start()

    def _finish_test(self, tested_token, result):
        if not self.winfo_exists():
            return
        if not result[0]:
            error_text = str(result[1] or "خطای نامشخص")
            self.status_var.set("اتصال ناموفق بود: {}".format(error_text))
            messagebox.showerror("بررسی اتصال ربات", error_text, parent=self)
            return
        info = result[1]
        if not info.get("is_bot"):
            self.status_var.set("پاسخ دریافت شد اما حساب به‌عنوان ربات تأیید نشد.")
            return
        username = info.get("username", "")
        name = info.get("first_name", "")
        self.bot_label_var.set(self._bot_display({"bot_username": username, "bot_name": name}))
        try:
            self.store.save({"enabled": self.enabled_var.get(), "bot_token": tested_token,
                             "bot_username": username, "bot_name": name,
                             "bot_id": str(info.get("id") or "")})
            self._refresh_runtime()
            self._hide_token_after_save(True)
            self.status_var.set("اتصال موفق است؛ مشخصات ربات ذخیره و کادر توکن برای امنیت پنهان شد.")
            messagebox.showinfo("بررسی اتصال ربات", "اتصال موفق بود.\nنام: {}\nشناسهٔ کاربری: @{}".format(name or "—", username or "—"), parent=self)
        except Exception as exc:
            self.status_var.set("اتصال موفق بود، اما ذخیره تنظیمات ناموفق ماند.")
            messagebox.showwarning("بررسی اتصال ربات", "اتصال موفق بود اما تنظیمات ذخیره نشد:\n{}".format(exc), parent=self)
