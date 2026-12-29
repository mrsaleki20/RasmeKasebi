"""حساب اشخاص: دفتر حساب خریدار، حساب صاحبان بار و حساب تأمین‌کنندگان.

هر سه صفحه یک رابط مشترک دارند و فقط نقش شخص و عنوان‌ها فرق می‌کند. همهٔ
مانده‌ها از اسناد قطعی دفترکل (AccountingService) خوانده می‌شود و این صفحه
هیچ عددی را خودش نمی‌سازد یا ثبت نمی‌کند.
"""
import tkinter as tk
import html
import queue
import threading
import tempfile
import zipfile
import uuid
from pathlib import Path
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from tkinter import filedialog, messagebox, ttk

from rasme_kasebi_persian.core.jalali import format_jalali, jalali_to_gregorian, to_persian_digits
from rasme_kasebi_persian.ui.responsive_treeview import make_treeview_responsive
from rasme_shared_core.diagnostics import diagnostic_timed
from rasme_kasebi_persian.ui.activity_feed import build_activity_feed
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_kasebi_persian.ui.date_field import build_jalali_date_input
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, build_kodkhoda_header, build_kodkhoda_section,
    build_rtl_field_caption, build_rtl_caption_button,
    configure_kodkhoda_treeview, configure_kodkhoda_tree_rows, insert_kodkhoda_row,
    bind_mousewheel_scrolling,
)
from rasme_shared_core.financial_setup import CURRENCY_TITLES, format_decimal_persian
from rasme_shared_core.accounting import calculate_party_running_balances
from rasme_kasebi_persian.ui.kodkhoda_layout import tree_logical_values
from rasme_shared_core.persian_text import (
    normalize_persian_display, rtl_money_text, rtl_isolated_text_run, to_standard_digits,
)
from rasme_shared_core.print_footer import FOOTER_TEXT
from rasme_kasebi_persian.ui.localized_excel import write_xlsx
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen
from rasme_kasebi_persian.ui.language_style import translate_caption

LEDGER_KINDS = {
    "all": {
        "page": "گزارش صورتحساب اشخاص", "role": "", "party_label": "شخص",
        "list_title": "فهرست اشخاص", "empty": "شخصی با این مشخصات پیدا نشد.",
    },
    "customer": {
        "page": "دفتر حساب خریدار", "role": "customer", "party_label": "خریدار",
        "list_title": "فهرست خریداران", "empty": "خریداری با این مشخصات پیدا نشد.",
    },
    "cargo_owner": {
        "page": "حساب صاحبان بار", "role": "cargo_owner", "party_label": "صاحب بار",
        "list_title": "فهرست صاحبان بار", "empty": "صاحب باری با این مشخصات پیدا نشد.",
    },
    "supplier": {
        "page": "حساب تأمین‌کنندگان", "role": "supplier", "party_label": "تأمین‌کننده",
        "list_title": "فهرست تأمین‌کنندگان", "empty": "تأمین‌کننده‌ای با این مشخصات پیدا نشد.",
    },
}

PARTY_COLUMNS = (
    ("side", "وضعیت مانده", 200), ("balance", "مانده", 160), ("mobile", "موبایل", 125),
    ("number", "شماره شخص", 112), ("name", "نام", 195),
)
STATEMENT_COLUMNS = (
    ("balance", "مانده", 180), ("credit", "بستانکار", 135),
    ("vat", "مالیات بر ارزش افزوده", 160), ("detail_amount", "مبلغ جزئیات", 140),
    ("debit", "بدهکار", 135), ("description", "شرح", 340),
    ("document", "سند مبدأ", 145), ("journal", "شماره سند دفترکل", 150),
    ("date", "تاریخ", 105), ("account", "حساب / نقش", 200),
)

# ترتیب ویژهٔ زبانهٔ «گردش حساب» در گزارش عملکرد شخص؛ ترتیب این tuple همان
# ترتیب منطقی راست‌به‌چپ است و Treeview آن را برای نمایش فیزیکی معکوس می‌کند.
PERFORMANCE_STATEMENT_COLUMNS = (
    ("journal", "شماره سند دفتر کل", 135), ("document", "سند مبدأ", 130),
    ("date", "تاریخ", 95), ("account", "حساب/نقش", 170),
    ("description", "شرح", 280), ("debit", "بدهکار", 130),
    ("detail_amount", "مبلغ جزئیات", 135), ("credit", "بستانکار", 130),
    ("balance", "مانده", 300),
)

PERFORMANCE_ADJUSTMENT_COLUMNS = (
    ("status", "وضعیت سند", 95), ("currency", "واحد پول", 78), ("amount", "مبلغ مرتبط", 130),
    ("destination", "مقصد حمل", 135), ("origin", "مبدأ حمل", 135),
    ("waybill", "شماره بارنامه", 135), ("document", "شماره فاکتور / سند", 150),
    ("responsibility", "مسئول نهایی هزینه", 145),
    ("detail", "شرح هزینه یا تخفیف", 270), ("kind", "نوع مورد", 135), ("date", "تاریخ", 100),
)

PERFORMANCE_ROUTE_ENDPOINTS = {
    "supplier": {
        "to_depot": ("محل خرید", "باربری"),
        "depot_to_warehouse": ("باربری", "انبار مقصد"),
    },
    "customer": {
        "to_depot": ("محل فروش", "باربری"),
        "depot_to_warehouse": ("باربری", "انبار مقصد"),
    },
    "cargo_owner": {
        "to_depot": ("محل بار", "باربری"),
        "depot_to_warehouse": ("باربری", "انبار مقصد"),
    },
}


def _performance_int(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def _performance_round_share(amount, numerator, denominator):
    try:
        denominator = Decimal(str(denominator or "0"))
        if denominator <= 0:
            return 0
        value = Decimal(str(amount or 0)) * Decimal(str(numerator or 0)) / denominator
        return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, TypeError, ValueError):
        return 0


def collect_owner_settlement_summary(accounting_service, party_id, currency,
                                     start_date=None, end_date=None):
    """Reconcile a cargo owner's net payable to the posted control-account balance.

    All values are derived from posted ledger entries and immutable owner-cost /
    payment allocations.  The informational adjustment rows are not posted a
    second time.
    """
    if accounting_service is None or not party_id:
        return None
    account_id = "system-account-2200"
    currency = str(currency or "IRT").upper()
    start_text = start_date.isoformat() if hasattr(start_date, "isoformat") else (str(start_date) if start_date else None)
    end_text = end_date.isoformat() if hasattr(end_date, "isoformat") else (str(end_date) if end_date else None)

    try:
        opening = 0
        if start_text:
            before_date = (date.fromisoformat(start_text) - timedelta(days=1)).isoformat()
            opening = int(accounting_service.get_party_control_balance(
                account_id, party_id, currency, end_date=before_date) or 0)
        closing = int(accounting_service.get_party_control_balance(
            account_id, party_id, currency, end_date=end_text) or 0)
        ledger_rows = accounting_service.get_party_statement(
            party_id, currency, account_ids=[account_id],
            start_date=start_text, end_date=end_text) or []
    except Exception:
        return None

    # A confirmed commission entry credits the amount owed to the owner.
    gross_share = sum(
        int(row.get("credit_minor") or 0) - int(row.get("debit_minor") or 0)
        for row in ledger_rows if str(row.get("source_type") or "") == "owner_commission"
    )

    # The owner-cost subledger stores positive amounts for deductions and
    # negative amounts for reversals. Filter by posting date to match the report.
    cost_deductions = 0
    if hasattr(accounting_service, "get_owner_cost_deduction_totals"):
        try:
            cost_data = accounting_service.get_owner_cost_deduction_totals(
                party_id, currency, as_of_date=end_text) or {}
            for item in (cost_data.get("details") or ()):
                if str(item.get("source_type") or "") not in ("cash_expense", "consignment_transport"):
                    continue
                item_date = str(item.get("posting_date") or item.get("document_date") or "")[:10]
                if start_text and (not item_date or item_date < start_text):
                    continue
                if end_text and item_date and item_date > end_text:
                    continue
                cost_deductions += int(item.get("amount_minor") or 0)
        except Exception:
            cost_deductions = 0

    # Count only payments actually allocated against the owner's payable
    # account. An unallocated advance is intentionally not treated as payment
    # of this claim. Reversals are applied on their own posting date.
    prior_payments = 0
    if hasattr(accounting_service, "get_owner_payment_activity_total"):
        try:
            prior_payments = int(accounting_service.get_owner_payment_activity_total(
                party_id, currency, start_date=start_text, end_date=end_text) or 0)
        except Exception:
            prior_payments = 0
    elif hasattr(accounting_service, "list_cash_transactions"):
        # Compatibility path for lightweight adapters which predate the
        # aggregate API. The production AccountingService uses the uncapped
        # allocation query above.
        try:
            transactions = accounting_service.list_cash_transactions(
                transaction_type="payment", party_id=party_id, end_date=end_text, limit=5000) or []
        except Exception:
            transactions = []
        for header in transactions:
            try:
                transaction = (accounting_service.get_cash_transaction(header.get("id"))
                               if hasattr(accounting_service, "get_cash_transaction") else header) or header
            except Exception:
                transaction = header
            legacy_allocations = sum(
                int(item.get("amount_minor") or 0)
                for item in (transaction.get("allocations") or ())
                if str(item.get("allocation_type") or "") == "cargo_owner_balance"
            )
            owner_allocations = sum(
                int(item.get("amount_minor") or 0)
                for item in (transaction.get("owner_allocations") or ())
            )
            allocated = owner_allocations if owner_allocations else legacy_allocations
            if allocated <= 0:
                continue
            transaction_date = str(transaction.get("transaction_date") or "")[:10]
            if transaction_date and (not start_text or transaction_date >= start_text) and (not end_text or transaction_date <= end_text):
                prior_payments += allocated

            reversal_id = str(transaction.get("reversal_journal_id") or "")
            if reversal_id and hasattr(accounting_service, "get_journal"):
                try:
                    reversal = accounting_service.get_journal(reversal_id) or {}
                except Exception:
                    reversal = {}
                reversal_date = str(reversal.get("gregorian_date") or "")[:10]
                if reversal_date and (not start_text or reversal_date >= start_text) and (not end_text or reversal_date <= end_text):
                    prior_payments -= allocated

    # Reconcile any opening balances, manual corrections or exceptional entries
    # instead of hiding them or forcing an inaccurate total.
    other_adjustments = closing - opening - gross_share + cost_deductions + prior_payments
    return {
        "opening": opening,
        "gross_share": gross_share,
        "cost_deductions": cost_deductions,
        "prior_payments": prior_payments,
        "other_adjustments": other_adjustments,
        "final_payable": closing,
    }


def _signed_money_text(value, currency):
    return rtl_money_text(format_decimal_persian(int(value or 0)), currency)


def _performance_transport_share(cost, role):
    """Return only the transport amount ultimately borne by this party role."""
    total = _performance_int(cost.get("total_amount"))
    bearer = str(cost.get("bearer_mode") or "")
    if role == "supplier":
        if bearer == "تأمین‌کننده":
            return total
        share_key, percent_key = "supplier_share_amount", "supplier_share_percent"
    elif role == "customer":
        if bearer == "مشتری":
            return total
        share_key, percent_key = "customer_share_amount", "customer_share_percent"
    else:
        if bearer == "صاحب بار":
            return total
        share_key, percent_key = "owner_share_amount", "owner_share_percent"
    if bearer != "مشترک":
        return 0
    stored_share = _performance_int(cost.get(share_key)) if cost.get(share_key) not in (None, "") else 0
    if stored_share > 0:
        return stored_share
    if _performance_int(cost.get(percent_key)) > 0:
        return max(0, _performance_round_share(total, cost.get(percent_key) or 0, 100))
    return stored_share


def collect_party_performance_adjustments(party, sales_service=None, purchase_service=None,
                                           consignment_service=None, accounting_service=None,
                                           default_currency_code="IRT"):
    """Build auditable expense/discount/return rows linked to their source documents.

    Only the amount ultimately attributable to the selected person is included.
    Draft/cancelled rows remain visible with their status, but only confirmed
    documents contribute to the summary totals.
    """
    party = dict(party or {})
    party_id = str(party.get("id") or "")
    party_name = normalize_persian_display(party.get("display_name") or "")
    roles = set(party.get("roles") or ())
    rows = []
    consignment_waybills = {}
    consignment_waybills_by_id = {}

    def add_row(kind, amount, currency, status, jalali_date, document_no, detail,
                role, route_from="", route_to="", waybill="", responsibility="",
                source_id="", source_type=""):
        # Signed amount is the effect on the selected party's balance:
        # negative reduces what the shop owes / is owed; positive increases it.
        amount = _performance_int(amount)
        if amount == 0:
            return
        rows.append({
            "kind": normalize_persian_display(kind), "amount_minor": amount,
            "currency_code": str(currency or "IRT"), "status": normalize_persian_display(status or "—"),
            "date": normalize_persian_display(jalali_date or "—"),
            "document_no": normalize_persian_display(document_no or "—"),
            "waybill_reference_no": normalize_persian_display(waybill or "—"),
            "detail": normalize_persian_display(detail or "—"),
            "route_from": normalize_persian_display(route_from or "—"),
            "route_to": normalize_persian_display(route_to or "—"),
            "responsibility": normalize_persian_display(responsibility or "—"),
            "role": role,
            "source_id": str(source_id or ""),
            "source_type": str(source_type or ""),
            "confirmed": str(status or "") == "تأییدشده",
        })

    def full_documents(service, role_key):
        if service is None or not party_id:
            return []
        try:
            headers = service.list_invoices(**{("supplier_party_id" if role_key == "supplier" else "customer_party_id"): party_id}) or []
        except Exception:
            return []
        result = []
        for header in headers:
            try:
                full = service.get_invoice(header.get("id")) if hasattr(service, "get_invoice") else None
            except Exception:
                full = None
            result.append(full or dict(header))
        return result

    if "supplier" in roles:
        for doc in full_documents(purchase_service, "supplier"):
            status = doc.get("status") or "—"
            number = doc.get("document_no") or "—"
            date_text = doc.get("jalali_date") or "—"
            currency = doc.get("base_currency") or "IRT"
            discounts = (
                ("تخفیف ردیف‌های فاکتور خرید", _performance_int(doc.get("line_discount_minor"))),
                ("تخفیف کل فاکتور خرید", _performance_int(doc.get("document_discount_minor"))),
            )
            for label, amount in discounts:
                add_row(label, amount, currency, status, date_text, number,
                        "تخفیف ثبت‌شده در فاکتور خرید تأمین‌کننده {}".format(party_name), "supplier",
                        source_id=doc.get("id"), source_type="purchase_invoice")
            route_map = PERFORMANCE_ROUTE_ENDPOINTS["supplier"]
            costs = list(doc.get("transport_costs") or ())
            for cost in costs:
                amount = _performance_transport_share(cost, "supplier")
                leg = str(cost.get("leg_code") or "")
                origin, destination = route_map.get(leg, ("مبدأ ثبت‌نشده", "مقصد ثبت‌نشده"))
                if destination == "انبار مقصد":
                    destination = str(doc.get("warehouse_name_snapshot") or destination)
                detail = str(cost.get("notes") or "هزینه حمل ثبت‌شده در فاکتور خرید")
                responsibility = str(cost.get("bearer_mode") or "تأمین‌کننده")
                add_row("هزینه حمل خرید", amount, currency, status, date_text, number,
                        detail, "supplier", origin, destination, responsibility=responsibility,
                        source_id=doc.get("id"), source_type="purchase_invoice")
            # Legacy freight without route/bearer detail is not attributed to the supplier,
            # because older purchase documents defaulted that amount to the shop.
        if purchase_service is not None and hasattr(purchase_service, "list_returns"):
            try:
                returns = purchase_service.list_returns() or []
            except Exception:
                returns = []
            for item in returns:
                if str(item.get("supplier_party_id") or "") != party_id:
                    continue
                add_row("اعتبار برگشت از خرید", item.get("supplier_credit_minor"),
                        item.get("base_currency"), item.get("status"), item.get("jalali_date"),
                        item.get("document_no"), "برگشت از فاکتور خرید شماره {} — {}".format(
                            item.get("purchase_document_no_snapshot") or "—", item.get("reason") or ""),
                        "supplier", responsibility="اعتبار تأمین‌کننده",
                        source_id=item.get("id"), source_type="purchase_return")

    if "customer" in roles:
        for doc in full_documents(sales_service, "customer"):
            status = doc.get("status") or "—"
            number = doc.get("document_no") or "—"
            date_text = doc.get("jalali_date") or "—"
            currency = doc.get("base_currency") or "IRT"
            discounts = (
                ("تخفیف ردیف‌های فاکتور فروش", _performance_int(doc.get("line_discount_minor"))),
                ("تخفیف کل فاکتور فروش", _performance_int(doc.get("document_discount_minor"))),
            )
            for label, amount in discounts:
                add_row(label, amount, currency, status, date_text, number,
                        "تخفیف ثبت‌شده در فاکتور فروش مشتری {}".format(party_name), "customer",
                        source_id=doc.get("id"), source_type="sales_invoice")
            route_map = PERFORMANCE_ROUTE_ENDPOINTS["customer"]
            costs = list(doc.get("transport_costs") or ())
            for cost in costs:
                amount = _performance_transport_share(cost, "customer")
                leg = str(cost.get("leg_code") or "")
                origin, destination = route_map.get(leg, ("مبدأ ثبت‌نشده", "مقصد ثبت‌نشده"))
                if destination == "انبار مقصد":
                    destination = str(doc.get("warehouse_name_snapshot") or destination)
                detail = str(cost.get("notes") or "هزینه حمل ثبت‌شده در فاکتور فروش")
                add_row("هزینه حمل فروش", amount, currency, status, date_text, number,
                        detail, "customer", origin, destination,
                        responsibility=str(cost.get("bearer_mode") or "مشتری"),
                        source_id=doc.get("id"), source_type="sales_invoice")
        if sales_service is not None and hasattr(sales_service, "list_returns"):
            try:
                returns = sales_service.list_returns() or []
            except Exception:
                returns = []
            for item in returns:
                if str(item.get("customer_party_id") or "") != party_id:
                    continue
                add_row("اعتبار برگشت از فروش", item.get("customer_credit_minor"),
                        item.get("base_currency"), item.get("status"), item.get("jalali_date"),
                        item.get("document_no"), "برگشت از فاکتور فروش شماره {} — {}".format(
                            item.get("sales_document_no_snapshot") or "—", item.get("reason") or ""),
                        "customer", responsibility="اعتبار مشتری",
                        source_id=item.get("id"), source_type="sales_return")

    if "cargo_owner" in roles and consignment_service is not None and party_id:
        bulk_owner_loader = getattr(consignment_service, "list_owner_performance_documents", None)
        if callable(bulk_owner_loader):
            try:
                consignments = bulk_owner_loader(party_id) or []
            except Exception:
                consignments = []
        else:
            try:
                consignments = consignment_service.list(owner_party_id=party_id) or []
            except Exception:
                consignments = []
        for header in consignments:
            # The bulk loader already includes the transport-cost snapshot needed
            # by this report. Avoid get() per receipt and its unnecessary item/catalog
            # reads; retain the old adapter path for older service implementations.
            if isinstance(header.get("transport_costs"), (list, tuple)):
                doc = dict(header)
            else:
                try:
                    doc = consignment_service.get(header.get("id")) or dict(header)
                except Exception:
                    doc = dict(header)
            internal_no = doc.get("document_no") or "—"
            waybill = doc.get("waybill_reference_no") or "—"
            consignment_waybills[str(internal_no)] = waybill
            consignment_waybills_by_id[str(doc.get("id") or header.get("id") or "")] = waybill
            status = doc.get("status") or "—"
            currency = doc.get("base_currency") or default_currency_code or "IRT"
            route_map = PERFORMANCE_ROUTE_ENDPOINTS["cargo_owner"]
            for cost in (doc.get("transport_costs") or ()):
                # A cost borne by the owner but initially paid by the shop must
                # reduce the owner's payable. It is not an addition to the claim.
                actual_payer = str(cost.get("actual_payer_type") or "فروشگاه")
                if actual_payer != "فروشگاه":
                    continue
                amount = _performance_transport_share(cost, "cargo_owner")
                if amount <= 0:
                    continue
                leg = str(cost.get("leg_code") or "")
                origin, destination = route_map.get(leg, ("مبدأ ثبت‌نشده", "مقصد ثبت‌نشده"))
                if destination == "انبار مقصد":
                    destination = str(doc.get("warehouse_name_snapshot") or destination)
                notes = str(cost.get("notes") or "هزینه حمل ثبت‌شده در رسید محموله")
                add_row("هزینه حمل محموله", -amount, currency, status, doc.get("jalali_date"), internal_no,
                        "کسر از طلب صاحب بار — " + notes, "cargo_owner",
                        origin, destination, waybill,
                        responsibility="بر عهده صاحب بار؛ پرداخت اولیه توسط فروشگاه",
                        source_id=cost.get("id"), source_type="consignment_transport")

        # Itemized cash expenses paid by the shop on behalf of this owner are
        # stored in an immutable accounting sub-ledger. Include only cash-expense
        # rows here; transport-cost rows are already listed from the consignment.
        if accounting_service is not None and hasattr(accounting_service, "get_owner_cost_deduction_totals"):
            try:
                owner_cost_data = accounting_service.get_owner_cost_deduction_totals(
                    party_id, default_currency_code or "IRT") or {}
            except Exception:
                owner_cost_data = {}
            for deduction in (owner_cost_data.get("details") or ()):
                if str(deduction.get("source_type") or "") != "cash_expense":
                    continue
                raw_amount = _performance_int(deduction.get("amount_minor"))
                if raw_amount == 0:
                    continue
                is_reversal = raw_amount < 0
                consignment_no = str(deduction.get("consignment_no_snapshot") or "")
                detail_text = str(deduction.get("title_snapshot") or "هزینه مرتبط با صاحب بار")
                journal_no = str(deduction.get("journal_no") or "")
                if journal_no:
                    detail_text += " — شماره سند دفترکل {}".format(journal_no)
                # The immutable sub-ledger stores a positive amount for an
                # actual deduction and a negative amount for its reversal.
                # Reverse that sign for the party-facing balance effect.
                add_row(
                    "اصلاح/برگشت هزینه صاحب بار" if is_reversal else "هزینه پرداخت‌شده به‌جای صاحب بار",
                    -raw_amount, deduction.get("currency_code") or default_currency_code,
                    "تأییدشده", deduction.get("jalali_date"), consignment_no or journal_no,
                    detail_text, "cargo_owner", waybill=consignment_waybills.get(consignment_no, "—"),
                    responsibility=("برگشت کسر قبلی؛ افزایش طلب صاحب بار" if is_reversal
                                    else "کسر از طلب صاحب بار؛ پرداخت‌شده توسط فروشگاه"),
                    source_id=deduction.get("source_id"), source_type="cash_expense",
                )

        # Discounts on sales of this owner's consigned inventory are allocated
        # by the owner's share of each invoice line's base quantity. These are
        # sales invoices for all customers, not invoices where the owner is the customer.
        owner_sales_documents = []
        if sales_service is not None:
            bulk_discount_loader = getattr(sales_service, "list_owner_discount_documents", None)
            if callable(bulk_discount_loader):
                # One narrow SQL read returns only discounted lines which may
                # reference this owner. It avoids get_invoice() per candidate;
                # that method also loads all invoice lines and catalog metadata.
                try:
                    owner_sales_documents = bulk_discount_loader(party_id, party_name) or []
                except Exception:
                    owner_sales_documents = []
            else:
                candidate_loader = getattr(sales_service, "list_owner_discount_invoice_ids", None)
                if callable(candidate_loader):
                    # Compatibility path for older versions and test adapters.
                    try:
                        sale_invoice_ids = candidate_loader(party_id, party_name) or ()
                    except Exception:
                        sale_invoice_ids = ()
                    for invoice_id in sale_invoice_ids:
                        try:
                            full = sales_service.get_invoice(invoice_id) if hasattr(sales_service, "get_invoice") else None
                        except Exception:
                            full = None
                        if full:
                            owner_sales_documents.append(full)
                else:
                    try:
                        sale_headers = sales_service.list_invoices() or []
                    except Exception:
                        sale_headers = []
                    for header in sale_headers:
                        try:
                            full = sales_service.get_invoice(header.get("id")) if hasattr(sales_service, "get_invoice") else None
                        except Exception:
                            full = None
                        owner_sales_documents.append(full or dict(header))
        for doc in owner_sales_documents:
            if str(doc.get("status") or "") not in ("تأییدشده", "پیش‌نویس", "لغوشده"):
                continue
            invoice_no = doc.get("document_no") or "—"
            currency = doc.get("base_currency") or "IRT"
            for line in (doc.get("lines") or ()):
                allocations = list(line.get("allocations") or ())
                total_qty = Decimal("0")
                owner_allocations = []
                for allocation in allocations:
                    owner_match = str(allocation.get("owner_party_id_snapshot") or "") == party_id
                    if not owner_match and not allocation.get("owner_party_id_snapshot"):
                        owner_match = normalize_persian_display(allocation.get("owner_name_snapshot") or "") == party_name
                    try:
                        quantity = Decimal(str(allocation.get("base_quantity") or "0"))
                    except (InvalidOperation, TypeError, ValueError):
                        quantity = Decimal("0")
                    if quantity > 0:
                        total_qty += quantity
                    if owner_match and quantity > 0:
                        owner_allocations.append((allocation, quantity))
                if not owner_allocations or total_qty <= 0:
                    continue
                discount_total = (_performance_int(line.get("line_discount_minor")) +
                                  _performance_int(line.get("document_discount_allocated_minor")))
                if discount_total <= 0:
                    continue
                owner_qty = sum((qty for _allocation, qty in owner_allocations), Decimal("0"))
                owner_discount_total = _performance_round_share(discount_total, owner_qty, total_qty)
                if owner_discount_total <= 0:
                    continue
                # Group by the original receipt document so each discount row
                # points to the exact waybill/source, even when one sales line
                # consumed stock from several receipts of the same owner.
                source_groups = {}
                for allocation, quantity in owner_allocations:
                    source_doc_no = str(allocation.get("source_document_no_snapshot") or "")
                    source_key = str(allocation.get("consignment_id_snapshot") or source_doc_no)
                    group = source_groups.setdefault(source_key, {
                        "source_doc_no": source_doc_no, "consignment_id": str(allocation.get("consignment_id_snapshot") or ""),
                        "quantity": Decimal("0"), "allocations": [],
                    })
                    group["quantity"] += quantity
                    group["allocations"].append(allocation)
                grouped_items = list(source_groups.items())
                allocated_discount = 0
                for group_index, (_source_key, group) in enumerate(grouped_items):
                    source_doc_no = group.get("source_doc_no") or ""
                    if group_index == len(grouped_items) - 1:
                        group_discount = owner_discount_total - allocated_discount
                    else:
                        group_discount = _performance_round_share(
                            discount_total, group["quantity"], total_qty)
                        group_discount = min(group_discount, owner_discount_total - allocated_discount)
                    allocated_discount += group_discount
                    if group_discount <= 0:
                        continue
                    allocation = group["allocations"][0]
                    waybill = (consignment_waybills_by_id.get(group.get("consignment_id") or "")
                               or consignment_waybills.get(source_doc_no, "—"))
                    marks = sorted(set(normalize_persian_display(item.get("cargo_mark_snapshot") or "")
                                       for item in group["allocations"] if item.get("cargo_mark_snapshot")))
                    mark_text = "، ".join(marks)
                    product = normalize_persian_display(line.get("product_name_snapshot") or "کالا")
                    detail = "سهم تخفیف فروش کالای صاحب بار: {}{}{}".format(
                        product, " — علامت بار: " if mark_text else "", mark_text)
                    add_row("تخفیف فروش کالای صاحب بار", group_discount, currency, doc.get("status"),
                            doc.get("jalali_date"), invoice_no, detail, "cargo_owner",
                            waybill=waybill, responsibility="تخفیف تخصیص‌یافته به سهم فروش کالای صاحب بار")

    rows.sort(key=lambda row: (row.get("date") or "", row.get("document_no") or "", row.get("kind") or ""),
              reverse=True)
    summary = {}
    for row in rows:
        if not row.get("confirmed"):
            continue
        currency = row["currency_code"]
        summary.setdefault(currency, {"freight": 0, "discount": 0, "credit": 0, "other_expense": 0})
        amount = row["amount_minor"]
        if "هزینه حمل" in row["kind"]:
            summary[currency]["freight"] += amount
        elif "تخفیف" in row["kind"]:
            summary[currency]["discount"] += amount
        elif "اعتبار برگشت" in row["kind"]:
            summary[currency]["credit"] += amount
        else:
            summary[currency]["other_expense"] += amount
    return rows, summary


def statement_vat_minor(item, sales_service=None, purchase_service=None, consignment_service=None, cache=None):
    """Read the persisted VAT amount from the exact source document without affecting balances."""
    item = dict(item or {})
    module = str(item.get("source_module") or "")
    source_type = str(item.get("source_type") or "")
    source_id = str(item.get("source_id") or "")
    if not source_id:
        return 0
    # Do not infer the VAT source from source_module alone. Owner commission,
    # owner-cost, return and other operational journals may all use the "sales"
    # module while their source_id is NOT a sales invoice ID. Trying get_invoice()
    # for every such row caused unnecessary database work for every owner-ledger line.
    if source_type in ("sales", "receivable_invoice", "sales_invoice"):
        service, key = sales_service, ("sales", source_id)
    elif source_type in ("purchases", "payable_invoice", "purchase_invoice"):
        service, key = purchase_service, ("purchases", source_id)
    elif source_type in ("consignment", "consignment_receipt"):
        service, key = consignment_service, ("consignments", source_id)
    else:
        return 0
    if service is None:
        return 0
    cache = cache if cache is not None else {}
    if key in cache:
        return cache[key]
    try:
        getter = getattr(service, "get_invoice", None) if key[0] in ("sales", "purchases") else getattr(service, "get", None)
        document = getter(source_id) if callable(getter) else None
        document = dict(document or {})
        amount = _performance_int(document.get("vat_amount_minor"))
        if not amount:
            amount = sum(_performance_int(line.get("vat_amount_minor")) for line in document.get("lines", ()))
    except Exception:
        amount = 0
    cache[key] = max(0, amount)
    return cache[key]


def _adjustment_display_rank(item):
    """Order related details so transport is always followed by discounts."""
    kind = str((item or {}).get("kind") or "")
    if "هزینه حمل" in kind:
        return 0
    if "تخفیف" in kind:
        return 1
    if "اعتبار برگشت" in kind:
        return 2
    return 3


def _performance_quantity(value, unit):
    value = str(value or "").strip()
    unit = normalize_persian_display(unit or "").strip()
    if not value:
        return "—"
    rendered = to_persian_digits(value)
    return "{}{}".format(rendered, " {}".format(unit) if unit else "")


def performance_document_line_rows(document, source_kind, currency_code="IRT"):
    """Return readable, non-accounting detail rows for each document line."""
    rows = []
    currency = str(currency_code or document.get("base_currency") or "IRT")
    for index, line in enumerate(document.get("lines") or (), 1):
        line = dict(line or {})
        product = normalize_persian_display(line.get("product_name_snapshot") or "کالا")
        code = normalize_persian_display(line.get("product_code_snapshot") or "")
        mark = normalize_persian_display(line.get("cargo_mark") or line.get("cargo_mark_snapshot") or "")
        detail_parts = [product]
        if code:
            detail_parts.append("کد کالا {}".format(code))
        if mark:
            detail_parts.append("علامت بار {}".format(mark))
        notes = normalize_persian_display(line.get("notes") or "").strip()
        if notes:
            detail_parts.append("توضیح {}".format(notes))

        if source_kind == "consignment":
            quantity = _performance_quantity(
                line.get("delivered_quantity"), line.get("delivery_unit_name_snapshot"),
            )
            if line.get("net_weight_kg") not in (None, ""):
                detail_parts.append("وزن خالص {} کیلوگرم".format(to_persian_digits(line.get("net_weight_kg"))))
            amount_text = "—"
            row_kind = "قلم محموله"
        elif source_kind == "purchase_invoice":
            quantity_value = line.get("purchase_weight_value_snapshot") or line.get("purchase_quantity")
            quantity_unit = (line.get("purchase_weight_unit_name_snapshot")
                             or line.get("purchase_unit_name_snapshot"))
            quantity = _performance_quantity(quantity_value, quantity_unit)
            net_amount = line.get("net_tax_basis_minor")
            if net_amount in (None, ""):
                net_amount = max(0, _performance_int(line.get("gross_minor"))
                                 - _performance_int(line.get("line_discount_minor"))
                                 - _performance_int(line.get("document_discount_allocated_minor")))
            amount_text = rtl_money_text(format_decimal_persian(_performance_int(net_amount)),
                                         CURRENCY_TITLES.get(currency, currency))
            row_kind = "قلم فاکتور خرید"
        else:
            quantity_value = line.get("sale_weight_value_snapshot") or line.get("sale_quantity")
            quantity_unit = line.get("sale_weight_unit_name_snapshot") or line.get("sale_unit_name_snapshot")
            quantity = _performance_quantity(quantity_value, quantity_unit)
            net_amount = line.get("net_tax_basis_minor")
            if net_amount in (None, ""):
                net_amount = max(0, _performance_int(line.get("gross_minor"))
                                 - _performance_int(line.get("line_discount_minor"))
                                 - _performance_int(line.get("document_discount_allocated_minor")))
            amount_text = rtl_money_text(format_decimal_persian(_performance_int(net_amount)),
                                         CURRENCY_TITLES.get(currency, currency))
            row_kind = "قلم فاکتور فروش"

        rows.append({
            "line_no": index,
            "kind": row_kind,
            "detail": " | ".join(detail_parts),
            "quantity": quantity,
            "amount": amount_text,
        })
    return rows


def side_label(net_debit):
    """وضعیت مانده را با لحن انتخاب‌شده و بدون عبارت‌های مبهم نمایش می‌دهد."""
    if net_debit > 0:
        return translate_caption("طرف حساب به ما بدهکار است")
    if net_debit < 0:
        return translate_caption("ما به طرف حساب بدهکاریم")
    return translate_caption("حساب تسویه است")


def newest_first_statement_rows(rows):
    """Reverse an oldest-first ledger result for newest-first screen/print display.

    The accounting service calculates running balances in chronological order;
    reversing only the ready-to-display rows keeps each row's historical balance
    correct while presenting the newest document first.
    """
    return list(reversed(list(rows or ())))


def parse_jalali_date(text):
    """تاریخ شمسی تایپ‌شده (با هر نوع رقم) را به date میلادی تبدیل می‌کند؛ خالی یعنی None."""
    value = to_standard_digits(str(text or "")).strip().replace("-", "/").replace(".", "/")
    if not value:
        return None
    parts = value.split("/")
    if len(parts) != 3 or not all(item.isdigit() for item in parts):
        raise ValueError("تاریخ را به شکل سال/ماه/روز و شمسی وارد کنید؛ مانند ۱۴۰۵/۰۸/۱۰.")
    return jalali_to_gregorian(int(parts[0]), int(parts[1]), int(parts[2]))


def _party_statement_adjustments_html(items, summary, closing_balance, currency_title, default_currency_code="IRT"):
    """Render cost/discount detail and final balance as printable, colored sections."""
    def esc(value):
        return html.escape(normalize_persian_display(str(value or "—")), quote=True)

    currency_codes = sorted(summary or {})
    if not currency_codes:
        currency_codes = [str(default_currency_code or "IRT")]
    currency_labels = {
        code: CURRENCY_TITLES.get(code, code) for code in currency_codes
    }

    summary_specs = (
        ("اثر هزینه حمل بر مانده", "freight", "freight"),
        ("جمع تخفیف‌ها", "discount", "discount"),
        ("جمع اعتبار برگشت", "credit", "credit"),
        ("سایر هزینه‌های مرتبط", "other_expense", "other"),
    )
    summary_cards = []
    for code in currency_codes:
        values = (summary or {}).get(code, {})
        for caption, key, tone in summary_specs:
            amount = int(values.get(key, 0) or 0)
            amount_text = rtl_money_text(format_decimal_persian(amount), currency_labels[code])
            summary_cards.append(
                '<div class="party-adjustment-card {}"><div class="party-adjustment-caption">{}</div>'
                '<div class="party-adjustment-value"><bdi dir="rtl">{}</bdi></div>'
                '<div class="party-adjustment-currency">{}</div></div>'.format(
                    tone, esc(caption), esc(amount_text), esc(currency_labels[code]),
                )
            )

    table_rows = []
    for item in items or ():
        kind = str(item.get("kind") or "")
        if "هزینه حمل" in kind:
            tone = "freight"
        elif "تخفیف" in kind:
            tone = "discount"
        elif "اعتبار برگشت" in kind:
            tone = "credit"
        else:
            tone = "other"
        status = str(item.get("status") or "—")
        confirmed = bool(item.get("confirmed"))
        status_tone = "confirmed" if confirmed else ("cancelled" if "لغو" in status or "باطل" in status else "draft")
        currency = str(item.get("currency_code") or "IRT")
        amount = int(item.get("amount_minor") or 0)
        amount_text = rtl_money_text(
            format_decimal_persian(amount), CURRENCY_TITLES.get(currency, currency),
        )
        origin = str(item.get("route_from") or "").strip()
        destination = str(item.get("route_to") or "").strip()
        route = "{} تا {}".format(origin, destination) if origin or destination else "—"
        detail = str(item.get("detail") or "—")
        responsibility = str(item.get("responsibility") or "—")
        detail_html = "{}<small>مسئولیت: {}</small>".format(esc(detail), esc(responsibility))
        if origin or destination:
            detail_html += "<small>مبدأ: {} | مقصد: {}</small>".format(esc(origin or "—"), esc(destination or "—"))
        table_rows.append(
            '<tr class="adjustment-row {tone}"><td>{date}</td><td>{kind}</td>'
            '<td><bdi dir="ltr">{document}</bdi></td><td><bdi dir="ltr">{waybill}</bdi></td>'
            '<td>{route}</td><td>{detail}</td><td class="amount"><bdi dir="rtl">{amount}</bdi></td>'
            '<td><span class="status-pill {status_tone}">{status}</span></td></tr>'.format(
                tone=tone, date=esc(item.get("date")), kind=esc(kind),
                document=esc(item.get("document_no")), waybill=esc(item.get("waybill_reference_no")),
                route=esc(route), detail=detail_html, amount=esc(amount_text),
                status_tone=status_tone, status=esc(status),
            )
        )
    if not table_rows:
        table_rows.append('<tr><td class="party-adjustment-empty" colspan="8">هزینه، تخفیف یا اعتبار مرتبطی در این دوره ثبت نشده است.</td></tr>')

    closing = int(closing_balance or 0)
    if closing > 0:
        final_caption, final_tone = side_label(closing), "debit"
    elif closing < 0:
        final_caption, final_tone = side_label(closing), "credit"
    else:
        final_caption, final_tone = side_label(0), "settled"
    final_text = rtl_money_text(format_decimal_persian(closing), currency_title)

    styles = """
    <style>
      .party-adjustments-section{-webkit-print-color-adjust:exact;print-color-adjust:exact;color-adjust:exact;margin-top:9px;border:1px solid %%BORDER%%;border-radius:5px;overflow:hidden;background:#fff;direction:rtl}
      .party-adjustments-section h2{margin:0;padding:7px 10px;background:%%NAVY%%;color:#fff;font-size:10pt;text-align:right}
      .party-adjustment-summary{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px;padding:8px;background:#f5f7fa}
      .party-adjustment-card{-webkit-print-color-adjust:exact;print-color-adjust:exact;color-adjust:exact;border:1px solid %%BORDER%%;border-right:4px solid %%ACCENT%%;border-radius:4px;padding:6px 8px;background:#fff;min-width:0;break-inside:avoid}
      .party-adjustment-card.freight{border-right-color:#4A83B8;background:#EAF2FA}
      .party-adjustment-card.discount{border-right-color:#D39B23;background:#FFF5DA}
      .party-adjustment-card.credit{border-right-color:#3B9860;background:#EAF5ED}
      .party-adjustment-card.other{border-right-color:#C66B4B;background:#FCEFEA}
      .party-adjustment-caption{font-weight:bold;font-size:7.3pt;color:%%NAVY%%}
      .party-adjustment-value{font-size:9pt;font-weight:bold;margin-top:3px;color:#172B45;overflow-wrap:anywhere}
      .party-adjustment-currency{font-size:6.5pt;color:%%MUTED%%;margin-top:1px}
      .party-adjustments-table{-webkit-print-color-adjust:exact;print-color-adjust:exact;color-adjust:exact;width:100%;border-collapse:collapse;table-layout:fixed;font-size:6.6pt}
      .party-adjustments-table th{background:#E9EEF5;color:%%NAVY%%;padding:5px 4px;border:1px solid %%BORDER%%;text-align:right}
      .party-adjustments-table td{padding:4px;border:1px solid %%BORDER%%;vertical-align:top;text-align:right;overflow-wrap:anywhere}
      .party-adjustments-table .adjustment-row.freight td{background:#F0F5FB}
      .party-adjustments-table .adjustment-row.discount td{background:#FFFAEC}
      .party-adjustments-table .adjustment-row.credit td{background:#EFF8F1}
      .party-adjustments-table .adjustment-row.other td{background:#FFF4F0}
      .party-adjustments-table td small{display:block;color:#58677A;font-size:6pt;margin-top:2px}
      .party-adjustments-table td.amount{font-weight:bold;white-space:normal}
      .status-pill{display:inline-block;border-radius:10px;padding:2px 5px;font-size:6pt;white-space:nowrap}
      .status-pill.confirmed{background:#D8F0DF;color:#1D6337}
      .status-pill.cancelled{background:#F7DDE2;color:#8A2838}
      .status-pill.draft{background:#FFF0C6;color:#7A5300}
      .party-adjustment-empty{text-align:center!important;padding:12px!important;color:%%MUTED%%}
      .party-adjustments-note{padding:5px 9px;color:%%MUTED%%;font-size:6.5pt;border-top:1px solid %%BORDER%%}
      .party-final-balance{-webkit-print-color-adjust:exact;print-color-adjust:exact;color-adjust:exact;margin-top:9px;padding:10px 14px;border:2px solid %%ACCENT%%;border-radius:5px;background:#E7F4F1;display:flex;justify-content:space-between;align-items:center;direction:rtl;break-inside:avoid;page-break-inside:avoid}
      .party-final-balance.debit{background:#FFF0E8;border-color:#C66B4B}
      .party-final-balance.credit{background:#EAF2FA;border-color:#4A83B8}
      .party-final-balance.settled{background:#EAF5ED;border-color:#3B9860}
      .party-final-balance .caption{font-size:10pt;font-weight:bold;color:%%NAVY%%}
      .party-final-balance .value{font-size:13pt;font-weight:bold;color:%%NAVY%%}
      @media print{
        .party-adjustments-section{overflow:visible!important;break-inside:auto!important;page-break-inside:auto!important}
        .party-adjustments-section h2{break-after:avoid!important;page-break-after:avoid!important}
        .party-adjustments-table{font-size:6.4pt!important}
        .party-adjustments-table thead{display:table-header-group}
        .party-adjustments-table tr{break-inside:avoid!important;page-break-inside:avoid!important}
        .party-adjustment-summary{break-inside:avoid!important;page-break-inside:avoid!important}
      }
    </style>
    """
    for token, value in {
        "%%BORDER%%": "#D6DEE8", "%%NAVY%%": "#1F3654",
        "%%ACCENT%%": "#168C87", "%%MUTED%%": "#64748B",
    }.items():
        styles = styles.replace(token, value)

    summary_html = "".join(summary_cards)
    table_html = (
        '<section class="party-adjustments-section"><h2>هزینه‌ها، پرداختی‌های مرتبط و تخفیف‌ها</h2>'
        '<div class="party-adjustment-summary">{}</div>'
        '<table class="party-adjustments-table"><thead><tr>'
        '<th style="width:7%">تاریخ</th><th style="width:10%">نوع مورد</th>'
        '<th style="width:12%">شماره فاکتور / سند</th><th style="width:10%">شماره بارنامه</th>'
        '<th style="width:12%">مسیر حمل</th><th style="width:27%">شرح و مسئولیت</th>'
        '<th style="width:13%">مبلغ</th><th style="width:9%">وضعیت</th>'
        '</tr></thead><tbody>{}</tbody></table>'
        '<div class="party-adjustments-note">در جمع‌بندی، فقط اسناد تأییدشده محاسبه شده‌اند؛ پیش‌نویس‌ها و اسناد لغوشده صرفاً برای اطلاع و پیگیری نمایش داده می‌شوند.</div>'
        '</section>'
    ).format(summary_html, "".join(table_rows))
    final_html = (
        '<section class="party-final-balance {tone}"><div class="caption">{caption}</div>'
        '<div class="value"><bdi dir="rtl">{amount}</bdi></div></section>'
    ).format(tone=final_tone, caption=esc(final_caption), amount=esc(final_text))
    return styles + table_html + final_html


class PartyLedgerFrame(object):
    def __init__(self, parent, kind, party_service, accounting_service, financial_setup_service,
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی", on_close=None,
                 sales_service=None, purchase_service=None, consignment_service=None,
                 accounting_sync_service=None, current_user_id=None):
        self.kind = LEDGER_KINDS[kind]
        self.sales_service = sales_service
        self.purchase_service = purchase_service
        self.consignment_service = consignment_service
        self.accounting_sync_service = accounting_sync_service
        self.current_user_id = str(current_user_id or "system")
        self.party_service = party_service
        self.accounting_service = accounting_service
        self.financial_setup_service = financial_setup_service
        vat_enabled_getter = getattr(financial_setup_service, "get_vat_enabled", None)
        self.vat_enabled = bool(vat_enabled_getter()) if callable(vat_enabled_getter) else True
        self.statement_columns = tuple(
            column for column in STATEMENT_COLUMNS
            if self.vat_enabled or column[0] != "vat"
        )
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_close = on_close
        self.root = parent.winfo_toplevel()
        settings = financial_setup_service.get_settings() or {}
        self.currency_code = str(settings.get("base_currency") or "IRT")
        self.currency_title = CURRENCY_TITLES.get(self.currency_code, "تومان") or "تومان"
        self.parties = []
        self.statement_rows = []
        self.selected_party = None
        self._statement_render_generation = 0
        self._statement_render_job = None
        self._statement_render_state = None
        self._statement_load_generation = 0
        self._statement_load_lock = threading.Lock()
        self._statement_poll_job = None
        # Defer print generation until the asynchronous ledger load is complete.
        self._pending_statement_print = None
        self._party_search_after_id = None
        # Any detached detail/report windows belong to this page. The main
        # window replaces page frames during menu navigation, but a Toplevel
        # mastered directly by the app root can otherwise remain above the new
        # page and make it appear as though navigation opened behind it.
        self._owned_toplevels = set()
        self._disposed = False

        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)

        # The complete report is one vertically scrollable page. This keeps
        # the selected-person ledger below the party register reachable on
        # compact Windows displays instead of splitting the viewport between
        # two competing expanding sections.
        self.page_scroll_host = tk.Frame(self.frame, bg=self.colors["background"])
        self.page_scroll_host.pack(fill="both", expand=True)
        self.page_canvas = tk.Canvas(
            self.page_scroll_host, bg=self.colors["background"],
            highlightthickness=0, borderwidth=0, yscrollincrement=24,
        )
        self.page_scrollbar = ttk.Scrollbar(
            self.page_scroll_host, orient="vertical", command=self.page_canvas.yview,
        )
        self.page_canvas.configure(yscrollcommand=self.page_scrollbar.set)
        self.page_canvas.pack(side="left", fill="both", expand=True)
        self.page_scrollbar.pack(side="right", fill="y")
        self.page_content = tk.Frame(self.page_canvas, bg=self.colors["background"])
        self._page_canvas_window = self.page_canvas.create_window(
            (0, 0), window=self.page_content, anchor="nw",
        )
        self.page_content.bind(
            "<Configure>",
            lambda _event: self.page_canvas.configure(
                scrollregion=self.page_canvas.bbox("all")
            ),
            add="+",
        )
        self.page_canvas.bind(
            "<Configure>",
            lambda event: self.page_canvas.itemconfigure(
                self._page_canvas_window, width=event.width
            ),
            add="+",
        )
        bind_mousewheel_scrolling(
            self.page_canvas, scope_widget=self.page_content, axis="y",
        )

        build_kodkhoda_header(self.page_content, self.kind["page"], font_family, theme_name, height=72)
        self._build_filters()
        self._build_summary()
        body = tk.Frame(self.page_content, bg=self.colors["background"])
        body.pack(fill="both", expand=True, padx=8, pady=(2, 4))
        top_host = tk.Frame(body, bg=self.colors["background"])
        top_host.pack(fill="both", expand=True)
        bottom_host = tk.Frame(body, bg=self.colors["background"])
        bottom_host.pack(fill="both", expand=True, pady=(6, 0))
        top = build_kodkhoda_section(top_host, self.kind["list_title"], font_family, theme_name, padx=1, pady=2)
        bottom = build_kodkhoda_section(bottom_host, "گردش حساب شخص انتخاب‌شده", font_family, theme_name,
                                        padx=1, pady=2)
        top.pack_configure(fill="both", expand=True)
        bottom.pack_configure(fill="both", expand=True)
        self.party_tree = self._table(
            top.content, PARTY_COLUMNS, "LedgerParties",
            right_to_left_order=True, swap_name_number=True,
        )
        self.party_tree.bind("<<TreeviewSelect>>", lambda _e: self._on_party_selected())
        self.party_tree.bind("<Double-1>", lambda _e: self.open_performance())
        self._build_statement_context(bottom.content)
        # Tk Treeview lays displaycolumns from left to right. For this statement,
        # the last column in the previous layout must become the first column at
        # the Persian reading edge (right side), so pass the logical key order
        # directly rather than reversing it.
        self.statement_tree = self._table(
            bottom.content, self.statement_columns, "LedgerStatement", right_to_left_order=True,
        )
        self.statement_tree.bind("<Double-1>", self._open_statement_line_detail)
        self.status_var = tk.StringVar(value="")
        tk.Label(self.page_content, textvariable=self.status_var, font=(font_family, 8), anchor="e",
                 bg=self.colors["background"], fg=self.colors["muted"]).pack(fill="x", padx=10, pady=(0, 2))
        tk.Label(self.page_content, text=FOOTER_TEXT + " | مانده‌ها از اسناد قطعی دفترکل محاسبه می‌شود.",
                 font=(font_family, 8), anchor="e", bg=self.colors["background"],
                 fg=self.colors["muted"]).pack(fill="x", padx=10, pady=(0, 4))
        self.reload()

    def _track_owned_toplevel(self, window):
        """Track popup windows so leaving this ledger page closes them too."""
        if window is None:
            return None
        if not hasattr(self, "_owned_toplevels"):
            self._owned_toplevels = set()
        self._owned_toplevels.add(window)
        try:
            window.bind(
                "<Destroy>",
                lambda event, target=window: self._owned_toplevels.discard(target)
                if getattr(event, "widget", None) is target else None,
                add="+",
            )
        except (tk.TclError, AttributeError):
            pass
        return window

    def dispose(self):
        """Cancel page-owned callbacks and close detached windows on navigation."""
        if getattr(self, "_disposed", False):
            return
        self._disposed = True
        # Invalidate any result currently being prepared by a background loader
        # and prevent a stale completion from reopening a print preview.
        self._statement_load_generation = getattr(self, "_statement_load_generation", 0) + 1
        self._statement_render_generation = getattr(self, "_statement_render_generation", 0) + 1
        self._pending_statement_print = None
        for attr in ("_party_search_after_id", "_statement_poll_job", "_statement_render_job"):
            job = getattr(self, attr, None)
            if job:
                try:
                    self.root.after_cancel(job)
                except (tk.TclError, RuntimeError, AttributeError):
                    pass
                setattr(self, attr, None)
        for window in list(getattr(self, "_owned_toplevels", ())):
            try:
                if window.winfo_exists():
                    window.destroy()
            except (tk.TclError, RuntimeError, AttributeError):
                pass
        try:
            self._owned_toplevels.clear()
        except AttributeError:
            pass

    # ----- ساخت صفحه -----
    def _build_filters(self):
        section = build_kodkhoda_section(
            self.page_content, "جست‌وجو و تعیین دوره صورتحساب", self.font_family, self.theme_name,
            padx=8, pady=2,
        )
        bar = section.content
        for column in range(10):
            bar.grid_columnconfigure(column, weight=1 if column in (0, 2, 4, 6, 8) else 0)
        self.search_var = tk.StringVar()
        self.only_balance_var = tk.BooleanVar(value=False)
        self.from_var = tk.StringVar()
        self.to_var = tk.StringVar()

        def field(caption, variable, width, label_col, entry_col, span=1):
            build_rtl_field_caption(bar, caption, self.font_family, 8, self.colors["surface"],
                                    self.colors["text"], bold=True).grid(
                row=0, column=label_col, sticky="e", padx=4, pady=(2, 1))
            entry = ttk.Entry(bar, textvariable=variable, width=width, justify="right",
                              font=(self.font_family, 9))
            entry.grid(row=1, column=entry_col, columnspan=span, sticky="ew", padx=4, pady=(1, 4), ipady=3)
            return entry

        search = field("جست‌وجوی " + self.kind["party_label"], self.search_var, 24, 9, 6, 4)
        build_rtl_field_caption(bar, "از تاریخ شمسی", self.font_family, 8, self.colors["surface"],
                                self.colors["text"], bold=True).grid(
            row=0, column=5, sticky="e", padx=4, pady=(2, 1))
        self.from_date_holder = build_jalali_date_input(
            bar, self.from_var, self.font_family, self.theme_name,
            width=11, clearable=True, bg=self.colors["surface"],
        )
        self.from_date_holder.grid(row=1, column=4, columnspan=2, sticky="ew", padx=4, pady=(1, 4))
        self.from_entry = self.from_date_holder.entry

        build_rtl_field_caption(bar, "تا تاریخ شمسی", self.font_family, 8, self.colors["surface"],
                                self.colors["text"], bold=True).grid(
            row=0, column=3, sticky="e", padx=4, pady=(2, 1))
        self.to_date_holder = build_jalali_date_input(
            bar, self.to_var, self.font_family, self.theme_name,
            width=11, clearable=True, bg=self.colors["surface"],
        )
        self.to_date_holder.grid(row=1, column=2, columnspan=2, sticky="ew", padx=4, pady=(1, 4))
        self.to_entry = self.to_date_holder.entry

        # Live, debounced search: typing a party name immediately narrows the
        # statement register without requiring an extra button click.
        self.search_var.trace_add("write", self._schedule_party_search_refresh)
        search.bind("<Return>", lambda _e: self.apply_filters())
        self.from_entry.bind("<Return>", lambda _e: self.apply_statement_filters())
        self.to_entry.bind("<Return>", lambda _e: self.apply_statement_filters())
        self.from_entry.bind("<FocusOut>", lambda _e: self.apply_statement_filters())
        self.to_entry.bind("<FocusOut>", lambda _e: self.apply_statement_filters())
        self.from_entry.bind("<<DateSelected>>", lambda _e: self.apply_statement_filters())
        self.to_entry.bind("<<DateSelected>>", lambda _e: self.apply_statement_filters())

        balance_only_row, _balance_only_check, _balance_only_label = build_rtl_checkbox(
            bar, "فقط دارای مانده", self.only_balance_var, self.font_family,
            bg=self.colors["surface"], fg=self.colors["text"],
            selectcolor=self.colors["surface"], command=self.reload, font_size=8,
        )
        balance_only_row.grid(row=0, column=0, rowspan=2, sticky="e", padx=5, pady=4)
        actions = tk.Frame(bar, bg=self.colors["surface"])
        actions.grid(row=2, column=0, columnspan=10, sticky="e", padx=4, pady=(2, 3))
        build_rtl_caption_button(actions, "جست‌وجو / اعمال فیلتر", self.apply_filters, self.font_family, 9,
                                 bg=self.colors["accent"]).pack(side="right", padx=(0, 6))
        # Synchronization is explicit on the cargo-owner account page so opening
        # a read-only report never kicks off a long write-heavy full-document scan.
        context = getattr(self.root, "_rasme_financial_context", {}) or {}
        current_permissions = set(context.get("permissions") or ())
        if (self.kind.get("page") == "حساب صاحبان بار"
                and current_permissions.intersection({"sales.post", "accounting.create", "accounting.post"})):
            build_rtl_caption_button(
                actions, "همگام‌سازی اسناد صاحب بار", self._sync_and_reload_operational_ledger,
                self.font_family, 9, bg=self.colors["accent"],
            ).pack(side="right", padx=(0, 6))
        self.print_button = build_rtl_caption_button(
            actions, "چاپ / ذخیره PDF صورتحساب", self.print_statement_pdf,
            self.font_family, 9, bg=self.colors["accent"],
        )
        self.print_button.pack(side="right", padx=(0, 6))
        build_rtl_caption_button(actions, "مشاهده صورتحساب", self._open_party_statement_detail,
                                 self.font_family, 9, bg=self.colors["accent"]).pack(side="right", padx=(0, 6))
        # Customer ranking/detail reports were removed from the Reports area by
        # request. Keep the person-performance report for supplier and cargo-owner
        # ledgers because it is used to inspect purchase and consignment settlements.
        self.performance_button = None
        if self.kind.get("role") != "customer":
            self.performance_button = build_rtl_caption_button(
                actions, "گزارش عملکرد شخص", self.open_performance,
                self.font_family, 9, bg=self.colors["accent"],
            )
            self.performance_button.pack(side="right", padx=(0, 6))
        build_rtl_caption_button(actions, "Excel", self.export_excel,
                                 self.font_family, 9, bg=self.colors["accent"]).pack(side="right", padx=(0, 6))
        if self.on_close is not None:
            build_rtl_caption_button(actions, "بازگشت", self.on_close, self.font_family, 9,
                                     bg="#6B7280", hover_bg="#7B8492", active_bg="#4B5563").pack(side="left")

    def _build_summary(self):
        """Build the party-balance overview as clear RTL cards, matching purchase/sales."""
        strip = tk.Frame(
            self.page_content, bg=self.colors["surface"],
            highlightthickness=1, highlightbackground=self.colors["border"],
        )
        strip.pack(fill="x", padx=8, pady=(2, 4))
        self.debit_total_var = tk.StringVar(value="—")
        self.credit_total_var = tk.StringVar(value="—")
        self.count_var = tk.StringVar(value="—")
        self.party_summary_cards = {}

        specs = (
            ("count", "تعداد اشخاص", self.count_var, False),
            ("debit", "جمع مانده‌های بدهکار", self.debit_total_var, True),
            ("credit", "جمع مانده‌های بستانکار", self.credit_total_var, True),
        )
        cards_host = tk.Frame(strip, bg=self.colors["surface"])
        cards_host.pack(fill="x", padx=4, pady=4)
        for index, (key, caption, variable, has_currency) in enumerate(specs):
            column = len(specs) - 1 - index  # right-to-left visual order
            card = tk.Frame(
                cards_host, bg=self.colors["surface"],
                highlightthickness=1, highlightbackground=self.colors["border"],
                padx=8, pady=6,
            )
            card.grid(row=0, column=column, sticky="nsew", padx=3, pady=2)
            cards_host.grid_columnconfigure(column, weight=1, uniform="party-balance-summary")
            tk.Label(
                card, text=caption, font=(self.font_family, 9, "bold"),
                bg=self.colors["surface"], fg=self.colors["navy"],
                anchor="e", justify="right",
            ).pack(fill="x", pady=(0, 4))

            value_row = tk.Frame(card, bg=self.colors["surface"])
            value_row.pack(fill="x", anchor="e")
            amount_label = tk.Label(
                value_row, textvariable=variable,
                font=(self.font_family, 10, "bold"), anchor="e", justify="right",
                bg=self.colors["surface"], fg=self.colors["text"],
            )
            amount_label.pack(side="right")
            currency_label = None
            if has_currency:
                # Keep currency separate from digits: this preserves the intended
                # number-then-unit order in classic Tk on Windows and under RTL.
                currency_label = tk.Label(
                    value_row, text=self.currency_title,
                    font=(self.font_family, 8), anchor="e", justify="right",
                    bg=self.colors["surface"], fg=self.colors["text"],
                )
                currency_label.pack(side="right", padx=(4, 0))
            self.party_summary_cards[key] = {
                "frame": card, "caption": caption, "value_var": variable,
                "value_label": amount_label, "currency_label": currency_label,
            }

    def _build_statement_context(self, parent):
        """Show the selected party and statement filters in separated RTL cards."""
        panel = tk.Frame(parent, bg=self.colors["surface"],
                         highlightthickness=1, highlightbackground=self.colors["border"])
        panel.pack(fill="x", padx=2, pady=(1, 5))
        self.context_vars = {key: tk.StringVar(value="—") for key in (
            "name", "role", "number", "mobile", "from", "to",
            "opening", "debit", "credit", "closing",
        )}
        # Screen output for financial totals uses independent number and unit
        # widgets. A mixed Persian/numeric string can be visually reordered by
        # Tk on older Windows versions even when its logical order is correct.
        self.context_amount_vars = {}
        groups = (
            ("مشخصات طرف حساب", (("name", "نام"), ("role", "نوع طرف حساب"),
                                  ("number", "شماره شخص"), ("mobile", "موبایل"))),
            ("دوره صورتحساب", (("from", "از تاریخ"), ("to", "تا تاریخ"))),
        )
        groups_host = tk.Frame(panel, bg=self.colors["surface"])
        groups_host.pack(fill="x", padx=4, pady=(4, 2))
        for group_index, (group_title, fields) in enumerate(groups):
            group = tk.LabelFrame(
                groups_host, text=group_title, labelanchor="ne", font=(self.font_family, 8, "bold"),
                bg=self.colors["surface"], fg=self.colors["navy"],
                highlightthickness=1, highlightbackground=self.colors["border"],
                bd=0, padx=4, pady=3,
            )
            group.pack(side="right", fill="both", expand=True, padx=4, pady=3)
            for column, (key, caption) in enumerate(fields):
                cell = tk.Frame(group, bg=self.colors["surface"])
                cell.grid(row=0, column=column, sticky="nsew", padx=4, pady=2)
                build_rtl_field_caption(cell, caption, self.font_family, 7,
                                        self.colors["surface"], self.colors["muted"], bold=False).pack(anchor="e")
                tk.Label(cell, textvariable=self.context_vars[key],
                         font=(self.font_family, 8, "bold"), bg=self.colors["surface"],
                         fg=self.colors["text"], anchor="e", justify="right",
                         wraplength=210).pack(anchor="e", fill="x", pady=(1, 0))
                group.grid_columnconfigure(column, weight=1)

        # Match the visual language of the purchase/sales summary: each financial
        # metric receives its own bordered card, and amount/currency are separate
        # labels so classic Tk's RTL handling cannot move "تومان" to the wrong side.
        financial_group = tk.LabelFrame(
            panel, text="خلاصه مالی دوره", labelanchor="ne", font=(self.font_family, 8, "bold"),
            bg=self.colors["surface"], fg=self.colors["navy"],
            highlightthickness=1, highlightbackground=self.colors["border"],
            bd=0, padx=4, pady=3,
        )
        financial_group.pack(fill="x", padx=8, pady=(2, 5))
        financial_cards_host = tk.Frame(financial_group, bg=self.colors["surface"])
        financial_cards_host.pack(fill="x", padx=2, pady=2)
        self.statement_financial_cards = {}
        financial_specs = (
            ("opening", "مانده ابتدای دوره"),
            ("debit", "جمع بدهکار"),
            ("credit", "جمع بستانکار"),
            ("closing", "مانده پایان دوره"),
        )
        for index, (key, caption) in enumerate(financial_specs):
            card = tk.Frame(
                financial_cards_host, bg=self.colors["surface"],
                highlightthickness=1, highlightbackground=self.colors["border"],
                padx=7, pady=5,
            )
            card.grid(row=0, column=len(financial_specs) - 1 - index,
                      sticky="nsew", padx=3, pady=2)
            financial_cards_host.grid_columnconfigure(len(financial_specs) - 1 - index,
                                                       weight=1, uniform="statement-financial-card")
            title_label = tk.Label(
                card, text=caption, font=(self.font_family, 8, "bold"),
                bg=self.colors["surface"], fg=self.colors["navy"], anchor="e", justify="right",
            )
            title_label.pack(fill="x", pady=(0, 4))
            amount_row = tk.Frame(card, bg=self.colors["surface"])
            amount_row.pack(fill="x", anchor="e")
            amount_var = tk.StringVar(value="—")
            self.context_amount_vars[key] = amount_var
            amount_label = tk.Label(
                amount_row, textvariable=amount_var,
                font=(self.font_family, 9, "bold"), bg=self.colors["surface"],
                fg=self.colors["text"], anchor="e",
            )
            amount_label.pack(side="right")
            unit_label = tk.Label(
                amount_row, text=self.currency_title,
                font=(self.font_family, 8), bg=self.colors["surface"],
                fg=self.colors["text"], anchor="e",
            )
            unit_label.pack(side="right", padx=(4, 0))
            self.statement_financial_cards[key] = {
                "frame": card, "title": title_label, "amount": amount_label,
                "amount_var": amount_var, "currency": unit_label,
            }

        self.owner_settlement_group = tk.LabelFrame(
            panel, text="خلاصه صاف کردن حساب با صاحب جنس", labelanchor="ne",
            font=(self.font_family, 8, "bold"), bg=self.colors["surface"],
            fg=self.colors["navy"], highlightthickness=1,
            highlightbackground=self.colors["border"], bd=0, padx=4, pady=3,
        )
        self.owner_settlement_vars = {key: tk.StringVar(value="—") for key in (
            "opening", "gross_share", "cost_deductions", "prior_payments",
            "other_adjustments", "final_payable",
        )}
        owner_fields = (
            ("opening", "مانده ابتدای دوره"),
            ("gross_share", "سهم ناخالص صاحب بار"),
            ("cost_deductions", "کسر هزینه‌های پرداخت‌شده توسط فروشگاه"),
            ("prior_payments", "کسر پرداخت‌های قبلی"),
            ("other_adjustments", "سایر تعدیلات حساب"),
            ("final_payable", "طلب خالص نهایی قابل پرداخت"),
        )
        for index, (key, caption) in enumerate(owner_fields):
            cell = tk.Frame(self.owner_settlement_group, bg=self.colors["surface"])
            cell.grid(row=index // 3, column=index % 3, sticky="nsew", padx=5, pady=3)
            build_rtl_field_caption(cell, caption, self.font_family, 7,
                                    self.colors["surface"], self.colors["muted"],
                                    bold=(key == "final_payable")).pack(anchor="e")
            tk.Label(cell, textvariable=self.owner_settlement_vars[key],
                     font=(self.font_family, 9, "bold"), bg=self.colors["surface"],
                     fg=self.colors["accent"] if key == "final_payable" else self.colors["text"],
                     anchor="e", justify="right", wraplength=230).pack(anchor="e", fill="x")
            self.owner_settlement_group.grid_columnconfigure(index % 3, weight=1)
        self.owner_settlement_summary = None
        self.context_panel = panel
        self._update_statement_context()

    @staticmethod
    def _shown_statement_date(value, default):
        value = str(value or "").strip()
        if not value:
            return default
        try:
            parsed = parse_jalali_date(value)
            return format_jalali(parsed, persian_digits=True) if parsed else default
        except ValueError:
            return normalize_persian_display(value)

    def _statement_context_fields(self):
        party = self.selected_party or {}
        summary = getattr(self, "statement_summary", {}) or {}
        return [
            ("نام طرف حساب", rtl_isolated_text_run(party.get("display_name") or "—")),
            ("نوع طرف حساب", self.kind["party_label"]),
            ("شماره شخص", rtl_isolated_text_run(str(party.get("party_number") or "—"))),
            ("موبایل", rtl_isolated_text_run(party.get("mobile") or "—")),
            ("از تاریخ", rtl_isolated_text_run(self._shown_statement_date(self.from_var.get(), "از ابتدا"))),
            ("تا تاریخ", rtl_isolated_text_run(self._shown_statement_date(self.to_var.get(), "تا امروز"))),
            ("واحد پول", self.currency_title),
            ("مانده ابتدای دوره", rtl_money_text(self._money(summary.get("opening", 0)), self.currency_title)),
            ("جمع بدهکار", rtl_money_text(self._money(summary.get("debit", 0)), self.currency_title)),
            ("جمع بستانکار", rtl_money_text(self._money(summary.get("credit", 0)), self.currency_title)),
            ("مانده نهایی", rtl_money_text(self._money(summary.get("closing", 0)), self.currency_title)),
        ]

    def _owner_settlement_context_fields(self):
        summary = getattr(self, "owner_settlement_summary", None)
        if not summary:
            return []
        final_caption = ("طلب خالص نهایی قابل پرداخت" if int(summary.get("final_payable", 0)) >= 0
                         else "بدهی صاحب بار به فروشگاه")
        return [
            ("مانده ابتدای دوره", _signed_money_text(summary.get("opening", 0), self.currency_title)),
            ("سهم ناخالص صاحب بار", _signed_money_text(summary.get("gross_share", 0), self.currency_title)),
            ("کسر هزینه‌های پرداخت‌شده توسط فروشگاه", _signed_money_text(-int(summary.get("cost_deductions", 0)), self.currency_title)),
            ("کسر پرداخت‌های قبلی", _signed_money_text(-int(summary.get("prior_payments", 0)), self.currency_title)),
            ("سایر تعدیلات حساب", _signed_money_text(summary.get("other_adjustments", 0), self.currency_title)),
            (final_caption, _signed_money_text(summary.get("final_payable", 0), self.currency_title)),
        ]

    def _update_statement_context(self):
        if not hasattr(self, "context_vars"):
            return
        party = self.selected_party or {}
        summary = getattr(self, "statement_summary", {}) or {}
        values = {
            "name": rtl_isolated_text_run(party.get("display_name") or "ابتدا یک شخص را انتخاب کنید"),
            "role": self.kind["party_label"] if party else "—",
            "number": rtl_isolated_text_run(str(party.get("party_number") or "—")),
            "mobile": rtl_isolated_text_run(party.get("mobile") or "—"),
            "from": rtl_isolated_text_run(self._shown_statement_date(self.from_var.get(), "از ابتدا")),
            "to": rtl_isolated_text_run(self._shown_statement_date(self.to_var.get(), "تا امروز")),
            "opening": rtl_money_text(self._money(summary.get("opening", 0)), self.currency_title),
            "debit": rtl_money_text(self._money(summary.get("debit", 0)), self.currency_title),
            "credit": rtl_money_text(self._money(summary.get("credit", 0)), self.currency_title),
            "closing": rtl_money_text(self._money(summary.get("closing", 0)), self.currency_title),
        }
        for key, value in values.items():
            self.context_vars[key].set(value)
        for key in getattr(self, "context_amount_vars", {}):
            self.context_amount_vars[key].set(self._money(summary.get(key, 0)))
        owner_visible = bool(party and "cargo_owner" in set(party.get("roles") or ())
                             and getattr(self, "owner_settlement_summary", None))
        if hasattr(self, "owner_settlement_group"):
            if owner_visible:
                self.owner_settlement_group.pack(fill="x", padx=4, pady=(0, 4))
                settlement = self.owner_settlement_summary
                display_values = {
                    "opening": _signed_money_text(settlement.get("opening", 0), self.currency_title),
                    "gross_share": _signed_money_text(settlement.get("gross_share", 0), self.currency_title),
                    "cost_deductions": _signed_money_text(-int(settlement.get("cost_deductions", 0)), self.currency_title),
                    "prior_payments": _signed_money_text(-int(settlement.get("prior_payments", 0)), self.currency_title),
                    "other_adjustments": _signed_money_text(settlement.get("other_adjustments", 0), self.currency_title),
                    "final_payable": _signed_money_text(settlement.get("final_payable", 0), self.currency_title),
                }
                for key, value in display_values.items():
                    self.owner_settlement_vars[key].set(value)
            else:
                self.owner_settlement_group.pack_forget()

    def _table(self, parent, columns, prefix, right_to_left_order=False, swap_name_number=False):
        style_name, _ = configure_kodkhoda_treeview(self.root, self.font_family, self.theme_name,
                                                    style_prefix=prefix)
        host = tk.Frame(parent, bg=self.colors["surface"])
        host.pack(fill="both", expand=True, padx=1, pady=1)
        keys = tuple(key for key, _title, _width in columns)
        # Financial statements contain ten meaningful columns. Shrinking them
        # all to fit a compact screen makes amounts and descriptions unreadable;
        # keep statement columns at their natural width and expose a horizontal
        # scrollbar instead. The party directory remains responsive as before.
        wide_statement_table = prefix in ("LedgerStatement", "LedgerDetail")
        # Treeview lays displaycolumns out from left to right. For the party
        # register, keep the semantic order as the right-to-left reading order.
        # Its name/number columns can be swapped independently. The selected
        # person's statement also opts into right-to-left semantic ordering.
        display_keys = list(keys if right_to_left_order else tuple(reversed(keys)))
        if swap_name_number and "name" in display_keys and "number" in display_keys:
            name_index, number_index = display_keys.index("name"), display_keys.index("number")
            display_keys[name_index], display_keys[number_index] = (
                display_keys[number_index], display_keys[name_index]
            )
        display_keys = tuple(display_keys)
        tree = ttk.Treeview(host, columns=keys, displaycolumns=display_keys, show="headings",
                            style=style_name, height=8)
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        statement_minimums = {
            "balance": 165, "credit": 115, "vat": 135, "detail_amount": 120,
            "debit": 115, "description": 250, "document": 120,
            "journal": 125, "date": 90, "account": 150,
        }
        for key, title, width in columns:
            tree.heading(key, text=title, anchor="e")
            if wide_statement_table:
                minimum = statement_minimums.get(key, 85)
                tree.column(key, width=max(width, minimum), minwidth=minimum,
                            anchor="e", stretch=False)
            else:
                minimum = 160 if key == "side" else (240 if key == "balance" and prefix == "PerfStatement" else 60)
                tree.column(key, width=width, minwidth=minimum, anchor="e", stretch=True)
        # Use one geometry manager for this host so both scrollbars remain
        # anchored and the statement can grow vertically with the page.
        host.grid_rowconfigure(0, weight=1)
        host.grid_columnconfigure(0, weight=1)
        tree.grid(row=0, column=0, sticky="nsew")
        vscroll = ttk.Scrollbar(host, orient="vertical", command=tree.yview)
        vscroll.grid(row=0, column=1, sticky="ns")
        if wide_statement_table:
            hscroll = ttk.Scrollbar(host, orient="horizontal", command=tree.xview)
            hscroll.grid(row=1, column=0, sticky="ew")
            tree.configure(yscrollcommand=vscroll.set, xscrollcommand=hscroll.set)
            tk.Label(
                host,
                text="برای دیدن همهٔ ستون‌ها از نوار افقی پایین جدول استفاده کنید؛ برای جزئیات بیشتر روی ردیف دوبار کلیک کنید.",
                font=(self.font_family, 8), bg=self.colors["surface"],
                fg=self.colors["muted"], anchor="e", justify="right",
            ).grid(row=2, column=0, sticky="ew", pady=(2, 0))
        else:
            tree.configure(yscrollcommand=vscroll.set)
            fill_key = next((key for key in ("description", "name", "detail", "document", "account")
                             if key in display_keys), display_keys[0] if display_keys else None)
            protected_widths = ({"number": 112, "name": 165, "side": 165,
                                 "balance": 135, "mobile": 105}
                                if prefix == "LedgerParties" else None)
            make_treeview_responsive(
                tree, {key: width for key, _title, width in columns}, min_width=48,
                fill_column=fill_key, visible_columns=display_keys,
                minimum_widths=protected_widths,
            )
        return tree

    # ----- داده -----
    def _money(self, value):
        return format_decimal_persian(int(value or 0))

    def _party_net_debit(self, party_id):
        try:
            rows = self.accounting_service.get_party_balances(party_id, self.currency_code)
        except Exception:
            return 0
        return sum(int(item.get("net_debit_minor") or 0) for item in rows)

    def _sync_operational_ledger(self):
        """Explicitly synchronize confirmed operations into the general ledger."""
        sync = getattr(self.accounting_sync_service, "sync_operational_documents", None)
        if not callable(sync):
            raise RuntimeError("سرویس همگام‌سازی دفترکل در دسترس نیست.")
        settings = {}
        try:
            settings = self.financial_setup_service.get_settings() or {}
        except Exception:
            pass
        currency = str(settings.get("base_currency") or self.currency_code or "IRT")
        return sync(
            sales_service=self.sales_service,
            purchase_service=self.purchase_service,
            consignment_service=self.consignment_service,
            actor_user_id=self.current_user_id or "system",
            base_currency=currency,
        )

    def _sync_and_reload_operational_ledger(self):
        """Allow an authorized owner-ledger user to repair older unsynchronized entries."""
        try:
            self._sync_operational_ledger()
            reload_result = self.reload()
            if reload_result is False:
                messagebox.showwarning(
                    "همگام‌سازی انجام شد",
                    "اسناد همگام شدند، اما بازخوانی مانده‌ها موفق نشد. صفحه را دوباره بازخوانی کنید و خطای نمایش‌داده‌شده را بررسی کنید.",
                    parent=self.frame,
                )
                return
            messagebox.showinfo(
                "همگام‌سازی دفتر صاحب بار",
                "همگام‌سازی اسناد قطعی و سهم صاحب بار انجام شد.\n"
                "مانده‌ها از روی دفترکل دوباره محاسبه شده‌اند.", parent=self.frame,
            )
        except Exception as exc:
            messagebox.showerror(
                "همگام‌سازی دفتر صاحب بار",
                "همگام‌سازی کامل نشد؛ فاکتور قطعی حذف نشده و برای جلوگیری از نمایش مانده نادرست، جزئیات خطا را بررسی کنید.\n\n{}".format(exc),
                parent=self.frame,
            )

    @diagnostic_timed("party_ledger", "reload_party_list", threshold_ms=150)
    def reload(self):
        previous_party_id = str((self.selected_party or {}).get("id") or "")
        try:
            self.parties = self.party_service.list_parties(
                search=self.search_var.get(), role=self.kind["role"], status="فعال")
        except Exception as exc:
            messagebox.showerror(self.kind["page"], str(exc), parent=self.frame)
            return False
        party_ids = [str(party.get("id") or "") for party in self.parties]
        balance_loader = getattr(self.accounting_service, "get_party_net_debit_balances", None)
        if callable(balance_loader):
            try:
                party_net_balances = balance_loader(party_ids, self.currency_code)
            except Exception as exc:
                messagebox.showerror(self.kind["page"], "محاسبه مانده اشخاص ناموفق بود.\n\n{}".format(exc), parent=self.frame)
                return False
        else:
            # Compatibility for older test doubles / alternate adapters.
            party_net_balances = {party_id: self._party_net_debit(party_id) for party_id in party_ids}
        only_balance = self.only_balance_var.get()
        self.party_tree.delete(*self.party_tree.get_children())
        debit_total = credit_total = shown = 0
        for party in self.parties:
            net = int(party_net_balances.get(str(party.get("id") or ""), 0) or 0)
            if only_balance and net == 0:
                continue
            shown += 1
            debit_total += net if net > 0 else 0
            credit_total += -net if net < 0 else 0
            insert_kodkhoda_row(self.party_tree, "", "end", iid=party["id"], values=(
                side_label(net), self._money(abs(net)),
                normalize_persian_display(party.get("mobile") or "-"),
                normalize_persian_display(str(party.get("party_number") or "")),
                normalize_persian_display(party.get("display_name") or ""),
            ))
        self.count_var.set(format_decimal_persian(shown))
        # The overview cards render currency in a separate widget; keep these
        # variables numeric-only to prevent bidi ordering from mixing unit/amount.
        self.debit_total_var.set(self._money(debit_total))
        self.credit_total_var.set(self._money(credit_total))
        self.status_var.set("" if shown else self.kind["empty"])
        if previous_party_id and any(str(item.get("id")) == previous_party_id for item in self.parties):
            self.party_tree.selection_set(previous_party_id)
            self.party_tree.focus(previous_party_id)
            self.selected_party = next(item for item in self.parties if str(item.get("id")) == previous_party_id)
            self._update_performance_button_visibility()
            self.load_statement()
        else:
            # Invalidate any in-flight background statement for a party that no
            # longer survives the current search/filter.
            self._statement_load_generation = int(getattr(self, "_statement_load_generation", 0)) + 1
            self.selected_party = None
            self._update_performance_button_visibility()
            self.statement_rows = []
            self.statement_summary = {"opening": 0, "debit": 0, "credit": 0, "closing": 0}
            self.owner_settlement_summary = None
            self._queue_statement_tree_render(())
            self._update_statement_context()

    def _schedule_party_search_refresh(self, *_args):
        """Debounce live party-name searches to keep the UI responsive while typing."""
        old_job = getattr(self, "_party_search_after_id", None)
        if old_job is not None:
            try:
                self.frame.after_cancel(old_job)
            except (tk.TclError, AttributeError):
                pass
        try:
            self._party_search_after_id = self.frame.after(240, self._run_party_search_refresh)
        except tk.TclError:
            self._party_search_after_id = None

    def _run_party_search_refresh(self):
        self._party_search_after_id = None
        try:
            if self.frame.winfo_exists():
                self.reload()
        except tk.TclError:
            pass

    def apply_filters(self):
        """Apply party search immediately and cancel a pending live-search callback."""
        old_job = getattr(self, "_party_search_after_id", None)
        if old_job is not None:
            try:
                self.frame.after_cancel(old_job)
            except (tk.TclError, AttributeError):
                pass
            self._party_search_after_id = None
        self.reload()

    def apply_statement_filters(self):
        if self.selected_party:
            self.load_statement()
        else:
            self._update_statement_context()

    def _on_party_double_click(self, event=None):
        if event is not None:
            iid = self.party_tree.identify_row(event.y)
            if not iid:
                return "break"
            self.party_tree.selection_set(iid)
            self.party_tree.focus(iid)
        self._on_party_selected()
        self._open_party_statement_detail()
        return "break"

    def _on_party_selected(self):
        selection = self.party_tree.selection()
        if not selection:
            return
        selected = next((party for party in self.parties if str(party["id"]) == str(selection[0])), None)
        if selected is None:
            return
        self.selected_party = selected
        self._update_performance_button_visibility()
        self.load_statement()

    def _update_performance_button_visibility(self):
        """Hide the detailed performance action for customers in the all-parties ledger."""
        button = getattr(self, "performance_button", None)
        if button is None:
            return
        roles = set((self.selected_party or {}).get("roles") or ())
        # The customer-specific detailed performance report is retired. The same
        # report remains available for suppliers and cargo owners because their
        # cost/commission settlement detail is a separate approved workflow.
        customer_only = ("customer" in roles and not roles.intersection({"supplier", "cargo_owner"}))
        visible = bool(self.selected_party) and self.kind.get("role") != "customer" and not customer_only
        try:
            if visible and not button.winfo_manager():
                button.pack(side="right", padx=(0, 6))
            elif not visible and button.winfo_manager():
                button.pack_forget()
        except tk.TclError:
            pass

    @staticmethod
    def _fmt_date(item):
        text = item.get("jalali_date")
        if not text and item.get("gregorian_date"):
            try:
                text = format_jalali(date.fromisoformat(str(item["gregorian_date"])[:10]), persian_digits=True)
            except ValueError:
                text = str(item["gregorian_date"])
        return normalize_persian_display(text or "")

    @diagnostic_timed("party_ledger", "load_statement", threshold_ms=150)
    def load_statement(self):
        """Load a selected party statement off the Tk event loop.

        Owner statements may need to reconcile many consignments and discounted
        sales invoices. Those data reads must not block the window procedure.
        Only the final widget updates run on the UI thread.
        """
        party = dict(self.selected_party or {})
        if not party:
            self._statement_load_generation += 1
            return False
        try:
            start = parse_jalali_date(self.from_var.get())
            end = parse_jalali_date(self.to_var.get())
        except ValueError as exc:
            messagebox.showwarning(self.kind["page"], str(exc), parent=self.frame)
            return False
        if start and end and start > end:
            messagebox.showwarning(self.kind["page"], "تاریخ شروع نباید بعد از تاریخ پایان باشد.", parent=self.frame)
            return False

        self._statement_load_generation += 1
        generation = self._statement_load_generation
        pending_print = getattr(self, "_pending_statement_print", None)
        if pending_print and pending_print.get("generation") != generation:
            # A newer user-selected party/date range supersedes the pending print.
            self._pending_statement_print = None
        party_id = str(party.get("id") or "")
        if self._statement_poll_job is not None:
            try:
                self.frame.after_cancel(self._statement_poll_job)
            except (tk.TclError, RuntimeError):
                pass
            self._statement_poll_job = None

        # Do not show the previous person's figures under the newly selected name
        # while the replacement statement is being prepared.
        self.statement_rows = []
        self.statement_summary = {"opening": 0, "debit": 0, "credit": 0, "closing": 0}
        self.owner_settlement_summary = None
        self._queue_statement_tree_render(())
        self.status_var.set("در حال دریافت گردش حساب «{}»…".format(
            normalize_persian_display(party.get("display_name") or "شخص")))
        self._update_statement_context()

        result_queue = queue.Queue(maxsize=1)

        def worker():
            try:
                # Serialize these read-heavy tasks so rapid party selection does
                # not create several competing statement scans over shared SQLite
                # connections. A queued obsolete request exits before doing work.
                with self._statement_load_lock:
                    if generation != self._statement_load_generation:
                        result_queue.put((None, "cancelled"))
                        return
                    payload = self._build_statement_payload(party, start, end)
                result_queue.put((payload, None))
            except Exception as exc:
                result_queue.put((None, str(exc) or exc.__class__.__name__))

        threading.Thread(target=worker, name="RasmePartyStatementLoad", daemon=True).start()
        self._statement_poll_job = self.frame.after(
            60, lambda: self._poll_statement_load_result(generation, party_id, result_queue))
        return True

    def _build_statement_payload(self, party, start, end):
        """Build statement rows and owner adjustments without touching Tk widgets."""
        opening = 0
        if start:
            before = self.accounting_service.get_party_statement(
                party["id"], self.currency_code, end_date=(start - timedelta(days=1)).isoformat())
            opening = int(before[-1]["running_net_debit_minor"]) if before else 0
        lines = self.accounting_service.get_party_statement(
            party["id"], self.currency_code,
            start_date=start.isoformat() if start else None,
            end_date=end.isoformat() if end else None)
        # All party roles use the same chronological debit-positive running-balance
        # calculation. Rendering newest first does not alter historical balances.
        calculated_lines, running = calculate_party_running_balances(lines, opening)
        rows = []
        if start:
            rows.append(self._row("", "", "مانده از قبل", "مانده ابتدای دوره", 0, 0, opening))
        vat_cache = {}
        for item in calculated_lines:
            debit, credit = int(item.get("debit_minor") or 0), int(item.get("credit_minor") or 0)
            row_balance = int(item.get("balance_after_minor", item.get("running_net_debit_minor", 0)) or 0)
            document = item.get("source_document_no_snapshot") or item.get("source_type") or ""
            description = (item.get("description") or item.get("line_description")
                           or item.get("journal_description") or "")
            cheque_details = []
            for cheque_detail in item.get("cheque_details") or ():
                number = to_persian_digits(normalize_persian_display(cheque_detail.get("cheque_number_snapshot") or "—"))
                bank_name = normalize_persian_display(cheque_detail.get("bank_name_snapshot") or "بانک نامشخص")
                cheque_kind = {
                    "cheque_received": "چک دریافتی",
                    "cheque_issued": "چک پرداختی",
                    "cheque_transfer": "چک واگذاری‌شده",
                }.get(cheque_detail.get("component_type"), "چک")
                cheque_details.append("{} شماره {} | بانک {}".format(cheque_kind, number, bank_name))
            if cheque_details:
                description = "{} | {}".format(description, "؛ ".join(cheque_details)).strip(" |؛")
            vat_minor = (statement_vat_minor(
                item, self.sales_service, self.purchase_service, self.consignment_service, vat_cache,
            ) if self.vat_enabled else 0)
            row = self._row(self._fmt_date(item), str(item.get("journal_no") or ""), document,
                            description, debit, credit, row_balance, vat_minor=vat_minor,
                            account_name=item.get("account_name") or item.get("account_code") or "حساب نامشخص")
            row["_document_key"] = str(document or "").strip()
            row["source_id"] = str(item.get("source_id") or "")
            row["source_type"] = str(item.get("source_type") or "")
            rows.append(row)
        debit_total = sum(int(item.get("debit_minor") or 0) for item in lines)
        credit_total = sum(int(item.get("credit_minor") or 0) for item in lines)
        statement_summary = {
            "opening": opening, "debit": debit_total, "credit": credit_total,
            "closing": running,
        }
        owner_settlement_summary = None
        if "cargo_owner" in set(party.get("roles") or ()):
            owner_settlement_summary = collect_owner_settlement_summary(
                self.accounting_service, party.get("id"), self.currency_code,
                start_date=start, end_date=end,
            )

        display_rows = newest_first_statement_rows(rows)
        try:
            adjustment_items, _adjustment_summary = collect_party_performance_adjustments(
                party, sales_service=self.sales_service, purchase_service=self.purchase_service,
                consignment_service=self.consignment_service, accounting_service=self.accounting_service,
                default_currency_code=self.currency_code,
            )
        except Exception:
            adjustment_items = []
        if start or end:
            # Keep source-linked owner costs when their actual posting appears in
            # the selected ledger period, even if the operational date differs.
            visible_source_ids = {str(item.get("source_id") or "") for item in display_rows}
            filtered = []
            for adjustment in adjustment_items:
                source_id = str(adjustment.get("source_id") or "")
                source_type = str(adjustment.get("source_type") or "")
                if source_id in visible_source_ids and source_type in ("consignment_transport", "cash_expense"):
                    filtered.append(adjustment)
                    continue
                try:
                    adjustment_date = parse_jalali_date(adjustment.get("date"))
                except ValueError:
                    adjustment_date = None
                if adjustment_date is None or (start and adjustment_date < start) or (end and adjustment_date > end):
                    continue
                filtered.append(adjustment)
            adjustment_items = filtered

        adjustments_by_source = {}
        for adjustment in adjustment_items:
            source_id = str(adjustment.get("source_id") or "").strip()
            if source_id:
                adjustments_by_source.setdefault(source_id, []).append(adjustment)
        integrated_rows = []
        used_adjustments = set()
        for row in display_rows:
            source_id = str(row.get("source_id") or "").strip()
            matched = adjustments_by_source.get(source_id, ())
            if matched:
                descriptions = []
                for adjustment in sorted(matched, key=_adjustment_display_rank):
                    used_adjustments.add(id(adjustment))
                    waybill = str(adjustment.get("waybill_reference_no") or "").strip()
                    route = ""
                    if adjustment.get("route_from") or adjustment.get("route_to"):
                        route = " | مسیر {} به {}".format(
                            adjustment.get("route_from") or "—", adjustment.get("route_to") or "—")
                    waybill_text = " | بارنامه {}".format(waybill) if waybill and waybill != "—" else ""
                    amount_text = _signed_money_text(
                        adjustment.get("amount_minor") or 0,
                        CURRENCY_TITLES.get(str(adjustment.get("currency_code") or self.currency_code),
                                            str(adjustment.get("currency_code") or self.currency_code)),
                    )
                    descriptions.append("{}: {} | مبلغ {} | مسئولیت {}{}{}".format(
                        adjustment.get("kind") or "هزینه/تخفیف", adjustment.get("detail") or "—",
                        amount_text, adjustment.get("responsibility") or "—", waybill_text, route,
                    ))
                row["description"] = normalize_persian_display(
                    "{} | {}".format(row.get("description") or "", " ؛ ".join(descriptions)).strip(" |؛")
                )
            integrated_rows.append(row)

        remaining = [item for item in adjustment_items if id(item) not in used_adjustments]
        for adjustment in sorted(remaining, key=lambda item: (str(item.get("date") or ""), -_adjustment_display_rank(item)), reverse=True):
            waybill = str(adjustment.get("waybill_reference_no") or "").strip()
            description = "{} | {}{}".format(
                adjustment.get("kind") or "هزینه/تخفیف", adjustment.get("detail") or "—",
                " | بارنامه {}".format(waybill) if waybill and waybill != "—" else "",
            )
            missing_source_link = bool(str(adjustment.get("source_id") or ""))
            if missing_source_link:
                description += " | هشدار: ردیف متناظر در گردش اصلی پیدا نشد؛ مبلغ در مانده اثر ندارد"
            else:
                description += " | ردیف اطلاعاتی بدون پیوند سند مبدأ؛ مبلغ در مانده اثر ندارد"
            detail_row = self._row(
                adjustment.get("date") or "", "", adjustment.get("document_no") or "—", description,
                0, 0, running, detail_minor=adjustment.get("amount_minor") or 0,
                detail_currency=adjustment.get("currency_code") or self.currency_code,
            )
            if missing_source_link:
                detail_row["balance"] = "ثبت‌نشده"
            detail_row["_detail_row"] = True
            integrated_rows.append(detail_row)
        return {
            "rows": integrated_rows,
            "statement_summary": statement_summary,
            "owner_settlement_summary": owner_settlement_summary,
        }

    def _poll_statement_load_result(self, generation, party_id, result_queue):
        self._statement_poll_job = None
        if generation != self._statement_load_generation:
            return
        try:
            payload, error = result_queue.get_nowait()
        except queue.Empty:
            try:
                if self.frame.winfo_exists():
                    self._statement_poll_job = self.frame.after(
                        60, lambda: self._poll_statement_load_result(generation, party_id, result_queue))
            except (tk.TclError, RuntimeError):
                self._statement_poll_job = None
            return
        if error == "cancelled":
            pending = getattr(self, "_pending_statement_print", None)
            if pending and pending.get("generation") == generation:
                self._pending_statement_print = None
            return
        if generation != self._statement_load_generation or str((self.selected_party or {}).get("id") or "") != party_id:
            pending = getattr(self, "_pending_statement_print", None)
            if pending and pending.get("generation") == generation:
                self._pending_statement_print = None
            return
        if error:
            pending = getattr(self, "_pending_statement_print", None)
            if pending and pending.get("generation") == generation:
                self._pending_statement_print = None
            self.status_var.set("بارگذاری صورتحساب ناموفق بود؛ پیش‌نمایش چاپ ساخته نشد.")
            messagebox.showerror(self.kind["page"], error, parent=self.frame)
            return
        payload = payload or {}
        self.statement_rows = list(payload.get("rows") or ())
        self.statement_summary = dict(payload.get("statement_summary") or {
            "opening": 0, "debit": 0, "credit": 0, "closing": 0,
        })
        self.owner_settlement_summary = payload.get("owner_settlement_summary")
        self._queue_statement_tree_render(self.statement_rows)
        self.status_var.set("تعداد ردیف‌های گردش {}".format(format_decimal_persian(len(self.statement_rows))))
        self._update_statement_context()
        pending = getattr(self, "_pending_statement_print", None)
        if pending:
            if (pending.get("generation") == generation and
                    str(pending.get("party_id") or "") == party_id):
                self._pending_statement_print = None
                try:
                    self.frame.after_idle(
                        lambda g=generation, pid=party_id: self._open_statement_print_preview(g, pid)
                    )
                except (tk.TclError, RuntimeError):
                    self._open_statement_print_preview(generation, party_id)
            else:
                self._pending_statement_print = None

    def _queue_statement_tree_render(self, rows):
        """Render long statements in small batches so Tk stays responsive."""
        self._statement_render_generation = int(getattr(self, "_statement_render_generation", 0)) + 1
        generation = self._statement_render_generation
        old_job = getattr(self, "_statement_render_job", None)
        if old_job is not None:
            try:
                self.statement_tree.after_cancel(old_job)
            except (tk.TclError, RuntimeError):
                pass
        self._statement_render_job = None
        self._statement_render_state = {"rows": list(rows or ()), "phase": "clear", "index": 0}
        try:
            self._statement_render_job = self.statement_tree.after_idle(
                lambda current_generation=generation: self._statement_tree_render_chunk(current_generation)
            )
        except (tk.TclError, RuntimeError):
            self._statement_render_state = None

    def _statement_tree_render_chunk(self, generation):
        state = getattr(self, "_statement_render_state", None)
        if state is None or generation != self._statement_render_generation:
            return
        tree = self.statement_tree
        try:
            if not tree.winfo_exists():
                self._statement_render_job = None
                self._statement_render_state = None
                return
            self._statement_render_job = None
            if state["phase"] == "clear":
                old_items = tree.get_children()
                if old_items:
                    tree.delete(*old_items[:160])
                    if len(old_items) > 160:
                        self._statement_render_job = tree.after(
                            1, lambda current_generation=generation: self._statement_tree_render_chunk(current_generation)
                        )
                        return
                state["phase"] = "insert"
            rows = state["rows"]
            start = int(state["index"])
            stop = min(start + 80, len(rows))
            columns = getattr(self, "statement_columns", STATEMENT_COLUMNS)
            for row in rows[start:stop]:
                insert_kodkhoda_row(
                    tree, "", "end", values=tuple(row[key] for key, _title, _width in columns)
                )
            state["index"] = stop
            if stop < len(rows):
                self._statement_render_job = tree.after(
                    1, lambda current_generation=generation: self._statement_tree_render_chunk(current_generation)
                )
            else:
                self._statement_render_state = None
                self._statement_render_job = None
        except (tk.TclError, RuntimeError):
            self._statement_render_state = None
            self._statement_render_job = None

    def _row(self, date_text, journal, document, description, debit, credit, running,
             vat_minor=0, detail_minor=0, detail_currency=None, account_name="—"):
        detail_value = "-"
        if detail_minor:
            code = detail_currency or self.currency_code
            detail_value = rtl_money_text(self._money(detail_minor), CURRENCY_TITLES.get(code, code))
        return {
            "date": date_text, "journal": normalize_persian_display(journal),
            "document": normalize_persian_display(document),
            "description": normalize_persian_display(description),
            "debit": self._money(debit) if debit else "-", "credit": self._money(credit) if credit else "-",
            "vat": self._money(vat_minor) if vat_minor else "-",
            "detail_amount": detail_value,
            "balance": "{} {}".format(self._money(abs(running)), side_label(running)),
            "account": normalize_persian_display(account_name or "حساب نامشخص"),
        }

    def open_performance(self):
        if not self.selected_party:
            messagebox.showinfo(self.kind["page"], "ابتدا یک شخص را از فهرست انتخاب کنید.", parent=self.frame)
            return
        selected_roles = set(self.selected_party.get("roles") or ())
        customer_only = ("customer" in selected_roles
                         and not selected_roles.intersection({"supplier", "cargo_owner"}))
        if self.kind.get("role") == "customer" or customer_only:
            # Keep double-click/navigation paths from opening a retired customer
            # report from the generic all-parties ledger.
            return
        dialog = PartyPerformanceDialog(
            self.frame, self.selected_party, self.accounting_service, self.currency_code, self.currency_title,
            self.font_family, self.theme_name, sales_service=self.sales_service,
            purchase_service=self.purchase_service, consignment_service=self.consignment_service,
            vat_enabled=self.vat_enabled)
        self._track_owned_toplevel(getattr(dialog, "window", None))

    # ----- خروجی -----
    def export_excel(self):
        if not self.selected_party or not self.statement_rows:
            messagebox.showinfo(self.kind["page"], "ابتدا یک شخص را انتخاب کنید تا گردش حساب او نمایش داده شود.",
                                parent=self.frame)
            return
        name = normalize_persian_display(self.selected_party.get("display_name") or "")
        path = filedialog.asksaveasfilename(
            parent=self.frame, defaultextension=".xlsx", filetypes=(("فایل اکسل", "*.xlsx"),),
            initialfile="{} - {}.xlsx".format(self.kind["page"], name))
        if not path:
            return
        ordered = tuple(reversed(getattr(self, "statement_columns", STATEMENT_COLUMNS)))
        headers = tuple(title for _key, title, _width in ordered)
        rows = [tuple(row[key] for key, _t, _w in ordered) for row in self.statement_rows]
        settlement_fields = self._owner_settlement_context_fields()
        if settlement_fields:
            summary_rows = []
            for caption, amount in settlement_fields:
                entry = {key: "" for key, _title, _width in ordered}
                entry["description"] = "خلاصه تسویه صاحب بار | {}".format(caption)
                entry["detail_amount"] = amount
                summary_rows.append(tuple(entry[key] for key, _title, _width in ordered))
            rows = summary_rows + [tuple("" for _ in ordered)] + rows
        footer = "{} | {} | واحد پول: {}".format(FOOTER_TEXT, name, self.currency_title)
        try:
            write_xlsx(path, "گردش حساب", headers, rows, self.colors, footer_text=footer)
            with zipfile.ZipFile(path, "r") as workbook:
                bad_member = workbook.testzip()
                if bad_member:
                    raise ValueError("ساختار فایل اکسل ناقص است: {}".format(bad_member))
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            messagebox.showerror(self.kind["page"], "فایل اکسل ساخته نشد.\n{}".format(exc), parent=self.frame)
            return
        messagebox.showinfo(self.kind["page"], "فایل اکسل ذخیره شد.", parent=self.frame)


    # ----- مشاهده و چاپ صورتحساب -----
    def _open_party_statement_detail(self):
        if not self.selected_party:
            return
        detail = self._track_owned_toplevel(tk.Toplevel(self.frame))
        detail.title("صورتحساب مالی {}".format(self.kind["party_label"]))
        detail.configure(bg=self.colors["background"])
        detail.transient(self.root)
        detail.geometry("1180x700")
        fit_toplevel_to_screen(detail, 1180, 700, min_width=760, min_height=440)
        build_kodkhoda_header(detail, "صورتحساب مالی {}".format(self.kind["party_label"]),
                              self.font_family, self.theme_name, height=72)
        meta = tk.Frame(detail, bg=self.colors["surface"],
                        highlightbackground=self.colors["border"], highlightthickness=1)
        meta.pack(fill="x", padx=12, pady=8)
        fields = self._statement_context_fields()
        for index, (label, value) in enumerate(fields):
            cell = tk.Frame(meta, bg=self.colors["surface"],
                            highlightbackground=self.colors["border"], highlightthickness=1)
            cell.grid(row=index // 4, column=3 - (index % 4), sticky="nsew", padx=3, pady=3)
            meta.grid_columnconfigure(3 - (index % 4), weight=1)
            build_rtl_field_caption(cell, label, self.font_family, 7,
                                    self.colors["surface"], self.colors["muted"], bold=False).pack(
                anchor="e", padx=6, pady=(4, 1))
            tk.Label(cell, text=value, font=(self.font_family, 8, "bold"),
                     bg=self.colors["surface"], fg=self.colors["text"], anchor="e",
                     justify="right", wraplength=250).pack(fill="x", padx=6, pady=(0, 4))
        section = build_kodkhoda_section(detail, "ریز گردش مالی", self.font_family,
                                        self.theme_name, padx=10, pady=3)
        section.pack(fill="both", expand=True, padx=8, pady=(0, 6))
        tree = self._table(
            section.content, getattr(self, "statement_columns", STATEMENT_COLUMNS), "LedgerDetail",
            right_to_left_order=True,
        )
        for row in self.statement_rows:
            insert_kodkhoda_row(tree, "", "end",
                                values=tuple(row[key] for key, _title, _width in getattr(self, "statement_columns", STATEMENT_COLUMNS)))
        actions = tk.Frame(detail, bg=self.colors["background"])
        actions.pack(fill="x", padx=12, pady=(0, 8))
        build_rtl_caption_button(actions, "چاپ / ذخیره PDF", self.print_statement_pdf,
                                 self.font_family, 9, bg=self.colors["accent"]).pack(side="right", padx=4)
        def export_detail_excel():
            from rasme_kasebi_persian.ui.report_output_utils import export_table_to_excel
            ordered = tuple(reversed(getattr(self, "statement_columns", STATEMENT_COLUMNS)))
            headers = tuple(title for _key, title, _width in ordered)
            rows = [tuple(row.get(key, "") for key, _title, _width in ordered)
                    for row in self.statement_rows]
            party_name = normalize_persian_display(self.selected_party.get("display_name") or "")
            footer = "{} | {} | واحد پول: {}".format(FOOTER_TEXT, party_name, self.currency_title)
            export_table_to_excel(detail, "صورتحساب مالی", headers, rows, self.colors, footer)
        build_rtl_caption_button(actions, "Excel", export_detail_excel,
                                 self.font_family, 9, bg=self.colors["surface"]).pack(side="right", padx=4)
        build_rtl_caption_button(actions, "بستن", detail.destroy,
                                 self.font_family, 9, bg="#6B7280").pack(side="right", padx=4)

    def _open_statement_line_detail(self, event=None):
        if event is not None:
            iid = self.statement_tree.identify_row(event.y)
            if not iid:
                return "break"
            self.statement_tree.selection_set(iid)
            self.statement_tree.focus(iid)
        selection = self.statement_tree.selection()
        if not selection:
            return "break"
        index = self.statement_tree.index(selection[0])
        if index < 0 or index >= len(self.statement_rows):
            return "break"
        row = self.statement_rows[index]
        detail = self._track_owned_toplevel(tk.Toplevel(self.frame))
        detail.title("جزئیات ردیف صورتحساب")
        detail.configure(bg=self.colors["background"])
        detail.transient(self.root)
        detail.geometry("620x430")
        fit_toplevel_to_screen(detail, 620, 430, min_width=500, min_height=300)
        build_kodkhoda_header(detail, "جزئیات ردیف صورتحساب", self.font_family, self.theme_name)
        meta = tk.Frame(detail, bg=self.colors["surface"],
                        highlightbackground=self.colors["border"], highlightthickness=1)
        meta.pack(fill="both", expand=True, padx=12, pady=8)
        for index, (key, title, _width) in enumerate(getattr(self, "statement_columns", STATEMENT_COLUMNS)):
            cell = tk.Frame(meta, bg=self.colors["surface"])
            cell.grid(row=index // 2, column=1 - (index % 2), sticky="nsew", padx=8, pady=7)
            build_rtl_field_caption(cell, title, self.font_family, 8,
                                    self.colors["surface"], self.colors["muted"], bold=False).pack(anchor="e")
            tk.Label(cell, text=row.get(key, "—"), font=(self.font_family, 9, "bold"),
                     bg=self.colors["surface"], fg=self.colors["text"], anchor="e",
                     justify="right", wraplength=250).pack(anchor="e", fill="x")
        build_rtl_caption_button(detail, "بستن", detail.destroy, self.font_family, 9,
                                 bg="#6B7280").pack(anchor="e", padx=12, pady=8)
        return "break"

    def print_statement_pdf(self):
        """Refresh asynchronously, then open a complete multi-page statement preview.

        ``load_statement`` intentionally works in a background thread and clears
        the old rows before fetching. Printing immediately after calling it used
        to capture that temporary empty list, producing only the report header.
        This method queues the print intent until rows and totals are installed.
        """
        if not self.selected_party:
            messagebox.showinfo(self.kind["page"],
                                "ابتدا نام شخص موردنظر را انتخاب کنید تا صورتحساب او آماده شود.",
                                parent=self.frame)
            return False
        pending = getattr(self, "_pending_statement_print", None)
        party_id = str((self.selected_party or {}).get("id") or "")
        if pending and pending.get("party_id") == party_id:
            self.status_var.set("درخواست چاپ این صورتحساب در حال آماده‌سازی است؛ لطفاً تا بازشدن پیش‌نمایش صبر کنید.")
            return True
        if not self.load_statement():
            self._pending_statement_print = None
            return False
        self._pending_statement_print = {
            "generation": int(getattr(self, "_statement_load_generation", 0)),
            "party_id": party_id,
        }
        self.status_var.set("در حال آماده‌سازی تمام ردیف‌های صورتحساب برای پیش‌نمایش چاپ…")
        return True

    def _open_statement_print_preview(self, expected_generation=None, expected_party_id=None):
        """Build and open the print document from a completed statement load."""
        if not self.selected_party:
            return False
        if expected_generation is not None and expected_generation != getattr(self, "_statement_load_generation", None):
            return False
        current_party_id = str((self.selected_party or {}).get("id") or "")
        if expected_party_id is not None and expected_party_id != current_party_id:
            return False
        try:
            from rasme_kasebi_persian.ui.operational_reports import build_operational_report_html
            from rasme_kasebi_persian.ui.local_printing import open_local_html_file
            headers = tuple((key, title) for key, title, _width in reversed(
                getattr(self, "statement_columns", STATEMENT_COLUMNS)
            ))
            # Copy the already-loaded data. Do not call load_statement here:
            # that would clear these rows and start another background request.
            rows = [dict(row) for row in (getattr(self, "statement_rows", ()) or ())]
            report_title = "صورتحساب مالی {}".format(self.kind["party_label"])
            context_fields = self._statement_context_fields()
            summary = getattr(self, "statement_summary", {}) or {}
            currency_keys = {
                "مانده ابتدای دوره": "opening", "جمع بدهکار": "debit",
                "جمع بستانکار": "credit", "مانده نهایی": "closing",
            }
            print_context_fields = []
            for label, value in context_fields:
                summary_key = currency_keys.get(label)
                if summary_key:
                    print_context_fields.append((
                        label, (self._money(summary.get(summary_key, 0)), self.currency_title),
                        "currency-amount",
                    ))
                else:
                    print_context_fields.append((label, value))
            filter_groups = [
                ("مشخصات طرف حساب و دوره صورتحساب", print_context_fields[0:6], 6, "compact-metadata"),
                ("خلاصه مالی دوره", print_context_fields[6:11], 5, "financial-summary"),
            ]
            owner_settlement_fields = self._owner_settlement_context_fields()
            if owner_settlement_fields:
                filter_groups.append(("خلاصه تسویه صاحب بار", owner_settlement_fields, 6, "financial-summary"))
            html_report = build_operational_report_html(
                report_title, headers, rows, self.theme_name, filter_groups=tuple(filter_groups),
            )
            # Do not silently open a header-only document if a renderer regression
            # drops ledger rows. There is one heading row plus one row per record.
            rendered_tr_count = html_report.count("<tr")
            if rendered_tr_count < len(rows) + 1:
                raise RuntimeError(
                    "تعداد ردیف‌های آماده چاپ با داده‌های صورتحساب برابر نیست "
                    "(داده: {}، ردیف جدول: {}).".format(len(rows), max(0, rendered_tr_count - 1))
                )
            # Explicit print pagination: repeat the column header on following
            # pages and never clip the table to the dimensions of the screen.
            pagination_css = (
                '<style id="party-statement-print-pagination">'
                '@media print {'
                '@page { size:A4 landscape; margin:9mm 8mm 12mm; }'
                'html,body { height:auto!important; min-height:0!important; max-height:none!important; overflow:visible!important; }'
                '.report-section.report-table,.report-table { height:auto!important; min-height:0!important; max-height:none!important; '
                'overflow:visible!important; break-inside:auto!important; page-break-inside:auto!important; }'
                '.report-table table { display:table!important; height:auto!important; max-height:none!important; '
                'overflow:visible!important; break-inside:auto!important; page-break-inside:auto!important; }'
                '.report-table thead { display:table-header-group!important; }'
                '.report-table tbody { display:table-row-group!important; }'
                '.report-table tr { height:auto!important; break-inside:avoid!important; page-break-inside:avoid!important; }'
                '.report-table th,.report-table td { overflow:visible!important; white-space:normal!important; overflow-wrap:anywhere!important; }'
                '}</style>'
            )
            lower_html = html_report.lower()
            head_close = lower_html.find("</head>")
            if head_close < 0:
                raise RuntimeError("ساختار HTML گزارش، بخش head ندارد.")
            html_report = html_report[:head_close] + pagination_css + html_report[head_close:]
            safe_name = "".join(
                char for char in str(self.selected_party.get("display_name") or "شخص")
                if char.isalnum() or char in " _-"
            ).strip() or "شخص"
            report_dir = Path(tempfile.gettempdir()) / "RasmeKasebi" / "reports"
            report_dir.mkdir(parents=True, exist_ok=True)
            report_path = report_dir / "party_statement_{}_{}.html".format(
                self.kind.get("role") or "party", uuid.uuid4().hex,
            )
            report_path.write_text(html_report, encoding="utf-8")
            opened = open_local_html_file(report_path)
            if opened is False:
                raise OSError("پنجره پیش‌نمایش صورتحساب باز نشد.")
            self.status_var.set(
                "پیش‌نمایش صورتحساب {} با {} ردیف باز شد؛ در چاپ، همهٔ ردیف‌ها و صفحه‌های بعدی در دسترس هستند.".format(
                    self.kind["party_label"], format_decimal_persian(len(rows)),
                )
            )
            return str(report_path)
        except Exception as exc:
            messagebox.showerror(
                self.kind["page"],
                "ساخت پیش‌نمایش کامل صورتحساب ناموفق بود. اطلاعات صورتحساب حذف نشده است.\nجزئیات: {}".format(str(exc)[:500]),
                parent=self.frame,
            )
            return False

SOURCE_TYPE_TITLES = {
    "cash_receipt": "دریافت وجه", "cash_payment": "پرداخت وجه", "receivable_invoice": "فاکتور فروش",
    "receivable_return": "برگشت از فروش", "payable_invoice": "فاکتور خرید", "payable_return": "برگشت از خرید",
    "advance_application": "تهاتر پیش‌پرداخت یا پیش‌دریافت", "opening_balance": "مانده افتتاحیه",
    "consignment_transport": "هزینه حمل محموله", "owner_obligation": "تعهد صاحب بار",
    "sales": "فروش", "purchases": "خرید", "sample_dispatch": "ارسال نمونه کالا",
}
SOURCE_MODULE_TITLES = {
    "cashbank": "صندوق و بانک", "consignments": "محموله‌ها", "financial_setup": "تنظیمات مالی",
    "purchases": "خرید", "sales": "فروش", "samples": "ارسال نمونه کالا",
}


def source_title(item):
    return (SOURCE_TYPE_TITLES.get(str(item.get("source_type") or ""))
            or SOURCE_MODULE_TITLES.get(str(item.get("source_module") or "")) or "سایر اسناد")


def summarize_by_source(lines):
    """گردش شخص را بر اساس نوع سند جمع می‌زند: عنوان، تعداد، جمع بدهکار، جمع بستانکار."""
    groups = {}
    for item in lines:
        title = source_title(item)
        count, debit, credit = groups.get(title, (0, 0, 0))
        groups[title] = (count + 1, debit + int(item.get("debit_minor") or 0),
                         credit + int(item.get("credit_minor") or 0))
    return sorted(((title,) + values for title, values in groups.items()), key=lambda row: row[0])


class PartyPerformanceDialog(object):
    """گزارش کامل عملکرد یک شخص: خلاصه، تفکیک نوع سند، اسناد عملیاتی و گردش حساب."""

    def __init__(self, owner, party, accounting_service, currency_code, currency_title,
                 font_family, theme_name, sales_service=None, purchase_service=None, consignment_service=None,
                 vat_enabled=True):
        self.colors = theme_colors(theme_name)
        self.font_family = font_family
        self.theme_name = theme_name
        self.currency_title = currency_title or CURRENCY_TITLES.get(currency_code, "تومان") or "تومان"
        self.currency_code = currency_code
        self.accounting_service = accounting_service
        self.sales_service = sales_service
        self.purchase_service = purchase_service
        self.consignment_service = consignment_service
        self.vat_enabled = bool(vat_enabled)
        # گزارش عملکرد شخص ترتیب ویژهٔ خودش را دارد؛ ترتیب صورتحساب اصلی تغییر نمی‌کند.
        self.statement_columns = tuple(PERFORMANCE_STATEMENT_COLUMNS)
        self.party = party
        self.window = tk.Toplevel(owner)
        self.window.title("گزارش عملکرد شخص")
        self.window.configure(bg=self.colors["background"])
        self.window.transient(owner.winfo_toplevel())
        # Size the dialog relative to the available display instead of forcing a
        # small fixed size. fit_toplevel_to_screen keeps the geometry inside older
        # and smaller Windows monitors as well.
        try:
            screen_width = int(self.window.winfo_screenwidth())
            screen_height = int(self.window.winfo_screenheight())
        except Exception:
            screen_width, screen_height = 1024, 768
        preferred_width = min(1320, max(760, int(screen_width * 0.92)))
        preferred_height = min(900, max(480, int(screen_height * 0.88)))
        fit_toplevel_to_screen(
            self.window, preferred_width, preferred_height,
            min_width=700, min_height=430, margin_x=28, margin_y=76,
        )
        self.root = self.window
        # The page can grow with the per-account balance cards. Put the complete
        # report inside a scrollable viewport so those cards never push the tabs
        # or the close button permanently below the screen.
        self.page_canvas = tk.Canvas(
            self.window, bg=self.colors["background"], highlightthickness=0, borderwidth=0,
        )
        self.page_scrollbar = ttk.Scrollbar(
            self.window, orient="vertical", command=self.page_canvas.yview,
        )
        self.page_canvas.configure(yscrollcommand=self.page_scrollbar.set)
        self.window.grid_rowconfigure(0, weight=1)
        self.window.grid_columnconfigure(0, weight=1)
        self.page_canvas.grid(row=0, column=0, sticky="nsew")
        self.page_scrollbar.grid(row=0, column=1, sticky="ns")
        self.page_content = tk.Frame(self.page_canvas, bg=self.colors["background"])
        self._page_window_item = self.page_canvas.create_window(
            (0, 0), window=self.page_content, anchor="nw",
        )
        self.page_canvas.bind("<Configure>", self._schedule_page_scroll_sync, add="+")
        self.page_content.bind("<Configure>", self._schedule_page_scroll_sync, add="+")
        self.page_canvas.bind("<MouseWheel>", self._on_page_mousewheel, add="+")
        self.page_content.bind("<MouseWheel>", self._on_page_mousewheel, add="+")
        self.page_canvas.bind("<Button-4>", lambda _event: self.page_canvas.yview_scroll(-3, "units"), add="+")
        self.page_canvas.bind("<Button-5>", lambda _event: self.page_canvas.yview_scroll(3, "units"), add="+")
        self._page_scroll_sync_pending = False
        self._tab_trees = {}
        self._tab_action_buttons = {}
        try:
            self.lines = accounting_service.get_party_statement(party["id"], currency_code)
        except Exception as exc:
            messagebox.showerror("گزارش عملکرد شخص", str(exc), parent=owner)
            self.window.destroy()
            return
        title = "گزارش عملکرد {}".format(normalize_persian_display(party.get("display_name") or ""))
        build_kodkhoda_header(self.page_content, title, font_family, theme_name, height=64)
        self._build_summary()
        notebook_style = ttk.Style(self.window)
        self.notebook_style_name = "PartyRTL.TNotebook"
        notebook_style.configure(
            self.notebook_style_name, tabposition="ne", padding=(2, 2),
            background=self.colors["background"],
        )
        # Use a high-contrast selected color independent of theme accent shades.
        # Some Windows ttk themes ignore the legacy selected-tab foreground when
        # a native theme element paints the tab; map both states explicitly and
        # use a light selected background with dark text; even themes that ignore
        # selected-state painting retain a readable foreground.
        selected_tab_bg = "#CFE8E6"
        hover_tab_bg = "#DCEAF2"
        notebook_style.configure(
            "PartyRTL.TNotebook.Tab", anchor="e", justify="right",
            padding=(14, 8), font=(font_family, 9, "bold"),
            background=self.colors["surface"], foreground=self.colors["text"],
        )
        notebook_style.map(
            "PartyRTL.TNotebook.Tab",
            background=[("selected", selected_tab_bg), ("active", hover_tab_bg),
                        ("!selected", self.colors["surface"])],
            foreground=[("selected", "#073B44"), ("active", "#17324D"),
                        ("!selected", self.colors["text"])],
            relief=[("selected", "flat"), ("!selected", "raised")],
        )
        notebook = ttk.Notebook(self.page_content, style=self.notebook_style_name)
        self.notebook = notebook
        notebook.pack(fill="both", expand=True, padx=8, pady=6)
        by_type = tk.Frame(notebook, bg=self.colors["background"])
        documents = tk.Frame(notebook, bg=self.colors["background"])
        adjustments = tk.Frame(notebook, bg=self.colors["background"])
        statement = tk.Frame(notebook, bg=self.colors["background"])
        activities = tk.Frame(notebook, bg=self.colors["background"])
        # ttk.Notebook lays tabs from left to right even when anchored to NE.
        # Add them in reverse logical order so the RTL reading order starts at the right edge.
        # The adjustment tab remains a detailed performance view; the duplicate lower
        # adjustment table in the printable statement is removed separately.
        notebook.add(by_type, text="عملکرد به تفکیک نوع سند")
        notebook.add(documents, text="اسناد عملیاتی")
        notebook.add(adjustments, text="هزینه‌ها و تخفیف‌ها")
        notebook.add(activities, text="آخرین فعالیت‌ها")
        notebook.add(statement, text="ریز حساب‌وکتاب")
        notebook.select(by_type)
        # Create action bars before expanding table hosts so each tab keeps a
        # visible control strip. In particular, the account-turnover tab's
        # print/PDF and Excel actions must not be pushed offscreen by its table.
        for tab_frame in (by_type, documents, adjustments, activities, statement):
            self._add_tab_actions(tab_frame)
        self._fill_by_type(by_type)
        self._fill_documents(documents, sales_service, purchase_service, consignment_service)
        self._fill_adjustments(adjustments, sales_service, purchase_service, consignment_service)
        self._fill_statement(statement)
        self._fill_activities(activities)
        bar = tk.Frame(self.page_content, bg=self.colors["background"])
        bar.pack(fill="x", padx=10, pady=(0, 8))
        build_rtl_caption_button(bar, "بستن", self.window.destroy, font_family, 9,
                                 bg="#6B7280", hover_bg="#7B8492", active_bg="#4B5563").pack(side="left")

    def _schedule_page_scroll_sync(self, _event=None):
        """Coalesce geometry events before updating the whole-page scroll region."""
        if getattr(self, "_page_scroll_sync_pending", False):
            return
        self._page_scroll_sync_pending = True
        try:
            self.window.after_idle(self._sync_page_scroll_region)
        except tk.TclError:
            self._page_scroll_sync_pending = False

    def _sync_page_scroll_region(self):
        self._page_scroll_sync_pending = False
        try:
            # This method already runs after_idle. Calling update_idletasks here
            # opens a nested idle-event loop and used to re-enter global RTL
            # traversal while the performance report was being constructed.
            width = max(1, int(self.page_canvas.winfo_width()))
            viewport_height = max(1, int(self.page_canvas.winfo_height()))
            content_height = max(viewport_height, int(self.page_content.winfo_reqheight()))
            self.page_canvas.itemconfigure(
                self._page_window_item, width=width, height=content_height,
            )
            self.page_canvas.configure(scrollregion=(0, 0, width, content_height))
            if content_height <= viewport_height:
                self.page_canvas.yview_moveto(0.0)
        except (tk.TclError, AttributeError):
            return

    def _on_page_mousewheel(self, event):
        """Scroll the page only where the page background receives the wheel."""
        try:
            delta = int(getattr(event, "delta", 0) or 0)
            if delta:
                units = -1 * int(delta / 120)
                if units == 0:
                    units = -1 if delta > 0 else 1
                self.page_canvas.yview_scroll(units * 3, "units")
                return "break"
        except (tk.TclError, TypeError, ValueError):
            pass
        return None

    def _add_tab_actions(self, parent):
        bar = tk.Frame(parent, bg=self.colors["background"])
        # Place actions at the top, above the expanding table, so they remain
        # visible on short screens and in the account-turnover tab in particular.
        bar.pack(side="top", fill="x", padx=5, pady=(5, 2))
        print_button = build_rtl_caption_button(
            bar, "پیش‌نمایش چاپ / PDF", self.print_current_tab, self.font_family, 9,
            bg=self.colors["accent"],
        )
        print_button.pack(side="right", padx=3)
        excel_button = build_rtl_caption_button(
            bar, "Excel", self.export_current_tab, self.font_family, 9,
            bg="#187A57",
        )
        excel_button.pack(side="right", padx=3)
        parent._report_action_bar = bar
        parent._report_print_button = print_button
        parent._report_excel_button = excel_button
        self._tab_action_buttons[str(parent)] = {
            "bar": bar, "print_pdf": print_button, "excel": excel_button,
        }

    def _money(self, value):
        return format_decimal_persian(int(value or 0))

    def _money_with_currency(self, value):
        return rtl_money_text(self._money(value), getattr(self, "currency_title", "تومان") or "تومان")

    def _tree(self, parent, columns, prefix, right_to_left_order=False,
              reverse_after_first=False):
        style_name, _ = configure_kodkhoda_treeview(self.window, self.font_family, self.theme_name,
                                                    style_prefix=prefix)
        host = tk.Frame(parent, bg=self.colors["surface"])
        host.pack(fill="both", expand=True, padx=4, pady=4)
        keys = tuple(key for key, _t, _w in columns)
        # Treeview's displaycolumns are physically arranged left-to-right.
        # ``reverse_after_first`` preserves the first logical column at the
        # far-left edge, while reversing all following columns. It is used by
        # the operational documents table to leave Status last in RTL reading.
        if reverse_after_first and keys:
            display_keys = (keys[0],) + tuple(reversed(keys[1:]))
        else:
            display_keys = keys if right_to_left_order else tuple(reversed(keys))
        tree = ttk.Treeview(host, columns=keys, displaycolumns=display_keys,
                            show="headings", style=style_name)
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        for key, title, width in columns:
            tree.heading(key, text=title, anchor="e")
            tree.column(key, width=width, minwidth=60, anchor="e", stretch=True)
        scrollbar = ttk.Scrollbar(host, orient="vertical", command=tree.yview)
        scrollbar.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        tree.configure(yscrollcommand=scrollbar.set)
        fill_key = next((key for key in ("description", "detail", "name", "document", "account")
                         if key in display_keys), display_keys[0] if display_keys else None)
        make_treeview_responsive(
            tree, {key: width for key, _title, width in columns}, min_width=48,
            fill_column=fill_key, visible_columns=display_keys,
        )
        self._tab_trees[str(parent)] = tree
        return tree

    def _build_summary(self):
        debit = sum(int(item.get("debit_minor") or 0) for item in self.lines)
        credit = sum(int(item.get("credit_minor") or 0) for item in self.lines)
        net = debit - credit
        dates = [str(item.get("gregorian_date") or "")[:10] for item in self.lines if item.get("gregorian_date")]
        first = PartyLedgerFrame._fmt_date({"gregorian_date": min(dates)}) if dates else "-"
        last = PartyLedgerFrame._fmt_date({"gregorian_date": max(dates)}) if dates else "-"
        roles = "، ".join(self.party.get("role_titles") or ()) or "-"
        strip = tk.Frame(self.page_content, bg=self.colors["surface"], highlightthickness=1,
                         highlightbackground=self.colors["border"])
        strip.pack(fill="x", padx=8, pady=(6, 0))
        try:
            account_balances = self.accounting_service.get_party_balances(self.party["id"], self.currency_code)
        except Exception:
            account_balances = []
        role_rows = []
        for account in account_balances:
            raw = int(account.get("normal_balance_minor") or 0)
            if not raw:
                continue
            account_name = normalize_persian_display(account.get("account_name") or account.get("account_code") or "حساب نامشخص")
            normal_side = account.get("normal_side") or "debit"
            meaning = ("بدهی شخص به ما" if raw > 0 and normal_side == "debit" else
                       "بدهی ما به شخص" if raw < 0 and normal_side == "debit" else
                       "بدهی ما به شخص" if raw > 0 and normal_side == "credit" else
                       "بدهی شخص به ما")
            role_rows.append({
                "account_name": account_name,
                "amount": self._money(abs(raw)),
                "currency": self.currency_title,
                "meaning": meaning,
            })
        cells = (
            ("نقش‌های ثبت‌شده", roles, False),
            ("تعداد گردش‌ها", format_decimal_persian(len(self.lines)), False),
            ("اولین گردش", first, False), ("آخرین گردش", last, False),
            ("جمع بدهکار دفترکل", (self._money(debit), self.currency_title), True),
            ("جمع بستانکار دفترکل", (self._money(credit), self.currency_title), True),
        )
        for caption, value, is_currency in cells:
            cell = tk.Frame(strip, bg=self.colors["surface"])
            cell.pack(side="right", padx=12, pady=4)
            build_rtl_field_caption(cell, caption, self.font_family, 8, self.colors["surface"],
                                    self.colors["muted"], bold=False).pack(anchor="e")
            if is_currency:
                amount, currency = value
                amount_row = tk.Frame(cell, bg=self.colors["surface"])
                amount_row.pack(anchor="e")
                tk.Label(amount_row, text=amount, font=(self.font_family, 10, "bold"), anchor="e",
                         bg=self.colors["surface"], fg=self.colors["text"]).pack(side="right")
                tk.Label(amount_row, text=currency, font=(self.font_family, 9), anchor="e",
                         bg=self.colors["surface"], fg=self.colors["text"]).pack(side="right", padx=(4, 0))
            else:
                tk.Label(cell, text=value, font=(self.font_family, 10, "bold"), anchor="e",
                         bg=self.colors["surface"], fg=self.colors["text"]).pack(anchor="e")
        if role_rows:
            detail = tk.Frame(self.page_content, bg=self.colors["surface"], highlightthickness=1,
                              highlightbackground=self.colors["border"])
            detail.pack(fill="x", padx=8, pady=(4, 2))
            build_rtl_field_caption(
                detail, "مانده به تفکیک حساب (هر نقش جداگانه)", self.font_family, 9,
                self.colors["surface"], self.colors["text"], bold=True,
            ).pack(fill="x", padx=8, pady=(5, 2))
            rows_host = tk.Frame(detail, bg=self.colors["surface"])
            rows_host.pack(fill="x", padx=6, pady=(1, 6))
            for row_index, item in enumerate(role_rows):
                row = tk.Frame(
                    rows_host, bg=self.colors["surface"],
                    highlightthickness=1, highlightbackground=self.colors["border"],
                )
                row.pack(fill="x", pady=2)
                account_cell = tk.Frame(row, bg=self.colors["surface"])
                account_cell.pack(side="right", fill="x", expand=True, padx=8, pady=5)
                tk.Label(
                    account_cell, text=item["account_name"], font=(self.font_family, 9, "bold"),
                    bg=self.colors["surface"], fg=self.colors["text"], anchor="e", justify="right",
                ).pack(anchor="e", fill="x")
                amount_cell = tk.Frame(row, bg=self.colors["surface"])
                amount_cell.pack(side="right", padx=8, pady=5)
                # Amount and unit are separate widgets to make the visual RTL
                # order deterministic on Windows/Tk instead of relying on bidi.
                tk.Label(
                    amount_cell, text=item["amount"], font=(self.font_family, 9, "bold"),
                    bg=self.colors["surface"], fg=self.colors["text"], anchor="e",
                ).pack(side="right")
                tk.Label(
                    amount_cell, text=item["currency"], font=(self.font_family, 8),
                    bg=self.colors["surface"], fg=self.colors["text"], anchor="e",
                ).pack(side="right", padx=(4, 0))
                meaning_cell = tk.Frame(row, bg=self.colors["surface"])
                meaning_cell.pack(side="right", fill="x", expand=True, padx=8, pady=5)
                tk.Label(
                    meaning_cell, text=item["meaning"], font=(self.font_family, 8),
                    bg=self.colors["surface"], fg=self.colors["muted"], anchor="e", justify="right",
                ).pack(anchor="e", fill="x")
        tk.Label(self.page_content,
                 text="جمع بدهکار و بستانکار بالا، جمع گردش دفترکل است؛ برای فهم اینکه شخص بابت کدام نقش بدهکار یا بستانکار است، مانده‌های تفکیکی حساب را ملاک قرار دهید.",
                 font=(self.font_family, 8), bg=self.colors["background"], fg=self.colors["muted"],
                 anchor="e", justify="right", wraplength=940).pack(fill="x", padx=10, pady=(2, 4))

    def _fill_by_type(self, parent):
        tree = self._tree(parent, (("credit", "جمع بستانکار", 150), ("debit", "جمع بدهکار", 150),
                                   ("count", "تعداد", 80), ("title", "نوع سند", 260)), "PerfByType")
        for title, count, debit, credit in summarize_by_source(self.lines):
            insert_kodkhoda_row(tree, "", "end", values=(
                self._money_with_currency(credit), self._money_with_currency(debit),
                format_decimal_persian(count), title))

    def _fill_documents(self, parent, sales_service, purchase_service, consignment_service):
        """Show all source documents in one newest-first timeline with a Jalali date range."""
        columns = (
            ("status", "وضعیت", 75), ("date", "تاریخ", 82), ("number", "شماره سند", 108),
            ("kind", "نوع ردیف", 110), ("detail", "کالا / شرح مرتبط", 310),
            ("quantity", "مقدار", 110), ("amount", "مبلغ", 125),
        )

        filter_bar = tk.Frame(parent, bg=self.colors["surface"],
                              highlightthickness=1, highlightbackground=self.colors["border"])
        filter_bar.pack(side="top", fill="x", padx=5, pady=(4, 2))
        self.documents_from_date_var = tk.StringVar(master=filter_bar, value="")
        self.documents_to_date_var = tk.StringVar(master=filter_bar, value="")

        from_group = tk.Frame(filter_bar, bg=self.colors["surface"])
        from_group.pack(side="right", padx=4, pady=4)
        build_rtl_field_caption(
            from_group, "از تاریخ شمسی", self.font_family, 8, self.colors["surface"],
            self.colors["text"], bold=True,
        ).pack(side="right", padx=(0, 5))
        self.documents_from_date_holder = build_jalali_date_input(
            from_group, self.documents_from_date_var, self.font_family, self.theme_name,
            width=10, clearable=True, bg=self.colors["surface"],
        )
        self.documents_from_date_holder.pack(side="right")
        self.documents_from_date_entry = self.documents_from_date_holder.entry

        to_group = tk.Frame(filter_bar, bg=self.colors["surface"])
        to_group.pack(side="right", padx=4, pady=4)
        build_rtl_field_caption(
            to_group, "تا تاریخ شمسی", self.font_family, 8, self.colors["surface"],
            self.colors["text"], bold=True,
        ).pack(side="right", padx=(0, 5))
        self.documents_to_date_holder = build_jalali_date_input(
            to_group, self.documents_to_date_var, self.font_family, self.theme_name,
            width=10, clearable=True, bg=self.colors["surface"],
        )
        self.documents_to_date_holder.pack(side="right")
        self.documents_to_date_entry = self.documents_to_date_holder.entry

        build_rtl_caption_button(
            filter_bar, "اعمال فیلتر", self._apply_documents_date_filter, self.font_family, 8,
            bg=self.colors["accent"],
        ).pack(side="right", padx=3, pady=4)
        build_rtl_caption_button(
            filter_bar, "پاک‌کردن", self._clear_documents_date_filter, self.font_family, 8,
            bg="#6B7280", hover_bg="#7B8492", active_bg="#4B5563",
        ).pack(side="right", padx=3, pady=4)
        self.documents_filter_status = tk.Label(
            filter_bar, text="", bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 8), anchor="e", justify="right",
        )
        self.documents_filter_status.pack(side="left", padx=8, pady=4)
        self.documents_from_date_entry.bind(
            "<Return>", lambda _event: self._apply_documents_date_filter(),
        )
        self.documents_to_date_entry.bind(
            "<Return>", lambda _event: self._apply_documents_date_filter(),
        )
        self.documents_from_date_entry.bind(
            "<<DateSelected>>", lambda _event: self._apply_documents_date_filter(show_errors=False), add="+",
        )
        self.documents_to_date_entry.bind(
            "<<DateSelected>>", lambda _event: self._apply_documents_date_filter(show_errors=False), add="+",
        )

        # In operational documents, keep Status as the final column in RTL reading
        # order (far-left physically), and reverse the remaining columns starting
        # from Date. The underlying logical keys and inserted row values stay intact.
        tree = self._tree(parent, columns, "PerfDocs", reverse_after_first=True)
        self.documents_tree = tree
        roles = set(self.party.get("roles") or ())
        sources = []
        if "customer" in roles and sales_service is not None:
            sources.append(("فاکتور فروش", sales_service,
                            lambda: sales_service.list_invoices(customer_party_id=self.party["id"]),
                            "sales_invoice"))
        if "supplier" in roles and purchase_service is not None:
            sources.append(("فاکتور خرید", purchase_service,
                            lambda: purchase_service.list_invoices(supplier_party_id=self.party["id"]),
                            "purchase_invoice"))
        if "cargo_owner" in roles and consignment_service is not None:
            sources.append(("محموله امانی", consignment_service,
                            lambda: consignment_service.list(owner_party_id=self.party["id"]),
                            "consignment"))

        adjustments, _summary = collect_party_performance_adjustments(
            self.party, sales_service=sales_service, purchase_service=purchase_service,
            consignment_service=consignment_service, accounting_service=self.accounting_service,
            default_currency_code=getattr(self, "currency_code", "IRT"),
        )
        by_document = {}
        for detail in adjustments:
            by_document.setdefault(str(detail.get("document_no") or "").strip(), []).append(detail)

        groups = []
        used = set()
        for kind_title, service, loader, source_kind in sources:
            try:
                documents = [dict(row) for row in (loader() or ())]
            except Exception:
                documents = []
            for header in documents:
                doc = header
                try:
                    getter = (getattr(service, "get", None) if source_kind == "consignment"
                              else getattr(service, "get_invoice", None))
                    full = getter(header.get("id")) if callable(getter) else None
                    if full:
                        doc = dict(full)
                except Exception:
                    pass

                number = str(doc.get("document_no") or "—").strip()
                status = normalize_persian_display(doc.get("status") or "—")
                date_text = normalize_persian_display(doc.get("jalali_date") or "—")
                currency = doc.get("base_currency") or getattr(self, "currency_code", "IRT")
                line_count = len(doc.get("lines") or ())
                header_detail = "سند اصلی"
                if line_count:
                    header_detail = "{} قلم کالا؛ جزئیات در ردیف‌های بعدی".format(
                        format_decimal_persian(line_count))
                header_amount = "—"
                if doc.get("final_amount_minor") not in (None, ""):
                    header_amount = rtl_money_text(
                        format_decimal_persian(_performance_int(doc.get("final_amount_minor"))),
                        CURRENCY_TITLES.get(currency, currency),
                    )
                group_rows = [(
                    status, date_text, normalize_persian_display(number), kind_title,
                    header_detail, "—", header_amount,
                )]
                for line in performance_document_line_rows(doc, source_kind, currency):
                    group_rows.append((
                        status, date_text, normalize_persian_display(number), line["kind"],
                        normalize_persian_display(line["detail"]),
                        normalize_persian_display(line["quantity"]), line["amount"],
                    ))

                # Keep each document's details attached to that document, while
                # allowing invoices from different source types to be globally sorted.
                for detail in sorted(by_document.get(number, ()), key=_adjustment_display_rank):
                    used.add(id(detail))
                    detail_currency = detail.get("currency_code") or currency
                    amount = rtl_money_text(
                        self._money(detail.get("amount_minor")),
                        CURRENCY_TITLES.get(detail_currency, detail_currency),
                    )
                    waybill = detail.get("waybill_reference_no") or ""
                    route = ""
                    if detail.get("route_from") or detail.get("route_to"):
                        route = " | مسیر {} تا {}".format(
                            detail.get("route_from") or "—", detail.get("route_to") or "—")
                    description_parts = [detail.get("detail") or "—"]
                    if detail.get("responsibility"):
                        description_parts.append("مسئولیت {}".format(detail.get("responsibility")))
                    if waybill and waybill != "—":
                        description_parts.append("بارنامه {}".format(waybill))
                    if route:
                        description_parts.append(route.strip(" |"))
                    group_rows.append((
                        normalize_persian_display(detail.get("status") or status),
                        normalize_persian_display(detail.get("date") or date_text),
                        normalize_persian_display(number),
                        normalize_persian_display(detail.get("kind") or "جزئیات مرتبط"),
                        normalize_persian_display(" | ".join(description_parts)), "—", amount,
                    ))

                groups.append({
                    "sort_date": self._performance_document_iso_date(doc),
                    "sort_key": number,
                    "rows": group_rows,
                    "document": True,
                })

        # Adjustments without a loaded source document remain visible as standalone
        # groups and take part in the same global chronological order.
        for detail in adjustments:
            if id(detail) in used:
                continue
            currency = detail.get("currency_code") or getattr(self, "currency_code", "IRT")
            waybill = detail.get("waybill_reference_no") or ""
            description_parts = [detail.get("detail") or "—"]
            if detail.get("responsibility"):
                description_parts.append("مسئولیت {}".format(detail.get("responsibility")))
            if waybill and waybill != "—":
                description_parts.append("بارنامه {}".format(waybill))
            amount = rtl_money_text(self._money(detail.get("amount_minor")),
                                    CURRENCY_TITLES.get(currency, currency))
            row = (
                normalize_persian_display(detail.get("status") or "—"),
                normalize_persian_display(detail.get("date") or "—"),
                normalize_persian_display(detail.get("document_no") or "—"),
                normalize_persian_display(detail.get("kind") or "جزئیات مرتبط"),
                normalize_persian_display(" | ".join(description_parts)), "—", amount,
            )
            groups.append({
                "sort_date": self._performance_document_iso_date({"jalali_date": detail.get("date")}),
                "sort_key": str(detail.get("document_no") or ""),
                "rows": [row],
                "document": False,
            })

        self.documents_groups = sorted(
            groups, key=lambda item: (item.get("sort_date") or "", item.get("sort_key") or ""),
            reverse=True,
        )
        self._apply_documents_date_filter(show_errors=False)

    @staticmethod
    def _performance_document_iso_date(document):
        """Return an ISO date from a source row without confusing Jalali and Gregorian years."""
        document = document or {}
        for key in ("gregorian_date", "date", "jalali_date"):
            raw = to_standard_digits(str(document.get(key) or "")).strip()
            if not raw or raw in ("—", "-"):
                continue
            first_ten = raw[:10]
            if len(first_ten) == 10 and first_ten[4] == "-":
                try:
                    return date.fromisoformat(first_ten).isoformat()
                except ValueError:
                    pass
            try:
                parsed = parse_jalali_date(raw)
                if parsed is not None:
                    return parsed.isoformat()
            except (ValueError, TypeError):
                continue
        return ""

    def _apply_documents_date_filter(self, show_errors=True):
        """Filter document groups by the user's inclusive Jalali date range."""
        try:
            start_date = parse_jalali_date(self.documents_from_date_var.get())
            end_date = parse_jalali_date(self.documents_to_date_var.get())
        except ValueError as exc:
            if show_errors:
                messagebox.showwarning("بررسی بازه تاریخ", str(exc), parent=self.window)
            return False
        if start_date and end_date and start_date > end_date:
            if show_errors:
                messagebox.showwarning(
                    "بررسی بازه تاریخ", "تاریخ شروع نمی‌تواند بعد از تاریخ پایان باشد.",
                    parent=self.window,
                )
            return False

        start_iso = start_date.isoformat() if start_date else ""
        end_iso = end_date.isoformat() if end_date else ""
        shown = []
        for group in getattr(self, "documents_groups", ()):
            sort_date = group.get("sort_date") or ""
            if start_iso and (not sort_date or sort_date < start_iso):
                continue
            if end_iso and (not sort_date or sort_date > end_iso):
                continue
            shown.append(group)

        tree = getattr(self, "documents_tree", None)
        if tree is None:
            return False
        tree.delete(*tree.get_children(""))
        for group in shown:
            for row in group.get("rows", ()):
                insert_kodkhoda_row(tree, "", "end", values=row)
        if hasattr(self, "documents_filter_status"):
            self.documents_filter_status.configure(
                text="نمایش {} گروه از {}".format(
                    format_decimal_persian(len(shown)),
                    format_decimal_persian(len(getattr(self, "documents_groups", ()))),
                )
            )
        if not shown:
            self.documents_filter_status.configure(text="در این بازه سندی پیدا نشد.")
        return True

    def _clear_documents_date_filter(self):
        self.documents_from_date_var.set("")
        self.documents_to_date_var.set("")
        self._apply_documents_date_filter(show_errors=False)

    def _fill_adjustments(self, parent, sales_service, purchase_service, consignment_service):
        """Show freight, discounts and return credits tied to this exact party."""
        self.adjustment_items, self.adjustment_summary = collect_party_performance_adjustments(
            self.party, sales_service=sales_service, purchase_service=purchase_service,
            consignment_service=consignment_service, accounting_service=self.accounting_service,
            default_currency_code=getattr(self, "currency_code", "IRT"),
        )
        summary_host = tk.Frame(parent, bg=self.colors["background"])
        summary_host.pack(fill="x", padx=5, pady=(5, 2))
        currencies = sorted(self.adjustment_summary)
        if not currencies:
            empty_summary = "هزینه یا تخفیف قطعیِ مرتبط با این شخص ثبت نشده است."
            tk.Label(summary_host, text=empty_summary, bg=self.colors["background"],
                     fg=self.colors["muted"], font=(self.font_family, 9), anchor="e",
                     justify="right").pack(fill="x", padx=5, pady=5)
        else:
            summary_specs = (
                ("اثر هزینه حمل بر مانده", "freight", "#E7F1FB", "#244C82"),
                ("جمع تخفیف قطعی", "discount", "#FFF2D7", "#80510A"),
                ("جمع اعتبار برگشت قطعی", "credit", "#E5F3E9", "#23613B"),
                ("سایر هزینه‌های مرتبط", "other_expense", "#FCE9E2", "#8A3E25"),
            )
            for caption, key, background, foreground in summary_specs:
                cell = tk.Frame(summary_host, bg=background, highlightthickness=1,
                                highlightbackground=self.colors["border"])
                cell.pack(side="right", fill="x", expand=True, padx=3, pady=2)
                build_rtl_field_caption(cell, caption, self.font_family, 8, background,
                                        foreground, bold=False).pack(anchor="e", padx=7, pady=(4, 0))
                values = []
                for currency in currencies:
                    amount = self.adjustment_summary[currency].get(key, 0)
                    if amount:
                        values.append(rtl_money_text(
                            format_decimal_persian(amount), CURRENCY_TITLES.get(currency, currency)))
                text_value = "، ".join(values) if values else "۰"
                tk.Label(cell, text=text_value, bg=background, fg=foreground,
                         font=(self.font_family, 10, "bold"), anchor="e",
                         justify="right").pack(anchor="e", padx=7, pady=(0, 5))
        note = tk.Label(
            parent,
            text="هر ردیف به فاکتور یا بارنامه مرتبط است. هزینه‌ای که فروشگاه به‌جای صاحب بار پرداخته با مبلغ منفی از طلب او کسر می‌شود؛ برگشت همان هزینه اثر مثبت دارد. فقط اسناد تأییدشده در جمع‌های بالا محاسبه شده‌اند.",
            bg=self.colors["background"], fg=self.colors["muted"],
            font=(self.font_family, 8), anchor="e", justify="right", wraplength=900,
        )
        note.pack(fill="x", padx=8, pady=(1, 4))
        host = tk.Frame(parent, bg=self.colors["surface"])
        host.pack(fill="both", expand=True, padx=4, pady=4)
        style_name, _ = configure_kodkhoda_treeview(
            self.window, self.font_family, self.theme_name, style_prefix="PerfAdjustments")
        keys = tuple(key for key, _title, _width in PERFORMANCE_ADJUSTMENT_COLUMNS)
        # Match the right-to-left column reversal approved for the account
        # turnover table: the last previously visible column starts at the
        # right edge, and the row values remain keyed to the original columns.
        display_keys = keys
        tree = ttk.Treeview(host, columns=keys, displaycolumns=display_keys, show="headings",
                            style=style_name, selectmode="browse")
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        for key, title, width in PERFORMANCE_ADJUSTMENT_COLUMNS:
            tree.heading(key, text=title, anchor="e")
            tree.column(key, width=width, minwidth=70, anchor="e", stretch=True)
        vertical = ttk.Scrollbar(host, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vertical.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        make_treeview_responsive(
            tree, {key: width for key, _title, width in PERFORMANCE_ADJUSTMENT_COLUMNS},
            min_width=48, fill_column="detail", visible_columns=display_keys,
        )
        host.grid_rowconfigure(0, weight=1)
        host.grid_columnconfigure(0, weight=1)
        self.adjustment_tree = tree
        self._tab_trees[str(parent)] = tree
        for item in self.adjustment_items:
            currency = item.get("currency_code") or "IRT"
            amount_text = rtl_money_text(self._money(item.get("amount_minor")),
                                         CURRENCY_TITLES.get(currency, currency))
            insert_kodkhoda_row(tree, "", "end", values=(
                normalize_persian_display(item.get("status") or "—"),
                CURRENCY_TITLES.get(currency, currency), amount_text,
                normalize_persian_display(item.get("route_to") or "—"),
                normalize_persian_display(item.get("route_from") or "—"),
                normalize_persian_display(item.get("waybill_reference_no") or "—"),
                normalize_persian_display(item.get("document_no") or "—"),
                normalize_persian_display(item.get("responsibility") or "—"),
                normalize_persian_display(item.get("detail") or "—"),
                normalize_persian_display(item.get("kind") or "—"),
                normalize_persian_display(item.get("date") or "—"),
            ))
        if not self.adjustment_items:
            tk.Label(host, text="برای این شخص هزینه حمل، تخفیف یا اعتبار برگشت مستقلی پیدا نشد.",
                     bg=self.colors["surface"], fg=self.colors["muted"],
                     font=(self.font_family, 9), anchor="e", justify="right").place(
                         relx=0.98, rely=0.5, anchor="e")

    def _current_tab_table(self):
        selected = self.notebook.select()
        tab_title = self.notebook.tab(selected, "text")
        tree = self._tab_trees.get(str(selected))
        if tree is None:
            # Tk may return the widget path with a normalized string; match by parent path.
            tree = next((value for key, value in self._tab_trees.items()
                         if key == selected or str(value.master.master) == selected), None)
        if tree is not None:
            headers = [tree.heading(key, "text") for key in tree["columns"]]
            rows = [tree_logical_values(tree, item) for item in tree.get_children("")]
            return headers, rows

        if tab_title == "آخرین فعالیت‌ها":
            headers = ("تاریخ", "فعالیت", "شماره سند", "نوع مبلغ", "مبلغ", "شرح")
            rows = []
            for item in self.activity_items():
                fields = {str(label): value for label, value, _tone in item.get("fields", ())}
                amount_label = "بدهکار" if fields.get("بدهکار") else "بستانکار"
                amount_value = fields.get(amount_label, "—")
                rows.append((
                    normalize_persian_display(item.get("time") or "—"),
                    normalize_persian_display(item.get("title") or "—"),
                    normalize_persian_display(fields.get("سند") or "—"),
                    amount_label,
                    normalize_persian_display(amount_value),
                    normalize_persian_display(fields.get("شرح") or "—"),
                ))
            return headers, rows

        messagebox.showinfo("خروجی گزارش", "جدول این زبانه برای خروجی آماده نیست.", parent=self.window)
        return None

    def _current_tab_report_title(self):
        party_name = normalize_persian_display(self.party.get("display_name") or "شخص")
        tab_title = normalize_persian_display(self.notebook.tab(self.notebook.select(), "text"))
        return "گزارش عملکرد {} - {}".format(party_name, tab_title)

    def export_current_tab(self):
        data = self._current_tab_table()
        if data is None:
            return False
        from rasme_kasebi_persian.ui.report_output_utils import export_table_to_excel
        return export_table_to_excel(
            self.window, self._current_tab_report_title(), data[0], data[1], self.colors,
            footer_text="گروه تجاری الماس | رسم کاسبی",
        )

    def print_current_tab(self):
        data = self._current_tab_table()
        if data is None:
            return False
        from rasme_kasebi_persian.ui.report_output_utils import print_table_report
        try:
            # The performance report must follow the same workflow as other reports:
            # first open a complete browser print preview, then let the user choose
            # a physical printer or Save as PDF from that preview. Do not write a PDF
            # directly from this tab action. All five tabs share this route.
            return print_table_report(
                self.window, self._current_tab_report_title(), data[0], data[1], self.theme_name,
                filter_summary="زبانه: {}".format(self.notebook.tab(self.notebook.select(), "text")),
                purpose="print",
            )
        except Exception as exc:
            messagebox.showerror("چاپ گزارش", "آماده‌سازی گزارش چاپی ناموفق بود.\nجزئیات: {}".format(str(exc)[:500]), parent=self.window)
            return False

    def activity_items(self, limit=60):
        """آخرین فعالیت‌های شخص به شکل ردیف‌های ساختاریافته؛ تازه‌ترین اول."""
        items = []
        for item in reversed(self.lines[-limit:]):
            debit, credit = int(item.get("debit_minor") or 0), int(item.get("credit_minor") or 0)
            amount_label = "بدهکار" if debit else "بستانکار"
            amount = debit or credit
            items.append({
                "title": source_title(item) + " ثبت شد",
                "time": PartyLedgerFrame._fmt_date(item),
                "tone": "info" if debit else "success",
                "fields": [
                    ("سند", item.get("source_document_no_snapshot") or str(item.get("journal_no") or "-"), "normal"),
                    (amount_label, rtl_money_text(self._money(amount), self.currency_title),
                     "danger" if debit else "success"),
                    ("شرح", "{}{}".format(
                        item.get("description") or item.get("journal_description") or "-",
                        (" | " + "؛ ".join(
                            "چک {} | بانک {}".format(
                                to_persian_digits(normalize_persian_display(detail.get("cheque_number_snapshot") or "—")),
                                normalize_persian_display(detail.get("bank_name_snapshot") or "بانک نامشخص"),
                            ) for detail in (item.get("cheque_details") or ())
                        )) if item.get("cheque_details") else "",
                    ), "muted"),
                ],
            })
        return items

    def _fill_activities(self, parent):
        feed = build_activity_feed(parent, self.activity_items(), self.font_family, self.theme_name,
                                   empty_text="فعالیتی برای این شخص ثبت نشده است.")
        feed.pack(fill="both", expand=True, padx=4, pady=4)

    def _fill_statement(self, parent):
        # Reverse the previous displayed column order. The logical tuple remains
        # stable for row creation/export, while displaycolumns is explicitly changed
        # through the common _tree helper.
        tree = self._tree(
            parent, self.statement_columns, "PerfStatement", right_to_left_order=False,
        )
        calculated_lines, _closing = calculate_party_running_balances(self.lines, 0)
        # Calculate running balances in chronological order first, then display
        # the rows newest-to-oldest. Reversing only the presentation preserves
        # the historical balance shown on each row.
        display_lines = list(reversed(calculated_lines))
        vat_cache = {}
        for item in display_lines:
            debit, credit = int(item.get("debit_minor") or 0), int(item.get("credit_minor") or 0)
            running = int(item.get("balance_after_minor", 0) or 0)
            vat_minor = (statement_vat_minor(item, self.sales_service, self.purchase_service,
                                              self.consignment_service, vat_cache)
                         if self.vat_enabled else 0)
            row = {
                "balance": "{} — {}".format(self._money_with_currency(abs(running)), side_label(running)),
                "credit": self._money_with_currency(credit) if credit else "—",
                "vat": self._money_with_currency(vat_minor) if vat_minor else "—",
                "detail_amount": "—", "debit": self._money_with_currency(debit) if debit else "—",
                "description": normalize_persian_display(item.get("description") or item.get("journal_description") or ""),
                "document": normalize_persian_display(item.get("source_document_no_snapshot") or source_title(item)),
                "journal": normalize_persian_display(str(item.get("journal_no") or "")),
                "date": PartyLedgerFrame._fmt_date(item),
                "account": normalize_persian_display(item.get("account_name") or item.get("account_code") or "حساب نامشخص"),
            }
            insert_kodkhoda_row(tree, "", "end", values=tuple(row[key] for key, _title, _width in getattr(self, "statement_columns", STATEMENT_COLUMNS)))
