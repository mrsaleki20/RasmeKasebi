"""Attach the optional search trace to an entry widget (no effect when disabled)."""
from rasme_shared_core.search_trace import enabled, trace


def _safe(call, default="?"):
    try:
        return call()
    except Exception as exc:  # tracing must never break the program
        return "{}:{}".format(type(exc).__name__, exc) if default == "?" else default


def attach_entry_trace(entry, label, variable=None, count=None):
    if not enabled():
        return
    trace("[{}] attached widget={} class={} state={} enabled_flags={}".format(
        label, entry, _safe(entry.winfo_class), _safe(lambda: entry.state()),
        _safe(lambda: entry.cget("state"))))

    def make(kind):
        def handler(event):
            focus = _safe(lambda: str(entry.focus_displayof()))
            trace("[{}] {} keysym={!r} char={!r} | focus_is_entry={} | entry_text={!r} var={!r} rows={}".format(
                label, kind, getattr(event, "keysym", ""), getattr(event, "char", ""),
                focus == str(entry), _safe(entry.get),
                _safe(variable.get) if variable is not None else None,
                _safe(count) if count is not None else None))
        return handler

    for sequence, kind in (("<KeyPress>", "KeyPress"), ("<KeyRelease>", "KeyRelease"),
                           ("<FocusIn>", "FocusIn"), ("<FocusOut>", "FocusOut"),
                           ("<Button-1>", "Click")):
        entry.bind(sequence, make(kind), add="+")
