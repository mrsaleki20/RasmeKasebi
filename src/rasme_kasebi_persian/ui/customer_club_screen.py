# -*- coding: utf-8 -*-
"""صفحهٔ باشگاه مشتریان و پیش‌نمایش امتیازهای حاصل از فروش خالص."""
import calendar
import json
import os
import re
import tempfile
import uuid
from datetime import datetime
import tkinter as tk
from tkinter import ttk, messagebox

from rasme_kasebi_persian.core.jalali import format_local_jalali_datetime, to_persian_digits
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    build_kodkhoda_button, build_kodkhoda_header, build_kodkhoda_section,
    configure_kodkhoda_tree_rows, configure_kodkhoda_treeview, theme_colors,
)
from rasme_kasebi_persian.ui.rtl_layout import apply_rtl_widget_tree
from rasme_kasebi_persian.ui.rtl_widgets import build_rtl_checkbox
from rasme_shared_core.persian_text import bind_persian_input, bind_stable_persian_input, normalize_persian_letters, rtl_money_text, rtl_isolated_text_run, rtl_text_run, strip_bidi_format_controls
from rasme_kasebi_persian.ui.persian_input import bind_grouped_amount_entry
from rasme_shared_core.customer_club_targets import CustomerClubTargetsStore, CustomerClubNotificationsStore
from rasme_kasebi_persian.ui.customer_club_targets_ui import CustomerClubTargetsMixin
from rasme_shared_core.financial_setup import CURRENCY_TITLES

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _fa_int(value):
    try:
        value = int(value or 0)
    except (TypeError, ValueError):
        value = 0
    return to_persian_digits("{:,}".format(value).replace(",", "٬"))


def _reward_name_display_text(value):
    """Render a reward name with a stable RTL base without changing stored data.

    ``rtl_text_run`` deliberately uses an RLM base rather than wrapping an
    initial numeric run with LRM. This is the shared application rule for
    Persian captions that begin with a number, such as ``۱۰ میلیون وجه نقد``.
    """
    name = to_persian_digits(str(value or "").strip())
    if not name:
        return "هدیهٔ بدون نام"
    return rtl_text_run(name)


def _reward_choice_display_text(name, required_points):
    """Build the choice label on a stable RTL paragraph with Persian digits."""
    display_name = to_persian_digits(str(name or "هدیهٔ بدون نام").strip())
    required = _fa_int(required_points)
    return rtl_text_run("{} - نیازمند {} امتیاز".format(display_name, required))


def _bind_live_persian_digits(variable, widget):
    """Convert typed digits locally; never rewrite a StringVar during editing.

    The variable argument remains for call-site compatibility. Digits are
    converted as they are inserted, pasted chunks are normalized in place, and
    pre-existing values are normalized when editing is committed.
    """
    return bind_stable_persian_input(
        widget, convert_digits=True, normalize_letters=False,
    )


def _parse_amount(value):
    normalized = str(value or "").translate(_DIGITS)
    for separator in (",", "٬", "،", " ", "\u00a0"):
        normalized = normalized.replace(separator, "")
    if not normalized:
        raise ValueError("مبلغ لازم برای هر امتیاز را وارد کن.")
    try:
        amount = int(normalized)
    except (TypeError, ValueError):
        raise ValueError("مبلغ هر امتیاز باید یک عدد صحیح باشد.")
    if amount <= 0:
        raise ValueError("مبلغ هر امتیاز باید بیشتر از صفر باشد.")
    return amount


def _parse_iso_datetime(value):
    """Parse a persisted timestamp without guessing if it is missing or invalid."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.astimezone()
        return parsed.astimezone()
    except (TypeError, ValueError, OverflowError):
        return None


def _add_calendar_months(value, months):
    """Add calendar months, clipping the day for short months (e.g. Jan 31)."""
    months = int(months)
    index = value.year * 12 + (value.month - 1) + months
    year, month_index = divmod(index, 12)
    month = month_index + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


class CustomerClubPointsStore(object):
    """ذخیرهٔ تنظیم امتیازها در پوشهٔ دادهٔ برنامه؛ بدون تغییر دیتابیس مالی."""
    def __init__(self, data_directory=None):
        base = os.path.abspath(str(data_directory)) if data_directory else ""
        self.path = os.path.join(base, "ui_preferences", "customer_club_points.json") if base else ""

    def load(self):
        defaults = {"enabled": False, "amount_per_point": 0, "version": 1}
        if not self.path or not os.path.isfile(self.path):
            return defaults
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
            amount = int(payload.get("amount_per_point") or 0)
            return {"enabled": bool(payload.get("enabled", False)) and amount > 0,
                    "amount_per_point": max(0, amount), "version": 1}
        except (OSError, ValueError, TypeError, AttributeError):
            return defaults

    def save(self, enabled, amount_per_point):
        if not self.path:
            raise ValueError("مسیر داده‌های برنامه مشخص نیست؛ تنظیم امتیازها ذخیره نشد.")
        amount = int(amount_per_point or 0)
        if enabled and amount <= 0:
            raise ValueError("برای فعال‌کردن امتیازدهی، مبلغ هر امتیاز باید بیشتر از صفر باشد.")
        payload = {"version": 1, "enabled": bool(enabled), "amount_per_point": max(0, amount)}
        folder = os.path.dirname(self.path)
        os.makedirs(folder, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".customer-club-", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        return payload


class CustomerClubPointsLedgerStore(object):
    """Append-only point ledger, stored separately from accounting databases."""

    def __init__(self, data_directory=None):
        base = os.path.abspath(str(data_directory)) if data_directory else ""
        self.path = os.path.join(base, "ui_preferences", "customer_club_points_ledger.json") if base else ""

    def load(self):
        if not self.path:
            raise ValueError("مسیر داده‌های برنامه مشخص نیست؛ دفتر امتیازها خوانده نشد.")
        if not os.path.isfile(self.path):
            return {"version": 1, "entries": []}
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError) as exc:
            raise ValueError("دفتر امتیازها قابل خواندن نیست؛ برای جلوگیری از ثبت تکراری، چیزی تغییر نکرد.") from exc
        if not isinstance(payload, dict) or payload.get("version") != 1 or not isinstance(payload.get("entries"), list):
            raise ValueError("ساختار دفتر امتیازها معتبر نیست؛ هیچ تغییری ثبت نشد.")
        for entry in payload["entries"]:
            if not isinstance(entry, dict):
                raise ValueError("یکی از رکوردهای دفتر امتیازها معتبر نیست؛ هیچ تغییری ثبت نشد.")
            required_text = ("entry_id", "entry_type", "customer_id", "created_at")
            if any(not entry.get(key) for key in required_text) or "delta_points" not in entry or entry.get("delta_points") is None:
                raise ValueError("اطلاعات یکی از رکوردهای دفتر امتیازها ناقص است؛ هیچ تغییری ثبت نشد.")
            try:
                int(entry.get("delta_points"))
            except (TypeError, ValueError):
                raise ValueError("امتیاز یکی از رکوردهای دفتر معتبر نیست؛ هیچ تغییری ثبت نشد.")
        return {"version": 1, "entries": list(payload["entries"])}

    def save_entries(self, entries):
        if not self.path:
            raise ValueError("مسیر داده‌های برنامه مشخص نیست؛ دفتر امتیازها ذخیره نشد.")
        folder = os.path.dirname(self.path)
        os.makedirs(folder, exist_ok=True)
        payload = {"version": 1, "entries": list(entries)}
        fd, temporary = tempfile.mkstemp(prefix=".customer-club-ledger-", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        return payload

    @staticmethod
    def _totals(entries):
        """Return earned points, overall balance, settled-earned points and spendable balance."""
        earned = {}
        balances = {}
        settled_earned = {}
        available_balances = {}
        for entry in entries:
            customer_id = str(entry.get("customer_id") or "")
            delta = int(entry.get("delta_points") or 0)
            entry_type = str(entry.get("entry_type") or "")
            if entry_type == "settlement_reconciliation":
                settled_earned[customer_id] = settled_earned.get(customer_id, 0) + delta
                available_balances[customer_id] = available_balances.get(customer_id, 0) + delta
            elif entry_type in (
                "points_redemption", "points_redeemed", "points_redemption_reversal",
                "points_expired", "reward_redemption",
            ):
                # Redemptions, reversals, reward claims and expiry events all change
                # the spendable ledger balance. The original earning history remains.
                balances[customer_id] = balances.get(customer_id, 0) + delta
                available_balances[customer_id] = available_balances.get(customer_id, 0) + delta
            else:
                balances[customer_id] = balances.get(customer_id, 0) + delta
                if entry_type == "sales_reconciliation":
                    earned[customer_id] = earned.get(customer_id, 0) + delta
        return earned, balances, settled_earned, available_balances

    @staticmethod
    def _benefit_balances(entries):
        """Return issued discount/credit wallet balances by customer and currency."""
        balances = {}
        for entry in entries:
            customer_id = str(entry.get("customer_id") or "")
            currency = str(entry.get("benefit_currency") or entry.get("currency") or "")
            benefit_type = str(entry.get("redemption_type") or "")
            entry_type = str(entry.get("entry_type") or "")
            if not customer_id or not currency or benefit_type not in ("discount", "credit"):
                continue
            key = (customer_id, benefit_type, currency)
            if entry_type == "points_redemption" or (
                    entry_type == "reward_redemption"
                    and str(entry.get("redemption_type") or "") in ("discount", "credit")):
                balances[key] = balances.get(key, 0) + max(0, int(entry.get("benefit_amount_minor") or 0))
            elif entry_type == "benefit_spent":
                balances[key] = balances.get(key, 0) - max(0, int(entry.get("benefit_amount_minor") or 0))
            elif entry_type == "benefit_reversal":
                balances[key] = balances.get(key, 0) - max(0, int(entry.get("benefit_amount_minor") or 0))
            elif entry_type == "benefit_spend_reversal":
                # A cancelled/changed invoice returns a prior spend to the same wallet.
                balances[key] = balances.get(key, 0) + max(0, int(entry.get("benefit_amount_minor") or 0))
        return balances

    def reconcile_invoice_discount_spends(self, invoice_rows, actor_name="کاربر"):
        """Append idempotent wallet spend/reversal events for confirmed invoices.

        The sales database is the source of truth for whether an invoice currently
        consumes a discount wallet. The JSON ledger remains append-only; changes are
        compensated with new rows instead of editing historical events.
        """
        payload = self.load()
        entries = list(payload["entries"])
        rows = list(invoice_rows or ())
        effective_by_invoice = {}
        identity_by_key = {}
        for entry in entries:
            invoice_id = str(entry.get("source_invoice_id") or "").strip()
            if not invoice_id or str(entry.get("redemption_type") or "") != "discount":
                continue
            entry_type = str(entry.get("entry_type") or "")
            if entry_type not in ("benefit_spent", "benefit_spend_reversal"):
                continue
            customer_id = str(entry.get("customer_id") or "").strip()
            currency = str(entry.get("benefit_currency") or entry.get("currency") or "").strip()
            if not customer_id or currency not in ("IRR", "IRT"):
                raise ValueError("رکورد مصرف اعتبار تخفیف فاکتور، مشتری یا واحد پول معتبری ندارد؛ دفتر تغییر نکرد.")
            amount = int(entry.get("benefit_amount_minor") or 0)
            if amount < 0:
                raise ValueError("مبلغ مصرف اعتبار تخفیف در دفتر معتبر نیست؛ دفتر تغییر نکرد.")
            key = (customer_id, currency)
            signed = amount if entry_type == "benefit_spent" else -amount
            per_invoice = effective_by_invoice.setdefault(invoice_id, {})
            per_invoice[key] = per_invoice.get(key, 0) + signed
            identity_by_key[(invoice_id, key)] = {
                "customer_id": customer_id, "customer": str(entry.get("customer") or "—"),
                "currency": currency, "invoice_no": str(entry.get("source_invoice_no") or "—"),
            }

        now = datetime.now().astimezone().isoformat(timespec="seconds")
        batch_id = uuid.uuid4().hex
        new_entries = []
        wallet_balances = self._benefit_balances(entries)
        _earned, point_balances, _settled, available_points = self._totals(entries)
        for invoice in rows:
            invoice_id = str(invoice.get("invoice_id") or invoice.get("id") or "").strip()
            if not invoice_id:
                raise ValueError("شناسهٔ یک فاکتور برای تطبیق مصرف اعتبار تخفیف موجود نیست؛ دفتر تغییر نکرد.")
            status = str(invoice.get("status") or "")
            is_deleted = bool(int(invoice.get("is_deleted") or 0))
            amount = int(invoice.get("discount_amount_minor", invoice.get("customer_club_discount_minor", 0)) or 0)
            if amount < 0:
                raise ValueError("مبلغ اعتبار تخفیف فاکتور منفی است؛ دفتر تغییر نکرد.")
            customer_id = str(invoice.get("customer_id") or invoice.get("customer_party_id") or "").strip()
            currency = str(invoice.get("currency") or invoice.get("base_currency") or "").strip()
            desired = {}
            if status == "تأییدشده" and not is_deleted and amount > 0:
                if not customer_id or currency not in ("IRR", "IRT"):
                    raise ValueError("فاکتور دارای اعتبار تخفیف، مشتری یا واحد پول معتبر ندارد؛ دفتر تغییر نکرد.")
                desired[(customer_id, currency)] = amount
            current_map = dict(effective_by_invoice.get(invoice_id, {}))
            for key, current_amount in current_map.items():
                if current_amount < 0:
                    raise ValueError("سوابق مصرف و برگشت اعتبار تخفیف این فاکتور با هم سازگار نیستند؛ دفتر تغییر نکرد.")
            for key in sorted(set(current_map) | set(desired)):
                current_amount = int(current_map.get(key, 0))
                target_amount = int(desired.get(key, 0))
                if current_amount == target_amount:
                    continue
                old_identity = identity_by_key.get((invoice_id, key), {})
                if current_amount > 0:
                    wallet_key = (key[0], "discount", key[1])
                    wallet_after = int(wallet_balances.get(wallet_key, 0)) + current_amount
                    new_entries.append({
                        "entry_id": uuid.uuid4().hex, "batch_id": batch_id,
                        "entry_type": "benefit_spend_reversal", "redemption_type": "discount",
                        "customer_id": key[0], "customer": old_identity.get("customer", str(invoice.get("customer") or "—")),
                        "delta_points": 0, "balance_after": int(point_balances.get(key[0], 0)),
                        "available_points_after": int(available_points.get(key[0], 0)),
                        "benefit_amount_minor": current_amount, "benefit_balance_after_minor": wallet_after,
                        "benefit_currency": key[1], "source_invoice_id": invoice_id,
                        "source_invoice_no": old_identity.get("invoice_no", str(invoice.get("document_no") or "—")),
                        "created_at": now, "actor": str(actor_name or "کاربر"),
                        "note": "برگشت مصرف اعتبار تخفیف فاکتور {}؛ اصلاح ماندهٔ کیف اعتبار".format(
                            old_identity.get("invoice_no", str(invoice.get("document_no") or "—"))),
                    })
                    wallet_balances[wallet_key] = wallet_after
                if target_amount > 0:
                    wallet_key = (key[0], "discount", key[1])
                    wallet_after = int(wallet_balances.get(wallet_key, 0)) - target_amount
                    new_entries.append({
                        "entry_id": uuid.uuid4().hex, "batch_id": batch_id,
                        "entry_type": "benefit_spent", "redemption_type": "discount",
                        "customer_id": key[0], "customer": str(invoice.get("customer") or "—"),
                        "delta_points": 0, "balance_after": int(point_balances.get(key[0], 0)),
                        "available_points_after": int(available_points.get(key[0], 0)),
                        "benefit_amount_minor": target_amount, "benefit_balance_after_minor": wallet_after,
                        "benefit_currency": key[1], "source_invoice_id": invoice_id,
                        "source_invoice_no": str(invoice.get("document_no") or "—"),
                        "created_at": now, "actor": str(actor_name or "کاربر"),
                        "note": "اعمال اعتبار تخفیف باشگاه در فاکتور {}".format(
                            str(invoice.get("document_no") or "—")),
                    })
                    wallet_balances[wallet_key] = wallet_after
            effective_by_invoice[invoice_id] = desired
        if new_entries:
            self.save_entries(entries + new_entries)
        return len(new_entries)

    def compensate_failed_credit_redemption(self, source_entry, actor_name="کاربر"):
        """Append compensating rows if an earned-point conversion cannot be posted to GL."""
        source = dict(source_entry or {})
        source_id = str(source.get("entry_id") or "").strip()
        customer_id = str(source.get("customer_id") or "").strip()
        points = max(0, int(-int(source.get("delta_points") or 0)))
        amount = max(0, int(source.get("benefit_amount_minor") or 0))
        currency = str(source.get("benefit_currency") or source.get("currency") or "").strip()
        if (not source_id or not customer_id
                or source.get("entry_type") not in ("points_redemption", "reward_redemption")
                or source.get("redemption_type") != "credit" or points <= 0 or amount <= 0
                or currency not in ("IRR", "IRT")):
            raise ValueError("رکورد تبدیل اعتبار خرید برای جبران معتبر نیست.")
        payload = self.load()
        entries = list(payload["entries"])
        if any(str(item.get("source_redemption_entry_id") or "") == source_id
               and item.get("entry_type") == "benefit_reversal" for item in entries):
            return False
        _earned, balances, _settled, available = self._totals(entries)
        wallets = self._benefit_balances(entries)
        wallet_key = (customer_id, "credit", currency)
        wallet_after = int(wallets.get(wallet_key, 0)) - amount
        if wallet_after < 0:
            raise ValueError("برای جبران تبدیل ناموفق، ماندهٔ اعتبار خرید با دفتر سازگار نیست؛ بررسی لازم است.")
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        common = {
            "batch_id": uuid.uuid4().hex, "customer_id": customer_id,
            "customer": str(source.get("customer") or "—"), "created_at": now,
            "actor": str(actor_name or "کاربر"), "source_redemption_entry_id": source_id,
            "benefit_currency": currency, "redemption_type": "credit",
            "benefit_amount_minor": amount,
        }
        entries.extend([
            dict(common, entry_id=uuid.uuid4().hex, entry_type="benefit_reversal", delta_points=0,
                 balance_after=int(balances.get(customer_id, 0)),
                 available_points_after=int(available.get(customer_id, 0)),
                 benefit_balance_after_minor=wallet_after,
                 note="برگشت اعتبار خرید به‌دلیل ثبت‌نشدن سند حسابداری تبدیل امتیاز"),
            dict(common, entry_id=uuid.uuid4().hex, entry_type="points_redemption_reversal",
                 delta_points=points, balance_after=int(balances.get(customer_id, 0)) + points,
                 available_points_after=int(available.get(customer_id, 0)) + points,
                 benefit_balance_after_minor=wallet_after,
                 note="بازگرداندن امتیازها پس از ناموفق‌بودن ثبت حسابداری اعتبار خرید"),
        ])
        self.save_entries(entries)
        return True

    def reconcile_invoice_purchase_credit_spends(self, invoice_rows, accounting_service,
                                                 actor_user_id, actor_name="کاربر"):
        """Reconcile purchase-credit wallet spends against immutable GL applications.

        The accounting subledger is authoritative. Existing GL applications are first
        mirrored into the append-only JSON ledger; only then are missing applications
        attempted one-by-one. This ordering avoids a partial multi-invoice failure from
        leaving a committed GL application with an unrecorded wallet spend.
        """
        if accounting_service is None or not str(actor_user_id or "").strip():
            raise ValueError("سرویس حسابداری و کاربر ثبت‌کننده برای اعتبار خرید در دسترس نیست.")
        rows = [dict(row) for row in (invoice_rows or ())]
        payload = self.load()
        entries = list(payload["entries"])
        accounting_service.reconcile_customer_club_credit_issuances(entries, actor_user_id)

        effective_by_invoice = {}
        identity_by_key = {}
        for entry in entries:
            invoice_id = str(entry.get("source_invoice_id") or "").strip()
            if not invoice_id or str(entry.get("redemption_type") or "") != "credit":
                continue
            event_type = str(entry.get("entry_type") or "")
            if event_type not in ("benefit_spent", "benefit_spend_reversal"):
                continue
            customer_id = str(entry.get("customer_id") or "").strip()
            currency = str(entry.get("benefit_currency") or entry.get("currency") or "").strip()
            amount = int(entry.get("benefit_amount_minor") or 0)
            if not customer_id or currency not in ("IRR", "IRT") or amount < 0:
                raise ValueError("رکورد مصرف اعتبار خرید فاکتور معتبر نیست؛ دفتر تغییری نکرد.")
            key = (customer_id, currency)
            signed = amount if event_type == "benefit_spent" else -amount
            by_key = effective_by_invoice.setdefault(invoice_id, {})
            by_key[key] = by_key.get(key, 0) + signed
            identity_by_key[(invoice_id, key)] = {
                "customer_id": customer_id, "customer": str(entry.get("customer") or "—"),
                "currency": currency, "invoice_no": str(entry.get("source_invoice_no") or "—"),
            }

        row_by_id = {}
        target_by_invoice = {}
        pending_apply = []
        for invoice in rows:
            invoice_id = str(invoice.get("invoice_id") or invoice.get("id") or "").strip()
            if not invoice_id:
                raise ValueError("شناسهٔ یک فاکتور برای تطبیق اعتبار خرید موجود نیست؛ دفتر تغییر نکرد.")
            row_by_id[invoice_id] = invoice
            status = str(invoice.get("status") or "")
            is_deleted = bool(int(invoice.get("is_deleted") or 0))
            requested = int(invoice.get("credit_amount_minor", invoice.get("customer_club_credit_minor", 0)) or 0)
            if requested < 0:
                raise ValueError("مبلغ اعتبار خرید فاکتور منفی است؛ دفتر تغییر نکرد.")
            active = accounting_service.get_customer_club_credit_application(invoice_id, active_only=True)
            eligible = status == "تأییدشده" and not is_deleted and requested > 0
            if eligible:
                customer_id = str(invoice.get("customer_id") or invoice.get("customer_party_id") or "").strip()
                currency = str(invoice.get("currency") or invoice.get("base_currency") or "").strip()
                if not customer_id or currency not in ("IRR", "IRT"):
                    raise ValueError("فاکتور دارای اعتبار خرید، مشتری یا واحد پول معتبر ندارد؛ دفتر تغییر نکرد.")
                if active:
                    if (str(active.get("party_id") or "") != customer_id
                            or str(active.get("currency_code") or "") != currency
                            or int(active.get("amount_minor") or 0) != requested):
                        raise ValueError("اعتبار خرید ثبت‌شده در دفترکل با فاکتور سازگار نیست؛ اصلاح خودکار متوقف شد.")
                    target_by_invoice[invoice_id] = {(customer_id, currency): requested}
                else:
                    # Reverse any stale JSON spend first, then apply the missing GL
                    # application below and commit its matching wallet event right away.
                    target_by_invoice[invoice_id] = {}
                    pending_apply.append((invoice, customer_id, currency, requested))
            else:
                if active:
                    accounting_service.reverse_customer_club_credit_application(
                        invoice_id, actor_user_id,
                        reason="برگشت تخصیص اعتبار خرید؛ فاکتور دیگر قطعی یا فعال نیست",
                    )
                target_by_invoice[invoice_id] = {}

        def append_wallet_reconciliation(invoice_id, current_map, desired_map, invoice):
            nonlocal entries
            now = datetime.now().astimezone().isoformat(timespec="seconds")
            batch_id = uuid.uuid4().hex
            _earned, point_balances, _settled, available_points = self._totals(entries)
            wallet_balances = self._benefit_balances(entries)
            appended = []
            for key in sorted(set(current_map) | set(desired_map)):
                current_amount = int(current_map.get(key, 0))
                target_amount = int(desired_map.get(key, 0))
                if current_amount < 0:
                    raise ValueError("سوابق مصرف و برگشت اعتبار خرید این فاکتور ناسازگار است؛ دفتر تغییر نکرد.")
                if current_amount == target_amount:
                    continue
                old = identity_by_key.get((invoice_id, key), {})
                wallet_key = (key[0], "credit", key[1])
                if current_amount > 0:
                    wallet_after = int(wallet_balances.get(wallet_key, 0)) + current_amount
                    appended.append({
                        "entry_id": uuid.uuid4().hex, "batch_id": batch_id,
                        "entry_type": "benefit_spend_reversal", "redemption_type": "credit",
                        "customer_id": key[0], "customer": old.get("customer", "—"),
                        "delta_points": 0, "balance_after": int(point_balances.get(key[0], 0)),
                        "available_points_after": int(available_points.get(key[0], 0)),
                        "benefit_amount_minor": current_amount, "benefit_balance_after_minor": wallet_after,
                        "benefit_currency": key[1], "source_invoice_id": invoice_id,
                        "source_invoice_no": old.get("invoice_no", str(invoice.get("document_no") or "—")),
                        "created_at": now, "actor": str(actor_name or "کاربر"),
                        "note": "برگشت مصرف اعتبار خرید از فاکتور {}".format(
                            old.get("invoice_no", str(invoice.get("document_no") or "—"))),
                    })
                    wallet_balances[wallet_key] = wallet_after
                if target_amount > 0:
                    wallet_after = int(wallet_balances.get(wallet_key, 0)) - target_amount
                    if wallet_after < 0:
                        raise ValueError("ماندهٔ دفتر اعتبار خرید برای مصرف ثبت‌شده کافی نیست؛ تطبیق متوقف شد.")
                    appended.append({
                        "entry_id": uuid.uuid4().hex, "batch_id": batch_id,
                        "entry_type": "benefit_spent", "redemption_type": "credit",
                        "customer_id": key[0], "customer": str(invoice.get("customer") or invoice.get("customer_name_snapshot") or old.get("customer") or "—"),
                        "delta_points": 0, "balance_after": int(point_balances.get(key[0], 0)),
                        "available_points_after": int(available_points.get(key[0], 0)),
                        "benefit_amount_minor": target_amount, "benefit_balance_after_minor": wallet_after,
                        "benefit_currency": key[1], "source_invoice_id": invoice_id,
                        "source_invoice_no": str(invoice.get("document_no") or old.get("invoice_no") or "—"),
                        "created_at": now, "actor": str(actor_name or "کاربر"),
                        "note": "تسویهٔ فاکتور {} با اعتبار خرید باشگاه".format(
                            str(invoice.get("document_no") or old.get("invoice_no") or "—")),
                    })
                    wallet_balances[wallet_key] = wallet_after
            if appended:
                self.save_entries(entries + appended)
                entries = entries + appended
                for key in set(current_map) | set(desired_map):
                    effective_by_invoice.setdefault(invoice_id, {})[key] = int(desired_map.get(key, 0))
            return len(appended)

        # First mirror or undo all already-posted applications before attempting new
        # ones; these are durable accounting records and must never be double-applied.
        count = 0
        for invoice_id in sorted(target_by_invoice):
            count += append_wallet_reconciliation(
                invoice_id, dict(effective_by_invoice.get(invoice_id, {})),
                dict(target_by_invoice.get(invoice_id, {})), row_by_id[invoice_id],
            )

        # Apply missing applications one at a time. Before each GL journal, compare
        # the JSON wallet and customer-liability subledger to fail closed on mismatch.
        for invoice, customer_id, currency, amount in pending_apply:
            invoice_id = str(invoice.get("invoice_id") or invoice.get("id") or "").strip()
            wallet_key = (customer_id, "credit", currency)
            available = max(0, int(self._benefit_balances(entries).get(wallet_key, 0)))
            gl_available = max(0, int(accounting_service.get_party_control_balance(
                "system-account-2320", customer_id, currency,
            )))
            if available != gl_available:
                raise ValueError("ماندهٔ کیف اعتبار خرید با دفترکل تطبیق ندارد؛ تخصیص جدید متوقف شد.")
            if amount > available:
                raise ValueError("اعتبار خرید مشتری برای این فاکتور کافی نیست؛ مبلغ تخصیص‌شده بیش از مانده است.")
            accounting_service.apply_customer_club_credit_to_invoice(
                invoice_id, amount, actor_user_id,
                expected_customer_id=customer_id, expected_currency=currency,
            )
            active = accounting_service.get_customer_club_credit_application(invoice_id, active_only=True)
            if not active or int(active.get("amount_minor") or 0) != amount:
                raise ValueError("سند تخصیص اعتبار خرید پس از ثبت در دفترکل پیدا نشد؛ دوباره بررسی کنید.")
            count += append_wallet_reconciliation(
                invoice_id, dict(effective_by_invoice.get(invoice_id, {})),
                {(customer_id, currency): amount}, invoice,
            )
        return count

    @staticmethod
    def _point_lots_as_of(entries):
        """Rebuild remaining spendable point lots in FIFO order from immutable ledger events.

        Expiration dates are based on when points became spendable (the positive
        settlement-reconciliation event), rather than the date on which the source
        sales were first viewed. This is the only reliable date in older aggregate
        ledger rows. New redemption rows retain the lot allocation for reversals.
        """
        event_types = {
            "settlement_reconciliation", "points_redemption", "points_redeemed",
            "points_redemption_reversal", "points_expired", "reward_redemption",
        }
        indexed = []
        by_entry_id = {}
        for index, entry in enumerate(entries):
            entry_id = str(entry.get("entry_id") or "")
            if entry_id:
                by_entry_id[entry_id] = entry
            entry_type = str(entry.get("entry_type") or "")
            try:
                delta = int(entry.get("delta_points") or 0)
            except (TypeError, ValueError):
                raise ValueError("مقدار امتیاز در دفتر معتبر نیست؛ انقضا انجام نشد.")
            if entry_type not in event_types or delta == 0:
                continue
            created = _parse_iso_datetime(entry.get("created_at"))
            if created is None:
                raise ValueError("تاریخ یکی از رویدادهای امتیاز معتبر نیست؛ برای جلوگیری از انقضای اشتباه، چیزی تغییر نکرد.")
            indexed.append((created, index, entry, delta))
        indexed.sort(key=lambda item: (item[0], item[1]))

        lots_by_customer = {}
        debt_by_customer = {}

        def _add_lot(customer_id, amount, created_at, lot_id):
            amount = max(0, int(amount or 0))
            if amount <= 0:
                return
            debt = int(debt_by_customer.get(customer_id, 0))
            if debt:
                absorbed = min(debt, amount)
                debt_by_customer[customer_id] = debt - absorbed
                amount -= absorbed
            if amount <= 0:
                return
            lots = lots_by_customer.setdefault(customer_id, [])
            matching = next((lot for lot in lots
                             if lot["lot_id"] == str(lot_id or "")
                             and lot["created_at"] == created_at), None)
            if matching is not None:
                matching["points"] += amount
            else:
                lots.append({"lot_id": str(lot_id or ""), "created_at": created_at, "points": amount})
            lots.sort(key=lambda lot: (lot["created_at"], lot["lot_id"]))

        def _consume(customer_id, amount):
            remaining = max(0, int(amount or 0))
            allocations = []
            lots = lots_by_customer.setdefault(customer_id, [])
            lots.sort(key=lambda lot: (lot["created_at"], lot["lot_id"]))
            for lot in lots:
                if remaining <= 0:
                    break
                take = min(int(lot["points"]), remaining)
                if take <= 0:
                    continue
                lot["points"] -= take
                remaining -= take
                allocations.append({
                    "lot_id": lot["lot_id"],
                    "created_at": lot["created_at"].isoformat(timespec="seconds"),
                    "points": take,
                })
            if remaining:
                # Negative reconciliation can claw back points that were already
                # spent. Future earning offsets that deficit before creating a lot.
                debt_by_customer[customer_id] = int(debt_by_customer.get(customer_id, 0)) + remaining
            return allocations

        for created, _index, entry, delta in indexed:
            customer_id = str(entry.get("customer_id") or "").strip()
            if not customer_id:
                raise ValueError("شناسهٔ مشتری در دفتر امتیاز موجود نیست؛ انقضا انجام نشد.")
            entry_type = str(entry.get("entry_type") or "")
            if entry_type == "settlement_reconciliation":
                if delta > 0:
                    _add_lot(customer_id, delta, created, entry.get("entry_id"))
                else:
                    _consume(customer_id, -delta)
            elif entry_type == "points_redemption_reversal" and delta > 0:
                source = by_entry_id.get(str(entry.get("source_redemption_entry_id") or ""), {})
                restored = source.get("consumed_point_lots") or []
                remaining = delta
                for source_lot in restored:
                    try:
                        amount = min(remaining, max(0, int(source_lot.get("points") or 0)))
                    except (TypeError, ValueError):
                        amount = 0
                    source_created = _parse_iso_datetime(source_lot.get("created_at"))
                    if amount and source_created is not None:
                        _add_lot(customer_id, amount, source_created, source_lot.get("lot_id"))
                        remaining -= amount
                    if remaining <= 0:
                        break
                if remaining:
                    # Legacy reversal entries lack lot allocation; use the original
                    # conversion timestamp when available, without inventing an older date.
                    original_created = _parse_iso_datetime(source.get("created_at")) or created
                    _add_lot(customer_id, remaining, original_created, entry.get("entry_id"))
            elif entry_type == "points_redemption_reversal" and delta < 0:
                _consume(customer_id, -delta)
            elif entry_type in ("points_redemption", "points_redeemed", "reward_redemption", "points_expired"):
                if delta < 0:
                    _consume(customer_id, -delta)
                elif delta > 0:
                    _add_lot(customer_id, delta, created, entry.get("entry_id"))
        return {
            customer_id: [dict(lot) for lot in lots if int(lot.get("points") or 0) > 0]
            for customer_id, lots in lots_by_customer.items()
        }

    @staticmethod
    def _allocate_point_lots(lots, points):
        remaining = max(0, int(points or 0))
        allocations = []
        for lot in sorted(list(lots or []), key=lambda item: (item["created_at"], item["lot_id"])):
            if remaining <= 0:
                break
            take = min(remaining, max(0, int(lot.get("points") or 0)))
            if take <= 0:
                continue
            allocations.append({
                "lot_id": str(lot.get("lot_id") or ""),
                "created_at": lot["created_at"].isoformat(timespec="seconds"),
                "points": take,
            })
            remaining -= take
        if remaining:
            return []
        return allocations

    def expire_due_points(self, expiry_months, actor_name="سیستم باشگاه"):
        """Append one idempotent expiry event per customer for mature, still-unused points."""
        months = int(expiry_months or 0)
        if months < 1 or months > 120:
            raise ValueError("مدت اعتبار امتیاز باید بین ۱ تا ۱۲۰ ماه باشد.")
        payload = self.load()
        entries = list(payload["entries"])
        lots_by_customer = self._point_lots_as_of(entries)
        _earned, balances, _settled, available_balances = self._totals(entries)
        now = datetime.now().astimezone()
        due_by_customer = {}
        mismatched_customers = []
        all_customer_ids = set(lots_by_customer) | set(available_balances)
        for customer_id in all_customer_ids:
            lots = lots_by_customer.get(customer_id, [])
            lot_total = sum(max(0, int(lot.get("points") or 0)) for lot in lots)
            ledger_available = int(available_balances.get(customer_id, 0))
            # Never expire if the rebuilt point-lot history does not match the
            # authoritative aggregate ledger balance for this customer.
            if lot_total != max(0, ledger_available):
                if lot_total or ledger_available > 0:
                    mismatched_customers.append(customer_id)
                continue
            due_lots = []
            for lot in lots:
                expiry_at = _add_calendar_months(lot["created_at"], months)
                if expiry_at <= now:
                    due_lots.append(lot)
            due = sum(max(0, int(lot.get("points") or 0)) for lot in due_lots)
            if due:
                due_by_customer[customer_id] = (due, due_lots)
        new_entries = []
        batch_id = uuid.uuid4().hex
        now_text = now.isoformat(timespec="seconds")
        for customer_id, (due_points, due_lots) in sorted(due_by_customer.items()):
            customer_name = next((str(entry.get("customer") or "—") for entry in reversed(entries)
                                  if str(entry.get("customer_id") or "") == customer_id), "—")
            new_entries.append({
                "entry_id": uuid.uuid4().hex,
                "batch_id": batch_id,
                "entry_type": "points_expired",
                "customer_id": customer_id,
                "customer": customer_name,
                "delta_points": -int(due_points),
                "balance_after": int(balances.get(customer_id, 0)) - int(due_points),
                "available_points_after": int(available_balances.get(customer_id, 0)) - int(due_points),
                "expired_lot_ids": [str(lot.get("lot_id") or "") for lot in due_lots],
                "expiry_months": months,
                "created_at": now_text,
                "actor": str(actor_name or "سیستم باشگاه"),
                "note": "انقضای خودکار {} امتیاز پس از {} ماه از آزادشدن امتیاز".format(due_points, months),
            })
        if new_entries:
            self.save_entries(entries + new_entries)
        return {
            "new_entries": new_entries,
            "expired_points": sum(-int(entry.get("delta_points") or 0) for entry in new_entries),
            "skipped_customer_ids": mismatched_customers,
        }

    def redeem_reward(self, customer_id, customer_name, reward, actor_name="کاربر", request_id=None):
        """Consume available points in exchange for a configured gift/reward.

        ``request_id`` makes an inline confirmation idempotent if the same
        callback update is delivered again by the messaging provider.
        """
        customer_id = str(customer_id or "").strip()
        reward = dict(reward or {})
        reward_id = str(reward.get("reward_id") or "").strip()
        reward_name = str(reward.get("name") or "").strip()
        required_points = int(reward.get("required_points") or 0)
        request_id = str(request_id or "").strip()
        redemption_type = str(reward.get("redemption_type") or reward.get("benefit_type") or "none").strip().lower()
        benefit_amount = int(reward.get("benefit_amount_minor") or reward.get("benefit_amount") or 0)
        benefit_currency = str(reward.get("benefit_currency") or reward.get("currency") or "IRT").strip().upper()
        if redemption_type not in ("none", "credit", "discount"):
            raise ValueError("نوع اثر جایزه معتبر نیست.")
        if redemption_type in ("credit", "discount"):
            if benefit_amount <= 0 or benefit_currency not in ("IRR", "IRT"):
                raise ValueError("برای اعتبار خرید یا تخفیف جایزه، مبلغ مثبت و واحد پول معتبر لازم است.")
        else:
            benefit_amount = 0
            benefit_currency = ""
        if not customer_id or not reward_id or not reward_name or required_points <= 0 or not reward.get("enabled", True):
            raise ValueError("مشتری یا هدیهٔ انتخاب‌شده معتبر و فعال نیست.")
        payload = self.load()
        entries = list(payload["entries"])
        if request_id:
            existing = next((dict(entry) for entry in entries
                             if str(entry.get("entry_type") or "") == "reward_redemption"
                             and str(entry.get("customer_id") or "") == customer_id
                             and str(entry.get("source_request_id") or "") == request_id), None)
            if existing is not None:
                existing["_duplicate_request"] = True
                return existing
        if not bool(reward.get("repeatable", False)) and any(
            str(entry.get("entry_type") or "") == "reward_redemption"
            and str(entry.get("customer_id") or "") == customer_id
            and str(entry.get("reward_id") or "") == reward_id
            for entry in entries
        ):
            raise ValueError("این مشتری قبلاً این هدیه را دریافت کرده است.")
        _earned, balances, _settled, available = self._totals(entries)
        available_points = int(available.get(customer_id, 0))
        if available_points < required_points:
            raise ValueError(rtl_isolated_text_run(
                "امتیاز قابل استفادهٔ مشتری کافی نیست؛ موجودی فعلی {} امتیاز است.".format(_fa_int(available_points))
            ))
        lots_by_customer = self._point_lots_as_of(entries)
        allocated = self._allocate_point_lots(lots_by_customer.get(customer_id, []), required_points)
        if not allocated:
            raise ValueError("سوابق امتیاز با ماندهٔ دفتر سازگار نیست؛ ثبت هدیه متوقف شد.")
        delta = -required_points
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        entry = {
            "entry_id": uuid.uuid4().hex,
            "batch_id": uuid.uuid4().hex,
            "entry_type": "reward_redemption",
            "customer_id": customer_id,
            "customer": str(customer_name or "—"),
            "reward_id": reward_id,
            "reward_name": reward_name,
            "reward_description": str(reward.get("description") or ""),
            "required_points": required_points,
            "repeatable": bool(reward.get("repeatable", False)),
            "consumed_point_lots": allocated,
            "redemption_type": redemption_type,
            "benefit_amount_minor": benefit_amount,
            "benefit_currency": benefit_currency,
            "delta_points": delta,
            "balance_after": int(balances.get(customer_id, 0)) + delta,
            "available_points_after": available_points + delta,
            "created_at": now,
            "actor": str(actor_name or "کاربر"),
            "note": "ثبت دریافت هدیهٔ «{}» در برابر {} امتیاز".format(reward_name, required_points),
        }
        if request_id:
            entry["source_request_id"] = request_id
        self.save_entries(entries + [entry])
        return entry

    def consume_points(self, customer_id, customer_name, points, redemption_type,
                       points_per_unit, amount_per_unit, currency, actor_name="کاربر"):
        """Append a consumption record and issue a discount/credit wallet amount."""
        customer_id = str(customer_id or "").strip()
        redemption_type = str(redemption_type or "").strip()
        currency = str(currency or "").strip()
        points = int(points or 0)
        points_per_unit = int(points_per_unit or 0)
        amount_per_unit = int(amount_per_unit or 0)
        if not customer_id:
            raise ValueError("مشتری مشخص نشده است.")
        if redemption_type not in ("discount", "credit"):
            raise ValueError("نوع تبدیل امتیاز معتبر نیست.")
        if currency not in ("IRR", "IRT"):
            raise ValueError("واحد پول تبدیل امتیاز معتبر نیست.")
        if points <= 0 or points_per_unit <= 0 or amount_per_unit <= 0:
            raise ValueError("تعداد امتیاز و مبلغ تبدیل باید بیشتر از صفر باشند.")
        if points % points_per_unit:
            raise ValueError("تعداد امتیاز باید مضرب {} باشد تا تبدیل دقیق انجام شود.".format(points_per_unit))
        benefit_amount = (points // points_per_unit) * amount_per_unit
        payload = self.load()
        entries = list(payload["entries"])
        _earned, balances, _settled, available_balances = self._totals(entries)
        available = int(available_balances.get(customer_id, 0))
        if available < points:
            raise ValueError(rtl_isolated_text_run(
                "امتیاز قابل استفادهٔ مشتری کافی نیست؛ موجودی فعلی {} امتیاز است.".format(_fa_int(available))
            ))
        try:
            point_lots = self._point_lots_as_of(entries).get(customer_id, [])
            consumed_point_lots = self._allocate_point_lots(point_lots, points)
        except ValueError:
            consumed_point_lots = []
        benefit_balances = self._benefit_balances(entries)
        wallet_key = (customer_id, redemption_type, currency)
        wallet_after = int(benefit_balances.get(wallet_key, 0)) + benefit_amount
        delta_points = -points
        total_after = int(balances.get(customer_id, 0)) + delta_points
        available_after = available + delta_points
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        type_label = "اعتبار تخفیف" if redemption_type == "discount" else "اعتبار خرید"
        entry = {
            "entry_id": uuid.uuid4().hex,
            "batch_id": uuid.uuid4().hex,
            "entry_type": "points_redemption",
            "redemption_type": redemption_type,
            "customer_id": customer_id,
            "customer": str(customer_name or "—"),
            "delta_points": delta_points,
            "balance_after": total_after,
            "available_points_after": available_after,
            "benefit_amount_minor": benefit_amount,
            "benefit_balance_after_minor": wallet_after,
            "benefit_currency": currency,
            "points_per_unit": points_per_unit,
            "amount_per_unit": amount_per_unit,
            "consumed_point_lots": consumed_point_lots,
            "created_at": now,
            "actor": str(actor_name or "کاربر"),
            "note": "تبدیل {} امتیاز به {} به مبلغ {} {}؛ ثبت در دفتر باشگاه".format(
                points, type_label, benefit_amount, CURRENCY_TITLES.get(currency, currency)),
        }
        self.save_entries(entries + [entry])
        return entry

    def register_sales_points(self, rows, amount_per_point, actor_name="کاربر"):
        """Reconcile total earned and settlement-released points into the append-only ledger."""
        amount = int(amount_per_point or 0)
        if amount <= 0:
            raise ValueError("مبلغ هر امتیاز معتبر نیست؛ تنظیمات را بررسی کن.")
        rows = list(rows or [])
        currencies = {str(item.get("currency") or "").strip() for item in rows}
        currencies.discard("")
        if len(currencies) > 1:
            raise ValueError("سوابق فروش بیش از یک واحد پول دارند؛ امتیازها ثبت نشدند.")
        targets = {}
        for item in rows:
            customer_id = str(item.get("customer_id") or "").strip()
            if not customer_id:
                raise ValueError(
                    "شناسهٔ یک مشتری در سوابق فروش موجود نیست؛ برای جلوگیری از ثبت اشتباه، دفتر تغییر نکرد."
                )
            net = int(item.get("net") or 0)
            # Fail closed if callers cannot provide settlement status: incomplete
            # data must never turn provisional points into spendable points.
            if "settled_net" not in item:
                raise ValueError("وضعیت تسویهٔ فروش مشخص نیست؛ برای جلوگیری از آزادشدن اشتباه امتیاز، دفتر تغییر نکرد.")
            settled_net = int(item.get("settled_net") or 0)
            if settled_net < 0 or settled_net > max(0, net):
                raise ValueError("مبلغ فروش تسویه‌شده با فروش خالص مشتری سازگار نیست؛ دفتر تغییر نکرد.")
            if customer_id not in targets:
                targets[customer_id] = {
                    "customer": str(item.get("customer") or "—"),
                    "net": 0,
                    "settled_net": 0,
                }
            targets[customer_id]["customer"] = str(item.get("customer") or targets[customer_id]["customer"] or "—")
            targets[customer_id]["net"] += max(0, net)
            targets[customer_id]["settled_net"] += settled_net

        existing = self.load()["entries"]
        recorded_earned, balances, recorded_settled, available_balances = self._totals(existing)
        customer_ids = sorted(set(targets) | set(recorded_earned) | set(recorded_settled))
        batch_id = uuid.uuid4().hex
        created_at = datetime.now().astimezone().isoformat(timespec="seconds")
        new_entries = []
        for customer_id in customer_ids:
            target_row = targets.get(customer_id, {})
            target_total = max(0, int(target_row.get("net", 0))) // amount
            target_available_earned = max(0, int(target_row.get("settled_net", 0))) // amount
            if target_available_earned > target_total:
                raise ValueError("امتیاز قابل استفاده نمی‌تواند از کل امتیاز کسب‌شده بیشتر باشد.")
            current_total = int(recorded_earned.get(customer_id, 0))
            current_settled_earned = int(recorded_settled.get(customer_id, 0))
            delta_earned = target_total - current_total
            delta_settled = target_available_earned - current_settled_earned
            if delta_earned == 0 and delta_settled == 0:
                continue
            customer_name = target_row.get("customer")
            if not customer_name:
                customer_name = next((str(entry.get("customer") or "—") for entry in reversed(existing)
                                      if str(entry.get("customer_id") or "") == customer_id), "—")
            total_balance_after = int(balances.get(customer_id, 0)) + delta_earned
            available_balance_after = int(available_balances.get(customer_id, 0)) + delta_settled
            pending_after = target_total - target_available_earned
            common = {
                "batch_id": batch_id,
                "created_at": created_at,
                "actor": str(actor_name or "کاربر"),
                "customer_id": customer_id,
                "customer": customer_name,
                "earned_points_after": target_total,
                "settled_points_after": target_available_earned,
                "available_points_after": available_balance_after,
                "pending_points_after": pending_after,
                "balance_after": total_balance_after,
                "amount_per_point": amount,
                "net_sales": int(target_row.get("net", 0)),
            }
            if delta_earned:
                new_entries.append(dict(common, **{
                    "entry_id": uuid.uuid4().hex,
                    "entry_type": "sales_reconciliation",
                    "delta_points": delta_earned,
                    "note": "تطبیق امتیاز کل بر اساس فروش قطعی و برگشت‌های تأییدشده",
                }))
            if delta_settled:
                new_entries.append(dict(common, **{
                    "entry_id": uuid.uuid4().hex,
                    "entry_type": "settlement_reconciliation",
                    "delta_points": delta_settled,
                    "note": "تطبیق امتیاز قابل استفاده بر اساس وضعیت تسویهٔ فاکتورها",
                }))
        if new_entries:
            self.save_entries(existing + new_entries)
        return {"entries": existing + new_entries, "new_entries": new_entries}


class CustomerClubRedemptionSettingsStore(object):
    """Settings for converting loyalty points into discount/credit wallets."""
    DEFAULTS = {
        "version": 1,
        "discount_enabled": False,
        "discount_points_per_unit": 100,
        "discount_amount_per_unit": 0,
        "credit_enabled": False,
        "credit_points_per_unit": 100,
        "credit_amount_per_unit": 0,
    }

    def __init__(self, data_directory=None):
        base = os.path.abspath(str(data_directory)) if data_directory else ""
        self.path = os.path.join(base, "ui_preferences", "customer_club_redemption.json") if base else ""

    def load(self):
        result = dict(self.DEFAULTS)
        if not self.path or not os.path.isfile(self.path):
            return result
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
            if not isinstance(payload, dict) or int(payload.get("version", 0)) != 1:
                return result
            for key in ("discount_enabled", "credit_enabled"):
                result[key] = bool(payload.get(key, False))
            for key in ("discount_points_per_unit", "discount_amount_per_unit",
                        "credit_points_per_unit", "credit_amount_per_unit"):
                value = int(payload.get(key, result[key]) or 0)
                result[key] = max(0, value)
            if result["discount_points_per_unit"] <= 0:
                result["discount_points_per_unit"] = 100
            if result["credit_points_per_unit"] <= 0:
                result["credit_points_per_unit"] = 100
            if result["discount_enabled"] and result["discount_amount_per_unit"] <= 0:
                result["discount_enabled"] = False
            if result["credit_enabled"] and result["credit_amount_per_unit"] <= 0:
                result["credit_enabled"] = False
        except (OSError, ValueError, TypeError, AttributeError):
            return dict(self.DEFAULTS)
        return result

    def save(self, payload):
        if not self.path:
            raise ValueError("مسیر داده‌های برنامه مشخص نیست؛ تنظیم تبدیل امتیاز ذخیره نشد.")
        clean = {"version": 1}
        for key in ("discount_enabled", "credit_enabled"):
            clean[key] = bool(payload.get(key, False))
        for key in ("discount_points_per_unit", "discount_amount_per_unit",
                    "credit_points_per_unit", "credit_amount_per_unit"):
            try:
                clean[key] = max(0, int(payload.get(key) or 0))
            except (TypeError, ValueError):
                raise ValueError("مقادیر نرخ تبدیل امتیاز باید عدد صحیح و نامنفی باشند.")
        if clean["discount_points_per_unit"] <= 0 or clean["credit_points_per_unit"] <= 0:
            raise ValueError("تعداد امتیازهای هر مرحلهٔ تبدیل باید بیشتر از صفر باشد.")
        if clean["discount_enabled"] and clean["discount_amount_per_unit"] <= 0:
            raise ValueError("برای فعال‌کردن اعتبار تخفیف، مبلغ معادل باید بیشتر از صفر باشد.")
        if clean["credit_enabled"] and clean["credit_amount_per_unit"] <= 0:
            raise ValueError("برای فعال‌کردن اعتبار خرید، مبلغ معادل باید بیشتر از صفر باشد.")
        folder = os.path.dirname(self.path)
        os.makedirs(folder, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".customer-club-redemption-", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(clean, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        return dict(clean)


class CustomerClubPolicyStore(object):
    """Persist expiry rules and gift definitions outside the accounting database."""
    DEFAULTS = {"version": 1, "expiry_enabled": False, "expiry_months": 12, "rewards": []}

    def __init__(self, data_directory=None):
        base = os.path.abspath(str(data_directory)) if data_directory else ""
        self.path = os.path.join(base, "ui_preferences", "customer_club_policy.json") if base else ""

    def load(self):
        defaults = dict(self.DEFAULTS)
        defaults["rewards"] = []
        if not self.path or not os.path.isfile(self.path):
            return defaults
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError) as exc:
            raise ValueError("فایل قوانین انقضا و هدایا خوانده نشد؛ برای حفظ سوابق، فایل جایگزین نشد.") from exc
        if not isinstance(payload, dict) or int(payload.get("version", 0)) != 1:
            raise ValueError("ساختار قوانین باشگاه معتبر نیست؛ هیچ تنظیمی بازنویسی نشد.")
        months = int(payload.get("expiry_months", 12) or 12)
        if months < 1 or months > 120:
            raise ValueError("مدت اعتبار ذخیره‌شده باید بین ۱ تا ۱۲۰ ماه باشد.")
        rewards = payload.get("rewards", [])
        if not isinstance(rewards, list):
            raise ValueError("فهرست هدیه‌های ذخیره‌شده معتبر نیست؛ فایل تغییر نکرد.")
        clean_rewards = []
        seen_ids = set()
        for reward in rewards:
            if not isinstance(reward, dict):
                raise ValueError("یکی از هدیه‌های ذخیره‌شده معتبر نیست؛ فایل تغییر نکرد.")
            reward_id = str(reward.get("reward_id") or "").strip()
            name = str(reward.get("name") or "").strip()
            points = int(reward.get("required_points") or 0)
            if not reward_id or reward_id in seen_ids or not name or points <= 0:
                raise ValueError("مشخصات یکی از هدیه‌ها ناقص یا تکراری است؛ فایل تغییر نکرد.")
            seen_ids.add(reward_id)
            redemption_type = str(reward.get("redemption_type") or reward.get("benefit_type") or "none").strip().lower()
            if redemption_type not in ("none", "credit", "discount"):
                raise ValueError("نوع اثر جایزهٔ ذخیره‌شده معتبر نیست؛ فایل قوانین تغییر نکرد.")
            benefit_amount = int(reward.get("benefit_amount_minor") or reward.get("benefit_amount") or 0)
            benefit_currency = str(reward.get("benefit_currency") or reward.get("currency") or "IRT").strip().upper()
            if redemption_type in ("credit", "discount"):
                if benefit_amount <= 0 or benefit_currency not in ("IRR", "IRT"):
                    raise ValueError("مبلغ یا واحد پول جایزهٔ اعتباری معتبر نیست؛ فایل قوانین تغییر نکرد.")
            else:
                benefit_amount, benefit_currency = 0, ""
            clean_rewards.append({
                "reward_id": reward_id, "name": name, "required_points": points,
                "description": str(reward.get("description") or "").strip(),
                "enabled": bool(reward.get("enabled", True)),
                "repeatable": bool(reward.get("repeatable", False)),
                "redemption_type": redemption_type,
                "benefit_amount_minor": benefit_amount,
                "benefit_currency": benefit_currency,
            })
        return {"version": 1, "expiry_enabled": bool(payload.get("expiry_enabled", False)),
                "expiry_months": months, "rewards": clean_rewards}

    def _save(self, payload):
        if not self.path:
            raise ValueError("مسیر داده‌های برنامه مشخص نیست؛ قوانین باشگاه ذخیره نشد.")
        folder = os.path.dirname(self.path)
        os.makedirs(folder, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".customer-club-policy-", suffix=".tmp", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        return payload

    def save_expiry(self, enabled, months):
        current = self.load()
        months = int(months or 0)
        if months < 1 or months > 120:
            raise ValueError("مدت اعتبار امتیاز باید بین ۱ تا ۱۲۰ ماه باشد.")
        current["expiry_enabled"] = bool(enabled)
        current["expiry_months"] = months
        return self._save(current)

    def save_rewards(self, rewards):
        current = self.load()
        clean = []
        seen_names = set()
        seen_ids = set()
        for reward in list(rewards or []):
            if not isinstance(reward, dict):
                raise ValueError("اطلاعات هدیه معتبر نیست.")
            reward_id = str(reward.get("reward_id") or uuid.uuid4().hex).strip()
            name = str(reward.get("name") or "").strip()
            points = int(reward.get("required_points") or 0)
            description = str(reward.get("description") or "").strip()
            if not name:
                raise ValueError("نام هدیه را وارد کن.")
            if points <= 0:
                raise ValueError("امتیاز لازم برای دریافت هدیه باید بیشتر از صفر باشد.")
            normalized_name = name.casefold()
            if normalized_name in seen_names:
                raise ValueError("نام هدیه تکراری است؛ برای هر هدیه نام مشخصی انتخاب کن.")
            if reward_id in seen_ids:
                raise ValueError("شناسهٔ هدیه تکراری است؛ فهرست ذخیره نشد.")
            seen_names.add(normalized_name)
            seen_ids.add(reward_id)
            redemption_type = str(reward.get("redemption_type") or reward.get("benefit_type") or "none").strip().lower()
            if redemption_type not in ("none", "credit", "discount"):
                raise ValueError("نوع اثر جایزه معتبر نیست؛ فهرست هدایا ذخیره نشد.")
            benefit_amount = int(reward.get("benefit_amount_minor") or reward.get("benefit_amount") or 0)
            benefit_currency = str(reward.get("benefit_currency") or reward.get("currency") or "IRT").strip().upper()
            if redemption_type in ("credit", "discount"):
                if benefit_amount <= 0:
                    raise ValueError("برای اعتبار خرید یا تخفیف فاکتور، مبلغ مثبت وارد کن.")
                if benefit_currency not in ("IRR", "IRT"):
                    raise ValueError("واحد پول اعتبار جایزه باید ریال یا تومان باشد.")
            else:
                benefit_amount, benefit_currency = 0, ""
            clean.append({
                "reward_id": reward_id, "name": name, "required_points": points,
                "description": description, "enabled": bool(reward.get("enabled", True)),
                "repeatable": bool(reward.get("repeatable", False)),
                "redemption_type": redemption_type,
                "benefit_amount_minor": benefit_amount,
                "benefit_currency": benefit_currency,
            })
        current["rewards"] = clean
        return self._save(current)


class CustomerClubFrame(CustomerClubTargetsMixin):
    def __init__(self, parent, open_ranking, open_bale_settings,
                 font_family="Vazirmatn", theme_name="ذغالی و طلایی",
                 can_open_ranking=True, can_open_bale=True, sales_service=None,
                 data_directory=None, can_configure_points=False, actor_name="", catalog_service=None,
                 customer_club_bot_runtime=None):
        self.colors = theme_colors(theme_name)
        self.font_family = font_family
        self.theme_name = theme_name
        self.sales_service = sales_service
        if catalog_service is None:
            try:
                controller = getattr(parent.winfo_toplevel(), "_rasme_main_window_controller", None)
                catalog_service = getattr(controller, "catalog_service", None)
            except Exception:
                catalog_service = None
        self.catalog_service = catalog_service
        self.data_directory = data_directory
        self.customer_club_bot_runtime = customer_club_bot_runtime
        self.customer_club_messaging_service = getattr(customer_club_bot_runtime, "messaging_service", None)
        self.open_ranking = open_ranking
        self.open_bale_settings = open_bale_settings
        self.can_open_ranking = bool(can_open_ranking)
        self.can_open_bale = bool(can_open_bale)
        self._page_mode = "home"
        context = getattr(parent.winfo_toplevel(), "_rasme_financial_context", {}) or {}
        self.accounting_service = context.get("accounting_service")
        self.actor_user_id = str(context.get("current_user_id") or "")
        self.can_configure_points = bool(can_configure_points)
        self.actor_name = str(actor_name or "کاربر")
        self.points_store = CustomerClubPointsStore(data_directory)
        self.points_ledger_store = CustomerClubPointsLedgerStore(data_directory)
        self.redemption_store = CustomerClubRedemptionSettingsStore(data_directory)
        self.club_policy_store = CustomerClubPolicyStore(data_directory)
        self.target_store = CustomerClubTargetsStore(data_directory)
        self.notifications_store = CustomerClubNotificationsStore(data_directory)
        self._club_policy_load_error = ""
        try:
            self.club_policy_settings = self.club_policy_store.load()
        except Exception as exc:
            self.club_policy_settings = dict(CustomerClubPolicyStore.DEFAULTS, rewards=[])
            self._club_policy_load_error = str(exc)
        self.points_settings = self.points_store.load()
        self.redemption_settings = self.redemption_store.load()
        self.point_currency = "IRT"
        # Keep the whole club page scrollable so lower sections remain available
        # on short displays and after the points ledger grows.
        self.outer_frame = tk.Frame(parent, bg=self.colors["background"])
        self.outer_frame.pack(fill="both", expand=True)
        self.page_canvas = tk.Canvas(
            self.outer_frame, bg=self.colors["background"], highlightthickness=0, borderwidth=0,
        )
        self.page_scrollbar = ttk.Scrollbar(
            self.outer_frame, orient="vertical", command=self.page_canvas.yview,
        )
        self.page_canvas.configure(yscrollcommand=self.page_scrollbar.set)
        # In a Persian layout, keep page content on the right and its scrollbar on the left.
        self.page_canvas.pack(side="right", fill="both", expand=True)
        self.page_scrollbar.pack(side="left", fill="y")
        self.navigation_footer = tk.Frame(self.outer_frame, bg=self.colors["background"])
        self.navigation_footer_button = build_kodkhoda_button(
            self.navigation_footer, "بازگشت به باشگاه مشتریان", self._go_to_club_home,
            self.font_family, self.theme_name, width=28,
        )
        self.navigation_footer_button.pack(side="right", padx=6, pady=4)
        self.navigation_footer.pack_forget()
        self.frame = tk.Frame(self.page_canvas, bg=self.colors["background"])
        self._page_canvas_window = self.page_canvas.create_window(
            (0, 0), window=self.frame, anchor="nw",
        )
        self.frame.bind("<Configure>", self._update_page_scrollregion, add="+")
        self.page_canvas.bind("<Configure>", self._resize_page_content, add="+")
        self._render_dashboard()


    def _clear_page_content(self):
        """Destroy only the current page widgets; keep the shared scroll canvas."""
        for child in tuple(self.frame.winfo_children()):
            try:
                child.destroy()
            except tk.TclError:
                pass

    def _render_dashboard(self):
        """Render the club home page as a compact grid of independent sections."""
        self._page_mode = "home"
        self.navigation_footer.pack_forget()
        self._clear_page_content()
        build_kodkhoda_header(self.frame, "باشگاه مشتریان", self.font_family, self.theme_name, height=72)
        tk.Label(
            self.frame,
            text="هر بخش تنظیمات و عملیات خودش را دارد. برای کار با امتیازها، اعتبارها، هدایا یا گزارش‌ها، کادر مربوط را باز کن.",
            bg=self.colors["background"], fg=self.colors["muted"],
            font=(self.font_family, 10), anchor="e", justify="right", wraplength=1050,
        ).pack(fill="x", padx=18, pady=(10, 10))

        grid_section = build_kodkhoda_section(
            self.frame, "بخش‌های باشگاه مشتریان", self.font_family, self.theme_name, padx=8, pady=8,
        )
        grid_section.pack(fill="x", padx=10, pady=6)
        grid = tk.Frame(grid_section.content, bg=self.colors["surface"])
        grid.pack(fill="x", padx=8, pady=8)
        grid.grid_columnconfigure(0, weight=1, uniform="club_dashboard_card")
        grid.grid_columnconfigure(1, weight=1, uniform="club_dashboard_card")

        cards = [
            ("قوانین امتیازدهی", "فعال‌کردن امتیازدهی، تعیین مبلغ فروش خالص لازم برای هر امتیاز و مشاهدهٔ خلاصه و امتیاز مشتریان.", "بازکردن قوانین", lambda: self._show_subpage("points"), True),
            ("تبدیل و مصرف امتیاز", "مدیریت نرخ تبدیل امتیاز به تخفیف یا اعتبار خرید و ثبت تبدیل برای مشتری.", "تبدیل امتیاز", lambda: self._show_subpage("redemption"), True),
            ("هدایا و انقضای امتیاز", "تعریف هدیه‌ها، امتیاز لازم، شرایط دریافت و مدت اعتبار امتیازها.", "مدیریت هدایا و انقضا", lambda: self._show_subpage("policy"), True),
            ("دفتر امتیاز و اعتبار", "مشاهدهٔ گردش کسب، مصرف، انقضا، اصلاح امتیاز و اعتبارهای ثبت‌شده.", "مشاهدهٔ دفتر", lambda: self._show_subpage("ledger"), True),
            ("رتبه‌بندی و عملکرد مشتریان", "مشاهدهٔ فروش خالص، تعداد فاکتورها، برگشت‌ها و رتبهٔ مشتریان.", "بازکردن رتبه‌بندی", self.open_ranking, self.can_open_ranking),
            ("ربات مشتریان بله", "مدیریت اتصال ربات اختصاصی مشتریان و تنظیمات مربوط به آن.", "تنظیم ربات بله", self.open_bale_settings, self.can_open_bale),
            ("هدف فروش", "تعریف هدف مبلغ فروش، تعداد فاکتور یا خرید کالای مشخص و بررسی پیشرفت هر مشتری.", "مدیریت هدف‌ها", lambda: self._show_subpage("targets"), True),
            ("اعلان‌ها و پیام‌ها", "مدیریت پیام‌های شخصیِ پیش‌نویس، معرفی گروهی هدف‌ها و ارسال سبدهای خرید پیشنهادی به اعضای متصل.", "تنظیم اعلان‌ها", lambda: self._show_subpage("notifications"), True),
        ]
        for index, (title, description, action_text, command, enabled) in enumerate(cards):
            row_index, logical_col = divmod(index, 2)
            column = 1 - logical_col  # Keep the first card on the right for RTL.
            tile = tk.Frame(
                grid, bg=self.colors["surface"],
                highlightbackground=self.colors.get("border", "#cbd5e1"), highlightthickness=1,
            )
            tile.grid(row=row_index, column=column, sticky="nsew", padx=5, pady=5)
            tile_body = tk.Frame(tile, bg=self.colors["surface"])
            tile_body.pack(fill="both", expand=True, padx=12, pady=10)
            tk.Label(
                tile_body, text=title, bg=self.colors["surface"], fg=self.colors["text"],
                font=(self.font_family, 10, "bold"), anchor="e", justify="right",
            ).pack(fill="x", pady=(0, 5))
            tk.Label(
                tile_body, text=description, bg=self.colors["surface"], fg=self.colors["muted"],
                font=(self.font_family, 9), anchor="e", justify="right", wraplength=420, height=2,
            ).pack(fill="x", pady=(0, 7))
            button_command = command if callable(command) else (lambda: None)
            button = build_kodkhoda_button(
                tile_body, action_text, button_command, self.font_family, self.theme_name, width=22,
            )
            button.pack(anchor="e")
            if not enabled:
                button.configure(state="disabled")
                if command is None:
                    tk.Label(
                        tile_body, text="این بخش هنوز در دست توسعه است.", bg=self.colors["surface"],
                        fg=self.colors["muted"], font=(self.font_family, 8), anchor="e",
                    ).pack(fill="x", pady=(4, 0))

        apply_rtl_widget_tree(self.frame)
        self._reset_page_scroll()

    def _show_subpage(self, page_key):
        """Show one dedicated club page with a consistent bottom return action."""
        pages = {
            "points": (
                "قوانین امتیازدهی",
                "تنظیم نرخ کسب امتیاز و بررسی عملکرد و ماندهٔ امتیاز مشتریان.",
                self._build_points_section,
            ),
            "redemption": (
                "تبدیل و مصرف امتیاز",
                "نرخ تبدیل را تنظیم کن و در صورت داشتن مجوز، امتیاز مشتری را به اعتبار تبدیل کن.",
                self._build_points_redemption_section,
            ),
            "policy": (
                "هدایا و انقضای امتیاز",
                "هدیه‌ها، شرایط دریافت و قانون اختیاری انقضای امتیازها را مدیریت کن.",
                self._build_club_policy_section,
            ),
            "ledger": (
                "دفتر امتیاز و اعتبار",
                "سابقهٔ کسب، مصرف، انقضا، اصلاح و اعتبارهای ثبت‌شده را بررسی کن.",
                self._build_points_ledger_section,
            ),
            "targets": (
                "هدف فروش",
                "هدف فروش را تعریف کن و پیشرفت هر مشتری را بر اساس سوابق قطعی فروش ببین.",
                self._build_targets_section,
            ),
            "notifications": (
                "اعلان‌ها و پیام‌ها",
                "اعلان‌های شخصی را تنظیم کن و پیام‌های گروهیِ هدف یا سبد خرید را پیش‌نمایش و برای اعضای متصل صف کن.",
                self._build_notifications_section,
            ),
        }
        if page_key not in pages:
            return
        title, intro, builder = pages[page_key]
        self._page_mode = page_key
        # Keep the return action as the final row of the scrollable page. This
        # avoids a large blank gap between a short page's content and a detached
        # window footer, while preserving full-window vertical scrolling.
        self.navigation_footer.pack_forget()
        self._clear_page_content()
        build_kodkhoda_header(self.frame, title, self.font_family, self.theme_name, height=64)
        tk.Label(
            self.frame, text=intro, bg=self.colors["background"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e", justify="right", wraplength=1000,
        ).pack(fill="x", padx=16, pady=(8, 5))
        builder()
        self._build_return_to_club_button(self.frame)
        apply_rtl_widget_tree(self.frame)
        self._reset_page_scroll()
        if page_key == "points":
            self._refresh_points()
        elif page_key == "redemption":
            self._refresh_redemption_customers()
            self._update_redemption_preview()
        elif page_key == "policy":
            self._refresh_reward_catalog()
            self._refresh_reward_customers()
            self._update_reward_preview()
        elif page_key == "ledger":
            self._refresh_ledger()
        elif page_key == "targets":
            self._refresh_targets()
        elif page_key == "notifications":
            self._refresh_notification_history()

    def _reset_page_scroll(self):
        def reset():
            try:
                self.page_canvas.yview_moveto(0)
                self._update_page_scrollregion()
            except tk.TclError:
                pass
        try:
            self.frame.after_idle(reset)
        except tk.TclError:
            reset()

    def _go_to_club_home(self):
        self._render_dashboard()

    def _build_return_to_club_button(self, parent):
        button = build_kodkhoda_button(
            parent, "بازگشت به باشگاه مشتریان", self._go_to_club_home,
            self.font_family, self.theme_name, width=28,
        )
        # Keep the button in the normal content flow, immediately after the
        # page sections. Packing it as a separate right-side cavity can make it
        # float halfway down a tall blank area on short pages.
        button.pack(anchor="e", padx=6, pady=(4, 4))
        return button

    def _update_page_scrollregion(self, _event=None):
        try:
            self.page_canvas.configure(scrollregion=self.page_canvas.bbox("all"))
        except tk.TclError:
            pass

    def _resize_page_content(self, event):
        try:
            self.page_canvas.itemconfigure(self._page_canvas_window, width=max(1, event.width))
            self._update_page_scrollregion()
        except tk.TclError:
            pass

    def _build_points_section(self):
        section = build_kodkhoda_section(
            self.frame, "امتیازهای مشتریان", self.font_family, self.theme_name, padx=8, pady=6,
        )
        section.pack(fill="x", padx=10, pady=6)
        self.points_controls = tk.Frame(section.content, bg=self.colors["surface"])
        self.points_controls.pack(fill="x", padx=8, pady=(4, 2))
        self.points_enabled_var = tk.BooleanVar(value=bool(self.points_settings.get("enabled")))
        self.points_amount_var = tk.StringVar(value=(
            _fa_int(self.points_settings.get("amount_per_point"))
            if self.points_settings.get("amount_per_point") else ""
        ))
        self.points_entry = None
        self.points_save_button = None
        self.points_enabled_check = None
        if self.can_configure_points:
            # Keep the checkbox indicator at the RTL reading start, followed by
            # its separate label. Pack in visual right-to-left order:
            # checkbox+label, amount caption, amount entry, Save & Calculate.
            self.points_enabled_row, self.points_enabled_check, self.points_enabled_label = build_rtl_checkbox(
                self.points_controls, "محاسبهٔ امتیاز روشن باشد", self.points_enabled_var,
                self.font_family, bg=self.colors["surface"], fg=self.colors["text"],
                selectcolor=self.colors["background"], font_size=9, padx=4, pady=4,
            )
            self.points_enabled_row.pack(side="right", padx=(0, 8), pady=4)
            tk.Label(
                self.points_controls, text="مبلغ فروش خالص لازم برای کسب امتیاز:",
                bg=self.colors["surface"], fg=self.colors["text"],
                font=(self.font_family, 9), anchor="e", justify="right",
            ).pack(side="right", padx=(6, 3), pady=4)
            self.points_entry = ttk.Entry(
                self.points_controls, textvariable=self.points_amount_var,
                width=17, justify="right", font=(self.font_family, 9),
            )
            self.points_entry.pack(side="right", padx=3, pady=4)
            bind_grouped_amount_entry(self.points_entry)
            self.points_amount_currency_label = tk.Label(
                self.points_controls, text=self._current_currency_title(), bg=self.colors["surface"],
                fg=self.colors["text"], font=(self.font_family, 9), anchor="e",
            )
            self.points_amount_currency_label.pack(side="right", padx=(3, 8), pady=4)
            self.points_save_button = build_kodkhoda_button(
                self.points_controls, "ذخیره و محاسبه", self._save_points_settings,
                self.font_family, self.theme_name, width=18,
            )
            self.points_save_button.pack(side="right", padx=(6, 2), pady=4)
        else:
            tk.Label(
                self.points_controls, text="تنظیم این بخش فقط برای مدیر دارای دسترسی تنظیمات سیستم فعال است.",
                bg=self.colors["surface"], fg=self.colors["muted"],
                font=(self.font_family, 9), anchor="e", justify="right",
            ).pack(fill="x", padx=4, pady=4)

        self.points_status = tk.Label(
            section.content, text="", bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e", justify="right", wraplength=900,
        )
        self.points_status.pack(fill="x", padx=10, pady=(2, 3))

        # Keep monetary values and their currency labels in separate widgets.
        # A single long Persian sentence containing many numbers and units is
        # liable to reorder under classic Windows/Tk bidirectional rendering.
        self.points_summary_frame = tk.Frame(section.content, bg=self.colors["surface"])
        metrics_frame = tk.Frame(self.points_summary_frame, bg=self.colors["surface"])
        metrics_frame.pack(fill="x", padx=2, pady=(2, 3))
        metrics_frame.grid_columnconfigure(0, weight=1, uniform="club_points_metric")
        metrics_frame.grid_columnconfigure(1, weight=1, uniform="club_points_metric")
        self.points_summary_values = {}
        summary_metrics = (
            ("customers", "تعداد مشتری‌ها"),
            ("total", "کل امتیاز"),
            ("available", "قابل استفاده"),
            ("pending", "در انتظار تسویه"),
        )
        for index, (key, title) in enumerate(summary_metrics):
            tile = tk.Frame(metrics_frame, bg=self.colors["surface"], bd=1, relief="solid")
            # Place the first metric at the right and continue in RTL order.
            row_index, logical_column = divmod(index, 2)
            column_index = 1 - logical_column
            tile.grid(row=row_index, column=column_index, sticky="nsew", padx=2, pady=2)
            tk.Label(
                tile, text=title, bg=self.colors["surface"], fg=self.colors["muted"],
                font=(self.font_family, 8), anchor="e", justify="right",
            ).pack(fill="x", padx=7, pady=(4, 0))
            value_label = tk.Label(
                tile, text="—", bg=self.colors["surface"], fg=self.colors["text"],
                font=(self.font_family, 10, "bold"), anchor="e", justify="right",
            )
            value_label.pack(fill="x", padx=7, pady=(0, 4))
            self.points_summary_values[key] = value_label

        # Keep the explanatory sentence separate from the numeric amount.
        # This avoids bidi reordering on Windows/Tk and makes the sentence
        # readable even when the customer-club page is narrow.
        rate_sentence_row = tk.Frame(self.points_summary_frame, bg=self.colors["surface"])
        rate_sentence_row.pack(fill="x", padx=8, pady=(2, 0))
        # Keep the exact user-approved sentence, but split the Persian words and
        # the standalone numeral into separate widgets. The shared RTL normalizer
        # can then shape the two Persian fragments independently without moving
        # the number away from "هر ... امتیاز" in classic Windows/Tk.
        self.points_rate_sentence_text = "برای کسب هر ۱ امتیاز، فروش خالص باید به مبلغ زیر برسد:"
        self.points_rate_sentence_labels = []
        for _part in ("برای کسب هر", "۱", "امتیاز، فروش خالص باید به مبلغ زیر برسد:"):
            _label = tk.Label(
                rate_sentence_row, text=_part, bg=self.colors["surface"], fg=self.colors["muted"],
                font=(self.font_family, 9), anchor="e", justify="right",
            )
            _label.pack(side="right", anchor="e", padx=2)
            self.points_rate_sentence_labels.append(_label)
        rate_amount_row = tk.Frame(self.points_summary_frame, bg=self.colors["surface"])
        rate_amount_row.pack(fill="x", padx=8, pady=(0, 3))
        self.points_rate_amount = tk.Label(
            rate_amount_row, text="—", bg=self.colors["surface"], fg=self.colors["text"],
            font=(self.font_family, 9, "bold"), anchor="e",
        )
        self.points_rate_currency = tk.Label(
            rate_amount_row, text="", bg=self.colors["surface"], fg=self.colors["text"],
            font=(self.font_family, 9), anchor="e",
        )
        # Amount is packed first at the right, then the currency to its left;
        # in Persian reading order the unit therefore follows the number.
        self.points_rate_amount.pack(side="right", padx=(2, 1))
        self.points_rate_currency.pack(side="right", padx=(2, 6))
        self.points_rule_note = tk.Label(
            self.points_summary_frame,
            text="امتیاز فروشِ تسویه‌نشده تا زمان تسویه موقت است.",
            bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 8), anchor="e", justify="right", wraplength=900,
        )
        self.points_rule_note.pack(fill="x", padx=8, pady=(0, 4))
        table_frame = tk.Frame(section.content, bg=self.colors["surface"])
        table_frame.pack(fill="x", expand=False, padx=8, pady=(0, 6))
        self.points_table_frame = table_frame
        self.points_summary_frame.pack_forget()
        # Reverse logical RTL order so customer name is the rightmost column.
        self.points_tree = ttk.Treeview(
            table_frame, columns=("available", "pending", "total", "net", "customer"),
            show="headings", height=9,
        )
        point_columns = (
            ("customer", "نام مشتری", 260, 160, True),
            ("net", "فروش خالص", 175, 130, True),
            ("total", "کل امتیاز", 115, 90, False),
            ("pending", "در انتظار تسویه", 145, 110, False),
            ("available", "قابل استفاده", 125, 100, False),
        )
        for key, title, width, minimum, stretch in point_columns:
            self.points_tree.heading(key, text=title, anchor="e")
            self.points_tree.column(key, width=width, minwidth=minimum, anchor="e", stretch=stretch)
        configure_kodkhoda_treeview(self.points_tree, self.theme_name)
        configure_kodkhoda_tree_rows(self.points_tree, self.theme_name)
        vertical_scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.points_tree.yview)
        self.points_tree.configure(yscrollcommand=vertical_scrollbar.set)
        table_frame.grid_rowconfigure(0, weight=1)
        table_frame.grid_columnconfigure(1, weight=1)
        # Keep the table inside the available width: no horizontal scrollbar.
        # When the window is narrow, column widths shrink proportionally.
        vertical_scrollbar.grid(row=0, column=0, sticky="ns")
        self.points_tree.grid(row=0, column=1, sticky="nsew")
        self.points_tree.bind(
            "<Configure>",
            lambda event: self._fit_tree_columns(event, self.points_tree, point_columns),
            add="+",
        )
        self.points_tree.tag_configure("negative", foreground=self.colors.get("danger", "#b91c1c"))

    def _save_points_settings(self):
        try:
            enabled = bool(self.points_enabled_var.get())
            raw_amount = self.points_amount_var.get()
            amount = _parse_amount(raw_amount) if raw_amount.strip() else 0
            if enabled and amount <= 0:
                raise ValueError("برای فعال‌کردن امتیازدهی، مبلغ هر امتیاز باید بیشتر از صفر باشد.")
            self.points_settings = self.points_store.save(enabled, amount)
            if amount:
                self.points_amount_var.set(_fa_int(amount))
            self._refresh_points()
        except Exception as exc:
            self.points_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _build_points_redemption_section(self):
        section = build_kodkhoda_section(
            self.frame, "تبدیل امتیاز به تخفیف یا اعتبار خرید", self.font_family, self.theme_name,
            padx=8, pady=6,
        )
        section.pack(fill="x", padx=10, pady=6)
        self.redemption_status = tk.Label(
            section.content, text="", bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e", justify="right", wraplength=900,
        )
        self.redemption_status.pack(fill="x", padx=10, pady=(4, 5))

        self.discount_enabled_var = tk.BooleanVar(value=bool(self.redemption_settings.get("discount_enabled")))
        self.discount_points_var = tk.StringVar(value=_fa_int(self.redemption_settings.get("discount_points_per_unit", 100)))
        self.discount_amount_var = tk.StringVar(value=(
            _fa_int(self.redemption_settings.get("discount_amount_per_unit"))
            if self.redemption_settings.get("discount_amount_per_unit") else ""
        ))
        self.credit_enabled_var = tk.BooleanVar(value=bool(self.redemption_settings.get("credit_enabled")))
        self.credit_points_var = tk.StringVar(value=_fa_int(self.redemption_settings.get("credit_points_per_unit", 100)))
        self.credit_amount_var = tk.StringVar(value=(
            _fa_int(self.redemption_settings.get("credit_amount_per_unit"))
            if self.redemption_settings.get("credit_amount_per_unit") else ""
        ))
        self.redemption_save_button = None
        if self.can_configure_points:
            # Shared RTL grid: column positions are common to the discount and
            # purchase-credit rows, avoiding pack-width drift between captions.
            # Expand the leftmost column, not the checkbox column. The currency
            # label is right-anchored inside that expanding column, so the whole
            # group of captions and entries sits together toward the right while
            # retaining the same RTL reading order and aligned columns.
            self.redemption_rules_grid = tk.Frame(section.content, bg=self.colors["surface"])
            self.redemption_rules_grid.pack(fill="x", padx=8, pady=2)
            for _column in range(6):
                self.redemption_rules_grid.grid_columnconfigure(_column, weight=0)
            self.redemption_rules_grid.grid_columnconfigure(0, weight=1)

            self.discount_enabled_row, self.discount_enabled_check, self.discount_enabled_label = build_rtl_checkbox(
                self.redemption_rules_grid, "تبدیل به اعتبار تخفیف فعال باشد", self.discount_enabled_var,
                self.font_family, bg=self.colors["surface"], fg=self.colors["text"],
                selectcolor=self.colors["background"], font_size=9, padx=4, pady=3,
            )
            self.discount_enabled_row.grid(row=0, column=5, sticky="e", padx=(2, 8), pady=3)
            self.discount_points_caption = tk.Label(
                self.redemption_rules_grid, text="هر چند امتیاز:", bg=self.colors["surface"],
                fg=self.colors["text"], font=(self.font_family, 9), anchor="e", justify="right",
            )
            self.discount_points_caption.grid(row=0, column=4, sticky="e", padx=(4, 2), pady=3)
            self.discount_points_entry = ttk.Entry(
                self.redemption_rules_grid, textvariable=self.discount_points_var,
                width=8, justify="right", font=(self.font_family, 9),
            )
            self.discount_points_entry.grid(row=0, column=3, sticky="e", padx=3, pady=3)
            bind_persian_input(self.discount_points_entry, convert_digits=True, live=True)
            self.discount_amount_label = tk.Label(
                self.redemption_rules_grid, text="معادل مبلغ", bg=self.colors["surface"],
                fg=self.colors["text"], font=(self.font_family, 9), anchor="e", justify="right",
            )
            self.discount_amount_label.grid(row=0, column=2, sticky="e", padx=(8, 3), pady=3)
            self.discount_amount_entry = ttk.Entry(
                self.redemption_rules_grid, textvariable=self.discount_amount_var,
                width=14, justify="right", font=(self.font_family, 9),
            )
            self.discount_amount_entry.grid(row=0, column=1, sticky="e", padx=3, pady=3)
            bind_grouped_amount_entry(self.discount_amount_entry)
            self.discount_amount_currency_label = tk.Label(
                self.redemption_rules_grid, text=self._current_currency_title(),
                bg=self.colors["surface"], fg=self.colors["text"],
                font=(self.font_family, 9), anchor="e",
            )
            self.discount_amount_currency_label.grid(row=0, column=0, sticky="e", padx=(3, 8), pady=3)

            self.credit_enabled_row, self.credit_enabled_check, self.credit_enabled_label = build_rtl_checkbox(
                self.redemption_rules_grid, "تبدیل به اعتبار خرید فعال باشد", self.credit_enabled_var,
                self.font_family, bg=self.colors["surface"], fg=self.colors["text"],
                selectcolor=self.colors["background"], font_size=9, padx=4, pady=3,
            )
            self.credit_enabled_row.grid(row=1, column=5, sticky="e", padx=(2, 8), pady=3)
            self.credit_points_caption = tk.Label(
                self.redemption_rules_grid, text="هر چند امتیاز:", bg=self.colors["surface"],
                fg=self.colors["text"], font=(self.font_family, 9), anchor="e", justify="right",
            )
            self.credit_points_caption.grid(row=1, column=4, sticky="e", padx=(4, 2), pady=3)
            self.credit_points_entry = ttk.Entry(
                self.redemption_rules_grid, textvariable=self.credit_points_var,
                width=8, justify="right", font=(self.font_family, 9),
            )
            self.credit_points_entry.grid(row=1, column=3, sticky="e", padx=3, pady=3)
            bind_persian_input(self.credit_points_entry, convert_digits=True, live=True)
            self.credit_amount_label = tk.Label(
                self.redemption_rules_grid, text="معادل مبلغ", bg=self.colors["surface"],
                fg=self.colors["text"], font=(self.font_family, 9), anchor="e", justify="right",
            )
            self.credit_amount_label.grid(row=1, column=2, sticky="e", padx=(8, 3), pady=3)
            self.credit_amount_entry = ttk.Entry(
                self.redemption_rules_grid, textvariable=self.credit_amount_var,
                width=14, justify="right", font=(self.font_family, 9),
            )
            self.credit_amount_entry.grid(row=1, column=1, sticky="e", padx=3, pady=3)
            bind_grouped_amount_entry(self.credit_amount_entry)
            self.credit_amount_currency_label = tk.Label(
                self.redemption_rules_grid, text=self._current_currency_title(),
                bg=self.colors["surface"], fg=self.colors["text"],
                font=(self.font_family, 9), anchor="e",
            )
            self.credit_amount_currency_label.grid(row=1, column=0, sticky="e", padx=(3, 8), pady=3)

            self.redemption_save_button = build_kodkhoda_button(
                section.content, "ذخیرهٔ قوانین تبدیل امتیاز", self._save_redemption_settings,
                self.font_family, self.theme_name, width=27,
            )
            self.redemption_save_button.pack(anchor="e", padx=12, pady=(4, 5))
        else:
            tk.Label(
                section.content, text="تنظیم نرخ تبدیل و ثبت مصرف امتیاز فقط برای مدیر دارای دسترسی تنظیمات سیستم فعال است.",
                bg=self.colors["surface"], fg=self.colors["muted"],
                font=(self.font_family, 9), anchor="e", justify="right",
            ).pack(fill="x", padx=10, pady=5)

        tk.Label(
            section.content,
            text="نرخ‌ها بر اساس واحد پول پایهٔ برنامه‌اند. اعتبار تخفیف پس از ثبت در دفتر، هنگام قطعی‌سازی فاکتور فروش قابل استفاده است؛ اعتبار خرید تا تکمیل اتصال حسابداری، فقط در کیف اعتبار نگهداری می‌شود.",
            bg=self.colors["surface"], fg=self.colors["muted"], font=(self.font_family, 9),
            anchor="e", justify="right", wraplength=900,
        ).pack(fill="x", padx=10, pady=(0, 5))

        separator = ttk.Separator(section.content, orient="horizontal")
        separator.pack(fill="x", padx=10, pady=4)
        use_row = tk.Frame(section.content, bg=self.colors["surface"])
        use_row.pack(fill="x", padx=8, pady=3)
        self.redemption_customer_var = tk.StringVar(value="")
        # Keep the customer IDs in a parallel list; the visible dropdown contains names only.
        self.redemption_customer_choices = []
        self.redemption_customer_caption = tk.Label(
            use_row, text="مشتری", bg=self.colors["surface"], fg=self.colors["text"],
            font=(self.font_family, 9), anchor="e",
        )
        self.redemption_customer_caption.pack(side="right", padx=(5, 2), pady=3)
        self.redemption_customer_combo = ttk.Combobox(
            use_row, textvariable=self.redemption_customer_var, state="readonly", width=30,
            justify="right", font=(self.font_family, 9),
        )
        self.redemption_customer_combo.pack(side="right", padx=3, pady=3)
        self.redemption_customer_combo.bind("<<ComboboxSelected>>", lambda _e: self._update_redemption_preview(), add="+")
        self.redemption_type_caption = tk.Label(
            use_row, text="نوع اعتبار", bg=self.colors["surface"], fg=self.colors["text"],
            font=(self.font_family, 9), anchor="e",
        )
        self.redemption_type_caption.pack(side="right", padx=(8, 2), pady=3)
        self.redemption_type_var = tk.StringVar(value="اعتبار تخفیف")
        self.redemption_type_combo = ttk.Combobox(
            use_row, textvariable=self.redemption_type_var,
            values=("اعتبار تخفیف", "اعتبار خرید"), state="readonly", width=18,
            justify="right", font=(self.font_family, 9),
        )
        self.redemption_type_combo.pack(side="right", padx=3, pady=3)
        self.redemption_type_combo.bind("<<ComboboxSelected>>", lambda _e: self._update_redemption_preview(), add="+")

        # Wallet balances use separate caption, amount and currency widgets;
        # avoid embedding two money amounts into a single RTL help sentence.
        self.redemption_wallet_summary_frame = tk.Frame(section.content, bg=self.colors["surface"])
        self.redemption_wallet_summary_vars = {}
        for wallet_key, title in (
            ("discount", "اعتبار تخفیف قابل استفاده:"),
            ("credit", "اعتبار خرید موجود:"),
        ):
            wallet_row = tk.Frame(self.redemption_wallet_summary_frame, bg=self.colors["surface"])
            wallet_row.pack(fill="x", padx=10, pady=1)
            tk.Label(
                wallet_row, text=title, bg=self.colors["surface"], fg=self.colors["muted"],
                font=(self.font_family, 8), anchor="e", justify="right",
            ).pack(side="right", padx=(2, 4))
            amount_var = tk.StringVar(value="—")
            currency_var = tk.StringVar(value="")
            tk.Label(
                wallet_row, textvariable=amount_var, bg=self.colors["surface"], fg=self.colors["text"],
                font=(self.font_family, 8, "bold"), anchor="e",
            ).pack(side="right", padx=2)
            tk.Label(
                wallet_row, textvariable=currency_var, bg=self.colors["surface"], fg=self.colors["text"],
                font=(self.font_family, 8), anchor="e",
            ).pack(side="right", padx=(2, 6))
            self.redemption_wallet_summary_vars[wallet_key] = (amount_var, currency_var)

        points_row = tk.Frame(section.content, bg=self.colors["surface"])
        points_row.pack(fill="x", padx=8, pady=3)
        self.redemption_points_row = points_row
        self.redemption_wallet_summary_frame.pack_forget()
        tk.Label(points_row, text="تعداد امتیاز برای تبدیل:", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9), anchor="e").pack(side="right", padx=5)
        self.redemption_points_var = tk.StringVar(value="")
        self.redemption_points_entry = ttk.Entry(
            points_row, textvariable=self.redemption_points_var, width=12,
            justify="right", font=(self.font_family, 9),
        )
        self.redemption_points_entry.pack(side="right", padx=3, pady=3)
        bind_persian_input(self.redemption_points_entry, convert_digits=True, live=True)
        self.redemption_points_entry.bind("<KeyRelease>", lambda _e: self._update_redemption_preview(), add="+")
        # Keep mixed Persian/numeric rate information in separate widgets.
        # This prevents punctuation, digits and currency labels from being
        # visually reordered by bidirectional text handling.
        self.redemption_preview_container = tk.Frame(points_row, bg=self.colors["surface"])
        self.redemption_preview_container.pack(side="right", fill="x", expand=True, padx=8)
        self.redemption_preview = tk.Label(
            self.redemption_preview_container, text="", bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e", justify="right",
        )
        self.redemption_preview.pack(fill="x", expand=True, anchor="e")
        self.redemption_rate_frame = tk.Frame(self.redemption_preview_container, bg=self.colors["surface"])
        self.redemption_rate_prefix = tk.Label(
            self.redemption_rate_frame, text="نرخ هر", bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e",
        )
        self.redemption_rate_points = tk.Label(
            self.redemption_rate_frame, text="", bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e",
        )
        self.redemption_rate_points_unit = tk.Label(
            self.redemption_rate_frame, text="امتیاز", bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e",
        )
        self.redemption_rate_equals = tk.Label(
            self.redemption_rate_frame, text="=", bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="center",
        )
        self.redemption_rate_amount = tk.Label(
            self.redemption_rate_frame, text="", bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e",
        )
        self.redemption_rate_currency = tk.Label(
            self.redemption_rate_frame, text="", bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e",
        )
        self.redemption_value_prefix = tk.Label(
            self.redemption_rate_frame, text="ارزش تبدیل", bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e",
        )
        self.redemption_commit_button = build_kodkhoda_button(
            section.content, "تبدیل امتیاز و ثبت در دفتر", self._redeem_points,
            self.font_family, self.theme_name, width=28,
        )
        self.redemption_commit_button.pack(anchor="e", padx=12, pady=(3, 5))
        if not self.can_configure_points:
            self.redemption_commit_button.configure(state="disabled")
        self._refresh_redemption_customers()
        self._update_redemption_preview()

    def _redemption_type_key(self):
        return "discount" if self.redemption_type_var.get().strip() == "اعتبار تخفیف" else "credit"

    def _redemption_rule(self, redemption_type):
        settings = self.redemption_settings or self.redemption_store.load()
        if redemption_type == "discount":
            return (bool(settings.get("discount_enabled")), int(settings.get("discount_points_per_unit") or 0),
                    int(settings.get("discount_amount_per_unit") or 0))
        return (bool(settings.get("credit_enabled")), int(settings.get("credit_points_per_unit") or 0),
                int(settings.get("credit_amount_per_unit") or 0))

    def _current_currency_title(self, currency=None):
        key = str(currency or self.point_currency or "IRT")
        return CURRENCY_TITLES.get(key, key)

    def _save_redemption_settings(self):
        if not self.can_configure_points:
            self.redemption_status.configure(text="برای تغییر نرخ تبدیل، دسترسی تنظیمات سیستم لازم است.",
                                             fg=self.colors.get("danger", "#b91c1c"))
            return
        try:
            discount_points = _parse_amount(self.discount_points_var.get())
            credit_points = _parse_amount(self.credit_points_var.get())
            discount_amount = _parse_amount(self.discount_amount_var.get()) if self.discount_amount_var.get().strip() else 0
            credit_amount = _parse_amount(self.credit_amount_var.get()) if self.credit_amount_var.get().strip() else 0
            payload = {
                "discount_enabled": bool(self.discount_enabled_var.get()),
                "discount_points_per_unit": discount_points,
                "discount_amount_per_unit": discount_amount,
                "credit_enabled": bool(self.credit_enabled_var.get()),
                "credit_points_per_unit": credit_points,
                "credit_amount_per_unit": credit_amount,
            }
            self.redemption_settings = self.redemption_store.save(payload)
            self.discount_points_var.set(_fa_int(discount_points))
            self.credit_points_var.set(_fa_int(credit_points))
            self.discount_amount_var.set(_fa_int(discount_amount) if discount_amount else "")
            self.credit_amount_var.set(_fa_int(credit_amount) if credit_amount else "")
            self.redemption_status.configure(text="قوانین تبدیل امتیاز ذخیره شد.", fg=self.colors.get("success", "#287c58"))
            self._update_redemption_preview()
        except Exception as exc:
            self.redemption_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _refresh_redemption_customers(self):
        if getattr(self, "_page_mode", "home") != "redemption":
            return
        previous = self._selected_redemption_customer()
        customer_rows = {}
        try:
            for row in self._collect_points_summary_rows():
                customer_id = str(row.get("customer_id") or "").strip()
                if customer_id:
                    customer_rows[customer_id] = str(row.get("customer") or "—")
            for entry in self.points_ledger_store.load()["entries"]:
                customer_id = str(entry.get("customer_id") or "").strip()
                if customer_id:
                    customer_rows.setdefault(customer_id, str(entry.get("customer") or "—"))

            # Display only customer names; keep stable IDs in a parallel list so
            # duplicate names can still be selected by their dropdown index.
            choices = sorted(
                [(name, customer_id) for customer_id, name in customer_rows.items()],
                key=lambda item: (item[0].casefold(), item[1].casefold()),
            )
            self.redemption_customer_choices = choices
            values = [name for name, _customer_id in choices]
            self.redemption_customer_combo.configure(values=values)
            selected_index = next((index for index, (_name, cid) in enumerate(choices) if cid == previous), -1)
            if selected_index < 0 and values:
                selected_index = 0
            if selected_index >= 0:
                self.redemption_customer_combo.current(selected_index)
            else:
                self.redemption_customer_combo.set("")
        except Exception as exc:
            self.redemption_customer_choices = []
            self.redemption_customer_combo.configure(values=())
            self.redemption_customer_var.set("")
            self.redemption_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _selected_redemption_customer(self):
        choices = getattr(self, "redemption_customer_choices", [])
        try:
            index = int(self.redemption_customer_combo.current())
        except (tk.TclError, AttributeError, TypeError, ValueError):
            index = -1
        if 0 <= index < len(choices):
            return str(choices[index][1] or "")
        # Fallback for tests or programmatic selection through StringVar.set().
        label = self.redemption_customer_var.get()
        return next((str(customer_id) for name, customer_id in choices if name == label), "")

    def _update_redemption_wallet_summary(self, customer_id):
        """Refresh discount/credit balances using separate RTL display parts."""
        if not customer_id:
            self.redemption_wallet_summary_frame.pack_forget()
            for amount_var, currency_var in self.redemption_wallet_summary_vars.values():
                amount_var.set("—")
                currency_var.set("")
            return
        try:
            self._reconcile_discount_wallet_spends()
            entries = self.points_ledger_store.load()["entries"]
            wallets = self.points_ledger_store._benefit_balances(entries)
            currency = self.point_currency or "IRT"
            title = self._current_currency_title(currency)
            for wallet_key, balance_key in (("discount", "discount"), ("credit", "credit")):
                amount_var, currency_var = self.redemption_wallet_summary_vars[wallet_key]
                amount = max(0, int(wallets.get((str(customer_id), balance_key, currency), 0)))
                amount_var.set(_fa_int(amount))
                currency_var.set(title)
            self.redemption_wallet_summary_frame.pack_forget()
            self.redemption_wallet_summary_frame.pack(
                fill="x", before=self.redemption_points_row, padx=0, pady=(0, 3),
            )
        except Exception as exc:
            self.redemption_wallet_summary_frame.pack_forget()
            self.redemption_status.configure(
                text="موجودی اعتبار مشتری خوانده نشد: {}".format(str(exc)[:120]),
                fg=self.colors.get("danger", "#b91c1c"),
            )

    def _update_redemption_preview(self):
        if not hasattr(self, "redemption_preview"):
            return
        customer_id = self._selected_redemption_customer()
        type_key = self._redemption_type_key()
        enabled, points_per_unit, amount_per_unit = self._redemption_rule(type_key)
        try:
            points_text = self.redemption_points_var.get().strip()
            points = int(points_text.translate(_DIGITS).replace(",", "").replace("٬", "").replace("،", "").replace(" ", "").replace("\u00a0", "")) if points_text else 0
        except (TypeError, ValueError):
            points = 0

        # Toggle between a plain status message and a component-based preview.
        # Each amount and currency stays in its own widget to guarantee the
        # requested number-then-unit order in a Persian RTL interface.
        rate_widgets = (
            self.redemption_rate_prefix, self.redemption_rate_points,
            self.redemption_rate_points_unit, self.redemption_rate_equals,
            self.redemption_rate_amount, self.redemption_rate_currency,
            self.redemption_value_prefix,
        )
        for widget in rate_widgets:
            widget.pack_forget()

        if not enabled:
            self.redemption_rate_frame.pack_forget()
            preview = "این روش تبدیل غیرفعال است؛ ابتدا قانون آن را فعال و ذخیره کن."
            self.redemption_preview.configure(text=preview)
            if not self.redemption_preview.winfo_manager():
                self.redemption_preview.pack(fill="x", expand=True, anchor="e")
        elif points <= 0:
            # In RTL reading order: rate, point count/unit, equals, amount, currency.
            preview = "{} {} = نرخ هر {} امتیاز".format(
                _fa_int(amount_per_unit), self._current_currency_title(), _fa_int(points_per_unit))
            self.redemption_preview.configure(text=preview)
            self.redemption_preview.pack_forget()
            self.redemption_rate_prefix.configure(text="نرخ هر")
            self.redemption_rate_points.configure(text=_fa_int(points_per_unit))
            self.redemption_rate_points_unit.configure(text="امتیاز")
            self.redemption_rate_equals.configure(text="=")
            self.redemption_rate_amount.configure(text=_fa_int(amount_per_unit))
            self.redemption_rate_currency.configure(text=self._current_currency_title())
            for widget in (
                self.redemption_rate_prefix, self.redemption_rate_points,
                self.redemption_rate_points_unit, self.redemption_rate_equals,
                self.redemption_rate_amount, self.redemption_rate_currency,
            ):
                widget.pack(side="right", padx=2)
            self.redemption_rate_frame.pack(fill="x", expand=True, anchor="e")
        elif points_per_unit <= 0 or points % points_per_unit:
            self.redemption_rate_frame.pack_forget()
            preview = "تعداد امتیاز باید مضرب {} باشد.".format(_fa_int(points_per_unit))
            self.redemption_preview.configure(text=preview)
            if not self.redemption_preview.winfo_manager():
                self.redemption_preview.pack(fill="x", expand=True, anchor="e")
        else:
            value = points // points_per_unit * amount_per_unit
            preview = "ارزش تبدیل: {} {}".format(_fa_int(value), self._current_currency_title())
            self.redemption_preview.configure(text=preview)
            self.redemption_preview.pack_forget()
            self.redemption_value_prefix.configure(text="ارزش تبدیل")
            self.redemption_rate_amount.configure(text=_fa_int(value))
            self.redemption_rate_currency.configure(text=self._current_currency_title())
            for widget in (self.redemption_value_prefix, self.redemption_rate_amount, self.redemption_rate_currency):
                widget.pack(side="right", padx=2)
            self.redemption_rate_frame.pack(fill="x", expand=True, anchor="e")

        self._update_redemption_wallet_summary(customer_id)

    def _redeem_points(self):
        if not self.can_configure_points:
            self.redemption_status.configure(text="برای تبدیل امتیاز، دسترسی مدیریت باشگاه لازم است.",
                                             fg=self.colors.get("danger", "#b91c1c"))
            return
        try:
            if not self.points_settings.get("enabled"):
                raise ValueError("ابتدا امتیازدهی را در بخش امتیازهای مشتریان فعال کن.")
            customer_id = self._selected_redemption_customer()
            if not customer_id:
                raise ValueError("مشتری دارای امتیاز را انتخاب کن.")
            points_text = self.redemption_points_var.get().strip()
            points = int(points_text.translate(_DIGITS).replace(",", "").replace("٬", "").replace("،", "").replace(" ", "").replace("\u00a0", "")) if points_text else 0
            if points <= 0:
                raise ValueError("تعداد امتیازی که می‌خواهی تبدیل کنی باید بیشتر از صفر باشد.")
            type_key = self._redemption_type_key()
            if type_key == "credit":
                if self.accounting_service is None or not self.actor_user_id:
                    raise ValueError("برای تبدیل امتیاز به اعتبار خرید، سرویس حسابداری در دسترس نیست؛ امتیازی مصرف نشد.")
                self.accounting_service.reconcile_customer_club_credit_issuances(
                    self.points_ledger_store.load()["entries"], self.actor_user_id,
                )
            enabled, points_per_unit, amount_per_unit = self._redemption_rule(type_key)
            if not enabled:
                raise ValueError("این روش تبدیل غیرفعال است؛ ابتدا قانون آن را فعال و ذخیره کن.")
            if not self.points_settings.get("amount_per_point"):
                raise ValueError("مبلغ فروش لازم برای کسب هر امتیاز تنظیم نشده است.")
            rows = self._collect_points_summary_rows()
            if not rows:
                raise ValueError("برای محاسبهٔ امتیاز قابل استفاده، فاکتور فروش تأییدشده پیدا نشد.")
            self.points_ledger_store.register_sales_points(
                rows, int(self.points_settings.get("amount_per_point") or 0), actor_name=self.actor_name,
            )
            if bool(self.club_policy_settings.get("expiry_enabled")):
                self.points_ledger_store.expire_due_points(
                    int(self.club_policy_settings.get("expiry_months") or 12), actor_name="سیستم باشگاه",
                )
            customer_name = next((str(row.get("customer") or "—") for row in rows
                                  if str(row.get("customer_id") or "") == customer_id), "—")
            entry = self.points_ledger_store.consume_points(
                customer_id=customer_id, customer_name=customer_name, points=points,
                redemption_type=type_key, points_per_unit=points_per_unit,
                amount_per_unit=amount_per_unit, currency=self.point_currency,
                actor_name=self.actor_name,
            )
            if type_key == "credit":
                try:
                    self.accounting_service.issue_customer_club_credit(
                        customer_id=customer_id, customer_name=customer_name,
                        amount_minor=entry.get("benefit_amount_minor"), currency=self.point_currency,
                        source_entry_id=entry.get("entry_id"), actor_user_id=self.actor_user_id,
                    )
                except Exception:
                    # Restore both the wallet and points in the append-only ledger if
                    # the liability journal cannot be posted. Never issue spendable
                    # purchase credit without the corresponding accounting liability.
                    self.points_ledger_store.compensate_failed_credit_redemption(entry, self.actor_name)
                    raise
            self.redemption_points_var.set("")
            self._refresh_points()
            self._refresh_ledger()
            self._refresh_redemption_customers()
            self._update_redemption_preview()
            if type_key == "discount":
                status_text = "تبدیل امتیاز انجام شد؛ اعتبار تخفیف در دفتر ثبت و برای فاکتورهای فروش آماده شد."
            else:
                status_text = "تبدیل امتیاز انجام شد؛ اعتبار خرید در دفتر ثبت و جدا از مبلغ فاکتور نگهداری می‌شود."
            self.redemption_status.configure(text=status_text, fg=self.colors.get("success", "#287c58"))
        except Exception as exc:
            self.redemption_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _build_club_policy_section(self):
        section = build_kodkhoda_section(
            self.frame, "قوانین انقضای امتیاز و هدایا", self.font_family, self.theme_name, padx=8, pady=6,
        )
        section.pack(fill="x", padx=10, pady=6)
        self.policy_status = tk.Label(
            section.content, text="", bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e", justify="right", wraplength=900,
        )
        self.policy_status.pack(fill="x", padx=10, pady=(3, 4))
        if self._club_policy_load_error:
            self.policy_status.configure(text=self._club_policy_load_error, fg=self.colors.get("danger", "#b91c1c"))

        expiry_row = tk.Frame(section.content, bg=self.colors["surface"])
        expiry_row.pack(fill="x", padx=8, pady=3)
        self.expiry_enabled_var = tk.BooleanVar(value=bool(self.club_policy_settings.get("expiry_enabled", False)))
        self.expiry_months_var = tk.StringVar(value=_fa_int(self.club_policy_settings.get("expiry_months", 12)))
        if self.can_configure_points:
            self.expiry_enabled_row, self.expiry_enabled_check, self.expiry_enabled_label = build_rtl_checkbox(
                expiry_row, "انقضای امتیاز فعال باشد", self.expiry_enabled_var,
                self.font_family, bg=self.colors["surface"], fg=self.colors["text"],
                selectcolor=self.colors["background"], font_size=9, padx=4, pady=3,
            )
            self.expiry_enabled_row.pack(side="right", padx=(0, 8), pady=3)
            tk.Label(
                expiry_row, text="مدت اعتبار:", bg=self.colors["surface"], fg=self.colors["text"],
                font=(self.font_family, 9), anchor="e",
            ).pack(side="right", padx=(8, 3), pady=3)
            self.expiry_months_entry = ttk.Entry(
                expiry_row, textvariable=self.expiry_months_var, width=7,
                justify="right", font=(self.font_family, 9),
            )
            self.expiry_months_entry.pack(side="right", padx=3, pady=3)
            bind_persian_input(self.expiry_months_entry, convert_digits=True, live=True)
            _bind_live_persian_digits(self.expiry_months_var, self.expiry_months_entry)
            tk.Label(
                expiry_row, text="ماه", bg=self.colors["surface"], fg=self.colors["text"],
                font=(self.font_family, 9), anchor="e",
            ).pack(side="right", padx=(2, 8), pady=3)
            self.expiry_save_button = build_kodkhoda_button(
                expiry_row, "ذخیرهٔ قانون انقضا", self._save_expiry_settings,
                self.font_family, self.theme_name, width=20,
            )
            self.expiry_save_button.pack(side="right", padx=6, pady=3)
        else:
            self.expiry_months_entry = None
            self.expiry_save_button = None
            tk.Label(
                expiry_row, text="قوانین انقضا فقط برای مدیر دارای دسترسی تنظیمات سیستم قابل تغییر است.",
                bg=self.colors["surface"], fg=self.colors["muted"], font=(self.font_family, 9),
                anchor="e", justify="right",
            ).pack(fill="x", padx=4, pady=4)
        tk.Label(
            section.content,
            text="به‌صورت پیش‌فرض امتیازها منقضی نمی‌شوند. وقتی انقضا فعال شود، تاریخ آزادشدن امتیاز در دفتر مبنای محاسبه است؛ بررسی انقضا هنگام ورود به صفحهٔ باشگاه و پیش از مصرف امتیاز انجام می‌شود.",
            bg=self.colors["surface"], fg=self.colors["muted"], font=(self.font_family, 8),
            anchor="e", justify="right", wraplength=950,
        ).pack(fill="x", padx=10, pady=(0, 5))

        ttk.Separator(section.content, orient="horizontal").pack(fill="x", padx=10, pady=5)
        tk.Label(
            section.content, text="تعریف هدیه و جایزه", bg=self.colors["surface"], fg=self.colors["text"],
            font=(self.font_family, 10, "bold"), anchor="e",
        ).pack(fill="x", padx=10, pady=(2, 3))
        reward_form = tk.Frame(section.content, bg=self.colors["surface"])
        reward_form.pack(fill="x", padx=8, pady=3)
        self.reward_name_var = tk.StringVar(value="")
        self.reward_points_var = tk.StringVar(value="")
        self.reward_description_var = tk.StringVar(value="")
        self.reward_benefit_type_var = tk.StringVar(value="بدون اعتبار")
        self.reward_benefit_amount_var = tk.StringVar(value="")
        self.reward_benefit_currency_var = tk.StringVar(value="تومان")
        self.reward_enabled_var = tk.BooleanVar(value=True)
        self.reward_repeatable_var = tk.BooleanVar(value=False)
        self._selected_reward_id = ""
        tk.Label(reward_form, text="نام هدیه:", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9), anchor="e").pack(side="right", padx=(3, 2), pady=3)
        self.reward_name_entry = ttk.Entry(
            reward_form, textvariable=self.reward_name_var, width=22, justify="right",
            font=(self.font_family, 9),
        )
        self.reward_name_entry.pack(side="right", padx=3, pady=3)
        # This Entry intentionally avoids the shared live input normalizer. That
        # handler rewrites the whole value during key events; on Windows/Tk this can
        # reset the caret/bidi run after a numeric-first name receives a space.
        # Convert only the character that needs conversion while typing; normalize
        # the complete value only on paste, focus change, and save.
        # Keep an RTL mark at the beginning of number-first names while editing,
        # then strip all bidi controls before saving the business value.
        _gift_rtl_mark = "\u200f"
        _gift_number_start = re.compile(r"^[0-9۰-۹٠-٩]")

        def _gift_name_logical_text():
            try:
                return strip_bidi_format_controls(str(self.reward_name_entry.get() or ""))
            except tk.TclError:
                return ""

        def _set_gift_name_text_preserving_caret(desired):
            widget = self.reward_name_entry
            try:
                current = str(widget.get() or "")
                if current == desired:
                    return
                cursor = int(widget.index(tk.INSERT))
            except (tk.TclError, TypeError, ValueError):
                cursor = 0
                current = str(self.reward_name_var.get() or "")
            current_had_prefix = current.startswith(_gift_rtl_mark)
            logical_cursor = max(0, cursor - (1 if current_had_prefix and cursor > 0 else 0))
            try:
                widget.delete(0, tk.END)
                widget.insert(0, desired)
                new_prefix = desired.startswith(_gift_rtl_mark)
                target = logical_cursor + (1 if new_prefix else 0)
                widget.icursor(max(1 if new_prefix else 0, min(target, len(desired))))
            except tk.TclError:
                self.reward_name_var.set(desired)

        def _sync_gift_name_direction(normalize_digits=False):
            current = str(self.reward_name_var.get() or "")
            logical = strip_bidi_format_controls(current)
            if normalize_digits:
                logical = to_persian_digits(logical)
            needs_rtl = bool(_gift_number_start.match(logical.lstrip()))
            desired = (_gift_rtl_mark if needs_rtl else "") + logical
            if desired != current:
                _set_gift_name_text_preserving_caret(desired)

        def _insert_normalized_gift_name_character(event):
            char = getattr(event, "char", "") or ""
            if len(char) != 1:
                return None
            # Keep keyboard shortcuts (Ctrl/Alt combinations) working normally.
            if int(getattr(event, "state", 0) or 0) & 0x0C:
                return None

            digit_chars = "0123456789۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩"
            is_digit = char in digit_chars
            converted = normalize_persian_letters(to_persian_digits(char))
            # Let Tk handle ordinary characters and spaces. Only intercept digits
            # and characters whose Persian spelling actually needs normalization.
            # In particular, typing a space must never rewrite the whole Entry.
            if not is_digit and converted == char:
                return None

            widget = self.reward_name_entry
            try:
                if widget.selection_present():
                    widget.delete(tk.SEL_FIRST, tk.SEL_LAST)
                current = str(widget.get() or "")
                position = int(widget.index(tk.INSERT))
                if current.startswith(_gift_rtl_mark):
                    # The direction mark is metadata, not editable name text.
                    position = max(1, position)
                    widget.icursor(position)
                    widget.insert(position, converted)
                elif is_digit and position == 0:
                    # Establish RTL paragraph direction before the first digit.
                    widget.insert(0, _gift_rtl_mark + converted)
                else:
                    widget.insert(position, converted)
            except tk.TclError:
                return None
            return "break"

        def _paste_persian_gift_name(_event=None):
            try:
                pasted = self.reward_name_entry.clipboard_get()
            except tk.TclError:
                return "break"
            pasted = strip_bidi_format_controls(str(pasted or ""))
            pasted = normalize_persian_letters(to_persian_digits(pasted))
            pasted = re.sub(r"[\r\n\t]+", " ", pasted)
            widget = self.reward_name_entry
            try:
                if widget.selection_present():
                    widget.delete(tk.SEL_FIRST, tk.SEL_LAST)
                widget.insert(tk.INSERT, pasted)
                _sync_gift_name_direction(normalize_digits=False)
            except tk.TclError:
                pass
            return "break"

        def _reward_name_focus_in(_event=None):
            # Normalize legacy/pasted numeric names once on focus, then keep the
            # RTL mark present while editing so typing a space is stable.
            _sync_gift_name_direction(normalize_digits=True)
            return None

        def _reward_name_focus_out(_event=None):
            logical = to_persian_digits(normalize_persian_letters(_gift_name_logical_text())).strip()
            needs_rtl = bool(_gift_number_start.match(logical.lstrip()))
            desired = (_gift_rtl_mark if needs_rtl else "") + logical
            current = str(self.reward_name_var.get() or "")
            if desired != current:
                self.reward_name_var.set(desired)
            return None

        self.reward_name_entry.bind("<KeyPress>", _insert_normalized_gift_name_character, add="+")
        for _paste_sequence in ("<Control-v>", "<Control-V>", "<Shift-Insert>", "<<Paste>>"):
            self.reward_name_entry.bind(_paste_sequence, _paste_persian_gift_name, add="+")
        self.reward_name_entry.bind("<FocusIn>", _reward_name_focus_in, add="+")
        self.reward_name_entry.bind("<FocusOut>", _reward_name_focus_out, add="+")
        tk.Label(reward_form, text="امتیاز لازم:", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9), anchor="e").pack(side="right", padx=(8, 2), pady=3)
        self.reward_points_entry = ttk.Entry(
            reward_form, textvariable=self.reward_points_var, width=9, justify="right",
            font=(self.font_family, 9),
        )
        self.reward_points_entry.pack(side="right", padx=3, pady=3)
        bind_persian_input(self.reward_points_entry, convert_digits=True, live=True)
        _bind_live_persian_digits(self.reward_points_var, self.reward_points_entry)
        tk.Label(reward_form, text="توضیح:", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9), anchor="e").pack(side="right", padx=(8, 2), pady=3)
        self.reward_description_entry = ttk.Entry(
            reward_form, textvariable=self.reward_description_var, width=35, justify="right",
            font=(self.font_family, 9),
        )
        self.reward_description_entry.pack(side="right", padx=3, pady=3, fill="x", expand=True)
        bind_persian_input(self.reward_description_entry, live=True)

        reward_benefit_row = tk.Frame(section.content, bg=self.colors["surface"])
        reward_benefit_row.pack(fill="x", padx=8, pady=(1, 3))
        tk.Label(reward_benefit_row, text="اثر جایزه:", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9), anchor="e").pack(side="right", padx=(3, 2), pady=3)
        self.reward_benefit_type_combo = ttk.Combobox(
            reward_benefit_row, textvariable=self.reward_benefit_type_var, width=17,
            state="readonly", justify="right", values=("بدون اعتبار", "اعتبار خرید", "تخفیف فاکتور"),
            font=(self.font_family, 9),
        )
        self.reward_benefit_type_combo.pack(side="right", padx=3, pady=3)
        tk.Label(reward_benefit_row, text="مبلغ:", bg=self.colors["surface"], fg=self.colors["text"],
                 font=(self.font_family, 9), anchor="e").pack(side="right", padx=(8, 2), pady=3)
        self.reward_benefit_amount_entry = ttk.Entry(
            reward_benefit_row, textvariable=self.reward_benefit_amount_var, width=14,
            justify="right", font=(self.font_family, 9),
        )
        self.reward_benefit_amount_entry.pack(side="right", padx=3, pady=3)
        bind_persian_input(self.reward_benefit_amount_entry, convert_digits=True, live=True)
        _bind_live_persian_digits(self.reward_benefit_amount_var, self.reward_benefit_amount_entry)
        self.reward_benefit_currency_combo = ttk.Combobox(
            reward_benefit_row, textvariable=self.reward_benefit_currency_var, width=8,
            state="readonly", justify="right", values=("تومان", "ریال"),
            font=(self.font_family, 9),
        )
        self.reward_benefit_currency_combo.pack(side="right", padx=3, pady=3)
        tk.Label(reward_benefit_row, text="برای اعتبار خرید یا تخفیف فاکتور؛ مبلغ مثبت وارد کن.",
                 bg=self.colors["surface"], fg=self.colors["muted"],
                 font=(self.font_family, 8), anchor="e").pack(side="right", padx=5, pady=3)

        reward_flags = tk.Frame(section.content, bg=self.colors["surface"])
        reward_flags.pack(fill="x", padx=8, pady=2)
        if self.can_configure_points:
            self.reward_enabled_row, self.reward_enabled_check, self.reward_enabled_label = build_rtl_checkbox(
                reward_flags, "فعال باشد", self.reward_enabled_var, self.font_family,
                bg=self.colors["surface"], fg=self.colors["text"],
                selectcolor=self.colors["background"], font_size=9, padx=4, pady=2,
            )
            self.reward_enabled_row.pack(side="right", padx=5, pady=2)
            self.reward_repeatable_row, self.reward_repeatable_check, self.reward_repeatable_label = build_rtl_checkbox(
                reward_flags, "قابل دریافت دوباره باشد", self.reward_repeatable_var, self.font_family,
                bg=self.colors["surface"], fg=self.colors["text"],
                selectcolor=self.colors["background"], font_size=9, padx=4, pady=2,
            )
            self.reward_repeatable_row.pack(side="right", padx=5, pady=2)
            self.reward_save_button = build_kodkhoda_button(
                reward_flags, "ثبت / ذخیره هدیه", self._save_reward,
                self.font_family, self.theme_name, width=18,
            )
            self.reward_save_button.pack(side="right", padx=3, pady=2)
            build_kodkhoda_button(
                reward_flags, "هدیهٔ جدید", self._clear_reward_form,
                self.font_family, self.theme_name, width=14,
            ).pack(side="right", padx=3, pady=2)
            self.reward_disable_button = build_kodkhoda_button(
                reward_flags, "غیرفعال‌کردن انتخاب‌شده", self._disable_selected_reward,
                self.font_family, self.theme_name, width=23,
            )
            self.reward_disable_button.pack(side="right", padx=3, pady=2)
        else:
            self.reward_save_button = None
            self.reward_disable_button = None
            for _widget in (self.reward_name_entry, self.reward_points_entry, self.reward_description_entry,
                            self.reward_benefit_amount_entry, self.reward_benefit_type_combo,
                            self.reward_benefit_currency_combo):
                _widget.configure(state="disabled")
            tk.Label(
                reward_flags, text="مدیریت هدیه‌ها فقط برای مدیر دارای دسترسی تنظیمات سیستم فعال است.",
                bg=self.colors["surface"], fg=self.colors["muted"], font=(self.font_family, 9),
                anchor="e",
            ).pack(fill="x", padx=4, pady=3)
        reward_table_frame = tk.Frame(section.content, bg=self.colors["surface"])
        reward_table_frame.pack(fill="x", padx=8, pady=(1, 5))
        self.reward_tree = ttk.Treeview(
            reward_table_frame, columns=("status", "description", "points", "name"),
            show="headings", height=8,
        )
        reward_columns = (
            ("name", "نام هدیه", 210, 120, True),
            ("points", "امتیاز لازم", 110, 80, False),
            ("description", "توضیح", 420, 150, True),
            ("status", "وضعیت", 90, 70, False),
        )
        for key, title, width, minimum, stretch in reward_columns:
            self.reward_tree.heading(key, text=title, anchor="e")
            self.reward_tree.column(key, width=width, minwidth=minimum, anchor="e", stretch=stretch)
        configure_kodkhoda_treeview(self.reward_tree, self.theme_name)
        configure_kodkhoda_tree_rows(self.reward_tree, self.theme_name)
        reward_scroll = ttk.Scrollbar(reward_table_frame, orient="vertical", command=self.reward_tree.yview)
        self.reward_tree.configure(yscrollcommand=reward_scroll.set)
        reward_table_frame.grid_rowconfigure(0, weight=1)
        reward_table_frame.grid_columnconfigure(1, weight=1)
        reward_scroll.grid(row=0, column=0, sticky="ns")
        self.reward_tree.grid(row=0, column=1, sticky="nsew")
        self.reward_tree.bind("<<TreeviewSelect>>", lambda _e: self._load_selected_reward(), add="+")
        self.reward_tree.bind("<Configure>", lambda event: self._fit_tree_columns(event, self.reward_tree, reward_columns), add="+")
        self.reward_tree.tag_configure("inactive", foreground=self.colors.get("muted", "#777777"))

        if self.can_configure_points:
            ttk.Separator(section.content, orient="horizontal").pack(fill="x", padx=10, pady=5)
            tk.Label(
                section.content, text="ثبت دریافت هدیه برای مشتری", bg=self.colors["surface"],
                fg=self.colors["text"], font=(self.font_family, 10, "bold"), anchor="e",
            ).pack(fill="x", padx=10, pady=(2, 3))
            claim_row = tk.Frame(section.content, bg=self.colors["surface"])
            claim_row.pack(fill="x", padx=8, pady=3)
            self.reward_customer_var = tk.StringVar(value="")
            self.reward_customer_choices = []
            tk.Label(claim_row, text="مشتری:", bg=self.colors["surface"], fg=self.colors["text"],
                     font=(self.font_family, 9), anchor="e").pack(side="right", padx=(4, 2), pady=3)
            self.reward_customer_combo = ttk.Combobox(
                claim_row, textvariable=self.reward_customer_var, state="readonly", width=27,
                justify="right", font=(self.font_family, 9),
            )
            self.reward_customer_combo.pack(side="right", padx=3, pady=3)
            self.reward_customer_combo.bind("<<ComboboxSelected>>", lambda _e: self._update_reward_preview(), add="+")
            tk.Label(claim_row, text="هدیه:", bg=self.colors["surface"], fg=self.colors["text"],
                     font=(self.font_family, 9), anchor="e").pack(side="right", padx=(8, 2), pady=3)
            self.reward_choice_var = tk.StringVar(value="")
            self.reward_choices = []
            self.reward_choice_combo = ttk.Combobox(
                claim_row, textvariable=self.reward_choice_var, state="readonly", width=38,
                justify="right", font=(self.font_family, 9),
            )
            self.reward_choice_combo.pack(side="right", padx=3, pady=3)
            self.reward_choice_combo.bind("<<ComboboxSelected>>", lambda _e: self._update_reward_preview(), add="+")
            # Keep each numeric explanation as its own complete RTL sentence.
            # A single label with several number-bearing fragments can be reordered
            # by classic Tk/Windows bidi rendering, so expose three separate lines.
            self.reward_preview_var = tk.StringVar(value="")  # retained as combined logical text for compatibility
            self.reward_available_preview_var = tk.StringVar(value="")
            self.reward_required_preview_var = tk.StringVar(value="")
            self.reward_sufficiency_preview_var = tk.StringVar(value="")
            self.reward_sufficiency_preview_label = None
            reward_preview_frame = tk.Frame(section.content, bg=self.colors["surface"])
            self.reward_preview_frame = reward_preview_frame
            reward_preview_frame.pack(fill="x", padx=10, pady=(0, 4))
            self.reward_available_preview_frame = tk.Frame(reward_preview_frame, bg=self.colors["surface"])
            self.reward_available_preview_frame.pack(fill="x", pady=(0, 1), anchor="e")
            self.reward_required_preview_frame = tk.Frame(reward_preview_frame, bg=self.colors["surface"])
            self.reward_required_preview_frame.pack(fill="x", pady=(0, 1), anchor="e")
            self.reward_sufficiency_preview_label = tk.Label(
                reward_preview_frame, textvariable=self.reward_sufficiency_preview_var,
                bg=self.colors["surface"], fg=self.colors["muted"],
                font=(self.font_family, 9), anchor="e", justify="right", wraplength=900,
            )
            self.reward_sufficiency_preview_label.pack(fill="x")
            self.reward_claim_status = tk.Label(
                section.content, text="", bg=self.colors["surface"], fg=self.colors["muted"],
                font=(self.font_family, 9), anchor="e", justify="right", wraplength=900,
            )
            self.reward_claim_status.pack(fill="x", padx=10, pady=(0, 3))
            self.reward_claim_button = build_kodkhoda_button(
                section.content, "ثبت دریافت هدیه و کسر امتیاز", self._redeem_reward,
                self.font_family, self.theme_name, width=29,
            )
            self.reward_claim_button.pack(anchor="e", padx=12, pady=(2, 5))
        else:
            self.reward_customer_combo = None
            self.reward_claim_button = None
            self.reward_claim_status = None
            self.reward_preview_var = None
            self.reward_available_preview_var = None
            self.reward_required_preview_var = None
            self.reward_sufficiency_preview_var = None
            self.reward_sufficiency_preview_label = None
            self.reward_available_preview_frame = None
            self.reward_required_preview_frame = None
            self.reward_preview_frame = None
            self.reward_customer_var = None
            self.reward_choice_combo = None
            self.reward_choice_var = None
            self.reward_choices = []
            self.reward_customer_choices = []
        self._refresh_reward_catalog()
        if self.can_configure_points:
            self._refresh_reward_customers()
            self._update_reward_preview()

    def _save_expiry_settings(self):
        if not self.can_configure_points:
            self.policy_status.configure(text="برای تغییر انقضای امتیاز، دسترسی تنظیمات سیستم لازم است.",
                                         fg=self.colors.get("danger", "#b91c1c"))
            return
        if self._club_policy_load_error:
            self.policy_status.configure(text=self._club_policy_load_error, fg=self.colors.get("danger", "#b91c1c"))
            return
        try:
            raw_months = self.expiry_months_var.get().strip()
            months = int(raw_months.translate(_DIGITS).replace(",", "").replace("٬", "").replace(" ", "")) if raw_months else 0
            enabled = bool(self.expiry_enabled_var.get())
            was_enabled = bool(self.club_policy_settings.get("expiry_enabled", False))
            old_months = int(self.club_policy_settings.get("expiry_months", 12))
            if enabled and (not was_enabled or months != old_months):
                warning = (
                    "با ذخیرهٔ این قانون، امتیازهای قابل استفاده‌ای که بر اساس تاریخ آزادشدن در دفتر "
                    "به مدت انتخاب‌شده رسیده‌اند، منقضی و با سابقه ثبت می‌شوند. ادامه می‌دهی؟"
                )
                if not messagebox.askyesno("تأیید قانون انقضا", warning, parent=self.frame.winfo_toplevel()):
                    return
            self.club_policy_settings = self.club_policy_store.save_expiry(enabled, months)
            self.expiry_months_var.set(_fa_int(months))
            result = self.points_ledger_store.expire_due_points(months, actor_name="سیستم باشگاه") if enabled else {"expired_points": 0, "new_entries": [], "skipped_customer_ids": []}
            self._refresh_points()
            self._refresh_ledger()
            if result.get("expired_points"):
                status = "قانون ذخیره شد؛ {} امتیاز منقضی‌شده در دفتر ثبت شد.".format(_fa_int(result["expired_points"]))
            else:
                status = "قانون انقضای امتیاز ذخیره شد؛ امتیاز منقضی‌شده‌ای برای ثبت وجود نداشت."
            if result.get("skipped_customer_ids"):
                status += " برخی مشتریان به‌دلیل مغایرت سابقه برای جلوگیری از انقضای اشتباه بررسی نشدند."
            self.policy_status.configure(text=status, fg=self.colors.get("success", "#287c58"))
        except Exception as exc:
            self.policy_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _save_reward(self):
        if not self.can_configure_points:
            self.policy_status.configure(text="برای مدیریت هدیه‌ها، دسترسی تنظیمات سیستم لازم است.",
                                         fg=self.colors.get("danger", "#b91c1c"))
            return
        if self._club_policy_load_error:
            self.policy_status.configure(text=self._club_policy_load_error, fg=self.colors.get("danger", "#b91c1c"))
            return
        try:
            name = to_persian_digits(normalize_persian_letters(strip_bidi_format_controls(self.reward_name_var.get()))).strip()
            points_text = self.reward_points_var.get().strip()
            points = int(points_text.translate(_DIGITS).replace(",", "").replace("٬", "").replace(" ", "")) if points_text else 0
            if not name:
                raise ValueError("نام هدیه را وارد کن.")
            if points <= 0:
                raise ValueError("امتیاز لازم برای دریافت هدیه باید بیشتر از صفر باشد.")
            type_title = str(self.reward_benefit_type_var.get() or "بدون اعتبار").strip()
            benefit_type = {"بدون اعتبار": "none", "اعتبار خرید": "credit", "تخفیف فاکتور": "discount"}.get(type_title)
            if benefit_type is None:
                raise ValueError("نوع اثر جایزه معتبر نیست.")
            benefit_amount = 0
            benefit_currency = ""
            if benefit_type in ("credit", "discount"):
                benefit_amount = _parse_amount(self.reward_benefit_amount_var.get())
                currency_title = str(self.reward_benefit_currency_var.get() or "تومان").strip()
                benefit_currency = {"تومان": "IRT", "ریال": "IRR"}.get(currency_title, "")
                if not benefit_currency:
                    raise ValueError("واحد پول اعتبار جایزه معتبر نیست.")
            rewards = list(self.club_policy_settings.get("rewards") or [])
            reward_id = self._selected_reward_id or uuid.uuid4().hex
            reward = {
                "reward_id": reward_id, "name": name, "required_points": points,
                "description": self.reward_description_var.get().strip(),
                "enabled": bool(self.reward_enabled_var.get()),
                "repeatable": bool(self.reward_repeatable_var.get()),
                "redemption_type": benefit_type,
                "benefit_amount_minor": benefit_amount,
                "benefit_currency": benefit_currency,
            }
            existing_index = next((index for index, item in enumerate(rewards)
                                   if str(item.get("reward_id") or "") == reward_id), -1)
            is_new_reward = existing_index < 0
            if not is_new_reward:
                rewards[existing_index] = reward
            else:
                rewards.append(reward)
            self.club_policy_settings = self.club_policy_store.save_rewards(rewards)
            # Keep the new row in the catalog but clear its editor selection, so
            # entering the next gift and pressing Save adds another row instead
            # of overwriting the gift that was just created.
            self._refresh_reward_catalog(select_id="" if is_new_reward else reward_id)
            if is_new_reward:
                self._clear_reward_form()
            self._refresh_reward_customers()
            self.policy_status.configure(
                text=("هدیهٔ جدید اضافه شد؛ می‌توانی هدیهٔ بعدی را وارد کنی."
                      if is_new_reward else "مشخصات هدیه ذخیره شد."),
                fg=self.colors.get("success", "#287c58"),
            )
        except Exception as exc:
            self.policy_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _refresh_reward_catalog(self, select_id=""):
        if not hasattr(self, "reward_tree"):
            return
        try:
            self.club_policy_settings = self.club_policy_store.load()
        except Exception as exc:
            self.policy_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))
            return
        self.reward_tree.delete(*self.reward_tree.get_children())
        selected = ""
        for reward in sorted(self.club_policy_settings.get("rewards") or [], key=lambda item: (item["name"].casefold(), item["reward_id"])):
            reward_id = str(reward["reward_id"])
            enabled = bool(reward.get("enabled", True))
            iid = reward_id
            benefit_type = str(reward.get("redemption_type") or "none")
            benefit_label = {"credit": "اعتبار خرید", "discount": "تخفیف فاکتور"}.get(benefit_type, "هدیهٔ معمولی")
            benefit_amount = int(reward.get("benefit_amount_minor") or 0)
            benefit_currency = {"IRT": "تومان", "IRR": "ریال"}.get(str(reward.get("benefit_currency") or ""), "")
            benefit_text = benefit_label
            if benefit_type in ("credit", "discount") and benefit_amount > 0 and benefit_currency:
                benefit_text += " — {} {}".format(_fa_int(benefit_amount), benefit_currency)
            description = str(reward.get("description") or "—").strip()
            description = (description + " | " + benefit_text) if description not in ("", "—") else benefit_text
            self.reward_tree.insert("", "end", iid=iid, values=(
                "فعال" if enabled else "غیرفعال", description,
                _fa_int(reward.get("required_points", 0)), _reward_name_display_text(reward.get("name", "")),
            ), tags=() if enabled else ("inactive",))
            if reward_id == select_id:
                selected = iid
        if selected:
            self.reward_tree.selection_set(selected)
            self.reward_tree.focus(selected)
        self._refresh_reward_choices()

    def _load_selected_reward(self):
        selection = self.reward_tree.selection() if hasattr(self, "reward_tree") else ()
        if not selection:
            return
        reward_id = str(selection[0])
        reward = next((item for item in self.club_policy_settings.get("rewards", [])
                       if str(item.get("reward_id") or "") == reward_id), None)
        if not reward:
            return
        self._selected_reward_id = reward_id
        self.reward_name_var.set(str(reward.get("name") or ""))
        self.reward_points_var.set(_fa_int(reward.get("required_points") or 0))
        self.reward_description_var.set(str(reward.get("description") or ""))
        self.reward_benefit_type_var.set({"credit": "اعتبار خرید", "discount": "تخفیف فاکتور"}.get(
            str(reward.get("redemption_type") or "none"), "بدون اعتبار"))
        self.reward_benefit_amount_var.set(
            _fa_int(reward.get("benefit_amount_minor") or 0) if int(reward.get("benefit_amount_minor") or 0) > 0 else "")
        self.reward_benefit_currency_var.set({"IRR": "ریال", "IRT": "تومان"}.get(
            str(reward.get("benefit_currency") or "IRT"), "تومان"))
        self.reward_enabled_var.set(bool(reward.get("enabled", True)))
        self.reward_repeatable_var.set(bool(reward.get("repeatable", False)))

    def _clear_reward_form(self):
        self._selected_reward_id = ""
        self.reward_name_var.set("")
        self.reward_points_var.set("")
        self.reward_description_var.set("")
        self.reward_benefit_type_var.set("بدون اعتبار")
        self.reward_benefit_amount_var.set("")
        self.reward_benefit_currency_var.set("تومان")
        self.reward_enabled_var.set(True)
        self.reward_repeatable_var.set(False)
        self.reward_tree.selection_remove(*self.reward_tree.selection())
        self.reward_name_entry.focus_set()

    def _disable_selected_reward(self):
        if not self.can_configure_points:
            return
        selected = self.reward_tree.selection()
        if not selected:
            self.policy_status.configure(text="ابتدا یک هدیه از فهرست انتخاب کن.", fg=self.colors.get("danger", "#b91c1c"))
            return
        try:
            rewards = list(self.club_policy_settings.get("rewards") or [])
            for reward in rewards:
                if str(reward.get("reward_id") or "") == str(selected[0]):
                    reward["enabled"] = False
                    break
            self.club_policy_settings = self.club_policy_store.save_rewards(rewards)
            self._refresh_reward_catalog(select_id=str(selected[0]))
            self._refresh_reward_customers()
            self.policy_status.configure(text="هدیه غیرفعال شد؛ سوابق دریافت قبلی حفظ می‌شوند.", fg=self.colors.get("success", "#287c58"))
        except Exception as exc:
            self.policy_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _refresh_reward_choices(self):
        if getattr(self, "reward_choice_combo", None) is None:
            return
        previous = self.reward_choice_combo.current()
        self.reward_choices = [dict(item) for item in (self.club_policy_settings.get("rewards") or [])
                               if bool(item.get("enabled", True))]
        self.reward_choices.sort(key=lambda item: (str(item.get("name") or "").casefold(), str(item.get("reward_id") or "")))
        values = [
            _reward_choice_display_text(
                item.get("name") or "هدیهٔ بدون نام", item.get("required_points", 0),
            )
            for item in self.reward_choices
        ]
        self.reward_choice_combo.configure(values=values)
        if values:
            self.reward_choice_combo.current(min(max(previous, 0), len(values) - 1))
        else:
            self.reward_choice_combo.set("")
        self._update_reward_preview()

    def _refresh_reward_customers(self):
        if getattr(self, "_page_mode", "home") != "policy":
            return
        if getattr(self, "reward_customer_combo", None) is None:
            return
        previous_id = ""
        try:
            index = int(self.reward_customer_combo.current())
            if 0 <= index < len(self.reward_customer_choices):
                previous_id = str(self.reward_customer_choices[index][1])
        except (TypeError, ValueError, tk.TclError):
            pass
        names = {}
        try:
            for row in self._collect_points_summary_rows():
                customer_id = str(row.get("customer_id") or "").strip()
                if customer_id:
                    names[customer_id] = str(row.get("customer") or "—")
            for entry in self.points_ledger_store.load()["entries"]:
                customer_id = str(entry.get("customer_id") or "").strip()
                if customer_id:
                    names.setdefault(customer_id, str(entry.get("customer") or "—"))
            self.reward_customer_choices = sorted(
                [(name, customer_id) for customer_id, name in names.items()],
                key=lambda item: (item[0].casefold(), item[1].casefold()),
            )
            values = [name for name, _customer_id in self.reward_customer_choices]
            self.reward_customer_combo.configure(values=values)
            selected_index = next((i for i, (_name, cid) in enumerate(self.reward_customer_choices) if cid == previous_id), 0 if values else -1)
            if selected_index >= 0:
                self.reward_customer_combo.current(selected_index)
            else:
                self.reward_customer_combo.set("")
        except Exception as exc:
            self.reward_customer_choices = []
            self.reward_customer_combo.configure(values=())
            self.reward_customer_combo.set("")
            if self.reward_claim_status is not None:
                self.reward_claim_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))
        self._update_reward_preview()

    def _selected_reward_customer_id(self):
        try:
            index = int(self.reward_customer_combo.current())
        except (TypeError, ValueError, tk.TclError, AttributeError):
            index = -1
        if 0 <= index < len(self.reward_customer_choices):
            return str(self.reward_customer_choices[index][1])
        label = self.reward_customer_var.get()
        return next((cid for name, cid in self.reward_customer_choices if name == label), "")

    def _selected_reward_item(self):
        try:
            index = int(self.reward_choice_combo.current())
        except (TypeError, ValueError, tk.TclError, AttributeError):
            index = -1
        if 0 <= index < len(self.reward_choices):
            return dict(self.reward_choices[index])
        return None

    def _set_reward_preview_row(self, row_frame, segments, color=None):
        """Render a short RTL sentence as separately ordered cells.

        This avoids classic Tk's bidi reordering of numbers and parentheses in a
        single mixed Persian/numeric Label. The first segment is anchored at the
        right edge; following segments are packed to its left in reading order.
        """
        if row_frame is None:
            return
        for child in tuple(row_frame.winfo_children()):
            try:
                child.destroy()
            except tk.TclError:
                pass
        for segment in segments:
            if segment is None or str(segment) == "":
                continue
            label = tk.Label(
                row_frame, text=str(segment), bg=self.colors["surface"],
                fg=color or self.colors.get("muted", "#777777"),
                font=(self.font_family, 9), anchor="e", justify="right",
            )
            label.pack(side="right", padx=(0, 2), pady=0)

    def _reward_required_segments(self, reward_name, points):
        """Split the exact requested sentence around numeric and parenthesis runs."""
        name = to_persian_digits(str(reward_name or "این هدیه").strip())
        cost = _fa_int(points)
        leading_number = re.match(r"^([۰-۹٠-٩0-9]+(?:[٬,.٫][۰-۹٠-٩0-9]+)*)\s+(.+)$", name)
        if leading_number:
            number, remainder = leading_number.groups()
            name_segments = [number, remainder + ")"]
        else:
            name_segments = [name + ")"]
        # The segments are packed right-to-left in this exact logical reading order.
        return ["برای دریافت این هدیه ("] + name_segments + ["،", cost, "امتیاز لازم است."]

    def _update_reward_preview(self):
        if getattr(self, "reward_preview_var", None) is None:
            return
        customer_id = self._selected_reward_customer_id()
        reward = self._selected_reward_item()
        available_var = getattr(self, "reward_available_preview_var", None)
        required_var = getattr(self, "reward_required_preview_var", None)
        sufficiency_var = getattr(self, "reward_sufficiency_preview_var", None)
        available_frame = getattr(self, "reward_available_preview_frame", None)
        required_frame = getattr(self, "reward_required_preview_frame", None)
        try:
            entries = self.points_ledger_store.load()["entries"]
            _earned, _balances, _settled, available = self.points_ledger_store._totals(entries)
            current = max(0, int(available.get(customer_id, 0))) if customer_id else 0
            available_line = "امتیاز قابل استفاده این مشتری: {} امتیاز".format(_fa_int(current))
            if reward:
                cost = int(reward.get("required_points") or 0)
                reward_name = str(reward.get("name") or "این هدیه")
                required_line = "برای دریافت این هدیه ({})، {} امتیاز لازم است.".format(
                    to_persian_digits(reward_name), _fa_int(cost),
                )
                enough = bool(customer_id) and current >= cost
                status_line = (
                    "امتیاز مشتری برای دریافت این هدیه کافی است."
                    if enough else "امتیاز مشتری برای دریافت این هدیه کافی نیست."
                )
                status_color = self.colors.get("success", "#287c58") if enough else self.colors.get("danger", "#b91c1c")
            else:
                required_line = "برای دیدن امتیاز لازم، یک هدیهٔ فعال انتخاب کن."
                status_line = "ابتدا مشتری و هدیهٔ موردنظر را انتخاب کن."
                status_color = self.colors.get("muted", "#777777")
            lines = (available_line, required_line, status_line)
            # Keep these source strings logical and easy to audit; the visible
            # labels below are segmented so classic Tk cannot move numeric runs
            # or parentheses to the wrong side of a Persian sentence.
            self.reward_preview_var.set("\n".join(lines))
            if available_var is not None:
                available_var.set(available_line)
            if required_var is not None:
                required_var.set(required_line)
            if sufficiency_var is not None:
                sufficiency_var.set(status_line)
            self._set_reward_preview_row(
                available_frame,
                ["امتیاز قابل استفاده این مشتری:", _fa_int(current), "امتیاز"],
            )
            if reward:
                required_segments = self._reward_required_segments(reward.get("name") or "این هدیه", cost)
            else:
                required_segments = [required_line]
            self._set_reward_preview_row(required_frame, required_segments)
            status_label = getattr(self, "reward_sufficiency_preview_label", None)
            if status_label is not None:
                status_label.configure(fg=status_color)
        except Exception as exc:
            message = "نمایش امتیازهای هدیه در حال حاضر آماده نیست."
            self.reward_preview_var.set(message)
            if available_var is not None:
                available_var.set(message)
            if required_var is not None:
                required_var.set("")
            if sufficiency_var is not None:
                sufficiency_var.set("")
            self._set_reward_preview_row(available_frame, [message])
            self._set_reward_preview_row(required_frame, [])

    def _redeem_reward(self):
        if not self.can_configure_points:
            return
        if self._club_policy_load_error:
            self.reward_claim_status.configure(text=self._club_policy_load_error, fg=self.colors.get("danger", "#b91c1c"))
            return
        try:
            if not self.points_settings.get("enabled"):
                raise ValueError("ابتدا امتیازدهی را در بخش امتیازهای مشتریان فعال کن.")
            customer_id = self._selected_reward_customer_id()
            if not customer_id:
                raise ValueError("مشتری را انتخاب کن.")
            reward = self._selected_reward_item()
            if not reward:
                raise ValueError("یک هدیهٔ فعال انتخاب کن.")
            rows = self._collect_points_summary_rows()
            if rows:
                self.points_ledger_store.register_sales_points(
                    rows, int(self.points_settings.get("amount_per_point") or 0), actor_name=self.actor_name,
                )
            if bool(self.club_policy_settings.get("expiry_enabled")):
                self.points_ledger_store.expire_due_points(
                    int(self.club_policy_settings.get("expiry_months") or 12), actor_name="سیستم باشگاه",
                )
            customer_name = next((str(row.get("customer") or "—") for row in rows
                                  if str(row.get("customer_id") or "") == customer_id), "—")
            entry = self.points_ledger_store.redeem_reward(
                customer_id=customer_id, customer_name=customer_name,
                reward=reward, actor_name=self.actor_name,
            )
            self._refresh_points()
            self._refresh_ledger()
            self._refresh_redemption_customers()
            self._refresh_reward_customers()
            self.reward_claim_status.configure(
                text=rtl_isolated_text_run(
                    "دریافت هدیه ثبت شد؛ {} امتیاز از موجودی مشتری کم شد.".format(
                        _fa_int(-int(entry["delta_points"])),
                    )
                ),
                fg=self.colors.get("success", "#287c58"),
            )
            self._update_reward_preview()
        except Exception as exc:
            self.reward_claim_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _run_points_expiry_check(self):
        if not bool(getattr(self, "club_policy_settings", {}).get("expiry_enabled", False)):
            return {"new_entries": [], "expired_points": 0, "skipped_customer_ids": []}
        try:
            result = self.points_ledger_store.expire_due_points(
                int(self.club_policy_settings.get("expiry_months") or 12), actor_name="سیستم باشگاه",
            )
            status_widget = getattr(self, "policy_status", None) if self._page_mode == "policy" else None
            if status_widget is not None:
                if result.get("expired_points"):
                    status_widget.configure(
                        text="انقضای خودکار ثبت شد: {} امتیاز.".format(_fa_int(result["expired_points"])),
                        fg=self.colors.get("muted", "#777777"),
                    )
                elif result.get("skipped_customer_ids"):
                    status_widget.configure(
                        text="برای بعضی مشتریان، سابقهٔ امتیاز با مانده تطبیق نداشت؛ برای جلوگیری از انقضای اشتباه تغییری اعمال نشد.",
                        fg=self.colors.get("danger", "#b91c1c"),
                    )
            if getattr(self, "reward_preview_var", None) is not None:
                self._update_reward_preview()
            return result
        except Exception as exc:
            if getattr(self, "policy_status", None) is not None:
                self.policy_status.configure(
                    text="بررسی انقضای امتیاز انجام نشد: {}".format(str(exc)),
                    fg=self.colors.get("danger", "#b91c1c"),
                )
            raise

    def _build_points_ledger_section(self):
        section = build_kodkhoda_section(
            self.frame, "دفتر امتیازهای ثبت‌شده", self.font_family, self.theme_name, padx=8, pady=6,
        )
        section.pack(fill="x", padx=10, pady=6)
        controls = tk.Frame(section.content, bg=self.colors["surface"])
        controls.pack(fill="x", padx=8, pady=(4, 2))
        self.points_register_button = None
        if self.can_configure_points:
            self.points_register_button = build_kodkhoda_button(
                controls, "ثبت امتیازهای تازه در دفتر", self._register_points_in_ledger,
                self.font_family, self.theme_name, width=25,
            )
            self.points_register_button.pack(side="right", padx=3, pady=4)
        tk.Label(
            controls,
            text="این دفتر جدا از فاکتورها و اسناد حسابداری نگهداری می‌شود.",
            bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e", justify="right",
        ).pack(side="right", fill="x", expand=True, padx=8, pady=4)
        self.ledger_status = tk.Label(
            section.content, text="", bg=self.colors["surface"], fg=self.colors["muted"],
            font=(self.font_family, 9), anchor="e", justify="right", wraplength=900,
        )
        self.ledger_status.pack(fill="x", padx=10, pady=(2, 3))
        self.ledger_metadata_frame = tk.Frame(section.content, bg=self.colors["surface"])
        record_count_row = tk.Frame(self.ledger_metadata_frame, bg=self.colors["surface"])
        record_count_row.pack(fill="x", padx=10, pady=(0, 1))
        tk.Label(
            record_count_row, text="تعداد رکوردهای دفتر:", bg=self.colors["surface"],
            fg=self.colors["muted"], font=(self.font_family, 8), anchor="e",
        ).pack(side="right", padx=(2, 4))
        self.ledger_record_count_label = tk.Label(
            record_count_row, text="۰", bg=self.colors["surface"],
            fg=self.colors["text"], font=(self.font_family, 8, "bold"), anchor="e",
        )
        self.ledger_record_count_label.pack(side="right", padx=(0, 8))
        latest_row = tk.Frame(self.ledger_metadata_frame, bg=self.colors["surface"])
        latest_row.pack(fill="x", padx=10, pady=(0, 3))
        for widget in (
            tk.Label(latest_row, text="نمایش آخرین", bg=self.colors["surface"],
                     fg=self.colors["muted"], font=(self.font_family, 8), anchor="e"),
            tk.Label(latest_row, text="۱۰۰", bg=self.colors["surface"],
                     fg=self.colors["text"], font=(self.font_family, 8, "bold"), anchor="e"),
            tk.Label(latest_row, text="رکورد دفتر", bg=self.colors["surface"],
                     fg=self.colors["muted"], font=(self.font_family, 8), anchor="e"),
        ):
            widget.pack(side="right", padx=2)
        self.ledger_metadata_frame.pack(fill="x", padx=0, pady=(0, 2))
        table_frame = tk.Frame(section.content, bg=self.colors["surface"])
        table_frame.pack(fill="x", padx=8, pady=(0, 6))
        self.ledger_table_frame = table_frame
        # Treeview columns are ordered for the RTL screen: customer at the right edge.
        self.ledger_tree = ttk.Treeview(
            table_frame, columns=("actor", "created", "balance", "delta", "entry_type", "customer"),
            show="headings", height=6,
        )
        columns = (
            ("customer", "نام مشتری", 210, 135),
            ("entry_type", "نوع ثبت", 180, 120),
            ("delta", "تغییر امتیاز", 110, 90),
            ("balance", "مانده پس از تغییر", 145, 105),
            ("created", "تاریخ ثبت", 145, 120),
            ("actor", "ثبت‌کننده", 140, 95),
        )
        for key, title, width, minimum in columns:
            self.ledger_tree.heading(key, text=title, anchor="e")
            self.ledger_tree.column(
                key, width=width, minwidth=minimum, anchor="e", stretch=(key == "customer"),
            )
        configure_kodkhoda_treeview(self.ledger_tree, self.theme_name)
        configure_kodkhoda_tree_rows(self.ledger_tree, self.theme_name)
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.ledger_tree.yview)
        self.ledger_tree.configure(yscrollcommand=scrollbar.set)
        table_frame.grid_rowconfigure(0, weight=1)
        table_frame.grid_columnconfigure(1, weight=1)
        # Keep only the vertical scrollbar; the columns adapt to the viewport.
        scrollbar.grid(row=0, column=0, sticky="ns")
        self.ledger_tree.grid(row=0, column=1, sticky="nsew")
        self.ledger_tree.bind(
            "<Configure>",
            lambda event: self._fit_tree_columns(event, self.ledger_tree, columns),
            add="+",
        )
        self.ledger_tree.tag_configure("negative", foreground=self.colors.get("danger", "#b91c1c"))
        self._refresh_ledger()

    def _fit_tree_columns(self, event, tree, column_specs):
        """Fit every column into the visible width without an x-axis scrollbar."""
        try:
            available = max(1, int(event.width) - 4)
            base_widths = [max(1, int(spec[2])) for spec in column_specs]
            total_base = sum(base_widths)
            if available >= total_base:
                # Keep preferred widths on wide displays. The customer column
                # remains stretchable to use spare space.
                for spec, width in zip(column_specs, base_widths):
                    key, _title, _base, minimum, *rest = spec
                    stretch = bool(rest[0]) if rest else (key == "customer")
                    tree.column(key, width=width, minwidth=max(1, min(int(minimum), width)), stretch=stretch)
                return

            # On narrower windows, scale all columns to the current viewport.
            # Repair integer rounding so the requested widths sum exactly to
            # the available space and never grow beyond it.
            widths = [max(1, int(available * width / float(total_base))) for width in base_widths]
            difference = available - sum(widths)
            customer_index = next((i for i, spec in enumerate(column_specs) if spec[0] == "customer"), 0)
            if difference > 0:
                widths[customer_index] += difference
            elif difference < 0:
                remaining = -difference
                for index in sorted(range(len(widths)), key=lambda i: widths[i], reverse=True):
                    reducible = max(0, widths[index] - 1)
                    reduction = min(reducible, remaining)
                    widths[index] -= reduction
                    remaining -= reduction
                    if remaining <= 0:
                        break
            for spec, width in zip(column_specs, widths):
                key, _title, _base, minimum, *_rest = spec
                safe_width = max(1, int(width))
                tree.column(key, width=safe_width, minwidth=max(1, min(int(minimum), safe_width)), stretch=False)
        except (tk.TclError, TypeError, ValueError, ZeroDivisionError):
            # Geometry may be transient while a page is being created/destroyed.
            return

    def _reconcile_discount_wallet_spends(self):
        """Keep the displayed wallet aligned with confirmed sales invoice records."""
        list_rows = getattr(self.sales_service, "list_customer_club_wallet_spend_rows", None)
        if not callable(list_rows):
            return 0
        return self.points_ledger_store.reconcile_invoice_discount_spends(
            list_rows(), actor_name=self.actor_name,
        )

    def _refresh_ledger(self):
        if getattr(self, "_page_mode", "home") != "ledger":
            return
        self.ledger_tree.delete(*self.ledger_tree.get_children())
        try:
            self._run_points_expiry_check()
            self._reconcile_discount_wallet_spends()
            entries = self.points_ledger_store.load()["entries"]
        except Exception as exc:
            self.ledger_record_count_label.configure(text="—")
            self.ledger_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))
            return
        self.ledger_record_count_label.configure(text=_fa_int(len(entries)))
        entry_labels = {
            "sales_reconciliation": "تطبیق امتیاز کل",
            "settlement_reconciliation": "تغییر امتیاز قابل استفاده",
            "points_redemption": "تبدیل امتیاز",
            "points_redeemed": "مصرف امتیاز",
            "benefit_spent": "اعمال اعتبار تخفیف در فاکتور",
            "benefit_spend_reversal": "برگشت اعتبار تخفیف فاکتور",
            "points_expired": "انقضای امتیاز",
            "reward_redemption": "دریافت هدیه / جایزه",
        }
        for entry in reversed(entries[-100:]):
            delta = int(entry.get("delta_points") or 0)
            created = format_local_jalali_datetime(entry.get("created_at")) or "—"
            entry_type = str(entry.get("entry_type") or "")
            balance_value = (entry.get("available_points_after", entry.get("balance_after", 0))
                             if entry_type == "settlement_reconciliation" else entry.get("balance_after", 0))
            entry_label = entry_labels.get(entry_type, entry_type or "—")
            if entry_type == "points_redemption":
                type_label = "اعتبار تخفیف" if entry.get("redemption_type") == "discount" else "اعتبار خرید"
                amount = int(entry.get("benefit_amount_minor") or 0)
                currency = str(entry.get("benefit_currency") or "")
                entry_label = "{}: {}".format(
                    type_label, rtl_money_text(_fa_int(amount), CURRENCY_TITLES.get(currency, currency)),
                )
            elif entry_type in ("benefit_spent", "benefit_spend_reversal"):
                amount = int(entry.get("benefit_amount_minor") or 0)
                currency = str(entry.get("benefit_currency") or "")
                invoice_no = str(entry.get("source_invoice_no") or "—")
                entry_label = "{}، فاکتور {}: {}".format(
                    entry_labels.get(entry_type, entry_type), invoice_no,
                    rtl_money_text(_fa_int(amount), CURRENCY_TITLES.get(currency, currency)))
            elif entry_type == "reward_redemption":
                entry_label = "هدیه: {}".format(str(entry.get("reward_name") or "—"))
            elif entry_type == "points_expired":
                entry_label = "انقضای امتیاز ({} ماه)".format(_fa_int(entry.get("expiry_months") or 0))
            self.ledger_tree.insert(
                "", "end",
                values=(
                    str(entry.get("actor") or "—"), created,
                    to_persian_digits(balance_value),
                    to_persian_digits("+{}".format(delta) if delta > 0 else str(delta)),
                    entry_label,
                    str(entry.get("customer") or "—"),
                ),
                tags=("negative",) if delta < 0 else (),
            )
        self.ledger_status.configure(
            text=("هنوز امتیازی در دفتر ثبت نشده." if not entries else ""),
            fg=self.colors["muted"],
        )

    def _collect_points_summary_rows(self):
        """Aggregate eligible sales and fully settled sales for point display/ledger."""
        if self.sales_service is None:
            raise ValueError("سرویس فروش در دسترس نیست؛ امتیازها محاسبه نشدند.")
        reader = getattr(self.sales_service, "list_customer_club_point_rows", None)
        if not callable(reader):
            raise ValueError("سرویس فروش هنوز وضعیت تسویهٔ امتیازها را پشتیبانی نمی‌کند؛ سورس برنامه را به‌روز کن.")
        invoice_rows = list(reader() or [])
        if not invoice_rows:
            return []
        currencies = {str(item.get("currency") or "").strip() for item in invoice_rows}
        if "" in currencies:
            raise ValueError("واحد پول یکی از فاکتورهای فروش مشخص نیست؛ امتیازدهی متوقف شد.")
        if len(currencies) > 1:
            raise ValueError("سوابق فروش بیش از یک واحد پول دارند؛ امتیازها محاسبه نشدند تا مبلغ‌ها با هم اشتباه جمع نشوند.")
        if currencies:
            self.point_currency = next(iter(currencies))
        summaries = {}
        for item in invoice_rows:
            customer_id = str(item.get("customer_id") or "").strip()
            if not customer_id:
                raise ValueError("شناسهٔ یک مشتری در فاکتور فروش موجود نیست؛ امتیازها محاسبه نشدند.")
            currency = str(item.get("currency") or "").strip()
            net = max(0, int(item.get("net") or 0))
            if customer_id not in summaries:
                summaries[customer_id] = {
                    "customer_id": customer_id,
                    "customer": str(item.get("customer") or "—"),
                    "currency": currency,
                    "net": 0,
                    "settled_net": 0,
                }
            row = summaries[customer_id]
            row["customer"] = str(item.get("customer") or row["customer"] or "—")
            row["net"] += net
            if bool(item.get("settled")):
                row["settled_net"] += net
        return sorted(summaries.values(), key=lambda item: (item["customer"].casefold(), item["customer_id"]))

    def _register_points_in_ledger(self):
        if not self.can_configure_points:
            self.ledger_status.configure(
                text="برای ثبت امتیازها، دسترسی تنظیمات سیستم لازم است.",
                fg=self.colors.get("danger", "#b91c1c"),
            )
            return
        if not self.points_settings.get("enabled"):
            self.ledger_status.configure(
                text="اول محاسبهٔ امتیازها را در بخش بالا روشن و ذخیره کن.",
                fg=self.colors.get("danger", "#b91c1c"),
            )
            return
        if self.sales_service is None:
            self.ledger_status.configure(
                text="سرویس فروش در دسترس نیست؛ هیچ امتیازی ثبت نشد.",
                fg=self.colors.get("danger", "#b91c1c"),
            )
            return
        try:
            amount_per_point = int(self.points_settings.get("amount_per_point") or 0)
            if amount_per_point <= 0:
                raise ValueError("مبلغ هر امتیاز معتبر نیست؛ تنظیمات را بررسی کن.")
            rows = self._collect_points_summary_rows()
            result = self.points_ledger_store.register_sales_points(
                rows, amount_per_point, actor_name=self.actor_name,
            )
            new_entries = result["new_entries"]
            if not new_entries:
                self._refresh_ledger()
                self.ledger_status.configure(
                    text="دفتر با فروش فعلی هماهنگ است؛ امتیاز تازه‌ای برای ثبت وجود ندارد.",
                    fg=self.colors["muted"],
                )
                return
            self._refresh_ledger()
            self._refresh_redemption_customers()
            self._refresh_reward_customers()
            self.ledger_status.configure(
                text="ثبت دفتر انجام شد؛ وضعیت امتیازهای مشتریان به‌روز شد.",
                fg=self.colors.get("success", "#287c58"),
            )
        except Exception as exc:
            self.ledger_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))

    def _hide_points_summary(self):
        try:
            self.points_summary_frame.pack_forget()
        except (AttributeError, tk.TclError):
            pass

    def _show_points_summary(self, customers, total, available, pending, amount_per_point):
        values = {
            "customers": customers,
            "total": total,
            "available": available,
            "pending": pending,
        }
        for key, value in values.items():
            self.points_summary_values[key].configure(text=to_persian_digits(value))
        self.points_rate_amount.configure(text=_fa_int(amount_per_point))
        self.points_rate_currency.configure(text=self._current_currency_title(self.point_currency or "IRT"))
        self.points_summary_frame.pack_forget()
        self.points_summary_frame.pack(
            fill="x", before=self.points_table_frame, padx=8, pady=(0, 5),
        )

    def _refresh_points(self):
        if getattr(self, "_page_mode", "home") != "points":
            return
        self.points_tree.delete(*self.points_tree.get_children())
        try:
            self._run_points_expiry_check()
        except Exception:
            # Keep the read-only summary available, but do not allow point spending
            # through conversion/claim handlers when the expiry history is inconsistent.
            pass
        if not self.points_settings.get("enabled"):
            self._hide_points_summary()
            self.points_status.configure(
                text="امتیازدهی خاموش است. مدیر می‌تواند مبلغ هر امتیاز را تعیین و محاسبه را فعال کند.",
                fg=self.colors["muted"],
            )
            return
        if self.sales_service is None:
            self._hide_points_summary()
            self.points_status.configure(text="گزارش امتیازها فعلاً در دسترس نیست؛ سرویس فروش متصل نیست.",
                                         fg=self.colors.get("danger", "#b91c1c"))
            return
        amount_per_point = int(self.points_settings.get("amount_per_point") or 0)
        if amount_per_point <= 0:
            self._hide_points_summary()
            self.points_status.configure(text="مبلغ هر امتیاز معتبر نیست؛ تنظیمات را بررسی کن.",
                                         fg=self.colors.get("danger", "#b91c1c"))
            return
        try:
            normalized = self._collect_points_summary_rows()
            ledger_entries = self.points_ledger_store.load()["entries"]
            redeemed_by_customer = {}
            for ledger_entry in ledger_entries:
                if str(ledger_entry.get("entry_type") or "") in (
                    "points_redemption", "points_redeemed", "points_redemption_reversal",
                    "points_expired", "reward_redemption",
                ):
                    customer_id = str(ledger_entry.get("customer_id") or "")
                    redeemed_by_customer[customer_id] = redeemed_by_customer.get(customer_id, 0) + int(ledger_entry.get("delta_points") or 0)
            totals = []
            for item in normalized:
                net = int(item.get("net") or 0)
                settled_net = int(item.get("settled_net") or 0)
                total_points = max(0, net) // amount_per_point
                settled_points_earned = max(0, settled_net) // amount_per_point
                available_points = max(0, settled_points_earned + redeemed_by_customer.get(str(item.get("customer_id") or ""), 0))
                pending_points = max(0, total_points - settled_points_earned)
                totals.append((str(item.get("customer") or "—"), net, total_points,
                               pending_points, available_points))
            totals.sort(key=lambda row: (-row[2], -row[1], row[0]))
            for customer, net, total_points, pending_points, available_points in totals:
                self.points_tree.insert(
                    "", "end",
                    values=(to_persian_digits(available_points), to_persian_digits(pending_points),
                            to_persian_digits(total_points), _fa_int(net), customer),
                    tags=("negative",) if net < 0 else (),
                )
            total_points_sum = sum(item[2] for item in totals)
            pending_points_sum = sum(item[3] for item in totals)
            available_points_sum = sum(item[4] for item in totals)
            self.points_status.configure(text="", fg=self.colors["muted"])
            self._show_points_summary(
                len(totals), total_points_sum, available_points_sum,
                pending_points_sum, amount_per_point,
            )
        except Exception as exc:
            self._hide_points_summary()
            self.points_status.configure(text=str(exc), fg=self.colors.get("danger", "#b91c1c"))
