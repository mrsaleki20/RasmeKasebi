# -*- coding: utf-8 -*-
"""Register the company support bot token in the current Windows user vault.

Uses a masked Tkinter entry so Windows clipboard paste works while the token
remains hidden on screen. The token is never printed or written in plaintext.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from almas_service.almas_connect_credentials import (  # noqa: E402
    AlmasConnectCredentialStore,
    CredentialStoreError,
    normalize_bale_bot_token,
)
from almas_service.bale_bot_validation import (  # noqa: E402
    BaleBotValidationError,
    validate_bale_bot_token,
)


def main() -> int:
    if os.name != "nt":
        print("این ابزار فقط روی ویندوز اجرا می‌شود؛ توکن را در سیستم غیر ویندوز ذخیره نکنید.")
        return 2

    try:
        import tkinter as tk
        from tkinter import ttk
    except Exception:
        print("پنجره امن ورود توکن باز نشد. لطفاً Python ویندوز را همراه Tk نصب کنید.")
        return 2

    root = tk.Tk()
    root.title("ثبت امن ربات پشتیبانی بله | ALMAS Connect")
    root.geometry("610x310")
    root.minsize(560, 290)
    root.resizable(False, False)
    root.attributes("-topmost", True)

    main_frame = ttk.Frame(root, padding=22)
    main_frame.pack(fill="both", expand=True)

    ttk.Label(
        main_frame,
        text="ثبت امن ربات پشتیبانی بله در ALMAS Connect",
        font=("Segoe UI", 12, "bold"),
        anchor="e",
        justify="right",
    ).pack(fill="x", pady=(0, 8))

    ttk.Label(
        main_frame,
        text="توکن را در کادر زیر وارد یا با Ctrl+V جای‌گذاری کنید. متن توکن نمایش داده نمی‌شود.",
        anchor="e",
        justify="right",
        wraplength=550,
    ).pack(fill="x", pady=(0, 12))

    token_var = tk.StringVar()
    token_entry = ttk.Entry(main_frame, textvariable=token_var, show="●", font=("Consolas", 11))
    token_entry.pack(fill="x", ipady=7)
    token_entry.focus_set()

    status_var = tk.StringVar(value="پس از واردکردن توکن، روی «بررسی و ذخیره امن» بزنید.")
    status_label = ttk.Label(
        main_frame,
        textvariable=status_var,
        anchor="e",
        justify="right",
        wraplength=550,
    )
    status_label.pack(fill="x", pady=(14, 8))

    details_var = tk.StringVar(value="")
    ttk.Label(main_frame, textvariable=details_var, anchor="e", justify="right", wraplength=550).pack(fill="x")

    buttons = ttk.Frame(main_frame)
    buttons.pack(fill="x", side="bottom", pady=(14, 0))

    save_button = ttk.Button(buttons, text="بررسی و ذخیره امن")
    save_button.pack(side="right", padx=(6, 0))
    cancel_button = ttk.Button(buttons, text="انصراف", command=root.destroy)
    cancel_button.pack(side="right")

    def submit() -> None:
        raw_token = token_var.get()
        try:
            token = normalize_bale_bot_token(raw_token)
        except ValueError as exc:
            status_var.set("ثبت انجام نشد: {}".format(str(exc)))
            details_var.set("توکن را از پیام دریافتی BotFather دوباره کپی کنید؛ فاصله یا متن اضافه وارد نکنید.")
            token_entry.focus_set()
            token_entry.selection_range(0, "end")
            return

        save_button.state(["disabled"])
        cancel_button.state(["disabled"])
        token_entry.state(["disabled"])
        status_var.set("در حال بررسی توکن از طریق ارتباط امن با بله؛ لطفاً پنجره را نبندید...")
        details_var.set("")
        root.update_idletasks()

        try:
            info = validate_bale_bot_token(token)
            store = AlmasConnectCredentialStore()
            hint = store.save_bale_bot_token(token, info.get("bot_username", ""))
        except (CredentialStoreError, BaleBotValidationError) as exc:
            token_var.set("")
            token_entry.state(["!disabled"])
            save_button.state(["!disabled"])
            cancel_button.state(["!disabled"])
            status_var.set("ثبت انجام نشد: {}".format(str(exc)))
            details_var.set("توکن در این تلاش ذخیره نشد. توکن را در این گفت‌وگو ارسال نکنید.")
            token_entry.focus_set()
            return
        except Exception:
            token_var.set("")
            token_entry.state(["!disabled"])
            save_button.state(["!disabled"])
            cancel_button.state(["!disabled"])
            status_var.set("ثبت انجام نشد: خطای غیرمنتظره در برنامه رخ داد.")
            details_var.set("برای بررسی، متن همین پیام را گزارش کنید؛ نیازی به ارسال توکن نیست.")
            return

        token_var.set("")
        status_var.set("ربات با موفقیت بررسی و در فضای امن ویندوز ذخیره شد.")
        details_var.set(
            "نام ربات: {}\nشناسه عمومی: @{}\nنمایش امن توکن: {}\nمحل ذخیره: %LOCALAPPDATA%\\ALMAS\\ALMASConnect\\credentials.json\n\nتوکن خام داخل فایل ذخیره نشده است.".format(
                info.get("bot_name") or "ثبت نشده",
                info.get("bot_username") or "نام کاربری دریافت نشد",
                hint,
            )
        )
        save_button.configure(text="پایان")
        save_button.configure(command=root.destroy)
        save_button.state(["!disabled"])
        cancel_button.state(["disabled"])

    save_button.configure(command=submit)
    root.bind("<Return>", lambda _event: submit())
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
