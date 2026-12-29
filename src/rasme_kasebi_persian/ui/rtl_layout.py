"""Application-wide right-to-left defaults for the Persian desktop UI.

Tk does not expose a reliable, cross-platform equivalent of Qt's
RightToLeft layout direction.  The application therefore uses Tk's option
 database and ttk styles for defaults, while individual complex layouts keep
 their explicit RTL geometry (right-packed controls, right-side labels, and
 left-to-right code fields).
"""
import re
import tkinter as tk
from tkinter import ttk, filedialog, colorchooser
from types import MethodType

from rasme_kasebi_persian.ui.caption_punctuation import (
    normalize_persian_caption_text, normalize_persian_field_caption_text,
)
from rasme_shared_core.persian_text import rtl_plain_paren_text, rtl_isolated_text_run
from rasme_kasebi_persian.ui.language_style import translate_caption
from rasme_kasebi_persian.ui.language_static_options import STATIC_READONLY_COMBO_GROUPS


_RTL_OPTIONS = (
    ("*Label.anchor", "e"),
    ("*Label.justify", "right"),
    ("*Entry.justify", "right"),
    ("*TEntry.justify", "right"),
    ("*Combobox.justify", "right"),
    ("*TCombobox.justify", "right"),
    ("*Spinbox.justify", "right"),
    ("*TSpinbox.justify", "right"),
    ("*Checkbutton.anchor", "e"),
    ("*Radiobutton.anchor", "e"),
    ("*Menubutton.anchor", "e"),
    ("*TCombobox*Listbox.justify", "right"),
)

# The user interface is Persian-only. Business role captions remain in their
# approved Persian form; internal English identifiers are never appended to
# visible widget text.

def _has_persian_text(value):
    return any("\u0600" <= char <= "\u06ff" or "\ufb50" <= char <= "\ufdff"
               or "\ufe70" <= char <= "\ufeff" for char in str(value or ""))


def _has_persian_letters(value):
    """True for Persian/Arabic letters, excluding digit-only LTR fragments."""
    return any(
        char.isalpha() and (
            "\u0600" <= char <= "\u06ff"
            or "\ufb50" <= char <= "\ufdff"
            or "\ufe70" <= char <= "\ufeff"
        )
        for char in str(value or "")
    )


def _normalize_mixed_rtl_caption(value, normalizer):
    """Normalize a visible Persian caption and isolate embedded LTR tokens.

    This is applied only at the widget-display boundary. Editable text and
    persisted business values remain untouched; pure Persian captions also
    retain their exact historical text for compatibility.
    """
    source = str(value or "")
    normalized = normalizer(source)
    has_ltr_token = any(
        char.isdigit() or ("A" <= char <= "Z") or ("a" <= char <= "z")
        for char in normalized
    )
    if _has_persian_letters(normalized) and has_ltr_token:
        normalized = rtl_isolated_text_run(normalized)
    result = rtl_plain_paren_text(normalized) if _has_persian_text(normalized) else normalized
    # نقطه، دونقطه و علامت‌های پایان جمله در متن فارسی بدون جهت صریح، سمت اشتباه
    # (ابتدای جمله) می‌افتند؛ یک RLM ابتدایی جهت پایه را راست‌به‌چپ می‌کند.
    stripped = result.rstrip()
    if (_has_persian_letters(result) and stripped and stripped[-1] in ".:!؟?؛،,…"
            and not result.startswith("\u200f")):
        result = "\u200f" + result
    return result



_SEGMENT_SEPARATOR = re.compile(r"\s\|\s")
_TITLE_VALUE = re.compile(
    r"^([^:：\d\u06f0-\u06f9\u0660-\u0669]*[\u0600-\u06ff][^:：\d\u06f0-\u06f9\u0660-\u0669]*?)\s*[:：]\s*(.+)$"
)
_SEGMENT_SPACER = "\u00a0"

# update_idletasks() may run idle callbacks synchronously. Guard one whole
# interpreter walk so those callbacks cannot recursively restart the RTL scan.
_RTL_TREE_WALK_ACTIVE = set()


def _remove_segment_overlay(widget):
    overlay = getattr(widget, "_rasme_segment_overlay", None)
    if overlay is None:
        return
    try:
        overlay.destroy()
    except (tk.TclError, AttributeError):
        pass
    widget._rasme_segment_overlay = None
    try:
        widget.configure(padx=getattr(widget, "_rasme_segment_saved_padx", 1),
                         pady=getattr(widget, "_rasme_segment_saved_pady", 1))
    except (tk.TclError, AttributeError):
        pass


def _sync_segment_overlay(widget, raw, force=False):
    """Render long mixed-direction descriptions as ordered inline text runs.

    This is the application-wide counterpart of the warning-dialog renderer:
    Persian text, numbers and Latin identifiers are separate native Tk labels
    packed from the visual right edge. It is intentionally limited to long
    display labels (and legacy multi-segment captions); editable Entry/Text
    fields and short field captions keep their original native behavior.
    """
    try:
        if widget.winfo_class() != "Label" or getattr(widget, "_rasme_rtl_text_locked", False):
            return None
        from rasme_shared_core.persian_text import strip_bidi_format_controls
        text = strip_bidi_format_controls(str(raw or ""))
        has_rtl = _has_persian_letters(text)
        has_latin_identifier = any(char.isascii() and char.isalpha() for char in text)
        numbered_start = bool(re.match(r"^\s*[0-9۰-۹٠-٩]+\s*[.)\-٫]\s*\S+", text))
        has_segments = bool(_SEGMENT_SEPARATOR.search(text))
        # Do not build an overlay for ordinary Persian prose. Native Tk already
        # lays out a pure RTL sentence correctly when anchor/justify are set.
        # The overlay is reserved for text whose visual order is actually
        # ambiguous: numbered steps, legacy title/value segments, or mixed
        # Persian plus digits/Latin identifiers. This materially reduces the
        # startup cost on dense pages such as the dashboard.
        should_render = has_rtl and (
            has_segments or numbered_start
            or (len(text.strip()) >= 16 and has_latin_identifier)
        )
        if not should_render:
            _remove_segment_overlay(widget)
            for attribute in ("_rasme_segment_overlay_source", "_rasme_segment_overlay_spacer",
                              "_rasme_segment_overlay_width"):
                try:
                    delattr(widget, attribute)
                except AttributeError:
                    pass
            return None

        # Labels are often configured while their page is still being built.
        # Defer the expensive renderer until the label is mapped and has a real
        # geometry allocation; the global Map handler will normalize it then.
        try:
            if not widget.winfo_ismapped():
                return None
        except (tk.TclError, AttributeError):
            return None

        try:
            current_width = int(widget.winfo_width())
        except (tk.TclError, AttributeError, TypeError, ValueError):
            current_width = 0
        try:
            wrap_limit = int(float(str(widget.cget("wraplength") or 0)))
        except (tk.TclError, AttributeError, TypeError, ValueError):
            wrap_limit = 0
        try:
            parent_width = int(widget.master.winfo_width())
        except (tk.TclError, AttributeError, TypeError, ValueError):
            parent_width = 0
        if current_width > 80 and parent_width > 80:
            available = min(current_width - 14, parent_width - 18)
        elif current_width > 80:
            available = current_width - 14
        else:
            available = parent_width - 18
        if available < 150:
            available = wrap_limit or 620
        if wrap_limit > 0:
            available = min(available, wrap_limit)
        available = max(180, min(available, 1400))

        existing = getattr(widget, "_rasme_segment_overlay", None)
        old_source = getattr(widget, "_rasme_segment_overlay_source", None)
        old_width = getattr(widget, "_rasme_segment_overlay_width", 0)
        if (existing is not None and not force and text == old_source
                and abs(available - int(old_width or 0)) < 36):
            return getattr(widget, "_rasme_segment_overlay_spacer", " ")

        bg = widget.cget("bg")
        fg = widget.cget("fg")
        selected_font = widget.cget("font")
        _remove_segment_overlay(widget)
        if not hasattr(widget, "_rasme_segment_saved_padx"):
            widget._rasme_segment_saved_padx = int(float(str(widget.cget("padx") or 1)))
            widget._rasme_segment_saved_pady = int(float(str(widget.cget("pady") or 1)))

        # Reuse the exact directional tokenization and word-boundary wrapping
        # already used by the application's Persian warning/confirmation boxes.
        from tkinter import font as tkfont
        from rasme_kasebi_persian.ui.global_messagebox_policy import (
            _directional_runs, _wrap_directional_runs,
        )
        try:
            measure_font = tkfont.Font(root=widget.winfo_toplevel(), font=selected_font)
        except Exception:
            measure_font = tkfont.nametofont("TkDefaultFont")

        rows = []
        for paragraph in text.splitlines() or [text]:
            if not paragraph.strip():
                rows.append([])
            else:
                rows.extend(_wrap_directional_runs(
                    _directional_runs(paragraph), measure_font, available,
                ))
        if not rows:
            rows = [[]]

        overlay = tk.Frame(widget, bg=bg, bd=0, highlightthickness=0)
        overlay._rasme_rtl_text_locked = True

        for row_runs in rows:
            line = tk.Frame(overlay, bg=bg, bd=0, highlightthickness=0)
            line.pack(fill="x", anchor="e", pady=(0, 1))
            if not row_runs:
                spacer = tk.Label(line, text=" ", bg=bg, fg=fg, font=selected_font,
                                  bd=0, padx=0, pady=0, height=1)
                spacer._rasme_rtl_text_locked = True
                spacer.pack(side="right", anchor="e")
                continue
            if len(row_runs) == 1 and row_runs[0][0] == "ltr" and not _has_persian_text(row_runs[0][1]):
                label = tk.Label(
                    line, text=row_runs[0][1], bg=bg, fg=fg, font=selected_font,
                    justify="left", anchor="w", bd=0, padx=0, pady=0,
                )
                label._rasme_rtl_text_locked = True
                label._rasme_direction = "ltr"
                label.pack(side="left", fill="x", expand=True, anchor="w")
                continue
            # The first logical run is placed at the right; subsequent runs
            # are placed to its left, matching the warning dialog's renderer.
            for direction, run_text in row_runs:
                rtl = direction == "rtl"
                label = tk.Label(
                    line, text=run_text, bg=bg, fg=fg, font=selected_font,
                    justify="right" if rtl else "left",
                    anchor="e" if rtl else "w", bd=0, padx=0, pady=0,
                )
                label._rasme_rtl_text_locked = True
                label._rasme_direction = direction
                label.pack(side="right", padx=(0, 3), anchor="e")

        # Avoid update_idletasks() here. It re-enters Tk's idle queue while a
        # page is still being constructed and, when repeated for many labels,
        # blocks the main thread long enough to look like a frozen dashboard.
        line_height = max(1, int(measure_font.metrics("linespace")))
        row_widths = []
        for row_runs in rows:
            if not row_runs:
                row_widths.append(1)
            else:
                row_widths.append(sum(measure_font.measure(part) + 6 for _, part in row_runs))
        needed_width = max(1, min(available, max(row_widths or [1])))
        needed_height = max(1, len(rows) * (line_height + 1))
        overlay.configure(width=needed_width, height=needed_height)
        overlay.pack_propagate(False)
        # The hidden source label reserves the same number of rows; the overlay
        # paints the real content over it. This keeps pack/grid geometry stable.
        spacer_text = "\n".join("\u00a0" for _ in rows)
        saved_pady = int(getattr(widget, "_rasme_segment_saved_pady", 1))
        extra_pady = max(saved_pady, (needed_height - (line_height * len(rows))) // 2 + saved_pady)
        saved_padx = int(getattr(widget, "_rasme_segment_saved_padx", 1))
        reserve_padx = max(saved_padx, min(needed_width // 2, max(8, available // 4)))
        widget.configure(padx=reserve_padx, pady=extra_pady)
        # A place overlay retains the original label's geometry contract while
        # every visible glyph is drawn by direction-homogeneous child labels.
        overlay.place(relx=1.0, rely=0.5, anchor="e", x=-2)
        overlay.lift()
        widget._rasme_segment_overlay = overlay
        widget._rasme_segment_overlay_source = text
        widget._rasme_segment_overlay_spacer = spacer_text
        widget._rasme_segment_overlay_width = available
        try:
            widget._rasme_segment_overlay_parent_width = int(widget.master.winfo_width())
        except (tk.TclError, AttributeError, TypeError, ValueError):
            widget._rasme_segment_overlay_parent_width = 0

        # Reflow when a responsive page changes its allocated width. One pending
        # callback per label avoids the repeated Map/Configure storms seen in Tk.
        if not getattr(widget, "_rasme_segment_resize_bound", False):
            def refresh_on_resize(event, current=widget):
                if getattr(event, "widget", None) is not current:
                    return
                if getattr(current, "_rasme_segment_resize_pending", False):
                    return
                try:
                    if not current.winfo_exists():
                        return
                    source = getattr(current, "_rasme_segment_overlay_source", None)
                    old_parent = int(getattr(current, "_rasme_segment_overlay_parent_width", 0) or 0)
                    parent_now = int(current.master.winfo_width())
                    # Our own padding/overlay can generate a Label Configure
                    # event. Only an actual parent-layout width change should
                    # trigger a reflow; this prevents self-induced resize loops.
                    if not source or old_parent <= 80 or parent_now <= 80 or abs(parent_now - old_parent) < 60:
                        return
                    current._rasme_segment_resize_pending = True
                    def do_refresh():
                        try:
                            if current.winfo_exists():
                                _sync_segment_overlay(current, source, force=True)
                        except (tk.TclError, AttributeError):
                            pass
                        finally:
                            current._rasme_segment_resize_pending = False
                    do_refresh._rasme_diagnostics_ignore_storm = True
                    current.after_idle(do_refresh)
                except (tk.TclError, AttributeError, TypeError, ValueError):
                    current._rasme_segment_resize_pending = False
            refresh_on_resize._rasme_diagnostics_ignore_storm = True
            widget.bind("<Configure>", refresh_on_resize, add="+")
            widget._rasme_segment_resize_bound = True
        return spacer_text
    except Exception:  # display repair must never prevent a screen from opening
        try:
            _remove_segment_overlay(widget)
        except Exception:
            pass
        return None


def _display_text_for(widget, raw, normalize, translate=True):
    # StringVar-backed labels are business data by default. Only known form
    # captions or explicitly opted-in captions may use the language glossary.
    display_raw = translate_caption(raw) if translate else str(raw or "")
    spacer = _sync_segment_overlay(widget, display_raw)
    if spacer is not None:
        return spacer
    return _normalize_mixed_rtl_caption(display_raw, normalize)


def _widget_text(widget):
    try:
        value = widget.cget("text")
        if value:
            return str(value)
    except (tk.TclError, AttributeError):
        pass
    try:
        variable = widget.cget("textvariable")
        if variable:
            return str(widget.getvar(variable))
    except (tk.TclError, AttributeError, TypeError):
        pass
    return ""



def _render_rtl_widget_text(widget, value, key="text", field_caption=False):
    """Normalize Persian UI text at the Tk boundary.

    قاعدهٔ دفتر حق‌العمل: ویجت‌های تک‌متنی پرانتز نمی‌کشند (توضیح با «؛» جدا می‌شود)،
    و پرانتزها فقط در ویجت‌های چندخانه‌ای (RtlFieldCaption) نمایش داده می‌شوند.
    متن اصلی و متن نمایشی هر ویجت ردیابی می‌شود تا نمایش مجدد، متن را دوباره
    تغییر ندهد.
    """
    current = str(value or "")
    states = getattr(widget, "_rasme_rtl_rendered_values", None)
    if not isinstance(states, dict):
        states = {}
        try:
            widget._rasme_rtl_rendered_values = states
        except (AttributeError, TypeError):
            states = {}
    previous = states.get(key)
    source = previous[0] if previous and current == previous[1] else current
    normalize = normalize_persian_field_caption_text if field_caption else normalize_persian_caption_text
    rendered = _display_text_for(widget, source, normalize) if key == "text" else \
        _normalize_mixed_rtl_caption(translate_caption(source), normalize)
    states[key] = (source, rendered)
    return rendered



def _install_caption_textvariable_proxy(widget):
    """Normalize dynamic Label text without mutating its business StringVar.

    A label may receive new caption text after its first Map event. Tk's
    textvariable binding would otherwise bypass the one-time widget scan.
    Keep the original variable as the data source and bind the label to a
    dedicated display variable whose value is normalized on every update.
    """
    if getattr(widget, "_rasme_caption_textvariable_proxy_installed", False):
        return
    try:
        original_name = str(widget.cget("textvariable") or "").strip()
    except (tk.TclError, AttributeError):
        return
    if not original_name:
        return
    try:
        raw_value = str(widget.getvar(original_name))
        # A StringVar may contain a party/product name or another business value.
        # Geometry is not sufficient evidence that its contents are a caption.
        # Dynamic variables are translated only when their creator opts in.
        translate_dynamic = bool(getattr(widget, "_rasme_translate_textvariable", False))
        normalize = (normalize_persian_field_caption_text
                     if _is_form_field_caption_widget(widget)
                     else normalize_persian_caption_text)
        display_var = tk.StringVar(
            master=widget, value=_display_text_for(widget, raw_value, normalize, translate=translate_dynamic),
        )
        widget.configure(textvariable=display_var)
        callback_command = widget.register(
            lambda *_args, current=widget, source=original_name, target=display_var:
                _refresh_caption_display_variable(current, source, target)
        )
        widget.tk.call("trace", "add", "variable", original_name, "write", callback_command)
        widget._rasme_caption_source_variable = original_name
        widget._rasme_caption_display_variable = display_var
        widget._rasme_caption_translate_dynamic = translate_dynamic
        widget._rasme_caption_trace_command = callback_command
        widget._rasme_caption_textvariable_proxy_installed = True

        def cleanup(event, current=widget, source=original_name, command=callback_command):
            if getattr(event, "widget", None) is not current:
                return
            try:
                current.tk.call("trace", "remove", "variable", source, "write", command)
            except (tk.TclError, AttributeError):
                pass
        widget.bind("<Destroy>", cleanup, add="+")
    except (tk.TclError, AttributeError, TypeError, ValueError):
        return


def _refresh_caption_display_variable(widget, source_name, display_variable):
    try:
        raw_value = str(widget.getvar(source_name))
        normalize = (normalize_persian_field_caption_text
                     if _is_form_field_caption_widget(widget)
                     else normalize_persian_caption_text)
        translate_dynamic = bool(getattr(widget, "_rasme_caption_translate_dynamic", False))
        normalized = _display_text_for(widget, raw_value, normalize, translate=translate_dynamic)
        if display_variable.get() != normalized:
            display_variable.set(normalized)
    except (tk.TclError, AttributeError, TypeError, ValueError):
        pass


def _translate_static_combo_values(values):
    return tuple(translate_caption(value) for value in values)


def _refresh_static_combobox_display(widget):
    state = getattr(widget, "_rasme_static_combo_option_proxy", None)
    if not isinstance(state, dict):
        return False
    try:
        translated = _translate_static_combo_values(state["raw_values"])
        state["display_to_raw"] = {display: raw for raw, display in zip(state["raw_values"], translated)}
        state["raw_to_display"] = {raw: display for raw, display in zip(state["raw_values"], translated)}
        widget.configure(values=translated)
        state["busy"] = True
        try:
            raw_value = state["source_var"].get()
            state["display_var"].set(state["raw_to_display"].get(raw_value, raw_value))
        finally:
            state["busy"] = False
        return True
    except (tk.TclError, AttributeError, TypeError, ValueError):
        return False


def _install_static_combobox_proxy(widget):
    """Translate only exact literal readonly groups while preserving canonical values.

    Dynamic customer, bank, product, owner, warehouse and other data lists are
    deliberately excluded. The visible list uses translated captions, but
    ``get()`` and ``set()`` keep the original enum values expected by workflows.
    """
    if getattr(widget, "_rasme_static_combo_option_proxy", None):
        _refresh_static_combobox_display(widget)
        return
    try:
        if str(widget.cget("state")) != "readonly":
            return
        raw_values = tuple(str(value) for value in widget.cget("values"))
        if raw_values not in STATIC_READONLY_COMBO_GROUPS:
            return
        original_variable_name = str(widget.cget("textvariable") or "").strip()
        if original_variable_name:
            source_var = tk.StringVar(master=widget, name=original_variable_name)
        else:
            try:
                initial = str(widget.get() or "")
            except tk.TclError:
                initial = ""
            source_var = tk.StringVar(master=widget, value=initial)
        display_var = tk.StringVar(master=widget, value="")
        state = {
            "raw_values": raw_values,
            "source_var": source_var,
            "display_var": display_var,
            "busy": False,
            "raw_to_display": {},
            "display_to_raw": {},
        }
        widget._rasme_static_combo_option_proxy = state

        def source_changed(*_args, current=widget, proxy=state):
            if proxy["busy"]:
                return
            try:
                raw = proxy["source_var"].get()
                display = proxy["raw_to_display"].get(raw, raw)
                proxy["busy"] = True
                if proxy["display_var"].get() != display:
                    proxy["display_var"].set(display)
            except (tk.TclError, AttributeError):
                pass
            finally:
                proxy["busy"] = False

        def display_changed(*_args, proxy=state):
            if proxy["busy"]:
                return
            try:
                visible = proxy["display_var"].get()
                raw = proxy["display_to_raw"].get(visible, visible)
                proxy["busy"] = True
                if proxy["source_var"].get() != raw:
                    proxy["source_var"].set(raw)
            except (tk.TclError, AttributeError):
                pass
            finally:
                proxy["busy"] = False

        state["source_trace"] = source_var.trace_add("write", source_changed)
        state["display_trace"] = display_var.trace_add("write", display_changed)
        widget.configure(textvariable=display_var)
        _refresh_static_combobox_display(widget)

        def canonical_get(_self, proxy=state):
            try:
                return proxy["source_var"].get()
            except (tk.TclError, AttributeError):
                return ""

        def canonical_set(_self, value, proxy=state):
            value = str(value if value is not None else "")
            try:
                proxy["source_var"].set(value)
                visible = proxy["raw_to_display"].get(value, value)
                proxy["display_var"].set(visible)
            except (tk.TclError, AttributeError):
                pass

        widget.get = MethodType(canonical_get, widget)
        widget.set = MethodType(canonical_set, widget)
        widget._rasme_static_combo_methods_installed = True
    except (tk.TclError, AttributeError, TypeError, ValueError):
        try:
            widget._rasme_static_combo_option_proxy = None
        except Exception:
            pass


def _is_label_widget(widget):
    """Return True for labels, including small frames used as RTL captions."""
    try:
        klass = widget.winfo_class()
    except (tk.TclError, AttributeError):
        return False
    if klass in ("Label", "TLabel"):
        return True
    if klass not in ("Frame", "TFrame"):
        return False
    try:
        children = widget.winfo_children()
    except (tk.TclError, AttributeError):
        return False
    # RtlFieldCaption contains one or two label widgets (caption + colon) and
    # no editable controls. Treat the wrapper as a label for grid pairing.
    return bool(children) and all(
        _is_label_widget(child) or child.winfo_class() in ("Label", "TLabel")
        for child in children
    )


def _is_input_widget(widget):
    try:
        klass = widget.winfo_class()
    except (tk.TclError, AttributeError):
        return False
    if klass in (
        "Entry", "TEntry", "Combobox", "TCombobox", "Spinbox", "TSpinbox",
        "Text", "Treeview", "Listbox", "TListbox",
    ):
        return True
    if klass in ("Frame", "TFrame"):
        try:
            return any(_is_input_widget(child) for child in widget.winfo_children())
        except (tk.TclError, AttributeError):
            return False
    return False


def _is_form_field_caption_widget(widget):
    """Detect a Persian label that is physically paired with an input control.

    The shared RtlFieldCaption handles composite labels directly. This helper
    covers legacy direct tk.Label captions in forms and filters, without
    stripping colons from explanatory paragraphs, alerts or dashboard prose.
    """
    try:
        parent = widget.master
        manager = widget.winfo_manager()
        if manager == "grid":
            info = widget.grid_info()
            row = int(info.get("row", 0))
            for sibling in parent.winfo_children():
                if sibling is widget:
                    continue
                try:
                    sibling_info = sibling.grid_info()
                    if sibling_info and int(sibling_info.get("row", -1)) == row:
                        if _is_input_widget(sibling):
                            return True
                except (tk.TclError, TypeError, ValueError):
                    continue
        elif manager == "pack":
            info = widget.pack_info()
            pack_parent = parent
            in_name = str(info.get("in", "") or "").strip()
            if in_name:
                try:
                    pack_parent = widget.nametowidget(in_name)
                except (KeyError, tk.TclError, AttributeError):
                    pack_parent = parent
            for sibling in pack_parent.winfo_children():
                if sibling is not widget and _is_input_widget(sibling):
                    return True
    except (tk.TclError, AttributeError, TypeError, ValueError):
        return False
    return False


def _is_vertical_scrollbar(widget):
    try:
        return widget.winfo_class() in ("Scrollbar", "TScrollbar") and str(
            widget.cget("orient")
        ) == "vertical"
    except (tk.TclError, AttributeError):
        return False


def _is_scroll_content_widget(widget):
    try:
        return widget.winfo_class() in ("Treeview", "Canvas", "Text", "Listbox")
    except (tk.TclError, AttributeError):
        return False


def _subtree_has_persian_text(widget, depth=0):
    """Find Persian captions inside a packed panel without treating IDs as RTL."""
    if depth > 12:
        return False
    if _has_persian_letters(_widget_text(widget)):
        return True
    try:
        if widget.winfo_class() == "Treeview":
            for column in widget.cget("columns"):
                if _has_persian_letters(widget.heading(column).get("text", "")):
                    return True
        children = widget.winfo_children()
    except (tk.TclError, AttributeError, TypeError):
        return False
    return any(_subtree_has_persian_text(child, depth + 1) for child in children)


def _grid_rtl_votes(parent):
    """Infer direction from form pairs and table/scrollbar placement."""
    rows = {}
    table_scroll_pairs = []
    for child in parent.winfo_children():
        try:
            info = child.grid_info()
            if not info:
                continue
            row = int(info.get("row", 0))
            col = int(info.get("column", 0))
            span = max(1, int(info.get("columnspan", 1)))
            klass = child.winfo_class()
            if _is_scroll_content_widget(child):
                table_scroll_pairs.append(("table", row, col, span, child))
            elif _is_vertical_scrollbar(child):
                table_scroll_pairs.append(("scroll", row, col, span, child))
            kind = "label" if _is_label_widget(child) else ("input" if _is_input_widget(child) else None)
            if kind:
                rows.setdefault(row, []).append((kind, col, span, child))
        except (tk.TclError, TypeError, ValueError):
            continue

    rtl_votes = 0
    ltr_votes = 0
    for items in rows.values():
        labels = [item for item in items if item[0] == "label"]
        inputs = [item for item in items if item[0] == "input"]
        for input_item in inputs:
            _kind, input_col, input_span, _widget = input_item
            input_end = input_col + input_span - 1
            candidates = []
            for label_item in labels:
                _kind, label_col, label_span, _label = label_item
                label_end = label_col + label_span - 1
                if label_col > input_end:
                    candidates.append((label_col - input_end, "rtl"))
                elif input_col > label_end:
                    candidates.append((input_col - label_end, "ltr"))
            if candidates:
                direction = min(candidates, key=lambda candidate: candidate[0])[1]
                if direction == "rtl":
                    rtl_votes += 1
                else:
                    ltr_votes += 1

    # Scrollable content (tables, canvases, and text panels) and its vertical
    # scrollbar are one visual unit. In a Persian window content occupies the
    # right and the scrollbar the left. Tk's default often puts it on the right.
    for table in (item for item in table_scroll_pairs if item[0] == "table"):
        for scroll in (item for item in table_scroll_pairs if item[0] == "scroll"):
            if table[1] != scroll[1]:
                continue
            table_start, table_end = table[2], table[2] + table[3] - 1
            scroll_start, scroll_end = scroll[2], scroll[2] + scroll[3] - 1
            if table_end < scroll_start:
                ltr_votes += 1
            elif scroll_end < table_start:
                rtl_votes += 1
    return rtl_votes, ltr_votes


def _reflect_grid_to_rtl(parent):
    """Mirror an authored LTR form grid once, preserving row/column spans."""
    if getattr(parent, "_rasme_rtl_grid_reflected", False):
        return False
    rtl_votes, ltr_votes = _grid_rtl_votes(parent)
    if not ltr_votes or ltr_votes <= rtl_votes:
        return False

    children = []
    max_column = 0
    for child in parent.winfo_children():
        try:
            info = child.grid_info()
            if not info:
                continue
            column = int(info.get("column", 0))
            span = max(1, int(info.get("columnspan", 1)))
            max_column = max(max_column, column + span - 1)
            children.append((child, info, column, span))
        except (tk.TclError, TypeError, ValueError):
            continue

    for child, info, column, span in children:
        info["column"] = max_column - column - span + 1
        sticky = str(info.get("sticky", ""))
        if sticky:
            info["sticky"] = sticky.translate(str.maketrans({"e": "w", "w": "e", "E": "W", "W": "E"}))
        try:
            child.grid_configure(**info)
        except (tk.TclError, TypeError):
            pass

    # Mirror the column sizing rules too, otherwise the wide input columns
    # would remain on the old LTR side after widget positions are reflected.
    try:
        original = [parent.grid_columnconfigure(index) for index in range(max_column + 1)]
        for index, config in enumerate(original):
            target = max_column - index
            for option in ("minsize", "pad", "weight", "uniform"):
                value = config.get(option)
                if value is not None:
                    try:
                        parent.grid_columnconfigure(target, **{option: value})
                    except tk.TclError:
                        pass
    except (tk.TclError, AttributeError):
        pass
    parent._rasme_rtl_grid_reflected = True
    return True


def _reflect_pack_to_rtl(parent):
    """Mirror left-packed RTL rows and table/vertical-scrollbar pairs."""
    if getattr(parent, "_rasme_rtl_pack_reflected", False):
        return False
    children = []
    for child in parent.winfo_children():
        try:
            info = child.pack_info()
            if info:
                children.append((child, info))
        except (tk.TclError, AttributeError):
            continue
    if len(children) < 2:
        return False

    tables = [child for child, _info in children if _is_scroll_content_widget(child)]
    scrollbars = [child for child, _info in children if _is_vertical_scrollbar(child)]
    if tables and scrollbars:
        table = tables[0]
        scrollbar = scrollbars[0]
        try:
            parent.update_idletasks()
            table_left = table.winfo_x()
            scrollbar_left = scrollbar.winfo_x()
        except tk.TclError:
            table_left = scrollbar_left = 0
        if table_left < scrollbar_left:
            for child, info in children:
                side = str(info.get("side", "top"))
                if side == "left":
                    info["side"] = "right"
                elif side == "right":
                    info["side"] = "left"
                try:
                    child.pack_configure(**info)
                except (tk.TclError, TypeError):
                    pass
            parent._rasme_rtl_pack_reflected = True
            return True

    # Pack(side='left') lays children out in construction order from the
    # physical left edge.  In a Persian row the first action/caption must be
    # on the right, even when the row contains buttons only (no Entry).
    if any(str(info.get("side", "top")) != "left" for _child, info in children):
        return False
    persian_children = [
        child for child, _info in children
        if _subtree_has_persian_text(child)
    ]
    if not persian_children:
        return False

    labels = [child for child, _info in children if _is_label_widget(child)]
    inputs = [child for child, _info in children if _is_input_widget(child)]
    # A row with a single Persian label plus numeric-only cells (for example
    # the live clock) is a mixed-direction value, not an RTL action/panel row.
    if not (labels and inputs) and len(persian_children) < 2:
        return False
    try:
        parent.update_idletasks()
        if labels and inputs:
            # Use actual geometry rather than construction order; complex
            # forms may create inputs before captions.
            ltr = any(label.winfo_x() < control.winfo_x() for label in labels for control in inputs)
        else:
            ordered = [child for child, _info in children]
            ltr = any(ordered[index].winfo_x() < ordered[index + 1].winfo_x()
                      for index in range(len(ordered) - 1))
    except tk.TclError:
        ltr = False
    if not ltr:
        return False

    for child, info in children:
        info["side"] = "right"
        try:
            child.pack_configure(**info)
        except (tk.TclError, TypeError):
            pass
    parent._rasme_rtl_pack_reflected = True
    return True


def _normalize_container_geometry(widget):
    """Apply physical RTL order to form rows, not merely text alignment."""
    try:
        _reflect_grid_to_rtl(widget)
        _reflect_pack_to_rtl(widget)
    except (tk.TclError, AttributeError):
        pass


def _normalize_one_widget(widget):
    """Repair left-default alignment only where the widget contains Persian.

    Explicit center alignment is preserved. Latin-only identifiers and file
    paths are deliberately left alone so LTR content remains readable. Widgets
    carrying an explicit mixed-direction contract are left untouched.
    """
    if getattr(widget, "_rasme_rtl_text_locked", False):
        return
    try:
        klass = widget.winfo_class()
    except (tk.TclError, AttributeError):
        return

    if klass in ("Combobox", "TCombobox"):
        _install_static_combobox_proxy(widget)
        try:
            widget.configure(justify="right")
        except (tk.TclError, AttributeError):
            pass

    elif klass in ("Label", "TLabel", "Button", "TButton", "Checkbutton",
                 "TCheckbutton", "Radiobutton", "TRadiobutton", "Menubutton"):
        # Refresh existing display proxies after a language change. The source
        # StringVar is never translated or overwritten.
        if getattr(widget, "_rasme_caption_textvariable_proxy_installed", False):
            _refresh_caption_display_variable(
                widget, widget._rasme_caption_source_variable,
                widget._rasme_caption_display_variable,
            )
        else:
            _install_caption_textvariable_proxy(widget)
        text = _widget_text(widget)
        if _has_persian_text(text) and not getattr(widget, "_rasme_caption_textvariable_proxy_installed", False):
            normalized_text = _render_rtl_widget_text(
                widget, text, field_caption=(klass in ("Label", "TLabel")
                                             and _is_form_field_caption_widget(widget)),
            )
            if normalized_text != text:
                try:
                    widget.configure(text=normalized_text)
                    text = normalized_text
                except (tk.TclError, AttributeError):
                    pass
            try:
                anchor = str(widget.cget("anchor"))
                if anchor in ("w", "nw", "sw"):
                    widget.configure(anchor={"w": "e", "nw": "ne", "sw": "se"}[anchor])
            except (tk.TclError, AttributeError):
                pass
            try:
                if str(widget.cget("justify")) == "left":
                    widget.configure(justify="right")
            except (tk.TclError, AttributeError):
                pass
            # Geometry-manager anchors are independent from the text anchor.
            # Flip only a left-stuck Persian widget; preserve center/right.
            try:
                packed = widget.pack_info()
                pack_anchor = str(packed.get("anchor", "center"))
                if pack_anchor in ("w", "nw", "sw"):
                    packed["anchor"] = {"w": "e", "nw": "ne", "sw": "se"}[pack_anchor]
                    widget.pack_configure(**packed)
            except (tk.TclError, AttributeError):
                pass
            try:
                gridded = widget.grid_info()
                sticky = str(gridded.get("sticky", ""))
                if sticky and "w" in sticky and "e" not in sticky:
                    gridded["sticky"] = sticky.replace("w", "e")
                    widget.grid_configure(**gridded)
            except (tk.TclError, AttributeError):
                pass

    elif klass in ("Labelframe", "TLabelframe"):
        frame_text = _widget_text(widget)
        if _has_persian_text(frame_text):
            normalized_text = _render_rtl_widget_text(widget, frame_text, key="labelframe_text")
            if normalized_text != frame_text:
                try:
                    widget.configure(text=normalized_text)
                except (tk.TclError, AttributeError):
                    pass
            try:
                widget.configure(labelanchor="ne")
            except (tk.TclError, AttributeError):
                pass

    elif klass == "Treeview":
        # Keep each table's authored visual column order, while normalizing
        # Persian heading punctuation and aligning headings and values right.
        try:
            for column in widget.cget("columns"):
                heading = widget.heading(column)
                heading_text = str(heading.get("text", ""))
                if _has_persian_text(heading_text):
                    normalized_heading = _render_rtl_widget_text(widget, heading_text, key="heading:{}".format(column))
                    widget.heading(column, text=normalized_heading, anchor="e")
                current_anchor = str(widget.column(column, "anchor"))
                if current_anchor in ("w", "center"):
                    widget.column(column, anchor="e")
        except (tk.TclError, AttributeError, TypeError):
            pass

    elif klass == "Canvas":
        for item_id, source_text in list(getattr(widget, "_rasme_static_caption_items", ())):
            try:
                widget.itemconfigure(item_id, text=translate_caption(source_text))
            except (tk.TclError, AttributeError):
                continue

    elif klass == "Text":
        # Text widgets use tags (not a widget-level justify option). Reapply the
        # RTL paragraph tag after edits, paste, undo/redo and programmatic inserts;
        # the initial Map scan alone leaves newly-added lines with native LTR defaults.
        try:
            widget.tag_configure("rasme_global_rtl", justify="right")
            widget.tag_add("rasme_global_rtl", "1.0", "end")
            if not getattr(widget, "_rasme_dynamic_text_rtl_bound", False):
                def apply_text_rtl_tag(current=widget):
                    try:
                        if current.winfo_exists():
                            current.tag_add("rasme_global_rtl", "1.0", "end")
                    except (tk.TclError, AttributeError):
                        pass
                    finally:
                        try:
                            current._rasme_dynamic_text_rtl_pending = False
                        except Exception:
                            pass
                apply_text_rtl_tag._rasme_diagnostics_ignore_storm = True
                def schedule_text_rtl_tag(_event=None, current=widget):
                    if getattr(current, "_rasme_dynamic_text_rtl_pending", False):
                        return None
                    try:
                        current._rasme_dynamic_text_rtl_pending = True
                        return current.after_idle(apply_text_rtl_tag)
                    except (tk.TclError, AttributeError):
                        current._rasme_dynamic_text_rtl_pending = False
                        return None
                schedule_text_rtl_tag._rasme_diagnostics_ignore_storm = True
                for sequence in ("<KeyRelease>", "<<Paste>>", "<<Cut>>", "<<Undo>>", "<<Redo>>"):
                    widget.bind(sequence, schedule_text_rtl_tag, add="+")
                widget._rasme_dynamic_text_rtl_bound = True
        except (tk.TclError, AttributeError):
            pass

    elif klass == "Menu":
        try:
            end = widget.index("end")
            if end is not None:
                for index in range(int(end) + 1):
                    label = widget.entrycget(index, "label")
                    if _has_persian_text(label):
                        normalized_label = _menu_display_caption(label)
                        widget.entryconfigure(index, label=normalized_label, justify="right")
        except (tk.TclError, AttributeError, TypeError, ValueError):
            pass



_DYNAMIC_TEXT_CLASSES = (
    (tk, ("Label", "Button", "Checkbutton", "Radiobutton", "Menubutton", "LabelFrame")),
    (ttk, ("Label", "Button", "Checkbutton", "Radiobutton", "Labelframe", "Menubutton")),
)


def _wrap_dynamic_text_configure(widget_class):
    """Apply the display standards to text assigned after the first Map event.

    The Map-time scan only sees the first text. Captions, buttons and status
    labels are frequently replaced later with ``configure(text=...)`` or
    ``widget["text"] = ...``; those updates would otherwise skip the parenthesis,
    digit and RTL-run standards. Rendering is tracked per widget, so passing an
    already rendered value back never swaps the punctuation twice.
    """
    if getattr(widget_class, "_rasme_dynamic_text_wrapped", False):
        return
    original = widget_class.configure

    def configure(self, cnf=None, **kw):
        try:
            if not getattr(self, "_rasme_rtl_text_locked", False) and not getattr(
                    self, "_rasme_caption_textvariable_proxy_installed", False):
                is_label = widget_class.__name__ in ("Label",)
                if isinstance(cnf, dict) and isinstance(cnf.get("text"), str):
                    text = cnf["text"]
                    if _has_persian_text(text):
                        cnf = dict(cnf)
                        cnf["text"] = _render_rtl_widget_text(
                            self, text,
                            field_caption=(is_label and _is_form_field_caption_widget(self)))
                elif isinstance(kw.get("text"), str) and _has_persian_text(kw["text"]):
                    kw = dict(kw)
                    kw["text"] = _render_rtl_widget_text(
                        self, kw["text"],
                        field_caption=(is_label and _is_form_field_caption_widget(self)))
        except Exception:  # display normalization must never block a UI update
            pass
        result = original(self, cnf, **kw)
        try:
            changed_keys = set(kw)
            if isinstance(cnf, dict):
                changed_keys.update(cnf)
            if (changed_keys.intersection({"bg", "background", "fg", "foreground", "font", "wraplength"})
                    and getattr(self, "_rasme_segment_overlay", None) is not None
                    and not getattr(self, "_rasme_segment_resize_pending", False)):
                source = getattr(self, "_rasme_segment_overlay_source", None)
                if source:
                    def refresh_overlay(current=self, source_text=source):
                        try:
                            if current.winfo_exists():
                                _sync_segment_overlay(current, source_text, force=True)
                        except (tk.TclError, AttributeError):
                            pass
                    refresh_overlay._rasme_diagnostics_ignore_storm = True
                    self.after_idle(refresh_overlay)
        except Exception:
            pass
        return result

    configure.__doc__ = original.__doc__
    widget_class.configure = configure
    widget_class.config = configure
    widget_class._rasme_dynamic_text_wrapped = True


def _menu_display_caption(value):
    """Translate/normalize a menu caption without changing command payloads."""
    return _normalize_mixed_rtl_caption(translate_caption(str(value)), normalize_persian_caption_text)


def _wrap_dynamic_menu_labels():
    """Translate labels added to or changed on an existing Tk Menu after Map."""
    menu_class = tk.Menu
    if getattr(menu_class, "_rasme_dynamic_labels_wrapped", False):
        return

    original_add = menu_class.add
    original_entryconfigure = menu_class.entryconfigure

    def add(self, itemType, cnf=None, **kw):
        try:
            if isinstance(cnf, dict) and isinstance(cnf.get("label"), str):
                cnf = dict(cnf)
                cnf["label"] = _menu_display_caption(cnf["label"])
            if isinstance(kw.get("label"), str):
                kw = dict(kw)
                kw["label"] = _menu_display_caption(kw["label"])
        except Exception:
            pass
        return original_add(self, itemType, cnf or {}, **kw)

    def entryconfigure(self, index, cnf=None, **kw):
        try:
            if isinstance(cnf, dict) and isinstance(cnf.get("label"), str):
                cnf = dict(cnf)
                cnf["label"] = _menu_display_caption(cnf["label"])
            if isinstance(kw.get("label"), str):
                kw = dict(kw)
                kw["label"] = _menu_display_caption(kw["label"])
        except Exception:
            pass
        return original_entryconfigure(self, index, cnf, **kw)

    add.__doc__ = getattr(original_add, "__doc__", None)
    entryconfigure.__doc__ = getattr(original_entryconfigure, "__doc__", None)
    menu_class.add = add
    menu_class.entryconfigure = entryconfigure
    menu_class.entryconfig = entryconfigure
    menu_class._rasme_dynamic_labels_wrapped = True


def _wrap_dynamic_treeview_headings():
    """Keep headings translated when a live table changes its columns later."""
    widget_class = ttk.Treeview
    if getattr(widget_class, "_rasme_dynamic_heading_wrapped", False):
        return
    original = widget_class.heading

    def heading(self, column, option=None, **kw):
        try:
            if isinstance(kw.get("text"), str):
                kw = dict(kw)
                kw["text"] = _menu_display_caption(kw["text"])
        except Exception:
            pass
        return original(self, column, option, **kw)

    heading.__doc__ = getattr(original, "__doc__", None)
    widget_class.heading = heading
    widget_class._rasme_dynamic_heading_wrapped = True



_STANDARD_DIALOG_TRANSLATION_INSTALLED = False

def install_standard_dialog_translation():
    """Translate application-owned file/color dialog captions only.

    File paths, selected filenames, extensions, and business data are not
    translated. Native Windows button text remains controlled by Windows.
    """
    global _STANDARD_DIALOG_TRANSLATION_INSTALLED
    if _STANDARD_DIALOG_TRANSLATION_INSTALLED:
        return
    for name in ("askopenfilename", "askopenfilenames", "asksaveasfilename", "askdirectory"):
        original = getattr(filedialog, name, None)
        if not callable(original) or getattr(original, "_rasme_language_style_wrapper", False):
            continue
        def make_file_wrapper(func):
            def wrapped(*args, **kwargs):
                kwargs = dict(kwargs)
                if kwargs.get("title"):
                    kwargs["title"] = translate_caption(kwargs["title"])
                filetypes = kwargs.get("filetypes")
                if filetypes:
                    translated_types = []
                    for entry in filetypes:
                        if isinstance(entry, (tuple, list)) and entry:
                            translated_types.append((translate_caption(entry[0]),) + tuple(entry[1:]))
                        else:
                            translated_types.append(entry)
                    kwargs["filetypes"] = tuple(translated_types)
                return func(*args, **kwargs)
            wrapped._rasme_language_style_wrapper = True
            return wrapped
        setattr(filedialog, name, make_file_wrapper(original))

    original_color = getattr(colorchooser, "askcolor", None)
    if callable(original_color) and not getattr(original_color, "_rasme_language_style_wrapper", False):
        def askcolor_wrapped(*args, **kwargs):
            kwargs = dict(kwargs)
            if kwargs.get("title"):
                kwargs["title"] = translate_caption(kwargs["title"])
            return original_color(*args, **kwargs)
        askcolor_wrapped._rasme_language_style_wrapper = True
        colorchooser.askcolor = askcolor_wrapped

    canvas_class = tk.Canvas
    static_canvas_captions = frozenset((
        "اطلاعات فروش برای نمایش موجود نیست",
        "بدون داده",
        "Persian text preview is unavailable. Check Pillow RAQM and Vazirmatn font installation.",
    ))
    if not getattr(canvas_class, "_rasme_language_caption_wrapped", False):
        original_create_text = canvas_class.create_text
        def create_text(self, *args, **kwargs):
            source = kwargs.get("text")
            item_id = original_create_text(self, *args, **kwargs)
            # Exact allow-list only: chart numbers/dates and user data remain untouched.
            if isinstance(source, str) and source in static_canvas_captions and translate_caption(source) != source:
                try:
                    captions = list(getattr(self, "_rasme_static_caption_items", ()))
                    captions.append((item_id, source))
                    self._rasme_static_caption_items = captions
                    self.itemconfigure(item_id, text=translate_caption(source))
                except (tk.TclError, AttributeError):
                    pass
            return item_id
        canvas_class.create_text = create_text
        canvas_class._rasme_language_caption_wrapped = True

    _STANDARD_DIALOG_TRANSLATION_INSTALLED = True

def install_dynamic_text_normalizer():
    for module, names in _DYNAMIC_TEXT_CLASSES:
        for name in names:
            widget_class = getattr(module, name, None)
            if widget_class is not None:
                _wrap_dynamic_text_configure(widget_class)
    _wrap_dynamic_menu_labels()
    _wrap_dynamic_treeview_headings()


def _walk_rtl_widget_tree(widget):
    """Internal non-reentrant traversal; child recursion stays inside this frame."""
    try:
        if not widget.winfo_exists():
            return
    except (tk.TclError, AttributeError):
        return
    _normalize_container_geometry(widget)
    _normalize_one_widget(widget)
    try:
        children = widget.winfo_children()
    except (tk.TclError, AttributeError):
        children = ()
    for child in children:
        _walk_rtl_widget_tree(child)


def apply_rtl_widget_tree(widget):
    """Apply RTL safely; nested idle callbacks must not restart the tree walk.

    Tk's update_idletasks() can synchronously run callbacks scheduled with
    after_idle. Geometry reflection uses it to measure widgets, and a callback
    may call this function again before the first traversal has returned. A
    per-interpreter guard prevents that recursion without skipping descendants
    in the original traversal.
    """
    try:
        root_getter = getattr(widget, "_root", None)
        root = root_getter() if callable(root_getter) else widget
        walk_key = id(root)
    except Exception:
        walk_key = id(widget)
    if walk_key in _RTL_TREE_WALK_ACTIVE:
        return
    _RTL_TREE_WALK_ACTIVE.add(walk_key)
    try:
        _walk_rtl_widget_tree(widget)
    finally:
        _RTL_TREE_WALK_ACTIVE.discard(walk_key)


def _rtl_interpreter_root(widget):
    """Return Tk's shared application root for Tk/Toplevel callers."""
    try:
        getter = getattr(widget, "_root", None)
        return getter() if callable(getter) else widget
    except Exception:
        return widget


def _resolve_rtl_event_widget(root, event):
    """Resolve Tcl widget paths to live Tk objects without trusting event.widget."""
    target = getattr(event, "widget", None)
    if isinstance(target, str):
        try:
            target = root.nametowidget(target)
        except (KeyError, tk.TclError, AttributeError):
            return None
    if target is None or not callable(getattr(target, "winfo_exists", None)):
        return None
    try:
        return target if target.winfo_exists() else None
    except (tk.TclError, AttributeError, TypeError):
        return None


def install_global_rtl_layout(root):
    """Install one interpreter-wide RTL handler without mapping callback storms.

    Tk emits one Map event for every mapped child. Walking the full parent and
    child trees twice from each event creates an O(n²) idle queue on dense forms.
    The first traversal handles existing widgets; future Map events normalize
    only their own widget, with one pending callback per widget.
    """
    interpreter_root = _rtl_interpreter_root(root)
    if getattr(interpreter_root, "_rasme_rtl_layout_installed", False):
        apply_rtl_widget_tree(root)
        return root

    install_dynamic_text_normalizer()
    for pattern, value in _RTL_OPTIONS:
        try:
            interpreter_root.option_add(pattern, value)
        except tk.TclError:
            pass

    try:
        style = ttk.Style(interpreter_root)
        # These are defaults only; explicit per-widget center alignment wins.
        style.configure("TLabel", anchor="e")
        style.configure("TCheckbutton", anchor="e")
        style.configure("TRadiobutton", anchor="e")
        style.configure("Treeview.Heading", anchor="e")
    except tk.TclError:
        pass

    def on_widget_mapped(event):
        target = _resolve_rtl_event_widget(interpreter_root, event)
        # Directional overlay children are already rendered in their own
        # direction and must not enter the global Map normalization queue.
        if (target is None or getattr(target, "_rasme_rtl_text_locked", False)
                or getattr(target, "_rasme_rtl_map_pending", False)):
            return None
        try:
            target._rasme_rtl_map_pending = True
        except Exception:
            return None

        def normalize_mapped_widget(current=target):
            try:
                current._rasme_rtl_map_pending = False
                if current.winfo_exists():
                    _normalize_one_widget(current)
            except (tk.TclError, AttributeError, TypeError):
                try:
                    current._rasme_rtl_map_pending = False
                except Exception:
                    pass
            return None

        normalize_mapped_widget._rasme_diagnostics_ignore_storm = True
        try:
            interpreter_root.after_idle(normalize_mapped_widget)
        except tk.TclError:
            try:
                target._rasme_rtl_map_pending = False
            except Exception:
                pass
        return None

    on_widget_mapped._rasme_diagnostics_ignore_storm = True
    try:
        interpreter_root.bind_all("<Map>", on_widget_mapped, add="+")
    except tk.TclError:
        pass
    interpreter_root._rasme_rtl_layout_installed = True
    apply_rtl_widget_tree(root)
    return root
