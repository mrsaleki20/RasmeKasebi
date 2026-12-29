"""Strict Qt 5 compatibility layer for the Windows 7-capable UI build.

The supported UI stack is PySide2 5.15.2.1 / Qt 5.15.2 on CPython 3.8.
Do not silently fall back to Qt 6 or another binding: that could make the
preview work on a modern PC while failing on the Windows 7 target.
"""

try:
    from PySide2.QtCore import Qt, QSize, QDate, QTimer, QObject, Signal
    from PySide2.QtGui import QFont, QFontDatabase, QPixmap, QColor, QPainter, QPen, QBrush
    from PySide2.QtWidgets import (
        QApplication, QMainWindow, QWidget, QDialog, QFrame, QLabel, QPushButton, QCheckBox,
        QVBoxLayout, QHBoxLayout, QGridLayout, QBoxLayout, QScrollArea, QTableWidget,
        QTableWidgetItem, QHeaderView, QAbstractItemView, QLineEdit,
        QComboBox, QTextEdit, QPlainTextEdit, QSizePolicy, QSpacerItem, QFileDialog,
        QMessageBox, QStatusBar, QProgressBar, QStackedWidget, QToolButton,
    )
    import PySide2
except ImportError as exc:
    raise ImportError(
        "رابط Qt رسم کاسبی فقط با PySide2 نسخهٔ 5.15.2.1 اجرا می‌شود. "
        "برای مسیر سازگار با Windows 7 از Python 3.8 و فایل آماده‌سازی همین بسته استفاده کنید."
    ) from exc

QT_BINDING = "PySide2"
QT_VERSION = getattr(PySide2, "__version__", "5.15.2.1")


def qt_enum(group_name, member_name, legacy_name=None):
    """Resolve a Qt 5 enum using its legacy public name."""
    legacy_name = legacy_name or member_name
    value = getattr(Qt, legacy_name, None)
    if value is not None:
        return value
    group = getattr(Qt, group_name, None)
    if group is not None:
        return getattr(group, member_name)
    raise AttributeError("Qt 5 enum not found: {}.{}".format(group_name, member_name))


def owner_enum(owner, group_name, member_name, legacy_name=None):
    """Resolve a widget enum using its Qt 5 public name."""
    legacy_name = legacy_name or member_name
    value = getattr(owner, legacy_name, None)
    if value is not None:
        return value
    group = getattr(owner, group_name, None)
    if group is not None:
        return getattr(group, member_name)
    raise AttributeError("Qt 5 widget enum not found: {}.{}".format(group_name, member_name))


RIGHT_TO_LEFT = qt_enum("LayoutDirection", "RightToLeft")
LEFT_TO_RIGHT = qt_enum("LayoutDirection", "LeftToRight")
ALIGN_RIGHT = qt_enum("AlignmentFlag", "AlignRight")
WINDOW_MAXIMIZED = qt_enum("WindowState", "WindowMaximized")
ALIGN_LEFT = qt_enum("AlignmentFlag", "AlignLeft")
ALIGN_CENTER = qt_enum("AlignmentFlag", "AlignHCenter")
ALIGN_VCENTER = qt_enum("AlignmentFlag", "AlignVCenter")
ALIGN_ABSOLUTE = qt_enum("AlignmentFlag", "AlignAbsolute")
WA_TRANSPARENT_FOR_MOUSE_EVENTS = qt_enum("WidgetAttribute", "WA_TransparentForMouseEvents")
HORIZONTAL_RIGHT_TO_LEFT = owner_enum(QBoxLayout, "Direction", "RightToLeft")
ALIGN_TOP = qt_enum("AlignmentFlag", "AlignTop")
POINTING_HAND_CURSOR = qt_enum("CursorShape", "PointingHandCursor")
KEEP_ASPECT_RATIO = qt_enum("AspectRatioMode", "KeepAspectRatio")
SMOOTH_TRANSFORMATION = qt_enum("TransformationMode", "SmoothTransformation")
SCROLLBAR_ALWAYS_OFF = qt_enum("ScrollBarPolicy", "ScrollBarAlwaysOff")
NO_EDIT_TRIGGERS = owner_enum(QAbstractItemView, "EditTrigger", "NoEditTriggers")
SELECT_ROWS = owner_enum(QAbstractItemView, "SelectionBehavior", "SelectRows")
SINGLE_SELECTION = owner_enum(QAbstractItemView, "SelectionMode", "SingleSelection")
STRETCH = owner_enum(QHeaderView, "ResizeMode", "Stretch")
INTERACTIVE = owner_enum(QHeaderView, "ResizeMode", "Interactive")
RESIZE_TO_CONTENTS = owner_enum(QHeaderView, "ResizeMode", "ResizeToContents")
FRAME_STYLED_PANEL = owner_enum(QFrame, "Shape", "StyledPanel")
FRAME_NO_FRAME = owner_enum(QFrame, "Shape", "NoFrame")
MESSAGE_YES = owner_enum(QMessageBox, "StandardButton", "Yes")
MESSAGE_NO = owner_enum(QMessageBox, "StandardButton", "No")


def execute_dialog(dialog):
    """Execute a modal dialog using the Qt 5-compatible method name."""
    runner = getattr(dialog, "exec_", None) or getattr(dialog, "exec", None)
    if not callable(runner):
        raise RuntimeError("روش اجرای پنجرهٔ محاوره‌ای Qt پیدا نشد")
    return runner()


__all__ = [
    "QT_BINDING", "QT_VERSION", "qt_enum", "Qt", "QSize", "QDate", "QTimer", "QObject", "Signal",
    "QFont", "QFontDatabase", "QPixmap", "QColor", "QPainter", "QPen", "QBrush",
    "QApplication", "QMainWindow", "QWidget", "QDialog", "QFrame", "QLabel", "QPushButton", "QCheckBox",
    "QVBoxLayout", "QHBoxLayout", "QGridLayout", "QBoxLayout", "QScrollArea", "QTableWidget",
    "QTableWidgetItem", "QHeaderView", "QAbstractItemView", "QLineEdit", "QComboBox",
    "QTextEdit", "QPlainTextEdit", "QSizePolicy", "QSpacerItem", "QFileDialog", "QMessageBox", "QStatusBar",
    "QProgressBar", "QStackedWidget", "QToolButton", "RIGHT_TO_LEFT", "LEFT_TO_RIGHT",
    "ALIGN_RIGHT", "ALIGN_LEFT", "ALIGN_CENTER", "ALIGN_VCENTER", "ALIGN_ABSOLUTE", "ALIGN_TOP",
    "WINDOW_MAXIMIZED",
    "HORIZONTAL_RIGHT_TO_LEFT", "WA_TRANSPARENT_FOR_MOUSE_EVENTS", "NO_EDIT_TRIGGERS", "SELECT_ROWS",
    "SINGLE_SELECTION", "STRETCH", "INTERACTIVE", "RESIZE_TO_CONTENTS", "FRAME_STYLED_PANEL", "FRAME_NO_FRAME",
    "MESSAGE_YES", "MESSAGE_NO", "execute_dialog", "POINTING_HAND_CURSOR", "KEEP_ASPECT_RATIO",
    "SMOOTH_TRANSFORMATION", "SCROLLBAR_ALWAYS_OFF", "owner_enum",
]
