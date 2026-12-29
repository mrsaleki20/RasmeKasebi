"""Shared screen-aware geometry for every application dialog.

The requested size is treated as a preference, never as a requirement.  Every
window is clamped to the current monitor's usable dimensions and centered, so
old/small Windows displays do not open forms off-screen.  Long forms should
keep their content in an internal scroll area and their action bar pinned.
"""


def fit_toplevel_to_screen(window, preferred_width=None, preferred_height=None,
                           min_width=460, min_height=300, margin_x=36,
                           margin_y=88, center=True, resizable=True):
    """Clamp a Tk Toplevel to the current screen and keep it fully reachable.

    Returns the applied ``(width, height, x, y)`` tuple.  The function is
    Python 3.8 compatible and intentionally avoids platform-specific APIs.
    """
    try:
        screen_width = int(window.winfo_screenwidth())
        screen_height = int(window.winfo_screenheight())
        available_width = max(360, screen_width - int(margin_x))
        available_height = max(280, screen_height - int(margin_y))

        requested_width = preferred_width or window.winfo_reqwidth()
        requested_height = preferred_height or window.winfo_reqheight()
        width = max(1, min(int(requested_width), available_width))
        height = max(1, min(int(requested_height), available_height))

        if center:
            x = max(0, (screen_width - width) // 2)
            y = max(0, (screen_height - height) // 2)
        else:
            x = max(0, min(int(window.winfo_rootx()), screen_width - width))
            y = max(0, min(int(window.winfo_rooty()), screen_height - height))

        # Never set a minimum larger than the space available on the monitor.
        safe_min_width = min(int(min_width), width)
        safe_min_height = min(int(min_height), height)
        try:
            window.minsize(safe_min_width, safe_min_height)
        except Exception:
            pass
        if resizable:
            try:
                window.resizable(True, True)
            except Exception:
                pass
        window.geometry("{}x{}+{}+{}".format(width, height, x, y))
        return width, height, x, y
    except Exception:
        # A geometry fallback must never prevent a form from opening.
        try:
            width = int(preferred_width or window.winfo_reqwidth())
            height = int(preferred_height or window.winfo_reqheight())
            window.geometry("{}x{}".format(width, height))
            return width, height, 0, 0
        except Exception:
            return None


def fit_toplevel_geometry(window, geometry, min_width=460, min_height=300,
                          margin_x=36, margin_y=88, resizable=True):
    """Convenience wrapper for existing Tk geometry strings such as 620x430."""
    try:
        dimensions = str(geometry).split("+", 1)[0].lower().split("x", 1)
        width, height = int(dimensions[0]), int(dimensions[1])
    except (ValueError, IndexError, TypeError):
        width = height = None
    return fit_toplevel_to_screen(
        window, width, height, min_width=min_width, min_height=min_height,
        margin_x=margin_x, margin_y=margin_y, resizable=resizable,
    )
