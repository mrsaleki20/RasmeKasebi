"""Provider-neutral inquiry UI with RTL fields, Persian digits and a Jalali date picker."""
import json
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from rasme_shared_core.zohal_inquiries import (
    ZohalInquiryService, ZohalInquiryError, load_local_token, save_local_token,
)
from rasme_shared_core.persian_text import rtl_text_run, to_persian_digits, to_standard_digits
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_header, build_kodkhoda_section,
    theme_colors, bind_mousewheel_scrolling,
)
from rasme_kasebi_persian.ui.date_field import build_jalali_date_input
from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.ui_standard import apply_ui_standard_tree
from rasme_kasebi_persian.feature_flags import (
    INQUIRY_OPERATIONS_ENABLED, INQUIRY_CREDENTIALS_CONFIG_ENABLED,
)
from rasme_kasebi_persian.build_policy import DEVELOPMENT_UI_PREVIEW_ALL_MODULES


class ChequeInquiryFrame(object):
    def __init__(self, parent, data_directory, font_family="Vazirmatn", theme_name="ذغالی و طلایی"):
        self.parent = parent
        self.root = parent.winfo_toplevel()
        self.data_directory = data_directory
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._busy = False
        self.preview_only = not INQUIRY_OPERATIONS_ENABLED
        self.credentials_edit_enabled = bool(
            INQUIRY_CREDENTIALS_CONFIG_ENABLED and self.data_directory
        )
        self._pending_token = ""
        self._digit_trace_guards = set()
        self._build()

    def _build(self):
        # The complete page (not only the result box) lives inside one vertical
        # canvas so lower sections remain reachable on short Windows displays.
        self.canvas = tk.Canvas(
            self.frame, bg=self.colors["background"], highlightthickness=0,
            borderwidth=0,
        )
        self.page_scrollbar = ttk.Scrollbar(self.frame, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.page_scrollbar.set)
        self.page_scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.page_content = tk.Frame(self.canvas, bg=self.colors["background"])
        self._page_window = self.canvas.create_window((0, 0), window=self.page_content, anchor="nw")
        self.page_content.bind("<Configure>", self._sync_page_scrollregion, add="+")
        self.canvas.bind("<Configure>", self._resize_page_content, add="+")
        self.canvas.bind("<MouseWheel>", self._on_page_mousewheel, add="+")
        self.page_content.bind("<MouseWheel>", self._on_page_mousewheel, add="+")
        self.canvas.bind("<Button-4>", lambda _event: self._scroll_page_units(-3), add="+")
        self.canvas.bind("<Button-5>", lambda _event: self._scroll_page_units(3), add="+")
        bind_mousewheel_scrolling(self.canvas, self.frame, axis="y")

        build_kodkhoda_header(
            self.page_content, "استعلامات آنلاین", self.font_family, self.theme_name,
            height=UI_METRICS["form_header_height"],
        )
        self._build_connection_section()
        self._build_inquiry_fields()
        self._build_query_groups()
        self._build_result_section()
        apply_ui_standard_tree(self.page_content, self.font_family, self.theme_name)
        self.page_content.update_idletasks()
        self._sync_page_scrollregion()

    def _sync_page_scrollregion(self, _event=None):
        try:
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        except tk.TclError:
            pass

    def _resize_page_content(self, event):
        try:
            self.canvas.itemconfigure(self._page_window, width=max(1, event.width))
            self._sync_page_scrollregion()
        except tk.TclError:
            pass

    def _on_page_mousewheel(self, event):
        delta = int(getattr(event, "delta", 0) or 0)
        if delta:
            units = -1 if delta > 0 else 1
            self._scroll_page_units(units * max(1, abs(delta) // 120))
            return "break"
        return None

    def _scroll_page_units(self, units):
        try:
            self.canvas.yview_scroll(int(units), "units")
        except tk.TclError:
            pass

    def _build_connection_section(self):
        section = build_kodkhoda_section(
            self.page_content, "اتصال به سامانهٔ استعلام", self.font_family,
            self.theme_name, padx=6, pady=3,
        )
        host = section.content
        try:
            configured = bool(load_local_token(self.data_directory)) if (
                self.credentials_edit_enabled
            ) else False
        except Exception:
            configured = False

        self.api_token = tk.StringVar(value="")
        # All captions and status messages are right-aligned. The credential row
        # is deliberately composed from the right edge for predictable RTL flow.
        tk.Label(
            host, text=rtl_text_run("کلید دسترسی سامانه"),
            font=(self.font_family, 9, "bold"), bg=self.colors["surface"],
            fg=self.colors["text"], anchor="e", justify="right",
        ).pack(fill="x", padx=10, pady=(7, 3), anchor="e")

        token_row = tk.Frame(host, bg=self.colors["surface"])
        token_row.pack(fill="x", padx=8, pady=2, anchor="e")
        self.token_entry = tk.Entry(
            token_row, textvariable=self.api_token, show="*", font=(self.font_family, 10),
            justify="right", width=48, exportselection=False,
        )
        # In RTL order, the credential field sits at the right edge and the
        # paste action sits immediately to its left.
        self.token_entry.pack(side="right", fill="x", expand=True, ipady=4)
        self.paste_token_button = build_kodkhoda_button(
            token_row, "چسباندن کلید", self._capture_token_from_clipboard,
            self.font_family, self.theme_name,
        )
        self.paste_token_button.pack(side="right", padx=(6, 0))
        self._bind_token_security_controls()
        self.api_token.trace_add("write", self._on_token_text_changed)

        self.save_token_button = build_kodkhoda_button(
            host, "ذخیرهٔ امن کلید دسترسی", self.save_token,
            self.font_family, self.theme_name, primary=True,
        )
        self.save_token_button.pack(side="right", padx=8, pady=(5, 4), anchor="e")

        if not self.credentials_edit_enabled:
            status = "ذخیرهٔ کلید دسترسی در این ساخت غیرفعال است."
        elif configured:
            status = (
                "وضعیت کلید: قبلاً ذخیره شده است. کادر بالا برای ورود کلید جدید خالی است؛ "
                "برای حفظ کلید فعلی نیازی به انجام کاری نیست."
            )
        else:
            status = "وضعیت کلید: هنوز کلیدی ذخیره نشده است؛ برای ورود، از چسباندن یا تایپ استفاده کنید."
        self.token_status_label = tk.Label(
            host, text=rtl_text_run(status), font=(self.font_family, 8),
            bg=self.colors["surface"], fg=self.colors["muted"],
            anchor="e", justify="right", wraplength=950,
        )
        self.token_status_label.pack(fill="x", padx=10, pady=3, anchor="e")

        detail_text = (
            "در نسخهٔ توسعه می‌توانید کلید را برای آماده‌سازی اتصال به‌صورت امن ذخیره کنید؛ "
            "هیچ درخواست واقعی یا هزینه‌داری ارسال نمی‌شود."
            if self.preview_only and self.credentials_edit_enabled else
            ("ذخیرهٔ کلید در این ساخت فعال نیست." if not self.credentials_edit_enabled else
             "کلید دسترسی را از مسیر رسمی دریافت کنید. پس از چسباندن، متن کلید در صفحه نمایش داده نمی‌شود؛ "
             "برای ذخیره از دکمهٔ مربوط استفاده کنید. کلید در پایگاه‌دادهٔ عملیاتی و گزارش خطا ذخیره نمی‌شود. "
             "درخواست‌های هزینه‌دار نیز خودکار دوباره ارسال نمی‌شوند.")
        )
        tk.Label(
            host, text=rtl_text_run(detail_text), font=(self.font_family, 8),
            bg=self.colors["surface"], fg=self.colors["muted"],
            anchor="e", justify="right", wraplength=950,
        ).pack(fill="x", padx=10, pady=(2, 8), anchor="e")

        if not self.credentials_edit_enabled:
            self.token_entry.configure(state="disabled")
            self.paste_token_button.configure(state="disabled")
            self.save_token_button.configure(state="disabled")

    def _bind_token_security_controls(self):
        """Install the same safe right-click editing affordances as Bale tokens.

        The field remains masked while editing. Paste is routed through our own
        handler so the OS clipboard is cleared immediately afterwards; copy and
        cut remain blocked to avoid exporting the secret from this screen.
        """
        self.token_context_menu = tk.Menu(self.token_entry, tearoff=False)
        self.token_context_menu.add_command(
            label="چسباندن از حافظه", command=self._capture_token_from_clipboard,
        )
        self.token_context_menu.add_command(
            label="انتخاب همه", command=self._select_all_api_token,
        )
        self.token_context_menu.add_separator()
        self.token_context_menu.add_command(
            label="پاک‌کردن کادر", command=self._clear_api_token_entry,
        )

        self.token_entry.bind("<Button-3>", self._show_token_context_menu, add="+")
        self.token_entry.bind("<<Paste>>", self._capture_token_from_clipboard, add="+")
        for sequence in (
            "<Control-v>", "<Control-V>", "<Shift-Insert>",
        ):
            self.token_entry.bind(sequence, self._capture_token_from_clipboard, add="+")
        for sequence in (
            "<<Copy>>", "<<Cut>>", "<Control-c>", "<Control-C>",
            "<Control-x>", "<Control-X>", "<Control-Insert>", "<Shift-Delete>",
        ):
            self.token_entry.bind(sequence, self._block_token_copy, add="+")
        for sequence in ("<Control-a>", "<Control-A>"):
            self.token_entry.bind(sequence, self._select_all_api_token, add="+")

    def _token_entry_editable(self):
        if not bool(getattr(self, "credentials_edit_enabled", False)):
            return False
        entry = getattr(self, "token_entry", None)
        if entry is None:
            # Lightweight test adapters may exercise the clipboard handler
            # without constructing the Tk widget tree; production always has it.
            return True
        try:
            return str(entry.cget("state")) not in ("disabled", "readonly")
        except (AttributeError, tk.TclError):
            return False

    def _show_token_context_menu(self, event):
        if not self._token_entry_editable():
            return "break"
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

    @staticmethod
    def _block_token_copy(_event=None):
        return "break"

    def _on_token_text_changed(self, *_args):
        # Manual typing replaces any previous value; never reflect the secret
        # itself in status text, logs, dialogs or the visible screen.
        try:
            current = str(self.api_token.get() or "")
            if current:
                self._pending_token = ""
                message = "کلید جدید وارد شده و به‌صورت پوشیده نمایش داده می‌شود؛ برای ذخیره اقدام کنید."
            else:
                message = "کادر کلید خالی است؛ مقدار ذخیره‌شده قبلی با این وضعیت تغییر نمی‌کند."
            if hasattr(self, "token_status_label"):
                self.token_status_label.configure(text=rtl_text_run(message))
        except (tk.TclError, AttributeError):
            pass

    def _capture_token_from_clipboard(self, _event=None):
        """Stage the credential in memory only, then clear the OS clipboard."""
        if not self._token_entry_editable():
            return "break"
        try:
            token = str(self.root.clipboard_get() or "").strip()
        except (tk.TclError, TypeError):
            token = ""
        finally:
            try:
                self.root.clipboard_clear()
            except (tk.TclError, AttributeError):
                pass
        if not token:
            if hasattr(self, "token_status_label"):
                self.token_status_label.configure(
                    text=rtl_text_run("متنی در کلیپ‌بورد پیدا نشد؛ ابتدا کلید دسترسی را کپی کنید."),
                )
            return "break"
        if "\r" in token or "\n" in token:
            self._pending_token = ""
            self.api_token.set("")
            self.token_status_label.configure(
                text=rtl_text_run("کلید باید در یک خط وارد شود؛ متن کپی‌شده را بررسی کنید."),
            )
            return "break"
        # Never put the secret into the Tk Entry/StringVar. The field stays empty;
        # status communicates that a credential is staged without disclosing it.
        self._pending_token = token
        self.api_token.set("")
        try:
            self.token_entry.selection_clear()
            self.token_entry.icursor(0)
        except (tk.TclError, AttributeError):
            pass
        self.token_status_label.configure(
            text=rtl_text_run("کلید دریافت شد و به‌صورت پوشیده در حافظهٔ موقت آمادهٔ ذخیره است."),
        )
        return "break"

    def _select_all_api_token(self, _event=None):
        if not self._token_entry_editable():
            return "break"
        try:
            self.token_entry.focus_set()
            self.token_entry.selection_range(0, tk.END)
            self.token_entry.icursor(tk.END)
        except tk.TclError:
            pass
        return "break"

    def _clear_api_token_entry(self, _event=None):
        if not self._token_entry_editable():
            return "break"
        self._pending_token = ""
        try:
            self.api_token.set("")
            self.token_entry.focus_set()
            self.token_entry.icursor(0)
        except tk.TclError:
            pass
        if hasattr(self, "token_status_label"):
            self.token_status_label.configure(
                text=rtl_text_run("ورود کلید جدید پاک شد؛ مقدار ذخیره‌شده قبلی حفظ می‌شود."),
            )
        return "break"

    def _bind_persian_digits(self, variable, entry):
        key = str(id(variable))

        def normalize_digits(*_args):
            if key in self._digit_trace_guards:
                return
            try:
                current = variable.get()
                localized = to_persian_digits(current)
                if localized == current:
                    return
                try:
                    cursor = entry.index("insert")
                except (tk.TclError, AttributeError):
                    cursor = len(current)
                self._digit_trace_guards.add(key)
                variable.set(localized)
                try:
                    entry.icursor(min(int(cursor), len(localized)))
                except (tk.TclError, AttributeError, TypeError, ValueError):
                    pass
            finally:
                self._digit_trace_guards.discard(key)

        variable.trace_add("write", normalize_digits)
        entry.bind("<FocusOut>", normalize_digits, add="+")
        normalize_digits()

    def _build_inquiry_fields(self):
        inputs = build_kodkhoda_section(
            self.page_content, "اطلاعات استعلام", self.font_family,
            self.theme_name, padx=6, pady=3,
        )
        form = inputs.content
        # One shared input column gives all fields equal width and a tidy vertical
        # rhythm. Captions stay on the physical right, immediately beside fields.
        form.grid_columnconfigure(0, weight=1)
        form.grid_columnconfigure(1, weight=0)
        self.sayad_id = tk.StringVar()
        self.person_id = tk.StringVar()
        self.mobile = tk.StringVar()
        self.birth_date = tk.StringVar()
        self.card_number = tk.StringVar()
        self.input_entries = {}
        input_specs = (
            ("شناسهٔ ۱۶ رقمی صیاد", self.sayad_id, "sayad_id"),
            ("کد ملی ۱۰ رقمی", self.person_id, "national_code"),
            ("شماره موبایل ۱۱ رقمی", self.mobile, "mobile"),
            ("تاریخ تولد شمسی", self.birth_date, "birth_date"),
            ("شماره کارت بانکی ۱۶ رقمی", self.card_number, "card_number"),
        )
        for row, (caption, variable, key) in enumerate(input_specs):
            tk.Label(
                form, text=rtl_text_run(caption), font=(self.font_family, 9, "bold"),
                bg=self.colors["surface"], fg=self.colors["text"], anchor="e", justify="right",
            ).grid(row=row, column=1, sticky="e", padx=(8, 10), pady=6)
            if key == "birth_date":
                holder = build_jalali_date_input(
                    form, variable, self.font_family, self.theme_name,
                    width=42, bg=self.colors["surface"],
                )
                # Match the exact vertical padding of all other inquiry entries.
                holder.entry.pack_configure(ipady=3)
                holder.grid(row=row, column=0, sticky="e", padx=8, pady=5)
                entry = holder.entry
            else:
                # Use the same ttk.Entry class and character width as the date
                # control. A blank calendar-button spacer keeps every row's input
                # right edge aligned without stretching the actual entry.
                holder = tk.Frame(form, bg=self.colors["surface"])
                holder.grid(row=row, column=0, sticky="e", padx=8, pady=5)
                entry = ttk.Entry(
                    holder, textvariable=variable, font=(self.font_family, 10),
                    justify="right", width=42,
                )
                entry.pack(side="right", ipady=3)
                spacer = tk.Frame(holder, bg=self.colors["surface"], width=54, height=31)
                spacer.pack(side="right")
                spacer.pack_propagate(False)
            self.input_entries[key] = entry
            self._bind_persian_digits(variable, entry)

    def _build_query_groups(self):
        self.query_buttons = []
        self.pending_api_operations = {
            "sayad_serial", "back_cheques", "transfer_chain", "cheque_status", "credit_scoring"
        }
        self.pending_buttons = []
        grouped_operations = (
            ("احراز هویت و تطبیق اطلاعات", (
                ("تطبیق کد ملی و شماره موبایل", "shahkar"),
                ("تطبیق مالکیت کارت بانکی با کد ملی", "card_match"),
                ("دریافت اطلاعات هویتی ثبت‌شده", "national_identity"),
            )),
            ("استعلامات چک", (
                ("استعلام چک صیادی", "sayad_serial"),
                ("استعلام چک برگشتی", "back_cheques"),
                ("زنجیره انتقال چک صیادی", "transfer_chain"),
                ("وضعیت ثبت چک صیادی", "cheque_status"),
            )),
            ("استعلامات بانکی و اعتبارسنجی", (("اعتبارسنجی بانکی", "credit_scoring"),)),
        )
        self.credit_button = None
        for group_title, operations in grouped_operations:
            section = build_kodkhoda_section(
                self.page_content, group_title, self.font_family,
                self.theme_name, padx=6, pady=3,
            )
            buttons_host = section.content
            for column in range(3):
                buttons_host.grid_columnconfigure(column, weight=1, uniform="inquiry_button_columns")
            for index, (title, operation) in enumerate(operations):
                column = 2 - (index % 3)
                row = index // 3
                button = build_kodkhoda_button(
                    buttons_host, title, lambda op=operation: self.run_inquiry(op),
                    self.font_family, self.theme_name,
                )
                button.grid(row=row, column=column, sticky="ew", padx=4, pady=4, ipady=2)
                self.query_buttons.append(button)
                if ((self.preview_only and not DEVELOPMENT_UI_PREVIEW_ALL_MODULES)
                        or operation in self.pending_api_operations):
                    button.configure(state="disabled")
                    self.pending_buttons.append(button)
                if operation == "credit_scoring":
                    self.credit_button = button

        inquiry_note = (
            "حالت توسعه فعال است: فرم‌ها و کنترل‌ها برای آزمایش قابل استفاده‌اند؛ درخواست واقعی شبکه تا تکمیل اتصال مرکزی ارسال نمی‌شود."
            if self.preview_only else
            "استعلامات چک و اعتبارسنجی بانکی تا تأیید مسیر، روش و فیلدهای رسمی API غیرفعال می‌مانند؛ هیچ مسیر حدسی فراخوانی نمی‌شود."
        )
        tk.Label(
            self.page_content, text=rtl_text_run(inquiry_note), font=(self.font_family, 8),
            bg=self.colors["background"], fg=self.colors["muted"], anchor="e", justify="right",
            wraplength=950,
        ).pack(fill="x", padx=12, pady=5)

    def _build_result_section(self):
        result_section = build_kodkhoda_section(
            self.page_content, "نتیجهٔ استعلام", self.font_family,
            self.theme_name, padx=6, pady=3,
        )
        result_host = result_section.content
        self.result_text = tk.Text(
            result_host, height=12, wrap="word", font=(self.font_family, 9),
            bg=self.colors["surface"], fg=self.colors["text"], relief="flat",
            padx=8, pady=8,
        )
        result_scroll = ttk.Scrollbar(result_host, orient="vertical", command=self.result_text.yview)
        self.result_text.configure(yscrollcommand=result_scroll.set, state="disabled")
        result_scroll.pack(side="right", fill="y")
        self.result_text.pack(side="left", fill="both", expand=True)

    def save_token(self):
        if not self.credentials_edit_enabled:
            messagebox.showinfo(
                "اتصال سامانهٔ استعلام",
                "ذخیرهٔ کلید دسترسی در این ساخت فعال نیست؛ هیچ تغییری انجام نشد.",
                parent=self.root,
            )
            return False
        if not self.data_directory:
            messagebox.showerror(
                "اتصال سامانهٔ استعلام", "مسیر پوشهٔ داده‌های برنامه مشخص نیست.", parent=self.root,
            )
            return False
        token = str(self._pending_token or self.api_token.get() or "").strip()
        if not token:
            messagebox.showinfo(
                "اتصال سامانهٔ استعلام", "کلید جدیدی وارد نشده است؛ کلید ذخیره‌شده تغییر نکرد.",
                parent=self.root,
            )
            return True
        try:
            save_local_token(self.data_directory, token)
        except Exception:
            # Never render an exception that could contain credential material.
            messagebox.showerror(
                "ذخیره امن کلید", "ذخیرهٔ کلید انجام نشد؛ مسیر داده و دسترسی حساب ویندوز را بررسی کنید.",
                parent=self.root,
            )
            return False
        self._pending_token = ""
        self.api_token.set("")
        try:
            self.root.clipboard_clear()
        except tk.TclError:
            pass
        self.token_status_label.configure(
            text=rtl_text_run("کلید دسترسی با محافظت حساب ویندوز ذخیره شد؛ متن کلید در صفحه نمایش داده نمی‌شود."),
        )
        messagebox.showinfo(
            "اتصال سامانهٔ استعلام", "کلید دسترسی با محافظت حساب ویندوز ذخیره شد.", parent=self.root,
        )
        return True

    def run_inquiry(self, operation):
        if not INQUIRY_OPERATIONS_ENABLED:
            messagebox.showinfo(
                "پیش‌نمایش توسعه",
                "استعلام‌ها فعلاً متوقف‌اند؛ هیچ درخواست API ارسال نشد.",
                parent=self.root,
            )
            return
        if operation in getattr(self, "pending_api_operations", {
            "sayad_serial", "back_cheques", "transfer_chain", "cheque_status", "credit_scoring"
        }):
            titles = {
                "sayad_serial": "استعلام چک صیادی",
                "back_cheques": "استعلام چک برگشتی",
                "transfer_chain": "زنجیره انتقال چک صیادی",
                "cheque_status": "وضعیت ثبت چک صیادی",
                "credit_scoring": "اعتبارسنجی بانکی",
            }
            messagebox.showwarning(
                "استعلام آنلاین",
                "مسیر و فیلدهای رسمی API برای «{}» هنوز بررسی نشده‌اند؛ هیچ درخواستی ارسال نشد. "
                "لطفاً تصویر/متن مستندات همین سرویس را ارسال کنید.".format(titles.get(operation, operation)),
                parent=self.root,
            )
            return
        if self._busy:
            return
        sayad = to_standard_digits(self.sayad_id.get()).strip()
        person = to_standard_digits(self.person_id.get()).strip()
        mobile = to_standard_digits(self.mobile.get()).strip()
        birth = to_standard_digits(self.birth_date.get()).strip()
        card = to_standard_digits(self.card_number.get()).strip()
        self._busy = True
        for button in self.query_buttons:
            if str(button.cget("state")) != "disabled" and getattr(self, "credit_button", None) is not button:
                button.configure(state="disabled")
        self._set_result("در حال اتصال امن به سامانهٔ استعلام…")

        def worker():
            try:
                service = ZohalInquiryService(load_local_token(self.data_directory))
                if operation == "shahkar":
                    result = service.shahkar(person, mobile)
                elif operation == "card_match":
                    result = service.check_card_with_national_code(person, birth, card)
                elif operation == "national_identity":
                    result = service.national_identity(person, birth, gender=False)
                elif operation == "sayad_serial":
                    result = service.sayad_cheque(sayad)
                elif operation == "back_cheques":
                    result = service.bounced_cheques(person)
                elif operation == "transfer_chain":
                    result = service.sayad_chain(sayad)
                elif operation == "cheque_status":
                    result = service.cheque_submitted(sayad)
                else:
                    raise ZohalInquiryError("نوع استعلام ناشناخته است.")
                text = json.dumps(result, ensure_ascii=False, indent=2)
                success = True
            except Exception as exc:
                text = str(exc) if isinstance(exc, ZohalInquiryError) else "اجرای استعلام ناموفق بود ({}).".format(exc.__class__.__name__)
                success = False
            try:
                self.root.after(0, lambda: self._finish_query(text, success))
            except tk.TclError:
                pass
        threading.Thread(target=worker, name="inquiry-service", daemon=True).start()

    def _set_result(self, value):
        self.result_text.configure(state="normal")
        self.result_text.delete("1.0", "end")
        self.result_text.insert("1.0", value)
        self.result_text.configure(state="disabled")

    def _finish_query(self, text, success):
        self._busy = False
        for button in self.query_buttons:
            if button not in getattr(self, "pending_buttons", []):
                button.configure(state="normal")
        self._set_result(text)
        if not success:
            messagebox.showerror("استعلام آنلاین", text, parent=self.root)
