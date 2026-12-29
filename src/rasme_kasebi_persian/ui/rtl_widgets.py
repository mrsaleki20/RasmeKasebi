"""Reusable RTL-safe controls shared by Persian screens."""
import tkinter as tk

from rasme_shared_core.persian_text import rtl_isolated_text_run
from rasme_kasebi_persian.ui.caption_punctuation import split_trailing_parenthetical


def build_rtl_checkbox(parent, text, variable, font_family="Vazirmatn", bg="#FFFFFF",
                       fg="#1F2937", selectcolor=None, command=None, font_size=9,
                       bold=False, padx=2, pady=1, wraplength=900, takefocus=True,
                       cursor="hand2", activebackground=None, activeforeground=None,
                       disabledforeground=None, isolate=True):
    """Create a checkbox whose indicator is at the far-right reading start.

    Returns ``(row, check, label)``. The checkbox indicator is a separate widget,
    so platform-specific Tk text/indicator ordering cannot reverse Persian layout.
    Clicking the label invokes the same checkbutton command.
    """
    row = tk.Frame(parent, bg=bg)
    check = tk.Checkbutton(
        row, text="", variable=variable, command=command,
        bg=bg, fg=fg, selectcolor=selectcolor or bg,
        activebackground=activebackground or bg,
        activeforeground=activeforeground or fg,
        disabledforeground=disabledforeground or fg,
        font=(font_family, font_size, "bold") if bold else (font_family, font_size),
        relief="flat", bd=0, highlightthickness=0, padx=2, width=2,
        anchor="e", takefocus=takefocus, cursor=cursor,
    )
    check.pack(side="right", anchor="e", padx=(2, 0), pady=pady)
    plain_text = str(text or "").replace("\u200f", "").replace("\u200e", "")
    title_part, note_part = split_trailing_parenthetical(plain_text.strip())
    if note_part is not None:
        # قاعدهٔ دفتر حق‌العمل: توضیح داخل پرانتز با خانه‌های جدا (عنوان، پرانتز،
        # توضیح، پرانتز) نمایش داده می‌شود، نه با یک برچسب تک‌متنی.
        from rasme_kasebi_persian.ui.kodkhoda_layout import build_rtl_field_caption
        label = build_rtl_field_caption(
            row, plain_text, font_family, font_size, bg, fg, bold=bold,
            ensure_colon=False, remove_colon=True,
        )
        label.pack(side="right", anchor="e", padx=(0, padx), pady=pady)
        for part in (label, label.label_widget, label.open_parenthesis_widget,
                     label.parenthetical_widget, label.close_parenthesis_widget):
            try:
                part.configure(cursor=cursor)
            except tk.TclError:
                pass
            part.bind("<Button-1>", lambda _event: check.invoke(), add="+")
    else:
        label = tk.Label(
            row, text=(rtl_isolated_text_run(str(text or "")) if isolate else str(text or "")), bg=bg, fg=fg,
            font=(font_family, font_size, "bold") if bold else (font_family, font_size),
            anchor="e", justify="right", wraplength=wraplength, cursor=cursor,
        )
        label.pack(side="right", fill="x", expand=True, padx=(0, padx), pady=pady)
        label.bind("<Button-1>", lambda _event: check.invoke())

    # Keep the logical label available through Checkbutton.cget("text") for
    # existing callers/tests while rendering it in the separate RTL label.
    # The native Tk Checkbutton intentionally has an empty visual text option
    # so the platform cannot move its indicator to the wrong side.
    _native_cget = check.cget
    _logical_text = str(text or "")
    def _rtl_compatible_cget(key):
        if str(key) == "text":
            return _logical_text
        return _native_cget(key)
    check.cget = _rtl_compatible_cget
    # The native Checkbutton is deliberately an indicator-only widget; its
    # human-readable caption lives in the separate RTL label above. Prevent the
    # global RTL tree normalizer from copying the logical caption back into the
    # native Tk widget (which can hide the indicator on classic Windows/Tk,
    # especially when the caption contains parenthetical text).
    check._rasme_rtl_text_locked = True
    # Report the composite row's vertical position for legacy layout callers;
    # the actual indicator remains a child positioned on the RTL reading edge.
    check.winfo_y = row.winfo_y

    row.rtl_check = check
    row.rtl_label = label
    check.rtl_container = row
    check.rtl_label = label
    return row, check, label
