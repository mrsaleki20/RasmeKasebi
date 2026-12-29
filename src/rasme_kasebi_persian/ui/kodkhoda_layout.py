"""Reusable classic Persian form/report layout inspired by the approved reference.

The page title is always centered between the two logos. The company mark is
on the visual left and the product mark is on the visual right. Components
use a restrained Windows desktop form language: thin blue borders, pale-blue
section headings, right-aligned Persian labels/inputs, grid tables and clear
bottom actions.
"""
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.caption_punctuation import (
    normalize_persian_caption_text, normalize_persian_field_caption_text, split_trailing_parenthetical,
)
from rasme_shared_core.persian_text import (
    to_persian_digits, rtl_plain_paren_text, rtl_table_cell_text,
    normalize_number_unit_order, rtl_isolated_text_run,
)
from rasme_kasebi_persian.ui.brand_assets import (
    get_brand_asset_paths, PRODUCT_LOGO_SIDE, COMPANY_LOGO_SIDE,
    PRODUCT_LOGO_GRID_COLUMN, COMPANY_LOGO_GRID_COLUMN, HEADER_TITLE_GRID_COLUMN,
)


PALETTES = {
    "آبی سرمه‌ای و فیروزه‌ای": {
        # Deep navy surfaces and saturated turquoise accents intentionally
        # distinguish this theme from the bright sky-blue/white palette.
        "background": "#E7EEF5", "surface": "#F6F9FC", "navy": "#102B40",
        "navy_2": "#1A405A", "accent": "#0C9D96", "accent_soft": "#D2EFEB",
        "border": "#587F9D", "grid": "#86A4B9", "row_alt": "#EAF1F6",
        "text": "#172B3A", "muted": "#536C7F", "input": "#FFFFFF",
        "button": "#DCE8F0", "button_text": "#102B40", "danger": "#B42332", "success": "#287C58",
    },
    "آبی آسمانی و سفید": {
        # Light, airy, bright-blue palette with white paper-like surfaces.
        "background": "#F0F8FE", "surface": "#FFFFFF", "navy": "#17679D",
        "navy_2": "#2B86BD", "accent": "#55B8E8", "accent_soft": "#E1F3FC",
        "border": "#9BCBE7", "grid": "#B7D8EB", "row_alt": "#F1F9FE",
        "text": "#183447", "muted": "#68869A", "input": "#FFFFFF",
        "button": "#EAF7FD", "button_text": "#17679D", "danger": "#B42332", "success": "#287C58",
    },
    "ذغالی و طلایی": {
        "background": "#F2F2F0", "surface": "#FFFFFF", "navy": "#292D32",
        "navy_2": "#3B4148", "accent": "#D8B64C", "accent_soft": "#F6F0D9",
        "border": "#A99A68", "grid": "#C6B98C", "row_alt": "#FBF7E8",
        "text": "#262B30", "muted": "#747A80", "input": "#FFFFFF", "button": "#F5F1E3",
        "button_text": "#292D32", "danger": "#B42332", "success": "#287C58",
    },
}

PRODUCT_LOGO_FILES = {
    "آبی سرمه‌ای و فیروزه‌ای": "rasme_kasebi_logo_header_navy_teal.png",
    "آبی آسمانی و سفید": "rasme_kasebi_logo_header_sky_blue.png",
    "ذغالی و طلایی": "rasme_kasebi_logo_header_charcoal_gold.png",
}


def theme_colors(theme_name=None):
    return dict(PALETTES.get(theme_name or "", PALETTES["ذغالی و طلایی"]))


def _resolve_widget_theme_name(widget, theme_name=None):
    """Use an explicit theme or inherit the active theme from the Tk root."""
    if theme_name in PALETTES:
        return theme_name
    current = widget
    visited = set()
    while current is not None and id(current) not in visited:
        visited.add(id(current))
        inherited = getattr(current, "_rasme_theme_name", None)
        if inherited in PALETTES:
            return inherited
        context = getattr(current, "_rasme_financial_context", None)
        if isinstance(context, dict) and context.get("theme_name") in PALETTES:
            return context["theme_name"]
        current = getattr(current, "master", None)
    try:
        top = widget.winfo_toplevel()
        inherited = getattr(top, "_rasme_theme_name", None)
        if inherited in PALETTES:
            return inherited
        context = getattr(top, "_rasme_financial_context", None)
        if isinstance(context, dict) and context.get("theme_name") in PALETTES:
            return context["theme_name"]
    except (tk.TclError, AttributeError):
        pass
    return "ذغالی و طلایی"


def button_contrast_foreground(background, dark="#292D32", light="#FFFFFF"):
    """Choose readable text for an existing theme color without changing its shape."""
    try:
        raw = str(background).strip()
        if len(raw) != 7 or not raw.startswith("#"):
            return light
        rgb = [int(raw[i:i + 2], 16) for i in (1, 3, 5)]
        brightness = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
        return dark if brightness >= 145 else light
    except (TypeError, ValueError):
        return light


def kodkhoda_button_tokens(theme_name=None, variant="secondary"):
    """Theme color tokens for classic Tk buttons; no custom geometry or framing."""
    colors = theme_colors(theme_name)
    variant = str(variant or "secondary").strip().lower()
    aliases = {"main": "primary", "default": "primary", "primary-action": "primary",
               "plain": "secondary", "normal": "secondary", "secondary-action": "secondary"}
    variant = aliases.get(variant, variant)
    navy = colors.get("navy", colors.get("text", "#303B38"))
    navy_2 = colors.get("navy_2", navy)
    accent = colors.get("accent", colors.get("border", "#A99A68"))
    accent_soft = colors.get("accent_soft", colors.get("surface", "#FFFFFF"))
    surface = colors.get("surface", colors.get("button", "#FFFFFF"))
    button = colors.get("button", surface)
    text = colors.get("text", navy)
    muted = colors.get("muted", "#747A80")
    danger = colors.get("danger", "#B42332")
    success = colors.get("success", "#287C58")

    if variant in ("primary", "accent-solid"):
        background = accent
        foreground = button_contrast_foreground(background, dark=navy)
        active_background, active_foreground = navy_2, "#FFFFFF"
        hover_background, hover_foreground = accent_soft, navy
    elif variant == "navigation":
        background, foreground = navy_2, "#FFFFFF"
        active_background = accent
        active_foreground = button_contrast_foreground(accent, dark=navy)
        hover_background, hover_foreground = accent, active_foreground
    elif variant == "accent":
        background, foreground = accent_soft, navy
        active_background = accent
        active_foreground = button_contrast_foreground(accent, dark=navy)
        hover_background, hover_foreground = accent_soft, navy
    elif variant == "danger":
        background, foreground = danger, "#FFFFFF"
        active_background, active_foreground = "#8F1D2A", "#FFFFFF"
        hover_background, hover_foreground = "#A52230", "#FFFFFF"
    elif variant == "success":
        background, foreground = success, "#FFFFFF"
        active_background, active_foreground = "#1F6244", "#FFFFFF"
        hover_background, hover_foreground = "#236E4D", "#FFFFFF"
    elif variant == "neutral":
        background, foreground = button, muted
        active_background, active_foreground = accent_soft, navy
        hover_background, hover_foreground = accent_soft, navy
    else:
        variant = "secondary"
        background, foreground = button, colors.get("button_text", text)
        active_background, active_foreground = navy_2, "#FFFFFF"
        hover_background, hover_foreground = accent_soft, navy

    return {
        "variant": variant, "background": background, "foreground": foreground,
        "active_background": active_background, "active_foreground": active_foreground,
        "hover_background": hover_background, "hover_foreground": hover_foreground,
        "disabled_background": colors.get("button", surface),
        "disabled_foreground": muted, "border": colors.get("border", accent),
    }


def apply_kodkhoda_button_theme(button, theme_name=None, variant=None):
    """Recolor an existing classic Button/legacy caption Frame; preserve geometry."""
    selected_variant = variant or getattr(button, "_kodkhoda_button_variant", "secondary")
    selected_theme = _resolve_widget_theme_name(
        button, theme_name or getattr(button, "_kodkhoda_button_theme", None)
    )
    tokens = kodkhoda_button_tokens(selected_theme, selected_variant)
    button._kodkhoda_button_variant = tokens["variant"]
    button._kodkhoda_button_theme = selected_theme
    button._kodkhoda_button_tokens = tokens
    try:
        if isinstance(button, tk.Button):
            button.configure(
                bg=tokens["background"], fg=tokens["foreground"],
                activebackground=tokens["active_background"],
                activeforeground=tokens["active_foreground"],
                disabledforeground=tokens["disabled_foreground"],
            )
        else:
            button.configure(bg=tokens["background"], highlightbackground=tokens["border"],
                             highlightcolor=tokens["border"])
            caption = getattr(button, "caption", None)
            if caption is not None:
                for part in (caption, getattr(caption, "label_widget", None),
                             getattr(caption, "parenthetical_widget", None),
                             getattr(caption, "open_parenthesis_widget", None),
                             getattr(caption, "close_parenthesis_widget", None)):
                    if part is not None:
                        try:
                            part.configure(bg=tokens["background"])
                            if part is not caption:
                                part.configure(fg=tokens["foreground"])
                        except tk.TclError:
                            pass
    except tk.TclError:
        pass
    return button



def _widget_is_descendant(widget, ancestor):
    current = widget
    while current is not None:
        if current is ancestor:
            return True
        current = getattr(current, "master", None)
    return False


def _scroll_view_can_move(widget, axis, direction):
    """Return whether a scrollable widget can move in the requested direction."""
    try:
        view = getattr(widget, "{}view".format(axis))()
        if not view or len(view) < 2:
            return False
        first, last = float(view[0]), float(view[1])
        if direction < 0:
            return first > 0.0001
        return last < 0.9999
    except (tk.TclError, AttributeError, TypeError, ValueError):
        return False


def _scroll_widget_by_wheel(widget, axis, direction, steps=1):
    try:
        method = getattr(widget, "{}view_scroll".format(axis))
        method(int(direction * max(1, min(int(steps), 5))), "units")
        return True
    except (tk.TclError, AttributeError, TypeError):
        return False


def _tk_interpreter_root(widget):
    try:
        getter = getattr(widget, "_root", None)
        return getter() if callable(getter) else widget
    except Exception:
        return widget


def _event_targets_widget(event, widget):
    """Compare Tk events safely when event.widget is a Tcl path string."""
    if event is None:
        return True
    target = getattr(event, "widget", None)
    if target is widget:
        return True
    try:
        return isinstance(target, str) and target == str(widget)
    except Exception:
        return False


def _remove_bind_all_callback(root, sequence, funcid):
    """Remove one bind-all script using APIs available in Python 3.8 Tkinter.

    ``Misc._unbind`` is absent in some supported Tkinter versions. Removing
    only the matching Tcl script avoids erasing handlers registered by modules.
    """
    if not funcid:
        return
    try:
        script = str(root.tk.call("bind", "all", sequence) or "")
        remaining = "\n".join(line for line in script.splitlines() if funcid not in line)
        if remaining != script:
            root.tk.call("bind", "all", sequence, remaining)
    except (tk.TclError, AttributeError, TypeError):
        pass
    try:
        root.deletecommand(funcid)
    except (tk.TclError, AttributeError):
        pass


def install_global_mousewheel_scrolling(root):
    """Install one application-wide, pointer-aware mouse-wheel dispatcher.

    Every scrollable control is supported automatically when the pointer is
    over it or one of its child widgets. Explicit registrations created by
    ``bind_mousewheel_scrolling`` also associate sibling scrollbars with their
    target and resolve nested scroll regions from the most specific scope.
    """
    root = _tk_interpreter_root(root)
    if getattr(root, "_rasme_wheel_dispatcher_installed", False):
        return root._rasme_wheel_dispatcher_cleanup

    root._rasme_wheel_routes = []
    binding_ids = []
    scrollable_classes = {"Canvas", "Treeview", "Text", "Listbox"}
    wheel_sequences = (
        "<MouseWheel>", "<Button-4>", "<Button-5>",
        "<Shift-MouseWheel>", "<Shift-Button-4>", "<Shift-Button-5>",
    )

    def _axis_for_event(event):
        sequence = getattr(event, "type", None)
        state = int(getattr(event, "state", 0) or 0)
        # ShiftMask is bit 0x0001 on Tk/X11 and Windows Tk builds.
        shifted = bool(state & 0x0001)
        if shifted:
            return "x"
        return "y"

    def _direction_and_steps(event):
        number = getattr(event, "num", None)
        if number == 4:
            return -1, 1
        if number == 5:
            return 1, 1
        delta = int(getattr(event, "delta", 0) or 0)
        if not delta:
            return 0, 0
        steps = int(abs(delta) / 120)
        if steps < 1:
            steps = 1
        return (-1 if delta > 0 else 1), min(steps, 5)

    def _ancestor_distance(widget, ancestor):
        distance = 0
        current = widget
        while current is not None:
            if current is ancestor:
                return distance
            current = getattr(current, "master", None)
            distance += 1
        return None

    def _registered_candidates(event_widget, axis):
        candidates = []
        for route in list(getattr(root, "_rasme_wheel_routes", ())):
            scroll_widget = route.get("scroll_widget")
            scope = route.get("scope_widget")
            if route.get("axis") != axis or scroll_widget is None or scope is None:
                continue
            try:
                if not scroll_widget.winfo_exists() or not scope.winfo_exists():
                    continue
                scope_distance = _ancestor_distance(event_widget, scope)
                if scope_distance is None:
                    continue
                target_distance = _ancestor_distance(event_widget, scroll_widget)
                # If the target is an ancestor, its actual nesting depth decides
                # priority. For a sibling scrollbar, use the scope depth plus a
                # small offset so it wins over an outer form but not over a
                # closer nested scrollable control.
                score = (float(target_distance) if target_distance is not None
                         else float(scope_distance) + 0.5)
                candidates.append((score, scroll_widget))
            except tk.TclError:
                continue
        return candidates

    def _automatic_candidates(event_widget, axis):
        candidates = []
        current = event_widget
        distance = 0
        while current is not None:
            try:
                if (current.winfo_exists()
                        and current.winfo_class() in scrollable_classes
                        and hasattr(current, "{}view_scroll".format(axis))
                        and hasattr(current, "{}view".format(axis))):
                    candidates.append((float(distance), current))
            except (tk.TclError, AttributeError):
                pass
            current = getattr(current, "master", None)
            distance += 1
        return candidates

    def _wheel_candidates(event_widget, axis):
        scored = _registered_candidates(event_widget, axis)
        scored.extend(_automatic_candidates(event_widget, axis))
        # Keep each target once, retaining its most-specific route score.
        best = {}
        for score, widget in scored:
            best[widget] = min(score, best.get(widget, score))
        return [widget for widget, _score in sorted(
            best.items(), key=lambda item: item[1]
        )]

    def on_wheel(event):
        event_widget = getattr(event, "widget", None)
        if isinstance(event_widget, str):
            # Some classic Tk/Windows callback paths expose event.widget as a
            # Tcl path instead of a Python widget instance. Resolve it before
            # calling winfo_class or walking the widget hierarchy.
            try:
                event_widget = root.nametowidget(event_widget)
            except (KeyError, tk.TclError, AttributeError):
                return None
        if event_widget is None or not callable(getattr(event_widget, "winfo_class", None)):
            return None
        # Controls whose wheel has its own meaning must keep that behavior.
        try:
            widget_class = event_widget.winfo_class()
        except (tk.TclError, AttributeError, TypeError):
            return None
        if widget_class in {"TCombobox", "TSpinbox", "Spinbox", "Scale", "Scrollbar"}:
            # A scrollbar still works through an explicit sibling association.
            if widget_class == "Scrollbar":
                pass
            else:
                return None

        direction, steps = _direction_and_steps(event)
        if not direction:
            return None
        axis = _axis_for_event(event)
        candidates = _wheel_candidates(event_widget, axis)
        # For Shift-wheel over a vertical-only scroller, preserve a useful
        # fallback to vertical movement rather than silently swallowing input.
        if axis == "x" and not candidates:
            candidates = _wheel_candidates(event_widget, "y")
            axis = "y"
        for candidate in candidates:
            if _scroll_view_can_move(candidate, axis, direction):
                if _scroll_widget_by_wheel(candidate, axis, direction, steps):
                    return "break"
        return None

    for sequence in wheel_sequences:
        try:
            binding_ids.append((sequence, root.bind_all(sequence, on_wheel, add="+")))
        except tk.TclError:
            pass

    def cleanup(event=None):
        # This handler is bound to the real Tk interpreter root, not to every
        # Toplevel. Child dialogs therefore cannot tear down the shared wheel
        # bindings while the main application is still running.
        if event is not None and not _event_targets_widget(event, root):
            return
        for sequence, funcid in list(binding_ids):
            _remove_bind_all_callback(root, sequence, funcid)
        binding_ids[:] = []
        try:
            root._rasme_wheel_routes[:] = []
            root._rasme_wheel_dispatcher_installed = False
        except Exception:
            pass

    root._rasme_wheel_dispatcher_installed = True
    root._rasme_wheel_dispatcher_cleanup = cleanup
    root.bind("<Destroy>", cleanup, add="+")
    return cleanup


def bind_mousewheel_scrolling(scroll_widget, scope_widget=None, axis="y"):
    """Register a scroll target and make wheel scrolling work within its scope.

    A single dispatcher is shared by the entire application. The registration
    primarily links sibling scrollbars to their Canvas/Treeview and gives
    nested scroll areas an unambiguous priority. Other Canvas, Treeview, Text
    and Listbox controls are discovered automatically, so new forms do not
    need a one-off wheel binding to be usable with the mouse.
    """
    if axis not in ("x", "y"):
        raise ValueError("axis must be 'x' or 'y'")
    scope = scope_widget or scroll_widget
    # A Toplevel shares the same Tcl interpreter as the main Tk root. Keep one
    # dispatcher there; per-dialog dispatchers used to accumulate bind_all
    # scripts and block for seconds during Toplevel destruction.
    root = _tk_interpreter_root(scope)
    install_global_mousewheel_scrolling(root)
    route = {"scroll_widget": scroll_widget, "scope_widget": scope, "axis": axis}
    root._rasme_wheel_routes.append(route)

    def cleanup(event=None):
        if event is not None and not _event_targets_widget(event, scope):
            return
        try:
            routes = root._rasme_wheel_routes
            if route in routes:
                routes.remove(route)
        except (AttributeError, tk.TclError):
            pass

    scope.bind("<Destroy>", cleanup, add="+")
    return cleanup


def configure_rtl_combobox(combo, font_family="Vazirmatn", font_size=9,
                           theme_name="ذغالی و طلایی", colors=None):
    """Right-align both the ttk.Combobox field and its actual popup Listbox.

    ``ttk.Combobox(justify='right')`` affects only the closed field. Tk 8.6
    creates a separate classic Listbox for the opened choices; configure that
    widget explicitly through Tk's supported ttk::combobox::PopdownWindow
    helper so the visible options are right-aligned on Windows and Linux too.
    """
    palette = colors or theme_colors(theme_name)
    combo.configure(justify="right", font=(font_family, font_size))

    # Also set option-database defaults for popdowns created later by Tk.
    try:
        root = combo.winfo_toplevel()
        root.option_add("*TCombobox*Listbox.justify", "right")
        root.option_add("*TCombobox*Listbox.font", (font_family, font_size))
        root.option_add("*TCombobox*Listbox.background", palette["surface"])
        root.option_add("*TCombobox*Listbox.foreground", palette["text"])
        root.option_add("*TCombobox*Listbox.selectBackground", palette["accent"])
        root.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")
    except tk.TclError:
        pass

    def apply_popup_style():
        try:
            # This creates the hidden popdown if it has not been created yet.
            popdown = str(combo.tk.call("ttk::combobox::PopdownWindow", str(combo)))
            listbox = popdown + ".f.l"
            combo.tk.call(
                listbox, "configure",
                "-justify", "right",
                "-font", (font_family, font_size),
                "-background", palette["surface"],
                "-foreground", palette["text"],
                "-selectbackground", palette["accent"],
                "-selectforeground", "#FFFFFF",
                "-activestyle", "none",
                "-borderwidth", 1,
                "-highlightthickness", 1,
                "-highlightbackground", palette["border"],
                "-highlightcolor", palette["accent"],
            )
            return listbox
        except (tk.TclError, RuntimeError):
            return None

    # Apply immediately and again after mapping; some Windows Tk builds create
    # or refresh the native popdown at the first map/post operation.
    apply_popup_style()
    combo.bind("<Map>", lambda _event: combo.after_idle(apply_popup_style), add="+")
    combo.bind("<Button-1>", lambda _event: combo.after_idle(apply_popup_style), add="+")
    combo.bind("<Alt-Down>", lambda _event: combo.after_idle(apply_popup_style), add="+")
    return apply_popup_style


def build_kodkhoda_header(parent, title, font_family="Vazirmatn",
                          theme_name="ذغالی و طلایی", height=None):
    """Build a logo-left / centered-title / product-logo-right header."""
    colors = theme_colors(theme_name)
    height = int(height or UI_METRICS["form_header_height"])
    paths = get_brand_asset_paths(theme_name)
    header = tk.Frame(parent, bg=colors["surface"], height=height,
                      highlightbackground=colors["border"], highlightthickness=1)
    header.pack(fill="x", padx=6, pady=(4, 2))
    header.pack_propagate(False)
    header.grid_rowconfigure(0, weight=1)
    header.grid_columnconfigure(0, weight=1, uniform="kodkhoda_header_side")
    header.grid_columnconfigure(1, weight=3)
    header.grid_columnconfigure(2, weight=1, uniform="kodkhoda_header_side")

    company_source = tk.PhotoImage(master=parent, file=str(paths["company_header_theme"]))
    product_path = paths["rasme_header_theme"]
    product_source = tk.PhotoImage(master=parent, file=str(product_path))
    # Form/report titles use compact marks so the logos never crowd or overlap
    # the heading, body, or footer. Source artwork remains unchanged on disk.
    company_photo = company_source.subsample(2, 2)
    product_photo = product_source.subsample(2, 2)
    company_label = tk.Label(header, image=company_photo, bg=colors["surface"], bd=0)
    company_label.grid(row=0, column=0, sticky="w", padx=(6, 4), pady=2)
    title_label = tk.Label(
        header, text=title, font=(font_family, UI_METRICS["form_title_font"], "bold"),
        bg=colors["surface"], fg=colors["navy"], anchor="center", justify="center",
    )
    title_label.grid(row=0, column=1, sticky="nsew", padx=6, pady=2)
    product_label = tk.Label(header, image=product_photo, bg=colors["surface"], bd=0)
    product_label.grid(row=0, column=2, sticky="e", padx=(4, 6), pady=2)

    # Preserve references for Tk's image lifetime and expose layout controls
    # for tests and future theme changes.
    header._kodkhoda_images = (company_source, product_source, company_photo, product_photo)
    header.company_logo_label = company_label
    header.title_label = title_label
    header.product_logo_label = product_label
    header.palette = colors
    header.company_logo_path = paths["company_header_theme"]
    header.product_logo_path = product_path
    header.logo_company_side = COMPANY_LOGO_SIDE
    header.logo_product_side = PRODUCT_LOGO_SIDE
    tk.Frame(parent, bg=colors["accent"], height=2).pack(fill="x", padx=8, pady=(0, 3))
    return header


def build_kodkhoda_section(parent, title, font_family="Vazirmatn",
                            theme_name="ذغالی و طلایی", padx=None, pady=None):
    """Classic thin-border group with a pale blue caption strip."""
    colors = theme_colors(theme_name)
    padx = UI_METRICS["section_outer_padx"] if padx is None else padx
    pady = UI_METRICS["section_outer_pady"] if pady is None else pady
    shell = tk.Frame(parent, bg=colors["surface"],
                     highlightbackground=colors["border"], highlightthickness=1)
    shell.pack(fill="x", padx=padx, pady=pady)
    caption = tk.Frame(shell, bg=colors["accent_soft"], height=UI_METRICS["section_caption_height"])
    caption.pack(fill="x", padx=1, pady=1)
    caption.pack_propagate(False)
    # Section titles use the same composite RTL caption renderer as field
    # labels. This keeps parentheses and the colon in physical reading order
    # on older Tk/Windows builds, not merely in the underlying Python string.
    caption_label = build_rtl_field_caption(
        caption, title, font_family, 8, colors["accent_soft"], colors["navy"],
        bold=True, remove_colon=False,
    )
    caption_label.pack(fill="both", padx=7, pady=1)
    content = tk.Frame(shell, bg=colors["surface"])
    content.pack(fill="both", expand=True, padx=UI_METRICS["section_content_padx"], pady=UI_METRICS["section_content_pady"])
    shell.caption_label = caption_label
    shell.content = content
    shell.palette = colors
    return shell


class RtlFieldCaption(tk.Frame):
    """Persian field caption with separately positioned logical parentheses.

    A trailing parenthetical note is rendered as three adjacent cells. The
    physical layout follows Persian reading order: title, opening parenthesis,
    note, closing parenthesis, and optional colon. The glyphs are kept in their
    standard source form and are not manually mirrored.
    Field labels omit decorative colons; the colon widget remains hidden for compatibility.
    """

    def __init__(self, parent, text, font_family="Vazirmatn", font_size=8,
                 bg=None, fg=None, bold=True, ensure_colon=None,
                 textvariable=None, wraplength=0, remove_colon=True, **kwargs):
        super(RtlFieldCaption, self).__init__(parent, bg=bg, **kwargs)
        self._remove_colon = bool(remove_colon)
        self._font_family = font_family
        self._font_size = font_size
        self._fg = fg
        self._bg = bg
        self._bold = bold
        if self._remove_colon:
            self._ensure_colon = False
        elif ensure_colon is None:
            initial_caption = str(text or "").strip()
            self._ensure_colon = True if (
                initial_caption.endswith((":", "："))
                or ("(" in initial_caption and ")" in initial_caption)
            ) else None
        else:
            self._ensure_colon = bool(ensure_colon)
        self._caption_textvariable = None
        self._caption_trace_id = None
        font = (font_family, font_size, "bold") if bold else (font_family, font_size)
        try:
            # Match the visual gap to one real space in the active caption font.
            # This is important on older Windows/Tk builds where punctuation
            # glyphs are neutral and a multi-widget RTL caption needs deliberate
            # physical spacing instead of relying on bidirectional shaping.
            self._caption_space_px = max(2, int(tkfont.Font(master=self, font=font).measure(" ")))
        except (tk.TclError, TypeError, ValueError):
            self._caption_space_px = 3
        # Tk Label defaults to one pixel of internal horizontal padding on
        # each side. With five separate RTL punctuation cells, those defaults
        # create visible gaps even where the Persian caption convention calls
        # for adjacency (especially between the closing parenthesis and colon).
        # Remove all implicit padding; the grid padx below is the sole source
        # of the two intentional single-space gaps in «عنوان (توضیح ):».
        common = {
            "bg": bg, "fg": fg, "font": font, "anchor": "e", "justify": "right",
            "padx": 0, "pady": 0,
        }
        if wraplength:
            common["wraplength"] = int(wraplength)

        # Grid columns run left-to-right. For Persian reading order, the title
        # occupies the rightmost cell and punctuation progresses leftward.
        self.label_widget = tk.Label(self, **common)
        # Keep the whole caption as one compact group at the right edge. A
        # weighted title column would stretch across a full-width section bar
        # and separate the title from its parenthetical punctuation.
        self.grid_anchor("e")
        # Keep the canonical logical caption sequence while rendering its
        # isolated punctuation cells with the verified visual RTL glyphs.
        self.open_parenthesis_widget = tk.Label(
            self, text=")", bg=bg, fg=fg, font=font, anchor="center", justify="center",
            padx=0, pady=0,
        )
        self.parenthetical_widget = tk.Label(
            self, bg=bg, fg=fg, font=font, anchor="e", justify="right",
            padx=0, pady=0,
        )
        # The far-side punctuation cell uses the mirrored visual ``(`` glyph.
        self.close_parenthesis_widget = tk.Label(
            self, text="(", bg=bg, fg=fg, font=font, anchor="center", justify="center",
            padx=0, pady=0,
        )
        self.colon_widget = tk.Label(
            self, text=":", bg=bg, fg=fg, font=font, anchor="center", justify="center",
            padx=0, pady=0,
        )

        # Required physical spacing for the Persian convention «عنوان (توضیح):».
        # From right to left: title, visual opening glyph, note, visual
        # closing glyph, then colon; the source caption remains logically paired.
        self.label_widget.grid(row=0, column=4, sticky="e", padx=0)
        self.open_parenthesis_widget.grid(
            row=0, column=3, sticky="e", padx=(0, self._caption_space_px)
        )
        self.parenthetical_widget.grid(row=0, column=2, sticky="e", padx=0)
        self.close_parenthesis_widget.grid(
            row=0, column=1, sticky="e", padx=(0, self._caption_space_px)
        )
        self.set_text(text)
        if textvariable is not None:
            self.bind_textvariable(textvariable)
        self.bind("<Destroy>", self._remove_caption_trace, add="+")

    def configure(self, cnf=None, **kwargs):
        """Behave like a Label for the common ``configure(text=...)`` call."""
        sentinel = object()
        caption_text = kwargs.pop("text", sentinel)
        caption_variable = kwargs.pop("textvariable", sentinel)
        if caption_text is not sentinel:
            self.set_text(caption_text)
        if caption_variable is not sentinel:
            self.bind_textvariable(caption_variable)
        if cnf is None and not kwargs:
            return super(RtlFieldCaption, self).configure()
        return super(RtlFieldCaption, self).configure(cnf, **kwargs)

    config = configure

    def cget(self, key):
        if key == "text":
            return getattr(self, "_display_text", getattr(self, "label_text", ""))
        if key == "textvariable":
            return self._caption_textvariable
        return super(RtlFieldCaption, self).cget(key)

    def bind_textvariable(self, variable):
        """Follow a Tk variable while keeping punctuation in separate RTL cells."""
        self._remove_caption_trace()
        self._caption_textvariable = variable
        self.set_text(variable.get())
        try:
            self._caption_trace_id = variable.trace_add(
                "write", lambda *_args, current=variable: self.set_text(current.get())
            )
        except (tk.TclError, AttributeError, TypeError):
            self._caption_trace_id = None
        return self

    def _remove_caption_trace(self, _event=None):
        variable = getattr(self, "_caption_textvariable", None)
        trace_id = getattr(self, "_caption_trace_id", None)
        if variable is not None and trace_id:
            try:
                variable.trace_remove("write", trace_id)
            except (tk.TclError, AttributeError, TypeError):
                pass
        self._caption_trace_id = None

    def set_text(self, value):
        # Field labels omit decorative colons. Section captions may still keep
        # authored punctuation. In both cases the paired-parenthesis parser
        # keeps the two glyphs in separate physical RTL cells, matching 0.15.49.
        text = (normalize_persian_field_caption_text(value) if self._remove_colon
                else normalize_persian_caption_text(value))
        required_marker = ""
        if text.endswith(" *"):
            text = text[:-2].rstrip()
            required_marker = " *"

        has_colon = False
        if not self._remove_colon:
            has_colon = text.endswith((":", "："))
            if has_colon:
                text = text[:-1].rstrip()
            elif (self._ensure_colon is True or
                  (self._ensure_colon is None and "(" in text and ")" in text)) and text:
                has_colon = True

        title, suffix = split_trailing_parenthetical(text)
        # Keep the required-field marker with the title cell, not after the
        # closing parenthesis. This preserves the physical RTL order.
        self.label_widget.configure(text=title + required_marker)
        if suffix is not None:
            self.open_parenthesis_widget.grid(
                row=0, column=3, sticky="e", padx=(0, self._caption_space_px)
            )
            self.parenthetical_widget.configure(text=suffix)
            self.parenthetical_widget.grid(row=0, column=2, sticky="e", padx=0)
            self.close_parenthesis_widget.grid(
                row=0, column=1, sticky="e", padx=(0, self._caption_space_px)
            )
        else:
            self.open_parenthesis_widget.grid_forget()
            self.parenthetical_widget.grid_forget()
            self.close_parenthesis_widget.grid_forget()
        # Keep the colon cell hidden for field captions; section titles may
        # retain a colon when their caller explicitly opts out of removal.
        if has_colon:
            if not self.colon_widget.winfo_manager():
                self.colon_widget.grid(row=0, column=0, sticky="w", padx=0)
        else:
            self.colon_widget.grid_forget()
        self.label_text = text
        self._has_colon = bool(has_colon)
        self._display_text = text + required_marker + (":" if has_colon else "")
        return self


def build_rtl_field_caption(parent, text, font_family="Vazirmatn", font_size=8,
                            bg=None, fg=None, bold=True, ensure_colon=None,
                            textvariable=None, wraplength=0, remove_colon=True):
    """Create a compact RTL caption; use this for field labels throughout the app."""
    return RtlFieldCaption(parent, text, font_family, font_size, bg, fg,
                           bold=bold, ensure_colon=ensure_colon,
                           textvariable=textvariable, wraplength=wraplength,
                           remove_colon=remove_colon)



def build_rtl_caption_button(parent, text, command, font_family="Vazirmatn",
                             font_size=9, bg="#285FA8", fg="#FFFFFF",
                             hover_bg="#3476C4", active_bg="#1D477E",
                             border=None, padx=12, pady=4,
                             theme_name=None, variant=None):
    """Build the original flat, rectangular RTL caption button with theme colors.

    The native Frame + RTL caption structure is intentionally retained. Only
    colors change with the active report/application palette; no Canvas,
    rounded corners, layered frame, shadow or custom button face is introduced.
    """
    selected_theme = _resolve_widget_theme_name(parent, theme_name)
    palette = theme_colors(selected_theme)
    supplied_bg = str(bg or "").strip().lower()
    if variant is None:
        if supplied_bg == str(palette.get("danger", "")).lower():
            variant = "danger"
        elif supplied_bg == str(palette.get("accent", "")).lower():
            variant = "primary"
        elif supplied_bg in {str(palette.get("button", "")).lower(),
                             str(palette.get("surface", "")).lower()}:
            variant = "secondary"
        elif supplied_bg in {str(palette.get("navy", "")).lower(),
                             str(palette.get("navy_2", "")).lower()}:
            variant = "navigation"
        elif supplied_bg in {"#6b7280", "#747a80", "#8a969f"}:
            variant = "neutral"
        else:
            variant = "primary"
    tokens = kodkhoda_button_tokens(selected_theme, variant)
    bg = tokens["background"]
    fg = tokens["foreground"]
    hover_bg = tokens["hover_background"]
    active_bg = tokens["active_background"]
    border_color = border or tokens["border"]

    button = tk.Frame(
        parent, bg=bg, relief="flat", bd=0, cursor="hand2",
        highlightthickness=1, highlightbackground=border_color,
        highlightcolor=border_color, takefocus=1,
    )
    caption = build_rtl_field_caption(
        button, text, font_family, font_size, bg, fg, bold=True, ensure_colon=False,
    )
    caption.pack(expand=True, padx=padx, pady=pady)
    button.caption = caption
    button.command = command
    button._rasme_button_state = {"pressed": False, "enabled": True}
    button._kodkhoda_button_variant = tokens["variant"]
    button._kodkhoda_button_theme = selected_theme
    button._kodkhoda_button_tokens = tokens

    _native_configure = button.configure
    _native_cget = button.cget

    def _compatible_configure(cnf=None, **kwargs):
        options = {}
        if isinstance(cnf, dict):
            options.update(cnf)
        elif cnf is not None:
            return _native_configure(cnf, **kwargs)
        options.update(kwargs)
        new_text = options.pop("text", None)
        if new_text is not None:
            caption.set_text(new_text)
        if options:
            return _native_configure(options)
        if cnf is None and not kwargs:
            return _native_configure()
        return None

    def _compatible_cget(key):
        if key == "text":
            return caption.cget("text")
        return _native_cget(key)

    button.configure = _compatible_configure
    button.config = _compatible_configure
    button.cget = _compatible_cget

    label_parts = [caption, caption.label_widget, caption.parenthetical_widget,
                   caption.open_parenthesis_widget, caption.close_parenthesis_widget]

    def _apply_color(color, text_color=None):
        try:
            button.configure(bg=color, highlightbackground=border_color,
                             highlightcolor=border_color)
            for part in label_parts:
                part.configure(bg=color)
                if part is not caption:
                    part.configure(fg=fg if text_color is None else text_color)
        except tk.TclError:
            pass

    def _invoke(_event=None):
        if not button._rasme_button_state["enabled"]:
            return "break"
        command()
        return "break"

    def _press(_event=None):
        if button._rasme_button_state["enabled"]:
            button._rasme_button_state["pressed"] = True
            _apply_color(active_bg, tokens["active_foreground"])
        return "break"

    def _release(event=None):
        if not button._rasme_button_state["enabled"]:
            return "break"
        button._rasme_button_state["pressed"] = False
        inside = True
        if event is not None:
            try:
                target = button.winfo_containing(event.x_root, event.y_root)
                current = target
                inside = False
                while current is not None:
                    if current is button:
                        inside = True
                        break
                    current = getattr(current, "master", None)
            except (tk.TclError, AttributeError):
                inside = False
        _apply_color(hover_bg if inside else bg,
                     tokens["hover_foreground"] if inside else fg)
        if inside:
            command()
        return "break"

    def _enter(_event=None):
        if button._rasme_button_state["enabled"]:
            if button._rasme_button_state["pressed"]:
                _apply_color(active_bg, tokens["active_foreground"])
            else:
                _apply_color(hover_bg, tokens["hover_foreground"])
        return "break"

    def _leave(_event=None):
        if button._rasme_button_state["enabled"] and not button._rasme_button_state["pressed"]:
            _apply_color(bg, fg)
        return "break"

    for widget in [button] + label_parts:
        widget.bind("<ButtonPress-1>", _press, add="+")
        widget.bind("<ButtonRelease-1>", _release, add="+")
        widget.bind("<Enter>", _enter, add="+")
        widget.bind("<Leave>", _leave, add="+")
        widget.bind("<Return>", _invoke, add="+")
        widget.bind("<space>", _invoke, add="+")
    button.invoke = _invoke

    def set_enabled(enabled):
        button._rasme_button_state["enabled"] = bool(enabled)
        button.configure(cursor="hand2" if enabled else "arrow")
        _apply_color(bg if enabled else tokens["disabled_background"],
                     fg if enabled else tokens["disabled_foreground"])

    button.set_enabled = set_enabled
    return button


def build_kodkhoda_field(parent, label_text, font_family="Vazirmatn", value="",
                          width=24, state="normal", justify="right", show=None,
                          colors=None, label_width=14):
    """One classic RTL form field: label at right, bordered entry at left."""
    colors = colors or theme_colors()
    row = tk.Frame(parent, bg=colors["surface"])
    row.grid_columnconfigure(0, weight=1)
    label = build_rtl_field_caption(
        row, label_text, font_family, UI_METRICS["field_label_font"],
        colors["surface"], colors["text"], bold=True,
    )
    label.grid(row=0, column=1, sticky="e", padx=(6, 4), pady=UI_METRICS["field_vertical_pad"])
    entry = tk.Entry(
        row, font=(font_family, UI_METRICS["field_value_font"]), justify=justify, state=state,
        relief="solid", bd=1, bg=colors["input"], fg=colors["text"],
        insertbackground=colors["navy"], highlightthickness=1,
        highlightbackground=colors["border"], highlightcolor=colors["accent"],
        width=width, show=show,
    )
    entry.grid(row=0, column=0, sticky="ew", padx=(4, 2), pady=UI_METRICS["field_vertical_pad"], ipady=UI_METRICS["field_inner_pad"])
    if value:
        entry.insert(0, value)
    row.label = label
    row.entry = entry
    return row, entry


def configure_kodkhoda_treeview(root, font_family="Vazirmatn",
                                theme_name="ذغالی و طلایی", style_prefix="Kodkhoda"):
    """Configure a fully ruled, theme-aware grid for every application table."""
    colors = theme_colors(theme_name)
    style = ttk.Style(root)
    style.configure(
        style_prefix + ".Treeview", font=(font_family, UI_METRICS["table_font"]),
        rowheight=UI_METRICS["table_row_height"], background=colors["surface"],
        fieldbackground=colors["surface"], foreground=colors["text"],
        bordercolor=colors["grid"], lightcolor=colors["grid"],
        darkcolor=colors["grid"], relief="solid", borderwidth=1,
    )
    style.configure(
        style_prefix + ".Treeview.Heading", font=(font_family, 8, "bold"),
        background=colors["accent_soft"], foreground=colors["navy"],
        relief="solid", borderwidth=1, padding=UI_METRICS["table_header_padding"],
    )
    style.map(style_prefix + ".Treeview",
              background=[("selected", colors["accent_soft"])],
              foreground=[("selected", colors["navy"])])
    return style_prefix + ".Treeview", colors


def _install_kodkhoda_tree_gridlines(tree, colors):
    """Draw thin row/column rules over a ttk.Treeview's native table area.

    Tk's native Treeview does not expose per-cell border options. These
    one-pixel child frames provide consistent separators without replacing the
    native widget, its keyboard behavior, selection model or scroll handling.
    """
    state = getattr(tree, "_kodkhoda_grid_state", None)
    if state is None:
        state = {
            "vertical": [], "horizontal": [], "color": colors["grid"],
            # Coalesce table mutations into one idle redraw. Scheduling one
            # full gridline pass per inserted row made large operational tables
            # queue thousands of callbacks and could make the UI appear frozen.
            "pending_job": None,
        }
        tree._kodkhoda_grid_state = state
    else:
        state["color"] = colors["grid"]

    def ensure_lines(kind, count):
        frames = state[kind]
        while len(frames) < count:
            line = tk.Frame(tree, bg=state["color"], bd=0,
                            highlightthickness=0, takefocus=0)
            frames.append(line)
        for line in frames:
            try:
                line.configure(bg=state["color"])
            except tk.TclError:
                pass
        return frames

    def update_lines():
        try:
            if not tree.winfo_exists():
                return
            width = tree.winfo_width()
            height = tree.winfo_height()
            if width <= 2 or height <= 2:
                return
            columns = tuple(tree.tk.splitlist(tree.cget("columns")))
            display = tuple(tree.tk.splitlist(tree.cget("displaycolumns")))
            if not display or display == ("#all",):
                display = columns
            else:
                display = tuple(column for column in display if column in columns)
            if not display:
                return

            # Discover only rows that are actually visible in the viewport.
            # Iterating every Treeview child for each repaint is expensive for
            # long cheque histories and was especially costly when refresh code
            # inserted rows in a loop.
            first_visible_item = None
            first_visible_box = None
            search_y = 0
            while search_y < min(height, 96):
                candidate = tree.identify_row(search_y)
                if candidate:
                    candidate_box = tree.bbox(candidate, display[0])
                    if candidate_box:
                        first_visible_item = candidate
                        first_visible_box = candidate_box
                        break
                search_y += 1

            vertical_positions = []
            for column in display[:-1]:
                box = tree.bbox(first_visible_item, column) if first_visible_item else None
                if box:
                    found = int(box[0] + box[2] - 1)
                else:
                    # Empty table or no visible rows: fall back to configured
                    # widths, adjusted for any horizontal view offset.
                    total_width = sum(int(tree.column(name, "width")) for name in display)
                    try:
                        offset_fraction = float(tree.xview()[0])
                    except Exception:
                        offset_fraction = 0.0
                    offset = int(total_width * offset_fraction)
                    found = sum(int(tree.column(name, "width")) for name in display[:display.index(column) + 1]) - offset - 1
                if 1 <= found < width - 1:
                    vertical_positions.append(found)

            horizontal_positions = []
            if first_visible_item and first_visible_box:
                first_column = display[0]
                y_cursor = int(first_visible_box[1])
                # Move by row height rather than scanning the entire row model.
                while y_cursor < height:
                    item_id = tree.identify_row(y_cursor)
                    if not item_id:
                        y_cursor += 1
                        continue
                    box = tree.bbox(item_id, first_column)
                    if not box:
                        y_cursor += 1
                        continue
                    y = int(box[1] + box[3] - 1)
                    if 1 <= y < height - 1:
                        horizontal_positions.append(y)
                    next_y = int(box[1] + box[3])
                    y_cursor = next_y if next_y > y_cursor else y_cursor + 1

            # A per-table width override lets settings grids use a stronger
            # border without changing the other application tables by default.
            try:
                line_width = max(1, min(3, int(state.get("line_width", 1))))
            except (TypeError, ValueError):
                line_width = 1
            vertical = ensure_lines("vertical", len(vertical_positions))
            for line, x in zip(vertical, vertical_positions):
                line.place(x=max(0, x - (line_width // 2)), y=0,
                           width=line_width, height=height)
            for line in vertical[len(vertical_positions):]:
                line.place_forget()

            horizontal = ensure_lines("horizontal", len(horizontal_positions))
            for line, y in zip(horizontal, horizontal_positions):
                line.place(x=0, y=max(0, y - (line_width // 2)), width=width, height=line_width)
            for line in horizontal[len(horizontal_positions):]:
                line.place_forget()
        except (tk.TclError, AttributeError, TypeError, ValueError):
            return

    def schedule_update(_event=None):
        try:
            if state.get("pending_job") is not None:
                return

            def run_pending_update():
                state["pending_job"] = None
                update_lines()

            state["pending_job"] = tree.after_idle(run_pending_update)
        except tk.TclError:
            state["pending_job"] = None

    if not getattr(tree, "_kodkhoda_gridlines_installed", False):
        for sequence in (
            "<Configure>", "<Expose>", "<Map>", "<ButtonRelease-1>",
            "<MouseWheel>", "<Button-4>", "<Button-5>", "<KeyRelease>",
            "<<TreeviewSelect>>",
        ):
            try:
                tree.bind(sequence, schedule_update, add="+")
            except tk.TclError:
                pass
        tree._kodkhoda_gridlines_installed = True

    # Several customer-club tables are populated with direct .insert() calls
    # after their widgets are built. Tk does not emit a Treeview-specific event
    # for a programmatic row insert/delete, so those tables otherwise keep the
    # empty-table grid until the next resize. Wrap only view/model operations to
    # coalesce a redraw; preserve each original method and its return value.
    for method_name in ("insert", "delete", "move", "detach", "see", "yview", "xview"):
        marker = "_kodkhoda_grid_wrapper_" + method_name
        if getattr(tree, marker, False):
            continue
        try:
            original_method = getattr(tree, method_name)
        except AttributeError:
            continue

        def make_refreshing_method(original, name):
            def refreshing_method(*args, **kwargs):
                result = original(*args, **kwargs)
                # xview()/yview() with no arguments are read-only queries.
                # update_lines() calls xview() while laying out an empty table;
                # scheduling another idle redraw for that query creates an
                # endless after_idle loop and freezes the whole Tk event loop.
                # Only schedule a redraw when scrolling state actually changes.
                should_schedule = True
                if name in ("xview", "yview") and not args and not kwargs:
                    should_schedule = False
                if should_schedule:
                    schedule_update()
                return result
            refreshing_method.__name__ = "_kodkhoda_grid_refresh_" + name
            return refreshing_method

        try:
            setattr(tree, method_name, make_refreshing_method(original_method, method_name))
            setattr(tree, marker, True)
        except (AttributeError, tk.TclError):
            pass

    tree._kodkhoda_gridlines_refresh = schedule_update
    schedule_update()
    return tree


def _move_attachments_to_rtl_end(tree):
    """Place the attachments column last in Persian reading order.

    ttk.Treeview lays displayed columns out physically from left to right.
    Since Persian tables are read from right to left, the leftmost physical
    column is the last RTL column. Moving ``attachments`` to the first display
    position therefore places it at the end of the Persian reading order.
    """
    try:
        columns = tuple(tree.tk.splitlist(tree.cget("columns")))
        display = tuple(tree.tk.splitlist(tree.cget("displaycolumns")))
        if not display or display == ("#all",):
            display = columns
        else:
            display = tuple(column for column in display if column in columns)
        if "attachments" not in display:
            return
        desired = ("attachments",) + tuple(column for column in display if column != "attachments")
        if desired != display:
            tree.configure(displaycolumns=desired)
    except (tk.TclError, AttributeError, TypeError, ValueError):
        return


def _persian_cell_digits(value):
    """ارقام هر خانهٔ جدول را فارسی می‌کند؛ شناسه‌های لاتین (مثل IR12…) دست‌نخورده می‌مانند."""
    text = "" if value is None else str(value)
    if any(("A" <= char <= "Z") or ("a" <= char <= "z") for char in text):
        return text
    return to_persian_digits(text)


def _format_kodkhoda_tree_values(tree, values):
    """Apply typed RTL presentation to values using the tree's column keys.

    استاندارد ارقام فارسی برای همهٔ ستون‌ها اعمال می‌شود، نه فقط ستون‌های عددی
    فهرست‌شده؛ بنابراین شمارهٔ سند، شمارهٔ دریافت/پرداخت و… نیز فارسی نمایش داده می‌شوند.
    """
    values = tuple(values or ())
    try:
        columns = tuple(tree.tk.splitlist(tree.cget("columns")))
    except (tk.TclError, AttributeError, TypeError):
        columns = ()
    if len(columns) != len(values):
        return tuple(_persian_cell_digits(rtl_plain_paren_text(value)) for value in values)
    rendered = []
    for column, value in zip(columns, values):
        # Free-form RTL paragraphs may already contain deliberately isolated
        # number/Latin runs (RLM + LRM). On legacy Windows/Tk, running such a
        # cell through digit conversion and punctuation formatting a second
        # time can detach the numeric token from the Persian sentence. Preserve
        # the already-prepared display string exactly; the logical source is
        # still stored separately by the insert adapter for exports/search.
        raw_text = "" if value is None else str(value)
        key = str(column or "").strip().lower()
        free_form_keys = {"note", "response_note", "description", "comment", "text", "error",
                          "message", "message_text", "reason", "details"}
        if (key in free_form_keys and "\u200f" in raw_text and "\u200e" in raw_text):
            rendered.append(raw_text)
            continue
        # Keep the approved visual-parenthesis behavior, then apply the same
        # explicit RTL base direction to semantic amount, quantity and date
        # columns. Unit/currency composition is performed by the shared money
        # and quantity formatters before the row reaches Tk.
        visual_value = _persian_cell_digits(
            rtl_plain_paren_text(normalize_number_unit_order(value))
        )
        cell = rtl_table_cell_text(visual_value, column)
        # فرم‌های دریافت/پرداخت از این پرچم استفاده می‌کنند تا همهٔ سلول‌هایشان
        # (نه فقط ستون مبلغ) با همان مرزبندی جهتِ آزموده‌شده در گزارش‌ها رسم شوند.
        if (getattr(tree, "_financial_force_rtl_isolation", False) and cell
                and "\u2066" not in cell):
            # Monetary values already carry a complete amount+currency isolate;
            # wrapping them again can reverse their visual order in classic Tk.
            cell = rtl_isolated_text_run(cell)
        # هر خانهٔ ترکیبی (حرف فارسی + رقم، مثل «۱۰۰٬۰۰۰ تومان») باید جهت RTL صریح
        # داشته باشد تا واحد پول همیشه بعد از مبلغ بیاید، حتی در ستون‌های غیرعددی.
        if (cell and not cell.startswith("\u200f")
                and any(char.isdigit() for char in cell)
                and ("تومان" in cell or "ریال" in cell)):
            cell = "\u200f" + cell
        rendered.append(cell)
    return tuple(rendered)


def _install_kodkhoda_tree_insert_adapter(tree):
    """Route direct Treeview.insert calls through the shared cell presenter.

    Most application tables are populated with their native ``tree.insert``
    method rather than the convenience ``insert_kodkhoda_row`` wrapper. This
    instance-level adapter gives both paths one presentation boundary while
    retaining the original Tkinter method for the actual Tcl call.
    """
    if getattr(tree, "_kodkhoda_standard_insert_installed", False):
        return tree
    original_insert = tree.insert

    def standard_insert(parent, index, iid=None, **kwargs):
        values = kwargs.get("values")
        logical = None
        if values is not None:
            logical = tuple("" if value is None else str(value) for value in values)
            kwargs["values"] = _format_kodkhoda_tree_values(tree, values)
        created = original_insert(parent, index, iid, **kwargs)
        if logical is not None:
            # متن اصلی (با پرانتز) برای اکسل/چاپ نگه داشته می‌شود؛ نمایش جدول بی‌پرانتز است.
            store = getattr(tree, "_kodkhoda_logical_values", None)
            if store is None:
                store = tree._kodkhoda_logical_values = {}
            store[str(created)] = logical
        return created

    tree._kodkhoda_original_insert = original_insert
    tree.insert = standard_insert
    tree._kodkhoda_standard_insert_installed = True
    return tree


def tree_logical_values(tree, item_id):
    """مقادیر اصلی ردیف را برای خروجی برمی‌گرداند؛ در نبود آن، مقدار نمایشی را."""
    store = getattr(tree, "_kodkhoda_logical_values", None) or {}
    logical = store.get(str(item_id))
    if logical is not None:
        return tuple(logical)
    return tuple(str(value).replace("\u200f", "").replace("\u200e", "")
                 for value in tree.item(item_id, "values"))


def install_kodkhoda_tree_cell_formatter(tree):
    """Install typed RTL formatting for new and existing table rows.

    Original logical values are retained separately for export/detail actions;
    visible Treeview cells use Persian digits, explicit RTL layout and grouped
    amounts where the column key identifies a monetary field.
    """
    was_installed = bool(getattr(tree, "_kodkhoda_standard_insert_installed", False))
    existing = []
    if not was_installed:
        try:
            for item_id in tree.get_children(""):
                existing.append((item_id, tuple(tree.item(item_id, "values") or ())))
        except (tk.TclError, AttributeError):
            existing = []
    _install_kodkhoda_tree_insert_adapter(tree)
    if existing:
        store = getattr(tree, "_kodkhoda_logical_values", None)
        if store is None:
            store = tree._kodkhoda_logical_values = {}
        for item_id, values in existing:
            try:
                store[str(item_id)] = tuple(values)
                tree.item(item_id, values=_format_kodkhoda_tree_values(tree, values))
            except (tk.TclError, AttributeError, TypeError):
                continue
    return tree


def configure_kodkhoda_tree_rows(tree, theme_name="ذغالی و طلایی"):
    """Set RTL attachment order, alternating row fills and table grid rules."""
    install_kodkhoda_tree_cell_formatter(tree)
    _move_attachments_to_rtl_end(tree)
    colors = theme_colors(theme_name)
    try:
        tree.tag_configure("kodkhoda_even", background=colors.get("row_alt", "#F2F6FA"),
                           foreground=colors["text"])
        tree.tag_configure("kodkhoda_odd", background=colors["surface"],
                           foreground=colors["text"])
    except tk.TclError:
        pass
    _install_kodkhoda_tree_gridlines(tree, colors)
    return tree


def insert_kodkhoda_row(tree, *args, **kwargs):
    """Insert an RTL row with Persian visual punctuation and zebra striping.

    Only rendered Treeview values are transformed. The caller's source records
    and all export/print data stay in their original logical text form.
    """
    if "values" in kwargs and kwargs["values"] is not None:
        values = tuple(kwargs["values"])
        # Configured tables are adapted centrally, including direct calls to
        # tree.insert. Unconfigured legacy tables retain the safe local path.
        if not getattr(tree, "_kodkhoda_standard_insert_installed", False):
            kwargs["values"] = _format_kodkhoda_tree_values(tree, values)
    tags = kwargs.get("tags", ())
    if isinstance(tags, str):
        tags = (tags,)
    else:
        tags = tuple(tags or ())
    zebra_tags = ("kodkhoda_even", "kodkhoda_odd")
    has_semantic_tag = any(tag not in zebra_tags for tag in tags)
    # A semantic tag (confirmed/cancelled/draft, pending inventory, etc.) is
    # the row's primary visual state. Do not append a zebra tag after it: on
    # classic Tk themes, competing row tags can mask the requested status fill.
    if not has_semantic_tag and not any(tag in zebra_tags for tag in tags):
        tags += ("kodkhoda_even" if len(tree.get_children()) % 2 == 0 else "kodkhoda_odd",)
    kwargs["tags"] = tags
    item_id = tree.insert(*args, **kwargs)
    refresh = getattr(tree, "_kodkhoda_gridlines_refresh", None)
    if refresh:
        refresh()
    return item_id


def build_readonly_code_field(parent, label, value="پس از ذخیره صادر می‌شود",
                              font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                              width=28):
    """Render a generated identifier in a visible but non-editable code box.

    Use this shared control for every code/number field: product, warehouse,
    consignment, invoice and other documents. The service layer remains the
    sole authority that allocates and persists the identifier.
    """
    colors = theme_colors(theme_name)
    host = tk.Frame(parent, bg=colors["surface"])
    build_rtl_field_caption(
        host, label, font_family, 8, colors["surface"], colors["text"], bold=True,
    ).pack(fill="x", anchor="e")
    style_name = "KodkhodaGeneratedCode.TEntry"
    style = ttk.Style(parent)
    style.configure(style_name, fieldbackground=colors["accent_soft"],
                    foreground=colors["navy"], bordercolor=colors["border"],
                    lightcolor=colors["border"], darkcolor=colors["border"],
                    relief="solid", padding=3)
    style.map(style_name,
              fieldbackground=[("readonly", colors["accent_soft"]), ("disabled", colors["accent_soft"])],
              foreground=[("readonly", colors["navy"]), ("disabled", colors["navy"])])
    variable = tk.StringVar(master=host, value=to_persian_digits(str(value or "")))
    entry = ttk.Entry(host, textvariable=variable, state="readonly", justify="center",
                      width=width, font=(font_family, 9, "bold"), style=style_name)
    entry.pack(fill="x", pady=(2, 0))
    host.entry = entry
    host.variable = variable
    return host


def build_kodkhoda_button(parent, text, command, font_family="Vazirmatn",
                           theme_name=None, primary=False, width=None,
                           danger=False, variant=None, **button_options):
    """Build the familiar native rectangular Tk button, using active theme colors."""
    selected_theme = _resolve_widget_theme_name(parent, theme_name)
    selected_variant = variant or ("danger" if danger else "primary" if primary else "secondary")
    tokens = kodkhoda_button_tokens(selected_theme, selected_variant)
    defaults = {
        "text": text, "command": command,
        "font": (font_family, 8, "bold" if primary or tokens["variant"] in ("danger", "success", "navigation") else "normal"),
        "bg": tokens["background"], "fg": tokens["foreground"],
        "activebackground": tokens["active_background"],
        "activeforeground": tokens["active_foreground"],
        "disabledforeground": tokens["disabled_foreground"],
        "relief": "raised", "bd": 1,
        "padx": UI_METRICS["button_primary_padding"][0] if primary else UI_METRICS["button_secondary_padding"][0],
        "pady": UI_METRICS["button_primary_padding"][1] if primary else UI_METRICS["button_secondary_padding"][1],
        "cursor": "hand2",
    }
    if width is not None:
        defaults["width"] = width
    defaults.update(button_options)
    button = tk.Button(parent, **defaults)
    button._kodkhoda_button_theme = selected_theme
    button._kodkhoda_button_variant = tokens["variant"]
    button._kodkhoda_button_tokens = tokens
    return button

