"""Application-wide, privacy-conscious diagnostic logging (Python 3.8+)."""
import functools
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import traceback
import uuid

_LOGGER_NAME = "rasme.diagnostics"
_LOGGER = logging.getLogger(_LOGGER_NAME)
_LOGGER.setLevel(logging.INFO)
_LOGGER.propagate = False
_LOCK = threading.RLock()
_FILE_HANDLER = None
_LOG_PATH = ""
_TK_REGISTER_PATCHED = False
_EXCEPTION_HOOKS_INSTALLED = False
_SLOW_CALLBACK_MS = 750
_STUCK_CALLBACK_MS = 2000
_CALLBACK_STORM_PER_SECOND = 180
_SAFE_CONTEXT_KEYS = {
    "area", "action", "event", "operation", "callback", "error_id", "duration_ms",
    "row_count", "count", "page", "status", "kind", "thread", "method",
    "database_alias", "phase", "source", "version", "elapsed_ms", "frequency",
}
_SECRET_PATTERNS = (
    (re.compile(r"(?i)(token|secret|password|api[_ -]?key|authorization)\s*[:=]\s*([^\s,;]+)"), r"\1=[REDACTED]"),
    (re.compile(r"(?i)\bBearer\s+[^\s,;]+"), "Bearer [REDACTED]"),
    (re.compile(r"\b\d{10,16}\b"), "[REDACTED-NUMBER]"),
    (re.compile(r"\b(?:\+?98|0098|0)?9\d{9}\b"), "[REDACTED-PHONE]"),
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "[REDACTED-ID]"),
)


def _redact(value, limit=320):
    text = str(value if value is not None else "")
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    text = re.sub(r"[\r\n\t]+", " ", text)
    return text[:limit]


def _safe_context(context):
    safe = {}
    for key, value in (context or {}).items():
        name = str(key or "").strip().lower()
        if name not in _SAFE_CONTEXT_KEYS or value is None:
            continue
        if isinstance(value, (int, float, bool)):
            safe[name] = value
        else:
            safe[name] = _redact(value, 120)
    return safe


def _default_log_directory():
    override = os.environ.get("RASME_DIAGNOSTICS_DIR")
    if override:
        return override
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return os.path.join(local_app_data, "RasmeKasebi", "logs")
    app_data = os.environ.get("APPDATA")
    if app_data:
        return os.path.join(app_data, "RasmeKasebi", "logs")
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg:
        return os.path.join(xdg, "rasme-kasebi", "logs")
    return os.path.join(tempfile.gettempdir(), "RasmeKasebi", "logs")


def configure_diagnostics(data_directory=None, log_filename="rasme_diagnostics.log"):
    """Configure a small rotating log; returns the exact path for support use."""
    global _FILE_HANDLER, _LOG_PATH
    override_dir = os.environ.get("RASME_DIAGNOSTICS_DIR")
    if override_dir:
        log_directory = override_dir
    elif data_directory and str(data_directory).strip() not in ("", ":memory:"):
        log_directory = os.path.join(os.path.abspath(str(data_directory)), "logs")
    else:
        log_directory = _default_log_directory()
    try:
        os.makedirs(log_directory, exist_ok=True)
        filename = os.path.basename(str(log_filename or "rasme_diagnostics.log"))
        path = os.path.join(log_directory, filename)
        with _LOCK:
            if _LOG_PATH == path and _FILE_HANDLER is not None:
                return _LOG_PATH
            handler = RotatingFileHandler(
                path, maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8",
            )
            handler.setFormatter(logging.Formatter(
                "%(asctime)s %(levelname)s %(name)s [%(threadName)s] %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            ))
            handler.setLevel(logging.INFO)
            if _FILE_HANDLER is not None:
                try:
                    _LOGGER.removeHandler(_FILE_HANDLER)
                    _FILE_HANDLER.close()
                except Exception:
                    pass
            _LOGGER.addHandler(handler)
            _FILE_HANDLER = handler
            _LOG_PATH = path
        log_event("diagnostics", "logging_configured", source="rotating_file")
        return path
    except Exception:
        # Avoid taking the application down if the normal profile directory is read-only.
        fallback = os.path.join(tempfile.gettempdir(), "RasmeKasebi", "logs")
        try:
            os.makedirs(fallback, exist_ok=True)
            filename = os.path.basename(str(log_filename or "rasme_diagnostics.log"))
            path = os.path.join(fallback, filename)
            with _LOCK:
                if _LOG_PATH == path and _FILE_HANDLER is not None:
                    return _LOG_PATH
                handler = RotatingFileHandler(path, maxBytes=2 * 1024 * 1024,
                                              backupCount=5, encoding="utf-8")
                handler.setFormatter(logging.Formatter(
                    "%(asctime)s %(levelname)s %(name)s [%(threadName)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S",
                ))
                if _FILE_HANDLER is not None:
                    try:
                        _LOGGER.removeHandler(_FILE_HANDLER)
                        _FILE_HANDLER.close()
                    except Exception:
                        pass
                _LOGGER.addHandler(handler)
                _FILE_HANDLER, _LOG_PATH = handler, path
            return path
        except Exception:
            return ""


def get_diagnostics_log_path():
    return _LOG_PATH


def log_event(area, action, level=logging.INFO, **context):
    """Write an event using an allow-list; never log arbitrary business payloads."""
    if not _LOGGER.handlers:
        configure_diagnostics()
    details = _safe_context(context)
    fields = ["area={}".format(_redact(area, 80)), "action={}".format(_redact(action, 100))]
    for key in sorted(details):
        fields.append("{}={}".format(key, details[key]))
    try:
        _LOGGER.log(level, " ".join(fields))
    except Exception:
        pass


def _exception_frames(tb):
    try:
        frames = traceback.extract_tb(tb) if tb else []
        return " <- ".join("{}:{}:{}".format(os.path.basename(item.filename), item.lineno, item.name)
                           for item in frames[-12:])
    except Exception:
        return "frames unavailable"


def log_exception(area, action, exc_type=None, exc_value=None, exc_traceback=None, error_id=None):
    """Log a safe exception summary with frame locations, without local payloads."""
    try:
        if exc_type is None:
            exc_type, exc_value, exc_traceback = sys.exc_info()
        if not _LOGGER.handlers:
            configure_diagnostics()
        ident = str(error_id or uuid.uuid4().hex[:8])
        type_name = getattr(exc_type, "__name__", str(exc_type or "Exception"))
        message = _redact(exc_value, 280)
        frames = _exception_frames(exc_traceback)
        log_event(area, action, level=logging.ERROR, error_id=ident,
                  kind=type_name, source=message, method=frames)
        return ident
    except Exception:
        return str(error_id or "unknown")


def diagnostic_timed(area, action=None, threshold_ms=200):
    """Decorator that logs start, slow completion and failure of critical operations."""
    def decorate(function):
        operation_name = str(action or getattr(function, "__name__", "operation"))

        @functools.wraps(function)
        def wrapped(*args, **kwargs):
            started = time.perf_counter()
            log_event(area, operation_name + "_started", level=logging.INFO)
            try:
                result = function(*args, **kwargs)
            except BaseException as exc:
                log_exception(area, operation_name + "_failed", type(exc), exc, exc.__traceback__)
                raise
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            if elapsed_ms >= float(threshold_ms):
                log_event(area, operation_name + "_completed", level=logging.WARNING,
                          duration_ms=round(elapsed_ms, 1))
            else:
                log_event(area, operation_name + "_completed", level=logging.INFO,
                          duration_ms=round(elapsed_ms, 1))
            return result
        wrapped._rasme_diagnostic_timed = True
        return wrapped
    return decorate


def _callback_label(function, _seen=None):
    """Label the real callback behind Tkinter's generic ``after`` wrapper."""
    if _seen is None:
        _seen = set()
    if id(function) in _seen:
        return _redact(getattr(function, "__name__", type(function).__name__), 120)
    _seen.add(id(function))
    qualname = getattr(function, "__qualname__", None)
    if qualname and ".after.<locals>.callit" in qualname:
        try:
            freevars = tuple(getattr(getattr(function, "__code__", None), "co_freevars", ()) or ())
            closure = tuple(getattr(function, "__closure__", ()) or ())
            if "func" in freevars:
                index = freevars.index("func")
                if index < len(closure):
                    scheduled = closure[index].cell_contents
                    if callable(scheduled) and scheduled is not function:
                        return _redact("after:" + _callback_label(scheduled, _seen), 120)
        except (AttributeError, IndexError, TypeError, ValueError):
            pass
    name = qualname or getattr(function, "__name__", None) or type(function).__name__
    code = getattr(function, "__code__", None)
    if code is not None:
        name = "{}@{}:{}".format(name, os.path.basename(code.co_filename), code.co_firstlineno)
    return _redact(name, 120)


def _callback_ignores_storm_count(function):
    """Honor explicit storm-count exclusions through Tk's ``after`` wrapper."""
    if getattr(function, "_rasme_diagnostics_ignore_storm", False):
        return True
    qualname = getattr(function, "__qualname__", "") or ""
    if ".after.<locals>.callit" in qualname:
        try:
            freevars = tuple(getattr(getattr(function, "__code__", None), "co_freevars", ()) or ())
            closure = tuple(getattr(function, "__closure__", ()) or ())
            if "func" in freevars:
                index = freevars.index("func")
                if index < len(closure):
                    scheduled = closure[index].cell_contents
                    return bool(getattr(scheduled, "_rasme_diagnostics_ignore_storm", False))
        except (AttributeError, IndexError, TypeError, ValueError):
            pass
    return False


def _patch_tkinter_registration():
    global _TK_REGISTER_PATCHED
    if _TK_REGISTER_PATCHED:
        return
    try:
        import tkinter
        misc = tkinter.Misc
        if getattr(misc, "_rasme_diagnostics_patched", False):
            _TK_REGISTER_PATCHED = True
            return
        original_register = misc._register

        def diagnostic_register(self, function, subst=None, needcleanup=1):
            if not callable(function) or getattr(function, "_rasme_diagnostics_wrapped", False):
                return original_register(self, function, subst, needcleanup)
            label = _callback_label(function)

            @functools.wraps(function)
            def measured_callback(*args, **kwargs):
                try:
                    root = self._root()
                except Exception:
                    root = self
                state = getattr(root, "_rasme_diagnostics_state", None)
                started = time.monotonic()
                entry = {"callback": label, "started": started, "warned": False}
                if state is not None:
                    ignore_storm = _callback_ignores_storm_count(function)
                    lock = state["lock"]
                    with lock:
                        state["callback_stack"].append(entry)
                        storm = False
                        window = None
                        if not ignore_storm:
                            window = state["callback_rates"].get(label)
                            if window is None or started - window["start"] >= 1.0:
                                window = {"start": started, "count": 0, "warned": False}
                                state["callback_rates"][label] = window
                            window["count"] += 1
                            storm = (window["count"] >= _CALLBACK_STORM_PER_SECOND and not window["warned"])
                            if storm:
                                window["warned"] = True
                    if storm and window is not None:
                        log_event("ui", "callback_storm", level=logging.ERROR,
                                  callback=label, frequency=window["count"])
                try:
                    return function(*args, **kwargs)
                finally:
                    elapsed_ms = (time.monotonic() - started) * 1000.0
                    if state is not None:
                        with state["lock"]:
                            stack = state["callback_stack"]
                            if stack and stack[-1] is entry:
                                stack.pop()
                            else:
                                try:
                                    stack.remove(entry)
                                except ValueError:
                                    pass
                    if elapsed_ms >= _SLOW_CALLBACK_MS:
                        log_event("ui", "slow_callback", level=logging.WARNING,
                                  callback=label, duration_ms=round(elapsed_ms, 1))
            measured_callback._rasme_diagnostics_wrapped = True
            measured_callback._rasme_diagnostics_callback_label = label
            return original_register(self, measured_callback, subst, needcleanup)

        misc._register = diagnostic_register
        misc._rasme_diagnostics_patched = True
        _TK_REGISTER_PATCHED = True
    except Exception:
        log_exception("diagnostics", "tk_callback_instrumentation_unavailable")


def _install_process_exception_hooks():
    global _EXCEPTION_HOOKS_INSTALLED
    if _EXCEPTION_HOOKS_INSTALLED:
        return
    old_sys_hook = sys.excepthook

    def diagnostic_sys_hook(exc_type, exc_value, exc_tb):
        log_exception("process", "unhandled_exception", exc_type, exc_value, exc_tb)
        try:
            old_sys_hook(exc_type, exc_value, exc_tb)
        except Exception:
            pass

    sys.excepthook = diagnostic_sys_hook
    try:
        old_thread_hook = threading.excepthook

        def diagnostic_thread_hook(args):
            log_exception("thread", "unhandled_thread_exception", args.exc_type,
                          args.exc_value, args.exc_traceback)
            try:
                old_thread_hook(args)
            except Exception:
                pass
        threading.excepthook = diagnostic_thread_hook
    except AttributeError:
        pass
    _EXCEPTION_HOOKS_INSTALLED = True


def install_tk_diagnostics(root, data_directory=None, show_error_dialog=True):
    """Instrument Tk callbacks, report callback exceptions and watchdog the UI thread."""
    configure_diagnostics(data_directory)
    _install_process_exception_hooks()
    _patch_tkinter_registration()
    state = getattr(root, "_rasme_diagnostics_state", None)
    if state is None:
        state = {
            "lock": threading.RLock(), "callback_stack": [], "callback_rates": {},
            "stop": threading.Event(), "watchdog": None,
        }
        root._rasme_diagnostics_state = state

        def watchdog():
            while not state["stop"].wait(0.4):
                now = time.monotonic()
                with state["lock"]:
                    active = state["callback_stack"][-1] if state["callback_stack"] else None
                    if active and now - active["started"] >= (_STUCK_CALLBACK_MS / 1000.0) and not active["warned"]:
                        active["warned"] = True
                        label = active["callback"]
                        elapsed = round((now - active["started"]) * 1000.0, 1)
                    else:
                        label, elapsed = None, None
                if label:
                    log_event("ui", "callback_still_running", level=logging.CRITICAL,
                              callback=label, duration_ms=elapsed)

        watcher = threading.Thread(target=watchdog, name="RasmeDiagnosticsWatchdog", daemon=True)
        state["watchdog"] = watcher
        watcher.start()

    if not getattr(root, "_rasme_diagnostics_exception_handler_installed", False):
        def report_callback_exception(exc_type, exc_value, exc_tb):
            error_id = uuid.uuid4().hex[:8]
            log_exception("ui", "unhandled_callback_exception", exc_type, exc_value, exc_tb, error_id)
            if show_error_dialog:
                try:
                    from tkinter import messagebox
                    messagebox.showerror(
                        "خطای برنامه",
                        "در اجرای این عملیات خطایی رخ داد.\n\n"
                        "شناسهٔ خطا: {}\n\n"
                        "جزئیات فنی در فایل لاگ عیب‌یابی ذخیره شده است:\n{}".format(
                            error_id, get_diagnostics_log_path() or "مسیر لاگ در دسترس نیست"),
                        parent=root,
                    )
                except Exception:
                    pass
        root.report_callback_exception = report_callback_exception
        root._rasme_diagnostics_exception_handler_installed = True

    log_event("application", "tk_diagnostics_installed", source="global_callback_instrumentation")
    return get_diagnostics_log_path()


def install_process_diagnostics(data_directory=None):
    """Install process/thread exception hooks for headless workers as well as the UI."""
    path = configure_diagnostics(data_directory, log_filename="rasme_background_diagnostics.log")
    _install_process_exception_hooks()
    log_event("background", "process_diagnostics_installed", source="headless_worker")
    return path


def shutdown_tk_diagnostics(root):
    state = getattr(root, "_rasme_diagnostics_state", None)
    if state is not None:
        try:
            state["stop"].set()
        except Exception:
            pass
