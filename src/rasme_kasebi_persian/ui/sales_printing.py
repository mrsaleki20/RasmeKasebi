"""چاپ و خروجی گزارش‌های فروش با هویت بصری و استانداردهای رسم کاسبی."""
import base64
import html
from pathlib import Path
from decimal import Decimal

from rasme_kasebi_persian.ui.brand_assets import get_brand_asset_paths
from rasme_kasebi_persian.ui.kodkhoda_layout import theme_colors
from rasme_shared_core.financial_setup import CURRENCY_TITLES, format_decimal_persian
from rasme_shared_core.persian_text import rtl_quantity_text, rtl_money_text
from rasme_shared_core.sales import (
    format_cargo_mark_display, format_public_cargo_mark_display,
    format_inventory_source_type_display, return_stock_state_summary,
)

from rasme_shared_core.print_footer import FOOTER_TEXT, FOOTER_EXCEL_TEXT, FOOTER_CSS, footer_html
from rasme_kasebi_persian.ui.approval_printing import append_digital_approval_stamp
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


def broker_invoice_rate_display(row):
    """Show the broker and item-specific rate in internal views only."""
    row = dict(row or {})
    broker_id = str(row.get("invoice_broker_line_party_id") or row.get("invoice_broker_party_id") or row.get("broker_party_id") or "").strip()
    name = str(row.get("invoice_broker_line_name_snapshot") or row.get("invoice_broker_name_snapshot") or row.get("broker_name_snapshot") or "").strip()
    raw_rate = row.get("invoice_broker_line_rate_percent")
    if raw_rate in (None, ""):
        raw_rate = row.get("invoice_broker_rate_percent")
    if raw_rate in (None, ""):
        raw_rate = row.get("broker_rate_percent")
    if not broker_id and not name and raw_rate in (None, ""):
        return "بدون واسطه‌گر"
    try:
        rate = Decimal(str(raw_rate or "0"))
        if not rate.is_finite() or rate < 0:
            return (name + " — ") if name else "نرخ نامشخص"
        rate_text = format_decimal_persian(rate)
    except Exception:
        return (name + " — ") if name else "نرخ نامشخص"
    return "{} — {}٪".format(_digits(name) if name else "واسطه‌گر", rate_text)


def allocate_internal_broker_commission(rows):
    """Allocate line-level broker accruals to internal source rows without duplication.

    New invoices are grouped by invoice+line and use the persisted line amount
    after returns/reversals. Legacy invoices (detail_version=0) keep their old
    invoice-level aggregate and are allocated once across the invoice.
    """
    copied = [dict(row or {}) for row in (rows or ())]
    groups = {}
    for index, row in enumerate(copied):
        row["report_broker_commission_minor"] = 0
        invoice_id = str(row.get("invoice_id") or row.get("invoice_no_snapshot") or "").strip()
        detail_version = int(row.get("broker_commission_detail_version") or 0)
        line_id = str(row.get("invoice_line_id") or "").strip()
        key = (invoice_id, "line", line_id) if detail_version >= 1 and line_id else (invoice_id, "legacy", "")
        if invoice_id:
            groups.setdefault(key, []).append(index)
    from decimal import ROUND_HALF_UP
    for key, indexes in groups.items():
        detail = key[1] == "line"
        if detail:
            total_candidates = []
            for index in indexes:
                row = copied[index]
                for field in ("invoice_broker_line_commission_minor",):
                    try:
                        val = int(row.get(field) or 0)
                    except (TypeError, ValueError, OverflowError):
                        val = 0
                    total_candidates.append(max(0, val))
            total = max(total_candidates or [0])
        else:
            total_candidates = []
            for index in indexes:
                row = copied[index]
                for field in ("invoice_broker_commission_minor", "broker_commission_minor", "broker_commission_amount_minor"):
                    try:
                        val = int(row.get(field) or 0)
                    except (TypeError, ValueError, OverflowError):
                        val = 0
                    if val > 0:
                        total_candidates.append(val)
                        break
            total = max(total_candidates or [0])
        if total <= 0:
            continue
        weights = []
        for index in indexes:
            row = copied[index]
            try:
                weight = int(row.get("net_allocated_net_sale_minor", row.get("allocated_net_sale_minor", 0)) or 0)
            except (TypeError, ValueError, OverflowError):
                weight = 0
            weights.append(max(0, weight))
        weight_sum = sum(weights)
        if weight_sum <= 0:
            copied[indexes[0]]["report_broker_commission_minor"] = total
            continue
        cumulative_weight = 0
        previous_target = 0
        for position, index in enumerate(indexes):
            cumulative_weight += weights[position]
            if position == len(indexes) - 1:
                allocated = total - previous_target
            else:
                target = int((Decimal(total) * Decimal(cumulative_weight) / Decimal(weight_sum)).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP,
                ))
                allocated = target - previous_target
                previous_target = target
            copied[index]["report_broker_commission_minor"] = max(0, allocated)
    return copied


def commission_contract_display(row):
    """Display source contract beside the actual rate applied to this invoice item."""
    row = dict(row or {})
    mode = str(row.get("contract_commission_mode_snapshot") or row.get("commission_mode") or "بدون قرارداد").strip()
    raw_value = row.get("contract_commission_value_snapshot")
    if raw_value in (None, ""):
        raw_value = row.get("commission_value")
    applied_mode = str(row.get("commission_mode") or mode).strip()
    applied_value = row.get("commission_value")
    override = str(row.get("invoice_override_rate_percent") or "").strip()
    if not mode:
        mode = "بدون قرارداد"
    if raw_value in (None, ""):
        original_display = "—"
    else:
        try:
            value = Decimal(str(raw_value))
            if not value.is_finite():
                original_display = "—"
            elif mode == "درصد از فروش خالص":
                original_display = format_decimal_persian(value) + "٪"
            elif mode in ("مبلغ ثابت به‌ازای واحد", "قیمت توافقی صاحب بار"):
                currency = str(row.get("currency") or "IRT")
                money_value = rtl_money_text(format_decimal_persian(value), CURRENCY_TITLES.get(currency, currency))
                unit = str(row.get("commission_unit_name_snapshot") or row.get("base_unit_name_snapshot") or "واحد").strip()
                original_display = rtl_quantity_text(money_value, "/ " + unit)
            else:
                original_display = format_decimal_persian(value)
        except Exception:
            original_display = "—"
    if override:
        try:
            applied_display = format_decimal_persian(Decimal(override)) + "٪"
        except Exception:
            applied_display = override + "٪"
        return mode, "قرارداد {} ← این فاکتور {}".format(original_display, applied_display)
    return mode, original_display


def _quantity_text(value):
    try:
        return format_decimal_persian(Decimal(str(value if value is not None else "0")))
    except Exception:
        return _digits(value)


def _weight_quantity_text(value):
    """Keep gram-level precision visible in kilogram columns (minimum 3 decimals)."""
    text = _quantity_text(value)
    separator = "٫"
    if separator not in text:
        return text + separator + "۰۰۰"
    whole, fraction = text.split(separator, 1)
    if len(fraction) < 3:
        fraction += "۰" * (3 - len(fraction))
    return whole + separator + fraction


def _weight_number_then_unit(value, unit):
    return rtl_quantity_text(_weight_quantity_text(value), unit)


def _weight_fields_display(line):
    """Return net kg, tare per package kg, and gross kg for invoice/proforma output."""
    def decimal_or_none(value):
        try:
            return Decimal(str(value)) if value not in (None, "") else None
        except Exception:
            return None

    net = decimal_or_none(line.get("net_weight_kg_snapshot"))
    tare_total_kg = decimal_or_none(line.get("tare_weight_kg_snapshot"))
    gross_saved = decimal_or_none(line.get("gross_weight_kg_snapshot"))
    raw_weight = decimal_or_none(line.get("sale_weight_value_snapshot"))
    unit_name = str(line.get("sale_weight_unit_name_snapshot") or "").replace(" ", "")
    factors = {"گرم": Decimal("0.001"), "میلی‌گرم": Decimal("0.000001"),
               "میلیگرم": Decimal("0.000001"), "کیلوگرم": Decimal("1"),
               "کیلو": Decimal("1"), "تن": Decimal("1000")}
    if net is None and raw_weight is not None and unit_name in factors:
        net = raw_weight * factors[unit_name]

    quantity = decimal_or_none(line.get("sale_quantity"))
    tare_each_kg = decimal_or_none(line.get("tare_per_package_kg"))
    if tare_each_kg is None:
        tare_grams = decimal_or_none(line.get("tare_per_package_grams_snapshot"))
        if tare_grams is not None:
            tare_each_kg = tare_grams / Decimal("1000")
    if tare_each_kg is None and tare_total_kg is not None and quantity is not None and quantity > 0:
        # Compatibility for old records that stored only aggregate tare in kg.
        tare_each_kg = tare_total_kg / quantity

    if net is not None and tare_total_kg is not None:
        # Persisted total tare is authoritative; direct-by-weight sales can have
        # one container for a multi-kilogram line, not one tare per kilogram.
        gross = net + tare_total_kg
    elif net is not None and tare_each_kg is not None and quantity is not None:
        sale_unit_name = str(line.get("sale_unit_name_snapshot") or "").replace(" ", "")
        selected_weight_name = str(line.get("sale_weight_unit_name_snapshot") or "").replace(" ", "")
        weighted_names = {"گرم", "میلیگرم", "میلی‌گرم", "کیلوگرم", "کیلو‌گرم", "کیلو", "تن"}
        sold_by_weight = sale_unit_name in weighted_names or (
            bool(selected_weight_name) and sale_unit_name == selected_weight_name
        )
        package_count = quantity if line.get("package_id_snapshot") or not sold_by_weight else Decimal("1")
        gross = net + tare_each_kg * package_count
    else:
        gross = gross_saved

    net_text = _weight_number_then_unit(net, "کیلوگرم") if net is not None else "—"
    tare_text = rtl_quantity_text(_quantity_text(tare_each_kg * Decimal("1000")), "گرم") if tare_each_kg is not None else "—"
    gross_text = _weight_number_then_unit(gross, "کیلوگرم") if gross is not None else "—"
    return net_text, tare_text, gross_text


def _number_then_unit(value, unit):
    return rtl_quantity_text(_quantity_text(value), unit)


def format_allocation_source_display(allocations, base_unit_name="", include_cargo_mark=False,
                                    exclude_store_inventory=False):
    """Return traceable source/document references without exposing owner names.

    This is a presentation-only formatter: source numbers, cargo marks and
    allocated quantities remain available, while owner_name_snapshot is never
    included in the generated text.
    """
    summaries = []
    for item in allocations or ():
        if exclude_store_inventory and format_inventory_source_type_display(
                item.get("source_type_snapshot", "")) == "موجودی فروشگاه":
            continue
        parts = []
        if include_cargo_mark:
            cargo_mark = format_public_cargo_mark_display(item.get("cargo_mark_snapshot", ""))
            if cargo_mark and cargo_mark not in ("—", "بدون علامت بار"):
                parts.append("علامت بار: {}".format(cargo_mark))
        source_type = format_inventory_source_type_display(item.get("source_type_snapshot", ""))
        consignment_no = str(item.get("consignment_no_snapshot") or "").strip()
        source_document_no = str(item.get("source_document_no_snapshot") or "").strip()
        if source_type == "امانی":
            source_no = consignment_no or source_document_no
            source_label = "شماره بارنامه" if consignment_no else "شماره سند مبدأ"
        else:
            source_no = source_document_no or consignment_no
            source_label = (
                "شماره فاکتور خرید" if source_type == "موجودی فروشگاه" and source_document_no
                else ("شماره بارنامه" if consignment_no else "شماره سند مبدأ")
            )
        if str(source_no).strip():
            parts.append("{}: {}".format(source_label, _digits(source_no)))
        else:
            parts.append("شماره سند مبدأ ثبت نشده")
        quantity = item.get("base_quantity")
        if quantity not in (None, ""):
            quantity_text = _number_then_unit(quantity, base_unit_name) if base_unit_name else _digits(quantity)
            parts.append("مقدار: {}".format(quantity_text))
        if parts:
            summaries.append(" / ".join(parts))
    return "؛ ".join(summaries) or "—"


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
               summary_fields=None, document_type="", note=None):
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
    note_html = '<div class="note">{}</div>'.format(_safe(note)) if note not in (None, "") else ""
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
    /* Keep the approved company/product footer in normal document flow.
       A fixed footer near the page edge can be pushed to an otherwise blank
       second page by Chrome's print-area calculations. */
    .footer{position:static;bottom:auto;left:auto;right:auto;border-top:1px solid %%BORDER%%;
      padding:4px 0 0;margin-top:8px;text-align:center;color:%%MUTED%%;font-size:8pt;direction:rtl;
      line-height:1.5;page-break-inside:avoid;break-inside:avoid}
    .print-toolbar{direction:rtl;display:flex;align-items:center;justify-content:flex-start;gap:12px;
      flex-wrap:wrap;background:#f1f5f9;border:1px solid #cbd5e1;border-radius:6px;
      padding:9px 12px;margin:0 0 12px;font:9pt Tahoma,sans-serif;color:#1e293b}
    .print-toolbar label{display:inline-flex;align-items:center;gap:6px}
    .print-toolbar select{font:9pt Tahoma,sans-serif;padding:5px 9px;border:1px solid #94a3b8;
      border-radius:4px;background:#fff;min-width:90px}
    .print-toolbar button{font:9pt Tahoma,sans-serif;padding:7px 18px;border:0;border-radius:4px;
      background:#176b87;color:#fff;cursor:pointer}
    .print-document{background:#fff}
    @media screen{body{max-width:1100px;margin:18px auto;padding:16px;background:#fff;box-shadow:0 2px 16px #0002}}
    @media print{
      html,body{margin:0!important;padding:0!important;width:auto!important;max-width:none!important;box-shadow:none!important}
      .print-toolbar{display:none!important}
      .print-document{width:100%!important;max-width:none!important;margin:0!important;padding:0!important;box-shadow:none!important}
      .footer{position:static!important;bottom:auto!important;left:auto!important;right:auto!important;
        margin-top:6px!important;page-break-inside:avoid!important;break-inside:avoid!important}
    }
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
    # Ensure the footer remains attached to the document instead of being
    # positioned outside Chrome's printable page box.
    css += "\n.footer{position:static!important;bottom:auto!important;left:auto!important;right:auto!important;margin-top:6px!important;page-break-inside:avoid!important;break-inside:avoid!important}\n"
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
    print_script = "<script>function printDocumentNow(){window.print();}</script>"
    html_head = (
        "<!doctype html><html lang=\"fa\"><head><meta charset=\"utf-8\">"
        "<meta http-equiv=\"X-UA-Compatible\" content=\"IE=edge\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<title>{}</title><style>{}</style>"
        "<style id=\"dynamic-page-rule\">@page {{ size:A4 landscape; margin:6mm; }}</style></head>"
    ).format(_caption_safe(title), css)
    toolbar = (
        '<body><div class=\"print-toolbar\" id=\"print-toolbar\">'
        '<button type=\"button\" onclick=\"printDocumentNow()\">{}</button></div>'
    ).format("چاپ سند")
    document = (
        '<main id=\"print-document\" class=\"print-document\" data-rasme-document-type=\"{}\">'
        '<header class=\"header\"><img src=\"{}\" alt=\"ALMAS GROUP\"><h1>{}</h1>'
        '<img src=\"{}\" alt=\"Rasme Kasebi\"></header>'
        '{}<table><thead><tr>{}</tr></thead><tbody>{}</tbody></table>{}{}{} </main>'
    ).format(
        _safe(document_type), company, _caption_safe(title), product, summary_html,
        "".join("<th>{}</th>".format(_caption_safe(h)) for h in headers),
        "".join(row_html), note_html, total_html, footer_html(),
    )
    return html_head + toolbar + document + print_script + "</body></html>"



def _transport_costs_html(costs, currency):
    if not costs:
        return ""
    labels = {"to_depot": "مسیر اول: محل فروش تا باربری",
              "depot_to_warehouse": "مسیر دوم: باربری تا انبار"}
    rows = []
    route_order = {"to_depot": 0, "depot_to_warehouse": 1}
    for item in sorted(costs, key=lambda row: route_order.get(row.get("leg_code"), 99)):
        mode = item.get("calculation_mode", "مبلغ ثابت")
        input_value = "{}٪".format(_digits(item.get("input_value", "0"))) if mode == "درصد" else amount_text(item.get("total_amount", 0), currency)
        basis = amount_text(item.get("calculation_basis", 0), currency) if mode == "درصد" else "—"
        if item.get("bearer_mode") == "مشترک":
            if item.get("allocation_mode") == "مبلغ ثابت":
                split = "مشتری: {} | فروشگاه: {}".format(
                    amount_text(item.get("customer_share_amount", 0), currency),
                    amount_text(item.get("shop_share_amount", 0), currency))
            else:
                split = "مشتری: {}٪ | فروشگاه: {}٪".format(
                    _digits(item.get("customer_share_percent", "0")), _digits(item.get("shop_share_percent", "0")))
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


def build_sales_invoice_html(invoice, theme_name, user_display_name_resolver=None, digital_acknowledgement=None,
                             show_vat=True, show_owner_source=True, show_owner_name=False):
    # ``show_owner_source`` is the legacy column toggle. Customer-facing sales
    # invoices default to owner-safe source references; proformas may explicitly
    # preserve their previous owner/source layout when required.
    rows = []
    for index, line in enumerate(invoice.get("lines") or (), 1):
        price_unit_name = (
            line.get("sale_weight_unit_name_snapshot")
            if line.get("price_basis_mode", "بسته‌بندی") == "وزن" else
            line.get("sale_unit_name_snapshot", "")
        )
        price_display = _price_per_weight_text(
            line.get("unit_price_minor", 0), invoice.get("base_currency"),
            price_unit_name or "واحد وزن",
        )
        row = [
            _digits(index), line.get("product_code_snapshot", ""), line.get("product_name_snapshot", ""),
            format_public_cargo_mark_display(line.get("cargo_mark", "")),
            _number_then_unit(line.get("sale_quantity", ""), line.get("sale_unit_name_snapshot", "")),
            *_weight_fields_display(line),
        ]
        if show_owner_source:
            allocations = line.get("allocations") or ()
            if show_owner_name:
                # Preserve the older proforma layout only when explicitly requested.
                visible_allocations = [item for item in allocations
                                       if format_inventory_source_type_display(
                                           item.get("source_type_snapshot", "")) != "موجودی فروشگاه"]
                allocation_summary = "؛ ".join(
                    "{} | {} | {}".format(
                        item.get("owner_name_snapshot", ""), item.get("source_document_no_snapshot", ""),
                        _number_then_unit(item.get("base_quantity", ""), line.get("base_unit_name_snapshot", "")),
                    ).strip(" |؛") for item in visible_allocations
                ) or "—"
            else:
                allocation_summary = format_allocation_source_display(
                    allocations, line.get("base_unit_name_snapshot", ""),
                )
            row.append(allocation_summary)
        row.extend((
            price_display,
            amount_text(line.get("gross_minor", 0), invoice.get("base_currency")),
            amount_text(line.get("line_discount_minor", 0), invoice.get("base_currency")),
            amount_text(line.get("net_tax_basis_minor", 0), invoice.get("base_currency")),
            amount_text(line.get("vat_amount_minor", 0), invoice.get("base_currency")),
        ))
        rows.append(tuple(row))
    if not show_vat:
        rows = [row[:-2] for row in rows]
    summary_fields = (
        ("شماره فاکتور", _digits(invoice.get("document_no")), "document-number"),
        ("تاریخ فاکتور", _digits(invoice.get("jalali_date")), ""),
        ("مشتری", invoice.get("customer_name_snapshot", ""), ""),
        ("انبار مبدأ", invoice.get("warehouse_name_snapshot", ""), ""),
        ("وضعیت فاکتور", invoice.get("status", ""), "status-field"),
    ) + record_audit_fields(invoice, user_display_name_resolver)
    currency = invoice.get("base_currency")
    document_discount = max(0, int(invoice.get("document_discount_minor") or 0))
    club_discount = max(0, int(invoice.get("customer_club_discount_minor") or 0))
    manual_document_discount = max(0, document_discount - club_discount)
    totals = (
        ("جمع ناخالص", amount_text(invoice.get("gross_minor"), currency)),
        ("تخفیف ردیف‌ها", amount_text(invoice.get("line_discount_minor"), currency)),
        ("تخفیف فاکتور", amount_text(manual_document_discount, currency)),
    ) + ((("اعتبار تخفیف باشگاه", amount_text(club_discount, currency)),) if club_discount > 0 else ()) + (
        ("هزینه حمل", amount_text(invoice.get("freight_minor"), currency)),
    ) + (("مالیات بر ارزش افزوده", amount_text(invoice.get("vat_amount_minor"), currency)),) * bool(show_vat) + (
        ("مبلغ نهایی فاکتور", amount_text(invoice.get("final_amount_minor"), currency)),
    ) + ((("تسویه با اعتبار خرید باشگاه", amount_text(invoice.get("customer_club_credit_applied_minor"), currency)),)
         if int(invoice.get("customer_club_credit_applied_minor") or 0) > 0 else ())
    columns = ("ردیف", "کد کالا", "شرح کالا", "علامت بار", "مقدار فروش",
               "وزن خالص (کیلوگرم)", "وزن ظرف هر بسته (گرم)", "وزن ناخالص (کیلوگرم)")
    if show_owner_source:
        columns += (("صاحب بار / سند محموله",) if show_owner_name else ("شماره بارنامه / فاکتور خرید",))
    columns += ("قیمت هر واحد وزن خالص", "مبلغ ناخالص ردیف", "تخفیف ردیف")
    if show_vat:
        columns += ("مبنای مالیات", "مالیات")
    html_doc = _base_html("فاکتور فروش", "", columns,
        rows, theme_name, landscape=True, totals=totals, summary_fields=summary_fields,
        document_type="sales_invoice")
    transport_html = _transport_costs_html(invoice.get("transport_costs") or (), currency)
    if transport_html:
        html_doc = html_doc.replace("<footer class=", transport_html + "<footer class=")
    if invoice.get("notes"):
        note_html = '<div class="note"><strong>{}</strong> {}</div>'.format(_caption_safe("توضیحات:"), _safe(invoice["notes"]))
        html_doc = html_doc.replace("<footer class=", note_html + "<footer class=")
    return append_digital_approval_stamp(html_doc, digital_acknowledgement)



def build_sales_proforma_html(proforma, theme_name, user_display_name_resolver=None, digital_acknowledgement=None, show_vat=True):
    """Print a sales proforma using the invoice visual template plus validity."""
    html_doc = build_sales_invoice_html(
        proforma, theme_name, user_display_name_resolver, digital_acknowledgement,
        show_vat=show_vat, show_owner_name=True,
    )
    html_doc = html_doc.replace('data-rasme-document-type="sales_invoice"', 'data-rasme-document-type="sales_proforma"')
    html_doc = html_doc.replace("فاکتور فروش", "پیش‌فاکتور فروش").replace(
        "شماره فاکتور:", "شماره پیش‌فاکتور:")
    if proforma.get("valid_until"):
        validity = '<div class="note"><strong>{}</strong> {}</div>'.format(
            _caption_safe("اعتبار پیش‌فاکتور تا:"), _safe(_digits(proforma.get("valid_until"))))
        html_doc = html_doc.replace("<footer class=", validity + "<footer class=")
    return html_doc


def build_sales_return_html(return_doc, theme_name, user_display_name_resolver=None, show_vat=True):
    rows = []
    for index, line in enumerate(return_doc.get("lines") or (), 1):
        allocations = [item for item in (line.get("allocations") or ())
                       if format_inventory_source_type_display(item.get("source_type_snapshot", "")) != "موجودی فروشگاه"]
        source_text = "؛ ".join("{} / {} / {} / {}".format(
            format_public_cargo_mark_display(item.get("cargo_mark_snapshot", "") or "بدون علامت بار"),
            item.get("owner_name_snapshot", "") or "صاحب بار نامشخص",
            item.get("source_document_no_snapshot", "") or "بدون شماره محموله",
            _number_then_unit(item.get("base_quantity", "0"), line.get("base_unit_name_snapshot", "")),
        ) for item in allocations) or "—"
        disposition_text = return_stock_state_summary(
            line.get("allocations") or (), line.get("stock_state", "قرنطینه"),
            line.get("base_unit_name_snapshot", ""),
        )
        row = (_digits(index), line.get("product_name_snapshot", ""),
               source_text, disposition_text,
               _number_then_unit(line.get("returned_quantity", ""), line.get("sale_unit_name_snapshot", "")),
               _number_then_unit(line.get("returned_base_quantity", line.get("base_quantity", "")),
                                 line.get("base_unit_name_snapshot", "")),
               (_number_then_unit(line.get("returned_weight_value_snapshot", line.get("base_quantity", "")),
                                  line.get("weight_unit_name_snapshot") or line.get("base_unit_name_snapshot", ""))
                if (line.get("returned_weight_value_snapshot") not in (None, "") or
                    (line.get("base_unit_dimension_snapshot") == "وزن" and line.get("base_quantity") not in (None, ""))) else "—"),
               amount_text(line.get("net_credit_minor"), return_doc.get("base_currency")))
        if show_vat:
            row += (amount_text(line.get("vat_credit_minor"), return_doc.get("base_currency")),)
        row += (amount_text(line.get("customer_credit_minor"), return_doc.get("base_currency")),)
        rows.append(row)
    summary_fields = (
        ("شماره برگشت از فروش", _digits(return_doc.get("document_no")), "document-number"),
        ("تاریخ برگشت", _digits(return_doc.get("jalali_date")), ""),
        ("شماره فاکتور فروش اصلی", _digits(return_doc.get("sales_document_no_snapshot")), ""),
        ("مشتری", return_doc.get("customer_name_snapshot", ""), ""),
        ("انبار", return_doc.get("warehouse_name_snapshot", ""), ""),
        ("وضعیت سند", return_doc.get("status", ""), "status-field"),
    ) + record_audit_fields(return_doc, user_display_name_resolver)
    currency = return_doc.get("base_currency")
    totals = [("مبلغ خالص برگشتی", amount_text(return_doc.get("net_credit_minor"), currency))]
    if show_vat:
        totals.append(("اصلاح مالیات", amount_text(return_doc.get("vat_credit_minor"), currency)))
    totals.append(("اعتبار مشتری", amount_text(return_doc.get("customer_credit_minor"), currency)))
    headers = ("ردیف", "کالا", "علامت بار / صاحب بار / محموله / سهم برگشت", "تعیین تکلیف انبار",
               "مقدار برگشتی به واحد فروش", "مقدار برگشتی به واحد پایه", "وزن برگشتی", "مبلغ خالص")
    if show_vat:
        headers += ("مالیات برگشتی",)
    headers += ("اعتبار مشتری",)
    html_doc = _base_html("سند برگشت از فروش", "",
        headers,
        rows, theme_name, landscape=True, totals=totals, summary_fields=summary_fields,
        document_type="sales_return")
    note_html = '<div class="note"><strong>{}</strong> {}</div>'.format(_caption_safe("علت برگشت"), _safe(return_doc.get("reason", "")))
    return html_doc.replace("<footer class=", note_html + "<footer class=")


def build_sales_register_html(rows, theme_name, title="فهرست فروشها", user_display_name_resolver=None):
    body = []
    for row in rows:
        actor_name, registered_at = record_audit_display(row, user_display_name_resolver)
        body.append((_digits(row.get("document_no")), _digits(row.get("jalali_date")),
                     row.get("customer_name_snapshot", ""), row.get("warehouse_name_snapshot", ""),
                     row.get("status", ""), amount_text(row.get("final_amount_minor"), row.get("base_currency")),
                     actor_name, registered_at))
    currencies = sorted(set(str(row.get("base_currency") or "") for row in rows if row.get("base_currency")))
    currency_names = "، ".join(CURRENCY_TITLES.get(code, code) for code in currencies)
    subtitle = "گزارش اسناد فروش قطعی و پیش‌نویس؛ واحد مبالغ: {}".format(currency_names or "—")
    return _base_html(title, subtitle,
        ("شماره سند", "تاریخ", "مشتری", "انبار", "وضعیت", "مبلغ نهایی", "ثبت‌کننده", "تاریخ و ساعت ثبت"),
        body, theme_name, landscape=True, document_type="sales_report")


def build_sales_delivery_html(delivery_note, theme_name, user_display_name_resolver=None, digital_acknowledgement=None):
    rows = []
    for index, line in enumerate(delivery_note.get("lines") or (), 1):
        # Keep source-document traceability; owner names and source-type labels
        # are intentionally not part of customer-facing output.
        source_summary = format_allocation_source_display(
            line.get("allocations") or (), line.get("base_unit_name_snapshot", ""),
            include_cargo_mark=True,
        )
        rows.append((_digits(index), line.get("product_name_snapshot", ""),
                     _number_then_unit(line.get("delivered_base_quantity", ""), line.get("base_unit_name_snapshot", "")),
                     _number_then_unit(line.get("delivered_sale_quantity", ""), line.get("sale_unit_name_snapshot", "")),
                     format_public_cargo_mark_display(line.get("cargo_mark_snapshot", "")), source_summary))
    summary_fields = (
        ("شماره حواله تحویل", _digits(delivery_note.get("document_no")), "document-number"),
        ("تاریخ صدور", _digits(delivery_note.get("jalali_date")), ""),
        ("شماره فاکتور فروش", _digits(delivery_note.get("sales_document_no_snapshot")), ""),
        ("مشتری", delivery_note.get("customer_name_snapshot", ""), ""),
        ("انبار", delivery_note.get("warehouse_name_snapshot", ""), ""),
        ("تحویل‌گیرنده", delivery_note.get("receiver_name", ""), ""),
        ("وضعیت سند", delivery_note.get("status", ""), "status-field"),
    ) + record_audit_fields(delivery_note, user_display_name_resolver)
    html_doc = _base_html("حواله تحویل کالا", "ثبت تحویل جزئی یا کامل از روی فاکتور قطعی فروش",
        ("ردیف", "کالا", "مقدار تحویل به واحد پایه", "معادل واحد فروش", "علامت بار", "منبع / سند محموله"),
        rows, theme_name, landscape=True, summary_fields=summary_fields,
        document_type="sales_delivery")
    signature_css = """
    .delivery-signatures{display:grid;grid-template-columns:1fr 1fr;gap:18mm;margin-top:14mm;
      direction:rtl;page-break-inside:avoid;break-inside:avoid}
    .delivery-signature{height:28mm;border:1px solid #9aa8b7;border-radius:4px;padding:7px 12px;
      position:relative;text-align:right;font-size:9pt;page-break-inside:avoid;break-inside:avoid}
    .delivery-signature strong{display:block;color:#263b52;font-weight:bold}
    .delivery-signature .sign-line{position:absolute;left:12px;right:12px;bottom:7mm;border-top:1px solid #607080}
    @media print{.delivery-signatures{break-inside:avoid;page-break-inside:avoid}}
    """
    # Keep HTML fragments and Persian captions as separate literals so the
    # Persian UI-string audit does not treat markup attributes as visible text.
    signatures = "".join((
        "<section",
        ' class="delivery-signatures" aria-label="',
        "امضاهای تحویل",
        '">',
        "<div",
        ' class="delivery-signature"><strong>',
        "امضای تحویل‌دهنده",
        "</strong><div",
        ' class="sign-line"></div></div>',
        "<div",
        ' class="delivery-signature"><strong>',
        "امضای تحویل‌گیرنده",
        "</strong><div",
        ' class="sign-line"></div></div>',
        "</section>",
    ))
    html_doc = html_doc.replace("</style>", signature_css + "</style>", 1)
    if delivery_note.get("notes"):
        note = '<div class="note"><strong>{}</strong> {}</div>'.format(_caption_safe("توضیحات:"), _safe(delivery_note["notes"]))
        html_doc = html_doc.replace("<footer class=", note + "<footer class=")
    html_doc = html_doc.replace("<footer class=", signatures + "<footer class=", 1)
    return append_digital_approval_stamp(html_doc, digital_acknowledgement)


def build_sales_return_register_html(rows, theme_name, user_display_name_resolver=None):
    body = []
    for row in rows:
        actor_name, registered_at = record_audit_display(row, user_display_name_resolver)
        body.append((_digits(row.get("document_no")), _digits(row.get("jalali_date")),
                     _digits(row.get("sales_document_no_snapshot")), row.get("customer_name_snapshot", ""),
                     amount_text(row.get("customer_credit_minor"), row.get("base_currency")),
                     row.get("status", ""), row.get("reason", ""), actor_name, registered_at))
    return _base_html("فهرست برگشت از فروش", "اسناد برگشت ثبت‌شده و وضعیت اصلاح موجودی",
        ("شماره برگشت", "تاریخ برگشت", "فاکتور اصلی", "مشتری", "اعتبار مشتری", "وضعیت", "علت", "ثبت‌کننده", "تاریخ و ساعت ثبت"),
        body, theme_name, landscape=True, document_type="sales_return_report")



def build_sales_commission_report_html(rows, summary, theme_name, owner_label="همه صاحبان بار", currency="IRT", report_mode="store"):
    """Build commission ledgers with explicit gross/net/commission/payable amounts.

    ``store`` is the full internal ledger. ``owner`` is an allow-listed report
    for one selected owner and intentionally never renders customer names or IDs.
    Invoice/line references distinguish rows that otherwise look identical. Net
    sales are before commission; the payable column shows the owner's amount
    after commission, making the financial relationship explicit.
    """
    from rasme_shared_core.financial_setup import CURRENCY_TITLES

    rows = [dict(row or {}) for row in (rows or ())]
    summary = dict(summary or {})
    report_mode = "owner" if str(report_mode).lower() == "owner" else "store"
    if report_mode == "store" and not any("report_broker_commission_minor" in row for row in rows):
        rows = allocate_internal_broker_commission(rows)
    body = []
    owner_groups = {}
    totals_net = 0
    totals_gross = 0
    totals_discount = 0
    totals_commission = 0
    totals_payable = 0
    totals_broker_commission = 0
    for row in rows:
        base_unit = row.get("base_unit_name_snapshot", "") or "واحد"
        source_no = _digits(row.get("consignment_no_snapshot") or row.get("source_document_no_snapshot", "") or "—")
        sale_date = _digits(row.get("invoice_jalali_date", "") or "")
        product = row.get("product_name_snapshot", "") or "—"
        cargo_mark = format_public_cargo_mark_display(row.get("cargo_mark_snapshot", ""))
        if cargo_mark and cargo_mark != "—":
            product = "{} / علامت بار: {}".format(product, cargo_mark)
        quantity = _number_then_unit(row.get("net_sold_base_quantity", row.get("sold_base_quantity", "0")), base_unit)
        contract_mode, contract_value_display = commission_contract_display(row)
        net_minor = int(row.get("net_allocated_net_sale_minor", row.get("allocated_net_sale_minor", 0)) or 0)
        gross_minor = int(row.get("allocated_gross_minor", row.get("allocated_net_sale_minor", net_minor)) or 0)
        discount_minor = int(row.get("discount_and_returns_minor", gross_minor - net_minor) or 0)
        commission_minor = int(row.get("net_commission_amount_minor", row.get("commission_amount_minor", 0)) or 0)
        payable_minor = int(row.get("net_owner_payable_minor", row.get("owner_payable_minor", 0)) or 0)
        totals_net += net_minor
        totals_gross += gross_minor
        totals_discount += discount_minor
        totals_commission += commission_minor
        totals_payable += payable_minor
        totals_broker_commission += int(row.get("report_broker_commission_minor") or 0) if report_mode == "store" else 0
        invoice_no = _digits(row.get("invoice_no_snapshot", "") or "—")
        invoice_line_no = _digits(row.get("invoice_line_no_snapshot", "") or "")
        invoice_reference = "{} / ردیف {}".format(invoice_no, invoice_line_no) if invoice_line_no else invoice_no
        if report_mode == "owner":
            # Owner-facing allow-list: no customer names/IDs, owner IDs, source
            # IDs, warehouse details, or shop margins. Invoice/line no. make
            # otherwise identical rows distinguishable without revealing names.
            body.append((
                invoice_reference, source_no, sale_date, product, quantity, contract_mode, contract_value_display,
                amount_text(gross_minor, row.get("currency", currency)),
                amount_text(discount_minor, row.get("currency", currency)),
                amount_text(net_minor, row.get("currency", currency)),
                amount_text(commission_minor, row.get("currency", currency)),
                amount_text(payable_minor, row.get("currency", currency)),
            ))
        else:
            body.append((
                invoice_no, source_no, sale_date,
                row.get("customer_name_snapshot", "") or "—", product, quantity,
                contract_mode, contract_value_display, broker_invoice_rate_display(row),
                amount_text(gross_minor, row.get("currency", currency)),
                amount_text(discount_minor, row.get("currency", currency)),
                amount_text(net_minor, row.get("currency", currency)),
                amount_text(commission_minor, row.get("currency", currency)),
                amount_text(int(row.get("report_broker_commission_minor") or 0), row.get("currency", currency)),
                amount_text(payable_minor, row.get("currency", currency)),
            ))
            owner_id = str(row.get("owner_party_id") or "")
            owner_name = row.get("owner_name_snapshot", "") or "صاحب بار نامشخص"
            group = owner_groups.setdefault(owner_id, {
                "name": owner_name, "owner_id": owner_id, "entries": 0,
                "gross": 0, "discount": 0, "net": 0, "commission": 0, "payable": 0, "margin": 0,
            })
            group["entries"] += 1
            group["gross"] += gross_minor
            group["discount"] += discount_minor
            group["net"] += net_minor
            group["commission"] += commission_minor
            group["payable"] += payable_minor
            group["margin"] += int(row.get("net_shop_margin_minor", row.get("shop_margin_minor", 0)) or 0)

    if report_mode == "owner":
        headers = (
            "شماره فاکتور / ردیف", "شماره محموله / بارنامه", "تاریخ فروش", "شرح کالا", "مقدار / وزن",
            "نوع قرارداد حق‌العمل", "درصد / مبلغ قرارداد", "مبلغ فروش ناخالص",
            "تخفیف و برگشت", "مبلغ فروش خالص قبل از حق‌العمل", "مبلغ حق‌العمل",
            "طلب صاحب بار پس از حق‌العمل",
        )
        title = "گزارش فروش و حق‌العمل صاحب بار"
        subtitle = "خلاصه فروش محموله؛ این گزارش شامل نام یا شناسه مشتریان نیست."
        totals = (
            ("تعداد ردیف‌های فروش", _digits(summary.get("entries", len(rows)))),
            ("فروش ناخالص", amount_text(summary.get("gross_sales_minor", totals_gross), currency)),
            ("تخفیف و برگشت", amount_text(summary.get("discount_and_returns_minor", totals_discount), currency)),
            ("فروش خالص قبل از حق‌العمل", amount_text(summary.get("net_sales_minor", totals_net), currency)),
            ("حق‌العمل", amount_text(summary.get("commission_minor", totals_commission), currency)),
            ("طلب صاحب بار پس از حق‌العمل", amount_text(summary.get("owner_payable_minor", totals_payable), currency)),
        )
        summary_fields = (
            ("نوع گزارش", "ویژه صاحب بار", ""),
            ("صاحب بار", owner_label, ""),
            ("تعداد ردیف‌ها", _digits(summary.get("entries", len(rows))), ""),
            ("واحد پول", CURRENCY_TITLES.get(currency, currency), ""),
        )
        widths = ("10%", "10%", "6%", "13%", "6%", "10%", "9%", "8%", "6%", "7%", "7%", "8%")
    else:
        headers = (
            "شماره فاکتور", "شماره محموله / بارنامه", "تاریخ فروش", "نام مشتری",
            "شرح کالا", "مقدار / وزن", "نوع قرارداد حق‌العمل", "درصد / مبلغ قرارداد",
            "واسطه‌گر / نرخ", "مبلغ فروش ناخالص", "تخفیف و برگشت",
            "مبلغ فروش خالص قبل از حق‌العمل", "مبلغ حق‌العمل", "پورسانت واسطه‌گر",
            "طلب صاحب بار پس از حق‌العمل",
        )
        title = "دفتر حق‌العمل فروشگاه"
        subtitle = "دفتر داخلی فروشگاه برای پیگیری مشتریان و فروش هر محموله؛ اطلاعات کامل در این گزارش نمایش داده می‌شود."
        totals = (
            ("تعداد ردیف‌های فروش", _digits(summary.get("entries", len(rows)))),
            ("فروش ناخالص تخصیص‌یافته", amount_text(summary.get("gross_sales_minor", totals_gross), currency)),
            ("تخفیف و برگشت", amount_text(summary.get("discount_and_returns_minor", totals_discount), currency)),
            ("فروش خالص قبل از حق‌العمل", amount_text(summary.get("net_sales_minor", totals_net), currency)),
            ("مجموع حق‌العمل", amount_text(summary.get("commission_minor", totals_commission), currency)),
            ("مجموع پورسانت واسطه‌گر", amount_text(summary.get("broker_commission_minor", totals_broker_commission), currency)),
            ("طلب صاحبان بار پس از حق‌العمل", amount_text(summary.get("owner_payable_minor", totals_payable), currency)),
            ("سود / زیان فروشگاه", amount_text(summary.get("shop_margin_minor", 0), currency)),
        )
        summary_fields = (
            ("نوع گزارش", "داخلی فروشگاه", ""),
            ("فیلتر صاحب بار", owner_label, ""),
            ("تعداد ردیف‌ها", _digits(summary.get("entries", len(rows))), ""),
            ("واحد پول", CURRENCY_TITLES.get(currency, currency), ""),
        )
        widths = ("7%", "8%", "5%", "9%", "10%", "5%", "6%", "6%", "7%", "6%", "5%", "6%", "5%", "7%", "6%")

    html_doc = _base_html(
        title, subtitle, headers, body, theme_name, landscape=True,
        totals=totals, summary_fields=summary_fields, document_type="commission_report",
    )
    if report_mode == "store" and owner_groups:
        grouped_rows = []
        for _, group in sorted(owner_groups.items(), key=lambda item: item[1]["name"]):
            grouped_rows.append("<tr>{}</tr>".format("".join(
                "<td>{}</td>".format(_safe(value)) for value in (
                    group["name"], group["owner_id"], _digits(group["entries"]),
                    amount_text(group["gross"], currency), amount_text(group["discount"], currency),
                    amount_text(group["net"], currency), amount_text(group["commission"], currency),
                    amount_text(group["payable"], currency), amount_text(group["margin"], currency),
                )
            )))
        owner_table = (
            '<section class="commission-owner-section"><h2>{}</h2>'
            '<table class="commission-owner-summary"><thead><tr>{}</tr></thead><tbody>{}</tbody></table></section>'
        ).format(
            _caption_safe("خلاصه عملکرد به تفکیک صاحب بار"),
            "".join("<th>{}</th>".format(_caption_safe(value)) for value in (
                "صاحب بار", "شناسه صاحب بار", "تعداد ردیف فروش", "فروش ناخالص", "تخفیف و برگشت",
                "فروش خالص قبل از حق‌العمل", "حق‌العمل", "طلب صاحب بار پس از حق‌العمل", "سود / زیان فروشگاه"
            )), "".join(grouped_rows),
        )
        html_doc = html_doc.replace('<section class="totals">', owner_table + '<section class="totals">', 1)

    colgroup = "<colgroup>{}</colgroup>".format("".join(
        '<col style="width:{}">'.format(width) for width in widths
    ))
    html_doc = html_doc.replace("<table><thead>", '<table class="commission-ledger">' + colgroup + "<thead>", 1)
    report_table_class = "commission-owner-report" if report_mode == "owner" else "commission-store-report"
    html_doc = html_doc.replace('class="commission-ledger"',
                                'class="commission-ledger {}"'.format(report_table_class), 1)
    palette = theme_colors(theme_name)
    html_doc = html_doc.replace("</style>", r"""
      @page { size:A4 landscape; margin:6mm 6mm 10mm; }
      body { font-size:6.7pt; }
      .header { grid-template-columns:74px minmax(0,1fr) 74px; min-height:48px; padding:3px 6px; border-bottom-width:2px; }
      .header img { max-width:65px; max-height:38px; }
      .header h1 { font-size:12pt; }
      .document-line { margin:4px 0; }
      .summary-line { grid-template-columns:repeat(auto-fit,minmax(110px,1fr)); }
      .summary-line .field { min-height:30px; padding:3px 5px; }
      .summary-line .label { font-size:6.5pt; margin-bottom:1px; }
      .summary-line strong { font-size:7pt; line-height:1.2; }
      table.commission-ledger { width:100%; table-layout:fixed; font-size:6.1pt; margin-top:3px; direction:rtl; }
      table.commission-ledger th, table.commission-ledger td { padding:3px 2px; line-height:1.22; white-space:pre-line; overflow-wrap:anywhere; word-break:normal; }
      table.commission-ledger th { font-size:5.8pt; text-align:center; vertical-align:middle; white-space:normal; }
      table.commission-ledger td { vertical-align:middle; }
      table.commission-ledger.commission-owner-report th:nth-child(11),
      table.commission-ledger.commission-owner-report td:nth-child(11),
      table.commission-ledger.commission-store-report th:nth-child(13),
      table.commission-ledger.commission-store-report td:nth-child(13),
      table.commission-ledger.commission-store-report th:nth-child(14),
      table.commission-ledger.commission-store-report td:nth-child(14) {
        white-space:nowrap !important; overflow-wrap:normal; word-break:keep-all;
      }
      .totals { display:grid; grid-template-columns:repeat(auto-fit,minmax(100px,1fr)); gap:4px; max-width:none; margin-top:5px; padding:4px; }
      .totals .total-row { border-bottom:0 !important; }
      .totals .total-row > span, .totals .total-row > strong { border:0 !important; text-decoration:none !important; }
      .total-row { display:flex; flex-direction:column; gap:2px; padding:2px 3px; font-size:6.8pt; line-height:1.25; }
      .footer, .report-footer { font-size:6.4pt; margin-top:4px; }
      .footer { position:static !important; bottom:auto !important; left:auto !important; right:auto !important; border-top:1px solid #cbd5e1; padding:3px 0 0; }
      .commission-owner-section { margin-top:5px; page-break-inside:avoid; }
      .commission-owner-section h2 { margin:0 0 3px; font-size:7.5pt; }
      table.commission-owner-summary { width:100%; table-layout:fixed; font-size:6.5pt; margin-top:2px; page-break-inside:avoid; }
      table.commission-owner-summary th, table.commission-owner-summary td { padding:2px 3px; line-height:1.2; overflow-wrap:anywhere; }
      @media print { html, body { width:100%; margin:0; padding:0; } .header, .commission-owner-section, .totals { page-break-inside:avoid; } }
    </style>""", 1)
    html_doc = html_doc.replace("</body>", "</body>")
    return html_doc

