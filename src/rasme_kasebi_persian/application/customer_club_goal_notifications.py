# -*- coding: utf-8 -*-
"""Manager-controlled automatic customer-club goal-achievement messages.

Only confirmed sales snapshots and an exact, active customer-to-club-bot binding
are used. Messages are placed in the independent club-bot outbox; this service
never sends network requests on an invoice-confirmation call.
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from rasme_kasebi_persian.core.jalali import gregorian_to_jalali, jalali_to_gregorian
from rasme_shared_core.customer_club_targets import (
    CustomerClubTargetsStore, CustomerClubNotificationsStore,
    list_customer_club_product_target_rows,
)
from rasme_shared_core.messaging import normalize_phone
from rasme_shared_core.persian_text import (
    normalize_persian_input_text, rtl_money_text, strip_bidi_format_controls, to_persian_digits,
)

EVENT_KEY_TYPE = "customer_club_goal_reached"
BASELINE_EVENT = "customer_club_goal_baseline"
PERIOD_TITLES = {
    "jalali_month_current": "ماه شمسی جاری",
    "jalali_month_previous": "ماه شمسی قبل",
    "jalali_quarter_current": "سه‌ماههٔ شمسی جاری",
    "jalali_year_current": "سال شمسی جاری",
    "all_time": "تمام سوابق",
}


def _period_bounds(period_key, today=None):
    today = today or date.today()
    jy, jm, _day = gregorian_to_jalali(today)
    if period_key == "all_time":
        return None, None, PERIOD_TITLES[period_key]
    if period_key == "jalali_month_current":
        sy, sm = jy, jm
        ey, em = (jy + 1, 1) if jm == 12 else (jy, jm + 1)
    elif period_key == "jalali_month_previous":
        sy, sm = (jy - 1, 12) if jm == 1 else (jy, jm - 1)
        ey, em = jy, jm
    elif period_key == "jalali_quarter_current":
        sy, sm = jy, ((jm - 1) // 3) * 3 + 1
        ey, em = (jy + 1, 1) if sm == 10 else (jy, sm + 3)
    elif period_key == "jalali_year_current":
        sy, sm, ey, em = jy, 1, jy + 1, 1
    else:
        raise ValueError("بازهٔ هدف معتبر نیست.")
    return (jalali_to_gregorian(sy, sm, 1).isoformat(),
            jalali_to_gregorian(ey, em, 1).isoformat(),
            PERIOD_TITLES[period_key])


def _date_in_period(value, start, end):
    text = str(value or "")[:10]
    return bool(text) and (not start or text >= start) and (not end or text < end)


def _fa_int(value):
    try:
        number = int(value or 0)
    except (TypeError, ValueError, OverflowError):
        number = 0
    return to_persian_digits("{:,}".format(number).replace(",", "٬"))


def _format_decimal(value):
    try:
        number = Decimal(str(value or "0"))
    except (InvalidOperation, TypeError, ValueError):
        number = Decimal("0")
    rendered = format(number, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return to_persian_digits(rendered.replace(".", "٫"))


def _measure(target, value):
    target_type = str(target.get("target_type") or "")
    if target_type == "net_sales":
        currency = {"IRR": "ریال", "IRT": "تومان"}.get(
            str(target.get("currency") or "IRT").upper(), "تومان")
        return rtl_money_text(_fa_int(int(Decimal(value))), currency)
    if target_type == "invoice_count":
        return "{} فاکتور".format(_fa_int(int(Decimal(value))))
    return "{} {}".format(_format_decimal(value), str(target.get("unit_name") or "واحد"))


class CustomerClubGoalNotificationService(object):
    """Scan goal progress and queue one safe notification per customer/goal/period."""

    def __init__(self, data_directory, messaging_service, party_service, sales_service):
        self.data_directory = str(data_directory or "")
        self.messaging = messaging_service
        self.party_service = party_service
        self.sales_service = sales_service
        self.targets_store = CustomerClubTargetsStore(self.data_directory)
        self.notifications_store = CustomerClubNotificationsStore(self.data_directory)
        self._installed_service_ids = set()

    def install(self, sales_service=None):
        """Trigger a restricted scan after a sales invoice is confirmed successfully."""
        service = sales_service or self.sales_service
        if service is None or id(service) in self._installed_service_ids:
            return False
        original = getattr(service, "confirm_invoice", None)
        if not callable(original):
            return False

        def wrapped(*args, **kwargs):
            result = original(*args, **kwargs)
            try:
                status = str((result or {}).get("status") or "")
                party_id = str((result or {}).get("customer_party_id") or "").strip()
                if status == "تأییدشده" and party_id:
                    self.process_due_notifications(customer_ids={party_id})
            except Exception:
                # Notifications are optional; a committed invoice must never fail
                # because the separate club-bot service is unavailable.
                pass
            return result

        wrapped.__name__ = getattr(original, "__name__", "confirm_invoice")
        wrapped.__doc__ = getattr(original, "__doc__", None)
        setattr(service, "confirm_invoice", wrapped)
        self._installed_service_ids.add(id(service))
        return True

    def _active_customers(self):
        """Fail closed unless a phone is unique among all active parties."""
        if self.party_service is None:
            return {}
        rows = self.party_service.list_parties(role="", status="فعال") or []
        phone_owners = {}
        by_id = {}
        for raw in rows:
            party = dict(raw or {})
            party_id = str(party.get("id") or "").strip()
            phone = normalize_phone(party.get("mobile"))
            if party_id:
                by_id[party_id] = party
            if phone and party_id:
                phone_owners.setdefault(phone, set()).add(party_id)
        active_customers = {}
        for party_id, party in by_id.items():
            roles = tuple(party.get("roles") or ())
            phone = normalize_phone(party.get("mobile"))
            if (not int(party.get("is_active", 1) or 0) or "customer" not in roles
                    or not phone or phone_owners.get(phone) != {party_id}):
                continue
            active_customers[party_id] = dict(party, _normalized_phone=phone)
        return active_customers

    def _current_achievements(self, settings):
        target_payload = self.targets_store.load()
        targets = [dict(item) for item in target_payload.get("targets", ())
                   if item.get("enabled", True)]
        if not targets:
            return []
        parties = self._active_customers()
        if not parties:
            return []

        needs_sales_rows = any(str(t.get("target_type") or "") != "product_quantity" for t in targets)
        needs_product_rows = any(str(t.get("target_type") or "") == "product_quantity" for t in targets)
        sales_rows = list(self.sales_service.list_customer_club_point_rows() or []) if needs_sales_rows else []
        product_rows = list_customer_club_product_target_rows(self.sales_service) if needs_product_rows else []
        now = date.today()
        output = []
        for target in targets:
            target_type = str(target.get("target_type") or "")
            start, end, period_label = _period_bounds(str(target.get("period") or "all_time"), today=now)
            period_key = "{}..{}".format(start or "ابتدا", end or "اکنون")
            goal = Decimal(str(target.get("target_value") or "0"))
            if not goal.is_finite() or goal <= 0:
                continue
            actual_by_party = {}
            source_rows = product_rows if target_type == "product_quantity" else sales_rows
            for row in source_rows:
                row = dict(row or {})
                customer_id = str(row.get("customer_id") or "").strip()
                if customer_id not in parties or not _date_in_period(row.get("date"), start, end):
                    continue
                if target_type == "product_quantity":
                    if str(row.get("product_id") or "") != str(target.get("product_id") or ""):
                        continue
                    try:
                        amount = Decimal(str(row.get("quantity") or "0"))
                    except (InvalidOperation, TypeError, ValueError):
                        continue
                    if amount <= 0:
                        continue
                else:
                    try:
                        net = max(0, int(row.get("net") or 0))
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if target_type == "net_sales":
                        if str(row.get("currency") or "") != str(target.get("currency") or "IRT"):
                            continue
                        amount = Decimal(net)
                    elif target_type == "invoice_count":
                        if net <= 0:
                            continue
                        amount = Decimal("1")
                    else:
                        continue
                current = actual_by_party.setdefault(customer_id, Decimal("0"))
                actual_by_party[customer_id] = current + amount

            for customer_id, actual in actual_by_party.items():
                if actual < goal:
                    continue
                party = parties.get(customer_id)
                if not party:
                    continue
                # Compute achievement independent of the bot-link state. During
                # baseline initialization, even a not-yet-linked customer must be
                # marked as pre-existing; otherwise they could receive a stale,
                # retroactive congratulation days after linking. For new events,
                # enqueue_for_linked_party_once refuses an absent/stale link without
                # claiming the event, so a newly achieved goal can still be queued
                # after the customer completes the verified link.
                key = "{}|{}|{}".format(str(target.get("target_id") or ""), customer_id, period_key)
                if not bool(settings.get("notify_once", True)):
                    key += "|{}".format(now.isoformat())
                measure = _measure(target, actual)
                goal_measure = _measure(target, goal)
                remaining = max(Decimal("0"), goal - actual)
                remaining_measure = _measure(target, remaining)
                values = {
                    "customer": str(party.get("display_name") or "مشتری عزیز"),
                    "target": str(target.get("name") or "هدف فروش"),
                    "progress": "۱۰۰٪",
                    "remaining": remaining_measure,
                    "reward": str(target.get("reward_text") or "طبق تنظیم هدف"),
                    "period": period_label,
                }
                template = str(settings.get("message_template") or "")
                try:
                    message = template.format(**values)
                except (KeyError, ValueError, IndexError):
                    # Invalid custom templates fail closed; never send raw braces
                    # or partially rendered text to a customer.
                    continue
                message = strip_bidi_format_controls(
                    normalize_persian_input_text(message, convert_digits=True)
                ).strip()
                if not message or len(message) > 3500:
                    continue
                output.append({
                    "event_key": key, "customer_id": customer_id,
                    "customer": values["customer"], "target_id": str(target.get("target_id") or ""),
                    "target": values["target"], "period": period_label,
                    "message": message, "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "actual": str(actual), "goal": str(goal), "actual_measure": measure,
                    "goal_measure": goal_measure, "party": party,
                })
        return output

    def _baseline_marker(self, settings):
        try:
            generation = max(0, int(settings.get("auto_generation", 0) or 0))
        except (TypeError, ValueError):
            generation = 0
        return "v{}".format(generation)

    def initialize_baseline(self):
        """Mark currently achieved, already-linked goals as baseline without sending."""
        settings = self.notifications_store.load()
        if not (settings.get("enabled") and settings.get("auto_send")):
            return {"status": "disabled", "baseline": 0}
        # Baseline calculation is read-only with respect to sales/accounting and
        # does not need an active bot sender. Record the activation boundary even
        # while the manager has not finished configuring the bot, so achievements
        # that predate activation are not sent retroactively after setup.
        marker = self._baseline_marker(settings)
        if self.messaging.has_claimed_event(BASELINE_EVENT, marker):
            return {"status": "already_initialized", "baseline": 0}
        achievements = self._current_achievements(settings)
        marked = 0
        for item in achievements:
            if self.messaging.claim_event(EVENT_KEY_TYPE, item["event_key"]):
                marked += 1
        self.messaging.claim_event(BASELINE_EVENT, marker)
        return {"status": "initialized", "baseline": marked}

    def process_due_notifications(self, customer_ids=None):
        """Queue newly achieved goals; idempotency is enforced inside the outbox DB."""
        settings = self.notifications_store.load()
        if not (settings.get("enabled") and settings.get("auto_send")):
            return {"status": "disabled", "queued": 0, "already_queued": 0}
        marker = self._baseline_marker(settings)
        if not self.messaging.has_claimed_event(BASELINE_EVENT, marker):
            # First scan is intentionally a baseline. No historical goal is
            # retroactively sent just because the manager enables automation.
            result = self.initialize_baseline()
            return dict(result, queued=0, already_queued=0)
        if not self.messaging.is_sending_enabled():
            return {"status": "sender_unavailable", "queued": 0, "already_queued": 0}

        wanted_ids = {str(value) for value in (customer_ids or ()) if str(value or "").strip()}
        queued = already = skipped = 0
        for item in self._current_achievements(settings):
            if wanted_ids and item["customer_id"] not in wanted_ids:
                continue
            try:
                result = self.messaging.enqueue_for_linked_party_once(
                    item["party"], item["event_key"], item["message"],
                    category=EVENT_KEY_TYPE, actor="سیستم باشگاه مشتریان",
                )
            except Exception:
                skipped += 1
                continue
            if result.get("queued") or result.get("already_queued"):
                if result.get("queued"):
                    queued += 1
                else:
                    already += 1
                self.notifications_store.record_auto_event(dict(
                    item, status=("در صف ارسال خودکار ربات باشگاه"),
                ))
            elif result.get("status") == "not_linked":
                skipped += 1
        return {"status": "processed", "queued": queued,
                "already_queued": already, "skipped": skipped}
