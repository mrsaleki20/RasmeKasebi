"""تقویم انتخاب تاریخ شمسی با انتخاب مستقل ماه/سال و نشانگر روز جاری."""
import tkinter as tk
from tkinter import ttk
from datetime import date

from rasme_kasebi_persian.core.jalali import (
    JALALI_MONTHS_FA, gregorian_to_jalali, jalali_month_length,
    jalali_to_gregorian, to_persian_digits,
)
from rasme_kasebi_persian.ui.kodkhoda_layout import configure_rtl_combobox
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen


class JalaliCalendarPopup(object):
    WEEKDAYS = ("شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه")

    def __init__(self, parent, value="", on_select=None, font_family="Vazirmatn", theme_name="ذغالی و طلایی"):
        from rasme_kasebi_persian.ui.kodkhoda_layout import theme_colors

        self.parent = parent
        self.on_select = on_select
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        today = gregorian_to_jalali(date.today())
        self.today = today
        self.today_highlight = "#F59E0B"
        self.selected = self._parse(value) or today
        self.year = self.selected[0]
        self.month = self.selected[1]
        self.window = tk.Toplevel(parent)
        # Construct and measure the complete popup while hidden. On slower Windows
        # machines this avoids showing the calendar frame/button-by-button as it is
        # first laid out and resized.
        self.window.withdraw()
        self.window.title("انتخاب تاریخ شمسی")
        self.window.configure(bg=self.colors["surface"])
        self.window.transient(parent.winfo_toplevel())
        self.window.resizable(False, False)
        self._build()
        self.window.update_idletasks()
        fit_toplevel_to_screen(
            self.window, self.window.winfo_reqwidth(), self.window.winfo_reqheight(),
            min_width=320, min_height=360, margin_x=24, margin_y=60, resizable=False,
        )
        self.window.update_idletasks()
        self.window.deiconify()
        try:
            self.window.lift()
        except tk.TclError:
            pass
        self.window.grab_set()

    @staticmethod
    def _parse(value):
        from rasme_shared_core.persian_text import to_standard_digits
        raw = to_standard_digits(str(value or "")).replace("-", "/").strip()
        parts = raw.split("/")
        if len(parts) != 3:
            return None
        try:
            y, m, d = (int(item) for item in parts)
            if 1 <= m <= 12 and 1 <= d <= jalali_month_length(y, m):
                return y, m, d
        except (ValueError, TypeError):
            return None
        return None

    def _button(self, parent, text, command, bg=None, fg=None, width=4):
        return tk.Button(parent, text=text, command=command, width=width,
                         font=(self.font_family, 8, "bold"),
                         bg=bg or self.colors["surface"], fg=fg or self.colors["text"],
                         activebackground=self.colors["accent"], activeforeground="#FFFFFF",
                         relief="solid", bd=1, cursor="hand2", padx=4, pady=3)

    def _build(self):
        header = tk.Frame(self.window, bg=self.colors["surface"])
        header.pack(fill="x", padx=8, pady=8)
        tk.Label(header, text="ماه", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 8, "bold")).pack(side="right", padx=(5, 1))
        self.month_var = tk.StringVar(value=JALALI_MONTHS_FA[self.month - 1])
        month = ttk.Combobox(header, textvariable=self.month_var, values=JALALI_MONTHS_FA,
                             state="readonly", width=13, justify="right", font=(self.font_family, 9))
        month.pack(side="right", padx=3)
        self.month_combo = month
        configure_rtl_combobox(month, self.font_family, 9, self.theme_name, self.colors)
        tk.Label(header, text="سال", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 8, "bold")).pack(side="right", padx=(5, 1))
        years = list(range(min(1300, self.year), max(1500, self.year) + 1))
        self.year_var = tk.StringVar(value=to_persian_digits(str(self.year)))
        year_labels = [to_persian_digits(str(y)) for y in years]
        self.year_map = dict(zip(year_labels, years))
        year = ttk.Combobox(header, textvariable=self.year_var, values=year_labels,
                            state="readonly", width=7, justify="center", font=(self.font_family, 9))
        year.pack(side="right", padx=3)
        self.year_combo = year
        configure_rtl_combobox(year, self.font_family, 9, self.theme_name, self.colors)
        self.today_button = self._button(header, "امروز", self._go_today,
                                          bg=self.colors["accent_soft"], width=6)
        self.today_button.pack(side="left", padx=3)
        month.bind("<<ComboboxSelected>>", self._on_month_year_changed)
        year.bind("<<ComboboxSelected>>", self._on_month_year_changed)

        nav = tk.Frame(self.window, bg=self.colors["surface"])
        nav.pack(fill="x", padx=8, pady=(0, 5))
        self._button(nav, "ماه قبل", self._previous_month, width=8).pack(side="right")
        self.title_label = tk.Label(nav, text="", bg=self.colors["surface"], fg=self.colors["navy"],
                                    font=(self.font_family, 10, "bold"))
        self.title_label.pack(side="right", expand=True)
        self._button(nav, "ماه بعد", self._next_month, width=8).pack(side="left")

        self.grid = tk.Frame(self.window, bg=self.colors["surface"])
        self.grid.pack(padx=8, pady=4)
        for col, title in enumerate(self.WEEKDAYS):
            # Tk grid columns run from left to right. Reverse the visual
            # column index so Saturday is the rightmost day in the Jalali
            # week and Friday is the leftmost day in the calendar.
            visual_column = 6 - col
            tk.Label(self.grid, text=title, width=6, bg=self.colors["accent_soft"],
                     fg=self.colors["navy"], font=(self.font_family, 7, "bold"),
                     relief="solid", bd=1, pady=4).grid(row=0, column=visual_column, sticky="nsew", padx=1, pady=1)
        self.day_buttons = []
        for row in range(1, 7):
            for col in range(7):
                button = tk.Button(self.grid, text="", width=6, height=2,
                                   font=(self.font_family, 8), relief="solid", bd=1,
                                   padx=4, pady=3, anchor="center", justify="center",
                                   cursor="hand2", command=lambda b=None: self._activate_day_button(b))
                # Geometry/font/command are set once. Monthly redraws update only
                # date text, enabled state and colors, reducing Tk widget churn.
                button._rasme_preserve_ui_standard = True
                button._jalali_day = 0
                button._jalali_calendar_owner = self
                button.configure(command=lambda b=button: self._activate_day_button(b))
                button.grid(row=row, column=6 - col, sticky="nsew", padx=1, pady=1)
                self.day_buttons.append(button)

        footer = tk.Frame(self.window, bg=self.colors["surface"])
        footer.pack(fill="x", padx=8, pady=8)
        tk.Label(footer, text="روز جاری با رنگ نارنجی مشخص شده است.",
                 bg=self.colors["surface"], fg=self.colors["muted"],
                 font=(self.font_family, 7)).pack(side="right")
        self._button(footer, "بستن", self.window.destroy, width=7).pack(side="left")
        self._render()

    def _on_month_year_changed(self, _event=None):
        month_name = self.month_var.get()
        if month_name in JALALI_MONTHS_FA:
            self.month = JALALI_MONTHS_FA.index(month_name) + 1
        self.year = self.year_map.get(self.year_var.get(), self.year)
        last = jalali_month_length(self.year, self.month)
        self.selected = (self.year, self.month, min(self.selected[2], last))
        self._render()

    def _go_today(self):
        self.year, self.month, day = self.today
        self.selected = self.today
        self.month_var.set(JALALI_MONTHS_FA[self.month - 1])
        self.year_var.set(to_persian_digits(str(self.year)))
        self._render()

    def _previous_month(self):
        self.month -= 1
        if self.month < 1:
            self.month, self.year = 12, self.year - 1
        self._sync_month_year()

    def _next_month(self):
        self.month += 1
        if self.month > 12:
            self.month, self.year = 1, self.year + 1
        self._sync_month_year()

    def _sync_month_year(self):
        self.month_var.set(JALALI_MONTHS_FA[self.month - 1])
        self.year_var.set(to_persian_digits(str(self.year)))
        last = jalali_month_length(self.year, self.month)
        self.selected = (self.year, self.month, min(self.selected[2], last))
        self._render()

    def _render(self):
        self.title_label.configure(text="{} {}".format(JALALI_MONTHS_FA[self.month - 1], to_persian_digits(str(self.year))))
        first = jalali_to_gregorian(self.year, self.month, 1)
        offset = (first.weekday() + 2) % 7  # Jalali week starts on Saturday.
        count = jalali_month_length(self.year, self.month)
        for index, button in enumerate(self.day_buttons):
            day = index - offset + 1
            if not 1 <= day <= count:
                button._jalali_day = 0
                button.configure(text="", state="disabled",
                                 bg=self.colors["surface"], fg=self.colors["muted"])
                continue
            button._jalali_day = day
            today_day = (self.year, self.month, day) == self.today
            selected_day = (self.year, self.month, day) == self.selected
            bg = self.today_highlight if today_day else (self.colors["accent"] if selected_day else self.colors["input"])
            fg = "#17212B" if today_day else ("#FFFFFF" if selected_day else self.colors["text"])
            button.configure(text=to_persian_digits(str(day)), state="normal", bg=bg, fg=fg,
                             activebackground=self.colors["accent"], activeforeground="#FFFFFF")

    @staticmethod
    def _activate_day_button(button):
        """Activate a valid calendar date without allocating a new command each render."""
        if button is None:
            return
        try:
            day = int(getattr(button, "_jalali_day", 0) or 0)
        except (TypeError, ValueError):
            day = 0
        owner = getattr(button, "_jalali_calendar_owner", None)
        if day and owner is not None:
            owner._select(day)

    def _select(self, day):
        value = "{:04d}/{:02d}/{:02d}".format(self.year, self.month, day)
        if self.on_select:
            self.on_select(to_persian_digits(value))
        self.window.destroy()
