"""Guard helpers for safe, audited edits of already-confirmed documents."""
import json
import sqlite3


def _widget_and_tk_root(widget):
    """Yield a widget and its owning Tk root, accepting Frames and Toplevels.

    Tkinter.winfo_toplevel() returns a Toplevel itself for dialogs. Application
    services are attached to the original Tk root, so looking only at the
    Toplevel silently misses those services.
    """
    if widget is None:
        return ()
    candidates = [widget]
    root_getter = getattr(widget, "_root", None)
    if callable(root_getter):
        try:
            tk_root = root_getter()
        except Exception:
            tk_root = None
        if tk_root is not None and tk_root is not widget:
            candidates.append(tk_root)
    # Support lightweight Tk-compatible wrappers and test doubles that expose
    # the standard master chain but do not implement Misc._root().
    current = widget
    seen = {id(widget)}
    while True:
        master = getattr(current, "master", None)
        if master is None or id(master) in seen:
            break
        candidates.append(master)
        seen.add(id(master))
        current = master
    return tuple(candidates)


def _first_service(widget, *attribute_names):
    for candidate in _widget_and_tk_root(widget):
        for attribute_name in attribute_names:
            value = getattr(candidate, attribute_name, None)
            if value is not None:
                return value
    return None


def accounting_document_state(root, document_type, document_id):
    """Return True/False when known, or None when accounting status cannot be checked."""
    service = _first_service(
        root, "_rasme_accounting_revision_service",
        "accounting_sync_service", "accounting_service",
    )
    if service is None:
        return False
    database = getattr(service, "database", None)
    connection = getattr(database, "connection", None)
    if connection is None:
        return None
    try:
        row = connection.execute(
            "SELECT 1 FROM accounting_source_documents WHERE document_type=? AND document_id=? LIMIT 1",
            (str(document_type), str(document_id)),
        ).fetchone()
        return bool(row)
    except (sqlite3.Error, AttributeError):
        return None


def source_ids_used_by_sales(root, source_ids):
    """Find source IDs referenced by current draft/confirmed sales lines.

    Returns False when none are referenced, True when at least one is referenced,
    and None if the relevant service/database is unavailable or unreadable.
    """
    wanted = {str(value) for value in (source_ids or ()) if str(value or "")}
    if not wanted:
        return False
    connection = sales_database_connection(root)
    if connection is None:
        return None
    try:
        rows = connection.execute(
            """SELECT l.allocations_json FROM sales_invoice_lines l
               JOIN sales_invoices i ON i.id=l.invoice_id
               WHERE i.status IN ('پیش‌نویس','تأییدشده') AND l.line_no>0"""
        ).fetchall()
        for row in rows:
            try:
                allocations = json.loads(row[0] or "[]")
            except (TypeError, ValueError):
                return None
            if any(str(item.get("source_id") or "") in wanted for item in allocations if isinstance(item, dict)):
                return True
        return False
    except (sqlite3.Error, AttributeError, TypeError):
        return None


def active_source_ids_for_consignment(root, consignment_id):
    connection = inventory_database_connection(root)
    if connection is None:
        return None
    try:
        return [str(row[0]) for row in connection.execute(
            "SELECT id FROM inventory_sources WHERE consignment_id=? AND source_status='فعال'",
            (str(consignment_id),),
        ).fetchall()]
    except sqlite3.Error:
        return None


def accounting_revision_service(root):
    """Return the raw accounting core used for safe invoice-revision checks.

    The application controller attaches this explicit internal reference to
    Tk's root because individual page frames are descendants of that window.
    Legacy direct attributes remain supported for isolated UI integrations.
    """
    return _first_service(
        root, "_rasme_accounting_revision_service",
        "accounting_sync_service", "accounting_service",
    )


def sales_database_connection(root, service=None):
    """Return a read-only sales DB connection without breaching a module-gated proxy."""
    connection = _first_service(
        root, "_rasme_sales_read_connection", "_rasme_sales_connection",
    )
    if connection is not None:
        return connection
    service = service or _first_service(root, "sales_service")
    try:
        return getattr(getattr(service, "database", None), "connection", None)
    except (AttributeError, RuntimeError):
        return None


def inventory_database_connection(root, service=None):
    """Return a read-only inventory DB connection without opening the write API."""
    connection = _first_service(
        root, "_rasme_inventory_read_connection", "_rasme_inventory_connection",
    )
    if connection is not None:
        return connection
    service = service or _first_service(root, "inventory_service")
    try:
        return getattr(getattr(service, "database", None), "connection", None)
    except (AttributeError, RuntimeError):
        return None
