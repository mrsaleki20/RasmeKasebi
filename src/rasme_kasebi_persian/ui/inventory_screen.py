"""Stage 8 inventory management screen: source traceability and stock ledger."""
# STAGE571_INVENTORY_STATE_REDESIGN
import html
import json
import re
import tempfile
import zipfile
from datetime import datetime, date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter as tk


from rasme_kasebi_persian.ui.responsive_treeview import make_treeview_responsive
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, configure_kodkhoda_treeview, configure_kodkhoda_tree_rows,
    insert_kodkhoda_row, build_kodkhoda_header, build_rtl_field_caption,
    build_kodkhoda_button,
)
from rasme_kasebi_persian.ui.brand_assets import get_brand_asset_paths
from rasme_kasebi_persian.core.jalali import to_persian_digits, format_jalali, jalali_to_gregorian
from rasme_shared_core.inventory import InventoryError
from rasme_shared_core.sales import format_cargo_mark_display
from rasme_shared_core.persian_text import rtl_widget_text
from rasme_kasebi_persian.ui.record_labels import warehouse_choice_label
from rasme_kasebi_persian.ui.localized_excel import write_xlsx
from rasme_shared_core.persian_text import (
    to_standard_digits, to_standard_decimal_text, normalize_persian_display, rtl_quantity_text,
    rtl_isolated_text_run, search_matches, bind_persian_input,
)
from rasme_kasebi_persian.ui.local_printing import open_local_html_file
from rasme_kasebi_persian.ui.sales_printing import build_sales_invoice_html
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_kasebi_persian.ui.approval_printing import get_current_digital_approval
from rasme_kasebi_persian.ui.attachments_dialog import (
    open_attachment_manager, attachment_counts_for_rows, attachment_indicator,
)
from rasme_kasebi_persian.ui.searchable_record_picker import SearchableRecordPicker
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen, fit_toplevel_geometry
from rasme_kasebi_persian.ui.date_field import build_jalali_date_input


from rasme_shared_core.print_footer import FOOTER_TEXT, FOOTER_EXCEL_TEXT, FOOTER_CSS, footer_html
from rasme_kasebi_persian.ui.report_layout import (
    metadata_grid_html, subtitle_to_metadata_fields, report_layout_css, record_audit_display,
    directional_report_value_html,
)


def _sales_invoice_reference_from_history(item):
    """Return the source sales-invoice number for a sale-out ledger movement."""
    item = dict(item or {})
    try:
        details = json.loads(item.get("details_json") or "{}")
    except (TypeError, ValueError):
        details = {}
    movement_type = str(details.get("movement_type") or "")
    event_type = str(item.get("event_type") or "")
    sales_no = str(details.get("sales_no") or "").strip()
    if movement_type != "sale_out" and not (event_type == "فروش" and sales_no):
        return ""
    return sales_no


def _inventory_history_document_number_from_history(item, details=None):
    """Resolve the outward-facing document number for one inventory movement."""
    item = dict(item or {})
    if not isinstance(details, dict):
        try:
            details = json.loads(item.get("details_json") or "{}")
        except (TypeError, ValueError):
            details = {}
    return str(
        _sales_invoice_reference_from_history(item)
        or details.get("invoice_no")
        or details.get("purchase_return_no")
        or details.get("purchase_no")
        or details.get("document_no")
        or ""
    ).strip()


def _inventory_history_operation_description(item, details=None):
    """Return a clear operation/reason phrase for the description column.

    Examples: 'فروش' or 'برگشت از فروش — خرابی کالا'. The value is plain
    Persian prose; invoice/document identifiers are intentionally excluded.
    """
    item = dict(item or {})
    if not isinstance(details, dict):
        try:
            details = json.loads(item.get("details_json") or "{}")
        except (TypeError, ValueError):
            details = {}
    event = normalize_persian_display(str(item.get("event_type") or "").strip())
    if event == "فاکتور فروش":
        event = "فروش"
    reason = ""
    for key in ("reason", "return_reason", "operation_reason", "description"):
        candidate = details.get(key)
        if candidate not in (None, ""):
            reason = normalize_persian_display(str(candidate).strip())
            if reason:
                break
    if reason:
        if event and reason != event and not reason.startswith(event):
            return "{} — {}".format(event, reason)
        return reason
    return event or "—"


def _display_number(value, grouped=True):
    try:
        number = Decimal(str(value if value is not None else "0"))
        if grouped and number == number.to_integral_value():
            rendered = "{:,.0f}".format(number).replace(",", "٬")
        else:
            rendered = format(number.normalize(), "f")
            if grouped:
                left, dot, right = rendered.partition(".")
                left = "{: ,}".format(int(left)).replace(" ", "").replace(",", "٬")
                rendered = left + (dot + right if dot else "")
        return to_persian_digits(rendered)
    except (InvalidOperation, ValueError, TypeError):
        return to_persian_digits(str(value if value is not None else "—"))


def _jalali_stamp(value):
    if not value:
        return ""
    raw = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        date_text = format_jalali(parsed.date(), persian_digits=True)
        return "{} {}".format(date_text, to_persian_digits(parsed.strftime("%H:%M:%S")))
    except (TypeError, ValueError):
        try:
            parsed_date = datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
            return format_jalali(parsed_date, persian_digits=True)
        except (TypeError, ValueError):
            return to_persian_digits(str(value))


def _jalali_now_stamp(now=None):
    """Return the local report creation timestamp with a Jalali date."""
    now = now or datetime.now().astimezone()
    return "{} {}".format(
        format_jalali(now.date(), persian_digits=True),
        to_persian_digits(now.strftime("%H:%M")),
    )


def _quantity_text(value, unit):
    """Render quantity + unit in the canonical RTL-safe amount-first order."""
    return rtl_quantity_text(_display_number(value), normalize_persian_display(unit or "").strip())


def _inventory_history_detail_display(value):
    """Legacy helper retained for existing callers and regression compatibility.

    The live history Treeview no longer mixes an invoice number with this
    Persian description value; it now renders the number in a dedicated
    column. This helper remains available for any plain detail text callers.
    """
    text = normalize_persian_display(value or "")
    if re.search(r"[؀-ۿ]", text) and re.search(r"[A-Za-z0-9۰-۹٠-٩]", text):
        return rtl_isolated_text_run(text)
    return text


def _inventory_history_invoice_number_display(value):
    """Render a document number as one standalone left-to-right Treeview value.

    The invoice number has its own column in the inventory-history card. A
    legacy Treeview cell cannot reliably mix Persian prose and a Latin-prefixed
    document ID on all supported Windows/Tk builds, even with LRM marks. Keep
    the complete identifier inside a classic LTR embedding instead of mixing
    it with the Persian description column. Source/storage values stay intact.
    """
    text = to_persian_digits(normalize_persian_display(value or "").strip())
    if not text:
        return ""
    return "\u202a{}\u202c".format(text)


def _remaining_kg_text(row, unit_lookup=None):
    """Convert remaining base quantity to kilograms only for mass base units."""
    unit_lookup = unit_lookup or {}
    unit_id = str(row.get("base_unit_id") or "")
    unit_info = unit_lookup.get(unit_id, {}) if isinstance(unit_lookup, dict) else {}
    dimension = str(unit_info.get("dimension") or "")
    factor_raw = unit_info.get("weight_to_kg_factor")
    if not dimension:
        unit_name = normalize_persian_display(row.get("base_unit_name") or "").replace(" ", "")
        fallback = {"گرم": "0.001", "کیلوگرم": "1", "کیلو": "1", "تن": "1000"}
        if unit_name in fallback:
            dimension, factor_raw = "وزن", fallback[unit_name]
    if dimension != "وزن" or factor_raw in (None, ""):
        return "—"
    try:
        factor = Decimal(to_standard_decimal_text(factor_raw))
        # Kilogram display is explicitly the sellable quantity, not the current
        # quarantine/waste bucket represented by this row.
        quantity = Decimal(str(row.get("available_balance", row.get("balance") or "0")))
        if not factor.is_finite() or factor <= 0:
            return "—"
        return _quantity_text(quantity * factor, "کیلوگرم")
    except (InvalidOperation, TypeError, ValueError):
        return "—"


def _inventory_display_values(row, unit_lookup=None):
    source_type = row.get("source_type") or "امانی"
    base_unit = row.get("base_unit_name") or "واحد پایه"
    owner_supplier = row.get("supplier_name", "") if source_type == "خرید" else row.get("owner_name", "")
    document_number = row.get("source_document_no") or row.get("consignment_no", "")
    warehouse_display = row.get("warehouse_name", "")
    if row.get("_stage571_virtual_legacy_waste"):
        warehouse_display = "{} — سابقهٔ تاریخی (بدون انتقال فیزیکی)".format(warehouse_display)
    return {
        "code": to_persian_digits(row.get("product_code", "")),
        "document": to_persian_digits(document_number),
        "owner": owner_supplier,
        "source_type": source_type,
        "product": row.get("product_name", ""),
        "unit": base_unit,
        "mark": format_cargo_mark_display(row.get("cargo_mark", "")),
        "grade": row.get("grade", ""),
        "warehouse": warehouse_display,
        "opening": _quantity_text(row.get("opening_quantity", 0), base_unit),
        # General stock columns must never count quarantine or waste as
        # available. Keep the row's own bucket amount in a separately labelled
        # column so these statuses remain auditable without implying sellability.
        "balance_base": _quantity_text(row.get("available_balance", row.get("balance", 0)), base_unit),
        "balance_kg": _remaining_kg_text(row, unit_lookup),
        "state_balance": _quantity_text(row.get("state_balance", row.get("balance", 0)), base_unit),
        "state": row.get("stock_state", ""),
    }


def _safe(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def _data_uri(path):
    import base64
    try:
        suffix = Path(path).suffix.lower()
        media = "image/png" if suffix == ".png" else "image/jpeg"
        return "data:{};base64,{}".format(media, base64.b64encode(Path(path).read_bytes()).decode("ascii"))
    except (OSError, TypeError, ValueError):
        return ""


def build_inventory_report_html(rows, theme_name, title="گزارش موجودی انبار", subtitle="", source_type=None,
                                unit_lookup=None, prepared_by="", user_display_name_resolver=None):
    """Build a self-contained inventory report with the same columns as the live stock table."""
    palette = theme_colors(theme_name)
    assets = get_brand_asset_paths(theme_name)
    company = _data_uri(assets["company_header_theme"])
    product = _data_uri(assets["rasme_header_theme"])
    # Concise, explicit two-line captions avoid clipped labels on landscape A4.
    # Full meanings are preserved while redundant words are removed from the
    # narrowest headings; the table enforces a readable header-row height.
    report_headers = (
        "کد کالا", "سند<br>ورود", "مالک /<br>تأمین‌کننده", "منشأ",
        "نام<br>کالا", "واحد<br>پایه", "علامت<br>بار", "درجه", "انبار",
        "موجودی اولیه<br>(تحویلی)", "قابل‌برداشت<br>(واحد پایه)",
        "قابل‌برداشت<br>(کیلوگرم)", "مانده ضایعات /<br>قرنطینه",
        "وضعیت", "ثبت‌کننده", "زمان<br>ثبت",
    )
    report_column_widths = (4.7, 5.5, 8.0, 4.0, 9.0, 4.0, 4.8, 3.8,
                            5.5, 6.0, 8.5, 8.0, 8.5, 4.5, 6.5, 8.7)
    row_html = []
    for row in rows:
        values = _inventory_display_values(row, unit_lookup)
        actor_name, registered_at = record_audit_display(row, user_display_name_resolver)
        display_values = [values[key] for key in (
            "code", "document", "owner", "source_type", "product", "unit", "mark", "grade",
            "warehouse", "opening", "balance_base", "balance_kg", "state_balance", "state",
        )] + [actor_name, registered_at]
        row_html.append("<tr>{}</tr>".format("".join(
            "<td>{}</td>".format(directional_report_value_html(value, escape=_safe))
            for value in display_values
        )))
    if not row_html:
        row_html = ['<tr><td colspan="{}" class="empty">{}</td></tr>'.format(
            len(report_headers), _safe("موجودی قابل نمایشی ثبت نشده است"))]
    metadata = subtitle_to_metadata_fields(subtitle)
    if prepared_by:
        metadata.append(("تهیه‌کننده گزارش", prepared_by))
    summary_html = metadata_grid_html(
        [(field[0], field[1], field[2] if len(field) > 2 else "") for field in metadata],
        escape=_safe,
    )
    css = """
    @page { size:A4 landscape; margin:12mm; }
    @font-face {font-family:Vazirmatn;src:url(data:font/ttf;base64,%%FONT%%) format('truetype');}
    *{box-sizing:border-box} body{margin:0;color:%%TEXT%%;font-family:Vazirmatn,Tahoma,sans-serif;direction:rtl;font-size:8pt;-webkit-print-color-adjust:exact;print-color-adjust:exact}
    .header{display:grid;grid-template-columns:105px 1fr 105px;align-items:center;direction:ltr;border:1px solid %%BORDER%%;border-bottom:4px solid %%ACCENT%%;padding:7px 10px;min-height:72px}
    .header img{max-width:96px;max-height:60px;object-fit:contain}.header h1{direction:rtl;text-align:center;font-size:15pt;color:%%NAVY%%;margin:0}
    table.inventory-report-table{width:100%;border-collapse:collapse;direction:rtl;font-size:6.8pt;table-layout:fixed}
    .inventory-report-table th,.inventory-report-table td{border:1px solid %%GRID%%;padding:4px 2px;text-align:right;vertical-align:middle;overflow-wrap:anywhere}
    .inventory-report-table th{height:46px;background:%%SOFT%%;color:%%NAVY%%;font-weight:bold;white-space:normal;line-height:1.5;font-size:6.4pt;text-align:center;vertical-align:middle;overflow-wrap:normal;word-break:normal}
    .inventory-report-table td{line-height:1.35}
    td bdi[dir="ltr"]{display:inline-block;direction:ltr;unicode-bidi:isolate;white-space:nowrap}
    tbody tr:nth-child(even){background:%%ROW%%}.empty{text-align:center;color:%%MUTED%%;padding:18px}
    .footer{position:fixed;bottom:-7mm;left:0;right:0;border-top:1px solid %%BORDER%%;padding:4px 0;text-align:center;color:%%MUTED%%;font-size:8pt;direction:ltr}
    """
    css += FOOTER_CSS
    substitutions = {
        "%%TEXT%%": palette["text"], "%%BORDER%%": palette["border"],
        "%%ACCENT%%": palette["accent"], "%%NAVY%%": palette["navy"],
        "%%MUTED%%": palette["muted"], "%%GRID%%": palette["grid"],
        "%%SOFT%%": palette["accent_soft"], "%%ROW%%": palette["row_alt"],
    }
    for key, value in substitutions.items():
        css = css.replace(key, value)
    font_uri = ""
    from rasme_kasebi_persian.ui.font_asset import resolve_vazirmatn_font_path
    font_path = resolve_vazirmatn_font_path()
    try:
        import base64
        font_uri = base64.b64encode(font_path.read_bytes()).decode("ascii")
    except OSError:
        pass
    css = css.replace("%%FONT%%", font_uri)
    css += report_layout_css(palette, font_uri, orientation="landscape")
    return """<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8"><title>{}</title><style>{}</style></head>
    <body data-rasme-document-type="inventory_report"><header class="header"><img src="{}" alt="ALMAS GROUP"><h1>{}</h1><img src="{}" alt="Rasme Kasebi"></header>
    {}<table class="inventory-report-table"><colgroup>{}</colgroup><thead><tr>{}</tr></thead><tbody>{}</tbody></table>
    {}<script>window.addEventListener('load',function(){{setTimeout(function(){{window.print();}},300);}});</script></body></html>""".format(
        _safe(title), css, company, _safe(title), product, summary_html,
        "".join('<col style="width:{:.2f}%">'.format(width) for width in report_column_widths),
        "".join("<th>{}</th>".format(label) for label in report_headers),
        "".join(row_html), footer_html(),
    )


def _inventory_summary_field(label, value, emphasized=False):
    """Render one receipt-style metadata field for inventory history reports."""
    css_class = "field document-number" if emphasized else "field"
    return '<div class="{}"><span class="label">{}</span><strong>{}</strong></div>'.format(
        css_class, _safe(label), _safe(value if value not in (None, "") else "—")
    )


def build_inventory_activity_html(title, subtitle, headers, rows, theme_name, document_type="inventory_activity_report"):
    palette = theme_colors(theme_name)
    assets = get_brand_asset_paths(theme_name)
    company = _data_uri(assets["company_header_theme"])
    product = _data_uri(assets["rasme_header_theme"])
    body = []
    for row in rows:
        body.append("<tr>{}</tr>".format("".join(
            "<td>{}</td>".format(directional_report_value_html(value, escape=_safe))
            for value in row
        )))
    if not body:
        body = ['<tr><td colspan="{}" class="empty">{}</td></tr>'.format(
            max(1, len(headers)), _safe("رویدادی برای نمایش وجود ندارد"))]
    metadata_fields = subtitle_to_metadata_fields(subtitle)
    normalized_fields = []
    for field in metadata_fields:
        if len(field) == 2:
            label, value = field
            class_name = "document-number" if "شماره" in str(label) else ""
        else:
            label, value, class_name = field[0], field[1], field[2]
        normalized_fields.append((label, value, class_name))
    summary_html = metadata_grid_html(normalized_fields, escape=_safe)
    css = """
    @page{size:A4 landscape;margin:12mm}@font-face{font-family:Vazirmatn;src:url(data:font/ttf;base64,%%FONT%%) format('truetype')}
    *{box-sizing:border-box}body{margin:0;color:%%TEXT%%;font-family:Vazirmatn,Tahoma,sans-serif;direction:rtl;font-size:8.5pt;-webkit-print-color-adjust:exact;print-color-adjust:exact}
    .header{display:grid;grid-template-columns:105px 1fr 105px;align-items:center;direction:ltr;border:1px solid %%BORDER%%;border-bottom:4px solid %%ACCENT%%;padding:7px 10px;min-height:72px}
    .header img{max-width:96px;max-height:60px;object-fit:contain}.header h1{direction:rtl;text-align:center;font-size:15pt;color:%%NAVY%%;margin:0}
    .subtitle{text-align:right;color:%%MUTED%%;padding:8px 2px 4px;font-size:8pt}
    .document-line{display:block;margin:7px 0;width:100%}
    .summary-line{width:100%;min-width:0;display:grid;grid-template-columns:repeat(5,minmax(0,1fr));direction:rtl;border:1px solid %%BORDER%%;border-radius:2px;overflow:hidden}
    .summary-line .field{min-width:0;border-left:1px solid %%BORDER%%;padding:6px 8px;overflow-wrap:anywhere;min-height:48px;text-align:right}
    .field .label{display:block;color:%%MUTED%%;font-size:8pt;margin-bottom:3px}
    .field strong{display:block;font-size:9pt;font-weight:bold;direction:rtl;unicode-bidi:plaintext;text-align:right}
    .summary-line .document-number strong{color:%%ACCENT%%;font-size:9.5pt}
    table{width:100%;border-collapse:collapse;direction:rtl;font-size:8pt}
    th,td{border:1px solid %%GRID%%;padding:5px 4px;text-align:right;vertical-align:middle}th{background:%%SOFT%%;color:%%NAVY%%;font-weight:bold}
    tbody tr:nth-child(even){background:%%ROW%%}.empty{text-align:center;color:%%MUTED%%;padding:16px}
    .footer{position:fixed;bottom:-7mm;left:0;right:0;border-top:1px solid %%BORDER%%;padding:4px 0;text-align:center;color:%%MUTED%%;font-size:8pt;direction:ltr}
    """
    css += FOOTER_CSS
    for key, value in {
        "%%TEXT%%": palette["text"], "%%BORDER%%": palette["border"],
        "%%ACCENT%%": palette["accent"], "%%NAVY%%": palette["navy"],
        "%%MUTED%%": palette["muted"], "%%GRID%%": palette["grid"],
        "%%SOFT%%": palette["accent_soft"], "%%ROW%%": palette["row_alt"],
    }.items():
        css = css.replace(key, value)
    font_uri = ""
    from rasme_kasebi_persian.ui.font_asset import resolve_vazirmatn_font_path
    font_path = resolve_vazirmatn_font_path()
    try:
        import base64
        font_uri = base64.b64encode(font_path.read_bytes()).decode("ascii")
    except OSError:
        pass
    css = css.replace("%%FONT%%", font_uri)
    css += report_layout_css(palette, font_uri, orientation="landscape")
    if document_type == "inventory_history_report":
        # The source/card footer belongs after the last inventory-movement row,
        # not in the page's fixed footer area where it may spill onto page two.
        css += '\nbody[data-rasme-document-type="inventory_history_report"] .footer{position:static!important;bottom:auto!important;left:auto!important;right:auto!important;margin-top:4mm!important;break-inside:avoid!important;page-break-inside:avoid!important;}\n'
    return """<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8"><title>{}</title><style>{}</style></head>
    <body data-rasme-document-type="{}"><header class="header"><img src="{}" alt="ALMAS GROUP"><h1>{}</h1><img src="{}" alt="Rasme Kasebi"></header>
    {}<table><thead><tr>{}</tr></thead><tbody>{}</tbody></table>
    {}<script>window.addEventListener('load',function(){{setTimeout(function(){{window.print();}},300);}});</script></body></html>""".format(
        _safe(title), css, _safe(document_type), company, _safe(title), product, summary_html,
        "".join("<th>{}</th>".format(_safe(value)) for value in headers),
        "".join(body), footer_html(),
    )


def build_inventory_history_html(source, history, theme_name, current_user_name="کاربر",
                                 current_user_id="", user_display_name_resolver=None):
    rows = []
    for item in history:
        try:
            details = __import__("json").loads(item.get("details_json") or "{}")
        except Exception:
            details = {}
        stamp = _jalali_stamp(item.get("occurred_at", ""))
        reference = _inventory_history_document_number_from_history(item, details)
        description = _inventory_history_operation_description(item, details)
        event_display = normalize_persian_display(str(item.get("event_type") or "").strip())
        actor_id = str(item.get("actor_user_id") or "")
        actor_name = str(details.get("actor_user_name_snapshot") or "").strip()
        if not actor_name and (not actor_id or actor_id.lower() == "system" or actor_id == str(current_user_id or "")):
            actor_name = current_user_name or "کاربر"
        elif not actor_name and callable(user_display_name_resolver):
            try:
                actor_name = user_display_name_resolver(actor_id) or actor_id
            except Exception:
                actor_name = actor_id
        rows.append((to_persian_digits(reference), event_display,
                     _quantity_text(item.get("quantity_delta", 0), source.get("base_unit_name", "")),
                     item.get("warehouse_name", ""), description, item.get("stock_state", ""),
                     actor_name, stamp))
    if source.get("source_type") == "خرید":
        title = "کارت گردش موجودی خریداری‌شده"
        subtitle = [
            ("شماره فاکتور خرید", to_persian_digits(source.get("source_document_no", ""))),
            ("نام کالا", source.get("product_name", "")),
            ("تأمین‌کننده", source.get("supplier_name", "")),
            ("واحد پایه", source.get("base_unit_name", "")),
            ("تاریخ تهیه گزارش", _jalali_now_stamp()),
        ]
    else:
        title = "کارت گردش جنس امانت"
        # Receipt-style identifying fields: no pipe-delimited subtitle line.
        subtitle = [
            ("شماره رسید", to_persian_digits(source.get("consignment_no", ""))),
            ("نام کالا", source.get("product_name", "")),
            ("صاحب بار", source.get("owner_name", "")),
            ("علامت بار", (format_cargo_mark_display(source.get("cargo_mark", "")))),
            ("درجه", source.get("grade", "")),
            ("تاریخ تهیه گزارش", _jalali_now_stamp()),
        ]
    return build_inventory_activity_html(title, subtitle,
        ("شماره فاکتور", "نوع گردش", "تغییر مقدار", "انبار", "توضیحات", "وضعیت", "کاربر", "زمان"),
        rows, theme_name, document_type="inventory_history_report")


def _flatten_inventory_documents(documents, attachment_counts=None, user_display_name_resolver=None):
    rows = []
    for document in documents:
        actor_name, registered_at = record_audit_display(document, user_display_name_resolver)
        for line in document.get("lines") or ():
            is_purchase = line.get("source_type") == "خرید"
            source_doc = line.get("source_document_no") if is_purchase else line.get("consignment_no", "")
            owner_supplier = line.get("supplier_name", "") if is_purchase else line.get("owner_name", "")
            rows.append((
                to_persian_digits(document.get("document_no", "")), document.get("document_type", ""),
                _jalali_stamp(document.get("document_date", "")), line.get("source_type", "امانی"),
                line.get("product_name", ""), owner_supplier, to_persian_digits(source_doc or ""),
                format_cargo_mark_display(line.get("cargo_mark", "")), line.get("warehouse_name", ""), line.get("stock_state", ""),
                _quantity_text(line.get("variance_quantity", 0), line.get("base_unit_name", "")),
                document.get("reason", ""),
                to_persian_digits((attachment_counts or {}).get(str(document.get("id")), 0)) + " فایل",
                actor_name, registered_at,
            ))
    return rows


def _inventory_date_filter_iso(value):
    """Normalize ISO/Gregorian or Jalali YYYY/MM/DD filter input to ISO."""
    raw = to_standard_digits(str(value or "").strip()).replace("-", "/").replace(".", "/")
    if not raw:
        return ""
    parts = raw.split("/")
    if len(parts) != 3:
        raise ValueError("تاریخ را به‌شکل سال/ماه/روز وارد کنید.")
    try:
        year, month, day_value = (int(part) for part in parts)
        if year < 1700:
            return jalali_to_gregorian(year, month, day_value).isoformat()
        return date(year, month, day_value).isoformat()
    except (TypeError, ValueError):
        raise ValueError("تاریخ واردشده معتبر نیست.")


def filter_inventory_documents_advanced(documents, document_type=None, source_type=None,
                                        from_date="", to_date="", search=""):
    """Filter inventory document records by type/source, Jalali range and any visible business text.

    A document-level match keeps all of its lines. If only an item field matches,
    only the matching lines remain visible so search-by-product is precise.
    Returned objects are copies and the stored source data is never mutated.
    """
    from_iso, to_iso = _inventory_date_filter_iso(from_date), _inventory_date_filter_iso(to_date)
    if from_iso and to_iso and from_iso > to_iso:
        raise ValueError("تاریخ شروع نباید بعد از تاریخ پایان باشد.")
    query = str(search or "").strip()
    result = []
    for document in documents or ():
        if document_type and document.get("document_type") != document_type:
            continue
        raw_date = str(document.get("document_date") or document.get("created_at") or "")[:10]
        normalized_date = ""
        if raw_date:
            try:
                normalized_date = _inventory_date_filter_iso(raw_date)
            except ValueError:
                normalized_date = ""
        # When a date range is active, a document without a usable date cannot
        # be silently included in the result set.
        if (from_iso or to_iso) and not normalized_date:
            continue
        if from_iso and normalized_date < from_iso:
            continue
        if to_iso and normalized_date > to_iso:
            continue
        lines = [dict(line) for line in (document.get("lines") or ())]
        if source_type:
            lines = [line for line in lines if line.get("source_type", "امانی") == source_type]
            if not lines:
                continue
        if query:
            document_fields = (document.get("document_no"), document.get("document_type"),
                               document.get("reason"), document.get("status"),
                               document.get("document_date"), document.get("created_at"),
                               document.get("reference_no"), document.get("source_document_no"))
            if search_matches(query, *document_fields):
                pass
            else:
                matched_lines = []
                for line in lines:
                    fields = (line.get("product_name"), line.get("product_code"), line.get("warehouse_name"),
                              line.get("owner_name"), line.get("supplier_name"), line.get("source_document_no"),
                              line.get("consignment_no"), line.get("cargo_mark"), line.get("stock_state"),
                              line.get("source_type"), line.get("base_unit_name"))
                    if search_matches(query, *fields):
                        matched_lines.append(line)
                if not matched_lines:
                    continue
                lines = matched_lines
        copied = dict(document)
        copied["lines"] = lines
        result.append(copied)
    return result


def filter_inventory_documents(documents, document_type=None, source_type=None):
    """Return document copies filtered by their inventory origin, without mutating source data."""
    result = []
    for document in documents or ():
        if document_type and document.get("document_type") != document_type:
            continue
        lines = list(document.get("lines") or ())
        if source_type:
            lines = [line for line in lines if line.get("source_type", "امانی") == source_type]
            if not lines:
                continue
        copied = dict(document)
        copied["lines"] = lines
        result.append(copied)
    return result


def build_inventory_documents_html(documents, theme_name, source_type=None, prepared_by="", attachment_counts=None,
                                    user_display_name_resolver=None):
    documents = filter_inventory_documents(documents, source_type=source_type)
    rows = _flatten_inventory_documents(
        documents, attachment_counts=attachment_counts,
        user_display_name_resolver=user_display_name_resolver,
    )
    if source_type == "امانی":
        title = "گزارش اسناد گردش جنس امانت"
        subtitle = "نوع گزارش: موجودی امانی | تاریخ تهیه گزارش: {}".format(_jalali_now_stamp())
    elif source_type == "خرید":
        title = "گزارش اسناد گردش کالای خریداری‌شده فروشگاه"
        subtitle = "نوع گزارش: موجودی خریداری‌شده فروشگاه | تاریخ تهیه گزارش: {}".format(_jalali_now_stamp())
    else:
        title = "گزارش اسناد گردش انبار"
        subtitle = "نوع گزارش: گردش تجمیعی انبار | تاریخ تهیه گزارش: {}".format(_jalali_now_stamp())
    if prepared_by:
        subtitle = "{} | تهیه‌کننده گزارش: {}".format(subtitle, prepared_by)
    return build_inventory_activity_html(
        title, subtitle,
        ("شماره سند", "نوع سند", "تاریخ", "نوع منشأ", "کالا", "مالک / تأمین‌کننده", "رسید / فاکتور خرید",
         "علامت بار", "انبار", "وضعیت", "مقدار تغییر", "شرح سند", "تعداد مدارک مستند",
         "ثبت‌کننده", "تاریخ و ساعت ثبت"), rows, theme_name,
        document_type="inventory_documents_report")


class InventoryOperationDialog(object):
    def __init__(self, parent, operation, selected, warehouses, font_family,
                 theme_name, on_submit):
        self.operation = operation
        self.selected = selected
        self.warehouses = list(warehouses or ())
        self.on_submit = on_submit
        self.colors = theme_colors(theme_name)
        self.font_family = font_family
        self.top = tk.Toplevel(parent)
        self.top.title(operation)
        self.top.geometry("600x410")
        self.top.minsize(520, 350)
        self.top.configure(bg=self.colors["background"])
        self.top.transient(parent)
        self.top.grab_set()
        self._build()
        fit_toplevel_to_screen(self.top, 600, 410, min_width=480, min_height=320)

    def _build(self):
        c = self.colors
        tk.Label(self.top, text=self.operation, font=(self.font_family, 12, "bold"),
                 bg=c["background"], fg=c["navy"], anchor="e").pack(fill="x", padx=14, pady=(12, 4))
        source_doc = self.selected.get("source_document_no") or self.selected.get("consignment_no", "")
        party_label = self.selected.get("supplier_name", "") if self.selected.get("source_type") == "خرید" else self.selected.get("owner_name", "")
        tk.Label(self.top, text="{} | {} | {} | {}".format(
            to_persian_digits(source_doc), party_label, self.selected.get("product_name", ""),
            _quantity_text(self.selected.get("balance", 0), self.selected.get("base_unit_name", ""))),
            font=(self.font_family, 9), bg=c["surface"], fg=c["text"], anchor="e",
            justify="right", wraplength=520).pack(fill="x", padx=12, pady=6, ipady=6)
        guidance = {
            "ثبت ورود کالا": "مقدار ورود به همین ردیف موجودی افزوده می‌شود. پیشنهاد پیش‌فرض: ورود به قرنطینه تا زمان بررسی.",
            "ثبت ضایعات": "مقدار از مانده انتخابی کسر و به انبار مستقل ضایعات منتقل می‌شود؛ کالا همچنان غیرقابل فروش است و سند آن در کارت گردش می‌ماند.",
            "انتقال به قرنطینه": "کالای مشکوک یا آسیب‌دیده از موجودی قابل برداشت خارج و تا زمان بررسی در قرنطینه نگهداری می‌شود.",
            "حواله خروج": "فقط موجودی قابل برداشت امکان خروج دارد؛ موجودی منفی مجاز نیست.",
            "آزادسازی قرنطینه": "پس از تأیید سلامت کالا، مقدار آزادشده به موجودی قابل برداشت منتقل می‌شود.",
        }.get(self.operation, "عملیات فقط از طریق سند ثبت می‌شود و سابقه موجودی حذف یا بازنویسی نخواهد شد.")
        tk.Label(self.top, text=guidance, font=(self.font_family, 8), bg=c["surface"],
                 fg=c["text"], anchor="e", justify="right", wraplength=560).pack(fill="x", padx=12, pady=(0, 5), ipady=4)
        form = tk.Frame(self.top, bg=c["background"])
        form.pack(fill="both", expand=True, padx=14, pady=5)
        self.quantity_var = tk.StringVar(value="")
        self.reason_var = tk.StringVar(value="")
        self.target_var = tk.StringVar(value="")
        self.quarantine_var = tk.BooleanVar(value=True)
        row = 0
        if self.operation == "انتقال بین انبارها":
            build_rtl_field_caption(
                form, "انبار مقصد", self.font_family, 9, c["background"], c["text"], bold=False,
            ).grid(row=row, column=1, sticky="e", padx=5, pady=5)
            options = [warehouse_choice_label(item) for item in self.warehouses if item["id"] != self.selected.get("warehouse_id")]
            self.target_map = {warehouse_choice_label(item): item for item in self.warehouses if item["id"] != self.selected.get("warehouse_id")}
            self.target_combo = ttk.Combobox(form, textvariable=self.target_var, values=options, state="readonly", justify="right", font=(self.font_family, 9), width=35)
            self.target_combo.grid(row=row, column=0, sticky="ew", padx=5, pady=5)
            if options:
                self.target_combo.current(0)
            row += 1
        quantity_label = {
            "انبارگردانی": "مقدار فیزیکی شمارش‌شده",
            "ثبت ورود کالا": "مقدار ورود",
            "ثبت ضایعات": "مقدار ضایعات",
            "انتقال به قرنطینه": "مقدار انتقال",
            "حواله خروج": "مقدار خروج",
            "آزادسازی قرنطینه": "مقدار آزادسازی",
        }.get(self.operation, "مقدار")
        build_rtl_field_caption(
            form, quantity_label, self.font_family, 9, c["background"], c["text"], bold=False,
        ).grid(row=row, column=1, sticky="e", padx=5, pady=5)
        quantity = tk.Entry(form, textvariable=self.quantity_var, justify="right", font=(self.font_family, 10), bg=c["input"], fg=c["text"], relief="solid", bd=1)
        quantity.grid(row=row, column=0, sticky="ew", padx=5, pady=5, ipady=4)
        row += 1
        if self.operation in ("تعدیل موجودی", "ثبت ورود کالا"):
            quarantine_row, _quarantine_check, _quarantine_label = build_rtl_checkbox(
                form, "ورود در قرنطینه ثبت شود؛ تا زمان تأیید سلامت", self.quarantine_var,
                self.font_family, bg=c["background"], fg=c["text"], selectcolor=c["surface"],
                font_size=8, padx=4,
            )
            quarantine_row.grid(row=row, column=0, columnspan=2, sticky="e", padx=5, pady=3)
            row += 1
        build_rtl_field_caption(
            form, "علت / توضیحات", self.font_family, 9, c["background"], c["text"], bold=False,
        ).grid(row=row, column=1, sticky="e", padx=5, pady=5)
        reason = tk.Entry(form, textvariable=self.reason_var, justify="right", font=(self.font_family, 9), bg=c["input"], fg=c["text"], relief="solid", bd=1)
        reason.grid(row=row, column=0, sticky="ew", padx=5, pady=5, ipady=4)
        form.grid_columnconfigure(0, weight=1)
        actions = tk.Frame(self.top, bg=c["background"])
        actions.pack(fill="x", padx=12, pady=(2, 12))
        tk.Button(actions, text="انصراف", command=self.top.destroy, font=(self.font_family, 9),
                  bg=c["surface"], fg=c["text"], relief="solid", bd=1, padx=12).pack(side="left")
        tk.Button(actions, text="ثبت سند", command=self._submit, font=(self.font_family, 9, "bold"),
                  bg=c["accent"], fg="#FFFFFF", activebackground=c["navy"], activeforeground="#FFFFFF",
                  relief="flat", padx=16).pack(side="right")
        quantity.focus_set()

    def _submit(self):
        payload = {
            "quantity": self.quantity_var.get().strip(),
            "reason": self.reason_var.get().strip(),
            "quarantine": self.quarantine_var.get(),
        }
        if self.operation == "انتقال بین انبارها":
            target = self.target_map.get(self.target_var.get())
            if not target:
                messagebox.showwarning("انتخاب انبار", "انبار مقصد را انتخاب کنید.", parent=self.top)
                return
            payload["target_warehouse"] = target
        try:
            self.on_submit(self.operation, self.selected, payload)
        except (InventoryError, ValueError) as exc:
            messagebox.showerror("ثبت سند انبار", str(exc), parent=self.top)
            return
        self.top.destroy()


class InventoryManagementFrame(object):
    def __init__(self, parent, inventory_service, consignment_database,
                 catalog_service, actor_user_id, permissions, font_family,
                 theme_name, on_close=None, current_user_name="کاربر",
                 user_display_name_resolver=None, sales_service=None, financial_setup_service=None):
        self.parent = parent
        self.service = inventory_service
        self.consignment_database = consignment_database
        self.catalog_service = catalog_service
        self.actor_user_id = actor_user_id or ""
        self.current_user_name = normalize_persian_display(current_user_name or "کاربر")
        self.user_display_name_resolver = user_display_name_resolver
        self.sales_service = sales_service
        self.financial_setup_service = financial_setup_service
        self.permissions = set(permissions or ())
        self.font_family = font_family
        self.theme_name = theme_name
        self.colors = theme_colors(theme_name)
        self._setup_inventory_page_scroll(parent)
        # STAGE574_INVENTORY_PAGE_SCROLL
        self.on_close = on_close
        self.rows = []
        self._row_by_id = {}
        self._inventory_page_size = 200
        self._inventory_page_offset = 0
        self._inventory_has_more = False
        self._search_refresh_job = None
        self.selected_party_id = ""
        self.selected_party_name = ""
        self._build()
        self.refresh()

    def _setup_inventory_page_scroll(self, host_parent):
        """Place the complete inventory workspace in a vertically scrollable viewport."""
        self._inventory_page_shell = tk.Frame(
            host_parent, bg=self.colors["background"]
        )
        self._inventory_page_shell.pack(fill="both", expand=True)
        self._inventory_page_canvas = tk.Canvas(
            self._inventory_page_shell,
            bg=self.colors["background"],
            highlightthickness=0,
            borderwidth=0,
        )
        self._inventory_page_scrollbar = ttk.Scrollbar(
            self._inventory_page_shell,
            orient="vertical",
            command=self._inventory_page_canvas.yview,
        )
        self._inventory_page_canvas.configure(
            yscrollcommand=self._inventory_page_scrollbar.set
        )
        # Keep the page scrollbar at the far right; the table retains its own
        # separate scrollbar for scrolling rows inside the inventory grid.
        self._inventory_page_scrollbar.pack(side="right", fill="y")
        self._inventory_page_canvas.pack(side="left", fill="both", expand=True)
        self.parent = tk.Frame(
            self._inventory_page_canvas, bg=self.colors["background"]
        )
        self._inventory_page_window = self._inventory_page_canvas.create_window(
            (0, 0), window=self.parent, anchor="nw"
        )
        self.parent.bind("<Configure>", self._update_inventory_page_scrollregion)
        self._inventory_page_canvas.bind("<Configure>", self._resize_inventory_page_window)

    def _update_inventory_page_scrollregion(self, _event=None):
        """Update the scrollable extent after any page section changes size."""
        try:
            bounds = self._inventory_page_canvas.bbox("all")
            if bounds:
                self._inventory_page_canvas.configure(scrollregion=bounds)
        except (AttributeError, tk.TclError):
            pass

    def _resize_inventory_page_window(self, event):
        """Keep the scrollable page as wide as the available viewport."""
        try:
            self._inventory_page_canvas.itemconfigure(
                self._inventory_page_window, width=max(1, int(event.width))
            )
        except (AttributeError, tk.TclError, TypeError, ValueError):
            pass

    def _button(self, parent, label, callback, primary=False):
        # Preserve the former native Tk button geometry; only its colors follow
        # the currently selected theme palette.
        return build_kodkhoda_button(
            parent, label, callback, self.font_family, self.theme_name,
            primary=primary, font=(self.font_family, 8, "bold"),
            relief="flat" if primary else "solid", bd=0 if primary else 1,
            padx=7, pady=3, cursor="hand2",
        )

    def _build(self):
        c = self.colors

        # Keep the inventory workspace focused: frequent actions, quick search,
        # and the stock table. Secondary tools and advanced filters are opened
        # only when requested.
        self.primary_bar = tk.Frame(self.parent, bg=c["surface"], bd=1, relief="solid")
        self.primary_bar.pack(fill="x", pady=(2, 5))
        tk.Label(
            self.primary_bar, text="عملیات پرتکرار",
            font=(self.font_family, 9, "bold"), bg=c["surface"],
            fg=c["navy"], anchor="e",
        ).pack(side="right", padx=(8, 5), pady=7)
        self.primary_action_buttons = {}
        if "inventory.adjust" in self.permissions:
            primary_actions = (
                ("ثبت خروج کالا", "حواله خروج", True),
                ("ثبت ورود کالا", "ثبت ورود کالا", False),
                ("انتقال بین انبارها", "انتقال بین انبارها", False),
            )
            for label, operation, primary in primary_actions:
                button = self._button(
                    self.primary_bar, label,
                    lambda op=operation: self.open_operation(op), primary=primary,
                )
                button.pack(side="right", padx=4, pady=4)
                self.primary_action_buttons[operation] = button
            self._button(
                self.primary_bar, "سایر عملیات", self.open_more_operations,
            ).pack(side="right", padx=(10, 4), pady=4)
        else:
            tk.Label(
                self.primary_bar, text="دسترسی شما فقط مشاهده و گزارش‌گیری است.",
                font=(self.font_family, 8), bg=c["surface"], fg=c["muted"],
            ).pack(side="right", padx=8, pady=7)

        self.selection_hint_var = tk.StringVar(
            value="برای انجام عملیات، یک ردیف از جدول موجودی انتخاب کنید."
        )

        # Advanced filter state is kept on the frame, while the controls live
        # in a separate dialog to avoid crowding the day-to-day workspace.
        self.warehouse_var = tk.StringVar(value="همه انبارها")
        self.warehouse_map = {"همه انبارها": ""}
        self.warehouse_labels = ["همه انبارها"]
        for warehouse in self.catalog_service.list_warehouses(active_only=True):
            label = warehouse_choice_label(warehouse)
            self.warehouse_map[label] = warehouse["id"]
            self.warehouse_labels.append(label)
        self.source_type_var = tk.StringVar(value="همه موجودی‌ها")
        self.stock_state_var = tk.StringVar(value="همه وضعیت‌ها")
        self.party_selection_var = tk.StringVar(value="همه صاحبان بار و تأمین‌کنندگان")
        self.filter_summary_var = tk.StringVar(value="فیلتر اضافی اعمال نشده است")

        self.quickbar = tk.Frame(self.parent, bg=c["background"])
        quickbar = self.quickbar
        quickbar.pack(fill="x", pady=(0, 5))
        tk.Label(
            quickbar, text="جست‌وجوی کالا", font=(self.font_family, 8, "bold"),
            bg=c["background"], fg=c["text"],
        ).pack(side="right", padx=(4, 2))
        self.search_var = tk.StringVar(value="")
        search = tk.Entry(
            quickbar, textvariable=self.search_var, justify="right",
            font=(self.font_family, 9), bg=c["input"], fg=c["text"],
            relief="solid", bd=1, width=30,
        )
        search.pack(side="right", padx=3, ipady=4)
        self.search_var.trace_add("write", lambda *_: self._schedule_search_refresh())
        self._button(quickbar, "فیلترهای بیشتر", self.open_inventory_filters).pack(
            side="right", padx=4,
        )
        # گزارش و سوابق، به‌جای یک پنجره واسط «ابزارهای انبار»، مستقیماً در دسترس‌اند.
        self.quick_action_buttons = {}
        for label, callback in (
            ("کارت گردش کالا", self.show_history),
            ("اسناد ورود و خروج", self.show_documents),
            ("گزارش موجودی", self.open_reports_dialog),
            ("راهنمای وضعیت", self.open_inventory_guide),
        ):
            button = self._button(quickbar, label, callback)
            button.pack(side="right", padx=3)
            self.quick_action_buttons[label] = button

        # STAGE571_INVENTORY_STATE_REDESIGN: one permanent selector for the three
        # stock states, plus an all-states view. Waste is a status bucket, not an
        # extra maintenance action or a requirement to choose a warehouse.
        self.stock_state_bar = tk.Frame(
            self.parent, bg=c["surface"], bd=1, relief="solid",
        )
        self.stock_state_bar.pack(fill="x", pady=(0, 5))
        tk.Label(
            self.stock_state_bar, text="وضعیت موجودی",
            font=(self.font_family, 9, "bold"), bg=c["surface"],
            fg=c["navy"], anchor="e",
        ).pack(side="right", padx=(10, 7), pady=8)
        tk.Label(
            self.stock_state_bar, text="انتخاب وضعیت برای دیدن مانده‌ها",
            font=(self.font_family, 8), bg=c["surface"],
            fg=c["muted"], anchor="e",
        ).pack(side="left", padx=8, pady=8)
        self.stock_state_buttons = {}
        state_options = (
            ("همه وضعیت‌ها", "همه"),
            ("قابل برداشت", "قابل برداشت"),
            ("قرنطینه", "قرنطینه"),
            ("ضایعات", "ضایعات"),
        )
        for state_value, label in state_options:
            button = tk.Button(
                self.stock_state_bar, text=label,
                command=lambda value=state_value: self._set_stock_state_filter(value),
                font=(self.font_family, 9, "bold"), relief="flat", bd=0,
                padx=13, pady=6, cursor="hand2",
                bg=c["surface"], fg=c["text"],
                activebackground=c["input"], activeforeground=c["text"],
            )
            button.pack(side="right", padx=2, pady=3)
            self.stock_state_buttons[state_value] = button
        self._refresh_stock_state_tabs()

        self.filter_summary_panel = tk.LabelFrame(
            self.parent, text="فیلترهای فعال", labelanchor="ne",
            font=(self.font_family, 8, "bold"), bg=c["surface"], fg=c["navy"],
            bd=0, highlightthickness=1, highlightbackground=c["border"], padx=4, pady=3,
        )
        self.filter_summary_panel.pack(fill="x", padx=4, pady=(0, 5))
        self.filter_summary_cards = tk.Frame(self.filter_summary_panel, bg=c["surface"])
        self.filter_summary_cards.pack(fill="x", padx=2, pady=2)

        table_host = tk.Frame(self.parent, bg=c["background"])
        table_host.pack(fill="both", expand=True)
        table_host.grid_rowconfigure(0, weight=1)
        table_host.grid_columnconfigure(0, weight=1)
        # The sequence below is the required right-to-left visual order.
        # ttk.Treeview lays columns out left-to-right, so its internal sequence
        # is reversed to keep the first requested field on the right edge.
        self.inventory_display_order = (
            "code", "document", "owner", "source_type", "product", "unit",
            "mark", "grade", "warehouse", "opening", "balance_base",
            "balance_kg", "state_balance", "state",
        )
        columns = tuple(reversed(self.inventory_display_order))
        self.inventory_columns = columns
        style, _ = configure_kodkhoda_treeview(
            self.parent, self.font_family, self.theme_name,
            style_prefix="InventoryStage8",
        )
        self.tree = ttk.Treeview(
            table_host, columns=columns, show="headings", style=style, height=15,
        )
        headers = {
            "state": "وضعیت",
            "state_balance": "مانده ضایعات /\nقرنطینه",
            "balance_kg": "قابل‌برداشت\n(کیلوگرم)",
            "balance_base": "قابل‌برداشت\n(واحد پایه)",
            "opening": "موجودی اولیه\n(تحویلی)",
            "warehouse": "انبار", "grade": "درجه", "mark": "علامت\nبار",
            "unit": "واحد\nپایه", "product": "نام کالا", "source_type": "منشأ",
            "owner": "مالک / تأمین‌کننده", "document": "سند\nورود", "code": "کد کالا",
        }
        # Keep the four semantically important inventory headings wide enough
        # to remain distinguishable on laptop screens; optional columns can be
        # hidden by the responsive table rather than shrinking these labels.
        widths = {
            "state": 90, "state_balance": 178, "balance_kg": 165,
            "balance_base": 165, "opening": 130,
            "warehouse": 110, "grade": 76, "mark": 90, "unit": 85,
            "product": 160, "source_type": 80, "owner": 155,
            "document": 130, "code": 100,
        }
        for column in columns:
            self.tree.heading(column, text=headers[column], anchor="e")
            self.tree.column(
                column, width=widths[column], minwidth=55,
                stretch=(column in ("product", "owner")), anchor="e",
            )
        configure_kodkhoda_tree_rows(self.tree, self.theme_name)
        yscroll = ttk.Scrollbar(table_host, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        self.empty_state_label = tk.Label(
            table_host,
            text="",
            font=(self.font_family, 10, "bold"),
            bg=c["surface"], fg=c["muted"],
            justify="center", anchor="center", padx=20, pady=16,
            relief="solid", bd=1,
        )
        self.empty_state_label.place(relx=0.5, rely=0.46, anchor="center")
        self.empty_state_label.place_forget()
        make_treeview_responsive(
            self.tree, widths, min_width=48,
            minimum_widths={"balance_base": 150, "balance_kg": 150, "state_balance": 165, "opening": 118},
        )
        self.tree.bind("<Double-1>", lambda _e: self.show_history())
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._update_status())

        self._footer = tk.Frame(self.parent, bg=c["background"])
        self._footer.pack(fill="x", pady=(4, 0))
        tk.Label(
            self._footer, textvariable=self.selection_hint_var,
            font=(self.font_family, 8), bg=c["background"], fg=c["muted"],
            anchor="e", justify="right",
        ).pack(side="right", fill="x", expand=True)
        self.status_var = tk.StringVar(value="")
        tk.Label(
            self._footer, textvariable=self.status_var,
            font=(self.font_family, 8, "bold"), bg=c["background"], fg=c["navy"],
            anchor="e", justify="right",
        ).pack(side="left", padx=5)
        self.inventory_previous_button = self._button(self._footer, "صفحه قبل", self._previous_inventory_page)
        self.inventory_previous_button.pack(side="left", padx=2)
        self.inventory_page_label = tk.Label(
            self._footer, text="صفحه ۱", font=(self.font_family, 8),
            bg=c["background"], fg=c["muted"],
        )
        self.inventory_page_label.pack(side="left", padx=4)
        self.inventory_next_button = self._button(self._footer, "صفحه بعد", self._next_inventory_page)
        self.inventory_next_button.pack(side="left", padx=2)
        self._update_filter_summary()

    def _refresh_stock_state_tabs(self):
        """Refresh selected-state styling without creating duplicate filter controls."""
        buttons = getattr(self, "stock_state_buttons", {})
        current = self.stock_state_var.get() if hasattr(self, "stock_state_var") else "همه وضعیت‌ها"
        colors = {
            "همه وضعیت‌ها": (self.colors["navy"], "#FFFFFF"),
            "قابل برداشت": ("#DCEFE2", "#205A36"),
            "قرنطینه": ("#FFF0D5", "#80520B"),
            "ضایعات": ("#F9DEDC", "#8F1D2C"),
        }
        for value, button in buttons.items():
            if value == current:
                background, foreground = colors.get(value, (self.colors["accent"], "#FFFFFF"))
                button.configure(
                    bg=background, fg=foreground, activebackground=background,
                    activeforeground=foreground, relief="solid", bd=1,
                )
            else:
                button.configure(
                    bg=self.colors["surface"], fg=self.colors["text"],
                    activebackground=self.colors["input"],
                    activeforeground=self.colors["text"], relief="flat", bd=0,
                )

    def _set_stock_state_filter(self, value):
        allowed = {"همه وضعیت‌ها", "قابل برداشت", "قرنطینه", "ضایعات"}
        if value not in allowed:
            value = "همه وضعیت‌ها"
        self.stock_state_var.set(value)
        # Waste is spread across the dedicated waste warehouse and historical
        # rows that were originally logged in other warehouses. Always show the
        # global waste view when its tab is selected.
        if value == "ضایعات":
            self.warehouse_var.set("همه انبارها")
        self._inventory_page_offset = 0
        self._refresh_stock_state_tabs()
        self.refresh()

    def _update_filter_summary(self):
        fields = []
        warehouse = self.warehouse_var.get() if hasattr(self, "warehouse_var") else "همه انبارها"
        source_type = self.source_type_var.get() if hasattr(self, "source_type_var") else "همه موجودی‌ها"
        stock_state = self.stock_state_var.get() if hasattr(self, "stock_state_var") else "همه وضعیت‌ها"
        if warehouse and warehouse != "همه انبارها":
            fields.append(("انبار", warehouse))
        if source_type and source_type != "همه موجودی‌ها":
            fields.append(("منشأ موجودی", source_type.replace("فقط ", "")))
        if stock_state and stock_state != "همه وضعیت‌ها":
            fields.append(("وضعیت موجودی", stock_state))
        if getattr(self, "selected_party_name", ""):
            fields.append(("طرف حساب", self.selected_party_name))
        query = str(self.search_var.get() or "").strip() if hasattr(self, "search_var") else ""
        if query:
            fields.append(("جست‌وجوی کالا", query))
        summary = "فیلتر اضافی اعمال نشده است" if not fields else "، ".join(
            "{}: {}".format(label, value) for label, value in fields
        )
        if hasattr(self, "filter_summary_var"):
            self.filter_summary_var.set(summary)
        cards = getattr(self, "filter_summary_cards", None)
        if cards is not None and cards.winfo_exists():
            for child in cards.winfo_children():
                child.destroy()
            if not fields:
                fields = [("وضعیت فیلترها", "فیلتر اضافی اعمال نشده است")]
            for label, value in fields:
                card = tk.Frame(
                    cards, bg=self.colors["background"],
                    highlightthickness=1, highlightbackground=self.colors["border"],
                    padx=8, pady=4,
                )
                card.pack(side="right", padx=3, pady=2, fill="x", expand=True)
                tk.Label(card, text=label, font=(self.font_family, 7),
                         bg=self.colors["background"], fg=self.colors["muted"],
                         anchor="e", justify="right").pack(fill="x")
                tk.Label(card, text=rtl_isolated_text_run(value),
                         font=(self.font_family, 8, "bold"), bg=self.colors["background"],
                         fg=self.colors["text"], anchor="e", justify="right",
                         wraplength=240).pack(fill="x", pady=(1, 0))
        return summary

    def open_inventory_filters(self):
        top = tk.Toplevel(self.parent)
        top.title("فیلترهای موجودی انبار")
        top.geometry("650x330")
        top.minsize(590, 300)
        fit_toplevel_to_screen(top, 650, 330, min_width=500, min_height=260)
        top.configure(bg=self.colors["background"])
        top.transient(self.parent.winfo_toplevel())
        top.grab_set()

        tk.Label(
            top, text="فیلترهای موجودی", font=(self.font_family, 12, "bold"),
            bg=self.colors["background"], fg=self.colors["navy"], anchor="e",
        ).pack(fill="x", padx=14, pady=(12, 3))
        tk.Label(
            top, text="برای محدود کردن فهرست، انبار یا نوع موجودی را انتخاب کنید.",
            font=(self.font_family, 8), bg=self.colors["background"],
            fg=self.colors["muted"], anchor="e",
        ).pack(fill="x", padx=14, pady=(0, 10))

        fields = tk.Frame(top, bg=self.colors["surface"], bd=1, relief="solid")
        fields.pack(fill="x", padx=12, pady=5)
        warehouse_row = tk.Frame(fields, bg=self.colors["surface"])
        warehouse_row.pack(fill="x", padx=10, pady=8)
        tk.Label(
            warehouse_row, text="انبار", font=(self.font_family, 9, "bold"),
            bg=self.colors["surface"], fg=self.colors["text"], width=14, anchor="e",
        ).pack(side="right", padx=4)
        warehouse_combo = ttk.Combobox(
            warehouse_row, textvariable=self.warehouse_var, state="readonly",
            justify="right", width=35, font=(self.font_family, 9),
            values=self.warehouse_labels,
        )
        warehouse_combo.pack(side="right", padx=4)
        self.warehouse_filter_combo = warehouse_combo

        source_row = tk.Frame(fields, bg=self.colors["surface"])
        source_row.pack(fill="x", padx=10, pady=8)
        tk.Label(
            source_row, text="نوع موجودی", font=(self.font_family, 9, "bold"),
            bg=self.colors["surface"], fg=self.colors["text"], width=14, anchor="e",
        ).pack(side="right", padx=4)
        source_combo = ttk.Combobox(
            source_row, textvariable=self.source_type_var, state="readonly",
            justify="right", width=35, font=(self.font_family, 9),
            values=("همه موجودی‌ها", "فقط کالای امانی", "فقط کالای خریداری‌شده فروشگاه"),
        )
        source_combo.pack(side="right", padx=4)
        self.source_type_filter_combo = source_combo

        party_row = tk.Frame(fields, bg=self.colors["surface"])
        party_row.pack(fill="x", padx=10, pady=8)
        tk.Label(
            party_row, text="صاحب جنس / تأمین‌کننده", font=(self.font_family, 9, "bold"),
            bg=self.colors["surface"], fg=self.colors["text"], anchor="e",
        ).pack(side="right", padx=4)
        tk.Label(
            party_row, textvariable=self.party_selection_var,
            font=(self.font_family, 8), bg=self.colors["surface"],
            fg=self.colors["muted"], anchor="e",
        ).pack(side="right", padx=8, fill="x", expand=True)
        self._button(party_row, "انتخاب شخص", self.open_party_search).pack(side="left", padx=3)
        self._button(party_row, "حذف انتخاب", self.clear_party_search).pack(side="left", padx=3)

        actions = tk.Frame(top, bg=self.colors["background"])
        actions.pack(fill="x", padx=12, pady=(10, 8))
        self._button(actions, "اعمال فیلترها", lambda: (top.destroy(), self.refresh()), primary=True).pack(
            side="right", padx=3,
        )
        def reset_filters():
            self.warehouse_var.set("همه انبارها")
            self.source_type_var.set("همه موجودی‌ها")
            self.stock_state_var.set("همه وضعیت‌ها")
            self._refresh_stock_state_tabs()
            self.clear_party_search(refresh=False)
            self._update_filter_summary()
            top.destroy()
            self.refresh()
        self._button(actions, "حذف همه فیلترها", reset_filters).pack(side="right", padx=3)
        self._button(actions, "بستن", top.destroy).pack(side="left", padx=3)
        return top

    def open_warehouse_tools(self):
        top = tk.Toplevel(self.parent)
        top.title("ابزارهای انبار")
        top.geometry("570x370")
        top.minsize(530, 340)
        fit_toplevel_to_screen(top, 570, 370, min_width=460, min_height=300)
        top.configure(bg=self.colors["background"])
        top.transient(self.parent.winfo_toplevel())
        top.grab_set()
        tk.Label(
            top, text="ابزارهای انبار", font=(self.font_family, 12, "bold"),
            bg=self.colors["background"], fg=self.colors["navy"], anchor="e",
        ).pack(fill="x", padx=14, pady=(12, 4))
        tk.Label(
            top, text="سوابق، گزارش‌ها و راهنما را از این بخش باز کنید.",
            font=(self.font_family, 8), bg=self.colors["background"],
            fg=self.colors["muted"], anchor="e",
        ).pack(fill="x", padx=14, pady=(0, 10))

        options = (
            ("کارت گردش کالای انتخاب‌شده", "سوابق ورود، خروج و تغییرات ردیف انتخابی", self.show_history),
            ("فهرست اسناد گردش انبار", "مشاهده، فیلتر، چاپ و خروجی اسناد انبار", self.show_documents),
            ("گزارش‌ها و خروجی‌ها", "گزارش موجودی امانی، خریداری‌شده و تجمیعی", self.open_reports_dialog),
            ("راهنمای وضعیت موجودی", "تفاوت موجودی قابل برداشت، قرنطینه و ضایعات", self.open_inventory_guide),
            ("به‌روزرسانی فهرست", "دریافت آخرین مانده موجودی از اسناد قطعی", self.refresh),
        )
        host = tk.Frame(top, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=12, pady=2)
        for index, (label, description, callback) in enumerate(options):
            card = tk.Frame(host, bg=self.colors["surface"], bd=1, relief="solid")
            card.pack(fill="x", pady=3)
            line = tk.Frame(card, bg=self.colors["surface"])
            line.pack(fill="x", padx=7, pady=6)
            def run_tool(action=callback, dialog=top):
                dialog.destroy()
                action()
            self._button(line, label, run_tool).pack(side="right", padx=(3, 8))
            tk.Label(
                line, text=description, font=(self.font_family, 8),
                bg=self.colors["surface"], fg=self.colors["muted"],
                anchor="e", justify="right", wraplength=300,
            ).pack(side="right", fill="x", expand=True, padx=6)
        self._button(top, "بستن", top.destroy).pack(anchor="w", padx=14, pady=8)
        return top

    def _open_inventory_action_dialog(self, title, groups, geometry="620x430"):
        top = tk.Toplevel(self.parent)
        top.title(title)
        top.geometry(geometry)
        top.minsize(560, 360)
        fit_toplevel_geometry(top, geometry, min_width=480, min_height=300)
        top.configure(bg=self.colors["background"])
        top.transient(self.parent.winfo_toplevel())
        top.grab_set()
        tk.Label(top, text=title, font=(self.font_family, 12, "bold"),
                 bg=self.colors["background"], fg=self.colors["navy"], anchor="e").pack(
                     fill="x", padx=14, pady=(12, 3))
        tk.Label(top, text="ابتدا ردیف موجودی موردنظر را در جدول انتخاب کنید؛ سپس عملیات مناسب را بزنید.",
                 font=(self.font_family, 8), bg=self.colors["background"],
                 fg=self.colors["muted"], anchor="e", justify="right").pack(
                     fill="x", padx=14, pady=(0, 8))
        for group_title, items in groups:
            group = tk.LabelFrame(top, text=group_title, font=(self.font_family, 9, "bold"),
                                  bg=self.colors["surface"], fg=self.colors["navy"],
                                  padx=8, pady=6, labelanchor="ne")
            group.pack(fill="x", padx=12, pady=5)
            for label, description, operation in items:
                line = tk.Frame(group, bg=self.colors["surface"])
                line.pack(fill="x", pady=3)
                self._button(
                    line, label,
                    lambda op=operation, dialog=top: (dialog.destroy(), self.open_operation(op)),
                ).pack(side="right", padx=(4, 8))
                tk.Label(line, text=description, font=(self.font_family, 8),
                         bg=self.colors["surface"], fg=self.colors["text"],
                         anchor="e", justify="right", wraplength=390).pack(
                             side="right", fill="x", expand=True, padx=5)
        actions = tk.Frame(top, bg=self.colors["background"])
        actions.pack(fill="x", padx=12, pady=(5, 10))
        self._button(actions, "بستن", top.destroy).pack(side="left", padx=3)
        return top

    def open_more_operations(self):
        if "inventory.adjust" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز ثبت و اصلاح اسناد موجودی را ندارید.", parent=self.parent)
            return None
        groups = (
            ("کالای آسیب‌دیده و قرنطینه", (
                ("انتقال به قرنطینه", "کالای مشکوک یا آسیب‌دیده را موقتاً از موجودی قابل برداشت جدا کنید.", "انتقال به قرنطینه"),
                ("آزادسازی قرنطینه", "کالای بررسی‌شده و سالم را دوباره قابل برداشت کنید.", "آزادسازی قرنطینه"),
                ("ثبت ضایعات", "کالای غیرقابل استفاده را با درج علت از موجودی خارج کنید.", "ثبت ضایعات"),
            )),
            ("کنترل و اصلاح موجودی", (
                ("تعدیل موجودی", "اصلاح مقدار با سند و ذکر دلیل؛ بدون بازنویسی سوابق قبلی.", "تعدیل موجودی"),
                ("انبارگردانی", "ثبت شمارش فیزیکی و مقایسه با مانده سیستم.", "انبارگردانی"),
            )),
        )
        return self._open_inventory_action_dialog("سایر عملیات موجودی", groups, "650x470")

    def open_reports_dialog(self):
        groups = (
            ("موجودی کالای امانی", "گزارش ویژه صاحبان بار، رسید، علامت بار و درجه", "امانی"),
            ("موجودی کالای خریداری‌شده فروشگاه", "گزارش ویژه فاکتور خرید و تأمین‌کننده", "خرید"),
            ("گزارش تجمیعی موجودی", "نمایش موجودی امانی و خریداری‌شده در یک گزارش", None),
        )
        top = tk.Toplevel(self.parent)
        top.title("گزارش‌ها و خروجی‌های موجودی")
        top.geometry("700x480")
        top.minsize(640, 420)
        top.configure(bg=self.colors["background"])
        top.transient(self.parent.winfo_toplevel())
        top.grab_set()
        tk.Label(top, text="گزارش‌ها و خروجی‌های موجودی", font=(self.font_family, 12, "bold"),
                 bg=self.colors["background"], fg=self.colors["navy"], anchor="e").pack(
                     fill="x", padx=14, pady=(12, 8))
        for title, description, source_type in groups:
            card = tk.LabelFrame(top, text=title, font=(self.font_family, 9, "bold"),
                                 bg=self.colors["surface"], fg=self.colors["navy"],
                                 padx=8, pady=7, labelanchor="ne")
            card.pack(fill="x", padx=12, pady=5)
            tk.Label(card, text=description, font=(self.font_family, 8),
                     bg=self.colors["surface"], fg=self.colors["muted"],
                     anchor="e").pack(side="right", padx=6)
            buttons = tk.Frame(card, bg=self.colors["surface"])
            buttons.pack(side="left")
            self._button(buttons, "چاپ / ذخیره PDF",
                         lambda st=source_type: (top.destroy(), self.print_report(st))).pack(side="left", padx=3)
            self._button(buttons, "Excel",
                         lambda st=source_type: (top.destroy(), self.export_excel(st))).pack(side="left", padx=3)
        self._button(top, "بستن", top.destroy).pack(anchor="w", padx=14, pady=10)
        fit_toplevel_to_screen(top, 700, 480, min_width=560, min_height=360)
        return top

    def open_inventory_guide(self):
        groups = (
            ("قابل برداشت", "کالای سالمی که مجاز است از انبار خارج یا فروخته شود."),
            ("قرنطینه", "کالای مشکوک یا آسیب‌دیده که هنوز در انبار نگهداری می‌شود، اما تا زمان بررسی قابل فروش یا خروج نیست."),
            ("ضایعات", "کالای غیرقابل استفاده که با سند و ذکر دلیل از موجودی قابل استفاده خارج شده است."),
        )
        top = tk.Toplevel(self.parent)
        top.title("راهنمای وضعیت موجودی")
        top.geometry("620x310")
        top.minsize(560, 270)
        fit_toplevel_to_screen(top, 620, 310, min_width=480, min_height=240)
        top.configure(bg=self.colors["background"])
        top.transient(self.parent.winfo_toplevel())
        top.grab_set()
        tk.Label(top, text="راهنمای وضعیت موجودی", font=(self.font_family, 12, "bold"),
                 bg=self.colors["background"], fg=self.colors["navy"], anchor="e").pack(
                     fill="x", padx=14, pady=(12, 8))
        for title, description in groups:
            card = tk.Frame(top, bg=self.colors["surface"], bd=1, relief="solid")
            card.pack(fill="x", padx=12, pady=4)
            tk.Label(card, text=title, font=(self.font_family, 9, "bold"),
                     bg=self.colors["surface"], fg=self.colors["navy"], anchor="e").pack(
                         fill="x", padx=8, pady=(5, 1))
            tk.Label(card, text=description, font=(self.font_family, 8),
                     bg=self.colors["surface"], fg=self.colors["text"],
                     anchor="e", justify="right", wraplength=560).pack(
                         fill="x", padx=8, pady=(1, 6))
        self._button(top, "بستن", top.destroy).pack(anchor="w", padx=14, pady=8)
        return top

    # Stage564: unified waste audit, diagnostics and historical reconciliation.
    STAGE564_WASTE_HISTORY_NET_RECONCILIATION = True

    def _stage563_get_waste_warehouse(self):
        """Ensure the system waste warehouse exists and return its catalog row."""
        ensure = getattr(self.catalog_service, "ensure_system_waste_warehouse", None)
        warehouse = None
        if callable(ensure):
            try:
                warehouse = ensure(self.actor_user_id or "system")
            except TypeError:
                warehouse = ensure()
        if isinstance(warehouse, str):
            warehouse = self.catalog_service.get_warehouse(warehouse)
        if not isinstance(warehouse, dict) or not warehouse.get("id"):
            try:
                choices = self.catalog_service.list_warehouses(active_only=False)
            except TypeError:
                choices = self.catalog_service.list_warehouses(False)
            warehouse = next((w for w in choices if str(w.get("system_role") or "") == "waste"), None)
        if not isinstance(warehouse, dict) or not warehouse.get("id"):
            raise InventoryError("انبار سیستمی ضایعات موجود نیست؛ فایل‌های Stage563 و مهاجرت کاتالوگ را بررسی کنید.")
        if not warehouse.get("name"):
            warehouse = self.catalog_service.get_warehouse(str(warehouse["id"])) or warehouse
        if not warehouse.get("is_active", 1):
            raise InventoryError("انبار سیستمی ضایعات غیرفعال است؛ ابتدا وضعیت کاتالوگ را بررسی کنید.")
        return warehouse

    def _stage564_show_waste_diagnostics(self):
        """Show actual source/database paths and read-only waste reconciliation counts."""
        try:
            warehouse = self._stage563_get_waste_warehouse()
            report = self.service.diagnose_waste_history(warehouse["id"])
        except Exception as exc:
            messagebox.showerror(
                "عیب‌یابی ضایعات",
                "گزارش خواندنی ضایعات تهیه نشد.\n\nمسیر فایل رابط: {}\nخطا: {}".format(Path(__file__).resolve(), exc),
                parent=self.parent,
            )
            return
        try:
            db_path = str(self.service.get_storage_path())
        except Exception:
            db_path = "نامشخص؛ رابط سرویس مسیر فعال را ارائه نکرد"
        try:
            catalog_path = str(self.catalog_service.get_storage_path())
        except Exception:
            catalog_path = "نامشخص؛ رابط سرویس مسیر فعال را ارائه نکرد"
        body = (
            "گزارش فقط‌خواندنی ضایعات\n\n"
            "فایل رابط در حال اجرا:\n{}\n\n"
            "پایگاه دفتر موجودی:\n{}\n\n"
            "پایگاه کاتالوگ انبارها:\n{}\n\n"
            "انبار ضایعات: {}\nشناسه انبار: {}\n\n"
            "کل ردیف‌های دفتر موجودی: {}\n"
            "ردیف‌های ضایعات قابل نمایش: {}\n"
            "مقدار ضایعات قابل نمایش: {}\n"
            "رویدادهای قدیمی ثبت ضایعات: {}\n"
            "ردیف‌های برگشت با وضعیت ضایعات: {}\n"
            "رویدادهای ضایعات با ساختار ناشناخته: {}\n"
            "رویدادهای قدیمی نیازمند سامان‌دهی: {}\n"
            "منابع/سوابق غیرقابل ردیابی: {}\n\n"
            "این گزارش هیچ داده‌ای را تغییر نداده است. اگر مسیر پایگاه موجودی با کپی آزمایشی موردنظر تطابق ندارد، برنامه از پوشهٔ دیگری اجرا شده است."
        ).format(
            Path(__file__).resolve(), db_path, catalog_path,
            warehouse.get("name", "انبار ضایعات"), warehouse.get("id", ""),
            to_persian_digits(report.get("ledger_row_count", 0)),
            to_persian_digits(report.get("visible_waste_row_count", 0)),
            _quantity_text(report.get("visible_waste_quantity", 0), ""),
            to_persian_digits(report.get("raw_writeoff_count", 0)),
            to_persian_digits(report.get("raw_return_waste_count", 0)),
            to_persian_digits(report.get("unknown_waste_event_count", 0)),
            to_persian_digits(report.get("pending_legacy_total_count", 0)),
            to_persian_digits(report.get("unresolved_source_count", 0)),
        )
        messagebox.showinfo("عیب‌یابی ضایعات", body, parent=self.parent)

    def _stage563_reconcile_waste_history(self):
        """Stage564 unified, safe reconciliation entry point retained for compatibility."""
        if "inventory.adjust" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "برای سامان‌دهی سوابق ضایعات، مجوز ثبت و اصلاح موجودی لازم است.", parent=self.parent)
            return
        try:
            warehouse = self._stage563_get_waste_warehouse()
            preview = self.service.preview_legacy_waste_records(warehouse["id"])
        except Exception as exc:
            messagebox.showerror("بررسی سوابق ضایعات", str(exc), parent=self.parent)
            return
        if int(preview.get("unresolved_source_count") or 0) > 0:
            messagebox.showerror(
                "سوابق ضایعات نیازمند بررسی",
                "تعداد {} سابقه به منبع قابل ردیابی متصل نیست. هیچ تغییری ثبت نشد.\n\nابتدا «عیب‌یابی ضایعات» را باز کنید و مسیر پایگاه داده و گزارش سوابق را بررسی کنید.".format(
                    to_persian_digits(preview.get("unresolved_source_count") or 0)),
                parent=self.parent,
            )
            return
        if not int(preview.get("total_count") or 0):
            self._refresh_warehouse_filter_choices()
            self.stock_state_var.set("ضایعات")
            label = next((label for label, item_id in self.warehouse_map.items()
                          if str(item_id) == str(warehouse["id"])), "همه انبارها")
            self.warehouse_var.set(label)
            self.refresh()
            visible_count = int(preview.get("visible_waste_row_count") or 0)
            visible_qty = _quantity_text(preview.get("visible_waste_quantity") or 0, "")
            history_count = int(preview.get("raw_writeoff_count") or 0) + int(preview.get("raw_return_waste_count") or 0)
            msg = (
                "سوابق تازه‌ای برای انتقال پیدا نشد.\n\n"
                "ردیف‌های ضایعات قابل نمایش: {}\nمقدار قابل نمایش: {}\n"
                "سوابق تاریخی شناسایی‌شده: {}\n\n"
                "اگر این تعداد با سابقه‌های ثبت‌شدهٔ شما سازگار نیست، «عیب‌یابی ضایعات» را باز کنید؛ مسیر منبع و پایگاه داده در آن نمایش داده می‌شود."
            ).format(to_persian_digits(visible_count), visible_qty, to_persian_digits(history_count))
            if history_count and not visible_count:
                messagebox.showwarning("ضایعات هنوز قابل نمایش نیست", msg, parent=self.parent)
            else:
                messagebox.showinfo("وضعیت ضایعات", msg, parent=self.parent)
            return
        writeoff_count = int(preview.get("legacy_writeoff_count") or 0)
        balance_count = int(preview.get("legacy_return_balance_count") or 0)
        writeoff_qty = _quantity_text(preview.get("legacy_writeoff_quantity") or 0, "")
        return_qty = _quantity_text(preview.get("legacy_return_balance_quantity") or 0, "")
        confirmation = (
            "سوابق زیر برای انتقال به انبار مستقل ضایعات پیدا شد:\n\n"
            "ثبت ضایعات قدیمی: {} رویداد، مجموع {}\n"
            "ماندهٔ برگشت‌های ضایعاتی در انبارهای قبلی: {} مانده، مجموع {}\n\n"
            "یک سند الحاقی ثبت می‌شود؛ رویدادهای قبلی پاک یا ویرایش نمی‌شوند. ضایعات به موجودی قابل برداشت اضافه نمی‌شود.\n"
            "ادامه می‌دهید؟"
        ).format(to_persian_digits(writeoff_count), writeoff_qty,
                 to_persian_digits(balance_count), return_qty)
        if not messagebox.askyesno("سامان‌دهی سوابق ضایعات", confirmation, parent=self.parent):
            return
        try:
            result = self.service.reconcile_legacy_waste_records(
                warehouse["id"], warehouse["name"], self.actor_user_id or "system",
                reason="سامان‌دهی و نمایش سوابق تاریخی ضایعات",
            )
        except Exception as exc:
            messagebox.showerror("سامان‌دهی سوابق ضایعات", "عملیات به‌طور کامل لغو شد؛ دادهٔ ناقصی ثبت نشد.\n\nجزئیات: {}".format(exc), parent=self.parent)
            return
        self._refresh_warehouse_filter_choices()
        self.stock_state_var.set("ضایعات")
        label = next((label for label, item_id in self.warehouse_map.items()
                      if str(item_id) == str(warehouse["id"])), "همه انبارها")
        self.warehouse_var.set(label)
        self.refresh()
        try:
            after = self.service.diagnose_waste_history(warehouse["id"])
        except Exception:
            after = {}
        messagebox.showinfo(
            "سامان‌دهی انجام شد",
            "سند {} ثبت شد.\nرویدادهای ثبت ضایعات قدیمی: {}\nمانده‌های برگشت منتقل‌شده: {}\nمقدار سامان‌دهی‌شده: {}\n\n"
            "اکنون ردیف‌های ضایعات قابل نمایش: {}؛ مقدار قابل نمایش: {}".format(
                to_persian_digits(result.get("document_no") or "—"),
                to_persian_digits(result.get("moved_writeoff_events") or 0),
                to_persian_digits(result.get("moved_return_balances") or 0),
                _quantity_text(result.get("moved_quantity") or 0, ""),
                to_persian_digits(after.get("visible_waste_row_count", 0)),
                _quantity_text(after.get("visible_waste_quantity", 0), "")),
            parent=self.parent,
        )

    def _selected_source_type(self):
        label = self.source_type_var.get() if hasattr(self, "source_type_var") else "همه موجودی‌ها"
        return {"فقط کالای امانی": "امانی", "فقط کالای خریداری‌شده فروشگاه": "خرید"}.get(label, "")

    def _refresh_warehouse_filter_choices(self):
        """Refresh warehouse choices and report failures instead of silently hiding waste."""
        previous_label = str(self.warehouse_var.get() or "همه انبارها")
        previous_id = str(getattr(self, "warehouse_map", {}).get(previous_label, "") or "")
        try:
            self._stage563_get_waste_warehouse()
            warehouses = self.catalog_service.list_warehouses(active_only=True)
        except Exception as exc:
            if not getattr(self, "_stage564_warehouse_error_shown", False):
                self._stage564_warehouse_error_shown = True
                messagebox.showwarning(
                    "فهرست انبارها به‌روز نشد",
                    "انبار سیستمی ضایعات قابل بازیابی نبود؛ فهرست قبلی مخفیانه به‌عنوان وضعیت درست استفاده نمی‌شود.\n\nخطا: {}".format(exc),
                    parent=self.parent,
                )
            try:
                warehouses = self.catalog_service.list_warehouses(active_only=True)
            except Exception:
                return
        new_map = {"همه انبارها": ""}
        labels = ["همه انبارها"]
        for warehouse in warehouses:
            label = warehouse_choice_label(warehouse)
            item_id = str(warehouse.get("id") or "")
            if not label or not item_id:
                continue
            if label in new_map and new_map[label] != item_id:
                label = "{} [{}]".format(label, item_id[-6:])
            new_map[label] = item_id
            labels.append(label)
        selected_label = "همه انبارها"
        if previous_id:
            selected_label = next((label for label, item_id in new_map.items() if item_id == previous_id), "همه انبارها")
        elif previous_label in new_map:
            selected_label = previous_label
        self.warehouse_map = new_map
        self.warehouse_labels = labels
        self.warehouse_var.set(selected_label)
        combo = getattr(self, "warehouse_filter_combo", None)
        if combo is not None:
            try:
                combo.configure(values=tuple(labels))
            except Exception:
                pass
        self._stage564_warehouse_error_shown = False

    def _active_filter_values(self, source_type_override=None):
        warehouse_id = self.warehouse_map.get(self.warehouse_var.get(), "") if hasattr(self, "warehouse_map") else ""
        search = self.search_var.get() if hasattr(self, "search_var") else ""
        source_type = self._selected_source_type() if source_type_override is None else source_type_override
        return search, warehouse_id, source_type, self.selected_party_id

    def open_party_search(self):
        search, warehouse_id, source_type, _party_id = self._active_filter_values()
        if hasattr(self.service, "list_balance_parties"):
            records = self.service.list_balance_parties(
                search=search, warehouse_id=warehouse_id, source_type=source_type,
            )
        else:
            # Backward-compatible fallback for injected legacy/test services.
            rows = self.service.list_balances(search=search, warehouse_id=warehouse_id,
                                              source_type=source_type, include_zero=False)
            records_by_id = {}
            for row in rows:
                if row.get("source_type", "امانی") == "خرید":
                    party_id = str(row.get("supplier_party_id") or "").strip()
                    party_name = str(row.get("supplier_name") or "").strip()
                    role_title = "تأمین‌کننده"
                else:
                    party_id = str(row.get("owner_party_id") or "").strip()
                    party_name = str(row.get("owner_name") or "").strip()
                    role_title = "صاحب بار"
                if not party_id or not party_name:
                    continue
                record = records_by_id.setdefault(party_id, {
                    "id": party_id, "display_name": party_name, "mobile": "", "role_titles": [],
                })
                if role_title not in record["role_titles"]:
                    record["role_titles"].append(role_title)
            records = list(records_by_id.values())
        picker = SearchableRecordPicker(
            self.parent, records, "party", self._on_party_selected,
            self.font_family, self.theme_name,
            title="جستجوی صاحب بار یا تأمین‌کننده در موجودی انبار",
        )
        return picker

    def _on_party_selected(self, record):
        self.selected_party_id = str(record.get("id") or "")
        self.selected_party_name = str(record.get("display_name") or "")
        roles = record.get("role_titles") or []
        role_text = " / ".join(roles) if roles else "طرف‌حساب"
        self.party_selection_var.set("{} — {}".format(self.selected_party_name, role_text))
        self._update_filter_summary()
        self.refresh()

    def clear_party_search(self, refresh=True):
        self.selected_party_id = ""
        self.selected_party_name = ""
        if hasattr(self, "party_selection_var"):
            self.party_selection_var.set("همه صاحبان بار و تأمین‌کنندگان")
        self._update_filter_summary()
        if refresh:
            self.refresh()

    def _load_unit_lookup(self):
        try:
            units = self.catalog_service.list_units(active_only=False)
        except (AttributeError, TypeError, Exception):
            units = ()
        return {str(unit.get("id")): unit for unit in (units or ()) if unit.get("id")}

    def _sort_inventory_rows_newest_first(self, rows):
        """Sort inventory rows by their source-entry document, newest first.

        BAR-YYYYMMDD-NNNN numbers are authoritative when present. For legacy
        records without a date-bearing number, use the linked consignment date.
        A larger daily sequence is newer and therefore appears first.
        """
        date_by_id = {}
        source_db = self.consignment_database
        connection = getattr(source_db, "connection", source_db)
        if connection is not None:
            try:
                consignment_ids = sorted({
                    str(row.get("consignment_id") or "") for row in rows
                    if row.get("consignment_id")
                })
                if consignment_ids:
                    placeholders = ",".join("?" for _ in consignment_ids)
                    records = connection.execute(
                        "SELECT id, gregorian_date, document_no FROM consignments WHERE id IN ({})".format(placeholders),
                        consignment_ids,
                    ).fetchall()
                else:
                    records = ()
                for record in records:
                    date_by_id[str(record["id"])] = (
                        str(record["gregorian_date"] or ""), str(record["document_no"] or "")
                    )
            except Exception:
                date_by_id = {}

        def sort_key(row):
            document_no = str(row.get("source_document_no") or row.get("consignment_no") or "")
            meta = date_by_id.get(str(row.get("consignment_id") or ""), ("", ""))
            if not document_no:
                document_no = meta[1]
            normalized_doc = document_no.replace("‐", "-").replace("‑", "-").replace("–", "-").replace("—", "-")
            parts = normalized_doc.split("-")
            if len(parts) >= 3 and len(parts[1]) == 8 and parts[1].isdigit() and parts[2].isdigit():
                number_date, sequence = parts[1], int(parts[2])
            else:
                number_date = ""
                sequence_match = re.search(r"(\d+)$", document_no)
                sequence = int(sequence_match.group(1)) if sequence_match else -1
            # The real source document date wins; BAR-... date is a fallback
            # for historic rows and non-date-aware imports. Same-day rows are
            # ordered by source-document time, then document serial/no.
            date_key = str(row.get("source_document_date") or meta[0] or number_date or "")
            time_key = str(row.get("source_document_created_at") or row.get("created_at") or "")
            return (date_key or "0000-00-00", time_key, sequence, document_no,
                    str(row.get("id") or ""), str(row.get("warehouse_name") or ""),
                    str(row.get("stock_state") or ""))

        return sorted(rows, key=sort_key, reverse=True)

    def _actor_display_name(self, actor_user_id, details=None):
        details = details if isinstance(details, dict) else {}
        snapshot = str(details.get("actor_user_name_snapshot") or "").strip()
        if snapshot:
            return snapshot
        actor_id = str(actor_user_id or "")
        if not actor_id or actor_id.lower() == "system" or actor_id == str(self.actor_user_id or ""):
            return self.current_user_name or "کاربر"
        if callable(self.user_display_name_resolver):
            try:
                return self.user_display_name_resolver(actor_id) or actor_id
            except Exception:
                pass
        return actor_id

    def _schedule_search_refresh(self):
        if self._search_refresh_job is not None:
            try:
                self.parent.after_cancel(self._search_refresh_job)
            except tk.TclError:
                pass
        self._inventory_page_offset = 0
        try:
            self._search_refresh_job = self.parent.after(250, self.refresh)
        except tk.TclError:
            self._search_refresh_job = None

    def _previous_inventory_page(self):
        if self._inventory_page_offset <= 0:
            return
        self._inventory_page_offset = max(0, self._inventory_page_offset - self._inventory_page_size)
        self.refresh(reset_page=False)

    def _next_inventory_page(self):
        if not self._inventory_has_more:
            return
        self._inventory_page_offset += self._inventory_page_size
        self.refresh(reset_page=False)

    def refresh(self, reset_page=True):
        if reset_page:
            self._inventory_page_offset = 0
        try:
            if self.consignment_database is not None:
                self.service.import_confirmed_consignments(self.consignment_database, self.actor_user_id)
            self._refresh_warehouse_filter_choices()
            search, warehouse_id, source_type, party_id = self._active_filter_values()
            rows = self.service.list_balances(
                search=search, warehouse_id=warehouse_id, source_type=source_type,
                party_id=party_id, include_zero=False,
                limit=self._inventory_page_size + 1, offset=self._inventory_page_offset,
                stock_state=(self.stock_state_var.get()
                             if hasattr(self, "stock_state_var") and self.stock_state_var.get() != "همه وضعیت‌ها"
                             else ""),
            )
            self._inventory_has_more = len(rows) > self._inventory_page_size
            rows = rows[:self._inventory_page_size]
            # Stock state is filtered in the service query before paging so
            # later pages cannot skip matching rows.
        except Exception as exc:
            messagebox.showerror("به‌روزرسانی موجودی", str(exc), parent=self.parent)
            return
        rows = self._sort_inventory_rows_newest_first(rows)
        self.rows = rows
        self._unit_lookup = self._load_unit_lookup()
        self._row_by_id = {}
        for item in self.tree.get_children(""):
            self.tree.delete(item)
        for row in rows:
            row_key = "{}:{}:{}".format(row["id"], row["warehouse_id"], row["stock_state"])
            self._row_by_id[row_key] = row
            display_values = _inventory_display_values(row, self._unit_lookup)
            values = tuple(display_values[column] for column in self.inventory_columns)
            if row["stock_state"] == "قرنطینه":
                tags = ["quarantine"]
            elif row["stock_state"] == "ضایعات":
                tags = ["waste"]
            else:
                tags = []
            # STAGE573_WASTE_ROW_TAG_COMPAT: compatibility override immediately before row rendering
            if row.get("stock_state") == "ضایعات":
                tags = ["waste_legacy"] if row.get("_stage571_virtual_legacy_waste") else ["waste"]
            insert_kodkhoda_row(self.tree, "", "end", iid=row_key, values=values, tags=tags)
        if hasattr(self, "empty_state_label"):
            if rows:
                self.empty_state_label.place_forget()
            else:
                selected_state = self.stock_state_var.get()
                if selected_state == "ضایعات":
                    empty_text = ("ماندهٔ ضایعاتی برای نمایش پیدا نشد.\n"
                                  "فیلترهای شخص/جست‌وجو را بررسی کنید؛ سوابق قدیمی فقط با نشانهٔ قابل‌ردیابی ضایعات نمایش داده می‌شوند.")
                elif selected_state == "قرنطینه":
                    empty_text = "در حال حاضر ماندهٔ مثبت قرنطینه برای نمایش پیدا نشد."
                elif selected_state == "قابل برداشت":
                    empty_text = "در حال حاضر ماندهٔ مثبت قابل برداشت برای نمایش پیدا نشد."
                else:
                    empty_text = "موجودی با ماندهٔ مثبت برای نمایش پیدا نشد.\nفیلترهای جست‌وجو و شخص را بررسی کنید."
                self.empty_state_label.configure(text=empty_text)
                self.empty_state_label.place(relx=0.5, rely=0.46, anchor="center")
        self._refresh_stock_state_tabs()
        self.tree.tag_configure("waste_legacy", background="#FFF3D6", foreground="#80520B")
        self.tree.tag_configure("quarantine", background="#FFF0DF", foreground="#8A4B08")
        self.tree.tag_configure("waste", background="#FCE8E6", foreground="#8F1D2C")
        type_label = "کالای امانی" if source_type == "امانی" else ("کالای خریداری‌شده" if source_type == "خرید" else "امانی و خرید")
        page_number = (self._inventory_page_offset // self._inventory_page_size) + 1
        self.status_var.set("{} ردیف در این صفحه — {}".format(to_persian_digits(len(rows)), type_label))
        if hasattr(self, "inventory_page_label"):
            self.inventory_page_label.configure(text="صفحه {}".format(to_persian_digits(page_number)))
            self.inventory_previous_button.configure(state=("normal" if self._inventory_page_offset else "disabled"))
            self.inventory_next_button.configure(state=("normal" if self._inventory_has_more else "disabled"))
        self._update_filter_summary()
        self._update_status()

    def _selected(self):
        selection = self.tree.selection()
        if not selection:
            messagebox.showinfo("انتخاب ردیف کالا", "ابتدا ردیف کالای موردنظر را از فهرست انتخاب کنید.", parent=self.parent)
            return None
        return self._row_by_id.get(selection[0])

    def _update_status(self):
        selection = self.tree.selection()
        if not selection:
            if hasattr(self, "selection_hint_var"):
                self.selection_hint_var.set("برای انجام عملیات، ابتدا یک ردیف موجودی از جدول انتخاب کنید.")
            return
        row = self._row_by_id.get(selection[0])
        if row:
            party_label = row.get("supplier_name", "") if row.get("source_type") == "خرید" else row["owner_name"]
            if hasattr(self, "selection_hint_var"):
                self.selection_hint_var.set(
                    "ردیف انتخاب‌شده: {} | {} | قابل برداشت: {} | مانده در وضعیت {}: {}".format(
                        row["product_name"], party_label,
                        _quantity_text(row.get("available_balance", 0), row["base_unit_name"]),
                        row.get("stock_state", ""),
                        _quantity_text(row.get("state_balance", row.get("balance", 0)), row["base_unit_name"]),
                    )
                )

    def open_operation(self, operation):
        if "inventory.adjust" not in self.permissions:
            messagebox.showwarning("عدم دسترسی", "مجوز ثبت و اصلاح اسناد موجودی را ندارید.", parent=self.parent)
            return
        row = self._selected()
        if not row:
            return
        # STAGE571_INVENTORY_STATE_REDESIGN: historical projections are view-only.
        if row.get("_stage571_virtual_legacy_waste"):
            messagebox.showwarning(
                "سابقهٔ ضایعات فقط برای مشاهده",
                "این ردیف نمایش محاسباتی سابقهٔ قدیمی است و موجودی فیزیکی قابل عملیات نیست.\n\n"
                "برای عملیات انبار، ردیف موجودی واقعی را انتخاب کنید.",
                parent=self.parent,
            )
            return
        if operation in ("انتقال بین انبارها", "حواله خروج", "انبارگردانی", "انتقال به قرنطینه") and row["stock_state"] != "قابل برداشت":
            messagebox.showwarning("وضعیت ردیف کالا", "این عملیات فقط برای موجودی قابل برداشت انجام می‌شود. کالای قرنطینه‌شده تا زمان بررسی قابل خروج یا انتقال نیست.", parent=self.parent)
            return
        if operation == "ثبت ضایعات" and row["stock_state"] not in ("قابل برداشت", "قرنطینه"):
            messagebox.showwarning("وضعیت ردیف کالا", "ثبت ضایعات فقط برای موجودی قابل برداشت یا قرنطینه‌شده انجام می‌شود.", parent=self.parent)
            return
        if operation == "آزادسازی قرنطینه" and row["stock_state"] != "قرنطینه":
            messagebox.showinfo("وضعیت ردیف کالا", "برای آزادسازی، ردیف قرنطینه را انتخاب کنید.", parent=self.parent)
            return
        warehouses = self.catalog_service.list_warehouses(active_only=True)
        InventoryOperationDialog(self.parent, operation, row, warehouses,
                                 self.font_family, self.theme_name, self._submit_operation)

    def _submit_operation(self, operation, row, payload):
        qty = payload["quantity"]
        reason = payload["reason"]
        if operation == "انتقال بین انبارها":
            target = payload["target_warehouse"]
            result = self.service.transfer(row["id"], row["warehouse_id"], row["warehouse_name"],
                                           target["id"], target["name"], qty,
                                           self.actor_user_id, reason)
        elif operation == "حواله خروج":
            result = self.service.issue(row["id"], row["warehouse_id"], row["warehouse_name"],
                                        qty, self.actor_user_id, reason)
        elif operation == "تعدیل موجودی":
            result = self.service.adjust(row["id"], row["warehouse_id"], row["warehouse_name"],
                                         qty, self.actor_user_id, reason,
                                         quarantine=payload["quarantine"])
        elif operation == "ثبت ورود کالا":
            result = self.service.register_stock_in(
                row["id"], row["warehouse_id"], row["warehouse_name"], qty,
                self.actor_user_id, reason, quarantine=payload["quarantine"])
        elif operation == "انتقال به قرنطینه":
            result = self.service.quarantine_stock(
                row["id"], row["warehouse_id"], row["warehouse_name"], qty,
                self.actor_user_id, reason)
        elif operation == "ثبت ضایعات":
            waste_warehouse = self._stage563_get_waste_warehouse()
            result = self.service.record_waste(
                row["id"], row["warehouse_id"], row["warehouse_name"], qty,
                self.actor_user_id, reason, stock_state=row["stock_state"],
                waste_warehouse_id=waste_warehouse["id"],
                waste_warehouse_name=waste_warehouse["name"])
        elif operation == "آزادسازی قرنطینه":
            result = self.service.release_quarantine(row["id"], row["warehouse_id"], row["warehouse_name"],
                                                     qty, self.actor_user_id, reason)
        elif operation == "انبارگردانی":
            result = self.service.stocktake(row["id"], row["warehouse_id"], row["warehouse_name"],
                                            qty, self.actor_user_id, reason)
        else:
            raise InventoryError("عملیات انتخاب‌شده شناخته‌شده نیست.")
        messagebox.showinfo("ثبت موفق", "سند {} با شماره {} ثبت شد.".format(operation, to_persian_digits(result["document_no"])), parent=self.parent)
        # STAGE571_INVENTORY_STATE_REDESIGN: after a waste posting, show the
        # global waste state so both current destination postings and read-only
        # projections of legacy write-off-only rows remain visible.
        if operation == "ثبت ضایعات":
            self._refresh_warehouse_filter_choices()
            self.stock_state_var.set("ضایعات")
            self.warehouse_var.set("همه انبارها")
            self._refresh_stock_state_tabs()
        elif operation == "انتقال به قرنطینه":
            self.stock_state_var.set("قرنطینه")
            self._refresh_stock_state_tabs()
        elif operation == "آزادسازی قرنطینه":
            self.stock_state_var.set("قابل برداشت")
            self._refresh_stock_state_tabs()
        self.refresh()

    def open_history_source_picker(self):
        """Open the source selector used by the Reports > Stock history route."""
        rows = list(getattr(self, "rows", ()) or ())
        if not rows:
            messagebox.showinfo(
                "گزارش گردش کالا", "در حال حاضر موجودی ثبت‌شده‌ای برای نمایش کارت گردش پیدا نشد.",
                parent=self.parent,
            )
            return None

        top = tk.Toplevel(self.parent)
        self.history_source_picker = top
        top.title("انتخاب موجودی برای گزارش گردش کالا")
        top.configure(bg=self.colors["background"])
        fit_toplevel_to_screen(top, 1120, 570, min_width=760, min_height=420, margin_y=76)
        top.transient(self.parent.winfo_toplevel())
        build_kodkhoda_header(
            top, "انتخاب موجودی برای گزارش گردش کالا",
            self.font_family, self.theme_name, height=52,
        )

        filter_host = tk.Frame(
            top, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
        )
        filter_host.pack(fill="x", padx=8, pady=(4, 5))
        filter_host.grid_columnconfigure(1, weight=1)
        build_rtl_field_caption(
            filter_host, "جست‌وجو (کالا، صاحب بار، تأمین‌کننده، علامت بار یا شماره سند)",
            self.font_family, 8, self.colors["surface"], self.colors["text"], bold=True,
        ).grid(row=0, column=2, sticky="e", padx=7, pady=6)
        search_var = tk.StringVar(master=filter_host, value="")
        self.history_source_picker_search_var = search_var
        search_entry = ttk.Entry(
            filter_host, textvariable=search_var, justify="right", width=48,
            font=(self.font_family, 9),
        )
        search_entry.grid(row=0, column=1, sticky="ew", padx=6, pady=5, ipady=3)
        self.history_source_picker_search_entry = search_entry
        bind_persian_input(search_entry, live=False)

        table_section = tk.Frame(
            top, bg=self.colors["surface"],
            highlightbackground=self.colors["border"], highlightthickness=1,
        )
        table_section.pack(fill="both", expand=True, padx=8, pady=4)
        caption = tk.Frame(table_section, bg=self.colors["accent_soft"], height=26)
        caption.pack(fill="x", padx=1, pady=1)
        caption.pack_propagate(False)
        build_rtl_field_caption(
            caption, "موجودی‌های ثبت‌شده (برای مشاهده کارت گردش، یک ردیف را انتخاب کنید)",
            self.font_family, 8, self.colors["accent_soft"], self.colors["navy"], bold=True,
        ).pack(fill="both", padx=7, pady=1)
        tree_host = tk.Frame(table_section, bg=self.colors["surface"])
        tree_host.pack(fill="both", expand=True, padx=4, pady=4)
        display_columns = ("product", "party", "source", "mark", "warehouse", "quantity", "source_type", "state")
        self.history_source_picker_display_order = display_columns
        columns = tuple(reversed(display_columns))
        labels = {
            "product": "نام کالا", "party": "صاحب بار / تأمین‌کننده",
            "source": "شماره محموله / سند ورود", "mark": "علامت بار",
            "warehouse": "انبار", "quantity": "مانده موجودی",
            "source_type": "نوع موجودی", "state": "وضعیت",
        }
        widths = {"product": 150, "party": 160, "source": 160, "mark": 100,
                  "warehouse": 120, "quantity": 150, "source_type": 120, "state": 100}
        style, _ = configure_kodkhoda_treeview(
            top, self.font_family, self.theme_name, "InventoryHistoryPicker",
        )
        tree = ttk.Treeview(tree_host, columns=columns, show="headings", style=style, height=13)
        self.history_source_picker_tree = tree
        for column in columns:
            tree.heading(column, text=labels[column], anchor="e")
            tree.column(column, width=widths[column], minwidth=75, anchor="e",
                        stretch=column in ("product", "party", "source"))
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        ybar = ttk.Scrollbar(tree_host, orient="vertical", command=tree.yview)
        xbar = ttk.Scrollbar(tree_host, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        tree.grid(row=0, column=0, sticky="nsew")
        ybar.grid(row=0, column=1, sticky="ns")
        xbar.grid(row=1, column=0, sticky="ew")
        tree_host.grid_rowconfigure(0, weight=1)
        tree_host.grid_columnconfigure(0, weight=1)

        row_lookup = {}

        def refresh_picker(*_args):
            query = search_var.get().strip()
            tree.delete(*tree.get_children(""))
            row_lookup.clear()
            for row in rows:
                source_no = row.get("consignment_no") or row.get("source_document_no") or ""
                party = row.get("supplier_name", "") if row.get("source_type") == "خرید" else row.get("owner_name", "")
                visible_values = {
                    "product": row.get("product_name", ""),
                    "party": party,
                    "source": source_no,
                    "mark": (format_cargo_mark_display(row.get("cargo_mark", ""))),
                    "warehouse": row.get("warehouse_name", ""),
                    "quantity": _quantity_text(row.get("balance", 0), row.get("base_unit_name", "")),
                    "source_type": "کالای خریداری‌شده فروشگاه" if row.get("source_type") == "خرید" else "کالای امانی",
                    "state": row.get("stock_state", ""),
                }
                searchable = " ".join(str(value or "") for value in visible_values.values())
                if query and not search_matches(query, searchable):
                    continue
                iid = str(len(row_lookup))
                row_lookup[iid] = row
                tree.insert("", "end", iid=iid,
                            values=tuple(visible_values[key] for key in columns))
            children = tree.get_children("")
            if children:
                tree.selection_set(children[0])
                tree.focus(children[0])

        def accept_selection():
            selection = tree.selection()
            if not selection:
                messagebox.showinfo(
                    "انتخاب موجودی", "ابتدا یک ردیف موجودی را انتخاب کنید.", parent=top,
                )
                return
            selected_row = row_lookup.get(selection[0])
            if selected_row is None:
                messagebox.showerror(
                    "انتخاب موجودی", "ردیف انتخاب‌شده در فهرست پیدا نشد.", parent=top,
                )
                return
            top.destroy()
            self.show_history(row=selected_row)

        actions = tk.Frame(top, bg=self.colors["background"])
        actions.pack(side="bottom", fill="x", padx=8, pady=(4, 7))
        self.history_source_picker_accept_button = self._button(
            actions, "نمایش کارت گردش", accept_selection, primary=True,
        )
        self.history_source_picker_accept_button.pack(side="right", padx=3)
        self._button(actions, "بستن", top.destroy).pack(side="left", padx=3)
        search_var.trace_add("write", refresh_picker)
        tree.bind("<Double-1>", lambda _event: accept_selection())
        refresh_picker()
        search_entry.focus_set()
        return top

    def show_history(self, row=None):
        row = row or self._selected()
        if not row:
            return
        history = self.service.source_history(row["id"])
        top = tk.Toplevel(self.parent)
        history_title = "کارت گردش موجودی خریداری‌شده" if row.get("source_type") == "خرید" else "کارت گردش کالای امانی"
        top.title(history_title)
        top.geometry("980x540")
        fit_toplevel_to_screen(top, 980, 540, min_width=720, min_height=400)
        top.configure(bg=self.colors["background"])
        tk.Label(top, text=history_title, font=(self.font_family, 12, "bold"),
                 bg=self.colors["background"], fg=self.colors["navy"], anchor="e").pack(fill="x", padx=12, pady=(10, 2))
        if row.get("source_type") == "خرید":
            detail_fields = [
                ("شماره فاکتور خرید", to_persian_digits(row.get("source_document_no", ""))),
                ("نام کالا", row.get("product_name", "")),
                ("تأمین‌کننده", row.get("supplier_name", "")),
                ("واحد پایه", row.get("base_unit_name", "")),
            ]
        else:
            detail_fields = [
                ("شماره رسید", to_persian_digits(row.get("consignment_no", ""))),
                ("نام کالا", row.get("product_name", "")),
                ("صاحب بار", row.get("owner_name", "")),
                ("علامت بار", (format_cargo_mark_display(row.get("cargo_mark", "")))),
                ("درجه", row.get("grade", "")),
            ]
        detail_host = tk.Frame(top, bg=self.colors["background"])
        detail_host.pack(fill="x", padx=10, pady=6)
        for label_text, value_text in detail_fields:
            field = tk.Frame(detail_host, bg=self.colors["surface"],
                             highlightbackground=self.colors["border"], highlightthickness=1)
            field.pack(side="right", fill="both", expand=True, padx=2)
            tk.Label(field, text=label_text, font=(self.font_family, 7),
                     bg=self.colors["surface"], fg=self.colors.get("muted", self.colors["text"]),
                     anchor="e", justify="right").pack(fill="x", padx=6, pady=(4, 1))
            tk.Label(field, text=str(value_text or "—"), font=(self.font_family, 8, "bold"),
                     bg=self.colors["surface"], fg=self.colors["text"],
                     anchor="e", justify="right", wraplength=190).pack(fill="x", padx=6, pady=(1, 5))
        history_toolbar = tk.Frame(top, bg=self.colors["background"])
        history_toolbar.pack(fill="x", padx=10, pady=(2, 4))
        self._button(history_toolbar, "چاپ / ذخیره PDF کارت گردش کالا",
                     lambda: self.print_source_history(row, history)).pack(side="right", padx=2)
        self._button(history_toolbar, "Excel",
                     lambda: self.export_history_excel(row, history)).pack(side="right", padx=2)
        host = tk.Frame(top, bg=self.colors["background"])
        host.pack(fill="both", expand=True, padx=10, pady=5)
        # Requested right-to-left visual order. ttk.Treeview lays its internal
        # columns from left to right, so the data order is reversed here.
        visual_order = (
            "invoice_number", "event", "quantity", "warehouse",
            "details", "state", "actor", "time",
        )
        cols = tuple(reversed(visual_order))
        style, _ = configure_kodkhoda_treeview(top, self.font_family, self.theme_name, "InventoryHistory")
        tree = ttk.Treeview(host, columns=cols, show="headings", style=style)
        headers = {
            "details": "توضیحات", "invoice_number": "شماره فاکتور", "actor": "کاربر",
            "time": "زمان", "state": "وضعیت", "quantity": "تغییر مقدار",
            "event": "نوع گردش", "warehouse": "انبار",
        }
        widths = {
            "details": 155, "invoice_number": 135, "actor": 90, "time": 125,
            "state": 85, "quantity": 95, "event": 105, "warehouse": 100,
        }
        for col in cols:
            tree.heading(col, text=headers[col], anchor="center" if col == "invoice_number" else "e")
            tree.column(
                col, width=widths[col], minwidth=70 if col not in ("invoice_number", "details", "time") else 105,
                anchor="center" if col == "invoice_number" else "e",
                stretch=(col == "details"),
            )
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        ys = ttk.Scrollbar(host, orient="vertical", command=tree.yview)
        xs = ttk.Scrollbar(host, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        tree.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        host.grid_rowconfigure(0, weight=1)
        host.grid_columnconfigure(0, weight=1)
        history_by_iid = {}
        linked_sales_count = 0
        for index, item in enumerate(history):
            try:
                details = json.loads(item.get("details_json") or "{}")
            except (TypeError, ValueError):
                details = {}
            document_number = _inventory_history_document_number_from_history(item, details)
            qty = Decimal(item["quantity_delta"])
            time_text = _jalali_stamp(item["occurred_at"])
            detail_text = _inventory_history_operation_description(item, details)
            invoice_number_text = _inventory_history_invoice_number_display(document_number)
            event_text = normalize_persian_display(str(item.get("event_type") or "").strip())
            tags = ()
            if _sales_invoice_reference_from_history(item):
                linked_sales_count += 1
                tags = ("linked_sales_invoice",)
            iid = str(item.get("id") or "history-{}".format(index))
            history_by_iid[iid] = item
            tree.insert("", "end", iid=iid, values=(
                to_persian_digits(time_text),
                self._actor_display_name(item.get("actor_user_id"), details),
                item["stock_state"], detail_text, item["warehouse_name"],
                ("+" if qty > 0 else "") + _quantity_text(qty, row.get("base_unit_name", "")),
                event_text, invoice_number_text,
            ), tags=tags)
        if linked_sales_count:
            tree.tag_configure("linked_sales_invoice", foreground=self.colors.get("blue", "#3976A8"))
            tk.Label(
                top, text="برای مشاهده فاکتور فروش مرتبط، روی ردیف «فاکتور فروش» دوبار کلیک کنید.",
                font=(self.font_family, 8, "bold"), bg=self.colors["background"],
                fg=self.colors.get("blue", self.colors["text"]), anchor="e", justify="right",
            ).pack(fill="x", padx=12, pady=(0, 3))

        tree.bind(
            "<Double-1>",
            lambda event: self._on_history_double_click(event, tree, history_by_iid),
        )

    def _on_history_double_click(self, event, tree, history_by_iid):
        """Open the exact sales invoice linked to a clicked sale-out movement."""
        try:
            iid = tree.identify_row(event.y)
        except (AttributeError, tk.TclError):
            iid = ""
        item = history_by_iid.get(iid)
        if not item or not _sales_invoice_reference_from_history(item):
            return None
        self.open_related_sales_invoice(item)
        return "break"

    def open_related_sales_invoice(self, history_item):
        """Display the immutable source invoice for a sale-out inventory event."""
        sales_no = _sales_invoice_reference_from_history(history_item)
        if not sales_no:
            return False
        if not ("sales.view" in self.permissions or "reports.view" in self.permissions):
            messagebox.showwarning(
                "عدم دسترسی به فاکتور فروش",
                "برای مشاهده فاکتور فروش مرتبط، مجوز مشاهده فروش یا گزارش‌ها لازم است.",
                parent=self.parent,
            )
            return False
        if self.sales_service is None:
            messagebox.showerror(
                "فاکتور فروش مرتبط",
                "اتصال دفتر فروش در این صفحه در دسترس نیست؛ فاکتور از مسیر فروش قابل پیگیری است.",
                parent=self.parent,
            )
            return False
        normalized_no = to_standard_digits(sales_no).strip()
        try:
            candidates = self.sales_service.list_invoices(search=sales_no, status="همه")
            invoice_row = next((candidate for candidate in candidates
                                if to_standard_digits(str(candidate.get("document_no") or "")).strip() == normalized_no), None)
            if invoice_row is None:
                # Fallback to an exact in-memory match in the active invoice register.
                candidates = self.sales_service.list_invoices(status="همه")
                invoice_row = next((candidate for candidate in candidates
                                    if to_standard_digits(str(candidate.get("document_no") or "")).strip() == normalized_no), None)
            if invoice_row is None:
                messagebox.showwarning(
                    "فاکتور فروش مرتبط",
                    "فاکتور فروش شماره {} در دفتر فروش پیدا نشد.".format(to_persian_digits(sales_no)),
                    parent=self.parent,
                )
                return False
            invoice = self.sales_service.get_invoice(invoice_row["id"])
            if not invoice:
                messagebox.showwarning("فاکتور فروش مرتبط", "اطلاعات فاکتور فروش در دسترس نیست.", parent=self.parent)
                return False
            try:
                top = self.parent.winfo_toplevel()
                resolver = getattr(top, "_rasme_user_display_name_resolver", None)
            except Exception:
                top, resolver = None, None
            approval = get_current_digital_approval(top, "sales_invoice", invoice) if top is not None else None
            financial_setup_service = getattr(self, "financial_setup_service", None)
            vat_enabled_getter = getattr(financial_setup_service, "get_vat_enabled", None)
            vat_enabled = bool(vat_enabled_getter()) if callable(vat_enabled_getter) else True
            if vat_enabled:
                html_content = build_sales_invoice_html(
                    invoice, self.theme_name, resolver, approval, show_owner_source=True)
            else:
                html_content = build_sales_invoice_html(
                    invoice, self.theme_name, resolver, approval, show_vat=False, show_owner_source=True)
            filename = "sales_invoice_from_inventory_{}.html".format(re.sub(r"[^A-Za-z0-9_-]", "", str(invoice_row["id"]))[:32])
            self._open_html_report(filename, html_content, parent=self.parent)
            return True
        except Exception as exc:
            messagebox.showerror(
                "نمایش فاکتور فروش",
                "باز کردن فاکتور فروش مرتبط انجام نشد.\n{}".format(exc),
                parent=self.parent,
            )
            return False

    def _open_html_report(self, filename, html_content, parent=None):
        path = Path(tempfile.gettempdir()) / "RasmeKasebi" / "print" / filename
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(html_content, encoding="utf-8")
        except OSError as exc:
            messagebox.showerror(
                "ساخت گزارش چاپی",
                "ذخیره پرونده گزارش ممکن نشد. مسیر موقت و فضای دیسک را بررسی کنید.\n{}".format(exc),
                parent=parent or self.parent,
            )
            return None
        try:
            opened = open_local_html_file(path)
        except (OSError, ValueError) as exc:
            messagebox.showerror(
                "باز کردن گزارش چاپی",
                "گزارش ساخته شد، اما باز کردن پرونده محلی ناموفق بود.\nمسیر: {}\nجزئیات: {}".format(path, exc),
                parent=parent or self.parent,
            )
            return str(path)
        return str(path)

    def _save_excel_table(self, path, sheet_title, headers, data_rows, parent=None):
        try:
            write_xlsx(
                path, sheet_title, headers, data_rows, self.colors, footer_text=FOOTER_EXCEL_TEXT,
            )
            # Re-open the archive once before reporting success. A truncated or
            # invalid ZIP must never be presented as a completed Excel export.
            with zipfile.ZipFile(path, "r") as workbook:
                bad_member = workbook.testzip()
                if bad_member:
                    raise ValueError("ساختار فایل صفحه‌گسترده ناقص است: {}".format(bad_member))
                required = {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"}
                if not required.issubset(set(workbook.namelist())):
                    raise ValueError("ساختار استاندارد فایل صفحه‌گسترده کامل نیست.")
            return True
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            messagebox.showerror(
                "خطا در خروجی اکسل",
                "ذخیره فایل صفحه‌گسترده انجام نشد. فضای دیسک و دسترسی پوشه را بررسی کنید.\n{}".format(exc),
                parent=parent or self.parent,
            )
            return False

    def print_source_history(self, row, history):
        html_content = build_inventory_history_html(
            row, history, self.theme_name, current_user_name=self.current_user_name,
            current_user_id=self.actor_user_id, user_display_name_resolver=self.user_display_name_resolver,
        )
        # Use an ASCII local filename to avoid legacy browser/Windows URI
        # encoding problems; Persian content stays inside the HTML document.
        import uuid
        safe_name = uuid.uuid4().hex[:10]
        return self._open_html_report("inventory_source_history_{}.html".format(safe_name), html_content)

    def export_history_excel(self, row, history):
        path = filedialog.asksaveasfilename(parent=self.parent, title="ذخیره کارت گردش موجودی در اکسل",
                                            defaultextension=".xlsx", filetypes=(("فایل صفحه‌گسترده", "*.xlsx"),),
                                            initialfile="کارت_گردش_موجودی" + ".xlsx")
        if not path:
            return
        values = []
        for item in history:
            try:
                details = __import__("json").loads(item.get("details_json") or "{}")
            except Exception:
                details = {}
            reference = _inventory_history_document_number_from_history(item, details)
            description = _inventory_history_operation_description(item, details)
            event_display = normalize_persian_display(str(item.get("event_type") or "").strip())
            values.append((
                to_persian_digits(reference), event_display,
                _quantity_text(item.get("quantity_delta", 0), row.get("base_unit_name", "")),
                item.get("warehouse_name", ""), description, item.get("stock_state", ""),
                self._actor_display_name(item.get("actor_user_id"), details),
                _jalali_stamp(item.get("occurred_at", "")),
            ))
        export_title = "گردش موجودی خرید" if row.get("source_type") == "خرید" else "گردش کالای امانی"
        if self._save_excel_table(path, export_title,
            ("شماره فاکتور", "نوع گردش", "تغییر مقدار", "انبار", "توضیحات", "وضعیت", "کاربر", "زمان"), values):
            messagebox.showinfo("خروجی اکسل", "گزارش گردش کالا ذخیره شد.\n{}".format(path), parent=self.parent)

    def show_documents(self):
        documents = self.service.list_documents(limit=500)
        top = tk.Toplevel(self.parent)
        top.title("فهرست اسناد گردش انبار")
        top.geometry("1120x650")
        fit_toplevel_to_screen(top, 1120, 650, min_width=780, min_height=420)
        top.configure(bg=self.colors["background"])
        filterbar = tk.Frame(top, bg=self.colors["background"])
        filterbar.pack(fill="x", padx=10, pady=8)
        tk.Label(filterbar, text="نوع سند", font=(self.font_family, 8, "bold"), bg=self.colors["background"], fg=self.colors["text"]).pack(side="right", padx=4)
        type_var = tk.StringVar(value="همه اسناد")
        type_combo = ttk.Combobox(filterbar, textvariable=type_var, state="readonly", justify="right",
                                  values=("همه اسناد", "حواله خروج", "ثبت ورود کالا", "انتقال به قرنطینه", "ثبت ضایعات", "انتقال", "تعدیل", "انبارگردانی", "ورود از خرید", "برگشت به فروشنده"),
                                  font=(self.font_family, 8), width=22)
        type_combo.pack(side="right", padx=4)
        tk.Label(filterbar, text="نوع موجودی", font=(self.font_family, 8, "bold"),
                 bg=self.colors["background"], fg=self.colors["text"]).pack(side="right", padx=(10, 3))
        document_source_var = tk.StringVar(value="همه موجودی‌ها")
        document_source_combo = ttk.Combobox(
            filterbar, textvariable=document_source_var, state="readonly", justify="right",
            values=("همه موجودی‌ها", "فقط کالای امانی", "فقط کالای خریداری‌شده فروشگاه"),
            font=(self.font_family, 8), width=24,
        )
        document_source_combo.pack(side="right", padx=4)
        detail_filterbar = tk.Frame(top, bg=self.colors["background"])
        detail_filterbar.pack(fill="x", padx=10, pady=(0, 5))
        from_var, to_var, search_var = tk.StringVar(master=top), tk.StringVar(master=top), tk.StringVar(master=top)
        tk.Label(detail_filterbar, text="از تاریخ شمسی", font=(self.font_family, 8, "bold"),
                 bg=self.colors["background"], fg=self.colors["text"]).pack(side="right", padx=(4, 2))
        build_jalali_date_input(detail_filterbar, from_var, self.font_family, self.theme_name,
                                width=10, clearable=True).pack(side="right", padx=2)
        tk.Label(detail_filterbar, text="تا تاریخ شمسی", font=(self.font_family, 8, "bold"),
                 bg=self.colors["background"], fg=self.colors["text"]).pack(side="right", padx=(8, 2))
        build_jalali_date_input(detail_filterbar, to_var, self.font_family, self.theme_name,
                                width=10, clearable=True).pack(side="right", padx=2)
        tk.Label(detail_filterbar, text="جست‌وجو در عنوان، شماره، کالا و شرح",
                 font=(self.font_family, 8, "bold"), bg=self.colors["background"],
                 fg=self.colors["text"]).pack(side="right", padx=(10, 3))
        search_entry = ttk.Entry(detail_filterbar, textvariable=search_var, justify="right",
                                 font=(self.font_family, 9), width=28)
        bind_persian_input(search_entry, convert_digits=True, live=True)
        search_entry.pack(side="right", fill="x", expand=True, padx=3, ipady=2)
        toolbar = tk.Frame(top, bg=self.colors["background"])
        toolbar.pack(fill="x", padx=10, pady=(0, 5))
        tree_host = tk.Frame(top, bg=self.colors["background"])
        tree_host.pack(fill="both", expand=True, padx=10, pady=6)
        columns = ("reason", "quantity", "state", "warehouse", "party", "source_doc", "source_type", "product", "date", "type", "number", "attachments")
        style, _ = configure_kodkhoda_treeview(top, self.font_family, self.theme_name, "InventoryDocuments")
        tree = ttk.Treeview(tree_host, columns=columns, show="headings", style=style)
        headers = {"reason": "شرح سند", "quantity": "مقدار تغییر", "state": "وضعیت", "warehouse": "انبار",
                   "party": "مالک / تأمین‌کننده", "source_doc": "رسید / فاکتور خرید", "source_type": "نوع منشأ",
                   "product": "کالا", "date": "تاریخ", "type": "نوع سند", "number": "شماره سند", "attachments": "مدارک مستند"}
        for col in columns:
            tree.heading(col, text=headers[col], anchor="e")
            tree.column(col, width=145 if col in ("reason", "product", "party") else (130 if col == "source_doc" else 105),
                        anchor="e", stretch=(col in ("reason", "product", "party")))
        configure_kodkhoda_tree_rows(tree, self.theme_name)
        ys = ttk.Scrollbar(tree_host, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=ys.set)
        tree.pack(side="left", fill="both", expand=True)
        ys.pack(side="right", fill="y")
        document_rows = []
        def filtered_documents(show_errors=False):
            selected_type = type_var.get()
            selected_source = {"فقط کالای امانی": "امانی",
                               "فقط کالای خریداری‌شده فروشگاه": "خرید"}.get(document_source_var.get(), "")
            try:
                return filter_inventory_documents_advanced(
                    documents,
                    document_type=None if selected_type == "همه اسناد" else selected_type,
                    source_type=selected_source or None, from_date=from_var.get(),
                    to_date=to_var.get(), search=search_var.get(),
                )
            except ValueError as exc:
                if show_errors:
                    messagebox.showwarning("بررسی فیلترها", str(exc), parent=top)
                return None
        def fill_rows(show_errors=False):
            visible_documents = filtered_documents(show_errors=show_errors)
            if visible_documents is None:
                return False
            for item in tree.get_children(""):
                tree.delete(item)
            document_rows[:] = []
            attachment_service = getattr(self.parent.winfo_toplevel(), "_rasme_attachment_service", None)
            attachment_counts = attachment_counts_for_rows(attachment_service, "inventory_document", visible_documents)
            for document in visible_documents:
                for line in document.get("lines", ()):
                    row_iid = str(len(document_rows))
                    document_rows.append((document, line))
                    source_type = line.get("source_type", "امانی")
                    source_doc = line.get("source_document_no") if source_type == "خرید" else line.get("consignment_no", "")
                    party_label = line.get("supplier_name", "") if source_type == "خرید" else line.get("owner_name", "")
                    values = (document.get("reason", ""),
                              _quantity_text(line.get("variance_quantity", 0), line.get("base_unit_name", "")),
                              line.get("stock_state", ""), line.get("warehouse_name", ""), party_label,
                              to_persian_digits(source_doc or ""), source_type, line.get("product_name", ""),
                              _jalali_stamp(document.get("document_date", "")),
                              document.get("document_type", ""), to_persian_digits(document.get("document_no", "")),
                              attachment_indicator(attachment_counts.get(str(document.get("id")), 0)))
                    insert_kodkhoda_row(tree, "", "end", iid=row_iid, values=values)
            return True
        def apply_document_filters():
            return fill_rows(show_errors=True)
        def attach_selected_document():
            selection = tree.selection()
            if not selection:
                messagebox.showinfo("فایل‌های ضمیمه", "ابتدا یک سند انبار را انتخاب کنید.", parent=top)
                return
            try:
                document, _line = document_rows[int(selection[0])]
            except (ValueError, IndexError):
                messagebox.showerror("فایل‌های ضمیمه", "سند انتخاب‌شده در فهرست پیدا نشد.", parent=top)
                return
            service = getattr(self.parent.winfo_toplevel(), "_rasme_attachment_service", None)
            return open_attachment_manager(
                top, service, "inventory_document", str(document.get("id") or ""),
                self.actor_user_id, self.font_family, self.theme_name,
                to_persian_digits(document.get("document_no", "")), on_change=fill_rows,
            )
        def print_filtered():
            docs = filtered_documents(show_errors=True)
            if docs is None:
                return
            selected_source = {"فقط کالای امانی": "امانی",
                               "فقط کالای خریداری‌شده فروشگاه": "خرید"}.get(document_source_var.get())
            attachment_service = getattr(self.parent.winfo_toplevel(), "_rasme_attachment_service", None)
            attachment_counts = attachment_counts_for_rows(attachment_service, "inventory_document", docs)
            rendered = build_inventory_documents_html(
                docs, self.theme_name, source_type=selected_source,
                prepared_by=self.current_user_name, attachment_counts=attachment_counts,
                user_display_name_resolver=getattr(self.parent.winfo_toplevel(), "_rasme_user_display_name_resolver", None),
            )
            self._open_html_report("inventory_documents.html", rendered, parent=top)
        def export_filtered():
            docs = filtered_documents(show_errors=True)
            if docs is None:
                return
            report_prepared_at = _jalali_now_stamp()
            resolver = getattr(self.parent.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
            rows = [(report_prepared_at,) + row for row in _flatten_inventory_documents(
                docs, user_display_name_resolver=resolver)]
            path = filedialog.asksaveasfilename(parent=top, title="ذخیره اسناد گردش در اکسل",
                                                defaultextension=".xlsx", filetypes=(("فایل صفحه‌گسترده", "*.xlsx"),),
                                                initialfile="اسناد_گردش_انبار" + ".xlsx")
            if not path:
                return
            if self._save_excel_table(path, "اسناد انبار",
                ("تاریخ تهیه گزارش شمسی", "شماره سند", "نوع سند", "تاریخ سند شمسی", "نوع منشأ", "کالا", "مالک / تأمین‌کننده", "رسید / فاکتور خرید", "علامت بار", "انبار", "وضعیت", "مقدار تغییر", "شرح", "مدارک مستند", "ثبت‌کننده", "تاریخ و ساعت ثبت"), rows, parent=top):
                messagebox.showinfo("خروجی اکسل", "اسناد گردش ذخیره شدند.\n{}".format(path), parent=top)
        def clear_document_filters():
            type_var.set("همه اسناد")
            document_source_var.set("همه موجودی‌ها")
            from_var.set("")
            to_var.set("")
            search_var.set("")
            fill_rows()
        self._button(toolbar, "اعمال فیلترها", apply_document_filters).pack(side="right", padx=2)
        self._button(toolbar, "پاک کردن فیلترها", clear_document_filters).pack(side="right", padx=2)
        self._button(toolbar, "فایل‌های ضمیمه سند", attach_selected_document).pack(side="right", padx=2)
        self._button(toolbar, "چاپ / ذخیره PDF", print_filtered).pack(side="right", padx=2)
        self._button(toolbar, "Excel", export_filtered).pack(side="right", padx=2)
        type_combo.bind("<<ComboboxSelected>>", lambda _e: fill_rows())
        document_source_combo.bind("<<ComboboxSelected>>", lambda _e: fill_rows())
        search_var.trace_add("write", lambda *_args: fill_rows())
        from_var.trace_add("write", lambda *_args: fill_rows() if not from_var.get() else None)
        to_var.trace_add("write", lambda *_args: fill_rows() if not to_var.get() else None)
        search_entry.bind("<Return>", lambda _event: fill_rows())
        fill_rows()

    def _report_rows(self, source_type=None):
        search, warehouse_id, _current_source, party_id = self._active_filter_values(source_type_override="" if source_type is None else source_type)
        rows = self.service.list_balances(
            search=search, warehouse_id=warehouse_id, source_type=source_type or "",
            party_id=party_id, include_zero=False,
        )
        return self._sort_inventory_rows_newest_first(rows)

    def print_report(self, source_type=None):
        source_type = self._selected_source_type() if source_type is None else source_type
        rows = self._report_rows(source_type)
        if source_type == "امانی":
            title = "گزارش موجودی کالای امانی"
        elif source_type == "خرید":
            title = "گزارش موجودی کالای خریداری‌شده فروشگاه"
        else:
            title = "گزارش تجمیعی موجودی امانی و خرید فروشگاه"
        rendered = build_inventory_report_html(
            rows, self.theme_name, title=title,
            subtitle="تاریخ تهیه گزارش: {} | تعداد ردیف: {}".format(
                _jalali_now_stamp(), to_persian_digits(len(rows)),
            ),
            source_type=source_type or None, unit_lookup=getattr(self, "_unit_lookup", {}),
            prepared_by=self.current_user_name,
            user_display_name_resolver=getattr(self.parent.winfo_toplevel(), "_rasme_user_display_name_resolver", None),
        )
        safe_suffix = "consigned" if source_type == "امانی" else ("purchased" if source_type == "خرید" else "all")
        return self._open_html_report("inventory_report_{}.html".format(safe_suffix), rendered, parent=self.parent)

    def export_excel(self, source_type=None):
        source_type = self._selected_source_type() if source_type is None else source_type
        rows_for_export = self._report_rows(source_type)
        if source_type == "امانی":
            initial = "گزارش_موجودی_امانی"
            title = "موجودی کالای امانی"
        elif source_type == "خرید":
            initial = "گزارش_موجودی_خرید_فروشگاه"
            title = "موجودی کالای خریداری‌شده"
        else:
            initial = "گزارش_موجودی_تجمیعی"
            title = "موجودی انبار"
        path = filedialog.asksaveasfilename(parent=self.parent, title="ذخیره گزارش موجودی در اکسل",
                                            defaultextension=".xlsx", filetypes=(("فایل صفحه‌گسترده", "*.xlsx"),),
                                            initialfile=initial + ".xlsx")
        if not path:
            return
        values = []
        report_prepared_at = _jalali_now_stamp()
        for row in rows_for_export:
            party_label = row.get("supplier_name", "") if row.get("source_type") == "خرید" else row.get("owner_name", "")
            source_number = row.get("source_document_no") or row.get("consignment_no", "")
            display_values = _inventory_display_values(row, getattr(self, "_unit_lookup", {}))
            resolver = getattr(self.parent.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
            actor_name, registered_at = record_audit_display(row, resolver)
            values.append((report_prepared_at,) + tuple(
                display_values[key] for key in self.inventory_display_order
            ) + (actor_name, registered_at))
        headers = ("تاریخ تهیه گزارش", "کد کالا", "سند ورود", "مالک / تأمین‌کننده", "منشأ",
                   "نام کالا", "واحد پایه", "علامت بار", "درجه", "انبار", "موجودی اولیه (تحویلی)",
                   "قابل‌برداشت (واحد پایه)", "قابل‌برداشت (کیلوگرم)", "مانده ضایعات / قرنطینه", "وضعیت",
                   "ثبت‌کننده", "زمان ثبت")
        if self._save_excel_table(path, title, headers, values):
            messagebox.showinfo("خروجی اکسل", "گزارش موجودی با موفقیت ذخیره شد.\n{}".format(path), parent=self.parent)

    def dispose(self):
        """Cancel a pending inventory search to avoid stale DB work on page exit."""
        job = getattr(self, "_search_refresh_job", None)
        self._search_refresh_job = None
        if job is not None:
            try:
                self.parent.after_cancel(job)
            except tk.TclError:
                pass
