"""Consistent, uncluttered labels for named master-data records."""

from rasme_shared_core.persian_text import normalize_persian_display


def _remove_generated_suffix(name, record, field):
    """Remove only an automatically appended code/ID suffix from a name.

    Some older selectors persisted their visual label (``name (CODE)``) back
    into cached snapshots.  In selection controls the code already has a
    dedicated field/column, so repeating it beside the name is noisy and can
    render confusing parentheses in RTL widgets.  Meaningful user-entered
    parentheses are preserved unless they exactly match this record's code or
    short internal ID.
    """
    candidates = []
    code_keys = ("code", "product_code", "warehouse_code", "unit_code")
    for key in code_keys:
        value = record.get(key)
        if value:
            candidates.append(normalize_persian_display(str(value)).strip())
    record_id = record.get("id")
    if record_id:
        candidates.append(normalize_persian_display(str(record_id)).strip()[:6])
    for token in candidates:
        if not token:
            continue
        for opening, closing in (("(", ")"), ("（", "）")):
            suffix = opening + token + closing
            if name.endswith(suffix):
                return name[:-len(suffix)].rstrip()
    return name


def record_display_name(record, field="name"):
    """Return the plain user-facing name, without generated code/ID suffixes.

    Codes and internal identifiers have their own dedicated columns.
    Parentheses that are genuinely part of the entered name are retained.
    """
    if not isinstance(record, dict):
        return normalize_persian_display(record or "").strip()
    name = normalize_persian_display(record.get(field) or "").strip()
    return _remove_generated_suffix(name, record, field)


def warehouse_choice_label(warehouse):
    """Canonical display text for warehouse selectors across the app.

    In particular, the inventory overview filter and the transfer destination
    selector must show only the warehouse name.  Warehouse code remains in
    the searchable table's separate code column.
    """
    return record_display_name(warehouse, field="name")
