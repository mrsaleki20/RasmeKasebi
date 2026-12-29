"""Physical right-to-left helpers for every new Qt screen.

Widget reading direction, physical row order and physical text alignment are
separate concerns. Horizontal row hosts are deliberately LTR while their
QBoxLayouts are explicitly RTL, preventing accidental double-mirroring.
Text controls use AlignAbsolute with AlignRight/AlignLeft so Qt cannot reinterpret
physical edges as logical leading/trailing edges.
"""

from .qt_compat import (
    RIGHT_TO_LEFT, LEFT_TO_RIGHT, ALIGN_RIGHT, ALIGN_LEFT, ALIGN_VCENTER, ALIGN_CENTER, ALIGN_ABSOLUTE, HORIZONTAL_RIGHT_TO_LEFT,
    QApplication, QWidget, QLabel, QLineEdit, QComboBox, QTextEdit,
    QPlainTextEdit, QTableWidget, QHeaderView, QVBoxLayout,
    WA_TRANSPARENT_FOR_MOUSE_EVENTS,
)


def configure_application_rtl(application):
    """Set RTL once at the application root; every new screen inherits it."""
    if application is None:
        raise ValueError("یک نمونهٔ QApplication لازم است")
    application.setLayoutDirection(RIGHT_TO_LEFT)
    return application


def apply_physical_rtl(widget, recursive=True):
    """Apply physical RTL while preserving deliberately LTR layout hosts.

    Qt mirrors horizontal layouts according to a widget's layout direction.
    A row marked ``rasme_horizontal_layout_host`` is therefore kept LTR at
    the container level and its QBoxLayout is explicitly RightToLeft.  This
    gives the row exactly one source of mirroring, while its child controls
    remain RTL and their text is aligned independently.
    """
    if widget is None:
        return None

    def _direction_for(candidate):
        try:
            if candidate.property("rasme_horizontal_layout_host"):
                return LEFT_TO_RIGHT
            explicit_direction = candidate.property("rasme_physical_direction")
        except Exception:
            explicit_direction = None
        return LEFT_TO_RIGHT if explicit_direction == "ltr" else RIGHT_TO_LEFT

    try:
        widget.setLayoutDirection(_direction_for(widget))
    except Exception:
        pass

    if recursive and hasattr(widget, "findChildren"):
        try:
            children = widget.findChildren(QWidget)
        except Exception:
            children = ()
        for child in children:
            try:
                child.setLayoutDirection(_direction_for(child))
            except Exception:
                pass
    return widget


def mark_horizontal_layout_host_ltr(widget):
    """Mark a row container whose child order is controlled by its QBoxLayout.

    The container is LTR to disable Qt's implicit mirroring. Its horizontal
    layout is then explicitly set to RightToLeft by ``add_rtl_row`` or
    ``set_physical_rtl_row``. Child widgets are still assigned RTL separately.
    """
    if widget is None:
        return None
    widget.setProperty("rasme_horizontal_layout_host", True)
    widget.setLayoutDirection(LEFT_TO_RIGHT)
    return widget


def set_physical_rtl_row(layout):
    """Make a horizontal QBoxLayout flow once, explicitly from right to left."""
    if layout is None:
        return None
    owner = None
    try:
        owner = layout.parentWidget()
    except Exception:
        owner = None
    if owner is not None:
        mark_horizontal_layout_host_ltr(owner)
    layout.setDirection(HORIZONTAL_RIGHT_TO_LEFT)
    return layout


def mark_physical_ltr(widget):
    """Keep a genuinely LTR value field LTR inside an otherwise RTL screen.

    Use only for identifiers, serials, email-like values, or other values whose
    semantic order is left-to-right. The explicit property survives later
    recursive calls to apply_physical_rtl().
    """
    widget.setProperty("rasme_physical_direction", "ltr")
    widget.setLayoutDirection(LEFT_TO_RIGHT)
    if isinstance(widget, QLabel):
        widget.setAlignment(ALIGN_LEFT | ALIGN_VCENTER | ALIGN_ABSOLUTE)
    elif isinstance(widget, QLineEdit):
        widget.setAlignment(ALIGN_LEFT | ALIGN_VCENTER | ALIGN_ABSOLUTE)
    elif isinstance(widget, (QTextEdit, QPlainTextEdit)):
        widget.setAlignment(ALIGN_LEFT | ALIGN_ABSOLUTE)
    elif isinstance(widget, QComboBox) and widget.isEditable():
        editor = widget.lineEdit()
        if editor is not None:
            editor.setAlignment(ALIGN_LEFT | ALIGN_VCENTER | ALIGN_ABSOLUTE)
    return widget


def align_label_right(label, vertically_centered=True):
    """Anchor a QLabel's text to the physical right edge."""
    alignment = ALIGN_RIGHT | (ALIGN_VCENTER if vertically_centered else 0)
    label.setAlignment(alignment | ALIGN_ABSOLUTE)
    label.setLayoutDirection(RIGHT_TO_LEFT)
    return label


def align_label_center(label):
    """Center a label intentionally (e.g. a numeric KPI value)."""
    label.setAlignment(ALIGN_CENTER | ALIGN_VCENTER)
    label.setLayoutDirection(RIGHT_TO_LEFT)
    return label


def align_input_right(widget):
    """Right-align editable text while retaining RTL control direction."""
    widget.setLayoutDirection(RIGHT_TO_LEFT)
    if isinstance(widget, QLineEdit):
        widget.setAlignment(ALIGN_RIGHT | ALIGN_VCENTER | ALIGN_ABSOLUTE)
    elif isinstance(widget, (QTextEdit, QPlainTextEdit)):
        widget.setAlignment(ALIGN_RIGHT | ALIGN_ABSOLUTE)
    elif isinstance(widget, QComboBox):
        editor = widget.lineEdit() if widget.isEditable() else None
        if editor is not None:
            editor.setAlignment(ALIGN_RIGHT | ALIGN_VCENTER | ALIGN_ABSOLUTE)
    return widget


def set_physical_button_text(button, text):
    """Set text in the dedicated, physically right-aligned button label."""
    value = str(text or "")
    try:
        label = button.findChild(QLabel, "rasmeButtonText")
    except Exception:
        label = None
    if label is not None:
        label.setText(value)
        align_label_right(label)
        label.update()
    else:
        button.setText(value)
    try:
        button.setAccessibleName(value)
        button.setProperty("rasme_original_text", value)
    except Exception:
        pass
    return button


def align_button_right(button, padding=14):
    """Anchor button text physically right using an overlay QLabel.

    QPushButton has no direct alignment setter and style-sheet alignment can
    vary with the active native style. A transparent child QLabel provides an
    explicit AlignRight|AlignAbsolute text surface while the QPushButton keeps
    the full clickable area, hover, pressed and focus behavior.
    """
    button.setLayoutDirection(RIGHT_TO_LEFT)
    button.setProperty("rasme_text_alignment", "physical-right")
    button.setProperty("rasme_right_padding", int(padding))
    button.setProperty("rasme_physical_direction", "rtl")
    button.setProperty("rasme_absolute_text_alignment", True)

    try:
        label = button.findChild(QLabel, "rasmeButtonText")
    except Exception:
        label = None
    if label is None:
        original_text = str(button.text() or "")
        label = QLabel(original_text, button)
        label.setObjectName("rasmeButtonText")
        label.setWordWrap(False)
        label.setAttribute(WA_TRANSPARENT_FOR_MOUSE_EVENTS, True)
        label.setLayoutDirection(RIGHT_TO_LEFT)
        align_label_right(label)
        content_layout = QVBoxLayout(button)
        content_layout.setContentsMargins(7, 0, max(8, int(padding)), 0)
        content_layout.setSpacing(0)
        content_layout.addWidget(label)
        button.setText("")
    else:
        align_label_right(label)
    button.setAccessibleName(str(label.text() or ""))
    button.setProperty("rasme_original_text", str(label.text() or ""))
    return button


def align_table_right(table):
    """Apply RTL order and right-aligned headings to a table widget."""
    table.setLayoutDirection(RIGHT_TO_LEFT)
    header = table.horizontalHeader()
    header.setLayoutDirection(RIGHT_TO_LEFT)
    header.setDefaultAlignment(ALIGN_RIGHT | ALIGN_VCENTER | ALIGN_ABSOLUTE)
    return table


def add_rtl_row(layout, widgets, stretch_last=False):
    """Append members in semantic right-to-left order using one explicit RTL row.

    The row host is kept LTR to prevent implicit mirroring; the QBoxLayout is
    explicitly RightToLeft. Items are supplied in the order they should appear
    from the physical right edge to the left.
    """
    set_physical_rtl_row(layout)
    items = list(widgets or ())
    for index, widget in enumerate(items):
        if widget is None:
            continue
        layout.addWidget(widget)
        if stretch_last and index == len(items) - 1:
            layout.addStretch(1)
    return layout


def ensure_rtl_tree(root):
    """Compatibility alias used by screens before attaching sub-widgets."""
    return apply_physical_rtl(root, recursive=True)


__all__ = [
    "configure_application_rtl", "apply_physical_rtl", "mark_physical_ltr",
    "align_label_right", "align_label_center", "align_input_right", "align_button_right", "set_physical_button_text", "align_table_right",
    "mark_horizontal_layout_host_ltr", "set_physical_rtl_row", "add_rtl_row", "ensure_rtl_tree",
]
