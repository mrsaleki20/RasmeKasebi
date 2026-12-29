"""Persian character and digit normalization shared by the application."""
import re
import unicodedata
from decimal import Decimal, InvalidOperation

PERSIAN_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
ASCII_DIGITS = "0123456789"
ARABIC_INDIC_DIGITS = "".join(chr(0x0660 + index) for index in range(10))

_PERSIAN_LETTER_MAP = str.maketrans({
    chr(0x064A): "ی",  # Arabic Yeh -> Persian Yeh
    chr(0x0643): "ک",  # Arabic Kaf -> Persian Keheh
    chr(0x0649): "ی",  # Alef Maksura -> Persian Yeh
})
# Input-only aliases for Persian forms. Keep the display/storage-normalization
# helper conservative so legacy Arabic names are not globally rewritten merely
# because they are being shown in a report or invoice.
_PERSIAN_INPUT_LETTER_MAP = str.maketrans({
    chr(0x064A): "ی", chr(0x0643): "ک", chr(0x0649): "ی",
    chr(0x0629): "ه",  # Arabic Ta Marbuta -> Persian Heh
    chr(0x0623): "ا",  # Alef with Hamza Above -> Persian Alef
    chr(0x0625): "ا",  # Alef with Hamza Below -> Persian Alef
    chr(0x0671): "ا",  # Alef Wasla -> Persian Alef
})
_TO_PERSIAN_DIGITS = str.maketrans(
    ASCII_DIGITS + ARABIC_INDIC_DIGITS,
    PERSIAN_DIGITS + PERSIAN_DIGITS,
)
_TO_STANDARD_DIGITS = str.maketrans(
    PERSIAN_DIGITS + ARABIC_INDIC_DIGITS,
    ASCII_DIGITS + ASCII_DIGITS,
)


def _as_text(value):
    return "" if value is None else str(value)


_BIDI_FORMAT_CONTROLS = frozenset(
    "\u061c\u200e\u200f"
    "\u202a\u202b\u202c\u202d\u202e"
    "\u2066\u2067\u2068\u2069"
    "\u206a\u206b\u206c\u206d\u206e\u206f"
)


def strip_bidi_format_controls(value):
    """Remove Unicode bidirectional formatting controls from display/input text.

    This is a compatibility helper for UI modules that need plain logical text.
    It deliberately preserves U+200C ZERO WIDTH NON-JOINER (Persian half-space)
    and U+200D ZERO WIDTH JOINER because they are meaningful text characters.
    """
    text = _as_text(value)
    return "".join(char for char in text if char not in _BIDI_FORMAT_CONTROLS)


def normalize_persian_letters(value):
    """Normalize the common Persian yeh/kaf variants conservatively."""
    return _as_text(value).translate(_PERSIAN_LETTER_MAP)


def normalize_persian_input_letters(value):
    """Normalize common Arabic keyboard variants when accepting Persian text.

    This wider mapping is deliberately input-only; it should not silently alter
    legacy Arabic spellings in read-only reports or printed snapshots.
    """
    return _as_text(value).translate(_PERSIAN_INPUT_LETTER_MAP)


def normalize_persian_input_text(value, convert_digits=True):
    """Canonicalize editable Persian text and optionally use Persian digits."""
    result = normalize_persian_input_letters(value)
    return to_persian_digits(result) if convert_digits else result


def to_persian_digits(value):
    """Display every numeral with Persian digits."""
    return _as_text(value).translate(_TO_PERSIAN_DIGITS)


def to_standard_digits(value):
    """Use stable internal digits for validation and calculations."""
    return _as_text(value).translate(_TO_STANDARD_DIGITS)


def to_standard_decimal_text(value):
    """Normalize localized numeric input before Decimal parsing.

    The application can receive Persian/Arabic digits, Persian decimal and
    grouping separators, pasted values with narrow spaces, and invisible
    Unicode direction/isolation controls from RTL keyboards or copied text.
    Direction controls are formatting metadata, not part of the number, so
    they are stripped before parsing. This helper is intentionally shared by
    UI validation and business services to prevent the form accepting a value
    that the service later rejects (or vice versa).
    """
    text = unicodedata.normalize("NFKC", _as_text(value))
    text = to_standard_digits(text)
    text = "".join(char for char in text if unicodedata.category(char) != "Cf")
    text = text.strip()
    # Decimal accepts an ASCII full stop; Persian/Arabic keyboards generally
    # emit U+066B. U+066C and comma-like characters are grouping separators.
    text = text.replace("\u066b", ".").replace("\u2024", ".")
    for separator in ("\u066c", "\u060c", ",", "\u00a0", "\u202f", "\u2009", "\u2007", " "):
        text = text.replace(separator, "")
    return text


def normalize_persian_display(value, convert_digits=True):
    """Normalize Persian letters and, by default, show Persian numerals."""
    result = normalize_persian_letters(value)
    return to_persian_digits(result) if convert_digits else result


def rtl_money_text(formatted_amount, currency):
    """Format a monetary value with its currency after the digits in one RTL run.

    ``formatted_amount`` is already formatted with the application's numeric
    precision and Persian digits. Currency labels are presentation-only and
    must never precede the amount in tables, reports or printed documents.
    """
    amount = normalize_persian_display(formatted_amount).strip()
    currency_text = normalize_persian_display(currency).strip()
    if not amount:
        return currency_text
    # Avoid Unicode isolate controls (LRI/PDI): classic Tk on older Windows
    # may render them as visible glyphs above or beside the text. Keep the
    # amount and currency in their normal logical order, using only the RTL
    # paragraph mark and signed-number boundaries supported by this UI.
    signed_amount = ("\u200e{}\u200e".format(amount)
                     if amount.startswith(("-", "−", "+")) else amount)
    if not currency_text:
        return "\u200f" + signed_amount
    return "\u200f{}\u00a0{}".format(signed_amount, currency_text)


def rtl_quantity_text(value, unit):
    """Format a Persian quantity as one RTL run for Tk/HTML mixed-direction cells.

    The leading RLM gives legacy Tk text layout an explicit RTL base direction;
    the regular space is kept for compatibility with existing search/tests.
    """
    amount = to_persian_digits(value)
    # Persian typography uses the Arabic decimal separator (U+066B) between
    # digits, the same separator used by money formatting. A Latin full stop
    # between two digits is replaced so quantities such as 20.22 read as ۲۰٫۲۲.
    amount = re.sub(r"(?<=[۰-۹])\.(?=[۰-۹])", "\u066b", amount)
    unit_text = normalize_persian_letters(unit)
    if not amount:
        return unit_text
    if not unit_text:
        return "\u200f" + amount
    return "\u200f{} {}".format(amount, unit_text)


def rtl_text_run(value):
    """Mark a complete Persian dashboard string as an RTL text run.

    Classic Windows Tk does not consistently infer paragraph direction when a
    Persian sentence starts with digits, punctuation, or a Latin identifier.
    A leading Right-to-Left Mark fixes the visual run without changing stored
    application values.
    """
    # Apply the same number-before-currency/unit rule to single-line labels,
    # dashboard summaries and Treeview cells, not only to long mixed-direction
    # captions that happen to contain Latin text.
    text = normalize_number_unit_order(normalize_persian_display(value))
    return text if text.startswith("\u200f") else "\u200f" + text


# Column identifiers are deliberately explicit: an ordinary text field that
# happens to contain digits must not be reclassified as a quantity or amount.
RTL_NUMERIC_TABLE_COLUMNS = frozenset({
    # Monetary values
    "amount", "balance", "opening_balance", "closing_balance",
    "debit", "credit", "unit_price", "gross_amount", "net_amount",
    "discount_amount", "vat_amount", "document_total", "final_amount",
    "paid_amount", "open_amount", "remaining_amount", "commission_amount",
    "owner_payable", "shop_margin", "cost_amount", "total_amount",
    # Additional short semantic keys used by existing screens.
    "opening", "payable", "commission", "margin", "net_unit", "price",
    "vat", "discount", "amount_minor", "balance_minor",
    # Quantities and weights
    "quantity", "qty", "base", "base_quantity", "delivered", "returned",
    "delivered_quantity", "returned_quantity", "sold_quantity",
    "net", "gross", "tare", "net_weight", "gross_weight", "tare_weight", "weight",
    "variance_quantity", "remaining", "remaining_quantity", "remaining_base_quantity",
    "available_quantity", "reserved_quantity", "total_quantity", "row",
    # Dates and timestamps
    "date", "due", "due_date", "valid_until", "time", "jalali_date",
    "invoice_date", "maturity_date", "opening_date", "transaction_date",
    "created_at", "updated_at",
})


_RTL_MONEY_DISPLAY_COLUMNS = frozenset({
    "amount", "balance", "opening_balance", "closing_balance", "debit", "credit",
    "unit_price", "gross_amount", "net_amount", "discount_amount", "vat_amount",
    "document_total", "final_amount", "paid_amount", "open_amount", "remaining_amount",
    "commission_amount", "owner_payable", "shop_margin", "cost_amount", "total_amount",
    "opening", "payable", "commission", "margin", "net_unit", "price", "vat", "discount",
})


def _group_persian_money_number(value):
    """Group a bare numeric amount for display; leave currency-bearing text intact."""
    raw = _as_text(value).strip()
    if not raw:
        return raw
    # Do not reinterpret a formatted amount like "۱۰۰٬۰۰۰ تومان", a document number,
    # or arbitrary text as a number. This formatter is called only for semantic
    # money columns, and still accepts only a bare numeric token.
    normalized = to_standard_decimal_text(raw)
    if not re.fullmatch(r"[+\-−]?\d+(?:\.\d+)?", normalized):
        return raw
    try:
        number = Decimal(normalized.replace("−", "-"))
    except (InvalidOperation, ValueError):
        return raw
    sign = ""
    if number < 0 or normalized.startswith(("-", "−")):
        sign = "−"
        number = abs(number)
    elif normalized.startswith("+"):
        sign = "+"
        number = abs(number)
    # Preserve the stored visible decimal precision; do not round financial data
    # at the widget boundary.
    canonical = format(number, "f")
    if "." in canonical:
        integer_part, fractional_part = canonical.split(".", 1)
        has_fraction = bool(fractional_part)
    else:
        integer_part, fractional_part, has_fraction = canonical, "", False
    try:
        grouped_integer = format(int(integer_part or "0"), ",").replace(",", "٬")
    except (ValueError, TypeError):
        return raw
    result = sign + grouped_integer
    if has_fraction:
        result += "٫" + fractional_part
    return to_persian_digits(result)


def rtl_table_cell_text(value, column):
    """Format semantic table values as RTL and group bare monetary amounts.

    The stored data are never modified. Monetary columns receive Persian digits
    and a Persian thousands separator only when the cell is a plain number;
    values that already include a currency label or other text are preserved.
    ``amount_minor``/``balance_minor`` are deliberately excluded because they
    can represent integer minor units rather than a user-visible currency amount.
    """
    key = str(column or "").strip().lower()
    if key not in RTL_NUMERIC_TABLE_COLUMNS:
        return _as_text(value)
    rendered = value
    if key in _RTL_MONEY_DISPLAY_COLUMNS:
        rendered = _group_persian_money_number(value)
    return rtl_text_run(rendered)


_RTL_LTR_TOKEN = re.compile(
    r"(?<!\u200e)(?:[\u0600-\u06FF]+-[0-9۰-۹٠-٩]+(?:[٫٬,./:-][0-9۰-۹٠-٩]+)*|"
    r"[+\-−]?[0-9۰-۹٠-٩]+(?:[٫٬,./:-][0-9۰-۹٠-٩]+)*|"
    r"[A-Za-z][A-Za-z0-9۰-۹٠-٩._/-]*)(?!\u200e)"
)


_NUMBER_FIRST_UNITS = (
    "میلی‌متر", "سانتی‌متر", "میلی‌لیتر", "میلی‌گرم", "مترمربع", "مترمکعب",
    "کیلوگرم", "کیلو", "گرم", "تن", "لیتر", "متر", "عدد", "بسته",
    "کارتن", "جعبه", "شاخه", "رول", "کیسه", "گونی", "تومان", "ریال",
)
_NUMBER_FIRST_UNIT_PATTERN = re.compile(
    r"(?<![\w\u200c])(?P<unit>" + "|".join(re.escape(unit) for unit in _NUMBER_FIRST_UNITS) +
    # Currency/unit-first captions frequently acquire a colon during label
    # composition (for example: ``تومان: ۱۲٬۰۰۰``). Normalize both that form
    # and the plain ``تومان ۱۲٬۰۰۰`` form at the shared UI display boundary.
    r")(?:\s*[:：،؛,]\s*|\s+)(?P<number>[+\-−]?[0-9۰-۹٠-٩]+(?:[٬٫.,,][0-9۰-۹٠-٩]+)*)",
)


def normalize_number_unit_order(value):
    """Normalize legacy unit-first display fragments to ``number + unit``.

    This is strictly a presentation helper: it does not parse, calculate, or
    mutate stored business values. It only swaps known currency/measurement
    labels when they immediately precede a numeric token.
    """
    text = normalize_persian_display(value)
    return _NUMBER_FIRST_UNIT_PATTERN.sub(
        lambda match: "{} {}".format(match.group("number"), match.group("unit")), text,
    )


def rtl_isolated_text_run(value):
    """Prepare one Persian RTL paragraph with independently bounded LTR tokens.

    The paragraph receives one leading RLM. Numeric runs (including signed
    Persian quantities) and Latin identifiers are enclosed with LRM marks at
    the widget boundary. Legacy currency/measurement fragments are normalized
    to number-first order at this display boundary only. No characters are
    reversed and stored business text is not modified.
    """
    text = normalize_number_unit_order(value)
    text = _RTL_LTR_TOKEN.sub(lambda match: "\u200e{}\u200e".format(match.group(0)), text)
    return text if text.startswith("\u200f") else "\u200f" + text


def rtl_widget_text(value):
    """Render logical Persian parentheses as their visual RTL glyphs for Tk.

    The application stores and composes captions in normal logical order:
    ``عنوان (توضیح)``.  On the supported classic Windows/Tk rendering path,
    isolated punctuation does not consistently receive Unicode bidi mirroring.
    Therefore this display-boundary helper swaps the two ASCII parenthesis
    code points only when the text contains an RTL letter.  This restores the
    previously verified visual convention without changing source strings,
    persisted values, search values, or exported documents.

    Full-width keyboard variants are first normalized to the ordinary pair.
    The transformation is reversible; callers that re-render an already
    rendered widget value must retain the original value per widget (as
    ``_render_rtl_widget_text`` does).
    """
    text = normalize_persian_letters(_as_text(value))
    text = text.replace("（", "(").replace("）", ")")
    if not any(unicodedata.bidirectional(char) in ("R", "AL") for char in text):
        return text
    return text.translate(str.maketrans({"(": ")", ")": "("}))


_PAREN_GROUP = re.compile(r"\s*\(([^()]*)\)")


def rtl_plain_paren_text(value):
    """متن را برای ویجت‌هایی که فقط یک خط متن می‌کشند بدون پرانتز می‌کند.

    قاعدهٔ دفتر حق‌العمل: عنوان ستون‌ها، سلول‌های جدول و متن‌های یک‌تکه پرانتز
    ندارند و توضیح با «؛» جدا می‌شود (مثل «مانده قابل برداشت فعلی؛ همه انبارها»).
    پرانتزها فقط در ویجت‌های چندخانه‌ای (برچسب فیلد، عنوان بخش، دکمه) و با
    خانه‌های جدا نمایش داده می‌شوند. متن بدون حرف فارسی دست‌نخورده می‌ماند.
    """
    text = normalize_persian_letters(_as_text(value))
    text = text.replace("（", "(").replace("）", ")")
    if not any(unicodedata.bidirectional(char) in ("R", "AL") for char in text):
        return text

    def _replace(match):
        inner = match.group(1).strip()
        if not inner:
            return ""
        before = match.string[:match.start()].rstrip()
        if not before:
            return inner
        if before[-1] in "؛،:;,":
            return " " + inner
        return "؛ " + inner

    for _round in range(4):
        updated = _PAREN_GROUP.sub(_replace, text)
        if updated == text:
            break
        text = updated
    return text


def rtl_logical_text(value):
    """مقدار نمایشی جدول را برای خروجی (اکسل/چاپ/HTML) به متن منطقی برمی‌گرداند.

    نمایش در Tk پرانتزها را جابه‌جا و علامت‌های جهت را اضافه می‌کند؛ HTML و اکسل
    خودشان جهت را درست رسم می‌کنند، پس خروجی باید متن منطقی (بدون جابه‌جایی) باشد.
    """
    return _as_text(value).replace("\u200f", "").replace("\u200e", "")


_SEARCH_LETTER_MAP = str.maketrans({
    "\u0629": "\u0647",  # ة -> ه
    "\u06c0": "\u0647",  # ۀ -> ه
    "\u0623": "\u0627",  # أ -> ا
    "\u0625": "\u0627",  # إ -> ا
})


def fold_search_text(value):
    """Return a canonical form used ONLY for comparing search text.

    Both the typed query and the stored value pass through this function, so
    Arabic/Persian letter variants, Persian/Arabic/Latin digits, half-space,
    tatweel, diacritics and invisible direction marks never cause a miss.
    """
    text = normalize_persian_letters(value).translate(_SEARCH_LETTER_MAP)
    text = to_persian_digits(text)
    output = []
    for char in text:
        if char in ("\u200c", "\u200d", "\u00a0", "\t", "\n", "\r"):
            output.append(" ")
            continue
        if char == "\u0640":
            continue
        if unicodedata.category(char) in ("Cf", "Mn", "Cc"):
            continue
        output.append(char)
    return " ".join("".join(output).split()).casefold()


def search_matches(query, *values):
    """True when every word of ``query`` occurs in the folded ``values``.

    Words may appear in any order; spaces are ignored as a second chance so
    "کیلو گرم" finds "کیلوگرم" and vice versa. An empty query matches all.
    """
    needle = fold_search_text(query)
    if not needle:
        return True
    haystack = fold_search_text(" ".join(_as_text(value) for value in values))
    compact_haystack = haystack.replace(" ", "")
    compact_needle = needle.replace(" ", "")
    if compact_needle in compact_haystack:
        return True
    # Let users search document/product codes without typing their separators:
    # KAL01 should find KAL-01 and 14050830 should find 1405/08/30.
    alnum_haystack = "".join(char for char in haystack if char.isalnum())
    alnum_needle = "".join(char for char in needle if char.isalnum())
    if alnum_needle and alnum_needle in alnum_haystack:
        return True
    return all(word in haystack for word in needle.split(" "))


def bind_persian_input(widget, convert_digits=True, live=True):
    """Normalize Persian letters/digits when editing is committed.

    ``live`` is retained for source compatibility with existing forms, but no
    text rewrite is performed during key entry, paste, or cut. Replacing the
    whole widget value while an IME is composing Persian text can scramble
    character order and break joined-letter rendering. The value is normalized
    on FocusOut; services and search helpers continue to normalize data at their
    own boundaries.
    """
    try:
        widget._rasme_persian_convert_digits = bool(convert_digits)
    except Exception:
        pass

    def read_value():
        try:
            if widget.winfo_class() == "Text":
                return widget.get("1.0", "end-1c")
            return widget.get()
        except Exception:
            return ""

    def normalize_on_commit(_event=None):
        current = read_value()
        normalized = normalize_persian_input_text(current, convert_digits=convert_digits)
        if current == normalized:
            return None
        try:
            caret = widget.index("insert")
        except Exception:
            caret = None
        try:
            if widget.winfo_class() == "Text":
                widget.delete("1.0", "end")
                widget.insert("1.0", normalized)
                if caret is not None:
                    widget.mark_set("insert", caret)
            else:
                widget.delete(0, "end")
                widget.insert(0, normalized)
                if caret is not None:
                    widget.icursor(min(int(caret), len(normalized)))
        except Exception:
            pass
        return None

    try:
        widget.bind("<FocusOut>", normalize_on_commit, add="+")
    except Exception:
        pass
    return widget


def bind_stable_persian_input(widget, convert_digits=True, normalize_letters=True):
    """Bind Persian-friendly typing without rewriting the active text buffer.

    This is the preferred binder for free-form Persian text, including mixed
    digit/text values. ASCII and Arabic-Indic digits are converted one
    character at a time on keypress; pasted text is normalized as a chunk at
    the insertion point. The widget's existing contents are never rewritten
    for every keypress, so Space, selection replacement, IME composition, and
    caret movement remain under Tk's normal editing behavior.

    On focus-out, common Arabic keyboard variants are normalized and bidi
    formatting controls are removed from the stored/editable value. Persian
    half-space and joiner characters are intentionally preserved.
    """
    try:
        widget._rasme_stable_persian_input = True
        widget._rasme_persian_convert_digits = bool(convert_digits)
    except Exception:
        pass

    digit_chars = ASCII_DIGITS + ARABIC_INDIC_DIGITS

    def _is_text_widget():
        try:
            return str(widget.winfo_class()) == "Text"
        except Exception:
            return False

    def _read_value():
        try:
            return widget.get("1.0", "end-1c") if _is_text_widget() else widget.get()
        except Exception:
            return ""

    def _normalized_chunk(value):
        result = _as_text(value)
        if normalize_letters:
            result = normalize_persian_input_letters(result)
        if convert_digits:
            result = to_persian_digits(result)
        return strip_bidi_format_controls(result)

    def _prepare_insertion_position():
        try:
            if _is_text_widget():
                ranges = widget.tag_ranges("sel")
                if len(ranges) >= 2:
                    start = str(ranges[0])
                    widget.delete(ranges[0], ranges[1])
                    return start, True
                return str(widget.index("insert")), True
            elif widget.selection_present():
                start = int(widget.index("sel.first"))
                widget.delete("sel.first", "sel.last")
                return start, False
            return int(widget.index("insert")), False
        except Exception:
            return ("insert", True) if _is_text_widget() else (0, False)

    def _insert_chunk(value):
        chunk = _normalized_chunk(value)
        if not chunk:
            return
        position, text_widget = _prepare_insertion_position()
        try:
            widget.insert(position, chunk)
            if text_widget:
                widget.mark_set("insert", widget.index("{} + {} chars".format(position, len(chunk))))
            else:
                widget.icursor(max(0, int(position) + len(chunk)))
        except Exception:
            # Do not silently rewrite the whole widget as a fallback. The
            # caller's normal key handling is safer than moving the caret.
            return

    def _on_keypress(event):
        char = getattr(event, "char", "") or ""
        try:
            modifiers = int(getattr(event, "state", 0) or 0)
        except (TypeError, ValueError):
            modifiers = 0
        # Let common Ctrl/Alt shortcuts (copy, select-all, application hotkeys)
        # pass through to Tk instead of treating a modified digit as text.
        if modifiers & 0x0C:
            return None
        if not convert_digits or len(char) != 1 or char not in digit_chars:
            return None
        converted = to_persian_digits(char)
        if converted == char:
            return None
        _insert_chunk(converted)
        return "break"

    def _on_paste(_event=None):
        try:
            clipboard = widget.clipboard_get()
        except Exception:
            return "break"
        _insert_chunk(clipboard)
        return "break"

    def _on_focus_out(_event=None):
        current = _read_value()
        normalized = _normalized_chunk(current)
        if current == normalized:
            return None
        try:
            if _is_text_widget():
                caret = widget.index("insert")
                widget.delete("1.0", "end")
                widget.insert("1.0", normalized)
                widget.mark_set("insert", caret)
            else:
                caret = int(widget.index("insert"))
                widget.delete(0, "end")
                widget.insert(0, normalized)
                widget.icursor(max(0, min(caret, len(normalized))))
        except Exception:
            pass
        return None

    try:
        widget.bind("<KeyPress>", _on_keypress, add="+")
        widget.bind("<<Paste>>", _on_paste, add="+")
        widget.bind("<FocusOut>", _on_focus_out, add="+")
    except Exception:
        pass
    return widget

