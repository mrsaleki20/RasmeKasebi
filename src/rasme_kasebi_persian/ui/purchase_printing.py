"""چاپ و خروجی گزارش‌های خرید با هویت بصری و استانداردهای رسم کاسبی."""
import base64
import html
from pathlib import Path
from decimal import Decimal

from rasme_kasebi_persian.ui.brand_assets import get_brand_asset_paths
from rasme_kasebi_persian.ui.kodkhoda_layout import theme_colors
from rasme_shared_core.financial_setup import CURRENCY_TITLES, format_decimal_persian
from rasme_shared_core.persian_text import rtl_quantity_text, rtl_money_text
from rasme_shared_core.sales import format_cargo_mark_display, format_public_cargo_mark_display

from rasme_shared_core.print_footer import FOOTER_TEXT, FOOTER_EXCEL_TEXT, FOOTER_CSS, footer_html
from rasme_kasebi_persian.ui.language_style import translate_caption
from rasme_kasebi_persian.ui.report_layout import (
    metadata_grid_html, subtitle_to_metadata_fields, report_layout_css,
    record_audit_fields, record_audit_display,
)


def _safe(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def _caption_safe(value):
    """Escape a static UI/report caption after applying the selected language."""
    return _safe(translate_caption(value))


def _digits(value):
    from rasme_kasebi_persian.core.jalali import to_persian_digits
    return to_persian_digits(str(value if value is not None else ""))


def amount_text(value, currency):
    try:
        return rtl_money_text(format_decimal_persian(int(value or 0)), CURRENCY_TITLES.get(currency, ""))
    except Exception:
        return rtl_money_text(_digits(value), CURRENCY_TITLES.get(currency, ""))


def _quantity_text(value):
    try:
        return format_decimal_persian(Decimal(str(value if value is not None else "0")))
    except Exception:
        return _digits(value)




def _number_then_unit(value, unit):
    return rtl_quantity_text(_quantity_text(value), unit)

def _price_per_weight_text(value, currency, unit):
    unit = str(unit or "واحد وزن").strip()
    return "{} / هر {}".format(amount_text(value, currency), unit)

def _data_uri(path):
    try:
        suffix = Path(path).suffix.lower()
        media = "image/png" if suffix == ".png" else "image/jpeg"
        return "data:{};base64,{}".format(media, base64.b64encode(Path(path).read_bytes()).decode("ascii"))
    except (OSError, TypeError, ValueError):
        return ""


def _header_images(theme_name):
    assets = get_brand_asset_paths(theme_name)
    product = assets["rasme_header_theme"]
    return _data_uri(assets["company_header_theme"]), _data_uri(product)


def _summary_field(label, value, class_name=""):
    return '<div class="field {}"><span class="label">{}</span><strong>{}</strong></div>'.format(
        _safe(class_name), _caption_safe(label), _safe(value if value not in (None, "") else "—")
    )


def _base_html(title, subtitle, headers, rows, theme_name, landscape=True, totals=None,
               summary_fields=None, document_type=""):
    palette = theme_colors(theme_name)
    company, product = _header_images(theme_name)
    column_count = max(1, len(headers))
    row_html = []
    for row in rows:
        row_html.append("<tr>{}</tr>".format("".join("<td>{}</td>".format(_safe(value)) for value in row)))
    if not row_html:
        row_html = ['<tr><td colspan="{}" class="empty">{}</td></tr>'.format(column_count, _caption_safe("اطلاعاتی برای نمایش وجود ندارد"))]
    total_html = ""
    if totals:
        total_html = '<section class="totals">{}</section>'.format("".join(
            '<div class="total-row"><span>{}</span><strong>{}</strong></div>'.format(_caption_safe(k), _safe(v))
            for k, v in totals
        ))
    orientation = "landscape" if landscape else "portrait"
    css = """
    @page { size:A4 ORIENTATION; margin:12mm 10mm 16mm; }
    @font-face {font-family:Vazirmatn;src:url(data:font/ttf;base64,%%FONT%%) format('truetype');font-weight:100 900}
    *{box-sizing:border-box}body{margin:0;color:%%TEXT%%;font-family:Vazirmatn,Tahoma,sans-serif;direction:rtl;font-size:9pt;-webkit-print-color-adjust:exact;print-color-adjust:exact}
    .header{display:grid;grid-template-columns:112px 1fr 112px;align-items:center;direction:ltr;border:1px solid %%BORDER%%;border-bottom:4px solid %%ACCENT%%;padding:7px 10px;min-height:76px;border-radius:4px}
    .header img{max-width:102px;max-height:62px;object-fit:contain}.header h1{direction:rtl;text-align:center;font-size:16pt;color:%%NAVY%%;margin:0}
    .subtitle{text-align:right;color:%%MUTED%%;padding:8px 2px 5px;font-size:8.5pt;line-height:1.8}
    .document-line{display:block;margin:7px 0;width:100%}
    .summary-line{width:100%;min-width:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(125px,1fr));
      border:1px solid %%BORDER%%;border-radius:4px;overflow:hidden;direction:rtl}
    .summary-line .field{min-width:0;border-left:1px solid %%BORDER%%;padding:6px 8px;overflow-wrap:anywhere;min-height:48px}
    .summary-line .label{display:block;direction:rtl;unicode-bidi:isolate;text-align:right;color:%%MUTED%%;font-size:8pt;margin-bottom:3px}
    .summary-line strong{display:block;font-size:9pt;font-weight:bold}
    .summary-line .document-number strong{color:%%ACCENT%%;font-size:10pt}
    .summary-line .status-field strong{color:%%ACCENT%%}
    table{width:100%;border-collapse:collapse;direction:rtl;font-size:8.2pt;table-layout:auto;margin-top:4px}
    th,td{border:1px solid %%GRID%%;padding:6px 5px;text-align:right;vertical-align:middle;line-height:1.5}
    th{background:%%SOFT%%;color:%%NAVY%%;font-weight:bold;white-space:nowrap}tbody tr:nth-child(even){background:%%ROW%%}
    .empty{text-align:center;color:%%MUTED%%;padding:20px}.totals{margin-top:9px;border:1px solid %%BORDER%%;padding:8px 12px;border-radius:4px;background:%%SURFACE%%;max-width:440px;margin-right:auto}
    .total-row{display:flex;justify-content:space-between;gap:20px;padding:3px 0;border-bottom:1px solid %%GRID%%}.total-row:last-child{border:0;font-size:10pt;color:%%NAVY%%}
    .note{margin-top:8px;border:1px solid %%BORDER%%;padding:8px;border-radius:4px;white-space:pre-wrap}
    .footer{position:fixed;bottom:-9mm;left:0;right:0;border-top:1px solid %%BORDER%%;padding:4px 0;text-align:center;color:%%MUTED%%;font-size:8pt;direction:ltr}
    @media screen{body{max-width:1100px;margin:18px auto;padding:16px;background:#fff;box-shadow:0 2px 16px #0002}.footer{position:static;margin-top:24px}}
    """.replace("ORIENTATION", orientation)
    values = {
        "%%TEXT%%": palette["text"], "%%BORDER%%": palette["border"],
        "%%ACCENT%%": palette["accent"], "%%NAVY%%": palette["navy"],
        "%%MUTED%%": palette["muted"], "%%GRID%%": palette["grid"],
        "%%SOFT%%": palette["accent_soft"], "%%ROW%%": palette["row_alt"],
        "%%SURFACE%%": palette["surface"],
    }
    for key, value in values.items():
        css = css.replace(key, value)
    css += FOOTER_CSS
    font_data = ""
    from rasme_kasebi_persian.ui.font_asset import resolve_vazirmatn_font_path
    font_path = resolve_vazirmatn_font_path()
    try:
        font_data = base64.b64encode(font_path.read_bytes()).decode("ascii")
    except OSError:
        pass
    css = css.replace("%%FONT%%", font_data)
    # The receipt is the canonical visual reference for all printed documents.
    # Shared rules override legacy per-screen differences in header, metadata
    # cards and table borders without changing any financial values.
    css += report_layout_css(palette, font_data, orientation=orientation)
    metadata_fields = summary_fields or tuple(
        (field[0], field[1], field[2] if len(field) > 2 else "filter-field")
        for field in subtitle_to_metadata_fields(subtitle)
    )
    summary_html = metadata_grid_html(metadata_fields, escape=_safe)
    return """<!doctype html><html lang="fa"><head><meta charset="utf-8"><meta http-equiv="X-UA-Compatible" content="IE=edge"><title>{}</title><style>{}</style></head>
    <body data-rasme-document-type="{}"><header class="header"><img src="{}" alt="ALMAS GROUP"><h1>{}</h1><img src="{}" alt="Rasme Kasebi"></header>
    {}<table><thead><tr>{}</tr></thead><tbody>{}</tbody></table>{}
    {}<script>window.addEventListener('load',function(){{setTimeout(function(){{window.print();}},350);}});</script></body></html>""".format(
        _caption_safe(title), css, _safe(document_type), company, _caption_safe(title), product, summary_html,
        "".join("<th>{}</th>".format(_caption_safe(h)) for h in headers), "".join(row_html), total_html,
        footer_html())


def _transport_costs_html(costs, currency):
    if not costs:
        return ""
    labels = {"to_depot": "مسیر اول: محل خرید تا باربری",
              "depot_to_warehouse": "مسیر دوم: باربری تا انبار"}
    rows = []
    route_order = {"to_depot": 0, "depot_to_warehouse": 1}
    for item in sorted(costs, key=lambda row: route_order.get(row.get("leg_code"), 99)):
        mode = item.get("calculation_mode", "مبلغ ثابت")
        input_value = "{}٪".format(_digits(item.get("input_value", "0"))) if mode == "درصد" else amount_text(item.get("total_amount", 0), currency)
        basis = amount_text(item.get("calculation_basis", 0), currency) if mode == "درصد" else "—"
        if item.get("bearer_mode") == "مشترک":
            if item.get("allocation_mode") == "مبلغ ثابت":
                split = "تأمین‌کننده: {} | فروشگاه: {}".format(
                    amount_text(item.get("supplier_share_amount", 0), currency),
                    amount_text(item.get("shop_share_amount", 0), currency))
            else:
                split = "تأمین‌کننده: {}٪ | فروشگاه: {}٪".format(
                    _digits(item.get("supplier_share_percent", "0")), _digits(item.get("shop_share_percent", "0")))
        else:
            split = item.get("bearer_mode", "فروشگاه")
        rows.append("<tr>{}</tr>".format("".join("<td>{}</td>".format(_safe(value)) for value in (
            translate_caption(labels.get(item.get("leg_code"), item.get("leg_code", ""))),
            translate_caption(mode), input_value, basis,
            amount_text(item.get("total_amount", 0), currency),
            translate_caption(item.get("actual_payer_type", "")),
            translate_caption(item.get("bearer_mode", "")), translate_caption(split), item.get("notes", "")))))
    headings = ("مسیر حمل", "روش محاسبه", "نرخ/مبلغ", "مبنای درصد", "هزینه کل", "پرداخت‌کننده واقعی",
                "مسئول نهایی هزینه", "تقسیم سهم", "توضیحات")
    template = ('<section class="note" style="margin-top:10px"><strong>{}</strong>'
                '<table><thead><tr>{}</tr></thead><tbody>{}</tbody></table></section>')
    return template.format(_caption_safe("هزینه‌های حمل دو مسیر"),
                           "".join("<th>{}</th>".format(_caption_safe(item)) for item in headings), "".join(rows))


def build_purchase_invoice_html(invoice, theme_name, user_display_name_resolver=None, show_vat=True):
    rows = []
    for index, line in enumerate(invoice.get("lines") or (), 1):
        price_unit_name = (
            line.get("purchase_weight_unit_name_snapshot")
            if line.get("price_basis_mode", "بسته‌بندی") == "وزن" else
            line.get("purchase_unit_name_snapshot", "")
        )
        price_display = _price_per_weight_text(
            line.get("unit_price_minor", 0), invoice.get("base_currency"),
            price_unit_name or "واحد وزن",
        )
        rows.append((
            _digits(index), line.get("product_code_snapshot", ""), line.get("product_name_snapshot", ""),
            format_public_cargo_mark_display(line.get("cargo_mark", "")),
            _number_then_unit(line.get("purchase_quantity", ""), line.get("purchase_unit_name_snapshot", "")),
            (_number_then_unit(line.get("purchase_weight_value_snapshot", line.get("base_quantity", "")),
                               line.get("purchase_weight_unit_name_snapshot") or line.get("base_unit_name_snapshot", ""))
             if (line.get("purchase_weight_value_snapshot") not in (None, "") or
                 (line.get("base_unit_dimension_snapshot") == "وزن" and line.get("base_quantity") not in (None, ""))) else "—"),
            price_display,
            amount_text(line.get("gross_minor", 0), invoice.get("base_currency")),
            amount_text(line.get("line_discount_minor", 0), invoice.get("base_currency")),
            amount_text(line.get("net_tax_basis_minor", 0), invoice.get("base_currency")),
            amount_text(line.get("vat_amount_minor", 0), invoice.get("base_currency")),
        ) if show_vat else (
            _digits(index), line.get("product_code_snapshot", ""), line.get("product_name_snapshot", ""),
            format_public_cargo_mark_display(line.get("cargo_mark", "")),
            _number_then_unit(line.get("purchase_quantity", ""), line.get("purchase_unit_name_snapshot", "")),
            (_number_then_unit(line.get("purchase_weight_value_snapshot", line.get("base_quantity", "")),
                               line.get("purchase_weight_unit_name_snapshot") or line.get("base_unit_name_snapshot", ""))
             if (line.get("purchase_weight_value_snapshot") not in (None, "") or
                 (line.get("base_unit_dimension_snapshot") == "وزن" and line.get("base_quantity") not in (None, ""))) else "—"),
            price_display, amount_text(line.get("gross_minor", 0), invoice.get("base_currency")),
            amount_text(line.get("line_discount_minor", 0), invoice.get("base_currency")),
        ))
    summary_fields = (
        ("شماره فاکتور", _digits(invoice.get("document_no")), "document-number"),
        ("تاریخ فاکتور", _digits(invoice.get("jalali_date")), ""),
        ("تأمین‌کننده", invoice.get("supplier_name_snapshot", ""), ""),
        ("انبار مقصد", invoice.get("warehouse_name_snapshot", ""), ""),
        ("وضعیت فاکتور", invoice.get("status", ""), "status-field"),
    ) + record_audit_fields(invoice, user_display_name_resolver)
    currency = invoice.get("base_currency")
    totals = (
        ("جمع ناخالص", amount_text(invoice.get("gross_minor"), currency)),
        ("تخفیف ردیف‌ها", amount_text(invoice.get("line_discount_minor"), currency)),
        ("تخفیف کل فاکتور", amount_text(invoice.get("document_discount_minor"), currency)),
        ("هزینه حمل", amount_text(invoice.get("freight_minor"), currency)),
    ) + (("مالیات بر ارزش افزوده", amount_text(invoice.get("vat_amount_minor"), currency)),) * bool(show_vat) + (
        ("مبلغ نهایی فاکتور", amount_text(invoice.get("final_amount_minor"), currency)),
    )
    columns = ("ردیف", "کد کالا", "شرح کالا", "علامت بار", "مقدار خرید", "وزن خریداری‌شده", "قیمت واحد", "مبلغ ناخالص ردیف", "تخفیف ردیف")
    if show_vat:
        columns += ("مبنای مالیات", "مالیات")
    html_doc = _base_html("فاکتور خرید", "", columns,
        rows, theme_name, landscape=True, totals=totals, summary_fields=summary_fields,
        document_type="purchase_invoice")
    transport_html = _transport_costs_html(invoice.get("transport_costs") or (), currency)
    if transport_html:
        html_doc = html_doc.replace("<footer class=", transport_html + "<footer class=")
    if invoice.get("notes"):
        note_html = '<div class="note"><strong>{}</strong> {}</div>'.format(_caption_safe("توضیحات:"), _safe(invoice["notes"]))
        html_doc = html_doc.replace("<footer class=", note_html + "<footer class=")
    return html_doc


def build_purchase_delivery_receipt_html(invoice, theme_name, user_display_name_resolver=None, show_vat=True):
    """Printable goods handover/receipt record based on a confirmed purchase invoice."""
    html_doc = build_purchase_invoice_html(invoice, theme_name, user_display_name_resolver, show_vat=show_vat)
    html_doc = html_doc.replace("فاکتور خرید", "رسید تحویل کالا")
    html_doc = html_doc.replace("شماره فاکتور", "شماره رسید تحویل")
    html_doc = html_doc.replace("تاریخ فاکتور", "تاریخ تحویل")
    html_doc = html_doc.replace(
        'data-rasme-document-type="purchase_invoice"',
        'data-rasme-document-type="purchase_delivery_receipt"',
    )
    return html_doc


def build_purchase_return_html(return_doc, theme_name, user_display_name_resolver=None, show_vat=True):
    rows = []
    for index, line in enumerate(return_doc.get("lines") or (), 1):
        row = (_digits(index), line.get("product_name_snapshot", ""),
               _number_then_unit(line.get("returned_quantity", ""), line.get("purchase_unit_name_snapshot", "")),
               (_number_then_unit(line.get("returned_weight_value_snapshot", line.get("base_quantity", "")),
                                  line.get("weight_unit_name_snapshot") or line.get("base_unit_name_snapshot", ""))
                if (line.get("returned_weight_value_snapshot") not in (None, "") or
                    (line.get("base_unit_dimension_snapshot") == "وزن" and line.get("base_quantity") not in (None, ""))) else "—"),
               amount_text(line.get("net_credit_minor"), return_doc.get("base_currency")))
        if show_vat:
            row += (amount_text(line.get("vat_credit_minor"), return_doc.get("base_currency")),)
        row += (amount_text(line.get("supplier_credit_minor"), return_doc.get("base_currency")),)
        rows.append(row)
    summary_fields = (
        ("شماره برگشت از خرید", _digits(return_doc.get("document_no")), "document-number"),
        ("تاریخ برگشت", _digits(return_doc.get("jalali_date")), ""),
        ("شماره فاکتور خرید اصلی", _digits(return_doc.get("purchase_document_no_snapshot")), ""),
        ("تأمین‌کننده", return_doc.get("supplier_name_snapshot", ""), ""),
        ("انبار", return_doc.get("warehouse_name_snapshot", ""), ""),
        ("وضعیت سند", return_doc.get("status", ""), "status-field"),
    ) + record_audit_fields(return_doc, user_display_name_resolver)
    currency = return_doc.get("base_currency")
    totals = [("مبلغ خالص برگشتی", amount_text(return_doc.get("net_credit_minor"), currency))]
    if show_vat:
        totals.append(("اصلاح مالیات", amount_text(return_doc.get("vat_credit_minor"), currency)))
    totals.append(("اعتبار تأمین‌کننده", amount_text(return_doc.get("supplier_credit_minor"), currency)))
    headers = ("ردیف", "کالا", "مقدار برگشتی با واحد خرید", "وزن برگشتی", "مبلغ خالص")
    if show_vat:
        headers += ("مالیات برگشتی",)
    headers += ("اعتبار تأمین‌کننده",)
    html_doc = _base_html("سند برگشت از خرید", "",
        headers,
        rows, theme_name, landscape=False, totals=totals, summary_fields=summary_fields,
        document_type="purchase_return")
    note_html = '<div class="note"><strong>{}</strong> {}</div>'.format(_caption_safe("علت برگشت"), _safe(return_doc.get("reason", "")))
    return html_doc.replace("<footer class=", note_html + "<footer class=")


def build_purchase_register_html(rows, theme_name, title="فهرست خریدها", user_display_name_resolver=None):
    body = []
    for row in rows:
        actor_name, registered_at = record_audit_display(row, user_display_name_resolver)
        body.append((_digits(row.get("document_no")), _digits(row.get("jalali_date")),
                     row.get("supplier_name_snapshot", ""), row.get("warehouse_name_snapshot", ""),
                     row.get("status", ""), amount_text(row.get("final_amount_minor"), row.get("base_currency")),
                     actor_name, registered_at))
    currencies = sorted(set(str(row.get("base_currency") or "") for row in rows if row.get("base_currency")))
    currency_names = "، ".join(CURRENCY_TITLES.get(code, code) for code in currencies)
    subtitle = "گزارش اسناد خرید قطعی و پیش‌نویس؛ واحد مبالغ: {}".format(currency_names or "—")
    return _base_html(title, subtitle,
        ("شماره سند", "تاریخ", "تأمین‌کننده", "انبار", "وضعیت", "مبلغ نهایی", "ثبت‌کننده", "تاریخ و ساعت ثبت"),
        body, theme_name, landscape=True, document_type="purchase_report")


def build_purchase_return_register_html(rows, theme_name, user_display_name_resolver=None):
    body = []
    for row in rows:
        actor_name, registered_at = record_audit_display(row, user_display_name_resolver)
        body.append((_digits(row.get("document_no")), _digits(row.get("jalali_date")),
                     _digits(row.get("purchase_document_no_snapshot")), row.get("supplier_name_snapshot", ""),
                     amount_text(row.get("supplier_credit_minor"), row.get("base_currency")),
                     row.get("status", ""), row.get("reason", ""), actor_name, registered_at))
    return _base_html("فهرست برگشت از خرید", "فهرست اسناد برگشت ثبت‌شده",
        ("شماره برگشت", "تاریخ برگشت", "فاکتور اصلی", "تأمین‌کننده", "اعتبار تأمین‌کننده", "وضعیت", "علت", "ثبت‌کننده", "تاریخ و ساعت ثبت"),
        body, theme_name, landscape=True, document_type="purchase_return_report")
