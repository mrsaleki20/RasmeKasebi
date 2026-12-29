"""Reliable keyboard focus helpers for editable Tk widgets on Windows.

The main shell uses borderless Toplevel menu popups.  On some Windows/Tk
combinations, the entry under a mouse click does not regain keyboard focus
when such a popup closes.  Bind directly to the editable widget so search and
other text fields do not depend on optional diagnostic tracing or on a parent
window binding being delivered.
"""
import tkinter as tk


_EDITABLE_STATES = ("normal", "")


def keep_keyboard_focus_on_click(widget):
    """Ensure a click in an editable widget leaves it ready for typing.

    The focus change is deferred until Tk has processed the normal mouse
    binding (caret placement, selection, etc.).  A direct widget binding makes
    this reliable even when a borderless menu popup had focus immediately
    before the click.
    """
    try:
        widget.configure(takefocus=1)
    except (tk.TclError, TypeError):
        pass

    def restore_focus(_event=None):
        def apply_focus():
            try:
                if not widget.winfo_exists() or not widget.winfo_ismapped():
                    return
                state = widget.cget("state")
                if state not in _EDITABLE_STATES:
                    return
                focused = widget.focus_displayof()
                if focused is not widget:
                    widget.focus_force()
            except (tk.TclError, AttributeError):
                return

        try:
            widget.after_idle(apply_focus)
        except tk.TclError:
            pass
        return None

    widget.bind("<Button-1>", restore_focus, add="+")
    widget.bind("<ButtonRelease-1>", restore_focus, add="+")
    return widget
