"""Start Rasme Kasebi and persist actionable startup diagnostics on failure."""
import os
import sys
import traceback
import platform
import sqlite3
import faulthandler
import subprocess
import shutil
from datetime import datetime

try:
    faulthandler.enable()
except Exception:
    pass

# Resolve the bundled source tree from this file, not from the caller's current
# directory. This is important for Windows shortcuts and double-click launches.
_APP_ROOT = (
    os.path.dirname(os.path.abspath(sys.executable))
    if getattr(sys, "frozen", False)
    else os.path.abspath(os.path.dirname(__file__))
)
_SRC_ROOT = os.path.join(_APP_ROOT, "src")
if os.path.isdir(_SRC_ROOT):
    # The archive also carries a legacy top-level package directory.  Always
    # prioritize the current src tree, even when it is already present later
    # in sys.path through PYTHONPATH; otherwise Python may import stale files.
    try:
        sys.path.remove(_SRC_ROOT)
    except ValueError:
        pass
    sys.path.insert(0, _SRC_ROOT)


def _startup_log_path():
    configured = os.environ.get("RASME_STARTUP_LOG")
    if configured:
        return configured
    temp_dir = os.environ.get("TEMP") or os.environ.get("TMP") or os.getcwd()
    return os.path.join(temp_dir, "RasmeKasebi_Startup_Diagnostics.txt")


def _write_startup_log(message):
    path = _startup_log_path()
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("[{}] {}\n".format(datetime.now().isoformat(), message))
        return path
    except Exception:
        # Last-resort fallback for locked or unavailable TEMP/LOCALAPPDATA paths.
        fallback = os.path.join(os.getcwd(), "STARTUP_DIAGNOSTICS.txt")
        try:
            with open(fallback, "a", encoding="utf-8") as handle:
                handle.write("[{}] {}\n".format(datetime.now().isoformat(), message))
            return fallback
        except Exception:
            return ""


def _ensure_commercial_background_task():
    """Install/refresh one idempotent Windows task for the persistent Bale worker in commercial builds."""
    if os.name != "nt":
        return False
    try:
        from rasme_kasebi_persian.build_policy import BUILD_CHANNEL
        if BUILD_CHANNEL != "commercial":
            return False
        installer = os.path.join(_APP_ROOT, "INSTALL_BALE_BACKGROUND.vbs")
        if not os.path.isfile(installer):
            _write_startup_log("Background worker installer missing; app continues without auto-worker installation.")
            return False
        windir = os.environ.get("WINDIR", r"C:\Windows")
        cscript = os.path.join(windir, "System32", "cscript.exe")
        if not os.path.isfile(cscript):
            cscript = shutil.which("cscript.exe") or shutil.which("cscript")
        if not cscript:
            _write_startup_log("Windows Script Host cscript.exe unavailable; background worker was not auto-installed.")
            return False
        kwargs = {
            "cwd": _APP_ROOT,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "universal_newlines": True,
            "timeout": 35,
        }
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        result = subprocess.run([cscript, "//Nologo", installer], **kwargs)
        output = (result.stdout or "").strip()
        _write_startup_log(
            "Commercial Bale worker task installer exit={}; output={}".format(
                result.returncode, output[-1200:] if output else "(no output)"
            )
        )
        return result.returncode == 0
    except Exception as exc:
        _write_startup_log("Commercial Bale worker auto-install failed; desktop app will continue. {}: {}".format(
            type(exc).__name__, str(exc)[:400]))
        return False


def _show_startup_error(root, detail, log_path):
    message = (
        "برنامه هنگام راه‌اندازی با خطا متوقف شد.\n\n"
        "گزارش خطا در این مسیر ذخیره شده است:\n{}\n\n"
        "لطفاً فایل گزارش را برای پشتیبانی ارسال کنید."
    ).format(log_path or "مسیر گزارش در دسترس نیست")
    try:
        from tkinter import messagebox
        messagebox.showerror("خطای راه‌اندازی رسم کاسبی", message, parent=root)
    except Exception:
        try:
            sys.stderr.write(message + "\n" + detail + "\n")
        except Exception:
            pass


def main():
    root = None
    _write_startup_log("Startup entry reached; Python {}".format(sys.version.replace("\n", " ")))
    _write_startup_log("Executable: {}".format(sys.executable))
    _write_startup_log("Platform: {}".format(platform.platform()))
    _write_startup_log("Architecture: {}".format(platform.architecture()[0]))
    _write_startup_log("SQLite runtime: {}".format(sqlite3.sqlite_version))
    _write_startup_log("Working directory: {}".format(os.getcwd()))
    try:
        import tkinter as tk
        _write_startup_log("Imported tkinter successfully")

        root = tk.Tk()
        # Install Persian RTL-safe message boxes before importing the application
        # controller so startup and runtime alerts share the same button labels.
        try:
            import rasme_kasebi_persian.ui.global_messagebox_policy as messagebox_policy_module
            from rasme_kasebi_persian.ui.global_messagebox_policy import (
                MESSAGE_RENDERER_BUILD, install_global_messagebox_policy,
            )
            install_global_messagebox_policy(root)
            root._rasme_message_renderer_build = MESSAGE_RENDERER_BUILD
            _write_startup_log("Global message-box renderer active: {}".format(MESSAGE_RENDERER_BUILD))
            _write_startup_log("Global message-box renderer module: {}".format(
                os.path.abspath(messagebox_policy_module.__file__)))
        except Exception as messagebox_policy_error:
            _write_startup_log("Global message-box policy was not installed: {}".format(messagebox_policy_error))
        _write_startup_log("Tcl/Tk runtime: Tcl {} / Tk {}".format(
            root.tk.call("info", "patchlevel"), tk.TkVersion))
        _write_startup_log("Created Tk root window successfully")
        try:
            from rasme_shared_core.diagnostics import (
                configure_diagnostics, install_tk_diagnostics, log_event,
            )
            diagnostic_path = configure_diagnostics()
            install_tk_diagnostics(root)
            _write_startup_log("Application-wide diagnostic log: {}".format(diagnostic_path or "unavailable"))
            log_event("application", "startup", source="run_rasme")
        except Exception:
            _write_startup_log("Global diagnostic initialization failed; startup will continue.\n{}".format(
                traceback.format_exc()))
        _write_startup_log("Setting application window title")
        root.title("رسم کاسبی")
        _write_startup_log("Application window title set")

        _write_startup_log("Importing font configuration module")
        from rasme_kasebi_persian.ui.font_loader import configure_application_fonts
        _write_startup_log("Font configuration module imported")
        _write_startup_log("Starting safe font configuration")
        font_status = configure_application_fonts(root, progress_callback=_write_startup_log)
        _write_startup_log("Font configuration completed: {}".format(font_status.get("family", "unknown")))

        _write_startup_log("Importing application controller")
        from rasme_kasebi_persian.application.app_controller import ApplicationController
        _write_startup_log("Application controller module imported")
        _write_startup_log("Initializing application services and databases")
        app = ApplicationController(root, font_family=font_status["family"])
        # Keep a strong reference for the full lifetime of the Tk event loop.
        root._rasme_application_controller = app
        _write_startup_log("Application controller initialized successfully")
        # The task is created on first successful launch in a commercial install.
        # The installer is idempotent, so subsequent launches do not restart a
        # worker that is already running. Development preview never auto-installs it.
        _ensure_commercial_background_task()

        if font_status["available"]:
            root.title("رسم کاسبی | فونت وزیرمتن فعال است")
        else:
            root.title("رسم کاسبی | فونت جایگزین")

        _write_startup_log("Entering Tk main loop")
        root.mainloop()
        _write_startup_log("Tk main loop exited normally")
    except Exception:
        detail = traceback.format_exc()
        log_path = _write_startup_log("STARTUP FAILURE\n{}".format(detail))
        _show_startup_error(root, detail, log_path)
        raise


if __name__ == "__main__":
    main()
