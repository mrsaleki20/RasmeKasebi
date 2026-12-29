"""RTL keyboard navigation for operational forms (shipment, purchase, sales)."""
import tkinter as tk


_SCOPE_ATTR = "_rasme_rtl_keyboard_navigation_scope"
_INSTALLED_ATTR = "_rasme_keyboard_navigation_installed"
_BINDTAG_ATTR = "_rasme_keyboard_navigation_bindtag"


def _is_button_widget(widget):
    """Recognize native Tk buttons and the custom Almas framed control."""
    try:
        if widget.winfo_class() in ("Button", "TButton"):
            return True
        return bool(getattr(widget, "_rasme_button_state", None)) and callable(getattr(widget, "invoke", None))
    except (tk.TclError, AttributeError, TypeError):
        return False


def _resolve_event_widget(root, widget):
    """Resolve Tk event.widget values that arrive as Tcl path strings."""
    if isinstance(widget, str):
        try:
            widget = root.nametowidget(widget)
        except (KeyError, tk.TclError, AttributeError):
            return None
    if widget is None or not callable(getattr(widget, "winfo_exists", None)):
        return None
    try:
        return widget if widget.winfo_exists() else None
    except (tk.TclError, AttributeError, TypeError):
        return None


def enable_rtl_keyboard_navigation(scope):
    """Enable RTL Tab order and safe Enter handling for a frame or dialog.

    A dedicated bindtag is placed before Tk's widget-class bindings. This is
    important because standard Entry/Text class bindings may consume Tab
    before a late ``bind_all`` callback can reorder focus. Arrow keys are not
    rebound, preserving native navigation in tables, lists and text controls.
    """
    try:
        setattr(scope, _SCOPE_ATTR, True)
        root = scope._root()
    except (AttributeError, tk.TclError):
        return False

    def scope_for(widget):
        current = _resolve_event_widget(root, widget)
        while current is not None:
            try:
                if getattr(current, _SCOPE_ATTR, False):
                    return current
                parent = current.winfo_parent()
                if not parent:
                    break
                current = current._root().nametowidget(parent)
            except (AttributeError, KeyError, tk.TclError):
                break
        return None

    def widgets_in(scope_widget):
        found = []

        def walk(parent):
            try:
                children = parent.winfo_children()
            except tk.TclError:
                return
            for child in children:
                try:
                    if child.winfo_viewable():
                        takefocus = str(child.cget("takefocus") or "1").strip().lower()
                        state = str(child.cget("state")) if "state" in child.keys() else "normal"
                        if takefocus not in ("0", "false", "no") and state not in ("disabled", "hidden"):
                            if child.winfo_class() in (
                                "Entry", "TEntry", "Text", "TText", "TCombobox", "Combobox",
                                "Spinbox", "TSpinbox", "Button", "TButton", "Checkbutton",
                                "TCheckbutton", "Radiobutton", "TRadiobutton", "Listbox",
                                "Treeview", "Scale", "TScale",
                            ) or _is_button_widget(child):
                                found.append(child)
                    walk(child)
                except (tk.TclError, AttributeError):
                    continue

        walk(scope_widget)

        # Group controls with nearly identical top edges into visual rows;
        # process each row right-to-left, then proceed from top to bottom.
        located = []
        for widget in found:
            try:
                located.append((widget.winfo_rooty(), widget.winfo_rootx(), widget.winfo_height(), widget))
            except tk.TclError:
                pass
        located.sort(key=lambda item: (item[0], -item[1]))
        rows = []
        for y, x, height, widget in located:
            tolerance = max(6, min(12, height // 3 if height else 6))
            if not rows or abs(y - rows[-1]["anchor_y"]) > tolerance:
                rows.append({"anchor_y": y, "items": []})
            rows[-1]["items"].append((y, x, widget))
        ordered = []
        for row in rows:
            ordered.extend(item[2] for item in sorted(row["items"], key=lambda item: (-item[1], item[0])))
        return ordered

    def on_tab(event):
        current = _resolve_event_widget(root, getattr(event, "widget", None))
        if current is None:
            return None
        scope_widget = scope_for(current)
        if scope_widget is None:
            return None
        candidates = widgets_in(scope_widget)
        if not candidates:
            return "break"
        try:
            index = candidates.index(current)
        except ValueError:
            index = -1 if not (event.state & 0x0001) else 0
        reverse = bool(event.state & 0x0001) or getattr(event, "keysym", "") in ("ISO_Left_Tab", "BackTab")
        if reverse:
            target_index = (index - 1) % len(candidates) if index >= 0 else len(candidates) - 1
        else:
            target_index = (index + 1) % len(candidates)
        try:
            candidates[target_index].focus_set()
        except tk.TclError:
            pass
        return "break"

    def on_enter(event):
        widget = _resolve_event_widget(root, getattr(event, "widget", None))
        if widget is None:
            return None
        scope_widget = scope_for(widget)
        if scope_widget is None:
            return None
        try:
            cls = widget.winfo_class()
        except (tk.TclError, AttributeError, TypeError):
            return None
        # Preserve multiline editing and native combobox selection behavior.
        if cls in ("Text", "TText", "TCombobox", "Combobox"):
            return None
        if cls in ("Button", "TButton") or _is_button_widget(widget):
            try:
                widget.invoke()
                return "break"
            except (tk.TclError, AttributeError):
                return None

        try:
            is_dialog = scope_widget.winfo_class() == "Toplevel"
        except tk.TclError:
            is_dialog = False
        if not is_dialog:
            return None

        preferred = (
            "ثبت و تأیید", "ثبت و تایید", "ثبت فاکتور", "ثبت محموله",
            "ثبت خرید", "ثبت فروش", "ذخیره", "ثبت", "تأیید", "تایید",
        )
        buttons = []

        def collect_buttons(parent):
            try:
                children = parent.winfo_children()
            except tk.TclError:
                return
            for child in children:
                try:
                    if child.winfo_class() in ("Button", "TButton") or _is_button_widget(child):
                        label = str(child.cget("text") or "").strip()
                        state = str(child.cget("state")) if "state" in child.keys() else "normal"
                        if label and state != "disabled" and child.winfo_viewable():
                            buttons.append((label, child))
                    collect_buttons(child)
                except (tk.TclError, AttributeError):
                    continue

        collect_buttons(scope_widget)
        for exact in preferred:
            matches = [(label, button) for label, button in buttons if label == exact]
            if len(matches) == 1:
                try:
                    matches[0][1].invoke()
                    return "break"
                except (tk.TclError, AttributeError):
                    return None
            if len(matches) > 1:
                # Ambiguous primary action: do not guess which one to execute.
                return None

        candidates = [
            (label, button) for label, button in buttons
            if any(word in label for word in ("ثبت", "ذخیره", "تأیید", "تایید"))
        ]
        if len(candidates) == 1:
            try:
                candidates[0][1].invoke()
                return "break"
            except (tk.TclError, AttributeError):
                return None
        return None

    def add_bindtag(widget):
        try:
            bindtag = getattr(root, _BINDTAG_ATTR)
            tags = widget.bindtags()
            if bindtag not in tags:
                # Widget-specific bindings still run first; then our navigation
                # handler runs before Tk's default Entry/Treeview class binding.
                widget.bindtags((tags[0], bindtag) + tags[1:])
        except (AttributeError, tk.TclError):
            pass

    def add_scope_widgets(scope_widget):
        try:
            add_bindtag(scope_widget)
            children = scope_widget.winfo_children()
        except tk.TclError:
            return
        for child in children:
            add_bindtag(child)
            add_scope_widgets(child)

    if not getattr(root, _INSTALLED_ATTR, False):
        bindtag = "RasmeRTLKeyboardNavigation_{}".format(id(root))
        setattr(root, _BINDTAG_ATTR, bindtag)
        root.bind_class(bindtag, "<Tab>", on_tab, add="+")
        root.bind_class(bindtag, "<Shift-Tab>", on_tab, add="+")
        # X11 commonly reports Shift+Tab as ISO_Left_Tab instead of Tab+Shift.
        # Some Windows Tcl/Tk builds do not recognize this X11 keysym and raise
        # TclError while a page is being constructed. It is an optional binding:
        # the standard <Shift-Tab> binding above remains active on those systems.
        try:
            root.bind_class(bindtag, "<ISO_Left_Tab>", on_tab, add="+")
        except tk.TclError:
            pass
        root.bind_class(bindtag, "<Return>", on_enter, add="+")
        root.bind_class(bindtag, "<KP_Enter>", on_enter, add="+")

        def on_map(event):
            # Some dialogs add nested widgets after navigation was enabled.
            # Tk may expose event.widget as a Tcl path string on Windows.
            widget = _resolve_event_widget(root, getattr(event, "widget", None))
            if widget is not None and scope_for(widget) is not None:
                add_bindtag(widget)
            return None

        # Mapping every child is normal Tk behavior, not a callback storm.
        on_map._rasme_diagnostics_ignore_storm = True
        root.bind_all("<Map>", on_map, add="+")
        setattr(root, _INSTALLED_ATTR, True)

    add_scope_widgets(scope)
    return True
