"""Manual accounting documents and financial-adjustment trail (Stage 12.2.3)."""
import tkinter as tk
from tkinter import ttk, messagebox
from datetime import date
from pathlib import Path

from rasme_kasebi_persian.core.jalali import format_jalali, jalali_to_gregorian, format_local_jalali_datetime
from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.attachments_dialog import (
    open_attachment_manager, attachment_counts_for_rows, attachment_indicator,
)
from rasme_kasebi_persian.ui.date_field import attach_jalali_calendar
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_header, build_kodkhoda_section,
    configure_kodkhoda_treeview, configure_kodkhoda_tree_rows,
    configure_rtl_combobox, theme_colors, bind_mousewheel_scrolling,
    build_rtl_field_caption,
)
from rasme_kasebi_persian.ui.persian_input import bind_grouped_amount_entry
from rasme_shared_core.financial_setup import CURRENCY_TITLES
from rasme_kasebi_persian.ui.kodkhoda_layout import tree_logical_values
from rasme_shared_core.persian_text import to_standard_digits, to_persian_digits, rtl_money_text, search_matches
from rasme_kasebi_persian.ui.financial_printing import (
    print_invoice_history, print_cash_receipt, print_accounting_journal,
)
from rasme_kasebi_persian.ui.report_output_utils import export_table_to_excel, print_table_report
from rasme_kasebi_persian.ui.report_layout import record_audit_display, root_user_display_name_resolver
from rasme_kasebi_persian.ui.status_highlights import invoice_settlement_tag, configure_invoice_settlement_tags
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen


def _parse_amount(value):
    raw = to_standard_digits(str(value or ""))
    for char in (",", "٬", "،", " ", "\u00a0"):
        raw = raw.replace(char, "")
    if not raw or not raw.isdigit() or int(raw) <= 0:
        raise ValueError("مبلغ باید عدد صحیح و بیشتر از صفر باشد.")
    return int(raw)


def _gregorian_from_jalali(value):
    raw = to_standard_digits(str(value or "")).replace("-", "/").replace(".", "/")
    parts = raw.split("/")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError("تاریخ را به شکل سال/ماه/روز شمسی وارد کنید.")
    year, month, day_value = [int(part) for part in parts]
    return jalali_to_gregorian(year, month, day_value).isoformat()


def _money(value, currency):
    amount = to_persian_digits("{:,.0f}".format(int(value or 0)).replace(",", "٬"))
    return rtl_money_text(amount, CURRENCY_TITLES.get(currency, currency))


def _digits(value):
    return to_standard_digits(str(value or "")).strip()


def _cash_transaction_status_display(transaction):
    item = dict(transaction or {})
    tx_id = str(item.get("id") or "")
    source_id = str(item.get("lifecycle_source_transaction_id") or "")
    replacement_id = str(item.get("lifecycle_replacement_transaction_id") or "")
    event_type = str(item.get("lifecycle_event_type") or "")
    status = str(item.get("status") or "")
    if event_type == "deleted" and source_id == tx_id:
        return "حذف‌شده"
    if event_type == "edited" and source_id == tx_id and status == "reversed":
        return "جایگزین‌شده"
    if event_type == "edited" and replacement_id == tx_id and status == "posted":
        return "نسخه جایگزین"
    if event_type == "edit_failed" and replacement_id == tx_id and status == "posted":
        return "نسخه بازیابی‌شده"
    if status == "reversed":
        return "اصلاح‌شده"
    return "قطعی" if status == "posted" else "پیش‌نویس"


class AccountingDocumentsFrame(object):
    """Standalone journal register for documented accounting adjustments."""

    MANUAL_SOURCE_TYPES = (
        "manual_adjustment", "party_adjustment", "consignment_adjustment", "invoice_adjustment",
    )
    CASH_TRANSACTION_SOURCE_TYPES = ("cash_receipt", "cash_payment")

    COLUMNS = ("status", "credit", "debit", "currency", "description", "date", "number", "attachments")
    HEADINGS = {
        "status": "وضعیت", "credit": "جمع بستانکار", "debit": "جمع بدهکار",
        "currency": "ارز", "description": "شرح سند", "date": "تاریخ", "number": "شماره سند",
    }

    def __init__(self, parent, accounting_service, party_service, sales_service=None,
                 purchase_service=None, consignment_service=None, actor_user_id="",
                 permissions=(), font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", on_close=None, on_edit_cash_transaction=None,
                 data_directory=None, is_main_owner=False):
        self.parent = parent
        self.window = parent.winfo_toplevel()
        self.service = accounting_service
        self.party_service = party_service
        self.sales_service = sales_service
        self.purchase_service = purchase_service
        self.consignment_service = consignment_service
        self.actor_user_id = str(actor_user_id or "")
        self.permissions = set(permissions or ())
        self.can_create = "accounting.create" in self.permissions
        self.can_post = "accounting.post" in self.permissions
        # As agreed for this project, full edit/void/delete controls are limited
        # to the owner and manager roles (both have settings.manage).
        self.can_manage_documents = "settings.manage" in self.permissions
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_close = on_close
        self.on_edit_cash_transaction = on_edit_cash_transaction
        self.data_directory = str(data_directory or "")
        self.is_main_owner_ui = bool(is_main_owner)
        self.rows = {}
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._build()
        self.refresh()

    def _build(self):
        build_kodkhoda_header(
            self.frame, "اسناد حسابداری و تعدیلات مالی", self.font_family,
            self.theme_name, height=UI_METRICS["form_header_height"],
        )
        # Keep the document actions at the top and make them consistent with
        # the larger action controls used on the other operational screens.
        actions = tk.Frame(self.frame, bg=self.colors["background"])
        actions.pack(fill="x", padx=8, pady=(5, 3))
        first_row = tk.Frame(actions, bg=self.colors["background"])
        first_row.pack(fill="x", pady=(0, 3))
        second_row = tk.Frame(actions, bg=self.colors["background"])
        second_row.pack(fill="x")

        def action_button(parent, text, command, primary=False, width=None):
            button = build_kodkhoda_button(
                parent, text, command, self.font_family, self.theme_name,
                primary=primary, width=width,
            )
            button.configure(font=(self.font_family, 9, "bold" if primary else "normal"),
                             padx=12, pady=7)
            return button

        self.new_button = action_button(first_row, "ثبت سند حسابداری جدید",
                                        self.open_new_document, primary=True, width=19)
        self.new_button.pack(side="right", padx=3)
        self.post_button = action_button(first_row, "قطعی‌سازی پیش‌نویس",
                                         self.post_selected, width=17)
        self.post_button.pack(side="right", padx=3)
        self.edit_button = action_button(first_row, "ویرایش سند",
                                         self.edit_selected, width=13)
        self.edit_button.pack(side="right", padx=3)
        self.delete_button = action_button(first_row, "حذف / لغو زنجیره‌ای",
                                           self.delete_or_void_selected, width=19)
        self.delete_button.pack(side="right", padx=3)
        self.detail_button = action_button(first_row, "مشاهده جزئیات سند",
                                           self.show_selected, width=16)
        self.detail_button.pack(side="right", padx=3)

        self.attachments_button = action_button(second_row, "فایل‌های ضمیمه",
                                                self.attach_selected, width=14)
        self.attachments_button.pack(side="right", padx=3)
        self.print_button = action_button(second_row, "چاپ / ذخیره PDF",
                                          self.print_register, width=16)
        self.print_button.pack(side="right", padx=3)
        self.excel_button = action_button(second_row, "Excel",
                                          self.export_register_excel, width=10)
        self.excel_button.pack(side="right", padx=3)
        self.refresh_button = action_button(second_row, "به‌روزرسانی",
                                            self.refresh, width=12)
        self.refresh_button.pack(side="right", padx=3)
        self.purge_chain_button = action_button(
            second_row, "حذف کامل زنجیره (مدیر اصلی)", self.purge_selected_chain, width=25,
        )
        if self.is_main_owner_ui:
            self.purge_chain_button.pack(side="right", padx=3)
        else:
            # Keep the destructive capability absent from every non-owner UI.
            self.purge_chain_button.pack_forget()
        self.close_button = action_button(second_row, "بازگشت",
                                          self.on_close or (lambda: None), width=10)
        self.close_button.pack(side="left", padx=3)

        if not self.can_create:
            self.new_button.configure(state="disabled")
        if not self.can_post:
            self.post_button.configure(state="disabled")
        if not self.can_manage_documents:
            self.edit_button.configure(state="disabled")
            self.delete_button.configure(state="disabled")
        if self.is_main_owner_ui:
            self.purge_chain_button.configure(state="disabled")

        filter_section = build_kodkhoda_section(
            self.frame, "جست‌وجو و پیگیری اسناد", self.font_family, self.theme_name, padx=6, pady=2,
        )
        host = filter_section.content
        host.grid_columnconfigure(0, weight=1)
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(host, textvariable=self.search_var, justify="right",
                                      font=(self.font_family, 9))
        self.search_entry.grid(row=0, column=0, sticky="ew", padx=4, pady=4, ipady=3)
        build_rtl_field_caption(
            host, "شماره سند، شرح یا مرجع مرتبط", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=1, sticky="e", padx=5, pady=4)
        self.search_entry.bind("<KeyRelease>", lambda _event: self.refresh())

        list_section = build_kodkhoda_section(
            self.frame, "فهرست اسناد حسابداری", self.font_family, self.theme_name, padx=6, pady=2,
        )
        table_host = tk.Frame(list_section.content, bg=self.colors["surface"])
        table_host.pack(fill="both", expand=True, padx=3, pady=3)
        style, self.colors = configure_kodkhoda_treeview(
            self.window, self.font_family, self.theme_name, style_prefix="AccountingJournals")
        self.tree = ttk.Treeview(table_host, columns=self.COLUMNS, displaycolumns=self.COLUMNS,
                                 show="headings", style=style, height=12, selectmode="browse")
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        widths = {"status": 85, "credit": 150, "debit": 150, "currency": 75,
                  "description": 310, "date": 115, "number": 145, "attachments": 105}
        self.HEADINGS["attachments"] = "مدارک مستند"
        for key in self.COLUMNS:
            self.tree.heading(key, text=self.HEADINGS[key], anchor="e")
            self.tree.column(key, width=widths[key], minwidth=55,
                             anchor="e" if key not in ("status", "currency") else "center", stretch=True)
        scrollbar = ttk.Scrollbar(table_host, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="left", fill="y")
        self.tree.pack(side="right", fill="both", expand=True)
        self.tree.bind("<Double-1>", self._on_tree_double_click)
        self.tree.bind("<<TreeviewSelect>>", self._on_selection_changed, add="+")
        bind_mousewheel_scrolling(self.tree, table_host, axis="y")

    def _on_tree_double_click(self, event):
        """Open details for the row actually double-clicked, not a stale selection."""
        try:
            row_id = self.tree.identify_row(event.y)
            if row_id:
                self.tree.selection_set(row_id)
                self.tree.focus(row_id)
        except (AttributeError, tk.TclError):
            pass
        self.show_selected()
        return "break"

    def refresh(self):
        if not hasattr(self, "tree"):
            return
        query = self.search_var.get().strip() if hasattr(self, "search_var") else ""
        try:
            documents = self.service.list_journals(limit=1000)
        except Exception as exc:
            messagebox.showerror("اسناد حسابداری", str(exc), parent=self.window)
            return
        for child in self.tree.get_children(""):
            self.tree.delete(child)
        self.rows = {}
        attachment_service = getattr(self.window, "_rasme_attachment_service", None)
        attachment_counts = attachment_counts_for_rows(attachment_service, "accounting_voucher", documents)
        for item in documents:
            if query and not search_matches(query, item.get("journal_no"), item.get("description"),
                                            item.get("source_document_no_snapshot"), item.get("source_id")):
                continue
            full = self.service.get_journal(item["id"])
            debit = sum(int(line["debit_minor"]) for line in full.get("lines", ())) if full else 0
            credit = sum(int(line["credit_minor"]) for line in full.get("lines", ())) if full else 0
            register_status = "قطعی" if item["status"] == "posted" else "پیش‌نویس"
            if item.get("source_type") in self.CASH_TRANSACTION_SOURCE_TYPES and item.get("source_id"):
                try:
                    linked_transaction = self.service.get_cash_transaction(item.get("source_id"))
                    if linked_transaction:
                        register_status = _cash_transaction_status_display(linked_transaction)
                except Exception:
                    # Keep the journal register available even if legacy lifecycle metadata cannot be read.
                    pass
            item["register_status"] = register_status
            self.rows[item["id"]] = item
            self.tree.insert("", "end", iid=item["id"], values=(
                register_status,
                _money(credit, item["currency_code"]), _money(debit, item["currency_code"]),
                CURRENCY_TITLES.get(item["currency_code"], item["currency_code"]),
                item["description"], item["jalali_date"], item["journal_no"],
                attachment_indicator(attachment_counts.get(str(item["id"]), 0)),
            ))
        selected = self.tree.selection()
        if selected and selected[0] not in self.rows:
            self.tree.selection_remove(selected[0])
        self._on_selection_changed()

    def _is_system_owner(self):
        """Fail closed unless the authenticated account is the immutable owner."""
        checker = getattr(self.service, "is_system_owner", None)
        try:
            return bool(checker(self.actor_user_id)) if callable(checker) else False
        except Exception:
            return False

    def _on_selection_changed(self, _event=None):
        """Enable only actions that are safe for the selected journal type."""
        journal_id = self._selected_id() if hasattr(self, "tree") else ""
        journal = self.service.get_journal(journal_id) if journal_id else None
        status = (journal or {}).get("status", "")
        source_type = (journal or {}).get("source_type", "")
        manual = source_type in self.MANUAL_SOURCE_TYPES
        cash_transaction = source_type in self.CASH_TRANSACTION_SOURCE_TYPES
        cash_transaction_reversible = False
        if journal and cash_transaction:
            transaction = self.service.get_cash_transaction(journal.get("source_id", ""))
            cash_transaction_reversible = bool(
                transaction and transaction.get("status") == "posted"
                and not any(
                    str(component.get("component_type") or "").startswith("cheque_")
                    for component in transaction.get("components", ())
                )
            )
        self.detail_button.configure(state="normal" if journal else "disabled")
        self.attachments_button.configure(state="normal" if journal else "disabled")
        if self.is_main_owner_ui:
            self.purge_chain_button.configure(
                state="normal" if journal and self._is_system_owner() and self.data_directory else "disabled")
        self.post_button.configure(
            state="normal" if journal and status == "draft" and self.can_post else "disabled")
        can_edit_manual = bool(journal and self.can_manage_documents and manual
                               and status in ("draft", "posted"))
        can_edit_cash_transaction = bool(
            journal and self.can_manage_documents and cash_transaction
            and status == "posted" and cash_transaction_reversible
            and callable(self.on_edit_cash_transaction) and self._is_system_owner()
        )
        can_edit = can_edit_manual or can_edit_cash_transaction
        self.edit_button.configure(state="normal" if can_edit else "disabled")
        can_void = bool(journal and self.can_manage_documents and (
            (status == "draft" and manual) or
            (status == "posted" and (manual or cash_transaction_reversible))))
        self.delete_button.configure(state="normal" if can_void else "disabled")

    def edit_selected(self):
        if not self.can_manage_documents:
            messagebox.showwarning("ویرایش سند", "ویرایش اسناد فقط با دسترسی مدیر مجموعه یا مدیر اصلی امکان‌پذیر است.", parent=self.window)
            return
        journal_id = self._selected_id()
        journal = self.service.get_journal(journal_id) if journal_id else None
        if not journal:
            messagebox.showinfo("ویرایش سند", "ابتدا یک سند حسابداری را انتخاب کنید.", parent=self.window)
            return
        source_type = journal.get("source_type") or ""
        if source_type in self.CASH_TRANSACTION_SOURCE_TYPES:
            transaction = self.service.get_cash_transaction(journal.get("source_id", ""))
            if not transaction or transaction.get("status") != "posted":
                messagebox.showwarning(
                    "ویرایش سند دریافت / پرداخت",
                    "فقط دریافت یا پرداخت فعال قابل ویرایش است؛ نسخه‌های قبلی در زنجیره باقی می‌مانند.",
                    parent=self.window,
                )
                return
            if any(str(component.get("component_type") or "").startswith("cheque_")
                   for component in transaction.get("components", ())):
                messagebox.showwarning(
                    "ویرایش سند دریافت / پرداخت",
                    "این سند گردش چک دارد؛ برای جلوگیری از ناسازگاری وضعیت چک، از مسیر عمومی قابل ویرایش نیست.",
                    parent=self.window,
                )
                return
            if not self._is_system_owner():
                messagebox.showwarning(
                    "ویرایش سند دریافت / پرداخت",
                    "ویرایش دریافت و پرداخت فقط برای مدیر اصلی فعال است.",
                    parent=self.window,
                )
                return
            if not callable(self.on_edit_cash_transaction):
                messagebox.showwarning(
                    "ویرایش سند دریافت / پرداخت",
                    "مسیر ویرایش عملیات دریافت/پرداخت در دسترس نیست؛ از بخش دریافت یا پرداخت اقدام کنید.",
                    parent=self.window,
                )
                return
            self.on_edit_cash_transaction(
                transaction.get("id") or journal.get("source_id"),
                transaction.get("transaction_type") or ("receipt" if source_type == "cash_receipt" else "payment"),
            )
            return
        if source_type not in self.MANUAL_SOURCE_TYPES:
            messagebox.showwarning(
                "ویرایش سند",
                "این سند به یک عملیات خودکار متصل است. برای حفظ زنجیره، آن را از بخش ثبت‌کنندهٔ اصلی اصلاح کنید.",
                parent=self.window,
            )
            return
        if journal.get("status") == "draft":
            self.open_new_document(journal_id=journal_id)
        elif journal.get("status") == "posted":
            # Manager-level edit permission includes the ability to correct a
            # manual posted journal through the auditable reversal/replacement
            # workflow, even when the separate new-document/post grants are absent.
            if not self.can_post and not self.can_manage_documents:
                messagebox.showwarning("اصلاح سند قطعی", "برای ثبت سند اصلاحی، دسترسی قطعی‌سازی حسابداری لازم است.", parent=self.window)
                return
            self.open_new_document(journal_id=journal_id, revise_posted=True)
        else:
            messagebox.showwarning("ویرایش سند", "وضعیت این سند برای ویرایش پشتیبانی نمی‌شود.", parent=self.window)

    def delete_or_void_selected(self):
        if not self.can_manage_documents:
            messagebox.showwarning("حذف / لغو سند", "این عملیات فقط با دسترسی مدیر مجموعه یا مدیر اصلی امکان‌پذیر است.", parent=self.window)
            return
        journal_id = self._selected_id()
        journal = self.service.get_journal(journal_id) if journal_id else None
        if not journal:
            messagebox.showinfo("حذف / لغو سند", "ابتدا یک سند حسابداری را انتخاب کنید.", parent=self.window)
            return
        source_type = journal.get("source_type", "")
        if journal.get("status") == "draft":
            if source_type not in self.MANUAL_SOURCE_TYPES:
                messagebox.showwarning(
                    "حذف پیش‌نویس", "این پیش‌نویس به یک عملیات دیگر وابسته است و از این صفحه حذف نمی‌شود.",
                    parent=self.window,
                )
                return
            confirm = ask_yes_no(
                "حذف پیش‌نویس",
                "پیش‌نویس {} حذف شود؟ سوابق ممیزی حذف نمی‌شوند و وابستگی‌های عملیاتی بررسی خواهند شد.".format(
                    journal.get("journal_no", "")),
                parent=self.window,
            )
            if not confirm:
                return
            try:
                result = self.service.delete_draft_journal(
                    journal_id, self.actor_user_id, "حذف پیش‌نویس به درخواست مدیر")
            except Exception as exc:
                messagebox.showerror("حذف پیش‌نویس", str(exc), parent=self.window)
                return
            messagebox.showinfo("حذف پیش‌نویس", "پیش‌نویس {} حذف شد.".format(result["journal_no"]), parent=self.window)
            self.refresh()
            return

        if journal.get("status") != "posted":
            messagebox.showwarning("لغو سند", "وضعیت سند قابل لغو نیست.", parent=self.window)
            return
        if source_type not in self.MANUAL_SOURCE_TYPES + self.CASH_TRANSACTION_SOURCE_TYPES:
            if source_type.startswith("cheque_"):
                guidance = "این سند به رویداد چک متصل است؛ اصلاح یا برگشت آن باید از بخش «عملیات چک» انجام شود تا وضعیت چک، سابقه بانکی و سند مالی با هم هماهنگ بمانند."
            else:
                guidance = "این سند خودکار است؛ برای جلوگیری از باقی‌ماندن رکوردهای وابسته، آن را از بخش ثبت‌کنندهٔ اصلی اصلاح یا لغو کنید."
            messagebox.showwarning("لغو زنجیره‌ای سند", guidance, parent=self.window)
            return
        self._open_void_details_dialog(journal)

    def purge_selected_chain(self):
        """Owner-only emergency hard purge after a preview, typed confirmation and backup."""
        if not self.is_main_owner_ui or not self._is_system_owner():
            messagebox.showwarning(
                "حذف کامل زنجیره", "این عملیات فقط برای حساب فعال مدیر اصلی مجاز است.", parent=self.window,
            )
            return
        journal_id = self._selected_id()
        journal = self.service.get_journal(journal_id) if journal_id else None
        if not journal:
            messagebox.showinfo("حذف کامل زنجیره", "ابتدا یک سند حسابداری را انتخاب کنید.", parent=self.window)
            return
        if not self.data_directory:
            messagebox.showerror("حذف کامل زنجیره", "مسیر امن پایگاه داده مشخص نیست؛ حذف متوقف شد.", parent=self.window)
            return
        try:
            from rasme_shared_core.document_chain_purge import OwnerDocumentChainPurgeService
            purge_service = OwnerDocumentChainPurgeService(
                self.data_directory, self.service, self.sales_service, self.purchase_service,
            )
            preview = purge_service.preview(journal_id, self.actor_user_id)
        except Exception as exc:
            messagebox.showerror("بررسی زنجیرهٔ سند", str(exc), parent=self.window)
            return

        dialog = tk.Toplevel(self.window)
        dialog.title("حذف کامل زنجیرهٔ سند — مدیر اصلی")
        dialog.configure(bg=self.colors["background"])
        dialog.transient(self.window)
        dialog.grab_set()
        fit_toplevel_to_screen(dialog, 820, 650, min_width=620, min_height=480)
        host = tk.Frame(dialog, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=14, pady=12)
        tk.Label(
            host,
            text="هشدار: حذف زنجیره‌ای همهٔ پرداخت‌ها/دریافت‌ها و فاکتورهایی را که با یک سند مالی مشترک شده‌اند نیز دربرمی‌گیرد و موجودی انبار به وضعیت پیش از فاکتور برگردانده می‌شود. پیش از اجرا از همهٔ پایگاه‌ها پشتیبان مستقل گرفته می‌شود؛ حساب‌ها، اشخاص، کالاها و تنظیمات اصلی حذف نمی‌شوند. سابقهٔ اضطراری حذف بیرون از دفاتر عملیاتی باقی می‌ماند.",
            bg=self.colors["background"], fg=self.colors["danger"], font=(self.font_family, 10, "bold"),
            wraplength=770, justify="right", anchor="e",
        ).pack(fill="x", pady=(0, 8))
        tk.Label(
            host,
            text="سند: {} | نوع: {} / {} | وضعیت: {} | ردیف‌های شناسایی‌شده: {}".format(
                preview.get("journal_no") or "—", preview.get("source_module") or "—",
                preview.get("source_type") or "—", preview.get("status") or "—",
                preview.get("total_rows", 0)),
            bg=self.colors["background"], fg=self.colors["text"], font=(self.font_family, 9, "bold"),
            wraplength=770, justify="right", anchor="e",
        ).pack(fill="x", pady=4)
        counts_lines = []
        for database_name, tables in (preview.get("counts") or {}).items():
            details = "، ".join("{}: {}".format(table, count) for table, count in tables.items())
            counts_lines.append("{} — {}".format(database_name, details))
        counts_text = "\n".join(counts_lines) or "ردیف مرتبط دیگری شناسایی نشد."
        scope_text = "\nدامنهٔ کامل زنجیره: {} فاکتور، {} سند دریافت/پرداخت، {} تخصیص پیش‌پرداخت و {} تخصیص اعتبار باشگاه".format(
            int(preview.get("affected_invoice_count") or 0),
            int(preview.get("affected_cash_transaction_count") or 0),
            int(preview.get("affected_advance_application_count") or 0),
            int(preview.get("affected_club_credit_count") or 0),
        ) + "\nپرداخت‌های پورسانت واسطه: {}".format(int(preview.get("affected_broker_payment_count") or 0))
        scope_warning = str(preview.get("scope_warning") or "")
        tk.Label(
            host, text="پیش‌نمایش ردیف‌های درگیر:\n" + counts_text + scope_text + ("\n" + scope_warning if scope_warning else ""),
            bg=self.colors["surface"], fg=self.colors["text"], font=(self.font_family, 8),
            wraplength=770, justify="right", anchor="e",
        ).pack(fill="x", pady=6, ipadx=6, ipady=5)
        tk.Label(
            host, text="برای ادامه، شماره سند را دقیقاً وارد کنید:", bg=self.colors["background"],
            fg=self.colors["text"], font=(self.font_family, 9, "bold"), anchor="e",
        ).pack(fill="x", pady=(8, 2))
        typed_var = tk.StringVar(value="")
        typed_entry = ttk.Entry(host, textvariable=typed_var, justify="right", font=(self.font_family, 10))
        typed_entry.pack(fill="x", pady=3, ipady=4)
        tk.Label(
            host, text="علت حذف کامل (حداقل ۱۲ نویسه):", bg=self.colors["background"],
            fg=self.colors["text"], font=(self.font_family, 9, "bold"), anchor="e",
        ).pack(fill="x", pady=(7, 2))
        reason_text = tk.Text(host, height=4, wrap="word", font=(self.font_family, 9),
                              bg=self.colors["surface"], fg=self.colors["text"], undo=True)
        reason_text.pack(fill="both", expand=True, pady=3)
        actions = tk.Frame(host, bg=self.colors["background"])
        actions.pack(fill="x", pady=(10, 0))

        def submit():
            typed = typed_var.get().strip()
            reason = reason_text.get("1.0", "end-1c").strip()
            if _digits(typed).strip() != _digits(preview.get("journal_no")).strip():
                messagebox.showwarning("تأیید حذف", "شماره سند با مقدار نمایش‌داده‌شده مطابقت ندارد.", parent=dialog)
                return
            if len(reason) < 12:
                messagebox.showwarning("علت حذف", "علت حذف باید حداقل ۱۲ نویسه داشته باشد.", parent=dialog)
                return
            confirm = ask_yes_no(
                "تأیید نهایی حذف کامل",
                "زنجیرهٔ سند {} به‌صورت دائمی از فهرست‌های عملیاتی حذف شود؟\n\nپشتیبان اضطراری نگه‌داری می‌شود و این عملیات از مسیر عادی قابل برگشت نیست.".format(
                    preview.get("journal_no") or "—"), parent=dialog,
            )
            if not confirm:
                return
            try:
                result = purge_service.purge(journal_id, self.actor_user_id, typed, reason)
            except Exception as exc:
                messagebox.showerror("حذف کامل زنجیره", str(exc), parent=dialog)
                return
            dialog.destroy()
            warning_text = ""
            if result.get("cleanup_warnings"):
                warning_text = "\nهشدار پاک‌سازی فایل ضمیمه: " + "؛ ".join(result["cleanup_warnings"])
            messagebox.showinfo(
                "حذف کامل زنجیره",
                "زنجیرهٔ سند {} از فهرست‌های عملیاتی حذف شد.\nپشتیبان بازیابی: {}\nگزارش عملیات مدیر اصلی: {}{}".format(
                    result.get("journal_no") or "—", result.get("backup_directory"),
                    result.get("audit_path"), warning_text), parent=self.window,
            )
            self.refresh()

        build_kodkhoda_button(actions, "حذف کامل زنجیره", submit, self.font_family,
                              self.theme_name, primary=True).pack(side="right", padx=4)
        build_kodkhoda_button(actions, "انصراف", dialog.destroy, self.font_family,
                              self.theme_name).pack(side="right", padx=4)
        typed_entry.focus_set()

    def _open_void_details_dialog(self, journal):
        dialog = tk.Toplevel(self.window)
        dialog.title("لغو زنجیره‌ای / خنثی‌سازی اثر سند")
        dialog.configure(bg=self.colors["background"])
        dialog.transient(self.window)
        dialog.grab_set()
        dialog.geometry("610x300")
        fit_toplevel_to_screen(dialog, 610, 300, min_width=480, min_height=240)
        host = tk.Frame(dialog, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=12, pady=12)
        tk.Label(
            host,
            text="سند {} به‌صورت فیزیکی حذف نمی‌شود؛ اثر مالی و زنجیرهٔ مجاز آن با ثبت سند معکوس خنثی می‌شود.".format(
                journal.get("journal_no", "")),
            bg=self.colors["background"], fg=self.colors["text"],
            font=(self.font_family, 9, "bold"), anchor="e", justify="right", wraplength=560,
        ).pack(fill="x", pady=(0, 10))
        date_var = tk.StringVar(value=format_jalali(date.today(), persian_digits=True))
        reason_var = tk.StringVar()
        date_row = tk.Frame(host, bg=self.colors["background"])
        date_row.pack(fill="x", pady=5)
        # Place the caption first on the right; Tk pack(side="right") places
        # each later widget immediately to its left. Both fields stay editable
        # Unicode entries so Persian text and Persian/Arabic digits can be typed.
        date_caption = build_rtl_field_caption(
            date_row, "تاریخ لغو شمسی", self.font_family, 8,
            self.colors["background"], self.colors["text"], bold=True,
        )
        date_caption.pack(side="right", padx=5)
        date_entry = ttk.Entry(date_row, textvariable=date_var, justify="right", font=(self.font_family, 9), width=18)
        date_entry._rasme_persian_convert_digits = True
        date_entry.pack(side="right", padx=5, ipady=3)
        attach_jalali_calendar(date_entry, self.font_family, self.theme_name)
        reason_row = tk.Frame(host, bg=self.colors["background"])
        reason_row.pack(fill="x", pady=5)
        reason_caption = build_rtl_field_caption(
            reason_row, "علت لغو / اصلاح (الزامی)", self.font_family, 8,
            self.colors["background"], self.colors["text"], bold=True,
        )
        reason_caption.pack(side="right", padx=5)
        reason_entry = ttk.Entry(reason_row, textvariable=reason_var, justify="right", font=(self.font_family, 9))
        reason_entry._rasme_persian_convert_digits = True
        reason_entry.pack(side="right", fill="x", expand=True, padx=5, ipady=3)
        actions = tk.Frame(host, bg=self.colors["background"])
        actions.pack(fill="x", pady=(12, 0))

        def submit():
            reason = reason_var.get().strip()
            if not reason:
                messagebox.showwarning("علت لغو", "ثبت علت لغو یا اصلاح الزامی است.", parent=dialog)
                return
            try:
                gregorian = _gregorian_from_jalali(date_var.get())
                if journal.get("source_type") in self.CASH_TRANSACTION_SOURCE_TYPES:
                    result = self.service.reverse_cash_transaction(
                        journal["source_id"], date_var.get().strip(), gregorian,
                        reason, self.actor_user_id,
                    )
                    title = "عملیات {} و زنجیرهٔ دریافت / پرداخت خنثی شد.".format(
                        result.get("transaction_no", journal.get("journal_no", "")))
                else:
                    result = self.service.reverse_journal(
                        journal["id"], date_var.get().strip(), gregorian,
                        reason, self.actor_user_id,
                    )
                    title = "اثر سند {} با سند اصلاحی {} خنثی شد.".format(
                        journal.get("journal_no", ""), result.get("journal_no", ""))
            except Exception as exc:
                messagebox.showerror("لغو زنجیره‌ای سند", str(exc), parent=dialog)
                return
            dialog.destroy()
            messagebox.showinfo("لغو زنجیره‌ای سند", title, parent=self.window)
            self.refresh()

        build_kodkhoda_button(actions, "ثبت لغو و خنثی‌سازی", submit,
                              self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        build_kodkhoda_button(actions, "انصراف", dialog.destroy,
                              self.font_family, self.theme_name).pack(side="right", padx=4)

    def _register_export_data(self):
        columns = tuple(reversed(self.COLUMNS))
        headers = tuple(self.HEADINGS.get(key, "مدارک مستند" if key == "attachments" else key) for key in columns)
        headers += ("ثبت‌کننده", "تاریخ و ساعت ثبت")
        resolver = root_user_display_name_resolver(self.window)
        rows = []
        for iid in self.tree.get_children(""):
            row = tuple(reversed(tree_logical_values(self.tree, iid)))
            actor_name, registered_at = record_audit_display(self.rows.get(iid, {}), resolver)
            rows.append(row + (actor_name, registered_at))
        return headers, rows

    def export_register_excel(self):
        headers, rows = self._register_export_data()
        query = self.search_var.get().strip()
        footer = "جست‌وجو: {} | تعداد اسناد: {}".format(query or "همه", len(rows))
        export_table_to_excel(self.frame, "فهرست اسناد حسابداری", headers, rows, self.colors, footer)

    def print_register(self):
        headers, rows = self._register_export_data()
        query = self.search_var.get().strip()
        summary = "جست‌وجو: {}".format(query or "همه")
        print_table_report(self.frame, "فهرست اسناد حسابداری", headers, rows,
                           self.theme_name, filter_summary=summary, purpose="pdf")

    def attach_selected(self):
        selected = self._selected_id()
        if not selected:
            messagebox.showinfo("فایل‌های ضمیمه", "ابتدا سند حسابداری را انتخاب کنید.", parent=self.window)
            return
        row = self.rows.get(selected, {})
        service = getattr(self.window, "_rasme_attachment_service", None)
        return open_attachment_manager(self.window, service, "accounting_voucher", selected,
            self.actor_user_id, self.font_family, self.theme_name,
            to_persian_digits(row.get("journal_no", "")), on_change=self.refresh)

    def _reference_options(self, ref_type):
        values = {}
        if ref_type == "فاکتور فروش" and self.sales_service:
            for item in self.sales_service.list_invoices(status="تأییدشده"):
                values["{} | {}".format(item.get("document_no", ""), item.get("customer_name_snapshot", ""))] = {
                    "source_module": "sales", "source_type": "invoice_adjustment",
                    "source_id": item["id"], "source_document_no_snapshot": item.get("document_no", ""),
                    "display_name": item.get("document_no", ""),
                }
        elif ref_type == "فاکتور خرید" and self.purchase_service:
            for item in self.purchase_service.list_invoices(status="تأییدشده"):
                values["{} | {}".format(item.get("document_no", ""), item.get("supplier_name_snapshot", ""))] = {
                    "source_module": "purchases", "source_type": "invoice_adjustment",
                    "source_id": item["id"], "source_document_no_snapshot": item.get("document_no", ""),
                    "display_name": item.get("document_no", ""),
                }
        elif ref_type == "طرف حساب" and self.party_service:
            for item in self.party_service.list_parties(status="فعال"):
                label = "{} | {}".format(item.get("party_number", ""), item.get("display_name", ""))
                values[label] = {"source_module": "party", "source_type": "party_adjustment",
                                 "source_id": item["id"], "source_document_no_snapshot": item.get("display_name", ""),
                                 "display_name": item.get("display_name", ""), "party": item}
        elif ref_type == "محموله امانی" and self.consignment_service:
            for item in self.consignment_service.list(status="تأییدشده"):
                label = "{} | {}".format(item.get("document_no", ""), item.get("owner_name_snapshot", ""))
                values[label] = {"source_module": "consignment", "source_type": "consignment_adjustment",
                                 "source_id": item["id"], "source_document_no_snapshot": item.get("document_no", ""),
                                 "display_name": item.get("document_no", ""), "consignment": item}
        return values

    def open_new_document(self, journal_id=None, revise_posted=False):
        existing = self.service.get_journal(journal_id) if journal_id else None
        if journal_id and (not existing or existing.get("source_type") not in self.MANUAL_SOURCE_TYPES):
            messagebox.showwarning("ویرایش سند", "فقط اسناد دستی و تعدیلات مستقل از این مسیر قابل ویرایش هستند.", parent=self.window)
            return
        if existing and not self.can_manage_documents:
            messagebox.showwarning("ویرایش سند", "ویرایش سند فقط در دسترس مدیر مجموعه یا مدیر اصلی است.", parent=self.window)
            return
        # Editing is a separate permission from creating a new journal.
        # A manager can open an existing draft/posted manual journal even if
        # accounting.create or accounting.post were not separately granted.
        if not self.can_create and not (existing and self.can_manage_documents):
            messagebox.showwarning("ویرایش سند", "دسترسی ثبت سند جدید یا مدیریت اسناد برای این عملیات لازم است.", parent=self.window)
            return
        if existing and existing.get("status") == "posted" and not revise_posted:
            messagebox.showwarning("ویرایش سند", "سند قطعی باید از مسیر اصلاح و ثبت سند معکوس اصلاح شود.", parent=self.window)
            return
        if existing and existing.get("status") == "draft" and revise_posted:
            revise_posted = False
        if revise_posted and not self.can_post and not self.can_manage_documents:
            messagebox.showwarning("اصلاح سند قطعی", "دسترسی قطعی‌سازی حسابداری یا مدیریت اسناد لازم است.", parent=self.window)
            return
        is_editing_draft = bool(existing and existing.get("status") == "draft")
        is_revising_posted = bool(existing and existing.get("status") == "posted" and revise_posted)
        dialog = tk.Toplevel(self.window)
        dialog.title("ویرایش پیش‌نویس حسابداری" if is_editing_draft else
                     "اصلاح سند قطعی" if is_revising_posted else "ثبت سند حسابداری")
        dialog.configure(bg=self.colors["background"])
        dialog.transient(self.window)
        dialog.grab_set()
        dialog.geometry("980x700")
        dialog.minsize(760, 560)
        fit_toplevel_to_screen(dialog, 980, 700, min_width=680, min_height=420)
        wrapper = tk.Frame(dialog, bg=self.colors["background"])
        wrapper.pack(fill="both", expand=True, padx=8, pady=8)
        heading_text = ("ویرایش پیش‌نویس {}".format(existing["journal_no"]) if is_editing_draft else
                        "اصلاح سند قطعی {}".format(existing["journal_no"]) if is_revising_posted else
                        "سند حسابداری جدید")
        tk.Label(wrapper, text=heading_text, bg=self.colors["background"], fg=self.colors["text"],
                 font=(self.font_family, 12, "bold"), anchor="e").pack(fill="x", pady=(0, 6))

        meta = build_kodkhoda_section(wrapper, "مشخصات و علت ثبت سند", self.font_family, self.theme_name, padx=5, pady=2)
        body = meta.content
        for col in range(6):
            body.grid_columnconfigure(col, weight=1 if col in (0, 2, 4) else 0)
        date_var = tk.StringVar(value=(existing.get("jalali_date") if existing else
                                       format_jalali(date.today(), persian_digits=True)))
        currency_var = tk.StringVar(value=("ریال" if existing and existing.get("currency_code") == "IRR" else "تومان"))
        desc_var = tk.StringVar(value=(existing.get("description", "") if existing else ""))
        source_to_ref = {
            "manual_adjustment": "بدون مرجع", "invoice_adjustment":
                ("فاکتور فروش" if existing and existing.get("source_module") == "sales" else "فاکتور خرید"),
            "party_adjustment": "طرف حساب", "consignment_adjustment": "محموله امانی",
        }
        ref_type_var = tk.StringVar(value=(source_to_ref.get(existing.get("source_type"), "بدون مرجع")
                                            if existing else "بدون مرجع"))
        ref_var = tk.StringVar()
        date_entry = ttk.Entry(body, textvariable=date_var, justify="right", font=(self.font_family, 9), width=16)
        attach_jalali_calendar(date_entry, self.font_family, self.theme_name)
        date_entry.grid(row=0, column=0, sticky="ew", padx=4, pady=4)
        build_rtl_field_caption(
            body, "تاریخ شمسی", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=1, sticky="e", padx=4)
        currency_combo = ttk.Combobox(body, textvariable=currency_var, values=("تومان", "ریال"),
                                      state="readonly", justify="right", width=12)
        configure_rtl_combobox(currency_combo, self.font_family, 9, self.theme_name, self.colors)
        currency_combo.grid(row=0, column=2, sticky="ew", padx=4, pady=4)
        build_rtl_field_caption(
            body, "واحد پول", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=3, sticky="e", padx=4)
        desc_entry = ttk.Entry(body, textvariable=desc_var, justify="right", font=(self.font_family, 9))
        desc_entry.grid(row=1, column=0, columnspan=5, sticky="ew", padx=4, pady=4)
        build_rtl_field_caption(
            body, "شرح و دلیل سند (الزامی)", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=1, column=5, sticky="e", padx=4)
        ref_type_combo = ttk.Combobox(body, textvariable=ref_type_var,
                                      values=("بدون مرجع", "فاکتور فروش", "فاکتور خرید", "طرف حساب", "محموله امانی"),
                                      state="readonly", justify="right", width=18)
        configure_rtl_combobox(ref_type_combo, self.font_family, 9, self.theme_name, self.colors)
        ref_type_combo.grid(row=2, column=0, sticky="ew", padx=4, pady=4)
        build_rtl_field_caption(
            body, "نوع مرجع", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=2, column=1, sticky="e", padx=4)
        ref_combo = ttk.Combobox(body, textvariable=ref_var, state="readonly", justify="right", width=48)
        configure_rtl_combobox(ref_combo, self.font_family, 9, self.theme_name, self.colors)
        ref_combo.grid(row=2, column=2, columnspan=3, sticky="ew", padx=4, pady=4)
        build_rtl_field_caption(
            body, "مرجع مرتبط", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=2, column=5, sticky="e", padx=4)
        reference_options = {}

        def load_reference(_event=None):
            nonlocal reference_options
            ref_type = ref_type_var.get()
            reference_options = self._reference_options(ref_type)
            if existing:
                source_id = str(existing.get("source_id") or "")
                source_key = next((key for key, value in reference_options.items()
                                   if str(value.get("source_id") or "") == source_id), "")
                if not source_key:
                    source_key = "{} | مرجع قبلی".format(
                        existing.get("source_document_no_snapshot") or source_id or "بدون مرجع")
                    fallback = {
                        "source_module": existing.get("source_module", "manual"),
                        "source_type": existing.get("source_type", "manual_adjustment"),
                        "source_id": source_id,
                        "source_document_no_snapshot": existing.get("source_document_no_snapshot", ""),
                    }
                    if existing.get("source_type") == "party_adjustment" and self.party_service:
                        fallback["party"] = self.party_service.get_party(source_id)
                    if existing.get("source_type") == "consignment_adjustment" and self.consignment_service:
                        fallback["consignment"] = self.consignment_service.get(source_id)
                    reference_options[source_key] = fallback
                ref_var.set(source_key)
            else:
                ref_var.set(next(iter(reference_options)) if reference_options else "")
            ref_combo.configure(values=tuple(reference_options.keys()))

        ref_type_combo.bind("<<ComboboxSelected>>", load_reference)
        load_reference()
        if existing:
            ref_type_combo.configure(state="disabled")
            ref_combo.configure(state="disabled")

        lines_section = build_kodkhoda_section(wrapper, "ردیف‌های سند (بدهکار و بستانکار)",
                                              self.font_family, self.theme_name, padx=5, pady=2)
        lines_body = lines_section.content
        columns = ("party", "credit", "debit", "account", "row")
        headings = {"party": "طرف حساب تفصیلی", "credit": "بستانکار", "debit": "بدهکار",
                    "account": "حساب", "row": "ردیف"}
        style, _ = configure_kodkhoda_treeview(dialog, self.font_family, self.theme_name,
                                               style_prefix="ManualJournalLines")
        line_tree = ttk.Treeview(lines_body, columns=columns, displaycolumns=columns,
                                 show="headings", style=style, height=8, selectmode="browse")
        configure_kodkhoda_tree_rows(line_tree, self.theme_name)
        widths = {"party": 170, "credit": 160, "debit": 160, "account": 280, "row": 48}
        for key in columns:
            line_tree.heading(key, text=headings[key], anchor="e")
            line_tree.column(key, width=widths[key], minwidth=45,
                             anchor="e", stretch=True)
        line_tree.pack(fill="both", expand=True, padx=3, pady=3)
        line_rows = []
        if existing:
            for row in existing.get("lines", ()):
                line_rows.append({
                    "account_id": row["account_id"],
                    "debit_minor": int(row["debit_minor"]),
                    "credit_minor": int(row["credit_minor"]),
                    "party_id": row.get("party_id", ""),
                    "party_name_snapshot": row.get("party_name_snapshot", ""),
                    "description": row.get("description", ""),
                    "source_line_id": row.get("source_line_id", ""),
                    "consignment_id": row.get("consignment_id", ""),
                    "cargo_mark_snapshot": row.get("cargo_mark_snapshot", ""),
                })
        summary_var = tk.StringVar(value="جمع بدهکار: ۰   |   جمع بستانکار: ۰   |   اختلاف: ۰")
        tk.Label(lines_body, textvariable=summary_var, bg=self.colors["surface"], fg=self.colors["navy"],
                 font=(self.font_family, 9, "bold"), anchor="e").pack(fill="x", padx=5, pady=3)

        def render_lines():
            for child in line_tree.get_children(""):
                line_tree.delete(child)
            debit = sum(int(item["debit_minor"]) for item in line_rows)
            credit = sum(int(item["credit_minor"]) for item in line_rows)
            for index, item in enumerate(line_rows, 1):
                account = self.service.get_account(item["account_id"]) or {}
                line_tree.insert("", "end", iid=str(index), values=(
                    item.get("party_name_snapshot") or "—", _money(item["credit_minor"], currency_code()),
                    _money(item["debit_minor"], currency_code()),
                    "{} - {}".format(account.get("account_code", ""), account.get("account_name", "")),
                    to_persian_digits(index),
                ))
            summary_var.set("جمع بدهکار: {}   |   جمع بستانکار: {}   |   اختلاف: {}".format(
                _money(debit, currency_code()), _money(credit, currency_code()),
                _money(abs(debit - credit), currency_code())))

        def currency_code():
            return "IRT" if currency_var.get() == "تومان" else "IRR"

        def add_line():
            if not self.can_create and not (existing and self.can_manage_documents):
                return
            self._open_line_dialog(dialog, line_rows, reference_options.get(ref_var.get()),
                                   currency_code(), render_lines)

        def edit_line():
            selection = line_tree.selection()
            if not selection:
                messagebox.showinfo("ویرایش ردیف", "ابتدا یک ردیف سند را انتخاب کنید.", parent=dialog)
                return
            index = int(selection[0]) - 1
            if 0 <= index < len(line_rows):
                self._open_line_dialog(dialog, line_rows, reference_options.get(ref_var.get()),
                                       currency_code(), render_lines, edit_index=index)

        line_actions = tk.Frame(lines_body, bg=self.colors["surface"])
        line_actions.pack(fill="x", padx=3, pady=3)
        build_kodkhoda_button(line_actions, "افزودن ردیف", add_line,
                              self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        build_kodkhoda_button(line_actions, "ویرایش ردیف انتخاب‌شده", edit_line,
                              self.font_family, self.theme_name).pack(side="right", padx=4)
        def remove_line():
            selection = line_tree.selection()
            if not selection:
                return
            idx = int(selection[0]) - 1
            if 0 <= idx < len(line_rows):
                line_rows.pop(idx)
                render_lines()
        build_kodkhoda_button(line_actions, "حذف ردیف انتخاب‌شده", remove_line,
                              self.font_family, self.theme_name).pack(side="right", padx=4)
        render_lines()

        revision_reason_var = tk.StringVar()
        if is_revising_posted:
            reason_row = tk.Frame(body, bg=self.colors["surface"])
            reason_row.grid(row=3, column=0, columnspan=6, sticky="ew", padx=4, pady=(3, 6))
            reason_entry = ttk.Entry(reason_row, textvariable=revision_reason_var,
                                     justify="right", font=(self.font_family, 9))
            reason_entry.pack(side="right", fill="x", expand=True, padx=4, ipady=3)
            build_rtl_field_caption(
                reason_row, "علت اصلاح سند قطعی (الزامی)", self.font_family, 8,
                self.colors["surface"], self.colors["text"], bold=True,
            ).pack(side="right", padx=4)

        footer = tk.Frame(wrapper, bg=self.colors["background"])
        footer.pack(fill="x", pady=(5, 0))
        def build_payload():
            try:
                gregorian = _gregorian_from_jalali(date_var.get())
            except Exception as exc:
                raise ValueError(str(exc))
            if len(line_rows) < 2:
                raise ValueError("سند باید حداقل دو ردیف داشته باشد.")
            debit = sum(int(item["debit_minor"]) for item in line_rows)
            credit = sum(int(item["credit_minor"]) for item in line_rows)
            if debit <= 0 or debit != credit:
                raise ValueError("جمع بدهکار و بستانکار باید برابر و بزرگ‌تر از صفر باشد.")
            if not desc_var.get().strip():
                raise ValueError("شرح و دلیل ثبت سند الزامی است.")
            reference = reference_options.get(ref_var.get()) or {}
            source_module = reference.get("source_module", existing.get("source_module", "manual") if existing else "manual")
            source_type = reference.get("source_type", existing.get("source_type", "manual_adjustment") if existing else "manual_adjustment")
            source_id = reference.get("source_id", existing.get("source_id", "") if existing else "")
            lines = []
            for item in line_rows:
                row = dict(item)
                account = self.service.get_account(row["account_id"]) or {}
                if source_type == "invoice_adjustment" and not row.get("source_line_id"):
                    row["source_line_id"] = source_id
                if source_type == "consignment_adjustment":
                    row["consignment_id"] = source_id
                elif source_type == "party_adjustment":
                    required = account.get("required_party_role", "")
                    party_ref = reference.get("party") or {}
                    if required and required in party_ref.get("roles", ()) and not row.get("party_id"):
                        row["party_id"] = party_ref["id"]
                        row["party_name_snapshot"] = party_ref.get("display_name", "")
                lines.append(row)
            return {
                "jalali_date": date_var.get().strip(), "gregorian_date": gregorian,
                "currency_code": currency_code(), "description": desc_var.get().strip(),
                "source_module": source_module, "source_type": source_type,
                "source_id": source_id,
                "source_document_no_snapshot": reference.get(
                    "source_document_no_snapshot", existing.get("source_document_no_snapshot", "") if existing else ""),
                "lines": lines,
            }

        def save_draft():
            try:
                payload = build_payload()
                if is_editing_draft:
                    result = self.service.update_draft_journal(existing["id"], payload, self.actor_user_id)
                else:
                    result = self.service.create_draft_journal(payload, self.actor_user_id)
            except Exception as exc:
                messagebox.showerror("ذخیره پیش‌نویس", str(exc), parent=dialog)
                return
            dialog.destroy()
            messagebox.showinfo("سند حسابداری", "پیش‌نویس {} ذخیره شد.".format(result["journal_no"]), parent=self.window)
            self.refresh()

        def save_revision():
            reason = revision_reason_var.get().strip()
            if not reason:
                messagebox.showwarning("علت اصلاح", "علت اصلاح سند قطعی الزامی است.", parent=dialog)
                return
            try:
                payload = build_payload()
                gregorian = _gregorian_from_jalali(date_var.get())
                result = self.service.revise_posted_manual_journal(
                    existing["id"], payload, date_var.get().strip(), gregorian,
                    reason, self.actor_user_id,
                )
            except Exception as exc:
                messagebox.showerror("اصلاح سند قطعی", str(exc), parent=dialog)
                return
            dialog.destroy()
            messagebox.showinfo(
                "اصلاح سند قطعی",
                "سند قبلی با {} خنثی شد و سند اصلاح‌شده {} ثبت شد.".format(
                    result["reversal"]["journal_no"], result["replacement"]["journal_no"]),
                parent=self.window,
            )
            self.refresh()

        def post_now():
            if not self.can_post:
                return
            try:
                payload = build_payload()
                result = self.service.create_posted_manual_journal(payload, self.actor_user_id)
            except Exception as exc:
                messagebox.showerror("ثبت سند حسابداری", str(exc), parent=dialog)
                return
            dialog.destroy()
            messagebox.showinfo("سند حسابداری", "سند {} با موفقیت قطعی شد.".format(result["journal_no"]), parent=self.window)
            self.refresh()

        if is_revising_posted:
            build_kodkhoda_button(footer, "ثبت اصلاحات و خنثی‌سازی سند قبلی", save_revision,
                                  self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        elif self.can_create or (existing and self.can_manage_documents):
            build_kodkhoda_button(footer, "ذخیره تغییرات" if is_editing_draft else "ذخیره پیش‌نویس", save_draft,
                                  self.font_family, self.theme_name, primary=is_editing_draft).pack(side="right", padx=4)
        if self.can_post and not existing:
            build_kodkhoda_button(footer, "ثبت و قطعی‌سازی سند", post_now,
                                  self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        build_kodkhoda_button(footer, "انصراف", dialog.destroy,
                              self.font_family, self.theme_name).pack(side="left", padx=4)

    def _open_line_dialog(self, parent, line_rows, reference, currency, on_added, edit_index=None):
        original_line = dict(line_rows[edit_index]) if edit_index is not None and 0 <= edit_index < len(line_rows) else None
        dialog = tk.Toplevel(parent)
        dialog.title("ویرایش ردیف سند" if original_line is not None else "افزودن ردیف سند")
        dialog.configure(bg=self.colors["background"])
        dialog.transient(parent)
        dialog.grab_set()
        dialog.geometry("610x450")
        fit_toplevel_to_screen(dialog, 610, 450, min_width=480, min_height=300)
        host = tk.Frame(dialog, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=12, pady=12)
        accounts = [item for item in self.service.list_accounts(active_only=True, include_groups=False)
                    if item.get("is_postable")]
        account_map = {"{} - {}".format(item["account_code"], item["account_name"]): item for item in accounts}
        matching_existing_account = next((label for label, item in account_map.items()
                                           if original_line and item.get("id") == original_line.get("account_id")), None)
        initial_account_label = (matching_existing_account if original_line is not None
                                 else (next(iter(account_map)) if account_map else ""))
        account_var = tk.StringVar(value=initial_account_label)
        side_var = tk.StringVar(value=("بستانکار" if original_line and int(original_line.get("credit_minor", 0)) > 0 else "بدهکار"))
        initial_amount = 0
        if original_line:
            initial_amount = int(original_line.get("debit_minor", 0) or original_line.get("credit_minor", 0) or 0)
        amount_var = tk.StringVar(value=to_persian_digits("{:,.0f}".format(initial_amount).replace(",", "٬")) if initial_amount else "")
        desc_var = tk.StringVar(value=(original_line.get("description", "") if original_line else ""))
        party_var = tk.StringVar()
        labels = ["حساب", "سمت مبلغ", "مبلغ", "طرف حساب تفصیلی", "شرح ردیف"]
        widgets = []
        account_combo = ttk.Combobox(host, textvariable=account_var, values=tuple(account_map),
                                     state="readonly", justify="right", font=(self.font_family, 9))
        configure_rtl_combobox(account_combo, self.font_family, 9, self.theme_name, self.colors)
        side_combo = ttk.Combobox(host, textvariable=side_var, values=("بدهکار", "بستانکار"),
                                  state="readonly", justify="right", font=(self.font_family, 9))
        configure_rtl_combobox(side_combo, self.font_family, 9, self.theme_name, self.colors)
        amount_entry = ttk.Entry(host, textvariable=amount_var, justify="right", font=(self.font_family, 9))
        bind_grouped_amount_entry(amount_entry)
        party_combo = ttk.Combobox(host, textvariable=party_var, state="readonly", justify="right",
                                   font=(self.font_family, 9))
        configure_rtl_combobox(party_combo, self.font_family, 9, self.theme_name, self.colors)
        desc_entry = ttk.Entry(host, textvariable=desc_var, justify="right", font=(self.font_family, 9))
        widgets = [account_combo, side_combo, amount_entry, party_combo, desc_entry]
        for index, (label, widget) in enumerate(zip(labels, widgets)):
            build_rtl_field_caption(
                host, label, self.font_family, 8,
                self.colors["background"], self.colors["text"], bold=True,
            ).grid(row=index, column=1, sticky="e", padx=5, pady=8)
            widget.grid(row=index, column=0, sticky="ew", padx=5, pady=8, ipady=3)
        host.grid_columnconfigure(0, weight=1)

        def load_party_choices(_event=None):
            account = account_map.get(account_var.get()) or {}
            role = account.get("required_party_role", "")
            party_map = {}
            if role and self.party_service:
                for item in self.party_service.list_parties(role=role, status="فعال"):
                    party_map["{} - {}".format(item.get("party_number", ""), item.get("display_name", ""))] = item
                # Keep the already-assigned historical party selectable even
                # when it has subsequently become inactive.
                historical_party_id = (original_line or {}).get("party_id", "")
                if historical_party_id and not any(
                        str(item.get("id", "")) == str(historical_party_id) for item in party_map.values()):
                    historical_party = self.party_service.get_party(historical_party_id)
                    if historical_party:
                        party_map["{} - {} (سابقه)".format(
                            historical_party.get("party_number", ""),
                            historical_party.get("display_name", ""))] = historical_party
            party_combo.configure(values=tuple(party_map), state="readonly" if party_map else "disabled")
            party_var.set("")
            preferred_party_id = (original_line or {}).get("party_id", "")
            if not preferred_party_id and reference and reference.get("party"):
                preferred_party_id = reference["party"].get("id", "")
            for label, item in party_map.items():
                if str(item.get("id", "")) == str(preferred_party_id):
                    party_var.set(label)
                    break
            party_combo._party_map = party_map
            party_combo._required_role = role
        account_combo.bind("<<ComboboxSelected>>", load_party_choices)
        load_party_choices()

        def add():
            account = account_map.get(account_var.get())
            if not account:
                messagebox.showwarning("ردیف سند", "یک حساب قابل ثبت انتخاب کنید.", parent=dialog)
                return
            try:
                amount = _parse_amount(amount_var.get())
            except ValueError as exc:
                messagebox.showwarning("مبلغ ردیف", str(exc), parent=dialog)
                return
            party = getattr(party_combo, "_party_map", {}).get(party_var.get())
            if account.get("required_party_role") and not party:
                messagebox.showwarning("طرف حساب تفصیلی", "برای این حساب باید شخص مرتبط را انتخاب کنید.", parent=dialog)
                return
            item = {
                "account_id": account["id"],
                "debit_minor": amount if side_var.get() == "بدهکار" else 0,
                "credit_minor": amount if side_var.get() == "بستانکار" else 0,
                "party_id": (party or {}).get("id", ""),
                "party_name_snapshot": (party or {}).get("display_name", ""),
                "description": desc_var.get().strip(),
            }
            if reference and reference.get("source_type") == "invoice_adjustment":
                item["source_line_id"] = reference["source_id"]
            if reference and reference.get("source_type") == "consignment_adjustment":
                item["consignment_id"] = reference["source_id"]
            if original_line:
                for key in ("source_line_id", "consignment_id", "cargo_mark_snapshot"):
                    if original_line.get(key):
                        item[key] = original_line[key]
                line_rows[edit_index] = item
            else:
                line_rows.append(item)
            on_added()
            dialog.destroy()

        actions = tk.Frame(host, bg=self.colors["background"])
        actions.grid(row=5, column=0, columnspan=2, sticky="ew", pady=10)
        build_kodkhoda_button(actions, "ذخیره ردیف" if original_line is not None else "افزودن ردیف", add,
                              self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        build_kodkhoda_button(actions, "انصراف", dialog.destroy,
                              self.font_family, self.theme_name).pack(side="right", padx=4)

    def _selected_id(self):
        selection = self.tree.selection()
        return selection[0] if selection else ""

    def show_selected(self):
        journal_id = self._selected_id()
        if not journal_id:
            return
        journal = self.service.get_journal(journal_id)
        if not journal:
            return
        dialog = tk.Toplevel(self.window)
        dialog.title("جزئیات سند {}".format(journal["journal_no"]))
        dialog.configure(bg=self.colors["background"])
        dialog.transient(self.window)
        dialog.geometry("920x540")
        fit_toplevel_to_screen(dialog, 920, 540, min_width=660, min_height=360)
        host = tk.Frame(dialog, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=10, pady=10)
        title = "{} | {} | {}".format(journal["journal_no"], journal["jalali_date"], journal["description"])
        tk.Label(host, text=title, bg=self.colors["background"], fg=self.colors["text"],
                 font=(self.font_family, 10, "bold"), anchor="e", justify="right").pack(fill="x", pady=5)
        context = "مرجع: {} {}".format(journal.get("source_document_no_snapshot") or "—",
                                      journal.get("source_id") or "")
        tk.Label(host, text=context, bg=self.colors["background"], fg=self.colors["muted"],
                 font=(self.font_family, 8), anchor="e").pack(fill="x", pady=2)
        if journal.get("source_type") in self.CASH_TRANSACTION_SOURCE_TYPES and journal.get("source_id"):
            try:
                linked_transaction = self.service.get_cash_transaction(journal.get("source_id"))
            except Exception:
                linked_transaction = None
            if linked_transaction:
                lifecycle_status = _cash_transaction_status_display(linked_transaction)
                resolver = root_user_display_name_resolver(self.window)
                creator_name, creator_time = record_audit_display(linked_transaction, resolver)
                tk.Label(host, text="وضعیت دریافت/پرداخت: {} | ثبت‌کننده: {} | زمان ثبت: {}".format(
                    lifecycle_status, creator_name, creator_time), bg=self.colors["background"],
                    fg=self.colors["accent"] if lifecycle_status not in ("حذف‌شده", "جایگزین‌شده") else self.colors["muted"],
                    font=(self.font_family, 8, "bold"), anchor="e", justify="right", wraplength=880).pack(fill="x", pady=2)
                for event in linked_transaction.get("lifecycle_events", ()):
                    actor_id = str(event.get("actor_user_id") or "")
                    try:
                        actor_name = str(resolver(actor_id) or actor_id) if callable(resolver) else (actor_id or "کاربر ثبت‌شده")
                    except Exception:
                        actor_name = actor_id or "کاربر ثبت‌شده"
                    occurred = format_local_jalali_datetime(event.get("occurred_at"), include_seconds=True) or "زمان نامشخص"
                    label = "حذف‌شده" if event.get("event_type") == "deleted" else ("جایگزین‌شده" if event.get("event_type") == "edited" else "ویرایش ناموفق")
                    reason = str(event.get("reason") or "بدون دلیل ثبت‌شده")
                    tk.Label(host, text="سابقهٔ {} | کاربر: {} | زمان: {} | علت: {} | زنجیره: {} ← {}".format(
                        label, actor_name, occurred, reason,
                        event.get("source_transaction_no") or "—",
                        event.get("replacement_transaction_no") or "—"), bg=self.colors["background"],
                        fg=self.colors["muted"], font=(self.font_family, 8), anchor="e",
                        justify="right", wraplength=880).pack(fill="x", pady=1)
        columns = ("party", "description", "credit", "debit", "account", "row")
        tree_host = tk.Frame(host, bg=self.colors["background"])
        tree_host.pack(fill="both", expand=True, pady=5)
        style, _ = configure_kodkhoda_treeview(dialog, self.font_family, self.theme_name,
                                               style_prefix="JournalDetailLines")
        tree = ttk.Treeview(tree_host, columns=columns, displaycolumns=columns, show="headings",
                            style=style, height=12)
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        headings = {"party": "طرف حساب", "description": "شرح ردیف", "credit": "بستانکار",
                    "debit": "بدهکار", "account": "حساب", "row": "ردیف"}
        for key in columns:
            tree.heading(key, text=headings[key], anchor="e")
            tree.column(key, width=150 if key != "account" else 240, anchor="e", stretch=True)
        tree.pack(side="right", fill="both", expand=True)
        for index, item in enumerate(journal.get("lines", ()), 1):
            tree.insert("", "end", values=(
                item.get("party_name_snapshot") or "—", item.get("description") or "—",
                _money(item["credit_minor"], journal["currency_code"]),
                _money(item["debit_minor"], journal["currency_code"]),
                "{} - {}".format(item.get("account_code", ""), item.get("account_name", "")),
                to_persian_digits(index),
            ))
        footer = tk.Frame(host, bg=self.colors["background"])
        footer.pack(fill="x")
        build_kodkhoda_button(
            footer, "چاپ / ذخیره PDF", lambda selected_journal=journal: self._print_journal_document(selected_journal),
            self.font_family, self.theme_name, primary=True,
        ).pack(side="right", padx=4)
        build_kodkhoda_button(footer, "بستن", dialog.destroy,
                              self.font_family, self.theme_name).pack(side="left", padx=4)

    def _print_journal_document(self, journal):
        """Prepare the matching receipt for cash journals, otherwise print the exact journal voucher."""
        journal_id = str((journal or {}).get("id") or "").strip()
        if not journal_id:
            messagebox.showwarning("چاپ سند", "شناسهٔ سند مشخص نیست.", parent=self.window)
            return
        current = self.service.get_journal(journal_id)
        if not current:
            messagebox.showerror("چاپ سند", "سند انتخاب‌شده دیگر در دسترس نیست.", parent=self.window)
            return
        attachment_service = getattr(self.window, "_rasme_attachment_service", None)
        resolver = root_user_display_name_resolver(self.window)
        source_type = str(current.get("source_type") or "")
        try:
            if source_type in self.CASH_TRANSACTION_SOURCE_TYPES:
                transaction_id = str(current.get("source_id") or "").strip()
                transaction = self.service.get_cash_transaction(transaction_id) if transaction_id else None
                expected_type = "receipt" if source_type == "cash_receipt" else "payment"
                if not transaction:
                    messagebox.showerror(
                        "چاپ رسید", "عملیات دریافت/پرداخت مرتبط با این سند پیدا نشد؛ برای جلوگیری از چاپ رسید اشتباه، چاپ انجام نشد.",
                        parent=self.window,
                    )
                    return
                if str(transaction.get("transaction_type") or "") != expected_type:
                    messagebox.showerror(
                        "چاپ رسید", "نوع عملیات دریافت/پرداخت با سند انتخاب‌شده هماهنگ نیست؛ چاپ انجام نشد.",
                        parent=self.window,
                    )
                    return
                html_path = print_cash_receipt(
                    transaction, attachment_service=attachment_service,
                    user_display_name_resolver=resolver, theme_name=self.theme_name, open_preview=False,
                )
                report_title = "رسید {} {}".format("دریافت" if expected_type == "receipt" else "پرداخت", transaction.get("transaction_no") or "")
            else:
                html_path = print_accounting_journal(
                    current, attachment_service=attachment_service,
                    user_display_name_resolver=resolver, theme_name=self.theme_name, open_preview=False,
                )
                report_title = "سند حسابداری {}".format(current.get("journal_no") or "")
            from rasme_kasebi_persian.ui.report_output_utils import save_html_report_as_pdf
            html_document = Path(html_path).read_text(encoding="utf-8")
            save_html_report_as_pdf(
                self.window, report_title, html_document,
                suggested_filename="{}.pdf".format(report_title.replace("/", "-")[:80]),
            )
        except Exception as exc:
            messagebox.showerror("چاپ / ذخیره PDF", "آماده‌سازی چاپ سند با خطا روبه‌رو شد:\n{}".format(exc),
                                 parent=self.window)

    def post_selected(self):
        if not self.can_post:
            return
        journal_id = self._selected_id()
        journal = self.service.get_journal(journal_id) if journal_id else None
        if not journal or journal.get("status") != "draft":
            messagebox.showinfo("قطعی‌سازی سند", "ابتدا یک سند پیش‌نویس را انتخاب کنید.", parent=self.window)
            return
        try:
            result = self.service.post_journal(journal_id, self.actor_user_id)
        except Exception as exc:
            messagebox.showerror("قطعی‌سازی سند", str(exc), parent=self.window)
            return
        messagebox.showinfo("قطعی‌سازی سند", "سند {} قطعی شد.".format(result["journal_no"]), parent=self.window)
        self.refresh()


class InvoiceFinancialHistoryFrame(object):
    """Invoice-by-invoice financial settlement register, including settled invoices."""

    COLUMNS = ("status", "credit", "open", "total", "party", "date", "type", "document")
    HEADINGS = {
        "status": "وضعیت مالی", "credit": "اعتبار / اضافه‌پرداخت", "open": "مانده باز",
        "total": "مبلغ فاکتور", "party": "طرف حساب", "date": "تاریخ",
        "type": "نوع", "document": "شماره فاکتور",
    }

    def __init__(self, parent, accounting_service, sales_service, purchase_service,
                 actor_user_id="", font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", on_close=None,
                 accounting_sync_service=None):
        self.parent = parent
        self.window = parent.winfo_toplevel()
        self.service = accounting_service
        self.sales_service = sales_service
        self.purchase_service = purchase_service
        self.actor_user_id = str(actor_user_id or "")
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_close = on_close
        self.accounting_sync_service = accounting_sync_service or accounting_service
        self.rows = {}
        self.invoices = []
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._sync()
        self._build()
        self.refresh()

    def _sync(self):
        self.sync_error = ""
        try:
            self.accounting_sync_service.sync_operational_documents(
                self.sales_service, self.purchase_service, self.actor_user_id or "system")
        except Exception as exc:
            self.sync_error = str(exc)
            messagebox.showwarning(
                "همگام‌سازی گردش فاکتورها",
                "اطلاعات فاکتورها با دفتر مالی کامل همگام نشد؛ ارقام این گزارش ممکن است به‌روز نباشد.\n\n{}".format(exc),
                parent=self.window,
            )

    def _build(self):
        build_kodkhoda_header(
            self.frame, "گردش مالی فاکتورها", self.font_family,
            self.theme_name, height=UI_METRICS["form_header_height"],
        )
        section = build_kodkhoda_section(
            self.frame, "جست‌وجوی فاکتور و تعیین نوع", self.font_family, self.theme_name, padx=6, pady=2,
        )
        body = section.content
        for col in range(6):
            body.grid_columnconfigure(col, weight=1 if col in (0, 2, 4) else 0)
        self.search_var = tk.StringVar()
        self.type_var = tk.StringVar(value="همه")
        self.type_combo = ttk.Combobox(body, textvariable=self.type_var,
                                       values=("همه", "فاکتور فروش", "فاکتور خرید"),
                                       state="readonly", justify="right", font=(self.font_family, 9), width=16)
        configure_rtl_combobox(self.type_combo, self.font_family, 9, self.theme_name, self.colors)
        self.type_combo.grid(row=0, column=0, sticky="ew", padx=4, pady=4, ipady=2)
        build_rtl_field_caption(
            body, "نوع فاکتور", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=1, sticky="e", padx=4)
        self.search_entry = ttk.Entry(body, textvariable=self.search_var, justify="right",
                                      font=(self.font_family, 9))
        self.search_entry.grid(row=0, column=2, columnspan=3, sticky="ew", padx=4, pady=4, ipady=2)
        build_rtl_field_caption(
            body, "شماره فاکتور، نام طرف حساب یا شرح", self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=5, sticky="e", padx=4)
        self.type_combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        self.search_entry.bind("<KeyRelease>", lambda _event: self.refresh())

        list_section = build_kodkhoda_section(
            self.frame, "وضعیت مالی همه فاکتورهای قطعی", self.font_family, self.theme_name, padx=6, pady=2,
        )
        host = tk.Frame(list_section.content, bg=self.colors["surface"])
        host.pack(fill="both", expand=True, padx=3, pady=3)
        style, self.colors = configure_kodkhoda_treeview(
            self.window, self.font_family, self.theme_name, style_prefix="InvoiceFinancialRegister")
        self.tree = ttk.Treeview(host, columns=self.COLUMNS, displaycolumns=self.COLUMNS,
                                 show="headings", style=style, height=15, selectmode="browse")
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        configure_invoice_settlement_tags(self.tree)
        widths = {"status": 105, "credit": 175, "open": 160, "total": 160,
                  "party": 220, "date": 112, "type": 105, "document": 155}
        for key in self.COLUMNS:
            self.tree.heading(key, text=self.HEADINGS[key], anchor="e")
            self.tree.column(key, width=widths[key], minwidth=50,
                             anchor="e" if key not in ("status", "type") else "center", stretch=True)
        scrollbar = ttk.Scrollbar(host, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="left", fill="y")
        self.tree.pack(side="right", fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda _event: self.show_selected_history())
        bind_mousewheel_scrolling(self.tree, host, axis="y")

        footer = tk.Frame(self.frame, bg=self.colors["background"])
        footer.pack(fill="x", padx=8, pady=5)
        self.detail_button = build_kodkhoda_button(
            footer, "مشاهده زنجیره دریافت و پرداخت فاکتور", self.show_selected_history,
            self.font_family, self.theme_name, primary=True)
        self.detail_button.pack(side="right", padx=4)
        self.print_button = build_kodkhoda_button(
            footer, "چاپ / ذخیره PDF", self.print_register, self.font_family, self.theme_name)
        self.print_button.pack(side="right", padx=4)
        self.excel_button = build_kodkhoda_button(
            footer, "Excel", self.export_register_excel, self.font_family, self.theme_name)
        self.excel_button.pack(side="right", padx=4)
        self.refresh_button = build_kodkhoda_button(
            footer, "به‌روزرسانی", self.refresh, self.font_family, self.theme_name)
        self.refresh_button.pack(side="right", padx=4)
        self.close_button = build_kodkhoda_button(
            footer, "بازگشت", self.on_close or (lambda: None), self.font_family, self.theme_name)
        self.close_button.pack(side="left", padx=4)

    def _register_export_data(self):
        columns = tuple(reversed(self.COLUMNS))
        headers = tuple(self.HEADINGS[key] for key in columns) + ("ثبت‌کننده", "تاریخ و ساعت ثبت")
        resolver = root_user_display_name_resolver(self.window)
        rows = []
        for iid in self.tree.get_children(""):
            item = self.rows.get(iid, {})
            invoice = item.get("invoice", {})
            actor_name, registered_at = record_audit_display(invoice, resolver)
            rows.append(tuple(reversed(tree_logical_values(self.tree, iid))) + (actor_name, registered_at))
        return headers, rows

    def export_register_excel(self):
        headers, rows = self._register_export_data()
        summary = "نوع فاکتور: {} | جست‌وجو: {} | تعداد: {}".format(
            self.type_var.get(), self.search_var.get().strip() or "همه", len(rows))
        export_table_to_excel(self.frame, "گردش مالی فاکتورها", headers, rows, self.colors, summary)

    def print_register(self):
        headers, rows = self._register_export_data()
        summary = "نوع فاکتور: {} | جست‌وجو: {}".format(
            self.type_var.get(), self.search_var.get().strip() or "همه")
        print_table_report(self.frame, "گردش مالی فاکتورها", headers, rows,
                           self.theme_name, filter_summary=summary, purpose="pdf")

    def refresh(self):
        if not hasattr(self, "tree"):
            return
        query = self.search_var.get().strip()
        kind = self.type_var.get()
        invoices = []
        if kind in ("همه", "فاکتور فروش") and self.sales_service:
            for item in self.sales_service.list_invoices(search=query, status="تأییدشده"):
                invoices.append(("sales_invoice", "فاکتور فروش", item))
        if kind in ("همه", "فاکتور خرید") and self.purchase_service:
            for item in self.purchase_service.list_invoices(search=query, status="تأییدشده"):
                invoices.append(("purchase_invoice", "فاکتور خرید", item))
        for child in self.tree.get_children(""):
            self.tree.delete(child)
        self.rows = {}
        self.invoices = []
        for document_type, label, invoice in invoices:
            currency = str(invoice.get("base_currency") or "IRT")
            try:
                history = self.service.get_document_financial_history(document_type, invoice["id"], currency)
            except Exception:
                continue
            position = history["position"]
            open_minor = int(position["open_balance_minor"])
            credit_minor = int(position["credit_balance_minor"])
            if open_minor:
                status = "دارای مانده"
            elif credit_minor:
                status = "دارای اعتبار"
            else:
                status = "تسویه‌شده"
            item = {
                "document_type": document_type, "type_label": label, "invoice": invoice,
                "history": history, "open_minor": open_minor, "credit_minor": credit_minor,
            }
            self.rows[str(invoice["id"])] = item
            self.invoices.append(item)
            settlement_tag = invoice_settlement_tag(status)
            self.tree.insert("", "end", iid=str(invoice["id"]), values=(
                status, _money(credit_minor, currency), _money(open_minor, currency),
                _money(invoice.get("final_amount_minor", 0), currency),
                invoice.get("customer_name_snapshot") or invoice.get("supplier_name_snapshot") or "—",
                invoice.get("jalali_date", ""), label, invoice.get("document_no", ""),
            ), tags=((settlement_tag,) if settlement_tag else ()))

    def show_selected_history(self):
        selection = self.tree.selection()
        if not selection:
            messagebox.showinfo("گردش مالی فاکتور", "ابتدا یک فاکتور را انتخاب کنید.", parent=self.window)
            return
        item = self.rows.get(selection[0])
        if not item:
            return
        history = self.service.get_document_financial_history(
            item["document_type"], item["invoice"]["id"], item["invoice"].get("base_currency") or "IRT")
        document = history["document"]
        position = history["position"]
        currency = document["currency_code"]
        dialog = tk.Toplevel(self.window)
        dialog.title("زنجیره مالی فاکتور {}".format(document["document_no_snapshot"]))
        dialog.configure(bg=self.colors["background"])
        dialog.transient(self.window)
        dialog.geometry("1060x620")
        dialog.minsize(800, 500)
        fit_toplevel_to_screen(dialog, 1060, 620, min_width=740, min_height=400)
        wrapper = tk.Frame(dialog, bg=self.colors["background"])
        wrapper.pack(fill="both", expand=True, padx=10, pady=10)
        title = "{} {} | {}".format(item["type_label"], document["document_no_snapshot"], document["party_name_snapshot"])
        tk.Label(wrapper, text=title, bg=self.colors["background"], fg=self.colors["text"],
                 font=(self.font_family, 11, "bold"), anchor="e").pack(fill="x", pady=4)
        summary = "مبلغ فاکتور: {}    |    مانده باز: {}    |    اعتبار / اضافه‌پرداخت: {}".format(
            _money(document["original_amount_minor"], currency),
            _money(position["open_balance_minor"], currency),
            _money(position["credit_balance_minor"], currency))
        tk.Label(wrapper, text=summary, bg=self.colors["background"], fg=self.colors["navy"],
                 font=(self.font_family, 9, "bold"), anchor="e").pack(fill="x", pady=4)

        # A single chronological event list shows cash, advance applications,
        # returns and manual adjustments without duplicating cash journal rows.
        events = []
        for row in history["journals"]:
            source_type = row.get("source_type", "")
            if source_type in ("receivable_invoice", "payable_invoice"):
                event_type = "ثبت اولیه فاکتور"
            elif source_type in ("receivable_return", "payable_return"):
                event_type = "برگشت از فاکتور"
            elif source_type in ("invoice_adjustment",):
                event_type = "سند تعدیلی مرتبط با فاکتور"
            elif source_type == "reversal":
                event_type = "سند اصلاحی مرتبط"
            elif source_type in ("financial_transaction", "advance_application"):
                continue
            else:
                event_type = "سند حسابداری مرتبط"
            amount = sum(int(line["debit_minor"]) for line in row.get("lines", ()))
            events.append((row.get("gregorian_date", ""), row.get("jalali_date", ""),
                           event_type, row.get("journal_no", ""), amount,
                           "قطعی", row.get("description", "")))
        for row in history["cash_allocations"]:
            kind = "دریافت وجه" if row["transaction_type"] == "receipt" else "پرداخت وجه"
            status = "اصلاح‌شده" if row["transaction_status"] == "reversed" else "قطعی"
            method = {"cash": "نقدی", "card_terminal": "کارت‌خوان", "bank_transfer": "واریز بانکی", "other": "سایر"}.get(row["method_code"], row["method_code"])
            detail = "روش: {} | پیگیری: {} | سند حسابداری: {}".format(
                method, row.get("reference_no") or "—", row.get("journal_no") or "—")
            events.append((row.get("transaction_date", ""), row.get("jalali_date", ""),
                           kind, row.get("transaction_no", ""), int(row["amount_minor"]), status, detail))
        for row in history["advance_applications"]:
            events.append((row.get("gregorian_date", ""), row.get("jalali_date", ""),
                           "تخصیص پیش‌دریافت / پیش‌پرداخت", row.get("journal_no", ""),
                           int(row["amount_minor"]), "اصلاح‌شده" if row.get("journal_status") == "reversed" else "قطعی",
                           row.get("journal_description", "")))
        events.sort(key=lambda entry: (entry[0], entry[3]), reverse=True)
        columns = ("detail", "status", "amount", "number", "type", "date")
        headings = {"detail": "شرح و جزئیات", "status": "وضعیت", "amount": "مبلغ",
                    "number": "شماره عملیات / سند", "type": "نوع رویداد", "date": "تاریخ"}
        table_host = tk.Frame(wrapper, bg=self.colors["background"])
        table_host.pack(fill="both", expand=True, pady=5)
        style, _ = configure_kodkhoda_treeview(dialog, self.font_family, self.theme_name,
                                               style_prefix="InvoiceFinancialEventChain")
        tree = ttk.Treeview(table_host, columns=columns, displaycolumns=columns,
                            show="headings", style=style, height=16)
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        widths = {"detail": 330, "status": 95, "amount": 160, "number": 170, "type": 180, "date": 110}
        for key in columns:
            tree.heading(key, text=headings[key], anchor="e")
            tree.column(key, width=widths[key], anchor="e" if key not in ("status", "type") else "center", stretch=True)
        scrollbar = ttk.Scrollbar(table_host, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="left", fill="y")
        tree.pack(side="right", fill="both", expand=True)
        for index, event in enumerate(events, 1):
            tree.insert("", "end", iid=str(index), values=(
                event[6], event[5], _money(event[4], currency), event[3], event[2], event[1]))
        if not events:
            tree.insert("", "end", values=("هیچ گردش مالی یا سند مرتبطی ثبت نشده است.", "—", "—", "—", "—", "—"))
        actions = tk.Frame(wrapper, bg=self.colors["background"])
        actions.pack(fill="x", pady=4)
        build_kodkhoda_button(actions, "چاپ / ذخیره PDF", lambda: self._print_history(history, item["type_label"]),
                              self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        event_headers = ("تاریخ", "نوع رویداد", "شماره عملیات / سند", "مبلغ", "وضعیت", "شرح و جزئیات")
        event_rows = [(event[1], event[2], event[3], _money(event[4], currency), event[5], event[6])
                      for event in events]
        build_kodkhoda_button(
            actions, "Excel", lambda: export_table_to_excel(
                dialog, "گردش مالی فاکتور", event_headers, event_rows, self.colors,
                "فاکتور {} | مبلغ اولیه: {} | مانده باز: {} | اعتبار: {}".format(
                    document["document_no_snapshot"], _money(document["original_amount_minor"], currency),
                    _money(position["open_balance_minor"], currency), _money(position["credit_balance_minor"], currency))),
            self.font_family, self.theme_name).pack(side="right", padx=4)
        build_kodkhoda_button(actions, "بستن", dialog.destroy,
                              self.font_family, self.theme_name).pack(side="left", padx=4)

    def _print_history(self, history, title):
        try:
            source_doc = history.get("document", {}) if isinstance(history, dict) else {}
            source_type = (source_doc.get("document_type") or source_doc.get("source_type") or "")
            if source_type not in ("sales_invoice", "purchase_invoice"):
                source_type = "sales_invoice" if "فروش" in str(title) else ("purchase_invoice" if "خرید" in str(title) else None)
            attachment_service = getattr(self.window, "_rasme_attachment_service", None)
            resolver = root_user_display_name_resolver(self.window)
            html_path = print_invoice_history(
                history, title, attachment_service=attachment_service,
                entity_type=source_type, user_display_name_resolver=resolver, open_preview=False,
            )
            html_document = Path(html_path).read_text(encoding="utf-8")
            from rasme_kasebi_persian.ui.report_output_utils import save_html_report_as_pdf
            doc = history.get("document", {}) if isinstance(history, dict) else {}
            doc_no = str(doc.get("document_no_snapshot") or "گردش_مالی_فاکتور")
            save_html_report_as_pdf(
                self.window, "چاپ گردش مالی", html_document,
                suggested_filename="گردش_مالی_{}.pdf".format(doc_no),
            )
        except Exception as exc:
            messagebox.showerror("چاپ گردش مالی", str(exc), parent=self.window)
