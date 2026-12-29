"""Simple shared file-attachment manager for saved business documents."""
import os
import subprocess
import sys
import shutil
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

from rasme_shared_core.attachments import AttachmentError
from rasme_shared_core.persian_text import to_persian_digits
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from .kodkhoda_layout import (
    build_kodkhoda_button, theme_colors, install_kodkhoda_tree_cell_formatter,
)

from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen

ENTITY_TITLES = {
    "purchase_invoice": "فاکتور خرید", "purchase_return": "برگشت از خرید",
    "purchase_proforma": "پیش‌فاکتور خرید", "sales_invoice": "فاکتور فروش",
    "sales_return": "برگشت از فروش", "sales_proforma": "پیش‌فاکتور فروش",
    "consignment": "محموله امانی", "consignment_return": "عودت بار",
    "financial_receipt": "سند دریافت وجه", "financial_payment": "سند پرداخت وجه",
    "accounting_voucher": "سند حسابداری", "accounting_journal": "سند دفترکل", "check": "چک",
    "inventory_document": "سند انبار", "sales_delivery": "حواله تحویل",
}


def attachment_counts_for_rows(service, entity_type, rows):
    """Fetch attachment counts for a screen's document rows in one query."""
    if service is None:
        return {}
    ids = [str(row.get("id")) for row in (rows or ()) if row.get("id")]
    if not ids:
        return {}
    try:
        return service.counts_for_documents(entity_type, ids)
    except Exception:
        # A failed count lookup must never prevent a document register from opening.
        return {}


def attachment_indicator(count):
    """A text-only indicator that remains readable on older Windows fonts."""
    count = int(count or 0)
    return "{} فایل".format(to_persian_digits(count)) if count > 0 else "—"


def _format_size(value):
    value = int(value or 0)
    if value >= 1024 ** 3:
        text = "{:.2f} گیگابایت".format(value / float(1024 ** 3))
    elif value >= 1024 ** 2:
        text = "{:.1f} مگابایت".format(value / float(1024 ** 2))
    elif value >= 1024:
        text = "{} کیلوبایت".format(max(1, int(value / 1024)))
    else:
        text = "{} بایت".format(value)
    return to_persian_digits(text)


def _open_file(path):
    if sys.platform.startswith("win"):
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


class AttachmentManagerWindow(object):
    """Modal, uncomplicated attachment manager for one saved document."""

    def __init__(self, parent, service, entity_type, entity_id, actor_user_id="",
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                 document_label="", on_change=None):
        self.parent = parent
        self.on_change = on_change
        self.service = service
        self.entity_type = str(entity_type)
        self.entity_id = str(entity_id)
        self.actor = str(actor_user_id or "")
        self.font = font_family
        self.theme = theme_name
        self.colors = theme_colors(theme_name)
        self.rows = {}
        self.window = tk.Toplevel(parent)
        title = ENTITY_TITLES.get(self.entity_type, "سند")
        self.window.title("فایل‌های ضمیمه | {}".format(title))
        self.window.configure(bg=self.colors["background"])
        self.window.geometry("820x480")
        self.window.minsize(620, 360)
        fit_toplevel_to_screen(self.window, 820, 480, min_width=600, min_height=340)
        self.window.transient(parent.winfo_toplevel())
        self.window.grab_set()
        self._build(document_label)
        self.refresh()

    def _button(self, parent, text, callback, primary=False, danger=False):
        c = self.colors
        return tk.Button(parent, text=text, command=callback,
            font=(self.font, 8, "bold"),
            bg=c["danger"] if danger else (c["accent"] if primary else c["surface"]),
            fg="#FFFFFF" if (primary or danger) else c["text"],
            activebackground=c["navy"], activeforeground="#FFFFFF",
            relief="flat" if (primary or danger) else "solid", bd=0 if (primary or danger) else 1,
            padx=10, pady=4, cursor="hand2")

    def _build(self, document_label):
        c = self.colors
        header = tk.Frame(self.window, bg=c["background"])
        header.pack(fill="x", padx=12, pady=(10, 4))
        tk.Label(header, text="فایل‌های ضمیمه سند", bg=c["background"], fg=c["navy"],
                 font=(self.font, 12, "bold"), anchor="e").pack(fill="x")
        subtitle = ENTITY_TITLES.get(self.entity_type, "سند")
        if document_label:
            subtitle += " | " + str(document_label)
        tk.Label(header, text=subtitle, bg=c["background"], fg=c["muted"],
                 font=(self.font, 8), anchor="e").pack(fill="x", pady=(2, 0))

        toolbar = tk.Frame(self.window, bg=c["background"])
        toolbar.pack(fill="x", padx=10, pady=5)
        self._button(toolbar, "افزودن فایل", self.add_files, primary=True).pack(side="right", padx=2)
        self._button(toolbar, "پخش / بازکردن", self.open_selected).pack(side="right", padx=2)
        self._button(toolbar, "دریافت / ذخیره نسخه", self.save_copy).pack(side="right", padx=2)
        self._button(toolbar, "جایگزینی فایل", self.replace_selected).pack(side="right", padx=2)
        self._button(toolbar, "تغییر عنوان", self.rename_selected).pack(side="right", padx=2)
        self._button(toolbar, "حذف ضمیمه", self.delete_selected, danger=True).pack(side="right", padx=2)
        self._button(toolbar, "به‌روزرسانی", self.refresh).pack(side="left", padx=2)

        host = tk.Frame(self.window, bg=c["surface"], bd=1, relief="solid")
        host.pack(fill="both", expand=True, padx=10, pady=5)
        columns = ("size", "kind", "filename", "title")
        self.tree = ttk.Treeview(host, columns=columns, show="headings", selectmode="browse", height=12)
        install_kodkhoda_tree_cell_formatter(self.tree)
        heads = {"size": "حجم فایل", "kind": "نوع فایل", "filename": "نام فایل اصلی", "title": "عنوان"}
        widths = {"size": 110, "kind": 150, "filename": 250, "title": 260}
        for col in columns:
            self.tree.heading(col, text=heads[col], anchor="e")
            self.tree.column(col, width=widths[col], minwidth=75, anchor="e", stretch=col in ("filename", "title"))
        ys = ttk.Scrollbar(host, orient="vertical", command=self.tree.yview)
        xs = ttk.Scrollbar(host, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        host.grid_rowconfigure(0, weight=1)
        host.grid_columnconfigure(0, weight=1)
        self.tree.bind("<Double-1>", lambda _e: self.open_selected())
        self.status = tk.StringVar(value="")
        tk.Label(self.window, textvariable=self.status, bg=c["background"], fg=c["muted"],
                 font=(self.font, 8), anchor="e", justify="right").pack(fill="x", padx=12, pady=(2, 4))
        self._button(self.window, "بستن", self.window.destroy).pack(anchor="w", padx=12, pady=(0, 9))

    def _selected(self):
        selected = self.tree.selection()
        return self.rows.get(selected[0]) if selected else None

    def _notify_change(self):
        if callable(self.on_change):
            try:
                self.on_change()
            except Exception:
                # A refresh failure in the parent register must not break file management.
                pass

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        for row in self.service.list_for_document(self.entity_type, self.entity_id):
            iid = row["id"]
            self.rows[iid] = row
            mime = row.get("mime_type") or "فایل"
            self.tree.insert("", "end", iid=iid, values=(
                _format_size(row.get("size_bytes")), mime, row.get("original_name", ""), row.get("title", "")))
        count = len(self.rows)
        self.status.set("{} فایل ضمیمه شده است. محدودیت نرم‌افزاری برای تعداد یا حجم فایل تعیین نشده است.".format(
            to_persian_digits(count)))

    def add_files(self):
        paths = filedialog.askopenfilenames(parent=self.window, title="انتخاب فایل‌های ضمیمه",
            filetypes=(("همه فایل‌ها", "*.*"),))
        if not paths:
            return
        added = 0
        try:
            for path in paths:
                self.service.add_file(self.entity_type, self.entity_id, path, self.actor)
                added += 1
            self.refresh()
            self._notify_change()
            messagebox.showinfo("ضمیمه فایل", "{} فایل با موفقیت به این سند پیوست شد.".format(
                to_persian_digits(added)), parent=self.window)
        except Exception as exc:
            self.refresh()
            if added:
                self._notify_change()
            messagebox.showerror("ضمیمه فایل", "افزودن فایل کامل نشد: {}".format(exc), parent=self.window)

    def open_selected(self):
        row = self._selected()
        if not row:
            messagebox.showinfo("انتخاب فایل", "ابتدا یک فایل را انتخاب کنید.", parent=self.window)
            return
        try:
            path = self.service.file_path(row["id"])
            from rasme_kasebi_persian.ui.media_player import media_kind, open_media_player
            if media_kind(path):
                open_media_player(self.window, path, self.font, self.colors)
            else:
                _open_file(path)
        except Exception as exc:
            messagebox.showerror("بازکردن فایل", str(exc), parent=self.window)

    def save_copy(self):
        """Copy the stored attachment to a user-selected destination."""
        row = self._selected()
        if not row:
            messagebox.showinfo("انتخاب فایل", "ابتدا یک فایل را انتخاب کنید.", parent=self.window)
            return
        source_path = self.service.file_path(row["id"])
        suggested_name = os.path.basename(row.get("original_name") or row.get("title") or "attachment")
        destination = filedialog.asksaveasfilename(
            parent=self.window, title="ذخیره نسخهٔ رسید",
            initialfile=suggested_name, defaultextension=os.path.splitext(suggested_name)[1],
            filetypes=(("همه فایل‌ها", "*.*"),),
        )
        if not destination:
            return
        try:
            shutil.copy2(source_path, destination)
            self.status.set("نسخهٔ فایل در مسیر انتخاب‌شده ذخیره شد.")
            messagebox.showinfo("دریافت رسید", "نسخهٔ فایل با موفقیت ذخیره شد.", parent=self.window)
        except Exception as exc:
            messagebox.showerror("دریافت رسید", "ذخیرهٔ نسخهٔ فایل ناموفق بود: {}".format(exc), parent=self.window)

    def replace_selected(self):
        row = self._selected()
        if not row:
            messagebox.showinfo("انتخاب فایل", "ابتدا فایل موردنظر را انتخاب کنید.", parent=self.window)
            return
        path = filedialog.askopenfilename(parent=self.window, title="انتخاب فایل جایگزین",
            filetypes=(("همه فایل‌ها", "*.*"),))
        if not path:
            return
        try:
            self.service.replace_file(row["id"], path, self.actor)
            self.refresh()
            self._notify_change()
        except Exception as exc:
            messagebox.showerror("جایگزینی فایل", str(exc), parent=self.window)

    def rename_selected(self):
        row = self._selected()
        if not row:
            messagebox.showinfo("انتخاب فایل", "ابتدا یک فایل را انتخاب کنید.", parent=self.window)
            return
        title = simpledialog.askstring("تغییر عنوان ضمیمه", "عنوان نمایشی فایل",
            initialvalue=row.get("title", ""), parent=self.window)
        if title is None:
            return
        try:
            self.service.rename(row["id"], title, self.actor)
            self.refresh()
        except Exception as exc:
            messagebox.showerror("تغییر عنوان", str(exc), parent=self.window)

    def delete_selected(self):
        row = self._selected()
        if not row:
            messagebox.showinfo("انتخاب فایل", "ابتدا یک فایل را انتخاب کنید.", parent=self.window)
            return
        if not ask_yes_no("حذف ضمیمه", "این فایل از فهرست ضمیمه‌های سند حذف شود؟\n\nسابقه تغییرات برای پیگیری حفظ می‌شود.", parent=self.window):
            return
        try:
            self.service.delete(row["id"], self.actor)
            self.refresh()
            self._notify_change()
        except Exception as exc:
            messagebox.showerror("حذف ضمیمه", str(exc), parent=self.window)


def open_attachment_manager(parent, service, entity_type, entity_id, actor_user_id="",
                            font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                            document_label="", on_change=None):
    if service is None:
        messagebox.showwarning("فایل‌های ضمیمه", "سرویس ضمیمه‌ها در دسترس نیست.", parent=parent)
        return None
    if not entity_id:
        messagebox.showinfo("فایل‌های ضمیمه", "ابتدا سند را ذخیره کنید؛ سپس می‌توانید فایل ضمیمه کنید.", parent=parent)
        return None
    return AttachmentManagerWindow(parent, service, entity_type, entity_id, actor_user_id,
                                    font_family, theme_name, document_label, on_change)
