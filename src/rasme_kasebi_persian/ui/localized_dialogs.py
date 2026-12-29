"""پنجره‌های تأیید داخلی برنامه با دکمه‌های فارسی برای ویندوز."""
import tkinter as tk
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen
from rasme_kasebi_persian.ui.global_messagebox_policy import (
    format_rtl_dialog_text, create_inline_rtl_message_view,
)


def ask_yes_no(title, message, parent=None, **_kwargs):
    """نمایش تأییدیه با دکمه‌های «بله» و «خیر» و پیش‌فرض امن «خیر»."""
    master = parent or tk._default_root
    if master is None:
        raise RuntimeError("برای نمایش پیام تأیید، پنجره اصلی برنامه در دسترس نیست.")
    owner = master.winfo_toplevel()
    result = {"value": False}

    dialog = tk.Toplevel(owner)
    dialog.title(format_rtl_dialog_text(title or "تأیید عملیات", separate_identifiers=False))
    dialog.configure(bg="#F7FAFC")
    dialog.resizable(False, False)
    dialog.transient(owner)

    body = tk.Frame(dialog, bg="#F7FAFC", padx=18, pady=16)
    body.pack(fill="both", expand=True)
    message_view = create_inline_rtl_message_view(
        body, message or "آیا از انجام این عملیات مطمئن هستید؟",
        font=("Vazirmatn", 9), background="#F7FAFC", foreground="#172B4D",
        max_width=500, max_height=170,
    )
    message_view.pack_configure(pady=(2, 16))

    actions = tk.Frame(body, bg="#F7FAFC")
    actions.pack(fill="x")

    def finish(value):
        result["value"] = bool(value)
        try:
            dialog.grab_release()
        except tk.TclError:
            pass
        if dialog.winfo_exists():
            dialog.destroy()

    yes_button = tk.Button(
        actions, text="بله", command=lambda: finish(True),
        font=("Vazirmatn", 9, "bold"), bg="#0F8B83", fg="#FFFFFF",
        activebackground="#0B716B", activeforeground="#FFFFFF",
        relief="flat", padx=22, pady=5, cursor="hand2",
    )
    yes_button.pack(side="right", padx=(6, 0))
    no_button = tk.Button(
        actions, text="خیر", command=lambda: finish(False),
        font=("Vazirmatn", 9, "bold"), bg="#E8EEF4", fg="#172B4D",
        activebackground="#D9E2EC", activeforeground="#172B4D",
        relief="solid", bd=1, padx=22, pady=5, cursor="hand2",
    )
    no_button.pack(side="right")

    dialog.protocol("WM_DELETE_WINDOW", lambda: finish(False))
    dialog.bind("<Escape>", lambda _event: finish(False))
    dialog.bind("<Return>", lambda _event: finish(False))
    dialog.update_idletasks()

    width = max(360, min(560, dialog.winfo_reqwidth()))
    height = max(150, dialog.winfo_reqheight())
    try:
        owner.update_idletasks()
        x = owner.winfo_rootx() + max(0, (owner.winfo_width() - width) // 2)
        y = owner.winfo_rooty() + max(0, (owner.winfo_height() - height) // 2)
    except tk.TclError:
        x = y = 80
    dialog.geometry("{}x{}+{}+{}".format(width, height, x, y))
    fit_toplevel_to_screen(dialog, width, height, min_width=340, min_height=140,
                           margin_x=24, margin_y=60, resizable=False)
    dialog.grab_set()
    no_button.focus_set()
    owner.wait_window(dialog)
    return result["value"]
