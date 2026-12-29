"""HTML rendering for consignment-return documents and owner report appendices."""
import base64
import html
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

from rasme_shared_core.financial_setup import format_decimal_persian
from rasme_shared_core.persian_text import to_persian_digits, to_standard_digits, rtl_quantity_text
from rasme_shared_core.sales import format_cargo_mark_display
from rasme_shared_core.print_footer import FOOTER_CSS, footer_html
from rasme_kasebi_persian.ui.brand_assets import get_brand_asset_paths
from rasme_kasebi_persian.ui.kodkhoda_layout import theme_colors
from rasme_kasebi_persian.ui.report_layout import metadata_grid_html, report_layout_css, record_audit_fields


def _e(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def _digits(value):
    return to_persian_digits(value if value not in (None, "") else "")


def _weight_decimal(value):
    """Parse Persian/Latin decimal weights, normalizing the Persian separator."""
    raw = to_standard_digits(str(value or "")).strip().replace("٫", ".").replace(",", "")
    if not raw:
        return None
    try:
        return Decimal(raw)
    except (InvalidOperation, ValueError, TypeError):
        return None


def _weight_text(value):
    parsed = _weight_decimal(value)
    if parsed is None:
        return "—"
    rounded = parsed.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    return rtl_quantity_text(format_decimal_persian(rounded), "کیلوگرم")


def _data_uri(path):
    try:
        path = Path(path)
        suffix = path.suffix.lower()
        mime = "image/jpeg" if suffix in (".jpg", ".jpeg") else "image/png"
        return "data:{};base64,{}".format(mime, base64.b64encode(path.read_bytes()).decode("ascii"))
    except (OSError, TypeError, ValueError):
        return ""


def _font_data():
    from rasme_kasebi_persian.ui.font_asset import resolve_vazirmatn_font_path
    path = resolve_vazirmatn_font_path()
    try:
        return base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError:
        return ""


def _header_images(theme_name):
    assets = get_brand_asset_paths(theme_name)
    product = assets["rasme_header_theme"]
    return _data_uri(assets["company_header_theme"]), _data_uri(product)


def _total_weight(lines):
    values = [_weight_decimal(line.get("net_weight_kg")) for line in (lines or ())]
    present = [value for value in values if value is not None]
    if not present:
        return "ثبت نشده"
    total = sum(present, Decimal("0")).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    return rtl_quantity_text(format_decimal_persian(total), "کیلوگرم")


def render_consignment_return_html(document, theme_name="ذغالی و طلایی", user_display_name_resolver=None):
    """Render a receipt-style, bordered RTL A4 consignment-return document."""
    palette = theme_colors(theme_name)
    company_uri, product_uri = _header_images(theme_name)
    css = report_layout_css(palette, _font_data(), orientation="portrait") + FOOTER_CSS + r"""
    .return-title{margin:8px 0;text-align:center;color:var(--return-navy,#17324d);font-size:12pt}
    .return-section{margin-top:8px;border:1px solid #cbd5e1;border-radius:3px;padding:0 6px 7px;page-break-inside:avoid}
    .return-section h2{margin:0 -6px 6px;padding:5px 8px;background:#edf2f8;border-bottom:1px solid #cbd5e1;font-size:9pt}
    .return-total{margin:8px 0 0;padding:8px 10px;border:1px solid #cbd5e1;border-radius:3px;background:#f4f7fa;
      font-weight:bold;direction:rtl;text-align:right;page-break-inside:avoid}
    .return-note{margin-top:8px;border:1px solid #cbd5e1;border-radius:3px;padding:8px 10px;white-space:pre-wrap;line-height:1.7}
    .return-signatures{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin-top:30px;page-break-inside:avoid}
    .return-signature{padding-top:8px;border-top:1px dotted #64748b;text-align:center;min-height:30px}
    .brandbar img{max-width:84px;max-height:56px;object-fit:contain}
    @media print{.return-section,.return-total,.return-note,.return-signatures{break-inside:avoid;page-break-inside:avoid}}
    """
    header = (
        '<header class="brandbar" lang="fa" dir="ltr">'
        '<img src="{}" alt="ALMAS GROUP">'
        '<div class="title" lang="fa" dir="rtl">سند عودت بار به صاحب محموله</div>'
        '<img src="{}" alt="Rasme Kasebi"></header>'
    ).format(company_uri, product_uri)
    meta_fields = (
        ("شماره سند عودت", _digits(document.get("document_no", "")), "document-number"),
        ("تاریخ عودت", _digits(document.get("jalali_date", ""))),
        ("ساعت ثبت", _digits(document.get("return_time", ""))),
        ("وضعیت سند", document.get("status", ""), "status-field"),
    ) + record_audit_fields(document, user_display_name_resolver)
    party_fields = (
        ("صاحب محموله", document.get("owner_name_snapshot", "")),
        ("شماره محموله اصلی", _digits(document.get("consignment_document_no", ""))),
    )
    headings = ("ردیف", "کالا", "علامت بار", "مقدار عودت", "وزن کل عودت (کیلوگرم)", "بسته‌بندی", "علت عودت")
    rows = []
    for index, line in enumerate(document.get("lines", []) or [], 1):
        cells = (
            _digits(index),
            line.get("product_name_snapshot", ""),
            format_cargo_mark_display(line.get("cargo_mark_snapshot", "")),
            rtl_quantity_text(_digits(line.get("returned_delivery_quantity", "")),
                              line.get("delivery_unit_name_snapshot", "")),
            _weight_text(line.get("net_weight_kg")),
            "{} × {}".format(line.get("package_type_snapshot", ""), _digits(line.get("package_count", ""))),
            line.get("reason", ""),
        )
        rows.append("<tr>{}</tr>".format("".join("<td>{}</td>".format(_e(value)) for value in cells)))
    if not rows:
        rows.append('<tr><td colspan="7" class="empty">اطلاعاتی برای نمایش وجود ندارد</td></tr>')
    table = (
        '<section class="return-section"><h2>جزئیات اقلام عودت‌شده</h2>'
        '<table><thead><tr>{}</tr></thead><tbody>{}</tbody></table></section>'
    ).format("".join("<th>{}</th>".format(_e(value)) for value in headings), "".join(rows))
    total = '<div class="return-total">جمع وزن کل بار عودت‌شده: <strong>{}</strong></div>'.format(
        _e(_total_weight(document.get("lines", [])))
    )
    notes = str(document.get("notes") or "").strip()
    note_html = ('<div class="return-note"><strong>توضیحات:</strong> {}</div>'.format(_e(notes)) if notes else "")
    signatures = (
        '<div class="return-signatures">'
        '<div class="return-signature">امضای تحویل‌دهنده</div>'
        '<div class="return-signature">امضای تحویل‌گیرنده</div></div>'
    )
    return (
        '<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8">'
        '<title>سند عودت بار به صاحب محموله</title><style>{}</style></head><body>'
        '<main class="print-document">{}{}{}{}{}{}{} </main>{}</body></html>'
    ).format(css, header, metadata_grid_html(meta_fields), metadata_grid_html(party_fields),
             table, total, note_html, signatures, footer_html("report-footer"))


def render_return_report_section(returned_documents, owner_safe=False):
    """Render a return-history appendix, with an allow-list for owner-facing reports.

    Return reasons are free text and may accidentally include a customer's identity.
    The owner-facing variant therefore uses a controlled document status instead of
    any free-text reason or note, and contains only consignment/item/quantity data.
    """
    rows = []
    owner_statuses = {"پیش‌نویس", "ثبت‌شده", "ثبت شده", "تأییدشده", "تاییدشده", "نهایی", "لغوشده", "لغو شده"}
    for document in returned_documents or []:
        for line in document.get("lines", []):
            weight = line.get("net_weight_kg") or ""
            weight_text = _weight_text(weight) if weight else "—"
            product = line.get("product_name_snapshot", "") or "—"
            cargo_mark = format_cargo_mark_display(line.get("cargo_mark_snapshot", ""))
            if cargo_mark and cargo_mark != "—":
                product = "{} / علامت بار: {}".format(product, cargo_mark)
            if owner_safe:
                status = str(document.get("status") or "ثبت‌شده").strip()
                if status not in owner_statuses:
                    status = "ثبت‌شده"
                cells = (
                    _digits(document.get("document_no", "")),
                    _digits(document.get("consignment_document_no", "") or "—"),
                    _digits(document.get("jalali_date", "") + " " + document.get("return_time", "")),
                    product,
                    rtl_quantity_text(_digits(line.get("returned_delivery_quantity", "")),
                                      line.get("delivery_unit_name_snapshot", "")),
                    weight_text,
                    "{} × {}".format(line.get("package_type_snapshot", ""), _digits(line.get("package_count", ""))),
                    status,
                )
            else:
                cells = (
                    _digits(document.get("document_no", "")),
                    _digits(document.get("jalali_date", "") + " " + document.get("return_time", "")),
                    product,
                    rtl_quantity_text(_digits(line.get("returned_delivery_quantity", "")),
                                      line.get("delivery_unit_name_snapshot", "")),
                    weight_text,
                    "{} × {}".format(line.get("package_type_snapshot", ""), _digits(line.get("package_count", ""))),
                    line.get("reason", ""),
                )
            rows.append("<tr>{}</tr>".format("".join("<td>{}</td>".format(_e(value)) for value in cells)))
    if not rows:
        return ""
    if owner_safe:
        heading = "<h2>{}</h2>".format(_e("عودت‌های ثبت‌شده به صاحب بار"))
        headings = ("سند عودت", "محموله / بارنامه", "تاریخ و ساعت", "شرح کالا", "مقدار برگشتی",
                    "وزن کل عودت (کیلوگرم)", "نوع و تعداد بسته", "وضعیت")
    else:
        heading = "<h2>{}</h2>".format(_e("عودت‌های ثبت‌شده به صاحب بار"))
        headings = ("سند", "تاریخ و ساعت", "کالا", "مقدار", "وزن کل عودت (کیلوگرم)", "بسته‌بندی", "علت")
    table_head = "<table><thead><tr>" + "".join(
        "<th>{}</th>".format(_e(value)) for value in headings
    ) + "</tr></thead><tbody>"
    return heading + table_head + "".join(rows) + "</tbody></table>"

