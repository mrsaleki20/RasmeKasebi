"""Digital acknowledgement lookup and print stamp for version-bound documents."""
import html

from rasme_kasebi_persian.ui.language_style import translate_caption


def get_current_digital_approval(root, document_type, document):
    """Return the accepted Bale acknowledgement for exactly this document version.

    If the document was edited after acknowledgement, its content digest changes
    and the old acknowledgement is deliberately not attached to the new print.
    """
    lookup = getattr(root, "_rasme_approval_stamp_lookup", None)
    if not callable(lookup) or not document or not document.get("id"):
        return None
    try:
        result = lookup(str(document_type), document)
        return dict(result) if result and result.get("status") == "accepted" else None
    except Exception:
        # Optional messaging must never break ordinary document printing.
        return None


def append_digital_approval_stamp(html_document, acknowledgement):
    """Append a compact audit stamp before the report footer."""
    if not acknowledgement or acknowledgement.get("status") != "accepted":
        return html_document

    def esc(value):
        return html.escape(str(value if value is not None else "—"), quote=True)

    def caption(value):
        return esc(translate_caption(value))

    approval_id = esc(acknowledgement.get("display_id") or "—")
    party_name = esc(acknowledgement.get("party_name") or "—")
    account_name = esc(acknowledgement.get("callback_user_name") or "—")
    timestamp = esc(acknowledgement.get("responded_at_display") or acknowledgement.get("responded_at") or "—")
    document_no = esc(acknowledgement.get("document_no") or "—")
    digest = esc(acknowledgement.get("document_hash") or "—")
    stamp = "".join((
        '<section class="digital-acknowledgement">',
        '<div class="digital-ack-title">', caption("تأییدیه دیجیتال ثبت‌شده از طریق پیام‌رسان بله"), '</div>',
        '<div class="digital-ack-grid">',
        '<div><span>', caption("تأییدکننده ثبت‌شده"), '</span><strong>', party_name, '</strong></div>',
        '<div><span>', caption("نام نمایشی حساب بله"), '</span><strong>', account_name, '</strong></div>',
        '<div><span>', caption("شماره سند"), '</span><strong>', document_no, '</strong></div>',
        '<div><span>', caption("تاریخ و ساعت تأیید"), '</span><strong>', timestamp, '</strong></div>',
        '<div><span>', caption("کد تأیید دیجیتال"), '</span><strong class="digital-ack-code">', approval_id, '</strong></div>',
        '</div>',
        '<div class="digital-ack-note">', caption("این تأییدیه به نسخه محتوایی مشخص‌شده از سند متصل است. تغییر سند پس از تأیید، نیازمند تأیید نسخه جدید خواهد بود."), '</div>',
        '<div class="digital-ack-hash">', caption("اثر انگشت نسخه") + ': ', digest, '</div>',
        '</section>',
    ))
    style = (
        '<style>.digital-acknowledgement{direction:rtl;text-align:right;margin:9mm 0 5mm;'
        'padding:4mm;border:1px solid #6BA99B;border-right:4px solid #15966B;'
        'border-radius:3mm;background:#F2FAF7;page-break-inside:avoid;break-inside:avoid;}'
        '.digital-ack-title{font-weight:bold;color:#126B58;font-size:10pt;margin-bottom:3mm;}'
        '.digital-ack-grid{display:grid;grid-template-columns:1fr 1fr;gap:2mm 6mm;}'
        '.digital-ack-grid span{display:block;color:#526579;font-size:8pt;margin-bottom:1mm;}'
        '.digital-ack-grid strong{display:block;color:#1F3448;font-size:8.5pt;overflow-wrap:anywhere;}'
        '.digital-ack-code{direction:ltr;unicode-bidi:isolate;text-align:right;}'
        '.digital-ack-note{font-size:7.5pt;color:#40566B;margin-top:3mm;}'
        '.digital-ack-hash{direction:ltr;unicode-bidi:isolate;text-align:left;font-size:6.5pt;'
        'color:#68788A;margin-top:2mm;overflow-wrap:anywhere;}'
        '@media print{.digital-acknowledgement{break-inside:avoid;page-break-inside:avoid;}}</style>'
    )
    html_document = html_document.replace("</style>", style + "</style>", 1)
    footer_marker = "<footer class="
    if footer_marker in html_document:
        return html_document.replace(footer_marker, stamp + footer_marker, 1)
    return html_document + stamp
