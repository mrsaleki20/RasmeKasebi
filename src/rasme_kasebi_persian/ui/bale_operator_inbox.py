"""Popup inbox for incoming Bale messages that require a business operator reply."""
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from rasme_kasebi_persian.core.jalali import format_local_jalali_datetime, to_persian_digits
from rasme_shared_core.persian_text import (
    bind_stable_persian_input, normalize_persian_display,
    normalize_persian_input_letters, strip_bidi_format_controls,
)
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    _install_kodkhoda_tree_gridlines, theme_colors,
)


class BaleOperatorInboxDialog(object):
    """A persistent, non-modal inbox; closing it never marks a message resolved."""

    def __init__(self, parent, messaging_service, font_family="Vazirmatn", actor_name="کاربر",
                 colors=None, on_close=None, read_only_preview=False):
        self.parent = parent
        self.service = messaging_service
        self.font_family = font_family
        self.actor_name = str(actor_name or "کاربر")
        self.colors = dict(colors or {})
        context = getattr(parent, "_rasme_financial_context", None)
        context = context if isinstance(context, dict) else {}
        self.theme_name = str(context.get("theme_name") or "ذغالی و طلایی")
        self.palette = self._resolve_palette(parent, self.theme_name)
        self.on_close = on_close
        self.read_only_preview = bool(read_only_preview)
        self._column_resize_pending = False
        self._closed = False
        self._rows = {}
        self._selected_id = ""
        self._send_guard = threading.Lock()
        self._refresh_guard = threading.Lock()

        self.window = tk.Toplevel(parent)
        self.window.title("پیام‌های بله — نیازمند رسیدگی")
        # Respect smaller displays and leave room for the Windows taskbar and
        # window decorations. The action footer is pinned independently below.
        try:
            screen_width = int(self.window.winfo_screenwidth())
            screen_height = int(self.window.winfo_screenheight())
        except (tk.TclError, TypeError, ValueError):
            screen_width, screen_height = 1280, 800
        dialog_width = min(1000, max(720, screen_width - 80))
        dialog_height = min(620, max(460, screen_height - 150))
        self.window.geometry("{}x{}".format(dialog_width, dialog_height))
        self.window.minsize(min(720, dialog_width), min(440, dialog_height))
        self.window.transient(parent)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self._center()
        self._build()
        self.refresh()
        try:
            self.window.lift()
            self.window.focus_set()
            # Keep keyboard focus on the reply editor only when a response is
            # actionable. The selection handler remains responsible for later rows.
            if not self.read_only_preview and self._selected_id:
                self.reply_box.focus_set()
        except tk.TclError:
            pass

    @staticmethod
    def _resolve_palette(parent, theme_name):
        """Resolve the same palette used by the rest of the application."""
        palette = theme_colors(theme_name)
        app_palette = getattr(parent, "_rasme_ui_palette", None)
        if isinstance(app_palette, dict):
            mapping = {
                "background": "bg", "surface": "card", "navy": "navy",
                "navy_2": "navy_2", "accent": "accent", "accent_soft": "accent_soft",
                "border": "border", "grid": "border", "row_alt": "active",
                "text": "text", "muted": "muted", "danger": "danger",
            }
            for target, source in mapping.items():
                value = app_palette.get(source)
                if value:
                    palette[target] = value
        return palette

    @staticmethod
    def _display_text(value):
        """Normalize Persian letters and digits for presentation only."""
        return normalize_persian_display(str(value or ""))

    @staticmethod
    def _format_received_at(value, include_seconds=False):
        """Render ISO timestamps as local Jalali date/time with Persian digits."""
        raw = str(value or "").strip()
        if not raw or raw in ("—", "-"):
            return "—"
        try:
            formatted = format_local_jalali_datetime(raw, include_seconds=include_seconds)
        except Exception:
            formatted = raw
        return normalize_persian_display(formatted or raw)

    def _center(self):
        try:
            self.window.update_idletasks()
            sw = int(self.window.winfo_screenwidth())
            sh = int(self.window.winfo_screenheight())
            width = min(max(720, int(self.window.winfo_width())), max(720, sw - 40))
            height = min(max(440, int(self.window.winfo_height())), max(440, sh - 90))
            x = max(0, (sw - width) // 2)
            y = max(0, (sh - height) // 2)
            self.window.geometry("{}x{}+{}+{}".format(width, height, x, y))
        except (tk.TclError, TypeError, ValueError):
            pass

    def _build(self):
        palette = self.palette
        bg = palette.get("background", self.colors.get("bg", "#F4F6F8"))
        surface = palette.get("surface", self.colors.get("card", "#FFFFFF"))
        text = palette.get("text", self.colors.get("text", "#172B4D"))
        accent = palette.get("accent", self.colors.get("accent", "#168A83"))
        border = palette.get("border", "#A99A68")
        grid = palette.get("grid", border)
        input_bg = palette.get("input", "#FFFFFF")
        self.window.configure(bg=bg)
        outer = tk.Frame(self.window, bg=bg, padx=10, pady=7)
        outer.pack(fill="both", expand=True)

        # Build and pack the action footer first so Tk reserves its space at
        # the bottom, regardless of the window height or the content above it.
        bottom = tk.Frame(outer, bg=bg)
        bottom.pack(side="bottom", fill="x", pady=(4, 0))
        self.status_label = tk.Label(
            bottom, text="", font=(self.font_family, 8), bg=bg, fg=text,
            anchor="e", justify="right", width=38, wraplength=280,
        )
        self.status_label.pack(side="right", padx=(0, 6))
        self.sync_button = tk.Button(
            bottom, text="دریافت پیام‌ها", command=self.refresh_from_bale,
            font=(self.font_family, 9), relief="flat",
            bg=palette.get("button", "#DFE7EF"),
            fg=palette.get("button_text", text), padx=9, pady=3,
        )
        self.sync_button.pack(side="left", padx=3)
        self.send_button = tk.Button(bottom, text="ارسال پاسخ", command=self.send_reply,
                                     font=(self.font_family, 9, "bold"), relief="flat",
                                     bg=accent, fg="#FFFFFF", activebackground=accent,
                                     padx=12, pady=3)
        self.send_button.pack(side="left", padx=3)
        tk.Button(bottom, text="بستن", command=self.close, font=(self.font_family, 9),
                  relief="flat", bg=palette.get("button", "#DFE7EF"),
                  fg=palette.get("button_text", text), padx=10, pady=3).pack(side="left", padx=3)
        self.action_footer = bottom

        content = tk.Frame(outer, bg=bg)
        content.pack(side="top", fill="both", expand=True)
        tk.Label(content, text="پیام‌های ورودی بله", font=(self.font_family, 14, "bold"),
                 bg=bg, fg=text, anchor="e", justify="right").pack(fill="x", pady=(0, 4))
        intro_text = (
            "پیش‌نمایش توسعه‌ای: فقط نمایش؛ دریافت زنده، ثبت وضعیت و ارسال پاسخ غیرفعال است."
            if self.read_only_preview else
            "مغایرت‌ها و پیام‌های آزاد مشتریان متصل اینجا نمایش داده می‌شوند. بستن این پنجره پیام را مختومه نمی‌کند."
        )
        self.preview_notice = tk.Label(
            content, text=intro_text, font=(self.font_family, 9), bg=bg, fg=text,
            anchor="e", justify="right", wraplength=950,
        )
        self.preview_notice.pack(fill="x", pady=(0, 5))

        list_frame = tk.Frame(content, bg=bg, highlightthickness=1, highlightbackground=border)
        list_frame.pack(fill="both", expand=True)
        style = ttk.Style(self.window)
        try:
            style.configure(
                "BaleInbox.Treeview", font=(self.font_family, 9), rowheight=29,
                background=surface, fieldbackground=surface, foreground=text,
                bordercolor=grid, lightcolor=grid, darkcolor=grid,
                relief="solid", borderwidth=1,
            )
            style.configure(
                "BaleInbox.Treeview.Heading", font=(self.font_family, 9, "bold"),
                background=palette.get("accent_soft", "#F6F0D9"),
                foreground=palette.get("navy", text), relief="solid", borderwidth=1,
                padding=(5, 5), anchor="e",
            )
            style.map(
                "BaleInbox.Treeview",
                background=[("selected", palette.get("accent_soft", "#F6F0D9"))],
                foreground=[("selected", palette.get("navy", text))],
            )
        except tk.TclError:
            pass
        # Tk lays Treeview columns out left-to-right. Reversing the display
        # order makes Persian reading order run from received-time on the right
        # to status on the left, while row value order remains stable internally.
        columns = ("received", "party", "document", "kind", "status")
        display_columns = ("status", "kind", "document", "party", "received")
        self.tree = ttk.Treeview(
            list_frame, columns=columns, displaycolumns=display_columns,
            show="headings", height=4, style="BaleInbox.Treeview", selectmode="browse",
        )
        headings = {
            "received": ("تاریخ و ساعت دریافت", 175, 125),
            "party": ("نام مشتری / شخص", 175, 115),
            "document": ("شماره سند", 185, 130),
            "kind": ("نوع پیام", 210, 150),
            "status": ("وضعیت پیام", 130, 85),
        }
        for column, (label, width, minimum) in headings.items():
            self.tree.heading(column, text=label, anchor="e")
            self.tree.column(column, width=width, minwidth=minimum, anchor="e", stretch=True)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        scrollbar.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.tag_configure("bale_even", background=surface, foreground=text)
        self.tree.tag_configure("bale_odd", background=palette.get("row_alt", surface), foreground=text)
        _install_kodkhoda_tree_gridlines(self.tree, palette)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Configure>", self._schedule_column_resize, add="+")
        self.window.bind("<Configure>", self._schedule_column_resize, add="+")

        details = tk.Frame(content, bg=bg)
        details.pack(fill="both", expand=True, pady=(8, 0))
        tk.Label(details, text="جزئیات پیام مشتری و پاسخ ثبت‌شده", font=(self.font_family, 9, "bold"),
                 bg=bg, fg=text, anchor="e", justify="right").pack(fill="x")
        # Show the original incoming text directly in a native Tk Text widget.
        # The previous Pillow/RAQM canvas could fail when the executable did
        # not bundle the matching Pillow layout engine and bidi dependencies;
        # in that case users saw an error instead of the customer's message.
        # A native Text widget also keeps the actual Unicode content selectable
        # and copyable, and does not depend on image rendering at all.
        self.message_preview_frame, self.message_box, self._set_message_preview = (
            self._build_readonly_message_preview(details, input_bg, text, border, accent)
        )
        self.message_preview_frame.pack(fill="x", pady=(3, 8))

        tk.Label(details, text="پاسخ مسئول فروشگاه", font=(self.font_family, 9, "bold"),
                 bg=bg, fg=text, anchor="e", justify="right").pack(fill="x")
        self.reply_hint_label = tk.Label(
            details,
            text="برای پاسخ به پیام نیازمند رسیدگی، متن را در کادر زیر بنویسید یا بچسبانید.",
            font=(self.font_family, 8), bg=bg, fg=palette.get("muted", text),
            anchor="e", justify="right",
        )
        self.reply_hint_label.pack(fill="x", pady=(1, 3))
        # The inbox used to put a large read-only preview around a very small
        # editor. On typical dialog sizes the pack geometry manager compressed
        # the actual Text input to a single line, making it look non-editable.
        # Use a direct, full-width multiline Text input here; keep the incoming
        # customer message above as the shaped, read-only preview.
        self.reply_editor_shell = tk.Frame(
            details, bg=input_bg, highlightthickness=1,
            highlightbackground=border, highlightcolor=accent,
        )
        self.reply_editor_shell.pack(fill="both", expand=True, pady=(2, 5))
        reply_body = tk.Frame(self.reply_editor_shell, bg=input_bg)
        reply_body.pack(fill="both", expand=True, padx=4, pady=4)
        reply_scrollbar = ttk.Scrollbar(reply_body, orient="vertical")
        self.reply_box = tk.Text(
            reply_body, height=6, width=80, wrap="word", undo=True,
            exportselection=False, font=(self.font_family, 10),
            bg=input_bg, fg=text, insertbackground=text, insertwidth=2,
            selectbackground=palette.get("accent_soft", "#F6F0D9"),
            selectforeground=text, relief="flat", bd=0, padx=10, pady=7,
            yscrollcommand=reply_scrollbar.set, takefocus=True,
        )
        reply_scrollbar.configure(command=self.reply_box.yview)
        reply_scrollbar.pack(side="right", fill="y")
        self.reply_box.pack(side="left", fill="both", expand=True)
        self.reply_box.tag_configure(
            "bale_reply_rtl", justify="right", lmargin1=8, lmargin2=8,
            rmargin=8, spacing1=2, spacing3=2,
        )
        bind_stable_persian_input(self.reply_box, convert_digits=True, normalize_letters=True)
        self.reply_box._rasme_skip_global_persian_normalization = True

        def apply_reply_rtl(_event=None):
            try:
                self.reply_box.tag_add("bale_reply_rtl", "1.0", "end")
                if self.reply_box.edit_modified():
                    self.reply_box.edit_modified(False)
            except tk.TclError:
                pass

        self.reply_box.bind("<<Modified>>", apply_reply_rtl, add="+")
        reply_menu = tk.Menu(self.reply_box, tearoff=False)
        reply_menu.add_command(label="برش", command=lambda: self.reply_box.event_generate("<<Cut>>"))
        reply_menu.add_command(label="کپی", command=lambda: self.reply_box.event_generate("<<Copy>>"))
        reply_menu.add_command(label="چسباندن", command=lambda: self.reply_box.event_generate("<<Paste>>"))
        reply_menu.add_separator()
        reply_menu.add_command(
            label="انتخاب همه",
            command=lambda: (self.reply_box.tag_add("sel", "1.0", "end-1c"),
                             self.reply_box.mark_set("insert", "end-1c"), self.reply_box.focus_set()),
        )

        def show_reply_menu(event):
            self.reply_box.focus_set()
            try:
                reply_menu.tk_popup(event.x_root, event.y_root)
            finally:
                try:
                    reply_menu.grab_release()
                except tk.TclError:
                    pass
            return "break"

        self.reply_box.bind("<Button-3>", show_reply_menu, add="+")
        self.reply_box.bind("<Control-a>", lambda _event: _select_all_reply(), add="+")
        self.reply_box.bind("<Control-A>", lambda _event: _select_all_reply(), add="+")

        def _select_all_reply():
            self.reply_box.tag_add("sel", "1.0", "end-1c")
            self.reply_box.mark_set("insert", "end-1c")
            self.reply_box.see("insert")
            self.reply_box.focus_set()
            return "break"

        # Show the editing area as soon as the dialog opens.
        self.reply_box.configure(state="normal")

        self.set_read_only_preview(self.read_only_preview)
        self._schedule_column_resize()

    def _build_readonly_message_preview(self, parent, input_bg, foreground, border, accent):
        """Build a dependable read-only message viewer using ordinary Unicode."""
        shell = tk.Frame(
            parent, bg=input_bg, highlightthickness=1,
            highlightbackground=border, highlightcolor=accent,
        )
        body = tk.Frame(shell, bg=input_bg)
        body.pack(fill="both", expand=True, padx=4, pady=4)
        scrollbar = ttk.Scrollbar(body, orient="vertical")
        viewer = tk.Text(
            body, height=5, wrap="word", undo=False, exportselection=False,
            font=(self.font_family, 10), bg=input_bg, fg=foreground,
            insertbackground=foreground, relief="flat", bd=0,
            highlightthickness=0, padx=10, pady=8,
            yscrollcommand=scrollbar.set, takefocus=True,
        )
        scrollbar.configure(command=viewer.yview)
        scrollbar.pack(side="right", fill="y")
        viewer.pack(side="left", fill="both", expand=True)
        viewer.tag_configure(
            "bale_message_rtl", justify="right", lmargin1=8, lmargin2=8,
            rmargin=8, spacing1=2, spacing3=2,
        )
        viewer.tag_configure("bale_message_heading", font=(self.font_family, 10, "bold"))
        state = {"logical": ""}

        def set_text(value, preserve_scroll=False):
            """Set the message while retaining the operator's reading position.

            The inbox is refreshed automatically every few seconds.  Replacing
            the Text contents on every refresh used to call yview_moveto(0.0),
            which sent long messages back to their first line while the operator
            was reading.  Skip identical content entirely; when metadata or the
            message itself changes for the same selected row, restore the first
            visible text index (and fall back to the previous scroll fraction).
            Selecting a different message intentionally starts at the top.
            """
            logical = str(value or "")
            if logical == state["logical"]:
                return

            previous_top = None
            previous_fraction = None
            if preserve_scroll and state["logical"]:
                try:
                    viewer.update_idletasks()
                    previous_top = viewer.index("@0,0")
                    current_view = viewer.yview()
                    if current_view:
                        previous_fraction = float(current_view[0])
                except (tk.TclError, TypeError, ValueError):
                    previous_top = None
                    previous_fraction = None

            state["logical"] = logical
            try:
                viewer.configure(state="normal")
                viewer.delete("1.0", "end")
                viewer.insert("1.0", logical)
                viewer.tag_add("bale_message_rtl", "1.0", "end")
                viewer.configure(state="disabled")
                viewer.update_idletasks()
                if preserve_scroll and previous_top is not None:
                    try:
                        viewer.yview(previous_top)
                    except tk.TclError:
                        if previous_fraction is not None:
                            viewer.yview_moveto(previous_fraction)
                else:
                    viewer.yview_moveto(0.0)
                viewer._rasme_bale_preview_error = ""
            except tk.TclError:
                return

        viewer._rasme_bale_scrollbar = scrollbar
        viewer._rasme_bale_state = state
        set_text("")
        return shell, viewer, set_text

    def _schedule_column_resize(self, _event=None):
        if self._column_resize_pending or self._closed:
            return
        self._column_resize_pending = True
        try:
            self.window.after_idle(self._resize_columns)
        except tk.TclError:
            self._column_resize_pending = False

    def _resize_columns(self):
        self._column_resize_pending = False
        try:
            if not self.tree.winfo_exists():
                return
            available = max(1, int(self.tree.winfo_width()) - 4)
            weights = {"received": 1.25, "party": 1.10, "document": 1.20, "kind": 1.35, "status": 0.85}
            minimums = {"received": 125, "party": 115, "document": 130, "kind": 150, "status": 85}
            minima_total = sum(minimums.values())
            if available < minima_total:
                available = minima_total
            total_weight = sum(weights.values())
            widths = {name: max(minimums[name], int(available * weights[name] / total_weight))
                      for name in weights}
            difference = available - sum(widths.values())
            if difference != 0:
                # Distribute rounding/minimum-width differences in display order.
                for name in ("received", "party", "document", "kind", "status"):
                    if difference == 0:
                        break
                    if difference > 0:
                        widths[name] += difference
                        difference = 0
                    elif widths[name] > minimums[name]:
                        take = min(widths[name] - minimums[name], -difference)
                        widths[name] -= take
                        difference += take
            for name, width in widths.items():
                self.tree.column(name, width=int(width), stretch=True)
            refresh = getattr(self.tree, "_kodkhoda_gridlines_refresh", None)
            if callable(refresh):
                refresh()
        except (tk.TclError, AttributeError, TypeError, ValueError):
            return

    def _set_reply_box_state(self):
        """Allow a first reply or a follow-up; lock only an in-flight/no row."""
        try:
            row = self._rows.get(str(self._selected_id)) or {}
            state = "normal" if not row or row.get("status") in ("needs_reply", "replied") else "disabled"
            self.reply_box.configure(state=state)
        except tk.TclError:
            pass

    def set_read_only_preview(self, enabled):
        """Switch the popup between a harmless developer preview and live inbox."""
        self.read_only_preview = bool(enabled)
        try:
            if self.read_only_preview:
                self.preview_notice.configure(
                    text="پیش‌نمایش توسعه‌ای: فقط نمایش؛ دریافت زنده، ثبت وضعیت و ارسال پاسخ غیرفعال است."
                )
            else:
                self.preview_notice.configure(
                    text="مغایرت‌ها و پیام‌های آزاد مشتریان متصل اینجا نمایش داده می‌شوند. بستن این پنجره پیام را مختومه نمی‌کند."
                )
            self._set_reply_box_state()
            self.sync_button.configure(state=("disabled" if self.read_only_preview else "normal"))
            row = self._rows.get(str(self._selected_id)) or {}
            can_send = (not self.read_only_preview and row.get("status") in ("needs_reply", "replied"))
            self.send_button.configure(state=("normal" if can_send else "disabled"))
            self.send_button.configure(text=("ارسال پاسخ جدید" if row.get("status") == "replied" else "ارسال پاسخ"))
        except tk.TclError:
            pass

    def is_open(self):
        if self._closed:
            return False
        try:
            return bool(self.window.winfo_exists())
        except tk.TclError:
            return False

    def _row_status_text(self, row):
        value = str(row.get("status") or "")
        return {"needs_reply": "نیازمند پاسخ", "sending": "در حال ارسال",
                "replied": "پاسخ داده‌شده"}.get(value, value or "—")

    @staticmethod
    def _kind_text(row):
        kind = str(row.get("message_kind") or "")
        title = {"approval_dispute": "اعلام مغایرت", "customer_message": "پیام مشتری",
                 "message": "پیام ورودی"}.get(kind, kind or "پیام ورودی")
        source = str(row.get("bot_source_label") or "").strip()
        return "{} — {}".format(title, source) if source else title

    def refresh(self, new_item_id=None):
        """Refresh the local inbox view without making a network request."""
        if not self.is_open():
            return
        try:
            rows = self.service.list_operator_inbox(status="all", limit=500) or []
        except Exception as exc:
            self.status_label.configure(text="خواندن صندوق پیام‌ها ناموفق بود: {}".format(str(exc)[:180]))
            return
        self._apply_rows(rows, new_item_id=new_item_id)

    def refresh_from_bale(self):
        """Poll both configured bots off the UI thread, then refresh saved rows."""
        if not self.is_open():
            return False
        if self.read_only_preview:
            self.status_label.configure(text="این پیش‌نمایش به ربات زنده متصل نیست.")
            return False
        sync = getattr(self.service, "sync_updates", None)
        if not callable(sync):
            self.status_label.configure(text="دریافت مستقیم از ربات‌ها در این نسخه در دسترس نیست.")
            return False
        if not self._refresh_guard.acquire(False):
            return False
        try:
            self.sync_button.configure(state="disabled")
            self.status_label.configure(text="در حال دریافت پیام‌های تازه از ربات‌های بله…")
        except tk.TclError:
            self._refresh_guard.release()
            return False

        def worker():
            sync_result = None
            sync_error = ""
            rows = None
            rows_error = ""
            try:
                sync_result = dict(sync() or {})
            except Exception as exc:
                sync_error = " ".join(str(exc or type(exc).__name__).split())[:500]
            try:
                rows = self.service.list_operator_inbox(status="all", limit=500) or []
            except Exception as exc:
                rows_error = " ".join(str(exc or type(exc).__name__).split())[:300]

            def finish():
                try:
                    if not self.is_open():
                        return
                    if rows is not None:
                        self._apply_rows(rows)
                    if rows_error:
                        self.status_label.configure(
                            text="دریافت انجام شد، اما خواندن صندوق ناموفق بود: {}".format(rows_error[:140])
                        )
                        messagebox.showwarning(
                            "صندوق پیام‌های بله", "پیام‌ها دریافت شدند اما خواندن صندوق با خطا روبه‌رو شد.\n{}".format(rows_error[:500]),
                            parent=self.window,
                        )
                        return
                    if sync_error:
                        self.status_label.configure(text="دریافت پیام تازه ناموفق بود؛ پیام‌های ذخیره‌شده نمایش داده شدند.")
                        messagebox.showwarning(
                            "دریافت پیام‌های بله", "ارتباط با ربات‌ها کامل نشد. پیام‌های قبلاً ذخیره‌شده همچنان در صندوق هستند.\n{}".format(sync_error[:600]),
                            parent=self.window,
                        )
                        return
                    errors = dict((sync_result or {}).get("errors") or {})
                    if errors:
                        labels = {
                            "notification": "ربات اطلاع‌رسانی",
                            "customer_club": "ربات باشگاه مشتریان",
                        }
                        lines = ["دریافت پیام‌ها از بعضی ربات‌ها انجام نشد:"]
                        for source, error in errors.items():
                            lines.append("{}: {}".format(labels.get(source, source), str(error)[:240]))
                        self.status_label.configure(text="دریافت بعضی ربات‌ها ناموفق بود؛ جزئیات نمایش داده شد.")
                        messagebox.showwarning("وضعیت دریافت پیام‌های بله", "\n".join(lines), parent=self.window)
                    else:
                        seen = int((sync_result or {}).get("updates_seen") or 0)
                        pending = sum(1 for row in rows or () if row.get("status") == "needs_reply")
                        self.status_label.configure(
                            text="دریافت انجام شد؛ پیام تازه: {} | نیازمند پاسخ: {}".format(
                                to_persian_digits(seen), to_persian_digits(pending))
                        )
                except tk.TclError:
                    pass
                finally:
                    try:
                        if self.is_open():
                            self.sync_button.configure(state=("disabled" if self.read_only_preview else "normal"))
                    except tk.TclError:
                        pass
                    try:
                        self._refresh_guard.release()
                    except RuntimeError:
                        pass

            try:
                self.window.after(0, finish)
            except tk.TclError:
                try:
                    self._refresh_guard.release()
                except RuntimeError:
                    pass

        threading.Thread(target=worker, daemon=True, name="RasmeBaleInboxSync").start()
        return True

    def _apply_rows(self, rows, new_item_id=None):
        if not self.is_open():
            return
        previous_id = self._selected_id
        rows = list(rows or ())
        self._rows = {str(row.get("id") or ""): row for row in rows if row.get("id")}
        existing = set(self.tree.get_children())
        wanted = set(self._rows)
        for iid in existing - wanted:
            self.tree.delete(iid)
        for row_index, row in enumerate(rows):
            iid = str(row.get("id") or "")
            if not iid:
                continue
            values = (
                self._format_received_at(row.get("received_at"), include_seconds=False) or "—",
                self._display_text(row.get("party_name") or "طرف حساب نامشخص"),
                self._display_text(row.get("document_no") or "—"),
                self._display_text(self._kind_text(row)),
                self._display_text(self._row_status_text(row)),
            )
            row_tag = "bale_odd" if row_index % 2 else "bale_even"
            if self.tree.exists(iid):
                self.tree.item(iid, values=values, tags=(row_tag,))
            else:
                self.tree.insert("", "end", iid=iid, values=values, tags=(row_tag,))
        # Put the most recent item at the top without rebuilding an existing
        # selection or erasing an operator's unsent draft reply.
        for index, row in enumerate(rows):
            iid = str(row.get("id") or "")
            if iid and self.tree.exists(iid):
                self.tree.move(iid, "", index)
        selected_row = self._rows.get(str(previous_id)) or {}
        preserve_reply = self._read_reply() if selected_row.get("status") in ("needs_reply", "replied") else ""
        target = new_item_id if new_item_id in self._rows and not preserve_reply else previous_id
        if not target or target not in self._rows:
            target = next((str(row.get("id")) for row in rows if row.get("status") == "needs_reply"), "")
        if not target and rows:
            target = str(rows[0].get("id") or "")
        if target and self.tree.exists(target):
            self.tree.selection_set(target)
            self.tree.focus(target)
            self._selected_id = target
            if target != previous_id or not preserve_reply or self._rows[target].get("status") not in ("needs_reply", "replied"):
                self._load_selected(
                    target,
                    preserve_reply=(target == previous_id and bool(preserve_reply)
                                    and self._rows[target].get("status") in ("needs_reply", "replied")),
                    preserve_message_scroll=(target == previous_id),
                )
        else:
            self._selected_id = ""
            self._set_message_text("")
            try:
                self.reply_box.configure(state="normal")
                self.reply_box.delete("1.0", "end")
                # Keep the draft area usable even before a row is selected;
                # sending remains guarded until a valid message is selected.
                self.reply_box.configure(state="normal")
                if hasattr(self, "reply_hint_label"):
                    self.reply_hint_label.configure(
                        text="برای پاسخ، ابتدا یک پیام نیازمند رسیدگی را انتخاب کنید."
                    )
            except tk.TclError:
                pass
            self.send_button.configure(state="disabled")
        pending = sum(1 for row in rows if row.get("status") == "needs_reply")
        self.status_label.configure(text="پیام‌های نیازمند پاسخ: {}".format(to_persian_digits(pending)))

    def _read_reply(self):
        try:
            return self.reply_box.get("1.0", "end-1c")
        except (tk.TclError, AttributeError):
            return ""

    def _set_message_text(self, text, preserve_scroll=False):
        # Keep the source in logical Unicode; preserve the viewport during the
        # periodic background refresh of the currently selected message.
        self._set_message_preview(str(text or ""), preserve_scroll=preserve_scroll)

    def _load_selected(self, item_id, preserve_reply=False, preserve_message_scroll=False):
        row = self._rows.get(str(item_id))
        try:
            self.reply_box.configure(state="normal")
        except tk.TclError:
            pass
        if not row:
            self._set_message_text("")
            self.reply_box.delete("1.0", "end")
            self._set_reply_box_state()
            self.send_button.configure(state="disabled")
            return
        meta = [
            "شخص: {}".format(self._display_text(row.get("party_name") or "طرف حساب نامشخص")),
            "ربات: {}".format(self._display_text(row.get("bot_source_label") or "ربات بله")),
            "شماره سند: {}".format(self._display_text(row.get("document_no") or "—")),
            "نوع پیام: {}".format(self._display_text(self._kind_text(row))),
            "زمان دریافت: {}".format(self._format_received_at(row.get("received_at"), include_seconds=True)),
            "وضعیت: {}".format(self._display_text(self._row_status_text(row))),
        ]
        text = "\n".join(meta) + "\n\nمتن پیام مشتری:\n" + self._display_text(row.get("message_text") or "")
        reply_history = row.get("reply_history") or []
        if reply_history:
            text += "\n\nسوابق پاسخ (فقط‌خواندنی):"
            for index, reply in enumerate(reply_history, 1):
                reply = dict(reply or {})
                stamp = self._format_received_at(reply.get("sent_at") or reply.get("created_at"), include_seconds=True)
                actor = self._display_text(reply.get("created_by") or "کاربر")
                state = {
                    "sent": "ارسال‌شده", "sending": "در حال ارسال", "failed": "ارسال ناموفق",
                }.get(str(reply.get("status") or ""), "ثبت‌شده")
                text += "\n\nپاسخ {} — {} — {} — {}:\n{}".format(
                    to_persian_digits(index), stamp, actor, state,
                    self._display_text(reply.get("reply_text") or ""),
                )
        elif row.get("status") == "replied" and row.get("reply_text"):
            text += "\n\nپاسخ ثبت‌شده (فقط‌خواندنی):\n" + self._display_text(row.get("reply_text"))
        if row.get("last_error"):
            text += "\n\nآخرین خطای ارسال پاسخ: " + self._display_text(row.get("last_error"))
        self._set_message_text(text, preserve_scroll=preserve_message_scroll)
        # Never put historical replies into the editable composer. This used to
        # make a one-character prior reply (for example "ی") look like a default.
        if not preserve_reply or row.get("status") not in ("needs_reply", "replied"):
            self.reply_box.configure(state="normal")
            self.reply_box.delete("1.0", "end")
        self._set_reply_box_state()
        if hasattr(self, "reply_hint_label"):
            if row.get("status") == "replied":
                hint = "این پیام قبلاً پاسخ داده شده است؛ برای پیگیری جدید می‌توانید پاسخ دیگری بنویسید. سوابق قبلی در جزئیات بالا محفوظ است."
            elif row.get("status") == "needs_reply":
                hint = "متن پاسخ را در کادر زیر بنویسید یا بچسبانید؛ پاسخ به همان ربات مبدأ ارسال می‌شود."
            else:
                hint = "این پیام در حال پردازش است یا وضعیت قابل پاسخ‌گویی ندارد."
            self.reply_hint_label.configure(text=hint)
        can_send = (not self.read_only_preview and row.get("status") in ("needs_reply", "replied"))
        self.send_button.configure(text=("ارسال پاسخ جدید" if row.get("status") == "replied" else "ارسال پاسخ"))
        self.send_button.configure(state=("normal" if can_send else "disabled"))

    def _on_select(self, _event=None):
        selection = self.tree.selection()
        if not selection:
            return
        item_id = str(selection[0])
        if item_id == self._selected_id:
            return
        self._selected_id = item_id
        self._load_selected(item_id)

    def send_reply(self):
        if self.read_only_preview:
            messagebox.showinfo(
                "صندوق پیام بله",
                "این پنجره در پیش‌نمایش توسعه‌ای فقط برای مشاهده است؛ برای پاسخ واقعی از اجرای زندهٔ ایزوله استفاده کنید.",
                parent=self.window,
            )
            return False
        item_id = self._selected_id
        row = self._rows.get(item_id)
        # Submit the editor's logical Unicode buffer, never the shaped preview image.
        message = to_persian_digits(
            strip_bidi_format_controls(normalize_persian_input_letters(self._read_reply()))
        ).strip()
        if not row or row.get("status") not in ("needs_reply", "replied"):
            messagebox.showinfo("صندوق پیام بله", "ابتدا یک پیام ورودی قابل پاسخ را انتخاب کنید.", parent=self.window)
            return
        if not message:
            messagebox.showwarning("پاسخ مشتری", "متن پاسخ را وارد کنید.", parent=self.window)
            return
        if len(message) > 4000:
            messagebox.showwarning("پاسخ مشتری", "متن پاسخ باید حداکثر ۴۰۰۰ نویسه باشد.", parent=self.window)
            return
        if not self._send_guard.acquire(False):
            return
        self.send_button.configure(state="disabled")
        self.status_label.configure(text="در حال ارسال پاسخ به بله…")

        def worker():
            error = ""
            result = None
            try:
                result = self.service.reply_operator_inbox(item_id, message, actor=self.actor_name)
            except Exception as exc:
                error = str(exc)
            def finish():
                try:
                    if error:
                        self.status_label.configure(text="ارسال پاسخ ناموفق بود؛ پیام در صف رسیدگی باقی ماند.")
                        messagebox.showerror("ارسال پاسخ به بله", error[:600], parent=self.window)
                        # Re-read the restored status so the operator can edit
                        # and retry without closing/reopening the inbox.
                        self.refresh()
                    else:
                        self.status_label.configure(text="پاسخ ارسال و سابقهٔ آن ثبت شد.")
                        try:
                            self.reply_box.configure(state="normal")
                            self.reply_box.delete("1.0", "end")
                        except tk.TclError:
                            pass
                        self.refresh()
                except tk.TclError:
                    pass
                finally:
                    try:
                        self._send_guard.release()
                    except RuntimeError:
                        pass
            try:
                self.window.after(0, finish)
            except tk.TclError:
                try:
                    self._send_guard.release()
                except RuntimeError:
                    pass

        threading.Thread(target=worker, daemon=True, name="RasmeBaleOperatorReply").start()

    def close(self):
        if self._closed:
            return
        self._closed = True
        for widget in (getattr(self, "message_box", None), getattr(self, "reply_box", None)):
            try:
                cancel = getattr(widget, "_rasme_bale_cancel_preview", None)
                if callable(cancel):
                    cancel()
                preview_job = getattr(widget, "_rasme_bale_preview_job", None)
                if isinstance(preview_job, dict) and preview_job.get("job") is not None:
                    widget.after_cancel(preview_job["job"])
                    preview_job["job"] = None
            except (tk.TclError, AttributeError):
                pass
        try:
            self.window.destroy()
        except tk.TclError:
            pass
        if callable(self.on_close):
            try:
                self.on_close(self)
            except Exception:
                pass
