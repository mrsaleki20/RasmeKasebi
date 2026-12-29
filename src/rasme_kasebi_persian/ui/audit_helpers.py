"""Small UI adapter for appending operator-visible actions to the audit trail."""


def _main_audit_root(widget):
    node = widget
    for _ in range(16):
        if node is None:
            break
        if getattr(node, "_rasme_audit_trail_service", None) is not None:
            return node
        node = getattr(node, "master", None)
    try:
        top = widget.winfo_toplevel()
        if getattr(top, "_rasme_audit_trail_service", None) is not None:
            return top
    except Exception:
        pass
    return None


def record_ui_audit(widget, area, action, entity_type="", entity_id="", summary=None, outcome="موفق"):
    """Record an explicit UI action; failures never interrupt business workflows."""
    root = _main_audit_root(widget)
    service = getattr(root, "_rasme_audit_trail_service", None) if root is not None else None
    if service is None:
        return False
    try:
        service.record_event(
            getattr(root, "_rasme_current_user_id", "unknown"),
            getattr(root, "_rasme_current_user_name", "کاربر نامشخص"),
            area, action, entity_type, entity_id, summary=summary or {}, outcome=outcome,
        )
        return True
    except Exception:
        return False
