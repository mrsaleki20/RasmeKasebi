# -*- coding: utf-8 -*-
"""Manager-controlled automatic non-goal events for the customer-club Bale bot.

This service is read-only against sales and the points ledger. It may add messages
only to the separately licensed customer-club outbox and uses idempotent event keys.
"""
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json
import os
import tempfile
import time

from rasme_shared_core.customer_club_auto_messages import (
    CustomerClubAutoMessagesStore, EVENT_DEFINITIONS, read_auto_notification_status,
)
from rasme_shared_core.customer_club_targets import (
    CustomerClubTargetsStore, list_customer_club_product_target_rows,
)
from rasme_shared_core.messaging import (
    normalize_phone, _acquire_process_file_lock, _release_process_file_lock,
)
from rasme_shared_core.persian_text import (
    normalize_persian_input_text, strip_bidi_format_controls, to_persian_digits,
)
from rasme_kasebi_persian.core.jalali import gregorian_to_jalali, jalali_to_gregorian
from rasme_kasebi_persian.application.customer_club_goal_notifications import (
    _date_in_period, _measure, _period_bounds,
)
from rasme_kasebi_persian.ui.customer_club_screen import (
    CustomerClubPointsLedgerStore, CustomerClubPolicyStore,
    _add_calendar_months,
)

EVENT_CATEGORIES = {
    "points_available": "customer_club_points_available",
    "goal_near": "customer_club_goal_near",
    "reward_available": "customer_club_reward_available",
    "points_expiry": "customer_club_points_expiry_reminder",
}
BASELINE_SUFFIX = "_baseline"
_SPENDABLE_DELTA_TYPES = {
    "settlement_reconciliation", "points_redemption", "points_redeemed",
    "points_redemption_reversal", "points_expired", "reward_redemption",
}


def _fa_int(value):
    try:
        number = int(value or 0)
    except (TypeError, ValueError, OverflowError):
        number = 0
    return to_persian_digits("{:,}".format(number).replace(",", "٬"))


def _format_percent(actual, goal):
    try:
        percentage = int((Decimal(actual) * Decimal(100)) / Decimal(goal))
    except (InvalidOperation, TypeError, ValueError, ZeroDivisionError):
        percentage = 0
    return "{}٪".format(_fa_int(max(0, min(999, percentage))))


def _jalali_date(value):
    if isinstance(value, datetime):
        value = value.date()
    if not isinstance(value, date):
        return "—"
    jy, jm, jd = gregorian_to_jalali(value)
    return to_persian_digits("{:04d}/{:02d}/{:02d}".format(jy, jm, jd))


class CustomerClubAutoNotificationService(object):
    """Poll safe local event sources and enqueue only to a currently linked customer."""

    def __init__(self, data_directory, messaging_service, party_service, sales_service):
        self.data_directory = str(data_directory or "")
        self.messaging = messaging_service
        self.party_service = party_service
        self.sales_service = sales_service
        self.settings_store = CustomerClubAutoMessagesStore(self.data_directory)
        self.targets_store = CustomerClubTargetsStore(self.data_directory)
        self.points_store = CustomerClubPointsLedgerStore(self.data_directory)
        self.policy_store = CustomerClubPolicyStore(self.data_directory)
        self.status_path = os.path.join(
            self.data_directory, "ui_preferences", "customer_club_auto_notification_status.json",
        ) if self.data_directory else ""

    def _update_status_document(self, values, mark_scan=False):
        """Merge non-sensitive diagnostics under a process lock and atomic replace.

        The desktop UI and headless worker may write scan/delivery diagnostics at
        nearly the same time. Keep their fields independent so the last scan does
        not erase the last real outbox result (or vice versa).
        """
        if not self.status_path:
            return False
        lock = _acquire_process_file_lock(self.status_path + ".lock")
        if lock is None:
            return False
        temporary = ""
        try:
            payload = {}
            if os.path.isfile(self.status_path):
                try:
                    with open(self.status_path, "r", encoding="utf-8") as handle:
                        existing = json.load(handle)
                    if not isinstance(existing, dict):
                        return False
                    if int(existing.get("version", 0) or 0) not in (0, 1):
                        return False
                    payload.update(existing)
                except (OSError, ValueError, TypeError):
                    # A malformed diagnostics file is not an authoritative store;
                    # leave it alone rather than overwriting unknown content.
                    return False
            payload.update(dict(values or {}))
            payload["version"] = 1
            if mark_scan:
                payload.update({
                    "last_scan_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "last_scan_epoch": time.time(),
                })
            folder = os.path.dirname(self.status_path)
            os.makedirs(folder, exist_ok=True)
            fd, temporary = tempfile.mkstemp(
                prefix=".customer-club-auto-status-", suffix=".tmp", dir=folder,
            )
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.status_path)
            temporary = ""
            return True
        except Exception:
            # Diagnostic persistence must never block normal notification processing.
            return False
        finally:
            if temporary:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
            _release_process_file_lock(lock)

    def _write_status(self, result):
        """Persist non-sensitive scan counters for the manager settings UI.

        Do not include customer IDs, chat IDs, message bodies, tokens, or exception text.
        This file is diagnostic metadata only; it is not an authoritative event ledger.
        """
        self._update_status_document(result, mark_scan=True)

    def record_outbox_delivery(self, result=None):
        """Persist the latest customer-club outbox pass without sensitive data.

        Only numeric counters, a fixed status key and timestamps are stored. No
        recipient, message, token, or exception details are copied into this file.
        """
        result = dict(result or {})
        def counter(name):
            try:
                return max(0, int(result.get(name, 0) or 0))
            except (TypeError, ValueError, OverflowError):
                return 0

        sent = counter("sent")
        failed = counter("failed")
        retried = counter("retried")
        attempted = counter("attempted")
        awaiting = counter("awaiting")
        expired = counter("expired")
        busy = bool(result.get("busy"))
        worker_error = bool(result.get("worker_error"))
        # Empty periodic polls are normal. Keep the last meaningful queue activity
        # visible instead of replacing its result with zeros every five seconds.
        if not (worker_error or busy or sent or failed or retried or attempted or expired):
            return False
        if worker_error:
            status_key = "worker_error"
        elif busy:
            status_key = "busy"
        elif failed and (sent or retried):
            status_key = "mixed"
        elif failed:
            status_key = "failed"
        elif retried:
            status_key = "retrying"
        elif sent:
            status_key = "sent"
        elif awaiting:
            status_key = "awaiting_link"
        else:
            status_key = "idle"
        status_messages = {
            "worker_error": "پردازش صف باشگاه با خطا روبه‌رو شد؛ گزارش فنی محلی را بررسی کن.",
            "busy": "صف توسط پردازش دیگری در حال رسیدگی است.",
            "mixed": "بخشی از صف با موفقیت ارسال شد و بخشی خطا یا تلاش مجدد دارد.",
            "failed": "در آخرین نوبت صف، ارسال ناموفق ثبت شد.",
            "retrying": "بعضی پیام‌ها برای تلاش مجدد زمان‌بندی شدند.",
            "sent": "بله برای ارسال یک یا چند پیام پاسخ موفق برگرداند.",
            "awaiting_link": "برخی پیام‌ها منتظر اتصال معتبر مشتری هستند.",
            "idle": "در آخرین نوبت، پیام آمادهٔ ارسال وجود نداشت.",
        }
        now = datetime.now().astimezone()
        values = {
            "last_delivery_at": now.isoformat(timespec="seconds"),
            "last_delivery_epoch": time.time(),
            "delivery_status": status_key,
            "delivery_status_message": status_messages[status_key],
            "delivery_sent": sent,
            "delivery_failed": failed,
            "delivery_retried": retried,
            "delivery_attempted": attempted,
            "delivery_awaiting": awaiting,
            "delivery_expired": expired,
        }
        return self._update_status_document(values, mark_scan=False)

    @staticmethod
    def read_status(data_directory):
        """Read the most recent non-sensitive status, if one has been recorded."""
        return read_auto_notification_status(data_directory)

    def _active_customers(self):
        """Return only active customer records with globally unique normalized phone numbers."""
        if self.party_service is None:
            return {}
        rows = self.party_service.list_parties(role="", status="فعال") or []
        by_id, phone_owners = {}, {}
        for raw in rows:
            party = dict(raw or {})
            party_id = str(party.get("id") or "").strip()
            phone = normalize_phone(party.get("mobile"))
            if party_id:
                by_id[party_id] = party
            if party_id and phone:
                phone_owners.setdefault(phone, set()).add(party_id)
        result = {}
        for party_id, party in by_id.items():
            roles = tuple(party.get("roles") or ())
            phone = normalize_phone(party.get("mobile"))
            if (not int(party.get("is_active", 1) or 0) or "customer" not in roles
                    or not phone or phone_owners.get(phone) != {party_id}):
                continue
            result[party_id] = dict(party, _normalized_phone=phone)
        return result

    @staticmethod
    def _event_message(event_key, event_settings, values):
        template = str(event_settings.get("message_template") or "")
        try:
            message = template.format(**values)
        except (KeyError, ValueError, IndexError):
            return ""
        message = strip_bidi_format_controls(
            normalize_persian_input_text(message, convert_digits=True)
        ).strip()
        if not message or len(message) > 3500:
            return ""
        return message

    def _points_available_candidates(self, settings, parties, entries):
        config = settings["events"]["points_available"]
        if not config.get("enabled"):
            return []
        balances = CustomerClubPointsLedgerStore._totals(entries)[3]
        output = []
        for entry in entries:
            if str(entry.get("entry_type") or "") != "settlement_reconciliation":
                continue
            try:
                delta = int(entry.get("delta_points") or 0)
            except (TypeError, ValueError):
                continue
            if delta <= 0:
                continue
            customer_id = str(entry.get("customer_id") or "").strip()
            party = parties.get(customer_id)
            event_id = str(entry.get("entry_id") or "").strip()
            if not party or not event_id:
                continue
            try:
                balance = int(entry.get("available_points_after"))
            except (TypeError, ValueError):
                balance = int(balances.get(customer_id, 0))
            message = self._event_message("points_available", config, {
                "customer": str(party.get("display_name") or "مشتری عزیز"),
                "points": _fa_int(delta), "balance": _fa_int(balance),
            })
            if message:
                output.append({"party": party, "event_key": event_id, "message": message})
        return output

    def _goal_near_candidates(self, settings, parties):
        config = settings["events"]["goal_near"]
        if not config.get("enabled") or not parties:
            return []
        try:
            targets = [dict(item) for item in self.targets_store.load().get("targets", ()) if item.get("enabled", True)]
        except Exception:
            return []
        if not targets or self.sales_service is None:
            return []
        needs_sales = any(str(t.get("target_type") or "") != "product_quantity" for t in targets)
        needs_products = any(str(t.get("target_type") or "") == "product_quantity" for t in targets)
        try:
            sales_rows = list(self.sales_service.list_customer_club_point_rows() or []) if needs_sales else []
        except Exception:
            sales_rows = []
        try:
            product_rows = list_customer_club_product_target_rows(self.sales_service) if needs_products else []
        except Exception:
            product_rows = []
        threshold = int(config.get("threshold_percent", 80) or 80)
        today = date.today()
        output = []
        for target in targets:
            target_type = str(target.get("target_type") or "")
            if target_type not in ("net_sales", "invoice_count", "product_quantity"):
                continue
            try:
                goal = Decimal(str(target.get("target_value") or "0"))
            except (InvalidOperation, TypeError, ValueError):
                continue
            if not goal.is_finite() or goal <= 0:
                continue
            start, end, period_label = _period_bounds(str(target.get("period") or "all_time"), today=today)
            period_key = "{}..{}".format(start or "ابتدا", end or "اکنون")
            actual_by_customer = {}
            source_rows = product_rows if target_type == "product_quantity" else sales_rows
            for raw in source_rows:
                row = dict(raw or {})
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
                    if net <= 0:
                        continue
                    if target_type == "net_sales":
                        if str(row.get("currency") or "") != str(target.get("currency") or "IRT"):
                            continue
                        amount = Decimal(net)
                    else:
                        amount = Decimal(1)
                actual_by_customer[customer_id] = actual_by_customer.get(customer_id, Decimal("0")) + amount

            for customer_id, actual in actual_by_customer.items():
                if actual >= goal or actual <= 0:
                    continue
                percent = (actual * Decimal(100)) / goal
                if percent < threshold:
                    continue
                party = parties.get(customer_id)
                if not party:
                    continue
                remaining = max(Decimal("0"), goal - actual)
                message = self._event_message("goal_near", config, {
                    "customer": str(party.get("display_name") or "مشتری عزیز"),
                    "target": str(target.get("name") or "هدف فروش"),
                    "progress": _format_percent(actual, goal),
                    "remaining": _measure(target, remaining),
                    "reward": str(target.get("reward_text") or "پاداش جداگانه‌ای برای این هدف تعریف نشده است."),
                    "period": period_label,
                })
                if not message:
                    continue
                event_key = "{}|{}|{}|{}".format(
                    str(target.get("target_id") or ""), customer_id, period_key, threshold,
                )
                output.append({"party": party, "event_key": event_key, "message": message})
        return output

    def _reward_available_candidates(self, settings, parties, entries):
        config = settings["events"]["reward_available"]
        if not config.get("enabled") or not parties:
            return []
        try:
            policy = self.policy_store.load()
        except Exception:
            return []
        rewards = [dict(item) for item in policy.get("rewards", ()) if item.get("enabled", True)]
        if not rewards:
            return []

        # Compute the event that most recently moved each customer from below a
        # reward's threshold to at/above it. This supports repeatable gifts after
        # a later earn/spend cycle without announcing the same balance each scan.
        balances = {}
        epochs = {}
        redeemed = set()
        ordered_rewards = [(str(item.get("reward_id") or ""), max(1, int(item.get("required_points") or 1)), item)
                           for item in rewards]
        for entry in entries:
            customer_id = str(entry.get("customer_id") or "").strip()
            entry_type = str(entry.get("entry_type") or "")
            if not customer_id:
                continue
            if entry_type == "reward_redemption":
                redeemed.add((customer_id, str(entry.get("reward_id") or "")))
            if entry_type not in _SPENDABLE_DELTA_TYPES:
                continue
            try:
                delta = int(entry.get("delta_points") or 0)
            except (TypeError, ValueError):
                continue
            before = int(balances.get(customer_id, 0))
            after = before + delta
            event_id = str(entry.get("entry_id") or "").strip()
            balances[customer_id] = after
            for reward_id, required, reward in ordered_rewards:
                marker = (customer_id, reward_id)
                if before < required <= after and event_id:
                    epochs[marker] = event_id
                if after < required:
                    epochs.pop(marker, None)

        output = []
        for customer_id, party in parties.items():
            balance = int(balances.get(customer_id, 0))
            if balance <= 0:
                continue
            for reward_id, required, reward in ordered_rewards:
                marker = (customer_id, reward_id)
                epoch = epochs.get(marker)
                if not epoch or balance < required:
                    continue
                if not bool(reward.get("repeatable", False)) and (customer_id, reward_id) in redeemed:
                    continue
                message = self._event_message("reward_available", config, {
                    "customer": str(party.get("display_name") or "مشتری عزیز"),
                    "reward": str(reward.get("name") or "هدیهٔ باشگاه"),
                    "required_points": _fa_int(required), "balance": _fa_int(balance),
                })
                if message:
                    output.append({
                        "party": party, "event_key": "{}|{}|{}".format(customer_id, reward_id, epoch),
                        "message": message,
                    })
        return output

    def _points_expiry_candidates(self, settings, parties, entries):
        config = settings["events"]["points_expiry"]
        if not config.get("enabled") or not parties:
            return []
        try:
            policy = self.policy_store.load()
            if not policy.get("expiry_enabled"):
                return []
            months = int(policy.get("expiry_months") or 0)
            if months < 1 or months > 120:
                return []
            lots_by_customer = CustomerClubPointsLedgerStore._point_lots_as_of(entries)
            available_balances = CustomerClubPointsLedgerStore._totals(entries)[3]
        except Exception:
            return []
        now = datetime.now().astimezone()
        days_before = int(config.get("days_before", 30) or 30)
        grouped = {}
        for customer_id, party in parties.items():
            lots = lots_by_customer.get(customer_id, [])
            lot_total = sum(max(0, int(lot.get("points") or 0)) for lot in lots)
            if lot_total != max(0, int(available_balances.get(customer_id, 0))):
                # Never announce a calculated expiration if the immutable lot history
                # does not reconcile to the authoritative spendable balance.
                continue
            for lot in lots:
                points = max(0, int(lot.get("points") or 0))
                created = lot.get("created_at")
                if points <= 0 or not isinstance(created, datetime):
                    continue
                expiry_at = _add_calendar_months(created, months)
                days_left = (expiry_at.date() - now.date()).days
                if days_left < 0 or days_left > days_before:
                    continue
                date_key = expiry_at.date().isoformat()
                marker = (customer_id, date_key)
                if marker not in grouped:
                    grouped[marker] = {"party": party, "points": 0, "expiry_at": expiry_at, "days_left": days_left}
                grouped[marker]["points"] += points
                grouped[marker]["days_left"] = min(grouped[marker]["days_left"], days_left)
        output = []
        for (customer_id, date_key), value in grouped.items():
            party = value["party"]
            message = self._event_message("points_expiry", config, {
                "customer": str(party.get("display_name") or "مشتری عزیز"),
                "points": _fa_int(value["points"]),
                "expiry_date": _jalali_date(value["expiry_at"]),
                "days_left": _fa_int(value["days_left"]),
            })
            if message:
                output.append({"party": party, "event_key": "{}|{}".format(customer_id, date_key), "message": message})
        return output

    def _candidate_groups(self, settings=None):
        settings = settings or self.settings_store.load()
        parties = self._active_customers()
        try:
            entries = self.points_store.load().get("entries", [])
        except Exception:
            entries = []
        return {
            "points_available": self._points_available_candidates(settings, parties, entries),
            "goal_near": self._goal_near_candidates(settings, parties),
            "reward_available": self._reward_available_candidates(settings, parties, entries),
            "points_expiry": self._points_expiry_candidates(settings, parties, entries),
        }

    def initialize_baselines(self):
        """Mark existing matching states when a manager first enables an event.

        Existing ledger rows/threshold states are not sent retroactively. A later
        state change creates an event key that the outbox can queue once.
        """
        settings = self.settings_store.load()
        groups = self._candidate_groups(settings)
        initialized, baseline_count = [], 0
        for key, definition in EVENT_DEFINITIONS.items():
            config = settings["events"].get(key, {})
            if not config.get("enabled"):
                continue
            category = EVENT_CATEGORIES[key]
            marker = "v{}".format(int(settings.get("generation", {}).get(key, 0) or 0))
            try:
                if self.messaging.has_claimed_event(category + BASELINE_SUFFIX, marker):
                    continue
                for candidate in groups.get(key, []):
                    self.messaging.claim_event(category, candidate["event_key"])
                    baseline_count += 1
                self.messaging.claim_event(category + BASELINE_SUFFIX, marker)
                initialized.append(key)
            except Exception:
                # A non-licensed or unavailable outbox must not block settings save.
                continue
        return {"initialized": initialized, "baseline_events": baseline_count}

    def process_due_notifications(self):
        try:
            settings = self.settings_store.load()
        except Exception:
            result = {
                "status": "settings_error", "status_message": "تنظیمات پیام‌های خودکار خوانده نشد.",
                "sender_enabled": False, "events_enabled": [], "candidate_counts": {},
                "queued": 0, "already_queued": 0, "skipped": 0, "baseline": 0,
            }
            self._write_status(result)
            return result

        enabled_events = [
            key for key in EVENT_DEFINITIONS
            if settings.get("events", {}).get(key, {}).get("enabled")
        ]
        if not enabled_events:
            result = {
                "status": "no_events_enabled", "status_message": "هیچ پیام خودکاری فعال نیست.",
                "sender_enabled": False, "events_enabled": [], "candidate_counts": {},
                "queued": 0, "already_queued": 0, "skipped": 0, "baseline": 0,
            }
            self._write_status(result)
            return result

        try:
            groups = self._candidate_groups(settings)
        except Exception:
            result = {
                "status": "scan_error", "status_message": "بررسی داده‌های باشگاه با خطا روبه‌رو شد.",
                "sender_enabled": False, "events_enabled": enabled_events, "candidate_counts": {},
                "queued": 0, "already_queued": 0, "skipped": 0, "baseline": 0,
            }
            self._write_status(result)
            return result
        candidate_counts = {key: len(groups.get(key, [])) for key in enabled_events}
        queued = already = skipped = baseline_count = 0
        sender_enabled = False
        try:
            sender_enabled = bool(self.messaging.is_sending_enabled())
        except Exception:
            sender_enabled = False
        for key, definition in EVENT_DEFINITIONS.items():
            config = settings["events"].get(key, {})
            if not config.get("enabled"):
                continue
            category = EVENT_CATEGORIES[key]
            marker = "v{}".format(int(settings.get("generation", {}).get(key, 0) or 0))
            try:
                if not self.messaging.has_claimed_event(category + BASELINE_SUFFIX, marker):
                    for candidate in groups.get(key, []):
                        self.messaging.claim_event(category, candidate["event_key"])
                        baseline_count += 1
                    self.messaging.claim_event(category + BASELINE_SUFFIX, marker)
                    continue
            except Exception:
                skipped += 1
                continue
            if not sender_enabled:
                continue
            for candidate in groups.get(key, []):
                try:
                    result = self.messaging.enqueue_for_linked_party_once(
                        candidate["party"], candidate["event_key"], candidate["message"],
                        category=category, actor="سیستم باشگاه مشتریان",
                    )
                except Exception:
                    skipped += 1
                    continue
                if result.get("queued"):
                    queued += 1
                elif result.get("already_queued"):
                    already += 1
                elif result.get("status") == "not_linked":
                    # No claim is made for absent/stale links; a later verified link
                    # can still receive a new event while its qualifying state exists.
                    skipped += 1

        if not sender_enabled:
            status_key = "sending_disabled"
            status_message = "رویدادها بررسی شدند، اما ارسال ربات باشگاه خاموش یا غیرمجاز است."
        else:
            status_key = "processed"
            status_message = "بررسی پیام‌های خودکار انجام شد."
        result = {
            "status": status_key, "status_message": status_message,
            "sender_enabled": bool(sender_enabled), "events_enabled": enabled_events,
            "candidate_counts": candidate_counts, "queued": queued,
            "already_queued": already, "skipped": skipped, "baseline": baseline_count,
        }
        self._write_status(result)
        return result
