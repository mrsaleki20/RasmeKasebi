"""Shared receipt-style layout primitives for every printable report.

All printed documents use the same brand header, metadata grid, bordered table,
section framing, alternating rows and theme-aware colors. This module contains
presentation helpers only; it does not reshape Persian glyphs or reverse text.
"""

import html

from rasme_kasebi_persian.ui.language_style import translate_caption


def escape_report_text(value):
    return html.escape(str(value if value is not None else ""), quote=True)


_REPORT_RTL_RE = __import__("re").compile(r"[\u0590-\u08ff\ufb1d-\ufefc]")
_REPORT_LTR_RE = __import__("re").compile(r"[A-Za-z0-9۰-۹٠-٩]")
_REPORT_SENTENCE_PUNCTUATION = frozenset(".,،؛:!?؟…")
_REPORT_BIDI_CONTROLS = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff")


def directional_report_value_html(value, escape=escape_report_text):
    """HTML-escape a report value while isolating numeric/Latin tokens.

    This is for display-only report cells and metadata. It preserves the input's
    logical word order, keeps invoice numbers adjacent to labels such as
    «شماره فاکتور», and leaves sentence-final punctuation outside LTR tokens so
    browser printing does not move the number to the start of an RTL sentence.
    Stored values and exported business data are not changed.
    """
    import re

    raw = "" if value is None else str(value)
    raw = "".join(char for char in raw if char not in _REPORT_BIDI_CONTROLS)
    has_rtl = bool(_REPORT_RTL_RE.search(raw))
    parts = re.findall(r"\s+|\S+", raw)
    rendered = []
    for token in parts:
        if token.isspace():
            rendered.append(escape(token))
            continue
        core = token
        suffix = ""
        # Only peel the trailing punctuation in a Persian/mixed paragraph. An
        # internal decimal/version separator (for example 0.17.323) stays put.
        if has_rtl:
            end = len(core)
            while end > 0 and core[end - 1] in _REPORT_SENTENCE_PUNCTUATION:
                end -= 1
            if end > 0:
                suffix, core = core[end:], core[:end]
        if core and _REPORT_LTR_RE.search(core):
            rendered.append(
                '<bdi dir="ltr" style="unicode-bidi:isolate;direction:ltr;white-space:nowrap">{}</bdi>'.format(
                    escape(core)
                )
            )
        else:
            rendered.append(escape(core))
        if suffix:
            rendered.append(escape(suffix))
    content = "".join(rendered)
    if has_rtl:
        return '<bdi dir="rtl" style="unicode-bidi:isolate;direction:rtl">{}</bdi>'.format(content)
    if raw and _REPORT_LTR_RE.search(raw):
        return '<bdi dir="ltr" style="unicode-bidi:isolate;direction:ltr">{}</bdi>'.format(content)
    return content


def root_user_display_name_resolver(root):
    """Return a resolver that prefers the active session's known display name."""
    def resolve(user_id):
        actor_id = str(user_id or "").strip()
        current_id = str(getattr(root, "_rasme_current_user_id", "") or "").strip()
        current_name = str(getattr(root, "_rasme_current_user_name", "") or "").strip()
        if actor_id and actor_id == current_id and current_name and current_name != current_id:
            return current_name
        lookup = getattr(root, "_rasme_user_display_name_resolver", None)
        if callable(lookup):
            try:
                value = str(lookup(actor_id) or "").strip()
            except Exception:
                value = ""
            if value and value != actor_id:
                return value
        if actor_id and actor_id == current_id and current_name:
            return current_name
        return actor_id or "در سوابق قدیمی ثبت نشده"
    return resolve


def record_audit_display(record, user_display_name_resolver=None):
    """Return truthful, human-readable creator and local registration timestamp.

    Missing legacy audit values are reported as unavailable; they are never
    inferred from invoice dates, current sessions, or modification timestamps.
    """
    item = dict(record or {})
    actor_id = str(
        item.get("created_by_user_id") or item.get("actor_user_id")
        or item.get("created_by") or ""
    ).strip()
    if actor_id.lower() == "system":
        actor_name = "سامانه"
    elif actor_id and callable(user_display_name_resolver):
        try:
            actor_name = str(user_display_name_resolver(actor_id) or "").strip()
        except Exception:
            actor_name = ""
        if not actor_name or actor_name == actor_id:
            actor_name = "کاربر ثبت‌شده"
    elif actor_id:
        actor_name = "کاربر ثبت‌شده"
    else:
        actor_name = "در سوابق قدیمی ثبت نشده"

    timestamp = str(
        item.get("created_at") or item.get("occurred_at")
        or item.get("registered_at") or ""
    ).strip()
    if timestamp:
        try:
            from rasme_kasebi_persian.core.jalali import format_local_jalali_datetime
            timestamp_text = format_local_jalali_datetime(timestamp, include_seconds=True)
        except Exception:
            timestamp_text = ""
        if not timestamp_text:
            timestamp_text = "زمان ثبت نامشخص"
    else:
        timestamp_text = "در سوابق قدیمی ثبت نشده"
    return actor_name, timestamp_text


def record_registration_time(record):
    """Return only the local 24-hour registration time (HH:MM) for list tables."""
    item = dict(record or {})
    timestamp = str(
        item.get("created_at") or item.get("occurred_at")
        or item.get("registered_at") or ""
    ).strip()
    if not timestamp:
        return "در سوابق قدیمی ثبت نشده"
    try:
        from rasme_kasebi_persian.core.jalali import format_local_jalali_datetime
        shown = format_local_jalali_datetime(timestamp, include_seconds=False)
        if "  " in shown:
            return shown.rsplit("  ", 1)[-1]
        return "زمان ثبت نامشخص"
    except Exception:
        return "زمان ثبت نامشخص"


def record_audit_list_values(record, user_display_name_resolver=None):
    """Return creator name and full localized registration date/time for registers."""
    actor_name, timestamp_text = record_audit_display(record, user_display_name_resolver)
    return actor_name, timestamp_text


def record_audit_fields(record, user_display_name_resolver=None):
    """Two consistently named metadata cards for any business record."""
    actor_name, timestamp_text = record_audit_display(record, user_display_name_resolver)
    return (("ثبت‌کننده", actor_name), ("تاریخ و ساعت ثبت", timestamp_text))


def metadata_filter_columns(field_count):
    """Choose balanced column counts so filter cards do not leave a single orphan cell."""
    try:
        count = max(1, int(field_count))
    except (TypeError, ValueError):
        count = 1
    if count <= 4:
        return count
    if count <= 6:
        return 3
    if count <= 8:
        return 4
    if count == 9:
        return 3
    if count <= 10:
        return 5
    if count <= 15:
        return 4
    return 5


def metadata_field_html(label, value, class_name="", escape=escape_report_text):
    """Render one boxed document/report metadata field."""
    cls = "field"
    if class_name:
        cls += " " + str(class_name).strip()
    label = translate_caption(label)
    shown = value if value not in (None, "") else "—"
    tokens = str(class_name or "").split()
    if "currency-amount" in tokens and isinstance(shown, (tuple, list)) and len(shown) == 2:
        amount, currency = shown
        value_html = (
            '<strong class="currency-value"><span class="currency-pair" dir="rtl">'
            # Under RTL layout, the amount must occupy the right side and the
            # currency unit the left side. Keep amount first in the logical
            # string so the Persian reading order is amount, then currency.
            '<bdi class="currency-number" dir="ltr">{}</bdi>'
            '<bdi class="currency-unit" dir="rtl">{}</bdi></span></strong>'
        ).format(escape(amount), escape(currency))
        return ('<div class="{}"><span class="label"><bdi dir="rtl" '
                'style="unicode-bidi:isolate;direction:rtl">{}</bdi></span>{}</div>').format(
            escape(cls), escape(label), value_html,
        )
    return ('<div class="{}"><span class="label"><bdi dir="rtl" '
            'style="unicode-bidi:isolate;direction:rtl">{}</bdi></span>'
            '<strong>{}</strong></div>').format(
        escape(cls), escape(label), directional_report_value_html(shown, escape=escape)
    )


def metadata_grid_html(fields, escape=escape_report_text):
    """Render report metadata and filters in separate, consistently boxed areas.

    Entries may be (label, value) or (label, value, css_class). A field carrying
    the ``filter-field`` class is moved to a dedicated compact filter panel;
    identity/report metadata stays in the normal summary grid.
    """
    rendered = []
    filter_fields = []
    for field in fields or ():
        if len(field) == 2:
            label, value = field
            class_name = ""
        else:
            label, value, class_name = field[0], field[1], field[2]
        tokens = str(class_name or "").split()
        if "filter-field" in tokens:
            tokens = [token for token in tokens if token != "filter-field"]
            filter_fields.append((label, value, " ".join(tokens)))
        else:
            rendered.append(metadata_field_html(label, value, class_name, escape))

    summary_html = ""
    if rendered:
        summary_html = '<div class="document-line"><div class="summary-line">{}</div></div>'.format(
            "".join(rendered)
        )
    filter_html = ""
    if filter_fields:
        columns = metadata_filter_columns(len(filter_fields))
        filter_html = metadata_groups_html((
            ("فیلترهای اعمال‌شده", filter_fields, columns, "filter-summary"),
        ), escape=escape)
    return summary_html + filter_html



def metadata_groups_html(groups, escape=escape_report_text):
    """Render related report metadata in separately titled, predictable grids.

    Each group is (title, fields[, columns]); columns controls the fixed number
    of cells per row so party statements do not create uneven metadata rows.
    """
    rendered_groups = []
    for group in groups or ():
        extra_class = ""
        if len(group) == 2:
            title, fields = group
            columns = 4
        else:
            title, fields, columns = group[0], group[1], group[2]
            if len(group) >= 4:
                # Optional presentation-only class; accept CSS tokens only.
                candidates = str(group[3] or "").split()
                safe_tokens = [token for token in candidates
                               if token.replace("-", "").replace("_", "").isalnum()]
                if safe_tokens:
                    extra_class = " " + " ".join(safe_tokens)
        try:
            columns = max(1, min(6, int(columns)))
        except (TypeError, ValueError):
            columns = 4
        cells = []
        for field in fields or ():
            if len(field) == 2:
                label, value = field
                class_name = ""
            else:
                label, value, class_name = field[0], field[1], field[2]
            cells.append(metadata_field_html(label, value, class_name, escape))
        rendered_groups.append(
            '<section class="metadata-group{}"><h2 class="metadata-group-title">{}</h2>'
            '<div class="metadata-group-grid" style="--metadata-column-step:{:.6f}%;grid-template-columns:repeat({},minmax(0,1fr))">{}</div></section>'
            .format(escape(extra_class), escape(translate_caption(title)), 100.0 / columns, columns, "".join(cells))
        )
    if not rendered_groups:
        return ""
    return '<div class="metadata-groups">{}</div>'.format("".join(rendered_groups))

def subtitle_to_metadata_fields(subtitle, default_label="شرح گزارش"):
    """Convert legacy report captions into structured filter metadata fields."""
    if isinstance(subtitle, (list, tuple)):
        fields = []
        for item in subtitle:
            if len(item) == 2:
                label, value = item
                class_name = ""
            else:
                label, value, class_name = item[0], item[1], item[2]
            tokens = str(class_name or "").split()
            if "filter-field" not in tokens:
                tokens.append("filter-field")
            fields.append((label, value, " ".join(tokens)))
        return fields
    text = str(subtitle or "").strip()
    if not text:
        return []
    fields = []
    # Existing captions use a visual pipe as a separator. Split into explicit
    # label/value cards when possible; otherwise keep the complete text in one.
    parts = [part.strip() for part in text.replace("؛", "|").split("|") if part.strip()]
    for part in parts:
        if ":" in part:
            label, value = part.split(":", 1)
            if label.strip() and value.strip():
                fields.append((label.strip(), value.strip(), "filter-field"))
                continue
        fields.append((default_label, part, "filter-field"))
    return fields or [(default_label, text, "filter-field")]


def report_layout_css(palette, font_data="", orientation="landscape"):
    """Return the shared CSS contract used by receipt, invoice and report HTML."""
    css = r"""
    @page { size:A4 ORIENTATION; margin:11mm 10mm 15mm; }
    @font-face { font-family:Vazirmatn; src:url(data:font/ttf;base64,%%FONT%%) format('truetype'); }
    * { box-sizing:border-box; }
    html, body { margin:0; padding:0; direction:rtl; color:%%TEXT%%;
      background:#fff; font-family:Vazirmatn,Tahoma,sans-serif; font-size:8.7pt; }
    body { -webkit-print-color-adjust:exact; print-color-adjust:exact; }
    .brandbar, .header { direction:ltr; display:grid; grid-template-columns:92px minmax(0,1fr) 92px;
      align-items:center; min-height:68px; border:1px solid %%BORDER%%;
      border-bottom:3px solid %%ACCENT%%; border-radius:3px; padding:5px 9px; }
    .brandbar img, .header img { max-width:84px; max-height:56px; object-fit:contain; }
    .brandbar .title, .header h1 { direction:rtl; unicode-bidi:plaintext; text-align:center;
      color:%%NAVY%%; font-weight:bold; font-size:15pt; margin:0; }
    .document-line { display:block; margin:7px 0; width:100%; }
    .summary-line { width:100%; min-width:0; display:grid;
      grid-template-columns:repeat(auto-fit,minmax(120px,1fr)); direction:rtl;
      border:1px solid %%BORDER%%; border-radius:3px; overflow:hidden; }
    .summary-line .field { min-width:0; min-height:47px; padding:6px 8px;
      border-left:1px solid %%BORDER%%; text-align:right; overflow-wrap:anywhere; }
    .summary-line .field:last-child { border-left:0; }
    .field .label { display:block; direction:rtl; unicode-bidi:isolate; text-align:right; color:%%MUTED%%; font-size:7.8pt; margin-bottom:3px; }
    .field strong { display:block; color:%%TEXT%%; font-size:9pt; font-weight:bold;
      direction:rtl; unicode-bidi:plaintext; text-align:right; line-height:1.55; }
    .field.currency-amount strong.currency-value { overflow-wrap:normal; word-break:keep-all; white-space:nowrap; }
    .currency-pair { display:inline-flex; flex-direction:row; direction:rtl; align-items:baseline;
      gap:4px; white-space:nowrap; unicode-bidi:isolate; }
    .currency-pair .currency-number { direction:ltr; unicode-bidi:isolate; white-space:nowrap; }
    .currency-pair .currency-unit { direction:rtl; unicode-bidi:isolate; white-space:nowrap; }
    .summary-line .document-number strong { color:%%ACCENT%%; font-size:10pt; }
    .summary-line .status-field strong { color:%%ACCENT%%; }
    .metadata-groups { display:grid; grid-template-columns:minmax(0,1fr); gap:7px;
      width:100%; margin:7px 0; direction:rtl; }
    .metadata-group { min-width:0; border:1px solid %%BORDER%%; border-radius:3px;
      overflow:hidden; break-inside:avoid; page-break-inside:avoid; }
    .metadata-group-title { margin:0; padding:5px 9px; background:%%SOFT%%;
      border-bottom:1px solid %%BORDER%%; color:%%NAVY%%; font-size:8.5pt; text-align:right; }
    .metadata-group-grid { display:grid; width:100%; min-width:0; direction:rtl;
      grid-auto-rows:minmax(43px,1fr); align-items:stretch; }
    .metadata-group-grid .field { min-width:0; min-height:43px; height:100%; padding:6px 8px;
      display:flex; flex-direction:column; justify-content:flex-start;
      border-left:1px solid %%BORDER%%; border-bottom:0; text-align:right; overflow-wrap:anywhere; }
    .metadata-group-grid .field:last-child { border-left:0; }
    .metadata-group-grid .field strong { overflow-wrap:anywhere; word-break:normal; flex:1 1 auto; }
    /* Compact, unified filter panel shared by every filtered report. */
    .metadata-group.filter-summary { margin:5px 0 7px; border-radius:3px; }
    .metadata-group.filter-summary .metadata-group-title { padding:3px 7px; font-size:7.5pt; }
    /*
      Keep filter-card separators continuous from the top to the bottom of
      the complete filter grid, including when the filters wrap into rows.
      Individual cell borders are replaced by one repeating grid rule so a
      divider cannot stop at a row boundary or become visually fragmented.
    */
    .metadata-group.filter-summary .metadata-group-grid {
      position:relative; isolation:isolate;
      background-image:repeating-linear-gradient(to right, transparent 0,
        transparent calc(var(--metadata-column-step) - 1px),
        %%BORDER%% calc(var(--metadata-column-step) - 1px),
        %%BORDER%% var(--metadata-column-step));
      background-size:100% 100%; background-repeat:no-repeat;
    }
    .metadata-group.filter-summary .metadata-group-grid .field {
      min-height:29px; padding:3px 6px; border-left:0;
      border-bottom:1px solid %%BORDER%%;
    }
    .metadata-group.filter-summary .metadata-group-grid .field .label { font-size:6.8pt; margin-bottom:1px; }
    .metadata-group.filter-summary .metadata-group-grid .field strong { font-size:7.5pt; line-height:1.3; }
    /* Party identity + period share one compact group; financial summary remains unchanged. */
    .metadata-group.compact-metadata { margin:4px 0 6px; }
    .metadata-group.compact-metadata .metadata-group-title { padding:3px 7px; font-size:7.7pt; }
    .metadata-group.compact-metadata .metadata-group-grid .field { min-height:32px; padding:3px 5px; }
    .metadata-group.compact-metadata .metadata-group-grid .field .label { font-size:6.9pt; margin-bottom:1px; }
    .metadata-group.compact-metadata .metadata-group-grid .field strong { font-size:7.8pt; line-height:1.35; }
    /* Party-ledger financial totals form one continuous, full-width boxed row. */
    .metadata-group.financial-summary { border:1px solid %%BORDER%%;
      border-top:2px solid %%ACCENT%%; border-radius:3px; margin-top:2px; }
    .metadata-group.financial-summary .metadata-group-title { border-bottom:1px solid %%BORDER%%; }
    .metadata-group.financial-summary .metadata-group-grid { width:100%; grid-auto-flow:column; }
    .metadata-group.financial-summary .metadata-group-grid .field {
      min-height:55px; padding:7px 6px; border-left:1px solid %%BORDER%%; }
    .metadata-group.financial-summary .metadata-group-grid .field:last-child { border-left:0; }
    .metadata-group.financial-summary .metadata-group-grid .field .label { font-size:7.4pt; }
    .metadata-group.financial-summary .metadata-group-grid .field strong { font-size:8.6pt; line-height:1.5; }
    .section, .report-section { margin-top:8px; border:1px solid %%BORDER%%;
      border-radius:3px; padding:0 6px 6px; page-break-inside:avoid; }
    .section h2, .report-section h2 { margin:0 -6px 6px; padding:5px 8px;
      background:%%SOFT%%; color:%%NAVY%%; font-size:9pt; border-bottom:1px solid %%BORDER%%; }
    table { width:100%; border-collapse:collapse; table-layout:auto; direction:rtl;
      font-size:8.1pt; margin-top:4px; }
    thead { display:table-header-group; }
    tr { page-break-inside:avoid; }
    th, td { border:1px solid %%GRID%%; padding:5px 4px; text-align:right;
      vertical-align:middle; line-height:1.45; }
    th { background:%%SOFT%%; color:%%NAVY%%; font-weight:bold; }
    tbody tr:nth-child(even) { background:%%ROW%%; }
    .empty { color:%%MUTED%%; text-align:center; padding:14px; }
    .totals { display:flex; flex-wrap:wrap; gap:7px; margin-top:7px; }
    .total-chip { background:%%SOFT%%; border:1px solid %%BORDER%%; border-radius:3px;
      padding:5px 9px; font-weight:bold; }
    .totals-panel { margin-top:8px; border:1px solid %%BORDER%%; border-radius:3px;
      padding:7px 10px; background:%%SURFACE%%; max-width:460px; margin-right:auto; }
    .total-row { display:flex; justify-content:space-between; gap:14px; padding:3px 0;
      border-bottom:1px solid %%GRID%%; }
    .total-row:last-child { border:0; color:%%NAVY%%; font-size:10pt; font-weight:bold; }
    .note, .report-note { margin-top:8px; border:1px solid %%BORDER%%;
      border-radius:3px; padding:7px 9px; white-space:pre-wrap; line-height:1.7; }
    .report-footer { direction:ltr; unicode-bidi:isolate; text-align:center; color:%%MUTED%%;
      font-size:7.5pt; border-top:1px solid %%BORDER%%; padding-top:5px; margin-top:9px; }
    @media screen { body { max-width:1200px; margin:12px auto; padding:14px;
      box-shadow:0 2px 16px #0002; } }
    @media (max-width:760px) { .summary-line { grid-template-columns:repeat(auto-fit,minmax(105px,1fr)); }
      .brandbar, .header { grid-template-columns:72px minmax(0,1fr) 72px; } }
    """.replace("ORIENTATION", orientation)
    values = {
        "%%FONT%%": font_data or "", "%%TEXT%%": palette.get("text", "#222222"),
        "%%BORDER%%": palette.get("border", "#cccccc"),
        "%%ACCENT%%": palette.get("accent", "#167d9a"),
        "%%NAVY%%": palette.get("navy", "#17324d"),
        "%%MUTED%%": palette.get("muted", "#666666"),
        "%%GRID%%": palette.get("grid", "#bbbbbb"),
        "%%SOFT%%": palette.get("accent_soft", "#e9f2f5"),
        "%%ROW%%": palette.get("row_alt", "#f7f9fa"),
        "%%SURFACE%%": palette.get("surface", "#ffffff"),
    }
    for key, value in values.items():
        css = css.replace(key, value)
    return css
