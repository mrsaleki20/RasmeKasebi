"""Per-user dashboard visibility preferences; presentation-only settings."""
import hashlib
import json
import os
import tempfile
from pathlib import Path


DASHBOARD_DEFAULTS = {
    # KPI cards
    "metric_today_sales": True,
    "metric_consignor_payables": True,
    "metric_customer_receivables": True,
    "metric_commission_income": True,
    "metric_supplier_payables": True,
    # Dashboard panels
    "widget_quick_actions": True,
    "widget_alerts": True,
    "widget_stock_chart": True,
    "widget_sales_chart": True,
    "widget_activities": True,
    "widget_recent_consignments": True,
    # Individual quick actions
    "action_consignment": True,
    "action_purchase": True,
    "action_sales": True,
    "action_cash": True,
    # Alert categories (the main alerts panel can also be hidden as a whole).
    "alert_consignment_drafts": True,
    "alert_sales_drafts": True,
    "alert_purchase_drafts": True,
    "alert_inventory_quarantine": True,
    "alert_inventory_waste": True,
    # Cheque follow-up groups and verified lifecycle events.
    "alert_cheque_received_due_soon": True,
    "alert_cheque_received_due_today": True,
    "alert_cheque_received_overdue": True,
    "alert_cheque_received_in_clearing": True,
    "alert_cheque_received_returned": True,
    "alert_cheque_issued_due_soon": True,
    "alert_cheque_issued_due_today": True,
    "alert_cheque_issued_overdue": True,
    "alert_cheque_issued_returned": True,
    "alert_cheque_event_in_clearing": True,
    "alert_cheque_event_collected": True,
    "alert_cheque_event_returned": True,
    "alert_cheque_event_paid": True,
    # Activity categories (the main activity panel can also be hidden as a whole).
    "activity_consignments": True,
    "activity_sales": True,
    "activity_sales_returns": True,
    "activity_purchases": True,
    "activity_purchase_returns": True,
    "activity_inventory": True,
    "activity_cash": True,
    # Stock chart segments.
    "stock_seg_consigned_available": True,
    "stock_seg_store_available": True,
    "stock_seg_quarantine": True,
    "stock_seg_waste": True,
    # Individual columns in the recent-consignment table.
    "recent_col_date": True,
    "recent_col_status": True,
    "recent_col_weight": True,
    "recent_col_owner": True,
    "recent_col_product": True,
    "recent_col_number": True,
}


def normalize_dashboard_preferences(values=None):
    """Return a complete, strictly boolean preference set with safe defaults."""
    source = values if isinstance(values, dict) else {}
    result = dict(DASHBOARD_DEFAULTS)
    for key in DASHBOARD_DEFAULTS:
        if key not in source:
            continue
        candidate = source[key]
        if isinstance(candidate, bool):
            result[key] = candidate
        elif isinstance(candidate, int) and candidate in (0, 1):
            result[key] = bool(candidate)
        elif isinstance(candidate, str) and candidate.strip().lower() in ("true", "false", "1", "0", "yes", "no", "on", "off"):
            result[key] = candidate.strip().lower() in ("true", "1", "yes", "on")
    return result


class DashboardPreferencesStore(object):
    """Atomic JSON store, isolated per application user on the current device."""

    def __init__(self, data_directory, user_id=None):
        identity = str(user_id or "default-user").strip() or "default-user"
        user_key = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
        self.path = Path(data_directory) / "dashboard_preferences" / (user_key + ".json")

    def load(self):
        try:
            values = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            values = {}
        return normalize_dashboard_preferences(values)

    def save(self, values):
        preferences = normalize_dashboard_preferences(values)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_path = tempfile.mkstemp(
            prefix=".dashboard-preferences-", suffix=".tmp", dir=str(self.path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(preferences, stream, ensure_ascii=False, sort_keys=True, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_path, str(self.path))
        except Exception:
            try:
                os.unlink(temporary_path)
            except OSError:
                pass
            raise
        return preferences
