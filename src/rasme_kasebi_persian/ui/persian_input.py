"""Application-wide Persian text/letter normalization for editable Tk widgets."""
import tkinter as tk
import tkinter.font as tkfont
from decimal import Decimal, InvalidOperation

from rasme_shared_core.persian_text import (
    bind_stable_persian_input, normalize_persian_display, normalize_persian_input_letters,
    normalize_persian_input_text, normalize_persian_letters,
    to_standard_digits, to_persian_digits,
)
from rasme_shared_core.financial_setup import format_decimal_persian


_EDITABLE_CLASSES = {"Entry", "TEntry", "Text", "Spinbox", "TSpinbox", "TCombobox"}


def _widget_is_editable(widget):
    try:
        if widget.winfo_class() not in _EDITABLE_CLASSES:
            return False
        # Credential identifiers are normalized explicitly at submit time.
        # Never rewrite their active buffer on focus changes: this can disturb
        # the caret and can make a username behave differently after Tab/click.
        if bool(getattr(widget, "_rasme_skip_global_persian_normalization", False)):
            return False
        state = str(widget.cget("state")).lower()
        if state in ("disabled", "readonly"):
            return False
        # Passwords are not numeric business fields; do not rewrite secrets.
        try:
            if widget.cget("show"):
                return False
        except tk.TclError:
            pass
        return True
    except (tk.TclError, AttributeError):
        return False


def _read(widget):
    if widget.winfo_class() == "Text":
        return widget.get("1.0", "end-1c")
    return widget.get()


def _write_value(widget, value):
    """Replace a widget value while preserving insertion/selection positions.

    Normalization changes Unicode code points but not string length. Validation
    is temporarily disabled for the replacement so a strict key validator does
    not reject the intermediate empty value. The original validation mode is
    always restored afterwards.
    """
    cls = widget.winfo_class()
    try:
        caret = widget.index("insert")
    except (tk.TclError, AttributeError):
        caret = None
    selection = None
    scroll = None
    old_validate = None
    has_validate = cls in ("Entry", "TEntry", "Spinbox", "TSpinbox", "TCombobox")
    try:
        if cls == "Text":
            if widget.tag_ranges("sel"):
                selection = tuple(str(item) for item in widget.tag_ranges("sel"))
            try:
                scroll = widget.yview()
            except Exception:
                pass
        else:
            if widget.selection_present():
                selection = (int(widget.index("sel.first")), int(widget.index("sel.last")))
            try:
                scroll = widget.xview()
            except Exception:
                pass
            if has_validate:
                old_validate = str(widget.cget("validate"))
                if old_validate and old_validate != "none":
                    widget.configure(validate="none")
    except (tk.TclError, AttributeError, TypeError, ValueError):
        pass
    try:
        if cls == "Text":
            widget.delete("1.0", "end")
            widget.insert("1.0", value)
            if caret is not None:
                widget.mark_set("insert", caret)
            if selection:
                try:
                    widget.tag_add("sel", selection[0], selection[1])
                except tk.TclError:
                    pass
            if scroll:
                try:
                    widget.yview_moveto(scroll[0])
                except Exception:
                    pass
        else:
            widget.delete(0, "end")
            widget.insert(0, value)
            if caret is not None:
                widget.icursor(min(int(caret), len(value)))
            if selection:
                try:
                    widget.selection_range(selection[0], selection[1])
                except tk.TclError:
                    pass
            if scroll:
                try:
                    widget.xview_moveto(scroll[0])
                except Exception:
                    pass
    finally:
        if has_validate and old_validate is not None:
            try:
                widget.configure(validate=old_validate)
            except (tk.TclError, AttributeError):
                pass


def _normalize_persian_letters_live(widget):
    """Canonicalize Arabic keyboard variants only when they actually appear.

    It does not convert digits during active editing and does not rewrite a
    value that already uses canonical Persian letters. The handler is called
    after Tk's widget-level key binding has inserted the character.
    """
    if not _widget_is_editable(widget):
        return
    try:
        current = _read(widget)
        normalized = normalize_persian_input_letters(current)
        if current != normalized:
            _write_value(widget, normalized)
    except (tk.TclError, AttributeError, TypeError, ValueError):
        pass


def _write(widget, convert_digits=True):
    """Normalize a field only at a commit boundary, never during key entry.

    Replacing the complete value on every KeyRelease interrupts Windows IME
    composition and Tk's bidirectional cursor handling for Persian text.  The
    field is therefore left untouched while the user is typing; normalization
    is deferred until FocusOut.
    """
    current = _read(widget)
    normalized = normalize_persian_input_text(current, convert_digits=convert_digits)
    if current == normalized:
        return
    try:
        _write_value(widget, normalized)
    except (tk.TclError, AttributeError, TypeError, ValueError):
        return



def _apply_persian_font(widget, root):
    """Apply the application's selected Persian font to an editable widget."""
    try:
        family = str(getattr(root, "_rasme_ui_font_family", "Vazirmatn") or "Vazirmatn").strip()
        if not family or widget.winfo_class() not in _EDITABLE_CLASSES:
            return
        try:
            source = tkfont.Font(root=root, font=widget.cget("font"))
            current_family = str(source.cget("family") or "")
            size = source.cget("size") or 10
            weight = source.cget("weight") or "normal"
            slant = source.cget("slant") or "roman"
            underline = source.cget("underline")
            overstrike = source.cget("overstrike")
        except Exception:
            current_family, size, weight, slant, underline, overstrike = "", 10, "normal", "roman", 0, 0
        if current_family == family and getattr(widget, "_rasme_persian_font", None) is not None:
            return
        # Keep a reference on the widget: tkinter deletes a Font object when its
        # Python wrapper is collected. The copied font preserves size/style.
        applied = tkfont.Font(root=root, family=family, size=size, weight=weight,
                              slant=slant, underline=underline, overstrike=overstrike)
        widget.configure(font=applied)
        widget._rasme_persian_font = applied
    except (tk.TclError, AttributeError, TypeError, ValueError):
        pass


def install_global_persian_input(root):
    """Install safe, application-wide Persian normalization.

    Persian input normalization is applied at safe boundaries. The active text
    buffer is never replaced on every KeyRelease: doing so can reset Tk's caret,
    interrupt Windows IME composition, and scramble bidirectional Persian text.
    Arabic letter variants are normalized after paste or FocusOut.
    """
    if getattr(root, "_rasme_persian_input_installed", False):
        return root

    def _normalize_widget(widget):
        if not _widget_is_editable(widget):
            return
        convert_digits = getattr(widget, "_rasme_persian_convert_digits", True)
        try:
            _write(widget, convert_digits=convert_digits)
        except (tk.TclError, AttributeError):
            pass

    def on_focus_in(event):
        widget = getattr(event, "widget", None)
        if widget is not None:
            _apply_persian_font(widget, root)
        return None

    def _schedule_letter_normalization(widget):
        if widget is None or not _widget_is_editable(widget):
            return None
        try:
            widget.after_idle(lambda target=widget: _normalize_persian_letters_live(target))
        except (tk.TclError, AttributeError):
            _normalize_persian_letters_live(widget)
        return None

    def on_paste(event):
        # Includes keyboard and context-menu paste; after_idle waits until Tk
        # has completed the paste operation before inspecting the field.
        return _schedule_letter_normalization(getattr(event, "widget", None))

    def on_focus_out(event):
        widget = getattr(event, "widget", None)
        if widget is None or not _widget_is_editable(widget):
            return None
        _apply_persian_font(widget, root)
        try:
            widget.after_idle(lambda target=widget: _normalize_widget(target))
        except (tk.TclError, AttributeError):
            _normalize_widget(widget)
        return None

    try:
        root.bind_all("<FocusIn>", on_focus_in, add="+")
        root.bind_all("<FocusOut>", on_focus_out, add="+")
        # Do not normalize on every KeyRelease. The former handler rewrote the
        # entire Entry/Text after Arabic Yeh/Kaf, which restarted cursor blinking
        # and could move the visible caret away from the character being typed.
        root.bind_all("<<Paste>>", on_paste, add="+")
        root.bind_all("<<PasteSelection>>", on_paste, add="+")
    except tk.TclError:
        pass
    root._rasme_persian_input_installed = True
    root._rasme_persian_input_handler = on_focus_out
    return root

def bind_grouped_amount_entry(widget, should_format=None):
    """Format monetary input live while preserving the logical caret position.

    This binder is used only for numeric amount fields. Reformatting these
    fields is safe for keyboard composition because they do not accept Persian
    prose/IME text. General text fields continue to be left untouched while the
    user types; their normalization occurs only at FocusOut.
    """
    pending = {"after_id": None}

    def _enabled():
        try:
            return should_format is None or bool(should_format())
        except Exception:
            return False

    def _read():
        try:
            return widget.get()
        except Exception:
            return ""

    def _format_live():
        pending["after_id"] = None
        if not _enabled():
            return
        original = _read()
        if not original:
            return
        try:
            caret = int(widget.index("insert"))
        except Exception:
            caret = len(original)

        normalized = to_standard_digits(original)
        caret = max(0, min(caret, len(normalized)))
        digits_before = sum(1 for char in normalized[:caret] if char.isdigit())
        decimal_before = any(char in (".", "٫") for char in normalized[:caret])

        cleaned = normalized.replace("٫", ".")
        for separator in (",", "٬", "،", " ", "\u00a0"):
            cleaned = cleaned.replace(separator, "")
        if cleaned.count(".") > 1:
            return

        negative = cleaned.startswith(("-", "−"))
        if negative:
            cleaned = cleaned[1:]
        parts = cleaned.split(".", 1)
        integer_part = "".join(char for char in parts[0] if char.isdigit())
        has_decimal = len(parts) == 2
        fractional = "".join(char for char in parts[1] if char.isdigit()) if has_decimal else ""
        if not integer_part and not has_decimal:
            return

        grouped = format_decimal_persian(integer_part or "0")
        if negative:
            grouped = "−" + grouped
        if has_decimal:
            # Keep fractional zeros while the user is still editing (e.g. 12.50).
            grouped += "٫" + to_persian_digits(fractional)

        if grouped == original:
            return
        try:
            state = str(widget.cget("state")).lower()
            if state in ("disabled", "readonly"):
                return
            widget.delete(0, "end")
            widget.insert(0, grouped)

            # Restore the cursor after the same logical digit, not the same
            # raw character offset (group separators change string length).
            position = 1 if negative else 0
            seen = 0
            while position < len(grouped) and seen < digits_before:
                if to_standard_digits(grouped[position]).isdigit():
                    seen += 1
                position += 1
            if decimal_before and has_decimal:
                decimal_position = grouped.find("٫")
                if decimal_position >= 0:
                    position = max(position, decimal_position + 1)
            widget.icursor(min(position, len(grouped)))
        except Exception:
            pass

    def schedule_format(_event=None):
        if pending["after_id"] is not None:
            return
        try:
            pending["after_id"] = widget.after_idle(_format_live)
        except Exception:
            _format_live()

    # KeyRelease handles regular typing and backspace/delete. Virtual events
    # cover context-menu/keyboard paste and cut; FocusOut is a final safeguard.
    for sequence in ("<KeyRelease>", "<<Paste>>", "<<Cut>>", "<FocusOut>"):
        try:
            widget.bind(sequence, schedule_format, add="+")
        except Exception:
            pass
    return widget


def bind_persian_numeric_input(widget):
    """Convert numeric input without rewriting the active Entry buffer.

    Only the newly typed digit (or pasted chunk) is converted. This keeps the
    native insertion mark, selection replacement, and cursor blinking intact.
    Existing values are normalized on FocusOut by the shared stable binder.
    """
    try:
        return bind_stable_persian_input(
            widget, convert_digits=True, normalize_letters=False,
        )
    except (tk.TclError, AttributeError, TypeError, ValueError):
        return widget
