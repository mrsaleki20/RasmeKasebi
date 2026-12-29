"""چاپ بارکد و لیبل مستقل برای هر کارتن محموله.

دو قالب خروجی پشتیبانی می‌شود:
* چاپگر لیبل‌زن: هر لیبل روی یک صفحه با ابعاد میلی‌متری قابل تنظیم.
* کاغذ A4/A5: انتخاب مستقل اندازهٔ برگه؛ A4 از چیدمان ۴/۶/۸ و A5 از چیدمان ۲/۴ لیبل پشتیبانی می‌کند.

شناسهٔ بارنامه بین تمام لیبل‌های محموله ثابت است؛ بارکد شامل شناسهٔ مستقل
هر کارتن است تا اسکن آن در آینده همان بسته را از سایر بسته‌ها متمایز کند.
"""
import base64
import html
import re
import tempfile
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import messagebox, ttk

from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_rtl_caption_button, build_rtl_field_caption, theme_colors,
)
from rasme_kasebi_persian.ui.local_printing import open_local_html_file
from rasme_kasebi_persian.ui.print_preferences import get_print_settings
from rasme_kasebi_persian.ui.language_style import translate_caption
from rasme_shared_core.persian_text import to_persian_digits, to_standard_digits

MAX_LABELS_PER_PRINT = 500
DEFAULT_LABEL_WIDTH_MM = 100
DEFAULT_LABEL_HEIGHT_MM = 150
MIN_LABEL_DIMENSION_MM = 30
MAX_LABEL_WIDTH_MM = 200
MAX_LABEL_HEIGHT_MM = 300
A4_LABELS_PER_PAGE = 4
A4_LABEL_LAYOUTS = {4: (2, 2), 6: (2, 3), 8: (2, 4)}
A5_LABEL_LAYOUTS = {2: (1, 2), 4: (2, 2)}
LABEL_SIZE_PRESETS = (
    ("۱۰۰ × ۱۵۰ میلی‌متر", 100.0, 150.0),
    ("۴ × ۶ اینچ (۱۰۱٫۶ × ۱۵۲٫۴ میلی‌متر)", 101.6, 152.4),
    ("۱۰۰ × ۱۰۰ میلی‌متر", 100.0, 100.0),
    ("۱۰۰ × ۷۵ میلی‌متر", 100.0, 75.0),
    ("۵۰ × ۳۰ میلی‌متر", 50.0, 30.0),
    ("اندازهٔ سفارشی", None, None),
)

# Code 39 patterns: each code has nine alternating bar/space elements;
# "w" is a wide element and "n" is a narrow element. The asterisks are
# the standard start/stop characters required by Code 39 readers.
_CODE39 = {
    "0": "nnnwwnwnn", "1": "wnnwnnnnw", "2": "nnwwnnnnw", "3": "wnwwnnnnn",
    "4": "nnnwwnnnw", "5": "wnnwwnnnn", "6": "nnwwwnnnn", "7": "nnnwnnwnw",
    "8": "wnnwnnwnn", "9": "nnwwnnwnn", "A": "wnnnnwnnw", "B": "nnwnnwnnw",
    "C": "wnwnnwnnn", "D": "nnnnwwnnw", "E": "wnnnwwnnn", "F": "nnwnwwnnn",
    "G": "nnnnnwwnw", "H": "wnnnnwwnn", "I": "nnwnnwwnn", "J": "nnnnwwwnn",
    "K": "wnnnnnnww", "L": "nnwnnnnww", "M": "wnwnnnnwn", "N": "nnnnwnnww",
    "O": "wnnnwnnwn", "P": "nnwnwnnwn", "Q": "nnnnnnwww", "R": "wnnnnnwwn",
    "S": "nnwnnnwwn", "T": "nnnnwnwwn", "U": "wwnnnnnnw", "V": "nwwnnnnnw",
    "W": "wwwnnnnnn", "X": "nwnnwnnnw", "Y": "wwnnwnnnn", "Z": "nwwnwnnnn",
    "-": "nwnnnnwnw", ".": "wwnnnnwnn", " ": "nwwnnnwnn", "$": "nwnwnwnnn",
    "/": "nwnwnnnwn", "+": "nwnnnwnwn", "%": "nnnwnwnwn", "*": "nwnnwnwnn",
}


def _text(value):
    return html.escape(str(value or "").strip())


def _caption(value):
    return _text(translate_caption(value))


def _resolve_sheet_paper_size(value=None):
    """Resolve an explicit A4/A5 choice; otherwise follow the global print default."""
    candidate = str(value or "").strip().upper()
    if candidate in ("A4", "A5"):
        return candidate
    try:
        return "A5" if get_print_settings().get("paper_size") == "A5" else "A4"
    except Exception:
        return "A4"


def parse_label_count(value, title):
    """عدد صحیح مثبت را از متن فارسی یا لاتین می‌خواند."""
    raw = to_standard_digits(str(value or "")).strip().replace(",", "").replace("٬", "")
    if not raw.isdigit() or int(raw) < 1:
        raise ValueError("{} باید عدد صحیح و بزرگ‌تر از صفر باشد.".format(title))
    result = int(raw)
    if result > MAX_LABELS_PER_PRINT and title == "تعداد کل کارتن‌ها":
        raise ValueError("در هر نوبت حداکثر {} لیبل قابل چاپ است.".format(
            to_persian_digits(str(MAX_LABELS_PER_PRINT))))
    return result


def parse_label_dimension(value, title, maximum):
    """ابعاد لیبل را به میلی‌متر و با محدودهٔ ایمن می‌خواند."""
    raw = to_standard_digits(str(value or "")).strip()
    raw = raw.replace("٬", "").replace(",", ".").replace("٫", ".").replace(" ", "")
    try:
        number = float(raw)
    except (TypeError, ValueError):
        raise ValueError("{} را بر حسب میلی‌متر وارد کنید؛ اعشار نیز مجاز است.".format(title))
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError("{} باید یک عدد معتبر باشد.".format(title))
    if not MIN_LABEL_DIMENSION_MM <= number <= maximum:
        raise ValueError("{} باید بین {} و {} میلی‌متر باشد.".format(
            title, to_persian_digits(str(MIN_LABEL_DIMENSION_MM)), to_persian_digits(str(maximum))))
    return round(number, 1)


def _cargo_mark_text(item):
    value = item.get("cargo_mark") or item.get("cargo_mark_snapshot") or ""
    if not value:
        marks = []
        for line in (item.get("lines") or []):
            mark = str(line.get("cargo_mark") or "").strip()
            if mark and mark not in marks:
                marks.append(mark)
        value = "، ".join(marks)
    return str(value or "").strip()


def _barcode_value(document_no, carton_number, total_cartons):
    """Return a stable printable Code 39 value unique to this carton."""
    raw = to_standard_digits(str(document_no or "BAR" )).upper().strip()
    raw = re.sub(r"[^A-Z0-9.\- $/+%]", "-", raw)
    raw = re.sub(r"-+", "-", raw).strip("- ") or "BAR"
    padding = max(2, len(str(int(total_cartons))))
    return "{}-P{}".format(raw, str(int(carton_number)).zfill(padding))


def _code39_svg(value):
    """Produce a standards-based Code 39 barcode as a dependency-free SVG."""
    payload = str(value or "").upper()
    payload = "".join(char if char in _CODE39 and char != "*" else "-" for char in payload)
    encoded = "*{}*".format(payload)
    narrow_mm = 0.25
    wide_ratio = 2
    quiet_units = 10
    x = quiet_units
    rectangles = []
    for char_index, character in enumerate(encoded):
        pattern = _CODE39[character]
        for part_index, width_code in enumerate(pattern):
            width_units = wide_ratio if width_code == "w" else 1
            if part_index % 2 == 0:  # even elements are black bars
                rectangles.append('<rect x="{}" y="4" width="{}" height="58"/>'.format(x, width_units))
            x += width_units
        if char_index != len(encoded) - 1:
            x += 1  # Code 39 inter-character gap
    total_units = x + quiet_units
    physical_width = total_units * narrow_mm
    physical_height = 66 * narrow_mm
    return (
        '<svg class="barcode-svg" xmlns="http://www.w3.org/2000/svg" role="img" '
        'aria-label="بارکد {}" viewBox="0 0 {} 66" width="{:.2f}mm" height="{:.2f}mm" '
        'preserveAspectRatio="xMidYMid meet"><rect x="0" y="0" width="{}" height="66" fill="#fff"/>'
        '<g fill="#111">{}</g></svg>'
    ).format(_text(payload), total_units, physical_width, physical_height, total_units, "".join(rectangles))


def _font_data_uri():
    try:
        from rasme_kasebi_persian.ui.font_asset import resolve_vazirmatn_font_path
        font_path = resolve_vazirmatn_font_path()
        return base64.b64encode(font_path.read_bytes()).decode("ascii")
    except OSError:
        return ""


def _label_html(item, number, total, packaging_type, label_width_mm, barcode_height_mm=12):
    cargo_no = str(item.get("document_no", "") or "").strip()
    cargo_mark = _cargo_mark_text(item)
    barcode_value = _barcode_value(cargo_no, number, total)
    inner_width = max(24, int(label_width_mm) - 14)
    cargo_font_pt = max(8, min(22, (inner_width / max(1, len(cargo_no)) / 0.55) * 2.8346))
    return (
        '<section class="label">'
        '<div class="caption">{waybill_caption}</div>'
        '<div class="cargo-no" dir="ltr" style="font-size:{cargo_font:.1f}pt">{cargo}</div>'
        '<div class="barcode-wrap">{barcode}</div>'
        '<div class="barcode-text" dir="ltr">{barcode_value}</div>'
        '<div class="mark">{cargo_mark_caption}: <strong>{mark}</strong></div>'
        '<div class="packaging">{packaging_caption}: <strong>{packaging}</strong></div>'
        '<div class="carton">{package_caption} <b>{n} از {t}</b></div>'
        '</section>'
    ).format(
        waybill_caption=_caption("شمارهٔ بارنامه"), cargo_mark_caption=_caption("علامت بار"),
        packaging_caption=_caption("نوع بسته‌بندی"), package_caption=_caption("بستهٔ"),
        cargo_font=cargo_font_pt, cargo=_text(cargo_no),
        barcode=_code39_svg(barcode_value), barcode_value=_text(barcode_value),
        mark=_text(to_persian_digits(cargo_mark)) or "—",
        packaging=_text(packaging_type or "کارتن"),
        n=to_persian_digits(str(number)), t=to_persian_digits(str(total)),
    )


def _normalize_packaging_counts(packaging_counts, total):
    """Normalize type/count pairs, preserving their order on the printed labels."""
    if packaging_counts is None:
        return [("کارتن", int(total))]
    normalized = []
    for item in packaging_counts:
        if isinstance(item, dict):
            kind = item.get("type") or item.get("name") or "کارتن"
            raw_count = item.get("count", 0)
        else:
            try:
                kind, raw_count = item[0], item[1]
            except (TypeError, IndexError):
                raise ValueError("نوع و تعداد بسته‌بندی معتبر نیست.")
        kind = str(kind or "").strip()[:40]
        if not kind:
            continue
        try:
            count_text = to_standard_digits(str(raw_count or "")).strip().replace(",", "").replace("٬", "")
            count = int(count_text or "0")
        except (TypeError, ValueError):
            raise ValueError("تعداد هر نوع بسته‌بندی باید عدد صحیح باشد.")
        if count < 0:
            raise ValueError("تعداد بسته‌بندی نمی‌تواند منفی باشد.")
        if count:
            normalized.append((kind, count))
    if not normalized:
        raise ValueError("حداقل تعداد یک نوع بسته‌بندی را وارد کنید.")
    actual_total = sum(count for _, count in normalized)
    if actual_total != int(total):
        raise ValueError("مجموع تعداد بسته‌بندی‌ها با تعداد کل بسته‌ها برابر نیست.")
    if actual_total > MAX_LABELS_PER_PRINT:
        raise ValueError("در هر نوبت حداکثر {} لیبل قابل چاپ است.".format(
            to_persian_digits(str(MAX_LABELS_PER_PRINT))))
    return normalized


def build_cargo_label_html(item, total_cartons, first_carton=1, output_mode="a4",
                           label_width_mm=DEFAULT_LABEL_WIDTH_MM,
                           label_height_mm=DEFAULT_LABEL_HEIGHT_MM,
                           packaging_counts=None, a4_labels_per_page=A4_LABELS_PER_PAGE,
                           sheet_paper_size=None):
    """Build A4/A5 label sheets or custom-sized label-printer output.

    ``sheet_paper_size`` explicitly overrides the global paper preference for
    this label job only. Omitting it retains the historical global-default behavior.
    """
    total = int(total_cartons)
    first = int(first_carton)
    if total < 1 or total > MAX_LABELS_PER_PRINT or first < 1 or first > total:
        raise ValueError("تعداد بسته‌ها یا شمارهٔ شروع معتبر نیست؛ حداکثر ۵۰۰ لیبل در هر نوبت مجاز است.")
    mode = str(output_mode or "a4").strip().lower()
    if mode not in ("a4", "label"):
        raise ValueError("قالب چاپ انتخاب‌شده معتبر نیست.")
    if mode == "label":
        label_width_mm = float(label_width_mm)
        label_height_mm = float(label_height_mm)
        if not MIN_LABEL_DIMENSION_MM <= label_width_mm <= MAX_LABEL_WIDTH_MM:
            raise ValueError("عرض لیبل خارج از محدودهٔ مجاز است.")
        if not MIN_LABEL_DIMENSION_MM <= label_height_mm <= MAX_LABEL_HEIGHT_MM:
            raise ValueError("ارتفاع لیبل خارج از محدودهٔ مجاز است.")
    else:
        sheet_paper_size = _resolve_sheet_paper_size(sheet_paper_size)
        sheet_layouts = A5_LABEL_LAYOUTS if sheet_paper_size == "A5" else A4_LABEL_LAYOUTS
        try:
            a4_labels_per_page = int(a4_labels_per_page)
        except (TypeError, ValueError):
            a4_labels_per_page = A4_LABELS_PER_PAGE
        if a4_labels_per_page not in sheet_layouts:
            a4_labels_per_page = 4
        columns, _rows = sheet_layouts[a4_labels_per_page]
        sheet_width_mm = 136 if sheet_paper_size == "A5" else 198
        sheet_height_mm = 198 if sheet_paper_size == "A5" else 285
        label_width_mm = (sheet_width_mm - 2 * max(0, columns - 1)) / columns
        label_height_mm = sheet_height_mm / sheet_layouts[a4_labels_per_page][1]

    normalized_counts = _normalize_packaging_counts(packaging_counts, total)
    package_types = []
    for kind, count in normalized_counts:
        package_types.extend([kind] * count)

    font_uri = _font_data_uri()
    font_face = (
        "@font-face{font-family:'Vazirmatn';src:url(data:font/ttf;base64,%s) format('truetype');}"
        % font_uri if font_uri else ""
    )
    labels = [
        _label_html(item, number, total, package_types[number - 1], label_width_mm)
        for number in range(first, total + 1)
    ]
    if mode == "label":
        page_blocks = "\n".join(labels)
        page_css = """@page {{ size: {width}mm {height}mm; margin: 0; }}
.label {{ width: {width}mm; height: {height}mm; padding: 5mm 4mm; margin: 0; border: 0.3mm solid #111; page-break-after: always; break-after: page; }}
.label:last-child {{ page-break-after: auto; break-after: auto; }}""".format(width=label_width_mm, height=label_height_mm)
        screen_css = ".label{margin:8mm auto!important;background:#fff;box-shadow:0 1px 5px #aaa}"
    else:
        sheet_paper_size = _resolve_sheet_paper_size(sheet_paper_size)
        sheet_layouts = A5_LABEL_LAYOUTS if sheet_paper_size == "A5" else A4_LABEL_LAYOUTS
        columns, rows_per_page = sheet_layouts[a4_labels_per_page]
        sheet_width_mm = 136 if sheet_paper_size == "A5" else 198
        sheet_height_mm = 198 if sheet_paper_size == "A5" else 285
        sheets = []
        for start in range(0, len(labels), a4_labels_per_page):
            sheets.append('<div class="paper-sheet sheet-{paper} labels-{count}">{content}</div>'.format(
                paper=sheet_paper_size.lower(), count=a4_labels_per_page,
                content="\n".join(labels[start:start + a4_labels_per_page])))
        page_blocks = "\n".join(sheets)
        page_css = """@page {{ size: {paper} portrait; margin: 6mm; }}
.paper-sheet {{ width: {width}mm; height: {height}mm; display: grid; grid-template-columns: repeat({columns}, minmax(0, 1fr)); grid-template-rows: repeat({rows}, minmax(0, 1fr)); gap: 2mm; page-break-after: always; break-after: page; overflow: hidden; }}
.paper-sheet:last-child {{ page-break-after: auto; break-after: auto; }}
.paper-sheet .label {{ width: auto; height: auto; min-width: 0; min-height: 0; padding: 3mm 2mm; margin: 0; border: 0.25mm dashed #555; overflow: hidden; }}
.paper-sheet.labels-6 .barcode-wrap {{ min-height: 13mm; margin-top: 1mm; }}
.paper-sheet.labels-6 .barcode-svg {{ max-height: 12mm; }}
.paper-sheet.labels-6 .mark {{ font-size: 11pt; margin-top: 1.5mm; }}
.paper-sheet.labels-6 .packaging {{ font-size: 10pt; margin-top: 1mm; }}
.paper-sheet.labels-6 .carton {{ font-size: 16pt; margin-top: 1mm; }}
.paper-sheet.labels-8 .caption {{ font-size: 7pt; margin-bottom: 0.5mm; }}
.paper-sheet.labels-8 .cargo-no {{ font-size: 8pt !important; }}
.paper-sheet.labels-8 .barcode-wrap {{ min-height: 9mm; margin-top: 0.5mm; }}
.paper-sheet.labels-8 .barcode-svg {{ max-height: 8mm; }}
.paper-sheet.labels-8 .barcode-text {{ font-size: 5pt; }}
.paper-sheet.labels-8 .mark {{ font-size: 9pt; margin-top: 0.8mm; }}
.paper-sheet.labels-8 .packaging {{ font-size: 8pt; margin-top: 0.5mm; }}
.paper-sheet.labels-8 .carton {{ font-size: 13pt; margin-top: 0.5mm; }}
.paper-sheet.sheet-a5 .label {{ padding: 1.5mm 1mm; }}
.paper-sheet.sheet-a5 .caption {{ font-size: 7pt; margin-bottom: 0.5mm; }}
.paper-sheet.sheet-a5 .cargo-no {{ font-size: 8pt !important; }}
.paper-sheet.sheet-a5 .barcode-wrap {{ min-height: 10mm; margin-top: 0.6mm; }}
.paper-sheet.sheet-a5 .barcode-svg {{ max-height: 9mm; }}
.paper-sheet.sheet-a5 .barcode-text {{ font-size: 5pt; margin-top: 0.2mm; }}
.paper-sheet.sheet-a5 .mark {{ font-size: 9pt; margin-top: 0.6mm; }}
.paper-sheet.sheet-a5 .packaging {{ font-size: 7.5pt; margin-top: 0.4mm; }}
.paper-sheet.sheet-a5 .carton {{ font-size: 12pt; margin-top: 0.5mm; }}""".format(
            paper=sheet_paper_size, width=sheet_width_mm, height=sheet_height_mm,
            columns=columns, rows=rows_per_page)
        screen_css = ".paper-sheet{margin:10mm auto!important;background:#fff;box-shadow:0 1px 5px #aaa}"

    return """<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{document_title}</title><style>
{font_face}
* {{ box-sizing: border-box; }}
html, body {{ margin: 0; padding: 0; font-family: 'Vazirmatn', Tahoma, sans-serif; color: #111; background: #e5e7eb; }}
.toolbar {{ direction: rtl; display: flex; gap: 12px; align-items: center; flex-wrap: wrap; padding: 10px 14px; margin: 0 auto; max-width: 1000px; font: 10pt Tahoma,sans-serif; }}
.toolbar button {{ border: 0; border-radius: 5px; background: #176b87; color: #fff; padding: 8px 18px; font: bold 10pt Tahoma,sans-serif; cursor: pointer; }}
.caption {{ font-size: 9pt; color: #444; margin: 0 0 1.5mm; text-align: center; }}
.label {{ display: flex; flex-direction: column; justify-content: center; align-items: center; text-align: center; background: #fff; direction: rtl; }}
.cargo-no {{ max-width: 100%; font-weight: 700; line-height: 1.25; direction: ltr; unicode-bidi: isolate; overflow-wrap: anywhere; }}
.barcode-wrap {{ width: 100%; min-height: 18mm; margin: 2mm auto 0; display: flex; align-items: center; justify-content: center; overflow: hidden; }}
.barcode-svg {{ display: block; max-width: 96%; max-height: 17mm; height: auto; }}
.barcode-text {{ direction: ltr; unicode-bidi: isolate; font: 6.5pt monospace; line-height: 1.1; max-width: 100%; overflow-wrap: anywhere; margin-top: 0.5mm; }}
.mark {{ font-size: 15pt; font-weight: 700; line-height: 1.4; margin-top: 3mm; overflow-wrap: anywhere; }}
.packaging {{ font-size: 12pt; font-weight: 700; line-height: 1.35; margin-top: 1.5mm; overflow-wrap: anywhere; }}
.carton {{ font-size: 20pt; font-weight: 700; line-height: 1.3; margin-top: 2mm; }}
{page_css}
@media screen {{ {screen_css} }}
@media print {{ html, body {{ background: #fff; }} .toolbar {{ display: none !important; }} .label {{ box-shadow: none !important; }} }}
</style></head><body>
<div class="toolbar"><button type="button" onclick="window.print()">{print_button}</button><span>{preview_note}</span></div>
{page_blocks}
</body></html>""".format(
        document_title=_caption("چاپ لیبل بارنامه"), print_button=_caption("چاپ لیبل‌ها"),
        preview_note=_caption("پیش‌نمایش آماده است؛ چاپگر مناسب را در پنجرهٔ چاپ انتخاب کنید."),
        font_face=font_face, page_css=page_css, screen_css=screen_css, page_blocks=page_blocks,
    )


def write_cargo_label_file(item, total_cartons, first_carton=1, output_mode="a4",
                           label_width_mm=DEFAULT_LABEL_WIDTH_MM,
                           label_height_mm=DEFAULT_LABEL_HEIGHT_MM,
                           packaging_counts=None, a4_labels_per_page=A4_LABELS_PER_PAGE,
                           sheet_paper_size=None):
    directory = Path(tempfile.gettempdir()) / "RasmeKasebi" / "print"
    directory.mkdir(parents=True, exist_ok=True)
    safe_number = re.sub(r"[^A-Za-z0-9_-]+", "_", str(item.get("document_no") or "cargo"))
    suffix = uuid.uuid4().hex[:8]
    path = directory / "cargo_label_{}_{}.html".format(safe_number, suffix)
    path.write_text(build_cargo_label_html(
        item, total_cartons, first_carton, output_mode, label_width_mm, label_height_mm,
        packaging_counts=packaging_counts, a4_labels_per_page=a4_labels_per_page,
        sheet_paper_size=sheet_paper_size,
    ), encoding="utf-8")
    return path


def _audit_root_for(parent):
    node = parent
    for _ in range(12):
        if node is None:
            return None
        if getattr(node, "_rasme_audit_trail_service", None) is not None:
            return node
        node = getattr(node, "master", None)
    try:
        node = parent.winfo_toplevel()
        if getattr(node, "_rasme_audit_trail_service", None) is not None:
            return node
    except Exception:
        pass
    return None


def open_cargo_label_dialog(parent, item, font_family="Vazirmatn", theme_name="ذغالی و طلایی"):
    """Choose packaging mix and print on A4 or a label printer."""
    colors = theme_colors(theme_name)
    window = tk.Toplevel(parent)
    window.title("چاپ لیبل بارنامه")
    window.configure(bg=colors["surface"])
    window.transient(parent.winfo_toplevel())
    window.resizable(True, True)
    # Keep actions visible while letting smaller/low-resolution displays scroll
    # the long setup form instead of expanding past the desktop work area.
    content_host = tk.Frame(window, bg=colors["surface"])
    content_host.pack(fill="both", expand=True, padx=10, pady=(9, 3))
    scroll_canvas = tk.Canvas(
        content_host, bg=colors["surface"], highlightthickness=0, borderwidth=0,
    )
    scroll_bar = ttk.Scrollbar(content_host, orient="vertical", command=scroll_canvas.yview)
    scroll_canvas.configure(yscrollcommand=scroll_bar.set)
    scroll_bar.pack(side="left", fill="y")
    scroll_canvas.pack(side="right", fill="both", expand=True)
    body = tk.Frame(scroll_canvas, bg=colors["surface"])
    body_window_id = scroll_canvas.create_window((0, 0), window=body, anchor="nw")

    def _update_label_scroll_region(_event=None):
        try:
            scroll_canvas.configure(scrollregion=scroll_canvas.bbox("all"))
        except tk.TclError:
            pass

    def _fit_label_body_width(event):
        try:
            scroll_canvas.itemconfigure(body_window_id, width=max(1, int(event.width)))
        except tk.TclError:
            pass

    def _label_mousewheel(event):
        try:
            delta = int(getattr(event, "delta", 0) or 0)
            if delta:
                scroll_canvas.yview_scroll(-1 if delta > 0 else 1, "units")
            elif getattr(event, "num", None) == 4:
                scroll_canvas.yview_scroll(-1, "units")
            elif getattr(event, "num", None) == 5:
                scroll_canvas.yview_scroll(1, "units")
        except tk.TclError:
            pass
        return "break"

    # A unique bindtag lets the mouse wheel work even while the pointer is over
    # an Entry/Combobox/Label inside the canvas, without changing app-wide binds.
    scroll_tag = "RasmeCargoLabelScroll{}".format(window.winfo_id())
    scroll_events = ("<MouseWheel>", "<Button-4>", "<Button-5>")
    for _wheel_event in scroll_events:
        scroll_canvas.bind_class(scroll_tag, _wheel_event, _label_mousewheel, add="+")

    def _tag_scroll_tree(widget):
        try:
            tags = widget.bindtags()
            if scroll_tag not in tags:
                widget.bindtags((scroll_tag,) + tuple(tags))
        except tk.TclError:
            pass
        for child in widget.winfo_children():
            _tag_scroll_tree(child)

    body.bind("<Configure>", _update_label_scroll_region, add="+")
    scroll_canvas.bind("<Configure>", _fit_label_body_width, add="+")
    _tag_scroll_tree(body)

    try:
        label_paper_size = "A5" if get_print_settings().get("paper_size") == "A5" else "A4"
    except Exception:
        label_paper_size = "A4"
    label_sheet_layouts = A5_LABEL_LAYOUTS if label_paper_size == "A5" else A4_LABEL_LAYOUTS
    label_sheet_options = {
        count: "{} لیبل در هر برگه".format(to_persian_digits(str(count)))
        for count in sorted(label_sheet_layouts)
    }

    cargo_no = str(item.get("document_no", "") or "").strip()
    tk.Label(body, text="بارنامه: {}    علامت بار: {}".format(
                 cargo_no, to_persian_digits(_cargo_mark_text(item)) or "—"),
             bg=colors["surface"], fg=colors["text"], font=(font_family, 10, "bold"),
             anchor="e", justify="right", wraplength=480).pack(fill="x")

    build_rtl_field_caption(body, "تعداد هر نوع بسته‌بندی را وارد کنید", font_family, 9,
                            colors["surface"], colors["text"], bold=True).pack(fill="x", anchor="e", pady=(10, 2))
    packaging_frame = tk.Frame(body, bg=colors["surface"])
    packaging_frame.pack(fill="x", anchor="e")
    tk.Label(packaging_frame, text="نوع بسته‌بندی", bg=colors["surface"], fg=colors["text"],
             font=(font_family, 8, "bold"), anchor="e").grid(row=0, column=1, sticky="ew", padx=4, pady=3)
    tk.Label(packaging_frame, text="تعداد", bg=colors["surface"], fg=colors["text"],
             font=(font_family, 8, "bold"), anchor="e").grid(row=0, column=0, sticky="ew", padx=4, pady=3)
    packaging_rows = []
    packaging_choices = ["کارتن", "جعبه", "گونی", "کیسه", "پالت", "بشکه", "سایر"]

    summary_var = tk.StringVar(value="۰")

    def _read_qty(variable):
        raw = to_standard_digits(str(variable.get() or "")).strip().replace(",", "").replace("٬", "")
        if not raw:
            return 0
        if not raw.isdigit():
            raise ValueError("تعداد هر نوع بسته‌بندی باید عدد صحیح نامنفی باشد.")
        return int(raw)

    def update_total(*_args):
        total_value = 0
        valid = True
        for row in packaging_rows:
            try:
                value = _read_qty(row["qty"])
                if value < 0:
                    valid = False
                    break
                total_value += value
            except ValueError:
                valid = False
                break
        if valid:
            summary_var.set(to_persian_digits(str(total_value)))
        else:
            summary_var.set("نامعتبر")

    def add_packaging_row(default_type=None):
        if len(packaging_rows) >= len(packaging_choices):
            messagebox.showinfo("نوع بسته‌بندی", "همهٔ انواع بسته‌بندی پیش‌فرض اضافه شده‌اند.", parent=window)
            return
        used = [row["type"].get() for row in packaging_rows]
        candidate = default_type or next((value for value in packaging_choices if value not in used), "سایر")
        row_frame = tk.Frame(packaging_frame, bg=colors["surface"])
        _tag_scroll_tree(row_frame)
        row_index = len(packaging_rows) + 1
        row_frame.grid(row=row_index, column=0, columnspan=2, sticky="ew")
        type_var = tk.StringVar(value=candidate)
        qty_var = tk.StringVar(value="۱")
        selector = ttk.Combobox(row_frame, textvariable=type_var, values=packaging_choices,
                                state="readonly", justify="right", font=(font_family, 9), width=18)
        selector.pack(side="right", fill="x", expand=True, padx=(4, 8), pady=2)
        quantity = ttk.Entry(row_frame, textvariable=qty_var, justify="right", font=(font_family, 9), width=10)
        quantity.pack(side="right", padx=4, pady=2)
        # Newly added rows are created after the initial canvas setup; tag
        # their entries as well so wheel scrolling works over every control.
        _tag_scroll_tree(row_frame)
        row = {"type": type_var, "qty": qty_var, "frame": row_frame, "selector": selector, "entry": quantity}
        packaging_rows.append(row)
        qty_var.trace_add("write", update_total)
        type_var.trace_add("write", update_total)
        update_total()

    def remove_packaging_row(frame, old_index):
        if len(packaging_rows) <= 1:
            messagebox.showinfo("نوع بسته‌بندی", "حداقل یک نوع بسته‌بندی باید باقی بماند.", parent=window)
            return
        found = next((row for row in packaging_rows if row["frame"] is frame), None)
        if found is not None:
            packaging_rows.remove(found)
            frame.destroy()
            for index, row in enumerate(packaging_rows, start=1):
                row["frame"].grid_configure(row=index, column=0, columnspan=2, sticky="ew")
            update_total()

    packaging_frame.columnconfigure(0, weight=1)
    packaging_frame.columnconfigure(1, weight=2)
    initial_type = str(item.get("packaging_type") or item.get("package_type") or "کارتن")
    add_packaging_row(initial_type if initial_type in packaging_choices else "کارتن")
    summary_frame = tk.Frame(body, bg=colors["surface"])
    summary_frame.pack(fill="x", pady=(2, 4), anchor="e")
    tk.Label(summary_frame, text="تعداد کل بسته‌ها:", bg=colors["surface"], fg=colors["text"],
             font=(font_family, 9, "bold"), anchor="e", justify="right").pack(side="right")
    tk.Label(summary_frame, textvariable=summary_var, bg=colors["surface"], fg=colors["text"],
             font=(font_family, 9, "bold"), anchor="e", justify="right", width=6).pack(
                 side="right", padx=(5, 0))

    first_var = tk.StringVar(value=to_persian_digits("1"))
    build_rtl_field_caption(body, "شروع از شمارهٔ بسته", font_family, 9, colors["surface"],
                            colors["text"], bold=True).pack(fill="x", anchor="e", pady=(6, 2))
    first_entry = ttk.Entry(body, textvariable=first_var, justify="right", font=(font_family, 10))
    first_entry.pack(fill="x", ipady=3)

    build_rtl_field_caption(body, "قالب چاپ", font_family, 9, colors["surface"], colors["text"],
                            bold=True).pack(fill="x", anchor="e", pady=(12, 3))
    mode_var = tk.StringVar(value="a4")
    mode_row = tk.Frame(body, bg=colors["surface"])
    mode_row.pack(fill="x", anchor="e")
    tk.Radiobutton(
        mode_row, text="چاپ روی برگه", variable=mode_var, value="a4",
        bg=colors["surface"], fg=colors["text"], activebackground=colors["surface"],
        selectcolor=colors["surface"], font=(font_family, 9), anchor="e", justify="right",
    ).pack(side="right", padx=(0, 12))
    tk.Radiobutton(
        mode_row, text="چاپگر لیبل‌زن", variable=mode_var, value="label",
        bg=colors["surface"], fg=colors["text"], activebackground=colors["surface"],
        selectcolor=colors["surface"], font=(font_family, 9), anchor="e", justify="right",
    ).pack(side="right")

    build_rtl_field_caption(body, "اندازهٔ برگهٔ چاپ لیبل", font_family, 8,
                            colors["surface"], colors["text"], bold=True).pack(
                                fill="x", anchor="e", pady=(6, 2))
    sheet_size_row = tk.Frame(body, bg=colors["surface"])
    sheet_size_row.pack(fill="x", anchor="e")
    sheet_paper_var = tk.StringVar(value=label_paper_size)
    sheet_size_buttons = []
    for _paper_size in ("A4", "A5"):
        _button = tk.Radiobutton(
            sheet_size_row, text="برگهٔ {}".format(_paper_size),
            variable=sheet_paper_var, value=_paper_size,
            bg=colors["surface"], fg=colors["text"], activebackground=colors["surface"],
            selectcolor=colors["surface"], font=(font_family, 9), anchor="e", justify="right",
        )
        _button.pack(side="right", padx=(0, 12))
        sheet_size_buttons.append(_button)

    a4_layout_row = tk.Frame(body, bg=colors["surface"])
    a4_layout_row.pack(fill="x", pady=(5, 0))
    a4_count_caption = build_rtl_field_caption(
        a4_layout_row, "تعداد لیبل در هر برگه {}".format(label_paper_size), font_family, 8,
        colors["surface"], colors["text"], bold=True)
    a4_count_caption.pack(side="right", padx=(8, 4))
    default_sheet_count = 4 if 4 in label_sheet_options else min(label_sheet_options)
    a4_count_var = tk.StringVar(value=label_sheet_options[default_sheet_count])
    a4_count_combo = ttk.Combobox(
        a4_layout_row, textvariable=a4_count_var,
        values=tuple(label_sheet_options[count] for count in sorted(label_sheet_options)),
        state="readonly", justify="right", font=(font_family, 9), width=22,
    )
    a4_count_combo.pack(side="right", fill="x", expand=True, padx=4)

    def update_sheet_layout_options(*_args):
        selected_size = "A5" if sheet_paper_var.get() == "A5" else "A4"
        layouts = A5_LABEL_LAYOUTS if selected_size == "A5" else A4_LABEL_LAYOUTS
        current_count = next((count for count, label in label_sheet_options.items()
                              if label == a4_count_var.get()), None)
        label_sheet_options.clear()
        label_sheet_options.update({
            count: "{} لیبل در هر برگه".format(to_persian_digits(str(count)))
            for count in sorted(layouts)
        })
        a4_count_combo.configure(values=tuple(label_sheet_options[count]
                                               for count in sorted(label_sheet_options)))
        a4_count_caption.configure(text="تعداد لیبل در هر برگه {}".format(selected_size))
        if current_count not in layouts:
            current_count = 4 if 4 in layouts else min(layouts)
        a4_count_var.set(label_sheet_options[current_count])

    preset_row = tk.Frame(body, bg=colors["surface"])
    preset_row.pack(fill="x", pady=(5, 0))
    build_rtl_field_caption(preset_row, "اندازهٔ آمادهٔ لیبل‌زن", font_family, 8,
                            colors["surface"], colors["text"], bold=True).pack(side="right", padx=(8, 4))
    preset_values = tuple(item[0] for item in LABEL_SIZE_PRESETS)
    preset_var = tk.StringVar(value=LABEL_SIZE_PRESETS[0][0])
    preset_combo = ttk.Combobox(preset_row, textvariable=preset_var, values=preset_values,
                                state="readonly", justify="right", font=(font_family, 9), width=30)
    preset_combo.pack(side="right", fill="x", expand=True, padx=4)

    dimensions = tk.Frame(body, bg=colors["surface"])
    dimensions.pack(fill="x", pady=(6, 0))
    width_var = tk.StringVar(value=to_persian_digits(str(DEFAULT_LABEL_WIDTH_MM)))
    height_var = tk.StringVar(value=to_persian_digits(str(DEFAULT_LABEL_HEIGHT_MM)))
    tk.Label(dimensions, text="عرض لیبل (میلی‌متر)", bg=colors["surface"], fg=colors["text"],
             font=(font_family, 8), anchor="e").grid(row=0, column=1, sticky="e", padx=(8, 2))
    width_entry = ttk.Entry(dimensions, textvariable=width_var, justify="right", width=8,
                            font=(font_family, 9))
    width_entry.grid(row=1, column=1, sticky="ew", padx=(8, 2), pady=(2, 0))
    tk.Label(dimensions, text="ارتفاع لیبل (میلی‌متر)", bg=colors["surface"], fg=colors["text"],
             font=(font_family, 8), anchor="e").grid(row=0, column=0, sticky="e", padx=(2, 8))
    height_entry = ttk.Entry(dimensions, textvariable=height_var, justify="right", width=8,
                             font=(font_family, 9))
    height_entry.grid(row=1, column=0, sticky="ew", padx=(2, 8), pady=(2, 0))
    dimensions.columnconfigure(0, weight=1)
    dimensions.columnconfigure(1, weight=1)

    help_label = tk.Label(
        body,
        text=("برای چاپ روی برگه، اندازهٔ A4 یا A5 را مستقل از تنظیم کلی چاپ انتخاب کنید. چیدمان A4 از ۴، ۶ یا ۸ لیبل و چیدمان A5 از ۲ یا ۴ لیبل در هر برگه پشتیبانی می‌کند. در حالت لیبل‌زن، اندازهٔ آماده (از جمله رول ۴×۶ اینچ) یا اندازهٔ سفارشی را بر اساس رول و درایور دستگاه انتخاب کنید. اندازه‌های واقعی چاپگرها یکسان نیست؛ پیش از چاپ انبوه، یک نمونه چاپ و اسکن کنید. بارکد هر بسته مستقل است و شمارهٔ بارنامه و علامت بار روی همهٔ بسته‌ها یکسان می‌ماند."),
        bg=colors["surface"], fg=colors.get("muted", colors["text"]),
        font=(font_family, 8), anchor="e", justify="right", wraplength=480,
    )
    help_label.pack(fill="x", pady=(8, 2))

    def display_dimension(value):
        text = ("{:.1f}".format(float(value))).rstrip("0").rstrip(".")
        return to_persian_digits(text).replace(".", "٫")

    def apply_size_preset(_event=None):
        selected = preset_var.get()
        preset = next((entry for entry in LABEL_SIZE_PRESETS if entry[0] == selected), None)
        if preset and preset[1] is not None:
            width_var.set(display_dimension(preset[1]))
            height_var.set(display_dimension(preset[2]))

    preset_combo.bind("<<ComboboxSelected>>", apply_size_preset, add="+")

    def update_dimension_state(*_args):
        is_label = mode_var.get() == "label"
        width_entry.configure(state="normal" if is_label else "disabled")
        height_entry.configure(state="normal" if is_label else "disabled")
        preset_combo.configure(state="readonly" if is_label else "disabled")
        a4_count_combo.configure(state="disabled" if is_label else "readonly")
        for button in sheet_size_buttons:
            button.configure(state="disabled" if is_label else "normal")

    sheet_paper_var.trace_add("write", update_sheet_layout_options)
    mode_var.trace_add("write", update_dimension_state)
    update_sheet_layout_options()
    update_dimension_state()

    def submit():
        try:
            counts = []
            for row in packaging_rows:
                count = _read_qty(row["qty"])
                if count < 0:
                    raise ValueError("تعداد بسته‌بندی نمی‌تواند منفی باشد.")
                if count:
                    counts.append((row["type"].get(), count))
            total = sum(count for _, count in counts)
            if total < 1:
                raise ValueError("تعداد حداقل یک نوع بسته‌بندی را وارد کنید.")
            if total > MAX_LABELS_PER_PRINT:
                raise ValueError("در هر نوبت حداکثر {} لیبل قابل چاپ است.".format(to_persian_digits(str(MAX_LABELS_PER_PRINT))))
            first = parse_label_count(first_var.get(), "شمارهٔ شروع بسته")
            if first > total:
                raise ValueError("شمارهٔ شروع بسته نباید از تعداد کل بسته‌ها بیشتر باشد.")
            mode = mode_var.get()
            width = (parse_label_dimension(width_var.get(), "عرض لیبل", MAX_LABEL_WIDTH_MM)
                     if mode == "label" else DEFAULT_LABEL_WIDTH_MM)
            height = (parse_label_dimension(height_var.get(), "ارتفاع لیبل", MAX_LABEL_HEIGHT_MM)
                      if mode == "label" else DEFAULT_LABEL_HEIGHT_MM)
            a4_labels_per_page = next((count for count, label in label_sheet_options.items()
                                        if a4_count_var.get() == label), default_sheet_count)
            selected_sheet_paper_size = sheet_paper_var.get() if mode == "a4" else None
            path = write_cargo_label_file(
                item, total, first, mode, width, height,
                packaging_counts=counts, a4_labels_per_page=a4_labels_per_page,
                sheet_paper_size=selected_sheet_paper_size,
            )
        except ValueError as exc:
            messagebox.showerror("چاپ لیبل بارنامه", str(exc), parent=window)
            return
        except Exception as exc:
            messagebox.showerror("چاپ لیبل بارنامه", "ساخت لیبل با خطا روبه‌رو شد: {}".format(exc), parent=window)
            return

        audit_root = _audit_root_for(parent)
        audit_service = getattr(audit_root, "_rasme_audit_trail_service", None) if audit_root else None
        if audit_service is not None:
            try:
                counts_summary = {kind: count for kind, count in counts}
                audit_service.record_event(
                    getattr(audit_root, "_rasme_current_user_id", "unknown"),
                    getattr(audit_root, "_rasme_current_user_name", "کاربر نامشخص"),
                    "محموله‌ها", "آماده‌سازی لیبل برای چاپ", "بارنامه", cargo_no,
                    summary={"output_mode": sheet_paper_var.get() if mode == "a4" else "لیبل‌زن",
                             "package_total": total, "first_package": first,
                             "package_types": counts_summary, "cargo_mark": to_persian_digits(_cargo_mark_text(item))},
                    outcome="آماده برای چاپ",
                )
            except Exception:
                pass
        try:
            opened = open_local_html_file(path, apply_preferences=False)
        except Exception as exc:
            opened = False
            open_error = str(exc)
        else:
            open_error = ""
        if not opened:
            message = "لیبل آماده شد، اما مرورگر به‌صورت خودکار باز نشد.\nمسیر فایل: {}".format(path)
            if open_error:
                message += "\nجزئیات: {}".format(open_error)
            messagebox.showwarning("باز کردن صفحه چاپ", message, parent=window)
        window.destroy()

    _tag_scroll_tree(body)
    footer = tk.Frame(window, bg=colors["surface"], relief="solid", bd=1)
    footer.pack(fill="x", padx=10, pady=(4, 9))
    # High-contrast, larger actions remain fixed outside the scrollable content.
    tk.Button(
        footer, text="پیش‌نمایش و چاپ", command=submit,
        font=(font_family, 10, "bold"), bg=colors.get("navy", "#243746"),
        fg="#FFFFFF", activebackground=colors.get("accent", "#176B87"),
        activeforeground="#FFFFFF", relief="raised", bd=2,
        padx=18, pady=7, cursor="hand2", takefocus=True,
    ).pack(side="right", padx=(6, 8), pady=5)
    tk.Button(
        footer, text="انصراف", command=window.destroy,
        font=(font_family, 10, "bold"), bg="#E5E7EB", fg="#111827",
        activebackground="#D1D5DB", activeforeground="#111827",
        relief="raised", bd=2, padx=18, pady=7, cursor="hand2", takefocus=True,
    ).pack(side="right", padx=6, pady=5)
    window.update_idletasks()
    requested_width = max(480, min(580, window.winfo_reqwidth()))
    requested_height = min(600, max(450, window.winfo_reqheight()))
    try:
        screen_height = max(400, int(window.winfo_screenheight()))
        requested_height = min(requested_height, screen_height - 110)
    except Exception:
        pass
    window.geometry("{}x{}".format(requested_width, max(400, requested_height)))

    def _cleanup_label_scroll_bindings(event=None):
        if event is not None and getattr(event, "widget", None) is not window:
            return
        for _wheel_event in scroll_events:
            try:
                scroll_canvas.unbind_class(scroll_tag, _wheel_event)
            except tk.TclError:
                pass

    window.bind("<Destroy>", _cleanup_label_scroll_bindings, add="+")
    window.grab_set()
    # Ensure scrollregion is correct after initial geometry negotiation.
    window.after_idle(_update_label_scroll_region)
    return window

