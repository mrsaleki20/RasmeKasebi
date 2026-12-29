"""Shared, data-safe Qt display-language bridge for the Rasme Kasebi UI."""

from rasme_kasebi_persian.ui.language_style import (
    LANGUAGE_STYLE_FORMAL,
    LANGUAGE_STYLE_CASUAL,
    LANGUAGE_STYLES,
    LanguageStyleStore,
    normalize_language_style,
    set_language_style,
    get_language_style,
    translate_caption,
    translate_messagebox_caption,
)


def register_static_caption(widget, source_text, setter="setText"):
    """Register a fixed UI caption; never register names or record values here."""
    if widget is None or not isinstance(source_text, str) or not source_text:
        return widget
    bindings = dict(getattr(widget, "_rasme_language_static_bindings", {}) or {})
    bindings[str(setter)] = source_text
    widget._rasme_language_static_bindings = bindings
    apply_registered_caption(widget, setter, source_text)
    return widget


def register_static_window_title(window, source_text):
    return register_static_caption(window, source_text, setter="setWindowTitle")


def register_static_placeholder(widget, source_text):
    return register_static_caption(widget, source_text, setter="setPlaceholderText")


def register_static_combo_items(combo, source_items=None):
    """Translate explicitly-designated static combo captions while preserving itemData."""
    if combo is None:
        return combo
    if source_items is None:
        source_items = [combo.itemText(index) for index in range(combo.count())]
    combo._rasme_language_static_items = tuple(str(value or "") for value in source_items)
    apply_registered_combo_items(combo)
    return combo


def register_static_table_headers(table, source_headers):
    if table is None:
        return table
    table._rasme_language_static_headers = tuple(str(value or "") for value in source_headers)
    apply_registered_table_headers(table)
    return table


def apply_registered_caption(widget, setter, source_text):
    setter_fn = getattr(widget, setter, None)
    if callable(setter_fn):
        setter_fn(translate_caption(source_text))


def apply_registered_combo_items(combo):
    source_items = getattr(combo, "_rasme_language_static_items", None)
    if source_items is None:
        return
    if len(source_items) != combo.count():
        # Do not silently map a stale display schema onto newly loaded data.
        return
    for index, source_text in enumerate(source_items):
        combo.setItemText(index, translate_caption(source_text))


def apply_registered_table_headers(table):
    headers = getattr(table, "_rasme_language_static_headers", None)
    if headers is None:
        return
    if table.columnCount() != len(headers):
        return
    from .qt_compat import QTableWidgetItem
    for index, source_text in enumerate(headers):
        item = table.horizontalHeaderItem(index)
        if item is None:
            item = QTableWidgetItem()
            table.setHorizontalHeaderItem(index, item)
        item.setText(translate_caption(source_text))


def apply_qt_language_style(root, style=None):
    """Refresh only explicitly registered static captions below a Qt root."""
    target = normalize_language_style(style or get_language_style())
    set_language_style(target)
    widgets = [root]
    finder = getattr(root, "findChildren", None)
    if callable(finder):
        try:
            from .qt_compat import QWidget
            widgets.extend(finder(QWidget))
        except Exception:
            pass
    seen = set()
    for widget in widgets:
        if widget is None or id(widget) in seen:
            continue
        seen.add(id(widget))
        for setter, source_text in dict(
            getattr(widget, "_rasme_language_static_bindings", {}) or {}
        ).items():
            apply_registered_caption(widget, setter, source_text)
        apply_registered_combo_items(widget)
        apply_registered_table_headers(widget)
    return target


_QT_DIALOG_TRANSLATION_INSTALLED = False

def install_qt_dialog_translation():
    """Translate only the title and file-type descriptions of Qt file dialogs."""
    global _QT_DIALOG_TRANSLATION_INSTALLED
    if _QT_DIALOG_TRANSLATION_INSTALLED:
        return
    from .qt_compat import QFileDialog

    def localized_filter(value):
        text = str(value or "")
        marker = text.find(" (")
        if marker < 0:
            return translate_caption(text)
        return translate_caption(text[:marker]) + text[marker:]

    for name in ("getOpenFileName", "getOpenFileNames", "getSaveFileName", "getExistingDirectory"):
        original = getattr(QFileDialog, name, None)
        if not callable(original) or getattr(original, "_rasme_language_style_wrapper", False):
            continue
        def make_wrapper(function):
            def wrapped(*args, **kwargs):
                args = list(args)
                # PySide signatures: parent, caption, directory, filter, selectedFilter, options.
                if len(args) > 1 and args[1]:
                    args[1] = translate_caption(args[1])
                if len(args) > 3 and isinstance(args[3], str) and args[3]:
                    args[3] = ";;".join(localized_filter(part) for part in args[3].split(";;"))
                if "caption" in kwargs and kwargs["caption"]:
                    kwargs["caption"] = translate_caption(kwargs["caption"])
                if "filter" in kwargs and kwargs["filter"]:
                    kwargs["filter"] = ";;".join(
                        localized_filter(part) for part in str(kwargs["filter"]).split(";;")
                    )
                return function(*args, **kwargs)
            wrapped._rasme_language_style_wrapper = True
            return wrapped
        setattr(QFileDialog, name, staticmethod(make_wrapper(original)))
    _QT_DIALOG_TRANSLATION_INSTALLED = True


_QT_MESSAGEBOX_TRANSLATION_INSTALLED = False
_QT_MESSAGEBOX_EVENT_FILTER = None
_QT_MESSAGEBOX_EVENT_FILTER_INSTALLED = False


def _install_qt_messagebox_event_filter():
    """Localize standard QMessageBox buttons and isolate mixed RTL/LTR text."""
    global _QT_MESSAGEBOX_EVENT_FILTER, _QT_MESSAGEBOX_EVENT_FILTER_INSTALLED
    try:
        from PySide2.QtCore import QObject, QEvent
        from .qt_compat import QApplication, QMessageBox, RIGHT_TO_LEFT
        from rasme_kasebi_persian.ui.global_messagebox_policy import format_rtl_dialog_text
    except Exception:
        return False

    application = QApplication.instance()
    if application is None:
        return False
    if _QT_MESSAGEBOX_EVENT_FILTER_INSTALLED:
        return True

    button_labels = (
        ("Ok", "تأیید"), ("Yes", "بله"), ("No", "خیر"),
        ("Cancel", "انصراف"), ("Close", "بستن"), ("Save", "ذخیره"),
        ("SaveAll", "ذخیرهٔ همه"), ("Discard", "صرف‌نظر"),
        ("Apply", "اعمال"), ("Reset", "بازنشانی"),
        ("RestoreDefaults", "بازگرداندن پیش‌فرض‌ها"),
        ("Retry", "تلاش دوباره"), ("Ignore", "نادیده گرفتن"),
        ("Abort", "توقف عملیات"), ("Open", "بازکردن"),
        ("Help", "راهنما"), ("YesToAll", "بله به همه"),
        ("NoToAll", "خیر به همه"), ("NoButton", ""),
    )

    class _RasmeMessageBoxEventFilter(QObject):
        def eventFilter(self, watched, event):
            try:
                if event.type() == QEvent.Show and isinstance(watched, QMessageBox):
                    watched.setLayoutDirection(RIGHT_TO_LEFT)
                    title = str(watched.windowTitle() or "")
                    text = str(watched.text() or "")
                    if title:
                        watched.setWindowTitle(format_rtl_dialog_text(title, separate_identifiers=False))
                    if text:
                        watched.setText(format_rtl_dialog_text(text))
                    informative = str(watched.informativeText() or "")
                    if informative:
                        watched.setInformativeText(format_rtl_dialog_text(informative))
                    details = str(watched.detailedText() or "")
                    if details:
                        watched.setDetailedText(format_rtl_dialog_text(details))
                    for enum_name, label in button_labels:
                        enum_value = getattr(QMessageBox, enum_name, None)
                        if enum_value is None:
                            continue
                        button = watched.button(enum_value)
                        if button is not None and label:
                            button.setText(label)
                            button.setLayoutDirection(RIGHT_TO_LEFT)
            except Exception:
                # Display localization must never prevent an alert from opening.
                pass
            return False

    _QT_MESSAGEBOX_EVENT_FILTER = _RasmeMessageBoxEventFilter(application)
    application.installEventFilter(_QT_MESSAGEBOX_EVENT_FILTER)
    _QT_MESSAGEBOX_EVENT_FILTER_INSTALLED = True
    return True


def install_qt_messagebox_translation():
    """Translate captions and localize all standard Qt message-box buttons."""
    global _QT_MESSAGEBOX_TRANSLATION_INSTALLED
    if not _QT_MESSAGEBOX_TRANSLATION_INSTALLED:
        from .qt_compat import QMessageBox
        for name in ("information", "warning", "critical", "question", "about"):
            original = getattr(QMessageBox, name, None)
            if not callable(original) or getattr(original, "_rasme_language_style_wrapper", False):
                continue
            def make_wrapper(function):
                def wrapped(*args, **kwargs):
                    args = list(args)
                    # Static QMessageBox methods accept (parent, title, text, ...).
                    if len(args) > 1 and args[1] is not None:
                        args[1] = translate_messagebox_caption(args[1])
                    if len(args) > 2 and args[2] is not None:
                        args[2] = translate_messagebox_caption(args[2])
                    if "title" in kwargs and kwargs["title"] is not None:
                        kwargs["title"] = translate_messagebox_caption(kwargs["title"])
                    if "text" in kwargs and kwargs["text"] is not None:
                        kwargs["text"] = translate_messagebox_caption(kwargs["text"])
                    return function(*args, **kwargs)
                wrapped._rasme_language_style_wrapper = True
                return wrapped
            setattr(QMessageBox, name, staticmethod(make_wrapper(original)))
        _QT_MESSAGEBOX_TRANSLATION_INSTALLED = True
    # This is retried on each explicit installation so a call made before the
    # QApplication exists does not suppress later installation.
    _install_qt_messagebox_event_filter()


_QT_STATUSBAR_TRANSLATION_INSTALLED = False

def install_qt_statusbar_translation():
    """Translate only allowlisted source-authored status-bar messages."""
    global _QT_STATUSBAR_TRANSLATION_INSTALLED
    if _QT_STATUSBAR_TRANSLATION_INSTALLED:
        return
    from .qt_compat import QStatusBar
    original = getattr(QStatusBar, "showMessage", None)
    if callable(original) and not getattr(original, "_rasme_language_style_wrapper", False):
        def wrapped(status_bar, message, *args, **kwargs):
            safe_message = translate_messagebox_caption(message)
            return original(status_bar, safe_message, *args, **kwargs)
        wrapped._rasme_language_style_wrapper = True
        QStatusBar.showMessage = wrapped
    _QT_STATUSBAR_TRANSLATION_INSTALLED = True

def translate_qt_message(title, message):
    """Translate source-authored templates only, preserving runtime values."""
    return (
        translate_messagebox_caption(str(title or "")),
        translate_messagebox_caption(str(message or "")),
    )


__all__ = [
    "LANGUAGE_STYLE_FORMAL", "LANGUAGE_STYLE_CASUAL", "LANGUAGE_STYLES",
    "LanguageStyleStore", "normalize_language_style", "set_language_style",
    "get_language_style", "translate_caption", "register_static_caption",
    "register_static_window_title", "register_static_placeholder",
    "register_static_combo_items", "register_static_table_headers",
    "apply_qt_language_style", "translate_qt_message", "install_qt_dialog_translation",
    "install_qt_messagebox_translation", "install_qt_statusbar_translation",
]
