"""Shared, screen-aware placement for native Tk popup menus."""

import tkinter as tk


def _widget_value(widget, method_name, default=0):
    method = getattr(widget, method_name, None)
    if method is None:
        return default
    try:
        return int(method())
    except (tk.TclError, TypeError, ValueError):
        return default


def post_anchored_menu(menu, anchor, align="right"):
    """Post ``menu`` next to ``anchor`` instead of at a screen-centered spot.

    ``align='right'`` is the default for Persian RTL interfaces: the right
    edges of the menu and its trigger line up. ``align='left'`` is available
    for compact toolbar menus whose established behavior is left aligned.
    The menu flips above its trigger when there is insufficient room below,
    and its origin is clamped to the available virtual desktop.
    """
    try:
        anchor.update_idletasks()
    except (tk.TclError, AttributeError):
        pass
    try:
        menu.update_idletasks()
    except (tk.TclError, AttributeError):
        pass

    anchor_x = _widget_value(anchor, "winfo_rootx")
    anchor_y = _widget_value(anchor, "winfo_rooty")
    anchor_width = _widget_value(anchor, "winfo_width")
    anchor_height = _widget_value(anchor, "winfo_height")
    menu_width = max(
        _widget_value(menu, "winfo_reqwidth"),
        _widget_value(menu, "winfo_width"),
    )
    menu_height = max(
        _widget_value(menu, "winfo_reqheight"),
        _widget_value(menu, "winfo_height"),
    )

    screen_left = _widget_value(anchor, "winfo_vrootx", 0)
    screen_top = _widget_value(anchor, "winfo_vrooty", 0)
    screen_width = _widget_value(anchor, "winfo_vrootwidth") or _widget_value(
        anchor, "winfo_screenwidth"
    )
    screen_height = _widget_value(anchor, "winfo_vrootheight") or _widget_value(
        anchor, "winfo_screenheight"
    )
    if screen_width <= 0:
        screen_width = max(menu_width, anchor_x + anchor_width)
    if screen_height <= 0:
        screen_height = max(menu_height, anchor_y + anchor_height)

    if align == "right" and anchor_width:
        x = anchor_x + anchor_width - menu_width
    else:
        x = anchor_x
    below_y = anchor_y + anchor_height
    y = below_y

    screen_right = screen_left + screen_width
    screen_bottom = screen_top + screen_height
    available_below = screen_bottom - below_y
    available_above = anchor_y - screen_top
    if menu_height > available_below and available_above > available_below:
        y = anchor_y - menu_height

    max_x = max(screen_left, screen_right - menu_width)
    max_y = max(screen_top, screen_bottom - menu_height)
    x = max(screen_left, min(x, max_x))
    y = max(screen_top, min(y, max_y))

    try:
        menu.tk_popup(int(x), int(y))
    finally:
        try:
            menu.grab_release()
        except (tk.TclError, AttributeError):
            pass
    return "break"


def place_toplevel_popup(popup, anchor, width, height, align="right"):
    """Place an override-redirect Toplevel relative to its trigger widget.

    On Windows, transient override-redirect windows can be repositioned by the
    window manager after their first map.  This routine deliberately avoids a
    transient relationship and reapplies the calculated geometry after map so
    the popup remains attached to its control instead of drifting to the center.
    """
    width = max(1, int(width))
    height = max(1, int(height))
    # The application-wide UI-standard <Map> handler centers ordinary
    # Toplevel dialogs.  Anchored menus are Toplevels too, but are popup
    # surfaces and must retain the trigger-relative geometry.  Set this before
    # deiconify so the global handler sees the exemption on the first Map.
    try:
        popup._rasme_skip_global_geometry = True
    except Exception:
        pass
    try:
        anchor.update_idletasks()
        popup.update_idletasks()
    except (tk.TclError, AttributeError):
        pass

    anchor_x = _widget_value(anchor, "winfo_rootx")
    anchor_y = _widget_value(anchor, "winfo_rooty")
    anchor_width = _widget_value(anchor, "winfo_width")
    anchor_height = _widget_value(anchor, "winfo_height")
    if align == "right":
        x = anchor_x + anchor_width - width
    elif align == "center":
        x = anchor_x + (anchor_width - width) // 2
    else:
        x = anchor_x
    below_y = anchor_y + anchor_height

    screen_left = _widget_value(anchor, "winfo_vrootx", 0)
    screen_top = _widget_value(anchor, "winfo_vrooty", 0)
    screen_width = _widget_value(anchor, "winfo_vrootwidth") or _widget_value(
        anchor, "winfo_screenwidth"
    )
    screen_height = _widget_value(anchor, "winfo_vrootheight") or _widget_value(
        anchor, "winfo_screenheight"
    )
    screen_right = screen_left + max(width, screen_width)
    screen_bottom = screen_top + max(height, screen_height)

    available_below = screen_bottom - below_y
    available_above = anchor_y - screen_top
    y = below_y
    if height > available_below and available_above > available_below:
        y = anchor_y - height

    x = max(screen_left, min(x, screen_right - width))
    y = max(screen_top, min(y, screen_bottom - height))
    geometry = "{}x{}+{}+{}".format(width, height, int(x), int(y))

    try:
        popup.geometry(geometry)
        popup.deiconify()
        popup.update_idletasks()
        # Reapply after mapping.  Some Windows/Tk combinations initially place
        # an override-redirect window using the transient-parent position.
        popup.geometry(geometry)
        popup.update_idletasks()
        actual_x = _widget_value(popup, "winfo_rootx")
        actual_y = _widget_value(popup, "winfo_rooty")
        if abs(actual_x - x) > 2 or abs(actual_y - y) > 2:
            corrected = "{}x{}+{}+{}".format(
                width, height, int(x + (x - actual_x)), int(y + (y - actual_y))
            )
            popup.geometry(corrected)
            popup.update_idletasks()
    except tk.TclError:
        return None
    return (int(x), int(y))
