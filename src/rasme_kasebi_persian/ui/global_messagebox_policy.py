"""Global Persian/RTL message-box policy for the Tk desktop UI.

Every standard tkinter.messagebox call is rendered through a modal Tk dialog
so standard button captions remain Persian on Windows installations whose OS
language is English. Mixed RTL/LTR text is isolated only at the display
boundary; business identifiers and ASCII digits are never rewritten.
"""
import math
import queue
import re
import threading
import logging
import tkinter as tk
from tkinter import messagebox, simpledialog


MESSAGE_RENDERER_BUILD = "Stage560"

_RTL_CHAR = re.compile(r"[\u0590-\u08ff\ufb1d-\ufefc]")
# Recognize document identifiers while leaving their characters untouched.
# Document IDs often contain a Latin prefix (FFR/INV/...) but Persian or
# Arabic-Indic digits and slash separators after it.  Check for Latin letters
# before the broad RTL range: Persian digits are RTL code points, but inside an
# ID the whole token must remain one LTR run.
_DOCUMENT_ID = re.compile(
    r"^[A-Za-z]{2,}[A-Za-z0-9\u06F0-\u06F9\u0660-\u0669]*"
    r"(?:[-/][A-Za-z0-9\u06F0-\u06F9\u0660-\u0669]+)+"
    r"[.,،؛:!?؟)]*$"
)
_LATIN_LETTER = re.compile(r"[A-Za-z]")
# Money values are formatted number-first (for example ۲٬۵۶۰٬۰۰۰ تومان).
# Persian digits are RTL code points, but the numeric run itself must retain
# its natural left-to-right digit order. Only mark a numeric token as LTR when
# it is adjacent to a recognized currency unit; quantities, dates, and ordinary
# Persian numbers elsewhere in messages remain unchanged.
_MONEY_NUMBER = re.compile(
    r"^[+\-−]?(?:[0-9۰-۹٠-٩]{1,3}(?:[٬,،][0-9۰-۹٠-٩]{3})+|[0-9۰-۹٠-٩]+)"
    r"(?:[٫.][0-9۰-۹٠-٩]+)?$"
)
# Standalone numbers, including Persian/Arabic-Indic digits, must be rendered
# as LTR runs even though those Unicode digits belong to the RTL character
# block. This prevents a leading step number from drifting to the end of a line.
_STEP_NUMBER_TOKEN = re.compile(r"^[0-9۰-۹٠-٩]+[.)\-٫]?$")
_PURE_NUMBER = re.compile(
    r"^[+\-−]?[0-9۰-۹٠-٩]+(?:[٬,،][0-9۰-۹٠-٩]{3})*"
    r"(?:[٫.][0-9۰-۹٠-٩]+)?%?$"
)
# Versions and date-like values can contain more than one separator (0.17.323,
# ۱۴۰۵/۱۰/۰۸). Keep the whole token LTR rather than letting it become an RTL run.
_NUMERIC_SEQUENCE = re.compile(r"^[+\-−]?[0-9۰-۹٠-٩]+(?:[٫.,٬/-][0-9۰-۹٠-٩]+)+$")
_CURRENCY_WORDS = {"تومان", "ریال", "IRT", "IRR"}
_TOKEN_EDGE_PUNCTUATION = "\"'()[]{}<>«».,،؛:!?؟"
# Remove stale controls if a caller already supplied display-formatted text.
# For inline LTR identifiers, use Unicode isolates only around the identifier;
# unlike whole-string reshaping or splitting, these controls are non-printing
# and keep the identifier in its natural place within the Persian sentence.
_BIDI_CONTROL_CHARS = re.compile(r"[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_LRI = "\u2066"  # Left-to-Right Isolate
_PDI = "\u2069"  # Pop Directional Isolate


# Sequence order is also visual order: first item is packed on the right.
_BUTTONS = {
    "ok": (("ok", "تأیید"),),
    "okcancel": (("ok", "تأیید"), ("cancel", "انصراف")),
    "yesno": (("yes", "بله"), ("no", "خیر")),
    "yesnocancel": (("yes", "بله"), ("no", "خیر"), ("cancel", "انصراف")),
    "retrycancel": (("retry", "تلاش دوباره"), ("cancel", "انصراف")),
    "abortretryignore": (
        ("abort", "توقف عملیات"), ("retry", "تلاش دوباره"), ("ignore", "نادیده گرفتن")
    ),
}
_SAFE_DEFAULT = {
    "ok": "ok",
    "okcancel": "cancel",
    "yesno": "no",
    "yesnocancel": "cancel",
    "retrycancel": "cancel",
    "abortretryignore": "abort",
}
_ICON_CAPTION = {
    "info": "اطلاع",
    "warning": "هشدار",
    "error": "خطا",
    "question": "پرسش",
}
_INSTALLED = False
_ORIGINAL_MESSAGE_SHOW = None
_ORIGINAL_SIMPLEDIALOG_BUTTONBOX = None
_UI_THREAD_ID = None
_DISPATCH_ROOT = None
_DISPATCHER_JOB = None
_PENDING_DIALOGS = queue.Queue()


def format_rtl_dialog_text(value, *, separate_identifiers=True):
    """Return the logical message text unchanged for native bidi-capable widgets.

    ``separate_identifiers`` remains accepted for compatibility with existing
    callers, but identifiers are no longer split, reshaped, reordered, or wrapped
    in Unicode controls. Tk's custom message view renders direction-homogeneous
    inline runs as adjacent widgets; Qt receives the original logical string and
    uses its own bidirectional text layout.
    """
    text = "" if value is None else str(value)
    # Clean only stale presentation controls left by older versions; never add
    # any controls or visible punctuation around identifiers.
    return _BIDI_CONTROL_CHARS.sub("", text)


def _money_number_indexes(words):
    """Return indexes of numeric money tokens next to a currency unit.

    The application formats money as a Persian number followed by تومان/ریال.
    Treating the number as an ordinary RTL word makes Tk reorder its digits in
    some mixed-direction messages. This narrowly scoped detector changes only
    the numeric run's widget direction; it does not edit the text or its digits.
    """
    currency_indexes = set()
    for index, word in enumerate(words):
        token = word.strip(_TOKEN_EDGE_PUNCTUATION).upper()
        if token in _CURRENCY_WORDS:
            currency_indexes.add(index)

    amount_indexes = set()
    for index, word in enumerate(words):
        token = word.strip(_TOKEN_EDGE_PUNCTUATION)
        if not _MONEY_NUMBER.fullmatch(token):
            continue
        if ((index > 0 and index - 1 in currency_indexes)
                or (index + 1 < len(words) and index + 1 in currency_indexes)):
            amount_indexes.add(index)
    return amount_indexes


def _split_trailing_sentence_punctuation(word):
    """Split sentence punctuation from a token for stable RTL placement.

    In mixed Persian/Latin text, punctuation attached to a numeric or Latin
    token can be rendered at the opposite edge of the token by classic Tk on
    Windows. Keeping the core token and its trailing punctuation as distinct
    visual runs lets the punctuation sit at the logical sentence boundary.
    Internal periods (decimal/version separators) are preserved in the token.
    """
    value = str(word or "")
    end = len(value)
    while end > 0 and value[end - 1] in _SENTENCE_END_PUNCTUATION:
        end -= 1
    if end <= 0:
        return "", value
    return value[:end], value[end:]


_SENTENCE_END_PUNCTUATION = frozenset(".,،؛:!?؟…")
# Route markers in Persian navigation paths must be their own visual run.
# If they are merged into a long RTL label, classic Tk on Windows can mirror
# or move them relative to the words around them (e.g. «تنظیمات ← پشتیبان‌گیری»).
_ROUTE_ARROW_SYMBOLS = frozenset("←→↔⇐⇒⇔➜➝➞➟⟵⟶⬅➡⬆⬇↑↓↗↘↙↖↪↩⇢⇠⮕⮜⮞➤➔")
_ROUTE_ARROW_PATTERN = re.compile("([" + re.escape("".join(_ROUTE_ARROW_SYMBOLS)) + "])" )


def _directional_runs(paragraph):
    """Group Persian, numeric, Latin and punctuation runs without changing text.

    The first run is the right-most visual run. In paragraphs containing
    Persian text, trailing punctuation is emitted as a tight RTL run after its
    word/token. This keeps full stops and colons beside the correct word when
    a nearby invoice number, version, or Latin identifier is isolated LTR.
    English-only paragraphs retain their original punctuation grouping.
    """
    # Split route markers into independent widgets even when the source text
    # omitted spaces around the arrow. This only affects visual tokenization;
    # copied/source text remains unchanged.
    arrow_spaced = _ROUTE_ARROW_PATTERN.sub(r" \1 ", str(paragraph or ""))
    words = re.findall(r"\S+", arrow_spaced)
    if not words:
        return []

    has_rtl = bool(_RTL_CHAR.search(paragraph))
    split_words = [_split_trailing_sentence_punctuation(word) if has_rtl else (word, "")
                   for word in words]
    core_words = [core or word for word, (core, _tail) in zip(words, split_words)]
    money_indexes = _money_number_indexes(core_words)
    directions = []
    for index, (word, (core, tail)) in enumerate(zip(words, split_words)):
        if not core:
            directions.append("rtl_tight")
            continue
        # A Latin-prefixed identifier may contain Persian digits and slash
        # separators. Latin detection remains separate from money detection.
        if core in _ROUTE_ARROW_SYMBOLS:
            directions.append("rtl_arrow")
        elif index in money_indexes:
            directions.append("ltr")
        elif _DOCUMENT_ID.fullmatch(core) or _LATIN_LETTER.search(core):
            directions.append("ltr")
        elif (_PURE_NUMBER.fullmatch(core.strip(_TOKEN_EDGE_PUNCTUATION))
              or _NUMERIC_SEQUENCE.fullmatch(core)
              or _STEP_NUMBER_TOKEN.fullmatch(core)):
            directions.append("ltr")
        elif _RTL_CHAR.search(core):
            directions.append("rtl")
        elif re.search(r"[0-9]", core):
            directions.append("ltr")
        else:
            # Standalone punctuation follows its nearest meaningful token.
            directions.append(None)

    for index, direction in enumerate(directions):
        if direction is not None or not split_words[index][0]:
            continue
        word = split_words[index][0]
        if word[:1] in ("(", "[", "{", "<", "«", "‹"):
            neighbor = next((d for d in directions[index + 1:] if d and d != "rtl_tight"), None)
            directions[index] = neighbor or next(
                (d for d in reversed(directions[:index]) if d and d != "rtl_tight"), "rtl")
        else:
            directions[index] = next(
                (d for d in reversed(directions[:index]) if d and d != "rtl_tight"), None
            ) or next((d for d in directions[index + 1:] if d and d != "rtl_tight"), "rtl")

    runs = []
    for original, (core, tail), direction in zip(words, split_words, directions):
        if core:
            if runs and runs[-1][0] == direction and direction not in ("rtl_tight", "rtl_arrow"):
                runs[-1] = (direction, runs[-1][1] + " " + core)
            else:
                runs.append((direction, core))
        elif not tail:
            # Defensive fallback for an empty/whitespace token.
            continue
        if tail:
            runs.append(("rtl_tight", tail))
    return runs


def _wrap_directional_runs(runs, measure_font, max_width):
    """Wrap only at word/run boundaries so a Latin phrase keeps LTR order."""
    rows = []
    current = []
    current_width = 0
    gap = 6

    def flush():
        nonlocal current, current_width
        if current:
            rows.append(current)
            current = []
            current_width = 0

    for direction, text in runs:
        if direction.endswith("_tight") or direction == "rtl_arrow":
            # Sentence punctuation stays flush against its token. Route arrows
            # remain distinct widgets (so Tk won't bidi-reorder them), but keep
            # a small visual gap and must not start a new row by themselves.
            if current:
                current.append((direction, text))
                current_width += measure_font.measure(text) + (0 if direction.endswith("_tight") else gap)
            else:
                current.append((direction, text))
                current_width = measure_font.measure(text) + (0 if direction.endswith("_tight") else gap)
            continue
        text_width = measure_font.measure(text) + gap
        if text_width <= max_width:
            if current and current_width + text_width > max_width:
                flush()
            current.append((direction, text))
            current_width += text_width
            continue

        # An unusually long same-direction run is split by words, never by
        # reversing characters. The ID itself remains an unmodified token.
        flush()
        words = text.split()
        chunk = ""
        for word in words:
            candidate = chunk + " " + word if chunk else word
            if chunk and measure_font.measure(candidate) + gap > max_width:
                rows.append([(direction, chunk)])
                chunk = word
            else:
                chunk = candidate
        if chunk:
            chunk_width = measure_font.measure(chunk) + gap
            if current and current_width + chunk_width > max_width:
                flush()
            current.append((direction, chunk))
            current_width += chunk_width
    flush()
    return rows or [[]]


def create_inline_rtl_message_view(
    parent, value, *, font=None, background="#FFFDF8", foreground="#172B4D",
    max_width=620, max_height=170,
):
    """Render mixed Persian/Latin message runs inline without bidi control chars.

    Persian and Latin runs are independent native Tk labels placed right-to-left
    in logical sentence order. This avoids applying a visual-order transform to
    the whole sentence and keeps identifiers inline, copyable as raw message text,
    and free of visible or hidden wrapper characters.
    """
    from tkinter import font as tkfont

    message = "" if value is None else str(value)
    message = _BIDI_CONTROL_CHARS.sub("", message)
    selected_font = font or _font_for(parent.winfo_toplevel())
    try:
        measure_font = tkfont.Font(root=parent.winfo_toplevel(), font=selected_font)
    except Exception:
        measure_font = tkfont.nametofont("TkDefaultFont")

    rows = []
    for paragraph in message.splitlines() or [message]:
        if not paragraph.strip():
            rows.append([])
            continue
        if not _RTL_CHAR.search(paragraph):
            rows.append([("ltr", paragraph)])
        else:
            rows.extend(_wrap_directional_runs(_directional_runs(paragraph), measure_font, max_width))

    visible_rows = max(1, len(rows))
    viewport_height = min(max_height, max(54, min(7, visible_rows) * 25 + 8))
    canvas = tk.Canvas(
        parent, width=max_width, height=viewport_height, background=background,
        highlightthickness=0, bd=0, takefocus=True,
    )
    inner = tk.Frame(canvas, background=background, bd=0)
    window_id = canvas.create_window((max_width, 0), window=inner, anchor="ne", width=max_width)
    canvas._rasme_message_source = message
    canvas._rasme_message_rows = rows
    canvas._rasme_message_inner = inner
    canvas._rasme_message_renderer_build = MESSAGE_RENDERER_BUILD

    def sync_scroll_region(_event=None):
        try:
            canvas.configure(scrollregion=canvas.bbox("all"))
        except tk.TclError:
            pass

    def resize_inner(event):
        try:
            canvas.itemconfigure(window_id, width=max(1, event.width))
            sync_scroll_region()
        except tk.TclError:
            pass

    canvas.bind("<Configure>", resize_inner, add="+")
    inner.bind("<Configure>", sync_scroll_region, add="+")

    for row_runs in rows:
        line = tk.Frame(inner, background=background, bd=0)
        line.pack(fill="x", anchor="e", pady=(0, 1))
        if not row_runs:
            spacer = tk.Label(line, text=" ", background=background, font=selected_font, height=1)
            spacer.pack(side="right", anchor="e")
            continue
        if len(row_runs) == 1 and row_runs[0][0] == "ltr" and not _RTL_CHAR.search(row_runs[0][1]):
            run_direction, run_text = row_runs[0]
            label = tk.Label(
                line, text=run_text, background=background, foreground=foreground,
                font=selected_font, justify="left", anchor="w", wraplength=max_width,
            )
            label._rasme_direction = run_direction
            label.pack(side="left", fill="x", expand=True, anchor="w")
            continue
        # In a mixed RTL paragraph the first logical run belongs on the right;
        # every next run is packed to its left, with only ordinary word spacing.
        for run_direction, run_text in row_runs:
            rtl = run_direction.startswith("rtl")
            label = tk.Label(
                line, text=run_text, background=background, foreground=foreground,
                font=selected_font, justify="right" if rtl else "left",
                anchor="e" if rtl else "w", wraplength=max_width,
                bd=0, padx=0, pady=0,
            )
            label._rasme_direction = run_direction
            label.pack(side="right", padx=(0, 0) if run_direction.endswith("_tight") else (0, 3), anchor="e")

    canvas.update_idletasks()
    try:
        canvas.configure(scrollregion=canvas.bbox("all"))
    except tk.TclError:
        pass

    if visible_rows > 7 or len(message) > 540:
        scrollbar = tk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="right", fill="both", expand=True)
        scrollbar.pack(side="left", fill="y")
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            def on_wheel(event, _canvas=canvas):
                if getattr(event, "num", None) == 4:
                    delta = -1
                elif getattr(event, "num", None) == 5:
                    delta = 1
                else:
                    delta = -1 if getattr(event, "delta", 0) > 0 else 1
                _canvas.yview_scroll(delta, "units")
                return "break"
            canvas.bind(sequence, on_wheel, add="+")
    else:
        canvas.pack(fill="both", expand=True)

    # Keep copy support without injecting formatting characters into the text.
    popup = tk.Menu(canvas, tearoff=False)
    popup.add_command(label="کپی متن پیام", command=lambda: _copy_message_to_clipboard(canvas, message))
    def show_popup(event):
        try:
            popup.tk_popup(event.x_root, event.y_root)
        finally:
            try:
                popup.grab_release()
            except tk.TclError:
                pass
    def bind_popup(widget):
        widget.bind("<Button-3>", show_popup, add="+")
        for child in widget.winfo_children():
            bind_popup(child)
    bind_popup(canvas)
    canvas.bind("<Control-c>", lambda _event: _copy_message_to_clipboard(canvas, message), add="+")
    return canvas


def _copy_message_to_clipboard(widget, text):
    """Copy the untouched logical message, never its rendering fragments."""
    try:
        widget.clipboard_clear()
        widget.clipboard_append(text)
        widget.update_idletasks()
    except tk.TclError:
        logging.getLogger("rasme.messagebox").exception("Could not copy message text")


def _dialog_message(options):
    message = options.get("message", "")
    detail = options.get("detail", "")
    if detail:
        message = "{}\n\n{}".format(message or "", detail)
    return "" if message is None else str(message)


def _font_for(owner):
    try:
        return owner.option_get("font", "Font") or "TkDefaultFont"
    except Exception:
        return "TkDefaultFont"


def _show_localized_message(self, **new_options):
    """Replacement for tkinter.messagebox.Message.show.

    All Tcl/Tk calls must run on the thread that created the root window.
    Message boxes requested by background workers are queued for the UI loop;
    workers never create Toplevels or wait on a modal dialog themselves.
    """
    global _ORIGINAL_MESSAGE_SHOW, _UI_THREAD_ID

    # Access only Python-owned options before checking the thread. Creating or
    # mapping a Tk window from a worker can freeze the Tcl interpreter on
    # Windows. Queue the request and immediately return the conservative
    # result expected by tkinter.messagebox's public helpers.
    current_options = dict(getattr(self, "options", {}) or {})
    current_options.update(new_options)
    if _UI_THREAD_ID is not None and threading.get_ident() != _UI_THREAD_ID:
        dialog_type = str(current_options.get("type", "ok") or "ok").lower()
        safe_result = _SAFE_DEFAULT.get(dialog_type, "ok")
        queued_options = dict(new_options)
        if dialog_type != "ok":
            # A worker cannot wait for an interactive answer without risking a
            # deadlock if the UI thread is awaiting that worker. Return the
            # conservative answer and show a notice, not a question whose
            # eventual button press could no longer affect the operation.
            original_message = str(current_options.get("message", "") or "")
            safe_choice = {
                "okcancel": "انصراف", "yesno": "خیر", "yesnocancel": "خیر",
                "retrycancel": "انصراف", "abortretryignore": "توقف عملیات",
            }.get(dialog_type, "تأیید نشده")
            notice = (
                "یک درخواست تعاملی از پردازش پس‌زمینه دریافت شد. برای جلوگیری از ادامهٔ ناخواسته، "
                "پاسخ امن «{}» برگشت داده شد و عملیات تأیید نشد.\n\n{}"
            ).format(safe_choice, original_message)
            queued_options.update({
                "type": "ok", "icon": "warning", "title": "تأیید لازم است",
                "message": notice, "detail": "",
            })
        _PENDING_DIALOGS.put((self, queued_options))
        return safe_result

    self.options.update(new_options)
    try:
        self._fixoptions()
    except Exception:
        pass

    options = dict(self.options or {})
    parent = options.get("parent") or getattr(self, "master", None) or tk._default_root
    if parent is None:
        if _ORIGINAL_MESSAGE_SHOW is not None:
            return _ORIGINAL_MESSAGE_SHOW(self, **new_options)
        raise RuntimeError("پنجرهٔ اصلی برای نمایش پیام در دسترس نیست.")

    try:
        owner = parent.winfo_toplevel()
        if not owner.winfo_exists():
            raise tk.TclError("parent window no longer exists")
    except Exception:
        if _ORIGINAL_MESSAGE_SHOW is not None:
            return _ORIGINAL_MESSAGE_SHOW(self, **new_options)
        raise

    dialog_type = str(options.get("type", "ok") or "ok").lower()
    button_specs = _BUTTONS.get(dialog_type)
    if not button_specs:
        if _ORIGINAL_MESSAGE_SHOW is not None:
            return _ORIGINAL_MESSAGE_SHOW(self, **new_options)
        button_specs = _BUTTONS["ok"]
        dialog_type = "ok"

    result = {"value": _SAFE_DEFAULT[dialog_type]}
    valid_values = {item[0] for item in button_specs}
    explicit_default = str(options.get("default", "") or "").lower()
    default_value = explicit_default if explicit_default in valid_values else _SAFE_DEFAULT[dialog_type]
    if default_value not in valid_values:
        default_value = button_specs[0][0]

    close_value = "cancel" if "cancel" in valid_values else (
        "no" if "no" in valid_values else default_value
    )

    title = format_rtl_dialog_text(options.get("title") or "پیام رسم کاسبی", separate_identifiers=False)
    message = _dialog_message(options)
    icon_name = str(options.get("icon", "info") or "info").lower()
    accent = {
        "info": "#0F766E",
        "warning": "#B7791F",
        "error": "#B42318",
        "question": "#234E70",
    }.get(icon_name, "#0F766E")
    background = "#FFFDF8"
    foreground = "#172B4D"

    dialog = None
    previous_grab = None
    try:
        # Preserve a modal parent (for example a form dialog) and do not set a
        # transient owner until that owner is actually visible. On Windows,
        # making a child transient to a withdrawn startup root can leave the
        # child invisible while it owns the grab, which looks like a deadlock.
        try:
            previous_grab = owner.grab_current()
        except tk.TclError:
            previous_grab = None

        dialog = tk.Toplevel(owner)
        dialog.withdraw()
        dialog.title(title)
        dialog.configure(background=background, borderwidth=0)
        dialog.resizable(False, False)
        try:
            if owner.winfo_viewable():
                dialog.transient(owner)
        except tk.TclError:
            pass

        outer = tk.Frame(dialog, background=background, padx=18, pady=14)
        outer.pack(fill="both", expand=True)
        top_line = tk.Frame(outer, background=accent, height=3)
        top_line.pack(fill="x", pady=(0, 12))
        top_line.pack_propagate(False)

        badge = tk.Label(
            outer, text=_ICON_CAPTION.get(icon_name, "پیام"),
            background=background, foreground=accent, anchor="e", justify="right",
            font=(_font_for(owner), 9, "bold"),
        )
        badge.pack(fill="x", pady=(0, 6))

        message_host = tk.Frame(outer, background=background, bd=0)
        message_host.pack(fill="both", expand=True, pady=(0, 12))
        msg_widget = create_inline_rtl_message_view(
            message_host, message, font=_font_for(owner), background=background,
            foreground=foreground, max_width=620, max_height=170,
        )

        actions = tk.Frame(outer, background=background)
        actions.pack(fill="x", anchor="e")
        buttons = {}

        def finish(choice):
            result["value"] = choice
            try:
                dialog.grab_release()
            except (tk.TclError, AttributeError):
                pass
            try:
                if dialog is not None and dialog.winfo_exists():
                    dialog.destroy()
            except tk.TclError:
                pass

        for choice, caption in button_specs:
            is_default = choice == default_value
            button = tk.Button(
                actions, text=caption, command=lambda value=choice: finish(value),
                font=(_font_for(owner), 9, "bold" if is_default else "normal"),
                bg=accent if is_default else "#E8EEF4",
                fg="#FFFFFF" if is_default else foreground,
                activebackground=accent if is_default else "#D9E2EC",
                activeforeground="#FFFFFF" if is_default else foreground,
                relief="flat" if is_default else "solid", bd=0 if is_default else 1,
                padx=20, pady=5, cursor="hand2", takefocus=True,
            )
            button.pack(side="right", padx=(8, 0))
            buttons[choice] = button

        dialog.protocol("WM_DELETE_WINDOW", lambda: finish(close_value))
        dialog.bind("<Escape>", lambda _event: finish(close_value))
        dialog.bind("<Return>", lambda _event: finish(default_value))
        dialog.bind("<KP_Enter>", lambda _event: finish(default_value))
        dialog.update_idletasks()

        width = max(390, min(700, dialog.winfo_reqwidth()))
        height = max(170, min(dialog.winfo_reqheight(), max(250, owner.winfo_screenheight() - 100)))
        screen_width = max(1, owner.winfo_screenwidth())
        screen_height = max(1, owner.winfo_screenheight())
        try:
            owner.update_idletasks()
            if owner.winfo_viewable():
                owner_x, owner_y = owner.winfo_rootx(), owner.winfo_rooty()
                owner_w, owner_h = owner.winfo_width(), owner.winfo_height()
                x = owner_x + max(0, (owner_w - width) // 2)
                y = owner_y + max(0, (owner_h - height) // 2)
            else:
                x = (screen_width - width) // 2
                y = (screen_height - height) // 2
        except tk.TclError:
            x = (screen_width - width) // 2
            y = (screen_height - height) // 2
        x = max(12, min(x, screen_width - width - 12))
        y = max(12, min(y, screen_height - height - 48))
        dialog.geometry("{}x{}+{}+{}".format(width, height, x, y))

        # Map and wait until the dialog is visible before grabbing input. This
        # ordering follows Tk's modal-dialog contract and prevents an invisible
        # grab from making the whole application appear frozen.
        dialog.deiconify()
        dialog.wait_visibility()
        try:
            dialog.lift(owner if owner.winfo_viewable() else None)
        except tk.TclError:
            dialog.lift()
        dialog.grab_set()
        try:
            buttons[default_value].focus_set()
        except (KeyError, tk.TclError):
            msg_widget.focus_set()
        dialog.wait_window(dialog)
        # Restore the grab that belonged to a parent modal dialog, if one is
        # still alive. Otherwise the parent form can remain visible but inert.
        if previous_grab is not None:
            try:
                if previous_grab.winfo_exists():
                    previous_grab.grab_set()
            except tk.TclError:
                pass
        return result["value"]
    except Exception:
        if dialog is not None:
            try:
                if dialog.winfo_exists():
                    try:
                        dialog.grab_release()
                    except Exception:
                        pass
                    dialog.destroy()
            except Exception:
                pass
        if previous_grab is not None:
            try:
                if previous_grab.winfo_exists():
                    previous_grab.grab_set()
            except Exception:
                pass
        if _ORIGINAL_MESSAGE_SHOW is not None:
            return _ORIGINAL_MESSAGE_SHOW(self, **new_options)
        raise



def _persian_simpledialog_buttonbox(self):
    """Use Persian captions on tkinter.simpledialog's standard action buttons."""
    box = tk.Frame(self)
    confirm = tk.Button(
        box, text="تأیید", width=10, command=self.ok, default=tk.ACTIVE,
        font=_font_for(self), takefocus=True,
    )
    confirm.pack(side="right", padx=5, pady=5)
    cancel = tk.Button(
        box, text="انصراف", width=10, command=self.cancel,
        font=_font_for(self), takefocus=True,
    )
    cancel.pack(side="right", padx=5, pady=5)
    self.bind("<Return>", self.ok)
    self.bind("<KP_Enter>", self.ok)
    self.bind("<Escape>", self.cancel)
    box.pack(anchor="e", fill="x")


def _start_message_queue_poller(root):
    """Drain worker-thread message requests safely on the Tk/UI thread."""
    global _DISPATCH_ROOT, _DISPATCHER_JOB
    _DISPATCH_ROOT = root

    def poll():
        global _DISPATCHER_JOB
        try:
            if not root.winfo_exists():
                return
            # Process one modal dialog at a time; it runs its own nested Tk
            # event loop and is deliberately never created by the worker.
            try:
                message, options = _PENDING_DIALOGS.get_nowait()
            except queue.Empty:
                message = options = None
            if message is not None:
                try:
                    _show_localized_message(message, **options)
                except Exception:
                    logging.getLogger("rasme.messagebox").exception(
                        "Queued message box could not be displayed; using native fallback")
                    try:
                        if _ORIGINAL_MESSAGE_SHOW is not None:
                            _ORIGINAL_MESSAGE_SHOW(message, **options)
                    except Exception:
                        logging.getLogger("rasme.messagebox").exception(
                            "Native message box fallback also failed")
        except tk.TclError:
            return
        try:
            _DISPATCHER_JOB = root.after(60, poll)
        except tk.TclError:
            _DISPATCHER_JOB = None

    try:
        _DISPATCHER_JOB = root.after(60, poll)
    except tk.TclError:
        _DISPATCHER_JOB = None


def install_global_messagebox_policy(root=None):
    """Install the custom Persian Tk message-box renderer once per process."""
    global _INSTALLED, _ORIGINAL_MESSAGE_SHOW, _ORIGINAL_SIMPLEDIALOG_BUTTONBOX, _UI_THREAD_ID
    if root is None:
        root = tk._default_root
    # Do not mark the policy installed before a Tk root exists. Some modules
    # import language helpers before the UI is constructed; if installation
    # happened there, the later root-aware call could never start the poller.
    if root is None:
        return False
    if _INSTALLED:
        if _DISPATCH_ROOT is None:
            _UI_THREAD_ID = threading.get_ident()
            _start_message_queue_poller(root)
        return False
    try:
        cls = messagebox.Message
        original = getattr(cls, "show", None)
        if not callable(original):
            return False
        _ORIGINAL_MESSAGE_SHOW = original
        _show_localized_message._rasme_global_messagebox_policy = True
        cls.show = _show_localized_message
        # ``simpledialog.askstring/askinteger/askfloat`` use a separate stdlib
        # dialog class with its own literal English ``OK``/``Cancel`` buttons.
        _ORIGINAL_SIMPLEDIALOG_BUTTONBOX = simpledialog.Dialog.buttonbox
        simpledialog.Dialog.buttonbox = _persian_simpledialog_buttonbox
        _INSTALLED = True
        if root is not None:
            try:
                root._rasme_global_messagebox_policy_installed = True
                _UI_THREAD_ID = threading.get_ident()
                _start_message_queue_poller(root)
            except Exception:
                logging.getLogger("rasme.messagebox").exception(
                    "Could not start the UI-thread message dispatcher")
        return True
    except Exception:
        return False


__all__ = ["MESSAGE_RENDERER_BUILD", "format_rtl_dialog_text", "create_inline_rtl_message_view", "install_global_messagebox_policy"]
