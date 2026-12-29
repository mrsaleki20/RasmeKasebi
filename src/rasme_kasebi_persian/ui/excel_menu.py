"""One anchored, RTL-aware popup for available Excel export actions."""
import tkinter as tk

from rasme_kasebi_persian.ui.menu_positioning import place_toplevel_popup


def post_excel_export_menu(parent, button, font_family, options):
    """Show export actions beneath the Excel button using a custom popup.

    ``options`` is a sequence of (label, callback[, enabled]) tuples. A custom
    override-redirect Toplevel is used instead of the platform-native Tk menu:
    the latter can appear screen-centered on some Windows/Tk combinations even
    when posted with explicit coordinates.
    """
    previous = getattr(button, "_rasme_excel_menu", None)
    if previous is not None:
        try:
            if previous.winfo_exists():
                previous.destroy()
        except (tk.TclError, AttributeError):
            pass

    popup = tk.Toplevel(parent)
    popup.withdraw()
    popup.overrideredirect(True)
    try:
        popup.configure(bg="#9AAFC0")
    except tk.TclError:
        pass

    outer = tk.Frame(
        popup, bg="#9AAFC0", highlightthickness=1,
        highlightbackground="#9AAFC0", bd=0,
    )
    outer.pack(fill="both", expand=True)
    content = tk.Frame(outer, bg="#FFFFFF", bd=0)
    content.pack(fill="both", expand=True, padx=1, pady=1)

    rows = []
    labels = []
    normalized_options = []
    for option in options:
        label, callback = option[0], option[1]
        enabled = bool(option[2]) if len(option) > 2 else True
        normalized_options.append((str(label), callback, enabled))
        row = tk.Frame(
            content, bg="#FFFFFF", height=34, bd=0,
            highlightthickness=0, cursor=("hand2" if enabled else "arrow"),
        )
        row.pack(fill="x", expand=True)
        row.pack_propagate(False)
        text = tk.Label(
            row, text=str(label), anchor="e", justify="right",
            font=(font_family, 9), bg="#FFFFFF",
            fg=("#17365D" if enabled else "#9AA3AA"),
            padx=12, pady=5, cursor=("hand2" if enabled else "arrow"),
            takefocus=1 if enabled else 0,
        )
        text.pack(fill="both", expand=True)
        rows.append(row)
        labels.append(text)

        if enabled:
            def activate(_event=None, action=callback, owner=popup):
                close_popup(owner)
                action()
                return "break"
            row.bind("<ButtonRelease-1>", activate)
            text.bind("<ButtonRelease-1>", activate)
            text.bind("<Return>", activate)
            text.bind("<space>", activate)

            def on_enter(_event, r=row, lbl=text):
                r.configure(bg="#E8F1F8")
                lbl.configure(bg="#E8F1F8")

            def on_leave(_event, r=row, lbl=text):
                r.configure(bg="#FFFFFF")
                lbl.configure(bg="#FFFFFF")

            row.bind("<Enter>", on_enter)
            row.bind("<Leave>", on_leave)
            text.bind("<Enter>", on_enter)
            text.bind("<Leave>", on_leave)

    def close_popup(owner=popup):
        job = getattr(owner, "_rasme_focusout_job", None)
        if job:
            try:
                owner.after_cancel(job)
            except tk.TclError:
                pass
            owner._rasme_focusout_job = None
        try:
            if owner.winfo_exists():
                owner.destroy()
        except tk.TclError:
            pass
        if getattr(button, "_rasme_excel_menu", None) is owner:
            button._rasme_excel_menu = None

    def dismiss_if_unfocused(owner=popup):
        owner._rasme_focusout_job = None
        try:
            focused = owner.focus_get()
            if focused is None or focused.winfo_toplevel() is not owner:
                close_popup(owner)
        except tk.TclError:
            close_popup(owner)

    def schedule_dismiss(_event=None, owner=popup):
        existing = getattr(owner, "_rasme_focusout_job", None)
        if existing:
            try:
                owner.after_cancel(existing)
            except tk.TclError:
                pass
        try:
            owner._rasme_focusout_job = owner.after(
                140, lambda: dismiss_if_unfocused(owner),
            )
        except tk.TclError:
            owner._rasme_focusout_job = None

    def cleanup_popup(event, owner=popup):
        if getattr(event, "widget", None) is not owner:
            return
        job = getattr(owner, "_rasme_focusout_job", None)
        if job:
            try:
                owner.after_cancel(job)
            except tk.TclError:
                pass
        owner._rasme_focusout_job = None
        if getattr(button, "_rasme_excel_menu", None) is owner:
            button._rasme_excel_menu = None

    popup.bind("<Escape>", lambda _event: close_popup())
    popup.bind("<FocusOut>", schedule_dismiss, add="+")
    popup.bind("<Destroy>", cleanup_popup, add="+")
    popup.update_idletasks()
    requested_width = max(
        150,
        _safe_widget_int(button, "winfo_width"),
        max((_safe_widget_int(label, "winfo_reqwidth") + 12 for label in labels), default=150),
    )
    requested_height = max(1, sum(max(34, _safe_widget_int(row, "winfo_reqheight")) for row in rows) + 2)
    place_toplevel_popup(popup, button, requested_width, requested_height, align="left")
    try:
        popup.lift(button.winfo_toplevel())
        popup.focus_force()
    except (tk.TclError, AttributeError):
        pass

    popup._rasme_close = close_popup
    popup._rasme_rows = rows
    popup._rasme_labels = labels
    popup._rasme_options = normalized_options
    popup._rasme_focusout_job = None
    button._rasme_excel_menu = popup
    return "break"


def _safe_widget_int(widget, method_name):
    method = getattr(widget, method_name, None)
    if method is None:
        return 0
    try:
        return int(method())
    except (tk.TclError, TypeError, ValueError):
        return 0
