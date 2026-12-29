# -*- coding: utf-8 -*-
"""Owner-only, preview-first entry point for purging an invoice document chain."""
import tkinter as tk
from tkinter import ttk, messagebox

from rasme_kasebi_persian.ui.kodkhoda_layout import theme_colors, build_kodkhoda_button
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen
from rasme_shared_core.persian_text import to_standard_digits, to_persian_digits


def _digits(value):
    return to_standard_digits(str(value or "")).strip()


def open_owner_chain_purge_dialog(parent, *, document_type, invoice_id, accounting_service,
                                  sales_service, purchase_service, data_directory,
                                  actor_user_id, is_main_owner, font_family, theme_name,
                                  on_success=None):
    """Open an owner-confirmed purge dialog. The service revalidates the owner at commit."""
    if not is_main_owner:
        messagebox.showwarning("حذف کامل زنجیره", "این عملیات فقط برای مدیر اصلی در دسترس است.", parent=parent)
        return False
    if not accounting_service or not str(data_directory or "").strip():
        messagebox.showerror("حذف کامل زنجیره", "سرویس دفترکل یا مسیر امن پایگاه داده مشخص نیست؛ حذف متوقف شد.", parent=parent)
        return False
    owner_check = getattr(accounting_service, "is_system_owner", None)
    try:
        if not callable(owner_check) or not owner_check(str(actor_user_id or "")):
            messagebox.showwarning("حذف کامل زنجیره", "این عملیات فقط برای حساب فعال مدیر اصلی مجاز است.", parent=parent)
            return False
    except Exception as exc:
        messagebox.showerror("بررسی مجوز مدیر اصلی", str(exc), parent=parent)
        return False

    service = sales_service if document_type == "sales_invoice" else purchase_service
    try:
        invoice = service.get_invoice(str(invoice_id or "")) if service else None
        if not invoice:
            messagebox.showerror("حذف کامل زنجیره", "فاکتور انتخاب‌شده دیگر پیدا نمی‌شود؛ حذف متوقف شد.", parent=parent)
            return False
        journal = accounting_service.find_invoice_journal_for_chain_purge(document_type, str(invoice_id))
        if not journal:
            messagebox.showerror(
                "بررسی زنجیرهٔ فاکتور",
                "سند قطعی متناظر فاکتور در دفترکل پیدا نشد؛ برای جلوگیری از حذف ناقص، هیچ تغییری انجام نشد.",
                parent=parent,
            )
            return False
        from rasme_shared_core.document_chain_purge import OwnerDocumentChainPurgeService
        purge_service = OwnerDocumentChainPurgeService(
            data_directory, accounting_service, sales_service, purchase_service,
        )
        preview = purge_service.preview(str(journal["id"]), str(actor_user_id or ""))
    except Exception as exc:
        messagebox.showerror("بررسی زنجیرهٔ فاکتور", str(exc), parent=parent)
        return False

    colors = theme_colors(theme_name)
    dialog = tk.Toplevel(parent.winfo_toplevel())
    dialog.title("حذف کامل زنجیرهٔ فاکتور — مدیر اصلی")
    dialog.configure(bg=colors["background"])
    dialog.transient(parent.winfo_toplevel())
    dialog.grab_set()
    fit_toplevel_to_screen(dialog, 820, 650, min_width=620, min_height=480)
    host = tk.Frame(dialog, bg=colors["background"])
    host.pack(fill="both", expand=True, padx=14, pady=12)
    tk.Label(
        host,
        text=("هشدار: این عملیات همهٔ گردش‌های مالی و اسناد وابستهٔ زنجیره را دربرمی‌گیرد و در صورت لزوم "
              "اثر موجودی را بازمی‌گرداند. پیش از اجرا پشتیبان مستقل ساخته می‌شود؛ عملیات از مسیر عادی قابل برگشت نیست."),
        bg=colors["background"], fg=colors["danger"], font=(font_family, 10, "bold"),
        wraplength=770, justify="right", anchor="e",
    ).pack(fill="x", pady=(0, 8))
    tk.Label(
        host,
        text="فاکتور: {} | سند دفترکل: {} | نوع: {} / {} | وضعیت: {} | ردیف‌های شناسایی‌شده: {}".format(
            to_persian_digits(invoice.get("document_no") or "—"),
            to_persian_digits(preview.get("journal_no") or "—"),
            preview.get("source_module") or "—", preview.get("source_type") or "—",
            preview.get("status") or "—", to_persian_digits(preview.get("total_rows", 0))),
        bg=colors["background"], fg=colors["text"], font=(font_family, 9, "bold"),
        wraplength=770, justify="right", anchor="e",
    ).pack(fill="x", pady=4)
    counts_lines = []
    for database_name, tables in (preview.get("counts") or {}).items():
        details = "، ".join("{}: {}".format(table, to_persian_digits(count)) for table, count in tables.items())
        counts_lines.append("{} — {}".format(database_name, details))
    scope_text = "\nدامنهٔ کامل زنجیره: {} فاکتور، {} سند دریافت/پرداخت، {} تخصیص پیش‌پرداخت، {} تخصیص اعتبار باشگاه و {} پرداخت پورسانت واسطه".format(
        to_persian_digits(int(preview.get("affected_invoice_count") or 0)),
        to_persian_digits(int(preview.get("affected_cash_transaction_count") or 0)),
        to_persian_digits(int(preview.get("affected_advance_application_count") or 0)),
        to_persian_digits(int(preview.get("affected_club_credit_count") or 0)),
        to_persian_digits(int(preview.get("affected_broker_payment_count") or 0)),
    )
    warning = str(preview.get("scope_warning") or "")
    tk.Label(
        host,
        text="پیش‌نمایش ردیف‌های درگیر:\n" + ("\n".join(counts_lines) or "ردیف مرتبط دیگری شناسایی نشد.")
        + scope_text + (("\n" + warning) if warning else ""),
        bg=colors["surface"], fg=colors["text"], font=(font_family, 8),
        wraplength=770, justify="right", anchor="e",
    ).pack(fill="x", pady=6, ipadx=6, ipady=5)
    tk.Label(host, text="برای ادامه، شماره سند دفترکل را دقیقاً وارد کنید:",
             bg=colors["background"], fg=colors["text"], font=(font_family, 9, "bold"), anchor="e").pack(fill="x", pady=(8, 2))
    typed_var = tk.StringVar(value="")
    typed_entry = ttk.Entry(host, textvariable=typed_var, justify="right", font=(font_family, 10))
    typed_entry.pack(fill="x", pady=3, ipady=4)
    tk.Label(host, text="علت حذف کامل (حداقل ۱۲ نویسه):", bg=colors["background"],
             fg=colors["text"], font=(font_family, 9, "bold"), anchor="e").pack(fill="x", pady=(7, 2))
    reason_text = tk.Text(host, height=4, wrap="word", font=(font_family, 9),
                          bg=colors["surface"], fg=colors["text"], undo=True)
    reason_text.pack(fill="both", expand=True, pady=3)
    actions = tk.Frame(host, bg=colors["background"])
    actions.pack(fill="x", pady=(10, 0))

    def submit():
        typed = typed_var.get().strip()
        reason = reason_text.get("1.0", "end-1c").strip()
        if _digits(typed) != _digits(preview.get("journal_no")):
            messagebox.showwarning("تأیید حذف", "شماره سند با مقدار نمایش‌داده‌شده مطابقت ندارد.", parent=dialog)
            return
        if len(reason) < 12:
            messagebox.showwarning("علت حذف", "علت حذف باید حداقل ۱۲ نویسه داشته باشد.", parent=dialog)
            return
        if not ask_yes_no(
            "تأیید نهایی حذف کامل",
            "زنجیرهٔ فاکتور {} و سند {} به‌صورت دائمی از فهرست‌های عملیاتی حذف شود؟\n\nپشتیبان اضطراری نگه‌داری می‌شود.".format(
                to_persian_digits(invoice.get("document_no") or "—"), to_persian_digits(preview.get("journal_no") or "—")),
            parent=dialog,
        ):
            return
        try:
            result = purge_service.purge(str(journal["id"]), str(actor_user_id or ""), typed, reason)
        except Exception as exc:
            messagebox.showerror("حذف کامل زنجیره", str(exc), parent=dialog)
            return
        dialog.destroy()
        extra = ""
        if result.get("cleanup_warnings"):
            extra = "\nهشدار پاک‌سازی فایل ضمیمه: " + "؛ ".join(result["cleanup_warnings"])
        messagebox.showinfo(
            "حذف کامل زنجیره",
            "زنجیرهٔ فاکتور {} حذف شد.\nپشتیبان بازیابی: {}\nگزارش عملیات مدیر اصلی: {}{}".format(
                to_persian_digits(invoice.get("document_no") or "—"), result.get("backup_directory"),
                result.get("audit_path"), extra), parent=parent,
        )
        if callable(on_success):
            on_success()

    build_kodkhoda_button(actions, "حذف کامل زنجیره", submit, font_family, theme_name, primary=True).pack(side="right", padx=4)
    build_kodkhoda_button(actions, "انصراف", dialog.destroy, font_family, theme_name).pack(side="right", padx=4)
    typed_entry.focus_set()
    return True
