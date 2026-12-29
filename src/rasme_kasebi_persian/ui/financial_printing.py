"""Printable Persian receipts and invoice financial history."""
import base64
import html
import tempfile
import uuid
from pathlib import Path

from rasme_kasebi_persian.ui.local_printing import open_local_html_file, append_attachment_count_note
from rasme_kasebi_persian.ui.language_style import translate_caption
from rasme_shared_core.financial_setup import CURRENCY_TITLES
from rasme_shared_core.persian_text import to_persian_digits, to_standard_digits, rtl_money_text
from rasme_kasebi_persian.ui.report_layout import (
    report_layout_css, metadata_grid_html, escape_report_text, record_audit_fields, record_audit_display,
)
from rasme_kasebi_persian.ui.brand_assets import get_brand_asset_paths


def _e(value):
    return html.escape(str(value if value not in (None, "") else "—"), quote=True)


def _caption(value):
    """Escape a static label after applying the selected display-language style."""
    return _e(translate_caption(value))


def _fa(value):
    """Render ordinary content with Persian digits, including mixed RTL text."""
    if value in (None, ""):
        return "—"
    return to_persian_digits(str(value))


def _document_id(value):
    """Keep document identifiers in Latin digits, regardless of stored form.

    Ordinary dates, amounts, quantities and descriptive numbers are Persian in
    printed financial reports. Only actual document identifiers use Latin
    digits so they can be searched and reconciled exactly against the ledger.
    """
    if value in (None, ""):
        return "—"
    return to_standard_digits(str(value))


def _font_data():
    from rasme_kasebi_persian.ui.font_asset import resolve_vazirmatn_font_path
    path = resolve_vazirmatn_font_path()
    try:
        return base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError:
        return ""


def _money_number(amount):
    """Format only the numeric portion for a dedicated amount column."""
    try:
        value = "{:,.0f}".format(int(amount or 0)).replace(",", "٬")
    except (TypeError, ValueError):
        value = "0"
    return to_persian_digits(value)


def _currency_title(currency):
    return _fa(CURRENCY_TITLES.get(currency, currency or "IRT"))


def _money(amount, currency):
    """Render money as one RTL text run for non-tabular legacy summaries."""
    return rtl_money_text(_money_number(amount), _currency_title(currency))


def _document(title, subtitle, rows, filename, attachment_service=None, entity_type=None, entity_id=None,
              open_preview=True):
    body_rows = "".join("<tr><th>{}</th><td>{}</td></tr>".format(_caption(k), _e(v)) for k, v in rows)
    font = _font_data()
    html_template = """<!doctype html><html lang='fa' dir='rtl'><head><meta charset='utf-8'><title>{title}</title>
<style>@page{{size:A4 portrait;margin:14mm}}@font-face{{font-family:Vazirmatn;src:url(data:font/ttf;base64,{font}) format('truetype')}}
*{{box-sizing:border-box}}body{{direction:rtl;font-family:Vazirmatn,Tahoma,sans-serif;color:#202b3c;font-size:11pt}}h1{{font-size:17pt;text-align:center;color:#17365d;border-bottom:3px solid #259e9a;padding:0 0 12px}}.sub{{text-align:center;color:#526477;margin:12px 0 20px}}table{{width:100%;border-collapse:collapse}}th,td{{border:1px solid #cbd5e1;padding:9px;text-align:right;line-height:1.7}}th{{width:30%;background:#edf3f8;color:#17365d}}tr:nth-child(even) td{{background:#f8fafc}}.foot{{margin-top:24px;border-top:1px solid #cbd5e1;padding-top:8px;text-align:center;color:#64748b;font-size:9pt}}@media screen{{body{{max-width:900px;margin:20px auto;padding:24px;box-shadow:0 2px 18px #0002}}}}</style></head>
<body><h1>{title}</h1><div class='sub'>{subtitle}</div><table>{rows}</table><div class='foot'>{footer} | {filename}</div><script>window.addEventListener('load',function(){{setTimeout(function(){{window.print()}},350)}});</script></body></html>"""
    html_doc = html_template.format(title=_caption(title), subtitle=_e(subtitle), font=font,
                                   rows=body_rows, footer=_e("رسم کاسبی · گزارش چاپی"), filename=_e(filename))
    path = Path(tempfile.gettempdir()) / "RasmeKasebi" / "print" / ("financial_{}.html".format(uuid.uuid4().hex[:12]))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html_doc, encoding="utf-8")
    append_attachment_count_note(path, attachment_service, entity_type, entity_id, title)
    if open_preview:
        open_local_html_file(path)
    return str(path)


def print_cash_receipt(transaction, attachment_service=None, user_display_name_resolver=None, theme_name="ذغالی و طلایی", open_preview=True):
    """Print a themed, branded receipt/payment voucher using the shared report-page frame."""
    is_receipt = transaction.get("transaction_type") == "receipt"
    kind = translate_caption("رسید دریافت" if is_receipt else "رسید پرداخت")
    currency = transaction.get("currency_code") or "IRT"
    allocations = transaction.get("allocations") or []
    components = transaction.get("components") or []
    if components:
        component_rows = []
        component_titles = {
            "cash": "نقدی در صندوق", "bank_transfer": "واریز به حساب بانکی",
            "card_terminal": "کارت‌خوان", "cheque_received": "چک دریافتی",
            "cheque_issued": "چک صادرشده", "cheque_transfer": "واگذاری چک قبلی",
        }
        component_html_rows = []
        for index, item in enumerate(components, 1):
            detail_html = escape_report_text(_fa(item.get("account_title_snapshot") or "—"))
            if item.get("cheque_number_snapshot"):
                detail_parts = [
                    "{} <span class='document-id-inline' dir='ltr'>{}</span>".format(escape_report_text(translate_caption("شماره")),
                        escape_report_text(_document_id(item.get("cheque_number_snapshot"))))
                ]
                if item.get("bank_name_snapshot"):
                    detail_parts.append(escape_report_text(_fa(item.get("bank_name_snapshot"))))
                if item.get("sayadi_id_snapshot"):
                    detail_parts.append("{} <span class='document-id-inline' dir='ltr'>{}</span>".format(escape_report_text(translate_caption("شناسه صیادی")),
                        escape_report_text(_document_id(item.get("sayadi_id_snapshot")))))
                detail_html = " · ".join(detail_parts)
            component_currency = item.get("currency_code") or currency
            component_html_rows.append("<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                escape_report_text(to_persian_digits(index)),
                escape_report_text(_fa(translate_caption(component_titles.get(item.get("component_type"), item.get("component_type"))))),
                detail_html,
                escape_report_text(_money_number(item.get("amount_minor"))),
                escape_report_text(_currency_title(component_currency)),
            ))
        component_html = "".join(component_html_rows)
    else:
        # Backward-compatible print for historical one-method receipts.
        method_title = {"cash": "نقدی", "card_terminal": "کارت‌خوان", "bank_transfer": "واریز بانکی", "other": "سایر روش‌ها"}.get(
            transaction.get("method_code"), transaction.get("method_code"))
        component_html = "<tr><td>۱</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            escape_report_text(_fa(translate_caption(method_title))),
            escape_report_text(_fa(transaction.get("financial_account_title_snapshot"))),
            escape_report_text(_money_number(transaction.get("amount_minor"))),
            escape_report_text(_currency_title(currency)))

    allocation_rows = "".join("<tr><td>{}</td><td>{}</td><td>{}</td></tr>".format(
        escape_report_text(_document_id(row.get("document_no_snapshot"))),
        escape_report_text(_money_number(row.get("amount_minor"))),
        escape_report_text(_currency_title(row.get("currency_code") or currency))) for row in allocations)
    if not allocation_rows:
        allocation_rows = '<tr><td colspan="3" class="empty">{}</td></tr>'.format(_caption("بدون تخصیص فاکتوری"))

    transaction_id = str(transaction.get("id") or "")
    lifecycle_type = str(transaction.get("lifecycle_event_type") or "")
    lifecycle_source_id = str(transaction.get("lifecycle_source_transaction_id") or "")
    lifecycle_replacement_id = str(transaction.get("lifecycle_replacement_transaction_id") or "")
    if lifecycle_type == "deleted" and lifecycle_source_id == transaction_id:
        transaction_status_label = "حذف‌شده / غیرفعال در حسابداری"
    elif lifecycle_type == "edited" and lifecycle_source_id == transaction_id:
        transaction_status_label = "جایگزین‌شده / غیرفعال در حسابداری"
    elif lifecycle_type == "edited" and lifecycle_replacement_id == transaction_id:
        transaction_status_label = "نسخهٔ جایگزین فعال"
    elif lifecycle_type == "edit_failed" and lifecycle_replacement_id == transaction_id:
        transaction_status_label = "نسخهٔ بازیابی‌شده فعال"
    else:
        transaction_status_label = "قطعی" if transaction.get("status") == "posted" else "اصلاح‌شده"
    transaction_status_label = translate_caption(transaction_status_label)
    metadata_fields = [
        ("شماره سند", _document_id(transaction.get("transaction_no")), "document-number"),
        ("تاریخ سند", _fa(transaction.get("jalali_date"))),
        ("طرف حساب", _fa(transaction.get("party_name_snapshot") or "هزینه")),
        ("مبلغ کل", _money_number(transaction.get("amount_minor"))),
        ("واحد پول", _currency_title(currency)),
        ("وضعیت", transaction_status_label, "status-field"),
    ]
    expense_title = str(transaction.get("expense_account_title_snapshot") or "").strip()
    if expense_title:
        metadata_fields.append(("سرفصل هزینه / بابت", _fa(expense_title)))
    actor_name, registration_time = record_audit_display(transaction, user_display_name_resolver)
    metadata_fields.extend((
        ("نام کاربر ثبت‌کننده", actor_name),
        ("تاریخ و ساعت ثبت", registration_time),
    ))
    lifecycle_notice = ""
    lifecycle_events = list(transaction.get("lifecycle_events") or ())
    lifecycle_notice_rows = []
    for lifecycle_event in lifecycle_events:
        event_type = str(lifecycle_event.get("event_type") or "")
        event_actor = str(lifecycle_event.get("actor_user_id") or "")
        try:
            event_actor_name = str(user_display_name_resolver(event_actor) or event_actor) if callable(user_display_name_resolver) else (event_actor or "کاربر ثبت‌شده")
        except Exception:
            event_actor_name = event_actor or "کاربر ثبت‌شده"
        event_time = str(lifecycle_event.get("occurred_at") or "")
        try:
            from rasme_kasebi_persian.core.jalali import format_local_jalali_datetime
            event_time = format_local_jalali_datetime(event_time, include_seconds=True) or "زمان نامشخص"
        except Exception:
            event_time = event_time or "زمان نامشخص"
        event_reason = str(lifecycle_event.get("reason") or "بدون دلیل ثبت‌شده")
        source_no = str(lifecycle_event.get("source_transaction_no") or "")
        replacement_no = str(lifecycle_event.get("replacement_transaction_no") or "")
        if event_type == "deleted":
            event_title = translate_caption("سند {} حذف منطقی شده و در حسابداری فعال نیست.").format(_document_id(source_no) or "—")
            event_extra = translate_caption("حذف‌کننده: {} · زمان حذف: {} · دلیل: {}").format(event_actor_name, event_time, event_reason)
        elif event_type == "edited":
            event_title = translate_caption("سند {} با نسخهٔ {} جایگزین شده است.").format(
                _document_id(source_no) or "—", _document_id(replacement_no) or "ثبت‌نشده")
            event_extra = translate_caption("ویرایش‌کننده: {} · زمان: {} · دلیل: {}").format(event_actor_name, event_time, event_reason)
        else:
            event_title = translate_caption("در ویرایش سند {} خطا رخ داده است.").format(_document_id(source_no) or "—")
            event_extra = translate_caption("کاربر: {} · زمان: {} · نسخهٔ بازیابی: {} · دلیل: {}").format(
                event_actor_name, event_time, _document_id(replacement_no) or "ثبت‌نشده", event_reason)
        lifecycle_notice_rows.append(
            "<div><strong>{}</strong><span>{}</span></div>".format(
                escape_report_text(_fa(event_title)), escape_report_text(_fa(event_extra)))
        )
    if lifecycle_notice_rows:
        lifecycle_notice = "<section class='lifecycle-warning'><strong>{}</strong>{}</section>".format(
            _caption("سابقهٔ چرخه و زنجیرهٔ سند"), "".join(lifecycle_notice_rows))
    metadata = metadata_grid_html(metadata_fields, escape=escape_report_text)
    # Print colors are mapped from the currently selected in-app theme rather
    # than hard-coded, so receipts stay consistent with other branded reports.
    from rasme_kasebi_persian.ui.kodkhoda_layout import theme_colors
    theme_palette = theme_colors(theme_name)
    palette = {key: theme_palette.get(key, fallback) for key, fallback in {
        "text": "#243447", "border": "#B8C8D8", "accent": "#269C98",
        "navy": "#17365D", "muted": "#64748B", "grid": "#CFD8E3",
        "accent_soft": "#EAF3F6", "row_alt": "#F7FAFC", "surface": "#FFFFFF",
    }.items()}
    css = report_layout_css(palette, _font_data(), orientation="portrait")
    css += """
    .document-id-inline { display:inline-block; direction:ltr; unicode-bidi:isolate; font-variant-numeric:tabular-nums; }
    .receipt-header { margin-bottom:8px; background:%(surface)s; border:1px solid %(border)s;
      border-bottom:3px solid %(accent)s; border-radius:4px; }
    .receipt-header .title { direction:rtl; text-align:center; min-width:0; }
    .receipt-header h1 { color:%(navy)s; font-size:16pt; margin:2px 0 4px; }
    .receipt-header p { color:%(muted)s; font-size:8pt; margin:0; }
    .signature-grid { display:grid; grid-template-columns:1fr 1fr; gap:12px; margin-top:18px; }
    .signature-box { border:1px solid %(border)s; border-radius:4px; min-height:100px; padding:9px 11px; page-break-inside:avoid; background:%(surface)s; }
    .signature-box h3 { margin:0 0 9px; padding-bottom:5px; color:%(navy)s; font-size:9pt; border-bottom:1px solid %(grid)s; }
    .signature-line { margin-top:13px; border-bottom:1px dotted %(muted)s; height:17px; color:%(muted)s; font-size:7.5pt; }
    .signature-caption { color:%(muted)s; font-size:7pt; margin-top:3px; }
    .receipt-summary { margin-top:8px; border:1px solid %(border)s; border-radius:4px; padding:8px 10px; background:%(accent_soft)s; }
    .lifecycle-warning { margin:8px 0; border:2px solid %(accent)s; border-radius:4px; padding:9px 11px; background:%(accent_soft)s; color:%(navy)s; font-size:9pt; }
    .lifecycle-warning strong { display:block; margin-bottom:4px; }
    .lifecycle-warning div { margin-top:4px; padding-top:4px; border-top:1px solid %(border)s; }
    .lifecycle-warning span { display:block; margin-top:2px; }
    """ % palette
    # Header image data is embedded, keeping the print page self-contained/offline.
    brand_assets = get_brand_asset_paths(theme_name)
    product_path = brand_assets["rasme_header_theme"]
    def _image_data_uri(image_path):
        try:
            return "data:image/png;base64," + base64.b64encode(Path(image_path).read_bytes()).decode("ascii")
        except (OSError, TypeError, ValueError):
            return ""
    company_image = _image_data_uri(brand_assets.get("company_header_theme"))
    product_image = _image_data_uri(product_path)
    from_name = "طرف حساب / تحویل‌دهنده" if is_receipt else "نماینده فروشگاه / تحویل‌دهنده"
    to_name = "نماینده فروشگاه / تحویل‌گیرنده" if is_receipt else "طرف حساب / تحویل‌گیرنده"
    html_doc = """<!doctype html><html lang='fa' dir='rtl'><head><meta charset='utf-8'><title>{title}</title><style>{css}</style></head>
<body>
<header class='brandbar receipt-header'><img src='{company_image}' alt='ALMAS GROUP'><div class='title'><h1>{title}</h1><p>{cash_header_subtitle}</p></div><img src='{product_image}' alt='رسم کاسبی'></header>
{lifecycle_notice}
{metadata}
<section class='report-section'><h2>{component_heading}</h2>
<table><thead><tr><th>{row_label}</th><th>{method_label}</th><th>{account_or_cheque_label}</th><th>{amount_label}</th><th>{currency_label}</th></tr></thead><tbody>{components}</tbody></table></section>
<section class='report-section'><h2>{allocation_heading}</h2>
<table><thead><tr><th>{document_number_label}</th><th>{allocation_amount_label}</th><th>{currency_label}</th></tr></thead><tbody>{allocations}</tbody></table></section>
<section class='report-section'><h2>{description_label}</h2><div class='note'>{description}</div><div class='totals'><span class='total-chip'>{tracking_label}: {reference}</span></div></section>
<div class='signature-grid'>
<div class='signature-box'><h3>{from_name}</h3><div class='signature-line'></div><div class='signature-caption'>{full_name_label}</div><div class='signature-line'></div><div class='signature-caption'>{signature_date_label}</div></div>
<div class='signature-box'><h3>{to_name}</h3><div class='signature-line'></div><div class='signature-caption'>{full_name_label}</div><div class='signature-line'></div><div class='signature-caption'>{signature_date_label}</div></div>
</div>
<div class='report-footer'>Rasme Kasebi · {document_no}</div>
<script>window.addEventListener('load',function(){{setTimeout(function(){{window.print()}},350)}});</script>
</body></html>""".format(
        title=escape_report_text(kind), css=css, metadata=metadata,
        cash_header_subtitle=_caption("رسید رسمی مالی · رسم کاسبی"),
        component_heading=_caption("تفکیک روش‌های دریافت / پرداخت"),
        row_label=_caption("ردیف"), method_label=_caption("روش"),
        account_or_cheque_label=_caption("حساب یا مشخصات چک"), amount_label=_caption("مبلغ"),
        currency_label=_caption("واحد پول"), allocation_heading=_caption("تخصیص به اسناد"),
        document_number_label=_caption("شماره فاکتور / سند"),
        allocation_amount_label=_caption("مبلغ تخصیص"), description_label=_caption("توضیحات"),
        tracking_label=_caption("شماره پیگیری"), full_name_label=_caption("نام و نام خانوادگی"),
        signature_date_label=_caption("امضا و تاریخ"),
        lifecycle_notice=lifecycle_notice,
        company_image=company_image, product_image=product_image,
        components=component_html, allocations=allocation_rows,
        description=escape_report_text(_fa(transaction.get("description") or expense_title or "—")),
        reference=escape_report_text(_fa(transaction.get("reference_no"))),
        from_name=_caption(from_name), to_name=_caption(to_name),
        document_no=escape_report_text(_document_id(transaction.get("transaction_no"))),
    )
    path = Path(tempfile.gettempdir()) / "RasmeKasebi" / "print" / ("financial_{}.html".format(uuid.uuid4().hex[:12]))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html_doc, encoding="utf-8")
    entity_type = "financial_receipt" if is_receipt else "financial_payment"
    append_attachment_count_note(path, attachment_service, entity_type, transaction.get("id"), kind)
    if open_preview:
        open_local_html_file(path)
    return str(path)


def print_accounting_journal(journal, attachment_service=None, user_display_name_resolver=None,
                             theme_name="ذغالی و طلایی", open_preview=True):
    """Print the exact selected accounting journal as a branded, theme-aware voucher."""
    journal = dict(journal or {})
    currency = journal.get("currency_code") or "IRT"
    lines = list(journal.get("lines") or ())
    row_html = []
    total_debit = 0
    total_credit = 0
    for index, line in enumerate(lines, 1):
        debit = int(line.get("debit_minor") or 0)
        credit = int(line.get("credit_minor") or 0)
        total_debit += debit
        total_credit += credit
        row_html.append("<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            escape_report_text(to_persian_digits(index)),
            escape_report_text(_fa(line.get("account_code") or "—")),
            escape_report_text(_fa(line.get("account_name") or "—")),
            escape_report_text(_fa(line.get("party_name_snapshot") or "—")),
            escape_report_text(_fa(line.get("description") or "—")),
            escape_report_text(_money_number(debit)),
            escape_report_text(_money_number(credit)),
        ))
    if not row_html:
        row_html = ['<tr><td colspan="7" class="empty">{}</td></tr>'.format(_caption("برای این سند ردیفی ثبت نشده است."))]

    actor_name, registration_time = record_audit_display(journal, user_display_name_resolver)
    status = translate_caption("قطعی" if journal.get("status") == "posted" else ("اصلاح‌شده" if journal.get("status") == "reversed" else "پیش‌نویس"))
    metadata = metadata_grid_html([
        ("شماره سند", _document_id(journal.get("journal_no")), "document-number"),
        ("تاریخ شمسی", _fa(journal.get("jalali_date"))),
        ("شرح سند", _fa(journal.get("description") or "—")),
        ("وضعیت", status, "status-field"),
        ("واحد پول", _currency_title(currency)),
        ("ثبت‌کننده", actor_name),
        ("تاریخ و ساعت ثبت", registration_time),
        ("نوع مرجع", _fa(journal.get("source_type") or "سند دستی")),
        ("شماره مرجع", _document_id(journal.get("source_document_no_snapshot"))),
    ], escape=escape_report_text)

    from rasme_kasebi_persian.ui.kodkhoda_layout import theme_colors
    colors = theme_colors(theme_name)
    palette = {key: colors.get(key, fallback) for key, fallback in {
        "text": "#243447", "border": "#B8C8D8", "accent": "#269C98",
        "navy": "#17365D", "muted": "#64748B", "grid": "#CFD8E3",
        "accent_soft": "#EAF3F6", "row_alt": "#F7FAFC", "surface": "#FFFFFF",
    }.items()}
    css = report_layout_css(palette, _font_data(), orientation="portrait")
    css += """
    .voucher-header { margin-bottom:8px; background:%(surface)s; border:1px solid %(border)s;
      border-bottom:3px solid %(accent)s; border-radius:4px; }
    .voucher-header .title { direction:rtl; text-align:center; min-width:0; }
    .voucher-header h1 { color:%(navy)s; font-size:15pt; margin:2px 0 4px; }
    .voucher-header p { color:%(muted)s; font-size:8pt; margin:0; }
    .voucher-totals { display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-top:9px; }
    .voucher-total { border:1px solid %(border)s; background:%(accent_soft)s; border-radius:4px; padding:8px 10px; }
    .voucher-total span { display:block; color:%(muted)s; font-size:8pt; margin-bottom:4px; }
    .voucher-total strong { display:block; color:%(navy)s; font-size:11pt; }
    """ % palette
    brand_assets = get_brand_asset_paths(theme_name)
    product_path = brand_assets["rasme_header_theme"]
    def _image_data_uri(image_path):
        try:
            return "data:image/png;base64," + base64.b64encode(Path(image_path).read_bytes()).decode("ascii")
        except (OSError, TypeError, ValueError):
            return ""
    company_image = _image_data_uri(brand_assets.get("company_header_theme"))
    product_image = _image_data_uri(product_path)
    journal_no = escape_report_text(_document_id(journal.get("journal_no")))
    html_doc = """<!doctype html><html lang='fa' dir='rtl'><head><meta charset='utf-8'><title>{journal_title} {journal_no}</title><style>{css}</style></head>
<body><header class='brandbar voucher-header'><img src='{company_image}' alt='ALMAS GROUP'><div class='title'><h1>{journal_title}</h1><p>{journal_subtitle}</p></div><img src='{product_image}' alt='رسم کاسبی'></header>
{metadata}
<section class='report-section'><h2>{lines_heading}</h2><table><thead><tr><th>{row_label}</th><th>{account_code_label}</th><th>{account_label}</th><th>{party_label}</th><th>{line_description_label}</th><th>{debit_label}</th><th>{credit_label}</th></tr></thead><tbody>{rows}</tbody></table></section>
<div class='voucher-totals'><div class='voucher-total'><span>{debit_total_label} · {currency}</span><strong>{debit}</strong></div><div class='voucher-total'><span>{credit_total_label} · {currency}</span><strong>{credit}</strong></div></div>
<div class='note'>{currency_note}: {currency}</div><div class='report-footer'>Rasme Kasebi · {journal_no}</div>
<script>window.addEventListener('load',function(){{setTimeout(function(){{window.print()}},350)}});</script></body></html>""".format(
        journal_no=journal_no, css=css, company_image=company_image, product_image=product_image,
        journal_title=_caption("سند حسابداری"), journal_subtitle=_caption("رسم کاسبی · نسخه چاپی سند انتخاب‌شده"),
        lines_heading=_caption("ردیف‌های سند"), row_label=_caption("ردیف"),
        account_code_label=_caption("کد حساب"), account_label=_caption("حساب"),
        party_label=_caption("طرف حساب"), line_description_label=_caption("شرح ردیف"),
        debit_label=_caption("بدهکار"), credit_label=_caption("بستانکار"),
        debit_total_label=_caption("جمع بدهکار"), credit_total_label=_caption("جمع بستانکار"),
        currency_note=_caption("واحد پول همهٔ مبالغ"),
        metadata=metadata, rows="".join(row_html), currency=escape_report_text(_currency_title(currency)),
        debit=escape_report_text(_money_number(total_debit)), credit=escape_report_text(_money_number(total_credit)),
    )
    path = Path(tempfile.gettempdir()) / "RasmeKasebi" / "print" / ("journal_{}.html".format(uuid.uuid4().hex[:12]))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html_doc, encoding="utf-8")
    append_attachment_count_note(path, attachment_service, "accounting_voucher", journal.get("id"), "سند حسابداری")
    if open_preview:
        open_local_html_file(path)
    return str(path)


def print_invoice_history(history, title, attachment_service=None, entity_type=None,
                          user_display_name_resolver=None, separate_money_units=False, open_preview=True):
    doc, position = history["document"], history["position"]
    currency = doc.get("currency_code") or "IRT"
    if separate_money_units:
        rows = [
            ("نوع فاکتور", _fa(title)), ("شماره فاکتور", _document_id(doc.get("document_no_snapshot"))),
            ("طرف حساب", _fa(doc.get("party_name_snapshot"))), ("مبلغ اولیه", _money_number(doc.get("original_amount_minor"))),
            ("واحد پول مبلغ اولیه", _currency_title(currency)),
            ("مانده باز", _money_number(position.get("open_balance_minor"))),
            ("واحد پول مانده باز", _currency_title(currency)),
            ("اعتبار / اضافه‌پرداخت", _money_number(position.get("credit_balance_minor"))),
            ("واحد پول اعتبار", _currency_title(currency)),
        ]
    else:
        rows = [
            ("نوع فاکتور", _fa(title)), ("شماره فاکتور", _document_id(doc.get("document_no_snapshot"))),
            ("طرف حساب", _fa(doc.get("party_name_snapshot"))), ("مبلغ اولیه", _money(doc.get("original_amount_minor"), currency)),
            ("مانده باز", _money(position.get("open_balance_minor"), currency)),
            ("اعتبار / اضافه‌پرداخت", _money(position.get("credit_balance_minor"), currency)),
        ]
    for i, row in enumerate(history.get("cash_allocations", []), 1):
        kind = "دریافت وجه" if row.get("transaction_type") == "receipt" else "پرداخت وجه"
        status = "اصلاح‌شده" if row.get("transaction_status") == "reversed" else "قطعی"
        actor_name, registered_at = record_audit_display({
            "created_by_user_id": row.get("transaction_created_by_user_id"),
            "created_at": row.get("transaction_created_at"),
        }, user_display_name_resolver)
        details = [
            _fa(row.get("jalali_date")), _document_id(row.get("transaction_no")), status,
            _fa(row.get("transaction_party_name") or "هزینه"),
        ]
        if row.get("transaction_expense_account_title"):
            details.append("بابت {}".format(_fa(row.get("transaction_expense_account_title"))))
        if row.get("transaction_description"):
            details.append("شرح {}".format(_fa(row.get("transaction_description"))))
        details.extend(("ثبت‌کننده {}".format(actor_name), "زمان ثبت {}".format(registered_at)))
        if separate_money_units:
            rows.append(("گردش {} · {}".format(_fa(i), kind), " | ".join(details)))
            rows.append(("مبلغ گردش {}".format(_fa(i)), _money_number(row.get("amount_minor"))))
            rows.append(("واحد پول گردش {}".format(_fa(i)), _currency_title(row.get("currency_code") or currency)))
        else:
            details.insert(2, _money(row.get("amount_minor"), currency))
            rows.append(("گردش {} · {}".format(_fa(i), kind), " | ".join(details)))
    for i, row in enumerate(history.get("advance_applications", []), 1):
        actor_name, registered_at = record_audit_display(row, user_display_name_resolver)
        details = "{} | {} | ثبت‌کننده {} | زمان ثبت {}".format(
            _fa(row.get("jalali_date")), _document_id(row.get("journal_no")), actor_name, registered_at)
        if separate_money_units:
            rows.append(("تخصیص پیش‌پرداخت {}".format(_fa(i)), details))
            rows.append(("مبلغ پیش‌پرداخت {}".format(_fa(i)), _money_number(row.get("amount_minor"))))
            rows.append(("واحد پول پیش‌پرداخت {}".format(_fa(i)), _currency_title(row.get("currency_code") or currency)))
        else:
            details = "{} | {} | {} | ثبت‌کننده {} | زمان ثبت {}".format(
                _fa(row.get("jalali_date")), _document_id(row.get("journal_no")),
                _money(row.get("amount_minor"), currency), actor_name, registered_at)
            rows.append(("تخصیص پیش‌پرداخت {}".format(_fa(i)), details))
    for i, row in enumerate(history.get("journals", []), 1):
        actor_name, registered_at = record_audit_display(row, user_display_name_resolver)
        details = "{} | {} | {} | ثبت‌کننده {} | زمان ثبت {}".format(
            _fa(row.get("jalali_date")), _document_id(row.get("journal_no")),
            _fa(row.get("description")), actor_name, registered_at)
        rows.append(("سند حسابداری {}".format(_fa(i)), details))
    document_no = _document_id(doc.get("document_no_snapshot"))
    return _document("گردش مالی فاکتور", "{} · گزارش کامل رویدادهای مالی مرتبط".format(document_no), rows, document_no,
                     attachment_service=attachment_service, entity_type=entity_type,
                     entity_id=doc.get("id"), open_preview=open_preview)
