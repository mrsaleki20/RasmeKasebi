"""Persistent, scrollable and fully RTL print settings page."""
import tkinter as tk
from tkinter import ttk, messagebox

from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, build_kodkhoda_header, build_rtl_field_caption,
)
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_kasebi_persian.ui.audit_helpers import record_ui_audit
from rasme_kasebi_persian.ui.print_preferences import (
    DEFAULT_PRINT_SETTINGS, DOCUMENT_NOTE_TYPES, get_print_settings, save_print_settings,
)


class PrintSettingsFrame(object):
    def __init__(self, parent, font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                 permissions=()):
        self.parent = parent
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.permissions = set(permissions or ())
        self.can_edit = "settings.manage" in self.permissions
        self.settings = get_print_settings()
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self.note_widgets = {}
        self.section_number_widgets = []
        self.section_title_widgets = []
        self._build()

    def _build(self):
        c = self.colors
        build_kodkhoda_header(self.frame, "تنظیمات چاپ", self.font_family,
                              self.theme_name, height=54)

        # Scrollable content, with scrollbar on the left in the RTL layout.
        content_host = tk.Frame(self.frame, bg=c["background"])
        content_host.pack(fill="both", expand=True, padx=14, pady=(8, 0))
        self.canvas = tk.Canvas(content_host, bg=c["background"], highlightthickness=0, borderwidth=0)
        self.scrollbar = ttk.Scrollbar(content_host, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side="left", fill="y")
        self.canvas.pack(side="right", fill="both", expand=True)

        self.outer = tk.Frame(self.canvas, bg=c["surface"], highlightbackground=c["border"], highlightthickness=1)
        self.canvas_window = self.canvas.create_window((0, 0), window=self.outer, anchor="ne")
        self.outer.bind("<Configure>", self._update_scroll_region)
        self.canvas.bind("<Configure>", self._fit_content_width)

        self._wheel_tag = "PrintSettingsWheel{}".format(id(self))
        self.canvas.bind_class(self._wheel_tag, "<MouseWheel>", self._on_mousewheel)
        self.canvas.bind_class(self._wheel_tag, "<Button-4>", self._on_mousewheel)
        self.canvas.bind_class(self._wheel_tag, "<Button-5>", self._on_mousewheel)

        tk.Label(self.outer,
                 text=("با ذخیرهٔ اندازهٔ A5، اندازهٔ صفحه، حاشیه‌ها و چیدمان فاکتورها و گزارش‌های قابل چاپ با A5 هماهنگ می‌شود؛ "
                       "چاپ لیبل روی برگه نیز از همین انتخاب پیروی می‌کند. برای جلوگیری از برش، اندازهٔ کاغذ در پنجرهٔ چاپگر را هم مطابق این گزینه بگذارید."),
                 font=(self.font_family, 9), bg=c["surface"], fg=c["muted"],
                 anchor="e", justify="right", wraplength=1000).pack(fill="x", padx=18, pady=(16, 10))

        self.paper_var = tk.StringVar(value=self.settings["paper_size"])
        self.orientation_var = tk.StringVar(value=self.settings["orientation"])
        self.margin_var = tk.StringVar(value=self.settings["margins"])
        self.fit_var = tk.BooleanVar(value=self.settings["fit_short_documents"])
        self.company_logo_var = tk.BooleanVar(value=self.settings["show_company_logo"])

        self._section_title(self.outer, "۱", "اندازه و جهت کاغذ")
        row = tk.Frame(self.outer, bg=c["surface"])
        row.pack(fill="x", padx=18, pady=5)
        row.grid_columnconfigure(0, weight=1)
        self._grid_label(row, "اندازهٔ پیش‌فرض کاغذ", 3)
        self.paper_combo = ttk.Combobox(row, textvariable=self.paper_var, values=("A4", "A5"),
                                        state="readonly", width=12, justify="center")
        self.paper_combo.grid(row=0, column=2, sticky="e", padx=(8, 22))
        self._grid_label(row, "جهت صفحه", 1)
        self.orientation_combo = ttk.Combobox(
            row, textvariable=self.orientation_var,
            values=("خودکار بر اساس نوع سند", "عمودی", "افقی"),
            state="readonly", width=24, justify="right",
        )
        self._orientation_values = {
            "auto": "خودکار بر اساس نوع سند", "portrait": "عمودی", "landscape": "افقی",
        }
        self._orientation_reverse = {v: k for k, v in self._orientation_values.items()}
        self.orientation_combo.set(self._orientation_values.get(self.settings["orientation"], self._orientation_values["auto"]))
        self.orientation_combo.grid(row=0, column=0, sticky="e", padx=8)

        self._section_title(self.outer, "۲", "حاشیه و اندازهٔ محتوا")
        row2 = tk.Frame(self.outer, bg=c["surface"])
        row2.pack(fill="x", padx=18, pady=5)
        row2.grid_columnconfigure(0, weight=1)
        self._grid_label(row2, "حاشیه‌های صفحه", 3)
        self.margin_combo = ttk.Combobox(row2, textvariable=self.margin_var,
                                         values=("معمولی", "فشرده"), state="readonly", width=15, justify="right")
        self._margin_values = {"normal": "معمولی", "compact": "فشرده"}
        self._margin_reverse = {v: k for k, v in self._margin_values.items()}
        self.margin_combo.set(self._margin_values.get(self.settings["margins"], "معمولی"))
        self.margin_combo.grid(row=0, column=2, sticky="e", padx=8)
        self.fit_check = self._add_rtl_checkbox(
            self.outer,
            "اسناد کوتاه به‌صورت هوشمند در یک صفحه جا داده شوند؛ بدون کوچک‌کردن بیش از حد نوشته‌ها",
            self.fit_var,
        )
        self.fit_check.pack(fill="x", padx=18, pady=(7, 2), anchor="e")

        self._section_title(self.outer, "۳", "اجزای ثابت سربرگ و پانوشت")
        brand_row = tk.Frame(self.outer, bg=c["surface"])
        brand_row.pack(fill="x", padx=18, pady=(4, 3))
        self.company_check = self._add_rtl_checkbox(
            brand_row, "نمایش نشان گروه تجاری الماس در سربرگ", self.company_logo_var)
        self.company_check.pack(fill="x", anchor="e")
        tk.Label(
            self.outer,
            text="نشان رسم کاسبی و پانوشت رسمی محصول همیشه در همهٔ فاکتورها و گزارش‌ها چاپ می‌شوند و قابل حذف نیستند.",
            font=(self.font_family, 8), bg=c["surface"], fg=c["muted"], anchor="e", justify="right",
            wraplength=1000,
        ).pack(fill="x", padx=40, pady=(0, 6))

        self._section_title(self.outer, "۴", "متن دلخواه چاپ برای هر سند")
        tk.Label(
            self.outer,
            text="برای هر نوع فاکتور یا گزارش، متن جداگانه وارد کنید. متن فقط در همان نوع سند چاپ می‌شود؛ خالی گذاشتن کادر یعنی هیچ متن اضافه‌ای چاپ نشود.",
            font=(self.font_family, 8), bg=c["surface"], fg=c["muted"], anchor="e", justify="right",
            wraplength=1000,
        ).pack(fill="x", padx=18, pady=(0, 8))

        notes = self.settings.get("document_notes") or {}
        for key, label in DOCUMENT_NOTE_TYPES.items():
            self._add_note_editor(key, label, notes.get(key, ""))

        # Fixed bottom action bar: it never scrolls away with the form.
        self.action_bar = tk.Frame(self.frame, bg=c["surface"], highlightbackground=c["border"], highlightthickness=1)
        self.action_bar.pack(side="bottom", fill="x", padx=14, pady=(5, 10))
        if self.can_edit:
            self.save_button = tk.Button(
                self.action_bar, text="ثبت و ذخیره تغییرات", command=self.save,
                font=(self.font_family, 9, "bold"), bg=c["accent"], fg="#FFFFFF",
                activebackground=c["navy"], activeforeground="#FFFFFF", relief="flat",
                padx=24, pady=8,
            )
            self.save_button.pack(side="right", padx=(10, 18), pady=8)
            self.reset_button = tk.Button(
                self.action_bar, text="بازگردانی پیش‌فرض", command=self.reset,
                font=(self.font_family, 8), padx=14, pady=7,
            )
            self.reset_button.pack(side="right", padx=5, pady=8)
        else:
            tk.Label(self.action_bar, text="برای ثبت تغییرات، مجوز مدیریت تنظیمات لازم است.",
                     font=(self.font_family, 8), bg=c["surface"], fg=c["muted"],
                     anchor="e").pack(side="right", padx=18, pady=10)
            self._set_controls_enabled(False)

        self._apply_wheel_tag(self.outer)
        self._apply_wheel_tag(self.canvas)

    def _section_title(self, parent, number, title):
        c = self.colors
        row = tk.Frame(parent, bg=c["surface"])
        row.pack(fill="x", padx=18, pady=(13, 3))
        number_label = tk.Label(row, text=number, font=(self.font_family, 9, "bold"),
                                bg=c["accent_soft"], fg=c["navy"], width=3, anchor="center")
        number_label.pack(side="right", padx=(0, 7), anchor="e")
        title_label = tk.Label(row, text=title, font=(self.font_family, 10, "bold"),
                               bg=c["surface"], fg=c["navy"], anchor="e", justify="right")
        title_label.pack(side="right", fill="x", expand=True, anchor="e")
        self.section_number_widgets.append(number_label)
        self.section_title_widgets.append(title_label)

    def _grid_label(self, parent, text, column):
        tk.Label(parent, text=text, font=(self.font_family, 9), bg=self.colors["surface"],
                 fg=self.colors["text"], anchor="e", justify="right").grid(
                     row=0, column=column, sticky="e", padx=5)

    def _add_rtl_checkbox(self, parent, text, variable):
        row, check, label = build_rtl_checkbox(
            parent, text, variable, self.font_family, bg=self.colors["surface"],
            fg=self.colors["text"], selectcolor=self.colors["accent_soft"],
            font_size=9, padx=4,
        )
        row.rtl_check = check
        row.rtl_label = label
        return row

    def _add_note_editor(self, key, label, value):
        c = self.colors
        block = tk.Frame(self.outer, bg=c["surface"])
        block.pack(fill="x", padx=24, pady=4)
        build_rtl_field_caption(
            block, label, self.font_family, 9, c["surface"], c["text"], bold=True,
        ).pack(fill="x", pady=(2, 3), anchor="e")
        editor = tk.Text(block, height=2, wrap="word", font=(self.font_family, 9),
                         bg="#FFFFFF", fg="#17212B", relief="solid", bd=1,
                         padx=7, pady=5, undo=True)
        editor.tag_configure("rtl", justify="right")
        if value:
            editor.insert("1.0", value, "rtl")
        # Tk Text has no widget-wide justify option. Reapply the RTL tag after
        # edits/paste so newly entered text remains right-aligned as well.
        editor.tag_add("rtl", "1.0", "end")
        editor.bind("<KeyRelease>", lambda _event, w=editor: w.tag_add("rtl", "1.0", "end"), add="+")
        editor.bind("<<Paste>>", lambda _event, w=editor: w.after_idle(lambda: w.tag_add("rtl", "1.0", "end")), add="+")
        editor.pack(fill="x", expand=True)
        self.note_widgets[key] = editor

    def _fit_content_width(self, event):
        width = max(300, event.width - 4)
        self.canvas.itemconfigure(self.canvas_window, width=width)
        self.canvas.coords(self.canvas_window, event.width - 2, 0)

    def _update_scroll_region(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_mousewheel(self, event):
        if getattr(event, "num", None) == 4:
            delta = -1
        elif getattr(event, "num", None) == 5:
            delta = 1
        else:
            delta = -1 if getattr(event, "delta", 0) > 0 else 1
        self.canvas.yview_scroll(delta * 3, "units")
        return "break"

    def _apply_wheel_tag(self, widget):
        tags = widget.bindtags()
        if self._wheel_tag not in tags:
            widget.bindtags((self._wheel_tag,) + tags)
        for child in widget.winfo_children():
            self._apply_wheel_tag(child)

    def _set_controls_enabled(self, enabled):
        state = "normal" if enabled else "disabled"
        for widget in (self.paper_combo, self.orientation_combo, self.margin_combo,
                       self.fit_check, self.company_check):
            self._set_interactive_descendants(widget, state)
        for editor in self.note_widgets.values():
            editor.configure(state=state)

    def _set_interactive_descendants(self, widget, state):
        if isinstance(widget, (tk.Checkbutton, ttk.Combobox, tk.Text)):
            widget.configure(state=state)
        for child in widget.winfo_children():
            self._set_interactive_descendants(child, state)

    def _values(self):
        notes = {}
        for key, editor in self.note_widgets.items():
            notes[key] = editor.get("1.0", "end-1c").strip()
        return {
            "paper_size": self.paper_var.get(),
            "orientation": self._orientation_reverse.get(self.orientation_combo.get(), "auto"),
            "margins": self._margin_reverse.get(self.margin_combo.get(), "normal"),
            "fit_short_documents": bool(self.fit_var.get()),
            "show_company_logo": bool(self.company_logo_var.get()),
            "document_notes": notes,
        }

    def save(self):
        if not self.can_edit:
            return
        try:
            values = self._values()
            self.settings = save_print_settings(values)
            record_ui_audit(self.frame, "تنظیمات چاپ", "ذخیره تنظیمات چاپ", "تنظیمات", "print_settings",
                            {"paper_size": values.get("paper_size"),
                             "orientation": values.get("orientation"),
                             "margins": values.get("margins"),
                             "fit_short_documents": bool(values.get("fit_short_documents")),
                             "show_company_logo": bool(values.get("show_company_logo")),
                             "custom_note_count": len([v for v in (values.get("document_notes") or {}).values() if v])})
            messagebox.showinfo("تنظیمات چاپ", "همهٔ تغییرات ذخیره شد و از چاپ بعدی اعمال می‌شود.", parent=self.frame)
        except Exception as exc:
            record_ui_audit(self.frame, "تنظیمات چاپ", "ذخیره تنظیمات چاپ", "تنظیمات", "print_settings",
                            {"error_type": exc.__class__.__name__}, "ناموفق: " + exc.__class__.__name__)
            messagebox.showerror("تنظیمات چاپ", "ذخیره تغییرات انجام نشد.\n{}".format(exc), parent=self.frame)

    def reset(self):
        if not self.can_edit:
            return
        values = dict(DEFAULT_PRINT_SETTINGS)
        self.paper_var.set(values["paper_size"])
        self.orientation_combo.set(self._orientation_values[values["orientation"]])
        self.margin_combo.set(self._margin_values[values["margins"]])
        self.fit_var.set(values["fit_short_documents"])
        self.company_logo_var.set(values["show_company_logo"])
        for key, editor in self.note_widgets.items():
            editor.delete("1.0", "end")
            default_text = values["document_notes"].get(key, "")
            if default_text:
                editor.insert("1.0", default_text, "rtl")
        try:
            self.settings = save_print_settings(values)
            record_ui_audit(self.frame, "تنظیمات چاپ", "بازنشانی تنظیمات چاپ", "تنظیمات", "print_settings",
                            {"paper_size": values.get("paper_size"), "orientation": values.get("orientation"),
                             "margins": values.get("margins")})
            messagebox.showinfo("تنظیمات چاپ", "تنظیمات پیش‌فرض بازیابی و ذخیره شد.", parent=self.frame)
        except Exception as exc:
            record_ui_audit(self.frame, "تنظیمات چاپ", "بازنشانی تنظیمات چاپ", "تنظیمات", "print_settings",
                            {"error_type": exc.__class__.__name__}, "ناموفق: " + exc.__class__.__name__)
            messagebox.showerror("تنظیمات چاپ", "بازیابی تنظیمات انجام نشد.\n{}".format(exc), parent=self.frame)
