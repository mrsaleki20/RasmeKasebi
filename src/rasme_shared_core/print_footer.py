"""Consistent centered, bidirectional-safe footer for every printable report.

The approved wording remains unchanged.  Each Latin brand name is isolated so
older Windows browsers do not reorder mixed Persian/Latin text unexpectedly.
"""

FOOTER_TEXT = "".join(chr(code) for code in (
    82, 97, 115, 109, 101, 32, 75, 97, 115, 101, 98, 105, 32, 124, 32,
    1605, 1581, 1589, 1608, 1604, 1740, 32, 1575, 1586, 32,
    65, 76, 77, 65, 83, 32, 71, 82, 79, 85, 80,
))
# Excel's print footer is already centered by the &C instruction and follows
# the workbook's RTL sheet direction. Keep its approved plain text unchanged.
FOOTER_EXCEL_TEXT = FOOTER_TEXT

FOOTER_INNER_HTML = (
    '<span class="footer-latin" dir="ltr">Rasme Kasebi</span>'
    '<span class="footer-persian" dir="rtl"> | محصولی از </span>'
    '<span class="footer-latin" dir="ltr">ALMAS GROUP</span>'
)

FOOTER_CSS = """
.footer{direction:rtl;unicode-bidi:isolate;text-align:center;white-space:nowrap;
  display:block;line-height:1.8}
.footer-latin{direction:ltr;unicode-bidi:isolate;display:inline-block}
.footer-persian{direction:rtl;unicode-bidi:isolate;display:inline-block}
"""


def footer_html(class_name="footer"):
    """Return a centered footer with logical RTL sequence and isolated LTR brands."""
    safe_class = str(class_name or "footer").replace('"', "")
    return (
        '<footer class="{}" lang="fa" dir="rtl" aria-label="{}">{}</footer>'
        .format(safe_class, FOOTER_TEXT, FOOTER_INNER_HTML)
    )
