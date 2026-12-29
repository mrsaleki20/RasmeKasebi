"""Stable punctuation helpers for Persian right-to-left field captions."""


def balance_persian_parentheses(value):
    """Normalize and balance parentheses without changing caption wording."""
    text = str(value or "").strip().replace("（", "(").replace("）", ")")
    chars = []
    depth = 0
    for char in text:
        if char == "(":
            depth += 1
            chars.append(char)
        elif char == ")":
            # Ignore orphan closers; they cannot form a meaningful pair.
            if depth > 0:
                depth -= 1
                chars.append(char)
        else:
            chars.append(char)
    if depth:
        chars.extend(")" for _ in range(depth))
    return "".join(chars)


def split_trailing_parenthetical(text):
    """Split a balanced final ``(note)`` from its Persian title."""
    if not text.endswith(")"):
        return text, None
    depth = 0
    for index in range(len(text) - 1, -1, -1):
        char = text[index]
        if char == ")":
            depth += 1
        elif char == "(":
            depth -= 1
            if depth == 0:
                return text[:index].rstrip(), text[index + 1:-1]
    return text, None


def normalize_persian_caption_text(value):
    """Balance a trailing note and place one colon after its closing bracket.

    Captions may come from several generations of forms, including strings
    authored as ``Title: (note)``, ``Title (note):`` or even ``Title (note :)``.
    They all render as the single Persian convention ``Title (note):``.
    """
    text = balance_persian_parentheses(value)
    if not text:
        return text

    # A colon after the final closing bracket is already in the desired
    # position; temporarily remove it while the parenthetical note is parsed.
    has_colon = text.endswith((":", "："))
    if has_colon:
        text = text[:-1].rstrip()

    title, suffix = split_trailing_parenthetical(text)
    if suffix is None:
        # No trailing note: keep the colon if one was supplied, and otherwise
        # leave the plain caption untouched.
        return title + (":" if has_colon else "")

    title = title.rstrip()
    suffix = suffix.strip()

    # Legacy labels sometimes put the colon inside the parentheses. Move it
    # out after the closing bracket instead of displaying it as part of note.
    if suffix.endswith((":", "：")):
        suffix = suffix[:-1].rstrip()
        has_colon = True
    if suffix.startswith((":", "：")):
        suffix = suffix[1:].lstrip()
        has_colon = True
    if title.endswith((":", "：")):
        title = title[:-1].rstrip()
        has_colon = True

    normalized = title + " (" + suffix + ")"
    return normalized + (":" if has_colon else "")


def normalize_persian_field_caption_text(value):
    """دونقطهٔ تزئینیِ انتهای برچسب فیلد را حذف می‌کند، بدون دست‌کاری نثر.

    برچسب‌ها در چند شکل قدیمی دیده شده‌اند؛ از جمله دونقطه پیش از توضیح داخل
    پرانتز یا پس از پرانتز بسته. چون نشانه‌گذاری برچسب بر عهدهٔ نمایشگر فیلد
    است، دونقطه‌های مرزی پیش از تقسیم متن به خانه‌های راست‌به‌چپ حذف می‌شوند.
    دونقطه‌های درون عبارت توضیحی، مانند ساعت یا شناسه، حفظ می‌شوند و نشان
    الزامی‌بودن فیلد نیز برای نمایشگر باقی می‌ماند.

    این تابع فقط برای برچسب متصل به کادر ورودی است؛ جمله‌های توضیحی، هشدارها،
    گزارش‌ها و متن اسناد از نرمال‌ساز عمومی استفاده می‌کنند و دونقطهٔ معنایی
    آن‌ها حفظ می‌شود.
    """
    text = balance_persian_parentheses(value)
    if not text:
        return text

    required_marker = ""
    if text.endswith(" *"):
        text = text[:-2].rstrip()
        required_marker = " *"

    # A legacy label can put the colon after the closing parenthesis, or
    # between the Persian title and a trailing explanatory parenthesis.
    while text.endswith((":", "：")):
        text = text[:-1].rstrip()

    title, suffix = split_trailing_parenthetical(text)
    if suffix is None:
        # Also handle a required marker authored before a trailing colon.
        if title.endswith(" *"):
            title = title[:-2].rstrip()
            required_marker = " *"
        while title.endswith((":", "：")):
            title = title[:-1].rstrip()
        return title + required_marker

    title = title.rstrip()
    suffix = suffix.strip()

    # A required marker can be authored before the parenthetical note. Move it
    # to the normalized end; RtlFieldCaption places it beside the title cell.
    if title.endswith(" *"):
        title = title[:-2].rstrip()
        required_marker = " *"

    while title.endswith((":", "：")):
        title = title[:-1].rstrip()
    while suffix.startswith((":", "：")):
        suffix = suffix[1:].lstrip()
    while suffix.endswith((":", "：")):
        suffix = suffix[:-1].rstrip()

    normalized = title
    if suffix:
        normalized += " (" + suffix + ")"
    return normalized + required_marker
