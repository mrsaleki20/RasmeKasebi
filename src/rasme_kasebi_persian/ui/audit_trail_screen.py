"""Read-only operations audit report with hash-chain verification."""
import csv
import json
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from rasme_kasebi_persian.core.jalali import format_local_jalali_datetime, to_persian_digits
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_header, configure_kodkhoda_treeview, theme_colors,
)
from rasme_kasebi_persian.ui.rtl_layout import apply_rtl_widget_tree
from rasme_kasebi_persian.ui.audit_helpers import record_ui_audit
from rasme_kasebi_persian.ui.wait_dialog import run_background_task


class AuditTrailReportFrame(object):
    def __init__(self, parent, audit_service, font_family="Vazirmatn", theme_name="ذغالی و طلایی"):
        self.audit_service = audit_service
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        build_kodkhoda_header(self.frame, "گزارش ردپای عملیات و تغییرات", font_family, theme_name, height=70)
        tk.Label(
            self.frame,
            text="این گزارش عملیات موفق و ناموفق سرویس‌های اصلی را با نام کاربر، زمان ثبت، بخش، شناسهٔ رکورد و خلاصهٔ امن ثبت می‌کند. زنجیرهٔ هش برای آشکارسازی دست‌کاری در سوابق قابل بررسی است.",
            bg=self.colors["background"], fg=self.colors["muted"], font=(font_family, 9),
            anchor="e", justify="right", wraplength=1100,
        ).pack(fill="x", padx=12, pady=(4, 8))
        controls = tk.Frame(self.frame, bg=self.colors["surface"])
        controls.pack(fill="x", padx=8, pady=(0, 6))
        tk.Label(controls, text="جست‌وجو", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(font_family, 9), anchor="e").pack(side="right", padx=(8, 3), pady=5)
        self.search_var = tk.StringVar(value="")
        self.search_entry = tk.Entry(controls, textvariable=self.search_var, justify="right", width=28,
                                     font=(font_family, 9))
        self.search_entry.pack(side="right", padx=3, pady=4)
        build_kodkhoda_button(controls, "به‌روزرسانی", self.refresh, font_family, theme_name).pack(side="right", padx=4, pady=4)
        build_kodkhoda_button(controls, "بررسی سلامت زنجیره", self.verify, font_family, theme_name).pack(side="right", padx=4, pady=4)
        build_kodkhoda_button(controls, "ذخیره CSV", self.export_csv, font_family, theme_name).pack(side="left", padx=4, pady=4)
        self.integrity_var = tk.StringVar(value="سلامت زنجیره هنوز بررسی نشده است.")
        tk.Label(self.frame, textvariable=self.integrity_var, bg=self.colors["background"],
                 fg=self.colors["navy"], font=(font_family, 9, "bold"), anchor="e", justify="right").pack(fill="x", padx=12, pady=(0, 5))

        host = tk.Frame(self.frame, bg=self.colors["surface"])
        host.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        columns = ("sequence", "time", "actor", "area", "action", "entity", "reference", "outcome", "summary", "hash")
        style, _ = configure_kodkhoda_treeview(parent, font_family, theme_name, style_prefix="AuditTrail")
        self.tree = ttk.Treeview(host, columns=columns, show="headings", style=style, height=20)
        specs = (
            ("sequence", "ردیف", 60), ("time", "تاریخ و ساعت", 150), ("actor", "کاربر ثبت‌کننده", 130),
            ("area", "بخش", 120), ("action", "عملیات", 150), ("entity", "نوع رکورد", 100),
            ("reference", "شناسهٔ رکورد", 95), ("outcome", "نتیجه", 110), ("summary", "خلاصهٔ عملیات", 240),
            ("hash", "اثر هش", 100),
        )
        for column, title, width in specs:
            self.tree.heading(column, text=title, anchor="e")
            self.tree.column(column, width=width, minwidth=36, anchor="e", stretch=True)
        scrollbar = ttk.Scrollbar(host, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="right", fill="both", expand=True)
        scrollbar.pack(side="left", fill="y")
        self.search_var.trace_add("write", lambda *_args: self.schedule_refresh())
        self._rows = []
        self._refresh_generation = 0
        self._refresh_job = None
        self._refresh_handle = None
        self._verify_handle = None
        self._verify_generation = 0
        self._export_handle = None
        self._export_generation = 0
        # Install the shared adapter before first data load to keep numeric strings intact.
        apply_rtl_widget_tree(self.frame)
        self.refresh()

    @staticmethod
    def _time_text(value):
        try:
            return to_persian_digits(format_local_jalali_datetime(value, include_seconds=False))
        except Exception:
            return to_persian_digits(str(value or "زمان نامشخص"))

    @staticmethod
    def _summary_text(value):
        try:
            data = json.loads(value or "{}")
        except (ValueError, TypeError):
            return str(value or "")
        parts = []
        for key, item in data.items():
            if isinstance(item, (dict, list, tuple)):
                rendered = json.dumps(item, ensure_ascii=False, sort_keys=True)
            else:
                rendered = str(item if item is not None else "")
            parts.append("{}: {}".format(key.replace("_", " "), to_persian_digits(rendered)))
        return "؛ ".join(parts)[:500]

    def schedule_refresh(self):
        """Debounce search typing before starting a background read."""
        if self._refresh_job is not None:
            try:
                self.frame.after_cancel(self._refresh_job)
            except tk.TclError:
                pass
        try:
            self._refresh_job = self.frame.after(180, self.refresh)
        except tk.TclError:
            self._refresh_job = None

    def refresh(self):
        self._refresh_job = None
        if self._refresh_handle is not None and not self._refresh_handle.done:
            self._refresh_handle.cancel()
        self._refresh_generation += 1
        generation = self._refresh_generation
        query = self.search_var.get().strip() if hasattr(self, "search_var") else ""
        self.integrity_var.set("در حال بارگذاری ردپای عملیات…")

        def fetch_rows():
            return self.audit_service.list_events(search=query, limit=5000)

        def render_rows(rows):
            if generation != self._refresh_generation:
                return
            try:
                if not self.frame.winfo_exists():
                    return
            except tk.TclError:
                return
            self._rows = list(rows or ())
            for row_id in self.tree.get_children(""):
                self.tree.delete(row_id)
            for row in self._rows:
                self.tree.insert("", "end", values=(
                    to_persian_digits(row.get("sequence", "")), self._time_text(row.get("occurred_at")),
                    row.get("actor_name", ""), row.get("area", ""), row.get("action", ""),
                    row.get("entity_type", ""), to_persian_digits(row.get("entity_id", "")),
                    row.get("outcome", ""), self._summary_text(row.get("summary_json")),
                    str(row.get("event_hash", ""))[:12],
                ))
            self.integrity_var.set("رویدادهای بارگذاری‌شده: {}".format(len(self._rows)))

        def show_error(exc):
            if generation != self._refresh_generation:
                return
            self.integrity_var.set("بارگذاری گزارش ناموفق بود.")
            if self.frame.winfo_exists():
                messagebox.showerror("گزارش ردپای عملیات", "بارگذاری گزارش انجام نشد.\n{}".format(exc), parent=self.frame)

        self._refresh_handle = run_background_task(
            self.frame.winfo_toplevel(), fetch_rows, render_rows, show_error,
            title="گزارش ردپای عملیات",
            message="در حال دریافت سوابق و آماده‌سازی جدول هستیم.",
            delay_ms=2000, modal=False,
        )

    def verify(self):
        if self._verify_handle is not None and not self._verify_handle.done:
            self._verify_handle.cancel()
        self._verify_generation += 1
        generation = self._verify_generation
        self.integrity_var.set("در حال بررسی سلامت زنجیرهٔ سوابق…")

        def verify_chain():
            return self.audit_service.verify_chain()

        def is_current():
            if generation != self._verify_generation:
                return False
            try:
                return bool(self.frame.winfo_exists())
            except tk.TclError:
                return False

        def show_final_result(result):
            if not is_current():
                return
            if result.get("ok"):
                self.integrity_var.set("زنجیره سالم است؛ تعداد رویدادهای ثبت‌شده: {}".format(
                    to_persian_digits(result.get("count", 0))))
                self.frame.after_idle(lambda: messagebox.showinfo(
                    "بررسی زنجیره",
                    "زنجیرهٔ هش سالم است؛ تریگرهای پایگاه داده نیز ویرایش یا حذف مستقیم رویدادها را مسدود می‌کنند.",
                    parent=self.frame,
                ) if self.frame.winfo_exists() else None)
            else:
                self.integrity_var.set("هشدار: ناسازگاری در ردیف {}".format(to_persian_digits(result.get("broken_sequence", "?"))))
                self.frame.after_idle(lambda: messagebox.showerror(
                    "بررسی زنجیره",
                    "زنجیرهٔ ممیزی با ناسازگاری مواجه شد. دلیل: {}".format(result.get("reason", "نامشخص")),
                    parent=self.frame,
                ) if self.frame.winfo_exists() else None)

        def show_result(result):
            if not is_current():
                return
            if not result.get("ok"):
                show_final_result(result)
                return
            # Record the successful verification, then re-check in a worker so
            # a large history cannot freeze the UI or hide the wait indicator.
            record_ui_audit(self.frame, "گزارش ردپای عملیات", "بررسی سلامت زنجیره", "ممیزی", "audit_trail",
                            {"verified_count": result.get("count", 0)}, "موفق")
            self.integrity_var.set("بررسی اولیه موفق بود؛ در حال تأیید نهایی زنجیره…")
            self._verify_handle = run_background_task(
                self.frame.winfo_toplevel(), verify_chain, show_final_result,
                lambda exc: show_error(exc),
                title="تأیید نهایی زنجیره",
                message="در حال تأیید نهایی یکپارچگی سوابق هستیم.",
                delay_ms=2000, modal=False,
            )

        def show_error(exc):
            if not is_current():
                return
            self.integrity_var.set("بررسی زنجیره انجام نشد.")
            messagebox.showerror("بررسی زنجیره", "بررسی زنجیره انجام نشد.\n{}".format(exc), parent=self.frame)

        self._verify_handle = run_background_task(
            self.frame.winfo_toplevel(), verify_chain, show_result, show_error,
            title="بررسی سلامت زنجیره",
            message="در حال بررسی یکپارچگی سوابق امنیتی هستیم.",
            delay_ms=2000, modal=False,
        )

    def export_csv(self):
        path = filedialog.asksaveasfilename(parent=self.frame, title="ذخیره گزارش ردپای عملیات",
                                            defaultextension=".csv", filetypes=(("CSV با UTF-8", "*.csv"),))
        if not path:
            return
        if self._export_handle is not None and not self._export_handle.done:
            messagebox.showinfo("گزارش ردپای عملیات", "خروجی دیگری در حال آماده‌سازی است؛ لطفاً صبر کنید.", parent=self.frame)
            return
        self._export_generation += 1
        generation = self._export_generation
        query = self.search_var.get().strip()
        record_ui_audit(self.frame, "گزارش ردپای عملیات", "خروجی CSV", "ممیزی", "audit_trail",
                        {"search_filter_applied": bool(query), "search_filter_length": len(query)}, "درخواست خروجی")

        def write_csv():
            # Export all matching history, not only the 5,000 rows currently displayed.
            # Raw payload and both hashes are included for independent verification.
            rows = self.audit_service.list_events(search=query, limit=None)
            with open(path, "w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(("ردیف زنجیره", "شناسه رویداد", "زمان شمسی", "زمان UTC", "شناسه کاربر",
                                 "نام کاربر", "بخش", "عملیات", "نوع رکورد", "شناسه رکورد", "خلاصه JSON",
                                 "نتیجه", "هش قبلی", "بار JSON", "هش رویداد"))
                for row in rows:
                    writer.writerow((row.get("sequence"), row.get("event_id"), self._time_text(row.get("occurred_at")),
                                     row.get("occurred_at"), row.get("actor_user_id"), row.get("actor_name"),
                                     row.get("area"), row.get("action"), row.get("entity_type"), row.get("entity_id"),
                                     row.get("summary_json"), row.get("outcome"), row.get("previous_hash"),
                                     row.get("payload_json"), row.get("event_hash")))
            return len(rows)

        def finished(row_count):
            if generation != self._export_generation:
                return
            record_ui_audit(self.frame, "گزارش ردپای عملیات", "تکمیل خروجی CSV", "ممیزی", "audit_trail",
                            {"row_count": row_count, "filtered": bool(query)}, "موفق")
            self.frame.after_idle(lambda: messagebox.showinfo(
                "گزارش ردپای عملیات", "گزارش کامل CSV ذخیره شد؛ تعداد ردیف‌ها: {}".format(
                    to_persian_digits(row_count)), parent=self.frame
            ) if self.frame.winfo_exists() else None)

        def failed(exc):
            if generation != self._export_generation:
                return
            record_ui_audit(self.frame, "گزارش ردپای عملیات", "خروجی CSV", "ممیزی", "audit_trail",
                            {"error_type": exc.__class__.__name__}, "ناموفق")
            messagebox.showerror("گزارش ردپای عملیات", "خروجی CSV انجام نشد.\n{}".format(exc), parent=self.frame)

        self._export_handle = run_background_task(
            self.frame.winfo_toplevel(), write_csv, finished, failed,
            title="خروجی گزارش ردپای عملیات",
            message="در حال آماده‌سازی و ذخیرهٔ فایل CSV هستیم.",
            delay_ms=2000, modal=False,
        )

    def dispose(self):
        """Cancel UI callbacks and wait windows when the report page is replaced."""
        self._refresh_generation += 1
        self._verify_generation += 1
        for handle_name in ("_refresh_handle", "_verify_handle"):
            handle = getattr(self, handle_name, None)
            if handle is not None and not handle.done:
                handle.cancel()
        # An export may already be writing to a user-selected file; allow that
        # safe write to finish, but suppress callbacks after the page closes.
        self._export_generation += 1
        if self._refresh_job is not None:
            try:
                self.frame.after_cancel(self._refresh_job)
            except tk.TclError:
                pass
            self._refresh_job = None

