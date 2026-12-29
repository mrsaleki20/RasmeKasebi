"""گزارش‌های عملیاتی محموله، عودت و حواله تحویل.

این ماژول فقط داده‌های ثبت‌شده را می‌خواند و هیچ سند یا مانده‌ای را تغییر نمی‌دهد.
تمام خروجی‌ها با الگوی مشترک گزارش، فونت وزیرمتن، تاریخ شمسی و ارقام فارسی ساخته می‌شوند.
"""
import base64
import html
import tempfile
import zipfile
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter as tk

from rasme_kasebi_persian.core.jalali import (
    format_jalali, jalali_to_gregorian, to_persian_digits,
)
from rasme_kasebi_persian.ui.brand_assets import get_brand_asset_paths
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button,
    build_kodkhoda_header,
    build_kodkhoda_section,
    build_rtl_field_caption,
    configure_kodkhoda_tree_rows,
    configure_kodkhoda_treeview,
    theme_colors, configure_rtl_combobox, bind_mousewheel_scrolling,
)
from rasme_kasebi_persian.ui.local_printing import open_local_html_file
from rasme_kasebi_persian.ui.language_style import translate_caption
from rasme_kasebi_persian.ui.excel_menu import post_excel_export_menu
from rasme_kasebi_persian.ui.jalali_date_picker import JalaliCalendarPopup
from rasme_kasebi_persian.ui.report_layout import (
    metadata_grid_html, metadata_groups_html, metadata_filter_columns,
    report_layout_css, subtitle_to_metadata_fields, record_audit_display,
    directional_report_value_html,
)
from rasme_shared_core.persian_text import (
    to_standard_digits, rtl_money_text, rtl_isolated_text_run, rtl_text_run,
    normalize_number_unit_order,
)
from rasme_shared_core.financial_setup import CURRENCY_TITLES, format_decimal_persian
from rasme_shared_core.print_footer import FOOTER_CSS, FOOTER_TEXT, footer_html
from rasme_kasebi_persian.ui.localized_excel import write_xlsx
from rasme_shared_core.sales import (
    format_cargo_mark_display, format_public_cargo_mark_display, return_stock_state_summary,
)
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen
from rasme_kasebi_persian.ui.status_highlights import (
    lifecycle_status_tag, configure_lifecycle_status_tags,
)


def _report_widget_cell_value(column, value):
    """Prepare a single report cell for classic Tk's RTL renderer.

    Tk 8.6 on older Windows builds does not implement every Unicode isolate
    control consistently. Numeric identifiers therefore remain atomic plain
    strings (their columns are centered); prose cells use the shared RTL
    isolator for independent numeric/Latin segments. Parentheses and their
    contents remain in their original logical order and are not reversed.
    Measurement values are always normalized to
    `number + unit + optional parenthetical note`.
    """
    import re

    text_value = normalize_number_unit_order(_text(value))
    # Remove inherited presentation controls before applying exactly one
    # well-defined rendering policy. Business values remain unchanged.
    for marker in ("\u200e", "\u200f", "\u2066", "\u2067", "\u2068", "\u2069"):
        text_value = text_value.replace(marker, "")
    if column in ("quantity", "base_quantity", "net_weight"):
        number_chars = r"0-9۰-۹٠-٩"
        number_pattern = r"[" + number_chars + r"][" + number_chars + r".,٬٫]*"
        # Legacy values may have several unit words before the number, e.g.
        # "بسته کیلوگرم ۱". Move the trailing numeric token in front of the
        # complete unit phrase, rather than only swapping the nearest unit.
        match = re.match(r"^(.+?)\s+(" + number_pattern + r")(\s*\([^()]*\))?$", text_value)
        if match and any(unit in match.group(1) for unit in (
                "کیلوگرم", "کیلو", "گرم", "تن", "لیتر", "متر", "عدد",
                "بسته", "کارتن", "جعبه", "شاخه", "رول", "کیسه", "گونی")):
            text_value = "{} {}{}".format(match.group(2), match.group(1).strip(), match.group(3) or "")
    # Do not isolate each number with LRM here. Classic Windows Tk can then
    # visually move currency/measurement words before the number despite the
    # logical string being number-first. A single RTL paragraph mark preserves
    # the intended visual order in this report's mixed Persian/numeric cells.
    if column in ("document_no", "product_code"):
        return text_value
    # On single-line Treeview report previews, a leading RLM alone can let a
    # number inside «شماره فاکتور ...» jump to the beginning of the sentence.
    # Use the same token-level isolation already used by the warning renderer
    # for explicit document-reference sentences, while leaving amounts and
    # ordinary prose under the established number/unit rule.
    if "شماره" in text_value and re.search(r"[0-9۰-۹٠-٩]", text_value):
        return rtl_isolated_text_run(text_value)
    return rtl_text_run(text_value)



def purchase_sales_summary_fields(summary_text):
    """Split purchase/sales summary into understandable label/value cards.

    Cash-sale summaries historically put count and amount together in one mixed
    RTL sentence. Split them into separate count and amount fields so users can
    read each number and its currency without guessing which value it describes.
    """
    control_marks = {"\u200e", "\u200f", "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
                     "\u2066", "\u2067", "\u2068", "\u2069"}
    plain = "".join(char for char in str(summary_text or "") if char not in control_marks)
    result = []
    for part in plain.split("|"):
        part = part.strip()
        if not part:
            continue
        if ":" not in part:
            result.append(("توضیحات گزارش", part, "filter-field"))
            continue
        label, value = (piece.strip() for piece in part.split(":", 1))
        if not label or not value:
            continue
        if label in ("فروش نقدی", "سایر فروش‌ها"):
            # Example: ۳ (۱۲٬۰۰۰ تومان) -> count and amount as independent fields.
            import re
            match = re.match(r"^([0-9۰-۹٠-٩]+)\s*\((.+)\)$", value)
            if match:
                kind = "نقدی" if label == "فروش نقدی" else "غیرنقدی"
                result.append(("تعداد فروش {}".format(kind), match.group(1).strip(), "filter-field"))
                result.append(("مبلغ فروش {}".format(kind), normalize_number_unit_order(match.group(2).strip()),
                               "filter-field purchase-sales-money"))
                continue
        class_name = "filter-field"
        if "مبلغ" in label or label in ("فروش نقدی", "سایر فروش‌ها"):
            value = normalize_number_unit_order(value)
            class_name += " purchase-sales-money"
        result.append((label, value, class_name))
    return result


REPORT_DEFINITIONS = {
    "گزارش محموله‌ها و صاحبان بار": {
        "kind": "consignments",
        "headers": (
            ("document_no", "شماره محموله"), ("jalali_date", "تاریخ"),
            ("owner", "صاحب بار"), ("warehouse", "انبار مقصد"),
            ("status", "وضعیت"), ("product", "کالا"),
            ("mark", "علامت بار"), ("grade", "درجه"),
            ("quantity", "مقدار تحویلی"), ("net_weight", "وزن خالص (کیلوگرم)"),
            ("registered_by", "ثبت‌کننده"), ("registered_at", "تاریخ و ساعت ثبت"),
        ),
        "status_values": ("همه وضعیت‌ها", "پیش‌نویس", "تأییدشده", "لغوشده"),
    },
    "گزارش عودت‌ها": {
        "kind": "returns",
        "headers": (
            ("return_type", "نوع عودت"), ("document_no", "شماره سند عودت"),
            ("jalali_date", "تاریخ"), ("source_document_no", "سند مرجع"),
            ("party", "طرف حساب"), ("status", "وضعیت"),
            ("product", "کالا"), ("mark", "علامت بار"),
            ("quantity", "مقدار عودت"), ("base_quantity", "مقدار به واحد پایه"),
            ("disposition", "تعیین تکلیف انبار"),
            ("reason", "علت عودت"), ("registered_by", "ثبت‌کننده"),
            ("registered_at", "تاریخ و ساعت ثبت"),
        ),
        "status_values": ("همه وضعیت‌ها", "پیش‌نویس", "تأییدشده", "قطعی", "لغوشده"),
    },
    "گزارش حواله‌های تحویل": {
        "kind": "deliveries",
        "headers": (
            ("document_no", "شماره حواله"), ("jalali_date", "تاریخ"),
            ("sales_document_no", "شماره فاکتور"), ("customer", "مشتری"),
            ("receiver", "تحویل‌گیرنده"), ("warehouse", "انبار"),
            ("product", "کالا"), ("mark", "علامت بار"),
            ("quantity", "مقدار تحویل"), ("base_quantity", "مقدار به واحد پایه"),
            ("registered_by", "ثبت‌کننده"), ("registered_at", "تاریخ و ساعت ثبت"),
        ),
        "status_values": ("همه حواله‌ها", "قطعی"),
    },
    "گزارش خرید و فروش": {
        "kind": "purchases_sales",
        "headers": (
            ("transaction_type", "نوع عملیات"), ("sale_payment_kind", "نوع تسویه فروش"),
            ("document_no", "شماره فاکتور"),
            ("jalali_date", "تاریخ"), ("party", "طرف حساب"),
            ("warehouse", "انبار"), ("product_code", "کد کالا"),
            ("product", "کالا"), ("cargo_mark", "علامت بار"),
            ("quantity", "مقدار فاکتور"), ("base_quantity", "مقدار به واحد پایه"),
            ("price_basis", "مبنای قیمت"), ("unit_price", "قیمت واحد"), ("gross_amount", "مبلغ ناخالص ردیف"),
            ("discount_amount", "تخفیف ردیف و سهم تخفیف کل"),
            ("net_amount", "مبلغ خالص ردیف"), ("vat_amount", "مالیات و عوارض ردیف"),
            ("document_total", "مبلغ نهایی فاکتور"),
            ("status", "وضعیت"),
            ("registered_by", "ثبت‌کننده"), ("registered_at", "تاریخ و ساعت ثبت"),
        ),
        "status_values": ("همه وضعیت‌ها", "پیش‌نویس", "تأییدشده", "لغوشده"),
        "type_values": ("همه عملیات", "خرید", "فروش"),
    },
}


def _text(value):
    return str(value if value is not None else "").strip()


def _number(value):
    try:
        number = Decimal(str(value if value not in (None, "") else "0"))
        if not number.is_finite():
            return "—"
        rendered = format(number.normalize(), "f")
        left, dot, right = rendered.partition(".")
        left = "{:,}".format(int(left)).replace(",", "٬")
        rendered = left + (("٫" + right.rstrip("0")) if dot and right.rstrip("0") else "")
        return to_persian_digits(rendered)
    except (InvalidOperation, ValueError, TypeError):
        return to_persian_digits(_text(value) or "—")


def _jalali_date(value):
    raw = _text(value)
    if not raw:
        return "—"
    try:
        if len(raw) >= 10 and raw[4] == "-":
            parsed = date.fromisoformat(raw[:10])
            return format_jalali(parsed, persian_digits=True)
        return to_persian_digits(raw.replace("-", "/"))
    except (TypeError, ValueError):
        return to_persian_digits(raw)


def _iso_date(value):
    """Normalize a Jalali or ISO date filter into an ISO Gregorian date."""
    raw = to_standard_digits(_text(value)).replace("-", "/").replace(".", "/")
    if not raw:
        return ""
    parts = raw.split("/")
    if len(parts) != 3:
        raise ValueError("تاریخ را به‌شکل سال/ماه/روز وارد کنید.")
    try:
        year, month, day = (int(part) for part in parts)
        if year < 1700:
            return jalali_to_gregorian(year, month, day).isoformat()
        return date(year, month, day).isoformat()
    except (TypeError, ValueError):
        raise ValueError("تاریخ واردشده معتبر نیست.")


def _flatten_consignment_rows(consignment_service):
    rows = []
    if consignment_service is None:
        return rows
    for summary in consignment_service.list(status="همه"):
        document = consignment_service.get(summary.get("id")) or summary
        lines = document.get("lines") or [{}]
        for line in lines:
            quantity = "{} {}".format(
                _number(line.get("delivered_quantity")),
                _text(line.get("delivery_unit_name_snapshot")),
            ).strip()
            rows.append({
                "doc_id": _text(document.get("id")),
                "sort_date": _text(document.get("gregorian_date")),
                "created_at": _text(document.get("created_at")),
                "created_by_user_id": _text(document.get("created_by_user_id")),
                "document_no": to_persian_digits(document.get("document_no", "")),
                "jalali_date": _jalali_date(document.get("jalali_date") or document.get("gregorian_date")),
                "owner": _text(document.get("owner_name_snapshot")),
                "warehouse": _text(document.get("warehouse_name_snapshot")),
                "status": _text(document.get("status")),
                "product": _text(line.get("product_name_snapshot")),
                "mark": format_public_cargo_mark_display(line.get("cargo_mark")),
                "grade": _text(line.get("grade")),
                "quantity": quantity or "—",
                "net_weight": _number(line.get("net_weight_kg")) if line.get("net_weight_kg") not in (None, "") else "—",
                "search_blob": " ".join(_text(v) for v in (
                    document.get("document_no"), document.get("owner_name_snapshot"),
                    document.get("warehouse_name_snapshot"), line.get("product_name_snapshot"),
                    line.get("cargo_mark"), line.get("grade"), document.get("status"),
                )),
            })
    rows.sort(key=lambda row: (row.get("sort_date", ""), row.get("document_no", "")), reverse=True)
    return rows


def _flatten_return_rows(consignment_service=None, purchase_service=None, sales_service=None):
    rows = []
    if consignment_service is not None:
        for document in consignment_service.list_returns():
            details = consignment_service.get_return(document.get("id")) or document
            for line in details.get("lines", ()) or [{}]:
                qty = "{} {}".format(_number(line.get("returned_delivery_quantity")), _text(line.get("delivery_unit_name_snapshot"))).strip()
                base = "{} {}".format(_number(line.get("returned_base_quantity")), _text(line.get("base_unit_name_snapshot"))).strip()
                rows.append({
                    "doc_id": "consignment:{}".format(_text(details.get("id"))),
                    "sort_date": _text(details.get("gregorian_date") or details.get("occurred_at")),
                    "created_at": _text(details.get("created_at") or details.get("occurred_at")),
                    "created_by_user_id": _text(details.get("created_by_user_id") or details.get("actor_user_id")),
                    "return_type": "عودت بار امانی",
                    "document_no": to_persian_digits(details.get("document_no", "")),
                    "jalali_date": _jalali_date(details.get("jalali_date") or details.get("gregorian_date")),
                    "source_document_no": to_persian_digits(details.get("consignment_document_no", "")),
                    "party": _text(details.get("owner_name_snapshot")),
                    "status": _text(details.get("status")),
                    "product": _text(line.get("product_name_snapshot")),
                    "mark": format_public_cargo_mark_display(line.get("cargo_mark_snapshot")),
                    "quantity": qty or "—", "base_quantity": base or "—",
                    "reason": _text(line.get("reason") or details.get("notes")),
                    "search_blob": " ".join(_text(v) for v in (
                        details.get("document_no"), details.get("consignment_document_no"),
                        details.get("owner_name_snapshot"), line.get("product_name_snapshot"),
                        line.get("cargo_mark_snapshot"), line.get("reason"), "عودت بار امانی",
                    )),
                })
    if purchase_service is not None:
        for summary in purchase_service.list_returns():
            details = purchase_service.get_return(summary.get("id")) or summary
            for line in details.get("lines", ()) or [{}]:
                qty = "{} {}".format(_number(line.get("returned_quantity")), _text(line.get("purchase_unit_name_snapshot"))).strip()
                base = "{} {}".format(_number(line.get("base_quantity")), _text(line.get("base_unit_name_snapshot"))).strip()
                rows.append({
                    "doc_id": "purchase:{}".format(_text(details.get("id"))),
                    "sort_date": _text(details.get("gregorian_date") or details.get("created_at")),
                    "created_at": _text(details.get("created_at")),
                    "created_by_user_id": _text(details.get("created_by_user_id")),
                    "return_type": "برگشت از خرید",
                    "document_no": to_persian_digits(details.get("document_no", "")),
                    "jalali_date": _jalali_date(details.get("jalali_date") or details.get("gregorian_date")),
                    "source_document_no": to_persian_digits(details.get("purchase_document_no_snapshot", "")),
                    "party": _text(details.get("supplier_name_snapshot")),
                    "status": _text(details.get("status") or "تأییدشده"),
                    "product": _text(line.get("product_name_snapshot")),
                    "mark": "—", "quantity": qty or "—", "base_quantity": base or "—",
                    "reason": _text(details.get("reason")),
                    "search_blob": " ".join(_text(v) for v in (
                        details.get("document_no"), details.get("purchase_document_no_snapshot"),
                        details.get("supplier_name_snapshot"), line.get("product_name_snapshot"), details.get("reason"),
                        "برگشت از خرید",
                    )),
                })
    if sales_service is not None:
        for summary in sales_service.list_returns():
            details = sales_service.get_return(summary.get("id")) or summary
            for line in details.get("lines", ()) or [{}]:
                qty = "{} {}".format(_number(line.get("returned_quantity")), _text(line.get("sale_unit_name_snapshot"))).strip()
                base = "{} {}".format(_number(line.get("base_quantity")), _text(line.get("base_unit_name_snapshot"))).strip()
                rows.append({
                    "doc_id": "sales:{}".format(_text(details.get("id"))),
                    "sort_date": _text(details.get("gregorian_date") or details.get("created_at")),
                    "created_at": _text(details.get("created_at")),
                    "created_by_user_id": _text(details.get("created_by_user_id")),
                    "return_type": "برگشت از فروش",
                    "document_no": to_persian_digits(details.get("document_no", "")),
                    "jalali_date": _jalali_date(details.get("jalali_date") or details.get("gregorian_date")),
                    "source_document_no": to_persian_digits(details.get("sales_document_no_snapshot", "")),
                    "party": _text(details.get("customer_name_snapshot")),
                    "status": _text(details.get("status") or "تأییدشده"),
                    "product": _text(line.get("product_name_snapshot")),
                    "mark": format_public_cargo_mark_display(line.get("cargo_mark_snapshot")),
                    "quantity": qty or "—", "base_quantity": base or "—",
                    "disposition": return_stock_state_summary(
                        line.get("allocations") or (), line.get("stock_state", "قرنطینه"),
                        line.get("base_unit_name_snapshot", "")),
                    "reason": _text(details.get("reason")),
                    "search_blob": " ".join(_text(v) for v in (
                        details.get("document_no"), details.get("sales_document_no_snapshot"),
                        details.get("customer_name_snapshot"), line.get("product_name_snapshot"),
                        line.get("cargo_mark_snapshot"), details.get("reason"),
                        return_stock_state_summary(line.get("allocations") or (), line.get("stock_state", "قرنطینه"),
                                                  line.get("base_unit_name_snapshot", "")),
                        "برگشت از فروش",
                    )),
                })
    rows.sort(key=lambda row: (row.get("sort_date", ""), row.get("document_no", "")), reverse=True)
    return rows


def _flatten_delivery_rows(sales_service):
    rows = []
    if sales_service is None:
        return rows
    for summary in sales_service.list_delivery_notes():
        document = sales_service.get_delivery_note(summary.get("id")) or summary
        lines = document.get("lines") or [{}]
        for line in lines:
            sale_qty = "{} {}".format(
                _number(line.get("delivered_sale_quantity")), _text(line.get("sale_unit_name_snapshot")),
            ).strip()
            base_qty = "{} {}".format(
                _number(line.get("delivered_base_quantity")), _text(line.get("base_unit_name_snapshot")),
            ).strip()
            rows.append({
                "doc_id": _text(document.get("id")),
                "sort_date": _text(document.get("gregorian_date") or document.get("created_at")),
                "created_at": _text(document.get("created_at")),
                "created_by_user_id": _text(document.get("created_by_user_id")),
                "document_no": to_persian_digits(document.get("document_no", "")),
                "jalali_date": _jalali_date(document.get("jalali_date") or document.get("gregorian_date")),
                "sales_document_no": to_persian_digits(document.get("sales_document_no_snapshot", "")),
                "customer": _text(document.get("customer_name_snapshot")),
                "receiver": _text(document.get("receiver_name")),
                "warehouse": _text(document.get("warehouse_name_snapshot")),
                "status": _text(document.get("status") or "قطعی"),
                "product": _text(line.get("product_name_snapshot")),
                "mark": format_public_cargo_mark_display(line.get("cargo_mark_snapshot")),
                "quantity": sale_qty or "—", "base_quantity": base_qty or "—",
                "search_blob": " ".join(_text(v) for v in (
                    document.get("document_no"), document.get("sales_document_no_snapshot"),
                    document.get("customer_name_snapshot"), document.get("receiver_name"),
                    document.get("warehouse_name_snapshot"), line.get("product_name_snapshot"),
                    line.get("cargo_mark_snapshot"),
                )),
            })
    rows.sort(key=lambda row: (row.get("sort_date", ""), row.get("document_no", "")), reverse=True)
    return rows


def _money_text(value, currency):
    try:
        amount = format_decimal_persian(int(value or 0))
        return rtl_money_text(amount, CURRENCY_TITLES.get(_text(currency), _text(currency)))
    except (TypeError, ValueError, OverflowError):
        return rtl_money_text(_number(value), CURRENCY_TITLES.get(_text(currency), _text(currency)))


def _currency_totals_for_documents(items):
    """Return currency totals as separate amount/unit pairs for an RTL-safe UI."""
    totals = {}
    for item in items or ():
        currency_code = _text(item.get("currency") or "IRT").upper()
        totals[currency_code] = totals.get(currency_code, 0) + int(
            item.get("document_total_minor") or 0
        )
    if not totals:
        return [(format_decimal_persian(0), CURRENCY_TITLES.get("IRT", "تومان"))]
    return [
        (format_decimal_persian(totals[code]), CURRENCY_TITLES.get(code, code))
        for code in sorted(totals)
    ]


def _cash_allocations_by_sales_invoice(accounting_service):
    """Return cash-only receipt allocations indexed by sales invoice and currency.

    A document is considered a cash sale only when its full invoice amount is
    covered by posted receipts whose every financial component is physical cash.
    Card-terminal, bank-transfer, cheque and mixed receipts remain in other sales.
    """
    totals = {}
    if accounting_service is None:
        return totals
    try:
        headers = accounting_service.list_cash_transactions(
            transaction_type="receipt", limit=5000,
        ) or ()
    except Exception:
        return totals
    for header in headers:
        if str(header.get("status") or "") != "posted":
            continue
        transaction_id = str(header.get("id") or "")
        if not transaction_id:
            continue
        try:
            transaction = accounting_service.get_cash_transaction(transaction_id) or header
        except Exception:
            transaction = header
        components = list(transaction.get("components") or ())
        if components:
            # Cash must be the only component and must reconcile to the receipt.
            if any(str(item.get("component_type") or "") != "cash" for item in components):
                continue
            component_total = sum(int(item.get("amount_minor") or 0) for item in components)
            if component_total != int(transaction.get("amount_minor") or 0):
                continue
        elif str(transaction.get("method_code") or "") != "cash":
            # Legacy receipts without component snapshots are trusted only when
            # their immutable method code explicitly says physical cash.
            continue
        for allocation in transaction.get("allocations") or ():
            if str(allocation.get("allocation_type") or "") != "sales_invoice":
                continue
            invoice_id = str(allocation.get("document_id") or "")
            currency = str(allocation.get("currency_code") or transaction.get("currency_code") or "IRT").upper()
            amount = int(allocation.get("amount_minor") or 0)
            if invoice_id and amount > 0:
                key = (invoice_id, currency)
                totals[key] = totals.get(key, 0) + amount
    return totals


def _flatten_purchase_sales_rows(purchase_service=None, sales_service=None, accounting_service=None):
    """Flatten invoices and identify fully cash-settled sales without double-counting receipts."""
    rows = []
    cash_allocations = _cash_allocations_by_sales_invoice(accounting_service)
    families = (
        ("خرید", purchase_service, "list_invoices", "get_invoice",
         "supplier_name_snapshot", "purchase_quantity", "purchase_unit_name_snapshot"),
        ("فروش", sales_service, "list_invoices", "get_invoice",
         "customer_name_snapshot", "sale_quantity", "sale_unit_name_snapshot"),
    )
    for transaction_type, service, list_name, get_name, party_key, quantity_key, unit_key in families:
        if service is None:
            continue
        list_method = getattr(service, list_name, None)
        get_method = getattr(service, get_name, None)
        if not callable(list_method) or not callable(get_method):
            continue
        for summary in list_method(status="همه") or ():
            document = get_method(summary.get("id")) or summary
            lines = document.get("lines") or [{}]
            currency = _text(document.get("base_currency") or "IRT")
            document_total = document.get("final_amount_minor", 0)
            currency_code = str(document.get("base_currency") or "IRT").upper()
            cash_allocated = cash_allocations.get((str(document.get("id") or ""), currency_code), 0)
            sale_payment_kind = (
                "فروش نقدی" if transaction_type == "فروش" and int(document_total or 0) > 0
                and cash_allocated >= int(document_total or 0) else
                ("سایر فروش‌ها" if transaction_type == "فروش" else "—")
            )
            for line in lines:
                quantity = line.get(quantity_key, "")
                unit_name = _text(line.get(unit_key))
                base_quantity = line.get("base_quantity", "")
                base_unit = _text(line.get("base_unit_name_snapshot"))
                discount = int(line.get("line_discount_minor") or 0) + int(
                    line.get("document_discount_allocated_minor") or 0
                )
                product_code = _text(line.get("product_code_snapshot"))
                product_name = _text(line.get("product_name_snapshot"))
                party_name = _text(document.get(party_key))
                document_no = _text(document.get("document_no"))
                cargo_mark = format_public_cargo_mark_display(
                    line.get("cargo_mark") or line.get("cargo_mark_snapshot") or ""
                )
                if transaction_type == "خرید":
                    pricing_unit = _text(
                        line.get("purchase_weight_unit_name_snapshot") or unit_name or base_unit
                    )
                elif _text(line.get("price_basis_mode")) == "بسته‌بندی":
                    pricing_unit = unit_name
                else:
                    pricing_unit = _text(
                        line.get("sale_weight_unit_name_snapshot") or base_unit or unit_name
                    )
                price_basis = "هر {}".format(pricing_unit) if pricing_unit else "—"
                row = {
                    "doc_id": "{}:{}".format(transaction_type, _text(document.get("id"))),
                    "sort_date": _text(document.get("gregorian_date") or document.get("created_at")),
                    "created_at": _text(document.get("created_at")),
                    "created_by_user_id": _text(document.get("created_by_user_id")),
                    "transaction_type": transaction_type,
                    "sale_payment_kind": sale_payment_kind,
                    "document_no": to_persian_digits(document_no),
                    "jalali_date": _jalali_date(document.get("jalali_date") or document.get("gregorian_date")),
                    "party": party_name,
                    "warehouse": _text(document.get("warehouse_name_snapshot")),
                    "product_code": to_persian_digits(product_code) if product_code else "—",
                    "product": product_name,
                    "cargo_mark": cargo_mark or "—",
                    "quantity": "{} {}".format(_number(quantity), unit_name).strip(),
                    "base_quantity": "{} {}".format(_number(base_quantity), base_unit).strip(),
                    "price_basis": price_basis,
                    "unit_price": _money_text(line.get("unit_price_minor"), currency),
                    "gross_amount": _money_text(line.get("gross_minor"), currency),
                    "discount_amount": _money_text(discount, currency),
                    "net_amount": _money_text(line.get("net_tax_basis_minor"), currency),
                    "vat_amount": _money_text(line.get("vat_amount_minor"), currency),
                    "document_total": _money_text(document_total, currency),
                    "status": _text(document.get("status")),
                    "document_total_minor": int(document_total or 0),
                    "currency": currency,
                    "search_blob": " ".join(_text(value) for value in (
                        transaction_type, sale_payment_kind, document_no, document.get("jalali_date"), party_name,
                        document.get("warehouse_name_snapshot"), product_code, product_name,
                        cargo_mark, document.get("status"), document.get("notes"),
                    )),
                }
                rows.append(row)
    rows.sort(key=lambda row: (row.get("sort_date", ""), row.get("document_no", "")), reverse=True)
    return rows


def collect_operational_report_rows(report_title, consignment_service=None,
                                    purchase_service=None, sales_service=None, accounting_service=None):
    """Return line-level report rows using the authoritative business services."""
    definition = REPORT_DEFINITIONS[report_title]
    if definition["kind"] == "consignments":
        return _flatten_consignment_rows(consignment_service)
    if definition["kind"] == "returns":
        return _flatten_return_rows(consignment_service, purchase_service, sales_service)
    if definition["kind"] == "deliveries":
        return _flatten_delivery_rows(sales_service)
    if definition["kind"] == "purchases_sales":
        return _flatten_purchase_sales_rows(purchase_service, sales_service, accounting_service)
    raise ValueError("نوع گزارش عملیاتی شناخته‌شده نیست.")


def filter_operational_report_rows(rows, status="", search="", from_date="", to_date="", transaction_type="", sale_payment_kind=""):
    from_iso = _iso_date(from_date)
    to_iso = _iso_date(to_date)
    if from_iso and to_iso and from_iso > to_iso:
        raise ValueError("تاریخ شروع نباید بعد از تاریخ پایان باشد.")
    query = _text(search).casefold()
    result = []
    for row in rows or ():
        if status and status not in ("همه وضعیت‌ها", "همه حواله‌ها", "همه") and row.get("status") != status:
            continue
        if transaction_type and transaction_type not in ("همه عملیات", "همه") and row.get("transaction_type") != transaction_type:
            continue
        if sale_payment_kind and sale_payment_kind != "همه فروش‌ها":
            if row.get("transaction_type") != "فروش" or row.get("sale_payment_kind") != sale_payment_kind:
                continue
        row_date = _text(row.get("sort_date"))[:10]
        if from_iso and row_date and row_date < from_iso:
            continue
        if to_iso and row_date and row_date > to_iso:
            continue
        if query and query not in _text(row.get("search_blob")).casefold():
            continue
        result.append(row)
    return result


def build_operational_report_html(title, headers, rows, theme_name,
                                  filter_summary="", prepared_by="", filter_groups=None):
    """Create a branded, RTL report with boxed metadata and a ruled table."""
    colors = theme_colors(theme_name)
    assets = get_brand_asset_paths(theme_name)

    def data_uri(path):
        try:
            suffix = Path(path).suffix.lower()
            media = "image/png" if suffix == ".png" else "image/jpeg"
            return "data:{};base64,{}".format(media, base64.b64encode(Path(path).read_bytes()).decode("ascii"))
        except (OSError, TypeError, ValueError):
            return ""

    company_src = data_uri(assets["company_header_theme"])
    product_src = data_uri(assets["rasme_header_theme"])
    from rasme_kasebi_persian.ui.font_asset import resolve_vazirmatn_font_path
    font_path = resolve_vazirmatn_font_path()
    try:
        font_data = base64.b64encode(font_path.read_bytes()).decode("ascii")
    except OSError:
        font_data = ""
    display_title = translate_caption(title)
    display_headers = tuple((key, translate_caption(label)) for key, label in headers)
    cheque_document_report = title == "گزارش اسناد دریافتی و پرداختی"
    trial_balance_report = title == "گزارش تراز کل"
    def _report_column_class(key):
        if cheque_document_report and key == "status":
            return ' class="cheque-report-status"'
        if cheque_document_report and key == "registered_by":
            return ' class="cheque-report-registered-by"'
        if cheque_document_report and key == "registered_at":
            return ' class="cheque-report-registered-at"'
        if trial_balance_report and key == "balance":
            return ' class="trial-balance-value"'
        return ""
    header_html = "".join(
        '<th{}><bdi dir="rtl" style="unicode-bidi:isolate;direction:rtl">{}</bdi></th>'.format(
            _report_column_class(key), html.escape(label)) for key, label in display_headers
    )
    body = []
    for row in rows:
        cell_parts = []
        status_tag = lifecycle_status_tag(row.get("status")) if title == "گزارش محموله‌ها و صاحبان بار" else ""
        for key, _label in display_headers:
            raw_value = normalize_number_unit_order(_text(row.get(key))) or "—"
            if title == "گزارش خرید و فروش" and key == "amount_summary":
                # Keep each amount label paired with its own indivisible amount/unit run.
                parts = []
                for fragment in raw_value.split("|"):
                    if ":" in fragment:
                        caption, amount = fragment.split(":", 1)
                        parts.append('<div class="amount-summary-line"><span class="amount-caption">{}</span><bdi dir="rtl" class="amount-value">{}</bdi></div>'.format(
                            html.escape(caption.strip()), html.escape(amount.strip())))
                    elif fragment.strip():
                        parts.append('<div class="amount-summary-line"><bdi dir="rtl" class="amount-value">{}</bdi></div>'.format(html.escape(fragment.strip())))
                value = '<div class="purchase-sales-amounts">{}</div>'.format("".join(parts))
            else:
                # Pure identifier columns stay atomic LTR. All prose/data cells
                # isolate embedded numeric/Latin tokens without moving invoice
                # numbers ahead of their Persian labels during print preview.
                if key in {
                    "document_no", "product_code", "source_document_no",
                    "sales_document_no", "purchase_document_no", "return_document_no",
                }:
                    value = '<bdi dir="ltr" style="unicode-bidi:isolate;direction:ltr;white-space:nowrap">{}</bdi>'.format(
                        html.escape(raw_value)
                    )
                else:
                    value = directional_report_value_html(raw_value)
            cell_parts.append("<td{}>{}</td>".format(_report_column_class(key), value))
        row_class = ' class="{}"'.format(status_tag) if status_tag else ""
        body.append("<tr{}>{}</tr>".format(row_class, "".join(cell_parts)))
    if not body:
        empty_label = html.escape(translate_caption("رکوردی برای نمایش پیدا نشد."))
        body.append('<tr><td class="empty" colspan="{}">{}</td></tr>'.format(len(headers), empty_label))
    metadata = [
        ("نوع گزارش", title),
        ("تاریخ تهیه گزارش", format_jalali(date.today(), persian_digits=True)),
        ("تعداد ردیف‌ها", to_persian_digits(len(rows))),
    ]
    if prepared_by:
        metadata.append(("تهیه‌کننده گزارش", prepared_by))
    if filter_groups:
        # Dedicated grouped metadata is used by party statements: identity,
        # period and financial totals each get a predictable boxed section.
        summary_html = metadata_grid_html(metadata) + metadata_groups_html(filter_groups)
    else:
        summary_html = metadata_grid_html(metadata)
        if filter_summary:
            # Every operational/cash-bank report now shows its selected filters
            # in the same compact, full-width bordered panel.
            filter_fields = subtitle_to_metadata_fields(
                filter_summary, default_label="فیلترهای اعمال‌شده",
            )
            filter_columns = metadata_filter_columns(len(filter_fields))
            summary_html += metadata_groups_html((
                ("فیلترهای اعمال‌شده", filter_fields, filter_columns, "filter-summary"),
            ))
    css = report_layout_css(colors, font_data, orientation="landscape") + FOOTER_CSS
    # Purchase/sales has many columns, but its previous 6.4pt print type was
    # too small on paper. Use a readable 8pt print size and slightly tighter
    # horizontal padding; wrapping keeps all columns inside landscape A4.
    is_purchase_sales_report = title == "گزارش خرید و فروش"
    print_body_font = "8pt" if is_purchase_sales_report else "7pt"
    print_table_font = "8pt" if is_purchase_sales_report else "6.4pt"
    print_cell_padding = "2.8px 2px" if is_purchase_sales_report else "2.2px 2px"
    print_line_height = "1.32" if is_purchase_sales_report else "1.25"
    screen_table_font = "8.5pt" if is_purchase_sales_report else "7.7pt"
    css += """
    .report-header{display:grid;grid-template-columns:92px minmax(0,1fr) 92px;direction:ltr;align-items:center;
      border:1px solid %%BORDER%%;border-bottom:3px solid %%ACCENT%%;border-radius:3px;padding:6px 9px;min-height:68px}
    .report-header img{max-width:84px;max-height:56px;object-fit:contain}
    .report-header h1{direction:rtl;text-align:center;color:%%NAVY%%;font-size:15pt;margin:0}
    .report-table{margin-top:8px;border:1px solid %%BORDER%%;border-radius:3px;overflow:hidden}
    .report-table table{font-size:%%SCREEN_TABLE_FONT%%}
    .report-table .cheque-report-status{width:13.5%;min-width:13.5%}
    .report-table .cheque-report-registered-by{width:10%;min-width:10%}
    .report-table .cheque-report-registered-at{width:17%;min-width:17%}
    .report-table .trial-balance-value{width:23%;min-width:23%}
    .empty{text-align:center;color:%%MUTED%%;padding:16px}
    .purchase-sales-amounts{display:flex;flex-direction:column;gap:2px;direction:rtl;min-width:0}
    .amount-summary-line{display:flex;flex-wrap:nowrap;align-items:baseline;justify-content:flex-start;gap:4px;direction:rtl;white-space:nowrap;min-width:0}
    .amount-caption{font-weight:600;white-space:nowrap}
    .amount-value{direction:rtl;unicode-bidi:isolate;white-space:nowrap;display:inline-block}
    .field.purchase-sales-money strong{direction:rtl!important;text-align:right!important;white-space:nowrap!important}
    .field.purchase-sales-money strong bdi{direction:rtl!important;unicode-bidi:isolate!important;white-space:nowrap!important;display:inline-block}
    .report-table tr.rk_status_confirmed td{background:#A9E3B8!important;color:#104B27!important}
    .report-table tr.rk_status_cancelled td{background:#EEA9B7!important;color:#76172B!important}
    .report-table tr.rk_status_draft td{background:#FFD36B!important;color:#624000!important}

    /*
      A report table may contain hundreds of rows. The shared receipt layout
      marks every .report-section as unbreakable; that is correct for short
      documents but causes long operational reports to print only their first
      visible area. The report table must be allowed to continue across sheets.
    */
    @media print {
      @page { size:A4 landscape; margin:9mm 8mm 12mm; }
      html, body { width:auto!important; min-width:0!important; max-width:none!important;
        height:auto!important; min-height:0!important; max-height:none!important;
        margin:0!important; padding:0!important; overflow:visible!important; }
      body { font-size:%%PRINT_BODY_FONT%%!important; }
      .report-header { width:100%!important; min-height:56px!important;
        margin:0 0 5mm 0!important; break-inside:avoid!important; page-break-inside:avoid!important; }
      .document-line, .summary-line { width:100%!important; max-width:none!important;
        break-inside:avoid!important; page-break-inside:avoid!important; }
      .report-section.report-table { display:block!important; width:100%!important;
        height:auto!important; min-height:0!important; max-height:none!important;
        margin-top:4mm!important; padding-bottom:2mm!important; overflow:visible!important;
        break-inside:auto!important; page-break-inside:auto!important; }
      .report-section.report-table h2 { break-after:avoid!important;
        page-break-after:avoid!important; }
      .report-table { width:100%!important; overflow:visible!important;
        border-radius:0!important; break-inside:auto!important; page-break-inside:auto!important; }
      .report-table table { display:table!important; width:100%!important; max-width:100%!important;
        table-layout:fixed!important; border-collapse:collapse!important; margin-top:2mm!important;
        font-size:%%PRINT_TABLE_FONT%%!important; }
      .report-table thead { display:table-header-group!important; }
      .report-table tfoot { display:table-footer-group!important; }
      /* Keep the brand note as the last table row on the final sheet. */
      .report-table tfoot.inline-report-footer { display:table-row-group!important;
        break-inside:avoid!important; page-break-inside:avoid!important; }
      .report-table tfoot.inline-report-footer td { border:0!important;
        background:transparent!important; padding:1.4mm 0 0!important; }
      .report-table tfoot.inline-report-footer .footer { margin:0!important; padding:0!important;
        line-height:1.2!important; font-size:6.4pt!important; }
      .report-table tbody { display:table-row-group!important; }
      .report-table tr { display:table-row!important; height:auto!important;
        break-inside:avoid!important; page-break-inside:avoid!important; }
      .report-table th, .report-table td { padding:%%PRINT_CELL_PADDING%%!important;
        white-space:normal!important; overflow:visible!important; overflow-wrap:anywhere!important;
        word-break:normal!important; line-height:%%PRINT_LINE_HEIGHT%%!important; }
      .report-footer { margin-top:4mm!important; break-inside:avoid!important;
        page-break-inside:avoid!important; }
    }
    """
    for key, value in {
        "%%BORDER%%": colors["border"], "%%ACCENT%%": colors["accent"],
        "%%NAVY%%": colors["navy"], "%%MUTED%%": colors["muted"],
        "%%SCREEN_TABLE_FONT%%": screen_table_font,
        "%%PRINT_BODY_FONT%%": print_body_font,
        "%%PRINT_TABLE_FONT%%": print_table_font,
        "%%PRINT_CELL_PADDING%%": print_cell_padding,
        "%%PRINT_LINE_HEIGHT%%": print_line_height,
    }.items():
        css = css.replace(key, value)
    inline_footer = ""
    footer_after_table = '<div class="report-footer">{}</div>'.format(html.escape(translate_caption(FOOTER_TEXT)))
    if is_purchase_sales_report:
        inline_footer = '<tfoot class="inline-report-footer"><tr><td colspan="{}">{}</td></tr></tfoot>'.format(
            max(1, len(headers)), footer_html("footer"),
        )
        footer_after_table = ""
    document_html = """<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8"><title>{title}</title>
    <style>{css}</style></head><body>
    <header class="report-header"><img src="{company}" alt="{company_alt}"><h1>{title}</h1><img src="{product}" alt="{product_alt}"></header>
    {metadata}<section class="report-section report-table"><h2>{table_heading}</h2>
    <table><thead><tr>{headers}</tr></thead><tbody>{body}</tbody>{inline_footer}</table></section>
    {footer_after_table}
    <script>window.addEventListener('load',function(){{window.print();}});</script></body></html>"""
    return document_html.format(
        title=html.escape(display_title), css=css, company=company_src, product=product_src,
        company_alt="ALMAS GROUP", product_alt="Rasme Kasebi",
        table_heading=html.escape(translate_caption("جزئیات گزارش")), metadata=summary_html,
        headers=header_html, body="".join(body), inline_footer=inline_footer,
        footer_after_table=footer_after_table,
    )


PURCHASE_SALES_PRINT_HEADERS = (
    ("transaction_status", "نوع عملیات و وضعیت"),
    ("document_no", "شماره فاکتور"),
    ("jalali_date", "تاریخ"),
    ("party", "طرف حساب"),
    ("product_summary", "کالا و مشخصات"),
    ("quantity_summary", "مقدار"),
    ("price_summary", "مبنای قیمت و نرخ"),
    ("amount_summary", "ناخالص / تخفیف / خالص ردیف"),
    ("vat_amount", "مالیات"),
    ("document_total", "مبلغ نهایی فاکتور"),
)


def purchase_sales_print_rows(rows):
    """Compress wide operational rows for landscape PDF while retaining details."""
    result = []
    for row in rows or ():
        item = dict(row)
        product_parts = [item.get("product") or "—"]
        if item.get("product_code") and item.get("product_code") != "—":
            product_parts.append("کد {}".format(item["product_code"]))
        if item.get("cargo_mark") and item.get("cargo_mark") != "—":
            product_parts.append("علامت بار {}".format(item["cargo_mark"]))
        if item.get("warehouse") and item.get("warehouse") != "—":
            product_parts.append("انبار {}".format(item["warehouse"]))
        item["product_summary"] = " | ".join(product_parts)
        item["quantity_summary"] = "{} | پایه {}".format(
            item.get("quantity") or "—", item.get("base_quantity") or "—")
        item["price_summary"] = "{} | {}".format(
            item.get("price_basis") or "—", item.get("unit_price") or "—")
        item["amount_summary"] = "ناخالص: {} | تخفیف: {} | خالص: {}".format(
            item.get("gross_amount") or "—", item.get("discount_amount") or "—",
            item.get("net_amount") or "—")
        item["transaction_status"] = "{} | {} | {}".format(
            item.get("transaction_type") or "—", item.get("status") or "—",
            item.get("sale_payment_kind") or "—")
        result.append(item)
    return result


class OperationalReportFrame(object):
    """صفحهٔ فیلتر، مشاهده، چاپ و خروجی گزارش‌های عملیاتی."""

    def __init__(self, parent, report_title, consignment_service=None,
                 purchase_service=None, sales_service=None, font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", current_user_name="کاربر",
                 accounting_service=None, user_display_name_resolver=None,
                 financial_setup_service=None):
        if report_title not in REPORT_DEFINITIONS:
            raise ValueError("گزارش عملیاتی پشتیبانی نمی‌شود.")
        self.parent = parent
        self.report_title = report_title
        self.definition = REPORT_DEFINITIONS[report_title]
        self.consignment_service = consignment_service
        self.purchase_service = purchase_service
        self.sales_service = sales_service
        self.accounting_service = accounting_service
        self.financial_setup_service = financial_setup_service
        vat_enabled_getter = getattr(financial_setup_service, "get_vat_enabled", None)
        self.vat_enabled = bool(vat_enabled_getter()) if callable(vat_enabled_getter) else True
        self.user_display_name_resolver = user_display_name_resolver
        self.font_family = font_family
        self.theme_name = theme_name
        self.current_user_name = _text(current_user_name) or "کاربر"
        self.colors = theme_colors(theme_name)
        self.all_rows = []
        self.rows = []
        self.row_lookup = {}
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self.content_frame = self.frame
        self.page_canvas = None
        self.page_scrollbar = None
        self._page_canvas_window = None
        # The purchase/sales report contains a tall filter-and-summary header in
        # addition to its table. Make the entire page scrollable on smaller
        # screens while retaining the Treeview's own row scrollbar. Other report
        # pages keep their existing layout unchanged.
        if self.definition["kind"] == "purchases_sales":
            self._setup_purchase_sales_page_scroll()
        self._build()
        self.refresh()

    def _setup_purchase_sales_page_scroll(self):
        host = tk.Frame(self.frame, bg=self.colors["background"])
        host.pack(fill="both", expand=True)
        self.page_canvas = tk.Canvas(
            host, bg=self.colors["background"], highlightthickness=0, borderwidth=0,
            yscrollincrement=22,
        )
        self.page_scrollbar = ttk.Scrollbar(
            host, orient="vertical", command=self.page_canvas.yview,
        )
        self.page_canvas.configure(yscrollcommand=self.page_scrollbar.set)
        # Put the scrollbar on the right side for the Persian RTL interface.
        self.page_scrollbar.pack(side="right", fill="y")
        self.page_canvas.pack(side="left", fill="both", expand=True)
        self.content_frame = tk.Frame(self.page_canvas, bg=self.colors["background"])
        self._page_canvas_window = self.page_canvas.create_window(
            (0, 0), window=self.content_frame, anchor="nw", tags=("report_content",),
        )
        self.content_frame.bind("<Configure>", self._update_purchase_sales_scrollregion, add="+")
        self.page_canvas.bind("<Configure>", self._resize_purchase_sales_content, add="+")
        bind_mousewheel_scrolling(self.page_canvas, self.content_frame, axis="y")

    def _update_purchase_sales_scrollregion(self, _event=None):
        canvas = getattr(self, "page_canvas", None)
        if canvas is None:
            return
        try:
            canvas.configure(scrollregion=canvas.bbox("all"))
            self.page_scrollbar.set(*canvas.yview())
        except tk.TclError:
            pass

    def _resize_purchase_sales_content(self, event):
        canvas = getattr(self, "page_canvas", None)
        window_id = getattr(self, "_page_canvas_window", None)
        if canvas is None or window_id is None:
            return
        try:
            canvas.itemconfigure(window_id, width=max(1, event.width))
            canvas.configure(scrollregion=canvas.bbox("all"))
        except tk.TclError:
            pass

    def _open_excel_menu(self):
        options = []
        if self.definition["kind"] == "deliveries":
            options.append(("حوالهٔ انتخاب‌شده", self.export_selected_delivery_excel,
                            bool(getattr(self, "tree", None) and self.tree.selection())))
        options.append(("کل گزارش با فیلترهای جاری", self.export_excel, True))
        return post_excel_export_menu(self.frame, self.excel_button, self.font_family, tuple(options))

    def _build(self):
        c = self.colors
        page = self.content_frame
        build_kodkhoda_header(page, self.report_title, self.font_family, self.theme_name)
        filter_section = build_kodkhoda_section(page, "فیلترهای گزارش", self.font_family, self.theme_name)
        body = filter_section.content
        for column in range(7):
            body.grid_columnconfigure(column, weight=0)
        body.grid_columnconfigure(5, weight=1)
        body.grid_columnconfigure(2, weight=1)
        self.search_var = tk.StringVar(master=body, value="")
        self.from_date_var = tk.StringVar(master=body, value="")
        self.to_date_var = tk.StringVar(master=body, value="")
        self.status_var = tk.StringVar(master=body, value=self.definition["status_values"][0])
        self.transaction_type_var = tk.StringVar(
            master=body, value=self.definition.get("type_values", ("",))[0],
        )
        self.sale_payment_var = tk.StringVar(master=body, value="همه فروش‌ها")

        build_rtl_field_caption(
            body, "جست‌وجو (شماره، شخص، کالا یا علامت بار)", self.font_family, 8,
            c["surface"], c["text"], bold=True,
        ).grid(row=0, column=6, sticky="e", padx=4, pady=3)
        self.search_entry = ttk.Entry(
            body, textvariable=self.search_var, justify="right", font=(self.font_family, 9),
        )
        self.search_entry.grid(row=0, column=0, columnspan=6, sticky="ew", padx=4, pady=3, ipady=3)

        self.from_date_caption = build_rtl_field_caption(
            body, "از تاریخ شمسی", self.font_family, 8,
            c["surface"], c["text"], bold=True,
        )
        self.from_date_caption.grid(row=1, column=6, sticky="e", padx=4, pady=3)
        self.from_date_entry = ttk.Entry(
            body, textvariable=self.from_date_var, justify="right",
            font=(self.font_family, 9), width=14,
        )
        self.from_date_entry.grid(row=1, column=5, sticky="ew", padx=4, pady=3)
        build_kodkhoda_button(
            body, "انتخاب", self.choose_from_date, self.font_family, self.theme_name,
        ).grid(row=1, column=4, sticky="e", padx=3, pady=3)

        self.to_date_caption = build_rtl_field_caption(
            body, "تا تاریخ شمسی", self.font_family, 8,
            c["surface"], c["text"], bold=True,
        )
        self.to_date_caption.grid(row=1, column=3, sticky="e", padx=4, pady=3)
        self.to_date_entry = ttk.Entry(
            body, textvariable=self.to_date_var, justify="right",
            font=(self.font_family, 9), width=14,
        )
        self.to_date_entry.grid(row=1, column=2, sticky="ew", padx=4, pady=3)
        build_kodkhoda_button(
            body, "انتخاب", self.choose_to_date, self.font_family, self.theme_name,
        ).grid(row=1, column=1, sticky="e", padx=3, pady=3)

        build_rtl_field_caption(
            body, "وضعیت", self.font_family, 8, c["surface"], c["text"], bold=True,
        ).grid(row=2, column=6, sticky="e", padx=4, pady=3)
        self.status_combo = ttk.Combobox(
            body, textvariable=self.status_var, state="readonly",
            values=self.definition["status_values"], justify="right",
            font=(self.font_family, 8), width=16,
        )
        self.status_combo.grid(row=2, column=5, sticky="e", padx=4, pady=3)
        configure_rtl_combobox(self.status_combo, self.font_family, 8, self.theme_name, c)

        self.transaction_type_combo = None
        if self.definition.get("type_values"):
            build_rtl_field_caption(
                body, "نوع عملیات", self.font_family, 8, c["surface"], c["text"], bold=True,
            ).grid(row=2, column=3, sticky="e", padx=4, pady=3)
            self.transaction_type_combo = ttk.Combobox(
                body, textvariable=self.transaction_type_var, state="readonly",
                values=self.definition["type_values"], justify="right",
                font=(self.font_family, 8), width=16,
            )
            self.transaction_type_combo.grid(row=2, column=2, sticky="e", padx=4, pady=3)
            configure_rtl_combobox(self.transaction_type_combo, self.font_family, 8, self.theme_name, c)

        self.sale_payment_combo = None
        if self.definition["kind"] == "purchases_sales":
            build_rtl_field_caption(
                body, "تفکیک فروش", self.font_family, 8, c["surface"], c["text"], bold=True,
            ).grid(row=3, column=6, sticky="e", padx=4, pady=3)
            self.sale_payment_combo = ttk.Combobox(
                body, textvariable=self.sale_payment_var, state="readonly",
                values=("همه فروش‌ها", "فروش نقدی", "سایر فروش‌ها"), justify="right",
                font=(self.font_family, 8), width=16,
            )
            self.sale_payment_combo.grid(row=3, column=5, sticky="e", padx=4, pady=3)
            configure_rtl_combobox(self.sale_payment_combo, self.font_family, 8, self.theme_name, c)

        self.search_entry.bind("<Return>", lambda _event: self.apply_filters())
        self.from_date_entry.bind("<Return>", lambda _event: self.apply_filters())
        self.to_date_entry.bind("<Return>", lambda _event: self.apply_filters())

        actions = tk.Frame(page, bg=c["background"])
        actions.pack(fill="x", padx=8, pady=3)
        build_kodkhoda_button(actions, "اعمال فیلتر", self.apply_filters, self.font_family, self.theme_name, primary=True).pack(side="right", padx=3)
        build_kodkhoda_button(actions, "پاک‌کردن فیلترها", self.clear_filters, self.font_family, self.theme_name).pack(side="right", padx=3)
        build_kodkhoda_button(actions, "به‌روزرسانی", self.refresh, self.font_family, self.theme_name).pack(side="right", padx=3)
        build_kodkhoda_button(actions, "چاپ / ذخیره PDF", self.print_report, self.font_family, self.theme_name).pack(side="right", padx=3)
        if self.definition["kind"] == "deliveries":
            build_kodkhoda_button(actions, "چاپ حواله انتخابی", self.print_selected_delivery, self.font_family, self.theme_name).pack(side="right", padx=3)
        self.excel_button = build_kodkhoda_button(
            actions, "Excel", self._open_excel_menu, self.font_family, self.theme_name,
        )
        self.excel_button.pack(side="right", padx=3)

        summary = tk.Frame(page, bg=c["surface"], highlightbackground=c["border"], highlightthickness=1)
        summary.pack(fill="x", padx=8, pady=(3, 9) if self.definition["kind"] == "purchases_sales" else 3)
        self.summary_var = tk.StringVar(master=summary, value="")
        # Keep the plain summary string as the canonical source for print/PDF
        # metadata, but never render the mixed RTL text as one long Tk label.
        # The old one-line sentence mixed captions, counts and currency values;
        # classic Tk on Windows could visually reorder parts of that sentence.
        self.summary_label = tk.Label(
            summary, textvariable=self.summary_var, font=(self.font_family, 8, "bold"),
            bg=c["surface"], fg=c["navy"], anchor="e", justify="right", wraplength=1120,
        )
        self.purchase_sales_summary_cards = {}
        if self.definition["kind"] == "purchases_sales":
            # The old single-line summary mixed document counts, amount labels,
            # RTL words and numeric values into one long sentence. On classic
            # Windows Tk this is difficult to read because bidi reordering can
            # move a currency word in front of the wrong number. Use separated
            # cards and independent amount/unit widgets for this box only.
            self.summary_grid = tk.Frame(summary, bg=c["surface"])
            self.summary_grid.pack(fill="x", padx=4, pady=4)
            specs = (
                ("purchases", "خرید", "تعداد سند"),
                ("sales", "کل فروش", "تعداد سند"),
                ("cash_sales", "فروش نقدی", "تعداد فاکتور"),
                ("other_sales", "سایر فروش‌ها", "تعداد فاکتور"),
                ("product_rows", "ردیف‌های کالا", "تعداد ردیف"),
            )
            for column, (key, title, count_caption) in enumerate(specs):
                card = tk.Frame(
                    self.summary_grid, bg=c["surface"],
                    highlightthickness=1, highlightbackground=c["border"],
                    padx=6, pady=4,
                )
                card.grid(row=0, column=column, sticky="nsew", padx=3, pady=2)
                self.summary_grid.grid_columnconfigure(column, weight=1, uniform="purchase-sales-summary")
                tk.Label(
                    card, text=title, font=(self.font_family, 9, "bold"),
                    bg=c["surface"], fg=c["navy"], anchor="e",
                ).pack(fill="x", pady=(0, 3))
                count_row = tk.Frame(card, bg=c["surface"])
                count_row.pack(fill="x", pady=1)
                tk.Label(
                    count_row, text=count_caption + ":", font=(self.font_family, 8),
                    bg=c["surface"], fg=c["muted"], anchor="e",
                ).pack(side="right")
                count_var = tk.StringVar(master=card, value="۰")
                tk.Label(
                    count_row, textvariable=count_var, font=(self.font_family, 9, "bold"),
                    bg=c["surface"], fg=c["text"], anchor="e",
                ).pack(side="right", padx=(5, 0))
                amounts_host = tk.Frame(card, bg=c["surface"])
                amounts_host.pack(fill="x", pady=(1, 0))
                self.purchase_sales_summary_cards[key] = {
                    "count_var": count_var, "amounts_host": amounts_host,
                }
        else:
            self.summary_label.pack(fill="x", padx=8, pady=6)

        table_section = build_kodkhoda_section(
            page, "ردیف‌های گزارش", self.font_family, self.theme_name,
            padx=8, pady=(8, 3) if self.definition["kind"] == "purchases_sales" else 3,
        )
        self.table_section = table_section
        table_section.pack_configure(fill="both", expand=True)
        table_section.content.pack_configure(fill="both", expand=True)
        host = tk.Frame(table_section.content, bg=c["surface"])
        host.pack(fill="both", expand=True)
        self.display_headers = tuple(
            (key, label) for key, label in self.definition["headers"]
            if self.vat_enabled or key != "vat_amount"
        )
        self.columns = tuple(reversed([key for key, _label in self.display_headers]))
        style, _palette = configure_kodkhoda_treeview(self.frame.winfo_toplevel(), self.font_family,
                                                        self.theme_name, "OperationalReport")
        # Keep the complete report schema for exports and row details, while
        # presenting a compact set of columns on laptop-sized screens.
        purchase_sales_visible = tuple(reversed((
            "transaction_type", "document_no", "jalali_date", "party",
            "product", "quantity", "unit_price", "document_total", "status",
        ))) if self.definition["kind"] == "purchases_sales" else self.columns
        self.tree = ttk.Treeview(
            host, columns=self.columns, displaycolumns=purchase_sales_visible,
            show="headings", style=style,
            height=16 if self.definition["kind"] == "purchases_sales" else 13,
        )
        labels = dict(self.display_headers)
        purchase_sales_widths = {
            "transaction_type": 105, "sale_payment_kind": 135, "document_no": 125, "jalali_date": 112,
            "party": 175, "warehouse": 125, "product_code": 110, "product": 180,
            "cargo_mark": 165, "quantity": 135, "base_quantity": 150,
            "price_basis": 115, "unit_price": 135, "gross_amount": 145,
            "discount_amount": 160, "net_amount": 140, "vat_amount": 135,
            "document_total": 220, "status": 105,
            "registered_by": 130, "registered_at": 160,
        }
        centered_columns = {"document_no", "product_code", "jalali_date", "quantity",
                            "base_quantity", "unit_price", "gross_amount", "discount_amount",
                            "net_amount", "vat_amount", "document_total", "registered_at"}
        for column in self.columns:
            label_text = rtl_isolated_text_run(labels[column])
            self.tree.heading(column, text=label_text, anchor="e")
            if self.definition["kind"] == "purchases_sales":
                width = purchase_sales_widths.get(column, 125)
                stretch = column in ("party", "warehouse", "product", "cargo_mark")
                anchor = "center" if column in centered_columns else "e"
            elif self.definition["kind"] == "returns":
                return_widths = {"document_no": 145, "source_document_no": 145,
                                 "jalali_date": 92, "product": 122, "return_type": 130,
                                 "base_quantity": 185, "disposition": 180, "party": 135, "reason": 145}
                width = return_widths.get(column, 112)
                stretch = column in ("product", "party", "reason", "disposition")
                anchor = "center" if column in ("document_no", "source_document_no", "jalali_date") else "e"
            else:
                width = (185 if column == "base_quantity" else
                         145 if column in ("product", "party", "owner", "customer", "reason")
                         else 130 if column == "registered_by" else 160 if column == "registered_at" else 112)
                stretch = column in ("product", "party", "owner", "customer", "reason")
                anchor = "e"
            minimum = (175 if column == "base_quantity" else
                       205 if column == "document_total" else min(95, width))
            self.tree.column(column, width=width, minwidth=minimum, anchor=anchor, stretch=stretch)
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        configure_lifecycle_status_tags(self.tree)
        ybar = ttk.Scrollbar(host, orient="vertical", command=self.tree.yview)
        xbar = ttk.Scrollbar(host, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        ybar.grid(row=0, column=1, sticky="ns")
        xbar.grid(row=2, column=0, sticky="ew")
        if self.definition["kind"] == "purchases_sales":
            tk.Label(
                host, text="مبلغ نهایی فاکتور در هر ردیف کالای همان فاکتور تکرار می‌شود. برای جمع مبالغ، هر شماره فاکتور را فقط یک بار حساب کنید. برای دیدن همه ستون‌ها از نوار افقی استفاده کنید.",
                bg=c["surface"], fg=c["muted"], font=(self.font_family, 8), anchor="e",
            ).grid(row=1, column=0, sticky="e", padx=5, pady=(2, 0))
        host.grid_rowconfigure(0, weight=1)
        host.grid_columnconfigure(0, weight=1)
        if self.definition["kind"] == "deliveries":
            self.tree.bind("<Double-1>", self._on_delivery_row_double_click)
        elif self.definition["kind"] == "purchases_sales":
            self.tree.bind("<Double-1>", self._on_report_row_double_click)

    def _open_date_picker(self, variable):
        """Open the single supported date picker: the Jalali calendar."""
        JalaliCalendarPopup(
            self.frame, variable.get(), on_select=lambda value: variable.set(value),
            font_family=self.font_family, theme_name=self.theme_name,
        )

    def choose_from_date(self):
        self._open_date_picker(self.from_date_var)

    def choose_to_date(self):
        self._open_date_picker(self.to_date_var)

    def refresh(self):
        try:
            self.all_rows = collect_operational_report_rows(
                self.report_title, self.consignment_service,
                self.purchase_service, self.sales_service, self.accounting_service,
            )
            for record_row in self.all_rows:
                registered_by, registered_at = record_audit_display(
                    record_row, self.user_display_name_resolver,
                )
                record_row["registered_by"] = registered_by
                record_row["registered_at"] = registered_at
        except Exception as exc:
            messagebox.showerror("خطا در دریافت گزارش", "داده‌های گزارش دریافت نشدند.\n{}".format(exc), parent=self.frame)
            self.all_rows = []
        self.apply_filters(show_errors=False)

    def apply_filters(self, show_errors=True):
        try:
            filtered = filter_operational_report_rows(
                self.all_rows, status=self.status_var.get(), search=self.search_var.get(),
                from_date=self.from_date_var.get(), to_date=self.to_date_var.get(),
                transaction_type=self.transaction_type_var.get(),
                sale_payment_kind=self.sale_payment_var.get() if self.definition["kind"] == "purchases_sales" else "",
            )
        except ValueError as exc:
            if show_errors:
                messagebox.showwarning("بررسی فیلتر تاریخ", str(exc), parent=self.frame)
            return False
        self.rows = filtered
        self.row_lookup.clear()
        self.tree.delete(*self.tree.get_children(""))
        for index, row in enumerate(self.rows):
            iid = str(index)
            self.row_lookup[iid] = row
            values = tuple(
                _report_widget_cell_value(column, row.get(column, "—"))
                for column in self.columns
            )
            row_tags = (lifecycle_status_tag(row.get("status")),) if (
                self.definition["kind"] == "consignments" and lifecycle_status_tag(row.get("status"))
            ) else ()
            self.tree.insert("", "end", iid=iid, values=values, tags=row_tags)
        if self.definition["kind"] == "returns":
            self._fit_return_document_columns()
        unique_docs = len(set(row.get("doc_id") for row in self.rows if row.get("doc_id")))
        if self.definition["kind"] == "purchases_sales":
            documents = {}
            for row in self.rows:
                documents.setdefault(row.get("doc_id"), row)
            purchase_docs = [row for row in documents.values() if row.get("transaction_type") == "خرید"]
            sales_docs = [row for row in documents.values() if row.get("transaction_type") == "فروش"]
            cash_sales_docs = [row for row in sales_docs if row.get("sale_payment_kind") == "فروش نقدی"]
            other_sales_docs = [row for row in sales_docs if row.get("sale_payment_kind") != "فروش نقدی"]
            def amount_summary(items):
                totals = {}
                for item in items:
                    currency = item.get("currency") or "IRT"
                    totals[currency] = totals.get(currency, 0) + int(item.get("document_total_minor") or 0)
                return "، ".join(_money_text(value, currency) for currency, value in sorted(totals.items())) or "صفر"
            self._update_purchase_sales_summary_cards(
                purchase_docs, sales_docs, cash_sales_docs, other_sales_docs, len(self.rows),
            )
            self.summary_var.set(rtl_text_run(
                "اسناد خرید: {} | مبلغ خرید: {} | کل اسناد فروش: {} | مبلغ فروش: {} | "
                "فروش نقدی: {} ({}) | سایر فروش‌ها: {} ({}) | ردیف کالا {}".format(
                    to_persian_digits(len(purchase_docs)), amount_summary(purchase_docs),
                    to_persian_digits(len(sales_docs)), amount_summary(sales_docs),
                    to_persian_digits(len(cash_sales_docs)), amount_summary(cash_sales_docs),
                    to_persian_digits(len(other_sales_docs)), amount_summary(other_sales_docs),
                    to_persian_digits(len(self.rows)),
                )
            ))
        else:
            self.summary_var.set(
                "تعداد اسناد: {}   |   تعداد ردیف‌ها: {}".format(
                    to_persian_digits(unique_docs), to_persian_digits(len(self.rows)),
                )
            )
        return True

    def _update_purchase_sales_summary_cards(self, purchase_docs, sales_docs,
                                             cash_sales_docs, other_sales_docs, product_row_count):
        """Redraw only the purchase/sales summary box using separate RTL-safe values."""
        if not getattr(self, "purchase_sales_summary_cards", None):
            return
        groups = {
            "purchases": purchase_docs,
            "sales": sales_docs,
            "cash_sales": cash_sales_docs,
            "other_sales": other_sales_docs,
            "product_rows": None,
        }
        count_values = {
            "purchases": len(purchase_docs),
            "sales": len(sales_docs),
            "cash_sales": len(cash_sales_docs),
            "other_sales": len(other_sales_docs),
            "product_rows": product_row_count,
        }
        for key, card in self.purchase_sales_summary_cards.items():
            card["count_var"].set(to_persian_digits(count_values.get(key, 0)))
            host = card["amounts_host"]
            for child in host.winfo_children():
                child.destroy()
            items = groups.get(key)
            if items is None:
                continue
            for amount_text, currency_title in _currency_totals_for_documents(items):
                row = tk.Frame(host, bg=self.colors["surface"])
                row.pack(fill="x", pady=1)
                tk.Label(
                    row, text="مبلغ:", font=(self.font_family, 8),
                    bg=self.colors["surface"], fg=self.colors["muted"], anchor="e",
                ).pack(side="right")
                # Separate widgets are intentional: putting a Persian currency
                # word and digits in a single Tk label lets old Windows bidi
                # layout reorder the word around the number.
                tk.Label(
                    row, text=amount_text, font=(self.font_family, 8, "bold"),
                    bg=self.colors["surface"], fg=self.colors["text"], anchor="e",
                ).pack(side="right", padx=(4, 1))
                tk.Label(
                    row, text=currency_title, font=(self.font_family, 8),
                    bg=self.colors["surface"], fg=self.colors["text"], anchor="e",
                ).pack(side="right")

    def clear_filters(self):
        self.search_var.set("")
        self.from_date_var.set("")
        self.to_date_var.set("")
        self.status_var.set(self.definition["status_values"][0])
        if self.definition.get("type_values"):
            self.transaction_type_var.set(self.definition["type_values"][0])
        self.sale_payment_var.set("همه فروش‌ها")
        self.apply_filters()

    def _fit_return_document_columns(self):
        """Fit return/source document number columns to actual visible numbers."""
        if not self.tree or self.definition.get("kind") != "returns":
            return
        base_document_width = 145
        def fitted(key, heading, base=base_document_width, cap=230):
            longest = max([len(heading)] + [len(_text(row.get(key))) for row in self.rows])
            return min(cap, max(base, int(30 + longest * 7.3)))
        return_width = fitted("document_no", "شماره سند عودت")
        source_width = fitted("source_document_no", "سند مرجع")
        extra = max(0, return_width - base_document_width) + max(0, source_width - base_document_width)
        product_width = max(88, 122 - int(extra * 0.68))
        date_width = max(76, 92 - int(extra * 0.32))
        for key, width in (("document_no", return_width), ("source_document_no", source_width),
                           ("product", product_width), ("jalali_date", date_width)):
            try:
                self.tree.column(key, width=width, minwidth=min(width, 82), stretch=(key == "product"))
            except tk.TclError:
                pass

    def _filter_summary(self):
        """Return filter context as explicit label/value fields, never a mixed sentence."""
        fields = []
        if self.status_var.get() not in self.definition["status_values"][:1]:
            fields.append(("وضعیت", self.status_var.get()))
        if self.definition.get("type_values") and self.transaction_type_var.get() not in self.definition["type_values"][:1]:
            fields.append(("نوع عملیات", self.transaction_type_var.get()))
        if self.definition["kind"] == "purchases_sales" and self.sale_payment_var.get() != "همه فروش‌ها":
            fields.append(("تفکیک فروش", self.sale_payment_var.get()))
        if self.from_date_var.get().strip():
            fields.append(("از تاریخ", to_persian_digits(self.from_date_var.get().strip())))
        if self.to_date_var.get().strip():
            fields.append(("تا تاریخ", to_persian_digits(self.to_date_var.get().strip())))
        if self.search_var.get().strip():
            fields.append(("عبارت جست‌وجو", self.search_var.get().strip()))
        return fields or [("فیلتر", "بدون فیلتر اضافی")]

    def _on_report_row_double_click(self, event):
        """Show every field of a purchase/sales line without horizontal scrolling."""
        if event is not None:
            iid = self.tree.identify_row(event.y)
            if not iid:
                return "break"
            self.tree.selection_set(iid)
            self.tree.focus(iid)
        selected = self.tree.selection()
        if not selected:
            return "break"
        row = self.row_lookup.get(str(selected[0]))
        if not row:
            return "break"

        dialog = tk.Toplevel(self.frame)
        dialog.title("جزئیات ردیف فاکتور")
        dialog.transient(self.frame.winfo_toplevel())
        dialog.geometry("760x590")
        dialog.minsize(520, 360)
        fit_toplevel_to_screen(dialog, 760, 590, min_width=560, min_height=360)
        dialog.configure(bg=self.colors["background"])
        heading = tk.Label(
            dialog,
            text="جزئیات ردیف فاکتور {}".format(to_persian_digits(row.get("document_no", ""))),
            bg=self.colors["background"], fg=self.colors["text"],
            font=(self.font_family, 11, "bold"), anchor="e", justify="right",
        )
        heading.pack(fill="x", padx=12, pady=(12, 8))
        body = tk.Frame(dialog, bg=self.colors["surface"])
        body.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        detail_columns = ("label", "value")
        detail_style, _ = configure_kodkhoda_treeview(
            dialog, self.font_family, self.theme_name, style_prefix="PurchaseSalesLineDetails",
        )
        detail_tree = ttk.Treeview(
            body, columns=detail_columns, displaycolumns=detail_columns,
            show="headings", style=detail_style, height=18,
        )
        detail_tree.heading("label", text="عنوان", anchor="e")
        detail_tree.heading("value", text="مقدار", anchor="e")
        detail_tree.column("label", width=230, minwidth=130, stretch=False, anchor="e")
        detail_tree.column("value", width=470, minwidth=220, stretch=True, anchor="e")
        configure_kodkhoda_tree_rows(detail_tree, self.theme_name)
        detail_scroll = ttk.Scrollbar(body, orient="vertical", command=detail_tree.yview)
        detail_tree.configure(yscrollcommand=detail_scroll.set)
        detail_tree.pack(side="left", fill="both", expand=True)
        detail_scroll.pack(side="right", fill="y")
        labels = dict(self.display_headers)
        for column, label in self.display_headers:
            value = _report_widget_cell_value(column, row.get(column, "—"))
            detail_tree.insert("", "end", values=(rtl_isolated_text_run(label), value or "—"))
        footer = tk.Frame(dialog, bg=self.colors["background"])
        footer.pack(fill="x", padx=12, pady=(0, 10))
        build_kodkhoda_button(
            footer, "بستن", dialog.destroy, self.font_family, self.theme_name,
        ).pack(side="right", padx=3)
        return "break"

    def _on_delivery_row_double_click(self, event):
        """Open the selected delivery note in its print-ready view."""
        if event is not None:
            iid = self.tree.identify_row(event.y)
            if not iid:
                return "break"
            self.tree.selection_set(iid)
            self.tree.focus(iid)
        self.print_selected_delivery()
        return "break"

    def export_selected_delivery_excel(self):
        if self.definition["kind"] != "deliveries":
            return
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("انتخاب حواله", "ابتدا ردیف حواله موردنظر را انتخاب کنید.", parent=self.frame)
            return
        row = self.row_lookup.get(str(selected[0]), {})
        document_id = _text(row.get("doc_id"))
        if not document_id or self.sales_service is None:
            messagebox.showwarning("حواله", "اطلاعات سند انتخاب‌شده در دسترس نیست.", parent=self.frame)
            return
        try:
            document = self.sales_service.get_delivery_note(document_id)
            if not document:
                raise ValueError("حوالهٔ انتخاب‌شده پیدا نشد.")
            headers = ("ردیف", "کالا", "مقدار تحویل به واحد پایه", "واحد پایه", "معادل واحد فروش",
                       "واحد فروش", "علامت بار", "منبع / صاحب بار")
            excel_rows = []
            for index, line in enumerate(document.get("lines") or (), 1):
                allocations = line.get("allocations") or []
                source_text = "؛ ".join("{} / {} / {} {}".format(
                    item.get("source_document_no_snapshot", ""), item.get("owner_name_snapshot", ""),
                    _number(item.get("base_quantity", "0")), line.get("base_unit_name_snapshot", ""),
                ) for item in allocations) or "—"
                excel_rows.append((
                    to_persian_digits(index), line.get("product_name_snapshot", ""),
                    "{} {}".format(_number(line.get("delivered_base_quantity", "")), line.get("base_unit_name_snapshot", "")).strip(),
                    line.get("base_unit_name_snapshot", ""),
                    "{} {}".format(_number(line.get("delivered_sale_quantity", "")), line.get("sale_unit_name_snapshot", "")).strip(),
                    line.get("sale_unit_name_snapshot", ""),
                    format_public_cargo_mark_display(line.get("cargo_mark_snapshot", "")), source_text,
                ))
            from rasme_kasebi_persian.ui.report_output_utils import export_table_to_excel
            footer = "حواله: {} | تاریخ: {} | فاکتور: {} | مشتری: {} | انبار: {} | تحویل‌گیرنده: {} | وضعیت: {}".format(
                to_persian_digits(document.get("document_no", "")),
                to_persian_digits(document.get("jalali_date", "")),
                to_persian_digits(document.get("sales_document_no_snapshot", "")),
                document.get("customer_name_snapshot", ""), document.get("warehouse_name_snapshot", ""),
                document.get("receiver_name", ""), document.get("status", ""),
            )
            export_table_to_excel(self.frame, "حواله تحویل", headers, excel_rows, self.colors, footer)
        except Exception as exc:
            messagebox.showerror("خروجی اکسل حواله", str(exc), parent=self.frame)

    def print_selected_delivery(self):
        if self.definition["kind"] != "deliveries":
            return
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo(
                "انتخاب حواله", "ابتدا ردیف حواله موردنظر را انتخاب کنید.", parent=self.frame,
            )
            return
        row = self.row_lookup.get(str(selected[0]), {})
        document_id = _text(row.get("doc_id"))
        if not document_id or self.sales_service is None:
            messagebox.showwarning(
                "چاپ حواله", "اطلاعات سند انتخاب‌شده در دسترس نیست.", parent=self.frame,
            )
            return
        try:
            document = self.sales_service.get_delivery_note(document_id)
            if not document:
                raise ValueError("حوالهٔ انتخاب‌شده پیدا نشد.")
            # Lazy import avoids coupling the operational-report module to the
            # sales UI during application startup.
            from rasme_kasebi_persian.ui.sales_screen import open_sales_delivery_print_preview
            attachments = getattr(self.frame.winfo_toplevel(), "_rasme_attachment_service", None)
            open_sales_delivery_print_preview(
                self.frame, self.sales_service, document, self.theme_name, attachments,
            )
        except Exception as exc:
            messagebox.showerror("چاپ حواله", str(exc), parent=self.frame)

    def print_report(self):
        if not self.apply_filters():
            return
        filter_summary = list(self._filter_summary())
        if self.definition["kind"] == "purchases_sales":
            filter_summary.extend(purchase_sales_summary_fields(self.summary_var.get()))
            filter_summary.append((
                "روش محاسبه مبالغ",
                "مبلغ نهایی فاکتور در هر ردیف کالای همان فاکتور تکرار شده است؛ "
                "جمع مبالغ از روی شماره فاکتورهای یکتا محاسبه شده است.",
            ))
        print_headers = self.display_headers
        print_rows = self.rows
        if self.definition["kind"] == "purchases_sales":
            print_headers = tuple(
                (key, label) for key, label in PURCHASE_SALES_PRINT_HEADERS
                if self.vat_enabled or key != "vat_amount"
            )
            print_rows = purchase_sales_print_rows(self.rows)
        html_report = build_operational_report_html(
            self.report_title, print_headers, print_rows, self.theme_name,
            filter_summary=filter_summary, prepared_by=self.current_user_name,
        )
        try:
            report_dir = Path(tempfile.gettempdir()) / "RasmeKasebi" / "reports"
            report_dir.mkdir(parents=True, exist_ok=True)
            report_key = {
                "consignments": "consignments", "returns": "returns",
                "deliveries": "deliveries", "purchases_sales": "purchases_sales",
            }[self.definition["kind"]]
            report_path = report_dir / "operational_report_{}.html".format(report_key)
            report_path.write_text(html_report, encoding="utf-8")
            open_local_html_file(report_path)
        except (OSError, ValueError) as exc:
            messagebox.showerror("چاپ گزارش", "ساخت یا بازکردن گزارش ناموفق بود.\n{}".format(exc), parent=self.frame)

    def export_excel(self):
        if not self.apply_filters():
            return
        path = filedialog.asksaveasfilename(
            parent=self.frame, title="ذخیره گزارش در اکسل", defaultextension=".xlsx",
            filetypes=(("فایل صفحه‌گسترده", "*.xlsx"),),
            initialfile=self.report_title.replace(" ", "_") + ".xlsx",
        )
        if not path:
            return
        headers = tuple(label for _key, label in self.display_headers)
        rows = [tuple(
            normalize_number_unit_order(_text(row.get(key, "—")) or "—")
            for key, _label in self.display_headers
        ) for row in self.rows]
        try:
            footer = FOOTER_TEXT
            if self.definition["kind"] == "purchases_sales":
                footer += " | توجه: مبلغ نهایی فاکتور در هر ردیف کالای همان فاکتور تکرار شده است؛ برای جمع مبالغ، هر شماره فاکتور را فقط یک بار محاسبه کنید."
            write_xlsx(path, self.report_title[:31], headers, rows, self.colors, footer_text=footer)
            with zipfile.ZipFile(path, "r") as workbook:
                bad_member = workbook.testzip()
                if bad_member:
                    raise ValueError("ساختار فایل اکسل ناقص است: {}".format(bad_member))
                required = {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"}
                if not required.issubset(set(workbook.namelist())):
                    raise ValueError("ساختار استاندارد فایل اکسل کامل نیست.")
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            messagebox.showerror("خطا در خروجی اکسل", "ذخیره گزارش ناموفق بود.\n{}".format(exc), parent=self.frame)
            return
        messagebox.showinfo("خروجی اکسل", "گزارش ذخیره شد.\n{}".format(path), parent=self.frame)
