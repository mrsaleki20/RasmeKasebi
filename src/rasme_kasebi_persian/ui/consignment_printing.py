"""Theme-aware, self-contained HTML print document for consignment receipts.

The document uses the installed browser print engine so Persian shaping and
Vazirmatn-compatible fallback rendering work without a PDF runtime dependency
on legacy Windows 7 / Python 3.8 installations. A local HTML file is opened
through the Windows file association, then the browser print dialog handles
paper output or Save as PDF.
"""
import base64
import html
import os
import re
import tempfile
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from rasme_kasebi_persian.ui.brand_assets import get_brand_asset_paths
from rasme_kasebi_persian.ui.kodkhoda_layout import theme_colors
from rasme_shared_core.consignments import TRANSPORT_LABELS
from rasme_shared_core.sales import format_cargo_mark_display, format_public_cargo_mark_display
from rasme_shared_core.financial_setup import CURRENCY_TITLES
from rasme_shared_core.persian_text import to_persian_digits, to_standard_digits, rtl_quantity_text, rtl_money_text
from rasme_shared_core.print_footer import FOOTER_TEXT, FOOTER_EXCEL_TEXT, FOOTER_CSS, footer_html
from rasme_kasebi_persian.ui.report_layout import report_layout_css, record_audit_display
from rasme_kasebi_persian.ui.language_style import translate_caption

from rasme_kasebi_persian.ui.local_printing import open_local_html_file, append_attachment_count_note
from rasme_kasebi_persian.ui.approval_printing import append_digital_approval_stamp, get_current_digital_approval


def _s(value):
    # Every visible numeral in the receipt uses Persian digits, including
    # free-text fields such as cargo marks, notes and product descriptions.
    return html.escape(to_persian_digits("" if value is None else str(value)), quote=True)


def _caption(value):
    """Translate static receipt labels while leaving stored values unchanged."""
    return _s(translate_caption(value))


def _number(value, group=False):
    raw = to_standard_digits(str(value or "")).strip().replace(",", "").replace("٬", "")
    if not raw:
        return ""
    try:
        number = Decimal(raw)
        if group and number == number.to_integral_value():
            rendered = "{:,.0f}".format(number).replace(",", "٬")
        else:
            rendered = format(number.normalize(), "f")
        return to_persian_digits(rendered)
    except (InvalidOperation, ValueError, TypeError):
        return to_persian_digits(str(value))


def _datetime_text(value):
    if not value:
        return ""
    text = str(value).strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        return to_persian_digits(parsed.strftime("%H:%M:%S"))
    except ValueError:
        return to_persian_digits(text.replace("T", " ")[:19])


def _read_data_uri(path):
    try:
        data = Path(path).read_bytes()
        return "data:image/png;base64," + base64.b64encode(data).decode("ascii")
    except (OSError, TypeError, ValueError):
        return ""


def _field(label, value, class_name=""):
    if value is None or str(value).strip() == "":
        return ""
    cls = "field" + (" " + class_name if class_name else "")
    return '<div class="{}"><span class="label">{}</span><strong>{}</strong></div>'.format(
        cls, _caption(label), _s(value)
    )


def _cost_details(cost, currency_title):
    mode = translate_caption(cost.get("calculation_mode") or "مبلغ ثابت")
    input_value = _number(cost.get("input_value"))
    if mode == "درصد":
        basis = _number(cost.get("calculation_basis"), group=True)
        calculation = "{}٪ از مبلغ مبنای {}".format(
            input_value, rtl_money_text(basis, currency_title)
        )
    else:
        calculation = "مبلغ ثابت {}".format(
            rtl_money_text(_number(cost.get("input_value"), group=True), currency_title)
        )
    payer = translate_caption(cost.get("actual_payer_type") or "—")
    bearer = translate_caption(cost.get("bearer_mode") or "—")
    if bearer == "مشترک":
        if cost.get("allocation_mode") == "مبلغ ثابت":
            split = "{} {} | فروشگاه: {}".format(translate_caption("صاحب بار"),
                rtl_money_text(_number(cost.get("owner_share_amount"), group=True), currency_title),
                rtl_money_text(_number(cost.get("shop_share_amount"), group=True), currency_title),
            )
        else:
            split = "{}: {}٪ | فروشگاه: {}٪".format(translate_caption("صاحب بار"),
                _number(cost.get("owner_share_percent")),
                _number(cost.get("shop_share_percent")),
            )
    else:
        split = "کل هزینه بر عهده {}".format(bearer)
    return calculation, payer, bearer, split


def build_receipt_html(item, theme_name="ذغالی و طلایی", base_currency="", user_display_name_resolver=None, digital_acknowledgement=None):
    """Return a complete print-ready A4 landscape HTML document."""
    colors = theme_colors(theme_name)
    currency_title = CURRENCY_TITLES.get(base_currency, "")
    assets = get_brand_asset_paths(theme_name)
    product_path = assets["rasme_header_theme"]
    company_uri = _read_data_uri(assets["company_header_theme"])
    product_uri = _read_data_uri(product_path)
    from rasme_kasebi_persian.ui.font_asset import resolve_vazirmatn_font_path
    font_path = resolve_vazirmatn_font_path()
    font_uri = ""
    try:
        font_uri = base64.b64encode(font_path.read_bytes()).decode("ascii")
    except OSError:
        pass

    number = to_persian_digits(item.get("document_no", ""))
    date_text = to_persian_digits(item.get("jalali_date", ""))
    status = item.get("status", "")
    owner = item.get("owner_name_snapshot", "")
    identity = item.get("owner_identity_snapshot", "")
    warehouse = item.get("warehouse_name_snapshot", "")

    # Document number belongs in the same metadata grid as the date/status.
    # Keeping it here removes the visually oversized, detached top box.
    summary_fields = [
        _field("شماره محموله داخلی", number, "document-number"),
        _field("تاریخ محموله", date_text),
        _field("وضعیت رسید", status, "status-field"),
        _field("ساعت تأیید", _datetime_text(item.get("confirmed_at"))),
    ]
    actor_name, registration_time = record_audit_display(item, user_display_name_resolver)
    summary_fields.extend((
        _field("نام کاربر ثبت‌کننده", actor_name),
        _field("تاریخ و ساعت ثبت", registration_time),
    ))
    if item.get("waybill_reference_no"):
        summary_fields.insert(1, _field("شماره بارنامه مرجع", to_persian_digits(item.get("waybill_reference_no"))))
    if item.get("cancelled_at"):
        summary_fields.append(_field("ساعت لغو", _datetime_text(item.get("cancelled_at")), "status-field"))
    fields = [
        _field("صاحب بار", owner),
        _field("شناسه صاحب بار", to_persian_digits(identity)),
        _field("انبار مقصد", warehouse),
    ]

    lines = list(item.get("lines") or ())
    net_values = []
    line_rows = []
    for index, line in enumerate(lines, start=1):
        net = line.get("net_weight_kg")
        if net not in (None, ""):
            try:
                net_values.append(Decimal(to_standard_digits(str(net))))
            except (InvalidOperation, ValueError):
                pass
        base_quantity = rtl_quantity_text(
            _number(line.get("base_quantity")), line.get("base_unit_name_snapshot", "")
        ).strip()
        product_name = line.get("product_name_snapshot", "")
        product_code = line.get("product_code_snapshot", "")
        # Table's visual right-to-left order: row, product code, product name.
        cells = (
            to_persian_digits(index),
            _s(product_code),
            _s(product_name),
            _s(format_public_cargo_mark_display(line.get("cargo_mark", ""))),
            _s(line.get("grade", "")),
            _s(_number(line.get("delivered_quantity"))),
            _s(line.get("delivery_unit_name_snapshot", "")),
            _s(_number(line.get("gross_weight_kg"))),
            _s(_number(line.get("container_weight_kg"))),
            _s(_number(net)),
            '<span class="rtl-quantity" dir="rtl">{}</span>'.format(_s(base_quantity)),
            _s(translate_caption(line.get("commission_mode") if line.get("commission_mode") else "بدون قرارداد"))
            + (" — " + _s(line.get("commission_value")) if line.get("commission_value") else ""),
        )
        line_rows.append("<tr>{}</tr>".format("".join("<td>{}</td>".format(cell) for cell in cells)))

    net_total = sum(net_values, Decimal("0")) if net_values else None
    cost_rows = []
    total_cost = 0
    costs = list(item.get("transport_costs") or ())
    route_order = {"to_depot": 0, "depot_to_warehouse": 1}
    costs.sort(key=lambda cost: route_order.get(cost.get("leg_code"), 99))
    for cost in costs:
        amount = int(cost.get("total_amount") or 0)
        total_cost += amount
        calculation, payer, bearer, split = _cost_details(cost, currency_title)
        cost_rows.append("<tr>{}</tr>".format("".join("<td>{}</td>".format(_s(value)) for value in (
            translate_caption(TRANSPORT_LABELS.get(cost.get("leg_code"), cost.get("leg_code", ""))),
            calculation,
            rtl_money_text(_number(cost.get("total_amount"), group=True), currency_title),
            payer,
            bearer,
            split,
            cost.get("notes", ""),
        ))))

    empty_line = '<tr><td colspan="12" class="empty">{}</td></tr>'.format(_caption("ردیفی برای نمایش ثبت نشده است"))
    empty_cost = '<tr><td colspan="7" class="empty">{}</td></tr>'.format(_caption("هزینه‌ای برای این رسید ثبت نشده است"))
    general_notes = item.get("notes", "")
    cancel_html = ""
    if item.get("cancellation_reason"):
        cancel_html = '<section class="cancel"><b>{}</b> {}</section>'.format(
            _caption("علت لغو سند:"), _s(item.get("cancellation_reason"))
        )
    notes_html = ""
    if general_notes:
        notes_html = '<section class="section notes"><h2>{}</h2><p>{}</p></section>'.format(
            _caption("توضیحات محموله"), _s(general_notes)
        )

    css = """
    @page { size: A4 landscape; margin: 11mm; }
    @font-face { font-family: Vazirmatn; src: url(data:font/ttf;base64,%%FONT%%) format('truetype'); }
    * { box-sizing: border-box; }
    html, body { margin:0; padding:0; direction:rtl; color:%%TEXT%%; background:#fff;
      font-family:Vazirmatn, Tahoma, sans-serif; font-size:9pt; }
    body { -webkit-print-color-adjust:exact; print-color-adjust:exact; }
    .brandbar { direction:ltr; display:grid; grid-template-columns:88px 1fr 88px; align-items:center;
      min-height:66px; border:1px solid %%BORDER%%; border-bottom:3px solid %%ACCENT%%; padding:5px 9px; }
    .brandbar img { max-width:82px; max-height:54px; object-fit:contain; }
    .brandbar .title { direction:rtl; text-align:center; color:%%NAVY%%; font-weight:bold; font-size:15pt; }
    .document-line { display:block; margin:7px 0; width:100%; }
    .summary-line { width:100%; min-width:0; display:grid; grid-template-columns:repeat(auto-fit,minmax(115px,1fr));
      border:1px solid %%BORDER%%; border-radius:2px; overflow:hidden; }
    .summary-line .field { min-width:0; border-left:1px solid %%BORDER%%; padding:6px 8px; overflow-wrap:anywhere; min-height:47px; }
    .summary-line .document-number strong { color:%%ACCENT%%; font-size:10pt; }
    .field .label { display:block; direction:rtl; unicode-bidi:isolate; text-align:right; color:%%MUTED%%; font-size:8pt; margin-bottom:3px; }
    .field strong { display:block; font-size:9pt; font-weight:bold; }
    .section { margin-top:7px; border:1px solid %%BORDER%%; padding:0 6px 6px; page-break-inside:avoid; width:100%; }
    h2 { margin:0 -6px 5px; padding:5px 8px; background:%%ACCENT_SOFT%%; color:%%NAVY%%; font-size:9.5pt; border-bottom:1px solid %%BORDER%%; }
    .fields { display:grid; grid-template-columns:repeat(3,1fr); gap:0 10px; }
    .fields .field { padding:5px 4px; border-bottom:0; }
    .status-field strong { color:%%ACCENT%%; }
    table { width:100%; border-collapse:collapse; table-layout:auto; direction:rtl; font-size:8pt; }
    thead { display:table-header-group; }
    tr { page-break-inside:avoid; }
    th { background:%%ACCENT_SOFT%%; color:%%NAVY%%; font-weight:bold; border:1px solid %%GRID%%; padding:5px 4px; }
    td { border:1px solid %%GRID%%; padding:4px 4px; vertical-align:middle; }
    .rtl-quantity { display:block; width:100%; direction:rtl; unicode-bidi:plaintext; text-align:right; white-space:nowrap; }
    tbody tr:nth-child(even) { background:%%ROW%%; }
    .empty { color:%%MUTED%%; text-align:center; padding:12px; }
    .totals { display:flex; gap:8px; margin-top:7px; flex-wrap:wrap; }
    .total-chip { background:%%ACCENT_SOFT%%; border:1px solid %%BORDER%%; padding:6px 10px; font-weight:bold; }
    .cancel { border:1px solid #C84B43; background:#FCECEC; color:#9D2525; padding:7px 9px; margin-top:8px; }
    .section p { margin:4px 2px; line-height:1.7; white-space:pre-wrap; }
    .footer { direction:ltr; unicode-bidi:isolate; text-align:center; color:%%MUTED%%; font-size:7pt; border-top:1px solid %%BORDER%%; padding-top:5px; margin-top:8px; }
    @media screen { body { margin:10px; } .page { max-width:1200px; margin:auto; } }
    @media (max-width:800px) { .summary-line { grid-template-columns:repeat(auto-fit,minmax(105px,1fr)); } .summary-line .field { padding:5px; } }
    """
    css += FOOTER_CSS
    values = {
        "%%FONT%%": font_uri,
        "%%TEXT%%": colors["text"], "%%BORDER%%": colors["border"],
        "%%ACCENT%%": colors["accent"], "%%ACCENT_SOFT%%": colors["accent_soft"],
        "%%NAVY%%": colors["navy"], "%%MUTED%%": colors["muted"],
        "%%GRID%%": colors["grid"], "%%ROW%%": colors.get("row_alt", colors["surface"]),
    }
    for key, value in values.items():
        css = css.replace(key, value)
    # Receipt remains the canonical document design; shared rules ensure that
    # every other invoice/report mirrors this exact header, metadata grid and table.
    css += report_layout_css(colors, font_uri, orientation="landscape")

    template = """<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>{css}</style></head><body>
<div class="page" data-rasme-document-type="consignment_receipt">
<header class="brandbar">
  <img src="{company}" alt="ALMAS GROUP"><div class="title">{page_title}</div>
  <img src="{product}" alt="Rasme Kasebi">
</header>
<div class="document-line"><div class="summary-line">{summary_fields}</div></div>
<section class="section"><h2>{details_title}</h2><div class="fields">{fields}</div></section>
<section class="section"><h2>{items_title}</h2>
<table><thead><tr>
<th>{line_number_label}</th><th>{product_code_label}</th><th>{product_name_label}</th><th>{cargo_mark_label}</th><th>{grade_label}</th><th>{delivered_quantity_label}</th><th>{delivery_unit_label}</th><th>{gross_label}</th><th>{tare_label}</th><th>{net_label}</th><th>{base_label}</th><th>{commission_label}</th>
</tr></thead><tbody>{line_rows}</tbody></table>
<div class="totals"><span class="total-chip">{line_count_label} {line_count}</span><span class="total-chip">{net_total_label} {net_total}</span></div>
</section>
<section class="section"><h2>{transport_title}</h2>
<table><thead><tr><th>{route_label}</th><th>{calculation_label}</th><th>{final_cost_label}</th><th>{payer_label}</th><th>{bearer_label}</th><th>{share_label}</th><th>{transport_notes_label}</th></tr></thead>
<tbody>{cost_rows}</tbody></table><div class="totals"><span class="total-chip">{total_transport_label} {total_cost} {currency_label}</span></div>
</section>
{notes_html}{cancel_html}
{footer_html}
</div><script>window.addEventListener('load', function(){{setTimeout(function(){{window.print();}}, 350);}});</script>
</body></html>"""
    html_document = template.format(
        title=_caption("رسید محموله ") + _s(number), page_title=_caption("رسید تحویل محموله امانی"),
        css=css,
        company=company_uri, product=product_uri,
        summary_fields="".join(summary_fields), fields="".join(fields),
        details_title=_caption("مشخصات محموله و طرف‌حساب"), items_title=_caption("اقلام تحویل‌شده"),
        line_number_label=_caption("ردیف"), product_code_label=_caption("کد کالا"), product_name_label=_caption("نام کالا"),
        commission_label=_caption("قرارداد حق‌العمل"),
        cargo_mark_label=_caption("علامت بار"), grade_label=_caption("درجه / کیفیت"),
        delivered_quantity_label=_caption("مقدار تحویلی"), delivery_unit_label=_caption("واحد تحویل"),
        gross_label=_caption("وزن ناخالص اظهار شده توسط صاحب بار (کیلوگرم)"),
        tare_label=_caption("وزن هر ظرف (کیلوگرم)"),
        net_label=_caption("وزن خالص اظهار شده توسط صاحب بار (کیلوگرم)"),
        base_label=_caption("مقدار قابل ثبت در موجودی"),
        line_rows="".join(line_rows) or empty_line,
        line_count_label=_caption("تعداد ردیف کالا"), line_count=to_persian_digits(len(lines)),
        net_total_label=_caption("جمع وزن خالص:"),
        net_total=(
            '<span class="rtl-quantity" dir="rtl">{}</span>'.format(
                _s(rtl_quantity_text(_number(net_total), "کیلوگرم"))
            ) if net_total is not None else _caption("ثبت نشده")
        ),
        transport_title=_caption("هزینه‌های حمل دو مسیر"), route_label=_caption("مسیر حمل"),
        calculation_label=_caption("روش محاسبه"), final_cost_label=_s(translate_caption("هزینه نهایی ({})").format(currency_title)),
        payer_label=_caption("پرداخت‌کننده"), bearer_label=_caption("هزینه نهایی با"),
        share_label=_caption("تقسیم سهم"), transport_notes_label=_caption("توضیحات"),
        cost_rows="".join(cost_rows) or empty_cost,
        total_transport_label=_caption("جمع هزینه حمل:"), total_cost=_number(total_cost, group=True),
        currency_label=_s(currency_title), notes_html=notes_html, cancel_html=cancel_html,
        footer_html=footer_html(),
    )
    return append_digital_approval_stamp(html_document, digital_acknowledgement)

def open_receipt_print_dialog(item, theme_name="ذغالی و طلایی", base_currency="", attachment_service=None,
                              user_display_name_resolver=None, parent=None):
    """Write a temporary, self-contained HTML document and open browser print."""
    directory = Path(tempfile.gettempdir()) / "RasmeKasebi" / "print"
    directory.mkdir(parents=True, exist_ok=True)
    safe_number = re.sub(r"[^A-Za-z0-9_-]+", "_", str(item.get("document_no") or "receipt"))
    path = directory / "receipt_{}.html".format(safe_number)
    approval_root = parent.winfo_toplevel() if parent is not None else None
    approval = get_current_digital_approval(approval_root, "consignment", item) if approval_root is not None else None
    path.write_text(build_receipt_html(item, theme_name, base_currency=base_currency,
                                        user_display_name_resolver=user_display_name_resolver,
                                        digital_acknowledgement=approval), encoding="utf-8")
    append_attachment_count_note(path, attachment_service, "consignment", item.get("id"), "رسید محموله")
    opened = open_local_html_file(path)
    return str(path), bool(opened)
