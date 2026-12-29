"""Persistent print preferences and per-document print notes."""
import html
import json
import math
import os
import re
import tempfile
from pathlib import Path


DOCUMENT_NOTE_TYPES = {
    "purchase_report": "گزارش خرید",
    "purchase_return_report": "گزارش برگشت از خرید",
    "sales_invoice": "فاکتور فروش",
    "sales_proforma": "پیش‌فاکتور فروش",
    "sales_return": "برگشت از فروش",
    "sales_delivery": "حواله تحویل کالا",
    "sales_report": "گزارش فروش",
    "sales_return_report": "گزارش برگشت از فروش",
    "commission_report": "دفتر حق‌العمل و عملکرد صاحبان بار",
    "consignment_receipt": "رسید تحویل محموله امانی",
    "inventory_report": "گزارش موجودی انبار",
    "inventory_activity_report": "گزارش گردش موجودی",
    "inventory_history_report": "کارت گردش موجودی یک کالا",
    "inventory_documents_report": "گزارش اسناد گردش انبار",
    "financial_report": "گزارش مالی",
}

DEFAULT_PRINT_SETTINGS = {
    "paper_size": "A4",
    "orientation": "auto",
    "margins": "normal",
    "fit_short_documents": True,
    # The company's logo is optional. Product identity and approved footer are
    # permanent brand elements and are no longer user-toggleable.
    "show_company_logo": True,
    "show_product_logo": True,
    "show_footer": True,
    "document_notes": {key: "" for key in DOCUMENT_NOTE_TYPES},
}

_ALLOWED = {
    "paper_size": {"A4", "A5"},
    "orientation": {"auto", "portrait", "landscape"},
    "margins": {"normal", "compact"},
}
_STORE = None
_DATA_DIRECTORY = None


def normalize_print_settings(values):
    values = dict(values or {})
    result = dict(DEFAULT_PRINT_SETTINGS)
    for key, allowed in _ALLOWED.items():
        candidate = str(values.get(key, result[key]))
        if candidate in allowed:
            result[key] = candidate
    if "fit_short_documents" in values:
        result["fit_short_documents"] = bool(values["fit_short_documents"])
    if "show_company_logo" in values:
        result["show_company_logo"] = bool(values["show_company_logo"])

    # Backward compatibility: old files may contain product/footer toggles.
    # These two elements are now mandatory and their legacy values are ignored.
    result["show_product_logo"] = True
    result["show_footer"] = True

    raw_notes = values.get("document_notes") or {}
    notes = {}
    if isinstance(raw_notes, dict):
        for key in DOCUMENT_NOTE_TYPES:
            value = raw_notes.get(key, "")
            if isinstance(value, (str, int, float)):
                notes[key] = str(value)[:3000]
            else:
                notes[key] = ""
    else:
        notes = dict(DEFAULT_PRINT_SETTINGS["document_notes"])
    result["document_notes"] = notes
    return result


class PrintSettingsStore(object):
    """Small atomic JSON store; contains presentation preferences only."""

    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            data = {}
        return normalize_print_settings(data)

    def save(self, values):
        settings = normalize_print_settings(values)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=".print-settings-", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(settings, stream, ensure_ascii=False, sort_keys=True, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, str(self.path))
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
        return settings


def configure_print_settings_store(data_directory):
    global _STORE, _DATA_DIRECTORY
    _DATA_DIRECTORY = Path(data_directory)
    _STORE = PrintSettingsStore(_DATA_DIRECTORY / "print_settings.json")
    return _STORE


def get_print_settings():
    if _STORE is None:
        return normalize_print_settings(DEFAULT_PRINT_SETTINGS)
    return _STORE.load()


def save_print_settings(values):
    if _STORE is None:
        raise RuntimeError("مسیر ذخیره تنظیمات چاپ هنوز پیکربندی نشده است.")
    return _STORE.save(values)


def _selected_page_size(settings, original_orientation):
    orientation = settings["orientation"]
    if orientation == "auto":
        orientation = original_orientation or "portrait"
    return "{} {}".format(settings["paper_size"], orientation)


def _document_type(html_text):
    match = re.search(r'data-rasme-document-type=["\']([a-z0-9_]+)["\']', html_text, re.IGNORECASE)
    return match.group(1) if match else ""


def _insert_document_note(html_text, settings):
    doc_type = _document_type(html_text)
    note = (settings.get("document_notes") or {}).get(doc_type, "")
    if not note:
        return html_text
    # Avoid duplication if the same HTML preview is opened more than once.
    if 'class="user-print-note"' in html_text:
        return html_text
    rendered = (
        "<section " + 'class="user-print-note" ' + 'lang="fa" ' + 'dir="rtl" ' +
        'aria-label="' + "توضیح چاپ" + '">' +
        "<div " + 'class="user-print-note-text"' + ">" +
        html.escape(note, quote=True) + "</div></section>"
    )
    footer_match = re.search(r'<footer\b[^>]*class=["\'][^"\']*\bfooter\b[^"\']*["\'][^>]*>', html_text, re.IGNORECASE)
    if footer_match:
        return html_text[:footer_match.start()] + rendered + html_text[footer_match.start():]
    for closing in ("</main>", "</div>", "</body>"):
        index = html_text.lower().rfind(closing)
        if index >= 0:
            return html_text[:index] + rendered + html_text[index:]
    return html_text + rendered


_TABLE_TAG_RE = re.compile(r"<\s*(?P<closing>/?)\s*table\b[^>]*>", re.IGNORECASE)
_CELL_RE = re.compile(r"<(th|td)\b([^>]*)>(.*?)</\1\s*>", re.IGNORECASE | re.DOTALL)
_ROW_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr\s*>", re.IGNORECASE | re.DOTALL)


def _mask_markup_regions(source):
    """Mask comments and raw script/style bodies while preserving string offsets."""
    def mask(match):
        return "".join("\n" if char == "\n" else " " for char in match.group(0))
    source = re.sub(r"<!--.*?-->", mask, source, flags=re.DOTALL)
    source = re.sub(r"<(script|style)\b[^>]*>.*?</\1\s*>", mask, source, flags=re.IGNORECASE | re.DOTALL)
    return source


def _table_ranges(source):
    """Return balanced table ranges, including nested-table relationships."""
    masked = _mask_markup_regions(source)
    stack = []
    records = []
    for match in _TABLE_TAG_RE.finditer(masked):
        if match.group("closing"):
            if not stack:
                continue
            record = stack.pop()
            record["close_start"] = match.start()
            record["end"] = match.end()
        else:
            record = {
                "start": match.start(), "open_end": match.end(), "close_start": None,
                "end": None, "children": [], "parent": stack[-1] if stack else None,
                "opening": source[match.start():match.end()],
            }
            if stack:
                stack[-1]["children"].append(record)
            records.append(record)
            stack.append(record)
    return records, masked


def _table_plain_text(fragment):
    fragment = re.sub(r"<(script|style|svg)\b[^>]*>.*?</\1\s*>", " ", fragment,
                      flags=re.IGNORECASE | re.DOTALL)
    fragment = re.sub(r"<[^>]+>", " ", fragment)
    fragment = html.unescape(fragment)
    return re.sub(r"\s+", " ", fragment).strip()


def _cell_span(attributes):
    match = re.search(r"\bcolspan\s*=\s*(['\"]?)(\d+)\1", attributes, re.IGNORECASE)
    if not match:
        return 1
    try:
        return max(1, min(32, int(match.group(2))))
    except (TypeError, ValueError):
        return 1


def _table_column_widths(table_record, source, masked, records):
    """Estimate relative A5 column importance from headers and representative cells.

    The output is a list of percentages summing to 100. A minimum base share keeps
    short numeric columns usable while descriptions, names and monetary columns
    receive extra width. Only a small row sample is inspected to keep large
    reports inexpensive to prepare.
    """
    if table_record.get("close_start") is None or table_record.get("end") is None:
        return []
    start, end = table_record["open_end"], table_record["close_start"]
    segment = masked[start:end]
    # Ignore nested tables when estimating this table's own columns.
    nested = [child for child in table_record.get("children", [])
              if child.get("end") is not None and child["end"] <= end]
    for child in sorted(nested, key=lambda item: item["start"], reverse=True):
        left, right = child["start"] - start, child["end"] - start
        segment = segment[:left] + (" " * max(0, right - left)) + segment[right:]

    rows = []
    for row_match in _ROW_RE.finditer(segment):
        row_html = row_match.group(1)
        cells = []
        for cell_match in _CELL_RE.finditer(row_html):
            kind, attrs, inner = cell_match.groups()
            value = _table_plain_text(inner)
            cells.append({"kind": kind.lower(), "attrs": attrs, "text": value,
                          "span": _cell_span(attrs)})
        if cells:
            logical_count = sum(cell["span"] for cell in cells)
            rows.append({"cells": cells, "count": logical_count,
                         "has_header": any(cell["kind"] == "th" for cell in cells)})
    if not rows:
        return []

    column_count = max(row["count"] for row in rows)
    if column_count < 2 or column_count > 32:
        return []

    # Pick a full-width header row when possible; otherwise use the first row
    # with the greatest logical column count as a neutral heading source.
    header_row = next((row for row in rows if row["count"] == column_count and row["has_header"]), None)
    if header_row is None:
        header_row = next((row for row in rows if row["count"] == column_count), rows[0])

    headers = [""] * column_count
    header_column = 0
    for cell in header_row["cells"]:
        span = cell["span"]
        if span == 1:
            if header_column < column_count:
                headers[header_column] = cell["text"]
        # A spanning summary cell does not identify each individual column.
        header_column += span

    lengths = [4.0] * column_count
    # Include the first 24 rows plus the last few rows, which often contain totals.
    sampled_rows = rows if len(rows) <= 30 else rows[:24] + rows[-6:]
    for row in sampled_rows:
        col_index = 0
        for cell in row["cells"]:
            span = cell["span"]
            per_column = max(1.0, min(44.0, float(len(cell["text"] or "")) / span))
            for _ in range(span):
                if col_index < column_count:
                    lengths[col_index] = max(lengths[col_index], per_column)
                col_index += 1

    descriptions = ("شرح", "توضیح", "نام", "کالا", "محصول", "مشتری", "فروشنده", "تأمین", "تامين", "علت", "نشانی", "آدرس", "عنوان", "طرف حساب")
    money = ("مبلغ", "قیمت", "جمع", "بدهکار", "بستانکار", "تخفیف", "کارمزد", "حق العمل", "حق‌العمل", "مانده", "پرداخت", "ارزش", "بها", "هزینه", "درآمد", "طلب")
    quantity = ("تعداد", "مقدار", "وزن", "کارتن", "بسته", "واحد", "خالص", "ناخالص", "متر", "کیلو")
    compact = ("شماره", "کد", "تاریخ", "وضعیت", "ردیف", "شناسه", "نوع", "درصد", "سند", "بارنامه", "محموله")

    weights = []
    for index in range(column_count):
        score = math.sqrt(max(4.0, min(44.0, lengths[index])) / 10.0)
        score = max(0.72, min(2.15, score))
        label = headers[index] if index < len(headers) else ""
        if any(term in label for term in descriptions):
            score *= 1.34
        elif any(term in label for term in money):
            score *= 1.22
        elif any(term in label for term in quantity):
            score *= 1.05
        elif any(term in label for term in ("شماره", "شناسه", "کد", "بارنامه", "محموله")):
            # Identifiers should remain readable and are often searched by eye.
            score *= 1.28
        elif any(term in label for term in ("تاریخ", "وضعیت", "ردیف", "نوع", "درصد", "سند")):
            score *= 0.90
        elif any(term in label for term in compact):
            score *= 0.92
        weights.append(max(0.60, min(2.85, score)))

    # 58% of the width is shared equally as a floor; the remaining 42% is
    # content/semantic-weighted. This prevents small columns collapsing while
    # still giving long descriptions and amounts additional room.
    base = 58.0 / column_count
    remaining = 42.0
    total_weight = sum(weights) or float(column_count)
    percentages = [base + remaining * weight / total_weight for weight in weights]
    rounded = [round(value, 2) for value in percentages]
    rounded[-1] = round(100.0 - sum(rounded[:-1]), 2)
    return rounded


_CURRENCY_AMOUNT_TEXT_RE = re.compile(
    r"(?<![\w])(?P<amount>[0-9۰-۹٠-٩](?:[0-9۰-۹٠-٩٬,،٫.\s\u00a0\u202f\u2009\u200c\u200f]*[0-9۰-۹٠-٩])?)"
    r"(?:\s|&nbsp;|&#160;|&#x0*a0;)*(?P<currency>تومان|ریال)(?![\w])",
    re.IGNORECASE,
)


def _unwrap_a5_currency_amount_phrases(source):
    """Remove only wrappers introduced by the A5 currency-fit pass."""
    return re.sub(
        r'<span\b[^>]*class=["\'][^"\']*\brasme-currency-fit\b[^"\']*["\'][^>]*>(.*?)</span>',
        lambda match: match.group(1), source, flags=re.IGNORECASE | re.DOTALL,
    )


def _wrap_a5_currency_amount_phrases(source):
    """Keep amount-plus-currency phrases on one line and size them to fit A5.

    This is deliberately presentation-only: the source digits, separators and
    currency label are unchanged. Only ordinary text nodes are touched, never
    HTML attributes, scripts or styles. Wrappers are removable and idempotent.
    """
    source = _unwrap_a5_currency_amount_phrases(source)
    tokens = re.split(r"(<[^>]+>)", source)
    ignored = 0
    wrapped_count = 0
    ignored_tags = {"script", "style", "textarea", "pre", "code", "title"}

    def wrap(match):
        nonlocal wrapped_count
        phrase = match.group(0)
        visible = html.unescape(re.sub(r"&nbsp;|&#160;|&#x0*a0;", " ", phrase, flags=re.IGNORECASE))
        visible = re.sub(r"\s+", " ", visible).strip()
        length = len(visible)
        if length <= 12:
            size_class = "rasme-currency-fit-short"
        elif length <= 16:
            size_class = "rasme-currency-fit-medium"
        elif length <= 21:
            size_class = "rasme-currency-fit-long"
        else:
            size_class = "rasme-currency-fit-xlong"
        wrapped_count += 1
        return '<span class="rasme-currency-fit {}">{}</span>'.format(size_class, phrase)

    for index, token in enumerate(tokens):
        if not token:
            continue
        if token.startswith("<"):
            closing = re.match(r"<\s*/\s*([a-z0-9]+)", token, re.IGNORECASE)
            opening = re.match(r"<\s*([a-z0-9]+)\b", token, re.IGNORECASE)
            if closing and closing.group(1).lower() in ignored_tags:
                ignored = max(0, ignored - 1)
            elif opening and opening.group(1).lower() in ignored_tags and not token.rstrip().endswith("/>"):
                ignored += 1
            continue
        if ignored == 0:
            tokens[index] = _CURRENCY_AMOUNT_TEXT_RE.sub(wrap, token)
    return "".join(tokens), wrapped_count


def _apply_a5_adaptive_column_widths(source, enabled):
    """Apply idempotent A5-only, content-aware widths to every report table."""
    # Clean previous run's markers so cached previews can switch A5 -> A4 or be
    # reopened without accumulating classes and style rules.
    source = re.sub(r'<style\b[^>]*id=["\']rasme-a5-column-widths["\'][^>]*>.*?</style>',
                    "", source, flags=re.IGNORECASE | re.DOTALL)
    source = re.sub(r'<style\b[^>]*id=["\']rasme-a5-currency-fit["\'][^>]*>.*?</style>',
                    "", source, flags=re.IGNORECASE | re.DOTALL)

    def clean_table_class(match):
        tag = match.group(0)
        class_match = re.search(r'\bclass\s*=\s*(["\'])(.*?)\1', tag, re.IGNORECASE | re.DOTALL)
        if not class_match:
            return tag
        tokens = [token for token in class_match.group(2).split()
                  if token != "rasme-a5-fit-table" and not re.match(r"^rasme-a5-fit-\d+$", token)]
        replacement = class_match.group(1) + " ".join(tokens) + class_match.group(1)
        return tag[:class_match.start()] + "class=" + replacement + tag[class_match.end():]

    source = re.sub(r"<table\b[^>]*>", clean_table_class, source, flags=re.IGNORECASE)
    source = _unwrap_a5_currency_amount_phrases(source)
    if not enabled:
        return source

    source, currency_phrase_count = _wrap_a5_currency_amount_phrases(source)
    has_currency_fit = currency_phrase_count > 0
    records, masked = _table_ranges(source)
    changes = []
    css_rules = [
        "@media print {",
        "table.rasme-a5-fit-table { table-layout: fixed !important; width: 100% !important; max-width: 100% !important; min-width: 0 !important; }",
        "span.rasme-currency-fit { display: inline-block !important; max-width: none !important; white-space: nowrap !important; overflow-wrap: normal !important; word-break: keep-all !important; vertical-align: baseline !important; }",
        "span.rasme-currency-fit-short { font-size: .96em !important; }",
        "span.rasme-currency-fit-medium { font-size: .90em !important; }",
        "span.rasme-currency-fit-long { font-size: .82em !important; }",
        "span.rasme-currency-fit-xlong { font-size: .76em !important; }",
        "table.rasme-a5-fit-table span.rasme-currency-fit-long, table.rasme-a5-fit-table span.rasme-currency-fit-xlong { font-size: 5pt !important; }",
    ]
    table_index = 0
    for record in records:
        widths = _table_column_widths(record, source, masked, records)
        if len(widths) < 2:
            continue
        table_index += 1
        token = "rasme-a5-fit-{}".format(table_index)
        opening = record["opening"]
        class_match = re.search(r'\bclass\s*=\s*(["\'])(.*?)\1', opening, re.IGNORECASE | re.DOTALL)
        if class_match:
            class_value = class_match.group(2).strip()
            updated_class = (class_value + " rasme-a5-fit-table " + token).strip()
            updated_opening = opening[:class_match.start()] + "class=" + class_match.group(1) + updated_class + class_match.group(1) + opening[class_match.end():]
        else:
            insert_at = opening.rfind(">")
            slash = insert_at > 0 and opening[insert_at - 1] == "/"
            if slash:
                updated_opening = (opening[:insert_at - 1] + ' class="rasme-a5-fit-table {}"/>'.format(token))
            else:
                updated_opening = opening[:insert_at] + ' class="rasme-a5-fit-table {}">'.format(token)
        changes.append((record["start"], record["open_end"], updated_opening))
        for column_index, width in enumerate(widths, 1):
            selector = "table.{}".format(token)
            width_rule = "width: {:.2f}% !important; min-width: 0 !important; max-width: none !important;".format(width)
            css_rules.append("table.{} col:nth-child({}) {{{}}}".format(token, column_index, width_rule))
            css_rules.append("{}.{} th:nth-child({}), {}.{} td:nth-child({}) {{{}}}".format(
                "table", token, column_index, "table", token, column_index, width_rule))
        if len(widths) >= 16:
            css_rules.append("table.{} {{ font-size: 5.35pt !important; }}".format(token))
            css_rules.append("table.{} span.rasme-currency-fit {{ font-size: 5pt !important; }}".format(token))
            css_rules.append("table.{} th, table.{} td {{ padding: .45mm .28mm !important; line-height: 1.15 !important; }}".format(token, token))
        elif len(widths) >= 12:
            css_rules.append("table.{} {{ font-size: 5.8pt !important; }}".format(token))
            css_rules.append("table.{} th, table.{} td {{ padding: .6mm .38mm !important; line-height: 1.18 !important; }}".format(token, token))
    css_rules.append("}")

    for start, end, updated in sorted(changes, key=lambda item: item[0], reverse=True):
        source = source[:start] + updated + source[end:]
    if table_index or has_currency_fit:
        style = '<style id="rasme-a5-column-widths">' + "\n".join(css_rules) + "</style>"
        head_end = source.lower().rfind("</head>")
        if head_end >= 0:
            source = source[:head_end] + style + source[head_end:]
        else:
            first_table = re.search(r"<table\b", source, re.IGNORECASE)
            if first_table:
                source = source[:first_table.start()] + style + source[first_table.start():]
            else:
                source += style
    return source


def apply_print_preferences(html_text, settings=None):
    """Apply saved paper/layout choices and document-specific customer notes."""
    settings = normalize_print_settings(settings if settings is not None else get_print_settings())
    # A user-selected business logo is stored under the application data folder.
    # Replace only the corporate mark in generated documents; the product mark
    # remains unchanged. This central hook covers invoices and every HTML report.
    if settings.get("show_company_logo") and _DATA_DIRECTORY is not None:
        logo_path = _DATA_DIRECTORY / "assets" / "business_logo.png"
        try:
            if logo_path.is_file():
                import base64
                logo_uri = "data:image/png;base64," + base64.b64encode(logo_path.read_bytes()).decode("ascii")
                image_pattern = re.compile(r'(<(?:div|header|section)\b[^>]*class=["\'][^"\']*(?:header|brandbar)[^"\']*["\'][^>]*>.*?<img\b[^>]*?src=["\'])([^"\']+)(["\'])', re.I | re.S)
                html_text, replaced = image_pattern.subn(lambda m: m.group(1) + logo_uri + m.group(3), html_text, count=1)
                if not replaced:
                    # Some compact templates put the first image directly in body.
                    html_text, replaced = re.subn(r'(<img\b[^>]*?src=["\'])([^"\']+)(["\'])',
                                                  lambda m: m.group(1) + logo_uri + m.group(3), html_text, count=1, flags=re.I)
                if not replaced and "user-company-logo" not in html_text:
                    banner = ('<div class="user-company-logo" dir="rtl" role="img" aria-label="لوگوی کسب‌وکار">'
                              ) + '<img src="' + logo_uri + '"></div>'
                    banner_css = ("<style>.user-company-logo{text-align:center;margin:0 0 8px}"
                                  ".user-company-logo img{max-height:28mm;max-width:70mm;object-fit:contain}"
                                  "</style>")
                    body_match = re.search(r"<body\b[^>]*>", html_text, re.IGNORECASE)
                    if body_match:
                        html_text = html_text[:body_match.end()] + banner + html_text[body_match.end():]
                        html_text = html_text.replace("</head>", banner_css + "</head>", 1)
        except (OSError, ValueError):
            pass
    original_orientation = ""
    page_pattern = re.compile(r"@page\s*\{([^}]*)\}", re.IGNORECASE)

    def update_page_rule(match):
        nonlocal original_orientation
        rule = match.group(1)
        size_match = re.search(r"size\s*:\s*(A4|A5)\s*(portrait|landscape)?", rule, re.IGNORECASE)
        if size_match and size_match.group(2):
            original_orientation = size_match.group(2).lower()
        page_size = _selected_page_size(settings, original_orientation)
        margin = "5mm 6mm 7mm" if settings["margins"] == "compact" else "10mm 9mm 12mm"
        if re.search(r"size\s*:", rule, re.IGNORECASE):
            rule = re.sub(r"size\s*:\s*[^;]+;?", "size: {};".format(page_size), rule, flags=re.IGNORECASE)
        else:
            rule = " size: {};".format(page_size) + rule
        if re.search(r"margin\s*:", rule, re.IGNORECASE):
            rule = re.sub(r"margin\s*:\s*[^;]+;?", "margin: {};".format(margin), rule, flags=re.IGNORECASE)
        else:
            rule += " margin: {};".format(margin)
        return "@page {{{}}}".format(rule)

    page_rules = list(page_pattern.finditer(html_text))
    if page_rules:
        for match in page_rules:
            size_match = re.search(r"size\s*:\s*(?:A4|A5)\s*(portrait|landscape)", match.group(1), re.IGNORECASE)
            if size_match:
                original_orientation = size_match.group(1).lower()
                break
        html_text = page_pattern.sub(update_page_rule, html_text)
    else:
        page_size = _selected_page_size(settings, "portrait")
        margin = "5mm 6mm 7mm" if settings["margins"] == "compact" else "10mm 9mm 12mm"
        html_text = html_text.replace("</head>", "<style>@page { size: %s; margin: %s; }</style></head>" % (page_size, margin), 1)

    # Central print-layout correction: generated templates differ in their
    # original A4 widths, tables and CSS grids. The selected paper size must be
    # respected by every local HTML preview and PDF render without producing
    # a second horizontal page for content designed for A4.
    paper_layout_css = """
@media print {
  *, *::before, *::after { box-sizing: border-box !important; }
  html, body {
    width: auto !important; min-width: 0 !important; max-width: 100% !important;
    margin-left: 0 !important; margin-right: 0 !important;
    overflow: visible !important;
  }
  body > * { box-sizing: border-box !important; min-width: 0 !important; max-width: 100% !important; }
  main, article, section, .print-document, .report-container, .report-body,
  .document, .page, .print-page, .container, .content, table {
    box-sizing: border-box !important; min-width: 0 !important; max-width: 100% !important;
  }
  table {
    width: 100% !important; max-width: 100% !important;
    min-width: 0 !important; table-layout: fixed !important;
    border-collapse: collapse !important;
  }
  /* Keep invoice/report grids readable and inside the chosen sheet width. */
  th, td {
    border: .35pt solid #9CA3AF !important;
    white-space: normal !important; overflow-wrap: anywhere !important;
    word-wrap: break-word !important; word-break: normal !important;
  }
  img, svg, canvas { max-width: 100% !important; }
  tr, .header, .brandbar, .summary-line, .totals, .totals-panel, .footer,
  .document-meta, .signature-row, .delivery-signatures {
    break-inside: avoid !important; page-break-inside: avoid !important;
  }
  thead { display: table-header-group !important; }
  tfoot { display: table-footer-group !important; }
  .print-toolbar, .toolbar { display: none !important; }
}
"""
    if settings["paper_size"] == "A5":
        paper_layout_css += """
@media print {
  /* Per-table A5 width percentages are calculated from header labels and
     representative cell text by _apply_a5_adaptive_column_widths(). */
  table { table-layout: fixed !important; width: 100% !important; }
  table th, table td { min-width: 0 !important; max-width: 100% !important; }
  body { font-size: 7.4pt !important; line-height: 1.42 !important; }
  .print-document, .report-container, .report-body, .document, .page, .print-page {
    width: 100% !important; max-width: 100% !important; min-width: 0 !important;
    margin-left: 0 !important; margin-right: 0 !important; padding-left: 0 !important; padding-right: 0 !important;
  }
  .header, .brandbar {
    grid-template-columns: minmax(13mm, 19mm) minmax(0, 1fr) minmax(13mm, 19mm) !important;
    width: 100% !important; min-width: 0 !important; min-height: 0 !important;
    padding: 1.4mm !important; gap: .7mm !important;
  }
  .header img, .brandbar img { max-width: 17mm !important; max-height: 14mm !important; }
  .header h1, .brandbar h1 { font-size: 10.5pt !important; line-height: 1.25 !important; overflow-wrap: anywhere !important; }
  .summary-line { grid-template-columns: repeat(auto-fit, minmax(22mm, 1fr)) !important; gap: 1mm !important; }
  .summary-line .field, .metadata-grid .field {
    min-width: 0 !important; min-height: 0 !important; padding: 1mm .7mm !important;
  }
  table { font-size: 6.7pt !important; }
  th, td { padding: .8mm .55mm !important; line-height: 1.25 !important; border-width: .28pt !important; }
  .totals, .totals-panel { width: 100% !important; max-width: 100% !important; }
  .footer, .report-footer { font-size: 6.1pt !important; margin-top: 1.5mm !important; }
  .document-meta, .signature-row, .delivery-signatures { gap: 1mm !important; }
}
"""
    else:
        paper_layout_css += """
@media print {
  body { font-size: 8.2pt !important; line-height: 1.5 !important; }
  .print-document, .report-container, .report-body, .document, .page, .print-page {
    width: 100% !important; max-width: 100% !important; min-width: 0 !important;
    margin-left: 0 !important; margin-right: 0 !important;
  }
  .header, .brandbar {
    width: 100% !important; min-width: 0 !important; max-width: 100% !important;
    grid-template-columns: minmax(18mm, 26mm) minmax(0, 1fr) minmax(18mm, 26mm) !important;
    gap: 1.5mm !important; padding: 2mm !important;
  }
  .header img, .brandbar img { max-width: 24mm !important; max-height: 20mm !important; }
  .header h1, .brandbar h1 { font-size: 13pt !important; line-height: 1.3 !important; overflow-wrap: anywhere !important; }
  .summary-line { grid-template-columns: repeat(auto-fit, minmax(30mm, 1fr)) !important; gap: 1.5mm !important; }
  .summary-line .field, .metadata-grid .field { min-width: 0 !important; padding: 1.7mm 1.2mm !important; }
  table { font-size: 7.8pt !important; }
  th, td { padding: 1.4mm 1.1mm !important; line-height: 1.4 !important; border-width: .4pt !important; }
  .totals, .totals-panel { width: 100% !important; max-width: 100% !important; }
  .footer, .report-footer { font-size: 7pt !important; margin-top: 2mm !important; }
}
"""

    # Replace an existing marker instead of duplicating CSS when a cached preview is reopened.
    replacement_style = '<style id="rasme-paper-layout">' + paper_layout_css + "</style>"
    html_text, layout_style_count = re.subn(
        r'<style\b[^>]*id=["\']rasme-paper-layout["\'][^>]*>.*?</style>',
        lambda _match: replacement_style, html_text, count=1, flags=re.IGNORECASE | re.DOTALL,
    )
    if not layout_style_count:
        html_text = html_text.replace("</head>", replacement_style + "</head>", 1)

    hide_rules = []
    if not settings["show_company_logo"]:
        hide_rules.append(".header img:first-child{display:none!important}.brandbar img:first-child{display:none!important}")
    note_font = "7pt" if settings["paper_size"] == "A5" else "8.5pt"
    note_padding = "4px 6px" if settings["paper_size"] == "A5" else "7px 9px"
    note_css = (
        ".user-print-note{direction:rtl;text-align:right;unicode-bidi:plaintext;white-space:pre-wrap;"
        "overflow-wrap:anywhere;margin:6px 0 0;padding:%s;border:1px solid #9ca3af;"
        "border-radius:4px;font:%s Vazirmatn,Tahoma,sans-serif;line-height:1.45;page-break-inside:avoid;break-inside:avoid}"
        ".user-print-note-text{direction:rtl;text-align:right;unicode-bidi:plaintext}"
    ) % (note_padding, note_font)
    toolbar_css = (".print-toolbar{direction:rtl;display:flex;align-items:center;justify-content:flex-start;gap:12px;"
                   "flex-wrap:wrap;background:#eef4f8;border:1px solid #ccd9e2;border-radius:7px;"
                   "padding:9px 12px;margin:0 0 12px;font-family:Tahoma,sans-serif}"
                   ".print-toolbar button{background:#176b87;color:#fff;border:0;border-radius:5px;"
                   "padding:7px 20px;cursor:pointer;font:bold 9pt Tahoma,sans-serif}"
                   "@media print{.print-toolbar{display:none!important}}")
    html_text = re.sub(r'<span\b[^>]*class=["\'][^"\']*\bhint\b[^"\']*["\'][^>]*>.*?</span>', "",
                       html_text, flags=re.IGNORECASE | re.DOTALL)

    def _replace_or_insert_style(source, style_id, css_text):
        block = '<style id="{}">{}</style>'.format(style_id, css_text)
        updated, count = re.subn(
            r'<style\b[^>]*id=["\']{}["\'][^>]*>.*?</style>'.format(re.escape(style_id)),
            lambda _match: block, source, count=1, flags=re.IGNORECASE | re.DOTALL,
        )
        if count:
            return updated
        return updated.replace("</head>", block + "</head>", 1)

    html_text = _replace_or_insert_style(
        html_text, "rasme-print-conditional-style",
        "@media print,screen{%s}%s" % ("".join(hide_rules), note_css),
    )
    html_text = _replace_or_insert_style(html_text, "rasme-print-toolbar-style", toolbar_css)
    html_text = _insert_document_note(html_text, settings)

    def remove_auto_print(match):
        script_tag = match.group(0)
        lowered = script_tag.lower()
        if "window.print()" in script_tag and "settimeout" in lowered and "addeventlistener" in lowered and "load" in lowered:
            return ""
        return script_tag
    html_text = re.sub(r"<script\b[^>]*>.*?</script>", remove_auto_print, html_text,
                       flags=re.IGNORECASE | re.DOTALL)

    if 'class="print-toolbar"' not in html_text and "class='print-toolbar'" not in html_text:
        toolbar_markup = (
            '<div class="print-toolbar" id="rasme-print-toolbar" dir="rtl">'
            '<button type="button" onclick="rasmePrintNow()">{}</button></div>'
        ).format("چاپ سند")
        body_match = re.search(r"<body\b[^>]*>", html_text, re.IGNORECASE)
        if body_match:
            html_text = html_text[:body_match.end()] + toolbar_markup + html_text[body_match.end():]
        html_text = html_text.replace("</body>", '<script>function rasmePrintNow(){window.print();}</script></body>', 1)

    fit_flag = "true" if settings["fit_short_documents"] else "false"
    page_size = settings["paper_size"]
    orientation = settings["orientation"]
    if orientation == "auto":
        orientation = original_orientation or "portrait"
    horizontal_margin_mm = 13 if settings["margins"] == "compact" else 21
    vertical_margin_mm = 12 if settings["margins"] == "compact" else 22
    script = r"""<script id="rasme-print-preferences">
(function(){
  var fitShort=__FIT__;
  var paper='__PAPER__';
  var orientation='__ORIENTATION__';
  var horizontalMarginMm=__MARGIN_H__;
  var verticalMarginMm=__MARGIN_V__;
  function landscapeMode(){return orientation==='landscape';}
  function pageWidthPx(){
    var mm=paper==='A5'?(landscapeMode()?210:148):(landscapeMode()?297:210);
    return Math.max(50,mm-horizontalMarginMm)*96/25.4;
  }
  function pageHeightPx(){
    var mm=paper==='A5'?(landscapeMode()?148:210):(landscapeMode()?210:297);
    return Math.max(50,mm-verticalMarginMm)*96/25.4;
  }
  function getRoot(){return document.querySelector('.print-document')||document.querySelector('main')||document.querySelector('.page')||document.body;}
  function fitCurrencyPhrases(){
    var nodes=document.querySelectorAll('span.rasme-currency-fit');
    for(var i=0;i<nodes.length;i++){
      var node=nodes[i];
      if(!node.hasAttribute('data-rasme-original-font-size')){
        node.setAttribute('data-rasme-original-font-size',window.getComputedStyle(node).fontSize||'');
      }
      var parent=node.parentElement;
      if(!parent)continue;
      var parentStyle=window.getComputedStyle(parent);
      var available=Math.max(0,parent.clientWidth-parseFloat(parentStyle.paddingLeft||0)-parseFloat(parentStyle.paddingRight||0));
      var size=parseFloat(window.getComputedStyle(node).fontSize)||0;
      var minSize=6.67; /* 5pt CSS text: do not shrink below a readable print size. */
      var steps=0;
      while(available>0 && node.getBoundingClientRect().width>available+0.5 && size>minSize && steps<32){
        size=Math.max(minSize,size-0.25);
        node.style.fontSize=size+'px';
        steps++;
      }
    }
  }
  function restoreCurrencyPhrases(){
    var nodes=document.querySelectorAll('span.rasme-currency-fit[data-rasme-original-font-size]');
    for(var i=0;i<nodes.length;i++){
      var node=nodes[i], original=node.getAttribute('data-rasme-original-font-size');
      if(original)node.style.fontSize='';
      node.removeAttribute('data-rasme-original-font-size');
    }
  }
  function setFit(){
    var root=getRoot();
    if(!root)return;
    root.style.zoom='1';
    fitCurrencyPhrases();
    if(!fitShort)return;
    var rect=root.getBoundingClientRect();
    var width=Math.max(root.scrollWidth||0,rect.width||0);
    var height=Math.max(root.scrollHeight||0,rect.height||0);
    var widthScale=Math.min(1,pageWidthPx()/Math.max(1,width));
    /* Only fit height when it is a short document; long reports should paginate
       vertically but still be kept inside the selected sheet width. */
    var heightScale=1;
    if(height<=pageHeightPx()*1.08){heightScale=Math.min(1,pageHeightPx()/Math.max(1,height));}
    var scale=Math.min(widthScale,heightScale);
    if(scale>=0.60 && scale<0.999){root.style.zoom=String(Math.floor(scale*1000)/1000);}
  }
  function resetFit(){var root=getRoot();if(root)root.style.zoom='1';restoreCurrencyPhrases();}
  window.addEventListener('beforeprint',setFit);
  window.addEventListener('afterprint',resetFit);
  var mq=window.matchMedia&&window.matchMedia('print');
  if(mq&&mq.addListener){mq.addListener(function(e){if(e.matches)setFit();else resetFit();});}
})();
</script>""".replace("__FIT__", fit_flag).replace("__PAPER__", page_size).replace("__ORIENTATION__", orientation).replace("__MARGIN_H__", str(horizontal_margin_mm)).replace("__MARGIN_V__", str(vertical_margin_mm))
    # Replace the parameterized fit script too, so switching A4/A5 or margins
    # after reopening a cached preview cannot leave an older page width embedded.
    html_text, fit_script_count = re.subn(
        r'<script\b[^>]*id=["\']rasme-print-preferences["\'][^>]*>.*?</script>',
        lambda _match: script, html_text, count=1, flags=re.IGNORECASE | re.DOTALL,
    )
    if not fit_script_count:
        html_text = html_text.replace("</body>", script + "</body>", 1)
    return _apply_a5_adaptive_column_widths(html_text, enabled=(settings["paper_size"] == "A5"))
