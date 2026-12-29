"""Shared delayed wait feedback for long-running Rasme Kasebi operations.

The timer is handled by Tk's UI loop; short operations cancel it before a
window is shown. Background jobs must perform non-UI work only and return data
for rendering in the main thread.
"""
import queue
import threading
import tkinter as tk
from tkinter import ttk


def center_toplevel(dialog, owner=None, min_width=1):
    """Center a transient dialog over its owning application window.

    Falls back to the primary screen only when the owner is not mapped or has
    not acquired a usable size yet. Returns the chosen (x, y) coordinates.
    Compatible with the application's Python 3.8 / Windows Tk runtime.
    """
    try:
        if owner is None:
            owner = dialog.master
        try:
            owner = owner.winfo_toplevel()
        except (AttributeError, tk.TclError):
            pass
        try:
            owner.update_idletasks()
        except (AttributeError, tk.TclError):
            pass
        dialog.update_idletasks()
        width = max(1, int(min_width or 1), int(dialog.winfo_reqwidth()))
        height = max(1, int(dialog.winfo_reqheight()))
        usable_owner = False
        try:
            usable_owner = (bool(owner.winfo_exists()) and bool(owner.winfo_ismapped())
                            and int(owner.winfo_width()) > 1 and int(owner.winfo_height()) > 1)
        except (AttributeError, tk.TclError, TypeError, ValueError):
            usable_owner = False
        if usable_owner:
            owner_x = int(owner.winfo_rootx())
            owner_y = int(owner.winfo_rooty())
            owner_w = int(owner.winfo_width())
            owner_h = int(owner.winfo_height())
            x = owner_x + (owner_w - width) // 2
            y = owner_y + (owner_h - height) // 2
        else:
            screen_w = int(dialog.winfo_screenwidth())
            screen_h = int(dialog.winfo_screenheight())
            x = max(0, (screen_w - width) // 2)
            y = max(0, (screen_h - height) // 2)
        dialog.geometry("{}x{}+{}+{}".format(width, height, x, y))
        return x, y
    except (tk.TclError, AttributeError, TypeError, ValueError):
        return None


def show_centered_success(parent, title, message, font_family=None, colors=None):
    """Show a compact, modal success notice centered over the main app window."""
    owner = parent.winfo_toplevel() if parent is not None else None
    palette = dict(colors or getattr(owner, "_rasme_ui_palette", {}) or {})
    bg = palette.get("card", palette.get("surface", "#FFFFFF"))
    fg = palette.get("text", "#243746")
    muted = palette.get("muted", "#59636E")
    accent = palette.get("accent", "#176B87")
    family = font_family or getattr(owner, "_rasme_ui_font_family", "Vazirmatn")
    dialog = tk.Toplevel(owner if owner is not None else parent)
    dialog.title(str(title or "عملیات موفق"))
    dialog.configure(bg=bg)
    dialog.resizable(False, False)
    if owner is not None:
        try:
            dialog.transient(owner)
        except tk.TclError:
            pass
    dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
    tk.Label(dialog, text="✓", font=(family, 20, "bold"), bg=bg, fg="#16803C").pack(
        fill="x", padx=24, pady=(14, 0))
    tk.Label(dialog, text=str(message or "عملیات با موفقیت انجام شد."),
             font=(family, 10, "bold"), bg=bg, fg=fg, anchor="center",
             justify="center", wraplength=420).pack(fill="x", padx=24, pady=(5, 14))
    tk.Button(dialog, text="متوجه شدم", command=dialog.destroy,
              font=(family, 9, "bold"), bg=accent, fg="#FFFFFF",
              activebackground=accent, activeforeground="#FFFFFF",
              relief="raised", bd=2, padx=22, pady=5, cursor="hand2").pack(
                  pady=(0, 14))

    def _center_when_ready():
        try:
            if dialog.winfo_exists():
                center_toplevel(dialog, owner, min_width=360)
                dialog.lift()
        except tk.TclError:
            pass

    _center_when_ready()
    try:
        dialog.after_idle(_center_when_ready)
        dialog.after(80, _center_when_ready)
        dialog.after(240, _center_when_ready)
        dialog.grab_set()
        dialog.focus_force()
    except tk.TclError:
        pass
    return dialog


class DelayedWaitDialog(object):
    """Show a Persian indeterminate wait dialog only after ``delay_ms``."""

    def __init__(self, master, title="در حال انجام عملیات",
                 message="لطفاً کمی صبر کنید؛ عملیات در حال انجام است.",
                 delay_ms=2000, modal=False):
        self.master = master
        self.title = str(title or "در حال انجام عملیات")
        self.message = str(message or "لطفاً کمی صبر کنید؛ عملیات در حال انجام است.")
        self.delay_ms = max(0, int(delay_ms))
        self.modal = bool(modal)
        self.dialog = None
        self.progress = None
        self._closed = False
        self._job = None
        self._topmost_job = None
        try:
            self._job = self.master.after(self.delay_ms, self.show)
        except tk.TclError:
            self._closed = True

    def show(self):
        self._job = None
        if self._closed or self.dialog is not None:
            return
        try:
            if not self.master.winfo_exists():
                return
            colors = getattr(self.master, "_rasme_ui_palette", {}) or {}
            bg = colors.get("card", "#FFFFFF")
            fg = colors.get("text", "#262B30")
            muted = colors.get("muted", "#747A80")
            accent = colors.get("accent", "#D8B64C")
            family = getattr(self.master, "_rasme_ui_font_family", "Vazirmatn")
            dialog = tk.Toplevel(self.master)
            self.dialog = dialog
            dialog.title(self.title)
            dialog.configure(bg=bg)
            dialog.transient(self.master.winfo_toplevel())
            dialog.resizable(False, False)
            dialog.protocol("WM_DELETE_WINDOW", lambda: None)
            tk.Label(dialog, text="لطفاً کمی صبر کنید…", font=(family, 11, "bold"),
                     bg=bg, fg=fg, anchor="center").pack(fill="x", padx=26, pady=(16, 5))
            tk.Label(dialog, text=self.message, font=(family, 9), bg=bg, fg=muted,
                     anchor="center", justify="center", wraplength=420).pack(
                         fill="x", padx=24, pady=(0, 12))
            progress = ttk.Progressbar(dialog, mode="indeterminate", length=300)
            progress.pack(padx=26, pady=(0, 18))
            progress.start(10)
            self.progress = progress
            dialog.update_idletasks()
            width = max(360, dialog.winfo_reqwidth())
            height = dialog.winfo_reqheight()
            # Use the exact center of the real owner window; do not treat a
            # smaller owner as if it were the size of the dialog itself.
            owner = self.master.winfo_toplevel()
            center_toplevel(dialog, owner, min_width=360)
            dialog.lift()
            # Important on classic Windows/Tk: navigation builds some pages
            # synchronously on the UI thread. Without one paint pass before
            # that work begins, the native Toplevel is mapped but can remain a
            # blank white rectangle until the target page has finished loading.
            # Process this dialog's pending layout/paint events now; do not
            # move any widget work to a worker thread.
            try:
                dialog.update_idletasks()
                dialog.update()
            except tk.TclError:
                self.close()
                return
            # Native window managers can adjust decorated window geometry after
            # mapping; re-center again once Tk has completed that negotiation.
            def _recenter_visible_wait():
                try:
                    if dialog.winfo_exists():
                        center_toplevel(dialog, owner, min_width=360)
                        dialog.lift()
                except tk.TclError:
                    pass
            dialog.after_idle(_recenter_visible_wait)
            dialog.after(80, _recenter_visible_wait)
            dialog.after(240, _recenter_visible_wait)
            try:
                dialog.attributes("-topmost", True)
                self._topmost_job = dialog.after(
                    700, lambda: dialog.attributes("-topmost", False)
                    if dialog.winfo_exists() else None
                )
            except tk.TclError:
                pass
            if self.modal:
                try:
                    dialog.grab_set()
                except tk.TclError:
                    pass
        except tk.TclError:
            self.close()

    def close(self):
        if self._closed and self.dialog is None:
            return
        self._closed = True
        if self._job is not None:
            try:
                self.master.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None
        dialog, self.dialog = self.dialog, None
        progress, self.progress = self.progress, None
        if progress is not None:
            try:
                progress.stop()
            except tk.TclError:
                pass
        if dialog is not None:
            if self._topmost_job is not None:
                try:
                    dialog.after_cancel(self._topmost_job)
                except tk.TclError:
                    pass
                self._topmost_job = None
            try:
                if self.master.grab_current() is dialog:
                    dialog.grab_release()
                dialog.destroy()
            except tk.TclError:
                pass


class BackgroundTaskHandle(object):
    """Cancel UI feedback and completion callbacks while allowing safe task cleanup."""

    def __init__(self, master, wait):
        self.master = master
        self.wait = wait
        self._cancelled = threading.Event()
        self.done = False

    @property
    def cancelled(self):
        return self._cancelled.is_set()

    def cancel(self):
        self._cancelled.set()
        # Cancellation may originate while an old page is being disposed by a
        # navigation worker, so dialog teardown is marshalled onto Tk's thread.
        try:
            self.master.after(0, self.wait.close)
        except tk.TclError:
            pass


def run_background_task(master, task, on_success, on_error=None,
                        title="در حال انجام عملیات",
                        message="عملیات بیش از حد معمول زمان برده است.",
                        delay_ms=2000, modal=False, poll_ms=40):
    """Run a non-UI ``task`` in a worker and deliver its result on the Tk thread.

    ``task`` must not access Tk widgets. ``on_success(result)`` and
    ``on_error(exception)`` are invoked on the UI thread after the wait window
    is closed. A short job never shows the wait dialog.
    """
    result_queue = queue.Queue(maxsize=1)
    wait = DelayedWaitDialog(master, title, message, delay_ms=delay_ms, modal=modal)
    handle = BackgroundTaskHandle(master, wait)

    def worker():
        try:
            result_queue.put((True, task()))
        except BaseException as exc:
            result_queue.put((False, exc))

    thread = threading.Thread(target=worker, name="RasmeKasebiBackgroundTask", daemon=True)
    thread.start()

    def poll():
        if handle.cancelled:
            handle.done = True
            wait.close()
            return
        try:
            if not master.winfo_exists():
                handle.done = True
                wait.close()
                return
        except tk.TclError:
            handle.done = True
            wait.close()
            return
        try:
            succeeded, value = result_queue.get_nowait()
        except queue.Empty:
            try:
                master.after(max(10, int(poll_ms)), poll)
            except tk.TclError:
                wait.close()
            return
        handle.done = True
        if handle.cancelled:
            wait.close()
            return
        if succeeded:
            # Keep an already-visible wait surface until the UI has consumed
            # the result (for example, populated a report table). A short task
            # still never shows it because the delayed timer has not fired.
            try:
                if callable(on_success):
                    on_success(value)
            finally:
                wait.close()
        else:
            # On failure, remove the wait surface before any error dialog.
            wait.close()
            if callable(on_error):
                on_error(value)
            else:
                try:
                    master.report_callback_exception(type(value), value, value.__traceback__)
                except Exception:
                    pass

    try:
        master.after(max(10, int(poll_ms)), poll)
    except tk.TclError:
        handle.cancel()
    return handle
