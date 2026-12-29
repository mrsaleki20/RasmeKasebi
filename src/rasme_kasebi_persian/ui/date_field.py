"""ورودی تاریخ شمسی با تقویم یکپارچهٔ برنامه (دکمهٔ امروز و هایلایت تاریخ روز).

همهٔ ورودی‌های تاریخ برنامه باید از این ماژول یا مستقیم از JalaliCalendarPopup
استفاده کنند تا کاربر همه‌جا همان تقویم را ببیند.
"""
import tkinter as tk
from tkinter import ttk

from rasme_kasebi_persian.ui.jalali_date_picker import JalaliCalendarPopup
from rasme_kasebi_persian.ui.kodkhoda_layout import build_rtl_caption_button, theme_colors


def attach_jalali_calendar(entry, font_family="Vazirmatn", theme_name="ذغالی و طلایی"):
    """با کلیک روی خود کادر (یا کلید F4) تقویم باز می‌شود؛ تایپ دستی هم ممکن می‌ماند."""
    state = {"open": False}

    def selected(value):
        try:
            entry.delete(0, "end")
            entry.insert(0, value)
            entry.event_generate("<<DateSelected>>")
            entry.event_generate("<KeyRelease>")
        except tk.TclError:
            pass

    def open_popup(_event=None):
        if state["open"]:
            return
        state["open"] = True
        popup = JalaliCalendarPopup(entry, entry.get(), on_select=selected,
                                    font_family=font_family, theme_name=theme_name)

        def closed(event):
            if event.widget is popup.window:
                state["open"] = False
        popup.window.bind("<Destroy>", closed, add="+")

    entry.bind("<Button-1>", lambda _e: entry.after_idle(open_popup), add="+")
    entry.bind("<F4>", open_popup, add="+")
    entry._open_calendar = open_popup
    return open_popup


def build_jalali_date_input(parent, variable, font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                            width=13, clearable=False, bg=None):
    """کادر تاریخ همراه با دکمهٔ «تقویم» (و اگه لازم شد «پاک»)؛ قاب برگردانده می‌شود."""
    colors = theme_colors(theme_name)
    holder = tk.Frame(parent, bg=bg or colors["background"])
    entry = ttk.Entry(holder, textvariable=variable, width=width, justify="right", font=(font_family, 10))
    entry.pack(side="right", ipady=2)
    open_popup = attach_jalali_calendar(entry, font_family, theme_name)
    build_rtl_caption_button(holder, "انتخاب", open_popup, font_family, 8,
                             bg=colors["accent"]).pack(side="right", padx=(0, 4))
    if clearable:
        build_rtl_caption_button(holder, "پاک", lambda: variable.set(""), font_family, 8,
                                 bg="#6B7280", hover_bg="#7B8492", active_bg="#4B5563").pack(side="right", padx=(0, 4))
    holder.entry = entry
    return holder
