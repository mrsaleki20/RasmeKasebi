# -*- coding: utf-8 -*-
"""Manager-facing, license-gated reports for the configured business Bale bot."""
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from rasme_kasebi_persian.application.bale_management_reports import (
    PERIOD_CHOICES, _period_for_choice, _jalali_datetime_label,
)
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_header, build_rtl_caption_button, build_rtl_field_caption,
    configure_kodkhoda_treeview, theme_colors,
)
from rasme_kasebi_persian.ui.ui_standard import apply_ui_standard_tree
from rasme_kasebi_persian.ui.rtl_text_runs import (
    create_directional_text_block, render_directional_text_block,
)
from rasme_shared_core.persian_text import normalize_persian_display, to_persian_digits


FREQUENCY_LABELS = {
    "روزانه": "daily",
    "هفتگی (شنبه)": "weekly",
    "ماهانه (ماه شمسی)": "monthly",
}
FREQUENCY_TITLES = {value: key for key, value in FREQUENCY_LABELS.items()}


class BaleManagementReportsFrame(object):
    """Role-filtered report preview, manual delivery and schedule controls."""

    def __init__(self, parent, service, permissions, font_family, theme_name,
                 actor_name="مدیر", actor_user_id=""):
        self.parent = parent
        self.service = service
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.theme_name = theme_name
        self.actor_name = str(actor_name or "مدیر")
        self.actor_user_id = str(actor_user_id or "")
        self.colors = theme_colors(theme_name)
        self._busy = False
        self._worker_lock = threading.Lock()
        self._last_report = None
        self._recipient_rows = {}
        self._disposed = False
        self._preview_layout_job = None
        self._build()
        self._load_settings_and_recipients()
        apply_ui_standard_tree(self.frame, self.font_family, self.theme_name)

    @property
    def can_manage(self):
        return "settings.manage" in self.permissions

    def _make_card(self, parent, title):
        c = self.colors
        shell = tk.Frame(
            parent, bg=c["surface"], highlightbackground=c["border"],
            highlightcolor=c["border"], highlightthickness=1,
        )
        caption = tk.Frame(shell, bg=c["accent_soft"], height=28)
        caption.pack(fill="x", padx=1, pady=1)
        caption.pack_propagate(False)
        build_rtl_field_caption(
            caption, title, self.font_family, 8, c["accent_soft"], c["navy"],
            bold=True, remove_colon=False,
        ).pack(fill="both", padx=8, pady=2)
        content = tk.Frame(shell, bg=c["surface"])
        content.pack(fill="both", expand=True, padx=8, pady=7)
        return shell, content

    def _build(self):
        c = self.colors
        # The complete screen is embedded in a page canvas so controls below
        # the fold remain reachable on smaller displays and at 125%-150% scaling.
        self.frame = tk.Frame(self.parent, bg=c["background"])
        self.frame.pack(fill="both", expand=True)
        self.page_scroll_host = tk.Frame(self.frame, bg=c["background"])
        self.page_scroll_host.pack(fill="both", expand=True)
        self.page_canvas = tk.Canvas(
            self.page_scroll_host, bg=c["background"], highlightthickness=0,
            bd=0, borderwidth=0,
        )
        self.page_scrollbar = ttk.Scrollbar(
            self.page_scroll_host, orient="vertical", command=self.page_canvas.yview,
        )
        self.page_canvas.configure(yscrollcommand=self.page_scrollbar.set)
        # RTL placement: the full-page scrollbar stays at the right edge.
        self.page_scrollbar.pack(side="right", fill="y")
        self.page_canvas.pack(side="left", fill="both", expand=True)
        self.page = tk.Frame(self.page_canvas, bg=c["background"])
        self.page_window = self.page_canvas.create_window(
            (0, 0), window=self.page, anchor="nw", tags=("bale_management_page",),
        )
        self.page.bind("<Configure>", self._on_page_content_configure, add="+")
        self.page_canvas.bind("<Configure>", self._on_page_canvas_configure, add="+")
        self.page_canvas.bind("<MouseWheel>", self._on_page_mousewheel, add="+")
        self.page_canvas.bind("<Button-4>", lambda _event: self.page_canvas.yview_scroll(-3, "units"), add="+")
        self.page_canvas.bind("<Button-5>", lambda _event: self.page_canvas.yview_scroll(3, "units"), add="+")
        page = self.page

        build_kodkhoda_header(
            page, "گزارش مدیریتی بله", self.font_family,
            self.theme_name, height=56,
        )
        tk.Label(
            page,
            text="خلاصهٔ مدیریتی فروش، خرید، انبار، محموله‌ها، مطالبات و بدهی اشخاص، امور مالی و فعالیت ثبت‌شدهٔ کارکنان",
            bg=c["background"], fg=c["text"], font=(self.font_family, 9, "bold"),
            anchor="e", justify="right", wraplength=1200,
        ).pack(fill="x", padx=14, pady=(2, 4))

        notice = tk.Frame(
            page, bg=c["accent_soft"], highlightthickness=1,
            highlightbackground=c["border"],
        )
        notice.pack(fill="x", padx=12, pady=(3, 8))
        tk.Label(
            notice,
            text=("ارسال گزارش فقط از ربات کسب‌وکار ثبت‌شده در تنظیمات پیام‌رسان بله انجام می‌شود. "
                  "ربات ثابت پشتیبانی و سرویس رمز یک‌بارمصرف در این بخش استفاده نمی‌شوند. "
                  "تهیهٔ پیش‌نمایش آفلاین است؛ ارسال گزارش به اینترنت و اتصال بله نیاز دارد."),
            bg=c["accent_soft"], fg=c["text"], font=(self.font_family, 9, "bold"),
            anchor="e", justify="right", wraplength=1150,
        ).pack(fill="x", padx=10, pady=7)

        body = tk.Frame(page, bg=c["background"])
        body.pack(fill="both", expand=True, padx=12, pady=(0, 7))
        body.columnconfigure(0, weight=3, uniform="bale_management_columns")
        body.columnconfigure(1, weight=2, uniform="bale_management_columns")
        body.rowconfigure(0, weight=1)

        preview_card, preview_content = self._make_card(body, "پیش‌نمایش گزارش")
        preview_card.grid(row=0, column=0, sticky="nsew", padx=(0, 5), pady=2)
        controls = tk.Frame(preview_content, bg=c["surface"])
        controls.pack(fill="x", pady=(0, 6))
        tk.Label(
            controls, text="بازه گزارش", bg=c["surface"], fg=c["text"],
            font=(self.font_family, 9, "bold"),
        ).pack(side="right", padx=(4, 8))
        self.period_var = tk.StringVar(value="۷ روز اخیر")
        self.period_combo = ttk.Combobox(
            controls, textvariable=self.period_var, values=PERIOD_CHOICES,
            state="readonly", width=18, justify="right", font=(self.font_family, 9),
        )
        self.period_combo.pack(side="right", padx=4)
        self.period_combo.bind("<<ComboboxSelected>>", self._invalidate_preview)
        self.preview_button = build_rtl_caption_button(
            controls, "تهیهٔ پیش‌نمایش", self._preview_report,
            font_family=self.font_family, theme_name=self.theme_name, variant="primary",
        )
        self.preview_button.pack(side="left", padx=3)

        preview_body = tk.Frame(preview_content, bg=c["surface"])
        preview_body.pack(fill="both", expand=True)
        preview_scroll = ttk.Scrollbar(preview_body, orient="vertical")
        self.preview_scrollbar = preview_scroll
        self.preview_canvas = tk.Canvas(
            preview_body, bg=c["input"], highlightthickness=0, bd=1,
            relief="solid", height=300,
            yscrollcommand=preview_scroll.set,
        )
        preview_scroll.configure(command=self.preview_canvas.yview)
        preview_scroll.pack(side="right", fill="y")
        self.preview_canvas.pack(side="left", fill="both", expand=True)
        self.preview_inner = tk.Frame(self.preview_canvas, bg=c["input"])
        self.preview_window = self.preview_canvas.create_window(
            (0, 0), window=self.preview_inner, anchor="nw",
        )
        self.preview_inner.bind("<Configure>", self._on_preview_content_configure, add="+")
        self.preview_canvas.bind("<Configure>", self._on_preview_canvas_configure, add="+")
        self.preview_canvas.bind("<MouseWheel>", self._on_preview_mousewheel, add="+")
        self.preview_canvas.bind("<Button-4>", lambda _event: self.preview_canvas.yview_scroll(-3, "units"), add="+")
        self.preview_canvas.bind("<Button-5>", lambda _event: self.preview_canvas.yview_scroll(3, "units"), add="+")
        self.preview_text_block = create_directional_text_block(
            self.preview_inner,
            "برای مشاهدهٔ گزارش، بازه را انتخاب و روی «تهیهٔ پیش‌نمایش» کلیک کنید.",
            (self.font_family, 10), c["text"], c["input"], 720,
            padx=12, pady=10,
        )
        self.preview_text_block.pack(fill="x", anchor="e")

        right = tk.Frame(body, bg=c["background"])
        right.grid(row=0, column=1, sticky="nsew", padx=(5, 0), pady=2)
        right.rowconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)

        recipients_card, recipients_content = self._make_card(right, "گیرندگان مدیریتی")
        recipients_card.grid(row=0, column=0, sticky="nsew", pady=(0, 6))
        tk.Label(
            recipients_content,
            text=("گیرندگان از فهرست مجازِ گیرندگان فعال در تنظیمات ربات کسب‌وکار انتخاب می‌شوند. "
                  "پیش از ارسال، نام و شناسهٔ گفت‌وگو را با مدیر گیرنده تطبیق دهید."),
            bg=c["surface"], fg=c["muted"], font=(self.font_family, 8),
            anchor="e", justify="right", wraplength=410,
        ).pack(fill="x", pady=(0, 5))
        tree_host = tk.Frame(recipients_content, bg=c["surface"])
        tree_host.pack(fill="both", expand=True)
        self.recipient_tree = ttk.Treeview(
            tree_host, columns=("name", "chat"), show="headings", height=5,
            selectmode="extended",
        )
        self.recipient_tree.heading("name", text="نام گیرنده")
        self.recipient_tree.heading("chat", text="شناسهٔ گفت‌وگو")
        self.recipient_tree.column("name", width=150, anchor="e", stretch=True)
        self.recipient_tree.column("chat", width=125, anchor="center", stretch=False)
        configure_kodkhoda_treeview(self.recipient_tree, self.font_family, self.theme_name)
        self.recipient_tree.pack(side="left", fill="both", expand=True)
        self.recipient_scroll = ttk.Scrollbar(
            tree_host, orient="vertical", command=self.recipient_tree.yview,
        )
        self.recipient_scroll.pack(side="right", fill="y")
        self.recipient_tree.configure(yscrollcommand=self.recipient_scroll.set)

        self.send_button = build_rtl_caption_button(
            recipients_content, "ارسال گزارش به گیرندگان انتخاب‌شده", self._send_report,
            font_family=self.font_family, theme_name=self.theme_name, variant="primary",
        )
        self.send_button.pack(fill="x", pady=(7, 0))
        # Never allow sending a previous-period preview after the period changes.
        self.send_button.set_enabled(False)

        schedule_card, schedule_content = self._make_card(right, "زمان‌بندی گزارش مدیریتی")
        schedule_card.grid(row=1, column=0, sticky="ew", pady=(0, 0))
        self.schedule_enabled_var = tk.BooleanVar(value=False)
        self.schedule_check = tk.Checkbutton(
            schedule_content, text="ارسال خودکار گزارش فعال باشد",
            variable=self.schedule_enabled_var, bg=c["surface"], fg=c["text"],
            activebackground=c["surface"], activeforeground=c["text"],
            selectcolor=c["accent_soft"], font=(self.font_family, 9),
            anchor="e", justify="right", state=("normal" if self.can_manage else "disabled"),
        )
        self.schedule_check.pack(fill="x", pady=(0, 4))
        sched_row = tk.Frame(schedule_content, bg=c["surface"])
        sched_row.pack(fill="x", pady=2)
        tk.Label(
            sched_row, text="دوره", bg=c["surface"], fg=c["text"],
            font=(self.font_family, 8),
        ).pack(side="right", padx=4)
        self.frequency_var = tk.StringVar(value="روزانه")
        self.frequency_combo = ttk.Combobox(
            sched_row, textvariable=self.frequency_var, values=tuple(FREQUENCY_LABELS),
            state=("readonly" if self.can_manage else "disabled"), width=22,
            justify="right", font=(self.font_family, 8),
        )
        self.frequency_combo.pack(side="right", padx=4)
        tk.Label(
            sched_row, text="ساعت", bg=c["surface"], fg=c["text"],
            font=(self.font_family, 8),
        ).pack(side="right", padx=4)
        self.time_var = tk.StringVar(value="08:00")
        self.time_entry = tk.Entry(
            sched_row, textvariable=self.time_var, width=7, justify="center",
            font=(self.font_family, 9), bg=c["input"], fg=c["text"],
            insertbackground=c["text"], relief="solid", bd=1,
            state=("normal" if self.can_manage else "disabled"),
        )
        self.time_entry.pack(side="right", padx=4)
        self.save_schedule_button = build_rtl_caption_button(
            schedule_content, "ذخیرهٔ زمان‌بندی", self._save_schedule,
            font_family=self.font_family, theme_name=self.theme_name, variant="secondary",
        )
        self.save_schedule_button.pack(fill="x", pady=(5, 4))
        self.schedule_status = tk.Label(
            schedule_content,
            text="زمان‌بندی فقط هنگامی اجرا می‌شود که نرم‌افزار باز باشد. اگر زمان ارسال هنگام بسته‌بودن برنامه بگذرد، در اجرای بعدی صف می‌شود.",
            bg=c["surface"], fg=c["muted"], font=(self.font_family, 8),
            anchor="e", justify="right", wraplength=410,
        )
        self.schedule_status.pack(fill="x", pady=(0, 2))

        self.status_var = tk.StringVar(value="آماده")
        self.status_label = tk.Label(
            page, textvariable=self.status_var, bg=c["background"], fg=c["muted"],
            font=(self.font_family, 8), anchor="e", justify="right",
        )
        self.status_label.pack(fill="x", padx=14, pady=(0, 4))

        if not self.can_manage:
            self.send_button.set_enabled(False)
            self.save_schedule_button.set_enabled(False)
            self.recipient_tree.configure(selectmode="none")
            self._set_status("برای مشاهده گزارش، دسترسی گزارش‌ها لازم است؛ انتخاب گیرنده و ارسال فقط برای مدیر مجاز است.")

    def _on_page_mousewheel(self, event):
        try:
            delta = int(getattr(event, "delta", 0) or 0)
            if delta:
                self.page_canvas.yview_scroll(int(-delta / 120), "units")
            return "break"
        except (tk.TclError, TypeError, ValueError):
            return "break"

    def _on_preview_mousewheel(self, event):
        try:
            delta = int(getattr(event, "delta", 0) or 0)
            if delta:
                self.preview_canvas.yview_scroll(int(-delta / 120), "units")
            return "break"
        except (tk.TclError, TypeError, ValueError):
            return "break"

    def _on_page_content_configure(self, _event=None):
        """Keep the scrollable extent synchronized with every page section."""
        try:
            self.page_canvas.configure(scrollregion=self.page_canvas.bbox("all"))
        except tk.TclError:
            pass

    def _on_page_canvas_configure(self, event):
        """Stretch the embedded page to the viewport width without clipping height."""
        try:
            self.page_canvas.itemconfigure(self.page_window, width=max(1, int(event.width)))
            self.page_canvas.configure(scrollregion=self.page_canvas.bbox("all"))
        except (tk.TclError, TypeError, ValueError):
            pass

    def _on_preview_content_configure(self, _event=None):
        try:
            self.preview_canvas.configure(scrollregion=self.preview_canvas.bbox("all"))
        except tk.TclError:
            pass

    def _queue_preview_region_update(self):
        """Coalesce preview geometry updates and cancel them safely on disposal."""
        if self._disposed or self._preview_layout_job is not None:
            return
        try:
            self._preview_layout_job = self.frame.after_idle(self._flush_preview_region_update)
        except tk.TclError:
            self._preview_layout_job = None

    def _flush_preview_region_update(self):
        self._preview_layout_job = None
        if self._disposed:
            return
        self._on_preview_content_configure()

    def _on_preview_canvas_configure(self, event):
        try:
            width = max(180, int(event.width))
            self.preview_canvas.itemconfigure(self.preview_window, width=width)
            self._resize_preview_text(width - 28)
            self.preview_canvas.configure(scrollregion=self.preview_canvas.bbox("all"))
        except (tk.TclError, TypeError, ValueError):
            pass

    def _resize_preview_text(self, width):
        """Reflow preview prose through the shared warning-dialog RTL renderer."""
        try:
            width = max(180, int(width))
            previous = int(getattr(self.preview_text_block, "_rasme_directional_max_width", 720) or 720)
            if abs(width - previous) < 18:
                return
            render_directional_text_block(self.preview_text_block, max_width=width)
            self._queue_preview_region_update()
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass

    def _set_preview_text(self, text):
        """Display report text as ordered directional runs, including punctuation."""
        try:
            source = normalize_persian_display(str(text or ""))
            width = max(180, int(self.preview_canvas.winfo_width()) - 28)
            render_directional_text_block(
                self.preview_text_block, text=source, max_width=width,
            )
            self._queue_preview_region_update()
            self.preview_canvas.yview_moveto(0)
        except (tk.TclError, AttributeError, TypeError, ValueError):
            # Keep failures local to the preview renderer; do not interrupt report generation.
            pass

    def _set_status(self, text, error=False):
        try:
            self.status_var.set(str(text or ""))
            self.status_label.configure(fg=self.colors["danger"] if error else self.colors["muted"])
        except tk.TclError:
            pass

    def _selected_recipients(self):
        return [str(item) for item in self.recipient_tree.selection()]

    def _invalidate_preview(self, _event=None):
        self._last_report = None
        self.send_button.set_enabled(False)
        self._set_preview_text(
            "بازهٔ گزارش تغییر کرد؛ برای جلوگیری از ارسال گزارشِ بازهٔ قبلی، دوباره پیش‌نمایش بگیرید."
        )

    def _show_locked_message(self):
        self._set_status("مجوز مستقل گزارش مدیریتی بله فعال نیست.", error=True)
        self._set_preview_text(
            "برای استفاده از این بخش، دو قابلیت باید در مجوز امضاشده فعال باشند:\n"
            "۱. پیام‌رسان بله\n"
            "۲. گزارش مدیریتی بله\n\n"
            "فعال بودن تنظیمات ربات به‌تنهایی مجوز گزارش مدیریتی را فعال نمی‌کند."
        )
        self.preview_button.set_enabled(False)
        self.send_button.set_enabled(False)
        self.save_schedule_button.set_enabled(False)
        for widget in (getattr(self, "period_combo", None),
                       getattr(self, "schedule_check", None),
                       getattr(self, "frequency_combo", None),
                       getattr(self, "time_entry", None)):
            if widget is not None:
                try:
                    widget.configure(state="disabled")
                except tk.TclError:
                    pass

    def _load_settings_and_recipients(self):
        if self.service is None or not self.service.can_view():
            self._show_locked_message()
            return
        self._refresh_recipients()
        if self.can_manage:
            try:
                settings = self.service.get_settings(self.permissions)
                self.schedule_enabled_var.set(bool(settings.get("enabled")))
                self.frequency_var.set(FREQUENCY_TITLES.get(settings.get("frequency"), "روزانه"))
                self.time_var.set(str(settings.get("send_time") or "08:00"))
                for recipient_id in settings.get("recipient_ids") or ():
                    if self.recipient_tree.exists(str(recipient_id)):
                        self.recipient_tree.selection_add(str(recipient_id))
                if settings.get("last_sent_at"):
                    self.schedule_status.configure(text=(
                        "آخرین گزارش زمان‌بندی‌شده در {} وارد صف شده است."
                        .format(_jalali_datetime_label(settings.get("last_sent_at")))
                    ))
            except Exception as exc:
                self._set_status("خواندن تنظیمات زمان‌بندی ممکن نشد: {}".format(str(exc)[:180]), error=True)

    def _refresh_recipients(self):
        self.recipient_tree.delete(*self.recipient_tree.get_children())
        self._recipient_rows = {}
        if not self.can_manage or self.service is None:
            return
        try:
            rows = self.service.list_recipients(self.permissions)
        except Exception as exc:
            self._set_status("خواندن گیرندگان بله ممکن نشد: {}".format(str(exc)[:180]), error=True)
            return
        for row in rows:
            recipient_id = str(row.get("id") or "")
            if not recipient_id:
                continue
            chat_id = str(row.get("chat_id") or "")
            masked = ("••••" + chat_id[-4:]) if len(chat_id) > 4 else "••••"
            self.recipient_tree.insert(
                "", "end", iid=recipient_id,
                values=(row.get("display_name") or "گیرنده", masked),
            )
            self._recipient_rows[recipient_id] = row

    def _run_worker(self, action, on_success, status_text):
        if self._disposed or not self._worker_lock.acquire(False):
            return
        self._set_status(status_text)
        self._busy = True

        def worker():
            result, error = None, None
            try:
                result = action()
            except Exception as exc:
                error = exc

            def finish():
                self._busy = False
                try:
                    if self._disposed:
                        return
                    if error is not None:
                        self._set_status("عملیات انجام نشد: {}".format(str(error)[:240]), error=True)
                        messagebox.showwarning("گزارش مدیریتی بله", str(error)[:500], parent=self.frame)
                    else:
                        on_success(result)
                finally:
                    try:
                        self._worker_lock.release()
                    except RuntimeError:
                        pass

            try:
                self.frame.after(0, finish)
            except tk.TclError:
                try:
                    self._worker_lock.release()
                except RuntimeError:
                    pass

        threading.Thread(
            target=worker, daemon=True, name="BaleManagementReportWorker",
        ).start()

    def _preview_report(self):
        if self._busy or self.service is None:
            return
        try:
            start, end, label = _period_for_choice(self.period_var.get())
        except Exception as exc:
            self._set_status(str(exc), error=True)
            return

        def success(report):
            self._last_report = report
            self._set_preview_text(report.get("text", ""))
            self.send_button.set_enabled(bool(self.can_manage and "reports.view" in self.permissions))
            self._set_status(
                "پیش‌نمایش آماده شد. فقط بخش‌هایی نمایش داده می‌شوند که مجوزهای کاربر اجازه می‌دهند."
            )

        self._run_worker(
            lambda: self.service.build_report(start, end, label, permissions=self.permissions),
            success, "در حال گردآوری اطلاعات مجاز گزارش...",
        )

    def _send_report(self):
        if self._busy or self.service is None:
            return
        if not self.can_manage:
            messagebox.showwarning(
                "دسترسی مدیر", "ارسال گزارش مدیریتی فقط برای کاربری با دسترسی مدیریت تنظیمات مجاز است.",
                parent=self.frame,
            )
            return
        if not self._last_report:
            messagebox.showwarning(
                "پیش‌نمایش گزارش", "ابتدا پیش‌نمایش گزارش را تهیه و بررسی کنید.", parent=self.frame,
            )
            return
        recipient_ids = self._selected_recipients()
        if not recipient_ids:
            messagebox.showwarning(
                "گیرندگان گزارش", "حداقل یک گیرنده را انتخاب کنید.", parent=self.frame,
            )
            return
        if not messagebox.askyesno(
            "تأیید ارسال گزارش",
            "گزارش مدیریتی با اطلاعات مجاز فعلی برای {} گیرنده از طریق ربات کسب‌وکار ارسال شود؟".format(
                to_persian_digits(len(recipient_ids))), parent=self.frame,
        ):
            return

        def success(result):
            self._set_status(
                "{} پیام گزارش در صف ارسال قرار گرفت.".format(
                    to_persian_digits(result.get("queued_count", 0)))
            )

        self._run_worker(
            lambda: self.service.send_report(
                self._last_report, recipient_ids, permissions=self.permissions, actor=self.actor_name,
            ), success, "در حال قرار دادن گزارش در صف ارسال بله...",
        )

    def _save_schedule(self):
        if self._busy or self.service is None or not self.can_manage:
            return
        values = {
            "enabled": bool(self.schedule_enabled_var.get()),
            "frequency": FREQUENCY_LABELS.get(self.frequency_var.get(), "daily"),
            "send_time": self.time_var.get().strip(),
            "recipient_ids": self._selected_recipients(),
        }
        if values["enabled"] and not values["recipient_ids"]:
            messagebox.showwarning(
                "زمان‌بندی گزارش", "برای ارسال خودکار، یک یا چند گیرنده انتخاب کنید.", parent=self.frame,
            )
            return

        def success(settings):
            state = "فعال" if settings.get("enabled") else "غیرفعال"
            self.schedule_status.configure(text=(
                "زمان‌بندی {} شد؛ ارسال در {} به‌صورت {} انجام می‌شود.".format(
                    state, settings.get("send_time"),
                    FREQUENCY_TITLES.get(settings.get("frequency"), "روزانه"),
                )
            ))
            self._set_status("تنظیمات زمان‌بندی گزارش مدیریتی ذخیره شد.")

        self._run_worker(
            lambda: self.service.save_settings(values, permissions=self.permissions, actor=self.actor_name),
            success, "در حال ذخیرهٔ زمان‌بندی گزارش...",
        )

    def dispose(self):
        # Drain a pending responsive Treeview width callback while its widget
        # still exists; this avoids stale Tk after-idle commands on navigation.
        try:
            if self.recipient_tree.winfo_exists():
                self.recipient_tree.update_idletasks()
        except (tk.TclError, AttributeError):
            pass
        self._disposed = True
        self._busy = False
        if self._preview_layout_job is not None:
            try:
                self.frame.after_cancel(self._preview_layout_job)
            except tk.TclError:
                pass
            self._preview_layout_job = None
