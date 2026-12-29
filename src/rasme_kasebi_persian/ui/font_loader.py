"""Configure Tk fonts while avoiding fragile Windows font enumeration.

If Vazirmatn is missing from both the app package and Windows, the application
tries to fetch the pinned official font into per-user application data and
register it privately for this process.  If that cannot be done, Tahoma remains
the safe Persian-capable fallback.
"""
from pathlib import Path
import sys
import tkinter.font as tkfont
from tkinter import ttk

from rasme_kasebi_persian.ui.font_asset import (
    ensure_vazirmatn_font, resolve_vazirmatn_font_path,
)

FONT_FAMILY = "Vazirmatn"
FONT_RELATIVE_PATH = Path("assets") / "fonts" / "Vazirmatn-Regular.ttf"


def bundled_font_path():
    """Return the available packaged or per-user cached Vazirmatn path."""
    return resolve_vazirmatn_font_path()


def _register_private_windows_font(font_path):
    """Register a TTF in this process without synchronously broadcasting WM_FONTCHANGE.

    SendMessage(HWND_BROADCAST, WM_FONTCHANGE, ...) waits for every top-level
    window to process the message. On some Windows 7 desktops that can block
    the application startup indefinitely (for example, if another application
    has a hung message loop). PostMessage queues the notification instead and
    returns immediately.
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        gdi32 = ctypes.windll.gdi32
        add_font = gdi32.AddFontResourceExW
        add_font.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
        add_font.restype = ctypes.c_int
        loaded = add_font(str(font_path), 0x10, None)  # FR_PRIVATE
        if loaded:
            try:
                user32 = ctypes.windll.user32
                post_message = user32.PostMessageW
                post_message.argtypes = [
                    ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t,
                ]
                post_message.restype = ctypes.c_int
                # HWND_BROADCAST / WM_FONTCHANGE. This is intentionally
                # asynchronous: never wait for unrelated desktop windows.
                post_message(ctypes.c_void_p(0xFFFF), 0x001D, 0, 0)
            except (AttributeError, OSError, TypeError):
                # The font resource is already registered for this process.
                # A failed optional notification must not block startup.
                pass
            return True
    except (AttributeError, OSError, TypeError):
        return False
    return False


def _windows_vazirmatn_installed():
    """Check the Windows Fonts registry instead of asking Tk to enumerate fonts.

    Reading the registry is lightweight and avoids a known fragile Tk/GDI font
    enumeration path on older Windows installations.
    """
    if sys.platform != "win32":
        return False
    try:
        import winreg
    except ImportError:
        return False

    registry_path = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        key = None
        try:
            key = winreg.OpenKey(hive, registry_path)
            index = 0
            while True:
                try:
                    value_name, _value_data, _value_type = winreg.EnumValue(key, index)
                except OSError:
                    break
                if FONT_FAMILY.casefold() in str(value_name).casefold():
                    return True
                index += 1
        except OSError:
            continue
        finally:
            if key is not None:
                try:
                    winreg.CloseKey(key)
                except OSError:
                    pass
    return False


def _progress(callback, message):
    if callback is not None:
        try:
            callback("Font setup: {}".format(message))
        except Exception:
            pass


def configure_application_fonts(root, progress_callback=None):
    """Configure fonts safely and return a status dictionary.

    On Windows 7 this function deliberately avoids ``tkfont.families(root)``;
    that call can block on damaged or unusual system font configurations.
    """
    _progress(progress_callback, "checking optional application font")
    path = bundled_font_path()
    registered = False
    if path.is_file():
        _progress(progress_callback, "registering the available private font")
        registered = _register_private_windows_font(path)
        _progress(progress_callback, "private font registration finished")

    # Do not silently settle on Tahoma just because the clean source ZIP omits
    # binary fonts.  On Windows, acquire the pinned official font for the
    # current user and register it only for this process when it is missing.
    if not registered and not _windows_vazirmatn_installed() and sys.platform == "win32":
        downloaded_path = ensure_vazirmatn_font(progress_callback=progress_callback)
        if downloaded_path is not None and downloaded_path.is_file():
            path = downloaded_path
            _progress(progress_callback, "registering downloaded Vazirmatn font")
            registered = _register_private_windows_font(path)
            _progress(progress_callback, "downloaded font registration finished")

    available = registered or _windows_vazirmatn_installed()

    if available:
        family = FONT_FAMILY
    else:
        # Keep the app usable if Vazirmatn is not installed. Tahoma supports
        # Persian text and is available on the supported Windows baseline.
        family = "Tahoma" if sys.platform == "win32" else "TkDefaultFont"

    _progress(progress_callback, "selected font {}".format(family))
    root.option_add("*Font", (family, 9))
    root.option_add("*Listbox.font", (family, 9))
    root.option_add("*TCombobox*Listbox.font", (family, 9))
    root.option_add("*TCombobox*Listbox.justify", "right")
    _progress(progress_callback, "Tk option defaults applied")

    # RTL defaults are important, but a failure in optional font styling must
    # not leave the entire application unable to open. The diagnostic log
    # distinguishes a skipped style step from a successful one.
    try:
        from rasme_kasebi_persian.ui.rtl_layout import install_global_rtl_layout
        install_global_rtl_layout(root)
        _progress(progress_callback, "global RTL defaults installed")
    except Exception as exc:
        _progress(progress_callback, "RTL default hook warning: {}".format(exc))

    try:
        style = ttk.Style(root)
        style.configure(".", font=(family, 9))
        style.configure("TButton", font=(family, 9))
        style.configure("TEntry", font=(family, 9))
        style.configure("TCombobox", font=(family, 9))
        style.configure("TNotebook.Tab", font=(family, 9))
        style.configure("Treeview", font=(family, 8), rowheight=23)
        style.configure("Treeview.Heading", font=(family, 9, "bold"))
        _progress(progress_callback, "ttk styles applied")
    except Exception as exc:
        _progress(progress_callback, "ttk styling warning: {}".format(exc))

    for name, size in (
        ("TkDefaultFont", 9), ("TkTextFont", 9), ("TkMenuFont", 9),
        ("TkHeadingFont", 10), ("TkCaptionFont", 9),
        ("TkSmallCaptionFont", 8), ("TkIconFont", 9),
        ("TkTooltipFont", 9),
    ):
        try:
            tkfont.nametofont(name, root=root).configure(family=family, size=size)
        except Exception:
            pass

    _progress(progress_callback, "font configuration completed")
    return {
        "family": family,
        "available": available,
        "registered_private": registered,
        "font_path": str(path),
    }
