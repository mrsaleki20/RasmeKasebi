"""رابط فروش مرحله دهم با استاندارد راست‌چین رسم کاسبی."""
import os
import json
import sqlite3
import threading
import time
import tempfile
import uuid
import zipfile
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
import tkinter as tk
from tkinter import ttk
from tkinter import filedialog, messagebox, simpledialog
from rasme_kasebi_persian.ui.keyboard_navigation import enable_rtl_keyboard_navigation

from rasme_kasebi_persian.core.jalali import format_jalali, jalali_to_gregorian, to_persian_digits, format_local_jalali_datetime
from rasme_kasebi_persian.ui.responsive_treeview import make_treeview_responsive
from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, configure_kodkhoda_treeview, configure_kodkhoda_tree_rows,
    insert_kodkhoda_row, configure_rtl_combobox, build_kodkhoda_header,
    build_kodkhoda_button, bind_mousewheel_scrolling, build_rtl_field_caption,
    build_rtl_caption_button,
)
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_kasebi_persian.ui.local_printing import open_local_html_file, append_attachment_count_note
from rasme_kasebi_persian.ui.report_layout import record_audit_display, record_audit_list_values
from rasme_kasebi_persian.ui.persian_input import bind_grouped_amount_entry
from rasme_kasebi_persian.ui.approval_printing import get_current_digital_approval
from rasme_kasebi_persian.ui.sales_printing import (
    FOOTER_TEXT, FOOTER_EXCEL_TEXT, build_sales_invoice_html, build_sales_proforma_html, build_sales_register_html,
    build_sales_return_html, build_sales_return_register_html, build_sales_commission_report_html,
    build_sales_delivery_html, format_allocation_source_display, commission_contract_display,
    broker_invoice_rate_display, allocate_internal_broker_commission,
)
from rasme_shared_core.financial_setup import CURRENCY_TITLES, format_decimal_persian
from rasme_shared_core.diagnostics import diagnostic_timed, log_exception, log_event
from rasme_shared_core.persian_text import bind_persian_input, normalize_persian_display, search_matches, to_standard_digits, to_standard_decimal_text, rtl_quantity_text, rtl_money_text, rtl_widget_text
from rasme_kasebi_persian.application.consignment_return_printing import render_return_report_section
from rasme_kasebi_persian.ui.localized_excel import write_xlsx, write_xlsx_multi
from rasme_shared_core.parties import PARTY_ROLES
from rasme_shared_core.sales import (
    SalesValidationError, format_allocation_cargo_mark, format_cargo_mark_display,
    format_invoice_cargo_mark_preview, format_public_cargo_mark_display,
    format_inventory_source_type_display,
)


# یک رنگ مستقل و با کنتراست بالا برای عملیات انتخاب منبع موجودی؛
# این رنگ از دکمهٔ اصلی ثبت/افزودن متمایز است و در همهٔ پوسته‌ها ثابت می‌ماند.
def preferred_weight_pricing_unit(unit_records, base_unit=None):
    """Prefer kg for commercial pricing; fall back to the product base/first weight unit.

    This avoids treating a user-entered price-per-kilogram as a price-per-gram
    merely because the stock ledger uses grams as its base unit.
    """
    records = [dict(item) for item in (unit_records or ())
               if isinstance(item, dict) and item.get("dimension") == "وزن"]
    for item in records:
        name = normalize_persian_display(item.get("name") or "").replace(" ", "")
        symbol = normalize_persian_display(item.get("symbol") or "").replace(" ", "").lower()
        if name in ("کیلوگرم", "کیلو") or symbol in ("kg", "کیلو"):
            return item
    base_unit = dict(base_unit or {})
    if base_unit.get("dimension") == "وزن":
        base_id = str(base_unit.get("id") or base_unit.get("unit_id") or "")
        match = next((item for item in records if str(item.get("id") or item.get("unit_id") or "") == base_id), None)
        if match:
            return match
    return records[0] if records else None


def convert_weight_quantity(value, from_unit, to_unit):
    """Convert a positive/zero Decimal-compatible weight between known weight units."""
    def factor(unit):
        if not unit or unit.get("dimension") != "وزن":
            return None
        # Standard units always use their canonical physical factor. Old catalogs
        # may contain a stale/custom factor (for example gram=1), which otherwise
        # turns a 1 kg package into 1000 kg and inflates every downstream amount.
        name = normalize_persian_display(unit.get("name") or unit.get("symbol") or "").replace(" ", "").replace("‌", "")
        symbol = normalize_persian_display(unit.get("symbol") or "").replace(" ", "").replace("‌", "").lower()
        if name == "گرم" or symbol in ("g", "گرم"):
            return Decimal("0.001")
        if name in ("کیلوگرم", "کیلو") or symbol in ("kg", "کیلو"):
            return Decimal("1")
        if name == "تن" or symbol in ("t", "تن"):
            return Decimal("1000")
        if name in ("میلیگرم", "میلی‌گرم") or symbol in ("mg", "میلیگرم", "میلی‌گرم"):
            return Decimal("0.000001")
        configured = unit.get("weight_to_kg_factor")
        if configured not in (None, ""):
            try:
                result = Decimal(to_standard_decimal_text(configured))
                return result if result > 0 else None
            except (InvalidOperation, TypeError, ValueError):
                return None
        return None
    source_factor, target_factor = factor(from_unit), factor(to_unit)
    if source_factor is None or target_factor is None or target_factor <= 0:
        raise ValueError("تبدیل واحد وزن برای این کالا تعریف نشده است.")
    return Decimal(to_standard_decimal_text(value)) * source_factor / target_factor


SOURCE_SELECTION_BUTTON_BG = "#285FA8"
SOURCE_SELECTION_BUTTON_HOVER_BG = "#3476C4"
SOURCE_SELECTION_BUTTON_ACTIVE_BG = "#1D477E"

def style_source_selection_button(button):
    """Apply the distinct visual style used by source-selection actions."""
    button.configure(
        bg=SOURCE_SELECTION_BUTTON_BG, fg="#FFFFFF",
        activebackground=SOURCE_SELECTION_BUTTON_ACTIVE_BG, activeforeground="#FFFFFF",
        relief="flat", bd=0, highlightthickness=1,
        highlightbackground=SOURCE_SELECTION_BUTTON_ACTIVE_BG,
        highlightcolor=SOURCE_SELECTION_BUTTON_ACTIVE_BG, cursor="hand2",
    )
    button.bind("<Enter>", lambda _event: button.configure(bg=SOURCE_SELECTION_BUTTON_HOVER_BG), add="+")
    button.bind("<Leave>", lambda _event: button.configure(bg=SOURCE_SELECTION_BUTTON_BG), add="+")
    return button
from rasme_shared_core.numbering import (jalali_date_key, normalize_party_code,
    document_number_matches, next_number_for_party)
from rasme_kasebi_persian.ui.record_labels import record_display_name
from rasme_kasebi_persian.ui.jalali_date_picker import JalaliCalendarPopup
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from rasme_kasebi_persian.ui.financial_transactions_screen import open_document_settlement_dialog
from rasme_kasebi_persian.ui.confirmed_edit_guard import (
    accounting_revision_service, sales_database_connection, source_ids_used_by_sales,
)
from rasme_kasebi_persian.ui.attachments_dialog import (
    open_attachment_manager, attachment_counts_for_rows, attachment_indicator,
)
from rasme_kasebi_persian.ui.searchable_record_picker import (
    SearchableRecordPicker, open_party_picker, open_warehouse_picker, open_unit_picker,
    open_party_quick_add, open_product_quick_add, open_warehouse_quick_add,
)
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen
from rasme_kasebi_persian.ui.excel_menu import post_excel_export_menu
from rasme_kasebi_persian.ui.status_highlights import (
    lifecycle_status_tag, configure_lifecycle_status_tags,
    lifecycle_document_row_tags, inventory_sync_display,
    build_lifecycle_status_legend,
)


def _filter_owner_facing_commission_rows(rows, selected_owner_id="", query=""):
    """Filter owner-safe rows without searching hidden customer information.

    The on-screen owner ledger may display all owners' anonymized rows when
    "all owners" is selected. Printing/exporting the owner report still
    requires exactly one owner, enforced by the report actions.
    """
    selected_owner_id = str(selected_owner_id or "")
    query = str(query or "").strip()
    result = [row for row in (rows or ()) if (
        not selected_owner_id or str(row.get("owner_party_id") or "") == selected_owner_id
    )]
    if query:
        result = [row for row in result if search_matches(
            query, row.get("owner_name_snapshot"), row.get("consignment_no_snapshot"),
            row.get("source_document_no_snapshot"), row.get("waybill_reference_no_snapshot"),
            row.get("waybill_reference_no"), row.get("invoice_jalali_date"),
            row.get("product_name_snapshot"), row.get("product_code_snapshot"),
            row.get("cargo_mark_snapshot"),
        )]
    return result


def _number_text(value):
    try:
        number = Decimal(str(value if value is not None else "0"))
        if number == number.to_integral_value():
            text = "{:,.0f}".format(number).replace(",", "٬")
        else:
            left, dot, right = format(number.normalize(), "f").partition(".")
            left = "{: ,}".format(int(left)).replace(" ", "").replace(",", "٬")
            text = left + (dot + right if dot else "")
        return to_persian_digits(text)
    except (InvalidOperation, ValueError, TypeError):
        return to_persian_digits(str(value if value is not None else "—"))


def _amount_text(value, currency):
    # Keep one shared number-first presentation for commission tables,
    # summaries and amount-bearing action/status controls: 1,000,000 تومان.
    return rtl_money_text(format_decimal_persian(int(value or 0)), CURRENCY_TITLES.get(currency, ""))


def _owner_commission_override_allowed(allocations):
    """Whether a manual percentage may replace the source contract for this row."""
    consignment = [
        dict(allocation or {}) for allocation in (allocations or ())
        if str((allocation or {}).get("source_type_snapshot") or
               (allocation or {}).get("source_type") or "").strip() == "امانی"
    ]
    return bool(consignment) and all(
        str(allocation.get("commission_mode") or "بدون قرارداد").strip() == "درصد از فروش خالص"
        for allocation in consignment
    )


def _owner_commission_contract_display(allocations, override_rate="", currency="IRT"):
    """Display the real source contract; a blank invoice override never means zero."""
    all_allocations = [dict(allocation or {}) for allocation in (allocations or ()) if allocation]
    if not all_allocations:
        return "تخصیص منبع مشخص نیست"
    consignment = [
        allocation for allocation in all_allocations
        if str(allocation.get("source_type_snapshot") or allocation.get("source_type") or "").strip() == "امانی"
    ]
    if not consignment:
        source_types = {
            str(allocation.get("source_type_snapshot") or allocation.get("source_type") or "").strip()
            for allocation in all_allocations
        }
        purchased_types = {"خرید", "خریداری شده", "خریداری‌شده", "موجودی فروشگاه", "فروشگاه"}
        return "بدون حق‌العمل" if source_types and source_types.issubset(purchased_types) else "منبع/قرارداد نامشخص"

    contract_labels = []
    for allocation in consignment:
        mode = str(allocation.get("commission_mode") or "بدون قرارداد").strip()
        raw_value = str(allocation.get("commission_value") or "").strip()
        unit = str(allocation.get("commission_unit_name_snapshot") or
                   allocation.get("commission_unit_name") or "").strip()
        if mode == "درصد از فروش خالص":
            detail = ("قرارداد {}٪".format(to_persian_digits(raw_value))
                      if raw_value else "قرارداد درصدی؛ نرخ ثبت نشده")
        elif mode == "مبلغ ثابت به‌ازای واحد":
            if raw_value:
                try:
                    amount = _amount_text(Decimal(raw_value), currency)
                except (InvalidOperation, TypeError, ValueError):
                    amount = "مبلغ نامعتبر"
                detail = "حق‌العمل ثابت {} به‌ازای هر {}".format(amount, unit or "واحد قرارداد")
            else:
                detail = "قرارداد مبلغ ثابت؛ مبلغ ثبت نشده"
        elif mode == "قیمت توافقی صاحب بار":
            if raw_value:
                try:
                    amount = _amount_text(Decimal(raw_value), currency)
                except (InvalidOperation, TypeError, ValueError):
                    amount = "مبلغ نامعتبر"
                detail = "قیمت توافقی {} به‌ازای هر {}".format(amount, unit or "واحد قرارداد")
            else:
                detail = "قیمت توافقی؛ مبلغ ثبت نشده"
        elif mode in ("", "بدون قرارداد"):
            detail = "قرارداد ثبت نشده"
        else:
            detail = "قرارداد نامشخص ({}){}".format(
                mode, "؛ مقدار {}".format(to_persian_digits(raw_value)) if raw_value else "")
        if detail not in contract_labels:
            contract_labels.append(detail)

    contract_display = " / ".join(contract_labels) or "قرارداد ثبت نشده"
    override_rate = str(override_rate or "").strip()
    if not override_rate:
        return contract_display
    if _owner_commission_override_allowed(consignment):
        return "{} ← این فاکتور {}٪".format(contract_display, to_persian_digits(override_rate))
    return "{}؛ نرخ درصدی این فاکتور با قرارداد سازگار نیست".format(contract_display)


def _number_then_unit(value, unit):
    return rtl_quantity_text(_number_text(value), unit)


def _weight_number_text(value):
    """Display weights in kg with at least gram precision (three decimals)."""
    text = _number_text(value).replace(".", "٫")
    separator = "٫"
    if separator not in text:
        return text + separator + "۰۰۰"
    whole, fraction = text.split(separator, 1)
    if len(fraction) < 3:
        fraction += "۰" * (3 - len(fraction))
    return whole + separator + fraction


def _weight_number_then_unit(value, unit):
    return rtl_quantity_text(_weight_number_text(value), unit)


def inventory_source_display_name(source_type):
    """Return a user-facing source label without changing stored source codes."""
    return format_inventory_source_type_display(source_type)


def _sync_confirmed_invoice_accounting(root, fallback_sales_service, actor_user_id, invoice):
    """Synchronize operational journals as soon as a sale is confirmed.

    This must not depend on cashbank permissions or whether the operator chooses
    to settle the invoice immediately. The service uses idempotency keys, so a
    later manual sync is safe if a transient failure occurs.
    """
    if not invoice or str(invoice.get("status") or "") != "تأییدشده":
        return {}
    context = getattr(root, "_rasme_financial_context", {}) or {}
    sync_service = context.get("accounting_sync_service") or context.get("accounting_service")
    sync = getattr(sync_service, "sync_operational_documents", None)
    if not callable(sync):
        raise RuntimeError("سرویس همگام‌سازی دفترکل در دسترس نیست.")
    settings = {}
    try:
        setup = context.get("financial_setup_service")
        if setup is not None:
            settings = setup.get_settings() or {}
    except Exception:
        settings = {}
    currency = str(invoice.get("base_currency") or settings.get("base_currency") or "IRT")
    return sync(
        sales_service=context.get("sales_service") or fallback_sales_service,
        purchase_service=context.get("purchase_service"),
        consignment_service=context.get("consignment_service"),
        actor_user_id=context.get("current_user_id") or actor_user_id or "system",
        base_currency=currency,
    )


def build_sales_commission_report_excel_data(rows, summary, currency="IRT", report_mode="store"):
    """Build financial commission ledgers with mode-specific privacy.

    The owner-facing shape intentionally does not contain customer identifiers or
    names; it is a separate allow-list, not a filtered version of the internal rows.
    """
    rows = [dict(row or {}) for row in (rows or ())]
    summary = dict(summary or {})
    report_mode = "owner" if str(report_mode).lower() == "owner" else "store"
    if report_mode == "store" and not any("report_broker_commission_minor" in row for row in rows):
        rows = allocate_internal_broker_commission(rows)
    if report_mode == "owner":
        headers = (
            "شماره فاکتور / ردیف", "شماره محموله / بارنامه", "تاریخ فروش", "شرح کالا", "مقدار / وزن",
            "نوع قرارداد حق‌العمل", "درصد / مبلغ قرارداد", "مبلغ فروش ناخالص",
            "تخفیف و برگشت", "مبلغ فروش خالص قبل از حق‌العمل", "مبلغ حق‌العمل",
            "طلب صاحب بار پس از حق‌العمل",
        )
    else:
        headers = (
            "شماره فاکتور", "شماره محموله / بارنامه", "تاریخ فروش", "نام مشتری",
            "شرح کالا", "مقدار / وزن", "نوع قرارداد حق‌العمل", "درصد / مبلغ قرارداد",
            "واسطه‌گر / نرخ", "مبلغ فروش ناخالص", "تخفیف و برگشت",
            "مبلغ فروش خالص قبل از حق‌العمل", "مبلغ حق‌العمل", "پورسانت واسطه‌گر",
            "طلب صاحب بار پس از حق‌العمل",
        )

    output = []
    owner_groups = {}
    gross_total = 0
    discount_total = 0
    net_total = 0
    commission_total = 0
    payable_total = 0
    broker_commission_total = 0
    for row in rows:
        currency_code = row.get("currency", currency)
        net_minor = int(row.get("net_allocated_net_sale_minor", row.get("allocated_net_sale_minor", 0)) or 0)
        gross_minor = int(row.get("allocated_gross_minor", row.get("allocated_net_sale_minor", net_minor)) or 0)
        discount_minor = int(row.get("discount_and_returns_minor", gross_minor - net_minor) or 0)
        commission_minor = int(row.get("net_commission_amount_minor", row.get("commission_amount_minor", 0)) or 0)
        payable_minor = int(row.get("net_owner_payable_minor", row.get("owner_payable_minor", 0)) or 0)
        source_no = to_persian_digits(row.get("consignment_no_snapshot") or row.get("source_document_no_snapshot", "") or "—")
        sale_date = to_persian_digits(row.get("invoice_jalali_date", "") or "")
        invoice_no = to_persian_digits(row.get("invoice_no_snapshot", "") or "—")
        invoice_line_no = to_persian_digits(row.get("invoice_line_no_snapshot", "") or "")
        invoice_reference = "{} / ردیف {}".format(invoice_no, invoice_line_no) if invoice_line_no else invoice_no
        product = str(row.get("product_name_snapshot", "") or "—")
        contract_mode, contract_value_display = commission_contract_display(row)
        cargo_mark = format_public_cargo_mark_display(row.get("cargo_mark_snapshot", ""))
        if cargo_mark and cargo_mark != "—":
            product = "{} / علامت بار: {}".format(product, cargo_mark)
        quantity = _number_then_unit(
            row.get("net_sold_base_quantity", row.get("sold_base_quantity", "0")),
            row.get("base_unit_name_snapshot", ""),
        )
        if report_mode == "owner":
            # Owner-facing allow-list excludes customer names/IDs, source IDs,
            # warehouse metadata and shop margins. Invoice/line numbers let the
            # owner distinguish rows without disclosing customer identity.
            output.append((
                invoice_reference, source_no, sale_date, product, quantity, contract_mode, contract_value_display,
                _amount_text(gross_minor, currency_code),
                _amount_text(discount_minor, currency_code),
                _amount_text(net_minor, currency_code),
                _amount_text(commission_minor, currency_code),
                _amount_text(payable_minor, currency_code),
            ))
        else:
            output.append((
                invoice_no, source_no, sale_date,
                row.get("customer_name_snapshot", "") or "—", product, quantity,
                contract_mode, contract_value_display, broker_invoice_rate_display(row),
                _amount_text(gross_minor, currency_code), _amount_text(discount_minor, currency_code),
                _amount_text(net_minor, currency_code), _amount_text(commission_minor, currency_code),
                _amount_text(int(row.get("report_broker_commission_minor") or 0), currency_code),
                _amount_text(payable_minor, currency_code),
            ))
            owner_id = str(row.get("owner_party_id") or "")
            group = owner_groups.setdefault(owner_id, {
                "name": row.get("owner_name_snapshot") or "صاحب بار نامشخص", "owner_id": owner_id,
                "entries": 0, "gross": 0, "discount": 0, "net": 0,
                "commission": 0, "payable": 0, "margin": 0,
            })
            group["entries"] += 1
            group["gross"] += gross_minor
            group["discount"] += discount_minor
            group["net"] += net_minor
            group["commission"] += commission_minor
            group["payable"] += payable_minor
            group["margin"] += int(row.get("net_shop_margin_minor", row.get("shop_margin_minor", 0)) or 0)
        gross_total += gross_minor
        discount_total += discount_minor
        net_total += net_minor
        commission_total += commission_minor
        payable_total += payable_minor
        if report_mode == "store":
            broker_commission_total += int(row.get("report_broker_commission_minor") or 0)

    def summary_line(label, value):
        cells = [""] * len(headers)
        cells[0] = label
        cells[1] = value
        return tuple(cells)

    output.append(tuple([""] * len(headers)))
    output.append(summary_line("تعداد ردیف‌های فروش", to_persian_digits(summary.get("entries", len(rows)))))
    if report_mode == "owner":
        output.extend([
            summary_line("مجموع فروش ناخالص تخصیص‌یافته", _amount_text(gross_total, currency)),
            summary_line("مجموع تخفیف و برگشت", _amount_text(discount_total, currency)),
            summary_line("مجموع فروش خالص قبل از حق‌العمل", _amount_text(net_total, currency)),
            summary_line("مجموع حق‌العمل", _amount_text(commission_total, currency)),
            summary_line("مجموع طلب صاحب بار پس از حق‌العمل", _amount_text(payable_total, currency)),
        ])
    else:
        output.extend([
            summary_line("فروش ناخالص تخصیص‌یافته", _amount_text(summary.get("gross_sales_minor", gross_total), currency)),
            summary_line("تخفیف و برگشت", _amount_text(summary.get("discount_and_returns_minor", discount_total), currency)),
            summary_line("فروش خالص قبل از حق‌العمل", _amount_text(summary.get("net_sales_minor", net_total), currency)),
            summary_line("مجموع حق‌العمل", _amount_text(summary.get("commission_minor", commission_total), currency)),
            summary_line("مجموع پورسانت واسطه‌گر", _amount_text(summary.get("broker_commission_minor", broker_commission_total), currency)),
            summary_line("طلب ثبت‌شده صاحبان بار پس از حق‌العمل", _amount_text(summary.get("owner_payable_minor", payable_total), currency)),
            summary_line("سود / زیان فروشگاه", _amount_text(summary.get("shop_margin_minor", 0), currency)),
        ])
        if owner_groups:
            output.extend([
                tuple([""] * len(headers)),
                tuple(["خلاصه عملکرد به تفکیک صاحب بار"] + [""] * (len(headers) - 1)),
                tuple(["صاحب بار", "شناسه صاحب بار", "تعداد ردیف", "فروش ناخالص", "تخفیف و برگشت",
                       "فروش خالص قبل از حق‌العمل", "حق‌العمل", "طلب صاحب بار پس از حق‌العمل",
                       "سود / زیان فروشگاه"] + [""] * (len(headers) - 9)),
            ])
            for _, group in sorted(owner_groups.items(), key=lambda item: item[1]["name"]):
                output.append(tuple([
                    group["name"], group["owner_id"], to_persian_digits(group["entries"]),
                    _amount_text(group["gross"], currency), _amount_text(group["discount"], currency),
                    _amount_text(group["net"], currency), _amount_text(group["commission"], currency),
                    _amount_text(group["payable"], currency), _amount_text(group["margin"], currency),
                    "", "", "", "", "", "",
                ]))
    if any(len(row) != len(headers) for row in output):
        raise ValueError("طول ردیف‌های خروجی دفتر حق‌العمل با ستون‌ها برابر نیست.")
    return headers, output


def _weight_display(line):
    """Legacy single-cell weight display used by return documents."""
    if line.get("base_unit_dimension_snapshot") == "وزن" or line.get("sale_weight_unit_name_snapshot"):
        value = line.get("sale_weight_value_snapshot", line.get("returned_weight_value_snapshot", ""))
        unit = line.get("sale_weight_unit_name_snapshot") or line.get("weight_unit_name_snapshot", "")
        if value not in (None, "") and unit:
            return _number_then_unit(value, unit)
    if line.get("returned_weight_value_snapshot") and line.get("weight_unit_name_snapshot"):
        return _number_then_unit(line.get("returned_weight_value_snapshot"), line.get("weight_unit_name_snapshot"))
    return "—"


def _weight_components_kg(line, weight_units=None):
    """Return net kg, tare per package in kg, and total gross kg."""
    weight_units = weight_units or {}
    def to_decimal(value):
        try:
            return Decimal(str(value)) if value not in (None, "") else None
        except (InvalidOperation, TypeError, ValueError):
            return None
    net = to_decimal(line.get("net_weight_kg_snapshot"))
    tare_total = to_decimal(line.get("tare_weight_kg_snapshot"))
    gross = to_decimal(line.get("gross_weight_kg_snapshot"))
    raw_weight = to_decimal(line.get("sale_weight_value_snapshot"))
    unit_name = normalize_persian_display(str(line.get("sale_weight_unit_name_snapshot") or "")).replace(" ", "")
    if net is None and raw_weight is not None:
        unit = next((value for key, value in weight_units.items()
                     if normalize_persian_display(str(key)).replace(" ", "") == unit_name), None)
        factor = None
        if unit:
            try:
                configured = unit.get("weight_to_kg_factor", unit.get("factor_to_kg"))
                factor = Decimal(str(configured)) if configured not in (None, "") else None
            except (InvalidOperation, TypeError, ValueError):
                factor = None
        if factor is None:
            factor = {"گرم": Decimal("0.001"), "میلیگرم": Decimal("0.000001"),
                      "کیلوگرم": Decimal("1"), "کیلو": Decimal("1"), "تن": Decimal("1000")}.get(unit_name)
        if factor is not None:
            net = raw_weight * factor

    quantity = to_decimal(line.get("sale_quantity"))
    tare_each_kg = to_decimal(line.get("tare_per_package_kg"))
    if tare_each_kg is None:
        tare_grams = to_decimal(line.get("tare_per_package_grams_snapshot", line.get("tare_per_package_grams")))
        if tare_grams is not None:
            tare_each_kg = tare_grams / Decimal("1000")
    count = to_decimal(line.get("container_count_snapshot", line.get("container_count")))
    if count is None:
        # Legacy lines did not record container count. Reconstruct the historical
        # default without multiplying a loose weighed line by kilograms sold.
        sale_unit_name = normalize_persian_display(str(line.get("sale_unit_name_snapshot") or "")).replace(" ", "")
        selected_weight_name = normalize_persian_display(str(line.get("sale_weight_unit_name_snapshot") or "")).replace(" ", "")
        weighted_units = {"گرم", "میلیگرم", "میلی‌گرم", "کیلوگرم", "کیلو‌گرم", "کیلو", "تن"}
        weighted_units.update(normalize_persian_display(str(key)).replace(" ", "") for key in weight_units)
        weighted_units.update(normalize_persian_display(str(unit.get("name") or unit.get("unit_name") or "")).replace(" ", "")
                              for unit in weight_units.values() if isinstance(unit, dict))
        sold_by_weight = sale_unit_name in weighted_units or (bool(selected_weight_name) and sale_unit_name == selected_weight_name)
        inferred = quantity if (line.get("package_id_snapshot") or not sold_by_weight) else Decimal("1")
        count = inferred if inferred is not None and inferred > 0 and inferred == inferred.to_integral_value() else Decimal("1")
    if tare_each_kg is None and tare_total is not None and count is not None and count > 0:
        tare_each_kg = tare_total / count
    if net is not None and tare_total is not None:
        gross = net + tare_total
    elif tare_each_kg is not None and count is not None and net is not None:
        gross = net + count * tare_each_kg

    return tuple(_weight_number_then_unit(value, "کیلوگرم") if value is not None else "—"
                 for value in (net, tare_each_kg, gross))


def _grams_to_kg_text(value):
    """Convert a legacy per-package gram snapshot to a compact kg input value."""
    try:
        number = Decimal(str(value)) / Decimal("1000")
    except (InvalidOperation, TypeError, ValueError):
        return ""
    text = format(number.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "" if text in ("", "0", "-0") else text


def _price_per_weight_display(value, currency, unit):
    """Show the rate as amount/currency followed by the weight denominator."""
    amount = _amount_text(value, currency)
    unit = normalize_persian_display(str(unit or "واحد وزن")).strip()
    return "{} / هر {}".format(amount, unit)


def _parse_display_amount(value, label):
    raw = to_standard_digits(str(value or ""))
    for sep in ("٬", ",", "،", " ", "\u00a0"):
        raw = raw.replace(sep, "")
    if raw == "":
        return 0
    if not raw.isdigit():
        raise ValueError("{} باید عدد صحیح باشد.".format(label))
    return int(raw)


def _jalali_to_gregorian_text(value):
    raw = to_standard_digits(str(value or "")).replace("-", "/").replace(".", "/")
    parts = raw.split("/")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError("تاریخ باید به شکل سال/ماه/روز شمسی وارد شود.")
    parsed = jalali_to_gregorian(*(int(part) for part in parts))
    return parsed.isoformat()


def _gregorian_date_to_jalali(value):
    """Use local calendar date when the fallback source is an audit timestamp."""
    return format_local_jalali_datetime(value, date_only=True) or "—"


def open_sales_delivery_print_preview(parent, service, delivery_note, theme_name, attachments_service=None):
    """Open the saved delivery note in the existing print-ready HTML view."""
    if not delivery_note:
        return None
    filename = "sales_delivery_{}.html".format(uuid.uuid4().hex[:10])
    path = Path(tempfile.gettempdir()) / "RasmeKasebi" / "print" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    top = parent.winfo_toplevel()
    resolver = getattr(top, "_rasme_user_display_name_resolver", None)
    approval = get_current_digital_approval(top, "sales_delivery", delivery_note)
    path.write_text(build_sales_delivery_html(delivery_note, theme_name, resolver, approval), encoding="utf-8")
    append_attachment_count_note(
        path, attachments_service, "sales_delivery", delivery_note.get("id"), "حواله تحویل کالا"
    )
    open_local_html_file(path)
    return path


class SalesManagementFrame(object):
    """Sales register. Drafts, confirmed invoices and returns are separate views."""

    def __init__(self, parent, sales_service, party_service, catalog_service,
                 financial_setup_service, actor_user_id, permissions,
                 page_name="فهرست فروشها", font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", on_close=None, accounting_service=None,
                 purchase_service=None, data_directory=None, is_main_owner=False):
        self.parent = parent
        self.service = sales_service
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.financial_setup_service = financial_setup_service
        self.actor_user_id = actor_user_id or ""
        self.permissions = set(permissions or ())
        self.page_name = page_name
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_close = on_close
        self.accounting_service = accounting_service
        self.purchase_service = purchase_service
        self.data_directory = str(data_directory or "")
        self.is_main_owner_ui = bool(is_main_owner)
        self.attachments_service = getattr(parent.winfo_toplevel(), "_rasme_attachment_service", None)
        self.show_returns = page_name == "برگشت از فروش"
        self.rows = []
        self.row_map = {}
        self.page_size = 200
        self.loaded_invoice_count = 0
        self.has_more_invoices = False
        self._search_refresh_job = None
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._build()
        enable_rtl_keyboard_navigation(self.frame)
        self.refresh()

    def _button(self, parent, title, callback, primary=False, danger=False):
        c = self.colors
        return tk.Button(
            parent, text=title, command=callback, font=(self.font_family, 8, "bold"),
            bg=c["danger"] if danger else (c["accent"] if primary else c["surface"]),
            fg="#FFFFFF" if primary or danger else c["text"],
            activebackground=c["navy"], activeforeground="#FFFFFF",
            relief="flat" if primary or danger else "solid", bd=0 if primary or danger else 1,
            padx=8, pady=3, cursor="hand2",
        )

    def _open_excel_menu(self):
        if self.show_returns:
            options = (("برگشت انتخاب‌شده", self.export_selected_excel, bool(self.tree.selection())),
                       ("کل فهرست برگشت‌ها", self.export_register, True))
        else:
            options = (("فاکتور فروش انتخاب‌شده", self.export_selected_excel, bool(self.tree.selection())),
                       ("کل فهرست فروش", self.export_register, True))
        return post_excel_export_menu(self.frame, self.excel_button, self.font_family, options)

    def _build(self):
        self.header = build_kodkhoda_header(
            self.frame,
            "مدیریت برگشت از فروش" if self.show_returns else "دفتر فاکتورهای فروش",
            self.font_family, self.theme_name, height=UI_METRICS["form_header_height"],
        )
        toolbar = tk.Frame(self.frame, bg=self.colors["background"])
        toolbar.pack(fill="x", padx=7, pady=(2, 5))
        self.toolbar = toolbar
        if self.show_returns:
            self._button(toolbar, "ثبت برگشت جدید", self.open_return_dialog, primary=True).pack(side="right", padx=2)
            self._button(toolbar, "چاپ سند برگشت", self.print_selected).pack(side="right", padx=2)
            self.excel_button = self._button(toolbar, "Excel", self._open_excel_menu)
            self.excel_button.pack(side="right", padx=2)
            self._button(toolbar, "چاپ فهرست برگشت‌ها", self.print_register).pack(side="right", padx=2)
        else:
            if "sales.create" in self.permissions:
                self._button(toolbar, "ثبت فاکتور فروش", self.open_invoice_dialog, primary=True).pack(side="right", padx=2)
            if "sales.edit" in self.permissions:
                self._button(toolbar, "ویرایش", self.edit_selected_invoice).pack(side="right", padx=2)
            if "sales.post" in self.permissions:
                self._button(toolbar, "قطعی‌سازی پیش‌نویس", self.confirm_selected).pack(side="right", padx=2)
            if "sales.edit" in self.permissions:
                self._button(toolbar, "حذف فاکتور بدون پرداخت", self.delete_selected, danger=True).pack(side="right", padx=2)
            if self.is_main_owner_ui:
                self._button(toolbar, "حذف فاکتور / زنجیره (مدیر اصلی)", self.purge_selected_chain, danger=True).pack(side="right", padx=2)
            if "sales.view" in self.permissions or "reports.view" in self.permissions:
                self._button(toolbar, "دفتر حق‌العمل", self.open_commission_report).pack(side="left", padx=2)
            self._button(toolbar, "چاپ فاکتور", self.print_selected).pack(side="left", padx=2)
            self._button(toolbar, "چاپ فهرست", self.print_register).pack(side="left", padx=2)
            self.excel_button = self._button(toolbar, "Excel", self._open_excel_menu)
            self.excel_button.pack(side="left", padx=2)
        self._button(toolbar, "فایل‌های ضمیمه", self.attach_selected).pack(side="left", padx=2)
        self._button(toolbar, "به‌روزرسانی", lambda: self.refresh(retry_sync=True)).pack(side="left", padx=2)

        filters = tk.Frame(self.frame, bg=self.colors["background"])
        filters.pack(fill="x", padx=9, pady=(0, 5))
        tk.Label(filters, text="جست‌وجو", font=(self.font_family, 8, "bold"),
                 bg=self.colors["background"], fg=self.colors["text"]).pack(side="right", padx=(2, 4))
        self.search_var = tk.StringVar(value="")
        search = ttk.Entry(filters, textvariable=self.search_var, justify="right", font=(self.font_family, 9), width=30)
        search.pack(side="right", padx=3, ipady=2)
        bind_persian_input(search, live=False)
        self.search_var.trace_add("write", lambda *_: self._schedule_search_refresh())
        if not self.show_returns:
            self.more_button = self._button(filters, "نمایش اسناد بیشتر", self.load_more_invoices)
            self.more_button.pack(side="left", padx=4)
            self.more_button.configure(state="disabled")
            tk.Label(filters, text="وضعیت", font=(self.font_family, 8, "bold"),
                     bg=self.colors["background"], fg=self.colors["text"]).pack(side="right", padx=(10, 3))
            self.status_var = tk.StringVar(value="همه")
            status = ttk.Combobox(filters, textvariable=self.status_var, state="readonly", justify="right",
                                  values=("همه", "پیش‌نویس", "تأییدشده", "لغوشده", "حذف‌شده"), width=14,
                                  font=(self.font_family, 8))
            status.pack(side="right", padx=2)
            configure_rtl_combobox(status, self.font_family, 8, self.theme_name, self.colors)
            status.bind("<<ComboboxSelected>>", lambda _e: self.refresh(retry_sync=False))

        build_lifecycle_status_legend(
            self.frame, self.font_family, self.colors["background"]
        ).pack(fill="x", padx=10, pady=(0, 2), anchor="e")
        table_host = tk.Frame(self.frame, bg=self.colors["background"])
        table_host.pack(fill="both", expand=True, padx=7, pady=3)
        table_host.grid_rowconfigure(0, weight=1)
        table_host.grid_columnconfigure(0, weight=1)
        if self.show_returns:
            columns = ("reason", "sync", "status", "credit", "customer", "original", "date", "number", "attachments")
            headers = {"reason": "علت برگشت", "sync": "وضعیت موجودی", "status": "وضعیت سند",
                       "credit": "اعتبار مشتری", "customer": "مشتری", "original": "فاکتور اصلی",
                       "date": "تاریخ ثبت", "number": "شماره برگشت", "attachments": "مدارک مستند"}
            widths = {"reason": 190, "sync": 150, "status": 88, "credit": 135,
                      "customer": 155, "original": 130, "date": 100, "number": 130, "attachments": 105}
        else:
            columns = ("sync", "amount", "status", "warehouse", "customer", "date", "number", "creator", "created_time", "attachments")
            headers = {"sync": "وضعیت ثبت موجودی", "amount": "مبلغ نهایی", "status": "وضعیت سند",
                       "warehouse": "انبار مقصد", "customer": "مشتری", "date": "تاریخ فاکتور",
                       "number": "شماره فاکتور", "creator": "نام ثبت‌کننده", "created_time": "تاریخ و ساعت ثبت", "attachments": "مدارک مستند"}
            widths = {"sync": 170, "amount": 135, "status": 88, "warehouse": 120,
                      "customer": 175, "date": 100, "number": 130, "creator": 125,
                      "created_time": 155, "attachments": 95}
        style, _ = configure_kodkhoda_treeview(self.frame, self.font_family, self.theme_name, style_prefix="SalesStage9")
        # displaycolumns is left-to-right in Tk; reverse the requested RTL
        # reading order. The returns table has a different schema than invoices,
        # so do not reference invoice-only columns here (the old tuple caused
        # TclError: Invalid column index created_time and prevented the page opening).
        displaycolumns = (
            ("attachments", "reason", "sync", "status", "credit", "customer", "original", "date", "number")
            if self.show_returns else
            ("attachments", "created_time", "creator", "status", "sync", "amount", "warehouse", "customer", "date", "number")
        )
        self.tree = ttk.Treeview(table_host, columns=columns, displaycolumns=displaycolumns, show="headings", style=style, height=15, selectmode="browse")
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        configure_lifecycle_status_tags(self.tree)
        for col in columns:
            self.tree.heading(col, text=headers[col], anchor="e")
            self.tree.column(col, width=widths[col], minwidth=65, anchor="e",
                             stretch=col in ("customer", "reason"))
        yscroll = ttk.Scrollbar(table_host, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        make_treeview_responsive(
            self.tree, widths, min_width=48,
            fill_column=("number" if self.show_returns else "customer"),
            anchors={"number": "e"},
        )
        self.tree.bind("<Double-1>", self._on_invoice_double_click)

        self.status_var_text = tk.StringVar(value="")
        self.status_label = tk.Label(self.frame, textvariable=self.status_var_text,
                                     font=(self.font_family, 8, "bold"), bg=self.colors["background"],
                                     fg=self.colors["muted"], anchor="e")
        self.status_label.pack(fill="x", padx=10, pady=(3, 1))
        self.footer_note = tk.Label(
            self.frame,
            text="فروش قطعی از منابع قابل‌برداشت تخصیص‌یافته کسر می‌شود؛ مالکیت، صاحب بار و علامت بار هر منبع در گردش موجودی حفظ می‌شود و موجودی امانی با موجودی خریداری‌شده مخلوط نخواهد شد.",
            font=(self.font_family, 8), bg=self.colors["background"], fg=self.colors["muted"], anchor="e", justify="right",
        )
        self.footer_note.pack(fill="x", padx=10, pady=(0, 4))

    def open_commission_report(self):
        SalesCommissionReportWindow(self.frame, self.service, self.font_family, self.theme_name)

    def _schedule_search_refresh(self):
        """Debounce live search so one keystroke does not trigger a full query."""
        if self._search_refresh_job is not None:
            try:
                self.frame.after_cancel(self._search_refresh_job)
            except Exception:
                pass
        self._search_refresh_job = self.frame.after(
            250, lambda: self._run_scheduled_search_refresh()
        )

    def _run_scheduled_search_refresh(self):
        self._search_refresh_job = None
        self.refresh(retry_sync=False)

    def load_more_invoices(self):
        if not self.show_returns and self.has_more_invoices:
            self.refresh(append=True, retry_sync=False)

    def _load_invoice_page(self, search, status, offset):
        """Use bounded service paging, with compatibility for older service adapters."""
        requested_limit = self.page_size + 1
        try:
            return self.service.list_invoices(
                search, status=status, limit=requested_limit, offset=offset,
            )
        except TypeError as exc:
            # External/fake service adapters from earlier integrations may not
            # expose limit/offset yet. Keep them functional; the native Stage118
            # services always take the bounded SQL path above.
            if "unexpected keyword argument" not in str(exc):
                raise
            legacy_rows = self.service.list_invoices(search, status=status)
            return list(legacy_rows[offset:offset + requested_limit])

    def refresh(self, append=False, retry_sync=False):
        if not append:
            self.loaded_invoice_count = 0
            self.has_more_invoices = False
        try:
            # A return register must remain navigable even when an unrelated
            # sales/valuation outbox needs retry. Listing returns is read-only;
            # do not run the potentially slow inventory sync before showing it.
            if self.show_returns:
                result = {"failed": [], "valuation": {"pending": 0}}
                page_rows = self.service.list_returns(self.search_var.get())
                # Retry only pending return movements for rows in this register.
                # Cost valuation or unrelated invoice failures must not prevent
                # the return register from opening.
                retry_return = getattr(self.service, "retry_return_inventory_sync", None) if retry_sync else None
                if callable(retry_return):
                    for return_row in page_rows:
                        if str(return_row.get("inventory_sync_status") or "") not in ("ثبت‌شده", "بدون نیاز"):
                            try:
                                detail = retry_return(str(return_row.get("id") or ""), self.actor_user_id)
                                if isinstance(detail, dict):
                                    result["failed"].extend(detail.get("failed", ()) or ())
                            except Exception as sync_exc:
                                result["failed"].append({"error": str(sync_exc)[:300]})
                    page_rows = self.service.list_returns(self.search_var.get())
                self.rows = list(page_rows)
                append = False
            else:
                # Register display is read-only. Do not make it depend on a
                # write-gated inventory retry; failures are reported in status
                # while the invoice list still loads.
                result = {"failed": [], "valuation": {"pending": 0}}
                if retry_sync:
                    try:
                        sync_result = self.service.retry_inventory_sync(self.actor_user_id)
                        if isinstance(sync_result, dict):
                            result = sync_result
                    except Exception as sync_exc:
                        result["retry_error"] = str(sync_exc)[:300]
                status = self.status_var.get() if hasattr(self, "status_var") else "همه"
                offset = self.loaded_invoice_count if append else 0
                fetched = self._load_invoice_page(self.search_var.get(), status, offset)
                self.has_more_invoices = len(fetched) > self.page_size
                page_rows = fetched[:self.page_size]
                if append:
                    self.rows.extend(page_rows)
                else:
                    self.rows = list(page_rows)
                self.loaded_invoice_count = offset + len(page_rows)
        except Exception as exc:
            messagebox.showerror("به‌روزرسانی دفتر فروش", str(exc), parent=self.frame)
            return
        if not append:
            self.row_map = {}
        attachment_kind = "sales_return" if self.show_returns else "sales_invoice"
        attachment_counts = attachment_counts_for_rows(self.attachments_service, attachment_kind, page_rows)
        if not append:
            for iid in self.tree.get_children(""):
                self.tree.delete(iid)
        for index, row in enumerate(page_rows):
            iid = str(row["id"])
            self.row_map[iid] = row
            if self.show_returns:
                values = (
                    row.get("reason", ""), row.get("inventory_sync_status", ""), row.get("status", ""),
                    _amount_text(row.get("customer_credit_minor"), row.get("base_currency")),
                    row.get("customer_name_snapshot", ""), to_persian_digits(row.get("sales_document_no_snapshot", "")),
                    to_persian_digits(row.get("jalali_date") or _gregorian_date_to_jalali(row.get("created_at", ""))),
                    to_persian_digits(row.get("document_no", "")),
                    attachment_indicator(attachment_counts.get(iid, 0)),
                )
            else:
                creator_name, created_time = record_audit_list_values(
                    row, getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
                )
                values = (
                    row.get("inventory_sync_status", ""), _amount_text(row.get("final_amount_minor"), row.get("base_currency")),
                    row.get("status", ""), row.get("warehouse_name_snapshot", ""),
                    row.get("customer_name_snapshot", ""), to_persian_digits(row.get("jalali_date", "")),
                    to_persian_digits(row.get("document_no", "")), creator_name, created_time,
                    attachment_indicator(attachment_counts.get(iid, 0)),
                )
            tags = lifecycle_document_row_tags(
                row.get("status"), row.get("inventory_sync_status", "")
            )
            # Keep lifecycle status as the primary full-row color. The pending
            # inventory sync remains explicitly visible in its own column and
            # must not mask the confirmed/cancelled/draft document tint.
            if values:
                values = list(values)
                sync_index = 1 if self.show_returns else 0
                if sync_index < len(values):
                    values[sync_index] = inventory_sync_display(
                        values[sync_index], row.get("inventory_sync_error", "")
                    )
                values = tuple(values)
            insert_kodkhoda_row(self.tree, "", "end", iid=iid, values=values, tags=tags)
        self.tree.tag_configure("pending", background="#FFF0DF", foreground="#8A4B08")
        failed_count = len(result.get("failed", ())) if isinstance(result, dict) else 0
        shown_count = len(self.rows)
        if self.show_returns:
            message = "{} سند برگشت در فهرست".format(to_persian_digits(shown_count))
        else:
            message = "{} فاکتور نمایش داده شده".format(to_persian_digits(shown_count))
            if self.has_more_invoices:
                message += " | برای مشاهده موارد بعدی، دکمهٔ نمایش اسناد بیشتر را بزنید"
            elif shown_count:
                message += " | پایان فهرست"
            if hasattr(self, "more_button"):
                self.more_button.configure(state="normal" if self.has_more_invoices else "disabled")
        if failed_count:
            message += " | {} رویداد موجودی در انتظار بررسی".format(to_persian_digits(failed_count))
        if result.get("retry_error"):
            message += " | تلاش همگام‌سازی مجاز/موفق نبود؛ فهرست نمایش داده شد"
        valuation_result = result.get("valuation", {}) if isinstance(result, dict) else {}
        valuation_pending = int(valuation_result.get("pending", 0) or 0) if isinstance(valuation_result, dict) else 0
        if valuation_pending > 0:
            message += " | {} مورد ارزش‌گذاری نیازمند بررسی است؛ ثبت فیزیکی موجودی انجام شده".format(
                to_persian_digits(valuation_pending))
        self.status_var_text.set(message)

    def _on_invoice_double_click(self, _event=None):
        callback = self.print_selected if self.show_returns else self.edit_selected_invoice
        self.frame.after_idle(callback)

    def _selected(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("انتخاب سند", "ابتدا سند موردنظر را از فهرست انتخاب کنید.", parent=self.frame)
            return None
        return self.row_map.get(selected[0])

    def purge_selected_chain(self):
        if self.show_returns:
            messagebox.showwarning("حذف کامل زنجیره", "حذف از فهرست برگشت به‌صورت مستقیم پشتیبانی نمی‌شود؛ فاکتور اصلی را از فهرست فروش انتخاب کنید.", parent=self.frame)
            return
        row = self._selected()
        if not row:
            return
        from rasme_kasebi_persian.ui.owner_chain_purge_dialog import open_owner_chain_purge_dialog
        return open_owner_chain_purge_dialog(
            self.frame, document_type="sales_invoice", invoice_id=str(row.get("id") or ""),
            accounting_service=self.accounting_service, sales_service=self.service,
            purchase_service=self.purchase_service, data_directory=self.data_directory,
            actor_user_id=self.actor_user_id, is_main_owner=self.is_main_owner_ui,
            font_family=self.font_family, theme_name=self.theme_name,
            on_success=lambda: self.refresh(retry_sync=False),
        )

    def attach_selected(self):
        row = self._selected()
        if not row:
            return
        entity_type = "sales_return" if self.show_returns else "sales_invoice"
        service = getattr(self.frame.winfo_toplevel(), "_rasme_attachment_service", None)
        return open_attachment_manager(self.frame, service, entity_type, row.get("id"),
            self.actor_user_id, self.font_family, self.theme_name,
            to_persian_digits(row.get("document_no", "")), on_change=self.refresh)

    def open_return_dialog(self):
        if "sales.return" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز ثبت برگشت از فروش را ندارید.", parent=self.frame)
            return
        SalesBatchDocumentDialog(
            self.frame, self.service, self.actor_user_id, self.font_family, self.theme_name,
            document_type="return", on_saved=lambda _doc: self.refresh(),
        )

    def open_invoice_dialog(self):
        if "sales.create" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز ثبت فاکتور فروش را ندارید.", parent=self.frame)
            return
        SalesInvoiceDialog(self.frame, self.service, self.party_service, self.catalog_service,
                              self.financial_setup_service, self.actor_user_id, self.font_family, self.theme_name,
                              self._on_invoice_saved, can_post=("sales.post" in self.permissions),
                              permissions=self.permissions,
                              on_confirmed=self._after_sales_invoice_confirmed)

    def _on_invoice_saved(self, invoice, accounting_revision=False, revision_reason=""):
        if accounting_revision and invoice and invoice.get("status") == "تأییدشده":
            root = self.frame.winfo_toplevel()
            ledger = accounting_revision_service(root)
            try:
                if ledger is None:
                    raise RuntimeError("سرویس دفترکل پس از ذخیره در دسترس نیست؛ فاکتور ذخیره شده اما اصلاح دفترکل نیازمند بررسی است.")
                result = ledger.revise_operational_invoice(
                    "sales_invoice", invoice, self.actor_user_id, revision_reason,
                )
                if result.get("updated"):
                    messagebox.showinfo(
                        "اصلاح دفترکل فروش",
                        "ثبت حسابداری نسخهٔ قبلی اصلاح شد و مبلغ نسخهٔ جدید در دفترکل ثبت شد.",
                        parent=self.frame,
                    )
            except Exception as exc:
                messagebox.showerror(
                    "نیازمند بررسی دفترکل",
                    "فاکتور فروش ذخیره و قطعی شده است، اما اصلاح هم‌زمان دفترکل کامل نشد. پیش از دریافت/پرداخت جدید، وضعیت حسابداری این فاکتور را بررسی کنید.\n\nجزئیات: {}".format(exc),
                    parent=self.frame,
                )
        self.refresh()

    def _after_sales_invoice_confirmed(self, invoice):
        """Post invoice ledgers first, then ask about settlement and delivery."""
        try:
            _sync_confirmed_invoice_accounting(
                self.frame.winfo_toplevel(), self.service, self.actor_user_id, invoice,
            )
        except Exception as exc:
            detail = "{}: {}".format(type(exc).__name__, str(exc) or "خطای نامشخص")[:420]
            messagebox.showerror(
                "فاکتور قطعی شد؛ همگام‌سازی مالی کامل نشد",
                "فاکتور فروش قطعی شده، اما همگام‌سازی دفترکل، سهم صاحب بار یا پورسانت واسطه کامل نشد.\n\n"
                "فاکتور را دوباره قطعی نکنید. از صفحه «حساب صاحبان بار»، گزینه «همگام‌سازی اسناد صاحب بار» را اجرا کنید.\n"
                "ثبت‌های همگام‌سازی با کلید یکتا کنترل می‌شوند تا تکراری ثبت نشوند.\n\nجزئیات: {}".format(detail),
                parent=self.frame,
            )
            return "unavailable"
        outcome = self._prompt_settlement_after_confirmation(invoice)
        # Financial settlement and physical handover are separate operations.
        # Always offer delivery after the settlement dialog returns.
        self._prompt_delivery_after_confirmation(invoice)
        return outcome

    def _prompt_settlement_after_confirmation(self, invoice):
        if not invoice or "sales.post" not in self.permissions or "cashbank.create" not in self.permissions:
            return "not_available"
        invoice_id = str(invoice.get("id") or "")
        customer_id = str(invoice.get("customer_party_id") or "")
        if not invoice_id or not customer_id or invoice.get("status") != "تأییدشده":
            return "not_available"
        context = getattr(self.frame.winfo_toplevel(), "_rasme_financial_context", {}) or {}
        accounting = context.get("accounting_service")
        try:
            if accounting is None:
                raise RuntimeError("سرویس حسابداری در دسترس نیست.")
            position = accounting.get_document_position("sales_invoice", invoice_id, invoice.get("base_currency") or "IRT")
            open_amount = int(position.get("open_balance_minor") or 0)
        except Exception as exc:
            messagebox.showwarning("تسویه فاکتور فروش", "فاکتور قطعی شد، اما ماندهٔ قابل دریافت بررسی نشد. می‌توانید بعداً از بخش دریافت و پرداخت تسویه کنید.\n\n{}".format(exc), parent=self.frame)
            return "unavailable"
        if open_amount <= 0:
            return "not_required"
        if not ask_yes_no(
            "دریافت وجه فاکتور فروش",
            "فاکتور فروش {} قطعی شد. ماندهٔ قابل دریافت {} است.\nآیا اکنون دریافت را با ترکیب نقد، چک و/یا واریز بانکی ثبت می‌کنید؟".format(
                to_persian_digits(invoice.get("document_no") or ""), _amount_text(open_amount, invoice.get("base_currency") or "IRT")),
            parent=self.frame,
        ):
            return "declined"
        view = open_document_settlement_dialog(
            self.frame, "receipt", customer_id, document_type="sales_invoice",
            document_id=invoice_id,
            description="تسویه فاکتور فروش {}".format(invoice.get("document_no") or ""),
            reference_no=invoice.get("document_no") or "",
            title="دریافت فاکتور فروش {}".format(to_persian_digits(invoice.get("document_no") or "")),
            navigate_home_on_success=False,
        )
        return "completed" if getattr(view, "saved_transaction", None) else "cancelled"

    def _prompt_delivery_after_confirmation(self, invoice):
        """Ask for a delivery note only after a new invoice is confirmed and stock sync is complete."""
        if "sales.post" not in self.permissions or not invoice:
            return
        invoice_id = str(invoice.get("id") or "")
        if not invoice_id:
            return
        try:
            current = self.service.get_invoice(invoice_id) or invoice
            if current.get("status") != "تأییدشده":
                return
            if current.get("inventory_sync_status") != "ثبت‌شده":
                messagebox.showinfo(
                    "صدور حواله تحویل",
                    "فاکتور قطعی شده است، اما ثبت اثر موجودی هنوز کامل نشده است. پس از تکمیل ثبت موجودی، از بخش «پیگیری وضعیت تحویل کالا» می‌توانید حواله را صادر کنید.",
                    parent=self.frame,
                )
                return
            deliverable_lines = self.service.get_deliverable_lines(invoice_id)
            if not any(Decimal(str(line.get("remaining_deliverable_base_quantity") or "0")) > 0
                       for line in deliverable_lines):
                messagebox.showinfo(
                    "صدور حواله تحویل", "برای این فاکتور ماندهٔ قابل تحویل پیدا نشد.", parent=self.frame,
                )
                return
            # Fail closed if existing delivery notes cannot be checked; this prevents duplicate notes.
            notes = self.service.list_delivery_notes()
            if any(str(item.get("sales_invoice_id") or "") == invoice_id for item in notes):
                return
        except Exception as exc:
            messagebox.showwarning(
                "بررسی حواله تحویل",
                "فاکتور ثبت شده است، اما بررسی سوابق حواله برای جلوگیری از صدور تکراری انجام نشد. از بخش پیگیری وضعیت تحویل استفاده کنید.\n\nجزئیات: {}".format(exc),
                parent=self.frame,
            )
            return

        prompt = (
            "فاکتور فروش {} برای مشتری «{}» با موفقیت قطعی شد.\n\n"
            "آیا اکنون می‌خواهید حواله تحویل صادر کنید؟\n"
            "با تأیید، فرم حواله با همین فاکتور باز می‌شود؛ می‌توانید مقدار تحویل کامل یا جزئی و تحویل‌گیرنده را مشخص کنید. پس از ثبت حواله، نسخهٔ آمادهٔ چاپ باز خواهد شد."
        ).format(to_persian_digits(current.get("document_no", "")), current.get("customer_name_snapshot", ""))
        if not ask_yes_no("صدور حواله تحویل", prompt, parent=self.frame):
            return
        # Open the invoice-linked handover dialog inline; avoid rebuilding the
        # entire delivery page while a generic "please wait" overlay is active.
        SalesBatchDocumentDialog(
            self.frame, self.service, self.actor_user_id, self.font_family, self.theme_name,
            document_type="delivery", on_saved=self._on_delivery_note_saved,
            selected_invoice_id=invoice_id, preload_full_delivery=True,
        )

    def _on_delivery_note_saved(self, delivery_note):
        self.refresh()
        try:
            saved = self.service.get_delivery_note(delivery_note.get("id")) if delivery_note else None
            open_sales_delivery_print_preview(
                self.frame, self.service, saved or delivery_note, self.theme_name, self.attachments_service,
            )
        except Exception as exc:
            messagebox.showerror(
                "نمایش چاپ حواله",
                "حواله ثبت شد، اما بازکردن نسخهٔ آمادهٔ چاپ با خطا روبه‌رو شد. از دفتر حواله‌های تحویل می‌توانید دوباره آن را چاپ کنید.\n\nجزئیات: {}".format(exc),
                parent=self.frame,
            )

    def edit_selected_invoice(self):
        """Open one editor for drafts and safely revisable confirmed sales invoices."""
        row = self._selected()
        if not row:
            return
        if self.show_returns:
            messagebox.showinfo("ویرایش فاکتور فروش", "برای ویرایش فاکتور، از فهرست فاکتورهای فروش استفاده کنید.", parent=self.frame)
            return
        invoice = self.service.get_invoice(row["id"])
        if not invoice:
            messagebox.showwarning("ویرایش فاکتور فروش", "فاکتور پیدا نشد؛ فهرست را تازه‌سازی کنید.", parent=self.frame)
            self.refresh()
            return
        actual_status = invoice.get("status")
        pending_checker = getattr(self.service, "get_pending_confirmed_revision", None)
        pending_revision = pending_checker(row["id"]) if callable(pending_checker) else None
        confirmed_edit = (actual_status == "تأییدشده" or
                          (actual_status == "پیش‌نویس" and bool(pending_revision)))
        if actual_status not in ("پیش‌نویس", "تأییدشده"):
            messagebox.showwarning("ویرایش فاکتور فروش", "این وضعیت سند قابل ویرایش نیست.", parent=self.frame)
            return
        if "sales.edit" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز ویرایش فاکتور فروش را ندارید.", parent=self.frame)
            return
        reason = ""
        accounting_revision = False
        allow_commission_revision = False
        if confirmed_edit:
            if "sales.post" not in self.permissions:
                messagebox.showwarning("عدم دسترسی", "برای ثبت نسخهٔ اصلاحی فاکتور قطعی، مجوز قطعی‌سازی فروش نیز لازم است.", parent=self.frame)
                return
            root = self.frame.winfo_toplevel()
            ledger = accounting_revision_service(root)
            if ledger is None or not callable(getattr(ledger, "can_revise_operational_invoice", None)):
                messagebox.showwarning("بررسی حسابداری", "سرویس دفترکل برای بررسی وابستگی‌های مالی در دسترس نیست؛ برای جلوگیری از مغایرت، ویرایش متوقف شد.", parent=self.frame)
                return
            accounting_check = ledger.can_revise_operational_invoice("sales_invoice", row["id"])
            if not accounting_check.get("allowed"):
                messagebox.showwarning("وابستگی حسابداری", accounting_check.get("reason") or "این فاکتور وابستگی مالی دارد و فعلاً قابل ویرایش نیست.", parent=self.frame)
                return
            accounting_revision = bool(accounting_check.get("registered"))
            settled_minor = int(accounting_check.get("settled_amount_minor") or 0)
            if settled_minor:
                messagebox.showinfo(
                    "تخصیص‌های مالی فاکتور فروش",
                    "برای این فاکتور {} از دریافت یا پیش‌دریافت مشتری تخصیص یافته است. تخصیص‌ها و سوابق دریافت حفظ می‌شوند؛ مبلغ نسخهٔ جدید نباید کمتر از این مقدار باشد.".format(
                        _amount_text(settled_minor, invoice.get("base_currency", "IRT"))),
                    parent=self.frame,
                )
            sales_connection = sales_database_connection(root, self.service)
            if sales_connection is None:
                messagebox.showwarning(
                    "بررسی حق‌العمل", "اتصال اطلاعات فروش برای بررسی پرداخت صاحبان بار در دسترس نیست؛ ویرایش فاکتور متوقف شد.",
                    parent=self.frame,
                )
                return
            commission_rows = sales_connection.execute(
                "SELECT DISTINCT owner_party_id FROM sales_commission_entries WHERE invoice_id=? AND owner_party_id<>''",
                (str(row["id"]),),
            ).fetchall()
            owner_ids = [str(item[0]) for item in commission_rows]
            if owner_ids:
                owner_check = ledger.can_revise_owner_commissions(owner_ids) if callable(
                    getattr(ledger, "can_revise_owner_commissions", None)) else {"allowed": False,
                    "reason": "امکان بررسی وضعیت پرداخت صاحبان بار پیدا نشد."}
                if not owner_check.get("allowed"):
                    messagebox.showwarning("وابستگی حق‌العمل", owner_check.get("reason") or "وضعیت تسویه صاحب بار قابل تأیید نیست.", parent=self.frame)
                    return
                allow_commission_revision = True
            reason = simpledialog.askstring("ویرایش فاکتور قطعی", "علت اصلاح نسخهٔ قطعی فاکتور فروش را وارد کنید", parent=self.frame)
            if reason is None:
                return
            reason = normalize_persian_display(reason).strip()
            if len(reason) < 5:
                messagebox.showwarning("علت اصلاح", "علت اصلاح باید حداقل پنج نویسه باشد.", parent=self.frame)
                return
        SalesInvoiceDialog(self.frame, self.service, self.party_service, self.catalog_service,
                              self.financial_setup_service, self.actor_user_id, self.font_family, self.theme_name,
                              lambda updated: self._on_invoice_saved(updated, accounting_revision, reason),
                              existing_invoice=invoice,
                              can_post=("sales.post" in self.permissions),
                              permissions=self.permissions, confirmed_edit=confirmed_edit,
                              revision_reason=reason, allow_commission_revision=allow_commission_revision,
                              on_confirmed=(self._after_sales_invoice_confirmed
                                            if actual_status == "پیش‌نویس" else None))

    # Backward-compatible name used by earlier UI tests/integrations.
    def edit_selected_draft(self):
        return self.edit_selected_invoice()

    def confirm_selected(self):
        row = self._selected()
        if not row or self.show_returns:
            return
        if "sales.post" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز قطعی‌سازی فاکتور فروش را ندارید.", parent=self.frame)
            return
        if row.get("status") != "پیش‌نویس":
            messagebox.showinfo("قطعی‌سازی فروش", "فقط فاکتور پیش‌نویس قابل قطعی‌سازی است.", parent=self.frame)
            return
        if not ask_yes_no("قطعی‌سازی فاکتور فروش",
                                   "پس از قطعی‌سازی، ردیف‌های فروش از موجودی انبار کسر می‌شوند. اصلاح نسخهٔ قطعی از مسیر ویرایش نسخه‌دار، با ثبت علت و کنترل اسناد وابسته امکان‌پذیر است. ادامه می‌دهید؟",
                                   parent=self.frame):
            return
        try:
            try:
                result = self.service.confirm_invoice(row["id"], self.actor_user_id)
            except Exception as first_error:
                if ("قیمت خالص فروش از قیمت توافقی صاحب بار کمتر است" in str(first_error)
                        and "sales.override_below_contract_price" in self.permissions
                        and ask_yes_no("تأیید زیان فروش", str(first_error) + "\n\nبا وجود زیان، قیمت توافقی صاحب بار حفظ شود و سند قطعی گردد؟", parent=self.frame)):
                    result = self.service.confirm_invoice(row["id"], self.actor_user_id, allow_negative_margin=True)
                else:
                    raise
            if result.get("inventory_sync_status") != "ثبت‌شده":
                messagebox.showwarning("فاکتور قطعی شد؛ ثبت موجودی در انتظار است",
                                       "فاکتور قطعی شده است، اما ثبت موجودی هنوز کامل نشده. با گزینه به‌روزرسانی دوباره تلاش کنید.", parent=self.frame)
            else:
                messagebox.showinfo("ثبت فروش", "فاکتور {} قطعی و موجودی آن ثبت شد.".format(
                    to_persian_digits(result["document_no"])), parent=self.frame)
        except Exception as exc:
            messagebox.showerror("قطعی‌سازی فاکتور", str(exc), parent=self.frame)
            self.refresh()
            return
        self.refresh()
        self._after_sales_invoice_confirmed(result)

    def delete_selected(self):
        row = self._selected()
        if not row or self.show_returns:
            return
        status = str(row.get("status") or "")
        document_no = to_persian_digits(row.get("document_no") or "")
        if status == "پیش‌نویس":
            if not ask_yes_no("حذف پیش‌نویس", "پیش‌نویس فاکتور فروش {} از فهرست فعال خارج شود؟\nسوابق ممیزی حفظ می‌شود.".format(document_no), parent=self.frame):
                return
            try:
                self.service.delete_draft(row["id"], self.actor_user_id)
                self.refresh()
            except Exception as exc:
                messagebox.showerror("حذف پیش‌نویس", str(exc), parent=self.frame)
            return
        if status != "تأییدشده":
            messagebox.showwarning("حذف فاکتور", "فقط پیش‌نویس یا فاکتور قطعیِ بدون پرداخت قابل حذف است.", parent=self.frame)
            return
        reason = simpledialog.askstring(
            "علت حذف فاکتور فروش", "علت حذف فاکتور {} را وارد کنید:".format(document_no),
            initialvalue="ثبت اشتباه فاکتور؛ بدون پرداخت", parent=self.frame)
        if reason is None:
            return
        reason = normalize_persian_display(reason).strip()
        if len(reason) < 5:
            messagebox.showwarning("علت حذف", "علت حذف باید حداقل پنج نویسه داشته باشد.", parent=self.frame)
            return
        if not ask_yes_no(
                "تأیید حذف فاکتور فروش",
                "فاکتور {} از فهرست فعال خارج و سوابق آن حفظ می‌شود.\n"
                "فاکتور دارای پرداخت، برگشت، حوالهٔ تحویل یا مصرف بعدی موجودی حذف نخواهد شد.\n"
                "آیا ادامه می‌دهید؟".format(document_no), parent=self.frame):
            return
        try:
            result = self.service.delete_unpaid_invoice(row["id"], self.actor_user_id, reason=reason)
            self.refresh()
            if isinstance(result, dict) and result.get("removal_warning"):
                messagebox.showwarning("فاکتور از فهرست فعال خارج شد", result["removal_warning"], parent=self.frame)
            else:
                messagebox.showinfo("حذف فاکتور فروش", "فاکتور {} با حفظ سوابق و بدون پرداخت از فهرست فعال خارج شد.".format(document_no), parent=self.frame)
        except Exception as exc:
            messagebox.showerror("حذف فاکتور فروش", str(exc), parent=self.frame)
            self.refresh()

    def cancel_selected(self):
        # Backward-compatible callback name for older integrations.
        return self.delete_selected()

    def _open_html(self, filename, content, attachment_type=None, attachment_id=None, document_label="سند"):
        path = Path(tempfile.gettempdir()) / "RasmeKasebi" / "print" / filename
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            append_attachment_count_note(path, self.attachments_service, attachment_type, attachment_id, document_label)
            open_local_html_file(path)
        except (OSError, ValueError) as exc:
            messagebox.showerror("ساخت یا بازکردن گزارش", "گزارش چاپی آماده نشد.\n{}".format(exc), parent=self.frame)
            return None
        return str(path)

    def _vat_enabled(self):
        getter = getattr(self.financial_setup_service, "get_vat_enabled", None)
        return bool(getter()) if callable(getter) else True

    def _hide_vat_export_columns(self, headers, rows):
        if self._vat_enabled():
            return tuple(headers), [tuple(row) for row in rows]
        hidden = {index for index, label in enumerate(headers)
                  if label in ("مبنای مالیات", "مالیات", "اصلاح مالیات")}
        return (tuple(label for index, label in enumerate(headers) if index not in hidden),
                [tuple(value for index, value in enumerate(row) if index not in hidden)
                 for row in rows])

    def print_selected(self):
        row = self._selected()
        if not row:
            return
        try:
            if self.show_returns:
                doc = self.service.get_return(row["id"])
                resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
                html = build_sales_return_html(doc, self.theme_name, resolver, show_vat=self._vat_enabled())
                filename = "sales_return_{}.html".format(uuid.uuid4().hex[:10])
            else:
                doc = self.service.get_invoice(row["id"])
                top = self.frame.winfo_toplevel()
                resolver = getattr(top, "_rasme_user_display_name_resolver", None)
                approval = get_current_digital_approval(top, "sales_invoice", doc)
                html = build_sales_invoice_html(
                    doc, self.theme_name, resolver, approval,
                    show_vat=self._vat_enabled(), show_owner_source=True)
                filename = "sales_invoice_{}.html".format(uuid.uuid4().hex[:10])
            entity_type = "sales_return" if self.show_returns else "sales_invoice"
            label = "سند برگشت از فروش" if self.show_returns else "فاکتور فروش"
            self._open_html(filename, html, entity_type, row.get("id"), label)
        except Exception as exc:
            messagebox.showerror("چاپ سند", str(exc), parent=self.frame)

    def print_register(self):
        resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
        html = (build_sales_return_register_html(self.rows, self.theme_name, resolver) if self.show_returns
                else build_sales_register_html(self.rows, self.theme_name, user_display_name_resolver=resolver))
        filename = "sales_register_{}.html".format(uuid.uuid4().hex[:10])
        self._open_html(filename, html)

    def export_selected_excel(self):
        row = self._selected()
        if not row:
            return
        try:
            if self.show_returns:
                doc = self.service.get_return(row["id"])
                headers = ("شماره برگشت", "تاریخ برگشت", "شماره فاکتور اصلی", "مشتری", "کالا", "مقدار برگشتی",
                           "واحد فروش", "وزن برگشتی", "مبلغ خالص", "اصلاح مالیات",
                           "اعتبار مشتری", "واحد پول")
                rows = [(to_persian_digits(doc.get("document_no", "")), to_persian_digits(doc.get("jalali_date", "")),
                         to_persian_digits(doc.get("sales_document_no_snapshot", "")),
                         doc.get("customer_name_snapshot", ""), line.get("product_name_snapshot", ""),
                         _number_text(line.get("returned_quantity")), line.get("sale_unit_name_snapshot", ""),
                         _weight_display(line),
                         _number_text(line.get("net_credit_minor")), _number_text(line.get("vat_credit_minor")),
                         _number_text(line.get("customer_credit_minor")), CURRENCY_TITLES.get(doc.get("base_currency"), ""))
                        for line in doc.get("lines", ())]
                title = "سند برگشت {}".format(to_persian_digits(doc.get("document_no", "")))
            else:
                doc = self.service.get_invoice(row["id"])
                headers = ("نوع ردیف", "شماره فاکتور", "تاریخ شمسی", "مشتری", "انبار", "شرح", "علامت بار",
                           "شماره بارنامه / فاکتور خرید", "مقدار فروش/مسیر", "واحد", "وزن خالص (کیلوگرم)", "وزن هر ظرف (کیلوگرم)", "تعداد ظرف", "وزن ناخالص (کیلوگرم)",
                           "روش تبدیل", "قیمت واحد", "واحد مبنای قیمت", "مبلغ ناخالص ردیف", "تخفیف",
                           "مبنای مالیات", "مالیات", "پرداخت‌کننده واقعی", "مسئول نهایی هزینه", "تقسیم سهم", "واحد پول")
                rows = []
                for line in doc.get("lines", ()):
                    price_basis_unit = (
                        line.get("sale_weight_unit_name_snapshot")
                        if line.get("price_basis_mode", "بسته‌بندی") == "وزن" else
                        line.get("sale_unit_name_snapshot", "")
                    )
                    net_kg, tare_kg, gross_kg = _weight_components_kg(line)
                    rows.append(("کالا", to_persian_digits(doc.get("document_no", "")),
                        to_persian_digits(doc.get("jalali_date", "")), doc.get("customer_name_snapshot", ""),
                        doc.get("warehouse_name_snapshot", ""), line.get("product_name_snapshot", ""), format_public_cargo_mark_display(line.get("cargo_mark", "")),
                        format_allocation_source_display(
                            line.get("allocations") or (), line.get("base_unit_name_snapshot", ""),
                        ),
                        _number_text(line.get("sale_quantity")), line.get("sale_unit_name_snapshot", ""),
                        net_kg, tare_kg, to_persian_digits(line.get("container_count_snapshot", "۱")), gross_kg,
                        line.get("conversion_mode", ""),
                        _number_text(line.get("unit_price_minor")), price_basis_unit,
                        _number_text(line.get("gross_minor")), _number_text(line.get("line_discount_minor")),
                        _number_text(line.get("net_tax_basis_minor")), _number_text(line.get("vat_amount_minor")),
                        "—", "—", "—", CURRENCY_TITLES.get(doc.get("base_currency"), "")))
                route_labels = {"to_depot": "مسیر اول: محل فروش تا باربری", "depot_to_warehouse": "مسیر دوم: باربری تا انبار"}
                for cost in doc.get("transport_costs", ()):
                    share = ("مشتری {}٪ / فروشگاه {}٪".format(
                                to_persian_digits(cost.get("customer_share_percent", "0")),
                                to_persian_digits(cost.get("shop_share_percent", "0")))
                             if cost.get("bearer_mode") == "مشترک" else cost.get("bearer_mode", ""))
                    rows.append(("هزینه حمل", to_persian_digits(doc.get("document_no", "")),
                        to_persian_digits(doc.get("jalali_date", "")), doc.get("customer_name_snapshot", ""),
                        doc.get("warehouse_name_snapshot", ""), route_labels.get(cost.get("leg_code"), "هزینه حمل"), "—", "—",
                        to_persian_digits(cost.get("input_value", "0")),
                        "درصد" if cost.get("calculation_mode") == "درصد" else "مبلغ ثابت", "—", "—", "—", "—",
                        _number_text(cost.get("calculation_basis", 0)), "—", "—", _number_text(cost.get("total_amount", 0)),
                        "—", "—", "—", cost.get("actual_payer_type", ""), cost.get("bearer_mode", ""),
                        share, CURRENCY_TITLES.get(doc.get("base_currency"), "")))
                title = "فاکتور فروش {}".format(to_persian_digits(doc.get("document_no", "")))
            resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
            actor_name, registered_at = record_audit_display(doc, resolver)
            headers, rows = self._hide_vat_export_columns(headers, rows)
            headers += ("ثبت‌کننده", "تاریخ و ساعت ثبت")
            rows = [tuple(item) + (actor_name, registered_at) for item in rows]
            path = filedialog.asksaveasfilename(parent=self.frame, title="ذخیره سند فروش در اکسل",
                defaultextension=".xlsx", filetypes=(("فایل صفحه‌گسترده", "*.xlsx"),), initialfile=title + ".xlsx")
            if not path:
                return
            write_xlsx(path, title, headers, rows, self.colors, footer_text=FOOTER_EXCEL_TEXT)
            with zipfile.ZipFile(path) as workbook:
                if workbook.testzip() or not {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"}.issubset(workbook.namelist()):
                    raise ValueError("فایل صفحه‌گسترده ساختار کامل ندارد.")
            messagebox.showinfo("خروجی اکسل", "فایل سند ذخیره شد.\n{}".format(path), parent=self.frame)
        except Exception as exc:
            messagebox.showerror("خروجی اکسل", str(exc), parent=self.frame)

    def export_register(self):
        if self.show_returns:
            headers = ("شماره برگشت", "تاریخ برگشت", "شماره فاکتور اصلی", "مشتری", "اعتبار مشتری",
                       "واحد پول", "وضعیت", "علت")
            rows = [(to_persian_digits(r.get("document_no", "")), to_persian_digits(r.get("jalali_date", "")),
                     to_persian_digits(r.get("sales_document_no_snapshot", "")),
                     r.get("customer_name_snapshot", ""), _number_text(r.get("customer_credit_minor")),
                     CURRENCY_TITLES.get(r.get("base_currency"), ""), r.get("status", ""), r.get("reason", "")) for r in self.rows]
            title = "برگشت از فروش"
        else:
            headers = ("شماره فاکتور", "تاریخ شمسی", "مشتری", "انبار", "جمع ناخالص",
                       "تخفیف ردیف‌ها", "تخفیف کل", "هزینه حمل", "مالیات", "مبلغ نهایی", "واحد پول", "وضعیت")
            rows = [(to_persian_digits(r.get("document_no", "")), to_persian_digits(r.get("jalali_date", "")),
                     r.get("customer_name_snapshot", ""), r.get("warehouse_name_snapshot", ""),
                     _number_text(r.get("gross_minor")), _number_text(r.get("line_discount_minor")),
                     _number_text(r.get("document_discount_minor")), _number_text(r.get("freight_minor")),
                     _number_text(r.get("vat_amount_minor")), _number_text(r.get("final_amount_minor")),
                     CURRENCY_TITLES.get(r.get("base_currency"), ""), r.get("status", "")) for r in self.rows]
            title = "فهرست فروشها"
        resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
        headers, rows = self._hide_vat_export_columns(headers, rows)
        headers += ("ثبت‌کننده", "تاریخ و ساعت ثبت")
        rows = [tuple(item) + record_audit_display(record, resolver)
                for item, record in zip(rows, self.rows)]
        path = filedialog.asksaveasfilename(parent=self.frame, title="ذخیره گزارش فروش در اکسل",
                                            defaultextension=".xlsx", filetypes=(("فایل صفحه‌گسترده", "*.xlsx"),),
                                            initialfile=title + ".xlsx")
        if not path:
            return
        try:
            write_xlsx(path, title, headers, rows, self.colors, footer_text=FOOTER_EXCEL_TEXT)
            with zipfile.ZipFile(path) as workbook:
                if workbook.testzip() or not {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"}.issubset(workbook.namelist()):
                    raise ValueError("فایل صفحه‌گسترده ساختار کامل ندارد.")
            messagebox.showinfo("خروجی اکسل", "فایل گزارش ذخیره شد.\n{}".format(path), parent=self.frame)
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            messagebox.showerror("خروجی اکسل", str(exc), parent=self.frame)


    def dispose(self):
        """Cancel page-scoped delayed search before its frame is replaced."""
        job = getattr(self, "_search_refresh_job", None)
        self._search_refresh_job = None
        if job is not None:
            try:
                self.frame.after_cancel(job)
            except tk.TclError:
                pass


class SalesInvoiceDialog(object):
    """Compact multi-line sales invoice dialog."""

    def __init__(self, parent, service, party_service, catalog_service, financial_setup_service,
                 actor_user_id, font_family, theme_name, on_saved, existing_invoice=None, can_post=True,
                 proforma_mode=False, permissions=None, confirmed_edit=False, revision_reason="",
                 allow_commission_revision=False, on_confirmed=None):
        self.parent = parent
        self.service = service
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.financial_setup_service = financial_setup_service
        vat_enabled_getter = getattr(financial_setup_service, "get_vat_enabled", None)
        self.vat_enabled = bool(vat_enabled_getter()) if callable(vat_enabled_getter) else True
        effective_rate_getter = getattr(financial_setup_service, "get_effective_vat_rate", None)
        self.effective_vat_rate = str(effective_rate_getter()) if callable(effective_rate_getter) else (
            str(financial_setup_service.get_vat_rate()) if financial_setup_service else "10")
        if not self.vat_enabled:
            self.effective_vat_rate = "0"
        self.actor_user_id = actor_user_id
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_saved = on_saved
        self.on_confirmed = on_confirmed
        self.existing_invoice = existing_invoice
        self.can_post = bool(can_post)
        self.permissions = set(permissions or ())
        self.proforma_mode = bool(proforma_mode)
        self.confirmed_edit = bool(confirmed_edit)
        self.revision_reason = normalize_persian_display(revision_reason or "").strip()
        self.allow_commission_revision = bool(allow_commission_revision)
        self.document_type = "sales_proforma" if self.proforma_mode else "sales_invoice"
        self.document_prefix = "PFS" if self.proforma_mode else "FFR"
        self.currency = (self.financial_setup_service.get_settings() or {}).get("base_currency", "IRT")
        # Proforma forms can show a lightweight loading shell while catalog data is
        # prepared off the UI thread. New proformas need only default customer/
        # warehouse/unit data; editing a saved proforma also preloads full catalog
        # lists in the worker so opening the editor does not block Tk on bulk reads.
        self._defer_new_proforma_catalogs = bool(self.proforma_mode and not self.existing_invoice)
        self._defer_existing_proforma_catalogs = bool(
            self.proforma_mode and self.existing_invoice and
            self.existing_invoice.get("_defer_proforma_catalog_load")
        )
        self._defer_proforma_catalogs = bool(
            self._defer_new_proforma_catalogs or self._defer_existing_proforma_catalogs
        )
        # Reserve only after the selected party is known, so a custom party code
        # can be embedded in the official document number from the first display.
        self.reserved_document_no = str((self.existing_invoice or {}).get("document_no") or "")
        self.lines = []
        self.editing_line_index = None
        self.preferred_source_ids = {}
        self.preferred_source_types = {}
        self.valid_until_var = tk.StringVar(value=(self.existing_invoice or {}).get("valid_until", ""))
        self.products = [] if self._defer_proforma_catalogs else self.catalog_service.list_products(active_only=True)
        self.product_map = {record_display_name(p): p for p in self.products}
        self.product_labels = list(self.product_map)
        self.customers = [] if self._defer_proforma_catalogs else self.party_service.list_parties(role="customer", status="فعال")
        self.customer_map = {p["display_name"]: p for p in self.customers}
        try:
            self.broker_profiles = [] if self.proforma_mode else list(self.service.list_broker_profiles(include_inactive=True))
        except Exception:
            self.broker_profiles = []
        self.broker_profile_by_id = {str(item.get("party_id") or ""): item for item in self.broker_profiles}
        if self._defer_proforma_catalogs:
            self.warehouses = []
            self._initial_unit_records = None
        else:
            self.warehouses = self.catalog_service.list_warehouses(active_only=True)
            self._initial_unit_records = None
        self.warehouse_map = {w["name"]: w for w in self.warehouses}
        self.top = tk.Toplevel(parent)
        try:
            self.app_root = self.top._root()
        except Exception:
            self.app_root = parent.winfo_toplevel()
        app_controller = getattr(self.app_root, "_rasme_main_window_controller", None)
        self.data_directory = str(getattr(app_controller, "data_directory", "") or "")
        self.actor_name = str(getattr(self.app_root, "_rasme_current_user_name", self.actor_user_id) or self.actor_user_id)
        self._club_points_ledger_store = None
        self._club_redemption_settings_store = None
        self.attachments_service = getattr(parent.winfo_toplevel(), "_rasme_attachment_service", None)
        self.pending_attachment_paths = []
        document_title = "پیش‌فاکتور فروش" if self.proforma_mode else "فاکتور فروش"
        self.top.title(("ویرایش فاکتور (نسخه قطعی)" if self.confirmed_edit else
                        (("ویرایش " if self.existing_invoice else "ثبت ") + document_title)))
        self.top.configure(bg=self.colors["background"])
        self.top.geometry("1120x710")
        self.top.minsize(900, 640)
        self.top.transient(parent.winfo_toplevel())
        # Clamp before creating/focusing form controls; doing it afterward can
        # steal key focus from grouped numeric entries on older Tk/Windows.
        try:
            if (self.top.winfo_screenwidth() < 1160 or self.top.winfo_screenheight() < 800):
                fit_toplevel_to_screen(self.top, 1120, 710, min_width=820, min_height=500)
        except tk.TclError:
            pass
        self.top.grab_set()
        if self._defer_proforma_catalogs:
            self._show_proforma_loading_shell()
            self._proforma_catalog_load_result = None
            self._proforma_catalog_load_started_at = time.perf_counter()
            self._proforma_catalog_thread = threading.Thread(
                target=self._load_proforma_catalog_snapshot, name="rasme-proforma-catalog-load", daemon=True,
            )
            self._proforma_catalog_thread.start()
            self._proforma_catalog_poll_job = self.top.after(35, self._poll_proforma_catalog_snapshot)
        else:
            self._build()
            enable_rtl_keyboard_navigation(self.top)
            if self.existing_invoice:
                self._load_existing_invoice()

    @staticmethod
    def _readonly_connection_for_database(database):
        """Open a separate read-only SQLite connection for background UI preload."""
        path = str(getattr(database, "path", "") or "").strip()
        if not path or path == ":memory:" or not os.path.isfile(path):
            return None
        try:
            uri = Path(path).resolve().as_uri() + "?mode=ro"
            connection = sqlite3.connect(uri, uri=True, timeout=5.0)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
            return connection
        except (sqlite3.Error, OSError, ValueError):
            return None

    def _show_proforma_loading_shell(self):
        """Make the new proforma window visible before any catalog reads run."""
        panel = tk.Frame(self.top, bg=self.colors["background"])
        panel.pack(fill="both", expand=True, padx=18, pady=18)
        tk.Label(
            panel, text="در حال آماده‌سازی پیش‌فاکتور فروش...",
            bg=self.colors["background"], fg=self.colors["navy"],
            font=(self.font_family, 11, "bold"), anchor="center", justify="center",
        ).pack(fill="x", expand=True, pady=(12, 8))
        self._proforma_loading_progress = ttk.Progressbar(panel, mode="indeterminate", length=240)
        self._proforma_loading_progress.pack(pady=(0, 12))
        self._proforma_loading_progress.start(12)
        self._proforma_loading_panel = panel
        self.top.update_idletasks()

    def _load_proforma_catalog_snapshot(self):
        """Preload proforma catalogs off-thread using separate read-only DB handles.

        New proformas only need the defaults because products are selected from
        stock. Editing needs the full active lists, but those reads still must not
        block the UI while the window is opening.
        """
        started = time.perf_counter()
        load_full_catalogs = bool(getattr(self, "_defer_existing_proforma_catalogs", False))
        catalog_conn = self._readonly_connection_for_database(getattr(self.catalog_service, "database", None))
        party_conn = self._readonly_connection_for_database(getattr(self.party_service, "database", None))
        try:
            units = None
            warehouses = None
            customers = None
            products = []
            if catalog_conn is not None:
                try:
                    units = [dict(row) for row in catalog_conn.execute(
                        "SELECT * FROM units WHERE is_active=1 ORDER BY unit_number"
                    ).fetchall()]
                    if load_full_catalogs:
                        products = [dict(row) for row in catalog_conn.execute(
                            "SELECT p.*,c.name AS category_name,u.name AS base_unit_name "
                            "FROM products p LEFT JOIN product_categories c ON c.id=p.category_id "
                            "JOIN units u ON u.id=p.base_unit_id WHERE p.is_active=1 "
                            "ORDER BY p.product_number"
                        ).fetchall()]
                        warehouses = [dict(row) for row in catalog_conn.execute(
                            "SELECT * FROM warehouses WHERE is_active=1 ORDER BY warehouse_number"
                        ).fetchall()]
                    else:
                        warehouses = [dict(row) for row in catalog_conn.execute(
                            "SELECT * FROM warehouses WHERE is_active=1 ORDER BY warehouse_number LIMIT 1"
                        ).fetchall()]
                except sqlite3.Error:
                    units = warehouses = None
                    products = []
                    try:
                        catalog_conn.close()
                    except sqlite3.Error:
                        pass
                    catalog_conn = None
            if catalog_conn is None:
                list_units = getattr(self.catalog_service, "list_units", None)
                units = list(list_units(active_only=True) or []) if callable(list_units) else []
                if load_full_catalogs:
                    products = list(self.catalog_service.list_products(active_only=True) or [])
                    warehouses = list(self.catalog_service.list_warehouses(active_only=True) or [])
                else:
                    try:
                        warehouses = list(self.catalog_service.list_warehouses(active_only=True, limit=1) or [])
                    except TypeError:
                        warehouses = list(self.catalog_service.list_warehouses(active_only=True) or [])[:1]
                    warehouses = warehouses[:1]

            if party_conn is not None:
                try:
                    query = (
                        "SELECT p.*, COALESCE((SELECT group_concat(role_code, ',') FROM party_roles pr "
                        "WHERE pr.party_id=p.id),'') AS role_codes "
                        "FROM parties p WHERE p.is_active=1 AND EXISTS ("
                        "SELECT 1 FROM party_roles rf WHERE rf.party_id=p.id AND rf.role_code='customer') "
                        "ORDER BY p.party_number DESC"
                    )
                    if not load_full_catalogs:
                        query += " LIMIT 1"
                    party_rows = party_conn.execute(query).fetchall()
                    customers = []
                    for row in party_rows:
                        customer = dict(row)
                        roles = tuple(code for code in str(customer.pop("role_codes") or "").split(",") if code)
                        customer["roles"] = roles
                        customer["role_titles"] = tuple(PARTY_ROLES[code] for code in roles if code in PARTY_ROLES)
                        customers.append(customer)
                except sqlite3.Error:
                    customers = None
                    try:
                        party_conn.close()
                    except sqlite3.Error:
                        pass
                    party_conn = None
            if party_conn is None:
                if load_full_catalogs:
                    customers = list(self.party_service.list_parties(role="customer", status="فعال") or [])
                else:
                    try:
                        customers = list(self.party_service.list_parties(
                            role="customer", status="فعال", limit=1,
                        ) or [])
                    except TypeError:
                        customers = list(self.party_service.list_parties(role="customer", status="فعال") or [])[:1]
                    customers = customers[:1]
            result = {
                "success": True, "products": products, "customers": customers,
                "warehouses": warehouses, "units": units,
                "load_seconds": time.perf_counter() - started,
            }
        except Exception as exc:
            result = {"success": False, "error": str(exc)[:300]}
        finally:
            for connection in (catalog_conn, party_conn):
                if connection is not None:
                    try:
                        connection.close()
                    except sqlite3.Error:
                        pass
        self._proforma_catalog_load_result = result

    def _poll_proforma_catalog_snapshot(self):
        """Attach preloaded records on Tk's thread and build the form."""
        try:
            if not self.top.winfo_exists():
                return
        except tk.TclError:
            return
        result = getattr(self, "_proforma_catalog_load_result", None)
        if result is None:
            self._proforma_catalog_poll_job = self.top.after(35, self._poll_proforma_catalog_snapshot)
            return
        try:
            self._proforma_loading_progress.stop()
        except (AttributeError, tk.TclError):
            pass
        try:
            self._proforma_loading_panel.destroy()
        except (AttributeError, tk.TclError):
            pass
        if not result.get("success"):
            messagebox.showerror(
                "پیش‌فاکتور فروش", "اطلاعات اولیه پیش‌فاکتور بارگذاری نشد:\n{}".format(result.get("error") or "خطای نامشخص"),
                parent=self.top,
            )
            self.top.destroy()
            return
        self.products = list(result.get("products") or [])
        self.product_map = {record_display_name(p): p for p in self.products}
        self.product_labels = list(self.product_map)
        self.customers = list(result.get("customers") or [])
        self.customer_map = {p["display_name"]: p for p in self.customers}
        self.warehouses = list(result.get("warehouses") or [])
        self.warehouse_map = {w["name"]: w for w in self.warehouses}
        self._initial_unit_records = list(result.get("units") or [])
        self._catalog_load_seconds = float(result.get("load_seconds") or 0.0)
        try:
            self._build()
            enable_rtl_keyboard_navigation(self.top)
            if self.existing_invoice:
                self._load_existing_invoice()
        except Exception as exc:
            messagebox.showerror(
                "پیش‌فاکتور فروش", "فرم پیش‌فاکتور آماده نشد:\n{}".format(str(exc)[:300]), parent=self.top,
            )
            self.top.destroy()

    def _choose_broker(self):
        """Open the same searchable Persian picker used for selecting a customer."""
        records = list(getattr(self, "broker_picker_records", ()) or ())
        if not records:
            messagebox.showinfo(
                "انتخاب واسطه‌گر",
                "واسطه‌گری برای انتخاب پیدا نشد. ابتدا در بخش مدیریت واسطه‌گرها یک واسطه تعریف کن.",
                parent=self.top,
            )
            return
        return SearchableRecordPicker(
            self.top, records, "broker", self._on_broker_chosen,
            font_family=self.font_family, theme_name=self.theme_name,
            title="انتخاب واسطه‌گر",
        )

    def _on_broker_chosen(self, record):
        """Store the chosen profile label and apply its default commission rate."""
        party_id = str((record or {}).get("party_id") or (record or {}).get("id") or "")
        label = getattr(self, "broker_picker_label_by_id", {}).get(party_id)
        if not label or label not in getattr(self, "broker_label_to_profile", {}):
            return
        self.broker_var.set(label)
        self._on_broker_selected()

    def _clear_broker_selection(self):
        """Explicitly remove the broker from this invoice."""
        if hasattr(self, "broker_var"):
            self.broker_var.set("بدون واسطه")
        if hasattr(self, "broker_rate_var"):
            self.broker_rate_var.set("")

    def _on_broker_selected(self, _event=None):
        if self.proforma_mode or not hasattr(self, "broker_rate_var"):
            return
        label = str(self.broker_var.get() or "")
        if label == "بدون واسطه":
            self.broker_rate_var.set("")
            return
        profile = getattr(self, "broker_label_to_profile", {}).get(label)
        if profile:
            self.broker_rate_var.set(to_persian_digits(str(profile.get("default_rate_percent") or "")))

    def _button(self, parent, title, callback, primary=False, danger=False):
        colors = self.colors
        return tk.Button(
            parent, text=title, command=callback, font=(self.font_family, 8, "bold"),
            bg=colors["danger"] if danger else (colors["accent"] if primary else colors["surface"]),
            fg="#FFFFFF" if primary or danger else colors["text"],
            activebackground=colors["navy"], activeforeground="#FFFFFF",
            relief="flat" if primary or danger else "solid", bd=0 if primary or danger else 1,
            padx=8, pady=3, cursor="hand2",
        )

    def _get_club_wallet_stores(self):
        if not self.data_directory:
            raise ValueError("مسیر داده‌های برنامه برای خواندن اعتبار باشگاه مشخص نیست.")
        if self._club_points_ledger_store is None or self._club_redemption_settings_store is None:
            from rasme_kasebi_persian.ui.customer_club_screen import (
                CustomerClubPointsLedgerStore, CustomerClubRedemptionSettingsStore,
            )
            self._club_points_ledger_store = CustomerClubPointsLedgerStore(self.data_directory)
            self._club_redemption_settings_store = CustomerClubRedemptionSettingsStore(self.data_directory)
        return self._club_points_ledger_store, self._club_redemption_settings_store

    def _reconcile_club_discount_spends(self):
        if self.proforma_mode:
            return 0
        ledger_store, _settings_store = self._get_club_wallet_stores()
        list_rows = getattr(self.service, "list_customer_club_wallet_spend_rows", None)
        if not callable(list_rows):
            raise ValueError("سرویس دفتر فروش امکان تطبیق مصرف اعتبار باشگاه را ندارد.")
        return ledger_store.reconcile_invoice_discount_spends(list_rows(), actor_name=self.actor_name)

    def _club_accounting_context(self):
        # The invoice editor runs in its own Toplevel.  Its winfo_toplevel()
        # returns that dialog, not the main Tk root where the application
        # publishes the shared accounting services.  Use the root captured at
        # construction time so the purchase-credit balance can be reconciled
        # and the wallet settlement can be posted from this form.
        root = getattr(self, "app_root", None)
        if root is None:
            try:
                root = self.parent.winfo_toplevel()
            except Exception:
                root = None
        context = getattr(root, "_rasme_financial_context", {}) or {}
        accounting = context.get("accounting_service")
        sync_service = context.get("accounting_sync_service")
        actor_id = str(context.get("current_user_id") or self.actor_user_id or "").strip()
        return accounting, sync_service, context, actor_id

    def _reconcile_club_purchase_credit_issuances(self, ledger_store=None):
        accounting, _sync_service, _context, actor_id = self._club_accounting_context()
        if accounting is None or not actor_id:
            raise ValueError("سرویس حسابداری اعتبار خرید باشگاه در دسترس نیست.")
        if ledger_store is None:
            ledger_store, _settings_store = self._get_club_wallet_stores()
        entries = ledger_store.load()["entries"]
        return accounting.reconcile_customer_club_credit_issuances(entries, actor_id)

    def _reconcile_club_purchase_credit_spends(self):
        if self.proforma_mode:
            return 0
        ledger_store, _settings_store = self._get_club_wallet_stores()
        accounting, sync_service, context, actor_id = self._club_accounting_context()
        if accounting is None or not actor_id:
            raise ValueError("سرویس حسابداری اعتبار خرید باشگاه در دسترس نیست.")
        self._reconcile_club_purchase_credit_issuances(ledger_store)
        list_rows = getattr(self.service, "list_customer_club_credit_spend_rows", None)
        if not callable(list_rows):
            raise ValueError("سرویس فروش امکان تطبیق مصرف اعتبار خرید باشگاه را ندارد.")
        rows = list_rows()
        pending = []
        connection = getattr(getattr(accounting, "database", None), "connection", None)
        for row in rows:
            if (str(row.get("status") or "") != "تأییدشده" or bool(int(row.get("is_deleted") or 0))
                    or int(row.get("credit_amount_minor") or 0) <= 0):
                continue
            invoice_id = str(row.get("invoice_id") or "")
            active = accounting.get_customer_club_credit_application(invoice_id, active_only=True)
            if not active:
                source_exists = False
                if connection is not None:
                    source_exists = bool(connection.execute(
                        "SELECT 1 FROM accounting_source_documents WHERE document_type='sales_invoice' AND document_id=?",
                        (invoice_id,),
                    ).fetchone())
                if not source_exists:
                    pending.append(row)
        if pending:
            sync_documents = getattr(sync_service, "sync_operational_documents", None)
            if not callable(sync_documents):
                raise ValueError("فاکتور دارای اعتبار خرید هنوز در دفترکل نیست و سرویس همگام‌سازی در دسترس نیست.")
            sync_documents(
                context.get("sales_service") or self.service, context.get("purchase_service"), actor_id,
                consignment_service=context.get("consignment_service"),
                base_currency=self.currency or "IRT",
            )
        return ledger_store.reconcile_invoice_purchase_credit_spends(
            rows, accounting, actor_id, actor_name=self.actor_name,
        )

    def _refresh_club_discount_wallet(self, *_args):
        if self.proforma_mode or not self.club_discount_row:
            return
        try:
            customer = self.customer_map.get(self.customer_var.get())
            if not customer:
                self.club_discount_balance_var.set("برای نمایش اعتبار تخفیف، مشتری را انتخاب کن.")
                self.club_discount_balance_amount_var.set("")
                self.club_discount_balance_currency_var.set("")
                if hasattr(self, "club_purchase_credit_var"):
                    self.club_purchase_credit_var.set("برای نمایش اعتبار خرید باشگاه، مشتری را انتخاب کن.")
                    self.club_purchase_credit_amount_var.set("")
                    self.club_purchase_credit_currency_var.set("")
                    self.club_purchase_credit_enabled_var.set(False)
                    self.club_purchase_credit_use_amount_var.set("")
                self.club_discount_check.configure(state=("disabled" if self.confirmed_edit else "normal"))
                if self.club_purchase_credit_check is not None and not self.confirmed_edit:
                    self.club_purchase_credit_check.configure(state="disabled")
                self._toggle_club_purchase_credit_entry()
                return
            ledger_store, settings_store = self._get_club_wallet_stores()
            self._reconcile_club_discount_spends()
            try:
                self._reconcile_club_purchase_credit_spends()
                purchase_credit_error = ""
            except Exception as credit_exc:
                purchase_credit_error = str(credit_exc)
            settings = settings_store.load()
            entries = ledger_store.load()["entries"]
            wallets = ledger_store._benefit_balances(entries)
            customer_id = str(customer.get("id") or "")
            currency = str(self.currency or "IRT")
            wallet_key = (customer_id, "discount", currency)
            available = max(0, int(wallets.get(wallet_key, 0)))
            purchase_credit_key = (customer_id, "credit", currency)
            purchase_credit_available = max(0, int(wallets.get(purchase_credit_key, 0)))
            currency_title = CURRENCY_TITLES.get(currency, currency)
            if hasattr(self, "club_purchase_credit_var"):
                if purchase_credit_error:
                    self.club_purchase_credit_var.set("اعتبار خرید نیازمند تطبیق حسابداری است:")
                    self.club_purchase_credit_amount_var.set("")
                    self.club_purchase_credit_currency_var.set("")
                    if self.club_purchase_credit_check is not None and not self.confirmed_edit:
                        self.club_purchase_credit_check.configure(state="disabled")
                else:
                    accounting, _sync, _context, _actor_id = self._club_accounting_context()
                    ledger_available = purchase_credit_available
                    gl_available = int(accounting.get_party_control_balance(
                        "system-account-2320", customer_id, currency,
                    )) if accounting is not None else -1
                    if gl_available < 0 or gl_available != ledger_available:
                        self.club_purchase_credit_var.set("ماندهٔ اعتبار خرید با دفترکل تطبیق ندارد:")
                        self.club_purchase_credit_amount_var.set("")
                        self.club_purchase_credit_currency_var.set("")
                        if self.club_purchase_credit_check is not None and not self.confirmed_edit:
                            self.club_purchase_credit_check.configure(state="disabled")
                    else:
                        self.club_purchase_credit_var.set("موجودی اعتبار خرید باشگاه:")
                        self.club_purchase_credit_amount_var.set(
                            to_persian_digits(format(ledger_available, ",d").replace(",", "٬"))
                        )
                        self.club_purchase_credit_currency_var.set(currency_title)
                        if self.club_purchase_credit_check is not None and not self.confirmed_edit:
                            self.club_purchase_credit_check.configure(state="normal")
            # A reward may award a direct discount wallet even when the general
            # points-to-discount conversion rule is disabled. Existing balances
            # remain usable; the setting only controls generating new converted
            # balances, not spending a valid reward already granted to the customer.
            if settings.get("discount_enabled") or available > 0:
                label = ("اعتبار تخفیف قابل استفاده:" if settings.get("discount_enabled")
                         else "اعتبار تخفیف جایزه / ماندهٔ موجود:")
                self.club_discount_balance_var.set(label)
                self.club_discount_balance_amount_var.set(
                    to_persian_digits(format(available, ",d").replace(",", "٬"))
                )
                self.club_discount_balance_currency_var.set(currency_title)
                if not self.confirmed_edit:
                    self.club_discount_check.configure(state="normal")
            else:
                self.club_discount_balance_var.set("قانون اعتبار تخفیف باشگاه غیرفعال است و موجودی قابل استفاده‌ای وجود ندارد.")
                self.club_discount_balance_amount_var.set("")
                self.club_discount_balance_currency_var.set("")
                if not self.confirmed_edit:
                    saved_amount = int((self.existing_invoice or {}).get("customer_club_discount_minor") or 0)
                    if saved_amount > 0:
                        # Let the operator remove an already-saved, unconfirmed wallet discount.
                        self.club_discount_check.configure(state="normal")
                    else:
                        self.club_discount_enabled_var.set(False)
                        self.club_discount_check.configure(state="disabled")
            self._toggle_club_discount_entry()
        except Exception as exc:
            self.club_discount_balance_var.set("اعتبار باشگاه خوانده نشد: {}".format(str(exc)[:120]))
            self.club_discount_balance_amount_var.set("")
            self.club_discount_balance_currency_var.set("")
            if hasattr(self, "club_purchase_credit_var"):
                self.club_purchase_credit_var.set("موجودی اعتبار خرید باشگاه خوانده نشد.")
                self.club_purchase_credit_amount_var.set("")
                self.club_purchase_credit_currency_var.set("")
                if self.club_purchase_credit_check is not None and not self.confirmed_edit:
                    self.club_purchase_credit_check.configure(state="disabled")
            try:
                if not self.confirmed_edit:
                    self.club_discount_check.configure(state="disabled")
            except Exception:
                pass
            self._toggle_club_discount_entry()

    def _toggle_club_discount_entry(self):
        entry = getattr(self, "club_discount_amount_entry", None)
        if entry is None:
            return
        enabled = bool(self.club_discount_enabled_var.get()) and not self.confirmed_edit
        try:
            entry.configure(state="normal" if enabled else "disabled")
        except tk.TclError:
            pass

    def _toggle_club_purchase_credit_entry(self):
        entry = getattr(self, "club_purchase_credit_use_amount_entry", None)
        if entry is None:
            return
        enabled = bool(self.club_purchase_credit_enabled_var.get()) and not self.confirmed_edit
        try:
            entry.configure(state="normal" if enabled else "disabled")
        except tk.TclError:
            pass

    def _get_club_purchase_credit_minor(self):
        if self.proforma_mode:
            return 0
        if self.confirmed_edit and self.existing_invoice:
            return max(0, int(self.existing_invoice.get("customer_club_credit_minor") or 0))
        if not bool(self.club_purchase_credit_enabled_var.get()):
            return 0
        return _parse_display_amount(self.club_purchase_credit_use_amount_var.get(), "اعتبار خرید باشگاه")

    def _validate_club_purchase_credit_application(self, payload, customer):
        amount = int(payload.get("customer_club_credit_minor") or 0)
        if amount <= 0:
            return
        if self.proforma_mode:
            raise ValueError("استفاده از اعتبار خرید در پیش‌فاکتور امکان‌پذیر نیست.")
        if self.confirmed_edit:
            existing_amount = int((self.existing_invoice or {}).get("customer_club_credit_minor") or 0)
            if amount != existing_amount:
                raise ValueError("در اصلاح فاکتور قطعی، مبلغ اعتبار خرید قبلی قابل تغییر نیست.")
            return
        if str(payload.get("customer_party_id") or "") != str(customer.get("id") or ""):
            raise ValueError("مشتری فاکتور با مشتری اعتبار خرید سازگار نیست.")
        if str(self.currency or "") not in ("IRR", "IRT"):
            raise ValueError("واحد پول فاکتور برای استفاده از اعتبار خرید معتبر نیست.")
        if amount > int(self.service.preview_final_amount(payload)):
            raise ValueError("اعتبار خرید نمی‌تواند از مبلغ نهایی فاکتور بیشتر باشد.")
        ledger_store, _settings_store = self._get_club_wallet_stores()
        self._reconcile_club_purchase_credit_spends()
        entries = ledger_store.load()["entries"]
        wallets = ledger_store._benefit_balances(entries)
        customer_id = str(customer.get("id") or "")
        currency = str(self.currency)
        available = max(0, int(wallets.get((customer_id, "credit", currency), 0)))
        accounting, _sync, _context, _actor_id = self._club_accounting_context()
        if accounting is None:
            raise ValueError("سرویس حسابداری اعتبار خرید در دسترس نیست؛ فاکتور با اعتبار خرید تأیید نشد.")
        gl_available = max(0, int(accounting.get_party_control_balance("system-account-2320", customer_id, currency)))
        if available != gl_available:
            raise ValueError("ماندهٔ کیف اعتبار خرید با دفترکل تطبیق ندارد؛ ابتدا مغایرت را بررسی کن.")
        if amount > available:
            raise ValueError("اعتبار خرید مشتری کافی نیست؛ موجودی قابل استفاده {} {} است.".format(
                to_persian_digits(format(available, ",d").replace(",", "٬")),
                CURRENCY_TITLES.get(currency, currency)))

    def _on_sales_customer_changed_for_club_wallet(self, *_args):
        self._refresh_club_discount_wallet()

    def _get_club_discount_minor(self):
        if self.proforma_mode:
            return 0
        if self.confirmed_edit and self.existing_invoice:
            return max(0, int(self.existing_invoice.get("customer_club_discount_minor") or 0))
        if not bool(self.club_discount_enabled_var.get()):
            return 0
        return _parse_display_amount(self.club_discount_amount_var.get(), "اعتبار تخفیف باشگاه")

    def _validate_club_discount_application(self, payload, customer):
        amount = int(payload.get("customer_club_discount_minor") or 0)
        if amount <= 0:
            return
        if self.proforma_mode:
            raise ValueError("استفاده از اعتبار باشگاه در پیش‌فاکتور امکان‌پذیر نیست.")
        if self.confirmed_edit:
            # The already-issued wallet spend is retained on a confirmed revision.
            existing_amount = int((self.existing_invoice or {}).get("customer_club_discount_minor") or 0)
            if amount != existing_amount:
                raise ValueError("در اصلاح فاکتور قطعی، مبلغ اعتبار تخفیف قبلی قابل تغییر نیست.")
            return
        ledger_store, settings_store = self._get_club_wallet_stores()
        settings = settings_store.load()
        if str(payload.get("customer_party_id") or "") != str(customer.get("id") or ""):
            raise ValueError("مشتری فاکتور با مشتری اعتبار تخفیف سازگار نیست.")
        if str(self.currency or "") not in ("IRR", "IRT"):
            raise ValueError("واحد پول فاکتور برای استفاده از اعتبار باشگاه معتبر نیست.")
        self._reconcile_club_discount_spends()
        entries = ledger_store.load()["entries"]
        wallets = ledger_store._benefit_balances(entries)
        wallet_key = (str(customer.get("id") or ""), "discount", str(self.currency))
        available = max(0, int(wallets.get(wallet_key, 0)))
        if not settings.get("discount_enabled") and available <= 0:
            raise ValueError("قانون تبدیل امتیاز به تخفیف غیرفعال است و اعتبار تخفیف قابل استفاده‌ای برای این مشتری وجود ندارد.")
        if amount > available:
            raise ValueError("اعتبار تخفیف مشتری کافی نیست؛ موجودی قابل استفاده {} {} است.".format(
                to_persian_digits(format(available, ",d").replace(",", "٬")),
                CURRENCY_TITLES.get(self.currency, self.currency)))
        baseline = dict(payload)
        baseline["document_discount_minor"] = max(0, int(payload.get("document_discount_minor") or 0) - amount)
        baseline["customer_club_discount_minor"] = 0
        baseline_total = int(self.service.preview_final_amount(baseline))
        if amount > baseline_total:
            raise ValueError("مبلغ اعتبار تخفیف از مبلغ قابل تخفیف این فاکتور بیشتر است.")

    def _label(self, parent, text, row, col, span=1):
        caption = build_rtl_field_caption(parent, text, self.font_family, 8,
                                          self.colors["surface"], self.colors["text"])
        caption.grid(row=row, column=col, columnspan=span, sticky="e", padx=4, pady=3)
        return caption

    def _entry(self, parent, variable, width=15):
        entry = ttk.Entry(parent, textvariable=variable, width=width, justify="right", font=(self.font_family, 9))
        bind_persian_input(entry, live=False)
        return entry

    def _field_cell(self, parent, label, widget, row, column, span=1):
        # Label is placed immediately to the right of its own field. Widgets
        # keep their Tk parent so the container never mixes pack and grid.
        label_widget = build_rtl_field_caption(
            parent, label, self.font_family, 8, self.colors["surface"], self.colors["text"],
            bold=True, ensure_colon=False,
        )
        label_column = column + max(1, span) - 1
        # Label columns keep their natural requested width; value columns take
        # the remaining space.  This prevents the old equal-width grid from
        # pushing captions far away from their own inputs.
        parent.grid_columnconfigure(label_column, weight=0)
        for value_column in range(column, label_column):
            parent.grid_columnconfigure(value_column, weight=1)
        # Top-align every caption/control pair. Some hosts (product picker,
        # weight/unit selector) contain a second action or hint row; centered
        # vertical placement made their paired search/quantity entries drift.
        label_widget.grid(row=row, column=label_column, sticky="ne", padx=(2, 1), pady=2)
        widget.grid(row=row, column=column, columnspan=max(1, span - 1), sticky="new",
                    padx=(1, 2), pady=2, ipady=1)
        return label_widget

    def _picker_field(self, parent, variable, callback, button_text="جست‌وجو", width=18,
                      entry_font_size=8, entry_style=None):
        """Build a readonly value field plus a picker button, matching the cargo-owner selector."""
        host = tk.Frame(parent, bg=self.colors["surface"])
        entry_kwargs = {
            "textvariable": variable, "width": width, "state": "readonly",
            "justify": "right", "font": (self.font_family, entry_font_size),
        }
        if entry_style:
            entry_kwargs["style"] = entry_style
        entry = ttk.Entry(host, **entry_kwargs)
        entry.pack(side="right", fill="x", expand=True, padx=(2, 0))
        button = self._button(host, button_text, callback)
        button.pack(side="left", padx=(4, 0), fill="y")
        return host, entry, button

    def _set_picker_enabled(self, button, enabled):
        try:
            button.configure(state="normal" if enabled else "disabled")
        except Exception:
            pass

    def _quick_add_customer(self):
        if "parties.create" not in self.permissions:
            return
        open_party_quick_add(
            self.top, self.party_service, "customer", self.actor_user_id,
            self._on_customer_chosen, self.font_family, self.theme_name,
        )

    def _choose_customer(self):
        open_party_picker(
            self.top, self.party_service, self._on_customer_chosen,
            role="customer", font_family=self.font_family, theme_name=self.theme_name,
            actor_user_id=self.actor_user_id, permissions=self.permissions,
        )

    def _on_customer_chosen(self, record):
        selected = next((party for party in self.customers if str(party.get("id")) == str(record.get("id"))), None)
        if selected is None and record:
            selected = dict(record)
            self.customers.append(selected)
        if selected:
            self.customer_map = {name: party for name, party in self.customer_map.items()
                                 if str(party.get("id")) != str(selected.get("id"))}
            self.customer_map[selected["display_name"]] = selected
            self.customer_var.set(selected["display_name"])
            self._refresh_reserved_number_for_date()

    def _quick_add_warehouse(self):
        if "warehouses.manage" not in self.permissions:
            return
        open_warehouse_quick_add(
            self.top, self.catalog_service, self.actor_user_id,
            self._on_warehouse_chosen, self.font_family, self.theme_name,
        )

    def _choose_warehouse(self):
        open_warehouse_picker(
            self.top, self.catalog_service, self._on_warehouse_chosen,
            font_family=self.font_family, theme_name=self.theme_name,
            actor_user_id=self.actor_user_id, permissions=self.permissions,
        )

    def _on_warehouse_chosen(self, record):
        selected = next((item for item in self.warehouses if str(item.get("id")) == str(record.get("id"))), None)
        if selected is None and record:
            selected = dict(record)
            self.warehouses.append(selected)
        if selected:
            self.warehouse_map = {name: item for name, item in self.warehouse_map.items()
                                  if str(item.get("id")) != str(selected.get("id"))}
            self.warehouse_map[selected["name"]] = selected
            self.warehouse_var.set(selected["name"])
            self.preferred_source_ids.clear()
            if hasattr(self, "product_var"):
                self.product_var.set("")

    def _quick_add_product(self):
        if "products.create" not in self.permissions:
            return
        open_product_quick_add(
            self.top, self.catalog_service, self.actor_user_id,
            self._on_product_chosen, self.font_family, self.theme_name,
        )

    def _choose_product(self):
        warehouse = self.warehouse_map.get(self.warehouse_var.get())
        if not warehouse:
            messagebox.showwarning("انتخاب کالا از موجودی", "ابتدا انبار موردنظر را انتخاب کنید.", parent=self.top)
            return
        try:
            chosen = SalesWarehouseStockPickerDialog.ask(
                self.top, self.service, self.catalog_service, warehouse,
                self.font_family, self.theme_name,
            )
        except Exception as exc:
            messagebox.showerror("انتخاب کالا از موجودی", str(exc), parent=self.top)
            return
        if not chosen:
            return
        product = chosen["product"]
        product_id = str(product.get("id"))
        if not any(str(item.get("id")) == product_id for item in self.products):
            self.products.append(dict(product))
        source_id = str(chosen.get("source_id") or "")
        # A stock-picker choice applies to the next line only; discard stale
        # choices so another product cannot inherit a prior consignment source.
        self.preferred_source_ids.clear()
        self.preferred_source_ids[product_id] = [source_id] if source_id else []
        self.preferred_source_types[product_id] = str((chosen.get("source") or {}).get("source_type") or "")
        # Use a warehouse/source-aware label instead of the old generic catalog name.
        for old_label, old_product in tuple(self.product_map.items()):
            if str(old_product.get("id")) == product_id:
                self.product_map.pop(old_label, None)
                if old_label in self.product_labels:
                    self.product_labels.remove(old_label)
        display_label = chosen.get("display_label") or record_display_name(product) or product.get("name", "کالا")
        self.product_map[display_label] = product
        if display_label not in self.product_labels:
            self.product_labels.append(display_label)
        self.product_var.set(display_label)
        self._on_product_changed()
        # The stock picker already knows the exact purchased/consignment lot.
        # Show its real cargo mark immediately; the older code stored the source
        # id but never copied the selected source's mark into this readonly field.
        chosen_source = chosen.get("source") or {}
        self.cargo_mark_var.set(format_invoice_cargo_mark_preview(chosen_source.get("cargo_mark")))

    def _on_product_chosen(self, record):
        selected = next((product for product in self.products
                         if str(product.get("id")) == str(record.get("id"))), None)
        if selected is None and record:
            selected = dict(record)
            self.products.append(selected)
        if not selected:
            return
        label = next((name for name, product in self.product_map.items()
                      if str(product.get("id")) == str(selected.get("id"))), None)
        if label is None:
            label = record_display_name(selected) or "کالا"
            self.product_map[label] = selected
            self.product_labels.append(label)
        self.product_var.set(label)
        self._on_product_changed()

    def _unit_picker_records(self):
        records = []
        for label, option in getattr(self, "unit_options", {}).items():
            record = dict(option)
            record["id"] = str(option.get("unit_id") or option.get("id") or label)
            record["picker_id"] = record["id"]
            record["label"] = label
            record["name"] = option.get("unit_name") or option.get("name") or label
            record["symbol"] = option.get("unit_symbol") or option.get("symbol") or ""
            record["dimension"] = option.get("dimension") or "—"
            records.append(record)
        return records

    def _choose_sales_unit(self):
        records = self._unit_picker_records()
        if not records:
            messagebox.showinfo("انتخاب واحد فروش", "ابتدا کالا را انتخاب کنید تا واحدهای مجاز آن نمایش داده شوند.", parent=self.top)
            return
        open_unit_picker(self.top, records, self._on_sales_unit_chosen,
                         title="انتخاب واحد فروش کالا", font_family=self.font_family,
                         theme_name=self.theme_name)

    def _on_sales_unit_chosen(self, record):
        label = str(record.get("label") or record.get("name") or "")
        if label in getattr(self, "unit_options", {}):
            self.unit_var.set(label)
            self.unit_value_entry.configure(state="normal")
            self.unit_value_entry.delete(0, "end")
            self.unit_value_entry.insert(0, label)
            self.unit_value_entry.configure(state="readonly")
            self._refresh_weight_controls()

    def _choose_weight_unit(self):
        records = [dict(item) for item in getattr(self, "weight_units", {}).values()]
        if not records:
            return
        open_unit_picker(self.top, records, self._on_weight_unit_chosen,
                         title="انتخاب واحد وزن فروخته‌شده", font_family=self.font_family,
                         theme_name=self.theme_name)

    def _price_basis_caption(self):
        weight_unit = normalize_persian_display(
            self.weight_unit_var.get() if hasattr(self, "weight_unit_var") else ""
        ).strip()
        package = getattr(self, "selected_package", None)
        base_unit = getattr(self, "current_base_unit", {}) or {}
        if package:
            content_unit = self.catalog_service.get_unit(package.get("content_unit_id")) or {}
            if content_unit.get("dimension") == "وزن":
                # Display the same selected commercial unit used by calculation.
                basis = weight_unit or normalize_persian_display(content_unit.get("name") or "واحد وزن").strip()
                return "قیمت هر {} خالص ({})".format(basis, CURRENCY_TITLES.get(self.currency, ""))
            return "قیمت هر بسته ({})".format(CURRENCY_TITLES.get(self.currency, ""))
        basis = weight_unit or "واحد وزن"
        return "قیمت هر {} ({})".format(basis, CURRENCY_TITLES.get(self.currency, ""))

    def _update_price_basis_caption(self):
        caption = getattr(self, "price_cell", None)
        if caption is not None:
            caption.set_text(self._price_basis_caption())

    def _on_weight_unit_chosen(self, record):
        selected = next((item for item in self.weight_units.values()
                         if str(item.get("id")) == str(record.get("id"))), None)
        if selected:
            self._weight_unit_user_selected = True
            self.weight_unit_var.set(selected.get("name", ""))
            self.weight_unit_value_entry.configure(state="normal")
            self.weight_unit_value_entry.delete(0, "end")
            self.weight_unit_value_entry.insert(0, selected.get("name", ""))
            self.weight_unit_value_entry.configure(state="readonly")
            self._refresh_weight_controls()
            self._update_price_basis_caption()

    def _choose_valid_until(self):
        JalaliCalendarPopup(
            self.top, self.valid_until_var.get(),
            on_select=lambda value: self.valid_until_var.set(value),
            font_family=self.font_family, theme_name=self.theme_name,
        )

    def _bind_search_combo(self, combo, variable, original_values, search_index=None):
        """Bind a real live filter to a combobox, including writes/pastes.

        A trace is the primary trigger (rather than KeyRelease alone), so
        keyboard entry, paste, programmatic value changes and Persian-digit
        normalization all run the exact same search path.  Zero matches stay
        empty instead of silently restoring every option.
        """
        values = list(original_values or ())
        index = dict(search_index or {})
        state = getattr(combo, "_rasme_search_state", None)
        if state is None:
            state = {"values": [], "index": {}, "updating": False, "trace_id": None,
                     "last_selected": ""}
            combo._rasme_search_state = state

            def apply_filter(*_args):
                if state["updating"]:
                    return
                query = variable.get()
                current = list(state["values"])
                if not str(query or "").strip():
                    matches = current
                else:
                    matches = [
                        value for value in current
                        if search_matches(query, value, *state["index"].get(value, ()))
                    ]
                state["updating"] = True
                try:
                    combo.configure(values=tuple(matches))
                finally:
                    state["updating"] = False
                state["last_matches"] = tuple(matches)

            def restore_options():
                query = str(variable.get() or "").strip()
                if not query or query == state.get("last_selected"):
                    combo.configure(values=tuple(state["values"]))
                else:
                    apply_filter()

            def mark_selection(_event=None):
                selected = str(variable.get() or "")
                if selected in state["values"]:
                    state["last_selected"] = selected
                combo.after_idle(restore_options)

            state["apply_filter"] = apply_filter
            state["restore_options"] = restore_options
            state["mark_selection"] = mark_selection
            state["trace_id"] = variable.trace_add("write", apply_filter)
            combo.bind("<KeyRelease>", apply_filter, add="+")
            combo.configure(postcommand=restore_options)
            combo.bind("<FocusIn>", lambda _event: restore_options(), add="+")
            combo.bind("<Return>", mark_selection, add="+")
            combo.bind("<<ComboboxSelected>>", mark_selection, add="+")
            bind_persian_input(combo, live=False)
            try:
                from rasme_kasebi_persian.ui.keyboard_focus import keep_keyboard_focus_on_click
                keep_keyboard_focus_on_click(combo)
            except Exception:
                pass

        state["values"] = values
        state["index"] = index
        current_selection = str(variable.get() or "")
        state["last_selected"] = current_selection if current_selection in values else ""
        combo.configure(state="normal", values=tuple(values))
        state["apply_filter"]()
        return state

    def _build(self):
        # Keep save/post/close actions at the top of the window. The detailed
        # form scrolls below them so the primary actions never sit below the
        # visible working area on compact Windows 7 screens.
        actions = tk.Frame(self.top, bg=self.colors["background"],
                           highlightbackground=self.colors["border"], highlightthickness=1)
        self.actions_frame = actions
        actions.pack(side="top", fill="x", padx=8, pady=(5, 2))
        if self.confirmed_edit:
            self._button(actions, "ذخیره و قطعی‌سازی اصلاحات", lambda: self.submit(True), primary=True).pack(side="right", padx=4, pady=4)
        else:
            self._button(actions, ("ذخیره پیش‌نویس" if not self.proforma_mode else "ذخیره پیش‌نویس پیش‌فاکتور"),
                         lambda: self.submit(False)).pack(side="right", padx=4, pady=4)
            if self.can_post:
                action_label = "صدور پیش‌فاکتور" if self.proforma_mode else "ثبت و قطعی‌سازی"
                self._button(actions, action_label, lambda: self.submit(True), primary=True).pack(side="right", padx=4, pady=4)
        self.attachments_button = build_rtl_caption_button(
            actions, "مدارک مستند (اختیاری)", self.choose_pending_attachments,
            self.font_family, 8, self.colors["accent"], "#FFFFFF",
            self.colors.get("navy_2", self.colors["accent"]),
            self.colors.get("navy", self.colors["accent"]),
            border=self.colors.get("border"), padx=9, pady=4,
        )
        self.attachments_button.pack(side="right", padx=4, pady=4)
        self.attachments_count_var = tk.StringVar(master=actions, value="")
        tk.Label(actions, textvariable=self.attachments_count_var, bg=self.colors["background"],
                 fg=self.colors["muted"], font=(self.font_family, 8), anchor="e").pack(
            side="right", padx=(2, 5), pady=4)
        self._button(actions, "بستن", self.top.destroy).pack(side="left", padx=4, pady=4)

        scroll_host = tk.Frame(self.top, bg=self.colors["background"])
        scroll_host.pack(side="top", fill="both", expand=True)
        self.form_canvas = tk.Canvas(scroll_host, bg=self.colors["background"], highlightthickness=0, bd=0)
        self.form_scrollbar = ttk.Scrollbar(scroll_host, orient="vertical", command=self.form_canvas.yview)
        self.form_canvas.configure(yscrollcommand=self.form_scrollbar.set)
        self.form_scrollbar.pack(side="right", fill="y")
        self.form_canvas.pack(side="left", fill="both", expand=True)
        self.form_body = tk.Frame(self.form_canvas, bg=self.colors["background"])
        self._form_window = self.form_canvas.create_window((0, 0), window=self.form_body, anchor="nw")
        self.form_body.bind("<Configure>", lambda _e: self.form_canvas.configure(scrollregion=self.form_canvas.bbox("all")), add="+")
        self.form_canvas.bind("<Configure>", lambda e: self.form_canvas.itemconfigure(self._form_window, width=max(1, e.width)), add="+")

        head = tk.Frame(self.form_body, bg=self.colors["background"])
        head.pack(fill="x", padx=10, pady=7)
        document_title = "پیش‌فاکتور فروش" if self.proforma_mode else "فاکتور فروش"
        tk.Label(head, text=("ویرایش نسخه قطعی " if self.confirmed_edit else (("ویرایش " if self.existing_invoice else "ثبت ") + document_title)),
                 bg=self.colors["background"], fg=self.colors["navy"], font=(self.font_family, 13, "bold"), anchor="e").pack(side="right")
        tk.Label(head, text="شماره سند به‌صورت خودکار رزرو شده و قابل تغییر نیست.",
                 bg=self.colors["background"], fg=self.colors["muted"], font=(self.font_family, 8), anchor="e", justify="right").pack(side="left")

        header = tk.LabelFrame(self.form_body, text=("مشخصات پیش‌فاکتور" if self.proforma_mode else "مشخصات فاکتور"), bg=self.colors["surface"], fg=self.colors["navy"],
                               font=(self.font_family, 9, "bold"), bd=1, relief="solid", labelanchor="ne")
        header.pack(fill="x", padx=8, pady=3)
        for col in range(6):
            # RTL field pair: value expands, caption stays compact.
            header.grid_columnconfigure(col, weight=1 if col % 2 == 0 else 0)
        existing = self.existing_invoice or {}
        customer_label = next((name for name, party in self.customer_map.items()
                               if str(party["id"]) == str(existing.get("customer_party_id"))),
                              self.customers[0]["display_name"] if self.customers else "")
        warehouse_label = next((name for name, item in self.warehouse_map.items()
                                if str(item["id"]) == str(existing.get("warehouse_id"))),
                               self.warehouses[0]["name"] if self.warehouses else "")
        self.customer_var = tk.StringVar(value=customer_label)
        self.warehouse_var = tk.StringVar(value=warehouse_label)
        self.date_var = tk.StringVar(value=to_persian_digits(existing.get("jalali_date") or format_jalali(date.today(), persian_digits=True)))
        self.valid_until_var.set(to_persian_digits(existing.get("valid_until", "")))
        self.notes_var = tk.StringVar(value=existing.get("notes", ""))
        self.customer_host, self.customer_combo, self.customer_pick_button = self._picker_field(
            header, self.customer_var, self._choose_customer, width=24)
        if "parties.create" in self.permissions:
            self.customer_add_button = self._button(
                self.customer_host, "افزودن مشتری", self._quick_add_customer, primary=True,
            )
            self.customer_add_button.pack(side="left", padx=(4, 0), fill="y")
        self._field_cell(header, "مشتری", self.customer_host, 0, 4, 2)
        self.warehouse_host, self.warehouse_combo, self.warehouse_pick_button = self._picker_field(
            header, self.warehouse_var, self._choose_warehouse, width=20)
        if "warehouses.manage" in self.permissions:
            self.warehouse_add_button = self._button(
                self.warehouse_host, "افزودن انبار", self._quick_add_warehouse, primary=True,
            )
            self.warehouse_add_button.pack(side="left", padx=(4, 0), fill="y")
        self._field_cell(header, "انبار مقصد", self.warehouse_host, 0, 2, 2)
        date_entry = self._entry(header, self.date_var, 14)
        date_entry.bind("<FocusOut>", self._refresh_reserved_number_for_date, add="+")
        self._field_cell(header, "تاریخ شمسی", date_entry, 0, 0, 2)
        number_value = to_persian_digits(existing.get("document_no") or self.reserved_document_no)
        self.document_no_var = tk.StringVar(value=number_value)
        document_no_entry = ttk.Entry(header, textvariable=self.document_no_var, width=28, state="readonly",
                                      justify="right", font=(self.font_family, 9, "bold"))
        self._field_cell(header, "شماره فاکتور (تولید خودکار)", document_no_entry, 1, 4, 2)
        self.document_no_entry = document_no_entry
        try:
            self.customer_combo.bind("<<ComboboxSelected>>", self._refresh_reserved_number_for_date, add="+")
        except Exception:
            pass
        notes = self._entry(header, self.notes_var, 60)
        self._field_cell(header, "توضیحات", notes, 1, 0, 4)
        if self.proforma_mode:
            valid_until_host = tk.Frame(header, bg=self.colors["surface"])
            valid_until_entry = ttk.Entry(valid_until_host, textvariable=self.valid_until_var,
                                          width=14, state="readonly", justify="right",
                                          font=(self.font_family, 9))
            valid_until_entry.pack(side="right", fill="x", expand=True, padx=(2, 0))
            self._button(valid_until_host, "انتخاب تاریخ", self._choose_valid_until).pack(side="left", padx=(4, 0))
            self._field_cell(header, "تاریخ اعتبار تا", valid_until_host, 2, 4, 2)

        if not self.proforma_mode:
            broker_box = tk.LabelFrame(self.form_body, text="واسطه‌گر (اطلاعات داخلی و محرمانه)",
                                       bg=self.colors["surface"], fg=self.colors["navy"],
                                       font=(self.font_family, 9, "bold"), bd=1, relief="solid", labelanchor="ne")
            broker_box.pack(fill="x", padx=8, pady=5)
            # The input occupies the expanding left grid column and its label
            # occupies a separate fixed right column. Do not use _field_cell
            # here: span=1 would place both widgets in the same grid cell.
            broker_box.grid_columnconfigure(0, weight=1, minsize=360)
            broker_box.grid_columnconfigure(1, weight=0, minsize=105)
            self.broker_label_by_id = {str(p.get("party_id") or ""): (
                ((str(p.get("party_code") or "").strip() + " — ") if str(p.get("party_code") or "").strip() else "")
                + str(p.get("party_name") or "")) for p in self.broker_profiles}
            current_broker_id = str(existing.get("broker_party_id") or "")
            self.broker_label_to_profile = {}
            self.broker_picker_label_by_id = {}
            self.broker_picker_records = []
            for profile in self.broker_profiles:
                party_id = str(profile.get("party_id") or "")
                if not int(profile.get("is_active") or 0) and party_id != current_broker_id:
                    continue
                label = self.broker_label_by_id.get(party_id) or str(profile.get("party_name") or party_id)
                if not int(profile.get("is_active") or 0):
                    label = "[غیرفعال] " + label
                if label in self.broker_label_to_profile:
                    label += " ({})".format(party_id[:6])
                self.broker_label_to_profile[label] = profile
                self.broker_picker_label_by_id[party_id] = label

                # Reuse the customer's searchable party picker, but expose only
                # parties that already have a broker profile and are selectable
                # for this invoice. The visible label includes the party code.
                try:
                    party_record = dict(self.party_service.get_party(party_id) or {})
                except Exception:
                    party_record = {}
                broker_code = str(
                    profile.get("party_code") or party_record.get("custom_code") or
                    party_record.get("party_code") or ""
                ).strip()
                broker_name = str(
                    profile.get("party_name") or party_record.get("display_name") or label
                ).strip()
                party_record.update({
                    "id": party_id,
                    "party_id": party_id,
                    "display_name": broker_name,
                    "name": broker_name,
                    "custom_code": broker_code,
                    "party_code": broker_code,
                    "broker_code": broker_code,
                    "roles": ("broker",),
                    "role_titles": ("واسطه‌گر",),
                })
                self.broker_picker_records.append(party_record)

            current_label = self.broker_picker_label_by_id.get(current_broker_id, "بدون واسطه") if current_broker_id else "بدون واسطه"
            self.broker_var = tk.StringVar(value=current_label)
            self.broker_rate_var = tk.StringVar(value=to_persian_digits(str(existing.get("broker_rate_percent") or "")))
            broker_entry_style = "BrokerInvoicePicker.TEntry"
            broker_style = ttk.Style(self.top)
            broker_style.configure(
                broker_entry_style, font=(self.font_family, 10), padding=(9, 6),
                fieldbackground=self.colors["input"], foreground=self.colors["text"],
            )
            broker_style.map(
                broker_entry_style,
                fieldbackground=[("readonly", self.colors["input"]), ("disabled", self.colors["surface"])],
                foreground=[("readonly", self.colors["text"]), ("disabled", self.colors["muted"])],
            )
            self.broker_host, self.broker_entry, self.broker_search_button = self._picker_field(
                broker_box, self.broker_var, self._choose_broker, button_text="جست‌وجوی واسطه", width=42,
                entry_font_size=10, entry_style=broker_entry_style,
            )
            self.broker_search_button.configure(font=(self.font_family, 9, "bold"), padx=11, pady=5)
            self.broker_clear_button = self._button(
                self.broker_host, "بدون واسطه", self._clear_broker_selection,
            )
            self.broker_clear_button.configure(font=(self.font_family, 9, "bold"), padx=9, pady=5)
            self.broker_clear_button.pack(side="left", padx=(4, 0), fill="y")
            # Keep the old attribute name as an alias for integrations which
            # inspect the field, although the control is now a readonly Entry.
            self.broker_combo = self.broker_entry
            broker_caption = build_rtl_field_caption(
                broker_box, "واسطه‌گر", self.font_family, 9,
                self.colors["surface"], self.colors["text"], bold=True,
            )
            broker_caption.grid(row=0, column=1, sticky="e", padx=(4, 7), pady=5)
            self.broker_host.grid(row=0, column=0, sticky="ew", padx=(7, 4), pady=5, ipady=2)
            rate_caption = build_rtl_field_caption(broker_box, "نرخ پیش‌فرض واسطه برای ردیف‌های جدید", self.font_family, 8,
                                                   self.colors["surface"], self.colors["text"], bold=True)
            rate_caption.grid(row=1, column=1, sticky="e", padx=4, pady=3)
            # The default broker rate is the size reference for both per-line
            # rate fields below. Keep the percent sign outside the Entry so the
            # numeric width is identical across all three controls.
            self.broker_default_rate_host = tk.Frame(broker_box, bg=self.colors["surface"])
            self.broker_default_rate_host.grid(
                row=1, column=0, sticky="e", padx=(7, 4), pady=4,
            )
            rate_entry = self._entry(self.broker_default_rate_host, self.broker_rate_var, 12)
            rate_entry.pack(side="right", pady=2, ipady=2)
            self.broker_default_rate_entry = rate_entry
            self.broker_default_rate_suffix = tk.Label(
                self.broker_default_rate_host, text="٪", bg=self.colors["surface"],
                fg=self.colors["text"], font=(self.font_family, 9, "bold"),
            )
            self.broker_default_rate_suffix.pack(side="right", padx=(4, 3))
            tk.Label(broker_box, text="مبنا: خالص اقلام پس از تخفیف‌ها، پیش از مالیات و حمل",
                     bg=self.colors["surface"], fg=self.colors["muted"],
                     font=(self.font_family, 8), anchor="e", justify="right").grid(
                row=2, column=0, columnspan=2, sticky="ew", padx=4, pady=(0, 4))
            if current_broker_id and current_label in self.broker_label_to_profile and not str(self.broker_rate_var.get() or "").strip():
                profile = self.broker_label_to_profile[current_label]
                self.broker_rate_var.set(to_persian_digits(str(profile.get("default_rate_percent") or "")))
            if not current_broker_id:
                self.broker_rate_var.set("")
        linebox = tk.LabelFrame(self.form_body, text="افزودن ردیف کالا", bg=self.colors["surface"], fg=self.colors["navy"],
                                font=(self.font_family, 9, "bold"), bd=1, relief="solid", labelanchor="ne")
        self.linebox = linebox  # Stable reference for layout diagnostics and UI regression tests.
        linebox.pack(fill="x", padx=8, pady=3)
        for col in range(4):
            # Do not force label and value columns into equal widths.
            linebox.grid_columnconfigure(col, weight=1 if col % 2 == 0 else 0)
        self.product_var = tk.StringVar(value="")
        self.unit_var = tk.StringVar(value="")
        self.quantity_var = tk.StringVar(value="")
        self.base_quantity_var = tk.StringVar(value="")
        self.weight_unit_var = tk.StringVar(value="")
        self._weight_unit_user_selected = False
        self.price_var = tk.StringVar(value="")
        self.line_discount_var = tk.StringVar(value="0")
        # Per-line overrides; empty means use the immutable source/profile default.
        self.owner_commission_rate_var = tk.StringVar(value="")
        self.broker_line_rate_var = tk.StringVar(value="")
        self.tare_var = tk.StringVar(value="")
        self.container_count_var = tk.StringVar(value="۱")
        self._container_count_manually_set = False
        self.cargo_mark_var = tk.StringVar(value="")
        self.package_var = tk.StringVar(value="")
        self.package_map = {}
        self.selected_package = None
        configured_rate = self.effective_vat_rate
        self.vat_rate_var = tk.StringVar(value=format_decimal_persian(Decimal(str(configured_rate))) + "٪")
        self.tax_var = tk.StringVar(value="مشمول")

        self.product_host = tk.Frame(linebox, bg=self.colors["surface"])
        product_control_row = tk.Frame(self.product_host, bg=self.colors["surface"])
        product_control_row.pack(fill="x", expand=True)
        self.product_combo = ttk.Entry(
            product_control_row, textvariable=self.product_var, width=24, state="readonly",
            justify="right", font=(self.font_family, 8),
        )
        self.product_combo.pack(side="right", fill="x", expand=True, padx=(2, 0))
        self.product_pick_button = self._button(
            product_control_row, "انتخاب از موجودی", self._choose_product,
        )
        self.product_pick_button.pack(side="left", padx=(4, 0), fill="y")
        if "products.create" in self.permissions:
            self.product_add_button = self._button(
                self.product_host, "افزودن کالا", self._quick_add_product, primary=True,
            )
            # A dedicated full-width action row prevents the button from being
            # compressed by the product entry, picker and narrow form columns.
            self.product_add_button.configure(width=14, padx=8, pady=4, wraplength=180,
                                              justify="center", anchor="center")
            self.product_add_button.pack(side="bottom", fill="x", padx=2, pady=(3, 1))
        self._field_cell(linebox, "کالا و موجودی انبار", self.product_host, 0, 2, 2)

        self.unit_host, self.unit_combo, self.unit_pick_button = self._picker_field(
            linebox, self.unit_var, self._choose_sales_unit, button_text="انتخاب واحد", width=15)
        self.unit_value_entry = self.unit_combo  # compatibility alias for form tests
        self._set_picker_enabled(self.unit_pick_button, False)
        self._field_cell(linebox, "واحد فروش", self.unit_host, 0, 0, 2)

        self.quantity_entry = self._entry(linebox, self.quantity_var, 12)
        self.quantity_entry.bind("<KeyRelease>", lambda _e: self._refresh_weight_controls(), add="+")
        self.quantity_entry.bind("<KeyRelease>", self._sync_container_count_from_quantity, add="+")
        self._field_cell(linebox, "تعداد / مقدار فروش", self.quantity_entry, 1, 2, 2)

        weight_host = tk.Frame(linebox, bg=self.colors["surface"])
        self.weight_entry = self._entry(weight_host, self.base_quantity_var, 12)
        bind_persian_input(self.weight_entry, live=False)
        cached_initial_units = getattr(self, "_initial_unit_records", None)
        list_units = getattr(self.catalog_service, "list_units", None)
        if cached_initial_units is not None:
            available_units = list(cached_initial_units)
        else:
            available_units = list_units(active_only=True) if callable(list_units) else []
        # The measurement selector is intentionally not limited to the "weight"
        # dimension.  The operator may choose any active unit registered in the
        # catalog; conversion is validated against the product's unit mapping
        # before a variable-measure sales is posted.
        self.weight_units = {
            normalize_persian_display(u.get("name", "")): dict(u)
            for u in available_units if u.get("is_active", 1)
            and normalize_persian_display(u.get("name", "")).strip()
        }
        base_weight_name = ""
        if self.product_labels:
            initial_product = self.product_map.get(self.product_var.get())
            base_unit = self.catalog_service.get_unit(initial_product.get("base_unit_id")) if initial_product else None
            if base_unit:
                base_weight_name = normalize_persian_display(base_unit.get("name", ""))
                if base_weight_name:
                    self.weight_units.setdefault(base_weight_name, base_unit)
        if base_weight_name not in self.weight_units and self.weight_units:
            base_weight_name = next(iter(self.weight_units))
        self.weight_unit_var.set(base_weight_name)
        self.weight_unit_host, self.weight_unit_value_entry, self.weight_unit_pick_button = self._picker_field(
            weight_host, self.weight_unit_var, self._choose_weight_unit, button_text="انتخاب واحد وزن", width=10)
        self.weight_unit_combo = self.weight_unit_value_entry  # compatibility alias for form tests
        self.weight_unit_host.pack(side="left", fill="x", expand=True)
        self.weight_entry.pack(side="right", fill="x", expand=True)
        self.weight_hint_var = tk.StringVar(value="")
        self.weight_hint_label = tk.Label(
            weight_host, textvariable=self.weight_hint_var,
            font=(self.font_family, 7), bg=self.colors["surface"],
            fg=self.colors["muted"], anchor="e", justify="right",
        )
        self.weight_hint_label.pack(side="bottom", fill="x", padx=2, pady=(2, 0))
        self.weight_cell = self._field_cell(linebox, "وزن خالص فروخته‌شده", weight_host, 1, 0, 2)
        self.weight_entry.configure(state="disabled")
        self._set_picker_enabled(self.weight_unit_pick_button, False)

        self.package_combo = ttk.Combobox(linebox, textvariable=self.package_var, values=(),
                                          state="disabled", justify="right", font=(self.font_family, 8))
        configure_rtl_combobox(self.package_combo, self.font_family, 8, self.theme_name, self.colors)
        self.package_combo.bind("<<ComboboxSelected>>", self._on_package_selected, add="+")
        self._field_cell(linebox, "بسته‌بندی آماده (اختیاری)", self.package_combo, 2, 2, 2)
        # وزن هر ظرف و تعداد ظرف جداگانه ثبت می‌شوند؛ قیمت فقط بر وزن خالص است.
        self.tare_entry = self._entry(linebox, self.tare_var, 12)
        bind_persian_input(self.tare_entry, live=False)
        self._field_cell(linebox, "وزن هر ظرف (کیلوگرم)", self.tare_entry, 2, 0, 2)
        self.container_count_entry = self._entry(linebox, self.container_count_var, 12)
        bind_persian_input(self.container_count_entry, live=False)
        self.container_count_entry.bind("<KeyRelease>", self._mark_container_count_manual, add="+")
        self._field_cell(linebox, "تعداد ظرف", self.container_count_entry, 5, 0, 2)

        self.price_entry = self._entry(linebox, self.price_var, 12)
        bind_grouped_amount_entry(self.price_entry)
        self.price_cell = self._field_cell(
            linebox, self._price_basis_caption(), self.price_entry, 3, 2, 2)
        self.discount_entry = self._entry(linebox, self.line_discount_var, 12)
        bind_grouped_amount_entry(self.discount_entry)
        self._field_cell(linebox, "تخفیف ردیف ({})".format(CURRENCY_TITLES.get(self.currency, "")), self.discount_entry, 3, 0, 2)
        self.vat_entry = ttk.Entry(linebox, textvariable=self.vat_rate_var, width=8, state="readonly",
                                   justify="right", font=(self.font_family, 9, "bold"))
        self.vat_caption = self._field_cell(linebox, "مالیات بر ارزش افزوده", self.vat_entry, 4, 2, 2)
        self.tax_combo = ttk.Combobox(linebox, textvariable=self.tax_var, values=("مشمول", "معاف", "خارج از شمول"),
                                      state="readonly", justify="right", font=(self.font_family, 8), width=13)
        configure_rtl_combobox(self.tax_combo, self.font_family, 8, self.theme_name, self.colors)
        self.tax_caption = self._field_cell(linebox, "طبقه مالیاتی", self.tax_combo, 4, 0, 2)
        if not self.vat_enabled:
            self.vat_entry.grid_remove()
            self.vat_caption.grid_remove()
            self.tax_combo.grid_remove()
            self.tax_caption.grid_remove()

        # This is a read-only preview, not a disabled field. Use an explicit
        # readonly style with normal input contrast so the operator can see the
        # source mark (or the missing-mark status) without being able to edit it.
        cargo_mark_style = ttk.Style(self.top)
        cargo_mark_style.configure(
            "SalesCargoMarkReadonly.TEntry", font=(self.font_family, 9),
            padding=(5, 3), fieldbackground=self.colors["input"],
            foreground=self.colors["text"],
        )
        cargo_mark_style.map(
            "SalesCargoMarkReadonly.TEntry",
            fieldbackground=[("readonly", self.colors["input"]), ("disabled", self.colors["surface"])],
            foreground=[("readonly", self.colors["text"]), ("disabled", self.colors["muted"])],
        )
        self.cargo_mark_entry = self._entry(linebox, self.cargo_mark_var, 20)
        self.cargo_mark_entry.configure(style="SalesCargoMarkReadonly.TEntry", state="readonly")
        # Keep the cargo mark on its own row.  It used to share the VAT row,
        # which caused controls to overlap after the package selector changed.
        self._field_cell(linebox, "علامت بار (خودکار از محموله)", self.cargo_mark_entry, 5, 2, 2)

        self.actual_base_quantity_var = tk.StringVar(value="")
        self.actual_base_quantity_entry = self._entry(linebox, self.actual_base_quantity_var, 13)
        self.actual_base_quantity_cell = self._field_cell(
            linebox, "مقدار واقعی به واحد پایه", self.actual_base_quantity_entry, 7, 0, 2)
        self.actual_base_quantity_entry.grid_remove()
        self.actual_base_quantity_cell.grid_remove()

        # Rates belong to each invoice item, not to the invoice as a whole.
        # Both per-line entries deliberately use the same Tk character width,
        # font and Entry factory as the small default broker-rate field above;
        # they must not inherit the much wider broker-name picker width.
        if not self.proforma_mode:
            self.commission_rate_panel = tk.Frame(linebox, bg=self.colors["surface"])
            self.commission_rate_panel.grid(
                row=6, column=0, columnspan=4, sticky="ew", padx=0, pady=(5, 3),
            )
            self.commission_rate_panel.grid_columnconfigure(0, weight=1)

            # Keep both per-line percentages on one horizontal RTL row.  The
            # owner rate stays on the right, the broker rate on the left, and a
            # fixed modest spacer separates the two groups without stretching
            # either compact input to the width of its caption.
            field_row = tk.Frame(self.commission_rate_panel, bg=self.colors["surface"], height=40)
            field_row.grid(row=0, column=0, sticky="ew", padx=0, pady=3)
            field_row.grid_propagate(False)

            def build_inline_rate_group(caption_text, variable, entry_attribute,
                                        caption_attribute, suffix_attribute):
                group = tk.Frame(field_row, bg=self.colors["surface"])
                caption = tk.Label(
                    group, text=caption_text, font=(self.font_family, 9, "bold"),
                    bg=self.colors["surface"], fg=self.colors["text"],
                    anchor="e", justify="right",
                )
                # pack(side='right') preserves the visual RTL sequence:
                # caption | compact entry | percent sign.
                caption.pack(side="right", padx=(0, 5))
                entry = self._entry(group, variable, 12)
                entry.pack(side="right", pady=2, ipady=2)
                suffix = tk.Label(
                    group, text="٪", bg=self.colors["surface"],
                    fg=self.colors["text"], font=(self.font_family, 9, "bold"),
                )
                suffix.pack(side="right", padx=(4, 3))
                bind_persian_input(entry, live=False)
                setattr(self, entry_attribute, entry)
                setattr(self, caption_attribute, caption)
                setattr(self, suffix_attribute, suffix)
                return group

            owner_rate_group = build_inline_rate_group(
                "حق‌العمل", self.owner_commission_rate_var,
                "owner_commission_rate_entry", "owner_commission_rate_caption",
                "owner_commission_rate_suffix",
            )
            broker_rate_group = build_inline_rate_group(
                "واسطه‌گر", self.broker_line_rate_var,
                "broker_line_rate_entry", "broker_line_rate_caption",
                "broker_line_rate_suffix",
            )
            # Pack the owner group first so it remains at the right edge; the
            # broker group follows to its left with a deliberate 24 px gap.
            owner_rate_group.pack(side="right", anchor="e")
            tk.Frame(field_row, bg=self.colors["surface"], width=24).pack(side="right")
            broker_rate_group.pack(side="right", anchor="e")
            self.owner_commission_rate_cell = field_row
            self.broker_line_rate_cell = field_row
            self.commission_rate_field_row = field_row
        else:
            self.commission_rate_panel = None
            self.owner_commission_rate_entry = None
            self.broker_line_rate_entry = None
            self.owner_commission_rate_cell = None
            self.broker_line_rate_cell = None
            self.owner_commission_rate_caption = None
            self.broker_line_rate_caption = None
            self.owner_commission_rate_suffix = None
            self.broker_line_rate_suffix = None
            self.commission_rate_field_row = None

        # Action buttons use two distinct rows.  Never place two controls in
        # the same grid cell: doing so made Add/Edit disappear behind the
        # Allocate/Remove controls in the packaged-item layout.
        self.add_line_button = self._button(linebox, "افزودن ردیف کالا", self.add_line, primary=True)
        self.add_line_button.grid(row=8, column=2, columnspan=2, sticky="nsew", padx=4, pady=(4, 3), ipady=3)
        self.edit_line_button = self._button(linebox, "ویرایش ردیف انتخابی", self.edit_selected_line)
        self.edit_line_button.grid(row=8, column=0, columnspan=2, sticky="nsew", padx=4, pady=(4, 3), ipady=3)
        # Use the approved 0.15.49 composite RTL caption renderer for paired
        # parentheses. A one-string Tk Button previously showed the brackets
        # on the wrong edge on classic Windows Tk.
        self.allocate_stock_button = build_rtl_caption_button(
            linebox, "تخصیص بار امانی (اگه لازم شد)", self.allocate_selected_line,
            self.font_family, font_size=9, bg=SOURCE_SELECTION_BUTTON_BG,
            fg="#FFFFFF", hover_bg=SOURCE_SELECTION_BUTTON_HOVER_BG,
            active_bg=SOURCE_SELECTION_BUTTON_ACTIVE_BG,
            border=SOURCE_SELECTION_BUTTON_ACTIVE_BG, padx=12, pady=4,
        )
        self.allocate_stock_button.grid(row=9, column=0, columnspan=2, sticky="nsew", padx=4, pady=3, ipady=3)
        self.remove_line_button = self._button(linebox, "حذف ردیف انتخابی", self.remove_selected_line, danger=True)
        self.remove_line_button.grid(row=9, column=2, columnspan=2, sticky="nsew", padx=4, pady=3, ipady=3)
        allocation_note = ("موجودی خریداری‌شده فروشگاه به‌صورت خودکار از منبع خرید و تأمین‌کننده همان خرید تخصیص می‌یابد؛ "
                           "انتخاب دستی فقط برای ماندهٔ بارهای امانی لازم است. در پیش‌فاکتور، این تخصیص پیشنهادی است و موجودی را کاهش نمی‌دهد؛ "
                           "هنگام قطعی‌سازی فاکتور مانده منبع دوباره کنترل می‌شود." if self.proforma_mode else
                           "موجودی خریداری‌شدهٔ فروشگاه خودکار به تأمین‌کنندهٔ همون خرید وصل می‌شه؛ فقط اگه لازم شد، محموله‌های امانی رو دستی تخصیص بده. "
                           "موجودی پس از قطعی‌سازی کسر می‌شود.")
        tk.Label(linebox, text=allocation_note, bg=self.colors["surface"], fg=self.colors["muted"],
                 font=(self.font_family, 8), anchor="e", justify="right", wraplength=860).grid(
                     row=10, column=0, columnspan=4, sticky="ew", padx=7, pady=(2, 6))
        linebox.grid_rowconfigure(8, minsize=34, weight=0)
        linebox.grid_rowconfigure(9, minsize=34, weight=0)
        linebox.grid_rowconfigure(10, minsize=24, weight=0)

        self._build_transport_costs()

        line_table_host = tk.Frame(self.form_body, bg=self.colors["background"])
        line_table_host.pack(fill="both", expand=True, padx=10, pady=4)
        columns = ("vat", "discount", "price", "gross_weight", "container_count", "tare_weight", "net_weight", "quantity", "unit", "mark", "sources", "commission_rates", "product", "row")
        if not self.vat_enabled:
            columns = tuple(column for column in columns if column != "vat")
        style, _ = configure_kodkhoda_treeview(self.form_body, self.font_family, self.theme_name, "SalesLines")
        self.line_tree = ttk.Treeview(line_table_host, columns=columns, show="headings", style=style, height=5)
        labels = {"vat": "مالیات بر ارزش افزوده", "discount": "تخفیف", "price": "قیمت هر واحد وزن خالص",
                  "net_weight": "وزن خالص (کیلوگرم)", "tare_weight": "وزن هر ظرف (کیلوگرم)",
                  "container_count": "تعداد ظرف", "gross_weight": "وزن ناخالص (کیلوگرم)",
                  "quantity": "مقدار فروش", "unit": "واحد فروش",
                  "mark": "علامت بار", "sources": "تخصیص منابع", "commission_rates": "نرخ حق‌العمل / واسطه",
                  "product": "کالا", "row": "ردیف"}
        widths = {"vat": 105, "discount": 95, "price": 165, "net_weight": 115, "tare_weight": 115,
                  "container_count": 85, "gross_weight": 120, "quantity": 85, "unit": 85, "mark": 105, "sources": 145,
                  "commission_rates": 170, "product": 155, "row": 45}
        for col in columns:
            self.line_tree.heading(col, text=labels[col], anchor="e")
            self.line_tree.column(col, width=widths[col], minwidth=55, anchor="e", stretch=col == "product")
        configure_kodkhoda_tree_rows(self.line_tree, self.theme_name)
        self.line_tree.pack(fill="both", expand=True)
        self.line_tree.bind("<<TreeviewSelect>>", self._show_selected_line_cargo_mark, add="+")
        self.line_tree.bind("<Double-1>", lambda _event: self.edit_selected_line(), add="+")
        bottom = tk.Frame(self.form_body, bg=self.colors["background"])
        bottom.pack(fill="x", padx=10, pady=4)
        self.document_discount_var = tk.StringVar(value=str(existing.get("document_discount_minor", 0)))
        document_discount_entry = self._entry(bottom, self.document_discount_var, 15)
        bind_grouped_amount_entry(document_discount_entry)
        document_discount_entry.pack(side="right", padx=3, ipady=2)
        build_rtl_field_caption(
            bottom, "تخفیف فاکتور (بدون اعتبار باشگاه) ({})".format(CURRENCY_TITLES.get(self.currency, "")),
            self.font_family, 8, self.colors["background"], self.colors["text"], bold=True,
        ).pack(side="right", padx=(9, 2))
        tk.Label(bottom, text="تمام مبالغ به {} و با ارقام فارسی نمایش داده می‌شوند.".format(CURRENCY_TITLES.get(self.currency, "")),
                 bg=self.colors["background"], fg=self.colors["muted"], font=(self.font_family, 8), anchor="e", justify="right").pack(side="left", padx=4)

        existing_club_discount = max(0, int(existing.get("customer_club_discount_minor") or 0))
        self.club_discount_enabled_var = tk.BooleanVar(master=self.top, value=bool(existing_club_discount))
        self.club_discount_amount_var = tk.StringVar(
            master=self.top, value=str(existing_club_discount) if existing_club_discount else "",
        )
        self.club_discount_balance_var = tk.StringVar(master=self.top, value="اعتبار تخفیف قابل استفاده:")
        self.club_discount_balance_amount_var = tk.StringVar(master=self.top, value="—")
        self.club_discount_balance_currency_var = tk.StringVar(master=self.top, value="")
        self.club_purchase_credit_var = tk.StringVar(
            master=self.top, value="موجودی اعتبار خرید باشگاه:",
        )
        self.club_purchase_credit_amount_var = tk.StringVar(master=self.top, value="—")
        self.club_purchase_credit_currency_var = tk.StringVar(master=self.top, value="")
        existing_club_credit = max(0, int(existing.get("customer_club_credit_minor") or 0))
        self.club_purchase_credit_enabled_var = tk.BooleanVar(master=self.top, value=bool(existing_club_credit))
        self.club_purchase_credit_use_amount_var = tk.StringVar(
            master=self.top, value=str(existing_club_credit) if existing_club_credit else "",
        )
        self.club_discount_row = None
        self.club_discount_check = None
        self.club_discount_amount_entry = None
        self.club_purchase_credit_check = None
        self.club_purchase_credit_use_amount_entry = None
        self.club_discount_status_label = None
        if not self.proforma_mode:
            panel_bg = self.colors["surface"]
            self.club_discount_row = tk.LabelFrame(
                self.form_body, text="اعتبارهای باشگاه مشتریان",
                bg=panel_bg, fg=self.colors["navy"],
                font=(self.font_family, 8, "bold"), bd=1, relief="solid",
                labelanchor="ne", padx=5, pady=3,
            )
            self.club_discount_row.pack(fill="x", padx=10, pady=(0, 5))
            # Both wallet cards share one row: discount on the right, purchase
            # credit on the left, matching the side-by-side transport-cost cards.
            self.club_discount_row.grid_columnconfigure(0, weight=1, uniform="club_wallet_cards")
            self.club_discount_row.grid_columnconfigure(1, weight=1, uniform="club_wallet_cards")
            self.club_discount_row.grid_rowconfigure(0, weight=1)

            # Distinct framed cards keep discount and purchase credit clearly
            # separated, matching the invoice's transport-cost sections.
            discount_box = tk.LabelFrame(
                self.club_discount_row, text="اعتبار تخفیف",
                bg=panel_bg, fg=self.colors["text"],
                font=(self.font_family, 8, "bold"), bd=1, relief="groove",
                labelanchor="ne", padx=4, pady=2,
            )
            discount_box.grid(row=0, column=1, sticky="nsew", padx=(4, 2), pady=(3, 4))
            self.club_discount_group = discount_box
            check_row, self.club_discount_check, _check_label = build_rtl_checkbox(
                discount_box, "استفاده از اعتبار تخفیف باشگاه",
                self.club_discount_enabled_var, self.font_family, panel_bg,
                self.colors["text"], command=self._toggle_club_discount_entry, font_size=8,
                padx=3, pady=1, wraplength=360,
            )
            self.club_discount_check_label = _check_label
            check_row.pack(fill="x", anchor="e", pady=(0, 2))
            detail = tk.Frame(discount_box, bg=panel_bg)
            detail.pack(fill="x")
            detail.grid_columnconfigure(0, weight=1)
            caption = build_rtl_field_caption(
                detail, "مبلغ استفاده", self.font_family, 8, panel_bg,
                self.colors["text"], bold=True, ensure_colon=False,
            )
            caption.grid(row=0, column=3, sticky="e", padx=(4, 2), pady=2)
            self.club_discount_amount_entry = self._entry(detail, self.club_discount_amount_var, 15)
            self.club_discount_amount_entry.grid(row=0, column=2, sticky="e", padx=3, pady=2, ipady=1)
            bind_grouped_amount_entry(self.club_discount_amount_entry)
            tk.Label(
                detail, text=CURRENCY_TITLES.get(self.currency, ""),
                bg=panel_bg, fg=self.colors["text"],
                font=(self.font_family, 8), anchor="e",
            ).grid(row=0, column=1, sticky="e", padx=(2, 8), pady=2)

            # The caption, amount, and currency are separate widgets so that
            # Persian bidi rendering always leaves the currency after the number.
            self.club_wallet_status_frame = tk.Frame(discount_box, bg=panel_bg)
            self.club_wallet_status_frame.pack(fill="x", padx=7, pady=(1, 3))
            discount_status_row = tk.Frame(self.club_wallet_status_frame, bg=panel_bg)
            discount_status_row.pack(fill="x", pady=(0, 1))
            self.club_discount_status_label = tk.Label(
                discount_status_row, textvariable=self.club_discount_balance_var,
                bg=panel_bg, fg=self.colors["muted"],
                font=(self.font_family, 8), anchor="e", justify="right", wraplength=360,
            )
            self.club_discount_status_label.pack(side="right", padx=(2, 4))
            self.club_discount_status_amount_label = tk.Label(
                discount_status_row, textvariable=self.club_discount_balance_amount_var,
                bg=panel_bg, fg=self.colors["text"],
                font=(self.font_family, 8, "bold"), anchor="e",
            )
            self.club_discount_status_amount_label.pack(side="right", padx=2)
            self.club_discount_status_currency_label = tk.Label(
                discount_status_row, textvariable=self.club_discount_balance_currency_var,
                bg=panel_bg, fg=self.colors["text"],
                font=(self.font_family, 8), anchor="e",
            )
            self.club_discount_status_currency_label.pack(side="right", padx=(2, 6))

            purchase_credit_box = tk.LabelFrame(
                self.club_discount_row, text="اعتبار خرید",
                bg=panel_bg, fg=self.colors["navy"],
                font=(self.font_family, 8, "bold"), bd=1, relief="groove",
                labelanchor="ne", padx=4, pady=2,
            )
            purchase_credit_box.grid(row=0, column=0, sticky="nsew", padx=(2, 4), pady=(3, 4))
            self.club_purchase_credit_group = purchase_credit_box
            purchase_credit_status_row = tk.Frame(purchase_credit_box, bg=panel_bg)
            purchase_credit_status_row.pack(fill="x", padx=7, pady=(1, 0))
            self.club_purchase_credit_status_label = tk.Label(
                purchase_credit_status_row, textvariable=self.club_purchase_credit_var,
                bg=panel_bg, fg=self.colors["navy"],
                font=(self.font_family, 8), anchor="e", justify="right", wraplength=360,
            )
            self.club_purchase_credit_status_label.pack(side="right", padx=(2, 4))
            self.club_purchase_credit_amount_label = tk.Label(
                purchase_credit_status_row, textvariable=self.club_purchase_credit_amount_var,
                bg=panel_bg, fg=self.colors["navy"],
                font=(self.font_family, 8, "bold"), anchor="e",
            )
            self.club_purchase_credit_amount_label.pack(side="right", padx=2)
            self.club_purchase_credit_currency_label = tk.Label(
                purchase_credit_status_row, textvariable=self.club_purchase_credit_currency_var,
                bg=panel_bg, fg=self.colors["navy"],
                font=(self.font_family, 8), anchor="e",
            )
            self.club_purchase_credit_currency_label.pack(side="right", padx=(2, 6))
            self.club_purchase_credit_hint_label = tk.Label(
                purchase_credit_box,
                text="اعتبار خرید از مبلغ فاکتور کم نمی‌شود؛ به‌عنوان روش تسویه ثبت می‌شود.",
                bg=panel_bg, fg=self.colors["muted"],
                font=(self.font_family, 8), anchor="e", justify="right", wraplength=360,
            )
            self.club_purchase_credit_hint_label.pack(fill="x", padx=7, pady=(0, 2))

            purchase_use_row = tk.Frame(purchase_credit_box, bg=panel_bg)
            purchase_use_row.pack(fill="x", padx=7, pady=(1, 3))
            credit_check_row, self.club_purchase_credit_check, _credit_check_label = build_rtl_checkbox(
                purchase_use_row, "تسویه بخشی از فاکتور با اعتبار خرید باشگاه",
                self.club_purchase_credit_enabled_var, self.font_family, panel_bg,
                self.colors["text"], command=self._toggle_club_purchase_credit_entry,
                font_size=8, padx=3, pady=1, wraplength=360,
            )
            self.club_purchase_credit_check_label = _credit_check_label
            credit_check_row.pack(fill="x", anchor="e", pady=(0, 2))
            credit_amount_row = tk.Frame(purchase_use_row, bg=panel_bg)
            credit_amount_row.pack(fill="x")
            credit_amount_row.grid_columnconfigure(0, weight=1)
            credit_caption = build_rtl_field_caption(
                credit_amount_row, "مبلغ اعتبار خرید", self.font_family, 8,
                panel_bg, self.colors["text"], bold=True, ensure_colon=False,
            )
            credit_caption.grid(row=0, column=3, sticky="e", padx=(4, 2), pady=2)
            self.club_purchase_credit_use_amount_entry = self._entry(
                credit_amount_row, self.club_purchase_credit_use_amount_var, 15,
            )
            self.club_purchase_credit_use_amount_entry.grid(row=0, column=2, sticky="e", padx=3, pady=2, ipady=1)
            bind_grouped_amount_entry(self.club_purchase_credit_use_amount_entry)
            self.club_purchase_credit_use_currency_label = tk.Label(
                credit_amount_row, text=CURRENCY_TITLES.get(self.currency, ""),
                bg=panel_bg, fg=self.colors["text"],
                font=(self.font_family, 8), anchor="e",
            )
            self.club_purchase_credit_use_currency_label.grid(row=0, column=1, sticky="e", padx=(2, 8), pady=2)

            self.customer_var.trace_add("write", self._on_sales_customer_changed_for_club_wallet)
            if self.confirmed_edit:
                self.club_discount_check.configure(state="disabled")
                self.club_discount_amount_entry.configure(state="disabled")
                self.club_purchase_credit_check.configure(state="disabled")
                self.club_purchase_credit_use_amount_entry.configure(state="disabled")
            self._refresh_club_discount_wallet()
            self._toggle_club_discount_entry()
            self._toggle_club_purchase_credit_entry()

        if self.product_labels:
            self._on_product_changed()
        bind_mousewheel_scrolling(self.line_tree, self.form_body)
        bind_mousewheel_scrolling(self.form_canvas, self.form_body)
        if not self.existing_invoice:
            self._refresh_reserved_number_for_date()

    def _build_transport_costs(self):
        self.transport_vars = {}
        section = tk.LabelFrame(self.form_body, text="هزینه‌های حمل دو مسیر", bg=self.colors["surface"],
                                fg=self.colors["navy"], font=(self.font_family, 8, "bold"),
                                bd=1, relief="solid", labelanchor="ne")
        section.pack(fill="x", padx=10, pady=3)
        section.grid_columnconfigure(0, weight=1)
        section.grid_columnconfigure(1, weight=1)
        # In RTL layout, route one is placed in the right panel and route two
        # in the left panel. Keep the logical leg codes unchanged in storage.
        routes = (("to_depot", "مسیر اول: محل فروش تا باربری"),
                  ("depot_to_warehouse", "مسیر دوم: باربری تا انبار"))
        for route_index, (code, title) in enumerate(routes):
            column = 1 - route_index
            box = tk.LabelFrame(section, text=title, bg=self.colors["surface"], fg=self.colors["text"],
                                font=(self.font_family, 8, "bold"), bd=1, relief="groove", labelanchor="ne")
            box.grid(row=0, column=column, sticky="nsew", padx=3, pady=3)
            box.grid_columnconfigure(0, weight=1)
            box.grid_columnconfigure(2, weight=1)
            fields = {
                "mode": tk.StringVar(master=box, value="مبلغ ثابت"),
                "value": tk.StringVar(master=box, value="۰"),
                "basis": tk.StringVar(master=box, value="۰"),
                "payer": tk.StringVar(master=box, value="فروشگاه"),
                "bearer": tk.StringVar(master=box, value="فروشگاه"),
                "allocation": tk.StringVar(master=box, value="درصد"),
                "customer_share": tk.StringVar(master=box, value="۰"),
                "shop_share": tk.StringVar(master=box, value="۱۰۰"),
                "share_touched": False,
            }
            build_rtl_field_caption(box, "روش محاسبه", self.font_family, 7,
                                    self.colors["surface"], self.colors["text"]).grid(
                row=0, column=3, sticky="e", padx=3, pady=2)
            mode = ttk.Combobox(box, textvariable=fields["mode"], values=("مبلغ ثابت", "درصد"), state="readonly",
                                justify="right", width=10, font=(self.font_family, 8))
            mode.grid(row=0, column=2, sticky="ew", padx=2, pady=2)
            configure_rtl_combobox(mode, self.font_family, 8, self.theme_name, self.colors)
            value_label = build_rtl_field_caption(box, "مبلغ حمل", self.font_family, 7,
                                                  self.colors["surface"], self.colors["text"])
            value_label.grid(row=0, column=1, sticky="e", padx=3, pady=2)
            value = self._entry(box, fields["value"], 12)
            value.grid(row=0, column=0, sticky="ew", padx=2, pady=2)
            bind_grouped_amount_entry(value, should_format=lambda f=fields: f["mode"].get() == "مبلغ ثابت")
            basis_label = build_rtl_field_caption(box, "مبلغ مبنا", self.font_family, 7,
                                                  self.colors["surface"], self.colors["text"], bold=False)
            basis_label.grid(row=1, column=3, sticky="e", padx=3, pady=2)
            basis = self._entry(box, fields["basis"], 12)
            basis.grid(row=1, column=2, sticky="ew", padx=2, pady=2)
            bind_grouped_amount_entry(basis)
            build_rtl_field_caption(box, "پرداخت اولیه", self.font_family, 7,
                                    self.colors["surface"], self.colors["text"], bold=False).grid(
                row=1, column=1, sticky="e", padx=3, pady=2)
            payer = ttk.Combobox(box, textvariable=fields["payer"], values=("فروشگاه", "مشتری"), state="readonly",
                                 justify="right", width=12, font=(self.font_family, 8))
            payer.grid(row=1, column=0, sticky="ew", padx=2, pady=2)
            configure_rtl_combobox(payer, self.font_family, 8, self.theme_name, self.colors)
            build_rtl_field_caption(box, "مسئول نهایی هزینه", self.font_family, 7,
                                    self.colors["surface"], self.colors["text"]).grid(
                row=2, column=3, sticky="e", padx=3, pady=2)
            bearer = ttk.Combobox(box, textvariable=fields["bearer"], values=("فروشگاه", "مشتری", "مشترک"),
                                  state="readonly", justify="right", width=12, font=(self.font_family, 8))
            bearer.grid(row=2, column=2, sticky="ew", padx=2, pady=2)
            configure_rtl_combobox(bearer, self.font_family, 8, self.theme_name, self.colors)
            build_rtl_field_caption(box, "روش تقسیم", self.font_family, 7,
                                    self.colors["surface"], self.colors["text"], bold=False).grid(
                row=2, column=1, sticky="e", padx=3, pady=2)
            allocation = ttk.Combobox(box, textvariable=fields["allocation"], values=("درصد", "مبلغ ثابت"),
                                      state="readonly", justify="right", width=10, font=(self.font_family, 8))
            allocation.grid(row=2, column=0, sticky="ew", padx=2, pady=2)
            configure_rtl_combobox(allocation, self.font_family, 8, self.theme_name, self.colors)
            shared = tk.Frame(box, bg=self.colors["accent_soft"], highlightbackground=self.colors["border"], highlightthickness=1)
            shared.grid(row=3, column=0, columnspan=4, sticky="ew", padx=2, pady=2)
            shared.grid_columnconfigure(0, weight=1); shared.grid_columnconfigure(2, weight=1)
            customer_label = build_rtl_field_caption(shared, "سهم مشتری (٪)", self.font_family, 7,
                                                      self.colors["accent_soft"], self.colors["text"], bold=False)
            customer_label.grid(row=0, column=3, padx=2, pady=2)
            customer_entry = self._entry(shared, fields["customer_share"], 8)
            customer_entry.grid(row=0, column=2, sticky="ew", padx=2, pady=2)
            bind_grouped_amount_entry(customer_entry, should_format=lambda f=fields: f["allocation"].get() == "مبلغ ثابت")
            shop_label = build_rtl_field_caption(shared, "سهم فروشگاه (٪)", self.font_family, 7,
                                                  self.colors["accent_soft"], self.colors["text"], bold=False)
            shop_label.grid(row=0, column=1, padx=2, pady=2)
            shop_entry = self._entry(shared, fields["shop_share"], 8)
            shop_entry.grid(row=0, column=0, sticky="ew", padx=2, pady=2)
            bind_grouped_amount_entry(shop_entry, should_format=lambda f=fields: f["allocation"].get() == "مبلغ ثابت")
            fields.update({"box": box, "value_label": value_label, "basis": fields["basis"],
                           "basis_widget": basis, "basis_label": basis_label, "shared": shared,
                           "customer_label": customer_label, "shop_label": shop_label,
                           "mode_widget": mode, "bearer_widget": bearer, "allocation_widget": allocation})
            mode.bind("<<ComboboxSelected>>", lambda _e, c=code: self._refresh_transport_leg(c), add="+")
            bearer.bind("<<ComboboxSelected>>", lambda _e, c=code: self._on_transport_bearer_changed(c), add="+")
            allocation.bind("<<ComboboxSelected>>", lambda _e, c=code: self._refresh_transport_leg(c), add="+")
            self.transport_vars[code] = fields
            self._refresh_transport_leg(code)

    def _refresh_transport_leg(self, code):
        fields = self.transport_vars.get(code)
        if not fields:
            return
        if fields["mode"].get() == "درصد":
            fields["value_label"].set_text("نرخ هزینه (٪)")
            fields["basis_widget"].grid()
            fields["basis_label"].grid()
        else:
            fields["value_label"].set_text("مبلغ حمل")
            fields["basis_widget"].grid_remove()
            fields["basis_label"].grid_remove()
        if fields["bearer"].get() == "مشترک":
            fields["shared"].grid()
        else:
            fields["shared"].grid_remove()
        suffix = "مبلغ" if fields["allocation"].get() == "مبلغ ثابت" else "(٪)"
        fields["customer_label"].set_text("سهم مشتری {}".format(suffix))
        fields["shop_label"].set_text("سهم فروشگاه {}".format(suffix))

    def _on_transport_bearer_changed(self, code):
        fields = self.transport_vars.get(code)
        if fields and fields["bearer"].get() == "مشترک" and not fields.get("share_touched"):
            fields["customer_share"].set("")
            fields["shop_share"].set("")
            fields["share_touched"] = True
        self._refresh_transport_leg(code)

    def _transport_payload(self):
        result = {}
        for code, fields in self.transport_vars.items():
            result[code] = {
                "calculation_mode": fields["mode"].get(), "input_value": fields["value"].get(),
                "calculation_basis": fields["basis"].get(), "actual_payer_type": fields["payer"].get(),
                "bearer_mode": fields["bearer"].get(), "allocation_mode": fields["allocation"].get(),
                "customer_share_percent": fields["customer_share"].get(),
                "shop_share_percent": fields["shop_share"].get(),
                "customer_share_amount": fields["customer_share"].get(),
                "shop_share_amount": fields["shop_share"].get(),
            }
        return result

    def _refresh_package_choices(self, product):
        packages = [dict(item) for item in (product or {}).get("packages", ())
                    if item.get("flow_type") == "فروش" and item.get("is_active", 1)]
        self.package_map = {str(item.get("package_name") or ""): item for item in packages
                            if str(item.get("package_name") or "").strip()}
        labels = list(self.package_map.keys())
        self.package_combo.configure(values=labels, state="readonly" if labels else "disabled")
        self.package_var.set("")
        self.selected_package = None
        self._set_picker_enabled(self.unit_pick_button, bool(getattr(self, "unit_options", {})))

    def _mark_container_count_manual(self, _event=None):
        self._container_count_manually_set = True

    def _sync_container_count_from_quantity(self, _event=None):
        """Default package containers to package quantity until user overrides it."""
        if getattr(self, "_container_count_manually_set", False) or not getattr(self, "selected_package", None):
            return
        try:
            raw = to_standard_decimal_text(self.quantity_var.get())
            value = Decimal(raw) if raw else Decimal("0")
            if value > 0 and value == value.to_integral_value():
                self.container_count_var.set(to_persian_digits(format(value, "f")))
        except (InvalidOperation, TypeError, ValueError):
            return

    def _on_package_selected(self, _event=None):
        package = self.package_map.get(self.package_var.get())
        self.selected_package = dict(package) if package else None
        if self.selected_package:
            count_unit = self.catalog_service.get_unit(self.selected_package.get("count_unit_id")) or {}
            label = normalize_persian_display(count_unit.get("name", "بسته"))
            # The package count unit belongs to the packaging definition; it
            # does not have to be configured as a separate product unit. Always
            # display it, while the package-aware line builder resolves stock
            # quantity from the package snapshot rather than this selector.
            self.unit_var.set(label)
            self.unit_value_entry.configure(state="normal")
            self.unit_value_entry.delete(0, "end")
            self.unit_value_entry.insert(0, label)
            self.unit_value_entry.configure(state="readonly")
            self._set_picker_enabled(self.unit_pick_button, False)
            self._sync_container_count_from_quantity()
        else:
            self._set_picker_enabled(self.unit_pick_button, bool(getattr(self, "unit_options", {})))
        self._refresh_weight_controls()
        self._update_price_basis_caption()

    def _refresh_product_base_weight_from_package(self):
        package = getattr(self, "selected_package", None)
        if not package:
            return False
        base_unit = getattr(self, "current_base_unit", {}) or {}
        content_unit = self.catalog_service.get_unit(package.get("content_unit_id")) or {}
        if base_unit.get("dimension") == "وزن" and content_unit.get("dimension") == "وزن":
            self.weight_cell.set_text("وزن کل بسته‌ها (محاسبه خودکار)")
            qty_text = to_standard_decimal_text(self.quantity_var.get())
            try:
                content_total = Decimal(qty_text or "0") * Decimal(str(package.get("content_quantity") or "0"))
            except (InvalidOperation, TypeError, ValueError):
                content_total = Decimal("0")
            current_name = normalize_persian_display(self.weight_unit_var.get()).strip()
            selected_unit = self.weight_units.get(current_name) if isinstance(getattr(self, "weight_units", None), dict) else None
            if not selected_unit or selected_unit.get("dimension") != "وزن" or not getattr(self, "_weight_unit_user_selected", False):
                selected_unit = preferred_weight_pricing_unit(
                    list(getattr(self, "weight_units", {}).values()), base_unit,
                ) or content_unit
            try:
                total = convert_weight_quantity(content_total, content_unit, selected_unit)
            except (ValueError, InvalidOperation, TypeError):
                total = content_total
                selected_unit = content_unit
            name = normalize_persian_display(selected_unit.get("name", "") or content_unit.get("name", ""))
            self.weight_unit_var.set(name)
            self.weight_unit_value_entry.configure(state="normal")
            self.weight_unit_value_entry.delete(0, "end")
            self.weight_unit_value_entry.insert(0, name)
            self.weight_unit_value_entry.configure(state="readonly")
            self.base_quantity_var.set(to_persian_digits(format(total.normalize(), "f")) if total > 0 else "")
            self.weight_entry.configure(state="disabled")
            self._set_picker_enabled(self.weight_unit_pick_button, False)
            self.weight_hint_var.set("وزن از تعداد بسته و وزن تعریف‌شدهٔ هر بسته محاسبه می‌شود.")
        else:
            self.weight_cell.set_text("وزن خالص فروخته‌شده (برای این بسته لازم نیست)")
            self.base_quantity_var.set("")
            self.weight_entry.configure(state="disabled")
            self.weight_unit_value_entry.configure(state="disabled")
            self._set_picker_enabled(self.weight_unit_pick_button, False)
            self.weight_hint_var.set("مقدار خروج از انبار از تعداد بسته و محتوای تعریف‌شده محاسبه می‌شود.")
        return True

    def _on_product_changed(self, _event=None):
        # A manually selected catalog product has no known stock-source mark yet.
        # Clear the prior preview so a previous product's mark cannot leak forward.
        if hasattr(self, "cargo_mark_var"):
            self.cargo_mark_var.set("")
        product = self.product_map.get(self.product_var.get())
        if not product:
            self.unit_options = {}
            self.unit_var.set("")
            self.unit_combo.configure(state="normal")
            self.unit_combo.delete(0, "end")
            self.unit_combo.configure(state="readonly")
            self._set_picker_enabled(self.unit_pick_button, False)
            self.current_base_unit = {}
            self._refresh_package_choices({})
            self._refresh_weight_controls()
            return
        # Load the full product record so sales-unit flags and conversion
        # metadata are current, rather than relying on a partial list row.
        get_product = getattr(self.catalog_service, "get_product", None)
        full_product = (get_product(product.get("id")) if callable(get_product) else None) or product
        self.product_unit_conversion_map = {
            str(option.get("unit_id") or option.get("id") or ""): dict(option)
            for option in full_product.get("units", ())
            if option.get("is_active", 1)
        }
        # Any active packaging/quantity unit may be used on a document. The
        # package quantity does not determine the measured weight.
        all_units = getattr(self.catalog_service, "list_units", lambda **_kw: [])(active_only=True)
        configured = {str(u.get("unit_id")): dict(u) for u in full_product.get("units", ())
                      if u.get("is_active", 1)}
        options = []
        for unit_record in all_units:
            unit_id = str(unit_record.get("id") or "")
            option = dict(configured.get(unit_id) or {})
            option.update({
                "unit_id": unit_id, "unit_name": unit_record.get("name", "واحد"),
                "unit_symbol": unit_record.get("symbol", ""),
                "dimension": unit_record.get("dimension", ""), "is_active": 1,
            })
            if unit_id == str(full_product.get("base_unit_id")):
                option.update({"conversion_mode": "ثابت", "factor_to_base": "1"})
            elif not option.get("conversion_mode"):
                option.update({"conversion_mode": "متغیر", "factor_to_base": None})
            options.append(option)
        self.unit_options = {u.get("unit_name", "واحد"): u for u in options}
        base_unit = self.catalog_service.get_unit(full_product.get("base_unit_id")) or {}
        selected_unit = base_unit.get("name") if base_unit.get("name") in self.unit_options else next(iter(self.unit_options), "")
        self.unit_var.set(selected_unit)
        self.unit_combo.configure(state="normal")
        self.unit_combo.delete(0, "end")
        self.unit_combo.insert(0, selected_unit)
        self.unit_combo.configure(state="readonly")
        self._set_picker_enabled(self.unit_pick_button, bool(self.unit_options))
        self.current_base_unit = base_unit
        # Keep the selected product record complete for subsequent stock/price logic.
        self.product_map[self.product_var.get()] = full_product
        self._refresh_package_choices(full_product)
        self._refresh_weight_controls()
        # Owner commission is relevant only for consignment-origin stock.
        # The broker field remains enabled for both consignment and purchased stock.
        source_type = str(getattr(self, "preferred_source_types", {}).get(str(full_product.get("id")), "") or "")
        if source_type:
            # Before a concrete lot is resolved, allow the field provisionally for
            # consignment stock. The resolved contract is authoritative afterwards.
            self._set_owner_commission_enabled(source_type == "امانی", clear_when_disabled=True)
        elif self.editing_line_index is not None and 0 <= self.editing_line_index < len(getattr(self, "lines", ())):
            line = self.lines[self.editing_line_index]
            allocations = list(line.get("allocations") or ())
            if allocations:
                allow_override = _owner_commission_override_allowed(allocations)
                self._set_owner_commission_enabled(allow_override, clear_when_disabled=not allow_override)
        else:
            # Catalog-only selection has no source yet; defer final decision until
            # stock allocations are resolved while adding the line.
            self._set_owner_commission_enabled(True, clear_when_disabled=False)

    def _set_owner_commission_enabled(self, enabled, clear_when_disabled=False):
        """Enable the owner-rate override only for consignment-origin stock."""
        entry = getattr(self, "owner_commission_rate_entry", None)
        caption = getattr(self, "owner_commission_rate_caption", None)
        state = "normal" if enabled else "disabled"
        if entry is not None:
            try:
                entry.configure(state=state)
            except Exception:
                pass
        if caption is not None:
            try:
                caption.configure(fg=self.colors["text"] if enabled else self.colors["muted"])
            except Exception:
                pass
        if not enabled and clear_when_disabled and hasattr(self, "owner_commission_rate_var"):
            self.owner_commission_rate_var.set("")

    def _filter_unit_values(self, _event=None):
        """Compatibility hook: units are selected from the shared searchable dialog."""
        return None

    @staticmethod
    def _weight_factor_to_kg(unit):
        if not unit or unit.get("dimension") != "وزن":
            return None
        # Prefer canonical factors for standard units, consistent with the sales
        # service. A stale stored factor must not make kg/gram pricing differ by 1000x.
        name = normalize_persian_display(unit.get("name", "")).replace(" ", "").replace("‌", "")
        symbol = normalize_persian_display(unit.get("symbol", "")).replace(" ", "").replace("‌", "").lower()
        if name == "گرم" or symbol in ("گرم", "g"):
            return Decimal("0.001")
        if name in ("کیلوگرم", "کیلو") or symbol in ("کیلو", "kg"):
            return Decimal("1")
        if name == "تن" or symbol in ("تن", "t"):
            return Decimal("1000")
        if name in ("میلیگرم", "میلی‌گرم") or symbol in ("mg", "میلیگرم", "میلی‌گرم"):
            return Decimal("0.000001")
        configured = unit.get("weight_to_kg_factor")
        if configured not in (None, ""):
            try:
                factor = Decimal(to_standard_decimal_text(configured))
                return factor if factor > 0 else None
            except (InvalidOperation, TypeError, ValueError):
                return None
        return None

    def _measure_unit_factor_to_base(self, measure_unit):
        """Return the selected measurement unit's factor to this product base.

        Known mass units can be converted through kilograms.  Other dimensions
        are accepted only when the selected unit has an explicit fixed
        conversion in this product's own unit table.  This prevents guessing
        that, for example, one carton or one liter equals an arbitrary weight.
        """
        if not measure_unit:
            return None
        base_unit = getattr(self, "current_base_unit", {}) or {}
        unit_id = str(measure_unit.get("id") or measure_unit.get("unit_id") or "")
        base_id = str(base_unit.get("id") or base_unit.get("unit_id") or "")
        if unit_id and base_id and unit_id == base_id:
            return Decimal("1")

        if measure_unit.get("dimension") == "وزن" and base_unit.get("dimension") == "وزن":
            measure_factor = self._weight_factor_to_kg(measure_unit)
            base_factor = self._weight_factor_to_kg(base_unit)
            if measure_factor is not None and base_factor is not None and base_factor > 0:
                return measure_factor / base_factor

        option = getattr(self, "product_unit_conversion_map", {}).get(unit_id)
        if option and option.get("conversion_mode") == "ثابت":
            try:
                factor = Decimal(str(option.get("factor_to_base") or ""))
            except (InvalidOperation, TypeError, ValueError):
                return None
            return factor if factor > 0 else None
        return None

    def _refresh_weight_controls(self):
        unit = self.unit_options.get(self.unit_var.get()) if hasattr(self, "unit_options") else None
        base_unit = getattr(self, "current_base_unit", {}) or {}
        actual_cell = getattr(self, "actual_base_quantity_cell", None)
        actual_entry = getattr(self, "actual_base_quantity_entry", None)
        if not self.product_var.get():
            self.weight_entry.configure(state="disabled")
            self.weight_unit_value_entry.configure(state="disabled")
            self._set_picker_enabled(self.weight_unit_pick_button, False)
            self.weight_cell.set_text("وزن خالص فروخته‌شده")
            self.weight_hint_var.set("")
            self.base_quantity_var.set("")
            self.variable_non_weight_base = False
            if actual_cell is not None and actual_entry is not None:
                actual_cell.grid_remove()
                actual_entry.grid_remove()
                self.actual_base_quantity_var.set("")
            self._update_price_basis_caption()
            return

        variable_non_weight_base = bool(
            not getattr(self, "selected_package", None)
            and unit
            and str(unit.get("unit_id") or "") != str(getattr(self, "product_map", {}).get(self.product_var.get(), {}).get("base_unit_id") or "")
            and unit.get("conversion_mode") == "متغیر"
            and base_unit.get("dimension") != "وزن"
        )
        self.variable_non_weight_base = variable_non_weight_base
        if variable_non_weight_base and actual_cell is not None and actual_entry is not None:
            base_name = normalize_persian_display(base_unit.get("name", "واحد پایه"))
            actual_cell.set_text("مقدار واقعی به {}".format(base_name))
            actual_cell.grid()
            actual_entry.grid()
        elif actual_cell is not None and actual_entry is not None:
            actual_cell.grid_remove()
            actual_entry.grid_remove()
            self.actual_base_quantity_var.set("")

        self.weight_cell.set_text("وزن خالص فروخته‌شده")
        # Actual weight remains an independent measurement used by price and
        # shipping calculations, even when stock quantity uses another base unit.
        list_units = getattr(self.catalog_service, "list_units", None)
        choices = [dict(item) for item in (list_units(active_only=True) if callable(list_units) else [])
                   if item.get("is_active", 1) and item.get("name") and item.get("dimension") == "وزن"]
        if base_unit and base_unit.get("dimension") == "وزن" and all(
                str(item.get("id")) != str(base_unit.get("id")) for item in choices):
            choices.append(dict(base_unit))
        self.weight_units = {
            normalize_persian_display(item.get("name", "")): item
            for item in choices if normalize_persian_display(item.get("name", "")).strip()
        }
        if self._refresh_product_base_weight_from_package():
            self._update_price_basis_caption()
            return
        selected_name = normalize_persian_display(self.weight_unit_var.get()).strip()
        if selected_name not in self.weight_units or not getattr(self, "_weight_unit_user_selected", False):
            preferred = preferred_weight_pricing_unit(choices, base_unit)
            if preferred:
                selected_name = normalize_persian_display(preferred.get("name", "")).strip()
            else:
                base_name = normalize_persian_display(base_unit.get("name", "")).strip()
                selected_name = base_name if base_name in self.weight_units else next(iter(self.weight_units), "")
        self.weight_unit_var.set(selected_name)
        self.weight_unit_value_entry.configure(state="normal")
        self.weight_unit_value_entry.delete(0, "end")
        self.weight_unit_value_entry.insert(0, selected_name)
        self.weight_unit_value_entry.configure(state="readonly" if self.weight_units else "disabled")
        self._set_picker_enabled(self.weight_unit_pick_button, bool(self.weight_units))
        self.weight_entry.configure(state="normal")
        self.weight_hint_var.set("وزن واقعی را مستقل از تعداد و نوع بسته‌بندی وارد کنید.")
        self._update_price_basis_caption()

    def _refresh_reserved_number_for_date(self, _event=None):
        """Refresh new-document number after the date or party changes."""
        if self.existing_invoice:
            return
        try:
            gregorian_date = date.fromisoformat(_jalali_to_gregorian_text(self.date_var.get()))
            party = self.customer_map.get(self.customer_var.get()) or {}
            if party and not str(party.get("custom_code") or "").strip():
                ensure_code = getattr(self.party_service, "ensure_custom_code", None)
                if callable(ensure_code):
                    party["custom_code"] = ensure_code(party.get("id"), actor_user_id=self.actor_user_id)
            party_code = normalize_party_code(party.get("custom_code") or "")
            if not document_number_matches(
                    self.reserved_document_no, self.document_type,
                    on_date=gregorian_date, party_code=party_code):
                self.reserved_document_no = next_number_for_party(
                    self.service.numbering_service, self.document_type,
                    party_code=party_code, on_date=gregorian_date,
                )
                self.document_no_var.set(to_persian_digits(self.reserved_document_no))
        except Exception:
            # Keep the current number visible while the date is being edited;
            # submit() validates the date and retries before persistence.
            return

    def add_line(self):
        try:
            product = self.product_map.get(self.product_var.get())
            if not product:
                raise ValueError("کالا را انتخاب کنید.")
            package = getattr(self, "selected_package", None)
            unit = self.unit_options.get(self.unit_var.get()) if hasattr(self, "unit_options") else None
            if package:
                count_unit = self.catalog_service.get_unit(package.get("count_unit_id")) or {}
                unit = {"unit_id": package.get("count_unit_id"), "unit_name": count_unit.get("name", "بسته"),
                        "conversion_mode": "ثابت", "factor_to_base": package.get("content_base_quantity")}
            if not unit:
                raise ValueError("واحد فروش یا بسته‌بندی را انتخاب کنید.")
            quantity = Decimal(to_standard_digits(self.quantity_var.get()).replace("٬", "").replace(",", ""))
            if quantity <= 0:
                raise ValueError("مقدار فروش باید بیشتر از صفر باشد.")
            base_unit = getattr(self, "current_base_unit", {}) or {}
            if package:
                content_unit = self.catalog_service.get_unit(package.get("content_unit_id")) or {}
                package_base_qty = Decimal(str(package.get("content_base_quantity") or "0"))
                if package_base_qty <= 0:
                    raise ValueError("ضریب تبدیل بسته‌بندی به واحد پایه معتبر نیست.")
                base_qty = quantity * package_base_qty
                if base_unit.get("dimension") == "وزن" and content_unit.get("dimension") == "وزن":
                    content_total = quantity * Decimal(str(package.get("content_quantity") or "0"))
                    selected_weight_unit = self.weight_units.get(self.weight_unit_var.get())
                    if not selected_weight_unit or selected_weight_unit.get("dimension") != "وزن":
                        selected_weight_unit = preferred_weight_pricing_unit(
                            list(self.weight_units.values()), base_unit,
                        ) or content_unit
                    # Price and amount share the exact unit shown in the UI.
                    # Example: 1 package x 1000 grams is priced as 1 kilogram
                    # when the selected commercial basis is kg, not as 1000 kg.
                    weight_value = convert_weight_quantity(content_total, content_unit, selected_weight_unit)
                    price_basis_mode = "وزن"
                    pricing_quantity = str(weight_value)
                    pricing_unit_code = selected_weight_unit.get("name") or content_unit.get("name") or package.get("content_unit_name") or "واحد وزن"
                else:
                    weight_value = None
                    selected_weight_unit = None
                    price_basis_mode = "بسته‌بندی"
                    pricing_quantity = str(quantity)
                    pricing_unit_code = package.get("package_name", "بسته")
            else:
                weight_raw = to_standard_decimal_text(self.base_quantity_var.get())
                if not weight_raw:
                    raise ValueError("وزن واقعی کالا را وارد کنید.")
                weight_value = Decimal(weight_raw)
                if weight_value <= 0:
                    raise ValueError("وزن واقعی کالا باید بیشتر از صفر باشد.")
                selected_weight_unit = self.weight_units.get(self.weight_unit_var.get())
                if not selected_weight_unit or selected_weight_unit.get("dimension") != "وزن":
                    raise ValueError("واحد وزن را از واحدهای گروه وزن انتخاب کنید.")
                if base_unit.get("dimension") == "وزن":
                    weight_factor = self._weight_factor_to_kg(selected_weight_unit)
                    base_factor = self._weight_factor_to_kg(base_unit)
                    if weight_factor is None or base_factor is None or base_factor <= 0:
                        raise ValueError("برای این واحد سفارشی، ضریب تبدیل به کیلوگرم را در مدیریت واحدها تعریف کنید.")
                    base_qty = weight_value * weight_factor / base_factor
                elif str(unit.get("unit_id")) == str(product.get("base_unit_id")):
                    base_qty = quantity
                elif unit.get("conversion_mode") == "ثابت" and unit.get("factor_to_base") not in (None, ""):
                    base_qty = quantity * Decimal(str(unit.get("factor_to_base")))
                elif (unit.get("conversion_mode") == "متغیر"
                      and base_unit.get("dimension") != "وزن"):
                    actual_base_raw = to_standard_decimal_text(self.actual_base_quantity_var.get())
                    if not actual_base_raw:
                        raise ValueError("مقدار واقعی را به واحد پایهٔ کالا وارد کنید.")
                    actual_base = Decimal(actual_base_raw)
                    if actual_base <= 0:
                        raise ValueError("مقدار واقعی به واحد پایه باید بیشتر از صفر باشد.")
                    base_qty = actual_base
                else:
                    base_qty = Decimal("0")
                price_basis_mode = "وزن"
                pricing_quantity = str(weight_value)
                pricing_unit_code = self.weight_unit_var.get()
            price = _parse_display_amount(self.price_var.get(), "قیمت واحد")
            discount = _parse_display_amount(self.line_discount_var.get(), "تخفیف ردیف")
            vat = to_standard_digits(self.vat_rate_var.get()).replace("٪", "").replace("٬", "").strip() or "0"
            if Decimal(vat) < 0:
                raise ValueError("نرخ مالیات نمی‌تواند منفی باشد.")
            tax_map = {"مشمول": "taxable", "معاف": "exempt", "خارج از شمول": "out_of_scope"}
            sales_weight_value = str(weight_value) if weight_value is not None else ""
            sale_weight_unit_id = str(selected_weight_unit.get("id") or "") if selected_weight_unit else ""
            existing_allocations = []
            if self.editing_line_index is not None and 0 <= self.editing_line_index < len(self.lines):
                existing_allocations = list(self.lines[self.editing_line_index].get("allocations") or [])
            container_count_raw = to_standard_decimal_text(self.container_count_var.get())
            if not container_count_raw:
                raise ValueError("تعداد ظرف را وارد کنید.")
            container_count_value = Decimal(container_count_raw)
            if container_count_value <= 0 or container_count_value != container_count_value.to_integral_value():
                raise ValueError("تعداد ظرف باید عدد صحیح و حداقل یک باشد.")
            owner_rate_raw = to_standard_digits(str(getattr(self, "owner_commission_rate_var", tk.StringVar(value="")).get() or "")).strip()
            broker_line_raw = to_standard_digits(str(getattr(self, "broker_line_rate_var", tk.StringVar(value="")).get() or "")).strip()
            for raw_rate, label in ((owner_rate_raw, "حق‌العمل همین کالا"), (broker_line_raw, "پورسانت واسطه همین کالا")):
                if raw_rate:
                    try:
                        rate_value = Decimal(raw_rate)
                    except Exception:
                        raise ValueError("{} باید عدد معتبر باشد.".format(label))
                    if not rate_value.is_finite() or rate_value < 0 or rate_value > 100:
                        raise ValueError("{} باید بین صفر تا ۱۰۰ درصد باشد.".format(label))
            line = {
                "id": (self.lines[self.editing_line_index].get("id") if self.editing_line_index is not None
                       and 0 <= self.editing_line_index < len(self.lines) else None),
                "owner_commission_rate_percent": owner_rate_raw,
                "broker_rate_percent": broker_line_raw,
                "allocations": existing_allocations,
                "product_id": product["id"], "product_name_snapshot": product.get("name", ""),
                "base_unit_name_snapshot": base_unit.get("name", ""),
                "sale_unit_id": unit["unit_id"],
                "sale_unit_name_snapshot": (package.get("package_name") if package else (unit.get("unit_name") or unit.get("name") or self.unit_var.get())),
                "sale_quantity": str(quantity), "base_quantity": str(base_qty),
                "actual_base_quantity": (str(base_qty) if getattr(self, "variable_non_weight_base", False) else ""),
                "sale_weight_value_snapshot": sales_weight_value,
                "sale_weight_unit_id": sale_weight_unit_id,
                "sale_weight_unit_name_snapshot": selected_weight_unit.get("name", "") if selected_weight_unit else "",
                "package_id_snapshot": str(package.get("id") or "") if package else "",
                "package_name_snapshot": str(package.get("package_name") or "") if package else "",
                "package_type_name_snapshot": str(package.get("packaging_type_name") or "") if package else "",
                "package_content_quantity_snapshot": str(package.get("content_quantity") or "") if package else "",
                "package_content_unit_name_snapshot": str(package.get("content_unit_name") or "") if package else "",
                "package_base_quantity_per_package_snapshot": str(package.get("content_base_quantity") or "") if package else "",
                "cargo_mark": format_allocation_cargo_mark(existing_allocations, base_unit.get("name", "")),
                "tare_per_package_kg": to_standard_decimal_text(self.tare_var.get()) or "",
                "container_count": format(container_count_value, "f"),
                "price_basis_mode": price_basis_mode, "pricing_quantity": pricing_quantity,
                "pricing_unit_code": pricing_unit_code, "unit_price_minor": price, "line_discount_minor": discount,
                "vat_rate_snapshot": vat, "tax_category": tax_map[self.tax_var.get()],
                "output_vat": True,
            }
            selected_warehouse = self.warehouse_map.get(self.warehouse_var.get())
            selected_source_ids = list(self.preferred_source_ids.get(str(line.get("product_id")), ()) or ())
            if selected_warehouse:
                line["allocations"] = self.service.prepare_source_allocations(
                    line.get("product_id"), selected_warehouse["id"], line.get("base_quantity"),
                    existing_allocations, preferred_source_ids=selected_source_ids,
                )
                line["cargo_mark"] = format_allocation_cargo_mark(
                    line["allocations"], base_unit.get("name", ""),
                )
                allocation_types = {str(a.get("source_type_snapshot") or a.get("source_type") or "")
                                    for a in line["allocations"]}
                # Match accounting: invoice percentage overrides apply only if all
                # consignment allocations use percentage contracts. A blank field
                # inherits any valid source contract, including fixed/agreed modes.
                allow_owner_override = _owner_commission_override_allowed(line["allocations"])
                if not allow_owner_override:
                    line["owner_commission_rate_percent"] = ""
                self._set_owner_commission_enabled(
                    allow_owner_override, clear_when_disabled=not allow_owner_override)
            if self.editing_line_index is not None and 0 <= self.editing_line_index < len(self.lines):
                selected_line_index = self.editing_line_index
                self.lines[selected_line_index] = line
            else:
                self.lines.append(line)
                selected_line_index = len(self.lines) - 1
            # The source choice belongs to the line just added/updated. Do not
            # accidentally reuse it for another line of the same product.
            self.preferred_source_ids.pop(str(line.get("product_id")), None)
            self.preferred_source_types.pop(str(line.get("product_id")), None)
            self.editing_line_index = None
            self.add_line_button.configure(text="افزودن ردیف کالا")
            self._refresh_line_tree()
            # _refresh_line_tree rebuilds every row, which clears Treeview's
            # selection. Re-select the new/edited row so the allocation action
            # works immediately after adding or editing a sales line.
            try:
                self.line_tree.selection_set(str(selected_line_index))
                self.line_tree.focus(str(selected_line_index))
                self.line_tree.see(str(selected_line_index))
            except (tk.TclError, ValueError, IndexError):
                pass
            self.quantity_var.set(""); self.base_quantity_var.set(""); self.actual_base_quantity_var.set(""); self.price_var.set(""); self.line_discount_var.set("0")
            self.cargo_mark_var.set("")
            if hasattr(self, "owner_commission_rate_var"):
                self.owner_commission_rate_var.set("")
            if hasattr(self, "broker_line_rate_var"):
                self.broker_line_rate_var.set("")
            self.tare_var.set("")
            self.container_count_var.set("۱")
            self._container_count_manually_set = False
            self.package_var.set(""); self.selected_package = None
            # A manual measurement unit belongs to the row just saved. Start the
            # next row with the commercial default (kg when available) rather than
            # carrying grams into a new line and multiplying a per-kg price by 1000.
            self._weight_unit_user_selected = False
            self._on_package_selected()
        except (ValueError, InvalidOperation, SalesValidationError) as exc:
            messagebox.showwarning("بررسی ردیف فروش", str(exc), parent=self.top)

    def _show_selected_line_cargo_mark(self, _event=None):
        """Mirror the selected invoice line's stored/source mark in the readonly preview."""
        selected = self.line_tree.selection() if getattr(self, "line_tree", None) is not None else ()
        if not selected:
            return
        try:
            index = int(selected[0])
            line = self.lines[index]
        except (TypeError, ValueError, IndexError, KeyError):
            return
        allocations = list(line.get("allocations") or ())
        base_unit_name = str(line.get("base_unit_name_snapshot") or "")
        value = line.get("cargo_mark") or ""
        if allocations:
            value = format_allocation_cargo_mark(allocations, base_unit_name)
        self.cargo_mark_var.set(format_invoice_cargo_mark_preview(value))

    def _refresh_line_tree(self):
        for item in self.line_tree.get_children(""):
            self.line_tree.delete(item)
        product_by_id = {str(item["id"]): item for item in self.products}
        for index, line in enumerate(self.lines):
            product = product_by_id.get(str(line.get("product_id")), {})
            unit = {"unit_name": line.get("sale_unit_name_snapshot", "")}
            if not unit["unit_name"]:
                unit = next((item for item in product.get("units", ())
                             if str(item.get("unit_id")) == str(line.get("sale_unit_id"))), {})
            if not unit.get("unit_name") and product:
                catalog_unit = self.catalog_service.get_unit(line.get("sale_unit_id")) or {}
                if not catalog_unit:
                    catalog_unit = self.catalog_service.get_unit(product.get("base_unit_id")) or {}
                unit = {"unit_name": catalog_unit.get("name", "")}
            category_label = {"taxable": "مشمول", "exempt": "معاف", "out_of_scope": "خارج از شمول"}.get(line.get("tax_category"), "")
            base_unit_name = str(line.get("base_unit_name_snapshot") or "")
            if not base_unit_name and product:
                base_unit = self.catalog_service.get_unit(product.get("base_unit_id"))
                base_unit_name = (base_unit or {}).get("name", "")
            net_weight_display, tare_weight_display, gross_weight_display = _weight_components_kg(
                line, getattr(self, "weight_units", {}))
            price_unit_name = (
                line.get("sale_weight_unit_name_snapshot")
                if line.get("price_basis_mode", "وزن") == "وزن" else
                (line.get("sale_unit_name_snapshot") or unit.get("unit_name", ""))
            )
            price_display = _price_per_weight_display(
                line.get("unit_price_minor", 0), self.currency, price_unit_name)
            allocations = line.get("allocations") or []
            line["cargo_mark"] = format_public_cargo_mark_display(format_allocation_cargo_mark(
                allocations, base_unit_name))
            source_labels = []
            for allocation in allocations:
                source_no = (allocation.get("consignment_no_snapshot") or
                             allocation.get("source_document_no_snapshot") or "")
                owner_name = allocation.get("owner_name_snapshot") or "فروشگاه"
                cargo_mark = allocation.get("cargo_mark_snapshot") or "بدون علامت"
                source_type = inventory_source_display_name(allocation.get("source_type_snapshot") or "منبع")
                parts = []
                if source_no:
                    parts.append(("محموله " if source_type == "امانی" else "سند ") + str(source_no))
                if owner_name:
                    parts.append(str(owner_name))
                if cargo_mark and cargo_mark != "بدون علامت":
                    parts.append("علامت " + rtl_widget_text(format_public_cargo_mark_display(cargo_mark)))
                label = " | ".join(parts) or source_type
                if label not in source_labels:
                    source_labels.append(label)
            source_summary = " ؛ ".join(source_labels) if source_labels else "تخصیص نشده"
            owner_override = str(line.get("owner_commission_rate_percent") or "").strip()
            owner_rate_label = _owner_commission_contract_display(
                allocations, owner_override, getattr(self, "currency", "IRT"))
            broker_override = str(line.get("broker_rate_percent") or "").strip()
            if broker_override:
                broker_rate_label = "واسطه {}٪".format(to_persian_digits(broker_override))
            elif str(getattr(self, "broker_var", tk.StringVar(value="بدون واسطه")).get() or "بدون واسطه") != "بدون واسطه":
                default_broker_rate = str(getattr(self, "broker_rate_var", tk.StringVar(value="")).get() or "").strip()
                broker_rate_label = "واسطه پیش‌فرض {}٪".format(to_persian_digits(default_broker_rate)) if default_broker_rate else "واسطه: پیش‌فرض"
            else:
                broker_rate_label = "بدون واسطه"
            commission_rates_label = rtl_widget_text(owner_rate_label + " | " + broker_rate_label)
            values = (
                to_persian_digits(str(line.get("vat_rate_snapshot", "0")) + "٪"),
                _number_text(line.get("line_discount_minor", 0)), price_display,
                gross_weight_display, to_persian_digits(line.get("container_count_snapshot", line.get("container_count", "۱"))),
                tare_weight_display, net_weight_display,
                _number_text(line.get("sale_quantity", "0")), unit.get("unit_name", line.get("sale_unit_name_snapshot", "")),
                rtl_widget_text(line.get("cargo_mark", "")), rtl_widget_text(source_summary),
                commission_rates_label, product.get("name", line.get("product_name_snapshot", "")),
                to_persian_digits(index + 1))
            if not self.vat_enabled:
                values = values[1:]
            self.line_tree.insert("", "end", iid=str(index), values=values)

    def _load_existing_invoice(self):
        invoice = self.existing_invoice
        tax_labels = {"taxable": "مشمول", "exempt": "معاف", "out_of_scope": "خارج از شمول"}
        self.lines = []
        for line in invoice.get("lines", ()):
            self.lines.append({
                "product_id": line["product_id"], "sale_unit_id": line["sale_unit_id"],
                "sale_unit_name_snapshot": line.get("sale_unit_name_snapshot", ""),
                "sale_quantity": line["sale_quantity"], "base_quantity": line["base_quantity"],
                "sale_weight_value_snapshot": line.get("sale_weight_value_snapshot", ""),
                "sale_weight_unit_id": line.get("sale_weight_unit_id", ""),
                "sale_weight_unit_name_snapshot": line.get("sale_weight_unit_name_snapshot", ""),
                "package_id_snapshot": line.get("package_id_snapshot", ""),
                "package_name_snapshot": line.get("package_name_snapshot", ""),
                "package_type_name_snapshot": line.get("package_type_name_snapshot", ""),
                "package_content_quantity_snapshot": line.get("package_content_quantity_snapshot", ""),
                "package_content_unit_name_snapshot": line.get("package_content_unit_name_snapshot", ""),
                "package_base_quantity_per_package_snapshot": line.get("package_base_quantity_per_package_snapshot", ""),
                "tare_per_package_grams": line.get("tare_per_package_grams_snapshot", ""),
                "tare_per_package_kg": _grams_to_kg_text(line.get("tare_per_package_grams_snapshot", "")),
                "tare_per_package_grams_snapshot": line.get("tare_per_package_grams_snapshot", ""),
                "container_count_snapshot": line.get("container_count_snapshot", "۱"),
                "container_count": line.get("container_count_snapshot", "۱"),
                "net_weight_kg_snapshot": line.get("net_weight_kg_snapshot", ""),
                "tare_weight_kg_snapshot": line.get("tare_weight_kg_snapshot", ""),
                "gross_weight_kg_snapshot": line.get("gross_weight_kg_snapshot", ""),
                "cargo_mark": line.get("cargo_mark", ""),
                "price_basis_mode": line.get("price_basis_mode", "بسته‌بندی"),
                "pricing_quantity": line.get("sale_weight_value_snapshot", line.get("sale_quantity", "")),
                "pricing_unit_code": line.get("sale_weight_unit_name_snapshot") or line.get("sale_unit_name_snapshot", ""),
                "unit_price_minor": line["unit_price_minor"], "line_discount_minor": line["line_discount_minor"],
                "vat_rate_snapshot": line.get("vat_rate_snapshot", "0"),
                "tax_category": line.get("tax_category", "taxable"),
                "owner_commission_rate_percent": line.get("owner_commission_rate_percent", ""),
                "broker_rate_percent": line.get("broker_rate_percent", ""),
                "output_vat": bool(line.get("output_vat", 1)),
                "allocations": list(line.get("allocations") or []),
                "id": line.get("id"),
            })
        self._refresh_line_tree()
        club_discount = max(0, int(invoice.get("customer_club_discount_minor") or 0))
        total_document_discount = max(0, int(invoice.get("document_discount_minor") or 0))
        self.document_discount_var.set(str(max(0, total_document_discount - club_discount)))
        if not self.proforma_mode:
            self.club_discount_enabled_var.set(bool(club_discount))
            self.club_discount_amount_var.set(str(club_discount) if club_discount else "")
            self._refresh_club_discount_wallet()
            self._toggle_club_discount_entry()
        self.valid_until_var.set(invoice.get("valid_until", ""))
        for cost in invoice.get("transport_costs", ()):
            fields = self.transport_vars.get(cost.get("leg_code"))
            if not fields:
                continue
            fields["mode"].set(cost.get("calculation_mode", "مبلغ ثابت"))
            fields["value"].set(to_persian_digits(cost.get("input_value", "0")))
            fields["basis"].set(_number_text(cost.get("calculation_basis", 0)))
            fields["payer"].set(cost.get("actual_payer_type", "فروشگاه"))
            fields["bearer"].set(cost.get("bearer_mode", "فروشگاه"))
            fields["allocation"].set(cost.get("allocation_mode", "درصد"))
            fields["customer_share"].set(to_persian_digits(cost.get("customer_share_amount") if cost.get("allocation_mode") == "مبلغ ثابت" else cost.get("customer_share_percent", "0")))
            fields["shop_share"].set(to_persian_digits(cost.get("shop_share_amount") if cost.get("allocation_mode") == "مبلغ ثابت" else cost.get("shop_share_percent", "100")))
            fields["share_touched"] = True
            self._refresh_transport_leg(cost.get("leg_code"))

    def allocate_selected_line(self):
        selected = self.line_tree.selection()
        if not selected:
            messagebox.showinfo("تخصیص منابع موجودی", "ابتدا ردیف کالا را از جدول انتخاب کنید.", parent=self.top)
            return
        try:
            index = int(selected[0])
            line = self.lines[index]
        except (ValueError, TypeError, IndexError):
            messagebox.showwarning("تخصیص منابع موجودی", "ردیف انتخاب‌شده معتبر نیست.", parent=self.top)
            return
        customer = self.customer_map.get(self.customer_var.get())
        warehouse = self.warehouse_map.get(self.warehouse_var.get())
        if not warehouse:
            messagebox.showwarning("تخصیص منابع موجودی", "ابتدا انبار فروش را انتخاب کنید.", parent=self.top)
            return
        try:
            product = self.catalog_service.get_product(line.get("product_id")) or {}
            line_for_picker = dict(line)
            line_for_picker.setdefault("product_name_snapshot", product.get("name", ""))
            base_unit = self.catalog_service.get_unit(product.get("base_unit_id")) if product else None
            line_for_picker.setdefault("base_unit_name_snapshot", (base_unit or {}).get("name", ""))
            prepared = self.service.prepare_source_allocations(
                line.get("product_id"), warehouse["id"], line.get("base_quantity"),
                line.get("allocations") or (),
            )
            needed = Decimal(str(line.get("base_quantity") or "0"))
            picker_quantity, picker_seed_allocations, preserved_allocations = _manual_consignment_picker_plan(
                prepared, needed,
            )
            if picker_quantity <= 0:
                allocations = prepared
            else:
                # Clicking "تخصیص بار امانی" is an explicit request to choose a
                # consignment source/its contract. Do not silently skip the
                # dialog just because automatic purchased stock already covers
                # the whole line. If a consignment allocation already exists,
                # reopen the dialog for that consignment portion and preserve
                # the separately auto-assigned purchased portion.
                line_for_picker["base_quantity"] = str(picker_quantity)
                line_for_picker["allocations"] = picker_seed_allocations
                chosen_allocations = SalesSourceAllocationDialog.ask(
                    self.top, self.service, line_for_picker, warehouse["id"], self.font_family, self.theme_name,
                    permissions=self.permissions, actor_user_id=self.actor_user_id,
                    provisional=self.proforma_mode,
                    preferred_source_ids=self.preferred_source_ids.get(str(line.get("product_id")), ()),
                )
                if chosen_allocations is None:
                    allocations = None
                else:
                    allocations = list(preserved_allocations) + list(chosen_allocations)
        except Exception as exc:
            messagebox.showerror("تخصیص منابع موجودی", str(exc), parent=self.top)
            return
        # Purchase-owned stock is attached to its supplier automatically.  The
        # operator only sees consignment lots here, where the owner/commission
        # contract must be an explicit business choice.
        if allocations is not None:
            line["allocations"] = self.service.prepare_source_allocations(
                line.get("product_id"), warehouse["id"], line.get("base_quantity"), allocations,
            )
            line["cargo_mark"] = format_public_cargo_mark_display(format_allocation_cargo_mark(
                line["allocations"], line.get("base_unit_name_snapshot", line_for_picker.get("base_unit_name_snapshot", ""))))
            self.lines[index] = line
            self.preferred_source_ids.pop(str(line.get("product_id")), None)
            self.cargo_mark_var.set(format_invoice_cargo_mark_preview(
                format_allocation_cargo_mark(
                    line["allocations"],
                    line.get("base_unit_name_snapshot", line_for_picker.get("base_unit_name_snapshot", "")),
                )
            ))
            self._refresh_line_tree()
            self.line_tree.selection_set(str(index))
            self.line_tree.focus(str(index))

    def edit_selected_line(self):
        """Load one line into the editor so its values can be corrected in place."""
        selected = self.line_tree.selection()
        if not selected:
            messagebox.showinfo("ویرایش ردیف کالا", "ابتدا ردیف موردنظر را از جدول انتخاب کنید یا روی آن دوبار کلیک کنید.", parent=self.top)
            return
        try:
            index = int(selected[0])
            if index < 0 or index >= len(self.lines):
                raise IndexError(index)
        except (TypeError, ValueError, IndexError):
            messagebox.showwarning("ویرایش ردیف کالا", "ردیف انتخاب‌شده معتبر نیست.", parent=self.top)
            return

        line = dict(self.lines[index])
        product = next((item for item in self.products
                        if str(item.get("id")) == str(line.get("product_id"))), None)
        if product is None:
            messagebox.showwarning("ویرایش ردیف کالا", "کالای این ردیف دیگر در فهرست کالاهای فعال موجود نیست.", parent=self.top)
            return
        product_label = next((label for label, item in self.product_map.items()
                              if str(item.get("id")) == str(product.get("id"))), None)
        if product_label is None:
            product_label = record_display_name(product) or product.get("name", "کالا")
            self.product_map[product_label] = product
            self.product_labels.append(product_label)
        self.product_var.set(product_label)
        self._on_product_changed()
        package_id = str(line.get("package_id_snapshot") or "")
        if package_id:
            selected_label = next((label for label, item in self.package_map.items() if str(item.get("id")) == package_id), "")
            if selected_label:
                self.package_var.set(selected_label)
                self._on_package_selected()

        unit_label = line.get("sale_unit_name_snapshot", "")
        if unit_label not in self.unit_options:
            unit = next((item for item in self.catalog_service.list_units(active_only=True)
                         if str(item.get("id")) == str(line.get("sale_unit_id"))), None)
            if unit:
                option = dict(unit)
                option.update({"unit_id": unit.get("id"), "unit_name": unit.get("name", "واحد"),
                               "conversion_mode": "متغیر", "factor_to_base": None})
                self.unit_options[option["unit_name"]] = option
                unit_label = option["unit_name"]
        if unit_label in self.unit_options:
            self.unit_var.set(unit_label)
            self.unit_value_entry.configure(state="normal")
            self.unit_value_entry.delete(0, "end")
            self.unit_value_entry.insert(0, unit_label)
            self.unit_value_entry.configure(state="readonly")

        self.quantity_var.set(to_persian_digits(str(line.get("sale_quantity", ""))))
        self._refresh_weight_controls()
        if self.variable_non_weight_base:
            self.actual_base_quantity_var.set(to_persian_digits(str(line.get("base_quantity", ""))))
        if self.selected_package:
            self._refresh_product_base_weight_from_package()
        self.cargo_mark_var.set(format_cargo_mark_display(line.get("cargo_mark", "")))
        weight_value = line.get("sale_weight_value_snapshot", "")
        self.base_quantity_var.set(to_persian_digits(str(weight_value)))
        weight_unit_label = line.get("sale_weight_unit_name_snapshot", "")
        if weight_unit_label in self.weight_units:
            selected_weight = self.weight_units[weight_unit_label]
            self._weight_unit_user_selected = True
            self.weight_unit_var.set(weight_unit_label)
            self.weight_unit_value_entry.configure(state="normal")
            self.weight_unit_value_entry.delete(0, "end")
            self.weight_unit_value_entry.insert(0, weight_unit_label)
            self.weight_unit_value_entry.configure(state="readonly")
        tare_kg_value = line.get("tare_per_package_kg")
        if tare_kg_value in (None, ""):
            tare_kg_value = _grams_to_kg_text(
                line.get("tare_per_package_grams_snapshot") or line.get("tare_per_package_grams") or "")
        self.tare_var.set(to_persian_digits(str(tare_kg_value or "")))
        container_count_value = line.get("container_count_snapshot", line.get("container_count", "")) or "1"
        self.container_count_var.set(to_persian_digits(str(container_count_value)))
        self._container_count_manually_set = True
        self.price_var.set(_number_text(line.get("unit_price_minor", 0)))
        self.line_discount_var.set(_number_text(line.get("line_discount_minor", 0)))
        if hasattr(self, "owner_commission_rate_var"):
            self.owner_commission_rate_var.set(to_persian_digits(str(line.get("owner_commission_rate_percent") or "")))
        if hasattr(self, "broker_line_rate_var"):
            self.broker_line_rate_var.set(to_persian_digits(str(line.get("broker_rate_percent") or "")))
        line_allocations = list(line.get("allocations") or ())
        line_source_types = {str(a.get("source_type_snapshot") or a.get("source_type") or "") for a in line_allocations}
        if line_source_types:
            allow_owner_override = _owner_commission_override_allowed(line_allocations)
            self._set_owner_commission_enabled(allow_owner_override, clear_when_disabled=not allow_owner_override)
        self.vat_rate_var.set(format_decimal_persian(Decimal(str(line.get("vat_rate_snapshot", "0")))) + "٪")
        tax_labels = {"taxable": "مشمول", "exempt": "معاف", "out_of_scope": "خارج از شمول"}
        self.tax_var.set(tax_labels.get(line.get("tax_category"), "مشمول"))
        self.editing_line_index = index
        self.add_line_button.configure(text="ذخیره تغییرات ردیف")
        self.form_canvas.yview_moveto(0)
        self.quantity_entry.focus_set()

    def cancel_line_edit(self):
        self.editing_line_index = None
        self._weight_unit_user_selected = False
        self.add_line_button.configure(text="افزودن ردیف کالا")
        self.quantity_var.set("")
        self.base_quantity_var.set("")
        if hasattr(self, "actual_base_quantity_var"):
            self.actual_base_quantity_var.set("")
        self.cargo_mark_var.set("")
        self.tare_var.set("")
        self.container_count_var.set("۱")
        self._container_count_manually_set = False
        self.price_var.set("")
        self.line_discount_var.set("0")
        if hasattr(self, "owner_commission_rate_var"):
            self.owner_commission_rate_var.set("")
        if hasattr(self, "broker_line_rate_var"):
            self.broker_line_rate_var.set("")

    def remove_selected_line(self):
        selected = self.line_tree.selection()
        if not selected:
            messagebox.showinfo("حذف ردیف", "ابتدا ردیف موردنظر را از جدول انتخاب کنید.", parent=self.top)
            return
        try:
            index = int(selected[0])
            if 0 <= index < len(self.lines):
                self.lines.pop(index)
                if self.editing_line_index == index:
                    self.cancel_line_edit()
                elif self.editing_line_index is not None and self.editing_line_index > index:
                    self.editing_line_index -= 1
                self._refresh_line_tree()
        except (ValueError, TypeError):
            self._refresh_line_tree()

    def choose_pending_attachments(self):
        if self.attachments_service is None:
            messagebox.showwarning("مدارک مستند", "سرویس مدارک مستند در دسترس نیست.", parent=self.top)
            return
        chosen = filedialog.askopenfilenames(
            parent=self.top, title="انتخاب مدارک مستند (اختیاری)",
            filetypes=(("همهٔ فایل‌ها", "*.*"),),
        )
        if not chosen:
            return
        existing = set(self.pending_attachment_paths)
        for path in chosen:
            if path not in existing:
                self.pending_attachment_paths.append(path)
                existing.add(path)
        self.attachments_count_var.set(
            "{} فایل انتخاب شده".format(to_persian_digits(len(self.pending_attachment_paths)))
            if self.pending_attachment_paths else "")

    def _attach_pending_files(self, document):
        if not self.pending_attachment_paths:
            return []
        if self.attachments_service is None:
            return list(self.pending_attachment_paths)
        failed = []
        for path in list(self.pending_attachment_paths):
            try:
                self.attachments_service.add_file(
                    self.document_type, document["id"], path, self.actor_user_id,
                )
                self.pending_attachment_paths.remove(path)
            except Exception:
                failed.append(path)
        self.attachments_count_var.set(
            "{} فایل انتخاب شده".format(to_persian_digits(len(self.pending_attachment_paths)))
            if self.pending_attachment_paths else "")
        return failed

    def submit(self, confirm):
        confirmed_now = False
        try:
            if confirm and not self.can_post:
                raise ValueError("مجوز صدور/قطعی‌سازی این سند را ندارید.")
            customer = self.customer_map.get(self.customer_var.get())
            warehouse = self.warehouse_map.get(self.warehouse_var.get())
            if not customer or not warehouse:
                raise ValueError("مشتری و انبار مقصد را از فهرست انتخاب کنید.")
            if not self.lines:
                raise ValueError("حداقل یک ردیف کالا اضافه کنید.")
            gregorian_date = _jalali_to_gregorian_text(self.date_var.get())
            if not self.existing_invoice:
                self._refresh_reserved_number_for_date()
            manual_document_discount = _parse_display_amount(
                self.document_discount_var.get(), "تخفیف فاکتور بدون اعتبار باشگاه",
            )
            club_discount_minor = self._get_club_discount_minor()
            club_credit_minor = self._get_club_purchase_credit_minor()
            if self.confirmed_edit and self.existing_invoice:
                club_discount_minor = max(0, int(self.existing_invoice.get("customer_club_discount_minor") or 0))
                club_credit_minor = max(0, int(self.existing_invoice.get("customer_club_credit_minor") or 0))
            payload = {
                "customer_party_id": customer["id"], "warehouse_id": warehouse["id"],
                "jalali_date": self.date_var.get(), "gregorian_date": gregorian_date,
                "notes": self.notes_var.get(), "lines": list(self.lines),
                "valid_until": self.valid_until_var.get() if self.proforma_mode else "",
                "document_discount_minor": manual_document_discount + club_discount_minor,
                "customer_club_discount_minor": club_discount_minor,
                "customer_club_credit_minor": club_credit_minor,
                "transport_costs": self._transport_payload(),
            }
            if not self.proforma_mode:
                selected_broker_label = str(getattr(self, "broker_var", tk.StringVar(value="بدون واسطه")).get() or "بدون واسطه")
                selected_broker = getattr(self, "broker_label_to_profile", {}).get(selected_broker_label)
                payload["broker_party_id"] = str((selected_broker or {}).get("party_id") or "")
                payload["broker_rate_percent"] = to_standard_digits(str(getattr(self, "broker_rate_var", tk.StringVar(value="")).get() or "").strip())
            if confirm and not self.proforma_mode and not self.confirmed_edit:
                self._validate_club_discount_application(payload, customer)
                self._validate_club_purchase_credit_application(payload, customer)
            if self.proforma_mode:
                if self.existing_invoice:
                    result = self.service.update_proforma_draft(self.existing_invoice["id"], payload, self.actor_user_id)
                else:
                    result = self.service.create_proforma(payload, self.actor_user_id,
                                                          reserved_document_no=self.reserved_document_no)
                if confirm:
                    result = self.service.issue_proforma(result["id"], self.actor_user_id)
                    messagebox.showinfo("صدور پیش‌فاکتور", "پیش‌فاکتور {} صادر شد؛ هنوز هیچ اثری بر موجودی و حسابداری ندارد.".format(
                        to_persian_digits(result["document_no"])), parent=self.top)
                else:
                    messagebox.showinfo("پیش‌فاکتور فروش", "پیش‌نویس پیش‌فاکتور {} ذخیره شد و اثری بر موجودی ندارد.".format(
                        to_persian_digits(result["document_no"])), parent=self.top)
            else:
                if self.confirmed_edit:
                    if not confirm:
                        raise ValueError("اصلاح فاکتور قطعی باید با ثبت نسخهٔ جدید قطعی شود.")
                    ledger = accounting_revision_service(self.top.winfo_toplevel())
                    if ledger is None:
                        raise ValueError("سرویس دفترکل برای کنترل تخصیص‌های مالی در دسترس نیست؛ اصلاح انجام نشد.")
                    proposed_amount = self.service.preview_final_amount(payload)
                    settlement_check = ledger.can_revise_operational_invoice(
                        "sales_invoice", self.existing_invoice["id"],
                        proposed_amount_minor=proposed_amount,
                    )
                    if not settlement_check.get("allowed"):
                        raise ValueError(settlement_check.get("reason") or "مبلغ نسخهٔ جدید با تخصیص‌های مالی سازگار نیست.")
                    result = self.service.revise_confirmed_invoice(
                        self.existing_invoice["id"], payload, self.actor_user_id, self.revision_reason,
                        allow_commission_revision=self.allow_commission_revision,
                    )
                    if result.get("status") == "تأییدشده":
                        if result.get("inventory_sync_status") == "ثبت‌شده":
                            messagebox.showinfo("اصلاح فاکتور فروش", "فاکتور جدید نهایی شد و تغییرات موجودی هم ثبت شد.", parent=self.top)
                        else:
                            messagebox.showwarning("نسخه جدید قطعی شد", "نسخه جدید قطعی شده اما همگام‌سازی خروج موجودی در انتظار است.", parent=self.top)
                else:
                    if self.existing_invoice:
                        result = self.service.update_draft(self.existing_invoice["id"], payload, self.actor_user_id)
                    else:
                        result = self.service.create_draft(payload, self.actor_user_id,
                                                           reserved_document_no=self.reserved_document_no)
                    if confirm:
                        if club_discount_minor > 0 and not self.confirmed_edit:
                            self._validate_club_discount_application(payload, customer)
                        try:
                            result = self.service.confirm_invoice(result["id"], self.actor_user_id)
                        except Exception as first_error:
                            if ("قیمت خالص فروش از قیمت توافقی صاحب بار کمتر است" in str(first_error)
                                    and "sales.override_below_contract_price" in self.permissions
                                    and ask_yes_no("تأیید زیان فروش", str(first_error) + "\n\nبا وجود زیان، قیمت توافقی صاحب بار حفظ شود و سند قطعی گردد؟", parent=self.top)):
                                result = self.service.confirm_invoice(result["id"], self.actor_user_id, allow_negative_margin=True)
                            else:
                                raise
                        confirmed_now = result.get("status") == "تأییدشده"
                        if result.get("inventory_sync_status") == "ثبت‌شده":
                            messagebox.showinfo("ثبت فاکتور فروش", "فاکتور {} قطعی شد و ثبت موجودی آن تکمیل شد.".format(
                                to_persian_digits(result["document_no"])), parent=self.top)
                        else:
                            messagebox.showwarning("فاکتور قطعی شد", "ثبت موجودی در صف همگام‌سازی باقی مانده است. پس از تکمیل، از بخش پیگیری وضعیت تحویل حواله صادر کنید.", parent=self.top)
                    else:
                        messagebox.showinfo("پیش‌نویس فروش", "پیش‌نویس فاکتور {} {} شد؛ هنوز اثری بر موجودی ندارد.".format(
                            to_persian_digits(result["document_no"]), "به‌روزرسانی" if self.existing_invoice else "ذخیره"), parent=self.top)
            if (not self.proforma_mode and result.get("status") == "تأییدشده"
                    and int(result.get("customer_club_credit_minor") or 0) > 0):
                try:
                    self._reconcile_club_purchase_credit_spends()
                    # Fetch the invoice again so later printing shows credit only
                    # when an active accounting application was actually posted.
                    result = self.service.get_invoice(result["id"])
                except Exception as credit_error:
                    messagebox.showwarning(
                        "تسویه با اعتبار خرید باشگاه",
                        "فاکتور قطعی شد، اما تخصیص اعتبار خرید در دفترکل کامل نشد. تا تعیین تکلیف، اعتبار دوباره مصرف نکنید.\n\n{}".format(str(credit_error)[:300]),
                        parent=self.top,
                    )
            if (not self.proforma_mode and result.get("status") == "تأییدشده"
                    and int(result.get("customer_club_discount_minor") or 0) > 0):
                try:
                    self._reconcile_club_discount_spends()
                except Exception as wallet_error:
                    messagebox.showwarning(
                        "ثبت فاکتور و اعتبار باشگاه",
                        "فاکتور قطعی شد، اما همگام‌سازی دفتر مصرف اعتبار تخفیف کامل نشد. "
                        "تا رفع خطا، اعتبار مجدد خرج نکنید و صفحهٔ باشگاه یا فاکتور را دوباره بررسی کنید.\n\n{}".format(
                            str(wallet_error)[:300]),
                        parent=self.top,
                    )
            if self.confirmed_edit and result.get("status") == "پیش‌نویس":
                detail = str(result.get("revision_warning") or "")
                message = "نسخه جدید ذخیره شده اما قطعی‌سازی کامل نشد؛ فاکتور در وضعیت پیش‌نویس باقی مانده است. آن را بررسی و از دفتر فروش قطعی کنید."
                if detail:
                    message += "\n\nجزئیات: " + detail
                messagebox.showwarning("نسخه اصلاحی ذخیره شد", message, parent=self.top)
            failed_attachments = self._attach_pending_files(result)
            if failed_attachments:
                messagebox.showwarning(
                    "ثبت سند و مدارک",
                    "سند ذخیره شد، اما افزودن {} فایل کامل نشد. می‌توانید پس از ثبت، از فهرست اسناد دوباره ضمیمه کنید.".format(
                        to_persian_digits(len(failed_attachments))), parent=self.top,
                )
            self.on_saved(result)
            should_offer_delivery = bool(
                confirmed_now and not self.proforma_mode and not self.confirmed_edit
                and result.get("status") == "تأییدشده" and callable(self.on_confirmed)
            )
            self.top.destroy()
            if should_offer_delivery:
                try:
                    self.parent.after_idle(lambda confirmed_invoice=result: self.on_confirmed(confirmed_invoice))
                except Exception:
                    # Keep the already-saved invoice intact if the parent window is closing.
                    pass
        except Exception as exc:
            messagebox.showerror("ثبت سند فروش", str(exc), parent=self.top)


class SalesCommissionReportWindow(object):
    """Traceable sales performance and accrued owner commission by source lot."""
    def __init__(self, parent, service, font_family, theme_name, embedded=False, on_close=None, consignment_service=None):
        self.service = service
        self.consignment_service = consignment_service
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.embedded = bool(embedded)
        self.on_close = on_close
        self._current_rows = []
        self._current_summary = {}
        self._store_rows = []
        self._owner_rows = []
        self._search_refresh_job = None
        self._commission_layout_job = None
        self._commission_render_generation = 0
        self._commission_render_jobs = {}
        self._commission_render_states = {}
        self._store_tree_dirty = True
        self._owner_tree_dirty = True
        # Owner selection and text filtering must not re-query the entire commission
        # ledger. Keep a snapshot and reload it only on first open / explicit update.
        self._commission_source_loaded = False
        self._cached_commission_entries = []
        self._cached_store_stock_rows = []
        self._cached_return_documents = []
        if self.embedded:
            self.top = tk.Frame(parent, bg=self.colors["background"])
            self.top.pack(fill="both", expand=True)
        else:
            self.top = tk.Toplevel(parent)
            self.top.title("دفتر حق‌العمل و عملکرد صاحبان بار")
            self.top.configure(bg=self.colors["background"])
            fit_toplevel_to_screen(self.top, 1600, 730, min_width=980, min_height=500)
            self.top.transient(parent.winfo_toplevel())
        build_kodkhoda_header(self.top, "دفتر حق‌العمل و عملکرد صاحبان بار",
                              font_family, theme_name, height=54)
        filters = tk.Frame(self.top, bg=self.colors["background"])
        self.filters = filters
        filters.pack(fill="x", padx=8, pady=5)
        build_rtl_field_caption(
            filters, "جست‌وجو", font_family, 8,
            self.colors["background"], self.colors["text"], bold=True,
        ).pack(side="right", padx=4)
        self.search_var = tk.StringVar(value="")
        entry = ttk.Entry(filters, textvariable=self.search_var, justify="right", width=24,
                          font=(font_family, 9))
        entry.pack(side="right", padx=4, ipady=2)
        bind_persian_input(entry, live=False)
        self.search_var.trace_add("write", self._schedule_search_refresh)
        self.owner_var = tk.StringVar(value="همه صاحبان بار")
        build_rtl_field_caption(
            filters, "صاحب بار", font_family, 8,
            self.colors["background"], self.colors["text"], bold=True,
        ).pack(side="right", padx=(12, 3))
        self.owner_combo = ttk.Combobox(filters, textvariable=self.owner_var, state="readonly",
                                        justify="right", width=18, font=(font_family, 8),
                                        values=("همه صاحبان بار",))
        self.owner_combo.pack(side="right", padx=3)
        self.owner_combo.bind("<<ComboboxSelected>>", lambda _e: self.refresh(reload_data=False), add="+")
        self.owner_map = {"همه صاحبان بار": ""}
        # Filters and all primary actions share one compact row. This avoids
        # spending a full additional row on toolbar buttons and reserves the
        # available vertical space for the two ledgers.
        action_row = tk.Frame(filters, bg=self.colors["background"])
        self.action_row = action_row
        action_row.pack(side="left", padx=(6, 0))
        build_kodkhoda_button(action_row, "چاپ گزارش", self.print_report,
                              font_family, theme_name, primary=True).pack(side="left", padx=2)
        build_kodkhoda_button(action_row, "به‌روزرسانی", lambda: self.refresh(reload_data=True),
                              font_family, theme_name).pack(side="left", padx=2)
        build_kodkhoda_button(action_row, "گزارش فعلی اکسل", self.export_report,
                              font_family, theme_name).pack(side="left", padx=2)
        build_kodkhoda_button(action_row, "بازگشت" if self.embedded else "بستن",
                              self.close, font_family, theme_name).pack(side="left", padx=2)

        palette = self.colors
        self.return_section = tk.Frame(
            self.top, bg=palette["surface"],
            highlightbackground=palette["border"], highlightthickness=1,
        )
        self.return_section.pack(side="bottom", fill="x", padx=8, pady=(2, 4))
        return_caption = tk.Frame(self.return_section, bg=palette["accent_soft"], height=25)
        return_caption.pack(fill="x", padx=1, pady=1)
        return_caption.pack_propagate(False)
        build_rtl_field_caption(
            return_caption,
            "عودت‌های ثبت‌شده به صاحب بار (علت، مقدار و بسته‌بندی)",
            font_family, 8, palette["accent_soft"], palette["navy"], bold=True,
        ).pack(fill="both", padx=7, pady=1)
        return_host = tk.Frame(self.return_section, bg=palette["surface"])
        return_host.pack(fill="x", padx=4, pady=(2, 4))
        return_host.grid_columnconfigure(0, weight=1)

        host = tk.Frame(self.top, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=8, pady=4)
        host.grid_rowconfigure(0, weight=1); host.grid_columnconfigure(0, weight=1)
        self.report_host = host
        self.report_mode = "store"
        # ttk.Notebook lays tab headers left-to-right.  Use the same RTL style
        # as the bank and party-ledger workspaces, and add in reverse logical
        # order so the store tab is the right-most/first tab for Persian readers.
        report_tab_style = ttk.Style(self.top)
        self.report_tab_style_name = "SalesCommissionRTL.TNotebook"
        report_tab_style.configure(
            self.report_tab_style_name, tabposition="ne", padding=(2, 2),
            background=self.colors["background"],
        )
        report_tab_style.configure(
            "SalesCommissionRTL.TNotebook.Tab", anchor="e", justify="right",
            padding=(14, 8), font=(font_family, 9, "bold"),
            background=self.colors["surface"], foreground=self.colors["text"],
        )
        report_tab_style.map(
            "SalesCommissionRTL.TNotebook.Tab",
            background=[("selected", "#CFE8E6"), ("active", "#DCEAF2"),
                        ("!selected", self.colors["surface"])],
            foreground=[("selected", "#073B44"), ("active", "#17324D"),
                        ("!selected", self.colors["text"])],
            relief=[("selected", "flat"), ("!selected", "raised")],
        )
        self.report_tabs = ttk.Notebook(host, style=self.report_tab_style_name)
        self.report_tabs.grid(row=0, column=0, sticky="nsew")
        self.store_tab = tk.Frame(self.report_tabs, bg=self.colors["background"])
        self.owner_tab = tk.Frame(self.report_tabs, bg=self.colors["background"])
        self.report_tabs.add(self.owner_tab, text="گزارش صاحب بار \u200f(مخصوص ارسال)\u200f")
        self.report_tabs.add(self.store_tab, text="دفتر فروشگاه \u200f(داخلی)\u200f")

        # The Treeview displays these columns RTL (first logical column appears at the right).
        # Put the consignment number before the invoice number as requested.
        self.store_columns = ("source", "invoice", "broker_rate", "broker_amount", "owner_rate", "date", "customer", "product", "quantity", "net", "commission")
        store_headers = {
            "invoice": "شماره فاکتور", "broker_rate": "واسطه‌گر / نرخ ردیف",
            "broker_amount": "پورسانت واسطه‌گر",
            "owner_rate": "حق‌العمل قرارداد / فاکتور",
            "source": "شماره محموله / بارنامه", "date": "تاریخ فروش",
            "customer": "نام مشتری", "product": "شرح کالا", "quantity": "مقدار / وزن",
            "net": "مبلغ فروش خالص", "commission": "مبلغ حق‌العمل",
        }
        store_widths = {"invoice": 108, "broker_rate": 150, "broker_amount": 132, "owner_rate": 178, "source": 145, "date": 98, "customer": 138,
                        "product": 166, "quantity": 112, "net": 140, "commission": 128}
        self.owner_columns = ("source", "date", "product", "quantity", "returned_disposition", "commission_rate", "gross", "discount_return", "net", "commission")
        owner_headers = {
            "source": "شماره محموله / بارنامه", "date": "تاریخ فروش", "product": "شرح کالا",
            "quantity": "مقدار / وزن", "returned_disposition": "تعیین تکلیف برگشتی",
            "commission_rate": "درصد قرارداد / این فاکتور",
            "gross": "مبلغ فروش ناخالص", "discount_return": "تخفیف و برگشت",
            "net": "مبلغ فروش خالص", "commission": "مبلغ حق‌العمل",
        }
        owner_widths = {"source": 145, "date": 98, "product": 166, "quantity": 112, "returned_disposition": 178, "commission_rate": 178,
                        "gross": 132, "discount_return": 132, "net": 132, "commission": 128}
        style, _ = configure_kodkhoda_treeview(self.top, font_family, theme_name, "SalesCommissionLedger")

        def create_ledger_tree(tab, columns, labels, widths, fill_column):
            tab.grid_rowconfigure(1, weight=1)
            tab.grid_columnconfigure(0, weight=1)
            table_note = tk.Label(
                tab,
                text=("گزارش داخلی فروشگاه؛ شامل نام مشتری و اطلاعات پیگیری فروش." if tab is self.store_tab
                      else "گزارش مخصوص صاحب بار؛ نام و شناسه مشتریان در این بخش و خروجی‌های آن درج نمی‌شود."),
                bg=self.colors["background"], fg=self.colors["muted"],
                font=(font_family, 8), anchor="e", justify="right",
            )
            table_note.grid(row=0, column=0, columnspan=2, sticky="ew", padx=5, pady=(3, 2))
            tree = ttk.Treeview(
                tab, columns=columns, displaycolumns=tuple(reversed(columns)),
                show="headings", selectmode="browse", style=style,
            )
            configure_kodkhoda_tree_rows(tree, theme_name)
            for col in columns:
                tree.heading(col, text=labels[col], anchor="e")
                tree.column(col, width=widths[col], minwidth=56, anchor="e", stretch=True)
            ybar = ttk.Scrollbar(tab, orient="vertical", command=tree.yview)
            tree.configure(yscrollcommand=ybar.set)
            tree.grid(row=1, column=0, sticky="nsew")
            ybar.grid(row=1, column=1, sticky="ns")
            make_treeview_responsive(
                tree, widths, min_width=56, fill_column=fill_column,
                anchors={col: "e" for col in columns}, hide_overflow=False,
            )
            bind_mousewheel_scrolling(tree, scope_widget=tab)
            tree.bind("<Map>", self._schedule_commission_table_layout, add="+")
            return tree

        self.store_tree = create_ledger_tree(self.store_tab, self.store_columns, store_headers, store_widths, "product")
        self.owner_tree = create_ledger_tree(self.owner_tab, self.owner_columns, owner_headers, owner_widths, "product")
        self.tree = self.store_tree
        self.return_tree = ttk.Treeview(
            return_host, columns=("reason", "package", "quantity", "cargo", "time", "doc"),
            show="headings", height=3, style=style,
        )
        configure_kodkhoda_tree_rows(self.return_tree, theme_name)
        return_headers = {"reason":"علت عودت", "package":"نوع و تعداد بسته", "quantity":"مقدار و واحد",
                          "cargo":"کالا / علامت بار", "time":"تاریخ و ساعت", "doc":"شماره سند"}
        return_widths = {"reason":225, "package":135, "quantity":118, "cargo":165, "time":145, "doc":105}
        for col in ("reason", "package", "quantity", "cargo", "time", "doc"):
            self.return_tree.heading(col, text=return_headers[col], anchor="e")
            self.return_tree.column(col, width=return_widths[col], minwidth=45, anchor="e", stretch=True)
        return_ybar = ttk.Scrollbar(return_host, orient="vertical", command=self.return_tree.yview)
        self.return_tree.configure(yscrollcommand=return_ybar.set)
        self.return_tree.grid(row=0, column=0, sticky="ew")
        return_ybar.grid(row=0, column=1, sticky="ns")
        make_treeview_responsive(
            self.return_tree, return_widths, min_width=45, fill_column="cargo",
            anchors={col: "e" for col in ("reason", "package", "quantity", "cargo", "time", "doc")},
            hide_overflow=False,
        )
        bind_mousewheel_scrolling(self.return_tree, scope_widget=self.return_section)
        self.owner_report_hint_var = tk.StringVar(value="")
        self.owner_report_hint = tk.Label(
            self.owner_tab, textvariable=self.owner_report_hint_var,
            bg=self.colors["surface"], fg=self.colors["navy"], font=(font_family, 8, "bold"),
            anchor="e", justify="right",
        )
        self.owner_report_hint.grid(row=2, column=0, columnspan=2, sticky="ew", padx=5, pady=(2, 4))
        self.report_tabs.bind("<<NotebookTabChanged>>", self._report_tab_changed, add="+")
        self.report_tabs.bind("<Map>", self._schedule_commission_table_layout, add="+")
        self.report_tabs.select(self.store_tab)
        self.tree = self.store_tree
        self._schedule_commission_table_layout()
        self.refresh()


    def close(self):
        if self._search_refresh_job is not None:
            try:
                self.top.after_cancel(self._search_refresh_job)
            except (tk.TclError, RuntimeError):
                pass
            self._search_refresh_job = None
        if self._commission_layout_job is not None:
            try:
                self.top.after_cancel(self._commission_layout_job)
            except (tk.TclError, RuntimeError):
                pass
            self._commission_layout_job = None
        self._cancel_commission_render_jobs()
        if self.embedded and callable(self.on_close):
            self.on_close()
        else:
            self.top.destroy()

    def _report_tab_changed(self, _event=None):
        try:
            old_mode = getattr(self, "report_mode", "store")
            selected_tab = self.report_tabs.select()
            self.report_mode = "owner" if selected_tab == str(self.owner_tab) else "store"
            self.tree = self.owner_tree if self.report_mode == "owner" else self.store_tree
            if hasattr(self, "return_tree"):
                self.return_tree.heading("reason", text=("وضعیت" if self.report_mode == "owner" else "علت عودت"))
            if hasattr(self, "_store_rows") and hasattr(self, "_owner_rows"):
                # If the previous active view was still rendering, cancel that
                # background drawing before showing the newly selected one.
                if self._commission_render_states:
                    if old_mode == "owner":
                        self._owner_tree_dirty = True
                    else:
                        self._store_tree_dirty = True
                    generation = self._cancel_commission_render_jobs()
                else:
                    generation = self._commission_render_generation
                if self.report_mode == "owner" and self._owner_tree_dirty:
                    self._queue_commission_tree_render(
                        "owner", self.owner_tree, self._owner_rows, self._owner_commission_values, generation,
                    )
                elif self.report_mode == "store" and self._store_tree_dirty:
                    self._queue_commission_tree_render(
                        "store", self.store_tree, self._store_rows, self._store_commission_values, generation,
                    )
                self._update_current_report_context()
                self._refresh_owner_returns(generation=generation)
            self._schedule_commission_table_layout()
        except Exception:
            self.report_mode = "store"
            self.tree = getattr(self, "store_tree", getattr(self, "tree", None))

    def _schedule_search_refresh(self, *_args):
        """Debounce text search so typing does not repeatedly rebuild large ledgers."""
        old_job = getattr(self, "_search_refresh_job", None)
        if old_job is not None:
            try:
                self.top.after_cancel(old_job)
            except (tk.TclError, RuntimeError):
                pass
        try:
            self._search_refresh_job = self.top.after(180, lambda: self.refresh(reload_data=False))
        except (tk.TclError, RuntimeError):
            self._search_refresh_job = None

    def _schedule_commission_table_layout(self, _event=None):
        """Reapply responsive column widths after a notebook tab becomes visible."""
        old_job = getattr(self, "_commission_layout_job", None)
        if old_job is not None:
            try:
                self.top.after_cancel(old_job)
            except (tk.TclError, RuntimeError):
                pass
        try:
            self._commission_layout_job = self.top.after_idle(self._resize_commission_tables)
        except (tk.TclError, RuntimeError):
            self._commission_layout_job = None

    def _resize_commission_tables(self):
        self._commission_layout_job = None
        for tree in (getattr(self, "store_tree", None), getattr(self, "owner_tree", None),
                     getattr(self, "return_tree", None)):
            if tree is None:
                continue
            try:
                if not tree.winfo_exists():
                    continue
                tree.update_idletasks()
                resize = getattr(tree, "_rasme_responsive_width_handler", None)
                if callable(resize):
                    resize()
            except (tk.TclError, RuntimeError, TypeError, ValueError):
                continue

    def _cancel_commission_render_jobs(self):
        self._commission_render_generation = int(getattr(self, "_commission_render_generation", 0)) + 1
        for key, job in list(getattr(self, "_commission_render_jobs", {}).items()):
            tree = getattr(self, "_commission_render_states", {}).get(key, {}).get("tree")
            if tree is not None and job is not None:
                try:
                    tree.after_cancel(job)
                except (tk.TclError, RuntimeError):
                    pass
        self._commission_render_jobs = {}
        self._commission_render_states = {}
        return self._commission_render_generation

    def _queue_commission_tree_render(self, key, tree, rows, formatter, generation):
        """Render a ledger in small Tk-event-loop batches to keep the window responsive."""
        old_job = self._commission_render_jobs.get(key)
        if old_job is not None:
            try:
                tree.after_cancel(old_job)
            except (tk.TclError, RuntimeError):
                pass
        self._commission_render_states[key] = {
            "tree": tree, "rows": list(rows or ()), "formatter": formatter,
            "phase": "clear", "index": 0,
        }
        try:
            self._commission_render_jobs[key] = tree.after_idle(
                lambda render_key=key, current_generation=generation:
                self._commission_tree_render_chunk(render_key, current_generation)
            )
        except (tk.TclError, RuntimeError):
            self._commission_render_jobs.pop(key, None)

    def _commission_tree_render_chunk(self, key, generation):
        state = self._commission_render_states.get(key)
        if state is None or generation != self._commission_render_generation:
            self._commission_render_jobs.pop(key, None)
            return
        tree = state["tree"]
        try:
            if not tree.winfo_exists():
                self._commission_render_jobs.pop(key, None)
                return
            self._commission_render_jobs[key] = None
            if state["phase"] == "clear":
                old_items = tree.get_children()
                if old_items:
                    tree.delete(*old_items[:160])
                    if len(old_items) > 160:
                        self._commission_render_jobs[key] = tree.after(
                            1, lambda render_key=key, current_generation=generation:
                            self._commission_tree_render_chunk(render_key, current_generation)
                        )
                        return
                state["phase"] = "insert"

            rows = state["rows"]
            start = int(state["index"])
            stop = min(start + 120, len(rows))
            formatter = state["formatter"]
            for row in rows[start:stop]:
                values = formatter(row)
                tree.insert("", "end", values=values)
            state["index"] = stop
            if stop < len(rows):
                self._commission_render_jobs[key] = tree.after(
                    1, lambda render_key=key, current_generation=generation:
                    self._commission_tree_render_chunk(render_key, current_generation)
                )
            else:
                # Drop retained records and mark the visible view as current.
                state["rows"] = []
                if key == "store":
                    self._store_tree_dirty = False
                elif key == "owner":
                    self._owner_tree_dirty = False
                self._commission_render_jobs.pop(key, None)
                self._commission_render_states.pop(key, None)
        except (tk.TclError, RuntimeError):
            self._commission_render_jobs.pop(key, None)

    @staticmethod
    def _store_commission_values(row):
        quantity = _number_then_unit(
            row.get("net_sold_base_quantity", row.get("sold_base_quantity")),
            row.get("base_unit_name_snapshot"))
        source_no = to_persian_digits(
            row.get("consignment_no_snapshot") or row.get("source_document_no_snapshot", "") or "—")
        if row.get("store_owned_stock"):
            source_document_no = to_persian_digits(row.get("source_document_no_snapshot", "") or "—")
            source_no = "موجودی فروشگاه / سند ورود {}".format(source_document_no)
        sale_date = to_persian_digits(row.get("invoice_jalali_date") or "")
        product = str(row.get("product_name_snapshot", "") or "—")
        cargo_mark = format_public_cargo_mark_display(row.get("cargo_mark_snapshot", ""))
        if cargo_mark and cargo_mark != "—":
            product = "{} / علامت بار: {}".format(product, cargo_mark)
        currency = row.get("currency", "IRT")
        broker_amount_minor = int(row.get("report_broker_commission_minor") or 0)
        broker_amount_display = (
            _amount_text(broker_amount_minor, currency) if broker_amount_minor else "—"
        )
        return (
            source_no, to_persian_digits(row.get("invoice_no_snapshot", "") or "—"),
            broker_invoice_rate_display(row), broker_amount_display,
            commission_contract_display(row)[1], sale_date,
            row.get("customer_name_snapshot", "") or "—", product, quantity,
            _amount_text(int(row.get("net_allocated_net_sale_minor", row.get("allocated_net_sale_minor", 0)) or 0), currency),
            _amount_text(int(row.get("net_commission_amount_minor", row.get("commission_amount_minor", 0)) or 0), currency),
        )

    @staticmethod
    def _owner_commission_values(row):
        quantity = _number_then_unit(
            row.get("net_sold_base_quantity", row.get("sold_base_quantity")),
            row.get("base_unit_name_snapshot"))
        source_no = to_persian_digits(
            row.get("consignment_no_snapshot") or row.get("source_document_no_snapshot", "") or "—")
        sale_date = to_persian_digits(row.get("invoice_jalali_date") or "")
        product = str(row.get("product_name_snapshot", "") or "—")
        cargo_mark = format_public_cargo_mark_display(row.get("cargo_mark_snapshot", ""))
        if cargo_mark and cargo_mark != "—":
            product = "{} / علامت بار: {}".format(product, cargo_mark)
        net_minor = int(row.get("net_allocated_net_sale_minor", row.get("allocated_net_sale_minor", 0)) or 0)
        gross_minor = int(row.get("allocated_gross_minor", row.get("allocated_net_sale_minor", net_minor)) or 0)
        discount_minor = int(row.get("discount_and_returns_minor", gross_minor - net_minor) or 0)
        commission_minor = int(row.get("net_commission_amount_minor", row.get("commission_amount_minor", 0)) or 0)
        currency = row.get("currency", "IRT")
        return (
            source_no, sale_date, product, quantity,
            row.get("returned_disposition_summary") or "—", commission_contract_display(row)[1],
            _amount_text(gross_minor, currency), _amount_text(discount_minor, currency),
            _amount_text(net_minor, currency), _amount_text(commission_minor, currency),
        )

    @diagnostic_timed("sales_commission_report", "refresh_commission_report", threshold_ms=200)
    def refresh(self, reload_data=True):
        generation = self._cancel_commission_render_jobs()
        self._search_refresh_job = None
        if reload_data or not self._commission_source_loaded:
            # This read is intentionally reserved for first load and the explicit
            # «به‌روزرسانی» action. Changing the owner filter only works on this
            # in-memory snapshot, avoiding a full database scan on every selection.
            self._cached_commission_entries = list(self.service.list_owner_commission_entries() or ())
            # Purchased stock is a store sale, not an owner-commission entry.
            # Keep it in a separate read-only projection used only by the internal
            # store tab; never insert it into the immutable owner-commission ledger.
            store_stock_reader = getattr(self.service, "list_store_owned_sales_report_rows", None)
            try:
                self._cached_store_stock_rows = list(store_stock_reader() or ()) if callable(store_stock_reader) else []
            except Exception:
                log_exception("sales_commission_report", "load_store_stock_rows_failed")
                self._cached_store_stock_rows = []
            self._cached_return_documents = (
                list(self.consignment_service.list_returns() or ())
                if self.consignment_service is not None else []
            )
            log_event("sales_commission_report", "commission_rows_loaded", count=len(self._cached_commission_entries))
            log_event("sales_commission_report", "store_stock_rows_loaded", count=len(self._cached_store_stock_rows))
            self._commission_source_loaded = True
        all_rows = list(self._cached_commission_entries or ())
        owner_labels = ["همه صاحبان بار"]
        owner_map = {"همه صاحبان بار": ""}
        owner_records = {}
        name_to_ids = {}
        for item in all_rows:
            owner_id = str(item.get("owner_party_id") or "")
            name = item.get("owner_name_snapshot") or "صاحب بار نامشخص"
            owner_records[owner_id] = name
            name_to_ids.setdefault(name, set()).add(owner_id)
        if self.consignment_service is not None:
            for returned in self._cached_return_documents:
                owner_id = str(returned.get("owner_party_id") or "")
                name = returned.get("owner_name_snapshot") or "صاحب بار نامشخص"
                owner_records[owner_id] = name
                name_to_ids.setdefault(name, set()).add(owner_id)
        for owner_id, name in owner_records.items():
            label = name if len(name_to_ids.get(name, ())) <= 1 else "{} ({})".format(name, owner_id[:6])
            owner_map[label] = owner_id
            if label not in owner_labels:
                owner_labels.append(label)
        current_owner = self.owner_var.get()
        self.owner_map = owner_map
        self.owner_combo.configure(values=owner_labels)
        if current_owner not in owner_map:
            self.owner_var.set("همه صاحبان بار")
        selected_owner_id = owner_map.get(self.owner_var.get(), "")
        query = self.search_var.get().strip()

        # Query commission/allocation data once, then filter the two views locally.
        # Internal search may include customer name and invoice number. The owner-facing
        # report must never be filtered by hidden customer fields, because even a filtered
        # subset could disclose private customer activity indirectly. Therefore the owner
        # tab searches only fields represented in that report's owner-safe allow-list.
        owner_filtered_rows = [row for row in all_rows if (
            not selected_owner_id or str(row.get("owner_party_id") or "") == selected_owner_id)]
        # Build the full internal ledger snapshot before applying the owner
        # filter. This includes purchase-owned stock rows and the immutable
        # consignment rows, allowing the invoice-level broker amount to be
        # allocated across all visible source rows exactly once.
        internal_rows = allocate_internal_broker_commission(
            list(all_rows) + list(self._cached_store_stock_rows or ())
        )
        store_rows = [row for row in internal_rows if (
            not selected_owner_id or str(row.get("owner_party_id") or "") == selected_owner_id)]
        log_event("sales_commission_report", "internal_store_rows_prepared", count=len(store_rows))
        owner_rows = _filter_owner_facing_commission_rows(all_rows, selected_owner_id, query)
        if query:
            store_rows = [row for row in store_rows if search_matches(
                query, row.get("owner_name_snapshot"), row.get("invoice_no_snapshot"),
                row.get("customer_name_snapshot"), row.get("product_name_snapshot"),
                row.get("invoice_broker_name_snapshot"), row.get("broker_name_snapshot"),
                row.get("product_code_snapshot"), row.get("source_document_no_snapshot"),
                row.get("consignment_no_snapshot"), row.get("waybill_reference_no_snapshot"),
                row.get("waybill_reference_no"), row.get("cargo_mark_snapshot"),
                row.get("invoice_warehouse_name_snapshot"))]
        store_rows.sort(key=lambda row: (
            str(row.get("invoice_gregorian_date") or ""),
            str(row.get("created_at") or ""),
            int(row.get("invoice_line_no_snapshot") or 0),
        ), reverse=True)

        self._store_rows = list(store_rows)
        self._owner_rows = list(owner_rows)
        # Owner selection used to redraw both full Treeviews—even the hidden tab.
        # For long ledgers this multiplied work and made the window look frozen.
        # Render only the selected tab now; the other view is prepared on demand.
        self._store_tree_dirty = True
        self._owner_tree_dirty = True
        if self.report_mode == "owner":
            self._queue_commission_tree_render(
                "owner", self.owner_tree, self._owner_rows, self._owner_commission_values, generation,
            )
        else:
            self._queue_commission_tree_render(
                "store", self.store_tree, self._store_rows, self._store_commission_values, generation,
            )

        # All summary/export/print operations use the rows of the currently selected
        # ledger. When in owner mode, this is strictly the owner-safe row list.
        self._update_current_report_context()
        self._refresh_owner_returns(generation=generation)

    def _update_current_report_context(self):
        """Recompute print/export context without another database read."""
        selected_owner_id = self.owner_map.get(self.owner_var.get(), "")
        rows = self._owner_rows if self.report_mode == "owner" else self._store_rows
        currency = rows[0].get("currency", "IRT") if rows else "IRT"
        summary = {
            "net": sum(int(row.get("net_allocated_net_sale_minor", row.get("allocated_net_sale_minor", 0)) or 0) for row in rows),
            "commission": sum(int(row.get("net_commission_amount_minor", row.get("commission_amount_minor", 0)) or 0) for row in rows),
            "payable": sum(int(row.get("net_owner_payable_minor", row.get("owner_payable_minor", 0)) or 0) for row in rows),
            "margin": sum(int(row.get("net_shop_margin_minor", row.get("shop_margin_minor", 0)) or 0) for row in rows),
            "gross": sum(int(row.get("allocated_gross_minor", row.get("allocated_net_sale_minor", 0)) or 0) for row in rows),
            "discount_return": sum(int(row.get("discount_and_returns_minor", 0) or 0) for row in rows),
            "broker_commission": sum(int(row.get("report_broker_commission_minor", 0) or 0) for row in rows) if self.report_mode == "store" else 0,
        }
        if self.report_mode == "owner" and not selected_owner_id:
            self.owner_report_hint_var.set(
                "جدول زیر اطلاعات مشتریان را نمایش نمی‌دهد؛ برای چاپ یا خروجی اختصاصی، یک صاحب بار را از فهرست بالا انتخاب کنید."
            )
        else:
            self.owner_report_hint_var.set("گزارش انتخاب‌شده فقط شامل فروش‌های همین صاحب بار است؛ نام و شناسه مشتریان در آن درج نمی‌شود."
                                           if self.report_mode == "owner" else "")
        self._current_rows = list(rows)
        self._current_summary = {
            "entries": len(rows), "net_sales_minor": summary["net"],
            "commission_minor": summary["commission"], "owner_payable_minor": summary["payable"],
            "shop_margin_minor": summary["margin"], "gross_sales_minor": summary["gross"],
            "discount_and_returns_minor": summary["discount_return"],
            "broker_commission_minor": summary["broker_commission"],
        }
        self._current_currency = currency

    def _report_title(self):
        owner = self.owner_var.get() or "همه صاحبان بار"
        if self.report_mode == "owner":
            return "گزارش حق‌العمل صاحب بار - {}".format(owner)
        return "دفتر حق‌العمل فروشگاه - {}".format(owner)

    def _selected_owner_id(self):
        return str(self.owner_map.get(self.owner_var.get(), "") or "")

    def _require_owner_for_external_report(self):
        if self.report_mode == "owner" and not self._selected_owner_id():
            messagebox.showwarning(
                "گزارش صاحب بار",
                "برای تهیه گزارش قابل ارسال، ابتدا فقط یک صاحب بار را انتخاب کنید.",
                parent=self.top.winfo_toplevel(),
            )
            return False
        return True

    def _refresh_owner_returns(self, generation=None):
        if not hasattr(self, "return_tree"):
            return
        if generation is None:
            generation = self._commission_render_generation
        values_rows = []
        if self.consignment_service is None:
            self._queue_commission_tree_render(
                "returns", self.return_tree, (), lambda row: row, generation,
            )
            return
        owner_id = self._selected_owner_id()
        # The owner-facing on-screen table contains no owner or customer names,
        # so anonymized rows can be reviewed for all owners. Printing/exporting
        # still requires a single selected owner and remains protected elsewhere.
        documents = list(getattr(self, "_cached_return_documents", ()) or ())
        if owner_id:
            documents = [doc for doc in documents if str(doc.get("owner_party_id") or "") == owner_id]
        for doc in documents:
            if self.search_var.get().strip():
                if self.report_mode == "owner":
                    haystack = " ".join([doc.get("document_no", ""), doc.get("consignment_document_no", ""),
                        " ".join(str(x.get("product_name_snapshot", "")) + " " + str(x.get("cargo_mark_snapshot", "")) for x in doc["lines"])])
                else:
                    haystack = " ".join([doc.get("owner_name_snapshot", ""), doc.get("document_no", ""),
                        " ".join(str(x.get("reason", "")) + " " + str(x.get("product_name_snapshot", "")) for x in doc["lines"])])
                if self.search_var.get().strip() not in haystack:
                    continue
            for line in doc["lines"]:
                return_first_value = (
                    str(doc.get("status") or "ثبت‌شده").strip()
                    if self.report_mode == "owner" and str(doc.get("status") or "ثبت‌شده").strip() in {
                        "پیش‌نویس", "ثبت‌شده", "ثبت شده", "تأییدشده", "تاییدشده", "نهایی", "لغوشده", "لغو شده"
                    } else ("ثبت‌شده" if self.report_mode == "owner" else line.get("reason", ""))
                )
                values_rows.append((return_first_value,
                    "{} × {}".format(line.get("package_type_snapshot", ""), to_persian_digits(line.get("package_count", ""))),
                    rtl_quantity_text(to_persian_digits(line.get("returned_delivery_quantity", "")),
                                      line.get("delivery_unit_name_snapshot", "")),
                    "{} / {}".format(line.get("product_name_snapshot", ""), rtl_widget_text(format_public_cargo_mark_display(line.get("cargo_mark_snapshot", "")))),
                    to_persian_digits(doc.get("jalali_date", "") + " " + doc.get("return_time", "")),
                    to_persian_digits(doc.get("document_no", ""))))
        self._queue_commission_tree_render(
            "returns", self.return_tree, values_rows, lambda row: row, generation,
        )

    def print_report(self):
        if not self._require_owner_for_external_report():
            return
        rows = list(self._current_rows)
        report_mode = self.report_mode
        owner_label = self.owner_var.get() or "همه صاحبان بار"
        try:
            html_doc = build_sales_commission_report_html(
                rows, self._current_summary, self.theme_name,
                owner_label=owner_label, currency=getattr(self, "_current_currency", "IRT"),
                report_mode=report_mode,
            )
            returned_docs = self.consignment_service.list_returns(
                owner_party_id=self._selected_owner_id()
            ) if self.consignment_service is not None else []
            if returned_docs:
                extra = render_return_report_section(returned_docs, owner_safe=(report_mode == "owner"))
                html_doc = html_doc.replace("</body>", extra + "</body>")
            path = Path(tempfile.gettempdir()) / "RasmeKasebi" / "print" / (
                "{}_{}.html".format("owner_commission" if report_mode == "owner" else "store_commission",
                                    uuid.uuid4().hex[:10]))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(html_doc, encoding="utf-8")
            open_local_html_file(path)
        except Exception as exc:
            messagebox.showerror("چاپ دفتر حق‌العمل", str(exc), parent=self.top.winfo_toplevel())

    def export_report(self):
        if not self._require_owner_for_external_report():
            return
        rows = list(self._current_rows)
        currency = getattr(self, "_current_currency", "IRT")
        report_mode = self.report_mode
        owner_label = self.owner_var.get() or "همه صاحبان بار"
        try:
            headers, output = build_sales_commission_report_excel_data(
                rows, self._current_summary, currency, report_mode=report_mode,
            )
            path = filedialog.asksaveasfilename(
                parent=self.top.winfo_toplevel(), title="خروجی دفتر حق‌العمل",
                defaultextension=".xlsx", filetypes=(("فایل صفحه‌گسترده", "*.xlsx"),),
                initialfile=(("گزارش_صاحب_بار_{}" if report_mode == "owner" else "دفتر_حق‌العمل_فروشگاه_{}")
                             .format(owner_label.replace(" ", "_").replace("/", "_")) + ".xlsx"),
            )
            if not path:
                return
            footer = FOOTER_EXCEL_TEXT + " | {} | تعداد ردیف: {}".format(
                self._report_title(), to_persian_digits(len(rows)))
            sheets = [{"title": "گزارش صاحب بار" if report_mode == "owner" else "دفتر فروشگاه",
                       "headers": headers, "rows": output, "footer_text": footer}]
            returned_docs = self.consignment_service.list_returns(
                owner_party_id=self._selected_owner_id()
            ) if self.consignment_service is not None else []
            return_headers = (
                ("شماره سند عودت", "شماره محموله / بارنامه", "تاریخ و ساعت", "شرح کالا",
                 "مقدار برگشتی", "وزن کل عودت (کیلوگرم)", "نوع و تعداد بسته", "وضعیت")
                if report_mode == "owner" else
                ("شماره سند عودت", "شماره محموله / بارنامه", "تاریخ و ساعت", "شرح کالا",
                 "مقدار برگشتی", "وزن کل عودت (کیلوگرم)", "نوع و تعداد بسته", "علت عودت")
            )
            return_rows = []
            for returned in returned_docs:
                for line in returned.get("lines", []):
                    quantity_text = rtl_quantity_text(
                        to_persian_digits(line.get("returned_delivery_quantity", "")),
                        line.get("delivery_unit_name_snapshot", ""),
                    )
                    weight_value = line.get("net_weight_kg")
                    return_rows.append((
                        to_persian_digits(returned.get("document_no", "")),
                        to_persian_digits(returned.get("consignment_document_no", "") or "—"),
                        to_persian_digits(returned.get("jalali_date", "") + " " + returned.get("return_time", "")),
                        line.get("product_name_snapshot", "") or "—",
                        quantity_text,
                        _number_then_unit(weight_value, "کیلوگرم") if weight_value not in (None, "") else "—",
                        "{} × {}".format(line.get("package_type_snapshot", "") or "—",
                                         to_persian_digits(line.get("package_count", ""))),
                        ((str(returned.get("status") or "ثبت‌شده").strip()
                          if str(returned.get("status") or "ثبت‌شده").strip() in {
                              "پیش‌نویس", "ثبت‌شده", "ثبت شده", "تأییدشده", "تاییدشده", "نهایی", "لغوشده", "لغو شده"
                          } else "ثبت‌شده") if report_mode == "owner" else (line.get("reason", "") or "—")),
                    ))
            if return_rows:
                sheets.append({"title": "عودت محموله", "headers": return_headers,
                               "rows": return_rows, "footer_text": footer})
            if len(sheets) > 1:
                write_xlsx_multi(path, sheets, self.colors, footer_text=footer)
            else:
                write_xlsx(path, sheets[0]["title"], headers, output, self.colors, footer_text=footer)
            with zipfile.ZipFile(path) as workbook:
                if workbook.testzip():
                    raise ValueError("ساختار فایل اکسل معتبر نیست.")
            messagebox.showinfo("خروجی دفتر حق‌العمل", "گزارش ذخیره شد. تعداد ستون‌های جدول اصلی: {}\n{}".format(to_persian_digits(len(headers)), path),
                                parent=self.top.winfo_toplevel())
        except Exception as exc:
            messagebox.showerror("خروجی دفتر حق‌العمل", str(exc), parent=self.top.winfo_toplevel())



class SalesWarehouseStockPickerDialog(object):
    """Choose a sellable product from the selected warehouse's live stock sources.

    One row represents one traceable stock source. Repeated product names are
    intentional when a product exists in several consignments or supplier lots.
    The table layout is responsive: source/owner identifiers get more room than
    the product title, while the unit is shown together with the balance to avoid
    a redundant narrow column.
    """
    TABLE_COLUMNS = ("balance", "mark", "owner", "source", "source_type", "grade", "code", "product")
    @staticmethod
    def table_column_layout(dialog_width):
        """Return a compact, responsive column layout for the actual dialog width."""
        table_width = max(680, min(1180, int(dialog_width or 1200) - 38))
        proportions = (
            ("balance", 16), ("mark", 9), ("owner", 18), ("source", 19),
            ("source_type", 8), ("grade", 7), ("code", 9), ("product", 14),
        )
        widths = {}
        used = 0
        for index, (column, share) in enumerate(proportions):
            if index == len(proportions) - 1:
                width = table_width - used
            else:
                width = int(round(table_width * share / 100.0))
                used += width
            widths[column] = width
        return table_width, widths

    @staticmethod
    def collect_sellable_choices(sales_service, catalog_service, warehouse_id):
        warehouse_id = str(warehouse_id or "")
        if not warehouse_id:
            raise ValueError("انبار انتخاب‌شده شناسه معتبر ندارد.")
        products = catalog_service.list_products(active_only=True)
        product_map = {str(item.get("id")): item for item in products}
        inventory = sales_service.inventory_service
        sources = [dict(row) for row in inventory.list_balances(warehouse_id=warehouse_id, include_zero=False)
                   if row.get("stock_state") == "قابل برداشت" and Decimal(str(row.get("balance") or "0")) > 0
                   and str(row.get("product_id") or "") in product_map]
        # The stock picker reads raw rows from inventory.sqlite3, while the
        # original mark for older purchase lots may only exist in purchases.sqlite3
        # and consignment marks may only exist in consignments.sqlite3. Resolve
        # the mark through SalesService before rendering or returning the choice;
        # otherwise _choose_product() receives an empty cargo_mark and the
        # readonly invoice field remains blank even though the source document
        # has a mark.
        resolve_mark = getattr(sales_service, "_resolve_source_cargo_mark", None)
        if callable(resolve_mark):
            for source in sources:
                source["cargo_mark"] = resolve_mark(
                    source, source.get("source_type", ""), source.get("source_line_id", ""),
                ) or ""
        return products, product_map, sources

    @staticmethod
    def ask(parent, sales_service, catalog_service, warehouse, font_family, theme_name):
        colors = theme_colors(theme_name)
        warehouse_id = str(warehouse.get("id") or "")
        products, product_map, sources = SalesWarehouseStockPickerDialog.collect_sellable_choices(
            sales_service, catalog_service, warehouse_id,
        )
        sources.sort(key=lambda row: (
            str(row.get("source_document_date") or ""), str(row.get("source_document_created_at") or ""),
            str(row.get("source_document_no") or ""), str(row.get("product_name") or ""),
        ), reverse=True)
        if not sources:
            raise ValueError("در انبار «{}» موجودی قابل برداشت فعالی برای کالاها ثبت نشده است.".format(warehouse.get("name", "")))
        top = tk.Toplevel(parent)
        enable_rtl_keyboard_navigation(top)
        top.title("انتخاب کالا از موجودی انبار {}".format(warehouse.get("name", "")))
        top.configure(bg=colors["background"])
        applied_geometry = fit_toplevel_to_screen(top, 1200, 650, min_width=820, min_height=480)
        dialog_width = applied_geometry[0] if applied_geometry else 1200
        table_width, column_widths = SalesWarehouseStockPickerDialog.table_column_layout(dialog_width)
        top.transient(parent.winfo_toplevel())
        top.grab_set()
        result = {"value": None}
        tk.Label(top, text="انبار {}  |  هر ردیف یک منبع موجودی مستقل است؛ اگر کالا چند محموله دارد، هر محموله جداگانه نمایش داده می‌شود.".format(
            warehouse.get("name", "")), bg=colors["accent_soft"], fg=colors["navy"],
            font=(font_family, 9, "bold"), anchor="e", justify="right", wraplength=1050).pack(
                fill="x", padx=10, pady=(9, 5), ipady=4)
        search_host = tk.Frame(top, bg=colors["background"])
        search_host.pack(fill="x", padx=10, pady=3)
        tk.Label(search_host, text="جست‌وجوی کالا، کد، صاحب بار، تأمین‌کننده، علامت بار یا شماره محموله",
                 bg=colors["background"], fg=colors["text"], font=(font_family, 8, "bold")).pack(side="right", padx=4)
        search_var = tk.StringVar(value="")
        search_entry = ttk.Entry(search_host, textvariable=search_var, justify="right", width=42, font=(font_family, 9))
        search_entry.pack(side="right", padx=4, ipady=2)
        bind_persian_input(search_entry, live=False)
        host = tk.Frame(top, bg=colors["background"])
        host.pack(fill="both", expand=True, padx=9, pady=4)
        host.grid_rowconfigure(0, weight=1); host.grid_columnconfigure(0, weight=1)
        # The unit is intentionally included with the balance (for example,
        # "۴۸۰ کیلوگرم"). Keeping a separate unit column duplicated information
        # and forced the product name/source columns off-screen.
        columns = SalesWarehouseStockPickerDialog.TABLE_COLUMNS
        style, _ = configure_kodkhoda_treeview(top, font_family, theme_name, "SalesWarehouseStock")
        tree_style = ttk.Style(top)
        tree_style.configure(style, font=(font_family, 8), rowheight=26)
        tree_style.configure(style + ".Heading", font=(font_family, 8, "bold"), padding=(3, 2))
        tree = ttk.Treeview(host, columns=columns, show="headings", style=style, selectmode="browse")
        configure_kodkhoda_tree_rows(tree, theme_name)
        heads = {"balance":"موجودی قابل فروش", "mark":"علامت بار",
                 "owner":"صاحب بار / تأمین‌کننده", "source":"شماره محموله / سند ورود",
                 "source_type":"نوع موجودی", "grade":"درجه", "code":"کد کالا", "product":"نام کالا"}
        for col in columns:
            width = column_widths[col]
            tree.heading(col, text=heads[col], anchor="e")
            # The product-name column is visually rightmost in the RTL table.
            # Allow it to absorb any remaining viewport width so no blank band
            # appears beside the product title on wide screens.
            tree.column(col, width=width, minwidth=max(52, int(width * 0.72)),
                        anchor="e", stretch=(col == "product"))
        ys = ttk.Scrollbar(host, orient="vertical", command=tree.yview)
        xs = ttk.Scrollbar(host, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        tree.grid(row=0, column=0, sticky="nsew"); ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        bind_mousewheel_scrolling(tree, scope_widget=host)
        source_by_id = {str(row.get("id")): row for row in sources}
        product_by_id = {str(item.get("id")): item for item in products}
        status_var = tk.StringVar(value="تعداد منابع موجودی: {}".format(to_persian_digits(len(sources))))
        tk.Label(top, textvariable=status_var, bg=colors["background"], fg=colors["muted"],
                 font=(font_family, 8), anchor="e").pack(fill="x", padx=12, pady=2)
        def source_label(row):
            return row.get("consignment_no") or row.get("source_document_no") or "بدون شماره"
        def render(*_args):
            for iid in tree.get_children(""):
                tree.delete(iid)
            query = search_var.get().strip()
            visible = 0
            for row in sources:
                product = product_by_id.get(str(row.get("product_id")), {})
                if query and not search_matches(query, product.get("name"), product.get("product_code"),
                                                row.get("owner_name"), row.get("supplier_name"),
                                                row.get("cargo_mark"), row.get("consignment_no"),
                                                row.get("source_document_no"), row.get("grade"),
                                                row.get("source_type")):
                    continue
                iid = str(row.get("id"))
                mark = rtl_widget_text(format_cargo_mark_display(row.get("cargo_mark") or "علامت ثبت نشده"))
                tree.insert("", "end", iid=iid, values=(
                    _number_then_unit(row.get("balance"), row.get("base_unit_name", product.get("base_unit_name", ""))),
                    mark, row.get("owner_name") or row.get("supplier_name") or "فروشگاه", source_label(row),
                    inventory_source_display_name(row.get("source_type", "")), row.get("grade", ""),
                    row.get("product_code", product.get("product_code", "")), product.get("name", row.get("product_name", "")),
                ))
                visible += 1
            status_var.set("انبار {}  |  منابع قابل برداشت: {}  |  جست‌وجو با نام کالا یا مشخصات محموله".format(
                warehouse.get("name", ""), to_persian_digits(visible)))
        search_var.trace_add("write", render)
        render()
        detail_wrap = max(620, min(1140, int(dialog_width) - 70))
        details_var = tk.StringVar(value=(
            "یک ردیف را انتخاب کنید تا مشخصات کامل کالا، صاحب بار، علامت بار، شماره محموله و موجودی نمایش داده شود."
        ))
        details_label = tk.Label(top, textvariable=details_var, bg=colors["surface"], fg=colors["navy"],
                 font=(font_family, 8), anchor="e", justify="right", wraplength=detail_wrap)
        details_label.pack(fill="x", padx=10, pady=3, ipady=5)
        def selected_row():
            ids = tree.selection()
            return source_by_id.get(ids[0]) if ids else None
        def show_detail(_event=None):
            row = selected_row()
            if not row:
                return
            product = product_by_id.get(str(row.get("product_id")), {})
            details_var.set(
                "کالا {}  |  کد کالا {}  |  درجه: {}\n"
                "صاحب بار / تأمین‌کننده {}  |  علامت بار: {}\n"
                "شماره محموله / سند ورود: {}  |  نوع موجودی {}  |  موجودی قابل برداشت: {}".format(
                    product.get("name", row.get("product_name", "")), product.get("product_code", ""),
                    row.get("grade") or "—",
                    row.get("owner_name") or row.get("supplier_name") or "فروشگاه",
                    rtl_widget_text(format_cargo_mark_display(row.get("cargo_mark") or "علامت ثبت نشده")),
                    source_label(row), inventory_source_display_name(row.get("source_type", "")),
                    _number_then_unit(row.get("balance"), row.get("base_unit_name", product.get("base_unit_name", ""))),
                )
            )
        tree.bind("<<TreeviewSelect>>", show_detail, add="+")
        def choose():
            row = selected_row()
            if not row:
                messagebox.showinfo("انتخاب کالا", "ابتدا یک ردیف موجودی را انتخاب کنید.", parent=top)
                return
            product = product_by_id.get(str(row.get("product_id")))
            if not product:
                messagebox.showwarning("انتخاب کالا", "کالای مربوط به این منبع در فهرست فعال کالاها پیدا نشد.", parent=top)
                return
            base_unit = product.get("base_unit_name") or row.get("base_unit_name", "")
            label = "{} | موجودی {}: {} | {}: {} | علامت: {}".format(
                product.get("name", "کالا"), warehouse.get("name", "انبار"),
                _number_then_unit(row.get("balance"), base_unit),
                "محموله" if row.get("source_type") == "امانی" else "سند ورود",
                source_label(row), rtl_widget_text(format_cargo_mark_display(row.get("cargo_mark") or "علامت ثبت نشده")))
            result["value"] = {"product": product, "source_id": str(row.get("id")),
                               "source": row, "display_label": label}
            top.destroy()
        actions = tk.Frame(top, bg=colors["background"])
        actions.pack(fill="x", padx=10, pady=7)
        select_source_button = tk.Button(
            actions, text="انتخاب این کالا و منبع", command=choose,
            relief="flat", font=(font_family, 9, "bold"), padx=12, pady=4,
        )
        style_source_selection_button(select_source_button)
        select_source_button.pack(side="right", padx=4)
        tk.Button(actions, text="انصراف", command=top.destroy, bg=colors["surface"], fg=colors["text"],
                  relief="solid", font=(font_family, 8), padx=10, pady=4).pack(side="left", padx=4)
        tree.bind("<Double-1>", lambda _e: choose(), add="+")
        search_entry.focus_set()
        top.wait_window()
        return result["value"]


def _parse_manual_source_allocation_quantity(raw_value):
    """Validate the optional UI field before changing any source allocation.

    An untouched allocation entry is a normal user action, not a Decimal
    parsing error. Return a clear Persian validation message and leave the
    dialog open so the user can enter a quantity.
    """
    normalized = to_standard_decimal_text(raw_value)
    if not normalized:
        raise ValueError("مقدار تخصیص را وارد کنید؛ سپس «ثبت تخصیص برای منبع» را بزنید.")
    try:
        quantity = Decimal(normalized)
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("مقدار تخصیص باید یک عدد معتبر باشد؛ لطفاً مقدار را بررسی کنید.")
    if not quantity.is_finite():
        raise ValueError("مقدار تخصیص باید یک عدد متناهی و معتبر باشد.")
    if quantity <= 0:
        raise ValueError("مقدار تخصیص باید بیشتر از صفر باشد.")
    return quantity


def _manual_allocation_replacement_candidate(allocations, selected_source_id, quantity, needed_quantity):
    """Return the previous source id to replace when reassigning a full line.

    The picker preloads an existing assignment. If it already allocates the
    entire line to one source, registering the same full quantity on a
    different source must replace that assignment rather than append a second
    full amount (for example, 2 of 1). Partial splits remain supported: reduce
    the old source quantity first, then assign the remainder to another source.
    """
    selected_source_id = str(selected_source_id)
    needed = Decimal(str(needed_quantity))
    new_quantity = Decimal(str(quantity))
    existing = {}
    for key, value in (allocations or {}).items():
        item = dict(value or {})
        try:
            item_quantity = Decimal(str(item.get("base_quantity") or "0"))
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError("مقدار تخصیص قبلی معتبر نیست؛ ابتدا تخصیص‌های قبلی را بررسی کنید.")
        if not item_quantity.is_finite() or item_quantity < 0:
            raise ValueError("مقدار تخصیص قبلی معتبر نیست؛ ابتدا تخصیص‌های قبلی را بررسی کنید.")
        if item_quantity > 0:
            existing[str(key)] = item_quantity

    previous_total = sum(existing.values(), Decimal("0"))
    selected_previous = existing.get(selected_source_id, Decimal("0"))
    projected_total = previous_total - selected_previous + new_quantity
    if projected_total <= needed:
        return None

    # Common correction: one already-complete source is being changed to a
    # different source for exactly the same required quantity.
    if (
        len(existing) == 1
        and selected_source_id not in existing
        and previous_total == needed
        and new_quantity == needed
    ):
        return next(iter(existing))

    raise ValueError(
        "جمع تخصیص با مقدار جدید از مقدار موردنیاز بیشتر می‌شود. "
        "این ردیف قبلاً {} از {} واحد پایه تخصیص دارد. "
        "برای جایگزینی کامل، همان مقدار کل را از منبع جدید ثبت کنید؛ "
        "برای تقسیم بین چند منبع، ابتدا مقدار تخصیص قبلی را کاهش دهید یا آن را حذف کنید.".format(
            _number_text(previous_total), _number_text(needed)
        )
    )


def _manual_allocation_summary_text(allocations, needed_quantity, unit_name):
    """Display allocated quantity and number of assigned sources distinctly."""
    quantities = [
        Decimal(str((row or {}).get("base_quantity") or "0"))
        for row in (allocations or {}).values()
    ]
    positive = [quantity for quantity in quantities if quantity > 0]
    total = sum(positive, Decimal("0"))
    needed = Decimal(str(needed_quantity))
    unit_label = unit_name or "واحد پایه"
    return "مقدار تخصیص‌یافته: {} از {} {} | تعداد منابع: {}".format(
        _number_text(total), _number_text(needed), unit_label, _number_text(len(positive))
    )


def _manual_consignment_picker_plan(prepared_allocations, needed_quantity):
    """Plan what the manual consignment picker edits without hiding the action.

    If the line already contains a consignment portion, let the user reselect
    that portion while preserving the separately auto-assigned purchased stock.
    If purchased stock currently covers the whole line, an explicit click on the
    manual consignment action opens a full-line picker so that choice can replace
    the automatic purchase assignment. Otherwise, ask only for the unfilled part.
    """
    needed = Decimal(str(needed_quantity or "0"))
    prepared = [dict(row or {}) for row in (prepared_allocations or ())]
    consigned = [row for row in prepared
                 if str(row.get("source_type_snapshot") or row.get("source_type") or "") == "امانی"]
    purchased = [row for row in prepared
                 if str(row.get("source_type_snapshot") or row.get("source_type") or "") != "امانی"]
    consigned_total = sum((Decimal(str(row.get("base_quantity") or "0")) for row in consigned), Decimal("0"))
    prepared_total = sum((Decimal(str(row.get("base_quantity") or "0")) for row in prepared), Decimal("0"))
    if consigned_total > 0:
        return consigned_total, consigned, purchased
    if needed > 0 and prepared_total >= needed:
        # An explicit manual selection takes precedence over auto-allocated
        # purchases; keep the old automatic allocations untouched on Cancel.
        return needed, [], []
    return max(Decimal("0"), needed - prepared_total), [], prepared


class SalesSourceAllocationDialog(object):
    """Manual split of one sales line across one or more sellable stock sources."""
    @staticmethod
    def ask(parent, service, line, warehouse_id, font_family, theme_name,
            permissions=(), actor_user_id="", provisional=False, preferred_source_ids=()):
        colors = theme_colors(theme_name)
        permissions = set(permissions or ())
        needed = Decimal(str(line.get("base_quantity") or "0"))
        if needed <= 0:
            raise ValueError("مقدار این ردیف به واحد پایه قابل تبدیل نیست؛ واحد فروش یا ضریب تبدیل کالا را اصلاح کنید.")
        all_sources = service.get_sellable_sources(line.get("product_id"), warehouse_id)
        sources = [row for row in all_sources if row.get("source_type") == "امانی"]
        if not sources:
            raise ValueError(
                "موجودی خریداری‌شده فروشگاه در تخصیص دستی نمایش داده نمی‌شود و به‌صورت خودکار به تأمین‌کننده همان خرید منتسب می‌شود؛ برای این مقدار محموله امانی قابل تخصیص پیدا نشد."
            )
        top = tk.Toplevel(parent)
        enable_rtl_keyboard_navigation(top)
        top.title("انتخاب محموله / منبع موجودی برای ردیف فروش")
        top.configure(bg=colors["background"])
        fit_toplevel_to_screen(top, 940, 590, min_width=700, min_height=420)
        top.transient(parent.winfo_toplevel())
        top.grab_set()
        result = {"value": None}
        allocations = {
            str(row.get("source_id")): dict(row)
            for row in (line.get("allocations") or ())
            if row.get("source_type_snapshot") == "امانی"
        }
        tk.Label(top, text="کالا {} | مقدار موردنیاز: {} {}".format(
            line.get("product_name_snapshot", ""), _number_text(needed), line.get("base_unit_name_snapshot", "")),
            bg=colors["background"], fg=colors["navy"], font=(font_family, 10, "bold"), anchor="e").pack(fill="x", padx=10, pady=(8, 3))
        if provisional:
            tk.Label(top, text="تخصیص پیشنهادی پیش‌فاکتور است؛ موجودی کسر یا رزرو نمی‌شود و هنگام قطعی‌سازی فاکتور دوباره کنترل خواهد شد.",
                     bg=colors["accent_soft"], fg=colors["navy"], font=(font_family, 8, "bold"),
                     anchor="e", justify="right", wraplength=900).pack(fill="x", padx=10, pady=(1, 5), ipady=4)
        search_host = tk.Frame(top, bg=colors["background"])
        search_host.pack(fill="x", padx=10, pady=(2, 3))
        tk.Label(search_host, text="جست‌وجوی محموله، صاحب بار یا علامت بار", bg=colors["background"],
                 fg=colors["text"], font=(font_family, 8, "bold")).pack(side="right", padx=4)
        search_var = tk.StringVar(value="")
        search_entry = ttk.Entry(search_host, textvariable=search_var, justify="right", width=34, font=(font_family, 9))
        search_entry.pack(side="right", padx=4, ipady=2)
        bind_persian_input(search_entry, live=False)
        host = tk.Frame(top, bg=colors["background"]); host.pack(fill="both", expand=True, padx=9, pady=4)
        cols = ("assigned", "balance", "contract", "grade", "mark", "owner", "source", "type")
        style, _ = configure_kodkhoda_treeview(top, font_family, theme_name, "SalesAlloc")
        tree = ttk.Treeview(host, columns=cols, show="headings", style=style, selectmode="browse")
        configure_kodkhoda_tree_rows(tree, theme_name)
        heads = {"assigned":"مقدار تخصیص", "balance":"مانده قابل برداشت", "contract":"قرارداد حق‌العمل",
                 "grade":"درجه کالا", "mark":"علامت بار", "owner":"صاحب بار / تأمین‌کننده",
                 "source":"شماره محموله / سند ورود", "type":"نوع موجودی"}
        widths = {"assigned":120, "balance":140, "contract":155, "grade":95, "mark":105,
                  "owner":165, "source":175, "type":100}
        for col in cols:
            tree.heading(col, text=heads[col], anchor="e")
            tree.column(col, width=widths[col], minwidth=70, anchor="e", stretch=col in ("owner", "source"))
        ys = ttk.Scrollbar(host, orient="vertical", command=tree.yview)
        xs = ttk.Scrollbar(host, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        tree.grid(row=0, column=0, sticky="nsew"); ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        host.grid_rowconfigure(0, weight=1); host.grid_columnconfigure(0, weight=1)
        bind_mousewheel_scrolling(tree, scope_widget=host)
        source_map = {str(row["source_id"]): row for row in sources}
        selection_info = tk.StringVar(value="برای مشاهده جزئیات، یک محموله را از جدول انتخاب کنید.")
        def source_display_no(row):
            return row.get("consignment_no") or row.get("source_document_no") or "بدون شماره"
        def render_sources(*_args):
            current = tree.selection()
            selected_id = current[0] if current else ""
            for iid in tree.get_children(""):
                tree.delete(iid)
            query = search_var.get().strip()
            for row in sources:
                if query and not search_matches(query, row.get("consignment_no"), row.get("source_document_no"),
                                                row.get("owner_name"), row.get("supplier_name"),
                                                row.get("cargo_mark"), row.get("grade"),
                                                row.get("source_type"), row.get("product_name")):
                    continue
                sid = str(row["source_id"]); old = allocations.get(sid, {})
                tree.insert("", "end", iid=sid, values=(
                    _number_then_unit(old.get("base_quantity", "0"), row.get("base_unit_name", line.get("base_unit_name_snapshot", ""))),
                    _number_then_unit(row.get("balance"), row.get("base_unit_name", line.get("base_unit_name_snapshot", ""))),
                    row.get("commission_mode", "—"), row.get("grade", ""),
                    rtl_widget_text(format_cargo_mark_display(row.get("cargo_mark") or ("ثبت نشده" if row.get("source_type") == "امانی" else "موجودی فروشگاه"))),
                    row.get("owner_name") or row.get("supplier_name") or "فروشگاه",
                    source_display_no(row), inventory_source_display_name(row.get("source_type", ""))))
            if selected_id and tree.exists(selected_id):
                tree.selection_set(selected_id)
                tree.focus(selected_id)
            if not tree.get_children(""):
                empty = "محموله یا منبعی با این مشخصات پیدا نشد. فیلتر را تغییر دهید."
                selection_info.set(empty)
        search_var.trace_add("write", render_sources)
        render_sources()
        entry_host = tk.Frame(top, bg=colors["background"]); entry_host.pack(fill="x", padx=10, pady=6)
        value_var = tk.StringVar(value="")
        tk.Label(entry_host, text="مقدار تخصیص به واحد پایه", bg=colors["background"], fg=colors["text"], font=(font_family, 8, "bold")).pack(side="right", padx=4)
        amount_entry = ttk.Entry(entry_host, textvariable=value_var, justify="right", width=16, font=(font_family, 9))
        amount_entry.pack(side="right", padx=4)
        bind_persian_input(amount_entry, live=False)
        def selected_source():
            ids = tree.selection()
            return source_map.get(ids[0]) if ids else None
        tk.Label(top, textvariable=selection_info, bg=colors["surface"], fg=colors["navy"],
                 font=(font_family, 8, "bold"), anchor="e", justify="right", wraplength=900).pack(
                     fill="x", padx=10, pady=(1, 3), ipady=3)
        def select_row(_event=None):
            row = selected_source()
            if row:
                old = allocations.get(str(row["source_id"]), {})
                value_var.set(to_persian_digits(str(old.get("base_quantity", ""))))
                parts = ["شماره محموله: {}".format(source_display_no(row)),
                         "صاحب بار / تأمین‌کننده {}".format(row.get("owner_name") or row.get("supplier_name") or "فروشگاه"),
                         "علامت بار: {}".format(rtl_widget_text(format_cargo_mark_display(row.get("cargo_mark") or "ثبت نشده"))),
                         "درجه: {}".format(row.get("grade") or "ثبت نشده"),
                         "موجودی قابل برداشت: {}".format(_number_then_unit(row.get("balance"), row.get("base_unit_name", "")))]
                selection_info.set("  |  ".join(parts))
        tree.bind("<<TreeviewSelect>>", select_row, add="+")
        preferred_candidates = list(allocations.keys()) + [str(item) for item in (preferred_source_ids or ())]
        preferred_source = next((str(row.get("source_id")) for row in sources
                                 if str(row.get("source_id")) in preferred_candidates and
                                 tree.exists(str(row.get("source_id")))), None)
        if preferred_source:
            tree.selection_set(preferred_source)
            tree.focus(preferred_source)
            select_row()
        elif tree.get_children(""):
            first_source = tree.get_children("")[0]
            tree.selection_set(first_source)
            tree.focus(first_source)
            select_row()
        def put_allocation():
            row = selected_source()
            if not row:
                messagebox.showinfo("تخصیص منبع", "ابتدا منبع موجودی را انتخاب کنید.", parent=top)
                return False
            # Validate the empty field explicitly before reading the balance or
            # mutating the in-memory allocations. Empty input must never leak a
            # Decimal/ConversionSyntax exception to the user.
            try:
                qty = _parse_manual_source_allocation_quantity(value_var.get())
            except ValueError as exc:
                user_message = str(exc) or "مقدار تخصیص را وارد کنید."
                selection_info.set(user_message)
                messagebox.showwarning("مقدار تخصیص", user_message, parent=top)
                # Restore focus only after the warning closes so the user can
                # type immediately without having to click the amount field.
                try:
                    top.lift()
                    amount_entry.focus_set()
                    amount_entry.selection_range(0, "end")
                except tk.TclError:
                    pass
                return False
            try:
                balance_text = to_standard_decimal_text(row.get("balance", ""))
                if not balance_text:
                    raise ValueError("ماندهٔ قابل برداشت این منبع مشخص نیست؛ اطلاعات موجودی را بررسی کنید.")
                balance = Decimal(balance_text)
                if not balance.is_finite() or balance < 0:
                    raise ValueError("ماندهٔ قابل برداشت این منبع معتبر نیست؛ اطلاعات موجودی را بررسی کنید.")
                if qty > balance:
                    raise ValueError("مقدار تخصیص از ماندهٔ قابل برداشت این منبع بیشتر است.")
                sid = str(row["source_id"])
                replaced_source_id = _manual_allocation_replacement_candidate(
                    allocations, sid, qty, needed,
                )
                if replaced_source_id:
                    allocations.pop(replaced_source_id, None)
                    if tree.exists(replaced_source_id):
                        tree.set(replaced_source_id, "assigned", "۰")
                allocations[sid] = {"source_id": sid, "base_quantity": str(qty),
                    "owner_name_snapshot": row.get("owner_name", ""),
                    "owner_party_id_snapshot": row.get("owner_party_id", ""),
                    "source_type_snapshot": row.get("source_type", ""),
                    "cargo_mark_snapshot": row.get("cargo_mark", ""),
                    "source_document_no_snapshot": row.get("source_document_no", "") or row.get("consignment_no", ""),
                    "consignment_no_snapshot": row.get("consignment_no", ""),
                    "consignment_id_snapshot": row.get("consignment_id", ""),
                    "source_line_id_snapshot": row.get("source_line_id", ""),
                    "commission_mode": row.get("commission_mode", ""),
                    "commission_value": row.get("commission_value", ""),
                    "commission_unit_name_snapshot": row.get("commission_unit_name", ""),
                    "commission_factor_to_base": row.get("commission_factor_to_base", "")}
                tree.set(sid, "assigned", _number_then_unit(qty, row.get("base_unit_name", line.get("base_unit_name_snapshot", ""))))
                if replaced_source_id:
                    selection_info.set("تخصیص کامل منبع قبلی با منبع جدید جایگزین شد.")
                else:
                    selection_info.set("مقدار تخصیص این منبع ثبت شد.")
                return True
            except (InvalidOperation, TypeError, ValueError, KeyError) as exc:
                user_message = str(exc) or "اطلاعات مقدار یا ماندهٔ منبع معتبر نیست."
                selection_info.set(user_message)
                messagebox.showwarning("مقدار تخصیص", user_message, parent=top)
                return False
        def remove_allocation():
            row = selected_source()
            if not row: return
            allocations.pop(str(row["source_id"]), None)
            tree.set(str(row["source_id"]), "assigned", "۰")
            value_var.set("")
        tools = tk.Frame(top, bg=colors["background"]); tools.pack(fill="x", padx=10, pady=3)
        def put_and_refresh():
            if put_allocation():
                refresh_summary()
        def remove_and_refresh():
            remove_allocation()
            refresh_summary()
        tk.Button(tools, text="ثبت تخصیص برای منبع", command=put_and_refresh, bg=colors["accent"], fg="white", relief="flat", font=(font_family, 8, "bold")).pack(side="right", padx=3)
        tk.Button(tools, text="حذف تخصیص منبع", command=remove_and_refresh, bg=colors["surface"], fg=colors["text"], relief="solid", font=(font_family, 8)).pack(side="right", padx=3)
        def register_legacy_contract():
            row = selected_source()
            if not row:
                messagebox.showinfo("قرارداد حق‌العمل", "ابتدا منبع بار قدیمی را انتخاب کنید.", parent=top)
                return
            if row.get("source_type") != "امانی" or row.get("commission_mode") != "بدون قرارداد":
                messagebox.showinfo("قرارداد حق‌العمل", "این منبع از قبل قرارداد دارد یا موجودی خرید فروشگاه است.", parent=top)
                return
            if "consignments.contracts.manage" not in permissions:
                messagebox.showwarning("عدم دسترسی", "مجوز ثبت قرارداد برای منابع قدیمی را ندارید.", parent=top)
                return
            editor = tk.Toplevel(top)
            editor.title("ثبت الحاقیه قرارداد برای بار قدیمی")
            editor.configure(bg=colors["background"])
            editor.transient(top)
            editor.grab_set()
            tk.Label(editor, text="روش قرارداد", bg=colors["background"], fg=colors["text"],
                     font=(font_family, 9, "bold"), anchor="e").pack(fill="x", padx=10, pady=(10, 2))
            mode_var = tk.StringVar(value="")
            mode_box = ttk.Combobox(editor, textvariable=mode_var, state="readonly", justify="right",
                                    values=("درصد از فروش خالص", "مبلغ ثابت به‌ازای واحد", "قیمت توافقی صاحب بار"), width=30)
            mode_box.pack(fill="x", padx=10, pady=3)
            mode_box.set("روش قرارداد را انتخاب کنید")
            value_var = tk.StringVar(value="")
            build_rtl_field_caption(
                editor, "نرخ / مبلغ (به ازای {} برای دو روش واحدی)".format(row.get("base_unit_name", "واحد پایه")),
                font_family, 8, colors["background"], colors["text"], bold=False,
            ).pack(fill="x", padx=10, pady=(5, 1), anchor="e")
            value_entry = ttk.Entry(editor, textvariable=value_var, justify="right")
            value_entry.pack(fill="x", padx=10, pady=2)
            bind_persian_input(value_entry, live=False)
            reason_var = tk.StringVar(value="تعیین قرارداد برای منبع قدیمی")
            tk.Label(editor, text="علت ثبت", bg=colors["background"], fg=colors["text"],
                     font=(font_family, 8), anchor="e").pack(fill="x", padx=10, pady=(5, 1))
            reason_entry = ttk.Entry(editor, textvariable=reason_var, justify="right")
            reason_entry.pack(fill="x", padx=10, pady=2)
            actions = tk.Frame(editor, bg=colors["background"]); actions.pack(fill="x", padx=10, pady=10)
            def save_contract():
                try:
                    if mode_var.get() not in ("درصد از فروش خالص", "مبلغ ثابت به‌ازای واحد", "قیمت توافقی صاحب بار"):
                        raise ValueError("روش قرارداد را صریحاً انتخاب کنید؛ هیچ نرخ پیش‌فرضی برای بار قدیمی پیدا نشد.")
                    if not to_standard_digits(value_var.get()).strip():
                        raise ValueError("مبلغ یا نرخ قرارداد را وارد کنید.")
                    service.inventory_service.set_legacy_source_commission_contract(
                        row["source_id"], mode_var.get(), to_standard_digits(value_var.get()),
                        actor_user_id, reason_var.get())
                    messagebox.showinfo("قرارداد حق‌العمل", "الحاقیه قرارداد ثبت شد. سوابق قبلی تغییر نمی‌کنند.", parent=editor)
                    refreshed = service.get_sellable_sources(line.get("product_id"), warehouse_id)
                    updated = next((item for item in refreshed if item["source_id"] == row["source_id"]), None)
                    if updated:
                        source_map[row["source_id"]] = updated
                        tree.set(row["source_id"], "contract", updated.get("commission_mode", "—"))
                    editor.destroy()
                except Exception as exc:
                    messagebox.showerror("ثبت قرارداد", str(exc), parent=editor)
            tk.Button(actions, text="ثبت الحاقیه", command=save_contract, bg=colors["accent"], fg="white",
                      relief="flat", font=(font_family, 8, "bold")).pack(side="right", padx=3)
            tk.Button(actions, text="انصراف", command=editor.destroy, bg=colors["surface"], fg=colors["text"],
                      relief="solid", font=(font_family, 8)).pack(side="left", padx=3)
            fit_toplevel_to_screen(editor, 430, 300, min_width=360, min_height=260)
            editor.wait_window()

        if "consignments.contracts.manage" in permissions:
            tk.Button(tools, text="ثبت قرارداد برای بار قدیمی", command=register_legacy_contract,
                      bg=colors["surface"], fg=colors["text"], relief="solid",
                      font=(font_family, 8, "bold")).pack(side="right", padx=3)

        unit_label = line.get("base_unit_name_snapshot", "") or "واحد پایه"
        summary = tk.StringVar(value=_manual_allocation_summary_text(allocations, needed, unit_label))
        summary_label = tk.Label(top, textvariable=summary, bg=colors["background"], fg=colors["navy"], font=(font_family, 9, "bold"), anchor="e")
        summary_label.pack(fill="x", padx=12, pady=4)
        def refresh_summary():
            summary.set(_manual_allocation_summary_text(allocations, needed, unit_label))
        refresh_summary()
        actions = tk.Frame(top, bg=colors["background"]); actions.pack(fill="x", padx=10, pady=8)
        def save():
            total = sum((Decimal(str(row["base_quantity"])) for row in allocations.values()), Decimal("0"))
            if total != needed:
                messagebox.showwarning("تخصیص منابع", "جمع تخصیص‌ها باید دقیقاً برابر {} {} باشد.".format(_number_text(needed), line.get("base_unit_name_snapshot", "")), parent=top)
                return
            result["value"] = list(allocations.values()); top.destroy()
        tk.Button(actions, text="ذخیره تخصیص‌ها", command=save, bg=colors["accent"], fg="white", relief="flat", font=(font_family, 9, "bold")).pack(side="right", padx=4)
        tk.Button(actions, text="انصراف", command=top.destroy, bg=colors["surface"], fg=colors["text"], relief="solid", font=(font_family, 9)).pack(side="left", padx=4)
        top.wait_window()
        return result["value"]



class SalesProformaManagementFrame(object):
    """Operational sales proforma register; conversion creates a draft invoice only."""
    def __init__(self, parent, sales_service, party_service, catalog_service,
                 financial_setup_service, actor_user_id, permissions, font_family="Vazirmatn",
                 theme_name="ذغالی و طلایی", on_close=None):
        self.parent = parent
        self.service = sales_service
        self.attachments_service = getattr(parent.winfo_toplevel(), "_rasme_attachment_service", None)
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.financial_setup_service = financial_setup_service
        self.actor_user_id = actor_user_id or ""
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_close = on_close
        self.rows, self.row_map = [], {}
        self.page_size = 100
        self.page_index = 0
        self.total_rows = 0
        self._search_refresh_job = None
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._build()
        enable_rtl_keyboard_navigation(self.frame)
        self.refresh()

    def _vat_enabled(self):
        getter = getattr(self.financial_setup_service, "get_vat_enabled", None)
        return bool(getter()) if callable(getter) else True

    def _button(self, parent, text, command, primary=False, danger=False):
        return tk.Button(parent, text=text, command=command, font=(self.font_family, 8, "bold"),
            bg=self.colors["danger"] if danger else (self.colors["accent"] if primary else self.colors["surface"]),
            fg="#FFFFFF" if primary or danger else self.colors["text"], relief="flat", bd=0,
            padx=8, pady=3, cursor="hand2")

    def _open_excel_menu(self):
        options = (("پیش‌فاکتور انتخاب‌شده", self.export_selected, bool(self.tree.selection())),
                   ("کل فهرست پیش‌فاکتورها", self.export_register, True))
        return post_excel_export_menu(self.frame, self.excel_button, self.font_family, options)

    def _build(self):
        build_kodkhoda_header(self.frame, "دفتر پیش‌فاکتورهای فروش", self.font_family, self.theme_name,
                              height=UI_METRICS["form_header_height"])
        toolbar = tk.Frame(self.frame, bg=self.colors["background"])
        toolbar.pack(fill="x", padx=7, pady=5)
        if "sales.create" in self.permissions:
            self._button(toolbar, "پیش‌فاکتور جدید", self.new_proforma, primary=True).pack(side="right", padx=2)
        if "sales.edit" in self.permissions:
            self._button(toolbar, "ویرایش پیش‌فاکتور", self.edit_selected).pack(side="right", padx=2)
            self._button(toolbar, "صدور پیش‌فاکتور", self.issue_selected, primary=True).pack(side="right", padx=2)
            self._button(toolbar, "حذف پیش‌فاکتور", self.delete_selected, danger=True).pack(side="right", padx=2)
        if "sales.create" in self.permissions:
            self._button(toolbar, "تبدیل به فاکتور فروش", self.convert_selected).pack(side="right", padx=2)
        self._button(toolbar, "چاپ", self.print_selected).pack(side="left", padx=2)
        self._button(toolbar, "فایل‌های ضمیمه", self.attach_selected).pack(side="left", padx=2)
        self._button(toolbar, "چاپ فهرست", self.print_register).pack(side="left", padx=2)
        self.excel_button = self._button(toolbar, "Excel", self._open_excel_menu)
        self.excel_button.pack(side="left", padx=2)
        self._button(toolbar, "به‌روزرسانی", self.refresh).pack(side="left", padx=2)
        filters = tk.Frame(self.frame, bg=self.colors["background"])
        filters.pack(fill="x", padx=9, pady=(0, 5))
        tk.Label(filters, text="جست‌وجو", bg=self.colors["background"], fg=self.colors["text"],
                 font=(self.font_family, 8, "bold")).pack(side="right", padx=4)
        self.search_var = tk.StringVar(value="")
        search = ttk.Entry(filters, textvariable=self.search_var, justify="right", width=30,
                           font=(self.font_family, 9))
        search.pack(side="right", padx=3, ipady=2)
        bind_persian_input(search, live=False)
        self.search_var.trace_add("write", lambda *_: self._schedule_search_refresh())
        self.status_var = tk.StringVar(value="همه")
        status = ttk.Combobox(filters, textvariable=self.status_var,
            values=("همه", "پیش‌نویس", "صادرشده", "تبدیل‌شده", "لغوشده", "حذف‌شده"), state="readonly",
            justify="right", width=13, font=(self.font_family, 8))
        status.pack(side="right", padx=4)
        configure_rtl_combobox(status, self.font_family, 8, self.theme_name, self.colors)
        status.bind("<<ComboboxSelected>>", lambda _e: self.refresh(reset_page=True))
        build_lifecycle_status_legend(
            self.frame, self.font_family, self.colors["background"]
        ).pack(fill="x", padx=10, pady=(0, 2), anchor="e")
        pager = tk.Frame(self.frame, bg=self.colors["background"])
        pager.pack(fill="x", padx=10, pady=(1, 3))
        self.prev_page_button = self._button(pager, "صفحهٔ قبل", lambda: self._change_page(-1))
        self.prev_page_button.pack(side="right", padx=2)
        self.next_page_button = self._button(pager, "صفحهٔ بعد", lambda: self._change_page(1))
        self.next_page_button.pack(side="right", padx=2)
        self.page_text = tk.StringVar(value="")
        tk.Label(pager, textvariable=self.page_text, bg=self.colors["background"],
                 fg=self.colors["muted"], anchor="e", font=(self.font_family, 8)).pack(side="right", padx=8)
        host = tk.Frame(self.frame, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=8, pady=4)
        host.grid_rowconfigure(0, weight=1); host.grid_columnconfigure(0, weight=1)
        columns = ("amount", "warehouse", "customer", "status", "valid_until", "date", "number", "creator", "created_time", "attachments")
        style, _ = configure_kodkhoda_treeview(self.frame, self.font_family, self.theme_name, "SalesProforma")
        self.tree = ttk.Treeview(host, columns=columns, displaycolumns=("attachments", "created_time", "creator") + tuple(reversed(tuple(c for c in columns if c not in ("attachments", "created_time", "creator", "number")))) + ("number",), show="headings", style=style, selectmode="browse")
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        configure_lifecycle_status_tags(self.tree)
        heads = {"amount":"مبلغ نهایی", "warehouse":"انبار", "customer":"مشتری",
                 "status":"وضعیت", "valid_until":"اعتبار تا", "date":"تاریخ", "number":"شماره پیش‌فاکتور",
                 "creator":"نام ثبت‌کننده", "created_time":"تاریخ و ساعت ثبت", "attachments":"مدارک مستند"}
        widths = {"amount":130, "warehouse":135, "customer":190, "status":95, "valid_until":95,
                  "date":95, "number":145, "creator":125, "created_time":155, "attachments":95}
        for col in columns:
            self.tree.heading(col, text=heads[col], anchor="e")
            self.tree.column(col, width=widths[col], minwidth=75, anchor="e", stretch=col == "customer")
        ys = ttk.Scrollbar(host, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ys.set)
        self.tree.grid(row=0, column=0, sticky="nsew"); ys.grid(row=0, column=1, sticky="ns")
        make_treeview_responsive(self.tree, widths, min_width=55, fill_column="customer", anchors={"number": "e"})
        self.tree.bind("<Double-1>", lambda _e: self.print_selected())
        self.status_text = tk.StringVar(value="")
        tk.Label(self.frame, textvariable=self.status_text, bg=self.colors["background"],
                 fg=self.colors["muted"], anchor="e", font=(self.font_family, 8)).pack(fill="x", padx=10, pady=4)

    def _schedule_search_refresh(self):
        """Debounce live search so a burst of keystrokes causes one query/render."""
        self.page_index = 0
        previous = self._search_refresh_job
        if previous is not None:
            try:
                self.frame.after_cancel(previous)
            except tk.TclError:
                pass
        try:
            self._search_refresh_job = self.frame.after(300, self._run_scheduled_search_refresh)
        except tk.TclError:
            self._search_refresh_job = None

    def _run_scheduled_search_refresh(self):
        self._search_refresh_job = None
        self.refresh(reset_page=True)

    def _change_page(self, delta):
        max_page = max(0, (self.total_rows - 1) // self.page_size)
        target = max(0, min(max_page, self.page_index + int(delta)))
        if target != self.page_index:
            self.page_index = target
            self.refresh()

    def _all_filtered_rows(self):
        """Fetch every filtered record only for explicit print/export actions."""
        return self.service.list_proformas(self.search_var.get(), self.status_var.get())

    def refresh(self, reset_page=False):
        if reset_page:
            self.page_index = 0
        try:
            search = self.search_var.get()
            status = self.status_var.get()
            self.total_rows = self.service.count_proformas(search, status)
            max_page = max(0, (self.total_rows - 1) // self.page_size)
            self.page_index = max(0, min(max_page, self.page_index))
            offset = self.page_index * self.page_size
            rows = self.service.list_proformas(search, status, limit=self.page_size, offset=offset)
        except Exception as exc:
            messagebox.showerror("پیش‌فاکتور فروش", str(exc), parent=self.frame); return
        self.rows, self.row_map = rows, {}
        attachment_counts = attachment_counts_for_rows(self.attachments_service, "sales_proforma", rows)
        for iid in self.tree.get_children(""):
            self.tree.delete(iid)
        for row in rows:
            iid = str(row["id"]); self.row_map[iid] = row
            status_tag = lifecycle_status_tag(row.get("status"))
            creator_name, created_time = record_audit_list_values(
                row, getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
            )
            insert_kodkhoda_row(self.tree, "", "end", iid=iid, values=(
                _amount_text(row.get("final_amount_minor"), row.get("base_currency")),
                row.get("warehouse_name_snapshot", ""), row.get("customer_name_snapshot", ""),
                row.get("status", ""), to_persian_digits(row.get("valid_until", "")),
                to_persian_digits(row.get("jalali_date", "")), to_persian_digits(row.get("document_no", "")),
                creator_name, created_time, attachment_indicator(attachment_counts.get(iid, 0))),
                tags=((status_tag,) if status_tag else ()))
        start_record = offset + 1 if rows else 0
        end_record = offset + len(rows) if rows else 0
        total_pages = max(1, (self.total_rows + self.page_size - 1) // self.page_size)
        self.status_text.set("نمایش {} تا {} از {} پیش‌فاکتور".format(
            to_persian_digits(start_record), to_persian_digits(end_record), to_persian_digits(self.total_rows)))
        self.page_text.set("صفحهٔ {} از {}".format(to_persian_digits(self.page_index + 1), to_persian_digits(total_pages)))
        self.prev_page_button.configure(state=("normal" if self.page_index > 0 else "disabled"))
        self.next_page_button.configure(state=("normal" if self.page_index < max_page else "disabled"))

    def _selected(self):
        ids = self.tree.selection()
        return self.row_map.get(ids[0]) if ids else None

    def attach_selected(self):
        row = self._selected()
        if not row:
            messagebox.showinfo("فایل‌های ضمیمه", "ابتدا پیش‌فاکتور موردنظر را انتخاب کنید.", parent=self.frame)
            return
        service = getattr(self.frame.winfo_toplevel(), "_rasme_attachment_service", None)
        return open_attachment_manager(self.frame, service, "sales_proforma", row.get("id"),
            self.actor_user_id, self.font_family, self.theme_name,
            to_persian_digits(row.get("document_no", "")), on_change=self.refresh)

    def new_proforma(self):
        SalesInvoiceDialog(self.frame, self.service, self.party_service, self.catalog_service,
            self.financial_setup_service, self.actor_user_id, self.font_family, self.theme_name,
            lambda _row: self.refresh(reset_page=True), can_post="sales.post" in self.permissions,
            proforma_mode=True, permissions=self.permissions)

    def edit_selected(self):
        row = self._selected()
        if not row: return
        if row.get("is_deleted"):
            messagebox.showwarning("ویرایش پیش‌فاکتور", "پیش‌فاکتور حذف‌شده قابل ویرایش نیست.", parent=self.frame)
            return
        if row.get("status") != "پیش‌نویس":
            messagebox.showwarning("ویرایش پیش‌فاکتور", "فقط پیش‌نویس پیش‌فاکتور قابل ویرایش است.", parent=self.frame); return
        edit_loader = getattr(self.service, "get_proforma_for_edit", None)
        data = edit_loader(row["id"]) if callable(edit_loader) else self.service.get_proforma(row["id"])
        if data is None:
            messagebox.showwarning("ویرایش پیش‌فاکتور", "پیش‌فاکتور پیدا نشد یا از فهرست فعال خارج شده است.", parent=self.frame)
            self.refresh()
            return
        if callable(edit_loader):
            data["_defer_proforma_catalog_load"] = True
        SalesInvoiceDialog(self.frame, self.service, self.party_service, self.catalog_service,
            self.financial_setup_service, self.actor_user_id, self.font_family, self.theme_name,
            lambda _row: self.refresh(), existing_invoice=data,
            can_post="sales.post" in self.permissions,
            proforma_mode=True, permissions=self.permissions)

    def issue_selected(self):
        row = self._selected()
        if not row: return
        try:
            self.service.issue_proforma(row["id"], self.actor_user_id)
            messagebox.showinfo("صدور پیش‌فاکتور", "پیش‌فاکتور صادر شد و هنوز اثری بر موجودی ندارد.", parent=self.frame)
            self.refresh()
        except Exception as exc:
            messagebox.showerror("صدور پیش‌فاکتور", str(exc), parent=self.frame)

    def delete_selected(self):
        row = self._selected()
        if not row: return
        if row.get("status") not in ("پیش‌نویس", "صادرشده"):
            messagebox.showwarning("حذف پیش‌فاکتور", "پیش‌فاکتور تبدیل‌شده یا دارای سابقهٔ وابسته قابل حذف نیست.", parent=self.frame)
            return
        if not ask_yes_no("حذف پیش‌فاکتور", "پیش‌فاکتور انتخاب‌شده از فهرست فعال خارج شود؟\nسوابق آن برای پیگیری حفظ می‌شود.", parent=self.frame):
            return
        try:
            self.service.delete_proforma(row["id"], self.actor_user_id)
            self.refresh()
        except Exception as exc:
            messagebox.showerror("حذف پیش‌فاکتور", str(exc), parent=self.frame)

    def cancel_selected(self):
        # Backward-compatible callback name for older integrations.
        return self.delete_selected()

    def convert_selected(self):
        row = self._selected()
        if not row: return
        try:
            invoice = self.service.convert_proforma(row["id"], self.actor_user_id)
            messagebox.showinfo("تبدیل پیش‌فاکتور", "پیش‌فاکتور به پیش‌نویس فاکتور فروش تبدیل شد. برای ورود به موجودی، فاکتور را جداگانه بررسی و قطعی کنید.", parent=self.frame)
            self.refresh()
            SalesInvoiceDialog(self.frame, self.service, self.party_service, self.catalog_service,
                self.financial_setup_service, self.actor_user_id, self.font_family, self.theme_name,
                lambda _row: self.refresh(), existing_invoice=invoice,
                can_post="sales.post" in self.permissions,
                proforma_mode=False, permissions=self.permissions,
                on_confirmed=self._after_sales_invoice_confirmed)
        except Exception as exc:
            messagebox.showerror("تبدیل پیش‌فاکتور", str(exc), parent=self.frame)


    def _after_sales_invoice_confirmed(self, invoice):
        """Post invoice ledgers first, then ask about settlement and delivery."""
        try:
            _sync_confirmed_invoice_accounting(
                self.frame.winfo_toplevel(), self.service, self.actor_user_id, invoice,
            )
        except Exception as exc:
            detail = "{}: {}".format(type(exc).__name__, str(exc) or "خطای نامشخص")[:420]
            messagebox.showerror(
                "فاکتور قطعی شد؛ همگام‌سازی مالی کامل نشد",
                "فاکتور فروش قطعی شده، اما همگام‌سازی دفترکل، سهم صاحب بار یا پورسانت واسطه کامل نشد.\n\n"
                "فاکتور را دوباره قطعی نکنید. از صفحه «حساب صاحبان بار»، گزینه «همگام‌سازی اسناد صاحب بار» را اجرا کنید.\n"
                "ثبت‌های همگام‌سازی با کلید یکتا کنترل می‌شوند تا تکراری ثبت نشوند.\n\nجزئیات: {}".format(detail),
                parent=self.frame,
            )
            return "unavailable"
        outcome = self._prompt_settlement_after_confirmation(invoice)
        # Financial settlement and physical handover are separate operations.
        # Always offer delivery after the settlement dialog returns.
        self._prompt_delivery_after_confirmation(invoice)
        return outcome

    def _prompt_settlement_after_confirmation(self, invoice):
        if not invoice or "sales.post" not in self.permissions or "cashbank.create" not in self.permissions:
            return "not_available"
        invoice_id = str(invoice.get("id") or "")
        customer_id = str(invoice.get("customer_party_id") or "")
        if not invoice_id or not customer_id or invoice.get("status") != "تأییدشده":
            return "not_available"
        context = getattr(self.frame.winfo_toplevel(), "_rasme_financial_context", {}) or {}
        accounting = context.get("accounting_service")
        try:
            if accounting is None:
                raise RuntimeError("سرویس حسابداری در دسترس نیست.")
            position = accounting.get_document_position("sales_invoice", invoice_id, invoice.get("base_currency") or "IRT")
            open_amount = int(position.get("open_balance_minor") or 0)
        except Exception as exc:
            messagebox.showwarning("تسویه فاکتور فروش", "ماندهٔ قابل دریافت بررسی نشد؛ می‌توانید بعداً از بخش دریافت و پرداخت استفاده کنید.\n\n{}".format(exc), parent=self.frame)
            return "unavailable"
        if open_amount <= 0:
            return "not_required"
        if not ask_yes_no("دریافت وجه فاکتور فروش", "فاکتور فروش {} قطعی شد. ماندهٔ قابل دریافت {} است.\nاکنون دریافت را با نقد، چک و/یا واریز بانکی ثبت می‌کنید؟".format(
                to_persian_digits(invoice.get("document_no") or ""), _amount_text(open_amount, invoice.get("base_currency") or "IRT")), parent=self.frame):
            return "declined"
        view = open_document_settlement_dialog(
            self.frame, "receipt", customer_id, document_type="sales_invoice", document_id=invoice_id,
            description="تسویه فاکتور فروش {}".format(invoice.get("document_no") or ""),
            reference_no=invoice.get("document_no") or "", title="دریافت فاکتور فروش {}".format(to_persian_digits(invoice.get("document_no") or "")),
            navigate_home_on_success=False,
        )
        return "completed" if getattr(view, "saved_transaction", None) else "cancelled"

    def _prompt_delivery_after_confirmation(self, invoice):
        """Offer an invoice-linked delivery note after a converted invoice is confirmed."""
        if "sales.post" not in self.permissions or not invoice:
            return
        invoice_id = str(invoice.get("id") or "")
        if not invoice_id:
            return
        try:
            current = self.service.get_invoice(invoice_id) or invoice
            if current.get("status") != "تأییدشده":
                return
            if current.get("inventory_sync_status") != "ثبت‌شده":
                messagebox.showinfo(
                    "صدور حواله تحویل",
                    "فاکتور قطعی شده است، اما ثبت اثر موجودی هنوز کامل نشده است. پس از تکمیل ثبت موجودی، از بخش «پیگیری وضعیت تحویل کالا» می‌توانید حواله را صادر کنید.",
                    parent=self.frame,
                )
                return
            deliverable_lines = self.service.get_deliverable_lines(invoice_id)
            if not any(Decimal(str(line.get("remaining_deliverable_base_quantity") or "0")) > 0
                       for line in deliverable_lines):
                messagebox.showinfo(
                    "صدور حواله تحویل", "برای این فاکتور ماندهٔ قابل تحویل پیدا نشد.", parent=self.frame,
                )
                return
            notes = self.service.list_delivery_notes()
            if any(str(item.get("sales_invoice_id") or "") == invoice_id for item in notes):
                return
        except Exception as exc:
            messagebox.showwarning(
                "بررسی حواله تحویل",
                "فاکتور ثبت شده است، اما بررسی سوابق حواله برای جلوگیری از صدور تکراری انجام نشد. از بخش پیگیری وضعیت تحویل استفاده کنید.\n\nجزئیات: {}".format(exc),
                parent=self.frame,
            )
            return
        prompt = (
            "فاکتور فروش {} برای مشتری «{}» با موفقیت قطعی شد.\n\n"
            "آیا اکنون می‌خواهید حواله تحویل صادر کنید؟\n"
            "با تأیید، فرم حواله با همین فاکتور و ماندهٔ قابل تحویل باز می‌شود. پس از ثبت حواله، نسخهٔ آمادهٔ چاپ نمایش داده خواهد شد."
        ).format(to_persian_digits(current.get("document_no", "")), current.get("customer_name_snapshot", ""))
        if not ask_yes_no("صدور حواله تحویل", prompt, parent=self.frame):
            return
        # Open the invoice-linked handover dialog inline; avoid rebuilding the
        # entire delivery page while a generic "please wait" overlay is active.
        SalesBatchDocumentDialog(
            self.frame, self.service, self.actor_user_id, self.font_family, self.theme_name,
            document_type="delivery", on_saved=self._on_delivery_note_saved,
            selected_invoice_id=invoice_id, preload_full_delivery=True,
        )

    def _on_delivery_note_saved(self, delivery_note):
        self.refresh()
        try:
            saved = self.service.get_delivery_note(delivery_note.get("id")) if delivery_note else None
            open_sales_delivery_print_preview(
                self.frame, self.service, saved or delivery_note, self.theme_name, self.attachments_service,
            )
        except Exception as exc:
            messagebox.showerror(
                "نمایش چاپ حواله",
                "حواله ثبت شد، اما بازکردن نسخهٔ آمادهٔ چاپ با خطا روبه‌رو شد. از دفتر حواله‌های تحویل می‌توانید دوباره آن را چاپ کنید.\n\nجزئیات: {}".format(exc),
                parent=self.frame,
            )

    def _open_html(self, html, attachment_id=None):
        path = Path(tempfile.gettempdir()) / "RasmeKasebi" / "print" / ("sales_proforma_{}.html".format(uuid.uuid4().hex[:10]))
        try:
            path.parent.mkdir(parents=True, exist_ok=True); path.write_text(html, encoding="utf-8")
            append_attachment_count_note(path, self.attachments_service, "sales_proforma", attachment_id, "پیش‌فاکتور فروش")
            open_local_html_file(path)
        except Exception as exc:
            messagebox.showerror("چاپ پیش‌فاکتور", str(exc), parent=self.frame)

    def print_selected(self):
        row = self._selected()
        if not row: return
        try:
            data = self.service.get_proforma(row["id"])
            top = self.frame.winfo_toplevel()
            resolver = getattr(top, "_rasme_user_display_name_resolver", None)
            approval = get_current_digital_approval(top, "sales_proforma", data)
            html_doc = build_sales_proforma_html(data, self.theme_name, resolver, approval, show_vat=self._vat_enabled())
            self._open_html(html_doc, data.get("id", row.get("id")))
        except Exception as exc:
            messagebox.showerror("چاپ پیش‌فاکتور", str(exc), parent=self.frame)

    def print_register(self):
        try:
            resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
            all_rows = self._all_filtered_rows()
            html_doc = build_sales_register_html(all_rows, self.theme_name,
                                                title="فهرست پیش‌فاکتورهای فروش",
                                                user_display_name_resolver=resolver)
            html_doc = html_doc.replace("فاکتور", "پیش‌فاکتور")
            self._open_html(html_doc)
        except Exception as exc:
            messagebox.showerror("چاپ فهرست پیش‌فاکتورها", str(exc), parent=self.frame)

    def export_register(self):
        headers=("شماره پیش‌فاکتور","تاریخ","اعتبار تا","مشتری","انبار","وضعیت","مبلغ نهایی","واحد پول")
        rows=[]
        all_rows = self._all_filtered_rows()
        for row in all_rows:
            currency=row.get("base_currency","IRT")
            rows.append((to_persian_digits(row.get("document_no","")),
                to_persian_digits(row.get("jalali_date","")),to_persian_digits(row.get("valid_until","")),
                row.get("customer_name_snapshot",""),row.get("warehouse_name_snapshot",""),
                row.get("status",""),_amount_text(row.get("final_amount_minor"),currency),
                CURRENCY_TITLES.get(currency,currency)))
        resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
        headers += ("ثبت‌کننده", "تاریخ و ساعت ثبت")
        rows = [tuple(item) + record_audit_display(record, resolver)
                for item, record in zip(rows, all_rows)]
        path=filedialog.asksaveasfilename(parent=self.frame,title="ذخیره فهرست پیش‌فاکتورهای فروش در قالب فایل اکسل",
            defaultextension=".xlsx",filetypes=(("فایل اکسل","*.xlsx"),),initialfile="فهرست_پیش‌فاکتورهای_فروش.xlsx")
        if not path:return
        try:
            write_xlsx(path,"پیش‌فاکتورهای فروش",headers,rows,self.colors,
                footer_text="رسم کاسبی | تعداد پیش‌فاکتورها: {}".format(to_persian_digits(len(all_rows))))
            with zipfile.ZipFile(path,"r") as workbook:
                bad=workbook.testzip()
                if bad:raise ValueError("ساختار فایل اکسل ناقص است: {}".format(bad))
            messagebox.showinfo("خروجی اکسل فهرست پیش‌فاکتورها","فهرست ذخیره شد.",parent=self.frame)
        except Exception as exc:messagebox.showerror("خروجی اکسل فهرست پیش‌فاکتورها",str(exc),parent=self.frame)

    def export_selected(self):
        row = self._selected()
        if not row: return
        try:
            doc = self.service.get_proforma(row["id"])
            headers = ("شماره پیش‌فاکتور", "تاریخ", "اعتبار تا", "مشتری", "انبار", "کالا", "علامت بار",
                       "مقدار فروش", "واحد فروش", "وزن خالص (کیلوگرم)", "وزن هر ظرف (کیلوگرم)", "تعداد ظرف",
                       "وزن ناخالص (کیلوگرم)", "قیمت هر واحد وزن خالص", "واحد مبنای قیمت",
                       "مبلغ ناخالص ردیف", "تخفیف ردیف", "مبلغ نهایی", "واحد پول", "وضعیت")
            lines = doc.get("lines") or ()
            product_map = {str(p["id"]): p for p in self.catalog_service.list_products(active_only=False)}
            rows = []
            for line in lines:
                product = product_map.get(str(line.get("product_id")), {})
                unit_name = next((u.get("unit_name", "") for u in product.get("units", ()) if str(u.get("unit_id")) == str(line.get("sale_unit_id"))), "")
                rows.append((to_persian_digits(doc.get("document_no", "")), to_persian_digits(doc.get("jalali_date", "")),
                    to_persian_digits(doc.get("valid_until", "")), doc.get("customer_name_snapshot", ""), doc.get("warehouse_name_snapshot", ""), product.get("name", ""), format_public_cargo_mark_display(line.get("cargo_mark", "")),
                    _number_text(line.get("sale_quantity")), unit_name,
                    *_weight_components_kg(line)[:2],
                    to_persian_digits(line.get("container_count_snapshot", "۱")),
                    _weight_components_kg(line)[2],
                    _number_text(line.get("unit_price_minor")),
                    (line.get("sale_weight_unit_name_snapshot") if line.get("price_basis_mode", "بسته‌بندی") == "وزن"
                     else line.get("sale_unit_name_snapshot", "")),
                    _number_text(line.get("gross_minor")),
                    _number_text(line.get("line_discount_minor", 0)),
                    _amount_text(doc.get("final_amount_minor"), doc.get("base_currency")),
                    CURRENCY_TITLES.get(doc.get("base_currency"), ""), doc.get("status", "")))
            resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
            actor_name, registered_at = record_audit_display(doc, resolver)
            headers += ("ثبت‌کننده", "تاریخ و ساعت ثبت")
            rows = [tuple(item) + (actor_name, registered_at) for item in rows]
            path = filedialog.asksaveasfilename(parent=self.frame, title="ذخیره پیش‌فاکتور", defaultextension=".xlsx",
                filetypes=(("فایل صفحه‌گسترده", "*.xlsx"),), initialfile="پیش‌فاکتور_فروش" + "." + "xlsx")
            if not path: return
            write_xlsx(path, "پیش‌فاکتور فروش", headers, rows, self.colors, footer_text=FOOTER_EXCEL_TEXT)
            with zipfile.ZipFile(path) as wb:
                if wb.testzip(): raise ValueError("ساختار فایل اکسل معتبر نیست.")
            messagebox.showinfo("خروجی اکسل", "فایل پیش‌فاکتور ذخیره شد.", parent=self.frame)
        except Exception as exc:
            messagebox.showerror("خروجی اکسل", str(exc), parent=self.frame)



    def dispose(self):
        """Cancel a pending debounced search before the register frame is removed."""
        job = self._search_refresh_job
        self._search_refresh_job = None
        if job is not None:
            try:
                self.frame.after_cancel(job)
            except tk.TclError:
                pass


def _selected_invoice_for_delivery_dialog(service, invoice_id):
    """Fetch only the requested invoice for immediate handover.

    Loading the entire confirmed-sales register before showing the handover
    form can keep the UI on its generic wait screen on larger databases. The
    invoice-linked flow needs only one record, so use the indexed ID lookup and
    fail closed if it is missing, inactive, or not confirmed.
    Returns (invoice_rows, lookup_failed).
    """
    try:
        invoice = service.get_invoice(str(invoice_id or "")) if invoice_id else None
    except Exception:
        return [], True
    if not invoice or not _is_active_confirmed_delivery_invoice(invoice):
        return [], False
    return [invoice], False


def _filter_invoices_with_confirmed_delivery_notes(invoices, delivery_notes):
    """Return confirmed sales invoices that have a confirmed handover note."""
    eligible_ids = {
        str(row.get("sales_invoice_id") or "")
        for row in (delivery_notes or ())
        if str(row.get("status") or "") == "قطعی"
    }
    filtered = [row for row in (invoices or ()) if str(row.get("id") or "") in eligible_ids]
    return filtered, max(0, len(invoices or ()) - len(filtered))


class SalesBatchDocumentDialog(object):
    """Invoice-linked returns and handover notes with explicit source traceability."""

    def __init__(self, parent, service, actor_user_id, font_family, theme_name,
                 document_type="return", on_saved=None, selected_invoice_id=None,
                 preload_full_delivery=False):
        self.parent = parent
        self.service = service
        self.actor_user_id = str(actor_user_id or "")
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.document_type = document_type
        self.on_saved = on_saved
        self.preload_full_delivery = bool(preload_full_delivery and document_type == "delivery")
        self.selected_invoice_id = str(selected_invoice_id or "")
        self.selected_delivery_invoice_lookup_failed = False
        if document_type == "delivery" and selected_invoice_id:
            # Immediate post-invoice handover should not load every confirmed
            # invoice before the dialog is displayed. Resolve only the selected
            # invoice, making this path bounded and avoiding the generic wait
            # screen caused by a full register query.
            (self.invoices, self.selected_delivery_invoice_lookup_failed) = (
                _selected_invoice_for_delivery_dialog(service, selected_invoice_id)
            )
        else:
            self.invoices = service.list_invoices(status="تأییدشده")
        self.return_invoices_without_delivery = 0
        self.return_delivery_lookup_failed = False
        if document_type == "return":
            # Keep invoice choices aligned with the core rule: no return before
            # an actual confirmed handover note exists.
            try:
                self.invoices, self.return_invoices_without_delivery = (
                    _filter_invoices_with_confirmed_delivery_notes(
                        self.invoices, service.list_delivery_notes(),
                    )
                )
            except Exception:
                self.invoices = []
                self.return_delivery_lookup_failed = True
        self.invoice_by_label = {}
        self.current_invoice = None
        self.available_lines = []
        self.current_line = None
        self.source_by_label = {}
        self.staged = {}
        self.top = tk.Toplevel(parent)
        title = "ثبت برگشت از فروش" if document_type == "return" else "صدور حواله تحویل"
        self.top.title(title)
        self.top.configure(bg=self.colors["background"])
        self.top.transient(parent.winfo_toplevel())
        self.top.grab_set()
        self._build(title)
        enable_rtl_keyboard_navigation(self.top)
        if selected_invoice_id:
            selected_label = next((label for label, invoice in self.invoice_by_label.items()
                                   if str(invoice.get("id")) == str(selected_invoice_id)), "")
            if selected_label:
                self.invoice_var.set(selected_label)
                self._load_invoice()
                if self.preload_full_delivery:
                    self._stage_all_remaining_delivery_lines()
        fit_toplevel_to_screen(self.top, 1080, 710, min_width=820, min_height=560, margin_y=65)
        self.top.wait_window()

    def _build(self, title):
        c = self.colors
        tk.Label(self.top, text=title, bg=c["background"], fg=c["navy"],
                 font=(self.font_family, 11, "bold"), anchor="e").pack(
                     side="top", fill="x", padx=12, pady=(10, 6))

        # Keep invoice selection/search and final actions visible.  The
        # variable-height working form is hosted in a real Canvas so compact
        # Windows 7 displays can reach every field with the scrollbar or wheel.
        top = tk.Frame(self.top, bg=c["surface"], highlightbackground=c["border"], highlightthickness=1)
        top.pack(side="top", fill="x", padx=10, pady=5)
        build_rtl_field_caption(
            top, "فاکتور فروش قطعی", self.font_family, 9,
            c["surface"], c["text"], bold=True,
        ).pack(side="right", padx=(8, 3), pady=8)
        self.invoice_var = tk.StringVar(value="")
        self.invoice_labels = []
        for invoice in self.invoices:
            label = "{} | {} | {}".format(to_persian_digits(invoice.get("document_no", "")),
                                           invoice.get("customer_name_snapshot", ""),
                                           to_persian_digits(invoice.get("jalali_date", "")))
            self.invoice_by_label[label] = invoice
            self.invoice_labels.append(label)
        self.invoice_combo = ttk.Combobox(top, textvariable=self.invoice_var, values=self.invoice_labels,
                                          state="readonly", justify="right", width=38,
                                          font=(self.font_family, 9))
        self.invoice_combo.pack(side="right", padx=4, pady=7)
        configure_rtl_combobox(self.invoice_combo, self.font_family, 9, self.theme_name, c)
        self.invoice_combo.bind("<<ComboboxSelected>>", self._load_invoice)

        build_rtl_field_caption(
            top, "جست‌وجو", self.font_family, 8,
            c["surface"], c["text"], bold=True,
        ).pack(side="right", padx=(9, 3), pady=8)
        self.invoice_search_var = tk.StringVar(value="")
        self.invoice_search_entry = ttk.Entry(top, textvariable=self.invoice_search_var,
                                              justify="right", width=22,
                                              font=(self.font_family, 9))
        self.invoice_search_entry.pack(side="right", fill="x", expand=True, padx=(2, 8), pady=7)
        bind_persian_input(self.invoice_search_entry, live=False)
        self.invoice_search_var.trace_add("write", self._filter_invoice_options)
        self.invoice_filter_status_var = tk.StringVar(value="")
        self.invoice_filter_status = tk.Label(top, textvariable=self.invoice_filter_status_var,
                                              bg=c["surface"], fg=c["muted"],
                                              font=(self.font_family, 7), anchor="e")
        self.invoice_filter_status.pack(side="bottom", fill="x", padx=10, pady=(0, 3))
        if not self.invoice_labels:
            self.invoice_combo.configure(state="disabled")
            if self.document_type == "delivery" and self.selected_delivery_invoice_lookup_failed:
                self.invoice_filter_status_var.set(
                    "خواندن اطلاعات فاکتور انتخاب‌شده ناموفق بود؛ فاکتور را دوباره از فهرست فروش انتخاب کنید."
                )
            elif self.document_type == "delivery" and getattr(self, "selected_invoice_id", None):
                self.invoice_filter_status_var.set(
                    "فاکتور انتخاب‌شده قطعی و فعال نیست؛ حواله از آن صادر نمی‌شود."
                )
            elif self.document_type == "return" and self.return_delivery_lookup_failed:
                self.invoice_filter_status_var.set(
                    "بررسی سوابق حواله تحویل ممکن نشد؛ برای جلوگیری از برگشت بدون حواله، ثبت متوقف شد."
                )
            elif self.document_type == "return" and self.return_invoices_without_delivery:
                self.invoice_filter_status_var.set(
                    "برای ثبت برگشت، ابتدا حواله خروج/تحویل فاکتور را صادر کنید."
                )
            else:
                self.invoice_filter_status_var.set("فاکتور فروش قطعی و آماده برای این عملیات پیدا نشد.")

        scroll_host = tk.Frame(self.top, bg=c["background"])
        scroll_host.pack(side="top", fill="both", expand=True, padx=2, pady=1)
        self.form_canvas = tk.Canvas(scroll_host, bg=c["background"], highlightthickness=0, bd=0)
        self.form_scrollbar = ttk.Scrollbar(scroll_host, orient="vertical", command=self.form_canvas.yview)
        self.form_canvas.configure(yscrollcommand=self.form_scrollbar.set)
        self.form_scrollbar.pack(side="right", fill="y")
        self.form_canvas.pack(side="left", fill="both", expand=True)
        self.form_body = tk.Frame(self.form_canvas, bg=c["background"])
        self._form_window = self.form_canvas.create_window((0, 0), window=self.form_body, anchor="nw")
        self.form_body.bind(
            "<Configure>",
            lambda _event: self.form_canvas.configure(scrollregion=self.form_canvas.bbox("all")),
            add="+",
        )
        self.form_canvas.bind(
            "<Configure>",
            lambda event: self.form_canvas.itemconfigure(self._form_window, width=max(1, event.width)),
            add="+",
        )

        table_host = tk.Frame(
            self.form_body, bg=c["surface"], highlightbackground=c["border"], highlightthickness=1,
        )
        table_host.pack(fill="both", expand=True, padx=12, pady=(8, 5))
        tk.Label(
            table_host, text="اقلام قابل تحویل از فاکتور", bg=c["surface"], fg=c["navy"],
            font=(self.font_family, 9, "bold"), anchor="e",
        ).pack(fill="x", padx=9, pady=(7, 4))
        available_table_body = tk.Frame(table_host, bg=c["surface"])
        available_table_body.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        columns = ("remaining", "unit", "cargo", "product")
        self.available_tree = ttk.Treeview(available_table_body, columns=columns, show="headings", height=8, selectmode="browse")
        configure_kodkhoda_tree_rows(self.available_tree, self.theme_name)
        headers = {"remaining": "مانده قابل ثبت", "unit": "واحد پایه", "cargo": "علامت بار / منابع", "product": "کالا"}
        for col, width in (("remaining", 140), ("unit", 120), ("cargo", 260), ("product", 250)):
            self.available_tree.heading(col, text=headers[col], anchor="e")
            self.available_tree.column(col, width=width, anchor="e", stretch=col in ("cargo", "product"))
        self.available_tree.pack(side="right", fill="both", expand=True)
        available_scroll = ttk.Scrollbar(available_table_body, orient="vertical", command=self.available_tree.yview)
        self.available_tree.configure(yscrollcommand=available_scroll.set)
        available_scroll.pack(side="left", fill="y")
        self.available_tree.bind("<<TreeviewSelect>>", self._select_line)
        bind_mousewheel_scrolling(self.available_tree, available_table_body, axis="y")

        fields = tk.Frame(self.form_body, bg=c["surface"], highlightbackground=c["border"], highlightthickness=1)
        fields.pack(fill="x", padx=12, pady=5)
        fields.grid_columnconfigure(0, weight=1)
        tk.Label(
            fields, text=("اطلاعات تحویل" if self.document_type == "delivery" else "اطلاعات برگشت"),
            bg=c["surface"], fg=c["navy"], font=(self.font_family, 9, "bold"), anchor="e",
        ).grid(row=0, column=0, columnspan=4, padx=9, pady=(7, 3), sticky="ew")
        build_rtl_field_caption(
            fields, "مقدار به واحد پایه", self.font_family, 8,
            c["surface"], c["text"], bold=True,
        ).grid(row=1, column=3, padx=7, pady=6, sticky="e")
        self.quantity_var = tk.StringVar(value="")
        qty = ttk.Entry(fields, textvariable=self.quantity_var, justify="right", width=16, font=(self.font_family, 9))
        qty.grid(row=1, column=2, padx=7, pady=6, sticky="e")
        bind_persian_input(qty, live=False)
        if self.document_type == "return":
            build_rtl_field_caption(
                fields, "وضعیت کالای برگشتی", self.font_family, 8,
                c["surface"], c["text"], bold=True,
            ).grid(row=1, column=1, padx=7, pady=6, sticky="e")
            self.state_var = tk.StringVar(value="قرنطینه")
            ttk.Combobox(fields, textvariable=self.state_var, values=("قابل برداشت", "قرنطینه", "ضایعات"),
                         state="readonly", justify="right", width=14, font=(self.font_family, 8)).grid(
                             row=1, column=0, padx=7, pady=6, sticky="e")
        else:
            build_rtl_field_caption(
                fields, "تحویل‌گیرنده", self.font_family, 8,
                c["surface"], c["text"], bold=True,
            ).grid(row=1, column=1, padx=7, pady=6, sticky="e")
            self.receiver_var = tk.StringVar(value="")
            receiver = ttk.Entry(fields, textvariable=self.receiver_var, justify="right", width=20, font=(self.font_family, 9))
            receiver.grid(row=1, column=0, padx=7, pady=6, sticky="e")
            bind_persian_input(receiver, live=False)

        build_rtl_field_caption(
            fields, "منبع / محموله دقیق", self.font_family, 8,
            c["surface"], c["text"], bold=True,
        ).grid(row=2, column=3, padx=7, pady=6, sticky="e")
        self.source_var = tk.StringVar(value="")
        self.source_combo = ttk.Combobox(fields, textvariable=self.source_var, values=(), state="disabled",
                                         justify="right", width=72, font=(self.font_family, 8))
        self.source_combo.grid(row=2, column=0, columnspan=3, padx=7, pady=6, sticky="ew")
        self.source_combo.bind("<<ComboboxSelected>>", self._select_source)
        configure_rtl_combobox(self.source_combo, self.font_family, 8, self.theme_name, c)
        self._button(fields, "افزودن مقدار از این منبع", self._add_line, primary=True).grid(
            row=3, column=0, columnspan=4, padx=8, pady=(3, 8), sticky="e")

        staged_host = tk.Frame(
            self.form_body, bg=c["surface"], highlightbackground=c["border"], highlightthickness=1,
        )
        staged_host.pack(fill="both", expand=True, padx=12, pady=5)
        staged_head = tk.Frame(staged_host, bg=c["background"])
        staged_head.pack(fill="x", padx=8, pady=(7, 4))
        tk.Label(staged_head, text="ردیف‌های انتخاب‌شده برای ثبت", bg=c["background"], fg=c["navy"],
                 font=(self.font_family, 9, "bold"), anchor="e").pack(side="right", padx=3)
        self.remove_staged_button = self._button(
            staged_head, "حذف ردیف انتخابی از حواله", self._remove_staged_line,
        )
        self.remove_staged_button.pack(side="left", padx=3)
        self.prefill_notice_var = tk.StringVar(value=(
            "تمام مانده‌های قابل تحویل برای صدور حواله کامل آماده شده‌اند؛ برای تحویل جزئی، ردیف مربوط را حذف و مقدار واقعی را دوباره اضافه کنید."
            if self.preload_full_delivery else ""
        ))
        self.prefill_notice = tk.Label(
            staged_host, textvariable=self.prefill_notice_var, bg=c["background"], fg=c["muted"],
            font=(self.font_family, 8), anchor="e", justify="right",
        )
        if self.preload_full_delivery:
            self.prefill_notice.pack(fill="x", padx=9, pady=(0, 4))
        staged_table_host = tk.Frame(staged_host, bg=c["surface"])
        staged_table_host.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.staged_tree = ttk.Treeview(staged_table_host, columns=("state", "quantity", "source", "product"),
                                        show="headings", height=4)
        configure_kodkhoda_tree_rows(self.staged_tree, self.theme_name)
        for col, text, width in (("state", "وضعیت / توضیح", 140), ("quantity", "مقدار", 110),
                                 ("source", "منبع / علامت بار", 250), ("product", "کالا", 260)):
            self.staged_tree.heading(col, text=text, anchor="e")
            self.staged_tree.column(col, width=width, anchor="e", stretch=col in ("source", "product"))
        self.staged_tree.pack(side="right", fill="both", expand=True)
        staged_scroll = ttk.Scrollbar(staged_table_host, orient="vertical", command=self.staged_tree.yview)
        self.staged_tree.configure(yscrollcommand=staged_scroll.set)
        staged_scroll.pack(side="left", fill="y")
        bind_mousewheel_scrolling(self.staged_tree, staged_table_host, axis="y")

        if self.document_type == "return":
            build_rtl_field_caption(
                self.form_body, "علت برگشت", self.font_family, 8,
                c["background"], c["text"], bold=True,
            ).pack(fill="x", padx=12, anchor="e")
            self.reason_var = tk.StringVar(value="")
            self.reason_entry = ttk.Entry(self.form_body, textvariable=self.reason_var,
                                          justify="right", font=(self.font_family, 9))
            self.reason_entry.pack(fill="x", padx=10, pady=(2, 7), ipady=3)
            bind_persian_input(self.reason_entry, live=False)
        else:
            build_rtl_field_caption(
                self.form_body, "توضیحات تحویل", self.font_family, 8,
                c["background"], c["text"], bold=True,
            ).pack(fill="x", padx=12, anchor="e")
            self.delivery_notes_var = tk.StringVar(value="")
            self.delivery_notes_entry = ttk.Entry(self.form_body, textvariable=self.delivery_notes_var,
                                                  justify="right", font=(self.font_family, 9))
            self.delivery_notes_entry.pack(fill="x", padx=10, pady=(2, 7), ipady=3)
            bind_persian_input(self.delivery_notes_entry, live=False)

        actions = tk.Frame(self.top, bg=c["background"],
                           highlightbackground=c["border"], highlightthickness=1)
        actions.pack(side="bottom", fill="x", padx=10, pady=(3, 8))
        self._button(actions, "ثبت سند", self._submit, primary=True).pack(side="right", padx=3, pady=4)
        self._button(actions, "بستن", self.top.destroy).pack(side="left", padx=3, pady=4)

        bind_mousewheel_scrolling(self.form_canvas, self.form_body, axis="y")

    def _filter_invoice_options(self, *_args):
        query = self.invoice_search_var.get()
        filtered = [label for label in self.invoice_labels if search_matches(query, label)]
        self.invoice_combo.configure(values=tuple(filtered))
        current = self.invoice_var.get()
        if current and current not in filtered:
            self.invoice_var.set("")
            self._load_invoice()
        if not self.invoice_labels:
            self.invoice_filter_status_var.set("فاکتور فروش قطعی و آماده برای این عملیات پیدا نشد.")
        elif not filtered:
            self.invoice_filter_status_var.set("فاکتوری با این مشخصات پیدا نشد.")
        else:
            self.invoice_filter_status_var.set("{} فاکتور از {} فاکتور".format(
                to_persian_digits(len(filtered)), to_persian_digits(len(self.invoice_labels))))

    def _button(self, parent, title, callback, primary=False):
        c = self.colors
        return tk.Button(parent, text=title, command=callback, font=(self.font_family, 8, "bold"),
                         bg=c["accent"] if primary else c["surface"], fg="#FFFFFF" if primary else c["text"],
                         relief="flat" if primary else "solid", bd=0 if primary else 1, padx=9, pady=4)

    @staticmethod
    def _parse_base_quantity(value):
        raw = to_standard_digits(str(value or "")).strip()
        for separator in ("٬", ",", "،", " ", "\u00a0"):
            raw = raw.replace(separator, "")
        if not raw:
            return Decimal("0")
        try:
            quantity = Decimal(raw)
        except (InvalidOperation, ValueError):
            raise ValueError("مقدار باید عددی معتبر باشد؛ برای اعشار از نقطه استفاده کنید.")
        if not quantity.is_finite():
            raise ValueError("مقدار باید عددی متناهی باشد.")
        return quantity

    def _source_rows_for(self, line):
        key = "remaining_by_source" if self.document_type == "return" else "deliverable_by_source"
        return list(line.get(key) or ())

    def _staged_source_quantity(self, line_id, source_id):
        entry = self.staged.get(str(line_id), {})
        return sum((Decimal(str(item.get("base_quantity") or "0"))
                    for item in entry.get("allocations", ()) if str(item.get("source_id")) == str(source_id)), Decimal("0"))

    def _refresh_source_choices(self, line):
        self.current_line = line
        self.source_by_label = {}
        labels = []
        for source in self._source_rows_for(line):
            source_id = str(source.get("source_id") or "")
            if not source_id:
                continue
            mark = rtl_widget_text(format_cargo_mark_display(source.get("cargo_mark_snapshot") or "بدون علامت بار"))
            source_type_label = inventory_source_display_name(source.get("source_type_snapshot", ""))
            owner = source.get("owner_name_snapshot") or (
                "موجودی فروشگاه" if source_type_label == "موجودی فروشگاه" else "فروشگاه / بدون صاحب بار"
            )
            doc_no = source.get("source_document_no_snapshot") or "بدون شماره محموله"
            available = Decimal(str(source.get("base_quantity") or "0"))
            remaining = max(Decimal("0"), available - self._staged_source_quantity(line["id"], source_id))
            if remaining <= 0:
                continue
            label = "{} | {} | {} | منبع: {} | مانده: {} {}".format(
                mark, owner, to_persian_digits(doc_no), source_id[:8],
                _number_text(remaining), line.get("base_unit_name_snapshot", ""))
            self.source_by_label[label] = source
            labels.append(label)
        self.source_combo.configure(values=labels, state="readonly" if labels else "disabled")
        self.source_var.set(labels[0] if labels else "")
        self._select_source()

    def _select_source(self, _event=None):
        source = self.source_by_label.get(self.source_var.get())
        if not source or not self.current_line:
            self.quantity_var.set("")
            return
        remaining = max(Decimal("0"), Decimal(str(source.get("base_quantity") or "0")) -
                        self._staged_source_quantity(self.current_line["id"], source.get("source_id")))
        self.quantity_var.set(_number_text(remaining))

    def _load_invoice(self, _event=None):
        self.current_invoice = self.invoice_by_label.get(self.invoice_var.get())
        self.available_lines = []
        self.current_line = None
        self.staged = {}
        self.source_by_label = {}
        self.source_combo.configure(values=(), state="disabled")
        self.source_var.set("")
        for iid in self.available_tree.get_children(""):
            self.available_tree.delete(iid)
        for iid in self.staged_tree.get_children(""):
            self.staged_tree.delete(iid)
        if not self.current_invoice:
            return
        if self.document_type == "return":
            all_return_lines = self.service.get_returnable_lines(self.current_invoice["id"])
            self.available_lines = [
                line for line in all_return_lines
                if Decimal(str(line.get("remaining_base_quantity") or "0")) > 0
            ]
            remaining_key = "remaining_base_quantity"
            source_key = "remaining_by_source"
            if not self.available_lines:
                self.invoice_filter_status_var.set(
                    "برای این فاکتور مقدار تحویل‌شدهٔ برگشت‌نخورده باقی نمانده است."
                )
            elif any(not line.get("return_source_allocation_ready", True) for line in self.available_lines):
                self.invoice_filter_status_var.set(
                    "تخصیص منبع یکی از حواله‌های قدیمی کامل نیست؛ پیش از برگشت، منبع بار باید بررسی شود."
                )
        else:
            self.available_lines = self.service.get_deliverable_lines(self.current_invoice["id"])
            remaining_key = "remaining_deliverable_base_quantity"
            source_key = "deliverable_by_source"
        for line in self.available_lines:
            remaining = line.get(remaining_key, "0")
            source_marks = [item.get("cargo_mark_snapshot") or "بدون علامت" for item in line.get(source_key) or ()]
            cargo = "، ".join(dict.fromkeys(rtl_widget_text(format_cargo_mark_display(mark)) for mark in source_marks)) or "—"
            self.available_tree.insert("", "end", iid=str(line["id"]), values=(
                _number_text(remaining), line.get("base_unit_name_snapshot", ""), cargo,
                line.get("product_name_snapshot", "")))
        if self.document_type == "delivery" and hasattr(self, "receiver_var") and not self.receiver_var.get().strip():
            self.receiver_var.set(self.current_invoice.get("customer_name_snapshot", ""))
        # Select the first remaining line and its first available source so the
        # operator can register a full or partial handover with fewer clicks.
        children = self.available_tree.get_children("")
        if children:
            self.available_tree.selection_set(children[0])
            self.available_tree.focus(children[0])
            self._select_line()

    def _stage_all_remaining_delivery_lines(self):
        """Prepare all remaining invoice quantities, preserving each source allocation."""
        if self.document_type != "delivery" or not self.current_invoice:
            return
        staged = {}
        for line in self.available_lines:
            remaining = Decimal(str(line.get("remaining_deliverable_base_quantity") or "0"))
            if remaining <= 0:
                continue
            allocations = []
            for source in line.get("deliverable_by_source") or ():
                source_qty = Decimal(str(source.get("base_quantity") or "0"))
                source_id = str(source.get("source_id") or "").strip()
                if source_qty > 0 and source_id:
                    allocations.append({
                        "source_id": source_id,
                        "base_quantity": format(source_qty.normalize(), "f"),
                    })
            allocated = sum((Decimal(str(item["base_quantity"])) for item in allocations), Decimal("0"))
            if not allocations or allocated != remaining:
                continue
            line_id = str(line.get("id"))
            staged[line_id] = {
                "sales_line_id": line_id,
                "delivered_base_quantity": format(remaining.normalize(), "f"),
                "allocations": allocations,
            }
        self.staged = staged
        self._render_staged_lines()
        # Recalculate the editor against the staged allocations. When the
        # entire remaining quantity is preloaded, the source selector must be
        # disabled and the quantity entry cleared to avoid suggesting that the
        # same stock can be added a second time.
        if self.current_line:
            self._refresh_source_choices(self.current_line)
        remaining_lines = [
            line for line in self.available_lines
            if Decimal(str(line.get("remaining_deliverable_base_quantity") or "0")) > 0
        ]
        not_preloaded = [line for line in remaining_lines if str(line.get("id")) not in staged]
        if not_preloaded:
            self.prefill_notice_var.set(
                "برخی ردیف‌ها یا منابع به‌طور کامل قابل آماده‌سازی خودکار نبودند؛ آن‌ها را بررسی و مقدار قابل تحویل را دستی انتخاب کنید."
            )
        elif not remaining_lines:
            self.prefill_notice_var.set("برای این فاکتور ماندهٔ قابل تحویل پیدا نشد.")

    def _render_staged_lines(self):
        self.staged_tree.delete(*self.staged_tree.get_children(""))
        for key, item in self.staged.items():
            source = next((row for row in self.available_lines if str(row["id"]) == key), {})
            source_parts = []
            for allocation in item.get("allocations", ()):
                source_info = next((entry for entry in self._source_rows_for(source)
                                    if str(entry.get("source_id")) == str(allocation.get("source_id"))), {})
                mark = rtl_widget_text(format_cargo_mark_display(source_info.get("cargo_mark_snapshot") or "بدون علامت"))
                source_part = "{}: {}".format(mark, _number_text(allocation.get("base_quantity", "0")))
                if self.document_type == "return":
                    source_part += " / وضعیت: {}".format(allocation.get("stock_state") or item.get("stock_state", "قرنطینه"))
                source_parts.append(source_part)
            total_key = "returned_base_quantity" if self.document_type == "return" else "delivered_base_quantity"
            quantity = item.get(total_key, item.get("delivered_base_quantity", item.get("returned_base_quantity", "0")))
            self.staged_tree.insert("", "end", iid=key, values=(
                item.get("stock_state", "تحویل"), _number_text(quantity),
                "، ".join(source_parts), source.get("product_name_snapshot", "")))

    def _remove_staged_line(self):
        selected = self.staged_tree.selection()
        if not selected:
            messagebox.showinfo("حذف از حواله", "ابتدا ردیف موردنظر را از فهرست انتخاب کنید.", parent=self.top)
            return
        line_id = str(selected[0])
        self.staged.pop(line_id, None)
        self._render_staged_lines()
        line = next((row for row in self.available_lines if str(row.get("id")) == line_id), None)
        if line:
            # Return focus to the released invoice line so the operator can
            # immediately choose a smaller partial-delivery quantity.
            try:
                self.available_tree.selection_set(line_id)
                self.available_tree.focus(line_id)
                self.available_tree.see(line_id)
            except Exception:
                pass
            self._refresh_source_choices(line)

    def _select_line(self, _event=None):
        selected = self.available_tree.selection()
        if not selected:
            return
        line_id = selected[0]
        line = next((row for row in self.available_lines if str(row["id"]) == line_id), None)
        if not line:
            return
        self._refresh_source_choices(line)

    def _add_line(self):
        selected = self.available_tree.selection()
        if not selected:
            messagebox.showinfo("انتخاب کالا", "ابتدا ردیف موردنظر را از فهرست انتخاب کنید.", parent=self.top)
            return
        line_id = selected[0]
        line = next((row for row in self.available_lines if str(row["id"]) == line_id), None)
        source = self.source_by_label.get(self.source_var.get())
        if not line or not source:
            messagebox.showwarning("انتخاب منبع", "ابتدا منبع/محموله دقیق کالا را انتخاب کنید.", parent=self.top)
            return
        try:
            quantity = self._parse_base_quantity(self.quantity_var.get())
            if quantity <= 0:
                raise ValueError("مقدار باید بزرگ‌تر از صفر باشد.")
            source_id = str(source.get("source_id") or "")
            available = Decimal(str(source.get("base_quantity") or "0"))
            already_staged = self._staged_source_quantity(line_id, source_id)
            if quantity > available - already_staged:
                raise ValueError("مقدار واردشده از مانده این محموله بیشتر است.")
            existing = self.staged.get(line_id)
            state = self.state_var.get() if self.document_type == "return" else "تحویل"
            allocations = list(existing.get("allocations", ())) if existing else []
            # Keep each return disposition as a separate allocation. Only merge
            # when both the source and stock state are identical.
            same = next((item for item in allocations
                         if str(item.get("source_id")) == source_id
                         and (self.document_type != "return" or str(item.get("stock_state") or state) == state)), None)
            if same:
                same_qty = Decimal(str(same.get("base_quantity") or "0")) + quantity
                same["base_quantity"] = format(same_qty.normalize(), "f")
            else:
                allocation = {"source_id": source_id, "base_quantity": format(quantity.normalize(), "f")}
                if self.document_type == "return":
                    allocation["stock_state"] = state
                allocations.append(allocation)
            total_qty = sum((Decimal(str(item.get("base_quantity") or "0")) for item in allocations), Decimal("0"))
            staged_item = {
                "sales_line_id": line_id,
                "returned_base_quantity" if self.document_type == "return" else "delivered_base_quantity": format(total_qty.normalize(), "f"),
                "allocations": allocations,
            }
            if self.document_type == "return":
                states = {str(item.get("stock_state") or state) for item in allocations}
                staged_item["stock_state"] = next(iter(states)) if len(states) == 1 else "ترکیبی"
            self.staged[line_id] = staged_item
        except Exception as exc:
            messagebox.showwarning("مقدار / تخصیص نامعتبر", str(exc), parent=self.top)
            return

        self._render_staged_lines()
        # Refresh current selection so the source's remaining quantity is reflected.
        self._refresh_source_choices(line)

    def _submit(self):
        if not self.current_invoice:
            messagebox.showwarning("فاکتور اصلی", "ابتدا فاکتور فروش قطعی را انتخاب کنید.", parent=self.top)
            return
        if not self.staged:
            messagebox.showwarning("ردیف سند", "حداقل یک ردیف را به سند اضافه کنید.", parent=self.top)
            return
        try:
            if self.document_type == "return":
                reason = self.reason_var.get().strip()
                if len(reason) < 3:
                    raise SalesValidationError("علت برگشت را وارد کنید.")
                result = self.service.create_return(self.current_invoice["id"],
                    {"reason": reason, "lines": list(self.staged.values())}, self.actor_user_id)
                success = "برگشت {} ثبت شد و اعتبار مشتری {} است.".format(
                    to_persian_digits(result["document_no"]), _amount_text(result["customer_credit_minor"], result["base_currency"]))
            else:
                receiver = self.receiver_var.get().strip()
                if not receiver:
                    raise SalesValidationError("نام تحویل‌گیرنده را وارد کنید.")
                result = self.service.create_delivery_note(self.current_invoice["id"],
                    {"receiver_name": receiver, "notes": self.delivery_notes_var.get().strip(),
                     "lines": list(self.staged.values())}, self.actor_user_id)
                success = "حواله تحویل {} ثبت شد.".format(to_persian_digits(result["document_no"]))
            messagebox.showinfo("ثبت سند", success, parent=self.top)
            callback = self.on_saved
            callback_parent = self.parent
            self.top.destroy()
            if callable(callback):
                try:
                    callback_parent.after_idle(lambda saved_document=result: callback(saved_document))
                except Exception:
                    pass
        except Exception as exc:
            messagebox.showerror("ثبت سند", str(exc), parent=self.top)


def _delivery_allocation_is_store_owned(allocation, inventory_service=None):
    """Resolve whether an allocation belongs to the shop, preferring source truth.

    Historical sales allocation snapshots can contain a supplier's name/id in
    owner_* fields even when the actual inventory source is shop-owned. The
    inventory source record is authoritative; snapshots are only a fallback
    when that source no longer exists.
    """
    allocation = allocation or {}
    source_id = str(allocation.get("source_id") or "").strip()
    source_type = str(allocation.get("source_type_snapshot") or "").strip()
    owner_name = str(allocation.get("owner_name_snapshot") or "").strip()
    owner_id = str(allocation.get("owner_party_id_snapshot") or "").strip()

    # Prefer authoritative current source metadata where available. This also
    # repairs legacy allocations whose snapshot owner fields are inconsistent.
    db = getattr(inventory_service, "database", None) if inventory_service is not None else None
    if source_id and db is not None:
        try:
            source = db.connection.execute(
                "SELECT source_type,owner_party_id,owner_name FROM inventory_sources WHERE id=?",
                (source_id,),
            ).fetchone()
            if source:
                source_type = str(source["source_type"] or "").strip()
                owner_id = str(source["owner_party_id"] or "").strip()
                owner_name = str(source["owner_name"] or "").strip()
        except Exception:
            # Continue with the saved snapshot; failure to inspect a source
            # should not prevent the delivery register from opening.
            pass

    store_names = ("فروشگاه", "موجودی فروشگاه", "موجودی متعلق به فروشگاه")
    explicit_store_owner = owner_name in store_names or "موجودی متعلق به فروشگاه" in owner_name
    if source_type == "امانی":
        return False
    if owner_id and not explicit_store_owner:
        return False
    if explicit_store_owner:
        return not owner_id
    if source_type in ("خرید", "موجودی فروشگاه", "ملکی", "افتتاحیه فروشگاه", "تعدیل فروشگاه"):
        return not owner_id
    # For unknown historical sources, prefer not to falsely report the sale as
    # a shop-owned exit. It remains in the handover queue for operator review.
    return False

def _cash_settled_sales_invoice_ids(accounting_service, invoice_rows):
    """Return confirmed sales invoices fully paid by posted cash receipts.

    Invoice ownership (consignment versus shop stock) is intentionally irrelevant
    here. Only allocations backed by active, posted receipt transactions whose
    payment method is exactly cash qualify; credit, bank/card, reversed receipts,
    unallocated receipts, and partial cash payments do not.
    """
    database = getattr(accounting_service, "database", None) if accounting_service is not None else None
    connection = getattr(database, "connection", None) if database is not None else None
    get_open_balances = getattr(accounting_service, "get_open_document_balances", None)
    if connection is None or not callable(get_open_balances):
        return set()

    invoice_ids = list(dict.fromkeys(
        str(row.get("id") or "").strip()
        for row in (invoice_rows or ())
        if str(row.get("id") or "").strip()
    ))
    if not invoice_ids:
        return set()

    sources = {}
    cash_amounts = {}
    # Stay below SQLite's traditional 999-variable limit.
    for offset in range(0, len(invoice_ids), 400):
        chunk = invoice_ids[offset:offset + 400]
        placeholders = ",".join("?" for _ in chunk)
        source_rows = connection.execute(
            """SELECT document_id, currency_code, original_amount_minor
               FROM accounting_source_documents
               WHERE document_type='sales_invoice' AND document_id IN ({})""".format(placeholders),
            chunk,
        ).fetchall()
        for row in source_rows:
            sources[str(row["document_id"])] = {
                "currency": str(row["currency_code"] or ""),
                "amount": int(row["original_amount_minor"] or 0),
            }
        cash_rows = connection.execute(
            """SELECT a.document_id, a.currency_code, COALESCE(SUM(a.amount_minor),0) AS cash_minor
               FROM cash_transaction_allocations a
               JOIN cash_transactions t ON t.id=a.transaction_id
               WHERE a.allocation_type='sales_invoice'
                 AND a.document_id IN ({})
                 AND t.transaction_type='receipt'
                 AND t.status='posted'
                 AND t.method_code='cash'
               GROUP BY a.document_id, a.currency_code""".format(placeholders),
            chunk,
        ).fetchall()
        for row in cash_rows:
            key = (str(row["document_id"]), str(row["currency_code"] or ""))
            cash_amounts[key] = int(row["cash_minor"] or 0)

    candidates_by_currency = {}
    for invoice_id, source in sources.items():
        currency = source["currency"]
        amount = source["amount"]
        if amount <= 0 or cash_amounts.get((invoice_id, currency), 0) < amount:
            continue
        candidates_by_currency.setdefault(currency, []).append(invoice_id)

    cash_settled = set()
    for currency, ids in candidates_by_currency.items():
        try:
            balances = get_open_balances("sales_invoice", ids, currency)
        except Exception:
            # Missing or inconsistent accounting data must never be treated as
            # proof of payment; the report remains conservative until repaired.
            continue
        for invoice_id in ids:
            if int((balances or {}).get(invoice_id, 1) or 0) == 0:
                cash_settled.add(str(invoice_id))
    return cash_settled


def _is_active_confirmed_delivery_invoice(invoice):
    """Conservative guard used when reconciling historical delivery rows.

    The service query already requests confirmed, active sales, but legacy rows
    can carry deletion/cancellation metadata while their status field was not
    normalized. Such records must not create handover tasks merely because an
    old snapshot still says ``تأییدشده``.
    """
    if not isinstance(invoice, dict):
        return False
    status = normalize_persian_display(str(invoice.get("status") or "تأییدشده")).strip()
    status_key = status.replace("‌", "").replace("‏", "").replace(" ", "")
    if status_key not in ("تأییدشده", "تاییدشده", "confirmed"):
        return False
    try:
        if int(invoice.get("is_deleted") or 0) != 0:
            return False
    except (TypeError, ValueError):
        if str(invoice.get("is_deleted") or "").strip().lower() in ("true", "yes", "بله"):
            return False
    # Cancellation and deletion timestamps take precedence over a stale status
    # snapshot. They are intentionally read-only here: the audit record remains.
    for key in ("cancelled_at", "cancelled_by_user_id", "cancellation_reason", "deleted_at", "deleted_by_user_id"):
        if str(invoice.get(key) or "").strip():
            return False
    return True


def _should_exclude_returned_invoice_without_delivery(invoice_id, has_returned_quantity,
                                                      confirmed_delivery_invoice_ids):
    """Hide a legacy returned sale from pending-delivery work when no confirmed
    handover exists; its immutable accounting/return history remains untouched.
    """
    if not has_returned_quantity:
        return False
    confirmed_ids = {str(value or "") for value in (confirmed_delivery_invoice_ids or ())}
    return str(invoice_id or "") not in confirmed_ids


def summarize_sales_delivery_progress(invoice_lines, delivered_quantities_by_line,
                                      returned_quantities_by_line=None,
                                      store_owned_quantities_by_line=None,
                                      cash_settled=False):
    """Summarize delivery obligations, returns, shop-stock exits, and cash sales.

    Quantities are normalized to the invoice's base unit. A fully cash-settled
    sale is treated as an immediate exit regardless of whether the source is
    consignment stock or shop-owned stock. A fully returned sale retains its
    distinct return status.
    """
    returned_quantities_by_line = returned_quantities_by_line or {}
    store_owned_quantities_by_line = store_owned_quantities_by_line or {}
    total_lines = 0
    delivered_lines = 0
    remaining_lines = 0
    any_physical_delivery = False
    any_store_exit = False
    # True only when every positive-quantity invoice line is fully covered by
    # shop-owned stock. Such a sale is an inventory exit, not a pending cargo
    # handover, even if a redundant/legacy delivery note also exists.
    all_lines_store_owned = True
    all_fully_returned = True
    has_any_return = False
    for line in invoice_lines or ():
        line_id = str(line.get("id") or "")
        total = max(Decimal("0"), Decimal(str(line.get("base_quantity") or "0")))
        if total <= 0:
            continue
        total_lines += 1
        delivered = min(total, max(Decimal("0"), Decimal(str(delivered_quantities_by_line.get(line_id, "0") or "0"))))
        returned = min(total, max(Decimal("0"), Decimal(str(returned_quantities_by_line.get(line_id, "0") or "0"))))
        shop_owned = min(total, max(Decimal("0"), Decimal(str(store_owned_quantities_by_line.get(line_id, "0") or "0"))))
        if returned > 0:
            has_any_return = True
        if returned < total:
            all_fully_returned = False
        if shop_owned < total:
            all_lines_store_owned = False
        closed = min(total, delivered + returned + shop_owned)
        if closed > 0:
            delivered_lines += 1
        if closed < total:
            remaining_lines += 1
        any_physical_delivery = any_physical_delivery or delivered > 0
        any_store_exit = any_store_exit or shop_owned > 0
    if total_lines > 0 and all_fully_returned:
        status = "برگشت از فروش"
    elif total_lines == 0:
        status = "خروج خورده"
    elif cash_settled:
        # Cash settlement counts as immediate handover for any source ownership.
        # Normalize the progress counts too, so no remaining quantity contradicts
        # the displayed "خروج خورده" status. Full returns have priority above.
        status = "خروج خورده"
        delivered_lines = total_lines
        remaining_lines = 0
    elif all_lines_store_owned:
        # Store-owned stock has exited through the confirmed sale itself.
        status = "خروج خورده"
    elif remaining_lines == 0 and any_store_exit and not any_physical_delivery:
        status = "خروج خورده"
    elif remaining_lines == 0:
        status = "تحویل کامل"
    elif delivered_lines == 0:
        status = "تحویل نشده"
    else:
        status = "تحویل بخشی"
    return {
        "status": status,
        "total_lines": total_lines,
        "delivered_lines": delivered_lines,
        "remaining_lines": remaining_lines,
        "has_return": has_any_return,
        "fully_returned": bool(total_lines and all_fully_returned),
        "has_store_exit": any_store_exit,
    }


class SalesDeliveryManagementFrame(object):
    """Register for partial/full handover notes linked to confirmed sales invoices."""

    def __init__(self, parent, sales_service, actor_user_id, permissions,
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی", on_close=None,
                 initial_invoice_id=""):
        self.parent = parent
        self.service = sales_service
        self.attachments_service = getattr(parent.winfo_toplevel(), "_rasme_attachment_service", None)
        self.actor_user_id = str(actor_user_id or "")
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.on_close = on_close
        self.initial_invoice_id = str(initial_invoice_id or "")
        self.rows = []
        self.row_map = {}
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._build()
        enable_rtl_keyboard_navigation(self.frame)
        self.refresh()
        if self.initial_invoice_id:
            self.frame.after_idle(lambda: self.open_dialog(self.initial_invoice_id))

    def _build(self):
        c = self.colors
        build_kodkhoda_header(self.frame, "دفتر حواله‌های تحویل", self.font_family, self.theme_name,
                              height=UI_METRICS["form_header_height"])
        toolbar = tk.Frame(self.frame, bg=c["background"])
        toolbar.pack(fill="x", padx=8, pady=5)
        tk.Button(toolbar, text="صدور حواله از فاکتور فروش", command=self.open_dialog,
                  bg=c["accent"], fg="#FFFFFF", font=(self.font_family, 8, "bold"), relief="flat").pack(side="right", padx=3)
        tk.Button(toolbar, text="چاپ حواله", command=self.print_selected,
                  font=(self.font_family, 8), padx=7).pack(side="right", padx=3)
        tk.Button(toolbar, text="Excel", command=self.export_selected_excel,
                  font=(self.font_family, 8), padx=7).pack(side="right", padx=3)
        tk.Button(toolbar, text="فایل‌های ضمیمه", command=self.attach_selected,
                  font=(self.font_family, 8), padx=7).pack(side="right", padx=3)
        tk.Button(toolbar, text="به‌روزرسانی", command=lambda: self.refresh(retry_sync=True),
                  font=(self.font_family, 8), padx=7).pack(side="left", padx=3)
        host = tk.Frame(self.frame, bg=c["background"])
        host.pack(fill="both", expand=True, padx=8, pady=5)
        # Number is intentionally the first visible column; attachment details
        # remain available through the dedicated toolbar action and full reports.
        delivery_columns = ("number", "date", "invoice", "customer", "receiver", "creator", "created_time")
        self.tree = ttk.Treeview(host, columns=delivery_columns, displaycolumns=tuple(reversed(delivery_columns)),
                                 show="headings", height=16, selectmode="browse")
        headings = {"number": "شماره حواله", "date": "تاریخ حواله", "invoice": "فاکتور فروش",
                    "customer": "مشتری", "receiver": "تحویل‌گیرنده",
                    "creator": "کاربر ثبت‌کننده", "created_time": "تاریخ و ساعت ثبت"}
        widths = {"number": 160, "date": 105, "invoice": 145, "customer": 190, "receiver": 160,
                  "creator": 130, "created_time": 155}
        for col in self.tree["columns"]:
            self.tree.heading(col, text=headings[col], anchor="e")
            self.tree.column(col, width=widths[col], anchor="e", stretch=col in ("customer", "receiver"))
        make_treeview_responsive(self.tree, widths, min_width=55, fill_column="customer", anchors={"number": "e"})
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        self.tree.pack(side="right", fill="both", expand=True)
        scroll = ttk.Scrollbar(host, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="left", fill="y")
        self.tree.bind("<Double-1>", lambda _event: self.print_selected())

    def refresh(self):
        self.rows = self.service.list_delivery_notes()
        self.row_map = {str(row["id"]): row for row in self.rows}
        self.tree.delete(*self.tree.get_children(""))
        resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
        for row in self.rows:
            creator, created_time = record_audit_display(row, resolver)
            self.tree.insert("", "end", iid=str(row["id"]), values=(
                to_persian_digits(row.get("document_no", "")),
                to_persian_digits(row.get("jalali_date", "")),
                to_persian_digits(row.get("sales_document_no_snapshot", "")),
                row.get("customer_name_snapshot", ""), row.get("receiver_name", ""),
                creator, to_persian_digits(created_time)))

    def open_dialog(self, selected_invoice_id=None):
        if "sales.post" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز صدور حواله تحویل را ندارید.", parent=self.frame)
            return
        SalesBatchDocumentDialog(
            self.frame, self.service, self.actor_user_id,
            self.font_family, self.theme_name, "delivery",
            on_saved=self._on_delivery_note_saved,
            selected_invoice_id=str(selected_invoice_id or "") or None,
            preload_full_delivery=bool(selected_invoice_id),
        )

    def _on_delivery_note_saved(self, delivery_note):
        self.refresh()
        try:
            saved = self.service.get_delivery_note(delivery_note.get("id")) if delivery_note else None
            open_sales_delivery_print_preview(
                self.frame, self.service, saved or delivery_note, self.theme_name, self.attachments_service,
            )
        except Exception as exc:
            messagebox.showerror(
                "نمایش چاپ حواله",
                "حواله ثبت شد، اما بازکردن نسخهٔ آمادهٔ چاپ ممکن نشد. از دفتر حواله‌های تحویل می‌توانید دوباره آن را چاپ کنید.\n\nجزئیات: {}".format(exc),
                parent=self.frame,
            )

    def attach_selected(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("فایل‌های ضمیمه", "ابتدا حواله تحویل را انتخاب کنید.", parent=self.frame)
            return
        row = self.row_map.get(selected[0])
        service = getattr(self.frame.winfo_toplevel(), "_rasme_attachment_service", None)
        return open_attachment_manager(self.frame, service, "sales_delivery", selected[0],
            self.actor_user_id, self.font_family, self.theme_name,
            to_persian_digits((row or {}).get("document_no", "")), on_change=self.refresh)

    def export_selected_excel(self):
        selected=self.tree.selection()
        if not selected:
            messagebox.showinfo("انتخاب حواله","ابتدا حواله موردنظر را انتخاب کنید.",parent=self.frame)
            return
        doc=self.service.get_delivery_note(selected[0])
        if not doc:return
        headers=("ردیف","کالا","مقدار تحویل به واحد پایه","واحد پایه","معادل واحد فروش",
                 "واحد فروش","علامت بار","منبع / سند محموله")
        resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
        actor_name, registered_at = record_audit_display(doc, resolver)
        headers += ("ثبت‌کننده", "تاریخ و ساعت ثبت")
        rows=[]
        for index,line in enumerate(doc.get("lines") or (),1):
            # Keep source-document tracking while omitting cargo-owner names.
            rows.append((to_persian_digits(index),line.get("product_name_snapshot",""),
                _number_then_unit(line.get("delivered_base_quantity",""),line.get("base_unit_name_snapshot","")),
                line.get("base_unit_name_snapshot",""),
                _number_then_unit(line.get("delivered_sale_quantity",""),line.get("sale_unit_name_snapshot","")),
                line.get("sale_unit_name_snapshot",""),
                format_public_cargo_mark_display(line.get("cargo_mark_snapshot","")),
                format_allocation_source_display(
                    line.get("allocations") or (), line.get("base_unit_name_snapshot", ""),
                    include_cargo_mark=True,
                ),
                actor_name, registered_at))
        path=filedialog.asksaveasfilename(parent=self.frame,title="ذخیره حواله تحویل در قالب فایل اکسل",
            defaultextension=".xlsx",filetypes=(("فایل اکسل","*.xlsx"),),
            initialfile="حواله_تحویل_{}.xlsx".format(to_persian_digits(doc.get("document_no",""))))
        if not path:return
        footer="رسم کاسبی | حواله: {} | تاریخ: {} | فاکتور: {} | مشتری: {} | انبار: {} | تحویل‌گیرنده: {} | وضعیت: {}".format(
            to_persian_digits(doc.get("document_no","")),to_persian_digits(doc.get("jalali_date","")),
            to_persian_digits(doc.get("sales_document_no_snapshot","")),doc.get("customer_name_snapshot",""),
            doc.get("warehouse_name_snapshot",""),doc.get("receiver_name",""),doc.get("status",""))
        try:
            write_xlsx(path,"حواله تحویل",headers,rows,self.colors,footer_text=footer)
            with zipfile.ZipFile(path,"r") as workbook:
                bad=workbook.testzip()
                if bad:raise ValueError("ساختار فایل اکسل ناقص است: {}".format(bad))
            messagebox.showinfo("خروجی اکسل","فایل حواله ذخیره شد.",parent=self.frame)
        except Exception as exc:messagebox.showerror("خروجی اکسل",str(exc),parent=self.frame)

    def print_selected(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("انتخاب حواله", "ابتدا حواله موردنظر را انتخاب کنید.", parent=self.frame)
            return
        doc = self.service.get_delivery_note(selected[0])
        if not doc:
            return
        try:
            open_sales_delivery_print_preview(
                self.frame, self.service, doc, self.theme_name, self.attachments_service,
            )
        except Exception as exc:
            messagebox.showerror("چاپ حواله", str(exc), parent=self.frame)


class SalesDeliveryTrackingFrame(object):
    """Track handover completion for confirmed sales invoices."""

    def __init__(self, parent, sales_service, actor_user_id, permissions,
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی"):
        self.parent = parent
        self.service = sales_service
        self.actor_user_id = str(actor_user_id or "")
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self.rows = []
        self.row_map = {}
        self.delivered_quantities_by_line = {}
        self.frame = tk.Frame(parent, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        self._build()
        enable_rtl_keyboard_navigation(self.frame)
        self.refresh()

    def _build(self):
        c = self.colors
        build_kodkhoda_header(
            self.frame, "پیگیری وضعیت تحویل کالا", self.font_family, self.theme_name,
            height=UI_METRICS["form_header_height"],
        )
        toolbar = tk.Frame(self.frame, bg=c["background"])
        toolbar.pack(fill="x", padx=8, pady=5)
        self.create_button = tk.Button(
            toolbar, text="صدور حواله برای فاکتور انتخاب‌شده", command=self.open_selected_invoice_delivery,
            bg=c["accent"], fg="#FFFFFF", font=(self.font_family, 8, "bold"), relief="flat",
        )
        self.create_button.pack(side="right", padx=3)
        tk.Button(toolbar, text="سوابق عملیات", command=self.show_audit_history,
                  font=(self.font_family, 8), padx=7).pack(side="right", padx=3)
        tk.Button(toolbar, text="به‌روزرسانی", command=self.refresh,
                  font=(self.font_family, 8), padx=7).pack(side="left", padx=3)
        host = tk.Frame(self.frame, bg=c["background"])
        host.pack(fill="both", expand=True, padx=8, pady=5)
        columns = ("number", "date", "customer", "status", "sync", "delivered", "remaining", "creator", "created_time")
        self.tree = ttk.Treeview(host, columns=columns, displaycolumns=tuple(reversed(columns)),
                                 show="headings", height=16, selectmode="browse")
        headers = {
            "number": "شماره فاکتور", "date": "تاریخ فاکتور", "customer": "مشتری",
            "status": "وضعیت تحویل / خروج", "sync": "وضعیت ثبت موجودی",
            "delivered": "ردیف‌های انجام‌شده", "remaining": "ردیف‌های باقی‌مانده",
            "creator": "کاربر ثبت‌کننده", "created_time": "تاریخ و ساعت ثبت",
        }
        widths = {"number": 155, "date": 105, "customer": 205, "status": 135,
                  "sync": 150, "delivered": 120, "remaining": 125,
                  "creator": 130, "created_time": 155}
        for column in columns:
            self.tree.heading(column, text=headers[column], anchor="e")
            self.tree.column(column, width=widths[column], anchor="e",
                             stretch=column == "customer")
        make_treeview_responsive(self.tree, widths, min_width=52, fill_column="customer", anchors={"number": "e"})
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        self.tree.tag_configure("delivered_complete", background="#DDF4E4", foreground="#17653D")
        self.tree.tag_configure("delivered_partial", background="#FFF2C6", foreground="#805B00")
        self.tree.tag_configure("not_delivered", background="#FDE2E2", foreground="#9B1C1C")
        self.tree.tag_configure("pending_sync", background="#FFF0D7", foreground="#8A4B08")
        self.tree.tag_configure("store_exited", background="#DCEBFF", foreground="#204F82")
        self.tree.tag_configure("returned", background="#E8E1F2", foreground="#4B356F")
        self.tree.pack(side="right", fill="both", expand=True)
        scroll = ttk.Scrollbar(host, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="left", fill="y")
        self.tree.bind("<Double-1>", lambda _event: self.open_selected_invoice_delivery())
        self.status_var = tk.StringVar(value="فقط فاکتورهای قطعی فروش در این فهرست نمایش داده می‌شوند.")
        tk.Label(
            self.frame, textvariable=self.status_var, font=(self.font_family, 8),
            bg=c["background"], fg=c["muted"], anchor="e", justify="right",
        ).pack(fill="x", padx=10, pady=(2, 5))

    def refresh(self, retry_sync=False):
        sync_errors = []
        # An explicit refresh may request a retry, but a denied/failed retry
        # must not suppress the read-only delivery report.
        if retry_sync:
            try:
                self.service.retry_inventory_sync(self.actor_user_id)
            except Exception as sync_exc:
                sync_errors.append(str(sync_exc)[:250])
        try:
            delivery_notes = self.service.list_delivery_notes()
            confirmed_delivery_invoice_ids = {
                str(note_row.get("sales_invoice_id") or "")
                for note_row in delivery_notes
                if str(note_row.get("status") or "") == "قطعی"
            }
            delivered = {}
            # Only confirmed handover notes count as physically delivered.
            for note_row in delivery_notes:
                if str(note_row.get("status") or "") != "قطعی":
                    continue
                note = self.service.get_delivery_note(note_row["id"])
                for line in (note or {}).get("lines", ()):
                    line_id = str(line.get("sales_line_id") or "")
                    if not line_id:
                        continue
                    delivered[line_id] = delivered.get(line_id, Decimal("0")) + Decimal(
                        str(line.get("delivered_base_quantity") or "0")
                    )
            listed_invoices = self.service.list_invoices(status="تأییدشده")
            invoices = [row for row in listed_invoices
                        if _is_active_confirmed_delivery_invoice(row)]
            # Keep legacy cancelled/deleted snapshots out of handover tasks and
            # report how many were excluded without changing their source records.
            inactive_excluded = max(0, len(listed_invoices or ()) - len(invoices))
        except Exception as exc:
            messagebox.showerror("پیگیری تحویل", str(exc), parent=self.frame)
            return
        self.delivered_quantities_by_line = delivered
        # Cash payment closes delivery tracking for both consignment and shop-owned
        # sales. Resolve it from posted cash receipts and the ledger's remaining
        # balance; never infer payment from inventory ownership or an unposted row.
        context = getattr(self.frame.winfo_toplevel(), "_rasme_financial_context", {}) or {}
        accounting_service = context.get("accounting_service") if isinstance(context, dict) else None
        cash_settled_invoice_ids = _cash_settled_sales_invoice_ids(accounting_service, invoices)
        self.rows = []
        self.row_map = {}
        fully_returned_excluded = 0
        cash_settled_excluded = 0
        return_without_delivery_excluded = 0
        self.tree.delete(*self.tree.get_children(""))
        # Inventory source ownership is stable during one refresh; cache each
        # source lookup across all invoices to keep the report responsive.
        source_ownership_cache = {}
        inventory_service = getattr(self.service, "inventory_service", None)
        for invoice_row in invoices:
            invoice = self.service.get_invoice(invoice_row["id"])
            if not invoice:
                continue
            # Reconcile the current parent record, not just the register's old
            # list snapshot. This removes stale delivery rows for soft-deleted or
            # cancelled invoices whose legacy status was never fully updated.
            if not _is_active_confirmed_delivery_invoice(invoice):
                # Count a legacy/stale list row that is cancelled/deleted in the
                # current parent record, without rewriting the source invoice.
                inactive_excluded += 1
                continue
            lines = invoice.get("lines", ())
            returned = {}
            shop_owned = {}
            returned_totals = getattr(self.service, "_returned_line_totals", None)
            for line in lines:
                line_id = str(line.get("id") or "")
                total = max(Decimal("0"), Decimal(str(line.get("base_quantity") or "0")))
                if callable(returned_totals):
                    try:
                        returned_qty = returned_totals(line_id)[0]
                    except Exception:
                        returned_qty = Decimal("0")
                else:
                    returned_qty = Decimal("0")
                returned[line_id] = min(total, max(Decimal("0"), Decimal(str(returned_qty or "0"))))
                owned = Decimal("0")
                for alloc in (line.get("allocations") or ()):
                    source_id = str(alloc.get("source_id") or "")
                    if source_id not in source_ownership_cache:
                        source_ownership_cache[source_id] = _delivery_allocation_is_store_owned(
                            alloc, inventory_service
                        )
                    if source_ownership_cache[source_id]:
                        owned += Decimal(str(alloc.get("base_quantity") or "0"))
                shop_owned[line_id] = min(total, max(Decimal("0"), owned))
            invoice_id_for_delivery = str(invoice.get("id") or "")
            has_returned_quantity = any(quantity > 0 for quantity in returned.values())
            if _should_exclude_returned_invoice_without_delivery(
                    invoice_id_for_delivery, has_returned_quantity, confirmed_delivery_invoice_ids):
                # Legacy invalid cycle: an old return was recorded without a
                # handover note. Keep it in return/accounting history but don't
                # misrepresent it as an outstanding physical-delivery task.
                return_without_delivery_excluded += 1
                continue
            progress = summarize_sales_delivery_progress(
                lines, delivered, returned, shop_owned,
                cash_settled=str(invoice.get("id") or "") in cash_settled_invoice_ids,
            )
            # Delivery/exit progress is independent from the inventory outbox.
            # Fully cash-settled sales are "خروج خورده" for all ownership types;
            # inventory synchronization warnings remain visible in their own column.
            status = progress["status"]
            if status == "برگشت از فروش":
                # A fully returned sale remains in the immutable sales/return
                # history, but must not linger as a physical handover task.
                fully_returned_excluded += 1
                continue
            if str(invoice.get("id") or "") in cash_settled_invoice_ids:
                # A fully paid cash sale is already treated as exited by the
                # accounting rule above. Do not retain it as an outstanding
                # delivery-tracking row after that immediate exit.
                cash_settled_excluded += 1
                continue
            sync_status = inventory_sync_display(
                invoice_row.get("inventory_sync_status", "بدون نیاز"),
                invoice_row.get("inventory_sync_error", ""),
            )
            item = dict(invoice_row)
            item.update(progress)
            item["delivery_status"] = status
            item["inventory_sync_display"] = sync_status
            self.rows.append(item)
            iid = str(item["id"])
            self.row_map[iid] = item
            if status == "تحویل کامل":
                row_tag = "delivered_complete"
            elif status == "تحویل بخشی":
                row_tag = "delivered_partial"
            elif status == "تحویل نشده":
                row_tag = "not_delivered"
            elif status == "خروج خورده":
                row_tag = "store_exited"
            elif status == "برگشت از فروش":
                row_tag = "returned"
            else:
                row_tag = "pending_sync"
            resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
            creator, created_time = record_audit_display(item, resolver)
            self.tree.insert("", "end", iid=iid, values=(
                to_persian_digits(item.get("document_no", "")),
                to_persian_digits(item.get("jalali_date", "")),
                item.get("customer_name_snapshot", ""), status, sync_status,
                to_persian_digits(progress["delivered_lines"]),
                to_persian_digits(progress["remaining_lines"]), creator,
                to_persian_digits(created_time),
            ), tags=(row_tag,))
        summary_text = (
            "فاکتورهای قطعی: {} | تحویل کامل: {} | تحویل بخشی: {} | خروج خورده: {} | برگشت از فروش: {} | تحویل نشده: {} | نیازمند همگام‌سازی موجودی: {}".format(
                to_persian_digits(len(self.rows)),
                to_persian_digits(sum(1 for row in self.rows if row["delivery_status"] == "تحویل کامل")),
                to_persian_digits(sum(1 for row in self.rows if row["delivery_status"] == "تحویل بخشی")),
                to_persian_digits(sum(1 for row in self.rows if row["delivery_status"] == "خروج خورده")),
                to_persian_digits(sum(1 for row in self.rows if row["delivery_status"] == "برگشت از فروش")),
                to_persian_digits(sum(1 for row in self.rows if row["delivery_status"] == "تحویل نشده")),
                to_persian_digits(sum(1 for row in self.rows if str(row.get("inventory_sync_status") or "") not in ("ثبت‌شده", "بدون نیاز"))),
            )
        )
        if inactive_excluded:
            summary_text += " | فاکتورهای لغوشده یا حذف‌شده خارج از پیگیری: {}".format(
                to_persian_digits(inactive_excluded)
            )
        if fully_returned_excluded:
            summary_text += " | برگشت کامل خارج از پیگیری تحویل: {}".format(
                to_persian_digits(fully_returned_excluded)
            )
        if return_without_delivery_excluded:
            summary_text += " | برگشت‌های قدیمی بدون حواله از فهرست تحویل خارج شدند: {}".format(
                to_persian_digits(return_without_delivery_excluded)
            )
        if cash_settled_excluded:
            summary_text += " | فروش نقدی تسویه‌شده خارج از پیگیری: {}".format(
                to_persian_digits(cash_settled_excluded)
            )
        if sync_errors:
            summary_text += " | همگام‌سازی انجام نشد؛ فهرست بدون تغییر نمایش داده شد"
        self.status_var.set(summary_text)

    def show_audit_history(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("سوابق عملیات", "ابتدا فاکتور را انتخاب کنید.", parent=self.frame)
            return
        invoice = self.row_map.get(selected[0]) or {}
        invoice_id = str(invoice.get("id") or "")
        document_no = str(invoice.get("document_no") or "")
        root = self.frame.winfo_toplevel()
        audit_service = getattr(root, "_rasme_audit_trail_service", None)
        if audit_service is None:
            messagebox.showwarning("سوابق عملیات", "دفتر ممیزی در این نشست در دسترس نیست.", parent=self.frame)
            return
        try:
            events = {}
            for query in (invoice_id, document_no):
                if query:
                    for event in audit_service.list_events(search=query, limit=None):
                        events[str(event.get("event_id") or event.get("sequence"))] = event
            rows = sorted(events.values(), key=lambda item: int(item.get("sequence") or 0), reverse=True)
        except Exception as exc:
            messagebox.showerror("سوابق عملیات", "خواندن سوابق انجام نشد.\n{}".format(exc), parent=self.frame)
            return
        window = tk.Toplevel(self.frame)
        window.title("سوابق عملیات فاکتور {}".format(document_no))
        window.configure(bg=self.colors["background"])
        window.transient(root)
        tk.Label(window, text="سوابق عملیات فاکتور {}".format(to_persian_digits(document_no)),
                 bg=self.colors["navy"], fg="#FFFFFF", font=(self.font_family, 11, "bold"),
                 anchor="e", padx=10, pady=8).pack(fill="x")
        columns = ("time", "actor", "action", "entity", "outcome", "summary")
        tree = ttk.Treeview(window, columns=columns, displaycolumns=tuple(reversed(columns)),
                            show="headings", height=14)
        headers = {"time": "تاریخ و ساعت", "actor": "کاربر", "action": "عملیات",
                   "entity": "شناسه رکورد", "outcome": "نتیجه", "summary": "شرح تغییرات"}
        widths = {"time": 155, "actor": 130, "action": 150, "entity": 120, "outcome": 120, "summary": 320}
        for col in columns:
            tree.heading(col, text=headers[col], anchor="e")
            tree.column(col, width=widths[col], minwidth=55, anchor="e", stretch=col == "summary")
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        make_treeview_responsive(tree, widths, min_width=55, fill_column="summary")
        for event in rows:
            try:
                summary = json.loads(event.get("summary_json") or "{}")
                summary_text = "؛ ".join("{}: {}".format(key, value) for key, value in summary.items())
            except Exception:
                summary_text = str(event.get("summary_json") or "")
            try:
                from rasme_kasebi_persian.core.jalali import format_local_jalali_datetime
                time_text = format_local_jalali_datetime(event.get("occurred_at"), include_seconds=True)
            except Exception:
                time_text = str(event.get("occurred_at") or "")
            tree.insert("", "end", values=(to_persian_digits(time_text), event.get("actor_name") or "",
                event.get("action") or "", to_persian_digits(event.get("entity_id") or ""),
                event.get("outcome") or "", to_persian_digits(summary_text)))
        tree.pack(fill="both", expand=True, padx=8, pady=8)
        if not rows:
            tk.Label(window, text="سابقه‌ای برای این فاکتور در دفتر ممیزی پیدا نشد.",
                     bg=self.colors["background"], fg=self.colors["muted"],
                     font=(self.font_family, 9)).pack(fill="x", padx=8, pady=5)
        build_kodkhoda_button(window, "بستن", window.destroy, self.font_family,
                              self.theme_name).pack(anchor="e", padx=8, pady=(0, 8))
        window.minsize(720, 360)
        window.geometry("1000x520")

    def open_selected_invoice_delivery(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("انتخاب فاکتور", "ابتدا فاکتور فروش را انتخاب کنید.", parent=self.frame)
            return
        if "sales.post" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز صدور حواله تحویل را ندارید.", parent=self.frame)
            return
        invoice_id = selected[0]
        invoice = self.row_map.get(invoice_id)
        if not invoice or invoice.get("inventory_sync_status") != "ثبت‌شده":
            messagebox.showwarning(
                "آماده نبودن فاکتور",
                "تا زمان ثبت قطعی اثر فاکتور در موجودی، حواله تحویل صادر نمی‌شود.",
                parent=self.frame,
            )
            return
        SalesBatchDocumentDialog(
            self.frame, self.service, self.actor_user_id, self.font_family,
            self.theme_name, "delivery", on_saved=self._on_delivery_note_saved,
            selected_invoice_id=invoice_id,
        )
        self.refresh()

    def _on_delivery_note_saved(self, delivery_note):
        self.refresh()
        try:
            service = self.service
            saved = service.get_delivery_note(delivery_note.get("id")) if delivery_note else None
            attachments = getattr(self.frame.winfo_toplevel(), "_rasme_attachment_service", None)
            open_sales_delivery_print_preview(
                self.frame, service, saved or delivery_note, self.theme_name, attachments,
            )
        except Exception as exc:
            messagebox.showerror(
                "نمایش چاپ حواله",
                "حواله ثبت شد، اما بازکردن نسخهٔ آمادهٔ چاپ ممکن نشد. از دفتر حواله‌های تحویل می‌توانید دوباره آن را چاپ کنید.\n\nجزئیات: {}".format(exc),
                parent=self.frame,
            )


class _ReasonDialog(object):
    """پنجره مشترک دریافت علت لغو پیش‌نویس و پیش‌فاکتور."""
    @staticmethod
    def ask(parent, font_family, theme_name, title):
        colors = theme_colors(theme_name)
        top = tk.Toplevel(parent)
        enable_rtl_keyboard_navigation(top)
        top.title(title)
        top.configure(bg=colors["background"])
        top.geometry("480x160")
        top.transient(parent.winfo_toplevel())
        top.grab_set()
        result = {"value": None}
        variable = tk.StringVar(value="")
        tk.Label(top, text=title, bg=colors["background"], fg=colors["navy"],
                 font=(font_family, 10, "bold"), anchor="e").pack(fill="x", padx=10, pady=10)
        entry = ttk.Entry(top, textvariable=variable, justify="right", font=(font_family, 9))
        entry.pack(fill="x", padx=10, pady=5, ipady=4)
        bind_persian_input(entry, live=False)
        def accept():
            value = variable.get().strip()
            if len(value) < 5:
                messagebox.showwarning("علت لغو", "علت را با حداقل پنج نویسه وارد کنید.", parent=top)
                return
            result["value"] = value
            top.destroy()
        actions = tk.Frame(top, bg=colors["background"])
        actions.pack(fill="x", padx=10, pady=8)
        tk.Button(actions, text="تأیید", command=accept, bg=colors["accent"], fg="#FFFFFF",
                  font=(font_family, 8, "bold"), relief="flat", padx=10, pady=3).pack(side="right")
        tk.Button(actions, text="انصراف", command=top.destroy, font=(font_family, 8), padx=8, pady=3).pack(side="left")
        fit_toplevel_to_screen(top, 480, 160, min_width=360, min_height=140, margin_y=60)
        entry.focus_set()
        top.wait_window()
        return result["value"]
