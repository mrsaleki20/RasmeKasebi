"""Receipt/payment UI wired to the double-entry accounting ledger (Stage 12.2.2)."""
from rasme_kasebi_persian.ui.attachments_dialog import (
    open_attachment_manager, attachment_counts_for_rows, attachment_indicator,
)
import tkinter as tk
import time
from rasme_kasebi_persian.ui.responsive_treeview import make_treeview_responsive
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen
from tkinter import ttk, messagebox, filedialog, simpledialog
from datetime import date

from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no

from rasme_kasebi_persian.core.jalali import format_jalali, jalali_to_gregorian, format_local_jalali_datetime
from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_header, build_kodkhoda_section,
    configure_kodkhoda_treeview, configure_kodkhoda_tree_rows,
    configure_rtl_combobox, theme_colors, bind_mousewheel_scrolling,
    build_rtl_field_caption, build_rtl_caption_button,
)
from rasme_kasebi_persian.ui.persian_input import bind_grouped_amount_entry
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_kasebi_persian.ui.searchable_record_picker import (
    SearchableRecordPicker, open_party_quick_add,
)
from rasme_shared_core.financial_setup import CURRENCY_TITLES
from rasme_shared_core.persian_text import (
    to_standard_digits, to_persian_digits, rtl_money_text, rtl_quantity_text, search_matches,
    rtl_isolated_text_run, bind_persian_input,
)
from rasme_shared_core.sales import format_cargo_mark_display, format_public_cargo_mark_display
from rasme_kasebi_persian.ui.financial_printing import print_cash_receipt, print_invoice_history
from rasme_kasebi_persian.ui.report_output_utils import export_table_to_excel
from rasme_kasebi_persian.ui.report_layout import record_audit_display
from rasme_kasebi_persian.ui.jalali_date_picker import JalaliCalendarPopup
from rasme_shared_core.iran_banks import IRANIAN_BANKS
from rasme_shared_core.cheques import ChequeValidationError


_METHODS = {
    "نقدی": "cash",
    "کارت‌خوان": "card_terminal",
    "واریز بانکی": "bank_transfer",
    "سایر روش‌های وصول‌شده": "other",
}


def _parse_amount(value):
    raw = to_standard_digits(str(value or ""))
    for char in (",", "٬", "،", " ", "\u00a0"):
        raw = raw.replace(char, "")
    if not raw or not raw.isdigit():
        raise ValueError("مبلغ را با ارقام صحیح وارد کنید.")
    value = int(raw)
    if value <= 0:
        raise ValueError("مبلغ باید بیشتر از صفر باشد.")
    return value


def _parse_optional_amount(value):
    raw = to_standard_digits(str(value or ""))
    for char in (",", "٬", "،", " ", "\u00a0"):
        raw = raw.replace(char, "")
    if not raw:
        return 0
    if not raw.isdigit():
        raise ValueError("مبلغ هر بخش باید عدد صحیح باشد.")
    return int(raw)


def _parse_jalali(value):
    raw = to_standard_digits(str(value or "")).replace("-", "/").replace(".", "/")
    parts = raw.split("/")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError("تاریخ باید به شکل سال/ماه/روز شمسی وارد شود.")
    year, month, day_value = [int(part) for part in parts]
    return jalali_to_gregorian(year, month, day_value).isoformat()


def _parse_jalali_date(value):
    """Validate a Jalali date and return its Gregorian ISO value."""
    return _parse_jalali(value)


def _commission_rate_display_for_invoice_line(line, invoice=None):
    """Display source contract and invoice-specific owner/broker rates for one item."""
    line = dict(line or {})
    invoice = dict(invoice or {})
    allocations = line.get("allocations") or []
    contract_values = []
    has_consignment = False
    for allocation in allocations:
        if not isinstance(allocation, dict) or str(allocation.get("source_type_snapshot") or "") != "امانی":
            continue
        has_consignment = True
        mode = str(allocation.get("commission_mode") or "بدون قرارداد")
        value = str(allocation.get("commission_value") or "").strip()
        if mode == "درصد از فروش خالص" and value:
            display = to_persian_digits(value) + "٪"
        elif mode not in ("", "بدون قرارداد") and value:
            display = "{}: {}".format(mode, to_persian_digits(value))
        else:
            display = mode or "بدون قرارداد"
        if display not in contract_values:
            contract_values.append(display)
    contract_text = " / ".join(contract_values) if contract_values else ("قرارداد نامشخص" if has_consignment else "بدون حق‌العمل")
    owner_override = str(line.get("owner_commission_rate_percent") or "").strip()
    if owner_override:
        owner_text = "قرارداد {} ← این فاکتور {}٪".format(contract_text, to_persian_digits(owner_override))
    else:
        owner_text = contract_text

    if not invoice.get("broker_party_id"):
        broker_text = "بدون واسطه‌گر"
    else:
        broker_rate = str(line.get("broker_rate_percent") or "").strip()
        if broker_rate:
            broker_text = "اختصاصی {}٪".format(to_persian_digits(broker_rate))
        else:
            default_rate = str(invoice.get("broker_rate_percent") or "").strip()
            broker_text = "پیش‌فرض {}٪".format(to_persian_digits(default_rate)) if default_rate else "نرخ پیش‌فرض پرونده"
    return owner_text, broker_text


def _commission_entry_rate_display(entry):
    """Rate history label for the owner-facing commission record (never broker data)."""
    entry = dict(entry or {})
    mode = str(entry.get("contract_commission_mode_snapshot") or entry.get("commission_mode") or "بدون قرارداد")
    raw_value = entry.get("contract_commission_value_snapshot")
    if raw_value in (None, ""):
        raw_value = entry.get("commission_value")
    if raw_value in (None, ""):
        original = "—"
    elif mode == "درصد از فروش خالص":
        original = to_persian_digits(str(raw_value)) + "٪"
    else:
        original = "{}: {}".format(mode, to_persian_digits(str(raw_value)))
    override = str(entry.get("invoice_override_rate_percent") or "").strip()
    if override:
        return "قرارداد {} ← این فاکتور {}٪".format(original, to_persian_digits(override))
    return original


def _transaction_lifecycle_status(record):
    """A clear Persian status for active, deleted, corrected, and replacement records."""
    item = dict(record or {})
    tx_id = str(item.get("id") or item.get("transaction_id") or "")
    source_id = str(item.get("lifecycle_source_transaction_id") or "")
    replacement_id = str(item.get("lifecycle_replacement_transaction_id") or "")
    event_type = str(item.get("lifecycle_event_type") or "")
    ledger_status = str(item.get("status") or item.get("transaction_status") or "")
    if event_type == "deleted" and source_id == tx_id:
        return "حذف‌شده"
    if event_type == "edited":
        if source_id == tx_id and ledger_status == "reversed":
            return "جایگزین‌شده"
        if replacement_id == tx_id and ledger_status == "posted":
            return "نسخه جایگزین"
    if event_type == "edit_failed":
        if replacement_id == tx_id and ledger_status == "posted":
            return "نسخه بازیابی‌شده"
        if source_id == tx_id and ledger_status == "reversed":
            return "ویرایش ناموفق؛ بررسی زنجیره"
    if ledger_status == "reversed":
        return "اصلاح‌شده"
    return "قطعی"


def _fit_financial_tree(tree, preferred_widths=None, min_width=48):
    """Fit every receive/payment table without leaving a blank native column.

    Tk displays Treeview columns from left to right, so the last displayed
    column is the RTL leading column on the physical right.  It consumes spare
    viewport width and is explicitly right-aligned; all other columns retain
    their configured alignment and width preference.
    """
    # The shared Treeview adapter reads this at insertion time. Keep the scope
    # limited to receive/payment tables instead of changing unrelated screens.
    tree._financial_force_rtl_isolation = True
    try:
        all_columns = tuple(tree.tk.splitlist(tree.cget("columns")))
        display = tuple(tree.tk.splitlist(tree.cget("displaycolumns")))
    except Exception:
        all_columns = tuple(tree.cget("columns") or ())
        display = tuple(tree.cget("displaycolumns") or ())
    if not display or display == ("#all",):
        visible = all_columns
    else:
        visible = tuple(column for column in display if column in all_columns)
    if not visible:
        return None

    preferred_widths = preferred_widths or {}
    widths = {}
    anchors = {}
    for column in visible:
        try:
            current_width = int(tree.column(column, "width") or 100)
        except Exception:
            current_width = 100
        widths[column] = max(min_width, int(preferred_widths.get(column) or current_width))
        try:
            anchors[column] = str(tree.column(column, "anchor") or "e")
        except Exception:
            anchors[column] = "e"
    # Tk lays displayed columns out left-to-right; the final displayed column
    # is therefore the rightmost/first-read column in the Persian interface.
    rtl_leading_column = visible[-1]
    anchors[rtl_leading_column] = "e"
    return make_treeview_responsive(
        tree, widths, min_width=min_width, anchors=anchors,
        fill_column=rtl_leading_column, visible_columns=visible,
    )


def _pack_tree_with_vertical_scrollbar(tree, parent, **pack_options):
    """Pack a Treeview with a persistent vertical scrollbar on its left edge."""
    tree._financial_force_rtl_isolation = True
    scrollbar = ttk.Scrollbar(parent, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="left", fill="y")
    tree.pack(side="right", fill="both", expand=True, **pack_options)
    _fit_financial_tree(tree)
    return scrollbar


def _money_number(value):
    """Format only the numeric portion; the currency unit is a separate Tk widget."""
    return to_persian_digits("{:,.0f}".format(int(value or 0)).replace(",", "٬"))


def _money(value, currency):
    """Return a number-first amount with explicit RTL/LTR boundaries for classic Tk."""
    # Table cells and historic documents continue using a combined text value.
    # Summary cards use _money_number() and a separate currency Label instead.
    return rtl_money_text(
        _money_number(value), CURRENCY_TITLES.get(currency, currency),
    )


def calculate_party_balance_preview(transaction_type, target, party_roles, balances, amount_minor,
                                    owner_cost_minor=0, owner_deduction=False):
    """Calculate the signed party balance before and after a receipt/payment.

    ``balances`` contains positive normal-side balances keyed by account code.
    Positive/negative wording is intentionally role-specific so a payable is
    never presented as a receivable (or vice versa).
    """
    roles = set(party_roles or ())
    amount = max(0, int(amount_minor or 0))
    values = {str(key): int(value or 0) for key, value in dict(balances or {}).items()}

    if transaction_type == "receipt" and "customer" in roles:
        current = values.get("1130", 0) - values.get("2300", 0) - values.get("2310", 0)
        final = current - amount
        positive, negative = "طلب فروشگاه از مشتری", "اعتبار / پیش‌دریافت مشتری"
        effect_label = "جمع دریافتی از صندوق، بانک و چک"
        note = "مانده خالص با احتساب طلب مشتری و پیش‌دریافت‌های قبلی محاسبه شده است."
    elif transaction_type == "receipt":
        current = values.get("2310", 0)
        final = current + amount
        positive = negative = "پیش‌دریافت / بستانکاری شخص نزد فروشگاه"
        effect_label = "جمع دریافتی از صندوق، بانک و چک"
        note = "دریافت تخصیص‌نیافته به‌عنوان پیش‌دریافت شخص در مانده نهایی منظور شده است."
    elif target == "صاحب بار" or (target == "پیش‌پرداخت به شخص" and "cargo_owner" in roles):
        current = values.get("2200", 0) - values.get("1190", 0)
        final = current - amount
        positive, negative = "طلب صاحب بار از فروشگاه", "پیش‌پرداخت فروشگاه به صاحب بار"
        effect_label = "جمع پرداختی از صندوق، بانک و چک"
        note = "مانده خالص طلب صاحب بار پس از کسر پیش‌پرداخت‌ها محاسبه شده است."
    elif target == "تأمین‌کننده" or (target == "پیش‌پرداخت به شخص" and "supplier" in roles):
        current = values.get("2100", 0) - values.get("1170", 0) - values.get("1190", 0)
        final = current - amount
        positive, negative = "بدهی فروشگاه به تأمین‌کننده", "پیش‌پرداخت فروشگاه به تأمین‌کننده"
        effect_label = "جمع پرداختی از صندوق، بانک و چک"
        note = "مانده خالص تأمین‌کننده پس از کسر پیش‌پرداخت‌های قبلی محاسبه شده است."
    elif target == "پیش‌پرداخت به شخص":
        current = values.get("1190", 0)
        final = current + amount
        positive = negative = "پیش‌پرداخت فروشگاه به شخص"
        effect_label = "جمع پرداختی از صندوق، بانک و چک"
        note = "مبلغ این عملیات به مانده پیش‌پرداخت شخص اضافه می‌شود."
    elif target == "هزینه دیگر" and owner_deduction:
        current = values.get("2200", 0) - values.get("1190", 0)
        applied = max(0, int(owner_cost_minor or 0))
        final = current - applied
        positive, negative = "طلب صاحب بار از فروشگاه", "پیش‌پرداخت فروشگاه به صاحب بار"
        effect_label = "مبلغ هزینه کسرشده از طلب صاحب بار"
        note = "فقط مبلغی که از طلب صاحب بار کسر می‌شود در مانده نهایی اثر دارد."
    else:
        return None

    # The caller formats values using the active document currency.
    effect_amount = max(0, int(owner_cost_minor or 0)) if owner_deduction else amount
    return {
        "current_minor": int(current),
        "effect_minor": int(effect_amount),
        "final_minor": int(final),
        "positive_label": positive, "negative_label": negative,
        "effect_label": effect_label, "note": note,
    }


class FinancialTransactionFrame(object):
    """One operational screen for receiving or paying money and allocating it."""

    DOC_COLUMNS = ("amount_unit", "balance", "date", "document", "row")
    DOC_HEADINGS = {"amount_unit": "واحد پول", "balance": "مانده باز", "date": "تاریخ", "document": "شماره سند", "row": "ردیف"}
    ALLOC_COLUMNS = ("amount_unit", "amount", "document", "row")
    ALLOC_HEADINGS = {"amount_unit": "واحد پول", "amount": "مبلغ تخصیص", "document": "سند مقصد", "row": "ردیف"}
    TX_COLUMNS = ("status", "amount_unit", "amount", "party", "kind", "date", "number", "attachments")
    TX_HEADINGS = {"status": "وضعیت", "amount_unit": "واحد پول", "amount": "مبلغ", "party": "طرف حساب", "kind": "نوع", "date": "تاریخ", "number": "شماره سند", "attachments": "مدارک مستند"}

    def __init__(self, parent, accounting_service, financial_setup_service, party_service,
                 sales_service, purchase_service, transaction_type, actor_user_id,
                 permissions=(), font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", on_close=None, accounting_sync_service=None,
                 cheque_service=None, initial_target=None, fixed_target=False,
                 consignment_service=None, initial_party_id="", initial_document_id="",
                 initial_owner_consignment_id="", initial_description="", initial_reference_no="", prompt_print_after_save=False,
                 close_after_save=False, initial_cheque_id="", on_success=None,
                 initial_lifecycle_transaction_id=""):
        self.parent = parent
        self.window = parent.winfo_toplevel()
        self.attachments_service = getattr(self.window, "_rasme_attachment_service", None)
        self.pending_attachment_paths = []
        self.service = accounting_service
        self.accounting_sync_service = accounting_sync_service or accounting_service
        self.cheque_service = cheque_service
        self.initial_target = str(initial_target or "")
        self.fixed_target = bool(fixed_target)
        self.initial_party_id = str(initial_party_id or "")
        self.initial_document_id = str(initial_document_id or "")
        self.initial_owner_consignment_id = str(initial_owner_consignment_id or "")
        self.initial_description = str(initial_description or "")
        self.initial_reference_no = str(initial_reference_no or "")
        self.initial_cheque_id = str(initial_cheque_id or "").strip()
        self.initial_lifecycle_transaction_id = str(initial_lifecycle_transaction_id or "").strip()
        self.prompt_print_after_save = bool(prompt_print_after_save)
        self.close_after_save = bool(close_after_save)
        self.on_success = on_success
        self.saved_transaction = None
        self._save_in_progress = False
        self._save_cooldown_until = 0.0
        self.financial_setup_service = financial_setup_service
        self.party_service = party_service
        self.sales_service = sales_service
        self.purchase_service = purchase_service
        self.consignment_service = consignment_service
        self.transaction_type = transaction_type
        self.actor_user_id = str(actor_user_id or "")
        self.permissions = set(permissions or ())
        self.can_create = "cashbank.create" in self.permissions
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_close = on_close
        self.currency = "IRT"
        self.parties = []
        self.party_labels = {}
        self.selected_party = None
        self.account_labels = {}
        self.account_details_var = None
        self.expense_labels = {}
        self.document_rows = {}
        self.allocations = []
        self.cheque_components = []
        self.cash_account_options = {}
        self.bank_account_options = {}
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self.unallocated_advance_var = tk.BooleanVar(master=self.frame, value=False)
        self._read_financial_defaults()
        self._build()
        self._sync_source_documents()
        self._load_parties()
        self._load_documents()
        self._load_financial_accounts()
        self._load_expense_accounts()
        if self.initial_description:
            self.description_var.set(self.initial_description)
        if self.initial_reference_no:
            self.reference_var.set(self.initial_reference_no)
        if self.initial_party_id:
            initial_party = next((row for row in self.parties
                                  if str(row.get("id") or "") == self.initial_party_id), None)
            if initial_party is None:
                # A role-specific payment screen may initially load only suppliers;
                # personal advances accept any active party.
                self._load_parties()
                initial_party = next((row for row in self.parties
                                      if str(row.get("id") or "") == self.initial_party_id), None)
            if initial_party is not None:
                self._on_party_chosen(initial_party)
        self._load_recent_transactions()
        self._refresh_mode_controls()
        if self.initial_cheque_id:
            self._load_initial_cheque_component()
        if self.initial_owner_consignment_id:
            owner_row_id = "owner-consignment-{}".format(self.initial_owner_consignment_id)
            if owner_row_id in self.document_rows:
                try:
                    self.documents_tree.selection_set(owner_row_id)
                    self.documents_tree.focus(owner_row_id)
                    self.documents_tree.see(owner_row_id)
                    self._select_document()
                except Exception:
                    pass
        if self.initial_document_id or self.initial_owner_consignment_id:
            for widget in (getattr(self, "documents_tree", None),
                           getattr(self, "allocation_amount_entry", None),
                           getattr(self, "add_allocation_button", None),
                           getattr(self, "remove_allocation_button", None)):
                if widget is not None:
                    try:
                        widget.configure(state="disabled")
                    except Exception:
                        pass
        if self.initial_lifecycle_transaction_id:
            try:
                self.window.after_idle(self._open_initial_lifecycle_editor)
            except Exception:
                self._open_initial_lifecycle_editor()

    def _read_financial_defaults(self):
        configuration = self.financial_setup_service.get_configuration() if self.financial_setup_service else None
        if configuration:
            self.currency = str((configuration.get("settings") or {}).get("base_currency") or "IRT")

    def _resolve_receipt_actor_name(self, user_id):
        """Resolve receipt creator to a real display name, including the active session."""
        actor_id = str(user_id or "").strip()
        session_id = str(getattr(self.window, "_rasme_current_user_id", "") or self.actor_user_id or "").strip()
        session_name = str(getattr(self.window, "_rasme_current_user_name", "") or "").strip()
        if actor_id and actor_id == session_id and session_name and session_name != session_id:
            return session_name
        resolver = getattr(self.window, "_rasme_user_display_name_resolver", None)
        if callable(resolver):
            try:
                resolved = str(resolver(actor_id) or "").strip()
            except Exception:
                resolved = ""
            if resolved and resolved != actor_id:
                return resolved
        if actor_id and actor_id == session_id and session_name:
            return session_name
        return actor_id or "در سوابق قدیمی ثبت نشده"

    def _build(self):
        # Keep the action footer visible while the full transaction page scrolls.
        self.content_host = tk.Frame(self.frame, bg=self.colors["background"])
        self.content_host.pack(side="top", fill="both", expand=True)
        self.content_canvas = tk.Canvas(
            self.content_host, bg=self.colors["background"],
            highlightthickness=0, bd=0,
        )
        self.content_scrollbar = ttk.Scrollbar(
            self.content_host, orient="vertical", command=self.content_canvas.yview,
        )
        self.content_canvas.configure(yscrollcommand=self.content_scrollbar.set)
        self.content_canvas.pack(side="left", fill="both", expand=True)
        self.content_scrollbar.pack(side="right", fill="y")
        self.content_frame = tk.Frame(self.content_canvas, bg=self.colors["background"])
        self._content_window = self.content_canvas.create_window(
            (0, 0), window=self.content_frame, anchor="nw",
        )

        def update_scroll_region(_event=None):
            try:
                self.content_canvas.configure(scrollregion=self.content_canvas.bbox("all"))
            except tk.TclError:
                pass

        def fit_content_width(event):
            try:
                self.content_canvas.itemconfigure(self._content_window, width=event.width)
            except tk.TclError:
                pass

        self.content_frame.bind("<Configure>", update_scroll_region, add="+")
        self.content_canvas.bind("<Configure>", fit_content_width, add="+")
        bind_mousewheel_scrolling(self.content_canvas, self.content_host, axis="y")

        self.header = build_kodkhoda_header(
            self.content_frame,
            ("ثبت سایر هزینه‌ها" if self.fixed_target and self.initial_target == "هزینه دیگر"
             else "ثبت دریافت" if self.transaction_type == "receipt" else "ثبت پرداخت"),
            self.font_family, self.theme_name, height=UI_METRICS["form_header_height"],
        )
        self._build_form()
        self._build_payment_components()

        # Keep the everyday path short: advance mode is always visible, while
        # invoice/consignment allocation and history stay in a collapsible area.
        self.main_options_host = tk.Frame(
            self.content_frame, bg=self.colors["accent_soft"],
            highlightbackground=self.colors["border"], highlightthickness=1,
            padx=5, pady=2,
        )
        self.main_options_host.pack(fill="x", padx=8, pady=(2, 4))
        self.advanced_frame = tk.Frame(self.content_frame, bg=self.colors["background"])
        self.advanced_details_expanded = False
        self.advanced_toggle_button = build_kodkhoda_button(
            self.main_options_host,
            "جزئیات اختیاری: تخصیص به فاکتور / محموله و سوابق  ▾",
            self._toggle_advanced_details, self.font_family, self.theme_name,
        )
        self.advanced_toggle_button.configure(font=(self.font_family, 8), padx=8, pady=2)
        self.advanced_toggle_button.pack(side="left", padx=(4, 0))

        self._build_documents()
        self._build_allocations()
        self._build_recent()
        self._build_footer()
        # A document-linked receipt/payment opens in its compact everyday view.
        # Allocation and historical tables remain available through the
        # explicit expandable section, while the action footer stays visible.

    def _section(self, title, parent=None):
        return build_kodkhoda_section(
            parent or self.content_frame, title, self.font_family, self.theme_name,
            padx=6, pady=2,
        )

    def _set_advanced_details(self, expanded):
        expanded = bool(expanded)
        if expanded == bool(self.advanced_details_expanded):
            return
        self.advanced_details_expanded = expanded
        if expanded:
            self.advanced_frame.pack(fill="x", padx=2, pady=(0, 5))
            label = "بستن جزئیات اختیاری  ▴"
        else:
            self.advanced_frame.pack_forget()
            label = "جزئیات اختیاری: تخصیص به فاکتور / محموله و سوابق  ▾"
        try:
            self.advanced_toggle_button.configure(text=label)
        except tk.TclError:
            pass
        try:
            self.content_canvas.configure(scrollregion=self.content_canvas.bbox("all"))
        except tk.TclError:
            pass

    def _toggle_advanced_details(self):
        self._set_advanced_details(not self.advanced_details_expanded)

    def _currency_title(self, currency=None):
        code = str(currency or getattr(self, "currency", "IRT") or "IRT")
        return str(CURRENCY_TITLES.get(code, code) or code)

    def _create_amount_card(self, parent, caption, compact=False, accent=False):
        """Create a money card matching the party-statement summary-card pattern."""
        background = self.colors["accent_soft"] if accent else self.colors["surface"]
        padding = 4 if compact else 7
        card_frame = tk.Frame(
            parent, bg=background, highlightthickness=1,
            highlightbackground=self.colors["border"], padx=padding, pady=padding,
        )
        if isinstance(caption, tk.StringVar):
            caption_var = caption
        else:
            caption_var = tk.StringVar(master=self.frame, value=str(caption or ""))
        tk.Label(
            card_frame, textvariable=caption_var, font=(self.font_family, 8 if compact else 9, "bold"),
            bg=background, fg=self.colors["navy"], anchor="e", justify="right",
            wraplength=360,
        ).pack(fill="x", pady=(0, 3))
        value_row = tk.Frame(card_frame, bg=background)
        value_row.pack(fill="x", anchor="e")
        amount_var = tk.StringVar(master=self.frame, value="—")
        amount_label = tk.Label(
            value_row, textvariable=amount_var,
            font=(self.font_family, 9 if compact else 10, "bold"),
            anchor="e", justify="right", bg=background, fg=self.colors["text"],
        )
        # Keep the same pack order used in the redesigned party statement:
        # number first in the RTL reading order, currency unit in a separate widget.
        amount_label.pack(side="right")
        currency_label = tk.Label(
            value_row, text=self._currency_title(),
            font=(self.font_family, 7 if compact else 8), anchor="e", justify="right",
            bg=background, fg=self.colors["text"],
        )
        currency_label.pack(side="right", padx=(4, 0))
        note_var = tk.StringVar(master=self.frame, value="")
        tk.Label(
            card_frame, textvariable=note_var, font=(self.font_family, 7 if compact else 8),
            bg=background, fg=self.colors["muted"], anchor="e", justify="right",
            wraplength=360,
        ).pack(fill="x", pady=(2, 0))
        return {
            "frame": card_frame, "caption_var": caption_var, "amount_var": amount_var,
            "amount_label": amount_label, "currency_label": currency_label,
            "note_var": note_var, "background": background,
        }

    def _set_amount_card(self, card, amount=None, status=None, note="", caption=None, currency=None):
        """Update a money card without concatenating the amount and currency text."""
        if caption is not None:
            card["caption_var"].set(str(caption))
        if amount is None:
            card["amount_var"].set(str(status or "—"))
            card["currency_label"].configure(text="")
        else:
            card["amount_var"].set(_money_number(amount))
            card["currency_label"].configure(text=self._currency_title(currency))
        card["note_var"].set(str(note or ""))

    def _set_signed_amount_card(self, card, value, positive_label, negative_label):
        value = int(value or 0)
        if value > 0:
            note = positive_label
        elif value < 0:
            note = negative_label
        else:
            note = "تسویه کامل"
        self._set_amount_card(card, amount=abs(value), note=note)

    def _clear_documents_summary(self):
        if hasattr(self, "documents_summary_host"):
            self._set_documents_summary([])
        elif hasattr(self, "documents_credit_var"):
            self.documents_credit_var.set("")

    def _set_documents_summary(self, items):
        """Render document/allocation balance KPIs as separate number/unit cards."""
        items = list(items or ())
        if hasattr(self, "documents_credit_var"):
            self.documents_credit_var.set(" | ".join(str(item.get("caption") or "") for item in items))
        host = getattr(self, "documents_summary_host", None)
        if host is None:
            return
        for child in host.winfo_children():
            child.destroy()
        self.documents_summary_cards = []
        if not items:
            return
        host.grid_columnconfigure(0, weight=1, uniform="financial-document-summary")
        host.grid_columnconfigure(1, weight=1, uniform="financial-document-summary")
        for index, item in enumerate(items):
            card = self._create_amount_card(
                host, item.get("caption", ""), compact=True, accent=bool(item.get("accent")),
            )
            row = index // 2
            column = 1 - (index % 2)  # right-to-left visual order
            card["frame"].grid(
                row=row, column=column,
                columnspan=2 if len(items) == 1 else 1,
                sticky="nsew", padx=3, pady=2,
            )
            self._set_amount_card(
                card, amount=item.get("amount"), status=item.get("status"),
                note=item.get("note", ""), currency=item.get("currency"),
            )
            self.documents_summary_cards.append(card)

    def _label(self, parent, text):
        return build_rtl_field_caption(
            parent, text, self.font_family, 8,
            self.colors["surface"], self.colors["text"], bold=True,
        )

    def _entry(self, parent, width=20):
        return tk.Entry(parent, width=width, justify="right", font=(self.font_family, 9),
                        relief="solid", bd=1, highlightthickness=1,
                        highlightbackground=self.colors["border"], highlightcolor=self.colors["accent"])

    def _combo(self, parent, values, width=22, state="readonly"):
        widget = ttk.Combobox(parent, values=list(values), width=width, state=state,
                              justify="right", font=(self.font_family, 9))
        configure_rtl_combobox(widget, self.font_family, 9, self.theme_name, self.colors)
        return widget

    def _grid_field(self, parent, label, widget, row, pair):
        label_col = 5 - pair * 2
        entry_col = label_col - 1
        self._label(parent, label).grid(row=row, column=label_col, sticky="e", padx=(4, 2), pady=4)
        widget.grid(row=row, column=entry_col, sticky="ew", padx=(2, 8), pady=4, ipady=3)

    def _form_field(self, key, title, row, column, columnspan=1):
        """Create a compact, consistently styled field card for financial forms."""
        box = tk.Frame(
            self.form, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
            padx=5, pady=3,
        )
        box.grid(
            row=row, column=column, columnspan=columnspan,
            sticky="nsew", padx=3, pady=3,
        )
        box.grid_columnconfigure(0, weight=1)

        # All fields use the same short caption strip and compact control area.
        caption_bar = tk.Frame(box, bg=self.colors["accent_soft"], padx=4, pady=1)
        caption_bar.pack(fill="x", pady=(0, 3))
        caption = build_rtl_field_caption(
            caption_bar, title, self.font_family, 8,
            self.colors["accent_soft"], self.colors["navy"], bold=True,
        )
        caption.pack(fill="x", anchor="e")
        self.form_fields[key] = box
        return box

    def _build_form(self):
        section = self._section("اطلاعات عملیات مالی")
        self.form = section.content
        for column in range(3):
            self.form.grid_columnconfigure(column, weight=1, uniform="financial_form_column")
        self.form_fields = {}

        self.party_var = tk.StringVar(master=self.frame)
        self.target_var = tk.StringVar(master=self.frame, value=self.initial_target or "تأمین‌کننده")
        self.expense_var = tk.StringVar(master=self.frame)
        self.date_var = tk.StringVar(master=self.frame, value=format_jalali(date.today(), persian_digits=True))
        self.amount_var = tk.StringVar(master=self.frame)  # محاسبه داخلی جمع اجزای عملیات
        self.reference_var = tk.StringVar(master=self.frame)
        self.description_var = tk.StringVar(master=self.frame)
        self.owner_deduct_var = tk.BooleanVar(master=self.frame, value=False)
        self.owner_cost_consignment_var = tk.StringVar(master=self.frame, value="")
        self.owner_cost_amount_var = tk.StringVar(master=self.frame, value="")
        self.owner_cost_consignment_options = {}

        # چینش یکپارچهٔ سه‌ستونه؛ ترتیب فیلدها در هر دو فرم از راست به چپ است.
        if self.transaction_type == "payment":
            target_box = self._form_field("target", "پرداخت بابت", 0, 2)
            self.target_combo = self._combo(
                target_box, ("تأمین‌کننده", "صاحب بار", "پیش‌پرداخت به شخص", "هزینه دیگر"), width=20)
            self.target_combo.configure(textvariable=self.target_var)
            self.target_combo.pack(fill="x", ipady=1)
            if self.fixed_target:
                self.target_combo.configure(state="disabled")
            party_column = 1
        else:
            party_column = 2
            self.target_combo = None

        party_box = self._form_field("party", "طرف حساب", 0, party_column)
        self.party_field_host = tk.Frame(party_box, bg=self.colors["surface"])
        self.party_field_host.pack(fill="x")
        self.party_combo = self._combo(self.party_field_host, (), width=18, state="readonly")
        self.party_combo.configure(textvariable=self.party_var)
        self.party_add_button = None
        if "parties.create" in self.permissions:
            self.party_add_button = build_kodkhoda_button(
                self.party_field_host, "افزودن", self._quick_add_party,
                self.font_family, self.theme_name,
            )
            self.party_add_button.configure(font=(self.font_family, 8), padx=7, pady=2)
            self.party_add_button.pack(side="right", padx=(3, 0))
        self.party_search_button = build_kodkhoda_button(
            self.party_field_host, "انتخاب شخص", self._choose_party,
            self.font_family, self.theme_name, width=12,
        )
        self.party_search_button.configure(font=(self.font_family, 8), padx=7, pady=2)
        self.party_search_button.pack(side="right", padx=(3, 0))
        self.party_combo.pack(side="right", fill="x", expand=True, ipady=1)

        # تاریخ در هر دو فرم در ردیف اول و در ستون سمت چپ قرار می‌گیرد.
        date_column = 0 if self.transaction_type == "payment" else 1
        date_box = self._form_field("date", "تاریخ شمسی", 0, date_column)
        date_host = tk.Frame(date_box, bg=self.colors["surface"])
        date_host.pack(fill="x")
        self.date_entry = self._entry(date_host, 12)
        self.date_entry.configure(textvariable=self.date_var)
        self.date_entry.pack(side="right", fill="x", expand=True, ipady=1)
        self.date_entry.bind("<FocusOut>", lambda _event: self._load_documents(), add="+")
        self.date_entry.bind("<Return>", lambda _event: self._load_documents(), add="+")
        self.date_picker_button = build_kodkhoda_button(
            date_host, "انتخاب", lambda: JalaliCalendarPopup(
                self.window, self.date_var.get(), self.date_var.set,
                self.font_family, self.theme_name,
            ), self.font_family, self.theme_name,
        )
        self.date_picker_button.configure(font=(self.font_family, 8), padx=7, pady=2)
        self.date_picker_button.pack(side="right", padx=(4, 0))

        if self.transaction_type == "payment":
            # ردیف دوم: حساب هزینه، شماره پیگیری و شرح؛ کادر هزینه فقط در حالت «هزینه دیگر» فعال است.
            expense_box = self._form_field("expense", "حساب هزینه", 1, 2)
            self.expense_box = expense_box
            expense_host = tk.Frame(expense_box, bg=self.colors["surface"])
            expense_host.pack(fill="x")
            self.expense_combo = self._combo(expense_host, (), width=18)
            self.expense_combo.configure(textvariable=self.expense_var)
            self.expense_combo.pack(side="right", fill="x", expand=True, ipady=1)
            self.add_expense_category_button = build_kodkhoda_button(
                expense_host, "افزودن عنوان", self._open_add_expense_category,
                self.font_family, self.theme_name,
            )
            self.add_expense_category_button.configure(font=(self.font_family, 8), padx=6, pady=2)
            self.add_expense_category_button.pack(side="right", padx=(0, 3))
            self.expense_guidance_label = tk.Label(
                expense_box,
                text="ویژه هزینه‌های جاری فروشگاه؛ خرید کالا و تجهیزات از بخش مربوط ثبت شود.",
                bg=self.colors["surface"], fg=self.colors["muted"],
                font=(self.font_family, 7), anchor="e", justify="right", wraplength=430,
            )
            self.expense_guidance_label.pack(fill="x", pady=(2, 0))
            owner_deduct_row, self.owner_deduct_check, _owner_deduct_label = build_rtl_checkbox(
                expense_box, "کسر این هزینه از طلب صاحب بار", self.owner_deduct_var,
                self.font_family, bg=self.colors["surface"], fg=self.colors["text"],
                selectcolor=self.colors["surface"], command=self._on_owner_deduction_toggled,
                font_size=8, padx=1,
            )
            owner_deduct_row.pack(fill="x", pady=(2, 0))

            self.owner_cost_box = self._form_field(
                "owner_cost", "جزئیات کسر از صاحب بار", 3, 0, columnspan=3)
            owner_cost_row = tk.Frame(self.owner_cost_box, bg=self.colors["surface"])
            owner_cost_row.pack(fill="x")
            consignment_field = tk.Frame(owner_cost_row, bg=self.colors["surface"])
            consignment_field.pack(side="right", fill="x", expand=True, padx=(3, 6))
            self._label(consignment_field, "بارنامه مربوط").pack(fill="x", anchor="e", pady=(0, 1))
            self.owner_cost_consignment_combo = self._combo(consignment_field, (), 28)
            self.owner_cost_consignment_combo.configure(textvariable=self.owner_cost_consignment_var)
            self.owner_cost_consignment_combo.pack(fill="x", ipady=1)
            amount_field = tk.Frame(owner_cost_row, bg=self.colors["surface"])
            amount_field.pack(side="right", fill="x", padx=(6, 3))
            self._label(amount_field, "مبلغ کسر از طلب").pack(fill="x", anchor="e", pady=(0, 1))
            self.owner_cost_amount_entry = self._entry(amount_field, 16)
            self.owner_cost_amount_entry.configure(textvariable=self.owner_cost_amount_var)
            self.owner_cost_amount_entry.pack(fill="x", ipady=1)
            bind_grouped_amount_entry(self.owner_cost_amount_entry)
            self.owner_cost_amount_var.trace_add("write", self._refresh_party_balance_preview)
            self.owner_cost_hint = tk.Label(
                self.owner_cost_box,
                text="فقط هزینه‌ای رو وارد کن که فروشگاه به‌جای صاحب جنس پرداخت کرده؛ هزینه‌ای رو که قبلاً توی بارنامه ثبت کردی دوباره وارد نکن.",
                bg=self.colors["surface"], fg=self.colors["muted"],
                font=(self.font_family, 7), anchor="e", justify="right",
            )
            self.owner_cost_hint.pack(fill="x", pady=(2, 0))
            self.expense_box.grid_remove()
            self.owner_cost_box.grid_remove()
            reference_box = self._form_field("reference", "شماره پیگیری", 1, 1)
            description_box = self._form_field("description", "شرح و توضیحات", 2, 0, columnspan=3)
        else:
            reference_box = self._form_field("reference", "شماره پیگیری", 0, 0)
            description_box = self._form_field("description", "شرح و توضیحات", 1, 0, columnspan=3)
            self.expense_combo = None
            self.expense_box = None
            self.owner_deduct_check = None
            self.owner_cost_box = None
            self.owner_cost_consignment_combo = None
            self.owner_cost_amount_entry = None

        self.reference_entry = self._entry(reference_box, 16)
        self.reference_entry.configure(textvariable=self.reference_var)
        self.reference_entry.pack(fill="x", ipady=1)

        # توضیحات چندخطی است و هیچ محدودیت تعداد نویسه ندارد. یک متغیر سازگار
        # با مسیر فعلی حسابداری نگه داشته می‌شود تا متن کامل بدون تغییر API فرم
        # به سرویس مالی برسد.
        description_host = tk.Frame(description_box, bg=self.colors["surface"])
        description_host.pack(fill="both", expand=True)
        self.description_entry = tk.Text(
            description_host, height=2, wrap="word", undo=True, maxundo=-1,
            font=(self.font_family, 9), bg=self.colors.get("input", self.colors["surface"]),
            fg=self.colors["text"], insertbackground=self.colors["navy"],
            relief="solid", bd=1, highlightthickness=1,
            highlightbackground=self.colors["border"], highlightcolor=self.colors["accent"],
            padx=6, pady=4,
        )
        description_scrollbar = ttk.Scrollbar(
            description_host, orient="vertical", command=self.description_entry.yview,
        )
        self.description_entry.configure(yscrollcommand=description_scrollbar.set)
        description_scrollbar.pack(side="left", fill="y")
        self.description_entry.pack(side="right", fill="both", expand=True)
        self.description_text = self.description_entry
        self._description_sync_guard = False
        self.description_entry.tag_configure("rasme_description_rtl", justify="right")

        def _align_description_text():
            try:
                self.description_entry.tag_add("rasme_description_rtl", "1.0", "end")
                self.description_entry.tag_raise("rasme_description_rtl")
                self.description_entry.edit_modified(False)
            except tk.TclError:
                pass

        def _description_text_changed(_event=None):
            try:
                if not self.description_entry.edit_modified():
                    return
                self.description_entry.edit_modified(False)
                value = self.description_entry.get("1.0", "end-1c")
                if value != self.description_var.get():
                    self._description_sync_guard = True
                    self.description_var.set(value)
                    self._description_sync_guard = False
                _align_description_text()
            except tk.TclError:
                self._description_sync_guard = False

        def _description_variable_changed(*_args):
            if self._description_sync_guard:
                return
            try:
                value = self.description_var.get()
                if self.description_entry.get("1.0", "end-1c") != value:
                    self._description_sync_guard = True
                    self.description_entry.delete("1.0", "end")
                    if value:
                        self.description_entry.insert("1.0", value)
                    _align_description_text()
                    self._description_sync_guard = False
            except tk.TclError:
                self._description_sync_guard = False

        self.description_entry.bind("<<Modified>>", _description_text_changed, add="+")
        # Catch direct typing, paste/cut and focus changes as well. This keeps
        # the unlimited multiline editor synchronized even on older Tk builds
        # whose <<Modified>> notification timing differs.
        for _description_event in ("<KeyRelease>", "<<Paste>>", "<<Cut>>", "<FocusOut>"):
            self.description_entry.bind(_description_event, _description_text_changed, add="+")
        self.description_var.trace_add("write", _description_variable_changed)
        bind_persian_input(self.description_entry, convert_digits=True)
        _align_description_text()

        self.party_combo.bind("<<ComboboxSelected>>", self._on_party_selected)
        if self.target_combo is not None:
            self.target_combo.bind("<<ComboboxSelected>>", lambda _event: self._on_target_changed())

        if not self.can_create:
            for widget in (
                self.party_combo, self.party_search_button, self.date_entry,
                self.date_picker_button, self.reference_entry, self.description_entry,
            ):
                try:
                    widget.configure(state="disabled")
                except Exception:
                    pass
            if self.party_add_button is not None:
                self.party_add_button.configure(state="disabled")
            if self.transaction_type == "payment":
                self.target_combo.configure(state="disabled")
                self.expense_combo.configure(state="disabled")
                self.add_expense_category_button.configure(state="disabled")

    def _build_payment_components(self):
        """Build the complete compact tender area for receipts and payments."""
        section = self._section("مبلغ و روش دریافت / پرداخت")
        body = section.content
        self.tender_mode_var = tk.StringVar(master=self.frame, value="cash")

        # A single, right-aligned segmented bar controls which tender cards are shown.
        mode_host = tk.Frame(
            body, bg=self.colors["accent_soft"],
            highlightbackground=self.colors["border"], highlightthickness=1,
            padx=6, pady=3,
        )
        mode_host.pack(fill="x", padx=4, pady=(2, 4))
        tk.Label(
            mode_host, text="روش عملیات", bg=self.colors["accent_soft"],
            fg=self.colors["navy"], font=(self.font_family, 8, "bold"),
            anchor="e", justify="right",
        ).pack(side="right", padx=(4, 8))
        self.tender_mode_buttons = {}
        mode_items = (("cash", "نقدی"), ("bank", "واریز بانکی"),
                      ("cheque", "چک"), ("mixed", "ترکیبی"))
        for mode, label in mode_items:
            button = build_kodkhoda_button(
                mode_host, label, lambda value=mode: self._apply_tender_mode(value),
                self.font_family, self.theme_name,
            )
            button.configure(font=(self.font_family, 8, "bold"), padx=10, pady=2, takefocus=True)
            button.pack(side="right", padx=2)
            if not self.can_create:
                button.configure(state="disabled")
            self.tender_mode_buttons[mode] = button
        self.tender_mode_host = mode_host

        cards = tk.Frame(body, bg=self.colors["surface"], height=166)
        cards.pack(fill="x", padx=3, pady=(1, 3))
        # Reserve a stable card viewport: switching between cash, bank, cheque
        # and mixed modes must not resize the form while the grid is rearranged.
        cards.grid_propagate(False)
        cards.pack_propagate(False)
        # Six equal tracks allow three balanced cards in mixed mode and a
        # centered, wider two-thirds card in single-method mode.
        for column in range(6):
            cards.grid_columnconfigure(column, weight=1, uniform="tender_columns")

        # Cash card: amount and cashbox share one compact row; live balance is a dedicated band.
        cash_card = tk.Frame(
            cards, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
            padx=5, pady=4,
        )
        cash_card.grid(row=0, column=2, sticky="nsew", padx=3, pady=2)
        cash_card.grid_columnconfigure(0, weight=2, uniform="cash_tender_fields")
        cash_card.grid_columnconfigure(1, weight=1, uniform="cash_tender_fields")
        cash_header = tk.Frame(cash_card, bg=self.colors["accent_soft"], padx=5, pady=2)
        cash_header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 3))
        cash_title = "نقدی در صندوق" if self.transaction_type == "receipt" else "برداشت از صندوق"
        tk.Label(cash_header, text=cash_title, bg=self.colors["accent_soft"],
                 fg=self.colors["navy"], font=(self.font_family, 8, "bold"),
                 anchor="e", justify="right").pack(fill="x")

        cash_amount_host = tk.Frame(cash_card, bg=self.colors["surface"])
        cash_amount_host.grid(row=1, column=1, sticky="ew", padx=(3, 2), pady=1)
        self._label(cash_amount_host, "مبلغ نقدی").pack(fill="x", pady=(0, 1))
        self.cash_amount_var = tk.StringVar(master=self.frame, value="")
        self._component_input_error = False
        self.cash_amount_entry = self._entry(cash_amount_host, 14)
        self.cash_amount_entry.configure(textvariable=self.cash_amount_var)
        self.cash_amount_entry.pack(fill="x", ipady=1)
        bind_grouped_amount_entry(self.cash_amount_entry)

        cash_account_host = tk.Frame(cash_card, bg=self.colors["surface"])
        cash_account_host.grid(row=1, column=0, sticky="ew", padx=(2, 3), pady=1)
        cash_account_caption = "صندوق محل دریافت" if self.transaction_type == "receipt" else "صندوق برداشت‌کننده"
        self._label(cash_account_host, cash_account_caption).pack(fill="x", pady=(0, 1))
        self.cash_account_var = tk.StringVar(master=self.frame, value="")
        self.cash_account_combo = self._combo(cash_account_host, (), 24)
        self.cash_account_combo.configure(textvariable=self.cash_account_var)
        self.cash_account_combo.pack(fill="x", ipady=1)
        cash_balance_host = tk.Frame(cash_card, bg=self.colors["surface"])
        cash_balance_host.grid(row=2, column=0, columnspan=2, sticky="ew", padx=1, pady=(3, 0))
        cash_balance_host.grid_columnconfigure(0, weight=1, uniform="cash-balance-cards")
        cash_balance_host.grid_columnconfigure(1, weight=1, uniform="cash-balance-cards")
        cash_after_caption = "پس از دریافت" if self.transaction_type == "receipt" else "پس از برداشت"
        self.cash_balance_current_card = self._create_amount_card(
            cash_balance_host, "مانده فعلی", compact=True,
        )
        self.cash_balance_current_card["frame"].grid(row=0, column=1, sticky="nsew", padx=(0, 2))
        self.cash_balance_projected_card = self._create_amount_card(
            cash_balance_host, cash_after_caption, compact=True, accent=True,
        )
        self.cash_balance_projected_card["frame"].grid(row=0, column=0, sticky="nsew", padx=(2, 0))
        self.cash_balance_var = self.cash_balance_current_card["amount_var"]
        self.cash_balance_label = self.cash_balance_projected_card["amount_label"]

        # Bank card mirrors the cash card exactly to reduce operator relearning.
        bank_card = tk.Frame(
            cards, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
            padx=5, pady=4,
        )
        bank_card.grid(row=0, column=1, sticky="nsew", padx=3, pady=2)
        bank_card.grid_columnconfigure(0, weight=2, uniform="bank_tender_fields")
        bank_card.grid_columnconfigure(1, weight=1, uniform="bank_tender_fields")
        bank_header = tk.Frame(bank_card, bg=self.colors["accent_soft"], padx=5, pady=2)
        bank_header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 3))
        bank_title = "واریز به حساب بانکی" if self.transaction_type == "receipt" else "برداشت از حساب بانکی"
        tk.Label(bank_header, text=bank_title, bg=self.colors["accent_soft"],
                 fg=self.colors["navy"], font=(self.font_family, 8, "bold"),
                 anchor="e", justify="right").pack(fill="x")

        bank_amount_host = tk.Frame(bank_card, bg=self.colors["surface"])
        bank_amount_host.grid(row=1, column=1, sticky="ew", padx=(3, 2), pady=1)
        self._label(bank_amount_host, "مبلغ بانکی").pack(fill="x", pady=(0, 1))
        self.bank_amount_var = tk.StringVar(master=self.frame, value="")
        self.bank_amount_entry = self._entry(bank_amount_host, 14)
        self.bank_amount_entry.configure(textvariable=self.bank_amount_var)
        self.bank_amount_entry.pack(fill="x", ipady=1)
        bind_grouped_amount_entry(self.bank_amount_entry)

        bank_account_host = tk.Frame(bank_card, bg=self.colors["surface"])
        bank_account_host.grid(row=1, column=0, sticky="ew", padx=(2, 3), pady=1)
        bank_account_caption = "حساب بانکی مقصد" if self.transaction_type == "receipt" else "حساب بانکی برداشت‌کننده"
        self._label(bank_account_host, bank_account_caption).pack(fill="x", pady=(0, 1))
        self.bank_account_var = tk.StringVar(master=self.frame, value="")
        self.bank_account_combo = self._combo(bank_account_host, (), 24)
        self.bank_account_combo.configure(textvariable=self.bank_account_var)
        self.bank_account_combo.pack(fill="x", ipady=1)
        bank_balance_host = tk.Frame(bank_card, bg=self.colors["surface"])
        bank_balance_host.grid(row=2, column=0, columnspan=2, sticky="ew", padx=1, pady=(3, 0))
        bank_balance_host.grid_columnconfigure(0, weight=1, uniform="bank-balance-cards")
        bank_balance_host.grid_columnconfigure(1, weight=1, uniform="bank-balance-cards")
        self.bank_balance_current_card = self._create_amount_card(
            bank_balance_host, "مانده فعلی", compact=True,
        )
        self.bank_balance_current_card["frame"].grid(row=0, column=1, sticky="nsew", padx=(0, 2))
        self.bank_balance_projected_card = self._create_amount_card(
            bank_balance_host, "پس از دریافت" if self.transaction_type == "receipt" else "پس از برداشت",
            compact=True, accent=True,
        )
        self.bank_balance_projected_card["frame"].grid(row=0, column=0, sticky="nsew", padx=(2, 0))
        self.bank_balance_var = self.bank_balance_current_card["amount_var"]
        self.bank_balance_label = self.bank_balance_projected_card["amount_label"]

        # Cheque card follows the same header and spacing system.
        cheque_card = tk.Frame(
            cards, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
            padx=5, pady=4,
        )
        cheque_card.grid(row=0, column=0, sticky="nsew", padx=3, pady=2)
        cheque_header = tk.Frame(cheque_card, bg=self.colors["accent_soft"], padx=5, pady=2)
        cheque_header.pack(fill="x", pady=(0, 3))
        tk.Label(cheque_header, text="چک", bg=self.colors["accent_soft"],
                 fg=self.colors["navy"], font=(self.font_family, 8, "bold"),
                 anchor="e", justify="right").pack(fill="x")
        cheque_hint = ("ثبت چک دریافتی یا انتخاب چک دریافتنی ثبت‌شده"
                       if self.transaction_type == "receipt"
                       else "ثبت چک جدید یا انتخاب چک پرداختنی ثبت‌شده")
        tk.Label(cheque_card, text=cheque_hint, bg=self.colors["surface"],
                 fg=self.colors["muted"], font=(self.font_family, 7),
                 anchor="e", justify="right", wraplength=300).pack(fill="x", pady=(0, 2))
        if self.cheque_service is None:
            tk.Label(
                cheque_card, text="دفتر چک در دسترس نیست؛ این روش موقتاً غیرفعال است.",
                bg=self.colors.get("warning_soft", self.colors["surface"]),
                fg=self.colors.get("warning", self.colors["muted"]),
                font=(self.font_family, 7, "bold"), anchor="e", justify="right",
                wraplength=300,
            ).pack(fill="x", pady=(0, 3))
        self.cheque_total_label_var = tk.StringVar(master=self.frame, value="تعداد چک: ۰")
        tk.Label(cheque_card, textvariable=self.cheque_total_label_var,
                 bg=self.colors["surface"], fg=self.colors["accent"],
                 font=(self.font_family, 8, "bold"), anchor="e").pack(fill="x", pady=(0, 2))
        cheque_actions = tk.Frame(cheque_card, bg=self.colors["surface"])
        cheque_actions.pack(fill="x", pady=2)
        self.add_new_cheque_button = build_kodkhoda_button(
            cheque_actions, "ثبت چک جدید", lambda: self._open_cheque_tender_dialog("new"),
            self.font_family, self.theme_name, primary=True,
        )
        self.add_new_cheque_button.configure(font=(self.font_family, 8), padx=7, pady=2)
        self.add_new_cheque_button.pack(side="right", padx=2)
        self.select_existing_cheque_button = build_kodkhoda_button(
            cheque_actions, "انتخاب چک ثبت‌شده", lambda: self._open_cheque_tender_dialog("existing"),
            self.font_family, self.theme_name,
        )
        self.select_existing_cheque_button.configure(font=(self.font_family, 8), padx=7, pady=2)
        self.select_existing_cheque_button.pack(side="right", padx=2)

        # Observe variables so typing, paste and programmatic updates stay in sync.
        self._component_total_after_id = None
        self.cash_amount_var.trace_add("write", self._schedule_component_total_update)
        self.bank_amount_var.trace_add("write", self._schedule_component_total_update)
        self.cash_account_combo.bind(
            "<<ComboboxSelected>>", self._refresh_financial_account_balance_labels, add="+",
        )
        self.bank_account_combo.bind(
            "<<ComboboxSelected>>", self._refresh_financial_account_balance_labels, add="+",
        )
        if not self.can_create or self.cheque_service is None:
            self.add_new_cheque_button.configure(state="disabled")
            self.select_existing_cheque_button.configure(state="disabled")

        table_host = tk.Frame(
            body, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
            padx=5, pady=3,
        )
        table_host.pack(fill="x", padx=4, pady=(2, 3))
        # Small placeholder while cheque mode is inactive; expand when the
        # operator selects cheque or mixed payment so the table is readable.
        table_host.configure(height=58)
        table_host.pack_propagate(False)
        self.cheque_table_hint = tk.Label(
            table_host, text="برای نمایش چک‌ها، روش «چک» یا «ترکیبی» را انتخاب کنید",
            bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 8), anchor="e", justify="right", padx=6,
        )
        self.cheque_table_hint.pack(fill="x", pady=(2, 2))
        self.cheque_table_title = tk.Label(
            table_host, text="چک‌های انتخاب‌شده برای این عملیات",
            bg=self.colors["accent_soft"], fg=self.colors["navy"],
            font=(self.font_family, 8, "bold"), anchor="e", justify="right",
            padx=6, pady=2,
        )
        self.cheque_tree_host = tk.Frame(table_host, bg=self.colors["surface"])
        columns = ("kind", "number", "bank", "amount_unit", "amount", "sayadi")
        self.cheque_tree = ttk.Treeview(
            self.cheque_tree_host, columns=columns, show="headings", height=8, selectmode="browse",
        )
        style, self.colors = configure_kodkhoda_treeview(
            self.window, self.font_family, self.theme_name, style_prefix="FinancialChequeParts",
        )
        self.cheque_tree.configure(style=style)
        configure_kodkhoda_tree_rows(self.cheque_tree, self.theme_name)
        self.cheque_tree._financial_force_rtl_isolation = True
        headings = {"kind": "نوع استفاده", "number": "شماره چک", "bank": "بانک",
                    "amount_unit": "واحد پول", "amount": "مبلغ", "sayadi": "شناسه صیادی"}
        widths = {"kind": 130, "number": 130, "bank": 145, "amount_unit": 76, "amount": 118, "sayadi": 140}
        for column in columns:
            self.cheque_tree.heading(column, text=headings[column], anchor="e")
            self.cheque_tree.column(
                column, width=widths[column], minwidth=62,
                anchor="e", stretch=True,
            )
        self.cheque_tree_scrollbar = _pack_tree_with_vertical_scrollbar(
            self.cheque_tree, self.cheque_tree_host,
        )
        _fit_financial_tree(self.cheque_tree, widths, min_width=54)
        self.cash_tender_card = cash_card
        self.bank_tender_card = bank_card
        self.cheque_tender_card = cheque_card
        self.tender_cards_host = cards
        self.cheque_table_host = table_host

        summary_shell = tk.Frame(
            body, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
            padx=5, pady=4,
        )
        summary_shell.pack(fill="x", padx=5, pady=(1, 4))
        self.summary_shell = summary_shell
        summary_title = tk.Label(
            summary_shell, text="خلاصه عملیات و اثر بر حساب",
            bg=self.colors["accent_soft"], fg=self.colors["navy"],
            font=(self.font_family, 8, "bold"), anchor="e", justify="right",
            padx=7, pady=2,
        )
        summary_title.pack(fill="x", pady=(0, 3))
        component_footer = tk.Frame(summary_shell, bg=self.colors["surface"], padx=1, pady=1)
        component_footer.pack(fill="x")
        self.component_footer = component_footer
        self.remove_cheque_button = build_kodkhoda_button(
            component_footer, "حذف چک انتخاب‌شده", self._remove_cheque_component,
            self.font_family, self.theme_name,
        )
        self.remove_cheque_button.configure(
            bg="#B42318", fg="#FFFFFF", activebackground="#8F1D16",
            activeforeground="#FFFFFF", disabledforeground="#F4D4D1",
            font=(self.font_family, 8, "bold"), relief="raised", bd=1,
            padx=8, pady=2, takefocus=True,
        )
        summary_host = tk.Frame(component_footer, bg=self.colors["surface"])
        summary_host.pack(side="right", fill="x", expand=True)
        # Use the same explicit RTL layout rule as the other financial summary
        # cells: the first item is on the right, with equal flexible columns.
        summary_host.grid_columnconfigure(0, weight=1, uniform="financial_summary")
        summary_host.grid_columnconfigure(1, weight=1, uniform="financial_summary")
        self.component_total_caption_var = tk.StringVar(
            master=self.frame,
            value="جمع کل اجزای دریافت" if self.transaction_type == "receipt" else "جمع کل اجزای پرداخت",
        )
        self.component_total_card = self._create_amount_card(
            summary_host, self.component_total_caption_var, compact=True, accent=True,
        )
        self.component_total_card["frame"].grid(row=0, column=1, sticky="nsew", padx=(0, 4))
        self.component_remaining_card = self._create_amount_card(
            summary_host, "مانده قابل تخصیص", compact=True,
        )
        self.component_remaining_card["frame"].grid(row=0, column=0, sticky="nsew", padx=4)
        self.component_total_var = self.component_total_card["amount_var"]
        self.component_remaining_var = self.component_remaining_card["amount_var"]
        self.component_total_label = self.component_total_card["frame"]
        self.component_remaining_label = self.component_remaining_card["frame"]

        # Three small, consistent KPI cells summarize the party-account effect.
        balance_card = tk.Frame(
            summary_shell, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
            padx=2, pady=2,
        )
        balance_card.pack(fill="x", pady=(2, 0))
        self.party_balance_card = balance_card
        balance_cells = tk.Frame(balance_card, bg=self.colors["surface"])
        balance_cells.pack(fill="x")
        for column in range(3):
            balance_cells.grid_columnconfigure(column, weight=1, uniform="party_balance_cells")
        self.party_balance_effect_caption_var = tk.StringVar(
            master=self.frame,
            value=("مبلغ پرداخت" if self.transaction_type == "payment" else "مبلغ دریافت"),
        )
        self.party_balance_current_card = self._create_amount_card(
            balance_cells, "مانده قبل", compact=True,
        )
        self.party_balance_current_card["frame"].grid(row=0, column=2, sticky="nsew", padx=2)
        self.party_balance_effect_card = self._create_amount_card(
            balance_cells, self.party_balance_effect_caption_var, compact=True,
        )
        self.party_balance_effect_card["frame"].grid(row=0, column=1, sticky="nsew", padx=2)
        self.party_balance_final_card = self._create_amount_card(
            balance_cells, "مانده بعد", compact=True, accent=True,
        )
        self.party_balance_final_card["frame"].grid(row=0, column=0, sticky="nsew", padx=2)
        self.party_balance_current_var = self.party_balance_current_card["amount_var"]
        self.party_balance_effect_var = self.party_balance_effect_card["amount_var"]
        self.party_balance_final_var = self.party_balance_final_card["amount_var"]
        self.party_balance_note_var = tk.StringVar(
            master=self.frame, value="پس از انتخاب طرف حساب، مانده قبل و بعد محاسبه می‌شود.")
        self.party_balance_note_label = tk.Label(
            balance_card, textvariable=self.party_balance_note_var,
            bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 7), anchor="e", justify="right",
        )
        self.party_balance_note_label.pack(fill="x", padx=2, pady=(3, 0))

        if not self.can_create:
            for widget in (self.cash_amount_entry, self.cash_account_combo,
                           self.bank_amount_entry, self.bank_account_combo,
                           self.remove_cheque_button):
                try:
                    widget.configure(state="disabled")
                except Exception:
                    pass
        self._update_component_total()
        self._apply_tender_mode("cash", initial=True)

    def _apply_tender_mode(self, mode, initial=False):
        """Show only the chosen tender by default; reveal all methods for mixed payments."""
        mode = str(mode or "cash")
        if mode not in ("cash", "bank", "cheque", "mixed"):
            mode = "cash"
        active = set()
        try:
            if _parse_optional_amount(self.cash_amount_var.get()) > 0:
                active.add("cash")
            if _parse_optional_amount(self.bank_amount_var.get()) > 0:
                active.add("bank")
        except ValueError:
            pass
        if self.cheque_components:
            active.add("cheque")
        if mode != "mixed" and active.difference({mode}):
            # Never leave a saved tender hidden from the user. A mixed operation
            # must remain visibly mixed until its other components are removed.
            mode = "mixed"
            if not initial:
                messagebox.showinfo(
                    "عملیات ترکیبی",
                    "برای جلوگیری از پنهان‌شدن مبلغ ثبت‌شده، روش‌های قبلی حفظ شدند و حالت «ترکیبی» نمایش داده می‌شود.",
                    parent=self.window,
                )
        self.tender_mode_var.set(mode)
        for card in (self.cash_tender_card, self.bank_tender_card, self.cheque_tender_card):
            card.grid_remove()
        if mode == "mixed":
            # Right-to-left order: cash, bank, cheque. Each uses one third.
            self.cash_tender_card.grid(row=0, column=4, columnspan=2, sticky="nsew", padx=4, pady=3)
            self.bank_tender_card.grid(row=0, column=2, columnspan=2, sticky="nsew", padx=4, pady=3)
            self.cheque_tender_card.grid(row=0, column=0, columnspan=2, sticky="nsew", padx=4, pady=3)
            self.cheque_table_host.configure(height=230)
            self.cheque_table_title.pack(fill="x", pady=(0, 3))
            self.cheque_tree_host.pack(fill="both", expand=True)
            self.cheque_table_hint.pack_forget()
            if self.cheque_components:
                self.remove_cheque_button.pack(side="right", padx=(4, 0))
            else:
                self.remove_cheque_button.pack_forget()
        elif mode == "cash":
            # Center one card at two-thirds width; no empty third-column gap.
            self.cash_tender_card.grid(row=0, column=1, columnspan=4, sticky="nsew", padx=4, pady=3)
            self.cheque_table_host.configure(height=58)
            self.cheque_tree_host.pack_forget()
            self.cheque_table_title.pack_forget()
            self.cheque_table_hint.pack(fill="x", pady=(2, 2))
            self.remove_cheque_button.pack_forget()
        elif mode == "bank":
            self.bank_tender_card.grid(row=0, column=1, columnspan=4, sticky="nsew", padx=4, pady=3)
            self.cheque_table_host.configure(height=58)
            self.cheque_tree_host.pack_forget()
            self.cheque_table_title.pack_forget()
            self.cheque_table_hint.pack(fill="x", pady=(2, 2))
            self.remove_cheque_button.pack_forget()
        else:  # cheque
            self.cheque_tender_card.grid(row=0, column=1, columnspan=4, sticky="ew", padx=4, pady=3)
            self.cheque_table_host.configure(height=230)
            self.cheque_table_title.pack(fill="x", pady=(0, 3))
            self.cheque_tree_host.pack(fill="both", expand=True)
            self.cheque_table_hint.pack_forget()
            if self.cheque_components:
                self.remove_cheque_button.pack(side="right", padx=(4, 0))
            else:
                self.remove_cheque_button.pack_forget()
        for key, button in self.tender_mode_buttons.items():
            selected = key == mode
            button.configure(
                bg=self.colors["navy"] if selected else self.colors["button"],
                fg="#FFFFFF" if selected else self.colors["button_text"],
                activebackground=self.colors["accent"] if selected else self.colors["surface"],
                activeforeground="#FFFFFF" if selected else self.colors["text"],
                relief="sunken" if selected else "raised",
                bd=1,
            )
        for key, card in (("cash", self.cash_tender_card),
                          ("bank", self.bank_tender_card),
                          ("cheque", self.cheque_tender_card)):
            active_card = (mode == "mixed" or mode == key)
            card.configure(
                highlightbackground=self.colors["accent"] if active_card else self.colors["border"],
                highlightthickness=2 if active_card else 1,
            )
        self._refresh_component_summary()

    def _unallocated_advance_enabled(self):
        variable = getattr(self, "unallocated_advance_var", None)
        return bool(variable.get()) if variable is not None else False

    def _allocated_amount(self):
        return sum(int(item.get("amount_minor") or 0) for item in self.allocations)

    def _available_allocation_amount(self):
        try:
            total = _parse_optional_amount(self.amount_var.get())
        except ValueError:
            return 0
        return max(0, total - self._allocated_amount())

    def _read_party_balance_accounts(self, party_id, account_codes):
        """Read normal-side balances used by the selected party control account."""
        result = {}
        for code in account_codes:
            result[str(code)] = int(self.service.get_party_control_balance(
                "system-account-" + str(code), str(party_id), self.currency,
            ))
        return result

    @staticmethod
    def _format_signed_party_balance(value, positive_label, negative_label, currency):
        """Legacy text formatter retained for callers outside the card renderer."""
        value = int(value or 0)
        if value > 0:
            return "{} | {}".format(_money(value, currency), positive_label)
        if value < 0:
            return "{} | {}".format(_money(abs(value), currency), negative_label)
        return "۰ | تسویه کامل"

    def _refresh_party_balance_preview(self, *_trace_args):
        """Live preview of party balances, keeping numbers and currency units separate."""
        if not hasattr(self, "party_balance_final_card"):
            return
        party = self.selected_party or {}
        if not party.get("id"):
            if self.transaction_type == "payment" and self.target_var.get() == "هزینه دیگر" and not (
                    getattr(self, "owner_deduct_var", None) and self.owner_deduct_var.get()):
                note = "این هزینه به طرف حساب مشخصی متصل نیست؛ مانده شخصی برای آن محاسبه نمی‌شود."
            else:
                note = "برای مشاهده مانده نهایی، ابتدا طرف حساب را انتخاب کنید."
            for card in (self.party_balance_current_card, self.party_balance_effect_card,
                         self.party_balance_final_card):
                self._set_amount_card(card, status="—")
            self.party_balance_effect_caption_var.set(
                "مبلغ پرداخت" if self.transaction_type == "payment" else "مبلغ دریافت")
            self.party_balance_note_var.set(note)
            return
        try:
            total = _parse_optional_amount(self.amount_var.get())
            if getattr(self, "_component_input_error", False):
                raise ValueError("یکی از مبالغ اجزای عملیات معتبر نیست.")
            roles = set(party.get("roles", ()) or ())
            target = self.target_var.get() if self.transaction_type == "payment" else ""
            owner_deduction = bool(
                self.transaction_type == "payment" and target == "هزینه دیگر"
                and getattr(self, "owner_deduct_var", None) and self.owner_deduct_var.get()
            )
            if self.transaction_type == "receipt" and "customer" in roles:
                codes = ("1130", "2300", "2310")
            elif self.transaction_type == "receipt":
                codes = ("2310",)
            elif target == "صاحب بار" or (target == "پیش‌پرداخت به شخص" and "cargo_owner" in roles) or owner_deduction:
                codes = ("2200", "1190")
            elif target == "تأمین‌کننده" or (target == "پیش‌پرداخت به شخص" and "supplier" in roles):
                codes = ("2100", "1170", "1190")
            elif target == "پیش‌پرداخت به شخص":
                codes = ("1190",)
            else:
                self._set_amount_card(self.party_balance_current_card, status="—")
                self._set_amount_card(self.party_balance_effect_card, amount=total)
                self.party_balance_effect_caption_var.set("مبلغ عملیات")
                self._set_amount_card(
                    self.party_balance_final_card, status="—",
                    note="برای این نوع عملیات محاسبه نمی‌شود",
                )
                self.party_balance_note_var.set("مانده حساب فقط برای پرداخت/دریافت مرتبط با طرف حساب محاسبه می‌شود.")
                return

            balances = self._read_party_balance_accounts(party["id"], codes)
            owner_cost = 0
            if owner_deduction:
                raw_owner_cost = str(self.owner_cost_amount_var.get() or "").strip()
                owner_cost = _parse_amount(raw_owner_cost) if raw_owner_cost else total
            preview = calculate_party_balance_preview(
                self.transaction_type, target, roles, balances, total,
                owner_cost_minor=owner_cost, owner_deduction=owner_deduction,
            )
            if not preview:
                self._set_amount_card(self.party_balance_current_card, status="—")
                self._set_amount_card(self.party_balance_effect_card, amount=total)
                self.party_balance_effect_caption_var.set("مبلغ عملیات")
                self._set_amount_card(
                    self.party_balance_final_card, status="—", note="قابل محاسبه نیست",
                )
                self.party_balance_note_var.set("برای این نوع عملیات، حساب تفصیلی طرف حساب مشخص نشده است.")
                return

            self._set_signed_amount_card(
                self.party_balance_current_card, preview["current_minor"],
                preview["positive_label"], preview["negative_label"],
            )
            self.party_balance_effect_caption_var.set(preview["effect_label"])
            self._set_amount_card(self.party_balance_effect_card, amount=preview["effect_minor"])
            self._set_signed_amount_card(
                self.party_balance_final_card, preview["final_minor"],
                preview["positive_label"], preview["negative_label"],
            )
            self.party_balance_note_var.set(preview["note"] + " | طرف حساب: " + str(party.get("display_name") or "—"))
        except Exception as exc:
            self._set_amount_card(self.party_balance_current_card, status="در دسترس نیست")
            self._set_amount_card(self.party_balance_effect_card, status="—")
            self._set_amount_card(
                self.party_balance_final_card, status="در دسترس نیست",
            )
            self.party_balance_note_var.set("مانده حساب فعلاً قابل محاسبه نیست؛ {}".format(str(exc)))

    def _refresh_component_summary(self):
        if not hasattr(self, "component_total_card"):
            return
        title = "جمع کل اجزای دریافت" if self.transaction_type == "receipt" else "جمع کل اجزای پرداخت"
        self._set_amount_card(self.component_total_card, caption=title)
        if getattr(self, "_component_input_error", False):
            self._set_amount_card(
                self.component_total_card, status="مبلغ نامعتبر",
                note="پس از اصلاح مبالغ، جمع دوباره محاسبه می‌شود",
            )
            self._set_amount_card(
                self.component_remaining_card, status="—",
                note="تا معتبرشدن مبالغ قابل محاسبه نیست",
            )
            if hasattr(self, "add_allocation_button"):
                self.add_allocation_button.configure(state="disabled")
            if hasattr(self, "allocation_amount_entry"):
                self.allocation_amount_entry.configure(state="disabled")
            self._refresh_party_balance_preview()
            return
        try:
            total = _parse_optional_amount(self.amount_var.get())
        except ValueError:
            self._set_amount_card(self.component_total_card, status="مبلغ نامعتبر")
            self._set_amount_card(self.component_remaining_card, status="—")
            if hasattr(self, "add_allocation_button"):
                self.add_allocation_button.configure(state="disabled")
            if hasattr(self, "allocation_amount_entry"):
                self.allocation_amount_entry.configure(state="disabled")
            self._refresh_party_balance_preview()
            return
        allocated = self._allocated_amount()
        remaining = max(0, total - allocated)
        self._set_amount_card(self.component_total_card, amount=total)
        self._set_amount_card(
            self.component_remaining_card, amount=remaining,
            note="تخصیص بیش از جمع کل" if allocated > total else "",
        )
        if hasattr(self, "add_allocation_button"):
            fixed_document_source = bool(self.initial_document_id or self.initial_owner_consignment_id)
            can_allocate = (self.can_create and remaining > 0
                            and not self._unallocated_advance_enabled() and not fixed_document_source
                            and not (self.transaction_type == "payment" and self.target_var.get() == "هزینه دیگر"))
            self.add_allocation_button.configure(state="normal" if can_allocate else "disabled")
            if hasattr(self, "allocation_amount_entry"):
                self.allocation_amount_entry.configure(state="normal" if can_allocate else "disabled")
        self._refresh_party_balance_preview()

    def _schedule_component_total_update(self, *_trace_args):
        """Coalesce rapid amount edits to avoid repeated layout churn while typing."""
        try:
            if self._component_total_after_id is not None:
                self.window.after_cancel(self._component_total_after_id)
        except Exception:
            pass
        try:
            self._component_total_after_id = self.window.after(
                90, self._run_scheduled_component_total_update
            )
        except Exception:
            self._component_total_after_id = None
            self._update_component_total()

    def _run_scheduled_component_total_update(self):
        self._component_total_after_id = None
        self._update_component_total()

    def _update_component_total(self, *_trace_args):
        try:
            cash = _parse_optional_amount(self.cash_amount_var.get())
            bank = _parse_optional_amount(self.bank_amount_var.get())
        except ValueError:
            # Do not let a stale total remain allocatable while a visible
            # cash/bank input contains invalid text.
            self._component_input_error = True
            self.amount_var.set("")
            self._refresh_component_summary()
            self._refresh_financial_account_balance_labels()
            # Keep the existing allocation widgets stable while the user is in
            # the middle of typing an amount (e.g. transiently empty text).
            # The input error flag prevents posting until the amount is valid.
            return
        self._component_input_error = False
        total = cash + bank + sum(int(item.get("amount_minor") or 0) for item in self.cheque_components)
        self.amount_var.set(to_persian_digits("{:,.0f}".format(total).replace(",", "٬")) if total else "")
        allocations_changed = False
        if (self.initial_document_id and self.initial_document_id in self.document_rows
                and not self._unallocated_advance_enabled()):
            document = self.document_rows[self.initial_document_id]
            if total > 0:
                party = document.get("party") or self.selected_party or {}
                self.allocations = [{
                    "allocation_type": document.get("document_type"),
                    "document_id": self.initial_document_id,
                    "document_no_snapshot": document.get("document_no") or "",
                    "amount_minor": min(total, int(document.get("open_amount") or 0)),
                    "open_amount": int(document.get("open_amount") or 0),
                    "party_id": party.get("id") or "",
                    "party_name_snapshot": party.get("display_name") or "",
                }]
            else:
                self.allocations = []
            allocations_changed = True
        elif self.initial_owner_consignment_id and not self._unallocated_advance_enabled():
            row = self.document_rows.get("owner-consignment-{}".format(self.initial_owner_consignment_id))
            additions = []
            remaining = min(total, int((row or {}).get("open_amount") or 0))
            source_rows = sorted((row or {}).get("owner_source_rows") or (), key=lambda item: (
                str(item.get("source_document_no_snapshot") or ""),
                str(item.get("invoice_no_snapshot") or ""),
                str(item.get("commission_entry_id") or ""),
            ))
            for source in source_rows:
                if remaining <= 0:
                    break
                source_open = max(0, int(source.get("open_amount") or 0))
                entry_id = str(source.get("commission_entry_id") or "")
                if not entry_id or source_open <= 0:
                    continue
                part = min(source_open, remaining)
                additions.append({
                    "allocation_type": "owner_commission_detail",
                    "document_id": source.get("invoice_id") or "",
                    "document_no_snapshot": source.get("document_no_snapshot") or "سهم صاحب بار",
                    "amount_minor": part, "open_amount": source_open,
                    "party_id": source.get("party_id") or (row.get("party") or {}).get("id", ""),
                    "party_name_snapshot": source.get("party_name_snapshot") or
                        (row.get("party") or {}).get("display_name", ""),
                    "commission_entry_id": entry_id,
                    "invoice_id": source.get("invoice_id") or "",
                    "consignment_id": source.get("consignment_id") or self.initial_owner_consignment_id,
                    "invoice_no_snapshot": source.get("invoice_no_snapshot") or "",
                    "source_document_no_snapshot": source.get("source_document_no_snapshot") or
                        (row.get("consignment") or {}).get("document_no", ""),
                    "source_payable_cap_minor": int(source.get("source_payable_cap_minor") or 0),
                })
                remaining -= part
            self.allocations = additions
            allocations_changed = True
        self._refresh_component_summary()
        self._refresh_financial_account_balance_labels()
        if allocations_changed:
            self._render_allocations()

    def _render_cheque_components(self):
        if not hasattr(self, "cheque_tree"):
            return
        for child in self.cheque_tree.get_children(""):
            self.cheque_tree.delete(child)
        for index, item in enumerate(self.cheque_components, 1):
            cheque = item.get("cheque") or item.get("payload") or {}
            kind = item.get("display_kind") or ("چک جدید" if item.get("source") == "new" else "چک ثبت‌شده")
            cheque_currency = cheque.get("currency_code") or self.currency
            self.cheque_tree.insert("", "end", iid=str(index), values=(
                kind, cheque.get("cheque_number", "—"), cheque.get("bank_name", "—"),
                self._currency_title(cheque_currency), _money_number(item.get("amount_minor")),
                cheque.get("sayadi_id") or "—",
            ))
        self.cheque_total_label_var.set("تعداد چک: {}".format(to_persian_digits(len(self.cheque_components))))
        if self.cheque_components:
            if not self.remove_cheque_button.winfo_manager():
                self.remove_cheque_button.pack(side="right", padx=(4, 0))
        else:
            self.remove_cheque_button.pack_forget()
        self._update_component_total()

    def _toggle_unallocated_advance_mode(self):
        """Switch an invoice-launched operation between invoice settlement and a true advance."""
        if self.unallocated_advance_var.get():
            self.allocations = []
            self.allocation_amount_var.set("")
        else:
            # Recalculate the tender total, then restore the selected document's
            # suggested allocation amount. The user must still confirm/add the
            # allocation explicitly; toggling the mode must never post an
            # allocation silently.
            self._update_component_total()
            try:
                if self.documents_tree.selection():
                    self._select_document()
            except Exception:
                pass
        self._render_allocations()
        self._refresh_mode_controls()

    def _load_initial_cheque_component(self):
        """Attach a previously registered cheque to the proper new financial voucher."""
        if not self.cheque_service or not self.initial_cheque_id:
            return
        cheque = self.cheque_service.get(self.initial_cheque_id)
        if not cheque:
            messagebox.showwarning("اتصال چک به سند مالی", "چک اولیه در دفتر چک پیدا نشد.", parent=self.window)
            return
        if cheque.get("direction") != ("received" if self.transaction_type == "receipt" else "issued"):
            messagebox.showwarning("اتصال چک به سند مالی", "نوع چک با نوع عملیات دریافت/پرداخت سازگار نیست.", parent=self.window)
            return
        party_id = str((self.selected_party or {}).get("id") or "")
        if not party_id or party_id != str(cheque.get("party_id") or ""):
            messagebox.showwarning("اتصال چک به سند مالی", "طرف حساب انتخاب‌شده با طرف حساب ثبت‌شده روی چک یکسان نیست.", parent=self.window)
            return
        candidates = (
            self.cheque_service.list_unlinked_received_for_receipt(party_id, self.currency)
            if self.transaction_type == "receipt" else
            self.cheque_service.list_unlinked_issued_for_payment(party_id, self.currency)
        )
        record = next((dict(item) for item in candidates
                       if str(item.get("id") or "") == self.initial_cheque_id), None)
        if record is None:
            # A cheque already attached to a voucher must not be posted a second time.
            messagebox.showinfo(
                "اتصال چک به سند مالی",
                "این چک دیگر در فهرست چک‌های ثبت‌نشدهٔ مالی نیست؛ احتمالاً قبلاً به سندی متصل شده است.",
                parent=self.window,
            )
            return
        self.cheque_components = [{
            "source": "existing", "cheque": record,
            "action": "link_received" if self.transaction_type == "receipt" else "link_issued",
            "component_type": "cheque_received" if self.transaction_type == "receipt" else "cheque_issued",
            "amount_minor": int(record.get("amount_minor") or 0),
            "display_kind": "چک دریافتی ثبت‌شده" if self.transaction_type == "receipt" else "چک پرداختی ثبت‌شده",
        }]
        self._render_cheque_components()

    def _remove_cheque_component(self):
        selection = self.cheque_tree.selection()
        if not selection:
            messagebox.showinfo("حذف چک", "ابتدا یک ردیف چک را انتخاب کنید.", parent=self.window)
            return
        index = int(selection[0]) - 1
        if 0 <= index < len(self.cheque_components):
            self.cheque_components.pop(index)
        self._render_cheque_components()

    def _open_cheque_tender_dialog(self, mode="new"):
        if not self.can_create or self.cheque_service is None:
            return
        mode = "existing" if mode == "existing" else "new"
        if self.transaction_type == "receipt" or self.target_var.get() != "هزینه دیگر":
            if not self.selected_party:
                messagebox.showwarning("طرف حساب", "ابتدا طرف حساب را انتخاب کنید.", parent=self.window)
                return
        top = tk.Toplevel(self.window)
        top.title("ثبت چک جدید برای عملیات" if mode == "new" else "انتخاب چک از فهرست")
        top.configure(bg=self.colors["background"])
        top.transient(self.window)
        top.grab_set()
        screen_w, screen_h = top.winfo_screenwidth(), top.winfo_screenheight()
        dialog_w, dialog_h = min(1080, max(900, screen_w - 70)), min(660, max(560, screen_h - 90))
        top.geometry("{}x{}".format(dialog_w, dialog_h))
        top.minsize(min(940, dialog_w), min(570, dialog_h))
        dialog_title = (
            "انتخاب چک ثبت‌شده برای پرداخت" if mode == "existing" else
            "ثبت چک جدید برای دریافت" if self.transaction_type == "receipt" else
            "ثبت چک جدید برای پرداخت"
        )
        header = build_kodkhoda_header(
            top, dialog_title,
            self.font_family, self.theme_name, height=48,
        )
        dialog_hint = (
            "از فهرست، چک واجد شرایط را انتخاب کنید؛ چک انتخاب‌شده به ترکیب همین پرداخت افزوده می‌شود."
            if mode == "existing" else
            ("برای چک پرداختی، حساب بانکی صادرکننده را از میان حساب‌های بانکی فعال انتخاب کنید؛ "
             "نام بانک روی برگه به‌تنهایی حساب بانکی محسوب نمی‌شود. شناسه صیادی اختیاری است."
             if self.transaction_type == "payment" else
             "شناسه صیادی اختیاری است؛ مبلغ هر چک به‌طور کامل در ترکیب عملیات منظور می‌شود.")
        )
        tk.Label(top, text=dialog_hint,
                 bg=self.colors["background"], fg=self.colors["muted"],
                 font=(self.font_family, 8), anchor="e", justify="right").pack(fill="x", padx=12, pady=(0, 6))
        tabs_host = tk.Frame(top, bg=self.colors["background"])
        tabs_host.pack(fill="both", expand=True, padx=10, pady=8)
        tab_content = tk.Frame(tabs_host, bg=self.colors["surface"],
                               highlightbackground=self.colors["border"], highlightthickness=1)
        tab_content.pack(fill="both", expand=True)
        new_tab = tk.Frame(tab_content, bg=self.colors["surface"])
        existing_tab = tk.Frame(tab_content, bg=self.colors["surface"])
        def show_cheque_tab(which):
            new_tab.pack_forget()
            if existing_tab is not None:
                existing_tab.pack_forget()
            if which == "existing" and existing_tab is not None:
                existing_tab.pack(fill="both", expand=True)
            else:
                new_tab.pack(fill="both", expand=True)
        # نوع پنجره از دکمهٔ فرم اصلی تعیین شده است؛ در این پنجره هیچ
        # دکمهٔ تغییر مسیر «ثبت چک جدید / انتخاب چک ثبت‌شده» تکرار نمی‌شود.
        show_cheque_tab(mode)

        new_form = tk.Frame(new_tab, bg=self.colors["surface"], padx=12, pady=12)
        new_form.pack(fill="both", expand=True)
        for col in range(4):
            new_form.grid_columnconfigure(col, weight=1 if col in (0, 2) else 0)
        number_var = tk.StringVar(master=top)
        sayadi_var = tk.StringVar(master=top)
        bank_var = tk.StringVar(master=top)
        branch_var = tk.StringVar(master=top)
        amount_var = tk.StringVar(master=top)
        issue_var = tk.StringVar(master=top, value=format_jalali(date.today(), persian_digits=True))
        due_var = tk.StringVar(master=top, value=format_jalali(date.today(), persian_digits=True))
        description_var = tk.StringVar(master=top)
        party_name = (self.selected_party or {}).get("display_name") or ""
        payee_var = tk.StringVar(master=top, value=party_name)

        def add_field(row, pair, caption, widget):
            label_col = 3 - pair * 2
            entry_col = label_col - 1
            self._label(new_form, caption).grid(row=row, column=label_col, sticky="e", padx=5, pady=7)
            widget.grid(row=row, column=entry_col, sticky="ew", padx=5, pady=7, ipady=3)

        number_entry = self._entry(new_form, 22)
        number_entry.configure(textvariable=number_var, justify="left")
        sayadi_entry = self._entry(new_form, 22)
        sayadi_entry.configure(textvariable=sayadi_var, justify="left")
        bank_combo = self._combo(new_form, IRANIAN_BANKS, 38)
        bank_combo.configure(textvariable=bank_var)
        branch_entry = self._entry(new_form, 22)
        branch_entry.configure(textvariable=branch_var)
        amount_entry = self._entry(new_form, 22)
        amount_entry.configure(textvariable=amount_var)
        bind_grouped_amount_entry(amount_entry)
        payee_holder = tk.Frame(new_form, bg=self.colors["surface"],
                                highlightbackground=self.colors["border"], highlightthickness=1)
        payee_entry = self._entry(payee_holder, 25)
        payee_entry.configure(textvariable=payee_var, state="readonly")
        def choose_cheque_party():
            picker = SearchableRecordPicker(
                top, self.parties, "party",
                lambda record: (self._on_party_chosen(record),
                                payee_var.set(str((self.selected_party or {}).get("display_name") or ""))),
                font_family=self.font_family, theme_name=self.theme_name,
                title="انتخاب طرف حساب چک",
            )
            self.cheque_party_picker = picker
        choose_party_button = build_kodkhoda_button(
            payee_holder, "انتخاب طرف حساب", choose_cheque_party,
            self.font_family, self.theme_name, primary=True, width=17,
        )
        # Pack the fixed-width action first; the expanding read-only entry then
        # takes only the remaining space and cannot cover the selection button.
        choose_party_button.pack(side="right", padx=3, pady=3)
        payee_entry.pack(side="right", fill="x", expand=True, padx=3, pady=3, ipady=2)
        add_field(0, 0, "شماره چک *", number_entry)
        add_field(0, 1, "شناسه صیادی (اختیاری)", sayadi_entry)
        add_field(1, 0, "نام بانک *", bank_combo)
        add_field(1, 1, "شعبه", branch_entry)
        # Give the party field a full row so its explicit selection button is
        # always visible on smaller Windows 7 displays.
        self._label(new_form, "طرف حساب *").grid(row=2, column=3, sticky="e", padx=5, pady=7)
        payee_holder.grid(row=2, column=0, columnspan=3, sticky="ew", padx=5, pady=7, ipady=2)

        selected_issuer_account = {"record": None}
        issuer_account_var = tk.StringVar(master=top, value="")
        issuer_account_combo = None
        if self.transaction_type == "payment":
            bank_choices = tuple(self.bank_account_options.keys())
            if not bank_choices:
                messagebox.showwarning(
                    "حساب بانکی صادرکننده",
                    "هیچ حساب بانکی فعالی تعریف نشده است. ابتدا از بخش «امور مالی ← صندوق‌ها و حساب‌های بانکی» یک حساب بانکی فعال تعریف کنید.",
                    parent=self.window,
                )
                top.destroy()
                return
            issuer_account_combo = self._combo(new_form, bank_choices, 46)
            issuer_account_combo.configure(textvariable=issuer_account_var)
            add_field(3, 0, "حساب بانکی صادرکننده *", issuer_account_combo)
            add_field(3, 1, "مبلغ چک *", amount_entry)

            def on_issuer_account_selected(_event=None):
                record = self.bank_account_options.get(issuer_account_var.get())
                selected_issuer_account["record"] = record
                if record:
                    bank_name = str(record.get("bank_name") or "").strip()
                    if bank_name in IRANIAN_BANKS:
                        bank_var.set(bank_name)
                    branch_var.set(str(record.get("branch_name") or ""))
            issuer_account_combo.bind("<<ComboboxSelected>>", on_issuer_account_selected, add="+")
            bank_combo.configure(state="disabled")
        else:
            add_field(3, 1, "مبلغ چک *", amount_entry)

        def date_picker(parent, variable, title, row, pair):
            host = tk.Frame(parent, bg=self.colors["surface"])
            entry = self._entry(host, 15)
            entry.configure(textvariable=variable, justify="center")
            entry.pack(side="right", fill="x", expand=True)
            button = build_kodkhoda_button(
                host, "انتخاب", lambda: JalaliCalendarPopup(
                    top, variable.get(), lambda value: variable.set(value),
                    self.font_family, self.theme_name,
                ), self.font_family, self.theme_name,
            )
            button.pack(side="right", padx=(4, 0))
            add_field(row, pair, title, host)
            return entry

        if self.transaction_type == "payment":
            issue_entry = date_picker(new_form, issue_var, "تاریخ صدور شمسی *", 4, 0)
            due_entry = date_picker(new_form, due_var, "تاریخ سررسید شمسی *", 4, 1)
            description_entry = self._entry(new_form, 40)
            description_entry.configure(textvariable=description_var)
            self._label(new_form, "شرح").grid(row=5, column=3, sticky="e", padx=5, pady=7)
            description_entry.grid(row=5, column=0, columnspan=3, sticky="ew", padx=5, pady=7, ipady=3)
        else:
            issue_entry = date_picker(new_form, issue_var, "تاریخ صدور شمسی *", 3, 0)
            due_entry = date_picker(new_form, due_var, "تاریخ سررسید شمسی *", 4, 0)
            description_entry = self._entry(new_form, 40)
            description_entry.configure(textvariable=description_var)
            add_field(4, 1, "شرح", description_entry)

        def save_new_cheque():
            try:
                if not number_var.get().strip():
                    raise ValueError("شماره چک الزامی است.")
                amount_value = _parse_amount(amount_var.get())
                if not bank_var.get().strip():
                    raise ValueError("نام بانک را انتخاب کنید.")
                issue_iso = _parse_jalali_date(issue_var.get())
                due_iso = _parse_jalali_date(due_var.get())
                if due_iso < issue_iso:
                    raise ValueError("تاریخ سررسید نمی‌تواند پیش از تاریخ صدور باشد.")
                person = self.selected_party or {}
                issuer_account = None
                issuer_account_id = ""
                cheque_bank_name = bank_var.get().strip()
                cheque_branch_name = branch_var.get().strip()
                if self.transaction_type == "payment":
                    issuer_account = self.bank_account_options.get(issuer_account_var.get())
                    if not issuer_account or str(issuer_account.get("account_kind") or "") != "bank":
                        raise ValueError("برای صدور چک، یک حساب بانکی فعال را در قسمت «حساب بانکی صادرکننده» انتخاب کنید.")
                    issuer_account_id = str(issuer_account.get("id") or "")
                    cheque_bank_name = str(issuer_account.get("bank_name") or "").strip()
                    cheque_branch_name = str(issuer_account.get("branch_name") or branch_var.get()).strip()
                    if not cheque_bank_name:
                        raise ValueError("نام بانک حساب انتخاب‌شده مشخص نیست؛ اطلاعات حساب بانکی را تکمیل کنید.")
                draft = {
                    "direction": "received" if self.transaction_type == "receipt" else "issued",
                    "cheque_number": number_var.get().strip(),
                    "sayadi_id": sayadi_var.get().strip(),
                    "bank_name": cheque_bank_name,
                    "branch_name": cheque_branch_name,
                    "party_id": str(person.get("id") or ""),
                    "party_name": str(person.get("display_name") or payee_var.get().strip() or "گیرنده چک"),
                    "financial_account_id": issuer_account_id,
                    "amount_minor": amount_value,
                    "currency_code": self.currency,
                    "issue_date": issue_iso,
                    "due_date": due_iso,
                    "description": description_var.get().strip(),
                }
                self.cheque_components.append({
                    "source": "new", "payload": draft, "amount_minor": amount_value,
                    "display_kind": "چک دریافتی جدید" if self.transaction_type == "receipt" else "چک پرداختی جدید",
                })
                self._render_cheque_components()
                top.destroy()
            except Exception as exc:
                messagebox.showwarning("اطلاعات چک", str(exc), parent=top)

        new_actions = tk.Frame(new_tab, bg=self.colors["surface"])
        new_actions.pack(fill="x", padx=12, pady=8)
        build_kodkhoda_button(new_actions, "افزودن چک به عملیات", save_new_cheque,
                              self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        build_kodkhoda_button(new_actions, "انصراف", top.destroy,
                              self.font_family, self.theme_name).pack(side="right", padx=4)

        person = self.selected_party or {}
        person_id = str(person.get("id") or "")
        eligible = []
        if self.transaction_type == "receipt":
            # Only unlinked received checks or a check previously endorsed to this
            # party can be attached; checks already linked to a receipt are excluded.
            for record in self.cheque_service.list_unlinked_received_for_receipt(person_id, self.currency):
                eligible.append({
                    "record": record, "action": "link_received", "component_type": "cheque_received",
                    "display_kind": "چک دریافتی ثبت‌شده",
                    "description": "چک ثبت‌شده و هنوز متصل‌نشده به سند دریافت",
                })
            for record in self.cheque_service.list_available_for_receipt(person_id, self.currency):
                eligible.append({
                    "record": record, "action": "receive_back", "component_type": "cheque_received",
                    "display_kind": "دریافت مجدد چک واگذارشده",
                    "description": "چکی که قبلاً به همین شخص واگذار شده و اکنون دریافت می‌شود",
                })
            existing_info = "چک دریافتی ثبت‌شده و واجد شرایط را جست‌وجو و انتخاب کنید."
        else:
            # Issued checks for this payee, and received checks that can legally be endorsed.
            for record in self.cheque_service.list_unlinked_issued_for_payment(person_id, self.currency):
                eligible.append({
                    "record": record, "action": "link_issued", "component_type": "cheque_issued",
                    "display_kind": "چک پرداختی ثبت‌شده",
                    "description": "چک پرداختی قبلی برای همین طرف حساب",
                })
            transferable_checks = self.cheque_service.list_available_for_payment(self.currency) if person_id else []
            for record in transferable_checks:
                eligible.append({
                    "record": record, "action": "transfer", "component_type": "cheque_transfer",
                    "display_kind": "واگذاری چک دریافتی",
                    "description": "چک دریافتیِ در اختیار فروشگاه برای واگذاری به این شخص",
                })
            existing_info = "چک‌های پرداختی قبلی همین شخص یا چک‌های دریافتیِ در اختیار فروشگاه را انتخاب کنید."
        tk.Label(existing_tab, text=existing_info, bg=self.colors["surface"], fg=self.colors["muted"],
                 font=(self.font_family, 8), anchor="e", justify="right", wraplength=760).pack(fill="x", padx=10, pady=8)
        search_host = tk.Frame(existing_tab, bg=self.colors["surface"])
        search_host.pack(fill="x", padx=10, pady=(0, 4))
        cheque_search_var = tk.StringVar(master=top, value="")
        cheque_search_entry = self._entry(search_host, 36)
        cheque_search_entry.configure(textvariable=cheque_search_var)
        cheque_search_entry.pack(side="right", fill="x", expand=True, ipady=3)
        self._label(search_host, "جست‌وجو (شماره چک، بانک، شخص یا شناسه صیادی)").pack(side="right", padx=(0, 8))
        existing_host = tk.Frame(existing_tab, bg=self.colors["surface"])
        existing_host.pack(fill="both", expand=True, padx=8, pady=5)
        existing_columns = ("action", "due", "amount_unit", "amount", "bank", "number", "party")
        existing_tree = ttk.Treeview(existing_host, columns=existing_columns, show="headings", height=8)
        style, _ = configure_kodkhoda_treeview(top, self.font_family, self.theme_name,
                                               style_prefix="ChequeTenderPicker")
        existing_tree.configure(style=style)
        configure_kodkhoda_tree_rows(existing_tree, self.theme_name)
        existing_tree._financial_force_rtl_isolation = True
        headings = {"action": "نوع استفاده", "due": "سررسید", "amount_unit": "واحد پول", "amount": "مبلغ", "bank": "بانک",
                    "number": "شماره چک", "party": "طرف حساب / دارنده"}
        widths = {"action": 155, "due": 105, "amount_unit": 76, "amount": 115, "bank": 135, "number": 125, "party": 155}
        for column in existing_columns:
            existing_tree.heading(column, text=headings[column], anchor="e")
            existing_tree.column(column, width=widths[column], minwidth=65,
                                 anchor="e", stretch=True)
        existing_tree.pack(side="right", fill="both", expand=True)
        _fit_financial_tree(existing_tree, widths, min_width=65)
        existing_map = {}
        eligible_by_id = {}
        for index, candidate in enumerate(eligible, 1):
            record = candidate["record"]
            iid = str(index)
            existing_map[iid] = candidate
            eligible_by_id[iid] = candidate
        def refresh_existing_search(*_args):
            query = cheque_search_var.get().strip()
            existing_tree.delete(*existing_tree.get_children(""))
            for iid, candidate in eligible_by_id.items():
                record = candidate["record"]
                searchable = " ".join(str(value or "") for value in (
                    candidate.get("display_kind"), record.get("cheque_number"),
                    record.get("bank_name"), record.get("sayadi_id"),
                    record.get("party_name_snapshot"), record.get("current_holder_name_snapshot"),
                    record.get("amount_minor"),
                ))
                if query and not search_matches(query, searchable):
                    continue
                existing_tree.insert("", "end", iid=iid, values=(
                    candidate["display_kind"],
                    format_jalali(date.fromisoformat(record["due_date"]), persian_digits=True),
                    self._currency_title(record["currency_code"]), _money_number(record["amount_minor"]), record["bank_name"],
                    record["cheque_number"], record.get("current_holder_name_snapshot") or record.get("party_name_snapshot") or "—",
                ))
        cheque_search_var.trace_add("write", refresh_existing_search)
        cheque_search_entry.bind("<Return>", lambda _event: refresh_existing_search())
        refresh_existing_search()
        existing_actions = tk.Frame(existing_tab, bg=self.colors["surface"])
        existing_actions.pack(fill="x", padx=10, pady=8)

        def add_existing():
            selection = existing_tree.selection()
            if not selection:
                messagebox.showinfo("انتخاب چک", "ابتدا یک چک را انتخاب کنید.", parent=top)
                return
            candidate = existing_map.get(selection[0])
            if not candidate:
                return
            record = candidate["record"]
            if any(str((item.get("cheque") or {}).get("id")) == str(record["id"]) for item in self.cheque_components):
                messagebox.showwarning("چک تکراری", "این چک قبلاً به همین عملیات اضافه شده است.", parent=top)
                return
            self.cheque_components.append({
                "source": "existing", "cheque": dict(record),
                "action": candidate["action"],
                "component_type": candidate["component_type"],
                "amount_minor": int(record["amount_minor"]),
                "display_kind": candidate["display_kind"],
            })
            self._render_cheque_components()
            top.destroy()

        build_kodkhoda_button(existing_actions, "انتخاب چک", add_existing,
                              self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        build_kodkhoda_button(existing_actions, "انصراف", top.destroy,
                              self.font_family, self.theme_name).pack(side="right", padx=4)
        if not eligible:
            tk.Label(existing_tab, text="چک واجد شرایطی برای این عملیات ثبت نشده است.",
                     bg=self.colors["surface"], fg=self.colors["muted"],
                     font=(self.font_family, 9, "bold")).pack(pady=8)
    def _collect_tender_components(self):
        components = []
        created_cheques = []
        cheque_actions = []
        cash_amount = _parse_optional_amount(self.cash_amount_var.get())
        bank_amount = _parse_optional_amount(self.bank_amount_var.get())
        if cash_amount:
            account = self.cash_account_options.get(self.cash_account_var.get())
            if not account:
                raise ValueError("برای مبلغ نقدی، صندوق فعال را انتخاب کنید.")
            components.append({"component_type": "cash", "amount_minor": cash_amount,
                               "financial_account_id": account["id"]})
        if bank_amount:
            account = self.bank_account_options.get(self.bank_account_var.get())
            if not account:
                raise ValueError("برای مبلغ واریز بانکی، حساب بانکی فعال را انتخاب کنید.")
            components.append({"component_type": "bank_transfer", "amount_minor": bank_amount,
                               "financial_account_id": account["id"]})
        if not cash_amount and not bank_amount and not self.cheque_components:
            # Preserve legacy programmatic callers. The visible total field is
            # readonly in normal use and users enter amounts only in tender cards.
            legacy_total = _parse_optional_amount(self.amount_var.get())
            if legacy_total:
                account = next(iter(self.cash_account_options.values()), None)
                if not account:
                    raise ValueError("برای ثبت مبلغ قدیمی، صندوق فعال در دسترس نیست.")
                components.append({"component_type": "cash", "amount_minor": legacy_total,
                                   "financial_account_id": account["id"]})
        try:
            # Prepare new/legacy cheque references and action records. Each action is
            # verified and finalized as one transaction in the independent cheque DB.
            for item in self.cheque_components:
                if item.get("source") == "new":
                    record = self.cheque_service.create(self.actor_user_id, item["payload"])
                    created_cheques.append(record)
                    action_name = "link_received" if self.transaction_type == "receipt" else "link_issued"
                    component_type = "cheque_received" if self.transaction_type == "receipt" else "cheque_issued"
                else:
                    record = item["cheque"]
                    action_name = item["action"]
                    component_type = item["component_type"]
                cheque_action = {
                    "cheque_id": str(record["id"]),
                    "action": action_name,
                    "amount_minor": int(item["amount_minor"]),
                    "currency_code": record.get("currency_code") or self.currency,
                    "party_id": str((self.selected_party or {}).get("id") or ""),
                    "party_name": str((self.selected_party or {}).get("display_name") or ""),
                    "note": "اتصال چک به سند {}".format("دریافت" if self.transaction_type == "receipt" else "پرداخت"),
                }
                cheque_actions.append(cheque_action)
                components.append({
                    "component_type": component_type,
                    "amount_minor": int(item["amount_minor"]),
                    "cheque_id": str(record["id"]),
                    "cheque_number_snapshot": record.get("cheque_number", ""),
                    "bank_name_snapshot": record.get("bank_name", ""),
                    "sayadi_id_snapshot": record.get("sayadi_id", ""),
                })
        except Exception:
            # A partially-created set of checks may not remain apparently active
            # when the parent financial operation has not been posted.
            for record in created_cheques:
                try:
                    self.cheque_service.cancel_unlinked_registration(
                        self.actor_user_id, record["id"],
                        "ثبت مجموعه چک‌ها و سند مالی کامل نشد.",
                    )
                except Exception:
                    # Never mask the original validation/posting error. The
                    # cheque service itself verifies that no financial link exists.
                    pass
            raise
        if not components:
            raise ValueError("حداقل یکی از بخش‌های نقدی، واریز بانکی یا چک را تکمیل کنید.")
        total = sum(int(item["amount_minor"]) for item in components)
        return components, created_cheques, cheque_actions, total

    def _build_documents(self):
        section = self._section(
            "انتخاب اختیاری فاکتور یا محموله برای تخصیص", parent=self.advanced_frame,
        )
        body = section.content
        host = tk.Frame(body, bg=self.colors["surface"])
        host.pack(fill="both", expand=True, padx=3, pady=3)
        style, self.colors = configure_kodkhoda_treeview(
            self.window, self.font_family, self.theme_name, style_prefix="FinancialOpenDocs")
        self.documents_tree = ttk.Treeview(host, columns=self.DOC_COLUMNS,
                                           displaycolumns=self.DOC_COLUMNS, show="headings",
                                           style=style, height=4, selectmode="browse")
        configure_kodkhoda_tree_rows(self.documents_tree, self.theme_name)
        self.documents_tree._financial_force_rtl_isolation = True
        widths = {"amount_unit": 76, "balance": 145, "date": 130, "document": 210, "row": 55}
        for key in self.DOC_COLUMNS:
            self.documents_tree.heading(key, text=self.DOC_HEADINGS[key], anchor="e")
            self.documents_tree.column(key, width=widths[key], minwidth=55,
                                       anchor="e" if key != "row" else "center", stretch=True)
        scrollbar = ttk.Scrollbar(host, orient="vertical", command=self.documents_tree.yview)
        self.documents_tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="left", fill="y")
        self.documents_tree.pack(side="right", fill="both", expand=True)
        _fit_financial_tree(self.documents_tree, widths, min_width=54)
        self.documents_tree.bind("<<TreeviewSelect>>", self._select_document)
        self.documents_tree.bind("<Double-1>", self._on_document_double_click)
        # Amounts related to the selected invoices/consignments use the same
        # separated number/unit cards as the party statement summary.
        self.documents_credit_var = tk.StringVar(master=self.frame, value="")  # caption-only compatibility state
        self.documents_summary_host = tk.Frame(body, bg=self.colors["surface"])
        self.documents_summary_host.pack(fill="x", padx=4, pady=(2, 3))
        self.documents_summary_host.grid_columnconfigure(0, weight=1, uniform="financial-document-summary")
        self.documents_summary_host.grid_columnconfigure(1, weight=1, uniform="financial-document-summary")
        self.documents_summary_cards = []
        # Keep the parenthetical phrase in the same RTL run as its caption.
        # Isolating only the bracketed fragment splits its punctuation from the
        # Persian sentence and makes classic Tk/Windows place brackets wrongly.
        unallocated_text = "ثبت به‌عنوان پیش‌دریافت / پیش‌پرداخت بدون تخصیص"
        unallocated_row, self.unallocated_advance_check, _unallocated_label = build_rtl_checkbox(
            self.main_options_host, unallocated_text, self.unallocated_advance_var,
            self.font_family, bg=self.colors["accent_soft"], fg=self.colors["text"],
            selectcolor="#FFFFFF", command=self._toggle_unallocated_advance_mode,
            font_size=9, bold=True, padx=8, isolate=True,
        )
        # A visible border/indicator is important on older Windows classic Tk themes.
        self.unallocated_advance_check.configure(
            width=2, indicatoron=True, relief="flat", bd=0,
            highlightthickness=1, highlightbackground=self.colors["border"],
            highlightcolor=self.colors["accent"], padx=3,
        )
        unallocated_row.pack(side="right", fill="x", expand=True, padx=4, pady=(2, 4), anchor="e")
        action = tk.Frame(body, bg=self.colors["surface"])
        action.pack(fill="x", padx=4, pady=(1, 4))
        self.allocation_amount_var = tk.StringVar(master=self.frame)
        self.allocation_amount_entry = self._entry(action, 18)
        self.allocation_amount_entry.configure(textvariable=self.allocation_amount_var)
        bind_grouped_amount_entry(self.allocation_amount_entry)
        self.allocation_amount_entry.pack(side="right", padx=4)
        self._label(action, "مبلغ تخصیص به سند انتخاب‌شده").pack(side="right", padx=4)
        self.add_allocation_button = build_kodkhoda_button(
            action, "افزودن تخصیص", self._add_allocation, self.font_family, self.theme_name,
            primary=True,
        )
        self.add_allocation_button.pack(side="right", padx=4)
        self.apply_advance_button = build_kodkhoda_button(
            action, "تخصیص پیش‌دریافت / پیش‌پرداخت قبلی", self._open_advance_dialog,
            self.font_family, self.theme_name,
        )
        self.apply_advance_button.pack(side="right", padx=4)
        self.document_history_button = build_kodkhoda_button(
            action, "گردش مالی فاکتور", self._show_selected_document_history,
            self.font_family, self.theme_name,
        )
        self.document_history_button.pack(side="right", padx=4)
        self.owner_allocation_hint_label = tk.Label(
            body,
            text="با انتخاب بارنامه، مانده خالص پس از کسر هزینه‌ها و پرداخت‌های قبلی در کادر تخصیص درج می‌شود؛ برای پرداخت بخشی، مبلغ را کمتر کنید.",
            bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 8), anchor="e", justify="right", wraplength=1100,
        )
        if self.transaction_type == "payment" and self.target_var.get() == "صاحب بار":
            self.owner_allocation_hint_label.pack(fill="x", padx=6, pady=(0, 4))

    def _build_allocations(self):
        section = self._section("تخصیص‌های این عملیات", parent=self.advanced_frame)
        body = section.content
        host = tk.Frame(body, bg=self.colors["surface"])
        host.pack(fill="both", expand=True, padx=3, pady=3)
        style, self.colors = configure_kodkhoda_treeview(
            self.window, self.font_family, self.theme_name, style_prefix="FinancialAllocations")
        self.alloc_tree = ttk.Treeview(host, columns=self.ALLOC_COLUMNS,
                                       displaycolumns=self.ALLOC_COLUMNS, show="headings",
                                       style=style, height=3, selectmode="browse")
        configure_kodkhoda_tree_rows(self.alloc_tree, self.theme_name)
        self.alloc_tree._financial_force_rtl_isolation = True
        allocation_widths = {"amount_unit": 76, "amount": 145, "document": 250, "row": 55}
        for key, width in allocation_widths.items():
            self.alloc_tree.heading(key, text=self.ALLOC_HEADINGS[key], anchor="e")
            self.alloc_tree.column(key, width=width, minwidth=52,
                                   anchor="e" if key != "row" else "center", stretch=True)
        self.alloc_tree.pack(side="right", fill="both", expand=True)
        _fit_financial_tree(self.alloc_tree, allocation_widths, min_width=52)
        self.remove_allocation_button = build_kodkhoda_button(
            body, "حذف تخصیص انتخاب‌شده", self._remove_allocation,
            self.font_family, self.theme_name,
        )
        self.remove_allocation_button.pack(anchor="e", padx=4, pady=(0, 3))
        allocation_summary_host = tk.Frame(body, bg=self.colors["surface"])
        allocation_summary_host.pack(fill="x", padx=3, pady=(1, 4))
        allocation_summary_host.grid_columnconfigure(0, weight=1, uniform="financial-allocation-summary")
        allocation_summary_host.grid_columnconfigure(1, weight=1, uniform="financial-allocation-summary")
        self.allocation_total_card = self._create_amount_card(
            allocation_summary_host, "جمع تخصیص", compact=True, accent=True,
        )
        self.allocation_total_card["frame"].grid(row=0, column=1, sticky="nsew", padx=(0, 3))
        self.allocation_remainder_card = self._create_amount_card(
            allocation_summary_host, "مانده تخصیص‌نیافته", compact=True,
        )
        self.allocation_remainder_card["frame"].grid(row=0, column=0, sticky="nsew", padx=(3, 0))
        self.allocation_total_var = self.allocation_total_card["amount_var"]
        self.allocation_remainder_var = self.allocation_remainder_card["amount_var"]
        self.allocation_summary = allocation_summary_host

    def _build_recent(self):
        section = self._section("آخرین دریافت‌ها و پرداخت‌ها", parent=self.advanced_frame)
        body = section.content
        host = tk.Frame(body, bg=self.colors["surface"])
        host.pack(fill="both", expand=True, padx=3, pady=3)
        style, self.colors = configure_kodkhoda_treeview(
            self.window, self.font_family, self.theme_name, style_prefix="FinancialTransactions")
        self.recent_tree = ttk.Treeview(host, columns=self.TX_COLUMNS,
                                        displaycolumns=self.TX_COLUMNS, show="headings",
                                        style=style, height=4, selectmode="browse")
        configure_kodkhoda_tree_rows(self.recent_tree, self.theme_name)
        self.recent_tree._financial_force_rtl_isolation = True
        widths = {"status": 90, "amount_unit": 76, "amount": 135, "party": 180, "kind": 90, "date": 115, "number": 150, "attachments": 105}
        for key in self.TX_COLUMNS:
            self.recent_tree.heading(key, text=self.TX_HEADINGS[key], anchor="e")
            self.recent_tree.column(key, width=widths[key], minwidth=48,
                                    anchor="e" if key not in ("status", "kind") else "center", stretch=True)
        recent_scrollbar = ttk.Scrollbar(host, orient="vertical", command=self.recent_tree.yview)
        self.recent_tree.configure(yscrollcommand=recent_scrollbar.set)
        recent_scrollbar.pack(side="left", fill="y")
        self.recent_tree.pack(side="right", fill="both", expand=True)
        _fit_financial_tree(self.recent_tree, widths, min_width=48)
        self.recent_tree.bind("<Double-1>", self._on_recent_double_click)
        recent_actions = tk.Frame(body, bg=self.colors["surface"])
        recent_actions.pack(anchor="e", padx=4, pady=(0, 3))
        self.transaction_detail_button = build_kodkhoda_button(
            recent_actions, "مشاهده جزئیات دریافت / پرداخت", self._show_selected_transaction_details,
            self.font_family, self.theme_name,
        )
        self.transaction_detail_button.pack(side="right", padx=(3, 0))
        self.transaction_attachments_button = build_kodkhoda_button(
            recent_actions, "فایل‌های ضمیمه سند انتخاب‌شده", self.attach_selected_transaction,
            self.font_family, self.theme_name,
        )
        self.transaction_attachments_button.pack(side="right", padx=(3, 0))
        if self._is_system_owner_for_lifecycle():
            self.edit_transaction_button = build_kodkhoda_button(
                recent_actions, "ویرایش سند انتخاب‌شده", self._edit_selected_transaction,
                self.font_family, self.theme_name,
            )
            self.edit_transaction_button.pack(side="right", padx=(3, 0))
            self.delete_transaction_button = build_kodkhoda_button(
                recent_actions, "حذف منطقی سند", self._delete_selected_transaction,
                self.font_family, self.theme_name,
            )
            self.delete_transaction_button.pack(side="right", padx=(3, 0))
        bind_mousewheel_scrolling(self.recent_tree, host, axis="y")

    def _build_footer(self):
        footer = tk.Frame(self.frame, bg=self.colors["surface"],
                          highlightthickness=1, highlightbackground=self.colors["border"])
        footer.pack(side="bottom", fill="x", padx=8, pady=(3, 5))
        self.save_button_text = "ثبت دریافت" if self.transaction_type == "receipt" else "ثبت پرداخت"
        self.save_button = build_kodkhoda_button(
            footer, self.save_button_text,
            self._save, self.font_family, self.theme_name, primary=True,
        )
        self.save_button.pack(side="right", padx=4)
        self.pending_attachments_button = build_rtl_caption_button(
            footer, "مدارک مستند (اختیاری)", self.choose_pending_attachments,
            font_family=self.font_family, font_size=8,
            bg=self.colors["button"], fg=self.colors["button_text"],
            hover_bg=self.colors["navy_2"], active_bg=self.colors["accent"],
            border=self.colors["border"], padx=9, pady=4,
        )
        self.pending_attachments_button.pack(side="right", padx=4)
        self.pending_attachments_count_var = tk.StringVar(master=footer, value="")
        tk.Label(footer, textvariable=self.pending_attachments_count_var,
                 bg=self.colors["background"], fg=self.colors["muted"],
                 font=(self.font_family, 8), anchor="e").pack(side="right", padx=(2, 5))
        self.refresh_button = build_kodkhoda_button(
            footer, "به‌روزرسانی", self._refresh_all, self.font_family, self.theme_name,
        )
        self.refresh_button.pack(side="right", padx=4)
        self.close_button = build_kodkhoda_button(
            footer, "بازگشت", self.on_close or (lambda: None), self.font_family, self.theme_name,
        )
        self.close_button.pack(side="right", padx=4)
        if not self.can_create:
            self.save_button.configure(state="disabled")

    def _sync_source_documents(self):
        try:
            self.accounting_sync_service.sync_operational_documents(
                self.sales_service, self.purchase_service, self.actor_user_id or "system",
                consignment_service=self.consignment_service, base_currency=self.currency)
        except Exception as exc:
            messagebox.showwarning("همگام‌سازی اسناد مالی",
                                   "تطبیق فاکتورها با دفترکل کامل نشد؛ ثبت عملیات جدید تا رفع خطا متوقف می‌شود.\n\n{}".format(exc),
                                   parent=self.window)
            self.sync_error = str(exc)
        else:
            self.sync_error = ""

    def _financial_account_label(self, item):
        """Identify a bank account by office, bank and account number."""
        if item.get("account_kind") == "cashbox":
            parts = ["صندوق", item.get("title", "")]
            if item.get("cashbox_code"):
                parts.append("کد {}".format(to_persian_digits(item["cashbox_code"])))
        else:
            office_name = item.get("title") or "دفتر بدون نام"
            bank_name = item.get("bank_name") or "بانک بدون نام"
            account_number = item.get("account_number") or "شماره حساب ثبت نشده"
            parts = [office_name, bank_name, to_persian_digits(account_number)]
        return " / ".join(str(part).strip() for part in parts if str(part or "").strip())

    def _account_details_text(self, item):
        if not item:
            return ""
        if item.get("account_kind") == "cashbox":
            pieces = ["صندوق: {}".format(item.get("title") or "—")]
            if item.get("cashbox_code"):
                pieces.append("کد صندوق: {}".format(item["cashbox_code"]))
            return "  |  ".join(pieces)
        bank_name = str(item.get("bank_name") or "—").strip()
        bank_label = bank_name if bank_name.startswith("بانک ") else "بانک {}".format(bank_name)
        return "دفتر: {} / بانک: {} / شماره حساب: {}".format(
            item.get("title") or "—", bank_label,
            to_persian_digits(item.get("account_number") or "ثبت نشده"),
        )

    def _load_financial_accounts(self):
        self.account_labels = {}
        self.cash_account_options = {}
        self.bank_account_options = {}
        accounts = self.financial_setup_service.get_accounts(active_only=True) if self.financial_setup_service else []
        for item in accounts:
            base_label = self._financial_account_label(item)
            label = base_label
            duplicate_index = 2
            while label in self.account_labels:
                label = "{} | گزینه {}".format(base_label, to_persian_digits(duplicate_index))
                duplicate_index += 1
            self.account_labels[label] = item
            target = self.cash_account_options if item.get("account_kind") == "cashbox" else self.bank_account_options
            target[label] = item
        if hasattr(self, "cash_account_combo"):
            self.cash_account_combo.configure(values=tuple(self.cash_account_options.keys()))
            if self.cash_account_options and self.cash_account_var.get() not in self.cash_account_options:
                self.cash_account_var.set(next(iter(self.cash_account_options)))
            elif not self.cash_account_options:
                self.cash_account_var.set("")
        if hasattr(self, "bank_account_combo"):
            self.bank_account_combo.configure(values=tuple(self.bank_account_options.keys()))
            if self.bank_account_options and self.bank_account_var.get() not in self.bank_account_options:
                self.bank_account_var.set(next(iter(self.bank_account_options)))
            elif not self.bank_account_options:
                self.bank_account_var.set("")
        # Disable unavailable methods and choose the first usable default.
        if getattr(self, "tender_mode_buttons", None):
            self.tender_mode_buttons["cash"].configure(
                state="normal" if self.can_create and self.cash_account_options else "disabled")
            self.tender_mode_buttons["bank"].configure(
                state="normal" if self.can_create and self.bank_account_options else "disabled")
            cheque_available = bool(self.can_create and self.cheque_service is not None)
            self.tender_mode_buttons["cheque"].configure(
                state="normal" if cheque_available else "disabled")
            any_method = bool(self.cash_account_options or self.bank_account_options or cheque_available)
            self.tender_mode_buttons["mixed"].configure(
                state="normal" if self.can_create and any_method else "disabled")
            if not self.cash_account_options and self.bank_account_options:
                self._apply_tender_mode("bank", initial=True)
            elif not self.cash_account_options and not self.bank_account_options and cheque_available:
                self._apply_tender_mode("cheque", initial=True)
        self._refresh_financial_account_balance_labels()

    def _financial_ledger_balance(self, account):
        """Read the live posted balance for one linked cashbox/bank account."""
        if not account:
            return None
        reader = self.accounting_sync_service or self.service
        try:
            links = reader.list_financial_account_links()
            link = next((item for item in links
                         if str(item.get("financial_account_id") or "") == str(account.get("id") or "")), None)
            if not link:
                return None
            balance = reader.get_account_balance(link.get("ledger_account_id"), self.currency)
            return int(balance.get("normal_balance_minor") or 0)
        except Exception:
            return None

    def _refresh_financial_account_balance_labels(self, *_event_args):
        """Update selected-account cards with separate current/projected money values."""
        if not hasattr(self, "cash_balance_current_card") or not hasattr(self, "bank_balance_current_card"):
            return
        is_payment = self.transaction_type == "payment"
        selections = (
            (self.cash_account_options.get(self.cash_account_var.get()), self.cash_amount_var.get(),
             self.cash_balance_current_card, self.cash_balance_projected_card),
            (self.bank_account_options.get(self.bank_account_var.get()), self.bank_amount_var.get(),
             self.bank_balance_current_card, self.bank_balance_projected_card),
        )
        for account, amount_text, current_card, projected_card in selections:
            projected_label = projected_card["amount_label"]
            if not account:
                self._set_amount_card(current_card, status="حساب انتخاب نشده")
                self._set_amount_card(projected_card, status="—")
                projected_label.configure(fg=self.colors["muted"])
                continue
            balance = self._financial_ledger_balance(account)
            if balance is None:
                self._set_amount_card(current_card, status="در دسترس نیست", note="مانده دفترکل خوانده نشد")
                self._set_amount_card(projected_card, status="—")
                projected_label.configure(fg=self.colors["muted"])
                continue
            self._set_amount_card(current_card, amount=balance)
            try:
                amount = _parse_optional_amount(amount_text)
            except ValueError:
                self._set_amount_card(projected_card, status="مبلغ نامعتبر")
                projected_label.configure(fg=self.colors["muted"])
                continue
            projected = balance - amount if is_payment else balance + amount
            self._set_amount_card(projected_card, amount=projected)
            try:
                projected_label.configure(
                    fg=(self.colors.get("danger", "#B42318") if projected < 0 else self.colors["navy"]),
                )
            except Exception:
                pass

    def _load_expense_accounts(self):
        self.expense_labels = {}
        if self.expense_combo is None:
            return
        try:
            accounts = self.service.list_accounts(active_only=True, include_groups=False)
        except Exception:
            accounts = []
        for item in accounts:
            if item.get("account_type") == "expense" and item.get("is_postable"):
                self.expense_labels["{} - {}".format(item["account_code"], item["account_name"])] = item
        self.expense_combo.configure(values=tuple(self.expense_labels.keys()))
        if self.expense_labels and not self.expense_var.get():
            self.expense_var.set(next(iter(self.expense_labels)))

    def _suggest_expense_account_code(self):
        """Return an unused, predictable account code for a user expense title."""
        try:
            accounts = self.service.list_accounts(active_only=False, include_groups=True)
        except Exception:
            accounts = []
        used = {str(item.get("account_code") or "") for item in accounts}
        # Reserve the 5300 range for user-defined miscellaneous expense items.
        for code in range(5301, 5400):
            if str(code) not in used:
                return str(code)
        for code in range(5001, 6000):
            if str(code) not in used:
                return str(code)
        raise ValueError("کد آزاد برای سرفصل هزینه پیدا نشد. با مدیر سیستم تماس بگیرید.")

    def _open_add_expense_category(self):
        """Create a persistent user-defined expense account beneath the expense group."""
        if not self.can_create or self.expense_combo is None:
            return
        try:
            account_code = self._suggest_expense_account_code()
            accounts = self.service.list_accounts(active_only=True, include_groups=True)
            expense_parent = next((item for item in accounts
                                   if str(item.get("account_code")) == "5000"
                                   and item.get("account_type") == "expense"
                                   and not item.get("is_postable")), None)
            if not expense_parent:
                raise ValueError("گروه اصلی «هزینه‌ها» در کدینگ حساب‌ها پیدا نشد.")
        except Exception as exc:
            messagebox.showerror("افزودن عنوان هزینه", str(exc), parent=self.window)
            return

        top = tk.Toplevel(self.window)
        top.title("افزودن عنوان هزینه")
        top.configure(bg=self.colors["background"])
        top.transient(self.window)
        top.grab_set()
        top.resizable(False, False)
        build_kodkhoda_header(
            top, "تعریف عنوان جدید برای سایر هزینه‌ها", self.font_family,
            self.theme_name, height=48,
        )
        body = tk.Frame(top, bg=self.colors["surface"], padx=14, pady=12,
                        highlightbackground=self.colors["border"], highlightthickness=1)
        body.pack(fill="both", expand=True, padx=10, pady=8)
        tk.Label(body, text="عنوان هزینه جدید", bg=self.colors["surface"],
                 fg=self.colors["text"], font=(self.font_family, 9, "bold"),
                 anchor="e").pack(fill="x", pady=(0, 4))
        name_var = tk.StringVar(master=top)
        name_entry = self._entry(body, 34)
        name_entry.configure(textvariable=name_var)
        name_entry.pack(fill="x", ipady=4, pady=(0, 8))
        tk.Label(body, text="کد حساب پیشنهادی", bg=self.colors["surface"],
                 fg=self.colors["text"], font=(self.font_family, 8),
                 anchor="e").pack(fill="x", pady=(0, 3))
        code_entry = self._entry(body, 18)
        code_entry.configure(state="normal", justify="center")
        code_entry.insert(0, to_persian_digits(account_code))
        code_entry.configure(state="disabled")
        code_entry.pack(anchor="e", ipady=3)
        tk.Label(body, text="این عنوان به فهرست حساب هزینه اضافه می‌شود و در ثبت‌های بعدی قابل انتخاب خواهد بود.",
                 bg=self.colors["surface"], fg=self.colors["muted"],
                 font=(self.font_family, 8), anchor="e", justify="right",
                 wraplength=390).pack(fill="x", pady=(8, 2))

        actions = tk.Frame(body, bg=self.colors["surface"])
        actions.pack(fill="x", pady=(9, 0))

        def save_category():
            name = name_var.get().strip()
            if not name:
                messagebox.showwarning("عنوان هزینه", "عنوان هزینه را وارد کنید.", parent=top)
                name_entry.focus_set()
                return
            if len(name) > 160:
                messagebox.showwarning("عنوان هزینه", "عنوان هزینه نباید بیش از ۱۶۰ نویسه باشد.", parent=top)
                return
            try:
                created = self.service.create_account({
                    "account_code": account_code,
                    "account_name": name,
                    "account_type": "expense",
                    "normal_side": "debit",
                    "parent_account_id": expense_parent["id"],
                }, self.actor_user_id)
                if not created:
                    raise ValueError("عنوان هزینه ایجاد نشد.")
                self._load_expense_accounts()
                selected_label = next((label for label, item in self.expense_labels.items()
                                       if str(item.get("id")) == str(created.get("id"))), "")
                if selected_label:
                    self.expense_var.set(selected_label)
                top.destroy()
            except Exception as exc:
                messagebox.showerror("ثبت عنوان هزینه", str(exc), parent=top)

        build_kodkhoda_button(
            actions, "ثبت عنوان", save_category, self.font_family,
            self.theme_name, primary=True,
        ).pack(side="right", padx=3)
        build_kodkhoda_button(
            actions, "انصراف", top.destroy, self.font_family, self.theme_name,
        ).pack(side="right", padx=3)
        name_entry.focus_set()

    def _role_for_mode(self):
        if self.transaction_type == "receipt":
            return ""
        target = self.target_var.get()
        if target == "صاحب بار":
            return "cargo_owner"
        if target == "هزینه دیگر":
            return "cargo_owner" if bool(getattr(self, "owner_deduct_var", None) and self.owner_deduct_var.get()) else ""
        if target == "پیش‌پرداخت به شخص":
            return ""
        return "supplier"

    def _party_label(self, item):
        return "{} — {}".format(
            item.get("display_name", "طرف حساب"),
            to_persian_digits(item.get("party_number", "")),
        ).strip(" —")

    def _load_parties(self):
        role = self._role_for_mode()
        # An empty role means all active persons; this is required for
        # role-independent receipts and universal person prepayments.
        self.parties = self.party_service.list_parties(role=role, status="فعال")
        self.party_labels = {}
        for item in self.parties:
            base_label = self._party_label(item)
            label = base_label
            duplicate_index = 2
            while label in self.party_labels:
                label = "{} – {}".format(base_label, to_persian_digits(duplicate_index))
                duplicate_index += 1
            self.party_labels[label] = item
        self.party_combo.configure(values=tuple(self.party_labels.keys()))
        selected_id = str((self.selected_party or {}).get("id") or "")
        valid_party = next((row for row in self.parties if str(row.get("id")) == selected_id), None)
        self.selected_party = dict(valid_party) if valid_party else None
        if self.selected_party:
            label = next((key for key, row in self.party_labels.items()
                          if str(row.get("id")) == selected_id), "")
            self.party_var.set(label)
        else:
            self.party_var.set("")

    def _on_party_chosen(self, record):
        if not isinstance(record, dict) or not record.get("id"):
            return
        wanted_id = str(record.get("id"))
        valid_party = next((row for row in self.parties if str(row.get("id")) == wanted_id), None)
        if valid_party is None:
            # Refresh the role-filtered registry to handle a just-created party
            # or a record that was edited while the picker was open.
            self._load_parties()
            valid_party = next((row for row in self.parties if str(row.get("id")) == wanted_id), None)
        if valid_party is None:
            messagebox.showwarning(
                "طرف حساب", "این شخص برای نوع عملیات انتخاب‌شده فعال نیست.", parent=self.window,
            )
            return
        if str((self.selected_party or {}).get("id") or "") != wanted_id:
            self.cheque_components = []
            # Never carry an old party's allocations into a new party's
            # financial operation. This is especially important for the
            # owner-wide cargo_owner_balance allocation (document_id="").
            self.allocations = []
            if hasattr(self, "cheque_tree"):
                self._render_cheque_components()
            if hasattr(self, "alloc_tree"):
                self._render_allocations()
        self.selected_party = dict(valid_party)
        label = next((key for key, row in self.party_labels.items()
                      if str(row.get("id")) == wanted_id), None)
        if label is None:
            label = self._party_label(valid_party)
            self.party_labels[label] = dict(valid_party)
            self.party_combo.configure(values=tuple(self.party_labels.keys()))
        self.party_var.set(label)
        self._load_documents()
        if (getattr(self, "transaction_type", "") == "payment"
                and getattr(self, "target_var", None) is not None
                and self.target_var.get() == "هزینه دیگر"
                and bool(getattr(self, "owner_deduct_var", None) and self.owner_deduct_var.get())):
            self._load_owner_charge_consignments()
        # The unallocated-advance checkbox is party-dependent.  The searchable
        # picker calls this callback directly, so without refreshing mode
        # controls here the checkbox could remain disabled after a party was
        # successfully selected.
        self._refresh_mode_controls()
        self._refresh_party_balance_preview()

    def _choose_party(self):
        if not self.can_create:
            return
        role = self._role_for_mode()
        title = {
            "customer": "انتخاب خریدار",
            "supplier": "انتخاب تأمین‌کننده",
            "cargo_owner": "انتخاب صاحب بار",
        }.get(role, "انتخاب شخص")
        self.party_picker = SearchableRecordPicker(
            self.window, self.parties, "party", self._on_party_chosen,
            font_family=self.font_family, theme_name=self.theme_name, title=title,
        )

    def _quick_add_party(self):
        role = self._role_for_mode()
        if not self.can_create or not role:
            messagebox.showinfo("افزودن شخص", "برای ثبت شخص جدید با سمت دلخواه، از بخش اشخاص و طرف‌حساب‌ها اقدام کنید.", parent=self.window)
            return
        open_party_quick_add(
            self.window, self.party_service, role, self.actor_user_id,
            self._on_party_chosen, self.font_family, self.theme_name,
        )

    def _on_party_selected(self, _event=None):
        # Retain compatibility with direct selection from the readonly list;
        # the UUID-backed record remains the source of truth for posting.
        record = self.party_labels.get(self.party_var.get())
        if record:
            self._on_party_chosen(record)
        else:
            self.selected_party = None
            self._load_documents_for_no_party()
            self._refresh_mode_controls()
            self._refresh_party_balance_preview()

    def _load_documents_for_no_party(self):
        if not hasattr(self, "documents_tree"):
            return
        for child in self.documents_tree.get_children(""):
            self.documents_tree.delete(child)
        self.document_rows = {}
        self.allocations = []
        self.pending_attachment_paths = []
        self.pending_attachments_count_var.set("")
        self._render_allocations()
        self._clear_documents_summary()

    def _on_owner_deduction_toggled(self):
        """Toggle the optional, simple waybill link for an owner-borne expense."""
        self.selected_party = None
        self.party_var.set("")
        self.owner_cost_consignment_var.set("")
        self.owner_cost_amount_var.set("")
        self.owner_cost_consignment_options = {}
        self._load_parties()
        self._refresh_mode_controls()
        if self.owner_deduct_var.get():
            self.owner_cost_hint.configure(
                text="صاحب بار و بارنامه را انتخاب کنید. مبلغ خالی باشد، کل این هزینه کسر می‌شود؛ هزینه حملی را که قبلاً در بارنامه ثبت کرده‌اید دوباره وارد نکنید.")
        else:
            self.owner_cost_hint.configure(
                text="این گزینه برای هزینه‌ای است که فروشگاه به‌جای صاحب بار پرداخت می‌کند؛ هزینه ثبت‌شده در بارنامه را دوباره وارد نکنید.")

    def _load_owner_charge_consignments(self):
        self.owner_cost_consignment_options = {}
        self.owner_cost_consignment_var.set("")
        party_id = str((self.selected_party or {}).get("id") or "")
        service = self.consignment_service
        if not party_id or service is None:
            self.owner_cost_consignment_combo.configure(values=())
            return
        try:
            rows = service.list(status="تأییدشده", owner_party_id=party_id) or ()
        except Exception:
            rows = ()
        labels = []
        for row in rows:
            row = dict(row)
            if str(row.get("owner_party_id") or party_id) != party_id:
                continue
            label = "{} - {}".format(
                to_persian_digits(row.get("document_no") or "بدون شماره"),
                to_persian_digits(row.get("jalali_date") or ""),
            )
            self.owner_cost_consignment_options[label] = row
            labels.append(label)
        self.owner_cost_consignment_combo.configure(values=tuple(labels))
        if len(labels) == 1:
            self.owner_cost_consignment_var.set(labels[0])

    def _on_target_changed(self):
        self.cheque_components = []
        if hasattr(self, "cheque_tree"):
            self._render_cheque_components()
        self.selected_party = None
        self.party_var.set("")
        self.expense_var.set("")
        if getattr(self, "owner_deduct_var", None) is not None:
            self.owner_deduct_var.set(False)
        if getattr(self, "owner_cost_consignment_var", None) is not None:
            self.owner_cost_consignment_var.set("")
        if getattr(self, "owner_cost_amount_var", None) is not None:
            self.owner_cost_amount_var.set("")
        if hasattr(self, "owner_cost_consignment_options"):
            self.owner_cost_consignment_options = {}
        self._load_parties()
        self._load_expense_accounts()
        self.allocations = []
        self._render_allocations()
        self._load_documents()
        self._refresh_mode_controls()

    def _refresh_mode_controls(self):
        # A few pure document/allocation helpers are also exercised with a
        # deliberately partial frame in unit tests. During normal UI use these
        # attributes are always present; skip only the visual-mode refresh when
        # called before the complete form has been constructed.
        if not hasattr(self, "transaction_type") or not hasattr(self, "target_var"):
            return
        is_expense = self.transaction_type == "payment" and self.target_var.get() == "هزینه دیگر"
        is_party_advance = self.transaction_type == "payment" and self.target_var.get() == "پیش‌پرداخت به شخص"
        owner_expense = bool(is_expense and getattr(self, "owner_deduct_var", None)
                             and self.owner_deduct_var.get())
        party_disabled = (is_expense and not owner_expense) or not self.can_create
        party_state = "disabled" if party_disabled else "readonly"
        self.party_combo.configure(state=party_state)
        self.party_search_button.configure(state="disabled" if party_disabled else "normal")
        if self.party_add_button is not None:
            self.party_add_button.configure(
                state="disabled" if party_disabled or is_party_advance or not self._role_for_mode() else "normal")
        if getattr(self, "owner_cost_box", None) is not None:
            if owner_expense:
                self.owner_cost_box.grid()
                self.owner_cost_consignment_combo.configure(state="readonly" if self.can_create else "disabled")
                self.owner_cost_amount_entry.configure(state="normal" if self.can_create else "disabled")
            else:
                self.owner_cost_box.grid_remove()
        if getattr(self, "owner_deduct_check", None) is not None:
            self.owner_deduct_check.configure(state="normal" if is_expense and self.can_create else "disabled")
        if self.expense_combo is not None:
            if is_expense:
                self.expense_box.grid()
            else:
                self.expense_box.grid_remove()
            self.expense_combo.configure(state="readonly" if is_expense and self.can_create else "disabled")
        if self.target_combo is not None:
            self.target_combo.configure(state="disabled" if self.fixed_target or not self.can_create else "readonly")
        is_advance_target = (
            (self.transaction_type == "receipt" and self.selected_party is not None
             and "customer" in self.selected_party.get("roles", ()))
            or (self.transaction_type == "payment" and self.target_var.get() == "تأمین‌کننده"
                and self.selected_party is not None
                and "supplier" in self.selected_party.get("roles", ()))
        )
        fixed_document_source = bool(self.initial_document_id or self.initial_owner_consignment_id)
        selected_document = None
        try:
            selection = self.documents_tree.selection()
            selected_document = self.document_rows.get(selection[0]) if selection else None
        except Exception:
            selected_document = None
        has_advance_document = bool(selected_document and selected_document.get("document_type") in
                                    ("sales_invoice", "purchase_invoice"))
        allocation_blocked = (
            is_expense or is_party_advance or self.unallocated_advance_var.get()
            or (self.transaction_type == "receipt" and self.selected_party is not None
                and "customer" not in self.selected_party.get("roles", ()))
        )
        if fixed_document_source or allocation_blocked:
            self.documents_tree.configure(selectmode="none")
            self.add_allocation_button.configure(state="disabled")
            self.remove_allocation_button.configure(state="disabled")
        else:
            self.documents_tree.configure(selectmode="browse")
            self.remove_allocation_button.configure(state="normal" if self.can_create else "disabled")
            self.add_allocation_button.configure(
                state="normal" if self.can_create and self._available_allocation_amount() > 0 else "disabled")
        self.apply_advance_button.configure(
            state="normal" if (self.can_create and is_advance_target and has_advance_document
                                and not self.unallocated_advance_var.get()) else "disabled")
        advance_choice_available = bool(
            self.transaction_type == "receipt"
            or (self.transaction_type == "payment" and not is_expense)
        )
        self.unallocated_advance_check.configure(
            state="normal" if self.can_create and advance_choice_available and not is_expense
            else "disabled")
        if fixed_document_source:
            self.allocation_amount_entry.configure(state="disabled")
        if hasattr(self, "owner_allocation_hint_label"):
            if self.transaction_type == "payment" and self.target_var.get() == "صاحب بار":
                if not self.owner_allocation_hint_label.winfo_manager():
                    self.owner_allocation_hint_label.pack(fill="x", padx=6, pady=(0, 4))
            elif self.owner_allocation_hint_label.winfo_manager():
                self.owner_allocation_hint_label.pack_forget()
        self._refresh_component_summary()

    def _load_documents(self):
        if not hasattr(self, "documents_tree"):
            return
        for child in self.documents_tree.get_children(""):
            self.documents_tree.delete(child)
        self.document_rows = {}
        self.allocation_amount_var.set("")
        self._clear_documents_summary()
        party = self.selected_party
        if party and str(party.get("id")) not in {str(row.get("id")) for row in self.parties}:
            party = None
            self.selected_party = None
        if self.transaction_type == "payment" and self.target_var.get() in ("هزینه دیگر", "پیش‌پرداخت به شخص"):
            return
        if not party:
            return
        if self.transaction_type == "receipt":
            role = "customer" if "customer" in party.get("roles", ()) else ""
            if not role:
                return
        else:
            role = self._role_for_mode()
        if role == "customer":
            invoices = self.sales_service.list_invoices(status="تأییدشده", customer_party_id=party["id"])
            document_type = "sales_invoice"
        elif role == "supplier":
            invoices = self.purchase_service.list_invoices(status="تأییدشده", supplier_party_id=party["id"])
            document_type = "purchase_invoice"
        else:
            self._load_owner_payment_documents(party)
            return
        credit_total = 0
        for invoice in invoices:
            if invoice.get("base_currency") != self.currency:
                continue
            position = self.service.get_document_position(document_type, invoice["id"], self.currency)
            open_amount = int(position["open_balance_minor"])
            credit_total += int(position["credit_balance_minor"])
            if open_amount <= 0:
                continue
            row_id = str(invoice["id"])
            item = dict(invoice)
            item.update({"open_amount": open_amount, "document_type": document_type, "party": party})
            self.document_rows[row_id] = item
            self.documents_tree.insert("", "end", iid=row_id, values=(
                self._currency_title(self.currency), _money_number(open_amount), invoice.get("jalali_date", ""),
                invoice.get("document_no", ""), to_persian_digits(len(self.document_rows))))
        if credit_total and hasattr(self, "documents_credit_var"):
            caption = "اعتبار / بستانکاری مشتری" if role == "customer" else "مطالبه فروشگاه از تأمین‌کننده"
            self._set_documents_summary(({"caption": caption, "amount": credit_total},))
        if self.initial_document_id and self.initial_document_id in self.document_rows:
            try:
                self.documents_tree.selection_set(self.initial_document_id)
                self.documents_tree.focus(self.initial_document_id)
                self.documents_tree.see(self.initial_document_id)
                self._select_document()
            except Exception:
                pass

    def _load_owner_payment_documents(self, party):
        """Show net owner payables by invoice and as one easy-to-select waybill row."""
        owner_id = str(party.get("id") or "")
        try:
            date_var = getattr(self, "date_var", None)
            as_of_date = _parse_jalali(date_var.get()) if date_var is not None else date.today().isoformat()
        except Exception:
            as_of_date = date.today().isoformat()
        try:
            posted_balance = max(0, int(self.service.get_party_control_balance(
                "system-account-2200", owner_id, self.currency, end_date=as_of_date,
            )))
        except TypeError:
            try:
                posted_balance = max(0, int(self.service.get_party_control_balance(
                    "system-account-2200", owner_id, self.currency,
                )))
            except Exception:
                posted_balance = 0
        except Exception:
            posted_balance = 0

        commission_entries = []
        commission_total = 0
        list_entries = getattr(self.sales_service, "list_owner_commission_entries", None)
        if callable(list_entries):
            try:
                commission_entries = [dict(row) for row in (list_entries(owner_party_id=owner_id) or ())
                                      if str(row.get("currency") or self.currency) == self.currency
                                      and str(row.get("invoice_gregorian_date") or "0001-01-01")[:10] <= as_of_date]
                if self.consignment_service is not None:
                    active_entries = []
                    for entry in commission_entries:
                        consignment_id = str(entry.get("consignment_id_snapshot") or "")
                        if consignment_id:
                            try:
                                consignment = self.consignment_service.get(consignment_id)
                            except Exception:
                                consignment = None
                            if consignment and str(consignment.get("status") or "").strip() in (
                                "لغوشده", "لغو شده", "ابطال‌شده", "ابطال شده", "cancelled", "canceled",
                            ):
                                continue
                        active_entries.append(entry)
                    commission_entries = active_entries
                commission_total = sum(max(0, int(row.get(
                    "net_owner_payable_minor", row.get("owner_payable_minor", 0)) or 0
                )) for row in commission_entries)
            except Exception:
                commission_entries = []
                commission_total = 0

        # Costs are posted in the owner subledger separately. They are then
        # shown and assigned to the related waybill before previous payments.
        cost_totals = {}
        get_cost_totals = getattr(self.service, "get_owner_cost_deduction_totals", None)
        if callable(get_cost_totals):
            try:
                try:
                    cost_totals = get_cost_totals(owner_id, self.currency, as_of_date=as_of_date) or {}
                except TypeError:
                    cost_totals = get_cost_totals(owner_id, self.currency) or {}
            except Exception:
                cost_totals = {}
        costs_by_consignment = {
            str(key): max(0, int(value or 0))
            for key, value in dict(cost_totals.get("by_consignment") or {}).items()
        }
        total_owner_costs = max(0, int(cost_totals.get("total_minor") or 0))

        allocation_totals = {}
        legacy_unitemized = 0
        get_owner_allocations = getattr(self.service, "get_owner_commission_allocation_totals", None)
        if callable(get_owner_allocations):
            try:
                try:
                    totals = get_owner_allocations(owner_id, self.currency, as_of_date=as_of_date) or {}
                except TypeError:
                    totals = get_owner_allocations(owner_id, self.currency) or {}
                allocation_totals = dict(totals.get("by_commission_entry") or {})
                legacy_unitemized = max(0, int(totals.get("legacy_unitemized_minor") or 0))
            except Exception:
                allocation_totals = {}
                legacy_unitemized = 0

        legacy_remaining = legacy_unitemized
        cost_remaining = dict(costs_by_consignment)
        source_rows = []
        for entry in sorted(commission_entries, key=lambda r: (
                str(r.get("invoice_gregorian_date") or ""), str(r.get("invoice_id") or ""),
                str(r.get("id") or ""))):
            gross_share = max(0, int(entry.get(
                "net_owner_payable_minor", entry.get("owner_payable_minor", 0)) or 0))
            consignment_id = str(entry.get("consignment_id_snapshot") or "")
            source_cost_left = max(0, int(cost_remaining.get(consignment_id, 0) or 0))
            cost_share = min(gross_share, source_cost_left)
            if consignment_id:
                cost_remaining[consignment_id] = max(0, source_cost_left - cost_share)
            after_cost = max(0, gross_share - cost_share)
            legacy_share = min(after_cost, legacy_remaining)
            legacy_remaining -= legacy_share
            already_detail = max(0, int(allocation_totals.get(str(entry.get("id") or ""), 0) or 0))
            source_cap = max(0, after_cost - legacy_share)
            remaining_source = max(0, source_cap - already_detail)
            source_rows.append({
                "entry": entry, "gross_share": gross_share, "cost_share": cost_share,
                "legacy_share": legacy_share, "already_detail": already_detail,
                "source_cap": source_cap, "remaining_source": remaining_source,
                "allocatable": 0,
            })

        # The ledger remains the final safety ceiling: no operational source
        # can be paid above the actual posted owner credit balance.
        ledger_remaining = posted_balance
        for source in source_rows:
            allocatable = min(int(source["remaining_source"]), ledger_remaining)
            source["allocatable"] = allocatable
            ledger_remaining -= allocatable

        balance_item = {
            "id": "", "document_no": "مانده خالص طلب صاحب بار (دفترکل)",
            "jalali_date": "", "base_currency": self.currency,
            "open_amount": 0, "display_amount": posted_balance,
            "document_type": "cargo_owner_balance", "party": party,
            "operational_payable_minor": commission_total,
            "owner_cost_deduction_minor": total_owner_costs,
        }
        self.document_rows["owner-balance"] = balance_item
        self.documents_tree.insert("", "end", iid="owner-balance", values=(
            "—", "—", "—", balance_item["document_no"], "۱"))

        display_rows = sorted(source_rows, key=lambda source: (
            str(source["entry"].get("invoice_gregorian_date") or ""),
            str(source["entry"].get("invoice_no_snapshot") or "")), reverse=True)
        row_number = 1
        source_rows_by_consignment = {}
        for source in display_rows:
            entry = source["entry"]
            gross_share = source["gross_share"]
            cost_share = source["cost_share"]
            previous_paid = source["legacy_share"] + source["already_detail"]
            allocatable = source["allocatable"]
            invoice_no = str(entry.get("invoice_no_snapshot") or "—")
            source_no = str(entry.get("source_document_no_snapshot") or "—")
            invoice_date = entry.get("invoice_jalali_date") or ""
            label = "سهم صاحب بار {} | هزینه کسرشده {} | پرداخت قبلی {} | مانده خالص {} | فاکتور {} | بارنامه {}".format(
                _money_number(gross_share), _money_number(cost_share),
                _money_number(previous_paid), _money_number(allocatable), invoice_no, source_no,
            )
            entry_id = str(entry.get("id") or "")
            iid = "owner-commission-{}".format(entry_id or row_number)
            item = {
                "id": str(entry.get("invoice_id") or ""), "document_no": label,
                "jalali_date": invoice_date, "base_currency": self.currency,
                "open_amount": allocatable, "display_amount": gross_share,
                "document_type": "owner_commission_detail", "party": party,
                "commission_entry": entry, "commission_entry_id": entry_id,
                "invoice_id": str(entry.get("invoice_id") or ""),
                "consignment_id": str(entry.get("consignment_id_snapshot") or ""),
                "invoice_no_snapshot": invoice_no,
                "source_document_no_snapshot": source_no,
                "source_payable_cap_minor": source["source_cap"],
                "owner_cost_deduction_minor": cost_share,
                "previous_payment_minor": previous_paid,
            }
            self.document_rows[iid] = item
            self.documents_tree.insert("", "end", iid=iid, values=(
                self._currency_title(self.currency), _money_number(allocatable), invoice_date or "—", label,
                to_persian_digits(row_number + 1)))
            row_number += 1
            consignment_id = str(entry.get("consignment_id_snapshot") or "")
            if consignment_id:
                source_rows_by_consignment.setdefault(consignment_id, []).append({
                    "commission_entry_id": entry_id,
                    "invoice_id": str(entry.get("invoice_id") or ""),
                    "consignment_id": consignment_id,
                    "invoice_no_snapshot": invoice_no,
                    "source_document_no_snapshot": source_no,
                    "gross_share_minor": int(source["gross_share"]),
                    "owner_cost_minor": int(source["cost_share"]),
                    "legacy_payment_minor": int(source["legacy_share"]),
                    "previous_detail_payment_minor": int(source["already_detail"]),
                    "source_payable_cap_minor": source["source_cap"],
                    "open_amount": allocatable,
                    "document_no_snapshot": label,
                    "party_id": owner_id,
                    "party_name_snapshot": str(party.get("display_name") or ""),
                })

        # A waybill row is now both informative and selectable. Selecting it
        # fills its net open amount; behind the scenes the payment is split
        # over the linked invoice share rows.
        consignment_docs = []
        if self.consignment_service is not None:
            try:
                consignment_docs = self.consignment_service.list(status="همه", owner_party_id=owner_id) or []
            except Exception:
                consignment_docs = []
        cancelled_statuses = {"لغوشده", "لغو شده", "ابطال‌شده", "ابطال شده", "باطل", "cancelled", "canceled", "void"}
        for document in consignment_docs:
            document = dict(document)
            status_value = str(document.get("status") or "").strip().casefold().translate({0x064A: 0x06CC, 0x0643: 0x06A9}).replace("\u200c", "")
            if status_value in cancelled_statuses:
                continue
            source_date = str(document.get("gregorian_date") or "")[:10]
            if source_date and source_date > as_of_date:
                continue
            consignment_id = str(document.get("id") or "")
            linked_sources = source_rows_by_consignment.get(consignment_id, [])
            # A printed waybill number is not a unique key: separate goods
            # receipts may legitimately share it. Resolve the goods summary by
            # the immutable consignment ID so the payment picker distinguishes
            # records even when their visible waybill number is identical.
            try:
                detail_getter = getattr(self.consignment_service, "get", None)
                detail = detail_getter(consignment_id) if callable(detail_getter) else None
                if detail:
                    document = dict(document)
                    document["lines"] = detail.get("lines", [])
            except Exception:
                document["lines"] = document.get("lines", [])
            product_labels = []
            for line in document.get("lines", ()):
                product_name = str(line.get("product_name_snapshot") or "کالای نامشخص")
                cargo_mark = str(line.get("cargo_mark") or "").strip()
                label = product_name + (" / علامت " + cargo_mark if cargo_mark else "")
                if label not in product_labels:
                    product_labels.append(label)
            goods_summary = "، ".join(product_labels[:3]) or "کالا بدون شرح"
            if len(product_labels) > 3:
                goods_summary += " و {} قلم دیگر".format(len(product_labels) - 3)
            net_open = sum(int(source.get("open_amount") or 0) for source in linked_sources)
            gross = sum(int(source.get("gross_share_minor") or 0) for source in linked_sources)
            cost = int(costs_by_consignment.get(consignment_id, 0) or 0)
            previous = sum(
                int(source.get("legacy_payment_minor") or 0)
                + int(source.get("previous_detail_payment_minor") or 0)
                for source in linked_sources
            )
            visible_waybill_no = document.get("waybill_reference_no") or document.get("document_no") or "—"
            internal_receipt_no = document.get("document_no") or "—"
            label = "بارنامه {} | کالاها {} | شناسه رسید {} | سهم صاحب بار {} | هزینه کسرشده {} | پرداخت قبلی {} | مانده قابل پرداخت {}".format(
                visible_waybill_no, goods_summary, internal_receipt_no, _money_number(gross),
                _money_number(cost), _money_number(previous), _money_number(net_open))
            iid = "owner-consignment-{}".format(consignment_id or row_number)
            item = {
                "id": consignment_id, "document_no": label,
                "jalali_date": document.get("jalali_date") or "",
                "base_currency": self.currency, "open_amount": net_open,
                "display_amount": gross, "document_type": "consignment_info",
                "party": party, "consignment": document,
                "owner_source_rows": linked_sources,
                "owner_gross_share_minor": gross,
                "owner_cost_deduction_minor": cost,
                "previous_payment_minor": previous,
            }
            self.document_rows[iid] = item
            self.documents_tree.insert("", "end", iid=iid, values=(
                self._currency_title(self.currency) if net_open else "—",
                _money_number(net_open) if net_open else "—", item["jalali_date"] or "—",
                "{} ({})".format(label, document.get("status") or "—"),
                to_persian_digits(row_number + 1)))
            row_number += 1

        if hasattr(self, "documents_credit_var"):
            self._set_documents_summary((
                {"caption": "سهم صاحب بار پیش از کسورات", "amount": commission_total},
                {"caption": "هزینه‌های بر عهده صاحب بار", "amount": total_owner_costs},
                {"caption": "پرداخت‌های قدیمی بدون ریزتخصیص", "amount": legacy_unitemized},
                {"caption": "مانده خالص قابل پرداخت دفترکل", "amount": posted_balance, "accent": True},
            ))

    def _on_document_double_click(self, event=None):
        """Open the full source document when a payable-list row is double-clicked."""
        if event is not None:
            iid = self.documents_tree.identify_row(event.y)
            if not iid:
                return "break"
            self.documents_tree.selection_set(iid)
            self.documents_tree.focus(iid)
        else:
            selection = self.documents_tree.selection()
            iid = selection[0] if selection else ""
        item = self.document_rows.get(iid)
        if not item:
            return "break"
        document_type = item.get("document_type")
        if document_type in ("sales_invoice", "purchase_invoice"):
            self._show_operational_invoice_details(item)
        elif document_type == "owner_commission_detail":
            self._show_operational_invoice_details(item, commission_entry=item.get("commission_entry"))
        elif document_type == "consignment_info":
            self._show_consignment_details(item.get("id"))
        elif document_type == "cargo_owner_balance":
            self._show_owner_financial_details(item.get("party") or self.selected_party)
        return "break"

    def _show_operational_invoice_details(self, item, commission_entry=None):
        document_type = item.get("document_type")
        # A commission detail is always linked to a sales invoice, even though
        # its row type is different from an ordinary open-invoice allocation.
        is_sales = document_type in ("sales_invoice", "owner_commission_detail") or bool(commission_entry)
        service = self.sales_service if is_sales else self.purchase_service
        invoice_id = str(item.get("id") or "")
        if not invoice_id and commission_entry:
            invoice_id = str(commission_entry.get("invoice_id") or "")
        getter = getattr(service, "get_invoice", None)
        try:
            document = getter(invoice_id) if callable(getter) and invoice_id else None
        except Exception as exc:
            messagebox.showerror("جزئیات فاکتور", str(exc), parent=self.window)
            return
        if not document:
            messagebox.showwarning("جزئیات فاکتور", "اطلاعات فاکتور انتخاب‌شده پیدا نشد.", parent=self.window)
            return
        document = dict(document)
        title = "جزئیات فاکتور فروش" if is_sales else "جزئیات فاکتور خرید"
        dialog = tk.Toplevel(self.window)
        dialog.title(title)
        dialog.configure(bg=self.colors["background"])
        dialog.transient(self.window)
        fit_toplevel_to_screen(dialog, 980, 600, min_width=680, min_height=420, margin_y=76)
        build_kodkhoda_header(dialog, title, self.font_family, self.theme_name, height=48)
        host = tk.Frame(dialog, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=10, pady=8)

        party_name = (document.get("customer_name_snapshot") if is_sales
                      else document.get("supplier_name_snapshot")) or "—"
        summary_lines = [
            "شماره فاکتور: {}    |    تاریخ شمسی: {}    |    وضعیت: {}".format(
                to_persian_digits(document.get("document_no") or "—"),
                to_persian_digits(document.get("jalali_date") or "—"),
                document.get("status") or "—",
            ),
            "طرف حساب: {}    |    انبار: {}    |    مبلغ نهایی: {}".format(
                party_name, document.get("warehouse_name_snapshot") or "—",
                _money(document.get("final_amount_minor", 0), document.get("base_currency") or self.currency),
            ),
        ]
        if document.get("notes"):
            summary_lines.append("شرح: {}".format(document.get("notes")))
        if commission_entry:
            payable = int(commission_entry.get(
                "net_owner_payable_minor", commission_entry.get("owner_payable_minor", 0)) or 0)
            commission = int(commission_entry.get(
                "net_commission_amount_minor", commission_entry.get("commission_amount_minor", 0)) or 0)
            summary_lines.append(
                "طلب محاسبه‌شده این ردیف برای صاحب بار: {}    |    حق‌العمل: {}    |    نرخ: {}    |    محموله: {}".format(
                    _money(payable, commission_entry.get("currency") or self.currency),
                    _money(commission, commission_entry.get("currency") or self.currency),
                    _commission_entry_rate_display(commission_entry),
                    commission_entry.get("source_document_no_snapshot") or "—",
                )
            )
        tk.Label(host, text="\n".join(summary_lines), bg=self.colors["surface"],
                 fg=self.colors["text"], font=(self.font_family, 9, "bold"),
                 anchor="e", justify="right", wraplength=930,
                 padx=8, pady=7).pack(fill="x", pady=(0, 7))

        table_host = tk.Frame(host, bg=self.colors["surface"])
        table_host.pack(fill="both", expand=True)
        columns = ("row", "product", "mark", "quantity", "base_quantity", "owner_rate", "broker_rate", "unit_price_unit", "unit_price", "net_amount_unit", "net_amount")
        style, _ = configure_kodkhoda_treeview(
            dialog, self.font_family, self.theme_name, style_prefix="FinancialInvoiceDetails",
        )
        tree = ttk.Treeview(table_host, columns=columns, displaycolumns=columns,
                            show="headings", style=style, height=13)
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        tree._financial_force_rtl_isolation = True
        headings = {
            "row": "ردیف", "product": "کالا", "mark": "علامت بار",
            "quantity": "مقدار فاکتور", "base_quantity": "مقدار پایه",
            "owner_rate": "حق‌العمل قرارداد / فاکتور", "broker_rate": "پورسانت واسطه همین ردیف",
            "unit_price_unit": "واحد پول", "unit_price": "قیمت واحد",
            "net_amount_unit": "واحد پول", "net_amount": "مبلغ خالص ردیف",
        }
        widths = {"row": 55, "product": 165, "mark": 155, "quantity": 112,
                  "base_quantity": 112, "owner_rate": 185, "broker_rate": 150,
                  "unit_price_unit": 72, "unit_price": 118,
                  "net_amount_unit": 72, "net_amount": 128}
        for key in columns:
            tree.heading(key, text=headings[key], anchor="e")
            tree.column(key, width=widths[key], minwidth=60,
                        anchor="e", stretch=True)
        ybar = ttk.Scrollbar(table_host, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=ybar.set)
        tree.grid(row=0, column=0, sticky="nsew")
        ybar.grid(row=0, column=1, sticky="ns")
        table_host.grid_rowconfigure(0, weight=1)
        table_host.grid_columnconfigure(0, weight=1)
        _fit_financial_tree(tree, widths, min_width=58)

        for index, line in enumerate(document.get("lines") or (), 1):
            quantity_key = "sale_quantity" if is_sales else "purchase_quantity"
            quantity_unit_key = "sale_unit_name_snapshot" if is_sales else "purchase_unit_name_snapshot"
            mark_value = format_public_cargo_mark_display(
                line.get("cargo_mark") or line.get("cargo_mark_snapshot") or "",
            )
            owner_rate_display, broker_rate_display = _commission_rate_display_for_invoice_line(line, document)
            if not is_sales:
                owner_rate_display = broker_rate_display = "—"
            tree.insert("", "end", values=(
                to_persian_digits(index), line.get("product_name_snapshot") or "—",
                rtl_isolated_text_run(mark_value),
                rtl_quantity_text(to_persian_digits(line.get(quantity_key, "")),
                                  line.get(quantity_unit_key) or "").strip(),
                rtl_quantity_text(to_persian_digits(line.get("base_quantity", "")),
                                  line.get("base_unit_name_snapshot") or "").strip(),
                owner_rate_display, broker_rate_display,
                self._currency_title(document.get("base_currency") or self.currency),
                _money_number(line.get("unit_price_minor", 0)),
                self._currency_title(document.get("base_currency") or self.currency),
                _money_number(line.get("net_tax_basis_minor", line.get("net_minor", 0))),
            ))
        if not document.get("lines"):
            tree.insert("", "end", values=("۱", "ردیفی برای این فاکتور ثبت نشده است", "—", "—", "—", "—", "—", "—", "—", "—", "—"))

        footer = tk.Frame(host, bg=self.colors["background"])
        footer.pack(fill="x", pady=(7, 0))
        build_kodkhoda_button(footer, "بستن", dialog.destroy,
                              self.font_family, self.theme_name).pack(side="right", padx=3)

    def _show_consignment_details(self, consignment_id):
        getter = getattr(self.consignment_service, "get", None)
        try:
            document = getter(consignment_id) if callable(getter) and consignment_id else None
        except Exception as exc:
            messagebox.showerror("جزئیات محموله", str(exc), parent=self.window)
            return
        if not document:
            messagebox.showwarning("جزئیات محموله", "اطلاعات محموله انتخاب‌شده پیدا نشد.", parent=self.window)
            return
        document = dict(document)
        dialog = tk.Toplevel(self.window)
        dialog.title("جزئیات محموله امانی")
        dialog.configure(bg=self.colors["background"])
        dialog.transient(self.window)
        fit_toplevel_to_screen(dialog, 920, 540, min_width=660, min_height=400, margin_y=76)
        build_kodkhoda_header(dialog, "جزئیات محموله امانی", self.font_family, self.theme_name, height=48)
        host = tk.Frame(dialog, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=10, pady=8)
        summary = "شماره محموله: {}    |    تاریخ: {}    |    صاحب بار: {}    |    وضعیت: {}\nانبار مقصد: {}".format(
            to_persian_digits(document.get("document_no") or "—"),
            to_persian_digits(document.get("jalali_date") or "—"),
            document.get("owner_name_snapshot") or "—", document.get("status") or "—",
            document.get("warehouse_name_snapshot") or "—",
        )
        transport_cost_lines = []
        for cost in (document.get("transport_costs") or ()):
            cost_title = str(cost.get("notes") or "هزینه حمل")
            transport_cost_lines.append(
                "{} | کل: {} | پرداخت توسط: {} | بر عهده: {} | سهم صاحب بار: {}".format(
                    cost_title,
                    _money(cost.get("total_amount") or 0, document.get("base_currency") or self.currency),
                    cost.get("actual_payer_type") or "—", cost.get("bearer_mode") or "—",
                    _money(cost.get("owner_share_amount") or 0, document.get("base_currency") or self.currency),
                )
            )
        if transport_cost_lines:
            summary += "\nهزینه‌های حمل: " + " ؛ ".join(transport_cost_lines)
        tk.Label(host, text=summary, bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9, "bold"), anchor="e", justify="right",
                 wraplength=880, padx=8, pady=7).pack(fill="x", pady=(0, 7))
        columns = ("row", "product", "mark", "quantity", "net_weight", "notes")
        style, _ = configure_kodkhoda_treeview(
            dialog, self.font_family, self.theme_name, style_prefix="FinancialConsignmentDetails",
        )
        tree = ttk.Treeview(host, columns=columns, displaycolumns=columns,
                            show="headings", style=style, height=12)
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        tree._financial_force_rtl_isolation = True
        headings = {"row": "ردیف", "product": "کالا", "mark": "علامت بار",
                    "quantity": "مقدار تحویلی", "net_weight": "وزن خالص (کیلوگرم)", "notes": "شرح"}
        for key in columns:
            tree.heading(key, text=headings[key], anchor="e")
            tree.column(key, width=150 if key not in ("row", "net_weight") else 95,
                        minwidth=60, anchor="e", stretch=True)
        _pack_tree_with_vertical_scrollbar(tree, host)
        for index, line in enumerate(document.get("lines") or (), 1):
            mark = format_public_cargo_mark_display(line.get("cargo_mark") or "")
            quantity = rtl_quantity_text(
                to_persian_digits(line.get("delivered_quantity") or line.get("quantity") or ""),
                line.get("delivery_unit_name_snapshot") or line.get("unit_name_snapshot") or "",
            ).strip()
            tree.insert("", "end", values=(
                to_persian_digits(index), line.get("product_name_snapshot") or "—",
                rtl_isolated_text_run(mark), quantity,
                to_persian_digits(line.get("net_weight_kg") or "—"), line.get("notes") or "—",
            ))
        footer = tk.Frame(host, bg=self.colors["background"])
        footer.pack(fill="x", pady=(7, 0))
        build_kodkhoda_button(footer, "بستن", dialog.destroy,
                              self.font_family, self.theme_name).pack(side="right", padx=3)

    def _show_owner_financial_details(self, party):
        if not party:
            return
        owner_id = str(party.get("id") or "")
        try:
            posted_balance = max(0, int(self.service.get_party_control_balance(
                "system-account-2200", owner_id, self.currency,
            )))
        except Exception:
            posted_balance = 0
        entries = []
        list_entries = getattr(self.sales_service, "list_owner_commission_entries", None)
        if callable(list_entries):
            try:
                entries = [dict(row) for row in (list_entries(owner_party_id=owner_id) or ())
                           if str(row.get("currency") or self.currency) == self.currency]
                if self.consignment_service is not None:
                    cancelled_statuses = {"لغوشده", "لغو شده", "ابطال‌شده", "ابطال شده", "باطل", "cancelled", "canceled", "void"}
                    active_entries = []
                    for entry in entries:
                        consignment_id = str(entry.get("consignment_id_snapshot") or "")
                        if consignment_id:
                            try:
                                waybill = self.consignment_service.get(consignment_id)
                            except Exception:
                                waybill = None
                            waybill_status = str((waybill or {}).get("status") or "").strip()
                            if waybill_status in cancelled_statuses:
                                continue
                        active_entries.append(entry)
                    entries = active_entries
            except Exception:
                entries = []
        commission_total = sum(max(0, int(row.get(
            "net_owner_payable_minor", row.get("owner_payable_minor", 0)) or 0
        )) for row in entries)
        consignments = []
        if self.consignment_service is not None:
            try:
                consignments = [dict(row) for row in self.consignment_service.list(
                    status="همه", owner_party_id=owner_id,
                ) or ()]
            except Exception:
                consignments = []

        owner_cost_details = []
        owner_cost_total = 0
        get_cost_totals = getattr(self.service, "get_owner_cost_deduction_totals", None)
        if callable(get_cost_totals):
            try:
                owner_cost_totals = get_cost_totals(owner_id, self.currency) or {}
                owner_cost_total = int(owner_cost_totals.get("total_minor") or 0)
                owner_cost_details = [dict(row) for row in owner_cost_totals.get("details") or ()]
            except Exception:
                owner_cost_details = []
                owner_cost_total = 0

        dialog = tk.Toplevel(self.window)
        dialog.title("مانده و سوابق مالی صاحب بار")
        dialog.configure(bg=self.colors["background"])
        dialog.transient(self.window)
        fit_toplevel_to_screen(dialog, 1040, 650, min_width=700, min_height=440, margin_y=76)
        build_kodkhoda_header(dialog, "مانده و سوابق مالی صاحب بار", self.font_family,
                              self.theme_name, height=48)
        host = tk.Frame(dialog, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=10, pady=8)
        summary = "صاحب بار: {}\nسهم قطعی محاسبه‌شده: {}    |    هزینه‌های بر عهده صاحب بار: {}    |    مانده نهایی قابل پرداخت: {}".format(
            party.get("display_name") or "—", _money(commission_total, self.currency),
            _money(owner_cost_total, self.currency), _money(posted_balance, self.currency),
        )
        tk.Label(host, text=summary, bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9, "bold"), anchor="e", justify="right",
                 wraplength=1000, padx=8, pady=7).pack(fill="x", pady=(0, 6))
        note = "مانده قابل پرداخت پس از کسر هزینه‌های بر عهده صاحب بار و پرداخت‌های قبلی محاسبه می‌شود. هر هزینه با شرح و شماره بارنامه در گردش حساب ثبت شده است."
        tk.Label(host, text=note, bg=self.colors["background"], fg=self.colors["muted"],
                 font=(self.font_family, 8), anchor="e", justify="right",
                 wraplength=1000).pack(fill="x", pady=(0, 5))
        notebook = ttk.Notebook(host)
        notebook.pack(fill="both", expand=True)

        commission_tab = tk.Frame(notebook, bg=self.colors["surface"])
        consignment_tab = tk.Frame(notebook, bg=self.colors["surface"])
        owner_cost_tab = tk.Frame(notebook, bg=self.colors["surface"])
        notebook.add(commission_tab, text="فروش‌ها و سهم صاحب بار")
        notebook.add(consignment_tab, text="محموله‌های ثبت‌شده")
        notebook.add(owner_cost_tab, text="هزینه‌های کسرشده")

        commission_columns = ("payable_unit", "payable", "commission_unit", "commission", "commission_rate", "product", "mark", "source", "invoice", "date")
        style, _ = configure_kodkhoda_treeview(
            dialog, self.font_family, self.theme_name, style_prefix="OwnerCommissionHistory",
        )
        commission_tree = ttk.Treeview(
            commission_tab, columns=commission_columns, displaycolumns=commission_columns,
            show="headings", style=style, height=12,
        )
        configure_kodkhoda_tree_rows(commission_tree, self.theme_name)
        commission_tree._financial_force_rtl_isolation = True
        commission_headings = {
            "payable_unit": "واحد پول", "payable": "طلب محاسبه‌شده",
            "commission_unit": "واحد پول", "commission": "حق‌العمل",
            "commission_rate": "قرارداد / نرخ این فاکتور",
            "product": "کالا", "mark": "علامت بار", "source": "شماره محموله",
            "invoice": "شماره فاکتور فروش", "date": "تاریخ",
        }
        commission_widths = {"payable_unit": 72, "payable": 115, "commission_unit": 72, "commission": 110,
                             "commission_rate": 185, "product": 130, "mark": 135, "source": 125, "invoice": 135, "date": 100}
        for key in commission_columns:
            commission_tree.heading(key, text=commission_headings[key], anchor="e")
            commission_tree.column(key, width=commission_widths[key], minwidth=55,
                                  anchor="e", stretch=True)
        _pack_tree_with_vertical_scrollbar(
            commission_tree, commission_tab, padx=4, pady=4,
        )
        entry_lookup = {}
        for index, row in enumerate(entries, 1):
            iid = "commission-{}".format(str(row.get("id") or index))
            entry_lookup[iid] = row
            commission_tree.insert("", "end", iid=iid, values=(
                self._currency_title(self.currency),
                _money_number(row.get("net_owner_payable_minor", row.get("owner_payable_minor", 0))),
                self._currency_title(self.currency),
                _money_number(row.get("net_commission_amount_minor", row.get("commission_amount_minor", 0))),
                _commission_entry_rate_display(row),
                row.get("product_name_snapshot") or "—",
                rtl_isolated_text_run(format_public_cargo_mark_display(row.get("cargo_mark_snapshot") or "")),
                row.get("source_document_no_snapshot") or "—",
                row.get("invoice_no_snapshot") or "—",
                to_persian_digits(row.get("invoice_jalali_date") or "—"),
            ))

        consignment_columns = ("status", "warehouse", "owner", "date", "document")
        consignment_tree = ttk.Treeview(
            consignment_tab, columns=consignment_columns, displaycolumns=consignment_columns,
            show="headings", style=style, height=12,
        )
        configure_kodkhoda_tree_rows(consignment_tree, self.theme_name)
        consignment_tree._financial_force_rtl_isolation = True
        consignment_headings = {"status": "وضعیت", "warehouse": "انبار مقصد",
                                "owner": "صاحب بار", "date": "تاریخ", "document": "شماره محموله"}
        for key in consignment_columns:
            consignment_tree.heading(key, text=consignment_headings[key], anchor="e")
            consignment_tree.column(key, width=155, minwidth=75, anchor="e", stretch=True)
        _pack_tree_with_vertical_scrollbar(
            consignment_tree, consignment_tab, padx=4, pady=4,
        )
        consignment_lookup = {}
        for index, row in enumerate(consignments, 1):
            iid = "consignment-{}".format(str(row.get("id") or index))
            consignment_lookup[iid] = row
            consignment_tree.insert("", "end", iid=iid, values=(
                row.get("status") or "—", row.get("warehouse_name_snapshot") or "—",
                row.get("owner_name_snapshot") or party.get("display_name") or "—",
                to_persian_digits(row.get("jalali_date") or "—"),
                to_persian_digits(row.get("document_no") or "—"),
            ))

        def open_commission_invoice(_event=None):
            selected = commission_tree.selection()
            if not selected:
                return
            entry = entry_lookup.get(selected[0])
            if not entry:
                return
            self._show_operational_invoice_details({
                "id": str(entry.get("invoice_id") or ""),
                "document_type": "sales_invoice",
            }, commission_entry=entry)

        def open_consignment(_event=None):
            selected = consignment_tree.selection()
            if not selected:
                return
            row = consignment_lookup.get(selected[0])
            if row:
                self._show_consignment_details(row.get("id"))

        commission_tree.bind("<Double-1>", open_commission_invoice)
        consignment_tree.bind("<Double-1>", open_consignment)

        cost_columns = ("date", "waybill", "title", "amount_unit", "amount")
        cost_tree = ttk.Treeview(owner_cost_tab, columns=cost_columns,
                                 displaycolumns=cost_columns, show="headings",
                                 style=style, height=12)
        configure_kodkhoda_tree_rows(cost_tree, self.theme_name)
        cost_tree._financial_force_rtl_isolation = True
        cost_headings = {"date": "تاریخ ثبت", "waybill": "شماره بارنامه",
                         "title": "شرح هزینه", "amount_unit": "واحد پول", "amount": "مبلغ کسرشده"}
        cost_widths = {"date": 120, "waybill": 145, "title": 360, "amount_unit": 76, "amount": 135}
        for key in cost_columns:
            cost_tree.heading(key, text=cost_headings[key], anchor="e")
            cost_tree.column(key, width=cost_widths[key], minwidth=70, anchor="e", stretch=True)
        _pack_tree_with_vertical_scrollbar(
            cost_tree, owner_cost_tab, padx=4, pady=4,
        )
        for index, cost_row in enumerate(owner_cost_details, 1):
            amount_minor = int(cost_row.get("amount_minor") or 0)
            title = str(cost_row.get("title_snapshot") or "هزینه صاحب بار")
            if amount_minor < 0:
                title = "برگشت / اصلاح: " + title
            cost_tree.insert("", "end", iid="owner-cost-{}".format(index), values=(
                to_persian_digits(cost_row.get("jalali_date") or cost_row.get("document_date") or "—"),
                to_persian_digits(cost_row.get("consignment_no_snapshot") or "—"),
                title, self._currency_title(self.currency), _money_number(abs(amount_minor)),
            ))
        if not owner_cost_details:
            cost_tree.insert("", "end", values=("—", "—", "هزینه‌ای برای نمایش ثبت نشده است", "—", "—"))

        footer = tk.Frame(host, bg=self.colors["background"])
        footer.pack(fill="x", pady=(6, 0))
        build_kodkhoda_button(footer, "بستن", dialog.destroy,
                              self.font_family, self.theme_name).pack(side="right", padx=3)

    def _open_advance_dialog(self):
        selection = self.documents_tree.selection()
        if not selection:
            messagebox.showwarning("تخصیص پیش‌دریافت", "ابتدا فاکتور موردنظر را انتخاب کنید.", parent=self.window)
            return
        row = self.document_rows.get(selection[0])
        if not row or row.get("document_type") not in ("sales_invoice", "purchase_invoice"):
            messagebox.showwarning("تخصیص پیش‌دریافت", "برای تخصیص پیش‌دریافت باید یک فاکتور باز انتخاب شود.", parent=self.window)
            return
        party = self.selected_party
        if not party:
            messagebox.showwarning("طرف حساب", "ابتدا طرف حساب را انتخاب کنید.", parent=self.window)
            return
        if row.get("document_type") == "sales_invoice":
            application_type = "customer_advance"
            advance_account_id = "system-account-2300"
            title = "تخصیص پیش‌دریافت مشتری"
            available_label = "پیش‌دریافت قابل استفاده"
        else:
            application_type = "supplier_advance"
            advance_account_id = "system-account-1170"
            title = "تخصیص پیش‌پرداخت تأمین‌کننده"
            available_label = "پیش‌پرداخت قابل استفاده"
        try:
            available = self.service.get_party_advance_balance(party["id"], application_type, self.currency)
        except Exception as exc:
            messagebox.showerror(title, str(exc), parent=self.window)
            return
        if available <= 0:
            messagebox.showinfo(title, "برای این طرف حساب مانده پیش‌دریافت یا پیش‌پرداخت قابل استفاده پیدا نشد.", parent=self.window)
            return
        dialog = tk.Toplevel(self.window)
        dialog.title(title)
        dialog.transient(self.window)
        dialog.grab_set()
        dialog.configure(bg=self.colors["background"])
        dialog.resizable(False, False)
        outer = tk.Frame(dialog, bg=self.colors["surface"], bd=1, relief="solid")
        outer.pack(fill="both", expand=True, padx=10, pady=10)
        tk.Label(outer, text=title, font=(self.font_family, 11, "bold"),
                 bg=self.colors["surface"], fg=self.colors["navy"], anchor="e").pack(fill="x", padx=10, pady=(10, 5))
        detail = "{} | فاکتور {}".format(party.get("display_name", ""), row.get("document_no", ""))
        tk.Label(outer, text=detail, font=(self.font_family, 9), bg=self.colors["surface"],
                 fg=self.colors["text"], anchor="e", justify="right").pack(fill="x", padx=10, pady=3)
        tk.Label(outer, text="{}: {}".format(available_label, _money(available, self.currency)),
                 font=(self.font_family, 9, "bold"), bg=self.colors["surface"],
                 fg=self.colors["accent"], anchor="e").pack(fill="x", padx=10, pady=3)
        tk.Label(outer, text="مانده فاکتور: {}".format(_money(row["open_amount"], self.currency)),
                 font=(self.font_family, 9), bg=self.colors["surface"],
                 fg=self.colors["text"], anchor="e").pack(fill="x", padx=10, pady=3)
        amount_var = tk.StringVar(master=dialog, value=to_persian_digits("{:,.0f}".format(min(available, int(row["open_amount"]))).replace(",", "٬")))
        amount_entry = self._entry(outer, 26)
        amount_entry.configure(textvariable=amount_var)
        amount_entry.pack(fill="x", padx=10, pady=4)
        bind_grouped_amount_entry(amount_entry)
        date_var = tk.StringVar(master=dialog, value=format_jalali(date.today(), persian_digits=True))
        date_entry = self._entry(outer, 18)
        date_entry.configure(textvariable=date_var)
        date_entry.pack(fill="x", padx=10, pady=4)
        description_var = tk.StringVar(master=dialog, value="تخصیص پیش‌دریافت به فاکتور {}".format(row.get("document_no", "")))
        description_entry = self._entry(outer, 38)
        description_entry.configure(textvariable=description_var)
        description_entry.pack(fill="x", padx=10, pady=4)
        buttons = tk.Frame(outer, bg=self.colors["surface"])
        buttons.pack(fill="x", padx=8, pady=(8, 10))

        def save_application():
            try:
                amount_value = _parse_amount(amount_var.get())
                gregorian_value = _parse_jalali(date_var.get())
                if amount_value > available or amount_value > int(row["open_amount"]):
                    raise ValueError("مبلغ تخصیص نباید از پیش‌پرداخت موجود یا مانده فاکتور بیشتر باشد.")
                self.service.apply_party_advance(
                    application_type, party["id"], row["id"], amount_value,
                    date_var.get().strip(), gregorian_value, description_var.get().strip(),
                    self.actor_user_id,
                )
            except Exception as exc:
                messagebox.showerror(title, str(exc), parent=dialog)
                return
            dialog.destroy()
            messagebox.showinfo(title, "مبلغ پیش‌دریافت با موفقیت به فاکتور تخصیص یافت.", parent=self.window)
            self._load_documents()
            self._load_recent_transactions()

        build_kodkhoda_button(buttons, "ثبت تخصیص", save_application,
                              self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        build_kodkhoda_button(buttons, "انصراف", dialog.destroy,
                              self.font_family, self.theme_name).pack(side="right", padx=4)
        dialog.update_idletasks()
        width, height = max(440, dialog.winfo_reqwidth()), max(320, dialog.winfo_reqheight())
        x = self.window.winfo_rootx() + max(0, (self.window.winfo_width() - width) // 2)
        y = self.window.winfo_rooty() + max(0, (self.window.winfo_height() - height) // 2)
        dialog.geometry("{}x{}+{}+{}".format(width, height, x, y))

    def _select_document(self, _event=None):
        selection = self.documents_tree.selection()
        if not selection:
            self.allocation_amount_var.set("")
            if hasattr(self, "add_allocation_button"):
                self.add_allocation_button.configure(state="disabled")
            return
        row = self.document_rows.get(selection[0])
        if not row:
            self.allocation_amount_var.set("")
            if hasattr(self, "add_allocation_button"):
                self.add_allocation_button.configure(state="disabled")
            return
        # Information-only consignment/commission rows open on double click;
        # they are deliberately not selectable as accounting allocations.
        allocatable = row.get("document_type") in (
            "sales_invoice", "purchase_invoice", "owner_commission_detail",
        ) and int(row.get("open_amount") or 0) > 0
        if row.get("document_type") == "consignment_info":
            allocatable = bool(row.get("owner_source_rows")) and int(row.get("open_amount") or 0) > 0
        available = self._available_allocation_amount()
        open_amount = max(0, int(row.get("open_amount") or 0))
        if not allocatable:
            amount = 0
        elif row.get("document_type") in ("owner_commission_detail", "consignment_info"):
            # Owner payable is the user's target amount: show it as soon as
            # the waybill is selected, even when cash/bank/cheque parts have
            # not been entered yet. The final posting still checks that the
            # entered payment components cover the allocation.
            amount = open_amount
        else:
            amount = min(open_amount, available)
        self.allocation_amount_var.set(
            to_persian_digits("{:,.0f}".format(amount).replace(",", "٬")) if amount else "")
        if hasattr(self, "add_allocation_button"):
            self.add_allocation_button.configure(
                state="normal" if allocatable and self.can_create and available > 0
                and not self.unallocated_advance_var.get() else "disabled")
        self._refresh_mode_controls()

    def _add_allocation(self):
        selection = self.documents_tree.selection()
        if not selection:
            messagebox.showwarning("تخصیص وجه", "ابتدا یک فاکتور یا بارنامه را انتخاب کنید.", parent=self.window)
            return
        row = self.document_rows.get(selection[0])
        if not row:
            return
        doc_type = row.get("document_type")
        if doc_type not in ("sales_invoice", "purchase_invoice", "owner_commission_detail", "consignment_info"):
            messagebox.showwarning(
                "تخصیص وجه", "این ردیف فقط برای مشاهده جزئیات است و قابل تخصیص نیست.",
                parent=self.window,
            )
            return
        try:
            amount = _parse_amount(self.allocation_amount_var.get())
        except ValueError as exc:
            messagebox.showwarning("مبلغ تخصیص", str(exc), parent=self.window)
            return
        available = self._available_allocation_amount()
        if available <= 0:
            messagebox.showwarning("تخصیص وجه", "جمع کل اجزای دریافت/پرداخت به‌طور کامل تخصیص یافته است.", parent=self.window)
            return
        if amount > available:
            messagebox.showwarning(
                "مبلغ تخصیص", "مبلغ واردشده از ماندهٔ قابل تخصیص عملیات بیشتر است. مانده فعلی {} است.".format(
                    _money(available, self.currency)), parent=self.window)
            return
        if amount > int(row.get("open_amount") or 0):
            messagebox.showwarning("مبلغ تخصیص", "مبلغ از مانده خالص قابل پرداخت این ردیف بیشتر است.", parent=self.window)
            return

        if doc_type == "consignment_info":
            # The operator selects one waybill and one net amount. The program
            # quietly distributes it over linked invoices in FIFO order so
            # source-level audit remains exact without a complex user process.
            source_rows = sorted(row.get("owner_source_rows") or (), key=lambda item: (
                str(item.get("source_document_no_snapshot") or ""),
                str(item.get("invoice_no_snapshot") or ""),
                str(item.get("commission_entry_id") or "")))
            already_by_entry = {}
            for allocation in self.allocations:
                entry_id = str(allocation.get("commission_entry_id") or "")
                if entry_id:
                    already_by_entry[entry_id] = already_by_entry.get(entry_id, 0) + int(allocation.get("amount_minor") or 0)
            available_sources = []
            for source in source_rows:
                entry_id = str(source.get("commission_entry_id") or "")
                if not entry_id:
                    continue
                remain = max(0, int(source.get("open_amount") or 0) - already_by_entry.get(entry_id, 0))
                if remain:
                    available_sources.append((source, remain))
            possible = sum(remain for _source, remain in available_sources)
            if amount > possible:
                messagebox.showwarning(
                    "تخصیص وجه", "بخشی از مانده این بارنامه قبلاً در همین فرم تخصیص یافته است. فهرست را دوباره بررسی کنید.",
                    parent=self.window)
                return
            remaining = amount
            additions = []
            for source, source_open in available_sources:
                if remaining <= 0:
                    break
                part = min(source_open, remaining)
                additions.append({
                    "allocation_type": "owner_commission_detail",
                    "document_id": source.get("invoice_id") or "",
                    "document_no_snapshot": source.get("document_no_snapshot") or "سهم صاحب بار",
                    "amount_minor": part, "open_amount": int(source.get("open_amount") or 0),
                    "party_id": source.get("party_id") or (row.get("party") or {}).get("id", ""),
                    "party_name_snapshot": source.get("party_name_snapshot") or
                        (row.get("party") or {}).get("display_name", ""),
                    "commission_entry_id": source.get("commission_entry_id") or "",
                    "invoice_id": source.get("invoice_id") or "",
                    "consignment_id": source.get("consignment_id") or row.get("id") or "",
                    "invoice_no_snapshot": source.get("invoice_no_snapshot") or "",
                    "source_document_no_snapshot": source.get("source_document_no_snapshot") or
                        (row.get("consignment") or {}).get("document_no", ""),
                    "source_payable_cap_minor": int(source.get("source_payable_cap_minor") or 0),
                })
                remaining -= part
            if remaining:
                messagebox.showwarning("تخصیص وجه", "تقسیم مبلغ بین فاکتورهای این بارنامه کامل نشد؛ مبلغ را بررسی کنید.", parent=self.window)
                return
            self.allocations.extend(additions)
            self._render_allocations()
            return

        duplicate = any(
            item["document_id"] == row["id"] and item["allocation_type"] == doc_type
            for item in self.allocations
        )
        if duplicate:
            messagebox.showwarning("تخصیص تکراری", "این سند قبلاً به فهرست تخصیص اضافه شده است.", parent=self.window)
            return
        party = row["party"]
        allocation_item = {
            "allocation_type": doc_type, "document_id": row["id"],
            "document_no_snapshot": row.get("document_no", "سهم صاحب بار"),
            "amount_minor": amount, "open_amount": int(row["open_amount"]),
            "party_id": party["id"], "party_name_snapshot": party["display_name"],
        }
        if doc_type == "owner_commission_detail":
            allocation_item.update({
                "commission_entry_id": row.get("commission_entry_id") or row.get("id"),
                "invoice_id": row.get("invoice_id") or "",
                "consignment_id": row.get("consignment_id") or "",
                "invoice_no_snapshot": row.get("invoice_no_snapshot") or "",
                "source_document_no_snapshot": row.get("source_document_no_snapshot") or "",
                "source_payable_cap_minor": int(row.get("source_payable_cap_minor") or 0),
            })
        self.allocations.append(allocation_item)
        self._render_allocations()

    def _render_allocations(self):
        if not hasattr(self, "alloc_tree"):
            return
        for child in self.alloc_tree.get_children(""):
            self.alloc_tree.delete(child)
        allocated = sum(int(item["amount_minor"]) for item in self.allocations)
        for index, item in enumerate(self.allocations, 1):
            self.alloc_tree.insert("", "end", iid=str(index), values=(
                self._currency_title(self.currency), _money_number(item["amount_minor"]),
                item["document_no_snapshot"], to_persian_digits(index)))
        self._set_amount_card(self.allocation_total_card, amount=allocated)
        try:
            total = _parse_optional_amount(self.amount_var.get())
            remainder = max(0, total - allocated)
            if self.transaction_type == "receipt":
                tail = "پیش‌دریافت مشتری"
            elif self.target_var.get() == "تأمین‌کننده":
                tail = "پیش‌پرداخت تأمین‌کننده"
            elif self.target_var.get() == "صاحب بار":
                tail = "مانده تخصیص‌نیافته"
            else:
                tail = "پرداخت هزینه"
            self._set_amount_card(self.allocation_remainder_card, amount=remainder, caption=tail)
        except Exception:
            self._set_amount_card(self.allocation_remainder_card, status="—", note="مبلغ کل هنوز معتبر نیست")
        self._refresh_component_summary()

    def _remove_allocation(self):
        selection = self.alloc_tree.selection()
        if not selection:
            return
        index = int(selection[0]) - 1
        if 0 <= index < len(self.allocations):
            self.allocations.pop(index)
            self._render_allocations()

    def choose_pending_attachments(self):
        if self.attachments_service is None:
            messagebox.showwarning("مدارک مستند", "سرویس مدارک مستند در دسترس نیست.", parent=self.window)
            return
        chosen = filedialog.askopenfilenames(
            parent=self.window, title="انتخاب مدارک مستند (اختیاری)",
            filetypes=(("همهٔ فایل‌ها", "*.*"),),
        )
        if not chosen:
            return
        existing = set(self.pending_attachment_paths)
        for path in chosen:
            if path not in existing:
                self.pending_attachment_paths.append(path)
                existing.add(path)
        self.pending_attachments_count_var.set(
            "{} فایل انتخاب شده".format(to_persian_digits(len(self.pending_attachment_paths)))
            if self.pending_attachment_paths else "")

    def _attach_pending_files(self, transaction):
        if not self.pending_attachment_paths:
            return []
        if self.attachments_service is None:
            return list(self.pending_attachment_paths)
        entity_type = "financial_receipt" if self.transaction_type == "receipt" else "financial_payment"
        failed = []
        for path in list(self.pending_attachment_paths):
            try:
                self.attachments_service.add_file(entity_type, transaction["id"], path, self.actor_user_id)
                self.pending_attachment_paths.remove(path)
            except Exception:
                failed.append(path)
        self.pending_attachments_count_var.set(
            "{} فایل انتخاب شده".format(to_persian_digits(len(self.pending_attachment_paths)))
            if self.pending_attachment_paths else "")
        return failed

    def _save(self):
        """Guard duplicate clicks while and immediately after a slow save."""
        now = time.monotonic()
        if self._save_in_progress or now < self._save_cooldown_until:
            return
        self._save_in_progress = True
        button = getattr(self, "save_button", None)
        window = getattr(self, "window", None)
        try:
            if button is not None and button.winfo_exists():
                button.configure(state="disabled", text="در حال ثبت…")
                # Flush only idle drawing so the disabled state becomes visible
                # before the synchronous financial transaction starts.
                if window is not None and window.winfo_exists():
                    window.update_idletasks()
        except (tk.TclError, AttributeError):
            button = None
        try:
            return self._save_impl()
        finally:
            self._save_in_progress = False
            # Tk can queue a second mouse click while the first callback blocks.
            # Keep the button disabled briefly after returning so that queued
            # clicks cannot run as a second financial/cheque registration.
            self._save_cooldown_until = time.monotonic() + 0.9

            def restore_button():
                try:
                    if button is not None and button.winfo_exists():
                        button.configure(
                            state="normal" if self.can_create else "disabled",
                            text=getattr(self, "save_button_text", "ثبت"),
                        )
                except (tk.TclError, AttributeError):
                    pass

            try:
                if button is not None and button.winfo_exists():
                    button.configure(text=getattr(self, "save_button_text", "ثبت — کمی صبر کنید"))
                    if window is not None and window.winfo_exists():
                        window.after(900, restore_button)
                    else:
                        restore_button()
            except (tk.TclError, AttributeError):
                restore_button()

    def _save_impl(self):
        if self.sync_error:
            messagebox.showerror("ثبت عملیات متوقف شد", "ابتدا خطای همگام‌سازی اسناد مالی را برطرف کنید.", parent=self.window)
            return
        if not self.can_create:
            return
        party = self.selected_party
        target = self.target_var.get() if self.transaction_type == "payment" else ""
        owner_expense_enabled = bool(
            self.transaction_type == "payment" and target == "هزینه دیگر"
            and getattr(self, "owner_deduct_var", None) and self.owner_deduct_var.get()
        )
        if (not (self.transaction_type == "payment" and target == "هزینه دیگر") or owner_expense_enabled) and not party:
            messagebox.showwarning("طرف حساب", "طرف حساب را انتخاب کنید.", parent=self.window)
            return
        # A new cheque can be created before all financial allocation checks
        # are complete. Keep the list available so every early validation failure
        # can roll back those provisional rows in the cheque registry.
        created_cheques = []
        try:
            gregorian = _parse_jalali(self.date_var.get())
            preview_total = (
                _parse_optional_amount(self.cash_amount_var.get())
                + _parse_optional_amount(self.bank_amount_var.get())
                + sum(int(item.get("amount_minor") or 0) for item in self.cheque_components)
            )
            allocated_total = self._allocated_amount()
            if allocated_total > preview_total:
                raise ValueError("جمع تخصیص‌ها از جمع کل اجزای عملیات بیشتر است. ابتدا تخصیص‌ها یا مبالغ اجزا را اصلاح کنید.")
            components, created_cheques, cheque_actions, amount = self._collect_tender_components()
            explicit_party_advance = bool(
                self.transaction_type == "payment" and target == "پیش‌پرداخت به شخص"
            )
            is_expense_operation = bool(
                self.transaction_type == "payment" and target == "هزینه دیگر"
            )
            allow_unallocated_advance = bool(
                self.unallocated_advance_var.get() or explicit_party_advance
            )
            allocated_total = self._allocated_amount()
            if (amount > allocated_total and not allow_unallocated_advance
                    and not is_expense_operation):
                raise ValueError(
                    "مبلغ عملیات به‌طور کامل به فاکتور یا طلب مشخص تخصیص نیافته است. "
                    "برای ثبت باقی‌مانده به‌عنوان پیش‌دریافت / پیش‌پرداخت، "
                    "گزینهٔ «ثبت بدون تخصیص» را فعال کنید."
                )
            if self.initial_document_id and not self.unallocated_advance_var.get():
                linked_document = self.document_rows.get(self.initial_document_id) or {}
                open_amount = int(linked_document.get("open_amount") or 0)
                if not linked_document or open_amount <= 0:
                    raise ValueError("ماندهٔ فاکتور مرتبط تغییر کرده یا قبلاً تسویه شده است؛ فهرست را تازه‌سازی کنید.")
                if amount > open_amount:
                    raise ValueError("مجموع نقد، چک و واریز از ماندهٔ فاکتور بیشتر است. مانده قابل تسویه {} است.".format(
                        _money(open_amount, self.currency)))
                if not self.allocations or int(self.allocations[0].get("amount_minor") or 0) != amount:
                    raise ValueError("تخصیص وجه به فاکتور کامل نیست؛ مبلغ اجزای عملیات را بررسی کنید.")
            if self.initial_owner_consignment_id and not self.unallocated_advance_var.get():
                owner_row = self.document_rows.get(
                    "owner-consignment-{}".format(self.initial_owner_consignment_id), {})
                open_amount = int(owner_row.get("open_amount") or 0)
                if not owner_row or open_amount <= 0:
                    raise ValueError("ماندهٔ قابل پرداخت این محموله تغییر کرده یا قبلاً تسویه شده است؛ فهرست را تازه‌سازی کنید.")
                if amount > open_amount:
                    raise ValueError("مجموع اجزای پرداخت از طلب قطعی صاحب بار بابت این محموله بیشتر است. برای مبلغ مازاد، گزینهٔ پیش‌پرداخت را فعال کنید.")
                if sum(int(item.get("amount_minor") or 0) for item in self.allocations) != amount:
                    raise ValueError("تخصیص پرداخت به سهم‌های صاحب بار کامل نیست؛ مبلغ اجزای عملیات را بررسی کنید.")
            owner_cost_deduction = None
            if owner_expense_enabled:
                if not party or "cargo_owner" not in party.get("roles", ()):
                    raise ValueError("برای کسر هزینه، یک صاحب بار فعال انتخاب کنید.")
                selected_consignment = self.owner_cost_consignment_options.get(
                    self.owner_cost_consignment_var.get())
                if not selected_consignment:
                    raise ValueError("بارنامه مربوط به این هزینه را انتخاب کنید.")
                consignment_id = str(selected_consignment.get("id") or "")
                consignment = self.consignment_service.get(consignment_id) if self.consignment_service and consignment_id else None
                if (not consignment or str(consignment.get("status") or "") != "تأییدشده"
                        or str(consignment.get("owner_party_id") or "") != str(party.get("id") or "")):
                    raise ValueError("بارنامه انتخاب‌شده به صاحب بار جاری تعلق ندارد یا تأییدشده نیست.")
                entered_owner_cost_amount = self.owner_cost_amount_var.get().strip()
                owner_cost_amount = _parse_amount(entered_owner_cost_amount) if entered_owner_cost_amount else amount
                if owner_cost_amount <= 0 or owner_cost_amount > amount:
                    raise ValueError("مبلغ کسر از صاحب بار باید بیشتر از صفر و حداکثر برابر مبلغ کل هزینه باشد.")
                owner_cost_deduction = {
                    "party_id": party.get("id"),
                    "consignment_id": consignment_id,
                    "consignment_no_snapshot": str(consignment.get("document_no") or ""),
                    "title_snapshot": str(self.description_var.get().strip() or
                                           (self.expense_labels.get(self.expense_var.get()) or {}).get("account_name") or
                                           (self.expense_labels.get(self.expense_var.get()) or {}).get("account_code") or
                                           "هزینه دیگر"),
                    "amount_minor": owner_cost_amount,
                }
        except Exception as exc:
            # The tender collector may already have registered a provisional
            # cheque before later checks (allocation/open balance/document state)
            # fail. Cancel only untouched, unlinked registrations so a retry does
            # not encounter an invisible active cheque as a false duplicate.
            for cheque in created_cheques:
                try:
                    self.cheque_service.cancel_unlinked_registration(
                        self.actor_user_id, cheque["id"],
                        "اعتبارسنجی عملیات مالی پیش از ثبت نهایی شکست خورد.",
                    )
                except Exception:
                    pass
            messagebox.showwarning("اطلاعات ناقص", str(exc), parent=self.window)
            return
        self.amount_var.set(to_persian_digits("{:,.0f}".format(amount).replace(",", "٬")))
        expense = self.expense_labels.get(self.expense_var.get())
        primary_account = next((item.get("financial_account_id") for item in components
                                if item.get("financial_account_id")), "__cheque_registry__")
        stored_party_role = self._role_for_mode()
        if party and not stored_party_role:
            party_roles = tuple(party.get("roles", ()))
            if self.transaction_type == "receipt" and "customer" in party_roles:
                stored_party_role = "customer"
            elif self.transaction_type == "payment" and target == "پیش‌پرداخت به شخص":
                stored_party_role = "supplier" if "supplier" in party_roles else (party_roles[0] if party_roles else "")
            else:
                stored_party_role = party_roles[0] if party_roles else ""
        payload = {
            "transaction_type": self.transaction_type,
            "party_role": stored_party_role, "party_id": (party or {}).get("id", ""),
            "financial_account_id": primary_account, "amount_minor": amount,
            "currency_code": self.currency, "jalali_date": self.date_var.get().strip(),
            "gregorian_date": gregorian,
            "method_code": "other", "components": components,
            "reference_no": self.reference_var.get().strip(),
            "description": self.description_var.get().strip() or (
                "دریافت" if self.transaction_type == "receipt" else
                "پیش‌پرداخت به شخص" if target == "پیش‌پرداخت به شخص" else
                "پرداخت هزینه" if target == "هزینه دیگر" else "پرداخت"),
            "payment_target": {
                "تأمین‌کننده": "supplier", "صاحب بار": "cargo_owner",
                "پیش‌پرداخت به شخص": "party_advance", "هزینه دیگر": "expense",
            }.get(target, "supplier"),
            "expense_account_id": (expense or {}).get("id", ""),
            "owner_cost_deduction": owner_cost_deduction,
            "allow_unallocated_advance": allow_unallocated_advance,
            "allocations": (
                [{"allocation_type": "cargo_owner_balance", "document_id": "",
                  "document_no_snapshot": "تخصیص ریز سهم صاحب بار",
                  "amount_minor": sum(int(item.get("amount_minor") or 0) for item in self.allocations),
                  "party_id": (party or {}).get("id", ""),
                  "party_name_snapshot": (party or {}).get("display_name", "")}]
                if self.transaction_type == "payment" and target == "صاحب بار" and self.allocations
                else list(self.allocations)
            ),
            "owner_allocations": [dict(item) for item in self.allocations
                                  if item.get("allocation_type") == "owner_commission_detail"],
        }
        try:
            result = self.service.record_cash_transaction(payload, self.actor_user_id)
        except Exception as exc:
            # Newly-created checks should not remain active if the financial
            # document did not post.
            for cheque in created_cheques:
                try:
                    self.cheque_service.cancel_unlinked_registration(
                        self.actor_user_id, cheque["id"],
                        "ثبت سند دریافت/پرداخت مرتبط انجام نشد.",
                    )
                except Exception:
                    pass
            messagebox.showerror("ثبت عملیات مالی", str(exc), parent=self.window)
            return

        # Finalize every cheque association and any holder change as one atomic
        # transaction in the cheque registry. If it fails, reverse the newly
        # posted accounting voucher so the two books cannot silently diverge.
        try:
            if cheque_actions:
                if self.cheque_service is None:
                    raise RuntimeError("دفتر چک برای تکمیل عملیات در دسترس نیست.")
                self.cheque_service.finalize_financial_components(
                    self.actor_user_id, cheque_actions, result["id"],
                )
        except Exception as cheque_exc:
            try:
                today = date.today()
                self.service.reverse_cash_transaction(
                    result["id"], format_jalali(today, persian_digits=True), today.isoformat(),
                    "اتصال چک‌های عملیات دریافت/پرداخت کامل نشد", self.actor_user_id,
                    allow_unlinked_cheque_rollback=True,
                )
            except Exception as reverse_exc:
                messagebox.showerror(
                    "نیازمند بررسی فوری",
                    "سند مالی ثبت شده، اما اتصال چک کامل نشد و برگشت خودکار سند نیز موفق نبود. "
                    "شماره سند: {}\nخطای چک: {}\nخطای برگشت: {}".format(
                        result.get("transaction_no", ""), cheque_exc, reverse_exc), parent=self.window,
                )
                return
            for cheque in created_cheques:
                try:
                    self.cheque_service.cancel_unlinked_registration(
                        self.actor_user_id, cheque["id"],
                        "اتصال چک به سند مالی کامل نشد؛ سند مالی برگشت داده شد.",
                    )
                except Exception:
                    pass
            messagebox.showerror(
                "عملیات برگشت داده شد",
                "به‌دلیل کامل‌نشدن ثبت چک‌ها، سند مالی به‌صورت سیستمی برگشت داده شد.\n{}".format(cheque_exc),
                parent=self.window,
            )
            return

        result = self.service.get_cash_transaction(result["id"])
        self.saved_transaction = dict(result or {})
        failed_attachments = self._attach_pending_files(result)
        if failed_attachments:
            messagebox.showwarning(
                "ثبت سند و مدارک",
                "سند دریافت/پرداخت قطعی شد، اما افزودن {} فایل کامل نشد. می‌توانید از فهرست عملیات مالی دوباره ضمیمه کنید.".format(
                    to_persian_digits(len(failed_attachments))), parent=self.window,
            )
        should_print = False
        if cheque_actions or self.prompt_print_after_save:
            should_print = ask_yes_no(
                "ثبت قطعی موفق",
                "عملیات {} با شماره {} قطعی شد.\nآیا می‌خواهید رسید را چاپ کنید؟".format(
                    "دریافت" if self.transaction_type == "receipt" else "پرداخت", result["transaction_no"]),
                parent=self.window)
        if should_print:
            try:
                resolver = self._resolve_receipt_actor_name
                print_cash_receipt(result, attachment_service=self.attachments_service,
                                   user_display_name_resolver=resolver, theme_name=self.theme_name)
            except Exception as exc:
                messagebox.showerror("چاپ رسید", "سند با موفقیت ثبت شده است، اما بازکردن چاپ با خطا روبه‌رو شد:\n{}".format(exc), parent=self.window)
        messagebox.showinfo(
            "ثبت موفق",
            "عملیات {} با موفقیت ثبت شد.\nشماره سند: {}\nمبلغ: {}".format(
                "دریافت" if self.transaction_type == "receipt" else "پرداخت",
                to_persian_digits(result.get("transaction_no") or "—"),
                _money(result.get("amount_minor", amount), result.get("currency_code", self.currency))),
            parent=self.window,
        )
        if callable(self.on_success):
            self.on_success(result)
            return
        self.amount_var.set("")
        self.cash_amount_var.set("")
        self.bank_amount_var.set("")
        self.cheque_components = []
        self._render_cheque_components()
        self.reference_var.set("")
        self.description_var.set("")
        self.allocations = []
        self._render_allocations()
        self._load_documents()
        self._load_recent_transactions()
        if self.close_after_save:
            callback = self.on_close
            if callable(callback):
                callback()
            return

    def _load_recent_transactions(self):
        if not hasattr(self, "recent_tree"):
            return
        for child in self.recent_tree.get_children(""):
            self.recent_tree.delete(child)
        rows = self.service.list_cash_transactions(
            transaction_type=self.transaction_type, limit=50,
            expense_only=(self.fixed_target and self.initial_target == "هزینه دیگر"),
        )
        attachment_kind = "financial_receipt" if self.transaction_type == "receipt" else "financial_payment"
        attachment_counts = attachment_counts_for_rows(self.attachments_service, attachment_kind, rows)
        self.recent_rows = {}
        for item in rows:
            row_id = item["id"]
            self.recent_rows[row_id] = item
            kind = "دریافت" if item["transaction_type"] == "receipt" else "پرداخت"
            self.recent_tree.insert("", "end", iid=row_id, values=(
                _transaction_lifecycle_status(item),
                self._currency_title(item["currency_code"]), _money_number(item["amount_minor"]),
                item.get("party_name_snapshot") or "—", kind, item["jalali_date"], item["transaction_no"],
                attachment_indicator(attachment_counts.get(str(row_id), 0))))

    def _show_selected_document_history(self):
        selection = self.documents_tree.selection()
        if not selection:
            messagebox.showinfo("گردش مالی فاکتور", "ابتدا یک فاکتور را انتخاب کنید.", parent=self.window)
            return
        item = self.document_rows.get(selection[0])
        if not item or item.get("document_type") not in ("sales_invoice", "purchase_invoice"):
            messagebox.showinfo("گردش مالی فاکتور", "برای این ردیف، گردش فاکتوربه‌فاکتور در دسترس نیست.", parent=self.window)
            return
        try:
            history = self.service.get_document_financial_history(
                item["document_type"], item["id"], item.get("base_currency") or self.currency)
        except Exception as exc:
            messagebox.showerror("گردش مالی فاکتور", str(exc), parent=self.window)
            return
        dialog = tk.Toplevel(self.window)
        dialog.title("گردش مالی فاکتور {}".format(history["document"]["document_no_snapshot"]))
        dialog.configure(bg=self.colors["background"])
        dialog.transient(self.window)
        fit_toplevel_to_screen(dialog, 940, 560, min_width=660, min_height=400, margin_y=76)
        host = tk.Frame(dialog, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=10, pady=10)
        document = history["document"]
        position = history["position"]
        title = "فاکتور {} | {}".format(document["document_no_snapshot"], document["party_name_snapshot"])
        tk.Label(host, text=title, bg=self.colors["background"], fg=self.colors["text"],
                 font=(self.font_family, 11, "bold"), anchor="e").pack(fill="x", pady=4)
        summary = "مبلغ اولیه: {}    مانده باز: {}    اعتبار/اضافه‌پرداخت: {}".format(
            _money(document["original_amount_minor"], document["currency_code"]),
            _money(position["open_balance_minor"], document["currency_code"]),
            _money(position["credit_balance_minor"], document["currency_code"]))
        tk.Label(host, text=summary, bg=self.colors["background"], fg=self.colors["navy"],
                 font=(self.font_family, 9, "bold"), anchor="e").pack(fill="x", pady=4)
        columns = ("status", "amount_unit", "amount", "method", "date", "transaction", "type")
        table_host = tk.Frame(host, bg=self.colors["background"])
        table_host.pack(fill="both", expand=True, pady=5)
        style, _ = configure_kodkhoda_treeview(dialog, self.font_family, self.theme_name,
                                               style_prefix="InvoiceFinancialHistory")
        tree = ttk.Treeview(table_host, columns=columns, displaycolumns=columns,
                            show="headings", style=style, height=12)
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        tree._financial_force_rtl_isolation = True
        headings = {"status": "وضعیت", "amount_unit": "واحد پول", "amount": "مبلغ تخصیص", "method": "روش", "date": "تاریخ",
                    "transaction": "شماره دریافت / پرداخت", "type": "نوع گردش"}
        widths = {"status": 100, "amount_unit": 76, "amount": 140, "method": 130, "date": 110, "transaction": 190, "type": 110}
        for key in columns:
            tree.heading(key, text=headings[key], anchor="e")
            tree.column(key, width=widths[key], anchor="e" if key not in ("status", "type") else "center", stretch=True)
        _pack_tree_with_vertical_scrollbar(tree, table_host)
        for index, row in enumerate(history["cash_allocations"], 1):
            type_label = "دریافت مشتری" if row["transaction_type"] == "receipt" else "پرداخت تأمین‌کننده"
            status = _transaction_lifecycle_status(row)
            tree.insert("", "end", iid="cash-{}".format(index), values=(
                status, self._currency_title(row["currency_code"]), _money_number(row["amount_minor"]),
                {"cash": "نقدی", "card_terminal": "کارت‌خوان", "bank_transfer": "واریز بانکی", "other": "سایر"}.get(row["method_code"], row["method_code"]),
                row["jalali_date"], row["transaction_no"], type_label))
        for index, row in enumerate(history["advance_applications"], 1):
            tree.insert("", "end", iid="advance-{}".format(index), values=(
                "تخصیص پیش‌پرداخت", self._currency_title(row["currency_code"]), _money_number(row["amount_minor"]), "—",
                row["jalali_date"], row["journal_no"], "پیش‌دریافت / پیش‌پرداخت قبلی"))
        if not history["cash_allocations"] and not history["advance_applications"]:
            tree.insert("", "end", values=("بدون گردش", "—", "—", "—", "—", "—", "هنوز دریافتی یا پرداختی تخصیص نیافته است"))
        actions = tk.Frame(host, bg=self.colors["background"])
        actions.pack(fill="x", pady=4)
        build_kodkhoda_button(actions, "چاپ / ذخیره PDF", lambda: self._print_invoice_history(history, item.get("document_type")),
                              self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        export_rows = []
        resolver = self._resolve_receipt_actor_name
        for row in history["cash_allocations"]:
            type_label = "دریافت مشتری" if row["transaction_type"] == "receipt" else "پرداخت تأمین‌کننده"
            status = _transaction_lifecycle_status(row)
            method = {"cash": "نقدی", "card_terminal": "کارت‌خوان", "bank_transfer": "واریز بانکی", "other": "سایر"}.get(row["method_code"], row["method_code"])
            actor_name, registered_at = record_audit_display({
                "created_by_user_id": row.get("transaction_created_by_user_id"),
                "created_at": row.get("transaction_created_at"),
            }, resolver)
            export_rows.append((status, _money_number(row["amount_minor"]), self._currency_title(row["currency_code"]), method,
                                row["jalali_date"], row["transaction_no"], type_label,
                                actor_name, registered_at))
        for row in history["advance_applications"]:
            actor_name, registered_at = record_audit_display(row, resolver)
            export_rows.append(("تخصیص پیش‌پرداخت", _money_number(row["amount_minor"]), self._currency_title(row["currency_code"]), "—",
                                row["jalali_date"], row["journal_no"], "پیش‌دریافت / پیش‌پرداخت قبلی",
                                actor_name, registered_at))
        for row in history.get("journals", ()):
            actor_name, registered_at = record_audit_display(row, resolver)
            export_rows.append(("سند حسابداری", "—", "—", "—", row.get("jalali_date", "—"),
                                row.get("journal_no", "—"), row.get("description", "سند مرتبط"),
                                actor_name, registered_at))
        build_kodkhoda_button(
            actions, "Excel", lambda: export_table_to_excel(
                dialog, "گردش مالی فاکتور",
                ("وضعیت", "مبلغ تخصیص", "واحد پول", "روش", "تاریخ", "شماره دریافت / پرداخت", "نوع گردش",
                 "ثبت‌کننده", "تاریخ و ساعت ثبت"),
                export_rows, self.colors,
                "فاکتور {} | مبلغ اولیه: {} | مانده باز: {} | اعتبار: {}".format(
                    document["document_no_snapshot"], _money(document["original_amount_minor"], document["currency_code"]),
                    _money(position["open_balance_minor"], document["currency_code"]),
                    _money(position["credit_balance_minor"], document["currency_code"]))),
            self.font_family, self.theme_name).pack(side="right", padx=4)
        build_kodkhoda_button(actions, "بستن", dialog.destroy,
                              self.font_family, self.theme_name).pack(side="right", padx=4)

    def _print_invoice_history(self, history, document_type=""):
        try:
            title = "فاکتور فروش" if document_type == "sales_invoice" else "فاکتور خرید"
            source_type = document_type if document_type in ("sales_invoice", "purchase_invoice") else None
            resolver = self._resolve_receipt_actor_name
            print_invoice_history(history, title, attachment_service=self.attachments_service,
                                   entity_type=source_type, user_display_name_resolver=resolver,
                                   separate_money_units=True)
        except Exception as exc:
            messagebox.showerror("چاپ گردش مالی", str(exc), parent=self.window)

    def _on_recent_double_click(self, event=None):
        """Select the clicked receipt/payment and open its complete detail view."""
        if event is not None and hasattr(self, "recent_tree"):
            row_id = self.recent_tree.identify_row(event.y)
            if not row_id:
                return "break"
            self.recent_tree.selection_set(row_id)
            self.recent_tree.focus(row_id)
        self._show_selected_transaction_details()
        return "break"

    def attach_selected_transaction(self):
        selection = self.recent_tree.selection() if hasattr(self, "recent_tree") else ()
        if not selection:
            messagebox.showinfo("فایل‌های ضمیمه", "ابتدا یک دریافت یا پرداخت را از فهرست عملیات اخیر انتخاب کنید.", parent=self.window)
            return
        item = self.recent_rows.get(selection[0], {})
        kind = "financial_receipt" if item.get("transaction_type") == "receipt" else "financial_payment"
        service = getattr(self.window, "_rasme_attachment_service", None)
        return open_attachment_manager(self.window, service, kind, item.get("id"),
            self.actor_user_id, self.font_family, self.theme_name,
            to_persian_digits(item.get("transaction_no", "")), on_change=self._load_recent_transactions)

    def _is_system_owner_for_lifecycle(self):
        """Ask the raw accounting service for owner identity without trusting UI flags."""
        core = getattr(self.window, "_rasme_accounting_revision_service", None)
        try:
            if core is not None:
                return bool(core.is_system_owner(self.actor_user_id))
            checker = getattr(self.service, "is_system_owner", None)
            return bool(checker(self.actor_user_id)) if callable(checker) else False
        except Exception:
            return False

    def _open_initial_lifecycle_editor(self):
        """Open a requested active receipt/payment even if it is outside the recent-row limit."""
        transaction_id = str(getattr(self, "initial_lifecycle_transaction_id", "") or "").strip()
        self.initial_lifecycle_transaction_id = ""
        if not transaction_id:
            return
        try:
            if hasattr(self, "recent_tree") and self.recent_tree.exists(transaction_id):
                self.recent_tree.selection_set(transaction_id)
                self.recent_tree.focus(transaction_id)
                self.recent_tree.see(transaction_id)
        except Exception:
            pass
        self._edit_selected_transaction(transaction_id)

    def _selected_lifecycle_transaction(self):
        selection = self.recent_tree.selection() if hasattr(self, "recent_tree") else ()
        if not selection:
            messagebox.showinfo("سند دریافت / پرداخت", "ابتدا یک دریافت یا پرداخت را از فهرست عملیات اخیر انتخاب کنید.", parent=self.window)
            return None
        transaction = self.service.get_cash_transaction(selection[0])
        if not transaction:
            messagebox.showerror("سند دریافت / پرداخت", "سند انتخاب‌شده پیدا نشد؛ فهرست را به‌روزرسانی کنید.", parent=self.window)
        return transaction

    def _delete_selected_transaction(self):
        if not self._is_system_owner_for_lifecycle():
            messagebox.showerror("دسترسی غیرمجاز", "حذف اسناد دریافت و پرداخت فقط برای مدیر اصلی فعال است.", parent=self.window)
            return
        transaction = self._selected_lifecycle_transaction()
        if not transaction:
            return
        if transaction.get("status") != "posted":
            messagebox.showinfo("حذف سند", "این سند از قبل غیرفعال یا جایگزین شده است؛ زنجیرهٔ قبلی حفظ شده و حذف دوباره مجاز نیست.", parent=self.window)
            return
        reason = simpledialog.askstring(
            "دلیل حذف سند", "دلیل حذف منطقی این سند را بنویسید (حداقل ۳ نویسه):",
            parent=self.window,
        )
        if reason is None:
            return
        reason = reason.strip()
        if len(reason) < 3:
            messagebox.showwarning("دلیل حذف", "برای ثبت سابقه، دلیل حذف باید حداقل ۳ نویسه داشته باشد.", parent=self.window)
            return
        if not ask_yes_no(
            "تأیید حذف منطقی",
            "سند {} غیرفعال شود؟\n\nسند از پایگاه داده پاک نمی‌شود؛ سابقه و زنجیره باقی می‌ماند، اما اثر مالی فعال آن با سند معکوس خنثی خواهد شد.\n\nدلیل: {}".format(
                transaction.get("transaction_no", "—"), reason),
            parent=self.window,
        ):
            return
        today = date.today()
        try:
            result = self.service.delete_cash_transaction(
                transaction["id"], format_jalali(today, persian_digits=False),
                today.isoformat(), reason, self.actor_user_id,
            )
        except Exception as exc:
            messagebox.showerror("حذف منطقی سند", str(exc), parent=self.window)
            self._load_recent_transactions()
            return
        self._load_recent_transactions()
        if hasattr(self, "documents_tree"):
            self._load_documents()
        try:
            if self.recent_tree.exists(transaction["id"]):
                self.recent_tree.selection_set(transaction["id"])
                self.recent_tree.focus(transaction["id"])
        except Exception:
            pass
        resolver = self._resolve_receipt_actor_name
        actor_name = resolver(self.actor_user_id) if callable(resolver) else "مدیر اصلی"
        deleted_at = format_local_jalali_datetime(
            (result or {}).get("reversed_at") or "", include_seconds=True,
        ) or "زمان ثبت نشده"
        creator_name, _creator_time = record_audit_display(transaction, resolver)
        messagebox.showinfo(
            "حذف منطقی ثبت شد",
            "سند {} غیرفعال شد.\nثبت‌کنندهٔ اولیه: {}\nحذف‌کننده: {}\nزمان حذف: {}\n\nزنجیرهٔ سند باقی مانده و اثر مالی فعال آن برگشت خورده است.".format(
                transaction.get("transaction_no", "—"),
                creator_name, actor_name, deleted_at,
            ), parent=self.window,
        )

    def _edit_selected_transaction(self, transaction_id=None):
        if not self._is_system_owner_for_lifecycle():
            messagebox.showerror("دسترسی غیرمجاز", "ویرایش اسناد دریافت و پرداخت فقط برای مدیر اصلی فعال است.", parent=self.window)
            return
        if transaction_id:
            try:
                transaction = self.service.get_cash_transaction(str(transaction_id))
            except Exception:
                transaction = None
            if not transaction:
                messagebox.showerror("سند دریافت / پرداخت", "سند موردنظر پیدا نشد یا دیگر در دسترس نیست.", parent=self.window)
                return
        else:
            transaction = self._selected_lifecycle_transaction()
        if not transaction:
            return
        if transaction.get("status") != "posted":
            messagebox.showinfo("ویرایش سند", "فقط سند فعال قابل ویرایش است. نسخه‌های قبلی در زنجیره باقی می‌مانند.", parent=self.window)
            return
        if any(str(row.get("component_type") or "").startswith("cheque_") for row in transaction.get("components", ())):
            messagebox.showwarning("ویرایش سند", "این سند گردش چک دارد؛ برای جلوگیری از ناسازگاری وضعیت چک، از مسیر عمومی قابل ویرایش نیست.", parent=self.window)
            return

        components = [dict(row) for row in transaction.get("components", ())]
        has_components = bool(components)
        amount_locked = bool(transaction.get("allocations") or transaction.get("owner_allocations")
                             or int((transaction.get("owner_cost_deduction") or {}).get("amount_minor") or 0) > 0)
        window = tk.Toplevel(self.window)
        window.title("ویرایش و ایجاد نسخهٔ جایگزین — {}".format(transaction.get("transaction_no", "")))
        window.configure(bg=self.colors["background"])
        window.transient(self.window)
        fit_toplevel_to_screen(window, 680, 620 if has_components else 420,
                               min_width=540, min_height=390, margin_y=68)
        host = tk.Frame(window, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=14, pady=12)
        tk.Label(
            host,
            text="سند قبلی پاک نمی‌شود؛ اثر مالی آن برگشت می‌خورد و نسخهٔ جدید با شمارهٔ مستقل ثبت خواهد شد.",
            bg=self.colors["background"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e", justify="right", wraplength=620,
        ).grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        date_var = tk.StringVar(master=window, value=str(transaction.get("jalali_date") or ""))
        amount_var = tk.StringVar(master=window, value=_money_number(transaction.get("amount_minor", 0)))
        reference_var = tk.StringVar(master=window, value=str(transaction.get("reference_no") or ""))
        description_var = tk.StringVar(master=window, value=str(transaction.get("description") or ""))
        reason_var = tk.StringVar(master=window, value="")
        fields = [
            ("تاریخ شمسی (سال/ماه/روز)", date_var),
            ("مبلغ کل", amount_var),
            ("شماره پیگیری / مرجع", reference_var),
            ("شرح سند", description_var),
            ("دلیل ویرایش (الزامی)", reason_var),
        ]
        for row_index, (caption, variable) in enumerate(fields, 1):
            tk.Label(host, text=caption, bg=self.colors["background"], fg=self.colors["text"],
                     font=(self.font_family, 9), anchor="e").grid(row=row_index, column=1, sticky="e", padx=(8, 4), pady=4)
            entry = tk.Entry(host, textvariable=variable, justify="right", font=(self.font_family, 10),
                             relief="solid", bd=1)
            entry.grid(row=row_index, column=0, sticky="ew", padx=(4, 0), pady=4, ipady=4)
            if caption == "مبلغ کل" and (amount_locked or has_components):
                entry.configure(state="readonly" if has_components else "disabled")

        component_vars = []
        row_after_fields = 6
        if has_components:
            tk.Label(host, text="تقسیم مبلغ بین اجزای دریافت/پرداخت",
                     bg=self.colors["background"], fg=self.colors["text"],
                     font=(self.font_family, 9, "bold"), anchor="e").grid(
                         row=row_after_fields, column=0, columnspan=2, sticky="ew", pady=(8, 3))
            row_after_fields += 1
            type_labels = {"cash": "نقدی", "bank_transfer": "واریز بانکی", "card_terminal": "کارت‌خوان", "other": "سایر روش‌ها"}
            for index, component in enumerate(components):
                label = type_labels.get(str(component.get("component_type") or ""),
                                        str(component.get("component_type") or "جزء عملیات"))
                account_name = (component.get("financial_account_title_snapshot")
                                or component.get("account_title_snapshot")
                                or component.get("bank_name_snapshot") or "")
                if account_name:
                    label = "{} — {}".format(label, account_name)
                value = tk.StringVar(master=window, value=_money_number(component.get("amount_minor", 0)))
                component_vars.append((component, value))
                tk.Label(host, text=label, bg=self.colors["background"], fg=self.colors["text"],
                         font=(self.font_family, 9), anchor="e").grid(
                             row=row_after_fields + index, column=1, sticky="e", padx=(8, 4), pady=3)
                tk.Entry(host, textvariable=value, justify="right", font=(self.font_family, 10),
                         relief="solid", bd=1).grid(
                             row=row_after_fields + index, column=0, sticky="ew", padx=(4, 0), pady=3, ipady=3)
            row_after_fields += len(components)

            def refresh_component_total(*_args):
                try:
                    total = sum(_parse_optional_amount(value.get()) for _component, value in component_vars)
                except ValueError:
                    return
                amount_var.set(_money_number(total) if total > 0 else "")

            for _component, value in component_vars:
                value.trace_add("write", refresh_component_total)

        host.grid_columnconfigure(0, weight=1)
        actions = tk.Frame(host, bg=self.colors["background"])
        actions.grid(row=row_after_fields, column=0, columnspan=2, sticky="ew", pady=(12, 0))

        def save_revision():
            try:
                gregorian = _parse_jalali(date_var.get())
                amount = _parse_amount(amount_var.get())
                reason = reason_var.get().strip()
                if len(reason) < 3:
                    raise ValueError("دلیل ویرایش باید حداقل ۳ نویسه داشته باشد.")
                changes = {
                    "jalali_date": date_var.get().strip(),
                    "gregorian_date": gregorian,
                    "amount_minor": amount,
                    "reference_no": reference_var.get().strip(),
                    "description": description_var.get().strip(),
                }
                if component_vars:
                    revised_components = []
                    for component, value in component_vars:
                        revised_components.append({
                            "component_type": component.get("component_type"),
                            "financial_account_id": component.get("financial_account_id"),
                            "amount_minor": _parse_amount(value.get()),
                        })
                    if sum(int(item["amount_minor"]) for item in revised_components) != amount:
                        raise ValueError("جمع اجزای دریافت/پرداخت باید با مبلغ کل برابر باشد.")
                    changes["components"] = revised_components
                if not ask_yes_no(
                    "تأیید ویرایش سند",
                    "ویرایش سند {} و ثبت نسخهٔ جایگزین انجام شود؟\nسند قبلی در زنجیره باقی می‌ماند.".format(
                        transaction.get("transaction_no", "—")), parent=window,
                ):
                    return
                result = self.service.edit_cash_transaction(
                    transaction["id"], changes, reason, self.actor_user_id,
                )
            except Exception as exc:
                messagebox.showerror("ویرایش سند", str(exc), parent=window)
                self._load_recent_transactions()
                if hasattr(self, "documents_tree"):
                    self._load_documents()
                return
            original = result.get("original") or {}
            replacement = result.get("replacement") or {}
            window.destroy()
            self._load_recent_transactions()
            if hasattr(self, "documents_tree"):
                self._load_documents()
            if self.recent_tree.exists(str(replacement.get("id") or "")):
                self.recent_tree.selection_set(replacement["id"])
                self.recent_tree.focus(replacement["id"])
            messagebox.showinfo(
                "ویرایش ثبت شد",
                "سند قبلی {} در زنجیره باقی ماند و غیرفعال شد.\nشماره نسخهٔ جایگزین: {}\nنام و زمان ثبت اولیه و همچنین نام و زمان ویرایش‌کننده در سابقه حفظ شده‌اند.".format(
                    original.get("transaction_no", transaction.get("transaction_no", "—")),
                    replacement.get("transaction_no", "—")), parent=self.window,
            )

        build_kodkhoda_button(actions, "ثبت نسخهٔ جایگزین", save_revision,
                              self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        build_kodkhoda_button(actions, "انصراف", window.destroy,
                              self.font_family, self.theme_name).pack(side="right", padx=4)
        window.grab_set()

    def _show_selected_transaction_details(self):
        selection = self.recent_tree.selection()
        if not selection:
            messagebox.showinfo("جزئیات عملیات", "ابتدا یک دریافت یا پرداخت را انتخاب کنید.", parent=self.window)
            return
        transaction = self.service.get_cash_transaction(selection[0])
        if not transaction:
            return
        dialog = tk.Toplevel(self.window)
        dialog.title("جزئیات {}".format(transaction["transaction_no"]))
        dialog.configure(bg=self.colors["background"])
        dialog.transient(self.window)
        fit_toplevel_to_screen(dialog, 860, 500, min_width=620, min_height=380, margin_y=76)
        host = tk.Frame(dialog, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=10, pady=10)
        kind = "دریافت از" if transaction["transaction_type"] == "receipt" else "پرداخت به"
        status = _transaction_lifecycle_status(transaction)
        expense_title = str(transaction.get("expense_account_title_snapshot") or "").strip()
        party_title = str(transaction.get("party_name_snapshot") or "هزینه").strip()
        summary = "{} {} | مبلغ: {} | تاریخ: {} | وضعیت {} | حساب پرداخت: {}".format(
            kind, party_title, _money(transaction["amount_minor"], transaction["currency_code"]),
            transaction["jalali_date"], status, transaction["financial_account_title_snapshot"])
        if expense_title:
            summary += " | بابت: {}".format(expense_title)
        if transaction.get("description"):
            summary += " | شرح: {}".format(transaction.get("description"))
        tk.Label(host, text=summary, bg=self.colors["background"], fg=self.colors["text"],
                 font=(self.font_family, 9, "bold"), anchor="e", justify="right", wraplength=800).pack(fill="x", pady=5)
        tk.Label(host, text="شرح: {}    |    شماره پیگیری: {}    |    شماره سند حسابداری: {}".format(
            transaction.get("description", ""), transaction.get("reference_no", "—") or "—",
            transaction.get("journal", {}).get("journal_no", "—")),
            bg=self.colors["background"], fg=self.colors["muted"], font=(self.font_family, 8),
            anchor="e", justify="right", wraplength=800).pack(fill="x", pady=4)
        resolver = self._resolve_receipt_actor_name
        creator_name, creator_time = record_audit_display(transaction, resolver)
        tk.Label(host, text="ثبت اولیه: {} | تاریخ و ساعت: {}".format(creator_name, creator_time),
                 bg=self.colors["background"], fg=self.colors["muted"],
                 font=(self.font_family, 8), anchor="e", justify="right", wraplength=800).pack(fill="x", pady=2)
        for lifecycle_event in transaction.get("lifecycle_events", ()):
            event_type = str(lifecycle_event.get("event_type") or "")
            actor_id = str(lifecycle_event.get("actor_user_id") or "")
            try:
                actor_name = str(resolver(actor_id) or actor_id) if callable(resolver) else (actor_id or "کاربر ثبت‌شده")
            except Exception:
                actor_name = actor_id or "کاربر ثبت‌شده"
            event_time = format_local_jalali_datetime(lifecycle_event.get("occurred_at"), include_seconds=True) or "زمان نامشخص"
            reason = str(lifecycle_event.get("reason") or "بدون دلیل ثبت‌شده")
            source_no = str(lifecycle_event.get("source_transaction_no") or "")
            replacement_no = str(lifecycle_event.get("replacement_transaction_no") or "")
            if event_type == "deleted":
                event_text = "حذف‌کننده: {} | زمان حذف: {} | وضعیت: غیرفعال در حسابداری | دلیل: {}".format(actor_name, event_time, reason)
            elif event_type == "edited":
                event_text = "ویرایش‌کننده: {} | زمان: {} | زنجیره: {} ← نسخه جایگزین {} | دلیل: {}".format(
                    actor_name, event_time, source_no or "سند قبلی", replacement_no or "ثبت نشده", reason)
            else:
                event_text = "تلاش ویرایش: {} | زمان: {} | زنجیره: {} ← {} | دلیل: {}".format(
                    actor_name, event_time, source_no or "سند قبلی", replacement_no or "نسخه بازیابی‌نشده", reason)
            tk.Label(host, text=event_text, bg=self.colors["background"],
                     fg=self.colors.get("danger", self.colors["accent"]) if event_type == "deleted" else self.colors["accent"],
                     font=(self.font_family, 8, "bold"), anchor="e", justify="right",
                     wraplength=800).pack(fill="x", pady=2)
        if transaction.get("lifecycle_event_type") == "edited" and transaction.get("lifecycle_source_transaction_id") != transaction.get("id"):
            source_no = next((event.get("source_transaction_no") for event in transaction.get("lifecycle_events", ()) if event.get("source_transaction_no")), "")
            if source_no:
                tk.Label(host, text="این سند نسخهٔ جایگزین سند {} است؛ سابقهٔ سند اصلی در همین زنجیره قابل پیگیری است.".format(source_no),
                         bg=self.colors["background"], fg=self.colors["accent"], font=(self.font_family, 8, "bold"),
                         anchor="e", justify="right", wraplength=800).pack(fill="x", pady=2)
        columns = ("amount_unit", "amount", "document", "type", "row")
        style, _ = configure_kodkhoda_treeview(dialog, self.font_family, self.theme_name,
                                               style_prefix="TransactionAllocationDetails")
        tree = ttk.Treeview(host, columns=columns, displaycolumns=columns, show="headings", style=style, height=10)
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        tree._financial_force_rtl_isolation = True
        headings = {"amount_unit": "واحد پول", "amount": "مبلغ تخصیص", "document": "فاکتور / مرجع", "type": "نوع تخصیص", "row": "ردیف"}
        widths = {"amount_unit": 76, "amount": 140, "document": 210, "type": 150, "row": 55}
        for key in columns:
            tree.heading(key, text=headings[key], anchor="e")
            tree.column(key, width=widths[key], minwidth=55, anchor="e" if key != "row" else "center", stretch=True)
        _pack_tree_with_vertical_scrollbar(tree, host, pady=5)
        for index, item in enumerate(transaction.get("allocations", ()), 1):
            typ = {"sales_invoice": "فاکتور فروش", "purchase_invoice": "فاکتور خرید",
                   "cargo_owner_balance": "طلب صاحب بار"}.get(item["allocation_type"], item["allocation_type"])
            tree.insert("", "end", values=(self._currency_title(item["currency_code"]),
                                           _money_number(item["amount_minor"]),
                                           item["document_no_snapshot"], typ, to_persian_digits(index)))
        if not transaction.get("allocations"):
            tree.insert("", "end", values=("—", "—", "تخصیص فاکتوری ثبت نشده", "پیش‌دریافت / هزینه", "۱"))
        actions = tk.Frame(host, bg=self.colors["background"])
        actions.pack(fill="x", pady=4)
        build_kodkhoda_button(actions, "چاپ رسید", lambda: self._print_transaction(transaction),
                              self.font_family, self.theme_name, primary=True).pack(side="right", padx=4)
        resolver = self._resolve_receipt_actor_name
        actor_name, registered_at = record_audit_display(transaction, resolver)
        expense_title = str(transaction.get("expense_account_title_snapshot") or "").strip()
        purpose_text = " | ".join(part for part in (
            ("بابت: " + expense_title) if expense_title else "",
            ("شرح: " + str(transaction.get("description") or "").strip())
                if str(transaction.get("description") or "").strip() else "",
        ) if part)
        excel_rows = []
        excel_rows.append((
            "سربرگ عملیات", transaction.get("transaction_no", ""), transaction.get("jalali_date", ""),
            transaction.get("party_name_snapshot") or "هزینه", purpose_text,
            _money_number(transaction.get("amount_minor", 0)),
            self._currency_title(transaction.get("currency_code", self.currency)),
            transaction.get("financial_account_title_snapshot") or "—", transaction.get("reference_no") or "—", status,
            actor_name, registered_at,
        ))
        for component in transaction.get("components", ()):
            component_type = {"cash": "نقدی", "cheque": "چک", "bank_transfer": "واریز بانکی"}.get(
                component.get("component_type"), component.get("component_type", "جزء عملیات"))
            excel_rows.append(("جزء عملیات", component_type, transaction.get("jalali_date", ""),
                               transaction.get("party_name_snapshot") or "—", purpose_text,
                               _money_number(component.get("amount_minor", 0)),
                               self._currency_title(transaction.get("currency_code", self.currency)),
                               component.get("account_title_snapshot") or component.get("account_id") or "—",
                               component.get("cheque_id") or "—", component.get("status", "—"),
                               actor_name, registered_at))
        for allocation in transaction.get("allocations", ()):
            allocation_currency = allocation.get("currency_code", transaction.get("currency_code", self.currency))
            excel_rows.append(("تخصیص", allocation.get("document_no_snapshot") or "—", transaction.get("jalali_date", ""),
                               transaction.get("party_name_snapshot") or "—", purpose_text,
                               _money_number(allocation.get("amount_minor", 0)), self._currency_title(allocation_currency),
                               allocation.get("allocation_type", "—"), allocation.get("document_no_snapshot") or "—", "ثبت‌شده",
                               actor_name, registered_at))
        for allocation in transaction.get("owner_allocations", ()):
            allocation_currency = allocation.get("currency_code", transaction.get("currency_code", self.currency))
            excel_rows.append(("تخصیص صاحب بار", allocation.get("owner_name_snapshot") or "—", transaction.get("jalali_date", ""),
                               allocation.get("owner_name_snapshot") or "—", purpose_text,
                               _money_number(allocation.get("amount_minor", 0)), self._currency_title(allocation_currency),
                               allocation.get("allocation_type", "—"), allocation.get("document_no_snapshot") or "—", "ثبت‌شده",
                               actor_name, registered_at))
        build_kodkhoda_button(
            actions, "Excel", lambda: export_table_to_excel(
                dialog, "رسید دریافت و پرداخت",
                ("نوع ردیف", "شماره / شرح", "تاریخ", "طرف حساب", "بابت / شرح تکمیلی", "مبلغ", "واحد پول", "روش / حساب",
                 "مرجع / سند", "وضعیت", "ثبت‌کننده", "تاریخ و ساعت ثبت"),
                excel_rows, self.colors,
                "شماره عملیات {} | مبلغ کل {}".format(
                    transaction.get("transaction_no", ""),
                    _money(transaction.get("amount_minor", 0), transaction.get("currency_code", self.currency)))),
            self.font_family, self.theme_name).pack(side="right", padx=4)
        build_kodkhoda_button(actions, "بستن", dialog.destroy,
                              self.font_family, self.theme_name).pack(side="right", padx=4)

    def _print_transaction(self, transaction):
        try:
            resolver = self._resolve_receipt_actor_name
            print_cash_receipt(transaction, attachment_service=self.attachments_service,
                               user_display_name_resolver=resolver, theme_name=self.theme_name)
        except Exception as exc:
            messagebox.showerror("چاپ رسید", str(exc), parent=self.window)

    def _refresh_all(self):
        self._sync_source_documents()
        self._load_parties()
        self._load_financial_accounts()
        self._load_expense_accounts()
        self._load_documents()
        self._load_recent_transactions()
        self._render_allocations()

def open_document_settlement_dialog(parent, transaction_type, party_id, document_type="",
                                    document_id="", target=None, description="",
                                    reference_no="", title="ثبت تسویه سند",
                                    initial_owner_consignment_id="", initial_cheque_id="",
                                    navigate_home_on_success=False):
    """Open the existing mixed-tender workflow pre-linked to one confirmed document.

    Sales invoices open as receipts; purchase invoices as supplier payments.
    Consignment owner advances use the same payment ledger without inventing an
    invoice allocation before an owner payable exists.
    """
    root = parent.winfo_toplevel()
    context = getattr(root, "_rasme_financial_context", None) or {}
    required = ("accounting_service", "financial_setup_service", "party_service",
                "sales_service", "purchase_service", "current_user_id")
    missing = [key for key in required if context.get(key) is None]
    if missing:
        messagebox.showwarning(
            "تسویه سند", "سرویس‌های لازم برای دریافت/پرداخت در دسترس نیستند: {}".format(
                "، ".join(missing)), parent=parent)
        return None
    top = tk.Toplevel(root)
    top.title(title)
    try:
        top.configure(bg=theme_colors(context.get("theme_name") or "ذغالی و طلایی")["background"])
        top.transient(root)
        # Do not maximize this modal: older Windows/Tk builds can push the
        # bottom actions below the work area or cover the taskbar.  A bounded
        # scrollable form with a pinned footer keeps every action reachable.
        fit_toplevel_to_screen(
            top, 1040, 660, min_width=800, min_height=520,
            margin_x=40, margin_y=88, center=True, resizable=True,
        )
    except tk.TclError:
        pass
    def close_dialog():
        try:
            top.grab_release()
        except tk.TclError:
            pass
        try:
            top.destroy()
        except tk.TclError:
            pass
    top.protocol("WM_DELETE_WINDOW", close_dialog)
    view = FinancialTransactionFrame(
        top, context["accounting_service"], context["financial_setup_service"],
        context["party_service"], context["sales_service"], context["purchase_service"],
        transaction_type, context.get("current_user_id") or "",
        context.get("permissions") or (), context.get("font_family") or "Vazirmatn",
        context.get("theme_name") or "ذغالی و طلایی",
        on_close=close_dialog, accounting_sync_service=context.get("accounting_sync_service"),
        cheque_service=context.get("cheque_service"), initial_target=target,
        fixed_target=bool(target), consignment_service=context.get("consignment_service"),
        initial_party_id=party_id, initial_document_id=document_id,
        initial_owner_consignment_id=initial_owner_consignment_id,
        initial_description=description, initial_reference_no=reference_no,
        prompt_print_after_save=True, close_after_save=True,
        initial_cheque_id=initial_cheque_id,
    )
    try:
        top.grab_set()
        top.update_idletasks()
        top.wait_window()
    except tk.TclError:
        pass
    if navigate_home_on_success and getattr(view, "saved_transaction", None):
        controller = getattr(root, "_rasme_main_window_controller", None)
        navigate = getattr(controller, "show_page", None)
        if callable(navigate):
            try:
                navigate("داشبورد")
            except Exception:
                pass
    return view

