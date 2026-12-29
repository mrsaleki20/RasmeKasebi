"""Application-wide visual standard for Rasme Kasebi desktop screens.

The standard is deliberately conservative: it normalizes typography, borders,
controls, action buttons, tables and scrollbars without changing widget
geometry managers or business behavior. Existing semantic backgrounds and
custom per-page sizing are preserved where they carry meaning.
"""
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.kodkhoda_layout import theme_colors
from rasme_kasebi_persian.ui.window_geometry import fit_toplevel_to_screen


STANDARD_NAME = "Rasme Kasebi Unified UI"
STANDARD_TREEVIEW_STYLE = "Rasme.Treeview"
STANDARD_COMBOBOX_STYLE = "Rasme.TCombobox"
STANDARD_BUTTON_STYLE = "Rasme.TButton"

_PRIMARY_TERMS = (
    "ثبت", "ذخیره", "تأیید", "تایید", "قطعی", "اعمال", "ورود",
    "فعال‌سازی", "فعال سازی", "بازیابی", "دریافت وجه", "پرداخت وجه",
)
_DANGER_TERMS = ("حذف", "لغو", "خروج", "ابطال", "پاک‌سازی", "پاکسازی", "غیرفعال")



def _resolved_theme_colors(root, theme_name=None):
    """Use the main shell palette when available, with legacy palette fallback."""
    colors = theme_colors(theme_name)
    palette = getattr(root, "_rasme_ui_palette", None)
    if not isinstance(palette, dict):
        return colors
    mapping = {
        "background": "bg", "surface": "card", "navy": "navy",
        "navy_2": "navy_2", "accent": "accent", "accent_soft": "accent_soft",
        "border": "border", "grid": "border", "row_alt": "active",
        "text": "text", "muted": "muted", "danger": "danger",
    }
    for target, source in mapping.items():
        value = palette.get(source)
        if value:
            colors[target] = value
    return colors


def _button_role(text):
    value = str(text or "").strip()
    if any(term in value for term in _DANGER_TERMS):
        return "danger"
    if any(term in value for term in _PRIMARY_TERMS):
        return "primary"
    return "secondary"


def _scaled_size(root, base_size, minimum=8):
    """Scale a standard point size relative to the user's selected base size."""
    try:
        selected = int(getattr(root, "_rasme_ui_font_size", 9) or 9)
    except (TypeError, ValueError):
        selected = 9
    scaled = int(round(float(base_size) * selected / 9.0))
    return max(int(minimum), min(32, scaled))


def _font_parts(widget, family, minimum_size=None, root=None):
    """Keep each widget's original size as a baseline and apply the user's scale once."""
    try:
        base_size = getattr(widget, "_rasme_ui_base_font_size", None)
        current = widget.cget("font")
        font_obj = tkfont.Font(root=widget, font=current)
        actual = font_obj.actual()
        if base_size is None:
            base_size = abs(int(actual.get("size", 9))) or 9
            try:
                widget._rasme_ui_base_font_size = base_size
            except Exception:
                pass
        root = root or widget.winfo_toplevel()
        size = _scaled_size(root, base_size, minimum=7)
        if minimum_size is not None:
            size = max(size, _scaled_size(root, int(minimum_size), minimum=7))
        weight = actual.get("weight", "normal")
        slant = actual.get("slant", "roman")
        return (family or actual.get("family") or "Tahoma", size, weight, slant)
    except (tk.TclError, TypeError, ValueError, AttributeError):
        scale_root = root or widget
        return (family or "Tahoma", _scaled_size(scale_root, 9, minimum=7))


def configure_ui_standard_styles(root, font_family="Vazirmatn", theme_name=None):
    """Configure shared ttk styles, safe on Windows 7's bundled Tk versions."""
    colors = _resolved_theme_colors(root, theme_name)
    family = font_family or "Tahoma"
    style = ttk.Style(root)

    style.configure(".", font=(family, _scaled_size(root, 9)))
    style.configure(
        STANDARD_BUTTON_STYLE,
        font=(family, _scaled_size(root, 9), "bold"),
        padding=(UI_METRICS["button_primary_padding"][0] + 2, max(3, _scaled_size(root, 5, minimum=3))),
        background=colors["accent"], foreground="#FFFFFF",
    )
    style.map(
        STANDARD_BUTTON_STYLE,
        background=[("disabled", colors["button"]), ("pressed", colors["navy_2"]),
                    ("active", colors["accent_soft"])],
        foreground=[("disabled", colors["muted"]), ("pressed", "#FFFFFF"),
                    ("active", colors["text"])],
    )
    style.configure(
        "TButton", font=(family, _scaled_size(root, 9)), padding=(10, max(3, _scaled_size(root, 5, minimum=3))),
        background=colors["button"], foreground=colors["button_text"],
    )
    style.map(
        "TButton",
        background=[("disabled", colors["button"]), ("pressed", colors["navy_2"]),
                    ("active", colors["accent_soft"])],
        foreground=[("disabled", colors["muted"]), ("pressed", "#FFFFFF")],
    )
    style.configure("TEntry", font=(family, _scaled_size(root, 9)), padding=(6, max(3, _scaled_size(root, 4, minimum=3))),
                    fieldbackground=colors["input"], foreground=colors["text"])
    style.configure(STANDARD_COMBOBOX_STYLE, font=(family, _scaled_size(root, 9)), padding=(6, max(3, _scaled_size(root, 4, minimum=3))),
                    fieldbackground=colors["input"], foreground=colors["text"])
    style.configure("TCombobox", font=(family, _scaled_size(root, 9)), padding=(6, max(3, _scaled_size(root, 4, minimum=3))),
                    fieldbackground=colors["input"], foreground=colors["text"])
    style.configure("TLabel", font=(family, _scaled_size(root, 9)))
    style.configure("TCheckbutton", font=(family, _scaled_size(root, 9)), padding=(4, max(2, _scaled_size(root, 3, minimum=2))) )
    style.configure("TRadiobutton", font=(family, _scaled_size(root, 9)), padding=(4, max(2, _scaled_size(root, 3, minimum=2))) )
    style.configure("TNotebook.Tab", font=(family, _scaled_size(root, 9)), padding=(12, max(3, _scaled_size(root, 6, minimum=3))))
    style.configure("TLabelframe", borderwidth=1, relief="solid", padding=(8, 6))
    style.configure("TLabelframe.Label", font=(family, _scaled_size(root, 9), "bold"),
                    foreground=colors["text"])

    for tree_style in ("Treeview", STANDARD_TREEVIEW_STYLE):
        style.configure(
            tree_style, font=(family, _scaled_size(root, UI_METRICS["table_font"])),
            rowheight=max(24, _scaled_size(root, UI_METRICS["table_row_height"], minimum=20)),
            background=colors["surface"], fieldbackground=colors["surface"],
            foreground=colors["text"], borderwidth=1, relief="solid",
        )
        style.configure(
            tree_style + ".Heading", font=(family, _scaled_size(root, 9), "bold"),
            padding=(7, 5), anchor="e",
        )
        style.map(
            tree_style,
            background=[("selected", colors["accent_soft"])],
            foreground=[("selected", colors["text"])],
        )
    style.configure("TScrollbar", width=14, gripcount=0,
                    background=colors["button"], troughcolor=colors["background"],
                    bordercolor=colors["border"], arrowcolor=colors["navy"])
    style.configure("TSeparator", background=colors["border"])
    root._rasme_ui_colors = colors
    root._rasme_ui_font_family = family
    root._rasme_ui_theme_name = theme_name or "ذغالی و طلایی"
    return colors


def standardize_widget(widget, root=None, font_family=None, theme_name=None):
    """Normalize one widget while preserving its layout and business bindings."""
    try:
        if not widget.winfo_exists():
            return False
    except (tk.TclError, AttributeError):
        return False

    # Some compact controls (for example, the day cells in the Jalali date
    # picker) intentionally use dimensions smaller than ordinary form
    # buttons.  The global <Map>/page-refresh pass must not replace their
    # authored font, padding, border, or cell geometry with generic metrics.
    if getattr(widget, "_rasme_preserve_ui_standard", False):
        return True

    root = root or widget.winfo_toplevel()
    family = font_family or getattr(root, "_rasme_ui_font_family", "Tahoma")
    theme = theme_name or getattr(root, "_rasme_ui_theme_name", "ذغالی و طلایی")
    colors = _resolved_theme_colors(root, theme)
    try:
        klass = widget.winfo_class()
    except tk.TclError:
        return False

    try:
        if klass == "Labelframe":
            widget.configure(
                font=(family, _scaled_size(root, 9), "bold"), bd=1, relief="solid",
                highlightthickness=1, highlightbackground=colors["border"],
                highlightcolor=colors["accent"], padx=8, pady=6,
            )
        elif klass == "Button":
            # The horizontal navigation strip deliberately has its own compact
            # treatment and is left alone. All form/action buttons are aligned.
            if str(widget.cget("takefocus")) != "0":
                label = widget.cget("text")
                compact_link = bool(getattr(widget, "_rasme_compact_link_action", False))
                large_primary = bool(getattr(widget, "_rasme_large_primary_action", False))
                if compact_link:
                    widget.configure(
                        bg=colors["surface"], fg=colors["navy_2"],
                        activebackground=colors["surface"],
                        activeforeground=colors["accent"],
                        font=(family, _scaled_size(root, 8), "bold", "underline"),
                        relief="flat", bd=0, padx=0, pady=0,
                        cursor="hand2", highlightthickness=0,
                        anchor="e", justify="right",
                    )
                elif label:
                    role = _button_role(label)
                    if role == "primary":
                        bg, fg = colors["accent"], "#FFFFFF"
                        active_bg = colors["navy_2"]
                    elif role == "danger":
                        bg, fg = colors["danger"], "#FFFFFF"
                        active_bg = colors["navy_2"]
                    else:
                        bg, fg = colors["button"], colors["button_text"]
                        active_bg = colors["accent_soft"]
                    widget.configure(bg=bg, fg=fg, activebackground=active_bg,
                                     activeforeground="#FFFFFF" if role != "secondary" else colors["text"])
                if not compact_link:
                    widget.configure(
                        font=(family, _scaled_size(root, UI_METRICS["button_font"]), "bold" if _button_role(label) == "primary" else "normal"),
                        relief="flat", bd=0,
                        padx=UI_METRICS["button_primary_padding"][0],
                        pady=UI_METRICS["button_primary_padding"][1],
                        cursor="hand2", highlightthickness=2,
                        highlightbackground=colors["border"],
                        highlightcolor=colors["accent"],
                        anchor="center", justify="center",
                    )
                if large_primary:
                    widget.configure(
                        font=(family, _scaled_size(root, 11), "bold"), padx=22, pady=9, height=2,
                        highlightthickness=2,
                        highlightbackground=colors["navy_2"],
                        highlightcolor=colors["accent"],
                    )
        elif klass == "Label":
            widget.configure(font=_font_parts(widget, family, root=root))
        elif klass in ("Entry", "TEntry"):
            if klass == "Entry":
                widget.configure(
                    font=_font_parts(widget, family, 9, root=root), bd=1, relief="solid",
                    highlightthickness=1, highlightbackground=colors["border"],
                    highlightcolor=colors["accent"], insertbackground=colors["accent"],
                    insertwidth=2, insertontime=600, insertofftime=300,
                )
        elif klass == "Text":
            widget.configure(
                font=_font_parts(widget, family, 9, root=root), bd=1, relief="solid",
                highlightthickness=1, highlightbackground=colors["border"],
                highlightcolor=colors["accent"], insertbackground=colors["accent"],
                insertwidth=2, insertontime=600, insertofftime=300,
            )
        elif klass in ("Checkbutton", "Radiobutton"):
            widget.configure(
                font=_font_parts(widget, family, 9, root=root), padx=4, pady=3,
                cursor="hand2", anchor="e", justify="right",
            )
        elif klass == "Listbox":
            widget.configure(
                font=_font_parts(widget, family, 9, root=root), bd=1, relief="solid",
                highlightthickness=1, highlightbackground=colors["border"],
                highlightcolor=colors["accent"], selectbackground=colors["accent_soft"],
                selectforeground=colors["text"], activestyle="none",
            )
        elif klass == "Canvas":
            # Keep canvas colors supplied by the owning form; standardize only
            # its border so nested scrollable pages look consistent.
            widget.configure(highlightthickness=0, bd=0)
        elif klass == "Scrollbar":
            widget.configure(width=14, relief="flat", bd=0,
                             troughcolor=colors["background"],
                             activebackground=colors["accent"],
                             highlightthickness=0)
        elif klass == "Treeview":
            style = ttk.Style(widget)
            current_style = str(widget.cget("style") or "Treeview")
            # Each page may use a named style for a specialized report. Update
            # that style's shared visual metrics rather than removing the name.
            style.configure(
                current_style, font=(family, _scaled_size(root, UI_METRICS["table_font"])),
                rowheight=max(24, _scaled_size(root, UI_METRICS["table_row_height"], minimum=20)),
                background=colors["surface"], fieldbackground=colors["surface"],
                foreground=colors["text"], borderwidth=1, relief="solid",
            )
            style.configure(current_style + ".Heading", font=(family, _scaled_size(root, 9), "bold"),
                            padding=(7, 5), anchor="e")
            style.map(current_style, background=[("selected", colors["accent_soft"])],
                      foreground=[("selected", colors["text"])])
            # Apply adaptive column sizing to tables that do not already have a
            # screen-specific responder. When space is tight, lower-priority
            # visual columns are hidden, while the full row model remains intact
            # for detail views and reports/exports.
            try:
                from rasme_kasebi_persian.ui.kodkhoda_layout import install_kodkhoda_tree_cell_formatter
                install_kodkhoda_tree_cell_formatter(widget)
            except Exception:
                # Preserve startup reliability if an unusual third-party tree fails formatting.
                pass
            if not getattr(widget, "_rasme_responsive_width_handler", None):
                try:
                    from rasme_kasebi_persian.ui.responsive_treeview import make_treeview_responsive
                    raw_columns = widget.cget("columns")
                    if isinstance(raw_columns, str):
                        columns = tuple(widget.tk.splitlist(raw_columns))
                    else:
                        columns = tuple(raw_columns or ())
                    if columns:
                        widths = {}
                        anchors = {}
                        for column in columns:
                            try:
                                widths[column] = int(widget.column(column, "width") or 100)
                            except (tk.TclError, TypeError, ValueError):
                                widths[column] = 100
                            anchors[column] = "e"
                        fill_column = next((column for column in columns if any(
                            term in str(column).lower() for term in ("name", "title", "product", "party", "summary", "description")
                        )), None)
                        make_treeview_responsive(
                            widget, widths, min_width=54, anchors=anchors,
                            fill_column=fill_column, hide_overflow=True,
                        )
                except Exception:
                    # A table-specific UI error must never block application startup.
                    pass
        elif klass in ("TButton", "TEntry", "TCombobox", "TCheckbutton", "TRadiobutton"):
            # Explicit named styles remain intact; the base style definitions
            # above provide consistent defaults for standard ttk controls.
            pass
        elif klass == "Frame":
            # Existing card frames already signal their borders with a
            # highlight. Normalize only those borders, never add a new frame.
            try:
                thickness = int(widget.cget("highlightthickness") or 0)
            except (tk.TclError, TypeError, ValueError):
                thickness = 0
            if thickness > 0:
                widget.configure(highlightthickness=1,
                                 highlightbackground=colors["border"],
                                 highlightcolor=colors["accent"])
    except (tk.TclError, TypeError, ValueError):
        # A platform-specific option is not allowed to prevent screen startup.
        return False
    try:
        widget._rasme_ui_standardized = True
    except Exception:
        pass
    return True


def apply_ui_standard_tree(parent, font_family=None, theme_name=None):
    """Apply the shared standard to every existing descendant of a page."""
    try:
        if not parent.winfo_exists():
            return 0
    except (tk.TclError, AttributeError):
        return 0
    root = parent.winfo_toplevel()
    count = 0
    try:
        if standardize_widget(parent, root, font_family, theme_name):
            count += 1
        children = parent.winfo_children()
    except (tk.TclError, AttributeError):
        children = ()
    for child in children:
        count += apply_ui_standard_tree(child, font_family, theme_name)
    return count


def _center_mapped_toplevel(window):
    """Center and screen-clamp a dialog after its content has been measured."""
    try:
        if not window.winfo_exists() or getattr(window, "_rasme_skip_global_geometry", False):
            return None
        window.update_idletasks()
        width = max(int(window.winfo_width()), int(window.winfo_reqwidth()))
        height = max(int(window.winfo_height()), int(window.winfo_reqheight()))
        return fit_toplevel_to_screen(
            window, width, height, min_width=360, min_height=260,
            margin_x=32, margin_y=72, center=True, resizable=True,
        )
    except (tk.TclError, AttributeError, TypeError, ValueError):
        return None


def _resolve_mapped_event_widget(root, event):
    """Resolve Tk's event.widget value to a live widget, if possible.

    On some Tk/platform/event-ordering combinations, ``event.widget`` can be
    the Tcl widget-path string rather than a Python Widget object.  Never call
    widget methods until that path has been resolved.
    """
    target = getattr(event, "widget", None)
    if isinstance(target, str):
        try:
            target = root.nametowidget(target)
        except (KeyError, tk.TclError, AttributeError):
            return None
    if target is None or not callable(getattr(target, "winfo_exists", None)):
        return None
    try:
        if not target.winfo_exists():
            return None
    except (tk.TclError, AttributeError, TypeError):
        return None
    return target


def install_ui_standard(root, font_family="Vazirmatn", theme_name="ذغالی و طلایی"):
    """Install the persistent visual system for current and future screens."""
    configure_ui_standard_styles(root, font_family, theme_name)
    if getattr(root, "_rasme_ui_standard_installed", False):
        apply_ui_standard_tree(root, font_family, theme_name)
        return root

    def on_widget_mapped(event):
        target = _resolve_mapped_event_widget(root, event)
        if target is None:
            return None
        try:
            # The page-navigation boundary already standardizes complete page
            # trees. Do not enqueue duplicate idle callbacks for those widgets;
            # on large pages this previously caused callback bursts/redraw churn.
            if not getattr(target, "_rasme_ui_standardized", False) and not getattr(
                target, "_rasme_ui_standardize_pending", False
            ):
                target._rasme_ui_standardize_pending = True

                def standardize_after_map(current=target):
                    try:
                        current._rasme_ui_standardize_pending = False
                        if not root.winfo_exists() or not current.winfo_exists():
                            return None
                        if not getattr(current, "_rasme_ui_standardized", False):
                            standardize_widget(
                                current, root,
                                getattr(root, "_rasme_ui_font_family", font_family),
                                getattr(root, "_rasme_ui_theme_name", theme_name),
                            )
                    except (tk.TclError, AttributeError, TypeError):
                        try:
                            current._rasme_ui_standardize_pending = False
                        except Exception:
                            pass
                    return None

                standardize_after_map._rasme_diagnostics_ignore_storm = True
                root.after_idle(standardize_after_map)

            # Apply the shared geometry rule only to real dialogs, never the
            # main shell or anchored popup/tooltips.
            try:
                is_toplevel = target is not root and target.winfo_class() == "Toplevel"
            except (tk.TclError, AttributeError, TypeError):
                is_toplevel = False
            if is_toplevel:
                try:
                    is_override_redirect = bool(target.overrideredirect())
                except (tk.TclError, AttributeError):
                    is_override_redirect = False
                is_popup_surface = (
                    is_override_redirect
                    or getattr(target, "_rasme_skip_global_geometry", False)
                )
                if not is_popup_surface and not getattr(
                    target, "_rasme_global_geometry_applied", False
                ):
                    target._rasme_global_geometry_applied = True
                    root.after_idle(lambda current=target: _center_mapped_toplevel(current))
        except (tk.TclError, AttributeError, TypeError):
            try:
                target._rasme_ui_standardize_pending = False
            except Exception:
                pass
        return None

    # A Map event is expected for every mapped widget. Measure its duration,
    # but don't treat the normal page-construction burst as a callback storm.
    on_widget_mapped._rasme_diagnostics_ignore_storm = True
    try:
        root.bind_all("<Map>", on_widget_mapped, add="+")
    except tk.TclError:
        pass
    root._rasme_ui_standard_installed = True
    apply_ui_standard_tree(root, font_family, theme_name)
    return root
