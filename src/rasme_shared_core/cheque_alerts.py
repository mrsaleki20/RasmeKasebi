"""Idempotent cheque follow-up and in-app notification service.

This service reads the authoritative cheque lifecycle and records per-user
reminders in the cheque registry. It never creates accounting journals or
changes cheque status. External delivery is deliberately a separate callback;
without an enabled, authorized channel, notifications remain in-app only.
"""
import hashlib
import json
import os
import tempfile
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from rasme_shared_core.cheques import DIRECTIONS, DIRECTION_TITLES, STATUS_TITLES


CHEQUE_ALERT_DEFAULTS = {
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
    "received_days_before": 5,
    "issued_days_before": 5,
}

FOLLOW_UP_LABELS = {
    "cheque_received_due_soon": "چک دریافتی نزدیک سررسید",
    "cheque_received_due_today": "چک دریافتی سررسید امروز",
    "cheque_received_overdue": "چک دریافتی سررسیدگذشته",
    "cheque_received_in_clearing": "چک دریافتی در جریان وصول",
    "cheque_received_returned": "چک دریافتی برگشتی",
    "cheque_issued_due_soon": "چک پرداختی نزدیک سررسید",
    "cheque_issued_due_today": "چک پرداختی سررسید امروز",
    "cheque_issued_overdue": "چک پرداختی سررسیدگذشته",
    "cheque_issued_returned": "چک پرداختی برگشتی",
}

EVENT_CATEGORIES = {
    ("received", "in_clearing"): "cheque_event_in_clearing",
    ("received", "collected"): "cheque_event_collected",
    ("received", "collected_cash"): "cheque_event_collected",
    ("issued", "paid"): "cheque_event_paid",
    ("received", "returned"): "cheque_event_returned",
    ("issued", "returned"): "cheque_event_returned",
}

EVENT_TITLES = {
    "cheque_event_in_clearing": "چک دریافتی به بانک تحویل شد و در جریان وصول قرار گرفت",
    "cheque_event_collected": "وصول واقعی چک دریافتی ثبت شد",
    "cheque_event_paid": "پرداخت واقعی چک پرداختی ثبت شد",
    "cheque_event_returned": "برگشت چک ثبت شد و نیازمند پیگیری است",
}


def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _as_date(value, field="تاریخ مبنا"):
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or ""))
    except (TypeError, ValueError):
        raise ValueError("{} معتبر نیست؛ تاریخ باید میلادی و به شکل YYYY-MM-DD باشد.".format(field))


def _safe_days(value, default=5):
    try:
        days = int(value)
    except (TypeError, ValueError):
        days = default
    return max(1, min(60, days))


def normalize_cheque_alert_preferences(values=None):
    """Normalize per-user cheque alert toggles and reminder windows."""
    source = values if isinstance(values, dict) else {}
    result = dict(CHEQUE_ALERT_DEFAULTS)
    for key, default in CHEQUE_ALERT_DEFAULTS.items():
        if key not in source:
            continue
        candidate = source[key]
        if isinstance(default, bool):
            if isinstance(candidate, bool):
                result[key] = candidate
            elif isinstance(candidate, int) and candidate in (0, 1):
                result[key] = bool(candidate)
            elif isinstance(candidate, str) and candidate.strip().lower() in (
                "true", "false", "1", "0", "yes", "no", "on", "off"
            ):
                result[key] = candidate.strip().lower() in ("true", "1", "yes", "on")
        else:
            result[key] = _safe_days(candidate, default)
    return result


class ChequeAlertPreferencesStore(object):
    """Atomic JSON settings, isolated per application user on this device."""

    def __init__(self, data_directory, user_id=None):
        identity = str(user_id or "default-user").strip() or "default-user"
        user_key = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
        self.path = Path(data_directory) / "cheque_alert_preferences" / (user_key + ".json")

    def load(self):
        try:
            values = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            values = {}
        return normalize_cheque_alert_preferences(values)

    def save(self, values):
        preferences = normalize_cheque_alert_preferences(values)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_path = tempfile.mkstemp(
            prefix=".cheque-alert-preferences-", suffix=".tmp", dir=str(self.path.parent)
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


def list_startup_due_cheques(cheque_service, as_of=None, days_ahead=3, preferences=None):
    """Return unresolved maturity reminders for the post-login dialog.

    Upcoming windows use each user's independently configured received/issued
    reminder horizon. Overdue checks stay visible until their real lifecycle
    status is resolved. A received cheque in bank clearing is represented as a
    separate follow-up category, not mislabelled as an overdue cheque.

    This is a read-only query: it creates no reminder rows, accounting entries,
    or cheque status changes.
    """
    if cheque_service is None or not callable(getattr(cheque_service, "list_cheques", None)):
        return []
    today = _as_date(as_of or date.today().isoformat())
    settings = normalize_cheque_alert_preferences(preferences)
    if preferences is None:
        try:
            fallback_days = max(0, min(31, int(days_ahead)))
        except (TypeError, ValueError):
            fallback_days = 3
        received_days = fallback_days
        issued_days = fallback_days
    else:
        received_days = settings["received_days_before"]
        issued_days = settings["issued_days_before"]
    end_date = today + timedelta(days=max(received_days, issued_days))

    # No lower date bound: overdue reminders must persist until the cheque's
    # authoritative status changes, regardless of how long it has been overdue.
    rows = cheque_service.list_cheques(due_to=end_date.isoformat())
    active_statuses = {
        "received": {"received", "transferred"},
        "issued": {"issued"},
    }
    result = []
    for raw in rows or ():
        item = dict(raw)
        direction = str(item.get("direction") or "")
        status = str(item.get("status") or "")
        if direction not in DIRECTIONS:
            continue
        try:
            due = date.fromisoformat(str(item.get("due_date") or ""))
        except (TypeError, ValueError):
            continue
        remaining = (due - today).days

        if direction == "received" and status == "in_clearing":
            # This is a separate, persistent lifecycle follow-up. It remains
            # visible until confirmed collection or another authorized outcome.
            category = "cheque_received_in_clearing"
            if not settings.get("alert_cheque_received_in_clearing", True):
                continue
        else:
            if status not in active_statuses.get(direction, set()):
                continue
            prefix = "cheque_received" if direction == "received" else "cheque_issued"
            if remaining < 0:
                category = prefix + "_overdue"
            elif remaining == 0:
                category = prefix + "_due_today"
            else:
                horizon = received_days if direction == "received" else issued_days
                if remaining > horizon:
                    continue
                category = prefix + "_due_soon"
            if not settings.get("alert_" + category, True):
                continue

        item["remaining_days"] = remaining
        item["alert_category"] = category
        item["direction_title"] = DIRECTION_TITLES.get(direction, "چک")
        item["status_title"] = STATUS_TITLES.get(status, status)
        result.append(item)
    result.sort(key=lambda item: (item.get("due_date") or "", item.get("direction") or "",
                                  item.get("cheque_number") or ""))
    return result


class ChequeAlertService(object):
    """Create deduplicated reminders and status-event notifications from real records."""

    def __init__(self, cheque_service):
        if cheque_service is None or getattr(cheque_service, "database", None) is None:
            raise ValueError("دفتر چک برای راه‌اندازی هشدارها در دسترس نیست.")
        self.cheque_service = cheque_service
        self.database = cheque_service.database

    @staticmethod
    def _key(*parts):
        value = "|".join(str(part or "") for part in parts)
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _classify_follow_up(cheque, today, received_days, issued_days):
        direction = cheque.get("direction")
        status = cheque.get("status")
        prefix = "cheque_received" if direction == "received" else "cheque_issued"
        if direction not in DIRECTIONS:
            return ""
        if status == "returned":
            return prefix + "_returned"
        if direction == "received" and status == "in_clearing":
            return "cheque_received_in_clearing"
        active_statuses = ("received", "transferred") if direction == "received" else ("issued",)
        if status not in active_statuses:
            return ""
        try:
            due = date.fromisoformat(str(cheque.get("due_date") or ""))
        except (TypeError, ValueError):
            return ""
        delta = (due - today).days
        if delta < 0:
            return prefix + "_overdue"
        if delta == 0:
            return prefix + "_due_today"
        horizon = received_days if direction == "received" else issued_days
        if delta <= horizon:
            return prefix + "_due_soon"
        return ""

    def _insert_notification(self, conn, *, key, user_id, cheque_id, category,
                             kind, trigger_date, due_date="", source_event_id="", title=""):
        row_id = str(uuid.uuid4())
        generated_at = _utc_now()
        conn.execute("""INSERT OR IGNORE INTO cheque_alert_notifications(
            id,idempotency_key,user_id,cheque_id,category,notification_kind,
            trigger_date,due_date,source_event_id,title,generated_at,
            delivery_channel,delivery_status
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,'in_app','available')""", (
            row_id, key, str(user_id), str(cheque_id), str(category), str(kind),
            str(trigger_date), str(due_date or ""), str(source_event_id or ""),
            str(title or ""), generated_at,
        ))
        return conn.execute(
            "SELECT id FROM cheque_alert_notifications WHERE idempotency_key=?", (key,)
        ).fetchone()[0]

    def evaluate(self, user_id, as_of=None, preferences=None, event_lookback_days=7):
        """Generate today's due reminders and recent lifecycle notices once per user.

        ``as_of`` is injectable for deterministic tests. In production it uses the
        computer's local date, matching the date shown by the desktop application.
        """
        user_id = str(user_id or "system")
        today = _as_date(as_of or date.today().isoformat())
        settings = normalize_cheque_alert_preferences(preferences)
        received_days = settings["received_days_before"]
        issued_days = settings["issued_days_before"]
        today_text = today.isoformat()
        now = _utc_now()
        lookback = max(1, min(30, int(event_lookback_days or 7)))
        since_text = (datetime.now(timezone.utc) - timedelta(days=lookback)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

        with self.database.transaction() as conn:
            cheques = conn.execute(
                "SELECT * FROM cheques ORDER BY due_date ASC,cheque_number ASC"
            ).fetchall()
            for raw in cheques:
                cheque = dict(raw)
                category = self._classify_follow_up(cheque, today, received_days, issued_days)
                if not category or not settings.get("alert_" + category, True):
                    continue
                title = FOLLOW_UP_LABELS.get(category, "پیگیری چک")
                key = self._key("follow_up", user_id, cheque["id"], category, today_text)
                self._insert_notification(
                    conn, key=key, user_id=user_id, cheque_id=cheque["id"],
                    category=category, kind="follow_up", trigger_date=today_text,
                    due_date=cheque.get("due_date"), title=title,
                )

            recent_events = conn.execute("""SELECT e.id,e.cheque_id,e.to_status,e.event_at,e.note,
                    c.direction,c.due_date
                FROM cheque_status_events e JOIN cheques c ON c.id=e.cheque_id
                WHERE e.event_at>=? ORDER BY e.event_at DESC,e.id DESC LIMIT 500""",
                (since_text,),
            ).fetchall()
            for event in recent_events:
                category = EVENT_CATEGORIES.get((event["direction"], event["to_status"]))
                if not category or not settings.get("alert_" + category, True):
                    continue
                event_date = str(event["event_at"] or today_text)[:10]
                key = self._key("status_event", user_id, event["id"])
                self._insert_notification(
                    conn, key=key, user_id=user_id, cheque_id=event["cheque_id"],
                    category=category, kind="status_event", trigger_date=event_date,
                    due_date=event["due_date"], source_event_id=event["id"],
                    title=EVENT_TITLES.get(category, "تغییر وضعیت چک"),
                )

        return self.list_dashboard_alerts(
            user_id, as_of=today_text, preferences=settings, event_lookback_days=lookback
        )

    def list_dashboard_alerts(self, user_id, as_of=None, preferences=None, event_lookback_days=7):
        user_id = str(user_id or "system")
        today = _as_date(as_of or date.today().isoformat())
        settings = normalize_cheque_alert_preferences(preferences)
        today_text = today.isoformat()
        lookback_start = (datetime.now(timezone.utc) - timedelta(days=max(1, min(30, int(event_lookback_days or 7))))).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ"
        )
        rows = self.database.connection.execute("""SELECT n.*,c.direction,c.cheque_number,
                c.bank_name,c.party_name_snapshot,c.amount_minor,c.currency_code,c.due_date AS cheque_due_date,
                c.status AS cheque_status,c.current_holder_name_snapshot
            FROM cheque_alert_notifications n JOIN cheques c ON c.id=n.cheque_id
            WHERE n.user_id=? AND (
                (n.notification_kind='follow_up' AND n.trigger_date=?) OR
                (n.notification_kind='status_event' AND n.generated_at>=?)
            ) ORDER BY CASE n.notification_kind WHEN 'status_event' THEN 0 ELSE 1 END,
                n.generated_at DESC,c.due_date ASC,c.cheque_number ASC""",
            (user_id, today_text, lookback_start),
        ).fetchall()
        result = []
        for raw in rows:
            item = dict(raw)
            category = item.get("category") or ""
            if not settings.get("alert_" + category, True):
                continue
            # The SQL alias keeps the source columns distinct; the classifier
            # consumes the canonical ``status`` key used by live cheque rows.
            item["status"] = item.get("cheque_status", "")
            if item.get("notification_kind") == "follow_up":
                current_category = self._classify_follow_up(
                    item, today, settings["received_days_before"], settings["issued_days_before"]
                )
                # A stale reminder disappears immediately after a real lifecycle transition.
                if current_category != category:
                    continue
            item["due_date"] = item.pop("cheque_due_date", "")
            item["status"] = item.pop("cheque_status", "")
            item["status_title"] = STATUS_TITLES.get(item["status"], item["status"])
            item["title"] = item.get("title") or FOLLOW_UP_LABELS.get(category, "پیگیری چک")
            result.append(item)
        return result

    def record_delivery_result(self, alert_id, channel, succeeded, error=""):
        """Persist a delivery result supplied by an authorized external sender.

        This project branch currently has no configured Bale sender, so the app
        does not call this method automatically or claim that external messages
        were sent. It is provided as the auditable integration seam for a later
        configured channel.
        """
        channel = str(channel or "").strip()
        if not channel:
            raise ValueError("کانال ارسال مشخص نشده است.")
        status = "sent" if bool(succeeded) else "failed"
        now = _utc_now()
        cursor = self.database.connection.execute("""UPDATE cheque_alert_notifications
            SET delivery_channel=?,delivery_status=?,sent_at=?,attempts=attempts+1,last_error=?
            WHERE id=?""", (
            channel, status, now if succeeded else "", "" if succeeded else str(error or "نامشخص")[:1000],
            str(alert_id),
        ))
        if cursor.rowcount != 1:
            raise ValueError("اعلان موردنظر پیدا نشد.")
        return self.database.connection.execute(
            "SELECT * FROM cheque_alert_notifications WHERE id=?", (str(alert_id),)
        ).fetchone()

    def mark_read(self, user_id, alert_id):
        cursor = self.database.connection.execute("""UPDATE cheque_alert_notifications
            SET read_at=? WHERE id=? AND user_id=?""", (_utc_now(), str(alert_id), str(user_id or "system")))
        return cursor.rowcount == 1

    def get_follow_up_summary(self, as_of=None, preferences=None):
        """Return counts and currency-separated amounts for follow-up reporting."""
        today = _as_date(as_of or date.today().isoformat())
        settings = normalize_cheque_alert_preferences(preferences)
        rows = self.database.connection.execute("SELECT * FROM cheques ORDER BY due_date,cheque_number").fetchall()
        counts = {}
        amounts = {}
        for raw in rows:
            cheque = dict(raw)
            category = self._classify_follow_up(
                cheque, today, settings["received_days_before"], settings["issued_days_before"]
            )
            if not category or not settings.get("alert_" + category, True):
                continue
            counts[category] = counts.get(category, 0) + 1
            currency = cheque.get("currency_code") or "IRT"
            bucket = amounts.setdefault(category, {}).setdefault(currency, 0)
            amounts[category][currency] = bucket + int(cheque.get("amount_minor") or 0)
        return {"counts": counts, "amounts_by_currency": amounts, "as_of": today.isoformat()}
