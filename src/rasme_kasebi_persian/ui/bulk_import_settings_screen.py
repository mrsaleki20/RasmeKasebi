"""Settings page for preview-first Excel imports of master records."""
import shutil
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from pathlib import Path

from rasme_shared_core.bulk_import import (
    BulkMasterDataImporter, PARTY_TEMPLATE_NAME, PRODUCT_TEMPLATE_NAME,
)
from rasme_shared_core.persian_text import to_persian_digits
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, build_kodkhoda_header, build_kodkhoda_button,
    install_kodkhoda_tree_cell_formatter,
)

from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen

class BulkImportSettingsFrame(object):
    def __init__(self, parent, party_service, catalog_service, actor_user_id,
                 permissions, font_family, theme_name):
        self.parent = parent
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.actor = str(actor_user_id or "")
        self.permissions = set(permissions or ())
        self.font = font_family
        self.theme = theme_name
        self.colors = theme_colors(theme_name)
        self.importer = BulkMasterDataImporter(party_service, catalog_service, self.actor)
        self.template_dir = Path(__file__).resolve().parents[1] / "assets" / "import_templates"
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        build_kodkhoda_header(self.frame, "ورود گروهی اطلاعات از اکسل", self.font, self.theme)
        intro = tk.Label(
            self.frame,
            text="قالب نمونه را دریافت کنید، اطلاعات را در شیت «ورود اطلاعات» وارد کنید و سپس فایل را برای بررسی انتخاب کنید. هیچ اطلاعاتی پیش از نمایش پیش‌نمایش ثبت نمی‌شود.",
            bg=self.colors["background"], fg=self.colors["muted"], font=(self.font, 9),
            anchor="e", justify="right", wraplength=1000,
        )
        intro.pack(fill="x", padx=14, pady=(8, 10))
        self.status_var = tk.StringVar(master=self.frame, value="فرمت مورد قبول: فایل اکسل (.xlsx)")
        self._build_card(
            title="اشخاص و طرف‌حساب‌ها",
            description="ثبت گروهی اشخاص حقیقی و حقوقی؛ نقش‌های مشتری، تأمین‌کننده و صاحب بار می‌توانند برای یک شخص هم‌زمان انتخاب شوند.",
            kind="parties", template=PARTY_TEMPLATE_NAME,
            allowed="parties.create",
        )
        self._build_card(
            title="کالاها",
            description="ثبت گروهی نام کالا، گروه کالا، واحد پایه و توضیحات. گروه و واحد باید از قبل در نرم‌افزار تعریف شده باشند.",
            kind="products", template=PRODUCT_TEMPLATE_NAME,
            allowed="products.create",
        )
        tk.Label(self.frame, textvariable=self.status_var, bg=self.colors["background"],
                 fg=self.colors["muted"], font=(self.font, 8), anchor="e").pack(fill="x", padx=14, pady=8)

    def _build_card(self, title, description, kind, template, allowed):
        card = tk.Frame(self.frame, bg=self.colors["surface"], bd=1, relief="solid",
                        highlightthickness=1, highlightbackground=self.colors["border"])
        card.pack(fill="x", padx=14, pady=6)
        tk.Label(card, text=title, bg=self.colors["surface"], fg=self.colors["navy"],
                 font=(self.font, 10, "bold"), anchor="e").pack(fill="x", padx=12, pady=(9, 2))
        tk.Label(card, text=description, bg=self.colors["surface"], fg=self.colors["muted"],
                 font=(self.font, 8), anchor="e", justify="right", wraplength=900).pack(
                     fill="x", padx=12, pady=(0, 8))
        actions = tk.Frame(card, bg=self.colors["surface"])
        actions.pack(fill="x", padx=8, pady=(0, 9))
        enabled = allowed in self.permissions and "settings.manage" in self.permissions
        download = build_kodkhoda_button(
            actions, "دریافت قالب نمونه", lambda k=kind, f=template: self._download_template(k, f),
            self.font, self.theme,
        )
        download.pack(side="right", padx=4)
        upload = build_kodkhoda_button(
            actions, "انتخاب فایل و بررسی", lambda k=kind: self._choose_file(k),
            self.font, self.theme, primary=True,
        )
        upload.pack(side="right", padx=4)
        if not enabled:
            download.configure(state="disabled")
            upload.configure(state="disabled")
            tk.Label(actions, text="برای این بخش مجوز ایجاد اطلاعات و مدیریت تنظیمات لازم است.",
                     bg=self.colors["surface"], fg=self.colors["danger"],
                     font=(self.font, 8), anchor="e").pack(side="left", padx=5)

    def _download_template(self, kind, filename):
        source = self.template_dir / filename
        if not source.is_file():
            messagebox.showerror("قالب نمونه", "فایل قالب در بسته برنامه پیدا نشد.", parent=self.frame)
            return
        target = filedialog.asksaveasfilename(
            parent=self.frame, title="ذخیره قالب نمونه", initialfile=filename,
            defaultextension=".xlsx", filetypes=(("فایل اکسل", "*.xlsx"),),
        )
        if not target:
            return
        try:
            shutil.copyfile(str(source), target)
            self.status_var.set("قالب نمونه ذخیره شد: {}".format(Path(target).name))
            messagebox.showinfo("قالب نمونه", "قالب نمونه با موفقیت ذخیره شد. آن را در صفحه‌گسترده تکمیل کنید و سپس از همین بخش انتخاب کنید.", parent=self.frame)
        except Exception as exc:
            messagebox.showerror("ذخیره قالب", "ذخیره فایل انجام نشد: {}".format(exc), parent=self.frame)

    def _choose_file(self, kind):
        path = filedialog.askopenfilename(
            parent=self.frame, title="انتخاب فایل اکسل برای ورود گروهی",
            filetypes=(("فایل‌های اکسل", "*.xlsx"),),
        )
        if not path:
            return
        try:
            preview = (self.importer.preview_parties(path) if kind == "parties"
                       else self.importer.preview_products(path))
        except Exception as exc:
            messagebox.showerror("بررسی فایل اکسل", str(exc), parent=self.frame)
            return
        self._show_preview(kind, preview, Path(path).name)

    def _show_preview(self, kind, preview, filename):
        win = tk.Toplevel(self.frame)
        win.title("پیش‌نمایش ورود گروهی")
        win.configure(bg=self.colors["background"])
        win.geometry("1220x590")
        win.minsize(940, 440)
        fit_toplevel_to_screen(win, 1220, 590, min_width=760, min_height=380)
        win.transient(self.frame.winfo_toplevel())
        win.grab_set()
        build_kodkhoda_header(win, "پیش‌نمایش فایل اکسل پیش از ثبت اطلاعات", self.font, self.theme, height=46)
        ready = sum(1 for item in preview if item["status"] == "آماده ورود")
        duplicates = sum(1 for item in preview if item["status"] == "تکراری")
        errors = sum(1 for item in preview if item["status"] == "خطا")
        summary = "فایل: {}     |     کل ردیف‌ها: {}     |     آماده ورود: {}     |     تکراری: {}     |     دارای خطا: {}".format(
            filename, to_persian_digits(len(preview)), to_persian_digits(ready),
            to_persian_digits(duplicates), to_persian_digits(errors))
        tk.Label(win, text=summary, bg=self.colors["background"], fg=self.colors["text"],
                 font=(self.font, 8, "bold"), anchor="e").pack(fill="x", padx=12, pady=7)
        host = tk.Frame(win, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=12, pady=4)

        if kind == "products":
            columns = ("row", "label", "category", "unit", "description", "status", "message")
            heads = {"row": "ردیف اکسل", "label": "نام کالا", "category": "گروه کالا",
                     "unit": "واحد پایه", "description": "توضیحات کالا",
                     "status": "نتیجه بررسی", "message": "نتیجه و علت"}
            widths = {"row": 72, "label": 180, "category": 125, "unit": 95,
                      "description": 210, "status": 100, "message": 350}
        else:
            columns = ("row", "label", "party_type", "roles", "identity", "mobile", "status", "message")
            heads = {"row": "ردیف اکسل", "label": "نام شخص / شرکت", "party_type": "نوع شخص",
                     "roles": "نقش‌ها", "identity": "کد ملی / شناسه ملی", "mobile": "تلفن همراه",
                     "status": "نتیجه بررسی", "message": "نتیجه و علت"}
            widths = {"row": 70, "label": 175, "party_type": 85, "roles": 145,
                      "identity": 140, "mobile": 120, "status": 100, "message": 330}

        style, _ = self._tree_style(win)
        tree = ttk.Treeview(host, columns=columns, show="headings", style=style, height=14)
        install_kodkhoda_tree_cell_formatter(tree)
        for col in columns:
            tree.heading(col, text=heads[col], anchor="e")
            tree.column(col, width=widths[col], minwidth=58, anchor="e", stretch=col in ("description", "message"))
        sy = ttk.Scrollbar(host, orient="vertical", command=tree.yview)
        sx = ttk.Scrollbar(host, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        tree.pack(side="top", fill="both", expand=True)
        sy.pack(side="right", fill="y")
        sx.pack(side="bottom", fill="x")
        # Use fixed palette-safe values; success/warning are not keys in all themes.
        tree.tag_configure("ready", foreground="#20845C")
        tree.tag_configure("duplicate", foreground="#9A6700")
        tree.tag_configure("error", foreground=self.colors["danger"])
        for item in preview:
            tag = "ready" if item["status"] == "آماده ورود" else ("duplicate" if item["status"] == "تکراری" else "error")
            if kind == "products":
                values = (to_persian_digits(item["row"]), item.get("label", ""), item.get("category", ""),
                          item.get("unit", ""), item.get("description", ""), item["status"], item["message"])
            else:
                values = (to_persian_digits(item["row"]), item.get("label", ""), item.get("party_type", ""),
                          item.get("roles", ""), item.get("identity", ""), item.get("mobile", ""),
                          item["status"], item["message"])
            tree.insert("", "end", values=values, tags=(tag,))

        footer = tk.Frame(win, bg=self.colors["background"])
        footer.pack(fill="x", padx=12, pady=10)
        import_btn = build_kodkhoda_button(
            footer, "ثبت ردیف‌های سالم ({})".format(to_persian_digits(ready)),
            lambda: self._commit_preview(win, kind, preview, ready),
            self.font, self.theme, primary=True,
        )
        import_btn.pack(side="right", padx=4)
        if not ready:
            import_btn.configure(state="disabled")
        build_kodkhoda_button(footer, "بستن", win.destroy, self.font, self.theme).pack(side="left", padx=4)
        self.status_var.set("پیش‌نمایش آماده است؛ تا تأیید شما هیچ ردیفی در نرم‌افزار ثبت نشده است.")

    def _tree_style(self, parent):
        style = ttk.Style(parent)
        name = "BulkImportPreview.Treeview"
        style.configure(name, font=(self.font, 8), rowheight=26)
        style.configure(name + ".Heading", font=(self.font, 8, "bold"), anchor="e")
        return name, style

    def _commit_preview(self, window, kind, preview, ready):
        if not ask_yes_no(
            "تأیید ورود گروهی",
            "{} ردیف معتبر ثبت می‌شود. ردیف‌های تکراری و دارای خطا وارد نمی‌شوند. ادامه می‌دهید؟".format(
                to_persian_digits(ready)), parent=window,
        ):
            return
        try:
            window.configure(cursor="watch")
            window.update_idletasks()
            result = self.importer.import_valid(kind, preview)
            window.configure(cursor="")
            self.status_var.set("ورود گروهی پایان یافت؛ {} مورد ثبت شد.".format(to_persian_digits(result["created"])))
            message = "ثبت موفق: {}\nردیف‌های ردشده/تکراری: {}\nخطاهای هنگام ثبت: {}".format(
                to_persian_digits(result["created"]), to_persian_digits(result["skipped"]),
                to_persian_digits(len(result["errors"])))
            if result.get("duplicates"):
                message += "\n\nمواردی که هنگام ثبت دوباره تکراری تشخیص داده شدند:\n" + "\n".join(result["duplicates"][:20])
            if result["errors"]:
                message += "\n\nخطاهای هنگام ثبت:\n" + "\n".join(result["errors"][:20])
            messagebox.showinfo("گزارش ورود گروهی", message, parent=window)
            window.destroy()
        except Exception as exc:
            window.configure(cursor="")
            messagebox.showerror("ورود گروهی", "ثبت گروهی کامل نشد: {}".format(exc), parent=window)
