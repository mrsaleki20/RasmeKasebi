"""نمایش ساختاریافتهٔ فعالیت‌ها؛ همان الگوی پنل «آخرین فعالیت‌ها» در داشبورد.

هر ردیف: عنوان پررنگ رویداد، زیر آن جفت‌های «برچسب و مقدار» با رنگ‌بندی،
ساعت یا تاریخ در سمت چپ، نوار رنگی کناری و نشانهٔ مخصوص نوع فعالیت در سمت راست.
هر متن در برچسب جداگانه نمایش داده می‌شود تا شماره‌های لاتین هرگز وسط جملهٔ فارسی
قرار نگیرند.
"""
import tkinter as tk
from tkinter import ttk

from rasme_kasebi_persian.ui.kodkhoda_layout import theme_colors
from rasme_shared_core.persian_text import normalize_persian_display

TONE_FALLBACKS = {"success": "#16A34A", "danger": "#DC2626", "warning": "#D97706", "info": "#2563EB"}


def _tone_color(colors, tone):
    if tone in ("success", "danger", "warning", "info"):
        return colors.get(tone) or TONE_FALLBACKS[tone]
    return colors.get("accent", "#285FA8")


def _has_persian(value):
    return any("\u0600" <= char <= "\u06ff" for char in str(value))


def build_activity_row(parent, item, font_family, theme_name):
    """item = dict(title, time, tone, fields=[(label, value, tone), ...]) → قاب یک ردیف."""
    colors = theme_colors(theme_name)
    tone_color = _tone_color(colors, item.get("tone"))
    row = tk.Frame(parent, bg=colors["surface"], highlightthickness=0)
    row.pack(fill="x")
    icon = tk.Canvas(row, width=26, height=26, bg=colors["surface"], highlightthickness=0)
    icon.create_oval(3, 3, 23, 23, outline=tone_color, width=2)
    icon.create_oval(10, 10, 16, 16, fill=tone_color, outline=tone_color)
    icon.pack(side="right", padx=(6, 8), pady=6)
    tk.Label(row, text=normalize_persian_display(item.get("time") or ""), font=(font_family, 8),
             bg=colors["surface"], fg=colors["muted"], width=14, anchor="center").pack(side="left", padx=4)
    tk.Frame(row, bg=tone_color, width=4).pack(side="left", fill="y", pady=2)
    content = tk.Frame(row, bg=colors["surface"])
    content.pack(side="right", fill="x", expand=True, padx=6, pady=4)
    tk.Label(content, text=normalize_persian_display(item.get("title") or ""), font=(font_family, 9, "bold"),
             bg=colors["surface"], fg=colors["text"], anchor="e", justify="right").pack(fill="x")
    meta = tk.Frame(content, bg=colors["surface"])
    meta.pack(fill="x")
    for label, value, tone in tuple(item.get("fields") or ()):
        group = tk.Frame(meta, bg=colors["surface"])
        group.pack(side="right", padx=(0, 10))
        tk.Label(group, text=normalize_persian_display(label), font=(font_family, 8), bg=colors["surface"],
                 fg=colors["muted"], anchor="e").pack(side="right", padx=(3, 0))
        text = str(value or "")
        persian = _has_persian(text) or not text.strip()
        value_color = colors["text"] if tone in (None, "", "normal") else _tone_color(colors, tone)
        tk.Label(group, text=normalize_persian_display(text) if persian else text, font=(font_family, 8),
                 bg=colors["surface"], fg=value_color, anchor="e" if persian else "w").pack(side="right")
    tk.Frame(parent, bg=colors["border"], height=1).pack(fill="x")
    return row


def build_activity_feed(parent, items, font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                        empty_text="موردی برای نمایش پیدا نشد.", max_rows=300,
                        render_batch_size=None):
    """فهرست قابل پیمایش فعالیت‌ها؛ نمایش تدریجی اختیاری برای جلوگیری از قفل رابط."""
    colors = theme_colors(theme_name)
    outer = tk.Frame(parent, bg=colors["surface"], highlightthickness=1, highlightbackground=colors["border"])
    canvas = tk.Canvas(outer, bg=colors["surface"], highlightthickness=0, height=240)
    scrollbar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
    inner = tk.Frame(canvas, bg=colors["surface"])
    window_id = canvas.create_window((0, 0), window=inner, anchor="nw")
    inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window_id, width=event.width))
    canvas.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)

    def _wheel(event):
        canvas.yview_scroll(int(-1 * (event.delta / 120)) if event.delta else 0, "units")
    canvas.bind("<MouseWheel>", _wheel)
    inner.bind("<MouseWheel>", _wheel)
    shown = list(items or ())[:max_rows]
    if not shown:
        tk.Label(inner, text=empty_text, font=(font_family, 9), bg=colors["surface"], fg=colors["muted"],
                 anchor="e").pack(fill="x", padx=10, pady=10)
    elif render_batch_size and int(render_batch_size) > 0:
        # Creating hundreds of nested Tk widgets in one callback can freeze
        # older Windows/Tk builds. Paint small batches and yield to the event loop.
        cursor = {"index": 0}
        batch_size = max(1, int(render_batch_size))
        def render_next_batch():
            try:
                if not outer.winfo_exists():
                    return
            except tk.TclError:
                return
            end = min(len(shown), cursor["index"] + batch_size)
            for item in shown[cursor["index"]:end]:
                build_activity_row(inner, item, font_family, theme_name)
            cursor["index"] = end
            if end < len(shown):
                try:
                    outer._activity_render_job = outer.after(1, render_next_batch)
                except tk.TclError:
                    return
            else:
                outer._activity_render_job = None
        outer._activity_render_job = outer.after_idle(render_next_batch)
    else:
        for item in shown:
            build_activity_row(inner, item, font_family, theme_name)
    outer.canvas = canvas
    outer.inner = inner
    return outer
